// Following a turn to its end (sending one is sends.js): over SSE, reconnecting with Last-Event-ID, and falling back to
// polling GET /turns/{id} (§2.7). No DOM, no globals: every effect (HTTP, timers, ids) is passed in, so this is tested
// directly with node --test.

import { ApiError } from './api.js';
import { parseEventData, readSse } from './sse.js';

export const TURN_EVENTS = new Set(['queued', 'started', 'held', 'commit_unknown', 'narration', 'committed', 'voided', 'corrected']);
export const TURN_TERMINAL = new Set(['committed', 'voided']);
export const SUPPORT_EVENTS = new Set(['reply', 'done', 'failed']);
export const SUPPORT_TERMINAL = new Set(['done', 'failed']);

/** Errors after which the same request may simply be sent again (the server did not or may not have acted). */
export function isRetryable(err) {
  if (!(err instanceof ApiError)) return false;
  if (err.network) return true;                                   // no answer, or a non-JSON answer (proxy)
  if (err.status === 500 && err.code === 'internal') return true; // unknown outcome; the id makes it safe
  return err.status === 503 && (err.code === 'server_busy' || err.code === 'zone_busy');
}

/** Why the server is busy, when it says so and it is known here (§2.9 `details.reason`), or null. */
const REASONS = new Set(['last_turn', 'full', 'maintenance']);
export const busyReason = (err) => (err?.status === 503 && err.code === 'server_busy' && REASONS.has(err.details?.reason) ? err.details.reason : null);
/** Why the same is sent again: `network`, the reason a busy server gave, or the code of the refusal. */
export const whyAgain = (err) => (err?.network ? 'network' : busyReason(err) ?? err?.code ?? null);

/** How long a turn is written before that is said, and said once more. */
export const SLOW_MS = Object.freeze([20000, 45000]);
/**
 * To be told, after everything that happens, whether a turn is being written now: from when it is, `say(1)`, `say(2)`, once
 * each after `at`, unless it ends before.
 */
export function createSlowWatch({ sleep, say, at = SLOW_MS }) {
  let own = null;
  return (writing) => {
    if (writing === (own !== null)) return;
    own?.abort();
    own = writing ? new AbortController() : null;
    const signal = own?.signal;
    if (signal) at.forEach((ms, i) => sleep(ms, signal).then(() => { if (!signal.aborted) say(i + 1); }, () => {}));
  };
}

/** Wait before resend `attempt` (1-based): exponential from `base`, capped, never shorter than Retry-After. */
export function backoffDelay(attempt, retryAfterSeconds = null, { base = 1000, cap = 8000 } = {}) {
  const exp = Math.min(cap, base * 2 ** Math.max(0, attempt - 1));
  const floor = Number.isFinite(retryAfterSeconds) && retryAfterSeconds > 0 ? retryAfterSeconds * 1000 : 0;
  return Math.max(exp, floor);
}

/** A failure that does not say whether the server took the request, or (view_unchecked) what became of it. */
export const leavesItOpen = (err) => err instanceof ApiError && (err.writeReceived || err.network || err.status === 500 || err.code === 'view_unchecked');
/** A read that has to be answered: a temporary failure (or a limit) waits and asks again. Anything else is thrown. */
export async function readPatiently(ask, sleep, { cap = 30000 } = {}) {
  for (let attempt = 1; ; attempt += 1) {
    try {
      return await ask();
    } catch (err) {
      if (!isRetryable(err) && !(err instanceof ApiError && err.status === 429)) throw err;
      await sleep(backoffDelay(attempt, err.retryAfter, { cap }));
    }
  }
}

/**
 * Build the stream() that followStream() wants from open({ lastEventId, signal }) → Response. A connection
 * that goes quiet for `idleMs` (the server pings every 15 s) is cut and reported as a drop, so a silently dead
 * connection is made again, and said to be, instead of "still writing".
 */
