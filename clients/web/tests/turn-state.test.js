import { test } from 'node:test';
import assert from 'node:assert/strict';
import { initialTurnState, turnReducer, visibleNarration, isActive, isTerminal, isWriting, Phase } from '../src/turn-state.js';
import { progressText } from '../src/strings.js';

const run = (events, s = initialTurnState()) => events.reduce(turnReducer, s);
const accepted = (over = {}) => ({ type: 'accepted', turn: { id: 't_1', seq: 13, status: 'queued', position: 2, ...over } });

test('the normal path: submit → queued → started → narration → committed', () => {
  let s = turnReducer(initialTurnState(), { type: 'submit', action: '看看四周' });
  assert.equal(s.phase, Phase.SUBMITTING);
  assert.equal(isActive(s.phase), true);
  s = turnReducer(s, accepted());
  assert.deepEqual([s.phase, s.turnId, s.seq, s.position], [Phase.QUEUED, 't_1', 13, 2]);
  s = turnReducer(s, { type: 'queued', data: { position: 1 } });
  assert.equal(s.position, 1);
  s = turnReducer(s, { type: 'started', data: {} });
  assert.equal(s.phase, Phase.RUNNING);
  s = turnReducer(s, { type: 'narration', data: { segment: 0, text: '老樂師' } });
  s = turnReducer(s, { type: 'narration', data: { segment: 1, text: '放下琴弓。' } });
  assert.equal(s.phase, Phase.NARRATING);
  assert.equal(visibleNarration(s), '老樂師放下琴弓。');
  s = turnReducer(s, { type: 'committed', data: { narration: '老樂師放下琴弓。', state: { state_version: 13 } } });
  assert.equal(s.phase, Phase.COMMITTED);
  assert.equal(isTerminal(s.phase), true);
  assert.equal(s.mismatch, false);
  assert.deepEqual(s.state, { state_version: 13 });
});

test('a replayed narration segment is not doubled; segments with gaps show only the contiguous prefix', () => {
  let s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' }]);
  s = turnReducer(s, { type: 'narration', data: { segment: 0, text: 'A' } });
  s = turnReducer(s, { type: 'narration', data: { segment: 0, text: 'A' } });
  s = turnReducer(s, { type: 'narration', data: { segment: 2, text: 'C' } });
  assert.equal(visibleNarration(s), 'A');
  s = turnReducer(s, { type: 'narration', data: { segment: 1, text: 'B' } });
  assert.equal(visibleNarration(s), 'ABC');
});

test('committed full text wins over streamed segments that do not add up', () => {
  const s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'narration', data: { segment: 0, text: 'X' } },
    { type: 'committed', data: { narration: 'XY', state: {} } }]);
  assert.equal(visibleNarration(s), 'XY');
  assert.equal(s.mismatch, true);
});

test('voided carries the error and no narration', () => {
  const s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' },
    { type: 'voided', data: { error: { code: 'rule_violation', message: '…' } } }]);
  assert.equal(s.phase, Phase.VOIDED);
  assert.equal(s.error.code, 'rule_violation');
  assert.equal(visibleNarration(s), '');
});

test('terminal states are sticky: late events and snapshots cannot reopen a finished turn', () => {
  const done = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'committed', data: { narration: 'N', state: {} } }]);
  for (const ev of [{ type: 'queued', data: { position: 3 } }, { type: 'started' },
    { type: 'narration', data: { segment: 5, text: 'Z' } }, { type: 'voided', data: { error: { code: 'x' } } },
    { type: 'snapshot', turn: { id: 't_1', status: 'running' } }]) {
    assert.equal(turnReducer(done, ev), done, ev.type);
  }
});

test('how long it waits is what the server said last, and nothing when it says nothing', () => {
  let s = run([{ type: 'submit', action: 'a' }, accepted({ starts_in: 40 })]);
  assert.deepEqual([s.position, s.startsIn], [2, 40]);
  s = turnReducer(s, { type: 'queued', data: { position: 1, starts_in: 20 } });
  assert.deepEqual([s.position, s.startsIn], [1, 20]);
  s = turnReducer(s, { type: 'queued', data: { position: 1, starts_late: true } });
  assert.deepEqual([s.startsIn, s.startsLate], [null, true]);
  for (const bad of [undefined, null, 0, -5, '20', 1.5]) assert.equal(turnReducer(s, { type: 'queued', data: { position: 1, starts_in: bad } }).startsIn, null);
});

