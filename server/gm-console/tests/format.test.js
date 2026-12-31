// The page's words and numbers (no browser): node --test server/gm-console/tests/format.test.js

import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';

const src = new URL('../src/theseed_gm/static/src/', import.meta.url);
const load = (name) => import(`data:text/javascript,${encodeURIComponent(readFileSync(new URL(name, src), 'utf8'))}`);
const f = await load('format.js');
const s = await load('strings.js');
const w = await load('weather.js');

test('a one-time id carries the time it was made, by the server\'s clock', () => {
  const id = f.newId(1_800_000_000_123, new Uint8Array(10).fill(0xff));
  assert.equal(id, '01a3185c-507b-7fff-bfff-ffffffffffff');
  assert.equal(parseInt(id.replaceAll('-', '').slice(0, 12), 16), 1_800_000_000_123);
  f.setServerTime(Date.now() / 1000 + 5000);
  const made = parseInt(f.newId().replaceAll('-', '').slice(0, 12), 16);
  assert.ok(Math.abs(made - Date.now() - 5_000_000) < 1000, String(made));
  assert.match(f.newId(), /^[0-9a-f]{8}-[0-9a-f]{4}-7[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}$/);
  assert.notEqual(f.newId(), f.newId());
});

test('what a dialog lets one do: once something is sent nothing on it changes, and "cancel" is said of the command alone', () => {
  assert.deepEqual(f.controls(null), { locked: false, close: '取消', go: true, withdraw: false });
  const keep = '關閉（不會取消指令）';
  assert.deepEqual(f.controls('sending'), { locked: true, close: keep, go: false, withdraw: false });
  assert.deepEqual(f.controls('unsure'), { locked: true, close: keep, go: true, withdraw: false });      // the same id, the same content
  for (const [state, stage, close, withdraw] of [['waiting', null, keep, false], ['waiting', 'queued', keep, true],
    ['waiting', 'taken', keep, false], ['unknown', 'queued', keep, true], ['unknown', 'taken', keep, false],
    ['unknown', null, '關閉', false], ['done', null, '關閉', false], ['refused', null, '關閉', false],
    ['incomplete', null, '關閉', false], ['not_sent', null, '關閉', false], ['cancelled', null, '關閉', false]]) {
    assert.deepEqual(f.controls({ state, stage }), { locked: true, close, go: false, withdraw }, `${state} ${stage}`);
  }
  for (const sent of ['sending', 'unsure', { state: 'waiting', stage: 'queued' }]) assert.doesNotMatch(f.controls(sent).close, /^取消/);
});

test('an action is followed until it is over, less and less often once its dialog was left, and not for ever without an answer', () => {
  assert.equal(f.nextLook(true, 'waiting', 0, 0), 1000);
  assert.equal(f.nextLook(true, 'unknown', 500, 0), 1000);                     // somebody is looking at it
  const left = [0, 5, 20, 100, 1000].map((n) => f.nextLook(false, 'waiting', n, 0));
  assert.deepEqual(left, [...left].sort((a, b) => a - b));
  assert.ok(left[0] <= 2000 && left.at(-1) === 30000, String(left));
  assert.equal(f.nextLook(false, 'unknown', 0, 0), 30000);                      // it may wait for days, and is not forgotten
  for (const alive of [true, false]) {
    const failing = [1, 2, 3, 4, 5, 6, 7, 8, 9].map((n) => f.nextLook(alive, 'waiting', 0, n));
    assert.deepEqual(failing, [...failing].sort((a, b) => a - b));
    assert.ok(failing.every((ms) => ms <= 60000) && failing.at(-1) === 60000, String(failing));
    assert.equal(f.nextLook(alive, 'waiting', 0, 10), null);                    // given up, and that is said
  }
});

test('an action nobody follows any more is asked about by pressing again, and its dialog promises nothing', () => {
  assert.equal(f.nextLook(true, 'waiting', 0, 10), null);
  const given = f.controls('unsure');                                          // (what the dialog is then)
  assert.deepEqual([given.go, given.withdraw, given.locked], [true, false, true]);
});

