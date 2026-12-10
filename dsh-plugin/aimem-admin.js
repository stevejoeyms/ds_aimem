import { spawn } from 'node:child_process'

const MAX_REQUEST = 8192
const MAX_RESPONSE = 512 * 1024
const TIMEOUT_MS = 30000
const error = (code) => ({ ok: false, error: code })

function authorized(peer, signal, lifetime) {
  return !lifetime.signal.aborted && peer?.principal?.kind === 'owner'
    && peer.signal?.aborted === false && signal?.aborted === false
}

function validSave(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return false
  const keys = Object.keys(payload)
  if (keys.some(k => !['enabled', 'provider', 'model', 'base_url', 'api_key', 'allowed_sources', 'threshold'].includes(k))) return false
  if (typeof payload.enabled !== 'boolean') return false
  if (typeof payload.provider !== 'string' || payload.provider.length > 64) return false
  if (typeof payload.model !== 'string' || payload.model.length > 128) return false
  if (payload.base_url !== undefined && (typeof payload.base_url !== 'string' || payload.base_url.length > 300)) return false
  if (payload.api_key !== undefined && (typeof payload.api_key !== 'string' || payload.api_key.length > 300)) return false
  if (payload.allowed_sources !== undefined) {
    const list = payload.allowed_sources
    if (!Array.isArray(list) || list.length > 8 || list.some(x => x !== 'dsh')) return false
  }
  if (payload.threshold !== undefined) {
    const value = payload.threshold
    if (typeof value !== 'number' || !Number.isFinite(value) || value < 0 || value > 1) return false
  }
  return true
}

export function createAdminHandler(run) {
  const lifetime = new AbortController()
  let busy = false
  return {
    dispose() { lifetime.abort() },
    async admin(invocation, request, signal) {
      const peer = invocation?.peer
      if (!authorized(peer, signal, lifetime)) return error('forbidden')
      if (!request || typeof request !== 'object' || Array.isArray(request)) return error('invalid_request')
      if (Buffer.byteLength(JSON.stringify(request)) > MAX_REQUEST) return error('invalid_request')
      const { action } = request
      if (action === 'status') {
        if (Object.keys(request).length !== 1) return error('invalid_request')
      } else if (action === 'saveLlm') {
        if (Object.keys(request).length !== 2 || !validSave(request.payload)) return error('invalid_request')
      } else {
        return error('invalid_request')
      }
      if (busy) return error('busy')
      busy = true
      try {
        const result = await run(action, request.payload, AbortSignal.any([signal, peer.signal, lifetime.signal]))
        if (!result || result.ok !== true) {
          return error(typeof result?.error === 'string' && /^[a-z_]{1,40}$/.test(result.error)
            ? result.error : 'operation_failed')
        }
        if (!authorized(peer, signal, lifetime)) return error('forbidden')
        return { ok: true, result }
      } catch {
        return error('operation_failed')
      } finally {
        busy = false
      }
    },
  }
}

export function createAdminRunner(launch) {
  return (action, payload, signal) => new Promise((resolve, reject) => {
    signal.throwIfAborted()
    const { command, args } = launch()
    const env = {}
    for (const [key, value] of Object.entries(process.env)) {
      if (/^(systemroot|windir|temp|tmp|dsh_home|aimem_home)$/i.test(key)) env[key] = value
    }
    const child = spawn(command, [...args, action === 'saveLlm' ? 'admin-set-llm' : 'admin-status'], {
      shell: false, windowsHide: true, env, stdio: ['pipe', 'pipe', 'ignore'],
    })
    const chunks = []
    let bytes = 0
    let invalid = false
    const stop = () => { invalid = true; child.kill() }
    const timer = setTimeout(stop, TIMEOUT_MS)
    signal.addEventListener('abort', stop, { once: true })
    child.stdout.on('data', (chunk) => {
      bytes += chunk.length
      if (bytes > MAX_RESPONSE) stop()
      else chunks.push(chunk)
    })
    child.stdin.on('error', stop)
    child.on('error', () => { invalid = true })
    child.on('close', (code) => {
      clearTimeout(timer)
      signal.removeEventListener('abort', stop)
      if (invalid || code !== 0) return reject(Error('aimem admin operation did not complete'))
      try {
        const text = Buffer.concat(chunks).toString('utf8').trim().split(/\r?\n/).pop()
        resolve(JSON.parse(text))
      } catch {
        reject(Error('invalid aimem admin response'))
      }
    })
    if (signal.aborted) stop()
    else child.stdin.end(action === 'saveLlm' ? JSON.stringify(payload) : '')
  })
}

export function adminService({ TypertRemoteService, Remote }, run) {
  const handler = createAdminHandler(run)
  const initializers = []
  class AimemAdmin extends TypertRemoteService {
    constructor(ctx) {
      super(ctx, 'aimemAdmin', { namespace: 'aimem' })
      for (const initialize of initializers) initialize.call(this)
      ctx.on('dispose', () => handler.dispose())
    }
    admin(request, signal) { return handler.admin(this.ctx.invocation, request, signal) }
  }
  Remote(AimemAdmin.prototype.admin, {
    kind: 'method', name: 'admin', static: false, private: false,
    addInitializer: fn => initializers.push(fn),
  })
  return AimemAdmin
}
