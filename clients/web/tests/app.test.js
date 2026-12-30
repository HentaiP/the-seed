// The client's page itself (src/app.js on index.html) in a small DOM, against the player API in memory: whose content
// is shown, what is sent and how often, and what becomes of a send without an answer.
import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { fileURLToPath } from 'node:url';
import { miniPage } from './mini-dom.js';
import { LAST_TURN, playApi, settle } from './play-api.js';
import { t } from '../src/strings.js';

/** The words of `keys`, one after another: what is asked is which of them are there, not how they are put. */
const words = (...keys) => new RegExp(keys.map((k) => t(k).replace(/[.*+?^${}()|[\]\\]/g, '\\$&')).join('.*'));

const HTML = readFileSync(fileURLToPath(new URL('../index.html', import.meta.url)), 'utf8');
const realTimeout = globalThis.setTimeout;
let loaded = 0;
const kept = Object.fromEntries(['document', 'window', 'fetch', 'setTimeout', 'setInterval'].map((k) => [k, globalThis[k]]));
let pages = [];
afterEach(() => { for (const p of pages.splice(0)) p.api.releaseAll(); Object.assign(globalThis, kept); });

/** Load the page (each time a new one, as a browser does). Waits before sending again end at once, unless `slow`. */
async function open(api, url = 'http://test/', { scenes = async () => new Response('', { status: 404 }), ready = () => {} } = {}) {
  const p = { ...miniPage(HTML, url), api, held: [], late: [], slow: false };
  ready(p.window);
  p.window.fetch = scenes;                                     // the only other thing asked for: the list of 3D scenes
  pages.push(p);
  const waits = (ms) => [500, 1000, 2000, 4000, 8000].includes(ms);
  Object.assign(globalThis, { document: p.document, window: p.window, fetch: api.fetch, setInterval: () => 0,
    setTimeout: (fn, ms, ...a) => { if (ms === 20000 || ms === 45000) { p.late.push([ms, fn]); return 0; } if (p.slow && waits(ms)) { p.held.push(fn); return 0; } if (waits(ms) || ms === 50 || ms === 2500) { setImmediate(fn); return ms; } const t = realTimeout(fn, ms, ...a); t.unref?.(); return t; } });
  loaded += 1;
  await import(`../src/app.js?page=${loaded}`);
  await settle(80);
  p.$ = (id) => p.document.getElementById(id);
  p.text = () => p.document.body.textContent + [...p.document.querySelectorAll('input,textarea')].map((e) => e.value).join('|');
  p.say = async (text) => { p.$('action-input').write(text); p.$('action-form').dispatchEvent({ type: 'submit', preventDefault() {} }); await settle(80); };
  p.story = () => p.document.querySelectorAll('.turn').map((e) => [e.querySelector('.turn-action-text').textContent, e.classList.contains('turn-voided') ? 'failed' : 'ok']);
  p.button = (text) => p.$('story-log').querySelectorAll('button').find((b) => b.textContent === text);
  p.end = async (text = '好。') => { const under = ['p_a', 'p_b'].filter((x) => api.player(x)).flatMap((x) => api.turnsOf(x)).find((t) => ['queued', 'running'].includes(t.status)); const s = api.streams.findLast((x) => !under || x.turnId === under.id); api.commit((under ?? s).id ?? s.turnId, text); s?.now(); await settle(80); };
  p.over = () => p.window.went.length > 0;
  return p;
}
/** Another notice in the dialog can be answered after a moment. */
const fresh = () => new Promise((r) => { realTimeout(r, 760); });
const LOST = (api, times = 4) => { api.rule('POST /turns', { after: 'network' }); api.rule('POST /turns', { times, before: 'network' }); };

for (const ids of [false, true]) {
  const server = ids ? 'newer server' : 'server without ids';

  test(`${server}: another player signs in while a check is on its way: the page starts over, none of theirs is shown`, async () => {
    const api = playApi({ ids });
    api.signIn('p_a');
    const p = await open(api);
    assert.ok(p.$('view-play').visible);
    p.$('action-input').write('甲的草稿');
    const first = api.rule('GET /session', { hold: true });     // the check sees A …
    p.looked();
    await settle();
    api.signIn('p_b').support.push({ id: 'm1', text: '乙的訊息', status: 'answered', reply: '乙的回覆' });
    p.looked();                                                  // … and B is here before it is answered
    p.$('btn-support').click();                                  // the player opens the support desk meanwhile
    first.release();
    await settle(80);
    assert.ok(p.over());
    assert.ok(!/甲的草稿|乙的/.test(p.text()));
    assert.equal(p.$('action-input').value, '');
  });

  test(`${server}: a private list of another player is not taken, also when nobody looked at the page`, async () => {
    for (const read of ['support', 'turns']) {
      const api = playApi({ ids });
      api.signIn('p_a');
      const p = await open(api);
      api.signIn('p_b').support.push({ id: 'm1', text: '乙的訊息', status: 'answered', reply: '乙的回覆' });
      api.otherTab('p_b', '乙的行動'); api.commit('t_1', '乙的故事');
      if (read === 'support') p.$('btn-support').click(); else p.$('btn-older').click();
      await settle(80);
      if (read === 'support') assert.ok(p.over());
      assert.ok(!/乙的/.test(p.text()), read);
    }
  });

  if (!ids) test(`${server}: signed in again as the same player: a list is read again, nothing is lost`, async () => {
    const api = playApi({ ids });
    api.signIn('p_a').support.push({ id: 'm1', text: '甲的訊息', status: 'answered', reply: '好' });
    const p = await open(api);
    p.$('action-input').write('甲的草稿');
    api.signIn('p_a');
    p.$('btn-support').click();
    await settle(80);
    assert.match(p.$('support-log').textContent, /甲的訊息/);
    assert.equal(p.$('action-input').value, '甲的草稿');
    assert.equal(p.over(), false);
  });

  test(`${server}: a send without an answer, taken up by travel while the turn cannot be read: one turn, whatever is pressed`, async () => {
    const api = playApi({ ids });
    api.signIn('p_a');
    const p = await open(api);
    LOST(api);
    await p.say('只做一次');
    assert.deepEqual(p.story(), [['只做一次', 'failed']]);
    const retry = p.button('重試送出');
    api.rule(/^GET \/turns\/t_1$/, { before: 'network' });
    p.document.querySelector('.travel-dest').click();
    p.$('btn-travel-go').click();                                // 409 turn_in_progress: taken up
    await settle(120);
    assert.equal(api.streams.length, 1);
    const during = [p.story(), p.$('action-input').value];
    await p.end();
    const story = p.story();
    if (ids) assert.deepEqual([during, story], [[[['只做一次', 'ok']], ''], [['只做一次', 'ok']]]);
    for (let i = 0; i < 3; i += 1) { retry.click(); await settle(80); }
    assert.equal(api.turnsOf('p_a').length, 1);
    assert.equal(new Set(api.posts().map((r) => r.body.client_turn_id)).size, 1);
    if (!ids) assert.deepEqual(story, [['只做一次', 'failed'], ['只做一次', 'ok']]);   // not guessed to be the same
    assert.deepEqual(p.story(), [['只做一次', 'ok']]);
    assert.equal(p.button('重試送出'), undefined);
  });
}

test('other words sent after a send without an answer: its entry stays, and its button repeats that send', async () => {
  const api = playApi();
  api.signIn('p_a');
  const p = await open(api);
  LOST(api);
  await p.say('只做一次');
  assert.match(p.document.querySelector('.turn').textContent, words('turn.uncertain'));
  api.commit('t_1');
  await p.say('別的行動');
  await p.end();
  assert.deepEqual(p.story(), [['只做一次', 'failed'], ['別的行動', 'ok']]);
  p.button('重試送出').click();
  await settle(80);
  assert.deepEqual(p.story(), [['只做一次', 'ok'], ['別的行動', 'ok']]);
  assert.deepEqual(api.turnsOf('p_a').map((t) => t.action), ['只做一次', '別的行動']);
});

test('a send refused for good is written over by the next one', async () => {
  const api = playApi();
  api.signIn('p_a');
  const p = await open(api);
  api.rule('POST /turns', { before: [429, 'rate_limited'] });
  await p.say('太快');
  assert.doesNotMatch(p.text(), words('turn.uncertain'));
  await p.say('再來');
  assert.deepEqual(p.story(), [['再來', 'ok']]);
});

test('moved to another zone while a send waits to be repeated: it is not sent there, and the words stay', async () => {
  for (const refusal of ['zone_busy', 'csrf_failed']) {
    const api = playApi();
    api.signIn('p_a');
    const p = await open(api);
    p.slow = refusal === 'zone_busy';
    if (refusal === 'csrf_failed') api.signIn('p_a');
    else api.rule('POST /turns', { before: [503, 'zone_busy'] });
    if (refusal === 'csrf_failed') Object.assign(api.player('p_a'), { zone: 'z-2', version: 4 });
    await p.say('問路');
    Object.assign(api.player('p_a'), { zone: 'z-2', version: 4 });
    p.held.splice(0).forEach((go) => go());
    await settle(80);
    assert.equal(api.posts().length, 1, refusal);
    assert.equal(api.turnsOf('p_a').length, 0);
    assert.match(p.$('turn-status').textContent, words('error.zone_changed'));
    assert.equal(p.$('action-input').value, '問路');
  }
});