export const IDLE_MS = 20000;
const OPEN_MS = 10000;                  // until the server has answered at all
export function sseStream(open, { idleMs = IDLE_MS, openMs = Math.min(OPEN_MS, idleMs), read = readSse } = {}) {
  return async ({ lastEventId, signal, onEvent, onOpen = () => {} }) => {
    const inner = new AbortController();
    const relay = () => inner.abort(signal.reason);
    if (signal) {
      if (signal.aborted) throw signal.reason ?? new DOMException('Aborted', 'AbortError');
      signal.addEventListener('abort', relay, { once: true });
    }
    let timer = null;
    let idled = false;
    const arm = (ms = idleMs) => {
      clearTimeout(timer);
      timer = setTimeout(() => { idled = true; inner.abort(new DOMException('Idle', 'AbortError')); }, ms);
    };
    try {
      arm(openMs);
      const response = await open({ lastEventId, signal: inner.signal });
      arm();
      onOpen();
      await read(response, { signal: inner.signal, onComment: () => arm(), onEvent: (ev) => { arm(); onEvent(ev); } });
    } catch (err) {
      if (idled && !signal?.aborted) throw new ApiError({ silent: true });
      throw err;
    } finally {
      clearTimeout(timer);
      signal?.removeEventListener('abort', relay);
    }
  };
}

/** Turn a raw SSE event into `{ type, id, data }` (id a number or null, data an object). */
export function typedEvent(raw) {
  const id = raw.id === '' || raw.id === undefined || raw.id === null ? null : Number(raw.id);
  return { type: raw.event, id: Number.isFinite(id) ? id : null, data: parseEventData(raw) || {} };
}

function isAbort(err) {
  return err && (err.name === 'AbortError' || err.name === 'TimeoutError');
}

/**
 * Follow one stream to a terminal event.
 *  - stream({ lastEventId, signal, onEvent, onOpen }) opens the SSE stream (onOpen: the server has answered) and resolves
 *    when it ends (onEvent gets raw events as the parser emits them); it rejects with ApiError on HTTP errors and on drops.
 *  - poll({ signal }) returns a typed event (or array) describing the current state, terminal or not.
 * Events with an id not above the last one seen are dropped, so a Last-Event-ID replay never doubles anything.
 * A stream that ends in order without a terminal event is not simply taken up again: poll() is asked first, and what it
 * says takes the place of the pieces that came. After `maxReconnects` reconnects, or at once on 429/503/406 (stream limits) and where nobody says whose stream it is (view_unchecked), it polls instead.
 * onConnection says how the server is reached: 'stream' and 'polling' only while it answers, 'reconnecting' from when it
 * does not until it does again, after what it said is told; 'idle' at the end.
 * A poll that fails is repeated later and later, and never before its Retry-After. 401/403/404 are final and rethrown. Resolves with the terminal typed event.
 */