test('an answer that says nothing was asked, and one after which nobody knows', () => {
  for (const code of ['network', 'internal']) assert.equal(f.mayHaveArrived(code), true, code);
  for (const code of ['csrf', 'server_down', 'server_slow', 'server_not_taking', 'character_changed', 'confirm_mismatch', 'audit_unavailable', 'refused']) {
    assert.equal(f.mayHaveArrived(code), false, code);
  }
});

test('weather in words: the whole id, its parts, and one nobody knows as it is', () => {
  assert.deepEqual(['clear', 'canyon_dust', 'evening_cloud', 'rain-night', 'clear_morning_mist'].map(w.weatherText),
    ['晴', '峽谷揚塵', '傍晚，多雲', '夜晚，雨', '晴，晨霧']);
  for (const id of ['salt_haze', 'evening', 'dawn_dusk_rain', 'constructor', 'toString_rain']) assert.equal(w.weatherText(id), id);
  assert.deepEqual([null, undefined, '', 5].map(w.weatherText), ['—', '—', '—', '—']);
});

test('money, shares and tokens', () => {
  assert.deepEqual([null, 0, 12.345, 0.5, 0.0000123].map(f.money), ['—', '$0', '$12.35', '$0.5000', '$0.000012']);
  assert.deepEqual([f.percent(null), f.percent(0), f.percent(0.4567)], ['—', '0.0%', '45.7%']);
  assert.deepEqual([null, 999, 12345, 2.5e6].map(f.tokens), ['—', '999', '12.3K', '2.50M']);
});

test('whether the estimate may be asked for one price of the day is what those days say', () => {
  const day = (low, cost, high) => ({ whole_turns: 1, part_turns: 0, turn_low: low, turn_cost: cost, turn_high: high });
  const nothing = { whole_turns: null, part_turns: null, turn_low: null, turn_cost: null, turn_high: null };
  const days = [day(1, 1.5, 2), nothing, day(1, 1, 1), day(3, 3, 3)];         // the price stopped going by the clock two days ago
  assert.deepEqual([1, 2, 3, 4, 30].map((n) => f.hasScenarios(days, n)), [false, false, false, true, true]);
  assert.equal(f.hasScenarios([nothing], 7), false);
});

test('a cost is said as far as it is known: nothing, the least it was, or all of it', () => {
  const a = (cost, gaps, n) => ({ cost, gaps, n });
  assert.equal(f.spent(null), '—');                          // nobody recorded anything
  assert.equal(f.spent(a(0, 0, 0)), '$0');                   // nothing was asked
  assert.equal(f.spent(a(0, 0, 3)), '$0');                   // asked, and it was free
  assert.equal(f.spent(a(null, 3, 3)), '—');                 // no price of any of it
  assert.equal(f.spent(a(0, 1, 3)), '—');                    // "at least nothing" says nothing
  assert.equal(f.spent(a(null, 1, 0)), '—');                 // a file nobody can read: not "nothing was asked"
  assert.equal(f.spent(a(0.5, 1, 3)), '至少 $0.5000');
  assert.equal(f.spent(a(0.5, 0, 3)), '$0.5000');
});

test('the kinds of cost there were are what the days say, whatever the price is now', () => {
  const day = (off, flat, peak) => ({ spent: { off: { n: off }, flat: { n: flat }, peak: { n: peak } } });
  const names = (days) => f.kinds(days).map(([name]) => name);
  assert.deepEqual(names([day(3, 0, 1), { spent: null }, day(0, 2, 0)]), ['離峰', '固定價', '尖峰']);
  assert.deepEqual(names([day(3, 0, 0), day(0, 2, 0)]), ['離峰', '固定價', '尖峰']);      // (where there is one there is the other)
  assert.deepEqual(names([day(0, 2, 0)]), ['固定價']);
  assert.deepEqual(names([{ spent: null }]), []);
});

test('a number of a chart is no surer than the files it is of', () => {
  assert.deepEqual([f.counted(3, true), f.counted(0, true), f.counted(3, false), f.counted(0, false)], ['至少 3', '讀不全', '3', '0']);
});