test('signing out: a send waiting to be repeated is given up, and the page starts over empty', async () => {
  const api = playApi();
  api.signIn('p_a');
  const p = await open(api);
  p.slow = true;
  api.rule('POST /turns', { before: 'network' });
  await p.say('甲的行動');
  p.$('btn-logout').click();
  await settle(80);
  assert.ok(p.over());
  p.held.splice(0).forEach((go) => go());
  await settle(80);
  assert.equal(api.posts().length, 1);
  assert.ok(!/甲的行動/.test(p.text()));
});

// ───────────────────────────────── a view that ends (X-Seed-View): a character made, the same player signed in again

test('a character is made: the page goes on and says so, whatever the server says of the view', async () => {
  for (const [name, server] of Object.entries({ 'the 201 says the view': { ids: true }, 'it does not': { ids: true, quiet: true }, 'no views': { ids: false } })) {
    const api = playApi({ ids: server.ids });
    api.signIn('p_a', { character: false });
    if (server.quiet) api.quietCreation = true;
    const p = await open(api);
    assert.ok(p.$('view-create').visible, name);
    p.slow = true;                                                               // (the notice hides itself after a while)
    p.$('create-name').write('阿石');
    p.$('create-form').dispatchEvent({ type: 'submit', preventDefault() {} });
    await settle(120);
    assert.equal(p.over(), false, name);
    assert.ok(p.$('view-play').visible, name);
    assert.match(p.$('notice').textContent, /角色已建立/, name);
    assert.equal(p.$('notice').hidden, false);
    assert.equal(api.requests.filter((r) => r.status === 409).length, 0, name);
    assert.equal(api.count('GET /session'), server.ids && !server.quiet ? 1 : server.ids ? 2 : 3, name);   // (3: the turns are proven to be theirs)
    await p.say('往前走');
    assert.equal(api.posts().at(-1).status, 202, name);
  }
});

const ASKS = { look: (p) => p.looked(), status: (p) => p.$('btn-refresh-status').click(), send: (p) => p.say('甲的草稿'), support: (p) => p.$('btn-support').click(),
  travel: (p) => { p.document.querySelector('.travel-dest').click(); p.$('btn-travel-go').click(); } };

test('newer server: the same player signed in again elsewhere: what is typed stays and is not sent, the rest is read anew', async () => {
  for (const [name, ask] of Object.entries(ASKS)) {
    const api = playApi({ ids: true });
    api.signIn('p_a').support.push({ id: 'm1', text: '甲的訊息', status: 'answered', reply: '好' });
    api.otherTab('p_a', '先前的行動'); api.commit('t_1', '先前的故事');
    const p = await open(api);
    p.$('action-input').write('甲的草稿');
    p.$('support-input').write('甲的問題');
    api.signIn('p_a');
    await ask(p);
    await settle(160);
    assert.equal(p.over(), false, name);
    assert.ok(p.$('view-play').visible, name);
    assert.deepEqual([p.$('action-input').value, p.$('support-input').value], ['甲的草稿', '甲的問題'], name);
    assert.equal(api.turnsOf('p_a').length, 1, name);
    assert.equal(api.player('p_a').zone, 'z-1', name);
    if (name === 'support') assert.match(p.$('support-log').textContent, /甲的訊息/);       // open, and read anew
    assert.deepEqual(p.story(), [['先前的行動', 'ok']], name);                  // once, from the server
    await p.say('甲的草稿');                                                     // now the player sends it
    assert.equal(api.turnsOf('p_a').length, 2, name);
    assert.equal(api.requests.at(-1).view, api.view(), name);
  }
});

test('newer server: the character was made anew: nothing of the one before is left on the page but the words not sent', async () => {
  for (const [name, ask] of Object.entries(ASKS)) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    api.otherTab('p_a', '先前的行動'); api.commit('t_1', '先前的故事');
    const p = await open(api);
    p.$('action-input').write('甲的草稿');
    api.reset('p_a');
    await ask(p);
    await settle(160);
    assert.equal(p.over(), false, name);
    assert.ok(!/先前的/.test(p.text()), name);
    assert.equal(p.$('action-input').value, '甲的草稿', name);
    assert.equal(api.turnsOf('p_a').length, 0, name);
  }
});

test('newer server: another player: whatever is asked next, the page starts over with nothing typed left', async () => {
  for (const [name, ask] of Object.entries({ ...ASKS, stream: (p) => p.api.streams.at(-1).drop() })) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const p = await open(api);
    if (name === 'stream') await p.say('甲的行動');
    p.$('action-input').write('甲的草稿');
    p.$('support-input').write('甲的問題');
    api.signIn('p_b');
    await ask(p);
    if (name === 'stream') await new Promise((r) => realTimeout(r, 700));          // its wait before connecting again
    await settle(160);
    assert.ok(p.over(), name);
    assert.ok(!/甲的/.test(p.text()), name);
    assert.equal(api.turnsOf('p_a').length, name === 'stream' ? 1 : 0);
    assert.equal(api.turnsOf('p_b').length, 0);
  }
});

test('newer server: a turn under way when the same player signs in again is followed to its end, once', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('走走');
  api.run('t_1');
  api.signIn('p_a');
  p.looked();
  await settle(160);
  assert.equal(p.over(), false);
  await p.end('走到了河邊。');
  assert.deepEqual(p.story(), [['走走', 'ok']]);
  assert.match(p.$('story-log').textContent, /走到了河邊。/);
  assert.equal(p.$('action-input').value, '');
  assert.equal(api.posts().length, 1);
});

test('newer server: a send whose answer was lost, then the same player signs in again: the same words are the same turn', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  LOST(api);
  await p.say('只做一次');
  assert.deepEqual(p.story(), [['只做一次', 'failed']]);
  api.commit('t_1', '做了。');
  api.signIn('p_a');
  p.looked();
  await settle(160);
  assert.deepEqual(p.story(), [['只做一次', 'ok']]);                              // the turn says it is that send
  assert.equal(p.$('action-input').value, '');
  assert.equal(api.turnsOf('p_a').length, 1);
});

test('newer server: a send is on its way when the view ends: its words come back, and are sent once, by the player', async () => {
  for (const typed of ['', '別的字']) {
    for (const arrived of [true, false]) {
      const api = playApi({ ids: true });
      api.signIn('p_a');
      const p = await open(api);
      p.slow = true;                                                             // it waits to be repeated
      api.rule('POST /turns', arrived ? { after: 'network' } : { before: 'network' });
      await p.say('只做一次');
      p.$('action-input').write(typed);
      if (arrived) api.commit('t_1', '做了。');
      api.signIn('p_a');
      p.looked();
      await settle(160);
      const name = `${typed} ${arrived}`;
      assert.equal(api.posts().length, 1, name);
      if (arrived) assert.deepEqual([p.story(), p.$('action-input').value], [[['只做一次', 'ok']], typed], name);
      else {
        assert.equal(p.$('action-input').value, typed || '只做一次', name);
        assert.deepEqual(p.story(), typed ? [['只做一次', 'failed']] : [], name);
        if (typed) p.button('重試送出').click(); else await p.say('只做一次');
        await settle(80);
        assert.deepEqual([p.story(), p.$('action-input').value], [[['只做一次', 'ok']], typed], name);
      }
      for (const go of p.held.splice(0)) go();                                   // what waited then does nothing now
      await settle(80);
      assert.equal(api.turnsOf('p_a').length, 1, name);
      assert.equal(new Set(api.posts().map((r) => r.body.client_turn_id)).size, 1, name);
    }
  }
});

test('a send refused for good keeps its entry over a new view, when other words are in the input', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  api.rule('POST /turns', { before: [429, 'rate_limited'] });
  await p.say('太快');
  p.$('action-input').write('別的字');
  api.signIn('p_a');
  p.looked();
  await settle(160);
  assert.deepEqual([p.story(), p.$('action-input').value], [[['太快', 'failed']], '別的字']);
  p.button('重試送出').click();
  await settle(80);
  assert.deepEqual([p.story(), api.turnsOf('p_a').length, p.$('action-input').value], [[['太快', 'ok']], 1, '別的字']);
});

test('newer server: something the player pressed was refused because the view ended: it is said, and not done by itself', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  p.slow = true;
  api.signIn('p_a');
  p.$('btn-logout').click();
  await settle(160);
  assert.match(p.$('notice').textContent, words('error.view_changed'));
  assert.ok(p.$('view-play').visible);
  p.$('btn-logout').click();
  await settle(80);
  assert.ok(p.over());
  assert.equal(api.count('POST /auth/logout'), 2);
});

