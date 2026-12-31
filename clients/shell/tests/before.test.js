// What the page before this one kept from happening and nothing asked for here any more, asked for again. (Which test of then
// is which one now is in the report of that change.)
import { test } from 'node:test';
import assert from 'node:assert/strict';
import vm from 'node:vm';
import { originLocks, playApi } from '../../web/tests/play-api.js';
import { event } from '../../web/tests/mini-dom.js';
import { t } from '../../web/src/strings.js';
import { KIT, SHELL, input, list, lose, meet, open, pass, read, say, steal } from './page.js';

const HERE = list({ signInHere: true });
const text = (p, id) => p.$(id).textContent;
const phase = (p) => p.shell.talk.phase;
const state = (p) => p.document.body.dataset.state;
const body = (p) => p.document.body.textContent + p.document.querySelectorAll('input').map((i) => i.value).join('|');
const main = (p, id = 'door') => p.$(id).querySelector('.main');
const line = (said) => ({ kind: 'line', name: '守門人', text: said });
const inside = async (options) => { const p = await open(options); await p.door(); return p; };
const talking = async (options) => { const p = await inside(options); await meet(p); return p; };
const look = async (p) => { p.shell.bridge.connect(); await pass(160); };
const answer = async (p, parts = [line('門還開著。')]) => { const s = p.api.streams.at(-1); p.api.commit(s.turnId, parts.map((x) => x.text).join(''), { passages: parts }); s.now(); await pass(160); };
const ask = (n = 1) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: `說明 ${n}` });
const later = () => { let at = 0; return () => { at += 5000; return at; }; };           // (each look at the clock is long after the last one)

// ───────────────────────────────── the kit scenes copy

test('a page in the shell\'s frame has storage of its own while it is open; elsewhere nothing changes', () => {
  const run = (window) => { vm.runInContext(read('../kit/scene-storage.js'), vm.createContext({ window, navigator: window.navigator ??= {}, JSON, Map, Object, String, Promise })); return window; };
  const denied = (name) => Object.defineProperty({ name }, 'localStorage', { get() { throw new Error('SecurityError'); }, configurable: true });
  const w = run(denied(''));
  w.localStorage.setItem('a', 1); w.localStorage.setItem('b', '二'); w.sessionStorage.setItem('a', 'x'); w.localStorage.removeItem('b');
  assert.deepEqual([w.localStorage.getItem('a'), w.localStorage.getItem('b'), w.localStorage.length, w.localStorage.key(0), w.sessionStorage.getItem('a')], ['1', null, 1, 'a', 'x']);
  const next = run(denied(w.name));                             // another page of the scene
  assert.deepEqual([next.localStorage.getItem('a'), next.sessionStorage.getItem('a')], ['1', 'x']);
  next.localStorage.clear();
  assert.equal(run(denied(next.name)).localStorage.length, 0);
  assert.equal(run(denied('scene-storage:{broken')).localStorage.length, 0);
  for (const bad of [null, 1, 'x', [], { localStorage: ['x'], sessionStorage: 'x' }]) {
    const page = run(denied('scene-storage:' + JSON.stringify(bad)));
    assert.equal(page.localStorage.length + page.sessionStorage.length, 0);
    page.localStorage.setItem('a', 'b');
    assert.equal(run(denied(page.name)).localStorage.getItem('a'), 'b');
  }
  const own = { getItem: () => 'kept' };
  const alone = run({ name: 'mine', localStorage: own });
  assert.ok(alone.localStorage === own);
  assert.equal(alone.name, 'mine');
});

