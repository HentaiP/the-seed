// The web client's UI. Views: loading → login | create character | play. All text from strings.js; all dynamic
// content inserted as text nodes (dom.js). Credentials: the HttpOnly session cookie (never visible here) and the
// CSRF value held in memory by api.js. localStorage holds only the theme choice.

import { createApi, rateLimitFrom, ApiError } from './api.js';
import { applyI18n, h, setChildren } from './dom.js';
import { t, has, aheadText, progressText, LOCALE, voidKey, weatherText, tradeText } from './strings.js';
import { initialTurnState, turnReducer, visibleNarration, isActive, isTerminal, isWriting, Phase } from './turn-state.js';
import { CORRECTABLE_VOID, canRestore, createSends } from './sends.js';
import { busyReason, createSlowWatch, whyAgain, followStream, readPatiently, sseStream, turnPoller, nextTurnsPage,
  SUPPORT_EVENTS, SUPPORT_TERMINAL, TURN_TERMINAL } from './turns.js';
import { validateCharacterName, validateAppearance, validateAction, validateSupportText, countChars, normalName,
  describeNameChar, NAME_MAX, APPEARANCE_MAX, ACTION_MAX } from './validate.js';
import { oneMore, together, uuid4, sleep } from './util.js';
import { cleanSuggestions, narrationBody, readBag, readOpening, readPassages, readTrade, readTravel, currentSuggestions, storyText, withTurnState } from './guidance.js';
import { createSessionCheck, isSamePlayer, isSameView, provenRead, readSession, sameCharacter } from './session.js';
import { readConsent, mustAsk, noticeParagraphs, consentStateKey, consentWriter } from './consent.js';

const LOGIN_ERRORS = new Set(['denied', 'state_invalid', 'not_member', 'unavailable', 'expired', 'logged_out_unsaved']);
const SETTLE_MS = 700;              // another notice in the dialog: what is pressed this soon was meant for the last one
const RECHECK_DELAYS = [5000, 20000, 60000];                         // one re-read of a voided turn, three tries at most
const POLL_MS = 60000;
const THEME_KEY = 'seed.theme';

// Each request carries the signal of one character's life (session.js). A new sign-in for that character
// updates credentials in place; another character ends the life and all its requests.
let life, writeConsent, latestChoice;
let api;
const guard = { lost: false };  // whether X-Seed-View is lost on the way (api.js): of the page, not of one life
newLife();
const ui = {};
let me = null;
let played = false;            // this page has shown a character
let session = null;
let owner = null;              // the session the page was last sure of: whose the words in its inputs are
let restarts = 0;              // startAgain() in a row without a /me
let creating = false;          // a character was sent: once there is one, the page says so
let openingAsked = 0;          // the number of the last look at the opening card: an earlier one's answer is not taken
let worldAsked = 0;            // the number of the last /world asked for: an earlier one's answer is not taken
let turn = initialTurnState();
let turnAbort = null;
let liveEntry = null;
const entries = new Map();     // turn id → entry
const openEntries = new Map(); // action → the entry of a send whose outcome is not known (its retry button)
let oldestSeq = null;
let olderDone = false;
let olderLoading = false;
let annCursor = null;
let pollTimer = null;
let unseenAnnouncements = 0;
let supportAbort = null;
let supportBusy = false;
let supportDraftId = null;
let supportRead = 0;
let inputsAside = null;
let turnSuggestions = [];      // suggestions of the newest committed turn (the opening's take precedence)
let openingZone = null;        // the zone name of the opening card shown, to reopen it for a new zone
let draftBeforeFill = null;    // what the player had typed before a suggestion, or words said before, replaced it (for "undo")
let filled = null;             // what replaced it
let travelBusy = false;
let travelPending = null;      // the destination waiting for confirmation
const recheckTimers = new Set();
const rechecked = new Set();
let returnedSend = null;         // only this send may clear the untouched draft put back for it
let consentRequired = false;   // the consent dialog asks before play: it cannot be closed without an answer
let consentWaiter = null;      // resolves the wait before the play view (true: answered; false: the session ended)
let consentBusy = false;
let consentRevision = 0;
let consentShown = null;       // the version of the notice the dialog shows

// What the player said, and what became of it: every turn the server speaks of is told to it, and it says what changed (turnChanged)
const sends = createSends({ newId: () => uuid4(), sleep, changed: turnChanged,
  cancel: async (id) => (await api.cancelTurn(id)).data?.turn ?? null, read: async (id) => (await api.getTurn(id)).data?.turn ?? null });
let liveSaid = null;           // the sentence the live entry is of, when it was sent here
const supportSends = createSends({ newId: () => uuid4(), sleep, patient: false, pick: (res) => res?.data?.message,
  inProgress: { code: 'message_in_progress', key: 'message_id' } });

// ───────────────────────────────── errors and notices

function errorText(err) {
  if (!(err instanceof ApiError) || err.network) return t('error.network');
  const why = `error.${busyReason(err)}`;
  const key = has(why) ? why : `error.${err.code}`;
  let text;
  if (err.retryAfter !== null && err.retryAfter !== undefined && has(`${key}.retry`)) {
    text = t(`${key}.retry`, { seconds: err.retryAfter, status: err.status });
  } else if (has(key)) text = (err.retryAfter ?? null) === null && t(key).includes('{seconds}') ? t('error.later') : t(key, { seconds: err.retryAfter });
  else { console.warn('[seed] no words for', err.code, err.status, err.message); text = t('error.unknown'); }
  if (err.requestId && (err.status >= 500 || !has(key))) text += t('error.requestId', { id: err.requestId });
  return text;
}

function voidReason(error) {
  const code = error?.code;
  if (CORRECTABLE_VOID.has(code)) return t('void.checking');
  if (code && has(voidKey(error))) return t(voidKey(error));
  console.warn('[seed] no words for', code ?? null, error?.message ?? null);
  return t('void.unknown');
}

let noticeTimer = null;

/** Show a notice under the top bar. Errors stay until closed; information hides itself after a while. */
function showNotice(text, kind = 'info') {
  clearTimeout(noticeTimer);
  if (kind === 'info') noticeTimer = setTimeout(() => { ui.notice.hidden = true; }, 8000);
  const close = h('button', { type: 'button', class: 'btn btn-small btn-ghost', text: t('common.close'),
    onclick: () => { ui.notice.hidden = true; } });
  setChildren(ui.notice, h('span', { text }), close);
  ui.notice.className = `notice notice-${kind}`;
  ui.notice.hidden = false;
}

function clearNotice() {
  ui.notice.hidden = true;
  ui.notice.replaceChildren();
}

/**
 * 401 / 403 not_member end the session: back to the login view. Returns true when handled, which is also: what asked is
 * of a life that is over (its request was given up, or refused with view_changed), and has nothing to say any more.
 */
function handleAuthError(err) {
  if (life.signal.aborted || err?.name === 'AbortError') return true;
  if (!(err instanceof ApiError) || err.network) return false;
  if (err.code === 'view_changed') return !err.renewed;
  // The character was there and is not any more (an operator reset it): nothing of it stays on the page
  if (err.code === 'no_character' && played) { startOver(); return true; }
  if (err.status === 401) { startOver('expired'); return true; }
  if (err.status === 403 && err.code === 'not_member') { startOver('not_member'); return true; }
  return false;
}

// ───────────────────────────────── views

function show(view) {
  for (const name of ['loading', 'login', 'create', 'play']) ui[`view_${name}`].hidden = name !== view;
  ui.topbar.hidden = view !== 'play' && view !== 'create';
  ui.btnSupport.hidden = view !== 'play' && view !== 'create';
  ui.btnPanel.hidden = view !== 'play';
  renderConsentEntry(view);
}

function showLogin(reason = null) {
  show('login');
  if (reason) {
    const key = reason === 'expired' ? 'login.expired' : LOGIN_ERRORS.has(reason) ? `login.error.${reason}` : 'login.error.unknown';
    ui.loginError.textContent = t(key);
    ui.loginError.hidden = false;
  } else {
    ui.loginError.hidden = true;
  }
  ui.loginLink.focus();
}

function showLoadingError(err) {
  show('loading');
  setChildren(ui.loadingBox,
    h('p', { class: 'alert alert-error', role: 'alert', text: errorText(err) }),
    h('button', { type: 'button', class: 'btn btn-primary', text: t('common.retry'), onclick: () => start() }));
}

function stopActivity() {
  turnAbort?.abort();
  turnAbort = null;
  supportAbort?.abort();
  supportAbort = null;
  for (const timer of recheckTimers) clearTimeout(timer);
  recheckTimers.clear();
  rechecked.clear();
  clearInterval(pollTimer);
  pollTimer = null;
}

function newLife() {
  life = new AbortController();
  writeConsent = consentWriter(life.signal);
  api = createApi({ signal: life.signal, renewSession: () => checkSession(), beforeWrite: () => lookAgain.running,
    guard, viewChanged: (method, path) => startAgain(method !== 'GET', path === '/turns') });   // (an answer to a life that is over is not heard)
}

/** End this life: stop everything it began, and take what the server said to it off the page. Keep the inputs off the page until the same player is back. */
function endLife() {
  inputsAside ??= { action: ui.actionInput.value, question: ui.supportInput.value, support: ui.supportDialog.open,
    name: ui.createName.value, appearance: ui.createAppearance.value };
  if (ui.supportDialog.open) ui.supportDialog.close();
  supportDraftId = null;
  ui.actionInput.value = ui.supportInput.value = '';
  ui.createForm.reset();
  supportRead += 1;
  life.abort();
  latestChoice = null;
  stopActivity();
  api.setCsrf(null);
  session = null;
  me = null;
  turn = initialTurnState();
  liveEntry = liveSaid = null;
  entries.clear();
  ui.storyLog.replaceChildren();
  turnSuggestions = [];
  openingZone = null;
  travelPending = null;
  renderMe();
  endConsent(false);
  clearNotice();
  ui.supportLog.replaceChildren();
  ui.supportError.hidden = true;
  show('loading');
  setChildren(ui.loadingBox, h('p', { text: t('app.loading') }));
}

/**
 * The player this page showed is no longer signed in here (or someone else is): take what was theirs off the screen and
 * out of the inputs too (a browser may put those back after a reload), and load the page anew.
 * `reason`: said on the login page, which the new page shows when nobody is signed in.
 */
function startOver(reason = null) {
  if (life.signal.aborted) return;
  endLife();
  owner = null;
  openEntries.clear();
  returnedSend = null;
  sends.reset();
  supportSends.reset();
  forgetDraft();
  inputsAside = null;
  const url = new URL(window.location.href);
  url.hash = '';
  url.searchParams.delete('login_error');
  if (reason) url.searchParams.set('login_error', reason);
  window.location.replace(url);
}

/**
 * The view is another one, and whose it is not known yet: read everything again from GET /session. What the player typed
 * and did not send stays in memory: start() keeps it for the same player only. A send on its way stays in the story
 * with its id until it is known to have failed. `refused`: something the player pressed was not done because of this; it is said.
 * `itself`: that was the send.
 */
