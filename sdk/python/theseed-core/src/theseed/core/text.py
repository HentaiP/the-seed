"""Text safety: what a reader sees, what a terminal or a report may show, and JSON for a prompt.

Pure functions over strings and decoded values; nothing here reads or writes anything."""

from __future__ import annotations

import json
import re
import unicodedata

# json.dumps leaves these raw, and some readers count them as line breaks.
_RAW_LINE_BREAKS = str.maketrans({"\x85": "\\u0085", "\u2028": "\\u2028", "\u2029": "\\u2029"})


def decoded_nodes(data):
    """Every node of a decoded document, mapping keys included. Iterative: the document may be nested as deep as the
    parser allowed, and walking it must not need more stack than parsing it did."""
    stack = [data]
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, dict):
            stack.extend(node.values())
            stack.extend(node.keys())
        elif isinstance(node, (list, tuple, set, frozenset)):
            stack.extend(node)


def decoded_strings(data):
    """Every string of a decoded document (see `decoded_nodes`)."""
    return (node for node in decoded_nodes(data) if isinstance(node, str))


def _short(e: Exception) -> str:
    return " ".join(str(e).split())[:140]


SHOWN_CHARS = 60      # how much of a text value an error message quotes


def _show(v) -> str:
    """A value from a Seed file as an error message may quote it, bounded whatever the value is. Text is cut at
    SHOWN_CHARS, an integer too big to print is described by its size, and a collection (indeed anything that is not
    a plain scalar) is named by its type and never walked or rendered, so neither nesting depth nor shared
    sub-structures can make a diagnostic cost more than the diagnostic's own length."""
    if v is None or isinstance(v, (bool, float)):
        return repr(v)
    if isinstance(v, int):
        return repr(v) if v.bit_length() <= 64 else f"(an integer of {v.bit_length()} bits)"
    if isinstance(v, str):
        text = repr(v[:SHOWN_CHARS])
        return text if len(v) <= SHOWN_CHARS else text[:-1] + "…" + text[-1]
    return f"(a {type(v).__name__})"


# One message names at most this many keys or names; a mapping with thousands of them is described by a count.
MAX_LISTED_ITEMS = 10


def _bounded(text: str, limit: int = 400) -> str:
    """One whole message, cut at `limit` characters."""
    return text if len(text) <= limit else text[:limit] + "…"


def _list_text(items, limit: int = MAX_LISTED_ITEMS) -> str:
    """A bounded rendering of a collection of names: `['a', 'b']`, or `['a', 'b', … and 40 more]`.

    Every item goes through `_show`, never through `str()`: a YAML key can be an integer with thousands of
    digits (hexadecimal literals have no length limit in Python), and turning one into decimal text raises
    ValueError. At most `limit` items are rendered, so the cost is bounded too.
    """
    shown, more = [], 0
    for item in items:
        if len(shown) < limit:
            shown.append(_show(item))
        else:
            more += 1
    return "[" + ", ".join(shown) + (f", … and {more} more" if more else "") + "]"


ECHO_CHARS = 200      # how much of a caller's input one message quotes back


def bounded_repr(value, limit: int = ECHO_CHARS) -> str:
    """repr() of user input, cut before it can inflate a message."""
    if isinstance(value, str):
        return repr(value[:limit])[:-1] + ("…'" if len(value) > limit else "'")
    try:
        text = repr(value)
    except (RecursionError, ValueError):
        return f"<{type(value).__name__}>"
    return text if len(text) <= limit else text[:limit] + "…"


LISTED_NAMES = 8           # caller-supplied names one message quotes
NAME_ECHO_CHARS = 40       # characters of each of them


def describe_names(names, limit: int = LISTED_NAMES, width: int = NAME_ECHO_CHARS) -> str:
    """A short, bounded rendering of caller-supplied names (a request can hold thousands of them): sorted, at most
    `limit` of them, each cut at `width` characters, and how many more there are."""
    ordered = sorted(names, key=str)
    shown = [bounded_repr(name, width) for name in ordered[:limit]]
    hidden = len(ordered) - len(shown)
    return "[" + ", ".join(shown) + (f", … and {hidden} more" if hidden else "") + "]"


