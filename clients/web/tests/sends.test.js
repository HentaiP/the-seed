// What becomes of one sentence (sends.js), rule by rule. Everything that can happen at every moment: moments.test.js.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError, createApi, within } from '../src/api.js';
import { KEEPS_MS, LIMIT_MS, Reach, createSends } from '../src/sends.js';
import { sleep } from '../src/util.js';

const noSleep = () => Promise.resolve();
const ids = () => { let n = 0; return () => `id-${++n}`; };
const net = () => new ApiError({ network: true });
const apiErr = (status, code, extra = {}) => new ApiError({ status, code, ...extra });

/** A turn voided for no reason of its words, and the same once it turned out to stand. */
const VOID = (id, action) => ({ id, action, status: 'voided', error: { code: 'internal' } });
const STANDS = (id) => ({ id, status: 'committed', corrected: { code: 'corrected' } });

/** A press and its send in one. `postTurn` says when it goes by itself (`how`) if it takes that. */
function submitter({ postTurn, onRetry, find, getTurn = async () => null, signal = null, ...more }) {
  const sends = createSends({ patient: false, ...more }); let last = null;
  const post = (s) => async (how) => {
    if (postTurn.length > 2) return postTurn(s.id, s.action, how);
    how.leaving();
    try { return await postTurn(s.id, s.action); } catch (err) { how.heard(err); throw err; }
  };
  return { ...sends, stop: () => !sends.cancel(last.action),
    get pending() { return last && sends.has(last.action) ? { clientTurnId: last.id, action: last.action, uncertain: sends.uncertain(last.action) } : null; },
    async submit(action, { beforeResend = null } = {}) {
      const s = last = sends.press(action);
      const { headers, ...r } = await sends.run(s, { signal, post: post(s), place: beforeResend, getTurn, find, onRetry });
      return { ...r, clientTurnId: s.id };
    } };
}
test('no automatic or manual repeat of an uncertain id past the server window without a matching turn', async () => {
  for (const elapsed of [86399000, 86400000, 86401000]) {
    let now = 0, posts = 0;
    const sender = submitter({ newId: ids(), now: () => now, sleep: async () => { now += elapsed; },
      postTurn: async () => { if (++posts === 1) throw net(); return { status: 200, data: { turn: { id: 't_1' } } }; } });
    await assert.rejects(sender.submit('A'), { code: 'late' });
    await assert.rejects(sender.submit('A'), { code: 'aged' });
    assert.equal(posts, 1);
  }
});

test('an expired explicit refusal gets a new id only on a manual send', async () => {
  for (const code of ['world_paused', 'zone_busy']) {
    let now = 0;
    const posts = [];
    const sends = submitter({ newId: ids(), now: () => now, sleep: async () => { now += 86400000; },
      postTurn: async (id) => {
        posts.push(id);
        if (posts.length === 1) throw apiErr(503, code);
        return { status: 202, data: { turn: { id: 't_1' } } };
      } });
    await assert.rejects(sends.submit('走'), { code: code === 'world_paused' ? code : 'late' });
    assert.deepEqual(posts, ['id-1']);
    now += 86400001;
    assert.equal((await sends.submit('走')).kind, 'accepted');
    assert.deepEqual(posts, ['id-1', 'id-2']);
  }
});

test('a refused id stays refused if the next press stops before acceptance', async () => {
  for (const reason of ['expired', 'view_changed']) {
    let now = 0;
    const posts = [];
    const sender = submitter({ now: () => now, newId: ids(), sleep: noSleep,
      postTurn: async (id, action, { leaving }) => {
        if (posts.length && now <= KEEPS_MS && reason === 'expired') now += 2000;
        leaving();
        if (!posts.length) { posts.push(id); throw apiErr(503, 'world_paused'); }
        if (now < KEEPS_MS) {
          now += 2000;
          throw apiErr(409, 'view_changed');
        }
        posts.push(id);
        return { status: 202, data: { turn: { id: 't' } } };
      } });
    await assert.rejects(sender.submit('走'), { code: 'world_paused' });
    now = KEEPS_MS - 1000;
    await assert.rejects(sender.submit('走'), { code: reason === 'expired' ? 'late' : reason });
    assert.equal(sender.all()[0].reach === Reach.NOT_THERE, true);
    await sender.submit('走');
    assert.deepEqual(posts, ['id-1', 'id-2']);
  }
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
    [net(), apiErr(422, 'invalid_action'), false], [net(), apiErr(429, 'rate_limited'), true],
    [refused, 'expired', true], [net(), 'expired', false], [refused, 'preflight', true], [net(), 'preflight', false],
  ]) {
    let now = 0;
    const posts = [];
    const sender = submitter({ newId: ids(), maxAttempts: 1, now: () => now, sleep: noSleep,
      postTurn: async (id, action, { leaving }) => {
        if (posts.length === 1 && id === 'id-1') {
          if (interrupted === 'expired') now = 86400000;
          if (interrupted === 'preflight') throw net();
        }
        leaving();
        posts.push(id);
        if (posts.length === 1) throw first;
        if (posts.length === 2 && id === 'id-1') throw interrupted;
        return { status: 202, data: { turn: { id: 't_2' } } };
      } });
    await assert.rejects(sender.submit('走'));
    await assert.rejects(sender.submit('走'));
    now = 86400001;
    const why = [first.code, interrupted.code ?? interrupted, interrupted.name].join('/');
    assert.equal(sender.all()[0].reach === Reach.NOT_THERE, renew, why);
    if (afterWrite.includes(interrupted)) {
      assert.equal(interrupted.writeReceived, true, why);
      assert.equal(sender.pending.uncertain, true, why);
    }
    if (renew) await sender.submit('走');
    else await assert.rejects(sender.submit('走'), { code: 'aged' });
    const expected = ['id-1'];
    if (!['expired', 'preflight'].includes(interrupted)) expected.push('id-1');
    if (renew) expected.push('id-2');
    assert.deepEqual(posts, expected, why);
  }
});

