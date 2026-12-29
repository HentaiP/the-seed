// Client-side input checks that mirror RFC-0004 §2.4 (character name), §2.5 (action) and §2.11 (support text).
// The server is authoritative; these only give earlier, friendlier feedback. Lengths count Unicode code points
// (what the server counts), not UTF-16 units.
//
// The character-name rule is the server's (`play_names.py`): after NFC and stripping, 2 to 24 characters from a fixed
// table of code point ranges (Han, kana, Latin letters, ASCII and full-width digits, and 々 〆 ー ｰ ゝ ゞ ヽ ヾ ﾞ ﾟ), with a
// single space, ·, ・ or - only between two of them, and ﾞ or ﾟ only right after a half-width katakana letter that takes
// it (one character with it). The table below is a copy of the server's `_LETTER_RANGES`: the
// decision never asks the runtime's Unicode data what a letter is, so every browser and Node version decides the same
// (checked code point by code point against the server on several Node and Python versions; see README). A U+FEFF
// (byte order mark) is not in the table and is not stripped: a name with one anywhere is refused.

export const NAME_MIN = 2;
export const NAME_MAX = 24;
export const APPEARANCE_MAX = 200;
export const ACTION_MAX = 500;
export const ACTION_MAX_LINES = 5;
export const SUPPORT_MAX = 1000;

// Built-in reserved names (RFC-0004 §2.4). NPC names and the deployment's `reserved_names` are only known to the
// server, which answers 422 invalid_name with details.reason "reserved".
export const BUILTIN_RESERVED = ['GM', 'Admin', 'System'];

// space, middle dot ·, katakana middle dot ・, hyphen-minus (the half-width ･ U+FF65 is not one, and not in the table)
export const NAME_SEPARATORS = Object.freeze([' ', '·', '・', '-']);
const SEPARATORS = new Set(NAME_SEPARATORS);

// Inclusive ranges of the code points a name may hold, sorted and disjoint: the server's `_LETTER_RANGES`, entry for
// entry. Left out on purpose (as on the server): modifier letters (ʰ …), ª º µ × ÷, subscript and superscript letters
// (ₐ …), IPA Extensions, Latin Extended-C/D/E, 〇, Roman numerals, hentaigana, ･, every other script.
export const NAME_LETTER_RANGES = Object.freeze([
  [0x0030, 0x0039],   // ASCII digits 0-9
  [0x0041, 0x005A],   // Basic Latin A-Z
  [0x0061, 0x007A],   // Basic Latin a-z
  [0x00C0, 0x00D6],   // Latin-1 letters À-Ö (× U+00D7 follows)
  [0x00D8, 0x00F6],   // Latin-1 letters Ø-ö (÷ U+00F7 follows)
  [0x00F8, 0x00FF],   // Latin-1 letters ø-ÿ
  [0x0100, 0x017F],   // Latin Extended-A
  [0x0180, 0x024F],   // Latin Extended-B
  [0x1E00, 0x1EFF],   // Latin Extended Additional
  [0x3005, 0x3006],   // 々 〆
  [0x3041, 0x3096],   // Hiragana letters
  [0x309D, 0x309E],   // ゝ ゞ
  [0x309F, 0x309F],   // ゟ
  [0x30A1, 0x30FA],   // Katakana letters
  [0x30FC, 0x30FE],   // ー ヽ ヾ
  [0x30FF, 0x30FF],   // ヿ
  [0x31F0, 0x31FF],   // Katakana Phonetic Extensions
  [0x3400, 0x4DBF],   // CJK Unified Ideographs Extension A
  [0x4E00, 0x9FFF],   // CJK Unified Ideographs
  [0xF900, 0xFA6D],   // CJK Compatibility Ideographs (U+FA6E-U+FA6F unassigned)
  [0xFA70, 0xFAD9],   // CJK Compatibility Ideographs (U+FADA-U+FAFF unassigned)
  [0xFF10, 0xFF19],   // Full-width digits
  [0xFF21, 0xFF3A],   // Full-width Latin A-Z
  [0xFF41, 0xFF5A],   // Full-width Latin a-z
  [0xFF66, 0xFF9D],   // Half-width katakana letters, incl. ｰ U+FF70
  [0xFF9E, 0xFF9F],   // ﾞ ﾟ half-width voiced/semi-voiced marks
  [0x20000, 0x2A6DF], // CJK Unified Ideographs Extension B
  [0x2A700, 0x2B739], // CJK Unified Ideographs Extension C
  [0x2B740, 0x2B81D], // CJK Unified Ideographs Extension D
  [0x2B820, 0x2CEA1], // CJK Unified Ideographs Extension E
  [0x2CEB0, 0x2EBE0], // CJK Unified Ideographs Extension F
  [0x2EBF0, 0x2EE5D], // CJK Unified Ideographs Extension I
  [0x2F800, 0x2FA1D], // CJK Compatibility Ideographs Supplement
  [0x30000, 0x3134A], // CJK Unified Ideographs Extension G
  [0x31350, 0x323AF], // CJK Unified Ideographs Extension H
].map((r) => Object.freeze(r)));

