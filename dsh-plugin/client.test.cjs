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
  ok: true, version: '0.1.26', home: 'C:/tmp/aimem', db: true,
  memories: { active: 20, candidate: 4 }, active: 20, candidates: 4, evidence: 571,
  embedded_active: 20, embedding_model: 'bge', conflicts: 2,
  last_success_at: '2026-12-10T10:57:09+00:00', last_attempt_at: null, last_error: null,
  sources: ['dsh'], sync_days: 3,
  outlook: { enabled: true, folders: 9, history_from: null },
  llm: {
    enabled: false, allowed_sources: [],
    model: {
      provider: 'deepseek-account', model: 'deepseek-flash',
      label: 'deepseek-account / deepseek-flash', source: 'dsh',
    },
    default: {
      provider: 'deepseek-account', model: 'deepseek-flash',
      label: 'deepseek-account / deepseek-flash',
    },
    bridge: { available: true, reason: '' },
  },
};

const catalog = {
  available: true,
  selection: { provider: 'deepseek-account', model: 'deepseek-flash' },
  providers: [
    {
      id: 'deepseek-account', name: 'DeepSeek Account',
      models: [
        { id: 'deepseek-flash', name: 'DeepSeek Flash' },
        { id: 'deepseek-reasoner', name: 'DeepSeek Reasoner' },
      ],
    },
    {
      id: 'zai-coding-cn', name: 'ZAI Coding',
      models: [{ id: 'glm-5.3', name: 'GLM 5.3' }],
    },
  ],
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
  let rpc = async (_scope, _endpoint, payload) => {
    const action = payload && payload.args && payload.args.request && payload.args.request.action;
    if (action === 'models') return { ok: true, value: { ok: true, result: catalog } };
    return { ok: true, value: { ok: true, result: status } };
  };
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
  const snapshot = { ...status, last_success_at: null };
  await api.startDigest('initialize', snapshot);
  await api.startDigest('incremental', snapshot);
  assert.equal(starts.length, 2);
  assert.equal(starts[0][1].whenDraftExists, 'replace');
  const init = starts[0][1].prompt;
  const incr = starts[1][1].prompt;
  assert.match(init, /本次是否用 AI 总结历史对话/);
  assert.match(init, /今后新增对话是否自动用 AI 总结/);
  assert.match(init, /仅当我选邮件/);
  assert.match(init, /经典 Outlook.*先跳过.*1 个、3 个、5 个.*自定义.*pick_count.*不自动重试/);
  assert.match(init, /mail.background=true/);
  assert.doesNotMatch(init, /mail\.pick=true|多选框/);
  assert.match(init, /Jira .*Confluence/);
  assert.match(init, /等我确认/);
  assert.match(incr, /立即同步/);
  assert.match(incr, /跳过 Outlook/);
  assert.doesNotMatch(init + incr, /configure_llm|sync_now|schedule_create|include_outlook/);
  for (const prompt of [init, incr]) {
    assert.doesNotMatch(prompt, /CAC/, 'no customer name');
    assert.doesNotMatch(prompt, /20\d\d-\d\d-\d\d/, 'no hard-coded date');
    assert.doesNotMatch(prompt, /09:00/, 'no hard-coded schedule time');
    assert.doesNotMatch(prompt, /\$python/, 'no invented shell command');
    assert.doesNotMatch(prompt, /A\. /, 'no lettered questionnaire');
  }
});

