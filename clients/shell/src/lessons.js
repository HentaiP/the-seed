// The first steps, for whoever is here for the first time: one sentence at a time over the scene, gone as soon as it is
// done, and never again in this browser once all are done or passed over (the help has them again). Which are done is of
// the device, not of a player: nothing about anybody is kept.

import { button, el } from './view.js';

const KEY = 'seed.shell.steps';
export const LESSONS = Object.freeze(['walk', 'talk', 'quests']);

/**
 * `words(step)`: what is said, and `sign(step)`: the sign beside it, both as the guide has them (controls.js). `way()`: with what
 * the player does it now; said anew when that changes. `opens`: a new one opens as the windows do. `offers(step)`: whether the scene has it at all. `gone()`: a button of
 * it that had the focus is not there any more. `changed()`: other steps are left now. `say(text)`: to be read out.
 */
export function createLessons({ root, storage = null, words, sign = () => null, way = () => '', opens = false, offers = () => true, available = () => true, gone = () => {}, changed = () => {}, say = () => {} }) {
  let done = new Set();
  try { done = new Set((storage?.getItem(KEY) ?? '').split(',').filter((x) => LESSONS.includes(x))); } catch { /* storage blocked: for this page only */ }
  let shown = null;
  let by = null;
  let seen = false;
  const now = () => LESSONS.find((x) => !done.has(x) && offers(x)) ?? null;
  // A temporarily unavailable step waits its turn; do not mark it done or skip to the next.
  const ready = () => { const step = now(); return step && available(step) ? step : null; };
  function keep() { try { storage?.setItem(KEY, [...done].join()); } catch { /* storage blocked */ } draw(); changed(); }
  function did(step) { if (LESSONS.includes(step) && !done.has(step)) { done.add(step); keep(); } }
  /** `visible`: whether there is room for it now. */
  function draw(visible = seen) {
    seen = visible;
    const step = visible ? ready() : null;
    const had = root.contains(document.activeElement);
    root.hidden = step === null;
    if (step !== null && (step !== shown || way() !== by)) write(step);
    if (had && !(root.contains(document.activeElement) && !root.hidden)) gone();
  }
  function write(step) {
    const next = step !== shown && opens;                        // (not only because the words change)
    shown = step; by = way();
    const told = el('p', {}, sign(step), el('span', {}, ...[].concat(words(step))));
    root.replaceChildren(el('div', { class: `win${next ? ' opens' : ''}` }, el('div', { class: 'win-in' }, told,
      el('div', { class: 'skips' }, button('跳過這步', () => did(step), 'quiet'),
        LESSONS.filter((x) => !done.has(x) && offers(x)).length > 1 && button('跳過教學', () => { done = new Set(LESSONS); keep(); }, 'quiet')))));
    say(told.textContent);
  }
  return { did, draw, get pending() { return ready() !== null; }, again() { done = new Set(); shown = null; keep(); }, get step() { return root.hidden ? null : shown; } };
}
