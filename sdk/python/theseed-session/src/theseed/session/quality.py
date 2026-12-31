"""Broken output: what a model sometimes writes in the right shape and no player should be shown.

`matches_schema` only says that a reply has the right fields. These checks read what the fields hold: a narration of
nothing but dots, the name of a field where an action should be, a whole paragraph in another writing system. The
engine has such a turn written again within its attempts, as it does a repeat, and never by one more model call.

There are two kinds of check:

* structural ones, for a world in any language: no letters at all, a placeholder, a piece of the reply's own JSON, an
  offered action that is a passage of prose. No length here is counted in the characters of one language: `length_units`
  counts a word of an alphabet and a Han character alike, and no narration is refused for being short;
* those of the language the engine asks for (`LANGUAGE_CHECKS`, by the tag `prompts.OUTPUT_LANGUAGE` holds). A language
  without an entry has the structural checks alone. Each one stands aside for a world whose own files are written in
  that script, and for what the player or the pack wrote in it (a name, an inscription).

A problem is `(kind, what the retry asks for)`: `kind` is a code for the host's records, never a piece of the text.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass
from functools import lru_cache
from typing import Callable

from theseed.core.text import visible_form

from .hanzi import QUOTED_PAIRS, strays, to_traditional
from .speech import JSON_RE
from .speech import REPLY_FIELDS as _FIELDS
from .speech import SENTENCE_ENDS, spoken  # noqa: F401

#: how many usable actions a turn offers at least: with fewer left the turn is written again while attempts are left
MIN_CHOICES = 2
#: the longest offered action, in `length_units`; the rules ask for far less, so past this it is a passage of prose
MAX_CHOICE_UNITS = 80

#: what `gate.render_turn` puts between the offered actions
CHOICE_SEPARATOR = "／"

#: a value that only stands where text should be: a field's name, a word for "nothing here", a bare option number
_PLACEHOLDER_RE = re.compile(
    rf"(?:{_FIELDS}|line|choice|option|action|text|string|str|placeholder|placebo|todo|tbd|null|none|nil|undefined|nan"
    r"|n/a|lorem ipsum|(?:according to |see |per |as per )?(?:the )?(?:json )?schema|選項|选项|佔位|占位|待補|略)"
    r"[\s_\-#:：.]*(?:\d{1,3}|[a-z]|[一二三四五六七八九十甲乙丙丁])?", re.I)
#: an identifier (`choice_1`, `choices_extra`): words tied by underscores, never a sentence
_IDENTIFIER_RE = re.compile(r"[A-Za-z][A-Za-z0-9]*(?:_[A-Za-z0-9]+)+")
#: the reply's own JSON inside a value: a field where one may stand in JSON (`speech.JSON_RE`), one before a bracket, or one that
#: heads the text (`narration：…`, `present：…`). The words alone are ordinary English ("the speaker: ..."), quoted or not, and pass.
_KEY_RE = re.compile(rf"(?<![A-Za-z0-9_])(?:{_FIELDS})\s*[:：=]\s*[\[{{]"
                     r"|(?<![A-Za-z0-9])set_flags(?![A-Za-z0-9])", re.I)
_FIELD_HEAD_RE = re.compile(rf"\W*(?:{_FIELDS})(?=\s*[:：=]|[_\u3400-\u9fff])", re.I)
_EDGE_RE = re.compile(r"^[\W_]+|(?<![\W_])[\W_]+$")

_WIDE = (r"\u3041-\u309f\u30a1-\u30ff\u31f0-\u31ff\u3400-\u4dbf\u4e00-\u9fff\uac00-\ud7a3\uf900-\ufaff\uff66-\uff9d"
         r"\U00020000-\U0003ffff")
_UNIT_RE = re.compile(rf"[{_WIDE}]|[^\W_{_WIDE}]+(?:['’][^\W_{_WIDE}]+)*")
_HAN_RE = re.compile(r"[\u3400-\u4dbf\u4e00-\u9fff\uf900-\ufaff\U00020000-\U0003ffff]")
_HANGUL_RE = re.compile(r"[\u1100-\u11ff\u3131-\u318e\ua960-\ua97f\uac00-\ud7a3\ud7b0-\ud7ff]+")
#: kana letters alone: the middle dot of a foreign name and the long-vowel mark are used outside Japanese too
_KANA_RE = re.compile(r"[\u3041-\u3096\u309d-\u309f\u30a1-\u30fa\u30fd-\u30ff\u31f0-\u31ff\uff66-\uff6f\uff71-\uff9d]+")
_CLAUSE_RE = re.compile(r"[，、,；;：:。．.！？!?\n「」『』（）()\"“”]+")


def _letters(text: str) -> list[str]:
    return [ch for ch in text if ch.isalnum()]


def length_units(text: str) -> int:
    """How long `text` is in any language: each Han character, kana or Hangul syllable counts one, and so does each
    word (or number) of a script that writes words apart."""
    return len(_UNIT_RE.findall(text))


def _without_marks(text: str) -> str:
    """For placeholders and field names only, not script checks or display."""
    if text.isascii():
        return text
    composed = unicodedata.normalize("NFC", text)
    # Keep real accents, but still see through marks interleaved in a field or decorating every letter.
    plain = "".join(ch for ch in text if unicodedata.category(ch) not in ("Mn", "Me"))
    if composed != text and not _leaks_schema(plain) and not _IDENTIFIER_RE.fullmatch(plain) \
            and not any(unicodedata.category(ch) in ("Mn", "Me") for ch in composed):
        return composed
    return plain


def _placeholder(text: str) -> bool:
    bare = _EDGE_RE.sub("", text)
    return bool(_PLACEHOLDER_RE.fullmatch(bare) or _IDENTIFIER_RE.fullmatch(bare))


def _leaks_schema(text: str) -> bool:
    return bool(_KEY_RE.search(text) or JSON_RE.search(text) or _FIELD_HEAD_RE.match(text))


# --------------------------------------------------------------------------- Traditional Chinese

#: in the mainland's basic character set and not in Big5, and yet written in Traditional text (a variant, a sound)
_NOT_SIMPLIFIED = frozenset("着坂咔噔哐嘭咣")
SIMPLIFIED_CHARS, SIMPLIFIED_KINDS = 8, 5      # this many simplified characters, of so many kinds, whatever the length
SIMPLIFIED_SHORT_KINDS = 4                     # a short text: so many kinds ...
SIMPLIFIED_SHARE = 1 / 8                       # ... and this share of its Han characters
QUOTED_RUN = 4                                 # so many letters in a row that the known text holds too are a quotation of it
KANA_CLAUSE = 5                                # a clause with so many kana ...
KANA_SHARE = 1 / 3                             # ... and this share of its letters is a clause of Japanese
WRITTEN_IN = 1 / 10                            # the share of a world's own text that says the world is written in a script


@lru_cache(maxsize=8192)
def _simplified(ch: str) -> bool:
    """Whether a Han character is written in Simplified Chinese alone: GB 2312 holds it, Big5 does not. A character both
    writings use (后, 里, 台, 只) is in both sets and says nothing."""
    if ch in _NOT_SIMPLIFIED or not _HAN_RE.match(ch):
        return False
    try:
        ch.encode("gb2312")
    except (UnicodeEncodeError, LookupError):        # LookupError: an interpreter built without these codecs
        return False
    try:
        ch.encode("big5")
    except UnicodeEncodeError:
        return True
    return False


def strays_put_right(texts: list[str], context: "Context", asked: str) -> tuple[list[str], int]:
    """`texts` with the simplified characters that slipped into them written the Traditional way (`hanzi`), and how many were:
    for a world told in Traditional Chinese alone, and never one written in the other. `asked` is what the model read (the
    author's words, everybody's names, the player's): what stands there so stays so."""
    if context.language != "zh-Hant" or not any(map(strays, texts)) or _written_in_simplified(context.world_text()):
        return texts, 0
    known = "\n".join((asked, context.world_text(), context.known_text()))
    done = [to_traditional(text, known) for text in texts]
    return [text for text, _ in done], sum(n for _, n in done)


def _less_quoted(text: str, known: str) -> str:
    """`text` without what it quotes, word for word, of `known` (the pack's words, the player's): a run of QUOTED_RUN
    letters or more, or a shorter one that stands by itself (`『龙门』`). A character or two in common with it is no
    quotation; whatever stands between two quotation marks, two letters or more, as it stands there with its own
    punctuation (`『龙、门、铁、锁』`), is."""
    for pair in QUOTED_PAIRS:
        text = pair.sub(lambda m: " " if len(_letters(m[1])) > 1 and m[1] in known else m[0], text)
    out, at = [], 0
    while at < len(text):
        end, step = at, 1
        while end + step <= len(text) and text[end:end + step].isalnum() and text[at:end + step] in known:
            end += step
            step *= 2
        while step > 1:
            step //= 2
            if end + step <= len(text) and text[end:end + step].isalnum() and text[at:end + step] in known:
                end += step
        alone = end - at > 1 and not text[at - 1:at].isalnum() and not text[end:end + 1].isalnum()
        if end - at >= QUOTED_RUN or alone:
            out.append(" ")
            at = end
        else:
            out.append(text[at])
            at += 1
    return "".join(out)


def _simplified_text(text: str, known: str = "") -> bool:
    """Whether `text`, less what it quotes of `known`, changed over to Simplified Chinese: not a stray character or two,
    but a passage."""
    if known:
        text = _less_quoted(text, known)
    found = [ch for ch in text if _simplified(ch)]
    kinds = len(set(found))
    if len(found) >= SIMPLIFIED_CHARS and kinds >= SIMPLIFIED_KINDS:
        return True
    return kinds >= SIMPLIFIED_SHORT_KINDS and len(found) >= SIMPLIFIED_SHARE * len(_HAN_RE.findall(text))


def _foreign_runs(pattern: re.Pattern, text: str, known: str) -> list[str]:
    """The runs of a script in `text`, less what `known` (the pack's words, the player's) already holds."""
    allowed = set(pattern.findall(known))
    runs = []
    for run in pattern.findall(text):
        present = (word for word in allowed if word in run)
        for word in sorted(present, key=lambda w: (-len(w), run.index(w))):
            run = run.replace(word, " ")
        runs += run.split()
    return runs


def _kana_clause(text: str, known: str) -> bool:
    for clause in _CLAUSE_RE.split(text):
        kana = sum(map(len, _foreign_runs(_KANA_RE, clause, known)))
        if kana >= KANA_CLAUSE and kana >= KANA_SHARE * len(_letters(clause)):
            return True
    return False


def _share(count: int, text: str) -> float:
    return count / max(1, len(_letters(text)))


def _written_in_simplified(world_text: str) -> bool:
    return _share(sum(map(_simplified, world_text)), world_text) >= WRITTEN_IN


def _written_in(pattern: re.Pattern) -> Callable[[str], bool]:
    return lambda world_text: _share(sum(map(len, pattern.findall(world_text))), world_text) >= WRITTEN_IN


@dataclass(frozen=True)
class ScriptCheck:
    """One script a language is not written in: `found(text, known)` says that a text changed over to it, `own(text)`
    that a world's own files are written in it (the check then stands aside), `ask` what a retry asks for."""

    kind: str
    found: Callable[[str, str], bool]
    own: Callable[[str], bool]
    ask: str


#: the checks of each output language the engine can ask for, by its tag; another language is added as an entry here
LANGUAGE_CHECKS: dict[str, tuple[ScriptCheck, ...]] = {
    "zh-Hant": (
        ScriptCheck("simplified", _simplified_text, _written_in_simplified,
                    "上一段整段用了簡體字。請全部改用繁體中文重寫。"),
        ScriptCheck("hangul", lambda text, known: bool(_foreign_runs(_HANGUL_RE, text, known)), _written_in(_HANGUL_RE),
                    "上一段夾雜了韓文。請全部改用繁體中文重寫。"),
        ScriptCheck("kana", _kana_clause, _written_in(_KANA_RE),
                    "上一段有整句日文。請全部改用繁體中文重寫。"),
    ),
}
#: the languages written in Han characters: an action without one, under a narration full of them, is not an action
_HAN_LANGUAGES = frozenset({"zh-Hant"})


# --------------------------------------------------------------------------- what the engine asks


@dataclass(frozen=True)
class Context:
    """What a reply is judged against: the language asked for, the world's own text and what else is known to the
    player (their words, their character). The two texts are read only once a check found something."""

    language: str | None = None
    world_text: Callable[[], str] = lambda: ""
    known_text: Callable[[], str] = lambda: ""


def _script_problem(text: str, context: Context) -> tuple[str, str] | None:
    for check in LANGUAGE_CHECKS.get(context.language or "", ()):
        if check.found(text, "") and not check.own(context.world_text()) \
                and check.found(text, visible_form(context.world_text() + "\n" + context.known_text())):
            return check.kind, check.ask
    return None


def body_problem(narration: str, body: str, context: Context = Context()) -> tuple[str, str] | None:
    """Why a turn's text cannot be shown, or None. `narration` is the field alone, `body` the text with its lines of
    dialogue (`gate.render_body`)."""
    seen = visible_form(narration)
    if not _letters(seen):
        return "empty", "上一段的 narration 沒有內容。請寫出完整的敘事。"
    if _placeholder(_without_marks(seen)):
        return "placeholder", "上一段的 narration 只是佔位文字。請寫出完整的敘事。"
    visible = visible_form(body)
    if _leaks_schema(_without_marks(visible)):
        return "schema", "上一段的內文混進了輸出格式的欄位。請只寫故事內容，照 schema 重新輸出。"
    return _script_problem(visible, context)


def choice_problem(choice: str, body: str = "", context: Context = Context()) -> str | None:
    """Why an offered action is none, as a code, or None: no letters, a single one, a number, a placeholder, a piece of
    the reply's JSON, a passage of prose, or (by language) another writing system."""
    return _choice_problem(choice, context, _mostly_han(body, context))


def _mostly_han(body: str, context: Context) -> bool:
    return context.language in _HAN_LANGUAGES and 2 * len(_HAN_RE.findall(body)) > len(_letters(body))


def _choice_problem(choice: str, context: Context, mostly_han: bool) -> str | None:
    seen = visible_form(choice)
    letters = _letters(seen)
    if len(letters) < 2 or all(ch.isdigit() for ch in letters):
        return "empty"
    if len(set(letters)) == 1 and letters[0].isascii():
        return "placeholder"
    plain = _without_marks(seen)
    if _placeholder(plain):
        return "placeholder"
    if _leaks_schema(plain):
        return "schema"
    if length_units(seen) > MAX_CHOICE_UNITS:
        return "long"
    if mostly_han and not _HAN_RE.search(seen):
        return "script"
    return "script" if _script_problem(seen, context) else None


def usable_choices(choices: list[str], body: str = "", context: Context = Context()) -> list[str]:
    """The offered actions that are actions, in order; the others are left out, each judged on its own. A string that
    holds several, joined as a turn shows them (`CHOICE_SEPARATOR`), loses only the parts that are none."""
    usable = []
    mostly_han = _mostly_han(body, context)
    for choice in choices:
        parts = choice.split(CHOICE_SEPARATOR)
        kept = [part.strip() for part in parts if _choice_problem(part, context, mostly_han) is None]
        whole = choice if len(kept) == len(parts) else CHOICE_SEPARATOR.join(kept)
        if whole and _choice_problem(whole, context, mostly_han) is None:
            usable.append(whole)
    return usable


#: the name it has always had here: a line of dialogue as it is shown, and whether nothing of it is in doubt
mend_line = spoken

LINES_ASK = "上一段的台詞混進了旁白或多餘的引號。dialogue 的 line 只寫這個人說出口的話，不要寫說話者的名字、引號與動作；請重新輸出。"
CHOICES_ASK = "上一段的選項不能用（空白、佔位文字、欄位名稱，或把整段敘事寫成選項）。請重新輸出，並給 2–3 個玩家此刻能做的事。"
