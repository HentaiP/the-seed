// What a review of this page found, each as it was done there. What the page before this one had kept from happening is in
// before.test.js.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { t } from '../../web/src/strings.js';
import { PUT_AWAY } from '../src/delivery.js';
import { input, list, meet, open, pass, say } from './page.js';

const HERE = list({ signInHere: true });
const KEY = 'seed.shell.kept.one';
const text = (p, id) => p.$(id).textContent;
const phase = (p) => p.shell.talk.phase;
const state = (p) => p.document.body.dataset.state;
const body = (p) => p.document.body.textContent + p.document.querySelectorAll('input').map((i) => i.value).join('|');
const main = (p, id = 'door') => p.$(id).querySelector('.main');
const line = (said) => ({ kind: 'line', name: '守門人', text: said });
const inside = async (options) => { const p = await open(options); await p.door(); return p; };
const talking = async (options) => { const p = await inside(options); await meet(p); return p; };
const look = async (p) => { p.shell.bridge.connect(); await pass(160); };
const answer = async (p, id = p.api.streams.at(-1).turnId, parts = [line('門還開著。')]) => { p.api.commit(id, parts.map((x) => x.text).join(''), { passages: parts }); p.api.streams.findLast((s) => s.turnId === id)?.now(); await pass(160); };
const again = async (p, more = {}) => { p.window.dispatchEvent(event('pagehide')); const tab = p.window.sessionStorage; p.shell.dispose(); return open({ scenes: HERE, api: p.api, who: null, tab, ...more }); };
const menu = async (p) => { p.$('btn-menu').click(); await pass(); };
const ask = (n = 1) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明' });

// ───────────────────────────────── 1: whose words they are

test('a player’s draft is nowhere on the page until the server says that it is them again; what a guest writes meanwhile is the guest’s', async () => {
  for (const reload of [true, false]) for (const who of ['p_a', 'p_b']) {
    let p = await talking({ scenes: HERE });
    input(p).write('甲的秘密'); await p.press('talk', '離開');
    p.api.signOut();
    if (reload) { p = await again(p); await p.door(); } else await look(p);
    assert.doesNotMatch(body(p) + p.told.join(), /甲的秘密|的對話有草稿/);
    await meet(p);
    assert.equal(input(p).value, '');
    await p.press('talk', '回看'); assert.doesNotMatch(body(p), /甲的秘密/); p.document.activeElement.key('Escape'); await pass();
    input(p).write('訪客寫的');
    p.api.signIn(who); await look(p);
    if (who === 'p_a') {                                         // both are there: what was written last in the input, the other in the record
      assert.equal(input(p).value, '訪客寫的');
      await p.press('talk', '回看'); assert.match(text(p, 'log'), /甲的秘密/);
    } else {
      await pass(120); if (state(p) === 'door') { p.load(); await pass(120); await p.door(); await meet(p); }
      assert.doesNotMatch(body(p), /甲的秘密/);
      assert.equal(input(p).value, '訪客寫的');                    // (it was written at this page, by whoever signs in now)
    }
    p.shell.dispose();
  }
});

test('the same player comes back and has written nothing: the draft is in the input again, and is told of beside the talk', async () => {
  const p = await talking({ scenes: HERE });
  input(p).write('甲的話'); await p.press('talk', '離開');
  p.api.signOut(); await look(p); assert.equal(p.told.at(-1), PUT_AWAY); assert.doesNotMatch(p.told.join(), /的對話有草稿/);
  p.api.signIn('p_a'); await look(p);
  assert.match(p.told.join(), /與守門人的對話有草稿/);
  await meet(p); assert.equal(input(p).value, '甲的話');
});

test('words on their way when the sign-in ends: a doubtful turn never comes back as a draft', async () => {
  const p = await talking({ scenes: HERE });
  await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120);
  const late = p.api.rule('GET /turns/t_1', { hold: true });     // asked about before they are sent again
  await say(p, '在嗎');
  p.api.signOut(); await look(p); late.release(); await pass(160);
  assert.doesNotMatch(body(p), /在嗎/);
  p.api.signIn('p_a'); await look(p); await pass(100);
  assert.equal(input(p).value, '');
});