// The half-width katakana letters each mark makes another letter of (the server's `_TAKES`), and the letters names are
// compared by as `l·`: what follows one follows a separator.
const TAKES = new Map([['ﾞ', new Set('ｳｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾊﾋﾌﾍﾎﾜｦ')], ['ﾟ', new Set('ﾊﾋﾌﾍﾎ')]]);
const ENDS_IN_A_SEPARATOR = new Set('Ŀŀ');

const EMOJI = /\p{Extended_Pictographic}|\p{Regional_Indicator}|[⃣️\u{1F3FB}-\u{1F3FF}]/u;
const CONTROL = /\p{Cc}/u;

function codePoints(s) {
  return Array.from(s);
}

/** True when `ch` (one code point, already NFC) may stand in a name between separators: the server's `_letter`. */
export function isNameLetter(ch) {
  const cp = typeof ch === 'string' && ch.length > 0 ? ch.codePointAt(0) : -1;
  if (cp < 0 || String.fromCodePoint(cp) !== ch) return false;
  let low = 0;
  let high = NAME_LETTER_RANGES.length - 1;
  while (low <= high) {                       // binary search, like the server's bisect
    const mid = (low + high) >> 1;
    const [from, to] = NAME_LETTER_RANGES[mid];
    if (cp < from) high = mid - 1;
    else if (cp > to) low = mid + 1;
    else return true;
  }
  return false;
}

const INVISIBLE = /^[\p{C}\p{Z}\p{M}]$/u;

/** How to show a refused character in a message: itself, or `U+XXXX` when it would be invisible (U+FEFF, marks…). */
export function describeNameChar(ch) {
  const cp = String(ch).codePointAt(0);
  if (cp === undefined) return '';
  return INVISIBLE.test(ch) ? `U+${cp.toString(16).toUpperCase().padStart(4, '0')}` : ch;
}

// What Python's str.strip() removes (str.isspace: Unicode White_Space, bidi WS/B/S, and Zs), which is not quite what
// String.prototype.trim() removes (trim also takes U+FEFF; strip also takes U+001C..U+001F and U+0085).
const PY_SPACE = '\t\n\v\f\r\x1c\x1d\x1e\x1f \x85\xa0\u1680\u2000\u2001\u2002\u2003\u2004\u2005\u2006\u2007\u2008'
  + '\u2009\u200a\u2028\u2029\u202f\u205f\u3000';
const PY_STRIP = new RegExp(`^[${PY_SPACE}]+|[${PY_SPACE}]+$`, 'gu');

// What the server refuses as a control character in plain text (play_names._control): Cc, Cf, Cs, Co, and the two line
// and paragraph separators, except that line feeds are allowed where the server allows them. Cn (unassigned) is left to
// the server: which code points are unassigned depends on the Unicode version the browser and the server each carry, so
// refusing one here could refuse what a newer server takes; the server still refuses it there.
const PLAIN_CONTROL = /[\p{Cc}\p{Cf}\p{Cs}\p{Co}\u2028\u2029]/u;
const PLAIN_CONTROL_EXCEPT_NEWLINE = /(?!\n)[\p{Cc}\p{Cf}\p{Cs}\p{Co}\u2028\u2029]/u;

/** NFC, CRLF as one LF, then Python's str.strip: the server's `plain_text` before its checks. */
function plainForm(raw) {
  return String(raw ?? '').normalize('NFC').replace(/\r\n/g, '\n').replace(PY_STRIP, '');
}

/** NFC, then strip as the server does (`normal_name`). */
export function normalName(raw) {
  return String(raw ?? '').normalize('NFC').replace(PY_STRIP, '');
}

