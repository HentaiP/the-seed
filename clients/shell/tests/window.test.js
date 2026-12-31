// The measures of a window (window.css): what is written can be read, what is pressed can be hit, and the signs are there.
import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync, readdirSync } from 'node:fs';
import { HTML, read } from './page.js';

const CSS = read('../window.css'), SHELL = read('../shell.css');
const root = Object.fromEntries([...CSS.match(/:root \{([\s\S]*?)\n\}/)[1].replace(/\/\*[\s\S]*?\*\//g, '').matchAll(/(--[\w-]+):\s*([^;]+);/g)].map(([, k, v]) => [k, v]));
const rgb = (v) => (v.startsWith('#') ? [1, 3, 5].map((i) => parseInt(v.slice(i, i + 2), 16)) : v.match(/[\d.]+/g).map(Number));
const over = ([r, g, b, a = 1], back) => [r, g, b].map((x, i) => x * a + back[i] * (1 - a));
const light = (c) => { const [r, g, b] = c.map((x) => { const s = x / 255; return s <= 0.04045 ? s / 12.92 : ((s + 0.055) / 1.055) ** 2.4; }); return 0.2126 * r + 0.7152 * g + 0.0722 * b; };
const contrast = (a, b) => { const [x, y] = [light(a), light(b)].sort((m, n) => n - m); return (x + 0.05) / (y + 0.05); };

test('every word on a window can be read, also over the darkest scene; and what can be pressed has an outline', () => {
  const window = over(rgb(root['--win']), [0, 0, 0]);          // (the scene behind it at its darkest: it is only paler elsewhere)
  for (const name of ['--ink', '--ink-dim', '--rust']) assert.ok(contrast(rgb(root[name]), window) >= 4.5, `${name} ${contrast(rgb(root[name]), window).toFixed(2)}`);
  for (const [css, what] of [[CSS, /\.win \.err \{ color: (#\w+)/], [SHELL, /\.log \.you \{[^}]*color: (#\w+)/]]) { const [, c] = css.match(what); assert.ok(contrast(rgb(c), window) >= 4.5, `${what} ${contrast(rgb(c), window).toFixed(2)}`); }
  assert.ok(contrast(rgb(root['--edge']), window) >= 3, contrast(rgb(root['--edge']), window).toFixed(2));
  assert.ok(contrast(rgb(root['--pale']), rgb(root['--ink'])) >= 4.5);
  for (const name of ['--pale', '--pale-dim']) assert.ok(contrast(rgb(root[name]), rgb(root['--night'])) >= 4.5, name);
  assert.doesNotMatch(CSS, /[^-]color: var\(--amber\)/);        // it is for marks
});

test('a finger is given 48 at least, and nothing in a window sets another measure of its own', () => {
  assert.ok(parseInt(root['--touch'], 10) >= 48 && parseInt(root['--do'], 10) >= 52);
  const heights = [...CSS.matchAll(/\.(row|orb|do|rows-2 \.row)[^{}]*\{[^}]*?min-height: ([^;]+);/g)].map(([, what, h]) => [what, h.startsWith('var') ? parseInt(root[h.slice(4, -1)], 10) : parseInt(h, 10)]);
  assert.ok(heights.length >= 3); for (const [what, h] of heights) assert.ok(h >= 48, `${what} ${h}`);
  assert.doesNotMatch(CSS + SHELL, /backdrop-filter/);
});

test('in a talk: 48 for each thing that is pressed, in every layout; to look back and to leave are not on the words, to stop is not under to leave', () => {
  for (const what of ['.btns .quiet', '.foot .quiet', '.foot .more', '.ideas button', '.say .send']) {
    const all = [...SHELL.matchAll(new RegExp(`${what.replaceAll('.', '\\.')} \\{[^}]*?min-height: (\\d+)px`, 'g'))].map(([, h]) => Number(h));
    if (what !== '.say .send') assert.ok(all.length, what); for (const h of all) assert.ok(h >= 48, `${what} ${h}`);
  }
  assert.match(HTML, /<\/header>\s*<div class="btns">/);
  assert.match(SHELL, /\.kb \.ideas \{ display: none; \}/);      // (a keyboard is up: the room is for the face and what is written)
});

test('a talk is never higher than the screen: the suggestions scroll, the name and the way out stay; what a character is gives way to the buttons', () => {
  assert.match(SHELL, /\.talk:not\(\[hidden\]\) \{[^}]*max-height: calc\(var\(--vh\)/); assert.match(SHELL, /\.talk-in > \* \{ flex: none; \}/); assert.match(SHELL, /\.reply > \.ideas \{[^}]*overflow-y: auto/);
  assert.match(SHELL, /\.plate-name \{[^}]*flex-wrap: wrap;[^}]*gap: 2em 12px; height: max\(48px, 1\.82em\); overflow: hidden;[^}]*padding-inline: 128px/);
});

test('something is said at the top while they talk on a small screen: it has a line of its own, and is not on the words', () => {
  assert.match(SHELL, /\[data-state="talk"\]:has\(#toast:not\(\[hidden\]\)\) \.talk:not\(\[hidden\]\) \{ max-height: calc\(var\(--vh\) - [^}]* - 76px\); \}/);
});

test('the steps before one can talk are windows like the others: what is pressed and written there can be read as well', () => {
  const window = over(rgb(root['--win']), [0, 0, 0]); const step = SHELL.slice(SHELL.indexOf('.door > .win {'), SHELL.indexOf('.squat .door .win-head'));
  assert.match(step, /\.btn\.main \{[^}]*background: var\(--ink\); color: var\(--pale\)/); assert.match(step, /\.btn \{[^}]*min-height: var\(--do\);[^}]*color: var\(--ink\)/); assert.doesNotMatch(step, /--accent|--dim\b|--text/);
  assert.ok(contrast(rgb(step.match(/\.err \{ color: (#\w+)/)[1]), window) >= 4.5);
});

test('closed while it opens, a window goes from as far as it was', () => {
  assert.match(CSS, /@keyframes goes \{ from \{ clip-path: var\(--open, inset\(-48px\)\); \}/);
});

test('whether a window is open is asked of the window itself: the picture of one that was closed has its classes, and hides nothing', () => {
  assert.match(SHELL, /\.talk:has\(~ #log:not\(\[hidden\]\)\)/);            // (what is hidden cannot be given the focus back)
  assert.doesNotMatch(CSS + SHELL, /:has\([^{]*\.(log|menu|over)\b/);
});

test('the signs: each one that is asked for is on the page, and says nothing by itself', () => {
  const there = [...HTML.matchAll(/<svg class="icon" data-icon="([\w-]+)"[^>]*aria-hidden="true"/g)].map(([, n]) => n);
  assert.equal(new Set(there).size, there.length);
  const src = readdirSync(new URL('../src/', import.meta.url)).map((f) => readFileSync(new URL(`../src/${f}`, import.meta.url), 'utf8')).join('\n');
  const asked = [...src.matchAll(/\b(?:icon|orb|row|turns|paper|listed)\('([a-z]+)'/g)].map(([, n]) => n);
  assert.ok(asked.length > 12); for (const n of asked) assert.ok(there.includes(n), n);
});
