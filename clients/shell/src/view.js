// Small things for drawing the page. Text goes in as text nodes, never as HTML.

/** An element: `class`, `on` (listeners), `data` and `css` (custom properties) apart from its own properties and attributes. */
export function el(tag, { class: cls, on, data, css, ...rest } = {}, ...kids) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  for (const [k, v] of Object.entries(rest)) if (k in e && k !== 'role') e[k] = v; else e.setAttribute(k, v);
  if (data) Object.assign(e.dataset, data);
  for (const [k, v] of Object.entries(css ?? {})) e.style.setProperty(k, v);
  for (const [k, f] of Object.entries(on ?? {})) e.addEventListener(k, f);
  e.append(...kids.filter((k) => k !== null && k !== undefined && k !== false));
  return e;
}
export const button = (text, click, cls = 'btn', more = {}) => el('button', { type: 'button', class: cls, textContent: text, on: { click }, ...more });
export const p = (text, cls = '') => el('p', { class: cls, textContent: text });
/** Where the player is, its hour, its weather, how long until dark (`player.where`): a line ends between two of them, not within one. */
export const pieces = (text) => (text.match(/[^・]*・|[^・]+/g) ?? []).map((x) => el('span', { class: 'piece', textContent: x }));

/** One of the signs of the page (index.html, #icons). It says nothing: what it stands for is written beside it, or for who cannot see it. */
export const icon = (name) => document.getElementById('icons').querySelector(`[data-icon="${name}"]`).cloneNode(true);
/** A round button with a sign and nothing else to be seen. */
export const orb = (name, text, click) => el('button', { type: 'button', class: 'orb', on: { click } }, icon(name), el('span', { class: 'sr', textContent: text }));
/**
 * A line one can press (window.css, .row): `side`: how it stands, or the key for it. `goes`: it opens something. Without `click`
 * it only says so.
 */
export function row(name, text, { side = '', goes = false, click = null, as = click ? 'button' : 'p', ...more } = {}) {
  return el(as, { ...(as === 'button' ? { type: 'button' } : {}), class: `row item${goes ? ' goes' : ''}`, ...(click ? { on: { click } } : {}), ...more }, icon(name), text, el('small', { textContent: side }));
}
/** A window: `head`: what stands before its name (a sign, or the way back); `close`: { text, fn }. `body` scrolls, the head does not. */
export function win({ title, head, close, body }) {
  return el('div', { class: 'win' }, el('div', { class: 'win-in' }, el('header', { class: 'win-head' }, head, el('h2', { textContent: title }), orb('close', close.text, close.fn)), body));
}

/** Whether the player asked for less movement. */
export const calm = () => window.matchMedia?.('(prefers-reduced-motion: reduce)').matches === true;

const KEYBOARD = 120;                   // px: less than any keyboard on a screen, more than the strip a tablet shows with a real one
const SQUAT = 260;                      // px left above it: only the name, one line and the input
/**
 * What of the window can be seen: `--vh`, and how much a keyboard on the screen covers: `--kb` (class `kb`, and `squat`
 * where little is left). `changed()` after each change. Returns `up`: whether such a keyboard is there, and `squat`.
 */
export function watchViewport({ signal, changed = () => {} }) {
  const root = document.documentElement;
  const view = window.visualViewport;
  let up = false;
  let squat = false;
  const measure = () => {
    const whole = window.innerHeight ?? 0;
    const height = view ? view.height * view.scale : whole;
    const kb = Math.max(0, Math.round(whole - height - (view?.offsetTop ?? 0)));
    up = whole - height > KEYBOARD;
    root.style.setProperty('--vh', `${Math.round(height)}px`);
    root.style.setProperty('--kb', `${up ? kb : 0}px`);
    root.classList.toggle('kb', up);
    squat = up && height < SQUAT;
    root.classList.toggle('squat', squat);
    changed();
  };
  measure();
  view?.addEventListener('resize', measure, { signal });
  view?.addEventListener('scroll', measure, { signal });
  window.addEventListener('resize', measure, { signal });
  return { get up() { return up; }, get squat() { return squat; } };
}

/** What of each side of the window the device cuts off, or keeps for itself, in px (shell.css has them from the browser). */
export function safeEdges() {
  const style = window.getComputedStyle?.(document.documentElement);
  return Object.fromEntries(['top', 'right', 'bottom', 'left'].map((side) => [side, Math.min(200, Math.max(0, Math.round(parseFloat(style?.getPropertyValue?.(`--safe-${side}`)) || 0)))]));
}

/** The address of somebody else, in a tab of its own that knows nothing of this page. */
export function outside(url, props, ...kids) {
  const a = el('a', { ...props, target: '_blank', rel: 'noopener noreferrer' }, ...kids);
  a.setAttribute('href', url);
  return a;
}
