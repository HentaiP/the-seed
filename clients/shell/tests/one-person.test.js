// All that is of one person at the page goes at once when the server does not say any more that it is them (shell.js,
// `change`). Here it is filled in as far as it goes, and then the whole page is looked through, not the places thought of:
// every text, every attribute, every value of an input, what a reader is told, and what still arrives afterwards.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { t } from '../../web/src/strings.js';
import { PUT_AWAY, describeDelivery } from '../src/delivery.js';
import { input, list, meet, open, pass, say } from './page.js';

const HERE = list({ signInHere: true });
const KEY = 'seed.shell.kept.one';
const text = (p, id) => p.$(id).textContent;
const phase = (p) => p.shell.talk.phase;
const state = (p) => p.document.body.dataset.state;
const main = (p, id = 'door') => p.$(id).querySelector('.main');
const line = (said) => ({ kind: 'line', name: '守門人', text: said });
const inside = async (options) => { const p = await open(options); await p.door(); return p; };
const talking = async (options) => { const p = await inside(options); await meet(p); return p; };
const look = async (p) => { p.shell.bridge.connect(); await pass(160); };
const answer = async (p, parts, more = {}) => { const s = p.api.streams.at(-1); p.api.commit(s.turnId, parts.map((x) => x.text).join(''), { passages: parts, ...more }); s.now(); await pass(160); };
const menu = async (p) => { p.$('btn-menu').click(); await pass(); };
/** The whole page, as text: what is in it, whether it is seen or not. */
const all = (p) => [p.document.title, p.document.documentElement.textContent, ...[...p.document.documentElement.all()].flatMap((e) => [...e.attributes.values(), 'value' in e ? e.value : ''])].join('\n');
const none = (p, words, when) => { const page = all(p); for (const w of words) assert.ok(!page.includes(w), `${when}: ${w}`); };

/** Each: a page with somebody (p_a) at it who has written or read what is given, and what must not be there afterwards. */
const FILLED = {
  '寫到一半，點過建議，上一段回答還在，另一位有草稿': async () => {
    const p = await talking({ scenes: HERE });
    await p.press('talk', '離開'); await meet(p, 'smith'); input(p).write('甲給鐵匠的'); await p.press('talk', '離開'); await meet(p);
    await say(p, '甲問過的'); await answer(p, [line('甲聽過的')], { suggestions: ['給甲的建議', '給甲的另一個'] });
    input(p).write('甲寫到一半的'); await p.press('reply', '給甲的建議');
    assert.ok(p.$('foot').querySelector('button'));
    return [p, ['甲問過的', '甲聽過的', '給甲的建議', '給甲的另一個', '甲給鐵匠的', '甲寫到一半的']];
  },
  '正在讀': async () => {
    const p = await talking({ scenes: HERE, slow: true, talk: { letterMs: 601, fits: (some) => some.length < 2 } });
    await say(p, '甲問過的'); await answer(p, [line('甲聽到第一頁'), line('甲還沒讀的第二頁')]);
    assert.equal(phase(p), 'read'); assert.ok(text(p, 'live').includes('甲還沒讀的第二頁'));
    return [p, ['甲問過的', '甲聽到第一頁', '甲還沒讀的第二頁']];
  },
  '正在等，取消到一半': async () => {
    const p = await talking({ scenes: HERE });
    await say(p, '甲問的');
    p.held.push([0, p.api.rule('DELETE /turns/t_1', { hold: true }).release]);
    p.$('foot').querySelector('button').click(); await pass(20);
    return [p, ['甲問的']];
  },
  '開著回看': async () => {
    const p = await talking({ scenes: HERE });
    await say(p, '甲問過的'); await answer(p, [line('甲聽過的')]); await p.press('talk', '回看');
    assert.ok(text(p, 'log').includes('甲聽過的'));
    return [p, ['甲問過的', '甲聽過的']];
  },
  '開著選單，有待讀的回答和提示': async () => {
    const p = await talking({ scenes: HERE, slow: true }); await p.wake(); p.slow = true;
    await say(p, '甲問過的'); await p.press('talk', '離開'); await answer(p, [line('甲還沒聽的')]);
    p.shell.toast('甲的提示一'); p.shell.toast('甲的提示二'); await menu(p);
    const { name } = p.shell.bridge.state.character;
    assert.ok(text(p, 'menu').includes(name));
    return [p, ['甲問過的', '甲還沒聽的', '甲的提示一', '甲的提示二', name]];
  },
  '取名填到一半': async () => {
    const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { character: false });
    const p = await open({ api, who: null, scenes: HERE }); main(p).click(); await pass();
    p.$('name').write('甲取的名字'); p.$('looks').write('甲的外觀'); p.$('name').setAttribute('title', '甲');
    return [p, ['甲取的名字', '甲的外觀']];
  },
  '資料使用問到一半': async () => {
    const api = playApi({ ids: true }); api.signIn('p_a').consent = { state: 'unanswered', version: null, current_version: 1, question: '問甲的問題', notice: '給甲的說明' };
    const p = await open({ api, who: null, scenes: HERE }); main(p).click(); await pass(120);
    assert.ok(p.$('consent-dialog').open);
    return [p, ['問甲的問題', '給甲的說明']];
  },
};
for (const [what, fill] of Object.entries(FILLED)) for (const how of ['登出', '換人', '不再是成員']) test(`${what}；${how}：整頁找不到前一位的任何字`, async () => {
  const [p, words] = await fill();
  const page = all(p); assert.ok(words.some((w) => page.includes(w)), '填進去的要真的在頁面上');
  if (how === '登出') p.api.signOut(); else if (how === '換人') p.api.signIn('p_b'); else p.api.player('p_a').banned = true;
  await look(p); none(p, words, how);
  for (const [, go] of p.held.splice(0)) go(); p.beat(); await pass(120); none(p, words, `${how}，後來才到的`);
  if (state(p) === 'door' && how === '換人') { p.load(); await pass(120); }
  if (state(p) === 'door') await p.door().catch(() => {});
  if (state(p) === 'talk' && phase(p) === 'who') await p.press('talk', '離開');
  if (state(p) !== 'talk' && state(p) !== 'over') { if (!p.$('menu').hidden) await p.press('menu', '關閉'); await meet(p); }
  none(p, words, `${how}，再開口`);
  if (state(p) === 'talk') { await p.press('talk', '回看'); none(p, words, `${how}，回看`); }
});