test('panel lists the DSH catalog and saves follow or a pinned model', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations, starts, setRpc } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const { api } = main.options.inject();
  const sent = [];
  const saves = [];
  setRpc(async (_scope, _endpoint, payload) => {
    const request = payload.args.request;
    sent.push(request);
    if (request.action === 'models') return { ok: true, value: { ok: true, result: catalog } };
    if (request.action === 'saveLlm') {
      saves.push(request.payload);
      return { ok: true, value: { ok: true, result: { llm: { ...status.llm, ...request.payload } } } };
    }
    return { ok: true, value: { ok: true, result: status } };
  });

  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const text = JSON.stringify(tree.toJSON());
  assert.match(text, /本地记忆/);
  assert.match(text, /结论记忆/);
  assert.match(text, /571/);
  assert.match(text, /设置记忆/);
  assert.match(text, /立即同步/);
  assert.match(text, /跟随 DSH 当前模型（deepseek-account \/ deepseek-flash）/);
  assert.doesNotMatch(text, /自动晋级阈值/, 'the promotion threshold is no longer a panel field');
  assert.match(text, /开启后，同步时会自动提炼关键决定与偏好/, 'LLM toggle copy is concise');

  const select = tree.root.findByType('select');
  assert.equal(select.props.value, 'follow', 'the unset pin follows the DSH selection');
  const optionValues = tree.root.findAllByType('option').map(option => String(option.props.value));
  for (const value of ['follow', 'deepseek-account|deepseek-flash', 'deepseek-account|deepseek-reasoner',
    'zai-coding-cn|glm-5.3']) {
    assert.ok(optionValues.includes(value), 'catalog option ' + value);
  }

  const refresh = tree.root.findAllByType('button').find(button => JSON.stringify(button.props.children).includes('刷新列表'));
  assert.ok(refresh, 'catalog refresh button');
  await act(async () => { await refresh.props.onClick(); });
  assert.ok(sent.some(request => request.action === 'models' && request.refresh === true),
    'refresh asks the harness for a fresh catalog');

  const buttons = tree.root.findAllByType('button');
  const init = buttons.find(button => JSON.stringify(button.props.children).includes('设置记忆'));
  assert.ok(init, 'initialize button');
  await act(async () => { await init.props.onClick(); });
  assert.equal(starts.length, 1);
  assert.match(starts[0][1].prompt, /设置本地记忆/);

  assert.equal(tree.root.findAllByType('input').filter(input => input.props.list).length, 0,
    'no provider or model datalist inputs remain');
  assert.equal(tree.root.findAllByType('input').filter(input => input.props.type === 'password').length, 0,
    'no secret input exists');
  const checkboxes = tree.root.findAllByType('input').filter(input => input.props.type === 'checkbox');
  assert.equal(checkboxes.length, 1, 'only enabled checkbox remains');
  await act(async () => {
    checkboxes[0].props.onChange({ target: { checked: true } });
  });
  let save = tree.root.findAllByType('button').find(button => JSON.stringify(button.props.children).includes('保存配置'));
  assert.ok(save, 'save button');
  await act(async () => { await save.props.onClick(); });
  assert.deepEqual(Object.keys(saves[0]).sort(), ['enabled', 'model']);
  assert.equal(saves[0].model, null, 'following DSH clears any pin');
  assert.equal(saves[0].enabled, true);

  await act(async () => {
    tree.root.findByType('select').props.onChange({ target: { value: 'zai-coding-cn|glm-5.3' } });
  });
  save = tree.root.findAllByType('button').find(button => JSON.stringify(button.props.children).includes('保存配置'));
  await act(async () => { await save.props.onClick(); });
  assert.deepEqual(JSON.parse(JSON.stringify(saves[1].model)),
    { provider: 'zai-coding-cn', model: 'glm-5.3' },
    'an explicit pick is saved as a provider/model pin');
  console.log('client panel: ok');
});

test('an empty allowlist shows read-only notice, omits grants, and renders no per-source checkboxes', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const empty = {
    ...status,
    summary_sources: ['dsh', 'claude_code', 'codex'],
    llm: { ...status.llm, enabled: true, allowed_sources: [], incremental_ai: true, summary_since: '2026-12-13T10:00:00+00:00' },
  };
  let saved;
  const api = {
    status: async () => empty,
    models: async () => catalog,
    saveLlm: async payload => { saved = payload; return { ...empty.llm, ...payload }; },
    startDigest: async () => ({ message: '' }),
  };
  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const rendered = JSON.stringify(tree.toJSON());
  const checkboxes = tree.root.findAllByType('input').filter(input => input.props.type === 'checkbox');
  assert.equal(checkboxes.length, 1);
  assert.equal(rendered.includes('会话发送给消化模型'), false);
  assert.match(rendered, /当前未授权外发来源/);
  assert.match(rendered, /当前记忆范围/);
  assert.match(rendered, /自动 AI 总结/);
  const save = tree.root.findAllByType('button').find(button => JSON.stringify(button.props.children).includes('保存配置'));
  await act(async () => { await save.props.onClick(); });
  assert.deepEqual(Object.keys(saved).sort(), ['enabled', 'model']);
});

