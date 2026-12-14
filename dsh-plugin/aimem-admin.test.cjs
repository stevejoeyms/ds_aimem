'use strict';

const assert = require('node:assert/strict');
const { existsSync } = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const { pathToFileURL } = require('node:url');

const moduleFile = path.join(__dirname, 'aimem-admin.js');
const python = process.env.AIMEM_TEST_PYTHON;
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
      { action: 'mailJob', payload: { id: 'a'.repeat(32), command: 'start' } },
      { action: 'mailJob', payload: { id: '../x', command: 'resume' } },
      { action: 'status', extra: 1 },
      { action: 'saveLlm', payload: { enabled: 'yes' } },
      { action: 'saveLlm', payload: { enabled: true, allowed_sources: ['email'] } },
      { action: 'saveLlm', payload: { enabled: true, threshold: 3 } },
      { action: 'saveLlm', payload: { enabled: true, threshold: 0.7 } },
      { action: 'saveLlm', payload: { enabled: true, provider: 'deepseek-account' } },
      { action: 'saveLlm', payload: { enabled: true, model: 'deepseek-flash' } },
      { action: 'saveLlm', payload: { enabled: true, model: { provider: '', model: 'deepseek-flash' } } },
      { action: 'saveLlm', payload: { enabled: true, model: { provider: 'deepseek-account' } } },
      { action: 'saveLlm', payload: { enabled: true, model: { provider: 'deepseek-account', model: 'a b' } } },
      { action: 'saveLlm', payload: { enabled: true, base_url: 'https://example.test/v1' } },
      { action: 'saveLlm', payload: { enabled: true, api_key: 'sk-x' } },
      { action: 'unknown' },
    ];
    for (const request of cases) {
      const reply = await handler.admin(invocation, request, signal);
      assert.equal(reply.error, 'invalid_request');
    }
    assert.equal(called, 0);
    handler.dispose();
  });

  test('the models action is owner-only, read-only and never starts Python', async () => {
    let runnerCalls = 0;
    const seen = [];
    const handler = mod.createAdminHandler(async () => { runnerCalls += 1; return { ok: true }; },
      async request => { seen.push(request); return { available: true, providers: [], selection: null }; });
    const guest = { principal: { kind: 'guest' }, signal };
    assert.equal((await handler.admin({ peer: guest }, { action: 'models' }, signal)).error, 'forbidden');
    assert.equal((await handler.admin(invocation, { action: 'models', extra: 1 }, signal)).error, 'invalid_request');
    assert.equal((await handler.admin(invocation,
      { action: 'models', refresh: 'x'.repeat(9000) }, signal)).error, 'invalid_request');
    const reply = await handler.admin(invocation, { action: 'models', refresh: true }, signal);
    assert.equal(reply.ok, true);
    assert.equal(reply.result.available, true);
    assert.deepEqual(seen, [{ refresh: true }]);
    assert.equal(runnerCalls, 0);
    handler.dispose();
  });

  test('a pin is forwarded to the runner exactly as given', async () => {
    let seen;
    const handler = mod.createAdminHandler(async (action, payload) => {
      seen = { action, payload };
      return { ok: true, llm: { enabled: true } };
    });
    const reply = await handler.admin(invocation, {
      action: 'saveLlm',
      payload: { enabled: true, model: { provider: 'deepseek-account', model: 'deepseek-flash' } },
    }, signal);
    assert.equal(reply.ok, true);
    assert.deepEqual(seen.payload.model, { provider: 'deepseek-account', model: 'deepseek-flash' });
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
    skip: !packagedRoot || !python || !existsSync(python) || !existsSync(pluginRuntime),
  }, async t => {
    const fs = require('node:fs');
    const dir = fs.mkdtempSync(path.join(require('node:os').tmpdir(), 'aimem-admin-'));
    const previous = { ...process.env };
    t.after(() => {
      for (const key of ['AIMEM_HOME', 'DSH_HOME']) {
        if (previous[key] === undefined) delete process.env[key];
        else process.env[key] = previous[key];
      }
      fs.rmSync(dir, { recursive: true, force: true });
    });
    process.env.AIMEM_HOME = path.join(dir, 'aimem');
    process.env.DSH_HOME = path.join(dir, 'dsh');
    const launch = () => ({ command: python, args: ['-I', '-S', '-B', pluginRuntime] });
    const run = mod.createAdminRunner(launch);
    const status = await run('status', undefined, signal);
    assert.equal(status.ok, true);
    assert.equal(status.version, require('./package.json').version);
    assert.deepEqual(Object.keys(status.llm).sort(),
      ['allowed_sources', 'bridge', 'default', 'enabled', 'incremental_ai', 'model', 'summary_since']);
    const written = await run('saveLlm', {
      enabled: true, allowed_sources: ['dsh'],
    }, signal);
    assert.equal(written.ok, true);
    assert.equal(written.llm.enabled, true);
    assert.equal(Object.hasOwn(written.llm, 'threshold'), false);
    assert.deepEqual(Array.from(written.llm.allowed_sources), ['dsh']);
    assert.equal(written.llm.model.source, 'dsh');
    assert.equal(Object.hasOwn(written.llm, 'has_api_key'), false);
    assert.equal(Object.hasOwn(written.llm, 'has_key'), false);
    const pinned = await run('saveLlm', {
      enabled: true, model: { provider: 'deepseek-account', model: 'deepseek-flash' },
    }, signal);
    assert.equal(pinned.llm.model.source, 'configured');
    assert.equal(pinned.llm.model.label, 'deepseek-account / deepseek-flash');
    const follow = await run('saveLlm', { enabled: false, model: null }, signal);
    assert.equal(follow.llm.model.source, 'dsh');
  });

  console.log('admin handler: ok');
})().catch(error => { console.error(error); process.exit(1); });
