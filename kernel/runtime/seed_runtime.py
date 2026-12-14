#!/usr/bin/env python3
"""
The Seed — Kernel runtime reference implementation (narrative layer).

KERNEL_SPEC §4 defines structured world flags and NPC knowledge boundaries;
§3 lets each world choose its ruleset, including `ruleset.magic_system`.
This module is a small, runnable reference for §4.

Validate first, then run
------------------------
A zone is loaded only if every file matches the Seed templates exactly
(see README "資料格式"). Any deviation is reported and the zone refuses to
run. There is no partial acceptance and no guessing at non-standard shapes.

Engine owns state, model narrates
---------------------------------
  * the ENGINE computes world state deterministically: clock and cycles,
    temperature, weather (seeded), world flags, NPC routines and gates;
  * a low-temperature PLANNER decides the beat, who is on stage and which
    flag (if any) the player's action satisfies; its plan is gatekept and any
    flag or cast rejection discards the turn (no retry);
  * a WRITER turns the validated plan into narration (JSON schema; speakers
    and flags are enums);
  * a GATEKEEPER checks every model output before the engine commits it.
    Flag-related rejections discard the turn at once; format, prose and
    transport problems are retried within a small budget. A discarded turn
    changes nothing.

  python kernel/runtime/seed_runtime.py --audit kernel/runtime/examples/mistweir --strict
  python kernel/runtime/seed_runtime.py --zone kernel/runtime/examples/mistweir/zones/zone-001 --dry-run
  SEED_LLM_API_KEY=... python kernel/runtime/seed_runtime.py --zone <dir> --base-url <url> --model <name>

Requires PyYAML. MIT (see LICENSE).
"""

from __future__ import annotations

import argparse
import contextlib
import http.client
import difflib
import json
import math
import os
import random
import re
import sys
import urllib.error
import urllib.parse
import urllib.request
from dataclasses import dataclass, field
from itertools import islice
from pathlib import Path

try:
    import yaml
except ImportError:  # pragma: no cover
    sys.exit("seed_runtime needs PyYAML: pip install pyyaml")

# --------------------------------------------------------------------------- constants

NAME = r"[A-Za-z][A-Za-z0-9_\-]{0,63}"
NAME_RE = re.compile(NAME)
FLAG_SET_RE = re.compile(r"(?<![A-Za-z0-9_.])world_flag\.(" + NAME + r")\s*=\s*true\b")
FRONT_RE = re.compile(r"\A---[ \t]*\n(?:(.*?)\n)??---[ \t]*(?:\n|\Z)", re.S)
# Indentation is spaces and tabs only. `\s*` also matches newlines, so every blank line used to
# rescan all the blank lines after it: quadratic time on a file made of nothing but newlines.
FENCE_LINE_RE = re.compile(r"^[ \t]*(```|~~~)", re.M)
YAML_BLOCK_RE = re.compile(r"^```yaml\n(.*?)\n```[ \t]*$", re.S | re.M)
PLACE_RE = re.compile(r"^(\s*)[-*]\s+\*\*([^*]+)\*\*")
MAP_SECTION_RE = re.compile(r"空間|地圖|地形|拓撲|地標|Map|Layout|Spatial", re.I)
MAGIC_RE = re.compile(r"魔法|法術|施法|咒語|火球|治癒術|治療術|\bspells?\b|\bmagic\b|\bfireball\b", re.I)
CLAUSE_SPLIT_RE = re.compile(r"[，,；;。！？!?\n]|\.\s")
NEG_BEFORE_RE = re.compile(r"(沒有|沒|無|不是|並非|不存在|不用|不靠|禁止|不能|無法|不會)(施放|使用|發動|召喚|念出)?(任何|半點|一絲|什麼)?$"
                           r"|\b(no|not|without|never|cannot)\s+(any\s+|a\s+)?$", re.I)
ATTEMPT_BEFORE_RE = re.compile(r"(試圖|嘗試|想要|假裝)(要)?$|\b(tries|try|tried|attempts?|attempted)\s+to\s+(cast\s+)?(a\s+)?$", re.I)
THINK_RE = re.compile(r"\A\s*<think>.*?</think>", re.S)
SCHEMA_LEAK_RE = re.compile(r"^\W*(narration|dialogue|choices|set_flags|speaker|line)\b|:\s*\[", re.I)

PROGRESS_VALUES = ["推進劇情", "揭露資訊", "引入阻礙或代價", "日常互動"]
WEATHER_SLOT_MIN = 30
DEFAULT_PHASES = [("morning", "上午", 360), ("afternoon", "下午", 300), ("evening", "傍晚", 180), ("night", "夜晚", 600)]

# Diagnostics are bounded: one interpolated value is described, never dumped whole (a crafted
# file could otherwise turn one error message into megabytes of text).
MAX_DIAGNOSTIC_VALUE_CHARS = 200


def _short_repr(value, limit: int = MAX_DIAGNOSTIC_VALUE_CHARS) -> str:
    """repr() of a parsed value as the command line has always printed it, capped for the long ones.

    Whatever fits is shown as it is, containers included (`invalid value [1, 2, {'a': 'b'}]`); a longer
    repr is cut. A container with more items than `limit` cannot fit whatever they are, so it is
    described by its size and its repr is never built.
    """
    if isinstance(value, (dict, list, tuple, set, frozenset, bytes)) and len(value) > limit:
        return f"<{type(value).__name__} of {len(value)} items>"
    if isinstance(value, str) and len(value) > limit:
        return repr(value[:limit])[:-1] + "…'"
    try:
        text = repr(value)
    except (RecursionError, ValueError):
        return f"<{type(value).__name__}>"
    return text if len(text) <= limit else text[:limit] + "…"


def _bounded(text: str, limit: int = MAX_DIAGNOSTIC_VALUE_CHARS * 2) -> str:
    return text if len(text) <= limit else text[:limit] + "…"


# One message names at most this many keys or names; a mapping with thousands of them is described by a count.
MAX_LISTED_ITEMS = 10


def _list_text(items, limit: int = MAX_LISTED_ITEMS) -> str:
    """A bounded rendering of a collection of names: `['a', 'b']`, or `['a', 'b', … and 40 more]`.

    Every item goes through `_short_repr`, never through `str()`: a YAML key can be an integer with
    thousands of digits (hexadecimal literals have no length limit in Python), and turning one into
    decimal text raises ValueError. At most `limit` items are rendered, so the cost is bounded too.
    """
    shown, more = [], 0
    for item in items:
        if len(shown) < limit:
            shown.append(_short_repr(item))
        else:
            more += 1
    return "[" + ", ".join(shown) + (f", … and {more} more" if more else "") + "]"


# Typed field specs (Seed templates + the optional runtime fields documented in README).
# A spec value is either a predicate or a nested spec dict.
def _is_num(v) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:                       # a 310-digit integer is not a float, but it is still a number literal
        return math.isfinite(v)
    except (OverflowError, ValueError):
        return False


def _is_int(v, lo: int = 0) -> bool:
    return not isinstance(v, bool) and isinstance(v, int) and v >= lo


def _is_bool(v) -> bool:
    return isinstance(v, bool)


def _enum(*values):
    return lambda v: isinstance(v, str) and v in values


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and x.strip() for x in v)


def _strs_nonempty(v) -> bool:
    return _strs(v) and bool(v)


def _txt(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


MAGIC_SYSTEMS = ("none", "elemental", "tactical_tech", "custom")
MANIFEST_SPEC = {
    "schema": _txt, "world_id": _txt, "display_name": _txt, "version": _txt, "license_content": _txt,
    "license_code": _txt, "non_commercial": _is_bool,
    "topology": {"type": _enum("vertical_tower", "open_continent", "archipelago", "orbital_ring"),
                 "total_zones": lambda v: _is_int(v, 1), "scale_unit": _txt},
    "ruleset": {"combat_model": _txt, "magic_system": _enum(*MAGIC_SYSTEMS), "permadeath_mode": _txt,
                "currency_name": _txt, "skill_proficiency_cap": lambda v: _is_int(v, 1)},
    "nexus_compatibility": {"accepts_inbound_avatars": _is_bool, "exports_outbound_avatars": _is_bool,
                            "conversion_profile": _txt, "strip_world_exclusive_items": _is_bool,
                            "preserve_skill_proficiency_ratio": _is_num},
}
ZONE_README_SPEC = {
    "zone_id": _txt, "name": _txt, "en_name": _txt, "tier": lambda v: _is_int(v, 1),
    "recommended_level": lambda v: isinstance(v, list) and len(v) == 2 and all(_is_int(x) for x in v) and v[0] <= v[1],
    "climate": _txt, "safe_zone_radius_m": _is_num, "anti_crystal_boss_room": _is_bool, "status": _txt,
    "maintainers": _strs,
}
ENV_SPEC = {
    "schema": _txt, "zone_id": _txt, "zone_name": _txt, "diameter_km": _is_num, "gravity_g": _is_num,
    "atmosphere": {"temperature_c": _is_num, "humidity_pct": _is_num, "barometric_hpa": _is_num,
                   "wind_speed_ms": _is_num, "wind_direction": _txt, "weather_cycle": _strs_nonempty},
    "sight": {"sky_preset": _txt, "sun_elevation_deg": _is_num, "fog_density": _is_num,
              "dominant_palette": _strs, "landmark_visibility_km": _is_num},
    "hearing": {"acoustic_profile": _txt, "ambient_db": _is_num, "layers": _strs_nonempty},
    "touch": {"ground_materials": _strs_nonempty, "surface_friction": _is_num, "air_feel": _txt},
    "smell": {"primary_notes": _strs_nonempty, "secondary_notes": _strs},
    "taste_local_specialties": _strs,
    "cycles": lambda v: True,   # validated separately
}
ENV_REQUIRED = [("atmosphere", "temperature_c"), ("hearing", "layers"), ("touch", "ground_materials"), ("smell", "primary_notes")]
NPC_SPEC = {"npc_id": lambda v: isinstance(v, str) and bool(NAME_RE.fullmatch(v)), "name": _txt, "role": _txt,
            "is_ai_npc": _is_bool, "height_m": _is_num, "aliases": _strs,
            "appears_when": lambda v: True, "persona": lambda v: True}   # last two validated separately
PERSONA_SPEC = {"speech_style": _txt, "knowledge_scope": lambda v: True, "values": _strs,
                "daily_routine": lambda v: True, "boundaries": _strs}
QUEST_SPEC = {"quest_id": _txt, "title": _txt, "type": _enum("main_story", "side_story", "dynamic_ecology", "hidden_chain"),
              "zone_id": _txt, "recommended_level": _is_int, "repeatable": _is_bool, "prerequisites": _strs,
              "flag_rules": lambda v: True}
RULE_KEYS = {"requires_flags", "excludes_flags", "phases", "npc_present", "trigger"}


def check_fields(d: dict, spec: dict, where: str, errors: list[str]) -> None:
    """Unknown keys and wrong value types are errors; nested specs recurse.

    With bounded diagnostics (`errors` is a Diagnostics) only the first few unknown keys of one mapping
    get a message each: the rest are counted and summarised, so a mapping with thousands of unknown keys
    never turns into thousands of strings.
    """
    cap = getattr(errors, "unknown_cap", None)
    listed = hidden = 0
    for k, v in d.items():
        if k not in spec:
            if cap is None or listed < cap:
                errors.append(f"{where}: unknown key {_short_repr(k)}")
                listed += 1
            else:
                hidden += 1
        elif isinstance(spec[k], dict):
            if not isinstance(v, dict):
                errors.append(f"{where}.{k}: must be a mapping")
            else:
                check_fields(v, spec[k], f"{where}.{k}", errors)
        elif not spec[k](v):
            errors.append(f"{where}.{k}: invalid value {_short_repr(v)}")
    if hidden:
        errors.skip(hidden)
        errors.note(f"{where}: {hidden} more unknown keys are not listed")


SYSTEM_RULES = """你是開源虛擬世界「{world}」的文字潛行 GM。
規則（不可違反）：
1. {magic_rule}
2. 五感優先：每段敘事都要寫到溫度、腳下觸感與聲音、空氣裡的氣味。
3. 時間、光照、氣溫、天氣與世界旗標由「引擎狀態」決定。照引擎狀態描寫，不得自行推進時間、改天氣或宣稱旗標已成立。
4. NPC 只說自己知道的事（knows），絕不透露不知道的事（does_not_know），嚴守邊界；不得替玩家做決定，不得編造與區域資料矛盾的設定。
全部使用繁體中文。輸出格式由引擎以 JSON schema 鎖定（每個欄位都必須出現）：
- narration：環境與動作敘述（第二人稱，150–300 字）
- present：此刻實際在場的 NPC（只能從本回合登場名單中選；沒有人就給空陣列）
- dialogue：NPC 台詞，speaker 必須列在 present 裡；沒有 NPC 開口就給空陣列
- choices：2–3 個玩家此刻能做的事"""

WRITER_FLAG_RULE = """
- set_flags：對照【目前可成立的旗標】的條件，只有玩家這回合的行動確實滿足時才填；否則空陣列（清單為「（無）」時一律給空陣列）"""

PLANNER_PROMPT = """你是 GM 的劇情規劃者。根據引擎狀態與玩家行動，先決定這一回合要發生什麼，不寫敘事。
原則：回應玩家的具體行動；讓場面往前走（新資訊、新人物、新阻礙或代價），不要原地重複；
只安排「可登場 NPC」清單中的人物；不替玩家做決定；遵守世界規則與引擎狀態。
每個欄位都必須出現。on_stage：本回合登場的人物（沒有人就給空陣列）。
set_flags：對照【目前可成立的旗標】每一條的條件與需要在場的人物，只有玩家這回合的行動確實滿足時才填一個；口頭宣告、條件未齊或只是靠近都不算，否則空陣列（清單為「（無）」時一律給空陣列）。"""

MAGIC_RULES = {
    "none": "本世界沒有魔法（ruleset.magic_system: none）：不存在任何施法、魔力或超自然治療；只能靠武器、技藝、道具與物理機關。",
    "other": "本世界的魔法系統為「{system}」：只能使用世界包與區域資料中定義過的能力。",
}
DISCARDED_TURN = "（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）"


# --------------------------------------------------------------------------- YAML & files

class _UniqueKeyLoader(yaml.SafeLoader):
    """SafeLoader that rejects duplicate mapping keys instead of keeping the last one."""


def _construct_unique_mapping(loader, node, deep=False):
    # A set keeps the duplicate check linear in the number of keys; YAML allows unhashable
    # keys (a sequence or mapping as a key), so those fall back to a comparison list.
    seen: set = set()
    seen_unhashable: list = []
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        try:
            duplicate = key in seen
        except TypeError:
            duplicate = any(key == other for other in seen_unhashable)
            if not duplicate:
                seen_unhashable.append(key)
        else:
            seen.add(key)
        if duplicate:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key {_short_repr(key)}", key_node.start_mark)
    return yaml.SafeLoader.construct_mapping(loader, node, deep=deep)


_UniqueKeyLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _construct_unique_mapping)
# Timestamps stay strings: every value the runtime uses is a str, number, bool, list or mapping.
_UniqueKeyLoader.yaml_implicit_resolvers = {
    k: [(tag, rx) for tag, rx in v if tag != "tag:yaml.org,2002:timestamp"]
    for k, v in yaml.SafeLoader.yaml_implicit_resolvers.items()}


