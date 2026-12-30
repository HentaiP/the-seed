// The web client's UI. Views: loading → login | create character | play. All text from strings.js; all dynamic
// content inserted as text nodes (dom.js). Credentials: the HttpOnly session cookie (never visible here) and the
// CSRF value held in memory by api.js. localStorage holds only the theme choice.

import { createApi, rateLimitFrom, within, ApiError } from './api.js';
import { applyI18n, h, setChildren } from './dom.js';
import { t, has, progressText, LOCALE, weatherText } from './strings.js';
import { initialTurnState, turnReducer, visibleNarration, isActive, isTerminal, isWriting, Phase } from './turn-state.js';
import { createSlowWatch, createTurnSends, createSupportSender, isLastTurn, isRetryable, whyAgain, followStream, readPatiently, sseStream, turnPoller, nextTurnsPage,
  SUPPORT_EVENTS, SUPPORT_TERMINAL } from './turns.js';
import { validateCharacterName, validateAppearance, validateAction, validateSupportText, countChars, normalName,
  describeNameChar, NAME_MAX, APPEARANCE_MAX, ACTION_MAX } from './validate.js';
import { oneMore, together, uuid4, sleep } from './util.js';
import { narrationBody, readOpening, readPassages, readTravel, currentSuggestions, storyText, withTurnState } from './guidance.js';
import { createSessionCheck, isSamePlayer, isSameView, provenRead, readSession } from './session.js';
import { readConsent, mustAsk, noticeParagraphs, consentStateKey } from './consent.js';

const LOGIN_ERRORS = new Set(['denied', 'state_invalid', 'not_member', 'unavailable', 'expired', 'logged_out_unsaved']);
const SETTLE_MS = 700;              // another notice in the dialog: what is pressed this soon was meant for the last one
const CORRECTABLE_VOID = new Set(['internal', 'server_restarted']);   // the server may later say it committed
const LOOK_MS = 10000;          // the look before the same words are sent again
const RECHECK_DELAYS = [5000, 20000, 60000];                         // one re-read of a voided turn, three tries at most
const POLL_MS = 60000;
const THEME_KEY = 'seed.theme';

// What the page shows is of one player and one view (session.js). `life` is that: every request and wait of it carries its
// signal, so nothing it began goes on once it is over. Another view of the same player begins a new one on this page
// (startAgain); signing out, or another player, ends the last one and loads the page anew (startOver).
let life;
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
let supportRead = 0;
let inputsAside = null;
let turnSuggestions = [];      // suggestions of the newest committed turn (the opening's take precedence)
let openingZone = null;        // the zone name of the opening card shown, to reopen it for a new zone
let draftBeforeFill = null;    // what the player had typed before a suggestion, or words said before, replaced it (for "undo")
let filled = null;             // what replaced it
let travelBusy = false;
let travelPending = null;      // the destination waiting for confirmation
const recheckTimers = new Set();
const maybeStands = new Map(); // action → ids of its turns voided for no reason of the words: looked at before the same words are sent again
let lookedInto = null;         // the words that are, now: nothing else is sent meanwhile, and nobody moves
let consentRequired = false;   // the consent dialog asks before play: it cannot be closed without an answer
let consentWaiter = null;      // resolves the wait before the play view (true: answered; false: the session ended)
let consentBusy = false;
let consentSaving = false;
let consentRevision = 0;
let consentShown = null;       // the version of the notice the dialog shows

const sends = createTurnSends({
  recent: () => ours(() => api.listTurns({ limit: 20 })),
  postTurn: (id, action, how) => api.postTurn(id, action, how),
  newId: () => uuid4(),
  sleep: (ms) => sleep(ms, life.signal),
  onRetry: (attempt, err) => dispatch({ type: 'retry', attempt, code: whyAgain(err),
    retryAfter: err?.retryAfter ?? null }),
});
const supportSender = createSupportSender({
  postSupport: (id, text, how) => api.postSupport(id, text, how),
  newId: () => uuid4(),
  sleep: (ms) => sleep(ms, life.signal),
});

// ───────────────────────────────── errors and notices

function errorText(err) {
  if (!(err instanceof ApiError) || err.network) return t('error.network');
  const key = `error.${isLastTurn(err) ? 'last_turn' : err.code}`;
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
  if (code && has(`void.${code}`)) return t(`void.${code}`);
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
  if (err.code === 'view_changed') return true;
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
  clearInterval(pollTimer);
  pollTimer = null;
}