function startAgain(refused = false, itself = false) {
  if (life.signal.aborted) return;
  const { phase, action, error } = turn;
  const entry = liveEntry;
  if (phase === Phase.SUBMITTING && refused && itself) sends.refused(action);
  const unsure = phase === Phase.SUBMITTING && sends.uncertain(action, refused && itself);       // what became of the words on their way
  if (phase === Phase.SUBMITTING && canRestore({ uncertain: unsure, error }) && !ui.actionInput.value.trim()) giveBack(action);
  else if ((phase === Phase.SUBMITTING || phase === Phase.FAILED) && entry && ui.actionInput.value.trim() !== action.trim()) {
    showFailed(entry, action, error ?? new ApiError({ code: 'view_changed' }), phase === Phase.SUBMITTING ? unsure : sends.uncertain(action));
    openEntries.set(action, entry);
  }
  endLife();
  travelBusy = false;
  supportBusy = false;
  olderLoading = false;
  annCursor = null;
  for (const b of [ui.supportSend, ui.btnLogout, ui.btnCancelTurn, ui.createSubmit]) b.disabled = false;
  ui.rateInfo.hidden = true;
  newLife();
  restarts += 1;
  if (restarts > 3) { showLoadingError(new ApiError({ code: 'view_changed' })); return; }     // (a server that never agrees)
  if (refused || unsure) showNotice(t(unsure ? 'error.view_changed.unsure' : 'error.view_changed') + (unsure ? t('turn.uncertain') : ''), 'error');
  start();
}

/** An answer for another view: the same player goes on with it, another one does not. */
function leaveFor(next) {
  if (isSamePlayer(owner, next)) startAgain(); else startOver();
}

async function getSession() {
  const { data } = await api.getSession();
  const next = readSession(data);
  if (!next) throw new ApiError({ network: true });
  return next;
}

function takeSession(next) {
  session = owner = next;
  applySupportAvailability();
  api.setCsrf(next.csrf);
  api.setView(next.view, next.character_generation);
  api.setAccepts(next.accepts ?? []);
  sends.resume(life.signal);                                   // (what the player wanted cancelled is, also after another sign-in)
  // A sign-in that ended here rather than on signed-in.html leaves no mark for the next one (sign-in.js MARK).
  try { window.sessionStorage.removeItem('seed.signin.window'); } catch { /* no storage: here, as ever */ }
}

/** Who is signed in now: true when it is still this page's player (with the CSRF value of now); otherwise it starts over. */
const checkSession = createSessionCheck({
  read: async () => {
    try {
      return await getSession();
    } catch (err) {
      handleAuthError(err);
      throw err;
    }
  },
  current: () => session,
  use: takeSession,
  changed: leaveFor,
});

// The page is looked at again: nothing on it changes unless the player did. Looked at again during a check, it checks once
// more after it. Writes wait for it. A failed read says nothing: the next request does.
const lookAgain = oneMore(() => checkSession().catch(() => {}));
function onReturn() {
  if (session && document.visibilityState === 'visible') lookAgain.call();
}

const olderMe = (next) => typeof session?.view === 'string' && next?.state_version < me?.state_version;

/** Take a `/me`. False when it is of another view: then this life is over. */
function takeMe(next, revision) {
  if (typeof next?.character?.name !== 'string' || typeof next?.location?.zone !== 'string') throw new ApiError({ network: true });
  if (!isSameView(session, next, api)) { leaveFor(next); return false; }
  restarts = 0;
  played = true;
  // An answer that left before a newer turn or move is older: the newer state stays. (Without a view a lower number may be another character's.)
  // Consent writes invalidate earlier reads even when the write's own snapshot is already out of date.
  if (revision === null) consentRevision += 1;
  if (!olderMe(next)) {
    if (next.location?.zone !== me?.location?.zone) turnSuggestions = [];
    me = revision === null || revision === consentRevision ? next : { ...next, consent: me?.consent };
  }
  if (!ui.viewPlay.hidden) renderMe();
  return true;
}

/** A private list, which does not say whose it is: taken only when it is proven to be this player's. */
const ours = (ask) => provenRead({ ask, hasView: api.hasView, csrf: () => session?.csrf, check: checkSession, signal: life.signal });

// ───────────────────────────────── start

async function start() {
  show('loading');
  setChildren(ui.loadingBox, h('p', { text: t('app.loading') }));
  const loginError = takeLoginError();
  if (loginError === undefined) return;                       // this window goes on elsewhere
  try {
    const next = await getSession();
    if (!isSamePlayer(owner, next) || (owner?.has_character && !sameCharacter(owner, next))) {
      startOver(); return;
    }
    takeSession(next);
    if (inputsAside) {
      const { action, question, support, name, appearance } = inputsAside;
      inputsAside = null;
      ui.actionInput.value = action;
      updateActionCount();
      ui.supportInput.value = question;
      ui.createName.value = name;
      ui.createAppearance.value = appearance;
      if (support) openSupport();
    }
  } catch (err) {
    if (owner && handleAuthError(err)) return;                   // (the words in the inputs go with their player)
    if (err?.name === 'AbortError') return;
    if (err instanceof ApiError && err.status === 401) { showLogin(loginError); return; }
    if (err instanceof ApiError && err.code === 'not_member') { showLogin('not_member'); return; }
    showLoadingError(err);
    return;
  }
  try {
    await enterWithCharacter();
  } catch (err) {
    if (err instanceof ApiError && err.code === 'no_character') {
      if (played) { startOver(); return; }                       // it was reset: also the words typed for it go
      restarts = 0;
      showCreate();
      return;
    }
    if (handleAuthError(err)) return;
    showLoadingError(err);
  }
}

/** On to the play view with the player's `/me`; a character sent from this page is there now, and the player is told. */
async function enterWithCharacter() {
  const revision = consentRevision;
  const { data } = await api.getMe();
  if (!takeMe(data?.me, revision)) return;
  if (creating) {
    creating = false;
    ui.createForm.reset();
    showNotice(t('create.done'));
  }
  await enterPlayAfterConsent();
}

/** Read ?login_error= once and remove it from the address bar. */
function takeLoginError() {
  const url = new URL(window.location.href);
  const code = url.searchParams.get('login_error');
  if (code !== null) {                                        // a window that a scene's page opened for this ends where that page can be gone back to
    let theirs = false;
    try { theirs = window.sessionStorage.getItem('seed.signin.window') === '1'; } catch { /* no storage: here, as ever */ }
    if (theirs) { window.location.replace(`/clients/shell/signed-in.html?login_error=${encodeURIComponent(code)}`); return undefined; }
  }
  if (code === null) return null;
  url.searchParams.delete('login_error');
  window.history.replaceState(null, '', url.pathname + url.search + url.hash);
  return LOGIN_ERRORS.has(code) ? code : 'unknown';
}

// ───────────────────────────────── character creation

function showCreate() {
  show('create');
  const suggestion = typeof session?.display_name === 'string' ? validateCharacterName(session.display_name) : null;
  ui.createName.placeholder = t('create.namePlaceholder', { example: suggestion?.ok ? suggestion.name : t('create.exampleName') });
  if (suggestion?.ok && !ui.createName.value) ui.createName.value = suggestion.name;
  updateCreateCounters();
  ui.createName.focus();
}

function nameReasonText(result) {
  if (result.reason === 'chars') return t('create.name.chars', { chars: result.chars.map(describeNameChar).join(' ') });
  return t(`create.name.${result.reason}`);
}

function updateCreateCounters() {
  ui.createNameCount.textContent = t('create.counter', { count: countChars(normalName(ui.createName.value)), max: NAME_MAX });
  ui.createAppearanceCount.textContent = t('create.counter', { count: countChars(ui.createAppearance.value.trim()), max: APPEARANCE_MAX });
}

function checkName(showEmpty) {
  const r = validateCharacterName(ui.createName.value);
  const msg = r.ok || (r.reason === 'empty' && !showEmpty) ? '' : nameReasonText(r);
  ui.createNameError.textContent = msg;
  ui.createName.setAttribute('aria-invalid', msg ? 'true' : 'false');
  return r;
}

function checkAppearance() {
  const r = validateAppearance(ui.createAppearance.value);
  ui.createAppearanceError.textContent = r.ok ? '' : t(`create.appearance.${r.reason}`);
  ui.createAppearance.setAttribute('aria-invalid', r.ok ? 'false' : 'true');
  return r;
}

async function onCreateSubmit(event) {
  event.preventDefault();
  ui.createError.hidden = true;
  const name = checkName(true);
  const appearance = checkAppearance();
  if (!name.ok) { ui.createName.focus(); return; }
  if (!appearance.ok) { ui.createAppearance.focus(); return; }
  ui.createSubmit.disabled = true;
  creating = true;
  try {
    // A character made ends the view it was sent with. The answer says the new one; a server that does not is asked.
    const { data: made } = await api.createCharacter(name.name, appearance.value);
    if (typeof made?.view === 'string') takeSession({ ...session, view: made.view, character_generation: made.character_generation, has_character: true });
    else {
      const next = await getSession();
      if (!isSamePlayer(owner, next)) { startOver(); return; }
      takeSession(next);
    }
    await enterWithCharacter();
  } catch (err) {
    if (handleAuthError(err)) return;
    if (err instanceof ApiError && err.code === 'character_exists') { await start(); return; }
    if (err instanceof ApiError && (err.code === 'name_taken' || err.code === 'invalid_name')) {
      const reason = err.code === 'name_taken' ? 'create.name.taken'
        : err.details?.reason === 'reserved' ? 'create.name.reserved' : 'error.invalid_name';
      ui.createNameError.textContent = t(reason);
      ui.createName.setAttribute('aria-invalid', 'true');
      ui.createName.focus();
    } else {
      ui.createError.textContent = errorText(err);
      ui.createError.hidden = false;
    }
  } finally {
    ui.createSubmit.disabled = false;
  }
}

// ───────────────────────────────── play view

async function enterPlay() {
  const mine = life;
  show('play');
  turnSuggestions = [];
  renderMe();
  oldestSeq = null;
  olderDone = false;
  entries.clear();
  ui.storyLog.replaceChildren();
  loadWorld();
  loadAnnouncements(true);
  loadScenes();
  clearInterval(pollTimer);
  pollTimer = setInterval(() => { if (document.visibilityState === 'visible') { loadWorld(); loadAnnouncements(false); lookAtOpening(); } }, POLL_MS);
  await loadOlder(true);         // the newest page: its newest committed turn gives the suggestions
  if (life !== mine) return;
  // The player's sends that are not settled (kept over a new view): their entries, with the button that sends them again
  for (const e of openEntries.values()) ui.storyLog.append(e.article);
  scrollToBottom(true);
  if (me?.active_turn && turn.phase === Phase.IDLE) attachTurn(me.active_turn, true);
  else renderTurnControls();
  if (!showTravel()) ui.actionInput.focus();
}

