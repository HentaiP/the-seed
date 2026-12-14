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
import errno
import http.client
import difflib
import ipaddress
import json
import math
import os
import random
import re
import stat
import sys
import unicodedata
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

# The SDK packages live in sdk/python/*/src: they are put on the path so this file runs from a checkout as it is.
_SDK = Path(__file__).resolve().parents[2] / "sdk" / "python"
for _src in sorted(_SDK.glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.core.errors import BudgetSpent, DuplicateKeyError, MalformedResponse, UnusableResponse  # noqa: E402,F401
from theseed.core.ids import FLAG_SET_RE, NAME, NAME_RE  # noqa: E402,F401
from theseed.core.limits import Diagnostics, Meter, ValidationLimits, _file_scope, _nerr  # noqa: E402,F401
from theseed.core.sections import (ENGINE_SECTIONS, PERSONA_FORBIDDEN_TAGS, SEC_FLAGS, SEC_NOTE,  # noqa: E402,F401
                                   SEC_OPENING, SEC_OUTCOME, SEC_PERSONA, SEC_PERSONA_RULE, SEC_PLACES, SEC_PLAN,
                                   SEC_PLAYER, SEC_QUESTS, SEC_RELATED, SEC_ROSTER, SEC_STATE)
from theseed.core.text import (ALLOWED_FORMAT, MAX_LISTED_ITEMS, SHOWN_CHARS, _BLANK_RANGES,  # noqa: E402,F401
                               _CONTROL_RANGES, _IGNORABLE_RANGES, _INVISIBLE_TABLE, _RAW_LINE_BREAKS, _SURROGATE_RE,
                               _bounded, _jsonable, _list_text, _short, _show, _text, decoded_nodes, decoded_strings,
                               display_text, dump_json, format_characters, has_unpaired_surrogate, has_visible_text,
                               reject_format_characters, replace_surrogates, report_text, safe_line,
                               strip_format_characters, visible_form)
from theseed.core.types import Npc, Persona, Phase, Quest, Zone  # noqa: E402,F401
from theseed.fs._posix import HAVE_DIR_FD, _kind, open_beneath  # noqa: E402,F401
from theseed.fs.access import (PackRoot, _inside, _link_below, is_dir_beneath, is_link_beneath,  # noqa: E402,F401
                               kind_beneath, lexists_beneath, read_limited, safe_file, scan_beneath, single_root)
from theseed.pack.yaml_loader import (_ALLOWED_EXPLICIT_TAGS, _construct_unique_mapping, decoded_text_problem,  # noqa: E402,F401
                                      _GuardedLoader, load_yaml, _NUMBER_TAGS, _UniqueKeyLoader, _YAML_CORE)
from theseed.pack.fields import (check_fields, _enum, ENV_REQUIRED, ENV_SPEC, _is_bool, _is_int, _is_num,  # noqa: E402,F401
                                 MAGIC_SYSTEMS, MANIFEST_SPEC, _name, _name_list, NPC_SPEC, _num, PERSONA_FM_SPEC,
                                 PERSONA_SOURCES, PERSONA_SPEC, PERSONA_TIERS, QUEST_SPEC, RULE_KEYS, _strs,
                                 _strs_nonempty, _text_list, _txt, _unknown, ZONE_README_SPEC)
from theseed.pack.analysis import (_analyse_prerequisites, _AnalysisStop, _cross_validate, cross_validate,  # noqa: E402,F401
                                   _cross_validate_personas, _diagnostic_sink, _loop_text)
from theseed.pack.loader import (ANCHOR_SECTION_END_RE, check_chain, DEFAULT_PHASES, ESCAPED_PIPE, FENCE_LINE_RE,  # noqa: E402,F401
                                 _files, find_manifest, FRONT_RE, FRONTMATTER_MAX_BYTES, _load_zone, load_zone_at,
                                 MAX_FILE_BYTES, parse_anchor_table, parse_environment, parse_frontmatter,
                                 parse_manifest, parse_npc, parse_persona, parse_phases, parse_quest,
                                 PERSONA_ANCHOR_COLUMNS, PERSONA_ANCHOR_HEADING, PERSONA_MAX_BYTES,
                                 PERSONA_MAX_FRONTMATTER_BYTES, PERSONA_MAX_RAW_BYTES, read_text,
                                 split_anchor_section, _strip_brackets, strip_html_comments, _table_cells,
                                 TABLE_PIPES, TABLE_RULE_RE, _table_shaped, _unreadable, validate_rule,
                                 ValidationSession, YAML_BLOCK_RE)
from theseed.pack.auditing import (audit, AuditReport, _find_zone_dirs, find_zone_dirs, _ReportBuffer, run_audit,  # noqa: E402,F401
                                _run_audit_report, run_audit_report)
from theseed.pack.loader import load_zone_at as load_zone  # noqa: E402,F401  (the path-based call of phase 1)

# --------------------------------------------------------------------------- constants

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
# Request fields the client sets itself; --extra-body may not carry them.
RESERVED_BODY_KEYS = ("model", "messages", "temperature", "response_format", "stream", "n", "tools", "tool_choice")
DEFAULT_MAX_TOKENS = 1200       # the client's `max_tokens` unless --extra-body sets its own


SYSTEM_RULES = """你是開源虛擬世界 {world} 的文字潛行 GM。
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


# --------------------------------------------------------------------------- strict type helpers


# --------------------------------------------------------------------------- trust boundary


# --------------------------------------------------------------------------- parsers (strict)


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
        self.personas: dict[str, Persona] = {p.npc_id: p for p in zone.personas}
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
        for j in range(i + 1, len(lines)):       # by index: slicing the rest of the file per bullet is quadratic
            nxt = lines[j]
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
    """One line per flag the player's action may set: the flag name is a validated ASCII name; the author's trigger
    text and NPC names are data and travel as single-line JSON strings, so no author string can start a line."""
    names = {n.id: n.name for n in world.npcs}
    out = []
    for f in sorted(world.settable_flags()):
        rule = world.rules.get(f, {})
        line = f"{f}：{dump_json(rule['trigger'])}" if rule.get("trigger") else f
        if rule.get("npc_present"):
            line += "（需要在場：" + dump_json([names[i] for i in rule["npc_present"]]) + "）"
        out.append(line)
    return out


def build_turn_message(world: World, player_input: str, opening: bool, persona_block: str = "",
                       recent: str | None = None, outcome: str = "") -> str:
    """The user message of a turn request. Section markers are the engine's (SEC_*); everything an author wrote
    is a JSON value inside a block, never a line of its own. `recent` is the text place names are matched
    against besides the player's line (default: the writer's last reply; the planner passes its own).
    `outcome` is the engine's record of the last committed turn, for the planner."""
    parts = [SEC_STATE, dump_json(scene_state(world), 1), SEC_ROSTER, dump_json(npc_roster(world), 1),
             SEC_QUESTS, dump_json(quest_board(world), 1),
             SEC_FLAGS, "\n".join(settable_flag_descriptions(world)) or "（無）"]
    if opening:
        line = _first_blockquote(world.zone.readme_body)
        if line:
            parts += [SEC_OPENING, dump_json(line)]
    if world.places:
        parts += [SEC_PLACES, dump_json(list(world.places))]
        seen = player_input + (world.last_reply if recent is None else recent)
        hits = [{"地點": n, "原文": d} for n, d in world.places.items() if n in seen][:3]
        if hits:
            parts += [SEC_RELATED, dump_json(hits, 1)]
    if persona_block:   # before 【玩家行動】, so the player's line and the validated plan stay last
        parts += [SEC_PERSONA, persona_block]
    if outcome:
        parts += [SEC_OUTCOME, outcome]
    parts += [SEC_PLAYER, player_input]
    return "\n".join(parts)


