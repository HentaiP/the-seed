// For a scene: be talked to through The Seed's shell page. Copy this one file into the scene; it needs nothing else.
//
// The shell shows the scene in a frame that has the whole window, and lays its own things over it: the talk over the lower
// part of the picture, a menu button at the top right, a button at the bottom beside whoever the player stands with.
// Signing in, what is said, and every word of the server stay on the shell's page; the scene only says whom the player
// stands with, and hears who is talked to and who thinks. Opened by itself (no shell around it) connectShell() returns
// null and the scene is what it always was.
//
//   import { connectShell } from './scene-port.js';
//   const shell = connectShell({
//     npcs: ['musician', 'guard'],                    // your codes, as agreed with whoever runs the shell
//     progress: true, acts: true,                     // that you say how far you are loaded; that you know the acts below
//     onTalk({ open, npc, clear }) {},                // a talk begins or ends: turn the camera to that face. It has to be
//                                                     //   above `clear` (a share of the height); keep them where they stand
//     onThinking(npc, on, act) {},                    // they were asked something: act out `act`, a code agreed on ('think', …)
//     onSpeaking(npc, on) {},                         // they owe the player an answer, or give it: your own greeting is quiet,
//                                                     //   and they stay where they are, so that they are found again
//     onPresent(npcs) {}, onPause(on) {},
//     onTime(phase, weather, part) {},                // the hour and weather of the zone, as ids, null: not known. Show both: it is
//                                                     //   what people in the story speak of (scene-weather.js does it). part: 0, 1 or 2,
//                                                     //   the third of that hour it is; not given: not known
//     onSettings(mouse) {},                                // open just the scene's settings (not the full set of onOpen pages).
//     onSettingsMenu(on) {},                          // hide your own button only when this shell confirms the menu entry.
//     onOpen(what) {},                                // the player chose your 'map', 'quests', 'bag', 'skills', 'places',
//                                                     //   'weather' or 'settings' in the shell's menu
//     onGuide(on) {},                                 // whether the player wants to see where to go next: you draw it. A
//                                                     //   shell that says this also teaches the first steps: no hints of yours
//     onInput(active) {},                             // whether the player acts in your scene now. false: a talk, the menu, the door
//                                                     //   or a question of the shell is open: do nothing with keys, mouse or fingers,
//                                                     //   let go of what is held down, do not take the focus. The world may go on
//                                                     //   (that is yours to choose). Until it is first called: false
//     onAudio({ muted }) {},                          // true: the player wants to hear nothing, so every sound of yours is off at
//                                                     //   once; keep the volumes. false: as your own settings have it. Until it is
//                                                     //   first called: false
//     onHud({ lite, map, words, goal, life, safe, swap }) {},   // the small map, the goal and the life, while one walks: you draw them,
//                                                     //   there. map: { x, y, size }, words: { x, y, w, h } in px of the window, null:
//                                                     //   not now (a talk, the name of the place); goal, life: whether
//                                                     //   they are wanted. lite: only what is needed. safe: { top, right, bottom, left },
//                                                     //   what the device cuts off, which a frame is not told. Put them away yourself
//                                                     //   in a cut scene and with a great foe; without a map draw none. swap: whether the
//                                                     //   player has left and right the other way round, as you last said it (`swapped`):
//                                                     //   a frame keeps nothing itself. Not given by a shell of before
//     onHunts(foes) {},                               // you have foes one fights in the scene itself: with what they do it here now, by your codes, as agreed
//                                                     //   on: { boar: { hp, strike, through } }: what the foe has, what your blows are counted by (a blow of ×1 takes `strike`; how
//                                                     //   many times that each of yours is, is yours: together no more than ×4 in a second),
//                                                     //   and how much of a blow of its own gets through what they wear, in percent. One that is not there
//                                                     //   (nobody signed in, a shell of before): your own numbers. Say hunt() and beaten() then
//     onLoop({ potion, sword, rest, learned, shown }) {},   // what the player has with them in the world, all of it each time any of it is another:
//                                                     //   potion: { left, heals }: how many they have, and what one gives back; say drank() then. null: nobody counts
//                                                     //     them (nobody signed in): those of your own. sword: a code agreed on, of what is in their hand, 'none':
//                                                     //     nothing, null: not known. rest: { wake, left }: beside whom of yours they wake, when they come in (null: nowhere
//                                                     //     of here), and for how many minutes more the night at the inn does them good; null: none. learned: what you
//                                                     //     said of them with learned(), of this character on whatever device; 'lessons' in it: all there is to learn.
//                                                     //     shown: who of yours has something out to be seen that they sell to this player alone. Until it is first called: nothing is known
//     onDrunk(n, ok) {},                              // of drank(n), once for each: true: it is gone from their bag, so it does them good now, however late
//                                                     //   this comes; false: it is not, and does not
//     onDark(on) {},                                  // true: the browser took your picture away; the player is told, and may have this
//                                                     //   page loaded again. Keep where they are and what they did in localStorage (in
//                                                     //   the shell it is there until the scene is left), be there again when you are
//                                                     //   built, and return true: the player is told that they will be; 'fight': that
//                                                     //   their fight begins anew. Left out, or anything else: that they begin at the start. false: it is back by itself, and
//                                                     //   they play on: forget what you kept
//     onPeople(message) {},                           // other players came, walked, went: scene-people.js makes places of it. A shell
//                                                     //   that says so also wants to know where yours is (`me`)
//     onWave() {},                                    // your player waves now, once, for about two seconds: somebody pressed the shell's
//                                                     //   button, or waveKey (this file listens for it). Turn them to whoever is nearest
//     onSit(on) {},                                   // your player sits down where they are, or gets up: the shell's button, or sitKey. Whether
//                                                     //   one can sit there is yours to say: if not, do nothing. While they sit say act: SITS
//                                                     //   (scene-people.js) in `me`; who walks, or fights, gets up
//     onPoint(who) {},                                // the player has chosen one of the others in the shell's list: 'p7' as in `people`. Light them up, for as
//                                                     //   long as this says; null: nobody
//     steps: true,                                    // that you say what the player did (`did`), so that it can teach them
//     areas: true,                                    // that one walks through several zones in you, and you say in which (`area`)
//     thumbs: true,                                   // that one plays you with both thumbs on a touch screen, and may have the sides swapped
//     hails: true,                                    // that you show a button of your own to talk to whom the player stands with, while you are
//                                                     //   played with fingers: the shell leaves out its own then. Not said, the shell's is there.
//                                                     //   Go on saying `near`: it teaches them to talk by it
//   });
//   shell?.progress(0.4);                             // while you load, up to 1
//   shell?.failed();                                  // it cannot be built (no WebGL, a file that does not come): the player gets a way out
//   shell?.near('musician'); shell?.near(null);       // whom the player stands with; as often as you like
//   shell?.at('musician', 'bench');                   // where one of them is and what they do, as a code of `spots` in the list of
//                                                     //   scenes, so that the story has them there too; null: nowhere it has a code
//                                                     //   for (on their way). Say it when they get there, and when they leave
//   if (shell?.meet('musician')) return;              // the talk key beside someone; false: not now, your own lines
//   shell?.area('mill');                              // the player walks in this one of your zones now, by its code in the list of scenes. Say it on
//                                                     //   every page of yours, before anything else, and again whenever they walk into another without a new page
//   if (shell?.follows) …                             // whether the shell goes along then, so that they can talk to people there. Not one
//                                                     //   of before: there, only where they came in
//   shell?.busy(true); shell?.busy(false);            // a cut scene begins and ends; a panel of yours is open
//   shell?.carries(true);                             // the player has something here that is gone when the page is left: the
//                                                     //   shell says so once, before it lets them go
//   shell?.swapped(true);                             // (with `thumbs`) the player chose in your settings to have left and right the other way
//                                                     //   round: the shell keeps it in this browser, and gives it back with onHud
//   shell?.hunt('boar');                              // (with `onHunts`) the player and this foe fight now: when it comes at them, or was hit. Once for each
//   shell?.beaten('boar');                            // ... and it is beaten. What it leaves is the world's to say: the shell tells the player, or
//                                                     //   nobody does. Promise nothing of your own
//   shell?.drank(n);                                  // (with `onLoop`, and a `potion`) they drank one, to the end: n is a number of yours, another each time.
//                                                     //   One at a time: onDrunk(n, …) says what came of it
//   shell?.fell();                                    // (with `onLoop`) they went down: the good of the night at the inn is over
//   shell?.learned('swing');                          // (with `onLoop`) this is learned, or was done once, and need not be again: a code of yours, a…z 0…9 - _
//   if (shell?.loops) …                               // whether the shell knows of all that: not one of before
//   shell?.me({ x, y, z, heading, act, view });       // where your player is, for others to see (scene-people.js); null: nowhere
//                                                     //   view, if you can: which way the camera looks, Math.atan2(x, z) of that way, whatever zero `heading` has.
//                                                     //   The shell alone uses it, to say on which side of the picture somebody is
//   shell?.life?.(player.life);                       // 0..100 after taking ?life= (down=here for zero), on damage and before leaving.
//                                                     //   While playing, label increases with a second argument: 'heal' (also potions),
//                                                     //   'revive' (from zero), or 'inn' (a new night). Not the onHud visibility switch.
//                                                     //   Report the current percentage, even mid-drink or again on departure.
//                                                     //   Each increase counts toward the bottle (615 HP is 100%); damage leaves the
//                                                     //   rest due. Zero clears it. On reload start at ?life=, not an old animation.
//   shell?.back([2, 1250, -830, 64]);                 // where the player is, for when the page is loaded again: four whole numbers of your own (which part of
//                                                     //   you, x, y, which way), as often as you like. They come again in your address, as ?back=2_1250_-830_64: read
//                                                     //   them as you would anything there, and begin at the beginning where they make no sense
//   shell?.did('walk'); shell?.did('talk');           // they went a step; they talked to somebody of your own (not through the shell);
//   shell?.did('quests');                             //   they opened your list of quests. Each time, not only the first
//
// Call it first, before models are loaded: a page that has not within ten seconds of its `load` event is taken for one
// that is broken, and the player is told so. Every page of a scene has to, also one without anybody to talk to (npcs: []).
// That the browser took your picture away (`webglcontextlost`) is told to the shell from here; there is nothing to call.
// F6 is the shell's: the player leaves the picture with it, for the menu button.
//
// SPDX-License-Identifier: MIT