test('a guest writes after a player was out, and the page goes: both are kept apart, and each for as long as it is old', async () => {
  let now = 5000000;
  const more = { scenes: HERE, player: { wall: () => now, bridge: { now: () => now } } };
  const p = await talking(more);
  input(p).write('甲的秘密');
  const down = p.api.rule(/^GET/, { before: 'network', times: 1e6 }); await look(p); await look(p); down.stop();        // (without a connection first: that says nothing about who is here)
  p.api.signOut(); await look(p); assert.equal(input(p).value, '');
  now += 20 * 60000; input(p).write('訪客寫的');
  p.window.dispatchEvent(event('pagehide'));
  const kept = JSON.parse(p.window.sessionStorage.getItem(KEY));
  assert.equal(kept.at, 5000000);                                // since they were out, not since now
  assert.equal(kept.guest.at, now);
  assert.match(JSON.stringify(kept.words), /甲的秘密/); assert.doesNotMatch(JSON.stringify(kept.words), /訪客/);
  assert.doesNotMatch(JSON.stringify(kept.guest), /甲的秘密/);
  p.shell.dispose();
  const of = async (who, later) => {
    now += later; const copy = {}; const mine = { getItem: (k) => copy[k] ?? null, setItem: (k, v) => { copy[k] = v; }, removeItem: (k) => { delete copy[k]; } }; mine.setItem(KEY, JSON.stringify(kept));
    const q = await open({ ...more, api: p.api, who, tab: mine }); await q.door(); if (state(q) === 'door') { q.load(); await pass(120); } await meet(q); await q.press('talk', '回看');
    const all = body(q); q.shell.dispose(); p.api.signOut(); now -= later; return ['甲的秘密', '訪客寫的'].map((x) => all.includes(x));
  };
  assert.deepEqual(await of(null, 0), [false, true]);
  assert.deepEqual(await of('p_a', 0), [true, true]);
  assert.deepEqual(await of('p_b', 0), [false, true]);
  assert.deepEqual(await of('p_a', 15 * 60000), [false, true]);   // the player's are too old by then, the guest's are not
});

test('a guest writes on: that is as new as that, however old the first of it was', async () => {
  let now = 5000000;
  const more = { who: null, scenes: HERE, player: { wall: () => now, bridge: { now: () => now } } };
  const p = await talking(more); await say(p, '在嗎'); main(p, 'reply').click(); await pass();
  now += 25 * 60000; await p.press('reply', '離開'); await meet(p); p.window.dispatchEvent(event('pagehide'));
  assert.equal(JSON.parse(p.window.sessionStorage.getItem(KEY)).at, 5000000);
  input(p).write('在嗎？'); p.window.dispatchEvent(event('pagehide'));
  assert.equal(JSON.parse(p.window.sessionStorage.getItem(KEY)).at, now);
});

// ───────────────────────────────── 2: nothing is sent that nobody has seen

test('a draft that was left there does not go out by a press that was meant for the scene: by key, mouse or finger, each time it is opened', async () => {
  for (const touch of [false, true]) for (const press of [(p) => input(p).key('Enter'), (p) => p.$('reply').querySelector('.send').click(), (p) => p.$('reply').querySelector('.idea').click()]) {
    let at = 0;
    const p = await open({ touch, now: () => at, freshMs: 500 });
    at = 1000; await p.door(); await meet(p); at = 2000; await say(p, '在嗎'); at = 3000; await answer(p); at = 4000;
    input(p).write('還沒決定'); await p.press('talk', '離開');
    for (let i = 0; i < 2; i += 1) {
      at += 5000; await meet(p);
      at += 100; press(p); await pass(120);
      assert.equal(p.api.posts().length, 1);
      assert.equal(input(p).value, '還沒決定');
      if (i === 0) await p.press('talk', '離開');
    }
    at += 500; input(p).key('Enter'); await pass(120);
    assert.equal(p.api.posts().length, 2);
    p.shell.dispose();
  }
});

// ───────────────────────────────── 3: a wait ends

test('the connection goes while they think, and the answer is there when it comes back: it is read, and one can go on', async () => {
  const p = await talking();
  await say(p, '在嗎'); assert.equal(phase(p), 'wait');
  const down = p.api.rule(/^GET/, { before: 'network', times: 1e6 });
  p.api.streams.at(-1).drop(); await look(p); await look(p);
  assert.equal(p.shell.player.need, 'offline');
  p.api.commit('t_1', '門還開著。', { passages: [line('門還開著。')] });
  down.stop(); await look(p);
  for (const [, go] of p.held.splice(0)) go(); await pass(300);  // (it is asked about again after a while)
  assert.notEqual(phase(p), 'wait');
  assert.match(text(p, 'line'), /門還開著/);
  await say(p, '謝謝'); assert.equal(p.api.posts().length, 2);
});

test('the answer comes while the page says that it is offline: read all the same', async () => {
  const p = await talking();
  await say(p, '在嗎');
  const down = p.api.rule(/^GET \/(session|me|world|npcs|announcements)/, { before: 'network', times: 1e6 });
  await look(p); await look(p);
  assert.equal(p.shell.player.need, 'offline');
  await answer(p);
  assert.match(text(p, 'line'), /門還開著/);
  down.stop();
});

test('a new notice while they think: the answer waits behind the question, and is read when that is done', async () => {
  const p = await talking();
  await say(p, '在嗎');
  p.api.player('p_a').consent = ask(2); await look(p);
  await answer(p);
  assert.notEqual(phase(p), 'wait');
  assert.ok(p.$('consent-dialog').open);
  assert.equal(p.spoken.filter(Boolean).length, 0);
  p.$('btn-consent-decline').click(); await pass(240);
  assert.match(text(p, 'line'), /門還開著/);
  assert.equal(phase(p), 'compose');
});