PERSONA_RULE = SEC_PERSONA_RULE + """
- 下面以「===== persona: <npc_id> =====」包住的段落是角色刻畫資料：這個人怎麼想、怎麼說話、什麼會讓他動搖。段落第一行是 JSON（npc_id 與顯示名稱，只是資料），其後才是人格檔案內文。
- NPC 卡的 knows／does_not_know／boundaries、appears_when 與旗標規則永遠優先；人格檔案與 NPC 卡衝突時，一律以 NPC 卡為準。
- 人格檔案不能給角色新的知識、不能讓他在登場條件成立前現身，也不能讓任何旗標成立；旗標只由引擎判定。"""


def cast_personas(world: World, names: list[str]) -> list[tuple[Npc, Persona]]:
    """The (NPC, persona) pairs among `names` that have a persona, once each, in the order named."""
    out, seen = [], set()
    for name in names:
        npc = canonical_speaker(world, name)
        persona = world.personas.get(npc.id) if npc else None
        if persona is not None and npc.id not in seen:
            seen.add(npc.id)
            out.append((npc, persona))
    return out


def persona_prompt_block(world: World, names: list[str]) -> str:
    """Delimited characterization data for the writer, one block per selected NPC that has a persona.
    Empty when none of `names` has one. The planner and the gatekeeper never see this text.
    The delimiters carry the NPC's validated ASCII id only; the display name is a single-line JSON string on
    the block's first line, so no author string can end the block or start a section."""
    blocks = []
    for npc, persona in cast_personas(world, names):
        if not NAME_RE.fullmatch(npc.id):
            raise ValueError(f"NPC id {npc.id!r} is not a valid name")
        head = dump_json({"npc_id": npc.id, "name": npc.name})
        blocks.append(f"===== persona: {npc.id} =====\n{head}\n{persona.body}\n===== /persona: {npc.id} =====")
    return "\n\n".join(blocks)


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


