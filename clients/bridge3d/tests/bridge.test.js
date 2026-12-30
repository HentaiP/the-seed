// The bridge against the player API in memory (play-api.js): what is sent, as whom, how often, and what the scene hears.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { Status } from '../src/bridge.js';
import { describeProgress } from '../src/messages.js';
import { t } from '../../web/src/strings.js';
import { REPLY, finish, page } from './page.js';
import { LAST_TURN, playApi, settle } from '../../web/tests/play-api.js';

/** The next send is taken, but every answer is lost. */
const LOST = (api) => { api.rule('POST /turns', { after: 'network' }); api.rule('POST /turns', { times: 4, before: 'network' }); };

/** A server of before RFC-0004 §2.15 to §2.17: no view, no client_turn_id, no passages, no /npcs. The rest are the newer one. */
const older = () => ({ api: playApi() });

const SAID = '我對守門人說：「在嗎」';

// ───────────────────────────────── one player, one connection

test('connect, talk: one post, the parts in order, the state from the server', async () => {
  const w = page();
  assert.equal((await w.bridge.connect()).status, Status.READY);
  assert.equal((await w.bridge.talk('守門人', '門開了嗎？')).turnId, 't_1');
  await settle();
  await finish(w);
  assert.equal(w.api.turn('t_1').action, '我對守門人說：「門開了嗎？」');
  assert.deepEqual(w.of('turn-part').flatMap((e) => e.parts), [{ kind: 'narration', text: '他抬起頭。' },
    { kind: 'line', speaker: '守門人', text: '門還開著。' }]);
  const [done] = w.of('turn-done');
  assert.deepEqual([done.npc, done.zone, done.submissionId], ['守門人', 'z-1', w.of('turn-start')[0].submissionId]);
  assert.deepEqual(done.suggestions, ['再問一次']);
  assert.equal(w.bridge.state.stateVersion, 4);
  assert.equal(w.bridge.state.turnActive, false);
  assert.equal(w.api.posts().length, 1);
  assert.deepEqual(w.errors, []);
  w.bridge.close();
});

test('one turn at a time: a second send is refused here and never reaches the server', async () => {
  const w = page();
  await w.bridge.connect();
  const first = w.bridge.talk('守門人', '一');
  await assert.rejects(w.bridge.act('二'), { code: 'turn_in_progress' });
  await first;
  await assert.rejects(w.bridge.act('二'), { code: 'turn_in_progress' });
  await assert.rejects(w.bridge.travel('z-2'), { code: 'turn_in_progress' });
  await settle();
  await finish(w);
  assert.equal(w.api.posts().length, 1);
  w.bridge.close();
});

test('a lost answer: the same id is sent again, answered 200, one turn exists', async () => {
  const w = page();
  await w.bridge.connect();
  w.api.rule('POST /turns', { after: 'network' });
  const sent = await w.bridge.talk('守門人', '在嗎');
  assert.equal(sent.reused, true);
  await settle();
  await finish(w);
  assert.deepEqual(w.api.posts().map((r) => [r.body.client_turn_id, r.status]), [['id1', 202], ['id1', 200]]);
  assert.equal(w.api.turnsOf('p_a').length, 1);
  assert.equal(w.of('turn-done').length, 1);
  w.bridge.close();
});

test('gave up sending: the same words later are the same submission and the same id; the scene is told once', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.api.down = true;
  await assert.rejects(w.bridge.talk('守門人', '在嗎'));
  assert.deepEqual(w.of('turn-failed').map((e) => e.uncertain), [true]);
  assert.deepEqual(w.of('connection')[0], { online: false });
  w.api.down = false;
  await settle();                                              // the bridge finds the server again by itself
  assert.equal(w.bridge.state.status, Status.READY);
  assert.deepEqual(w.of('connection').at(-1), { online: true });
  assert.equal((await w.bridge.talk('守門人', '在嗎')).reused, false);
  await settle();
  await finish(w);
  assert.equal(new Set(w.api.posts().map((r) => r.body.client_turn_id)).size, 1);
  assert.equal(new Set(w.of('turn-start').map((e) => e.submissionId)).size, 1);
  assert.equal(w.api.turnsOf('p_a').length, 1);
});

test('gave up sending but the server had it: a newer server says so, and it is taken up as the same submission', async () => {
  for (const ends of [false, true]) {                          // still running, or over, when the server is back
    const w = page({ api: playApi({ ids: true }) });
    await w.bridge.connect();
    LOST(w.api);
    const unread = ends && w.api.rule('GET /me', { times: 99, before: 'network' });   // it cannot see that the turn runs
    await assert.rejects(w.bridge.act('走回村子', { near: '鐵匠' }));
    if (ends) { w.api.commit('t_1', REPLY); unread.stop(); await w.bridge.connect(); }
    await settle(80);
    if (!ends) await finish(w);
    const [done] = w.of('turn-done');
    assert.deepEqual([done.submissionId, done.turnId, done.resumed, done.kind, done.near, done.words],
      [w.of('turn-failed')[0].submissionId, 't_1', true, 'act', '鐵匠', '走回村子']);
    assert.equal(w.of('turn-done').length, 1);
    await w.bridge.act('走回村子');
    assert.equal(w.api.turnsOf('p_a').length, 2);
    w.bridge.close();
  }
});

test('a correction leaves the active turn from /me to be taken up when its last send fails', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect();
  await w.bridge.act('走');
  await settle();
  w.api.void('t_1', 'server_restarted'); w.api.streams[0].now(); await settle();
  w.api.rule('POST /turns', { after: 'network' });
  w.api.rule('POST /turns', { before: 'network', times: 3 });
  const last = w.api.rule('POST /turns', { before: 'network', hold: true });
  const sending = w.bridge.act('看');
  await settle(160);
  assert.equal(last.held.length, 1);
  w.api.commit('t_1');
  w.bridge.on('turn-done', () => w.api.rule('GET /me', { hold: true }));    // before the refresh can restore active_turn
  await w.bridge.connect(); await settle();
  assert.equal(w.of('turn-done')[0].corrected, true);
  last.release(); await assert.rejects(sending); await settle();
  assert.equal(w.api.streams.at(-1).turnId, 't_2');
  w.api.releaseAll();
  w.bridge.close();
});

test('the server had it but cannot say so: it is not guessed; the same words again are the same request, and no second turn', async () => {
  const w = page(older());
  await w.bridge.connect();
  LOST(w.api);
  await assert.rejects(w.bridge.act('走回村子', { near: '鐵匠' }));
  await settle(80);
  await finish(w);                                             // taken up as the turn it is, which nobody here wrote
  const [failed] = w.of('turn-failed');
  const [done] = w.of('turn-done');
  assert.equal(failed.uncertain, true);
  assert.notEqual(done.submissionId, failed.submissionId);
  assert.equal(done.near, null);
  assert.deepEqual(await w.bridge.act('走回村子', { near: '鐵匠' }), { turnId: 't_1', reused: true });
  await settle();
  assert.deepEqual(w.of('turn-known').map((e) => [e.submissionId, e.known]), [[failed.submissionId, done.submissionId]]);
  assert.equal(w.of('turn-done').length, 1);                   // not said twice
  assert.equal(w.bridge.state.turnActive, false);
  assert.equal(w.api.turnsOf('p_a').length, 1);
  await w.bridge.act('走回村子');                              // now it is known: said again it is a new turn
  assert.equal(w.api.turnsOf('p_a').length, 2);
});

test('an older turn with the same words is never taken for a send that failed, also before the turns were read', async () => {
  for (const ids of [false, true]) {
    const w = page({ api: playApi({ ids }) });
    w.api.otherTab('p_a', '看看四周');
    w.api.commit('t_1', REPLY);
    const turns = w.api.rule('GET /turns', { hold: true });
    await w.bridge.connect();                                  // ready, and the turns of before are not here yet
    w.api.rule('POST /turns', { times: 5, before: 'network' });
    await assert.rejects(w.bridge.act('看看四周'));
    turns.release();
    await w.bridge.connect();
    await settle(80);
    assert.equal(w.of('turn-done').length, 0);
    assert.equal((await w.bridge.act('看看四周')).reused, false);
    assert.equal(w.api.turnsOf('p_a').length, 2);
    w.bridge.close();
  }
});

test('nor is a turn another tab sent; after a conflict the words get a new id', async () => {
  const w = page();
  w.api.otherTab('p_a', SAID);
  w.api.commit('t_1', REPLY);
  await w.bridge.connect();
  await settle();
  w.api.rule('POST /turns', { times: 5, before: 'network' });
  await assert.rejects(w.bridge.talk('守門人', '在嗎'));
  await settle();
  assert.equal(w.of('turn-done').length, 0);
  w.api.rule('POST /turns', { before: [409, 'idempotency_conflict'] });
  await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code: 'idempotency_conflict' });
  await w.bridge.talk('守門人', '在嗎');
  const ids = w.api.posts().map((r) => r.body.client_turn_id);
  assert.equal(ids.at(-2), ids[0]);
  assert.notEqual(ids.at(-1), ids[0]);
});

test('an answer that left before the turn ended changes nothing: neither the state nor the turn again', async () => {
  for (const [end, event] of [[(api) => api.commit('t_1', REPLY), 'turn-done'], [(api) => api.void('t_1', 'turn_timeout'), 'turn-void']]) {
    const w = page();
    await w.bridge.connect();
    await w.bridge.act('走');
    await settle();
    const late = w.api.rule('GET /me', { hold: true });
    const connecting = w.bridge.connect();
    await settle();
    end(w.api);
    w.api.streams[0].now();
    await settle();
    const version = w.bridge.state.stateVersion;
    late.release();
    await connecting;
    await settle();
    assert.equal(w.bridge.state.stateVersion, version);
    assert.equal(w.bridge.state.turnActive, false);
    assert.deepEqual([w.of('turn-start').length, w.of(event).length], [1, 1]);
  }
});

test('the stream is cut after its first events: taken up with Last-Event-ID, the parts once, nothing posted again', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  const [first] = w.api.streams;
  first.send(1001, 'started');
  first.send(1003, 'narration', { segment: 0, text: '他抬起頭。\n\n' });
  await settle();
  assert.equal(w.of('turn-part').length, 0);                   // who speaks is not known before the commit
  first.drop();
  await settle();
  const second = w.api.streams[1];
  assert.equal(second.lastEventId, 1003);
  const t = w.api.commit('t_1', REPLY);
  second.send(1004, 'narration', { segment: 1, text: REPLY.slice(7) });
  second.send(1005, 'committed', { narration: REPLY, passages: t.passages, state: t.state, suggestions: [] });
  await settle();
  assert.equal(w.api.posts().length, 1);
  assert.deepEqual(w.of('turn-part').map((e) => e.parts.map((x) => x.kind)), [['narration', 'line']]);
  assert.equal(w.of('turn-done').length, 1);
  w.bridge.close();
});

test('the server goes away in the middle: offline is said once, then the turn\'s result still arrives', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  w.api.streams[0].send(1001, 'started');
  await settle();
  w.api.down = true;
  w.api.streams[0].drop();
  await settle(20);
  assert.equal(w.bridge.state.status, Status.OFFLINE);
  await assert.rejects(w.bridge.talk('守門人', '還在嗎'), { code: 'offline' });
  w.api.commit('t_1', REPLY);
  w.api.down = false;
  await settle(80);
  w.api.streams.at(-1).now();
  await settle();
  assert.equal(w.bridge.state.status, Status.READY);
  assert.deepEqual(w.of('connection').map((e) => e.online), [false, true]);
  assert.equal(w.of('turn-done').length, 1);
  assert.equal(w.api.posts().length, 1);
  w.bridge.close();
});