test('and locks among its own callers: one after another, readers together, none when it is taken, given up when asked to', async () => {
  const w = { name: '', navigator: {} };
  Object.defineProperty(w, 'localStorage', { get() { throw new Error('SecurityError'); }, configurable: true });
  vm.runInContext(read('../kit/scene-storage.js'), vm.createContext({ window: w, navigator: w.navigator, JSON, Map, Object, String, Promise }));
  const { locks } = w.navigator;
  const did = [];
  const slow = (name, n = 2) => async (lock) => { did.push(`${name} in ${lock.mode}`); for (let i = 0; i < n; i += 1) await null; did.push(`${name} out`); return name; };
  assert.deepEqual(await Promise.all([locks.request('a', slow('1', 9)), locks.request('a', {}, slow('2')), locks.request('b', slow('other'))]), ['1', '2', 'other']);
  assert.ok(did.indexOf('1 out') < did.indexOf('2 in exclusive'));
  assert.ok(did.indexOf('other in exclusive') < did.indexOf('1 out'));
  did.length = 0;
  const readers = ['r1', 'r2'].map((r) => locks.request('a', { mode: 'shared' }, slow(r, 5)));
  const writer = locks.request('a', slow('w'));
  await Promise.all([...readers, writer]);
  assert.deepEqual(did, ['r1 in shared', 'r2 in shared', 'r1 out', 'r2 out', 'w in exclusive', 'w out']);
  let free;
  const holding = locks.request('a', () => new Promise((go) => { free = go; }));
  await null; await null;
  assert.equal(await locks.request('a', { ifAvailable: true }, (lock) => lock), null);
  const giveUp = new AbortController();
  const waiting = locks.request('a', { signal: giveUp.signal }, () => 'never');
  giveUp.abort(new Error('no longer'));
  await assert.rejects(waiting, /no longer/);
  free('done');
  assert.equal(await holding, 'done');

  // A queued writer blocks new readers only until it gives up, even while the first reader holds the lock.
  const first = locks.request('a', { mode: 'shared' }, () => new Promise((go) => { free = go; }));
  const abort = new AbortController();
  const queued = locks.request('a', { signal: abort.signal }, () => 'never');
  const cancelled = locks.request('a', { mode: 'shared', signal: abort.signal }, () => 'never');
  let entered = false;
  const second = locks.request('a', { mode: 'shared' }, () => { entered = true; });
  await null; await null;
  assert.equal(entered, false);
  abort.abort();
  await assert.rejects(queued, { name: 'AbortError' });
  await assert.rejects(cancelled, { name: 'AbortError' });
  assert.equal(entered, true);
  free(); await Promise.all([first, second]);

  await assert.rejects(locks.request('a', () => { throw new Error('mine'); }), /mine/);
  assert.equal(await locks.request('a', () => 'again'), 'again');      // a failure lets go
});

test('opened by itself, a scene has no shell: connectShell is null and nothing is posted', () => {
  for (const [search, framed] of [['', true], ['?shell=https%3A%2F%2Fplay.example', false], ['?shell=nonsense', true], ['?shell=null', true]]) {
    const posted = [];
    const w = { addEventListener() { posted.push('listens'); } };
    w.parent = framed ? { postMessage: (m) => posted.push(m) } : w;
    const context = vm.createContext({ window: w, location: { search }, URL, URLSearchParams, document: {} });
    vm.runInContext(`${KIT.replace('export function', 'function')}; globalThis.link = connectShell({ npcs: ['guard'] })`, context);
    assert.equal(context.link, null);
    assert.deepEqual(posted, []);
  }
});

test('what a scene says before the shell has answered is said once it has: also that it cannot be built', async () => {
  for (const [name, says, heard] of [
    ['failed at once', (l) => l.failed(), [{ type: 'failed' }]],
    ['failed on the way', (l) => { l.progress(0.4); l.failed(); }, [{ type: 'progress', done: 0.4 }, { type: 'failed' }]],
    ['got further all the same', (l) => { l.progress(0.4); l.failed(); l.progress(1); }, [{ type: 'progress', done: 1 }]],
    ['no failure', (l) => l.progress(0.4), [{ type: 'progress', done: 0.4 }]]]) {
    const on = {}, w = { addEventListener: (type, fn) => { on[type] = fn; }, parent: { postMessage() {} } };
    const context = vm.createContext({ window: w, location: { search: `?shell=${encodeURIComponent(SHELL)}` }, URL, URLSearchParams, document: { createElement: () => ({ getContext: () => ({ getExtension: () => null }) }) } });
    vm.runInContext(`${KIT.replace('export function', 'function')}; globalThis.link = connectShell({ progress: true })`, context);
    says(context.link);
    const { port1, port2 } = new MessageChannel(), got = [];
    port1.onmessage = (e) => got.push(e.data);
    on.message({ source: w.parent, origin: SHELL, data: { seed: 'shell', type: 'hello', version: 1 }, ports: [port2] });
    await pass();
    port1.close();
    assert.deepEqual(got, heard, name);
  }
});

