// What the shell and a scene say to each other. The scene is somebody else's program: whatever it sends is judged here,
// field by field, before anything is done with it, and what does not fit is dropped without a word. No DOM.
//
// The scene's page has no origin of its own (its frame is a sandbox without allow-same-origin), so what it says comes
// from "null" and is known by its window; what is said to it can only be addressed to '*'. That is why none of it may be
// private: codes and switches, whoever reads them.
//
// Scene → shell, on the window, once per page of the scene:
//   { seed: 'scene', type: 'ready', page?, versions: [1], supports: ['pause', …] }
// Shell → scene, the answer, with the port everything else goes through:
//   { seed: 'shell', type: 'hello', version: 1, reducedMotion, tells? }  + MessagePort
//   tells: which of 'input', 'audio' and 'loop' this shell says by itself, and 'areas' where it goes along with the player from zone to
//   zone, of those the scene asked for; not there when it is none
//
// Scene → shell, on the port:
//   { type: 'near', npc }                 whom the player stands with now; null: nobody
//   { type: 'meet', npc, held }           the player wants to talk to them; held: the talk key is still down
//   { type: 'settingsShown', on }         hide lessons while settings are up; other input stays unchanged
//   { type: 'busy', on }                  a cut scene, a view from above: nobody can be talked to
//   { type: 'progress', done }            how much of the scene is there, 0…1, while it loads
//   { type: 'carries', on }               the player has something in the scene that is gone when the page is left
//   { type: 'failed' }                    it cannot be built: there is no use in waiting
//   { type: 'dark', on, kept }            its picture went out (the browser took the drawing back), or is there again. kept: loaded again, it has
//                                         the player where they are now; 'fight': there too, and what they fight begins anew
//   { type: 'did', what }                 the player went a step, talked to somebody of the scene's own, opened its list of quests (DIDS): for the first steps
//   { type: 'swapped', on }               the player has left and right the other way round now, chosen in the scene's own settings. Of the browser: the shell keeps it
//   { type: 'at', npc, spot }              where somebody is and what they do: a code of the list (`spots`), null when it has none for it
//   { type: 'area', at }                  of a scene of several zones: which of them the player walks in now, a code of the list (`areas`)
//   { type: 'life', value, cause? }       percentage 0..100; say separately when healing, waking or staying at the inn
//   { type: 'back', at }                  where to begin when the page is loaded again: four whole numbers that only the scene can read (back.js)
//   { type: 'hunt', foe }                 the player fights a foe of the scene, which began just now: a code of the list (`foes`)
//   { type: 'beaten', foe }               ... and beat it. Whether there is anything to be had for it, and whether the player is signed in, the scene is not told
//   { type: 'drank', n }                  (with `loop`) the player drank a potion, to the end; n: a number of the scene's, another each time
//   { type: 'fell' }                      (likewise) they went down
//   { type: 'learned', what }             (likewise) this is learned, or was done once: a code of the scene's own
//   { type: 'me', at, view }              where the player is, [x, y, z, turn, act] in whole numbers (centimetres, 1/256 of a turn), null: nowhere others
//                                         can be. Only after `share`, and only for others to see (people.js). view: which way they look, 1/32 of a turn, for this page alone: it says
//                                         on which side somebody is. Left out: no side is said
//   { type: 'wave' }                      the player wants to wave (the scene has the keys). Whether they do is ours to say
//   { type: 'sit' }                       likewise: to sit down, or get up
//   { type: 'out' }                       the player asked with the keyboard to leave the scene (F6): for the menu button
// Shell → scene, on the port:
//   { type: 'present', npcs }             who can be walked up to; it does not say whether the player is signed in
//   { type: 'talk', open, npc, clear }    the player talks to them. The picture keeps its size; from `clear` down (a share of
//                                         its height, 0…1) the words are over it, so the face has to be above
//   { type: 'thinking', npc, on, act }    they were asked something; act: what to do meanwhile, a code of the list of scenes
//   { type: 'speaking', npc, on }         they think, have an answer nobody heard yet, or are being listened to: the scene's
//                                         own greeting is quiet, and they stay where they are, so that they are found again
//   { type: 'time', phase, weather, part }      ids of the hour and weather of the zone the player is in (null: not known), and which third of
//                                         that hour it is: 0, 1, 2 (left out: not known)
//   { type: 'pause', on }                 the shell needs the player's attention, or covers the picture
//   { type: 'input', active }             whether the player acts in the scene now. False: something of ours is open (the door, a
//                                         talk, the menu, a question): nothing is to be done with keys or fingers, what is held is
//                                         let go, the focus is not taken. The world may go on. It is what the frame of another
//                                         host says with the same word
//   { type: 'audio', muted }              the player wants to hear nothing: every sound of the scene is off, at once, and no volume
//                                         is changed. False: as the scene's own settings have it, which may be silent too
//   { type: 'hunts', foes }               with what the player fights here now, by the codes of the list: { boar: { hp, strike, through } }: what the foe has, what a
//                                         blow of ×1 takes from it (the scene says how many times that each of its own is), how much of a blow of its own gets through, in percent. {}: as the scene itself has it
//   { type: 'loop', potion, sword, rest, learned, shown }     what the player has with them, by codes (loop.js). potion: { left, heals }, null: nobody counts them; sword: a code of the
//                                         list (`wields`), 'none', null: not known; rest: { wake, left, night }: beside whom they wake as they come in, how many minutes more the night
//                                         does them good, and which night it was (a few letters: others each time; nothing else is to be read in them), null: none; learned: codes of the scene's own; shown: whose goods are out for them (`goods` of the list)
//                                        optional canShow: codes of those still to see an item in the bag (`show`: item, label, words)
//   { type: 'drunk', n, ok }              what came of `drank`, once for each: whether it is gone from their bag
//   { type: 'open', what }                the player chose one of the scene's own things in our menu (OPENS)
//   { type: 'guide', on }                 whether the player wants to be shown where to go next. The scene draws it: only it knows
//   { type: 'hud', lite, map, words, goal, life, safe, swap }   what is wanted over the scene while one walks, and where there is room for it, in
//                                         px of the window (hud.js). map: { x, y, size } or null; words: { x, y, w, h } or null: nothing now;
//                                         goal, life: whether they are wanted; safe: what of each side the device cuts off;
//                                         swap: left and right the other way round, as the scene last said it (`swapped`); only to one that knows 'thumbs'
//   { type: 'share', on }                 whether to say where the player is, and to show others
//   { type: 'people', all, here, gone, hands }   hands: who → what they hold, as `sword`, of those whose it is another now (left out: of nobody). Other players: here: [who, x, y, z, turn, act, age, look] of those who moved; all: there are no others;
//                                         who: a number of this page, never a name, a code of the server's or anything that is theirs elsewhere
//   { type: 'wave' }                      their player waves now, once
//   { type: 'point', who }                whom the player has chosen in the list of those around, as in `people` (null: nobody): light them up, for as long
//   { type: 'sit', on }                   their player sits down, or gets up. Whether one can there is the scene's to say: it shows in `me`
//
//   { type: 'settings', mouse }                open the scene's settings from our menu. Independent of 'open'; 'settings' in
//                                       hello.tells confirms the entry so a scene may put its own button away.
// `supports` says which of the newer ones a scene knows: 'near', 'progress', 'acts', 'open', 'guide', 'steps' (it says 'did'), 'input', 'audio', 'hud', 'areas' (it says 'area'), 'thumbs' (one plays it with both, and it says 'swapped'), 'hails' (played with fingers it has a button of its own to talk to whom the player stands with: ours is not shown then), 'hunts' (it says 'hunt' and 'beaten'), 'people' (it draws other players), 'wave' (its player can wave), 'sit' (and sit down), 'point' (it lights up whom the list speaks of), 'loop' (it says 'drank', 'fell' and 'learned'). What it
// does not name is not offered, nor said. Never a word, a name, or an id of a player or a turn. A character is a code from the shell's own list of scenes.

