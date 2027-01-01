// The other players of the scene (play.presence of the server; off there: nothing of this ever happens). The scene draws
// them, this page alone talks to the server: the scene says where its player is and hears where others are, each under a
// number of this page ('p1', 'p2', …) that means nothing anywhere else. Never the server's code for them, never a name:
// a name is said by this page, over the picture. No DOM.
//
// Where a player is, is only ever a picture: nothing here is sent with a turn, or waits for one.
//
// Seeing and being seen are one switch, of each player in this browser, and it is off until they say yes: the page asks them
// once (shell.js). While the page is not looked at they
// stand where they were for a moment and are then gone; nothing is received meanwhile.

export const SOCKET_PATH = '/play/v1/presence';
export const SOCKET_PROTOCOL = 'seed.presence.1';
const ON = 'seed.shell.people';                    // with the player's id: '1': see others, and be seen; '0': not; nothing: not asked yet
const NAME = 'seed.shell.people.name';             // likewise, '1': whoever stands beside me may read my name
const EVERY_MS = 190;                              // between two places sent: the server speaks five times a second
const AGAIN_MS = [1000, 2000, 5000, 10000, 30000]; // after a connection that ended by itself
const SHUT_MS = 65000;                             // after one that was cut off for saying too much
const BESIDE = 300;                                // centimetres: whose name is written
const MOST = 60;                                   // people held at once, whatever the server says
const LEFT_SHOWN = 8;
const LEFT_MS = 60000;                             // so long after they went somebody can still be blocked
export const [FIGHTS, TALKS, WAVES, SITS] = [3, 4, 5, 6];      // what they do (kit/scene-people.js); a scene never says that they wave
const WAVE_MS = 2000;                              // how long one is seen to wave
export const WAVE_EVERY_MS = 5000;                 // from one wave to the next (the server takes one in four seconds)
const SIT_EVERY_MS = 1000;                         // between two presses that are heeded: the scene has said by then what came of the first
const ANSWER_MS = 4000;                            // so long the server has to say that a block holds
const [ELSEWHERE, UNSEEN, NOT_IN, BAD, FLOODED, VIEW_CHANGED] = [4001, 4002, 4003, 4000, 4008, 4009];
const VIEWS = 32;                                  // parts of a turn a scene says the view in
export const WAYS = ['前方', '左前方', '左邊', '左後方', '後方', '右後方', '右邊', '右前方'];

const whole = (v, most) => Number.isInteger(v) && Math.abs(v) <= most;
/** Five whole numbers: centimetres, 1/256 of a turn, what they do. */
export const isPlace = (p) => Array.isArray(p) && p.length === 5 && p.slice(0, 3).every((v) => whole(v, 1e6)) && whole(p[3], 255) && p[3] >= 0 && whole(p[4], 7) && p[4] >= 0;

/** What the server said, field by field, or null. */
export function readPicture(text) {
  let x;
  try { x = JSON.parse(text); } catch { return null; }
  if (x === null || typeof x !== 'object' || !Number.isInteger(x.t)) return null;
  const list = (v) => (Array.isArray(v) ? v.slice(0, MOST) : []);
  const code = (v) => typeof v === 'string' && v.length > 0 && v.length <= 32;
  return { t: x.t, all: x.all === 1, gone: list(x.g).filter(code),
    moved: list(x.p).filter((e) => Array.isArray(e) && code(e[0]) && isPlace(e.slice(1, 6)) && Number.isSafeInteger(e[6]) && (e.length === 7 || (e.length === 8 && whole(e[7], 255) && e[7] >= 0)))
      .map(([who, a, b, c, turn, act, age, look = null]) => ({ who, place: [a, b, c, turn, act], age: Math.min(5000, Math.max(0, age)), look })),
    ...(x.h !== null && typeof x.h === 'object' ? { hands: Object.entries(x.h).slice(0, MOST).filter(([k, v]) => code(k) && typeof v === 'string').map(([k, v]) => [k, [...v].slice(0, 40).join('')]) } : {}),
    names: Object.entries(x.n !== null && typeof x.n === 'object' ? x.n : {}).slice(0, MOST).filter(([k, v]) => code(k) && typeof v === 'string').map(([k, v]) => [k, [...v.replace(/[\p{C}\p{Zl}\p{Zp}]/gu, '')].slice(0, 40).join('')]) };
}

/** What it says besides: at first whether there is anybody this player blocked, and whether a block holds that was asked for. Null: neither. */
export function readWord(text) {
  let x;
  try { x = JSON.parse(text); } catch { return null; }
  return Number.isInteger(x?.tick) ? { blocked: x.blocked === 1 } : typeof x?.block === 'string' ? { code: x.block, holds: x.ok === 1 } : null;
}