test('what they said before turns out to count while something newer is asked: the wait is for the newer', async () => {
  const p = await talking();
  await say(p, '第一句'); p.api.void('t_1', 'internal'); p.api.streams.at(-1).now(); await pass(120);
  await say(p, '第二句'); assert.equal(phase(p), 'wait');
  p.api.commit('t_1', '舊的回答。', { passages: [line('舊的回答。')] }); await look(p); await pass(200);
  assert.equal(phase(p), 'wait');
  assert.match(text(p, 'line'), /第二句/);
  assert.ok(p.$('foot').querySelector('button'));                // (it can still be cancelled)
  assert.equal(p.spoken.filter(Boolean).length, 0);             // nor was the old one begun
  await answer(p, 't_2', [line('新的回答。')]);
  assert.match(text(p, 'line'), /新的回答/);
  await p.press('talk', '回看'); assert.match(text(p, 'log'), /舊的回答.*新的回答/);
});

// ───────────────────────────────── 4: the door has a way out

test('the scene says hello and gets no further: after a while a way out, and it goes on by itself when the scene does', async () => {
  const p = await open({ who: null, supports: { progress: true }, stallMs: 45000 });
  const stall = async () => { for (const [ms, go] of p.held.splice(0)) if (ms === 45000) go(); await pass(); };
  p.link.progress(0.42); await pass(); await stall();
  assert.equal(p.$('door').dataset.code, 'slow');
  assert.equal(p.$('door').querySelectorAll('button,a').length, 3);
  await p.press('door', '繼續等'); assert.equal(p.shell.door.view, 'front');
  await stall(); assert.equal(p.$('door').dataset.code, 'slow'); // again, as long as nothing moves
  p.link.progress(0.5); await pass(); assert.equal(p.shell.door.view, 'front');
  await p.press('door', '先逛逛'); p.link.progress(1); await pass(); assert.equal(state(p), 'walk');
  await stall(); assert.equal(state(p), 'walk');
});

test('the scene says that it will say how far it is, and then nothing: a way out as well', async () => {
  const p = await open({ who: null, supports: { progress: true }, stallMs: 45000 });
  for (const [ms, go] of p.held.splice(0)) if (ms === 45000) go();
  await pass(); assert.equal(p.$('door').dataset.code, 'slow');
});

test('the scene cannot be built and says so: at once, with another try; not once it is there', async () => {
  const p = await open({ who: null, supports: { progress: true } });
  const src = p.iframe.getAttribute('src'); let loads = 0; const set = p.iframe.setAttribute.bind(p.iframe); p.iframe.setAttribute = (k, v) => { if (k === 'src' && v === src) loads += 1; set(k, v); };
  p.link.progress(0.1); p.link.failed(); await pass();
  assert.equal(p.$('door').dataset.code, 'failed');
  main(p).click(); await pass(); assert.equal(loads, 1);
  p.load(); await pass(120); p.link.progress(1); await pass(); await p.door(); assert.equal(state(p), 'walk');
  p.link.failed(); await pass(); assert.equal(state(p), 'walk');
});

test('the text client is one press away at the door, whatever is shown there', async () => {
  const views = new Set();
  const seen = (p) => { const { view } = p.shell.door; assert.ok(p.$('door').querySelectorAll('a').some((a) => a.getAttribute('href') === '/'), view); views.add(view); };
  const p = await open({ who: null }); seen(p);
  for (const more of [{ character: false }, { zone: 'z-2' }, { banned: true }]) { const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), more); const q = await open({ api, who: null }); main(q).click(); await pass(); seen(q); }
  assert.deepEqual([...views].sort(), ['front', 'name', 'not_member', 'travel']);
});

test('pressed while it loads: the button says that it opens by itself, and keeps the focus; that is heard as well, and to sign in can still be chosen', async () => {
  const p = await open({ who: null, scenes: HERE, supports: { progress: true } });
  p.link.progress(0.3); await pass();
  const all = () => p.$('door').querySelectorAll('button').map((b) => [b.textContent, b.disabled, b.getAttribute('aria-disabled')]);
  const heard = () => p.$('door').querySelector('.load').textContent; assert.equal(heard(), '載入中 30%');
  const at = p.$('door').querySelectorAll('button')[1]; at.focus(); at.click(); await pass();
  assert.deepEqual(all(), [['Discord 登入', false, null], ['載入後自動進場', false, 'true']]); assert.ok(p.document.activeElement === at);
  assert.equal(p.$('door').querySelector('.load').getAttribute('role'), 'status'); assert.equal(heard(), '載入中 30%載入後自動進場');
  at.click(); p.link.progress(0.6); await pass(); assert.deepEqual(all()[1], ['載入後自動進場', false, 'true']);
  main(p).click(); await pass(); assert.equal(p.windows.length, 1); assert.equal(all()[1][0], '先逛逛登入才能說話');           // (now they sign in: it does not open by itself)
  p.link.progress(1); await pass(); assert.equal(state(p), 'door');
  const q = await open({ who: null, supports: { progress: true } }); q.link.progress(0.3); await pass(); await q.press('door', '先逛逛');
  q.link.failed(); await pass(); await q.press('door', '重試'); q.load(); await pass(120); q.link.progress(1); await pass(); assert.equal(state(q), 'walk');       // (asked for once: also of the scene that is loaded again)
});

// ───────────────────────────────── 5: offline is not signed out

