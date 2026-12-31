// Whose page this is: the browser's one session cookie changes in another tab, the page keeps the CSRF value it read.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { ApiError, createApi } from '../src/api.js';
import { createSessionCheck, isSamePlayer, isSameSession, isSameView, provenRead } from '../src/session.js';
import { createSends } from '../src/sends.js';
import { oneMore, together } from '../src/util.js';

const JSON_TYPE = { 'Content-Type': 'application/json' };

/** A server with sessions and a browser with one cookie; a page as app.js wires it. */
function page() {
  const w = { cookie: null, requests: [], made: 0, over: 0, session: null, hold: null, signal: new AbortController() };
  w.signIn = (player) => { w.made += 1; w.cookie = { player, csrf: `${player}-${w.made}` }; };
  const answer = (status, body) => new Response(JSON.stringify(body), { status, headers: JSON_TYPE });
  const fetchImpl = async (url, { method, headers, signal }) => {
    if (signal?.aborted) throw signal.reason;
    const line = `${method} ${url.replace('/play/v1', '')}`;
    w.requests.push({ line, player: w.cookie?.player ?? null, csrf: headers['X-Seed-CSRF'] ?? null });
    const { cookie } = w;
    if (w.hold) await w.hold;
    if (!cookie) return answer(401, { error: { code: 'unauthenticated', message: '' } });
    if (line === 'GET /session') return answer(200, { session: { player_id: cookie.player, csrf: cookie.csrf } });
    if (method !== 'GET' && (w.refuse || headers['X-Seed-CSRF'] !== cookie.csrf)) return answer(403, { error: { code: 'csrf_failed', message: '' } });
    return answer(200, { by: cookie.player });
  };
  w.api = createApi({ fetchImpl, signal: w.signal.signal, renewSession: () => w.check() });
  w.check = createSessionCheck({
    read: async () => (await w.api.getSession()).data.session,
    current: () => w.session,
    use: (s) => { w.session = s; w.api.setCsrf(s.csrf); },
    changed: () => { w.over += 1; w.session = null; w.signal.abort(); },
  });
  w.open = async () => { const s = (await w.api.getSession()).data.session; w.session = s; w.api.setCsrf(s.csrf); w.requests.length = 0; };
  w.lines = () => w.requests.map((r) => r.line);
  return w;
}
const writes = [(a) => a.postTurn('id', 'x'), (a) => a.travel('z'), (a) => a.cancelTurn('t'), (a) => a.setConsent(true),
  (a) => a.postSupport('id', 'x'), (a) => a.createCharacter('x'), (a) => a.logout()];

test('the same player signed in again elsewhere: every write reads the session again and is sent once more', async () => {
  for (const write of writes) {
    const w = page();
    w.signIn('a');
    await w.open();
    w.signIn('a');
    assert.equal((await write(w.api)).data.by, 'a');
    assert.equal(w.requests.length, 3);
    assert.equal(w.requests[1].line, 'GET /session');
    assert.deepEqual([w.requests[0].csrf, w.requests[2].csrf], ['a-1', 'a-2']);
    assert.equal(w.over, 0);
    await write(w.api);
    assert.equal(w.requests.length, 4, 'the new value is kept');
  }
});

test('refused twice, it is not sent a third time; a page that cannot renew sends it once', async () => {
  const w = page();
  w.signIn('a');
  await w.open();
  w.refuse = true;
  await assert.rejects(w.api.travel('z'), { code: 'csrf_failed' });
  assert.deepEqual(w.lines(), ['POST /travel', 'GET /session', 'POST /travel']);
  let sent = 0;
  const plain = createApi({ fetchImpl: async () => { sent += 1; return new Response('{"error":{"code":"csrf_failed"}}', { status: 403, headers: JSON_TYPE }); } });
  await assert.rejects(plain.travel('z'), { code: 'csrf_failed' });
  assert.equal(sent, 1);
});

