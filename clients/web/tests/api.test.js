import { test } from 'node:test';
import assert from 'node:assert/strict';
import { createApi, ApiError, errorFromResponse, rateLimitFrom } from '../src/api.js';

function recorder(respond) {
  const calls = [];
  const fetchImpl = async (url, init) => {
    calls.push({ url, ...init, headers: { ...init.headers } });
    return respond(url, init);
  };
  return { calls, fetchImpl };
}
const json = (status, body, headers = {}) => new Response(body === null ? null : JSON.stringify(body),
  { status, headers: { 'Content-Type': 'application/json; charset=utf-8', ...headers } });

test('GET sends no CSRF; POST and DELETE send X-Seed-CSRF once the session gave one', async () => {
  const { calls, fetchImpl } = recorder((url) => (url.endsWith('/session')
    ? json(200, { session: { csrf: 'c-123' } }) : url.includes('/turns/') ? new Response(null, { status: 204 })
      : json(202, { turn: { id: 't', status: 'queued' } })));
  const api = createApi({ fetchImpl });
  await api.postTurn('u1', 'x');
  assert.equal(calls[0].headers['X-Seed-CSRF'], undefined, 'no CSRF before the session is known');
  const { data } = await api.getSession();
  api.setCsrf(data.session.csrf);
  await api.getMe().catch(() => {});
  await api.postTurn('u2', '看看');
  await api.cancelTurn('t_1');
  const [, session, me, post, del] = calls;
  assert.equal(session.headers['X-Seed-CSRF'], undefined);
  assert.equal(me.headers['X-Seed-CSRF'], undefined);
  assert.equal(post.headers['X-Seed-CSRF'], 'c-123');
  assert.equal(del.headers['X-Seed-CSRF'], 'c-123');
  assert.equal(del.method, 'DELETE');
  assert.equal(del.body, undefined, 'DELETE has no body');
  assert.equal(post.headers['Content-Type'], 'application/json');
  assert.deepEqual(JSON.parse(post.body), { client_turn_id: 'u2', action: '看看' });
  for (const c of calls) {
    assert.equal(c.credentials, 'same-origin');
    assert.equal(c.cache, 'no-store');
    assert.ok(c.url.startsWith('/play/v1/'), c.url);
    assert.equal(c.headers.Authorization, undefined);
  }
});

test('all endpoints use the RFC paths; ids and cursors are URL-encoded', async () => {
  const { calls, fetchImpl } = recorder(() => json(200, {}));
  const api = createApi({ fetchImpl });
  await api.listTurns({ limit: 20, before: 13 });
  await api.listTurns();
  await api.getTurn('t/../x');
  await api.getAnnouncements({ after: 'c 9&x', limit: 20 });
  await api.listSupport({ limit: 20 });
  await api.getWorld();
  await api.getCharacter();
  await api.createCharacter('艾琳', '');
  await api.createCharacter('艾琳', '斗篷');
  await api.postSupport('m1', 'hi');
  await api.getSupportMessage('m/1');
  assert.deepEqual(calls.map((c) => `${c.method} ${c.url}`), [
    'GET /play/v1/turns?limit=20&before=13',
    'GET /play/v1/turns?limit=20',
    'GET /play/v1/turns/t%2F..%2Fx',
    'GET /play/v1/announcements?after=c%209%26x&limit=20',
    'GET /play/v1/support/messages?limit=20',
    'GET /play/v1/world',
    'GET /play/v1/character',
    'POST /play/v1/character',
    'POST /play/v1/character',
    'POST /play/v1/support/messages',
    'GET /play/v1/support/messages/m%2F1',
  ]);
  assert.deepEqual(JSON.parse(calls[7].body), { name: '艾琳' }, 'empty appearance is omitted');
  assert.deepEqual(JSON.parse(calls[8].body), { name: '艾琳', appearance: '斗篷' });
  assert.deepEqual(JSON.parse(calls[9].body), { client_message_id: 'm1', text: 'hi' });
});

test('§2.9 JSON errors become ApiError with code, request id, retry_after and details', async () => {
  const api = createApi({ fetchImpl: async () => json(409, { error: { code: 'turn_in_progress', message: '已有回合',
    request_id: 'r_1', details: { turn_id: 't_7' } } }) });
  await assert.rejects(api.postTurn('u', 'a'), (e) => e instanceof ApiError && e.status === 409
    && e.code === 'turn_in_progress' && e.requestId === 'r_1' && e.details.turn_id === 't_7' && !e.network);
  const limited = await errorFromResponse(json(429, { error: { code: 'rate_limited_minute', message: '', request_id: 'r', retry_after: 12 } }));
  assert.equal(limited.retryAfter, 12);
  const header = await errorFromResponse(json(503, { error: { code: 'zone_busy', message: '', request_id: 'r' } }, { 'Retry-After': '7' }));
  assert.equal(header.retryAfter, 7);
});

test('non-JSON error bodies (pre-routing checks, the proxy) are connection errors', async () => {
  for (const response of [
    new Response('Forbidden origin\n', { status: 403, headers: { 'Content-Type': 'text/plain' } }),
    new Response('<html>Bad Gateway</html>', { status: 502, headers: { 'Content-Type': 'text/html' } }),
    new Response('{not json', { status: 500, headers: { 'Content-Type': 'application/json' } }),
    json(500, { nope: true }),
  ]) {
    const e = await errorFromResponse(response);
    assert.equal(e.network, true);
    assert.equal(e.code, 'network');
  }
});

