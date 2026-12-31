// What a scene is told of its player's things in the world (`play.loop` of the server): how many potions there are, what is in their hand, the night at the
// inn, what they have learned; and what it says of them: one is drunk, they went down, this is learned. What counts is the server's. Whoever is not
// signed in plays the same, and nobody counts what they drink; what they learned is kept in this browser. No elements.

import { uuid4 } from '../../web/src/util.js';

const LEARNED = 'seed.shell.learned';                          // a list of codes: what whoever is not signed in has learned
export const LESSONS = 'lessons';                              // all there is to learn (the server has the same word for who was here before it asked)
export const BEFORE = 'before';                                // (likewise: they were here before)
export const GREETED = 'greeted';                              // they heard what the list of scenes has to say to them once (`greets`)
const MOST = 24;
const AGAIN_MS = [500, 1000, 2000, 4000];                      // between two tries
const LONG_MS = 9 * 60000;                                     // so long something is said again (longer than any turn takes; the server knows a drink again for an hour)
const LATER = new Set(['turn_in_progress', 'server_busy', 'world_paused', 'rate_limited', 'maintenance', 'offline', 'not_ready', 'no_answer']);
const CODE = /^[a-z0-9][a-z0-9_-]{0,23}$/;
export const isLearned = (what) => typeof what === 'string' && CODE.test(what);

/** `here`: what was learned on this page, whoever it is (shell.js begins it anew with another player's scene). `signed()`: true, false, or null: not known yet, or nothing of them is. `code(name)`: whom of the scene
 *  the world calls so, or null. `held(name)`: the code of what is in a hand, or null. `shown(flags)`: whose goods are out, of the scene's. `tell(message)`: as things stand. */
