#!/usr/bin/env python3
"""
The Seed — Kernel runtime reference implementation (narrative layer): the command line.

KERNEL_SPEC §4 defines structured world flags and NPC knowledge boundaries;
§3 lets each world choose its ruleset, including `ruleset.magic_system`.
The runtime that implements them is The Seed SDK (sdk/python): world packs are
parsed and validated by `theseed.pack`, the world state is `theseed.world`, the
turn engine `theseed.session`, the model client `theseed.llm`, all reading
through `theseed.fs`. This file is the runtime's command, kept where it always
was so that the commands below work from a checkout as they are, with nothing
installed; it also still offers every name it used to define, so code that
imports it keeps working. Once the SDK is installed, `seed audit`, `seed play`
and `seed preview` are the same command.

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

Requires PyYAML and markdown-it-py. MIT (see LICENSE).
"""

from __future__ import annotations

import sys
from pathlib import Path

try:
    import markdown_it  # noqa: F401
    import yaml  # noqa: F401
except ImportError:  # pragma: no cover
    sys.exit("seed_runtime needs PyYAML and markdown-it-py: pip install pyyaml \"markdown-it-py>=4.3,<5\"")

# The SDK packages live in sdk/python/*/src: they are put on the path so this file runs from a checkout as it is.
_SDK = Path(__file__).resolve().parents[2] / "sdk" / "python"
for _src in sorted(_SDK.glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

try:
    import theseed.pack.places  # noqa: F401 - an older markdown-it-py is refused by name
except ImportError as _too_old:
    sys.exit(f"seed_runtime: {_too_old}")

from theseed.core.errors import BudgetSpent, DuplicateKeyError, MalformedResponse, UnusableResponse, WrappedTooDeep  # noqa: E402,F401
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
from theseed.session.engine import DISCARDED_TURN, SERVICE_UNAVAILABLE_TURN, TurnResult  # noqa: E402,F401
from theseed.session.gate import (ATTEMPT_BEFORE_RE, CLAUSE_SPLIT_RE, MAGIC_RE, NEG_BEFORE_RE,  # noqa: E402,F401
                                  PROGRESS_VALUES, SCHEMA_LEAK_RE, _names_array, _str_list, clean_choices, clean_line,
                                  magic_violations, matches_schema, normalize_names, plan_schema, render_turn,
                                  shape_schema, too_similar, turn_schema, valid_plan, valid_turn)
from theseed.session.prompts import (MAGIC_RULES, PERSONA_RULE, PLANNER_PROMPT, SYSTEM_RULES,  # noqa: E402,F401
                                     WRITER_FLAG_RULE, _first_blockquote, build_turn_message, cast_personas,
                                     npc_roster, persona_prompt_block, quest_board, scene_state,
                                     settable_flag_descriptions)
from theseed.cli.runtime import (FIRST_ACTION, HELP, build_parser, finite_number, handle_command, main,  # noqa: E402,F401
                                 run)


class Session(_engine.Session):
    """The session as this file has always had it: `minutes_per_turn` and `history_turns` can be given by position, and
    `act` returns the text the player is shown (`TurnResult.render()`); `theseed.session.Session` returns the TurnResult."""

    def __init__(self, world: World, llm, minutes_per_turn: int = 5, history_turns: int = 6, plan: bool = True,
                 attempts: int = 2):
        super().__init__(world, llm, plan=plan, attempts=attempts, history_turns=history_turns,
                         minutes_per_turn=minutes_per_turn)

    def act(self, player_input: str, advance: bool = True) -> str:
        return super().act(player_input, advance=advance).render()


if __name__ == "__main__":
    sys.exit(main())
