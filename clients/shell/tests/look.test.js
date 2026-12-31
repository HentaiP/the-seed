// A look a world brings along (src/look.js): asked for by the list alone, taken off again, and nothing of the page is another without it.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { event } from '../../web/tests/mini-dom.js';
import { playApi } from '../../web/tests/play-api.js';
import { layout } from '../src/hud.js';
import { readQuote } from '../src/quote.js';
import { readScene } from '../src/scenes.js';
import { input, list, meet, open, pass, read, say } from './page.js';

const BAG = { money: 374, currency: '銅錢', items: [{ name: '藥水', unit: '瓶', count: 2, about: '喝了會好一點。' }, { name: '野豬皮', unit: '張', count: 2 }, { name: '青銅劍', unit: '把', count: 1 }] };
const LOOP = { potion: { name: '藥水', left: 2, heals: 40 }, hand: '青銅劍', rest: null, learned: ['lessons'] };
const DRESSED = ['btn-menu', 'btn-sit', 'btn-wave', 'cue', 'lesson', 'loot', 'talk'];
const sheet = (p) => p.document.head.querySelectorAll('link').find((x) => /looks\//.test(x.getAttribute('href') ?? '')) ?? null;
const came = async (p) => { sheet(p).dispatchEvent(event('load')); await pass(); };
/** Somebody with things, in the scene; `on`: the look is there. */
async function here({ on = true, more = {}, ...options } = {}) {
  const api = playApi({ ids: true }), who = api.signIn('p_a');
  Object.assign(who, { bag: structuredClone(BAG), loop: structuredClone(LOOP) });
  const p = await open({ api, scenes: list({ appearance: 'mist', wields: { bronze: '青銅劍' }, author: '阿海', ...more }), ...options });
  if (on) await came(p);
  await p.door();
  return Object.assign(p, { who });
}
const menu = async (p) => { p.$('btn-menu').click(); await pass(); return p.$('menu'); };
/** All there is of the page, with what each has: to be compared. */
const whole = (p) => { const say = (e) => `<${e.tagName} ${[...e.attributes].filter(([k]) => k !== 'href' || !/looks/.test(e.getAttribute('href'))).join(';')}>${e.childNodes.map((n) => (n.tagName ? say(n) : n.textContent)).join('')}`; return say(p.document.body); };

test('the list says a name and nothing else: no address, no path, and what is no name is as none', () => {
  const of = (appearance) => readScene(list({ appearance }), 'one', 'http://127.0.0.1:8790/clients/shell/?scene=one').appearance;
  assert.equal(of('mist'), 'mist');
  for (const bad of [undefined, null, '', 'Mist', '../x', 'a/b', 'https://x.example/a.css', 'a.css', ' mist', 'x'.repeat(33), { css: 'a' }, 7]) assert.equal(of(bad), null, String(bad));
});

test('without one nothing is asked for; with one that does not come the page is the same as without', async () => {
  const say = async (more, then = () => {}) => { const p = await here({ on: false, more }); await then(p); await menu(p); const top = whole(p); await p.press('menu', '背包'); return [p, top, whole(p)]; };
  const [none, ...pages] = await say({ appearance: undefined });
  assert.equal(sheet(none), null);
  const [bad, ...failed] = await say({}, async (p) => { assert.match(sheet(p).getAttribute('href'), /\/looks\/mist\/look\.css$/); sheet(p).dispatchEvent(event('error')); await pass(); });
  assert.equal(sheet(bad), null);
  assert.deepEqual(failed, pages);
  const [, ...waits] = await say({});                          // (nor while it is on its way)
  assert.deepEqual(waits, pages);
  assert.doesNotMatch(pages.join(''), /(class,|[; ])look[ ;>]|parted|btn-top|class,figure/);
});

test('it is there: what one plays with is dressed, and the door, the questions, signing in and the words at the top are not', async () => {
  const p = await here();
  for (const id of DRESSED) assert.ok(p.$(id).classList.contains('look'), id);
  await menu(p);
  assert.ok(p.$('menu').classList.contains('look'));
  for (const id of ['door', 'consent-dialog', 'toast', 'scene-place', 'cover']) assert.ok(!p.$(id).classList.contains('look'), id);
  assert.ok(!p.document.body.classList.contains('look'));
  assert.deepEqual(p.toScene.filter(({ data }) => /mist|look/.test(JSON.stringify(data))), []);       // (a scene is not told)
});

test('who is not signed in is asked to in the page’s own clothes, and what others may see of one as well', async () => {
  const p = await open({ who: null, scenes: list({ appearance: 'mist' }) });
  await came(p); await p.door(); await meet(p); await say(p, '你好');
  assert.equal(p.shell.talk.phase, 'who');
  assert.ok(!p.$('talk').classList.contains('look'));
  const source = read('../src/shell.js');
  assert.match(source, /title: '讓附近的玩家看到你？', plain: true/);
});

test('the scene is taken off: so is the look; and when the list says another one by now', async () => {
  const p = await here();
  p.shell.link.takeOff('flood'); await pass();
  assert.equal(sheet(p), null);
  for (const id of DRESSED) assert.ok(!p.$(id).classList.contains('look'), id);
  let now = list({ appearance: 'mist' });
  const q = await open({ scenes: now, readList: async () => now });
  await came(q); await q.door();
  now = list({}); q.tick?.(); await q.shell.bridge.emit?.('connection', { online: true });
  q.minutes?.(); await pass();
  q.focus = false; q.tick(); q.focus = true; q.tick(); await pass(120);
  assert.equal(sheet(q), null);
  assert.ok(!q.$('btn-menu').classList.contains('look'));
});

test('the menu: the same lines, each with what it did; who one is on a card, and what leads out at the end', async () => {
  const lines = (root) => root.querySelectorAll('.row').filter((x) => ['BUTTON', 'A'].includes(x.tagName)).map((x) => x.textContent).sort();
  const without = await here({ on: false, more: { appearance: undefined } });
  const all = lines(await menu(without));
  const p = await here();
  const it = await menu(p);
  assert.deepEqual(lines(it), all);
  assert.equal(it.querySelector('.card').textContent, `${p.shell.bridge.state.character.name}374 銅錢`);
  assert.deepEqual(it.querySelector('.ends').children.map((x) => x.querySelector('.icon').dataset.icon), ['author', 'text', 'out']);
  assert.match(p.document.activeElement.textContent, /^背包/);          // (pressed at once, from the first picture on: the focus is there already)
  p.document.activeElement.click(); await pass();
  assert.equal(p.$('log').querySelector('h2').textContent, '背包');
  p.document.dispatchEvent(event('keydown', { key: 'Escape' })); await pass();
  assert.ok(!p.$('menu').hidden && /^背包/.test(p.document.activeElement.textContent));
  await p.press('menu', '設定');
  assert.equal(p.$('menu').querySelector('.ends'), null);
  assert.ok(p.$('menu').querySelector('.card'));
});

test('a line says what goes with signing out beside itself, there too', async () => {
  const p = await here();
  p.link.carries(true); await pass();
  await menu(p); await p.press('menu', '登出');
  assert.match(p.$('menu').querySelector('.ends').textContent, /登出會清除本層進度。再按一次登出。/);
});

test('the bag: only what the server says is in a hand is said to be; one thing is chosen, and its words are read', async () => {
  const p = await here();
  await menu(p); await p.press('menu', '背包');
  const bag = p.$('log');
  assert.equal(bag.querySelector('.wears').textContent, '青銅劍');
  assert.ok(bag.querySelector('.figure').classList.contains('armed'));
  assert.deepEqual(bag.querySelectorAll('.thing').map((x) => [x.querySelector('.mark').dataset.mark, x.getAttribute('aria-pressed')]), [['potion', 'true'], ['hide', 'false'], ['blade', 'false']]);
  assert.match(bag.textContent, /喝了會好一點。/);
  bag.querySelectorAll('.thing')[2].click(); await pass();
  assert.deepEqual(bag.querySelectorAll('.thing').map((x) => x.getAttribute('aria-pressed')), ['false', 'false', 'true']);
  assert.doesNotMatch(bag.textContent, /喝了會好一點。/);
  for (const [hand, words] of [['', /手上沒有東西/], [null, null]]) {
    const q = await open({ api: (() => { const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { bag: structuredClone(BAG), loop: { ...LOOP, hand } }); return api; })(), scenes: list({ appearance: 'mist' }) });
    await came(q); await q.door(); await menu(q); await q.press('menu', '背包');
    assert.ok(!q.$('log').querySelector('.figure').classList.contains('armed'));
    if (words) assert.match(q.$('log').querySelector('.worn').textContent, words); else assert.doesNotMatch(q.$('log').querySelector('.worn').textContent, /裝備|手上|劍/);
  }
});