test('someone else signed in elsewhere: the write is not sent as them, and the page is over', async () => {
  const w = page();
  w.signIn('a');
  await w.open();
  w.signIn('b');
  await assert.rejects(w.api.postTurn('id', 'x'), (e) => e.name === 'AbortError');     // the page it was for is over
  assert.deepEqual(w.lines(), ['POST /turns', 'GET /session']);
  assert.ok(w.requests.every((r) => r.csrf === null || r.csrf === 'a-1'));
  assert.equal(w.over, 1);
  await assert.rejects(w.api.postTurn('id', 'x'), (e) => e.name === 'AbortError');
  assert.equal(w.requests.length, 2, 'nothing more leaves the page');
});

test('looking at the page again: nothing for the same player, over for another, an error for nobody', async () => {
  const w = page();
  w.signIn('a');
  await w.open();
  assert.equal(await w.check(), true);
  w.cookie = null;
  await assert.rejects(w.check(), { status: 401 });
  assert.equal(w.over, 0, 'the caller judges a 401');
  w.signIn('b');
  assert.equal(await w.check(), false);
  assert.equal(w.over, 1);
  const asked = w.requests.length;
  assert.equal(await w.check(), false, 'a page that shows no player asks nothing');
  assert.equal(w.requests.length, asked);
});

test('checks at the same time read one after another: an older answer never replaces a newer one', async () => {
  const w = page();
  w.signIn('a');
  await w.open();
  let release;
  w.hold = new Promise((r) => { release = r; });
  const first = w.check();
  const second = w.check();
  await new Promise((r) => setImmediate(r));
  assert.equal(w.requests.length, 1);
  w.signIn('a');
  w.hold = null;
  release();
  assert.deepEqual(await Promise.all([first, second]), [true, true]);
  assert.equal(w.session.csrf, 'a-2');
});

test('a write whose session cannot be read again fails as unreachable, so that a turn may be sent again later', async () => {
  let n = 0;
  const api = createApi({ renewSession: async () => { throw new ApiError({ network: true }); },
    fetchImpl: async () => { n += 1; return new Response('{"error":{"code":"csrf_failed"}}', { status: 403, headers: JSON_TYPE }); } });
  await assert.rejects(api.postTurn('id', 'x'), { network: true });
  assert.equal(n, 1);
});

test('a session read refused by a limit says nothing about the write: it fails as unreachable, with the wait', async () => {
  const api = createApi({ renewSession: async () => { throw new ApiError({ status: 429, code: 'rate_limited', retryAfter: 7 }); },
    fetchImpl: async () => new Response('{"error":{"code":"csrf_failed"}}', { status: 403, headers: JSON_TYPE }) });
  await assert.rejects(api.postTurn('id', 'x'), { network: true, retryAfter: 7 });
});

test('nobody is signed in by the time the session is read again: the write fails as that, not as unreachable', async () => {
  const refused = async () => new Response('{"error":{"code":"csrf_failed"}}', { status: 403, headers: JSON_TYPE });
  for (const [status, code] of [[401, 'unauthenticated'], [403, 'not_member']]) {
    const api = createApi({ renewSession: async () => { throw new ApiError({ status, code }); }, fetchImpl: refused });
    await assert.rejects(api.travel('z'), { status, code, network: false });
    const over = new AbortController();                         // a page that ends by it: what it asked for is over
    const page = createApi({ signal: over.signal, renewSession: async () => { over.abort(); throw new ApiError({ status, code }); }, fetchImpl: refused });
    await assert.rejects(page.travel('z'), { name: 'AbortError' });
    const own = new AbortController();                          // given up meanwhile by whoever asked
    const given = createApi({ renewSession: async () => { own.abort(); throw new ApiError({ network: true }); }, fetchImpl: refused });
    await assert.rejects(given.postTurn('id', 'x', { signal: own.signal }), { name: 'AbortError' });
  }
});

/**
 * Every wait of a request, one after another: `at` is the one during which something happens (`happens()`), and then it ends well, or
 * (`cut`) it fails. Without `at` the waits are only written down.
 */
