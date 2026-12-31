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
// A new sign-in for the same character keeps the connection. Without a generation, a changed view ends it
// (view_changed). Another player or a remade character also clears the player's words.

import { ApiError, LOGIN_PATH, createApi } from '../../web/src/api.js';
import { mustAsk, readConsent, consentWriter } from '../../web/src/consent.js';
import { cleanSuggestions, flagLabels, readOpening, readTravel,
  readBag, readHunts, readLoop, readTrade, withTurnState } from '../../web/src/guidance.js';
import { Phase, initialTurnState, isActive, isTerminal, isWriting, turnReducer } from '../../web/src/turn-state.js';
import { t as words } from '../../web/src/strings.js';
import { isSamePlayer, isSameSession, isSameView, provenRead, sameCharacter, readSession as sessionIn } from '../../web/src/session.js';
import { CORRECTABLE_VOID, createSends } from '../../web/src/sends.js';
import { IDLE_MS, SLOW_MS, TURN_TERMINAL, createSlowWatch, followStream, readPatiently, sseStream, turnPoller, whyAgain } from '../../web/src/turns.js';
import { oneMore, sleep as realSleep, uuid4 } from '../../web/src/util.js';
import { validateAction } from '../../web/src/validate.js';
import { NAME_MAX_CHARS, NARRATION, oneLine, readTalkAction, talkAction, turnParts } from './turn-text.js';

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