test('what is filled in is really on the page before: the search would find it', async () => {
  const [p, words] = await FILLED['寫到一半，點過建議，上一段回答還在，另一位有草稿']();
  for (const w of ['甲聽過的', '給甲的建議', '給甲的另一個']) assert.ok(all(p).includes(w), w);
  assert.ok(words.length > 4);
  const [q] = await FILLED['取名填到一半'](); assert.ok(all(q).includes('甲取的名字') && all(q).includes('甲的外觀'));
});

test('the same player again: what is theirs is given back, all of it, and what a guest did meanwhile stays the guest’s', async () => {
  const [p] = await FILLED['寫到一半，點過建議，上一段回答還在，另一位有草稿']();
  p.api.signOut(); await look(p);
  assert.equal(text(p, 'foot'), PUT_AWAY);                       // why the input is empty
  assert.ok(!p.$('foot').querySelector('button'));
  p.api.signIn('p_a'); await look(p);
  assert.equal(input(p).value, '給甲的建議');
  assert.equal(text(p, 'foot'), '還原');                          // (and nothing any more of the sign-in)
  p.$('foot').querySelector('button').click(); assert.equal(input(p).value, '甲寫到一半的');
  assert.equal(p.shell.book.draft('鐵匠').text, '甲給鐵匠的');
  const [q] = await FILLED['開著選單，有待讀的回答和提示']();
  q.api.signOut(); await look(q); assert.equal(q.shell.talk.about('守門人'), null);
  q.api.signIn('p_a'); await look(q); assert.equal(q.shell.talk.about('守門人'), 'owed');
  const [r] = await FILLED['取名填到一半']();
  r.api.signOut(); await look(r); Object.assign(r.api.signIn('p_a'), {}); await look(r); main(r).click(); await pass();
  assert.deepEqual([r.$('name').value, r.$('looks').value], ['甲取的名字', '甲的外觀']);
});

