// For a scene: where the other players are, picture by picture. Copy this file beside scene-port.js if you want to show
// them; it needs nothing else. You draw them: this only says where each of them is now, between what was heard of them.
//
//   import { createPeople } from './scene-people.js';
//   const people = createPeople();
//   const shell = connectShell({ …, onPeople: (message) => people.hear(message) });
//   // each picture, where your own player is (metres; heading in radians; act: 0 stands, 1 walks, 2 runs, 3 fights, 4 talks, SITS; nothing else),
//   // or nothing when others cannot be there (a cut scene, a page of your own). As often as you like: it is sent when it is time
//   shell?.me({ x, y, z, heading, act });   shell?.me(null);
//   for (const p of people.now()) {}        // { who, look, hand, x, y, z, heading, act, sits, speed, fresh }: who: 'p7'. look: 0…7, always the same for
//                                           //   one character: a colour, say. fresh: 0…1, how far they have come in or gone out: fade with it.
//                                           //   hand: what they hold, as `sword` of onLoop (scene-port.js); it may change. null: not known
//                                           //   act: as above, and WAVES (5) for about two seconds, also while they walk. One you do not know: 0
//                                           //   sits: they sit on the ground, also while they wave from there (act is WAVES then)
//
// They are drawn DELAY_MS late, so that there is nearly always a next place to walk to. Is there none, they go on for a
// moment and then stand. A long way at once is a gate, not a run: they are gone here and there again.
// They are pictures: walk through them, let nobody be shut in by them, and never decide anything by where they are.
// What you get says nothing of who they are, and it is told to you for drawing alone.
//
// SPDX-License-Identifier: MIT

export const WAVES = 5, SITS = 6;
export const DELAY_MS = 420;            // two pictures of the server (200 ms each), and a little for the way
const ON_MS = 250;                      // so long somebody goes on who is not heard of
const HOLD_MS = 450;                    // longer apart: they stood until shortly before the later one
const STEP_MS = 200;
const MAX_SPEED = 10;                   // metres per second, for prediction only
const GATE = 9;                         // metres between two places: not walked
const FADE_MS = 500;
const TURN = Math.PI * 2;
const NEAR = 0.05;                      // metres: nearer than that they have not moved
const angle = (a) => a - TURN * Math.round(a / TURN);

export function createPeople({ delay = DELAY_MS, clock = () => performance.now(), most = 50 } = {}) {
  const all = new Map();                                       // who → { who, look, hand, at: [{ t, x, y, z, h, act, sits }], came, gone }

  function put(p, s) {
    const last = p.at.at(-1);
    if (last && s.t <= last.t) s.t = last.t + 1;
    s.sits = s.act === SITS || (s.act === WAVES && last?.sits === true && Math.hypot(s.x - last.x, s.z - last.z) < NEAR);
    if (last && s.t - last.t > HOLD_MS) p.at.push({ ...last, t: s.t - STEP_MS, act: last.act < 3 ? 0 : last.act });        // (who fights, talks, waves or sits on the spot does so until then)
    p.at.push(s);
    if (p.at.length > 12) p.at.splice(0, p.at.length - 12);
  }

  return {
    /** What the shell said (onPeople). */
    hear({ all: anew = false, here = [], gone = [], hands = {} }) {
      const now = clock();
      const left = new Set(anew ? all.keys() : gone);
      for (const [who, x, y, z, turn, act, age, look] of here) {
        left.delete(who);
        let p = all.get(who);
        if (p && p.gone !== null) { all.delete(who); p = null; }
        if (!p) { if (all.size >= most) continue; all.set(who, p = { who, look, hand: null, at: [], came: now, gone: null }); }
        put(p, { t: now - Math.min(1000, Math.max(0, age)), x: x / 100, y: y / 100, z: z / 100, h: turn / 256 * TURN, act });
      }
      for (const [who, hand] of Object.entries(hands)) { const p = all.get(who); if (p) p.hand = hand; }
      for (const who of left) { const p = all.get(who); if (p) p.gone ??= now; }
    },
    clear() { all.clear(); },
    get size() { return all.size; },
    /** Everybody to be drawn, as they are now. */
    now() {
      const now = clock(), t = now - delay, out = [];
      for (const p of all.values()) {
        if (p.gone !== null && now - p.gone > FADE_MS) { all.delete(p.who); continue; }
        while (p.at.length > 2 && p.at[1].t <= t) p.at.shift();
        const [a, b] = p.at;
        let { x, y, z, h, act, sits } = a, speed = 0;
        let fresh = Math.min(1, (now - p.came) / FADE_MS);
        if (b && t > a.t) {
          const far = Math.hypot(b.x - a.x, b.z - a.z), k = (t - a.t) / (b.t - a.t);
          if (far > GATE) {
            fresh = Math.min(fresh, k < 1 ? Math.abs(1 - 2 * k) : 1);
            if (k >= 0.5) ({ x, y, z, h, act, sits } = b);
          } else {
            // Pictures may arrive together. Use at least one server step to estimate speed.
            const step = Math.max(b.t - a.t, STEP_MS, far * 1000 / MAX_SPEED);
            const moving = b.act !== 0 && b.act !== 4 && !b.sits;
            const over = k > 1 && moving ? Math.min(ON_MS, t - b.t) / step : 0;
            const u = Math.min(1, k) + over;
            x += (b.x - a.x) * u; y += (b.y - a.y) * Math.min(1, u); z += (b.z - a.z) * u;
            h = angle(a.h + angle(b.h - a.h) * Math.min(1, k));
            ({ act, sits } = b);
            if (sits && k < 1 && far > NEAR) { act = a.act === 2 ? 2 : 1; sits = false; }          // (they sit down once they are there)
            speed = k < 1 || (moving && t - b.t < ON_MS) ? far / step * 1000 : 0;
            if (k > 1 && speed === 0) act = act < 3 ? 0 : act;
          }
        }
        if (p.gone !== null) fresh = Math.min(fresh, 1 - (now - p.gone) / FADE_MS);
        out.push({ who: p.who, look: p.look, hand: p.hand, x, y, z, heading: angle(h), act, sits, speed, fresh });
      }
      return out;
    },
  };
}