@dataclass(frozen=True)
class ValidationLimits:
    """Optional budgets for one validation run (the command line passes none).

    The MCP server passes these so one crafted world pack cannot turn a bounded request into
    unbounded work. `yaml_nodes` and `yaml_depth` bound a single document; `yaml_total_*` bound all the
    YAML one validation (or one whole audit) parses, so many small documents cannot add up to
    unbounded work either. `yaml_number_chars` bounds one number literal: what a number costs to
    construct is not covered by the node count (a sexagesimal `1:1:1:...` is one node, built by
    quadratic big-integer arithmetic). The cross-file analysis has its own budgets: `max_flags` and `max_edges`
    (flag rules plus NPC `appears_when` entries) are checked before anything is built,
    `max_dependency_edges` counts the same graph after `npc_present` has been expanded into the
    NPCs' own requirements, `max_graph_steps` is the work the closure and the exclusion check may
    spend, and `max_diagnostics` is how many problems the analysis lists before it stops.

    Diagnostics are bounded while they are produced, not afterwards: a mapping lists `max_unknown_keys`
    unknown keys one by one and summarises the rest, one file keeps `max_file_errors` messages, one zone
    keeps `max_zone_errors`. Everything beyond that is still *counted* (see Diagnostics), so the verdict
    and the totals never depend on how many messages were kept. `max_report_bytes` caps the text of an
    audit report, which is built incrementally. Spending a budget is a bounded validation error, never
    an exception.
    """

    yaml_nodes: int = 50_000
    yaml_depth: int = 64
    yaml_number_chars: int = 64
    yaml_total_nodes: int = 1_000_000
    yaml_total_bytes: int = 33_554_432
    yaml_total_docs: int = 20_000
    max_flags: int = 2_000
    max_edges: int = 20_000
    max_dependency_edges: int = 20_000
    max_graph_steps: int = 1_000_000
    max_diagnostics: int = 200
    max_unknown_keys: int = 10
    max_file_errors: int = 50
    max_zone_errors: int = 500
    max_report_bytes: int = 262_144


class Diagnostics(list):
    """The error list of one bounded validation.

    The command line uses a plain list and nothing here applies to it. With limits this is still a list of
    messages in order, but it stops *storing* them at `max_zone_errors` (and one file at
    `max_file_errors`) while `total` keeps counting every error that was found. `total` is therefore what
    to compare when asking "did this file add an error?" or "how many errors are there?"; `len()` is only
    how many messages were kept. A line that stands in for errors that were counted but not listed
    ("37 more unknown keys are not listed") is stored with `note()` and is not counted again.
    """

    def __init__(self, limits: ValidationLimits):
        super().__init__()
        self.total = 0
        self.unknown_cap = limits.max_unknown_keys
        self._room = limits.max_zone_errors
        self._file_room = limits.max_file_errors
        self._scope: list | None = None            # [label, errors reported in the file being read]

    def append(self, message: str) -> None:
        self.total += 1
        scope = self._scope
        if scope is not None:
            scope[1] += 1
            if scope[1] > self._file_room:
                return
        self._keep(message)

    def skip(self, count: int = 1) -> None:
        """Count errors that are deliberately not stored."""
        self.total += count

    def note(self, message: str) -> None:
        """Store a line that stands in for errors already counted (or counted by `skip`)."""
        self._keep(message)

    def replay(self, messages: list[str], total: int) -> None:
        """Add what an earlier, identical file reported (a manifest shared by many zones)."""
        for message in messages:
            self._keep(message)
        self.total += total

    def _keep(self, message: str) -> None:
        if len(self) < self._room:
            list.append(self, message)

    @contextlib.contextmanager
    def file(self, label: str):
        """Errors reported inside the block belong to one file, which keeps at most `max_file_errors`."""
        outer, scope = self._scope, [label, 0]
        self._scope = scope
        try:
            yield
        finally:
            self._scope = outer
            if scope[1] > self._file_room:
                self.note(f"{label}: {scope[1] - self._file_room} more errors are not listed "
                          f"(one file lists its first {self._file_room})")


def _nerr(errors) -> int:
    """How many errors have been reported so far (not how many were kept)."""
    return errors.total if isinstance(errors, Diagnostics) else len(errors)


def _file_scope(errors, label: str):
    """`errors.file(label)` for bounded diagnostics; nothing for a plain list."""
    return errors.file(label) if isinstance(errors, Diagnostics) else contextlib.nullcontext()


#: Explicit YAML tags the guarded loader accepts: the ones whose Python value is exactly what the
#: Seed formats can hold. Anything else (`!!timestamp`, `!!binary`, `!!set`, `!!omap`, `!!pairs`,
#: local tags) is refused: timestamps stay strings on purpose, and the rest have no place in a zone.
_YAML_CORE = "tag:yaml.org,2002:"
_ALLOWED_EXPLICIT_TAGS = frozenset(_YAML_CORE + name for name in ("str", "int", "float", "bool", "null", "seq", "map"))
#: Numbers are held to `ValidationLimits.yaml_number_chars`. An integer is the one scalar whose cost is not
#: linear in its text: a sexagesimal one (`1:1:1:...`) is built by repeated big-integer multiplication, so
#: a single node can cost minutes, and a decimal one is quadratic before Python 3.10.7 (no digit limit). A
#: float is cut short by an overflow anyway but is held to the same length; no Seed field needs more than a
#: few digits. The other constructors (`!!timestamp`, `!!binary`, `!!set`, `!!omap`) are linear, and refused by tag.
_NUMBER_TAGS = frozenset(_YAML_CORE + name for name in ("int", "float"))


class YamlBudgetSpent(Exception):
    """The YAML work of one validation (or one whole audit) passed its aggregate budget.

    Deliberately not a ValueError or a YAMLError: those are one file's problem, this one ends the
    validation. `load_zone` turns it into one bounded error and `run_audit_report` stops there.
    """


class YamlMeter:
    """The YAML one validation (or one audit) has parsed so far: documents, bytes and nodes.

    One meter is shared by every file of the run, so a pack of thousands of small documents is bounded
    by what it costs in all, not only by what each document costs.
    """

    def __init__(self, limits: ValidationLimits):
        self.limits = limits
        self.docs = self.bytes = self.nodes = 0

    def begin(self, text: str) -> None:
        """One more document is about to be parsed."""
        self.docs += 1
        self.bytes += len(text.encode("utf-8", "replace"))
        if self.docs > self.limits.yaml_total_docs:
            raise YamlBudgetSpent(f"the YAML work of this validation passed its budget: more than "
                                  f"{self.limits.yaml_total_docs} documents are being parsed")
        if self.bytes > self.limits.yaml_total_bytes:
            raise YamlBudgetSpent(f"the YAML work of this validation passed its budget: more than "
                                  f"{self.limits.yaml_total_bytes} bytes of YAML are being parsed")

    def node(self) -> None:
        self.nodes += 1
        if self.nodes > self.limits.yaml_total_nodes:
            raise YamlBudgetSpent(f"the YAML work of this validation passed its budget: more than "
                                  f"{self.limits.yaml_total_nodes} nodes are being parsed")


class _GuardedLoader(_UniqueKeyLoader):
    """SafeLoader with the duplicate-key check plus node, depth, alias and tag guards."""

    def __init__(self, stream, limits, meter=None):
        super().__init__(stream)
        self._limits = limits
        self._meter = meter
        self._depth = 0
        self._nodes = 0

    def construct_object(self, node, deep=False):
        if (node.tag in _NUMBER_TAGS and isinstance(node, yaml.ScalarNode)
                and len(node.value) > self._limits.yaml_number_chars):
            raise yaml.constructor.ConstructorError(
                None, None, f"a number is longer than {self._limits.yaml_number_chars} characters", node.start_mark)
        return super().construct_object(node, deep=deep)

    def compose_node(self, parent, index):
        if self.check_event(yaml.AliasEvent):
            event = self.peek_event()
            raise yaml.composer.ComposerError(None, None, "YAML aliases (*name) are not accepted here",
                                             event.start_mark)
        event = self.peek_event()
        if getattr(event, "anchor", None):
            raise yaml.composer.ComposerError(None, None, "YAML anchors (&name) are not accepted here",
                                             event.start_mark)
        tag = getattr(event, "tag", None)           # only an explicit tag is on the event; `!` is the non-specific one
        if tag is not None and tag != "!" and tag not in _ALLOWED_EXPLICIT_TAGS:
            raise yaml.composer.ComposerError(
                None, None, f"YAML tag {_short_repr(tag)} is not accepted here (explicit tags allowed: "
                            "!!str !!int !!float !!bool !!null !!seq !!map)", event.start_mark)
        self._depth += 1
        try:
            if self._depth > self._limits.yaml_depth:
                raise yaml.composer.ComposerError(
                    None, None, f"YAML nesting is deeper than {self._limits.yaml_depth} levels",
                    event.start_mark)
            node = super().compose_node(parent, index)
        finally:
            self._depth -= 1
        self._nodes += 1
        if self._nodes > self._limits.yaml_nodes:
            raise yaml.composer.ComposerError(
                None, None, f"YAML document has more than {self._limits.yaml_nodes} nodes",
                getattr(node, "start_mark", None))
        if self._meter is not None:
            self._meter.node()
        return node


