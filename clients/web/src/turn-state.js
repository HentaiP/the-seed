// The state of the player's current turn, as a pure reducer over the things that can happen to it:
// local submission, the POST answer, SSE events (§2.7), GET /turns/{id} snapshots (§2.5) and connection changes.
//
//   idle ─submit→ submitting ─accepted→ queued ⇄ (queued position updates) ─started→ running ─narration→ narrating
//                     │                    │                                  │                      │
//                     └─submit_failed→ failed       (any of these) ──committed→ committed / ──voided→ voided
//
// committed and voided are terminal: later events for the same turn are ignored (a replay after reconnect, or a
// late snapshot, cannot move a finished turn back). A new submit starts over from a terminal or failed state.
//
// A running turn may say `commit_unknown` (the server could not tell whether the world wrote it, and is opening the
// world again to find out): it stays running — never shown as done — with `commitUnknown` set, until the server
// decides committed or voided.
//
// One exception to terminal: a turn the server had recorded voided can be corrected to committed when the world
// turns out to hold its commit. A `corrected` event (or a committed snapshot carrying `corrected`) lifts the voided
// turn back to running and then committed, with its narration; nothing else reopens a finished turn.

import { cleanSuggestions, readPassages, readTrade } from './guidance.js';

export const Phase = Object.freeze({
  IDLE: 'idle',
  SUBMITTING: 'submitting',
  QUEUED: 'queued',
  RUNNING: 'running',
  NARRATING: 'narrating',
  COMMITTED: 'committed',
  VOIDED: 'voided',
  FAILED: 'failed',
});

const RANK = { idle: 0, failed: 0, submitting: 1, queued: 2, running: 3, narrating: 4, committed: 5, voided: 5 };

export function isTerminal(phase) {
  return phase === Phase.COMMITTED || phase === Phase.VOIDED;
}

/** A turn is "active" while the server may still be working on it (the player cannot send another). */
export function isActive(phase) {
  return phase === Phase.SUBMITTING || phase === Phase.QUEUED || phase === Phase.RUNNING || phase === Phase.NARRATING;
}

/** The server writes it now: it neither waits in the queue nor is there anything of the answer (that only comes once it is written). */
export const isWriting = (s) => s.phase === Phase.RUNNING && !s.lost && !s.held;

export function initialTurnState() {
  return {
    phase: Phase.IDLE,
    turnId: null,
    seq: null,
    action: '',
    position: null,
    startsIn: null,        // about how many seconds until it begins, while it waits and the server says so
    startsLate: false,     // ... and whether that time is over
    segments: [],          // narration segments by index, as received
    narration: '',         // the full text once committed
    passages: null,        // what it is made of (narration, lines), when the server says it; null: only the text is known
    state: null,           // the committed state (same shape as /me)
    trade: null,           // { gave, got }: what changed hands in the turn, in the server's words; { none }: that nothing did
    suggestions: [],       // suggested next actions given with the commit (optional; cleaned, at most 5)
    error: null,           // §2.9 error object (voided) or { code, ... } (failed)
    commitUnknown: null,   // { code, message } while the server cannot yet tell whether the turn was committed
    attempt: 0,            // submission attempt number (idempotent resends)
    retryCode: null,       // the error code that caused the current automatic resend (whyAgain in turns.js)
    retryAfter: null,      // its Retry-After, in seconds
    held: false,           // it began, and waits because too many ask at once (the server says when that is over)
    slow: 0,               // how often it was said that it takes long (createSlowWatch in turns.js)
    lost: false,           // the server knows nothing of it any more: what became of it is not known here
    connection: 'idle',    // idle | stream | reconnecting | polling
    mismatch: false,       // the streamed segments did not add up to committed.narration (full text wins)
    corrected: null,       // { code, message } when the server corrected a turn it had called voided
    unconfirmed: false,    // committed, and a step of it that nobody could confirm does not count yet
  };
}

/** The narration to show: the full text once committed, otherwise the contiguous segments received so far. */
export function visibleNarration(s) {
  if (s.phase === Phase.COMMITTED) return s.narration;
  let out = '';
  for (let i = 0; i < s.segments.length && typeof s.segments[i] === 'string'; i += 1) out += s.segments[i];
  return out;
}

const waits = (s, said) => ({ position: Number.isInteger(said?.position) ? said.position : s.position,
  startsIn: Number.isInteger(said?.starts_in) && said.starts_in > 0 ? said.starts_in : null, startsLate: said?.starts_late === true });

function advance(s, phase, patch = {}) {
  if (isTerminal(s.phase)) return s;
  if (RANK[phase] < RANK[s.phase]) return s;          // never go backwards (a stale queued after started)
  return { ...s, ...patch, phase, slow: phase === s.phase ? s.slow : 0 };
}

function correctedInfo(data) {
  if (!data) return null;
  return { code: typeof data.code === 'string' ? data.code : 'corrected',
    message: typeof data.message === 'string' ? data.message : '' };
}