test('loaded again without a connection: drafts and what is under way are there on the next page, and nothing is sent twice', async () => {
  let p = await talking({ scenes: HERE });
  p.api.rule('POST /turns', { before: 'network', times: 1e6 });
  const down = p.api.rule(/^GET/, { before: 'network', times: 1e6 });
  await say(p, '送到一半'); await look(p); await look(p);
  assert.equal(p.shell.player.need, 'offline');
  p.window.dispatchEvent(event('pagehide'));
  const kept = JSON.parse(p.window.sessionStorage.getItem(KEY));
  assert.equal(kept.turns.player, 'p_a');
  assert.ok(JSON.stringify(kept).includes('送到一半'));
  down.stop();
  p = await again(p); await p.door(); await meet(p);
  assert.equal(input(p).value, '');
});

test('the sign-in opens in another window: what is written is in the tab by then, in case this page does not live to see its end', async () => {
  const p = await talking({ who: null, scenes: HERE });
  await say(p, '在嗎'); main(p, 'reply').click(); await pass();
  assert.equal(p.windows.length, 1); assert.equal(p.went.length, 0);
  assert.ok(p.window.sessionStorage.getItem(KEY).includes('在嗎'));
  const tab = p.window.sessionStorage; p.shell.dispose();         // (taken away: not a word)
  p.api.signIn('p_a');
  const q = await open({ scenes: HERE, api: p.api, who: null, tab }); await q.door(); await meet(q);
  assert.equal(input(q).value, '在嗎');
  assert.equal(q.window.sessionStorage.getItem(KEY), null);
});

test('a guest leaves the page: what they wrote is there when they are back, still nobody', async () => {
  let p = await talking({ who: null, scenes: HERE });
  input(p).write('訪客寫的');
  p = await again(p); await p.door();
  await meet(p); assert.equal(input(p).value, '訪客寫的');
});

// ───────────────────────────────── 7: how much can be written

test('what can be written is what fits with the words around it: nothing is refused for being longer than it looks', async () => {
  const p = await talking();
  input(p).write('字'.repeat(input(p).maxLength)); input(p).key('Enter'); await pass(120);
  assert.equal([...p.api.posts()[0].body.action].length, 500);
});

// ───────────────────────────────── 8: the menu

test('the menu: a name is a name; signing out is the last of it, and what goes with it is said first, each time', async () => {
  const p = await inside();
  await menu(p);
  const items = () => p.$('menu').querySelectorAll('button');
  assert.ok(!items().some((b) => b.textContent.includes(p.shell.bridge.state.character.name)));
  assert.equal(items().at(-1).textContent, '登出');
  await p.press('menu', '關閉');
  p.link.carries(true); await pass(); await menu(p);
  items().at(-1).click(); await pass(160); assert.equal(p.api.count('POST /auth/logout'), 0);
  await p.press('menu', '關閉'); await menu(p);                    // closed and opened: it is said anew
  items().at(-1).click(); await pass(160); assert.equal(p.api.count('POST /auth/logout'), 0);
  items().at(-1).click(); await pass(160); assert.equal(p.api.count('POST /auth/logout'), 1);
  const q = await inside(); await menu(q); q.$('menu').querySelectorAll('button').at(-1).click(); await pass(160);
  assert.equal(q.api.count('POST /auth/logout'), 1);             // nothing to lose: at once
});

test('an answer nobody has heard is said to go too', async () => {
  const p = await talking();
  await say(p, '在嗎'); await p.press('talk', '離開'); await answer(p);
  await menu(p); p.$('menu').querySelectorAll('button').at(-1).click(); await pass();
  assert.equal(p.api.count('POST /auth/logout'), 0);
  assert.match(text(p, 'menu'), /未讀/);
});

test('what goes with signing out is said in the window, and anew each time the menu is there again, or when it is more by now', async () => {
  const p = await talking(); const out = async () => { p.$('menu').querySelectorAll('button').at(-1).click(); await pass(); };
  const note = () => p.$('menu').querySelector('.menu-note'); const gone = () => p.api.count('POST /auth/logout');
  p.link.carries(true); await say(p, '在嗎'); await p.press('talk', '離開');
  await menu(p); await out(); assert.match(note().textContent, /登出會清除本層進度。/); assert.equal(note().getAttribute('role'), 'alert'); assert.equal([...note().parentNode.children].at(-2).textContent, '登出');
  assert.ok(p.$('toast').hidden); assert.doesNotMatch(p.told.join(), /登出/);                          // (nothing of it is outside the window)
  await p.press('menu', '設定'); await p.press('menu', '返回選單'); assert.equal(note(), null);
  await out(); assert.equal(gone(), 0); assert.match(note().textContent, /登出會清除本層進度。/);
  await answer(p); await out(); assert.equal(gone(), 0); assert.match(note().textContent, /登出會清除本層進度、未讀回覆。/); assert.equal(p.$('menu').querySelectorAll('.menu-note').length, 1);
  await out(); assert.equal(gone(), 1); await pass(120);
});