_BAD_SCALAR = "a string holds an invalid Unicode scalar (an unpaired surrogate escape)"


def _invalid_scalar(value) -> str | None:
    """Why `value` holds a string that cannot be written back as UTF-8 (None when it is clean).

    YAML `\\uD800` escapes decode to lone surrogates; every later encode() would raise, so they
    are refused here, at the file that carries them. Iterative, and shared structures are visited
    once.
    """
    stack, seen = [value], set()
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            try:
                item.encode("utf-8")
            except UnicodeEncodeError:
                return _BAD_SCALAR
        elif isinstance(item, dict):
            if id(item) in seen:
                continue
            seen.add(id(item))
            stack.extend(item.keys())
            stack.extend(item.values())
        elif isinstance(item, (list, tuple, set, frozenset)):
            if id(item) in seen:
                continue
            seen.add(id(item))
            stack.extend(item)
    return None


def load_yaml(text: str, limits: "ValidationLimits | None" = None, meter: "YamlMeter | None" = None):
    """Parse one YAML document. Duplicate keys are always refused.

    With `limits`, the document is additionally bounded before it can cost anything: anchors and
    aliases, nesting depth, node count and invalid Unicode scalars are all refused. With a `meter`
    the work is also charged to the run it belongs to (YamlBudgetSpent when that budget is spent).
    The command line interface passes neither, so its behaviour is unchanged.
    """
    if meter is not None:
        meter.begin(text)
    loader = _UniqueKeyLoader(text)
    if limits is not None:
        loader = _GuardedLoader(text, limits, meter)
    try:
        data = loader.get_single_data()
    except yaml.YAMLError:
        raise
    except RecursionError as e:  # deeply nested input is this file's problem, not the caller's
        raise yaml.YAMLError(f"nesting is too deep ({_short(e)})") from None
    except (ValueError, TypeError, ArithmeticError) as e:
        raise yaml.YAMLError(str(e)) from e
    except (LookupError, AttributeError) as e:
        # PyYAML's scalar constructors assume their input matches the tag: `!!int ''` raises
        # IndexError, `!!bool hi` KeyError, `!!timestamp abc` AttributeError. A malformed value is
        # this file's problem, whichever exception PyYAML happens to raise for it.
        raise yaml.YAMLError(f"a scalar does not match its YAML tag ({type(e).__name__}: {_short(e)})") from None
    finally:
        loader.dispose()
    if limits is not None:
        problem = _invalid_scalar(data)
        if problem is not None:
            raise yaml.YAMLError(problem)
    return data


def _short(e: Exception) -> str:
    return " ".join(str(e).split())[:140]


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def safe_file(path: Path, root: Path) -> bool:
    """Regular, non-symlink file whose resolved path stays inside `root`."""
    return path.is_file() and not path.is_symlink() and _inside(path, root)


def read_text(path: Path, where: str, errors: list[str]) -> str | None:
    try:
        return path.read_text(encoding="utf-8-sig").replace("\r\n", "\n")
    except UnicodeDecodeError:
        errors.append(f"{where}: is not valid UTF-8")
    except OSError as e:
        errors.append(f"{where}: cannot be read ({e.strerror or e})")
    return None


# --------------------------------------------------------------------------- strict type helpers

def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return float(v) if math.isfinite(v) else None
    except (OverflowError, ValueError):     # an integer too large for a float is not a number
        return None


def _text(v) -> bool:
    return isinstance(v, str) and bool(v.strip())


def _text_list(v, allow_empty: bool = False) -> bool:
    return isinstance(v, list) and (allow_empty or bool(v)) and all(_text(x) for x in v)


def _name_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and NAME_RE.fullmatch(x) for x in v)


def _unknown(d: dict, allowed: set[str], where: str, errors: list[str]) -> None:
    """One error naming the unknown keys of a mapping (at most MAX_LISTED_ITEMS of them, then a count).

    The keys are YAML data: they are rendered with `_short_repr` and only up to the cap, never with
    `str()` over all of them (an integer key with thousands of digits does not survive `str()`).
    """
    shown, more = [], 0
    for k in d:
        if k in allowed:
            continue
        if len(shown) < MAX_LISTED_ITEMS:
            shown.append(_short_repr(k))
        else:
            more += 1
    if shown:
        shown.sort()
        tail = f", … and {more} more" if more else ""
        errors.append(_bounded(f"{where}: unknown keys [{', '.join(shown)}{tail}]"))


# --------------------------------------------------------------------------- data model

@dataclass
class Phase:
    id: str
    name: str
    minutes: int
    temp_range: tuple[float, float]
    note: str = ""


@dataclass
class Npc:
    path: Path
    id: str
    name: str
    role: str
    aliases: list[str]
    requires_flags: list[str] | None   # None = no appears_when
    persona: dict

    @property
    def knows(self) -> list[str]:
        return list(self.persona["knowledge_scope"]["knows"])

    @property
    def does_not_know(self) -> list[str]:
        return list(self.persona["knowledge_scope"]["does_not_know"])


@dataclass
class Quest:
    path: Path
    meta: dict
    body: str
    flags: list[str]        # declared in this quest (flag_rules keys + body assignments)
    rules: dict[str, dict]


@dataclass
class Zone:
    path: Path
    root: Path
    world: dict
    readme_meta: dict
    readme_body: str
    env: dict
    npcs: list[Npc]
    quests: list[Quest]
    errors: list[str] = field(default_factory=list)
    #: validation ended early because the aggregate YAML budget was spent (see YamlBudgetSpent)
    stopped: bool = False

    @property
    def error_total(self) -> int:
        """How many errors were found; `errors` holds at most that many (bounded diagnostics keep fewer)."""
        return _nerr(self.errors)

    @property
    def name(self) -> str:
        return str(self.readme_meta.get("name") or self.env.get("zone_name") or self.path.name)

    @property
    def world_name(self) -> str:
        return str(self.world.get("display_name") or self.world.get("world_id") or "Seed World")

    @property
    def magic_system(self) -> str:
        return self.world["ruleset"]["magic_system"] if not self.errors else "none"


# --------------------------------------------------------------------------- trust boundary

def check_chain(zone: Path, boundary: Path) -> None:
    """Zone must sit inside the trusted boundary with no symlinked directory in between."""
    if zone != boundary and boundary not in zone.parents:
        raise SystemExit(f"zone {zone} is outside the trusted pack root {boundary} (use --pack-root)")
    cur = boundary
    for part in zone.relative_to(boundary).parts:
        cur = cur / part
        if cur.is_symlink():
            raise SystemExit(f"zone path contains a symlinked directory below the pack root: {cur}")


def find_manifest(zone: Path, boundary: Path) -> Path | None:
    for d in [zone, *zone.parents]:
        if d != boundary and boundary not in d.parents:
            return None
        if os.path.lexists(d / "world-pack.yaml"):
            return d
    return None


# --------------------------------------------------------------------------- parsers (strict)

def parse_frontmatter(text: str, where: str, errors: list[str],
                      limits: ValidationLimits | None = None,
                      meter: YamlMeter | None = None) -> tuple[dict | None, str]:
    """(meta, body). meta is None when there is no frontmatter; errors are appended for bad ones."""
    if not text.startswith("---"):
        return None, text
    m = FRONT_RE.match(text)
    if not m:
        errors.append(f"{where}: frontmatter is not terminated")
        return {}, text
    raw = m.group(1) or ""
    try:
        meta = load_yaml(raw, limits, meter) if raw.strip() else {}
    except yaml.YAMLError as e:
        errors.append(f"{where}: frontmatter does not parse ({_short(e)})")
        return {}, text[m.end():]
    if not isinstance(meta, dict):
        errors.append(f"{where}: frontmatter must be a mapping")
        return {}, text[m.end():]
    return meta, text[m.end():]


def parse_manifest(path: Path, errors: list[str], limits: ValidationLimits | None = None,
                   meter: YamlMeter | None = None) -> dict:
    where = "world-pack.yaml"
    text = read_text(path, where, errors)
    if text is None:
        return {}
    try:
        data = load_yaml(text, limits, meter)
    except yaml.YAMLError as e:
        errors.append(f"{where}: does not parse ({_short(e)})")
        return {}
    if not isinstance(data, dict):
        errors.append(f"{where}: must be a mapping")
        return {}
    check_fields(data, MANIFEST_SPEC, where, errors)
    if not (isinstance(data.get("ruleset"), dict) and "magic_system" in data["ruleset"]):
        errors.append(f"{where}: ruleset.magic_system is required ({' / '.join(MAGIC_SYSTEMS)})")
    return data


def parse_phases(items, where: str, errors: list[str]) -> list[Phase]:
    if not isinstance(items, list) or not items:
        errors.append(f"{where}: phases must be a non-empty list")
        return []
    out, seen = [], set()
    for i, x in enumerate(items):
        w = f"{where}[{i}]"
        if not isinstance(x, dict):
            errors.append(f"{w}: must be a mapping")
            continue
        _unknown(x, {"id", "name", "duration_min", "temp_c_range", "note"}, w, errors)
        pid, mins, tr = x.get("id"), x.get("duration_min"), x.get("temp_c_range")
        if not (isinstance(pid, str) and NAME_RE.fullmatch(pid)) or pid in seen:
            errors.append(f"{w}: id must be a unique name")
            continue
        if isinstance(mins, bool) or not isinstance(mins, int) or mins < 1:
            errors.append(f"{w}: duration_min must be a positive integer")
            continue
        if not (isinstance(tr, list) and len(tr) == 2 and all(_num(t) is not None for t in tr)):
            errors.append(f"{w}: temp_c_range must be [start, end] numbers")
            continue
        if ("name" in x and not _text(x["name"])) or ("note" in x and not isinstance(x["note"], str)):
            errors.append(f"{w}: name/note must be text")
            continue
        seen.add(pid)
        out.append(Phase(pid, x.get("name", pid), mins, (float(tr[0]), float(tr[1])), x.get("note", "")))
    return out


