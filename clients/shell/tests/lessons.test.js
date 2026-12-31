// The first steps for somebody new, and whether the scene shows where to go next: said once, in the words of the device,
// kept in this browser, and never in anybody's way.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { LESSONS, createLessons } from '../src/lessons.js';
import { DIDS, readMessage } from '../src/protocol.js';
import { input, list, meet, open, pass, say } from './page.js';

const NEW = { steps: true, guide: true };
const memory = (was = {}) => { const m = new Map(Object.entries(was)); return { getItem: (k) => m.get(k) ?? null, setItem: (k, v) => m.set(k, String(v)), removeItem: (k) => m.delete(k), all: () => Object.fromEntries(m) }; };
const inside = async ({ kept = memory(), supports = NEW, ...more } = {}) => {
  const p = await open({ supports, local: kept, ...more }); p.kept = kept; await p.door(); return p;
};
const lesson = (p) => (p.$('lesson').hidden ? null : p.$('lesson').querySelector('p').textContent);
const did = async (p, what) => { p.link.did(what); await pass(); };
const menu = async (p) => { p.$('btn-menu').click(); await pass(); };
/** What is behind 設定 in the menu. */
const settings = async (p) => { await menu(p); await p.press('menu', '設定'); };
const row = (p, name) => p.$('menu').querySelectorAll('.item').find((x) => x.textContent.startsWith(name));

test('somebody new: walk, talk, the quests; each goes when it is done, and none is there again on the next page', async () => {
  const p = await inside();
  assert.match(lesson(p), /按 W/);
  await did(p, 'walk'); assert.match(lesson(p), /按 E 說話/);
  await meet(p); assert.equal(lesson(p), null);                  // nothing over a talk
  await p.press('talk', '離開'); assert.match(lesson(p), /按 L.*本層任務/);
  await menu(p); assert.equal(lesson(p), null);
  row(p, '本層任務').click(); await pass(); assert.deepEqual(p.sceneSaid('open'), [['quests']]);
  assert.notEqual(lesson(p), null);                              // asked for is not yet there
  await did(p, 'quests'); assert.equal(lesson(p), null);
  assert.equal(lesson(await inside({ kept: p.kept })), null);
});

test('on a phone it says what is done on a phone', async () => {
  const p = await inside({ touch: true });
  const said = [lesson(p)]; await did(p, 'walk'); said.push(lesson(p)); await meet(p); await p.press('talk', '離開'); said.push(lesson(p));
  assert.match(said[0], /左側拖曳/); assert.match(said[1], /點「跟……說話」/); assert.match(said[2], /選單.*本層任務/);
  assert.doesNotMatch(said.join(), /按 [A-Z]/);
});

test('not signed in: to begin to talk is enough, nobody has to sign in for it', async () => {
  const p = await inside({ who: null });
  await did(p, 'walk'); await meet(p); await p.press('talk', '離開');
  assert.match(lesson(p), /本層任務/);
});

test('each can be passed over, and all of them; halfway through it goes on there after a reload', async () => {
  const p = await inside(); await p.press('lesson', '跳過這步'); assert.match(lesson(p), /說話/);
  const q = await inside({ kept: p.kept }); assert.match(lesson(q), /說話/);
  await q.press('lesson', '跳過教學'); assert.equal(lesson(q), null);
  assert.equal(lesson(await inside({ kept: q.kept })), null);
  const r = await inside(); await r.press('lesson', '跳過這步'); await r.press('lesson', '跳過這步');
  assert.ok(!r.$('lesson').textContent.includes('跳過教學'));    // the last one: the same as passing it over
  await r.press('lesson', '跳過這步'); assert.equal(lesson(r), null);
  assert.equal(r.shell.keys.holder, 'scene');
});

test('what was done before it was asked for is not asked for', async () => {
  const p = await inside(); await did(p, 'quests'); await did(p, 'walk'); await meet(p); await p.press('talk', '離開');
  assert.equal(lesson(p), null);
});

test('the help has them again, from the first', async () => {
  const p = await inside({ kept: memory({ 'seed.shell.steps': LESSONS.join() }) }); assert.equal(lesson(p), null);
  await menu(p); row(p, '指南').click(); await pass();
  p.$('log').querySelectorAll('button').find((b) => b.textContent === '重看教學').click(); await pass();
  assert.ok(p.$('log').hidden); assert.match(lesson(p), /按 W/);
});

