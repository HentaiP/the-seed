// What must not happen, one case for each guard of the page: found by breaking the guards one by one. States and structure
// are asked for here, not sentences: how something is said may change.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { playApi } from '../../web/tests/play-api.js';
import { event, miniStorage } from '../../web/tests/mini-dom.js';
import { STRINGS, t } from '../../web/src/strings.js';
import { describeDelivery, describeEnded } from '../src/delivery.js';
import { KEPT_MS, createKept } from '../src/kept.js';
import { paginate } from '../src/pages.js';
import { input, list, lose, meet, open, pass, say, steal } from './page.js';
import { setGlobal } from './globals.js';

const HERE = list({ signInHere: true });
const text = (p, id) => p.$(id).textContent;
const phase = (p) => p.shell.talk.phase;
const state = (p) => p.document.body.dataset.state;
const line = (said) => ({ kind: 'line', name: '守門人', text: said });
const tale = (said) => ({ kind: 'narration', text: said });
const inside = async (options) => { const p = await open(options); await p.door(); return p; };
const talking = async (options) => { const p = await inside(options); await meet(p); return p; };
const look = async (p) => { p.shell.bridge.connect(); await pass(160); };
const main = (p, id = 'door') => p.$(id).querySelector('.main');
const answer = async (p, parts = [tale('他抬起頭。'), line('門還開著。')]) => { const s = p.api.streams.at(-1); p.api.commit(s.turnId, parts.map((x) => x.text).join(''), { passages: parts }); s.now(); await pass(160); };
const newcomer = (more) => { const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { character: false, ...more }); return api; };
const ask = (n = 1) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明' });

test('a frame that is not let have the keys in the very task it stops being inert (Firefox) has them right after: nobody has to press the picture first', async () => {
  const p = await inside();
  const { focus } = p.iframe;
  let task = null;                                              // of the last time it stopped being inert
  let inert = p.iframe.inert;
  Object.defineProperty(p.iframe, 'inert', { get: () => inert, set(on) { if (inert && !on) { task = {}; const mine = task; setTimeout(() => { if (task === mine) task = null; }, 0); } inert = on; } });
  p.iframe.focus = () => { if (!inert && task === null) focus(); };
  p.$('btn-menu').click(); await pass();
  assert.ok(p.document.activeElement !== p.iframe);
  p.document.activeElement.key('Escape');
  await new Promise((r) => { setTimeout(r, 5); }); await pass();
  assert.ok(p.document.activeElement === p.iframe);
  // opened again at once: it is not given what is ours by then
  p.$('btn-menu').click(); p.document.activeElement.key('Escape'); p.$('btn-menu').click();
  await new Promise((r) => { setTimeout(r, 5); }); await pass();
  assert.ok(p.document.activeElement !== p.iframe);
});

// ───────────────────────────────── the frame

test('only the scene’s own window is listened to, and only without an origin', async () => {
  const p = await open({ kit: false });
  const ready = { seed: 'scene', type: 'ready', versions: [1], supports: [] };
  p.fromWindow(ready, { source: {} }); await pass();
  p.fromWindow(ready, { source: null }); await pass();
  for (const origin of ['http://localhost:8792', 'http://127.0.0.1:8790', '']) { p.fromWindow(ready, { origin }); await pass(); }
  assert.ok(!p.shell.link.connected);
  assert.equal(p.toScene.length, 0);
  p.fromWindow(ready); await pass();
  assert.ok(p.shell.link.connected);
});

test('a scene that speaks another version gets no port, and the way to the text client is there', async () => {
  const p = await open({ kit: false });
  p.fromWindow({ seed: 'scene', type: 'ready', versions: [7], supports: [] }); await pass();
  assert.ok(!p.shell.link.connected);
  assert.equal(p.toScene.length, 0);
  assert.equal(p.shell.door.view, 'trouble');
});

test('a page that is there and says nothing: soon, or on a slow connection three times what the page took to come', async () => {
  for (const [took, wait] of [[0, 30], [200, 600], [9000, 900]]) {              // (never longer than a scene that says nothing at all gets)
    let at = 0;
    const waits = []; const { setTimeout: real } = globalThis;
    const p = await open({ kit: false, frame: { now: () => at, lostMs: 30, slowMs: 900 } });
    at += took;
    globalThis.setTimeout = (fn, ms, ...more) => { waits.push(ms); return real(fn, ms, ...more); };
    try { p.iframe.dispatchEvent(event('load')); } finally { globalThis.setTimeout = real; }
    assert.deepEqual(waits, [wait]);
    if (wait === 30) { await new Promise((r) => { setTimeout(r, 60); }); assert.equal(p.shell.door.view, 'trouble'); }
  }
});

