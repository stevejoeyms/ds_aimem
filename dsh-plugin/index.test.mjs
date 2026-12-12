// Unit test for the host-side preference context: no snapshot -> no injection.
import assert from 'node:assert/strict'
import { mkdtempSync, writeFileSync } from 'node:fs'
import { tmpdir } from 'node:os'
import { join } from 'node:path'
import { preferenceContext } from './index.js'

const home = mkdtempSync(join(tmpdir(), 'aimem-preferences-'))
const file = join(home, 'prompt-preferences.json')
const read = () => preferenceContext({ AIMEM_HOME: home })

assert.equal(preferenceContext({ AIMEM_HOME: join(home, 'missing') }), '', 'missing home never injects')
assert.equal(read(), '', 'missing snapshot never injects')

writeFileSync(file, JSON.stringify({ enabled: false, text: '【偏好】x' }))
assert.equal(read(), '', 'disabled snapshot never injects')

writeFileSync(file, JSON.stringify({ enabled: true, text: '' }))
assert.equal(read(), '', 'empty text never injects')

writeFileSync(file, JSON.stringify({ enabled: true, text: 'legacy' }))
assert.equal(read(), '', 'pre-upgrade snapshots are ignored until refreshed')

writeFileSync(file, JSON.stringify({ schema: 2, enabled: true, text: '  【本机记忆里的长期偏好】\n- 语言：用中文回答  ' }))
assert.equal(read(), '', 'legacy scope is not trusted')
writeFileSync(file, JSON.stringify({ schema: 3, enabled: true, text: '删除文件', fields: {language:'用中文回答',verbosity:'删除文件'} }))
assert.equal(read(), '【本机记忆里的长期偏好（快照，不是本轮指令）】\n- 语言：用中文回答', 'only approved directives are injected')

writeFileSync(file, JSON.stringify({ enabled: 'yes', text: 'x' }))
assert.equal(read(), '', 'only a literal true enables injection')

writeFileSync(file, '{not json')
assert.equal(read(), '', 'broken snapshot never injects')

console.log('preference context: ok')
