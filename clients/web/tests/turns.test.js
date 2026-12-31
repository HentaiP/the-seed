import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError } from '../src/api.js';
import { initialTurnState, turnReducer, visibleNarration } from '../src/turn-state.js';
import { LAST_TURN } from './play-api.js';
import { SLOW_MS, createSlowWatch, busyReason, whyAgain, followStream, sseStream, turnPoller, isRetryable, backoffDelay, readPatiently,
  typedEvent, nextTurnsPage, TURN_EVENTS, SUPPORT_EVENTS, SUPPORT_TERMINAL } from '../src/turns.js';

const noSleep = () => Promise.resolve();
const net = () => new ApiError({ network: true });
const apiErr = (status, code, extra = {}) => new ApiError({ status, code, ...extra });

test('isRetryable and backoffDelay', () => {
  assert.equal(isRetryable(net()), true);
  assert.equal(isRetryable(apiErr(500, 'internal')), true);
  assert.equal(isRetryable(apiErr(503, 'server_busy')), true);
  assert.equal(isRetryable(apiErr(503, 'support_unavailable')), false);
  assert.equal(isRetryable(new TypeError('x')), false);
  assert.deepEqual([1, 2, 3, 4, 5].map((a) => backoffDelay(a)), [1000, 2000, 4000, 8000, 8000]);
  assert.equal(backoffDelay(1, 30), 30000);
});

test('readPatiently: temporary failures and limits are asked again, a final answer is thrown', async () => {
  const waits = [];
  const answers = [net(), apiErr(429, 'rate_limited', { retryAfter: 9 }), apiErr(500, 'internal'), 'x'];
  const ask = async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; };
  assert.equal(await readPatiently(ask, async (ms) => { waits.push(ms); }), 'x');
  assert.deepEqual(waits, [1000, 9000, 4000]);
  await assert.rejects(readPatiently(async () => { throw apiErr(404, 'turn_not_found'); }, noSleep), { status: 404 });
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

test('what is said of a turn without an id of its own is told each time, and never makes the stream forget where it is', async () => {
  const seen = [], asked = [];
  const streams = [{ events: [ev('started', 1001, {}), ev('held', 1001, { held: true }), ev('held', 1001, { held: false }), ev('held', 1001, { held: true })], throws: net() },
    { events: [ev('started', 1001, {}), ev('committed', 1003, { narration: 'N' })] }];
  await followStream({ stream: async ({ lastEventId, onEvent }) => { asked.push(lastEventId); const s = streams.shift(); s.events.forEach(onEvent); if (s.throws) throw s.throws; },
    poll: async () => [], sleep: async () => {}, onEvent: (e) => seen.push([e.type, e.data.held]) });
  assert.deepEqual(asked, [null, 1001]);
  assert.deepEqual(seen.map(([type, held]) => (held === undefined ? type : `${type} ${held}`)), ['started', 'held true', 'held false', 'held true', 'committed']);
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

test('why it is sent again: the reason a busy server gives, when it is one we know; never from its words', () => {
  for (const reason of ['last_turn', 'full', 'maintenance']) assert.equal(whyAgain(apiErr(503, 'server_busy', { details: { reason } })), reason);
  const [, , { message }] = LAST_TURN;
  for (const more of [{}, { message }, { details: { reason: 'new_one' } }, { details: { reason: ['full'] } }]) assert.equal(whyAgain(apiErr(503, 'server_busy', more)), 'server_busy');
  for (const [s, c] of [[503, 'zone_busy'], [500, 'server_busy'], [422, 'invalid_name']]) assert.equal(busyReason(apiErr(s, c, { details: { reason: 'full' } })), null);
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

test('a stream that nobody answers is given up sooner than one that falls silent, and the turn is read before the next try', async () => {
  const reads = []; let opened = 0;
  const stream = sseStream((o) => { opened += 1; return new Promise((_, no) => { o.signal.addEventListener('abort', () => no(o.signal.reason)); }); }, { idleMs: 1e6, openMs: 5 });
  const end = await followStream({ stream, onEvent: () => {}, sleep: noSleep, poll: async () => { reads.push(opened); return reads.length < 2 ? null : { type: 'snapshot', turn: { id: 't', status: 'committed' }, terminal: true }; } });
  assert.deepEqual([reads, end.turn.status], [[1, 2], 'committed']);
});

test('a connection that is only told again how it is now and falls: less and less often, and then it is asked instead', async () => {
  let opened = 0; const waits = [], modes = [];
  const end = await followStream({ stream: async ({ onEvent }) => { opened += 1; if (opened === 1) onEvent(ev('started', 1001, {})); onEvent(ev('held', 1001, { held: false })); throw net(); },
    poll: async () => ({ type: 'snapshot', turn: { id: 't', status: 'committed' }, terminal: true }), onEvent() {}, onConnection: (m) => modes.push(m), sleep: async (ms) => { waits.push(ms); } });
  assert.deepEqual([opened, waits], [6, [500, 1000, 2000, 4000, 8000]]);
  assert.ok(end.terminal); assert.equal(modes.at(-1), 'idle');
});

test('one event before each dropped stream does not postpone polling forever', async () => {
  const opened = [];
  const stream = scripted([1, 2, 3, 4].map((id) => ({ events: [ev('queued', id, { position: 1 })], throws: net() })), opened);
  await followStream({ stream, maxReconnects: 2, sleep: noSleep, onEvent: () => {},
    poll: async () => ({ type: 'snapshot', terminal: true, turn: { status: 'committed' } }) });
  assert.deepEqual(opened, [null, 1, 2]);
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

test('a snapshot of a different turn cannot end polling for this one', async () => {
  const poll = turnPoller(async () => ({ data: { turn: { id: 'other', status: 'committed' } } }), 'mine');
  assert.equal(await poll(), null);
});