test('a little too much for seconds on end, or a page of the scene after another: taken off', async () => {
  let at = 1000;
  const p = await open({ frame: { now: () => at } });
  const burst = () => { for (let i = 0; i < 300; i += 1) p.fromWindow({ any: i }); };
  for (let s = 0; s < 4; s += 1) { burst(); at += 1000; }
  at += 5000;                                                   // a rest: it begins again
  for (let s = 0; s < 5; s += 1) { burst(); at += 1000; }
  assert.ok(p.iframe.parentNode);
  burst(); at += 1000; burst(); await pass();
  assert.ok(!p.iframe.parentNode);
  const q = await open({ kit: false, frame: { now: () => at } });
  const again = () => { at += 1000; q.fromWindow({ seed: 'scene', type: 'ready', versions: [1], supports: [] }); };
  for (let i = 0; i < 12; i += 1) again();
  assert.ok(q.iframe.parentNode);
  again(); await pass();
  assert.ok(!q.iframe.parentNode);
});

test('left with the sign-in ended for longer than anything is kept: another player begins with a scene of their own, the same one goes on in theirs', async () => {
  for (const who of ['p_b', 'p_a']) {
    let at = 1000;
    const api = playApi({ ids: true });
    const p = await inside({ api, slow: true, player: { wall: () => at } }); const frame = p.iframe;
    api.signOut(); await look(p);
    at += KEPT_MS + 1000; p.shell.player.save();                 // (what pressing to sign in does first)
    api.signIn(who); await look(p);
    assert.equal(p.document.querySelector('iframe') === frame, who === 'p_a', who);
  }
});

test('another player: a new frame in the place of the old one, inert behind the door, and nothing known of it yet', async () => {
  const p = await inside({ supports: { progress: true }, who: null });
  p.link.progress(1); await pass(); assert.equal(state(p), 'walk');
  p.api.signIn('p_a'); await look(p);
  p.link.near('guard'); await pass();
  const old = p.iframe;
  p.api.signIn('p_b'); await look(p);
  assert.ok(p.iframe !== old && old.parentNode === null);
  assert.equal(p.$('scene-place').children.length, 1);
  assert.ok(p.iframe.inert);
  assert.equal(state(p), 'door');
  p.load(); await pass(120); await p.door();
  assert.equal(state(p), 'door');                               // that the last one was all there says nothing of this one
  p.link.progress(1); await pass();
  assert.equal(state(p), 'walk');
  assert.ok(p.$('cue').hidden);
});

// ───────────────────────────────── the keyboard

test('a press on the picture just when something opened may still reach it: that once is no theft', async () => {
  let at = 100000;
  const p = await inside({ now: () => at });
  at += 5000; await meet(p);
  at += 100; steal(p); await pass(); assert.ok(p.iframe.parentNode);
  at += 100; steal(p); await pass(); assert.ok(p.iframe.parentNode);   // the first that counts
  at += 100; steal(p); await pass(); assert.ok(!p.iframe.parentNode);
});

test('on a phone with keys of its own the cursor goes into the input by itself, as at a desk', async () => {
  const p = await inside({ touch: true });
  await meet(p); assert.ok(p.document.activeElement !== input(p));
  await p.press('talk', '離開');
  p.document.activeElement.key('a', { code: 'KeyA' });
  await meet(p); assert.ok(p.document.activeElement === input(p));
});

// ───────────────────────────────── writing and reading

test('an input method’s own Enter and Escape are not ours, and a key held down sends once', async () => {
  const p = await talking();
  input(p).write('在嗎');
  for (const more of [{ isComposing: true }, { keyCode: 229 }, { repeat: true }]) { input(p).key('Enter', more); await pass(); assert.equal(p.api.posts().length, 0, JSON.stringify(more)); }
  input(p).key('Escape', { isComposing: true }); await pass();
  assert.equal(phase(p), 'compose');
  input(p).key('Enter'); await pass(120);
  assert.equal(p.api.posts().length, 1);
});

test('for a moment after the page changed by itself a press neither turns the page nor sends', async () => {
  let at = 0;
  const p = await open({ now: () => at, freshMs: 500, talk: { fits: (some) => some.length < 2 } });
  at += 1000; await p.door(); await meet(p); at += 1000;
  await say(p, '在嗎'); at += 1000; await answer(p);
  const first = text(p, 'line');
  p.$('talk').key(' '); await pass(); assert.equal(text(p, 'line'), first);
  at += 600; p.$('talk').key(' '); await pass(); assert.notEqual(text(p, 'line'), first);
  assert.equal(phase(p), 'compose');
  input(p).write('再問'); input(p).key('Enter'); await pass(120); assert.equal(p.api.posts().length, 1);
  at += 600; input(p).key('Enter'); await pass(120); assert.equal(p.api.posts().length, 2);
});

test('the talk key is never heard to go up: after a while the cursor goes in all the same', async () => {
  const p = await inside({ slow: true });
  await p.wake(); p.slow = true;
  p.ports.at(-1).postMessage({ type: 'meet', npc: 'guard', held: true }); await pass();
  assert.ok(p.document.activeElement !== input(p));
  await p.wake();
  assert.ok(p.document.activeElement === input(p));
});

