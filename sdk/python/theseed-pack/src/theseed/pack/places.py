"""What a zone's README tells the engine: its opening and the places it names. Read by the world (`theseed.world`) and by the
validation from one reading of the file (`_read`).

What is Markdown is for a CommonMark parser to say (`markdown-it-py`), not for expressions of our own: which lines are code,
a comment, HTML or a definition is taken from its tokens, and what is none of the text is not told. The parser reads a file;
a browser shows what it made of it, and a comment left open hides what follows from readers though the parser goes on, so
that is followed here (`_shown`)."""

from __future__ import annotations

import functools
import re
from dataclasses import dataclass, field

from markdown_it import MarkdownIt, __version__ as _PARSER
from markdown_it.token import Token

from theseed.core.text import has_visible_text, visible_form

if tuple(int(n) for n in re.findall(r"\d+", _PARSER)[:2]) < (4, 3):
    raise ImportError(f"theseed.pack needs markdown-it-py 4.3 or newer (this is {_PARSER}, which reads some texts in a time without end): "
                      'python -m pip install "markdown-it-py>=4.3,<5"')

#: (as the first version had it, for whoever imports it still: nothing here is read by it)
PLACE_RE = re.compile(r"^(\s*)[-*]\s+\*\*([^*]+)\*\*")
MAP_SECTION_RE = re.compile(r"空間|地圖|地形|拓撲|地標|Map|Layout|Spatial", re.I)
#: how much of a place's text a request holds
PLACE_CHARS = 900
#: how much of a README is read, in characters: many times what a zone needs, and about a second for the parser at the worst
README_CHARS = 131_072
#: what the label of a list item says, or its text at once or in brackets, of what is not to be known: it is nothing to the
#: engine. No word of English, which may be in a name (`Hidden Cove Inn`)
_HIDDEN_RE = re.compile("隱藏|隐藏")
_HIDDEN_AT_ONCE_RE = re.compile(r"[：:，,—–-]*（?(?:隱藏|隐藏)")
_HIDDEN_IN_BRACKETS_RE = re.compile(r"[^。；;：:]{0,200}（(?:隱藏|隐藏)")
#: ... and beside a name in bold, anywhere in the first sentence, when the brackets say no more than that
_HIDDEN_BESIDE_RE = re.compile(r"[^。；;]{0,200}（(?:隱藏|隐藏)(?:中|區域?|区域?|地點|地点)?）")
#: ... whatever brackets an author writes (`_squeezed`)
_BRACKETS = str.maketrans("([【［〔〖｛{" + ")]】］〕〗｝}", "（" * 8 + "）" * 8)
#: ... and the brackets that hold the word, wherever in them, with what is in them: no part of what the item is called, which other
#: brackets may be
_OPENS, _ENDS = r"(\[{（【［〔〖｛", r")\]}）】］〕〗｝"
_IN_BRACKETS = rf"(?:[^{_OPENS}{_ENDS}]|[{_OPENS}][^{_OPENS}{_ENDS}]*[{_ENDS}])*"                  # (others within them go too)
_BRACKETS_THAT_HIDE_RE = re.compile(rf"[{_OPENS}]{_IN_BRACKETS}?(?:隱\s*藏|隐\s*藏){_IN_BRACKETS}[{_ENDS}]?")
#: a name in bold that is none to the parser: `**鐘樓（舊）**在北側`, whose closing mark follows a bracket and leads a word
_BOLD_RE = re.compile(r"\s*(\*\*|__)(?=\S)([^\n]{1,200}?)\1")
#: a bullet with a name in bold, in what the parser took for something else
_BULLET_RE = re.compile(r"[ \t>]*[-*+][ \t]+\*\*([^*\n]{1,200})\*\*")
#: what in the text of a place says that it, or something there, is not open from the beginning
_LOCKED_RE = re.compile("隱藏|隐藏|解鎖|解锁|(?:完成|通關|擊敗|打倒|取得)[^。；\\n]{0,20}?[後后][^。；，\\n]{0,6}?(?:開啟|開放|出現|進入)")
_LINK_RE = re.compile(r"https?://|www\.", re.I)
#: a line that would be a link definition (`[//]: # (a note)`), were it not in the middle of a paragraph
_DEFINITION_RE = re.compile(r"^[ >]*\[[^\[\]\n]{1,200}\]:", re.M)
#: what is text to the parser, though its author may have meant a comment, or where a link goes
_MEANT_OTHERWISE_RE = re.compile(r"<!--|\][(\[]")
#: what an opening may be made of: text, with emphasis and words in backquotes
_TEXT_NODES = frozenset(("text", "softbreak", "hardbreak", "strong_open", "strong_close", "em_open", "em_close", "code_inline"))
_MARKDOWN = MarkdownIt("commonmark")


