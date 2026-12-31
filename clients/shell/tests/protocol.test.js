// What a scene may say, and what the list of scenes may hold.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { OPENS, isCode, readMessage, readReady, slug } from '../src/protocol.js';
import { kinship, readScene, SceneError } from '../src/scenes.js';
import { createSpeech } from '../src/speech.js';

const codes = new Set(['guard', 'musician']);

test('messages: only the known ones, with only their fields', () => {
  const read = (m) => readMessage(m, codes);
  assert.deepEqual(read({ type: 'meet', npc: 'guard', held: 1, name: '客服', text: 'x' }), { type: 'meet', npc: 'guard', held: false });
  assert.deepEqual(read({ type: 'meet', npc: 'guard', held: true }), { type: 'meet', npc: 'guard', held: true });
  assert.deepEqual([read({ type: 'near', npc: 'guard', more: 1 }), read({ type: 'near', npc: null })], [{ type: 'near', npc: 'guard' }, { type: 'near', npc: null }]);
  assert.deepEqual(read({ type: 'busy', on: true }), { type: 'busy', on: true });
  assert.deepEqual(read({ type: 'out', more: 1 }), { type: 'out' });
  for (const [done, read_] of [[0.4, 0.4], [-3, 0], [9, 1]]) assert.deepEqual(read({ type: 'progress', done }), { type: 'progress', done: read_ });
  for (const done of [NaN, Infinity, '0.5', {}, undefined, null]) assert.equal(read({ type: 'progress', done }), null);
  assert.deepEqual(read({ type: 'at', npc: 'guard', spot: 'gate', text: 'x' }), { type: 'at', npc: 'guard', spot: 'gate' });
  assert.deepEqual(read({ type: 'at', npc: 'guard', spot: null }), { type: 'at', npc: 'guard', spot: null });
  for (const at of [{ npc: 'guard' }, { npc: 'guard', spot: '站著' }, { npc: 'guard', spot: { text: 'x' } }, { npc: 'nobody', spot: 'gate' }, { npc: null, spot: 'gate' }, { spot: 'gate' }]) assert.equal(read({ type: 'at', ...at }), null);
  for (const m of [null, undefined, 1, 'meet', [], [{ type: 'meet', npc: 'guard' }], {}, { type: 'meet' }, { type: 'meet', npc: 'nobody' }, { type: 'meet', npc: '__proto__' },
    { type: 'meet', npc: ['guard'] }, { type: 'meet', npc: { toString: () => 'guard' } }, { type: 'busy', on: 1 }, { type: 'say', text: 'x' }, { type: 'x'.repeat(1e6) },
    { type: 'talk', open: true }, { type: 'near' }, { type: 'near', npc: 'nobody' }, { type: 'near', npc: undefined }, { type: 'leave' }]) assert.equal(read(m), null);
});

test('ready: versions and what it supports, nothing else', () => {
  assert.deepEqual(readReady({ seed: 'scene', type: 'ready', versions: [1, '2', 3.5, 4], supports: ['pause', 'Not This', 7] }), { versions: [1, 4], supports: ['pause'] });
  assert.equal(readReady({ seed: 'scene', type: 'ready', versions: Array(1e5).fill(1) }).versions.length, 8);
  for (const m of [null, 'ready', [], { type: 'ready', versions: [1] }, { seed: 'shell', type: 'ready', versions: [1] }, { seed: 'scene', type: 'ready' }, { seed: 'scene', type: 'hello', versions: [1] }]) assert.equal(readReady(m), null);
});

test('codes and ids are never free text', () => {
  for (const ok of ['a', 'guard-2', 'A_b9']) assert.ok(isCode(ok));
  for (const bad of ['', '-a', 'a b', '守門人', 'x'.repeat(33), '<b>', null, 3]) assert.ok(!isCode(bad));
  assert.equal(slug('night_rain'), 'night_rain');
  for (const bad of ['Night', '夜', 'a b', 'x'.repeat(41), '', null, { toString: () => 'x' }]) assert.equal(slug(bad), null);
});

const V = '0123456789abcdef';
const PAGE = 'https://play.example/clients/shell/?scene=one';
const list = (more = {}) => ({ scenes: { one: { title: '北港', url: `https://scenes.example/one/${V}/index.html?h=12`, reviewed: V, zone: 'z-1', npcs: { guard: { name: '守門人' } }, ...more } } });

