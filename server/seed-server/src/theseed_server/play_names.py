"""Character names and the text players send (RFC-0004 §2.4, §2.5, §2.11).

A character name is NFC-normalised and stripped, then 2 to 24 characters from the fixed table below, with a single
space, `·`, `・` or `-` allowed between two of them (never at either end, never two in a row). Nothing else: no emoji,
no control or format character, no other punctuation. Whether two names are the same name is not said here: a name that is
reserved (every NPC of the pack, the built-in ones, the deployment's `reserved_names`), taken or looked up is compared as
the world compares its players' (`theseed.core.text.fold_name`), and by no other rule.

That comparison leaves out a mark no letter took, so none is taken here: `ﾞ` and `ﾟ` stand only right after a half-width
katakana letter they make another letter of (`_TAKES`: `ｶﾞ`, `ﾊﾟ`), and with it are one character for the minimum of 2.
`Adminﾞ`, `Admin-ﾞ` and `ﾞ-Admin` are no names. And `Ŀ`, `ŀ` are an l and a `·` to it: what follows one follows a
separator. So what a name is compared as has the form of a name too: it is not empty, and has no separator at either end
and no two in a row. The rule is asked of a new name alone: a character that has another one keeps it.

The name rule is decided by the fixed table alone — code point ranges of writing-system blocks committed in this file,
never by the running Python's `unicodedata` database — so every interpreter version accepts and refuses the same
characters. `unicodedata` is used only where it is version-stable for this repertoire: NFC in `normal_name` (the
Unicode normalization stability policy freezes the NFC of an assigned character; every code point the table admits is
assigned in Unicode 16.0, the newest version the table was written against, and a runtime whose database predates a
newer assignment passes that code point through unchanged), and the category in `_control`/`plain_text`, which is not part
of the name decision.

The table (inclusive ranges; `_LETTER_RANGES` is the code itself):

* Han ideographs: CJK Unified Ideographs Extension A (U+3400–U+4DBF), the base block (U+4E00–U+9FFF), Extensions B
  (U+20000–U+2A6DF), C (U+2A700–U+2B739), D (U+2B740–U+2B81D), E (U+2B820–U+2CEA1), F (U+2CEB0–U+2EBE0),
  I (U+2EBF0–U+2EE5D), G (U+30000–U+3134A) and H (U+31350–U+323AF); CJK Compatibility Ideographs
  (U+F900–U+FA6D, U+FA70–U+FAD9) and their supplement (U+2F800–U+2FA1D). Unassigned code points inside a block
  (U+FA6E–U+FA6F, U+FADA–U+FAFF, the ends of Extensions C–G and I, etc.) are left out.
* Hiragana: U+3041–U+3096 and U+309F (ゟ); katakana: U+30A1–U+30FA and U+30FF (ヿ); Katakana Phonetic Extensions
  U+31F0–U+31FF; half-width katakana letters U+FF66–U+FF9D.
* Latin: Basic Latin letters A–Z a–z; Latin-1 Supplement letters U+00C0–U+00D6, U+00D8–U+00F6, U+00F8–U+00FF;
  Latin Extended-A U+0100–U+017F; Latin Extended-B U+0180–U+024F; Latin Extended Additional U+1E00–U+1EFF;
  full-width Latin letters U+FF21–U+FF3A, U+FF41–U+FF5A. IPA Extensions (U+0250–U+02AF) are not included: they
  are phonetic notation rather than letters of ordinary writing; nor are Latin Extended-C/D/E. Micro sign U+00B5 is
  not a Latin-1 letter here (it is a compatibility symbol for Greek mu).
* Digits: ASCII 0–9 and full-width ０–９.
* Extra marks of kana and name writing: 々 U+3005, 〆 U+3006, ー U+30FC, ｰ U+FF70, ゝ U+309D, ゞ U+309E,
  ヽ U+30FD, ヾ U+30FE, and the half-width voiced/semi-voiced marks ﾞ U+FF9E and ﾟ U+FF9F (after the letters that take
  them alone, see above).

Explicitly refused, though Unicode calls them letters or marks: Latin modifier letters (Lm, e.g. ʰ U+02B0, and the
rest of Spacing Modifier Letters U+02B0–U+02FF), the ordinal indicators ª U+00AA and º U+00BA, subscript and
superscript letters (e.g. ₐ U+2090–U+209C, ⁱ, ⁿ), the multiplication and division signs × U+00D7 and ÷ U+00F7, the
Roman numerals, 〇 U+3007, the ideographic iteration/voicing marks not listed above, hentaigana, Cyrillic, Greek and
every other script, and anything else not in the table.

Separators are the ASCII space, `·` U+00B7, `・` U+30FB and `-` U+002D only, and only between two table characters.
The half-width katakana middle dot ･ U+FF65 is not a separator and not in the table: it is refused, like any other
character outside the table. (`fold_name` turns it into `・` under NFKC, so admitting it would give a second spelling for
`・`-separated names; keeping it out is the simpler rule.)

A leading byte order mark U+FEFF is always refused, never stripped: U+FEFF is not in the table and `normal_name` only
strips whitespace, so a name with U+FEFF anywhere (first or not) has the "character" problem.
"""