test('a sign-in that ends again before it is known whose it is: what was put away is still the first one’s, and as old as it was', async () => {
  let now = 5000000;
  const p = await talking({ scenes: HERE, player: { wall: () => now, bridge: { now: () => now } } });
  await p.press('talk', '離開'); await meet(p); await say(p, '甲問過的'); await p.press('talk', '離開'); await answer(p, [line('甲還沒聽的')]);
  await meet(p, 'smith'); input(p).write('甲給鐵匠的'); await p.press('talk', '離開');
  p.api.signOut(); await look(p);
  now += 10 * 60000; await meet(p, 'smith'); input(p).write('訪客的');
  p.api.signIn('p_a'); p.api.rule('GET /me', { before: [401, 'unauthenticated'] }); await look(p);
  none(p, ['甲問過的', '甲還沒聽的', '甲給鐵匠的'], '又斷了');
  p.window.dispatchEvent(event('pagehide'));
  assert.equal(JSON.parse(p.window.sessionStorage.getItem(KEY)).at, 5000000);
  p.api.signIn('p_a'); await look(p);
  assert.equal(p.shell.talk.about('守門人'), 'owed');
  assert.equal(p.shell.book.draft('鐵匠').text, '訪客的');
});

test('they were waited for when the sign-in ended: the scene is told that nobody thinks any more', async () => {
  const p = await talking({ scenes: HERE }); await say(p, '在嗎');
  assert.deepEqual(p.sceneSaid('thinking').at(-1).slice(0, 2), ['guard', true]);
  p.api.signOut(); await look(p);
  assert.deepEqual(p.sceneSaid('thinking').at(-1).slice(0, 2), ['guard', false]);
  const n = p.sceneSaid('thinking').length; p.beat(); await pass(); assert.equal(p.sceneSaid('thinking').length, n);
});

test('a draft was put away: that is said once, in the talk or at the top, and not where there was none', async () => {
  const p = await talking({ scenes: HERE }); p.api.signOut(); await look(p);
  assert.doesNotMatch(all(p) + p.told.join(), new RegExp(PUT_AWAY));
  const q = await talking({ scenes: HERE }); input(q).write('甲的'); q.api.signOut(); await look(q);
  assert.equal(text(q, 'foot'), PUT_AWAY); assert.equal(q.told.filter((x) => x === PUT_AWAY).length, 0);
  input(q).write('我'); assert.equal(text(q, 'foot'), '');         // somebody writes on
});

// ───────────────────────────────── the scene and the door

test('somebody else signs in while the scene loads: the wish to come in was the first one’s, and the door works for the second', async () => {
  for (const early of [true, false]) {
    const p = await open({ supports: { progress: true }, scenes: HERE });
    p.link.progress(0.4); await pass(); await p.press('door', '進場');
    assert.equal(main(p).textContent, '載入後自動進場');
    p.api.signOut(); await look(p); p.api.signIn('p_b'); await look(p);
    p.load(); await pass(120);
    if (early) await p.press('door', '進場');
    p.link.progress(1); await pass();
    if (!early) { assert.equal(state(p), 'door'); assert.equal(main(p).textContent, '進場'); await p.press('door', '進場'); }
    assert.equal(state(p), 'walk');
    p.shell.dispose();
  }
});

test('a name is filled in while the scene loads: whatever becomes of the loading, what is there stays, and the cursor', async () => {
  const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { character: false });
  const p = await open({ api, who: null, supports: { progress: true }, stallMs: 45000 });
  const stall = async () => { for (const [ms, go] of p.held.splice(0)) if (ms === 45000) go(); await pass(); };
  p.link.progress(0.2); await pass();
  await p.press('door', '先逛逛'); await p.press('door', '繼續');   // first one, then the other
  const filled = () => { assert.equal(p.shell.door.view, 'name'); assert.deepEqual([p.$('name').value, p.$('looks').value], ['旅人甲', '紅髮']); };
  assert.match(text(p, 'looks-hint'), /不改變 3D 外觀/); assert.equal(p.$('looks').getAttribute('aria-describedby'), 'looks-hint looks-error');
  p.$('name').write('旅人甲'); p.$('looks').write('紅髮');
  await stall(); filled(); assert.ok(p.document.activeElement === p.$('looks'));
  p.link.failed(); await pass(); filled();
  p.link.progress(0.6); await pass(); filled();
  p.link.progress(1); await pass(); filled(); assert.equal(state(p), 'door');              // it does not open under their hands
  p.iframe.dispatchEvent(event('load')); p.load(); await pass(120); filled();
  main(p).click(); await pass(200); assert.equal(api.player('p_a').name, '旅人甲');
  // where it is drawn anew all the same, it is filled in as it was
  const q = await open({ api: playApi({ ids: true }), who: null }); Object.assign(q.api.signIn('p_c'), { character: false }); await look(q);
  main(q).click(); await pass(); q.$('name').write('旅人丙'); q.shell.door.show({ view: 'front', need: 'name' }); q.shell.door.show({ view: 'name', over: true });
  assert.equal(q.$('name').value, '旅人丙');
  q.$('looks').focus(); q.shell.door.show({ view: 'name', over: false }); assert.ok(q.document.activeElement === q.$('looks'));
});

