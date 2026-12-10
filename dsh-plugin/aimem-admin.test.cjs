'use strict';

const assert = require('node:assert/strict');
const { existsSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const { pathToFileURL } = require('node:url');

const moduleFile = path.join(__dirname, 'aimem-admin.js');
const python = 'C:/dshpkg/DSH-Portable/app/resources/runtime/primary-runtime/dependencies/python/python.exe';
const packagedRoot = process.env.AIMEM_PACKAGED_ROOT;
const pluginRuntime = packagedRoot ? path.join(packagedRoot, 'plugin_runtime.py') : '';

(async () => {
  const mod = await import(pathToFileURL(moduleFile).href);
  const peer = { principal: { kind: 'owner' }, signal: new AbortController().signal };
  const signal = new AbortController().signal;
  const invocation = { peer };

  test('non-owner is rejected before any runner call', async () => {
    let called = 0;
    const handler = mod.createAdminHandler(async () => { called += 1; return { ok: true }; });
    const guest = { principal: { kind: 'guest' }, signal };
    const reply = await handler.admin({ peer: guest }, { action: 'status' }, signal);
    assert.equal(reply.error, 'forbidden');
    assert.equal(called, 0);
    handler.dispose();
  });

  test('invalid payloads are rejected without reaching the runner', async () => {
    let called = 0;
    const handler = mod.createAdminHandler(async () => { called += 1; return { ok: true }; });
    const cases = [
      { action: 'status', extra: 1 },
      { action: 'saveLlm', payload: { enabled: 'yes' } },
      { action: 'saveLlm', payload: { enabled: true, provider: 'p', model: 'm', allowed_sources: ['email'] } },
      { action: 'saveLlm', payload: { enabled: true, provider: 'p', model: 'm', threshold: 3 } },
      { action: 'saveLlm', payload: { enabled: true, provider: 'p', model: 'm', base_url: 42 } },
      { action: 'unknown' },
    ];
    for (const request of cases) {
      const reply = await handler.admin(invocation, request, signal);
      assert.equal(reply.error, 'invalid_request');
    }
    assert.equal(called, 0);
    handler.dispose();
  });

  test('one call at a time returns busy', async () => {
    let release;
    const handler = mod.createAdminHandler(() => new Promise(resolve => { release = () => resolve({ ok: true }); }));
    const first = handler.admin(invocation, { action: 'status' }, signal);
    const second = await handler.admin(invocation, { action: 'status' }, signal);
    assert.equal(second.error, 'busy');
    release();
    await first;
    handler.dispose();
  });

  test('real runner reads status and writes the LLM block', {
    skip: !packagedRoot || !existsSync(python) || !existsSync(pluginRuntime),
  }, async () => {
    process.env.AIMEM_HOME = 'C:/Users/24029/Desktop/TMP_DSH/work/aimem-test-home';
    process.env.DSH_HOME = 'C:/Users/24029/.dsh';
    const launch = () => ({ command: python, args: ['-I', '-S', '-B', pluginRuntime] });
    const run = mod.createAdminRunner(launch);
    const status = await run('status', undefined, signal);
    assert.equal(status.ok, true);
    assert.equal(status.version, '0.1.23');
    const written = await run('saveLlm', {
      enabled: true, provider: 'openrouter', model: 'deepseek/deepseek-chat',
      base_url: 'https://openrouter.ai/api/v1', allowed_sources: ['dsh'], threshold: 0.7,
    }, signal);
    assert.equal(written.ok, true);
    assert.equal(written.llm.threshold, 0.7);
    assert.equal(written.llm.has_api_key, true);
  });

  console.log('admin handler: ok');
})().catch(error => { console.error(error); process.exit(1); });