test('a scene of before, that says nothing of it: no lesson, no switch, no button', async () => {
  const p = await inside({ supports: {} }); assert.equal(lesson(p), null);
  await menu(p); assert.ok(!row(p, '目標提示')); row(p, '指南').click(); await pass();
  assert.ok(!p.$('log').textContent.includes('重看教學'));
  const q = await inside({ supports: { steps: true, open: false } });                      // no quests of its own to be opened
  await did(q, 'walk'); await meet(q); await q.press('talk', '離開'); assert.equal(lesson(q), null);
});

test('where to go next: shown unless it was put away, that is kept, and the scene is told on every page of it', async () => {
  const p = await inside(); assert.deepEqual(p.sceneSaid('guide'), [[true]]);
  await settings(p); const at = row(p, '目標提示'); assert.equal(at.textContent, '目標提示開');
  at.click(); await pass(); assert.equal(at.textContent, '目標提示關'); assert.deepEqual(p.sceneSaid('guide').at(-1), [false]);
  p.load(); await pass(120); assert.deepEqual(p.sceneSaid('guide'), [[false]]);
  const q = await inside({ kept: p.kept }); assert.deepEqual(q.sceneSaid('guide'), [[false]]);
  await settings(q); row(q, '目標提示').click(); await pass(); assert.deepEqual(q.sceneSaid('guide').at(-1), [true]);
  assert.deepEqual((await inside({ kept: q.kept })).sceneSaid('guide'), [[true]]);
});

test('not under the name of the place, not in a cut scene, not behind the door; and the scene can say only what there is', async () => {
  const p = await open({ supports: NEW, local: memory(), slow: true }); assert.equal(lesson(p), null);
  await did(p, 'walk');                                          // (before the player is in: it was not they)
  await p.door(); assert.equal(lesson(p), null); assert.ok(!p.$('arrive').hidden);
  await p.wake(); assert.match(lesson(p), /按 W/);
  p.link.busy(true); await pass(); assert.equal(lesson(p), null); p.link.busy(false); await pass(); assert.match(lesson(p), /按 W/);
  for (const what of ['<b>', null, {}, 'walk,talk', '__proto__']) await did(p, what);
  assert.match(lesson(p), /按 W/);
  await did(p, 'walk'); assert.match(lesson(p), /說話/);
  for (const what of ['meet', '<b>', null, {}, '__proto__']) assert.equal(readMessage({ type: 'did', what }, new Set()), null);
  for (const what of DIDS) assert.deepEqual(readMessage({ type: 'did', what, text: '別的' }, new Set()), { type: 'did', what });
});

test('a browser that keeps nothing, or has something else there: it works for this page', () => {
  const root = { hidden: true, replaceChildren() {}, contains: () => false };
  const bad = { getItem() { throw new Error('blocked'); }, setItem() { throw new Error('blocked'); } };
  globalThis.document = { createElement: () => ({ dataset: {}, style: { setProperty() {} }, addEventListener() {}, append() {}, setAttribute() {}, replaceChildren() {} }) };
  try {
    for (const storage of [bad, null, memory({ 'seed.shell.steps': 'nonsense,,<b>' })]) {
      const l = createLessons({ root, storage, words: (x) => x }); l.draw(true);
      assert.equal(l.step, 'walk'); l.did('walk'); assert.equal(l.step, 'talk');
      if (storage?.all) assert.deepEqual(storage.all(), { 'seed.shell.steps': 'walk' });
    }
  } finally { delete globalThis.document; }
});

test('the lesson takes no word and no key from a talk, whose input is there', async () => {
  const p = await inside(); await meet(p); input(p).write('在嗎'); await did(p, 'walk');
  assert.equal(input(p).value, '在嗎'); assert.ok(p.document.activeElement === input(p));
  await say(p, '在嗎'); assert.equal(p.api.posts().length, 1);
});

test('passed over with the keys: the button is gone, and the keyboard is the scene’s again', async () => {
  for (const [key, which] of [['Enter', '跳過這步'], [' ', '跳過這步'], ['Enter', '跳過教學'], [' ', '跳過教學']]) {
    const p = await inside();
    p.$('btn-menu').focus(); await pass(); assert.equal(p.shell.keys.holder, 'ours');          // (F6, and on with Tab)
    const b = p.$('lesson').querySelectorAll('button').find((x) => x.textContent === which); b.focus();
    assert.ok(p.document.activeElement === b);
    b.key(key); b.click(); await pass();                         // (a browser makes a click of both keys)
    assert.equal(p.shell.keys.holder, 'scene', `${which} ${key}`); assert.ok(!p.iframe.inert); assert.ok(p.document.activeElement === p.iframe);
    p.shell.dispose();
  }
});