test('a scene that says nothing of its progress cannot be built: there is a way on, whenever it says so, and one back into it', async () => {
  for (const when of ['before the shell has answered', 'at the door', 'inside']) {
    const p = await open({ kit: false });
    p.load(); if (when.startsWith('before')) p.link.failed(); await pass(120);
    if (when === 'inside') { await p.door(); assert.equal(state(p), 'walk'); }
    if (!when.startsWith('before')) p.link.failed(); await pass();
    assert.deepEqual([p.$('door').hidden, p.$('door').dataset.code], [false, 'failed'], when);
    assert.deepEqual([...p.$('door').querySelectorAll('button'), ...p.$('door').querySelectorAll('a')].map((b) => b.textContent), ['重試', '文字版'], when);
    await p.press('door', '重試'); p.load(); await pass(120);
    if (when !== 'inside') await p.door();
    assert.equal(state(p), 'walk', when);
  }
});

test('said to have failed, and it gets further all the same: that is taken back', async () => {
  const p = await open({ who: null, supports: { progress: true } });
  p.link.progress(0.3); p.link.failed(); await pass(); assert.equal(p.$('door').dataset.code, 'failed');
  p.link.progress(1); await pass(); assert.equal(p.shell.door.view, 'front');
  await p.door(); assert.equal(state(p), 'walk');
});

test('the scene says failed before hello: the shell hears it when hello comes', async () => {
  const p = await open({ who: null, kit: false, scenes: HERE, supports: { progress: true } });
  p.load();
  p.link.failed();                                               // before the shell's hello reached it
  await pass();
  assert.equal(p.$('door').dataset.code, 'failed');
});

test('failed before hello, and it gets further all the same: that is what the shell hears', async () => {
  const p = await open({ who: null, kit: false, scenes: HERE, supports: { progress: true } });
  p.load();
  p.link.failed(); p.link.progress(0.4);
  await pass();
  assert.notEqual(p.$('door').dataset.code, 'failed');
});

test('they leave the talk without having signed in: nothing waits for that any more', async () => {
  let version = 'one';
  const p = await talking({ who: null, scenes: HERE, readList: async () => list({ signInHere: true, url: `http://localhost:8792/${version}/` }) });
  await say(p, '在嗎'); main(p, 'reply').click(); await pass(); await p.press('talk', '離開');
  version = 'two'; p.looked(); await pass(160);
  assert.equal(p.$('door').dataset.code, 'newer');
  await p.press('door', '稍後');
  Object.assign(p.api.signIn('p_a'), { character: false }); await look(p);
  assert.equal(state(p), 'walk');                                // no form over what they look at
});

// ───────────────────────────────── the words, and what became of them