@dataclass
class _Item:
    """A list item that names a place: its name, where it begins (a line of the file, from 0) and its text; `lost`: its label
    holds HTML, and it is no place."""

    name: str
    line: int
    text: str = ""
    lost: bool = False


@dataclass
class _Reading:
    opening: str = ""
    read: str = ""                                           # ... without what marks it up
    why: str = ""
    items: list[_Item] = field(default_factory=list)
    hidden: list[str] = field(default_factory=list)          # the names under what an author hides, its own among them
    notes: list[str] = field(default_factory=list)


_BEGUN = 2              # how far into `<!--` its end is looked for


def _shown(tokens: list[Token], notes: list[str]) -> list[bool]:
    """Of every token, whether a reader sees it: one that stands after a comment left open does not, until something closes it.
    A comment that an empty line cuts in two is text to the parser; its author meant a comment, so it is one here. The end of
    one is looked for from the dashes it begins with (`<!-->` and `<!--->` are whole ones, in HTML and to the parser)."""
    out, since = [], None
    for token in tokens:
        out.append(since is None)
        for text in _html(token, *(["text"] if _half_a_comment(token) else ())):
            while text:
                at = text.find("<!--" if since is None else "-->")
                if at < 0:
                    break
                text, since = text[at + (_BEGUN if since is None else 3):], token.map[0] + 1 if since is None and token.map else None if since is not None else 1
    if since is not None:
        notes.append(f"the comment that begins at line {since} is closed by nothing: what stands after it is told to nobody")
    return out


def _html(token: Token, *more: str) -> list[str]:
    """The pieces of HTML in a token (and of the types `more` in its line)."""
    return [token.content] if token.type == "html_block" else [c.content for c in token.children or () if c.type in ("html_inline", *more)]


def _half_a_comment(token: Token) -> bool:
    """Whether the text of a line holds an end of a comment that is none to the parser, as it is written: what only reads like
    one (`&lt;!--`, `--\\>`) is text."""
    if token.type != "inline":
        return False
    text, other = ("\n".join(c.content for c in token.children or () if (c.type == "text") is told) for told in (True, False))
    return any(mark in text and token.content.count(mark) - token.content.count("\\" + mark) * (mark == "<!--") > other.count(mark)
               for mark in ("<!--", "-->"))


def _visible(nodes) -> str:
    """What a reader sees of the nodes of a line, as text: no comment and no tag."""
    return "".join("\n" if c.type in ("softbreak", "hardbreak") else "" if c.type == "html_inline" else c.content for c in nodes or ())


def _uncommented(text: str) -> str:
    """`text` without its whole comments. (Not by an expression, which looks for the end again from every beginning.)"""
    out, at = [], 0
    while (begin := text.find("<!--", at)) >= 0 and (end := text.find("-->", begin + _BEGUN)) >= 0:
        out.append(text[at:begin])
        at = end + 3
    return "".join(out) + text[at:]


def _tags(token: Token) -> bool:
    """Whether a token holds HTML other than whole comments, or the beginning of a comment that is none to the parser."""
    return any("<" in _uncommented(text) for text in _html(token)) \
        or _half_a_comment(token) and any(c.type == "text" and "<!--" in c.content for c in token.children)


def _definition(lines: list[str], start: int, stop: int, notes: list[str]) -> None:
    """Says of a line of text that is told though its author may have thought it no text."""
    for n in range(start, stop):
        if _DEFINITION_RE.match(lines[n]):
            notes.append(f"line {n + 1} looks like a link definition and is none, in the middle of a paragraph: it is told as it stands; put an empty line before it")


def _end_of(tokens: list[Token], i: int) -> int:
    """Where what token `i` opens is closed; `i` itself for one that opens nothing."""
    if tokens[i].nesting != 1:
        return i
    return next((j for j in range(i + 1, len(tokens)) if tokens[j].nesting == -1 and tokens[j].level == tokens[i].level), len(tokens) - 1)