test('the kit answers to the shell alone: a hello from another window or origin changes nothing', async () => {
  const p = await inside();
  for (const from of [{ origin: 'https://evil.example', source: p.parent }, { origin: SHELL, source: {} }]) {
    const { port1, port2 } = new MessageChannel();
    p.ports.push(port1, port2);
    const got = [];
    port1.onmessage = (e) => got.push(e.data);
    p.on('message', { ...from, data: { seed: 'shell', type: 'hello', version: 1 }, ports: [port2] });
    await meet(p);
    assert.deepEqual(got, []);
    assert.equal(state(p), 'talk');                              // it still speaks to the shell
    await p.press('talk', '離開');
  }
});

test('the kit says a thing once, however often it is told; and all that is so again to a shell that is there anew', async () => {
  const p = await inside({ supports: { progress: true } , who: null });
  const port = p.ports.at(-1); const got = []; const post = port.postMessage.bind(port); port.postMessage = (m) => { got.push(m); post(m); };
  for (let i = 0; i < 50; i += 1) { p.link.near('guard'); p.link.busy(true); p.link.carries(true); p.link.progress(1); }
  assert.deepEqual(got.map((m) => m.type), ['near', 'busy', 'carries', 'progress']);
  p.link.near('nobody'); p.link.near(null); assert.equal(JSON.stringify(got.slice(4)), '[{"type":"near","npc":null}]');
  p.link.near('smith');
  const { port1, port2 } = new MessageChannel(); p.ports.push(port1, port2); const heard = []; port1.onmessage = (e) => heard.push(e.data.type);
  p.on('message', { origin: SHELL, source: p.parent, data: { seed: 'shell', type: 'hello', version: 1 }, ports: [port2] }); await pass();
  assert.deepEqual(heard.sort(), ['busy', 'carries', 'near', 'progress']);
});

test('the talk key pressed again near somebody may be for a door: no talk comes of the one met before', async () => {
  const p = await inside();
  p.link.near('guard'); await pass();
  p.on('keydown', { code: 'KeyE', key: 'e' });
  p.link.meet('guard'); await pass(); await p.press('talk', '離開');
  p.on('keydown', { code: 'KeyE', key: 'e' });                   // anew, and the scene does something else with it
  p.on('keyup', { code: 'KeyE' }); await pass();
  assert.equal(state(p), 'walk');
});

// ───────────────────────────────── the frame

test('a page of the frame that is no scene is said to be one, and the scene can be loaded again; the frame that was replaced says nothing', async () => {
  const p = await open({ who: null });
  p.iframe.dispatchEvent(event('load')); await pass();           // (the page that spoke while it loaded)
  p.iframe.dispatchEvent(event('load')); await pass();           // and another one, that does not
  const lost = async () => { for (const [ms, go] of p.held.splice(0)) if (ms === 9998) go(); await pass(); };
  await lost();
  assert.equal(p.$('door').dataset.code, 'lost');
  main(p).click(); await pass(); p.load(); await pass(120);
  assert.equal(p.shell.door.view, 'front');
  const first = p.iframe;
  p.api.signIn('p_a'); await look(p); p.api.signIn('p_b'); await look(p);
  assert.ok(p.iframe !== first);
  p.load(); await pass(120);
  first.dispatchEvent(event('load')); p.iframe.dispatchEvent(event('load')); await lost();
  assert.equal(p.shell.door.view, 'front');
});

// ───────────────────────────────── the keyboard: README, "鍵盤在誰手上", each table row by row

const section = read('../README.md').split('## 鍵盤在誰手上')[1].split('\n## ')[0];
const [holders, keys, tries] = section.split('\n\n').filter((x) => x.startsWith('|')).map((x) => x.split('\n').slice(2).map((row) => row.slice(1, -1).split(' | ').map((c) => c.trim().replace(/^\| | \|$/g, ''))));
const menu = async (p) => { p.$('btn-menu').click(); await pass(); };
const ours = (p, what) => { assert.equal(p.shell.keys.holder, 'ours', what); assert.ok(p.iframe.inert, what); };
const theirs = (p, what) => { assert.equal(p.shell.keys.holder, 'scene', what); assert.ok(!p.iframe.inert, what); };

