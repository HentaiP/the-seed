"""The gatekeeper's tools: the JSON schemas the engine sends, and the checks every model output passes before the
engine commits anything (shape, cast, choices, prose, magic)."""

from __future__ import annotations

import difflib
import re
import unicodedata
from dataclasses import dataclass

from theseed.core.text import _text, has_visible_text, visible_form
from theseed.world.state import World, canonical_speaker, speakable

from .speech import clean_line, of_no_pair, unquoted  # noqa: F401

# Expand the terms and their qualifiers alike, without changing the text a violation quotes.
_MAGIC_FORMS = str.maketrans({a: f"[{a}{b}]" for a, b in zip("術語癒療沒無並會發動喚點絲麼試圖嘗裝", "术语愈疗没无并会发动唤点丝么试图尝装")})
_MAGIC_TERMS = "魔法|法術|施法|咒語|火球|治癒術|治療術".translate(_MAGIC_FORMS)

#: (an English word ends where its own characters do, and a Han character beside it is none of them, as it is to `\b`)
MAGIC_RE = re.compile(_MAGIC_TERMS + r"|(?<![a-z0-9_])(?:spells?|magic|fireball)(?![a-z0-9_])", re.I)
#: ... and before it is known what the characters beside an English word were (`_whole_word`)
_MAGIC_TERM_RE = re.compile(_MAGIC_TERMS + r"|(?P<word>spells?|magic|fireball)", re.I)
CLAUSE_SPLIT_RE = re.compile(r"[，,；;。！？!?\n]|\.\s")
NEG_BEFORE_RE = re.compile(r"(沒有|沒|無|不是|並非|不存在|不用|不靠|禁止|不能|無法|不會)(施放|使用|發動|召喚|念出)?(任何|半點|一絲|什麼)?\s*$"
                           r"|(?<![a-z])(no|not|without|never|cannot)\s+(any\s+|a\s+)?$".translate(_MAGIC_FORMS), re.I)
ATTEMPT_BEFORE_RE = re.compile(r"(試圖|嘗試|想要|假裝)(要)?\s*$|(?<![a-z])(tries|try|tried|attempts?|attempted)\s+to\s+(cast\s+)?(a\s+)?$".translate(_MAGIC_FORMS), re.I)
#: a field's name where text should be; `line` before another word is an action ("Line the boat up")
SCHEMA_LEAK_RE = re.compile(r"^\W*(?:(?:narration|dialogue|choices|set_flags|speaker)\b|line\b(?!\s+[a-z]))|:\s*\[", re.I)

#: the free words of a plan that may not be passed on (`Session._told_plan`): the writer goes by what the player does
OWN_INTENT, OWN_BEAT = "見玩家行動", "照玩家這回合的行動，寫出合理的發展。"

PROGRESS_VALUES = ["推進劇情", "揭露資訊", "引入阻礙或代價", "日常互動"]


def _names_array(names: list[str], cap: int) -> dict:
    if not names:
        return {"type": "array", "maxItems": 0, "items": {"type": "string"}}
    return {"type": "array", "maxItems": cap, "items": {"type": "string", "enum": names}}


def turn_schema(world: World, cast_names: list[str], with_flags: bool = False) -> dict:
    """Writer schema. Every field is always present (empty lists when nothing applies).
    `cast_names` = who may be in the scene (validated plan cast, or eligible NPCs with --no-plan)."""
    speaker = {"type": "string", "enum": cast_names} if cast_names else {"type": "string"}
    props: dict = {
        "narration": {"type": "string"},
        "present": _names_array(cast_names, len(cast_names)),
        "dialogue": {"type": "array", "maxItems": max(6, 2 * len(cast_names)) if cast_names else 0, "items": {
            "type": "object", "additionalProperties": False, "required": ["speaker", "line"],
            "properties": {"speaker": speaker, "line": {"type": "string"}}}},
        "choices": {"type": "array", "minItems": 2, "maxItems": 3, "items": {"type": "string"}},
    }
    if with_flags:
        props["set_flags"] = _names_array(sorted(world.settable_flags()), 1)
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def plan_schema(world: World) -> dict:
    props: dict = {"player_intent": {"type": "string"}, "beat": {"type": "string"},
                   "progress": {"type": "string", "enum": PROGRESS_VALUES},
                   "on_stage": _names_array([n.name for n in speakable(world)], world.max_cast),
                   "set_flags": _names_array(sorted(world.settable_flags()), 1)}
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def matches_schema(obj, schema: dict) -> bool:
    """Local check for the JSON-schema subset this module generates (endpoints may not enforce it)."""
    t = schema.get("type")
    if t == "object":
        if not isinstance(obj, dict):
            return False
        props = schema.get("properties", {})
        if any(k not in obj for k in schema.get("required", [])):
            return False
        if schema.get("additionalProperties") is False and set(obj) - set(props):
            return False
        return all(matches_schema(obj[k], props[k]) for k in obj if k in props)
    if t == "array":
        if not isinstance(obj, list):
            return False
        if len(obj) < schema.get("minItems", 0) or len(obj) > schema.get("maxItems", len(obj)):
            return False
        return all(matches_schema(x, schema.get("items", {})) for x in obj)
    if t == "string":
        return isinstance(obj, str) and ("enum" not in schema or obj in schema["enum"])
    return True


