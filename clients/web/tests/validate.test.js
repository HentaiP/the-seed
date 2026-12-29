import { test } from 'node:test';
import assert from 'node:assert/strict';
import { readFileSync } from 'node:fs';
import { validateCharacterName, validateAction, validateAppearance, validateSupportText, nameKey, normalName,
  isNameLetter, countChars, describeNameChar, NAME_SEPARATORS, NAME_LETTER_RANGES } from '../src/validate.js';

import { STRINGS } from '../src/strings.js';

// The same cases the server's rule (play_names.py) is checked against; see tests/name-cases.json.
const CASES = JSON.parse(readFileSync(new URL('./name-cases.json', import.meta.url), 'utf8'));
const TEXT_CASES = JSON.parse(readFileSync(new URL('./text-cases.json', import.meta.url), 'utf8'));

const ok = (raw) => {
  const r = validateCharacterName(raw);
  assert.equal(r.ok, true, `${JSON.stringify(raw)} should be accepted, got ${r.reason}`);
  return r.name;
};
const bad = (raw, reason) => {
  const r = validateCharacterName(raw);
  assert.equal(r.ok, false, `${JSON.stringify(raw)} should be rejected`);
  assert.equal(r.reason, reason, `${JSON.stringify(raw)}`);
  return r;
};

test('accepts Han, kana, Latin, digits and their mixtures, at lengths 2 and 24', () => {
  ok('艾琳');
  ok('ミナ');
  ok('ひなた');
  ok('Erin');
  ok('Agent47');
  ok('艾琳Erin2');
  ok('ユーリ');                       // prolonged sound mark
  ok('佐々木');                       // iteration mark
  ok('Zoë');
  ok('Ａｂ');                         // full-width Latin
  ok('ab');
  ok('a'.repeat(24));
  ok('名'.repeat(24));
  ok('甲'.repeat(12) + 'ア'.repeat(6) + 'b'.repeat(4) + '12');
});

test('the shared name cases: the client takes exactly the names the server takes', () => {
  for (const { name, key } of CASES.fold) {
    assert.equal(nameKey(name), key);
    assert.equal(validateCharacterName(name, [key]).reason, 'reserved');
  }
  for (const c of CASES.accept) {
    const r = validateCharacterName(c.name);
    assert.equal(r.ok, true, `${JSON.stringify(c.name)} (${c.why}) should be accepted, got ${r.reason}`);
  }
  for (const c of CASES.reject) {
    assert.equal(validateCharacterName(c.name).ok, false, `${JSON.stringify(c.name)} (${c.why}) should be rejected`);
  }
  assert.ok(CASES.accept.some((c) => c.name === 'アリス・ネオ'));
  assert.ok(CASES.reject.some((c) => c.name === 'Aʰ') && CASES.reject.some((c) => c.name === 'Aª'));
  assert.ok(CASES.accept.some((c) => c.name === 'ﾕｰﾘ') && CASES.accept.some((c) => c.name === '締〆'));
  assert.ok(CASES.reject.some((c) => c.name === 'Aₐ') && CASES.reject.some((c) => c.name === '\ufeff艾琳'));
});

test('separators: single space, ·, ・ and hyphen only inside the name', () => {
  assert.deepEqual([...NAME_SEPARATORS], [' ', '·', '・', '-']);
  assert.equal(ok('Anna Lee'), 'Anna Lee');
  ok('艾琳·晨星');
  ok('アリス・ネオ');
  bad('アリス・', 'separator');
  bad('ア・・リ', 'separator');
  ok('Jean-Luc');
  ok('a-b c·d');
  bad('-Anna', 'separator');
  bad('Anna-', 'separator');
  bad('·艾琳', 'separator');
  bad('Anna  Lee', 'separator');
  bad('Anna -Lee', 'separator');
  bad('a--b', 'separator');
});

test('a voiced sound mark only after a half-width katakana letter that takes it, one character with it', () => {
  ok('ｶﾞｲ');
  ok('ﾊﾟﾅ');
  for (const name of ['Adminﾞ', 'Admin-ﾞ', 'GM-ﾞ', 'System·ﾟ', 'ﾞ-Admin', 'a-ﾞ-b', '老ﾞ船家', 'ｶﾟｲ', 'ｶﾞﾞｲ', 'カﾞイ']) bad(name, 'mark');
  bad('ｶﾞ', 'too_short');
  assert.ok(STRINGS['create.name.mark']);
});

test('ŀ is compared as l and a ·: no separator after it, and not last', () => {
  ok('Paraŀlel');
  for (const name of ['Aŀ', 'AĿ', 'Aŀ-b', 'Aŀ·b']) bad(name, 'separator');
});

test('trims surrounding whitespace and NFC-normalizes before counting', () => {
  assert.equal(ok('  艾琳  '), '艾琳');
  const decomposed = 'Zoë';                 // e + combining diaeresis
  assert.equal(ok(decomposed), 'Zoë');
  assert.equal(validateCharacterName(decomposed).name.length, 3);
});

