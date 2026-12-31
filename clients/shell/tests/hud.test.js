// What is over the scene while one walks: where there is room for it on every screen, which of it is wanted, and that it is
// remembered. The scene draws it; here is what the scene is told.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { event } from '../../web/tests/mini-dom.js';
import { createHud, layout } from '../src/hud.js';
import { LESSONS } from '../src/lessons.js';
import { readMessage } from '../src/protocol.js';
import { readScene } from '../src/scenes.js';
import { list, meet, open, pass, read, SHELL } from './page.js';

const memory = (was = {}) => { const m = new Map(Object.entries(was)); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), all: () => Object.fromEntries(m) }; };
const DONE = { 'seed.shell.steps': LESSONS.join() };
const NEW = { steps: true, guide: true, hud: true };
const inside = async ({ kept = memory(DONE), supports = NEW, size = [1280, 720], ...more } = {}) => {
  const p = await open({ supports, local: kept, ...more }); p.kept = kept; p.size = (w, h) => { p.window.innerWidth = w; p.window.innerHeight = h; p.window.dispatchEvent(event('resize')); return pass(); };
  p.window.innerWidth = size[0]; p.window.innerHeight = size[1]; await p.door(); return p;
};
const told = (p) => p.sceneSaid('hud').at(-1)?.[0];
const plain = (x) => JSON.parse(JSON.stringify(x));
const settings = async (p) => { p.$('btn-menu').click(); await pass(); await p.press('menu', '設定'); };
const row = (p, name) => p.$('menu').querySelectorAll('.item').find((x) => x.textContent.startsWith(name));
const press = async (p, name) => { row(p, name).click(); await pass(); };

const SIZES = [[390, 844], [440, 956], [844, 390], [956, 440], [320, 568], [568, 320], [700, 900], [701, 900], [1280, 720], [1920, 1080], [2560, 1440]];
const NOTCHES = [{}, { top: 59, bottom: 34 }, { left: 59, right: 59, bottom: 21 }];

test('on every screen: inside it, clear of what the device cuts off, and 16 px and more from the menu button', () => {
  for (const [w, h] of SIZES) for (const safe of NOTCHES.filter((n) => !n.left || w > h)) for (const map of [true, false]) {
    const at = layout({ w, h, safe, map }); const what = `${w}x${h} ${JSON.stringify(safe)} ${map}`;
    const menu = { left: w - Math.max(14, safe.right ?? 0) - 48, bottom: Math.max(12, safe.top ?? 0) + 48 };         // (.round in shell.css)
    for (const box of [at.words, map && { ...at.map, w: at.map.size, h: at.map.size }].filter(Boolean)) {
      assert.ok(box.x >= Math.max(14, safe.left ?? 0) && box.y >= Math.max(12, safe.top ?? 0), what);
      assert.ok(box.x + box.w <= menu.left - 16, `${what}: ${box.x + box.w} ${menu.left}`);
      assert.ok(box.y + box.h <= at.end && at.end < h, what);
    }
    if (map) { assert.ok(at.map.size >= 104, what); assert.ok(at.words.x >= at.map.x + at.map.size + 12, what); }
    assert.ok(at.words.w >= 96, `${what}: ${at.words.w}`);
  }
  assert.match(read('../shell.css'), /\.round \{ position: fixed; top: max\(12px, env\(safe-area-inset-top\)\); right: max\(14px, env\(safe-area-inset-right\)\);[^}]*width: 48px; height: 48px;/);
});

test('told once in the scene, not under the name of the place, not in a talk; and anew when the window is another size', async () => {
  const p = await inside({ slow: true }); assert.deepEqual([told(p).map, told(p).words], [null, null]); assert.ok(!p.$('arrive').hidden);
  await p.wake(); await pass(); const at = layout({ w: 1280, h: 720 });
  assert.deepEqual(plain(told(p)), { lite: false, map: at.map, words: at.words, goal: true, life: true, safe: { top: 0, right: 0, bottom: 0, left: 0 } });
  await meet(p); assert.deepEqual([told(p).map, told(p).words], [null, null]);
  await p.press('talk', '離開'); assert.deepEqual(plain(told(p).map), at.map);
  await p.size(390, 844); assert.deepEqual(plain(told(p).words), layout({ w: 390, h: 844 }).words);
  p.load(); await pass(120); assert.deepEqual(plain(told(p).words), layout({ w: 390, h: 844 }).words);      // another page of the scene
});

test('full and lite; each of the three by itself; and all of it is there again on the next page', async () => {
  const p = await inside(); await settings(p);
  assert.deepEqual(['完整', '精簡', '小地圖', '目標', '血量'].map((n) => row(p, n).lastElementChild.textContent), ['使用中', '', '開', '開', '開']);
  await press(p, '精簡'); assert.deepEqual([told(p).lite, told(p).map, told(p).goal, told(p).life], [true, null, true, true]); assert.notEqual(told(p).words, null);
  assert.deepEqual([row(p, '精簡').getAttribute('aria-pressed'), row(p, '完整').getAttribute('aria-pressed'), row(p, '小地圖').lastElementChild.textContent], ['true', 'false', '關']);
  await press(p, '小地圖'); assert.ok(told(p).lite && told(p).map !== null);
  await press(p, '血量'); await press(p, '目標'); assert.deepEqual([told(p).goal, told(p).life], [false, false]); assert.deepEqual(p.sceneSaid('guide').at(-1), [false]);
  const q = await inside({ kept: p.kept }); assert.deepEqual([told(q).lite, told(q).map !== null, told(q).goal, told(q).life], [true, true, false, false]);
  await settings(q); await press(q, '完整'); assert.deepEqual([told(q).lite, told(q).map !== null, told(q).goal, told(q).life], [false, true, true, true]);
  assert.deepEqual(q.kept.all(), { ...DONE, 'seed.shell.guide': '1', 'seed.shell.hud': 'full,,' });
});