def _str_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) for x in v)


def clean_choices(choices: list) -> list[str]:
    return [c.strip() for c in choices
            if isinstance(c, str) and has_visible_text(c) and not SCHEMA_LEAK_RE.search(c)][:3]


def shape_schema(schema: dict) -> dict:
    """Local shape check: same as `schema` but `set_flags` items are plain strings, so an ineligible
    flag proposal is judged by the gatekeeper (which discards the turn) rather than as a format error, and `choices` may
    hold too few, which is judged with the unusable ones (`quality`) and never voids a good narration."""
    props = dict(schema.get("properties", {}))
    if "set_flags" in props:
        props["set_flags"] = {"type": "array", "maxItems": 1, "items": {"type": "string"}}
    if "choices" in props:
        props["choices"] = {**props["choices"], "minItems": 0}
    return {**schema, "properties": props}


def proposed_names(obj, fields: tuple[str, ...]) -> list[str]:
    """Every name a reply (the planner's or the writer's) puts on the stage in `fields`, whatever container a malformed
    reply brings it in: an entry of `on_stage` or `present` (in a list, on its own, in a list inside the list) and the
    speaker of a `dialogue` line (in a list of lines, one line object on its own, lines inside a list inside the list,
    a speaker given as a list). The gatekeeper judges these names before the reply's shape, so a container that breaks
    the schema can never turn a name it would refuse into a format problem that earns a retry. Strings only: anything
    else in those places is the shape check's."""
    if not isinstance(obj, dict):
        return []
    names: list[str] = []
    for field in fields:
        if field == "dialogue":
            for line in _nested(obj.get(field), dict):
                names += _nested(line.get("speaker"), str)
        else:
            names += _nested(obj.get(field), str)
    return names


def _nested(value, kind: type) -> list:
    """The items of type `kind` in `value`: `value` itself, or those inside lists nested in it, in order (iterative: a
    decoded reply is bounded in depth and size before it gets here, and this walk cannot overflow either)."""
    found, stack = [], [value]
    while stack:
        item = stack.pop()
        if isinstance(item, kind):
            found.append(item)
        elif isinstance(item, list):
            stack.extend(reversed(item))
    return found


def normalize_names(world: World, obj, fields: tuple[str, ...]):
    """Map known ids/aliases to canonical display names before schema validation."""
    if not isinstance(obj, dict):
        return obj
    def canon(x):
        n = canonical_speaker(world, x) if isinstance(x, str) else None
        return n.name if n else x
    out = dict(obj)
    for f in fields:
        if f == "dialogue" and isinstance(out.get(f), list):
            out[f] = [{**d, "speaker": canon(d.get("speaker"))} if isinstance(d, dict) else d for d in out[f]]
        elif isinstance(out.get(f), list):
            out[f] = [canon(x) for x in out[f]]
    return out


def valid_turn(obj, schema: dict, min_choices: int = 2) -> bool:
    """A writer's reply of the right shape: its narration has text, every speaker is in `present`, and at least
    `min_choices` of its choices are shown (`clean_choices`). The engine takes 0: it judges the choices apart
    (`quality.usable_choices`), so that one bad choice is dropped and the reply is not a format problem."""
    if not matches_schema(obj, schema) or not _text(obj["narration"]) \
            or len(clean_choices(obj["choices"])) < min_choices:
        return False
    present = obj.get("present", [])
    return len(set(present)) == len(present) and all(d["speaker"] in present for d in obj.get("dialogue", []))


def valid_plan(obj, schema: dict) -> bool:
    return (matches_schema(obj, schema) and _text(obj["player_intent"]) and _text(obj["beat"])
            and len(set(obj.get("on_stage", []))) == len(obj.get("on_stage", [])))


def shape_fault(obj, schema: dict) -> str:
    """Which part of a reply that `valid_turn` or `valid_plan` refuses is out of shape, as a code: "missing" (a field is
    not there), "unknown" (one that is no field), else the first field, in the schema's order, that is not as asked
    ("speaker" for a line of someone `present` leaves out). A field's name, never what it holds."""
    props = schema.get("properties", {})
    if any(key not in obj for key in schema.get("required", [])):
        return "missing"
    if set(obj) - set(props):
        return "unknown"
    for key, part in props.items():
        if not matches_schema(obj[key], part) or key in ("narration", "player_intent", "beat") and not _text(obj[key]) \
                or key in ("present", "on_stage") and len(set(obj[key])) != len(obj[key]):
            return key
    return "speaker"


CHOICES_HEAD = "你可以："


@dataclass(frozen=True)
class Passage:
    """One piece of a turn's text: `kind` is "narration", or "line" (what `name`, the speaker's display name, says),
    and `start` and `end` say where its words are in the text, in characters (code points). A line's words are without
    the speaker and the quotation marks around them."""

    kind: str
    start: int
    end: int
    name: str | None = None


