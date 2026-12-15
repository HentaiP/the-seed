"""The gatekeeper's tools: the JSON schemas the engine sends, and the checks every model output passes before the
engine commits anything (shape, cast, choices, prose, magic)."""

from __future__ import annotations

import difflib
import re

from theseed.core.text import _text, has_visible_text
from theseed.world.state import World, canonical_speaker, speakable

MAGIC_RE = re.compile(r"魔法|法術|施法|咒語|火球|治癒術|治療術|\bspells?\b|\bmagic\b|\bfireball\b", re.I)
CLAUSE_SPLIT_RE = re.compile(r"[，,；;。！？!?\n]|\.\s")
NEG_BEFORE_RE = re.compile(r"(沒有|沒|無|不是|並非|不存在|不用|不靠|禁止|不能|無法|不會)(施放|使用|發動|召喚|念出)?(任何|半點|一絲|什麼)?$"
                           r"|\b(no|not|without|never|cannot)\s+(any\s+|a\s+)?$", re.I)
ATTEMPT_BEFORE_RE = re.compile(r"(試圖|嘗試|想要|假裝)(要)?$|\b(tries|try|tried|attempts?|attempted)\s+to\s+(cast\s+)?(a\s+)?$", re.I)
SCHEMA_LEAK_RE = re.compile(r"^\W*(narration|dialogue|choices|set_flags|speaker|line)\b|:\s*\[", re.I)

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


def clean_line(s: str) -> str:
    return s.strip().strip("「」『』\"'“”").strip()


def clean_choices(choices: list) -> list[str]:
    return [c.strip() for c in choices
            if isinstance(c, str) and has_visible_text(c) and not SCHEMA_LEAK_RE.search(c)][:3]


def shape_schema(schema: dict) -> dict:
    """Local shape check: same as `schema` but `set_flags` items are plain strings, so an ineligible
    flag proposal is judged by the gatekeeper (which discards the turn) rather than as a format error."""
    if "set_flags" not in schema.get("properties", {}):
        return schema
    props = dict(schema["properties"])
    props["set_flags"] = {"type": "array", "maxItems": 1, "items": {"type": "string"}}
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


def valid_turn(obj, schema: dict) -> bool:
    if not matches_schema(obj, schema) or not _text(obj["narration"]) or len(clean_choices(obj["choices"])) < 2:
        return False
    present = obj.get("present", [])
    return len(set(present)) == len(present) and all(d["speaker"] in present for d in obj.get("dialogue", []))


def valid_plan(obj, schema: dict) -> bool:
    return (matches_schema(obj, schema) and _text(obj["player_intent"]) and _text(obj["beat"])
            and len(set(obj.get("on_stage", []))) == len(obj.get("on_stage", [])))


def render_turn(obj: dict) -> str:
    parts = [obj["narration"].strip()]
    parts += [f"{d['speaker']}：「{clean_line(d['line'])}」" for d in obj.get("dialogue") or []]
    choices = clean_choices(obj.get("choices") or [])
    if choices:
        parts.append("你可以：" + "／".join(choices))
    return "\n\n".join(parts)


def magic_violations(text: str) -> list[str]:
    """Magic terms asserted in a clause. Excused only by an explicit negation or attempt that ends
    right before the term (「沒有任何魔法」「你試圖施法」「without magic」)."""
    hits = []
    for clause in CLAUSE_SPLIT_RE.split(text):
        for m in MAGIC_RE.finditer(clause):
            before = clause[max(0, m.start() - 24):m.start()]
            if NEG_BEFORE_RE.search(before) or ATTEMPT_BEFORE_RE.search(before):
                continue
            hits.append(clause[max(0, m.start() - 8):m.end() + 8].strip())
    return hits


def too_similar(a: str, b: str, threshold: float = 0.75) -> bool:
    return bool(a and b) and difflib.SequenceMatcher(None, a, b).ratio() >= threshold