function waits({ at = null, cut = false, happens = () => {}, life } = {}) {
  const w = { names: [] };
  const wait = async (name) => {
    w.names.push(name);
    await null;
    if (name !== at || w.names.filter((n) => n === name).length > 1) return false;
    happens();
    return cut;
  };
  const failed = () => new ApiError({ network: true });
  const look = (name, value = true) => async () => { if (await wait(name)) throw failed(); return value; };
  /** An answer whose headers and whose body are waited for. */
  const answer = async (name, status, body, headers = {}) => {
    if (await wait(name)) throw new TypeError('Failed to fetch');
    const text = JSON.stringify(body);
    return new Response(new ReadableStream({ async pull(c) { if (await wait(`${name}, its body`)) c.error(new TypeError('cut')); else { c.enqueue(new TextEncoder().encode(text)); c.close(); } },
      async cancel() { await wait(`${name}, put away`); } }, { highWaterMark: 0 }), { status, headers: { ...JSON_TYPE, ...headers } });
  };
  const make = (options) => createApi({ signal: life, logWarning: () => {}, ...options });
  let sent = 0;
  const bound = (options) => { const api = make({ guard: { lost: true }, sameSession: look('the session'), ...options }); api.setView('v1'); return api; };
  w.runs = {
    'a write refused with csrf_failed': (signal) => make({ beforeWrite: look('a check under way'), renewSession: look('the session'),
      fetchImpl: () => (sent++ ? answer('the second try', 202, { turn: { id: 't' } }) : answer('the first try', 403, { error: { code: 'csrf_failed' } })) })
      .postTurn('id', 'x', { signal, beforeResend: look('the look before the second try') }),
    'a read nobody guards': (signal) => bound({ fetchImpl: () => answer('the read', 200, { turn: {} }) }).getTurn('t', { signal }),
    'a write nobody guarded': (signal) => bound({ guard: { lost: false }, fetchImpl: (url, { method }) => (method === 'POST' ? answer('the write', 202, {}) : answer('what it did', 200, { items: [{ id: 't', client_turn_id: 'id' }] })) }).postTurn('id', 'x', { signal }),
    'a refusal nobody compared': (signal) => bound({ fetchImpl: (url, { method }) => (method === 'POST' ? answer('the write', 409, { error: { code: 'turn_in_progress' } }) : answer('what is in the way', 200, { me: { active_turn: 't' } })) }).postTurn('id', 'x', { signal }),
    'a stream': (signal) => make({ fetchImpl: () => answer('the stream', 200, {}, { 'Content-Type': 'text/event-stream' }) }).turnEvents('t', { signal }),
    'no stream': (signal) => make({ fetchImpl: () => answer('the stream', 200, {}) }).turnEvents('t', { signal }),
  };
  return w;
}

test('whoever asked is over: whatever is waited for then, and however that ends, the reason is what comes', async () => {
  const reasons = [new Error('left'), new DOMException('Aborted', 'AbortError'), new ApiError({ network: true })];        // (the last: a time that ran out, `within`)
  let seen = 0;
  for (const run of Object.keys(waits().runs)) {
    const plain = waits();
    await plain.runs[run]().catch((err) => { if (run !== 'a refusal nobody compared' && run !== 'no stream') throw err; });
    const names = [...new Set(plain.names)];
    assert.ok(names.length > 0, run);
    for (const at of names) for (const cut of [false, true]) for (const who of ['life', 'own']) for (const reason of reasons) {
      const life = new AbortController(); const own = new AbortController();
      const w = waits({ at, cut, life: life.signal, happens: () => (who === 'life' ? life : own).abort(reason) });
      const got = await w.runs[run](own.signal).then(() => 'an answer', (err) => err);
      assert.ok(got === reason, `${run}: ${at}, ${cut ? 'cut' : 'well'}, ${who}: ${got}`);
      seen += 1;
    }
  }
  assert.ok(seen > 200, String(seen));
});

test('a request without a signal of its own is ended with the page, a stream too', async () => {
  const life = new AbortController(); const got = [];
  const api = createApi({ signal: life.signal, fetchImpl: async (url, init) => { got.push(init.signal); return new Response('{}', { headers: { 'Content-Type': url.endsWith('/events') ? 'text/event-stream' : 'application/json' } }); } });
  await api.getMe(); await api.travel('z'); await api.turnEvents('t'); await api.supportEvents('m');
  assert.equal(got.length, 4);
  assert.ok(got.slice(0, 2).every((signal) => signal.aborted));  // requests have their own deadlines
  assert.ok(got.slice(2).every((signal) => signal === life.signal));
  life.abort();
  assert.ok(got.every((signal) => signal.aborted));
});

