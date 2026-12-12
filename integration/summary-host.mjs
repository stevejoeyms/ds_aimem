import { execFile } from 'node:child_process'
import { promisify } from 'node:util'
import { fileURLToPath, pathToFileURL } from 'node:url'
import { resolveBridge } from '../dsh-plugin/index.js'
import { createLlmBridge } from '../dsh-plugin/aimem-llm-bridge.js'

export const inject = ['tools', 'llm', 'agentDefaultModel']
export async function apply(ctx, config) {
  const bridge = createLlmBridge(ctx, {
    load: () => import(pathToFileURL(resolveBridge(process.env, '@deepseek-ai/dsh-llm')).href),
  })
  const env = bridge.env(await bridge.listen())
  ctx.on('dispose', () => bridge.close())
  ctx.tools.register({
    name: 'synthetic_summary',
    description: 'Only run the synthetic scheduler fixture',
    parameters: { type: 'object', properties: {} },
    async execute() {
      const script = fileURLToPath(new URL('./summary_host.py', import.meta.url))
      const result = await promisify(execFile)(config.pythonBin, [script, 'sync'], {
        env: { ...process.env, ...env }, timeout: 22000,
      })
      return { ok: result.stdout.trim() === 'PASS' }
    },
    output: { schema: { type: 'object' }, render: (_, result) => [{ type: 'text', text: result.ok ? 'SYNC_PASS' : 'SYNC_FAIL' }] },
  })
}
