// An answer, page by page and letter by letter. `parts` as turnParts() gives them: { kind, text, speaker }.
import { LINE } from '../../bridge3d/src/turn-text.js';
import { el } from './view.js';

const STOP = /[。！？…，、!?]+/gu;
const LONG = /[。！？…!?]/u;
const SHORT = /[，、]/u;

const cutAt = (text, at) => { const c = [...text]; return [c.slice(0, at).join(''), c.slice(at).join('')]; };

/**
 * The parts on pages: as many whole ones as `fits(parts)` takes. One that does not fit goes to the next page whole; one
 * that is longer than a page is cut behind a mark, else where the page ends. Narration takes its line along to the next.
 */
export function paginate(parts, fits) {
  const pages = [];
  let page = [];
  const push = () => { if (page.length) pages.push(page); page = []; };
  for (const part of parts) {
    if (fits([...page, part])) { page.push(part); continue; }
    push();
    let rest = part;
    while (!fits([rest])) {
      const long = [...rest.text].length;
      if (long < 2) break;
      let at = 0;
      for (const m of rest.text.matchAll(STOP)) {
        const end = [...rest.text.slice(0, m.index + m[0].length)].length;
        if (end < long && fits([{ ...rest, text: cutAt(rest.text, end)[0] }])) at = end;
      }
      if (!at) { at = long - 1; while (at > 1 && !fits([{ ...rest, text: cutAt(rest.text, at)[0] }])) at -= 1; }
      const [head, tail] = cutAt(rest.text, at);
      pages.push([{ ...rest, text: head }]);
      if (!tail.trim()) { rest = null; break; }
      rest = { ...rest, text: tail };
    }
    if (rest) page.push(rest);
  }
  push();
  return pages;
}

/** One part as it is read. `of`: whose name is above the text already: only another one's is said. `letters`: takes each letter's element. */
export function drawPart(part, { of = null, letters = null } = {}) {
  const line = part.kind === LINE;
  const text = line ? `「${part.text}」` : part.text;
  const out = el('p', { class: line ? 's' : 'n' });
  if (line && part.speaker && part.speaker !== of) out.append(el('b', { class: 'by', textContent: part.speaker }));
  if (!letters) { out.append(text); return out; }
  for (const c of text) { const s = el('span', { class: 'ch', textContent: c }); letters.push(s); out.append(s); }
  return out;
}

/** Show the letters one after another; they stand where they will be from the beginning. `finish()`: all of them now. */
export function typeOut(letters, { ms = 34, still = false } = {}) {
  let i = 0;
  let timer = null;
  let over;
  const finished = new Promise((r) => { over = r; });
  function finish() {
    clearTimeout(timer);
    for (; i < letters.length; i += 1) letters[i].classList.add('in');
    over();
  }
  function step() {
    if (i >= letters.length) { over(); return; }
    const c = letters[i].textContent;
    letters[i].classList.add('in');
    i += 1;
    timer = setTimeout(step, ms * (LONG.test(c) ? 8 : SHORT.test(c) ? 4 : 1));
  }
  if (still || ms <= 0) finish(); else step();
  return { finish, finished, stop() { clearTimeout(timer); }, get busy() { return i < letters.length; } };
}