function renderStatus() {
  const c = me?.character || {};
  const loc = me?.location || {};
  const quests = Array.isArray(me?.quests) ? me.quests.map((q) => (typeof q === 'string' ? q : q?.title)).filter(Boolean) : [];
  ui.place.textContent = loc.label || '';               // on a narrow page the panel that says it is shut
  const row = (label, value) => [h('dt', { text: label }), h('dd', {}, value)];
  const list = (items) => (items.length
    ? h('ul', { class: 'plain-list' }, items.map((x) => h('li', { text: x })))
    : t('status.none'));
  setChildren(ui.statusList,
    row(t('status.character'), [h('strong', { text: c.name || '—' }), c.appearance ? h('span', { class: 'hint block', text: c.appearance }) : null]),
    row(t('status.location'), loc.label || loc.zone || '—'),
    // The shared world keeps no player quests yet (/me.quests is []): the row appears only when there are some.
    quests.length ? row(t('status.quests'), list(quests)) : null,
    // Flags (internal ids) and the state version are for the engine, not for players: the panel does not list them.
  );
}

/** What the player has, in a world that keeps count of it. */
function renderBag() {
  const bag = readBag(me?.bag);
  ui.bagPanel.hidden = !bag;
  if (!bag) return;
  ui.bagMoney.textContent = [bag.money.toLocaleString('zh-Hant'), bag.currency].filter(Boolean).join(' ');
  setChildren(ui.bagList, bag.items.length
    ? bag.items.map((i) => h('li', {}, h('span', { class: 'bag-name' }, i.name, i.about ? h('span', { class: 'hint block', text: i.about }) : null),
      h('span', { class: 'bag-count', text: [i.count, i.unit].filter(Boolean).join(' ') })))
    : h('li', { class: 'hint', text: t('bag.empty') }));
}

// Several turns on the same history page can be newer than the bag.
let historyRefresh = null;
function refreshAfterHistory() {
  const mine = life;
  if (historyRefresh === mine) return;
  historyRefresh = mine;
  queueMicrotask(() => {
    if (life !== mine || mine.signal.aborted) return;
    historyRefresh = null;
    refreshMe();
  });
}

async function refreshMe() {
  try {
    const revision = consentRevision;
    const { data } = await api.getMe();
    if (!takeMe(data?.me, revision)) return null;
    return me;
  } catch (err) {
    if (!handleAuthError(err)) showNotice(errorText(err), 'error');
    return null;
  }
}

/** What the opening card says may be another by now, for the world goes on by itself, and a fight may be over on another page: read again now and then, as long as either is there. */
async function lookAtOpening() {
  if (!readOpening(me?.opening) && !me?.fight) return;
  const asked = openingAsked += 1;
  const revision = consentRevision;
  try {
    const { data } = await api.getMe();
    if (asked === openingAsked && JSON.stringify(data?.me) !== JSON.stringify(me)) takeMe(data?.me, revision);
  } catch (err) {
    handleAuthError(err);
  }
}

/**
 * The world's name, day, hour and weather. The hour and the weather are those of the zone the player is in (`here`); a
 * server that does not say them gives the world's. Only the last answer asked for is taken, and `here` only for the zone
 * `/me` says: moved elsewhere meanwhile (another device, an operator), `/me` is read again first.
 */
async function loadWorld() {
  const asked = worldAsked += 1;
  try {
    const { data } = await api.getWorld();
    if (asked !== worldAsked) return;
    const w = data?.world || {};
    const { here } = data ?? {};
    if (here && here.zone !== me?.location?.zone) {
      const revision = consentRevision;
      const { data: fresh } = await api.getMe();
      if (asked !== worldAsked || !takeMe(fresh?.me, revision)) return;
      if (here.zone !== me.location?.zone) return;             // the next reading says it
    }
    const { period: phase, weather: sky } = here || { period: w.clock?.period, weather: w.weather };
    const parts = [];
    if (w.world_id) parts.push(t('header.world', { id: w.world_id }));
    if (w.clock && Number.isFinite(w.clock.day)) {
      const period = phase && has(`period.${phase}`) ? t(`period.${phase}`) : (phase || '');
      parts.push(t('header.clock', { day: w.clock.day + 1, period }));   // the API counts days from 0; players from 1
    }
    const ahead = aheadText(here);
    if (ahead) parts.push(ahead);
    const weather = sky ? weatherText(sky) : '';
    if (weather && weather !== sky) parts.push(t('header.weather', { weather }));   // an id with no words: not shown
    ui.worldInfo.replaceChildren(...parts.flatMap((text, i) => [i ? '　' : '', h('span', { text })]));     // (a line ends between them)
  } catch (err) {
    handleAuthError(err);
  }
}

async function loadAnnouncements(initial) {
  try {
    const { data } = await api.getAnnouncements({ after: initial ? null : annCursor, limit: 20 });
    const items = Array.isArray(data?.items) ? data.items : [];
    if (typeof data?.next === 'string' && data.next) annCursor = data.next;
    if (initial) ui.annList.replaceChildren();
    for (const item of items) ui.annList.prepend(renderAnnouncement(item));   // newest on top
    if (!ui.annList.children.length) ui.annList.append(h('li', { class: 'hint', text: t('ann.empty'), dataset: { empty: '1' } }));
    else if (items.length) ui.annList.querySelector('[data-empty]')?.remove();
    if (!initial && items.length) {
      unseenAnnouncements += items.length;
      updatePanelBadge();
    }
  } catch (err) {
    handleAuthError(err);
  }
}

function renderAnnouncement(item) {
  const kind = has(`ann.kind.${item.kind}`) ? t(`ann.kind.${item.kind}`) : '';
  return h('li', { class: `ann ann-${item.kind === 'notice' ? 'notice' : 'event'}` },
    h('p', { class: 'ann-meta' }, kind ? h('span', { class: 'tag', text: kind }) : null, formatTime(item.at)),
    h('p', { class: 'ann-text', text: item.text ?? '' }));
}

