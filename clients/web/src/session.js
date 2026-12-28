// Whose page this is. The session cookie belongs to the browser, not to the page: another tab may sign in again (the
// same player, with a new CSRF value) or as someone else, and this page does not hear of it. No DOM, no timers.
//
// Two questions, not one. The player (`player_id`) decides what becomes of the player's own words: another player never
// sees them, the same one keeps them. The view (a newer server's `view`: one sign-in, and the character it has now)
// decides what becomes of what the server said: with another view all of it is read anew, also for the same player.

import { ApiError, throwIfOver } from './api.js';

/**
 * Build check(): read GET /session again and compare it with the player this page shows.
 *  - the same player and view: `use(session)` (its CSRF value is the current one); resolves to true
 *  - another one: `changed(session)`; resolves to false
 *  - a failed read rejects with its error, for the caller to judge (a 401: nobody is signed in)
 * `current()` is the session the page holds, or null when it shows no player (then there is nothing to check). Reads go
 * one after another, so the last answer used is the newest one.
 */
export function createSessionCheck({ read, current, use, changed }) {
  let last = Promise.resolve();
  return function check() {
    const run = last.then(async () => {
      if (!current()) return false;
      const session = await read();
      if (!current()) return false;                             // the page ended meanwhile
      if (!isSameSession(current(), session)) { changed(session); return false; }
      use(session);
      return true;
    });
    last = run.catch(() => {});
    return run;
  };
}

/**
 * A private list that does not say whose it is (turns, support messages): given only when it is proven to be of the
 * player this page shows. With a view (`hasView`) the server proves it: it answers no other. Without one, the session
 * has to be the same one before and after it: a CSRF value belongs to one sign-in, and a sign-in that was replaced in
 * the browser never comes back. `check()` reads the session again and says whether the player is still the same. `signal`:
 * of who asked; when that is over, its reason is what comes, not that nobody answers.
 */
export async function provenRead({ ask, hasView, csrf, check, signal = null }) {
  for (let i = 0; i < 3; i += 1) {
    const before = csrf();
    const res = await ask().finally(() => throwIfOver(signal));
    if (hasView()) return res;
    if (!await check().finally(() => throwIfOver(signal))) break;
    if (csrf() === before) return res;                          // else signed in again meanwhile: ask once more
  }
  throw new ApiError({ network: true });
}

/**
 * The session in an answer of GET /session, or null. `accepts`: what a newer server takes in a request that an older one
 * refuses as unknown (`turn_zone`, `consent_version`); an older one says nothing of it, and is sent nothing of it.
 */
export function readSession(data) {
  const session = data?.session;
  if (typeof session?.player_id !== 'string') return null;
  return { ...session, accepts: Array.isArray(session.accepts) ? session.accepts.filter((x) => typeof x === 'string') : [] };
}

const agree = (key, a, b) => typeof a?.[key] !== 'string' || typeof b?.[key] !== 'string' || a[key] === b[key];

/** Whether `data` (a session, or `/me`) is of the player of `session`. An answer that does not say is taken as theirs. */
export const isSamePlayer = (session, data) => agree('player_id', session, data);

/**
 * Whether GET /session still names what this page is bound to. Bound to a view, it has to be that very view, said again:
 * two answers that agree with each other prove nothing when somebody else signed in before the first. Bound by a server
 * that gives none, it is the player (and the CSRF value, which provenRead compares).
 */
export const isSameSession = (bound, next) => isSamePlayer(bound, next) && (typeof bound?.view !== 'string' || next?.view === bound.view);

/** Whether `data` is also of the same view: nothing the server said for `session` is out of date by it. */
export const isSameView = (session, data) => isSamePlayer(session, data) && agree('view', session, data);
