import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError, createApi, within } from '../src/api.js';
import { initialTurnState, turnReducer, visibleNarration } from '../src/turn-state.js';
import { sleep } from '../src/util.js';
import { LAST_TURN } from './play-api.js';
import { SLOW_MS, createSlowWatch, isLastTurn, whyAgain, createTurnSends, createTurnSubmitter, createSupportSender, followStream, sseStream, turnPoller, isRetryable, backoffDelay, readPatiently,
  typedEvent, nextTurnsPage, TURN_EVENTS, SUPPORT_EVENTS, SUPPORT_TERMINAL } from '../src/turns.js';

const noSleep = () => Promise.resolve();
const ids = () => { let n = 0; return () => `id-${++n}`; };
const net = () => new ApiError({ network: true });
const apiErr = (status, code, extra = {}) => new ApiError({ status, code, ...extra });

// ───────────── idempotent resend

test('a lost answer is resent with the same client_turn_id and the same action', async () => {
  const calls = [];
  const answers = [net(), net(), { status: 200, data: { turn: { id: 't_1', status: 'queued', position: 0 } } }];
  const retries = [];
  const s = createTurnSubmitter({
    postTurn: async (id, action) => { calls.push([id, action]); const a = answers.shift(); if (a instanceof Error) throw a; return a; },
    newId: ids(), sleep: noSleep, onRetry: (n) => retries.push(n),
  });
  const r = await s.submit('看看四周');
  assert.deepEqual(calls, [['id-1', '看看四周'], ['id-1', '看看四周'], ['id-1', '看看四周']]);
  assert.deepEqual(retries, [2, 3]);
  assert.equal(r.kind, 'accepted');
  assert.equal(r.reused, true, '200 means the server already had this turn');
  assert.equal(s.pending, null, 'the pair is forgotten once accepted');
});

test('after giving up, a manual retry of the same text reuses the id; different text gets a new one', async () => {
  const calls = [];
  let fail = true;
  const s = createTurnSubmitter({
    postTurn: async (id, action) => {
      calls.push([id, action]);
      if (fail) throw net();
      return { status: 202, data: { turn: { id: 't_2', status: 'queued' } } };
    },
    newId: ids(), sleep: noSleep, maxAttempts: 3,
  });
  await assert.rejects(s.submit('A'), (e) => e.network === true);
  assert.equal(calls.length, 3);
  assert.deepEqual(s.pending, { clientTurnId: 'id-1', action: 'A', uncertain: true });
  fail = false;
  await s.submit('A');
  assert.deepEqual(calls.at(-1), ['id-1', 'A']);
  await s.submit('B');
  assert.deepEqual(calls.at(-1), ['id-2', 'B']);
});

test('changing the text after a failure gives a new id (the old id must not carry different content)', async () => {
  const calls = [];
  const s = createTurnSubmitter({
    postTurn: async (id, action) => { calls.push([id, action]); throw apiErr(422, 'invalid_action'); },
    newId: ids(), sleep: noSleep,
  });
  await assert.rejects(s.submit('A'));
  await assert.rejects(s.submit('A2'));
  assert.deepEqual(calls, [['id-1', 'A'], ['id-2', 'A2']], 'a definitive 422 is not retried automatically');
});

test('turn_in_progress points at the existing turn; idempotency_conflict forgets the id', async () => {
  const s = createTurnSubmitter({
    postTurn: async () => { throw apiErr(409, 'turn_in_progress', { details: { turn_id: 't_old' } }); },
    newId: ids(), sleep: noSleep,
  });
  assert.deepEqual(await s.submit('A'), { kind: 'in_progress', turnId: 't_old', clientTurnId: 'id-1' });

  const c = createTurnSubmitter({ postTurn: async () => { throw apiErr(409, 'idempotency_conflict'); }, newId: ids(), sleep: noSleep });
  await assert.rejects(c.submit('A'), (e) => e.code === 'idempotency_conflict');
  assert.equal(c.pending, null);
});

test('busy servers are retried and Retry-After is respected; rate limits and pauses are not retried', async () => {
  const waits = [];
  let n = 0;
  const s = createTurnSubmitter({
    postTurn: async () => {
      n += 1;
      if (n === 1) throw apiErr(503, 'zone_busy', { retryAfter: 12 });
      return { status: 202, data: { turn: { id: 't', status: 'queued' } } };
    },
    newId: ids(), sleep: async (ms) => { waits.push(ms); },
  });
  await s.submit('A');
  assert.deepEqual(waits, [12000]);
  for (const err of [apiErr(429, 'rate_limited_minute', { retryAfter: 5 }), apiErr(503, 'world_paused'), apiErr(401, 'unauthenticated')]) {
    let count = 0;
    const x = createTurnSubmitter({ postTurn: async () => { count += 1; throw err; }, newId: ids(), sleep: noSleep });
    await assert.rejects(x.submit('A'), (e) => e === err);
    assert.equal(count, 1, err.code);
  }
});