test('a failed fetch is a network ApiError; an abort stays an abort', async () => {
  const api = createApi({ fetchImpl: async () => { throw new TypeError('Failed to fetch'); } });
  await assert.rejects(api.getMe(), (e) => e instanceof ApiError && e.network);
  const aborting = createApi({ fetchImpl: async () => { throw new DOMException('x', 'AbortError'); } });
  await assert.rejects(aborting.getMe(), (e) => e.name === 'AbortError');
});

test('a 2xx that is not JSON is a protocol (network) error; 204 has no data', async () => {
  const api = createApi({ fetchImpl: async () => new Response('<html>', { status: 200, headers: { 'Content-Type': 'text/html' } }) });
  await assert.rejects(api.getMe(), (e) => e.network);
  const ok = createApi({ fetchImpl: async () => new Response(null, { status: 204 }) });
  assert.deepEqual((await ok.logout()).data, null);
});

test('streams ask for text/event-stream, send Last-Event-ID when resuming, and check the content type', async () => {
  const { calls, fetchImpl } = recorder(() => new Response('data: x\n\n', { status: 200, headers: { 'Content-Type': 'text/event-stream; charset=utf-8' } }));
  const api = createApi({ fetchImpl });
  await api.turnEvents('t_1');
  await api.turnEvents('t_1', { lastEventId: 4 });
  await api.supportEvents('m_1', { lastEventId: 0 });
  assert.equal(calls[0].url, '/play/v1/turns/t_1/events');
  assert.equal(calls[0].headers.Accept, 'text/event-stream');
  assert.equal(calls[0].headers['Last-Event-ID'], undefined);
  assert.equal(calls[1].headers['Last-Event-ID'], '4');
  assert.equal(calls[2].url, '/play/v1/support/messages/m_1/events');
  assert.equal(calls[2].headers['Last-Event-ID'], '0');
  const wrong = createApi({ fetchImpl: async () => json(200, {}) });
  await assert.rejects(wrong.turnEvents('t'), (e) => e.network);
  const notFound = createApi({ fetchImpl: async () => json(404, { error: { code: 'turn_not_found', message: '', request_id: 'r' } }) });
  await assert.rejects(notFound.turnEvents('t'), (e) => e.code === 'turn_not_found' && e.status === 404);
});

test('rateLimitFrom reads RateLimit-* only when present', () => {
  assert.equal(rateLimitFrom(new Headers()), null);
  assert.deepEqual(rateLimitFrom(new Headers({ 'RateLimit-Limit': '6', 'RateLimit-Remaining': '4', 'RateLimit-Reset': '30' })),
    { limit: 6, remaining: 4, reset: 30 });
});

test('setCsrf(null) forgets the value (logout, expiry)', async () => {
  const { calls, fetchImpl } = recorder(() => new Response(null, { status: 204 }));
  const api = createApi({ fetchImpl });
  api.setCsrf('abc');
  assert.equal(api.hasCsrf(), true);
  api.setCsrf(null);
  await api.logout();
  assert.equal(calls[0].headers['X-Seed-CSRF'], undefined);
});

test('travel: POST /travel with the zone id and the CSRF value; its errors are ApiErrors', async () => {
  const { calls, fetchImpl } = recorder((url, init) => {
    const body = JSON.parse(init.body);
    if (body.zone_id === 'busy') return json(409, { error: { code: 'turn_in_progress', message: 'm', request_id: 'r_1', details: { turn_id: 't_1' } } });
    if (body.zone_id === 'nowhere') return json(422, { error: { code: 'invalid_destination', message: 'm', request_id: 'r_2' } });
    return json(200, { me: { location: { zone: body.zone_id } } });
  });
  const api = createApi({ fetchImpl });
  api.setCsrf('c-9');
  const { data } = await api.travel('zone-002');
  assert.equal(data.me.location.zone, 'zone-002');
  assert.equal(calls[0].method, 'POST');
  assert.equal(calls[0].url, '/play/v1/travel');
  assert.equal(calls[0].headers['X-Seed-CSRF'], 'c-9');
  assert.deepEqual(JSON.parse(calls[0].body), { zone_id: 'zone-002' });
  await assert.rejects(api.travel('busy'), (e) => e instanceof ApiError && e.status === 409 && e.code === 'turn_in_progress'
    && e.details.turn_id === 't_1');
  await assert.rejects(api.travel('nowhere'), (e) => e instanceof ApiError && e.status === 422 && e.code === 'invalid_destination');
});

test('the life of the requests ends while an answer is read: it is not given, and nobody hears of its view_changed', async () => {
  for (const [status, body] of [[200, { me: {} }], [409, { error: { code: 'view_changed', message: '' } }]]) {
    const life = new AbortController();
    const heard = [];
    const answer = new Response(null, { status, headers: { 'Content-Type': 'application/json' } });
    answer.json = async () => { life.abort(); return body; };
    const api = createApi({ signal: life.signal, fetchImpl: async () => answer, viewChanged: (method) => heard.push(method) });
    await assert.rejects(api.getMe(), (e) => e.name === 'AbortError');
    assert.deepEqual(heard, []);
  }
});

test('view_changed is heard with the method that was refused', async () => {
  const heard = [];
  const refuse = async () => new Response(JSON.stringify({ error: { code: 'view_changed', message: '' } }), { status: 409, headers: { 'Content-Type': 'application/json' } });
  const api = createApi({ fetchImpl: refuse, viewChanged: (method) => heard.push(method) });
  for (const ask of [() => api.getMe(), () => api.travel('z'), () => api.turnEvents('t_1', {})]) await assert.rejects(ask(), { code: 'view_changed' });
  assert.deepEqual(heard, ['GET', 'POST', 'GET']);
});