export async function followStream({ stream, poll, onEvent, onConnection = () => {}, sleep, signal = null,
  known = TURN_EVENTS, terminal = TURN_TERMINAL, maxReconnects = 5, pollIntervalMs = 2500 }) {
  let lastId = null;
  let end = null;
  let failures = 0;
  let mode = null;
  const reach = (next) => { if (!signal?.aborted && next !== mode) { mode = next; onConnection(next); } };

  const handle = (ev) => {
    if (end || signal?.aborted) return;
    if (ev.type !== 'held') {                       // (how it is now, sent without an id: the parser gives it the one before)
      if (ev.id !== null && lastId !== null && ev.id <= lastId) return;
      if (ev.id !== null) lastId = ev.id;
    }
    if (!known.has(ev.type)) return;
    onEvent(ev);
    if (terminal.has(ev.type)) end = ev;
  };
  const fatal = (err) => err instanceof ApiError && !err.network && [401, 403, 404].includes(err.status);
  const useless = (err) => err instanceof ApiError && !err.network && ([406, 429, 503].includes(err.status) || err.code === 'view_unchecked');
  const checkAbort = () => { if (signal?.aborted) throw signal.reason ?? new DOMException('Aborted', 'AbortError'); };

  function deliver(snapshot) {
    for (const ev of [].concat(snapshot ?? [])) {
      checkAbort();
      onEvent(ev);
      if (ev.terminal) end = ev;
    }
  }

  /** Ask once how things stand; whether they are over. A failure to answer says nothing. */
  async function look() {
    try {
      deliver(await poll({ signal }));
    } catch (err) {
      checkAbort();
      if (isAbort(err) || fatal(err) || !(err instanceof ApiError)) throw err;
      reach('reconnecting');
    }
    checkAbort();
    return end !== null;
  }

  while (!end && failures <= maxReconnects) {
    checkAbort();
    reach(failures === 0 ? 'stream' : 'reconnecting');
    const again = failures > 0;
    let ended = false;
    try {
      await stream({ lastEventId: lastId, signal, onEvent: (raw) => handle(typedEvent(raw)), onOpen: () => { if (again) reach('stream'); } });
      checkAbort();
      ended = true;
    } catch (err) {
      checkAbort();
      if (isAbort(err)) throw err;
      if (fatal(err)) throw err;
      if (useless(err)) break;
      ended = err.silent === true;
      reach('reconnecting');                        // from now on, not only when the next try begins
    }
    if (end) break;
    if (ended && await look()) break;
    failures += 1;
    if (failures <= maxReconnects) await sleep(backoffDelay(failures, null, { base: 500, cap: 8000 }));
  }

  if (!end) {
    let failed = 0;                                 // in a row: a server in trouble is asked less and less often
    for (;;) {
      checkAbort();
      let snapshot = null;
      let wait = pollIntervalMs;
      try {
        snapshot = await poll({ signal });
        failed = 0;
      } catch (err) {
        checkAbort();
        if (isAbort(err)) throw err;
        if (fatal(err)) throw err;
        failed += 1;
        reach('reconnecting');
        wait = backoffDelay(failed, err?.retryAfter ?? null, { base: pollIntervalMs * 2, cap: 30000 });
      }
      deliver(snapshot);
      if (end) break;
      if (failed === 0) reach('polling');           // (of a turn that is over nothing more is said than its end)
      await sleep(wait);
    }
  }
  reach('idle');
  return end;
}

/**
 * Where the next (older) page of GET /turns starts. The server says it: `next` is the `before` to send, or null when
 * there is no older page (its retention may end the list above seq 1). A server without `next` falls back to the
 * smallest seq seen, done at a short page or at seq 1.
 */
export function nextTurnsPage(data, items, before, limit = 20) {
  if (data && typeof data === 'object' && Object.prototype.hasOwnProperty.call(data, 'next')) {
    const next = typeof data.next === 'string' && /^[1-9][0-9]{0,15}$/.test(data.next) ? Number(data.next) : data.next;
    if (Number.isSafeInteger(next) && next > 0) return { before: next, done: false };
    return { before, done: true };
  }
  let oldest = before;
  for (const tr of Array.isArray(items) ? items : []) {
    if (Number.isInteger(tr?.seq)) oldest = oldest === null ? tr.seq : Math.min(oldest, tr.seq);
  }
  return { before: oldest, done: !Array.isArray(items) || items.length < limit || oldest === null || oldest <= 1 };
}

/** The poll() for a turn: GET /turns/{id}, as a `snapshot` event (terminal when the turn is). */
export function turnPoller(getTurn, turnId) {
  return async ({ signal } = {}) => {
    const res = await getTurn(turnId, { signal });
    const turn = res?.data?.turn;
    if (!turn || turn.id !== turnId) return null;
    return { type: 'snapshot', turn, terminal: turn.status === 'committed' || turn.status === 'voided' };
  };
}