test('a 2xx without a turn object is treated as a lost answer', async () => {
  let n = 0;
  const s = createTurnSubmitter({
    postTurn: async () => { n += 1; return n === 1 ? { status: 202, data: {} } : { status: 200, data: { turn: { id: 't', status: 'queued' } } }; },
    newId: ids(), sleep: noSleep,
  });
  const r = await s.submit('A');
  assert.equal(n, 2);
  assert.equal(r.turn.id, 't');
});

test('the support sender uses message objects', async () => {
  const s = createSupportSender({ postSupport: async (id, text) => ({ status: 202, data: { message: { id: `m_${id}`, status: 'pending', text } } }),
    newId: ids(), sleep: noSleep });
  const r = await s.submit('hi');
  assert.equal(r.turn.id, 'm_id-1');
});

test('isRetryable and backoffDelay', () => {
  assert.equal(isRetryable(net()), true);
  assert.equal(isRetryable(apiErr(500, 'internal')), true);
  assert.equal(isRetryable(apiErr(503, 'server_busy')), true);
  assert.equal(isRetryable(apiErr(503, 'support_unavailable')), false);
  assert.equal(isRetryable(new TypeError('x')), false);
  assert.deepEqual([1, 2, 3, 4, 5].map((a) => backoffDelay(a)), [1000, 2000, 4000, 8000, 8000]);
  assert.equal(backoffDelay(1, 30), 30000);
});

test('sends: a send without an answer keeps its id while other words are sent; settled, the same words are a new turn', async () => {
  const calls = [];
  const turns = new Map();                                      // the server: one turn per id
  let lost = true;
  const sends = createTurnSends({ newId: ids(), sleep: noSleep, maxAttempts: 2, postTurn: async (id, action) => {
    calls.push([id, action]);
    const known = turns.has(id);
    if (!known) turns.set(id, { id: `t_${turns.size + 1}`, action, status: 'committed' });
    if (lost) throw net();
    return { status: known ? 200 : 202, data: { turn: turns.get(id) } };
  } });
  await assert.rejects(sends.submit('A'));
  lost = false;
  assert.equal((await sends.submit('B')).reused, false);
  const again = await sends.submit('A');
  assert.deepEqual([again.reused, again.turn.id, turns.size], [true, 't_1', 2], 'the turn it already has');
  await sends.submit('A');
  assert.equal(turns.size, 3, 'answered: said again it is a new turn');
  lost = true;
  await assert.rejects(sends.submit('C'));
  lost = false;
  assert.deepEqual([sends.has('C'), sends.uncertain('C')], [true, true]);
  assert.deepEqual([undefined, 'id-9'].map((id) => sends.claim(id)), [null, null], 'nothing is claimed without its id');
  assert.equal(sends.claim('id-4'), 'C');                       // its turn was found, by the id
  assert.equal(sends.has('C'), false);
  assert.equal((await sends.submit('C')).reused, false);
  assert.deepEqual(calls.map(([id]) => id), ['id-1', 'id-1', 'id-2', 'id-1', 'id-3', 'id-4', 'id-4', 'id-5']);
});

test('uncertain: until the server answers for the id itself; an answer without a turn keeps the id', async () => {
  const cases = [[[net(), net()], true], [[net(), apiErr(429, 'rate_limited')], false], [[net(), apiErr(503, 'world_paused')], false],
    [[apiErr(503, 'zone_busy'), apiErr(503, 'zone_busy')], false], [[apiErr(500, 'internal'), apiErr(401, 'unauthenticated')], true],
    [[net(), apiErr(403, 'csrf_failed')], true], [[{ status: 202, data: {} }, { status: 202, data: {} }], true]];
  for (const [answers, uncertain] of cases) {
    const s = createTurnSubmitter({ newId: ids(), sleep: noSleep, maxAttempts: 2,
      postTurn: async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; } });
    await assert.rejects(s.submit('A'));
    assert.equal(s.pending.uncertain, uncertain);
    assert.equal(s.pending.clientTurnId, 'id-1');
  }
});

test('before every repeat, never before the first send: what beforeResend throws ends it; unreachable, it waits', async () => {
  const log = [];
  const s = createTurnSubmitter({ newId: ids(), sleep: async () => { log.push('wait'); }, postTurn: async () => { log.push('post'); throw apiErr(503, 'zone_busy'); } });
  const checks = [net(), null, apiErr(0, 'zone_changed')];
  await assert.rejects(s.submit('A', { beforeResend: async () => { log.push('check'); const c = checks.shift(); if (c) throw c; } }), { code: 'zone_changed' });
  assert.deepEqual(log, ['post', 'wait', 'check', 'wait', 'check', 'post', 'wait', 'check']);
  assert.equal(s.pending.clientTurnId, 'id-1');
});

