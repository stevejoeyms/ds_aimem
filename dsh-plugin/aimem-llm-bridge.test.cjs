'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const { test } = require('node:test');
const { pathToFileURL } = require('node:url');

const moduleFile = path.join(__dirname, 'aimem-llm-bridge.js');

function fakeContext({
  provider = 'deepseek-account', model = 'deepseek-flash', llm = true,
  providers = [{ id: 'deepseek-account', name: 'DeepSeek Account' }],
  listModels = id => [{ provider: id, id: 'deepseek-flash', name: 'DeepSeek Flash' }],
} = {}) {
  const calls = [];
  const listCalls = [];
  const service = {
    prepareCall: async (config, signal) => {
      calls.push({ config, aborted: signal?.aborted === true });
      return {
        config,
        stream: async function* () {
          yield { type: 'text-delta', index: 0, text: '{"facts":' };
          yield { type: 'text-delta', index: 0, text: '[]}' };
          yield { type: 'block-end', index: 0, blockType: 'text' };
        },
      };
    },
    listProviders: () => providers,
    listModels: async id => {
      listCalls.push(id);
      return listModels(id);
    },
  };
  const defaultModel = {
    currentSelection: () => (provider && model ? { provider, model } : undefined),
  };
  const ctx = {
    get(name) {
      if (name === 'llm') return llm ? service : undefined;
      if (name === 'agentDefaultModel') return defaultModel;
      return undefined;
    },
  };
  return { ctx, calls, listCalls };
}

class FakeAssembler {
  constructor() { this.text = ''; }
  push(chunk) { if (chunk && chunk.type === 'text-delta') this.text += chunk.text; }
  blocks() { return this.text ? [{ type: 'text', text: this.text }] : []; }
  get finish() { return { kind: 'stop' }; }
}

const load = async () => ({
  createUserMessage: ({ content }) => ({ role: 'user', content }),
  BlockAssembler: FakeAssembler,
});

async function bridgeFor(options = {}, bridgeOptions = {}) {
  const mod = await import(pathToFileURL(moduleFile).href);
  const { ctx, calls, listCalls } = fakeContext(options);
  const bridge = mod.createLlmBridge(ctx, { load, ...bridgeOptions });
  const url = await bridge.listen();
  return { mod, bridge, url, calls, listCalls, ctx };
}

function call(url, token, body, pathname = '/chat', method = 'POST') {
  return fetch(url + pathname, {
    method,
    headers: {
      'content-type': 'application/json',
      ...token === undefined ? {} : { authorization: 'Bearer ' + token },
    },
    body: body === undefined ? undefined : JSON.stringify(body),
  }).then(async response => ({ status: response.status, body: await response.json() }));
}

