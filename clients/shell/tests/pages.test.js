// An answer on pages (src/pages.js).
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { paginate, typeOut } from '../src/pages.js';

const n = (text) => ({ kind: 'narration', text });
const s = (text, speaker = '守門人') => ({ kind: 'line', speaker, text });
/** A page of `rows` lines, `wide` characters each; a line has its quotation marks. */
const room = (rows, wide) => (some) => some.reduce((k, x) => k + Math.ceil(([...x.text].length + (x.kind === 'line' ? 2 : 0)) / wide), 0) <= rows;
const all = (pages) => pages.flat().map((x) => x.text).join('');

test('whole parts as long as they fit; one that does not goes to the next page whole', () => {
  const parts = [n('一二三四五六七八'), s('甲乙丙'), s('丁戊己庚辛壬癸子丑寅'), n('完。')];
  const pages = paginate(parts, room(3, 6));
  assert.deepEqual(pages.map((p) => p.map((x) => x.text)), [['一二三四五六七八', '甲乙丙'], ['丁戊己庚辛壬癸子丑寅', '完。']]);
  for (const p of pages) assert.ok(room(3, 6)(p));
});

test('a part longer than a page is cut behind a mark, keeps who says it, and nothing of it is lost', () => {
  const text = '早上開出去五條船，回來三條。還有兩條沒消息……起霧以前要是看不到燈塔，他們今晚就進不了港！你要去碼頭的話，樓梯在左手邊。';
  for (const part of [s(text), n(text)]) for (const [rows, wide] of [[2, 12], [2, 10], [3, 9]]) {
    const pages = paginate([n('先說。'), part], room(rows, wide));
    assert.equal(all(pages), `先說。${text}`);
    for (const p of pages) assert.ok(room(rows, wide)(p), JSON.stringify(p));
    for (const p of pages.slice(1, -1)) { assert.match(p.at(-1).text, /[。！？…，、]$/); assert.deepEqual([p[0].kind, p[0].speaker], [part.kind, part.speaker]); }
  }
});

test('each paragraph of a narration is a part of its own, and a page ends with a line rather than in it', () => {
  const lines = '〔第 1 回合〕你受到 9 傷害。\n石蟹　9／9　你　8／8\n接下來：石蟹張開大螯';
  const rows = (most) => (some) => some.reduce((k, x) => k + x.text.trim().split('\n').length, 0) <= most;
  assert.deepEqual(paginate([n(`你往前一步。\n\n${lines}`)], rows(4)).map((p) => p.map((x) => x.text)), [['你往前一步。', lines]]);
  assert.deepEqual(paginate([n(`你往前一步。\n\n${lines}`)], rows(3)).map((p) => p.map((x) => x.text)), [['你往前一步。'], [lines]]);
  assert.deepEqual(paginate([n(lines)], rows(2)).flat().map((x) => x.text.trim().split('\n').length), [2, 1]);
  assert.deepEqual(paginate([s('一\n\n二')], rows(9)).flat().map((x) => x.text), ['一\n\n二']);       // what somebody says stays one
});

test('without any mark it is cut where the page ends, never inside a character', () => {
  const text = '𠮷野家𠮷野家𠮷野家𠮷野家𠮷野家';
  const pages = paginate([n(text)], room(1, 4));
  assert.equal(all(pages), text);
  assert.ok(pages.every((p) => !/[\\ud800-\\udbff]$/.test(p[0].text)));
  assert.deepEqual(paginate([], room(1, 4)), []);
  assert.equal(paginate([n('一二')], () => false).flat().map((x) => x.text).join(''), '一二');       // no room at all: still said, and it ends
});

test('letters come one after another, longer behind a mark; at once when asked for', async () => {
  const letters = (t) => [...t].map((c) => ({ textContent: c, classList: { on: false, add() { this.on = true; } } }));
  const waits = [];
  const real = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms) => { waits.push(ms); return real(fn, 0); };
  try {
    const l = letters('好，走。吧');
    const t = typeOut(l, { ms: 10 });
    assert.ok(t.busy);
    await t.finished;
    assert.ok(l.every((x) => x.classList.on) && !t.busy);
    assert.deepEqual(waits, [10, 40, 10, 80, 10]);
  } finally { globalThis.setTimeout = real; }
  const l = letters('一二三');
  const t = typeOut(l, { ms: 1e6 });
  assert.equal(l.filter((x) => x.classList.on).length, 1);
  t.finish(); await t.finished;
  assert.ok(l.every((x) => x.classList.on));
  assert.ok(letters('一二').every((x, i, a) => { if (!i) typeOut(a, { still: true }); return x.classList.on; }));
});

test('a long answer takes only a few measurements per page even without stops', () => {
  for (const text of ['abc'.repeat(800), 'a,b. '.repeat(480), '甲，乙。'.repeat(600)]) {
    let calls = 0;
    const pages = paginate([n(text)], (p) => { calls += 1; return room(1, 120)(p); });
    assert.equal(all(pages), text);
    assert.ok(calls <= 20 * pages.length, String(calls));
  }
  assert.equal(paginate([n('abc,def.ghi')], room(1, 6))[0][0].text, 'abc,');
});
