'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const {test} = require('node:test');
const vm = require('node:vm');
let JSDOM = null;
try {
  ({JSDOM} = require(require.resolve('jsdom', {paths: [__dirname, path.resolve(__dirname, '..')]})));
} catch (err) {
  if (!err || err.code !== 'MODULE_NOT_FOUND') throw err;
}
if (!JSDOM) {
  test('document panel UI tests (jsdom not installed; run npm install in dsh-plugin)', {skip: 'jsdom not installed'}, () => {});
  return;
}

const tick = () => new Promise(resolve => setImmediate(resolve));
const good = value => ({ok: true, value});
const available = good({ok: true, result: {available: true}});
const quote = '<img src=x onerror=alert(1)> Thursday';

function fixture(t, handle = () => available) {
  const dom = new JSDOM('<main><textarea>original draft</textarea></main>', {runScripts: 'outside-only'});
  const {window} = dom;
  const {document} = window;
  window.HTMLDialogElement.prototype.showModal ??= function () { this.open = true; };
  window.HTMLDialogElement.prototype.close ??= function () { this.open = false; };
  window.alert = () => assert.fail('Unexpected panel open error');
  const modules = [];
  window.__ModuleLoader__ = {load: row => modules.push(row)};
  for (const filename of ['client.cjs', 'document-panel.cjs']) {
    vm.runInContext(fs.readFileSync(path.join(__dirname, filename), 'utf8'), dom.getInternalVMContext(), {filename});
  }
  assert.equal(modules[1].chunk, 'client.document-panel.js');
  let chunks = 0;
  const plugin = modules[0].factory({async: async filename => {
    assert.equal(filename, './client.document-panel.js');
    chunks += 1;
    return modules[1].factory();
  }});
  const calls = [];
  const sources = [];
  const disposers = [];
  let generation;
  plugin.apply({
    inputTriggers: {registerSource(source) { sources.push(source); return () => sources.splice(sources.indexOf(source), 1); }},
    connection: {
      generation: {subscribe(listener) { generation = listener; return () => {generation = undefined;}; }},
      rpc: {call(channel, method, body, signal) {
        assert.equal(channel, '/api');
        assert.equal(method, 'aimem/documents');
        const copy = JSON.parse(JSON.stringify(body));
        const payload = copy.args.request;
        assert.deepEqual(copy, {args: {request: payload}});
        calls.push({payload, signal});
        return handle(payload, signal);
      }},
    },
    effect(fn) { disposers.push(fn()); },
  });
  const dispose = () => disposers.splice(0).reverse().forEach(fn => fn());
  t.after(() => {dispose(); window.close();});
  const source = sources.find(row => row.trigger === '/');
  const candidates = (fields = {}) => source.candidates({}, {query: 'aimem-doc', position: 'leading', signal: new AbortController().signal, ...fields});
  const pick = (candidate, fields = {}) => source.onPick({candidate, action: 'pick', via: 'menu', position: 'leading', ...fields});
  const open = async () => {
    const [row] = await candidates();
    assert(row);
    assert.equal(pick(row), 'handled');
    await tick();
    const el = document.querySelector('dialog');
    assert(el?.open);
    return el;
  };
  return {window, document, sources, source, candidates, pick, open, calls, chunks: () => chunks, dispose, reset: () => generation()};
}

const field = (modal, label) => [...modal.querySelectorAll('label')].find(el => el.textContent.startsWith(label)).querySelector('input');
const button = (modal, name) => [...modal.querySelectorAll('button')].find(el => el.textContent === name);
const fillProject = modal => {
  field(modal, '本机独立').value = 'C:\\evidence';
  field(modal, '项目名').value = 'Synthetic';
};
const choose = (f, modal, mode) => {
  const select = modal.querySelector('select');
  select.value = mode;
  select.dispatchEvent(new f.window.Event('change', {bubbles: true}));
};
const actions = f => f.calls.map(call => call.payload.action);

test('only an authorized menu selection opens a lazy panel, not a session command', async t => {
  let authorized = false;
  const f = fixture(t, () => authorized ? available : {ok: false});
  for (const fields of [{query: ''}, {query: 'help'}, {position: 'inline'}, {quoted: true}, {drilled: true}]) {
    assert.equal((await f.candidates(fields)).length, 0);
  }
  assert.equal(f.calls.length, 0);
  assert.equal((await f.candidates()).length, 0);
  authorized = true;
  const [row] = await f.candidates();
  assert.equal(f.pick(row, {via: 'typed'}), undefined);
  assert.equal(f.pick({...row}), undefined);
  authorized = false;
  assert.equal(f.pick(row), 'handled');
  await tick();
  assert.equal(f.chunks(), 0);
  authorized = true;
  await f.open();
  assert.equal(f.chunks(), 1);
  assert.equal(f.document.querySelector('textarea').value, 'original draft');
  assert.equal(f.source.matchClaim, undefined);
  f.dispose();
  assert.equal(f.document.querySelector('dialog'), null);
  assert.equal(f.sources.length, 0);
});

