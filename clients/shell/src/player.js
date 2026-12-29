// Who plays, on this page: the connection to the server, the record of what was said, what is missing before a word can be
// sent, and what is kept when the page has to be left to sign in. No elements.

import { createBridge } from '../../bridge3d/src/bridge.js';
import { oneLine } from '../../bridge3d/src/turn-text.js';
import { TURN_EVENTS, createConversations } from '../../bridge3d/src/conversations.js';
import { describeEnded } from './delivery.js';
import { KEPT_MS, createKept } from './kept.js';

const LEAVING_MS = 10000;
const SIGNED = new Set(['ready', 'consent', 'no_character', 'not_member']);        // the server said who it is
const OUT = new Set(['login']);                                    // it said that nobody is

export function createPlayer({ zone, names, returnTo = null, store = null, storeKey = '', wall = () => Date.now(), visible = () => document.visibilityState === 'visible', toast = () => {}, back = () => {}, turn = () => {}, bridge: options = {} }) {
  const tab = createKept(store, storeKey);
  const kept = tab.read(wall());
  const sending = new Set();                                  // words taken from the input, and what became of them is not known yet
  let keptAt = kept?.turns ? kept.at : null;                  // since when the words of a player who is not here are kept: kept again they are as old as they were
  let guestAt = kept && !kept.turns ? kept.at : kept?.guest ? kept.guestAt : null;         // the same of a guest's, until they write on
  let warned = false;                                         // told that the tab cannot keep the words: the next press leaves
  let cutOff = null;                                          // what of ENDED (delivery.js)
  // Words that came with turns are that player's, and wait (`theirs`) until the server says it is them; others are of whoever wrote them here
  const book = createConversations({ names, zone, guests: true, kept: kept?.guest ?? (kept?.turns ? null : kept?.words ?? null), theirs: kept?.turns ? kept.words : null });
  const bridge = createBridge({ npcNames: names, visible, recall: kept?.turns ? { ...kept.turns, until: kept.at + KEPT_MS } : null, now: wall, ...options });
  let leaving = false;                                        // what is kept is for the next page: this one takes nothing of it away
  let signed = false;                                         // somebody is signed in, as far as the server said last
  let waits = null;                                           // takes away what was said about waiting
  // What the server says of the turns and of who is here goes through the record first, and then to the page (`turn`), one
  // after another. Of an `identity` the page also hears whether a draft was put away
  for (const type of TURN_EVENTS) bridge.on(type, (e) => {
    const wrote = type === 'identity' && book.owned && names.some((name) => book.draft(name).text.trim());
    if (type === 'identity' && book.owned) keptAt = wall();
    const who = book.event(type, e);
    turn(type, e, type === 'identity' ? wrote : who);
  });
  bridge.on('state', ({ status }) => {
    // Whether the server answers now is another thing than who is here: only the server's word changes that
    if (OUT.has(status)) { signed = false; return; }
    if (!SIGNED.has(status)) return;
    signed = true;
    cutOff = null;
    warned = false;
    if (status !== 'not_member') {                            // (not a member: that is not the player of before, as far as is known)
      keptAt = null;
      if (!book.owned) back(book.confirm());
    }
    if (!leaving) tab.drop();
  });
  /** The page goes now, or in a moment. Does it not after all, everything is as before. */
  let leavingT = null;
  function goes() { leaving = true; clearTimeout(leavingT); leavingT = setTimeout(stays, LEAVING_MS); }
  function stays() { clearTimeout(leavingT); if (!leaving) return; leaving = false; if (signed) tab.drop(); }
  /**
   * What is not finished, as the tab keeps it, or null: the turns and unsent words of the player who is or was here, and
   * apart from them what a guest wrote. `out`: also the words that are on their way, as a draft, which goes when the turn
   * turns out to be there.
   */
  function unfinished(out = false) {
    const at = signed && book.owned ? wall() : keptAt ?? wall();
    const turns = bridge.remember(at + KEPT_MS);
    let words = book.owned ? book.unsent() : book.aside;
    if (book.owned && !turns) return null;                    // (it cannot be said whose they are)
    if (out && turns) for (const { name, mode, text } of sending) {
      words ??= { drafts: [], failed: [] };
      if (words.drafts.some(([n]) => n === name)) continue;
      const sent = mode === 'talk' ? oneLine(text) : text.trim();
      const e = turns.unsettled.find((x) => x.kind === mode && (x.npc ?? x.near) === name && x.words === sent);
      words.drafts.push([name, { mode, text, from: e ? { ids: [e.id], mode, text } : null }]);
    }
    const guest = book.owned ? null : book.unsent();
    const theirs = turns && (words || turns.open.length || turns.unsettled.length);
    if (!theirs) return guest ? { at: guestAt ?? wall(), turns: null, words: guest, guest: null } : null;
    return { at, turns, words, guest: guest && { at: guestAt ?? wall(), words: guest } };
  }
  const put = (x) => { if (!x) { tab.drop(); return true; } if (!tab.write(x)) return false; if (!book.owned) guestAt = x.guest?.at ?? (x.turns ? null : x.at); return true; };

  return {
    bridge, book, zone,
    /** What is missing before the player can speak here, or null. */
    get need() {
      const s = bridge.state;
      switch (s.status) {
        case 'ready': return s.zone?.id === zone ? null : 'travel';
        case 'no_character': return 'name';
        case 'login': case 'not_member': case 'consent': case 'offline': return s.status;
        default: return 'connecting';
      }
    },
    /** The zone was reached without the way there: nothing after it opens. */
    get direct() { return Boolean(bridge.state.travel?.destinations.find((d) => d.zoneId === zone)?.direct); },
    cut(what) { cutOff = what; },
    /** Something is written: a guest's words are as new as that. */
    writes() { guestAt = null; },
    /** Send, and know that it is under way until `send()` is over. */
    async sending(words, send) {
      sending.add(words);
      try { return await send(); } finally { sending.delete(words); if (!sending.size) { waits?.(); waits = null; } }
    },
    get left() { return cutOff === null ? '' : describeEnded(cutOff, !returnTo || tab.works); },
    /** With whom the player has something written that was not sent, as far as this page may show it. */
    get drafts() { return names.filter((name) => book.draft(name).text.trim()); },
    /** The browser takes the page away (loaded again, closed, another address), and nothing can be asked any more. */
    hide() { put(unfinished(true)); },
    /** The page is not left after all. */
    stays,
    /** The same in passing: another window is about to be in front, and a phone may take this page away meanwhile. */
    save() { put(unfinished()); },
    /**
     * The page is about to be left: keep what is not finished in this tab, for half an hour. Whether it can be left; 'words':
     * and words are kept. Does the tab not take it, that is said first (never the words); the second press goes.
     */
    keep() {
      if (sending.size) { waits ??= toast('送出中，請稍後重試。', 'now'); return false; }        // (it is neither a draft nor a turn: it would be lost)
      const x = unfinished();
      if (put(x)) { if (x) goes(); return x?.words || x?.guest ? 'words' : true; }
      if (warned) return true;
      warned = true;
      const own = new Set([x.words, x.guest?.words].flatMap((w) => [...(w?.drafts ?? []).map(([, d]) => d.text), ...(w?.failed ?? []).map((r) => r.words)]).concat((x.turns?.unsettled ?? []).map((e) => e.words)));
      toast(`離頁將遺失${own.size ? ` ${own.size} 段` : ''}未完成的內容。再按一次離開。`, 'ask');
      return false;
    },
  };
}