def parse_environment(path: Path, errors: list[str], limits: ValidationLimits | None = None,
                      meter: YamlMeter | None = None
                      ) -> tuple[dict, list[Phase], list[tuple[str, list[Phase]]]]:
    where = "environment.yaml"
    text = read_text(path, where, errors)
    if text is None:
        return {}, [], []
    try:
        env = load_yaml(text, limits, meter)
    except yaml.YAMLError as e:
        errors.append(f"{where}: does not parse ({_short(e)})")
        return {}, [], []
    if not isinstance(env, dict):
        errors.append(f"{where}: must be a mapping")
        return {}, [], []
    check_fields(env, ENV_SPEC, where, errors)
    for block, key in ENV_REQUIRED:
        if not (isinstance(env.get(block), dict) and key in env[block]):
            errors.append(f"{where}: {block}.{key} is required")
    temp = env.get("atmosphere", {}).get("temperature_c") if isinstance(env.get("atmosphere"), dict) else None
    primary: list[Phase] = []
    extra: list[tuple[str, list[Phase]]] = []
    if "cycles" in env:
        cycles = env["cycles"]
        if not isinstance(cycles, list) or not cycles:
            errors.append(f"{where}: cycles must be a non-empty list")
        else:
            ids, phase_ids = set(), set()
            for i, c in enumerate(cycles):
                w = f"{where}: cycles[{i}]"
                if not isinstance(c, dict) or not (isinstance(c.get("id"), str) and NAME_RE.fullmatch(c["id"])) or c["id"] in ids:
                    errors.append(f"{w} must be a mapping with a unique id")
                    continue
                check_fields(c, {"id": _txt, "phases": lambda v: True}, w, errors)
                ids.add(c["id"])
                ph = parse_phases(c.get("phases"), f"{w}.phases", errors)
                dup = sorted({p.id for p in ph} & phase_ids)
                if dup:
                    errors.append(f"{w}: phase ids {_list_text(dup)} are already used by another cycle (ids are zone-wide)")
                phase_ids |= {p.id for p in ph}
                if primary:
                    extra.append((c["id"], ph))
                else:
                    primary = ph
    elif _is_num(temp):
        day, night = temp + 3.0, temp - 5.0
        ranges = {"morning": (night, day), "afternoon": (day, day), "evening": (day, night), "night": (night, night)}
        primary = [Phase(pid, nm, mins, ranges[pid]) for pid, nm, mins in DEFAULT_PHASES]
    return env, primary, extra


def parse_npc(path: Path, errors: list[str], limits: ValidationLimits | None = None,
              meter: YamlMeter | None = None) -> Npc | None:
    where = f"npcs/{path.name}"
    before = _nerr(errors)
    text = read_text(path, where, errors)
    if text is None:
        return None
    if text.startswith("---"):
        errors.append(f"{where}: NPC cards take no frontmatter; put everything in the single ```yaml block")
    # Only "exactly two fence lines" is acceptable, so counting stops at three; the block pattern
    # is only worth running once the fences can possibly add up (each of its starts is a fence).
    fences = list(islice(FENCE_LINE_RE.finditer(text), 3))
    blocks = YAML_BLOCK_RE.findall(text) if len(fences) == 2 else []
    if len(blocks) != 1 or len(fences) != 2:
        errors.append(f"{where}: must contain exactly one ```yaml block and no other code fences")
        return None
    try:
        card = load_yaml(blocks[0], limits, meter)
    except yaml.YAMLError as e:
        errors.append(f"{where}: yaml does not parse ({_short(e)})")
        return None
    if not isinstance(card, dict):
        errors.append(f"{where}: yaml block must be a mapping")
        return None
    check_fields(card, NPC_SPEC, where, errors)
    for k in ("npc_id", "name"):
        if k not in card:
            errors.append(f"{where}: {k} is required")
    requires = None
    if "appears_when" in card:
        aw = card["appears_when"]
        if not isinstance(aw, dict) or set(aw) - {"requires_flags"} or not _name_list(aw.get("requires_flags", [])):
            errors.append(f"{where}: appears_when must be {{requires_flags: [flag names]}}")
        else:
            requires = list(aw.get("requires_flags", []))
    persona = card.get("persona")
    if not isinstance(persona, dict):
        errors.append(f"{where}: persona must be a mapping")
        return None
    check_fields(persona, PERSONA_SPEC, f"{where}.persona", errors)
    if "speech_style" not in persona:
        errors.append(f"{where}: persona.speech_style is required")
    ks = persona.get("knowledge_scope")
    if not (isinstance(ks, dict) and not set(ks) - {"knows", "does_not_know"}
            and _text_list(ks.get("knows")) and _text_list(ks.get("does_not_know"))):
        errors.append(f"{where}: persona.knowledge_scope must have non-empty knows and does_not_know lists")
    routine = persona.get("daily_routine")
    if not (isinstance(routine, dict) and routine and all(isinstance(k, str) and _text(v) for k, v in routine.items())):
        errors.append(f"{where}: persona.daily_routine must map phase ids to text")
    if _nerr(errors) > before:
        return None
    return Npc(path, card["npc_id"], card["name"].strip(), card.get("role", "").strip(),
               [a.strip() for a in card.get("aliases", [])], requires, persona)


def validate_rule(name: str, rule, where: str, errors: list[str]) -> dict | None:
    if not (isinstance(name, str) and NAME_RE.fullmatch(name)):
        errors.append(f"{where}: invalid flag name {_short_repr(name)}")
        return None
    if not isinstance(rule, dict):
        errors.append(f"{where}.{name}: must be a mapping (write {{}} for an unconditional rule)")
        return None
    before = _nerr(errors)
    _unknown(rule, RULE_KEYS, f"{where}.{name}", errors)
    for k in ("requires_flags", "excludes_flags", "phases", "npc_present"):
        if k in rule and not _name_list(rule[k]):
            errors.append(f"{where}.{name}.{k}: must be a list of names")
    if "trigger" in rule and not _text(rule["trigger"]):
        errors.append(f"{where}.{name}.trigger: must be text")
    return rule if _nerr(errors) == before else None


def parse_quest(path: Path, errors: list[str], limits: ValidationLimits | None = None,
                meter: YamlMeter | None = None) -> Quest | None:
    where = f"quests/{path.name}"
    before = _nerr(errors)
    text = read_text(path, where, errors)
    if text is None:
        return None
    meta, body = parse_frontmatter(text, where, errors, limits, meter)
    if meta is None:
        errors.append(f"{where}: quests need frontmatter (templates/quest.md)")
        return None
    check_fields(meta, QUEST_SPEC, where, errors)
    rules: dict[str, dict] = {}
    if "flag_rules" in meta:
        fr = meta["flag_rules"]
        if not isinstance(fr, dict):
            errors.append(f"{where}: flag_rules must be a mapping of flag name -> rule")
        else:
            for name, rule in fr.items():
                r = validate_rule(name, rule, f"{where} flag_rules", errors)
                if r is not None:
                    rules[name] = r
    if _nerr(errors) > before:
        return None
    flags = list(dict.fromkeys(list(rules) + FLAG_SET_RE.findall(body)))
    return Quest(path, meta, body, flags, rules)


def _files(folder: Path, root: Path, errors: list[str]) -> list[Path]:
    if not os.path.lexists(folder):
        return []
    try:
        bad = folder.is_symlink() or not folder.is_dir() or not _inside(folder, root)
    except OSError as e:
        errors.append(f"{folder.name}/: cannot be inspected ({e.strerror or e})")
        return []
    if bad:
        errors.append(f"{folder.name}/: must be a real directory inside the pack root")
        return []
    out = []
    try:
        entries = sorted(folder.iterdir())
    except OSError as e:
        errors.append(f"{folder.name}/: cannot be listed ({e.strerror or e})")
        return []
    for p in entries:
        if p.suffix != ".md":
            continue
        try:
            ok = safe_file(p, root)
        except OSError as e:
            errors.append(f"{folder.name}/{p.name}: cannot be inspected ({e.strerror or e})")
            continue
        if not ok:
            errors.append(f"{folder.name}/{p.name}: must be a regular file inside the pack root (symlinks are refused)")
            continue
        out.append(p)
    return out


class ValidationSession:
    """What the zones of one audit share: the YAML meter and the manifests that are already parsed.

    Every zone looks for its nearest world-pack.yaml, and in a pack that is usually the same file for
    all of them. It is parsed once; each zone gets the same parsed data and a replay of the same errors
    (so each zone still reports the manifest's problems, they are just not recomputed 500 times).
    """

    def __init__(self, limits: ValidationLimits | None = None):
        self.limits = limits
        self.meter = YamlMeter(limits) if limits is not None else None
        self.parsed_manifests = 0
        self._manifests: dict[str, tuple[dict, list[str], int]] = {}

    def manifest(self, path: Path, errors: list[str]) -> dict:
        """The parsed manifest at `path`; its errors are added to `errors` exactly as parsing it would."""
        key = str(path)
        cached = self._manifests.get(key)
        if cached is None:
            own: list[str] = Diagnostics(self.limits) if self.limits is not None else []
            with _file_scope(own, "world-pack.yaml"):
                data = parse_manifest(path, own, self.limits, self.meter)
            self.parsed_manifests += 1
            cached = self._manifests[key] = (data, list(own), _nerr(own))
        data, messages, total = cached
        if isinstance(errors, Diagnostics):
            errors.replay(messages, total)
        else:
            errors.extend(messages)
        return data


def load_zone(path: Path, boundary: Path | None = None,
              limits: ValidationLimits | None = None,
              session: ValidationSession | None = None) -> Zone:
    """Load and fully validate a zone. `boundary` is the trusted pack root (default: cwd).
    Zone.errors is empty only if everything matches the Seed formats.
    `limits` is optional (the command line passes none): see ValidationLimits. `session` is what an
    audit shares between its zones (see ValidationSession); a single zone gets a session of its own."""
    raw_root = Path(boundary if boundary is not None else os.getcwd())
    given = raw_root if raw_root.is_absolute() else Path(os.getcwd()) / raw_root   # no '..' collapsing yet
    boundary = Path(os.path.realpath(given))                                         # resolve in filesystem order
    raw_zone = Path(path) if Path(path).is_absolute() else Path(os.getcwd()) / Path(path)
    for prefix in (given, boundary):  # textual prefix (given or canonical spelling): rebase onto the real root
        if raw_zone.parts[:len(prefix.parts)] == prefix.parts:
            suffix = raw_zone.parts[len(prefix.parts):]
            if ".." in suffix:
                raise SystemExit(f"zone path must not use '..' below the pack root: {path}")
            path = boundary.joinpath(*suffix)
            break
    else:
        raise SystemExit(f"zone {raw_zone} is outside the trusted pack root {given} (use --pack-root)")
    if not path.is_dir():
        raise SystemExit(f"zone directory not found: {path}")
    check_chain(path, boundary)
    session = session if session is not None else ValidationSession(limits)
    meter = session.meter
    errors: list[str] = Diagnostics(limits) if limits is not None else []
    mdir = find_manifest(path, boundary)
    if mdir is not None and os.path.islink(mdir / "world-pack.yaml"):
        errors.append("world-pack.yaml: symlinks are refused")
    root = mdir or path
    world: dict = {}
    readme_meta, readme_body = {}, ""
    env, primary, extra = {}, [], []
    npcs: list[Npc] = []
    quests: list[Quest] = []
    stopped = False
    try:
        if mdir is None:
            errors.append("world-pack.yaml: not found between the zone and the pack root")
        elif not safe_file(mdir / "world-pack.yaml", mdir):
            errors.append("world-pack.yaml: must be a regular file")
        else:
            world = session.manifest(mdir / "world-pack.yaml", errors)
        if os.path.lexists(path / "README.md"):
            if safe_file(path / "README.md", root):
                with _file_scope(errors, "README.md"):
                    text = read_text(path / "README.md", "README.md", errors)
                    if text is not None:
                        m, readme_body = parse_frontmatter(text, "README.md", errors, limits, meter)
                        readme_meta = m or {}
                        check_fields(readme_meta, ZONE_README_SPEC, "README.md", errors)
            else:
                errors.append("README.md: must be a regular file inside the pack root (symlinks are refused)")
        if not safe_file(path / "environment.yaml", root):
            errors.append("environment.yaml: missing, or not a regular file inside the pack root")
        else:
            with _file_scope(errors, "environment.yaml"):
                env, primary, extra = parse_environment(path / "environment.yaml", errors, limits, meter)
        with _file_scope(errors, "npcs/"):
            npc_files = _files(path / "npcs", root, errors)
        for p in npc_files:
            with _file_scope(errors, f"npcs/{p.name}"):
                if (n := parse_npc(p, errors, limits, meter)):
                    npcs.append(n)
        with _file_scope(errors, "quests/"):
            quest_files = _files(path / "quests", root, errors)
        for p in quest_files:
            with _file_scope(errors, f"quests/{p.name}"):
                if (q := parse_quest(p, errors, limits, meter)):
                    quests.append(q)
    except YamlBudgetSpent as spent:
        # The YAML of this validation (or of the whole audit it belongs to) is more than the budget
        # allows: what is left is not parsed and the cross-file analysis, which would be running on
        # half a zone, is skipped. One bounded error says so.
        stopped = True
        errors.append(str(spent))
    zone = Zone(path, root, world, readme_meta, readme_body, env, npcs, quests, errors, stopped)
    zone._primary, zone._extra = primary, extra  # type: ignore[attr-defined]
    if not stopped:
        cross_validate(zone, limits)
    return zone


