'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const React = require('react');
const TestRenderer = require('react-test-renderer');
const { act } = TestRenderer;

global.IS_REACT_ACT_ENVIRONMENT = true;

const filename = path.join(__dirname, 'client.cjs');
const code = fs.readFileSync(filename, 'utf8');

const status = {
  ok: true, version: '0.1.24', home: 'C:/tmp/aimem', db: true,
  memories: { active: 20, candidate: 4 }, active: 20, candidates: 4, evidence: 571,
  embedded_active: 20, embedding_model: 'bge', conflicts: 2,
  last_success_at: '2026-12-10T10:57:09+00:00', last_attempt_at: null, last_error: null,
  sources: ['dsh'], sync_days: 3,
  outlook: { enabled: true, folders: 9, history_from: null },
  llm: {
    enabled: false, allowed_sources: [], threshold: 0,
    model: {
      provider: 'deepseek-account', model: 'deepseek-flash',
      label: 'deepseek-account / deepseek-flash', source: 'dsh',
    },
    bridge: { available: true, reason: '' },
  },
};

function fakeReact() {
  return {
    createElement() { return null; },
    useCallback(fn) { return fn; },
    useEffect() {},
    useMemo(fn) { return fn(); },
    useRef() { return { current: undefined }; },
    useState(value) { return [value, () => {}]; },
  };
}

function loadPlugin(react) {
  const registrations = [];
  const requires = [];
  vm.runInNewContext(code, {
    window: { __ModuleLoader__: { load: registration => registrations.push(registration) } },
  }, { filename });
  assert.equal(registrations.length, 1);
  assert.equal(registrations[0].id, '@local/aimem-memory');
  const plugin = registrations[0].factory((spec) => {
    requires.push(spec);
    if (spec === 'react') return react;
    throw new Error('unexpected seed require: ' + spec);
  });
  return { plugin, requires };
}

function fakeContext(overrides = {}) {
  const sources = [];
  const registrations = [];
  const starts = [];
  let rpc = async () => ({ ok: true, value: { ok: true, result: status } });
  const ctx = {
    effect(fn) { return fn(); },
    inputTriggers: { registerSource(source) { sources.push(source); return () => {}; } },
    slots: {
      inject(name, callback) { callback(); return () => {}; },
      register(options, component) {
        registrations.push({ options, component });
        return { options, component };
      },
    },
    locale: {
      register() { return () => {}; },
      bind() { return key => (key === 'panel' ? '本地记忆' : key); },
    },
    connection: { rpc: { call: (...args) => rpc(...args) } },
    uiWorkspace: { startSession(...args) { starts.push(args); } },
    ...overrides,
  };
  return { ctx, sources, registrations, starts, setRpc: fn => { rpc = fn; } };
}

function request(fields) {
  return { query: 'aimem', position: 'leading', drilled: false, signal: new AbortController().signal, ...fields };
}

test('seed-only factory registers the @ source, main panel and sidebar entry', () => {
  const { plugin, requires } = loadPlugin(fakeReact());
  assert.deepEqual(requires, ['react'], 'client must request only the react seed');
  assert(plugin.inject.includes('uiWorkspace'));
  assert(plugin.inject.includes('slots'));
  const { ctx, sources, registrations } = fakeContext();
  plugin.apply(ctx);
  assert.equal(sources.length, 1, 'exactly one input source');
  assert.equal(sources[0].trigger, '@');
  assert.equal(registrations.filter(entry => entry.options.name === 'main').length, 1);
  const main = registrations.find(entry => entry.options.name === 'main');
  assert.equal(main.options.key, 'aimem');
  const side = registrations.find(entry => entry.options.name === 'sidebar.panellist');
  assert.equal(side.options.id, 'aimem');
  assert.equal(side.options.label(), '本地记忆');
});

test('@ source returns one candidate and inserts literal @aimem', async () => {
  const { plugin } = loadPlugin(fakeReact());
  const { ctx, sources } = fakeContext();
  plugin.apply(ctx);
  const source = sources[0];
  for (const [position, query] of [['leading', 'a'], ['inline', 'AiMe'], ['inline', 'aimem']]) {
    const candidates = await source.candidates({}, request({ query, position }));
    assert.equal(candidates.length, 1);
    assert.equal(candidates[0].name, 'aimem');
    assert.equal(candidates[0].label, '@aimem');
  }
  const [candidate] = await source.candidates({}, request({}));
  assert.equal(source.onPick({ candidate, action: 'pick' }).text, '@aimem ');
  assert.equal(source.onPick({ candidate, action: 'drill' }), undefined);
});

test('leaves bare @, other queries, quotes, drills and aborts alone', async () => {
  const { plugin } = loadPlugin(fakeReact());
  const { ctx, sources } = fakeContext();
  plugin.apply(ctx);
  const source = sources[0];
  const abort = new AbortController();
  abort.abort();
  for (const fields of [
    { query: '' }, { query: 'file' }, { query: 'aimem.json' }, { query: 'aimem/' },
    { quoted: true }, { drilled: true }, { signal: abort.signal },
  ]) {
    assert.equal((await source.candidates({}, request(fields))).length, 0);
  }
});