test('a server that never agrees on the view: the page stops asking and says so', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  const odd = api.rule('GET /me', { times: 99, before: [409, 'view_changed'] });
  p.$('btn-refresh-status').click();
  await settle(400);
  assert.ok(p.$('view-loading').visible);
  assert.ok(api.count('GET /me') < 8);
  odd.stop();
  p.$('loading-box').querySelector('button').click();
  await settle(160);
  assert.ok(p.$('view-play').visible);
});

test('the session cannot be read after the view ended: nothing private is shown, and what was typed waits for whoever it is', async () => {
  for (const who of ['p_a', 'p_b']) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    api.otherTab('p_a', '先前的行動'); api.commit('t_1', '先前的故事');
    const p = await open(api);
    p.$('action-input').write('甲的草稿');
    const lost = api.rule('GET /session', { times: 99, before: 'network' });
    api.signIn(who);
    p.$('btn-refresh-status').click();
    await settle(160);
    assert.ok(p.$('view-loading').visible);
    assert.ok(!/先前的/.test(p.text()));
    lost.stop();
    p.$('loading-box').querySelector('button').click();
    await settle(160);
    assert.deepEqual([p.over(), p.$('action-input').value], who === 'p_a' ? [false, '甲的草稿'] : [true, '']);
  }
});

test('signed out by the time a refused write reads the session again: the login page, and no word of the connection', async () => {
  for (const press of [(p) => p.$('btn-logout').click(), (p) => p.say('走')]) {
    const api = playApi();
    api.signIn('p_a');
    const p = await open(api);
    api.signIn('p_a');
    api.rule('GET /session', { before: [401, 'unauthenticated'] });
    await press(p);
    await settle(160);
    assert.match(String(p.window.went[0]), /login_error=expired/);
    assert.ok(!p.text().includes(t('error.network')), String(press));
  }
});

test('newer server: signed out by the time the session is read again: the login page, with nothing typed left', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  p.$('action-input').write('甲的草稿');
  api.signIn('p_a');
  api.rule('GET /session', { before: [401, 'unauthenticated'] });
  p.$('btn-refresh-status').click();
  await settle(160);
  assert.match(String(p.window.went[0]), /login_error=expired/);
  assert.ok(!/甲的草稿/.test(p.text()));
});

test('here: the hour and the weather in the header are of the zone the player is in; an older server\'s are the world\'s', async () => {
  for (const ids of [true, false]) {
    const api = playApi({ ids });
    api.signIn('p_a');
    api.hours['z-1'] = { period: 'night', weather: 'rain' };
    api.hours['z-2'] = { period: 'noon', weather: null };
    const p = await open(api);
    assert.match(p.$('world-info').textContent, ids ? /雨/ : /晴/);
    const before = p.$('world-info').textContent;
    p.document.querySelector('.travel-dest').click();
    p.$('btn-travel-go').click();
    await settle(120);
    if (ids) { assert.notEqual(p.$('world-info').textContent, before); assert.doesNotMatch(p.$('world-info').textContent, /雨|晴/); }
    else assert.equal(p.$('world-info').textContent, before);
  }
});

test('here: moved by someone else meanwhile: /me is read again, and only the hour of that zone is shown', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  api.hours['z-2'] = { period: 'noon', weather: 'rain' };
  const p = await open(api);
  await p.say('看看');
  const { fetch } = globalThis;
  let moved = false;
  globalThis.fetch = (url, init) => {                          // between the last /me and /world
    if (!moved && String(url).endsWith('/world')) { moved = true; Object.assign(api.player('p_a'), { zone: 'z-2', version: 9 }); }
    return fetch(url, init);
  };
  await p.end();
  await settle(80);
  assert.ok(moved);
  assert.match(p.$('status-list').textContent, /小徑/);
  assert.match(p.$('world-info').textContent, /雨/);
});

test('passages: the story is what they say, without the offered actions; without them it is the whole text', async () => {
  const text = '你想起他的話。\n\n你可以：這樣想。\n\n守門人：「門還開著。」';
  for (const [more, shown] of [[{ passages: [{ kind: 'narration', text: '你想起他的話。\n\n你可以：這樣想。' }, { kind: 'line', name: '守門人', text: '門還開著。' },
    { kind: 'sound', text: '門響了。' }] }, `${text}\n\n門響了。`], [{ passages: null }, `${text}\n\n你可以：往前走`]]) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const p = await open(api);
    await p.say('看看');
    api.commit('t_1', `${text}\n\n你可以：往前走`, more);
    api.streams.at(-1).now();
    await settle(80);
    assert.equal(p.document.querySelector('.turn-narration').textContent, shown);
    const again = await open(api);
    assert.equal(again.document.querySelector('.turn-narration').textContent, shown);
  }
});

test('the same player looks at the page again: nothing on it changes; signed out elsewhere: the login page says so', async () => {
  const api = playApi();
  api.signIn('p_a');
  const p = await open(api);
  p.$('action-input').write('打到一半');
  const before = p.text();
  p.looked();
  p.looked();
  await settle(80);
  assert.equal(p.text(), before);
  assert.ok(p.document.activeElement === p.$('action-input'));    // (never assert.equal on an element: a failure prints the whole page, without end)
  api.signOut();
  p.looked();
  await settle(80);
  assert.ok(!/打到一半/.test(p.text()));
  const next = await open(api, p.window.went.at(-1));
  assert.ok(next.$('view-login').visible);
  assert.match(next.$('login-error').textContent, /已過期或已登出/);
  assert.doesNotMatch(next.window.location.href, /login_error/);
});

test('something on the way takes X-Seed-View away: the page plays on as with an older server, and proves what it reads itself', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  api.unchecked = true;
  const p = await open(api);
  assert.ok(p.$('view-play').visible);
  await p.say('先前的');
  await p.end('私人的故事。');
  assert.match(p.text(), /私人的故事/);
  assert.equal(api.posts().length, 1);
  assert.ok(api.requests.filter((r) => r.named).length <= 1);    // the first one found out
  // in the middle of playing: a send that finds it out is done, and is not sent again
  api.unchecked = false;
  const q = await open(api);
  api.unchecked = true;
  const before = api.posts().length;
  await q.say('只有一次');
  assert.equal(api.posts().length, before + 1);
  await q.end('第二段。');
  assert.match(q.text(), /第二段/);
});

test('X-Seed-View is taken away and another player signs in: nothing of theirs is shown, whatever is read', async () => {
  for (const early of [true, false]) {
    for (const button of ['btn-refresh-status', 'btn-support']) {
      const api = playApi({ ids: true });
      api.signIn('p_b');
      const theirs = api.otherTab('p_b', '乙的行動', 'queued');
      api.commit(theirs.id, '乙的故事。');
      api.player('p_b').support.push({ id: 'm_1', text: '乙的客服訊息', status: 'answered', reply: '給乙的回覆' });
      api.signIn('p_a');
      api.unchecked = early;
      const p = await open(api);
      api.unchecked = true;
      api.signIn('p_b');
      p.$(button).click();
      await settle(120);
      assert.ok(p.over(), `${early} ${button}`);
      assert.doesNotMatch(p.text(), /乙|p_b/, `${early} ${button}`);
    }
  }
});

test('the view is lost: somebody else before the first look, between the two, or the same sign-in with a new character', async () => {
  for (const when of ['before', 'between', 'remade']) {
    const api = playApi({ ids: true });
    api.signIn('p_b');
    const theirs = api.otherTab('p_b', '乙的行動', 'queued');
    api.commit(theirs.id, '乙的故事。');
    api.signIn('p_a');
    api.unchecked = true;
    const p = await open(api);
    await p.say('甲的行動'); await p.end('舊的故事。');
    p.$('action-input').write('還沒送的');
    if (when === 'before') { api.signIn('p_b'); p.$('btn-refresh-status').click(); }
    else if (when === 'remade') { api.reset('p_a'); p.$('btn-refresh-status').click(); }
    else {
      const first = api.rule('GET /session', { hold: true });   // it says A, and before /me is asked for somebody else is there
      const from = api.requests.length;
      p.$('btn-refresh-status').click(); await settle(40);
      api.signIn('p_b');
      first.release(); await settle(160);
      assert.ok(api.requests.slice(from).some((r) => r.line === 'GET /me' && r.player === 'p_b'));      // (theirs came, and was not used)
    }
    await settle(160);
    assert.doesNotMatch(p.text(), /乙|p_b/, when);
    assert.doesNotMatch(p.text(), /舊的故事/, when);
    if (when === 'remade') assert.equal(p.$('action-input').value, '還沒送的');      // the same player: their own words stay
    else assert.ok(p.over(), when);
  }
});

