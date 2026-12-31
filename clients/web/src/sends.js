// What becomes of one sentence of the player's, from the press on it to the end of the turn the server made of it. Everything
// that is known of either is here, and nowhere else: a Saying (under which id it goes, client_turn_id, §2.5; when it was
// pressed; what the server may have of it) and a Turn (what the server last said of it, and whether the player still wants
// it). Both clients send with this (app.js, clients/bridge3d/src/bridge.js), and tell it every turn they are given.
//
// Before there is a turn:
//   - A press makes the object, before anything is waited for. Time counts from there, by the clock on the wall.
//   - Everything that is waited for ends at once when the player cancels, when the time is up, when a turn of before turns out
//     to stand, or when the turn is found (`wait`). After each wait the object is asked how it goes on (`check`), never what was
//     heard before it. Only a send that has left the page is given a moment longer (GRACE_MS).
//   - Player actions have a history lookup (`find`). A lost answer, cancellation in progress or doubtful void allows
//     only a lookup, even on another press or after the server's id window. Support messages have no turn history.
//   - One way out: `leaving()`, called in the moment before the request goes. It asks once more, and from then on the server may
//     have it (Reach.MAYBE). That ends only when the server says so of this very id (`heard`): it has the turn, or it refuses in
//     a way that it only does after it looked for the id.
// And from then on:
//   - One way in: `learn(turn)`, whatever the answer was to: the send, its cancellation, a list, a stream. Whoever says first that
//     it is over is right; what comes later and is older changes nothing. Only a voided turn that stands after all is news.
//   - Not wanted stays with the sentence until its turn is over. Whichever answer shows the turn, it is cancelled from here
//     (`attend`), again after an answer that did not come, and again for the next view of the same player (`resume`).
//   - A turn that stands ends what only repeats it: what is not sent is not, what was taken is cancelled.
//   - `changed(turn)` is how a client hears of all that, and the only place where it ends a turn.
//
// No DOM, no globals but the timers: tested with every moment there is, and every order of the answers (tests/moments.js, orders.js).

import { ApiError, within } from './api.js';
import { backoffDelay, busyReason, isRetryable, leavesItOpen } from './turns.js';

/** How long after the player's press something may still be sent by itself: a page that slept past it asks the player. */
export const LIMIT_MS = 120000;
/** How long the server surely knows an id again (it compares those of 24 hours, §2.5; an hour less, for no two clocks are one). Past it the same id would be another turn. */
export const KEEPS_MS = 23 * 3600000;
const SEND_MS = 20000;                  // for each try of a send, with all that it waits for: then as without an answer
const LOOK_MS = 10000;                  // for each question before it goes again
const GRACE_MS = 3000;                  // for the answer of a send that has left, once nobody wants it

/** What the server may have of it: nothing was sent; it may; it has (`turn`); it said that it has not. */
export const Reach = Object.freeze({ NOT_SENT: 'not_sent', MAYBE: 'maybe', THERE: 'there', NOT_THERE: 'not_there' });
/** Voided for no reason of the words: the server may find that such a turn stands after all (§2.5, `corrected`). */
export const CORRECTABLE_VOID = new Set(['internal', 'server_restarted']);

// A submission owns its words until there is a definite refusal or cancellation.
export function canRestore({ uncertain = false, error } = {}) {
  return !uncertain && !error?.writeReceived && !CORRECTABLE_VOID.has(error?.code)
    && !['checking', 'view_unchecked', 'turn_gone', 'aged', 'retry_expired', 'known'].includes(error?.code);
}

/** Refusals the server gives only after it looked for the id (RFC-0004 §2.5, order of the checks). */
const AFTER_LOOKING = new Set(['turn_in_progress', 'message_in_progress', 'zone_changed', 'zone_busy', 'world_paused',
  'rate_limited', 'rate_limited_minute', 'rate_limited_daily']);