test('back after an outage while the turn still runs: connected again without waiting for its end', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  w.api.down = true;
  w.api.streams[0].drop();
  await settle(20);
  assert.equal(w.bridge.state.status, Status.OFFLINE);
  w.api.down = false;
  await settle(40);
  assert.deepEqual([w.bridge.state.status, w.bridge.state.turnActive], [Status.READY, true]);
});

test('a turn this page never sent, once it is over, is not replayed; its suggestions are offered', async () => {
  const w = page();
  w.api.otherTab('p_a', '看看四周');
  w.api.commit('t_1', REPLY);
  await w.bridge.connect();
  await settle();
  assert.deepEqual(w.bridge.state.suggestions, ['再問一次']);
  assert.equal(w.log.filter(([type]) => type.startsWith('turn')).length, 0);
  w.bridge.close();
});

// ───────────────────────────────── who is signed in

test('1: a submission waiting to be sent again is never sent as the next player', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.holdNaps = true;
  w.api.rule('POST /turns', { before: 'network' });
  const sending = w.bridge.talk('守門人', '在嗎');
  sending.catch(() => {});
  await settle();
  assert.equal(w.held.length, 1);                              // waiting to try again
  w.api.signOut();
  w.nextAnnouncements();                                       // another request finds out: 401
  await settle();
  assert.equal(w.bridge.state.status, Status.LOGIN);
  w.api.signIn('p_b');
  await w.bridge.connect();
  w.wake();
  await settle();
  assert.deepEqual(w.api.posts().map((r) => r.player), ['p_a']);
  await assert.rejects(sending, { code: 'signed_out' });
  assert.equal(w.api.turnsOf('p_b').length, 0);
  assert.equal(w.bridge.state.status, Status.READY);
  assert.equal(w.bridge.state.turnActive, false);
  w.bridge.close();
});

test('1: the player changes in another tab while a send waits: given up', async () => {
  for (const ids of [false, true]) {
  const w = page({ api: playApi({ ids }) });
  await w.bridge.connect();
  await settle();
  w.holdNaps = true;
  w.api.rule('POST /turns', { before: 'network' });
  const sending = w.bridge.talk('守門人', '在嗎');
  sending.catch(() => {});
  await settle();
  w.api.signIn('p_b');
  w.wake();
  await settle();
  await assert.rejects(sending, { code: ids ? 'view_changed' : 'player_changed' });
  assert.deepEqual(w.api.posts().map((r) => [r.player, r.csrf, r.status]),
    [['p_a', 'csrf-1-p_a', null]]);                            // asked who and where before the second: not sent at all
  assert.equal(w.api.turnsOf('p_b').length, 0);
  assert.equal(w.bridge.state.character.name, '旅人p_b');
  assert.deepEqual(w.of('turn-interrupted').map((e) => e.reason), ids ? [] : ['player']);
  assert.deepEqual(w.of('identity').map((e) => e.reason), ids ? ['view_changed', 'player_changed'] : ['player_changed']);
  w.bridge.close();
  }
});

test('2: looking at the tab again finds the other player: everything private is said to go before anything of theirs', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.api.signIn('p_b').zone = 'z-2';
  w.log.length = 0;
  const state = await w.bridge.connect();
  assert.deepEqual([state.status, state.character.name, state.zone.id], [Status.READY, '旅人p_b', 'z-2']);
  const at = w.log.findIndex(([type]) => type === 'identity');
  assert.ok(at >= 0);
  assert.ok(w.log.slice(0, at).every(([, e]) => e.character?.name !== '旅人p_b'));
  w.bridge.close();
});

test('2: a /me of another player is never laid over this one\'s, whichever request brings it', async () => {
  for (const ids of [false, true]) {
  const w = page({ api: playApi({ ids }) });
  await w.bridge.connect();
  await w.bridge.act('走');
  await settle();
  w.api.commit('t_1', REPLY);
  w.api.signIn('p_b').version = 9;                             // the /me after the turn is already theirs
  w.api.streams[0].now();
  await settle();
  assert.equal(w.of('identity').at(-1).reason, 'player_changed');
  assert.equal(w.of('identity').length, ids ? 2 : 1);
  assert.equal(w.bridge.state.character.name, '旅人p_b');
  for (const s of w.of('state')) assert.ok(!(s.character?.name === '旅人p_a' && s.stateVersion === 9));
  w.bridge.close();
  }
});

test('2-1: another player signs in while a look is under way: looked at again after it, and their turns are not taken', async () => {
  for (const ids of [false, true]) {
    const w = page({ api: playApi({ ids }) });
    await w.bridge.connect();
    await settle();
    w.log.length = 0;
    const me = w.api.rule('GET /me', { hold: true });
    w.bridge.connect();                                        // the session said A, and /me is on its way
    await settle();
    w.api.signIn('p_b');
    w.api.otherTab('p_b', '乙的行動');
    w.api.commit('t_1', REPLY, { suggestions: ['乙的建議'] });
    const again = w.bridge.connect();                          // the tab is looked at again
    me.release();
    await again;
    await settle(80);
    assert.deepEqual(w.of('identity').map((e) => e.reason), ids ? ['view_changed', 'player_changed'] : ['player_changed']);
    assert.equal(w.bridge.state.character.name, '旅人p_b');
    for (const s of w.of('state')) assert.ok(!(s.character?.name === '旅人p_a' && s.suggestions.includes('乙的建議')));
    w.bridge.close();
  }
});

test('2-1: nobody looked again: the turns of whoever is signed in now are still not taken for this player\'s', async () => {
  for (const ids of [false, true]) {
    const w = page({ api: playApi({ ids }) });
    const me = w.api.rule('GET /me', { hold: true });
    w.bridge.connect();
    await settle();
    w.api.signIn('p_b');
    w.api.otherTab('p_b', '乙的行動');
    w.api.commit('t_1', REPLY, { suggestions: ['乙的建議'] });
    me.release();
    await settle(80);
    for (const s of w.of('state')) assert.ok(!(s.character?.name === '旅人p_a' && s.suggestions.length));
    assert.equal(w.bridge.state.character.name, '旅人p_b');
    w.bridge.close();
  }
});

test('2-1: nothing is sent while a look is under way', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  const session = w.api.rule('GET /session', { hold: true });
  w.bridge.connect();
  const sending = w.bridge.act('走');
  await settle();
  assert.equal(w.api.posts().length, 0);
  session.release();
  await sending;
  assert.equal(w.api.posts().length, 1);
});

const ASKS = { look: (b) => b.connect(), send: (b) => b.act('走'), travel: (b) => b.travel('z-2'), cancel: (b) => b.cancel(),
  stream: (b, w) => w.api.streams.at(-1).drop() };

test('2-1: the view changed: whatever is asked next, nothing of it is done, what the server said goes, and it starts anew', async () => {
  for (const [how, change, says] of [['another player', (api) => api.signIn('p_b'), ['view_changed', 'player_changed']],
    ['a new character', (api) => api.reset('p_a'), ['view_changed', 'character_remade']], ['signed in again', (api) => api.signIn('p_a'), ['view_changed']]]) {
    for (const [what, ask] of Object.entries(ASKS)) {
      const name = `${how}, ${what}`;
      const w = page();
      await w.bridge.connect();
      if (what === 'stream' || what === 'cancel') await w.bridge.act('先前的');
      await settle();
      change(w.api);
      const turns = w.api.turnsOf('p_a').length;
      await Promise.resolve(ask(w.bridge, w)).catch(() => {});
      await settle(80);
      assert.deepEqual(w.of('identity').map((e) => e.reason), what === 'look' ? says.slice(-1) : says, name);
      if (what === 'look') assert.ok(w.api.requests.every((r) => r.status !== 409), name);     // it asks who it is first
      assert.equal(w.api.turnsOf('p_a').length, turns, name);
      assert.equal(w.api.turnsOf('p_b').length, 0, name);
      assert.equal(w.api.player('p_a').zone, 'z-1', name);
      assert.equal(w.api.turn('t_1')?.cancelRequested, undefined, name);
      assert.equal(w.bridge.state.status, Status.READY, name);
      assert.equal(w.bridge.state.character.name, how === 'another player' ? '旅人p_b' : '旅人p_a', name);
      // GET /session asks what the view is; everything else names the one it is for
      for (const r of w.api.requests) assert.equal(r.view === null, r.line === 'GET /session', r.line);
      assert.equal(w.api.requests.at(-1).view, w.api.view());
      w.bridge.close();
    }
  }
});

test('2-1: the same player signed in again: a turn under way, or ended meanwhile, is this submission still', async () => {
  for (const ends of [false, true]) {
    const w = page();
    await w.bridge.connect();
    await w.bridge.talk('守門人', '在嗎');
    await settle();
    w.api.run('t_1');
    w.api.signIn('p_a');
    if (ends) w.api.commit('t_1', REPLY);
    await w.bridge.connect();
    await settle(80);
    if (!ends) await finish(w);
    assert.deepEqual(w.of('turn-interrupted').map((e) => e.reason), ['view']);
    assert.deepEqual(w.of('turn-done').map((e) => [e.submissionId, e.npc]), [[w.of('turn-start')[0].submissionId, '守門人']]);
    assert.equal(w.api.posts().length, 1);
    w.bridge.close();
  }
});

test('2-1: a send that was not accepted when the view changed: it failed, is not sent by itself, and keeps its id for the same player', async () => {
  for (const [arrived, who] of [[false, 'p_a'], [true, 'p_a'], [false, 'p_b']]) {
    const w = page();
    await w.bridge.connect();
    await settle();
    w.holdNaps = true;
    w.api.rule('POST /turns', arrived ? { after: 'network' } : { before: 'network' });
    const sending = w.bridge.talk('守門人', '在嗎');
    sending.catch(() => {});
    await settle();
    w.api.signIn(who);
    w.holdNaps = false;
    await w.bridge.connect();
    w.wake();
    await assert.rejects(sending, { code: who === 'p_a' ? 'view_changed' : 'player_changed' });
    await settle(80);
    assert.deepEqual(w.of('turn-failed').map((e) => [e.error.code, e.uncertain, e.words]), who === 'p_a' ? [['view_changed', true, '在嗎']] : []);
    assert.equal(w.api.posts().length, 1);
    if (arrived) {                                             // it had: the turn says it is that one
      await finish(w);
      assert.deepEqual(w.of('turn-done').map((e) => e.submissionId), [w.of('turn-failed')[0].submissionId]);
    } else {
      await w.bridge.talk('守門人', '在嗎');
      const [first, second] = w.api.posts().map((r) => r.body.client_turn_id);
      assert.equal(first === second, who === 'p_a');           // another player never uses this one's
    }
    assert.equal(w.api.turnsOf(who).length, 1);
    w.bridge.close();
  }
});

test('2-1: a send whose answer is on its way when a look finds another view: its outcome is not known', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  const post = w.api.rule('POST /turns', { hold: true });
  const sending = w.bridge.act('走');
  sending.catch(() => {});
  await settle();
  w.api.signIn('p_a');
  await w.bridge.connect();
  assert.deepEqual(w.of('turn-failed').map((e) => [e.error.code, e.uncertain]), [['view_changed', true]]);
  post.release();
  await assert.rejects(sending, { code: 'view_changed' });
  await settle(80);
  await finish(w);                                             // it was taken: the turn is that one
  assert.deepEqual(w.of('turn-done').map((e) => e.submissionId), [w.of('turn-failed')[0].submissionId]);
});

test('2-1: refused with view_changed itself: it was surely not sent', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.api.signIn('p_a');
  await assert.rejects(w.bridge.act('走'), { code: 'view_changed' });
  assert.deepEqual(w.of('turn-failed').map((e) => e.uncertain), [false]);
});