test('escaped spreadsheet preview requires a separate token-bearing confirmation', async t => {
  const f = fixture(t, ({action}) => action === 'availability' ? available : action === 'file'
    ? good({ok: true, token: 'opaque', result: {excerpts: [{locator: 'sheet:UAT!A1', quote}]}})
    : good({ok: true, result: {candidate_ids: ['new-id']}}));
  const modal = await f.open();
  fillProject(modal);
  field(modal, '本机文件').value = 'C:\\example.xlsx';
  field(modal, 'Excel').value = '1 1 1 20 12';
  button(modal, '预览').click();
  await tick();
  assert.deepEqual(f.calls[2].payload, {action: 'file', path: 'C:\\example.xlsx', store: 'C:\\evidence', project: 'Synthetic', xlsx_window: [1, 1, 1, 20, 12]});
  assert.equal(modal.querySelector('blockquote').textContent, quote);
  assert.equal(modal.querySelector('img'), null);
  assert(!modal.textContent.includes('opaque'));
  assert.deepEqual(actions(f), ['availability', 'availability', 'file']);
  const confirm = button(modal, '确认保存所示摘录');
  confirm.click();
  confirm.click();
  await tick();
  assert.deepEqual(f.calls.at(-1).payload, {action: 'commit', token: 'opaque'});
  assert.equal(actions(f).filter(action => action === 'commit').length, 1);
  assert.match(modal.textContent, /new-id/);
});

test('directory preview is discarded on editing; search uses at most three citations', async t => {
  const f = fixture(t, ({action}) => action === 'availability' ? available : action === 'directory'
    ? good({ok: true, token: 'old', result: {additions: [{name: '<b>file</b>'}], changed: [], unchanged: [], removed: ['old.pdf']}})
    : good({ok: true, result: {citations: Array.from({length: 5}, (_, i) => ({locator: 'line:' + i, excerpt: quote, memory_id: String(i)}))}}));
  const modal = await f.open();
  choose(f, modal, 'directory');
  fillProject(modal);
  field(modal, '本机目录').value = 'C:\\docs';
  button(modal, '预览').click();
  await tick();
  const confirm = button(modal, '确认保存新增和变更的摘录');
  assert(!confirm.parentElement.hidden);
  assert.match(modal.textContent, /<b>file<\/b>/);
  assert.match(modal.textContent, /old.pdf/);
  assert.equal(modal.querySelector('b'), null);
  field(modal, '项目名').dispatchEvent(new f.window.Event('input', {bubbles: true}));
  confirm.click();
  assert(!actions(f).includes('commit'));
  choose(f, modal, 'search');
  field(modal, '要查找').value = 'UAT 是哪天？';
  button(modal, '查原文').click();
  await tick();
  assert.deepEqual(f.calls.at(-1).payload, {action: 'search', store: 'C:\\evidence', project: 'Synthetic', question: 'UAT 是哪天？'});
  assert.equal(modal.querySelectorAll('blockquote').length, 3);
});

test('retract confirmation warns of uncertain outcome after transport error without retry', async t => {
  const f = fixture(t, ({action}) => {
    if (action === 'availability') return available;
    if (action === 'retract') return good({ok: true, token: 'retract-once', result: {candidate_id: 'old', excerpt: quote}});
    throw new Error('must not expose request diagnostics');
  });
  const modal = await f.open();
  choose(f, modal, 'retract');
  fillProject(modal);
  field(modal, '候选 ID').value = 'old';
  button(modal, '预览').click();
  await tick();
  assert.equal(modal.querySelector('blockquote').textContent, quote);
  const confirm = button(modal, '确认撤回所示摘录');
  confirm.click();
  await tick();
  confirm.click();
  assert.equal(actions(f).filter(action => action === 'commit').length, 1);
  assert.match(modal.querySelector('[role=status]').textContent, /提交结果未确认/);
  assert.doesNotMatch(modal.textContent, /diagnostics/);
});

test('connection-generation changes abort pending requests and destroy panel contents', async t => {
  let resolve;
  const f = fixture(t, ({action}) => action === 'availability' ? available : new Promise(done => {resolve = done;}));
  const modal = await f.open();
  field(modal, '本机文件').value = 'C:\\example.txt';
  button(modal, '预览').click();
  const {signal} = f.calls.at(-1);
  f.reset();
  assert.equal(signal.aborted, true);
  assert.equal(f.document.querySelector('dialog'), null);
  assert.equal(field(modal, '本机文件').value, '');
  resolve(good({ok: true, result: {excerpts: [{locator: 'line:1', quote}]}}));
  await tick();
  assert(!modal.textContent.includes(quote));
});