class _AnalysisStop(Exception):
    """A budget of the cross-file analysis is spent; the message is the one error that says so."""


def _diagnostic_sink(errors: list[str], limits: ValidationLimits | None):
    """`errors.append`; with limits, the same call, but the analysis stops at `max_diagnostics`.

    Diagnostics are bounded while they are generated: a zone that could produce millions of
    "mutually exclusive" lines never gets to build them.
    """
    if limits is None:
        return errors.append
    room, used = limits.max_diagnostics, 0

    def add(message: str) -> None:
        nonlocal used
        if used >= room:
            raise _AnalysisStop(f"more than {room} cross-file problems were found: the rest are not listed "
                                "(the analysis stops there so that one validation stays bounded)")
        used += 1
        errors.append(message)

    return add


def _loop_text(loop: list[str], limits: ValidationLimits | None) -> str:
    """A prerequisite loop as text; with limits a long one keeps both ends so a message stays short."""
    if limits is None or len(loop) <= 12:
        return " → ".join(loop)
    return " → ".join(loop[:6]) + f" → … ({len(loop) - 11} more) … → " + " → ".join(loop[-5:])


def cross_validate(zone: Zone, limits: ValidationLimits | None = None) -> None:
    """References between files: identities, flags, phases, NPC requirements, routines.

    The prerequisite analysis is iterative (a long chain of flags is a loop, not a recursion depth)
    and works on bit sets, so its cost follows the size of the dependency graph. With `limits` it
    is also bounded: see ValidationLimits. Without them (the command line) nothing is capped.
    """
    errors = zone.errors
    try:
        _cross_validate(zone, limits, _diagnostic_sink(errors, limits))
    except _AnalysisStop as stop:
        errors.append(str(stop))


def _cross_validate(zone: Zone, limits: ValidationLimits | None, add) -> None:
    keys: dict[str, str] = {}
    for n in zone.npcs:
        for k in {n.id, n.name, *n.aliases}:
            if k in keys and keys[k] != n.path.name:
                add(f"identity {_short_repr(k)} is used by both {keys[k]} and {n.path.name}")
            keys.setdefault(k, n.path.name)
    phases = {p.id for p in zone._primary} | {p.id for _, ph in zone._extra for p in ph}  # type: ignore[attr-defined]
    declared: set[str] = set()
    rules: dict[str, dict] = {}
    owner: dict[str, str] = {}
    for q in zone.quests:
        declared.update(q.flags)
        for f, r in q.rules.items():
            if f in owner:
                add(f"flag_rules.{f}: defined in both {owner[f]} and {q.path.name}")
            owner.setdefault(f, q.path.name)
            rules.setdefault(f, r)
    npc_req = {n.id: list(n.requires_flags or []) for n in zone.npcs}
    if limits is not None:
        # Everything the analysis would build is sized first, from lengths alone: the flags, the
        # edges (flag rules and NPC appears_when lists), and the dependency graph once `npc_present`
        # is expanded into the NPCs' own requirements (a rule naming many NPCs multiplies).
        edges = sum(len(r.get("requires_flags", [])) + len(r.get("excludes_flags", []))
                    + len(r.get("npc_present", [])) + len(r.get("phases", []))
                    for r in rules.values())
        edges += sum(len(n.requires_flags or ()) for n in zone.npcs)
        expanded = sum(len(r.get("requires_flags", []))
                       + sum(len(npc_req.get(i, ())) for i in r.get("npc_present", []))
                       for r in rules.values())
        if len(declared) > limits.max_flags:
            add(f"this zone declares {len(declared)} world flags; more than {limits.max_flags} "
                "is refused for one validation (the reference analysis is bounded)")
        if edges > limits.max_edges:
            add(f"this zone declares {edges} flag-rule and appears_when edges; more than {limits.max_edges} "
                "is refused for one validation (the reference analysis is bounded)")
        if expanded > limits.max_dependency_edges:
            add(f"this zone's flag rules expand to {expanded} dependency edges once npc_present is replaced "
                f"by the NPCs' appears_when requirements; more than {limits.max_dependency_edges} "
                "is refused for one validation (the reference analysis is bounded)")
        if (len(declared) > limits.max_flags or edges > limits.max_edges
                or expanded > limits.max_dependency_edges):
            return
    npc_ids = {n.id for n in zone.npcs}
    for name, r in rules.items():
        for k in ("requires_flags", "excludes_flags"):
            for f in r.get(k, []):
                if f not in declared:
                    add(f"flag_rules.{name}.{k}: {_short_repr(f)} is not declared in this zone")
                if f == name:
                    add(f"flag_rules.{name}.{k}: refers to itself")
        if set(r.get("requires_flags", [])) & set(r.get("excludes_flags", [])):
            add(f"flag_rules.{name}: a flag cannot be both required and excluded")
        for p in r.get("phases", []):
            if p not in phases:
                add(f"flag_rules.{name}.phases: {_short_repr(p)} is not a phase of this zone")
        for i in r.get("npc_present", []):
            if i not in npc_ids:
                add(f"flag_rules.{name}.npc_present: {_short_repr(i)} is not an NPC of this zone")
    env_zone = zone.env.get("zone_id") if isinstance(zone.env, dict) else None
    declared_elsewhere = "zone_id" in zone.readme_meta or any("zone_id" in q.meta for q in zone.quests)
    if declared_elsewhere and not isinstance(env_zone, str):
        add("environment.yaml: zone_id is required when README.md or a quest declares a zone_id")
    if isinstance(env_zone, str):
        if "zone_id" in zone.readme_meta and zone.readme_meta["zone_id"] != env_zone:
            add(f"README.md: zone_id {_short_repr(zone.readme_meta['zone_id'])} does not match environment.yaml {_short_repr(env_zone)}")
        for q in zone.quests:
            if "zone_id" in q.meta and q.meta["zone_id"] != env_zone:
                add(f"quests/{q.path.name}: zone_id {_short_repr(q.meta['zone_id'])} does not match environment.yaml {_short_repr(env_zone)}")
    _analyse_prerequisites(zone, rules, npc_req, limits, add)
    for n in zone.npcs:
        for f in n.requires_flags or []:
            if f not in declared:
                add(f"npcs/{n.path.name}: appears_when flag {_short_repr(f)} is not declared in this zone")
        unknown = sorted(set(n.persona["daily_routine"]) - phases)
        if unknown:
            add(f"npcs/{n.path.name}: daily_routine keys {_list_text(unknown)} are not phases of this zone")
    if not zone.quests:
        return
    for q in zone.quests:
        if not q.flags:
            add(f"quests/{q.path.name}: declares no world flags")


def _analyse_prerequisites(zone: Zone, rules: dict[str, dict], npc_req: dict[str, list[str]],
                           limits: ValidationLimits | None, add) -> None:
    """Circular prerequisites, then mutually exclusive prerequisites (flag rules and NPCs).

    Every flag name gets a bit, in name order. A flag's transitive prerequisites are one integer
    (`closure`), computed once per flag in post-order from its direct ones, so a zone of N flags
    costs one big-integer union per edge instead of building N sets of up to N names. Exclusion pairs are
    stored once per flag as a mask and are never sorted per rule: walking the set bits in
    ascending order lists the pairs in name order, which is the order the old per-rule scan of
    the sorted pairs produced.
    """
    deps = {f: set(r.get("requires_flags", [])) | {x for i in r.get("npc_present", []) for x in npc_req.get(i, [])}
            for f, r in rules.items()}
    exclusions = [(a, b) for a, r in rules.items() for b in r.get("excludes_flags", []) if a != b]
    universe = set(deps)
    for members in deps.values():
        universe |= members
    for a, b in exclusions:
        universe.update((a, b))
    for n in zone.npcs:
        universe.update(n.requires_flags or ())
    names = sorted(universe)
    index = {name: i for i, name in enumerate(names)}
    steps = 0

    def charge(amount: int = 1) -> None:
        nonlocal steps
        steps += amount
        if limits is not None and steps > limits.max_graph_steps:
            raise _AnalysisStop(f"the flag-prerequisite analysis needs more than {limits.max_graph_steps} steps: "
                                "this zone's flag graph is too large to analyse in one validation")

    state: dict[str, int] = {}          # 1 = on the current path, 2 = finished
    closure: dict[str, int] = {}        # flag -> bit set of everything it transitively requires
    cycle_found = False
    for root in sorted(deps):
        if state.get(root) == 2:
            continue
        state[root] = 1
        path = [root]
        charge(len(deps[root]) + 1)
        frames = [iter(sorted(deps[root]))]
        while path:
            advanced = False
            for d in frames[-1]:
                seen = state.get(d)
                if seen == 2:
                    continue
                if seen == 1:
                    cycle_found = True
                    add("circular flag prerequisites (via requires_flags / appears_when of npc_present): "
                        + _loop_text(path[path.index(d):] + [d], limits))
                    continue
                state[d] = 1
                path.append(d)
                below = deps.get(d, ())
                charge(len(below) + 1)
                frames.append(iter(sorted(below)))
                advanced = True
                break
            if advanced:
                continue
            f = path.pop()               # every prerequisite of f is finished (when there is no cycle)
            frames.pop()
            mask = 0
            for d in deps.get(f, ()):
                mask |= (1 << index[d]) | closure.get(d, 0)
            closure[f] = mask
            state[f] = 2
    if cycle_found:
        return
    partners: dict[int, int] = {}       # flag bit index -> bit set of the flags it excludes (and vice versa)
    for a, b in exclusions:
        ia, ib = index[a], index[b]
        partners[ia] = partners.get(ia, 0) | (1 << ib)
        partners[ib] = partners.get(ib, 0) | (1 << ia)
    charge(len(exclusions) + 1)
    if not partners:
        return
    with_partner = 0
    for i in partners:
        with_partner |= 1 << i

    def clashes(need: int):
        """(a, b) with a before b by name: mutually exclusive flags that are both in `need`."""
        candidates = need & with_partner
        while candidates:
            low = candidates & -candidates
            candidates ^= low
            first = low.bit_length() - 1
            charge(1)
            hits = partners[first] & need & ~((low << 1) - 1)        # only the partners after `first`
            while hits:
                high = hits & -hits
                hits ^= high
                charge(1)
                yield names[first], names[high.bit_length() - 1]

    for f in sorted(rules):
        charge(1)
        need = closure.get(f, 0) | (1 << index[f])
        for a, b in clashes(need):
            add(f"flag_rules.{f}: prerequisites include mutually exclusive flags {a!r} and {b!r} "
                "(it can never unlock)")
    for n in zone.npcs:
        required = n.requires_flags or []
        charge(len(required) + 1)
        need = 0
        for f in required:
            need |= (1 << index[f]) | closure.get(f, 0)
        for a, b in clashes(need):
            add(f"npcs/{n.path.name}: appears_when needs mutually exclusive flags {a!r} and {b!r} "
                "(the NPC can never appear)")