test('the player is back, and the server says what became of the first words: they are in the record once, as it was', async () => {
  for (const known of [true, false]) {
    const p = await talking({ scenes: HERE });
    const lost = p.api.rule('POST /turns', { [known ? 'after' : 'before']: 'network', times: 1 }); void lost;
    p.api.rule('POST /turns', { before: [401, 'unauthenticated'], times: 1 }); p.api.rule('GET /session', { before: [401, 'unauthenticated'], times: 1 });
    await say(p, '甲句'); await look(p);
    assert.equal(p.shell.player.need, 'login');
    if (phase(p) === 'who') { await p.press('talk', '離開'); await meet(p); }
    input(p).write('訪客句');
    if (known) p.api.commit('t_1', '回答。', { passages: [line('甲句的回答')] });
    p.api.signIn('p_a'); await look(p); await pass(200);
    await p.press('talk', '回看');
    const log = text(p, 'log');
    assert.equal(log.split('甲句').length - 1 - (known ? 1 : 0), 1, log);
    if (known) { assert.match(log, /甲句的回答/); assert.doesNotMatch(log, /不確定|送達未確認|重送/); }
    else {
      assert.ok(log.includes(t('turn.uncertain')), log);          // its id is still there: said again it is the same
      await p.press('log', '回到對話'); p.shell.bridge.holds = () => false; await p.press('talk', '回看');
      assert.ok(!text(p, 'log').includes(t('turn.uncertain')) && text(p, 'log').includes(t('turn.uncertain.bare')));
    }
    p.shell.dispose();
  }
});

test('that nothing is done twice is said only where it is so', () => {
  const failed = { error: { code: 'network' }, uncertain: true };
  assert.equal(describeDelivery('failed', { ...failed, again: true }), t('turn.uncertain'));
  assert.equal(describeDelivery('failed', { ...failed, again: false }), t('turn.uncertain.bare'));
  assert.ok(t('turn.uncertain').startsWith(t('turn.uncertain.bare')));
});

// ───────────────────────────────── leaving the page

test('the page goes, sooner than it was to: with what is written now; and it does not go after all: everything is as before', async () => {
  const p = await open({ who: null, scenes: HERE, popup: false, slow: true });
  await p.press('door', '先逛逛'); await p.wake(); p.slow = true; await meet(p);
  input(p).write('舊的'); input(p).key('Enter'); await pass(); main(p, 'reply').click(); await pass();
  await p.press('reply', '離開'); await meet(p); input(p).write('改過的');
  p.window.dispatchEvent(event('pagehide'));
  assert.ok(p.window.sessionStorage.getItem(KEY).includes('改過的'));
  p.api.signIn('p_a'); await look(p);                            // somebody is here now: it does not go to the sign-in
  for (const [ms, go] of p.held.splice(0)) if (ms === 1200) go(); await pass();
  assert.equal(p.went.length, 0);
  assert.equal(p.window.sessionStorage.getItem(KEY), null);      // nor is it kept for a next page
});

test('kept no longer, and for nobody else, than is said: an account that is no member, a character that was taken away', async () => {
  let now = 5000000;
  const more = { scenes: HERE, player: { wall: () => now, bridge: { now: () => now } } };
  const p = await talking(more); input(p).write('甲的話');
  p.api.player('p_a').banned = true; await look(p);
  for (let i = 0; i < 3; i += 1) { now += 5 * 60000; await look(p); p.window.dispatchEvent(event('pagehide')); }
  assert.equal(JSON.parse(p.window.sessionStorage.getItem(KEY)).at, 5000000);
  const q = await talking(more);
  q.api.reset('p_a', { again: false }); await look(q); q.load(); await pass(120); await q.door(); await meet(q);
  input(q).write('沒有角色時寫的'); q.window.dispatchEvent(event('pagehide'));
  assert.doesNotMatch(q.window.sessionStorage.getItem(KEY) ?? '', /"turns":null.*沒有角色時寫的/);
});

// ───────────────────────────────── the scene is against us

test('what is opened for the sign-in is a window, not a frame of the scene that has its name', async () => {
  const names = [];
  const { createSignIn } = await import('../src/sign-in.js');
  const press = (make) => { const went = []; const over = new AbortController(); let w; globalThis.window = { location: { href: 'http://x/' } };
    try { const s = createSignIn({ signal: over.signal, url: () => '/login', urlHere: () => '/here', back() {}, go: (to) => went.push(to), channel: () => ({ close() {} }), open: (_, name) => { names.push(name); w = make(); return w; } }); return [s.press(), went, w?.location?.href]; } finally { delete globalThis.window; over.abort(); } };
  const page = {};
  assert.deepEqual(press(() => ({ top: page, location: { href: '' }, focus() {} })), ['here', ['/here'], '']);
  assert.deepEqual(press(() => { const w = { location: { href: '' }, focus() {} }; w.top = w; return w; }), ['window', [], 'http://x/login']);
  assert.equal(new Set(names).size, names.length);               // and nobody knows it beforehand
  assert.ok(names.every((n) => n.length > 24));
});