(async () => {
  test('status and chat answer on the harness model', async () => {
    const { bridge, url, calls } = await bridgeFor();
    try {
      const status = await call(url, bridge.token, undefined, '/status', 'GET');
      assert.equal(status.body.ok, true);
      assert.equal(status.body.model.provider, 'deepseek-account');
      assert.equal(status.body.model.model, 'deepseek-flash');

      const reply = await call(url, bridge.token, {
        messages: [
          { role: 'system', content: 'be terse' },
          { role: 'user', content: 'digest this' },
        ],
        max_tokens: 500,
      });
      assert.equal(reply.body.ok, true);
      assert.equal(reply.body.content, '{"facts":[]}');
      assert.equal(reply.body.model.model, 'deepseek-flash');
      assert.equal(calls.length, 1);
      assert.equal(calls[0].config.provider, 'deepseek-account');
      assert.equal(calls[0].config.model, 'deepseek-flash');
      assert.equal(calls[0].config.maxTokens, 500);
    } finally {
      bridge.close();
    }
  });

  test('the per-process token is required', async () => {
    const { bridge, url } = await bridgeFor();
    try {
      assert.equal((await call(url, undefined, { messages: [{ role: 'user', content: 'x' }] })).status, 401);
      assert.equal((await call(url, 'wrong-token', { messages: [{ role: 'user', content: 'x' }] })).status, 401);
      assert.equal((await call(url, undefined, undefined, '/status', 'GET')).status, 401);
    } finally {
      bridge.close();
    }
  });

  test('a host without a selected model degrades instead of guessing', async () => {
    const { bridge, url, calls } = await bridgeFor({ provider: '', model: '' });
    try {
      const reply = await call(url, bridge.token, { messages: [{ role: 'user', content: 'x' }] });
      assert.equal(reply.body.ok, false);
      assert.equal(reply.body.error, 'no_model_selected');
      assert.equal(calls.length, 0);
    } finally {
      bridge.close();
    }
  });

  test('a host without the llm service reports no_llm_service', async () => {
    const { bridge, url } = await bridgeFor({ llm: false });
    try {
      const reply = await call(url, bridge.token, { messages: [{ role: 'user', content: 'x' }] });
      assert.equal(reply.body.ok, false);
      assert.equal(reply.body.error, 'no_llm_service');
    } finally {
      bridge.close();
    }
  });

  test('empty and unknown requests are refused', async () => {
    const { bridge, url } = await bridgeFor();
    try {
      const empty = await call(url, bridge.token, { messages: [] });
      assert.equal(empty.body.error, 'empty_request');
      assert.equal((await call(url, bridge.token, {}, '/nope')).status, 404);
      assert.equal((await call(url, bridge.token, { messages: [{ role: 'user', content: '' }] })).body.error,
        'empty_request');
      bridge.close();
      await assert.rejects(call(url, bridge.token, { messages: [{ role: 'user', content: 'x' }] }),
        'a closed bridge stops accepting connections');
    } finally {
      bridge.close();
    }
  });

  test('env carries the bridge and the selection, never a credential', async () => {
    const { bridge, url } = await bridgeFor();
    try {
      const env = bridge.env(url);
      assert.equal(env.AIMEM_LLM_BRIDGE_URL, url);
      assert.equal(env.AIMEM_LLM_BRIDGE_TOKEN, bridge.token);
      assert.equal(env.AIMEM_LLM_PROVIDER, 'deepseek-account');
      assert.equal(env.AIMEM_LLM_MODEL, 'deepseek-flash');
      assert.equal(Object.keys(env).length, 4);
    } finally {
      bridge.close();
    }
  });

  test('a valid pin overrides the harness selection for that call', async () => {
    const { bridge, url, calls } = await bridgeFor();
    try {
      const reply = await call(url, bridge.token, {
        messages: [{ role: 'user', content: 'digest' }],
        model: { provider: 'zai-coding-cn', model: 'glm-5.3' },
      });
      assert.equal(reply.body.ok, true);
      assert.equal(calls[0].config.provider, 'zai-coding-cn');
      assert.equal(calls[0].config.model, 'glm-5.3');
      assert.deepEqual(reply.body.model, { provider: 'zai-coding-cn', model: 'glm-5.3' });
    } finally {
      bridge.close();
    }
  });

  test('a malformed pin is refused instead of silently following DSH', async () => {
    const { bridge, url, calls } = await bridgeFor();
    try {
      const bodies = [
        { provider: '', model: 'glm-5.3' },
        { provider: 'zai-coding-cn', model: '' },
        { provider: 'zai coding', model: 'glm-5.3' },
        { provider: 'zai-coding-cn', model: 'glm 5.3' },
        { provider: 'zai-coding-cn', model: 'x'.repeat(200) },
        'zai-coding-cn/glm-5.3',
        ['zai-coding-cn', 'glm-5.3'],
      ];
      for (const model of bodies) {
        const reply = await call(url, bridge.token, {
          messages: [{ role: 'user', content: 'digest' }], model,
        });
        assert.equal(reply.body.ok, false, JSON.stringify(model));
        assert.equal(reply.body.error, 'invalid_model');
      }
      assert.equal(calls.length, 0, 'no model call happens for a bad pin');
    } finally {
      bridge.close();
    }
  });

  test('the catalog lists every valid provider and isolates a broken one', async () => {
    const { bridge, url, calls } = await bridgeFor({
      providers: [
        { id: 'deepseek-account', name: 'DeepSeek Account' },
        { id: 'broken', name: 'Broken' },
        { id: 'bad provider', name: 'Unsaveable' },
        { id: '', name: 'Empty' },
      ],
      listModels: id => id === 'broken'
        ? Promise.reject(new Error('catalog exploded'))
        : [
          { provider: id, id: 'deepseek-flash', name: 'DeepSeek Flash', badge: { text: 'new', tone: 'info' } },
          { provider: id, id: 'bad model', name: 'Unsaveable model' },
        ],
    });
    try {
      const reply = await call(url, bridge.token, undefined, '/models', 'GET');
      assert.equal(reply.status, 200);
      assert.equal(reply.body.ok, true);
      assert.equal(reply.body.available, true);
      assert.equal(reply.body.providers.length, 2);
      assert.equal(reply.body.providers[0].models.length, 1, 'a route the pin validator rejects is not offered');
      assert.equal(reply.body.providers[0].models[0].id, 'deepseek-flash');
      assert.deepEqual(reply.body.providers[0].models[0].badge, { text: 'new', tone: 'info' });
      assert.equal(reply.body.providers[1].error, 'unavailable');
      assert.deepEqual(reply.body.providers[1].models, []);
      assert.equal(reply.body.selection.provider, 'deepseek-account');
      assert.equal(calls.length, 0, 'listing the catalog never calls the model');
      assert.equal((await call(url, bridge.token, undefined, '/models', 'GET')).body.ok, true);
    } finally {
      bridge.close();
    }
  });

  test('the catalog is cached, refreshable and token-protected', async () => {
    const { bridge, url, listCalls } = await bridgeFor({}, { catalog: { ttlMs: 60000, timeoutMs: 2000 } });
    try {
      assert.equal((await call(url, bridge.token, undefined, '/models', 'GET')).body.ok, true);
      assert.equal(listCalls.length, 1);
      await call(url, bridge.token, undefined, '/models', 'GET');
      assert.equal(listCalls.length, 1, 'a second read is served from the cache');
      await call(url, bridge.token, undefined, '/models?refresh=1', 'GET');
      assert.equal(listCalls.length, 2, 'refresh bypasses the cache');
      assert.equal((await call(url, undefined, undefined, '/models', 'GET')).status, 401);
    } finally {
      bridge.close();
    }
  });

  test('a host without the llm service reports an empty catalog', async () => {
    const { bridge, url } = await bridgeFor({ llm: false });
    try {
      const reply = await call(url, bridge.token, undefined, '/models', 'GET');
      assert.equal(reply.body.ok, true);
      assert.equal(reply.body.available, false);
      assert.equal(reply.body.reason, 'no_llm_service');
      assert.deepEqual(reply.body.providers, []);
    } finally {
      bridge.close();
    }
  });

  test('a refresh wins over an in-flight read and keeps its own result', async () => {
    const pending = [];
    const { bridge, url, listCalls } = await bridgeFor({
      listModels: () => new Promise(resolve => pending.push(resolve)),
    }, { catalog: { ttlMs: 60000, timeoutMs: 2000 } });
    try {
      const first = call(url, bridge.token, undefined, '/models', 'GET');
      await new Promise(resolve => setTimeout(resolve, 20));
      const second = call(url, bridge.token, undefined, '/models?refresh=1', 'GET');
      await new Promise(resolve => setTimeout(resolve, 20));
      assert.equal(pending.length, 2, 'refresh starts its own load');
      pending[0]([{ provider: 'deepseek-account', id: 'old-model', name: 'Old' }]);
      pending[1]([{ provider: 'deepseek-account', id: 'new-model', name: 'New' }]);
      const [stale, fresh] = await Promise.all([first, second]);
      assert.equal(stale.body.providers[0].models[0].id, 'old-model');
      assert.equal(fresh.body.providers[0].models[0].id, 'new-model');
      const cached = await call(url, bridge.token, undefined, '/models', 'GET');
      assert.equal(cached.body.providers[0].models[0].id, 'new-model', 'the fresh result is what stays cached');
      assert.equal(listCalls.length, 2);
    } finally {
      bridge.close();
    }
  });

  console.log('llm bridge: ok');
})().catch(error => { console.error(error); process.exit(1); });
