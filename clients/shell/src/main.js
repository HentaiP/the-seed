// The shell page: /clients/shell/?scene=ID. First only whether everything here is of one build: while the site is being
// replaced a browser may get the page of one and the programs of the other. Then once more from the beginning, and if that
// does not help a way on. Nothing is imported before that is known (a page of before asks for this file too).

const BUILD = '';                                             // written into index.html, shell.css, start.js and here by deploy_files.py
const TRIED = 'seed.shell.build';
const STYLE_MS = 20000;                                       // how long a style is waited for that says neither that it came nor that it did not

const sheet = () => getComputedStyle(document.documentElement).getPropertyValue('--build').trim().replace(/^["']|["']$/g, '');

/** The styles are here, or will not come. WebKit runs this before they are: then the page would be taken for one of two builds. */
const styled = () => Promise.all([...document.querySelectorAll('link[rel="stylesheet"]')].filter((link) => link.sheet === null).map((link) => new Promise((ok) => {
  const timer = setTimeout(ok, STYLE_MS);
  for (const type of ['load', 'error']) link.addEventListener(type, () => { clearTimeout(timer); ok(); });
})));

/** Load the page again, twice in five minutes at most, whichever builds there were. False: that was done, or it cannot be known. */
function onceMore() {
  try {
    const { sessionStorage: tab } = window;
    let before = [];
    try { before = JSON.parse(tab.getItem(TRIED)); } catch { /* not what this page wrote */ }
    const at = Date.now();
    const tried = (Array.isArray(before) ? before : []).filter((x) => Number.isFinite(x) && Math.abs(at - x) < 300000);
    if (tried.length >= 2) return false;
    tab.setItem(TRIED, JSON.stringify([...tried, at]));
    if (tab.getItem(TRIED) !== JSON.stringify([...tried, at])) return false;
  } catch { return false; }
  window.location.reload();
  return true;
}

/** Whatever page this is: made of nothing but elements, as its own may be of another build. */
function wayOut() {
  const p = document.createElement('p');
  p.textContent = '載入失敗。';
  const again = document.createElement('button');
  again.type = 'button';
  again.className = 'btn main';
  again.textContent = '重新載入';
  again.onclick = () => window.location.reload();
  const text = document.createElement('a');
  text.className = 'btn';
  text.textContent = '文字版';
  text.setAttribute('href', '/');
  const box = document.createElement('main');
  box.className = 'way-out';
  box.append(p, again, text);
  document.body.replaceChildren(box);
}

try {
  await styled();
  if ((document.documentElement.dataset.build ?? null) !== BUILD || sheet() !== BUILD) throw new Error('page, style and program are of different builds');
  const shell = await import('./start.js');
  if (shell.BUILD !== BUILD) throw new Error('the programs are of different builds');
  await shell.start();
  try { window.sessionStorage.removeItem(TRIED); } catch { /* none */ }
} catch (err) {
  console.error('[shell]', err);
  if (!onceMore()) wayOut();
}