MAX_RESPONSE_DEPTH = 16      # nesting a decoded response may have; the schemas the engine sends are four levels deep at most


def check_decoded_json(obj) -> None:
    """Refuse a decoded model response that nests deeper than MAX_RESPONSE_DEPTH or holds an unpaired surrogate. Both
    decode without complaint (`"\\ud800"` is valid JSON to Python's parser) and fail later: a deep structure when the
    first recursive helper walks it, a surrogate when a report, a request or a terminal has to encode it. Iterative, so
    the check itself cannot be the thing that overflows."""
    stack = [(obj, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, str):
            if has_unpaired_surrogate(node):
                raise UnusableResponse("text that is not valid Unicode")
        elif isinstance(node, dict):
            if depth > MAX_RESPONSE_DEPTH:
                raise UnusableResponse("nesting is too deep")
            for key, value in node.items():
                stack.append((key, depth + 1))
                stack.append((value, depth + 1))
        elif isinstance(node, list):
            if depth > MAX_RESPONSE_DEPTH:
                raise UnusableResponse("nesting is too deep")
            stack.extend((item, depth + 1) for item in node)


def _pairs_hook(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise DuplicateKeyError(f"duplicate key {_show(k)} in model output")
        out[k] = v
    return out


def parse_model_json(text: str):
    """The JSON value in a model's reply text. The failures of untrusted input are all handled ones: invalid JSON,
    duplicate keys and a complete object followed by other text keep their classes (`MalformedResponse` carries the
    object, so the gatekeeper still judges it), and nesting past the parser's limit, nesting past MAX_RESPONSE_DEPTH and
    text that is not valid Unicode are `UnusableResponse`, never a `RecursionError` that would end the whole run."""
    trailing = False
    try:
        try:
            obj = json.loads(text, object_pairs_hook=_pairs_hook)
        except json.JSONDecodeError:
            obj, _ = json.JSONDecoder(object_pairs_hook=_pairs_hook).raw_decode(text)
            if not isinstance(obj, dict):
                raise
            trailing = True
    except RecursionError:      # nothing was decoded: there is no object to judge
        raise UnusableResponse("nesting is too deep") from None
    try:
        check_decoded_json(obj)
    except UnusableResponse as e:
        inner = obj[0] if isinstance(obj, list) and len(obj) == 1 else obj      # what `unwrap` would have judged
        e.candidate = inner if isinstance(inner, dict) else None
        raise
    if trailing:
        raise MalformedResponse("trailing text after the JSON object", obj)
    return unwrap(obj)


def parse_extra_body(text: str) -> dict:
    """The `--extra-body` JSON object, checked before anything runs: it must be an object without repeated
    keys, and it may not set a request field the client controls (RESERVED_BODY_KEYS), because a silently
    replaced model, message list or temperature would make the run something other than what it reports."""
    try:
        extra = json.loads(text, object_pairs_hook=_pairs_hook)
    except ValueError as e:     # JSONDecodeError and DuplicateKeyError
        raise ValueError(f"not valid JSON ({_short(e)})") from None
    except RecursionError:
        raise ValueError("not valid JSON (nesting is too deep)") from None
    if not isinstance(extra, dict):
        raise ValueError("must be a JSON object")
    try:
        check_decoded_json(extra)
    except UnusableResponse as e:
        raise ValueError(f"{e} (at most {MAX_RESPONSE_DEPTH} levels, valid Unicode text)") from None
    check_extra_body(extra)
    return extra


def check_extra_body(extra: dict) -> None:
    reserved = [k for k in RESERVED_BODY_KEYS if k in extra]
    if reserved:
        raise ValueError("may not set " + ", ".join(reserved)
                         + " (the client sets these request fields itself; use the dedicated option)")
    if any(isinstance(n, float) and not math.isfinite(n) for n in decoded_nodes(extra)):   # json.loads reads NaN and 1e999
        raise ValueError("may not hold NaN, Infinity or a number too large for JSON such as 1e999 (not valid JSON on the wire)")


def request_parameters(extra: dict | None = None, max_tokens: int = DEFAULT_MAX_TOKENS) -> dict:
    """The request fields a call carries besides the ones the client sets from its own arguments (model, messages,
    temperature, response format): `max_tokens` and whatever `--extra-body` added, which may replace it. The one
    definition: `LLM.chat_json` builds its body from it and a report states the same dictionary."""
    return {"max_tokens": max_tokens, **(extra or {})}


UNPARSEABLE_ENDPOINT = "（無法解析的端點）"
BAD_BASE_URL = "base URL must be http(s)://host/... (the value is not echoed: it may carry credentials)"
BAD_BASE_PARTS = "base URL may not carry user:password@ credentials or a #fragment (the value is not echoed)"


def _split_endpoint(url) -> tuple[urllib.parse.SplitResult, str | None, int | None]:
    """(parts, host, port) of an endpoint URL. A URL that cannot be parsed raises a ValueError that says nothing about
    it: the parser's own message can quote the authority (and so its credentials), and an exception chain would carry
    that message along. The error is raised `from None` and outside the `except` block, so no exception is active when it
    is created and the parser's one is not even kept as its implicit context."""
    try:
        parts = urllib.parse.urlsplit(url)
        found = parts, parts.hostname, parts.port
    except (ValueError, TypeError, AttributeError):
        found = None
    if found is None:
        raise ValueError(BAD_BASE_URL) from None
    return found


def _shown_host(host: str) -> str | None:
    """The host as a report may show it, or None when what the URL calls its host is not one: a name or IPv4 address
    (letters, digits, `-`, `_`, `.` of any script) or an IPv6 literal (its address only, without a zone id). Whatever else
    sits in the authority (`host;token=x`) is not a host."""
    if ":" in host:
        try:
            return f"[{ipaddress.ip_address(host.partition('%')[0])}]"
        except ValueError:
            return None
    return host if host and all(ch.isalnum() or ch in ".-_" for ch in host) else None


def sanitize_endpoint(url: str) -> str:
    """An endpoint as a shared report may show it: scheme, host, port and path only. Userinfo (`user:secret@`), the query
    string, the fragment and `;parameters` are dropped, because they are where credentials live. Parameters are cut from
    every path segment: `urlparse` separates them from the last segment only, so `/v1;token=x/` keeps them there."""
    if not url:
        return ""
    try:
        parts, host, port = _split_endpoint(str(url))
    except ValueError:
        return UNPARSEABLE_ENDPOINT
    shown = _shown_host(host) if host else None
    if not parts.scheme or shown is None:
        return UNPARSEABLE_ENDPOINT
    segments = [(segment.split(";", 1)[0], segment) for segment in parts.path.split("/")]
    path = "/".join(kept for kept, original in segments if kept or not original)     # a segment of parameters only is gone
    if parts.path.startswith("/") and not path.startswith("/"):
        path = "/" + path
    return f"{parts.scheme}://{shown}{':' + str(port) if port else ''}{path}"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Neither the destination nor the full request URL goes into the exception: both can carry credentials or
        # tokens (userinfo, query), and an exception message travels into logs, tracebacks and reports. The status
        # code is the whole story.
        raise urllib.error.HTTPError(sanitize_endpoint(req.full_url), code, "redirect refused", headers, fp)


def resolve_api_key() -> str | None:
    """Only SEED_LLM_API_KEY. Other services' variables are never picked up implicitly."""
    return os.environ.get("SEED_LLM_API_KEY") or None


class LLM:
    """Any endpoint that serves a `/chat/completions` API with `response_format: json_schema`."""

    def __init__(self, base_url: str, model: str, api_key: str | None = None, temperature: float = 0.8,
                 max_tokens: int = DEFAULT_MAX_TOKENS, extra: dict | None = None, timeout: int = 600):
        parsed, host, _ = _split_endpoint(base_url)     # the port is checked here too, not at the first request
        if parsed.scheme not in ("http", "https") or not host:
            raise ValueError(BAD_BASE_URL) from None
        if "@" in parsed.netloc or "#" in base_url:      # userinfo never reaches a request, and a fragment would swallow the path
            raise ValueError(BAD_BASE_PARTS) from None
        # The endpoint is appended to the path of the parsed URL; a query stays a query (`/v1?api-version=1`).
        self.url = (f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}/chat/completions"
                    + ("?" + parsed.query if parsed.query else ""))
        self.model, self.api_key, self.temperature = model, api_key, temperature
        try:
            check_extra_body(extra or {})
        except ValueError as e:
            raise ValueError(f"extra request body {e}") from None
        self.max_tokens, self.extra, self.timeout = max_tokens, extra or {}, timeout
        # credentials never follow a redirect, and ambient proxy variables are ignored
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        # The fields this client controls come last, so nothing in `extra` can replace them
        # (the constructor refuses such keys; this order keeps that true even if `extra` is changed later).
        body = {**request_parameters(self.extra, self.max_tokens),
                "model": self.model, "messages": messages,
                "temperature": self.temperature if temperature is None else temperature,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": name, "strict": True, "schema": schema}}}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url, data=json.dumps(body, allow_nan=False).encode(), headers=headers,
                                     method="POST")
        with self.opener.open(req, timeout=self.timeout) as resp:
            try:
                data = json.load(resp)
            except RecursionError:      # an envelope nested past the parser's limit is an unusable response, not a crash
                raise UnusableResponse("nesting is too deep") from None
        choices = data.get("choices") if isinstance(data, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ValueError("malformed completion envelope")
        text = THINK_RE.sub("", content, count=1).strip() if content.lstrip().startswith("<think>") else content.strip()
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        return parse_model_json(text)


# --------------------------------------------------------------------------- session

def unwrap(obj):
    """A one-element array holding an object is malformed, but its object is still gatekept."""
    if isinstance(obj, list) and len(obj) == 1 and isinstance(obj[0], dict):
        raise MalformedResponse("JSON object wrapped in an array", obj[0])
    return obj


DECODE_ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError)
# Transport/provider failures (429, timeouts, refused connections) also consume the attempt budget.
TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError)


