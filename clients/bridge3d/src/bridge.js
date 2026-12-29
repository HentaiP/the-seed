// A 3D scene's connection to the player API (RFC-0004 /play/v1). No rendering library, no DOM, no world's names: the
// scene says which characters it can show and listens to events; the server decides everything that happens.
//
//   const bridge = createBridge({ npcNames: ['A', 'B'] });
//   bridge.on('state', (s) => …);  bridge.on('turn-part', (e) => …);
//   await bridge.connect();
//   await bridge.talk('A', 'hello');
//
// HTTP, streaming, idempotent resends and the turn's state machine are the web client's own modules (clients/web/src),
// so both clients follow the same rules: one turn at a time; an unanswered send is repeated with the same
// client_turn_id; a dropped stream is taken up with Last-Event-ID, then by polling; nothing is ever sent twice.
//
// Two things say what belongs to whom:
//
//   A connection is one player's session on this page, from the answer that named them until they sign out, someone
//   else signs in, or close(). It has its own API client (so its own CSRF value) and a signal that every request and
//   every wait of it carries: once it is over, nothing it began sends, waits or shows anything any more.
//
//   A submission is one turn as this page knows it: who it was said to, in which zone, under which client_turn_id and
//   turn id. Its `submissionId` is in every event about it, so a scene can put what comes later where the words were.
//   What is not settled when a connection ends (`memory`) is kept for the same player only, and settled by reading the
//   server's record of the turn when they are back. `remember()` gives it as plain data, for a page that has to be left to
//   sign in; the next page's `recall` has it, for the same player still.
//
// A turn goes where the player saw themselves: a newer server is told the zone with every send, and takes none elsewhere.
//
// Nothing is guessed. A turn is a submission of this page when the server said so: it answered the submission with it,
// or gives its client_turn_id (a newer server). With a view (X-Seed-View) the server answers this player only, and says
// view_changed to anyone else; without one, a private list counts only when it is proven to be theirs (provenRead). A
// send without an answer otherwise stays uncertain, with its id: the same words again are the same request, and the
// server answers with the turn it has. Who speaks in a turn, and who may be known here, is only what the server says.
//
// A connection is also of one view. When the server says the view is another one, whose it is is not known yet: the
// connection ends and `identity` says view_changed (what the server said goes, words not sent stay). The session is read
// again; is it another player, `identity` says player_changed, and their words go too. So they do for another character of
// the same sign-in (character_remade): the words, the turns and the scene were the first one's.

import { ApiError, LOGIN_PATH, createApi, within } from '../../web/src/api.js';
import { mustAsk, readConsent } from '../../web/src/consent.js';
import { cleanSuggestions, flagLabels, readOpening, readTravel,
  withTurnState } from '../../web/src/guidance.js';
import { Phase, initialTurnState, isActive, isTerminal, isWriting, turnReducer } from '../../web/src/turn-state.js';
import { isSamePlayer, isSameSession, isSameView, provenRead, readSession as sessionIn } from '../../web/src/session.js';
import { SLOW_MS, createSlowWatch, createTurnSubmitter, followStream, leavesItOpen, readPatiently, sseStream, turnPoller, whyAgain } from '../../web/src/turns.js';
import { oneMore, sleep as realSleep, uuid4 } from '../../web/src/util.js';
import { validateAction } from '../../web/src/validate.js';
import { NAME_MAX_CHARS, oneLine, readTalkAction, talkAction, turnParts } from './turn-text.js';

export const Status = Object.freeze({
  IDLE: 'idle',                 // connect() was not called yet
  CONNECTING: 'connecting',
  READY: 'ready',               // signed in, with a character: turns and travel can be sent
  LOGIN: 'login',               // no session, or it ended (loginUrl)
  NOT_MEMBER: 'not_member',
  NO_CHARACTER: 'no_character', // createCharacter() makes one; the bridge also looks whether there is one now
  CONSENT: 'consent',           // the server asks about data collection first (state.consent)
  OFFLINE: 'offline',           // the server cannot be reached; the bridge keeps trying
  CLOSED: 'closed',
});

export const EVENTS = Object.freeze(['state', 'auth', 'identity', 'connection', 'turn-start', 'turn-progress', 'turn-part',
  'turn-done', 'turn-void', 'turn-failed', 'turn-known', 'turn-interrupted', 'announcements']);

/** Voids the server may still take back (§2.5): it did not know better when it said them. */
export const CORRECTABLE_VOID = new Set(['internal', 'server_restarted']);
const RECENT_TURNS = 20;
/** What another page of the same player needs to know of a submission that is not settled. */
const KEPT = ['clientTurnId', 'sentAt', 'refused', 'turnId', 'kind', 'npc', 'near', 'words', 'action', 'zone', 'voided', 'began'];

/** A request the bridge refused or gave up by itself (`code`): nothing more is sent for it. */
export class BridgeError extends Error {
  constructor(code, extra = {}) {
    super(code);
    this.name = 'BridgeError';
    this.code = code;
    Object.assign(this, extra);
  }
}

const ended = (turn) => turn?.status === 'committed' || turn?.status === 'voided';

