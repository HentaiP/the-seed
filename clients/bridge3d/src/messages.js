// The web client's words for errors, void reasons and waiting, for a scene that wants to show them: the same codes
// say the same thing in both clients. No DOM.

import { CORRECTABLE_VOID } from './bridge.js';
import { has, progressText, t, weatherText } from '../../web/src/strings.js';
import { isLastTurn } from '../../web/src/turns.js';

/** Nothing here says it: that is for whoever runs the site to find, not for the player to read. */
function unnamed(err, key) {
  console.warn('[seed] no words for', err?.code ?? null, err?.status ?? null, err?.message ?? null);
  return t(key);
}

/** An error (ApiError, BridgeError or a §2.9 error object) in words. */
export function describeError(err) {
  if (!err || err.network || err.code === 'network' || err.code === 'offline') return t('error.network');
  if (isLastTurn(err)) return t('error.last_turn');
  const key = `error.${err.code}`;
  const seconds = err.retryAfter ?? err.retry_after ?? null;
  if (seconds !== null && has(`${key}.retry`)) return t(`${key}.retry`, { seconds });
  if (err.reason && has(`action.${err.reason}`)) return t(`action.${err.reason}`);
  if (has(key)) return seconds === null && t(key).includes('{seconds}') ? t('error.later') : t(key, { seconds });
  return unnamed(err, 'error.unknown');
}

/** Why a send failed (the `turn-failed` event), and whether the server may have it all the same. `again`: whether the same words again are the same submission (bridge.holds). */
export function describeFailed({ error, uncertain, again = true }) {
  if (!uncertain || error?.code === 'view_unchecked' || error?.code === 'retry_expired') return describeError(error);           // (that one was taken: it says so)
  return `${has(`error.${error?.code}.unsure`) ? t(`error.${error.code}.unsure`) : ''}${t(again ? 'turn.uncertain' : 'turn.uncertain.bare')}`;
}

/** Why a turn was voided. `began`: the server had begun to write it, so the next one may have to wait for the end of that. */
export function describeVoid(error, { began = false } = {}) {
  if (CORRECTABLE_VOID.has(error?.code)) return t('void.checking');         // the same words again look at it first (bridge.js)
  const key = `void.${error?.code}${began && has(`void.${error?.code}.began`) ? '.began' : ''}`;
  return has(key) ? t(key) : unnamed(error, 'void.unknown');
}

/** What an unfinished turn is waiting for (the `turn-progress` event). */
export const describeProgress = progressText;

/** The hour and weather of a zone (`state.here`), for the ids that have words; '' when none has. */
export function describeHere(here) {
  if (!here) return '';
  const period = has(`period.${here.period}`) ? t(`period.${here.period}`) : '';
  const weather = here.weather ? weatherText(here.weather) : '';
  return [period, weather === here.weather ? '' : weather].filter(Boolean).join('・');
}
