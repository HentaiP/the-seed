// Whose page this is. The session cookie belongs to the browser, not to the page: another tab may sign in again (the
// same player, with a new CSRF value) or as someone else, and this page does not hear of it. No DOM, no timers.
//
// A view follows one sign-in. A character generation follows that character across sign-ins.

import { ApiError, throwIfOver } from './api.js';

/**
 * Build check(): read GET /session again and compare it with the player this page shows.
 *  - the same character: `use(session)` (its CSRF value is the current one); resolves to true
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
 * `presence`: players of these scenes can see each other (`play.presence`); left out by a server that does not offer it.
 */
export function readSession(data) {
  const session = data?.session;
  if (typeof session?.player_id !== 'string') return null;
  const { presence, ...rest } = session;
  return { ...rest, accepts: Array.isArray(session.accepts) ? session.accepts.filter((x) => typeof x === 'string') : [],
    ...(Array.isArray(presence?.scenes) ? { presence: { scenes: presence.scenes.filter((x) => typeof x === 'string'), names: presence.names === true } } : {}) };
}

const agree = (key, a, b) => typeof a?.[key] !== 'string' || typeof b?.[key] !== 'string' || a[key] === b[key];

/** Whether `data` (a session, or `/me`) is of the player of `session`. An answer that does not say is taken as theirs. */
export const isSamePlayer = (session, data) => agree('player_id', session, data);

export const sameCharacter = (bound, next) => isSamePlayer(bound, next)
  && bound?.character_generation === next?.character_generation;

// Without a generation, retain the old view boundary. A missing mark on just one side is not proof.
export function isSameSession(bound, next) {
  if (!sameCharacter(bound, next)) return false;
  if (typeof bound?.view !== 'string' || next?.view === bound.view) return true;
  return typeof next?.view === 'string' && next.view.length > 0 && bound.player_id === next.player_id
    && typeof bound.character_generation === 'string' && bound.character_generation.length > 0;
}

/** An earlier view also counts if the server checked that request for this character. */
export const isSameView = (session, data, api) => isSamePlayer(session, data)
  && (agree('view', session, data) || api?.checkedFor(data, session.character_generation) === true);