test('2-1: a server that never agrees on the view: offline, and asked slower and slower', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.holdNaps = true;
  w.api.rule('GET /me', { times: 99, before: [409, 'view_changed'] });
  await w.bridge.connect();
  await settle(80);
  assert.equal(w.bridge.state.status, Status.OFFLINE);
  assert.ok(w.api.count('GET /me') < 8);
});

test('2-1: with a view no second look at the session is needed; without one there is, after the turns', async () => {
  for (const [ids, looks] of [[true, 1], [false, 2]]) {
    const w = page({ api: playApi({ ids }) });
    await w.bridge.connect();
    await settle();
    assert.equal(w.api.count('GET /session'), looks);
    w.bridge.close();
  }
});

test('2-3: moved to another zone while a send waits: it is not sent there, and says why', async () => {
  for (const refusal of ['zone_busy', 'csrf_failed']) {
    const w = page(refusal === 'csrf_failed' ? older() : {});
    await w.bridge.connect();
    await settle();
    w.holdNaps = true;
    if (refusal === 'csrf_failed') { w.api.signIn('p_a'); Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 4 }); }
    else w.api.rule('POST /turns', { before: [503, 'zone_busy'] });
    const sending = w.bridge.talk('守門人', '問路');
    sending.catch(() => {});
    await settle();
    Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 4 });
    w.wake();
    await assert.rejects(sending, { code: 'zone_changed' });
    assert.equal(w.api.posts().length, 1, refusal);
    assert.equal(w.api.turnsOf('p_a').length, 0);
    const [failed] = w.of('turn-failed');
    assert.deepEqual([failed.zone, failed.uncertain, w.bridge.state.zone.id], ['z-1', false, 'z-2']);
    w.bridge.close();
  }
});

test('2-6: the session cannot be read for the new CSRF value: the id of a send the server may have is kept', async () => {
  const w = page(older());
  await w.bridge.connect();
  await settle();
  w.holdNaps = true;
  w.api.rule('POST /turns', { after: 'network' });             // taken, and the answer lost
  const sending = w.bridge.act('走');
  sending.catch(() => {});
  await settle();
  w.api.signIn('p_a');
  const limit = w.api.rule('GET /session', { times: 99, before: [429, 'rate_limited'] });
  w.holdNaps = false;
  w.wake();
  await assert.rejects(sending);
  assert.equal(w.of('turn-failed')[0].uncertain, true);
  limit.stop();
  await settle(80);
  await finish(w);
  await w.bridge.act('走');
  assert.equal(new Set(w.api.posts().map((r) => r.body.client_turn_id)).size, 1);
  assert.equal(w.api.turnsOf('p_a').length, 1);
});

test('2-7: signed out while the turn under way is read for the first time: its end is still delivered', async () => {
  for (const ids of [false, true]) {
    const w = page({ api: playApi({ ids }) });
    w.api.otherTab('p_a', SAID);
    w.api.rule('GET /turns/t_1', { before: [401, 'unauthenticated'] });
    await w.bridge.connect();
    await settle();
    assert.equal(w.bridge.state.status, Status.LOGIN);
    w.api.commit('t_1', REPLY);
    w.api.signIn('p_a');
    await w.bridge.connect();
    await settle(80);
    assert.deepEqual([w.of('turn-start').length, w.of('turn-done').length], [1, 1]);
    assert.deepEqual([w.of('turn-done')[0].npc, w.of('turn-done')[0].zone], ['守門人', 'z-1']);
    w.bridge.close();
  }
});

test('2: another player\'s cookie makes the followed turn a 404: that is a change of player, not a lost turn', async () => {
  for (const ids of [false, true]) {
  const w = page({ api: playApi({ ids }) });
  await w.bridge.connect();
  await w.bridge.act('走');
  await settle();
  w.api.signIn('p_b');
  w.api.streams[0].drop();
  await settle();
  assert.deepEqual(w.of('turn-interrupted').map((e) => e.reason), [ids ? 'view' : 'player']);
  assert.equal(w.bridge.state.character.name, '旅人p_b');
  w.bridge.close();
  }
});

test('2: the same player looked at again (on an older server: also signed in anew) keeps everything; signing out says it has to go', async () => {
  for (const ids of [false, true]) {
  const w = page({ api: playApi({ ids }) });
  await w.bridge.connect();
  await w.bridge.connect();
  if (!ids) w.api.signIn('p_a');
  await w.bridge.connect();
  assert.equal(w.of('identity').length, 0);
  w.api.signOut();
  await w.bridge.connect();
  assert.deepEqual(w.of('identity'), [{ reason: 'signed_out' }]);
  assert.equal(w.of('auth')[0].expired, true);
  assert.equal(w.bridge.state.character, null);
  w.bridge.close();
  }
});

test('3: closed while an answer is on its way: no stream, no poll, no request and no event after it', async () => {
  for (const which of ['POST /turns', 'GET /turns/t_1', 'GET /me', 'GET /session', 'GET /turns']) {
    const w = page();
    if (which === 'GET /turns/t_1') w.api.otherTab('p_a', SAID);
    if (which !== 'POST /turns') w.api.rule(which, { hold: true });
    const connecting = w.bridge.connect();
    await settle();
    let sending = null;
    if (which === 'POST /turns') {
      w.api.rule(which, { hold: true });
      sending = w.bridge.talk('守門人', '在嗎');
      sending.catch(() => {});
      await settle();
    }
    const asked = w.api.requests.length;
    const said = w.log.length;
    w.bridge.close();
    w.bridge.close();
    w.api.releaseAll();
    await settle();
    assert.equal(w.api.streams.length, 0, which);
    assert.equal(w.api.requests.length, asked, which);
    assert.equal(w.log.length, said, which);
    for (const r of w.api.requests) assert.ok(r.signal?.aborted, `${which}: ${r.line}`);
    if (sending) await assert.rejects(sending, { code: 'closed' });
    await connecting;
    assert.equal(w.bridge.state.status, Status.CLOSED);
    assert.deepEqual(w.errors, []);
  }
});

test('4: a turn that ended while nobody was signed in is delivered to the same player, once', async () => {
  for (const [end, event] of [[(api) => api.commit('t_1', REPLY), 'turn-done'], [(api) => api.void('t_1', 'turn_timeout'), 'turn-void']]) {
    const w = page();
    await w.bridge.connect();
    await w.bridge.talk('守門人', '在嗎');
    await settle();
    w.api.signOut();
    w.api.streams[0].drop();
    await settle();
    assert.equal(w.bridge.state.status, Status.LOGIN);
    assert.deepEqual(w.of('turn-interrupted').map((e) => e.reason), ['auth']);
    end(w.api);
    w.api.signIn('p_a');
    await w.bridge.connect();
    await settle();
    await w.bridge.connect();
    await settle();
    const got = w.of(event);
    assert.equal(got.length, 1);
    assert.deepEqual([got[0].turnId, got[0].npc, got[0].words, got[0].submissionId, got[0].resumed],
      ['t_1', '守門人', '在嗎', w.of('turn-start')[0].submissionId, true]);
    assert.equal(w.api.posts().length, 1);
    w.bridge.close();
  }
});

test('4: a turn still running after signing in again is followed; for another player it is neither asked for nor shown', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  w.api.signOut();
  w.api.streams[0].drop();
  await settle();
  w.api.signIn('p_b');
  w.api.requests.length = 0;
  w.log.length = 0;
  await w.bridge.connect();
  await settle();
  assert.equal(w.api.count('GET /turns/t_1'), 0);
  assert.equal(w.log.filter(([type]) => type.startsWith('turn')).length, 0);
  w.api.signIn('p_a');
  await w.bridge.connect();
  await settle();
  await finish(w);
  assert.equal(w.of('turn-done').at(-1).npc, '守門人');
  assert.equal(w.api.posts().length, 0);
  w.bridge.close();
});

// ───────────────────────────────── whose turn, and where

test('6: a turn taken up says nothing until the server said what it is; temporary errors are asked again', async () => {
  const w = page();
  w.api.otherTab('p_a', '我對鐵匠說：「劍好了嗎」');
  w.api.rule('GET /turns/t_1', { before: 'network' });
  w.api.rule('GET /turns/t_1', { before: [503, 'server_busy', { retry_after: 7 }] });
  await w.bridge.connect();
  assert.equal(w.bridge.state.turnActive, true);
  await settle();
  assert.ok(w.naps.includes(7000));
  const [start] = w.of('turn-start');
  assert.deepEqual([start.npc, start.words, start.zone, start.resumed], ['鐵匠', '劍好了嗎', 'z-1', true]);
  assert.ok(w.log.findIndex(([t]) => t === 'turn-start') < w.log.findIndex(([t]) => t === 'turn-progress'));
  await finish(w, '鐵匠：「好了。」');
  assert.equal(w.of('turn-done')[0].npc, '鐵匠');
  w.bridge.close();
});

test('6: an action that is not said to anyone names nobody', async () => {
  const w = page();
  w.api.otherTab('p_a', '看看四周');
  await w.bridge.connect();
  await settle();
  const [start] = w.of('turn-start');
  assert.deepEqual([start.kind, start.npc, start.near, start.words], ['act', null, null, '看看四周']);
  w.bridge.close();
});

test('7: another device moved the player before the first send: a newer server is told the zone, and nothing is said elsewhere', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 4 });
  await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code: 'zone_changed' });
  await settle();
  assert.deepEqual([w.api.posts()[0].body.zone, w.api.turnsOf('p_a').length], ['z-1', 0]);
  assert.deepEqual(w.of('turn-failed').map((e) => [e.zone, e.uncertain]), [['z-1', false]]);
  assert.equal(w.bridge.state.zone.id, 'z-2');                 // and the page knows now where they are
  await w.bridge.talk('守門人', '在嗎');                        // said again there it is meant for there
  assert.deepEqual(w.api.posts().map((r) => [r.body.client_turn_id, r.body.zone, r.status]), [['id1', 'z-1', 409], ['id1', 'z-2', 202]]);
  w.bridge.close();
});

test('7: every repeat says the zone too; a server that does not list it is not told', async () => {
  for (const [accepts, zones] of [[['turn_zone'], ['z-1', 'z-1']], [['consent_version'], [undefined, undefined]], ['turn_zone', [undefined, undefined]], [null, [undefined, undefined]]]) {
    const w = page();
    w.api.accepts = accepts;
    await w.bridge.connect();
    w.api.rule('POST /turns', { after: 'network' });
    await w.bridge.talk('守門人', '在嗎');
    assert.deepEqual(w.api.posts().map((r) => r.body.zone), zones);
    assert.equal(w.api.turnsOf('p_a').length, 1);
    w.bridge.close();
  }
});

test('moved elsewhere while an old turn is looked at before the words are sent again: they are not sent, with any zone', async () => {
  for (const [accepts, look] of [[true, true], [true, false], [false, true]]) {
    const w = page({ recheckDelays: [] });
    if (!accepts) w.api.accepts = null;
    await w.bridge.connect();
    await w.bridge.talk('守門人', '在嗎');
    await settle();
    w.api.void('t_1', 'server_restarted');
    w.api.streams[0].now();
    await settle();
    const old = w.api.rule('GET /turns/t_1', { hold: true });
    const again = w.bridge.talk('守門人', '在嗎');
    again.catch(() => {});
    await settle();
    Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 9 });
    if (look) { await w.bridge.connect(); await settle(); assert.equal(w.bridge.state.zone.id, 'z-2'); }
    old.release();
    await assert.rejects(again, { code: 'zone_changed' });
    await settle(80);
    assert.deepEqual(w.api.posts().map((r) => r.status), look ? [202] : [202, 409], 'not sent; or refused, when only the server knew');
    assert.ok(w.api.posts().every((r) => r.body.zone === (accepts ? 'z-1' : undefined)));
    assert.equal(w.of('turn-start').length, look ? 1 : 2, 'known before: it does not even begin');
    assert.equal(w.bridge.state.zone.id, 'z-2');
    w.bridge.close();
  }
});