def body_passages(obj: dict) -> tuple[str, tuple[Passage, ...]]:
    """(the body of a turn's text, its passages): the narration, then each line as a paragraph `name：「words」`. The one
    place the text is put together, so where each passage stands is known as it is written, never read off the text (a
    narration may quote the very same form)."""
    text = obj["narration"].strip()
    passages = [Passage("narration", 0, len(text))]
    for d in obj.get("dialogue") or []:
        words = clean_line(d["line"])
        text += f"\n\n{d['speaker']}：「"
        passages.append(Passage("line", len(text), len(text) + len(words), d["speaker"]))
        text += words + "」"
    return text, tuple(passages)


def render_body(obj: dict) -> str:
    """A turn's narration and its lines, as `render_turn` shows them, without the offered actions: what the gate
    judges as a whole (magic, a repeat, other players)."""
    return body_passages(obj)[0]


def render_turn(obj: dict) -> str:
    choices = clean_choices(obj.get("choices") or [])
    body = render_body(obj)
    return body + "\n\n" + CHOICES_HEAD + "／".join(choices) if choices else body


def body_of(text: str) -> str:
    """A turn's text as `render_turn` gave it, without its offered actions (the last paragraph, `CHOICES_HEAD` and the
    choices): the body `render_body` gave. Judged by the text alone, for a history message that does not say where its
    body ends (`BODY_CHARS`, which `message_body` reads first)."""
    head, sep, tail = text.rpartition("\n\n" + CHOICES_HEAD)
    return head if sep and "\n\n" not in tail else text


#: the key of a writer's history message (the engine's reply) that says how many characters of its text are the body
#: (`render_body`); the rest is the offered actions. A message written before it was kept has none.
BODY_CHARS = "body_chars"
#: ... and that says who had a line in it, of the NPCs who may leave for good (`engine.Session._there`): id -> name
THERE = "there"
#: ... of how many at most, and how long a name
THERE_MOST, THERE_CHARS = 64, 200


def message_body(message: dict) -> str:
    """The body of a writer's history message: its first `BODY_CHARS` characters, as the engine recorded them (a
    choice that holds a blank line, or a body whose last paragraph begins as `CHOICES_HEAD` does, cut where it was
    rendered); a message without that count is cut by its text (`body_of`)."""
    text = message.get("content") or ""
    count = message.get(BODY_CHARS)
    if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= len(text):
        return text[:count]
    return body_of(text)


def _folded(text: str) -> tuple[str, list[int]]:
    """`text` as a reader sees it, its letters in their plain form (NFKC: `ＭＡＧＩＣ`, `ⓜagic`), and for each character what
    it was: 0 a letter or a sign of its own, 1 a symbol that shows one letter (`ⓜ`), 2 one that stands for several (`™`)."""
    out, kinds = [], []
    for ch in visible_form(text):
        plain = "".join(c for c in unicodedata.normalize("NFKC", ch) if unicodedata.category(c) not in ("Mn", "Me"))
        out.append(plain)
        kinds += [0 if ch == plain or not any(map(str.isalnum, plain)) else min(len(plain), 2)] * len(plain)
    return "".join(out), kinds


def _whole_word(text: str, kinds: list[int], start: int, end: int) -> bool:
    """Whether the English word at `text[start:end]` is one: it ends where its own characters do. A Han character beside it
    is none of them, and neither is a symbol (`magic™`, `magicⓡ`), unless the word goes on in the same symbols."""
    def goes_on(inside: int, beside: int) -> bool:
        if not 0 <= beside < len(text):
            return False
        ch = text[beside]
        letter = ch.isascii() and ch.isalnum() or ch == "_" or unicodedata.name(ch, "").startswith("LATIN ")
        return letter and (kinds[beside] == 0 or kinds[beside] == kinds[inside] == 1)
    return not goes_on(start, start - 1) and not goes_on(end - 1, end)


def magic_violations(text: str) -> list[str]:
    """Magic terms asserted in a clause, as a reader sees the text (`_folded`). Excused only by an explicit negation or
    attempt that ends right before the term (「沒有任何魔法」「你試圖施法」「without magic」)."""
    hits = []
    text, kinds = _folded(text)
    ends = [(m.start(), m.end()) for m in CLAUSE_SPLIT_RE.finditer(text)] + [(len(text), len(text))]
    for at, (end, _) in zip([0, *(after for _, after in ends)], ends):
        clause = text[at:end]
        forms = kinds[at:end]
        for m in _MAGIC_TERM_RE.finditer(clause):
            if m["word"] and not _whole_word(clause, forms, *m.span()):
                continue
            before = clause[max(0, m.start() - 24):m.start()]
            if NEG_BEFORE_RE.search(before) or ATTEMPT_BEFORE_RE.search(before):
                continue
            hits.append(clause[max(0, m.start() - 8):m.end() + 8].strip())
    return hits


def too_similar(a: str, b: str, threshold: float = 0.75) -> bool:
    return bool(a and b) and difflib.SequenceMatcher(None, a, b).ratio() >= threshold