export function createBridge({
  npcNames = [],
  fetchImpl = (...a) => globalThis.fetch(...a),
  sleep = realSleep,
  newId = uuid4,
  now = () => Date.now(),
  recall = null,                                  // remember() of the page before this one, and `until` when it may be used
  returnTo = null,                                // this page's path, when the server may end a sign-in there (return_paths)
  visible = () => true,                           // whether the page is looked at: nothing is asked again and again while not
  announcementsMs = 60000,                        // between two readings of the announcements, and of what is around the player
  retryDelays = [3000, 6000, 12000, 30000],       // between attempts to reach a server that went away
  characterDelays = [5000, 10000, 20000, 30000],  // between looks whether there is a character now
  recheckDelays = [5000, 20000, 60000],           // a voided turn the server may still correct (RFC-0004 §2.5)
  offlineAfter = 2,                               // failed requests in a row before saying "offline"
  pollIntervalMs = 2500,
  slowMs = SLOW_MS,                               // a turn that is written this long is said to take long
  streamIdleMs = 45000,
  lookMs = 10000,                                 // for a look before words are sent again: at the player, or at a voided turn
  sendMs = 20000,                                 // for each try of a send: then as without an answer, so the same id again
  logError = (err) => console.error('[bridge]', err),
} = {}) {
  const names = new Set(npcNames.map(oneLine).filter(Boolean));
  const listeners = new Map(EVENTS.map((e) => [e, new Set()]));
  const life = new AbortController();              // until close()

  let status = Status.IDLE;
  const guard = { lost: false };                   // of the page: whether X-Seed-View is lost on the way (api.js)
  let conn = null;               // the connection now, or null while nobody is signed in
  let memory = null;             // what the last player's connections left to settle
  let reading = Promise.resolve();                 // session reads, one after another: the last one read is the newest
  let failures = 0;
  let retrying = false;
  let hoping = false;
  let annCursor = null;
  let watching = false;
  let made = 0;
  if (recall) memory = recalled(recall);

  function emit(type, payload) {
    for (const fn of [...listeners.get(type)]) {
      try { fn(payload); } catch (err) { logError(err); }      // a scene's mistake never breaks the turn
    }
  }

  const alive = () => status !== Status.CLOSED;
  /** Of the turn that is current: whether it is being written, told after everything that happens to it. */
  const slowWatch = createSlowWatch({ sleep, at: slowMs, say: (stage) => { if (conn?.current) step(conn, conn.current, { type: 'slow', stage }); } });

  /** An API client whose every request ends with `signal` (a stream brings its own, which ends with it too). */
  const client = (signal, heard = {}) => createApi({ signal, fetchImpl, ...heard });
  const door = { api: client(life.signal), signal: life.signal };                  // asks who is signed in

  // ───────────────────────────────── state

  function snapshot() {
    const me = conn?.me ?? null;
    const loc = me?.location;
    return {
      status,
      loginUrl: returnTo ? `${LOGIN_PATH}?return_to=${encodeURIComponent(returnTo)}` : LOGIN_PATH,
      displayName: oneLine(conn?.session.display_name),
      character: me?.character ? { name: oneLine(me.character.name), appearance: oneLine(me.character.appearance) } : null,
      zone: loc ? { id: oneLine(loc.zone), label: oneLine(loc.label) || oneLine(loc.zone) } : null,
      // Titles only, and only the player's own: the API gives no progress (RFC-0004 §2.4). `opening.quests` are the
      // zone's quests, not the player's.
      quests: (Array.isArray(me?.quests) ? me.quests : []).map((q) => oneLine(typeof q === 'string' ? q : q?.title)).filter(Boolean),
      flags: flagLabels(me?.flags),
      stateVersion: Number.isInteger(me?.state_version) ? me.state_version : null,
      opening: readOpening(me?.opening),
      travel: readTravel(me?.travel),
      suggestions: conn?.suggestions.slice() ?? [],
      consent: readConsent(me?.consent),
      turnActive: Boolean(conn?.current),
      ...around(),
    };
  }

  /**
   * What the server says is around the player, for the zone `/me` says they are in; null: not known (an older server too).
   *  - npcs: the names of those who are part of this player's story here. One who is not on it is only not met yet: they
   *    can be talked to all the same, and the engine decides who answers.
   *  - here: { period, weather }, the ids of the zone's own hour and weather (weather null: the zone has none).
   */
  function around() {
    const zone = conn?.me?.location?.zone;
    const at = (x) => (typeof zone === 'string' && x?.zone === zone ? x : null);
    const list = at(conn?.npcs);
    const here = at(conn?.here);
    return { npcs: list && list.npcs.map((n) => oneLine(n?.name)).filter(Boolean),
      here: here && { period: oneLine(here.period), weather: oneLine(here.weather) || null } };
  }

  function setStatus(next, extra = null) {
    if (!alive() || status === next) return;
    const before = status;
    status = next;
    if (next === Status.LOGIN || next === Status.NOT_MEMBER) emit('auth', { status: next, before, ...extra });
    emit('state', snapshot());
  }

  const zoneOf = (me) => oneLine(me?.location?.zone) || null;

  /** Take a `/me`. False when it is of another view: then this connection is over and a new one is being made. */
  function takeMe(c, me, revision) {
    if (!isSameView(c.session, me)) { if (isSamePlayer(c.session, me)) changedView(); else changedPlayer(); return false; }
    // An answer that left before a newer turn or move is older: the newer state stays (state_version, §2.4). Without a
    // view a lower number may be another character's (as in the text client).
    const older = typeof c.session?.view === 'string' && me.state_version < c.me?.state_version;
    if (revision === null) c.consentRevision += 1;
    if (older) return true;
    if (revision !== null && revision !== c.consentRevision) me = { ...me, consent: c.me?.consent };
    const moved = c.me?.location?.zone !== me.location?.zone;
    c.me = me;
    c.memory.character = true;
    const opening = readOpening(me.opening);
    if (opening) c.suggestions = opening.suggestions;
    else if (moved) c.suggestions = [];                        // the old zone's no longer fit
    if (opening || moved) c.suggestedAt = -1;
    place(c);
    if (mustAsk(readConsent(me.consent)) && status === Status.READY) setStatus(Status.CONSENT);
    else emit('state', snapshot());
    return true;
  }

  // ───────────────────────────────── connections

  /** The session the server just gave: the same view's goes on with the new CSRF value, another's starts anew. */
  function takeSession(session) {
    if (typeof memory?.until === 'number' && memory.until < now()) { memory = null; emit('identity', { reason: 'expired' }); }   // kept too long while the page was left
    if (memory && !isSamePlayer(memory.session, session)) changedPlayer();
    else if (memory?.character && isRemade(memory.session, session)) changedPlayer('character_remade');
    else if (conn && !isSameSession(conn.session, session)) changedView();
    if (conn) {
      conn.session = session;
      conn.api.setCsrf(session.csrf);
      conn.api.setAccepts(session.accepts);
      return conn;
    }
    if (memory) { memory.session = session; delete memory.until; }
    memory ??= { session,                                      // whose: the last session of them
      character: false,                                        // whether there was a character
      unsettled: new Map(),                                    // action → submission that was not accepted, as far as known
      open: new Map(),                                         // turn id → submission whose end is not known, or not final
      told: new Map() };                                       // turn id → the submission its end was said for
    const controller = new AbortController();
    const c = conn = { session, memory, signal: controller.signal, end: (code, notAccepted) => controller.abort(new BridgeError(code, { notAccepted })),
      api: client(controller.signal, { guard, sameSession: () => stillTheirs(c),
        viewChanged: (method, path, status) => { if (conn === c) changedView(method === 'POST' && path === '/turns' && status === 409); } }), me: null, suggestions: [], suggestedAt: -1,
      current: null, moving: false, consentRevision: 0, answering: Promise.resolve(), npcs: null, here: null, asked: 0, noNpcs: false };
    c.api.setCsrf(session.csrf);
    c.api.setView(session.view);
    c.api.setAccepts(session.accepts);
    return c;
  }

  /**
   * The connection is over: stop everything it began, then say that whatever belongs to its player has to go. A
   * submission that was not accepted before that was not sent (`refused`: the server just said so), or nobody knows: it
   * failed, and keeps its id for the same player. One that was accepted is interrupted: its end is still to come for them.
   */
  function leave(code, refused = false) {
    const c = conn;
    conn = null;
    const e = c?.current;
    if (c) { c.current = null; c.memory.told.clear(); c.end(code, refused || !e?.asking); }   // what was said goes with the scene's records
    if (e?.started && !e.turnId && ['view_changed', 'signed_out', 'not_member'].includes(code)) {
      c.memory.unsettled.set(e.action, e);                     // now, not when its request has ended: it may be found first
      emit('turn-failed', { ...about(e), error: new BridgeError(code), uncertain: (e.asking && !refused) || Boolean(e.sender.pending?.uncertain) });
    } else if (e?.started) {
      emit('turn-interrupted', { ...about(e), reason: { player_changed: 'player', view_changed: 'view', no_character: 'character', character_remade: 'character' }[code] ?? 'auth' });
    }
    emit('identity', { reason: code });
  }

  /** One sign-in (its CSRF value is the same) has another view: another character was made in the place of the first. */
  const isRemade = (last, next) => typeof last.csrf === 'string' && last.csrf === next.csrf && typeof last.view === 'string' && typeof next.view === 'string' && last.view !== next.view;

  function changedPlayer(code = 'player_changed') {
    leave(code);
    memory = null;
    startAgain();
  }

  /** Another view, and whose it is not known yet: what is not settled is kept until the session says who it is. */
  function changedView(refused) {
    leave('view_changed', refused);
    startAgain();
  }

  /** Nothing goes on by itself, and nothing the last connection knew is of any use: it goes, the player's words too. */
  function stopFor(code, next) {
    leave(code);
    memory = null;
    setStatus(next);
  }

  /** The character was there and is not any more: an operator reset it. Whether `err` said so. */
  function lostCharacter(c, err) {
    if (err.code !== 'no_character' || conn !== c || !c.memory.character) return false;
    stopFor('no_character', Status.NO_CHARACTER);
    awaitCharacter();
    return true;
  }

  function startAgain() {
    if (status !== Status.OFFLINE) setStatus(Status.CONNECTING);
    if (!looking.running) connect();                           // as them (else connect() found out, and goes on)
  }

  /** 401 and 403 not_member end the session. Returns whether `err` was one. */
  function endedBy(err) {
    const next = err.status === 401 ? Status.LOGIN : err.code === 'not_member' ? Status.NOT_MEMBER : null;
    if (!next) return false;
    const expired = Boolean(conn?.me);
    if (conn) leave(next === Status.LOGIN ? 'signed_out' : 'not_member');
    setStatus(next, { expired });
    return true;
  }

  // ───────────────────────────────── requests, and what their failures mean

  /** After a wait, before anything is said of it: a connection that is over ended for a reason, and that is the answer. */
  function stillOurs(c) { if (c.signal.aborted) throw c.signal.reason; }

  /**
   * Run one API call of `c` (a connection, or the door). Not started, and its answer not given, once `c` is over: then
   * it throws the reason. Keeps count of whether the server answers.
   */
  async function call(c, ask) {
    stillOurs(c);
    let res;
    try {
      res = await ask(c.api);
    } catch (err) {
      stillOurs(c);
      if (err instanceof ApiError) {
        if (err.network) unanswered();
        else if (!endedBy(err) && !lostCharacter(c, err)) answered();
      }
      stillOurs(c);
      throw err;
    }
    stillOurs(c);
    answered();
    return res;
  }

  /**
   * A call that changes something. It waits for a look at who is signed in that is under way. `csrf_failed` is refused
   * before anything happens (the same player signed in again in another tab): read the session and send it once more, if
   * it is still theirs; `still` throws when it is no longer wanted. A session that cannot be read says nothing about it.
   */
  async function write(c, ask, still = null) {
    await looking.running;
    try {
      return await call(c, ask);
    } catch (err) {
      if (!(err instanceof ApiError) || err.code !== 'csrf_failed') throw err;
      await readSession().catch((failure) => {
        stillOurs(c);                                            // it was read: nobody is signed in, or not a member any more
        throw failure instanceof ApiError ? new ApiError({ network: true, retryAfter: failure.retryAfter }) : failure;
      });
      stillOurs(c);
      await still?.();
      return call(c, ask);
    }
  }

  /** Read the session again: whether `c` goes on with it. */
  async function stillTheirs(c) { await readSession(); return !c.signal.aborted; }

  const patiently = (c, ask) => readPatiently(() => call(c, ask), (ms) => sleep(ms, c.signal));

  /** A private list, taken only when it is proven to be of this connection's player. */
  const ours = (c, ask) => provenRead({ ask: () => call(c, ask), hasView: c.api.hasView, csrf: () => c.session.csrf,
    check: () => stillTheirs(c), signal: c.signal });

  /** What went wrong in something nobody waits for. */
  function quiet(c, err) {
    if (!c.signal.aborted && !(err instanceof ApiError)) logError(err);
  }

  function answered() {
    failures = 0;
    if (status === Status.OFFLINE && !looking.running) connect();   // it is back: who is signed in, and what was missed
  }

  function unanswered() {
    failures += 1;
    if (failures >= offlineAfter) goOffline();
  }

  function goOffline() {
    if (![Status.READY, Status.CONNECTING, Status.NO_CHARACTER].includes(status)) return;
    setStatus(Status.OFFLINE);
    emit('connection', { online: false });
    keepTrying();
  }

  /** While offline: try again, slower and slower. A turn being followed asks the server by itself. */
  async function keepTrying() {
    if (retrying) return;
    retrying = true;
    try {
      for (let i = 0; status === Status.OFFLINE; i += 1) {
        await sleep(retryDelays[Math.min(i, retryDelays.length - 1)], life.signal);
        if (status === Status.OFFLINE && !conn?.current) await connect();
      }
    } catch (err) {
      if (alive()) logError(err);
    } finally {
      retrying = false;
    }
  }

  /** Without a character: one is made elsewhere, in the text client. Look now and then, while the page is looked at. */
  async function awaitCharacter() {
    if (hoping) return;
    hoping = true;
    try {
      for (let i = 0; status === Status.NO_CHARACTER; i += 1) {
        await sleep(characterDelays[Math.min(i, characterDelays.length - 1)], life.signal);
        if (status === Status.NO_CHARACTER && visible()) await connect();
      }
    } catch (err) {
      if (alive()) logError(err);
    } finally {
      hoping = false;
    }
  }

  // ───────────────────────────────── connecting

  /**
   * Read who is signed in and their `/me`; resolves to the state. Never throws: what is missing is in `status`. Safe to
   * call at any time (a tab that is looked at again): the same player goes on, another one starts over. Called while it
   * is under way, it looks once more after it.
   */
  function connect() {
    return alive() ? looking.call().then(snapshot) : Promise.resolve(snapshot());
  }
  const looking = oneMore(doConnect);

  function readSession() {
    const read = reading.then(async () => {
      const { data } = await call(door, (api) => api.getSession());
      const session = sessionIn(data);
      if (!session) throw new ApiError({ network: true });
      return takeSession(session);
    });
    reading = read.catch(() => {});
    return read;
  }

  async function doConnect() {
    const wasOffline = status === Status.OFFLINE;           // a quiet retry stays "offline" until it works
    if (![Status.OFFLINE, Status.READY, Status.NO_CHARACTER].includes(status)) setStatus(Status.CONNECTING);
    for (let i = 0; i < 3; i += 1) {                         // again when the player changed between the two answers
      let c = null;
      try {
        c = await readSession();
        const revision = c.consentRevision;
        const { data } = await call(c, (api) => api.getMe());
        if (!data?.me) throw new ApiError({ network: true });
        if (!takeMe(c, data.me, revision)) continue;
      } catch (err) {
        if (!alive() || [Status.LOGIN, Status.NOT_MEMBER].includes(status)) return;
        if (c?.signal.aborted) { if (status === Status.NO_CHARACTER) return; continue; }
        if (err instanceof ApiError && err.code === 'no_character') { c.me = null; setStatus(Status.NO_CHARACTER); awaitCharacter(); return; }
        if (!(err instanceof ApiError)) logError(err);
        if (c?.me && status === Status.READY && !err.network) return;   // busy, not gone
        break;
      }
      if (mustAsk(readConsent(c.me.consent))) { setStatus(Status.CONSENT); return; }
      setStatus(Status.READY);
      if (wasOffline) emit('connection', { online: true });
      catchUp(c);
      lookAround(c);
      watch();
      return;
    }
    goOffline();
  }

  /**
   * What this page may have missed (§2.7: read the recent turns again): the turn under way, the ends of turns it was
   * waiting for, a voided turn that was corrected, and the newest suggestions.
   */
  async function catchUp(c) {
    const m = c.memory;
    if (c.me.active_turn) takeUp(c, c.me.active_turn);
    try {
      const { data } = await readPatiently(() => ours(c, (api) => api.listTurns({ limit: RECENT_TURNS })), (ms) => sleep(ms, c.signal));
      const items = (Array.isArray(data?.items) ? data.items : []).filter((t) => typeof t?.id === 'string');
      for (const t of items.slice().reverse()) {
        const e = ended(t) && t.id !== c.current?.turnId ? recorded(m, t) : null;
        if (e && !(e.voided && t.status === 'voided')) deliver(c, e, t);
      }
      for (const e of [...m.open.values()]) {
        if (e === c.current || items.some((t) => t.id === e.turnId)) continue;
        if (e.voided) continue;                                  // (kept: the same words again ask about it first)
        await patiently(c, (api) => api.getTurn(e.turnId)).then(
          ({ data: d }) => { if (ended(d?.turn) && e !== c.current && m.open.has(e.turnId) && d.turn.id === e.turnId) deliver(c, recorded(m, d.turn, false), d.turn); },
          (err) => { if (err?.status !== 404 || err.code !== 'turn_not_found') throw err; m.open.delete(e.turnId); });
      }
      if (c.current || readOpening(c.me?.opening)) return;
      const newest = items.find((t) => t.status === 'committed' && t.state?.location?.zone === c.me?.location?.zone);        // only those of a turn in this zone
      if (newest && suggest(c, newest)) emit('state', snapshot());
    } catch (err) { quiet(c, err); }
  }

  /** What the turn offers, unless a later one was heard already (a correction of an older turn comes after it). Whether it is new. */
  function suggest(c, turn) {
    const at = Number.isInteger(turn.state?.state_version) ? turn.state.state_version : 0;
    if (at < c.suggestedAt || (at === c.suggestedAt && c.suggestions.length)) return false;
    c.suggestedAt = at;
    c.suggestions = cleanSuggestions(turn.suggestions);
    return true;
  }

  /** Read `/me` again. Whether it was answered. */
  async function refreshMe(c) {
    try {
      const revision = c.consentRevision;
      const { data } = await call(c, (api) => api.getMe());
      return Boolean(data?.me) && takeMe(c, data.me, revision);
    } catch (err) { quiet(c, err); return false; }
  }

  /**
   * Read who is part of the player's story here, and the zone's hour and weather. Only what was asked for last counts:
   * an answer to an earlier look is not taken, also when the last one fails. A server without `/npcs` is asked once.
   */
  async function lookAround(c) {
    const asked = c.asked += 1;
    const take = async (key, ask, read) => {
      const { data } = await call(c, ask);
      if (asked !== c.asked) return false;
      const before = JSON.stringify(around());
      c[key] = read(data);
      if (JSON.stringify(around()) !== before) emit('state', snapshot());
      return true;
    };
    try {
      if (!c.noNpcs) {
        try {
          if (!await take('npcs', (api) => api.getNpcs(), (d) => (Array.isArray(d?.npcs) ? d : null))) return;
        } catch (err) {
          if (!(err instanceof ApiError) || err.code !== 'not_found') throw err;
          c.noNpcs = true;
        }
      }
      if (asked === c.asked) await take('here', (api) => api.getWorld(), (d) => d?.here ?? null);
    } catch (err) { quiet(c, err); }
  }

  /** After a turn, a move, or a while: where the player is, then what is around them there. */
  async function refresh(c) {
    if (await refreshMe(c)) await lookAround(c);
  }

  /** Now and then: the announcements, and what other devices, the operator or a new pack changed around the player. */
  async function watch() {
    if (watching) return;
    watching = true;
    try {
      while (alive()) {
        const c = conn;
        if (status === Status.READY && c && visible()) {
          try {
            const first = annCursor === null;
            const { data } = await call(c, (api) => api.getAnnouncements({ after: annCursor, limit: 20 }));
            const items = (Array.isArray(data?.items) ? data.items : [])
              .map((a) => ({ id: a?.id, at: a?.at, kind: a?.kind, text: oneLine(a?.text) })).filter((a) => a.text);
            if (typeof data?.next === 'string' && data.next) annCursor = data.next;
            if (items.length) emit('announcements', { items, first });
          } catch (err) { quiet(c, err); }
        }
        await sleep(announcementsMs, life.signal);
        if (status === Status.READY && conn && visible()) await refresh(conn);
      }
    } catch (err) {
      if (alive()) logError(err);
    } finally { watching = false; }
  }

  // ───────────────────────────────── submissions

  function submission(what) {
    made += 1;
    return { submissionId: `n${made}`, clientTurnId: null, turnId: null, kind: 'act', npc: null, near: null, words: '', action: '',
      zone: null, placed: false,                               // placed: the server said the zone, it is not just believed
      resumed: false, started: false, asking: false, voided: false, parts: [], times: {}, machine: initialTurnState(), sender: null, ...what };
  }

  /**
   * What is not settled of the player who was here last, as plain data; null when nobody was. Theirs only: it says whose.
   * `until`: nobody is signed in, and does nobody before then, it is forgotten on this page too, as on the next one.
   */
  function remember(until = null) {
    if (!memory) return null;
    if (until !== null && !conn) memory.until = until;           // (signed in, nothing of it grows old)
    // A send that nobody has answered yet counts as one without an answer: the next page may find its turn by the id
    const e = conn?.current;
    const asked = e?.started && !e.turnId && e.clientTurnId && !memory.unsettled.has(e.action) ? [e] : [];
    const plain = (list) => [...list].map((e) => ({ id: e.submissionId, ...Object.fromEntries(KEPT.map((k) => [k, e[k]])),
      refused: e.sender?.refused ?? e.refused }));
    return { player: memory.session.player_id, character: memory.character, unsettled: plain([...memory.unsettled.values(), ...asked]), open: plain(memory.open.values()) };
  }
  /** Whether the same words again would be one of these submissions, not another turn: its id is still there, or it is asked about first. */
  const holds = (ids) => Boolean(memory) && [...memory.unsettled.values(), ...[...memory.open.values()].filter((e) => e.voided)].some((e) => ids.includes(e.submissionId));
  function recalled({ player, character, unsettled, open, until }) {
    // Older tabs kept no flag. A turn proves there was a character; a draft alone does not.
    if (character === undefined && (unsettled.length || open.length)) character = true;
    const again = ({ id, ...what }) => submission({ ...Object.fromEntries(KEPT.map((k) => [k, what[k]])), submissionId: `k${id}` });     // (an id of its own on this page)
    return { session: { player_id: player }, character, told: new Map(), until,
      unsettled: new Map(unsettled.map(again).map((e) => [e.action, e])), open: new Map(open.map(again).map((e) => [e.turnId, e])) };
  }

  function about(e) {
    const { submissionId, turnId, kind, npc, near, words, action, zone, resumed } = e;
    return { submissionId, turnId, kind, npc, near, words, action, zone, resumed };
  }

  /** What a turn read from the server is about, when this page did not write it. */
  function describe(e, action) {
    if (e.action || typeof action !== 'string') return;
    const talk = readTalkAction(action, [...names]);
    Object.assign(e, { action, kind: talk ? 'talk' : 'act', npc: talk?.npc ?? null, words: talk?.words ?? action });
  }

  // A reload during takeUp may leave both a placeholder and the original send. Outside recent history
  // keep the lookup-only guard on legacy ids with no timestamp.
  function recorded(m, turn, recent = true) {
    const entry = m.open.get(turn.id);
    if (entry?.action) return entry;
    return claim(m, turn, recent) ?? entry;
  }

  /** The submission without an answer that `t` is, when the server gives its client_turn_id. The same words are a new turn then. */
  function claim(m, t, recent = true) {
    if (typeof t.client_turn_id !== 'string') return null;
    for (const [action, e] of m.unsettled) {
      if (e.clientTurnId !== t.client_turn_id || (!recent && !Number.isFinite(e.sentAt))) continue;
      m.unsettled.delete(action);
      e.turnId = t.id;
      m.open.set(t.id, e);
      return e;
    }
    return null;
  }

  /** Before a submission is sent again: the words were for the zone the player was in. Moved elsewhere, it ends there. */
  async function stillThere(c, e) {
    const revision = c.consentRevision;
    const { data } = await within(lookMs, (signal) => call(c, (api) => api.getMe({ signal })), c.signal);        // (no answer: as if none came to the send itself)
    if (data?.me) takeMe(c, data.me, revision);
    if (!c.signal.aborted && zoneOf(c.me) !== e.zone) throw new BridgeError('zone_changed');
  }

  /** After every wait and before every send: the player can still play, and is where the words were said. */
  function stillMeant(c, zone) {
    stillOurs(c);
    if (status !== Status.READY) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status, notAccepted: true });
    if (zoneOf(c.me) !== zone) throw new BridgeError('zone_changed', { notAccepted: true });
  }

  /** `/me` says where the player is, and nobody moves during a turn: that is the turn's zone. */
  function place(c) {
    const e = c.current;
    if (!e?.turnId || e.placed || c.me?.active_turn !== e.turnId) return;
    e.zone = zoneOf(c.me);
    e.placed = true;
  }

  function start(e, settled = false) {
    Object.assign(e, { started: true, parts: [], times: { sent: now() } });
    emit('turn-start', { ...about(e), settled });
  }

  function step(c, e, ev) {
    const before = e.machine;
    e.machine = turnReducer(before, ev);
    if (e.machine === before) return;
    const t = e.machine;
    if (c.current === e) slowWatch(isWriting(t));
    if ([Phase.RUNNING, Phase.NARRATING].includes(t.phase)) e.began = true;
    if (t.phase === Phase.COMMITTED) {
      const zone = oneLine(t.state?.location?.zone);
      if (zone) e.zone = zone;
      e.placed = true;
      e.parts = turnParts(t.narration, t.passages);            // only now does the server say who speaks
      e.times.firstPart ??= now();
      if (e.parts.length) emit('turn-part', { ...about(e), parts: e.parts.slice() });
    }
    if (isActive(t.phase)) {
      emit('turn-progress', { ...about(e), phase: t.phase, position: t.position, attempt: t.attempt, retryCode: t.retryCode,
        connection: t.connection, commitUnknown: t.commitUnknown, slow: t.slow });
    }
  }

  /** Say something to a character. Resolves once the server accepted the turn; what follows comes as events. */
  function talk(npcName, text) {
    const npc = oneLine(npcName);
    if (!npc || [...npc].length > NAME_MAX_CHARS) return Promise.reject(new BridgeError('invalid_npc'));
    if (!oneLine(text)) return Promise.reject(new BridgeError('invalid_action', { reason: 'empty' }));
    names.add(npc);
    return submit({ kind: 'talk', npc, near: npc, words: oneLine(text), action: talkAction(npc, text) });
  }

  /** Do something, in the player's own words. `near`: the character they stand with, given back in the events. */
  function act(text, { near = null } = {}) {
    return submit({ kind: 'act', npc: null, near, words: typeof text === 'string' ? text.trim() : '', action: text });
  }

  async function submit(what) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    if (c.current || c.moving) throw new BridgeError('turn_in_progress', { turnId: c.current?.turnId ?? null });
    const v = validateAction(what.action);
    if (!v.ok) throw new BridgeError('invalid_action', { reason: v.reason });
    const m = c.memory;
    const zone = zoneOf(c.me);                                 // where the player saw themselves when they said it: it goes there or nowhere
    const doubtful = [...m.open.values()].filter((o) => o.voided && o.action === v.action).reverse();
    for (const x of doubtful) {       // (each may have been said again)
      if (await stands(c, x)) return { turnId: x.turnId, reused: true };
    }
    stillMeant(c, zone);
    // The same words after a send that was not accepted are the same submission: the same id, so never a second turn.
    const e = m.unsettled.get(v.action) ?? submission({ clientTurnId: newId(), sentAt: now() });
    m.unsettled.delete(v.action);
    Object.assign(e, what, { action: v.action, zone, placed: false, resumed: false, conn: c });
    e.sender ??= createTurnSubmitter({
      now, sentAt: e.sentAt ?? null, wasRefused: e.refused, recent: () => ours(e.conn, (api) => api.listTurns({ limit: RECENT_TURNS })),
      postTurn: (id, action, { beforeResend, checkAge }) => within(sendMs, (signal) => write(e.conn, (api) => {
        signal.throwIfAborted();                               // (given up before it was its turn: another try is under way)
        stillMeant(e.conn, e.zone);
        e.asking = true;                                       // until an answer says that there is no such turn
        return api.postTurn(id, action, { zone: e.zone, signal, checkAge }).catch((err) => { if (err instanceof ApiError && !leavesItOpen(err)) e.asking = false; throw err; });
      }, beforeResend), e.conn.signal),
      newId: () => e.clientTurnId,
      renewId: (at) => { e.sentAt = at; e.clientTurnId = newId(); return e.clientTurnId; },
      sleep: (ms) => sleep(ms, e.conn.signal),
      onRetry: (attempt, err) => step(e.conn, e, { type: 'retry', attempt, code: whyAgain(err), retryAfter: err.retryAfter }),
    });
    c.current = e;
    slowWatch(false);
    e.machine = turnReducer(initialTurnState(), { type: 'submit', action: v.action });
    start(e);
    step(c, e, { type: 'connection', mode: 'idle' });
    let result;
    try {
      result = await e.sender.submit(v.action, { beforeResend: async () => {
        await stillThere(c, e);
        for (const x of doubtful) {
          if (x.voided) await stands(c, x, e);
          if (x.machine?.phase === Phase.COMMITTED) return { id: x.turnId, status: 'committed' };
        }
      } });
      if (result.kind === 'accepted') e.turnId = result.turn.id;
      if (e.turnId && !m.told.has(e.turnId)) m.open.set(e.turnId, e);
      stillOurs(c);
    } catch (err) {
      if (!e.turnId && e.sender.pending) m.unsettled.set(v.action, e);           // (none left: the id was another turn's)
      stillOurs(c);                                            // signed out, someone else, or closed: already said
      c.current = null;
      emit('turn-failed', { ...about(e), error: err, uncertain: Boolean(e.sender.pending?.uncertain) });
      emit('state', snapshot());
      if (c.me?.active_turn) takeUp(c, c.me.active_turn);      // read before the last repeat: perhaps this one
      if (err.code === 'zone_changed') refresh(c);             // where they are now
      throw err;
    }
    if (result.kind === 'in_progress') {                       // another tab's turn: this one was not sent
      c.current = null;
      const err = new BridgeError('turn_in_progress', { turnId: result.turnId });
      emit('turn-failed', { ...about(e), error: err, uncertain: false });
      takeUp(c, result.turnId);
      throw err;
    }
    if (m.told.has(e.turnId)) {                                // it had arrived: its turn was taken up, and is over
      c.current = null;
      emit('turn-known', { ...about(e), known: m.told.get(e.turnId) });
      emit('state', snapshot());
      return { turnId: e.turnId, reused: true };
    }
    e.times.accepted = now();
    step(c, e, { type: 'accepted', turn: result.turn });
    if (!isTerminal(e.machine.phase)) refreshMe(c);            // where the server has the player during this turn
    run(c, e);
    return { turnId: e.turnId, reused: result.reused };
  }

  /**
   * The words of a turn that was voided for no reason of theirs are sent again: the server may have found meanwhile that
   * it stands. Then it is delivered, and there is no second one.
   */
  async function stands(c, e, sending = null) {
    c.moving = true;                                           // nothing else is sent while this is asked
    try {
      const { data } = await within(lookMs, (signal) => call(c, (api) => api.getTurn(e.turnId, { signal })), c.signal);
      if (e.voided && data?.turn?.status === 'committed') deliver(c, e, data.turn);
    } catch (err) {
      if (c.signal.aborted || err?.status !== 404 || err.code !== 'turn_not_found') throw err;
      if (e.voided) {
        e.voided = false;
        c.memory.open.delete(e.turnId);
        return false;                                        // gone, not corrected: allow a new submission
      }
    } finally { c.moving = false; }
    if (e.voided && c.current && c.current !== sending) throw new BridgeError('turn_in_progress', { turnId: c.current.turnId });
    return !e.voided;
  }

  /**
   * Follow a turn under way that this page did not send, or lost sight of (a reload, another tab, signing in again).
   * Nothing is said about it before the server said what it is and where.
   */
  async function takeUp(c, turnId) {
    const m = c.memory;
    if (c.current || m.told.has(turnId)) return;
    let e = m.open.get(turnId) ?? submission({ turnId });
    m.open.set(turnId, e);                                     // from now on: signed out before it is read, it is not lost
    c.current = e;
    slowWatch(false);
    Object.assign(e, { placed: false, parts: [], machine: initialTurnState() });
    place(c);
    emit('state', snapshot());
    try {
      const { data } = await patiently(c, (api) => api.getTurn(turnId));
      if (!data?.turn) throw new ApiError({ network: true });
      if (!e.placed) await refreshMe(c);
      if (c.signal.aborted || c.current !== e) return;
      if (!e.action) {
        const mine = claim(m, data.turn);
        if (mine) { mine.zone = e.zone; mine.placed = e.placed; c.current = e = mine; }
      }
      describe(e, data.turn.action);
      e.resumed = true;
      e.machine = turnReducer(initialTurnState(), { type: 'attach', turnId });
      start(e);
      step(c, e, { type: 'snapshot', turn: data.turn });
      run(c, e);
    } catch (err) {
      quiet(c, err);
      await lose(c, e);
    }
  }

  /** Follow the current turn to its end, over SSE and then by polling. */
  async function run(c, e) {
    if (isTerminal(e.machine.phase)) { settle(c, e); return; }
    const { turnId } = e;
    const own = new AbortController();
    const cut = () => own.abort(c.signal.reason);
    c.signal.addEventListener('abort', cut, { once: true });
    try {
      await followStream({
        stream: sseStream(({ lastEventId, signal }) => call(c, (api) => api.turnEvents(turnId, { lastEventId, signal })),
          { idleMs: streamIdleMs }),
        poll: turnPoller((id, o) => call(c, (api) => api.getTurn(id, o)), turnId),
        onEvent: (ev) => {
          if (c.current !== e) return;
          step(c, e, ev.type === 'snapshot' ? ev : { type: ev.type, data: ev.data });
          if (isTerminal(e.machine.phase)) { settle(c, e); own.abort(); }          // not waiting for the stream to close
        },
        onConnection: (mode) => { if (c.current === e && isActive(e.machine.phase)) step(c, e, { type: 'connection', mode }); },
        sleep: (ms) => sleep(ms, own.signal),
        signal: own.signal,
        pollIntervalMs,
      });
    } catch (err) {
      if (own.signal.aborted) return;
      quiet(c, err);
      await lose(c, e);
    } finally {
      c.signal.removeEventListener('abort', cut);
    }
  }

  /** The server does not know the turn. Another player's cookie gives the same answer, so ask who is signed in first. */
  async function lose(c, e) {
    if (c.signal.aborted) return;
    await connect();
    if (c.signal.aborted || c.current !== e) return;
    c.current = null;
    c.memory.open.delete(e.turnId);
    if (e.started) emit('turn-interrupted', { ...about(e), reason: 'lost' });
    emit('state', snapshot());
  }

  /** The end of a turn that is not being followed: read from the record of recent turns, or corrected later. */
  function deliver(c, e, turn) {
    const corrected = e.voided;
    describe(e, turn.action);
    Object.assign(e, { resumed: true, voided: false, parts: [] });
    e.machine = turnReducer(initialTurnState(), { type: 'attach', turnId: turn.id });
    if (!corrected) start(e, true);
    step(c, e, { type: 'snapshot', turn });
    settle(c, e, corrected);
  }

  function settle(c, e, corrected = false) {
    const m = c.memory;
    const t = e.machine;
    e.times.done = now();
    if (c.current === e) c.current = null;
    m.told.set(e.turnId, e.submissionId);
    if (t.phase === Phase.VOIDED) {
      if (c.me?.active_turn === e.turnId) c.me = { ...c.me, active_turn: null };
      e.voided = CORRECTABLE_VOID.has(t.error?.code);
      if (!e.voided) m.open.delete(e.turnId);
      emit('turn-void', { ...about(e), error: t.error, began: t.began || e.began === true });
      if (e.voided) recheck(c, e);
    } else {
      m.open.delete(e.turnId);
      if (c.me) {
        const here = t.state?.location?.zone === c.me.location?.zone;
        const active_turn = c.me.active_turn === e.turnId ? null : c.me.active_turn;
        const next = withTurnState(c.me, t.state);
        const moved = next.location?.zone !== c.me.location?.zone;
        c.me = { ...next, active_turn, opening: here || moved ? null : c.me.opening };
        if (moved) { c.suggestions = []; c.suggestedAt = -1; }
        else if (here) suggest(c, t);
      }
      const { sent, accepted = null, firstPart = null, done } = e.times;
      const elapsed = (at) => sent == null || at === null ? null : at - sent;
      emit('turn-done', { ...about(e), parts: e.parts.slice(), suggestions: c.suggestions.slice(), state: t.state,
        corrected: corrected || Boolean(t.corrected),
        timing: { acceptedMs: elapsed(accepted), firstPartMs: elapsed(firstPart), doneMs: elapsed(done) } });
    }
    emit('state', snapshot());
    refresh(c);
  }

  /** A turn recorded voided may turn out committed (§2.5 "corrected"): look again a few times. catchUp() looks too. */
  async function recheck(c, e) {
    try {
      for (const ms of recheckDelays) {
        await sleep(ms, c.signal);
        if (!e.voided) return;
        const { data } = await patiently(c, (api) => api.getTurn(e.turnId));
        if (e.voided && data?.turn?.status === 'committed') { deliver(c, e, data.turn); return; }
      }
    } catch (err) { quiet(c, err); }
  }

  /** Ask the server to drop the turn that is current now. The turn's own end still comes as an event. */
  async function cancel() {
    const c = conn;
    const e = c?.current;
    if (!e) return { requested: false, code: 'no_turn' };
    if (!e.turnId) return { requested: false, code: 'not_accepted' };
    const { turnId } = e;
    try {
      await write(c, (api) => api.cancelTurn(turnId), () => { if (c.current !== e) throw new BridgeError('turn_finished'); });
      return { requested: true };                              // voided or committed: the stream says which
    } catch (err) {
      if (err instanceof ApiError || err instanceof BridgeError) return { requested: false, code: err.code };
      throw err;
    }
  }

  // ───────────────────────────────── moving between zones, consent

  const canTravel = (zoneId) => Boolean(readTravel(conn?.me?.travel)?.destinations.some((d) => d.zoneId === zoneId));

  /** Move to a zone the server offers. Resolves to the new state; not a turn. */
  async function travel(zoneId) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    if (c.current || c.moving) throw new BridgeError('turn_in_progress', { turnId: c.current?.turnId ?? null });
    if (!canTravel(zoneId)) throw new BridgeError('invalid_destination');
    c.moving = true;
    try {
      const revision = c.consentRevision;
      const { data } = await write(c, (api) => api.travel(zoneId));
      if (data?.me) takeMe(c, data.me, revision);
      else await refreshMe(c);
      stillOurs(c);
      lookAround(c);
      return snapshot();
    } catch (err) {
      if (c.signal.aborted || !(err instanceof ApiError)) throw err;
      if (err.code === 'turn_in_progress' && typeof err.details?.turn_id === 'string') takeUp(c, err.details.turn_id);
      else {
        await refreshMe(c);                                    // a lost answer: the move may have happened
        stillOurs(c);
        if (c.me?.location?.zone === zoneId) { lookAround(c); return snapshot(); }
      }
      throw err;
    } finally {
      c.moving = false;
    }
  }

  /**
   * Make the player's character (the names are checked with validateCharacterName before). Resolves to the state; throws an
   * ApiError (name_taken, invalid_name) or a BridgeError. Is there one already, that one is used.
   */
  async function createCharacter(name, appearance = '') {
    const c = conn;
    if (status !== Status.NO_CHARACTER || !c) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    try {
      const { data } = await write(c, (api) => api.createCharacter(name, appearance));
      if (conn === c && typeof data?.view === 'string') {      // a character made ends the view it was sent with
        c.session = c.memory.session = { ...c.session, view: data.view };      // (else it looks as if the first one was replaced)
        c.api.setView(data.view);
      }
    } catch (err) {
      if (!(err instanceof ApiError) || err.code !== 'character_exists') throw err;
    }
    return connect();
  }

  /** The player signs out, by a press of their own: nothing of theirs stays on the page. */
  async function logout() {
    const c = conn;
    if (!c) return;
    let warning;
    await write(c, async (api) => {
      try { await api.logout(); } catch (err) {
        // A 401 here ends an explicit logout, not an unexpected expiry with drafts to keep.
        if (err.code === 'logged_out_unsaved') warning = err;
        else if (err.status === 401) warning = new BridgeError('signed_out');
        else throw err;
      }
    });
    if (conn === c) stopFor('player_changed', Status.LOGIN);
    if (warning) throw warning;
  }

  /**
   * The player's own answer to the consent question (true or false), then on to playing. Resolves to the state, with
   * `asked: false` when the server asks for none any more: then nothing was recorded. `version`: of the notice they read;
   * is it another one by now, a newer server records nothing (consent_changed), and the state has the new one. Throws when
   * it is somebody else's page by the end of it: the answer was the player's who gave it.
   */
  async function answerConsent(collect, { version = null } = {}) {
    const c = conn;
    if (!c?.me) throw new BridgeError('not_ready', { status });
    const answer = c.answering.then(() => {
      stillOurs(c);
      return write(c, (api) => api.setConsent(collect, version));
    });
    c.answering = answer.catch(() => {});
    let asked = true;
    let older = false;                                         // an answer older than what is known here says nothing of now
    try {
      const { data } = await answer;
      if (data?.me) takeMe(c, data.me, null);
      older = Boolean(data?.me) && c.me !== data.me;
    } catch (err) {
      if (err instanceof ApiError && err.code === 'consent_changed') { await refreshMe(c); stillOurs(c); }
      if (!(err instanceof ApiError) || err.code !== 'not_found') throw err;
      asked = false;
    }
    if (older && !(await refreshMe(c))) { stillOurs(c); throw new ApiError({ network: true }); }
    const state = await connect();
    stillOurs(c);
    return { ...state, asked };
  }

  function on(type, fn) {
    const set = listeners.get(type);
    if (!set) throw new BridgeError('unknown_event', { type });
    set.add(fn);
    return () => set.delete(fn);
  }

  /** Stop for good: nothing is sent, waited for or said after this. Can be called again. */
  function close() {
    if (!alive()) return;
    status = Status.CLOSED;
    for (const set of listeners.values()) set.clear();
    const c = conn;
    conn = null;
    memory = null;
    c?.end('closed');
    slowWatch(false);
    life.abort(new BridgeError('closed'));
  }

  return { connect, talk, act, cancel, travel, canTravel, answerConsent, createCharacter, logout, remember, holds, on, close,
    get state() { return snapshot(); } };
}