test('the server asks about data, or the player moves, while a send waits for a look: it is not sent', async () => {
  for (const [change, code] of [[(p) => { p.consent = ASKED(1); p.version = 9; }, 'not_ready'], [(p) => { Object.assign(p, { zone: 'z-2', version: 9 }); }, 'zone_changed']]) {
    const w = page();
    w.api.accepts = null;                                       // (and no server would stop it)
    await w.bridge.connect();
    await settle();
    change(w.api.player('p_a'));
    const looking = w.bridge.connect();
    await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code });
    await looking;
    assert.equal(w.api.posts().length, 0);
    w.bridge.close();
  }
});

test('signed in again, and the character made anew after that: it is another character still', async () => {
  const w = page();
  await w.bridge.connect();
  w.api.signIn('p_a');
  await w.bridge.connect();
  assert.deepEqual(w.of('identity').map((e) => e.reason), ['view_changed']);
  w.api.reset('p_a');
  await w.bridge.connect();
  assert.equal(w.of('identity').at(-1).reason, 'character_remade');
});

test('kept turns with no time limit (until null) are not taken for expired; one with a time before now is', async () => {
  for (const [until, expired] of [[null, false], [1, true]]) {
    const api = playApi({ ids: true });
    api.signIn('p_a');
    const w = page({ api, who: null, recall: { player: 'p_a', unsettled: [], open: [], until } });
    await w.bridge.connect(); await settle();
    assert.equal(w.of('identity').some((e) => e.reason === 'expired'), expired, String(until));
  }
});

test('a server without a view: a character made anew by a reset is taken though its state_version is lower', async () => {
  const w = page(older());
  await w.bridge.connect();
  assert.equal(w.bridge.state.stateVersion, 3);
  w.api.reset('p_a');                                          // its state_version begins again at 0
  await w.bridge.connect(); await settle();
  assert.equal(w.bridge.state.status, Status.READY);
  assert.equal(w.bridge.state.stateVersion, 0);
});

test('found to be offline while a send waits for a look: it is not sent, and keeps its id for when the server is back', async () => {
  const w = page({ offlineAfter: 1, retryDelays: [59000] });
  await w.bridge.connect();
  await settle();
  w.holdNaps = true;
  w.api.rule('GET /session', { before: 'network' });
  const looking = w.bridge.connect();
  await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code: 'offline' });
  await looking;
  assert.equal(w.bridge.state.status, Status.OFFLINE);
  assert.equal(w.api.posts().length, 0);
  assert.deepEqual(w.of('turn-failed').map((e) => [e.words, e.uncertain]), [['在嗎', false]]);
  await w.bridge.connect(); await settle();
  await w.bridge.talk('守門人', '在嗎');
  assert.deepEqual(w.api.posts().map((r) => [r.body.client_turn_id, r.status]), [['id1', 202]]);
});

test('what is offered now is what the newest turn here offers: also after another tab played, and never an older turn that was corrected', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect();
  await w.bridge.act('一'); await settle();
  w.api.commit('t_1', REPLY, { suggestions: ['第一'] }); w.api.streams.at(-1).now(); await settle();
  assert.deepEqual(w.bridge.state.suggestions, ['第一']);
  w.api.otherTab('p_a', '二'); w.api.commit('t_2', REPLY, { suggestions: ['第二'] });
  await w.bridge.connect(); await settle(80);
  assert.deepEqual(w.bridge.state.suggestions, ['第二']);
  await w.bridge.act('三'); await settle();
  w.api.void('t_3'); w.api.streams.at(-1).now(); await settle();
  w.api.otherTab('p_a', '四'); w.api.commit('t_4', REPLY, { suggestions: ['第四'] });
  await w.bridge.connect(); await settle(80);
  const t = w.api.commit('t_3', REPLY, { suggestions: ['第三'], corrected: { code: 'corrected', message: '' } });
  t.state.state_version = 5;                                    // it stands as the older one it is
  await w.bridge.connect(); await settle(80);
  assert.equal(w.of('turn-done').at(-1).turnId, 't_3');
  assert.deepEqual(w.of('turn-done').at(-1).suggestions, ['第四']);
  assert.deepEqual(w.bridge.state.suggestions, ['第四']);
  w.bridge.close();
});

test('back in a zone played before: what its own last turn offers, though a later one was elsewhere', async () => {
  const w = page();
  const p = w.api.player('p_a');
  await w.bridge.connect();
  await w.bridge.act('一'); await settle();
  w.api.commit('t_1', REPLY, { suggestions: ['廣場的'] }); w.api.streams.at(-1).now(); await settle();
  Object.assign(p, { zone: 'z-2', version: p.version + 1 });
  await w.bridge.connect(); await settle(80);
  await w.bridge.act('二'); await settle();
  w.api.commit('t_2', REPLY, { suggestions: ['小徑的'] }); w.api.streams.at(-1).now(); await settle();
  assert.deepEqual(w.bridge.state.suggestions, ['小徑的']);
  Object.assign(p, { zone: 'z-1', version: p.version + 1 });
  await w.bridge.connect(); await settle(80);
  assert.deepEqual(w.bridge.state.suggestions, ['廣場的']);
  w.bridge.close();
});

test('voided, corrected, and twenty other turns since: the same words again ask about it all the same', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎'); await settle();
  w.api.void('t_1'); w.api.streams[0].now(); await settle();
  w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
  for (let i = 0; i < 20; i += 1) { w.api.otherTab('p_a', `別的 ${i}`); w.api.commit(`t_${i + 2}`, REPLY); }
  await w.bridge.connect(); await settle(80);
  assert.deepEqual(await w.bridge.talk('守門人', '在嗎'), { turnId: 't_1', reused: true });
  assert.equal(w.api.posts().length, 1);
});

test('a view nobody compared: the turn\'s stream is not read, the turn is asked for between two looks at the session', async () => {
  const w = page();
  await w.bridge.connect();
  w.api.unchecked = true;
  await w.bridge.talk('守門人', '在嗎'); await settle();
  w.api.commit('t_1', REPLY); await settle(120);
  assert.equal(w.of('turn-done').length, 1);
  const lines = w.api.requests.map((r) => r.line);
  assert.ok(lines.filter((l) => l === 'GET /turns/t_1/events').length <= 1);       // (opened once, before it is known; not read)
  const at = lines.lastIndexOf('GET /turns/t_1');
  assert.deepEqual([lines[at - 1], lines[at + 1]], ['GET /session', 'GET /session']);
});

test('the same words voided twice: every one of them is looked at before they are sent again', async () => {
  for (const corrected of ['t_1', 't_2', null]) {
    const w = page({ recheckDelays: [] });
    await w.bridge.connect();
    for (const n of [1, 2]) {
      await w.bridge.talk('守門人', '在嗎');
      await settle();
      w.api.void(`t_${n}`);
      w.api.streams.at(-1).now();
      await settle();
    }
    if (corrected) w.api.commit(corrected, REPLY, { corrected: { code: 'corrected', message: '' } });
    const r = await w.bridge.talk('守門人', '在嗎');
    assert.deepEqual([r.turnId, r.reused], corrected ? [corrected, true] : ['t_3', false]);
    assert.equal(w.api.turnsOf('p_a').length, corrected ? 2 : 3);
    w.bridge.close();
  }
});

test('voided for no reason of the words, and sent again as they were: the old turn is looked at first', async () => {
  for (const [stands, code] of [[true, 'internal'], [false, 'server_restarted'], [true, 'rule_violation']]) {
    const w = page({ recheckDelays: [] });
    await w.bridge.connect();
    await w.bridge.talk('守門人', '在嗎');
    await settle();
    w.api.void('t_1', code);
    w.api.streams[0].now();
    await settle();
    if (stands) w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
    const known = stands && code === 'internal';
    const again = w.bridge.talk('守門人', '在嗎');
    if (known) await assert.rejects(w.bridge.act('走'), { code: 'turn_in_progress' });          // one thing at a time
    assert.deepEqual(await again, known ? { turnId: 't_1', reused: true } : { turnId: 't_2', reused: false }, code);
    assert.equal(w.api.posts().length, known ? 1 : 2);
    assert.deepEqual(w.of('turn-done').map((e) => [e.turnId, e.corrected]), known ? [['t_1', true]] : []);
    w.bridge.close();
  }
  const w = page({ recheckDelays: [] });                        // it cannot be asked: nothing is sent
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  w.api.void('t_1');
  w.api.streams[0].now();
  await settle();
  w.api.rule('GET /turns/t_1', { before: [503, 'server_busy'] });
  await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code: 'server_busy' });
  assert.equal(w.api.posts().length, 1);
  await w.bridge.talk('守門人', '別的');                         // other words are another turn
  assert.equal(w.api.posts().length, 2);
});

test('the look at the place before a repeat fails: that says nothing about the send before it', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.api.rule('POST /turns', { after: 'network' });
  w.api.rule('GET /me', { times: 99, before: [503, 'server_busy'] });
  await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code: 'server_busy' });
  assert.equal(w.of('turn-failed')[0].uncertain, true);
  assert.equal(w.api.turnsOf('p_a').length, 1);
});

test('7: nothing of a turn is given before the server said its zone, also when this page believed another', async () => {
  const w = page();
  w.api.accepts = null;                                          // (a server that is not told the zone)
  await w.bridge.connect();
  Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 4 });   // another tab moved
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  await finish(w);
  assert.ok(w.of('turn-part').length > 0);
  // believed until the server said so (nothing of the turn is shown before that), and from then on where it is
  const zones = (type) => [...new Set(w.of(type).map((e) => e.zone))];
  assert.deepEqual([zones('turn-start'), zones('turn-progress'), zones('turn-part'), zones('turn-done')], [['z-1'], ['z-1', 'z-2'], ['z-2'], ['z-2']]);
  w.bridge.close();
  // and when /me cannot be read during the turn: nothing is shown before the end says where it was
  const v = page();
  v.api.accepts = null;
  await v.bridge.connect();
  await settle();
  Object.assign(v.api.player('p_a'), { zone: 'z-2', version: 4 });
  v.api.rule('GET /me', { before: [500, 'internal'] });
  await v.bridge.talk('守門人', '在嗎');
  await settle();
  v.api.commit('t_1', REPLY);
  v.api.streams[0].send(1003, 'narration', { segment: 0, text: REPLY.slice(0, 7) });
  await settle();
  assert.equal(v.of('turn-part').length, 0);
  v.api.streams[0].now();
  await settle();
  assert.ok(v.of('turn-part').length > 0 && v.of('turn-part').every((e) => e.zone === 'z-2'));
  v.bridge.close();
});

test('another tab\'s turn: this one is not sent, the other is followed, in its own zone', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 4 });
  w.api.otherTab('p_a', '看看四周');
  await assert.rejects(w.bridge.talk('守門人', '在嗎'), { code: 'turn_in_progress', turnId: 't_1' });
  await settle();
  assert.equal(w.of('turn-start').at(-1).zone, 'z-2');
  await finish(w);
  const [done] = w.of('turn-done');
  assert.deepEqual([done.turnId, done.kind, done.npc, done.zone], ['t_1', 'act', null, 'z-2']);
  assert.notEqual(done.submissionId, w.of('turn-failed')[0].submissionId);
  w.bridge.close();
});