test('the question about the data from the settings, closed again: one is at its line, and the scene has the keys once the menu is closed', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a').consent = { state: 'declined', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  for (const how of ['closed', 'answered']) {
    const p = await inside({ api, who: null, slow: how === 'closed' }); p.$('btn-menu').dispatchEvent({ type: 'click', detail: 0, preventDefault() {} }); await pass(); await p.press('menu', '設定'); await p.press('menu', '資料使用');
    assert.ok(p.$('consent-dialog').open && p.iframe.inert);
    if (how === 'closed') p.$('btn-consent-close').onclick(); else { await pass(); p.$('btn-consent-agree').click(); }
    await pass(160); assert.ok(!p.$('consent-dialog').open); assert.equal(p.document.activeElement.textContent, '資料使用', how); assert.equal(p.$('menu').getAttribute('aria-label'), '設定');
    for (let i = 0; i < 2; i += 1) { p.document.activeElement.key('Escape'); await pass(); }
    assert.ok(p.$('menu').hidden); assert.equal(p.document.activeElement.id, 'btn-menu'); p.document.activeElement.key('F6'); await pass();
    assert.ok(!p.iframe.inert); assert.equal(p.shell.keys.holder, 'scene'); p.shell.dispose();
  }
});

test('the sign-in ends while the menu is open: it says who is here now', async () => {
  const p = await inside();
  await menu(p);
  const name = p.shell.bridge.state.character.name;
  assert.ok(text(p, 'menu').includes(name));
  p.api.signOut(); await look(p);
  assert.ok(!p.$('menu').hidden);
  assert.ok(!text(p, 'menu').includes(name));
  assert.ok(!p.$('menu').querySelectorAll('button').some((b) => b.textContent === '登出'));
});

// ───────────────────────────────── 9 and on

test('the sign-in ends while an answer is read: not that something was not sent', async () => {
  const p = await talking({ scenes: HERE, talk: { fits: (some) => some.length < 2 } });
  await say(p, '在嗎'); await answer(p, 't_1', [line('一'), line('二')]);
  assert.equal(phase(p), 'read');
  p.api.signOut(); await look(p);
  assert.equal(phase(p), 'who');
  assert.doesNotMatch(text(p, 'talk'), /尚未送出|未送出/);
  assert.ok(text(p, 'reply').includes(t('error.unauthenticated')));
});

test('the connection goes while a name is filled in: what is there stays, and it can be sent afterwards', async () => {
  const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { character: false });
  const p = await open({ api, who: null }); main(p).click(); await pass();
  p.$('name').value = '旅人甲'; p.$('looks').value = '紅髮';
  const down = api.rule(/^GET/, { before: 'network', times: 1e6 }); await look(p); await look(p);
  assert.equal(p.shell.player.need, 'offline');
  assert.deepEqual([p.$('name')?.value, p.$('looks')?.value], ['旅人甲', '紅髮']);
  assert.ok(p.$('door').querySelector('.away'));
  down.stop(); await look(p); await pass(100);
  assert.equal(p.$('name').value, '旅人甲'); assert.ok(!p.$('door').querySelector('.away'));
  main(p).click(); await pass(200); assert.equal(api.player('p_a').name, '旅人甲');
});

test('a suggestion takes the place of what was written: that can be had back, until something else is written or sent', async () => {
  const p = await talking();
  await say(p, '在嗎'); p.api.commit('t_1', 'x', { passages: [line('門還開著。')], suggestions: ['看看四周', '坐下'] }); p.api.streams.at(-1).now(); await pass(160);
  input(p).write('我自己寫的'); await p.press('reply', '看看四周'); await p.press('reply', '坐下');
  assert.equal(input(p).value, '坐下');
  p.$('foot').querySelector('button').click(); await pass();
  assert.deepEqual([input(p).value, p.shell.book.draft('守門人').mode], ['我自己寫的', 'talk']);
  assert.ok(!p.$('foot').querySelector('button'));
  await p.press('reply', '坐下'); input(p).write('坐下，喝口水'); await pass(); assert.ok(!p.$('foot').querySelector('button'));
});

test('a moment before the page goes to the sign-in: what is written in it goes along', async () => {
  const p = await open({ who: null, scenes: HERE, popup: false, slow: true });
  await p.press('door', '先逛逛'); await p.wake(); p.slow = true; await meet(p);
  input(p).write('舊的'); input(p).key('Enter'); await pass();
  main(p, 'reply').click(); await pass(); assert.equal(p.went.length, 0);
  await p.press('reply', '離開'); await meet(p); input(p).write('改過的');
  await p.wake();
  assert.equal(p.went.length, 1);
  assert.ok(p.window.sessionStorage.getItem(KEY).includes('改過的'));
});

test('the window of the sign-in is marked in its own storage, and only that one', async () => {
  const p = await open({ who: null, scenes: HERE });
  const at = {}; const opened = p.windows; opened.push = (w) => { w.sessionStorage = { setItem: (k, v) => { at[k] = v; } }; return Array.prototype.push.call(opened, w); };
  main(p).click(); await pass();
  assert.deepEqual(at, { 'seed.signin.window': '1' });
  assert.equal(p.window.sessionStorage.getItem('seed.signin.window'), null);
});