test('the window has another size while an answer is read: new pages from its beginning, not said again; the old ones do not end it', async () => {
  let room = 2;
  const p = await talking({ slow: true, talk: { letterMs: 601, fits: (some) => some.length <= room } });
  p.window.innerWidth = 800; p.window.innerHeight = 600; p.window.dispatchEvent(event('resize'));
  await say(p, '在嗎'); await answer(p, [line('門還開著。'), line('進來。')]);
  assert.equal(phase(p), 'read');
  assert.equal(p.$('line').children.length, 2);
  const spoken = p.spoken.filter(Boolean).length;
  const typing = () => { const [mine, others] = [[], []]; for (const h of p.held.splice(0)) (h[0] % 601 ? others : mine).push(h); p.held.push(...others); return mine; };
  const old = typing();
  room = 1; p.window.innerWidth = 500; p.window.dispatchEvent(event('resize')); await pass();
  assert.equal(p.$('line').children.length, 1);
  assert.equal(p.spoken.filter(Boolean).length, spoken);
  typing();                                                     // (the new pages stand still meanwhile)
  for (let next = old; next.length; next = typing()) { for (const [, go] of next) go(); await pass(); }
  assert.equal(phase(p), 'read');
});

test('left while the letters are fetched, or while it is read: nothing comes after, and the voice stops', async () => {
  const p = await talking({ talk: { fits: (some) => some.length < 2 } });
  p.window.getComputedStyle = () => ({ font: '20px x' });
  let come; p.document.fonts = { load: () => new Promise((r) => { come = r; }) };
  setGlobal('setTimeout', () => 'never');                       // (only the letters end the wait here)
  await say(p, '在嗎'); await answer(p);
  assert.equal(phase(p), 'read');
  await p.press('talk', '離開');
  come(); await pass();
  assert.equal(phase(p), null);
  assert.equal(p.spoken.filter(Boolean).length, 0);
  assert.equal(text(p, 'line'), '');
  const q = await talking({ talk: { fits: (some) => some.length < 2 } });
  await say(q, '在嗎'); await answer(q, [line('一'), line('二')]);
  assert.equal(phase(q), 'read');
  assert.ok(q.spoken.at(-1));
  await q.press('talk', '離開');
  assert.equal(q.spoken.at(-1), null);
  assert.deepEqual([text(q, 'who'), text(q, 'role')], ['', '']);
});

test('an answer that comes when the player has to answer a new notice first is in the record, not read out behind the question', async () => {
  const p = await talking();
  await say(p, '在嗎');
  p.api.player('p_a').consent = ask(2); await look(p);
  assert.equal(p.shell.player.need, 'consent');
  await answer(p);
  assert.equal(p.spoken.filter(Boolean).length, 0);
  assert.equal(p.shell.talk.about('守門人'), 'owed');            // (it waits)
  assert.doesNotMatch(text(p, 'line'), /門還開著/);
  assert.ok(p.shell.book.lines('守門人').some((l) => /門還開著/.test(JSON.stringify(l))));
});

test('another player in the middle of a talk: the new frame is inert as well', async () => {
  const p = await talking();
  const old = p.iframe;
  p.api.signIn('p_b'); await look(p);
  assert.ok(p.iframe !== old && p.iframe.inert);
  assert.equal(state(p), 'door');
});

test('an answer nobody has heard is only for whom it was', async () => {
  const p = await talking();
  await say(p, '在嗎'); await p.press('talk', '離開'); await answer(p);
  assert.equal(p.shell.talk.about('守門人'), 'owed');
  p.api.signIn('p_b'); await look(p);
  assert.equal(p.shell.talk.about('守門人'), null);
});

test('what was done elsewhere, with nobody of here, is nobody’s answer', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a'); const t = api.otherTab('p_a', '四處看看');
  const p = await inside({ api, who: null });
  p.link.near('guard'); await pass();
  api.commit(t.id, '風停了。'); api.streams.at(-1).now(); await pass(160);
  assert.ok(!p.shell.bridge.state.turnActive);
  for (const name of ['守門人', '鐵匠']) assert.equal(p.shell.talk.about(name), null);
  assert.doesNotMatch(p.told.join(), /undefined|null|Symbol|想好了/);
});

test('a scene that knows no acts is only told that somebody thinks', async () => {
  const p = await talking({ supports: { acts: false } });
  await say(p, '在嗎'); p.beat(); await pass();
  const acts = p.raw.filter((m) => m.type === 'thinking' && m.on).map((m) => m.act);
  assert.ok(acts.length >= 1);
  assert.deepEqual([...new Set(acts)], ['think']);
});

// ───────────────────────────────── the server says something

test('the hour of another zone is not the hour here', async () => {
  const api = playApi({ ids: true });
  api.hours['z-2'] = { period: 'night', weather: 'rain' };
  api.signIn('p_a').zone = 'z-2';
  const p = await inside({ api, who: null });
  assert.deepEqual(p.sceneSaid('time').at(-1), [null, null]);
});

