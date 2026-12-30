"""Whether two texts say the same: the one judge of it in the engine.

The echo guard, the merging of duplicate memories and the mending of a line of dialogue all leave something out because it
"says nothing more". What says nothing is decided here alone, and only in one direction: two texts that may differ in
meaning are two. A sign counts like a word (`開門！` is an order, `開門！⛔` forbids it), and so does all that was said around
a sentence (`「開門！」這句話千萬別說。`): sharing a long piece is not being the same.
"""

from __future__ import annotations

import re

from .text import has_visible_text, report_text

#: quotation marks and brackets: around what is said, never said themselves
MARKS = frozenset("「」『』\"'“”‘’（）()《》〈〉【】")
#: where a voice pauses or ends: one pause is like another, and none is like no pause (`救他，父親` is not `救他父親`)
_PAUSE_RE = re.compile(r"\s*[、，。,.;；:：！!…—–·‧]+\s*")
_SPACE_RE = re.compile(r"\s+")
#: letters that are written without spaces between the words: a space beside one says nothing, any other parts two words
_UNSPACED_RE = re.compile("[\u3005-\u3007\u3041-\u309f\u30a1-\u30ff\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
#: a word that turns what follows round
_DENIAL_RE = re.compile(r"[不沒別别無无勿莫未非否甭禁休忌]|\b(?:no|not|never|nobody|cannot|without)\b|n['’]t\b", re.I)
#: who speaks, before what they say: `小芮說：`
_FRAME_RE = re.compile(r"\s*([^，。！？!?：:「」『』“”\"]{0,24}(?:[說说問问答道喊叫講讲唸念]|\b(?:says?|said|asks?|asked|tells?|told))"
                       r"[^，。！？!?：:「」『』“”\"]{0,8})[：:]\s*", re.I)
#: how a line of the core impressions names what it rests on
_CITED_RE = re.compile(r"\s*[（(]\s*e-\d+(?:\s*[、,，]\s*e-\d+)*\s*[）)]\s*\Z")


def is_mark(ch: str) -> bool:
    """Whether a character is a quotation mark, a bracket or a space, or shows nothing: all that may be left out at the end of
    what is said without a word, or a sign, being lost."""
    return ch in MARKS or not has_visible_text(ch)


def said_form(text: str) -> str:
    """What `text` says, whatever its spacing, the width and the kind of its pauses, its letters' case and the marks around it:
    two texts say the same when this is the same. A pause stays one, and so does what stands between two numbers (`3.5`)."""
    text = report_text(text).casefold()
    start, end = 0, len(text)
    while start < end and (is_mark(text[start]) or _PAUSE_RE.match(text[start])):
        start += 1
    while end > start and (is_mark(text[end - 1]) or _PAUSE_RE.match(text[end - 1])):
        end -= 1
    text = text[start:end]

    def between(found) -> str:
        return text[found.start() - 1:found.start()] + text[found.end():found.end() + 1]

    def pause(found) -> str:
        return "".join(found[0].split()) if between(found).isnumeric() else "\x00"

    def space(found) -> str:
        around = between(found)
        return " " if len(around) == 2 and not _UNSPACED_RE.search(around) else ""
    text = _PAUSE_RE.sub(pause, text)
    return _SPACE_RE.sub(space, text)


def _quotations(text: str) -> list[tuple[str, bool]] | None:
    """The quotations `text` is made of, each with whether a pause ends it or stands after it; None when anything else stands in
    it."""
    out, depth, begun = [], 0, 0
    for at, ch in enumerate(text):
        if ch in "「『" and (depth or ch == "「"):
            depth += 1
            begun = at + 1 if depth == 1 else begun
        elif ch in "」』" and depth:
            depth -= 1
            if not depth:
                out.append((text[begun:at], bool(_PAUSE_RE.fullmatch(text[begun:at].rstrip()[-1:]))))
        elif not depth and not is_mark(ch):
            if not _PAUSE_RE.match(ch):
                return None
            if out:
                out[-1] = out[-1][0], True
    return out if out and not depth else None


def _told(text: str) -> tuple[str | None, tuple[str, ...], tuple[bool, ...]]:
    """(who says it and how, as the text has it, None when it does not say; what is said, each quotation on its own,
    `said_form`; whether there is a pause between each and the next). A frame that denies (`千萬別聽人說：`), or that is none, is
    part of what is said."""
    text = _CITED_RE.sub("", report_text(text).removeprefix("- "))
    frame, who = _FRAME_RE.match(text), None
    if frame is not None and not _DENIAL_RE.search(frame[1]):
        text, who = text[frame.end():], said_form(frame[1])
    told = [(said_form(part), after) for part, after in _quotations(text) or [(text, False)]]
    told = [(form, after) for form, after in told if form]
    return who, tuple(form for form, _ in told), tuple(after for _, after in told[:-1])


def statements(text: str) -> tuple[str, ...]:
    """What is said in `text`, each quotation on its own, less who says it (`小芮說：`)."""
    return _told(text)[1]


def same_said(a: str, b: str) -> bool:
    """Whether `a` and `b` say the same, and the same one says it: the very words, by the same name, or neither with one. What
    is only like it is another thing said."""
    told = _told(a)
    return bool(told[1]) and told == _told(b)