def _written(node: Token) -> str:
    """A node of an opening as its author wrote it, emphasis and all; an escape or an entity is what it stands for."""
    return "\n" if node.type in ("softbreak", "hardbreak") else node.markup + node.content + (node.markup if node.type == "code_inline" else "")


def _opening(tokens: list[Token], shown: list[bool], lines: list[str], notes: list[str]) -> tuple[str, str, str]:
    """(the opening of a zone, the same without its marks, why it has none though it seems to). The first quotation before the first `##`, when it is
    nothing but paragraphs of text; one with a link in it (a demo banner) is passed over whole. When it is something else there
    is no opening, not the next quotation, which may be a note: an author can keep things from the players in more ways than
    are thought of here."""
    end = next((i for i, t in enumerate(tokens) if t.type == "heading_open" and t.tag == "h2" and t.level == 0), len(tokens))
    tagged = False
    i = 0
    while i < end:
        token = tokens[i]
        if token.type != "blockquote_open" or token.level or not shown[i]:
            tagged = tagged or token.type in ("html_block", "inline") and shown[i] and _tags(token)
            i += 1
            continue
        close = _end_of(tokens, i)
        inside = tokens[i + 1:close]
        raw = "\n".join(lines[token.map[0]:token.map[1]])
        i = close + 1
        if _LINK_RE.search(raw) or not inside:                        # (nothing is in it: empty, or the definition of a link)
            continue
        first = next((t for t in inside if t.type == "inline" and has_visible_text(_visible(t.children))), None)
        begins = next((t.content.strip() for t in inside if t.content.strip()), re.sub(r"^[ >]+", "", raw)).split("\n")[0]
        begins = begins if len(begins) <= 16 else begins[:16] + "…"
        odd = next(("text that looks like a comment or a link" if c.type == "text" else c.type for t in inside for c in ([t] if t.type not in ("paragraph_open", "paragraph_close", "inline") else t.children or ())
                    if c.type not in _TEXT_NODES or c.type == "text" and _MEANT_OTHERWISE_RE.search(c.content)), "")
        if first is None and not odd:                                  # (nor is anything to be seen in it: a space of any width)
            continue
        if odd or tagged:
            return "", "", f"the quotation that begins {begins!r} is not used: " + (f"it has more than text in it ({odd.removesuffix('_open')})" if odd
                                                                                 else "HTML that is no comment comes before it")
        _definition(lines, *first.map, notes)
        written = "".join(_written(c) for c in first.children or ())
        return *(" ".join(line.strip() for line in text.splitlines()).strip() for text in (written, _visible(first.children))), ""
    late = next((k for k in range(end, len(tokens)) if tokens[k].type == "blockquote_open" and not tokens[k].level and shown[k]), None)
    if late is None or _LINK_RE.search("\n".join(lines[tokens[late].map[0]:tokens[late].map[1]])):
        return "", "", ""
    begins = next((t.content.strip().split("\n")[0][:16] for t in tokens[late:_end_of(tokens, late)] if t.content.strip()), "")
    return "", "", f"the first quotation, {begins!r}, comes after a `## ` heading"


class _Below:
    """The list items a line stands in, and the lines of text each has taken: up to the first empty line, or the first that is
    code or HTML. What is passed over (a hidden item, a paragraph with HTML) is no end."""

    def __init__(self):
        self.open: list[list] = []                # [level, the item or None, its lines, the line it was read to; -1: at its end]

    def take(self, lines: list[str], start: int, stop: int, keep: bool) -> None:
        while stop > start and not lines[stop - 1].strip():          # (the empty lines after an item are none of it)
            stop -= 1
        for entry in self.open:
            if entry[3] >= 0 and any(not line.strip() for line in lines[entry[3]:start]):
                entry[3] = -1
            if entry[3] >= 0:
                entry[2] += range(start, stop) if keep else ()
                entry[3] = stop

    def end(self) -> None:
        for entry in self.open:
            entry[3] = -1