test('a scene of the list: another origin, told who asks; codes and names of ours', () => {
  const s = readScene(list(), 'one', PAGE);
  assert.equal(s.src, `https://scenes.example/one/${V}/index.html?h=12&shell=https%3A%2F%2Fplay.example`);
  assert.deepEqual([s.title, s.zone, s.signInHere, s.npcs.get('guard').name], ['北港', 'z-1', false, '守門人']);
  assert.deepEqual([s.talkKey, readScene(list({ talkKey: ' F ' }), 'one', PAGE).talkKey], ['E', 'F']);
  assert.deepEqual([undefined, ['Z', 'C'], ['Z'], 'ZC', ['Z', 5], ['Z', '']].map((lookKeys) => readScene(list({ lookKeys }), 'one', PAGE).lookKeys), [[], ['Z', 'C'], [], [], [], []]);
  assert.ok(readScene(list({ url: 'http://localhost:8792/x', reviewed: true }), 'one', 'http://127.0.0.1:8790/clients/shell/'));
});

test('a scene on our own origin, or on any port of our own name, is never opened', () => {
  for (const url of ['https://play.example/scenes/one/', 'https://play.example:8443/one/', 'https://PLAY.example/x']) assert.throws(() => readScene(list({ url }), 'one', PAGE), { code: 'same_site' });
  assert.throws(() => readScene(list({ url: 'http://127.0.0.1:8790/docs/' }), 'one', 'http://127.0.0.1:8790/clients/shell/'), { code: 'same_site' });
});

test('a scene on a name that is a part of ours, or ends like it, is refused; the second can be said to be another site', () => {
  for (const [a, b, kin] of [['play.example.com', 'play.example.com', 'same'], ['play.example.com', 'example.com', 'same'], ['example.com', 'scenes.example.com.', 'same'],
    ['play.example.com', 'scenes.example.com', 'alike'], ['A.github.io', 'b.github.io', 'alike'], ['one.co.uk', 'two.co.uk', 'alike'], ['x.y.example.com', 'z.example.com', 'alike'],
    ['play.example', 'scenes.example', null], ['notexample.com', 'example.com', null], ['127.0.0.1', '10.0.0.1', null], ['localhost', '127.0.0.1', null], ['[::1]', '[::2]', null]]) {
    assert.equal(kinship(a, b), kin, `${a} ${b}`);
    assert.equal(kinship(b, a), kin, `${b} ${a}`);
  }
  const at = (host, more) => () => readScene(list({ url: `https://${host}/${V}/`, ...more }), 'one', 'https://play.example.com/clients/shell/');
  for (const host of ['scenes.play.example.com', 'example.com']) for (const more of [{}, { separateSite: true }]) assert.throws(at(host, more), { code: 'same_site' });
  assert.throws(at('scenes.example.com'), { code: 'same_site', message: /github\.io.*"separateSite": true/ });
  assert.throws(at('scenes.example.com'), { code: 'same_site', message: /play\.example\.co\.uk and scenes\.example\.co\.uk are one site/ });
  assert.throws(at('scenes.example.com', { separateSite: 'yes' }), { code: 'same_site' });
  assert.ok(at('scenes.example.com', { separateSite: true })());
});

test('a list that is wrong, or has no such scene, opens nothing', () => {
  assert.throws(() => readScene(list({ closed: true }), 'one', PAGE), { code: 'closed' });
  assert.ok(readScene(list({ closed: 'no' }), 'one', PAGE));
  for (const id of ['two', null, '', '__proto__', 'constructor', 'toString']) assert.throws(() => readScene(list(), id, PAGE), { code: 'unknown' });
  for (const l of [null, {}, { scenes: null }, []]) assert.throws(() => readScene(l, 'one', PAGE), { code: 'unknown' });
  for (const more of [{ url: 'http://scenes.example/' }, { url: 'javascript:alert(1)' }, { url: 'data:text/html,x' }, { url: '/relative' }, { url: undefined }, { url: 'https://a:b@scenes.example/' }, { zone: '' },
    { npcs: { 'a b': { name: 'x' } } }, { npcs: { a: {} } }, { npcs: { a: { name: 'x' }, b: { name: 'x' } } }]) assert.throws(() => readScene(list(more), 'one', PAGE), { code: 'bad_list' });
});

test('whoever waits for a line hears once that it is over: said, stopped, never said, or with no word from the engine', () => {
  globalThis.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  const later = [];
  const [set, clear] = [globalThis.setTimeout, globalThis.clearTimeout];
  globalThis.setTimeout = (fn, ms) => { later.push([fn, ms]); return later.length; };
  globalThis.clearTimeout = (id) => { if (later[id - 1]) later[id - 1][0] = () => {}; };
  try {
    const spoken = [];
    let voices = [{ name: 'Local', lang: 'zh-TW', localService: true }];
    let cancelled = 0;
    const speech = createSpeech({ synth: { getVoices: () => voices, speak: (u) => spoken.push(u), cancel() { cancelled += 1; } }, tone() {} });
    const over = [];
    speech.say('一', {}, () => over.push(1));
    assert.deepEqual(over, []);
    spoken[0].onend(); spoken[0].onend();
    assert.deepEqual(over, [1]);
    assert.equal(cancelled, 0);                                  // one line does not cut another off
    speech.say('二', {}, () => over.push(2));
    speech.stop();
    assert.deepEqual([over, cancelled], [[1, 2], 1]);
    spoken[1].onerror();
    assert.deepEqual(over, [1, 2]);
    speech.say('三', {}, () => over.push(3));
    later.at(-1)[0]();                                           // the engine never says it
    assert.deepEqual(over, [1, 2, 3]);
    voices = [];
    speech.say('四四四四', {}, () => over.push(4));
    assert.equal(over.length, 3);
    later.at(-1)[0]();
    speech.toggle();
    speech.say('五', {}, () => over.push(5));
    assert.deepEqual(over, [1, 2, 3, 4, 5]);
  } finally { Object.assign(globalThis, { setTimeout: set, clearTimeout: clear }); delete globalThis.SpeechSynthesisUtterance; }
});

