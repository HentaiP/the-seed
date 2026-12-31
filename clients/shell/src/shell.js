// The page around a scene. Who is signed in, what is said, every word of the server, the voice and the notices are here;
// the scene is somebody else's program in a frame of another origin (scene-frame.js) and is told codes and switches. It has
// the whole window; what is ours lies over it, and is all there is as long as it is open (keyboard.js).
//
//   the door   before the scene, while it loads: sign in, or look around first (door.js)
//   walking    the scene, a menu button, and a button beside whoever the player stands with
//   a talk     over the lower part of the picture (talk.js)

import { LOGIN_PATH } from '../../web/src/api.js';
import { applyI18n } from '../../web/src/dom.js';
import { t, tradeText } from '../../web/src/strings.js';
import { together } from '../../web/src/util.js';
import { GENERAL } from '../../bridge3d/src/conversations.js';
import { describeError, describeHere } from '../../bridge3d/src/messages.js';
import { createConsent } from './consent.js';
import { createBack, createLife } from './back.js';
import { OWN, controls, keys as caps, sentence } from './controls.js';
import { PUT_AWAY, describeDelivery } from './delivery.js';
import { STEPS, createDoor } from './door.js';
import { createHud, kindOf } from './hud.js';
import { createLoot, readLoot, enoughText } from './loot.js';
import { FALLS } from './marks.js';
import { createHunts } from './hunts.js';
import { GREETED, createLoop } from './loop.js';
import { createKeyboard } from './keyboard.js';
import { createLessons } from './lessons.js';
import { createLook } from './look.js';
import { createPeople } from './people.js';
import { createPlayer } from './player.js';
import { slug } from './protocol.js';
import { readQuote } from './quote.js';
import { createSceneFrame } from './scene-frame.js';
import { readScene, scenesByZone } from './scenes.js';
import { createSignIn, whyNot } from './sign-in.js';
import { createSpeech } from './speech.js';
import { createTalk } from './talk.js';
import { createWalk } from './walk.js';
import { button, calm, el, icon, orb, outside, p, pieces, row, safeEdges, watchViewport, win } from './view.js';

const TEXT_CLIENT = '/';
const GOES_MS = 140;                    // how long the picture of a window that was closed is there (window.css, `goes`)
const TOAST_MS = [3200, 90, 12000];     // how long a word of ours stays: at least, more per character, at most
const ARRIVE_MS = [4200, 3000];         // where one is: fading in and out, or only there
const LEAVE_MS = 500;                   // of the door, going
const LEFT_MS = 1000;                   // for so long after the player left a talk the scene opens none: the menu is there to be pressed
const ASK_MS = 20000;                   // and one that a second press is waited for after
const TOLD_MS = 1200;                   // between saying what is kept, and going
const ONLINE_MS = 2000;                 // after the network is back: a second look, for the first may have been too early
const ALOUD_MS = 10000;                 // how long what was read out stays to be found
const NOTICES = 10;                     // announcements kept to be read again
const STALL_MS = 45000;                 // a scene that has said hello and gets no further
const FIGHT_MS = 30000;                 // a fight whose end nobody says (they ran away) is taken to be over so long after the last one began
const LIST_MS = 60000;                 // how often an open page looks whether its scene was closed
const TROUBLE = {
  unread: '場景清單載入失敗。',
  unknown: '找不到場景。',
  closed: '3D 場景暫停開放。',
  unreviewed: '場景未開放。',
  bad_list: '無法開啟場景，請通知營運者。',
  same_site: '安全檢查失敗，請通知營運者。',
  slow: '場景未回應。',
  failed: '場景載入失敗，請稍後重試。',
  dark: '畫面中斷。',
  lost: '場景未連線。重試會回到起點。',
  newer: '場景已更新。',
  version: '場景版本不符。',
  flood: '場景異常，已關閉。',
  grab: '場景已關閉。草稿未送出。',
};
const AGAIN = new Set(['slow', 'lost', 'failed', 'dark']);
const WAIT = new Set(['slow', 'lost']);
/** From where on the words cover the picture, a share of its height: one number for each layout, so that it says nothing about what is written. */
const CLEAR = { desk: 0.72, phone: 0.54, side: 0.44, keys: 0.62, squat: 0.3 };
const CLEAR_LOOK = { ...CLEAR, desk: 0.62, phone: 0.48, side: 0.36 };        // (with a look: a window has an edge, where the words of before had a dark that begins softly)
const RELOAD = new Set(['unread', 'closed']);
const KNOWN_MS = 3000;                   // so long the scene waits for who is here, when a place is kept that may be theirs
const AHEAD = 8;                         // foes beaten before the player's character is there: more than that nobody beats meanwhile
const SWAP = 'seed.shell.swap';          // '1': left and right are the other way round (a scene for two thumbs says it, and is given it)
const MUTED = 'seed.shell.muted';        // '1': the player wants to hear nothing
const DEALT = 'seed.shell.dealt';        // the turn of which it was said last what changed hands: its number, and nothing of what it was
const GUIDE = 'seed.shell.guide';        // '0': the player does not want to be shown where to go next
const FINGER = '(hover: none) and (pointer: coarse)';
const UNDER = ['btn-menu', 'btn-sit', 'btn-wave', 'lesson', 'cue', 'talk'];           // what a window lies over (the scene: keyboard.js)

