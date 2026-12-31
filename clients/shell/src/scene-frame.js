// The frame a scene runs in, and the only way it can be heard. The scene is another site's program and may be written
// against us: it is in a sandbox, only its own window is listened to, it speaks through one port, and one that does not
// stop talking is taken off the page.
//
// Without allow-same-origin the scene has no origin: no cookie, no storage and no service worker that would outlast the
// page, wherever it is served from. Its files are loaded with CORS (Access-Control-Allow-Origin: *).

import { TELLS, VERSION, readMessage, readReady } from './protocol.js';

export const SANDBOX = 'allow-scripts allow-pointer-lock';
export const ALLOW = "autoplay; gamepad; picture-in-picture 'none'";
const PER_SECOND = 240;                 // more than this is not looked at (a scene sends one place per picture, at most 60)
const FLOOD = 3000;                     // in one second, or too many for this many seconds in a row: the scene goes
const FLOOD_SECONDS = 5;
const LOST_MS = 10000;                  // a page of the frame that is there and has not said a word: not the scene (any more). At least so long,
const SLOWER = 3;                       // and so many times what the page itself took to come: its programs come the same way
const PER_NPC = new Set(['thinking', 'speaking']);                 // one state for each of them; everything else is one state
/** Told only to a scene that says it knows it: by its own name, but for these. */
const ASKED = new Map([...['guide', ...TELLS, 'hud', 'hunts', 'people', 'wave', 'sit', 'point'].map((type) => [type, type]), ['share', 'people']]);
const PAGES_PER_MINUTE = 12;            // a scene may load itself again (a language, a graphics setting), not all the time

/**
 * `into`: the element the frame goes in. `heard(message, answer)`: a message that passed (protocol.js); `answer(message)` is for the page of the scene that said it, and for no later one. `ready(first)`: the
 * scene (or a new page of it) can be talked to. `trouble(code)`: 'slow' nothing was heard for a while (it may still
 * come), 'lost' the frame went to a page that is no scene, 'version' it speaks another one, 'flood' it was taken off.
 * `later`: nothing is loaded before the first reload().
 * `back()`: what the scene said last of where they are, for its address (back.js), or null.
 * takeOff(code) takes it off for another reason; reload() begins again at the scene's address, of the area the player is in; renew() does so in a new
 * frame: nothing the scene had is left, not what it keeps in this one while the page is open (kit/scene-storage.js).
 */