function fromTurn(s, turn) {
  if (!turn || typeof turn !== 'object') return s;
  if (s.turnId && turn.id && turn.id !== s.turnId) return s;   // a snapshot of some other turn
  const corrected = turn.status === 'committed' ? correctedInfo(turn.corrected) : null;
  if (isTerminal(s.phase) && !(s.phase === Phase.VOIDED && corrected)) return s;
  const base = { turnId: turn.id ?? s.turnId, seq: turn.seq ?? s.seq,
    action: typeof turn.action === 'string' ? turn.action : s.action };
  switch (turn.status) {
    case 'queued':
      return advance({ ...s, ...base }, Phase.QUEUED, waits(s, turn));
    case 'running': {
      const next = { ...advance({ ...s, ...base }, Phase.RUNNING), held: turn.held === true };
      return turn.commit_unknown ? unknown(next, turn.commit_unknown) : next;
    }
    case 'committed':
      return commit({ ...s, ...base }, turn, corrected);
    case 'voided':
      return isTerminal(s.phase) ? s
        : { ...s, ...base, phase: Phase.VOIDED, commitUnknown: null, error: turn.error || { code: 'unknown' } };
    default:
      return s;
  }
}

/** The server cannot tell yet whether this turn was committed: still running, and saying so. */
function unknown(s, data) {
  if (isTerminal(s.phase)) return s;
  const base = RANK[s.phase] < RANK[Phase.RUNNING] ? { ...s, phase: Phase.RUNNING } : s;
  const code = typeof data?.code === 'string' ? data.code : 'commit_unknown';
  return { ...base, commitUnknown: { code, message: typeof data?.message === 'string' ? data.message : '' } };
}

function commit(s, { narration, passages, state, suggestions, unconfirmed, trade, no_trade, made_up } = {}, corrected = null) {
  if (s.phase === Phase.COMMITTED) return s;
  if (s.phase === Phase.VOIDED && !corrected) return s;   // voided is final unless the server corrects it
  const full = typeof narration === 'string' ? narration : visibleNarration(s);
  const streamed = s.segments.join('');
  return { ...s, phase: Phase.COMMITTED, narration: full, passages: readPassages(passages), state: state ?? null, trade: readTrade({ trade, no_trade, made_up }), commitUnknown: null,
    error: null, corrected: corrected || s.corrected || null, unconfirmed: Boolean(unconfirmed),
    suggestions: cleanSuggestions(suggestions), mismatch: s.segments.length > 0 && streamed !== full };
}

export function turnReducer(s, ev) {
  switch (ev.type) {
    case 'submit':
      if (isActive(s.phase)) return s;
      return { ...initialTurnState(), phase: Phase.SUBMITTING, action: ev.action, attempt: 1 };
    case 'retry':
      return s.phase === Phase.SUBMITTING
        ? { ...s, attempt: ev.attempt, retryCode: ev.code ?? null, retryAfter: ev.retryAfter ?? null } : s;
    case 'submit_failed':
      return s.phase === Phase.SUBMITTING ? { ...s, phase: Phase.FAILED, error: ev.error || { code: 'unknown' } } : s;
    case 'accepted':
      return fromTurn({ ...s, turnId: ev.turn?.id ?? s.turnId }, ev.turn);
    case 'attach':        // follow a turn we did not submit in this page (reload, another tab, turn_in_progress)
      if (isActive(s.phase) && s.turnId === ev.turnId) return s;
      return { ...initialTurnState(), phase: Phase.QUEUED, turnId: ev.turnId, action: ev.action ?? '' };
    case 'queued':
      return advance(s, Phase.QUEUED, waits(s, ev.data));
    case 'started':
      return advance(s, Phase.RUNNING);
    case 'held':
      return s.phase === Phase.RUNNING ? { ...s, held: ev.data?.held === true, slow: 0 } : s;
    case 'commit_unknown':
      return unknown(s, ev.data);
    case 'corrected': {
      if (s.phase === Phase.COMMITTED) return s;
      const info = correctedInfo(ev.data) || { code: 'corrected', message: '' };
      if (s.phase === Phase.VOIDED) return { ...s, phase: Phase.RUNNING, error: null, corrected: info };
      return isActive(s.phase) ? { ...s, corrected: info } : s;
    }
    case 'narration': {
      if (isTerminal(s.phase)) return s;
      const i = ev.data?.segment;
      if (!Number.isInteger(i) || i < 0 || typeof ev.data?.text !== 'string') return s;
      if (typeof s.segments[i] === 'string') return s;  // a replayed segment
      const segments = s.segments.slice();
      segments[i] = ev.data.text;
      return { ...s, phase: Phase.NARRATING, segments, slow: 0 };
    }
    case 'committed':
      return commit(s, ev.data);
    case 'voided':
      return isTerminal(s.phase) ? s
        : { ...s, phase: Phase.VOIDED, commitUnknown: null, error: ev.data?.error || { code: 'unknown' } };
    case 'snapshot':
      return fromTurn(s, ev.turn);
    case 'slow':
      return isWriting(s) && ev.stage > s.slow ? { ...s, slow: ev.stage } : s;
    case 'lost':
      return isActive(s.phase) ? { ...s, lost: true, slow: 0 } : s;
    case 'connection':
      return { ...s, connection: ev.mode };
    case 'reset':
      return initialTurnState();
    default:
      return s;
  }
}