test('readPatiently: temporary failures and limits are asked again, a final answer is thrown', async () => {
  const waits = [];
  const answers = [net(), apiErr(429, 'rate_limited', { retryAfter: 9 }), apiErr(500, 'internal'), 'x'];
  const ask = async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; };
  assert.equal(await readPatiently(ask, async (ms) => { waits.push(ms); }), 'x');
  assert.deepEqual(waits, [1000, 9000, 4000]);
  await assert.rejects(readPatiently(async () => { throw apiErr(404, 'turn_not_found'); }, noSleep), { status: 404 });
});

test('sends: a wait before sending again ends with the page, and nothing is sent after it', async () => {
  const page = new AbortController();
  let posts = 0;
  const sends = createTurnSends({ newId: ids(), sleep: (ms) => sleep(ms, page.signal), postTurn: async () => { posts += 1; throw net(); } });
  const sending = sends.submit('A');
  await new Promise((r) => setTimeout(r, 10));
  page.abort();
  await assert.rejects(sending, (e) => e.name === 'AbortError');
  assert.equal(posts, 1);
});

// ───────────── following a stream

const ev = (event, id, data) => ({ event, id: String(id), data: JSON.stringify(data) });

/** A scripted stream(): each call plays the next script entry — events then end, or events then throw. */
function scripted(scripts, log) {
  return async ({ lastEventId, onEvent }) => {
    log.push(lastEventId);
    const s = scripts.shift();
    if (!s) throw net();
    for (const e of s.events || []) onEvent(e);
    if (s.throws) throw s.throws;
  };
}

test('drop mid-narration, reconnect with Last-Event-ID, replayed events are not delivered twice', async () => {
  const opened = [];
  const got = [];
  const stream = scripted([
    { events: [ev('queued', 1, { position: 1 }), ev('started', 2, {}), ev('narration', 3, { segment: 0, text: 'A' })], throws: net() },
    // The server replays from after id 3, but a proxy might resend 3 too: it must be dropped.
    { events: [ev('narration', 3, { segment: 0, text: 'A' }), ev('narration', 4, { segment: 1, text: 'B' }),
      ev('committed', 5, { narration: 'AB', state: { state_version: 2 } })] },
  ], opened);
  const end = await followStream({ stream, poll: async () => assert.fail('should not poll'), onEvent: (e) => got.push(e), sleep: noSleep });
  assert.deepEqual(opened, [null, 3]);
  assert.deepEqual(got.map((e) => `${e.type}:${e.id}`), ['queued:1', 'started:2', 'narration:3', 'narration:4', 'committed:5']);
  assert.equal(end.type, 'committed');
  assert.equal(got.filter((e) => e.type === 'narration').map((e) => e.data.text).join(''), end.data.narration);
});

test('a stream that ends without a terminal event is reopened (server max lifetime)', async () => {
  const opened = [];
  const modes = [];
  const stream = scripted([
    { events: [ev('queued', 1, { position: 3 })] },
    { events: [ev('voided', 2, { error: { code: 'queue_timeout' } })] },
  ], opened);
  const end = await followStream({ stream, poll: async () => null, onEvent: () => {}, onConnection: (m) => modes.push(m), sleep: noSleep });
  assert.equal(end.type, 'voided');
  assert.deepEqual(opened, [null, 1]);
  assert.deepEqual(modes, ['stream', 'reconnecting', 'idle']);
});

test('too_many_streams falls back to polling at once; polling ends at the terminal snapshot', async () => {
  const opened = [];
  const sleeps = [];
  const snapshots = [{ status: 'queued', position: 1 }, { status: 'running' }, { status: 'committed', narration: 'N', state: {} }];
  const got = [];
  const end = await followStream({
    stream: scripted([{ throws: apiErr(429, 'too_many_streams') }], opened),
    poll: turnPoller(async () => ({ data: { turn: { id: 't', ...snapshots.shift() } } }), 't'),
    onEvent: (e) => got.push(e), sleep: async (ms) => { sleeps.push(ms); }, pollIntervalMs: 2500,
  });
  assert.equal(opened.length, 1);
  assert.deepEqual(got.map((e) => e.turn.status), ['queued', 'running', 'committed']);
  assert.equal(end.turn.status, 'committed');
  assert.deepEqual(sleeps, [2500, 2500], 'polls no faster than the interval');
});

