// The page around a scene (src/shell.js): what the scene can and cannot do, whose the keyboard is, the menu, and what the
// server says by itself.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { HTML, SCENES, input, list, lose, meet, open, pass, say, steal } from './page.js';

const HERE = list({ signInHere: true });
const text = (p, id) => p.$(id).textContent;
const state = (p) => p.document.body.dataset.state;
const inside = async (options) => { const p = await open(options); await p.door(); return p; };
const notice = (n, more) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明', ...more });
const look = async (p) => { p.looked(); await pass(120); };

test('nothing private is told to the scene: codes and switches only, whatever is said', async () => {
  const p = await inside({ supports: { guide: true, steps: true } });
  await meet(p); await say(p, '祕密的話');
  const s = p.api.streams.at(-1);
  p.api.commit(s.turnId, '回答', { passages: [{ kind: 'line', name: '守門人', text: '私人的回答' }] }); s.now(); await pass(160);
  await p.press('talk', '離開');
  const known = { hello: ['seed', 'type', 'version', 'reducedMotion'], present: ['type', 'npcs'], talk: ['type', 'open', 'npc', 'clear'], thinking: ['type', 'npc', 'on', 'act'], speaking: ['type', 'npc', 'on'], time: ['type', 'phase', 'weather'], pause: ['type', 'on'], guide: ['type', 'on'], open: ['type', 'what'] };
  const all = [...p.toScene.map((m) => m.data), ...p.raw];
  assert.ok(all.length > 12);
  for (const m of all) for (const k of Object.keys(m)) assert.ok(known[m.type]?.includes(k), `${m.type}.${k}`);
  assert.doesNotMatch(JSON.stringify(all), /祕密|私人|回答|守門人|p_a|t_1|旅人/);
  assert.deepEqual(new Set(all.filter((m) => m.type === 'present').flatMap((m) => m.npcs)), new Set(['guard', 'smith']));
});

test('the scene is told the same whether anybody is signed in or not, but for the hour', async () => {
  const told = async (who) => { const p = await inside({ who }); return p.raw.filter((m) => m.type !== 'time').map((m) => JSON.stringify(m)).join(); };
  assert.equal(await told('p_a'), await told(null));
});

test('while something of ours is open the scene opens and closes nothing; whom the player stands with is shown afterwards', async () => {
  const p = await inside();
  await meet(p); input(p).write('在嗎');
  const send = (m) => { p.ports.at(-1).postMessage(m); return pass(); };
  for (const m of [{ type: 'meet', npc: 'smith', held: false }, { type: 'near', npc: 'smith' }, { type: 'busy', on: true }, { type: 'near', npc: null }, { type: 'out' }, { type: 'leave' }, { type: 'talk', open: false }]) await send(m);
  assert.deepEqual([state(p), text(p, 'who'), input(p).value], ['talk', '守門人', '在嗎']);
  assert.ok(p.document.activeElement === input(p));
  await send({ type: 'busy', on: false }); await send({ type: 'near', npc: 'smith' });
  await p.press('talk', '離開');
  assert.equal(text(p, 'cue'), 'E跟鐵匠說話');
  await send({ type: 'busy', on: true });                       // a cut scene: nobody can be talked to
  assert.ok(p.$('cue').hidden);
  await send({ type: 'meet', npc: 'smith', held: false });
  assert.equal(state(p), 'walk');
  await send({ type: 'busy', on: false }); await send({ type: 'near', npc: 'nobody' }); await send({ type: 'meet', npc: '__proto__', held: false });
  assert.equal(text(p, 'cue'), 'E跟鐵匠說話');
});

test('a scene cannot open anything before the player came in', async () => {
  const p = await open();
  p.ports.at(-1).postMessage({ type: 'near', npc: 'guard' }); p.ports.at(-1).postMessage({ type: 'meet', npc: 'guard', held: false }); await pass();
  assert.equal(state(p), 'door');
  assert.ok(p.$('talk').hidden && p.$('cue').hidden);
});

test('the scene takes the keyboard by script: it is taken back, and the second time the scene goes', async () => {
  const p = await inside({ now: (() => { let t = 0; return () => { t += 5000; return t; }; })() });
  await meet(p); input(p).write('在嗎');
  steal(p); await pass();
  assert.ok(p.document.activeElement === input(p));
  assert.equal(state(p), 'talk');
  steal(p); await pass();
  assert.ok(!p.iframe.parentNode);
  assert.equal(state(p), 'door');
  assert.equal(p.$('door').dataset.code, 'grab');
  assert.equal(p.$('door').querySelector('a').getAttribute('href'), '/');
});

test('who leaves a talk has a second in which the scene opens none: the menu is there to be pressed, however often the scene asks', async () => {
  let at = 1000; const p = await inside({ now: () => at, leftMs: 1000 });
  const ask = async (ms) => { at += ms; p.link.meet('guard'); await pass(); return state(p); }; const leave = () => p.press('talk', '離開');
  assert.equal(await ask(0), 'talk'); await leave();
  for (let i = 0; i < 8; i += 1) {
    for (const ms of [0, 100, 400, 499]) { assert.equal(await ask(ms), 'walk'); assert.ok(!p.$('btn-menu').hidden); }
    assert.equal(await ask(1), 'talk'); await leave();
  }
  p.$('btn-menu').click(); await pass(); assert.ok(!p.$('menu').hidden); p.document.activeElement.key('Escape'); await pass();
  p.link.near('guard'); await pass(); p.$('cue').click(); await pass(); assert.equal(state(p), 'talk');        // the player's own press is at once
  assert.ok(p.iframe.parentNode);
});