const OPEN = {
  進門: () => open({ now: later() }), 對話: () => talking({ now: later() }), 回看: async () => { const p = await talking({ now: later() }); await p.press('talk', '回看'); return p; },
  選單: async () => { const p = await inside({ now: later() }); await menu(p); return p; },
  資料使用: async () => { const api = playApi({ ids: true }); api.signIn('p_a').consent = { ...ask(), state: 'declined', version: 1 }; const p = await inside({ api, who: null, now: later() }); await menu(p); await p.press('menu', '設定'); await p.press('menu', '資料使用'); await pass(); assert.ok(p.$('consent-dialog').open); return p; },
};
test('the first table: whose the keyboard is', async () => {
  assert.deepEqual(holders.map(([what]) => what), [`${Object.keys(OPEN).join('、')}，任何一樣`, '都沒有', '都沒有，玩家按了疊在畫面上的選單鈕、對話鈕或提示']);
  for (const [name, get] of Object.entries(OPEN)) {
    const p = await get(); ours(p, name);
    if (name !== '進門') assert.deepEqual(p.sceneSaid('pause').at(-1), [name === '資料使用'], name);
    p.document.activeElement.blur(); ours(p, name);              // wherever the focus is
    steal(p); await pass(); ours(p, `${name}: taken back`); assert.ok(p.document.activeElement !== p.iframe, name);
    steal(p); await pass(); assert.equal(p.$('door').dataset.code, 'grab', name);
    p.shell.dispose();
  }
  const p = await inside(); theirs(p, 'walking');
  for (const id of ['btn-menu', 'cue', 'toast']) for (const over of ['pointerup', 'pointercancel', 'contextmenu']) {
    p.$(id).dispatchEvent(event('pointerdown')); ours(p, id); p.document.dispatchEvent(event(over)); await pass(); theirs(p, `${id} ${over}`);
  }
});

/** Row and column of the second table → what is done, and how it has to be then. */
const KEY = { Enter: 'Enter', 空白鍵: ' ', Esc: 'Escape', F6: 'F6' };
const AT = {
  走路: async () => { const p = await inside(); p.link.near('guard'); await pass(); return p; },
  開口: async () => { const p = await talking(); input(p).write('在嗎'); return p; },
  讀回答: async () => { const p = await talking({ talk: { letterMs: 1e6, fits: (some) => some.length < 2 } }); await say(p, '在嗎'); await answer(p, [line('第一頁'), line('第二頁')]); assert.equal(phase(p), 'read'); return p; },
  等待: async () => { const p = await talking(); await say(p, '在嗎'); assert.equal(phase(p), 'wait'); return p; },
};
const shown = (p) => p.$('line').querySelectorAll('.in').length;
const EFFECT = {
  '場景說 `meet`，外殼打開對話': (p) => assert.equal(state(p), 'talk'),
  場景的: (p, was) => { theirs(p); assert.equal(p.document.body.dataset.state, was.state); },
  打字: (p, was) => { assert.equal(phase(p), 'compose'); assert.equal(p.api.posts().length, was.posts); assert.ok(p.document.activeElement === input(p)); },
  無: (p, was) => { assert.deepEqual([phase(p), text(p, 'line'), p.api.posts().length], [was.phase, was.line, was.posts]); },
  送出: (p, was) => assert.equal(p.api.posts().length, was.posts + 1),
  '還在顯示就先顯示完，再按才翻頁': async (p, was, press) => { assert.equal(text(p, 'line'), was.line); assert.ok(shown(p) > was.shown); await press(); assert.notEqual(text(p, 'line'), was.line); },
  離開: (p) => assert.equal(state(p), 'walk'),
  '離開，問題留著': (p) => { assert.equal(state(p), 'walk'); assert.equal(p.api.count('DELETE /turns/'), 0); assert.equal(p.shell.talk.about('守門人'), 'thinking'); },
  到選單鈕: (p) => assert.ok(p.document.activeElement === p.$('btn-menu')),
  '到「回看」': (p) => assert.ok(p.document.activeElement === p.$('btn-log')),
};
test('the second table: what each key does', async () => {
  assert.deepEqual(keys.map(([key]) => key), ['對話鍵', ...Object.keys(KEY)]);
  for (const [key, ...cells] of keys) for (const [i, name] of ['走路', '開口', '讀回答', '等待'].entries()) {
    let does = cells[i]; if (does === '同左') does = cells.slice(0, i).findLast((c) => c !== '同左'); if (does === '同 Enter') does = keys.find(([k]) => k === 'Enter')[i + 1];
    assert.ok(EFFECT[does], `nobody does here: ${key} ${name}: ${does}`);
    const p = await AT[name]();
    const press = async () => {
      const k = key === '對話鍵' ? 'e' : KEY[key];
      if (name === '走路') { p.on('keydown', { key: k, code: key === '對話鍵' ? 'KeyE' : k, preventDefault() {}, stopImmediatePropagation() {} }); if (key === '對話鍵') { p.link.meet('guard'); p.on('keyup', { code: 'KeyE' }); } } else p.document.activeElement.key(k);
      await pass(100);
    };
    const was = { state: state(p), phase: phase(p), line: text(p, 'line'), posts: p.api.posts().length, shown: shown(p) };
    await press();
    try { await EFFECT[does](p, was, press); } catch (err) { throw new Error(`${key}／${name}：${does}: ${err.message.slice(0, 200)}`); }
    p.shell.dispose();
  }
});