test('the character was reset while it was played: nothing of it stays, whatever finds out', async () => {
  for (const ids of [false, true]) {
    for (const act of ['status', 'send']) {
      const api = playApi({ ids });
      api.signIn('p_a');
      const p = await open(api);
      await p.say('舊角色的行動');
      await p.end('舊角色的故事。');
      p.$('action-input').write('舊角色的草稿');
      api.reset('p_a', { again: false });
      if (act === 'status') { p.$('btn-refresh-status').click(); await settle(120); } else await p.say('再來');
      await settle(80);
      assert.ok(!/舊角色/.test(p.document.body.textContent), `${ids} ${act}`);
      assert.ok(p.over());
      assert.ok(!/舊角色/.test(p.text()), `${ids} ${act}`);
      assert.ok(!p.$('view-play').visible);
    }
  }
});

test('coming back to the page says focus and visibilitychange: the session is read once', async () => {
  const api = playApi();
  api.signIn('p_a');
  const p = await open(api);
  const before = api.count('GET /session');
  p.looked();
  await settle(80);
  assert.equal(api.count('GET /session'), before + 1);
});

test('a way to the 3D scene: only while the player is in the zone it shows, and it is open', async () => {
  const at = async (list, zone = null, fails = false) => {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    if (zone) api.player('p_a').zone = zone;
    const asked = [];
    const scenes = async (url, init) => { asked.push([url, init.credentials]); if (fails) throw new TypeError('Failed to fetch'); return list ? new Response(JSON.stringify(list), { status: 200 }) : new Response('', { status: 404 }); };
    const p = await open(api, 'http://test/', { scenes });
    assert.deepEqual(asked, [['/clients/shell/scenes.json', 'omit']]);
    return p;
  };
  const api = playApi({ ids: true }); api.signIn('p_a'); const here = api.player('p_a').zone;
  const p = await at({ scenes: { other: { zone: 'elsewhere' }, harbor: { zone: here, title: '北港' } } });
  assert.ok(!p.$('link-scene').hidden);
  assert.equal(p.$('link-scene').getAttribute('href'), '/clients/shell/?scene=harbor');
  assert.equal(p.$('link-scene').textContent, '3D 場景');
  for (const [list, fails] of [[{ scenes: { harbor: { zone: 'elsewhere' } } }], [{ scenes: { harbor: { zone: here, closed: true } } }], [{ scenes: { 'a b"': { zone: here } } }], [null], [{}], [null, true]]) assert.ok((await at(list, null, fails)).$('link-scene').hidden, JSON.stringify(list));
});

test('opened to travel (#travel): the panel is open and has the focus, once', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api, 'http://test/#travel');
  assert.ok(p.$('view-play').classList.contains('panel-open'));
  assert.ok(p.document.activeElement === p.$('travel-heading'));
  assert.equal(p.window.location.href, 'http://test/');
  const q = await open(api, 'http://test/');
  assert.ok(!q.$('view-play').classList.contains('panel-open'));
  assert.ok(q.document.activeElement === q.$('action-input'));
});

test('the notice changed while an answer was given from the header: the new one has to be answered, and is not closed', async () => {
  const api = playApi({ ids: true });
  const asked = (n, more) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明', ...more });
  const player = api.signIn('p_a');
  player.consent = asked(1, { state: 'granted', version: 1 });
  const p = await open(api);
  p.$('btn-consent').click();
  assert.ok(!p.$('btn-consent-close').hidden);
  player.consent = asked(2, { version: 1 });
  p.$('btn-consent-decline').click(); await settle(80);
  assert.match(p.$('consent-question').textContent, /第 2 版/);
  assert.match(p.$('consent-error').textContent, words('error.consent_changed'));
  assert.ok(p.$('btn-consent-close').hidden);
  p.$('btn-consent-close').click();
  assert.ok(p.$('consent-dialog').open);
  p.$('btn-consent-decline').click(); await settle(80);         // so soon: meant for the one before
  assert.equal(player.consent.state, 'unanswered');
  await fresh();
  p.$('btn-consent-decline').click(); await settle(80);
  assert.deepEqual(api.requests.filter((r) => r.line === 'PUT /me/consent').map((r) => r.body.version), [1, 2]);
  assert.ok(!p.$('consent-dialog').open);
  // nobody is signed in any more when it is read again: the page says so, as for any request
  player.consent = asked(3, { version: 2 });
  p.$('btn-consent').click();
  api.rule('GET /me', { before: [401, 'unauthenticated'] });
  p.$('btn-consent-decline').click(); await settle(80);
  assert.ok(p.over());
});

test('an old answer of where the player is does not take the place of a newer one', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  const p = await open(api);
  Object.assign(player, { zone: 'z-2', version: 4 });
  const late = api.rule('GET /me', { hold: true });
  await p.say('問路');                                           // refused, and where they are is read, slowly
  assert.equal(api.posts().at(-1).status, 409);
  Object.assign(player, { zone: 'z-1', version: 5 });
  p.$('btn-refresh-status').click(); await settle(80);
  await p.say('再問'); await p.end();
  late.release(); await settle(80);
  await p.say('看看四周');
  assert.deepEqual([api.posts().at(-1).body.zone, api.posts().at(-1).status], ['z-1', 202]);
});

test('a zone open to everyone is called that, and what it does not do is said before the player goes', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  api.direct.add('z-2');
  const p = await open(api);
  const [b] = p.$('travel-list').querySelectorAll('button');
  assert.match(b.textContent, /小徑直達/);
  assert.match(b.getAttribute('aria-label'), /直達/);
  b.click();
  assert.match(p.$('travel-confirm-text').textContent, /直達「小徑」.*不算爬塔進度，不會開放後面的區域/);
  api.direct.clear();
  p.$('btn-refresh-status').click(); await settle(80);
  assert.ok(p.$('travel-confirm').hidden);                      // the question was about something else than what the list says now
  p.$('travel-list').querySelectorAll('button')[0].click();
  assert.doesNotMatch(p.$('travel-confirm-text').textContent, /直達/);
});

test('answered elsewhere, to a newer notice, before the game: an answer to the old one is void, and the player goes on to play', async () => {
  const api = playApi({ ids: true });
  const asked = (n, more) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明', ...more });
  const player = api.signIn('p_a');
  player.consent = asked(1);
  const p = await open(api);
  assert.ok(p.$('consent-dialog').open && !p.$('view-play').visible);
  player.consent = asked(2, { state: 'declined', version: 2 });  // in another tab
  p.$('btn-consent-agree').click(); await settle(120);
  assert.ok(!p.$('consent-dialog').open);
  assert.ok(p.$('view-play').visible);
  assert.match(p.$('notice').textContent, /剛才那個回答沒有生效/);
  assert.equal(player.consent.state, 'declined');
  await p.say('看看四周');
  assert.equal(api.posts().at(-1).status, 202);
  // while playing the new one is shown, as it was answered, and can be left either way
  for (const how of ['close', 'escape']) {
    const n = player.consent.current_version;
    p.$('btn-consent').click();
    player.consent = asked(n + 1, { state: 'granted', version: n + 1 });
    p.$('btn-consent-decline').click(); await settle(80);
    assert.match(p.$('consent-question').textContent, new RegExp(`第 ${n + 1} 版`));
    await fresh();
    if (how === 'close') p.$('btn-consent-close').click(); else p.$('consent-dialog').close();
    assert.ok(!p.$('consent-dialog').open && p.$('view-play').visible, how);
  }
});

test('signed in again while a send had no answer, and something else is typed: it is not said that nothing was done', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  const post = api.rule('POST /turns', { hold: true, before: 'network', times: 9 });
  await p.say('甲句');
  p.$('action-input').write('乙句');
  api.signIn('p_a'); p.looked(); await settle(120);
  post.release(); await settle(120);
  const said = p.$('story-log').textContent;
  assert.match(said, words('error.view_changed.unsure', 'turn.uncertain'));
  assert.doesNotMatch(said, /沒有執行/);
});

test('a look at the status while the question is open brings another notice: it is shown, has to be answered, and a press begun on the last answers nothing', async () => {
  const api = playApi({ ids: true });
  const asked = (n, more) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明', ...more });
  const player = api.signIn('p_a');
  player.consent = asked(1, { state: 'granted', version: 1 });
  const p = await open(api);
  const late = api.rule('GET /me', { hold: true });
  player.consent = asked(2, { version: 1 });
  p.$('btn-refresh-status').click();
  p.$('btn-consent').click();
  assert.match(p.$('consent-question').textContent, /第 1 版/);
  late.release(); await settle(80);
  assert.match(p.$('consent-question').textContent, /第 2 版/);
  assert.ok(p.$('btn-consent-close').hidden);
  p.$('btn-consent-agree').click(); await settle(80);
  assert.equal(api.count('PUT /me/consent'), 0);
  await fresh();
  p.$('btn-refresh-status').click(); await settle(80);           // the same notice again: it is left as it is
  assert.ok(!p.$('btn-consent-agree').disabled);
  p.$('btn-consent-agree').click(); await settle(80);
  assert.equal(player.consent.state, 'granted');
  assert.ok(!p.$('consent-dialog').open);
});

