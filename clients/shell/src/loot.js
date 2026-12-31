// Only the words of a successful claim, checked against the bag. Unknown formats keep the usual notice.
import { HIGH, RARE } from './marks.js';
import { el, icon } from './view.js';

/** A foe that leaves nothing more today where the player is: each area counts its own, and a day of the world begins at dawn. */
export const enoughText = (name) => `你在這一帶打夠多${name}了，暫時不掉東西，還是打得倒。別區照常；遊戲裡天亮以後就恢復。`;

const CARD = { delay: 960, stay: 3800, end: 60, longest: 12000, stack: 3, tick: 100, most: 5, read: 1500, gain: .055, tail: .19, spacing: .075, ordinary: [1170], rich: [1580, 2410], rare: [1670, 2580, 3620] };

/** How long a card stays: longer when there is a sentence to read on it, and no longer than `longest`. */
const stay = ({ ends }) => Math.min(CARD.longest, CARD.stay + CARD.end * ends.reduce((n, name) => n + [...enoughText(name)].length, 0));

export function readLoot({ got, left }, bag, foe) {
  if (!bag?.currency || !got || left) return null;
  const rows = [];
  for (const part of got.split('、')) {
    const money = /^([1-9]\d*) (.+)$/.exec(part);
    if (money && money[2] === bag.currency && Number(money[1]) <= bag.money) {
      rows.push({ sign: 'coins', text: part, n: Number(money[1]), unit: money[2], high: Number(money[1]) === HIGH.get(foe) });
      continue;
    }
    const item = bag.items.find(({ name, count, unit }) => {
      const n = Number(part.slice(name.length + 1).split(' ')[0]);
      return Number.isSafeInteger(n) && n > 0 && n <= count && part === (name + ' ' + n + ' ' + unit).trim();
    });
    if (!item) return null;
    const n = Number(part.slice(item.name.length + 1).split(' ')[0]);
    rows.unshift({ sign: item.name.endsWith('皮') ? 'hide' : 'bag', text: item.name + ' ×' + n, n, name: item.name, high: n > 1, rare: RARE.has(item.name) });
  }
  if (!rows.length || rows.length > 3) return null;
  return { rows, kind: rows.some(r => r.rare) ? 'rare' : rows.some(r => r.high) ? 'rich' : 'ordinary' };
}

/** Two that would not both have their time: one card with all of it. `ends`: the foes that leave nothing more today. */
export function addLoot(a, b) {
  const rows = b.rows.map((row) => ({ ...row }));
  for (const row of a.rows) {
    const same = rows.find((x) => x.name === row.name && x.unit === row.unit);
    if (!same) { if (row.name) rows.unshift({ ...row }); else rows.push({ ...row }); continue; }
    same.n += row.n;
    same.text = same.name ? same.name + ' ×' + same.n : same.n + ' ' + same.unit;
  }
  const kinds = ['ordinary', 'rich', 'rare'];
  return { rows, kind: kinds[Math.max(kinds.indexOf(a.kind), kinds.indexOf(b.kind))], ends: [...new Set([...a.ends, ...b.ends])] };
}

// A few short metallic ticks. No sound waits for permission to play.
function ring(audio, kind) {
  if (audio.state !== 'running') return;
  CARD[kind].forEach((pitch, i) => {
    const at = audio.currentTime + i * CARD.spacing;
    const tone = audio.createOscillator(), gain = audio.createGain();
    tone.frequency.value = pitch;
    tone.frequency.exponentialRampToValueAtTime(pitch * .91, at + CARD.tail);
    gain.gain.setValueAtTime(.0001, at);
    gain.gain.linearRampToValueAtTime(CARD.gain, at + .003);
    gain.gain.exponentialRampToValueAtTime(.0001, at + CARD.tail);
    tone.connect(gain).connect(audio.destination);
    tone.start(at);
    tone.stop(at + CARD.tail);
  });
}