test('at the top: what is urgent comes first and what it interrupts comes back; new announcements are counted, not queued', async () => {
  const p = await inside({ slow: true });
  while (!p.$('toast').hidden) p.$('toast').click();
  const { toast } = p.shell;
  toast('一'); toast('急', 'urgent');
  assert.equal(text(p, 'toast'), '急');
  p.$('toast').click(); assert.equal(text(p, 'toast'), '一');
  toast('公告甲', 'notice'); toast('公告乙', 'notice'); toast('公告丙', 'notice');
  p.$('toast').click(); assert.match(text(p, 'toast'), /3/);
  p.$('toast').click(); assert.ok(p.$('toast').hidden);
});

test('while a window is open nothing is said over it, and nothing is lost: what comes waits, what was being said is said again', async () => {
  const p = await inside({ slow: true });
  const { toast, bridge } = p.shell; const said = () => (p.$('toast').hidden ? null : text(p, 'toast')); const none = () => { while (said() !== null) p.$('toast').click(); };
  const later = () => pass(200); const esc = () => { p.document.activeElement.key('Escape'); return pass(); };
  none(); toast('正在說的'); p.$('btn-menu').click(); await pass();
  assert.equal(said(), null);
  toast('一般的'); toast('急的', 'urgent'); toast('公告甲', 'notice'); await pass(); assert.equal(said(), null);
  p.told.length = 0;
  await p.press('menu', '指南'); assert.equal(said(), null); await esc(); assert.equal(said(), null); await esc(); await later();          // (from one window to another, and closed)
  assert.equal(said(), '急的'); assert.deepEqual(p.told.filter((x) => x === '正在說的'), []);
  p.$('toast').click(); assert.equal(said(), '正在說的'); p.$('toast').click(); assert.equal(said(), '一般的'); p.$('toast').click(); assert.equal(said(), '公告甲'); p.$('toast').click(); assert.equal(said(), null);
  // Read in the list of announcements: that is enough
  p.$('btn-menu').click(); await pass(); toast('公告乙', 'notice'); toast('還有一件'); await esc(); p.$('btn-menu').click(); await pass();
  await p.press('menu', '公告'); assert.match(text(p, 'log'), /公告乙/); await esc(); await esc(); await later();
  assert.equal(said(), '還有一件'); p.$('toast').click(); assert.equal(said(), null);
  // Cut off and back meanwhile: there is nothing to tell. Cut off still: that is told
  p.$('btn-menu').click(); await pass(); p.api.down = true; await bridge.connect(); await pass(50); p.api.down = false; await bridge.connect(); await pass(50);
  await esc(); await later(); assert.equal(said(), null); assert.ok(!p.told.some((x) => /重新連線/.test(x)));
  p.$('btn-menu').click(); await pass(); p.api.down = true; await bridge.connect(); await pass(50); await esc(); await later(); assert.match(said(), /重新連線中/);
});

test('in a step over the scene only what is about the press itself is said; the rest once the step is gone', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a').zone = 'z-2';
  const p = await inside({ api, who: null, slow: true });
  const { toast } = p.shell; const said = () => (p.$('toast').hidden ? null : text(p, 'toast'));
  while (said() !== null) p.$('toast').click();
  p.$('btn-menu').click(); await pass(); await p.press('menu', '繼續');
  assert.equal(p.document.body.dataset.state, 'over');
  toast('公告甲', 'notice'); await pass(200); assert.equal(said(), null);
  toast('再按一次離開。', 'ask'); assert.equal(said(), '再按一次離開。'); p.$('toast').click(); assert.equal(said(), null);
  await p.press('door', '返回'); await pass(200); assert.equal(said(), '公告甲');
});

test('what was going to be said to one player is not said to the next; nor is their question asked on', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').consent = { ...ask(), state: 'declined', version: 1 };
  const p = await inside({ api, who: null, slow: true });
  p.shell.toast('甲的事'); p.shell.toast('甲的另一件事');
  p.$('btn-menu').click(); await pass(); await p.press('menu', '設定'); await p.press('menu', '資料使用');
  assert.ok(p.$('consent-dialog').open);
  api.signIn('p_b').consent = ask(); await look(p);
  assert.doesNotMatch(text(p, 'toast'), /甲/);
  assert.ok(!p.$('consent-dialog').open);
  while (!p.$('toast').hidden) { assert.doesNotMatch(text(p, 'toast'), /甲/); p.$('toast').click(); }
});

test('the scene is closed while it is open: there is a way to try again', async () => {
  let closed = false;
  const p = await inside({ readList: async () => list({ closed }) });
  let loaded = 0; p.window.location.reload = () => { loaded += 1; };
  closed = true; p.looked(); await pass(120);
  assert.equal(p.shell.door.view, 'trouble');
  main(p).click(); await pass();
  assert.equal(loaded, 1);
});

// ───────────────────────────────── the question about the player's data