test('a wait that the scene opens again: a second press right after is not for „cancel“', async () => {
  let at = 0;
  const p = await open({ now: () => at, freshMs: 500 });
  at = 1000; await p.door(); await meet(p); at = 2000; await say(p, '在嗎'); await p.press('talk', '離開');
  at = 5000; await meet(p); assert.equal(phase(p), 'wait');
  at = 5100; p.$('foot').querySelector('button').click(); await pass(100); assert.equal(p.api.count('DELETE /turns/'), 0);
  at = 5600; p.$('foot').querySelector('button').click(); await pass(100); assert.equal(p.api.count('DELETE /turns/'), 1);
});

// ───────────────────────────────── the same one, out and in again

test('pressed to come in, and the scene is there before it is known again who they are: the door opens', async () => {
  const p = await open({ supports: { progress: true }, scenes: HERE });
  p.link.progress(0.4); await pass(); await p.press('door', '進場');
  p.api.signOut(); await look(p); p.link.progress(1); await pass();
  assert.equal(state(p), 'door');
  p.api.signIn('p_a'); await look(p);
  assert.equal(state(p), 'walk');
});

test('words from a turn that came to nothing, written on since: they are words of their own, and stay whatever becomes of that turn', async () => {
  const p = await talking({ scenes: HERE });
  await say(p, '甲的原句'); p.api.void('t_1', 'internal'); p.api.streams.at(-1).now(); await pass(120);
  input(p).write('甲改過的句子');
  p.api.signOut(); await look(p); input(p).write('訪客句');
  p.api.signIn('p_a'); await look(p);
  p.api.commit('t_1', '回答。', { passages: [line('原句的回答')] }); await look(p); await pass(200);
  await p.press('talk', '回看');
  assert.match(text(p, 'log'), /甲改過的句子/); assert.match(text(p, 'log'), /原句的回答/);
  assert.doesNotMatch(text(p, 'log'), /不確定|送達未確認/);                 // nobody has sent them
  p.window.dispatchEvent(event('pagehide'));
  assert.match(p.window.sessionStorage.getItem(KEY), /甲改過的句子/);
});

test('the record is open when the server says what became of a turn: it says so there, and the reader is where they were', async () => {
  const p = await talking({ scenes: HERE });
  p.api.rule('POST /turns', { after: 'network', times: 1 }); p.api.rule('POST /turns', { before: [401, 'unauthenticated'], times: 1 }); p.api.rule('GET /session', { before: [401, 'unauthenticated'], times: 1 });
  await say(p, '甲句'); await look(p);
  if (phase(p) === 'who') { await p.press('talk', '離開'); await meet(p); }
  input(p).write('訪客句');
  const late = p.api.rule(/^GET \/turns(\?|$)/, { hold: true }); const me = p.api.rule('GET /me', { hold: true });
  p.api.signIn('p_a'); p.shell.bridge.connect(); await pass(80); me.release(); await pass(80);
  if (phase(p) === 'compose') await p.press('talk', '回看');
  const before = text(p, 'log'); const all = p.$('log').querySelector('.all'); all.scrollTop = 7;
  const put = all.replaceChildren.bind(all); all.replaceChildren = (...kids) => { all.scrollTop = 0; put(...kids); };       // (as a browser may)
  p.api.commit('t_1', '回答。', { passages: [line('甲句的回答')] });
  late.release(); await look(p); p.api.streams.at(-1)?.now(); await pass(200);
  assert.ok(before.includes('甲句'), before);
  assert.match(text(p, 'log'), /甲句的回答/);
  assert.doesNotMatch(text(p, 'log'), /重送|不確定|送達未確認/);
  assert.equal(p.$('log').querySelector('.all').scrollTop, 7);
  assert.equal(p.api.turnsOf('p_a').length, 1);
});