export function createSceneFrame({ into, scene, reducedMotion = false, back = () => null, life = () => null, later = false, heard, ready, trouble, slowMs = 45000, lostMs = LOST_MS, now = () => performance.now() }) {
  const over = new AbortController();
  const codes = new Set(scene.npcs.keys());
  const areas = new Set([...scene.areas?.keys() ?? []].filter((code) => code !== null));
  const foes = new Set([...scene.areas?.values() ?? []].flatMap((area) => [...area.foes?.keys() ?? []]));
  const told = new Map();                                     // what the scene was told last, for a new page of it
  let port = null;
  let supports = new Set();
  let second = 0;
  let count = 0;
  let loud = 0;
  let pages = [];
  const seen = [];
  let slow = null;
  let spoke = false;                                          // the page now said hello before it was loaded,
  let owed = false;                                           // or is loaded and has not yet
  let asked = null;                                           // since when a page of it is on its way
  let took = 0;                                               // how long the slowest of them was

  let frame;
  function build() {
    frame = document.createElement('iframe');
    frame.setAttribute('sandbox', SANDBOX);
    frame.setAttribute('allow', ALLOW);
    frame.setAttribute('referrerpolicy', 'no-referrer');
    frame.setAttribute('title', scene.title);
    frame.id = 'scene';
    frame.addEventListener('load', loaded, { signal: over.signal });
  }

  function drop() {
    if (port) { port.onmessage = null; port.close(); port = null; }
  }
  function gone(code) {
    if (over.signal.aborted) return;
    dispose();
    trouble(code);
  }

  /** Whether one more message is looked at. Counts every one, whatever it is and wherever it came in. */
  function mayBeHeard() {
    const at = Math.floor(now() / 1000);
    if (at !== second) { loud = count > PER_SECOND && at === second + 1 ? loud + 1 : 0; second = at; count = 0; }
    count += 1;
    if (count > FLOOD || loud >= FLOOD_SECONDS) { gone('flood'); return false; }
    return count <= PER_SECOND;
  }

  function onWindow(event) {
    if (event.source !== frame.contentWindow || event.source === null || event.origin !== 'null') return;
    if (!mayBeHeard()) return;
    const hello = readReady(event.data);
    if (!hello) return;
    const minute = now() - 60000;
    pages = pages.filter((t) => t > minute);
    pages.push(now());
    if (pages.length > PAGES_PER_MINUTE) { gone('flood'); return; }
    if (!hello.versions.includes(VERSION)) { gone('version'); return; }
    if (hello.page) {
      if (seen.includes(hello.page)) return;                    // a repeat cannot answer for another load
      seen.push(hello.page);
      if (seen.length > PAGES_PER_MINUTE) seen.shift();
    }
    clearTimeout(slow);
    if (owed) owed = false; else spoke = true;
    const first = port === null;
    drop();
    const channel = new MessageChannel();
    port = channel.port1;
    supports = new Set(hello.supports);
    port.onmessage = (e) => {
      if (!mayBeHeard()) return;
      const message = readMessage(e.data, codes, areas, foes);
      if (message) heard(message, (answer) => { if (port === channel.port1) channel.port1.postMessage(answer); });       // (to the page that said it: another has numbers of its own)
    };
    const tells = [...TELLS, ...(areas.size ? ['areas'] : [])].filter((type) => supports.has(type));
    frame.contentWindow.postMessage({ seed: 'shell', type: 'hello', version: VERSION, reducedMotion, ...(tells.length ? { tells } : {}) }, '*', [channel.port2]);
    for (const message of told.values()) if (knows(message)) port.postMessage(message);
    ready(first);
  }

  const knows = ({ type }) => !ASKED.has(type) || supports.has(ASKED.get(type));
  /** Tell the scene. The same thing again is not said; a new page of it hears where things stand. */
  function tell(message) {
    const key = PER_NPC.has(message.type) ? `${message.type}:${message.npc}` : message.type;
    const before = told.get(key);
    if (before && JSON.stringify(before) === JSON.stringify(message)) return;
    told.set(key, message);
    if (knows(message)) port?.postMessage(message);
  }

  /** Say something that is not a state: a new page of the scene does not hear it again. */
  function ask(message) { if (knows(message)) port?.postMessage(message); }

  function dispose() {
    if (over.signal.aborted) return;
    over.abort();
    clearTimeout(slow);
    drop();
    frame.remove();
  }

  function waitForReady(delay = Math.max(slowMs, lostMs)) {
    if (over.signal.aborted) return;
    clearTimeout(slow);
    slow = owed ? setTimeout(() => { drop(); trouble('lost'); }, Math.max(lostMs, Math.min(slowMs, SLOWER * took)))
      : setTimeout(() => trouble('slow'), delay);
  }

  function reload() {
    if (over.signal.aborted) return;
    drop();
    spoke = owed = false;
    asked = now();
    waitForReady(slowMs);
    const src = new URL(scene.area?.src ?? scene.src);         // (where the player is by now)
    const at = back();
    if (at !== null) src.searchParams.set('back', at);
    const hp = life();
    src.searchParams.delete('life');
    src.searchParams.delete('down');
    if (hp !== null) src.searchParams.set('life', String(hp));
    if (hp === 0) src.searchParams.set('down', 'here');
    frame.setAttribute('src', src.href);
    if (!frame.parentNode && later) into.append(frame);
  }

  /** A scene's page speaks while it loads or soon after; a link that led elsewhere, or a missing page, never does. */
  function loaded(event) {
    if (event.target !== frame) return;
    if (asked !== null) { took = Math.max(took, now() - asked); asked = null; }
    if (spoke) { spoke = false; return; }
    owed = true;
    waitForReady();
  }

  function renew() {
    if (over.signal.aborted) return;
    told.delete('loop');                                      // (that was of the one before)
    frame.remove();
    build();
    reload();
    if (!frame.parentNode) into.append(frame);
  }

  window.addEventListener('message', onWindow, { signal: over.signal });
  build();
  if (!later) { reload(); into.append(frame); }               // (last: the scene cannot speak before it is listened to)
  return { get frame() { return frame; }, tell, ask, supports: (name) => supports.has(name), reload, renew, waitForReady, dispose, takeOff: gone, get connected() { return port !== null; } };
}