const VERSION = 1;
const PAGE = 'p' + Math.random().toString(36).slice(2);
const nothing = () => {};

export function connectShell({ npcs = [], progress = false, acts = false, onThinking = nothing, onSpeaking = nothing, onTalk = nothing,
  onPresent = nothing, onTime = nothing, onPause = nothing, onOpen = null, onSettings = null, onSettingsMenu = null, onGuide = null, onInput = null, onAudio = null, onHud = null, onHunts = null, onPeople = null, onWave = null, onSit = null, onPoint = null, onDark = null, onLoop = null, onDrunk = nothing, steps = false, areas = false, thumbs = false, hails = false, talkKey = 'KeyE', waveKey = 'KeyG', sitKey = 'KeyX' } = {}) {
  let origin = null;
  try { origin = new URL(new URLSearchParams(location.search).get('shell')).origin; } catch { /* no shell */ }
  if (!origin || origin === 'null' || window.parent === window) return null;

  const mine = new Set(npcs);
  let port = null;
  let present = new Set();
  let open = false;
  let held = false;
  let waiting = null;                                          // met with the key still down
  let settingsShown = false;
  let busy = false;
  let carries = false;
  let beside = null;
  const spots = new Map();
  let zone = null;                                             // which of the areas the player is in
  let done = null;
  const out = new Set();                                       // the canvases whose picture went out
  let kept = false;                                            // loaded again, the scene will be where the player is; 'fight': with their fight begun anew
  let share = false;                                           // the shell wants to know where the player is
  let me = null;                                               // what it was told last, and when
  let meAt = 0;
  let backAt = -Infinity;                                      // when it was said last where to begin again
  let backTo = null;
  let broken = false;                                          // said to have failed, and no further since

  let tells = new Set();                                       // which of the newer ones this shell says by itself
  let paused = null;
  let active = null;

  const say = (message) => port?.postMessage(message);
  /** The scene is asked, and the player told, whatever comes of asking. */
  function dark(on) {
    kept = false;
    try { const said = onDark?.(on); kept = said === true || said === 'fight' ? said : false; } finally { say({ type: 'dark', on, ...(on ? { kept } : {}) }); }
  }
  function input(next) { if (next !== active) { active = next; onInput?.(next); } }
  /** An older shell does not say whether the player acts here: what it does say is as near as one can come (it says nothing of its menu). */
  function guess() { if (!tells.has('input') && paused !== null) input(!paused && !open); }

  function hear({ data }) {
    if (data === null || typeof data !== 'object') return;
    const { type, npc, on } = data;
    if (type === 'thinking' && mine.has(npc)) onThinking(npc, on === true, typeof data.act === 'string' ? data.act : null);
    else if (type === 'speaking' && mine.has(npc)) onSpeaking(npc, on === true);
    else if (type === 'present' && Array.isArray(data.npcs)) {
      present = new Set(data.npcs.filter((x) => mine.has(x)));
      onPresent([...present]);
    } else if (type === 'talk') {
      open = data.open === true;
      if (open) document.exitPointerLock?.();
      onTalk({ open, npc: open && mine.has(npc) ? npc : null, clear: typeof data.clear === 'number' ? data.clear : null });
      guess();
    } else if (type === 'time') onTime(data.phase ?? null, data.weather ?? null, ...('part' in data ? [data.part] : []));
    else if (type === 'pause') { paused = on === true; onPause(paused); guess(); } else if (type === 'input') input(data.active === true);
    else if (type === 'audio') onAudio?.({ muted: data.muted === true });
    else if (type === 'settings' && tells.has('settings')) onSettings?.(data.mouse === true);
    else if (type === 'open' && typeof data.what === 'string') onOpen?.(data.what);
    else if (type === 'guide') onGuide?.(on === true);
    else if (type === 'hunts' && data.foes !== null && typeof data.foes === 'object') onHunts?.(data.foes);
    else if (type === 'loop') { const { type: _, ...loop } = data; onLoop?.(loop); }
    else if (type === 'drunk') onDrunk(data.n, data.ok === true);
    else if (type === 'hud') { const { type: _, ...hud } = data; onHud?.(hud); }
    else if (type === 'share') { share = on === true; me = null; meAt = 0; if (!share) onPeople?.({ all: true, here: [], gone: [] }); }
    else if (type === 'wave') onWave?.();
    else if (type === 'sit') onSit?.(on === true);
    else if (type === 'point') onPoint?.(typeof data.who === 'string' ? data.who : null);
    else if (type === 'people' && Array.isArray(data.here) && Array.isArray(data.gone)) onPeople?.({ all: data.all === true, here: data.here, gone: data.gone, ...(data.hands ? { hands: data.hands } : {}) });
  }

  window.addEventListener('message', (event) => {
    if (event.source !== window.parent || event.origin !== origin) return;
    const { data } = event;
    if (data?.seed !== 'shell' || data.type !== 'hello' || data.version !== VERSION || !event.ports[0]) return;
    port?.close();
    port = event.ports[0];
    tells = new Set(Array.isArray(data.tells) ? data.tells : []);
    port.onmessage = hear;
    if (onSettings && tells.has('settings')) say({ type: 'settingsShown', on: settingsShown });
    if (zone !== null) say({ type: 'area', at: zone });
    share = false;
    if (done !== null) say({ type: 'progress', done });
    if (broken) say({ type: 'failed' });
    if (out.size) say({ type: 'dark', on: true, kept });
    if (beside !== null) say({ type: 'near', npc: beside });
    for (const [npc, spot] of spots) say({ type: 'at', npc, spot });
    if (busy) say({ type: 'busy', on: true });
    if (carries) say({ type: 'carries', on: true });
    onSettingsMenu?.(Boolean(onSettings) && tells.has('settings'));
  });
  window.addEventListener('keydown', (e) => {
    if (e.key === 'F6') { e.preventDefault(); e.stopImmediatePropagation(); say({ type: 'out' }); return; }
    if (share && active !== false && !e.repeat && !e.ctrlKey && !e.metaKey && !e.altKey) {       // (whether they may is the shell's to say)
      if (e.code === waveKey && onWave) say({ type: 'wave' });
      if (e.code === sitKey && onSit) say({ type: 'sit' });
    }
    if (e.code === talkKey) { held = true; if (!e.repeat) waiting = null; }        // pressed anew: for a door perhaps, not for whom it was before
  }, true);
  window.addEventListener('keyup', (e) => {
    if (e.code !== talkKey) return;
    held = false;
    if (waiting !== null) { say({ type: 'meet', npc: waiting, held: false }); waiting = null; }
  }, true);
  // The picture is a canvas that is much of the page: one beside it that is given back is nothing the player sees
  const large = (c) => { const { width = 0, height = 0 } = c?.getBoundingClientRect?.() ?? {}; return width * height > window.innerWidth * window.innerHeight / 4; };
  window.addEventListener('webglcontextlost', ({ target }) => { if (!large(target)) return; out.add(target); dark(true); }, true);
  window.addEventListener('webglcontextrestored', ({ target }) => { if (out.delete(target) && !out.size) dark(false); }, true);
  window.addEventListener('blur', () => { held = false; waiting = null; });        // it comes up elsewhere: the shell hears that itself
  window.parent.postMessage({ seed: 'scene', type: 'ready', page: PAGE, versions: [VERSION],
    supports: ['near', ...(progress ? ['progress'] : []), ...(acts ? ['acts'] : []), ...(onOpen ? ['open'] : []), ...(onSettings ? ['settings'] : []), ...(onGuide ? ['guide'] : []), ...(steps ? ['steps'] : []), ...(onInput ? ['input'] : []), ...(onAudio ? ['audio'] : []), ...(onHud ? ['hud'] : []), ...(areas ? ['areas'] : []), ...(thumbs ? ['thumbs'] : []), ...(hails ? ['hails'] : []), ...(onHunts ? ['hunts'] : []), ...(onPeople ? ['people'] : []), ...(onWave ? ['wave'] : []), ...(onSit ? ['sit'] : []), ...(onPoint ? ['point'] : []), ...(onLoop ? ['loop'] : [])] }, origin);

  return {
    /** The player wants to talk to `npc`. False: not through the shell now; use your own lines. */
    meet(npc) {
      if (busy || open || !present.has(npc)) return false;
      say({ type: 'meet', npc, held });
      waiting = held ? npc : null;
      return true;
    },
    near(npc) { const next = mine.has(npc) ? npc : null; if (next !== beside) { beside = next; say({ type: 'near', npc: next }); } },
    at(npc, spot) { const next = spot ?? null; if (mine.has(npc) && next !== (spots.get(npc) ?? null)) { if (next === null) spots.delete(npc); else spots.set(npc, next); say({ type: 'at', npc, spot: next }); } },
    area(code) { if (code !== zone) { zone = code; say({ type: 'area', at: code }); } },
    settingsShown(on) { if (onSettings && settingsShown !== Boolean(on)) { settingsShown = Boolean(on); if (tells.has('settings')) say({ type: 'settingsShown', on: settingsShown }); } },
    busy(on) { if (busy !== Boolean(on)) { busy = Boolean(on); say({ type: 'busy', on: busy }); } },
    carries(on) { if (carries !== Boolean(on)) { carries = Boolean(on); say({ type: 'carries', on: carries }); } },
    progress(share) { const next = Math.min(1, Math.max(0, share)); if (next !== done) { done = next; broken = false; say({ type: 'progress', done }); } },
    failed() { broken = true; say({ type: 'failed' }); },
    /** Where the player is, in metres and radians; act: 0 stands, 1 walks, 2 runs, 3 fights, 4 talks, 6 sits. That they wave is the shell's to add. It is sent when it changed, at most five times a second; that they stand, at once. */
    me(at) {
      if (!share) return;
      const part = (angle, of) => Math.round(((angle / (Math.PI * 2)) % 1 + 1) * of) % of;
      const next = at === null ? null : [Math.round(at.x * 100), Math.round(at.y * 100), Math.round(at.z * 100), part(at.heading, 256), Math.round(at.act), Number.isFinite(at.view) ? part(at.view, 32) : null];
      const same = me !== null && next !== null && next.every((v, i) => v === me[i]);
      if (same || (me === null && next === null)) return;
      const now = performance.now();
      if (next !== null && me !== null && next[4] === me[4] && now - meAt < 195) return;
      me = next; meAt = now;
      say({ type: 'me', at: next && next.slice(0, 5), ...(next?.[5] == null ? {} : { view: next[5] }) });
    },
    /** Where to begin when the page is loaded again: four whole numbers of your own. Sent when they changed (else every ten seconds), at most once in two seconds (call it as they walk, and again where they stand: what came too soon is not kept); `now`: at once. */
    back(at, now = false) {
      const time = performance.now();
      const same = backTo !== null && time - backAt < 10000 && at.every((v, i) => v === backTo[i]);      // (now and then again: the shell may not have been keeping any)
      if (!port || same || (!now && time - backAt < 2000)) return;       // (no shell yet: it is said again)
      backTo = [...at]; backAt = time;
      say({ type: 'back', at: backTo });
    },
    life(value, cause) {
      if (Number.isFinite(value) && value >= 0 && value <= 100) say({ type: 'life', value, cause });
    },
    get sharing() { return share; },
    did(what) { say({ type: 'did', what }); },
    hunt(foe) { say({ type: 'hunt', foe }); },
    beaten(foe) { say({ type: 'beaten', foe }); },
    drank(n) { say({ type: 'drank', n }); },
    fell() { say({ type: 'fell' }); },
    learned(what) { say({ type: 'learned', what }); },
    swapped(on) { say({ type: 'swapped', on: Boolean(on) }); },
    present: (npc) => !busy && present.has(npc),
    get open() { return open; },
    get loops() { return tells.has('loop'); },
    get follows() { return tells.has('areas'); },
  };
}