test('the map at the right: the words have the left, our buttons are under it, and on its side in a row beside it; nothing is on another thing', () => {
  for (const [w, h] of [[390, 844], [320, 568], [844, 390], [1280, 720], [1920, 1080], [768, 1024]]) for (const beside of [0, 2]) for (const map of [true, false]) {
    const at = layout({ w, h, map, beside, mapSide: 'right', safe: { top: 20 } });
    const { words, buttons, kind } = at, name = `${w}×${h} ${beside} ${map}`;
    assert.ok(words.w >= 120, `${name}: ${words.w}`);
    if (at.map) { assert.ok(words.x + words.w <= at.map.x, name); assert.ok(at.map.x + at.map.size <= w - 14 && at.map.y >= 20, name); }
    const first = { x: w - buttons.right - 48, y: buttons.top };
    if (kind === 'side') { assert.ok(!at.map || first.x + 48 <= at.map.x, name); assert.ok(first.x - 60 * beside >= words.x + words.w, name); } else assert.ok(at.map ? first.y >= at.map.y + at.map.size + 8 : first.x >= words.x + words.w, name);
  }
  assert.deepEqual(layout({ w: 390, h: 844 }), layout({ w: 390, h: 844, mapSide: 'left' }));
  assert.equal('buttons' in layout({ w: 390, h: 844 }), false);
});