test('repeated drops without progress switch to polling after maxReconnects', async () => {
  const opened = [];
  const end = await followStream({
    stream: async (o) => { opened.push(o.lastEventId); throw net(); },
    poll: async () => ({ type: 'snapshot', turn: { status: 'voided', error: { code: 'server_restarted' } }, terminal: true }),
    onEvent: () => {}, sleep: noSleep, maxReconnects: 3,
  });
  assert.equal(opened.length, 4);
  assert.equal(end.turn.error.code, 'server_restarted');
});

test('a poll that fails is repeated later and later, never before its Retry-After, and is prompt again once answered', async () => {
  const sleeps = [];
  const answers = [net(), apiErr(503, 'server_busy'), apiErr(429, 'rate_limited', { retryAfter: 45 }), net(), net(), { status: 'running' }, net(), { status: 'committed' }];
  await followStream({
    stream: async () => { throw apiErr(503, 'server_busy'); },
    poll: turnPoller(async () => { const a = answers.shift(); if (a instanceof Error) throw a; return { data: { turn: { id: 't', ...a } } }; }, 't'),
    onEvent: () => {}, sleep: async (ms) => { sleeps.push(ms); }, pollIntervalMs: 2500,
  });
  assert.deepEqual(sleeps, [5000, 10000, 45000, 30000, 30000, 2500, 5000]);
});

test('404, 401 and 403 are final', async () => {
  for (const err of [apiErr(404, 'turn_not_found'), apiErr(401, 'unauthenticated'), apiErr(403, 'not_member')]) {
    await assert.rejects(followStream({ stream: async () => { throw err; }, poll: async () => null, onEvent: () => {}, sleep: noSleep }),
      (e) => e === err);
  }
});

test('poll network errors are retried; aborting stops everything', async () => {
  const controller = new AbortController();
  let polls = 0;
  const p = followStream({
    stream: async () => { throw apiErr(503, 'server_busy'); },
    poll: async () => { polls += 1; if (polls === 3) controller.abort(); throw net(); },
    onEvent: () => {}, sleep: noSleep, signal: controller.signal,
  });
  await assert.rejects(p, (e) => e.name === 'AbortError');
  assert.equal(polls, 3);
});

test('support streams use reply/done/failed', async () => {
  const got = [];
  const end = await followStream({
    stream: scripted([{ events: [ev('reply', 1, { segment: 0, text: '你好' }), ev('queued', 2, {}), ev('done', 3, {})] }], []),
    poll: async () => null, onEvent: (e) => got.push(e.type), sleep: noSleep, known: SUPPORT_EVENTS, terminal: SUPPORT_TERMINAL,
  });
  assert.deepEqual(got, ['reply', 'done'], 'events of other kinds are ignored');
  assert.equal(end.type, 'done');
});

test('typedEvent converts ids and JSON', () => {
  assert.deepEqual(typedEvent({ event: 'started', id: '7', data: '{}' }), { type: 'started', id: 7, data: {} });
  assert.deepEqual(typedEvent({ event: 'x', id: '', data: 'not json' }), { type: 'x', id: null, data: {} });
});

// ───────────── sseStream: open + read with an idle watchdog

test('sseStream passes Last-Event-ID through and reports parsed events', async () => {
  const seen = [];
  const stream = sseStream(async ({ lastEventId }) => {
    seen.push(lastEventId);
    return new Response(`event: started\nid: ${Number(lastEventId) + 1}\ndata: {}\n\n`);
  });
  const got = [];
  await stream({ lastEventId: 4, signal: null, onEvent: (e) => got.push(e) });
  assert.deepEqual(seen, [4]);
  assert.deepEqual(got, [{ event: 'started', data: '{}', id: '5' }]);
});

test('sseStream cuts a silent connection and reports it as a network drop', async () => {
  const stream = sseStream(async ({ signal }) => new Response(new ReadableStream({
    start(c) {
      c.enqueue(new TextEncoder().encode(': ping\n\n'));
      signal.addEventListener('abort', () => c.error(signal.reason));
    },
  })), { idleMs: 30 });
  await assert.rejects(stream({ lastEventId: null, signal: null, onEvent: () => {} }), (e) => e instanceof ApiError && e.network);
});

test('sseStream rethrows an outside abort as an abort', async () => {
  const outer = new AbortController();
  const stream = sseStream(async ({ signal }) => new Response(new ReadableStream({
    start(c) { signal.addEventListener('abort', () => c.error(signal.reason)); },
  })), { idleMs: 10000 });
  const p = stream({ lastEventId: null, signal: outer.signal, onEvent: () => {} });
  setTimeout(() => outer.abort(), 10);
  await assert.rejects(p, (e) => e.name === 'AbortError');
});