def _label(first: Token) -> tuple[str, str] | None:
    """(the name in bold that a line begins with, what the line says after it) as a reader sees them, or None. As it is written
    where the parser finds no bold in it (`_BOLD_RE`)."""
    nodes = [c for c in first.children or () if c.type != "html_inline" and (c.type != "text" or c.content)]
    if nodes and nodes[0].type == "strong_open":
        close = next((k for k, c in enumerate(nodes) if c.type == "strong_close"), len(nodes))
        return _visible(nodes[1:close]), _visible(nodes[close + 1:])
    text = _uncommented(first.content)
    return (re.sub("[`*]", "", found[2]), text[found.end():]) if (found := _BOLD_RE.match(text)) else None


def _squeezed(text: str) -> str:
    """A text to look for a word in: without what stands between its characters to no reader, a line's break within a word
    and whatever cannot be seen; one kind of brackets."""
    return "".join(visible_form(text).split()).translate(_BRACKETS)


def _name(label: str) -> str:
    label = re.sub(r"(?<=[^\x00-\x7f])\s*\n\s*|\s*\n\s*(?=[^\x00-\x7f])", "", label).replace("\n", " ")       # (a line broken in Chinese has no space there)
    return re.split(r"[（(／/]", label.split("：")[-1].strip())[0].strip(" ）)")


def _lines_of(tokens: list[Token], i: int) -> list[Token]:
    """The first paragraph of the list item that token `i` opens, and the second if it follows at once: their text."""
    if i + 2 >= len(tokens) or tokens[i + 2].type != "inline":
        return []
    more = tokens[i + 4:i + 6]
    return [tokens[i + 2], *(more[1:] if len(more) == 2 and more[0].type == "paragraph_open" else ())]


def _hides(text: list[Token]) -> bool:
    """Whether the author of a list item calls it hidden, a name in bold or none: in the name, at once after it (in the next
    paragraph too, where the name stands alone), or without a name at the beginning or in brackets."""
    if not text:
        return False
    if (label := _label(text[0])) is None:
        said = _squeezed(_visible(text[0].children))
        return bool(_HIDDEN_AT_ONCE_RE.match(said) or _HIDDEN_IN_BRACKETS_RE.match(said))
    name, rest = map(_squeezed, label)
    return bool(_HIDDEN_RE.search(name) or _HIDDEN_AT_ONCE_RE.match(rest) or _HIDDEN_BESIDE_RE.match(rest)
                or not rest.strip("：:") and len(text) > 1 and _HIDDEN_AT_ONCE_RE.match(_squeezed(_visible(text[1].children))))


def _called(text: list[Token]) -> str:
    """What the audit calls an item that its author hides: the name in bold, or what the line says up to a mark, less the word."""
    if not text:
        return ""
    if label := _label(text[0]):
        return _name(_BRACKETS_THAT_HIDE_RE.sub("", visible_form(label[0]))) or _name(label[0])
    said = "".join(visible_form(_visible(text[0].children)).split())
    return re.split(r"[：:。；;，,]", _BRACKETS_THAT_HIDE_RE.sub("", said))[0][:24]


def _listed(names) -> str:
    """The first names of some, for a note."""
    names = list(dict.fromkeys(names))
    return ", ".join(repr(name[:24]) for name in names[:4]) + (" ..." if len(names) > 4 else "")


