// The entry (src/main.js): a page, a style or programs of different builds, while the site is being replaced.
import { test, afterEach } from 'node:test';
import assert from 'node:assert/strict';
import { miniPage } from '../../web/tests/mini-dom.js';
import { restoreGlobals, setGlobal } from './globals.js';
import { HTML, SHELL } from './page.js';

afterEach(() => { restoreGlobals(); delete globalThis.getComputedStyle; });
let n = 0;
/** `html` with a style of the build `sheet`; the tab keeps `tab`, or nothing (null). */
async function load({ html = HTML, sheet = '""', tab = {}, late = null } = {}) {
  const p = miniPage(html, `${SHELL}/clients/shell/?scene=one`);
  let reloads = 0;
  p.window.location.reload = () => { reloads += 1; };
  p.window.sessionStorage = tab && { getItem: (k) => tab[k] ?? null, setItem: (k, v) => { tab[k] = String(v); }, removeItem: (k) => { delete tab[k]; } };
  setGlobal('document', p.document); setGlobal('window', p.window); setGlobal('location', p.window.location);
  setGlobal('fetch', async () => new Response('{"scenes":{}}', { headers: { 'Content-Type': 'application/json' } }));
  let here = late === null;                                   // (until then the page has none, which is as good as another)
  globalThis.getComputedStyle = () => ({ getPropertyValue: () => ` ${here ? sheet : '"none"'}` });
  if (!here) for (const link of p.document.querySelectorAll('link[rel="stylesheet"]')) { link.sheet = null; setTimeout(() => { here = late === 'load'; link.dispatchEvent({ type: late }); }, 30); }
  const { error } = console; console.error = () => {};
  try { await import(`../src/main.js?${n += 1}`); } finally { console.error = error; }
  const out = p.document.querySelector('.way-out');
  return { reloads, tab, out, text: p.document.body.textContent, link: out?.querySelector('a').getAttribute('href') };
}

test('the page of before with the programs of now, or another style: loaded again twice in five minutes at most, and then a way on', async () => {
  for (const other of [{ html: HTML.replace(' data-build=""', '') }, { html: HTML.replace('data-build=""', 'data-build="0123456789abcdef"') }, { sheet: '"0123456789abcdef"' }]) {
    let tab = {};
    for (const again of [1, 1, 0]) {                              // twice, and then a way on
      const p = await load({ ...other, tab }); tab = p.tab;
      assert.deepEqual([p.reloads, p.link], again ? [1, undefined] : [0, '/']);
      if (!again) assert.ok(p.out.querySelector('button'));
    }
    const later = JSON.stringify(JSON.parse(tab['seed.shell.build']).map((x) => x - 301000));
    assert.equal((await load({ ...other, tab: { 'seed.shell.build': later } })).reloads, 1);        // that was another time
    const none = await load({ ...other, tab: null });            // it cannot be known whether that was tried: not for ever
    assert.deepEqual([none.reloads, none.link], [0, '/']);
  }
});

test('a style that comes after the program, which WebKit runs before: it is waited for, and not taken for another build', async () => {
  const p = await load({ late: 'load' });
  assert.deepEqual([p.reloads, Boolean(p.out), p.tab], [0, false, {}]);
  assert.match(p.text, /文字版/);
  assert.equal((await load({ late: 'error' })).reloads, 1);      // one that does not come is
});

test('all of one build: the page begins, and what was noted goes', async () => {
  const p = await load({ tab: { 'seed.shell.build': '[1]' } });
  assert.deepEqual([p.reloads, Boolean(p.out), p.tab], [0, false, {}]);
  assert.match(p.text, /文字版/);                              // (the list has no such scene: the door says so)
});