from __future__ import annotations

import bisect
import unicodedata

NAME_MIN, NAME_MAX = 2, 24
SEPARATORS = {" ", "·", "・", "-"}
EXTRA_LETTERS = {"々", "〆", "ー", "ｰ", "ゝ", "ゞ", "ヽ", "ヾ", "ﾞ", "ﾟ"}
ACTION_MAX, ACTION_LINES = 500, 5
MESSAGE_MAX = 1000
APPEARANCE_MAX = 200

# Inclusive ranges of allowed code points, sorted and disjoint: the single source of the letter decision.
_LETTER_RANGES: tuple[tuple[int, int], ...] = (
    (0x0030, 0x0039),   # ASCII digits 0-9
    (0x0041, 0x005A),   # Basic Latin A-Z
    (0x0061, 0x007A),   # Basic Latin a-z
    (0x00C0, 0x00D6),   # Latin-1 letters À-Ö (× U+00D7 follows)
    (0x00D8, 0x00F6),   # Latin-1 letters Ø-ö (÷ U+00F7 follows)
    (0x00F8, 0x00FF),   # Latin-1 letters ø-ÿ
    (0x0100, 0x017F),   # Latin Extended-A
    (0x0180, 0x024F),   # Latin Extended-B
    (0x1E00, 0x1EFF),   # Latin Extended Additional
    (0x3005, 0x3006),   # 々 〆
    (0x3041, 0x3096),   # Hiragana letters
    (0x309D, 0x309E),   # ゝ ゞ
    (0x309F, 0x309F),   # ゟ
    (0x30A1, 0x30FA),   # Katakana letters
    (0x30FC, 0x30FE),   # ー ヽ ヾ
    (0x30FF, 0x30FF),   # ヿ
    (0x31F0, 0x31FF),   # Katakana Phonetic Extensions
    (0x3400, 0x4DBF),   # CJK Unified Ideographs Extension A
    (0x4E00, 0x9FFF),   # CJK Unified Ideographs
    (0xF900, 0xFA6D),   # CJK Compatibility Ideographs (U+FA6E-U+FA6F unassigned)
    (0xFA70, 0xFAD9),   # CJK Compatibility Ideographs (U+FADA-U+FAFF unassigned)
    (0xFF10, 0xFF19),   # Full-width digits
    (0xFF21, 0xFF3A),   # Full-width Latin A-Z
    (0xFF41, 0xFF5A),   # Full-width Latin a-z
    (0xFF66, 0xFF9D),   # Half-width katakana letters, incl. ｰ U+FF70
    (0xFF9E, 0xFF9F),   # ﾞ ﾟ half-width voiced/semi-voiced marks
    (0x20000, 0x2A6DF),  # CJK Unified Ideographs Extension B
    (0x2A700, 0x2B739),  # CJK Unified Ideographs Extension C
    (0x2B740, 0x2B81D),  # CJK Unified Ideographs Extension D
    (0x2B820, 0x2CEA1),  # CJK Unified Ideographs Extension E
    (0x2CEB0, 0x2EBE0),  # CJK Unified Ideographs Extension F
    (0x2EBF0, 0x2EE5D),  # CJK Unified Ideographs Extension I
    (0x2F800, 0x2FA1D),  # CJK Compatibility Ideographs Supplement
    (0x30000, 0x3134A),  # CJK Unified Ideographs Extension G
    (0x31350, 0x323AF),  # CJK Unified Ideographs Extension H
)
assert all(high < next_low for (_, high), (next_low, _) in zip(_LETTER_RANGES, _LETTER_RANGES[1:])), \
    "the table must be sorted and disjoint"