def safe_line(value) -> str:
    """Zone text as one printable line for terminal and audit output: line breaks, control characters and invisible
    or bidi marks (fillers and variation selectors included) become visible escapes (`\\n`, `\\x1b`, `\\u202e`), so a
    hostile file or directory name cannot start a line of its own, drive the terminal or look like another name.
    Ordinary text, CJK included, is unchanged."""
    return "".join(ch if ch == " " or (ch.isprintable() and ord(ch) not in _INVISIBLE_TABLE)
                   else ch.encode("unicode_escape").decode("ascii") for ch in str(value))


def display_text(text) -> str:
    """Multi-line text (a request, a reply) as a terminal may show it. Line breaks and tabs stay, so the layout is the
    text's own; every other control character (escape sequences, carriage returns, C1 controls), every format
    character, filler or other invisible code point, every separator that is not a plain space and every code point
    that is not text at all (unpaired surrogates, private use, unassigned) becomes a visible escape (`\\x1b`, `\\u202e`).
    Spaces of the ordinary kinds (NBSP, the ideographic space) are kept. Only what is shown changes; the text itself,
    and with it any request payload, is not touched."""
    out = []
    for ch in str(text):
        if ch in " \n\t" or unicodedata.category(ch) == "Zs" or (ch.isprintable() and ord(ch) not in _INVISIBLE_TABLE):
            out.append(ch)
        else:
            out.append(ch.encode("unicode_escape").decode("ascii"))
    return "".join(out)


# Code points that render as nothing but are not format characters (category Cf). Together with the Cf characters
# (zero-width spaces and joiners, bidi controls, the BOM, soft hyphen, tag characters) these are what can sit in front
# of a marker or a heading and make it look like something else to a checker.
#   * the rest of Unicode's Default_Ignorable_Code_Point property, assigned and reserved: the fillers, the Khmer
#     inherent vowels, the variation selectors (U+FE00-U+FE0F and the 240 of the supplement, U+E0100-U+E01EF, which
#     are category Mn, not Cf), the Mongolian free variation selectors, and the reserved ranges that are ignorable by
#     definition (U+2065, U+FFF0-U+FFF8, plane 14's block U+E0000-U+E0FFF, tag characters included);
#   * U+2800, the Braille blank: it looks like a space and is neither whitespace nor ignorable;
#   * the control characters that are not whitespace. Whitespace of every kind needs no entry: each Zs, Zl and Zp code
#     point is `str.isspace()`, so `strip()`, `lstrip()` and `split()` already remove it, and no Me (enclosing mark) is
#     ignorable. Other combining marks (Mn) draw on the character before them: visible, not a filler.
_IGNORABLE_RANGES = ((0x034F, 0x034F), (0x115F, 0x1160), (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180F, 0x180F),
                     (0x2065, 0x2065), (0x3164, 0x3164), (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8),
                     (0xE0000, 0xE0FFF))
_BLANK_RANGES = ((0x2800, 0x2800),)
_CONTROL_RANGES = ((0x00, 0x08), (0x0E, 0x1B), (0x7F, 0x84), (0x86, 0x9F))
_INVISIBLE_TABLE = {cp: None for lo, hi in _IGNORABLE_RANGES + _BLANK_RANGES + _CONTROL_RANGES
                    for cp in range(lo, hi + 1)}
_SURROGATE_RE = re.compile("[" + chr(0xD800) + "-" + chr(0xDFFF) + "]")


def has_unpaired_surrogate(text: str) -> bool:
    """Whether `text` holds a surrogate code point. A Python string holds a valid non-BMP character as one code point, so
    any surrogate in it is unpaired: it cannot be encoded as UTF-8 (a report, a request body or a terminal refuses it)."""
    return not text.isascii() and _SURROGATE_RE.search(text) is not None


def replace_surrogates(text: str) -> str:
    """`text` with every surrogate code point replaced by U+FFFD, so that it can be encoded."""
    return text if text.isascii() else _SURROGATE_RE.sub(chr(0xFFFD), text)


#: The depth every untrusted JSON document read here may nest: far deeper than anything the Seed expects (a model
#: response schema is four levels deep at most, a save snapshot five) and low enough that the limit is checked before
#: the parser builds the structure. It is this explicit bound, not the json parser's recursion limit (which a version
#: may not have: 3.15 decodes arbitrarily deep input), that keeps a deep document away from any code that walks it.
MAX_JSON_DEPTH = 16