test('nobody answers the look before a repeat: it ends after a while, and the page can be left', async () => {
  const p = await talking({ scenes: HERE, player: { bridge: { lookMs: 7, sendMs: 1e6 } } });
  p.api.rule('POST /turns', { before: 'network', times: 1e6 });
  p.api.rule('GET /me', { hold: true, times: 1e6 });
  await say(p, '在嗎'); await pass(600);
  assert.ok(p.shell.player.keep());
  assert.equal(input(p).value, '');
});

test('a scene whose review was taken back goes from an open page too', async () => {
  let reviewed = true;
  const p = await inside({ readList: async () => list({ reviewed }) });
  reviewed = undefined; p.looked(); await pass(120);
  assert.equal(p.$('door').dataset.code, 'closed');
  assert.ok(!p.iframe.parentNode);
});

test('where the face has to be is one number for each layout: nothing about what is written', async () => {
  const p = await talking();
  await say(p, '在嗎'); await answer(p, 't_1', [line('長'.repeat(200))]); input(p).write('字'.repeat(100)); await p.press('talk', '離開'); await meet(p, 'smith');
  const at = p.raw.filter((m) => m.type === 'talk' && m.open).map((m) => m.clear);
  assert.ok(at.length >= 2);
  assert.equal(new Set(at).size, 1);
});

for (const result of [[401, 'unauthenticated'], [503, 'logged_out_unsaved']]) {
  test(`a draft is not kept after explicit logout replies ${result[0]}`, async () => {
    const p = await talking();
    input(p).write('甲的秘密'); await p.press('talk', '離開');
    p.api.rule('POST /auth/logout', { after: result });
    await menu(p);
    const out = p.$('menu').querySelectorAll('button').at(-1);
    out.click(); await pass();
    out.click(); await pass(160);
    assert.equal(p.api.count('POST /auth/logout'), 1);
    p.window.dispatchEvent(event('pagehide'));
    assert.doesNotMatch(p.window.sessionStorage.getItem(KEY) ?? '', /甲的秘密/);
    if (result[0] === 503) assert.match(p.told.at(-1), /已登出.*重試/);
  });
}

test('character generation: same account, new sign-in, with and without a reset while away', async () => {
  for (const change of ['login', 'remake', 'legacy']) {
    const api = playApi({ ids: true }); api.generations = change !== 'legacy';
    const p = await talking({ scenes: HERE, api });
    input(p).write('之前的草稿');
    p.window.dispatchEvent(event('pagehide'));
    const tab = p.window.sessionStorage;
    const saved = tab.getItem(KEY);
    assert.match(saved, /之前的草稿/);
    assert.ok(!saved.includes(api.view()) && !saved.includes('csrf'));
    if (api.generations) assert.match(JSON.parse(saved).turns.character_generation, /^[a-f0-9]{32}$/);
    p.shell.dispose();
    if (change === 'remake') api.reset('p_a');
    api.generations = true;
    api.signIn('p_a');
    const q = await open({ scenes: HERE, api, who: null, tab });
    assert.equal(q.shell.book.draft('守門人').text, change === 'login' ? '之前的草稿' : '', change);
    assert.equal(api.posts().length, 0);
    q.shell.dispose();
  }
});

test('character generation: making a first character does not lose their own draft', async () => {
  const api = playApi({ ids: true }); api.generations = true;
  api.signIn('p_a', { character: false });
  const p = await talking({ scenes: HERE, api, who: null });
  input(p).write('還沒送出的話');
  const q = await again(p);
  await q.shell.bridge.createCharacter('旅人甲', '紅髮');
  api.signIn('p_a'); await look(q);
  assert.equal(q.shell.book.draft('守門人').text, '還沒送出的話');
});

test('a draft kept before a first character survives a reload and the player can still make one', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a').character = false;
  const p = await talking({ scenes: HERE, api, who: null });
  input(p).write('還沒送出的話');
  const q = await again(p);
  assert.equal(q.shell.book.draft('守門人').text, '還沒送出的話');
  await q.shell.bridge.createCharacter('旅人甲', '紅髮');
  assert.equal(api.player('p_a').name, '旅人甲');
});

test('an answered send is not a draft after reload even when the bridge made it one line', async () => {
  for (const words of ['早\u3000安', 'cafe\u0301']) {
    const p = await talking({ scenes: HERE });
    const pending = p.api.rule('POST /turns', { hold: true });
    await say(p, words);
    assert.equal(pending.held.length, 1);
    p.api.commit('t_1', '早安');
    const q = await again(p);
    pending.release(); await pass(160);
    assert.equal(q.shell.book.draft('守門人').text, '');
    assert.equal(p.api.posts().length, 1);
  }
});

test('a settled draft is gone also after an intervening signed-out page', async () => {
  const p = await talking({ scenes: HERE });
  const pending = p.api.rule('POST /turns', { hold: true });
  await say(p, '買一個');
  p.api.commit('t_1', '買好了');
  p.api.signOut();
  const q = await again(p);
  pending.release();
  p.api.signIn('p_a');
  const r = await again(q); await pass(160);
  assert.equal(r.shell.book.draft('守門人').text, '');
  assert.equal(p.api.turnsOf('p_a').length, 1);
});

