"""What is said: the one place that tells which part of a line of dialogue its speaker says, and how much of that is certain.

The scene a turn shows, the passages a client puts in a bubble, what the NPCs remember of it and what a probe judges all have
a line from here (`spoken`, `clean_line`), so none of them can make another sentence of it than the others. What may be left
out of a line without anything being lost is `theseed.core.said`'s to say, as it is for two texts that say the same.
"""

from __future__ import annotations

import re

from theseed.core.said import is_mark

#: the fields of a writer's reply whose names are no words of a story
REPLY_FIELDS = r"narration|dialogue|choices|set_flags|speaker|present"
_NAMES = rf"(?:{REPLY_FIELDS}|line)"
#: a field as the reply has it, or as a model writes it that went over to the marks of the text around it
_FIELD = rf"\\{{0,8}}[\"'“”]{_NAMES}\\{{0,8}}[\"'“”]\s*[:：]"
#: as the reply itself has it, to the letter
_PLAIN_FIELD = rf"\\{{0,8}}[\"'](?-i:{_NAMES})\\{{0,8}}[\"']\s*:"
_VALUE = r"\s*\\{0,8}[\"'“”‘「『\[{]"
#: the reply's own JSON inside a text: a field at the start of an object (`{"line": `); or, with a value after it in marks of any kind,
#: at the head of the text, of a sentence (`_PLAIN_FIELD`: a word in the marks of a story is one that is quoted) or after the end of another value
#: (`", "line": "`, `"}, {"speaker": '`), where nothing may come any more too; or what is left of its end (`"}]`). A word a story
#: or a speaker quotes is none, though it is also a field's name (`the word "present": it ...`)
JSON_RE = re.compile(rf"[{{\[]\s*{_FIELD}|^\W{{0,8}}{_FIELD}{_VALUE}|[\n。！？!?.」』]\s*{_PLAIN_FIELD}{_VALUE}"
                     rf"|\\{{0,8}}[\"'“”’」』]\s*[}}\],，][\s,，}}\]{{\[]*{_FIELD}(?:{_VALUE}|\s*(?:true|false|null)\b|\s*$)"
                     rf"|\\{{0,8}}[\"'”]\s*\}}[\s\]}},`]*$", re.I)

_QUOTES = "「」『』\"'“”"
_PAIRS = {"「": "」", "『": "』", "“": "”", "（": "）", "(": ")", "《": "》", "〈": "〉", "【": "】"}
_CLOSERS = {closer: opener for opener, closer in _PAIRS.items()}


def of_no_pair(text: str) -> bool:
    """Whether the last character of `text` is a quotation mark or a bracket that is of no pair: one that opens, or one
    that closes what nothing before it opened. (`"` closes when it is the second, the fourth, ...; `'` is an apostrophe as
    often as a mark, and is never taken for one of a pair.)"""
    last = text[-1:]
    if last in _PAIRS or last == "'":
        return True
    if last == '"':
        return text.count(last) % 2 == 1
    opener = _CLOSERS.get(last)
    if opener is None:
        return False
    depth = 0
    for ch in text[:-1]:
        depth += ch == opener
        depth -= ch == last and depth > 0
    return depth == 0


def unquoted(s: str) -> str:
    """A line without the quotation marks around it: those at its head, and at its end those that close nothing in it. The
    mark that closes a word the line quotes at its end (`別碰「鐘」`) stays, and so does a 『, a “ or a `"` at its head that
    is closed before the end (`『鐘』是老規矩`). (A 「 there may be the line's own, and whoever asks judges it: `clean_line`,
    `spoken`.)"""
    line = s.strip()
    text = line.lstrip(_QUOTES).strip()
    while text and text[-1] in _QUOTES and of_no_pair(text):
        text = text[:-1].rstrip()
    for mark in "『“":
        opened, closed, _ = text.partition(_PAIRS[mark])
        if closed and mark not in opened and mark in line[:len(line) - len(line.lstrip(_QUOTES))]:
            text = mark + text
    if line.startswith('"') and text.count('"') % 2:
        text = '"' + text
    return text


SENTENCE_ENDS = tuple("。！？…—!?")          # what a sentence of a line ends with


def _sentence_ends(text: str) -> bool:
    """Whether `text` ends as a sentence does: with one of SENTENCE_ENDS, inside closing marks or not."""
    return text.rstrip("』）)\"'”’ ").endswith(SENTENCE_ENDS)


def runs_into_json(line: str) -> bool:
    """Whether a line has a piece of the reply's own JSON in it (`走吧。", "line": "你先走。`)."""
    return JSON_RE.search(line) is not None


def spoken(line: str, speaker: tuple[str, ...] = ()) -> tuple[str, bool]:
    """A line of dialogue as it is shown between 「 and 」, and whether nothing of it is in doubt. What is taken off: the
    speaker's own name (one of `speaker`) and a colon at its head, which the engine writes itself, however often, and
    quotation marks and brackets of no pair at its end (the mark that closes a word quoted there, `別碰「鐘」`, is of a pair,
    and stays). Never a word, nor a sign that may say as much (`「開門！」⛔`): what follows the quotation the line began with may be direction (`…那塊。」他沒抬頭。`) or the
    rest of what is said (`「開門！」這句話千萬別說。`), and without it the line could say the opposite.

    A quotation closed after a word (`「鐘」是老規矩`) is a word the speaker quotes: the line goes on, and is given whole, its
    opening mark too. In doubt is a line with anything to be seen outside its quotations once one was closed at the end of
    a sentence (`_sentence_ends`), another opened after it or not: `「走吧。」老船家說：「不行。」` is not all his. So is one
    that closes a quotation it never opened. It is then given whole as well, that quotation in its own marks and without
    the 」 that close nothing, for a turn that has no attempt left. One that runs into the reply's own JSON
    (`runs_into_json`) says nothing at all: whose words the rest is is not for this to guess, and what stands before it may
    say the opposite without them."""
    if runs_into_json(line):
        return "", False
    text = unquoted(line)
    head = re.compile(rf"(?:{'|'.join(map(re.escape, sorted(filter(None, speaker), key=len, reverse=True)))})\s*[:：]\s*") \
        if any(speaker) else None
    while head is not None and (found := head.match(text)):
        text = unquoted(text[found.end():])
    while of_no_pair(text):
        text = text[:-1].rstrip()
    opening, kept, sure = "", [], True            # the mark the line began with, when it quotes a word there
    depth, ended = 1, None                        # the engine opens the line: where the quotation it is in was closed
    for ch in text:
        if ch == "「":
            depth, ended = depth + 1, None if depth == 0 else ended
        elif ch == "」" and depth == 0:
            sure = False                          # it closes nothing
            continue
        elif ch == "」":
            depth -= 1
            if depth == 0 and not opening and not _sentence_ends("".join(kept)):
                opening, depth = "「", 1          # a word, quoted: the line goes on
            elif depth == 0:
                ended = len(kept)
        elif depth == 0 and not is_mark(ch):
            sure = False                          # outside every quotation: a direction, another's name, a warning
        kept.append(ch)
    said = "".join(kept)
    if ended is None:
        return opening + said, sure
    if all(map(is_mark, said[ended:])):
        return opening + said[:ended].rstrip(), sure
    return "「" + opening + said, False


def clean_line(line: str) -> str:
    """A line as it is shown between 「 and 」 (`spoken`), whoever says it: the same again when it is cleaned again."""
    return spoken(line)[0]
