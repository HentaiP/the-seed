// What waits in this tab while the page is left to sign in: the player's own unsent words, and the turns whose end is not
// known (bridge.remember(), book.unsent()). It says whose it is and since when; of anything else than what this page
// writes nothing is used, and it is taken away. Words written before anybody was signed in have no turns with them: they
// are of whoever signs in next in this tab.

export const KEPT_MS = 1800000;
const text = (x) => typeof x === 'string';
const some = (x) => text(x) && x !== '';
const maybe = (x) => x === null || text(x);
const texts = (x) => Array.isArray(x) && x.every(text);
const mode = (x) => x === 'talk' || x === 'act';

const turn = (e) => some(e?.id) && maybe(e.clientTurnId) && maybe(e.turnId) && mode(e.kind) && maybe(e.npc) && maybe(e.near) && text(e.words) && text(e.action)
  && maybe(e.zone) && typeof e.voided === 'boolean';
const draft = (d) => Array.isArray(d) && text(d[0]) && mode(d[1]?.mode) && text(d[1].text)
  && (d[1].from === null || (texts(d[1].from?.ids) && mode(d[1].from.mode) && text(d[1].from.text)));
const failed = (r) => some(r?.id) && text(r.name) && mode(r.kind) && text(r.words) && texts(r.origins) && r.note?.type === 'failed' && typeof r.note.uncertain === 'boolean'
  && maybe(r.note.error?.code) && Number.isInteger(r.note.error.status) && typeof r.note.error.network === 'boolean';
const all = (list, one) => Array.isArray(list) && list.every(one);

const unsent = (w) => all(w?.drafts, draft) && all(w.failed, failed);

function sound(x) {
  return x?.v === 1 && Number.isFinite(x.at) && (x.guest === undefined || x.guest === null || (Number.isFinite(x.guest.at) && unsent(x.guest.words)))
    && (x.turns === null ? x.words !== null : some(x.turns?.player) && (x.turns.character === undefined || typeof x.turns.character === 'boolean')
      && all(x.turns.unsettled, (e) => turn(e) && some(e.clientTurnId)) && all(x.turns.open, (e) => turn(e) && some(e.turnId)))
    && (x.words === null || unsent(x.words));
}

/** `store`: the tab's storage, or null. Everything here may fail (blocked, full), and none of it throws. */
export function createKept(store, key) {
  function drop() { try { store.removeItem(key); return true; } catch { return false; } }
  return {
    drop,
    /** Whether the tab keeps anything at all. */
    works: (() => { try { store.setItem(`${key}?`, '1'); store.removeItem(`${key}?`); return true; } catch { return false; } })(),
    /** { at, turns, words, guest }, or null. `words`: with `turns` they are that player's, else of whoever wrote them. `guest`: written after that player was out. */
    read(now) {
      let x = null;
      try { x = JSON.parse(store.getItem(key)); } catch { /* no storage, or not what this page wrote */ }
      if (sound(x)) {
        // Older tabs copied a submission into drafts while its answer was missing.
        if (x.turns && x.words) {
          const locked = new Set([...x.turns.open, ...x.turns.unsettled.filter((e) => e.refused !== true)].map((e) => e.id));
          x.words.drafts = x.words.drafts.filter(([, d]) =>
            !d.from || d.mode !== d.from.mode || d.text !== d.from.text || !d.from.ids.some((id) => locked.has(id)));
        }
        const guest = x.guest && Math.abs(now - x.guest.at) < KEPT_MS ? x.guest.words : null;
        if (Math.abs(now - x.at) < KEPT_MS) return { ...x, guest, guestAt: x.guest?.at ?? null };
        if (guest) return { v: 1, at: x.guest.at, turns: null, words: guest, guest: null };
      }
      drop();
      return null;
    },
    /** Whether it is there now. */
    write({ at, turns, words, guest = null }) { try { store.setItem(key, JSON.stringify({ v: 1, at, turns, words, ...(guest ? { guest } : {}) })); return true; } catch { return false; } },
  };
}