const support = ({ postSupport, ...more }) => submitter({ postTurn: postSupport, ...more, pick: (res) => res?.data?.message, inProgress: { code: 'message_in_progress', key: 'message_id' } });

test('a lost answer is resent with the same client_turn_id and the same action', async () => {
  const calls = [];
  const answers = [net(), net(), { status: 200, data: { turn: { id: 't_1', status: 'queued', position: 0 } } }];
  const retries = [];
  const s = submitter({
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
  const s = submitter({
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
  const s = submitter({
    postTurn: async (id, action) => { calls.push([id, action]); throw apiErr(422, 'invalid_action'); },
    newId: ids(), sleep: noSleep,
  });
  await assert.rejects(s.submit('A'));
  await assert.rejects(s.submit('A2'));
  assert.deepEqual(calls, [['id-1', 'A'], ['id-2', 'A2']], 'a definitive 422 is not retried automatically');
});

test('turn_in_progress points at the existing turn; idempotency_conflict and turn_gone forget the id', async () => {
  const s = submitter({
    postTurn: async () => { throw apiErr(409, 'turn_in_progress', { details: { turn_id: 't_old' } }); },
    newId: ids(), sleep: noSleep,
  });
  assert.deepEqual(await s.submit('A'), { kind: 'in_progress', turnId: 't_old', clientTurnId: 'id-1' });

  for (const code of ['idempotency_conflict', 'turn_gone']) {
    const c = submitter({ postTurn: async () => { throw apiErr(409, code); }, newId: ids(), sleep: noSleep });
    await assert.rejects(c.submit('A'), (e) => e.code === code);
    assert.equal(c.pending, null);
  }
});

test('busy servers are retried and Retry-After is respected; rate limits and pauses are not retried', async () => {
  const waits = [];
  let n = 0;
  const s = submitter({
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
    const x = submitter({ postTurn: async () => { count += 1; throw err; }, newId: ids(), sleep: noSleep });
    await assert.rejects(x.submit('A'), (e) => e === err);
    assert.equal(count, 1, err.code);
  }
});

test('a 2xx without a turn object is treated as a lost answer', async () => {
  let n = 0;
  const s = submitter({
    postTurn: async () => { n += 1; return n === 1 ? { status: 202, data: {} } : { status: 200, data: { turn: { id: 't', status: 'queued' } } }; },
    newId: ids(), sleep: noSleep,
  });
  const r = await s.submit('A');
  assert.equal(n, 2);
  assert.equal(r.turn.id, 't');
});

test('the support sender uses message objects', async () => {
  const s = support({ postSupport: async (id, text) => ({ status: 202, data: { message: { id: `m_${id}`, status: 'pending', text } } }),
    newId: ids(), sleep: noSleep });
  const r = await s.submit('hi');
  assert.equal(r.turn.id, 'm_id-1');
});

test('sends: a send without an answer keeps its id while other words are sent; settled, the same words are a new turn', async () => {
  const calls = [];
  const turns = new Map();                                      // the server: one turn per id
  let lost = true;
  const sends = submitter({ newId: ids(), sleep: noSleep, maxAttempts: 2, postTurn: async (id, action) => {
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
  assert.deepEqual([undefined, 'id-9'].map((id) => sends.learn({ id: 't_x', client_turn_id: id }).said), [null, null], 'nothing is claimed without its id');
  assert.equal(sends.learn({ id: 't_9', status: 'committed', client_turn_id: 'id-4' }).said.action, 'C');                       // its turn was found, by the id
  assert.equal(sends.has('C'), false);
  assert.equal((await sends.submit('C')).reused, false);
  assert.deepEqual(calls.map(([id]) => id), ['id-1', 'id-1', 'id-2', 'id-1', 'id-3', 'id-4', 'id-4', 'id-5']);
});

test('uncertain: until the server answers for the id itself; an answer without a turn keeps the id', async () => {
  const cases = [[[net(), net()], true], [[net(), apiErr(429, 'rate_limited')], false], [[net(), apiErr(503, 'world_paused')], false],
    [[apiErr(503, 'zone_busy'), apiErr(503, 'zone_busy')], false], [[apiErr(500, 'internal'), apiErr(401, 'unauthenticated')], true],
    [[net(), apiErr(403, 'csrf_failed')], true], [[{ status: 202, data: {} }, { status: 202, data: {} }], true]];
  for (const [answers, uncertain] of cases) {
    const s = submitter({ newId: ids(), sleep: noSleep, maxAttempts: 2,
      postTurn: async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; } });
    await assert.rejects(s.submit('A'));
    assert.equal(s.pending.uncertain, uncertain);
    assert.equal(s.pending.clientTurnId, 'id-1');
  }
});

test('before every repeat, never before the first send: what beforeResend throws ends it; unreachable, it waits', async () => {
  const log = [];
  const s = submitter({ newId: ids(), sleep: async () => { log.push('wait'); }, postTurn: async () => { log.push('post'); throw apiErr(503, 'zone_busy'); } });
  const checks = [net(), null, apiErr(0, 'zone_changed')];
  await assert.rejects(s.submit('A', { beforeResend: async () => { log.push('check'); const c = checks.shift(); if (c) throw c; } }), { code: 'zone_changed' });
  assert.deepEqual(log, ['post', 'wait', 'check', 'wait', 'check', 'post', 'wait', 'check']);
  assert.equal(s.pending.clientTurnId, 'id-1');
});

test('sends: a wait before sending again ends with the page, and nothing is sent after it', async () => {
  const page = new AbortController();
  let posts = 0;
  const sends = submitter({ newId: ids(), sleep, signal: page.signal, postTurn: async () => { posts += 1; throw net(); } });
  const sending = sends.submit('A');
  await new Promise((r) => setTimeout(r, 10));
  page.abort();
  await assert.rejects(sending, (e) => e.name === 'AbortError');
  assert.equal(posts, 1);
});

test('support: 409 message_in_progress points at the message still waiting for its reply', async () => {
  const calls = [];
  const s = support({
    postSupport: async (id, text) => {
      calls.push([id, text]);
      throw apiErr(409, 'message_in_progress', { details: { message_id: 'm_waiting' } });
    },
    newId: ids(), sleep: noSleep,
  });
  const r = await s.submit('還在嗎？');
  assert.deepEqual(r, { kind: 'in_progress', turnId: 'm_waiting', clientTurnId: 'id-1' });
  assert.equal(calls.length, 1, 'not retried');
  assert.equal(s.pending.uncertain, false);
  // without details it is an ordinary error
  const bare = support({ postSupport: async () => { throw apiErr(409, 'message_in_progress'); },
    newId: ids(), sleep: noSleep });
  await assert.rejects(bare.submit('x'), (e) => e.code === 'message_in_progress');
});

test('refused for now, it is sent again until two minutes went by; without an answer, or for who is not patient, only so often', async () => {
  const run = async (err, { took = 0, ...more } = {}) => {
    const waits = []; let at = 0;
    const s = submitter({ newId: ids(), now: () => at, sleep: async (ms) => { waits.push(ms); at += ms; }, postTurn: async () => { at += took; throw err; }, ...more });
    await assert.rejects(s.submit('A'), (e) => e === err);
    return [waits.length, at];
  };
  const busy = apiErr(503, 'server_busy', { retryAfter: 5 });
  const [many, at] = await run(busy, { patient: true });
  assert.ok(many > 12 && at > 110000 && at <= LIMIT_MS, `${many} ${at}`);
  const [fewer, until] = await run(busy, { patient: true, took: 15000 });      // what each send takes counts as well
  assert.ok(fewer < 7 && until <= LIMIT_MS + 15000, `${fewer} ${until}`);
  assert.equal((await run(net(), { patient: true }))[0], 4);
  assert.equal((await run(busy))[0], 4);
});

test('the page was asleep between two sends: past the time nothing more is sent, not even the first repeat, whichever way the clock went', async () => {
  for (const [slept, sent] of [[90000, 2], [180000, 1], [-180000, 1]]) {
    let at = 0; let n = 0;
    const s = submitter({ newId: ids(), now: () => at, patient: true, sleep: async () => { at += slept; }, postTurn: async () => { n += 1; if (n === 1) throw apiErr(503, 'server_busy'); return { status: 202, data: { turn: { id: 't' } } }; } });
    if (sent === 2) await s.submit('A'); else await assert.rejects(s.submit('A'), (e) => e.code === 'late');
    assert.equal(n, sent, String(slept)); assert.equal(s.pending?.uncertain ?? null, sent === 2 ? null : false);
  }
});

test('longer ago than the server compares ids: it is looked for first, never sent under the old id; not found, the player is told and decides', async () => {
  for (const [ago, seen] of [[KEEPS_MS - 1000, 'nothing'], [KEEPS_MS + 1000, 'there'], [KEEPS_MS + 1000, 'nothing'], [KEEPS_MS + 1000, 'no answer'], [-KEEPS_MS - 1000, 'nothing']]) {
    let at = 0; let lost = true; const calls = []; const looks = [];
    const s = submitter({ newId: ids(), now: () => at, sleep: noSleep, maxAttempts: 1,
      find: async () => { looks.push(at); if (seen === 'no answer' && looks.length === 1) throw net(); if (seen === 'there') s.learn({ id: 't_1', client_turn_id: 'id-1', action: 'A', status: 'committed' }); },
      postTurn: async (id) => { calls.push(id); if (lost) throw net(); return { status: 202, data: { turn: { id: 't_9', status: 'queued' } } }; } });
    await assert.rejects(s.submit('A')); assert.equal(s.pending.uncertain, true);
    at = ago; lost = false; const what = `${ago} ${seen}`;
    if (Math.abs(ago) < KEEPS_MS) { await assert.rejects(s.submit('A'), { code: 'checking' }); assert.deepEqual([calls, looks], [['id-1'], [at]], what); continue; }
    if (seen === 'there') { assert.equal((await s.submit('A')).turn.id, 't_1'); assert.deepEqual(calls, ['id-1'], what); continue; }
    if (seen === 'no answer') { await assert.rejects(s.submit('A'), (e) => e.network); assert.equal(s.pending.uncertain, true, what); }        // (it could not be looked for: asked again at the next press)
    await assert.rejects(s.submit('A'), (e) => e.code === 'aged', what);
    assert.deepEqual(calls, ['id-1'], what);
    assert.ok(s.pending.uncertain);
    await assert.rejects(s.submit('A'), { code: 'aged' });
    assert.deepEqual(calls, ['id-1']);
  }
  // Of the page before: since when is kept with it
  const s = submitter({ newId: ids(), now: () => KEEPS_MS + 5000, sleep: noSleep, find: async () => {}, postTurn: async () => assert.fail('sent') });
  s.adopt({ action: 'A', id: 'k', since: 1000 }); await assert.rejects(s.submit('A'), (e) => e.code === 'aged');
  for (const since of [undefined, null]) { s.adopt({ action: 'B', id: 'k', since }); await assert.rejects(s.submit('B'), (e) => e.code === 'aged'); }     // (kept by a version that did not say since when)
});

test('asked in the moment before it goes: stopped, too late, or not wanted by who sends it, after all that was waited for', async () => {
  for (const how of ['stop', 'late', 'known']) {
    let at = 0; let gone = 0; let waiting; const there = new Promise((r) => { waiting = r; }); let go;
    const api = createApi({ fetchImpl: async () => { gone += 1; return new Response('{}', { status: 500 }); }, beforeWrite: () => { waiting(); return new Promise((r) => { go = r; }); } });
    const s = submitter({ newId: ids(), now: () => at, sleep: noSleep, getTurn: async () => ({ id: 't_0', status: 'voided' }), postTurn: (id, action, more) => api.postTurn(id, action, more) });
    s.learn(VOID('t_0', 'A')); const sent = s.submit('A'); await there;
    if (how === 'stop') s.stop(); else if (how === 'late') at = LIMIT_MS + 1; else s.learn(STANDS('t_0'));
    go(); await assert.rejects(sent, (e) => e.code === { stop: 'stopped', late: 'late', known: 'known' }[how]);
    assert.equal(gone, 0, how);
  }
});

test('stopped between two sends: at once, and nothing more is sent; its id is still that of the same words', async () => {
  const asked = [];
  let answer = () => { throw apiErr(503, 'server_busy'); };
  let napping;
  const nap = new Promise((r) => { napping = r; });
  const s = submitter({ newId: ids(), sleep: () => { napping(); return new Promise(() => {}); }, postTurn: async (id) => { asked.push(id); return answer(); } });
  const sent = s.submit('A'); await nap;
  assert.equal(s.stop(), true);
  await assert.rejects(sent, (e) => e.code === 'stopped');
  assert.deepEqual([asked.length, s.pending.uncertain], [1, false]);
  answer = () => ({ status: 202, data: { turn: { id: 't' } } });
  assert.equal((await s.submit('A')).wanted, true); assert.deepEqual(asked, ['id-1', 'id-1']);
});

test('stopped while a send is on its way: refused, that is the end; without an answer nobody knows; taken, there is a turn to cancel', async () => {
  for (const [answer, code, uncertain] of [[apiErr(503, 'server_busy'), 'stopped', false], [net(), 'stopped', true], [apiErr(422, 'invalid_action'), 'invalid_action', false], [{ status: 202, data: { turn: { id: 't' } } }, null]]) {
    let go; let n = 0;
    const s = submitter({ newId: ids(), sleep: async () => assert.fail('nothing is waited for any more'), postTurn: () => { n += 1; return new Promise((yes, no) => { go = () => (answer instanceof Error ? no(answer) : yes(answer)); }); } });
    const sent = s.submit('A'); await new Promise(setImmediate);      // (before that it does not go at all)
    assert.equal(s.stop(), false); go();
    if (code === null) assert.equal((await sent).wanted, false);
    else { await assert.rejects(sent, (e) => e.code === code); assert.equal(s.pending.uncertain, uncertain); }
    assert.equal(n, 1);
  }
});

test('stopped while the player is looked at before a repeat: it is not sent again', async () => {
  let n = 0;
  const s = submitter({ newId: ids(), sleep: noSleep, postTurn: async () => { n += 1; throw net(); } });
  await assert.rejects(s.submit('A', { beforeResend: async () => { s.stop(); } }), (e) => e.code === 'stopped');
  assert.equal(n, 1);
});

test('an answer to a send that was given up comes while the same words are on their way again: it says nothing of these', async () => {
  for (const [late, mine, uncertain] of [[apiErr(503, 'zone_busy'), net(), true], [net(), apiErr(503, 'zone_busy'), false]]) {
    const out = []; const s = submitter({ newId: ids(), sleep: noSleep, maxAttempts: 1, sendMs: 500, postTurn: () => new Promise((yes, no) => { out.push((x) => (x instanceof Error ? no(x) : yes(x))); }) });
    const turns = (n) => new Promise((r) => { setTimeout(r, n); });
    const real = globalThis.setTimeout; globalThis.setTimeout = (fn, ms, ...a) => real(fn, ms === 3000 ? 0 : ms, ...a);
    const first = s.submit('A'); await turns(1); s.stop(); await assert.rejects(first, { code: 'stopped' }); globalThis.setTimeout = real;
    assert.equal(s.uncertain('A'), true);
    const second = s.submit('A'); await turns(1); assert.equal(out.length, 2);
    out[0](late); await turns(1); assert.equal(s.uncertain('A'), true);
    out[1](mine); await assert.rejects(second);
    assert.equal(s.uncertain('A'), uncertain);
  }
});

test('refused because another turn is under way: the words are no more settled than any that were refused', async () => {
  const answers = [apiErr(409, 'turn_in_progress', { details: { turn_id: 't_old' } }), { status: 202, data: { turn: { id: 't_1' } } }];
  const sends = submitter({ newId: ids(), sleep: noSleep, postTurn: async () => { const a = answers.shift(); if (a instanceof Error) throw a; return a; } });
  assert.equal((await sends.submit('A')).kind, 'in_progress'); assert.deepEqual([sends.has('A'), sends.uncertain('A')], [true, false]);
  await sends.submit('A'); assert.equal(sends.has('A'), false);
});

/** Sends whose requests are answered by the test, with the timers of the module run by it too. */
function byHand(t, more = {}) {
  const timers = []; const real = globalThis.setTimeout; const out = []; const late = []; const dropped = []; const seen = new Map();
  t.after(() => { globalThis.setTimeout = real; });
  globalThis.setTimeout = (fn, ms) => { timers.push([ms, fn]); return 0; };
  const sends = createSends({ newId: ids(), sleep: (ms, signal) => new Promise((go) => { if (more.naps) more.naps.push(go); else setImmediate(go); }), changed: (r) => late.push([r.id, r.turn?.status ?? null, r.wanted]),
    cancel: async (id) => { dropped.push(id); const a = more.cancels?.shift() ?? { id, status: 'voided', error: { code: 'cancelled' } }; if (a instanceof Error) throw a; return a; },
    read: async (id) => { const a = seen.get(id); if (a instanceof Error) throw a; return a ?? { id, status: 'running' }; }, ...more });
  const how = { post: (h) => { h.leaving(); return new Promise((yes, no) => { out.push({ yes: (id) => yes({ status: 202, data: { turn: { id } } }), no: (err) => { h.heard(err); no(err); } }); }); },
    signal: more.signal ?? new AbortController().signal, getTurn: async (id) => ({ id, status: 'voided' }) };
  return { sends, out, late, dropped, seen, how, send: (action = 'A') => sends.run(sends.press(action), how), settle: () => new Promise(setImmediate), due: (ms) => timers.filter(([x]) => x === ms).forEach(([, fn]) => fn()) };
}

test('two minutes are over also for a clock that stands still, and for what never answers', async (t) => {
  for (const at of ['on its way', 'before it goes']) {
    const x = byHand(t, { now: () => 0 }); let ends = 0;
    if (at === 'before it goes') { x.sends.learn(VOID('t_0', 'A')); x.how.getTurn = (id, signal) => new Promise((_, no) => { signal.addEventListener('abort', () => { ends += 1; no(signal.reason); }); }); }
    const sent = x.send(); await x.settle(); assert.equal(x.out.length, at === 'on its way' ? 1 : 0);
    x.due(LIMIT_MS + 1); await assert.rejects(sent, { code: 'late' });
    assert.deepEqual([x.sends.uncertain('A'), ends], at === 'on its way' ? [true, 0] : [true, 1]);
  }
});

test('cancelled while it is on its way: its answer has a moment longer; later it is still heard, and given to whoever cancels it', async (t) => {
  const x = byHand(t); const sent = x.send(); let over = false; sent.catch(() => { over = true; }); await x.settle();
  assert.equal(x.sends.cancel('A'), true); await x.settle(); assert.equal(over, false);
  x.due(3000); await assert.rejects(sent, { code: 'stopped' }); assert.equal(x.sends.uncertain('A'), true);
  x.out[0].yes('t_1'); await x.settle(); await x.settle();
  assert.deepEqual([x.late[0], x.dropped, x.sends.has('A')], [['t_1', null, false], ['t_1'], false]);
  await x.settle(); assert.deepEqual(x.late.at(-1), ['t_1', 'voided', false]);
});

test('a request that had not left when it was cancelled does not leave for the next press of the same words', async (t) => {
  const x = byHand(t); const gates = []; const { post } = x.how; let left = 0;
  x.how.post = async (h) => { await new Promise((go) => { gates.push(go); }); const sent = post(h); left += 1; return sent; };
  const first = x.send(); await x.settle(); x.sends.cancel('A'); await assert.rejects(first, { code: 'stopped' });
  assert.equal(x.sends.uncertain('A'), false);
  const second = x.send(); await x.settle(); gates.forEach((go) => go()); await x.settle();
  assert.equal(left, 1); x.out[0].yes('t_1'); assert.equal((await second).turn.id, 't_1');
});

test('the turn of before stands while these are on their way: that is the answer, and the turn they made is one too many', async (t) => {
  const x = byHand(t); x.sends.learn(VOID('t_0', 'A')); const sent = x.send(); await x.settle();
  x.sends.learn(STANDS('t_0'));
  x.out[0].yes('t_1'); await assert.rejects(sent, (e) => e.code === 'known' && e.turn.id === 't_0');
  await x.settle(); assert.deepEqual(x.dropped, ['t_1']); assert.equal(x.sends.turn('t_1').spare, true);
});

test('the turn of before stands while something else is waited for: that ends at once, and nothing is left of these words', async (t) => {
  const x = byHand(t, { sleep: () => new Promise(() => {}) }); x.sends.learn(VOID('t_0', 'A'));
  const sent = x.send(); await x.settle(); x.out[0].no(apiErr(503, 'zone_busy')); await x.settle();
  x.sends.learn(STANDS('t_0')); await assert.rejects(sent, { code: 'known' });
  assert.equal(x.sends.has('A'), false);
  // the same, when they were given up before that
  x.sends.learn(VOID('t_9', 'B')); const other = x.send('B'); await x.settle(); x.out[1].no(apiErr(503, 'zone_busy')); await x.settle();
  x.sends.cancel('B'); await assert.rejects(other, { code: 'stopped' }); assert.equal(x.sends.has('B'), true);
  x.sends.learn(STANDS('t_9')); assert.equal(x.sends.has('B'), false);
});

test('cancelled while it is on its way, and refused for now: that it was cancelled is what is said, also when it was the last try', async (t) => {
  const x = byHand(t, { patient: false, maxAttempts: 1 }); const sent = x.send(); await x.settle();
  x.sends.cancel('A'); x.out[0].no(apiErr(503, 'zone_busy')); await assert.rejects(sent, { code: 'stopped' });
});

test('a turn of before that is there no more is asked about once', async (t) => {
  const x = byHand(t); let asked = 0; x.how.getTurn = async () => { asked += 1; throw apiErr(404, 'turn_not_found'); };
  x.sends.learn(VOID('t_0', 'A')); const sent = x.send(); await x.settle();
  x.out[0].no(apiErr(503, 'zone_busy')); for (let i = 0; i < 4; i += 1) await x.settle(); x.out[1].yes('t_1');
  assert.equal((await sent).turn.id, 't_1'); assert.equal(asked, 1);
});

test('another answer shows the turn while the send is still out: that ends it, wanted or not; its own answer changes nothing more', async (t) => {
  for (const cancelled of [false, true]) {
    const x = byHand(t); const sent = x.send(); await x.settle(); if (cancelled) x.sends.cancel('A');
    x.sends.learn({ id: 't_1', client_turn_id: 'id-1', status: 'running' }); const { turn, wanted } = await sent;
    assert.deepEqual([turn.id, wanted, x.sends.has('A')], ['t_1', !cancelled, false]);
    await x.settle(); await x.settle(); assert.deepEqual(x.dropped, cancelled ? ['t_1'] : []);
    x.out[0].yes('t_1'); await x.settle(); assert.equal(x.sends.turn('t_1').turn.status, cancelled ? 'voided' : 'running');
  }
});

test('the first that says it is over is right: what is older changes nothing, and nobody hears of the end twice', async (t) => {
  const x = byHand(t); const at = () => x.sends.turn('t_1').turn.status;
  for (const [status, is, told] of [['queued', 'queued', 0], ['running', 'running', 0], ['queued', 'running', 0], ['voided', 'voided', 1], ['running', 'voided', 1], ['voided', 'voided', 1], ['committed', 'committed', 2], ['voided', 'committed', 2], ['queued', 'committed', 2]]) {
    x.sends.learn({ id: 't_1', status, action: 'A' }); assert.deepEqual([at(), x.late.length], [is, told], status);
  }
});

test('a cancellation goes on until the server has heard it, and with the next view of the player; then to the end of the turn', async (t) => {
  const naps = []; const first = new AbortController();
  const x = byHand(t, { naps, cancels: [net(), apiErr(503, 'server_busy'), apiErr(409, 'view_changed'), { id: 't_1', status: 'running' }] });
  x.sends.resume(first.signal); x.sends.learn({ id: 't_1', status: 'running' });
  assert.equal(await x.sends.refuse('t_1'), null);              // (it will be asked again: they need not press again)
  const on = async () => { naps.splice(0).forEach((go) => go()); await x.settle(); };
  await on(); assert.equal(x.dropped.length, 2); await on(); assert.equal(x.dropped.length, 3);
  first.abort(); await on(); await on(); assert.equal(x.dropped.length, 3);
  x.sends.resume(new AbortController().signal); await x.settle(); assert.equal(x.dropped.length, 4);
  x.seen.set('t_1', { id: 't_1', status: 'committed' }); assert.equal(x.sends.turn('t_1').over, false);
  await on(); assert.deepEqual([x.sends.turn('t_1').turn.status, x.dropped.length, x.late.length], ['committed', 4, 1]);
  await on(); await on(); assert.equal(naps.length, 0);         // nothing is asked any more
});

test('too late to cancel: that is said, and how it ended is read; the turn ends by another answer first: it is not asked to be dropped', async (t) => {
  const x = byHand(t, { cancels: [apiErr(409, 'turn_already_committed')] }); x.sends.resume(x.how.signal);
  x.sends.learn({ id: 't_1', status: 'running' }); x.seen.set('t_1', { id: 't_1', status: 'committed' });
  assert.equal((await x.sends.refuse('t_1')).code, 'turn_already_committed'); await x.settle(); await x.settle();
  assert.equal(x.sends.turn('t_1').turn.status, 'committed');
  assert.equal((await x.sends.refuse('t_1')).code, 'turn_finished'); assert.equal(x.dropped.length, 1);
});

test('nobody said a word to the send in all its time: it is looked for before it goes again, and is not sent twice when it is there', async (t) => {
  for (const [first, looks] of [[new ApiError({ silent: true }), 1], [net(), 1]]) {
    const x = byHand(t); let asked = 0; x.how.find = async () => { asked += 1; x.sends.learn({ id: 't_1', client_turn_id: 'id-1', status: 'running' }); };
    const sent = x.send(); await x.settle(); x.out[0].no(first); for (let i = 0; i < 4; i += 1) await x.settle();
    assert.deepEqual([asked, x.out.length], [looks, looks ? 1 : 2]); x.out[1]?.yes('t_1'); assert.equal((await sent).turn.id, 't_1');
  }
});

test('nobody answers the cancellation, and the turn ends: whoever asked for it hears that', async (t) => {
  const x = byHand(t, { cancel: () => new Promise(() => {}) }); x.sends.resume(x.how.signal); x.sends.learn({ id: 't_1', status: 'running' });
  const asked = x.sends.refuse('t_1'); await x.settle(); x.sends.learn({ id: 't_1', status: 'voided', error: { code: 'cancelled' } });
  assert.equal((await asked).code, 'turn_finished');
});

test('the server does not know the turn any more: nothing is asked again', async (t) => {
  const naps = []; const x = byHand(t, { naps, cancels: [apiErr(404, 'turn_not_found'), apiErr(404, 'turn_not_found')] }); x.sends.resume(x.how.signal);
  x.sends.learn({ id: 't_1', status: 'running' }); assert.equal((await x.sends.refuse('t_1')).code, 'turn_not_found'); await x.settle();
  assert.deepEqual([naps.length, x.dropped.length], [0, 1]);
});

test('taken, and then the turn of before stands: these are cancelled though nobody pressed anything', async (t) => {
  const x = byHand(t); x.sends.learn(VOID('t_0', 'A')); const sent = x.send(); await x.settle(); x.out[0].yes('t_1'); await sent;
  x.sends.learn(STANDS('t_0')); await x.settle(); await x.settle();
  assert.deepEqual([x.dropped, x.sends.turn('t_1').spare], [['t_1'], true]);
});

test('a turn that is looked at now and then is cancelled at the press, not at the next look; and one of the page before is, when that was wanted there', async (t) => {
  const x = byHand(t, { naps: [] }); x.sends.resume(x.how.signal); x.sends.learn({ id: 't_1', status: 'running' }); x.sends.watch('t_1'); await x.settle(); await x.settle();
  assert.deepEqual(x.dropped, []); x.sends.refuse('t_1'); await x.settle(); assert.deepEqual(x.dropped, ['t_1']);
  for (const wanted of [true, false]) {
    const y = byHand(t); y.sends.adoptTurn({ id: 't_7', action: 'A', wanted }); y.sends.resume(y.how.signal); await y.settle(); assert.deepEqual(y.dropped, wanted ? [] : ['t_7']);
  }
});

test('a look at the turn is not answered: a cancellation does not wait for that, and the look counts when it comes', async (t) => {
  let come; const x = byHand(t, { read: () => new Promise((go) => { come = go; }), cancels: [{ id: 't_1', status: 'running' }] }); x.sends.resume(x.how.signal);
  x.sends.learn({ id: 't_1', status: 'running' }); x.sends.watch('t_1'); await x.settle();
  assert.equal(await x.sends.refuse('t_1'), null); assert.deepEqual(x.dropped, ['t_1']);
  come({ id: 't_1', status: 'committed' }); await x.settle(); assert.equal(x.sends.turn('t_1').over, true);
});

test('the same words while the turn of the first is being dropped: they wait for how that ends; done, they are not sent; dropped, they are', async (t) => {
  for (const [end, sent] of [['committed', 0], ['voided', 1], ['gone', 1]]) {
    const naps = []; const x = byHand(t, { naps, cancels: [{ id: 't_1', status: 'running' }] }); const first = x.send(); await x.settle(); x.sends.cancel('A');
    x.due(3000); await assert.rejects(first, { code: 'stopped' }); x.sends.learn({ id: 't_1', client_turn_id: 'id-1', status: 'running' }); await x.settle();
    const again = x.send(); again.catch(() => {}); await x.settle(); await x.settle(); assert.equal(x.out.length, 1, 'not before that is known'); assert.equal(x.sends.looking('A'), true);
    if (end === 'gone') { x.seen.set('t_1', apiErr(404, 'turn_not_found')); naps.splice(0).forEach((go) => go()); } else x.sends.learn({ id: 't_1', status: end, error: { code: 'cancelled' } });
    for (let i = 0; i < 4; i += 1) await x.settle(); assert.equal(x.out.length, 1 + sent, end);
    if (sent) { x.out[1].yes('t_2'); assert.equal((await again).turn.id, 't_2'); } else await assert.rejects(again, (e) => e.code === 'known' && e.turn.id === 't_1');
  }
  const x = byHand(t, { naps: [], cancels: [{ id: 't_1', status: 'running' }] }); const first = x.send(); await x.settle(); x.sends.cancel('A'); x.sends.learn({ id: 't_1', client_turn_id: 'id-1', status: 'running' }); await first;
  const again = x.send(); await x.settle(); x.sends.cancel('A'); await assert.rejects(again, { code: 'stopped' }); assert.equal(x.out.length, 1);        // (nor do they wait when they are cancelled as well)
});

test('what only repeats a turn is known of the page before as well: that one stands, this one is cancelled', async (t) => {
  const x = byHand(t); x.sends.adoptTurn({ id: 't_0', action: 'A', voided: true }); x.sends.adoptTurn({ id: 't_1', action: 'A', repeats: ['t_0'] }); x.sends.adopt({ action: 'A', id: 'id-9', repeats: ['t_0'] });
  x.sends.resume(x.how.signal); x.sends.learn(STANDS('t_0')); await x.settle(); assert.deepEqual(x.dropped, ['t_1']);
  x.sends.learn({ id: 't_2', client_turn_id: 'id-9', status: 'running' }); await x.settle(); assert.deepEqual(x.dropped, ['t_1', 't_2']);
});