test('the third table: what the scene does while it is ours', async () => {
  assert.deepEqual(tries.map(([what, comes]) => [what, comes.slice(0, 4)]), [['送 `meet`、`out`', '沒有作用'], ['送 `near`、`busy`、`carries`，或重新握手', '記下來，'], ['用程式搶焦點（`window.focus()`）', '瀏覽器擋']]);
  const p = await talking(); input(p).write('在嗎');
  const same = () => { ours(p); assert.deepEqual([text(p, 'who'), input(p).value], ['守門人', '在嗎']); assert.ok(p.document.activeElement === input(p)); };
  const send = (m) => { p.ports.at(-1).postMessage(m); return pass(); };
  await send({ type: 'meet', npc: 'smith', held: false }); same(); await send({ type: 'out' }); same();
  await send({ type: 'near', npc: 'smith' }); await send({ type: 'carries', on: true }); same();
  p.load(); await pass(120); same(); await send({ type: 'near', npc: 'smith' }); await send({ type: 'carries', on: true });
  await p.press('talk', '離開');
  assert.match(text(p, 'cue'), /鐵匠/);
});

test('taken in ways the page is not told of: found at the next look; taken while words are sent or an answer is read, too; an old theft is forgotten', async () => {
  let at = 0;
  const p = await talking({ now: () => at });
  at += 5000; p.iframe.focus(); await pass(); ours(p); p.tick(); await pass();       // no word of the browser: the look twice a second
  assert.ok(p.document.activeElement === input(p));
  at += 700000;                                                   // more than ten minutes
  input(p).write('在嗎'); input(p).key('Enter'); steal(p); await pass(120);
  assert.equal(phase(p), 'wait'); assert.ok(p.iframe.parentNode && p.document.activeElement !== p.iframe);
  at += 700000; await answer(p); steal(p); await pass(); assert.ok(p.iframe.parentNode);
  at += 5000; steal(p); await pass(); assert.ok(!p.iframe.parentNode);
});

test('the focus is put back while the page is still being told that it lost it: the keys would go to the scene all the same; it is done after that', async () => {
  const p = await talking({ now: later() });
  steal(p);
  assert.ok(p.away);                                              // (said by the browser, and still so)
  await pass();
  assert.ok(!p.away && p.document.activeElement === input(p));
});

test('with a finger a theft brings no keyboard up', async () => {
  const p = await talking({ now: later(), touch: true });
  steal(p); await pass();
  assert.ok(p.document.activeElement !== input(p) && p.document.activeElement !== p.iframe);
});

test('Escape held on closes one thing, not what is behind it too', async () => {
  const p = await talking(); await p.press('talk', '回看');
  p.document.activeElement.key('Escape'); await pass();
  for (let i = 0; i < 5; i += 1) { p.document.activeElement.key('Escape', { repeat: true }); await pass(); }
  assert.ok(p.$('log').hidden); assert.equal(state(p), 'talk');
});

// ───────────────────────────────── who plays

test('the same player signed in again elsewhere: what is typed stays and is not sent, and the talk is still open', async () => {
  const p = await talking({ scenes: HERE });
  input(p).write('還沒說的話');
  p.api.signIn('p_a'); await look(p);
  assert.deepEqual([state(p), phase(p), input(p).value, p.api.posts().length], ['talk', 'compose', '還沒說的話', 0]);
  await say(p); assert.equal(p.api.posts().length, 1);
});