test('status RPC goes through aimem/admin and returns the result', async () => {
  const { plugin } = loadPlugin(fakeReact());
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const { api } = main.options.inject();
  const value = await api.status();
  assert.equal(value.active, 20);
  assert.equal(value.evidence, 571);
});

test('digest entries open a new session with the prompt and never submit', async () => {
  const { plugin } = loadPlugin(fakeReact());
  const { ctx, registrations, starts } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const { api } = main.options.inject();
  await api.startDigest('initialize', status);
  await api.startDigest('incremental', status);
  assert.equal(starts.length, 2);
  assert.equal(starts[0][1].whenDraftExists, 'replace');
  assert.match(starts[0][1].prompt, /初始化消化/);
  assert.match(starts[0][1].prompt, /回复示例/);
  assert.match(starts[1][1].prompt, /增量消化/);
  assert.match(starts[1][1].prompt, /sync_now\(include_outlook=true\)/);
});

test('panel renders status, saves the LLM form and opens the initialize draft', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations, starts, setRpc } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const { api } = main.options.inject();
  assert.equal((await api.status()).active, 20);

  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const text = JSON.stringify(tree.toJSON());
  assert.match(text, /本地记忆/);
  assert.match(text, /结论记忆/);
  assert.match(text, /571/);
  assert.match(text, /初始化消化/);
  assert.match(text, /增量消化/);

  const buttons = tree.root.findAllByType('button');
  const init = buttons.find(button => JSON.stringify(button.props.children).includes('初始化消化'));
  assert.ok(init, 'initialize button');
  await act(async () => { await init.props.onClick(); });
  assert.equal(starts.length, 1);
  assert.match(starts[0][1].prompt, /初始化消化/);

  assert.match(text, /deepseek-account \/ deepseek-flash/, 'panel shows the DSH model read-only');
  assert.equal(tree.root.findAllByType('input').filter(input => input.props.list).length, 0,
    'no provider or model datalist inputs remain');
  const checkboxes = tree.root.findAllByType('input').filter(input => input.props.type === 'checkbox');
  assert.equal(checkboxes.length, 2, 'only enabled and DSH-only remain');
  await act(async () => {
    checkboxes[0].props.onChange({ target: { checked: true } });
    checkboxes[1].props.onChange({ target: { checked: true } });
  });
  let saved;
  setRpc(async (_scope, _endpoint, payload) => {
    saved = payload.args.request.payload;
    return { ok: true, value: { ok: true, result: { llm: { ...status.llm, ...saved } } } };
  });
  const save = tree.root.findAllByType('button').find(button => JSON.stringify(button.props.children).includes('保存配置'));
  assert.ok(save, 'save button');
  await act(async () => { await save.props.onClick(); });
  assert.deepEqual(Object.keys(saved).sort(), ['allowed_sources', 'enabled', 'threshold']);
  assert.equal(saved.enabled, true);
  assert.deepEqual(Array.from(saved.allowed_sources), ['dsh']);
  setRpc(async () => ({ ok: true, value: { ok: true, result: status } }));
  console.log('client panel: ok');
});

test('an empty allowlist renders unchecked and saves the empty list', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const empty = {
    ...status,
    llm: { ...status.llm, enabled: true, allowed_sources: [] },
  };
  let saved;
  const api = {
    status: async () => empty,
    saveLlm: async payload => { saved = payload; return { ...empty.llm, ...payload }; },
    startDigest: async () => ({ message: '' }),
  };
  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const checkboxes = tree.root.findAllByType('input').filter(input => input.props.type === 'checkbox');
  assert.equal(checkboxes.length, 2);
  assert.equal(checkboxes[1].props.checked, false, 'empty allowlist must render unchecked');
  const save = tree.root.findAllByType('button').find(button => JSON.stringify(button.props.children).includes('保存配置'));
  await act(async () => { await save.props.onClick(); });
  assert.deepEqual(Array.from(saved.allowed_sources), []);
});

test('a host without the model bridge says so instead of asking for a key', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const degraded = {
    ...status,
    llm: {
      ...status.llm,
      model: { provider: '', model: '', label: '', source: 'dsh' },
      bridge: { available: false, reason: 'not_injected' },
    },
  };
  const api = {
    status: async () => degraded,
    saveLlm: async payload => payload,
    startDigest: async () => ({ message: '' }),
  };
  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const text = JSON.stringify(tree.toJSON());
  assert.match(text, /DSH 暂未提供可用模型/);
  assert.match(text, /not_injected/);
  assert.equal(tree.root.findAllByType('input').filter(input => input.props.type === 'password').length, 0,
    'no secret input exists');
});