test('an answer that says nothing of the player, after the notice changed: that is a failure, and the page goes on', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a').consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  const real = api.fetch;
  let empty = false;
  api.fetch = async (url, init) => (empty && String(url).endsWith('/me') ? new Response('{}', { headers: { 'Content-Type': 'application/json', 'X-Seed-View-Checked': '1' } }) : real(url, init));
  const p = await open(api);
  p.$('btn-consent').click();
  api.player('p_a').consent.current_version = 2;
  empty = true;
  p.$('btn-consent-agree').click(); await settle(80);
  assert.ok(!p.$('btn-consent-agree').disabled && !p.$('consent-error').hidden);
  empty = false;
  p.$('btn-consent-close').click();
  await p.say('看看四周');
  assert.equal(api.posts().at(-1).status, 202);
});

test('voided for no reason of the words: said to be looked into, and the same words again ask about it first', async () => {
  for (const stands of [true, false]) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const p = await open(api);
    await p.say('走回村子');
    api.void('t_1', 'server_restarted'); api.streams.at(-1).now(); await settle(80);
    assert.match(p.$('story-log').textContent, words('void.checking'));
    if (stands) api.commit('t_1', '你回到村子。', { corrected: { code: 'corrected', message: '' } });
    const asked = () => api.requests.filter((r) => r.line === 'GET /turns/t_1').length, n = asked();
    await p.say('走回村子');
    assert.ok(asked() > n);
    assert.equal(api.posts().length, stands ? 1 : 2);
    if (stands) { assert.match(p.$('story-log').textContent, /你回到村子/); assert.equal(p.$('action-input').value, ''); }
  }
});

test('the sign-in changed at the second try of a send that had no answer: neither place says that nothing was done', async () => {
  for (const at of ['the look before it', 'the send']) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const p = await open(api);
    api.rule('POST /turns', { before: 'network' });
    p.slow = true;
    await p.say('甲句');
    p.$('action-input').write('乙句');
    const look = at === 'the send' ? api.rule('GET /me', { hold: true }) : null;
    if (!look) api.signIn('p_a');
    p.held.splice(0).forEach((go) => go()); await settle();
    if (look) { api.signIn('p_a'); look.release(); }             // answered for the last sign-in, and the send comes with the new one
    await settle(160);
    assert.doesNotMatch(p.text(), /沒有執行/, at);
    assert.match(p.text(), words('error.view_changed.unsure', 'turn.uncertain'), at);
    if (look) assert.match(p.$('notice').textContent, words('error.view_changed.unsure', 'turn.uncertain'));
  }
});

test('while the text still comes the offered actions are not put into the story; at the end it is what the server says', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('看看');
  const s = api.streams.at(-1);
  s.send(1001, 'started'); s.send(1003, 'narration', { segment: 0, text: '風停了。\n\n你可以：離開' }); await settle(80);
  const story = () => p.document.querySelector('.turn-narration').textContent;
  assert.equal(story(), '風停了。');
  api.commit(s.turnId, '風停了。\n\n你可以：離開', { passages: null });
  s.send(1004, 'committed', { narration: '風停了。\n\n你可以：離開', passages: null, state: api.turn(s.turnId).state, suggestions: ['離開'] }); s.end(); await settle(80);
  assert.equal(story(), '風停了。\n\n你可以：離開');
});

test('the same words again: while the server is asked about the last ones nothing else is sent, and nobody moves', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('往前走');
  api.void('t_1', 'server_restarted'); api.streams.at(-1).now(); await settle(80);
  const look = api.rule('GET /turns/t_1', { hold: true });
  p.$('action-input').write('往前走');
  p.$('action-input').key('Enter'); await settle();
  assert.ok(p.$('btn-send').disabled);
  for (const again of [() => p.$('action-input').key('Enter'), () => p.$('action-form').dispatchEvent({ type: 'submit', preventDefault() {} }), () => p.document.querySelector('.turn-voided')?.querySelector('button')?.click()]) { p.$('action-input').write('往前走'); again(); await settle(); }
  for (const b of p.$('travel-list').querySelectorAll('button')) assert.ok(b.disabled);
  assert.equal(api.requests.filter((r) => r.line === 'GET /turns/t_1').length, 1);
  p.$('btn-travel-go').click();
  look.release(); await settle(160);
  assert.equal(api.posts().length, 2);
  assert.ok(!p.$('btn-send').disabled || api.streams.length > 1);
});

test('moved to another zone while the server was asked about the last ones: the words are not sent there, and stay', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  const p = await open(api);
  await p.say('往前走');
  api.void('t_1', 'server_restarted'); api.streams.at(-1).now(); await settle(80);
  const look = api.rule('GET /turns/t_1', { hold: true });
  p.$('action-input').write('往前走');
  p.$('action-input').key('Enter'); await settle();
  player.zone = 'z-2'; player.state_version = (player.state_version ?? 0) + 5;              // from another tab
  p.$('btn-refresh-status').click(); await settle(80);
  look.release(); await settle(120);
  assert.equal(api.posts().length, 1);
  assert.equal(p.$('action-input').value, '往前走');
  assert.match(p.$('action-error').textContent, words('error.zone_changed'));
  assert.ok(!p.$('btn-send').disabled);
});

test('on the way to another zone nothing is sent', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  const move = api.rule('POST /travel', { hold: true });
  p.$('travel-list').querySelector('button').click(); p.$('btn-travel-go').click(); await settle();
  assert.ok(p.$('btn-send').disabled);
  assert.match(p.$('turn-status').textContent, /正在換區/);
  await p.say('往前走');
  assert.equal(api.posts().length, 0);
  assert.equal(p.$('action-input').value, '往前走');
  move.release(); await settle(120);
  assert.ok(!p.$('btn-send').disabled);
  await p.say('往前走');
  assert.equal(api.posts().length, 1);
});

test('a voided turn that was found to stand by itself: the same words afterwards are a new turn', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('看看四周');
  const timeout = globalThis.setTimeout, later = [];
  globalThis.setTimeout = (fn, ms, ...a) => (ms === 5000 ? (later.push(fn), 0) : timeout(fn, ms, ...a));        // the first look of its own
  api.void('t_1', 'server_restarted'); api.streams.at(-1).now(); await settle(80);
  api.commit('t_1', '你看了看四周。', { corrected: { code: 'corrected', message: '' } });
  assert.equal(later.length, 1);
  later[0](); await settle(120);
  assert.match(p.$('story-log').textContent, /你看了看四周/);
  await p.say('看看四周');
  assert.equal(api.posts().length, 2);
});

test('a voided turn of before this page was opened is asked about too, and it is not said that nothing changed', async () => {
  for (const stands of [true, false]) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const before = await open(api);
    await before.say('走回村子');
    api.void('t_1', 'server_restarted');
    const p = await open(api);
    assert.match(p.$('story-log').textContent, words('void.checking'));
    assert.doesNotMatch(p.$('story-log').textContent, /沒有任何改變/);
    if (stands) api.commit('t_1', '你回到村子。', { corrected: { code: 'corrected', message: '' } });
    await p.say('走回村子');
    assert.equal(api.posts().length, stands ? 1 : 2);
    if (stands) { assert.match(p.$('story-log').textContent, /你回到村子/); await p.say('走回村子'); assert.equal(api.posts().length, 2); }
  }
});

test('a button pressed for one notice and let go over the next answers neither, however long that takes', async () => {
  const api = playApi({ ids: true });
  const asked = (n, more) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明', ...more });
  const player = api.signIn('p_a');
  player.consent = asked(1, { state: 'granted', version: 1 });
  const p = await open(api);
  p.$('btn-consent').click();
  const pressed = p.$('btn-consent-agree');
  player.consent = asked(2, { version: 1 });
  p.$('btn-refresh-status').click(); await settle(80);
  await fresh();
  pressed.click(); await settle(80);
  assert.equal(api.count('PUT /me/consent'), 0);
  assert.notEqual(p.$('btn-consent-agree'), pressed);
  p.$('btn-consent-agree').click(); await settle(80);
  assert.equal(player.consent.state, 'granted');
  assert.equal(player.consent.version, 2);
});

test('no answer about the last ones: that is said meanwhile, and after a while the player can go on', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('往前走');
  api.void('t_1', 'server_restarted'); api.streams.at(-1).now(); await settle(80);
  const timeout = globalThis.setTimeout, later = [];
  globalThis.setTimeout = (fn, ms, ...a) => (ms === 10000 ? (later.push(fn), 0) : timeout(fn, ms, ...a));
  api.rule('GET /turns/t_1', { hold: true });
  await p.say('往前走');
  assert.match(p.$('turn-status').textContent, /正在核對/);
  assert.equal(later.length, 1);
  later[0](); await settle(80);
  assert.ok(!p.$('btn-send').disabled);
  assert.equal(api.posts().length, 1);
  assert.equal(p.$('action-input').value, '往前走');
  assert.notEqual(p.$('action-error').textContent, '');
  assert.doesNotMatch(p.$('turn-status').textContent, /正在核對/);
});