test('a host without a model service says so instead of asking for a key', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const degraded = {
    ...status,
    llm: {
      ...status.llm,
      model: { provider: '', model: '', label: '', source: 'dsh' },
      default: { provider: '', model: '', label: '' },
      bridge: { available: false, reason: 'not_injected' },
    },
  };
  const api = {
    status: async () => degraded,
    models: async () => ({ available: false, reason: 'no_llm_service', providers: [], selection: null }),
    saveLlm: async payload => payload,
    startDigest: async () => ({ message: '' }),
  };
  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const text = JSON.stringify(tree.toJSON());
  assert.match(text, /当前宿主没有可读的模型目录（no_llm_service）/);
  assert.match(text, /跟随 DSH 当前模型/);
  assert.equal(tree.root.findAllByType('input').filter(input => input.props.type === 'password').length, 0,
    'no secret input exists');
});

test('a pin missing from the catalog stays visible and selectable', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const pinned = {
    ...status,
    llm: {
      ...status.llm,
      enabled: true,
      model: {
        provider: 'openrouter', model: 'deepseek/deepseek-chat',
        label: 'openrouter / deepseek/deepseek-chat', source: 'configured',
      },
    },
  };
  const api = {
    status: async () => pinned,
    models: async () => catalog,
    saveLlm: async payload => payload,
    startDigest: async () => ({ message: '' }),
  };
  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  const select = tree.root.findByType('select');
  assert.equal(select.props.value, 'openrouter|deepseek/deepseek-chat');
  const choices = tree.root.findAllByType('option')
    .map(option => [String(option.props.value), JSON.stringify(option.props.children)]);
  const orphan = choices.find(([value]) => value === 'openrouter|deepseek/deepseek-chat');
  assert.ok(orphan, 'the pinned route keeps its option');
  assert.match(orphan[1], /不在当前列表/);
});

test('status surfaces stale runtime and the latest mail run with expandable failures', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const stale = {
    ...status,
    stale_runtime: true,
    code_fingerprint: 'running123',
    disk_fingerprint: 'disk456',
    outlook: {
      ...status.outlook,
      last_run: {
        status: 'partial', windows_total: 12, windows_done: 8, windows_failed: 1,
        caught_up: 4, folders_pending: 5, remaining_days: { Inbox: 12.5, Archive: 2 },
        est_rounds_remaining: 3, errors: 1, new: 7, dense_windows: 2, wall_ms: 12500,
        failures: [{ folder: 'Inbox', kind: 'timeout', error: 'request timed out' }],
      },
    },
  };
  const api = {
    status: async () => stale,
    models: async () => catalog,
    saveLlm: async payload => payload,
    startDigest: async () => ({ message: '' }),
  };
  let tree;
  await act(async () => {
    tree = TestRenderer.create(React.createElement(main.component, { api }));
  });
  let text = JSON.stringify(tree.toJSON());
  assert.match(text, /插件代码在本进程启动后被修改/);
  assert.match(text, /running123/);
  assert.match(text, /disk456/);
  assert.match(text, /最近邮件同步/);
  assert.match(text, /窗口 8\/12/);
  assert.match(text, /剩余约 12\.5 天历史/);
  assert.doesNotMatch(text, /历史已追平/);
  assert.match(text, /密集窗口 2/);
  assert.doesNotMatch(text, /request timed out/);

  const failures = tree.root.findAllByType('button')
    .find(button => JSON.stringify(button.props.children).includes('展开失败明细'));
  assert.ok(failures);
  await act(async () => { failures.props.onClick(); });
  text = JSON.stringify(tree.toJSON());
  assert.match(text, /request timed out/);
  assert.match(text, /收起失败明细/);
});

