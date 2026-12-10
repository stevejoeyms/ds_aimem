import { createServer } from 'node:http'
import { randomBytes, timingSafeEqual } from 'node:crypto'

// The plugin host owns the model route: every aimem model call is answered by the
// harness LLM service on the model DSH currently selects. The Python runtime only
// receives this loopback endpoint and a per-process token, never a credential.

const MAX_BODY = 4 * 1024 * 1024
const MAX_CONCURRENCY = 6
const CALL_TIMEOUT_MS = 180000
const LOOPBACK = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])

/** One machine code the Python runtime can branch on. */
class BridgeError extends Error {
  constructor(code) {
    super(code)
    this.code = code
  }
}

/** Read the harness model selection, tolerating a host without the service. */
export function describeSelection(ctx) {
  const service = ctx.get('agentDefaultModel')
  if (!service || typeof service.currentSelection !== 'function') return undefined
  try {
    const selected = service.currentSelection()
    if (!selected || typeof selected.provider !== 'string' || typeof selected.model !== 'string') return undefined
    if (!selected.provider || !selected.model) return undefined
    return { provider: selected.provider, model: selected.model }
  } catch {
    return undefined
  }
}

function bearer(request) {
  const header = request.headers?.authorization
  if (typeof header !== 'string' || !header.toLowerCase().startsWith('bearer ')) return ''
  return header.slice(7).trim()
}

function sameToken(expected, actual) {
  const a = Buffer.from(expected, 'utf8')
  const b = Buffer.from(actual, 'utf8')
  return a.length === b.length && timingSafeEqual(a, b)
}

function readBody(request) {
  return new Promise((resolve, reject) => {
    const chunks = []
    let bytes = 0
    request.on('data', chunk => {
      bytes += chunk.length
      if (bytes > MAX_BODY) {
        reject(new BridgeError('body_too_large'))
        request.destroy()
        return
      }
      chunks.push(chunk)
    })
    request.on('end', () => {
      try {
        resolve(JSON.parse(Buffer.concat(chunks).toString('utf8') || '{}'))
      } catch {
        reject(new BridgeError('invalid_json'))
      }
    })
    request.on('error', () => reject(new BridgeError('invalid_request')))
  })
}

/**
 * Serve one loopback bridge for this plugin lifetime.
 * @param ctx - plugin context; `llm` and `agentDefaultModel` are read per request.
 * @param options.load - async loader returning `{ createUserMessage, BlockAssembler }`.
 */