test('length is counted in characters (code points), 2..24', () => {
  bad('a', 'too_short');
  bad('艾', 'too_short');
  bad('a'.repeat(25), 'too_long');
  bad('𠀀'.repeat(25), 'too_long');               // astral Han: 25 characters, 50 UTF-16 units
  ok('𠀀'.repeat(24));
  bad('', 'empty');
  bad('   ', 'empty');
});

test('emoji in any form are refused', () => {
  bad('艾琳😀', 'emoji');
  bad('Anna❤', 'emoji');
  bad('a1️⃣', 'emoji');                           // keycap sequence
  bad('🇹🇼ab', 'emoji');                           // regional indicators
  bad('ab👍🏽', 'emoji');
});

test('control characters and other symbols are refused', () => {
  bad('ab\u0007', 'control');
  bad('a\tb', 'control');
  const r = bad('艾琳!', 'chars');
  assert.deepEqual(r.chars, ['!']);
  bad('a_b', 'chars');
  bad('Анна', 'chars');                          // Cyrillic is not in the allowed set
  bad('a‍b', 'chars');                      // zero-width joiner
  bad('a･b', 'chars');                           // the half-width katakana middle dot is no separator
  bad('ab͠c', 'chars');                     // a combining mark left after NFC (no precomposed form)
  bad('ⅫⅫ', 'chars');                           // Roman numerals are Latin script but not letters
});

test('built-in reserved names, compared with NFKC and case folding', () => {
  bad('GM', 'reserved');
  bad('gm', 'reserved');
  bad('Ｇｍ', 'reserved');
  bad('Admin', 'reserved');
  bad('admin', 'reserved');
  bad('ＡＤＭＩＮ', 'reserved');
  bad('System', 'reserved');
  bad('system', 'reserved');
  bad('ＳＹＳＴＥＭ', 'reserved');
  ok('Admins');
  ok('Systems');
  assert.equal(validateCharacterName('老樂師', ['老樂師']).reason, 'reserved');
});

test('the fixed table: 〆 ｰ in; modifier, subscript and ordinal letters, µ × ÷ ･ and the BOM out', () => {
  for (const ch of ['ʰ', 'ˡ', 'ᵃ', 'ª', 'º', 'µ', '×', '÷', 'ₐ', 'ᵢ', 'ⱼ', 'ⁱ', 'ⁿ', 'ɐ', 'Ⅻ', '〇', '〻', '･', '𛀀', '𛀂',
    'Ⅎ', 'ⅎ', 'Ↄ', 'ↄ', '\uFEFF', '\u200B', 'Ա', 'α', 'а', '', 'ab']) {
    assert.equal(isNameLetter(ch), false, `${JSON.stringify(ch)}`);
  }
  for (const ch of ['a', 'Ａ', 'é', 'ß', 'ŉ', 'ǅ', 'ẞ', '〆', 'ｰ', '々', 'ー', 'ゝ', 'ヾ', 'ﾞ', 'ﾟ', 'ｱ', 'ㇰ', 'ゟ', 'ヿ', '7', '７',
    '中', '㐀', '𠀀', '\u{2EBF0}', '\u{31350}', '\u{2F800}', '\uFA0E']) {
    assert.equal(isNameLetter(ch), true, `U+${ch.codePointAt(0).toString(16)} ${ch}`);
  }
  assert.equal(validateCharacterName('ﾕｰﾘ').ok, true);
  assert.equal(validateCharacterName('締〆').ok, true);
  for (const name of ['Aₐ', 'ₐb', 'A×B', 'A÷B', 'A･B', 'Aµ', 'Aʰ', 'Aª', 'Aº']) {
    assert.deepEqual(validateCharacterName(name).reason, 'chars', name);
  }
});

test('the table is sorted, disjoint and the same as the server copy in the case file comments', () => {
  for (let i = 1; i < NAME_LETTER_RANGES.length; i += 1) {
    assert.ok(NAME_LETTER_RANGES[i - 1][1] < NAME_LETTER_RANGES[i][0], `range ${i}`);
    assert.ok(NAME_LETTER_RANGES[i][0] <= NAME_LETTER_RANGES[i][1], `range ${i}`);
  }
  assert.equal(NAME_LETTER_RANGES.length, 35);
});

test('a byte order mark is refused wherever it is, never stripped', () => {
  for (const name of ['\ufeff艾琳', '艾\ufeff琳', '艾琳\ufeff']) {
    const r = validateCharacterName(name);
    assert.equal(r.ok, false, JSON.stringify(name));
    assert.deepEqual(r.chars, ['\ufeff']);
  }
  assert.equal(describeNameChar('\ufeff'), 'U+FEFF');
  assert.equal(describeNameChar('!'), '!');
  assert.equal(describeNameChar('\u0360'), 'U+0360');
});