test('a line is read only by a voice of this device; without one there are tones; off, nothing', () => {
  const [local, online, unknown, other] = [{ name: 'Local', lang: 'zh-TW', localService: true }, { name: 'Online', lang: 'zh-TW', localService: false }, { name: 'Unknown', lang: 'zh-TW' }, { name: 'English', lang: 'en-US', localService: true }];
  globalThis.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  const device = (voices) => {
    const d = { spoken: [], tones: 0, stored: new Map() };
    d.speech = createSpeech({ synth: { getVoices: () => voices, speak: (u) => d.spoken.push(u), cancel() {} }, tone: () => { d.tones += 1; }, storage: { getItem: (k) => d.stored.get(k) ?? null, setItem: (k, v) => d.stored.set(k, v) } });
    return d;
  };
  for (const voices of [[], [online], [online, unknown, other]]) {
    const d = device(voices);
    assert.equal(d.speech.say('私人的台詞', { prefer: ['Online', 'Unknown'] }), 'tones');
    assert.deepEqual([d.spoken.length, d.tones], [0, 1]);
  }
  const d = device([online, local]);
  assert.equal(d.speech.say('你好', { prefer: ['Online'], pitch: 0.8 }), 'Local');
  assert.deepEqual([d.spoken[0].voice, d.spoken[0].pitch, d.spoken[0].text], [local, 0.8, '你好']);
  assert.equal(d.speech.toggle(), false);
  assert.equal(d.speech.say('你好'), 'off');
  assert.deepEqual([d.spoken.length, d.tones, d.stored.get('seed.voice')], [1, 0, '0']);
  delete globalThis.SpeechSynthesisUtterance;
});

test('voices: asked for before the first line, and known by either way of writing the language', () => {
  globalThis.SpeechSynthesisUtterance = class { constructor(text) { this.text = text; } };
  try {
    for (const [lang, said] of [['zh-TW', true], ['zh_TW', true], ['cmn_Hant_TW', true], ['cmn-Hans-CN', true], ['zh', true], ['zha', false], ['en-US', false]]) {
      let asked = 0;
      const speech = createSpeech({ synth: { getVoices: () => { asked += 1; return [{ name: 'v', lang, localService: true }]; }, speak() {}, cancel() {} }, tone() {} });
      assert.equal(asked, 1);
      assert.equal(speech.say('一二'), said ? 'v' : 'tones', lang);
      speech.stop();
    }
  } finally { delete globalThis.SpeechSynthesisUtterance; }
});

test('only what somebody has read is opened, and only that version of it', () => {
  const other = 'fedcba9876543210';
  for (const more of [{ url: `https://scenes.example/one/${other}/${V}/index.html` }, { reviewed: undefined }, { reviewed: true }, { reviewed: other }, { reviewed: V.slice(0, 15) }, { reviewed: V.toUpperCase() }, { reviewed: [V] }, { url: `https://scenes.example/one/${other}/index.html` },
    { url: `https://scenes.example/one/index.html?v=${V}` }, { url: `https://scenes.example/one/x${V}/index.html` }]) {
    assert.throws(() => readScene(list(more), 'one', PAGE), { code: 'unreviewed' }, JSON.stringify(more));
  }
  assert.throws(() => readScene(list({ url: 'http://localhost:8792/x', reviewed: undefined }), 'one', 'http://127.0.0.1:8790/clients/shell/'), { code: 'unreviewed' });
});