test('nobody is over: a wait that fails is a server that does not answer, and a write that was done says that it was', async () => {
  const done = ['the session', 'what it did', 'what it did, its body'];
  for (const run of Object.keys(waits().runs)) {
    const plain = waits();
    await plain.runs[run]().catch(() => {});
    for (const at of new Set(plain.names)) {
      const got = await waits({ at, cut: true }).runs[run]().then(() => 'an answer', (err) => (err instanceof ApiError ? err.code : String(err)));
      const want = run === 'a refusal nobody compared' && !at.startsWith('the write') ? 'turn_in_progress' : run === 'a write nobody guarded' && at === 'the write, put away' ? 'an answer'
        : run === 'a write nobody guarded' && done.includes(at) ? 'view_unchecked' : 'network';
      assert.equal(got, want, `${run}: ${at}`);
    }
  }
});

test('writes wait for a check under way; reads do not; a turn is confirmed before it is sent the second time', async () => {
  const w = page();
  w.signIn('a');
  await w.open();
  let go;
  const waiting = new Promise((r) => { go = r; });
  const lines = [];
  const api = createApi({ beforeWrite: () => waiting, renewSession: async () => true, fetchImpl: async (url, { method }) => {
    lines.push(method);
    return new Response('{"error":{"code":"csrf_failed"}}', { status: 403, headers: JSON_TYPE });
  } });
  const sending = api.postTurn('id', 'x', { beforeResend: async () => { lines.push('confirm'); throw new ApiError({ code: 'zone_changed' }); } });
  await api.getMe().catch(() => {});
  assert.deepEqual(lines, ['GET']);
  go();
  await assert.rejects(sending, { code: 'zone_changed' });
  assert.deepEqual(lines, ['GET', 'POST', 'confirm']);
});

test('provenRead: without a view an answer counts only between two looks at the same sign-in; with one the server proves it', async () => {
  let csrf = 'a-1'; let now = 'a-1'; let player = 'a'; let asked = 0; let looked = 0; let view = false;
  const read = (during = () => {}) => { asked = 0; looked = 0; return provenRead({ hasView: () => view, csrf: () => csrf,
    ask: async () => { asked += 1; during(asked); return { data: asked }; },
    check: async () => { looked += 1; if (player !== 'a') return false; csrf = now; return true; } }); };
  assert.equal((await read()).data, 1);
  await assert.rejects(read(() => { player = 'b'; }), { network: true });
  player = 'a';
  assert.equal((await read((n) => { if (n === 1) now = 'a-3'; })).data, 2, 'a sign-in in between: someone else may have been there');
  view = true;
  assert.equal((await read()).data, 1);
  assert.equal(looked, 0);
  for (const at of ['ask', 'check']) for (const ends of [async () => false, async () => { throw new ApiError({ network: true }); }]) {
    const own = new AbortController(); const reason = new Error('left');
    const wait = (name) => async () => { if (name !== at) return true; own.abort(reason); return ends(); };
    await assert.rejects(provenRead({ hasView: () => false, csrf: () => 'c', ask: wait('ask'), check: wait('check'), signal: own.signal }), (err) => err === reason, at);
  }
});

test('the view: every request and stream names it, /session does not; view_changed is heard whatever it answers', async () => {
  const seen = [];
  let heard = 0;
  let refuse = false;
  const api = createApi({ viewChanged: () => { heard += 1; }, fetchImpl: async (url, { headers }) => {
    seen.push([url.replace('/play/v1', ''), headers['X-Seed-View']]);
    return refuse ? new Response('{"error":{"code":"view_changed"}}', { status: 409, headers: JSON_TYPE })
      : new Response('{}', { headers: { ...(url.endsWith('/events') ? { 'Content-Type': 'text/event-stream' } : JSON_TYPE), ...(headers['X-Seed-View'] ? { 'X-Seed-View-Checked': '1' } : {}) } });
  } });
  await api.getMe();
  assert.equal(api.hasView(), false);
  api.setView('v1');
  await api.getSession(); await api.getMe(); await api.travel('z'); await api.turnEvents('t'); await api.cancelTurn('t');
  assert.deepEqual(seen.map(([, v]) => v), [undefined, undefined, 'v1', 'v1', 'v1', 'v1']);
  refuse = true;
  for (const ask of [() => api.getMe(), () => api.travel('z'), () => api.turnEvents('t'), () => api.supportEvents('m')]) await assert.rejects(ask(), { code: 'view_changed' });
  assert.equal(heard, 4);
  api.setView(undefined);
  assert.equal(api.hasView(), false);
});

