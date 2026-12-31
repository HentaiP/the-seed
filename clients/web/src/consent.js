// Consent to data collection (RFC-0004 §2.18): what `/me.consent` says, read defensively. Pure functions, no DOM.
//
// The server asks only when its deployment turned it on: then `/me.consent` is
// `{state, version, current_version, question, notice}`; otherwise there is no `consent` (or it is null) and the
// client asks nothing. Only an explicit answer counts: a player who has not answered, or answered another version of
// the notice, is asked again, and neither answer is ever chosen for them.

export const CONSENT_STATES = new Set(['unanswered', 'granted', 'declined']);
export const QUESTION_MAX = 300;
export const NOTICE_MAX = 2000;

const positive = (n) => (Number.isInteger(n) && n >= 1 ? n : null);

/**
 * `/me.consent` as the client uses it: `{state, version, currentVersion, question, notice}`, or null when the server
 * does not ask (absent, null, or not the shape the API gives). A `granted` or `declined` answer to a version other
 * than the current one is read as `unanswered` (the server says so too; this keeps an odd answer from passing).
 */
export function readConsent(raw) {
  if (!raw || typeof raw !== 'object' || Array.isArray(raw)) return null;
  if (!CONSENT_STATES.has(raw.state)) return null;
  const question = typeof raw.question === 'string' ? raw.question.trim() : '';
  if (!question) return null;
  const notice = typeof raw.notice === 'string' ? raw.notice.replace(/\r\n?/g, '\n').trim() : '';
  const version = positive(raw.version);
  const currentVersion = positive(raw.current_version);
  let state = raw.state;
  if (state !== 'unanswered' && (version === null || currentVersion === null || version !== currentVersion)) {
    state = 'unanswered';
  }
  return {
    state, version, currentVersion,
    question: [...question].slice(0, QUESTION_MAX).join(''),
    notice: [...notice].slice(0, NOTICE_MAX).join(''),
  };
}

/** Whether the player must answer before playing: the server asks and has no answer to the current notice. */
export function mustAsk(consent) {
  return Boolean(consent) && consent.state === 'unanswered';
}

/** Whether an earlier answer was to another version of the notice (the notice changed: asked again). */
export function askedAgain(consent) {
  return mustAsk(consent) && consent.version !== null;
}

/** The notice as paragraphs (one per line; blank lines dropped). */
export function noticeParagraphs(notice) {
  if (typeof notice !== 'string') return [];
  return notice.replace(/\r\n?/g, '\n').split('\n').map((line) => line.trim()).filter(Boolean);
}

/** The string key that says the player's current choice. */
export function consentStateKey(consent) {
  if (!consent) return null;
  if (askedAgain(consent)) return 'consent.current.reask';
  return `consent.current.${consent.state}`;
}

/**
 * The body of `PUT /play/v1/me/consent`: one boolean, never anything chosen for the player. `version`: of the notice they
 * read, for a server that compares it (409 consent_changed: another one is asked by now, and nothing was recorded).
 */
export function consentBody(collect, version = null) {
  if (collect !== true && collect !== false) throw new TypeError('collect is true or false');
  return positive(version) === null ? { collect } : { collect, version };
}

/** Closing the notice must not let a second choice overtake the first, including its session check and retry.
 * Web Locks, where available, also order the two clients in different tabs of this origin. */
export function consentWriter(signal) {
  let tail = Promise.resolve();
  return (write) => {
    const send = () => { signal.throwIfAborted(); return write(); };
    // Join the origin's queue at the click, not when an earlier write in this tab finishes.
    const locks = globalThis.window?.navigator?.locks;
    if (locks) return locks.request('seed.play.consent', { signal }, send);
    const result = tail.then(send);
    tail = result.catch(() => {});           // the next choice goes even if this one failed
    return result;
  };
}
