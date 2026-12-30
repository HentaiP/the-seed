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
//     onPresent(npcs) {}, onTime(phase, weather) {}, onPause(on) {},
//     onOpen(what) {},                                // the player chose your 'map', 'quests', 'bag', 'skills', 'places',
//   });                                               //   'weather' or 'settings' in the shell's menu
//   shell?.progress(0.4);                             // while you load, up to 1
//   shell?.failed();                                  // it cannot be built (no WebGL, a file that does not come): the player gets a way out
//   shell?.near('musician'); shell?.near(null);       // whom the player stands with; as often as you like
//   if (shell?.meet('musician')) return;              // the talk key beside someone; false: not now, your own lines
//   shell?.busy(true); shell?.busy(false);            // a cut scene begins and ends
//   shell?.carries(true);                             // the player has something here that is gone when the page is left: the
//                                                     //   shell says so once, before it lets them go
//
// Call it first, before models are loaded: a page that has not within ten seconds of its `load` event is taken for one
// that is broken, and the player is told so. Every page of a scene has to, also one without anybody to talk to (npcs: []).
// F6 is the shell's: the player leaves the picture with it, for the menu button.
//
// SPDX-License-Identifier: MIT

const VERSION = 1;
const nothing = () => {};

export function connectShell({ npcs = [], progress = false, acts = false, onThinking = nothing, onSpeaking = nothing, onTalk = nothing,
  onPresent = nothing, onTime = nothing, onPause = nothing, onOpen = null, talkKey = 'KeyE' } = {}) {
  let origin = null;
  try { origin = new URL(new URLSearchParams(location.search).get('shell')).origin; } catch { /* no shell */ }
  if (!origin || origin === 'null' || window.parent === window) return null;

  const mine = new Set(npcs);
  let port = null;
  let present = new Set();
  let open = false;
  let held = false;
  let waiting = null;                                          // met with the key still down
  let busy = false;
  let carries = false;
  let beside = null;
  let done = null;
  let broken = false;                                          // said to have failed, and no further since

  const say = (message) => port?.postMessage(message);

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
    } else if (type === 'time') onTime(data.phase ?? null, data.weather ?? null);
    else if (type === 'pause') onPause(on === true);
    else if (type === 'open' && typeof data.what === 'string') onOpen?.(data.what);
  }

  window.addEventListener('message', (event) => {
    if (event.source !== window.parent || event.origin !== origin) return;
    const { data } = event;
    if (data?.seed !== 'shell' || data.type !== 'hello' || data.version !== VERSION || !event.ports[0]) return;
    port?.close();
    port = event.ports[0];
    port.onmessage = hear;
    if (done !== null) say({ type: 'progress', done });
    if (broken) say({ type: 'failed' });
    if (beside !== null) say({ type: 'near', npc: beside });
    if (busy) say({ type: 'busy', on: true });
    if (carries) say({ type: 'carries', on: true });
  });
  window.addEventListener('keydown', (e) => {
    if (e.key === 'F6') { e.preventDefault(); e.stopImmediatePropagation(); say({ type: 'out' }); return; }
    if (e.code === talkKey) { held = true; if (!e.repeat) waiting = null; }        // pressed anew: for a door perhaps, not for whom it was before
  }, true);
  window.addEventListener('keyup', (e) => {
    if (e.code !== talkKey) return;
    held = false;
    if (waiting !== null) { say({ type: 'meet', npc: waiting, held: false }); waiting = null; }
  }, true);
  window.addEventListener('blur', () => { held = false; waiting = null; });        // it comes up elsewhere: the shell hears that itself
  window.parent.postMessage({ seed: 'scene', type: 'ready', versions: [VERSION],
    supports: ['near', ...(progress ? ['progress'] : []), ...(acts ? ['acts'] : []), ...(onOpen ? ['open'] : [])] }, origin);

  return {
    /** The player wants to talk to `npc`. False: not through the shell now; use your own lines. */
    meet(npc) {
      if (busy || open || !present.has(npc)) return false;
      say({ type: 'meet', npc, held });
      waiting = held ? npc : null;
      return true;
    },
    near(npc) { const next = mine.has(npc) ? npc : null; if (next !== beside) { beside = next; say({ type: 'near', npc: next }); } },
    busy(on) { if (busy !== Boolean(on)) { busy = Boolean(on); say({ type: 'busy', on: busy }); } },
    carries(on) { if (carries !== Boolean(on)) { carries = Boolean(on); say({ type: 'carries', on: carries }); } },
    progress(share) { const next = Math.min(1, Math.max(0, share)); if (next !== done) { done = next; broken = false; say({ type: 'progress', done }); } },
    failed() { broken = true; say({ type: 'failed' }); },
    present: (npc) => !busy && present.has(npc),
    get open() { return open; },
  };
}
