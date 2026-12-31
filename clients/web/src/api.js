// The /play/v1 HTTP client (RFC-0004). Same origin, cookie session (HttpOnly; this code never sees it), and the
// CSRF value from GET /session kept only in memory. Nothing here touches localStorage or sessionStorage.

import { consentBody } from './consent.js';

export const API_BASE = '/play/v1';
export const LOGIN_PATH = `${API_BASE}/auth/login`;

/** An error from /play. `network` is true when no usable §2.9 JSON error came back (connection or proxy); `silent`: nothing at all, in all the time there was. */
export class ApiError extends Error {
  constructor({ status = 0, code = 'network', message = '', requestId = null, retryAfter = null, details = {},
    network = false, silent = false } = {}) {
    super(message || code);
    this.name = 'ApiError';
    this.status = status;
    this.code = code;
    this.requestId = requestId;
    this.retryAfter = retryAfter;
    this.details = details || {};
    this.network = network || silent;
    this.silent = silent;
  }
}

/**
 * `ask(signal)`, given up after `ms`: then it is told to end, and whoever waits hears what no answer at all would be
 * (`network`), whether it ends or not. `signal`: ends it too. Nothing it began goes on once this is over.
 */
export async function within(ms, ask, signal = null) {
  signal?.throwIfAborted();
  const own = new AbortController();
  const given = new Promise((_, no) => { own.signal.addEventListener('abort', () => no(own.signal.reason), { once: true }); });
  const end = () => own.abort(signal.reason);
  signal?.addEventListener('abort', end, { once: true });
  const timer = setTimeout(() => own.abort(new ApiError({ silent: true })), ms);
  const asked = (async () => ask(own.signal))();
  asked.catch(() => {});
  given.catch(() => {});
  try { return await Promise.race([asked, given]); } finally { clearTimeout(timer); signal?.removeEventListener('abort', end); own.abort(); }
}

function parseRetryAfter(value) {
  if (value === null || value === undefined || value === '') return null;
  const n = Number(value);
  return Number.isFinite(n) && n >= 0 ? Math.ceil(n) : null;
}

function isJson(response) {
  return /^application\/json\b/i.test(response.headers.get('Content-Type') || '');
}

/** Build an ApiError from a non-2xx response. Non-JSON bodies (pre-routing checks, the proxy) are network errors. */
export async function errorFromResponse(response) {
  const headerRetry = parseRetryAfter(response.headers.get('Retry-After'));
  if (isJson(response)) {
    let body = null;
    try { body = await response.json(); } catch { body = null; }
    const e = body && typeof body === 'object' ? body.error : null;
    if (e && typeof e === 'object' && typeof e.code === 'string') {
      return new ApiError({
        status: response.status, code: e.code, message: typeof e.message === 'string' ? e.message : '',
        requestId: e.request_id || response.headers.get('X-Request-Id'),
        retryAfter: parseRetryAfter(e.retry_after) ?? headerRetry, details: e.details,
      });
    }
  } else {
    try { await response.body?.cancel(); } catch { /* nothing to drain */ }
  }
  return new ApiError({ status: response.status, code: 'network', network: true, retryAfter: headerRetry,
    requestId: response.headers.get('X-Request-Id') });
}

function isAbort(err) {
  return err && (err.name === 'AbortError' || err.name === 'TimeoutError');
}

/** An answer that comes in when nobody waits for it any more is not given: what asked for it is over. */
export function throwIfOver(signal) {
  if (signal?.aborted) throw signal.reason ?? new DOMException('Aborted', 'AbortError');
}

/** Read the optional RateLimit-* headers (§2.8); null when the server does not send them. */
export function rateLimitFrom(headers) {
  const limit = headers?.get?.('RateLimit-Limit');
  const remaining = headers?.get?.('RateLimit-Remaining');
  if (limit === null || limit === undefined || remaining === null || remaining === undefined) return null;
  return { limit: Number(limit), remaining: Number(remaining), reset: Number(headers.get('RateLimit-Reset') ?? 0) };
}

/** How long one request may take, to the last byte of its answer: then it is as if none had come. (A stream: turns.js.) */
export const READ_MS = 10000;
export const WRITE_MS = 20000;