test('an answer that was not read to its end is still to be read; one that was is not', async () => {
  const p = await talking({ scenes: HERE, slow: true, talk: { letterMs: 601, fits: (some) => some.length < 2 } });
  await say(p, '甲問過的'); await answer(p, [line('第一頁'), line('第二頁')]);
  assert.equal(phase(p), 'read');
  p.api.signOut(); await look(p); p.api.signIn('p_a'); await look(p);
  assert.equal(phase(p), 'read'); assert.ok(text(p, 'live').includes('第二頁'));
  const q = await talking({ scenes: HERE }); await say(q, '在嗎'); await answer(q, [line('讀完的')]); assert.equal(phase(q), 'compose');
  const spoken = q.spoken.filter(Boolean).length;
  q.api.signOut(); await look(q); q.api.signIn('p_a'); await look(q);
  assert.equal(phase(q), 'compose'); assert.equal(q.shell.talk.about('守門人'), null); assert.equal(q.spoken.filter(Boolean).length, spoken);
});

test('what a suggestion took the place of can be had back only while the suggestion is there', async () => {
  const [p] = await FILLED['寫到一半，點過建議，上一段回答還在，另一位有草稿']();
  p.api.signOut(); await look(p); input(p).write('訪客新寫的');
  p.api.signIn('p_a'); await look(p);
  assert.equal(input(p).value, '訪客新寫的');
  assert.ok(!p.$('foot').querySelector('button'));
  const [q] = await FILLED['寫到一半，點過建議，上一段回答還在，另一位有草稿']();      // one suggestion after another: what they wrote themselves
  await q.press('reply', '給甲的另一個'); q.$('foot').querySelector('button').click(); assert.equal(input(q).value, '甲寫到一半的');
});

test('the answer to the question about the data comes when it is another person’s page: theirs is as it was', async () => {
  const api = playApi({ ids: true }); const q1 = (n) => ({ state: 'unanswered', version: null, current_version: n, question: `問題 ${n}`, notice: `說明 ${n}` });
  api.signIn('p_a').consent = q1(1);
  const p = await open({ api, who: null, scenes: HERE, slow: true }); main(p).click(); await pass(120); await p.wake(); p.slow = true;
  const late = api.rule('PUT /me/consent', { hold: true, after: [500, 'internal'] });
  p.$('btn-consent-agree').click(); await pass();
  api.signIn('p_b').consent = q1(2); await look(p); p.load(); await pass(120); main(p).click(); await pass(120);
  assert.match(text(p, 'consent-question'), /問題 2/); assert.ok(p.$('btn-consent-agree').disabled);
  late.release(); await pass(200);
  assert.equal(text(p, 'consent-error'), ''); assert.ok(p.$('btn-consent-agree').disabled, '還沒到可以按的時候');
});

test('a step is filled in, the scene has failed meanwhile, and they rather look around: that is said now', async () => {
  const api = playApi({ ids: true }); Object.assign(api.signIn('p_a'), { character: false });
  const p = await open({ api, who: null, supports: { progress: true } });
  p.link.progress(0.2); await pass(); await p.press('door', '繼續'); p.link.failed(); await pass();
  assert.equal(p.shell.door.view, 'name');
  await p.press('door', '先逛逛');
  assert.equal(p.$('door').dataset.code, 'failed');
});