test('the character was made anew: nothing of the one before is there, and what was typed was the first one’s', async () => {
  const p = await talking({ scenes: HERE });
  await say(p, '第一句'); await answer(p); input(p).write('草稿');
  const first = p.iframe;
  p.api.reset('p_a'); await look(p); await look(p);
  assert.ok(p.iframe !== first);
  assert.equal(state(p), 'door');
  assert.doesNotMatch(body(p), /第一句|門還開著|草稿/);
  p.load(); await pass(120); await p.door(); await meet(p);
  assert.equal(input(p).value, '');
  await p.press('talk', '回看'); assert.doesNotMatch(text(p, 'log'), /第一句/);
});

test('moving between the scene and the page asks nothing; coming back from another window asks once', async () => {
  const p = await inside();
  const n = () => p.api.count('GET /session'); const before = n();
  for (let i = 0; i < 3; i += 1) { await meet(p); await p.press('talk', '離開'); p.tick(); await pass(); }
  assert.equal(n(), before);
  p.focus = false; p.tick(); await pass(); p.focus = true; p.tick(); p.document.dispatchEvent(event('visibilitychange')); await pass(160);
  assert.equal(n(), before + 1);
});

test('not a member any more: that is said, and nothing of theirs is shown', async () => {
  const p = await talking(); input(p).write('甲的話'); await p.press('talk', '離開');
  p.api.player('p_a').banned = true; await look(p);
  assert.match(p.told.join(), /成員/);
  await meet(p); assert.equal(input(p).value, '');
  input(p).write('在嗎'); input(p).key('Enter'); await pass(100);
  assert.equal(p.shell.door.view, 'not_member');
});

test('kept too long by the time somebody signs in on the page that has it: it is gone, for them as well', async () => {
  let now = 5000000;
  const more = { scenes: HERE, player: { wall: () => now, bridge: { now: () => now } } };
  const p = await talking(more); input(p).write('舊的話'); p.window.dispatchEvent(event('pagehide'));
  const tab = p.window.sessionStorage; p.shell.dispose(); p.api.signOut();
  const q = await open({ ...more, api: p.api, who: null, tab });
  now += 31 * 60000;
  p.api.signIn('p_a'); await look(q); await q.door(); await meet(q);
  assert.equal(input(q).value, '');
});

test('a scene whose sign-in is elsewhere keeps what is written as well when the page goes', async () => {
  const p = await talking(); input(p).write('在嗎'); p.window.dispatchEvent(event('pagehide'));
  const tab = p.window.sessionStorage; p.shell.dispose();
  const q = await inside({ api: p.api, tab }); await meet(q); assert.equal(input(q).value, '在嗎');
});

// ───────────────────────────────── what became of the words

test('a send without an answer: that it is not known is said, and the same words only check the original send', async () => {
  const p = await talking({ scenes: HERE });
  const lost = p.api.rule('POST /turns', { before: 'network', times: 1e6 });
  await say(p, '只說一次'); await pass(200);
  assert.ok(text(p, 'foot').includes(t('turn.uncertain')));
  assert.equal(input(p).value, '');
  lost.stop(); await say(p, '只說一次'); await pass(200);
  assert.equal(p.api.turnsOf('p_a').length, 0);
  assert.equal(new Set(p.api.posts().map((r) => r.body.client_turn_id)).size, 1);
});

test('moved elsewhere while an old turn is looked at: nothing is sent, that is said, and the words stay out of the input', async () => {
  const p = await talking();
  await say(p, '在嗎'); p.api.void('t_1', 'server_restarted'); p.api.streams.at(-1).now(); await pass(120);
  const late = p.api.rule('GET /turns/t_1', { hold: true });
  input(p).key('Enter'); await pass();
  p.api.player('p_a').zone = 'z-2'; p.api.player('p_a').version += 1; await look(p); late.release(); await pass(160);
  assert.equal(p.api.posts().length, 1);
  assert.equal(p.shell.book.draft('守門人').text, '');
  assert.equal(p.shell.book.lines('守門人').at(-1).note.type, 'void');
});