test('oneMore: asked again during a run, it runs once more after it', async () => {
  const runs = [];
  let go;
  const look = oneMore(async () => { runs.push('start'); await new Promise((r) => { go = r; }); runs.push('end'); });
  assert.equal(look.running, null);
  const first = look.call();
  await new Promise((r) => setImmediate(r));
  assert.equal(look.call(), first);
  look.call();
  go();
  await new Promise((r) => setImmediate(r));
  assert.deepEqual(runs, ['start', 'end', 'start']);
  go();
  await first;
  assert.deepEqual([runs.length, look.running], [4, null]);
});

test('isSamePlayer: an answer that names nobody is taken as this player\'s', () => {
  assert.equal(isSamePlayer({ player_id: 'a' }, { player_id: 'a' }), true);
  assert.equal(isSamePlayer({ player_id: 'a' }, { player_id: 'b' }), false);
  assert.equal(isSamePlayer({ player_id: 'a' }, {}), true);
  assert.equal(isSamePlayer({}, { player_id: 'b' }), true);
  assert.equal(isSamePlayer({ player_id: 'a' }, undefined), true);
  assert.equal(isSamePlayer({ player_id: 'a', view: '1' }, { player_id: 'a', view: '2' }), true);
});

test('isSameView: the same player and the same view; without a view (an older server) the player alone', () => {
  assert.equal(isSameView({ player_id: 'a', view: '1' }, { player_id: 'a', view: '1' }), true);
  assert.equal(isSameView({ player_id: 'a', view: '1' }, { player_id: 'a', view: '2' }), false);
  assert.equal(isSameView({ player_id: 'a', view: '1' }, { player_id: 'b', view: '1' }), false);
  assert.equal(isSameView({ player_id: 'a', view: '1' }, { player_id: 'a' }), true);
  assert.equal(isSameView({ player_id: 'a' }, { player_id: 'a', view: '1' }), true);
  assert.equal(isSameView({ player_id: 'a' }, { player_id: 'b' }), false);
});

/**
 * A server with a view, behind something that may take X-Seed-View away; the page is bound to view v1. `seen(n)`: the view
 * that session read n names; `sent`: more headers of every answer.
 */
function lossy({ seen = () => 'v1', answer = null, sent = {} } = {}) {
  const s = { asked: [], warned: [], lost: false, sessions: 0, guard: { lost: false } };
  const bound = { player_id: 'a', csrf: 'c1', view: 'v1' };
  s.api = createApi({ guard: s.guard, logWarning: (text) => s.warned.push(text),
    sameSession: async () => { s.asked.push('session'); return isSameSession(bound, { ...bound, view: seen(s.sessions += 1) }); },
    fetchImpl: async (url, { method, headers }) => {
      const path = url.replace('/play/v1', '');
      s.asked.push(`${method} ${path}${headers['X-Seed-View'] ? ' v' : ''}`);
      const body = answer?.(method, path, s.asked) ?? {};
      if (body instanceof Response) return body;
      return new Response(JSON.stringify(body), { headers: { ...(path.endsWith('/events') ? { 'Content-Type': 'text/event-stream' } : JSON_TYPE), ...sent,
        ...(headers['X-Seed-View'] && !s.lost ? { 'X-Seed-View-Checked': '1' } : {}) } });
    } });
  s.api.setCsrf('c1');
  s.api.setView('v1');
  return s;
}

