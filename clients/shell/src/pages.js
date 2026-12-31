// An answer, page by page and letter by letter. `parts` as turnParts() gives them: { kind, text, speaker }.
import { LINE } from '../../bridge3d/src/turn-text.js';
import { el } from './view.js';

const STOP = /[。！？…，、!?.,\n]/u;
const LONG = /[。！？…!?]/u;
const SHORT = /[，、]/u;

/**
 * The parts on pages: as many whole ones as `fits(parts)` takes. One that does not fit goes to the next page whole; one
 * that is longer than a page is cut behind a mark, else where the page ends. Narration takes its line along to the next,
 * and each paragraph of it is one by itself.
 */
export function paginate(parts, fits) {
  const pages = [];
  let page = [];
  const push = () => { if (page.length) pages.push(page); page = []; };
  const whole = parts.flatMap((part) => (part.kind === LINE ? [part] : part.text.split(/\n{2,}/u).filter((text) => text.trim()).map((text) => ({ ...part, text }))));
  for (const part of whole) {
    if (fits([...page, part])) { page.push(part); continue; }
    push();
    const chars = [...part.text];
    let start = 0;
    const piece = (end) => ({ ...part, text: chars.slice(start, end).join('') });
    while (start < chars.length) {
      // Try only a page's worth, even when the answer goes on for many pages. Always take at least one character.
      let end = start + 1, limit = chars.length + 1;
      while (end + 1 < limit) {
        const next = Math.min(limit - 1, end + (end - start));
        if (!fits([piece(next)])) { limit = next; break; }
        end = next;
      }
      while (end + 1 < limit) {
        const mid = Math.floor((end + limit) / 2);
        if (fits([piece(mid)])) end = mid;
        else limit = mid;
      }
      if (end === chars.length) { page.push(piece(end)); break; }
      let mark = end;
      while (mark > start && (!STOP.test(chars[mark - 1]) || STOP.test(chars[mark]))) mark -= 1;
      if (mark > start) end = mark;
      pages.push([piece(end)]);
      start = end;
    }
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
