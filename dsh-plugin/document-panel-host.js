import { spawn } from 'node:child_process'
import { randomBytes } from 'node:crypto'
import { performance } from 'node:perf_hooks'

const ACTIONS = new Set(['file', 'directory', 'search', 'retract'])
const MAX_REQUEST = 8192
const MAX_RESPONSE = 1024 * 1024
const TTL = 120000
const error = (code) => ({ ok: false, error: code })

export function createDocumentHandler(run) {
  const tokens = new Map()
  const lifetime = new AbortController()
  let busy = false
  function authorized(peer, signal) {
    return !lifetime.signal.aborted && peer?.principal?.kind === 'owner' && peer.signal?.aborted === false && signal?.aborted === false
  }
  return {
    dispose() { tokens.clear(); lifetime.abort() },
    async documents(invocation, request, signal) {
      const peer = invocation?.peer
      if (!authorized(peer, signal)) return error('forbidden')
      if (!request || typeof request !== 'object' || Array.isArray(request) || Buffer.byteLength(JSON.stringify(request)) > MAX_REQUEST) return error('invalid_request')
      const keys = Object.keys(request)
      if (request.action === 'availability' && keys.length === 1) return { ok: true, result: { available: true } }
      const now = performance.now()
      for (const [id, item] of tokens) if (item.until <= now || item.peer.signal.aborted) tokens.delete(id)
      if (busy) return error('busy')
      let input = request
      if (request.action === 'commit') {
        if (keys.length !== 2 || typeof request.token !== 'string') return error('invalid_request')
        const item = tokens.get(request.token)
        if (!item || item.peer !== peer) return error('stale_preview')
        tokens.delete(request.token)
        input = { action: 'commit', request: item.request, proof: item.proof }
      } else if (!ACTIONS.has(request.action) || keys.some(k => !['action', 'path', 'store', 'project', 'question', 'candidate_id', 'xlsx_window'].includes(k))) {
        return error('invalid_request')
      } else {
        // Only the latest preview on a connection is confirmable.
        for (const [id, item] of tokens) if (item.peer === peer) tokens.delete(id)
      }
      busy = true
      try {
        const result = await run(input, AbortSignal.any([signal, peer.signal, lifetime.signal]))
        if (!authorized(peer, signal)) return error('forbidden')
        if (typeof result?.error === 'string') return error(/^[a-z_]{1,40}$/.test(result.error) ? result.error : 'operation_failed')
        if (!result || !Object.hasOwn(result, 'result')) return error('operation_failed')
        if (request.action !== 'commit' && typeof result.proof === 'string' && result.proof.length <= 256) {
          if (tokens.size >= 16) tokens.delete(tokens.keys().next().value)
          const token = randomBytes(24).toString('hex')
          tokens.set(token, { until: performance.now() + TTL, peer, request: structuredClone(request), proof: result.proof })
          return { ok: true, result: result.result, token }
        }
        return { ok: true, result: result.result }
      } catch {
        return error(request.action === 'commit' ? 'commit_outcome_unknown' : 'operation_failed')
      } finally { busy = false }
    },
  }
}

export function createDocumentRunner(launch) {
  return (request, signal) => new Promise((resolve, reject) => {
    signal.throwIfAborted()
    const { command, args } = launch()
    const system = Object.fromEntries(Object.entries(process.env).filter(([k]) => /^(systemroot|windir|temp|tmp)$/i.test(k)))
    const child = spawn(command, [...args, 'document-panel-worker'], { shell: false, windowsHide: true, env: system, stdio: ['pipe', 'pipe', 'ignore'] })
    const chunks = []
    let bytes = 0
    let invalid = false
    const stop = () => { invalid = true; child.kill() }
    const timer = setTimeout(stop, 45000)
    signal.addEventListener('abort', stop, { once: true })
    child.stdout.on('data', (chunk) => {
      bytes += chunk.length
      if (bytes > MAX_RESPONSE) stop()
      else chunks.push(chunk)
    })
    child.stdin.on('error', stop)
    child.on('error', () => { invalid = true })
    child.on('close', code => {
      clearTimeout(timer)
      signal.removeEventListener('abort', stop)
      if (invalid || code !== 0) return reject(Error('Document operation did not complete'))
      try { resolve(JSON.parse(Buffer.concat(chunks).toString('utf8'))) }
      catch { reject(Error('Invalid document worker response')) }
    })
    if (signal.aborted) stop()
    else child.stdin.end(JSON.stringify(request))
  })
}

export function documentService({ TypertRemoteService, Remote }, run) {
  const handler = createDocumentHandler(run)
  const initializers = []
  class AimemDocuments extends TypertRemoteService {
    constructor(ctx) {
      super(ctx, 'aimemDocuments', { namespace: 'aimem' })
      for (const initialize of initializers) initialize.call(this)
      ctx.on('dispose', () => handler.dispose())
    }
    documents(request, signal) { return handler.documents(this.ctx.invocation, request, signal) }
  }
  Remote(AimemDocuments.prototype.documents, { kind: 'method', name: 'documents', static: false, private: false, addInitializer: fn => initializers.push(fn) })
  return AimemDocuments
}
