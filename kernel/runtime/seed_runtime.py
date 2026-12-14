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
from theseed.world.state import (MAP_SECTION_RE, PLACE_RE, WEATHER_SLOT_MIN, World,  # noqa: E402,F401
                                  canonical_speaker, extract_places, npc_gates, phase_at, routine_now,
                                  speakable, weather_for_slot)
from theseed.llm.client import (BAD_BASE_PARTS, BAD_BASE_URL, DECODE_ERRORS, DEFAULT_MAX_TOKENS,  # noqa: E402,F401
                                RESERVED_BODY_KEYS, THINK_RE, TRANSPORT_ERRORS, UNPARSEABLE_ENDPOINT, _NoRedirect,
                                _shown_host, _split_endpoint, check_extra_body, error_category, parse_extra_body,
                                request_parameters, resolve_api_key, sanitize_endpoint)
from theseed.llm.client import OpenAICompatible as LLM  # noqa: E402,F401  (the name the runtime gave its client)
from theseed.llm.replies import MAX_RESPONSE_DEPTH, _pairs_hook, check_decoded_json, parse_model_json, unwrap  # noqa: E402,F401
from theseed.session import engine as _engine  # noqa: E402
from theseed.session.engine import DISCARDED_TURN, TurnResult  # noqa: E402,F401
from theseed.session.gate import (ATTEMPT_BEFORE_RE, CLAUSE_SPLIT_RE, MAGIC_RE, NEG_BEFORE_RE,  # noqa: E402,F401
                                  PROGRESS_VALUES, SCHEMA_LEAK_RE, _names_array, _str_list, clean_choices, clean_line,
                                  magic_violations, matches_schema, normalize_names, plan_schema, render_turn,
                                  shape_schema, too_similar, turn_schema, valid_plan, valid_turn)
from theseed.session.prompts import (MAGIC_RULES, PERSONA_RULE, PLANNER_PROMPT, SYSTEM_RULES,  # noqa: E402,F401
                                     WRITER_FLAG_RULE, _first_blockquote, build_turn_message, cast_personas,
                                     npc_roster, persona_prompt_block, quest_board, scene_state,
                                     settable_flag_descriptions)


class Session(_engine.Session):
    """The session as this file has always had it: `minutes_per_turn` and `history_turns` can be given by position, and
    `act` returns the text the player is shown (`TurnResult.render()`); `theseed.session.Session` returns the TurnResult."""

    def __init__(self, world: World, llm, minutes_per_turn: int = 5, history_turns: int = 6, plan: bool = True,
                 attempts: int = 2):
        super().__init__(world, llm, plan=plan, attempts=attempts, history_turns=history_turns,
                         minutes_per_turn=minutes_per_turn)

    def act(self, player_input: str, advance: bool = True) -> str:
        return super().act(player_input, advance=advance).render()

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
        preview = session.preview(first)
        if preview["planner"] is not None:
            for m in preview["planner"]["messages"]:
                print(f"===== planner/{m['role']} =====\n{display_text(m['content'])}\n")
            print("===== planner response_format =====\n"
                  + display_text(json.dumps(preview["planner"]["schema"], ensure_ascii=False, indent=1)))
        if preview["note"]:
            print(preview["note"] + "\n")
        for m in preview["writer"]["messages"]:    # what is printed is escaped for the terminal; the messages are not touched
            print(f"===== writer/{m['role']} =====\n{display_text(m['content'])}\n")
        print("===== writer response_format（cast = 全部可登場 NPC；實際遊玩時為驗證後的登場名單）=====\n"
              + display_text(json.dumps(preview["writer"]["schema"], ensure_ascii=False, indent=1)))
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
