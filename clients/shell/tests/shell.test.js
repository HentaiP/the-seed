// The page around a scene (src/shell.js): what the scene can and cannot do, whose the keyboard is, the menu, and what the
// server says by itself.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { SCENES, input, list, lose, meet, open, pass, say, steal } from './page.js';

const HERE = list({ signInHere: true });
const text = (p, id) => p.$(id).textContent;
const state = (p) => p.document.body.dataset.state;
const inside = async (options) => { const p = await open(options); await p.door(); return p; };
const notice = (n, more) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明', ...more });
const look = async (p) => { p.looked(); await pass(120); };

test('nothing private is told to the scene: codes and switches only, whatever is said', async () => {
  const p = await inside();
  await meet(p); await say(p, '祕密的話');
  const s = p.api.streams.at(-1);
  p.api.commit(s.turnId, '回答', { passages: [{ kind: 'line', name: '守門人', text: '私人的回答' }] }); s.now(); await pass(160);
  await p.press('talk', '離開');
  const known = { hello: ['seed', 'type', 'version', 'reducedMotion'], present: ['type', 'npcs'], talk: ['type', 'open', 'npc', 'clear'], thinking: ['type', 'npc', 'on', 'act'], speaking: ['type', 'npc', 'on'], time: ['type', 'phase', 'weather'], pause: ['type', 'on'], open: ['type', 'what'] };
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

test('the menu: whose it is, the scene’s own things by their code, and none of them where the scene has none', async () => {
  const p = await inside();
  p.$('btn-menu').click(); await pass();
  assert.match(text(p, 'menu'), /對話紀錄.*公告.*本層.*地圖.*任務.*背包.*設定.*語音.*操作說明.*到文字版登出$/);
  assert.ok(p.iframe.inert);
  const items = () => p.$('menu').querySelectorAll('.item');
  items().find((b) => b.textContent.startsWith('地圖')).click(); await pass();
  assert.deepEqual(p.sceneSaid('open'), [['map']]);
  assert.ok(p.$('menu').hidden && !p.iframe.inert);
  p.$('btn-menu').click(); await pass(); items().find((b) => b.textContent === '操作說明').click(); await pass();
  assert.match(text(p, 'log'), /密碼.*SIL OFL/);
  const q = await inside({ who: null, supports: { open: false } });
  q.$('btn-menu').click(); await pass();
  assert.doesNotMatch(text(q, 'menu'), /本層|地圖/);
  assert.match(text(q, 'menu'), /Discord 登入/);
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
  await p.press('door', '稍後再說'); await look(p);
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
  for (const how of ['a voided turn is asked about', 'the send was taken, and its answer is late']) {
    const p = await inside({ scenes: HERE, readList: async () => NEWER });
    let loaded = 0; p.window.location.reload = () => { loaded += 1; };
    await meet(p);
    let late;
    if (how.startsWith('a voided')) {
      await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120);
      late = p.api.rule('GET /turns/t_1', { hold: true });
    } else late = p.api.rule('POST /turns', { hold: true });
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
    assert.ok(q.shell.bridge.state.turnActive, how);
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
  assert.equal(input(q).value, '沒有到');
  await say(q, '沒有到');
  assert.equal(p.api.posts().at(-1).body.client_turn_id, id);
  q.shell.dispose();
  // a voided turn is asked about, and the new words are nowhere yet
  p = await inside({ scenes: HERE });
  await meet(p); await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120);
  p.api.rule('GET /turns/t_1', { hold: true }); await say(p, '在嗎');
  q = await next(p, gone(p)); await meet(q);
  assert.equal(input(q).value, '在嗎');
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
    assert.equal(input(p).value, '在嗎', what);
    const posts = p.api.posts().slice(n);
    if (what.startsWith('POST')) { assert.equal(posts.length, 5); assert.equal(new Set(posts.map((r) => r.body.client_turn_id)).size, 1); } else assert.equal(posts.length, 0);
    await p.press('talk', '離開'); await look(p); await p.press('door', '重新載入');
    assert.equal(p.loaded, 1, what);
    p.shell.dispose();
  }
});

test('that a word is still being sent is said once, and no longer than it is so', async () => {
  const p = reloads(await inside({ scenes: HERE, slow: true, readList: async () => NEWER }));
  await meet(p); const post = p.api.rule('POST /turns', { hold: true });
  await say(p, '在嗎'); await p.press('talk', '離開'); await look(p);
  for (let i = 0; i < 3; i += 1) await p.press('door', '重新載入');
  assert.match(p.$('toast').textContent, /送出中/);
  post.release(); await pass(160);
  assert.doesNotMatch(p.$('toast').textContent, /送出中/);
  await p.wake();
  assert.equal(p.told.filter((t) => /送出中/.test(t)).length, 1);
});