def _places(tokens: list[Token], shown: list[bool], lines: list[str], reading: _Reading) -> None:
    """The bullets under a map heading (`## `) that name a place, each with the lines of text below it (`_Below`), as they are
    written. What is hidden takes along all that stands under it, and the items after it that are further in, wherever it
    stands itself; a list in a quotation names nothing."""
    in_map, past, below, lists = False, -1, _Below(), []
    veil = None                                   # how far in the hidden item stands that what follows may be under
    numbered: list[tuple[int, str]] = []          # what reads like a place and is none, for its list counts
    ended: tuple[int, list[str]] | None = None    # the line of an underlined heading that ends the map or would begin it, the names after it
    for i, token in enumerate(tokens):
        if token.type == "heading_open" and token.level == 0:
            veil = None
            if token.tag in ("h1", "h2"):
                title = _visible(tokens[i + 1].children).split("<!--")[0]
                underlined = token.markup in ("=", "-") and (in_map or bool(MAP_SECTION_RE.search(title)))
                _said_of(ended, reading)
                ended = (token.map[0] + 1, []) if underlined and shown[i] else None
                in_map = token.markup == "##" and shown[i] and bool(MAP_SECTION_RE.search(title))
        if token.type in ("bullet_list_open", "ordered_list_open"):
            lists.append(token.type == "bullet_list_open")
        elif token.type in ("bullet_list_close", "ordered_list_close"):
            lists.pop()
        elif token.type == "list_item_close" and below.open and below.open[-1][0] == token.level:
            _, item, taken, _ = below.open.pop()
            if item is not None:
                text = _uncommented("\n".join(lines[n] for n in taken))
                item.text = "\n".join(line.strip() for line in text.split("\n") if line.strip())
        if i <= past:
            continue
        if ended and token.type == "list_item_open" and shown[i] and (text := _lines_of(tokens, i)) and (label := _label(text[0])):
            ended[1].append(_name(label[0]))
        if not in_map:
            continue
        if token.type == "list_item_open":
            text, line = _lines_of(tokens, i), token.map[0]
            inward, hides = len(lines[line]) - len(lines[line].lstrip(" ")), shown[i] and _hides(text)
            under = shown[i] and veil is not None and inward > veil          # (whatever it says of itself, that one reaches on)
            veil = veil if under else inward if hides else None
            label = _label(text[0]) if text and shown[i] else None
            item = _Item(_name(label[0]), line, lost=_tags(text[0])) if label else None
            if hides or under or not shown[i] or item is not None and lists[-1] and item.lost:
                past = _end_of(tokens, i)
                below.take(lines, *token.map, keep=False)
                if hides or under:
                    names = [_called(some) for k in range(i, past) if tokens[k].type == "list_item_open"
                             and (some := _lines_of(tokens, k)) and (k == i or _label(some[0]) or _hides(some))]
                    reading.hidden += [name for name in names if name] or [f"(line {line + 1})"]
                if under and not hides:
                    reading.notes.append(f"the item at line {line + 1} is further in than the hidden one above it: it is taken for a part of that, and hidden too")
                elif shown[i] and not hides:
                    reading.notes.append(f"the bullet at line {line + 1} has HTML beside its name: it is no place, nor is what stands under it told")
                continue
            if item is not None and not lists[-1]:
                numbered.append((line + 1, item.name))
                item = None
            if item is not None:
                reading.items.append(item)
            below.open.append([token.level, item, [], line])
        elif token.type == "blockquote_open":
            past = _end_of(tokens, i)
            below.end()
        elif token.type == "inline" and token.map:
            if veil is not None and below.open and len(lines[token.map[0]]) - len(lines[token.map[0]].lstrip(" ")) > veil:
                below.take(lines, *token.map, keep=False)            # further in than the hidden item before it: its author meant it there
                if shown[i]:
                    reading.notes.append(f"the paragraph at line {token.map[0] + 1} is further in than the hidden item above it: it is taken for a part of that, and hidden too")
            elif _tags(token):
                if below.open:
                    reading.notes.append(f"line {token.map[0] + 1} holds HTML: that paragraph is told to nobody")
                below.take(lines, *token.map, keep=False)
            else:
                below.take(lines, *token.map, keep=shown[i])
                if below.open and shown[i]:
                    _definition(lines, *token.map, reading.notes)
        elif token.type in ("fence", "code_block", "html_block", "hr"):
            below.end()
            if token.type in ("code_block", "html_block") and shown[i] \
                    and (names := [m[1] for line in _uncommented(token.content).split("<!--")[0].split("\n") if (m := _BULLET_RE.match(line))]):
                reading.notes.append(f"what begins at line {token.map[0] + 1} is {'HTML' if token.type == 'html_block' else 'code (four spaces in)'} to "
                                     f"Markdown, up to an empty line, and the bullets in it are no places: {_listed(names)}")
    _said_of(ended, reading)
    if numbered:
        reading.notes.append(f"the numbered list at line {numbered[0][0]} names no places, though it reads like it: "
                             f"{_listed(name for _, name in numbered)}; begin each with `- ` if they are places")


def _said_of(ended: tuple[int, list[str]] | None, reading: _Reading) -> None:
    if ended and ended[1]:
        reading.notes.append(f"the text at line {ended[0]} is a heading, for a line of `---` or `===` stands right below it, and begins a section of its own: "
                             f"the bullets after it are no places: {_listed(ended[1])}; put an empty line between them, or begin the heading with `## `")