test('a turn that waits for the provider says so while it runs, and is not one that writes slowly', () => {
  let s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' }, { type: 'slow', stage: 1 }, { type: 'held', data: { held: true } }]);
  assert.deepEqual([s.phase, s.held, s.slow, isWriting(s)], [Phase.RUNNING, true, 0, false]);
  assert.equal(progressText(s), '現在人多，正在排隊。');
  assert.equal(progressText({ ...s, connection: 'polling' }), '現在人多，正在排隊。');
  s = turnReducer(s, { type: 'held', data: { held: false } });
  assert.deepEqual([s.held, isWriting(s)], [false, true]);
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_1', status: 'running', held: true } });
  assert.equal(s.held, true);
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_1', status: 'running' } });
  assert.equal(s.held, false);
  assert.equal(turnReducer(run([{ type: 'submit', action: 'a' }, accepted()]), { type: 'held', data: { held: true } }).held, false);
});

test('never moves backwards: a stale queued after started is ignored', () => {
  const s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' }, { type: 'queued', data: { position: 4 } }]);
  assert.equal(s.phase, Phase.RUNNING);
});

test('submit is ignored while a turn is active, and allowed again after a terminal or failed one', () => {
  const active = run([{ type: 'submit', action: 'a' }, accepted()]);
  assert.equal(turnReducer(active, { type: 'submit', action: 'b' }), active);
  const failed = run([{ type: 'submit', action: 'a' }, { type: 'submit_failed', error: { code: 'network' } }]);
  assert.equal(failed.phase, Phase.FAILED);
  assert.equal(isActive(failed.phase), false);
  const again = turnReducer(failed, { type: 'submit', action: 'a' });
  assert.equal(again.phase, Phase.SUBMITTING);
  assert.equal(again.error, null);
});

test('retry updates the attempt number only while submitting', () => {
  let s = run([{ type: 'submit', action: 'a' }, { type: 'retry', attempt: 3 }]);
  assert.equal(s.attempt, 3);
  s = turnReducer(s, accepted());
  assert.equal(turnReducer(s, { type: 'retry', attempt: 4 }).attempt, 3);
});

test('a 200 resend that returns an already committed turn goes straight to committed', () => {
  const s = run([{ type: 'submit', action: 'a' },
    accepted({ status: 'committed', narration: 'Done.', state: { state_version: 2 }, position: undefined })]);
  assert.equal(s.phase, Phase.COMMITTED);
  assert.equal(visibleNarration(s), 'Done.');
});

test('attach follows an existing turn and snapshots fill it in (reload / active_turn)', () => {
  let s = turnReducer(initialTurnState(), { type: 'attach', turnId: 't_9' });
  assert.deepEqual([s.phase, s.turnId], [Phase.QUEUED, 't_9']);
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_9', seq: 4, status: 'running', action: '開門' } });
  assert.deepEqual([s.phase, s.action, s.seq], [Phase.RUNNING, '開門', 4]);
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_other', status: 'committed', narration: 'x' } });
  assert.equal(s.phase, Phase.RUNNING, 'a snapshot of another turn is ignored');
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_9', status: 'voided', error: { code: 'server_restarted' } } });
  assert.deepEqual([s.phase, s.error.code], [Phase.VOIDED, 'server_restarted']);
});

test('polling snapshots and streamed events reach the same terminal state', () => {
  const streamed = run([{ type: 'attach', turnId: 't_1' }, { type: 'started' },
    { type: 'narration', data: { segment: 0, text: 'Hi' } }, { type: 'committed', data: { narration: 'Hi', state: { v: 1 } } }]);
  const polled = run([{ type: 'attach', turnId: 't_1' },
    { type: 'snapshot', turn: { id: 't_1', status: 'committed', narration: 'Hi', state: { v: 1 } } }]);
  assert.equal(visibleNarration(streamed), visibleNarration(polled));
  assert.deepEqual(streamed.state, polled.state);
  assert.equal(streamed.phase, polled.phase);
});

test('malformed events are ignored', () => {
  const s = run([{ type: 'submit', action: 'a' }, accepted()]);
  assert.equal(turnReducer(s, { type: 'narration', data: { segment: -1, text: 'x' } }), s);
  assert.equal(turnReducer(s, { type: 'narration', data: { segment: 0 } }), s);
  assert.equal(turnReducer(s, { type: 'whatever' }), s);
});

test('connection mode is tracked; reset clears everything', () => {
  let s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'connection', mode: 'polling' }]);
  assert.equal(s.connection, 'polling');
  s = turnReducer(s, { type: 'reset' });
  assert.deepEqual(s, initialTurnState());
});

