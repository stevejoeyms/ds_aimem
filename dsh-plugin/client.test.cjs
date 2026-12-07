'use strict';

const assert = require('node:assert/strict');
const fs = require('node:fs');
const path = require('node:path');
const { test } = require('node:test');
const vm = require('node:vm');

const nativeReference = { trigger: '@', name: 'reference' };
const session = { sessionId: 'session-1' };

function loadPlugin() {
  const registrations = [];
  const filename = path.join(__dirname, 'client.cjs');
  // No document, RPCs, Node require or CommonJS globals in the served script.
  vm.runInNewContext(fs.readFileSync(filename, 'utf8'), {
    window: { __ModuleLoader__: { load: registration => registrations.push(registration) } },
  }, { filename });
  assert.equal(registrations.length, 1);
  assert.equal(registrations[0].id, '@local/aimem-memory');
  const plugin = registrations[0].factory({async: () => assert.fail('Unexpected module dependency')});
  assert.deepEqual(Array.from(plugin.inject), ['inputTriggers', 'connection']);
  return plugin;
}

function applyPlugin(plugin) {
  const sources = [nativeReference];
  const effects = [];
  plugin.apply({
    effect: effect => effects.push(effect),
    connection: {generation: {subscribe: () => () => {}}},
    inputTriggers: {
      registerSource(source) {
        assert(!sources.some(s => s.trigger === source.trigger && s.name === source.name));
        sources.push(source);
        return () => {
          const index = sources.indexOf(source);
          if (index !== -1) sources.splice(index, 1);
        };
      },
    },
  });
  assert.deepEqual(sources, [nativeReference]);
  assert.equal(effects.length, 2);
  const disposers = effects.map(effect => effect());
  assert.equal(sources.length, 3);
  return { sources, source: sources[1], dispose: () => disposers.reverse().forEach(dispose => dispose()) };
}

function request(fields) {
  return { query: 'aimem', position: 'leading', drilled: false, signal: new AbortController().signal, ...fields };
}

test('web factory adds a separate @ source via a disposable effect', () => {
  const { sources, source, dispose } = applyPlugin(loadPlugin());
  assert.equal(source.trigger, '@');
  assert.notEqual(source.name, nativeReference.name);
  assert(source.order > (nativeReference.order ?? 0));
  dispose();
  assert.deepEqual(sources, [nativeReference]);
});

test('returns one candidate for nonempty prefixes in leading and inline positions', async () => {
  const { source } = applyPlugin(loadPlugin());
  for (const [position, query] of [['leading', 'a'], ['inline', 'AiMe'], ['inline', 'aimem']]) {
    const candidates = await source.candidates(session, request({ query, position }));
    assert.equal(candidates.length, 1);
    assert.equal(candidates[0].name, 'aimem');
    assert.equal(candidates[0].label, '@aimem');
    assert.equal(candidates[0].drill, undefined);
  }
});

test('leaves bare @, quoted paths, drills, other queries and aborts alone', async () => {
  const { source } = applyPlugin(loadPlugin());
  const abort = new AbortController();
  abort.abort();
  for (const fields of [
    { query: '' }, { query: 'file' }, { query: 'aimem.json' }, { query: 'aimem/' },
    { quoted: true }, { drilled: true }, { signal: abort.signal },
  ]) {
    assert.equal((await source.candidates(session, request(fields))).length, 0);
  }
});

test('menu pick inserts only literal @aimem plus a space, without command claims or codec', async () => {
  const { source } = applyPlugin(loadPlugin());
  for (const position of ['leading', 'inline']) {
    const [candidate] = await source.candidates(session, request({ position }));
    const start = position === 'inline' ? 7 : 0;
    const pick = { candidate, session, position, via: 'menu', action: 'pick', span: { start, end: start + 6, draftRev: 1 } };
    assert.deepEqual({ ...source.onPick(pick) }, { text: '@aimem ' });
    assert.equal(source.onPick({ ...pick, action: 'drill' }), undefined);
    assert.equal(source.onPick({ ...pick, candidate: { name: 'file' } }), undefined);
  }
  for (const hook of ['matchSpace', 'matchEnter', 'matchClaim', 'lexicon', 'codec', 'openReference']) {
    assert.equal(source[hook], undefined);
  }
});
