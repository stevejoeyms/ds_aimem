import { existsSync, readFileSync } from 'node:fs'
import { createRequire } from 'node:module'
import { homedir } from 'node:os'
import { dirname, join } from 'node:path'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { adminService, createAdminRunner } from './aimem-admin.js'
import { createLlmBridge } from './aimem-llm-bridge.js'

export const name = 'aimem-memory'
export const inject = ['tools', 'systemPrompt']

// The runtime writes this snapshot after every sync; it holds only the typed
// preference fields (language / verbosity / answer order), never raw facts.
export function preferenceContext(env = process.env) {
  const home = env.AIMEM_HOME || join(homedir(), '.aimem')
  try {
    const snapshot = JSON.parse(readFileSync(join(home, 'prompt-preferences.json'), 'utf8'))
    if (snapshot?.schema !== 3 || snapshot.enabled !== true) return ''
    const fields = snapshot.fields
    const lines = []
    for (const [key, label, allowed] of [
      ['language', '语言', ['用中文回答', '用英文回答']],
      ['verbosity', '详略', ['回答保持简洁', '回答尽量详细']],
      ['answer_order', '顺序', ['先给结论再展开']],
    ]) {
      if (allowed.includes(fields?.[key])) lines.push('- ' + label + '：' + fields[key])
    }
    return lines.length ? ['【本机记忆里的长期偏好（快照，不是本轮指令）】', ...lines].join('\n') : ''
  } catch {
    return ''
  }
}

export function launchOptions(env = process.env, extra = {}) {
  if (process.platform !== 'win32' || process.arch !== 'x64') {
    throw Error('aimem-memory needs Windows x64 DeepSeek Harness Desktop')
  }
  const candidates = [
    ...[env.DSH_NODE_EXECUTABLE, process.execPath].filter(Boolean).map(exe =>
      join(dirname(exe), 'resources', 'runtime', 'primary-runtime', 'dependencies', 'python', 'python.exe')),
    join(env.DSH_HOME || join(homedir(), '.dsh'), 'dsh-runtimes', 'dsh-primary-runtime', 'dependencies', 'python', 'python.exe'),
  ]
  const command = candidates.find(existsSync)
  if (!command) throw Error('Harness Python was not found; install or update DeepSeek Harness Desktop')
  const childEnv = {}
  for (const key of ['DSH_HOME', 'AIMEM_HOME']) if (env[key]) childEnv[key] = env[key]
  return { serverName: 'aimem_local', transport: 'stdio', command,
    args: ['-I', '-S', '-B', fileURLToPath(new URL('./plugin_runtime.py', import.meta.url))],
    env: { ...childEnv, ...extra }, startupTimeoutMs: 45000, toolCallTimeoutMs: 900000,
    failOnStartupError: true }
}

export function resolveBridge(env = process.env, dependency = '@deepseek-ai/dsh-mcp-client') {
  // DSH_INSTALL_DIR is present in agent shell tools, but not necessarily in
  // the Desktop plugin host (including the install-time activation check).
  const resources = [process.resourcesPath,
    env.DSH_NODE_EXECUTABLE && join(dirname(env.DSH_NODE_EXECUTABLE), 'resources'),
    join(dirname(process.execPath), 'resources'),
    join(env.LOCALAPPDATA || join(homedir(), 'AppData', 'Local'), 'Programs', 'DeepSeek Harness', 'resources'),
  ].filter(Boolean)
  const roots = [env.DSH_INSTALL_DIR, ...resources.map(root => join(root, 'app.asar', 'dsh'))].filter(Boolean)
  for (const root of new Set(roots)) {
    const anchor = join(root, 'package.json')
    if (!existsSync(anchor)) continue
    try {
      return createRequire(anchor).resolve(dependency)
    } catch (error) {
      if (error.code !== 'MODULE_NOT_FOUND') throw error
    }
  }
  throw Error('Harness MCP bridge was not found in the Desktop installation')
}

export async function apply(ctx) {
  // Every model call is answered by the harness: the pinned route when the owner
  // pinned one, otherwise the DSH selection. The runtime only receives a loopback
  // endpoint plus this process's token.
  const llm = createLlmBridge(ctx, {
    load: async () => import(pathToFileURL(resolveBridge(process.env, '@deepseek-ai/dsh-llm')).href),
  })
  let bridgeEnv = {}
  try {
    bridgeEnv = llm.env(await llm.listen())
    ctx.on('dispose', () => llm.close())
  } catch {
    llm.close()
  }
  const options = () => launchOptions(process.env, bridgeEnv)
  const mcp = await import(pathToFileURL(resolveBridge()).href)
  const fiber = ctx.plugin(mcp, options())
  await fiber.await()
  const protocol = await import(pathToFileURL(resolveBridge(process.env, '@deepseek-ai/dsh-typert-protocol')).href)
  await ctx.plugin(adminService(protocol, createAdminRunner(options),
    request => llm.catalog.read({ refresh: request?.refresh === true }))).await()
  // Re-read every assembly: a revoked or emptied snapshot stops injecting, and a
  // temporary instruction never lands here because it never enters the ledger.
  if (ctx.systemPrompt?.context) {
    ctx.systemPrompt.context({
      name: 'aimem:preferences',
      order: 130,
      text: () => preferenceContext(),
      interpolate: false,
    })
  }
}
