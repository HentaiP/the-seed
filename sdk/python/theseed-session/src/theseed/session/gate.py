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
#: ... and where somebody on stage is asked of what was before (`FROM_MEMORY`): the planner sees no memory, so what it wrote of that is
#: a guess, and a writer that has the memory before it goes by the plan all the same
_MEMORY_BEAT = ("玩家說到以前的事，由 from_memory 列出的人自己回想，當場開口回答：一定寫進 dialogue，line 只放他說出口的話，不夾動作與引號。"
                "【NPC 記憶】和前文裡有的，就在台詞裡把那件事說出來（名字、東西、樣子、約好的時間地點），不能只說「記得」；兩處都沒有的，他就說不記得有這回事，"
                "不順著承認，也不編出別的人、別的話或別的事來補。別人私下告訴他的事不說出去。")
#: ... and of others he says neither yes nor no: no memory of another player's words is ever before the writer, so whatever it said
#: of them would be made up, and a "nobody came" may be untrue
MEMORY_BEAT = (_MEMORY_BEAT + "人物卡「知道」裡寫的人和事照卡片講，不算；玩家問到別人（有沒有別人來過、別人說過什麼、誰在找誰）時，上面「沒有的就說沒有」不適用：【NPC 記憶】不會列出別人的事，"
               "所以沒看到不代表沒有。關於別人，台詞裡只能有一句像「別人的事我不講」的話，換成他的口氣，說完就停；"
               "「這幾天沒有人來」「有人來過」「有個人問過路」都不能說，旁白也不能寫。")
#: ... and where a flag the plan proposed was not established after all (`Session._told_plan`), refused by the rules or by a second look
#: (`flagcheck`): the planner wrote it done. What is told instead begins so, and says of which thing it is that it is not
UNDONE_BEAT = "照玩家這回合寫的行動，寫他做了什麼、當場有什麼反應。"


def undone_beat(what: str = "他想做成的那件事") -> str:
    return (f"{UNDONE_BEAT}{what}這一回合還沒有完成：玩家正在做這件事的話，就停在還沒做成的地方，讓他看得出做到哪裡、還差什麼，"
            "不要寫成已經做到；玩家做的是別的事，就不要提起它。")


def engine_beat(beat) -> bool:
    """Whether a plan's beat is one of the engine's own, which says nothing of what happened (a save may hold the shorter
    `_MEMORY_BEAT` of an engine before this one)."""
    return isinstance(beat, str) and (beat == OWN_BEAT or beat.startswith((_MEMORY_BEAT, UNDONE_BEAT)))


def is_undone_beat(beat) -> bool:
    return isinstance(beat, str) and beat.removeprefix(MEMORY_BEAT).removeprefix(_MEMORY_BEAT).startswith(UNDONE_BEAT)


#: the field of a plan that names whom the player's line asks to remember, only where NPCs keep memory (`plan_schema`)
FROM_MEMORY = "from_memory"

PROGRESS_VALUES = ["推進劇情", "揭露資訊", "引入阻礙或代價", EVERYDAY := "日常互動"]


def _names_array(names: list[str], cap: int) -> dict:
    if not names:
        return {"type": "array", "maxItems": 0, "items": {"type": "string"}}
    return {"type": "array", "maxItems": cap, "items": {"type": "string", "enum": names}}


def turn_schema(world: World, cast_names: list[str], with_flags: bool = False, trades: list[str] | None = None) -> dict:
    """Writer schema. Every field is always present (empty lists when nothing applies).
    `cast_names` = who may be in the scene (validated plan cast, or eligible NPCs with --no-plan). `trades` = the ids of the trades it may
    say the turn made, where it is told of any (None: it is not, and there is no such field)."""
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
        if trades is not None:
            props["trade"] = _names_array(trades, 1)
    return {"type": "object", "additionalProperties": False, "required": list(props), "properties": props}