test('what it costs is said by the server or not at all: anything missing, of somebody else, or more than there is, is no offer', () => {
  const raw = { id: 'q1', npc: '守門人', item: '青銅劍', count: 1, price: 300, currency: '銅錢', action: '買下青銅劍' };
  const of = (more) => readQuote({ ...raw, ...more }, { npc: '守門人', bag: BAG });
  assert.deepEqual(of({}), { ...raw, has: 374, left: 74 });
  for (const bad of [{ id: '' }, { npc: '鐵匠' }, { item: 4 }, { count: 0 }, { price: '300' }, { price: 0 }, { price: 1.5 }, { price: 375 }, { currency: '金幣' }, { action: 'a\nb' }]) assert.equal(of(bad), null, JSON.stringify(bad));
  assert.equal(readQuote(undefined, { npc: '守門人', bag: BAG }), null);
  assert.equal(readQuote(raw, { npc: '守門人', bag: null }), null);
});

test('no offer: a talk goes as it always did. With one there is a card: not taken it is gone, taken it is sent once, as it was offered', async () => {
  const p = await here();
  await meet(p);
  assert.equal(p.shell.talk.phase, 'compose');
  assert.equal(p.$('reply').querySelector('.deal'), null);
  p.$('btn-leave').click(); await pass();
  const offer = { id: 'q1', npc: '守門人', item: '青銅劍', count: 1, price: 300, currency: '銅錢', action: '買下青銅劍' };
  const { bridge } = p.shell, state = Object.getOwnPropertyDescriptor(bridge, 'state');
  Object.defineProperty(bridge, 'state', { configurable: true, get: () => ({ ...(state.get ? state.get.call(bridge) : state.value), quote: { ...offer } }) });
  await meet(p);
  assert.equal(p.shell.talk.phase, 'deal');
  assert.match(p.$('reply').textContent, /青銅劍 × 1300 銅錢持有374 → 74 銅錢/);
  await p.press('reply', '不買');
  assert.equal(p.shell.talk.phase, 'compose');
  input(p).write('再看看'); offer.id = 'q2';
  p.$('btn-leave').click(); await pass(); await meet(p);
  await p.press('reply', '買下青銅劍'); await pass(120);
  assert.deepEqual(p.api.posts().map((x) => x.body.action), ['買下青銅劍']);
  assert.equal(p.shell.player.book.draft('守門人').text, '再看看');
});

test('what was put in the bag: a head, the names, and how many of each; aside while there is still something to fight', async () => {
  const api = playApi({ ids: true });
  Object.assign(api.signIn('p_a'), { hunts: [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 3 }], bag: { ...BAG, currency: 'Shell' } });
  const p = await open({ api, slow: true, supports: { hunts: true, hud: true }, scenes: list({ appearance: 'mist', foes: { boar: '山豬' } }) });
  await came(p); await p.door();
  p.link.hunt('boar'); p.link.hunt('boar'); await pass();
  p.link.beaten('boar'); await pass(200);
  for (const [ms, run] of p.held) if (ms > 500 && ms <= 960) run();
  assert.equal(p.$('loot').querySelector('header').querySelector('b').textContent, '放進背包');
  assert.ok(p.$('loot').querySelectorAll('.count').every((x) => /^[×+] \d+$/.test(x.textContent)));
  assert.ok(p.$('loot').classList.contains('aside'));
  p.link.beaten('boar'); await pass(200);
  assert.ok(!p.$('loot').classList.contains('aside'));
});