// ───────────── the server's shapes (seed-server /play)

test('a stream that ends without its last event: the turn is read, and takes the place of the pieces that came', async () => {
  const turn = { id: 't', status: 'committed', narration: '全部的敘事。', passages: null, state: null, suggestions: ['看看'] };
  for (const sent of [[], [ev('narration', 1003, { segment: 0, text: '全部' }), ev('narration', 1004, { segment: 1, text: '走樣的' })]]) {
    const opened = [];
    let state = turnReducer(initialTurnState(), { type: 'attach', turnId: 't' });
    const end = await followStream({ stream: scripted([{ events: [ev('started', 1001, {}), ...sent] }], opened), poll: turnPoller(async () => ({ data: { turn } }), 't'), sleep: noSleep,
      onEvent: (e) => { state = turnReducer(state, e.type === 'snapshot' ? e : { type: e.type, data: e.data }); } });
    assert.equal(end.turn, turn);
    assert.deepEqual(opened, [null]);                          // read once, not taken up again
    assert.equal(visibleNarration(state), '全部的敘事。');
  }
});

test('a stream that ends early and a server that does not say more: it is taken up again; not found is the end', async () => {
  const opened = [];
  const stream = scripted([{ events: [ev('started', 1001, {})] }, { events: [ev('committed', 1005, { narration: 'A' })] }], opened);
  await followStream({ stream, poll: async () => { throw new ApiError({ status: 503, code: 'server_busy' }); }, onEvent() {}, sleep: noSleep });
  assert.deepEqual(opened, [null, 1001]);
  await assert.rejects(followStream({ stream: scripted([{ events: [] }], []), poll: async () => { throw new ApiError({ status: 404, code: 'turn_not_found' }); }, onEvent() {}, sleep: noSleep }), { code: 'turn_not_found' });
});

test('seed-server event ids: queued 1000 − position, started 1001, commit_unknown 1002, narration from 1003', async () => {
  assert.ok(TURN_EVENTS.has('commit_unknown'));
  const opened = [];
  const got = [];
  const stream = scripted([
    { events: [ev('queued', 998, { position: 2 }), ev('queued', 999, { position: 1 }), ev('started', 1001, {}),
      ev('commit_unknown', 1002, { code: 'commit_unknown', message: '提交狀態未知' })] },
    // the stream reached its longest life while the world was opened again; resumed after 1002
    { events: [ev('narration', 1003, { segment: 0, text: 'A' }), ev('narration', 1004, { segment: 1, text: 'B' }),
      ev('committed', 1005, { narration: 'AB', state: null, suggestions: ['看看'] })] },
  ], opened);
  let asked = 0;
  const poll = async () => { asked += 1; return { type: 'snapshot', turn: { id: 't', status: 'running' }, terminal: false }; };
  const end = await followStream({ stream, poll, onEvent: (e) => got.push(e), sleep: noSleep });
  assert.equal(asked, 1);                                      // it ended in order: how do things stand? Not over: taken up again
  assert.deepEqual(opened, [null, 1002]);
  assert.deepEqual(got.map((e) => e.type), ['queued', 'queued', 'started', 'commit_unknown', 'snapshot', 'narration', 'narration', 'committed']);
  assert.equal(end.id, 1005);
});

test('a restart void reaches a stream resumed after started (voided is 1003)', async () => {
  const opened = [];
  const stream = scripted([
    { events: [ev('started', 1001, {})], throws: net() },
    { events: [ev('voided', 1003, { error: { code: 'server_restarted' } })] },
  ], opened);
  const end = await followStream({ stream, poll: async () => assert.fail('no poll'), onEvent: () => {}, sleep: noSleep });
  assert.deepEqual(opened, [null, 1001]);
  assert.equal(end.type, 'voided');
});

test('GET /turns paging follows the next cursor of the server, and stops at next: null', () => {
  assert.deepEqual(nextTurnsPage({ items: [], next: 41 }, [{ seq: 60 }, { seq: 41 }], null), { before: 41, done: false });
  assert.deepEqual(nextTurnsPage({ items: [], next: null }, [{ seq: 60 }], 61), { before: 61, done: true });
  // retention: 20 items above seq 1 but the server says there is nothing older
  const page = Array.from({ length: 20 }, (_, i) => ({ seq: 300 - i }));
  assert.equal(nextTurnsPage({ items: page, next: null }, page, null).done, true);
  // a server without next: the smallest seq, done at a short page or seq 1
  assert.deepEqual(nextTurnsPage({ items: page }, page, null), { before: 281, done: false });
  assert.deepEqual(nextTurnsPage({ items: [{ seq: 3 }] }, [{ seq: 3 }], null), { before: 3, done: true });
  assert.deepEqual(nextTurnsPage({ next: '12' }, [], null), { before: 12, done: false });
  assert.deepEqual(nextTurnsPage({ next: 0 }, [], 5), { before: 5, done: true });
});