test('a scene’s words of ours: what is over its name, the pictures of its door on this site, what its characters do meanwhile', () => {
  const s = readScene(list({ number: ' 第 3 區 ', place: '舊碼頭', cover: ['covers/a-wide.jpg', 'covers/a.tall.webp'], npcs: { guard: { name: '守門人', waits: [{ act: 'look', text: '他看了看門。' }, { act: 'Not This', text: 'x' }, { act: 'x' }, null] }, smith: { name: '鐵匠' } } }), 'one', PAGE);
  assert.deepEqual([s.number, s.place, s.cover], ['第 3 區', '舊碼頭', { wide: 'covers/a-wide.jpg', tall: 'covers/a.tall.webp' }]);
  assert.deepEqual(s.npcs.get('guard').waits, [{ act: 'look', text: '他看了看門。' }]);
  assert.deepEqual(s.npcs.get('smith').waits, [{ act: 'think', text: '鐵匠想了一下。' }]);
  for (const bad of ['https://scenes.example/x.jpg', '../x.jpg', 'covers/../x.jpg', '/covers/x.jpg', 'covers/x.svg', 'covers/x.jpg?y', 7]) assert.deepEqual(readScene(list({ cover: [bad] }), 'one', PAGE).cover, { wide: null, tall: null }, String(bad));
  assert.equal(readScene(list(), 'one', PAGE).place, '北港');
  assert.ok(OPENS.every((x) => slug(x)));
});

test('who made the scene: only words and a plain https address, of a length; a list without it is as before', () => {
  const by = (author) => readScene(list({ author }), 'one', PAGE).author;
  assert.equal(by(undefined), null);
  for (const none of ['', '  ', 7, null, [], {}, { url: 'https://a.example/' }, '\u202e\u0000']) assert.equal(by(none), null, JSON.stringify(none));
  assert.deepEqual(by('阿海'), { name: '阿海', url: null });
  assert.deepEqual(by({ name: ' 阿\u202e海\n ', url: 'https://a.example/x' }), { name: '阿海', url: 'https://a.example/x' });
  for (const url of ['http://a.example/', 'javascript:alert(1)', 'data:text/html,x', '//a.example/', 'https://me:pw@a.example/', 'https://a.example/' + 'x'.repeat(300), 7, null]) assert.equal(by({ name: '阿海', url }).url, null, String(url));
  assert.equal([...by('𠮷'.repeat(90)).name].length, 40);
  // letters that are not seen, marks upon marks, and nothing that can be read
  for (const none of ['\u3164', '\u2800\uffa0', '\u115f\u1160', '\u0301\u0301', '・・・', '🙂']) assert.equal(by({ name: none, url: 'https://a.example/' }), null, escape(none));
  assert.equal(by(`阿\u3164海`).name, '阿海');
  assert.equal(by(`e${'\u0323'.repeat(30)}x`.normalize('NFD')).name.normalize('NFD').length, 7);
  for (const whole of ['ကြွေး', 'བསྒྲུབས']) assert.equal(by(whole).name, whole);                // (writing that stacks its marks)
  assert.equal(by('Zoë・Ngọc').name, 'Zoë・Ngọc');
});

test('two codes cannot be the same name after spaces are folded', () => {
  const npcs = { a: { name: '林\u3000安' }, b: { name: '林 安' } };
  assert.throws(() => readScene(list({ npcs }), 'one', PAGE), { code: 'bad_list' });
});

test('scene URLs reject ambiguous path separators but keep encoded names and queries', () => {
  const at = (tail) => readScene(list({ url: `https://scenes.example/${V}/${tail}` }), 'one', PAGE);
  for (const tail of ['..%2fother/', '%2e%2e%2Fother/', '..%5cother/', '..\\other/']) {
    assert.throws(() => at(tail), SceneError, tail);
  }
  assert.ok(at('north%20gate/入口.html?to=%2Fhelp'));
});

test('stopping a line also stops its playing and scheduled fallback tones', () => {
  const original = globalThis.AudioContext;
  const stops = [];
  globalThis.AudioContext = class {
    currentTime = 1;
    resume() {}
    createGain() { return { gain: { setValueAtTime() {}, exponentialRampToValueAtTime() {} }, connect() {} }; }
    createOscillator() {
      const i = stops.length;
      stops.push(null);
      return { frequency: { setValueAtTime() {} }, connect: (node) => node, start() {}, stop(at = 0) { stops[i] = at; } };
    }
  };
  try {
    const speech = createSpeech({ synth: null });
    assert.equal(speech.say('這是一句還沒說完的話。'), 'tones');
    assert.ok(stops.length > 1 && stops.every((at) => at > 1));
    speech.stop();
    assert.ok(stops.every((at) => at <= 1));
  } finally {
    if (original) globalThis.AudioContext = original; else delete globalThis.AudioContext;
  }
});

for (const at of [39, 40, 41]) {
  test(`scene names and wield keys count whole characters with a supplementary Han character at ${at}`, () => {
    const name = '山'.repeat(at - 1) + '𠮷';
    const expected = at > 40 ? '山'.repeat(40) : name;
    const scene = readScene(list({ npcs: { guard: { name } }, wields: { sword: name } }), 'one', PAGE);
    assert.deepEqual([scene.npcs.get('guard').name, scene.wields.get(expected)], [expected, 'sword']);
  });
}