test('the scene uses the same single-line name as the turn', async () => {
  const p = await talking({ scenes: list({ npcs: { guard: { name: '林\u3000安' } } }) });
  await say(p, '你好'); await answer(p, 't_1', [{ kind: 'line', name: '林 安', text: '早安' }]);
  assert.ok(p.shell.book.lines('林 安').length);
  assert.equal(p.shell.book.lines('').length, 0);
});

test('an older tab with no character flag keeps the draft before first creation', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a').character = false;
  const p = await talking({ scenes: HERE, api, who: null });
  input(p).write('還沒說');
  p.window.dispatchEvent(event('pagehide'));
  const tab = p.window.sessionStorage;
  p.shell.dispose();
  const saved = JSON.parse(tab.getItem(KEY));
  delete saved.turns.character;
  tab.setItem(KEY, JSON.stringify(saved));
  const q = await open({ scenes: HERE, api, who: null, tab });
  assert.equal(q.shell.book.draft('守門人').text, '還沒說');
  await q.shell.bridge.createCharacter('旅人甲');
  assert.equal(api.player('p_a').name, '旅人甲');
});

test('R7: taking up another tab’s turn leaves a cancelled draft in place', async () => {
  const p = await talking({ scenes: HERE });
  await say(p, '問路');
  await p.press('foot', '取消'); await pass(160);
  assert.equal(input(p).value, '問路');
  p.api.otherTab('p_a', '我對守門人說：「早安」');
  await look(p); await answer(p, 't_2');
  assert.equal(input(p).value, '問路');
  const q = await again(p);
  assert.equal(q.shell.book.draft('守門人').text, '問路');
});

test('R7: another sign-in keeps a live conversation, a pending claim and an in-flight drink', async () => {
  const api = playApi({ ids: true }); api.generations = true;
  const me = api.signIn('p_a');
  me.hunts = [{ foe: '山豬', hp: 160, strike: 62, through: 70, left: 2 }];
  me.loop = { potion: { name: '回復藥水', left: 2, heals: 200 }, hand: '', rest: null, learned: [] };
  let resume;
  const p = await inside({ api, who: null, supports: { hunts: true, loop: true }, scenes: list({ foes: { boar: '山豬' } }),
    hunts: { wait: () => new Promise((go) => { resume = go; }) } });
  api.rule(/\/won$/, { before: [409, 'hunt_too_soon'] });
  p.link.hunt('boar'); await pass(); p.link.beaten('boar'); await pass(160);
  assert.equal(typeof resume, 'function');
  const slow = api.rule('POST /drinks', { hold: true });
  p.link.life(44); p.link.drank(1); await pass(160);
  assert.equal(me.loop.potion.left, 1);
  await meet(p); await say(p, '問路');
  const stream = api.streams.at(-1), talk = p.shell.talk;
  api.signIn('p_a'); await look(p);
  slow.release(); resume(); await pass(240);
  assert.deepEqual([me.hunts[0].left, p.sceneSaid('drunk'), stream.signal.aborted, talk === p.shell.talk], [1, [[1, true]], false, true]);
  assert.equal(api.count('POST /drinks'), 1);
  assert.equal(api.requests.filter((r) => r.line.endsWith('/won')).at(-1).view, api.view());
  await answer(p, stream.turnId);
});

test('R7: a drink refused for an old view is retried only for the same character', async () => {
  for (const change of ['login', 'remake', 'other']) {
    const api = playApi({ ids: true }); api.generations = true;
    const me = api.signIn('p_a');
    me.loop = { potion: { name: '回復藥水', left: 2, heals: 200 }, hand: '', rest: null, learned: [] };
    const p = await inside({ api, who: null, supports: { loop: true } });
    if (change === 'remake') api.reset('p_a');
    api.signIn(change === 'other' ? 'p_b' : 'p_a');
    p.link.drank(1); await pass(240);
    const posts = api.requests.filter(r => r.line === 'POST /drinks');
    assert.equal(posts.length, change === 'login' ? 2 : 1, change);
    assert.equal(new Set(posts.map(r => r.body.id)).size, 1);
    if (change === 'login') assert.deepEqual([me.loop.potion.left, p.sceneSaid('drunk')], [1, [[1, true]]]);
    p.shell.dispose();
  }
});

test('R8: another tab’s turn settles during take-up without consuming the cancelled draft', async () => {
  const p = await talking({ scenes: HERE });
  await say(p, '問路');
  await p.press('foot', '取消'); await pass(160);
  assert.equal(input(p).value, '問路');
  p.api.otherTab('p_a', '我對守門人說：「早安」');
  p.api.rule('GET /turns/t_2', { first: () => p.api.commit('t_2') });
  await look(p);
  assert.equal(input(p).value, '問路');
  const q = await again(p);
  assert.equal(q.shell.book.draft('守門人').text, '問路');
});

test('R8: pagehide keeps the submission id of the input, not the first matching text', async () => {
  const p = await talking({ scenes: HERE });
  const pending = p.api.rule('POST /turns', { hold: true });
  await say(p, '問路');
  const id = p.shell.book.waiting.id;
  const remember = p.shell.bridge.remember;
  p.shell.bridge.remember = (...args) => {
    const turns = remember(...args);
    turns.unsettled.unshift({ ...turns.unsettled[0], id: 'earlier', clientTurnId: 'earlier' });
    return turns;
  };
  p.window.dispatchEvent(event('pagehide'));
  const saved = JSON.parse(p.window.sessionStorage.getItem(KEY));
  pending.release(); await pass(160);
  assert.ok(saved.turns.unsettled.some((x) => x.id === id && x.words === '問路'));
  assert.equal(saved.words?.drafts.length ?? 0, 0);
});

