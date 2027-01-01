// Foes that are fought in the scene itself, as it happens (`foes` of the list of scenes). The fight is the scene's; what they leave is the server's to
// give: it is told when one began and when it is over, and says what the player has of it. Whoever is not signed in, or plays where the world leaves
// nothing, plays the same and is told nothing. No elements.

const HELD = 3;                         // begun and not beaten yet (the server keeps as many, and lets the oldest go)
const OWED = 12;                        // beaten and not told yet: more than that nobody beats meanwhile
const GOOD_MS = 9.5 * 60000;            // so long one that began is good for: a little less than the server says (ten minutes), whose clock is another
const AGAIN_MS = 3000;                  // after an answer that did not come, when the server does not say how long to wait
const MOST_MS = 30000;                  // ... longer each time, and no longer than this
const FIRST = 3;                        // so many times a beginning may fail before the player's way on is not held up for it any more
const MINUTE = 60000;
const BEGUN = 24;                       // in a minute, whatever a scene says (the server has 30 for everybody) ...
const EARLY = 12;                       // ... and so many of them before a foe is beaten: the rest is for those that are
const LOOK_MS = 60000;                  // a foe that leaves nothing more today: the server is asked no sooner whether it does again,
const REMIND_MS = 5 * 60000;            // and the player told no sooner again
const LATER = new Set(['hunt_too_soon', 'turn_in_progress', 'server_busy', 'world_paused', 'rate_limited', 'maintenance', 'offline', 'not_ready']);

/**
 * `got({ got, left, bag }, last)`: what a foe left, in the server's words, and the bag as that answer has it; `last`: its name, when that was the last of today. `enough(name)`: it leaves nothing more today.
 * `zone()`: where the player's character is. The server gives what a foe leaves by the zone the fight began in: one that began in another zone is no other's of the same name.
 * `falls`: name → so many ms its end takes in the scene: until then nothing at all is said of it. What it left is asked for at once all the same.
 */