test('support: 409 message_in_progress points at the message still waiting for its reply', async () => {
  const calls = [];
  const s = createSupportSender({
    postSupport: async (id, text) => {
      calls.push([id, text]);
      throw apiErr(409, 'message_in_progress', { details: { message_id: 'm_waiting' } });
    },
    newId: ids(), sleep: noSleep,
  });
  const r = await s.submit('還在嗎？');
  assert.deepEqual(r, { kind: 'in_progress', turnId: 'm_waiting', clientTurnId: 'id-1' });
  assert.equal(calls.length, 1, 'not retried');
  assert.equal(s.pending, null);
  // without details it is an ordinary error
  const bare = createSupportSender({ postSupport: async () => { throw apiErr(409, 'message_in_progress'); },
    newId: ids(), sleep: noSleep });
  await assert.rejects(bare.submit('x'), (e) => e.code === 'message_in_progress');
});

test('pauses, commit_unknown and a world opened again: only server_busy is resent automatically', () => {
  assert.equal(isRetryable(apiErr(503, 'server_busy', { retryAfter: 5 })), true);
  assert.equal(isRetryable(apiErr(503, 'world_paused')), false);
  assert.equal(isRetryable(apiErr(409, 'commit_unknown')), false);
  assert.equal(isRetryable(apiErr(409, 'message_in_progress')), false);
  assert.equal(backoffDelay(1, 5), 5000);
});

test('a corrected turn resumed past the voided it never got: corrected 1004, narration from 1005, committed after', async () => {
  assert.ok(TURN_EVENTS.has('corrected'), 'the corrected event is a turn event the client follows');
  const opened = [];
  const got = [];
  const stream = scripted([
    // the stream dropped while the turn was running (last id 1002); meanwhile the record was said corrected
    { events: [ev('started', 1001, {}), ev('commit_unknown', 1002, { code: 'commit_unknown', message: '…' })], throws: net() },
    { events: [ev('corrected', 1004, { code: 'corrected', message: '先前的作廢已更正。' }),
      ev('narration', 1005, { segment: 0, text: '你' }), ev('narration', 1006, { segment: 1, text: '好。' }),
      ev('committed', 1007, { narration: '你好。', state: { v: 1 }, suggestions: [] })] },
  ], opened);
  const end = await followStream({ stream, poll: async () => assert.fail('no poll'), onEvent: (e) => got.push(e), sleep: noSleep });
  assert.equal(end.type, 'committed');
  assert.deepEqual(opened, [null, 1002]);
  assert.deepEqual(got.map((e) => `${e.type}:${e.id}`), ['started:1001', 'commit_unknown:1002', 'corrected:1004',
    'narration:1005', 'narration:1006', 'committed:1007']);
  assert.equal(got.filter((e) => e.type === 'narration').map((e) => e.data.text).join(''), end.data.narration);
});

test('why it is sent again: the turn before is told from other busy servers by the very words, and by nothing less', () => {
  const [status, code, { message }] = LAST_TURN;
  assert.equal(whyAgain(apiErr(status, code, { message })), 'last_turn');
  for (const [s, c, m] of [[503, 'server_busy', ''], [503, 'server_busy', '伺服器忙碌中，請稍後再送。'], [503, 'server_busy', `${message}。`], [503, 'zone_busy', message], [500, 'server_busy', message]]) {
    assert.equal(isLastTurn(apiErr(s, c, { message: m })), false, `${s} ${c} ${m}`);
  }
  assert.equal(whyAgain(apiErr(503, 'server_busy')), 'server_busy');
  assert.equal(whyAgain(net()), 'network');
});

test('that it takes long is said once at each time, from when it is written, and not after its end', async () => {
  const said = [];
  const naps = [];
  const watch = createSlowWatch({ say: (n) => said.push(n), sleep: (ms, signal) => new Promise((go, no) => { naps.push([ms, go]); signal.addEventListener('abort', () => no(signal.reason)); }) });
  const wake = async (n) => { naps[n][1](); await new Promise((r) => setImmediate(r)); };
  watch(false); assert.equal(naps.length, 0);
  watch(true); watch(true); assert.deepEqual(naps.map(([ms]) => ms), SLOW_MS);
  await wake(0); watch(true); assert.deepEqual(said, [1]);
  watch(false); await wake(1); assert.deepEqual(said, [1]);
  watch(true); assert.equal(naps.length, 4);                      // another turn: from the beginning
  await wake(2); await wake(3); assert.deepEqual(said, [1, 1, 2]);
});