test('a view nobody compared: the answer is not used, and every read from then on is between two of the session', async () => {
  const s = lossy();
  await s.api.getMe();
  assert.deepEqual(s.asked.splice(0), ['GET /me v']);
  s.lost = true;
  await s.api.getMe();
  assert.deepEqual(s.asked.splice(0), ['GET /me v', 'session', 'GET /me', 'session']);
  await s.api.listTurns();
  assert.deepEqual(s.asked.splice(0), ['session', 'GET /turns?limit=20', 'session']);
  await s.api.postTurn('id', 'x');
  assert.deepEqual(s.asked.splice(0), ['POST /turns']);         // as for an older server: its CSRF value says who
  assert.equal(s.warned.length, 1);
  s.lost = false;                                               // the page does not go back
  const next = createApi({ guard: s.guard, sameSession: async () => true, fetchImpl: async (url, { headers }) => { assert.ok(!headers['X-Seed-View']); return new Response('{}', { headers: JSON_TYPE }); } });
  next.setView('v2');
  await next.getMe();
});

test('both answers of the session have to name the view the page is bound to, not only each other', async () => {
  // somebody else before the first; between the two; a server that does not say it any more
  for (const [seen, asked] of [[() => 'v2', ['GET /me v', 'session']], [(n) => `v${n}`, ['GET /me v', 'session', 'GET /me', 'session']], [() => undefined, ['GET /me v', 'session']]]) {
    const s = lossy({ seen, answer: () => ({ me: { player_id: 'b' } }) });
    s.lost = true;
    await assert.rejects(s.api.getMe(), { network: true });
    assert.deepEqual(s.asked, asked);
  }
});

test('isSameSession: bound to a view it is that view; without one, the player', () => {
  const bound = { player_id: 'a', view: '1' };
  assert.equal(isSameSession(bound, { player_id: 'a', view: '1' }), true);
  assert.equal(isSameSession(bound, { player_id: 'a', view: '2' }), false);
  assert.equal(isSameSession(bound, { player_id: 'a' }), false);
  assert.equal(isSameSession(bound, { player_id: 'b', view: '1' }), false);
  assert.equal(isSameSession({ player_id: 'a' }, { player_id: 'a', csrf: '2' }), true);
  assert.equal(isSameSession({ player_id: 'a' }, { player_id: 'b' }), false);
});

test('a refusal nobody compared is its status and its code: no details, no message, no limits', async () => {
  const refuse = (headers) => new Response(JSON.stringify({ error: { code: 'turn_in_progress', message: '乙的事', request_id: 'r_b', retry_after: 7, details: { turn_id: 't_b' } } }),
    { status: 409, headers: { ...JSON_TYPE, 'Retry-After': '7', 'RateLimit-Limit': '5', 'RateLimit-Remaining': '1', ...headers } });
  const mine = lossy({ answer: (method) => (method === 'POST' ? refuse({ 'X-Seed-View-Checked': '1' }) : null) });
  await assert.rejects(mine.api.travel('z'), { code: 'turn_in_progress', message: '乙的事', retryAfter: 7, details: { turn_id: 't_b' } });
  for (const lost of [false, true]) {                           // found out by this very answer, or known already
    const s = lossy({ answer: (method, path) => (method === 'POST' ? refuse({}) : path === '/me' ? { me: { active_turn: 't_a' } } : null) });
    s.guard.lost = lost; s.lost = true;
    await assert.rejects(s.api.travel('z'), { status: 409, code: 'turn_in_progress', message: 'turn_in_progress', retryAfter: null, requestId: null, details: { turn_id: 't_a' } });   // read as ours
    const none = lossy({ seen: () => 'v2', answer: (method) => (method === 'POST' ? refuse({}) : { me: { active_turn: 't_b' } }) });
    none.guard.lost = lost; none.lost = true;
    await assert.rejects(none.api.travel('z'), { code: 'turn_in_progress', details: {} });
  }
  const old = createApi({ fetchImpl: async () => refuse({}) });    // an older server has no view: as it always was
  await assert.rejects(old.travel('z'), { retryAfter: 7, details: { turn_id: 't_b' } });
});