test('the question that has to be answered cannot be closed; the answer is to the notice that was shown', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').consent = ask(4);
  const p = await open({ api, who: null });
  main(p).click(); await pass(120);
  const dialog = p.$('consent-dialog');
  assert.ok(dialog.open);
  assert.equal(text(p, 'consent-current'), '');                 // (that they have not answered is why it is there)
  let stopped = false; dialog.dispatchEvent({ type: 'cancel', preventDefault() { stopped = true; } });
  assert.ok(stopped);
  dialog.close(); await pass();                                 // (a browser may do it all the same)
  assert.ok(dialog.open);
  p.$('btn-consent-decline').click(); await pass(160);
  assert.deepEqual(api.requests.filter((r) => /consent/.test(r.line)).map((r) => r.body), [{ collect: false, version: 4 }]);
  assert.ok(!dialog.open);
});

test('a question that nobody asks any more goes', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').consent = ask();
  const p = await open({ api, who: null });
  main(p).click(); await pass(120);
  assert.ok(p.$('consent-dialog').open);
  api.player('p_a').consent = null; await look(p);
  assert.ok(!p.$('consent-dialog').open);
});

// ───────────────────────────────── the door

test('a press counts once the player can have seen what it is on', async () => {
  let at = 0;
  const p = await open({ who: null, now: () => at, freshMs: 500 });
  main(p).click(); await pass(); assert.equal(p.windows.length, 0);
  at = 600; main(p).click(); await pass(); assert.equal(p.windows.length, 1);
});

test('a name: what is typed stays when the state is read again; sent once; a wrong appearance is not sent; no door in between', async () => {
  const api = newcomer({ zone: 'z-2', open: ['z-1'] });
  const p = await open({ api, who: null });
  main(p).click(); await pass();
  const name = p.$('name'); name.value = '旅人甲'; await look(p);
  assert.ok(p.$('name') === name && name.value === '旅人甲');
  p.$('looks').value = '紅\u0007髮'; main(p).click(); await pass();
  assert.equal(api.count('POST /character'), 0);
  assert.notEqual(text(p, 'looks-error'), '');
  p.$('looks').value = '紅髮';
  const views = []; const { door } = p.shell; const show = door.show; door.show = function seen(o) { views.push(o.view); return show.call(this, o); };
  name.key('Enter'); name.key('Enter'); await pass(200);
  assert.equal(api.count('POST /character'), 1);
  assert.deepEqual([...new Set(views)].filter((v) => v !== 'name'), ['travel']);
});

test('the way here: a journey that fails says so and can be tried again; where there is none, only the text client', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').zone = 'z-2';
  const p = await open({ api, who: null });
  main(p).click(); await pass();
  assert.equal(p.shell.door.view, 'travel');
  api.rule('POST /travel', { before: [500, 'internal'] });
  main(p).click(); await pass(120);
  assert.equal(p.shell.door.view, 'travel');
  assert.notEqual(p.$('door').querySelector('.err').textContent, '');
  assert.ok(!main(p).disabled);
  main(p).click(); await pass(160);
  assert.equal(api.player('p_a').zone, 'z-1');
  const far = playApi({ zones: { 'z-3': '遠方' }, ids: true });
  far.signIn('p_a');
  const q = await open({ api: far, who: null });
  main(q).click(); await pass();
  assert.equal(q.shell.door.view, 'travel');
  assert.ok(!main(q));
  assert.equal(q.$('door').querySelector('a').getAttribute('href'), '/');
});

// ───────────────────────────────── what goes with the page

const link = (p, id = 'menu') => { const e = event('click'); let stopped = false; e.preventDefault = () => { stopped = true; }; p.$(id).querySelectorAll('a').find((a) => a.getAttribute('href') === '/').dispatchEvent(e); return stopped; };
const unload = (p) => { const e = event('beforeunload'); let stopped = false; e.preventDefault = () => { stopped = true; }; p.window.dispatchEvent(e); return stopped; };

test('what the player has in the scene goes with the page: said once, whichever way they leave, and not when there is nothing', async () => {
  for (const [first, then] of [[link, unload], [unload, link]]) {
    const p = await inside();
    p.$('btn-menu').click(); await pass();
    assert.ok(!unload(p) && !link(p));
    p.link.carries(true); await pass();
    assert.ok(first(p)); assert.ok(!first(p) && !then(p));
    p.shell.dispose();
  }
  const p = await inside();
  p.link.carries(true); await pass(); p.link.carries(false); await pass();
  assert.ok(!unload(p));
  p.link.carries(true); await pass();
  p.api.signIn('p_b'); await look(p);                            // another scene: what was in the last one is gone already
  assert.ok(!unload(p));
  const q = await inside({ readList: async () => list({ url: 'http://localhost:8792/two/' }) });
  q.link.carries(true); await pass(); q.looked(); await pass(120);
  assert.equal(q.$('door').dataset.code, 'newer');
  assert.ok(link(q, 'door')); assert.ok(!link(q, 'door'));       // the way to the text client beside it, too
  const r = await inside();
  r.link.carries(true); await pass(); r.load(); await pass(120); // the scene loaded itself anew, and has not said so again
  assert.ok(!unload(r));
});