export function createHunts({ bridge, zone = () => null, got, enough, signal, logError = (text) => console.error('[shell]', text), falls = new Map(), now = () => Date.now(), wait = (ms) => new Promise((r) => { setTimeout(r, ms); }) }) {
  let held = [];                                              // { name, zone, at, id }: a promise of the id, null when it was not to be had
  let owed = 0;
  let line = Promise.resolve();                               // one after another
  let begun = [];                                             // when each began, of the last minute
  const none = new Map();                                     // [zone, name] → when it ran out, which /me said so and when the player was told
  let early = 0;                                              // beaten, and their beginning is still to be asked for
  const of = (name) => bridge.state.hunts?.get(name) ?? null;
  const lately = () => { begun = begun.filter((t) => t > now() - MINUTE); return begun.length; };

  function ask(name) { begun.push(now()); return bridge.hunt(name); }
  async function turn() { while (lately() >= BEGUN && !signal.aborted) await wait(begun[0] + MINUTE - now()); }
  /** What there is to say of one that was beaten then: at once, or when its end is over. */
  function say(name, beatenAt, what) {
    const rest = (falls.get(name) ?? 0) - (now() - beatenAt);
    if (rest > 0) wait(rest).then(() => { if (!signal.aborted) what(); }); else what();
  }
  /** `began()`: whether its beginning was asked for: called once, as soon as that is settled, or is not to be waited for. */
  async function claim(name, one, began, beatenAt, where) {
    const key = JSON.stringify([where, name]);
    const here = () => zone() === where;
    function full() {
      const last = { at: now(), by: here() ? bridge.state.hunts : null, said: none.get(key)?.said };
      none.set(key, last);
      return last;
    }
    function tellNone(last) {
      if (!here() || (last.said !== undefined && now() - last.said < REMIND_MS)) return;
      last.said = now();
      say(name, beatenAt, () => { if (here()) enough(name); });
    }
    function tell(left) {
      if (left && !left.got && !left.left) { tellNone(full()); return; }
      const out = here() && of(name)?.left === 0;
      if (out) {
        const last = full();
        if (left) last.said = now(); else tellNone(last);
      } else none.delete(key);
      if (left) say(name, beatenAt, () => got(left, out && here() ? name : null, name, now() - beatenAt));
    }
    let id = await (one?.id ?? null);
    if (id !== null) began();
    const until = (one?.at ?? now()) + GOOD_MS;               // (one that begins anew has no longer than what is left)
    let unsure = false;                                       // it was asked for what this one left, and may have been given it
    let failed = 0;
    while (now() < until && !signal.aborted) {
      if (bridge.state.status !== 'ready') { await wait(AGAIN_MS); continue; }        // (cut off: nothing is asked)
      let asked = false;
      let pause = 0;
      try {
        if (id === null) {                                    // (its beginning did not come through: it begins now, and is over a moment later)
          if (!here()) return;
          const last = none.get(key);
          if (last && now() - last.at < LOOK_MS && (last.by === bridge.state.hunts || !of(name)?.left)) { tellNone(last); return; }
          await turn();
          if (signal.aborted || zone() !== where) return;       // (they went on, and what begins now would be of there)
          id = await ask(name);
          began();
        }
        asked = true;
        const left = await bridge.huntWon(id);
        if (!signal.aborted) tell(left);
        return;
      } catch (err) {
        if (signal.aborted) return;
        const { code } = err ?? {};
        if (code === 'hunt_enough') { tellNone(full()); return; }
        if (code === 'hunt_gone') {
          // The server knows nothing of it (any more). Was it perhaps given already, a new one would give it twice: what the player has is read, and that is all
          if (unsure) { await bridge.locate().catch(() => {}); return; }
          id = null;
          if ((failed += 1) === 1) continue;
        } else if (!err?.network && !LATER.has(code) && !(code === 'no_answer' && !asked)) return;        // (no_answer: one began, and which was lost on the way: another does as well)
        else if (code === 'hunt_too_soon') { unsure = false; failed = 0; pause = (err.retryAfter ?? 1) * 1000; }
        else { failed += 1; if (asked && (err.network || code === 'server_busy')) unsure = true; }
        if (failed >= FIRST) began();
        await wait(pause || Math.max((err.retryAfter ?? 0) * 1000, Math.min(MOST_MS, AGAIN_MS * 1.5 ** (failed - 1))));
      }
    }
  }

  return {
    /** The scene says that a fight with this foe began. */
    began(name) {
      if (!of(name)?.left || lately() >= EARLY) return;
      held = held.filter((x) => now() - x.at < GOOD_MS);
      const here = zone();
      if (held.length >= HELD) { if (held.some((x) => x.name === name && x.zone === here)) return; held.shift(); }      // (one that ran away left its own behind: that does for the next)
      held.push({ name, zone: here, at: now(), id: ask(name).catch((err) => {
        if (!signal.aborted && !err?.network && !LATER.has(err?.code) && err?.code !== 'hunt_enough') logError(`hunt: ${err?.code ?? err?.name ?? 'unknown'}`);
        return null;
      }) });
    },
    /** ... and that it is over: they beat it. */
    beaten(name) {
      if (!of(name) || owed >= OWED) return;
      const here = zone();
      const one = held.find((x) => x.name === name && x.zone === here && now() - x.at < GOOD_MS);
      held = held.filter((x) => x !== one);
      owed += 1;
      early += 1;
      let waits = true;
      const began = () => { if (waits) { waits = false; early -= 1; } };
      const beatenAt = now();
      line = line.then(() => claim(name, one, began, beatenAt, here)).finally(() => { owed -= 1; began(); });
    },
    /** Somebody was beaten where the player's character is, and that is still to be said there: the server knows only of whom is where they are (walk.js). */
    get early() { return early > 0 && !signal.aborted; },
    /** What the scene is told of them: `foes` is code → name, of the area the player is in. */
    numbers(foes) {
      return Object.fromEntries([...foes].flatMap(([code, name]) => { const one = of(name); return one ? [[code, { hp: one.hp, strike: one.strike, through: one.through }]] : []; }));
    },
  };
}
