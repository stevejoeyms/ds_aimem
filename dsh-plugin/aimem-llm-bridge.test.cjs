'use strict';

const assert = require('node:assert/strict');
const path = require('node:path');
const { test } = require('node:test');
const { pathToFileURL } = require('node:url');

const moduleFile = path.join(__dirname, 'aimem-llm-bridge.js');

function fakeContext({ provider = 'deepseek-account', model = 'deepseek-flash', llm = true } = {}) {
  const calls = [];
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
  return { ctx, calls };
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

async function bridgeFor(options = {}) {
  const mod = await import(pathToFileURL(moduleFile).href);
  const { ctx, calls } = fakeContext(options);
  const bridge = mod.createLlmBridge(ctx, { load });
  const url = await bridge.listen();
  return { mod, bridge, url, calls, ctx };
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

  console.log('llm bridge: ok');
})().catch(error => { console.error(error); process.exit(1); });