test('a player who goes from one to the other and talks to each keeps the scene, however quick they are', async () => {
  let at = 1000; const p = await inside({ now: () => at, leftMs: 1000 }); p.link.carries(true);
  const [gaps, stays] = [[1700, 2250, 2600, 1900, 1700, 2250, 2600, 1900, 1100], [4000, 7000, 10000]];
  for (let i = 0; i < 10; i += 1) {
    if (i) at += gaps[i - 1];
    p.on('keydown', { key: 'e', code: 'KeyE', preventDefault() {}, stopImmediatePropagation() {} }); assert.ok(p.link.meet(i % 2 ? 'smith' : 'guard')); p.on('keyup', { code: 'KeyE' }); await pass();
    assert.deepEqual([state(p), text(p, 'who')], ['talk', i % 2 ? '鐵匠' : '守門人'], `${i}`);
    at += stays[i % 3]; await p.press('talk', '離開');
  }
  assert.ok(p.iframe.parentNode); assert.equal(state(p), 'walk');
});

test('another window in front is no theft; back from it the cursor is where it was', async () => {
  const p = await inside();
  await meet(p);
  for (let i = 0; i < 3; i += 1) { p.focus = false; lose(p); await pass(); p.focus = true; p.window.dispatchEvent(event('focus')); p.tick(); await pass(); }
  assert.ok(p.iframe.parentNode);
  assert.equal(state(p), 'talk');
});

test('what lies over the picture only borrows the keyboard; F6 goes there and back', async () => {
  const p = await inside();
  p.on('keydown', { key: 'F6', code: 'F6', preventDefault() {}, stopImmediatePropagation() {} }); await pass();
  assert.ok(p.document.activeElement === p.$('btn-menu') && p.iframe.inert);
  p.$('btn-menu').key('F6'); await pass();
  assert.ok(p.document.activeElement === p.iframe && !p.iframe.inert);
  p.$('toast').hidden = false;
  p.$('toast').dispatchEvent(event('pointerdown')); assert.ok(p.iframe.inert);
  p.$('toast').dispatchEvent(event('pointerup')); await pass();
  assert.ok(!p.iframe.inert);
});

test('typed beside the input it goes into it; the space and the keys of the browser do not', async () => {
  const p = await inside();
  await meet(p);
  const beside = p.$('btn-log');
  for (const [key, more, goes] of [['a', {}, true], ['Process', {}, true], [' ', {}, false], ['c', { ctrlKey: true }, false], ['Tab', {}, false]]) {
    beside.focus(); beside.key(key, more);
    assert.equal(p.document.activeElement === input(p), goes, key);
  }
});

test('Escape goes back one step at a time', async () => {
  const p = await inside();
  await meet(p); await p.press('talk', '回看');
  const esc = () => { p.document.activeElement.key('Escape'); return pass(); };
  await esc(); assert.deepEqual([p.$('log').hidden, state(p)], [true, 'talk']);
  await esc(); assert.equal(state(p), 'walk');
  p.$('btn-menu').click(); await pass(); await esc(); assert.ok(p.$('menu').hidden);
  assert.equal(state(p), 'walk');
});

test('the menu has what is one step away, where the world says which: in its own scene, or in the text version', async () => {
  const api = playApi({ ids: true, zones: { 'z-1': '北港', 'z-2': '小徑', 'z-3': '高塔', 'z-4': '荒野' } });
  const scenes = list(); scenes.scenes.tower = { zone: 'z-3' }; scenes.scenes.path = { zone: 'z-2', closed: true };
  const p = await inside({ api, scenes });
  p.$('btn-menu').click(); await pass();
  assert.doesNotMatch(text(p, 'menu'), /附近/);                         // (it does not say: as it was)
  for (const z of ['z-2', 'z-3']) api.near.add(z);
  const q = await inside({ api, scenes });
  q.$('btn-menu').click(); await pass(); await q.press('menu', '附近');
  assert.deepEqual(q.$('log').querySelectorAll('a').map((a) => [a.textContent, a.getAttribute('href')]),
    [['小徑文字版', '/#travel'], ['高塔3D', '?scene=tower'], ['遠處1 處', '/#travel']]);
});

test('the bag of a world that keeps count is the server’s, in place of the scene’s own; what changed hands is said once', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  api.player('p_a').bag = { money: 1400, currency: '枚', items: [{ name: '燈油', count: 2, unit: '瓶', about: '快用完了' }] };
  const p = await inside({ api, who: null });
  p.$('btn-menu').click(); await pass();
  assert.equal(text(p, 'menu').split('背包').length, 2);                // (one of them, not two)
  await p.press('menu', '背包');
  assert.match(text(p, 'log'), /背包關閉1,400 枚燈油快用完了2 瓶$/);
  assert.deepEqual(p.sceneSaid('open'), []);
  await p.press('log', '關閉'); await meet(p); await say(p, '我買燈');
  api.player('p_a').bag = { money: 0, currency: '枚', items: [] };
  api.commit(api.streams.at(-1).turnId, '好。', { trade: { gave: '1400 枚', got: '燈 1 盞' } }); api.streams.at(-1).now(); await pass(160);
  assert.equal(p.told.filter((x) => x === '交出 1400 枚，拿到 燈 1 盞。').length, 1);
  await say(p, '我把燈賣掉');
  api.commit(api.streams.at(-1).turnId, '他收下了。', { no_trade: true }); api.streams.at(-1).now(); await pass(160);
  assert.equal(p.told.filter((x) => x === '未成交，背包不變。').length, 1);
  await p.press('talk', '離開'); p.$('btn-menu').click(); await pass(); await p.press('menu', '背包');
  assert.match(text(p, 'log'), /0 枚背包是空的。$/);
});

