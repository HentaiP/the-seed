// Whose the keyboard is: the scene's or ours, and nothing in between.
//
//   ours     something of ours is open (`front()`): the door, a talk, what was said, the menu, a question. The frame is
//            inert then, wherever on our page the focus is. When it is in the frame all the same the scene took it, by
//            script (a browser lets a frame do that, inert or not): it is taken back at once and counted, and a scene that
//            does it again is taken off.
//   scene's  nothing of ours is open. A press on what lies over the picture then (the menu, the talk button) borrows it
//            until that press is over.
//
// So nobody hands it over: what is open says whose it is, and an input that is seen is one that takes what is typed. The
// scene cannot close anything of ours: what it says about the talk waits until the player has left it (shell.js).
//
// Where the keys really go only the window's own focus and blur events say. Taken back while the blur is still being told,
// `document.activeElement` is the input again and the keys go to the scene all the same (measured in Chromium); so it is
// done in a task of its own, and believed when the window has said `focus`.

const GRAB_MS = 600000;                 // a theft longer ago than this is forgotten
const LIFTED_MS = 100;                  // a click comes after the finger is up: it has its say first
const FRESH_MS = 1000;                  // so soon after the frame became inert a press on it may still reach it (once): no theft

/**
 * `frame()`: the frame the scene is in now. `connected()`: there is a scene to give it to. `front()`: something of ours is
 * open. `hold()`: put the focus back on it. `stolen()`: the scene took it too often. `changed()`: `holder` is another.
 */
export function createKeyboard({ frame, connected, front, hold, stolen, changed = () => {}, now = () => performance.now() }) {
  const over = new AbortController();
  const on = (target, type, fn, capture = false) => target.addEventListener(type, fn, { signal: over.signal, capture });
  let holder = 'scene';
  let fresh = null;                                           // since when it is ours, until it was taken for the first time
  let taken = [];
  let away = false;                                           // the window was left, and has not been come back to
  frame().inert = false;

  /** To the scene. Firefox does not let a frame have it in the very task in which it was inert: then once more, in the next. */
  function give() {
    frame().focus();
    if (document.activeElement !== frame()) setTimeout(() => { if (!over.signal.aborted && holder === 'scene' && connected() && !front() && document.activeElement !== frame()) frame().focus(); }, 0);
  }
  function set(next) {
    if (over.signal.aborted) return;
    const before = holder;
    holder = next;
    frame().inert = next === 'ours';
    if (next === 'ours') { if (before !== 'ours') fresh = now(); } else if (connected()) give();
    if (before !== next) changed();
  }
  /** After anything of ours opened or closed, or a press was over: whose it is now. */
  function settle() { set(front() ? 'ours' : 'scene'); }
  /** Something of ours is used while nothing is open. */
  function borrow() { if (holder === 'scene') set('ours'); }
  /** The keys go where the keyboard is; else they are fetched back. Never called while an event of the focus is told. */
  function check() {
    if (over.signal.aborted || holder === 'scene') return;
    if (document.activeElement === frame()) {
      const at = now();
      const early = fresh !== null && at - fresh < FRESH_MS;
      fresh = null;
      if (!early) taken = [...taken.filter((t) => t > at - GRAB_MS), at];
      if (taken.length > 1) { stolen(); return; }
    } else if (!away || !document.hasFocus()) return;         // (another window is in front: then nobody has them)
    document.activeElement?.blur();                           // the same element again would be no change
    if (front()) hold(); else set('scene');
    if (holder === 'ours' && document.activeElement === frame()) frame().blur();
  }
  /** The scene is in another frame: that is as the last one was. */
  function renewed() { frame().inert = holder === 'ours'; }

  const mine = (target) => target !== frame() && target !== document.body && target !== document.documentElement;
  on(document, 'pointerdown', (e) => { if (mine(e.target)) borrow(); }, true);
  const lifted = (ms) => () => { setTimeout(() => { if (holder === 'ours' && !front()) settle(); }, ms); };
  on(document, 'pointerup', lifted(LIFTED_MS), true);
  on(document, 'contextmenu', lifted(LIFTED_MS), true);       // (where it opens at the press, no pointerup is told)
  on(document, 'pointercancel', lifted(0), true);
  on(document, 'focusin', (e) => { if (mine(e.target)) borrow(); }, true);
  on(window, 'blur', () => { away = true; setTimeout(check, 0); });
  on(window, 'focus', () => { away = false; });
  return { settle, check, renewed, dispose() { over.abort(); }, get holder() { return holder; } };
}