test('the window a scene’s page opened for the sign-in ends without one: it goes on to where that page is said, and nowhere else does', async () => {
  for (const marked of [true, false]) {
    const api = playApi();
    const url = 'http://test/?login_error=not_member';
    const went = [];
    const p = await open(api, url, { ready: (w) => { w.location.replace = (to) => went.push(to); w.sessionStorage = { getItem: (k) => (marked && k === 'seed.signin.window' ? '1' : null) }; } });
    assert.deepEqual(went, marked ? ['/clients/shell/signed-in.html?login_error=not_member'] : []);
    assert.equal(api.count('GET /session'), marked ? 0 : 1);
    assert.equal(p.text().includes(t('login.error.not_member')), !marked);
  }
});

test('a sign-in that ends on the text client clears the mark left in that window', async () => {
  const api = playApi();
  api.signIn('p_a');
  const p = await open(api, 'http://test/', { ready: (w) => w.sessionStorage.setItem('seed.signin.window', '1') });
  assert.equal(p.window.sessionStorage.getItem('seed.signin.window'), null);
});

test('cancelled, sent again at once, refused, taken, and slow: each time it says what it waits for, and never which try it is', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const p = await open(api);
  const says = () => p.$('turn-status').textContent;
  await p.say('往前走'); api.run('t_1'); api.streams.at(-1).send(1001, 'started'); await settle();
  assert.equal(says(), t('turn.running'));
  p.$('btn-cancel-turn').click(); await settle();
  api.void('t_1', 'cancelled'); api.streams.at(-1).now(); await settle(80);
  assert.equal(says(), t('void.cancelled.began'));
  p.late.length = 0;
  api.rule('POST /turns', { before: LAST_TURN, times: 2 }); p.slow = true;
  await p.say('往回走');
  assert.equal(says(), t('turn.retrying.last_turn'));
  const again = async () => { p.held.splice(0).forEach((go) => go()); await settle(80); };
  await again(); assert.equal(says(), t('turn.retrying.last_turn'));
  await again(); assert.equal(api.turnsOf('p_a').length, 2);
  api.run('t_2'); api.streams.at(-1).send(1001, 'started'); await settle();
  assert.equal(says(), t('turn.running'));
  const [status, put] = [p.$('turn-status'), []];
  const own = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(status), 'textContent');
  Object.defineProperty(status, 'textContent', { configurable: true, get() { return own.get.call(this); }, set(v) { put.push(v); own.set.call(this, v); } });
  const from = p.late.findIndex(([ms]) => ms === 20000), [short, long] = p.late.slice(from);      // (a quiet stream is given up after 45 s too)
  assert.deepEqual([p.late.filter(([ms]) => ms === 20000).length, long[0]], [1, 45000]);
  short[1](); await settle(); api.streams.at(-1).send(1002, 'queued', { position: 0 }); await settle(80);      // (something that changes nothing: drawn again)
  long[1](); await settle(); p.looked(); await settle(80);
  assert.deepEqual(put, [t('turn.slow.1'), t('turn.slow.2')]);   // each is written once: it is read out once
  await p.end('終於。');
  assert.equal(says(), t('turn.committed'));
  assert.deepEqual(api.turnsOf('p_a').map((x) => x.action), ['往前走', '往回走']);
});

test('refused each time: the words are in the input again, why is said, and one press sends them', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const p = await open(api);
  api.rule('POST /turns', { before: LAST_TURN, times: 5 });
  await p.say('往前走');
  assert.equal(api.posts().length, 5); assert.equal(api.turnsOf('p_a').length, 0);
  assert.equal(p.$('action-input').value, '往前走');
  assert.ok(p.$('turn-status').textContent.startsWith(t('error.last_turn')));
  p.button(t('play.retrySubmit')).click(); await settle(80);
  assert.equal(api.turnsOf('p_a').length, 1);
  assert.equal(new Set(api.posts().map((r) => r.body.client_turn_id)).size, 1);
});

/** The page with a turn that is being written; `says()`: the status line; `long(n)`: so long has it been written. */
async function writing(more = {}) {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const p = await open(api);
  await p.say('往前走'); api.run('t_1'); api.streams.at(-1).send(1001, 'started'); await settle();
  const from = p.late.findIndex(([ms]) => ms === 20000), waits = p.late.slice(from, from + 2);
  return Object.assign(p, { says: () => p.$('turn-status').textContent, long: async (n) => { waits[n - 1][1](); await settle(80); }, ...more });
}

test('that it is still written is said only while it is, and while the server is there to say so', async () => {
  const p = await writing();
  await p.long(1); assert.equal(p.says(), t('turn.slow.1'));
  p.slow = true; p.api.streams.at(-1).drop(); await settle(80);              // the stream ends: said at once, not when it is tried again
  assert.equal(p.says(), t('turn.reconnecting'));
  p.slow = false; p.held.splice(0).forEach((go) => go()); await settle(80);     // and is there again
  assert.equal(p.says(), t('turn.slow.1'));
  await p.long(2); assert.equal(p.says(), t('turn.slow.2'));
  const timeout = globalThis.setTimeout;                       // (between two polls without an answer)
  globalThis.setTimeout = (fn, ms, ...x) => ([5000, 10000, 20000, 30000].includes(ms) ? (setImmediate(fn), 0) : timeout(fn, ms, ...x));
  p.api.down = true; p.api.streams.at(-1).drop(); await settle(200);          // nobody answers: whether it is written, nobody knows
  assert.equal(p.says(), t('turn.reconnecting'));
  p.api.down = false; await settle(300); assert.equal(p.says(), t('turn.slow.2'));
  globalThis.setTimeout = timeout;
  const q = await writing(); await q.long(1);
  q.api.streams.at(-1).send(1003, 'narration', { segment: 0, text: '風停了。' }); await settle(80);
  assert.equal(q.says(), t('turn.narrating'));
  await q.long(2); assert.equal(q.says(), t('turn.narrating'));
});

test('the server knows nothing of the turn any more: that is said, and nothing after it says that it is written', async () => {
  const p = await writing(); await p.long(1);
  p.api.rule('GET /turns/t_1', { before: [404, 'turn_not_found'], times: 9 }); p.api.streams.at(-1).drop(); await settle(200);
  assert.equal(p.says(), t('turn.lost'));
  await p.long(2); assert.equal(p.says(), t('turn.lost'));
});

test('the server knows nothing of a turn that waited in the queue: that is said as well, whether the page was connecting again or not', async () => {
  for (const again of [true, false]) {
    const api = playApi({ ids: true }); api.signIn('p_a');
    const p = await open(api); await p.say('往前走');
    p.slow = again;
    api.rule('GET /turns/t_1', { before: [404, 'turn_not_found'], times: 9 }); api.streams.at(-1).drop(); await settle(80);
    if (again) { assert.equal(p.$('turn-status').textContent, t('turn.reconnecting')); p.slow = false; p.held.splice(0).forEach((go) => go()); }
    await settle(200); assert.equal(p.$('turn-status').textContent, t('turn.lost'), String(again));
  }
});

test('words that were refused while something else was written stay, with a way to send them, whatever is sent next', async () => {
  for (const how of ['refused', 'another turn']) {
    const api = playApi({ ids: true }); api.signIn('p_a');
    const p = await open(api); p.slow = true;
    if (how === 'refused') api.rule('POST /turns', { before: LAST_TURN, times: 5 }); else api.rule('POST /turns', { before: LAST_TURN });
    await p.say('第一句'); p.$('action-input').write('後來寫的');
    if (how === 'another turn') api.otherTab('p_a', '別處送的');
    for (let i = 0; i < 5; i += 1) { p.held.splice(0).forEach((go) => go()); await settle(80); }
    assert.equal(p.$('action-input').value, '後來寫的', how);
    if (how === 'another turn') { assert.ok(p.$('btn-send').disabled); await p.end('別處的回答。'); }
    p.slow = false; await p.say('後來寫的'); await p.end();
    assert.deepEqual(p.story().filter(([x]) => x === '第一句'), [['第一句', 'failed']], how);
    p.button(t('play.retrySubmit')).click(); await settle(80);
    assert.deepEqual(api.turnsOf('p_a').filter((x) => x.action === '第一句').length, 1, how);
    await p.end(); assert.deepEqual(p.story().filter(([x]) => x === '第一句'), [['第一句', 'ok']], how);
  }
});