def find_zone_dirs(root: Path, errors: list[str] | None = None, max_zones: int | None = None) -> list[Path]:
    """Directories (below ROOT, excluding .git/ and templates/) that hold an environment.yaml.
    Directories that cannot be read are reported in `errors` instead of being skipped silently.
    `max_zones` stops the walk at that many zones and reports the truncation in `errors`."""
    root = root if Path(root).is_absolute() else Path(os.getcwd()) / root
    out = []

    def onerror(e: OSError) -> None:
        if errors is not None:
            errors.append(f"{e.filename}: cannot be read during discovery ({e.strerror or e})")

    for dirpath, dirnames, filenames in os.walk(root, onerror=onerror, followlinks=False):
        rel = Path(dirpath).relative_to(root).parts
        dirnames[:] = sorted(d for d in dirnames if not (not rel and d in (".git", "templates")) and d != ".git")
        if "environment.yaml" in filenames or os.path.lexists(Path(dirpath) / "environment.yaml"):
            out.append(Path(dirpath))
            if max_zones is not None and len(out) > max_zones:
                out = out[:max_zones]
                if errors is not None:
                    errors.append(f"more than {max_zones} zones below {Path(root).name or root}: "
                                  "the walk stopped at the cap")
                break
    return sorted(out)


# --------------------------------------------------------------------------- world state

def phase_at(phases: list[Phase], minute: int) -> tuple[Phase, int, int]:
    total = sum(p.minutes for p in phases)
    cycle, t = divmod(minute, total)
    for p in phases:
        if t < p.minutes:
            return p, t, cycle
        t -= p.minutes
    return phases[-1], 0, cycle  # pragma: no cover


def weather_for_slot(names: list[str], seed: int, slot: int) -> str:
    return random.Random(f"{seed}:{slot}").choice(names)  # path-independent: same slot -> same weather