const looked = (err) => err instanceof ApiError && !err.network && (AFTER_LOOKING.has(err.code) || busyReason(err) !== null);
/** It ended here, not at the server: `stopped` by the player, too `late`, `aged`: it may have come to something long ago, `known`: a turn of before stands (`turn`), or `found`. */
const over = (code, more = {}) => Object.assign(new ApiError({ code }), more);
const aged = (s, now) => s.since !== null && Math.abs(now - s.since) >= KEEPS_MS;
const missing = (err) => err instanceof ApiError && !err.network && err.status === 404 && err.code === 'turn_not_found';
const RANK = { queued: 1, running: 2, voided: 3, committed: 4 };
const rank = (turn) => RANK[turn?.status] ?? 0;

class Saying {
  /** `of`: what the client keeps with it. */
  constructor({ action, id, reach = Reach.NOT_SENT, wanted = true, of = null, repeats = [], since = null }) {
    // repeats: ids of turns of the same words that were not certain to have come to nothing when it was pressed; spare: one of them
    // stands, this would only repeat it; looking: at one of them now. out: the request that nobody has heard of yet, the newest
    // since: when it was sent first, of the sends whose end nobody knows
    Object.assign(this, { action, id, reach, wanted, of, repeats, since, turn: null, before: reach, out: null, looking: false, spare: false, run: null });
  }
  get inFlight() { return this.out !== null; }
  /** Whether the server may have it. `refused`: the request that is out was just refused, and that was not told here yet. */
  mayBeThere(refused = false) { return (refused && this.inFlight ? this.before : this.reach) === Reach.MAYBE; }
}

class Turn {
  /** `turn`: the newest the server said. `said`: the Saying it was made of, when that is one of this page. */
  constructor(id) { Object.assign(this, { id, action: null, said: null, repeats: [], ends: [], turn: null, wanted: true, spare: false, gone: false, watched: false, asked: false, attended: false, first: null, wake: null }); }
  get over() { return rank(this.turn) >= RANK.voided; }
  /** It is being cancelled, and may be done all the same. */
  get undecided() { return !this.gone && !this.wanted && !this.over; }
  /** It may stand after all: the same words again ask about it first. */
  get doubtful() { return !this.gone && this.turn?.status === 'voided' && CORRECTABLE_VOID.has(this.turn.error?.code); }
}

/**
 * The sentences of one player, and their turns. `pick`: the turn in an answer. `inProgress`: the refusal that names another one
 * that is under way. `patient`: a refusal for now is sent again as long as the time allows; else, and without an answer,
 * `maxAttempts` times. `cancel(id)`, `read(id)`: ask the server; they resolve to the turn. `changed(turn)`: a Turn is over, or stands
 * after all, or was found to be one of these sentences, or is not wanted any more.
 */