test('words that are sent again after others: the story is in the order of the server, whatever became of the first send', async () => {
  for (const [how, order] of [['refused', ['後來寫的', '第一句', '最後的']], ['never arrived', ['後來寫的', '第一句', '最後的']], ['arrived', ['第一句', '後來寫的', '最後的']]]) {
    const api = playApi({ ids: true }); api.signIn('p_a');
    const p = await open(api); p.slow = true;
    if (how === 'refused') api.rule('POST /turns', { before: LAST_TURN, times: 5 });
    else { if (how === 'arrived') api.rule('POST /turns', { after: 'network' }); api.rule('POST /turns', { before: 'network', times: how === 'arrived' ? 4 : 5 }); }
    await p.say('第一句'); p.$('action-input').write('後來寫的');
    for (let i = 0; i < 5; i += 1) { p.held.splice(0).forEach((go) => go()); await settle(80); }
    p.slow = false;
    if (how === 'arrived') api.commit('t_1');
    await p.say('後來寫的'); await p.end();
    const held = how === 'refused' ? api.rule('POST /turns', { hold: true }) : null;
    p.button(t('play.retrySubmit'))?.click(); await settle(80);
    if (held) { assert.deepEqual(p.story().map(([x]) => x), order.slice(0, 2)); held.release(); await settle(80); }     // (at the end from when it is sent)
    await p.end();
    await p.say('最後的'); await p.end();
    assert.deepEqual(p.story().map(([x]) => x), order, how);
    assert.deepEqual(api.turnsOf('p_a').slice().sort((a, b) => a.seq - b.seq).map((x) => x.action), order, how);
  }
});

test('the words of a turn that came to nothing are put in the input again: what was being written can be had back', async () => {
  const p = await writing(); const input = p.$('action-input');
  input.write('寫到一半'); p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await settle(80);
  p.button(t('play.resend')).click(); assert.equal(input.value, '往前走');
  await p.say('往前走'); p.api.void('t_2', 'cancelled'); p.api.streams.at(-1).now(); await settle(80);
  await p.say('往回走'); p.api.void('t_3', 'cancelled'); p.api.streams.at(-1).now(); await settle(80);
  input.write('寫到一半');
  const again = p.$('story-log').querySelectorAll('button').filter((b) => b.textContent === t('play.resend'));
  again.at(-1).click(); assert.equal(input.value, '往回走'); again.at(0).click(); assert.equal(input.value, '往前走');      // (one after another: neither is what they were writing)
  assert.ok(!p.$('btn-undo-fill').hidden); p.$('btn-undo-fill').click();
  assert.equal(input.value, '寫到一半'); assert.ok(p.$('btn-undo-fill').hidden);
});

test('the answer to a cancellation comes when another turn is waited for: it says nothing about that one', async () => {
  const p = await writing();
  const late = p.api.rule('DELETE /turns/t_1', { hold: true });
  p.$('btn-cancel-turn').click(); await settle();
  p.api.void('t_1', 'cancelled'); p.api.streams.at(-1).now(); await settle(80);
  await p.say('再往前'); late.release(); await settle(80);
  assert.doesNotMatch(p.$('notice').textContent, words('turn.cancelRequested'));       // (hidden again at once here: what it said is still in it)
});

test('a background view change warns when pending words return to an empty input', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  const post = api.rule('POST /turns', { hold: true, before: 'network' });
  await p.say('甲句');
  api.rule('GET /me', { before: [409, 'view_changed'] });
  p.looked(); await settle(120);
  post.release(); await settle(120);
  assert.equal(p.$('action-input').value, '甲句');
  assert.match(p.$('notice').textContent, words('error.view_changed.unsure', 'turn.uncertain'));
});

test('withdrawal with an explicit null character starts over instead of rendering the wrapper', async () => {
  const api = playApi({ ids: true });
  const consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  api.signIn('p_a').consent = consent;
  const real = api.fetch;
  api.fetch = async (url, init) => String(url).endsWith('/me/consent')
    ? Response.json({ me: null, consent: { ...consent, state: 'declined' } }, { headers: { 'X-Seed-View-Checked': '1' } })
    : real(url, init);
  const p = await open(api);
  p.$('btn-consent').click();
  p.$('btn-consent-decline').click(); await settle(80);
  assert.ok(p.over());
});

test('an unsaved logout clears drafts and warns on the login page, unlike an ordinary busy response', async () => {
  for (const failure of [[503, 'logged_out_unsaved'], [503, 'server_busy', { message: '你已登出，但伺服器暫時無法記錄，會自動重試。' }]]) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const p = await open(api);
    p.$('action-input').write('草稿');
    api.rule('POST /auth/logout', { before: [503, 'server_busy'] });
    p.$('btn-logout').click(); await settle(80);
    assert.ok(!p.over());
    assert.equal(p.$('action-input').value, '草稿');
    api.rule('POST /auth/logout', { after: failure });
    p.$('btn-logout').click(); await settle(80);
    assert.ok(p.over());
    assert.equal(p.$('action-input').value, '');
    const next = await open(api, p.window.went.at(-1));
    assert.match(next.$('login-error').textContent, /已登出.*重試/);
  }
});

test('a 200 without a session does not start a page or prove a read', async () => {
  for (const initial of [true, false]) {
    const api = playApi();
    api.signIn('p_a');
    if (!initial) api.rule('GET /session', {});
    api.rule('GET /session', { before: [200, 'missing'] });
    const p = await open(api);
    assert.equal(api.count('GET /me'), initial ? 0 : 1);
    assert.match(p.text(), words('error.network'));
  }
});

test('closing and reopening the notice cannot start a second write ahead of the first', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  player.consent = { state: 'declined', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  const p = await open(api);
  const late = api.rule('PUT /me/consent', { hold: true });
  p.$('btn-consent').click(); p.$('btn-consent-agree').click(); await settle();
  p.$('btn-consent-close').click(); p.$('btn-consent').click();
  assert.ok(p.$('btn-consent-decline').disabled);
  late.release(); await settle(80);
  p.$('btn-consent').click(); p.$('btn-consent-decline').click(); await settle(80);
  assert.equal(player.consent.state, 'declined');
});

test('a status read before a consent write cannot put back the old answer', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  player.consent = { state: 'declined', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  const p = await open(api);
  const late = api.rule('GET /me', { hold: true });
  p.$('btn-refresh-status').click(); await settle();
  p.$('btn-consent').click(); p.$('btn-consent-agree').click(); await settle(80);
  assert.equal(player.consent.state, 'granted');
  late.release(); await settle(80);
  p.$('btn-consent').click();
  assert.equal(p.$('consent-current').textContent, t('consent.current.granted'));
});

test('a change of view hides drafts even when the next session cannot be read', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  p.$('btn-support').click(); await settle();
  p.$('support-input').write('甲的問題'); p.$('action-input').write('甲的草稿');
  api.signIn('p_b');
  api.rule('GET /session', { before: 'network', times: 10 });
  p.$('btn-refresh-status').click(); await settle(100);
  assert.ok(api.requests.some((r) => r.status === 409));
  assert.ok(!p.$('support-dialog').open);
  assert.doesNotMatch(p.text(), /甲的問題|甲的草稿/);
});

for (const what of ['draft', 'reply']) test('a late support response leaves the newer ' + what, async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  const list = api.rule('GET /support/messages', { hold: what === 'reply' });
  p.$('btn-support').click(); await settle();
  const post = api.rule('POST /support/messages', { hold: true });
  p.$('support-input').write('第一句');
  p.$('support-form').dispatchEvent({ type: 'submit', preventDefault() {} }); await settle();
  p.$('support-input').write('第二句');
  post.release(); await settle(80);
  api.streams.at(-1).send(1, 'done', { text: '客服回覆' }); await settle();
  list.release(); await settle(80);
  if (what === 'draft') assert.equal(p.$('support-input').value, '第二句');
  else assert.match(p.$('support-log').textContent, /客服回覆/);
});

test('late history does not replace the newer turn with the one active at startup', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a'); api.otherTab('p_a', '前一句');
  const list = api.rule(/^GET \/turns$/, { hold: true });
  const p = await open(api);
  api.commit('t_1', '第一則回應');
  await p.say('下一句');
  assert.equal(api.posts().length, 1);
  list.release(); await settle(80);
  api.commit('t_2', '第二則回應'); api.streams.find((s) => s.turnId === 't_2').now(); await settle(80);
  assert.match(p.$('story-log').textContent, /第二則回應/);
  assert.match(p.$('story-log').textContent, /第一則回應/);
});

test('a late turn leaves the newer opening and suggestions even when refresh fails', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  const p = await open(api);
  await p.say('看看');
  api.commit('t_1', '山上', { suggestions: ['追問舊區'] });
  player.version += 1; player.zone = player.opening = 'z-2';
  p.$('btn-refresh-status').click(); await settle(80);
  assert.ok(!p.$('opening-card').hidden);
  api.rule('GET /me', { before: 'network', times: 10 });
  api.streams.at(-1).now(); await settle(100);
  assert.ok(!p.$('opening-card').hidden);
  assert.doesNotMatch(p.$('suggestions-list').textContent, /追問舊區/);
});

test('the same words are checked again if a void is corrected during backoff', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('走');
  api.void('t_1', 'server_restarted'); api.streams.at(-1).now(); await settle(80);
  const post = api.rule('POST /turns', { before: [503, 'zone_busy'], hold: true });
  await p.say('走');
  assert.equal(post.held.length, 1);
  api.commit('t_1', '已經走了', { corrected: { code: 'corrected' } });
  post.release(); await settle(160);
  assert.equal(api.turnsOf('p_a').length, 1);
  assert.match(p.$('story-log').textContent, /已經走了/);
  assert.ok(!p.$('btn-send').disabled);
});