// ───────────────────────────────── voided, corrected

test('8: voided, then corrected: the same submission, and an error in between does not end the checks', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.act('走', { near: '守門人' });
  await settle();
  w.holdNaps = true;
  w.api.void('t_1');
  w.api.streams[0].now();
  await settle();
  assert.equal(w.of('turn-void')[0].error.code, 'internal');
  assert.equal(w.bridge.state.turnActive, false);
  w.api.rule('GET /turns/t_1', { times: 3, before: 'network' });
  w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
  w.holdNaps = false;
  w.wake();
  await settle(80);
  assert.ok(w.api.count('GET /turns/t_1') > 3);
  const [done] = w.of('turn-done');
  assert.deepEqual([done.corrected, done.near, done.submissionId], [true, '守門人', w.of('turn-void')[0].submissionId]);
  assert.equal(w.of('turn-part').length, 1);
  assert.equal(w.of('turn-start').length, 1);
  w.bridge.close();
});

test('8: a correction made after the last check is found when connecting again', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect();
  await w.bridge.act('走');
  await settle();
  w.api.void('t_1', 'server_restarted');
  w.api.streams[0].now();
  await settle();
  await w.bridge.connect();
  await settle();
  assert.equal(w.of('turn-void').length, 1);                   // still voided: not said again
  w.api.commit('t_1', REPLY, { corrected: { code: 'corrected', message: '' } });
  await w.bridge.connect();
  await settle();
  assert.equal(w.of('turn-done').length, 1);
  assert.equal(w.of('turn-done')[0].corrected, true);
  w.bridge.close();
});

// ───────────────────────────────── CSRF, travel, cancel, consent

test('9: a stale CSRF value is read again for every write, which is sent once more with the new one', async () => {
  const writes = [['POST /turns', (b) => b.act('走')], ['POST /travel', (b) => b.travel('z-2')],
    ['DELETE /turns/t_1', (b) => b.cancel()], ['PUT /me/consent', (b) => b.answerConsent(true)]];
  for (const [line, run] of writes) {
    const w = page(older());
    if (line.startsWith('PUT')) w.api.player('p_a').consent = { state: 'unanswered', version: null, current_version: 1, question: '可以嗎？', notice: '' };
    await w.bridge.connect();
    if (line.startsWith('DELETE')) await w.bridge.act('走');
    await settle();
    w.api.signIn('p_a');                                       // signed in again in another tab
    const out = await run(w.bridge);
    if (line.startsWith('DELETE')) assert.deepEqual(out, { requested: true });
    assert.deepEqual(w.api.requests.filter((r) => r.line === line).slice(-2).map((r) => [r.csrf, r.status >= 400]),
      [['csrf-1-p_a', true], ['csrf-2-p_a', false]], line);
    assert.equal(w.of('identity').length, 0);
    w.bridge.close();
  }
});

test('9: signed out, or not a member any more, by the time the session is read again: that is said, not that nobody answers', async () => {
  for (const [status, code, says, next] of [[401, 'unauthenticated', 'signed_out', Status.LOGIN], [403, 'not_member', 'not_member', Status.NOT_MEMBER]]) {
    for (const run of [(b) => b.travel('z-2'), (b) => b.answerConsent(true), (b) => b.act('走'), (b) => b.logout(), (b) => b.cancel()]) {
      const w = page(older());
      w.api.player('p_a').consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '' };
      await w.bridge.connect();
      await settle();
      const cancels = String(run).includes('cancel');
      if (cancels) { await w.bridge.act('走'); await settle(); }
      w.api.signIn('p_a');                                     // the CSRF value is stale …
      w.api.rule('GET /session', { before: [status, code] });  // … and so is the sign-in, when it is read again
      const naps = w.naps.length;
      if (cancels) assert.deepEqual(await run(w.bridge), { requested: false, code: says });
      else await assert.rejects(run(w.bridge), (err) => err.name === 'BridgeError' && err.code === says, `${says} ${run}`);
      assert.equal(w.bridge.state.status, next);
      assert.deepEqual(w.of('identity').map((e) => e.reason), [says]);
      assert.equal(w.of('connection').length, 0);
      assert.equal(w.naps.length, naps, 'nothing waits to try again');
      w.bridge.close();
    }
  }
});

test('the connection ends during any request of what the player does: its reason is said, and nothing that looks done', async () => {
  const consent = { state: 'granted', version: 1, current_version: 1, question: '可以嗎？', notice: '' };
  const does = {
    travel: [(b) => b.travel('z-2'), () => {}], 'travel, the answer lost': [(b) => b.travel('z-2'), (api) => api.rule('POST /travel', { after: 'network' })],
    'travel, csrf': [(b) => b.travel('z-2'), (api) => api.signIn('p_a')], consent: [(b) => b.answerConsent(true), () => {}],
    'consent, another notice': [(b) => b.answerConsent(true, { version: 1 }), (api) => { api.player('p_a').consent = { ...consent, current_version: 2 }; }],
    act: [(b) => b.act('走'), () => {}], 'act, the answer lost': [(b) => b.act('走'), (api) => api.rule('POST /turns', { after: 'network' })], logout: [(b) => b.logout(), () => {}], cancel: [(b) => b.cancel(), () => {}, true],
  };
  const ends = { signed_out: (w, line) => w.api.rule(line, { before: [401, 'unauthenticated'] }), not_member: (w, line) => w.api.rule(line, { before: [403, 'not_member'] }),
    closed: (w, line) => { const held = w.api.rule(line, { hold: true }); return async () => { await settle(); w.bridge.close(); held.release(); }; } };
  const start = async (what) => {
    const w = page(what.endsWith('csrf') ? older() : {});
    w.api.player('p_a').consent = { ...consent };
    await w.bridge.connect();
    await settle();
    if (does[what][2]) { await w.bridge.act('走'); await settle(); }
    does[what][1](w.api);
    w.from = w.api.requests.length;
    return w;
  };
  const asked = (w) => w.api.requests.slice(w.from).map((r) => r.line);
  for (const [what, [run]] of Object.entries(does)) {
    const plain = await start(what);
    await run(plain.bridge).catch(() => {});
    const lines = [...new Set(asked(plain))].filter((line) => !/npcs|world|events|announcements|GET .turns/.test(line));      // (what nobody waits for)
    plain.bridge.close();
    assert.ok(lines.length > 0, what);
    for (const line of lines.slice(0, what === 'act' ? 1 : 9)) for (const [code, end] of Object.entries(ends)) {
      if (what.endsWith('lost') && line.startsWith('POST')) continue;                 // (that one is lost already)
      const w = await start(what);
      const later = end(w, line);
      const doing = run(w.bridge).then((x) => (x?.requested === false ? x.code : 'done'), (err) => `${err.name} ${err.code}`);
      if (code === 'closed') await later();
      assert.equal(await doing, does[what][2] ? code : `BridgeError ${code}`, `${what}: ${line}`);
      w.bridge.close();
    }
  }
});

test('moved, but where to cannot be read any more: that is said, not that the player is there', async () => {
  const api = playApi();
  const w = page({ api, fetchImpl: async (url, init) => { const res = await api.fetch(url, init); return url.endsWith('/travel') ? new Response('{}', { headers: { 'Content-Type': 'application/json' } }) : res; } });
  await w.bridge.connect();
  await settle();
  api.rule('GET /me', { before: [401, 'unauthenticated'] });
  await assert.rejects(w.bridge.travel('z-2'), { name: 'BridgeError', code: 'signed_out' });
});

test('9: refused a second time, it is not sent a third; another player\'s session ends it', async () => {
  const w = page(older());
  await w.bridge.connect();
  w.api.rule('POST /travel', { times: 2, before: [403, 'csrf_failed'] });
  await assert.rejects(w.bridge.travel('z-2'), { code: 'csrf_failed' });
  assert.equal(w.api.count('POST /travel'), 2);
  w.api.signIn('p_b');
  await assert.rejects(w.bridge.travel('z-2'), { code: 'player_changed' });
  await settle();
  assert.equal(w.api.count('POST /travel'), 3);
  assert.equal(w.api.player('p_b').zone, 'z-1');
  assert.equal(w.bridge.state.character.name, '旅人p_b');
  w.bridge.close();
});

test('9: a cancellation is for the turn it was asked for, never for the one that came after', async () => {
  const w = page(older());
  await w.bridge.connect();
  await w.bridge.act('走');
  await settle();
  w.api.signIn('p_a');
  const session = w.api.rule('GET /session', { hold: true });
  const cancelling = w.bridge.cancel();
  await settle();
  await finish(w);
  const next = w.bridge.act('再走');
  session.release();
  await next;
  assert.deepEqual(await cancelling, { requested: false, code: 'turn_finished' });
  assert.equal(w.api.turn('t_2').status, 'queued');
  w.bridge.close();
});

test('travel: only where the server offers; a lost answer is settled by reading /me', async () => {
  const w = page();
  await w.bridge.connect();
  await assert.rejects(w.bridge.travel('z-9'), { code: 'invalid_destination' });
  assert.equal(w.api.count('POST /travel'), 0);
  w.api.rule('POST /travel', { after: 'network' });
  const state = await w.bridge.travel('z-2');
  assert.equal(state.zone.id, 'z-2');
  assert.deepEqual(state.suggestions, ['往前走']);
  assert.equal(w.bridge.canTravel('z-2'), false);
  w.bridge.close();
});

test('cancel asks the server; the end comes from the turn itself', async () => {
  const w = page();
  await w.bridge.connect();
  assert.deepEqual(await w.bridge.cancel(), { requested: false, code: 'no_turn' });
  await w.bridge.act('走');
  await settle();
  w.api.run('t_1');
  assert.deepEqual(await w.bridge.cancel(), { requested: true });
  assert.equal(w.of('turn-void').length, 0);
  w.api.void('t_1', 'cancelled');
  w.api.streams[0].now();
  await settle();
  assert.equal(w.of('turn-void')[0].error.code, 'cancelled');
  w.bridge.close();
});

const ASKED = (n) => ({ state: 'unanswered', version: null, current_version: n, question: `第 ${n} 版可以嗎？`, notice: '說明' });
test('an answer is to the notice the player read: another one by now, and nothing is recorded; the state has the new one', async () => {
  const w = page();
  w.api.player('p_a').consent = ASKED(1);
  await w.bridge.connect();
  w.api.player('p_a').consent = ASKED(2);
  await assert.rejects(w.bridge.answerConsent(true, { version: 1 }), { code: 'consent_changed' });
  assert.equal(w.api.player('p_a').consent.state, 'unanswered');
  assert.deepEqual([w.bridge.state.status, w.bridge.state.consent.currentVersion], ['consent', 2]);
  assert.equal((await w.bridge.answerConsent(true, { version: 2 })).status, 'ready');
  w.bridge.close();
  const v = page();                                             // an older server is asked as before
  v.api.accepts = null;
  v.api.player('p_a').consent = ASKED(1);
  await v.bridge.connect();
  await v.bridge.answerConsent(false, { version: 1 });
  assert.deepEqual(v.api.requests.find((r) => r.line === 'PUT /me/consent').body, { collect: false });
});

test('somebody else is there by the end of an answer: it is not said to be theirs', async () => {
  for (const ids of [false, true]) {
    const w = page({ api: playApi({ ids }) });
    w.api.player('p_a').consent = ASKED(1);
    await w.bridge.connect();
    const put = w.api.rule('PUT /me/consent', { hold: true });
    const answer = w.bridge.answerConsent(true, { version: 1 });
    await settle();
    w.api.signIn('p_b');
    w.api.player('p_b').consent = ASKED(1);
    put.release();
    await assert.rejects(answer, (e) => /changed/.test(e.code));
    await settle(80);
    assert.equal(w.bridge.state.status, 'consent');
    assert.equal(w.api.player('p_b').consent.state, 'unanswered');
    w.bridge.close();
  }
});