_STARTS = tuple(low for low, _ in _LETTER_RANGES)
# The half-width katakana letters each mark makes another letter of: ｳ, ｶ-ﾄ, ﾊ-ﾎ, ﾜ, ｦ and ﾞ; ﾊ-ﾎ and ﾟ.
_TAKES = {"ﾞ": frozenset("ｳｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾊﾋﾌﾍﾎﾜｦ"), "ﾟ": frozenset("ﾊﾋﾌﾍﾎ")}
_ENDS_IN_A_SEPARATOR = frozenset("Ŀŀ")        # compared as `l·`


def _letter(ch: str) -> bool:
    """Whether `ch` is in the fixed table; nothing here asks `unicodedata` anything."""
    code_point = ord(ch)
    index = bisect.bisect_right(_STARTS, code_point) - 1
    return index >= 0 and code_point <= _LETTER_RANGES[index][1]


def name_problem(name: str) -> str | None:
    """Why `name` (already NFC and stripped) is not a character name's form, else None."""
    if len(name) > NAME_MAX or sum(ch not in _TAKES for ch in name) < NAME_MIN:
        return "length"
    previous, previous_separator = "", True       # no separator first
    for ch in name:
        if ch in SEPARATORS:
            if previous_separator:
                return "separator"
            previous_separator = True
        elif ch in _TAKES:
            if previous not in _TAKES[ch]:
                return "mark"
        elif _letter(ch):
            previous_separator = ch in _ENDS_IN_A_SEPARATOR
        else:
            return "character"
        previous = ch
    if previous_separator:
        return "separator"
    return None


def normal_name(value: str) -> str:
    """NFC-normalised and stripped. NFC is stable for the table's characters across Unicode versions (normalization
    stability; the table excludes unassigned code points), so this step cannot make the name depend on the running
    Python's Unicode database."""
    return unicodedata.normalize("NFC", value).strip()


def _control(ch: str) -> bool:
    return unicodedata.category(ch) in ("Cc", "Cf", "Cs", "Co", "Cn") or ch in ("\u2028", "\u2029")


def _variation(base: str, selector: str) -> bool:
    """Check the base, not whether a font has the particular glyph."""
    if base == " " and selector in ("\ufe0e", "\ufe0f"):  # shared text cases: presentation after a space
        return True
    if selector in "\u180b\u180c\u180d\u180f":
        return base.isalpha() and unicodedata.name(base, "").startswith("MONGOLIAN ")
    if "\U000e0100" <= selector <= "\U000e01ef":
        return unicodedata.name(base, "").startswith(("CJK UNIFIED IDEOGRAPH-", "CJK COMPATIBILITY IDEOGRAPH-"))
    return "\ufe00" <= selector <= "\ufe0f" and unicodedata.category(base)[0] in "LNSP"


def plain_text(value: str, *, max_chars: int, max_lines: int | None = None, newlines: bool = True) -> str | None:
    """`value` NFC-normalised and stripped when it is 1 to `max_chars` characters with visible text and no control character (line feeds
    allowed when `newlines`, at most `max_lines` lines; a CR LF is taken as one line feed), else None."""
    from theseed.core.text import has_visible_text, visible_form
    text = unicodedata.normalize("NFC", value).replace("\r\n", "\n").strip()
    if not 1 <= len(text) <= max_chars or not has_visible_text(text):
        return None
    for i, ch in enumerate(text):
        if ch == "\n" and newlines:
            continue
        if _control(ch) or not visible_form(ch) and not (i and _variation(text[i - 1], ch)):
            return None
    if max_lines is not None and text.count("\n") + 1 > max_lines:
        return None
    return text
