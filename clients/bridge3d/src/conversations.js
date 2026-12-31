// What a scene keeps of the player's words, from the bridge's events: a record per character, the drafts not sent yet,
// and the text waiting to be shown piece by piece. No DOM and no timers: the scene draws `lines()` and `draft()`, and
// calls `next()` whenever the next piece may show.
//
//   const book = createConversations({ names: ['A', 'B'], zone: 'zone-id' });      // of several zones: names: new Map([['A', 'zone-1'], ['B', 'zone-2']])
//   for (const type of TURN_EVENTS) bridge.on(type, (e) => { book.event(type, e); redraw(); });
//
// Rules, in one place:
//   - A record and a draft belong to a submission (`submissionId`), never to "whoever is being talked to now". What
//     comes later about it (taken up again, voided, corrected) changes that record and that draft.
//   - A turn said to nobody known here is a general action (GENERAL): it is never put with a character.
//   - A turn in another zone is not shown here at all (`event` returns null). Of a scene of several zones each character has one:
//     what was said there stays with them, also while the player is in another.
//   - `identity` empties everything: what is kept here is private to the player who was signed in. With the reasons
//     view_changed, signed_out and not_member whose page it will be is not known yet: what the server said goes, the
//     player's own words that were not sent (the drafts, and what could not go back to one) stay, until `identity` says
//     that it is another player (or that too long has passed: expired). `unsent()` gives them as plain data, for a page that is left to sign in, and the next
//     one's `kept` has them. Whoever draws this shows nothing of it while nobody is signed in.
//   - `guests: true`, for a page on which one can write before signing in: whose words they are is kept apart. Those of a
//     player are out of reach (`aside`) from the moment the server does not say any more that it is them, until it does
//     (`confirm()`). What is written meanwhile is the guest's: it stays whoever signs in, and it is what is newest.

import { canRestore } from '../../web/src/sends.js';
import { LINE, oneLine } from './turn-text.js';

export const GENERAL = '';
export const TURN_EVENTS = Object.freeze(['turn-start', 'turn-progress', 'turn-part', 'turn-done', 'turn-void', 'turn-failed',
  'turn-known', 'turn-interrupted', 'identity']);

/** What says that the page is not this player's now, but not that it is another's. */
const UNSURE = new Set(['view_changed', 'signed_out', 'not_member']);
const EMPTY = Object.freeze({ mode: 'talk', text: '' });

