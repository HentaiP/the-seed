// A look a world brings along: how the windows over its scene are drawn. The list of scenes (scenes.json, `appearance`) says only a
// name; the files are this site's own, put there by whoever runs it (deploy_files.py shell --look), and no scene can name or
// send any. Without one, or while it is not there, the page is what shell.css and window.css make of it.
//
// It is dressed by one class, `look`, on the parts the player plays with and on nothing around them. The door, signing in, what is
// asked about the player's data, and the words at the top (they say when a sign-in is over) never have it: these look the same everywhere.
// A sheet of a look has no rule without that class (deploy_files.py refuses one).
//
// Nothing here decides what a line does: they are the ones shell.js made, put into another order.

import { el } from './view.js';

const WAIT_MS = 15000;                                         // a sheet that says neither that it came nor that it did not
/** What is dressed as long as the look is on. A window is as it is opened: `comes` of shell.js. */
const PARTS = ['btn-menu', 'btn-sit', 'btn-wave', 'cue', 'lesson', 'loot', 'talk'];
/** The lines of the menu that lead out of it, by their signs. */
const OUT = new Set(['author', 'text', 'out']);
const signOf = (line) => line.querySelector?.('.icon')?.dataset.icon ?? null;

/** `id`: of the list, or null. `at`: where its sheet is; beside this file's directory, so that it is of the same build. `changed()`: it came, or went. */
export function createLook({ id = null, $, at = (name) => new URL(`../looks/${name}/look.css`, import.meta.url).href, waitMs = WAIT_MS, changed = () => {} }) {
  let on = false;
  let link = null;
  let timer = null;

  function off() {
    clearTimeout(timer);
    link?.remove();
    link = null;
    if (!on) return;
    on = false;
    for (const part of [...PARTS, 'menu', 'log', 'going']) $(part)?.classList.remove('look');
    changed();
  }
  if (id !== null) {
    link = el('link', { rel: 'stylesheet' });
    link.addEventListener('load', () => { clearTimeout(timer); if (link !== null && !on) { on = true; changed(); } });
    link.addEventListener('error', off);
    timer = setTimeout(off, waitMs);
    link.setAttribute('href', at(id));
    document.head.append(link);
  }

  /** The words of a line in an element of their own: a sheet can move them apart from the sign. */
  const wrapped = (line) => { for (const x of [...line.childNodes]) if (x.nodeType === 3) { const t = el('span', { class: 'words' }); x.replaceWith(t); t.append(x); } return line; };

  /** Whom the sheet draws; `armed`: the server says that something is in their hand. */
  const figure = (hand) => el('i', { class: hand ? 'figure armed' : 'figure', 'aria-hidden': 'true' });

  return {
    get on() { return on; },
    off,
    /** `plain`: those of PARTS that are not dressed now: one asks for a sign-in. */
    dress(plain = []) { if (on) for (const part of PARTS) $(part).classList.toggle('look', !plain.includes(part)); },
    /** Where the scene's small map goes: a sheet says `--map-side: right`. Anything else is the left, as it is without one. */
    get mapSide() { return on && window.getComputedStyle?.($('btn-menu')).getPropertyValue('--map-side').trim() === 'right' ? 'right' : 'left'; },
    /** The menu in three: who one is (`name`: null while nobody knows), the lines with their signs, and what leads out. */
    menu(it, { name = null, money = '', hand = null, top = true }) {
      const body = it.querySelector('.win-body');
      const all = [...body.children].flatMap((x) => (x.classList.contains('rows-2') ? [...x.children] : [x]));
      const out = top ? all.filter((x) => OUT.has(signOf(x))) : [];
      const lines = all.filter((x) => !out.includes(x) && !(top && (x.tagName === 'H3' || (name !== null && x.tagName === 'P' && signOf(x) === 'person'))));
      lines.forEach((x, i) => { wrapped(x).style.setProperty('--i', String(i)); });
      body.replaceChildren(...lines);
      it.classList.add('parted');
      it.prepend(el('div', { class: 'card' }, el('b', { textContent: name ?? '' }), figure(hand), el('span', { textContent: money })));
      if (out.length) it.append(el('div', { class: 'ends' }, ...out.map(wrapped)));
    },
    /** What the player has. `hand`: what the server says is in it; '' for nothing, null: it does not say, and then nothing is said of it. Nothing is taken from the name of a thing but its sign. */
    bag({ money, items, name, hand, sign, picked, pick }) {
      return [el('p', { class: 'purse', textContent: money }),
        el('div', { class: 'worn' }, figure(hand), el('div', {},
          ...(hand === null ? [] : [el('h3', { textContent: '身上裝備' }), hand ? el('p', { class: 'wears' }, el('i', { class: 'mark', data: { mark: 'blade' }, 'aria-hidden': 'true' }), hand) : el('p', { textContent: '手上沒有東西' })]),
          name && el('p', { textContent: name }))),
        items.length ? el('ul', { class: 'things' }, ...items.map((i) => el('li', {}, el('button', { type: 'button', class: 'thing', 'aria-pressed': String(i.name === picked), on: { click() { pick(i.name); } } },
          el('i', { class: 'mark', data: { mark: sign(i) }, 'aria-hidden': 'true' }), el('span', { class: 'words' }, i.name, i.name === picked && i.about && el('small', { textContent: i.about })), el('span', { class: 'count', textContent: `${i.count} ${i.unit}`.trim() })))))
          : el('p', { textContent: '背包是空的。' })];
    },
  };
}