test('a stream nobody compared is not read, and from then on none is opened: what follows it polls, between two of the session', async () => {
  const s = lossy();
  s.lost = true;
  await assert.rejects(s.api.turnEvents('t'), { code: 'view_unchecked' });
  assert.deepEqual(s.asked.splice(0), ['GET /turns/t/events v']);
  await assert.rejects(s.api.turnEvents('t'), { code: 'view_unchecked' });
  await s.api.getTurn('t');
  assert.deepEqual(s.asked, ['session', 'GET /turns/t', 'session']);
});

test('a write answered 2xx without the header is done: it is not sent again, and what it did is read', async () => {
  const read = { 'GET /me': { me: { state_version: 7 } }, 'GET /turns?limit=20': { items: [{ id: 't_9', client_turn_id: 'other' }, { id: 't_1', client_turn_id: 'mine' }] },
    'GET /support/messages?limit=20': { items: [{ id: 'm_1', text: '問' }, { id: 'm_2', text: '問' }] } };
  const answer = (method, path) => read[`${method} ${path}`] ?? { from: 'the write' };
  const cases = [
    [(api) => api.postTurn('mine', 'x'), 'POST /turns', { turn: { id: 't_1', client_turn_id: 'mine' } }],
    [(api) => api.travel('z'), 'POST /travel', { me: { state_version: 7 } }],
    [(api) => api.setConsent(true), 'PUT /me/consent', { me: { state_version: 7 } }],
    [(api) => api.postSupport('mine', '問'), 'POST /support/messages', { message: { id: 'm_2', text: '問' } }],
    [(api) => api.createCharacter('甲'), 'POST /character', null],
    [(api) => api.cancelTurn('t'), 'DELETE /turns/t', null],
  ];
  for (const [write, line, data] of cases) {
    const s = lossy({ answer });
    s.lost = true;
    assert.deepEqual((await write(s.api)).data, data, line);
    assert.equal(s.asked.filter((x) => x.startsWith(line)).length, 1, line);
  }
});

test('such a write whose outcome cannot be read is not repeated by itself, and keeps its id', async () => {
  const s = lossy({ answer: (method, path) => (method === 'GET' ? new Response('', { status: 502 }) : {}) });
  s.lost = true;
  const ids = [];
  const sends = createSends({ newId: () => `id${ids.length}`, sleep: async () => {} });
  const submit = (action) => { const x = sends.press(action); return sends.run(x, { post: (how) => { ids.push(x.id); return s.api.postTurn(x.id, action, how); } }); };
  await assert.rejects(submit('走'), { code: 'view_unchecked' });
  assert.deepEqual(ids, ['id0']);
  assert.equal(sends.uncertain('走'), true);
  await submit('走').catch(() => {});                   // the player presses again: the same id
  assert.deepEqual(new Set(ids), new Set(['id0']));
});

test('together: calls that come at once are one, a later one is another', async () => {
  let n = 0;
  const call = together(() => { n += 1; }, 5);
  call(); call();
  assert.equal(n, 0);
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(n, 1);
  call();
  await new Promise((r) => setTimeout(r, 15));
  assert.equal(n, 2);
});

test('R7: crossing views requires the same player and generation, and a new view to send', () => {
  const bound = { player_id: 'a', view: 'v1', character_generation: 'a'.repeat(32) };
  const next = { ...bound, view: 'v2' };
  assert.equal(isSameSession(bound, next), true);
  for (const change of [{ player_id: 'b' }, { character_generation: 'b'.repeat(32) },
    { character_generation: undefined }, { view: undefined }, { view: '' }]) {
    assert.equal(isSameSession(bound, { ...next, ...change }), false);
  }
});

test('R7: an unchecked private read must still be bracketed by the very same view', async () => {
  let reads = 0;
  const mark = 'a'.repeat(32);
  const api = createApi({ guard: { lost: true },
    sameSession: async () => { api.setView(++reads === 1 ? 'v1' : 'v2', mark); return true; },
    fetchImpl: async () => new Response('{"items":[]}', { headers: JSON_TYPE }) });
  api.setView('v1', mark);
  await assert.rejects(api.listTurns(), { network: true });
  assert.equal(reads, 2);
});