/**
 * `signal` ends every request that brings no signal of its own. No request is waited for without an end (`readMs`, `writeMs`). `renewSession` is asked when a write is refused with
 * `csrf_failed` (nothing has happened yet): true means the same player is still signed in and the CSRF value is the
 * current one, and the write is sent once more; false gives the refusal to the caller. Without it nothing is sent twice.
 * A session that cannot be read then says nothing about the write: it fails as unreachable; one that is not there any
 * more (401, not_member) is the failure of the write. `beforeWrite` is waited for before a write leaves; `beforeResend`
 * (of one request) before it is sent the second time.
 *
 * After every wait it is looked first whether anybody still waits (`over`): the page or the connection that ended (`signal`),
 * or the one that gave this request up. Then the failure is the reason of that, whatever else went wrong meanwhile; a time
 * that ran out has "no answer" as its reason (`within`). Only then: 401 and not_member as themselves, and `network`.
 *
 * The view: a newer server names, in `/session` and `/me`, whose private state its answers are (`view`, opaque). Once
 * setView() has it, every request and stream says so (X-Seed-View), and the server refuses with `409 view_changed`,
 * doing nothing. A confirmed sign-in of the same character permits one retry, except for logout. Otherwise
 * `viewChanged` hears of the refusal. Only GET /session goes without: it asks what the view is now.
 *
 * Such a server also says that it compared the view (X-Seed-View-Checked: 1). A 2xx without it means that something on the
 * way takes the header away, and that the server guarded nothing: that answer is not given. From then on (`guard.lost`,
 * which the clients of one page share) requests go without a view, and every private read is proven here instead, as for
 * a server that has none: GET /session names the view this page is bound to before it and after it (`sameSession`, or
 * `renewSession`, reads it and compares). A refusal without the header is known by its status and code alone: its details
 * and its limits may be somebody else's. A write that was
 * answered 2xx has been done, for this sign-in (its CSRF value): it is not sent again, what it did is read. When that
 * cannot be read either, the error carries `writeReceived`: the write succeeded. Authentication errors keep their
 * status and code; an unavailable read gives `view_unchecked`.
 */