export function createConversations({ names = [], zone, zones: sceneZones = [], keep = 40, kept = null, guests = false, theirs = null } = {}) {
  const cast = new Map(names instanceof Map ? names : Array.from(names, (name) => [name, zone]));       // name → their zone
  const zones = new Set([...sceneZones, ...cast.values(), ...(zone === undefined ? [] : [zone])]);
  const nameHere = (name) => cast.has(name) ? name : oneLine(name);
  const byZone = new Map();
  for (const [name, place] of cast) {
    if (!byZone.has(place)) byZone.set(place, new Map());
    const local = byZone.get(place);
    const key = oneLine(name);
    if (key) local.set(key, local.has(key) ? GENERAL : name);
  }
  let records, threads, drafts, offers, held, waiting, taking;
  let epoch = 0;               // another one for another player: words taken before are not put back
  let made = 0;
  function empty() {
    records = new Map();       // submissionId → { id, name, kind, words, parts, note, origins }
    threads = new Map();       // name → [record | { greeting, n }], oldest first
    drafts = new Map();        // name → { mode, text, from }; `from`: { ids, mode, text }, the submissions it was given back from
    offers = new Map();        // name → a historical cancellation not yet offered in the input
    held = [];                 // what has arrived and is not shown yet: { id, part } | { id, parts }
    waiting = null;            // { id, name, received }: the turn under way here
    taking = null;             // the draft just taken to be sent
  }
  function clear() { epoch += 1; empty(); }
  empty();
  let owned = !guests;         // what is here is the player's of whom the server says that they are here
  let theirEpoch = null;       // when it was theirs: words taken then and given back later are theirs as well
  const again = (id) => `k${id}`;                              // as the bridge calls it on this page (recall)
  function recalled(words) {
    if (!words) return null;
    return {
      failed: words.failed.map((r) => ({ ...r, name: nameHere(r.name), id: again(r.id), origins: r.origins.map(again) })),
      drafts: words.drafts.map(([name, d]) => [nameHere(name), d.from ? { ...d, from: { ...d.from, ids: d.from.ids.map(again) } } : d]),
    };
  }
  let aside = recalled(theirs);                               // this page may be left before the player signs in
  const failed = () => [...records.values()].filter((r) => r.note?.type === 'failed');
  /** The player's own words that were not sent, as plain data; null when there are none. */
  function unsent() {
    for (const name of offers.keys()) draft(name);
    const own = [...drafts].filter(([, d]) => d.text.trim());
    const left = failed().map(({ id, name, kind, words, origins, beside, note: { type, error, uncertain } }) => ({ id, name, kind, words, origins, ...(beside && { beside }),
      note: { type, uncertain, error: { code: error?.code ?? null, status: error?.status ?? 0, network: Boolean(error?.network) } } }));
    return own.length || left.length ? { drafts: own, failed: left } : null;
  }

  /** The server says who it is, and it is whose words are aside, or somebody whose words nobody has here. Which drafts are there again. */
  function confirm() {
    if (owned) return [];
    owned = true;
    const words = aside;
    aside = null;                                              // (`theirEpoch` stays: words that are still on their way come back here)
    return putBack(words);
  }
  /** What the server said goes; the player's own words that were not sent stay. */
  function keepUnsent() {
    if (guests) {
      if (!owned) return;                                      // (nobody was confirmed since: a guest's stays a guest's)
      aside = unsent();
      theirEpoch = epoch;
      clear();
      owned = false;
      return;
    }
    const left = failed();
    for (const name of offers.keys()) draft(name);
    const mine = drafts;
    empty();
    drafts = mine;
    for (const r of left) { records.set(r.id, r); add(r.name, r); }
  }

  /** Whose record a turn goes to: a character here, GENERAL, or null when it is in none of the zones here. */
  function whose(e) {
    if (!zones.has(e.zone)) return null;
    const name = nameHere(e.npc ?? e.near);
    if (cast.has(name) && cast.get(name) === e.zone) return name;
    return byZone.get(e.zone)?.get(oneLine(name)) ?? GENERAL;
  }

  function thread(name) {
    if (!threads.has(name)) threads.set(name, []);
    return threads.get(name);
  }
  function add(name, item) {
    const list = thread(name);
    list.push(item);
    for (const old of list.splice(0, Math.max(0, list.length - keep))) if (old.id) records.delete(old.id);
  }
  function record(e, name) {
    let r = records.get(e.submissionId);
    if (!r) {
      r = { id: e.submissionId, name, kind: e.kind, words: e.words, beside: e.beside === true, parts: [], note: null, origins: [] };
      records.set(r.id, r);
      add(name, r);
    }
    return r;
  }
  function forget(id) {
    held = held.filter((h) => h.id !== id);
    const r = records.get(id);
    if (!r) return;
    records.delete(id);
    remove(r);
  }
  function remove(r) {
    threads.set(r.name, thread(r.name).filter((x) => x !== r));
  }

  // ───────────────────────────────── drafts

  // History can arrive out of order. Choose what to offer before filling the input, never by removing a draft.
  function draft(name) {
    const offer = offers.get(name);
    if (offer) {
      offers.delete(name);
      if (offer.note?.type === 'void') returnWords(offer);
    }
    return drafts.get(name) ?? EMPTY;
  }
  const untouched = (d) => d.from && d.text === d.from.text && d.mode === d.from.mode;
  /** Unsent words as `unsent()` gave them, back in here. Which characters have a draft again. */
  function putBack(words) {
    const back = [];
    for (const r of words?.failed ?? []) { const x = { ...r, parts: [] }; if (records.has(x.id)) continue; records.set(x.id, x); add(x.name, x); }
    for (const [name, was] of words?.drafts ?? []) {
      if (!draft(name).text.trim()) { drafts.set(name, was); back.push(name); continue; }
      if (draft(name).text === was.text && draft(name).mode === was.mode) continue;
      // Something newer is written there: these are in the record. Given back from a submission, and not written on since, they
      // are its words, and whether it arrived was not known for sure; else they are words of their own, that nobody has sent
      const same = Boolean(untouched(was));
      const x = { id: `a${made += 1}`, name, kind: was.mode, words: was.text.trim(), parts: [], origins: same ? was.from.ids : [], note: { type: 'failed', uncertain: same, error: { code: 'signed_out', status: 0, network: false } } };
      records.set(x.id, x); add(name, x);
    }
    return back;
  }
  putBack(recalled(kept));

  /** The player's own typing. Text given back and typed back to what it was still belongs to its submission. */
  function write(name, { mode = draft(name).mode, text = draft(name).text }) {
    drafts.set(name, { mode, text, from: draft(name).from ?? null });
  }
  /** Take the draft to send it, or `words` ({ mode, text }) that nobody typed, beside a draft that stays. Give the result to `giveBack` if nothing was sent after all. */
  function take(name, words = null) {
    taking = { name, epoch, ...(words === null ? draft(name) : { ...words, from: null, beside: true }) };
    if (words === null) drafts.delete(name);
    return taking;
  }
  /** Put words back where they were typed, unless something else is there now or the player is not the same any more. Whether it is still theirs to hear of:
   *  words that nobody typed (`beside`) go back nowhere. */
  function giveBack(taken) {
    if (taken.submissionId != null) return false;              // turn-start handed it to event()
    const { mode, text, from = null } = taken;
    if (taken.beside) return taken.epoch === epoch || taken.epoch === theirEpoch;
    if (taken.epoch === theirEpoch && !owned) {
      aside ??= { drafts: [], failed: [] };
      if (!aside.drafts.some(([n]) => n === taken.name)) aside.drafts.push([taken.name, { mode, text, from }]);
      return false;
    }
    if (taken.epoch !== epoch && taken.epoch !== theirEpoch) return false;
    if (drafts.get(taken.name)?.text.trim()) return false;
    offers.delete(taken.name);
    drafts.set(taken.name, { mode, text, from });
    return true;
  }
  function returnWords(r) {
    const { name, kind: mode, words: text } = r;
    if (r.seq != null && thread(name).some((x) => !x.beside && !x.takenUp && x.seq > r.seq)) return false;
    if (r.beside || !canRestore(r.note ?? {})) return false;                                // (it stays in the record, with what became of it)
    return giveBack({ name, epoch, mode, text, from: { ids: [...r.origins, r.id], mode, text } });
  }

  /** The submission was sent after all: words given back from it go, whatever else the player wrote stays. */
  function sent(id) {
    for (const [name, d] of drafts) if (untouched(d) && d.from.ids.includes(id)) drafts.delete(name);
  }
  /** There is word of the submission itself: a record of the same words that says it is not known what became of them goes. */
  function merge(id) { for (const r of [...records.values()]) if (r.id !== id && r.note?.type === 'failed' && r.origins.includes(id)) forget(r.id); }

  // ───────────────────────────────── events

  /** Take in one of TURN_EVENTS. Returns whose record it is about (a name or GENERAL), or null when it is not here. */
  function event(type, e) {
    if (type === 'identity') {
      if (UNSURE.has(e.reason)) keepUnsent();
      else { aside = theirEpoch = null; if (owned) clear(); owned = !guests; }
      return null;
    }
    const id = e.submissionId;
    const name = whose(e);
    const over = type !== 'turn-start' && type !== 'turn-progress' && type !== 'turn-part';
    if (waiting?.id === id && (over || name === null)) waiting = null;
    if (over || (type === 'turn-start' && e.resumed)) merge(type === 'turn-known' ? e.known : id);
    if (name === null) { sent(id); forget(id); return null; }
    const previous = records.get(id);
    if (previous && previous.name !== name) {                  // the server corrected the zone
      remove(previous);
      previous.name = name;
      add(name, previous);
    }
    if (waiting?.id === id) waiting.name = name;
    if (type === 'turn-progress') return name;
    if (type === 'turn-start') {
      const r = record(e, name);
      if (!previous && e.resumed && !e.settled) r.takenUp = true;
      Object.assign(r, { parts: [], note: null });
      held = held.filter((h) => h.id !== id);
      if (e.resumed) {                                         // (its words are in the input again: still those it was sent again from)
        const returned = [...drafts.values()].find((d) => untouched(d) && d.from.ids.includes(id));
        r.replay = !previous && e.settled && !returned;
        if (returned) r.origins = returned.from.ids.filter((x) => x !== id);
        sent(id);
      }
      else {
        r.replay = false;
        if (taking?.name === name) taking.submissionId = id;
        r.beside = taking?.name === name && taking.beside === true;
        if (r.beside && e.beside === false) e.beside = true;
        if (taking?.name === name && untouched(taking)) r.origins = taking.from.ids;
      }
      if (e.settled) return name;                              // only the record: another turn may be under way
      taking = null;
      if (!e.resumed || !waiting) waiting = { id, name, received: false };         // (the end of one of before is told while another is awaited: that is awaited still)
      return name;
    }
    if (type === 'turn-known') {                               // the turn of `known`, which is in the record already
      forget(id);
      const r = records.get(e.known);
      if (r?.note?.type === 'void') returnWords(r);
      return name;
    }
    const r = record(e, name);
    if (Number.isSafeInteger(e.seq) && (type === 'turn-done' || type === 'turn-void')) r.seq = e.seq;
    if (type === 'turn-part') {
      if (waiting?.id === id) waiting.received = true;
      for (const part of e.parts) held.push({ id, part });
    } else if (type === 'turn-done') {
      r.note = null;
      sent(id);
      held.push({ id, parts: e.parts });
    } else if (type === 'turn-void') {
      r.note = { type: 'void', error: e.error };
      if (!records.get(waiting?.id)?.origins.includes(id)) {
        if (r.replay && !r.beside && r.seq != null) {
          if (!drafts.get(name)?.text.trim() && r.seq >= (offers.get(name)?.seq ?? 0)) offers.set(name, r);
        } else returnWords(r);
      }
    } else if (type === 'turn-failed') {
      if (canRestore(e) && returnWords(r)) forget(id);        // it is in the input again, not in the record (what was done long ago is not offered anew)
      else r.note = { type: 'failed', error: e.error, uncertain: e.uncertain };
    } else if (type === 'turn-interrupted') {
      r.note = { type: 'interrupted', reason: e.reason };
    }
    return name;
  }

  /**
   * Show the next piece that is waiting: `{ name, part }`, `{ name, done: true }` at the end of a turn, or null when
   * there is nothing.
   */
  function next() {
    while (held.length) {
      const h = held.shift();
      const r = records.get(h.id);
      if (!r) continue;
      if (h.parts) { r.parts = h.parts.slice(); return { id: h.id, name: r.name, done: true }; }
      r.parts.push(h.part);
      return { id: h.id, name: r.name, part: h.part };
    }
    return null;
  }

  /** The scene's own greeting, before anything the server says. Not twice in a row. */
  function greet(name, text) {
    if (thread(name).at(-1)?.greeting !== text) add(name, { greeting: text, n: made += 1 });
  }

  /** The record of `name` to draw, oldest first: `{ key, type, text, who?, note? }`. The same key is the same line. */
  function lines(name, limit = keep) {
    return thread(name).slice(-limit).flatMap((x) => {
      if (!x.id) return [{ key: `greeting:${x.n}`, type: 'greeting', text: x.greeting }];
      const out = [{ key: `${x.id}:you`, type: x.kind === 'talk' ? 'said' : 'did', text: x.words }];
      x.parts.forEach((p, n) => out.push({ key: `${x.id}:${n}:${p.text}`, type: p.kind, text: p.text, who: p.kind === LINE ? p.speaker : null }));
      if (x.note) out.push({ key: `${x.id}:${x.note.type}`, type: 'note', note: x.note, ids: [x.id, ...x.origins] });
      return out;
    });
  }

  return { draft, write, take, giveBack, event, next, greet, lines, clear, unsent, confirm,
    /** The unsent words of the player who was here, or null: to be kept, never to be shown. */
    get aside() { return aside; },
    get owned() { return owned; },
    get pending() { return held.length > 0; },
    get waiting() { return waiting && { ...waiting }; } };
}