test('consent is asked before playing and never answered for the player', async () => {
  const w = page();
  w.api.player('p_a').consent = { state: 'unanswered', version: null, current_version: 1, question: '可以嗎？', notice: '說明' };
  assert.equal((await w.bridge.connect()).status, Status.CONSENT);
  await assert.rejects(w.bridge.act('走'), { code: 'not_ready' });
  assert.equal(w.api.count('PUT'), 0);
  assert.equal((await w.bridge.answerConsent(false)).status, Status.READY);
  w.bridge.close();
});

// ───────────────────────────────── the rest

test('not signed in, not a member, no character, unreachable: a status each, no exception', async () => {
  for (const [prepare, status] of [[(api) => api.signOut(), Status.LOGIN], [(api) => { api.player('p_a').banned = true; }, Status.NOT_MEMBER],
    [(api) => { api.player('p_a').character = false; }, Status.NO_CHARACTER], [(api) => { api.down = true; }, Status.OFFLINE]]) {
    const w = page();
    w.holdNaps = true;
    prepare(w.api);
    assert.equal((await w.bridge.connect()).status, status);
    assert.equal(w.of('identity').length, 0);
    w.bridge.close();
  }
});

test('a listener that throws does not break the turn; bad input is refused before anything is sent', async () => {
  const w = page();
  await w.bridge.connect();
  w.bridge.on('turn-part', () => { throw new Error('scene'); });
  await assert.rejects(w.bridge.talk('守門人', '  '), { code: 'invalid_action', reason: 'empty' });
  await assert.rejects(w.bridge.act('字'.repeat(501)), { code: 'invalid_action', reason: 'too_long' });
  await assert.rejects(w.bridge.talk('', 'x'), { code: 'invalid_npc' });
  assert.throws(() => w.bridge.on('nope', () => {}), { code: 'unknown_event' });
  assert.equal(w.api.posts().length, 0);
  await w.bridge.act('走');
  await settle();
  await finish(w);
  assert.equal(w.of('turn-done').length, 1);
  assert.ok(w.errors.length && w.errors.every((e) => e.message === 'scene'));
  w.bridge.close();
});

// ───────────────────────────────── RFC-0004 §2.15 to §2.17: who speaks, who is known here, the zone's own hour, signing in, no character

test('who speaks is what the server says; without it (an older server, null) the whole text is narration', async () => {
  const quoted = '他想起守門人的話。\n\n守門人：「門還開著。」\n\n你可以：離開';
  const all = [{ kind: 'narration', text: '他想起守門人的話。\n\n守門人：「門還開著。」\n\n你可以：離開' }];
  for (const [options, more, parts] of [[{}, { passages: all }, all], [{}, { passages: null }, all], [older(), {}, all],
    [{}, { passages: [{ kind: 'narration', text: '他想起守門人的話。' }, { kind: 'line', name: '路人', text: '守門人：「門還開著。」\n\n你可以：離開' }, { kind: 'song', text: '啦' }] },
      [{ kind: 'narration', text: '他想起守門人的話。' }, { kind: 'line', speaker: '路人', text: '守門人：「門還開著。」\n\n你可以：離開' }, { kind: 'narration', text: '啦' }]]]) {
    const w = page(options);
    await w.bridge.connect();
    await w.bridge.talk('守門人', '在嗎');
    await settle();
    w.api.commit('t_1', quoted, more);
    w.api.streams[0].now(3);
    await settle();
    assert.deepEqual(w.of('turn-part').map((e) => e.parts), [parts]);
    assert.deepEqual(w.of('turn-done')[0].parts, parts);
    w.bridge.close();
  }
});

test('npcs and here: read when connected, after a turn, after a move and now and then; an older server has neither', async () => {
  const w = page();
  Object.assign(w.api.hours, { 'z-1': { period: 'night', weather: 'rain' }, 'z-2': { period: 'noon', weather: null } });
  w.api.known['z-2'] = ['鐵匠'];
  await w.bridge.connect();
  await settle();
  assert.deepEqual([w.bridge.state.npcs, w.bridge.state.here], [[], { period: 'night', weather: 'rain' }]);
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  await finish(w);
  await settle();
  assert.deepEqual(w.bridge.state.npcs, ['守門人']);
  assert.deepEqual(w.of('state').at(-1).npcs, ['守門人']);     // and the scene was told
  await w.bridge.travel('z-2');
  await settle();
  assert.deepEqual([w.bridge.state.npcs, w.bridge.state.here], [['鐵匠'], { period: 'noon', weather: null }]);
  w.api.known['z-2'] = ['鐵匠', '守門人'];
  Object.assign(w.api.player('p_a'), { version: 9 });
  w.nextAnnouncements();
  await settle();
  assert.deepEqual(w.bridge.state.npcs, ['守門人', '鐵匠']);
  w.bridge.close();

  const old = page(older());
  await old.bridge.connect();
  await settle();
  await old.bridge.connect();
  await old.bridge.act('走');
  await settle();
  await finish(old);
  assert.deepEqual([old.bridge.state.npcs, old.bridge.state.here, old.bridge.state.status], [null, null, Status.READY]);
  assert.equal(old.api.count('GET /npcs'), 1);                 // it is no path there: not asked again
  assert.deepEqual(old.errors, []);
});

test('npcs: only the last request counts, in whatever order the answers come, and also when it fails', async () => {
  for (const last of ['answered', 'fails']) {
    const w = page();
    await w.bridge.connect();
    await settle();
    const first = w.api.rule('GET /npcs', { hold: true });
    w.bridge.connect();                                        // this list is still empty
    await settle();
    w.api.known['z-1'] = ['守門人'];
    if (last === 'fails') w.api.rule('GET /npcs', { before: [503, 'server_busy'] });
    await w.bridge.connect();
    await settle();
    const after = last === 'fails' ? [] : ['守門人'];
    assert.deepEqual(w.bridge.state.npcs, after);
    const events = w.of('state').length;
    first.release();
    await settle();
    assert.deepEqual(w.bridge.state.npcs, after, last);
    assert.equal(w.of('state').length, events);
    w.bridge.close();
  }
});

test('npcs: a list of another zone than the one /me says is not used', async () => {
  const w = page();
  w.api.known['z-1'] = ['守門人'];
  w.api.known['z-2'] = ['鐵匠'];
  await w.bridge.connect();
  await settle();
  const list = w.api.rule('GET /npcs', { hold: true });
  w.bridge.connect();                                          // reads the list of the first zone …
  await settle();
  Object.assign(w.api.player('p_a'), { zone: 'z-2', version: 9 });   // … another device moves …
  const next = w.api.rule('GET /npcs', { hold: true });
  w.bridge.connect();                                          // … and /me says the second
  await settle();
  list.release();
  await settle();
  assert.equal(w.bridge.state.zone.id, 'z-2');
  assert.equal(w.bridge.state.npcs, null);
  next.release();
  await settle();
  assert.deepEqual(w.bridge.state.npcs, ['鐵匠']);
});

test('nothing is asked now and then while the page is not looked at', async () => {
  let seen = false;
  const w = page({ visible: () => seen });
  await w.bridge.connect();
  await settle();
  const asked = () => w.api.count('GET /npcs') + w.api.count('GET /me');
  const before = asked();
  w.nextAnnouncements();
  await settle();
  assert.equal(asked(), before);
  seen = true;
  w.nextAnnouncements();
  await settle();
  assert.equal(asked(), before + 2);
});

test('no character: made elsewhere, the bridge finds it by itself; not asked while the page is not looked at', async () => {
  for (const ids of [false, true]) {
    let seen = true;
    const w = page({ who: null, api: playApi({ ids }), visible: () => seen });
    w.api.signIn('p_a', { character: false });
    w.holdNaps = true;
    await w.bridge.connect();
    assert.equal(w.bridge.state.status, Status.NO_CHARACTER);
    for (let i = 0; i < 5; i += 1) { w.wake(); await settle(); }
    assert.deepEqual(w.naps, [5000, 10000, 20000, 30000, 30000, 30000]);
    assert.deepEqual(w.of('state').map((s) => s.status), ['connecting', 'no_character']);   // looking says nothing
    seen = false;
    const asked = w.api.requests.length;
    w.wake();
    await settle();
    assert.equal(w.api.requests.length, asked);
    Object.assign(w.api.player('p_a'), { character: true, made: 1 });
    seen = true;
    w.wake();
    await settle(80);
    assert.equal(w.bridge.state.status, Status.READY);
    assert.equal(w.bridge.state.character.name, '旅人p_a');
    w.holdNaps = false;
    await w.bridge.act('走');
    const naps = w.naps.length;
    await settle();
    assert.equal(w.naps.length, naps);                         // and stops looking
    w.bridge.close();
  }
});

test('no character, and the server goes away: offline, then no character again, and still looking', async () => {
  const w = page({ who: null });
  w.api.signIn('p_a', { character: false });
  w.holdNaps = true;
  await w.bridge.connect();
  w.api.down = true;
  w.wake();
  await settle();
  assert.equal(w.bridge.state.status, Status.OFFLINE);
  w.api.down = false;
  w.wake();
  await settle();
  assert.equal(w.bridge.state.status, Status.NO_CHARACTER);
  w.api.player('p_a').character = true;
  w.wake();
  await settle(80);
  assert.equal(w.bridge.state.status, Status.READY);
});

test('returnTo: the sign-in link asks to end on this page', () => {
  assert.equal(page({ who: null }).bridge.state.loginUrl, '/play/v1/auth/login');
  assert.equal(page({ who: null, returnTo: '/scenes/harbor/?seed=1' }).bridge.state.loginUrl,
    '/play/v1/auth/login?return_to=%2Fscenes%2Fharbor%2F%3Fseed%3D1');
});

test('something on the way takes X-Seed-View away: it plays on as with an older server', async () => {
  const w = page();
  w.api.unchecked = true;
  await w.bridge.connect();
  assert.equal(w.bridge.state.status, Status.READY);
  await w.bridge.talk('守門人', '在嗎');
  await settle();
  await finish(w);
  assert.equal(w.of('turn-done').length, 1);
  assert.deepEqual(w.of('identity'), []);
  w.api.signIn('p_a');                                          // a new connection of the same page
  await w.bridge.connect();
  await settle();
  assert.equal(w.bridge.state.status, Status.READY);
  assert.equal(w.api.requests.filter((r) => r.named).length, 1);  // the first one found out, for good
});

test('the view is lost from a write on: it is sent once, and what it did is read', async () => {
  const w = page();
  await w.bridge.connect();
  await settle();
  w.api.unchecked = true;
  const { turnId } = await w.bridge.talk('守門人', '在嗎');
  await settle();
  assert.equal(w.api.posts().length, 1);
  await finish(w);
  assert.equal(w.of('turn-done')[0].turnId, turnId);
  const v = page();
  await v.bridge.connect();
  v.api.unchecked = true;
  assert.equal((await v.bridge.travel('z-2')).zone.id, 'z-2');
  assert.equal(v.api.count('POST /travel'), 1);
});

