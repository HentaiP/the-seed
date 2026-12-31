// What is over the scene while one walks: a small map, where to go next, and the life of the player. The scene draws all three:
// only it knows them. The shell says which of them are wanted and where there is room, because it knows what of its own is
// there, and where the edge of the screen is cut off, which a frame is not told. Two densities, 'full' and 'lite', and a switch
// for each of the three. What was chosen is of the browser, not of a player.

import { el, row } from './view.js';

const KEY = 'seed.shell.hud';
export const DENSITIES = Object.freeze(['full', 'lite']);

const [EDGE, TOP, MENU, FREE, GAP] = [14, 12, 48, 16, 12];     // px: from the sides and from the top (as .round in shell.css has it), the menu button, what stays free beside it, between the map and the words
/** How the window is laid out, as shell.css has it: a phone on its side, a phone, or a desk. */
export const kindOf = (w, h) => (h <= 480 && w > h ? 'side' : w <= 700 ? 'phone' : 'desk');
const within = (x, low, high) => Math.round(Math.min(high, Math.max(low, x)));

/**
 * Where the map and the words go, in px of the window; `map`: whether one is wanted. The map is not made smaller with the
 * screen: below 96 the way on it cannot be told from the mark at its end. `end`: below it there is nothing of these. `beside`: on a phone on its side so many buttons are beside the menu's.
 */
export function layout({ w, h, safe = {}, map = true, beside = 0, mapSide = 'left' }) {
  const kind = kindOf(w, h);
  if (mapSide === 'right') return mirrored({ kind, w, safe, map, beside });
  const [x, y, right] = [Math.max(EDGE, safe.left ?? 0), Math.max(TOP, safe.top ?? 0), Math.max(EDGE, safe.right ?? 0)];
  const size = !map ? 0 : kind === 'phone' ? within(w * 0.31, 104, 136) : kind === 'side' ? within(h * 0.3, 104, 128) : within(96 + h * 0.07, 144, 200);
  const at = x + (map ? size + GAP : 0);
  const room = w - right - MENU - FREE - at - (kind === 'side' ? beside * (MENU + GAP) : 0);
  const words = { x: at, y, w: Math.max(0, Math.min(room, { phone: room, side: 340, desk: within(w * 0.3, 340, 620) }[kind])), h: Math.max(size, kind === 'desk' ? 140 : kind === 'side' ? 96 : map ? 144 : 104) };
  return { kind, map: map ? { x, y, size } : null, words, end: y + Math.max(size, words.h) };
}

/**
 * A look may have the map at the top right (look.js): the words have the left side then, and our round buttons are below the map, or,
 * on a phone on its side, in a row beside it. `buttons`: where the first of them is: from the top, and from the right. The places are those that a scene
 * without a shell takes for itself.
 */
function mirrored({ kind, w, safe, map, beside }) {
  const desk = kind === 'desk';
  const [x, y, right] = [Math.max(desk ? 32 : EDGE, safe.left ?? 0), Math.max(desk ? 28 : EDGE, safe.top ?? 0), Math.max(desk ? 32 : EDGE, safe.right ?? 0)];
  const size = desk ? 148 : 108;
  const inRow = kind === 'side' || !map;                       // (without a map the menu button is in its corner)
  const taken = right + (map ? size + GAP : 0) + (inRow ? (MENU + GAP) * (1 + (kind === 'side' ? beside : 0)) : 0);
  const words = { x, y, w: Math.max(0, Math.min(340, w - x - taken)), h: size };
  return { kind, map: map ? { x: w - right - size, y, size } : null, words, end: y + size,
    buttons: kind === 'side' ? { top: y, right: right + (map ? size + GAP : 0) } : { top: y + (map ? size + GAP : 0), right } };
}

/** `storage`: this browser's, or null. `first`: what somebody has who chose none: a density, or 'device': full, and lite where there is only a finger (scenes.js). `goal()`, `setGoal(on)`: kept elsewhere, since scenes of before have that switch alone. `swap()`: whether left and right are the other way round, null for a scene that has no use for it. */
export function createHud({ storage = null, first = 'full', touch = () => false, goal, setGoal, swap = () => null, changed = () => {} }) {
  const mine = { density: null, map: null, life: null };        // null: not chosen
  try {
    const [density, map, life] = (storage?.getItem(KEY) ?? '').split(',');
    const flag = (x) => (x === '1' ? true : x === '0' ? false : null);
    Object.assign(mine, { density: DENSITIES.includes(density) ? density : null, map: flag(map), life: flag(life) });
  } catch { /* storage blocked: for this page only */ }
  const density = () => mine.density ?? (first === 'device' ? (touch() ? 'lite' : 'full') : first);
  const shows = { map: () => mine.map ?? density() === 'full', goal, life: () => mine.life ?? true };
  function keep() {
    const flag = (x) => (x === null ? '' : x ? '1' : '0');
    try { storage?.setItem(KEY, [mine.density ?? '', flag(mine.map), flag(mine.life)].join()); } catch { /* storage blocked */ }
    changed();
  }
  /** A density is all it says: what was put away one by one before is there again, so that a press on it is always seen. */
  function choose(next) { Object.assign(mine, { density: next, map: null, life: null }); setGoal(true); keep(); }
  const turn = { map: () => { mine.map = !shows.map(); keep(); }, goal: () => { setGoal(!goal()); changed(); }, life: () => { mine.life = !shows.life(); keep(); } };

  return {
    get density() { return density(); },
    shows: (what) => shows[what](),
    /** The lines of the settings. Each says how it stands, also when another one was pressed. */
    rows() {
      const picks = [['full', 'rich', '完整'], ['lite', 'lean', '精簡']].map(([name, sign, text]) => [name, row(sign, text, { click() { choose(name); tell(); } })]);
      const switches = [['map', '小地圖'], ['goal', '目標'], ['life', '血量']].map(([what, text]) => [what, row(what, text, { side: ' ', click() { turn[what](); tell(); } })]);
      function tell() {
        for (const [name, at] of picks) { const on = density() === name; at.setAttribute('aria-pressed', String(on)); at.lastElementChild.textContent = on ? '使用中' : ''; }
        for (const [what, at] of switches) at.lastElementChild.textContent = shows[what]() ? '開' : '關';
      }
      tell();
      return [el('div', { class: 'rows-2' }, ...picks.map(([, at]) => at)), ...switches.map(([, at]) => at)];
    },
    /**
     * What the scene is told: `on`: nothing of ours is in the way. `lesson`: a first step is still to be shown, which on a small
     * screen has the place of the map, unless the player asked for the map.
     */
    message({ on, lesson = false, beside = 0, w, h, safe, mapSide = 'left' }) {
      const small = layout({ w, h, safe }).kind !== 'desk';
      const at = layout({ w, h, safe, beside, mapSide, map: shows.map() && !(small && lesson && mine.map !== true) });
      const edges = Object.fromEntries(['top', 'right', 'bottom', 'left'].map((k) => [k, safe?.[k] ?? 0]));
      return { at, tell: { type: 'hud', lite: density() === 'lite', map: on ? at.map : null, words: on ? at.words : null, goal: goal(), life: shows.life(), safe: edges, ...(swap() === null ? {} : { swap: swap() }) } };
    },
  };
}