test('a panel of the scene is open: the lesson waits, what is done meanwhile counts, and the next one comes afterwards', async () => {
  const p = await inside(); await did(p, 'walk'); assert.match(lesson(p), /說話/);
  p.link.busy(true); await did(p, 'quests'); assert.equal(lesson(p), null);
  p.link.busy(false); await pass(); assert.match(lesson(p), /說話/);
  await did(p, 'talk'); assert.equal(lesson(p), null);           // somebody of the scene's own; and the quests they have seen
});

test('a scene of before leaves no mark, and is told nothing it does not know', async () => {
  const kept = memory();
  const old = await inside({ kept, supports: {} }); await meet(old); await old.press('talk', '離開'); await did(old, 'walk');
  old.shell.link.tell({ type: 'guide', on: false }); await pass();
  assert.equal(kept.getItem('seed.shell.steps'), null); assert.ok(!old.raw.some((m) => m.type === 'guide'));
  const p = await inside({ kept }); assert.match(lesson(p), /按 W/); assert.ok(p.raw.some((m) => m.type === 'guide'));
  p.supports = {}; p.raw.length = 0; p.load(); await pass(120); assert.ok(p.raw.length > 0 && !p.raw.some((m) => m.type === 'guide'));      // another page of it, that does not know it
});

test('where to go next can be put away also in a scene that opens nothing from the menu', async () => {
  const p = await inside({ supports: { guide: true, open: false } }); await menu(p);
  assert.ok(!row(p, '地圖')); await p.press('menu', '設定'); row(p, '目標提示').click(); await pass(); assert.deepEqual(p.sceneSaid('guide').at(-1), [false]);
});

test('the first steps, the guide, the menu and the word beside a character have one name, one sign and one key for a thing', async () => {
  for (const touch of [false, true]) {
    const p = await inside({ touch }); const said = [];
    const at = () => { const l = p.$('lesson'); said.push([l.querySelector('p').textContent, l.querySelector('svg').dataset.icon, l.querySelectorAll('kbd').map((k) => k.textContent)]); };
    at(); await did(p, 'walk'); at();
    p.link.near('guard'); await pass(); const cue = p.$('cue').querySelectorAll('kbd').map((k) => k.textContent);
    await meet(p); await p.press('talk', '離開'); at();
    await menu(p); const side = row(p, '本層任務').querySelector('small').textContent; const sign = row(p, '本層任務').querySelector('svg').dataset.icon;
    row(p, '指南').click(); await pass();
    const by = p.$('log').querySelectorAll('dd'); const guide = Object.fromEntries(p.$('log').querySelectorAll('dt').map((dt, i) => [dt.textContent, [dt.querySelector('svg').dataset.icon, by[i].querySelectorAll('kbd').map((k) => k.textContent), by[i].textContent]]));
    for (const [i, name] of ['移動', '說話', '本層任務'].entries()) {
      const [text, icon, keys] = said[i]; assert.deepEqual([icon, keys], guide[name].slice(0, 2), name);
      assert.ok(text.replaceAll(' ', '').includes(guide[name][2]), `${text} | ${guide[name][2]}`);
      assert.equal(keys.length > 0, !touch);
    }
    assert.deepEqual([cue, side ? [side] : [], sign], [said[1][2], said[2][2], said[2][1]]);
    p.shell.dispose();
  }
});

test('keys put to a tablet while a step is shown, or taken off it: it is said anew, and does not open anew', async () => {
  let touch = true; const p = await inside({ touch: () => touch });
  assert.match(lesson(p), /左側拖曳/); assert.ok(p.$('lesson').querySelector('.win').classList.contains('opens'));
  touch = false; p.link.busy(true); await pass(); p.link.busy(false); await pass();
  assert.match(lesson(p), /按 W/); assert.ok(!p.$('lesson').querySelector('.win').classList.contains('opens'));
  await did(p, 'walk'); assert.ok(p.$('lesson').querySelector('.win').classList.contains('opens'));
});

test('what comes over the scene by itself is read out: a step, whom one stands with and by which key, a word at the top; each once', async () => {
  const p = await inside({ supports: { steps: true } });
  const out = () => p.$('aloud').children.map((x) => x.textContent);
  assert.equal(p.$('aloud').getAttribute('aria-live'), 'polite');
  assert.ok(out().some((x) => /按 W.*移動/.test(x)), out().join('｜'));
  p.link.near('guard'); await pass(); assert.equal(out().at(-1), '跟守門人說話，按 E');
  p.link.near(null); await pass(); p.shell.toast('已重新連線。'); assert.equal(out().at(-1), '已重新連線。');
  const n = out().length; p.shell.link.tell({ type: 'guide', on: true }); await pass(); assert.equal(out().length, n);
  assert.equal(p.$('toast').getAttribute('role'), null);         // a button that is shown with its words already in it
  p.api.signIn('p_b'); p.shell.bridge.connect(); await pass(200);
  assert.ok(!out().includes('已重新連線。'));                     // nothing of the one before
  const q = await inside({ touch: true, supports: {} });
  q.link.near('guard'); await pass(); assert.equal(q.$('aloud').children.at(-1).textContent, '跟守門人說話');
});