test('model-only save leaves multi-source grants untouched', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const data = {...status, llm:{...status.llm,enabled:true,allowed_sources:['dsh','codex']}};
  let tree, saved;
  const api = {status:async()=>data,models:async()=>catalog,saveLlm:async p=>{saved=p;return data.llm;}};
  await act(async()=>{tree=TestRenderer.create(React.createElement(main.component,{api}));});
  await act(async()=>{tree.root.findByType('select').props.onChange({target:{value:'zai-coding-cn|glm-5.3'}});});
  const save=tree.root.findAllByType('button').find(b=>b.props.children==='保存配置');
  await act(async()=>{await save.props.onClick();});
  assert.equal(saved.model.model,'glm-5.3');
  assert.equal(Object.hasOwn(saved,'allowed_sources'),false);
  assert.equal(Object.hasOwn(saved,'allow_dsh'),false);
  assert.match(JSON.stringify(tree.toJSON()),/codex/);
});

test('client.js classic script matches client.cjs and package.json DSH 0.3 metadata', () => {
  const jsPath = path.join(__dirname, 'client.js');
  const jsCode = fs.readFileSync(jsPath, 'utf8');
  assert.equal(jsCode, code, 'client.js must be byte-identical to client.cjs');
  const pkg = JSON.parse(fs.readFileSync(path.join(__dirname, 'package.json'), 'utf8'));
  assert.equal(pkg.exports['./client'], './client.js');
  assert.equal(pkg.exports['./client.js'], './client.js');
  assert.ok(pkg.files.includes('client.js'));
  assert.equal(pkg.engines.dsh, '>=0.2.2-rc.5 || >=0.3.0-rc.1');

  let registered = null;
  const sandbox = {
    window: { __ModuleLoader__: { load(entry) { registered = entry; } } },
    setTimeout,
  };
  vm.runInNewContext(jsCode, sandbox, { filename: jsPath });
  const plugin = registered.factory(id => {
    if (id === 'react') return React;
    throw new Error('unexpected require: ' + id);
  });
  const { ctx, sources, registrations } = fakeContext();
  plugin.apply(ctx);
  assert.ok(registrations.find(entry => entry.options.name === 'main'));
  assert.ok(registrations.find(entry => entry.options.name === 'sidebar.panellist'));
  assert.ok(sources.find(entry => entry.trigger === '@'));
});

test('ScopeBox distinguishes empty sources, all-history floor, and legacy incremental_ai default', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const legacy = {
    ...status,
    sources: [],
    outlook: { enabled: true, folders: 2, selected_folders: 1, history: { mode: 'all', from: '2025-01-01' } },
    llm: { ...status.llm, enabled: true, allowed_sources: ['dsh'], incremental_ai: null },
  };
  const api = { status: async () => legacy, models: async () => catalog, saveLlm: async p => p };
  let tree;
  await act(async () => { tree = TestRenderer.create(React.createElement(main.component, { api })); });
  const text = JSON.stringify(tree.toJSON());
  assert.match(text, /未选会话来源/);
  assert.match(text, /全部历史（自 2025-01-01 起）/);
  assert.match(text, /跟随模型与外发授权（未单独关闭）/);
});

test('mail initialization shows durable progress and controls the displayed job only', async () => {
  const { plugin } = loadPlugin(React);
  const { ctx, registrations } = fakeContext();
  plugin.apply(ctx);
  const main = registrations.find(entry => entry.options.name === 'main');
  const job = { id: 'a'.repeat(32), state: 'paused', rounds: 2, new: 777, pending: 3 };
  const calls = [];
  const api = {
    status: async () => ({ ...status, initialization: job }),
    models: async () => catalog,
    mailJob: async payload => {
      calls.push(payload);
      return { initialization: { ...job, state: 'cancelled' } };
    },
  };
  let tree;
  await act(async () => { tree = TestRenderer.create(React.createElement(main.component, { api })); });
  assert.match(JSON.stringify(tree.toJSON()), /已暂停.*777.*剩余 3/);
  const cancel = tree.root.findAllByType('button').find(b => b.props.children === '取消初始化');
  await act(async () => { await cancel.props.onClick(); });
  assert.equal(JSON.stringify(calls), JSON.stringify([{ id: job.id, command: 'cancel' }]));
  assert.match(JSON.stringify(tree.toJSON()), /已取消/);
  await act(async () => { tree.unmount(); });
});