test('suggestions come with the commit, from the committed event or a snapshot, cleaned', () => {
  let s = turnReducer(initialTurnState(), { type: 'submit', action: 'a' });
  s = turnReducer(s, { type: 'accepted', turn: { id: 't_1', status: 'queued', position: 0 } });
  assert.deepEqual(s.suggestions, []);
  s = turnReducer(s, { type: 'committed', data: { narration: 'N', state: {}, suggestions: ['看看四周', '', '看看四周', '問路'] } });
  assert.deepEqual(s.suggestions, ['看看四周', '問路']);
  s = turnReducer(s, { type: 'submit', action: 'b' });
  assert.deepEqual(s.suggestions, [], 'a new turn starts without suggestions');
  s = turnReducer(s, { type: 'accepted', turn: { id: 't_2', status: 'queued' } });
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_2', status: 'committed', narration: 'M', state: {}, suggestions: ['離開'] } });
  assert.deepEqual(s.suggestions, ['離開']);
  const old = turnReducer(turnReducer(turnReducer(initialTurnState(), { type: 'submit', action: 'c' }),
    { type: 'accepted', turn: { id: 't_3', status: 'queued' } }), { type: 'committed', data: { narration: 'x', state: {} } });
  assert.deepEqual(old.suggestions, [], 'a server without suggestions');
});

test('commit_unknown: the turn stays running (never shown as done) until the server decides', () => {
  let s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started', data: {} }]);
  s = turnReducer(s, { type: 'commit_unknown', data: { code: 'commit_unknown', message: '提交狀態未知' } });
  assert.equal(s.phase, Phase.RUNNING);
  assert.equal(isActive(s.phase), true);
  assert.deepEqual(s.commitUnknown, { code: 'commit_unknown', message: '提交狀態未知' });
  // a stale queued event or a running snapshot does not clear it
  s = turnReducer(s, { type: 'queued', data: { position: 0 } });
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_1', status: 'running' } });
  assert.equal(s.phase, Phase.RUNNING);
  assert.ok(s.commitUnknown);
  const committed = turnReducer(s, { type: 'committed', data: { narration: 'N', state: null, suggestions: ['再看看'] } });
  assert.equal(committed.phase, Phase.COMMITTED);
  assert.equal(committed.commitUnknown, null);
  const voided = turnReducer(s, { type: 'voided', data: { error: { code: 'internal', message: 'x' } } });
  assert.equal(voided.phase, Phase.VOIDED);
  assert.equal(voided.commitUnknown, null);
  assert.equal(voided.error.code, 'internal');
});

test('commit_unknown from a snapshot (polling, or a page loaded while the world is opened again)', () => {
  let s = run([{ type: 'attach', turnId: 't_9' }]);
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_9', seq: 4, status: 'running', action: '看',
    commit_unknown: { code: 'commit_unknown', message: 'm' } } });
  assert.equal(s.phase, Phase.RUNNING);
  assert.equal(s.commitUnknown.code, 'commit_unknown');
  assert.equal(s.action, '看');
  s = turnReducer(s, { type: 'snapshot', turn: { id: 't_9', seq: 4, status: 'voided', error: { code: 'internal' } } });
  assert.equal(s.phase, Phase.VOIDED);
  assert.equal(s.commitUnknown, null);
  // an event after the end changes nothing
  assert.equal(turnReducer(s, { type: 'commit_unknown', data: {} }), s);
});

test('an automatic resend remembers why (server busy or a world opened again, a busy zone)', () => {
  let s = turnReducer(initialTurnState(), { type: 'submit', action: 'a' });
  s = turnReducer(s, { type: 'retry', attempt: 2, code: 'server_busy', retryAfter: 5 });
  assert.deepEqual([s.attempt, s.retryCode, s.retryAfter], [2, 'server_busy', 5]);
  s = turnReducer(s, accepted());
  assert.equal(s.phase, Phase.QUEUED);
});

test('a corrected event puts a voided turn back to running and its narration is shown on commit', () => {
  let s = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' },
    { type: 'voided', data: { error: { code: 'internal', message: 'x' } } }]);
  assert.equal(s.phase, Phase.VOIDED);
  s = turnReducer(s, { type: 'corrected', data: { code: 'corrected', message: '先前作廢，現在已提交。' } });
  assert.equal(s.phase, Phase.RUNNING);
  assert.equal(s.error, null);
  assert.deepEqual(s.corrected, { code: 'corrected', message: '先前作廢，現在已提交。' });
  assert.equal(isActive(s.phase), true, 'while the narration streams the turn is being received');
  s = turnReducer(s, { type: 'narration', data: { segment: 0, text: '你走進' } });
  s = turnReducer(s, { type: 'narration', data: { segment: 1, text: '鐘樓。' } });
  s = turnReducer(s, { type: 'committed', data: { narration: '你走進鐘樓。', state: { state_version: 5 }, suggestions: [] } });
  assert.equal(s.phase, Phase.COMMITTED);
  assert.equal(visibleNarration(s), '你走進鐘樓。');
  assert.ok(s.corrected);
});