def json_nesting_exceeds(text: str, limit: int = MAX_JSON_DEPTH) -> bool:
    """Whether a JSON text opens more than `limit` arrays or objects at once: brackets are counted outside string
    literals only (a bracket inside one is text, and an escaped character there is one character: `"\\""` closes
    nothing), so `"[["` is not nesting. Iterative over the text, so the check cannot overflow; invalid JSON is scanned
    like any text and the parser still judges it. The explicit depth guard of every JSON reader here, the same on
    every Python version."""
    return _nesting_exceeds(text, limit)


def _nesting_exceeds(text: str, limit: int, start: int | None = None) -> bool:
    """With a start, count only the first container there, not any trailing prose."""
    depth = 0
    in_string = False
    escaped = False
    for ch in text if start is None else text[start:]:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch == "[" or ch == "{":
            depth += 1
            if depth > limit:
                return True
        elif ch == "]" or ch == "}":
            if depth:
                depth -= 1
                if not depth and start is not None:
                    break
    return False


# The two joiners (ZWNJ, ZWJ) are format characters a pack may use: emoji sequences and the spelling of several scripts
# (Persian, Indic) need them. They hide nothing: `visible_form` removes them with every other Cf character, so a marker,
# a heading or an emptiness check is decided on the text without them.
ALLOWED_FORMAT = frozenset((chr(0x200C), chr(0x200D)))


def format_characters(text: str) -> list[str]:
    """The distinct format characters (Unicode category Cf) in `text` that a pack's files may not hold, as sorted
    `U+XXXX` strings: every one but the joiners (`ALLOWED_FORMAT`)."""
    if text.isascii():
        return []
    return sorted(f"U+{ord(c):04X}" for c in set(text) if unicodedata.category(c) == "Cf" and c not in ALLOWED_FORMAT)


def strip_format_characters(text: str) -> str:
    """`text` without any of its format characters (category Cf), the joiners included."""
    return text if text.isascii() else "".join(c for c in text if unicodedata.category(c) != "Cf")


def visible_form(text: str) -> str:
    """`text` as a reader sees it, which is what every marker, delimiter, heading and emptiness check looks at: format
    characters and the code points that render as nothing (see `_INVISIBLE_TABLE`) are removed, so a zero-width or bidi
    prefix cannot hide a reserved line from a check that a reader (or a model) would still recognise, and text made of
    nothing else cannot pass for content. Whitespace is left for the caller's `strip()` or `split()`."""
    if text.isascii() and text.isprintable():
        return text
    return strip_format_characters(text).translate(_INVISIBLE_TABLE)


#: what no line of somebody else's text in a request may begin with, as `line_head` reads it: a section of the engine's
#: (`theseed.core.sections`), and the edge of a persona's or a memory's block
SECTION_HEADS = ("【", "=====")
_SECTION_FORMS = str.maketrans("〖⟦═⹀🟰", "【【===")


def line_head(line: str) -> str:
    """`line` as its beginning is compared with that of a section: as a reader sees it (`visible_form`), each letter the plain one
    it is a form of (NFKD: `＝` is `=`, the vertical `︻` is `【`), without the marks that are drawn on or around another
    character (Mn, Me: one before a `【`, or on it, hides it from nobody but a program), and without what space it begins with. To
    be compared, never to be shown: marks that belong to a letter are gone too."""
    if line.isascii() and line.isprintable():
        return line.lstrip()
    plain = visible_form(unicodedata.normalize("NFKD", visible_form(line)))
    return "".join(ch for ch in plain if unicodedata.category(ch) not in ("Mn", "Me")).lstrip().translate(_SECTION_FORMS)


def has_visible_text(text: str) -> bool:
    """Whether `text` says anything once what a reader cannot see is set aside: the one emptiness test of the module."""
    return bool(visible_form(text).strip())


def reject_format_characters(text: str, where: str, errors: list[str]) -> None:
    """Format characters (category Cf, the joiners excepted) are an error anywhere in a file that can reach a prompt or
    name an identity: they are invisible and make two names that look the same differ. A single leading BOM never gets
    here: `read_text` consumed it. A reserved marker or heading cannot hide behind one that is allowed: those checks read
    `visible_form`."""
    found = format_characters(text)
    if found:
        errors.append(f"{where}: contains invisible format characters ({', '.join(found[:6])}{', ...' if len(found) > 6 else ''}); "
                      "zero-width, bidi and similar characters are refused")