function newLife() {
  life = new AbortController();
  api = createApi({ signal: life.signal, renewSession: () => checkSession(), beforeWrite: () => lookAgain.running,
    guard, viewChanged: (method) => startAgain(method !== 'GET') });   // (an answer to a life that is over is not heard)
}

/** End this life: stop everything it began, and take what the server said to it off the page. Keep the inputs off the page until the same player is back. */
function endLife() {
  inputsAside ??= { action: ui.actionInput.value, question: ui.supportInput.value, support: ui.supportDialog.open,
    name: ui.createName.value, appearance: ui.createAppearance.value };
  if (ui.supportDialog.open) ui.supportDialog.close();
  ui.actionInput.value = ui.supportInput.value = '';
  ui.createForm.reset();
  supportRead += 1;
  life.abort();
  stopActivity();
  api.setCsrf(null);
  session = null;
  me = null;
  turn = initialTurnState();
  liveEntry = null;
  entries.clear();
  ui.storyLog.replaceChildren();
  turnSuggestions = [];
  openingZone = null;
  travelPending = null;
  renderMe();
  consentSaving = false;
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
  maybeStands.clear();
  lookedInto = null;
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
 * and did not send stays in memory: start() keeps it for the same player only, and nothing sends it by itself. A send
 * on its way goes back to the input (or stays in the story, when something else is typed there) with its id, so sending
 * it again makes no second turn; one refused before keeps its entry. `refused`: something the player pressed was not done because of this; it is said.
 */
function startAgain(refused = false) {
  if (life.signal.aborted) return;
  const { phase, action, error } = turn;
  const entry = liveEntry;
  const unsure = phase === Phase.SUBMITTING && (sends.uncertain(action) || !refused);       // what became of the words on their way
  if (phase === Phase.SUBMITTING && !ui.actionInput.value.trim()) { ui.actionInput.value = action; updateActionCount(); }
  else if ((phase === Phase.SUBMITTING || phase === Phase.FAILED) && entry && validateAction(ui.actionInput.value).action !== action) {
    showFailed(entry, action, error ?? new ApiError({ code: 'view_changed' }), sends.uncertain(action) || unsure);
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
  api.setCsrf(next.csrf);
  api.setView(next.view);
  api.setAccepts(next.accepts ?? []);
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
  if (!isSameView(session, next)) { leaveFor(next); return false; }
  restarts = 0;
  played = true;
  // An answer that left before a newer turn or move is older: the newer state stays. (Without a view a lower number may be another character's.)
  // Consent writes invalidate earlier reads even when the write's own snapshot is already out of date.
  if (revision === null) consentRevision += 1;
  if (olderMe(next)) return true;
  if (next.location?.zone !== me?.location?.zone) turnSuggestions = [];
  me = revision === null || revision === consentRevision ? next : { ...next, consent: me?.consent };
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
    if (!isSamePlayer(owner, next)) { startOver(); return; }     // the words in the inputs are someone else's
    takeSession(next);
    applySupportAvailability();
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
    if (typeof made?.view === 'string') takeSession({ ...session, view: made.view });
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
  updateEmptyLog();
  loadWorld();
  loadAnnouncements(true);
  loadScenes();
  clearInterval(pollTimer);
  pollTimer = setInterval(() => { if (document.visibilityState === 'visible') { loadWorld(); loadAnnouncements(false); } }, POLL_MS);
  await loadOlder(true);         // the newest page: its newest committed turn gives the suggestions
  if (life !== mine) return;
  // The player's sends that are not settled (kept over a new view): their entries, with the button that sends them again
  for (const e of openEntries.values()) ui.storyLog.append(e.article);
  updateEmptyLog();
  scrollToBottom(true);
  if (me?.active_turn && turn.phase === Phase.IDLE) attachTurn(me.active_turn, true);
  else renderTurnControls();
  if (!showTravel()) ui.actionInput.focus();
}

function renderStatus() {
  const c = me?.character || {};
  const loc = me?.location || {};
  const quests = Array.isArray(me?.quests) ? me.quests.map((q) => (typeof q === 'string' ? q : q?.title)).filter(Boolean) : [];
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

async function refreshMe() {
  try {
    const revision = consentRevision;
    const { data } = await api.getMe();
    if (!takeMe(data?.me, revision)) return null;
    renderMe();
    return me;
  } catch (err) {
    if (!handleAuthError(err)) showNotice(errorText(err), 'error');
    return null;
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
      renderMe();
      if (here.zone !== me.location?.zone) return;             // the next reading says it
    }
    const { period: phase, weather: sky } = here || { period: w.clock?.period, weather: w.weather };
    const parts = [];
    if (w.world_id) parts.push(t('header.world', { id: w.world_id }));
    if (w.clock && Number.isFinite(w.clock.day)) {
      const period = phase && has(`period.${phase}`) ? t(`period.${phase}`) : (phase || '');
      parts.push(t('header.clock', { day: w.clock.day + 1, period }));   // the API counts days from 0; players from 1
    }
    const weather = sky ? weatherText(sky) : '';
    if (weather && weather !== sky) parts.push(t('header.weather', { weather }));   // an id with no words: not shown
    ui.worldInfo.textContent = parts.join('　');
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
    else ui.annList.querySelector('[data-empty]')?.remove();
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

function updateEmptyLog() {
  ui.emptyLog.hidden = ui.storyLog.childElementCount > 0;
}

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
  updateEmptyLog();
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
  if (at < earlier || (later >= 0 && at > later)) ui.storyLog.insertBefore(e.article, all[later] ?? null);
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

function resendButton(action) {
  return h('button', { type: 'button', class: 'btn btn-small', text: t('play.resend'), onclick: () => {
    fillAction(action);
    ui.actionInput.focus();
  } });
}

function correctedHint() {
  return h('p', { class: 'hint turn-corrected', text: t('turn.corrected') });
}

function renderPastTurn(e, tr) {
  e.article.dataset.seq = String(tr.seq ?? '');
  e.actionText.textContent = tr.action ?? '';
  if (tr.status === 'committed') {
    e.article.classList.remove('turn-voided');
    setNarration(e, tr.narration ?? '', readPassages(tr.passages));
    setChildren(e.meta, tr.corrected ? correctedHint() : null);
  } else if (tr.status === 'voided') {
    e.article.classList.add('turn-voided');
    mayStand(tr.id, tr.action, tr.error);
    setChildren(e.meta, h('p', { class: 'turn-void', text: voidedText(tr.error) }),
      tr.action ? resendButton(tr.action) : null);
  } else {
    const text = tr.commit_unknown ? t('turn.commitUnknown') : tr.status === 'queued' ? t('turn.queuedZero') : t('turn.running');
    setChildren(e.meta, h('p', { class: 'hint', text }));
  }
}

/** A voided turn: that nothing changed is said only where it is certain. */
const voidedText = (error) => t(CORRECTABLE_VOID.has(error?.code) ? 'turn.voidedUnsure' : 'turn.voided', { reason: voidReason(error) });
/** This turn may turn out to stand after all, whenever it was shown: the same words again ask about it first. */
function mayStand(id, action, error) {
  if (!CORRECTABLE_VOID.has(error?.code) || typeof action !== 'string' || !action) return;
  const ids = maybeStands.get(action) ?? [];
  if (!ids.includes(id)) maybeStands.set(action, [...ids, id]);
}
/** What became of it is known: the same words are a new turn from now on. */
function noMoreDoubt(id) {
  for (const [action, ids] of maybeStands) {
    const left = ids.filter((x) => x !== id);
    if (left.length) maybeStands.set(action, left); else maybeStands.delete(action);
  }
}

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
    for (const tr of items.slice().reverse()) {          // the API is new → old; show old → new
      if (!tr?.id || entries.has(tr.id)) continue;
      settleSend(tr);
      const entry = entryFor(tr.id, { before: first });
      renderPastTurn(entry, tr);
      if (newestPage && turn.phase !== Phase.IDLE && ['queued', 'running'].includes(tr.status)) {
        // The player sent again before history arrived. Finish the old entry without taking over the new stream.
        api.getTurn(tr.id).then(({ data }) => {
          if (entries.get(tr.id) === entry && liveEntry !== entry && data?.turn?.id === tr.id) renderPastTurn(entry, data.turn);
        }).catch(handleAuthError);
      }
    }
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
  if (lookedInto !== null) return t('turn.looking');
  if (travelBusy) return t('travel.sendLater');
  if (turn.lost && isActive(turn.phase)) return t('turn.lost');               // wherever it was, and however the server was reached
  switch (turn.phase) {
    case Phase.SUBMITTING:
    case Phase.QUEUED: return progressText(turn);
    case Phase.RUNNING:
    case Phase.NARRATING: return turn.corrected && !turn.commitUnknown ? t('turn.correctedReceiving') : progressText(turn);
    case Phase.COMMITTED: return t('turn.committed');
    case Phase.VOIDED: return turn.began && turn.error?.code === 'cancelled' ? t('void.cancelled.began') : voidedText(turn.error);
    case Phase.FAILED: return errorText(turn.error);
    default: return '';
  }
}

function renderTurnControls() {
  const active = isActive(turn.phase) || lookedInto !== null || travelBusy;
  ui.btnSend.disabled = active;
  ui.actionInput.setAttribute('aria-busy', active ? 'true' : 'false');
  ui.btnCancelTurn.hidden = !(turn.turnId && !turn.commitUnknown && (turn.phase === Phase.QUEUED || turn.phase === Phase.RUNNING));
  const text = turnStatusText();
  if (ui.turnStatus.textContent !== text) ui.turnStatus.textContent = text;          // (written again it would be read out again)
  const tone = lookedInto !== null || travelBusy ? '' : turn.phase === Phase.VOIDED || turn.phase === Phase.FAILED ? ' is-error' : turn.commitUnknown ? ' is-warning' : '';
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
      turn.action ? resendButton(turn.action) : null);
  } else if (turn.phase === Phase.FAILED) {
    showFailed(e, turn.action, turn.error);
  } else if (isActive(turn.phase)) {
    e.article.classList.remove('turn-voided');
    setChildren(e.meta, h('p', { class: 'hint pulse', text: turnStatusText() }));
  } else {
    e.article.classList.remove('turn-voided');
    setChildren(e.meta, turn.corrected ? correctedHint() : null);
  }
  if (stick) scrollToBottom(true);
}

/** The entry of a send that was not accepted: why, and a button that sends it again. */
function showFailed(e, action, error, unsure = sends.uncertain(action)) {
  e.article.classList.remove('turn-live');
  e.article.classList.add('turn-voided');
  setChildren(e.meta, h('p', { class: 'turn-void', text: unsure && has(`error.${error?.code}.unsure`) ? t(`error.${error.code}.unsure`) : errorText(error) }),
    unsure ? h('p', { class: 'hint', text: t('turn.uncertain') }) : null,
    // for this send only: once it is settled the button does nothing
    h('button', { type: 'button', class: 'btn btn-small', text: t('play.retrySubmit'), onclick: () => { if (sends.has(action)) submitAction(action); } }));
}

/** A turn read from the server is a send that got no answer (it says its client_turn_id): not failed, nor to be sent. */
function settleSend(tr) {
  const sent = sends.claim(tr.client_turn_id);
  if (sent === null) return;
  openEntries.get(sent)?.article.remove();
  openEntries.delete(sent);
  if (validateAction(ui.actionInput.value).action === sent) { ui.actionInput.value = ''; updateActionCount(); }
}

/** Words that were not taken go back to the input. False: something else is written there by now. */
function giveBack(action) {
  const now = validateAction(ui.actionInput.value).action;
  if (now === '') { ui.actionInput.value = action; updateActionCount(); }
  return now === '' || now === action;
}

async function submitAction(text) {
  if (isActive(turn.phase) || lookedInto !== null || travelBusy) return;
  const v = validateAction(text);
  if (!v.ok) {
    ui.actionError.textContent = t(`action.${v.reason}`);
    ui.actionInput.setAttribute('aria-invalid', 'true');
    return;
  }
  ui.actionError.textContent = '';
  ui.actionInput.setAttribute('aria-invalid', 'false');
  // Words of a turn that was voided for no reason of theirs: the server may have found meanwhile that it stands. Then there is no second one
  const zone = me?.location?.zone;                       // where the player saw themselves when they pressed: it goes there or nowhere
  const resume = olderLoading && turn.phase === Phase.IDLE ? me?.active_turn : null;
  const doubtful = maybeStands.get(v.action);
  if (doubtful) {
    const mine = lookedInto = { life };
    let stood = null;
    try { renderTurnControls(); stood = await standing(doubtful, mine); } catch (err) {
      if (lookedInto === mine && !handleAuthError(err)) ui.actionError.textContent = errorText(err);
      return;
    } finally { if (lookedInto === mine) { lookedInto = null; renderTurnControls(); } }
    if (life !== mine.life || isActive(turn.phase)) return;
    if (stood) {
      applyCorrection(stood);
      if (validateAction(ui.actionInput.value).action === v.action) { ui.actionInput.value = ''; updateActionCount(); }
      showNotice(t('turn.corrected'));
      return;
    }
    if (me?.location?.zone !== zone) { ui.actionError.textContent = t('error.zone_changed'); return; }       // (the words stay)
  }
  ui.travelError.hidden = true;            // an earlier gate error (a pause, a busy server) is no longer current
  forgetDraft();
  clearNotice();
  // The entry of this send when it is repeated; the last one refused for good is written over; others stay as they are.
  const refused = turn.phase === Phase.FAILED && !turn.turnId && ![...openEntries.values()].includes(liveEntry);
  liveEntry = openEntries.get(v.action) ?? (refused && liveEntry ? liveEntry : entryFor(null));
  liveEntry.article.classList.remove('turn-voided');
  if (!sends.uncertain(v.action)) ui.storyLog.append(liveEntry.article);          // the server has no turn of it: it will be the last (of one that it may have, its number says where)
  dispatch({ type: 'submit', action: v.action });
  if (validateAction(ui.actionInput.value).action === v.action) { ui.actionInput.value = ''; updateActionCount(); }
  scrollToBottom(true);
  let result;
  try {
    const mine = { life };
    result = await sends.submit(v.action, { zone, beforeResend: async () => {
      await stillIn(zone);
      if (doubtful) return standing(doubtful, mine);
    } });
  } catch (err) {
    if (handleAuthError(err)) return;
    if (err?.code === 'zone_changed' && err.status === 409) refreshMe();
    const back = giveBack(v.action);
    if (sends.uncertain(v.action) || !back) openEntries.set(v.action, liveEntry); else openEntries.delete(v.action);       // (else they are nowhere but in this entry: the next send does not write over it)
    dispatch({ type: 'submit_failed', error: err });
    if (resume && me?.active_turn === resume) attachTurn(resume, true);
    return;
  }
  openEntries.delete(v.action);
  if (result.kind === 'in_progress') {
    if (giveBack(v.action)) liveEntry.article.remove();
    else { openEntries.set(v.action, liveEntry); showFailed(liveEntry, v.action, new ApiError({ status: 409, code: 'turn_in_progress' })); }
    liveEntry = null;
    turn = initialTurnState();
    updateEmptyLog();
    showNotice(t('error.turn_in_progress'));
    attachTurn(result.turnId, false);
    return;
  }
  showRateLimit(rateLimitFrom(result.headers));
  noMoreDoubt(result.turn.id);
  const shown = entries.get(result.turn.id);         // the turn was taken up before it was known to be this send's
  if (shown && shown !== liveEntry) shown.article.remove();
  entries.set(result.turn.id, liveEntry);
  place(liveEntry, result.turn.seq);
  dispatch({ type: 'accepted', turn: result.turn });
  scrollToBottom();
  if (!isTerminal(turn.phase)) followCurrentTurn();
  else afterTurn();
}

/** Of these voided turns the one that was committed after all, the newest first; null: none. */
async function standing(ids, mine) {
  for (const id of ids.slice().reverse()) {
    let tr = null;
    try {
      tr = (await within(LOOK_MS, (signal) => api.getTurn(id, { signal }), mine.life.signal)).data?.turn;
      if (tr?.id !== id) throw new ApiError({ network: true });
    } catch (err) {
      if (!(err instanceof ApiError) || err.status !== 404 || err.code !== 'turn_not_found') throw err;
      noMoreDoubt(id);
    }
    if (life !== mine.life) throw new DOMException('Aborted', 'AbortError');
    if (tr?.status === 'committed') return tr;
  }
  return null;
}

function showRateLimit(rl) {
  if (!rl) { ui.rateInfo.hidden = true; return; }
  ui.rateInfo.textContent = t('status.rateRemaining', { remaining: rl.remaining, limit: rl.limit });
  ui.rateInfo.hidden = false;
}

/** Before a send is repeated: the words were for the zone the player was in. Moved elsewhere (another tab), it ends. */
async function stillIn(zone) {
  const revision = consentRevision;
  const { data } = await api.getMe();
  if (takeMe(data?.me, revision) && me?.location?.zone !== zone) { renderMe(); throw new ApiError({ code: 'zone_changed' }); }
}

/**
 * Follow a turn that exists on the server (after reload, or turn_in_progress from another tab). What it says is read
 * first, however long that takes: the stream does not give the turn's action.
 */
async function attachTurn(turnId, resumed) {
  const existing = entries.get(turnId);
  liveEntry = existing || entryFor(turnId);
  dispatch({ type: 'attach', turnId, action: existing?.actionText.textContent || '' });
  if (resumed) showNotice(t('turn.resumed'));
  try {
    const { data } = await readPatiently(() => api.getTurn(turnId), (ms) => sleep(ms, life.signal));
    if (data?.turn?.id !== turnId) throw new ApiError({ network: true });
    settleSend(data.turn);
    dispatch({ type: 'snapshot', turn: data.turn });
  } catch (err) {
    if (!handleAuthError(err)) await turnLost(err);
    return;
  }
  if (!isTerminal(turn.phase)) followCurrentTurn();
  else afterTurn();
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
      onEvent: (ev) => dispatch(ev.type === 'snapshot' ? ev : { type: ev.type, data: ev.data }),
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
  if (!controller.signal.aborted) afterTurn();
}

async function afterTurn() {
  if (turn.phase === Phase.COMMITTED) {
    const next = withTurnState(me, turn.state);
    if (next && (next !== me || !turn.state)) {
      turnSuggestions = turn.suggestions;
      me = { ...next, active_turn: null, opening: null };
    }
    renderMe();
  } else if (turn.phase === Phase.VOIDED && turn.turnId && CORRECTABLE_VOID.has(turn.error?.code)) {
    mayStand(turn.turnId, turn.action, turn.error);
    scheduleCorrectionCheck(turn.turnId, 0);
  }
  if (turn.seq !== null && liveEntry) liveEntry.article.dataset.seq = String(turn.seq);
  renderTurnControls();
  await refreshMe();
  loadWorld();
}

/**
 * A turn the server recorded voided may be corrected to committed later (the world held its commit after all): GET
 * the turn again a few times, and show the committed turn once it says `corrected`.
 */
function scheduleCorrectionCheck(turnId, attempt) {
  if (attempt >= RECHECK_DELAYS.length) return;
  const timer = setTimeout(async () => {
    recheckTimers.delete(timer);
    if (!session) return;
    let tr = null;
    try {
      const { data } = await api.getTurn(turnId);
      tr = data?.turn;
      if (tr?.id !== turnId) throw new ApiError({ network: true });
    } catch (err) {
      if (!handleAuthError(err) && (isRetryable(err) || err.status === 429)) scheduleCorrectionCheck(turnId, attempt + 1);
      return;
    }
    if (tr.status === 'committed' && tr.corrected) applyCorrection(tr);
    else if (tr.status === 'voided') scheduleCorrectionCheck(turnId, attempt + 1);
  }, RECHECK_DELAYS[attempt]);
  recheckTimers.add(timer);
}

/** Put a corrected (now committed) turn on the screen where it was shown as voided, with its narration. */
function applyCorrection(tr) {
  noMoreDoubt(tr.id);
  if (turn.turnId === tr.id && (turn.phase === Phase.VOIDED || isActive(turn.phase))) {
    dispatch({ type: 'snapshot', turn: tr });
    if (turn.phase === Phase.COMMITTED) afterTurn();
    return;
  }
  const e = entries.get(tr.id);
  if (e) renderPastTurn(e, tr);
}

async function cancelTurn() {
  const { turnId } = turn;
  if (!turnId) return;
  ui.btnCancelTurn.disabled = true;
  try {
    await api.cancelTurn(turnId);
    if (turn.turnId === turnId) showNotice(t('turn.cancelRequested'));                 // (else it says nothing about the one that is waited for now)
  } catch (err) {
    if (!handleAuthError(err) && turn.turnId === turnId) showNotice(errorText(err), 'error');
  } finally {
    ui.btnCancelTurn.disabled = false;
  }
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
  send();
}

// ───────────────────────────────── guidance: opening card and suggested actions

/** Everything drawn from /me: the status panel, the opening card, the suggestions and travel between zones. */
function renderMe() {
  renderStatus();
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

/** The suggestion buttons above the input: the opening's, else the newest committed turn's; hidden during a turn. */
function renderSuggestions() {
  const opening = readOpening(me?.opening);
  const list = opening ? currentSuggestions(opening) : turnSuggestions;
  const show = list.length > 0 && !isActive(turn.phase) && !ui.viewPlay.hidden;
  const shown = [...ui.suggestionsList.children].map((b) => b.textContent);
  if (shown.join('\n') !== list.join('\n')) {
    setChildren(ui.suggestionsList, list.map((text) => h('button', { type: 'button', class: 'btn btn-small suggestion',
      text, onclick: () => fillAction(text) })));
  }
  ui.suggestions.hidden = !show;
}

/** Put words in the action input (never send them): a suggestion, or those of a turn before. A draft the player typed can be brought back. */
function fillAction(text) {
  const current = ui.actionInput.value;
  const isOwnDraft = current.trim() !== '' && current !== text && current !== filled && ![...ui.suggestionsList.children].some((b) => b.textContent === current);
  if (isOwnDraft) draftBeforeFill = current;
  ui.actionInput.value = filled = text;
  ui.actionError.textContent = '';
  ui.actionInput.setAttribute('aria-invalid', 'false');
  updateActionCount();
  ui.btnUndoFill.hidden = draftBeforeFill === null;
  ui.actionInput.focus();
  ui.actionInput.setSelectionRange(text.length, text.length);
}

function undoFill() {
  if (draftBeforeFill === null) return;
  ui.actionInput.value = draftBeforeFill;
  forgetDraft();
  updateActionCount();
  ui.actionInput.focus();
}

function forgetDraft() {
  draftBeforeFill = filled = null;
  ui.btnUndoFill.hidden = true;
}

// ───────────────────────────────── the 3D scene of the zone, where there is one (clients/shell)

let scenes = [];                 // { id, zone } of the site's own list; none where the shell is not deployed

async function loadScenes() {
  let list = null;
  try {
    const response = await window.fetch('/clients/shell/scenes.json', { cache: 'no-cache', credentials: 'omit', redirect: 'error' });
    if (response.ok) list = await response.json();
  } catch { /* not there, or not a list: no link */ }
  scenes = Object.entries(list?.scenes ?? {}).filter(([id, s]) => /^[\w-]+$/.test(id) && typeof s?.zone === 'string' && s.closed !== true)
    .map(([id, s]) => ({ id, zone: s.zone }));
  renderSceneLink();
}

/** A way (back) to the 3D scene, only while the player is in the zone it shows. */
function renderSceneLink() {
  const zone = me?.location?.zone;
  const scene = ui.viewPlay.hidden ? null : scenes.find((s) => s.zone === zone);
  ui.linkScene.hidden = !scene;
  if (scene) ui.linkScene.setAttribute('href', `/clients/shell/?scene=${encodeURIComponent(scene.id)}`);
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
  const items = travel.destinations.map((d) => {
    const kind = d.direct ? t('travel.direct') : d.visited ? t('travel.visited') : t('travel.new');
    return h('li', {}, h('button', { type: 'button', class: 'btn btn-small travel-dest', dataset: { zone: d.zoneId },
      'aria-label': t('travel.goAria', { name: d.name, kind }), onclick: () => askTravel(d) },
    h('span', { class: 'travel-name', text: d.name }),
    h('span', { class: `tag ${d.visited ? 'tag-visited' : 'tag-new'}`, text: kind })));
  });
  setChildren(ui.travelList, items.length ? items : h('li', { class: 'hint', text: t('travel.empty') }));
  renderTravelAvailability();
}

/** No travel while a turn is going on (the server says 409 turn_in_progress) or while a move is under way. */
function renderTravelAvailability() {
  if (!ui.travelPanel || ui.travelPanel.hidden) return;
  const blocked = isActive(turn.phase) || lookedInto !== null;
  for (const b of ui.travelList.querySelectorAll('button')) b.disabled = blocked || travelBusy;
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
  if (refocus && zone) ui.travelList.querySelector(`button[data-zone="${CSS.escape(zone)}"]`)?.focus();
}

async function confirmTravel() {
  const dest = travelPending;
  if (!dest || travelBusy || lookedInto !== null || isActive(turn.phase)) return;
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
    renderMe();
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
  if (session?.support?.available === false) {
    ui.btnSupport.textContent = t('header.supportUnavailable');
    ui.btnSupport.disabled = true;
    ui.btnSupport.setAttribute('aria-label', t('header.supportUnavailable'));
  }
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
  let result;
  try {
    result = await supportSender.submit(v.text);
  } catch (err) {
    if (handleAuthError(err)) return;
    supportBusy = false;
    ui.supportSend.disabled = false;
    ui.supportError.textContent = err instanceof ApiError && err.code === 'support_unavailable' ? t('support.unavailable') : errorText(err);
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
  if (ui.supportInput.value === draft) ui.supportInput.value = '';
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
  busy ||= consentSaving;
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
  consentSaving = true;
  const mine = life;
  setConsentBusy(true);
  const answered = consentShown;
  try {
    const { data } = await api.setConsent(collect, consentShown);
    if (data?.me === null) {
      if (ui.view_create.hidden || collect) { startOver(); return; }
      endConsent(true);
      showNotice(t('consent.saved.declined'));
      return;
    }
    const next = data?.me ?? data;
    const stale = olderMe(next);
    if (!takeMe(next, null)) return;
    if (stale) {
      const revision = consentRevision;
      const { data: fresh } = await api.getMe();
      if (!takeMe(fresh?.me, revision)) return;
    }
    if (mustAsk(readConsent(me?.consent))) { consentSaving = false; openConsent(true); return; }
    endConsent(true);
    if (!ui.viewPlay.hidden) renderMe();
    const current = readConsent(me?.consent);
    showNotice(t(!current ? 'consent.gone' : current.state === (collect ? 'granted' : 'declined')
      ? `consent.saved.${current.state}` : consentStateKey(current)));
  } catch (err) {
    if (handleAuthError(err)) return;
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
      consentSaving = false;
      try {
        const revision = consentRevision;
        const { data } = await api.getMe();
        if (!takeMe(data?.me, revision)) return;
        const must = mustAsk(readConsent(me?.consent));        // what they read is no answer to this one
        if (consentWaiter && !must) { endConsent(true); showNotice(t('consent.elsewhere')); return; }      // answered elsewhere: on with the game
        if (!openConsent(must)) { endConsent(true); return; }
      } catch (failure) { if (handleAuthError(failure)) return; }
    }
    if (!ui.consentDialog.open) { showNotice(t('consent.saveFailed') + errorText(err), 'error'); return; }
    const consent = readConsent(me?.consent);
    ui.consentCurrent.textContent = consent ? t(consentStateKey(consent)) : '';
    ui.consentError.textContent = errorText(err);
    ui.consentError.hidden = false;
  } finally {
    if (life === mine) {
      consentSaving = false;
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
    if (err?.name === 'AbortError' || err?.code === 'view_changed') return;    // another view by then: not signed out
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
    topbar: 'topbar', worldInfo: 'world-info', notice: 'notice', btnSupport: 'btn-support', btnLogout: 'btn-logout',
    linkScene: 'link-scene', travelHeading: 'travel-heading', btnTheme: 'btn-theme', btnPanel: 'btn-panel', panelBadge: 'panel-badge',
    view_loading: 'view-loading', loadingBox: 'loading-box', view_login: 'view-login', view_create: 'view-create',
    view_play: 'view-play', viewPlay: 'view-play', loginError: 'login-error', loginLink: 'login-link',
    createForm: 'create-form', createName: 'create-name', createNameError: 'create-name-error',
    createNameCount: 'create-name-count', createAppearance: 'create-appearance',
    createAppearanceError: 'create-appearance-error', createAppearanceCount: 'create-appearance-count',
    createError: 'create-error', createSubmit: 'create-submit',
    storyScroll: 'story-scroll', storyLog: 'story-log', emptyLog: 'empty-log', btnOlder: 'btn-older',
    olderStatus: 'older-status', olderSentinel: 'older-sentinel',
    actionForm: 'action-form', actionInput: 'action-input', actionError: 'action-error', actionCount: 'action-count',
    btnSend: 'btn-send', btnCancelTurn: 'btn-cancel-turn', turnStatus: 'turn-status',
    sidePanel: 'side-panel', statusList: 'status-list', btnRefreshStatus: 'btn-refresh-status', rateInfo: 'rate-info',
    annList: 'ann-list',
    openingCard: 'opening-card', openingTitle: 'opening-title', openingIntro: 'opening-intro',
    openingQuests: 'opening-quests', openingQuestsBox: 'opening-quests-box', openingNoQuests: 'opening-no-quests',
    suggestions: 'suggestions', suggestionsList: 'suggestions-list', btnUndoFill: 'btn-undo-fill',
    travelPanel: 'travel-panel', travelList: 'travel-list', travelBusy: 'travel-busy', travelConfirm: 'travel-confirm',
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
  ui.actionInput.addEventListener('input', () => { updateActionCount(); ui.actionError.textContent = ''; forgetDraft(); });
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