export function createApi({ fetchImpl = (...a) => globalThis.fetch(...a), base = API_BASE, signal: life = undefined,
  renewSession = null, beforeWrite = null, sameSession = renewSession, viewChanged = null,
  guard = { lost: false }, readMs = READ_MS, writeMs = WRITE_MS, logWarning = (text) => console.warn('[play]', text) } = {}) {
  let csrf = null;
  let view = null, generation = null;
  const checked = new WeakMap(); // /me replies to guarded requests may outlive a sign-in.
  let accepts = new Set();                                    // what this server takes beyond an older one (session.js readSession)

  /** What asked is over: this is said before anything that was learned meanwhile. */
  const over = (signal) => { throwIfOver(life); throwIfOver(signal); };
  /** `ask()`, and after it, however it ended, whether anybody still waits. */
  async function still(signal, ask) {
    try { return await ask(); } finally { over(signal); }
  }

  /** The answer to one request, once its headers are there. */
  const answered = (path, init) => still(init.signal, async () => {
    try { return await fetchImpl(base + path, init); } catch (err) { throw isAbort(err) ? err : new ApiError({ network: true }); }
  });

  const viewHeader = (path) => (view !== null && !guard.lost && path !== '/session' ? { 'X-Seed-View': view } : {});
  async function refusal(response, method, path, signal, busy = null) {
    let err = await still(signal, () => errorFromResponse(response));
    // Older servers used server_busy for this one refusal after the session had already ended.
    if (path === '/auth/logout' && err.status === 503 && err.code === 'server_busy'
      && err.message === '你已登出，但伺服器暫時無法記錄，會自動重試。') err.code = 'logged_out_unsaved';
    if (view !== null && path !== '/session' && !err.network && !isChecked(response)) {
      const { status, code } = err;
      err = new ApiError({ status, code });
      if (busy?.code === code) {                              // what is in the way is read instead, as this player's own
        const id = await still(signal, () => busy.read().catch((failure) => { if (failure instanceof ApiError) return null; throw failure; }));
        if (typeof id === 'string') err.details = { [busy.key]: id };
      }
    }
    if (err.code === 'view_changed') {
      if (generation && sameSession && path !== '/session' && err.status === 409 && await still(signal, () => sameSession())) {
        err.renewed = true;
      } else viewChanged?.(method, path, err.status);
    }
    return err;
  }

  const isChecked = (response) => response.headers.get('X-Seed-View-Checked') === '1';
  /** Whether the server compared the view a 2xx answers. If not: nothing of it is used, and nobody relies on views again. */
  function isGuarded(response, headers) {
    if (!('X-Seed-View' in headers) || isChecked(response)) return true;
    response.body?.cancel().catch(() => {});
    if (!guard.lost) logWarning('X-Seed-View is lost between here and the server; the session is read around every private read instead');
    guard.lost = true;
    return false;
  }

  /** A read nobody guards: given only between two answers of GET /session that both name the view this page is bound to. */
  async function proven(path, options) {
    const same = async () => { if (!await still(options?.signal, async () => sameSession?.())) throw new ApiError({ network: true }); };
    await same();
    const before = view;
    const res = await send('GET', path, options);
    await same();
    if (before !== view) throw new ApiError({ network: true });
    return res;
  }

  /** What a write did, whose answer is not used: `read()` as its answer. It is never sent again for this. */
  async function outcome(status, read, signal) {
    // A request's own deadline can win the race in within() while the read is still pending.
    const deadline = () => {
      if (signal.reason instanceof ApiError && signal.reason.network) signal.reason.writeReceived = true;
    };
    if (signal !== life) signal?.addEventListener('abort', deadline, { once: true });
    try {
      const data = await still(signal, async () => {
        try { return await read?.() ?? null; } catch (err) {
          if (err instanceof ApiError && (err.network || err.status === 429 || err.status >= 500)) {
            err = new ApiError({ status, code: 'view_unchecked', retryAfter: err.retryAfter });
          }
          if (err instanceof ApiError || isAbort(err)) err.writeReceived = true;
          throw err;
        }
      });
      return { status, data, headers: new Headers() };
    } finally {
      signal?.removeEventListener('abort', deadline);
    }
  }

  // Consent does not advance state_version. A status or movement request already in flight when the answer
  // was saved may still have a useful location, but cannot tell us what the player chose afterwards.
  let saved = null;
  async function withPlayer(method, path, options) {
    const before = saved;
    const result = await request(method, path, options);
    const me = result.data?.me;
    if (method === 'PUT') saved = { consent: (me ?? result.data)?.consent };
    else if (before !== saved && me && !(me.consent?.current_version > saved.consent?.current_version)) {
      me.consent = saved.consent;
    }
    return result;
  }

  async function request(method, path, { beforeResend = null, ...options } = {}) {
    if (method === 'GET' && guard.lost && view !== null && path !== '/session') return proven(path, options);
    const { signal } = options;
    if (method !== 'GET') await still(signal, async () => beforeWrite?.());
    try {
      return await send(method, path, options);
    } catch (err) {
      if (err?.renewed && !err.writeReceived && path !== '/auth/logout') {
        await still(signal, async () => beforeResend?.());
        return send(method, path, options);
      }
      if (!renewSession || method === 'GET' || !(err instanceof ApiError) || err.writeReceived || err.code !== 'csrf_failed') throw err;
      const same = await still(signal, () => renewSession().catch((failure) => {
        if (!(failure instanceof ApiError) || failure.status === 401 || failure.code === 'not_member') throw failure;
        throw new ApiError({ network: true, retryAfter: failure.retryAfter });
      }));
      if (!same) throw err;
      await still(signal, async () => beforeResend?.());
      return send(method, path, options);
    }
  }

  /** Of a send of the player's (sends.js): `leaving()` in the moment it goes, which throws when it is not to; `heard(err)` when it failed. */
  async function send(method, path, { leaving = null, heard = null, ...options } = {}) {
    if (!leaving) return timed(method, path, options);
    try { return await timed(method, path, options, leaving); } catch (err) { heard?.(err); throw err; }
  }
  async function timed(method, path, { signal = life, received, ...options }, leaving = null) {
    let status;
    // A timeout can win either race (this request or sends.js) while the fallback read is still pending.
    const accepted = (code) => { status = code; received?.(code); };
    try {
      return await within(method === 'GET' ? readMs : writeMs, (own) => ask(method, path, { ...options, signal: own }, leaving, accepted), signal);
    } catch (err) {
      if (status && err?.silent) throw Object.assign(new ApiError({ status, code: 'view_unchecked' }), { writeReceived: true });
      throw err;
    }
  }
  /** `after`: reads what a write did, in the shape of its answer. `busy`: reads what a refusal was about, { code, key, read }. */
  async function ask(method, path, { body, signal, after = null, busy = null }, leaving, accepted) {
    const mark = generation;
    const headers = { Accept: 'application/json', ...viewHeader(path) };
    const init = { method, headers, credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal };
    if (body !== undefined) {
      init.body = JSON.stringify(typeof body === 'function' ? body() : body);
      headers['Content-Type'] = 'application/json';
    }
    if ((method === 'POST' || method === 'PUT' || method === 'DELETE') && csrf) headers['X-Seed-CSRF'] = csrf;
    leaving?.();
    const response = await answered(path, init);
    if (!response.ok) throw await refusal(response, method, path, signal, busy);
    throwIfOver(signal);
    if (!isGuarded(response, headers)) {
      if (method === 'GET') return proven(path, { signal });
      accepted(response.status);
      return outcome(response.status, after, signal);
    }
    let data = null;
    if (response.status !== 204) {
      if (!isJson(response)) throw new ApiError({ status: response.status, network: true });
      data = await still(signal, () => response.json().catch(() => { throw new ApiError({ status: response.status, network: true }); }));
    }
    if (mark && headers['X-Seed-View'] && data?.me?.view === headers['X-Seed-View']) checked.set(data.me, mark);
    return { status: response.status, data, headers: response.headers };
  }

  /** Open an SSE stream; resolves to the Response once headers arrive, or throws an ApiError. */
  async function openStream(path, { lastEventId = null, signal = life } = {}) {
    if (guard.lost && view !== null) throw new ApiError({ code: 'view_unchecked' });
    const headers = { Accept: 'text/event-stream', ...viewHeader(path) };
    if (lastEventId !== null && lastEventId !== undefined && lastEventId !== '') headers['Last-Event-ID'] = String(lastEventId);
    const response = await answered(path, { method: 'GET', headers, credentials: 'same-origin', cache: 'no-store', redirect: 'error', signal });
    if (!response.ok) throw await refusal(response, 'GET', path, signal);
    // Nobody says whose stream it is: it is not read. What follows it polls instead, each read between two of the session
    if (!isGuarded(response, headers)) throw new ApiError({ code: 'view_unchecked' });
    if (!/^text\/event-stream\b/i.test(response.headers.get('Content-Type') || '')) {
      await still(signal, async () => response.body?.cancel().catch(() => {}));
      throw new ApiError({ status: response.status, network: true });
    }
    return response;
  }

  const meNow = async () => (await request('GET', '/me')).data;
  async function afterWithdrawal() {
    try { return await meNow(); } catch (err) {
      // A successful withdrawal needs no character. Confirm the session after the failed read, too.
      if (err instanceof ApiError && err.status === 404 && err.code === 'no_character' && await sameSession?.()) return { me: null };
      throw err;
    }
  }
  const turnNow = { code: 'turn_in_progress', key: 'turn_id', read: async () => (await meNow())?.me?.active_turn };
  const messageNow = { code: 'message_in_progress', key: 'message_id',
    read: async () => (await request('GET', '/support/messages?limit=20')).data?.items?.findLast((m) => m?.status === 'pending')?.id };
  /** What a list says of something just sent: the item `pick` finds in it, as `name`. */
  const sent = (path, name, pick) => async () => {
    const { data } = await request('GET', path);
    const item = pick(Array.isArray(data?.items) ? data.items : []);
    if (typeof item?.id !== 'string') throw new ApiError({ network: true });
    return { [name]: item };
  };

  const enc = encodeURIComponent;
  const query = (params) => {
    const parts = Object.entries(params).filter(([, v]) => v !== null && v !== undefined && v !== '')
      .map(([k, v]) => `${enc(k)}=${enc(String(v))}`);
    return parts.length ? `?${parts.join('&')}` : '';
  };

  return {
    setCsrf(value) { csrf = typeof value === 'string' && value ? value : null; },
    hasCsrf() { return csrf !== null; },
    setView(value, mark) {
      view = typeof value === 'string' && value ? value : null;
      generation = typeof mark === 'string' && mark ? mark : null;
    },
    checkedFor(me, mark) { return Boolean(mark && checked.get(me) === mark); },
    setAccepts(list) { accepts = new Set(list); },
    accepts: (what) => accepts.has(what),
    /** Whether a private read is proven to be this player's before it is given: by the server's view, or here. */
    hasView() { return view !== null; },
    request,
    openStream,
    getSession: (o) => request('GET', '/session', o),
    logout: () => request('POST', '/auth/logout'),
    getCharacter: () => request('GET', '/character'),
    createCharacter: (name, appearance) =>
      request('POST', '/character', { body: appearance ? { name, appearance } : { name } }),
    getMe: (o) => withPlayer('GET', '/me', o),
    /** `version`: of the notice the player read. */
    setConsent: async (collect, version = null) => withPlayer('PUT', '/me/consent',
      { body: consentBody(collect, accepts.has('consent_version') ? version : null), after: collect ? meNow : afterWithdrawal }),
    /** `from`: where the page has them, when they are not to be moved from anywhere else (another device: 409 zone_changed). */
    travel: (zoneId, from = null) => withPlayer('POST', '/travel', { body: { zone_id: zoneId, ...(from && accepts.has('travel_from') ? { from_zone: from } : {}) }, after: meNow, busy: turnNow }),
    /** A foe of the 3D scene: the fight with it began, and it is beaten (`play.hunts`). */
    hunt: (foe) => request('POST', '/hunts', { body: { foe } }),
    huntWon: (id) => withPlayer('POST', `/hunts/${enc(id)}/won`, { after: meNow }),
    /** In the 3D scene (`play.loop`): they drank (`id`: the page's own for this one); they went down, after this night at an inn; this is learned. Each may be sent again. */
    drink: (id) => withPlayer('POST', '/drinks', { body: { id }, after: meNow }),
    fell: (night) => withPlayer('POST', '/fell', { body: { night }, after: meNow }),
    learned: (what) => withPlayer('POST', '/learned', { body: { what }, after: meNow }),
    /** `zone`: where the page shows the player. Another device moved them: refused (409 zone_changed), and there is no turn. `staging`: where the characters of a 3D scene stand (bridge.js). */
    postTurn: (clientTurnId, action, { zone = null, staging = null, ...o } = {}) => request('POST', '/turns', { ...o, busy: turnNow,
      body: () => {
        const at = accepts.has('turn_staging') && (typeof staging === 'function' ? staging() : staging);
        return { client_turn_id: clientTurnId, action, ...(zone && accepts.has('turn_zone') ? { zone } : {}), ...(at ? { staging: at } : {}) };
      },
      after: sent('/turns?limit=20', 'turn', (items) => items.find((t) => t?.client_turn_id === clientTurnId)) }),
    getTurn: (id, o) => request('GET', `/turns/${enc(id)}`, o),
    listTurns: ({ limit = 20, before = null, ...o } = {}) => request('GET', `/turns${query({ limit, before })}`, o),
    cancelTurn: (id) => request('DELETE', `/turns/${enc(id)}`),
    turnEvents: (id, o) => openStream(`/turns/${enc(id)}/events`, o),
    getWorld: () => request('GET', '/world'),
    getNpcs: () => request('GET', '/npcs'),
    getAnnouncements: ({ after = null, limit = 20 } = {}) => request('GET', `/announcements${query({ after, limit })}`),
    postSupport: (clientMessageId, text, o) =>
      request('POST', '/support/messages', { ...o, body: { client_message_id: clientMessageId, text }, busy: messageNow,
        after: sent('/support/messages?limit=20', 'message',      // (oldest first; one waits for its reply at a time)
          (items) => items.findLast((m) => m?.text === text.trim().normalize('NFC'))) }),
    listSupport: ({ after = null, limit = 20 } = {}) => request('GET', `/support/messages${query({ after, limit })}`),
    getSupportMessage: (id, o) => request('GET', `/support/messages/${enc(id)}`, o),
    supportEvents: (id, o) => openStream(`/support/messages/${enc(id)}/events`, o),
  };
}