/** `look()`: whether a look of the world's own draws the cards (look.js): what they are is said in a head, and how many apart from the name. */
export function createLoot({ root, signal, silent, covered = () => false, look = () => false }) {
  const cards = [], pending = new Set();
  let audio, next = 0, ticking = null, was = 0;
  const wake = () => {
    if (silent() || !window.AudioContext) return;
    try {
      audio ??= new window.AudioContext();
      if (audio.state === 'suspended') audio.resume().catch(() => {});
    } catch { /* no audio */ }
  };
  for (const name of ['pointerup', 'keydown']) window.addEventListener(name, wake, { once: true, signal });
  function remove(card) {
    card.node.remove();
    cards.splice(cards.indexOf(card), 1);
    if (!cards.length) { clearInterval(ticking); ticking = null; }
  }
  // Only the time a card can be seen counts: not behind a panel, in another tab, or while a newer card has the only place
  const seen = ({ node }) => !document.hidden && !covered() && node.getClientRects().length > 0;
  function tick() {
    const now = performance.now(), gone = Math.min(now - was, CARD.tick * 2.5);       // (a tab that slept does not count its sleep)
    was = now;
    const shown = cards.filter(seen);
    for (const card of shown) if ((card.left -= gone) <= 0) remove(card);
  }
  signal.addEventListener('abort', () => {
    for (const timer of pending) clearTimeout(timer);
    while (cards.length) remove(cards[0]);
    audio?.close().catch(() => {});
  }, { once: true });
  document.addEventListener('visibilitychange', () => { was = performance.now(); }, { signal });       // (back from another tab: counted from now on)
  return (loot, last, elapsed = CARD.delay, ready = () => true) => {
    const display = () => { if (!signal.aborted && ready()) show(loot, last); };
    if (elapsed >= CARD.delay) { display(); return; }
    const timer = setTimeout(() => { pending.delete(timer); display(); }, CARD.delay - elapsed);
    pending.add(timer);
  };

  function face({ rows, kind, ends }) {
    const notes = kind === 'rare' ? ['難得一見！'] : kind === 'rich' ? ['比平常多！'] : [];
    const over = ends.map(name => el('small', { class: 'end' }, enoughText(name)));
    if (look()) return el('div', { class: 'drop ' + kind }, el('header', {}, el('b', {}, '放進背包'), ...notes.map(text => el('small', {}, text))),
      ...rows.map(row => el('div', { class: 'loot-line' }, icon(row.sign), el('span', { class: 'words' }, row.name ?? row.unit), el('span', { class: 'count' }, (row.name ? '× ' : '+ ') + row.n))), ...over);
    return el('div', { class: 'drop ' + kind },
      ...rows.map(row => el('div', { class: 'loot-line' }, icon(row.sign), row.text)),
      ...notes.map(text => el('small', {}, text)), ...over);
  }
  // No room: the oldest goes if it was there long enough to be read, and into the next one if it was not
  function makeRoom() {
    const [oldest, next] = cards;
    if (next && oldest.left > stay(oldest.loot) - CARD.read) {
      next.loot = addLoot(oldest.loot, next.loot);
      next.left = stay(next.loot);
      const node = face(next.loot);
      next.node.replaceWith(node);
      next.node = node;
    }
    remove(oldest);
  }

  function show(given, last) {
    const loot = { ...given, ends: last ? [last] : [] }, { kind } = loot, node = face(loot);
    if (cards.filter(seen).length >= CARD.stack || cards.length >= CARD.most) makeRoom();
    cards.push({ node, loot, left: stay(loot) });
    root.append(node);
    if (ticking === null) { was = performance.now(); ticking = setInterval(tick, CARD.tick); }
    if (silent()) return;
    wake();
    try {
      if (audio?.state === 'running' && audio.currentTime >= next) {
        ring(audio, kind);
        next = audio.currentTime + CARD.tail;
      }
    } catch { /* a silent browser still shows the cards */ }
  }
}