test('the action input clears when the send composed its characters', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  await p.say('か\u3099');
  assert.equal(api.posts()[0].body.action, 'が');
  assert.equal(p.$('action-input').value, '');
});

test('support does not promise a fixed retention period', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const p = await open(api);
  p.$('btn-support').click(); await settle();
  assert.doesNotMatch(p.$('support-dialog').textContent, /保留\s*\d+\s*天/);
});

test('failure to withdraw after closing the dialog is visible on the page', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  player.consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  const p = await open(api);
  const late = api.rule('PUT /me/consent', { hold: true, before: [503, 'server_busy'] });
  p.$('btn-consent').click(); p.$('btn-consent-decline').click(); await settle();
  p.$('btn-consent-close').click(); late.release(); await settle(80);
  assert.equal(player.consent.state, 'granted');
  assert.ok(p.$('notice').visible && p.$('notice').textContent);
});

test('withdrawal from character creation needs no new character or invented notice version', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  player.consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  api.reset('p_a', { again: false });
  const p = await open(api);
  assert.ok(p.$('view-create').visible);
  assert.ok(p.$('btn-consent').visible);
  p.$('btn-consent').click();
  assert.ok(p.$('consent-dialog').open && !p.$('btn-consent-agree').visible);
  p.$('btn-consent-decline').click(); await settle(80);
  assert.deepEqual(api.requests.find((r) => r.line === 'PUT /me/consent').body, { collect: false });
  assert.equal(player.consent.state, 'declined');
  assert.ok(!p.over() && p.$('view-create').visible && !p.$('consent-dialog').open);
  assert.match(p.$('notice').textContent, words('consent.saved.declined'));
});

test('a day asleep after a lost response: read the accepted id instead of posting again', async (t) => {
  let now = Date.now();
  t.mock.method(Date, 'now', () => now);
  const api = playApi({ ids: true });
  api.signIn('p_a');
  const p = await open(api);
  p.slow = true;
  api.rule('POST /turns', { after: 'network' });
  await p.say('買一個');
  api.commit('t_1', '成交了');
  now += 86401000; p.held.shift()(); await settle(100);
  assert.equal(api.posts().length, 1);
  assert.match(p.$('story-log').textContent, /成交了/);
});

test('a failed send before history arrives does not strand the active turn', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a'); api.otherTab('p_a', '前一句');
  const list = api.rule(/^GET \/turns$/, { hold: true });
  const p = await open(api);
  api.rule('POST /turns', { before: 'network', times: 5 });
  await p.say('下一句'); await settle(160);
  list.release(); await settle(100);
  assert.equal(api.streams.length, 1);
  await p.end('先前的回答');
  assert.match(p.$('story-log').textContent, /先前的回答/);
  assert.equal(p.$('action-input').value, '下一句');
});

test('a temporary error checking a correction leaves the next check scheduled', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const p = await open(api);
  const later = [], timeout = globalThis.setTimeout;
  globalThis.setTimeout = (fn, ms, ...a) => ms === 5000 ? (later.push(fn), 0) : timeout(fn, ms, ...a);
  await p.say('走');
  api.void('t_1'); api.streams.at(-1).now(); await settle(80);
  api.rule('GET /turns/t_1', { before: 'network' });
  p.late.length = 0;                 // discard the slow-turn hint, also at 20 seconds
  await later.shift()();
  api.commit('t_1', '已經走了', { corrected: { code: 'corrected' } });
  const next = p.late.find(([ms]) => ms === 20000);
  assert.ok(next);
  await next[1](); await settle(80);
  assert.match(p.$('story-log').textContent, /已經走了/);
});

test('a proxy 404 is no proof a voided turn is gone', async () => {
  const api = playApi({ ids: true }); api.signIn('p_a');
  const p = await open(api);
  await p.say('走');
  api.void('t_1'); api.streams.at(-1).now(); await settle(80);
  api.commit('t_1', '已經走了', { corrected: { code: 'corrected' } });
  globalThis.fetch = (url, init) => String(url).endsWith('/turns/t_1') ? new Response('proxy', { status: 404 }) : api.fetch(url, init);
  await p.say('走');
  assert.equal(api.posts().length, 1);
  assert.equal(p.$('action-input').value, '走');
});

test('a late withdrawal rechecks the choice after another tab moved', async () => {
  for (const granted of [true, false]) {
    const api = playApi({ ids: true });
    const player = api.signIn('p_a');
    player.consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
    const p = await open(api);
    const late = api.rule('PUT /me/consent', { hold: true });
    p.$('btn-consent').click(); p.$('btn-consent-decline').click(); await settle();
    assert.equal(late.held.length, 1);
    player.zone = 'z-2'; player.version += 1;
    if (granted) player.consent.state = 'granted';
    p.$('btn-refresh-status').click(); await settle(80);
    const reads = api.count('GET /me');
    late.release(); await settle(100);
    p.$('btn-consent').click();
    assert.equal(p.$('consent-current').textContent, t('consent.current.' + player.consent.state));
    assert.ok(api.count('GET /me') > reads);
    if (granted) assert.notEqual(p.$('notice').textContent, t('consent.saved.declined'));
    assert.equal(api.count('PUT /me/consent'), 1);
  }
});

test('withdrawal without a character still succeeds when the proxy strips the view check', async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a', { character: false });
  player.consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  const p = await open(api);
  api.unchecked = true;
  p.$('btn-consent').click(); p.$('btn-consent-decline').click(); await settle(120);
  assert.equal(player.consent.state, 'declined');
  assert.equal(api.count('PUT /me/consent'), 1);
  assert.ok(!p.over() && p.$('view-create').visible && !p.$('consent-dialog').open);
  assert.match(p.$('notice').textContent, words('consent.saved.declined'));
});

test('a successful answer returning a new unanswered notice still requires a choice', async () => {
  for (const playing of [true, false]) for (const move of [false, true]) {
    const api = playApi({ ids: true });
    const player = api.signIn('p_a');
    const notice = (n) => ({ state: 'unanswered', version: null, current_version: n, question: '說明 ' + n, notice: '請閱讀' });
    player.consent = notice(1);
    if (playing) Object.assign(player.consent, { state: 'granted', version: 1 });
    const fetch = api.fetch;
    api.fetch = async (url, init) => {
      const response = await fetch(url, init);
      if (!String(url).endsWith('/me/consent') || player.consent.current_version !== 1) return response;
      const { me } = await response.json();
      me.consent = player.consent = notice(2);
      if (move) me.state_version = ++player.version;
      return Response.json({ me }, { headers: response.headers });
    };
    const p = await open(api);
    if (playing) p.$('btn-consent').click();
    p.$('btn-consent-agree').click(); await settle(100);
    assert.ok(p.$('consent-dialog').open && p.$('btn-consent-close').hidden);
    assert.equal(p.$('consent-question').textContent, '說明 2');
    assert.equal(p.$('view-play').visible, playing);
    await fresh(); p.$('btn-consent-decline').click(); await settle(160);
    assert.ok(p.$('view-play').visible && !p.$('consent-dialog').open);
  }
});

for (const route of ['me/consent', 'travel', 'turns/t_1']) test('empty 200 is not a player or a turn: ' + route, async () => {
  const api = playApi({ ids: true });
  const player = api.signIn('p_a');
  player.consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '說明' };
  if (route === 'turns/t_1') api.otherTab('p_a', '走');
  const fetch = api.fetch;
  api.fetch = async (url, init) => String(url).endsWith('/' + route)
    ? Response.json({}, { headers: { 'X-Seed-View-Checked': '1' } }) : fetch(url, init);
  const p = await open(api);
  const previous = p.$('status-list').textContent;
  if (route === 'me/consent') { p.$('btn-consent').click(); p.$('btn-consent-decline').click(); }
  if (route === 'travel') { p.document.querySelector('.travel-dest').click(); p.$('btn-travel-go').click(); }
  await settle(120);
  assert.equal(p.$('status-list').textContent, previous);
  assert.equal(p.$('btn-consent').hidden, false);
  assert.match(p.$(({ 'me/consent': 'consent-error', travel: 'travel-error', 'turns/t_1': 'notice' })[route]).textContent, words('error.network'));
});

test('a turn snapshot must belong to the turn being attached', async () => {
  const api = playApi({ ids: true });
  api.signIn('p_a'); api.otherTab('p_a', '走');
  const fetch = api.fetch;
  api.fetch = async (url, init) => String(url).endsWith('/turns/t_1')
    ? Response.json({ turn: { id: 't_other', status: 'queued' } }, { headers: { 'X-Seed-View-Checked': '1' } }) : fetch(url, init);
  const p = await open(api);
  assert.match(p.$('notice').textContent, words('error.network'));
  assert.equal(api.streams.length, 0);
});