export function createLlmBridge(ctx, options = {}) {
  const token = randomBytes(32).toString('hex')
  const lifetime = new AbortController()
  let active = 0
  let closed = false

  async function harness() {
    if (typeof options.load !== 'function') throw new BridgeError('no_llm_service')
    try {
      return await options.load()
    } catch {
      throw new BridgeError('no_llm_service')
    }
  }

  async function complete(payload, signal) {
    const messages = Array.isArray(payload?.messages) ? payload.messages : []
    const turns = messages
      .filter(item => item && typeof item === 'object')
      .map(item => ({ role: String(item.role || 'user'), content: String(item.content ?? '') }))
      .filter(item => item.content.length > 0)
    if (turns.length === 0) throw new BridgeError('empty_request')
    const llm = ctx.get('llm')
    if (!llm || typeof llm.prepareCall !== 'function') throw new BridgeError('no_llm_service')
    const route = describeSelection(ctx)
    if (!route) throw new BridgeError('no_model_selected')

    const { createUserMessage, BlockAssembler } = await harness()
    const system = turns.filter(item => item.role === 'system').map(item => item.content).join('\n\n')
    const conversation = turns.filter(item => item.role !== 'system').map(item => createUserMessage({
      content: [{ type: 'text', text: item.content }],
      source: { kind: 'user' },
    }))
    if (conversation.length === 0) throw new BridgeError('empty_request')

    const maxTokens = Number.isInteger(payload?.max_tokens) && payload.max_tokens > 0
      ? Math.min(payload.max_tokens, 32000) : undefined
    const config = { provider: route.provider, model: route.model, ...maxTokens === undefined ? {} : { maxTokens } }
    const call = await llm.prepareCall(config, signal)
    const assembler = new BlockAssembler()
    const request = { ...call.config, messages: conversation, ...system ? { system } : {}, signal }
    for await (const chunk of call.stream(request)) assembler.push(chunk)
    const finish = assembler.finish
    if (finish?.kind === 'error') throw new BridgeError(finish.failure?.code || 'model_call_failed')
    if (finish?.kind === 'aborted') throw new BridgeError('aborted')
    const content = assembler.blocks()
      .filter(block => block.type === 'text')
      .map(block => block.text)
      .join('')
    if (!content) throw new BridgeError('empty_result')
    return { content, model: route }
  }

  async function handle(request, response) {
    const reply = (status, body) => {
      if (response.writableEnded) return
      try {
        response.writeHead(status, { 'content-type': 'application/json; charset=utf-8', 'cache-control': 'no-store' })
        response.end(JSON.stringify(body))
      } catch {
        response.destroy()
      }
    }
    if (!LOOPBACK.has(request.socket?.remoteAddress || '')) return reply(403, { ok: false, error: 'forbidden' })
    if (closed || lifetime.signal.aborted) return reply(503, { ok: false, error: 'closed' })
    if (!sameToken(token, bearer(request))) return reply(401, { ok: false, error: 'unauthorized' })
    const path = (request.url || '').split('?')[0]
    if (request.method === 'GET' && path === '/status') {
      const route = describeSelection(ctx)
      return reply(200, route
        ? { ok: true, available: true, model: route }
        : { ok: true, available: false, reason: 'no_model_selected' })
    }
    if (request.method !== 'POST' || path !== '/chat') return reply(404, { ok: false, error: 'not_found' })
    if (active >= MAX_CONCURRENCY) return reply(429, { ok: false, error: 'busy' })
    active += 1
    const deadline = AbortSignal.timeout(CALL_TIMEOUT_MS)
    const signal = AbortSignal.any([deadline, lifetime.signal])
    try {
      const payload = await readBody(request)
      const result = await complete(payload, signal)
      reply(200, { ok: true, content: result.content, model: result.model })
    } catch (error) {
      // Surface a harness failure code when it is a safe token, so the runtime
      // can tell a quota refusal from a broken route.
      const harness = typeof error?.code === 'string' && /^[A-Z0-9_]{3,40}$/.test(error.code)
        ? error.code : ''
      const code = error instanceof BridgeError ? error.code
        : harness || (signal.aborted ? 'timeout' : 'model_call_failed')
      reply(200, { ok: false, error: code })
    } finally {
      active -= 1
    }
  }

  const server = createServer((request, response) => {
    handle(request, response).catch(() => { try { response.destroy() } catch {} })
  })
  server.on('clientError', (_error, socket) => { socket.destroy() })

  return {
    /** Bind to an ephemeral loopback port. */
    async listen() {
      await new Promise((resolve, reject) => {
        server.once('error', reject)
        server.listen(0, '127.0.0.1', () => {
          server.off('error', reject)
          resolve()
        })
      })
      const address = server.address()
      return `http://127.0.0.1:${address.port}`
    },
    /** Environment handed to the Python runtime. */
    env(url) {
      const route = describeSelection(ctx)
      return {
        AIMEM_LLM_BRIDGE_URL: url,
        AIMEM_LLM_BRIDGE_TOKEN: token,
        ...route ? { AIMEM_LLM_PROVIDER: route.provider, AIMEM_LLM_MODEL: route.model } : {},
      }
    },
    close() {
      if (closed) return
      closed = true
      lifetime.abort()
      server.close()
      server.closeAllConnections?.()
    },
    get token() { return token },
  }
}
