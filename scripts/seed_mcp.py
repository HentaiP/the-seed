#!/usr/bin/env python3
"""
The Seed — MCP stdio server (stdlib, PyYAML and markdown-it-py only): the command line.

Serves The Seed's specs and templates to any MCP-capable coding agent and lets it run a write → validate → fix loop for
new zones, entirely offline. The server is `theseed.mcp` (sdk/python/theseed-mcp): the tools in `theseed.mcp.tools`, the
JSON-RPC transport and the signals in `theseed.mcp.stdio`. This file is its command, kept where it always was so that
the commands below work from a checkout as they are, with nothing installed; once the SDK is installed, `seed-mcp` is
the same command. The templates and specs it serves are this checkout's.

    python scripts/seed_mcp.py --root .
    python scripts/test_seed_mcp.py
"""

from __future__ import annotations

import sys
from pathlib import Path

# The server writes nothing outside its private temp dir, including no bytecode caches.
sys.dont_write_bytecode = True

# The SDK packages live in sdk/python/*/src: they are put on the path so this file runs from a checkout as it is.
_SDK = Path(__file__).resolve().parents[1] / "sdk" / "python"
for _src in sorted(_SDK.glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.mcp import tools as _tools  # noqa: E402

_tools.REPO_DIR = Path(__file__).resolve().parent.parent      # the checkout that holds this script, never --root

from theseed.core.text import bounded_repr  # noqa: E402,F401

from theseed.fs.scratch import (_CREATE_FLAGS, create_scratch, _DIR_FLAGS, _empty_directory, _FD_FLAGS,  # noqa: E402,F401
                                fs_support_problem, make_dir_at, MOVED_SCRATCH, _NO_FD_OPS, _open_error,
                                open_temp_parent, reopen, _same_object, Scratch, _SCRATCH_DIR_MODE,
                                _SCRATCH_FILE_MODE, ScratchError, temp_parent_candidates, TEMP_PARENT_DEFAULTS,
                                trust_problem, write_file_at)
from theseed.mcp.termination import (_exit_on_signal, _hold, _release, TerminationSignal)  # noqa: E402,F401
from theseed.mcp.tools import (audit_truncation_header, AVATAR_ID_RE, AVATAR_KEYS, AVATAR_REQUIRED, AVATAR_SCHEMA,  # noqa: E402,F401
                               build_result, cap_errors, check_avatar, check_packet, check_scaffold_inputs,
                               SCRATCH_UNAVAILABLE,
                               check_zone_relpath, _checkout, clean_relpath, clip_bytes, clip_chars, clip_text,
                               COMBAT_LEVEL_RANGE, describe_names, DISPLAY_NAME_MAX, HEIGHT_RANGE, input_schema,
                               INSTRUCTIONS, INTEGRITY_RE, LIMITS, MARKER_RESERVE_BYTES, MAX_AUDIT_ZONES,
                               MAX_DIAGNOSTIC_BYTES, MAX_ECHO_CHARS, MAX_ERROR_ENTRY_CHARS, MAX_ERRORS,
                               MAX_FILE_BYTES, MAX_FILES, MAX_LISTED_NAMES, MAX_MESSAGE_BYTES, MAX_NAME_ECHO_CHARS,
                               MAX_PATH_LENGTH, MAX_REPO_FILE_BYTES, MAX_RESULT_BYTES, MAX_RESULT_TEXT_BYTES,
                               MAX_SKILL_NAME, MAX_SKILLS, MAX_TEMPLATE_ENTRIES, MAX_TEMPLATE_NAME_LENGTH,
                               MAX_TITLE_CHARS, MAX_TITLES, MAX_TOTAL_BYTES, NAME_PART_RE, OMISSION_PREFIX,
                               output_schema, PACKET_SCHEMA_ID, _printable, private_scratch, read_repo_text,
                               read_template, refusal, replace_line, replace_once, RESULT_TOO_LARGE,
                               sanitize_structure, sanitize_text, SeedTools, serialized_size, _skill_map,
                               SKILL_RANGE, _SKILLS, SPECS, StartupError, _string_array, template_description,
                               TEMPLATE_HINTS, template_names, _text, TEXT_FIELD_MAX, Tool, tool_failure, ToolError,
                               TRUNCATION_MARKER, utf8_len, windows_device_stem, WINDOWS_DEVICE_STEMS, yaml_str,
                               ZONE_EMPTY, ZONE_FILE_PATTERN, ZONE_FILE_RE, ZONE_ID_PATTERN, ZONE_ID_RE, ZONE_OUTPUT,
                               ZONE_OUTPUT_REQUIRED, zone_summary, zone_text)
from theseed.mcp.stdio import (BATCH_PROTOCOL_VERSION, _BatchGate, DEFAULT_PROTOCOL_VERSION, encode_message,  # noqa: E402,F401
                               install_termination_handlers, main, MAX_BATCH_ITEMS, MAX_BATCH_MEMBERS,
                               MAX_BATCH_RESPONSE_BYTES, MAX_REQUEST_BYTES,
                               _NonFiniteNumber, OPTIONAL_ID_PROTOCOL_VERSION, OVERSIZE, _Oversize, _reject_constant,
                               rpc_error, RpcError, SeedServer, SERVER_NAME, SERVER_VERSION,
                               SUPPORTED_PROTOCOL_VERSIONS, _SURROGATE_RE, unwritable_reason, _valid_id)

if __name__ == "__main__":
    sys.exit(main())