test('what changed hands is said when the story of it has been read, not before', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const WON = '〔勝利〕你收劍。'; const SAID = '拿到 5 枚。背包已滿，未拿到 皮 1 張。';
  const p = await inside({ api, who: null, talk: { fits: (some) => some.length <= 1 } });
  const said = () => p.told.filter((x) => x === SAID).length;
  const answer = async (words) => { await say(p, words); api.commit(api.streams.at(-1).turnId, `牠撲過來。\n\n${WON}`, { trade: { gave: '', got: '5 枚', left: '皮 1 張' } }); api.streams.at(-1).now(); await pass(160); };
  await meet(p); await answer('重擊');
  assert.equal(p.shell.talk.phase, 'read'); assert.ok(!text(p, 'line').includes('勝利')); assert.equal(said(), 0);                          // (the first page)
  await p.press('talk', '離開'); assert.equal(said(), 0);                                                              // left halfway: it waits with the answer
  await meet(p); await pass(160); p.shell.talk.advance(); await pass(160); assert.equal(p.shell.talk.phase, 'compose'); assert.equal(said(), 1);
  // one that came while they were elsewhere: when they come for it
  await say(p, '再打'); await p.press('talk', '離開'); api.commit(api.streams.at(-1).turnId, WON, { trade: { gave: '', got: '5 枚', left: '皮 1 張' } }); api.streams.at(-1).now(); await pass(160);
  assert.equal(said(), 1); await meet(p); await pass(160); assert.equal(said(), 2);
});

test('what changed hands is not said while the voice still reads the story; when it is over, or they go on, it is, once', async () => {
  const SAID = '拿到 5 枚。', said = (p) => p.told.filter((x) => x === SAID).length;
  const told = async (p, words) => { await say(p, words); p.api.commit(p.api.streams.at(-1).turnId, '他抬起頭。', { passages: [{ kind: 'line', name: '守門人', text: '拿去。' }, { kind: 'line', name: '守門人', text: '別弄丟。' }], trade: { gave: '', got: '5 枚' } }); p.api.streams.at(-1).now(); await pass(160); };
  const p = await inside(); p.slowly = true; await meet(p); await told(p, '給我');
  assert.deepEqual([p.shell.talk.phase, said(p)], ['compose', 0]); p.spoke(); p.spoke = null; await pass(); assert.equal(said(p), 1);          // heard to its end
  await told(p, '再給我'); assert.equal(said(p), 1); await say(p, '謝謝'); assert.equal(said(p), 2);                               // they said the next thing
  p.api.commit(p.api.streams.at(-1).turnId, '他點頭。'); p.api.streams.at(-1).now(); await pass(160); assert.equal(said(p), 2);
  await told(p, '還要'); await p.press('talk', '離開'); assert.equal(said(p), 3);                                                  // they left
  // the voice of an answer before says nothing of the next one: that is the next one's to say
  await meet(p); await told(p, '最後一個'); const before = p.spoke; await told(p, '真的最後'); assert.equal(said(p), 4); before(); await pass(); assert.equal(said(p), 4);
  p.spoke(); await pass(); assert.equal(said(p), 5);
});

test('somebody else is at the page while the voice reads: what the one before got is not said to them', async () => {
  const p = await inside(); p.slowly = true; await meet(p); await say(p, '給我'); p.api.commit(p.api.streams.at(-1).turnId, '守門人：「拿去。」', { trade: { gave: '', got: '5 枚' } }); p.api.streams.at(-1).now(); await pass(160);
  assert.equal(p.shell.talk.phase, 'compose'); p.api.signIn('p_b'); await p.shell.bridge.connect(); await pass(200); assert.ok(!p.told.some((x) => /5 枚/.test(x)));
});

test('loaded again in the middle of the answer: what changed hands is said on the next page, from the server’s record, once', async () => {
  const api = playApi({ ids: true }), WON = '〔勝利〕你收劍。', SAID = '上次行動：拿到 5 枚。背包已滿，未拿到 皮 1 張。', trade = { gave: '', got: '5 枚', left: '皮 1 張' };
  const p = await inside({ api, talk: { fits: (some) => some.length <= 1 } }); await meet(p); await say(p, '重擊'); api.commit(api.streams.at(-1).turnId, `牠撲過來。\n\n${WON}`, { trade }); api.streams.at(-1).now(); await pass(160);
  assert.equal(p.shell.talk.phase, 'read'); assert.ok(!p.told.some((x) => /5 枚/.test(x)));
  const tab = p.window.sessionStorage; p.shell.dispose(); const said = (q) => q.told.filter((x) => x === SAID).length;
  const q = await open({ api, tab }); await pass(160); assert.equal(said(q), 0); await q.door(); await pass(160); assert.equal(said(q), 1);
  await q.shell.bridge.connect(); await pass(160); assert.equal(said(q), 1);
  const w = await open({ api, tab, slow: true }); await w.door(); await w.shell.bridge.connect(); await pass(160); assert.deepEqual([w.$('arrive').hidden, said(w)], [false, 0]);          // (not over the name of the place)
  w.held.find(([ms]) => ms === 4200)[1](); await pass(); assert.equal(said(w), 1);
  // signed out on the way, and in again from the door: the same
  api.signIn(null); const r = await open({ api, tab, who: null }); await r.door(); assert.equal(said(r), 0); api.signIn('p_a'); await r.shell.bridge.connect(); await pass(200); assert.equal(said(r), 1);
  // the newest turn dealt in nothing: there is nothing to say, nor of the one before
  await meet(r); await say(r, '走吧'); api.commit(api.streams.at(-1).turnId, '你走了。', { no_trade: true }); api.streams.at(-1).now(); await pass(160); const s = await open({ api }); await s.door(); await pass(160); assert.ok(!s.told.some((x) => /上次行動/.test(x)));
});