/**
 * `scene`: its code in the list. `tell(message)`: to the scene. `changed()`: who is beside the player, or how many there
 * are, may be another. `update({ pass, here, there, visible, able })` says how things stand: `pass`: { player, csrf, view, offer } of the
 * session (bridge.pass()), or null; `here`: the player walks in the scene; `there`: their character is in the zone they walk in;
 * `able`: the scene can draw others. `unsure()`: it was tried a few times and no connection came: is it offered still?
 * `hand(name)`: what the scene calls what somebody holds, or null.
 */
export function createPeople({ scene, storage = null, tell, changed = () => {}, unsure = () => {}, hand = () => null, socket = (url, protocol) => new WebSocket(url, protocol), base = () => window.location,
  now = () => performance.now(), later = (fn, ms) => setTimeout(fn, ms), forget = (t) => clearTimeout(t), random = Math.random }) {
  const chosen = new Map();                        // key and player → '1' or '0': only what the storage did not take. Else it has the word, for all the pages of this browser
  const key = (what) => `${what}.${is.pass?.player ?? ''}`;
  function kept(what) { if (!is.pass) return null; const mine = chosen.get(key(what)); if (mine !== undefined) return mine; try { return storage?.getItem(key(what)) ?? null; } catch { return null; } }
  function keep(what, on) {
    if (!is.pass) return;
    const value = on ? '1' : '0';
    chosen.delete(key(what));
    try { storage.setItem(key(what), value); } catch { chosen.set(key(what), value); }        // (there is none, or it is blocked or full)
  }
  const isOn = () => kept(ON) === '1';
  const isNamed = () => kept(NAME) === '1';
  let is = { pass: null, here: false, there: true, visible: true, able: false };
  let ws = null;                                   // the connection now, its hello sent or not
  let up = false;
  let passOf = null;                               // the session it was made with, or that was refused
  let refused = false;
  let elsewhere = false;                           // another page of the same player has it: not taken back until this one is looked at anew
  let tries = 0;
  let againT = null;
  let place = null;                                // where the scene says the player is; null: nowhere others can be
  let view = null;                                 // which way the player looks: 1/32 of a turn, 0 along +z, a quarter along +x; null: the scene does not say
  let named = false;                               // whether this connection said that their name may be read
  let sent = null;
  let sentAt = -Infinity;
  let sendT = null;
  let away = false;
  let shared = false;                              // the scene was told to say where the player is
  const people = new Map();                        // the server's code → { who, place, look, name, hand }
  let made = 0;
  let blocked = false;
  const left = new Map();                          // number of this page → { code, look, at }: who went a moment ago
  const asked = new Map();                         // the server's code → { t, done }: to be blocked, not answered yet
  let wavedAt = -Infinity;
  let waveT = null;
  let satAt = -Infinity;

  const offered = () => is.able && Boolean(is.pass?.offer?.scenes.includes(scene));
  const wanted = () => isOn() && offered() && is.here && !refused && !elsewhere;

  function say(value) { if (up && ws) ws.send(JSON.stringify(value)); }
  function clear() {
    if (!people.size) return;
    for (const code of [...people.keys()]) goes(code);
    tell({ type: 'people', all: true, here: [], gone: [] });
    changed();
  }
  function goes(code) {
    const { who, look } = people.get(code);
    people.delete(code);
    left.set(who, { code, look, at: now() });
    if (left.size > MOST) left.delete(left.keys().next().value);
    return who;
  }
  /** Whoever is asked anew where the player is, says it anew: where they were before is nobody's any more. */
  function share(next) { if (shared !== next) { shared = next; place = null; tell({ type: 'share', on: next }); } }
  function answer(code, holds) {
    const it = asked.get(code);
    if (!it) return;
    if (holds !== null) asked.delete(code);        // (an answer that comes after all still says how it is)
    forget(it.t);
    if (holds) {
      blocked = true;
      if (people.has(code)) { tell({ type: 'people', all: false, here: [], gone: [goes(code)] }); changed(); }
      for (const [who, p] of left) if (p.code === code) left.delete(who);
    }
    if (it.done) it.done(holds);
    it.done = null;
  }
  function drop() {
    const old = ws;
    ws = null; up = false; sent = null;
    forget(sendT); sendT = null;
    left.clear();                                  // (their codes are of that connection)
    if (old) { old.onopen = old.onmessage = old.onclose = null; try { old.close(1000); } catch { /* it is closed */ } }
    clear();
    left.clear();
    for (const code of [...asked.keys()]) answer(code, null);
    asked.clear();
  }

  /** What is said of the player now: where the scene has them, and that they wave. */
  const free = () => place !== null && (place[4] < FIGHTS || place[4] === SITS);
  const said = () => (place === null || !is.there ? null : free() && now() < wavedAt + WAVE_MS ? [...place.slice(0, 4), WAVES] : place);
  const mayWave = () => up && !away && said() !== null && free() && now() >= wavedAt + WAVE_EVERY_MS;
  const sits = () => place !== null && place[4] === SITS;
  const maySit = () => shared && !away && free();
  function send() {
    if (!up || away || sendT !== null) return;
    const at = said();
    if (at === null) { if (sent !== null) { sent = null; say(0); clear(); } return; }
    if (sent !== null && at.every((v, i) => v === sent[i])) return;
    const wait = sentAt + EVERY_MS - now();
    if (wait > 0) { sendT = later(() => { sendT = null; send(); }, wait); return; }
    sent = at; sentAt = now();
    say(at);
  }

  function open() {
    const { protocol, host } = base();
    passOf = is.pass;
    named = isNamed();
    let mine;
    // (Safari before 15.5 does not take a socket of our own site for 'self' in the page's policy, and may say so by throwing)
    try { mine = ws = socket(`${protocol === 'https:' ? 'wss:' : 'ws:'}//${host}${SOCKET_PATH}`, SOCKET_PROTOCOL); } catch { refused = true; return; }
    mine.onopen = () => {
      up = true; away = false;
      say({ scene, csrf: passOf.csrf, view: passOf.view, name: named });
      if (!is.visible) { away = true; say(1); return; }
      send();
      changed();
    };
    mine.onmessage = ({ data }) => { if (typeof data === 'string') picture(data); };
    mine.onclose = ({ code }) => {
      if (ws !== mine) return;
      const never = !up;
      drop();
      changed();
      if (code === UNSEEN) { settle(); return; }                // (nobody looks at this page: made again once somebody does, `settle`)
      if (code === ELSEWHERE) { elsewhere = true; changed(); return; }
      if ([NOT_IN, VIEW_CHANGED, BAD].includes(code)) { refused = true; return; }        // (until the session is another one: `update`)
      const wait = code === FLOODED ? SHUT_MS : AGAIN_MS[Math.min(tries, AGAIN_MS.length - 1)] * (0.7 + 0.6 * random());       // (not all of them at once, when the server is back)
      tries += 1;
      if (never && tries >= 3) unsure();
      againT = later(() => { againT = null; settle(); }, wait);
    };
  }

  const handsOf = (some) => (some.length ? { hands: Object.fromEntries(some.map((p) => [p.who, p.hand])) } : {});
  function picture(text) {
    const word = readWord(text);
    if (word) { if (word.code !== undefined) answer(word.code, word.holds); else if (word.blocked) blocked = true; return; }
    const said = readPicture(text);
    if (!said || away) return;
    tries = 0;
    if (said.all) for (const code of [...people.keys()]) goes(code);
    const gone = said.gone.filter((code) => people.has(code)).map(goes);
    const here = [];
    for (const { who: code, place: at, age, look } of said.moved) {
      let p = people.get(code);
      if (!p) { if (look === null || people.size >= MOST) continue; people.set(code, p = { who: `p${made += 1}`, look: look % 8, name: null, hand: null }); }
      p.place = at;
      here.push([p.who, ...at, age, p.look]);
    }
    for (const [code, name] of said.names) { const p = people.get(code); if (p && name) p.name = name; }
    const held = [];
    for (const [code, name] of said.hands ?? []) { const p = people.get(code); if (p) { p.hand = hand(name); held.push(p); } }
    if (said.all || here.length || gone.length || held.length) tell({ type: 'people', all: said.all, here, gone, ...handsOf(held) });
    changed();
  }

  /** Make things as they should be, as often as anything may have changed. */
  function settle() {
    if (ws && named !== isNamed()) drop();         // (it was said here or on another page)
    share(wanted());
    if (!wanted()) { forget(againT); againT = null; if (ws) drop(); return; }
    if (ws === null) { if (againT === null && is.visible) open(); return; }
    if (!up) return;
    if (is.visible === away) {
      away = !is.visible;
      if (away) { forget(sendT); sendT = null; say(1); clear(); } else { sent = null; send(); }
    }
  }

  /** Where somebody is, for whoever looks at the picture: one of WAYS, or null: the scene does not say which way that is. */
  function way(p) {
    if (view === null || place === null) return null;
    const turn = Math.atan2(p.place[0] - place[0], p.place[2] - place[2]) - view / VIEWS * Math.PI * 2;
    return WAYS[((Math.round(turn / (Math.PI / 4)) % 8) + 8) % 8];
  }
  const far = (p) => (place === null ? Infinity : Math.hypot(p.place[0] - place[0], p.place[1] - place[1], p.place[2] - place[2]));
  return {
    update(next) {
      const before = is;
      is = { ...is, ...next };
      const other = (a, b) => a?.csrf !== b?.csrf || a?.view !== b?.view;
      if (is.pass?.player !== before.pass?.player) blocked = false;
      if (other(is.pass, before.pass)) { refused = false; elsewhere = false; tries = 0; forget(againT); againT = null; }
      if (is.visible && !before.visible) elsewhere = false;
      if (ws && other(is.pass, passOf)) drop();
      settle();
      send();
    },
    /** From the scene: where its player is ([x, y, z, turn, act] in whole numbers), or null, and which way they look. That they wave is not the scene's to say. */
    me(at, looks = null) {
      if (!shared) return;
      view = looks;
      const stood = () => [mayWave(), maySit(), sits()].join();
      const before = stood();
      place = at === null || at[4] < WAVES || at[4] === SITS ? at : [...at.slice(0, 4), 0];
      send();
      if (before !== stood()) changed();
    },
    /** The player waves, once, where that can be seen: false when it cannot be now. */
    wave() {
      if (!mayWave()) return false;
      wavedAt = now();
      tell({ type: 'wave' });
      send();
      waveT = later(() => { send(); waveT = later(changed, WAVE_EVERY_MS - WAVE_MS); }, WAVE_MS);
      changed();
      return true;
    },
    get mayWave() { return mayWave(); },
    /** The player sits down, or gets up again. The scene does it, where one can, and says so in `me`: false when it is not even asked. */
    sit() {
      if (!maySit() || now() < satAt + SIT_EVERY_MS) return false;
      satAt = now();
      tell({ type: 'sit', on: !sits() });
      return true;
    },
    get maySit() { return maySit(); },
    get sits() { return sits(); },
    /** A new page of the scene knows nobody and says nothing yet. */
    renewed() {
      place = null;
      if (shared) { tell({ type: 'share', on: true }); if (people.size) tell({ type: 'people', all: true, here: [...people.values()].map((p) => [p.who, ...p.place, 0, p.look]), gone: [], ...handsOf([...people.values()].filter((p) => p.hand !== null)) }); }
      send();
    },
    get offered() { return offered(); },
    /** Whether they have said if they want it: until then it is off, and the page asks. */
    get asked() { return kept(ON) !== null; },
    get on() { return isOn(); },
    set on(next) { keep(ON, next); elsewhere = false; settle(); changed(); },
    /** Whether the server hears and tells: with nobody around it can be either. */
    get up() { return up; },
    /** Whether a name can be read here at all, and whether mine may be. */
    get names() { return offered() && is.pass.offer.names; },
    get named() { return isNamed(); },
    set named(next) { keep(NAME, next); settle(); },
    /** Another page of this browser changed what is kept (`key` null: all of it): what holds here is that. */
    stored(changedKey) {
      if (changedKey !== null && ![ON, NAME].some((what) => key(what) === changedKey)) return;
      if (changedKey === null) chosen.clear(); else chosen.delete(changedKey);
      settle();
      changed();
    },
    get elsewhere() { return isOn() && elsewhere; },
    get count() { return people.size; },
    /** Everybody the scene is told of, the nearest first: { who, look, name, metres, way }; `name`: of who stands beside alone. Then who went less than a minute ago, the last one first: `metres` null. */
    list: () => [...[...people.values()].map((p) => ({ who: p.who, look: p.look, name: far(p) <= BESIDE ? p.name : null, metres: far(p) / 100, way: way(p) })).sort((a, b) => a.metres - b.metres),
      ...[...left].filter(([, p]) => now() - p.at < LEFT_MS).reverse().slice(0, LEFT_SHOWN).map(([who, { look }]) => ({ who, look, name: null, metres: null, way: null }))],
    /** The name of whoever stands beside the player, or null. */
    get beside() {
      const near = [...people.values()].filter((p) => p.name !== null && far(p) <= BESIDE).sort((a, b) => far(a) - far(b));
      return near[0]?.name ?? null;
    },
    /** The network, or the server, is there again: no need to wait out the rest. */
    hurry() { if (againT === null) return; forget(againT); tries = 0; againT = later(() => { againT = null; settle(); }, AGAIN_MS[0] * (0.7 + 0.6 * random())); },
    /** They and the player see each other no more. `done(true)` once the server says so; false: it does not hold; null: nobody knows, the connection went or says nothing. */
    block(who, done) {
      const code = [...people].find(([, p]) => p.who === who)?.[0] ?? left.get(who)?.code;
      if (code === undefined || !up) { done(false); return; }
      if (asked.get(code)?.done) return;
      asked.set(code, { done, t: later(() => answer(code, null), ANSWER_MS) });
      say({ block: code });
    },
    /** Whether the player blocked anybody, now or before, and taking all of it back. */
    get blocked() { return blocked; },
    unblock() { if (!up) return false; say({ unblock: true }); blocked = false; return true; },
    dispose() { forget(againT); forget(waveT); drop(); is = { ...is, here: false }; },
  };
}