class World:
    def __init__(self, zone: Zone, seed: int = 0, start_minute: int = 0):
        if zone.errors:
            raise ValueError("zone has validation errors; run --audit to see them")
        self.zone = zone
        self.seed = seed
        self.minute = start_minute
        self.flags: set[str] = set()
        self.phases: list[Phase] = zone._primary  # type: ignore[attr-defined]
        self.extra_cycles: list[tuple[str, list[Phase]]] = zone._extra  # type: ignore[attr-defined]
        self.cycle_source = "cycles" if "cycles" in zone.env else "default-24h"
        self.npcs = zone.npcs
        self.rules: dict[str, dict] = {}
        self.allowed_flags: set[str] = set()
        for q in zone.quests:
            self.rules.update(q.rules)
            self.allowed_flags.update(q.flags)
        self.exclusive = {frozenset((a, b)) for a, r in self.rules.items() for b in r.get("excludes_flags", [])}
        self.identity: dict[str, Npc] = {}
        for n in self.npcs:
            for k in (n.id, n.name, *n.aliases):
                self.identity[k] = n
        self.max_cast = max([3] + [len(r.get("npc_present", [])) for r in self.rules.values()])
        self.places = extract_places(zone.readme_body)
        self.last_reply = ""

    # clock
    def phase(self) -> tuple[Phase, int, int]:
        return phase_at(self.phases, self.minute)

    def active_phases(self) -> list[Phase]:
        return [self.phase()[0]] + [phase_at(ph, self.minute)[0] for _, ph in self.extra_cycles]

    def temperature(self) -> float:
        p, t, _ = self.phase()
        a, b = p.temp_range
        return round(a + (b - a) * (t / p.minutes), 1)

    def weather(self) -> str | None:
        names = self.zone.env["atmosphere"].get("weather_cycle")
        return weather_for_slot(names, self.seed, self.minute // WEATHER_SLOT_MIN) if names else None

    def advance(self, minutes: int) -> None:
        self.minute += max(0, int(minutes))

    def clock_text(self) -> str:
        p, t, cycle = self.phase()
        return f"第 {cycle + 1} 輪・{p.name}（{p.id}）第 {t} 分／共 {p.minutes} 分"

    def extra_cycle_state(self) -> dict:
        out = {}
        for cid, ph in self.extra_cycles:
            p, t, _ = phase_at(ph, self.minute)
            out[cid] = {"階段": p.id, "已進行_分": t, "時長_分": p.minutes, "說明": p.note or None}
        return out

    # gatekeeper
    def blocked_by_exclusivity(self, flag: str) -> bool:
        return any(flag in pair and (pair - {flag}) <= self.flags for pair in self.exclusive)

    def rule_ok(self, flag: str, cast: set[str] | None = None) -> bool:
        """`cast` = NPC ids actually on stage. None = eligibility preview (offering the flag)."""
        rule = self.rules.get(flag, {})
        if any(f not in self.flags for f in rule.get("requires_flags", [])):
            return False
        if any(f in self.flags for f in rule.get("excludes_flags", [])):
            return False
        phases = rule.get("phases", [])
        if phases and not ({p.id for p in self.active_phases()} & set(phases)):
            return False
        present = set(rule.get("npc_present", []))
        if present:
            if not present <= {n.id for n in speakable(self)}:
                return False
            if cast is not None and not present <= cast:
                return False
        return True

    def settable_flags(self) -> set[str]:
        return {f for f in self.allowed_flags - self.flags if not self.blocked_by_exclusivity(f) and self.rule_ok(f)}

    REASON_TEXT = {"established": "已成立", "one_per_turn": "每回合限一個", "undeclared": "未宣告",
                   "conditions": "條件不符", "cast": "需要的人物不在場"}

    def check_flags_detail(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[tuple[str, str]]]:
        """(accepted, [(exact proposed value, reason code)])."""
        accepted, rejected = [], []
        for flag in proposals:
            if flag in self.flags:
                rejected.append((flag, "established"))
            elif accepted:
                rejected.append((flag, "one_per_turn"))
            elif flag not in self.allowed_flags:
                rejected.append((flag, "undeclared"))
            elif self.blocked_by_exclusivity(flag) or not self.rule_ok(flag, None):
                rejected.append((flag, "conditions"))
            elif not self.rule_ok(flag, cast):
                rejected.append((flag, "cast"))
            else:
                accepted.append(flag)
        return accepted, rejected

    def check_flags(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[str]]:
        accepted, rejected = self.check_flags_detail(proposals, cast)
        return accepted, [f"{f}（{self.REASON_TEXT[r]}）" for f, r in rejected]

    def commit_flags(self, proposals: list[str], cast: set[str]) -> tuple[list[str], list[str]]:
        """Commit requires a concrete cast (NPC ids on stage this turn)."""
        accepted, rejected = self.check_flags(proposals, set(cast))
        self.flags.update(accepted)
        return accepted, rejected


# --------------------------------------------------------------------------- NPC logic

def routine_now(npc: Npc, phases: list[Phase]) -> str | None:
    routine = npc.persona["daily_routine"]
    for p in phases:
        if p.id in routine:
            return routine[p.id]
    return None


def npc_gates(npc: Npc, world: World) -> list[str]:
    missing = [f for f in npc.requires_flags or [] if f not in world.flags]
    return [f"appears_when 未滿足（缺 {', '.join(missing)}）"] if missing else []


def speakable(world: World) -> list[Npc]:
    return [n for n in world.npcs if not npc_gates(n, world)]


def canonical_speaker(world: World, name: str) -> Npc | None:
    return world.identity.get(name)


# --------------------------------------------------------------------------- prompt slices

def extract_places(body: str) -> dict[str, str]:
    places: dict[str, str] = {}
    lines = body.splitlines()
    in_map = False
    for i, line in enumerate(lines):
        if line.startswith("## "):
            in_map = bool(MAP_SECTION_RE.search(line))
            continue
        m = PLACE_RE.match(line)
        if not m or not in_map:
            continue
        indent = len(m.group(1))
        block = [line.strip()]
        for nxt in lines[i + 1:]:
            if not nxt.strip() or len(nxt) - len(nxt.lstrip()) <= indent:
                break
            block.append(nxt.strip())
        name = re.split(r"[（(／/]", m.group(2).split("：")[-1].strip())[0].strip(" ）)")
        if len(name) >= 2:
            places.setdefault(name, "\n".join(block)[:900])
    return places


def _first_blockquote(body: str) -> str:
    for line in body.splitlines():
        if line.startswith(">"):
            return line.lstrip("> ").strip()
    return ""


def _jsonable(obj):
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    return str(obj)


def scene_state(world: World) -> dict:
    env = world.zone.env
    phase, _, _ = world.phase()
    atmo = env["atmosphere"]
    smell = env["smell"]
    rot = world.minute // WEATHER_SLOT_MIN
    secondary = smell.get("secondary_notes") or []
    state = {
        "世界": world.zone.world_name,
        "區域": world.zone.name,
        "建議等級": world.zone.readme_meta.get("recommended_level"),
        "時間": world.clock_text(),
        "時段說明": phase.note or None,
        "其他環境週期": world.extra_cycle_state() or None,
        "氣溫_c": world.temperature(),
        "濕度_%": atmo.get("humidity_pct"),
        "風": {"方向": atmo.get("wind_direction"), "風速_m_s": atmo.get("wind_speed_ms")} if atmo.get("wind_direction") else None,
        "天氣": world.weather(),
        "氣味": list(smell["primary_notes"]) + ([secondary[rot % len(secondary)]] if secondary else []),
        "觸感": {k: env["touch"][k] for k in ("ground_materials", "air_feel", "surface_friction") if k in env["touch"]},
        "聲景": {k: env["hearing"][k] for k in ("layers", "acoustic_profile") if k in env["hearing"]},
        "視覺": {k: env["sight"][k] for k in ("sky_preset", "fog_density", "landmark_visibility_km")
               if isinstance(env.get("sight"), dict) and k in env["sight"]} or None,
        "已成立旗標": sorted(world.flags),
    }
    return {k: v for k, v in state.items() if v not in (None, [], {}, "")}


def npc_roster(world: World) -> list[dict]:
    phases = world.active_phases()
    out = []
    for n in speakable(world):
        entry = {"名字": n.name, "身分": n.role, "此刻行程": routine_now(n, phases), "說話風格": n.persona["speech_style"],
                 "知道": n.knows, "不知道": n.does_not_know, "邊界": n.persona.get("boundaries") or []}
        out.append({k: v for k, v in entry.items() if v not in (None, [], "")})
    return out


def quest_board(world: World) -> list[dict]:
    out = []
    for q in world.zone.quests:
        body = re.sub(r"\n{3,}", "\n\n", q.body).strip()
        entry = {"任務": q.meta.get("title") or q.path.stem, "前置": q.meta.get("prerequisites") or [],
                 "內容": body[:900] or None}
        out.append({k: v for k, v in entry.items() if v not in (None, [], "")})
    return out


def settable_flag_descriptions(world: World) -> list[str]:
    names = {n.id: n.name for n in world.npcs}
    out = []
    for f in sorted(world.settable_flags()):
        rule = world.rules.get(f, {})
        line = f"{f}：{rule['trigger']}" if rule.get("trigger") else f
        if rule.get("npc_present"):
            line += "（需要在場：" + "、".join(names[i] for i in rule["npc_present"]) + "）"
        out.append(line)
    return out


def build_turn_message(world: World, player_input: str, opening: bool) -> str:
    dump = lambda o: json.dumps(_jsonable(o), ensure_ascii=False, indent=1)  # noqa: E731
    parts = ["【引擎狀態】", dump(scene_state(world)), "【可登場 NPC】", dump(npc_roster(world)),
             "【任務】", dump(quest_board(world)),
             "【目前可成立的旗標（名稱：條件）】", "\n".join(settable_flag_descriptions(world)) or "（無）"]
    if opening:
        line = _first_blockquote(world.zone.readme_body)
        if line:
            parts += ["【開場（區域作者撰寫）】", line]
    if world.places:
        parts += ["【本區地點】", "、".join(world.places)]
        hits = [d for n, d in world.places.items() if n in player_input + world.last_reply][:3]
        if hits:
            parts += ["【相關地點（區域作者原文，描寫不得與此矛盾）】"] + hits
    parts += ["【玩家行動】", player_input]
    return "\n".join(parts)


# --------------------------------------------------------------------------- schemas & output checks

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
    return [c.strip() for c in choices if isinstance(c, str) and c.strip() and not SCHEMA_LEAK_RE.search(c)][:3]


def shape_schema(schema: dict) -> dict:
    """Local shape check: same as `schema` but `set_flags` items are plain strings, so an ineligible
    flag proposal is judged by the gatekeeper (which discards the turn) rather than as a format error."""
    if "set_flags" not in schema.get("properties", {}):
        return schema
    props = dict(schema["properties"])
    props["set_flags"] = {"type": "array", "maxItems": 1, "items": {"type": "string"}}
    return {**schema, "properties": props}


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


# --------------------------------------------------------------------------- LLM

class DuplicateKeyError(ValueError):
    """A JSON object repeated a key: the response is ambiguous and treated as corrupt."""


class MalformedResponse(ValueError):
    """The response is not a bare JSON object, but a complete object can be identified inside it
    (wrapped in a one-element array, or followed by trailing text). The gatekeeper still judges
    `candidate` so a wrapper cannot hide a rejected flag; the response itself is rejected."""

    def __init__(self, why: str, candidate: dict):
        super().__init__(why)
        self.candidate = candidate


def _pairs_hook(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise DuplicateKeyError(f"duplicate key {k!r} in model output")
        out[k] = v
    return out


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        raise urllib.error.HTTPError(req.full_url, code, f"redirect to {newurl} refused", headers, fp)


def resolve_api_key() -> str | None:
    """Only SEED_LLM_API_KEY. Other services' variables are never picked up implicitly."""
    return os.environ.get("SEED_LLM_API_KEY") or None


class LLM:
    """Any endpoint that serves a `/chat/completions` API with `response_format: json_schema`."""

    def __init__(self, base_url: str, model: str, api_key: str | None = None, temperature: float = 0.8,
                 max_tokens: int = 1200, extra: dict | None = None, timeout: int = 600):
        parsed = urllib.parse.urlparse(base_url)
        if parsed.scheme not in ("http", "https") or not parsed.hostname:
            raise ValueError(f"base URL must be http(s)://host/...: {base_url!r}")
        self.url = base_url.rstrip("/") + "/chat/completions"
        self.model, self.api_key, self.temperature = model, api_key, temperature
        self.max_tokens, self.extra, self.timeout = max_tokens, extra or {}, timeout
        # credentials never follow a redirect, and ambient proxy variables are ignored
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        body = {"model": self.model, "messages": messages, "max_tokens": self.max_tokens,
                "temperature": self.temperature if temperature is None else temperature, **self.extra,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": name, "strict": True, "schema": schema}}}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url, data=json.dumps(body).encode(), headers=headers, method="POST")
        with self.opener.open(req, timeout=self.timeout) as resp:
            data = json.load(resp)
        choices = data.get("choices") if isinstance(data, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ValueError("malformed completion envelope")
        text = THINK_RE.sub("", content, count=1).strip() if content.lstrip().startswith("<think>") else content.strip()
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        try:
            obj = json.loads(text, object_pairs_hook=_pairs_hook)
        except json.JSONDecodeError:
            try:
                cand, _ = json.JSONDecoder(object_pairs_hook=_pairs_hook).raw_decode(text)
            except json.JSONDecodeError:
                raise
            if isinstance(cand, dict):
                raise MalformedResponse("trailing text after the JSON object", cand) from None
            raise
        return unwrap(obj)


# --------------------------------------------------------------------------- session

def unwrap(obj):
    """A one-element array holding an object is malformed, but its object is still gatekept."""
    if isinstance(obj, list) and len(obj) == 1 and isinstance(obj[0], dict):
        raise MalformedResponse("JSON object wrapped in an array", obj[0])
    return obj


DECODE_ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError)
# Transport/provider failures (429, timeouts, refused connections) also consume the attempt budget.
TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError)


class Session:
    def __init__(self, world: World, llm, minutes_per_turn: int = 5, history_turns: int = 6, plan: bool = True,
                 attempts: int = 2):
        self.world, self.llm, self.plan = world, llm, plan
        self.minutes_per_turn, self.history_turns = minutes_per_turn, max(0, history_turns)
        self.attempts = max(1, attempts)
        self.history: list[dict] = []
        self.turn = 0
        self.last_plan: dict | None = None

    def magic_rule(self) -> str:
        ms = self.world.zone.magic_system
        return MAGIC_RULES["none"] if ms == "none" else MAGIC_RULES["other"].format(system=ms)

    def system_prompt(self) -> str:
        base = SYSTEM_RULES.format(world=self.world.zone.world_name, magic_rule=self.magic_rule())
        return base if self.plan else base + WRITER_FLAG_RULE

    def messages_for(self, player_input: str) -> list[dict]:
        hist = self.history[-2 * self.history_turns:] if self.history_turns else []
        return ([{"role": "system", "content": self.system_prompt()}] + hist
                + [{"role": "user", "content": build_turn_message(self.world, player_input, self.turn == 0)}])

    def planner_messages(self, msgs: list[dict]) -> list[dict]:
        return [{"role": "system", "content": PLANNER_PROMPT + "\n世界規則：" + self.magic_rule()}] + msgs[1:]

    def _ids(self, names) -> tuple[set[str], bool]:
        """(canonical ids that may appear now, whether any string entry named someone who may not).
        Non-string entries are ignored here (the shape check rejects them); every string is judged."""
        eligible = {n.id for n in speakable(self.world)}
        ids, dropped = set(), False
        for x in names if isinstance(names, list) else []:
            if not isinstance(x, str):
                continue
            npc = canonical_speaker(self.world, x)
            if npc and npc.id in eligible:
                ids.add(npc.id)
            else:
                dropped = True
        return ids, dropped

    def _flag_problem(self, obj, cast: set[str], plan_flags: list[str] | None) -> list[str]:
        """Flag-related problems of a parsed response. Any problem here discards the whole turn:
        a rejected outcome never gets a second attempt within the same turn."""
        if not isinstance(obj, dict):
            return []
        if plan_flags is not None:                       # writer in plan mode
            if "set_flags" in obj:
                return ["set_flags（計畫模式下敘事者不得提案旗標）"]
            proposals = plan_flags
        else:                                            # planner, or writer with --no-plan: set_flags is required
            if "set_flags" not in obj:
                return ["set_flags（缺少必填欄位）"]
            proposals = obj["set_flags"]
            if not isinstance(proposals, list) or not all(isinstance(x, str) for x in proposals):
                return ["set_flags（格式錯誤）"]
        if len(proposals) > 1:
            return ["set_flags（每回合最多一個）"]
        return self.world.check_flags(proposals, cast=cast)[1]

    def _plan(self, msgs: list[dict], notes: list[str]) -> tuple[dict, set[str]] | None:
        """Plan and gatekeep BEFORE the writer sees anything. Format problems are retried; any flag
        or cast rejection discards the turn."""
        pmsgs = self.planner_messages(msgs)
        for _ in range(self.attempts):
            schema = plan_schema(self.world)
            malformed = False
            try:
                plan = normalize_names(self.world, unwrap(self.llm.chat_json(pmsgs, schema, "turn_plan", temperature=0.3)),
                                       ("on_stage",))
            except DuplicateKeyError as e:
                notes.append(f"（規劃輸出損壞：{_short(e)}）")
                return None
            except MalformedResponse as e:  # judge the inner object, then reject the wrapper
                plan, malformed = normalize_names(self.world, e.candidate, ("on_stage",)), True
            except DECODE_ERRORS:
                plan = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{_short(e)}）")
                continue
            if isinstance(plan, dict):
                stage, dropped = self._ids(plan.get("on_stage", []))
                problems = self._flag_problem(plan, stage, None) + (["安排了不得登場的人物"] if dropped else [])
                if problems:
                    notes.append("⛔ 守門拒絕規劃（" + "、".join(problems) + "），本回合作廢")
                    return None
                if not malformed and valid_plan(plan, shape_schema(schema)):
                    names = {n.id: n.name for n in self.world.npcs}
                    return {**plan, "on_stage": [names[i] for i in sorted(stage)]}, stage
            notes.append("（規劃格式不符 schema，要求重寫）")
            pmsgs = pmsgs + [{"role": "user", "content": "【引擎】規劃格式不正確，請照 schema 重新輸出。"}]
        return None

    def _scene(self, obj: dict) -> tuple[dict, set[str]]:
        """Drop quote-only lines; map names to canonical ids. Returns (turn, ids present)."""
        present = {canonical_speaker(self.world, x).id for x in obj.get("present", [])}
        lines = [{"speaker": d["speaker"], "line": d["line"]} for d in obj.get("dialogue", []) if clean_line(d["line"])]
        return {**obj, "dialogue": lines}, present

    @staticmethod
    def _discard(notes: list[str]) -> str:
        return DISCARDED_TURN + ("\n" + "\n".join(notes) if notes else "")

    def _violation(self, text: str, prev: str) -> str | None:
        if self.world.zone.magic_system == "none":
            hits = magic_violations(text)
            if hits:
                return "上一段出現了魔法描寫（" + "；".join(hits[:3]) + "），本世界沒有魔法。請用武器、技藝、道具或物理機關重寫。"
        if too_similar(text, prev):
            return "這段和上一回合幾乎相同。請根據玩家這次的行動寫出新的進展。"
        return None

    def act(self, player_input: str, advance: bool = True) -> str:
        if self.llm is None:
            raise RuntimeError("--base-url and --model are required to play; use --dry-run to inspect prompts")
        notes: list[str] = []
        msgs = self.messages_for(player_input)
        plan = None
        if self.plan:
            planned = self._plan(msgs, notes)
            if planned is None:
                return self._discard(notes)
            plan, _ = planned
            cast_names = list(plan.get("on_stage") or [])
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n【本回合規劃（已由引擎驗證，照此撰寫）】\n"
                        + json.dumps(plan, ensure_ascii=False)}
        else:
            cast_names = [n.name for n in speakable(self.world)]
        schema = turn_schema(self.world, cast_names, with_flags=not self.plan)
        prev = self.history[-1]["content"] if self.history else ""
        plan_flags = list(plan.get("set_flags") or []) if plan else None
        obj, text, cast, accepted_preview = None, "", set(), []
        for attempt in range(self.attempts):  # retries only for format, prose and transport problems
            raw, malformed = None, False
            try:
                raw = normalize_names(self.world, unwrap(self.llm.chat_json(msgs, schema, "turn")), ("present", "dialogue"))
            except DuplicateKeyError as e:
                notes.append(f"（敘事輸出損壞：{_short(e)}）")
                return self._discard(notes)
            except MalformedResponse as e:  # judge the inner object, then reject the wrapper
                raw, malformed = normalize_names(self.world, e.candidate, ("present", "dialogue")), True
            except DECODE_ERRORS:
                raw = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{_short(e)}）")
                continue
            problem = "上一段輸出格式不正確，請照 schema 重新輸出。"
            if isinstance(raw, dict):
                flag_problems = self._flag_problem(raw, self._ids(raw.get("present", []))[0], plan_flags)
                if flag_problems:  # never retried: the rejected outcome gets no second attempt this turn
                    notes.append("⛔ 守門拒絕（" + "、".join(flag_problems) + "），本回合作廢")
                    return self._discard(notes)
                if not malformed and valid_turn(raw, shape_schema(schema)):
                    cand, cast = self._scene(raw)
                    text = render_turn(cand)
                    problem = self._violation(text, prev)
                    if problem is None:
                        proposals = plan_flags if plan_flags is not None else list(cand.get("set_flags") or [])
                        accepted_preview, _ = self.world.check_flags(proposals, cast=cast)
                        obj = cand
                        break
                else:
                    problem = "上一段輸出不符合 schema（必填欄位、未知欄位、人物名單或選項數），請重新輸出。"
            notes.append("（引擎退回：" + problem.split("。")[0][:60] + "）")
            if attempt + 1 < self.attempts:
                if raw is not None:
                    msgs = msgs + [{"role": "assistant", "content": json.dumps(_jsonable(raw), ensure_ascii=False)}]
                msgs = msgs + [{"role": "user", "content": "【引擎】" + problem}]
        if obj is None:
            return self._discard(notes)
        final_ok, final_rej = self.world.check_flags(accepted_preview, cast=cast)  # revalidate before committing
        if final_rej:
            return self._discard(notes + ["（最終檢查拒絕：" + ", ".join(final_rej) + "）"])
        accepted, rejected = self.world.commit_flags(final_ok, cast=cast)
        if rejected:  # the commit itself is the final decision
            self.world.flags -= set(accepted)
            return self._discard(notes + ["（提交時被拒絕：" + ", ".join(rejected) + "）"])
        if accepted:
            notes.append("✅ 旗標成立：" + ", ".join(accepted))
        self.last_plan = plan
        self.world.last_reply = text[-600:]
        self.history += [{"role": "user", "content": player_input}, {"role": "assistant", "content": text}]
        self.turn += 1
        if advance:
            self.world.advance(self.minutes_per_turn)
        return text + ("\n\n" + "\n".join(notes) if notes else "")


# --------------------------------------------------------------------------- audit

@dataclass
class AuditReport:
    """An audit's report text and the counters of the whole audit.

    With limits the text is built under a byte cap and leaves lines out when it reaches it; the counters
    are not affected: `failed` and `errors` are what the complete report would have held.
    """

    text: str
    code: int
    zones: int = 0          # zones found
    failed: int = 0         # blocks that start with "## ✗" in the complete report
    errors: int = 0         # errors found in all, listed or not
    truncated: bool = False  # lines were left out to stay under `max_report_bytes`
    stopped: bool = False   # the aggregate YAML budget ran out before every zone was validated


class _ReportBuffer:
    """The lines of a report, added one by one; once `cap` bytes are reached the rest is not kept."""

    RESERVE = 512           # room kept back for the closing line that says lines were left out

    def __init__(self, cap: int | None):
        self.cap = cap
        self.lines: list[str] = []
        self.size = 0
        self.truncated = False

    def add(self, line: str) -> None:
        if self.cap is not None:
            cost = len(line.encode("utf-8", "replace")) + 1
            if self.truncated or self.size + cost > self.cap - self.RESERVE:
                self.truncated = True
                return
            self.size += cost
        self.lines.append(line)

    def text(self, closing: str) -> str:
        if self.truncated:
            self.lines.append(closing)
        return "\n".join(self.lines).rstrip()


def run_audit_report(root: Path, strict: bool = False, max_zones: int | None = None,
                     limits: ValidationLimits | None = None) -> AuditReport:
    """Validate every zone below `root`: the report and the counters (see AuditReport).

    The zones of one audit share a ValidationSession, so a manifest is parsed once and the YAML of the
    whole audit is bounded by one budget. With limits the report is accumulated under a byte cap while
    the counters keep the full totals; without them (the command line) nothing is capped.
    """
    if not root.is_dir():
        return AuditReport(f"audit root not found: {root}", 2)
    discovery: list[str] = []
    zone_dirs = find_zone_dirs(root, discovery, max_zones=max_zones)
    session = ValidationSession(limits)
    out = _ReportBuffer(limits.max_report_bytes if limits is not None else None)
    for line in ("# World-pack validation", "",
                 "Every zone must match the Seed formats exactly (kernel/runtime/README.md). Zones with errors refuse to run.", ""):
        out.add(line)
    failed = found = 0
    stopped_after: int | None = None
    for index, d in enumerate(zone_dirs):
        zone = None
        try:
            zone = load_zone(d, boundary=root, limits=limits, session=session)
            errs, total = zone.errors, zone.error_total
        except SystemExit as e:
            errs = [str(e)]
            total = 1
        except OSError as e:
            errs = [f"{e.filename or d}: cannot be read ({e.strerror or e})"]
            total = 1
        rr = root if Path(root).is_absolute() else Path(os.getcwd()) / root
        label = Path(*Path(d).parts[len(Path(rr).parts):]).as_posix() or "."
        if total:
            failed += 1
            found += total
            out.add(f"## ✗ {label}（{total} errors）")
            for e in errs:
                out.add(f"- {e}")
            if total > len(errs):
                out.add(f"- … {total - len(errs)} more errors are not listed")
        else:
            out.add(f"## ✓ {label}")
        out.add("")
        if zone is not None and zone.stopped:
            stopped_after = index
            break
    if stopped_after is not None:
        left = len(zone_dirs) - stopped_after - 1
        failed += 1
        found += 1
        out.add("## ✗ audit stopped")
        out.add(f"- the YAML work of this audit passed its budget; {left} more zones were not validated")
        out.add("")
    if discovery:
        failed += 1
        found += len(discovery)
        out.add("## ✗ discovery")
        for e in discovery:
            out.add(f"- {e}")
    if not zone_dirs:
        out.add("no zones found (a zone is a directory with environment.yaml)")
    code = 1 if strict and (failed or not zone_dirs) else 0
    closing = (f"… the report reached its {limits.max_report_bytes if limits else 0}-byte limit and the lines after "
               f"this point are not listed; {failed} blocks with problems and {found} errors were found in all")
    return AuditReport(out.text(closing), code, len(zone_dirs), failed, found, out.truncated,
                       stopped_after is not None)


def run_audit(root: Path, strict: bool = False, max_zones: int | None = None,
              limits: ValidationLimits | None = None) -> tuple[str, int]:
    """`run_audit_report` as (report text, exit status): 0 passed, 1 a zone failed (or none found, in
    strict mode), 2 the audit could not start."""
    report = run_audit_report(root, strict, max_zones, limits)
    return report.text, report.code


# --------------------------------------------------------------------------- CLI

HELP = "指令：/look（不耗時） /wait 分鐘 /time /flags /npcs /quests /quit；其他輸入都是行動，每回合推進 {m} 分鐘。"


def handle_command(s: Session, line: str) -> str | None:
    w = s.world
    cmd, _, arg = line.partition(" ")
    if cmd == "/time":
        return f"{w.clock_text()}｜天氣 {w.weather() or '—'}｜{w.temperature()}°C"
    if cmd == "/wait":
        try:
            minutes = int(arg or 30)
        except ValueError:
            return "用法：/wait 分鐘（正整數）"
        if minutes <= 0:
            return "用法：/wait 分鐘（正整數）"
        w.advance(minutes)
        return f"……時間流逝。{w.clock_text()}｜天氣 {w.weather() or '—'}"
    if cmd == "/flags":
        return ("已成立：" + (", ".join(sorted(w.flags)) or "（無）")
                + "\n目前可成立：" + (", ".join(sorted(w.settable_flags())) or "（無）"))
    if cmd == "/npcs":
        ph = w.active_phases()
        return "\n".join(f"- {n.name}（{n.role}）：{routine_now(n, ph) or '—'}" + ("（未登場）" if npc_gates(n, w) else "")
                         for n in w.npcs) or "（無 NPC）"
    if cmd == "/quests":
        return "\n".join(f"- {q['任務']}" for q in quest_board(w)) or "（無任務）"
    if cmd == "/help":
        return HELP.format(m=s.minutes_per_turn)
    return None


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="The Seed kernel runtime (narrative layer reference implementation)")
    ap.add_argument("--zone", type=Path, help="zone directory (README.md / environment.yaml / npcs/ / quests/)")
    ap.add_argument("--pack-root", type=Path, default=None,
                    help="trusted directory that contains the world pack (default: current directory)")
    ap.add_argument("--audit", type=Path, metavar="ROOT", help="validate every zone under ROOT (no LLM)")
    ap.add_argument("--strict", action="store_true", help="with --audit: exit 1 if any zone fails or none is found")
    ap.add_argument("--dry-run", action="store_true", help="print the planner and writer requests, no LLM")
    ap.add_argument("--script", type=Path, help="read actions line by line (non-interactive)")
    ap.add_argument("--base-url", default=os.environ.get("SEED_LLM_BASE_URL"))
    ap.add_argument("--model", default=os.environ.get("SEED_LLM_MODEL"))
    ap.add_argument("--extra-body", default="{}", help="extra request JSON, e.g. '{\"top_p\":0.9}'")
    ap.add_argument("--temperature", type=float, default=0.8)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--start-minute", type=int, default=0)
    ap.add_argument("--minutes-per-turn", type=int, default=5)
    ap.add_argument("--no-plan", action="store_true", help="skip the planning call (the writer proposes flags)")
    args = ap.parse_args(argv)

    if args.audit:
        report, code = run_audit(args.audit, args.strict)
        print(report, file=sys.stderr if code == 2 else sys.stdout)
        return code
    if not args.zone:
        ap.error("--zone or --audit is required")
    zone = load_zone(args.zone, args.pack_root)
    if zone.errors:
        print("zone does not match the Seed formats; nothing will run:", file=sys.stderr)
        for err in zone.errors:
            print(f"  - {err}", file=sys.stderr)
        return 2
    world = World(zone, seed=args.seed, start_minute=args.start_minute)
    llm = LLM(args.base_url, args.model, resolve_api_key(), args.temperature,
              extra=json.loads(args.extra_body)) if args.base_url and args.model else None
    session = Session(world, llm, args.minutes_per_turn, plan=not args.no_plan)
    first = "我剛抵達這裡，先看看四周。"
    if args.dry_run:
        msgs = session.messages_for(first)
        if session.plan:
            for m in session.planner_messages(msgs):
                print(f"===== planner/{m['role']} =====\n{m['content']}\n")
            print("===== planner response_format =====\n" + json.dumps(plan_schema(world), ensure_ascii=False, indent=1))
            placeholder = {"player_intent": "<planner output>", "beat": "<planner output>", "progress": "推進劇情",
                           "on_stage": [], "set_flags": []}
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n【本回合規劃（已由引擎驗證，照此撰寫）】\n"
                        + json.dumps(placeholder, ensure_ascii=False) + "\n（以上為預覽用的佔位規劃）"}
        for m in msgs:
            print(f"===== writer/{m['role']} =====\n{m['content']}\n")
        print("===== writer response_format（cast = 全部可登場 NPC；實際遊玩時為驗證後的登場名單）=====\n"
              + json.dumps(turn_schema(world, [n.name for n in speakable(world)], with_flags=not session.plan),
                           ensure_ascii=False, indent=1))
        return 0

    print(f"⚡ {zone.world_name} — {zone.name}\n{HELP.format(m=args.minutes_per_turn)}\n")
    lines = args.script.read_text(encoding="utf-8").splitlines() if args.script else None
    pending = [first]
    while True:
        if pending:
            line = pending.pop(0)
        elif lines is not None:
            if not lines:
                break
            line = lines.pop(0).strip()
            if not line:
                continue
        else:
            try:
                line = input("\n> ").strip()
            except EOFError:
                break
        if lines is not None or line == first:
            print(f"\n> {line}")
        if line in ("/quit", "/exit"):
            break
        if line == "/look":
            print("\n" + session.act("我停下來，仔細觀察周圍的環境。", advance=False))
            continue
        out = handle_command(session, line) if line.startswith("/") else None
        print(out if out is not None else "\n" + session.act(line))
    return 0


if __name__ == "__main__":
    sys.exit(main())