test('the view is lost and another player signs in: nothing of theirs is taken for this one\'s', async () => {
  for (const act of ['connect', 'talk']) {
    const w = page();
    await w.bridge.connect();
    await settle();
    w.api.signIn('p_b');
    w.api.commit(w.api.otherTab('p_b', '我對守門人說：「乙的話」', 'queued').id, '乙的故事。');
    w.api.unchecked = true;
    const from = w.api.posts().length;
    if (act === 'connect') await w.bridge.connect(); else await w.bridge.talk('守門人', '甲的話').catch(() => {});
    await settle(120);
    assert.equal(w.of('identity').at(-1).reason, 'player_changed', act);
    assert.ok(w.of('turn-done').every((e) => !/乙/.test(JSON.stringify(e))), act);
    assert.equal(w.api.turnsOf('p_b').length, 1, act);           // and nothing of A was done as B
    assert.ok(w.api.posts().length <= from + 1, act);
  }
});

test('the view is lost: the bridge compares both looks with the view it is bound to', async () => {
  for (const when of ['before', 'between', 'remade']) {
    const w = page();
    w.api.unchecked = true;
    await w.bridge.connect();
    await w.bridge.talk('守門人', '甲的話');
    await settle(); await finish(w);
    const player = w.bridge.state.character.name;
    if (when === 'remade') w.api.reset('p_a');
    else if (when === 'before') w.api.signIn('p_b');
    // the look before /me is the second of two: connect() reads whose page it is first
    const first = when === 'between' ? [w.api.rule('GET /session'), w.api.rule('GET /session', { hold: true })][1] : null;
    const from = w.api.requests.length;
    const looked = w.bridge.connect();
    if (first) {
      await settle(60); w.api.signIn('p_b'); first.release(); await settle(60);
      assert.ok(w.api.requests.slice(from).some((r) => r.line === 'GET /me' && r.player === 'p_b'));
    }
    await looked; await settle(120);
    assert.equal(w.of('identity').at(-1).reason, when === 'remade' ? 'character_remade' : 'player_changed', when);
    assert.equal(w.bridge.state.status, Status.READY, when);
    if (when !== 'remade') assert.notEqual(w.bridge.state.character.name, player);
    // and what names nobody, read for the player before
    assert.ok(w.of('state').every((s) => s.character === null || s.character.name === player || s.displayName !== 'p_a'), when);
    w.bridge.close();
  }
});

test('the view is lost and another tab has a turn under way: it is found by reading, not by what the refusal says', async () => {
  const w = page();
  w.api.unchecked = true;
  await w.bridge.connect();
  const other = w.api.otherTab('p_a', '別的分頁的行動');
  const asked = await w.bridge.act('走').catch((err) => err);
  assert.equal(asked.code, 'turn_in_progress');
  assert.equal(asked.turnId, other.id);
});

test('the character was reset: everything of it goes, the words too, and the one made after it starts empty', async () => {
  for (const ids of [false, true]) {
    for (const act of ['look', 'send']) {
      const w = page({ api: playApi({ ids }) });
      await w.bridge.connect();
      await w.bridge.talk('守門人', '在嗎');
      await settle();
      await finish(w);
      w.api.reset('p_a', { again: false });
      if (act === 'look') await w.bridge.connect(); else await w.bridge.act('走').catch(() => {});
      await settle(80);
      assert.equal(w.bridge.state.status, Status.NO_CHARACTER, `${ids} ${act}`);
      assert.deepEqual(w.of('identity').at(-1), { reason: ids ? 'character_remade' : 'no_character' });      // (a newer server says it by the view)
      const said = w.of('identity').length;
      Object.assign(w.api.player('p_a'), { character: true, made: 9 });
      await w.bridge.connect();
      await settle(80);
      assert.equal(w.bridge.state.status, Status.READY);
      if (!ids) assert.equal(w.of('identity').length, said);
      assert.equal(w.of('turn-done').length, 1);
      w.bridge.close();
    }
  }
});

test('the page is hidden: the announcements are not asked for either', async () => {
  let seen = true;
  const w = page({ visible: () => seen });
  await w.bridge.connect();
  await settle();
  const before = w.api.count('GET /announcements');
  seen = false;
  w.nextAnnouncements(); await settle();
  assert.equal(w.api.count('GET /announcements'), before);
  seen = true;
  w.nextAnnouncements(); await settle();
  assert.equal(w.api.count('GET /announcements'), before + 1);
});

test('a character made here, and then an answer about the data: the same player goes on, with a new view', async () => {
  for (const says of [true, false]) {                          // (an older server does not say the view with the character)
    const api = playApi({ ids: true });
    const w = page({ api, holdNaps: true });
    const player = api.player('p_a');
    player.character = false;
    player.consent = { state: 'unanswered', version: null, current_version: 1, question: '可以嗎？', notice: '說明' };
    if (!says) { const real = api.fetch; w.bridge.close(); const f = async (url, init) => { const r = await real(url, init); if (!String(url).endsWith('/character')) return r; const { view, ...rest } = await r.json(); return new Response(JSON.stringify(rest), { status: r.status, headers: r.headers }); }; Object.assign(w, page({ api: { ...api, fetch: f }, holdNaps: true })); }
    await w.bridge.connect();
    assert.equal(w.bridge.state.status, Status.NO_CHARACTER);
    await w.bridge.createCharacter('旅人甲');
    assert.equal(w.bridge.state.status, Status.CONSENT);
    assert.equal(w.bridge.state.character.name, '旅人甲');
    await w.bridge.answerConsent(false, { version: 1 });
    assert.equal(w.bridge.state.status, Status.READY);
    assert.deepEqual(w.of('identity').map((e) => e.reason).filter((r) => r !== 'view_changed'), []);
  }
});

test('a character: a name that is taken is said, one that is there already is used, and none is made without a sign-in', async () => {
  const api = playApi({ ids: true });
  const w = page({ api, holdNaps: true });
  api.player('p_a').character = false;
  await w.bridge.connect();
  api.rule('POST /character', { before: [409, 'name_taken'] });
  await assert.rejects(w.bridge.createCharacter('旅人甲'), { code: 'name_taken' });
  assert.equal(w.bridge.state.status, Status.NO_CHARACTER);
  api.player('p_a').character = true;                           // made in another tab meanwhile
  await w.bridge.createCharacter('旅人甲');
  assert.equal(w.bridge.state.status, Status.READY);
  const x = page({ who: null });
  await x.bridge.connect();
  await assert.rejects(x.bridge.createCharacter('旅人甲'), { code: 'not_ready' });
  assert.equal(x.api.count('POST /character'), 0);
});

test('signing out by a press: the server is told, and nothing of the player stays', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.logout();
  assert.equal(w.api.count('POST /auth/logout'), 1);
  assert.equal(w.bridge.state.status, Status.LOGIN);
  assert.deepEqual(w.of('identity').map((e) => e.reason), ['player_changed']);
  assert.equal(w.bridge.remember(), null);
  assert.equal(w.bridge.state.character, null);
});

test('whether the same words again would be the same submission: as long as its id is there, and of no other one', async () => {
  const api = playApi({ ids: true });
  const w = page({ api });
  await w.bridge.connect();
  api.rule('POST /turns', { before: 'network', times: 1e6 });
  await assert.rejects(w.bridge.talk('守門人', '在嗎'));
  const { submissionId } = w.of('turn-failed').at(-1);
  assert.equal(w.bridge.holds([submissionId]), true);
  assert.equal(w.bridge.holds(['another']), false);
  assert.equal(w.bridge.holds([]), false);
  api.signIn('p_b'); await w.bridge.connect();
  assert.equal(w.bridge.holds([submissionId]), false);
});

test('cancelled, sent again at once, refused, taken, and slow: the events say why it waits, and that it takes long', async () => {
  const w = page();
  await w.bridge.connect();
  await w.bridge.talk('守門人', '在嗎'); await settle();
  w.api.run('t_1'); w.api.streams[0].send(1001, 'started'); await settle();
  await w.bridge.cancel(); w.api.void('t_1', 'cancelled'); w.api.streams[0].now(); await settle();
  assert.equal(w.of('turn-void')[0].began, true);
  w.late.length = 0; w.log.length = 0;
  w.api.rule('POST /turns', { before: LAST_TURN, times: 2 });
  await w.bridge.talk('守門人', '門開著嗎'); await settle();
  const says = () => [...new Set(w.of('turn-progress').map(describeProgress))];
  assert.deepEqual(says().slice(0, 2), [t('turn.submitting'), t('turn.retrying.last_turn')]);
  w.api.run('t_2'); w.api.streams.at(-1).send(1001, 'started'); await settle();
  assert.deepEqual(w.late.map(([ms]) => ms), [20001, 45001]);
  for (const [, go] of w.late.splice(0)) { go(); await settle(); }
  assert.deepEqual(says().slice(-3), [t('turn.running'), t('turn.slow.1'), t('turn.slow.2')]);
  await finish(w);
  assert.equal(w.of('turn-done').length, 1);
  // the next one begins from the beginning; cancelled while it still waits in the queue it had not begun
  await w.bridge.act('走'); await settle();
  assert.equal(w.late.length, 0);
  await w.bridge.cancel(); w.api.streams.at(-1).now(); await settle();
  assert.equal(w.of('turn-void').at(-1).began, false);
});

test('the stream ends and is there again: that it takes long is said; without the server it is not', async () => {
  const w = page(); await w.bridge.connect();
  await w.bridge.act('走'); await settle(); w.api.run('t_1'); w.api.streams[0].send(1001, 'started'); await settle();
  const says = () => describeProgress(w.of('turn-progress').at(-1));
  const [short, long] = w.late.splice(0).map(([, go]) => go);
  w.api.streams.at(-1).drop(); await settle(); assert.equal(says(), t('turn.running'));
  short(); await settle(); assert.equal(says(), t('turn.slow.1'));
  w.api.down = true; w.api.streams.at(-1).drop(); await settle(200); long(); await settle();
  assert.equal(says(), t('turn.reconnecting')); assert.equal(w.of('turn-progress').at(-1).slow, 2);
  w.api.down = false; await settle(300); assert.equal(says(), t('turn.slow.2'));
});

test('cancelled while the player was signed out: that it had begun is known of the submission, also on the next page', async () => {
  for (const next of [false, true]) {
    const w = page(); await w.bridge.connect();
    await w.bridge.act('走'); await settle(); w.api.run('t_1'); w.api.streams[0].send(1001, 'started'); await settle();
    w.api.signOut(); await w.bridge.connect(); w.api.void('t_1', 'cancelled');
    const v = next ? page({ api: w.api, who: null, recall: JSON.parse(JSON.stringify(w.bridge.remember())) }) : w;
    w.api.signIn('p_a'); await v.bridge.connect(); await settle(80);
    assert.deepEqual(v.of('turn-void').map((e) => [e.error.code, e.began]), [['cancelled', true]], String(next));
  }
});

test('a missing voided turn is forgotten and the words are sent as a new turn', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect();
  await w.bridge.act('走');
  await settle();
  w.api.void('t_1');
  w.api.streams[0].now();
  await settle();
  const { submissionId } = w.of('turn-void')[0];
  assert.ok(w.bridge.holds([submissionId]));
  w.api.rule('GET /turns/t_1', { before: [404, 'turn_not_found'] });
  assert.deepEqual(await w.bridge.act('走'), { turnId: 't_2', reused: false });
  assert.equal(w.bridge.holds([submissionId]), false);
  w.bridge.close();
});

for (const failure of [[401, 'unauthenticated'], [503, 'logged_out_unsaved'], [503, 'server_busy', { message: '你已登出，但伺服器暫時無法記錄，會自動重試。' }]]) {
  test(`explicit logout clears bridge memory even on ${failure[1]}`, async () => {
    const w = page();
    await w.bridge.connect();
    w.api.rule('POST /auth/logout', { before: [503, 'server_busy'] });
    await assert.rejects(w.bridge.logout(), { code: 'server_busy' });
    assert.ok(w.bridge.remember());
    w.api.rule('POST /auth/logout', { after: failure });
    if (failure[0] === 401) await assert.rejects(w.bridge.logout(), { name: 'BridgeError', code: 'signed_out' });
    else await assert.rejects(w.bridge.logout(), { code: 'logged_out_unsaved' });
    assert.equal(w.bridge.state.status, Status.LOGIN);
    assert.equal(w.bridge.remember(), null);
    assert.deepEqual(w.of('identity').map((e) => e.reason), ['player_changed']);
  });
}