test('one thing at a time while they think: what is wrong takes the place of what they do', async () => {
  const p = await talking();
  await say(p, '在嗎');
  assert.match(text(p, 'line'), /他想了一下/);
  p.api.rule(/^GET \/turns\/t_1\/events/, { before: 'network', times: 9 }); p.api.streams.at(-1).drop(); await pass(20);
  const note = p.$('foot').querySelector('.note').textContent;
  assert.notEqual(note, '');
  assert.doesNotMatch(text(p, 'line'), /他想了一下|他看了看門/);
});

test('how far the scene is: only as long as it loads', async () => {
  const p = await open({ who: null, supports: { progress: true } });
  p.link.progress(0.5); await pass(); assert.ok(!p.$('door').querySelector('.load').hidden);
  p.link.progress(1); await pass(); assert.ok(p.$('door').querySelector('.load').hidden);
});

test('the scene has a newer version: that loading it anew resets something is said only where there is something', async () => {
  const says = async (carries) => {
    let version = 'one';
    const p = await inside({ scenes: HERE, readList: async () => list({ signInHere: true, url: `http://localhost:8792/${version}/` }) });
    let loaded = 0; p.window.location.reload = () => { loaded += 1; };
    p.link.carries(carries); await pass();
    version = 'two'; p.looked(); await pass(120);
    assert.equal(p.$('door').dataset.code, 'newer');
    const said = p.$('door').querySelector('.trouble').textContent;
    main(p).click(); await pass(); assert.equal(loaded, 1); assert.ok(!unload(p));
    return said;
  };
  assert.ok((await says(true)).length > (await says(false)).length);
});

test('on the same page to the sign-in: how long the words are kept is said only then, and only when there are any that are kept', async () => {
  const at = async (words, more) => {
    const p = await talking({ who: null, scenes: HERE, ...more });
    if (words) { await say(p, words); main(p, 'reply').click(); } else { await p.press('talk', '離開'); p.$('btn-menu').click(); await pass(); await p.press('menu', 'Discord 登入'); }
    await pass(); return p;
  };
  const kept = await at('在嗎', { popup: false });
  assert.match(kept.told.join(), /30 分鐘/); assert.equal(kept.went.length, 1);
  const none = await at('', { popup: false });
  assert.doesNotMatch(none.told.join(), /30 分鐘/); assert.equal(none.went.length, 1);
  assert.doesNotMatch((await at('在嗎')).told.join(), /30 分鐘/);
});

// ───────────────────────────────── what became of the words

test('one way to say what became of them: never that they were not sent when that is not certain, and nothing twice', () => {
  const codes = Object.keys(STRINGS).filter((k) => /^error\.[a-z_]+$/.test(k)).map((k) => k.slice(6));
  assert.ok(codes.length > 30);
  for (const code of codes) {
    const unsure = describeDelivery('failed', { error: { code }, uncertain: true });
    assert.doesNotMatch(unsure, /未送出|未生效|未執行/, code);
    assert.match(unsure, code === 'view_unchecked' ? /已送達/ : /送達未確認/, code);
    const sure = describeDelivery('failed', { error: { code }, uncertain: false });
    if (code === 'turn_gone') assert.equal(sure, t('error.turn_gone')); else assert.ok(code === 'view_unchecked' || /未送出|未執行|無法送出/.test(sure), code);          // (it was done)
    assert.ok((sure.match(/未送出/g) ?? []).length <= 1, code);
    assert.doesNotMatch(sure, /不確定|送達未確認/, code);
  }
  for (const code of ['internal', 'server_restarted']) assert.equal(describeDelivery('void', { error: { code } }), t('void.checking'));       // not known yet
  assert.equal(describeDelivery('void', { error: { code: 'cancelled' } }), t('void.cancelled'));
  assert.match(describeDelivery('void', { error: { code: 'rule_violation' } }), /^未生效。/);
  assert.equal(describeDelivery('void', { error: { code: 'provider_busy' } }), '現在人多，這句沒有送出去，請再送一次。');      // (said once, not twice)
  assert.equal(describeDelivery('void', { error: { code: 'provider_busy', details: { unfinished: true } } }), '現在人多，這句沒有寫完，請再送一次。');
  for (const kept of [true, false]) { assert.doesNotMatch(describeEnded('unsure', kept) + describeEnded('taken', kept), /未送出/); assert.match(describeEnded('unsent', kept), /^未送出/); }
});

