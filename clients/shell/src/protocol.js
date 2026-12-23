// What the shell and a scene say to each other. The scene is somebody else's program: whatever it sends is judged here,
// field by field, before anything is done with it, and what does not fit is dropped without a word. No DOM.
//
// The scene's page has no origin of its own (its frame is a sandbox without allow-same-origin), so what it says comes
// from "null" and is known by its window; what is said to it can only be addressed to '*'. That is why none of it may be
// private: codes and switches, whoever reads them.
//
// Scene → shell, on the window, once per page of the scene:
//   { seed: 'scene', type: 'ready', versions: [1], supports: ['pause', …] }
// Shell → scene, the answer, with the port everything else goes through:
//   { seed: 'shell', type: 'hello', version: 1, reducedMotion }  + MessagePort
//
// Scene → shell, on the port:
//   { type: 'near', npc }                 whom the player stands with now; null: nobody
//   { type: 'meet', npc, held }           the player wants to talk to them; held: the talk key is still down
//   { type: 'busy', on }                  a cut scene, a view from above: nobody can be talked to
//   { type: 'progress', done }            how much of the scene is there, 0…1, while it loads
//   { type: 'carries', on }               the player has something in the scene that is gone when the page is left
//   { type: 'failed' }                    it cannot be built: there is no use in waiting
//   { type: 'out' }                       the player asked with the keyboard to leave the scene (F6): for the menu button
// Shell → scene, on the port:
//   { type: 'present', npcs }             who can be walked up to; it does not say whether the player is signed in
//   { type: 'talk', open, npc, clear }    the player talks to them. The picture keeps its size; from `clear` down (a share of
//                                         its height, 0…1) the words are over it, so the face has to be above
//   { type: 'thinking', npc, on, act }    they were asked something; act: what to do meanwhile, a code of the list of scenes
//   { type: 'speaking', npc, on }         they think, have an answer nobody heard yet, or are being listened to: the scene's
//                                         own greeting is quiet, and they stay where they are, so that they are found again
//   { type: 'time', phase, weather }      ids of the hour and weather of the zone the player is in (null: not known)
//   { type: 'pause', on }                 the shell needs the player's attention, or covers the picture
//   { type: 'open', what }                the player chose one of the scene's own things in our menu (OPENS)
//
// `supports` says which of the newer ones a scene knows: 'near', 'progress', 'acts', 'open'. What it does not name is not
// offered. Never a word, a name, or an id of a player or a turn. A character is a code from the shell's own list of scenes.

export const VERSION = 1;
/** What of the scene's own the menu can open. */
export const OPENS = Object.freeze(['map', 'quests', 'bag', 'skills', 'places', 'weather', 'settings']);
const CODE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/;
const SLUG = /^[a-z0-9][a-z0-9_-]{0,39}$/;

/** A character's code as the list of scenes writes it. */
export const isCode = (value) => typeof value === 'string' && CODE.test(value);

/** An id of an hour or a weather, or null for anything else: never free text. */
export const slug = (value) => (typeof value === 'string' && SLUG.test(value) ? value : null);

const plain = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const share = (value) => (typeof value === 'number' && Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : null);

/** The scene's first message: `{ versions, supports }`, or null when it is not one. */
export function readReady(data) {
  if (!plain(data) || data.seed !== 'scene' || data.type !== 'ready' || !Array.isArray(data.versions)) return null;
  return { versions: data.versions.slice(0, 8).filter((v) => Number.isInteger(v)),
    supports: Array.isArray(data.supports) ? data.supports.slice(0, 8).filter((s) => slug(s) !== null) : [] };
}

/** A message on the port, with only the fields it may have, or null. `codes`: the characters of this scene. */
export function readMessage(data, codes) {
  if (!plain(data)) return null;
  switch (data.type) {
    case 'meet':
      return typeof data.npc === 'string' && codes.has(data.npc) ? { type: 'meet', npc: data.npc, held: data.held === true } : null;
    case 'near':
      return data.npc === null ? { type: 'near', npc: null } : typeof data.npc === 'string' && codes.has(data.npc) ? { type: 'near', npc: data.npc } : null;
    case 'out': case 'failed': return { type: data.type };
    case 'busy': case 'carries': return typeof data.on === 'boolean' ? { type: data.type, on: data.on } : null;
    case 'progress': { const done = share(data.done); return done === null ? null : { type: 'progress', done }; }
    default: return null;
  }
}