def _text(v) -> bool:
    return isinstance(v, str) and has_visible_text(v)


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    return str(obj)


def dump_json(obj, indent: int | None = None) -> str:
    """JSON for a prompt. CJK stays readable; the three code points json.dumps leaves raw that some readers
    treat as line breaks (NEL, LS, PS) are escaped, so a dump without `indent` is one line, always."""
    return json.dumps(_jsonable(obj), ensure_ascii=False, indent=indent).translate(_RAW_LINE_BREAKS)


def report_text(value) -> str:
    """`value` as one line of what a reader sees: the single normalisation behind the deterministic prechecks and every
    report, so that what is checked is what is shown. Whitespace of every kind (line breaks, tabs, NBSP, the ideographic
    space) collapses to one space; format characters, fillers, variation selectors and every other code point that
    renders as nothing (`visible_form`) are removed; unpaired surrogates, which no report can encode, become U+FFFD.
    `pr<ZWSP>ompt`, `system<NBSP><NBSP>prompt` and a reply of nothing but zero-width characters therefore read here as they
    read on the page. The original text is kept by whoever calls this, for the checks that need it exactly (an evidence
    quote must be a piece of the reply as the model wrote it)."""
    flat = replace_surrogates(" ".join(str(value).split()))
    return " ".join(visible_form(flat).split())


# --------------------------------------------------------------------------- names, as they are compared


def fold_name(text: str) -> str:
    """`text` as names are compared: its compatibility form (NFKC: full-width and other variants are
    their plain letters), without what a reader does not see as a letter of its own (`visible_form`: format characters
    such as zero-width spaces, joiners and bidi marks, variation selectors, the combining grapheme joiner, the Hangul
    fillers and the other ignorable code points; and every combining mark left once NFKC composed what it could, so
    a stray accent does not hide a name), folded for case, its runs of whitespace made one space and its ends
    stripped. A mark that is part of a letter in its script (one NFKC does not compose) is set aside too: the
    comparison then matches a little more than it must, never less."""
    # Case folding can itself leave a mark (İ, ǰ). Keep ignoring marks in the source too:
    # U+0345 would otherwise turn into a letter.
    return "".join(ch for ch in legacy_name_key(text) if unicodedata.category(ch) not in ("Mn", "Me"))


def legacy_name_key(text: str) -> str:
    """The key for NPCs, pack text and existing player files, where Ivan and İvan can coexist."""
    folded = visible_form(unicodedata.normalize("NFKC", text))
    bare = "".join(ch for ch in folded if unicodedata.category(ch) not in ("Mn", "Me"))
    return " ".join(bare.casefold().split())


#: characters of what a player writes in a fight, of its words and of what is fought and drunk, in simplified writing -> as the engine's words have them
IN_TRADITIONAL = str.maketrans("击斩杀挡闪让开侧护备剑过挥离脱战脚们这头只个么问说讲诉请听样练习梦画势时机准袭还干冲扑滚来后举弹档御扰扫断决败继续劲奋浑猎没别会给从远转边两对动为条龙鸟鱼马猪虫狮鹰龟树兽旁贝蛎螃骑敌坏恶灵兰顾"
                         "记刚经试忆虑犹担应该发现见觉烧顿龄药复饮吗弃绝迟话气学关范托着设万许谁猫枪",
                         "擊斬殺擋閃讓開側護備劍過揮離脫戰腳們這頭隻個麼問說講訴請聽樣練習夢畫勢時機準襲還幹衝撲滾來後舉彈檔禦擾掃斷決敗繼續勁奮渾獵沒別會給從遠轉邊兩對動為條龍鳥魚馬豬蟲獅鷹龜樹獸旁貝蠣螃騎敵壞惡靈蘭顧"
                         "記剛經試憶慮猶擔應該發現見覺燒頓齡藥復飲嗎棄絕遲話氣學關範託著設萬許誰貓槍")