test('how the server is reached: the stream that is taken up again is said to be there, a poll only once it is answered', async () => {
  const modes = [];
  let opened = 0;
  const open = async () => { opened += 1; if (opened > 2) throw net(); return {}; };
  const read = async (_, { onEvent }) => { if (opened === 1) onEvent({ id: '1001', event: 'started', data: '{}' }); throw net(); };
  const polls = [net(), net(), null, null, net(), { type: 'snapshot', turn: { id: 't', status: 'committed' }, terminal: true }];
  await followStream({ stream: sseStream(open, { read }), onEvent: () => {}, onConnection: (m) => modes.push(m), sleep: noSleep, maxReconnects: 2,
    poll: async () => { const next = polls.shift(); if (next instanceof Error) throw next; return next; } });
  assert.deepEqual(modes, ['stream', 'reconnecting', 'stream', 'reconnecting', 'polling', 'reconnecting', 'idle']);      // (it was over when it was asked again: nothing is said of the way)
});

test('refused because another turn is under way: the words are no more settled than any that were refused', async () => {
  const answers = [apiErr(409, 'turn_in_progress', { details: { turn_id: 't_old' } }), { status: 202, data: { turn: { id: 't_1' } } }];
  const sends = createTurnSends({ newId: ids(), sleep: noSleep, postTurn: async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; } });
  assert.equal((await sends.submit('A')).kind, 'in_progress'); assert.deepEqual([sends.has('A'), sends.uncertain('A')], [true, false]);
  await sends.submit('A'); assert.equal(sends.has('A'), false);
});

test('one event before each dropped stream does not postpone polling forever', async () => {
  const opened = [];
  const stream = scripted([1, 2, 3, 4].map((id) => ({ events: [ev('queued', id, { position: 1 })], throws: net() })), opened);
  await followStream({ stream, maxReconnects: 2, sleep: noSleep, onEvent: () => {},
    poll: async () => ({ type: 'snapshot', terminal: true, turn: { status: 'committed' } }) });
  assert.deepEqual(opened, [null, 1, 2]);
});

test('no automatic or manual repeat of an uncertain id past the server window without a matching turn', async () => {
  for (const elapsed of [86399000, 86400000, 86401000]) {
    let now = 0, posts = 0;
    const sender = createTurnSubmitter({ newId: ids(), now: () => now, sleep: async () => { now += elapsed; },
      postTurn: async () => { if (++posts === 1) throw net(); return { status: 200, data: { turn: { id: 't_1' } } }; } });
    if (elapsed < 86400000) {
      assert.equal((await sender.submit('A')).turn.id, 't_1');
      assert.equal(posts, 2);
    } else {
      for (let i = 0; i < 2; i += 1) await assert.rejects(sender.submit('A'), { code: 'retry_expired' });
      assert.equal(posts, 1);
    }
  }
});

test('an expired explicit refusal gets a new id only on a manual send', async () => {
  for (const code of ['world_paused', 'zone_busy']) {
    let now = 0;
    const posts = [];
    const sends = createTurnSends({ newId: ids(), now: () => now, sleep: async () => { now += 86400000; },
      postTurn: async (id) => {
        posts.push(id);
        if (posts.length === 1) throw apiErr(503, code);
        return { status: 202, data: { turn: { id: 't_1' } } };
      } });
    await assert.rejects(sends.submit('走'), { code: code === 'world_paused' ? code : 'retry_expired' });
    assert.deepEqual(posts, ['id-1']);
    now += 86400001;
    assert.equal((await sends.submit('走')).kind, 'accepted');
    assert.deepEqual(posts, ['id-1', 'id-2']);
  }
});

test('aborted streams and polls never deliver a resolved event', async () => {
  for (const mode of ['stream', 'poll', 'fallback']) {
    const abort = new AbortController(), seen = [];
    const run = followStream({ signal: abort.signal, sleep: noSleep, onEvent: (e) => seen.push(e.type),
      stream: async ({ onEvent }) => {
        if (mode === 'fallback') throw apiErr(406, 'not_acceptable');
        if (mode === 'stream') { abort.abort(); onEvent({ event: 'narration', data: '{}' }); }
      },
      poll: async () => { abort.abort(); return { type: 'snapshot', terminal: true }; } });
    await assert.rejects(run, { name: 'AbortError' });
    assert.deepEqual(seen, []);
  }
});