test('a committed snapshot with corrected replaces a voided turn; one without corrected does not', () => {
  const voided = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' },
    { type: 'voided', data: { error: { code: 'internal' } } }]);
  const plain = turnReducer(voided, { type: 'snapshot', turn: { id: 't_1', status: 'committed', narration: 'N', state: {} } });
  assert.equal(plain, voided, 'voided is final unless the server says corrected');
  const fixed = turnReducer(voided, { type: 'snapshot', turn: { id: 't_1', status: 'committed', narration: 'N', state: { v: 2 },
    corrected: { code: 'corrected', message: 'm' } } });
  assert.equal(fixed.phase, Phase.COMMITTED);
  assert.equal(visibleNarration(fixed), 'N');
  assert.deepEqual(fixed.corrected, { code: 'corrected', message: 'm' });
  assert.equal(fixed.error, null);
  // committed stays final
  assert.equal(turnReducer(fixed, { type: 'corrected', data: { code: 'corrected' } }), fixed);
  assert.equal(turnReducer(fixed, { type: 'voided', data: { error: { code: 'internal' } } }), fixed);
});

test('corrected on a running turn is remembered and survives the commit', () => {
  let s = run([{ type: 'attach', turnId: 't_9' }, { type: 'snapshot', turn: { id: 't_9', status: 'running', action: '看' } }]);
  s = turnReducer(s, { type: 'corrected', data: { code: 'corrected', message: 'm' } });
  assert.deepEqual(s.corrected, { code: 'corrected', message: 'm' });
  s = turnReducer(s, { type: 'committed', data: { narration: '看完了', state: null, suggestions: [] } });
  assert.equal(s.phase, Phase.COMMITTED);
  assert.deepEqual(s.corrected, { code: 'corrected', message: 'm' });
  // a fresh turn starts without it
  s = turnReducer(s, { type: 'submit', action: 'b' });
  assert.equal(s.corrected, null);
});

test('a step that does not count yet is said with the commit, from the event or a snapshot, and of that turn alone', () => {
  const said = { code: 'step_unconfirmed', message: 'm' };
  const begun = run([{ type: 'submit', action: 'a' }, accepted(), { type: 'started' }]);
  const done = turnReducer(begun, { type: 'committed', data: { narration: 'N', state: {}, suggestions: [], unconfirmed: said } });
  assert.equal(done.unconfirmed, true);
  assert.equal(turnReducer(begun, { type: 'snapshot', turn: { id: begun.turnId, status: 'committed', narration: 'N', state: {}, unconfirmed: said } }).unconfirmed, true);
  assert.equal(turnReducer(begun, { type: 'committed', data: { narration: 'N', state: {} } }).unconfirmed, false);
  assert.equal(turnReducer(done, { type: 'submit', action: 'b' }).unconfirmed, false);
});

test('passages come with the commit, from the committed event, the answer to a send or a snapshot; null when not said', () => {
  const passages = [{ kind: 'line', name: '守門人', text: '門還開著。' }];
  const data = { status: 'committed', narration: '守門人：「門還開著。」', state: {}, suggestions: [] };
  const sent = run([{ type: 'submit', action: 'a' }]);
  for (const [more, expected] of [[{ passages }, passages], [{ passages: null }, null], [{}, null]]) {
    const turn = { id: 't_1', ...data, ...more };
    for (const [name, events] of [['event', [accepted(), { type: 'committed', data: { ...data, ...more } }]], ['answer', [{ type: 'accepted', turn }]],
      ['snapshot', [accepted(), { type: 'snapshot', turn }]]]) {
      const s = run(events, sent);
      assert.deepEqual([s.phase, s.passages], [Phase.COMMITTED, expected], name);
    }
  }
  assert.equal(sent.passages, null);
});

test('it takes long: only while it is written, and never back', () => {
  const long = (stage) => ({ type: 'slow', stage });
  let s = run([{ type: 'submit', action: '看看四周' }, long(1), accepted(), long(1)]);
  assert.equal(s.slow, 0);
  s = run([{ type: 'started' }, long(1)], s); assert.equal(s.slow, 1);
  s = turnReducer(s, long(2)); assert.equal(turnReducer(s, long(1)), s);
  const voided = { type: 'voided', data: { error: { code: 'cancelled' } } };
  assert.equal(turnReducer(turnReducer(s, voided), { type: 'submit', action: '再看' }).slow, 0);
});

test('the first piece of the answer, or word that nobody knows the turn: it is not written any more', () => {
  const s = run([{ type: 'submit', action: '看看四周' }, accepted(), { type: 'started' }, { type: 'slow', stage: 1 }]);
  assert.deepEqual([isWriting(s), s.slow], [true, 1]);
  const told = turnReducer(s, { type: 'narration', data: { segment: 0, text: '風' } });
  assert.deepEqual([isWriting(told), told.slow, turnReducer(told, { type: 'slow', stage: 2 }).slow], [false, 0, 0]);
  const lost = turnReducer(s, { type: 'lost' });
  assert.deepEqual([isWriting(lost), lost.slow, turnReducer(lost, { type: 'slow', stage: 2 }).slow], [false, 0, 0]);
});