import { isBack, isLife } from './back.js';
import { isLearned } from './loop.js';
import { isPlace } from './people.js';

export const VERSION = 1;
/** What is said only to a scene that knows it, and named in the hello to that scene. */
export const TELLS = Object.freeze(['input', 'audio', 'loop', 'settings']);
/** What of the scene's own the menu can open. */
export const OPENS = Object.freeze(['map', 'quests', 'bag', 'skills', 'places', 'weather', 'settings']);
/** What a scene can say that the player did. */
export const DIDS = Object.freeze(['walk', 'talk', 'quests']);
/** How many spots of one character the list may have. */
export const SPOTS = 32;
const CODE = /^[A-Za-z0-9][A-Za-z0-9_-]{0,31}$/;
const SLUG = /^[a-z0-9][a-z0-9_-]{0,39}$/;

/** A character's code as the list of scenes writes it. */
export const isCode = (value) => typeof value === 'string' && CODE.test(value);

/** An id of an hour or a weather, or null for anything else: never free text. */
export const slug = (value) => (typeof value === 'string' && SLUG.test(value) ? value : null);

const plain = (value) => value !== null && typeof value === 'object' && !Array.isArray(value);
const share = (value) => (typeof value === 'number' && Number.isFinite(value) ? Math.min(1, Math.max(0, value)) : null);