test('what is wrong is told to a reader too, above the input, also with a keyboard on the screen', async () => {
  const p = await talking();
  await say(p, '在嗎'); p.api.void('t_1', 'rule_violation'); p.api.streams.at(-1).now(); await pass(160);
  assert.equal(p.$('foot').firstElementChild.getAttribute('role'), 'alert');
  const css = readFileSync(new URL('../shell.css', import.meta.url), 'utf8');
  for (const [, rule] of css.matchAll(/([^{}]*)\{[^{}]*display: none[^{}]*\}/g)) for (const one of rule.split(',')) if (/\.foot\b|#foot/.test(one)) assert.match(one.trim(), /\.foot:empty$/, one);
});

// ───────────────────────────────── what is kept in the tab

const KEY = 'seed.shell.kept.one';
const memory = (at = {}) => ({ at, getItem: (k) => at[k] ?? null, setItem: (k, v) => { at[k] = String(v); }, removeItem: (k) => { delete at[k]; } });

test('kept: only what this page writes, for half an hour, and gone when it is not used', () => {
  const store = memory();
  const kept = createKept(store, 'k');
  const words = { drafts: [['守門人', { mode: 'talk', text: '在嗎', from: null }]], failed: [] };
  assert.ok(kept.write({ at: 1000, turns: null, words }));
  assert.deepEqual(kept.read(1000 + KEPT_MS - 1).words, words);
  assert.equal(kept.read(1000 + KEPT_MS), null);
  assert.equal(store.at.k, undefined);
  for (const wrong of [{ v: 2, at: 1000, turns: null, words }, { v: 1, at: 1000, turns: null, words: null }, { v: 1, at: 1000, turns: null, words: { drafts: [['守門人', { mode: 'shout', text: '在嗎', from: null }]], failed: [] } },
    { v: 1, at: 1000, turns: null, words: { drafts: [[1, 2]], failed: [] } }, { v: 1, at: 1000, turns: { player: '' }, words }, [], 1]) {
    store.at.k = JSON.stringify(wrong);
    assert.equal(kept.read(1000), null, JSON.stringify(wrong));
    assert.equal(store.at.k, undefined);
  }
});

test('kept again before anybody signed in, words are as old as they were', async () => {
  let now = 5000000;
  const options = { who: null, scenes: HERE, popup: false, player: { wall: () => now } };
  const p = await talking(options);
  await say(p, '在嗎'); main(p, 'reply').click(); await pass();
  assert.equal(JSON.parse(p.window.sessionStorage.getItem(KEY)).at, now);
  const first = now; const tab = p.window.sessionStorage; p.shell.dispose();
  now += 20 * 60000;
  const q = await talking({ ...options, tab });
  input(q).key('Enter'); await pass(); main(q, 'reply').click(); await pass();        // (nothing new is written)
  assert.equal(q.went.length, 1);
  assert.equal(JSON.parse(tab.getItem(KEY)).at, first);
});

test('the page goes: for each character one draft, the newest', async () => {
  const q = await talking({ scenes: HERE });
  const late = q.api.rule('POST /turns', { hold: true });
  await say(q, '先說的');
  q.shell.book.write('守門人', { text: '後寫的' });
  q.window.dispatchEvent(event('pagehide'));
  const { drafts } = JSON.parse(q.window.sessionStorage.getItem(KEY)).words;
  assert.deepEqual(drafts.map(([n, d]) => [n, d.text]), [['守門人', '後寫的']]);
  late.release();
});

test('what became of the words when the sign-in ended: sent or not known are two things, neither is promised where nothing can be kept, and it is over with the next sign-in', async () => {
  const full = { getItem: () => null, removeItem() {}, setItem() { throw new Error('quota'); } };
  const left = async (rules, more) => {
    const p = await talking({ scenes: HERE, ...more });
    for (const before of rules) p.api.rule('POST /turns', { before });
    if (rules[0] === 'network') p.api.rule('GET /me', { before: [401, 'unauthenticated'] });
    p.api.rule('GET /session', { before: [401, 'unauthenticated'], times: 9 });
    await say(p, '在嗎'); await pass(200);
    return p;
  };
  const p = await left([[401, 'unauthenticated']]);
  const unsent = p.shell.player.left;
  assert.notEqual(unsent, '');
  const bare = (await left([[401, 'unauthenticated']], { tab: full })).shell.player.left;
  assert.notEqual(bare, ''); assert.notEqual(bare, unsent);
  const unsure = (await left(['network', [401, 'unauthenticated']])).shell.player.left;       // it may have arrived
  assert.notEqual(unsure, ''); assert.notEqual(unsure, unsent);
  const q = await talking({ scenes: HERE });
  q.shell.player.cut('unsent');
  assert.notEqual(q.shell.player.left, '');
  await look(q);
  assert.equal(q.shell.player.left, '');
});

// ───────────────────────────────── pages, and where the sign-in ends

test('without any mark a page is filled before the next one begins', () => {
  const pages = paginate([{ kind: 'narration', text: '一二三四五六七八九十' }], (some) => some.reduce((k, x) => k + x.text.length, 0) <= 4);
  assert.deepEqual(pages.map((p) => p[0].text), ['一二三四', '五六七八', '九十']);
});

test('the end of the sign-in: says so to this site’s pages, closes, and says something where it stays open; without a sign-in it says why and stays', async () => {
  const end = async (search) => {
    const said = []; let closed = 0; const done = { hidden: true, textContent: '' };
    const own = miniStorage(); own.setItem('seed.shell.kept.one', '甲的草稿'); own.setItem('seed.shell.build', '[]'); own.setItem('seed.signin.window', '1'); own.setItem('other', 'x');
    const before = ['window', 'document', 'BroadcastChannel'].map((k) => [k, Object.getOwnPropertyDescriptor(globalThis, k)]);
    setGlobal('window', { close() { closed += 1; }, location: { search }, sessionStorage: own }); setGlobal('document', { getElementById: () => done });
    setGlobal('BroadcastChannel', class { constructor(name) { said.push(name); } postMessage(x) { said.push(x); } close() {} });
    try { await import(`../src/signed-in.js?${encodeURIComponent(search)}`); } finally { for (const [k, d] of before) if (d) Object.defineProperty(globalThis, k, d); else delete globalThis[k]; }
    assert.deepEqual(said, ['seed-signin', 'done']);
    assert.equal(done.hidden, false);
    assert.deepEqual(Array.from({ length: own.length }, (_, i) => own.key(i)), ['other']);        // it began as a copy of the page's
    return [closed, done.textContent];
  };
  assert.deepEqual(await end(''), [1, '']);
  const why = [];
  for (const code of ['denied', 'state_invalid', 'not_member', 'unavailable', 'expired', '__proto__', '<b>x</b>']) { const [closed, said] = await end(`?login_error=${encodeURIComponent(code)}`); assert.equal(closed, 0); assert.doesNotMatch(said, /object|<b>/); why.push(said); }
  assert.equal(new Set(why).size, 6);                            // each its own, and one for what is not known
});

test('to a place nearby, with something in the scene that goes with the page: that is seen beside the line that was pressed, before the page goes', async () => {
  const api = playApi({ ids: true, zones: { 'z-1': '北港', 'z-2': '小徑', 'z-3': '高塔' } }); api.near.add('z-2'); api.near.add('z-3');
  const p = await inside({ api });
  p.link.carries(true); await pass();
  p.$('btn-menu').click(); await pass(); await p.press('menu', '附近');
  const press = (name) => { const e = event('click'), a = p.$('log').querySelectorAll('a').find((x) => x.textContent.startsWith(name)); let stopped = false; e.preventDefault = () => { stopped = true; }; e.currentTarget = a; a.dispatchEvent(e); return stopped; };
  const said = () => p.$('log').querySelectorAll('.menu-note');
  assert.equal(said().length, 0);
  assert.ok(press('高塔'), 'the first press only says it');
  assert.deepEqual([said().length, said()[0].textContent, said()[0].getAttribute('role')], [1, '離頁會重置本層進度。再按一次離開。', 'alert']);
  const rows = p.$('log').querySelector('.all').children; assert.equal(rows[rows.indexOf(said()[0]) - 1].textContent.slice(0, 2), '高塔');
  assert.ok(!press('高塔'), 'and the next one goes');
  const q = await inside({ api });                             // nothing goes with it: at once
  q.$('btn-menu').click(); await pass(); await q.press('menu', '附近');
  const e = event('click'); let stopped = false; e.preventDefault = () => { stopped = true; }; q.$('log').querySelectorAll('a')[0].dispatchEvent(e); assert.ok(!stopped);
});

test('an incompatible second ready ends the existing connection', async () => {
  const p = await open({ kit: false });
  const ready = (v) => p.fromWindow({ seed: 'scene', type: 'ready', versions: [v], supports: [] });
  ready(1); await pass();
  assert.ok(p.shell.link.connected);
  ready(7); await pass();
  assert.ok(!p.shell.link.connected);
  assert.equal(p.iframe.parentNode, null);
  assert.equal(p.shell.door.view, 'trouble');
});

test('only a new page can speak for the next load, early or late; old scenes still connect', async () => {
  for (const [first, second, lost] of [['p1', 'p1', true], ['p1', 'p2', false], [undefined, undefined, false]]) {
    const p = await open({ kit: false, frame: { lostMs: 20, now: () => 0 } });
    const load = () => p.iframe.dispatchEvent(event('load'));
    const hello = (page) => p.fromWindow({ seed: 'scene', type: 'ready', versions: [1], page });
    load(); hello(first); hello(second); load();
    if (lost) hello(first);
    await new Promise((resolve) => setTimeout(resolve, 45));
    assert.equal(p.$('door').dataset.code === 'lost', lost);
    assert.equal(p.shell.link.connected, !lost);
    p.shell.dispose();
  }
});

test('the kit identifies one document across reports and changes its id on reload', async () => {
  const p = await open({ kit: false });
  const ids = [];
  const send = p.parent.postMessage;
  p.parent.postMessage = (data, ...rest) => { ids.push(data.page); send(data, ...rest); };
  p.load(); await pass(); p.load(); await pass();
  assert.ok(ids[0]);
  assert.notEqual(ids[1], ids[0]);
});