export function createSends({ newId, now = () => Date.now(), sleep, patient = true, maxAttempts = 5, limitMs = LIMIT_MS, sendMs = SEND_MS, lookMs = LOOK_MS,
  pick = (res) => res?.data?.turn, inProgress = { code: 'turn_in_progress', key: 'turn_id' }, cancel = null, read = null, changed = () => {}, pollMs = 2500 }) {
  const open = new Map();                                       // action → Saying without a turn. The same words again are it, under its id
  const turns = new Map();                                      // turn id → Turn
  let life = null;                                              // the signal of the view that is there now

  // ───────────────────────────────── before there is a turn

  const unresolved = (action) => [...turns.values()].some((r) => r.action === action && (!r.over || !canRestore(r.turn)));
  const standing = (s) => s.repeats.map((id) => turns.get(id)).find((r) => r?.turn?.status === 'committed');
  /** The one question, after everything that was waited for and before anything goes out. */
  function check(s) {
    const { run } = s;
    if (run.life?.aborted) throw run.life.reason;
    const r = standing(s);
    if (r) throw over('known', { turn: r.turn });
    if (s.turn) throw over('found');
    if (!s.wanted) throw over('stopped');
    if (run.stop.signal.aborted || Math.abs(now() - run.pressed) > limitMs) throw over('late');
  }
  /** End what is waited for, now. What is on its way, and not known to have arrived, has GRACE_MS. */
  function interrupt(s) {
    const { run } = s;
    if (!run || run.done) return;
    if (!s.inFlight) run.stop.abort(); else run.timers.push(setTimeout(() => run.stop.abort(), GRACE_MS));
  }
  /** `ask(signal)`, ended by whatever ends the sentence. */
  async function wait(s, ask) {
    check(s);
    let out;
    try { out = await ask(s.run.stop.signal); } catch (err) { check(s); throw err; }
    check(s);
    return out;
  }

  /** The request leaves now. What says so: with it is known which one is heard of. */
  function leaving(s, run) {
    if (s.run !== run || run.done) throw over('stopped');
    check(s);
    const at = now();
    if (aged(s, at)) throw over('late');
    Object.assign(s, { before: s.reach, since: s.since ?? at, reach: Reach.MAYBE, out: {} });
    return s.out;
  }
  /** What the server, or nobody, said to it. Of an older one than the newest it says nothing of this one: it stays as it is. */
  function heard(s, out, err) {
    if (out === null || s.out !== out) return;
    s.out = null;
    s.reach = !(err instanceof ApiError) || leavesItOpen(err) ? Reach.MAYBE : looked(err) ? Reach.NOT_THERE : s.before;
  }
  /** One send, to its answer. Given up before that, the answer is still heard when it comes. */
  async function post(s, how) {
    check(s);
    const { run } = s;
    let out = null, received = null;
    const sent = within(sendMs, (signal) => how.post({ signal, leaving() { out = leaving(s, run); },
      received(status) { received = status; }, heard: (err) => heard(s, out, err) }), run.life).then((res) => {
      const turn = pick(res);
      if (typeof turn?.id !== 'string') throw new ApiError({ status: res?.status ?? 0, network: true });
      learn(turn, s, s.run === run);
      return res;
    }).catch((err) => {
      if (received && err?.silent) err = over('view_unchecked', { writeReceived: true, status: received });
      heard(s, out, err);
      throw err;
    });
    const { signal } = run.stop;
    const given = new Promise((_, no) => { if (signal.aborted) no(signal.reason); else signal.addEventListener('abort', () => no(signal.reason), { once: true }); });
    given.catch(() => {});
    sent.catch(() => {});
    return Promise.race([sent, given]);
  }

  /** Its id may be another turn's to the server by now: is it there? If not, nobody knows what became of it, and it ends. */
  async function askAged(s, how) {
    if (s.reach !== Reach.MAYBE || !aged(s, now())) return;
    if (how.find) await wait(s, (signal) => within(lookMs, how.find, signal));
    if (!how.find) drop(s);
    throw over('aged');
  }

  /** The turns of before that these words might only repeat: whether one stands is asked before each send. */
  async function askBefore(s, how) {
    for (const id of s.repeats) {
      const r = turns.get(id);
      if (!r?.undecided && !r?.doubtful) continue;
      s.looking = true;
      how.onLook?.();
      if (r.undecided && how.find) throw over('checking');
      if (r.undecided) await wait(s, () => new Promise((go) => { r.ends.push(go); s.run.stop.signal.addEventListener('abort', go, { once: true }); })).finally(() => { s.looking = false; });
      if (!r.doubtful) { how.onLook?.(); continue; }
      s.looking = true;
      const ask = (signal) => within(lookMs, (own) => how.getTurn(id, own), signal)
        .catch((err) => { if (!missing(err) || how.find) throw err; forget(id); return null; });
      const turn = await wait(s, ask).finally(() => { s.looking = false; });
      if (!r.gone && turn?.id !== id) throw new ApiError({ network: true });
      learn(turn);
      check(s);
      how.onLook?.();
    }
  }

  /**
   * Send it, until the server has it, or it ends. `how`: `signal`, the life of the page; post({ signal, leaving, received, heard }), which
   * calls `leaving` in the moment the request goes, `received(status)` before looking up an accepted write and `heard(err)` with what was refused; getTurn(id, signal); and as far as
   * wanted place(signal), asked before each repeat, find(signal), which looks for the turn after nobody said a word to a send (and
   * gives `learn` what it sees), onLook(), when `looking` is another, and onRetry(attempt, err). Resolves to { kind: 'accepted',
   * turn, wanted, … } or, another one being under way, { kind: 'in_progress', turnId }. Rejects with what ended it.
   */
  async function run(s, how) {
    const mine = s.run;
    if (how.find && mine.cancelled) s.wanted = false;
    mine.life = how.signal ?? null;
    life = mine.life ?? life;
    const relay = () => mine.stop.abort(mine.life.reason);
    mine.life?.addEventListener('abort', relay, { once: true });
    mine.timers.push(setTimeout(() => mine.stop.abort(), limitMs + 1));          // (what is waited for then ends; `check` says why)
    const taken = (res = null) => ({ kind: 'accepted', turn: s.turn.turn, reused: res === null || res.status === 200, headers: res?.headers ?? null, wanted: s.turn.wanted });
    let tries = 0;
    let lost = null;
    try {
      for (let attempt = 1; ; attempt += 1) {
        let sending = false;
        try {
          if (attempt > 1 && how.place) await wait(s, (signal) => within(lookMs, how.place, signal));
          await askAged(s, how);
          if (how.find && s.mayBeThere()) {
            await wait(s, (signal) => within(lookMs, how.find, signal));
            throw lost ?? over('checking');
          }
          await askBefore(s, how);
          if (how.find && unresolved(s.action)) throw over('checking');
          sending = true;
          const res = await post(s, how);
          const r = standing(s);
          if (r) throw over('known', { turn: r.turn });
          return taken(res);
        } catch (err) {
          if (err?.code === 'known') throw err;
          if (err?.writeReceived) throw err;
          if (s.mayBeThere() && how.find) lost ??= err;
          // What the server refused is why it ended, also when the time is up by now, and refused for good also when they cancelled
          const refused = sending && err instanceof ApiError && err.status > 0 && err.code !== inProgress.code;
          if (!refused || mine.life?.aborted || s.spare || s.turn || (isRetryable(err) && (!s.wanted || mine.stop.signal.aborted))) check(s);
          if (err instanceof ApiError && err.code === inProgress.code && typeof err.details?.[inProgress.key] === 'string') return { kind: 'in_progress', turnId: err.details[inProgress.key] };
          if (err instanceof ApiError && ['idempotency_conflict', 'turn_gone'].includes(err.code)) drop(s);      // (the id is other words', or was done)
          if (!isRetryable(err) || (!sending && (attempt === 1 || lost))) throw err;       // (nothing was sent yet, for what came before is not known: the player is asked)
          if (!(patient && refused && err.status === 503) && (tries += 1) >= maxAttempts) throw err;
          const delay = backoffDelay(attempt, err.retryAfter);
          if (now() - mine.pressed + delay > limitMs) throw err;
          how.onRetry?.(attempt + 1, lost ? over('checking') : err);
          await wait(s, (signal) => Promise.race([sleep(delay, signal), new Promise((_, no) => { signal.addEventListener('abort', () => no(signal.reason), { once: true }); })]));
        }
      }
    } catch (err) {
      if (err?.code === 'found') return taken();
      if (err?.code === 'known') {
        if (s.turn?.turn.status === 'committed' && s.turn.id !== err.turn.id) return taken();
        if (s.reach !== Reach.MAYBE) drop(s);
      }
      throw err;
    } finally {
      s.looking = false;
      mine.done = true;
      mine.timers.forEach(clearTimeout);
      mine.life?.removeEventListener('abort', relay);
    }
  }
  const drop = (s) => { if (open.get(s.action) === s) open.delete(s.action); };

  // ───────────────────────────────── once there is one

  /**
   * What the server said of a turn, in whatever answer. Gives back the Turn: what it is by now, which may be newer than this.
   * `said`: it is the answer to a send of that Saying; `awaited`: which is the one that is waited for.
   */
  function learn(turn, said = null, awaited = false) {
    if (typeof turn?.id !== 'string') return null;
    if (!turns.has(turn.id)) turns.set(turn.id, new Turn(turn.id));
    const r = turns.get(turn.id); const was = r.turn;
    const s = said?.turn ? null : said ?? [...open.values()].find((x) => x.id === turn.client_turn_id) ?? null;
    if (s) {
      Object.assign(r, { said: s, action: s.action, repeats: s.repeats, wanted: r.wanted && s.wanted, spare: r.spare || s.spare });
      Object.assign(s, { turn: r, reach: Reach.THERE, out: null });
      drop(s);
    }
    r.action ??= typeof turn.action === 'string' ? turn.action : null;
    r.gone = false;
    if (rank(turn) > rank(was) || (rank(turn) === rank(was) && !r.over)) {
      r.turn = { ...(was && { seq: was.seq, action: was.action, client_turn_id: was.client_turn_id }), ...turn };
    }
    if (r.action !== null) r.turn.action ??= r.action;
    const news = r.over && r.turn.status !== was?.status;
    if (news && r.turn.status === 'committed') endRepeats(r, was);
    const sending = s?.run && !s.run.done;
    if (sending && !awaited) interrupt(s);                      // (whoever sends it goes on with the turn)
    if (!r.over && (!r.wanted || r.watched)) attend(r);
    if (news) { answer(r, r.asked ? null : over('turn_finished')); ended(r); }
    if (news || (s && !sending)) changed(r);
    return r;
  }
  /** `r` stands: whatever only repeats it is one too many. */
  function endRepeats(r, was) {
    for (const s of [...open.values()]) {
      if (!s.repeats.includes(r.id) && !(was?.status === 'voided' && s.action === r.action)) continue;
      Object.assign(s, { wanted: false, spare: true });
      if (s.run && !s.run.done) interrupt(s); else if (s.reach !== Reach.MAYBE) drop(s);              // (the server has none of it)
    }
    for (const x of turns.values()) {
      if (x === r || x.over || x.spare || !x.repeats.includes(r.id)) continue;
      Object.assign(x, { wanted: false, spare: true });
      if (x.said?.run?.done !== false) changed(x);
      attend(x);
    }
  }
  /**
   * To its end: a turn that is not wanted is cancelled, until the server has heard it, and then looked at until it is over (it may
   * be done all the same); one that is only watched is looked at. Another answer that says how it ended ends this too.
   */
  async function attend(r) {
    if (r.attended || r.over || r.gone || !life || life.aborted || !read) return;
    const signal = life;
    r.attended = true;
    let failed = 0;
    const unless = (waited) => Promise.race([waited, new Promise((go) => { r.wake = go; })]);             // (they cancel it: that is not put off)
    const nap = (ms) => unless(sleep(ms, signal));
    try {
      while (!r.over && !r.gone && !signal.aborted) {
        try {
          if (!r.wanted && !r.asked) {
            const turn = await cancel(r.id);
            r.asked = true;
            answer(r, null);
            learn(turn);
          } else {
            const reading = read(r.id).then((turn) => learn(turn));
            reading.catch(() => {});
            await unless(reading);
          }
          failed = 0;
          if (!r.over && (r.wanted || r.asked)) await nap(pollMs);
        } catch (err) {
          if (signal.aborted) return;                           // (`resume` goes on with it)
          if (missing(err)) { forget(r.id); answer(r, err); changed(r); return; }
          if (err?.status === 409 && !r.asked && err.code !== 'view_changed') { r.asked = true; answer(r, err); continue; }      // (too late: how did it end?)
          answer(r, isRetryable(err) || err?.status === 429 ? null : err);                              // (it is asked again)
          if (!(err instanceof ApiError) || err.status === 401 || err.status === 403) return;
          await nap(backoffDelay(failed += 1, err.retryAfter, { cap: 30000 }));
        }
      }
    } catch (err) {
      if (!signal.aborted) throw err;
    } finally {
      r.attended = false;
      if (signal.aborted) answer(r, null);              // (another view: it goes on there)
      if (!r.over && !r.gone && life !== signal && !life?.aborted) attend(r);       // (another view meanwhile)
    }
  }
  function answer(r, err) { const { first } = r; r.first = null; first?.(err); }
  /** The server knows no such turn (any more). */
  function forget(id) { const r = turns.get(id); if (r) { r.gone = true; ended(r); } }
  function ended(r) { r.ends.splice(0).forEach((go) => go()); }

  return {
    /** The player's press. The same words without a turn are the same sentence. Then `run`. */
    press(action, of = null) {
      let s = open.get(action);
      if (!s || (s.reach !== Reach.MAYBE && aged(s, now()))) { s = new Saying({ action, id: newId(), of }); open.set(action, s); }
      const repeats = [...turns.values()].filter((r) => (r.doubtful || r.undecided) && r.action === action).map((r) => r.id).reverse();
      const cancelled = !s.wanted && s.mayBeThere();
      Object.assign(s, { wanted: true, spare: false, repeats, run: { cancelled, pressed: now(), stop: new AbortController(), timers: [], done: false, life: null } });
      return s;
    },
    run,
    learn,
    /** The player does not want the sentence any more, of which there is no turn yet. Whether that has to wait for an answer. */
    cancel(action) {
      const s = open.get(action);
      if (!s) return false;
      s.wanted = false;
      interrupt(s);
      return s.inFlight;
    },
    /** Nor the turn. Resolves to what the server said to that first: null, it is asked to drop it, or will be; or why it does not. */
    refuse(id) {
      if (!turns.has(id)) turns.set(id, new Turn(id));
      const r = turns.get(id);
      if (r.over) return Promise.resolve(over('turn_finished'));
      r.wanted = false;
      return new Promise((yes) => { const { first } = r; r.first = (err) => { first?.(err); yes(err); }; if (r.asked || !life || life.aborted) answer(r, null); else { r.wake?.(); attend(r); } });
    },
    /** Look at it now and then, until it is over. */
    watch(id) { const r = turns.get(id); if (r && !r.over) { r.watched = true; attend(r); } },
    /** The same player's next view: what is not over goes on with it. */
    resume(signal) { life = signal; for (const r of turns.values()) if (!r.over && (!r.wanted || r.watched)) attend(r); },
    turn: (id) => turns.get(id) ?? null,
    has: (action) => open.has(action),
    refused(action) {
      const s = open.get(action);
      if (s?.inFlight) { s.out = null; s.reach = s.before; }
    },
    pending: (action) => open.get(action)?.mayBeThere() || unresolved(action),
    /** Whether it waits for what became of a turn of before. */
    looking: (action) => Boolean(open.get(action)?.looking),
    uncertain: (action, refused = false) => Boolean(open.get(action)?.mayBeThere(refused) || unresolved(action)),
    get any() { return [...open.values()].some((s) => s.mayBeThere() && s.run?.done !== false); },
    all: () => [...open.values()],
    forget,
    /** An older page may have recorded a definite refusal. Without a time, never reuse its id. */
    adopt({ action, id, wanted = true, of = null, repeats = [], since = null, refused = false }) {
      open.set(action, new Saying({ action, id, wanted, of, repeats, reach: refused === true ? Reach.NOT_THERE : Reach.MAYBE,
        since: Number.isFinite(since) ? since : -Infinity }));
    },
    /** A turn of the page before this one. `voided`: that was said, and it may stand after all. */
    adoptTurn({ id, action, wanted = true, voided = false, repeats = [] }) { turns.set(id, Object.assign(new Turn(id), { action, wanted, repeats, turn: voided ? { id, action, status: 'voided', error: { code: 'internal' } } : null })); },
    reset() { for (const s of open.values()) s.run?.stop.abort(); open.clear(); turns.clear(); life = null; },
  };
}