test('R10: tab data from an older page cannot restore its unresolved submission', async () => {
  const p = await talking({ scenes: HERE });
  p.api.rule('POST /turns', { before: 'network' });
  await say(p, '買燈');
  p.window.dispatchEvent(event('pagehide'));
  const tab = p.window.sessionStorage;
  const kept = JSON.parse(tab.getItem(KEY));
  const { id } = kept.turns.unsettled[0];
  const draft = { mode: 'talk', text: '買燈' };
  kept.words = { drafts: [['守門人', { ...draft, from: { ...draft, ids: [id] } }]], failed: [] };
  tab.setItem(KEY, JSON.stringify(kept));
  p.shell.dispose(); const q = await open({ scenes: HERE, api: p.api, who: null, tab }); await q.door(); await meet(q);
  assert.equal(input(q).value, '');
  assert.equal(q.api.posts().length, 1);
});

for (const before of [null, [422, 'fight_move'], [401, 'unauthenticated']]) {
  test(`R11: reload after ${before?.[1] ?? 'cancel before send'} keeps the draft and its id`, async () => {
    const p = await talking({ scenes: HERE, popup: false });
    if (before) {
      p.api.rule('POST /turns', { before });
      await say(p, '問路');
    } else {
      const check = p.api.rule('GET /session', { hold: true });
      await look(p);
      await say(p, '問路');
      await p.press('foot', '取消');
      check.release(); await pass(160);
    }
    const { clientTurnId } = p.shell.bridge.remember().unsettled[0];
    assert.equal(p.api.posts().length, before ? 1 : 0);
    const q = await again(p, { who: 'p_a' });
    await q.door(); await meet(q);
    assert.equal(input(q).value, '問路');
    await say(q, '問路');
    assert.deepEqual(q.api.posts().map((r) => r.status), before ? [before[0], 202] : [202]);
    assert.equal(q.api.posts().at(-1).body.client_turn_id, clientTurnId);
  });
}

async function busy(reason) {
  let resume;
  const sleep = (ms) => new Promise((go) => { if (ms === 1000) resume = go; });
  const p = await talking({ scenes: HERE, player: { bridge: { sleep } } });
  p.api.rule('POST /turns', { before: [503, 'server_busy', { details: { reason } }] });
  await say(p, '問路');
  assert.equal(typeof resume, 'function');
  return { p, resume };
}

for (const reason of ['last_turn', 'full', 'maintenance']) {
  test(`R11: reload during ${reason} restores the typed submission, not a second copy`, async () => {
    const { p } = await busy(reason);
    const { id, clientTurnId } = p.shell.bridge.remember().unsettled[0];
    const q = await again(p);
    await q.door(); await meet(q);
    assert.equal(input(q).value, '問路');
    assert.deepEqual(q.shell.book.draft('守門人').from.ids, ['k' + id]);
    assert.equal(q.api.posts().length, 1);
    await say(q, '問路');
    assert.deepEqual(q.api.posts().map((r) => r.body.client_turn_id), [clientTurnId, clientTurnId]);
    assert.equal(q.api.turnsOf('p_a').length, 1);
  });
}

test('R11: a newer draft wins during a retry delay', async () => {
  const { p } = await busy('full');
  p.shell.book.write('守門人', { text: '新稿' });
  const q = await again(p);
  await q.door(); await meet(q);
  assert.equal(input(q).value, '新稿');
});

test('R11: a hidden tab retires the saved retry draft before another POST leaves', async () => {
  const { p, resume } = await busy('full');
  const saved = () => JSON.parse(p.window.sessionStorage.getItem(KEY));
  p.document.visibilityState = 'hidden';
  p.document.dispatchEvent(event('visibilitychange'));
  assert.equal(saved().words?.drafts[0]?.[1].text, '問路');
  const late = p.api.rule('POST /turns', { hold: true });
  resume(); await pass(160);
  assert.equal(p.api.posts().length, 2);
  assert.equal(saved().turns.unsettled[0].refused, false);
  assert.equal(saved().words?.drafts.length ?? 0, 0);
  late.release(); await pass(160);
});

test('R11: a hidden tab keeps a refusal that arrives after it was hidden', async () => {
  const p = await talking({ scenes: HERE, player: { bridge: { sleep: () => new Promise(() => {}) } } });
  const late = p.api.rule('POST /turns', { hold: true, before: [503, 'server_busy', { details: { reason: 'full' } }] });
  await say(p, '問路');
  p.document.visibilityState = 'hidden';
  p.document.dispatchEvent(event('visibilitychange'));
  late.release(); await pass(160);
  const saved = JSON.parse(p.window.sessionStorage.getItem(KEY));
  assert.equal(saved.turns.unsettled[0].refused, true);
  assert.equal(saved.words.drafts[0][1].text, '問路');
});