test('a count of what could be read is a count of that alone', () => {
  assert.deepEqual([f.counted(3, 0), f.counted(3, 1), f.counted(0, 2), f.counted(null, 2)], ['3', '至少 3', '讀不全', '—']);
});

test('the estimate: the average turn of the last days, as they were or all at one price', () => {
  const day = (whole, cost, low, high, part = 0) => ({ whole_turns: whole, part_turns: part, turn_cost: cost, turn_low: low, turn_high: high });
  const days = [day(100, 100, 100, 100), day(0, null, null, null), day(10, 0.03, 0.02, 0.04), day(30, 0.05, 0.04, 0.08)];
  const near = (a, b) => assert.ok(Math.abs(a - b) < 1e-12, `${a} ${b}`);
  const e = f.estimate(days, 3, 20, 30, 'cost');
  near(e.each, 0.002); near(e.day, 1.2); near(e.month, 36); assert.deepEqual([e.whole, e.left], [40, 0]);
  near(f.estimate(days, 3, 20, 30, 'low').each, 0.0015);
  near(f.estimate(days, 3, 20, 30, 'high').each, 0.003);
  near(f.estimate(days, 1, 1, 1, 'high').each, 0.08 / 30);
  assert.equal(f.estimate(days, 3, 0, 30, 'cost').month, 0);
  assert.equal(f.estimate([day(0, null, null, null)], 7, 20, 30, 'cost'), null);
  const nothing = { whole_turns: null, part_turns: null, turn_cost: null, turn_low: null, turn_high: null };      // (no record of that day)
  near(f.estimate([...days, nothing], 4, 20, 30, 'cost').each, 0.002);
  assert.equal(f.estimate([nothing], 7, 20, 30, 'cost'), null);
  assert.equal(f.estimate([day(0, null, null, null, 5)], 7, 20, 30, 'cost'), null);      // tokens without a price
  // three days of a model without a price beside four with one: the average is of the four, and the rest is said
  const mixed = [...Array(3).fill(day(0, null, null, null, 100)), ...Array(4).fill(day(100, 0.33, 0.33, 0.66))];
  const m = f.estimate(mixed, 7, 20, 30, 'cost');
  near(m.each, 0.0033); near(m.month, 59.4); assert.deepEqual([m.whole, m.left], [400, 300]);
});

test('characters that hide or turn text around are written out; ordinary text is not touched', () => {
  assert.equal(f.visible('阿石 Ann 第１層　é\n次行\t欄'), '阿石 Ann 第１層　é\n次行\t欄');
  assert.equal(f.visible('a\u202eb\u200bc\u0007\u2066\r'), 'a\\u{202e}b\\u{200b}c\\u{7}\\u{2066}\\u{d}');
  assert.equal(f.visible('x\u{e0041}'), 'x\\u{e0041}');
  assert.equal(f.visible(5), '5');
});

test('an unsupported zone falls back to UTC', () => {
  assert.equal(f.setZone('posix/Asia/Taipei'), false);
  assert.equal(f.hour(1_800_000_000), '08');
});

test('times, durations and sizes', () => {
  f.setZone('Asia/Taipei');
  assert.match(f.clock(1_800_000_000), /1\/15.*16:00/);
  assert.equal(f.hour(1_800_000_000), '16');
  assert.equal(f.clock(null), '—');
  assert.equal(f.ago(null, 10), '沒有紀錄');
  assert.deepEqual([0, 59, 60, 3600, 86400 * 2].map((x) => f.ago(0, x)),
    ['不到 1 分鐘前', '不到 1 分鐘前', '1 分鐘前', '1 小時前', '2 天前']);
  assert.deepEqual([f.duration(null), f.duration(3.21), f.duration(75)], ['—', '3.2 秒', '1 分 15 秒']);
  assert.deepEqual([59.94, 59.96, 60, 119.4, 119.7, 3599.9].map(f.duration), ['59.9 秒', '1 分 0 秒', '1 分 0 秒', '1 分 59 秒', '2 分 0 秒', '60 分 0 秒']);
  assert.deepEqual([f.bytes(10), f.bytes(2048), f.bytes(null)], ['10 B', '2.0 KB', '—']);
});