test('other words are written by the time a send comes to nothing: where the first are is said, and they are in the record', async () => {
  const p = await talking({ scenes: HERE });
  p.api.rule('POST /turns', { before: [401, 'unauthenticated'], hold: true });
  await say(p, '第一句'); p.shell.book.write('守門人', { text: '第二句' });
  p.api.releaseAll(); await pass(160);
  assert.match(p.shell.player.left, /回看/);
  p.api.signIn('p_a'); await look(p);
  assert.equal(p.shell.book.draft('守門人').text, '第二句');
  await p.press('talk', '回看'); assert.match(text(p, 'log'), /第一句/);
});

test('a server that does not say who speaks: the whole of it is told, and nobody says it aloud', async () => {
  const p = await talking();
  await say(p, '在嗎'); p.api.commit('t_1', '他抬起頭。守門人：「門還開著。」', { passages: null }); p.api.streams.at(-1).now(); await pass(160);
  assert.match(text(p, 'line'), /他抬起頭。守門人：「門還開著。」/);
  assert.equal(p.spoken.filter(Boolean).length, 0);
});

// ───────────────────────────────── the question about the data

test('another notice by the time an answer arrives: nothing was recorded, and the new one is there to be read', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a').consent = ask(1);
  const p = await open({ api, who: null }); main(p).click(); await pass(120);
  api.player('p_a').consent = ask(2);
  p.$('btn-consent-agree').click(); await pass(200);
  assert.equal(api.player('p_a').consent.state, 'unanswered');
  assert.ok(p.$('consent-dialog').open);
  assert.match(text(p, 'consent-notice'), /說明 2/); assert.notEqual(text(p, 'consent-error'), '');
  p.$('btn-consent-decline').click(); await pass(200);
  assert.equal(api.player('p_a').consent.state, 'declined'); assert.ok(!p.$('consent-dialog').open);
});

test('somebody else signs in while an answer is under way: nothing of it is said to them, and their own question is theirs', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a').consent = ask(1);
  const p = await open({ api, who: null, slow: true }); main(p).click(); await pass(120); await p.wake(); p.slow = true;
  const late = api.rule('PUT /me/consent', { hold: true });
  p.told.length = 0; p.$('btn-consent-agree').click(); await pass();
  api.signIn('p_b').consent = ask(3); await look(p); late.release(); await pass(200);
  assert.doesNotMatch(p.told.join(), new RegExp(`${t('consent.saved.granted')}|${t('consent.saved.declined')}`));
  assert.equal(api.player('p_b').consent.state, 'unanswered');
});

test('the way here without the way there: what it does not do is said', async () => {
  const at = async (direct) => { const api = playApi({ ids: true }); api.signIn('p_a').zone = 'z-2'; if (direct) api.direct.add('z-1'); const p = await open({ api, who: null }); main(p).click(); await pass(); return p.$('door').querySelectorAll('.small').length; };
  assert.equal(await at(true), await at(false) + 1);
  const p = await open({ api: Object.assign(playApi({ ids: true }), {}), who: null }); p.api.signIn('p_a').zone = 'z-2'; for (const z of ['z-1', 'z-2', 'z-3']) p.api.unseen.add(z); p.api.direct.add('z-1');
  p.shell.bridge.connect(); await pass(200); main(p).click(); await pass(); assert.match(p.$('door').textContent, /直達/); assert.equal(p.$('door').querySelectorAll('.small').length, await at(false));          // (somebody new has climbed nothing yet)
});

test('reopening the shell notice cannot let withdrawal overtake an earlier grant', async () => {
  const p = await OPEN.資料使用();
  const late = p.api.rule('PUT /me/consent', { hold: true });
  p.$('btn-consent-agree').click(); await pass();
  p.$('btn-consent-close').click(); await pass(); await menu(p);
  await p.press('menu', '設定'); await p.press('menu', '資料使用'); await pass();
  p.$('btn-consent-decline').click(); await pass();
  const early = p.api.count('PUT /me/consent');
  late.release(); await pass(300);
  assert.equal(early, 1);
  assert.equal(p.api.count('PUT /me/consent'), 2);
  assert.equal(p.api.player('p_a').consent.state, 'declined');
});