test('all of it in a row, by one and the same player: nothing is lost, nothing is sent twice', async () => {
  const p = await open({ supports: { progress: true }, scenes: HERE, slow: true, talk: { letterMs: 601, fits: (some) => some.length < 2 } });
  const back = async () => { p.api.signIn('p_a'); await look(p); };
  // pressed to come in while it loads; out, the scene is there, in again
  p.link.progress(0.4); await pass(); await p.press('door', '進場');
  p.api.signOut(); await look(p); p.link.progress(1); await pass(); await back();
  await p.wake(); p.slow = true; assert.equal(state(p), 'walk');
  // one sentence came to nothing, and is written on; another one is answered, and half read
  await meet(p, 'smith'); await say(p, '給鐵匠的原句'); p.api.void('t_1', 'internal'); p.api.streams.at(-1).now(); await pass(120);
  assert.equal(input(p).value, ''); input(p).write('給鐵匠改過的'); await p.press('talk', '離開');
  await meet(p); await say(p, '問守門人的'); await answer(p, [line('第一頁'), line('第二頁')]);
  assert.equal(phase(p), 'read'); assert.equal(text(p, 'line').includes('第二頁'), false);
  // out; somebody writes; the same one is back, and the first sentence turns out to have counted
  p.api.signOut(); await look(p); none(p, ['給鐵匠的原句', '給鐵匠改過的', '問守門人的', '第一頁', '第二頁'], '登入失效');
  await p.press('talk', '離開'); await meet(p, 'smith'); assert.equal(input(p).value, ''); input(p).write('訪客寫的一句'); await p.press('talk', '離開');
  await back(); await menu(p); p.$('menu').querySelectorAll('.item').find((b) => b.textContent.startsWith('對話紀錄')).click(); await pass();
  p.api.commit('t_1', '回答。', { passages: [line('原句後來的回答')] }); await look(p); await pass(200);
  for (const w of ['給鐵匠改過的', '原句後來的回答']) assert.ok(text(p, 'log').includes(w), w);      // (it was open all the while)
  await p.press('log', '關閉');
  assert.equal(p.shell.book.draft('鐵匠').text, '訪客寫的一句');
  await meet(p); assert.equal(phase(p), 'read');
  assert.ok(text(p, 'live').includes('第一頁') && text(p, 'live').includes('第二頁'));
  assert.deepEqual(p.api.turnsOf('p_a').map((x) => x.action), ['我對鐵匠說：「給鐵匠的原句」', '我對守門人說：「問守門人的」']);
  assert.equal(p.api.posts().length, 2);
});

test('a suggestion, and then the other kind: what they wrote themselves can still be had back, as it was', async () => {
  const [p] = await FILLED['寫到一半，點過建議，上一段回答還在，另一位有草稿']();
  assert.equal(p.shell.book.draft('守門人').mode, 'act');
  p.$('reply').querySelector('.kind').click(); assert.equal(p.shell.book.draft('守門人').mode, 'talk');
  assert.match(text(p, 'foot'), /還原$/);
  p.$('foot').querySelector('button').click();
  assert.deepEqual([input(p).value, p.shell.book.draft('守門人').mode], ['甲寫到一半的', 'talk']);
});

test('the record is open, with nothing in it, when the same player is back: what comes back is shown there at once', async () => {
  const p = await talking({ scenes: HERE });
  input(p).write('甲的草稿'); p.api.signOut(); await look(p);
  input(p).write('訪客句'); await p.press('talk', '離開');
  await menu(p); p.$('menu').querySelectorAll('.item').find((b) => b.textContent.startsWith('對話紀錄')).click(); await pass();
  assert.match(text(p, 'log'), /只記打字對話/);
  p.api.signIn('p_a'); await look(p);
  assert.match(text(p, 'log'), /甲的草稿/); assert.doesNotMatch(text(p, 'log'), /只記打字對話/);
});

test('one answer is half read, and another of the same person has come meanwhile: both are there for the same player again', async () => {
  const p = await talking({ scenes: HERE, slow: true, talk: { letterMs: 601, fits: (some) => some.length < 2 } });
  await say(p, '甲的第一句'); p.api.void('t_1', 'internal'); p.api.streams.at(-1).now(); await pass(120);
  await say(p, '甲的第二句'); await answer(p, [line('第二句的回答'), line('回答的下一頁')]);
  assert.equal(phase(p), 'read');
  p.api.commit('t_1', '回答。', { passages: [line('第一句後來的回答')] }); await look(p); await pass(200);
  assert.equal(phase(p), 'read'); assert.ok(!text(p, 'live').includes('第一句後來的回答'));
  p.api.signOut(); await look(p); p.api.signIn('p_a'); await look(p);
  assert.equal(phase(p), 'read');
  for (const w of ['第二句的回答', '回答的下一頁', '第一句後來的回答']) assert.ok(text(p, 'live').includes(w), w);
});

test('pagehide during logout never keeps a pending send as guest writing', async () => {
  const p = await talking({ scenes: HERE });
  const pending = p.api.rule('POST /turns', { hold: true });
  await say(p, '甲送出中的話');
  assert.equal(pending.held.length, 1);
  p.shell.bridge.on('state', ({ status }) => { if (status === 'login') p.window.dispatchEvent(event('pagehide')); });
  await p.shell.bridge.logout();
  pending.release();
  assert.doesNotMatch(p.window.sessionStorage.getItem(KEY) ?? '', /甲送出中的話/);
});