/** A turn that dealt in something, with no page there to say it. `then()`: what is between the page that reads of it and the way in. */
const DEAL = { trade: { gave: '', got: '5 枚' } }, LAST = '上次行動：拿到 5 枚。', recaps = (p) => p.told.filter((x) => x === LAST).length;
const dealtBefore = async (then = async () => {}, more = {}) => {
  const api = playApi({ ids: true }), p = await inside({ api, talk: { fits: (some) => some.length <= 1 } }); await meet(p); await say(p, '重擊'); api.commit(api.streams.at(-1).turnId, '牠撲過來。\n\n你收劍。', DEAL); api.streams.at(-1).now(); await pass(160); p.shell.dispose();
  const q = await open({ api, ...more }); await then(q, api); await q.door(); await pass(160); return { api, q };
};

test('what is said of the last turn is what the newest reading says: another turn since, or none, and it is not said', async () => {
  assert.equal(recaps((await dealtBefore()).q), 1);
  for (const [how, then] of Object.entries({
    'a turn in the text client': async (q, api) => { api.commit(api.otherTab('p_a', '走吧').id, '你走了。'); await q.shell.bridge.connect(); await pass(160); },
    'the records are gone': async (q, api) => { api.wipe('p_a'); await q.shell.bridge.connect(); await pass(160); },
  })) assert.equal(recaps((await dealtBefore(then)).q), 0, how);
});

test('once for each turn, however often the page is loaded; and one whose words are refused has not been told', async () => {
  const { api, q } = await dealtBefore(), local = q.window.localStorage; assert.equal(recaps(q), 1); q.shell.dispose();
  for (let i = 0; i < 2; i += 1) { const r = await open({ api, local }); await r.door(); await pass(160); assert.equal(recaps(r), 0); r.shell.dispose(); }
  // told in the usual way, with its story: that counts too
  const s = await open({ api, local }); await s.door(); await meet(s); await say(s, '再打'); api.commit(api.streams.at(-1).turnId, '你收劍。', DEAL); api.streams.at(-1).now(); await pass(160); assert.ok(s.told.includes('拿到 5 枚。')); s.shell.dispose();
  const t = await open({ api, local }); await t.door(); await pass(160); assert.equal(recaps(t), 0); t.shell.dispose();
  // something is sent while the name of the place is there, and not taken
  const w = (await dealtBefore(async () => {}, { slow: true })).q; await meet(w); w.api.rule('POST /turns', { before: [422, 'fight_move'] }); await say(w, '你好'); assert.equal(recaps(w), 0);
  w.held.find(([ms]) => ms === 4200)[1](); await pass(); assert.equal(recaps(w), 1);
  // it waits behind an open window, and the page goes: nobody has seen it, so it is not told
  const v = await dealtBefore(async () => {}, { slow: true }); v.q.$('btn-menu').click(); await pass(); v.q.held.find(([ms]) => ms === 4200)[1](); await pass(); assert.equal(recaps(v.q), 0); const kept = v.q.window.localStorage; v.q.shell.dispose();
  const u = await open({ api: v.api, local: kept }); await u.door(); await pass(160); assert.equal(recaps(u), 1);
});

test('signed out in the middle of the answer and in again on the same page: it is said with the rest of the answer, not before', async () => {
  const api = playApi({ ids: true }), p = await inside({ api, talk: { fits: (some) => some.length <= 1 } }); await meet(p); await say(p, '重擊'); api.commit(api.streams.at(-1).turnId, '牠撲過來。\n\n你收劍。', { trade: { gave: '', got: '5 枚' } }); api.streams.at(-1).now(); await pass(160);
  api.signIn(null); await p.shell.bridge.connect(); await pass(160); api.signIn('p_a'); await p.shell.bridge.connect(); await pass(200); assert.ok(!p.told.some((x) => /5 枚/.test(x)));
  for (let i = 0; i < 3; i += 1) { p.shell.talk.advance(); await pass(160); } assert.deepEqual(p.told.filter((x) => /5 枚/.test(x)), ['拿到 5 枚。']);
});

test('the bag is open when the count comes in: it is as it is now, and the reader stays where they are', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a'); api.player('p_a').bag = { money: 1400, currency: '枚', items: [] };
  const p = await inside({ api, who: null }); await meet(p); await say(p, '我買燈'); await p.press('talk', '離開'); p.$('btn-menu').click(); await pass(); await p.press('menu', '背包');
  assert.match(text(p, 'log'), /1,400 枚背包是空的。$/); const all = p.$('log').querySelector('.all'); all.scrollTop = 7;
  api.player('p_a').bag = { money: 0, currency: '枚', items: [{ name: '燈', count: 1, unit: '盞' }] }; api.commit(api.streams.at(-1).turnId, '好。', { trade: { gave: '1400 枚', got: '燈 1 盞' } }); api.streams.at(-1).now(); await pass(200);
  assert.match(text(p, 'log'), /背包關閉0 枚燈1 盞$/); assert.ok(p.$('log').querySelector('.all') === all); assert.equal(all.scrollTop, 7);
  const line = all.firstElementChild; await p.shell.bridge.connect(); await pass(160); assert.ok(all.firstElementChild === line);                 // (the same again: nothing is drawn anew under the reader)
});