test('a second tab using the bridge withdraws after both shell clicks, not between them', async () => {
  const p = await OPEN.資料使用(), locks = originLocks();
  p.window.navigator = { locks };
  const { createBridge } = await import('../../bridge3d/src/bridge.js');
  const other = createBridge({ fetchImpl: p.api.fetch });
  try {
    await other.connect();
    const first = p.api.rule('PUT /me/consent', { hold: true });
    p.$('btn-consent-decline').click(); await pass();
    p.$('btn-consent-close').click(); await pass(); await menu(p);
    await p.press('menu', '設定'); await p.press('menu', '資料使用'); await pass();
    p.$('btn-consent-agree').click();
    const last = other.answerConsent(false, { version: 1 });
    const calls = locks.names.length;
    first.release(); await last; await pass(300);
    assert.deepEqual(p.api.requests.filter((r) => r.line === 'PUT /me/consent').map((r) => r.body.collect), [false, true, false]);
    assert.equal(calls, 3);
    assert.equal(p.api.player('p_a').consent.state, 'declined');
  } finally { other.close(); }
});

test('answers from two openings of the notice reach the server in order', async () => {
  const p = await OPEN.資料使用();
  const late = p.api.rule('PUT /me/consent', { hold: true });
  p.$('btn-consent-agree').click(); await pass();
  p.$('btn-consent-close').click(); await pass(); await menu(p);
  await p.press('menu', '設定'); await p.press('menu', '資料使用'); await pass();
  p.$('btn-consent-decline').click(); await pass();
  const early = p.api.count('PUT /me/consent');
  late.release(); await pass(240);
  assert.equal(early, 1);
  assert.equal(p.api.count('PUT /me/consent'), 2);
  assert.equal(p.api.player('p_a').consent.state, 'declined');
});

test('a failed consent write after the dialog closes is still reported', async () => {
  const p = await OPEN.資料使用();
  const late = p.api.rule('PUT /me/consent', { hold: true, before: [503, 'server_busy'] });
  p.told.length = 0;
  p.$('btn-consent-decline').click(); await pass();
  p.$('btn-consent-close').click(); await pass();
  p.$('ground').click(); await pass();
  late.release(); await pass(100);
  assert.ok(p.told.some((x) => x.includes(t('consent.saveFailed'))));
});

test('a failed withdrawal follows the same notice when reopened unless answered again', async () => {
  for (const again of [false, true]) {
    const p = await OPEN.資料使用();
    p.api.player('p_a').consent.state = 'granted'; await look(p);
    const late = p.api.rule('PUT /me/consent', { hold: true, before: [503, 'server_busy'] });
    p.$('btn-consent-decline').click(); await pass();
    p.$('btn-consent-close').click(); await pass(); await menu(p);
    await p.press('menu', '設定'); await p.press('menu', '資料使用'); await pass();
    const second = p.api.rule('PUT /me/consent', { hold: true });
    if (again) { p.$('btn-consent-decline').click(); await pass(); }
    late.release(); await pass(100);
    assert.ok(p.$('consent-dialog').open);
    assert.equal(p.$('consent-error').hidden, again);
    if (!again) assert.ok(text(p, 'consent-error'));
    second.release(); await pass(150);
  }
});

test('a late withdrawal whose state cannot be read again says it failed, not the old choice', async () => {
  const p = await OPEN.資料使用();
  const player = p.api.player('p_a');
  player.consent.state = 'granted'; await look(p);
  const late = p.api.rule('PUT /me/consent', { hold: true });
  p.$('btn-consent-decline').click(); await pass();
  player.version += 1; await look(p);
  p.told.length = 0;
  p.api.rule('GET /me', { times: 99, before: 'network' });
  late.release(); await pass(200);
  assert.ok(!p.told.includes(t('consent.saved.granted')), p.told.join());
  assert.equal(p.$('consent-error').hidden, false);
});

test('a late withdrawal never reports the opposite of the newer choice', async () => {
  const p = await OPEN.資料使用();
  const player = p.api.player('p_a');
  player.consent.state = 'granted'; await look(p);
  const late = p.api.rule('PUT /me/consent', { hold: true });
  p.$('btn-consent-decline').click(); await pass();
  player.version += 1; player.consent.state = 'granted'; await look(p);
  const states = [];
  p.shell.bridge.on('state', (s) => states.push(s.consent?.state));
  p.told.length = 0;
  late.release(); await pass(200);
  assert.ok(!states.includes('declined'));
  assert.ok(!p.told.includes(t('consent.saved.declined')));
  assert.equal(p.shell.bridge.state.consent.state, 'granted');
});