function formatTime(iso) {
  if (!iso) return null;
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return null;
  return h('time', { datetime: iso, text: d.toLocaleString(LOCALE, { month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit' }) });
}

function updatePanelBadge() {
  const open = ui.viewPlay.classList.contains('panel-open');
  if (open) unseenAnnouncements = 0;
  ui.panelBadge.textContent = unseenAnnouncements ? String(unseenAnnouncements) : '';
  ui.panelBadge.hidden = !unseenAnnouncements;
  ui.panelBadge.setAttribute('aria-label', unseenAnnouncements ? t('ann.newCount', { count: unseenAnnouncements }) : '');
}

// ───────────────────────────────── story log

function nearBottom() {
  const s = ui.storyScroll;
  return s.scrollHeight - s.scrollTop - s.clientHeight < 80;
}

function scrollToBottom(force = false) {
  if (force || nearBottom()) ui.storyScroll.scrollTop = ui.storyScroll.scrollHeight;
}

function makeEntry() {
  const actionText = h('span', { class: 'turn-action-text' });
  const narration = h('div', { class: 'turn-narration' });
  const meta = h('div', { class: 'turn-meta' });
  const article = h('article', { class: 'turn' },
    h('p', { class: 'turn-action' }, h('span', { class: 'sr-only', text: t('play.youDid') }), actionText),
    narration, meta);
  return { article, actionText, narration, meta, rendered: '' };
}

function entryFor(id, { prepend = false, before = null } = {}) {
  let e = id ? entries.get(id) : null;
  if (e) return e;
  e = makeEntry();
  if (id) entries.set(id, e);
  if (before) ui.storyLog.insertBefore(e.article, before);
  else if (prepend) ui.storyLog.prepend(e.article);
  else ui.storyLog.append(e.article);
  return e;
}

/** Put an entry where its turn is in the order of the server (`seq`): before the first later one, else at the end. One that is there already stays. */
function place(e, seq) {
  if (!Number.isInteger(seq)) return;
  e.article.dataset.seq = String(seq);
  const all = [...ui.storyLog.children];
  const at = all.indexOf(e.article);
  const later = all.findIndex((x) => x !== e.article && Number(x.dataset.seq) > seq);
  const earlier = all.findLastIndex((x) => x !== e.article && Number(x.dataset.seq) < seq);
  if (at === -1 || at < earlier || (later >= 0 && at > later)) ui.storyLog.insertBefore(e.article, all[later] ?? null);
}

/** Show the entry's narration, appending only the new part while it grows (screen readers hear each new segment once),
 *  replacing it when it changed some other way. The offered actions are the suggestion buttons, not part of the story. */
function setNarration(e, raw, passages = null) {
  const text = storyText(raw, passages);
  if (text === e.rendered) return;
  if (text.startsWith(e.rendered)) e.narration.append(document.createTextNode(text.slice(e.rendered.length)));
  else e.narration.replaceChildren(document.createTextNode(text));
  e.rendered = text;
}

function resendButton(action, turnId) {
  if (!canRestore(sends.turn(turnId)?.turn)) return null;
  return h('button', { type: 'button', class: 'btn btn-small', text: t('play.resend'), onclick: () => {
    const tr = sends.turn(turnId)?.turn;
    if (tr?.status === 'voided' && canRestore(tr)) fillAction(action, turnId);
  } });
}

function correctedHint() {
  return h('p', { class: 'hint turn-corrected', text: t('turn.corrected') });
}

/** What changed hands in a turn, as the server counts it: true whatever the story says. */
function tradeLine(trade) {
  return trade && h('p', { class: 'turn-trade', text: tradeText(trade) });
}

/** What a committed turn says besides its story. */
const committedHints = (tr, trade) => [tradeLine(trade), tr.corrected ? correctedHint() : null,
  tr.unconfirmed ? h('p', { class: 'hint turn-unconfirmed', text: t('turn.unconfirmed') }) : null];

function renderPastTurn(e, tr) {
  e.article.dataset.seq = String(tr.seq ?? '');
  e.actionText.textContent = tr.action ?? '';
  if (tr.status === 'committed') {
    e.article.classList.remove('turn-voided');
    setNarration(e, tr.narration ?? '', readPassages(tr.passages));
    setChildren(e.meta, ...committedHints(tr, readTrade(tr)));
  } else if (tr.status === 'voided') {
    e.article.classList.add('turn-voided');
    setChildren(e.meta, h('p', { class: 'turn-void', text: voidedText(tr.error) }),
      tr.action ? resendButton(tr.action, tr.id) : null);
  } else {
    e.article.classList.remove('turn-voided');
    if (tr.id !== me?.active_turn || (turn.phase !== Phase.IDLE && tr.id !== turn.turnId)) sends.watch(tr.id);         // (nothing else would tell when it is over)
    const text = tr.commit_unknown ? t('turn.commitUnknown') : tr.status === 'queued' ? t('turn.queuedZero') : t('turn.running');
    setChildren(e.meta, h('p', { class: 'hint', text }));
  }
}

/** A voided turn: that nothing changed is said only where it is certain. */
const voidedText = (error) => t(CORRECTABLE_VOID.has(error?.code) ? 'turn.voidedUnsure' : 'turn.voided', { reason: voidReason(error) });
/** Load the page of turns before the oldest shown. `newestPage`: the first load, which also gives the suggestions. */
async function loadOlder(newestPage = false) {
  if (olderLoading || olderDone) return;
  const mine = life;
  olderLoading = true;
  ui.btnOlder.disabled = true;
  ui.olderStatus.textContent = t('play.loadingOlder');
  ui.olderStatus.hidden = false;
  try {
    const { data } = await ours(() => api.listTurns({ limit: 20, before: oldestSeq }));
    const items = Array.isArray(data?.items) ? data.items : Array.isArray(data?.turns) ? data.turns : [];
    const scroller = ui.storyScroll;
    const fromBottom = scroller.scrollHeight - scroller.scrollTop;
    const first = ui.storyLog.firstElementChild;
    const doubtful = [];
    for (const tr of items.slice().reverse()) {          // the API is new → old; show old → new
      const r = sends.learn(tr);
      if (!r) continue;
      // learn may already have shown this turn, even when history was the first to say how it ended.
      if (!entries.has(r.id)) renderPastTurn(entryFor(r.id, { before: first }), r.turn);
      if (r.doubtful) doubtful.push(r.id);
    }
    if (doubtful.length) scheduleCorrectionCheck(doubtful, 0, oldestSeq);
    if (newestPage && turn.phase === Phase.IDLE) { turnSuggestions = currentSuggestions(null, items); renderGuidance(); }
    scroller.scrollTop = scroller.scrollHeight - fromBottom;  // keep the view where it was
    const page = nextTurnsPage(data, items, oldestSeq);
    oldestSeq = page.before;
    olderDone = page.done;
    ui.olderStatus.textContent = olderDone && entries.size ? t('play.noOlder') : '';
    ui.olderStatus.hidden = !ui.olderStatus.textContent;
  } catch (err) {
    if (!handleAuthError(err)) {
      ui.olderStatus.textContent = errorText(err);
      ui.olderStatus.hidden = false;
    }
  } finally {
    if (life === mine) olderLoading = false;
    ui.btnOlder.disabled = olderDone;
    ui.btnOlder.hidden = olderDone;
  }
}

// ───────────────────────────────── the current turn

const slowWatch = createSlowWatch({ sleep: (ms, signal) => sleep(ms, signal), say: (stage) => dispatch({ type: 'slow', stage }) });
function dispatch(ev) {
  turn = turnReducer(turn, ev);
  slowWatch(isWriting(turn));
  renderTurn();
}

function turnStatusText() {
  if (travelBusy) return t('travel.sendLater');
  if (turn.lost && isActive(turn.phase)) return t('turn.lost');               // wherever it was, and however the server was reached
  switch (turn.phase) {
    case Phase.SUBMITTING: return turn.attempt <= 1 && sends.looking(turn.action) ? t('turn.looking') : progressText(turn);
    case Phase.QUEUED: return progressText(turn);
    case Phase.RUNNING:
    case Phase.NARRATING: return turn.corrected && !turn.commitUnknown ? t('turn.correctedReceiving') : progressText(turn);
    case Phase.COMMITTED: return t('turn.committed');
    case Phase.VOIDED: return voidedText(turn.error);
    case Phase.FAILED: return failedText(turn.error, sends.uncertain(turn.action));
    default: return '';
  }
}

function renderTurnControls() {
  const active = isActive(turn.phase) || travelBusy;
  ui.btnSend.disabled = active;
  ui.actionInput.setAttribute('aria-busy', active ? 'true' : 'false');
  ui.btnCancelTurn.hidden = !(turn.turnId && !turn.commitUnknown && (turn.phase === Phase.QUEUED || turn.phase === Phase.RUNNING))
    && turn.phase !== Phase.SUBMITTING;
  const text = turnStatusText();
  if (ui.turnStatus.textContent !== text) ui.turnStatus.textContent = text;          // (written again it would be read out again)
  const tone = travelBusy ? '' : turn.phase === Phase.VOIDED || turn.phase === Phase.FAILED ? ' is-error' : turn.commitUnknown ? ' is-warning' : '';
  ui.turnStatus.className = `turn-status${tone}`;
  renderSuggestions();
  renderTravelAvailability();
}

function renderTurn() {
  renderTurnControls();
  if (!liveEntry) return;
  const stick = nearBottom();
  const e = liveEntry;
  e.actionText.textContent = turn.action;
  e.article.classList.toggle('turn-live', isActive(turn.phase));
  e.narration.setAttribute('aria-live', isActive(turn.phase) ? 'polite' : 'off');
  setNarration(e, isActive(turn.phase) ? narrationBody(visibleNarration(turn)) : visibleNarration(turn), turn.passages);
  if (turn.phase === Phase.VOIDED) {
    e.article.classList.add('turn-voided');
    setChildren(e.meta, h('p', { class: 'turn-void', text: voidedText(turn.error) }),
      turn.action ? resendButton(turn.action, turn.turnId) : null);
  } else if (turn.phase === Phase.FAILED) {
    showFailed(e, turn.action, turn.error);
  } else if (isActive(turn.phase)) {
    e.article.classList.remove('turn-voided');
    setChildren(e.meta, h('p', { class: 'hint pulse', text: turnStatusText() }));
  } else {
    e.article.classList.remove('turn-voided');
    setChildren(e.meta, ...committedHints(turn, turn.trade));
  }
  if (stick) scrollToBottom(true);
}

/** Why a send came to nothing; `unsure`: the server may have it all the same, so not that it was cancelled. */
const failedText = (error, unsure) => (unsure && has(`error.${error?.code}.unsure`) ? t(`error.${error.code}.unsure`) : errorText(error));

/** The entry of a send that was not accepted: why, and a button that sends it again. */
function showFailed(e, action, error, unsure = sends.uncertain(action)) {
  const said = e.said;
  e.article.classList.remove('turn-live');
  e.article.classList.add('turn-voided');
  setChildren(e.meta, h('p', { class: 'turn-void', text: failedText(error, unsure) }),
    unsure ? h('p', { class: 'hint', text: t('turn.uncertain') }) : null,
    // A stale control cannot retry another submission.
    unsure ? h('button', { type: 'button', class: 'btn btn-small', text: t('play.check'), onclick: () => { if (sends.pending(action)) lookForSent(); } })
      : !canRestore({ error }) ? null
      : h('button', { type: 'button', class: 'btn btn-small', text: t('play.retrySubmit'), onclick: () => { if (said && sends.all().includes(said) && !sends.pending(action)) submitAction(action, true); } }));
}

/**
 * There is news of a turn (sends.js), whichever answer it was in: it is over, or stands after all, or is found to be of words that
 * were sent here, or is one too many. The one place where a turn ends on this page.
 */
function turnChanged(r) {
  if (life.signal.aborted || !session) return;
  const tr = r.turn;
  const live = turn.turnId === r.id || (r.said !== null && r.said === liveSaid && !turn.turnId);
  const pending = r.said && openEntries.get(r.said.action);
  const kept = pending?.said === r.said ? pending : null;
  const shown = turn.turnId === r.id ? liveEntry : entries.get(r.id);
  if (kept) {
    openEntries.delete(r.said.action);
    if (shown && shown !== kept) kept.article.remove();
  }
  if (r.over) {
    const retry = openEntries.get(r.action) ?? (turn.phase === Phase.FAILED && liveSaid?.action === r.action ? liveEntry : null);
    if (tr.status === 'committed' && retry?.said?.spare && !retry.said.turn && !sends.has(r.action)) {   // the repeat never reached the server
      openEntries.delete(r.action);
      retry.article.remove();
      if (retry === liveEntry) {
        liveEntry = liveSaid = null;
        turn = initialTurnState();
        renderTurnControls();
      }
    }
    if (tr.status === 'committed') {
      const done = (send) => send && (send === r.said || send.repeats.includes(r.id));
      if (done(draftBeforeFill?.send)) dropUndo();
      if (filled?.turnId === r.id || done(returnedSend)) takeOut(r.action);
    }
    if (tr.status === 'voided' && r.said && !r.spare && canRestore(tr)) giveBack(r.action, r.said);
    if (live) { endLive(r); return; }
    if (r.id === me?.active_turn || (tr.status === 'committed' && tr.state?.state_version > me?.state_version)) refreshAfterHistory();
    if (r.spare && tr.status === 'voided') { (kept ?? entries.get(r.id))?.article.remove(); entries.delete(r.id); return; }       // (it only repeated what stands)
    const e = entries.get(r.id) ?? kept ?? (r.said ? entryFor(r.id) : null);
    if (!e) return;
    entries.set(r.id, e);
    if (!ui.storyLog.contains(e.article)) ui.storyLog.append(e.article);           // (kept over another sign-in)
    place(e, tr.seq);
    renderPastTurn(e, tr);
    if (r.doubtful) scheduleCorrectionCheck([r.id], 0);
  } else if (r.said && r.wanted) {                // its answer was lost, or came late: it is under way
    if (draftBeforeFill?.send === r.said) dropUndo();
    if (returnedSend === r.said) takeOut(r.action);
    if (turn.turnId === r.id) return;
    const e = shown ?? kept ?? entryFor(r.id);
    entries.set(r.id, e);
    place(e, tr.seq);
    if (!isActive(turn.phase)) attachTurn(r.id, false);
    else renderPastTurn(e, tr);
  } else if (r.said && !r.wanted && !entries.has(r.id) && (live ? turn.phase === Phase.FAILED : kept)) {     // it is there, and being cancelled: neither sent anew nor called cancelled
    const e = live ? liveEntry : kept;
    entries.set(r.id, e);
    if (live) { liveEntry = liveSaid = null; turn = initialTurnState(); }
    e.article.classList.remove('turn-voided');
    setChildren(e.meta, h('p', { class: 'hint', text: t('turn.cancelRequested') }));
    place(e, tr.seq);
    renderTurnControls();
  }
}
/** The live turn is over, or stands after all. */
function endLive(r) {
  entries.set(r.id, liveEntry);
  place(liveEntry, r.turn.seq);
  if (!turn.turnId) dispatch({ type: 'attach', turnId: r.id, action: r.action ?? '' });          // (sent here, and given up before it was known)
  dispatch({ type: 'snapshot', turn: r.turn });
  turnAbort?.abort();
  afterTurn(r);
}
/** These words are done: they are not in the input as if they were not. */
function takeOut(action) {
  if (validateAction(ui.actionInput.value).action === String(action ?? '').trim()) { ui.actionInput.value = ''; returnedSend = filled = null; updateActionCount(); }
}
/** The newest turns: whichever is one of the sends that got no answer is known then. */
async function recent(signal = undefined, before = null) {
  const { data } = await ours(() => api.listTurns({ limit: 20, signal, before }));
  const items = Array.isArray(data?.items) ? data.items : Array.isArray(data?.turns) ? data.turns : [];
  for (const tr of items.slice().reverse()) sends.learn(tr);
  return items;
}
/** The server may have a turn of words that are in the input again: the turn under way, or one of the newest. Whichever answers first. */
async function lookForSent() {
  const nap = (ms) => sleep(ms, life.signal);
  readPatiently(() => recent(), nap).catch(handleAuthError);
  try {
    const revision = consentRevision;
    const { data } = await readPatiently(() => api.getMe(), nap);
    if (takeMe(data?.me, revision) && me.active_turn && sends.any) {
      const id = me.active_turn;
      const tr = (await readPatiently(() => api.getTurn(id), nap)).data?.turn;
      if (tr?.id === id) sends.learn(tr);
    }
  } catch (err) { handleAuthError(err); }
}

/** Words that were not taken go back to the input. False: something else is written there by now. */
function giveBack(action, sent = liveSaid) {
  const now = validateAction(ui.actionInput.value).action;
  if (now === '') { ui.actionInput.value = action; returnedSend = sent; updateActionCount(); }
  return now === '' || now === action.trim();
}

async function submitAction(text, retry = false) {
  if (isActive(turn.phase) || travelBusy) return;
  const v = validateAction(text);
  if (!v.ok) {
    ui.actionError.textContent = t(`action.${v.reason}`);
    ui.actionInput.setAttribute('aria-invalid', 'true');
    return;
  }
  ui.actionError.textContent = '';
  ui.actionInput.setAttribute('aria-invalid', 'false');
  const version = me?.state_version;
  const zone = me?.location?.zone;                       // where the player saw themselves when they pressed: it goes there or nowhere
  const mine = life;
  const resume = olderLoading && turn.phase === Phase.IDLE ? me?.active_turn : null;
  const unsure = sends.uncertain(v.action);
  const sent = sends.press(v.action);
  ui.travelError.hidden = true;            // an earlier gate error (a pause, a busy server) is no longer current
  clearNotice();
  // The entry of this send when it is repeated; the last one refused for good is written over; others stay as they are.
  const refused = turn.phase === Phase.FAILED && !turn.turnId && ![...openEntries.values()].includes(liveEntry);
  liveEntry = openEntries.get(v.action) ?? (refused && liveEntry ? liveEntry : entryFor(null));
  if (draftBeforeFill?.send === sent) dropUndo();
  liveSaid = sent;
  liveEntry.said = sent;
  liveEntry.article.classList.remove('turn-voided');
  if (!unsure) ui.storyLog.append(liveEntry.article);          // the server has no turn of it: it will be the last (of one that it may have, its number says where)
  dispatch({ type: 'submit', action: v.action });
  if (!retry || returnedSend === sent) { forgetDraft(); takeOut(v.action); }
  scrollToBottom(true);
  const entry = liveEntry;
  let result;
  try {
    result = await sends.run(sent, { signal: mine.signal,
      post: (how) => api.postTurn(sent.id, v.action, { zone, ...how, beforeResend: () => stillIn(zone, how.signal),
        leaving() { if (me?.location?.zone !== zone) throw new ApiError({ code: 'zone_changed' }); how.leaving(); } }),
      place: (signal) => stillIn(zone, signal),
      find: recent,
      getTurn: async (id, signal) => (await api.getTurn(id, { signal })).data?.turn ?? null,
      onLook: renderTurn,
      onRetry: (attempt, err) => dispatch({ type: 'retry', attempt, code: whyAgain(err), retryAfter: err?.retryAfter ?? null }) });
  } catch (err) {
    if (mine.signal.aborted || handleAuthError(err)) return;
    const maybe = sends.uncertain(v.action);
    if (err?.code === 'known') {                           // the turn of before stands: there is no second one
      entry.article.remove();
      if (liveEntry !== entry) return;
      openEntries.delete(v.action);
      liveEntry = liveSaid = null;
      turn = initialTurnState();
      renderTurnControls();
      showNotice(t(err.turn.corrected ? 'turn.corrected' : 'error.known'));
      if (maybe) lookForSent();
      return;
    }
    if (err?.code === 'zone_changed' && err.status === 409) refreshMe();
    const back = canRestore({ uncertain: maybe, error: err }) && giveBack(v.action);                      // (it was done, only the record is gone: not offered anew)
    if (maybe || !back) openEntries.set(v.action, liveEntry); else openEntries.delete(v.action);       // (else they are nowhere but in this entry: the next send does not write over it)
    if (err?.code === 'fight_move') err.offer = { zone, version };
    dispatch({ type: 'submit_failed', error: err });
    if (resume && me?.active_turn === resume) attachTurn(resume, true);
    if (maybe) lookForSent();
    return;
  }
  if (turn.turnId !== null || liveEntry !== entry) return;  // another answer may already have finished or removed this entry
  openEntries.delete(v.action);
  if (result.kind === 'in_progress') {
    if (giveBack(v.action)) liveEntry.article.remove();
    else { openEntries.set(v.action, liveEntry); showFailed(liveEntry, v.action, new ApiError({ status: 409, code: 'turn_in_progress' })); }
    liveEntry = liveSaid = null;
    turn = initialTurnState();
    showNotice(t('error.turn_in_progress'));
    attachTurn(result.turnId, false);
    return;
  }
  showRateLimit(rateLimitFrom(result.headers));
  const shown = entries.get(result.turn.id);         // the turn was taken up before it was known to be this send's
  if (shown && shown !== liveEntry) shown.article.remove();
  entries.set(result.turn.id, liveEntry);
  place(liveEntry, result.turn.seq);
  dispatch({ type: 'accepted', turn: result.turn });
  scrollToBottom();
  if (isTerminal(turn.phase)) afterTurn(sends.turn(turn.turnId)); else followCurrentTurn();       // (not wanted any more: sends.js cancels it)
}

function showRateLimit(rl) {
  if (!rl) { ui.rateInfo.hidden = true; return; }
  ui.rateInfo.textContent = t('status.rateRemaining', { remaining: rl.remaining, limit: rl.limit });
  ui.rateInfo.hidden = false;
}

/** Before a send is repeated: the words were for the zone the player was in. Moved elsewhere (another tab), it ends. */
async function stillIn(zone, signal) {
  const revision = consentRevision;
  const { data } = await api.getMe({ signal });
  if (takeMe(data?.me, revision) && me?.location?.zone !== zone) throw new ApiError({ code: 'zone_changed' });
}

/**
 * Follow a turn that exists on the server (after reload, or turn_in_progress from another tab). What it says is read
 * first, however long that takes: the stream does not give the turn's action.
 */
async function attachTurn(turnId, resumed) {
  const known = sends.turn(turnId);
  if (known?.wanted === false || (known?.over && entries.has(turnId))) { renderTurnControls(); return; }                      // (what named it is older)
  const existing = entries.get(turnId);
  liveEntry = existing || entryFor(turnId);
  liveSaid = null;
  dispatch({ type: 'attach', turnId, action: existing?.actionText.textContent || '' });
  if (resumed) showNotice(t('turn.resumed'));
  try {
    const { data } = await readPatiently(() => api.getTurn(turnId), (ms) => sleep(ms, life.signal));
    if (data?.turn?.id !== turnId) throw new ApiError({ network: true });
    const r = sends.learn(data.turn);
    if (turn.turnId !== turnId || !isActive(turn.phase)) return;                               // (over: `endLive`)
    dispatch({ type: 'snapshot', turn: r?.turn });
  } catch (err) {
    if (!handleAuthError(err) && turn.turnId === turnId && isActive(turn.phase)) await turnLost(err);
    return;
  }
  followCurrentTurn();
}

/** The current turn cannot be followed. Not found may only mean that another player is signed in now: ask first. */
async function turnLost(err) {
  const missing = err instanceof ApiError && err.status === 404 && err.code === 'turn_not_found';
  const mine = life;
  if (missing && !await checkSession().catch(() => life === mine)) return;
  showNotice(missing ? t('turn.lost') : errorText(err), 'error');
  dispatch({ type: 'lost' });
}

async function followCurrentTurn() {
  turnAbort?.abort();
  const controller = new AbortController();
  turnAbort = controller;
  const turnId = turn.turnId;
  try {
    await followStream({
      stream: sseStream(({ lastEventId, signal }) => api.turnEvents(turnId, { lastEventId, signal })),
      poll: turnPoller((id, o) => api.getTurn(id, o), turnId),
      onEvent(ev) {
        if (ev.type === 'snapshot') ev = { ...ev, turn: sends.learn(ev.turn)?.turn };             // (what is known may be newer)
        else if (TURN_TERMINAL.has(ev.type)) sends.learn({ ...ev.data, id: turnId, status: ev.type, ...(turn.corrected && { corrected: turn.corrected }) });
        if (!controller.signal.aborted) dispatch(ev.type === 'snapshot' ? ev : { type: ev.type, data: ev.data });
      },
      onConnection: (mode) => dispatch({ type: 'connection', mode }),
      sleep: (ms) => sleep(ms, controller.signal),
      signal: controller.signal,
    });
  } catch (err) {
    if (controller.signal.aborted) return;
    if (handleAuthError(err)) return;
    await turnLost(err);
    return;
  } finally {
    if (turnAbort === controller) turnAbort = null;
  }
}

async function afterTurn({ spare = false } = {}) {
  if (turn.phase === Phase.COMMITTED) {
    const next = withTurnState(me, turn.state);
    if (next && (next !== me || !turn.state)) {
      turnSuggestions = turn.state?.fight ? [] : turn.suggestions;
      me = { ...next, active_turn: null, opening: null };
    }
    renderMe();
  } else if (turn.phase === Phase.VOIDED && turn.turnId && CORRECTABLE_VOID.has(turn.error?.code)) {
    scheduleCorrectionCheck([turn.turnId], 0);
  }
  if (turn.seq !== null && liveEntry) liveEntry.article.dataset.seq = String(turn.seq);
  if (turn.phase === Phase.VOIDED && spare) {              // it only repeated what stands: there is nothing to say of it
    liveEntry?.article.remove();
    entries.delete(turn.turnId);
    liveEntry = liveSaid = null;
    turn = initialTurnState();
  }
  renderTurnControls();
  await refreshMe();
  loadWorld();
}

/** Re-read a page of doubtful voids together. A turn may have moved off the page in the meantime. */
function scheduleCorrectionCheck(ids, attempt, before = null) {
  if (attempt >= RECHECK_DELAYS.length) return;
  if (attempt === 0) {
    ids = [...new Set(ids)].filter((id) => !rechecked.has(id));
    if (!ids.length) return;
    for (const id of ids) rechecked.add(id);
  }
  const mine = life;
  const doubtful = (id) => sends.turn(id)?.doubtful;
  const timer = setTimeout(async () => {
    recheckTimers.delete(timer);
    if (life !== mine || !ids.some(doubtful)) return;
    let items = [];
    try { items = await recent(undefined, before); } catch (err) { if (handleAuthError(err)) return; }
    for (const id of ids) {
      if (life !== mine) return;
      if (!doubtful(id) || items.some((tr) => tr.id === id)) continue;
      try { sends.learn((await api.getTurn(id)).data?.turn); } catch (err) { if (handleAuthError(err)) return; }
    }
    if (life === mine && ids.some(doubtful)) scheduleCorrectionCheck(ids, attempt + 1, before);
  }, RECHECK_DELAYS[attempt]);
  recheckTimers.add(timer);
}

async function cancelTurn() {
  const { turnId } = turn;
  if (turn.phase === Phase.SUBMITTING) { if (sends.cancel(turn.action)) showNotice(t('turn.cancelRequested')); return; }
  if (!turnId) return;
  ui.btnCancelTurn.disabled = true;
  const err = await sends.refuse(turnId);
  ui.btnCancelTurn.disabled = false;
  if (err && handleAuthError(err)) return;
  if (turn.turnId === turnId && isActive(turn.phase)) showNotice(err ? errorText(err) : t('turn.cancelRequested'), err ? 'error' : 'info');       // (else it says nothing about the one that is waited for now)
}

function updateActionCount() {
  const n = countChars(ui.actionInput.value.trim());
  ui.actionCount.textContent = t('play.counter', { count: n });
  ui.actionCount.classList.toggle('is-over', n > ACTION_MAX);
}

/** Enter sends; Shift+Enter is a new line; never while an input method is composing (CJK input). */
function enterSends(event, send) {
  if (event.key !== 'Enter' || event.shiftKey || event.altKey || event.isComposing || event.keyCode === 229) return;
  event.preventDefault();
  if (!event.repeat) send();
}

// ───────────────────────────────── guidance: opening card and suggested actions

/** Everything drawn from /me: the status panel, the opening card, the suggestions and travel between zones. */
function renderMe() {
  renderStatus();
  renderBag();
  renderGuidance();
  renderTravel();
  renderConsentEntry();
  renderSceneLink();
  // The notice changed while playing (a newer version): asked again, before anything else
  const asked = readConsent(me?.consent);
  if (!ui.viewPlay.hidden && mustAsk(asked) && !consentBusy && !(ui.consentDialog.open && consentRequired && consentShown === asked.currentVersion)) openConsent(true);
}

function renderGuidance() {
  const opening = readOpening(me?.opening);
  ui.openingCard.hidden = !opening;
  if (opening) {
    ui.openingTitle.textContent = opening.zoneName ? t('opening.title', { zone: opening.zoneName }) : t('opening.titleNoName');
    ui.openingIntro.textContent = opening.intro;
    ui.openingIntro.hidden = !opening.intro;
    setChildren(ui.openingQuests, opening.quests.map((q) => h('li', { text: q })));
    ui.openingQuestsBox.hidden = !opening.quests.length;
    ui.openingNoQuests.hidden = opening.quests.length > 0;   // a zone with nothing to finish: point at travel
    if (openingZone !== opening.zoneName) ui.openingCard.open = true;   // a new zone: show the card unfolded
  }
  openingZone = opening ? opening.zoneName : null;
  renderSuggestions();
}

/** The suggestion buttons above the input: what `/me` says one may do in the fight the player is in, else the opening's, else the newest committed turn's; hidden during a turn. */
function renderSuggestions() {
  const opening = readOpening(me?.opening);
  const offer = turn.phase === Phase.FAILED && turn.error?.offer;
  const here = offer && offer.zone === me?.location?.zone && offer.version === me?.state_version;
  const moves = cleanSuggestions(me?.fight?.moves ?? (here ? turn.error.details?.moves : null));
  const list = moves.length ? moves : opening ? currentSuggestions(opening) : turnSuggestions;
  const show = list.length > 0 && !isActive(turn.phase) && !ui.viewPlay.hidden;
  const shown = [...ui.suggestionsList.children].map((b) => b.textContent);
  if (shown.join('\n') !== list.join('\n')) {
    setChildren(ui.suggestionsList, list.map((text) => h('button', { type: 'button', class: 'btn btn-small suggestion',
      text, onclick: () => fillAction(text) })));
  }
  ui.suggestions.hidden = !show;
}

/** Put words in the action input (never send them): a suggestion, or those of a turn before. A draft the player typed can be brought back. */
function fillAction(text, turnId = null) {
  const current = ui.actionInput.value;
  const isOwnDraft = current.trim() !== '' && current !== text && current !== filled?.text && ![...ui.suggestionsList.children].some((b) => b.textContent === current);
  if (isOwnDraft) draftBeforeFill = { text: current, send: returnedSend };
  returnedSend = null;
  filled = { text, turnId };
  ui.actionInput.value = text;
  ui.actionError.textContent = '';
  ui.actionInput.setAttribute('aria-invalid', 'false');
  updateActionCount();
  ui.btnUndoFill.hidden = draftBeforeFill === null;
  ui.actionInput.focus();
  ui.actionInput.setSelectionRange(text.length, text.length);
}

function undoFill() {
  if (draftBeforeFill === null) return;
  ui.actionInput.value = draftBeforeFill.text;
  returnedSend = draftBeforeFill.send;
  forgetDraft();
  updateActionCount();
  ui.actionInput.focus();
}

function forgetDraft() {
  filled = null;
  dropUndo();
}

function dropUndo() {
  draftBeforeFill = null;
  ui.btnUndoFill.hidden = true;
}

// ───────────────────────────────── the 3D scene of the zone, where there is one (clients/shell)

let scenes = [];                 // { zone, query } of the site's own list, one for each zone a scene shows; none where the shell is not deployed

async function loadScenes() {
  let list = null;
  try {
    const response = await window.fetch('/clients/shell/scenes.json', { cache: 'no-cache', credentials: 'omit', redirect: 'error' });
    if (response.ok) list = await response.json();
  } catch { /* not there, or not a list: no link */ }
  const code = (x) => /^[\w-]+$/.test(x);
  scenes = Object.entries(list?.scenes ?? {}).filter(([id, s]) => code(id) && s && s.closed !== true)
    .flatMap(([id, s]) => {
      const query = `scene=${encodeURIComponent(id)}`;
      if (!s.areas) return [{ zone: s.zone, query }];
      const areas = Object.entries(s.areas);
      return areas.filter(([area]) => code(area)).map(([area, a]) => ({
        zone: a?.zone, query: areas.length === 1 ? query : `${query}&area=${encodeURIComponent(area)}`,
      }));
    }).filter(({ zone }) => typeof zone === 'string');
  renderSceneLink();
}

/** A way (back) to the 3D scene, only while the player is in the zone it shows. */
function renderSceneLink() {
  const zone = me?.location?.zone;
  const scene = ui.viewPlay.hidden ? null : scenes.find((s) => s.zone === zone);
  ui.linkScene.hidden = !scene;
  if (scene) ui.linkScene.setAttribute('href', `/clients/shell/?${scene.query}`);
}

// ───────────────────────────────── travel between zones

/** The page was opened to travel (`#travel`, a link of the 3D page). Whether that is shown now. */
function showTravel() {
  const url = new URL(window.location.href);
  if (url.hash !== '#travel' || ui.travelPanel.hidden) return false;
  window.history.replaceState(null, '', url.pathname + url.search);
  if (!ui.viewPlay.classList.contains('panel-open')) togglePanel();
  ui.travelHeading.focus();
  ui.travelPanel.scrollIntoView?.({ block: 'start' });
  return true;
}

function renderTravel() {
  const travel = readTravel(me?.travel);
  ui.travelPanel.hidden = !travel;
  if (!travel) { hideTravelConfirm(); return; }
  if (travelPending && !travel.destinations.some((d) => d.zoneId === travelPending.zoneId && d.direct === travelPending.direct)) hideTravelConfirm();
  const item = (d) => {
    const kind = d.direct ? t('travel.direct') : d.visited ? t('travel.visited') : t('travel.new');
    return h('li', {}, h('button', { type: 'button', class: 'btn btn-small travel-dest', dataset: { zone: d.zoneId },
      'aria-label': t('travel.goAria', { name: d.name, kind }), onclick: () => askTravel(d) },
    h('span', { class: 'travel-name', text: d.name }),
    h('span', { class: `tag ${d.visited ? 'tag-visited' : 'tag-new'}`, text: kind })));
  };
  // What is one step away comes first, the rest behind a line that opens; who has been somewhere already has it open
  const near = travel.destinations.filter((d) => d.near);
  const far = near.length ? travel.destinations.filter((d) => !d.near) : [];
  const first = near.length ? near : travel.destinations;
  ui.travelNear.hidden = !near.length;
  setChildren(ui.travelList, first.length ? first.map(item) : h('li', { class: 'hint', text: t('travel.empty') }));
  if (ui.travelFar.hidden) ui.travelFar.open = travel.destinations.some((d) => d.visited);
  ui.travelFar.hidden = !far.length;
  ui.travelFarHeading.textContent = t('travel.far', { count: far.length });
  setChildren(ui.travelFarList, far.map(item));
  renderTravelAvailability();
}

/** No travel while a turn is going on (the server says 409 turn_in_progress) or while a move is under way. */
function renderTravelAvailability() {
  if (!ui.travelPanel || ui.travelPanel.hidden) return;
  const blocked = isActive(turn.phase);
  for (const b of ui.travelPanel.querySelectorAll('.travel-dest')) b.disabled = blocked || travelBusy;
  ui.btnTravelGo.disabled = blocked || travelBusy;
  ui.travelBusy.hidden = !blocked;
}

function askTravel(dest) {
  travelPending = dest;
  ui.travelError.hidden = true;
  ui.travelConfirmText.textContent = t(dest.direct ? 'travel.confirm.direct' : 'travel.confirm', { name: dest.name });
  ui.travelConfirm.hidden = false;
  renderTravelAvailability();
  ui.btnTravelGo.focus();
}

function hideTravelConfirm(refocus = false) {
  const zone = travelPending?.zoneId;
  travelPending = null;
  ui.travelConfirm.hidden = true;
  if (refocus && zone) ui.travelPanel.querySelector(`button[data-zone="${CSS.escape(zone)}"]`)?.focus();
}

async function confirmTravel() {
  const dest = travelPending;
  if (!dest || travelBusy || isActive(turn.phase)) return;
  const mine = life;
  travelBusy = true;
  renderTurnControls();
  ui.travelError.hidden = true;
  ui.btnTravelGo.textContent = t('travel.going');
  renderTravelAvailability();
  try {
    const revision = consentRevision;
    const { data } = await api.travel(dest.zoneId);
    const next = data?.me ?? data;
    hideTravelConfirm();
    if (next == null) { if (!await refreshMe()) return; }
    else if (!takeMe(next, revision)) return;
    if (life !== mine) return;
    showNotice(t('travel.done', { name: dest.name }));
    if (ui.viewPlay.classList.contains('panel-open')) togglePanel();       // narrow screens: back to the story
    ui.actionInput.focus();
    loadWorld();
  } catch (err) {
    if (handleAuthError(err)) return;
    const code = err instanceof ApiError ? err.code : null;
    ui.travelError.textContent = code === 'turn_in_progress' || code === 'invalid_destination'
      ? t(`travel.error.${code}`) : errorText(err);
    ui.travelError.hidden = false;
    hideTravelConfirm();
    if (code === 'invalid_destination') await refreshMe();
    if (code === 'turn_in_progress' && err.details?.turn_id && !isActive(turn.phase)) attachTurn(err.details.turn_id, false);
  } finally {
    if (life === mine) { travelBusy = false; renderTurnControls(); }
    ui.btnTravelGo.textContent = t('travel.confirmGo');
    renderTravelAvailability();
  }
}

// ───────────────────────────────── support

/** The header entry says support is closed when the session says so; an older server without it keeps the entry. */
function applySupportAvailability() {
  const closed = session?.support?.available === false;
  ui.btnSupport.disabled = closed;
  ui.btnSupport.textContent = t(closed ? 'header.supportUnavailable' : 'header.support');
  ui.btnSupport.setAttribute('aria-label', t(closed ? 'header.supportUnavailable' : 'header.supportAria'));
}

/** The support's display name from /session (`support.display_name`), or the generic one. */
function supportAgentName() {
  const name = session?.support?.display_name;
  return typeof name === 'string' && name.trim() ? name : t('support.agent');
}

async function openSupport() {
  if (session?.support?.available === false) return;
  if (!ui.supportDialog.open) ui.supportDialog.showModal();
  ui.supportInput.focus();
  if (supportBusy) return;
  ui.supportError.hidden = true;
  await loadSupport();
}

/** Show the conversation, and follow a message still waiting for its reply (sent from another tab, or before a reload). */
async function loadSupport() {
  const read = ++supportRead;
  try {
    const { data } = await ours(() => api.listSupport({ limit: 20 }));
    if (read !== supportRead) return false;
    const items = Array.isArray(data?.items) ? data.items : [];
    ui.supportLog.replaceChildren();
    let waiting = null;
    for (const m of items) {
      const view = renderSupportMessage(m);
      if (m?.status === 'pending' && typeof m.id === 'string') waiting = { id: m.id, view };
    }
    if (!items.length) ui.supportLog.append(h('p', { class: 'hint', text: t('support.empty'), dataset: { empty: '1' } }));
    ui.supportLog.scrollTop = ui.supportLog.scrollHeight;
    if (waiting && !supportBusy) followSupport(waiting.id, waiting.view);
    return true;
  } catch (err) {
    if (handleAuthError(err) || read !== supportRead) return false;
    ui.supportError.textContent = err instanceof ApiError && err.code === 'support_unavailable' ? t('support.unavailable') : errorText(err);
    ui.supportError.hidden = false;
    return false;
  }
}

function renderSupportMessage(m) {
  ui.supportLog.querySelector('[data-empty]')?.remove();
  const reply = h('p', { class: 'support-text' });
  const replyState = h('p', { class: 'hint' });
  const box = h('div', { class: 'support-msg' },
    h('div', { class: 'support-you' }, h('p', { class: 'support-who', text: t('support.you') }), h('p', { class: 'support-text', text: m.text ?? '' })),
    h('div', { class: 'support-agent' }, h('p', { class: 'support-who', text: supportAgentName() }), reply, replyState));
  ui.supportLog.append(box);
  const view = { reply, replyState, text: '' };
  if (typeof m.reply === 'string' && m.reply) { view.text = m.reply; reply.textContent = m.reply; }
  if (m.status === 'failed') replyState.textContent = t('support.failed', { reason: voidReason(m.error) });
  else if (m.status === 'pending') replyState.textContent = t('support.pending');
  return view;
}

async function sendSupport() {
  if (supportBusy) return;
  const draft = ui.supportInput.value;
  const v = validateSupportText(draft);
  if (!v.ok) {
    ui.supportError.textContent = t(`support.text.${v.reason}`);
    ui.supportError.hidden = false;
    return;
  }
  ui.supportError.hidden = true;
  supportRead += 1;
  supportBusy = true;
  ui.supportSend.disabled = true;
  let result, sent;
  try {
    sent = supportSends.press(v.text);
    supportDraftId = sent.id;
    result = await supportSends.run(sent, { signal: life.signal, post: (how) => api.postSupport(sent.id, v.text, how) });
  } catch (err) {
    if (handleAuthError(err)) return;
    supportBusy = false;
    ui.supportSend.disabled = false;
    ui.supportError.textContent = supportSends.uncertain(v.text) ? t('support.uncertain')
      : err instanceof ApiError && err.code === 'support_unavailable' ? t('support.unavailable')
      : err?.code === 'aged' ? t('support.aged') : errorText(err);
    ui.supportError.hidden = false;
    return;
  }
  if (result.kind === 'in_progress') {
    // One message waits for its reply at a time: keep what was typed, say so, and follow the one that is waiting.
    supportBusy = false;
    ui.supportSend.disabled = false;
    ui.supportError.textContent = t('error.message_in_progress');
    ui.supportError.hidden = false;
    await loadSupport();
    return;
  }
  if (supportDraftId === sent.id && ui.supportInput.value === draft) ui.supportInput.value = '';
  const view = renderSupportMessage({ text: v.text, status: 'pending' });
  ui.supportLog.scrollTop = ui.supportLog.scrollHeight;
  await followSupport(result.turn.id, view);
}

/** Follow one support message to its reply (or failure), over SSE with polling as the fallback. */
async function followSupport(messageId, view) {
  supportAbort?.abort();
  const controller = new AbortController();
  supportAbort = controller;
  supportBusy = true;
  ui.supportSend.disabled = true;
  const onEvent = (ev) => {
    if (ev.type === 'reply' && typeof ev.data?.text === 'string') {
      view.text += ev.data.text;
      view.reply.append(document.createTextNode(ev.data.text));
    } else if (ev.type === 'done') {
      const full = typeof ev.data?.text === 'string' ? ev.data.text : view.text;
      if (full !== view.text) { view.reply.textContent = full; view.text = full; }
      view.replyState.textContent = '';
    } else if (ev.type === 'failed') {
      view.replyState.textContent = t('support.failed', { reason: voidReason(ev.data?.error) });
    }
    ui.supportLog.scrollTop = ui.supportLog.scrollHeight;
  };
  try {
    await followStream({
      stream: sseStream(({ lastEventId, signal }) => api.supportEvents(messageId, { lastEventId, signal })),
      poll: async () => {
        // the one message (GET /support/messages/{id}); a missing one is 404 message_not_found, said as such
        const { data } = await api.getSupportMessage(messageId);
        const m = data?.message;
        if (!m || m.id !== messageId || m.status === 'pending') return null;
        return m.status === 'failed'
          ? { type: 'failed', data: { error: m.error }, terminal: true }
          : { type: 'done', data: { text: m.reply ?? view.text }, terminal: true };
      },
      onEvent,
      known: SUPPORT_EVENTS,
      terminal: SUPPORT_TERMINAL,
      sleep: (ms) => sleep(ms, controller.signal),
      signal: controller.signal,
    });
    if (ui.supportError.textContent === t('error.message_in_progress')) ui.supportError.hidden = true;
  } catch (err) {
    if (!controller.signal.aborted && !handleAuthError(err)) view.replyState.textContent = errorText(err);
  } finally {
    if (supportAbort === controller) {
      supportAbort = null;
      supportBusy = false;
      ui.supportSend.disabled = false;
    }
  }
}

// ───────────────────────────────── consent to data collection (RFC-0004 §2.18)

/** Before a character exists there is no /me, but the player can still withdraw. */
function renderConsentEntry(view = null) {
  const playing = view ? view === 'play' : !ui.viewPlay.hidden;
  const creating = view ? view === 'create' : !ui.view_create.hidden;
  ui.btnConsent.hidden = !(creating && session?.accepts.includes('consent_version')) && !(playing && readConsent(me?.consent));
}

/**
 * Before the play view: a player the server asks and who has not answered the current notice answers first. The
 * loading view stays behind the dialog; logging out is still possible from the dialog.
 */
async function enterPlayAfterConsent() {
  if (mustAsk(readConsent(me?.consent))) {
    show('loading');
    setChildren(ui.loadingBox, h('p', { text: t('consent.waiting') }));
    const answered = await new Promise((resolve) => {
      consentWaiter = resolve;
      if (!openConsent(true)) endConsent(true);
    });
    if (!answered) return;                       // the session ended meanwhile
  }
  await enterPlay();
}

/**
 * Show the question and the notice. `required`: before play (or the notice changed), with no way to close it but an
 * answer (or logging out); otherwise from the header, to read the notice again and change the answer. Neither answer
 * is preselected or focused: focus goes to the notice. Returns false when the server does not ask.
 */
function openConsent(required) {
  const consent = readConsent(me?.consent);
  const withdraw = !ui.view_create.hidden && !consent;
  if (!consent && !withdraw) return false;
  const version = consent?.currentVersion ?? null;
  const another = ui.consentDialog.open && consentShown !== version;
  consentRequired = required;
  consentShown = version;
  ui.consentLead.textContent = withdraw ? '' : t(required ? 'consent.leadRequired' : 'consent.leadReview');
  ui.consentQuestion.textContent = withdraw ? t('consent.withdraw') : consent.question;
  const paragraphs = noticeParagraphs(consent?.notice);
  setChildren(ui.consentNotice, paragraphs.length
    ? paragraphs.map((text) => h('p', { text }))
    : h('p', { class: 'hint', text: t('consent.noNotice') }));
  ui.consentNotice.scrollTop = 0;
  ui.consentCurrent.textContent = withdraw ? '' : t(consentStateKey(consent));
  ui.consentError.hidden = true;
  ui.btnConsentClose.hidden = required;
  ui.btnConsentLogout.hidden = !required;
  setConsentBusy(false);
  // Another notice in the place of the last: a press that was meant for that one, or began on it, answers nothing
  if (consentChoices !== version) newConsentChoices();
  ui.btnConsentAgree.hidden = withdraw;
  if (another) { setConsentBusy(true); ui.consentCurrent.textContent = t(consentStateKey(consent)); const shown = consentShown; setTimeout(() => { if (consentShown === shown) setConsentBusy(false); }, SETTLE_MS); }
  if (!ui.consentDialog.open) ui.consentDialog.showModal();
  ui.consentNotice.focus();
  return true;
}

let consentChoices;                                       // the version its buttons are for
/** Buttons of their own for each notice: one that was pressed for the last one is not there when it is let go. */
function newConsentChoices() {
  const version = consentShown;
  for (const [key, collect] of [['btnConsentAgree', true], ['btnConsentDecline', false]]) {
    const old = ui[key];
    const b = h('button', { type: 'button', class: old.className, text: old.textContent, onclick: () => { if (consentShown === version) answerConsent(collect); } });
    old.after(b);
    old.remove();
    b.id = old.id;
    ui[key] = b;
  }
  consentChoices = version;
}

function setConsentBusy(busy) {
  consentBusy = busy;
  ui.btnConsentAgree.disabled = busy;
  ui.btnConsentDecline.disabled = busy;
  if (busy) ui.consentCurrent.textContent = t('consent.saving');
}

/** Close the dialog and let a wait before play go on (`answered`) or end (the session ended). */
function endConsent(answered) {
  consentRequired = false;
  if (ui.consentDialog.open) ui.consentDialog.close();
  const resolve = consentWaiter;
  consentWaiter = null;
  resolve?.(answered);
}

async function answerConsent(collect) {
  if (consentBusy || !ui.consentDialog.open || (collect && ui.btnConsentAgree.hidden)) return;
  ui.consentError.hidden = true;
  setConsentBusy(true);
  const answered = consentShown, client = api;
  const choice = latestChoice = {};
  try {
    const { data } = await writeConsent(() => client.setConsent(collect, answered));
    if (client !== api || life.signal.aborted) return;
    if (data?.me === null) {
      if (choice !== latestChoice) return;
      if (ui.view_create.hidden || collect) { startOver(); return; }
      endConsent(true);
      showNotice(t('consent.saved.declined'));
      return;
    }
    const next = data?.me ?? data;
    const stale = olderMe(next);
    if (!takeMe(next, null) || choice !== latestChoice) return;
    if (stale) {
      const revision = consentRevision;
      const { data: fresh } = await client.getMe();
      if (choice !== latestChoice || !takeMe(fresh?.me, revision)) return;
    }
    if (choice !== latestChoice) return;
    if (mustAsk(readConsent(me?.consent))) { openConsent(true); return; }
    endConsent(true);
    const current = readConsent(me?.consent);
    showNotice(t(!current ? 'consent.gone' : current.state === (collect ? 'granted' : 'declined')
      ? `consent.saved.${current.state}` : consentStateKey(current)));
  } catch (err) {
    if (client !== api || handleAuthError(err) || choice !== latestChoice) return;
    if (err instanceof ApiError && err.code === 'not_found') {
      // The server does not ask any more (its deployment turned it off): nothing to answer.
      consentRevision += 1;
      if (me) me = { ...me, consent: undefined };
      endConsent(true);
      if (!ui.viewPlay.hidden) renderMe();
      showNotice(t('consent.gone'));
      return;
    }
    if (err instanceof ApiError && err.code === 'consent_changed') {     // nothing was recorded: they read another notice
      try {
        const revision = consentRevision;
        const { data } = await api.getMe();
        if (!data?.me) throw new ApiError({ network: true });
        if (choice !== latestChoice || !takeMe(data.me, revision)) return;
        const must = mustAsk(readConsent(me?.consent));        // what they read is no answer to this one
        if (consentWaiter && !must) { endConsent(true); showNotice(t('consent.elsewhere')); return; }      // answered elsewhere: on with the game
        if (!openConsent(must)) { endConsent(true); return; }
      } catch (failure) { if (handleAuthError(failure)) return; }
    }
    if (choice !== latestChoice) return;
    if (!ui.consentDialog.open) { showNotice(t('consent.saveFailed') + errorText(err), 'error'); return; }
    const consent = readConsent(me?.consent);
    ui.consentCurrent.textContent = consent ? t(consentStateKey(consent)) : '';
    ui.consentError.textContent = errorText(err);
    ui.consentError.hidden = false;
  } finally {
    if (choice === latestChoice) {
      latestChoice = null;
      if (consentShown === answered) setConsentBusy(false);        // (another one has its own wait)
      ui.consentCurrent.textContent = me?.consent ? t(consentStateKey(readConsent(me.consent)) ?? 'consent.current.unanswered') : '';
    }
  }
}

// ───────────────────────────────── logout and theme

async function logout() {
  ui.btnLogout.disabled = true;
  try {
    await api.logout();
  } catch (err) {
    if (err?.name === 'AbortError' || (err?.code === 'view_changed' && !err.renewed)) return;    // another view by then: not signed out
    if (err.code === 'logged_out_unsaved') { startOver(err.code); return; }
    if (!(err instanceof ApiError && err.status === 401)) {
      if (ui.consentDialog.open) {                  // the notice is behind the dialog: say it in the dialog
        ui.consentError.textContent = errorText(err);
        ui.consentError.hidden = false;
      } else showNotice(errorText(err), 'error');
      ui.btnLogout.disabled = false;
      return;
    }
  }
  ui.btnLogout.disabled = false;
  startOver();
}

function initTheme() {
  let theme = 'dark';
  try { theme = window.localStorage.getItem(THEME_KEY) === 'light' ? 'light' : 'dark'; } catch { /* storage blocked */ }
  document.documentElement.dataset.theme = theme;
}

function toggleTheme() {
  const next = document.documentElement.dataset.theme === 'light' ? 'dark' : 'light';
  document.documentElement.dataset.theme = next;
  try { window.localStorage.setItem(THEME_KEY, next); } catch { /* storage blocked */ }
}

function togglePanel() {
  const open = !ui.viewPlay.classList.contains('panel-open');
  ui.viewPlay.classList.toggle('panel-open', open);
  ui.btnPanel.setAttribute('aria-expanded', open ? 'true' : 'false');
  updatePanelBadge();
  if (open) ui.sidePanel.focus();
}

// ───────────────────────────────── wiring

function bind() {
  const ids = {
    topbar: 'topbar', worldInfo: 'world-info', place: 'place', notice: 'notice', btnSupport: 'btn-support', btnLogout: 'btn-logout',
    linkScene: 'link-scene', travelHeading: 'travel-heading', btnTheme: 'btn-theme', btnPanel: 'btn-panel', panelBadge: 'panel-badge',
    view_loading: 'view-loading', loadingBox: 'loading-box', view_login: 'view-login', view_create: 'view-create',
    view_play: 'view-play', viewPlay: 'view-play', loginError: 'login-error', loginLink: 'login-link',
    createForm: 'create-form', createName: 'create-name', createNameError: 'create-name-error',
    createNameCount: 'create-name-count', createAppearance: 'create-appearance',
    createAppearanceError: 'create-appearance-error', createAppearanceCount: 'create-appearance-count',
    createError: 'create-error', createSubmit: 'create-submit',
    storyScroll: 'story-scroll', storyLog: 'story-log', btnOlder: 'btn-older',
    olderStatus: 'older-status', olderSentinel: 'older-sentinel',
    actionForm: 'action-form', actionInput: 'action-input', actionError: 'action-error', actionCount: 'action-count',
    btnSend: 'btn-send', btnCancelTurn: 'btn-cancel-turn', turnStatus: 'turn-status',
    sidePanel: 'side-panel', statusList: 'status-list', btnRefreshStatus: 'btn-refresh-status', rateInfo: 'rate-info',
    annList: 'ann-list',
    openingCard: 'opening-card', openingTitle: 'opening-title', openingIntro: 'opening-intro',
    openingQuests: 'opening-quests', openingQuestsBox: 'opening-quests-box', openingNoQuests: 'opening-no-quests',
    suggestions: 'suggestions', suggestionsList: 'suggestions-list', btnUndoFill: 'btn-undo-fill',
    bagPanel: 'bag-panel', bagMoney: 'bag-money', bagList: 'bag-list', travelPanel: 'travel-panel', travelNear: 'travel-near', travelList: 'travel-list', travelFar: 'travel-far', travelFarHeading: 'travel-far-heading',
    travelFarList: 'travel-far-list', travelBusy: 'travel-busy', travelConfirm: 'travel-confirm',
    travelConfirmText: 'travel-confirm-text', btnTravelGo: 'btn-travel-go', btnTravelCancel: 'btn-travel-cancel',
    travelError: 'travel-error',
    supportDialog: 'support-dialog', supportLog: 'support-log', supportError: 'support-error',
    supportForm: 'support-form', supportInput: 'support-input', supportSend: 'support-send', btnSupportClose: 'btn-support-close',
    btnConsent: 'btn-consent', consentDialog: 'consent-dialog', consentLead: 'consent-lead',
    consentQuestion: 'consent-question', consentNotice: 'consent-notice', consentCurrent: 'consent-current',
    consentError: 'consent-error', btnConsentAgree: 'btn-consent-agree', btnConsentDecline: 'btn-consent-decline',
    btnConsentClose: 'btn-consent-close', btnConsentLogout: 'btn-consent-logout',
  };
  for (const [key, id] of Object.entries(ids)) {
    ui[key] = document.getElementById(id);
    if (!ui[key]) throw new Error(`missing #${id}`);
  }

  ui.createName.addEventListener('input', () => { updateCreateCounters(); checkName(false); });
  ui.createAppearance.addEventListener('input', () => { updateCreateCounters(); checkAppearance(); });
  ui.createForm.addEventListener('submit', onCreateSubmit);

  ui.actionForm.addEventListener('submit', (e) => { e.preventDefault(); submitAction(ui.actionInput.value); });
  ui.actionInput.addEventListener('keydown', (e) => enterSends(e, () => submitAction(ui.actionInput.value)));
  ui.actionInput.addEventListener('input', () => { returnedSend = null; updateActionCount(); ui.actionError.textContent = ''; forgetDraft(); });
  ui.btnUndoFill.addEventListener('click', undoFill);
  ui.btnTravelGo.addEventListener('click', confirmTravel);
  ui.btnTravelCancel.addEventListener('click', () => hideTravelConfirm(true));
  ui.btnCancelTurn.addEventListener('click', cancelTurn);
  ui.btnOlder.addEventListener('click', () => loadOlder());
  ui.btnRefreshStatus.addEventListener('click', refreshMe);
  if ('IntersectionObserver' in window) {
    new IntersectionObserver((records) => {
      if (records.some((r) => r.isIntersecting) && !ui.viewPlay.hidden && entries.size) loadOlder();
    }, { root: ui.storyScroll, rootMargin: '200px 0px 0px 0px' }).observe(ui.olderSentinel);
  }

  ui.btnSupport.addEventListener('click', openSupport);
  ui.btnSupportClose.addEventListener('click', () => ui.supportDialog.close());
  ui.supportForm.addEventListener('submit', (e) => { e.preventDefault(); sendSupport(); });
  ui.supportInput.addEventListener('input', () => { supportDraftId = null; });
  ui.supportInput.addEventListener('keydown', (e) => enterSends(e, sendSupport));

  ui.btnConsent.addEventListener('click', () => openConsent(false));
  ui.btnConsentClose.addEventListener('click', () => { if (!consentRequired) endConsent(false); });
  ui.btnConsentLogout.addEventListener('click', logout);
  // Escape (or the browser's own close) never dismisses a question that must be answered
  ui.consentDialog.addEventListener('cancel', (e) => { if (consentRequired) e.preventDefault(); });
  ui.consentDialog.addEventListener('close', () => {
    // (a browser may close a modal dialog on a second Escape whatever `cancel` says: it is shown again at once)
    if (consentRequired && session) {
      queueMicrotask(() => {
        if (consentRequired && !ui.consentDialog.open) { ui.consentDialog.showModal(); ui.consentNotice.focus(); }
      });
    }
  });

  ui.btnLogout.addEventListener('click', logout);
  const returned = together(onReturn);
  document.addEventListener('visibilitychange', returned);
  window.addEventListener('focus', returned);
  window.addEventListener('pageshow', (e) => { if (e.persisted) returned(); });    // back from the browser's page cache
  ui.btnTheme.addEventListener('click', toggleTheme);
  ui.btnPanel.addEventListener('click', togglePanel);
  ui.sidePanel.addEventListener('keydown', (e) => { if (e.key === 'Escape' && ui.viewPlay.classList.contains('panel-open')) { togglePanel(); ui.btnPanel.focus(); } });
  updateActionCount();
}

applyI18n(document, t);
document.title = t('app.title');
initTheme();
bind();
start();