test('the menu: what is wanted most first, who one is and the way out last; the scene’s own things by their code', async () => {
  const p = await inside();
  const menu = async (q = p) => { q.$('btn-menu').click(); await pass(); };
  const items = () => p.$('menu').querySelectorAll('.item');
  await menu();
  assert.match(text(p, 'menu'), /^選單關閉地圖.*本層任務.*指南設定.*背包.*技能.*鳥瞰地點.*風向與天氣.*對話紀錄.*角色.*文字版登出$/);
  assert.ok(p.iframe.inert);
  items().find((b) => b.textContent.startsWith('地圖')).click(); await pass();
  assert.deepEqual(p.sceneSaid('open'), [['map']]);
  assert.ok(p.$('menu').hidden && !p.iframe.inert);
  await menu(); await p.press('menu', '指南');
  assert.match(text(p, 'log'), /密碼.*SIL OFL/);
  await p.press('log', '關閉'); await menu(); await p.press('menu', '設定');
  assert.match(text(p, 'menu'), /^返回選單設定關閉.*人物語音.*聲音與畫質/);
  await p.press('menu', '聲音與畫質'); assert.deepEqual(p.sceneSaid('open').at(-1), ['settings']);
  const q = await inside({ who: null, supports: { open: false } });
  await menu(q);
  assert.doesNotMatch(text(q, 'menu'), /地圖|本層任務|背包|公告/);
  assert.match(text(q, 'menu'), /Discord 登入/);
});

test('a window opens once: what comes in its place is there at once; closed, only a picture of it is left for a moment, that nobody can press', async () => {
  const p = await inside({ real: true }); const opens = (id) => p.$(id).firstElementChild?.classList.contains('opens') ?? null; const going = () => p.$('going').children.length;
  p.$('btn-menu').click(); assert.equal(opens('menu'), true);
  await p.press('menu', '指南'); assert.deepEqual([opens('log'), going()], [false, 0]);
  await p.press('log', '返回選單'); assert.deepEqual([opens('menu'), going()], [false, 0]);
  await p.press('menu', '關閉'); assert.deepEqual([p.$('menu').hidden, p.$('menu').children.length, going()], [true, 0, 1]);
  assert.ok(!p.iframe.inert); assert.match(HTML, /<div id="going" inert aria-hidden="true"><\/div>/);      // (they play on already)
  await new Promise((r) => { setTimeout(r, 200); }); assert.equal(going(), 0);
  p.window.matchMedia = () => ({ matches: true, addEventListener() {} });                       // the player asked for less movement
  p.$('btn-menu').click(); assert.equal(opens('menu'), false); await p.press('menu', '關閉'); assert.equal(going(), 0);
});

test('somebody else signs in just when a window is closed: nothing of the one before is left, not even the picture of it', async () => {
  const p = await inside({ real: true }); await meet(p); await say(p, '祕密的話'); await p.press('talk', '離開');
  p.$('btn-menu').click(); await p.press('menu', '對話紀錄'); p.shell.bridge.on('identity', () => { p.left = p.$('going').textContent; });
  p.$('log').querySelectorAll('button').at(-1).click(); assert.match(text(p, 'going'), /祕密的話/);
  p.api.signIn('p_b'); await p.shell.bridge.connect();
  assert.equal(p.left, ''); assert.doesNotMatch(p.document.body.textContent, /祕密的話/);
});

test('the guide says what one does here, with what this device has; and nothing one is told, or sees, anyway', async () => {
  for (const [touch, ways] of [[false, ['移動WASD', '轉頭拖曳滑鼠', '說話靠近後按E', '本層任務L', '選單F6', '返回Esc', '做別的事對話時，把「說話」切換成「行動」']], [true, ['移動左側拖曳', '轉頭右側拖曳', '說話靠近後點「跟……說話」', '本層任務右上角選單', '做別的事對話時，把「說話」切換成「行動」']]]) {
    const p = await inside({ touch }); p.$('btn-menu').click(); await pass(); await p.press('menu', '指南');
    const [what, by] = ['dt', 'dd'].map((x) => p.$('log').querySelectorAll(x).map((e) => e.textContent));
    assert.deepEqual(what.map((x, i) => x + by[i]), ways);
    assert.ok(text(p, 'log').length < 170, text(p, 'log'));
  }
});

test('the menu with keys: never the way out first, nothing under it can be come to, and each step back is where one was', async () => {
  const p = await inside(); const at = () => p.document.activeElement; const esc = async () => { at().key('Escape'); await pass(); };
  p.link.near('guard'); await pass(); assert.ok(!p.$('cue').hidden);
  const under = () => ['btn-menu', 'cue', 'lesson', 'talk'].map((id) => p.$(id).inert);
  p.$('btn-menu').focus(); p.$('btn-menu').dispatchEvent({ type: 'click', detail: 0, preventDefault() {} }); await pass();
  assert.match(at().textContent, /^地圖/); assert.deepEqual(under(), [true, true, true, true]);
  await p.press('menu', '設定'); assert.match(at().textContent, /^人物語音/); assert.equal(p.$('menu').getAttribute('aria-label'), '設定');
  await esc(); assert.equal(at().textContent, '設定'); assert.equal(p.$('menu').getAttribute('aria-label'), '選單');
  await p.press('menu', '對話紀錄'); assert.ok(p.$('menu').hidden); assert.deepEqual(under(), [true, true, true, true]);
  await esc(); assert.equal(at().textContent, '對話紀錄'); assert.ok(p.$('log').hidden);
  await p.press('menu', '指南'); await p.press('log', '返回選單'); assert.equal(at().textContent, '指南');
  await esc(); assert.ok(p.$('menu').hidden); assert.equal(at().id, 'btn-menu'); assert.deepEqual(under(), [false, false, false, false]);
  // pressed with a finger or a mouse: they go on playing
  p.$('btn-menu').dispatchEvent({ type: 'click', detail: 1, preventDefault() {} }); await pass(); await esc(); assert.ok(at() === p.iframe);
});