def plan_schema(world: World, remembers: bool = False, trades: list[str] | None = None) -> dict:
    """The planner's schema; with `remembers`, of a session that keeps memory, FROM_MEMORY is a field of it, and with `trades` (the ids of
    those that can be made) which of them the turn makes."""
    names = [n.name for n in speakable(world)]
    # (whether anything changes hands is said before what happens is written: a plan that wrote first told of a sale and named none)
    props: dict = {"player_intent": {"type": "string"}, **({FROM_MEMORY: _names_array(names, world.max_cast)} if remembers else {}),
                   **({} if trades is None else {"trade": _names_array(trades, 1)}), "beat": {"type": "string"},
                   "progress": {"type": "string", "enum": PROGRESS_VALUES},
                   "on_stage": _names_array(names, world.max_cast),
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
    flag proposal is judged by the gatekeeper (which discards the turn) rather than as a format error (a `trade` likewise), and `choices` may
    hold too few, which is judged with the unusable ones (`quality`) and never voids a good narration."""
    props = dict(schema.get("properties", {}))
    for key in ("set_flags", "trade"):
        if key in props:
            props[key] = {"type": "array", "maxItems": 1, "items": {"type": "string"}}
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


def mended_plan(plan: dict, line: str, schema: dict) -> dict:
    """A planner's reply with what it left out, or left empty, put in where nobody can doubt what belongs there, so that no turn is void for it: what the player
    means to do is what they wrote (`line`), progress is the everyday kind, and nobody on stage and no trade are none. What is there and wrong is wrong
    as ever, for it may hold what the gatekeeper is to see. What happens (`beat`), and whether a flag is proposed (`set_flags`), is the planner's alone to say."""
    fill = {"player_intent": line, "progress": EVERYDAY, "on_stage": [], "trade": []}
    return {**plan, **{key: value for key, value in fill.items() if key in schema["properties"] and (plan.get(key) is None or plan[key] == [] or isinstance(plan[key], str) and not _text(plan[key]))}}


def shape_ask(plan, fault: str, schema: dict) -> str:
    """What is out of shape in a planner's reply, for the one that has to write it again: by the names of the schema, and nothing of what it wrote."""
    if fault == "missing":
        return "少了 " + "、".join(key for key in schema["required"] if key not in plan) + "。"
    return "多了 schema 沒有的欄位。" if fault == "unknown" else f"{fault} 是空的，或不合 schema。" if fault in schema["properties"] else ""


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
#: ... and that says that it is a round of a fight the engine told (`engine.Session._sent`): True, or not there
ROUND = "round"
#: ... of how many at most, and how long a name
THERE_MOST, THERE_CHARS = 64, 200


def without_rounds(history: list[dict]) -> list[dict]:
    """A history without the rounds of a fight that the engine told (ROUND), each with the player's line."""
    rounds = {i for i, m in enumerate(history) if m.get(ROUND)}
    return [m for i, m in enumerate(history) if i not in rounds and i + 1 not in rounds] if rounds else history


def message_body(message: dict) -> str:
    """The body of a writer's history message: its first `BODY_CHARS` characters, as the engine recorded them (a
    choice that holds a blank line, or a body whose last paragraph begins as `CHOICES_HEAD` does, cut where it was
    rendered); a message without that count is cut by its text (`body_of`)."""
    text = message.get("content") or ""
    count = message.get(BODY_CHARS)
    if isinstance(count, int) and not isinstance(count, bool) and 0 <= count <= len(text):
        return text[:count]
    return body_of(text)


def scene_text(message: dict) -> str:
    """Player actions and narration only. Without a recorded boundary even a multiline offer is not evidence."""
    if message["role"] == "user":
        return message["content"]
    if BODY_CHARS in message:
        return message_body(message)
    return message["content"].partition("\n\n" + CHOICES_HEAD)[0]

def reply_body(reply: str, history: list[dict]) -> str:
    """Recover the narration from a saved reply suffix, even when a choice contains a blank line."""
    if not reply:
        return ""
    for message in reversed(history):
        if message["role"] == "assistant" and message["content"].endswith(reply):
            return scene_text(message)[-len(reply):]
    return scene_text({"role": "assistant", "content": reply})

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