test('every code has words, and one that has none is shown as it is', () => {
  assert.equal(s.voidReason('format_json'), '敘事格式不符（format_json）');
  assert.equal(s.voidReason('plan_format_cut'), '規劃格式不符（plan_format_cut）');
  assert.equal(s.voidReason('bad_output_empty'), '敘事輸出不能用（bad_output_empty）');
  assert.equal(s.voidReason('something_new'), 'something_new');
  const python = ['web.py', 'actions.py'].map((n) => readFileSync(new URL(`../../${n}`, src), 'utf8')).join('\n');
  const codes = new Set([...python.matchAll(/(?:Problem|ActionError)\(\d{3}, "([a-z_]+)"\)/g)].map((m) => m[1]));
  assert.ok(codes.size > 10);
  for (const code of codes) assert.ok(s.ERROR[code], code);
  const refused = python.match(/^REFUSED = \(([^)]*)\)/m)[1].match(/[a-z_]+/g);
  assert.ok(refused.includes('expired') && refused.length >= 8);
  for (const code of refused) assert.ok(s.ERROR[code], code);
  assert.match(s.ERROR.audit_unavailable, /沒有執行/);
  for (const action of ['reset', 'delete-actions', 'move', 'notice', 'pause', 'resume', 'revoke-sessions']) assert.ok(s.ACTION[action], action);
  for (const state of ['waiting', 'done', 'refused', 'incomplete', 'unknown', 'not_sent', 'cancelled']) assert.ok(s.RESULT[state], state);
});

test('negative segments do not change the scale or baseline', async () => {
  const code = readFileSync(new URL('chart.js', src), 'utf8').replace("import { h, show, svg } from './dom.js';", `
    export const rects = [];
    function svg(tag, attrs) {
      if (tag === 'rect' && attrs.class.startsWith('bar ')) rects.push(attrs);
      return { setAttribute() {} };
    }
    function h() {}
    function show() {}`);
  const { bars, rects } = await import('data:text/javascript,' + encodeURIComponent(code));
  bars('test', [{ key: 'one', parts: [['a', -1], ['b', 2]] }], 'test');
  assert.equal(rects.length, 1);
  assert.equal(rects[0].y + rects[0].height, 144);
  assert.ok(rects[0].y >= 0);
});

test('a failed session refresh never claims a new token or repeats the command', async (t) => {
  const api = await load('api.js');
  for (const ok of [false, true]) {
    const calls = [];
    const fetch = t.mock.method(globalThis, 'fetch', async (_, { method }) => {
      calls.push(method);
      if (method === 'POST') return { ok: false, status: 403, json: async () => ({ error: 'csrf' }) };
      if (!ok) throw new Error('offline');
      return { ok: true, json: async () => ({ csrf: 'new' }) };
    });
    await assert.rejects(api.post('/api/world/pause', {}), e =>
      ok ? e.code === 'csrf' : /重新載入/.test(s.errorText(e.code)));
    assert.deepEqual(calls, ['POST', 'GET']);
    fetch.mock.restore();
  }
});

test('a dismissed content request cannot show old text after collapse', async () => {
  const pages = readFileSync(new URL('pages.js', src), 'utf8');
  const source = pages.slice(pages.indexOf('function contentCard'), pages.indexOf('function typedName'));
  let ask, release;
  const button = (label, click) => ({ label, click });
  const show = (box, ...items) => { box.items = items; };
  const make = new Function('h', 'card', 'hint', 'button', 'askReason', 'post', 'show', source + ';return contentCard;');
  const result = { state: 'ok', turns: [] };
  const card = make(() => ({}), (...args) => args, x => x, button, opts => { ask = opts; },
    () => new Promise(resolve => { release = resolve; }), show)({ id: 'a' });
  const box = card.at(-1);
  card[2].click();
  const old = ask.send('first', () => false);
  const finish = release;
  card[2].click();
  const current = ask.send('next', () => true);
  release(result);
  await current;
  box.items.at(-1).click();
  finish(result);
  await old;
  assert.deepEqual(box.items, []);
});