test('signing out: nothing of the player is left on the page or in the scene, and the door is there', async () => {
  const p = await inside({ slow: true });
  const first = p.iframe;
  await meet(p); await say(p, '祕密的話'); await p.press('talk', '離開'); await meet(p, 'smith'); input(p).write('草稿'); await p.press('talk', '離開');
  const name = p.shell.bridge.state.character.name;
  p.$('btn-menu').click(); await pass(); const out = p.$('menu').querySelectorAll('.item').at(-1); out.click(); await pass(200);
  assert.ok(p.api.view() !== null && !p.$('menu').hidden);        // (there is a draft: said first, below)
  out.click(); await pass(200);
  assert.equal(state(p), 'door');
  assert.ok(name && !p.document.body.textContent.includes(name));
  assert.ok(p.iframe !== first);
  assert.doesNotMatch(p.document.body.textContent, /祕密的話|草稿/);
  assert.equal(text(p, 'arrive'), '');
  p.api.signIn('p_b'); await p.shell.bridge.connect(); await pass(120); p.load(); await pass(120); await p.door(); await meet(p, 'smith');
  assert.equal(input(p).value, '');
});

test('the notice changed while the player writes: asked when they are done, not before; pressed at once nothing counts', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').consent = notice(1, { state: 'granted', version: 1 });
  const p = await inside({ api, who: null });
  await meet(p); input(p).write('在嗎');
  api.player('p_a').consent = notice(2, { version: 1 }); await p.shell.bridge.connect(); await pass(120);
  assert.ok(!p.$('consent-dialog').open);
  p.slow = true;
  p.$('btn-leave').click(); await pass();
  assert.ok(p.$('consent-dialog').open);
  assert.deepEqual(p.sceneSaid('pause').at(-1), [true]);
  p.$('btn-consent-agree').click(); await pass();
  assert.equal(api.count('PUT /me/consent'), 0);
  await p.wake();
  const before = p.$('btn-consent-agree');
  api.player('p_a').consent = notice(3, { version: 1 }); await p.shell.bridge.connect(); await pass(120);
  before.click(); await pass();                                 // pressed for the one before
  assert.equal(api.count('PUT /me/consent'), 0);
  assert.match(text(p, 'consent-question'), /第 3 版/);
  p.$('btn-consent-agree').click(); await pass(160);
  assert.equal(api.player('p_a').consent.version, 3);
  assert.deepEqual([state(p), p.sceneSaid('pause').at(-1)], ['walk', [false]]);
  await meet(p); assert.equal(input(p).value, '在嗎');
});

test('announcements: those of before are only there to be read, new ones are said', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  api.announcements.push({ id: 'a1', at: '2030-01-01T00:00:00Z', kind: 'operator', text: '今晚維護' });
  const p = await inside({ api, who: null });
  assert.doesNotMatch(p.told.join(), /維護/);
  p.$('btn-menu').click(); await pass(); p.$('menu').querySelectorAll('.item').find((b) => b.textContent.startsWith('公告')).click(); await pass();
  assert.match(text(p, 'log'), /今晚維護/);
});

test('the scene was closed, or is not in the list any more: it goes, also in the middle of a talk', async () => {
  for (const now of [list({ closed: true }), { scenes: {} }]) {
    const p = await inside({ readList: async () => now });
    await meet(p); await look(p);
    assert.ok(!p.iframe.parentNode);
    assert.equal(state(p), 'door');
    assert.equal(p.$('door').dataset.code, 'closed');
  }
  const p = await inside({ readList: async () => { throw new Error('network'); } });
  await look(p);
  assert.equal(state(p), 'walk');
});

const NEWER = list({ url: `${SCENES}/two/`, signInHere: true });

test('a newer version of the scene: asked when the player is not in a talk, once, and what was written comes along', async () => {
  const p = await inside({ scenes: HERE, readList: async () => NEWER });
  let loaded = 0; p.window.location.reload = () => { loaded += 1; };
  await meet(p); input(p).write('在嗎'); await look(p);
  assert.equal(state(p), 'talk');
  await p.press('talk', '離開');
  assert.equal(p.$('door').dataset.code, 'newer');
  p.load(); await pass(120);
  assert.equal(p.$('door').dataset.code, 'newer');                // the scene connecting anew does not take it away
  await p.press('door', '稍後'); await look(p);
  assert.equal(state(p), 'walk');
  p.shell.dispose();
  const q = await inside({ scenes: HERE, readList: async () => NEWER });
  q.window.location.reload = () => { loaded += 1; };
  await meet(q); input(q).write('在嗎'); await q.press('talk', '離開'); await look(q); await q.press('door', '重新載入');
  assert.equal(loaded, 1);
  q.shell.dispose();
  const r = await inside({ scenes: NEWER, api: q.api, tab: q.window.sessionStorage });
  await meet(r); assert.equal(input(r).value, '在嗎');
});