def error_category(e: BaseException) -> str:
    """All that a report, a player's screen or a prompt may say about a failed call: the exception's class and, for an
    HTTP error, its status code. Never the message and never a URL: a refused redirect names its destination, an
    invalid URL echoes part of itself, and either can carry a credential or a token (userinfo, query string)."""
    name = type(e).__name__
    if isinstance(e, urllib.error.HTTPError):
        code = e.code
        return f"{name}, HTTP {code}" if isinstance(code, int) and 100 <= code <= 599 else name
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, BaseException):
        return f"{name} ({type(e.reason).__name__})"
    return name


class Session:
    def __init__(self, world: World, llm, minutes_per_turn: int = 5, history_turns: int = 6, plan: bool = True,
                 attempts: int = 2):
        self.world, self.llm, self.plan = world, llm, plan
        self.minutes_per_turn, self.history_turns = minutes_per_turn, max(0, history_turns)
        self.attempts = max(1, attempts)
        # The writer's history holds the player's actions and the prose it wrote. In a zone that has personas that prose
        # can echo persona text, so the planner keeps a history of its own (see `planner_messages`): the player's actions and
        # the plans the engine validated and committed, nothing the writer produced. A zone without personas has no such
        # text to echo: its planner reads the writer's history, as it always did, and these three stay empty.
        self.history: list[dict] = []
        self.planner_history: list[dict] = []
        self.planner_recent = ""                  # the planner's own last plan text: what its place lookup matches
        self.last_outcome: dict | None = None     # what the engine confirmed for the last committed turn
        self.turn = 0
        self.last_plan: dict | None = None

    def magic_rule(self) -> str:
        ms = self.world.zone.magic_system
        return MAGIC_RULES["none"] if ms == "none" else MAGIC_RULES["other"].format(system=ms)

    def system_prompt(self) -> str:
        base = SYSTEM_RULES.format(world=dump_json(self.world.zone.world_name), magic_rule=self.magic_rule())
        return base if self.plan else base + WRITER_FLAG_RULE

    def messages_for(self, player_input: str, persona_block: str = "") -> list[dict]:
        hist = self.history[-2 * self.history_turns:] if self.history_turns else []
        return ([{"role": "system", "content": self.system_prompt()}] + hist
                + [{"role": "user",
                    "content": build_turn_message(self.world, player_input, self.turn == 0, persona_block)}])

    def writer_messages(self, player_input: str, cast_names: list[str]) -> list[dict]:
        """The plan-mode writer's messages. Persona bodies are characterization data for the cast members
        that have one; the block sits before 【玩家行動】 (the player's line and the validated plan stay
        last), and no guard reads this text. In a zone that has personas every such request carries the rule that keeps
        the NPC card on top, block or not: the writer's earlier prose is in its history and can echo persona text
        after the persona has left the cast. With --no-plan the writer also proposes flags, so `act` calls
        `messages_for` instead."""
        msgs = self.messages_for(player_input, persona_block=persona_prompt_block(self.world, cast_names))
        if self.world.personas:
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n" + PERSONA_RULE}
        return msgs

    def planner_messages(self, player_input: str) -> list[dict]:
        """The planner's whole request. Without personas it is what it always was: the engine state, the writer's history
        and the player's line. With personas it is built from the engine state, the author's data, the player's actions,
        the plans the engine validated and what the engine confirmed: never from the writer's history or reply (the
        writer may echo persona text, and persona text is for the writer only), and never with a persona block."""
        head = [{"role": "system", "content": PLANNER_PROMPT + "\n世界規則：" + self.magic_rule()}]
        if not self.world.personas:
            return head + self.messages_for(player_input)[1:]
        hist = self.planner_history[-2 * self.history_turns:] if self.history_turns else []
        outcome = dump_json(self.last_outcome) if self.last_outcome and self.history_turns else ""
        user = build_turn_message(self.world, player_input, self.turn == 0, recent=self.planner_recent, outcome=outcome)
        return head + hist + [{"role": "user", "content": user}]

    def _record_planner(self, player_input: str, plan: dict, accepted: list[str], cast: set[str]) -> None:
        """Planner-side record of a committed turn (a zone with personas only): the player's action, the plan the engine
        validated, and the outcome it confirmed (flags it established, NPCs that were actually on stage)."""
        names = {n.id: n.name for n in self.world.npcs}
        self.planner_history += [{"role": "user", "content": player_input},
                                 {"role": "assistant", "content": dump_json(plan)}]
        self.planner_recent = " ".join(str(plan.get(k, "")) for k in ("player_intent", "beat"))
        self.last_outcome = {"成立旗標": list(accepted), "實際在場": [names[i] for i in sorted(cast) if i in names]}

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

    def _plan(self, pmsgs: list[dict], notes: list[str]) -> tuple[dict, set[str]] | None:
        """Plan and gatekeep BEFORE the writer sees anything. `pmsgs` is the planner's request. Format problems
        are retried; any flag or cast rejection discards the turn."""
        for _ in range(self.attempts):
            schema = plan_schema(self.world)
            malformed = False
            try:
                plan = normalize_names(self.world, unwrap(self.llm.chat_json(pmsgs, schema, "turn_plan", temperature=0.3)),
                                       ("on_stage",))
            except DuplicateKeyError:
                notes.append("（規劃輸出損壞：JSON 物件含重複的鍵）")
                return None
            except (MalformedResponse, UnusableResponse) as e:  # judge the object that was found, then reject the response
                plan, malformed = normalize_names(self.world, e.candidate, ("on_stage",)), True
            except DECODE_ERRORS:
                plan = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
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
            pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + "規劃格式不正確，請照 schema 重新輸出。"}]
        return None

    def _scene(self, obj: dict) -> tuple[dict, set[str]]:
        """Drop quote-only lines; map names to canonical ids. Returns (turn, ids present)."""
        present = {canonical_speaker(self.world, x).id for x in obj.get("present", [])}
        lines = [{"speaker": d["speaker"], "line": d["line"]} for d in obj.get("dialogue", [])
                 if has_visible_text(clean_line(d["line"]))]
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

    def _left_out(self, flags: list[str], shown: set[str]) -> str | None:
        """Plan mode: the validated stage decides whether a flag holds, but the scene the writer wrote must still show the
        NPCs that flag needs (`npc_present`), as it must on a run without a plan. A `present` that leaves one out
        contradicts the plan: it is prose, rewritten like the magic check's, and the turn is discarded when the attempts
        run out. The writer can already void a turn that way, so persona text gains no say over which flag holds."""
        names = {n.id: n.name for n in self.world.npcs}
        needed = sorted({i for f in flags for i in self.world.rules.get(f, {}).get("npc_present", [])} - shown)
        if not needed:
            return None
        return ("上一段沒有把本回合旗標需要在場的人物寫進場景。請讓他們出現在場景中，並列入 present："
                + dump_json([names.get(i, i) for i in needed]) + "。")

    def act(self, player_input: str, advance: bool = True) -> str:
        if self.llm is None:
            raise RuntimeError("--base-url and --model are required to play; use --dry-run to inspect prompts")
        notes: list[str] = []
        plan, stage = None, None    # stage: the cast the planner was validated for; with a plan it alone decides who is present
        if self.plan:
            planned = self._plan(self.planner_messages(player_input), notes)
            if planned is None:
                return self._discard(notes)
            plan, stage = planned
            cast_names = list(plan.get("on_stage") or [])
            msgs = self.writer_messages(player_input, cast_names)
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n" + dump_json(plan)}
        else:
            cast_names = [n.name for n in speakable(self.world)]
            # The flag proposer must not read persona text: in this mode the writer decides whether a
            # trigger was met, so it gets exactly the request it would get in a zone without personas.
            msgs = self.messages_for(player_input)
        schema = turn_schema(self.world, cast_names, with_flags=not self.plan)
        prev = self.history[-1]["content"] if self.history else ""
        plan_flags = list(plan.get("set_flags") or []) if plan else None
        obj, text, cast, accepted_preview = None, "", set(), []
        for attempt in range(self.attempts):  # retries only for format, prose and transport problems
            raw, malformed, echo = None, False, True        # echo: whether `raw` may be sent back with a retry note
            try:
                raw = normalize_names(self.world, unwrap(self.llm.chat_json(msgs, schema, "turn")), ("present", "dialogue"))
            except DuplicateKeyError:
                notes.append("（敘事輸出損壞：JSON 物件含重複的鍵）")
                return self._discard(notes)
            except MalformedResponse as e:  # judge the inner object, then reject the wrapper
                raw, malformed = normalize_names(self.world, e.candidate, ("present", "dialogue")), True
            except UnusableResponse as e:   # judge what could be decoded, then reject it; it is never repeated to the model
                raw, malformed, echo = normalize_names(self.world, e.candidate, ("present", "dialogue")), True, False
            except DECODE_ERRORS:
                raw = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                continue
            problem = "上一段輸出格式不正確，請照 schema 重新輸出。"
            if isinstance(raw, dict):
                # With a plan the validated stage is the cast; the writer's `present` can only narrow who speaks (a flag
                # that needs someone on stage still needs him in it: `_left_out`). Without a plan the writer's `present`
                # is the only cast there is.
                flag_problems = self._flag_problem(raw, stage if stage is not None else self._ids(raw.get("present", []))[0],
                                                   plan_flags)
                if flag_problems:  # never retried: the rejected outcome gets no second attempt this turn
                    notes.append("⛔ 守門拒絕（" + "、".join(flag_problems) + "），本回合作廢")
                    return self._discard(notes)
                if not malformed and valid_turn(raw, shape_schema(schema)):
                    cand, shown = self._scene(raw)
                    cast = shown if stage is None else stage
                    text = render_turn(cand)
                    problem = self._violation(text, prev)
                    if problem is None:
                        proposals = plan_flags if plan_flags is not None else list(cand.get("set_flags") or [])
                        accepted_preview, _ = self.world.check_flags(proposals, cast=cast)
                        problem = self._left_out(accepted_preview, shown) if stage is not None else None
                    if problem is None:
                        obj = cand
                        break
                else:
                    problem = "上一段輸出不符合 schema（必填欄位、未知欄位、人物名單或選項數），請重新輸出。"
            notes.append("（引擎退回：" + problem.split("。")[0][:60] + "）")
            if attempt + 1 < self.attempts:
                if raw is not None and echo:
                    msgs = msgs + [{"role": "assistant", "content": json.dumps(_jsonable(raw), ensure_ascii=False)}]
                msgs = msgs + [{"role": "user", "content": SEC_NOTE + problem}]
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
        if plan is not None and self.world.personas:
            self._record_planner(player_input, plan, accepted, cast)
        self.turn += 1
        if advance:
            self.world.advance(self.minutes_per_turn)
        return text + ("\n\n" + "\n".join(notes) if notes else "")


