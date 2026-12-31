// Where the player was, for when this page is loaded again. A scene keeps nothing itself (its frame has no storage that outlasts the page), so it
// says so in four whole numbers that mean something to it alone (protocol.js `back`), and gets the same four again, in its address, as ?back=.
// The other thing that can follow them is a percentage (createLife below).
//
// Kept in this tab, and only the last: with the zone they were in, and whose it is. It is given back where both are the same still. No elements.

const MOST = 1e8;                                              // a thousand kilometres in centimetres

/** Four whole numbers, none too large: what a scene may have kept. */
export const isBack = (at) => Array.isArray(at) && at.length === 4 && at.every((v) => Number.isSafeInteger(v) && Math.abs(v) <= MOST);

/** `storage`: this tab's, or null. `key`: of this scene. */
export function createBack({ storage = null, key }) {
  let kept = null;
  try {
    const was = JSON.parse(storage?.getItem(key) ?? 'null');
    if (isBack(was?.at) && typeof was.zone === 'string' && typeof was.who === 'string') kept = { at: was.at, zone: was.zone, who: was.who };
  } catch { /* storage blocked, or not ours */ }
  return {
    /** Whether anything is kept: then the scene waits for who is here. */
    get any() { return kept !== null; },
    /** Their character is not any more. */
    forget() { kept = null; try { storage?.removeItem(key); } catch { /* storage blocked */ } },
    /** The scene says where they are: in `zone`, and whose it is. Of nobody in particular (not signed in, no character yet) nothing is kept: the next one would be nobody in particular too. */
    hears(at, zone, who) {
      if (typeof who !== 'string') return;
      kept = { at: [...at], zone, who };
      try { storage?.setItem(key, JSON.stringify(kept)); } catch { /* storage blocked: it is known as long as this page is there */ }
    },
    /** For the address of the scene, where it begins in `zone`; null: at its beginning. `who` null or undefined: nobody in particular, or nobody can say yet. */
    of(zone, who) { return kept !== null && typeof who === 'string' && kept.zone === zone && who === kept.who ? kept.at.join('_') : null; },
  };
}

export const isLife = (value) => Number.isFinite(value) && value >= 0 && value <= 100;

// One player's life follows them between areas of the same scene. The history entry bounds what can be
// restored from storage after leaving. Both are local hints, never evidence for any server-side reward.
export function createLife({ storage, history, key, hidden = () => false }) {
  let kept = null, night, falling = null, pending = null;
  const valid = (v) => typeof v?.who === 'string' && isLife(v.value);
  try {
    const v = JSON.parse(storage?.getItem(key) ?? 'null');
    if (valid(v)) kept = isLife(v.confirmed) && v.confirmed > v.value ? { who: v.who, value: v.confirmed } : v;
  } catch { /* blocked or damaged */ }
  const cap = history?.state?.[key];
  if (valid(cap) && (!kept || (cap.who === kept.who && cap.value < kept.value))) kept = cap;
  const of = (who) => kept?.who === who && typeof who === 'string' ? kept.value : null;
  const FULL_HP = 615;
  let shown = kept?.value ?? null, owed = 0;
  function leave() {
    try { history?.replaceState({ ...history.state, [key]: kept }, ''); } catch { /* not an active document */ }
  }
  function save(who, value, fell = false) {
    // A legacy zero has no marker. New zeros explicitly distinguish a missing notice.
    kept = { who, value, ...(value === 0 && { fell: fell || falling === who }) };
    falling = null;
    try { storage?.setItem(key, JSON.stringify(kept)); } catch { /* still kept on this page */ }
    const previous = history?.state?.[key];
    if (hidden() || (previous?.who === who && previous.value < value)) leave();
  }
  function reset(value) {
    shown = value;
    owed = 0;
    pending = null;
  }
  function cancelDrink() {
    if (pending && owed < 0) reset(kept.value);
    pending = null;
  }
  return {
    get any() { return kept !== null; },
    of, leave,
    forget() { kept = null; reset(null); falling = null; leave(); try { storage?.removeItem(key); } catch { /* blocked */ } },
    begin(value, who, rest) {
      night = rest;
      reset(value);
      falling = null;
      if (value !== null && value !== of(who)) save(who, value);
      return value;
    },
    // A provisional bottle uses the same balance, negative for advances not yet confirmed.
    waitForDrink(who) { pending = of(who) > 0 ? kept : null; },
    cancelDrink,
    drank(who, heals, provisional) {
      const bottle = provisional ? pending : kept;
      if (bottle?.who !== who || !(of(who) > 0)) return;
      if (!(heals > 0)) { cancelDrink(); return; }
      pending = null;
      owed = Math.max(0, owed + Math.min(100 - bottle.value, heals / FULL_HP * 100));
      save(who, Math.min(100, shown + owed));
      leave();
    },
    // A scene resuming down=here does not announce the same fall twice.
    fell(who) {
      if (typeof who !== 'string') return;
      if (of(who) === 0) save(who, 0, true);
      else falling = who; // Some scenes announce the fall before the next life update.
    },
    hears({ value, cause }, who, rest, expectsFall = true) {
      if (typeof who !== 'string' || !isLife(value)) return;
      const was = of(who) === null ? null : shown;
      if (was === null) {
        night = rest;
        reset(value);
      } else if (cause === 'inn' && rest && rest !== night && was !== 0 && value === 100) {
        night = rest;
        reset(value);
      } else if (value === was) return;
      else if (was === 0) {
        if (cause !== 'revive' || (expectsFall && kept.fell === false) || (value !== 30 && value !== 100)) return;
        reset(value);
      } else if (value === 0) reset(0);
      else {
        if (value > was) {
          const snapshot = cause === undefined && (pending || owed > 0);
          if (cause !== 'heal' && !snapshot) return;
          owed -= value - was;
          if (!pending) owed = Math.max(0, owed);
        }
        shown = value;
      }
      const total = Math.min(100, shown + Math.max(0, owed));
      save(who, pending ? Math.min(kept.value, total) : total);
    },
  };
}