test('only a turn that moves the player clears the other zone’s opening', async () => {
  for (const newer of [true, false]) {
    const w = page();
    w.api.player('p_a').opening = 'z-1';
    await w.bridge.connect();
    assert.ok(w.bridge.state.opening);
    await w.bridge.talk('守門人', '在嗎');
    await settle();
    w.api.rule('GET /me', { before: 'network', times: 10 });
    w.api.commit('t_1', REPLY, { state: { state_version: newer ? 4 : 2, location: { zone: 'z-2' } } });
    w.api.streams.at(-1).now();
    await settle();
    assert.equal(w.bridge.state.zone.id, newer ? 'z-2' : 'z-1');
    assert.equal(Boolean(w.bridge.state.opening), !newer);
    assert.deepEqual(w.of('turn-done')[0].suggestions, newer ? [] : ['往前走']);
  }
});

test('a void corrected during backoff is delivered instead of sending again', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect();
  await w.bridge.act('走'); await settle();
  w.api.void('t_1'); w.api.streams.at(-1).now(); await settle();
  const post = w.api.rule('POST /turns', { before: [503, 'zone_busy'], hold: true });
  const sending = w.bridge.act('走'); await settle(80);
  assert.equal(post.held.length, 1);
  w.api.commit('t_1', REPLY, { corrected: { code: 'corrected' } });
  post.release();
  assert.deepEqual(await sending, { turnId: 't_1', reused: true });
  assert.equal(w.api.turnsOf('p_a').length, 1);
  assert.equal(w.of('turn-done').length, 1);
  assert.equal(w.bridge.state.turnActive, false);
  w.bridge.close();
});

test('a correction from before reload has no elapsed times without its start', async () => {
  const w = page({ recheckDelays: [] });
  await w.bridge.connect(); await w.bridge.act('走'); await settle();
  w.api.void('t_1'); w.api.streams.at(-1).now(); await settle();
  const recall = w.bridge.remember(); w.bridge.close();
  w.api.commit('t_1', REPLY, { corrected: { code: 'corrected' } });
  const v = page({ api: w.api, who: null, recall });
  await v.bridge.connect(); await settle(100);
  assert.deepEqual(v.of('turn-done')[0].timing, { acceptedMs: null, firstPartMs: null, doneMs: null });
});

test('a day asleep after a lost response: the bridge finds the turn without another post', async () => {
  let now = 0;
  const w = page({ now: () => now });
  await w.bridge.connect(); await settle();
  w.holdNaps = true;
  w.api.rule('POST /turns', { after: 'network' });
  const send = w.bridge.act('買一個'); await settle(80);
  w.api.commit('t_1', REPLY);
  now += 86401000; w.wake();
  assert.equal((await send).turnId, 't_1');
  assert.equal(w.api.posts().length, 1);
});

test('a proxy 404 is no proof a voided turn is gone', async () => {
  const api = playApi({ ids: true });
  const w = page({ api, recheckDelays: [], fetchImpl: (url, init) =>
    String(url).endsWith('/turns/t_1') ? new Response('proxy', { status: 404 }) : api.fetch(url, init) });
  await w.bridge.connect(); await w.bridge.act('走'); await settle();
  api.void('t_1'); api.streams.at(-1).now(); await settle();
  api.commit('t_1', REPLY, { corrected: { code: 'corrected' } });
  await assert.rejects(w.bridge.act('走'), { status: 404, network: true });
  assert.equal(api.posts().length, 1);
});

test('an unsettled send kept without its time is looked up but never posted again', async () => {
  const w = page();
  await w.bridge.connect();
  LOST(w.api);
  await assert.rejects(w.bridge.act('買一個'));
  const recall = w.bridge.remember();
  delete recall.unsettled[0].sentAt;
  w.bridge.close();
  w.api.commit('t_1');
  for (let i = 0; i < 20; i += 1) w.api.commit(w.api.otherTab('p_a', '走').id);
  const v = page({ api: w.api, who: null, recall });
  await v.bridge.connect(); await settle(100);
  const posts = w.api.posts().length, reads = w.api.count('GET /turns');
  for (let i = 0; i < 2; i += 1) await assert.rejects(v.bridge.act('買一個'), { code: 'retry_expired' });
  assert.equal(w.api.posts().length, posts);
  assert.ok(w.api.count('GET /turns') > reads);
  assert.ok(v.of('turn-failed').at(-1).uncertain);
});

test('an expired explicit refusal also renews the id kept by the bridge', async () => {
  let now = 0;
  const w = page({ now: () => now });
  await w.bridge.connect();
  w.api.rule('POST /turns', { before: [503, 'world_paused'] });
  await assert.rejects(w.bridge.act('走'), { code: 'world_paused' });
  now += 86400001;
  const late = w.api.rule('POST /turns', { hold: true });
  const pending = w.bridge.act('走'); pending.catch(() => {}); await settle();
  const kept = w.bridge.remember().unsettled[0];
  late.release(); await pending;
  assert.deepEqual(w.api.posts().map((r) => r.body.client_turn_id), ['id1', 'id2']);
  assert.deepEqual([kept.clientTurnId, kept.sentAt], ['id2', now]);
});

test('only a known refusal can renew an expired id across a reload', async () => {
  for (const legacy of [false, true]) {
    let now = 1000;
    const w = page({ now: () => now });
    await w.bridge.connect();
    w.api.rule('POST /turns', { before: [503, 'world_paused'] });
    await assert.rejects(w.bridge.act('走'), { code: 'world_paused' });
    now += 86401000;
    const recall = JSON.parse(JSON.stringify(w.bridge.remember()));
    if (legacy) delete recall.unsettled[0].refused;
    w.bridge.close();
    const v = page({ api: w.api, who: null, recall, now: () => now, newId: () => 'fresh' });
    await v.bridge.connect(); await settle();
    if (legacy) await assert.rejects(v.bridge.act('走'), { code: 'retry_expired' });
    else assert.equal((await v.bridge.act('走')).reused, false);
    assert.deepEqual(w.api.posts().map((r) => r.body.client_turn_id), legacy ? ['id1'] : ['id1', 'fresh']);
  }
});

test('a send already retried when the page goes no longer counts as refused', async () => {
  let now = 1000;
  const w = page({ now: () => now });
  await w.bridge.connect();
  w.api.rule('POST /turns', { before: [503, 'world_paused'] });
  await assert.rejects(w.bridge.act('走'), { code: 'world_paused' });
  const recall = w.bridge.remember();
  w.bridge.close();
  const v = page({ api: w.api, who: null, recall, now: () => now });
  await v.bridge.connect(); await settle();
  const late = w.api.rule('POST /turns', { hold: true });
  const sent = v.bridge.act('走'); await settle();
  const saved = v.bridge.remember().unsettled[0];
  late.release(); await sent;
  assert.equal(recall.unsettled[0].refused, true);
  assert.notEqual(saved.refused, true);
  assert.equal(saved.clientTurnId, 'id1');
});

test('reloading during takeover settles the original submission once, even outside recent history', async () => {
  for (const later of [0, 20]) {
    const w = page();
    await w.bridge.connect();
    LOST(w.api);
    await assert.rejects(w.bridge.act('買一個', { near: '鐵匠' }));
    const recall = w.bridge.remember();
    assert.equal(recall.open[0].action, '');
    assert.equal(recall.unsettled.length, 1);
    w.bridge.close();
    w.api.commit('t_1');
    for (let i = 0; i < later; i += 1) w.api.commit(w.api.otherTab('p_a', '走').id);
    const v = page({ api: w.api, who: null, recall });
    await v.bridge.connect(); await settle(100);
    assert.deepEqual(v.bridge.remember().unsettled, []);
    assert.deepEqual(v.of('turn-done').map((e) => [e.turnId, e.submissionId, e.near]),
      [['t_1', 'k' + recall.unsettled[0].id, '鐵匠']]);
    v.bridge.close();
  }
});

test('a retry accepted before a local view change is looked up after a day, not sent as a new turn', async () => {
  let now = 1000;
  const w = page({ now: () => now });
  await w.bridge.connect(); await settle();
  w.api.rule('POST /turns', { before: [503, 'world_paused'] });
  await assert.rejects(w.bridge.act('買一個'), { code: 'world_paused' });
  const late = w.api.rule('POST /turns', { hold: true });
  const send = w.bridge.act('買一個'); send.catch(() => {}); await settle();
  w.api.commit('t_1');
  w.holdNaps = true;
  const offline = w.api.rule(/^GET \/turns$/, { before: 'network', times: 10 });
  w.api.signIn('p_a'); await w.bridge.connect(); await settle();
  late.release();
  await assert.rejects(send, { code: 'view_changed' });
  assert.equal(w.of('turn-failed').at(-1).uncertain, true);
  const kept = w.bridge.remember().unsettled[0];
  offline.stop(); now += 86400001;
  const result = await w.bridge.act('買一個');
  assert.deepEqual([kept.refused, result.turnId, result.reused, w.api.posts().map((r) => r.body.client_turn_id),
    w.api.turnsOf('p_a').map((t) => t.status)], [false, 't_1', true, ['id1', 'id1'], ['committed']]);
});

test('a real view refusal of a retry keeps a previous explicit refusal', async () => {
  let now = 1000;
  const w = page({ now: () => now });
  await w.bridge.connect(); await settle();
  w.api.rule('POST /turns', { before: [503, 'world_paused'] });
  await assert.rejects(w.bridge.act('走'), { code: 'world_paused' });
  w.api.signIn('p_a');
  await assert.rejects(w.bridge.act('走'), { code: 'view_changed' });
  await settle(120);
  assert.equal(w.api.posts().at(-1).status, 409);
  now += 86400001;
  await w.bridge.act('走');
  assert.deepEqual(w.api.posts().map((r) => r.body.client_turn_id), ['id1', 'id1', 'id2']);
});

test('an accepted retry is not a refusal when reading it back ends the login', async () => {
  for (const [status, code, reason] of [[401, 'unauthenticated', 'signed_out'], [403, 'not_member', 'not_member']]) {
    let now = 1000;
    const w = page({ now: () => now });
    await w.bridge.connect(); await settle();
    w.api.rule('POST /turns', { before: [503, 'world_paused'] });
    await assert.rejects(w.bridge.act('買一個'), { code: 'world_paused' });
    w.api.unchecked = true;
    w.api.rule(/^GET \/turns$/, { before: [status, code] });
    await assert.rejects(w.bridge.act('買一個'), { code: reason });
    assert.equal(w.api.posts().at(-1).status, 202);
    w.api.commit('t_1');
    const kept = w.bridge.remember().unsettled[0];
    w.api.signIn('p_a');
    w.holdNaps = true;
    const offline = w.api.rule(/^GET \/turns$/, { before: 'network', times: 10 });
    await w.bridge.connect(); await settle(80);
    offline.stop(); now += 86400001;
    const result = await w.bridge.act('買一個');
    assert.deepEqual([kept.refused, result.turnId, result.reused, w.api.posts().map((r) => r.body.client_turn_id),
      w.api.turnsOf('p_a').length], [false, 't_1', true, ['id1', 'id1'], 1]);
    w.bridge.close();
  }
});