export function createLoop({ bridge, here, signed, code, held, shown, fields = () => ({}), canShow = () => [], tell, logError = (text) => console.error('[shell]', text), storage = null, signal, newId = uuid4, now = () => Date.now(), wait = (ms) => new Promise((r) => { setTimeout(r, ms); }), later = (fn, ms) => setTimeout(fn, ms), forget = (t) => clearTimeout(t) }) {
  let base; // Last message without area-specific extras, for a crossing while updates are on hold.
  let of = null;                                              // the last the server said, and until when the night does them good
  let until = 0;
  let restT = null;
  let over = null;                                            // the night they went down after, whether the server has heard of it or not
  let owed = 0;                                               // drunk, and not gone from the bag yet
  let asking = false;                                         // one is being taken from it: what there is is told after that
  let line = Promise.resolve();                               // one after another
  const saying = new Set();                                   // learned, and said to the server on this page

  function device() {
    try { const all = JSON.parse(storage?.getItem(LEARNED) ?? '[]'); return Array.isArray(all) ? all.filter(isLearned).slice(0, MOST) : []; } catch { return []; }
  }
  function keep(all) { try { if (all.length) storage?.setItem(LEARNED, JSON.stringify(all.slice(-MOST))); else storage?.removeItem(LEARNED); } catch { /* it holds for this page */ } }

  function draw() {
    const known = signed();
    if (known === null || asking || signal.aborted) return;   // (what the scene has heard holds until it is known)
    const state = known ? bridge.state : null;
    const loop = state?.loop;
    const ready = loop ? canShow(state) : [];
    if (loop?.rest !== of?.rest) { until = loop?.rest ? now() + loop.rest.left * 60000 : 0; }
    of = loop;
    const left = loop?.rest && loop.rest.night === over ? 0 : Math.max(0, Math.ceil((until - now()) / 60000));
    forget(restT);
    restT = left ? later(draw, Math.min(until - now(), 60000) + 50) : null;
    const guest = known && !loop ? [] : device();             // (learned before they signed in, here or on a page before: it is theirs, once the server has it)
    base = { type: 'loop',
      potion: loop?.potion ? { left: Math.max(0, loop.potion.left - owed), heals: loop.potion.heals } : null,
      sword: typeof loop?.hand === 'string' ? held(loop.hand) : null,
      rest: loop?.rest ? { wake: loop.rest.zone === state.zone?.id ? code(loop.rest.npc) : null, left, night: loop.rest.night } : null,
      learned: [...new Set([...(known ? loop?.learned ?? [LESSONS] : []), ...guest, ...here])],
      ...(ready.length && { canShow: ready }),
      shown: loop ? shown(state.flagsIn) : [] };
    tell({ ...base, ...(state && fields(state.flagsIn)) });
    if (!loop) return;
    if (guest.some((what) => loop.learned.includes(what))) keep(guest.filter((what) => !loop.learned.includes(what)));        // (not before the server has it)
    for (const what of new Set([...guest, ...here])) if (!loop.learned.includes(what)) say(what);
  }

  /** Say something that counts once however often it is said, until the server has it: whether it has. `busy()`: a turn of theirs is written, and it has to wait for that. `refused(err)`: it does not take it. */
  async function insist(send, busy = () => {}, refused = () => {}) {
    const began = now();
    for (let n = 0; now() - began < LONG_MS && !signal.aborted; n += 1) {
      try { await send(); return true; } catch (err) {
        if (err?.writeReceived) { bridge.locate(); return true; } // Only the bag read failed.
        if (!err?.network && !LATER.has(err?.code)) { refused(err); return false; }
        if (err.code === 'turn_in_progress') busy();
        await wait(Math.max((err.retryAfter ?? 0) * 1000, AGAIN_MS[Math.min(n, AGAIN_MS.length - 1)]));
      }
    }
    return false;
  }
  function say(what) {
    if (saying.has(what)) return;
    saying.add(what);                                         // (one it does not take is not said again on this page)
    // (no more are kept: for this page it holds, on the next it is new again. That is for whoever makes the scenes to know, not for the player)
    insist(() => bridge.learned(what), undefined, (err) => { if (err?.code === 'too_many') logError(`learned: too_many, "${what}" is not kept`); }).then(draw);
  }
  signal.addEventListener('abort', () => forget(restT), { once: true });

  return {
    draw,
    crossed() { if (base && !signal.aborted && (asking || signed() === null)) tell(base); },
    /** The scene says that its player drank one. `answer(ok)`, once: whether it does them good. While a turn of theirs is written it does at once, and is gone from the bag as soon
     *  as that is over: the same drink said again takes no other. */
    async drank(answer, settled = () => {}) {
      if ((bridge.state.loop?.potion?.left ?? 0) <= owed) { answer(false); return; }
      const id = newId();
      let heals = bridge.state.loop.potion.heals; // Older servers only list the amount before a drink.
      let told = false;
      const tellOnce = (ok, provisional = false) => { if (!told) { told = true; answer(ok, provisional); } };
      owed += 1;
      draw();
      await (line = line.then(async () => {
        const ok = await insist(async () => { asking = true; try { heals = await bridge.drink(id) ?? heals; } finally { asking = false; } }, () => tellOnce(true, true));
        owed -= 1;
        if (!signal.aborted) settled(ok ? heals : 0, told);
        tellOnce(ok);
        draw();
      }));
    },
    async fell() {
      const night = of?.rest?.night;
      if (!night || night === over || until <= now()) return;
      over = night;
      draw();
      await insist(() => bridge.fell(night));
    },
    /** The night at an inn that still does them good ({ npc, zone, … }), or null. */
    get rest() { return of?.rest && of.rest.night !== over && until > now() ? of.rest : null; },
    /** Which of the two lines of the list (`greets`) this character is still to hear: 'back', 'bag', or null: none, or not known. */
    get greets() { const all = signed() === true ? bridge.state.loop?.learned : null; return !all || all.includes(GREETED) || here.has(GREETED) ? null : all.includes(BEFORE) ? 'back' : 'bag'; },
    learned(what) {
      if (here.has(what) || here.size >= MOST) return;
      here.add(what);
      if (signed() === false) keep([...new Set([...device(), what])]);
      draw();
    },
  };
}