def as_read(name: str) -> str:
    """A name as it is compared with a player's line in a fight (`theseed.session.fighting`), and by the audit that no two are taken for each other: folded,
    without spaces, in one writing."""
    return re.sub(r"\s+", "", fold_name(name)).translate(IN_TRADITIONAL)


def _latin_or_digit(ch: str) -> bool:
    """Whether a character is a Latin letter or a digit: two of them side by side are one word."""
    return ch.isdigit() or unicodedata.name(ch, "").startswith("LATIN ")


def names_of(npc) -> list[str]:
    """What an NPC is called where an author's words may give them away (a name of one character counts wherever it stands: rather too
    little told than too much; whether a player calls somebody is `called_in`), folded, each once: the id, the name and the aliases; but
    no alias that is one Latin letter or digit alone (`A walk` says nobody's name). Looked for with `name_in`."""
    names = map(legacy_name_key, (npc.id, npc.name, *(a for a in npc.aliases if len(legacy_name_key(a)) != 1 or not _latin_or_digit(legacy_name_key(a)))))
    return [name for name in dict.fromkeys(names) if name]


def _distinct_key(key: str) -> str:
    """Keep a folded letter and its mark together at word boundaries (Ali is not a prefix of Alİ)."""
    return unicodedata.normalize("NFC", key.replace("i\u0307", "İ"))


class _NameSet(set):
    """Legacy keys to look for, keeping distinct spellings when a looser match would name two people."""

    def __init__(self, keys, *, among=()):
        super().__init__(keys)
        self.exact = set()
        first = {}
        for key in self.union(among) if self else ():
            folded = fold_name(key)
            other = first.setdefault(folded, key)
            if key != other:
                self.exact.update((key, other))
            if key != folded and len(_distinct_key(key)) == 1:
                self.exact.add(key)             # İ is not the English pronoun I

    def in_text(self, text: str, *, calling=False):
        """A test for each legacy key in one text. A player calling a single letter needs a word of its own."""
        loose = fold_name(text)
        strict = _distinct_key(legacy_name_key(text)) if self.exact else ""

        def mentions(key):
            if key in self.exact:
                return name_in(_distinct_key(key), strict)
            name = fold_name(key)
            return (called_in if calling and len(name) == 1 else name_in)(name, loose)
        return mentions


def tells_of(names, text: str) -> bool:
    """Whether a text says one of these folded names (`name_in`)."""
    keys = names if isinstance(names, _NameSet) else _NameSet(names)
    return any(map(keys.in_text(text), keys))


def called_in(name: str, text: str) -> bool:
    """Whether what a player writes calls somebody by a name (neither folded yet; whether an author's words tell of them is `tells_of`):
    as `name_in`, and for a name of one character, which is in
    many a word, only where it stands like a name: with no other letter before it but a word that leads to one, and after it
    nothing or a word that follows one (`霜的`; not 「霜降」)."""
    name, text = legacy_name_key(name), legacy_name_key(text)
    if len(name) != 1:
        return name_in(name, text)
    return re.search(rf"(?:^|[^\w]|[的是在和與跟找給叫由被向對問]){re.escape(name)}(?=$|[^\w]|[的是在和與跟住說會要去呢])", text) is not None


def name_in(folded_name: str, folded_text: str) -> bool:
    """Whether a folded name is said in a folded text (RFC-0003 §2.3: the audit of world flag ids). An
    end of the name that is a Latin letter or a digit is held to a word boundary: no Latin letter or digit
    right beside it (`Ann` is not in `Annual`, nor `20` in `2026`, nor `小明2` in `小明23`). An end that is neither (Han,
    kana) may stand beside anything: `VIP小明2` says `小明2`."""
    if not folded_name:
        return False
    bound_before, bound_after = _latin_or_digit(folded_name[0]), _latin_or_digit(folded_name[-1])
    if not (bound_before or bound_after):
        return folded_name in folded_text
    start = folded_text.find(folded_name)
    while start != -1:
        end = start + len(folded_name)
        before = folded_text[start - 1] if start else ""
        after = folded_text[end] if end < len(folded_text) else ""
        if not (bound_before and before and _latin_or_digit(before)) \
                and not (bound_after and after and _latin_or_digit(after)):
            return True
        start = folded_text.find(folded_name, start + 1)
    return False