test('a newer version while words are on their way: the page is not loaded again before it is known what became of them', async () => {
  for (const how of ['a voided turn is asked about', 'nobody knows yet whether the send was taken']) {
    const p = await inside({ scenes: HERE, readList: async () => NEWER });
    let loaded = 0; p.window.location.reload = () => { loaded += 1; };
    await meet(p);
    let late;
    if (how.startsWith('a voided')) {
      await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120);
      late = p.api.rule('GET /turns/t_1', { hold: true });
    } else late = p.api.rule('POST /turns', { hold: true, before: 'network' });
    await say(p, '在嗎'); await p.press('talk', '離開'); await look(p);
    await p.press('door', '重新載入');
    assert.equal(loaded, 0, how);
    assert.match(p.told.join(), /送出中/);
    late.release(); await pass(160);
    await p.press('door', '重新載入');
    assert.equal(loaded, 1, how);
    const n = p.api.posts().length;
    p.shell.dispose();
    const q = await inside({ scenes: NEWER, api: p.api, tab: p.window.sessionStorage });
    assert.equal(p.api.posts().length, n);
    assert.equal(q.shell.bridge.state.turnActive, false, how);
    assert.equal(q.shell.book.draft('守門人').text, '');
    assert.equal(n, 1, how);
    q.shell.dispose();
  }
});

test('a scene that does not stop talking is taken off, and the page goes on', async () => {
  const p = await inside({ frame: { now: () => 500 } });
  for (let i = 0; i < 3200; i += 1) p.ports.at(-1).postMessage({ type: 'near', npc: 'guard' });
  await pass(4000);
  assert.ok(!p.iframe.parentNode);
  assert.equal(p.$('door').dataset.code, 'flood');
});

test('taken away again: nothing listens, nothing is asked', async () => {
  const p = await inside();
  await meet(p); await say(p, '在嗎');
  p.shell.dispose(); p.shell.dispose();
  const n = p.api.requests.length;
  p.looked(); await pass(120);
  assert.equal(p.api.requests.length, n);
  assert.ok(!p.iframe.parentNode);
});

const reloads = (p) => { p.loaded = 0; p.window.location.reload = () => { p.loaded += 1; }; return p; };

test('what was kept for the next page is not taken away by this one, whatever still arrives', async () => {
  for (const scenes of [HERE, list()]) {
    const newer = list({ url: `${SCENES}/two/`, signInHere: scenes === HERE });
    const p = reloads(await inside({ scenes, readList: async () => newer }));
    await meet(p); await say(p, '第一句'); await p.press('talk', '離開');
    await meet(p, 'smith'); input(p).write('第二句'); await p.press('talk', '離開'); await look(p);
    const late = p.api.rule('GET /me', { hold: true });
    p.shell.bridge.connect(); await pass();
    await p.press('door', '重新載入');
    assert.equal(p.loaded, 1);
    late.release(); await pass(200); await p.shell.bridge.connect(); await pass(120);        // this page is still there for a moment
    const tab = p.window.sessionStorage;
    assert.equal(tab.length, 1);
    p.shell.dispose();
    const q = await inside({ scenes: newer, api: p.api, tab });
    assert.ok(q.shell.bridge.state.turnActive);
    await meet(q, 'smith'); assert.equal(input(q).value, '第二句');
    assert.equal(tab.length, 0);                                 // read, and whose it is known: it goes
    q.shell.dispose();
  }
});

test('the page was not left after all: what was kept goes, and the page is as before', async () => {
  const p = reloads(await inside({ scenes: HERE, readList: async () => NEWER }));
  await meet(p); input(p).write('在嗎'); await p.press('talk', '離開'); await look(p); await p.press('door', '重新載入');
  assert.equal(p.window.sessionStorage.length, 1);
  p.held.filter(([ms]) => ms === 10000).forEach(([, go]) => go());
  assert.equal(p.window.sessionStorage.length, 0);
});

test('the browser loads the page again: what was written, sent or on its way is there on the next page, and nothing is sent twice', async () => {
  const gone = (p) => { p.window.dispatchEvent(event('pagehide')); p.shell.dispose(); return p.window.sessionStorage; };
  const next = async (p, tab) => { const q = await inside({ scenes: HERE, api: p.api, who: null, tab }); await pass(200); return q; };
  // a draft
  let p = await inside({ scenes: HERE });
  await meet(p); input(p).write('草稿');
  let q = await next(p, gone(p)); await meet(q); assert.equal(input(q).value, '草稿');
  q.shell.dispose();
  // the server took it, and its answer never came
  p = await inside({ scenes: HERE });
  await meet(p); const post = p.api.rule('POST /turns', { hold: true }); await say(p, '在路上');
  q = await next(p, gone(p)); post.release();
  assert.ok(q.shell.bridge.state.turnActive);
  assert.equal(p.api.posts().length, 1);
  await meet(q, 'smith'); await q.press('talk', '離開'); await meet(q);
  assert.equal(q.shell.talk.phase, 'wait');
  assert.equal(q.shell.book.draft('守門人').text, '');          // (they were sent after all)
  q.shell.dispose();
  // it never reached the server: the same words are the same request
  p = await inside({ scenes: HERE });
  await meet(p); p.api.rule('POST /turns', { hold: true, before: 'network' }); await say(p, '沒有到');
  const id = p.api.posts().at(-1).body.client_turn_id;
  q = await next(p, gone(p)); await meet(q);
  assert.equal(input(q).value, '');
  await say(q, '沒有到');
  assert.equal(p.api.posts().at(-1).body.client_turn_id, id);
  assert.equal(p.api.posts().length, 1);
  q.shell.dispose();
  // a voided turn is asked about, and the new words are nowhere yet
  p = await inside({ scenes: HERE });
  await meet(p); await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120);
  p.api.rule('GET /turns/t_1', { hold: true }); await say(p, '在嗎');
  q = await next(p, gone(p)); await meet(q);
  assert.equal(input(q).value, '');
  q.shell.dispose();
  // nobody is signed in: what was written is kept as well; and where there is nothing, nothing
  p = await inside({ scenes: HERE, who: null }); await meet(p); input(p).write('訪客'); assert.equal(gone(p).length, 1);
  p = await inside({ scenes: HERE }); assert.equal(gone(p).length, 0);
});