/**
 * JavaScript has no casefold. Among the allowed letters, ß expands to ss and five lowercase
 * letters decompose under casefold but not toLowerCase. Leave out marks after folding, as for İ.
 */
export function nameKey(name) {
  return String(name).normalize('NFKC').toLowerCase().replace(/ß/g, 'ss')
    .replace(/[ǰẖẗẘẙ]/gu, ch => ch.normalize('NFD')).replace(/[\p{Mn}\p{Me}]/gu, '');
}

/**
 * Check a character name. Returns `{ ok: true, name }` with the normalized name (NFC, trimmed), or
 * `{ ok: false, reason, chars? }` where reason is one of:
 * empty, too_short, too_long, emoji, control, chars, mark, separator, reserved.
 * `extraReserved` lets a caller add names it knows about (they are compared the same way).
 */
export function validateCharacterName(raw, extraReserved = []) {
  const name = normalName(raw);
  const cps = codePoints(name);
  if (cps.length === 0) return { ok: false, reason: 'empty' };
  if (EMOJI.test(name)) return { ok: false, reason: 'emoji' };
  if (CONTROL.test(name)) return { ok: false, reason: 'control' };
  const bad = [];
  for (const ch of cps) {
    if (SEPARATORS.has(ch)) continue;
    if (!isNameLetter(ch) && !bad.includes(ch)) bad.push(ch);
  }
  if (bad.length) return { ok: false, reason: 'chars', chars: bad };
  if (cps.some((ch, i) => TAKES.has(ch) && !TAKES.get(ch).has(cps[i - 1]))) return { ok: false, reason: 'mark' };
  let afterSeparator = true;                  // none first
  for (const ch of cps) {
    if (afterSeparator && SEPARATORS.has(ch)) return { ok: false, reason: 'separator' };
    afterSeparator = SEPARATORS.has(ch) || ENDS_IN_A_SEPARATOR.has(ch);
  }
  if (afterSeparator) return { ok: false, reason: 'separator' };
  if (cps.filter((ch) => !TAKES.has(ch)).length < NAME_MIN) return { ok: false, reason: 'too_short' };
  if (cps.length > NAME_MAX) return { ok: false, reason: 'too_long' };
  const key = nameKey(name);
  for (const reserved of [...BUILTIN_RESERVED, ...extraReserved]) {
    if (nameKey(reserved) === key) return { ok: false, reason: 'reserved' };
  }
  return { ok: true, name };
}

/** Check the optional appearance text. Returns `{ ok, value, reason? }`; reason is too_long or control. */
export function validateAppearance(raw) {
  const value = plainForm(raw);
  if (codePoints(value).length > APPEARANCE_MAX) return { ok: false, reason: 'too_long', value };
  if (PLAIN_CONTROL.test(value)) return { ok: false, reason: 'control', value };
  return { ok: true, value };
}

/**
 * Check an action (RFC-0004 §2.5): NFC, trimmed as the server does, 1–500 characters, no control characters except
 * line breaks, at most 5 lines. CRLF becomes one LF; a lone CR is not folded and is refused as a control character,
 * as on the server. Returns `{ ok, action, reason? }`; reason is empty, too_long, too_many_lines or control.
 */
export function validateAction(raw) {
  const action = plainForm(raw);
  const length = codePoints(action).length;
  if (length === 0) return { ok: false, reason: 'empty', action };
  if (length > ACTION_MAX) return { ok: false, reason: 'too_long', action };
  if (PLAIN_CONTROL_EXCEPT_NEWLINE.test(action)) return { ok: false, reason: 'control', action };
  if (action.split('\n').length > ACTION_MAX_LINES) return { ok: false, reason: 'too_many_lines', action };
  return { ok: true, action };
}

/** Check a support message (RFC-0004 §2.11): 1–1000 characters after trimming, no control characters except line breaks. */
export function validateSupportText(raw) {
  const text = plainForm(raw);
  const length = codePoints(text).length;
  if (length === 0) return { ok: false, reason: 'empty', text };
  if (length > SUPPORT_MAX) return { ok: false, reason: 'too_long', text };
  if (PLAIN_CONTROL_EXCEPT_NEWLINE.test(text)) return { ok: false, reason: 'control', text };
  return { ok: true, text };
}

/** Number of code points, for the live counters next to inputs. */
export function countChars(s) {
  return codePoints(String(s ?? '')).length;
}