def _swallowed(tokens: list[Token], lines: list[str]) -> list[str]:
    """What is said of a fence that nothing closes, and of one that holds a heading with places under it: it may be one that was
    left open, closed by the opening mark of the next."""
    out = []
    for token in tokens:
        if token.type != "fence":
            continue
        first, after = token.map
        closed = after - first > 1 and re.fullmatch(rf"[ >]*{re.escape(token.markup[0])}{{{len(token.markup)},}}\s*", lines[after - 1])
        inside = lines[first + 1:after - 1 if closed else after]
        at = next((n for n, line in enumerate(inside) if line.startswith("## ")), None)
        names = [m[1] for line in inside[0 if not closed else at or 0:] if (m := re.match(r"\s*[-*+]\s+\*\*([^*]+)\*\*", line))]
        if not closed or at is not None and names:
            out.append(f"the fenced block that begins at line {first + 1} " + (f"holds a `## ` heading: if it was left open, all to line {after} is lost" if closed else
                       f"is closed by nothing: all to line {after} is left out") + (f", with the bullets {_listed(names)}" if names else ""))
    return out


def _read(body: str) -> _Reading:
    """One reading of a README, kept: a world is made of it for every turn, and a request asks for the opening again."""
    return _reading(body[:README_CHARS + 1])


@functools.lru_cache(maxsize=256)
def _reading(body: str) -> _Reading:
    reading = _Reading()
    if len(body) > README_CHARS:
        body = body[:body.rfind("\n", 0, README_CHARS) + 1]
        reading.notes.append(f"longer than {README_CHARS} characters: what stands after line {body.count(chr(10))} is not read")
    body = re.sub(r"[\v\f\x1c-\x1e\x85\u2028\u2029]", " ", re.sub(r"\r\n?", "\n", body))      # (none of these ends a line of Markdown)
    lines = [re.sub(r"^[^\S\n]+", lambda m: " " * len(m[0].expandtabs(4)), line) for line in body.split("\n")]
    tokens = _MARKDOWN.parse("\n".join(lines))
    shown = _shown(tokens, reading.notes)
    reading.opening, reading.read, reading.why = _opening(tokens, shown, lines, reading.notes)
    _places(tokens, shown, lines, reading)
    reading.notes += _swallowed(tokens, lines)
    return reading


def opening(body: str) -> tuple[str, str]:
    """(the opening of a zone, Markdown's emphasis and all; why it has none though it seems to) of its README (`_opening`)."""
    reading = _read(body)
    return reading.opening, reading.why


def opening_as_read(body: str) -> str:
    """The opening of a zone as a reader of the page sees it: its text alone."""
    return _read(body).read


def extract_places(body: str) -> dict[str, str]:
    """Each place's name, of two characters at least, with its text; the first of two that share a name."""
    places: dict[str, str] = {}
    for item in _read(body).items:
        if len(item.name) >= 2 and not item.lost:
            places.setdefault(item.name, item.text[:PLACE_CHARS])
    return places


def hidden_places(body: str) -> list[str]:
    """The names of the places a README's author calls hidden, and of those under them."""
    return [name for name in dict.fromkeys(_read(body).hidden) if len(name) >= 2 and not _HIDDEN_RE.search(name)]


def taken_as_hidden(body: str) -> list[str]:
    """What the audit lists of a README, so its author sees when something was not meant to be: what is taken as hidden."""
    names = list(dict.fromkeys(_read(body).hidden))
    return [f"taken as hidden, and told to nobody: {', '.join(repr(name[:24]) for name in names[:20])}{' ...' if len(names) > 20 else ''}"] if names else []


def names_too_short(body: str) -> list[str]:
    """The items that would name a place were their name not of one character (塔): no request ever lists them."""
    return list(dict.fromkeys(item.name for item in _read(body).items if len(item.name) == 1 and not item.lost))


def notes_on_places(body: str) -> list[str]:
    """What the validation says of a README's blocks and places: what is left out though its author may not have meant it, and
    what is told though it may be meant for later. Lines are counted from the first below the frontmatter."""
    return _read(body).notes + [
        f"the place {name!r} speaks of what is not open yet ({locked[0][:24]!r}): a place's text is told to the models whatever flags hold; "
        "leave it out, or put 隱藏 into the bold label of a bullet of its own, which no model is told of"
        for name, text in extract_places(body).items() if (locked := _LOCKED_RE.search(_squeezed(text)))]
