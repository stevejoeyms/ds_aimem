import { createServer } from 'node:http'
import { randomBytes, timingSafeEqual } from 'node:crypto'

// The plugin host owns the model route: every aimem model call is answered by the
// harness LLM service, either on a pinned provider/model from the harness catalog
// or on the model DSH currently selects. The Python runtime only receives this
// loopback endpoint and a per-process token, never a credential.

const MAX_BODY = 4 * 1024 * 1024
const MAX_CONCURRENCY = 6
const CALL_TIMEOUT_MS = 180000
const CATALOG_TTL_MS = 60000
const CATALOG_TIMEOUT_MS = 5000
const LOOPBACK = new Set(['127.0.0.1', '::1', '::ffff:127.0.0.1'])
const PROVIDER_SHAPE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/
const MODEL_SHAPE = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$/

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

/** One valid provider/model pin, or `undefined` when the request carries none. */
export function readPin(payload) {
  const raw = payload?.model
  if (raw === undefined || raw === null) return undefined
  if (typeof raw !== 'object' || Array.isArray(raw)) throw new BridgeError('invalid_model')
  const keys = Object.keys(raw)
  if (keys.length !== 2 || !keys.includes('provider') || !keys.includes('model')) {
    throw new BridgeError('invalid_model')
  }
  const provider = typeof raw.provider === 'string' ? raw.provider.trim() : ''
  const model = typeof raw.model === 'string' ? raw.model.trim() : ''
  if (!PROVIDER_SHAPE.test(provider) || !MODEL_SHAPE.test(model)) throw new BridgeError('invalid_model')
  return { provider, model }
}

const MAX_PROVIDERS = 40
const MAX_MODELS = 500
const MAX_CATALOG_ID = 200

/**
 * Reject a catalog entry the way the llm service would, without trusting it.
 * A route the save and chat validators would refuse must never reach the
 * dropdown, or the user's pick would fail after it looked valid.
 */
function catalogModel(model) {
  if (!model || typeof model.id !== 'string' || !model.id || model.id.length > MAX_CATALOG_ID) return undefined
  if (!MODEL_SHAPE.test(model.id)) return undefined
  const name = typeof model.name === 'string' && model.name ? model.name.slice(0, 120) : model.id
  const entry = { id: model.id, name }
  if (typeof model.description === 'string' && model.description) {
    entry.description = model.description.slice(0, 400)
  }
  const badge = model.badge
  if (badge && typeof badge.text === 'string' && badge.text) {
    entry.badge = {
      text: badge.text.slice(0, 40),
      ...typeof badge.tone === 'string' && badge.tone ? { tone: badge.tone } : {},
    }
  }
  return entry
}

function withDeadline(promise, ms) {
  let timer
  const deadline = new Promise((_resolve, reject) => {
    timer = setTimeout(() => reject(new BridgeError('catalog_timeout')), ms)
  })
  return Promise.race([Promise.resolve(promise), deadline])
    .finally(() => clearTimeout(timer))
}

/**
 * Read the harness model catalog, cached for a short while.
 * @param ctx - plugin context; `llm` is read per refresh so a restart heals itself.
 * @param options.ttlMs - how long one snapshot stays fresh.
 * @param options.timeoutMs - per-provider deadline; one slow provider must not hide the rest.
 */
export function createModelCatalog(ctx, options = {}) {
  const ttl = Number.isFinite(options.ttlMs) ? options.ttlMs : CATALOG_TTL_MS
  const timeoutMs = Number.isFinite(options.timeoutMs) ? options.timeoutMs : CATALOG_TIMEOUT_MS
  let cached
  let inflight
  let inflightGeneration = -1
  let generation = 0

  async function load() {
    const selection = describeSelection(ctx)
    const llm = ctx.get('llm')
    if (!llm || typeof llm.listProviders !== 'function' || typeof llm.listModels !== 'function') {
      return { available: false, reason: 'no_llm_service', providers: [], selection: selection || null }
    }
    let providers
    try {
      providers = llm.listProviders()
    } catch {
      return { available: false, reason: 'catalog_unavailable', providers: [], selection: selection || null }
    }
    // One slow provider must not delay the rest: every catalog is read concurrently
    // and each has its own deadline.
    const entries = await Promise.all((Array.isArray(providers) ? providers : [])
      .slice(0, MAX_PROVIDERS)
      .map(async (provider) => {
        const id = typeof provider?.id === 'string' ? provider.id : ''
        // Same rule as the pin validators: an id that cannot be saved is not offered.
        if (!id || id.length > 80 || !PROVIDER_SHAPE.test(id)) return undefined
        const entry = {
          id, name: typeof provider?.name === 'string' && provider.name ? provider.name.slice(0, 120) : id,
          models: [],
        }
        try {
          const models = await withDeadline(llm.listModels(id), timeoutMs)
          entry.models = (Array.isArray(models) ? models : [])
            .slice(0, MAX_MODELS).map(catalogModel).filter(Boolean)
        } catch (error) {
          entry.error = error instanceof BridgeError ? error.code : 'unavailable'
        }
        return entry
      }))
    return {
      available: true, providers: entries.filter(Boolean),
      selection: selection || null, fetchedAt: Date.now(),
    }
  }

  return {
    /**
     * @param refresh - drop the cached snapshot first (the panel refresh button).
     * @returns the catalog; never rejects.
     */
    async read({ refresh = false } = {}) {
      if (refresh) {
        // A refresh supersedes an in-flight read: the old result must neither be
        // returned nor re-cached, or the button would show the pre-refresh list.
        generation += 1
        cached = undefined
      }
      if (cached && Date.now() - cached.at < ttl) return cached.value
      const current = generation
      if (inflight && inflightGeneration === current) return inflight
      inflightGeneration = current
      inflight = load()
        .catch(() => ({ available: false, reason: 'catalog_unavailable', providers: [], selection: null }))
        .then(value => {
          if (current === generation) cached = { at: Date.now(), value }
          return value
        })
        .finally(() => {
          if (current === generation && inflightGeneration === current) inflight = undefined
        })
      return inflight
    },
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
  const catalog = createModelCatalog(ctx, options.catalog || {})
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
    const route = readPin(payload) || describeSelection(ctx)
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
    if (request.method === 'GET' && path === '/models') {
      const query = new URLSearchParams((request.url || '').split('?')[1] || '')
      const snapshot = await catalog.read({ refresh: query.get('refresh') === '1' })
      return reply(200, { ok: true, ...snapshot })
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
      // The host owns the lifetime. An idle bridge must not keep headless DSH alive.
      server.unref()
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
    /** The harness catalog, shared with the owner-only admin surface. */
    catalog,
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
