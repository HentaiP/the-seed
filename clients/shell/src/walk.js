// A scene of several zones (`areas` of scenes.js): the player walks out of one and into the next, and the scene says so. Their
// character goes along, without a word, when it was with them: when it was in the zone they come from. Whoever had their
// character elsewhere is asked before it is moved, as in a scene of one zone (door.js).
//
// The scene is somebody else's program, so what it can bring about by this is little: a move between the zones that the list
// gives this very scene, and only while the player walks in it, with nothing of ours open (`may`). One move at a time, and
// not more in a minute than leaves some for the player's own: a move sets no flag, but the server lets everybody make only so many.
// No elements.

const MINUTE = 60000;
const MOVES = 8;                        // in a minute (the server has 10 for everybody)
const HOLD_MS = 2000;                   // what is still to be said where the character is goes first ...
const HOLDS = 5;                        // ... if it does not take longer than so many times that
const AGAIN_MS = 5000;                  // after one the server had no time for, when it does not say how long to wait

/**
 * `scene`: scenes.js, whose `area` is changed here and nowhere else. `bridge`: who asks the server. `may()`: whether the player
 * walks in the scene now. `came()`: they are in another area. `shut()`: the server does not let them into the zone of this one.
 * `fights()`: they are in a fight where they come from, and it keeps them there: nothing is tried again, they go back or stay behind.
 * `first()`: something is still to be said where the character is, before it goes on (hunts.js): it waits a moment for that.
 * `over()`: a move, or the look before one, is over: what is missing (player.js `need`) may be another thing now.
 */
export function createWalk({ scene, bridge, may, came = () => {}, shut = () => {}, fights = () => {}, over = () => {}, first = () => false, signal, now = () => Date.now(), after = (fn, ms) => setTimeout(fn, ms) }) {
  let said = null;                                            // the area the scene says, until it may be believed
  let along = false;                                          // their character is still to come after them
  let moving = false;
  let closed = false;                                         // it cannot come here
  let timer = null;
  let moves = [];
  let held = 0;
  const at = () => bridge.state.zone?.id ?? null;
  let from = null;
  let unconfirmed = null;     // destination of a move whose answer was lost

  function wait(ms) { timer ??= after(() => { timer = null; again(); }, ms); }
  /**
   * After a wait: where are they by now? The player may have taken them somewhere else meanwhile, in another window, and there they
   * stay. When nobody can say, nothing is sent either.
   */
  async function again() {
    if (signal.aborted) return;
    if (!along || moving) { step(); return; }
    moving = true;
    let known = false;
    try {
      if (unconfirmed !== null && bridge.state.status === 'offline') await bridge.connect();
      known = await bridge.locate();
    } catch { /* not known */ } finally { moving = false; }
    if (signal.aborted) return;
    if (along && !known) { wait(AGAIN_MS); return; }
    if (unconfirmed !== null && at() === unconfirmed) from = unconfirmed;
    unconfirmed = null;
    step();
    over();
  }
  /** What their place says of the move: they are here, or no longer where they started, and then it is the player who is asked (door.js). */
  function settle() {
    if (moving || unconfirmed !== null) return;                                       // (one that is under way may still take them somewhere)
    if (at() === scene.zone) along = closed = false; else if (at() !== from) along = false;
  }
  /** Whatever may have changed: the area, where the character is, whether a turn is over. */
  function step() {
    if (signal.aborted) return;
    if (said !== null && may()) {
      const next = scene.areas.get(said);
      said = null;
      if (next !== scene.area) {
        if (!along) { from = scene.area.zone; along = at() === from; }
        closed = false;
        scene.area = next;
        came();
      }
    }
    settle();
    if (along && !moving && timer === null) go();
  }
  async function go() {
    const { zone } = scene;
    if (bridge.state.status !== 'ready' || bridge.state.turnActive) return;      // (`state` says when that is over)
    if (first() && held < HOLDS) { held += 1; wait(HOLD_MS); return; }
    held = 0;
    // (is it no place they can go, `travel` says so without asking the server)
    moves = moves.filter((t) => t > now() - MINUTE);
    if (moves.length >= MOVES) { wait(moves[0] + MINUTE - now()); return; }
    moves.push(now());
    moving = true;
    let pause = 0;
    // (from where they were last seen, and from nowhere else: another window may take them away while this is on its way)
    try { await bridge.travel(zone, { from }); if (along) from = zone; } catch (err) {
      if (signal.aborted) return;
      if (along && (err?.network || err?.writeReceived)) unconfirmed = zone;
      if (err?.code === 'invalid_destination' && scene.zone === zone) { along = false; closed = true; shut(); }
      else if (err?.code === 'in_fight') { along = false; fights(); }
      else if (err?.code !== 'turn_in_progress' || !bridge.state.turnActive) pause = (err?.retryAfter ?? 0) * 1000 || AGAIN_MS;
    } finally { moving = false; }
    settle();
    if (pause && along) wait(pause); else step();             // (they may have walked on meanwhile, or back)
    over();
  }

  return {
    /** The scene says where the player walks: `code` of its areas. */
    hears(code) { said = code; step(); },
    step,
    /** Another player, or another character: it was not with this one. */
    forget() { said = unconfirmed = null; along = closed = false; },
    /** Their character is on its way after them, or on another way that is not over yet: nothing can be said to anybody meanwhile. */
    get along() { return along; },
    /** Nobody of this area can be talked to: the server does not let them in. */
    get closed() { return closed; },
  };
}