export { CORRECTABLE_VOID };
export const RECENT_TURNS = 20;
/** What another page of the same player needs to know of a submission that is not settled. */
const KEPT = ['clientTurnId', 'turnId', 'kind', 'npc', 'near', 'words', 'action', 'zone', 'beside', 'voided', 'began', 'cancelled', 'repeats', 'since', 'refused'];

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
  onSending = () => {},                          // update a hidden tab before a pending request can leave
  newId = uuid4,
  now = () => Date.now(),
  recall = null,                                  // remember() of the page before this one, and `until` when it may be used
  returnTo = null,                                // this page's path, when the server may end a sign-in there (return_paths)
  visible = () => true,                           // whether the page is looked at: nothing is asked again and again while not
  announcementsMs = 60000,                        // between two readings of the announcements, and of what is around the player
  retryDelays = [3000, 6000, 12000, 30000],       // between attempts to reach a server that went away
  lookDelays = [1000, 3000, 8000],                // between tries to read what is around the player, when one is lost on the way
  characterDelays = [5000, 10000, 20000, 30000],  // between looks whether there is a character now
  recheckDelays = [5000, 20000, 60000],           // a voided turn the server may still correct (RFC-0004 §2.5)
  offlineAfter = 2,                               // failed requests in a row before saying "offline"
  pollIntervalMs = 2500,
  slowMs = SLOW_MS,                               // a turn that is written this long is said to take long
  streamIdleMs = IDLE_MS,
  lookMs = 10000,                                 // for a look at who is here, or before words are sent again: at the player, or at a voided turn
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
  const client = (signal, heard = {}) => createApi({ signal, fetchImpl, readMs: lookMs, writeMs: sendMs, ...heard });
  const door = { api: client(life.signal), signal: life.signal };                  // asks who is signed in

  // ───────────────────────────────── state

  function snapshot() {
    const me = conn?.me ?? null;
    const loc = me?.location;
    const { hp, hp_max: max } = me?.fight ?? {};
    const hasLife = Number.isSafeInteger(hp) && Number.isSafeInteger(max) && max > 0 && hp >= 0 && hp <= max;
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
      flagsIn: (Array.isArray(me?.flags) ? me.flags : []).filter((f) => typeof f?.id === 'string').map(({ id, zone }) => ({ id, zone })),        // the same as the server says them: two zones may have one of the same name
      stateVersion: Number.isInteger(me?.state_version) ? me.state_version : null,
      opening: readOpening(me?.opening),
      travel: readTravel(me?.travel),
      dealt: conn?.dealt ?? null,                            // what changed hands in the newest turn, when that ended with no page of theirs to say it (readTrade)
      bag: readBag(me?.bag),                                 // what the player has; null in a world that keeps no count
      hunts: (me && conn.hunts) ?? null,                          // whom they may fight in the scene for what they leave (another Map with each `/me`); null: nobody here
      loop: (me && conn.loop) ?? null,                       // what a scene may be told of what they have with them (another object with each `/me`); null: this server says nothing of it
      suggestions: conn?.suggestions.slice() ?? [],
      // what one may do in the fight the player is in, a word each; null: they are in none
      fight: me?.fight && typeof me.fight === 'object' ? { moves: cleanSuggestions(me.fight.moves), ...(hasLife && { life: 100 * hp / max }) } : null,
      consent: readConsent(me?.consent),
      turnActive: Boolean(conn?.current),
      ...around(),
    };
  }

  /**
   * What the server says is around the player, for the zone `/me` says they are in; null: not known (an older server too).
   *  - npcs: the names of those who are part of this player's story here. One who is not on it is only not met yet: they
   *    can be talked to all the same, and the engine decides who answers.
   *  - here: { period, weather, ahead }, the ids of the zone's own hour and weather (weather null: the zone has none), `part`: which third of the hour it is (0, 1, 2), and the
   *    hours to come, each `{ period, minutes }` of the player's time (left out: the server does not say).
   */
  function around() {
    const zone = conn?.me?.location?.zone;
    const at = (x) => (typeof zone === 'string' && x?.zone === zone ? x : null);
    const list = at(conn?.npcs);
    const here = at(conn?.here);
    const ahead = (Array.isArray(here?.ahead) ? here.ahead : []).map((x) => ({ period: oneLine(x?.period), minutes: x?.minutes }))
      .filter((x) => x.period && Number.isSafeInteger(x.minutes) && x.minutes > 0);
    return { npcs: list && list.npcs.map((n) => oneLine(n?.name)).filter(Boolean),
      here: here && { period: oneLine(here.period), weather: oneLine(here.weather) || null, ...([0, 1, 2].includes(here.part) ? { part: here.part } : {}), ...(ahead.length ? { ahead } : {}) } };
  }

  function setStatus(next, extra = null) {
    if (!alive() || status === next) return;
    const before = status;
    status = next;
    if (next === Status.LOGIN || next === Status.NOT_MEMBER) emit('auth', { status: next, before, ...extra });
    emit('state', snapshot());
    if (before === Status.OFFLINE) emit('connection', { online: true });
  }

  const zoneOf = (me) => oneLine(me?.location?.zone) || null;

  /** Take a `/me`. False when it is of another view: then this connection is over and a new one is being made. */
  function takeMe(c, me, revision) {
    if (!isSameView(c.session, me, c.api)) { if (isSamePlayer(c.session, me)) changedView(); else changedPlayer(); return false; }
    // An answer that left before a newer turn or move is older: the newer state stays (state_version, §2.4). Without a
    // view a lower number may be another character's (as in the text client).
    const older = typeof c.session?.view === 'string' && me.state_version < c.me?.state_version;
    if (revision === null) c.consentRevision += 1;
    if (older) return true;
    if (revision !== null && revision !== c.consentRevision) me = { ...me, consent: c.me?.consent };
    const moved = c.me?.location?.zone !== me.location?.zone;
    c.me = me;
    c.hunts = readHunts(me.hunts);
    c.loop = readLoop(me.loop);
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

  /** The session the server just gave: the same character goes on with the new credentials, another's starts anew. */
  function takeSession(session) {
    // Who it is comes first: another player is one, however long the page was left. Of the same one, what was kept too long is gone
    if (memory && !isSamePlayer(memory.session, session)) changedPlayer();
    else if (memory && (memory.character !== false || memory.session.has_character) && isRemade(memory.session, session)) changedPlayer('character_remade');
    else {
      if (typeof memory?.until === 'number' && memory.until < now()) { memory = null; emit('identity', { reason: 'expired' }); }
      if (conn && !isSameSession(conn.session, session)) changedView();
    }
    if (conn) {
      conn.session = memory.session = session;
      conn.api.setCsrf(session.csrf);
      conn.api.setView(session.view, session.character_generation);
      conn.api.setAccepts(session.accepts);
      return conn;
    }
    if (memory) { memory.session = session; delete memory.until; }
    memory ??= { session,                                      // whose: the last session of them
      character: false,                                        // whether there was a character
      sends: sentences(),                                      // what was sent, or was to be, and what became of it (sends.js); `of`: its submission
      open: new Map(),                                         // turn id → submission whose end is not known, or not final
      told: new Map() };                                       // turn id → the submission its end was said for
    const controller = new AbortController();
    const c = conn = { session, memory, consentRevision: 0, writeConsent: consentWriter(controller.signal), signal: controller.signal, end: (code) => controller.abort(new BridgeError(code)),
      api: client(controller.signal, { guard, sameSession: () => stillTheirs(c),
        viewChanged: (method, path, status) => {
          if (conn !== c) return;
          if (method === 'POST' && path === '/turns' && status === 409) {
            // Record the refusal before aborting this request along with its view.
            c.current?.heard?.(new ApiError({ status, code: 'view_changed' }));
          }
          changedView();
        } }), me: null, suggestions: [], suggestedAt: -1,
      current: null, moving: false, dealt: null, committedSeq: -1, npcs: null, here: null, asked: { npcs: 0, here: 0, turns: 0 }, noNpcs: false };
    c.api.setCsrf(session.csrf);
    c.api.setView(session.view, session.character_generation);
    c.api.setAccepts(session.accepts);
    return c;
  }

  /**
   * The connection is over: stop everything it began, then say that whatever belongs to its player has to go. A
   * submission that was not accepted before that was not sent, or nobody knows: it
   * failed, and keeps its id for the same player. One that was accepted is interrupted: its end is still to come for them.
   */
  function leave(code) {
    const c = conn;
    conn = null;
    const e = c?.current;
    if (c) { c.current = null; c.memory.told.clear(); c.end(code); }   // what was said goes with the scene's records
    if (e?.started && !e.turnId && ['view_changed', 'signed_out', 'not_member'].includes(code)) {
      emit('turn-failed', { ...about(e), error: new BridgeError(code), uncertain: c.memory.sends.uncertain(e.action) });
    } else if (e?.started) {
      emit('turn-interrupted', { ...about(e), reason: { player_changed: 'player', view_changed: 'view', no_character: 'character', character_remade: 'character' }[code] ?? 'auth' });
    }
    emit('identity', { reason: code });
  }

  // Only older servers need the same-sign-in heuristic. A missing mark on just one side proves nothing.
  const isRemade = (last, next) => !sameCharacter(last, next)
    || (last.character_generation === undefined && typeof last.csrf === 'string' && last.csrf === next.csrf
      && typeof last.view === 'string' && typeof next.view === 'string' && last.view !== next.view);

  function changedPlayer(code = 'player_changed') {
    leave(code);
    memory = null;
    startAgain();
  }

  /** Another view, and whose it is not known yet: what is not settled is kept until the session says who it is. */
  function changedView() {
    leave('view_changed');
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
   * it throws the reason. Keeps count of whether the server answers (`lost()`: it did not).
   */
  async function call(c, ask, lost = unanswered) {
    stillOurs(c);
    let res;
    try {
      res = await ask(c.api);
    } catch (err) {
      stillOurs(c);
      if (err instanceof ApiError) {
        if (err.network) lost();
        else if (err.status && !endedBy(err) && !lostCharacter(c, err)) answered();        // (without one it never left this page)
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
      if (!(err instanceof ApiError) || err.writeReceived || err.code !== 'csrf_failed') throw err;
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
    if (![Status.OFFLINE, Status.READY, Status.NO_CHARACTER].includes(status)) setStatus(Status.CONNECTING);
    for (let i = 0; i < 3; i += 1) {                         // again when the player changed between the two answers
      let c = null;
      try {
        c = await readSession();
        const revision = c.consentRevision;
        const { data } = await call(c, (api) => api.getMe());
        if (!data?.me) throw new ApiError({ network: true });
        if (!takeMe(c, data.me, revision)) continue;
        c.memory.sends.resume(c.signal);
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
      const items = await readPatiently(() => recent(c), (ms) => sleep(ms, c.signal));
      for (const e of [...m.open.values()]) {
        if (e === c.current || e.voided || items.some((t) => t.id === e.turnId)) continue;             // (voided: the same words again ask about it first)
        await patiently(c, (api) => api.getTurn(e.turnId)).then(
          ({ data: d }) => {
            if (d?.turn?.id !== e.turnId) return;
            // Outside recent history a legacy id without a time is not proof of a match.
            const legacy = m.sends.all().some((s) => s.id === d.turn.client_turn_id && !Number.isFinite(s.since));
            end(c, m.sends.learn(legacy ? { ...d.turn, client_turn_id: null } : d.turn));
          },
          (err) => { if (err?.status !== 404 || err.code !== 'turn_not_found') throw err; m.open.delete(e.turnId); m.sends.forget(e.turnId); });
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
   * Read who is part of the player's story here, and the zone's hour and weather: two requests, and neither waits for the
   * other. A server without `/npcs` is asked once. One that says nothing of where the player is, though `/me` did, cannot
   * for a moment: as good as lost (what is known of the zone stays).
   */
  async function lookAround(c) {
    await Promise.all([
      c.noNpcs ? null : look(c, 'npcs', (api) => api.getNpcs(), (d) => (Array.isArray(d?.npcs) ? d : null)),
      look(c, 'here', (api) => api.getWorld(), (d) => (d?.here === undefined && zoneOf(c.me) ? undefined : d?.here ?? null)),
    ]);
  }

  /**
   * One of the two. Only what was asked for last counts: an answer to an earlier look is not taken, also when the last one
   * fails. One that is lost, or that the server had no time for (`read` gives undefined: or could not say), is asked again
   * soon: nothing else would for a minute, and a scene that has just begun would have an hour of its own till then.
   */
  async function look(c, key, ask, read) {
    const asked = c.asked[key] += 1;
    const over = () => asked !== c.asked[key] || conn !== c;
    for (const delay of [...lookDelays, null]) {
      const was = failures;                                    // both lost together are one sign that the server is away
      let pause = 0;
      try {
        const { data } = await call(c, ask, () => { if (failures === was) unanswered(); });
        if (over()) return;
        const said = read(data);
        if (said !== undefined) {
          const before = JSON.stringify(around());
          c[key] = said;
          if (JSON.stringify(around()) !== before) emit('state', snapshot());
          return;
        }
      } catch (err) {
        if (key === 'npcs' && err instanceof ApiError && err.code === 'not_found') { c.noNpcs = true; return; }
        quiet(c, err);
        if (!(err instanceof ApiError) || !(err.network || err.status === 429 || err.status === 503)) return;
        pause = (err.retryAfter ?? 0) * 1000;
      }
      if (delay === null || over()) return;
      try { await sleep(Math.max(delay, pause), c.signal); } catch { return; }
      if (over()) return;
    }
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
      resumed: false, started: false, voided: false, ended: null, follow: null, parts: [], times: {}, machine: initialTurnState(), ...what };
  }

  /**
   * What is not settled of the player who was here last, as plain data; null when nobody was. Theirs only: it says whose.
   * `until`: nobody is signed in, and does nobody before then, it is forgotten on this page too, as on the next one.
   */
  function remember(until = null) {
    if (!memory) return null;
    if (until !== null && !conn) memory.until = until;           // (signed in, nothing of it grows old)
    const plain = (list) => [...list].map((e) => Object.fromEntries([['id', e.submissionId], ...KEPT.map((k) => [k, e[k]])]));
    const { sends, open } = memory;
    return { player: memory.session.player_id, character: memory.character || memory.session.has_character === true,
      character_generation: memory.session.character_generation,
      unsettled: plain(sends.all().map((s) => ({ ...s.of, clientTurnId: s.id, cancelled: !s.wanted, repeats: s.repeats,
        since: s.since ?? now(), refused: !s.spare && !sends.pending(s.action) }))),
      open: plain([...open.values()].map((e) => { const r = sends.turn(e.turnId); return { ...e, cancelled: r?.wanted === false, repeats: r?.repeats ?? [] }; })) };
  }
  function sentences() {
    const sends = createSends({ newId, now, sleep, lookMs, sendMs, pollMs: pollIntervalMs, changed: (r) => { if (conn?.memory.sends === sends) changed(conn, r); },
      cancel: async (id) => { const c = conn; return (await write(c, (api) => { if (sends.turn(id).over) throw new BridgeError('turn_finished'); return api.cancelTurn(id); })).data?.turn ?? null; },
      read: async (id) => (await call(conn, (api) => api.getTurn(id))).data?.turn ?? null });
    return sends;
  }
  /** Whether the same words again would be one of these submissions, not another turn: its id is still there, or it is asked about first. */
  const holds = (ids) => Boolean(memory) && [...memory.sends.all().map((s) => s.of), ...[...memory.open.values()].filter((e) => e.voided)].some((e) => ids.includes(e.submissionId));
  function recalled({ player, character, character_generation, unsettled, open, until }) {
    if (character === undefined && (unsettled.length || open.length)) character = true;
    const repeats = (x) => (Array.isArray(x.repeats) ? x.repeats : []);
    const again = ({ id, ...what }) => submission({ ...Object.fromEntries(KEPT.map((k) => [k, what[k]])), voided: what.voided === true, ended: what.voided === true ? 'voided' : null, submissionId: `k${id}` });     // (an id of its own on this page)
    const sends = sentences();
    for (const x of unsettled) {
      const e = again(x);
      sends.adopt({ action: e.action, id: e.clientTurnId, wanted: x.cancelled !== true, of: e,
        repeats: repeats(x), since: x.since ?? x.sentAt, refused: x.refused === true });
    }
    const known = new Map();
    for (const x of open) { const e = again(x); known.set(e.turnId, e); sends.adoptTurn({ id: e.turnId, action: e.action || null, wanted: x.cancelled !== true, voided: e.voided, repeats: repeats(x) }); }
    return { session: { player_id: player, character_generation }, character, told: new Map(), until, sends, open: known };
  }

  function about(e) {
    const { submissionId, turnId, kind, npc, near, words, action, zone, resumed } = e;
    return { submissionId, turnId, kind, npc, near, words, action, zone, resumed, ...(e.beside === true && { beside: true }), ...(e.seq != null && { seq: e.seq }) };
  }

  /** What a turn read from the server is about, when this page did not write it. */
  function describe(e, action) {
    if (e.action || typeof action !== 'string') return;
    const talk = readTalkAction(action, [...names]);
    Object.assign(e, { action, kind: talk ? 'talk' : 'act', npc: talk?.npc ?? null, words: talk?.words ?? action });
  }

  /**
   * The submission a turn is of: the one it was sent with, whatever was made for the turn before that was known; null when it
   * is nobody's here (one of a list, that this page never followed).
   */
  function submissionOf(c, r) {
    const { open } = c.memory;
    const was = open.get(r.id) ?? null;
    const mine = r.said?.of;
    if (!mine || was === mine || was?.started) return was;
    // Its end was told: nothing of it is open any more. (One that was voided may stand after all: that is another end, still to come.)
    if (!was && (mine.ended === 'committed' || (mine.ended === r.turn?.status && !mine.voided))) return mine;
    mine.turnId = r.id;
    if (was) Object.assign(mine, { zone: was.zone, placed: was.placed, started: false });           // (that it had begun ended with the send)
    if (was && c.current === was) c.current = mine;
    open.set(r.id, mine);
    return mine;
  }

  /** Of a turn there is news (sends.js): it is over, or stands after all, or is one of this page's, or is not wanted any more. */
  function changed(c, r) {
    const e = submissionOf(c, r);
    if (r.gone) { c.memory.open.delete(r.id); return; }
    if (r.over) { end(c, r); return; }
    if (!e || c.memory.told.has(r.id)) return;
    if (r.wanted) { takeUp(c, r.id); return; }
    if (c.current !== e || (e.started && !r.spare)) return;    // (cancelled while it is awaited: its end is awaited still)
    // One that is dropped is not awaited. What it only repeats was told, or will be
    c.current = null;
    if (e.started) emit('turn-known', { ...about(e), known: firstOf(c, r), uncertain: true });
    emit('state', snapshot());
  }
  /** The submission of the turn that stands, which these words only repeat. */
  function firstOf(c, r) {
    const id = r.repeats.find((x) => c.memory.sends.turn(x)?.turn?.status === 'committed');
    return c.memory.open.get(id)?.submissionId ?? c.memory.told.get(id);
  }
  /** The one place where a turn ends, whichever answer said so. Once; and once more when it stands after all. */
  function end(c, r) {
    const m = c.memory;
    if (!r?.over) return;
    const e = submissionOf(c, r);
    if (!e) return;
    if (e.ended === 'committed' || e.ended === r.turn.status) return;
    e.seq = r.turn.seq ?? e.seq;
    e.ended = r.turn.status;
    if (r.spare && r.turn.status === 'voided') {               // it only repeated what stands: there is nothing to say of it
      m.open.delete(r.id);
      m.told.set(r.id, e.submissionId);
      e.follow?.abort();
      if (c.current === e) { c.current = null; emit('state', snapshot()); }
      refresh(c);
    } else if (c.current === e && e.started) { step(c, e, { type: 'snapshot', turn: r.turn }); settle(c, e); } else deliver(c, e, r.turn);
  }

  /** Before a submission is sent again: the words were for the zone the player was in. Moved elsewhere, it ends there. */
  async function stillThere(c, e, signal) {
    const revision = c.consentRevision;
    const { data } = await call(c, (api) => api.getMe({ signal }));                          // (no answer: as if none came to the send itself)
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
    // Only the scene knows whether this press used the input. Keep its answer with the submission.
    const event = { ...about(e), settled, beside: e.resumed && e.beside === true };
    emit('turn-start', event);
    if (!e.resumed) e.beside = event.beside === true;
  }

  function step(c, e, ev) {
    if (ev.turn?.seq != null) e.seq = ev.turn.seq;
    const before = e.machine;
    e.machine = turnReducer(before, ev);
    if (e.machine === before) return;
    const t = e.machine;
    if ([Phase.RUNNING, Phase.NARRATING].includes(t.phase)) e.began = true;
    if (c.current === e) slowWatch(isWriting(t));
    if (t.phase === Phase.COMMITTED) {
      const zone = oneLine(t.state?.location?.zone);
      if (zone) e.zone = zone;
      e.placed = true;
      e.parts = turnParts(t.narration, t.passages);            // only now does the server say who speaks
      e.times.firstPart ??= now();
      if (e.parts.length) emit('turn-part', { ...about(e), parts: e.parts.slice() });
    }
    if (isActive(t.phase)) {
      emit('turn-progress', { ...about(e), phase: t.phase, position: t.position, startsIn: t.startsIn, startsLate: t.startsLate, attempt: t.attempt, retryCode: t.retryCode,
        connection: t.connection, commitUnknown: t.commitUnknown, held: t.held, slow: t.slow });
    }
  }

  /**
   * `staging` of talk() and act(): where the characters of the scene stand, `{ scene, npcs: { code: spot } }`, all codes of the
   * operator's scenes.json; or a function that gives that, or null, asked before each send. Sent only to a server that asks for it;
   * the words for them are its own (RFC-0004 §2.19).
   */
  /** Say something to a character. Resolves once the server accepted the turn; what follows comes as events. */
  function talk(npcName, text, { staging = null } = {}) {
    const npc = oneLine(npcName);
    if (!npc || [...npc].length > NAME_MAX_CHARS) return Promise.reject(new BridgeError('invalid_npc'));
    if (!oneLine(text)) return Promise.reject(new BridgeError('invalid_action', { reason: 'empty' }));
    names.add(npc);
    return submit({ kind: 'talk', npc, near: npc, words: oneLine(text), action: talkAction(npc, text), staging });
  }

  /** Do something, in the player's own words. `near`: the character they stand with, given back in the events. */
  function act(text, { near = null, staging = null } = {}) {
    return submit({ kind: 'act', npc: null, near, words: typeof text === 'string' ? text.trim() : '', action: text, staging });
  }

  async function submit(what) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    if (c.current || c.moving) throw new BridgeError('turn_in_progress', { turnId: c.current?.turnId ?? null });
    const v = validateAction(what.action);
    if (!v.ok) throw new BridgeError('invalid_action', { reason: v.reason });
    const m = c.memory;
    const version = c.me.state_version;
    const zone = zoneOf(c.me);                                 // where the player saw themselves when they said it: it goes there or nowhere
    // The same words after a send that was not accepted are the same sentence: the same id, so never a second turn.
    const s = m.sends.press(v.action);
    const e = s.of ??= submission({ clientTurnId: s.id });
    Object.assign(e, what, { clientTurnId: s.id, action: v.action, zone, placed: false, resumed: false });
    c.current = e;
    slowWatch(false);
    e.machine = turnReducer(initialTurnState(), { type: 'submit', action: v.action });
    start(e);
    step(c, e, { type: 'connection', mode: 'idle' });
    let result;
    try {
      result = await m.sends.run(s, { signal: c.signal,
        post: async ({ signal, ...out }) => {
          let staged;
          const staging = () => (staged = typeof e.staging === 'function' ? e.staging() : e.staging);
          const send = () => write(c, (api) => {
            signal.throwIfAborted();                           // (given up before it was its turn)
            stillMeant(c, zone);
            e.heard = out.heard;
            return api.postTurn(s.id, v.action, { zone, staging, signal, beforeResend: () => stillThere(c, e, signal), ...out,
              leaving() { out.leaving(); onSending(); } }).finally(() => { if (e.heard === out.heard) e.heard = null; });
          }, () => stillThere(c, e, signal));
          try { return await send(); } catch (err) {
            // An older server by now, which knows of no `staging`: it is asked what it takes, and the same id goes once more without
            if (!staged || err?.writeReceived || !(err instanceof ApiError) || err.status !== 400 || err.code !== 'bad_request' || !c.api.accepts('turn_staging')) throw err;
            await readSession().catch(() => { throw err; });
            if (c.signal.aborted) throw c.signal.reason;
            if (c.api.accepts('turn_staging')) throw err;
            await stillThere(c, e, signal);
            return send();
          }
        },
        place: (signal) => stillThere(c, e, signal),
        find: async (signal) => {
          await recent(c, signal);
          if (!s.turn && !Number.isFinite(s.since)) throw new ApiError({ code: 'retry_expired' });
        },
        getTurn: async (id, signal) => (await call(c, (api) => api.getTurn(id, { signal }))).data?.turn ?? null,
        onRetry: (attempt, err) => step(c, e, { type: 'retry', attempt, code: whyAgain(err), retryAfter: err.retryAfter }) });
    } catch (err) {
      if (c.signal.aborted) throw c.signal.reason;             // signed out, someone else, or closed: already said
      c.current = null;
      const uncertain = m.sends.uncertain(v.action);
      if (err.code === 'known') {                              // a turn of before stands: these words are done, and there is no second one
        emit('turn-known', { ...about(e), known: m.open.get(err.turn.id)?.submissionId ?? m.told.get(err.turn.id), uncertain });
        emit('state', snapshot());
        if (uncertain) seek(c);
        return { turnId: err.turn.id, reused: true };
      }
      if (err.code === 'fight_move' && !c.me?.fight && zone === zoneOf(c.me) && version === c.me?.state_version) {
        const moves = cleanSuggestions(err.details?.moves);
        if (moves.length) c.suggestions = moves;
      }
      emit('turn-failed', { ...about(e), error: err, uncertain });
      emit('state', snapshot());
      if (c.me?.active_turn) takeUp(c, c.me.active_turn); else if (uncertain) seek(c);        // perhaps this one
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
    const r = m.sends.turn(result.turn.id);
    submissionOf(c, r);
    if (m.told.has(r.id)) {                                    // it had arrived: its turn was taken up, and is over
      if (c.current === e) c.current = null;
      if (m.told.get(r.id) !== e.submissionId) emit('turn-known', { ...about(e), known: m.told.get(r.id), uncertain: false });
      emit('state', snapshot());
      return { turnId: r.id, reused: true };
    }
    e.turnId = r.id;
    m.open.set(r.id, e);
    e.times.accepted = now();
    step(c, e, { type: 'accepted', turn: r.turn });
    if (r.over) end(c, r); else { refreshMe(c); follow(c, e); }                 // (where the server has the player during this turn)
    return { turnId: r.id, reused: result.reused };
  }

  /** The newest turns, as the list has them: whichever is one of this page's is known then. */
  async function recent(c, signal = undefined) {
    const asked = c.asked.turns += 1;
    const { data } = await ours(c, (api) => api.listTurns({ limit: RECENT_TURNS, signal }));
    const items = (Array.isArray(data?.items) ? data.items : []).filter((t) => typeof t?.id === 'string');
    const current = asked === c.asked.turns;      // replaying this list can itself settle a turn
    for (const t of items.slice().reverse()) end(c, c.memory.sends.learn(t));
    if (!current) return items;
    // What the newest of them dealt in, as this reading has it: another turn by now, or none (the records were removed), and that is over
    const last = items.find((t) => t.status === 'committed'), trade = readTrade(last);
    if (last?.seq < c.committedSeq) return items;
    c.committedSeq = last?.seq ?? -1;
    const dealt = trade && !trade.none && !c.memory.told.has(last.id) ? { id: last.id, ...trade } : null;
    if (dealt?.id !== c.dealt?.id) { c.dealt = dealt; emit('state', snapshot()); }
    return items;
  }
  /** The server may have a turn of words that are in the input again: look, so that it is shown, or cancelled when nobody wants it. */
  async function seek(c) {
    if (await refreshMe(c) && c.me?.active_turn) takeUp(c, c.me.active_turn);
    if (!c.signal.aborted && c.memory.sends.any) catchUp(c);
  }

  /**
   * Follow a turn under way that this page did not send, or lost sight of (a reload, another tab, signing in again).
   * Nothing is said about it before the server said what it is and where.
   */
  async function takeUp(c, turnId) {
    const m = c.memory;
    const known = m.sends.turn(turnId);
    if (c.current) return;
    if (m.told.has(turnId) || known?.wanted === false) {
      emit('state', snapshot());                               // a refused send may just have left the page idle
      return;
    }
    let e = m.open.get(turnId) ?? submission({ turnId });
    m.open.set(turnId, e);                                     // from now on: signed out before it is read, it is not lost
    if (known?.over) { end(c, known); return; }                // the list arrived before the refusal
    c.current = e;
    slowWatch(false);
    Object.assign(e, { placed: false, started: false, parts: [], machine: initialTurnState() });
    place(c);
    emit('state', snapshot());
    try {
      const { data } = await patiently(c, (api) => api.getTurn(turnId));
      if (!data?.turn) throw new ApiError({ network: true });
      if (!e.placed) await refreshMe(c);
      if (c.signal.aborted) return;
      const r = m.sends.learn(data.turn);                      // (is it one of this page's, that is known now; is it over, it is told)
      if (c.current?.turnId !== turnId || c.current.started) return;
      e = c.current;
      e.seq = r.turn.seq;
      describe(e, r.turn.action);
      e.resumed = true;
      e.machine = turnReducer(initialTurnState(), { type: 'attach', turnId });
      start(e);
      step(c, e, { type: 'snapshot', turn: r.turn });
      follow(c, e);
    } catch (err) {
      quiet(c, err);
      if (c.current?.turnId === turnId) await lose(c, c.current);
    }
  }

  /** Follow the current turn to its end, over SSE and then by polling. */
  async function follow(c, e) {
    const { turnId } = e;
    const own = e.follow = new AbortController();
    const cut = () => own.abort(c.signal.reason);
    c.signal.addEventListener('abort', cut, { once: true });
    const { sends } = c.memory;
    try {
      await followStream({
        stream: sseStream(({ lastEventId, signal }) => call(c, (api) => api.turnEvents(turnId, { lastEventId, signal })),
          { idleMs: streamIdleMs }),
        poll: turnPoller((id, o) => call(c, (api) => api.getTurn(id, o)), turnId),
        onEvent: (ev) => {
          if (ev.type === 'snapshot') ev = { ...ev, turn: sends.learn(ev.turn)?.turn };             // (what is known may be newer)
          else if (TURN_TERMINAL.has(ev.type)) sends.learn({ ...ev.data, id: turnId, status: ev.type, ...(e.machine.corrected && { corrected: e.machine.corrected }) });
          if (c.current !== e || own.signal.aborted) return;   // (it has ended: `end`, which does not wait for the stream to close)
          step(c, e, ev.type === 'snapshot' ? ev : { type: ev.type, data: ev.data });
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
    e.follow?.abort();
    if (c.current === e) c.current = null;
    m.told.set(e.turnId, e.submissionId);
    if (t.phase === Phase.VOIDED) {
      if (c.me?.active_turn === e.turnId) c.me = { ...c.me, active_turn: null };
      e.voided = CORRECTABLE_VOID.has(t.error?.code);
      if (!e.voided) m.open.delete(e.turnId);
      emit('turn-void', { ...about(e), error: t.error, began: e.began === true });
      if (e.voided) recheck(c, e);
    } else {
      m.open.delete(e.turnId);
      if (e.seq == null) c.asked.turns += 1;
      if (e.seq == null || e.seq >= c.committedSeq) {
        c.committedSeq = e.seq ?? -1;
        c.dealt = null;
      }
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
      // (that a step does not count yet stands at the end of the answer: read with it, and in the record with it)
      const parts = t.unconfirmed ? [...e.parts, { kind: NARRATION, text: `（${words('turn.unconfirmed')}）` }] : e.parts.slice();
      const elapsed = (at) => sent == null || at == null ? null : at - sent;
      emit('turn-done', { ...about(e), parts, suggestions: c.suggestions.slice(), state: t.state, trade: t.trade,
        corrected: corrected || Boolean(t.corrected), unconfirmed: t.unconfirmed,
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
        await recent(c).catch(async (err) => { if (c.signal.aborted) throw err; c.memory.sends.learn((await patiently(c, (api) => api.getTurn(e.turnId))).data?.turn); });       // (either says it)
      }
    } catch (err) { quiet(c, err); }
  }

  /**
   * Ask the server to drop the turn that is current now. The turn's own end still comes as an event. One that is still being
   * sent is not sent again (`turn-failed` with `stopped`), and dropped if the server takes it after all.
   */
  async function cancel() {
    const c = conn;
    const e = c?.current;
    if (!e) return { requested: false, code: 'no_turn' };
    if (!e.turnId) { c.memory.sends.cancel(e.action); return { requested: true }; }
    const err = await c.memory.sends.refuse(e.turnId);
    if (c.signal.aborted) return { requested: false, code: c.signal.reason.code };
    return err ? { requested: false, code: err.code } : { requested: true };       // voided or committed: `end` says which
  }

  // ───────────────────────────────── moving between zones, consent

  const canTravel = (zoneId) => Boolean(readTravel(conn?.me?.travel)?.destinations.some((d) => d.zoneId === zoneId));

  /** Move to a zone the server offers. Resolves to the new state; not a turn. */
  /** Ask the server where the character is now (`state.zone`). False: it did not say. */
  async function locate() {
    const c = conn;
    return status === Status.READY && Boolean(c?.me) && await refreshMe(c) && conn === c;
  }

  /** `from`: only if they are there still when the server moves them; anywhere else they stay (`zone_changed`). A server of before is not asked that. */
  async function travel(zoneId, { from = null } = {}) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    if (c.current || c.moving) throw new BridgeError('turn_in_progress', { turnId: c.current?.turnId ?? null });
    if (!canTravel(zoneId)) throw new BridgeError('invalid_destination');
    c.moving = true;
    try {
      const revision = c.consentRevision;
      const { data } = await write(c, (api) => api.travel(zoneId, from));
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

  /** The fight with a foe of the scene began (`foe`: its name in the world). Resolves to the id the server gives it; throws an ApiError or a BridgeError. */
  async function hunt(foe) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    const { data } = await write(c, (api) => api.hunt(foe));
    if (typeof data?.hunt?.id !== 'string') throw new BridgeError('no_answer');        // (it began, and which it is was lost on the way: api.js)
    return data.hunt.id;
  }

  /** That foe is beaten. Resolves to what it left, in the server's words (`{ got, left }`, '' for nothing), or null: that was lost
   *  on the way, and the bag was read instead. The bag of `state` has it by then, and so has `bag`, which is that of this very answer
   *  (null: it said none): what is told of it later is told by that one. Asked again it is the same answer, given once. */
  async function huntWon(id) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    const revision = c.consentRevision;
    const { data } = await write(c, (api) => api.huntWon(id));
    if (conn === c && data?.me) takeMe(c, data.me, revision);
    return typeof data?.hunt?.got === 'string' ? { got: oneLine(data.hunt.got), left: oneLine(data.hunt.left), bag: readBag(data.me?.bag) } : null;
  }

  /** One of `play.loop`: `ask(api)` is sent, and the `/me` it brings taken. Each may be asked again, and counts once (api.js). */
  async function onTheRoad(ask) {
    const c = conn;
    if (status !== Status.READY || !c?.me) throw new BridgeError(status === Status.OFFLINE ? 'offline' : 'not_ready', { status });
    const revision = c.consentRevision;
    const { data, headers } = await write(c, ask);
    if (conn === c && data?.me) takeMe(c, data.me, revision);
    return headers;
  }
  async function drink(id) {
    const headers = await onTheRoad((api) => api.drink(id));
    const heals = Number(headers?.get?.('X-Seed-Heals'));
    return Number.isSafeInteger(heals) && heals > 0 ? heals : null;
  }

  const fell = (night) => onTheRoad((api) => api.fell(night));
  const learned = (what) => onTheRoad((api) => api.learned(what));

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
        c.session = c.memory.session = { ...c.session, view: data.view, character_generation: data.character_generation, has_character: true };
        c.api.setView(data.view, data.character_generation);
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
    let asked = true;
    let older = false;                                         // an answer older than what is known here says nothing of now
    try {
      const { data } = await c.writeConsent(() => write(c, (api) => api.setConsent(collect, version)));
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

  /**
   * What another connection of this page to the same server needs to be of this session (the shell's people.js), or null: its CSRF
   * value and view, and where the server lets players see each other. Only while turns can be sent: a player with a character.
   */
  function pass() {
    const s = conn?.session;
    return status === Status.READY && s?.presence && typeof s.csrf === 'string' && typeof s.view === 'string' ? { player: s.player_id, csrf: s.csrf, view: s.view, offer: s.presence } : null;
  }

  return { connect, talk, act, cancel, travel, hunt, huntWon, drink, fell, learned, locate, canTravel, answerConsent, createCharacter, logout, remember, holds, pass, on, close,
    get state() { return snapshot(); } };
}