/** Put the scene the address asks for on the page. Returns `{ dispose }`, and for tests what it is made of. */
export function startShell(list, { unread = false, readList = null, page = window.location.href, now = () => performance.now(), player: playerOptions = {}, talk: talkOptions = {}, frame: frameOptions = {}, signIn: signInOptions = {}, walk: walkOptions = {}, hunts: huntOptions = {}, loop: loopOptions = {}, people: peopleOptions = {}, look: lookOptions = {}, speech = null, freshMs = 500, leaveMs = LEAVE_MS, leftMs = LEFT_MS, stallMs = STALL_MS,
  touch = () => window.matchMedia?.(FINGER).matches === true } = {}) {
  const $ = (id) => document.getElementById(id);
  const over = new AbortController();
  const { signal } = over;
  const { body } = document;
  applyI18n(document, t);

  const url = new URL(page);
  // A sign-in in this page's own place that came to nothing ends here as well: why is said once, and is no part of the
  // address, which the server knows letter by letter (return_paths)
  const failed = url.searchParams.get('login_error');
  if (failed !== null) {
    const kept = url.search.replace(/^\?/, '').split('&').filter((part) => {
      let key = part.split('=', 1)[0];
      try { key = decodeURIComponent(key.replace(/\+/g, ' ')); } catch { /* as written */ }
      return key !== 'login_error';
    }).join('&');
    url.search = kept ? `?${kept}` : '';
    try { window.history.replaceState(window.history.state, '', url.pathname + url.search + url.hash); } catch { /* it stays to be seen */ }
  }
  let scene = null;
  let bad = unread ? 'unread' : null;
  if (!bad) try { scene = readScene(list, url.searchParams.get('scene'), page); } catch (err) {
    bad = TROUBLE[err.code] ? err.code : 'bad_list';
    if (!['unknown', 'closed'].includes(err.code)) console.error('[shell]', err);
  }
  if (bad) {
    const door = createDoor({ root: $('door'), scene: null, player: {}, textClient: TEXT_CLIENT, reload: () => window.location.reload() });
    body.dataset.state = 'door';
    door.show({ view: 'trouble', code: bad, text: TROUBLE[bad], again: RELOAD.has(bad) });
    return { dispose() { over.abort(); } };
  }
  document.title = `${scene.title} · The Seed`;
  // Of a scene of several zones the address may say in which one begins; else it is where the character is, when that is one of them
  let begun = scene.areas.size < 2 || scene.areas.has(url.searchParams.get('area'));
  if (scene.areas.has(url.searchParams.get('area'))) scene.area = scene.areas.get(url.searchParams.get('area'));
  // Where they were when this page was there last: the scene is loaded once it is known who is here, so that nobody's place is given to somebody else
  const stood = createBack({ storage: safeStorage('sessionStorage'), key: `seed.shell.back.${scene.id}` });
  const health = createLife({ storage: safeStorage('sessionStorage'), history: window.history, hidden: () => document.visibilityState === 'hidden', key: `seed.shell.life.${scene.id}` });
  const waitForPlayer = stood.any || health.any;
  let lifeTo = null, frameNumber = 0;
  let backTo = null;                                          // what the scene was given of it
  /** What the server has this page as (return_paths): one address for each scene. */
  const home = url.pathname + (scene.areas.has(null) ? url.search : `?scene=${encodeURIComponent(scene.id)}`);

  const codeOf = new Map([...scene.npcs].map(([code, npc]) => [npc.name, code]));
  const nameOf = (code) => scene.npcs.get(code).name;
  const voice = speech ?? createSpeech({ storage: safeStorage() });
  let place = 'door';                                         // 'door' or 'walk' (a talk is over the walk)
  let wrong = null;                                           // a code of TROUBLE
  let kept = false;                                           // of 'dark': loaded again, the scene has the player where they are ('fight': and what they fought begins anew)
  let view = null;                                            // how much of the window is seen (view.js)
  let near = null;                                            // the character the player stands with
  const spots = new Map();                                    // where the scene says that they are: code → code, both of our list
  let settingsShown = false;
  let busy = false;                                           // the scene says that nobody can be talked to
  const fights = new Map();                                   // whom they fight in the scene: code → how many, until it is over (`peace`)
  let fightT = null;
  let loaded = null;                                          // of the scene, 0…1
  let carries = false;                                        // the scene says the player has something there that goes with the page
  let known = null;                                           // the server's state
  let newer = null;                                           // a newer version of the scene: { src, told }. The server goes by that one's list: the codes of this one may stand for other spots in it, and are not sent any more

  // Whoever is at the page. All that is of them, what they wrote, read, opened or wanted, is in `me` and in the three made
  // with it, and is written into the elements OF_ONE and nowhere else. Does the server not say any more that it is them,
  // it all ends at once (`change`): others are made, and the elements are put back as they came with the page. So nothing
  // has to be thought of one by one, and what still arrives for the one before writes into nothing that is seen.
  const OF_ONE = ['talk', 'log', 'menu', 'going', 'door', 'toast', 'consent-dialog'];
  const clean = OF_ONE.map((id) => [id, $(id).cloneNode(true)]);
  let me, talk, door, consent, hunts, loop;
  const learned = new Set();                                  // what this scene said that was learned here
  let aside = null;                                           // of the player who was here: given back when the server says that it is them

  // ───────────────────────────────── a word at the top, one after another, gone when it is pressed

  const notices = [];                                         // the last announcements
  // A window of ours has buttons, and on a phone it has the whole screen: nothing is said over it. What comes meanwhile waits,
  // and what was being said is said again, from its beginning, once the window is closed.
  // In a step over the scene only what the player has to know of their own press (`now`, `ask`) does not wait.
  const may = (one) => !paperOpen() && !menuOpen() && !consent?.open && (one.pressed || !(door?.open && place !== 'door'));
  /** Say it. What it gives takes it away again, once it is no longer so: true, when nobody had seen it. `shown()`: it is there to be read now. */
  function toast(text, kind = null, shown = null) {
    const mine = me;
    const { waiting } = mine;
    if (kind === 'notice' || kind === 'before') {
      notices.push(text);
      notices.splice(0, notices.length - NOTICES);
      if (kind === 'before') return () => {};                 // given out before this page was opened: there to be read
      const more = waiting.find((x) => x.notices > 0);
      if (more) { more.notices += 1; more.text = `${more.notices} 則新公告`; return () => {}; }
    }
    const one = { text, shown, seen: false, notices: kind === 'notice' ? 1 : 0, urgent: ['urgent', 'now', 'ask'].includes(kind), pressed: kind === 'now' || kind === 'ask', asks: kind === 'ask' };
    const gone = () => { if (mine !== me) return; if (mine.telling === one) sayNext(); else if (waiting.includes(one)) waiting.splice(waiting.indexOf(one), 1); return !one.seen; };
    if (kind === 'now' || kind === 'ask') { if (mine.telling) waiting.unshift(mine.telling); waiting.unshift(one); sayNext(); return gone; }
    if (one.urgent) waiting.splice(waiting.findLastIndex((x) => x.urgent) + 1, 0, one); else waiting.push(one);
    if (mine.telling === null) sayNext(); else if (one.urgent && !mine.telling.urgent) { waiting.splice(waiting.indexOf(one) + 1, 0, mine.telling); sayNext(); }
    return gone;
  }
  /** To be read out: what comes over the scene by itself. One after another; none takes the place of the one before while that is being read. */
  function aloud(text) {
    const one = p(text);
    $('aloud').append(one);
    setTimeout(() => one.remove(), ALOUD_MS);
  }
  function sayNext() {
    clearTimeout(me.toastT);
    me.toastT = null;
    const telling = me.telling = me.waiting.length && may(me.waiting[0]) ? me.waiting.shift() : null;
    $('toast').hidden = telling === null;
    $('toast').textContent = telling?.text ?? '';
    if (telling === null) return;
    telling.seen = true;
    telling.shown?.();
    aloud(telling.text);
    const [least, each, most] = TOAST_MS;
    me.toastT = setTimeout(sayNext, telling.asks ? ASK_MS : Math.min(most, least + each * [...telling.text].length));
  }
  /** A window came or went. (One goes and another comes in its place, all in one press: nothing is said between them.) */
  function sayLater() {
    if (me.telling !== null) { if (!may(me.telling)) { me.waiting.unshift(me.telling); sayNext(); } } else if (me.waiting.length && may(me.waiting[0]) && me.toastT === null) me.toastT = setTimeout(sayNext, GOES_MS);
  }

  // ───────────────────────────────── who plays

  const player = createPlayer({ zone: () => scene.zone, along: () => walk.along, returnTo: scene.signInHere ? home : null,
    zones: [...scene.areas.values()].map(({ zone }) => zone),
    names: new Map([...scene.areas.values()].flatMap(({ zone, npcs }) => npcs.map((code) => [nameOf(code), zone]))),
    store: safeStorage('sessionStorage'), storeKey: `seed.shell.kept.${scene.id}`, toast, ...playerOptions,
    turn(type, e, who) { if (type === 'identity') change(e, who); else { talk.turn(type, e, who); paperAgain(); } },
    back(names) { giveBack(); paperAgain(); if (names.length && place === 'walk' && talk.name === null) toast(`與${names[0]}的對話有草稿。`); } });
  const { bridge, book } = player;
  /** What the world has the windows over its scene look like, where it has one: as long as its scene is here (look.js). */
  const look = createLook({ id: scene.appearance, $, changed: () => { if (signal.aborted) return; if (menuOpen()) closeMenu(); if (paperOpen() && !me.paperPlain) closePaper(); draw(); }, ...lookOptions });
  const walk = createWalk({ scene, bridge, signal, may: () => place === 'walk' && !wrong && !front(), came() { near = null; loop?.crossed(); draw(); }, shut() { toast('還不能跟這裡的人說話。'); draw(); }, fights() { toast('戰鬥還沒結束。走回去打完，或逃跑。'); draw(); }, over: () => { if (known) told(known); }, first: () => hunts?.early === true, ...walkOptions });
  /** Their character is where they walk: what the server says of foes is of there. */
  const atHome = () => bridge.state.zone?.id === scene.zone;
  /** Whether the scene may name them now: somebody of the area the player is in. */
  const isHere = (code) => code !== null && !walk.closed && scene.area.npcs.includes(code);
  const back = (to) => `${LOGIN_PATH}?return_to=${encodeURIComponent(to)}`;
  /** This page is about to go, and what the player has in the scene with it: that is said once, and the next press goes. */
  function leaving(line = null) {
    if (!carries || me.warned) return true;
    me.warned = true;
    const text = '離頁會重置本層進度。再按一次離開。';
    if (menuOpen() || paperOpen()) note(text, line); else toast(text, 'ask');
    return false;
  }
  window.addEventListener('beforeunload', (e) => { if (carries && !me.warned) { me.warned = true; e.preventDefault(); } }, { signal });          // (a tab closed or loaded again: in the browser's words)
  function leaveHere() {
    const kept = leaving() && player.keep();
    if (kept !== 'words') return kept;
    toast('草稿暫存 30 分鐘。', 'now');
    return TOLD_MS;
  }
  const signing = createSignIn({ signal, leave: leaveHere, again: () => ['login', 'not_member'].includes(player.need) && Boolean(player.keep()), stays: () => player.stays(), back: () => { bridge.connect(); },
    url: () => (scene.signInHere ? back(new URL('signed-in.html', url).pathname) : LOGIN_PATH),
    urlHere: () => (scene.signInHere ? back(home) : null), ...signInOptions });
  function signIn() { me.going = true; me.wants = false; closeMenu(); player.save(); signing.press(); draw(); }        // (a phone may take this page away while the other window is in front)
  function reloadPage() { if (player.keep()) { me.warned = true; window.location.reload(); } }        // (what goes with it is said beside the button)

  // ───────────────────────────────── the scene

  // While something of ours is open, nothing the scene says opens or closes anything: whom the player stands with, and
  // that the scene is busy, is known, and shown when they are back in it.
  function heard(m, answer) {
    if (m.type === 'hunt' || m.type === 'beaten') fought(m);
    if (m.type === 'progress') { if (m.done !== loaded) { loaded = m.done; if (wrong === 'slow' || wrong === 'failed') wrong = null; stalled(); draw(); } door.loading(); come(); return; }
    if (m.type === 'dark') { if (m.on && (wrong === null || WAIT.has(wrong))) { wrong = 'dark'; kept = m.kept; } else if (!m.on && wrong === 'dark') { wrong = null; stalled(); } draw(); come(); return; }
    if (m.type === 'failed') { if (wrong === null && (!link.supports('progress') || !ready())) { wrong = 'failed'; stalled(); draw(); } return; }       // (one that says nothing of its progress is taken for ready until it says this)
    if (m.type === 'carries') { carries = m.on; return; }
    if (m.type === 'swapped') { if (m.on !== swapped) { swapped = m.on; leave(SWAP, m.on); lessons.draw(); drawHud(); } return; }
    if (m.type === 'area') { walk.hears(m.at); return; }
    if (m.type === 'life') {
      if (place === 'walk' && !wrong && known?.fight?.life == null) health.hears(m, sure, loop.rest?.night, link.supports('loop'));
      return;
    }
    if (m.type === 'back') { if (place === 'walk') stood.hears(m.at, scene.zone, sure); return; }
    if (m.type === 'near') { near = m.npc; drawCue(); drawLesson(); drawHud(); return; }
    if (m.type === 'at') { if (scene.npcs.get(m.npc).spots.has(m.spot)) spots.set(m.npc, m.spot); else spots.delete(m.npc); return; }
    if (m.type === 'me') { people.me(m.at, m.view); drawBeside(); return; }
    if (m.type === 'did') { if (place === 'walk' && link.supports('steps')) lessons.did(m.what); return; }
    if (m.type === 'settingsShown' && link.supports('settings')) { if (m.on || !awaitingOpen) clearSettingsReply(); settingsShown = m.on; drawLesson(); return; }
    if (m.type === 'busy') { busy = m.on; if (!busy) peace(); tellPresent(); drawCue(); drawLesson(); return; }
    if (m.type === 'hunt' || m.type === 'beaten') {
      const name = place === 'walk' && scene.area.foes.get(m.foe);
      if (name && !walk.along && atHome()) hunts[m.type === 'hunt' ? 'began' : 'beaten'](name);
      else if (name && m.type === 'beaten' && walk.along && beatenAhead.length < AHEAD) beatenAhead.push([scene.zone, name]);
      return;
    }
    if (m.type === 'drank') {
      const frame = frameNumber, who = sure;
      const current = () => frame === frameNumber && place === 'walk' && who === sure && !wrong && known?.fight?.life == null;
      loop.drank((ok, provisional) => {
        if (provisional && current()) health.waitForDrink(who);
        answer({ type: 'drunk', n: m.n, ok });
      }, (heals, provisional) => {
        if (current()) health.drank(who, heals, provisional);
        else if (frame === frameNumber) health.cancelDrink();
      });
      return;
    }
    if (m.type === 'fell') {
      peace(); drawLesson(); drawHud(); loop.fell();
      if (place === 'walk' && !wrong && known?.fight?.life == null && link.supports('loop')) health.fell(sure);
      return;
    }
    if (m.type === 'learned') { loop.learned(m.what); return; }
    if (keys.holder !== 'scene') { if (m.type === 'meet' && !m.held) talk.release(); return; }
    if (m.type === 'out') { $('btn-menu').focus(); return; }
    if (m.type === 'wave') { wave(); return; }
    if (m.type === 'sit') { sit(); return; }
    if (m.type === 'meet' && !busy && isHere(m.npc) && now() - leftAt >= leftMs) meet(nameOf(m.npc), m.held);
  }
  /** Beaten where the player walks already, while their character is still on its way there (an answer is waited for first): asked for once it is there, and forgotten when it goes elsewhere. */
  let beatenAhead = [];
  function catchUp() {
    if (!beatenAhead.length || walk.along) return;
    const these = beatenAhead;
    beatenAhead = [];
    if (atHome()) for (const [zone, name] of these) if (zone === scene.zone) hunts.beaten(name);
  }
  /** Nobody is taught to talk in the middle of a fight. It is over when all of them are beaten, when the scene is not busy any more, or the player went down. */
  function fought({ type, foe }) {
    const more = (fights.get(foe) ?? 0) + (type === 'hunt' ? 1 : -1);
    if (more > 0) fights.set(foe, more); else fights.delete(foe);
    if (type === 'hunt') { clearTimeout(fightT); fightT = setTimeout(() => { if (signal.aborted) return; peace(); drawLesson(); drawHud(); }, FIGHT_MS); }
    drawLesson();
    drawHud();
  }
  function peace() { clearTimeout(fightT); fights.clear(); }
  // A scene that asks for a talk again and again would leave the player no way out but to close the tab. (It is not taken for a bad
  // one: a player who goes quickly from one character to the next looks the same from here.)
  let leftAt = -Infinity;
  function meet(name, held = false) { if (place === 'walk' && !front()) { talk.show(name, { held }); if (link.supports('steps')) lessons.did('talk'); draw(); } }
  // Who the server said is here: null: nobody, or nobody with a character (they may load the scene, and nothing is kept of them); undefined: it has not said, or does not any more. Not bridge.remember(): that is of whoever was here last, before anybody asked
  let sure;
  function ask({ status }) {
    if (['ready', 'consent'].includes(status)) {
      const who = bridge.remember();
      sure = who?.character_generation ? `${who.player}:${who.character_generation}` : who?.player;
    } else if (['login', 'not_member', 'no_character'].includes(status)) sure = null;
  }
  /** The place that was kept, when it is theirs. At the door also only where their character is: one who walks has walked there. */
  const theirs = () => (place === 'door' && known?.zone && known.zone.id !== scene.zone ? null : stood.of(scene.zone, sure));
  const lifeOf = () => typeof sure === 'string' ? known?.fight?.life ?? health.of(sure) : null;
  let settingsPending = false;
  let settingsReply = null; // Do not announce a lesson between menu dismissal and the scene showing its panel.
  let awaitingOpen = false; // A late close or initial state does not acknowledge a new request.
  function clearSettingsReply() { clearTimeout(settingsReply); settingsReply = null; awaitingOpen = false; }
  function waitForSettings(opening = false) {
    clearSettingsReply();
    awaitingOpen = opening;
    settingsReply = setTimeout(() => { clearSettingsReply(); drawLesson(); }, 1500);
  }
  const link = createSceneFrame({ into: $('scene-place'), scene, heard, reducedMotion: calm(), back: () => (backTo = theirs()), later: waitForPlayer,
    life: () => (lifeTo = health.begin(lifeOf(), sure, known?.loop?.rest?.night)),
    ready() {
      frameNumber += 1;
      loaded = null;
      health.cancelDrink();
      clearSettingsReply();
      settingsShown = settingsPending = false;
      if (link.supports('settings') && link.supports('steps')) waitForSettings();
      wrong = null; near = null; spots.clear(); busy = false; peace(); carries = false; people.renewed(); draw(); come(); stalled(); refreshMenu(); if (!front()) keys.settle(); },
    trouble(code) { clearSettingsReply(); settingsShown = settingsPending = false; wrong = code; if (!AGAIN.has(code)) { look.off(); near = null; carries = false; talk.close(); closeMenu(); closePaper(); } draw(); },
    ...frameOptions });
  /** The player wants it loaded again. Who was in it waits at the door, and is in as soon as it is there; a talk stays open meanwhile. */
  function again() {
    if (newer) { reloadPage(); return; }
    wrong = loaded = near = null;
    if (place === 'walk') { place = 'door'; me.wants = true; }
    link.reload();
    draw();
  }
  /** What a press does then: it is not the same for every scene, nor everywhere in one. */
  const darkText = () => `${TROUBLE.dark}${place === 'door' ? '' : kept && !newer ? (kept === 'fight' ? '重新載入後，戰鬥要重打。' : '重新載入後回到原地。') : `重新載入後回到起點${carries ? '，本層進度可能重置' : ''}。`}`;
  /** From now on: does the scene get no further for a while, there is a way out. */
  let stallT = null;
  function stalled() {
    clearTimeout(stallT);
    if (wrong || ready()) return;
    if (!link.connected) { link.waitForReady(); return; }
    stallT = setTimeout(() => { if (document.visibilityState !== 'visible') { stalled(); return; } if (link.connected && !wrong && !ready()) { wrong = 'slow'; draw(); } }, stallMs);
  }
  const ready = () => link.connected && (!link.supports('progress') || loaded === 1);
  /** Somebody else is here, or a new character: the scene of the one before goes, with what they did and carried in it. */
  function newScene() {
    beatenAhead = [];
    near = null; spots.clear(); busy = false; peace(); loaded = null; carries = false; place = 'door';
    learned.clear();
    arrived();
    started = true;
    link.renew();
    keys.renewed();
    draw();
  }

  // ───────────────────────────────── other players (people.js; only where the server offers it and the scene can show them)

  /** What the scene calls what somebody holds ("": nothing), or null. */
  const codeHeld = (name) => (name === '' ? 'none' : scene.wields.get(name) ?? null);
  const people = createPeople({ scene: scene.id, storage: safeStorage(), tell: (m) => (m.type === 'share' ? link.tell(m) : link.ask(m)), changed: () => { drawBeside(); drawActs(); }, unsure: () => { bridge.connect(); }, hand: codeHeld, ...peopleOptions });
  const tellPeople = () => people.update({ pass: player.need === null ? bridge.pass() : null, here: place === 'walk' && !wrong, there: atHome(), visible: document.visibilityState === 'visible', able: link.connected && link.supports('people') });
  document.addEventListener('visibilitychange', () => { tellPeople(); drawTurns(); }, { signal });
  window.addEventListener('storage', (e) => { people.stored(e.key); drawTurns(); }, { signal });       // (said on another page of this browser)
  /** Whoever stands beside the player and lets their name be read: this page writes it, the scene never knows. */
  let besideAt = null;
  function drawBeside() {
    const name = place === 'walk' && !front() && !busy && !wrong ? people.beside : null;
    const text = name === null ? null : `旁邊是${name}`;           // (alone, under the player's own feet, it would be taken for theirs)
    if (text === (besideAt?.textContent ?? null)) return;
    besideAt?.remove();
    besideAt = text === null ? null : p(text, 'beside');
    if (besideAt) $('cue').after(besideAt);
  }
  /** What one can do for others to see: only where they can. To wave is there while there is somebody to wave to; to sit always, for who waits for somebody. Pale while it cannot be done. */
  const seen = () => people.on && people.offered;
  const mayAct = (what) => place === 'walk' && !front() && !busy && !wrong && link.supports(what);
  function drawActs() {
    for (const [what, on, may] of [['sit', seen(), people.maySit], ['wave', people.count > 0, people.mayWave]]) {
      const button = $(`btn-${what}`);
      button.hidden = !(on && mayAct(what));
      button.setAttribute('aria-disabled', String(!may));
      button.querySelector('kbd').hidden = touch();
    }
    $('btn-sit').setAttribute('aria-pressed', String(people.sits));
  }
  const wave = () => mayAct('wave') && people.wave();
  const sit = () => mayAct('sit') && people.sit();
  $('btn-wave').onclick = () => { wave(); };
  $('btn-sit').onclick = () => { sit(); };
  /** Everybody around in words, nearest first: how they look, and where. Of those who look alike each has the number of this page, which is theirs for as long as they are there. */
  function around() {
    const all = people.list().map(({ who, look, name, metres, way }) => ({ who, what: name ?? (scene.looks[look % scene.looks.length] || '一位玩家'),
      where: metres === null ? '剛離開' : metres < 1 ? '身邊' : `${way === null ? '' : `${way} `}${Math.round(metres)} 公尺` }));
    return all.map((x) => ({ ...x, what: all.some((y) => y !== x && y.what === x.what) ? `${x.what} ${x.who.slice(1)}` : x.what }));
  }
  /** One who is pressed is not seen any more, nor sees this player. */
  function openPeople(back) {
    const there = around();
    const block = (who) => { closePaper(); people.block(who, (holds) => toast(holds ? '你們看不到彼此了。' : holds === null ? '還不確定有沒有擋成，等一下再看。' : '沒有擋成，請再試一次。', 'now')); };
    const point = (who) => () => link.ask({ type: 'point', who });          // (the scene lights up whom the line speaks of)
    const all = paper({ sign: 'person', title: '附近玩家', back, done: point(null) },
      ...(people.elsewhere ? [p('你在另一個分頁走動。回到這一頁再看一次。')] : there.length ? [p('點一下，你們就看不到彼此。', 'small')] : [p(people.up ? '附近沒有人。' : '連線中……')]),
      ...there.map(({ who, what, where }) => row('person', what, { side: where, as: 'button', 'aria-label': `${what}，${where}`,
        on: { click() { block(who); }, focus: point(who), pointerenter: point(who), blur: point(null), pointerleave: point(null) } })),
      ...(people.blocked ? [button('重新看見擋過的人', () => { if (people.unblock()) closePaper(); }, 'do')] : []));
    all.scrollTop = 0;
  }
  /** Asked once, when they are in for the first time. To close it is an answer too: no. */
  function askPeople() {
    if (place !== 'walk' || front() || busy || wrong || !people.offered || people.asked) return;
    const mine = me;
    let yes = null;
    paper({ sign: 'person', title: '讓附近的玩家看到你？', plain: true, done() { if (mine === me) { if (yes !== null || !people.asked) people.on = yes === true; if (yes && !touch() && link.supports('wave')) toast(`附近有人時按 G 揮手。${link.supports('sit') ? '按 X 坐下。' : ''}`); } } },
      p('你也會看到他們。之後可以在設定改。'),
      el('div', { class: 'two' }, button('好', () => { yes = true; closePaper(); }, 'do'), button('不要', () => { yes = false; closePaper(); }, 'do other')));
  }
  function peopleRows() {
    if (!people.offered || place !== 'walk') return [];
    return [turns('person', '看見其他玩家', () => people.on, (line) => { people.on = !people.on; note(people.on ? '附近的玩家也看得到你。' : '', line); }),
      people.names && turns('talk', '旁邊的人看得到我的名字', () => people.named, () => { people.named = !people.named; })];
  }

  // ───────────────────────────────── where to go next, and the first steps

  /** A switch of this browser: how it was left, null when it never was. Where nothing is kept it holds for this page. */
  const left = (key) => { try { return safeStorage()?.getItem(key) ?? null; } catch { return null; } };
  const leave = (key, on) => { try { safeStorage()?.setItem(key, on ? '1' : '0'); } catch { /* storage blocked */ } };
  let guided = left(GUIDE) !== '0';
  function guide(on) {
    guided = on;
    link.tell({ type: 'guide', on });
    leave(GUIDE, on);
  }
  link.tell({ type: 'guide', on: guided });

  // One switch for every sound of the page, the scene's and ours. A scene that does not know it would go on: there it is not offered, and does nothing
  let muted = left(MUTED) === '1';
  const silent = () => muted && link.supports('audio');
  function mute(on) {
    muted = on;
    link.tell({ type: 'audio', muted });
    if (silent()) voice.stop();
    leave(MUTED, on);
  }
  link.tell({ type: 'audio', muted });
  /** Left and right the other way round. Kept as the scene says it, and told to it with where its map goes: a frame has no storage. */
  let swapped = left(SWAP) === '1';
  const swap = () => swapped && link.supports('thumbs');
  /** What one does here with what one has: the first steps say it one at a time, the guide all of it. */
  const ways = () => controls({ touch: touch(), talkKey: scene.talkKey, lookKeys: scene.lookKeys, run: scene.run, opens: link.supports('open'), swap: swap(), waves: seen() && link.supports('wave'), sits: seen() && link.supports('sit') });
  const how = (step) => ways().find((x) => x.id === step);
  const lessons = createLessons({ root: $('lesson'), storage: safeStorage(), gone: () => { if (!front()) keys.settle(); }, changed: () => drawHud(), available: (step) => step !== 'talk' || (!fights.size && (!link.supports('loop') || isHere(near))), offers: (step) => step !== 'quests' || link.supports('open'),
    way: () => `${touch()} ${swap()}`, say: aloud, opens: !calm(), sign: (step) => icon(how(step).sign), words: (step) => sentence(how(step)) });
  /** The map, the goal and the life, which the scene draws: which of them, and where there is room. Not under the name of the place, nor in a talk. */
  const hud = createHud({ storage: safeStorage(), first: scene.hud, touch, goal: () => guided, setGoal: (on) => { if (on !== guided) guide(on); }, swap: () => (link.supports('thumbs') ? swapped : null), changed: () => drawHud() });
  function drawHud() {
    const { innerWidth: w = 0, innerHeight: h = 0 } = window;
    const { at, tell } = hud.message({ on: place === 'walk' && !wrong && !door.open && talk.name === null && $('arrive').hidden, lesson: link.supports('steps') && lessons.pending, beside: seen() ? ['sit', 'wave'].filter((x) => link.supports(x)).length : 0, w, h, safe: safeEdges(), mapSide: look.mapSide });
    link.tell(tell);
    placeButtons(link.supports('hud') ? at.buttons : null);
    if (look.on) $('loot').classList.toggle('aside', fights.size > 0);       // (what is fought is in the middle of the picture: no card is there)
    body.dataset.hud = link.supports('hud') ? at.kind : 'none';
    body.dataset.thumbs = !touch() || !link.supports('thumbs') ? 'none' : swapped ? 'swapped' : 'usual';
    document.documentElement.style.setProperty('--hud-end', `${at.end}px`);
  }
  /** Of a look with the map at the right: our buttons are below it. (Without one they are where shell.css has them, and nothing is written.) */
  let placed = false;
  function placeButtons(at) {
    if (!at && !placed) return;
    placed = Boolean(at);
    const { style } = document.documentElement;
    for (const side of ['top', 'right']) if (at) style.setProperty(`--btn-${side}`, `${at[side]}px`); else style.removeProperty(`--btn-${side}`);
    if (at) body.dataset.map = 'right'; else delete body.dataset.map;
  }
  /** Only over the scene, while the player can act on it: not under the name of the place, nor in a cut scene. */
  function drawLesson() { lessons.draw(!settingsPending && settingsReply === null && !settingsShown && place === 'walk' && !front() && !busy && !wrong && $('arrive').hidden && link.supports('steps')); }

  function tellPresent() {
    link.tell({ type: 'present', npcs: busy || place === 'door' || walk.closed ? [] : scene.area.npcs });
    // The hour and weather of the zone, only while the player is in it, and only as ids. On the way to the next they are what they were
    if (player.need !== 'moving') {
      const here = player.need === null ? known?.here : null;
      link.tell({ type: 'time', phase: slug(here?.period), weather: slug(here?.weather), ...(here?.part === undefined ? {} : { part: here.part }) });
    }
    link.tell({ type: 'pause', on: place === 'door' || wrong === 'dark' || Boolean(consent?.open) });
  }
  function tellTalk() {
    const open = talk.name !== null;
    const { innerWidth: w = 0, innerHeight: h = 0 } = window;
    const clear = (look.on ? CLEAR_LOOK : CLEAR)[view?.squat ? 'squat' : view?.up ? 'keys' : kindOf(w, h)];
    link.tell({ type: 'talk', open, ...(open ? { npc: codeOf.get(talk.name), clear } : {}) });
  }

  // ───────────────────────────────── the door, and the steps before a word can be sent

  function enter() { me.wants = true; me.going = false; door.loading(); come(); }
  /** Without the steps: into the scene, or on with it. */
  function later() { me.going = false; if (place === 'door') { enter(); draw(); } else { door.hide(); talk.notNow(); draw(); } }
  function come() {
    door.loading();
    if (!me.wants || place !== 'door' || !ready() || wrong) return;
    me.wants = false;
    clearTimeout(stallT);
    door.loading();
    place = 'walk';
    $('door').classList.add('leaving');
    refreshMenu();
    setTimeout(() => { if (place === 'walk' && $('door').classList.contains('leaving')) door.hide(); draw(); }, calm() ? 0 : leaveMs);
    $('arrive').replaceChildren(el('b', { textContent: scene.place }));
    $('arrive').hidden = false;
    clearTimeout(arriveT);
    arriveT = setTimeout(() => { arrived(); recap(); greet(); draw(); }, ARRIVE_MS[calm() ? 1 : 0]);
    const [first] = player.drafts;
    if (first && talk.name === null) toast(`與${first}的對話有草稿。`);
    draw();
  }
  /** What changed hands in a turn. This browser remembers of which it was said, so that no page says it of the same one again. */
  function tellDealt(id, text) { toast(text, null, () => { try { safeStorage()?.setItem(DEALT, id); } catch { /* storage blocked */ } }); }
  /** That of the newest turn, where no page was left to say it (loaded again in the middle of the answer, or left to sign in): not over the name of the place, and not before its story, where that is still to be read here. */
  function recap() {
    const { dealt } = bridge.state;
    if (!dealt || place !== 'walk' || !$('arrive').hidden || me.recapped === dealt.id || talk.owes(dealt.id) || left(DEALT) === dealt.id) return;
    me.recapped = dealt.id;
    tellDealt(dealt.id, `上次行動：${tradeText(dealt)}`);
  }
  /** What is said to who was here before, once, as they walk in the scene again. */
  function greet() { if (scene.greets.back && place === 'walk' && $('arrive').hidden && loop.greets === 'back' && !me.greeted) { me.greeted = true; toast(scene.greets.back, null, () => loop.learned(GREETED)); } }
  let arriveT = null;
  function arrived() { clearTimeout(arriveT); $('arrive').hidden = true; $('arrive').replaceChildren(); }
  function drawDoor() {
    const { need } = player;
    // (what only has to do with waiting for the scene does not come between while a step is filled in)
    if (wrong && !(AGAIN.has(wrong) && me.going && STEPS.has(door.view))) { door.show({ view: 'trouble', code: wrong, text: wrong === 'dark' ? darkText() : TROUBLE[wrong], again: wrong === 'dark' ? { text: '重新載入' } : AGAIN.has(wrong) || (wrong === 'closed' && { fn: reloadPage }), wait: WAIT.has(wrong) ? { text: '繼續等', fn: () => { wrong = null; stalled(); draw(); } } : null }); return; }
    if (newer && !newer.told && talk.name === null && !me.going) {
      door.show({ view: 'trouble', code: 'newer', text: `${TROUBLE.newer}${carries ? '重新載入會重置本層進度。' : ''}`, again: { text: '重新載入', fn: reloadPage }, wait: { text: '稍後', fn: () => { newer.told = true; draw(); } } });
      return;
    }
    if (me.going && need === null) {
      me.going = false;
      if (place === 'door') { enter(); return; }
      if (talk.name === null) toast('已登入。');
    }
    if (!['connecting', 'offline'].includes(need)) door.away(false);
    if (me.going && STEPS.has(need)) { door.show({ view: need, over: place !== 'door' }); if (need === 'consent') consent.ask(true); return; }
    if (me.going && ['connecting', 'offline'].includes(need) && door.open && (need === 'connecting' || STEPS.has(door.view))) { door.away(need === 'offline'); return; }       // (what is there stays, and what is filled in)
    if (place === 'door') door.show({ view: 'front', need }); else if (!$('door').classList.contains('leaving')) door.hide();
  }

  // ───────────────────────────────── walking: a menu button, and whom the player stands with

  function drawCue() {
    const name = isHere(near) ? nameOf(near) : null;
    // (one of the scene's own, where the thumb is, is in place of ours only when the scene says so, and only for fingers)
    const on = place === 'walk' && !busy && !wrong && name !== null && !front() && !(touch() && link.supports('hails'));
    const what = on ? talk.about(name) : null;
    // They think, or have an answer nobody heard: the scene's greeting is not said, and they stay where they are
    for (const [name, code] of codeOf) link.tell({ type: 'speaking', npc: code, on: talk.has(name) });
    const text = !on ? '' : what === 'owed' ? `聽${name}說` : what === 'thinking' ? `等${name}回答` : `跟${name}說話`;
    $('cue').hidden = !on;
    const as = `${text}${touch() ? '' : scene.talkKey}`;
    if ($('cue').dataset.text === as) return;
    $('cue').dataset.text = as;
    $('cue').replaceChildren(...(!on || touch() ? [] : caps(scene.talkKey)), text);
    if (on) aloud(touch() ? text : `${text}，按 ${scene.talkKey}`);
  }
  $('cue').onclick = () => { if (isHere(near)) meet(nameOf(near)); };

  // ───────────────────────────────── a window opens and closes

  // What is open is known at once, and the keys go where they belong; only the picture of it takes a moment. One in the
  // place of another (the menu, then the guide) is there without that: the window stays, what is in it changes.
  let goingT = null;
  function comes(root, it, plain = false) {
    if (look.on) { root.classList.toggle('look', !plain); if (!plain) linedUp(root); }
    const fresh = goingT === null && !paperOpen() && !menuOpen();
    clearTimeout(goingT); goingT = null; $('going').replaceChildren();
    if (fresh && !calm()) it.classList.add('opens');
    root.replaceChildren(it);
    root.hidden = false;
  }
  /** Where the menu button is, for a look whose windows come from there: in px of the window. */
  function linedUp(root) {
    const at = $('btn-menu').getBoundingClientRect?.();
    if (at?.width) { root.style.setProperty('--from-x', `${Math.round(at.left + at.width / 2)}px`); root.style.setProperty('--from-y', `${Math.round(at.top + at.height / 2)}px`); }
  }
  function goes(root) {
    const it = root.firstElementChild;
    const open = it && window.getComputedStyle?.(it).clipPath;                // (closed while it opens it goes from there)
    if (open && open !== 'none') it.style.setProperty('--open', open);
    root.hidden = true;
    root.replaceChildren();
    if (calm() || !it) return;
    it.classList.remove('opens');
    $('going').className = root.className;
    $('going').replaceChildren(it);
    clearTimeout(goingT);
    goingT = setTimeout(() => { goingT = null; $('going').replaceChildren(); }, GOES_MS);
  }

  // ───────────────────────────────── a sheet over everything: what was said, a list, some help

  const paperOpen = () => !$('log').hidden;
  /** `plain`: it asks something of the player that no look dresses. `back`: to where it was opened from (the menu); Esc goes there too. `close`: what the × does, in words. `live()`: what is in it, where that may change while it is read. */
  function paper({ sign, title, close = '關閉', back = null, live = null, done = null, plain = false, kind = '' }, ...kids) {
    me.paperLive = live;
    me.paperPlain = plain;                                    // (no look dresses it: it stays as it is when one comes)
    me.paperDone = done;
    me.paperBack = back;
    me.paperFrom ??= document.activeElement;          // where the focus goes back to
    const all = el('div', { class: 'win-body all', tabIndex: 0 }, ...(live?.() ?? kids));
    const it = win({ title, head: back ? orb('back', '返回選單', goBack) : icon(sign), close: { text: close, fn: () => { closePaper(); toButton(); } }, body: all });
    if (kind && look.on) it.classList.add(kind);
    comes($('log'), it, plain);
    $('log').setAttribute('aria-label', title);
    all.scrollTop = all.scrollHeight;
    draw();
    all.focus();
    return all;
  }
  function closePaper() {
    if (!paperOpen()) return;
    goes($('log'));
    const { paperFrom: from, paperDone: done } = me;
    me.paperDone = null;
    done?.();
    me.paperFrom = me.paperLive = me.paperBack = null;
    draw();
    if (talk.name !== null) talk.focus(); else if (from && from !== body) from.focus?.();
  }
  /** One step out: a sheet to the menu it came from, the settings to the menu, the menu to the scene. */
  function goBack() {
    if (paperOpen()) { const back = me.paperBack; closePaper(); if (back) back(); else toButton(); } else if (me.menuAt !== 'top') openMenu('top', '設定'); else { closeMenu(); toButton(); }
  }
  /** Who opened the menu with the keys is at its button again. Who pressed it plays on: the keys are the scene's. */
  function toButton() { if (me.byKeys && !front()) $('btn-menu').focus(); }
  function drawLine({ type, who, text, note, ids }) {
    switch (type) {
      case 'said': return p(`你：「${text}」`, 'you');
      case 'did': return p(`你：${text}`, 'you');
      case 'line': return el('p', { class: 's' }, el('b', { class: 'by', textContent: who }), `「${text}」`);
      case 'note': return p(describeDelivery(['void', 'failed'].includes(note.type) ? note.type : 'lost', { ...note, again: bridge.holds(ids ?? []) }), 'err');
      default: return p(text, 'n');
    }
  }
  /** What was said: with one of them, or on this page at all (`only`: null). */
  function said(only) {
    const people = only === null ? [...codeOf.keys(), GENERAL] : [only];
    const kids = people.flatMap((name) => {
      const lines = book.lines(name).map(drawLine);
      return lines.length && only === null ? [el('h3', { textContent: name === GENERAL ? '其他行動' : name }), ...lines] : lines;
    });
    return kids.length ? kids : [p('只記打字對話，舊紀錄在文字版。')];
  }
  function openLog(only = talk.name, back = null) {
    paper({ sign: 'log', title: only === null ? '對話紀錄' : `與${only}的對話`, close: only === null ? '關閉' : '回到對話', back, live: () => said(only) });
  }
  /** There is word of a turn, or of what the player has, while that is read: it is as it is now, and the reader stays where they are. */
  function paperAgain(anew = false) {
    if (!me.paperLive || !paperOpen()) return;
    const all = $('log').querySelector('.all');
    const [at, kids] = [all.scrollTop, me.paperLive()];
    if (!anew && kids.map((x) => x.textContent).join('') === all.textContent) return;
    all.replaceChildren(...kids);
    all.scrollTop = at;
  }
  /** What one does here, and with what. Only that: what one sees by pressing it is not written. */
  function help(back = null) {
    const all = paper({ sign: 'guide', title: '指南', back },
      el('dl', { class: 'how' }, ...ways().flatMap(({ sign, name, by }) => [el('dt', {}, icon(sign), name), el('dd', { class: typeof by[0] === 'string' ? '' : 'caps' }, ...by)])),
      p('只在 Discord 官方網頁輸入密碼。'),
      ...(link.supports('steps') ? [button('重看教學', () => { lessons.again(); closePaper(); }, 'do')] : []),
      p('霞鶩文楷 TC、昭源黑體（SIL OFL 1.1）', 'small'),
      ...[['霞鶩文楷 TC 授權全文', 'licenses/lxgw-wenkai-tc.txt'], ['昭源黑體授權全文', 'licenses/chiron-hei-hk.txt']].map(([text, href]) => { const a = el('a', { textContent: text, class: 'small' }); a.setAttribute('href', href); a.setAttribute('target', '_blank'); a.setAttribute('rel', 'noopener'); return el('p', {}, a); }));
    all.scrollTop = 0;
  }

  const places = () => bridge.state.travel?.destinations ?? [];
  /** The zones one step away, where the world says which are: none of them otherwise, and no list. */
  const nearby = () => places().filter((d) => d.near);
  /** One goes there in the scene that shows it, if there is one here, else in the text version, which has all of them. */
  function nearList(back) {
    const to = (sign, name, side, href) => {
      const a = row(sign, el('span', { textContent: name }), { as: 'a', class: 'row item goes way', side, click(e) { if (!leaving(e.currentTarget)) e.preventDefault(); } });
      a.setAttribute('href', href);
      return a;
    };
    const shows = scenesByZone(list);
    const all = paper({ sign: 'walk', title: '附近', back }, ...nearby().map((d) => {
      const there = shows.get(d.zoneId);
      return to(there ? 'walk' : 'text', d.name, there ? '3D' : '文字版', there ?? `${TEXT_CLIENT}#travel`);
    }), places().length > nearby().length && to('text', '遠處', `${places().length - nearby().length} 處`, `${TEXT_CLIENT}#travel`));
    all.scrollTop = 0;
  }

  const money = ({ money, currency }) => [money.toLocaleString('zh-Hant'), currency].filter(Boolean).join(' ');
  /** The sign of a thing they have: a potion and what a hand can hold are known by what the server and the list say, a hide by its name. */
  const signOf = ({ name }) => (name === bridge.state.loop?.potion?.name ? 'potion' : scene.wields.has(name) ? 'blade' : name.endsWith('皮') ? 'hide' : 'bag');
  /** What the player has, as the server counts it: in place of the scene's own bag, which knows nothing of it. */
  function bagList(back) {
    const first = scene.greets.bag && loop.greets === 'bag' ? p(scene.greets.bag) : null;
    if (first) loop.learned(GREETED);
    let picked = null;                                        // (of a look: the one whose words are shown)
    const inside = () => {
      const { bag } = bridge.state;
      if (bag && look.on) return [first, ...look.bag({ money: money(bag), items: bag.items, name: bridge.state.character?.name ?? '', hand: bridge.state.loop?.hand ?? null, sign: signOf,
        picked: picked ?? bag.items[0]?.name ?? null, pick(name) { picked = name; paperAgain(true); $('log').querySelector('.thing[aria-pressed="true"]')?.focus(); } })].filter(Boolean);
      return bag ? [first, p(money(bag), 'purse'), bag.items.length
        ? el('ul', { class: 'things' }, ...bag.items.map((i) => el('li', {}, el('span', {}, i.name, i.about && el('small', { textContent: i.about })), el('span', { class: 'count', textContent: `${i.count} ${i.unit}`.trim() }))))
        : p('背包是空的。')].filter(Boolean) : [];
    };
    paper({ sign: 'bag', title: '背包', back, live: inside, kind: 'bagged' }).scrollTop = 0;
  }

  // ───────────────────────────────── the menu

  const menuOpen = () => !$('menu').hidden;
  /** What it is like now, as a line that turns it. */
  const turns = (sign, text, is, turn) => {
    const it = row(sign, text, { side: is() ? '開' : '關', click() { if (!it.again()) { turn(it); it.again(); } } });
    /** As it is now. True: it was not what the line said, so a press on it was meant for something else. */
    it.again = () => { const now = is() ? '開' : '關', side = it.lastElementChild; if (side.textContent === now) return false; side.textContent = now; return true; };
    return it;
  };
  /** What another page of this browser may have turned meanwhile, in a menu that is open: said anew, and what was said of it goes. */
  function drawTurns() { if (menuOpen() && menuRows().filter((x) => x.again?.()).length) note(''); }
  /** Where the player is, its hour and weather, and how long until dark. Told anew while the menu is open (`state`): only this line. */
  const whereRow = () => player.where && row('weather', el('span', {}, ...pieces(player.where)), { class: 'row item now' });
  /** What is wanted most comes first; who one is, and the way out, at the end. */
  function topRows() {
    const { need } = player;
    const s = bridge.state;
    const signed = !['login', 'connecting', 'offline'].includes(need);
    const then = (fn) => () => { closeMenu(); fn(); };
    const sheet = (name, fn) => () => { closeMenu(); fn(() => openMenu('top', name)); };
    const own = place === 'walk' && link.supports('open') ? OWN.map(([what, name, key]) => [what, row(what, name, { side: touch() ? '' : key, click: then(() => link.ask({ type: 'open', what })) })]) : [];
    const [first, more] = [['map', 'quests'], ['bag', 'skills', 'places', 'weather']].map((some) => own.filter(([what]) => some.includes(what) && !(what === 'bag' && s.bag)).map(([, line]) => line));
    const text = row('text', '文字版', { as: 'a', click(e) { if (!leaving(e.currentTarget)) e.preventDefault(); } });
    text.setAttribute('href', TEXT_CLIENT);
    return [signed && need !== null && need !== 'moving' && row('goal', '繼續', { click: then(() => { me.going = true; me.wants = false; draw(); }) }),
      ...first,
      people.on && people.offered && place === 'walk' && row('person', '附近玩家', { side: `${people.count} 人`, goes: true, click: sheet('附近玩家', openPeople) }),
      s.quests.length > 0 && row('quests', '已接任務', { side: `${s.quests.length} 個`, goes: true, click: sheet('已接任務', (back) => listed('quests', '已接任務', s.quests, back)) }),
      s.bag && row('bag', '背包', { side: money(s.bag), goes: true, click: sheet('背包', bagList) }),
      nearby().length > 0 && row('walk', '附近', { side: `${nearby().length} 處`, goes: true, click: sheet('附近', nearList) }),
      row('guide', '指南', { goes: true, click: sheet('指南', help) }),
      place === 'walk' && link.supports('settings') && row('sound', '畫面與操作', { goes: true, click(e) {
        settingsPending = { type: 'settings', mouse: e.detail > 0 && (e.pointerType ? e.pointerType === 'mouse' : !touch()) };
        closeMenu();
      } }),
      row('settings', '設定', { goes: true, click: () => openMenu('settings') }),
      el('div', { class: 'rows-2' }, ...more,
        row('log', '對話紀錄', { click: sheet('對話紀錄', (back) => openLog(null, back)) }),
        notices.length > 0 && row('notices', '公告', { side: `${notices.length} 則`, click: sheet('公告', (back) => { const { waiting } = me; for (const x of waiting.filter((y) => y.notices > 0)) waiting.splice(waiting.indexOf(x), 1); listed('notices', '公告', notices.slice().reverse(), back); }) })),          // (read there: not said again)
      el('h3', { textContent: '角色' }),
      whereRow(),
      signed ? row('person', s.character?.name ?? (s.displayName || '未建立角色'))
        : need === 'login' ? row('person', 'Discord 登入', { click: signIn }) : row('person', need === 'offline' ? '重新連線中……' : '連線中……'),       // (who is here, nobody knows)
      scene.author && (scene.author.url ? outside(scene.author.url, { class: 'row item' }, icon('author'), '場景作者', el('small', { textContent: scene.author.name })) : row('author', '場景作者', { side: scene.author.name })),
      text, signed && row('out', '登出', { click: signOut })];
  }
  function settingRows() {
    const then = (fn) => () => { closeMenu(); fn(); };
    const over = place === 'walk' && link.supports('hud');     // (a scene of before has the one switch)
    return [...(over ? [el('h3', { textContent: '顯示' }), ...hud.rows(), el('h3', { textContent: '其他' })] : [place === 'walk' && link.supports('guide') && turns('goal', '目標提示', () => guided, () => guide(!guided))]),
      link.supports('audio') && turns('mute', '靜音', () => muted, () => mute(!muted)),
      ...peopleRows(),
      turns('voice', '人物語音', () => voice.enabled, () => voice.toggle()),
      place === 'walk' && !link.supports('settings') && link.supports('open') && row('sound', '聲音與畫質', { goes: true, click: then(() => link.ask({ type: 'open', what: 'settings' })) }),
      document.documentElement.requestFullscreen && row('full', '全螢幕', { click: then(() => { if (document.fullscreenElement) document.exitFullscreen(); else document.documentElement.requestFullscreen().catch(() => {}); }) }),
      bridge.state.consent && row('data', '資料使用', { goes: true, click() { closeMenu(); me.consentBack = () => openMenu('settings', '資料使用'); consent.ask(); } })];
  }
  /** `at`: 'top', or 'settings' behind it. `on`: the line the focus goes to: where one was before. */
  function openMenu(at = 'top', on = null) {
    settingsPending = false; // A new menu supersedes an earlier choice still waiting for input.
    me.menuOf = menuKey();
    me.menuAt = at;
    me.outWarned = '';                                        // (said each time it is opened, from wherever)
    const top = at === 'top';
    const it = win({ title: top ? '選單' : '設定', head: top ? icon('menu') : orb('back', '返回選單', goBack), close: { text: '關閉', fn: () => { closeMenu(); toButton(); } },
      body: el('div', { class: 'win-body' }, ...(top ? topRows() : settingRows())) });
    const plain = player.need === 'login' || player.need === 'not_member';       // (to sign in is asked in the page's own clothes)
    if (look.on && !plain) { const { character, bag, loop: had } = bridge.state; look.menu(it, { top, hand: had?.hand ?? null, name: ['login', 'connecting', 'offline'].includes(player.need) ? null : character?.name ?? null, money: bag ? money(bag) : '' }); }
    comes($('menu'), it, plain);
    $('menu').setAttribute('aria-label', top ? '選單' : '設定');
    draw();
    const of = on ?? (look.on && top ? '背包' : null);          // (a look shows which line is the one: what is opened most)
    const header = on && [...$('menu').querySelectorAll('button.orb')].find((x) => x.textContent === on);
    (header || (menuRows().find((x) => of !== null && x.textContent.startsWith(of)) ?? menuRows()[0])).focus();
  }
  /** The lines that can be pressed: never the way out first. */
  const menuRows = () => [...$('menu').querySelectorAll('button.row, a.row')];
  /** What the menu shows of who is here: is that another, it is drawn anew under the player's eyes. */
  const menuKey = () => { const s = bridge.state; return JSON.stringify([place, player.need, s.character?.name, s.displayName, s.quests.length, s.bag, Boolean(s.consent), link.supports('settings'), link.supports('open')]); };
  /** Last in the menu. What goes with it is said first, each time the menu is opened. */
  function signOut(e) {
    const lost = [carries && '本層進度', player.drafts.length > 0 && '草稿', [...codeOf.keys()].some((name) => talk.about(name) === 'owed') && '未讀回覆'].filter(Boolean);
    const said = lost.length ? `登出會清除${lost.join('、')}。再按一次登出。` : '';
    if (said !== me.outWarned) { me.outWarned = said; note(said, e.currentTarget); if (said) return; }           // (another thing by now: asked anew)
    closeMenu();
    bridge.logout().catch((err) => toast(describeError(err), 'urgent'));
  }
  /** Something to be known before the same line is pressed again, in the window itself: what lies over it is not read out, nor come to. */
  function note(text, line) {
    const inside = $(paperOpen() ? 'log' : 'menu');
    inside.querySelector('.menu-note')?.remove();
    if (!text) return;
    const said = p(text, 'menu-note err');
    said.setAttribute('role', 'alert');
    (line ?? [...inside.querySelectorAll('button.row, a.row')].at(-1)).after(said);
    said.scrollIntoView?.({ block: 'nearest' });
  }
  const listed = (sign, title, items, back) => { paper({ sign, title, back }, ...(items.length ? [el('ul', {}, ...items.map((x) => el('li', { textContent: x })))] : [p('暫無公告。')])).scrollTop = 0; };
  function closeMenu() { if (!menuOpen()) return; goes($('menu')); draw(); }
  $('btn-menu').onclick = (e) => { me.byKeys = e.detail === 0; openMenu(); };          // (0: a key, or a reader of the screen)

  // ───────────────────────────────── whose the keyboard is, and what is shown

  /** Something of ours is open. */
  function front() { return door.open || menuOpen() || paperOpen() || Boolean(consent?.open) || talk.name !== null; }
  function hold() {
    if (consent.open) consent.focus(); else if (paperOpen()) $('log').querySelector('.all').focus(); else if (menuOpen()) menuRows()[0].focus();
    else if (door.open) door.focus(); else talk.focus();
  }
  const keys = createKeyboard({ frame: () => link.frame, now, connected: () => link.connected, front, hold,
    stolen() { link.takeOff('grab'); } });
  let drawing = false;
  let shown = null;                                           // whether something of ours was open
  function draw() {
    if (signal.aborted || drawing) return;
    walk.step();
    drawing = true;
    drawDoor();
    drawing = false;
    const step = door.open && place !== 'door' && !$('door').classList.contains('leaving');
    body.dataset.state = $('door').classList.contains('leaving') ? 'walk' : door.open ? (step && !wrong ? 'over' : 'door') : talk.name !== null ? 'talk' : 'walk';
    $('btn-menu').hidden = body.dataset.state !== 'walk';
    $('ground').hidden = !front();
    const under = paperOpen() || menuOpen();                // (nothing under a window is to be pressed or come to with Tab)
    for (const id of UNDER) $(id).inert = under;
    look.dress(talk.phase === 'who' ? ['talk'] : []);          // (to sign in is asked in the page's own clothes)
    sayLater();
    drawCue();
    drawLesson();
    drawHud();
    tellPresent();
    tellTalk();
    link.tell({ type: 'input', active: !front() });
    link.tell({ type: 'hunts', foes: atHome() ? hunts.numbers(scene.area.foes) : {} });
    loop.draw();
    tellPeople();
    drawBeside();
    drawActs();
    if (front() !== shown) { shown = front(); keys.settle(); }                   // (not while the player is on the menu button, which only borrows it)
    askAgain();
    askPeople();
    if (wrong || place !== 'walk' || !link.connected) settingsPending = false;
    if (settingsPending && !front()) {
      const request = settingsPending;
      settingsPending = false;
      if (link.supports('settings')) {
        waitForSettings(true);
        me.byKeys = false; // Closing an intervening question must not take focus back from the scene.
        link.ask(request);
      }
    }
  }
  window.matchMedia?.(FINGER)?.addEventListener?.('change', draw, { signal });     // (keys were put to it, or taken off)
  $('ground').addEventListener('click', () => { if (paperOpen()) closePaper(); else if (menuOpen()) closeMenu(); else talk.advance(); });
  // A device that is touched and has keys of its own is a desk: whoever types on them goes on typing. Keys of the screen
  // say no `code`, or take a part of the window
  let solid = false;
  const fingers = () => touch() && !solid;
  document.addEventListener('keydown', (e) => { solid = Boolean(e.code) && e.code !== 'Unidentified' && !view.up; }, { capture: true, signal });
  document.addEventListener('pointerdown', (e) => { if (e.pointerType === 'touch') solid = false; }, { capture: true, signal });          // (what was used last)
  document.addEventListener('keydown', (e) => {
    if (consent.open || signal.aborted) return;
    if (e.key === 'Escape' && (paperOpen() || menuOpen())) { e.preventDefault(); if (!e.repeat) goBack(); return; }
    if (e.key === 'F6') { e.preventDefault(); if (talk.name !== null && !paperOpen() && !menuOpen() && !door.open) { if ($('btn-log') === document.activeElement) talk.focus(); else $('btn-log').focus(); } else if (!front()) keys.settle(); return; }
    if (paperOpen() || menuOpen()) return;
    if (door.open) { if (e.key === 'Escape' && !e.isComposing && e.keyCode !== 229 && place !== 'door' && !wrong) { e.preventDefault(); later(); } return; }
    if (talk.name !== null) { talk.key(e); return; }
    if (!e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey) { if (e.code === 'KeyG') wave(); if (e.code === 'KeyX') sit(); }
    if (e.key === 'Escape') { e.preventDefault(); keys.settle(); }               // (in what lies over the picture: back to it)
  }, { signal });

  // ───────────────────────────────── talking

  function goodsOut(who, flags) {
    const { goods } = scene.npcs.get(who);
    return flags.some(({ id, zone }) => id === goods && zone === scene.zone);
  }
  function canShow(who, state) {
    const show = scene.npcs.get(who)?.show;
    return show && scene.area.npcs.includes(who) && state.zone?.id === scene.zone && state.loop &&
      !goodsOut(who, state.flagsIn) && state.bag?.items.some(({ name, count }) => name === show.item && count > 0);
  }
  let slept = null;                                           // with whom they just took a room, until the server's word of it is here
  /** A night with somebody who lets rooms: what the button says, and what is said when it is pressed. Null while it is not known what the player has. */
  function stayWith(name) {
    const who = codeOf.get(name);
    const stay = scene.npcs.get(who)?.stay;
    const { bag, loop: things, zone } = bridge.state;
    if (!stay || !scene.area.npcs.includes(who) || zone?.id !== scene.zone || !things || !bag?.currency) return null;
    const short = Math.max(0, stay.price - bag.money);
    const rests = loop.rest?.npc === name && loop.rest.zone === scene.zone;
    if (rests) slept = null;                                  // (`/me` has it by now)
    const again = rests || slept === name;
    return { label: `${again ? '再住一晚' : '住一晚'}（${stay.price} ${bag.currency}${short ? `，還差 ${short}` : ''}）`, words: stay.words, short: short > 0, again };
  }
  /** What is said once the answer of `name` to a turn is read: whether they have the room, by what changed hands and not by the story. Null: that turn was about something else. */
  function stayed(name, { kind, words, trade, unconfirmed }) {
    const stay = scene.npcs.get(codeOf.get(name))?.stay;
    if (!stay) return null;
    if (trade?.gave === `${stay.price} ${bridge.state.bag?.currency}` && !trade.got && !trade.left && !trade.madeUp) { slept = name; return stay.done && `${tradeText(trade)}${stay.done}`; }
    return kind === 'talk' && words === stay.words && !unconfirmed && (!trade || trade.none) ? stay.none : null;
  }
  const cast = new Map([...scene.npcs.values()].map(({ name, role, waits, pronoun }) => [name, { role, waits, pronoun }]));
  /** For whoever is at the page from now on. */
  function begin() {
    slept = null;
    const life = new AbortController();
    const mine = me = { life, wants: false,                   // in, as soon as the scene is ready
      going: false,                                           // through the steps (door.js)
      form: { name: null, looks: '', open: false },           // what they filled in there
      waiting: [], telling: null, toastT: null,               // { text, notices, urgent }: words at the top, still to be said
      warned: false, outWarned: '',                           // they know what goes with the page; what was said to go with signing out
      paperFrom: null, paperLive: null, paperDone: null, recapped: null, menuOf: '', menuAt: 'top', paperBack: null, consentBack: null, byKeys: false, wrote: false };            // `wrote`: a draft of the one before was put away
    const { signal: until } = life;
    $('toast').onclick = sayNext;
    door = createDoor({ root: $('door'), scene, player, textClient: TEXT_CLIENT, leaving, now, freshMs, enter, later, signIn, form: mine.form,
      loading: () => ({ done: loaded, ready: ready(), wants: mine.wants }),
      begin() { mine.going = true; mine.wants = false; draw(); }, reload: again });
    talk = createTalk({ $, player, toast, signIn, openLog, fingers,
      quote(name) { const offer = look.on ? readQuote(bridge.state.quote, { npc: name, bag: bridge.state.bag }) : null; return offer && { ...offer, sign: signOf({ name: offer.item }) }; },
      staging: () => (spots.size && !newer ? { scene: scene.id, npcs: Object.fromEntries([...spots].slice(0, 64)) } : null), now, freshMs, signal: until, cast,
      firstReply(name) {
        const who = codeOf.get(name);
        const show = scene.npcs.get(who)?.show;
        return show ? { ...show, ready: canShow(who, bridge.state) } : null;
      },
      stay: stayWith, stayed,
      think(name, act) { link.tell({ type: 'thinking', npc: codeOf.get(name), on: act !== null, act: act === null ? null : link.supports('acts') ? act : 'think' }); },
      say(name, text, done) { const code = codeOf.get(name); if (code !== undefined && !silent()) voice.say(text, scene.npcs.get(code).voice, done); else done(); },
      hush() { voice.stop(); },
      dealt: tellDealt,
      steps() { mine.going = true; draw(); },
      left() { leftAt = now(); if (!door.open) mine.going = false; },         // (they do not wait for the other window any more)
      changed() { if (!drawing && mine === me) draw(); },
      ...talkOptions });
    const cards = $('loot') && createLoot({ root: $('loot'), signal: until, silent, covered: front, look: () => look.on });
    function got(what, last, foe, elapsed) {
      const text = tradeText(what) + (last === null ? '' : enoughText(last));
      // (by the bag of the same answer: what is in it now may be sold or used, while the end of the foe was still to be seen)
      const loot = cards && place === 'walk' && may({}) && !front() && readLoot(what, what.bag, foe);
      if (!loot) { toast(text); return; }
      cards(loot, last, elapsed, () => {
        if (front() || place !== 'walk') { toast(text); return false; }
        aloud(text);
        return true;
      });
    }
    hunts = createHunts({ bridge, zone: () => bridge.state.zone?.id ?? null, signal: until, now, got, falls: FALLS, enough: (name) => toast(enoughText(name)), ...huntOptions });
    loop = createLoop({ bridge, here: learned, storage: safeStorage(), signal: until, now, held: codeHeld, tell: link.tell,
      fields: flags => Object.fromEntries(scene.area.loopFlags.map(([key, flag]) =>
        [key, flags.some(({ id, zone }) => zone === scene.zone && id === flag)])),
      shown: flags => scene.area.npcs.filter(who => goodsOut(who, flags)),
      canShow: state => scene.area.npcs.filter(who => canShow(who, state)),
      signed: () => (['login', 'not_member', 'name'].includes(player.need) ? false : ['connecting', 'offline'].includes(player.need) || !bridge.state.character ? null : true),
      code: (name) => (scene.area.npcs.includes(codeOf.get(name)) ? codeOf.get(name) : null), ...loopOptions });
    consent = createConsent({ $, bridge, signal: until, toast, opened: () => draw(),
      closed() { const { consentBack } = mine; mine.consentBack = null; if (consentBack && mine === me) consentBack(); else { draw(); if (talk.name !== null && !door.open) talk.focus(); } } });
  }
  function end() {
    me.life.abort();
    clearTimeout(me.toastT);
    talk.dispose();
    consent.dispose();
    voice.stop();
  }
  /** The server does not say any more that it is them (`wrote`: they had something written). */
  function change({ reason }, wrote) {
    if (reason === 'expired') { aside = null; return; }       // (only what was kept of a player who is not here)
    const unsure = ['view_changed', 'signed_out', 'not_member'].includes(reason);           // it may be the same one again
    const at = talk.name === null ? null : { name: talk.name, phase: talk.phase };          // with whom somebody stands is the scene's
    const menu = menuOpen();
    aside = unsure ? aside ?? { talk: talk.own(), form: me.form, wants: me.wants } : null;
    end();
    for (const [id, was] of clean) $(id).replaceWith(was.cloneNode(true));
    $('aloud').replaceChildren();
    known = null;
    if (['character_remade', 'no_character'].includes(reason)) { stood.forget(); health.forget(); }         // (that was the one before)
    health.cancelDrink();
    sure = undefined;
    player.where = '';
    begin();
    me.wrote = wrote;
    if (!unsure) { walk.forget(); begun = scene.areas.size < 2; settled = false; newScene(); return; }
    if (at) talk.show(at.name, { after: { phase: at.phase, wrote } });
    draw();
    if (menu) openMenu(); else if (front()) hold();
  }
  /** The server says that it is them again. */
  function giveBack() {
    if (!aside) return;
    const { talk: said, form, wants } = aside;
    aside = null;
    talk.take(said);
    if (me.form.name === null && !me.form.looks) Object.assign(me.form, form);
    me.wants ||= wants;
  }
  /** The server asks anew while the player plays: not in the middle of a sentence. */
  function askAgain() { if (known?.status === 'consent' && !me.going && place !== 'door' && !consent.open && !wrong && !talk.busy && !menuOpen() && !paperOpen()) consent.ask(true); }

  begin();

  let size = '';
  view = watchViewport({ signal, changed() {
    const { innerWidth: w, innerHeight: h } = window;
    const cover = w / h < 0.85 ? scene.cover.tall : scene.cover.wide;
    if (cover && $('cover').getAttribute('src') !== cover) $('cover').setAttribute('src', cover);
    if (view?.up) { document.activeElement?.scrollIntoView?.({ block: 'nearest' }); $('line').scrollTop = $('line').scrollHeight; tellTalk(); }        // what is typed into is seen, and the end of what was said
    const next = `${w}×${h}`;                                 // (a keyboard on the screen is another size too, but nothing is read then)
    if (size !== '' && size !== next) { talk.resized(); tellTalk(); drawHud(); }
    size = next;
  } });

  // ───────────────────────────────── the server

  /** The first load, when it waited for who is here. Whoever has their character in another zone of the scene begins there (below), and it is loaded once all the same. */
  let started = !waitForPlayer;
  let settled = false;                                        // it was looked at, of somebody who is here, whether the scene is where they were
  function start() {
    if (started || signal.aborted) return;
    started = true;
    const { zone } = known ?? {};
    if (!begun && zone) { begun = true; scene.area = [...scene.areas.values()].find((a) => a.zone === zone.id) ?? scene.area; }
    link.reload();
  }
  if (!started) setTimeout(start, KNOWN_MS);
  /** At the door: the scene begins where their character is, when that is one of its zones. Known once, and nobody is taken from where they walk by now. */
  function beginAt(zone) {
    if (sure === undefined) return;                           // (their zone is said a moment before they are)
    start();
    if (typeof sure !== 'string' || settled || !zone || place !== 'door') return;
    settled = true;
    const area = begun ? null : [...scene.areas.values()].find((a) => a.zone === zone.id);
    begun = true;
    if (area && area !== scene.area) scene.area = area;
    else if (backTo === theirs() && lifeTo === lifeOf()) return;                     // (it is there already, and what was kept is theirs)
    loaded = null;
    link.reload();
  }
  function told(s) {
    known = s;
    ask(s);
    catchUp();
    beginAt(s.zone);
    const where = [scene.place, player.need === null ? describeHere(s.here) : ''].filter(Boolean).join('・');
    player.where = where;
    consent.state(s);
    draw();
    talk.known();
    draw();
    recap();
    greet();
    paperAgain();
    come();                                                   // (the wish to come in may have been given back, and the scene be there already)
    refreshMenu();
  }
  function refreshMenu() {
    if (place === 'door' && door.open) return; // Keep focus on entry controls until the scene is ready.
    if (menuOpen() && me.menuOf !== menuKey()) { openMenu(me.menuAt, document.activeElement?.textContent || null); }
    else if (menuOpen()) { const now = $('menu').querySelector('.now'); if (now && now.textContent !== player.where) now.replaceWith(whereRow()); }
  }
  bridge.on('state', told);
  let cut = null;
  bridge.on('connection', (e) => {
    const unseen = cut?.() === true;                          // (cut off and back while a window was open: nobody has to be told)
    cut = e.online ? null : toast('重新連線中……', 'urgent');
    if (e.online) { if (!unseen) toast('已連線。', 'urgent'); lookAtList(); people.hurry(); }
  });
  bridge.on('auth', (e) => {
    if (!e.expired || talk.name !== null) return;             // (in a talk it is said there)
    toast(e.status === 'not_member' ? '成員資格失效，無法說話。' : player.left || !me.wrote ? `登入失效。${player.left}` : PUT_AWAY, 'urgent');
  });
  bridge.on('announcements', ({ items, first }) => { for (const a of items) toast(`公告：${a.text}`, first ? 'before' : 'notice'); });

  // Coming back from another window or tab: who is it now?
  const returned = together(() => { if (!signal.aborted && document.visibilityState === 'visible') { bridge.connect(); lookAtList(); } });
  /** Whether the scene was closed, or taken from the list, since the page was opened. A list that cannot be read says nothing. */
  async function lookAtList() {
    if (!readList || signal.aborted || ['closed', 'flood', 'grab'].includes(wrong)) return;
    let newest;
    try { newest = await readList(); } catch { return; }
    if (signal.aborted || !newest?.scenes) return;
    const raw = Object.hasOwn(newest.scenes, scene.id) ? newest.scenes[scene.id] : null;
    if (!raw || raw.closed === true) { link.takeOff('closed'); return; }
    // Another version of it: this one's files may be gone soon, and the page may show no other (its header names one)
    let { src } = scene;
    let known = false;
    try { const now = readScene(newest, scene.id, page); src = now.src; known = true; if (now.appearance !== scene.appearance) look.off(); } catch (err) { if (['unreviewed', 'same_site'].includes(err?.code)) { link.takeOff('closed'); return; } /* another mistake says nothing */ }
    if (known && src === scene.src && newer) { newer = null; draw(); }                       // (back at this page's)
    if (src !== scene.src && src !== newer?.src) { newer = { src, told: false }; draw(); }
  }
  const listT = setInterval(() => { if (document.visibilityState === 'visible') lookAtList(); }, LIST_MS);
  let onlineT = null;
  let looked = document.hasFocus?.() ?? true;
  const watch = setInterval(() => {
    const has = document.hasFocus?.() ?? true;
    if (has && !looked) returned();
    looked = has;
    keys.check();
  }, 500);
  window.addEventListener('pagehide', () => { health.leave(); player.hide(); }, { signal });
  window.addEventListener('beforeunload', health.leave, { signal });
  document.addEventListener('visibilitychange', () => { if (document.visibilityState === 'visible') { looked = true; returned(); } else { looked = false; health.leave(); player.hide(); } }, { signal });       // (a phone may take the page away from here on, and says no more of it)
  // The browser knows at once that the network went or came; what the server says of it is asked, not believed
  window.addEventListener('offline', () => { bridge.connect(); }, { signal });
  window.addEventListener('online', () => { bridge.connect(); clearTimeout(onlineT); onlineT = setTimeout(() => { if (bridge.state.status === 'offline') bridge.connect(); }, ONLINE_MS); }, { signal });

  draw();
  if (failed !== null) toast(whyNot(failed), 'urgent');
  bridge.connect();
  return {
    bridge, book, link, keys, player, toast, scene, walk, get talk() { return talk; }, get door() { return door; },
    dispose() {
      if (signal.aborted) return;
      bridge.close();
      over.abort();
      look.off();
      clearInterval(watch);
      clearInterval(listT);
      clearSettingsReply();
      clearTimeout(arriveT);
      clearTimeout(stallT);
      clearTimeout(onlineT);
      end();
      people.dispose();
      keys.dispose();
      link.dispose();
    },
  };
}

function safeStorage(which = 'localStorage') { try { return window[which]; } catch { return null; } }