test('what is shown first is one word of the list of scenes; who has chosen keeps what they chose', async () => {
  const lite = async (more) => { const p = await inside(more); return told(p).lite; };
  assert.deepEqual([await lite(), await lite({ scenes: list({ hud: 'lite' }) }), await lite({ scenes: list({ hud: 'full' }) }), await lite({ scenes: list({ hud: 'nonsense' }) })], [false, true, false, false]);
  assert.deepEqual([await lite({ scenes: list({ hud: 'device' }) }), await lite({ scenes: list({ hud: 'device' }), touch: true })], [false, true]);
  const kept = memory(DONE); const p = await inside({ kept }); await settings(p); await press(p, '小地圖');           // (one switch is not a density: another word in the list still counts)
  assert.equal(await lite({ kept, scenes: list({ hud: 'lite' }) }), true);
  await press(p, '完整'); assert.equal(await lite({ kept, scenes: list({ hud: 'lite' }) }), false);
  assert.equal(readScene(list(), 'one', `${SHELL}/clients/shell/`).hud, 'full');
});

test('on a small screen a first step has the place of the map, until they are done, or the player asks for the map', async () => {
  const p = await inside({ kept: memory(), size: [390, 844], touch: true }); assert.ok(!p.$('lesson').hidden); assert.equal(told(p).map, null);
  await p.press('lesson', '跳過教學'); assert.notEqual(told(p).map, null);
  const q = await inside({ kept: memory({ 'seed.shell.hud': ',1,' }), size: [390, 844], touch: true }); assert.ok(!q.$('lesson').hidden); assert.notEqual(told(q).map, null);
  const desk = await inside({ kept: memory() }); assert.ok(!desk.$('lesson').hidden); assert.notEqual(told(desk).map, null);
  assert.equal(told(p).goal, true);                              // where to go does not end with the lessons
});

test('a scene of before is told nothing of it, has its one switch, and its lesson is where it was', async () => {
  const p = await inside({ supports: { steps: true, guide: true } }); assert.ok(!p.raw.some((m) => m.type === 'hud')); assert.equal(p.document.body.dataset.hud, 'none');
  await settings(p); assert.ok(row(p, '目標提示') && !row(p, '小地圖') && !row(p, '完整'));
  const q = await inside(); assert.equal(q.document.body.dataset.hud, 'desk'); await settings(q); assert.ok(!row(q, '目標提示'));
  assert.match(read('../shell.css'), /\n\.lesson \{ position: fixed; left: 50%; top: calc\(max\(14px, env\(safe-area-inset-top\)\) \+ 46px\)/);
});

test('left and right the other way round: the scene says it, the browser keeps it, and every page of the scene is given it', async () => {
  const PLAYED = { ...NEW, thumbs: true };
  const p = await inside({ kept: memory(), supports: PLAYED, size: [844, 390], touch: true });
  assert.deepEqual([told(p).swap, p.document.body.dataset.thumbs, p.$('lesson').textContent.includes('在左側拖曳移動')], [false, 'usual', true]);
  p.link.swapped(true); await pass();
  assert.deepEqual([told(p).swap, p.document.body.dataset.thumbs, p.$('lesson').textContent.includes('在右側拖曳移動')], [true, 'swapped', true]);
  assert.equal(p.kept.all()['seed.shell.swap'], '1');
  p.load(); await pass(120); assert.equal(told(p).swap, true);                    // another page of the scene
  const q = await inside({ kept: p.kept, supports: PLAYED, size: [844, 390], touch: true }); assert.deepEqual([told(q).swap, q.document.body.dataset.thumbs], [true, 'swapped']);
  q.link.swapped(false); await pass(); assert.deepEqual([told(q).swap, q.kept.all()['seed.shell.swap']], [false, '0']);
  // one that is not played so has the words of always, and so has a mouse; and nothing but yes or no is taken
  const old = await inside({ kept: memory({ 'seed.shell.swap': '1' }), size: [844, 390], touch: true }); assert.ok(!('swap' in told(old))); assert.ok(old.$('lesson').textContent.includes('在左側拖曳移動')); assert.equal(old.document.body.dataset.thumbs, 'none');
  const desk = await inside({ kept: memory({ 'seed.shell.swap': '1' }), supports: PLAYED }); assert.equal(desk.document.body.dataset.thumbs, 'none'); assert.ok(desk.$('lesson').textContent.includes('W'));
  assert.deepEqual([readMessage({ type: 'swapped', on: true, note: 'x' }, new Set()), readMessage({ type: 'swapped', on: 'x' }, new Set())], [{ type: 'swapped', on: true }, null]);
});

test('it is of the browser: nothing about anybody; and a browser that keeps nothing, or something else, has it for this page', () => {
  const bad = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } };
  for (const storage of [bad, null, memory({ 'seed.shell.hud': '<b>,2,yes,1' })]) {
    let goal = true; const h = createHud({ storage, goal: () => goal, setGoal: (on) => { goal = on; } });
    assert.deepEqual([h.density, h.shows('map'), h.shows('life')], ['full', true, true]);
  }
  const { tell } = createHud({ goal: () => true, setGoal() {} }).message({ on: true, w: 390, h: 844, safe: { top: 59 } });
  assert.deepEqual(Object.keys(tell), ['type', 'lite', 'map', 'words', 'goal', 'life', 'safe']); assert.deepEqual(tell.safe, { top: 59, right: 0, bottom: 0, left: 0 });
});
