import { spawn } from 'node:child_process'

const MAX_REQUEST = 8192
const MAX_RESPONSE = 512 * 1024
const TIMEOUT_MS = 30000
const PROVIDER_SHAPE = /^[A-Za-z0-9][A-Za-z0-9._-]{0,79}$/
const MODEL_SHAPE = /^[A-Za-z0-9][A-Za-z0-9._:/@+-]{0,159}$/
const error = (code) => ({ ok: false, error: code })

function authorized(peer, signal, lifetime) {
  return !lifetime.signal.aborted && peer?.principal?.kind === 'owner'
    && peer.signal?.aborted === false && signal?.aborted === false
}

// A pin is a catalog route name only; endpoints and keys never enter the payload.
function validPin(pin) {
  if (pin === null) return true
  if (!pin || typeof pin !== 'object' || Array.isArray(pin)) return false
  const keys = Object.keys(pin)
  if (keys.length !== 2 || !keys.includes('provider') || !keys.includes('model')) return false
  return PROVIDER_SHAPE.test(pin.provider) && MODEL_SHAPE.test(pin.model)
}

// The model route belongs to the harness: a save carries preferences plus an optional pin.
function validSave(payload) {
  if (!payload || typeof payload !== 'object' || Array.isArray(payload)) return false
  const keys = Object.keys(payload)
  if (keys.some(k => !['enabled', 'allowed_sources', 'model', 'allow_dsh'].includes(k))) return false
  if (typeof payload.enabled !== 'boolean') return false
  if (payload.model !== undefined && !validPin(payload.model)) return false
  if ('allow_dsh' in payload && (typeof payload.allow_dsh !== 'boolean' || 'allowed_sources' in payload)) return false
  if (payload.allowed_sources !== undefined) {
    const list = payload.allowed_sources
    if (!Array.isArray(list) || list.length > 9 || list.some(x => ![
      'dsh', 'claude_code', 'codex', 'kiro', 'qoder', 'qoder_cn', 'vscode_copilot', 'metabuddy', 'copilot_cli'
    ].includes(x))) return false
  }
  return true
}

export function createAdminHandler(run, readModels) {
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
      if (action === 'models') {
        // A catalog read is side-effect free: it never starts Python and never holds the busy gate.
        if (Object.keys(request).some(key => key !== 'action' && key !== 'refresh')
          || (request.refresh !== undefined && typeof request.refresh !== 'boolean')) return error('invalid_request')
        if (typeof readModels !== 'function') return error('unsupported')
        try {
          const result = await readModels({ refresh: request.refresh === true })
          if (!authorized(peer, signal, lifetime)) return error('forbidden')
          return { ok: true, result }
        } catch {
          return error('operation_failed')
        }
      }
      if (action === 'status') {
        if (Object.keys(request).length !== 1) return error('invalid_request')
      } else if (action === 'mailJob') {
        const data = request.payload
        if (Object.keys(request).length !== 2 || !data || Object.keys(data).length !== 2
          || typeof data.id !== 'string' || !/^[a-f0-9]{32}$/.test(data.id)
          || !['pause', 'resume', 'cancel'].includes(data.command)) return error('invalid_request')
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
    const { command, args, env: launchEnv } = launch()
    const env = {}
    for (const [key, value] of Object.entries(process.env)) {
      if (/^(systemroot|windir|temp|tmp|dsh_home|aimem_home)$/i.test(key)) env[key] = value
    }
    // The status read reports the harness model through this loopback bridge.
    Object.assign(env, launchEnv || {})
    const child = spawn(command, [...args, action === 'mailJob' ? 'admin-mail-job' : action === 'saveLlm' ? 'admin-set-llm' : 'admin-status'], {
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
    else child.stdin.end(action === 'saveLlm' || action === 'mailJob' ? JSON.stringify(payload) : '')
  })
}

export function adminService({ TypertRemoteService, Remote }, run, readModels) {
  const handler = createAdminHandler(run, readModels)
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