/** The scene's first message: `{ page?, versions, supports }`, or null when it is not one. */
export function readReady(data) {
  if (!plain(data) || data.seed !== 'scene' || data.type !== 'ready' || !Array.isArray(data.versions)) return null;
  return { ...(slug(data.page) && { page: data.page }), versions: data.versions.slice(0, 8).filter((v) => Number.isInteger(v)),
    supports: Array.isArray(data.supports) ? data.supports.slice(0, 32).filter((s) => slug(s) !== null) : [] };
}

/** A message on the port, with only the fields it may have, or null. `codes`: the characters of this scene; `areas`: its areas; `foes`: whom one can fight in it. */
export function readMessage(data, codes, areas = new Set(), foes = new Set()) {
  if (!plain(data)) return null;
  switch (data.type) {
    case 'meet':
      return typeof data.npc === 'string' && codes.has(data.npc) ? { type: 'meet', npc: data.npc, held: data.held === true } : null;
    case 'near':
      return data.npc === null ? { type: 'near', npc: null } : typeof data.npc === 'string' && codes.has(data.npc) ? { type: 'near', npc: data.npc } : null;
    case 'out': return { type: 'out' };
    case 'wave': case 'sit': return { type: data.type };
    case 'failed': case 'fell': return { type: data.type };
    case 'drank': return Number.isSafeInteger(data.n) ? { type: 'drank', n: data.n } : null;
    case 'learned': return isLearned(data.what) ? { type: 'learned', what: data.what } : null;
    case 'dark': return typeof data.on === 'boolean' ? { type: 'dark', on: data.on, kept: data.kept === 'fight' ? 'fight' : data.kept === true } : null;
    case 'area': return typeof data.at === 'string' && areas.has(data.at) ? { type: 'area', at: data.at } : null;
    case 'life':
      if (!isLife(data.value) || (data.cause !== undefined && !['heal', 'revive', 'inn'].includes(data.cause))) return null;
      return { type: 'life', value: data.value, ...(data.cause && { cause: data.cause }) };
    case 'back': return isBack(data.at) ? { type: 'back', at: data.at.slice() } : null;
    case 'hunt': case 'beaten': return typeof data.foe === 'string' && foes.has(data.foe) ? { type: data.type, foe: data.foe } : null;
    case 'settingsShown': case 'busy': case 'carries': case 'swapped': return typeof data.on === 'boolean' ? { type: data.type, on: data.on } : null;
    case 'at': return typeof data.npc === 'string' && codes.has(data.npc) && (data.spot === null || slug(data.spot)) ? { type: 'at', npc: data.npc, spot: data.spot } : null;
    case 'me': return data.at === null ? { type: 'me', at: null, view: null } : isPlace(data.at) ? { type: 'me', at: data.at.slice(), view: Number.isInteger(data.view) && data.view >= 0 && data.view < 32 ? data.view : null } : null;
    case 'did': return DIDS.includes(data.what) ? { type: 'did', what: data.what } : null;
    case 'progress': { const done = share(data.done); return done === null ? null : { type: 'progress', done }; }
    default: return null;
  }
}