test('a refused id stays refused if the next press stops before acceptance', async () => {
  for (const reason of ['expired', 'view_changed']) {
    let now = 0;
    const posts = [];
    const sender = createTurnSubmitter({ now: () => now, newId: ids(), sleep: noSleep,
      postTurn: async (id, action, { checkAge }) => {
        if (!posts.length) { posts.push(id); throw apiErr(503, 'world_paused'); }
        if (now < 86400000) {
          now += 2000;
          if (reason === 'expired') checkAge();
          throw apiErr(409, 'view_changed');
        }
        posts.push(id);
        return { status: 202, data: { turn: { id: 't' } } };
      } });
    await assert.rejects(sender.submit('走'), { code: 'world_paused' });
    now = 86399000;
    await assert.rejects(sender.submit('走'), { code: reason === 'expired' ? 'retry_expired' : reason });
    assert.equal(sender.refused, true);
    await sender.submit('走');
    assert.deepEqual(posts, ['id-1', 'id-2']);
  }
});

test('a snapshot of a different turn cannot end polling for this one', async () => {
  const poll = turnPoller(async () => ({ data: { turn: { id: 'other', status: 'committed' } } }), 'mine');
  assert.equal(await poll(), null);
});

test('renewal after a day depends on what is known about the id, not the interruption name', async () => {
  const refused = apiErr(503, 'world_paused');
  const local = (code) => Object.assign(new Error(code), { code });
  const afterWrite = [];
  for (const failure of [401, 403, 'network', 'timeout', 'deadline']) {
    const api = createApi({ logWarning: () => {}, sameSession: () => api.getSession(),
      fetchImpl: async (url, { method }) => {
        if (method === 'POST') return Response.json({}, { status: 202 });
        assert.ok(url.endsWith('/session'));
        if (failure === 'network') throw new TypeError('offline');
        if (failure === 'timeout') throw new DOMException('slow', 'TimeoutError');
        if (failure === 'deadline') return new Promise(() => {});
        return Response.json({ error: { code: failure === 401 ? 'unauthenticated' : 'not_member' } }, { status: failure });
      } });
    api.setView('v1');
    const post = (signal) => api.postTurn('id-1', '走', { signal });
    const err = await (failure === 'deadline' ? within(20, post) : post()).catch((e) => e);
    if (failure === 'timeout') assert.equal(err.name, 'TimeoutError');
    else if (failure === 'deadline') assert.equal(err.network, true);
    else if (failure === 'network') assert.equal(err.code, 'view_unchecked');
    else assert.deepEqual([err.status, err.code], [failure, failure === 401 ? 'unauthenticated' : 'not_member']);
    afterWrite.push(err);
  }
  // First outcome, then what interrupted the retry, then whether a new press can use a new id.
  for (const [first, interrupted, renew] of [
    ...afterWrite.map((err) => [refused, err, false]),
    [refused, apiErr(401, 'unauthenticated'), true], [refused, apiErr(403, 'not_member'), true],
    [refused, apiErr(409, 'view_changed'), true], [net(), apiErr(409, 'view_changed'), false],
    [refused, local('view_changed'), false], [refused, local('signed_out'), false],
    [refused, local('not_member'), false], [refused, new DOMException('gone', 'AbortError'), false],
    [refused, net(), false], [refused, apiErr(500, 'internal'), false], [refused, apiErr(200, 'view_unchecked'), false],
    [net(), apiErr(422, 'invalid_action'), true], [net(), apiErr(429, 'rate_limited'), true],
    [refused, 'expired', true], [net(), 'expired', false], [refused, 'preflight', true], [net(), 'preflight', false],
  ]) {
    let now = 0;
    const posts = [];
    const sender = createTurnSubmitter({ newId: ids(), maxAttempts: 1, now: () => now, sleep: noSleep,
      postTurn: async (id, action, { checkAge, beforeResend }) => {
        posts.push(id);
        if (posts.length === 1) throw first;
        if (posts.length === 2) {
          if (interrupted === 'expired') { now = 86400000; checkAge(); }
          if (interrupted === 'preflight') await beforeResend();
          throw interrupted;
        }
        return { status: 202, data: { turn: { id: 't_2' } } };
      } });
    await assert.rejects(sender.submit('走'));
    await assert.rejects(sender.submit('走', { beforeResend: async () => { throw net(); } }));
    now = 86400001;
    const why = [first.code, interrupted.code ?? interrupted, interrupted.name].join('/');
    assert.equal(sender.refused, renew, why);
    if (afterWrite.includes(interrupted)) {
      assert.equal(interrupted.writeReceived, true, why);
      assert.equal(sender.pending.uncertain, true, why);
    }
    if (renew) await sender.submit('走');
    else await assert.rejects(sender.submit('走'), { code: 'retry_expired' });
    assert.deepEqual(posts, renew ? ['id-1', 'id-1', 'id-2'] : ['id-1', 'id-1'], why);
  }
});