test('the guide says the keys that turn the view, for who has no mouse, where the scene has them', async () => {
  const guide = async (more, touch) => { const p = await inside({ touch, scenes: list(more) }); await menu(p); row(p, '指南').click(); await pass(); return p.$('log').querySelector('.how').textContent; };
  assert.match(await guide({ lookKeys: ['Z', 'C'] }), /轉頭拖曳滑鼠，或按ZC/);
  assert.match(await guide({}), /轉頭拖曳滑鼠說話/);
  assert.match(await guide({ lookKeys: ['Z', 'C'] }, true), /轉頭右側拖曳說話/);
});

test('how one runs: in the first step and in the guide, where the list says it; a finger is not told of a key', async () => {
  const run = { key: 'Shift', touch: '點「跑」' };
  const both = async (more, touch) => { const p = await inside({ touch, scenes: list(more) }); const first = lesson(p); await menu(p); row(p, '指南').click(); await pass(); return [first, p.$('log').querySelector('.how').textContent]; };
  const [desk, all] = await both({ run }); assert.equal(desk, '按 W A S D 移動，按住 Shift 跑步'.replace(/ (?=[WASD] )/g, ' ')); assert.match(all, /跑步按住Shift轉頭/);
  const [phone, some] = await both({ run }, true); assert.equal(phone, '在左側拖曳移動，點「跑」跑步'.replace('在左', '在 左').replace('在 左', '在左')); assert.match(some, /跑步點「跑」轉頭/); assert.doesNotMatch(phone + some, /Shift/);
  for (const [more, touch] of [[{}, false], [{}, true], [{ run: { key: 'Shift' } }, true], [{ run: { touch: '點「跑」' } }, false], [{ run: 'Shift' }, false], [{ run: { key: 5 } }, false]]) assert.doesNotMatch((await both(more, touch)).join(), /奔跑|跑步|Shift/);
});

test('loop scenes: the talk step waits for someone, without duplicating the thumb button', async () => {
  for (const touch of [false, true]) {
    const p = await inside({ touch, supports: { ...NEW, loop: true, thumbs: touch, hails: touch } });
    await did(p, 'walk');
    assert.equal(lesson(p), null);
    p.link.near('guard'); await pass();
    assert.match(lesson(p), /說話/);
    assert.equal(p.$('cue').hidden, touch);
    p.link.busy(true); await pass(); assert.equal(lesson(p), null);
    p.link.busy(false); await pass(); assert.match(lesson(p), /說話/);
    p.link.near(null); await pass(); assert.equal(lesson(p), null);
    p.link.near('guard'); await pass(); assert.match(lesson(p), /說話/);
  }
});

test('the button to talk is ours, unless the scene says that it has one of its own, and it is played with fingers now', async () => {
  for (const [name, supports, touch, ours] of [
    ['a scene of before, played with both thumbs', { loop: true, thumbs: true }, true, true],
    ['... with keys', { loop: true, thumbs: true }, false, true],
    ['one with a button of its own', { loop: true, thumbs: true, hails: true }, true, false],
    ['... that knows of nothing else', { hails: true }, true, false],
    ['... with keys: that button is for thumbs', { loop: true, thumbs: true, hails: true }, false, true],
  ]) {
    const p = await inside({ touch, supports: { ...NEW, ...supports } });
    p.link.near('guard'); await pass();
    assert.equal(p.$('cue').hidden, !ours, name);
    if (ours) { assert.match(p.$('cue').textContent, /跟守門人說話/, name); p.$('cue').click(); await pass(); assert.equal(p.document.body.dataset.state, 'talk', name); }
    p.shell.dispose();
  }
});

test('keys put to a tablet: the button is ours from then on, and the scene’s again without them', async () => {
  let touch = true; const p = await inside({ touch: () => touch, supports: { ...NEW, hails: true } });
  p.link.near('guard'); await pass(); assert.ok(p.$('cue').hidden);
  touch = false; p.link.busy(true); await pass(); p.link.busy(false); await pass(); assert.ok(!p.$('cue').hidden);
  touch = true; p.link.busy(true); await pass(); p.link.busy(false); await pass(); assert.ok(p.$('cue').hidden);
});