test('nobody answers: the look and each try of the send end after a while, and then the page can be loaded again', async () => {
  for (const [what, options] of [['GET /turns/t_1', { lookMs: 7 }], ['POST /turns', { sendMs: 7 }]]) {
    const p = reloads(await inside({ scenes: HERE, readList: async () => NEWER, player: { bridge: { lookMs: 1e6, sendMs: 1e6, ...options } } }));
    await meet(p);
    if (what.startsWith('GET')) { await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120); }
    p.api.rule(what, { hold: true, times: 9, ...(what.startsWith('POST') ? { before: 'network' } : {}) });
    const n = p.api.posts().length;
    await say(p, '在嗎'); await pass(400);
    assert.equal(p.shell.talk.phase, 'compose', what);
    assert.equal(input(p).value, '', what);
    const posts = p.api.posts().slice(n);
    if (what.startsWith('POST')) { assert.equal(posts.length, 1); assert.equal(new Set(posts.map((r) => r.body.client_turn_id)).size, 1); } else assert.equal(posts.length, 0);
    await p.press('talk', '離開'); await look(p); await p.press('door', '重新載入');
    assert.equal(p.loaded, 1, what);
    p.shell.dispose();
  }
});

test('that a word is still being sent is said once, and no longer than it is so', async () => {
  const p = reloads(await inside({ scenes: HERE, slow: true, readList: async () => NEWER }));
  await meet(p); const post = p.api.rule('POST /turns', { hold: true, before: 'network' });
  await say(p, '在嗎'); await p.press('talk', '離開'); await look(p);
  for (let i = 0; i < 3; i += 1) await p.press('door', '重新載入');
  assert.match(p.$('toast').textContent, /送出中/);
  post.release(); await pass(60); await p.wake(); await pass(160);
  assert.doesNotMatch(p.$('toast').textContent, /送出中/);
  assert.equal(p.told.filter((t) => /送出中/.test(t)).length, 1);
});

test('a scene can offer settings alone; the shell acknowledges and releases input before asking once', async () => {
  for (const settings of [true, false]) {
    const p = await inside({ supports: { settings, open: false, input: true } });
    assert.deepEqual(p.sceneSaid('settingsMenu'), [[settings]]);
    p.$('btn-menu').click(); await pass();
    assert.equal(text(p, 'menu').includes('畫面與操作'), settings);
    assert.doesNotMatch(text(p, 'menu'), /本層任務/);
    if (!settings) continue;
    await p.press('menu', '畫面與操作');
    assert.ok(p.$('menu').hidden && !p.iframe.inert);
    assert.deepEqual(p.said.filter(([n]) => ['input', 'settings'].includes(n)).slice(-2), [['input', true], ['settings', false]]);
    await p.load(); await pass();
    assert.deepEqual(p.sceneSaid('settings'), []);
  }
});

test('settings wait for the entrance fade; a scene reload refreshes the open menu both ways', async () => {
  const p = await open({ supports: { settings: true, input: true }, slow: true, leaveMs: 600 });
  p.window.matchMedia = () => ({ matches: false, addEventListener() {} });
  await p.door(); assert.ok(p.$('door').classList.contains('leaving'));
  p.$('btn-menu').click(); await p.press('menu', '畫面與操作');
  assert.deepEqual(p.sceneSaid('settings'), []);
  await p.wake(); await pass();
  assert.deepEqual(p.said.filter(([n]) => ['input', 'settings'].includes(n)).slice(-2), [['input', true], ['settings', false]]);
  p.$('btn-menu').click();
  for (const settings of [false, true]) {
    p.supports.settings = settings; p.load(); await pass(120);
    assert.equal(text(p, 'menu').includes('畫面與操作'), settings);
  }
});

test('a change of settings support preserves focus on the menu header', async () => {
  const p = await inside({ supports: { settings: true } });
  p.$('btn-menu').click();
  for (const label of ['關閉', '返回選單']) {
    if (label === '返回選單') await p.press('menu', '設定');
    p.$('menu').querySelectorAll('button').find(x => x.textContent === label).focus();
    p.supports.settings = !p.supports.settings; p.load(); await pass(120);
    assert.equal(p.document.activeElement.textContent, label);
  }
});

test('reopening the menu cancels a settings request still waiting for the entrance fade', async () => {
  const p = await inside({ supports: { settings: true, input: true }, slow: true, leaveMs: 600 });
  assert.ok(p.$('door').classList.contains('leaving'));
  p.$('btn-menu').click(); await p.press('menu', '畫面與操作');
  p.$('btn-menu').click(); await p.wake(); await pass();
  await p.press('menu', '關閉');
  assert.deepEqual(p.sceneSaid('settings'), []);
});
