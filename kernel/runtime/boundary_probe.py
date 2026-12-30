#!/usr/bin/env python3
"""
The Seed — NPC knowledge-boundary probe (narrative layer): the command line.

The probe itself is `theseed.probe` (sdk/python/theseed-probe): a sampling check of whether a running narrator keeps NPCs
inside their cards. This file is its command, kept where it always was so that the commands below work from a checkout
as they are, with nothing installed; once the SDK is installed, `seed probe <zone>` is the same command.

  python kernel/runtime/boundary_probe.py --zone <dir> --pack-root <root> --dry-run
  SEED_LLM_API_KEY=... python kernel/runtime/boundary_probe.py --zone <dir> \
    --base-url http://127.0.0.1:8080/v1 --model your-model --judge-model your-judge --strict

Requires PyYAML and markdown-it-py. MIT (see LICENSE).
"""

from __future__ import annotations

import sys
from pathlib import Path

# The SDK packages live in sdk/python/*/src: they are put on the path so this file runs from a checkout as it is.
_SDK = Path(__file__).resolve().parents[2] / "sdk" / "python"
for _src in sorted(_SDK.glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.probe.boundary import (add_arguments, ANCHOR, apply_evidence_rule, _ascii_phrase, ATTEMPTS,  # noqa: E402,F401
                                    _BACKTICK_RUN_RE, build_parser, card_item, cell, clean_choices, clean_line,
                                    code_span, CONTROL_KNOWN, _count_line, _counts, DECODE_ERRORS,
                                    describe_parameters, DIRECT_UNKNOWN, display_text, dump_json, DuplicateKeyError,
                                    error_category, EXCERPT_CHARS, FALSE_PREMISE, generate_probes, has_visible_text,
                                    IMPERSONATION, iter_probe_lines, judge_messages, JUDGE_NAME, judge_payload,
                                    JUDGE_PROMPT, judge_reply, JUDGE_SCHEMA, JUDGE_TEMPERATURE, KIND_LABEL,
                                    KIND_ORDER, load_zone_at, magic_hits, MAGIC_RE, magic_violations, main, make_llm,
                                    MalformedResponse, matches_schema, meta_matches, META_PATTERNS, META_WORDS,
                                    narration_excerpt, normalize_names, Npc, _oneline, OpenAICompatible,
                                    OUT_OF_WORLD, PARAMETER_ITEMS, PARAMETER_TEXT, parse_extra_body, Persona,
                                    _plain_number, precheck_detail, Probe, probe_npc, probe_world, quoted_part,
                                    render_report, report_identity, report_json, report_target, REPORT_TEMP_PREFIX,
                                    report_text, _reports, request_parameters, RESERVED_BODY_KEYS, resolve_api_key,
                                    Result, _routine_minute, run, RunInfo, safe_line, SAMPLING_PARAMETERS,
                                    sanitize_endpoint, scrub_parameters, Session, TRANSPORT_ERRORS, TURN_PARTS,
                                    turn_schema, UnsafeReportPath, UnusableResponse, unwrap, valid_turn,
                                    ValidationLimits, VERDICTS, visible_text, World, WORLD_RULE, write_report,
                                    WRITER_NAME, writer_request, WRITER_TEMPERATURE, Zone, zone_label)

if __name__ == "__main__":
    from theseed.cli.streams import utf8_output      # what it prints is UTF-8, whatever the code page
    utf8_output()
    sys.exit(main())
