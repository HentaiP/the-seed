// The question about the use of the player's data (RFC-0004 §2.18), in a dialog over everything. A question is one player's,
// about one notice. Is it somebody else's page by then, or another notice, it is void: what is still to come of it changes
// nothing, and the player who is here reads and answers their own.

import { consentStateKey, noticeParagraphs } from '../../web/src/consent.js';
import { t } from '../../web/src/strings.js';
import { describeError } from '../../bridge3d/src/messages.js';
import { button, p } from './view.js';

const FRESH_MS = 700;                   // nobody reads a notice this fast: its buttons cannot be pressed this soon
const LEAD = '不影響遊玩。可在選單的「資料使用」更改。';
const CHOICES = [['btn-consent-agree', true], ['btn-consent-decline', false]];

/** `opened()`, `closed()`: the dialog came or went. `toast(text)`. */
export function createConsent({ $, bridge, opened, closed, toast, signal }) {
  const dialog = $('consent-dialog');
  let question = null;                                        // the one the dialog shows: { key, version, sending }
  let latest = null;                                        // last choice, even across a close and reopen
  let required = false;
  let freshT = null;
  const keyOf = (c) => JSON.stringify([c.currentVersion, c.question, c.notice]);
  const choices = (on) => { for (const [id] of CHOICES) $(id).disabled = !on; };
  /** Buttons of its own for each question: one that was pressed for the last one is not there when it is let go. */
  function newChoices(mine) {
    for (const [id, collect] of CHOICES) {
      const old = $(id);
      const b = button(old.textContent, () => answer(mine, collect), old.className);
      old.after(b);
      old.remove();
      b.id = id;
    }
  }
  function drop() {
    if (!dialog.open) return;
    question = null;
    required = false;
    for (const id of ['consent-question', 'consent-notice', 'consent-current', 'consent-error']) $(id).replaceChildren();
    dialog.close();
  }
  /** `must`: the server asks, and nothing goes on before it is answered. */
  function ask(must = false) {
    const c = bridge.state.consent;
    if (!c) return;
    required = must;
    const before = dialog.open ? question : null;
    $('btn-consent-close').hidden = required;
    const now = consentStateKey(c);
    $('consent-current').textContent = now === 'consent.current.unanswered' || (before && before.key !== keyOf(c)) ? '' : t(now);       // (one line about it: that it changed is said below)
    if (before?.key === keyOf(c)) return;
    const mine = question = { key: keyOf(c), version: c.currentVersion, sending: false };
    $('consent-lead').textContent = LEAD;
    $('consent-question').textContent = c.question;
    $('consent-notice').replaceChildren(...noticeParagraphs(c.notice).map((x) => p(x)));
    $('consent-notice').scrollTop = 0;
    $('consent-error').textContent = before ? t(before.sending ? 'error.consent_changed' : 'consent.changed') : '';       // (under the player's eyes)
    $('consent-error').hidden = !before;
    newChoices(question);
    choices(false);
    clearTimeout(freshT);
    freshT = setTimeout(() => { if (question === mine && !mine.sending) choices(true); }, FRESH_MS);
    if (!dialog.open) { dialog.showModal(); opened(); }
    $('consent-heading').focus();                             // neither answer is chosen for the player
  }
  async function answer(mine, collect) {
    if (question !== mine || mine.sending) return;
    latest = mine;
    mine.sending = true;
    $('consent-error').hidden = true;
    choices(false);
    try {
      const { asked, status, consent } = await bridge.answerConsent(collect, { version: mine.version });
      if (question !== mine || (asked && status === 'consent')) return;
      required = false;
      if (dialog.open) dialog.close();
      toast(t(!asked || !consent ? 'consent.gone' : consent.state === (collect ? 'granted' : 'declined')
        ? `consent.saved.${consent.state}` : consentStateKey(consent)));
    } catch (err) {
      const current = bridge.state.consent;
      if (signal.aborted || latest !== mine || !current || keyOf(current) !== mine.key) return;
      if (!dialog.open) { toast(t('consent.saveFailed') + describeError(err)); return; }
      if (question?.key !== mine.key) return;
      $('consent-error').textContent = describeError(err);
      $('consent-error').hidden = false;
    } finally {
      mine.sending = false;
      if (question === mine) choices(true);
    }
  }
  $('btn-consent-close').onclick = () => dialog.close();
  dialog.addEventListener('cancel', (e) => { if (required) e.preventDefault(); }, { signal });
  dialog.addEventListener('close', () => {
    if (dialog.open) return;                                  // (asked again before this was told)
    question = null;
    if (required && !signal.aborted) { ask(true); return; }   // (a browser may close it all the same)
    closed();
  }, { signal });
  return {
    ask, drop,
    /** The state is another: what an open question says goes with it, and one that nobody asks any more goes. */
    state(s) { if (!dialog.open) return; if (s.consent) ask(s.status === 'consent'); else if (!question?.sending) drop(); },
    focus() { $('consent-heading').focus(); },
    get open() { return dialog.open; },
    /** What is still to come of the question finds that it is no more: the elements with these ids are another person's by then. */
    dispose() { question = null; required = false; clearTimeout(freshT); if (dialog.open) dialog.close(); },
  };
}