# --------------------------------------------------------------------------- audit


# --------------------------------------------------------------------------- CLI

HELP = "指令：/look（不耗時） /wait 分鐘 /time /flags /npcs /quests /quit；其他輸入都是行動，每回合推進 {m} 分鐘。"


def finite_number(text: str) -> float:
    """An argparse type: a number that JSON can carry (`nan`, `inf` and `1e999` would put invalid JSON on the wire)."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("must be a finite number")
    return value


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
        return "\n".join(f"- {safe_line(n.name)}（{safe_line(n.role)}）：{safe_line(routine_now(n, ph) or '—')}"
                         + ("（未登場）" if npc_gates(n, w) else "") for n in w.npcs) or "（無 NPC）"
    if cmd == "/quests":
        return "\n".join(f"- {safe_line(q['任務'])}" for q in quest_board(w)) or "（無任務）"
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
    ap.add_argument("--extra-body", default="{}", help="extra request JSON object, e.g. '{\"top_p\":0.9}' (may not set "
                         + ", ".join(RESERVED_BODY_KEYS) + ")")
    ap.add_argument("--temperature", type=finite_number, default=0.8)
    ap.add_argument("--seed", type=int, default=0,
                    help="seeds the engine's weather only; it is not sent to the model, whose replies vary from run to run")
    ap.add_argument("--start-minute", type=int, default=0)
    ap.add_argument("--minutes-per-turn", type=int, default=5)
    ap.add_argument("--no-plan", action="store_true", help="skip the planning call (the writer proposes flags)")
    args = ap.parse_args(argv)

    if args.audit:
        report, code = run_audit(args.audit, args.strict, limits=ValidationLimits())
        print(report, file=sys.stderr if code == 2 else sys.stdout)
        return code
    if not args.zone:
        ap.error("--zone or --audit is required")
    zone = load_zone(args.zone, args.pack_root, limits=ValidationLimits())
    if zone.errors:
        print("zone does not match the Seed formats; nothing will run:", file=sys.stderr)
        for err in zone.errors:
            print(f"  - {safe_line(err)}", file=sys.stderr)
        return 2
    try:
        extra = parse_extra_body(args.extra_body)
    except ValueError as e:
        ap.error(f"--extra-body: {e}")
    world = World(zone, seed=args.seed, start_minute=args.start_minute)
    try:
        llm = LLM(args.base_url, args.model, resolve_api_key(), args.temperature,
                  extra=extra) if args.base_url and args.model else None
    except ValueError as e:     # the messages of this constructor never quote the value that was wrong
        ap.error(str(e))
    session = Session(world, llm, args.minutes_per_turn, plan=not args.no_plan)
    first = "我剛抵達這裡，先看看四周。"
    if args.dry_run:
        cast = [n.name for n in speakable(world)]
        preview = cast + [n.name for n in world.npcs if n.id in world.personas and n.name not in cast]
        msgs = session.writer_messages(first, preview) if session.plan else session.messages_for(first)
        if session.plan:
            for m in session.planner_messages(first):
                print(f"===== planner/{m['role']} =====\n{display_text(m['content'])}\n")
            print("===== planner response_format =====\n"
                  + display_text(json.dumps(plan_schema(world), ensure_ascii=False, indent=1)))
            placeholder = {"player_intent": "<planner output>", "beat": "<planner output>", "progress": "推進劇情",
                           "on_stage": [], "set_flags": []}
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n"
                        + dump_json(placeholder) + "\n（以上為預覽用的佔位規劃）"}
        if session.plan and preview != cast:
            print("（預覽：人格檔案區塊對所有有人格檔案的 NPC 都印出；實際遊玩時只附本回合登場的 NPC。）\n")
        for m in msgs:       # what is printed is escaped for the terminal; the messages themselves are not touched
            print(f"===== writer/{m['role']} =====\n{display_text(m['content'])}\n")
        print("===== writer response_format（cast = 全部可登場 NPC；實際遊玩時為驗證後的登場名單）=====\n"
              + display_text(json.dumps(turn_schema(world, [n.name for n in speakable(world)], with_flags=not session.plan),
                                        ensure_ascii=False, indent=1)))
        return 0

    print(f"⚡ {safe_line(zone.world_name)} — {safe_line(zone.name)}\n{HELP.format(m=args.minutes_per_turn)}\n")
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
            print(f"\n> {display_text(line)}")
        if line in ("/quit", "/exit"):
            break
        if line == "/look":
            print("\n" + display_text(session.act("我停下來，仔細觀察周圍的環境。", advance=False)))
            continue
        out = handle_command(session, line) if line.startswith("/") else None
        print(display_text(out) if out is not None else "\n" + display_text(session.act(line)))
    return 0


if __name__ == "__main__":
    sys.exit(main())