test('a player page never labels a new character’s turns as the previous character’s', async () => {
  const pages = readFileSync(new URL('pages.js', src), 'utf8');
  const source = pages.slice(pages.indexOf('function contentCard'), pages.indexOf('function typedName'));
  let ask;
  const make = new Function('h', 'card', 'hint', 'button', 'askReason', 'post', 'show', 'get', 'clock', 'bdi', 'TURN',
    source + ';return contentCard;');
  const card = make((tag, props, ...children) => ({ children }), (...args) => args, x => x, (label, click) => click,
    opts => { ask = opts; }, async (path, body) => {
      assert.equal(path, '/api/players/a/content');
      assert.deepEqual(body, { reason: 'reason', character: 'old' });
      return { state: 'ok', turns: [{ action: 'new text' }] };
    },
    (box, ...items) => { box.items = items; }, async () => ({ state: 'ok', player: { character: 'new' } }),
    String, String, {})({ id: 'a', character: 'old' });
  card[2]();
  await ask.send('reason', () => true);
  assert.doesNotMatch(JSON.stringify(card.at(-1)), /new text/);
  assert.match(JSON.stringify(card.at(-1)), /重新整理/);
});

test('notice and reason limits count normalised code points, not UTF-16 units', () => {
  for (const [min, max] of [[1, 1000], [2, 200]]) {
    const last = '字'.repeat(max - 2) + '𠮷。';
    assert.equal(f.fitsText(last, min, max), true);
    assert.equal(f.fitsText(last + '字', min, max), false);
    assert.equal(f.fitsText(' ' + 'e\u0301'.repeat(max) + ' ', min, max), true);
    assert.equal(f.fitsText('𠮷', min, max), min === 1);
    assert.equal(f.fitsText('  ', min, max), false);
  }
});

for (const offline of [true, false]) {
  test(`a confirmed cancellation survives a late ${offline ? 'failure' : 'queued reply'}`, async (t) => {
    const { ask, closeDialog } = await import(new URL('dialogs.js', src));
    class Element {
      children = [];
      append(child) { this.children.push(child); }
      replaceChildren() { this.children = []; }
      addEventListener(event, handler) { this[event] = handler; }
      querySelector() { return null; }
      setAttribute() {}
      showModal() {}
      focus() {}
    }
    const dialog = new Element();
    const globals = { Node: globalThis.Node, document: globalThis.document, fetch, setTimeout };
    t.after(() => { closeDialog(); Object.assign(globalThis, globals); });
    globalThis.Node = Element;
    globalThis.document = { createElement: () => new Element(), createTextNode: String, querySelector: () => dialog };
    globalThis.setTimeout = (fn) => queueMicrotask(fn);
    const queued = { action: 'event-stop', state: 'waiting', stage: 'queued', recorded: true };
    const answer = (value) => ({ ok: true, json: () => value });
    const outcomes = [];
    let release;
    let polls = 0;
    globalThis.fetch = async (path, { method }) => {
      if (method === 'POST') return answer(path.endsWith('/cancel') ? { ...queued, state: 'cancelled' } : queued);
      if (++polls === 1) await new Promise((resolve) => { release = resolve; });
      if (offline || polls > 1) throw new Error('offline');
      return answer(queued);
    };
    ask({ title: '停止事件', path: '/stop', button: '停止', after: (op) => outcomes.push(op.state) });
    const form = dialog.children[1];
    const [, result, buttons] = form.children;
    const following = form.submit({ preventDefault() {} });
    await new Promise(setImmediate);
    await buttons.children[0].click();
    const immediate = JSON.stringify(result);
    release();
    await following;
    assert.match(JSON.stringify(result), /已取消，確定沒有執行/);
    assert.equal(JSON.stringify(result), immediate);
    assert.deepEqual(outcomes, ['cancelled']);
    assert.equal(polls, 1);
  });
}