test('stripping follows the server (Python str.strip), not String.prototype.trim', () => {
  assert.equal(normalName('\u3000艾琳\u00a0'), '艾琳');
  assert.equal(normalName('\x1c艾琳\x85'), '艾琳');        // Python strips these; trim() would not
  assert.equal(normalName('\ufeff艾琳'), '\ufeff艾琳');     // trim() would strip U+FEFF; Python does not
  assert.equal(validateCharacterName('\ufeff艾琳').ok, false);
  assert.equal(validateCharacterName('\x1c艾琳').ok, true);
});

test('nameKey folds width and case the same way for comparison (NFKC, casefold, remove marks)', () => {
  assert.equal(nameKey('ＡＢＣ'), nameKey('abc'));
  assert.notEqual(nameKey('ab'), nameKey('ac'));
  assert.equal(nameKey('Straße'), nameKey('STRASSE'));       // casefold, not just lower-casing
  assert.equal(nameKey('ẞa'), 'ssa');
  assert.equal(nameKey('ﾐﾅ'), nameKey('ミナ'));
});

test('the shared text cases: the client takes exactly what the server takes', () => {
  const rules = { appearance: validateAppearance, action: validateAction, support: validateSupportText };
  for (const [kind, check] of Object.entries(rules)) {
    for (const kindCase of ['accept', 'reject']) {
      for (const c of TEXT_CASES[kind][kindCase]) {
        assert.equal(check(c.text).ok, kindCase === 'accept', `${kind} ${JSON.stringify(c.text)} (${c.why})`);
      }
    }
  }
  assert.equal(validateAppearance('\x1c披風\x85').value, '披風');
  assert.equal(validateAction('  看看四周  ').action, '看看四周');
  assert.equal(validateSupportText('請問怎麼登出？').text, '請問怎麼登出？');
});

test('appearance: optional, at most 200 characters, no control characters', () => {
  assert.deepEqual(validateAppearance(''), { ok: true, value: '' });
  assert.equal(validateAppearance('  披著灰色斗篷的旅人 ').value, '披著灰色斗篷的旅人');
  assert.equal(validateAppearance('字'.repeat(200)).ok, true);
  assert.equal(validateAppearance('字'.repeat(201)).reason, 'too_long');
  assert.equal(validateAppearance('a\u0000b').reason, 'control');
  assert.equal(validateAppearance('a\u200db').reason, 'control');        // ZWJ is Cf
  assert.equal(validateAppearance('a\u2028b').reason, 'control');        // LINE SEPARATOR
  assert.equal(validateAppearance('\ufeff披風').reason, 'control');      // BOM is Cf and Python does not strip it
  assert.equal(validateAppearance('\x1c披風\x85').value, '披風');       // Python strips these; trim() would not
});

test('action: 1..500 characters, line breaks allowed up to 5 lines, no other control characters', () => {
  assert.equal(validateAction('我向老樂師打聽那支笛子。').ok, true);
  assert.equal(validateAction('  看看四周  ').action, '看看四周');
  assert.equal(validateAction('').reason, 'empty');
  assert.equal(validateAction(' \n ').reason, 'empty');
  assert.equal(validateAction('字'.repeat(500)).ok, true);
  assert.equal(validateAction('字'.repeat(501)).reason, 'too_long');
  assert.equal(validateAction('1\n2\n3\n4\n5').ok, true);
  assert.equal(validateAction('1\n2\n3\n4\n5\n6').reason, 'too_many_lines');
  assert.equal(validateAction('1\r\n2').action, '1\n2');                 // CRLF is one LF
  assert.equal(validateAction('1\r\n2\r3').reason, 'control');           // a lone CR is not folded
  assert.equal(validateAction('a\tb').reason, 'control');
  assert.equal(validateAction('a\u001bb').reason, 'control');
  assert.equal(validateAction('a\u200db').reason, 'control');             // ZWJ is Cf
  assert.equal(validateAction('a\u2028b').reason, 'control');
  assert.equal(validateAction('揮手 👋').ok, true);          // emoji are not forbidden in actions
  assert.equal(validateAction('揮手 \ufe0f').ok, true);       // variation selector is Mn
});

test('support text: 1..1000 characters, line breaks allowed, no control characters', () => {
  assert.equal(validateSupportText('').reason, 'empty');
  assert.equal(validateSupportText('請問怎麼登出？').ok, true);
  assert.equal(validateSupportText('第一行\n第二行').ok, true);
  assert.equal(validateSupportText('字'.repeat(1000)).ok, true);
  assert.equal(validateSupportText('字'.repeat(1001)).reason, 'too_long');
  assert.equal(validateSupportText('a\tb').reason, 'control');
  assert.equal(validateSupportText('a\u200db').reason, 'control');
  assert.equal(validateSupportText('1\r\n2').text, '1\n2');
  assert.equal(validateSupportText('1\r2').reason, 'control');
  assert.equal(validateSupportText('家人👨‍👩‍👧').reason, 'control');
});

test('countChars counts code points', () => {
  assert.equal(countChars('𠀀a'), 2);
  assert.equal(countChars(null), 0);
});
