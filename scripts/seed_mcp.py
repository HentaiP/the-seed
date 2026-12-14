#!/usr/bin/env python3
"""
The Seed — MCP stdio server (stdlib + PyYAML only).

Serves The Seed's specs and templates to any MCP-capable coding agent and lets it
run a write → validate → fix loop for new zones, entirely offline.

Transport
---------
Newline-delimited JSON-RPC 2.0 on stdin/stdout (one JSON object per line). Logs and
diagnostics go to stderr only; stdout carries protocol messages and nothing else.
Supported methods: initialize, notifications/initialized, ping, tools/list, tools/call.
Oversized lines, malformed JSON and requests that cannot be represented as UTF-8 JSON
(unpaired surrogates, NaN/Infinity, bottomless nesting) are rejected without stopping the loop.

Two things depend on the protocol version the session negotiated. Batch arrays: 2025-03-26
requires receivers to accept them, so in such a session a non-empty array is processed member by
member and answered with an array (a member that is a notification gets nothing, a member that
cannot be used gets its own error, and one bad member never discards the answers to the others);
every other session (and any session that has not negotiated yet) gets -32600. Error responses
whose id cannot be known: the 2025-11-25 schema makes the id optional but not null, so that
session omits the member; everywhere else it is `"id": null`. `params.task` on a request is
ignored: no `tasks` capability is declared, and the 2025-11-25 task rules say a receiver without
it processes the request normally.

Trust boundary
--------------
`--root` is the trusted pack root (default: the current directory). Every path argument
is a path relative to that root: absolute paths, `..`, NUL bytes and backslashes are
refused, and the path must stay inside the root.

Containment is enforced on descriptors, not on names. At startup the server opens the root
and the repository checkout once (`O_DIRECTORY`), checks them with `fstat`, keeps both
descriptors for its whole life and closes them on shutdown; no request ever reopens either
one by pathname (each opens "." relative to the retained descriptor), so replacing the root or one of its ancestors afterwards cannot change which
directory is trusted. Every file and directory a request reads is opened by resolving its
*complete* relative path from that descriptor: with `openat2(RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS)`
where the kernel has it, and otherwise by descending one component at a time with
`O_NOFOLLOW|O_NONBLOCK` and then walking `..` back up to the root descriptor, comparing the
identity of every directory with the one that was opened on the way down (a directory that was
moved out of the tree while it was being read is found by that, and anything that cannot be
shown to lie below the root is refused). A descriptor that was opened earlier is only ever used
to list a directory, never as the place the next name is resolved from. Each opened descriptor's
type is checked with `fstat()` before anything is read, and the bytes that get validated are the
bytes read back from those descriptors: what the validator sees is a private snapshot of what was
opened. Directories are enumerated with `os.scandir()` on the descriptor and every entry visited
is charged to a budget before it is looked at. The repository's own `templates/` and specs are
read the same way, anchored at the checkout that holds this script, never at `--root`. The server
never opens a socket and never spawns a process.

This layer needs POSIX descriptor-relative operations (`dir_fd=`, `O_NOFOLLOW`, `scandir` on a
descriptor). The server checks for them before it touches the filesystem and, on a platform
without them, refuses to start (exit status 2, one line on stderr) instead of degrading.

Writes
------
Everything is written into a private temporary directory that is removed when the call ends,
including when the call fails or the process is asked to stop with SIGTERM or SIGHUP (exit status
143 or 129; SIGINT unwinds as well, but is never held back). SIGTERM and SIGHUP are held back only
while that directory is created and removed (so the two steps cannot be cut in half); the guarantee
does not cover SIGKILL, a power loss, or a filesystem that refuses the removal (that is reported on
stderr and the directory stays). `validate_zone_files` writes the caller's file
contents there; `validate_zone` and `audit_pack` write the snapshot they validate there.

The scratch directory is anchored the same way the source tree is. Its parent is chosen
explicitly (`TMPDIR` when set, which must be an absolute path and gets no fallback; otherwise
`/tmp`, `/var/tmp`, `/usr/tmp`; never the current directory) and has to be trusted: owned by the
server's user or root, and not writable by group or others unless it is sticky. The parent and
the scratch directory are opened once and pinned; every directory and file below it is created
relative to a descriptor (`mkdir` with `dir_fd`, `O_CREAT|O_EXCL|O_NOFOLLOW`, written through
`os.fdopen` on that very descriptor), so renaming the scratch directory or one of its ancestors
while a call runs cannot redirect a write. The runtime still reads the snapshot by path, so the
path is checked against the pinned directory before and after validation and a call whose scratch
directory moved is refused; removal also goes through the descriptor, which is how a directory
that was moved away is still emptied. A scratch directory inside the audited tree is skipped by
identity.

    python scripts/seed_mcp.py --root .
    python scripts/test_seed_mcp.py
"""

from __future__ import annotations

import argparse
import contextlib
import errno
import json
import math
import os
import re
import secrets
import signal
import stat
import sys
import traceback
import types
import weakref
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REPO_DIR = Path(__file__).resolve().parent.parent
RUNTIME_DIR = REPO_DIR / "kernel" / "runtime"

# The server writes nothing outside its private temp dir, including no bytecode caches.
sys.dont_write_bytecode = True

if str(RUNTIME_DIR) not in sys.path:
    sys.path.insert(0, str(RUNTIME_DIR))
import seed_runtime as runtime  # noqa: E402  (the reference implementation next door)

# --------------------------------------------------------------------------- constants

SERVER_NAME = "the-seed"
SERVER_VERSION = "1.0.0"
SUPPORTED_PROTOCOL_VERSIONS = ("2025-11-25", "2025-06-18", "2025-03-26")
DEFAULT_PROTOCOL_VERSION = SUPPORTED_PROTOCOL_VERSIONS[0]
BATCH_PROTOCOL_VERSION = "2025-03-26"        # requires receivers to accept JSON-RPC batches
OPTIONAL_ID_PROTOCOL_VERSION = "2025-11-25"  # its error schema: id is optional, never null

MAX_REQUEST_BYTES = 1_048_576      # one JSON-RPC line, terminator not counted
MAX_RESULT_BYTES = 262_144         # one serialized tool result (content + structuredContent)
MAX_RESULT_TEXT_BYTES = MAX_RESULT_BYTES // 2     # text that a result carries twice
MAX_MESSAGE_BYTES = 4_096          # one error message, after clipping
MAX_DIAGNOSTIC_BYTES = 32_768      # all error strings of one result together
MAX_ERROR_ENTRY_CHARS = 400        # one error string (and never more than MAX_MESSAGE_BYTES)
MAX_BATCH_ITEMS = 16               # requests one batch gets to run (2025-03-26 sessions only); more get an error each
MAX_LISTED_NAMES = 8               # user-supplied names quoted in one message
MAX_NAME_ECHO_CHARS = 40           # characters of each of them
MAX_ECHO_CHARS = 200               # user input echoed back inside a message
MAX_FILES = 64                     # validate_zone_files
MAX_FILE_BYTES = 262_144
MAX_TOTAL_BYTES = 2_097_152        # 2 MiB, world_pack included (Spec B)
MAX_ERRORS = 200                   # errors[] in one structured result, the omission marker included
MARKER_RESERVE_BYTES = 160         # room kept for that marker inside MAX_DIAGNOSTIC_BYTES
MAX_AUDIT_ZONES = 500              # audit_pack stops collecting zones at this many
MAX_PATH_LENGTH = 512              # path arguments (also the schema maxLength)
MAX_TEMPLATE_NAME_LENGTH = 128     # get_template name (also the schema maxLength)
MAX_ZONE_SNAPSHOT_ENTRIES = 2_048  # files and directories copied for one zone
MAX_ZONE_SNAPSHOT_BYTES = 8_388_608
MAX_AUDIT_SNAPSHOT_ENTRIES = 20_000   # entries *visited*, whatever they are and whether or not they are copied
MAX_AUDIT_SNAPSHOT_BYTES = 67_108_864
MAX_SNAPSHOT_FILE_BYTES = 1_048_576
MAX_SNAPSHOT_DEPTH = 32            # directory levels below the audited target
MAX_TEMPLATE_ENTRIES = 1_024       # entries visited in templates/
MAX_TITLES = 64                    # nexus_convert: keeps a packet bounded
MAX_TITLE_CHARS = 200
TRUNCATION_MARKER = "\n…（內容超過上限，已截斷）"
OMISSION_PREFIX = "…另有 "           # starts the last errors[] entry when some errors are not listed
TEMP_PARENT_DEFAULTS = ("/tmp", "/var/tmp", "/usr/tmp")   # tried in this order only when TMPDIR is unset
RESULT_TOO_LARGE = ("the result would exceed the 256 KiB response budget; "
                    "narrow the request and call the tool again")

#: YAML and reference-analysis budgets handed to the runtime. The runtime's own command line
#: passes none of these, so `seed_runtime.py --audit` behaves exactly as before.
LIMITS = runtime.ValidationLimits()

#: relpaths accepted by validate_zone_files: the files a zone may contain (the patterns also go into the
#: input schemas, so they are written in the dialect both Python and JSON Schema read).
ZONE_FILE_PATTERN = r"(?:README\.md|environment\.yaml|(?:npcs|quests)/[a-z0-9][a-z0-9-]{0,63}\.md)"
ZONE_ID_PATTERN = r"[a-z0-9][a-z0-9-]{0,31}"
ZONE_FILE_RE = re.compile(r"\A" + ZONE_FILE_PATTERN + r"\Z")
ZONE_ID_RE = re.compile(r"\A" + ZONE_ID_PATTERN + r"\Z")
NAME_PART_RE = re.compile(r"[^a-z0-9_]")

#: Windows reads these stems as devices, with any extension: they must never name a written file.
WINDOWS_DEVICE_STEMS = frozenset(
    {"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)} | {f"LPT{i}" for i in range(1, 10)})

#: get_spec allowlist: public name -> path inside the repository checkout.
SPECS = {
    "KERNEL_SPEC": "kernel/KERNEL_SPEC.md",
    "CORE_MECHANICS_SPEC": "systems/CORE_MECHANICS_SPEC.md",
    "NEXUS_PROTOCOL": "nexus/NEXUS_PROTOCOL.md",
    "RUNTIME_README": "kernel/runtime/README.md",
    "WORLD_PACK_SCHEMA": "kernel/world-pack.schema.yaml",
    "SENSORY_BUS_SCHEMA": "kernel/sensory-bus.schema.yaml",
    "COMBAT_PHYSICS_SCHEMA": "kernel/combat-physics.schema.yaml",
    "AI_COLLABORATION": "AI_COLLABORATION.md",
}

#: One-line descriptions for templates that carry no markdown heading.
TEMPLATE_HINTS = {
    "world-pack.yaml": "世界包 manifest：topology／ruleset／nexus_compatibility",
    "environment.yaml": "五感環境（sensory bus）：氣溫、天候、聲景、觸感、氣味",
}

INSTRUCTIONS = (
    "The Seed 世界包工具伺服器：唯讀規格與範本、離線的區域驗證。"
    "所有路徑都相對於 --root 指定的世界包根目錄；不連網、不執行外部程式，"
    "validate_zone／validate_zone_files／audit_pack 只會寫入私有暫存目錄（呼叫結束即刪除）。"
    "建議流程：get_spec／get_template 讀規格 → scaffold_zone 取得起點 → "
    "validate_zone_files 在寫入磁碟前驗證 → 依 errors 修正 → 寫檔後用 validate_zone 與 audit_pack 複驗。"
)


# --------------------------------------------------------------------------- errors


class ToolError(Exception):
    """A tool-level failure. Reported as an isError result, never as a JSON-RPC error."""


class StartupError(Exception):
    """The server cannot start (unsupported platform, unusable --root or checkout)."""


class RpcError(Exception):
    """A protocol-level failure, reported as a JSON-RPC error object."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class TerminationSignal(BaseException):
    """Raised by the SIGTERM handler so `with` blocks can clean up.

    A BaseException on purpose: no `except Exception`, `except SystemExit` or `except OSError`
    anywhere in the server or in the runtime it calls may turn "the supervisor asked us to
    stop" into an ordinary tool error.
    """

    def __init__(self, signum: int):
        super().__init__(f"terminated by signal {signum}")
        self.signum = signum
        self.code = 128 + signum


def rpc_error(req_id, code: int, message: str, *, omit_null_id: bool = False) -> dict:
    """A JSON-RPC error response.

    JSON-RPC 2.0 wants `"id": null` when the id cannot be known; the 2025-11-25 MCP schema makes
    the member optional and forbids null, so a session that negotiated it passes `omit_null_id`.
    """
    error = {"code": code, "message": message}
    if req_id is None and omit_null_id:
        return {"jsonrpc": "2.0", "error": error}
    return {"jsonrpc": "2.0", "id": req_id, "error": error}


def _valid_id(value: Any) -> bool:
    """JSON-RPC ids this server accepts: a string or an integer (bool is not an integer here)."""
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


_SURROGATE_RE = re.compile("[\ud800-\udfff]")


class _NonFiniteNumber(ValueError):
    """`NaN`, `Infinity` and `-Infinity` are not JSON, so json.loads has to refuse them."""


def _reject_constant(name: str):
    raise _NonFiniteNumber(f"{name} is not a JSON number")


def unwritable_reason(value: Any) -> str | None:
    """Why `value` (parsed from one request line) cannot be written back as UTF-8 JSON; None when it can.

    That is a lone surrogate escape (json.loads has already joined the escaped pairs, so one that is left
    is unpaired) in a string or a key, or a number that is not finite (`1e999`). Iterative: a deeply
    nested request must not recurse.
    """
    stack = [value]
    while stack:
        item = stack.pop()
        if isinstance(item, str):
            if _SURROGATE_RE.search(item):
                return "an unpaired surrogate escape"
        elif isinstance(item, float):
            if not math.isfinite(item):
                return "a number that is not finite (NaN or Infinity)"
        elif isinstance(item, dict):
            stack.extend(item)
            stack.extend(item.values())
        elif isinstance(item, list):
            stack.extend(item)
    return None


def encode_message(payload: dict | list, *, omit_null_id: bool = False) -> bytes:
    """One stdout line: UTF-8 JSON (an object, or an array for a batch) plus LF. Never raises."""
    for ensure_ascii in (False, True):
        try:
            text = json.dumps(payload, ensure_ascii=ensure_ascii, allow_nan=False,
                              separators=(",", ":"))
            return text.encode("utf-8") + b"\n"
        except (TypeError, ValueError, UnicodeEncodeError):
            continue
    fallback = rpc_error(None, -32603, "internal error: response is not valid JSON",
                         omit_null_id=omit_null_id)
    return json.dumps(fallback, separators=(",", ":")).encode("ascii") + b"\n"


# --------------------------------------------------------------------------- helpers


def sanitize_text(text: Any) -> str:
    """Valid UTF-8 text: an unpaired surrogate becomes `?` instead of raising later.

    Text that is already sound is returned as it is (the same object).
    """
    if not isinstance(text, str):
        text = str(text)
    try:
        text.encode("utf-8")
        return text
    except UnicodeEncodeError:
        return text.encode("utf-8", "replace").decode("utf-8")


def sanitize_structure(value: Any) -> Any:
    """A copy of a JSON-shaped value in which every string (keys included) is valid UTF-8.

    A file name is whatever bytes the filesystem holds, and Python decodes the ones that are not text
    into lone surrogates; they would reach a result through a quest id, a path in an error and so on.
    This is the one place that makes sure none of them can make serialization raise. Iterative, so a
    payload never recurses.
    """
    if isinstance(value, str):
        return sanitize_text(value)
    if not isinstance(value, (dict, list)):
        return value
    root: Any = {} if isinstance(value, dict) else []
    stack = [(value, root)]
    while stack:
        source, target = stack.pop()
        entries = source.items() if isinstance(source, dict) else enumerate(source)
        for key, item in entries:
            if isinstance(item, (dict, list)):
                clean: Any = {} if isinstance(item, dict) else []
                stack.append((item, clean))
            else:
                clean = sanitize_text(item) if isinstance(item, str) else item
            if isinstance(target, dict):
                target[sanitize_text(key) if isinstance(key, str) else key] = clean
            else:
                target.append(clean)
    return root


def clip_chars(text: str, limit: int) -> str:
    """Cut to `limit` characters with a visible marker (no exception, ever)."""
    return text if len(text) <= limit else text[:limit] + "…"


def clip_bytes(text: str, limit: int, marker: str = "…") -> str:
    """At most `limit` UTF-8 bytes, cut on a character boundary; the marker (counted) says it was cut."""
    raw = sanitize_text(text).encode("utf-8")
    if len(raw) <= limit:
        return raw.decode("utf-8")
    room = max(0, limit - len(marker.encode("utf-8")))
    return raw[:room].decode("utf-8", errors="ignore") + marker


def describe_names(names, limit: int = MAX_LISTED_NAMES, width: int = MAX_NAME_ECHO_CHARS) -> str:
    """A short, bounded rendering of user-supplied names (a request can hold thousands of them)."""
    ordered = sorted(names, key=str)
    shown = [bounded_repr(name, width) for name in ordered[:limit]]
    hidden = len(ordered) - len(shown)
    return "[" + ", ".join(shown) + (f", … and {hidden} more" if hidden else "") + "]"


def bounded_repr(value: Any, limit: int = MAX_ECHO_CHARS) -> str:
    """repr() of user input, cut before it can inflate a message."""
    if isinstance(value, str):
        return repr(value[:limit])[:-1] + ("…'" if len(value) > limit else "'")
    try:
        text = repr(value)
    except (RecursionError, ValueError):
        return f"<{type(value).__name__}>"
    return text if len(text) <= limit else text[:limit] + "…"


def utf8_len(text: str) -> int:
    """Byte count of `text`; unpaired surrogates are counted as the replacement character."""
    return len(sanitize_text(text).encode("utf-8"))


def clip_text(text: str, limit: int = MAX_RESULT_TEXT_BYTES) -> tuple[str, bool]:
    """(text, truncated) — cut to `limit` UTF-8 bytes with a visible marker."""
    text = sanitize_text(text)
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    budget = max(0, limit - len(TRUNCATION_MARKER.encode("utf-8")))
    return raw[:budget].decode("utf-8", errors="ignore") + TRUNCATION_MARKER, True


def cap_errors(errors: list[str], limit: int = MAX_ERRORS,
               max_bytes: int = MAX_DIAGNOSTIC_BYTES, total: int | None = None) -> list[str]:
    """Bound an unbounded error list: at most `limit` entries and `max_bytes` UTF-8 bytes in all.

    When something is left out, the last entry (counted in both limits) says how much. `total` is how
    many errors there really are when the list given is only the part the runtime kept (see
    Diagnostics): the marker then counts the ones the runtime never listed as well.
    """
    total = max(len(errors), total or 0)
    clipped = [clip_bytes(clip_chars(sanitize_text(error), MAX_ERROR_ENTRY_CHARS), MAX_MESSAGE_BYTES)
               for error in errors[:limit]]
    sizes = [len(text.encode("utf-8")) for text in clipped]
    if total <= limit and len(errors) == total and sum(sizes) <= max_bytes:
        return clipped
    kept: list[str] = []
    used = 0
    for text, size in zip(clipped, sizes):
        if len(kept) >= limit - 1 or used + size > max_bytes - MARKER_RESERVE_BYTES:
            break
        kept.append(text)
        used += size
    kept.append(f"{OMISSION_PREFIX}{total - len(kept)} 個錯誤未列出（共 {total} 個）")
    return kept


def serialized_size(obj: Any) -> int:
    """UTF-8 bytes of the compact JSON of `obj` (an estimate that cannot raise: a stray surrogate counts as `?`)."""
    return len(json.dumps(obj, ensure_ascii=False, separators=(",", ":")).encode("utf-8", "replace"))


def tool_failure(tool: "Tool", message: str) -> dict:
    """An isError result: the message and the empty payload of `tool`, bounded in UTF-8 bytes."""
    text = clip_bytes(message, MAX_MESSAGE_BYTES)
    structured = dict(tool.empty, ok=False, error=text)
    if tool.failure_field:                  # e.g. audit_pack: the report field says why nothing ran
        structured[tool.failure_field] = text
    return {"content": [{"type": "text", "text": text}],
            "structuredContent": structured, "isError": True}


def audit_truncation_header(failed: int) -> str:
    """The first line of a cut audit report: how many failed blocks the complete one holds."""
    return f"（報告已截斷；完整報告共 {failed} 個失敗區塊）\n"


def build_result(tool: "Tool", structured: dict, text: str,
                 is_error: bool | None = None) -> dict:
    """One tool result, with the serialized size enforced in a single place.

    `content[0].text` and `structuredContent` describe the same thing, so when the pair is over
    budget both copies shrink together. A structured payload that is over budget on its own
    degrades to a bounded tool error rather than an oversized packet. Every string in the result is
    made valid UTF-8 first, so nothing that came from a file name can break the size accounting.
    """
    text = sanitize_text(text)
    structured = sanitize_structure(structured)
    if is_error is None:
        is_error = not bool(structured.get("ok"))
    result = {"content": [{"type": "text", "text": text}],
              "structuredContent": structured, "isError": is_error}
    if serialized_size(result) <= MAX_RESULT_BYTES:
        return result
    # The same text is often carried twice (content[0].text and one string field of the
    # structured payload): both copies shrink together so the result keeps describing one thing.
    duplicate_key = next((key for key, value in structured.items()
                          if isinstance(value, str) and value is text), None)
    if duplicate_key is None:
        duplicate_key = next((key for key, value in structured.items()
                              if isinstance(value, str) and value == text and len(value) > 1024), None)
    skeleton = {"content": [{"type": "text", "text": ""}],
                "structuredContent": ({**structured, duplicate_key: ""}
                                      if duplicate_key else structured),
                "isError": is_error}
    overhead = serialized_size(skeleton)
    copies = 2 if duplicate_key else 1
    limit = max(0, (MAX_RESULT_BYTES - overhead - 256) // copies)
    for _ in range(12):              # each pass shrinks the estimate; 12 is far more than needed
        if limit < 64:
            break
        clipped, truncated = clip_text(text, limit)
        shrunk = dict(structured)
        if duplicate_key:
            shrunk[duplicate_key] = clipped
        if truncated and "truncated" in shrunk:
            shrunk["truncated"] = True
        candidate = {"content": [{"type": "text", "text": clipped}],
                     "structuredContent": shrunk, "isError": is_error}
        size = serialized_size(candidate)
        if size <= MAX_RESULT_BYTES:
            return candidate
        # Escapes (newlines, quotes, multibyte sequences) are counted too, so the byte budget
        # of the clipping step is only a first estimate: shrink proportionally and try again.
        limit = min(limit - 64, int(limit * MAX_RESULT_BYTES / size))
    return tool_failure(tool, RESULT_TOO_LARGE)


def clean_relpath(value: Any, field: str = "path", *, allow_root: bool = False) -> str:
    """Reject anything that is not a plain relative path below the pack root."""
    if not isinstance(value, str):
        raise ToolError(f"{field} must be a string")
    if value == "." and allow_root:
        return "."
    if not value:
        raise ToolError(f"{field} must not be empty")
    if "\x00" in value:
        raise ToolError(f"{field} must not contain NUL bytes")
    if "\\" in value:
        raise ToolError(f"{field} must use '/' as the separator; backslashes are refused")
    if value.startswith("/") or value.startswith("~"):
        raise ToolError(f"{field} must be relative to the pack root, not {bounded_repr(value)}")
    if re.match(r"\A[A-Za-z]:", value):
        raise ToolError(f"{field} must be relative to the pack root (no drive letters)")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ToolError(f"{field} must not contain control characters")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ToolError(f"{field} must not contain empty, '.' or '..' segments: {bounded_repr(value)}")
    if len(value) > MAX_PATH_LENGTH:
        raise ToolError(f"{field} must be at most {MAX_PATH_LENGTH} characters")
    return value


def windows_device_stem(name: str) -> bool:
    """True when Windows would read `name` as a device (`CON.md`, `nul`, `COM1.tar`)."""
    return name.split(".")[0].strip(" .").upper() in WINDOWS_DEVICE_STEMS


def check_zone_relpath(value: Any) -> str:
    """A validate_zone_files relpath: the allowlist plus names that are safe to create."""
    if not isinstance(value, str) or not ZONE_FILE_RE.match(value):
        raise ToolError(
            f"relpath {bounded_repr(value)} is not allowed; allowed: README.md, environment.yaml, "
            "npcs/<slug>.md, quests/<slug>.md (slug [a-z0-9][a-z0-9-]{0,63})")
    for part in value.split("/"):
        if windows_device_stem(part):
            raise ToolError(f"relpath {bounded_repr(value)} is reserved on Windows "
                            "(CON, PRN, AUX, NUL, COM1-9, LPT1-9 are device names)")
    return value


def yaml_str(value: str) -> str:
    """A YAML-safe double-quoted scalar (JSON string escaping is a YAML subset)."""
    return json.dumps(value, ensure_ascii=False)


def zone_summary(zone) -> dict:
    """The structured result of validating one zone (every string in it valid UTF-8, every list bounded).

    `errors` holds what the runtime kept, capped again here; when the runtime counted more errors than
    it kept (see Diagnostics) the last entry says so with the true total.
    """
    zone_id = zone.readme_meta.get("zone_id") or zone.env.get("zone_id")
    if isinstance(zone_id, str):
        zone_id = clip_chars(sanitize_text(zone_id), MAX_PATH_LENGTH)     # a text field has no length of its own
    flags = {flag for quest in zone.quests for flag in quest.flags}
    return {
        "ok": zone.error_total == 0,
        "errors": cap_errors(list(zone.errors), total=zone.error_total),
        "zone_id": zone_id if isinstance(zone_id, str) and zone_id.strip() else None,
        "npcs": sorted({sanitize_text(npc.id) for npc in zone.npcs}),
        # a quest without a quest_id is named after its file, and a file name is not necessarily text
        "quests": sorted({clip_chars(sanitize_text(str(q.meta.get("quest_id") or q.path.stem)), MAX_PATH_LENGTH)
                          for q in zone.quests}),
        "flags": sorted(sanitize_text(flag) for flag in flags),
    }


def zone_text(label: str, summary: dict, total: int | None = None) -> str:
    """The human text of a zone summary. `total` is the real number of errors (see zone_summary)."""
    if summary["ok"]:
        lines = [f"✓ {label}：通過驗證（zone_id {summary['zone_id'] or '(未宣告)'}）"]
        for key, caption in (("npcs", "NPC"), ("quests", "任務"), ("flags", "旗標")):
            values = summary[key]
            lines.append(f"- {caption} {len(values)}" + (f"：{', '.join(values)}" if values else ""))
        return "\n".join(lines)
    errors = summary["errors"]
    listed = len(errors) - (1 if errors and errors[-1].startswith(OMISSION_PREFIX) else 0)
    count = max(total or 0, len(errors))
    # the heading counts the errors there are, not the ones that fit: it says how many are shown when they differ
    heading = f"✗ {label}：{count} 個錯誤" + (f"（僅列出前 {listed} 個）" if count > listed else "")
    return "\n".join([heading] + [f"- {error}" for error in errors])


def template_description(name: str, text: str) -> str:
    body = text
    if body.startswith("---"):
        end = body.find("\n---", 3)
        if end != -1:
            body = body[end + 4:]
    for line in body.splitlines()[:40]:
        stripped = line.strip()
        if stripped.startswith("#"):
            heading = stripped.lstrip("#").strip()
            if heading:
                return heading[:120]
    hint = TEMPLATE_HINTS.get(name)
    if hint:
        return hint
    for line in body.splitlines():
        stripped = line.strip()
        if stripped and stripped != "---" and not stripped.startswith("```"):
            return stripped[:120]
    return "(no description)"


# --------------------------------------------------------------------------- descriptors

#: Every file is opened before its type is known: a name that was a regular file when it was listed
#: can be a FIFO by the time it is opened. None of the opens may block the single-threaded server:
#: O_NONBLOCK makes open() on a FIFO return at once, and the type is then checked on the descriptor
#: (fstat) before anything is read. O_NOCTTY keeps a terminal device from becoming the controlling
#: terminal. A flag this platform lacks reads as 0 here, which is why fs_support_problem() checks
#: for each of them before the server touches the filesystem.
_FD_FLAGS = (getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOCTTY", 0))
_DIR_FLAGS = os.O_RDONLY | getattr(os, "O_DIRECTORY", 0) | _FD_FLAGS
_FILE_FLAGS = os.O_RDONLY | _FD_FLAGS
_NO_FD_OPS = "descriptor-relative filesystem access is not available on this platform"
#: Creating a file below a directory descriptor: never through a symlink, never over a name that exists.
_CREATE_FLAGS = (os.O_WRONLY | getattr(os, "O_CREAT", 0) | getattr(os, "O_EXCL", 0)
                 | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_NOCTTY", 0))
_SCRATCH_DIR_MODE = 0o700
_SCRATCH_FILE_MODE = 0o600
#: Walking `..` back up to the root (see verify_ancestry) needs no read permission where there is O_PATH.
_UP_FLAGS = getattr(os, "O_PATH", os.O_RDONLY) | getattr(os, "O_DIRECTORY", 0) | getattr(os, "O_CLOEXEC", 0)


def fs_support_problem() -> str | None:
    """Why descriptor-relative filesystem access cannot be relied on here (None when it can).

    The containment checks need `dir_fd=` operations (reading below the root, and creating and
    removing the private scratch directory's contents), `scandir` on a descriptor and the
    no-follow / no-block / directory-only open flags. Nothing falls back to a weaker mode: a
    platform that lacks any of them is refused before the first filesystem access.
    """
    missing = [name for name in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY", "O_CLOEXEC")
               if not hasattr(os, name)]
    if missing:
        return "this platform has no " + ", ".join(f"os.{name}" for name in missing)
    for label, function, supported in (
            ("open(dir_fd=...)", os.open, os.supports_dir_fd),
            ("stat(dir_fd=...)", os.stat, os.supports_dir_fd),
            ("mkdir(dir_fd=...)", os.mkdir, os.supports_dir_fd),
            ("unlink(dir_fd=...)", os.unlink, os.supports_dir_fd),
            ("rmdir(dir_fd=...)", os.rmdir, os.supports_dir_fd),
            ("stat(follow_symlinks=False)", os.stat, os.supports_follow_symlinks),
            ("scandir(<directory descriptor>)", os.scandir, os.supports_fd)):
        if function not in supported:
            return f"this platform has no {label}"
    return None


def _open_error(exc: OSError, label: str, dir_fd: int | None = None,
                name: str | None = None) -> ToolError:
    if exc.errno in (errno.ELOOP, errno.ENOTDIR) and dir_fd is not None and name is not None:
        try:                     # Linux reports ENOTDIR for O_NOFOLLOW|O_DIRECTORY on a symlink
            if stat.S_ISLNK(os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode):
                return ToolError(f"{label}: symlinks are refused")
        except OSError:
            pass
    if exc.errno == errno.ELOOP:
        return ToolError(f"{label}: symlinks are refused")
    if exc.errno == errno.ENOENT:
        return ToolError(f"{label}: not found")
    if exc.errno == errno.ENOTDIR:
        return ToolError(f"{label}: not a directory")
    return ToolError(f"{label}: cannot be opened ({exc.strerror or exc})")


def open_root(path: Path | str, label: str = "pack root", *, follow_symlinks: bool = False) -> int:
    """An fd for a trusted root directory: opened once, checked with fstat, then never reopened.

    `follow_symlinks` is for the operator's own `--root`, which may be a symlink: the kernel
    resolves it once, atomically, to the directory the descriptor then names.
    """
    problem = fs_support_problem()
    if problem:
        raise ToolError(f"{label}: filesystem access is not available here ({problem})")
    flags = _DIR_FLAGS & ~os.O_NOFOLLOW if follow_symlinks else _DIR_FLAGS
    try:
        fd = os.open(os.fspath(path), flags)
    except OSError as exc:
        raise _open_error(exc, label) from None
    try:
        if not stat.S_ISDIR(os.fstat(fd).st_mode):
            raise ToolError(f"{label}: not a directory")
        return fd
    except BaseException:
        os.close(fd)
        raise


def _same_object(dir_fd: int, name: str, fd: int, label: str) -> None:
    """The opened descriptor must be the inode `name` points at: no symlink, no swap.

    `label` is how the entry is named in an error message.
    """
    try:
        named = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except NotImplementedError:
        raise ToolError(_NO_FD_OPS) from None
    except OSError as exc:
        raise _open_error(exc, label, dir_fd, name) from None
    opened = os.fstat(fd)
    if (named.st_dev, named.st_ino) != (opened.st_dev, opened.st_ino):
        raise ToolError(f"{label}: is a symlink, or changed while it was being opened; "
                        "refusing to read it")


def open_dir_below(parent_fd: int, name: str, label: str) -> tuple[int, os.stat_result]:
    """Open one child directory, refusing a symlink; (descriptor, its fstat). The caller owns the fd."""
    try:
        child = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise _open_error(exc, label, parent_fd, name) from None
    try:
        _same_object(parent_fd, name, child, label)
        info = os.fstat(child)
        if not stat.S_ISDIR(info.st_mode):
            raise ToolError(f"{label}: not a directory")
        return child, info
    except BaseException:
        os.close(child)
        raise


def reopen(dir_fd: int, label: str, *, detect_removal: bool = False) -> int:
    """A new descriptor, with its own directory position, for the directory `dir_fd` names.

    It is opened as "." relative to the descriptor, so it is the same inode and never a path lookup.
    It is deliberately not os.dup(): a duplicate shares the open file description, and on some
    filesystems (btrfs, for one) a directory read through a description opened earlier does not list
    the entries created after that open, which would hide every file written after the server started.

    A directory that has been removed since it was opened still opens (empty); with `detect_removal`
    its link count of 0 is reported as an error instead, so "gone" is not mistaken for "empty".
    """
    try:
        fd = os.open(".", _DIR_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise _open_error(exc, label) from None
    try:
        if detect_removal and os.fstat(fd).st_nlink == 0:
            raise ToolError(f"{label}: has been removed since the server started")
        return fd
    except BaseException:
        os.close(fd)
        raise


# ----- resolving a whole relative path from the root descriptor
#
# A descriptor stays valid when the directory it names is renamed: a directory that was opened and
# then moved out of the tree is still readable through it, and so is anything added to it later. So
# "each component was opened relative to the previous one" does not say the result is below the root.
# Every file and directory a request reads is therefore opened by its *complete* relative path from
# the retained root descriptor (open_beneath), never from a descriptor that was opened earlier.

_RESOLVE_NO_MAGICLINKS, _RESOLVE_NO_SYMLINKS, _RESOLVE_BENEATH = 0x02, 0x04, 0x08
#: the openat2 syscall number on the architectures that use the generic table (the others fall back)
_OPENAT2_NUMBER = {name: 437 for name in ("x86_64", "aarch64", "riscv64", "ppc64le", "ppc64", "s390x",
                                         "armv7l", "armv8l", "i386", "i686")}


def _load_openat2() -> Callable[[int, str, int], int] | None:
    """`openat2(dir_fd, relative_path, flags) -> fd` resolving with RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS,
    or None where the kernel cannot do that (not Linux, before 5.6, a sandbox that filters the call).

    Python has no wrapper for it, so it goes through libc's syscall(). It is only trusted after a probe
    shows it behaves: it must open `.` and must refuse `..` out of a directory.
    """
    if not sys.platform.startswith("linux"):
        return None
    number = _OPENAT2_NUMBER.get(os.uname().machine)
    if number is None:
        return None
    try:
        import ctypes
        raw = ctypes.CDLL(None, use_errno=True).syscall
    except (ImportError, OSError, AttributeError):
        return None
    raw.restype = ctypes.c_long
    raw.argtypes = (ctypes.c_long, ctypes.c_int, ctypes.c_char_p, ctypes.c_void_p, ctypes.c_size_t)

    class OpenHow(ctypes.Structure):
        _fields_ = (("flags", ctypes.c_uint64), ("mode", ctypes.c_uint64), ("resolve", ctypes.c_uint64))

    def openat2(dir_fd: int, path: str, flags: int) -> int:
        how = OpenHow(flags, 0, _RESOLVE_BENEATH | _RESOLVE_NO_SYMLINKS | _RESOLVE_NO_MAGICLINKS)
        encoded = os.fsencode(path)
        for _ in range(4):                      # EAGAIN: a rename raced the lookup; the kernel asks to retry
            fd = raw(number, dir_fd, encoded, ctypes.byref(how), ctypes.sizeof(how))
            if fd >= 0:
                return fd
            code = ctypes.get_errno()
            if code != errno.EAGAIN:
                raise OSError(code, os.strerror(code), path)
        raise OSError(errno.EAGAIN, os.strerror(errno.EAGAIN), path)

    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_CLOEXEC
    try:
        here = os.open("/", flags)
    except OSError:
        return None
    try:
        opened = openat2(here, ".", flags)
        try:
            if os.fstat(opened).st_ino != os.fstat(here).st_ino:
                return None
        finally:
            os.close(opened)
        for name in ("usr", "etc", "dev", "tmp"):          # a directory with a parent, to see `..` refused
            try:
                inner = os.open(name, flags, dir_fd=here)
            except OSError:
                continue
            try:
                openat2(inner, "..", flags)
            except OSError as exc:
                return openat2 if exc.errno == errno.EXDEV else None
            else:
                return None                                # `..` was followed out of the directory
            finally:
                os.close(inner)
        return openat2
    except OSError:
        return None
    finally:
        os.close(here)


_OPENAT2 = _load_openat2()


def _diagnose(root_fd: int, parts: list[str], label: str, exc: OSError) -> ToolError:
    """Say why `<root>/parts...` cannot be opened: a symlink in the way, a missing or non-directory
    component. The kernel reports ELOOP or ENOTDIR for several of these; walking the path with lstat
    (only after a failure) tells them apart, so every platform and path says the same thing."""
    try:
        current = reopen(root_fd, label)
    except ToolError as err:
        return err
    try:
        for index, part in enumerate(parts):
            try:
                info = os.stat(part, dir_fd=current, follow_symlinks=False)
            except FileNotFoundError:
                return ToolError(f"{label}: not found")
            except OSError:
                break
            if stat.S_ISLNK(info.st_mode):
                return ToolError(f"{label}: symlinks are refused")
            if index == len(parts) - 1:
                break
            if not stat.S_ISDIR(info.st_mode):
                return ToolError(f"{label}: not a directory")
            try:
                child = os.open(part, _DIR_FLAGS, dir_fd=current)
            except OSError:
                break
            os.close(current)
            current = child
    finally:
        os.close(current)
    return _open_error(exc, label)


def verify_ancestry(dir_fd: int, chain: list[tuple[int, int]], label: str) -> None:
    """Fail closed unless the directory `dir_fd` still lies below the root along exactly `chain`.

    `chain` holds the (st_dev, st_ino) of the root and of every directory that was opened on the way
    down, `dir_fd` being the last one. Walking `..` upwards from the descriptor and comparing each
    directory with the one recorded for that level shows whether any of them was moved, replaced or
    taken out of the tree since: after a move out, the upward walk no longer reaches the root.
    Nothing that cannot be shown to lie below the root is accepted (including a `..` that cannot be
    opened).
    """
    here = os.fstat(dir_fd)
    if (here.st_dev, here.st_ino) != chain[-1]:
        raise ToolError(f"{label}: changed while it was being opened; refusing to read it")
    held: int | None = None
    current = dir_fd
    try:
        for level in range(len(chain) - 2, -1, -1):
            try:
                parent = os.open("..", _UP_FLAGS, dir_fd=current)
            except OSError as exc:
                raise ToolError(f"{label}: cannot be shown to lie below the pack root "
                                f"({exc.strerror or exc}); refusing to read it") from None
            if held is not None:
                os.close(held)
            held = current = parent
            info = os.fstat(parent)
            if (info.st_dev, info.st_ino) != chain[level]:
                raise ToolError(f"{label}: was moved or replaced while it was being read, and no longer "
                                "lies below the pack root; refusing to read it")
    finally:
        if held is not None:
            os.close(held)


def _walk_beneath(root_fd: int, parts: list[str], label: str, directory: bool) -> int:
    """open_beneath without openat2: descend from the root one component at a time, verifying upwards.

    The directories above the last component are verified *before* it is opened (an entry of a
    directory that has already left the tree is not even touched), and the whole chain once more
    after it is open (the descriptor that is handed out was reached through a tree that was, at that
    moment, still below the root).
    """
    held: list[int] = []
    result: int | None = None
    try:
        current = reopen(root_fd, label)
        held.append(current)
        info = os.fstat(current)
        chain = [(info.st_dev, info.st_ino)]
        for part in parts[:-1]:
            current, info = open_dir_below(current, part, label)
            held.append(current)
            chain.append((info.st_dev, info.st_ino))
        verify_ancestry(current, chain, label)                        # before the last component is opened
        if directory:
            result, info = open_dir_below(current, parts[-1], label)
            chain.append((info.st_dev, info.st_ino))
            verify_ancestry(result, chain, label)                     # and after
        else:
            result = open_file_in(current, parts[-1], label)
            verify_ancestry(current, chain, label)
        answer, result = result, None
        return answer
    except BaseException:
        if result is not None:
            os.close(result)
        raise
    finally:
        for fd in held:
            os.close(fd)


def open_file_in(dir_fd: int, name: str, label: str) -> int:
    """Open one entry of an open directory for reading without following a symlink or blocking."""
    try:
        fd = os.open(name, _FILE_FLAGS, dir_fd=dir_fd)
    except OSError as exc:
        raise _open_error(exc, label) from None
    try:
        _same_object(dir_fd, name, fd, label)
        return fd
    except BaseException:
        os.close(fd)
        raise


def open_beneath(root_fd: int, parts: list[str], label: str, *, directory: bool) -> int:
    """Open `<root>/parts...` (a directory, or a file to be type-checked by the caller); the caller owns the fd.

    The *whole* relative path is resolved from `root_fd` each time. With openat2 that is one syscall that
    refuses any symlink and anything that would leave the root; without it the path is descended one
    component at a time and the directories on the way are then verified from below (verify_ancestry).
    No intermediate descriptor from an earlier call is ever the starting point.
    """
    if not parts:
        if not directory:
            raise ToolError(f"{label}: not a file")
        return reopen(root_fd, label)
    resolver = _OPENAT2
    if resolver is None:
        return _walk_beneath(root_fd, parts, label, directory)
    try:
        return resolver(root_fd, "/".join(parts), _DIR_FLAGS if directory else _FILE_FLAGS)
    except OSError as exc:
        if exc.errno == errno.EXDEV:
            raise ToolError(f"{label}: resolves outside the pack root; refusing it") from None
        raise _diagnose(root_fd, parts, label, exc) from None


def open_below(root_fd: int, parts: list[str], label: str) -> int:
    """Open the directory `<root>/parts...`, refusing symlinks and anything not below the root; the caller owns the fd."""
    return open_beneath(root_fd, parts, label, directory=True)


def open_file_beneath(root_fd: int, parts: list[str], label: str) -> tuple[int, int]:
    """Open the regular file `<root>/parts...`: (descriptor, size). The caller owns the fd.

    No symlink, no swap, and no hang: the open cannot block (O_NONBLOCK), and the type is checked on
    the descriptor itself before anything is read, so a FIFO, socket or device that replaced the file
    after it was listed is refused here.
    """
    fd = open_beneath(root_fd, parts, label, directory=False)
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise ToolError(f"{label}: not a regular file")
        return fd, info.st_size
    except BaseException:
        os.close(fd)
        raise


def entry_mode_or_none(dir_fd: int, name: str, label: str) -> int | None:
    """The lstat() mode of one entry below an open directory (never follows a symlink); None when it is not there."""
    try:
        return os.stat(name, dir_fd=dir_fd, follow_symlinks=False).st_mode
    except FileNotFoundError:
        return None
    except NotImplementedError:
        raise ToolError(_NO_FD_OPS) from None
    except OSError as exc:
        raise _open_error(exc, f"{label}/{name}") from None


#: What an entry is, as far as the snapshot is concerned (the lstat() view: a symlink is a symlink).
LINK, DIR, FILE, OTHER = "symlink", "directory", "file", "special"


class SnapshotBudget:
    """Entries and bytes a snapshot may spend before the call is refused.

    An entry is spent for every directory entry *visited*, before it is looked at or filtered, so
    what a hostile directory can cost is bounded by the budget, not by what it contains.
    """

    def __init__(self, label: str, entries: int, max_bytes: int):
        self.label = label
        self.entries = entries
        self.max_bytes = max_bytes
        self.used_entries = 0
        self.used_bytes = 0

    def spend_entry(self) -> None:
        self.used_entries += 1
        if self.used_entries > self.entries:
            raise ToolError(f"{self.label}: more than {self.entries} entries; too large to snapshot")

    def spend_bytes(self, size: int) -> None:
        self.used_bytes += size
        if self.used_bytes > self.max_bytes:
            raise ToolError(f"{self.label}: more than {self.max_bytes} bytes; too large to snapshot")


def entry_kind(entry: os.DirEntry, label: str) -> str:
    """LINK, DIR, FILE or OTHER for one scandir entry, never following a symlink."""
    try:
        if entry.is_symlink():
            return LINK
        if entry.is_dir(follow_symlinks=False):
            return DIR
        if entry.is_file(follow_symlinks=False):
            return FILE
    except OSError as exc:
        raise ToolError(f"{label}: {entry.name}: cannot be inspected ({exc.strerror or exc})") from None
    return OTHER


def scan_dir(dir_fd: int, label: str, budget: SnapshotBudget) -> list[tuple[str, str]]:
    """(name, kind) of every entry of an open directory, sorted by name.

    The listing is lazy and every entry is charged to `budget` before it is classified or
    filtered, so a directory with millions of entries stops at the budget instead of being read
    into memory; only the bounded collection is sorted.
    """
    found: list[tuple[str, str]] = []
    try:
        with os.scandir(dir_fd) as entries:
            for entry in entries:
                budget.spend_entry()
                found.append((entry.name, entry_kind(entry, label)))
    except NotImplementedError:
        raise ToolError(_NO_FD_OPS) from None
    except OSError as exc:
        raise _open_error(exc, label) from None
    found.sort()
    return found


def read_fd(fd: int, label: str, limit: int = MAX_SNAPSHOT_FILE_BYTES) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        try:
            chunk = os.read(fd, 65536)
        except OSError as exc:
            raise ToolError(f"{label}: cannot be read ({exc.strerror or exc})") from None
        if not chunk:
            return b"".join(chunks)
        total += len(chunk)
        if total > limit:
            raise ToolError(f"{label}: is larger than the {limit}-byte limit for one file")
        chunks.append(chunk)


def read_below(root_fd: int, parts: list[str], label: str) -> bytes:
    """Read one regular file below a root fd, resolved by its whole relative path from that root."""
    fd, _ = open_file_beneath(root_fd, parts, label)
    try:
        return read_fd(fd, label)
    finally:
        os.close(fd)


# ----- writing: only ever relative to a pinned directory descriptor


def make_dir_at(parent_fd: int, name: str) -> int:
    """Create the directory `name` below a directory descriptor and open it: the new descriptor.

    Created with mkdirat (an existing name, a symlink included, is an error, never reused) and opened
    with O_NOFOLLOW; the descriptor must be the very directory that was just created. The caller closes it.
    """
    try:
        os.mkdir(name, _SCRATCH_DIR_MODE, dir_fd=parent_fd)
        fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
    except OSError as exc:
        raise ToolError(f"cannot write the private snapshot: {exc.strerror or exc}") from None
    try:
        _same_object(parent_fd, name, fd, "the private snapshot")
        return fd
    except BaseException:
        os.close(fd)
        raise


def write_file_at(parent_fd: int, name: str, data: bytes) -> None:
    """Create the file `name` below a directory descriptor (O_CREAT|O_EXCL|O_NOFOLLOW) and write `data` into it.

    The bytes go out through os.fdopen on the descriptor that was just created, not through a path.
    The file object never owns the descriptor (`closefd=False`) and it is closed exactly once, here: a
    termination signal can arrive at any bytecode boundary, including in the middle of os.fdopen, and
    two owners of one descriptor would close it twice -- and the second close would raise in place of
    the signal's exception, which is how a request to stop gets lost.
    """
    try:
        fd = os.open(name, _CREATE_FLAGS, _SCRATCH_FILE_MODE, dir_fd=parent_fd)
    except OSError as exc:
        raise ToolError(f"cannot write the private snapshot: {exc.strerror or exc}") from None
    try:
        with os.fdopen(fd, "wb", closefd=False) as handle:          # flushed when the block ends
            handle.write(data)
    except OSError as exc:
        raise ToolError(f"cannot write the private snapshot: {exc.strerror or exc}") from None
    finally:
        os.close(fd)


def kind_of(mode: int) -> str:
    """LINK, DIR, FILE or OTHER for an lstat() mode."""
    if stat.S_ISLNK(mode):
        return LINK
    if stat.S_ISDIR(mode):
        return DIR
    if stat.S_ISREG(mode):
        return FILE
    return OTHER


def probe_kind(dir_fd: int, name: str, label: str) -> str | None:
    """What the runtime would find if it looked `name` up in this directory (None when nothing is there).

    The lookup is the filesystem's own, by the exact name the runtime uses: on a filesystem that folds
    case, `README.md` finds `readme.md`, exactly as it does for the runtime. Listing the directory and
    comparing names would find a different set of entries there.
    """
    mode = entry_mode_or_none(dir_fd, name, label)
    if mode is None:
        return None
    kind = kind_of(mode)
    if kind == LINK:
        raise ToolError(f"{label}: {name}: symlinks are refused")
    return kind


def copy_file(root_fd: int, parts: list[str], dest_fd: int, dest_name: str, where: str,
              budget: SnapshotBudget) -> None:
    """Copy the regular file `<root>/parts...` into the private snapshot as `dest_name` below `dest_fd`.

    `where` is how the file is named in an error message.
    """
    fd, size = open_file_beneath(root_fd, parts, where)
    try:
        if size > MAX_SNAPSHOT_FILE_BYTES:
            raise ToolError(f"{where}: {size} bytes exceeds the "
                            f"{MAX_SNAPSHOT_FILE_BYTES}-byte limit for one file")
        data = read_fd(fd, where)
    finally:
        os.close(fd)
    budget.spend_bytes(len(data))
    write_file_at(dest_fd, dest_name, data)


def mirror_file(root_fd: int, parts: list[str], kind: str, dest_fd: int, dest_name: str, where: str,
                budget: SnapshotBudget) -> None:
    """Where the runtime reads a regular file: copy it, or put the wrong type in its place.

    A directory (or a FIFO, socket, device) at such a path is something the runtime reports itself
    ("must be a regular file"). Leaving it out of the snapshot would hide that error and validate a
    zone the runtime rejects, so an empty directory stands in for it and the runtime says what it
    says about the original.
    """
    if kind == FILE:
        copy_file(root_fd, parts, dest_fd, dest_name, where, budget)
    else:
        os.close(make_dir_at(dest_fd, dest_name))


def mirror_folder(root_fd: int, parts: list[str], kind: str, dest_fd: int, dest_name: str, label: str,
                  budget: SnapshotBudget) -> None:
    """`npcs/` or `quests/`: copy a directory's runtime-significant files; stand in for anything else.

    The runtime wants a real directory there and every `*.md` inside to be a regular file; a regular
    file (or special entry) named like the directory is replaced by an empty regular file, so the
    runtime reports "must be a real directory" about the snapshot exactly as it would about the original.
    """
    if kind != DIR:
        write_file_at(dest_fd, dest_name, b"")
        return
    where = f"{label}: {dest_name}"
    child = open_beneath(root_fd, parts, where, directory=True)
    try:
        folder = make_dir_at(dest_fd, dest_name)
        try:
            for sub, sub_kind in scan_dir(child, where, budget):
                if sub_kind == LINK:
                    raise ToolError(f"{label}: {dest_name}/{sub}: symlinks are refused")
                if Path(sub).suffix == ".md":              # the runtime's own test for "a file it reads"
                    mirror_file(root_fd, parts + [sub], sub_kind, folder, sub,
                                f"{label}: {dest_name}/{sub}", budget)
        finally:
            os.close(folder)
    finally:
        os.close(child)


def locate_zone(root_fd: int, parts: list[str], label: str) -> tuple[int, tuple[list[str], int] | None]:
    """Open the zone directory below the root and find its manifest on the way down.

    Returns (zone fd, manifest): `manifest` is None, or (the directory's relative path, lstat mode) for
    the deepest directory on the path (the zone included, the root included) that holds *an entry*
    named world-pack.yaml. That is where the runtime's discovery stops: the first existing entry wins
    even when it is not a usable file, and the search never falls back to a manifest further up.
    Every directory is opened by its complete relative path from the root (open_beneath).
    """
    manifest: tuple[list[str], int] | None = None
    zone_fd = -1
    try:
        for depth in range(len(parts) + 1):
            directory = open_beneath(root_fd, parts[:depth], label, directory=True)
            try:
                mode = entry_mode_or_none(directory, "world-pack.yaml", label)
            except BaseException:
                os.close(directory)
                raise
            if mode is not None:
                manifest = (parts[:depth], mode)
            if depth == len(parts):
                zone_fd = directory
            else:
                os.close(directory)
        return zone_fd, manifest
    except BaseException:
        if zone_fd >= 0:
            os.close(zone_fd)
        raise


def snapshot_zone(root_fd: int, parts: list[str], rel: str, zone_fd: int, dest_fd: int) -> None:
    """Copy what the runtime reads for one zone into the private directory `dest_fd`.

    That is README.md, environment.yaml, npcs/*.md and quests/*.md. The directory is enumerated (every
    entry is charged to the budget, a symlink anywhere directly inside it is refused outright), and
    then each runtime-significant name is *looked up* by exactly the name the runtime uses, so the
    snapshot holds what the runtime would find even on a filesystem that folds case. Each of those
    paths is either copied or, when it holds the wrong type, stood in for (see mirror_file).
    """
    label = f"zone {rel!r}"
    budget = SnapshotBudget(f"zone snapshot of {rel!r}",
                            MAX_ZONE_SNAPSHOT_ENTRIES, MAX_ZONE_SNAPSHOT_BYTES)
    for name, kind in scan_dir(zone_fd, label, budget):
        if kind == LINK:
            raise ToolError(f"{label}: symlinks are refused ({name})")
    for name in ("README.md", "environment.yaml"):
        kind = probe_kind(zone_fd, name, label)
        if kind is not None:
            mirror_file(root_fd, parts + [name], kind, dest_fd, name, f"{label}: {name}", budget)
    for name in CARD_DIRS:
        kind = probe_kind(zone_fd, name, label)
        if kind is not None:
            mirror_folder(root_fd, parts + [name], kind, dest_fd, name, label, budget)


def mirror_manifest(root_fd: int, manifest: tuple[list[str], int] | None, rel: str, dest_fd: int) -> None:
    """Put the nearest world-pack.yaml entry the runtime would find into the snapshot zone."""
    if manifest is None:
        return
    parts, mode = manifest
    label = f"zone {rel!r}"
    if stat.S_ISLNK(mode):
        raise ToolError(f"{label}: world-pack.yaml symlinks are refused")
    budget = SnapshotBudget(f"world-pack.yaml of {rel!r}", 1, MAX_SNAPSHOT_FILE_BYTES)
    mirror_file(root_fd, parts + ["world-pack.yaml"], FILE if stat.S_ISREG(mode) else OTHER,
                dest_fd, "world-pack.yaml", f"{label}: world-pack.yaml", budget)


def snapshot_zone_tree(root_fd: int, parts: list[str], rel: str, scratch: "Scratch") -> Path:
    """A private copy of one zone's runtime-significant files plus the manifest the runtime would find.

    Built below the pinned scratch directory, as `<scratch>/zone`, which is what is returned.
    """
    label = f"zone {rel!r}"
    dest_fd = make_dir_at(scratch.fd, "zone")
    try:
        zone_fd, manifest = locate_zone(root_fd, parts, label)
        try:
            snapshot_zone(root_fd, parts, rel, zone_fd, dest_fd)
            mirror_manifest(root_fd, manifest, rel, dest_fd)
        finally:
            os.close(zone_fd)
    finally:
        os.close(dest_fd)
    return scratch.path / "zone"


#: What the runtime opens: these three files, and the `*.md` files directly inside `npcs` and `quests`. It
#: looks all of them up by exactly this spelling, in any directory it reads.
RUNTIME_FILES = ("README.md", "environment.yaml", "world-pack.yaml")
CARD_DIRS = ("npcs", "quests")
RUNTIME_NAMES = RUNTIME_FILES + CARD_DIRS
_RUNTIME_FOLDED = {name.casefold(): name for name in RUNTIME_NAMES}


def runtime_spelling(dir_fd: int, name: str, siblings: set[str]) -> str:
    """The name an entry gets in a snapshot: the spelling the runtime looks up, when the filesystem folds case.

    On such a filesystem `Environment.yaml` is what the runtime reaches as `environment.yaml`, but a
    snapshot written on a filesystem that does not fold case would keep the on-disk spelling and the
    runtime would never find it. When the exact spelling is not an entry of its own but names the very
    same inode, the entry is copied under the exact spelling; anywhere else the name is left alone.
    """
    exact = _RUNTIME_FOLDED.get(name.casefold())
    if exact is None or exact == name or exact in siblings:
        return name
    try:
        folded = os.stat(exact, dir_fd=dir_fd, follow_symlinks=False)
        entry = os.stat(name, dir_fd=dir_fd, follow_symlinks=False)
    except OSError:
        return name
    return exact if (folded.st_dev, folded.st_ino) == (entry.st_dev, entry.st_ino) else name


class _Walk:
    """One open directory of the iterative tree walk, and the snapshot directory its files are copied into.

    `cards` is set for `npcs` and `quests`, the directories whose `*.md` files the runtime reads.
    """

    __slots__ = ("fd", "parts", "dest_fd", "owns_dest", "rel", "entries", "siblings", "next", "cards")

    def __init__(self, fd: int, parts: list[str], dest_fd: int, owns_dest: bool, rel: str,
                 entries: list[tuple[str, str]], cards: bool = False):
        self.fd, self.parts, self.dest_fd, self.owns_dest = fd, parts, dest_fd, owns_dest
        self.rel, self.entries, self.next, self.cards = rel, entries, 0, cards
        self.siblings = {name for name, _ in entries}

    def close(self) -> None:
        with contextlib.suppress(OSError):
            os.close(self.fd)
        if self.owns_dest:
            with contextlib.suppress(OSError):
                os.close(self.dest_fd)


def snapshot_tree(root_fd: int, parts: list[str], rel: str, dest_fd: int,
                  skip: tuple[int, int] | None = None) -> None:
    """Copy what the runtime reads of a whole subtree into the private directory `dest_fd`, for auditing.

    An iterative walk (the number of open descriptors is the depth, never the width), at most
    MAX_SNAPSHOT_DEPTH directory levels deep, every entry visited charged to the budget. Every file and
    directory is opened by its complete relative path from the root descriptor (open_beneath). Every
    directory is recreated (discovery looks for zones anywhere), but a file is copied only when the
    runtime would open it (RUNTIME_FILES, and `*.md` directly inside `npcs` and `quests`): a model, a
    texture or a recording is charged as an entry and otherwise ignored, as the runtime ignores it. A file
    named `npcs` or `quests` is recreated empty, since only its type is ever looked at. Symlinks and
    special files (FIFO, socket, device node) are refused wherever they are: the audit must see exactly
    what the runtime's own walk would, and it cannot represent either. `skip` is the (st_dev, st_ino)
    of a directory that is not part of the pack, namely the scratch directory the snapshot is being
    built in, which lives inside the audited tree whenever TMPDIR points there.
    """
    label = f"audit target {rel!r}"
    budget = SnapshotBudget(f"audit snapshot of {rel!r}",
                            MAX_AUDIT_SNAPSHOT_ENTRIES, MAX_AUDIT_SNAPSHOT_BYTES)
    top = open_beneath(root_fd, parts, label, directory=True)
    stack: list[_Walk] = []
    try:
        stack.append(_Walk(top, list(parts), dest_fd, False, "", scan_dir(top, label, budget)))
    except BaseException:
        os.close(top)
        raise
    try:
        while stack:
            walk = stack[-1]
            if walk.next >= len(walk.entries):
                walk.close()
                stack.pop()
                continue
            name, kind = walk.entries[walk.next]
            walk.next += 1
            if name == ".git":                 # never part of discovery, and far too big to copy
                continue
            relname = f"{walk.rel}/{name}" if walk.rel else name
            where = f"{label}: {relname}"
            if kind == LINK:
                raise ToolError(f"{where}: symlinks are refused")
            if kind == OTHER:
                raise ToolError(f"{where}: is a special file (FIFO, socket or device node); "
                                "a pack that holds one cannot be audited")
            dest_name = runtime_spelling(walk.fd, name, walk.siblings)
            if kind == FILE:
                if dest_name in RUNTIME_FILES or (walk.cards and Path(dest_name).suffix == ".md"):
                    copy_file(root_fd, walk.parts + [name], walk.dest_fd, dest_name, where, budget)
                elif dest_name in CARD_DIRS:
                    write_file_at(walk.dest_fd, dest_name, b"")
                continue
            if len(stack) > MAX_SNAPSHOT_DEPTH:
                raise ToolError(f"{where}: directories are nested more than "
                                f"{MAX_SNAPSHOT_DEPTH} levels deep below the audit target")
            child = open_beneath(root_fd, walk.parts + [name], where, directory=True)
            info = os.fstat(child)
            if skip is not None and (info.st_dev, info.st_ino) == skip:
                os.close(child)                # the snapshot's own scratch directory: not part of the pack
                continue
            try:
                dest_child = make_dir_at(walk.dest_fd, dest_name)
            except BaseException:
                os.close(child)
                raise
            try:
                entries = scan_dir(child, where, budget)
            except BaseException:
                os.close(child)
                os.close(dest_child)
                raise
            stack.append(_Walk(child, walk.parts + [name], dest_child, True, relname, entries,
                               dest_name in CARD_DIRS))
    finally:
        for walk in stack:
            walk.close()


# --------------------------------------------------------------------------- scratch space

#: SIGTERM turns into an exception wherever the main thread happens to be (Python runs its signal
#: handlers between bytecodes). Creating and removing the scratch directory must not be cut in half,
#: so while `_critical` is non-zero the handler only notes the signal and the code that holds the
#: section raises it when the section is over. Masking the signal at the OS level would not do: a
#: signal whose C-level handler already ran before the mask still gets its Python handler afterwards.
_critical = 0
_pending: int | None = None
#: The signal number once a termination signal has been received, whatever became of the exception it
#: raised. The exception is the fast path out; this is the guarantee: the serve loop looks at it between
#: messages, so a request to stop cannot be lost by an error handler that replaced the exception.
_terminating: int | None = None


def _exit_on_signal(signum, _frame) -> None:
    """Turn a termination signal into an exception no error handler can swallow (or defer it)."""
    global _pending, _terminating
    _terminating = signum
    if _critical:
        _pending = signum
        return
    raise TerminationSignal(signum)


def _hold(received: int | None = None) -> None:
    """Enter a section in which a termination signal is deferred; `received` is one that has already landed."""
    global _critical, _pending
    _critical += 1
    if received is not None:
        _pending = received


def _release() -> None:
    """Leave it; a signal that arrived meanwhile is raised here, once nothing is left to protect."""
    global _critical, _pending
    _critical -= 1
    if _critical == 0 and _pending is not None:
        signum, _pending = _pending, None
        raise TerminationSignal(signum)


MOVED_SCRATCH = ("the private scratch directory was moved or replaced while the call was running; "
                 "refusing to use it")


def temp_parent_candidates() -> list[str]:
    """Where the scratch directory may be made: `TMPDIR` alone when it is set, else the system defaults.

    The choice is explicit. A configured TMPDIR is the operator's decision, so nothing is tried behind
    it; with none, `/tmp`, `/var/tmp` and `/usr/tmp` are tried in that order. The current directory is
    never a candidate, which Python's own tempfile module would fall back to at the very end.
    """
    configured = os.environ.get("TMPDIR")
    return [configured] if configured else list(TEMP_PARENT_DEFAULTS)


def trust_problem(info: os.stat_result) -> str | None:
    """Why a directory cannot be the parent of a private directory (None when it can).

    Trusted means that nobody else can rename or replace the entries in it: owned by this server's user
    or root, and not writable by group or others unless it is sticky (as /tmp is). A group-writable
    directory of the server's own group is accepted: that is how a user's private group works.
    """
    if not stat.S_ISDIR(info.st_mode):
        return "is not a directory"
    if info.st_uid not in (0, os.geteuid()):
        return f"is owned by another user (uid {info.st_uid})"
    others = stat.S_IWOTH | (stat.S_IWGRP if info.st_gid != os.getegid() else 0)
    if info.st_mode & others and not info.st_mode & stat.S_ISVTX:
        return (f"is writable by other users (mode {stat.S_IMODE(info.st_mode):04o}) and is not sticky, "
                "so they could rename what is inside it")
    return None


def open_temp_parent(path: str) -> int:
    """The trusted parent directory, opened once: a symlink in `path` is resolved by the kernel, once."""
    if not os.path.isabs(path):
        raise ToolError("is not an absolute path")
    try:
        fd = os.open(path, _DIR_FLAGS & ~os.O_NOFOLLOW)
    except OSError as exc:
        raise ToolError(f"cannot be opened ({exc.strerror or exc})") from None
    try:
        problem = trust_problem(os.fstat(fd))
        if problem:
            raise ToolError(problem)
        return fd
    except BaseException:
        os.close(fd)
        raise


def _empty_directory(top_fd: int) -> list[str]:
    """Remove everything below an open directory, through descriptors only (no path is looked up).

    Iterative; a symlink is unlinked, never followed. Returns what could not be removed.
    """
    problems: list[str] = []

    def listing(fd: int) -> list[tuple[str, bool]]:
        with os.scandir(fd) as entries:
            return [(entry.name, entry.is_dir(follow_symlinks=False)) for entry in entries]

    try:
        stack: list[tuple[int, list[tuple[str, bool]], str | None, int | None]] = [
            (top_fd, listing(top_fd), None, None)]
    except OSError as exc:
        return [f"cannot be listed ({exc.strerror or exc})"]
    try:
        while stack:
            fd, entries, name, parent_fd = stack[-1]
            if entries:
                child, is_dir = entries.pop()
                try:
                    if is_dir:
                        sub = os.open(child, _DIR_FLAGS, dir_fd=fd)
                        try:
                            stack.append((sub, listing(sub), child, fd))
                        except BaseException:
                            os.close(sub)
                            raise
                    else:
                        os.unlink(child, dir_fd=fd)
                except OSError as exc:
                    problems.append(f"{child}: {exc.strerror or exc}")
                continue
            stack.pop()
            if parent_fd is not None:
                os.close(fd)
                try:
                    os.rmdir(name, dir_fd=parent_fd)
                except OSError as exc:
                    problems.append(f"{name}: {exc.strerror or exc}")
    finally:
        for fd, _entries, _name, parent_fd in stack:
            if parent_fd is not None:
                with contextlib.suppress(OSError):
                    os.close(fd)
    return problems


class Scratch:
    """The private directory one call works in: pinned by descriptor, written and removed only through it.

    Its parent and the directory itself are opened once, when it is made, and every directory and file
    below it is created relative to a descriptor. Renaming the scratch directory, or any ancestor of it,
    afterwards therefore cannot redirect a write. The runtime reads what was written *by path*, so
    `verify()` checks that the path still names the pinned directory (the caller asks before and after).
    """

    def __init__(self, parent_fd: int, parent_path: str, name: str, fd: int):
        self.parent_fd, self.name, self.fd = parent_fd, name, fd
        self.path = Path(parent_path) / name
        info = os.fstat(fd)
        self.identity = (info.st_dev, info.st_ino)
        self._dirs: dict[tuple[str, ...], int] = {}
        self._removed = False

    @classmethod
    def make(cls, parent_fd: int, parent_path: str) -> "Scratch":
        """A new `seed-mcp-<random>` directory (mode 0700) in the trusted parent; takes over `parent_fd`."""
        for _ in range(32):
            name = "seed-mcp-" + secrets.token_hex(8)
            try:
                os.mkdir(name, _SCRATCH_DIR_MODE, dir_fd=parent_fd)
            except FileExistsError:
                continue
            except OSError as exc:
                raise ToolError(f"cannot create a directory there ({exc.strerror or exc})") from None
            try:
                fd = os.open(name, _DIR_FLAGS, dir_fd=parent_fd)
            except OSError as exc:
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=parent_fd)
                raise ToolError(f"cannot open the directory it made ({exc.strerror or exc})") from None
            try:
                _same_object(parent_fd, name, fd, "the private scratch directory")
                return cls(parent_fd, parent_path, name, fd)
            except BaseException:
                os.close(fd)
                with contextlib.suppress(OSError):
                    os.rmdir(name, dir_fd=parent_fd)
                raise
        raise ToolError("cannot find an unused name for the directory")

    def dir(self, parts: list[str] | tuple[str, ...]) -> int:
        """The descriptor of a directory below the scratch directory, creating it (and its parents) once."""
        key = tuple(parts)
        if not key:
            return self.fd
        fd = self._dirs.get(key)
        if fd is None:
            fd = self._dirs[key] = make_dir_at(self.dir(key[:-1]), key[-1])
        return fd

    def write(self, parts: list[str], data: bytes) -> None:
        """Create the file `<scratch>/parts...` (its directories as needed) and write `data` to it."""
        write_file_at(self.dir(parts[:-1]), parts[-1], data)

    def verify(self) -> None:
        """The path the runtime will read still names the pinned directory: nothing moved or replaced it."""
        try:
            info = os.lstat(self.path)
        except OSError:
            raise ToolError(MOVED_SCRATCH) from None
        if (info.st_dev, info.st_ino) != self.identity or not stat.S_ISDIR(info.st_mode):
            raise ToolError(MOVED_SCRATCH)

    def _where_now(self) -> str | None:
        """The path the pinned directory has now (procfs on Linux, F_GETPATH on macOS); None if unknown."""
        try:
            path = os.readlink(f"/proc/self/fd/{self.fd}")
        except OSError:
            try:
                import fcntl
                raw = fcntl.fcntl(self.fd, fcntl.F_GETPATH, b"\0" * 1024)
                path = os.fsdecode(raw.split(b"\0", 1)[0])
            except (ImportError, AttributeError, OSError):
                return None
        if not path.startswith("/") or path.endswith(" (deleted)"):
            return None
        try:
            info = os.lstat(path)
        except OSError:
            return None
        same = (info.st_dev, info.st_ino) == self.identity and stat.S_ISDIR(info.st_mode)
        return path if same else None

    def _remove_entry(self) -> list[str]:
        """Remove the (now empty) directory itself: by its name in the pinned parent while that name still
        is this directory, otherwise where it was moved to."""
        try:
            if os.fstat(self.fd).st_nlink == 0:
                return []                       # somebody already removed it
            try:
                info = os.stat(self.name, dir_fd=self.parent_fd, follow_symlinks=False)
            except FileNotFoundError:
                info = None
            if info is not None and (info.st_dev, info.st_ino) == self.identity:
                os.rmdir(self.name, dir_fd=self.parent_fd)
                return []
            moved = self._where_now()
            if moved is None:
                return [f"it was moved away from {self.name!r}; its contents are removed and the empty "
                        "directory is left where it went"]
            os.rmdir(moved)
            return []
        except OSError as exc:
            return [exc.strerror or str(exc)]

    def remove(self) -> None:
        """Remove everything, through the pinned descriptors; what cannot be removed is reported on stderr.

        Once only: the descriptors are closed here, and a second call must not close a number that has
        meanwhile been given to something else.
        """
        if self._removed:
            return
        self._removed = True
        problems: list[str] = []
        try:
            for fd in self._dirs.values():
                with contextlib.suppress(OSError):
                    os.close(fd)
            self._dirs.clear()
            try:
                # Listed through a descriptor of its own: one opened before the entries were created may
                # not list them (btrfs), and the pinned one was opened before anything was written.
                fresh = reopen(self.fd, "the private scratch directory")
            except ToolError as exc:
                problems.append(str(exc))
            else:
                try:
                    problems += _empty_directory(fresh)
                finally:
                    os.close(fresh)
            problems += self._remove_entry()
        finally:
            for fd in (self.fd, self.parent_fd):
                with contextlib.suppress(OSError):
                    os.close(fd)
        for message in problems:
            print(f"seed_mcp: could not remove {self.path}: {message}", file=sys.stderr)


def create_scratch() -> Scratch:
    """Make the private scratch directory in a trusted parent (see temp_parent_candidates, trust_problem)."""
    explicit = bool(os.environ.get("TMPDIR"))
    problems: list[str] = []
    for path in temp_parent_candidates():
        where = f"{'TMPDIR ' if explicit else ''}{bounded_repr(path, 3 * MAX_NAME_ECHO_CHARS)}"
        try:
            parent_fd = open_temp_parent(path)
        except ToolError as exc:
            problems.append(f"{where} {exc}")
            continue
        try:
            return Scratch.make(parent_fd, path)
        except ToolError as exc:
            os.close(parent_fd)
            problems.append(f"{where}: {exc}")
    raise ToolError("cannot create the private temporary directory (" + "; ".join(problems)
                    + "); TMPDIR must name an absolute path of a directory you own that other users cannot "
                    "write to (or a sticky one such as /tmp)")


@contextlib.contextmanager
def private_scratch():
    """A private temporary directory (a Scratch), removed when the block ends, however it ends.

    A termination signal is deferred while the directory is created and while it is removed, so
    neither step can be cut in half. On the way in it is delivered inside the protected region, so
    the directory that now exists is removed on the way out; on the way out it is delivered after the
    removal. One that lands in the instant before the removal's section begins is raised by the
    handler there, so that is caught and the section is entered anyway. Nothing here covers SIGKILL or
    a filesystem that refuses the removal: that is reported on stderr and the directory stays.
    """
    _hold()
    try:
        scratch = create_scratch()
    except BaseException:
        _release()
        raise
    try:
        _release()
        yield scratch
    finally:
        received = None
        while True:
            try:
                _hold(received)
                break
            except TerminationSignal as exc:
                received = exc.signum
        try:
            scratch.remove()
        finally:
            _release()


# --------------------------------------------------------------------------- templates


def template_names(repo_fd: int) -> list[str]:
    """The regular files in templates/ of the checkout the descriptor names, sorted (dotfiles are not templates)."""
    try:
        fd = open_below(repo_fd, ["templates"], "templates/")
    except ToolError as exc:
        raise ToolError(f"templates/ is missing from the repository checkout ({exc})") from None
    try:
        budget = SnapshotBudget("templates/", MAX_TEMPLATE_ENTRIES, 0)
        return [name for name, kind in scan_dir(fd, "templates/", budget) if kind == FILE and not name.startswith(".")]
    finally:
        os.close(fd)


def read_repo_text(repo_fd: int, parts: list[str], label: str) -> str:
    data = read_below(repo_fd, parts, label)
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError:
        raise ToolError(f"{label}: is not valid UTF-8") from None


def read_template(repo_fd: int, name: str) -> str:
    if windows_device_stem(name):
        raise ToolError(f"template {bounded_repr(name)} is a reserved device name on Windows")
    text = read_repo_text(repo_fd, ["templates", name], f"templates/{bounded_repr(name)}")
    if not text:
        raise ToolError(f"template {bounded_repr(name)} is empty in the repository checkout")
    return text


def replace_line(text: str, old_prefix: str, new_line: str, template: str) -> str:
    lines = text.split("\n")
    for index, line in enumerate(lines):
        if line.startswith(old_prefix):
            lines[index] = new_line
            return "\n".join(lines)
    raise ToolError(f"templates/{template} no longer has a line starting with {old_prefix!r}; "
                    "scaffold_zone has to be updated with the template")


def replace_once(text: str, old: str, new: str, template: str) -> str:
    if old not in text:
        raise ToolError(f"templates/{template} no longer contains {old!r}; "
                        "scaffold_zone has to be updated with the template")
    return text.replace(old, new, 1)


# --------------------------------------------------------------------------- nexus


def load_repo_module(repo_fd: int, parts: list[str], name: str) -> types.ModuleType:
    """Run one module of the checkout as a module (never as a script), from the retained descriptor.

    The source is read through the same descriptor as every other repository file, so it cannot come
    from anywhere but the checkout the server started in.
    """
    source = read_below(repo_fd, parts, "/".join(parts))
    module = types.ModuleType(name)
    module.__file__ = str(REPO_DIR.joinpath(*parts))
    try:
        exec(compile(source, module.__file__, "exec", dont_inherit=True), module.__dict__)
    except Exception as exc:
        raise ToolError(f"{'/'.join(parts)} cannot be loaded ({type(exc).__name__}: "
                        f"{clip_chars(str(exc), MAX_ECHO_CHARS)})") from None
    return module


# --------------------------------------------------------------------------- schemas


def input_schema(properties: dict, required: list[str] | tuple = ()) -> dict:
    schema = {"type": "object", "additionalProperties": False, "properties": properties}
    if required:                      # an empty `required` is rejected by draft-04 validators
        schema["required"] = list(required)
    return schema


def output_schema(properties: dict, required: list[str] | tuple = ()) -> dict:
    merged = {"ok": {"type": "boolean"}, **properties, "error": {"type": ["string", "null"]}}
    return {"type": "object", "additionalProperties": False,
            "properties": merged, "required": ["ok", *required]}


def _string_array() -> dict:
    return {"type": "array", "items": {"type": "string"}}


def _text(description: str, **constraints) -> dict:
    """A string property of an input schema: its constraints, and what an agent needs to know to fill it in."""
    return {"type": "string", **constraints, "description": description}


ZONE_OUTPUT = {
    "errors": _string_array(),
    "zone_id": {"type": ["string", "null"]},
    "npcs": _string_array(),
    "quests": _string_array(),
    "flags": _string_array(),
}
ZONE_OUTPUT_REQUIRED = ["errors", "zone_id", "npcs", "quests", "flags"]
ZONE_EMPTY = {"ok": False, "errors": [], "zone_id": None, "npcs": [], "quests": [], "flags": []}


# --------------------------------------------------------------------------- server


@dataclass
class Tool:
    name: str
    description: str
    input_schema: dict
    output_schema: dict
    empty: dict
    handler: Callable[[dict], tuple[dict, str]]
    #: a field of the structured result that also carries a failure message (audit_pack: "report")
    failure_field: str | None = None

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description,
                "inputSchema": self.input_schema, "outputSchema": self.output_schema}


#: nexus/character-conversion.schema.json, mirrored: the MCP input has to accept exactly what
#: produces a canonical packet, so the two can never drift apart again.
AVATAR_ID_RE = re.compile(r"\A[a-z0-9_-]{3,40}\Z")
DISPLAY_NAME_MAX = 48
HEIGHT_RANGE = (0.8, 2.6)
COMBAT_LEVEL_RANGE = (1, 200)
SKILL_RANGE = (0, 1000)
PACKET_SCHEMA_ID = "the-seed/nexus-avatar/v1"
INTEGRITY_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")

AVATAR_KEYS = {"avatar_id", "display_name", "origin_world", "skills", "suspended_skills",
               "height_m", "combat_level_normalized", "titles", "exclusive_items_count"}
AVATAR_REQUIRED = ("avatar_id", "display_name", "origin_world")
TEXT_FIELD_MAX = 200
MAX_SKILLS = 256
MAX_SKILL_NAME = 64

_SKILLS = {"type": "object", "maxProperties": MAX_SKILLS,
           "propertyNames": {"minLength": 1, "maxLength": MAX_SKILL_NAME},
           "additionalProperties": {"type": "integer", "minimum": SKILL_RANGE[0], "maximum": SKILL_RANGE[1]}}
AVATAR_SCHEMA = {
    "type": "object", "additionalProperties": False, "required": list(AVATAR_REQUIRED),
    "description": "來源世界的角色（欄位與 nexus/character-conversion.schema.json 一致）",
    "properties": {
        "avatar_id": _text("角色 id，[a-z0-9_-]{3,40}", pattern="^[a-z0-9_-]{3,40}$", minLength=3, maxLength=40),
        "display_name": _text(f"顯示名稱（最多 {DISPLAY_NAME_MAX} 字元）", minLength=1, maxLength=DISPLAY_NAME_MAX),
        "origin_world": _text(f"來源世界名稱（最多 {TEXT_FIELD_MAX} 字元）", minLength=1, maxLength=TEXT_FIELD_MAX),
        "skills": {**_SKILLS, "description": "技能名稱 → 熟練度（0–1000 的整數）"},
        "suspended_skills": {**_SKILLS, "description": "先前被擱置的技能（形狀同 skills）；轉入有魔法的世界時會恢復"},
        "height_m": {"type": "number", "minimum": HEIGHT_RANGE[0], "maximum": HEIGHT_RANGE[1], "description": "身高（公尺）"},
        "combat_level_normalized": {"type": "integer", "minimum": COMBAT_LEVEL_RANGE[0],
                                    "maximum": COMBAT_LEVEL_RANGE[1], "description": "標準化戰鬥等級"},
        "titles": {"type": "array", "maxItems": MAX_TITLES, "description": "榮譽稱號",
                   "items": {"type": "string", "minLength": 1, "maxLength": MAX_TITLE_CHARS}},
        "exclusive_items_count": {"type": "integer", "minimum": 0, "description": "來源世界專屬物品的數量（轉換時封存）"},
    }}


def _skill_map(value: Any, field: str) -> dict:
    if not isinstance(value, dict):
        raise ToolError(f"{field} must be an object mapping skill name to an integer (0-1000)")
    if len(value) > MAX_SKILLS:
        raise ToolError(f"{field} must have at most {MAX_SKILLS} entries")
    out = {}
    low, high = SKILL_RANGE
    for key, val in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ToolError(f"{field} keys must be non-empty strings")
        if len(key) > MAX_SKILL_NAME:
            raise ToolError(f"{field} keys must be at most {MAX_SKILL_NAME} characters")
        if isinstance(val, bool) or not isinstance(val, int):
            raise ToolError(f"{field}[{bounded_repr(key, MAX_NAME_ECHO_CHARS)}] must be an integer (0-1000)")
        if not low <= val <= high:
            raise ToolError(f"{field}[{bounded_repr(key, MAX_NAME_ECHO_CHARS)}] must be between 0 and 1000")
        out[key] = val
    return out


def check_avatar(avatar: Any) -> dict:
    if not isinstance(avatar, dict):
        raise ToolError("avatar must be an object")
    unknown = set(avatar) - AVATAR_KEYS
    if unknown:
        raise ToolError(f"avatar has unknown keys {describe_names(unknown)}; allowed: {sorted(AVATAR_KEYS)}")
    avatar_id = avatar.get("avatar_id")
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        raise ToolError("avatar.avatar_id must match [a-z0-9_-]{3,40}")
    name = avatar.get("display_name")
    if not isinstance(name, str) or not name.strip():
        raise ToolError("avatar.display_name must be a non-empty string")
    if len(name) > DISPLAY_NAME_MAX:
        raise ToolError(f"avatar.display_name must be at most {DISPLAY_NAME_MAX} characters")
    origin = avatar.get("origin_world")
    if not isinstance(origin, str) or not origin.strip():
        raise ToolError("avatar.origin_world must be a non-empty string")
    if len(origin) > TEXT_FIELD_MAX:
        raise ToolError(f"avatar.origin_world must be at most {TEXT_FIELD_MAX} characters")
    checked = {"avatar_id": avatar_id, "display_name": name, "origin_world": origin}
    checked["skills"] = _skill_map(avatar.get("skills", {}), "avatar.skills")
    if "suspended_skills" in avatar:
        checked["suspended_skills"] = _skill_map(avatar["suspended_skills"], "avatar.suspended_skills")
    if "height_m" in avatar:
        height = avatar["height_m"]
        low, high = HEIGHT_RANGE
        if isinstance(height, bool) or not isinstance(height, (int, float)) or not low <= height <= high:
            raise ToolError(f"avatar.height_m must be a number in [{low}, {high}]")
        checked["height_m"] = height
    if "combat_level_normalized" in avatar:
        level = avatar["combat_level_normalized"]
        low, high = COMBAT_LEVEL_RANGE
        if isinstance(level, bool) or not isinstance(level, int) or not low <= level <= high:
            raise ToolError(f"avatar.combat_level_normalized must be an integer between {low} and {high}")
        checked["combat_level_normalized"] = level
    if "titles" in avatar:
        titles = avatar["titles"]
        if (not isinstance(titles, list) or len(titles) > MAX_TITLES
                or not all(isinstance(t, str) and t.strip() and len(t) <= MAX_TITLE_CHARS for t in titles)):
            raise ToolError(f"avatar.titles must be a list of at most {MAX_TITLES} non-empty strings "
                            f"of at most {MAX_TITLE_CHARS} characters")
        checked["titles"] = list(titles)
    if "exclusive_items_count" in avatar:
        count = avatar["exclusive_items_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ToolError("avatar.exclusive_items_count must be a non-negative integer")
        checked["exclusive_items_count"] = count
    return checked


def _printable(value: str) -> bool:
    """YAML can carry any printable scalar; DEL, C1 controls and noncharacters are refused."""
    return all(ch.isprintable() for ch in value)


def check_packet(packet: Any) -> None:
    """Refuse to hand back a packet that the repository's packet schema would reject."""
    if not isinstance(packet, dict):
        raise ToolError("the conversion did not produce an object")
    problems: list[str] = []
    if packet.get("schema") != PACKET_SCHEMA_ID:
        problems.append("schema")
    avatar_id = packet.get("avatar_id")
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        problems.append("avatar_id")
    name = packet.get("display_name")
    if not isinstance(name, str) or not 1 <= len(name) <= DISPLAY_NAME_MAX:
        problems.append("display_name")
    height = packet.get("height_m")
    low, high = HEIGHT_RANGE
    if isinstance(height, bool) or not isinstance(height, (int, float)) or not low <= height <= high:
        problems.append("height_m")
    level = packet.get("combat_level_normalized")
    low, high = COMBAT_LEVEL_RANGE
    if isinstance(level, bool) or not isinstance(level, int) or not low <= level <= high:
        problems.append("combat_level_normalized")
    for field in ("skills", "suspended_skills"):
        skills = packet.get(field, {})
        if not isinstance(skills, dict) or any(
                isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1000
                for v in skills.values()):
            problems.append(field)
    if not isinstance(packet.get("titles"), list):
        problems.append("titles")
    vaulted = packet.get("vaulted_origin_assets")
    if not (isinstance(vaulted, dict) and isinstance(vaulted.get("currency_vaulted"), bool)
            and isinstance(vaulted.get("exclusive_items_count"), int)
            and not isinstance(vaulted.get("exclusive_items_count"), bool)
            and vaulted["exclusive_items_count"] >= 0):
        problems.append("vaulted_origin_assets")
    if not isinstance(packet.get("integrity_hash"), str) or not INTEGRITY_RE.match(packet["integrity_hash"]):
        problems.append("integrity_hash")
    if problems:
        raise ToolError("the conversion produced a packet outside nexus/character-conversion.schema.json: "
                        + ", ".join(problems))


def check_scaffold_inputs(args: dict) -> tuple[str, str, str]:
    zone_id = args.get("zone_id")
    name = args.get("name")
    en_name = args.get("en_name", "")
    if not isinstance(zone_id, str) or not ZONE_ID_RE.match(zone_id):
        raise ToolError("zone_id must match [a-z0-9][a-z0-9-]{0,31}")
    if not isinstance(name, str):
        raise ToolError("name must be a string")
    name = " ".join(name.split())
    if not name:
        raise ToolError("name must not be empty")
    if len(name) > 80:
        raise ToolError("name must be at most 80 characters")
    if not _printable(name):
        raise ToolError("name must not contain control characters or unassigned code points")
    if not isinstance(en_name, str):
        raise ToolError("en_name must be a string")
    en_name = " ".join(en_name.split()) or name
    if len(en_name) > 120:
        raise ToolError("en_name must be at most 120 characters")
    if not _printable(en_name):
        raise ToolError("en_name must not contain control characters or unassigned code points")
    for field, value in (("name", name), ("en_name", en_name)):
        # The scaffolded quest body is scanned for `world_flag.X = true`; a name must not add one.
        if "=" in value or runtime.FLAG_SET_RE.search(value):
            raise ToolError(f"{field} must not contain '=' or a world_flag.<name> = true pattern: "
                            "the scaffolded text is scanned for flag declarations")
    return zone_id, name, en_name


def _close_descriptors(fds: list[int]) -> None:
    """Close and forget every descriptor in the list (it is the finalizer's only argument)."""
    while fds:
        with contextlib.suppress(OSError):
            os.close(fds.pop())


class SeedServer:
    """One MCP session over one trusted pack root.

    The root and the repository checkout are opened once, here, checked with fstat, and their two
    descriptors are kept until `close()`. A request opens "." relative to the retained descriptor
    (same inode, fresh directory position) and works relative to that; nothing reopens either
    directory by pathname, so replacing the root, or an ancestor of it, after startup cannot change
    which directory is trusted. Where descriptor-relative filesystem access is not available (see
    fs_support_problem) the server refuses to start.
    """

    def __init__(self, root: Path | str):
        problem = fs_support_problem()
        if problem:
            raise StartupError(f"unsupported platform: {problem}; the descriptor-based containment "
                               "checks cannot run here, so the server does not start")
        self._fds: list[int] = []
        self._finalizer = weakref.finalize(self, _close_descriptors, self._fds)
        self.root_fd = self.repo_fd = -1
        try:
            try:
                self.root_fd = open_root(root, "pack root", follow_symlinks=True)
            except ToolError as exc:
                raise StartupError(f"--root {os.fspath(root)!r} cannot be used: {exc}") from None
            self._fds.append(self.root_fd)
            # A live directory has a link count above 0 almost everywhere; a filesystem that reports 0 for
            # one cannot tell "removed" from "present", so the removal check is only armed where it can work.
            self._detect_removal = os.fstat(self.root_fd).st_nlink > 0
            try:
                self.repo_fd = open_root(REPO_DIR, "repository checkout")
                self._fds.append(self.repo_fd)
                self.templates = template_names(self.repo_fd)
                self.nexus = load_repo_module(self.repo_fd, ["scripts", "nexus_convert.py"],
                                              "seed_nexus_convert")
            except ToolError as exc:
                raise StartupError(str(exc)) from None
            self.tools: dict[str, Tool] = self._build_tools()
        except BaseException:
            self.close()
            raise
        self.initialized = False
        self.protocol_version: str | None = None

    def close(self) -> None:
        """Close the retained descriptors (the server's shutdown; safe to call twice)."""
        self._finalizer()
        self.root_fd = self.repo_fd = -1

    def __enter__(self) -> "SeedServer":
        return self

    def __exit__(self, *exc_info) -> None:
        self.close()

    def nexus_profiles(self) -> list[str]:
        return sorted(self.nexus.WORLD_PROFILES)

    def template(self, name: str) -> str:
        return read_template(self.repo_fd, name)

    # ---------------------------------------------------------------- tool registry

    def _build_tools(self) -> dict[str, Tool]:
        tools = [
            Tool(
                name="list_templates",
                description="列出 templates/ 裡的每個 Seed 範本（名稱、一行說明、大小）。唯讀。",
                input_schema=input_schema({}),
                output_schema=output_schema({
                    "templates": {"type": "array", "items": {
                        "type": "object", "additionalProperties": False,
                        "required": ["name", "description", "bytes"],
                        "properties": {"name": {"type": "string"},
                                       "description": {"type": "string"},
                                       "bytes": {"type": "integer", "minimum": 0}}}},
                }, ["templates"]),
                empty={"ok": False, "templates": []},
                handler=self.tool_list_templates,
            ),
            Tool(
                name="get_template",
                description="取得 templates/ 中指定範本的全文（name 必須是 list_templates 列出的檔名，不是路徑）。",
                input_schema=input_schema({"name": _text("list_templates 列出的檔名（例：quest.md），不是路徑",
                                                         minLength=1, maxLength=MAX_TEMPLATE_NAME_LENGTH)},
                                          ["name"]),
                output_schema=output_schema({
                    "name": {"type": ["string", "null"]},
                    "bytes": {"type": "integer", "minimum": 0},
                    "truncated": {"type": "boolean"},
                    "text": {"type": "string"},
                }, ["name", "bytes", "truncated", "text"]),
                empty={"ok": False, "name": None, "bytes": 0, "truncated": False, "text": ""},
                handler=self.tool_get_template,
            ),
            Tool(
                name="get_spec",
                description=("取得一份規格全文。name 只接受白名單：" + "、".join(SPECS) + "。唯讀。"),
                input_schema=input_schema({"name": _text("規格名稱（白名單）", enum=sorted(SPECS))}, ["name"]),
                output_schema=output_schema({
                    "name": {"type": ["string", "null"]},
                    "path": {"type": ["string", "null"]},
                    "bytes": {"type": "integer", "minimum": 0},
                    "truncated": {"type": "boolean"},
                    "text": {"type": "string"},
                }, ["name", "path", "bytes", "truncated", "text"]),
                empty={"ok": False, "name": None, "path": None, "bytes": 0,
                       "truncated": False, "text": ""},
                handler=self.tool_get_spec,
            ),
            Tool(
                name="validate_zone",
                description=("用 kernel runtime 的嚴格載入器驗證 --root 底下的一個區域目錄"
                             "（README.md／environment.yaml／npcs／quests），回傳所有錯誤。唯讀。"),
                input_schema=input_schema({"path": _text("區域目錄，相對於 --root（例：zones/zone-001）；不可是絕對路徑，不可含 ..",
                                                         minLength=1, maxLength=MAX_PATH_LENGTH)},
                                          ["path"]),
                output_schema=output_schema(ZONE_OUTPUT, ZONE_OUTPUT_REQUIRED),
                empty=dict(ZONE_EMPTY),
                handler=self.tool_validate_zone,
            ),
            Tool(
                name="validate_zone_files",
                description=("不必先寫檔案就能驗證一組區域檔案：{relpath: 內容} 加選填的 world-pack.yaml 內容，"
                             "寫進私有暫存目錄後用同一套嚴格載入器驗證，結束即刪除。"),
                input_schema=input_schema({
                    "files": {"type": "object", "minProperties": 1, "maxProperties": MAX_FILES,
                              "propertyNames": {"pattern": "^" + ZONE_FILE_PATTERN + "$"},
                              "additionalProperties": {"type": "string", "maxLength": MAX_FILE_BYTES},
                              "description": "relpath → 檔案內容。relpath 只能是 README.md、environment.yaml、npcs/<slug>.md、"
                                             "quests/<slug>.md（slug 為 [a-z0-9][a-z0-9-]{0,63}）；最多 64 個檔案，"
                                             "單檔最多 256 KiB（UTF-8 位元組），合計最多 2 MiB"},
                    "world_pack": _text("world-pack.yaml 的內容；不給就沒有世界設定檔，驗證會回報找不到它",
                                        maxLength=MAX_FILE_BYTES),
                }, ["files"]),
                output_schema=output_schema(ZONE_OUTPUT, ZONE_OUTPUT_REQUIRED),
                empty=dict(ZONE_EMPTY),
                handler=self.tool_validate_zone_files,
            ),
            Tool(
                name="audit_pack",
                description="對 --root 底下的世界包執行 runtime 的 --audit（strict），回傳報告與結束碼。唯讀。",
                input_schema=input_schema({"path": _text("要稽核的目錄，相對於 --root（. 是整個世界包）；不可是絕對路徑，不可含 ..",
                                                         minLength=1, maxLength=MAX_PATH_LENGTH)},
                                          ["path"]),
                output_schema=output_schema({
                    "exit_status": {"type": "integer"},
                    "report": {"type": "string"},
                }, ["exit_status", "report"]),
                # An audit that could not run (bad arguments, a path that cannot be audited) is status 2,
                # the runtime's "the audit never started": the default of every failure payload.
                empty={"ok": False, "exit_status": 2, "report": ""},
                handler=self.tool_audit_pack,
                failure_field="report",
            ),
            Tool(
                name="nexus_convert",
                description=("用 scripts/nexus_convert.py 的規則把角色轉換到另一個世界設定檔，"
                             "回傳含 integrity_hash 的 packet。target_profile 只接受 schema enum 列出的值。"),
                input_schema=input_schema({
                    "avatar": AVATAR_SCHEMA,
                    "target_profile": _text("目標世界設定檔（scripts/nexus_convert.py 的 WORLD_PROFILES）",
                                            enum=self.nexus_profiles()),
                }, ["avatar", "target_profile"]),
                output_schema=output_schema({"packet": {"type": ["object", "null"]}}, ["packet"]),
                empty={"ok": False, "packet": None},
                handler=self.tool_nexus_convert,
            ),
            Tool(
                name="scaffold_zone",
                description=("依 templates/ 產生一個最小合規區域（回傳內容、不寫檔）："
                             "files 加上 world_pack，直接交給 validate_zone_files 就會通過。"),
                input_schema=input_schema({
                    "zone_id": _text("區域 id，[a-z0-9][a-z0-9-]{0,31}；NPC、任務與旗標的 id 都由它衍生",
                                     pattern="^" + ZONE_ID_PATTERN + "$", minLength=1, maxLength=32),
                    "name": _text("區域名稱（最多 80 字元；不可含 =）", minLength=1, maxLength=80),
                    "en_name": _text("英文名稱（選填，最多 120 字元；省略時同 name；不可含 =）", maxLength=120),
                }, ["zone_id", "name"]),
                output_schema=output_schema({
                    "files": {"type": "object", "additionalProperties": {"type": "string"}},
                    "world_pack": {"type": "string"},
                }, ["files", "world_pack"]),
                empty={"ok": False, "files": {}, "world_pack": ""},
                handler=self.tool_scaffold_zone,
            ),
        ]
        return {tool.name: tool for tool in tools}

    # ---------------------------------------------------------------- path handling

    def parts(self, value: Any) -> tuple[str, list[str]]:
        rel = clean_relpath(value, "path", allow_root=True)
        return rel, ([] if rel == "." else rel.split("/"))

    def pack_fd(self) -> int:
        """A fresh descriptor for the retained root directory (see reopen); the caller closes it."""
        if self.root_fd < 0:
            raise ToolError("the server has been shut down")
        return reopen(self.root_fd, "pack root", detect_removal=self._detect_removal)

    def load_zone(self, target: Path, boundary: Path):
        # BaseException-only failures (the termination signal) are deliberately not caught here:
        # `except SystemExit` must not turn "the supervisor asked us to stop" into a tool error.
        try:
            return runtime.load_zone(target, boundary=boundary, limits=LIMITS)
        except SystemExit as exc:
            raise ToolError(str(exc) or "zone path rejected by the runtime") from None
        except OSError as exc:
            raise ToolError(f"cannot read the zone: {exc.strerror or exc}") from None

    # ---------------------------------------------------------------- tools

    def tool_list_templates(self, args: dict) -> tuple[dict, str]:
        entries = []
        for name in self.templates:
            try:
                text = self.template(name)
            except ToolError as exc:            # one file that cannot be read must not hide the others
                entries.append({"name": name, "description": f"(unreadable: {clip_chars(str(exc), 120)})", "bytes": 0})
                continue
            entries.append({"name": name,
                            "description": template_description(name, text),
                            "bytes": utf8_len(text)})
        lines = [f"templates/（{len(entries)} 個檔案）"]
        lines += [f"- {e['name']}（{e['bytes']} bytes）：{e['description']}" for e in entries]
        return {"ok": True, "templates": entries}, "\n".join(lines)

    def tool_get_template(self, args: dict) -> tuple[dict, str]:
        name = args.get("name")
        if not isinstance(name, str) or len(name) > MAX_TEMPLATE_NAME_LENGTH or name not in self.templates:
            raise ToolError(f"unknown template {bounded_repr(name)}; known templates: "
                            + clip_chars(", ".join(self.templates), MAX_ECHO_CHARS))
        text = self.template(name)
        clipped, truncated = clip_text(text, MAX_RESULT_TEXT_BYTES)
        structured = {"ok": True, "name": name, "bytes": utf8_len(text),
                      "truncated": truncated, "text": clipped}
        return structured, clipped

    def tool_get_spec(self, args: dict) -> tuple[dict, str]:
        name = args.get("name")
        if not isinstance(name, str) or name not in SPECS:
            raise ToolError(f"unknown spec {bounded_repr(name)}; known specs: "
                            + clip_chars(", ".join(sorted(SPECS)), MAX_ECHO_CHARS))
        text = read_repo_text(self.repo_fd, SPECS[name].split("/"), SPECS[name])
        clipped, truncated = clip_text(text, MAX_RESULT_TEXT_BYTES)
        structured = {"ok": True, "name": name, "path": SPECS[name],
                      "bytes": utf8_len(text), "truncated": truncated, "text": clipped}
        return structured, clipped

    def tool_validate_zone(self, args: dict) -> tuple[dict, str]:
        rel, parts = self.parts(args.get("path"))
        with private_scratch() as scratch:
            root_fd = self.pack_fd()
            try:
                zone_dir = snapshot_zone_tree(root_fd, parts, rel, scratch)
            finally:
                os.close(root_fd)
            scratch.verify()                   # the runtime reads by path: it must still be the pinned directory
            zone = self.load_zone(zone_dir, boundary=scratch.path)
            scratch.verify()                   # ...and must have been all along, or what it read is not ours
            summary = zone_summary(zone)
        return summary, zone_text(rel, summary, zone.error_total)

    def tool_validate_zone_files(self, args: dict) -> tuple[dict, str]:
        files = args.get("files")
        if not isinstance(files, dict):
            raise ToolError("files must be an object mapping relpath to file content")
        if not files:
            raise ToolError("files must not be empty")
        if len(files) > MAX_FILES:
            raise ToolError(f"too many files: {len(files)} (max {MAX_FILES})")
        checked: list[tuple[str, str]] = []
        total = 0
        for rel, content in files.items():
            check_zone_relpath(rel)
            if not isinstance(content, str):
                raise ToolError(f"{rel}: content must be a string")
            size = utf8_len(content)
            if size > MAX_FILE_BYTES:
                raise ToolError(f"{rel}: {size} bytes exceeds the {MAX_FILE_BYTES}-byte limit per file")
            total += size
            checked.append((rel, content))
        # Presence is what decides, not truthiness or `is not None`: an explicit null is a value of the
        # wrong type (the input schema says string), not a way to leave the argument out.
        has_world_pack = "world_pack" in args
        world_pack = args.get("world_pack")
        if has_world_pack:
            if not isinstance(world_pack, str):
                raise ToolError("world_pack must be a string holding world-pack.yaml")
            size = utf8_len(world_pack)
            if size > MAX_FILE_BYTES:
                raise ToolError(f"world_pack: {size} bytes exceeds the {MAX_FILE_BYTES}-byte limit")
            total += size
        if total > MAX_TOTAL_BYTES:
            raise ToolError(f"total input is {total} bytes and exceeds the {MAX_TOTAL_BYTES}-byte limit "
                            "(world_pack included)")
        with private_scratch() as scratch:
            if has_world_pack:
                scratch.write(["world-pack.yaml"], world_pack.encode("utf-8"))
            for rel, content in checked:
                scratch.write(["zones", "zone", *rel.split("/")], content.encode("utf-8"))
            zone_dir = scratch.path / "zones" / "zone"
            scratch.verify()                   # the runtime reads by path: it must still be the pinned directory
            zone = self.load_zone(zone_dir, boundary=scratch.path)
            scratch.verify()                   # ...and must have been all along, or what it read is not ours
            summary = zone_summary(zone)
        return summary, zone_text("validate_zone_files", summary, zone.error_total)

    def tool_audit_pack(self, args: dict) -> tuple[dict, str]:
        # A failure before the audit runs (bad path, unreadable tree, over budget) is a ToolError:
        # call_tool turns it into an isError result whose exit_status is the default 2.
        rel, parts = self.parts(args.get("path"))
        with private_scratch() as scratch:
            pack_fd = make_dir_at(scratch.fd, "pack")
            try:
                root_fd = self.pack_fd()
                try:
                    # the scratch directory may sit inside the audited tree: it is skipped by identity
                    snapshot_tree(root_fd, parts, rel, pack_fd, skip=scratch.identity)
                finally:
                    os.close(root_fd)
            finally:
                os.close(pack_fd)
            scratch.verify()                   # the runtime reads by path: it must still be the pinned directory
            audit = runtime.run_audit_report(scratch.path / "pack", strict=True, max_zones=MAX_AUDIT_ZONES,
                                             limits=LIMITS)
            scratch.verify()                   # ...and must have been all along, or what it read is not ours
        text = audit.text
        structured = {"ok": audit.code == 0, "exit_status": audit.code, "report": text}
        # Whether the report will be cut is decided on what is finally serialized (the text appears
        # twice, and JSON escaping makes a newline-heavy text bigger than it looks), not on the raw
        # length. When the runtime already left lines out, or the pair is over budget, the count of the
        # complete report goes first in both copies: build_result cuts tails, never the head. The count is
        # the runtime's own counter, not a count of the lines that are still here.
        pair = {"content": [{"type": "text", "text": text}], "structuredContent": structured,
                "isError": audit.code != 0}
        if audit.truncated or serialized_size(pair) > MAX_RESULT_BYTES:
            text = audit_truncation_header(audit.failed) + text
            structured["report"] = text
        return structured, text

    def tool_nexus_convert(self, args: dict) -> tuple[dict, str]:
        avatar = check_avatar(args.get("avatar"))
        target = args.get("target_profile")
        profiles = self.nexus_profiles()
        if not isinstance(target, str) or target not in profiles:
            raise ToolError(f"unknown target_profile {bounded_repr(target)}; valid profiles: "
                            + ", ".join(profiles))
        try:
            packet = self.nexus.convert_avatar(avatar, target)
        except ValueError as exc:
            raise ToolError(clip_chars(str(exc), MAX_ECHO_CHARS)) from None
        check_packet(packet)
        return {"ok": True, "packet": packet}, json.dumps(packet, ensure_ascii=False, indent=2)

    def tool_scaffold_zone(self, args: dict) -> tuple[dict, str]:
        zone_id, name, en_name = check_scaffold_inputs(args)
        qid = f"q-{zone_id}-intro"
        npc_id = f"npc-{zone_id}-keeper"
        # The flag name comes from the zone id alone (the id is [a-z0-9-]), never from `name`.
        flag = NAME_PART_RE.sub("_", zone_id) + "_intro_done"
        if flag[0].isdigit():
            flag = "z_" + flag

        readme = self.template("zone-README.md")
        readme = replace_line(readme, "zone_id: ", f"zone_id: {yaml_str(zone_id)}", "zone-README.md")
        readme = replace_line(readme, "name: ", f"name: {yaml_str(name)}", "zone-README.md")
        readme = replace_line(readme, "en_name: ", f"en_name: {yaml_str(en_name)}", "zone-README.md")
        readme = replace_line(readme, "# Zone 001", f"# {zone_id}：{name}", "zone-README.md")

        env = self.template("environment.yaml")
        env = replace_line(env, "zone_id: ", f"zone_id: {yaml_str(zone_id)}", "environment.yaml")
        env = replace_line(env, "zone_name: ", f"zone_name: {yaml_str(name)}", "environment.yaml")

        npc = self.template("npc-persona.md")
        npc = replace_line(npc, "npc_id: ", f"npc_id: {yaml_str(npc_id)}", "npc-persona.md")

        quest = self.template("quest.md")
        quest = replace_line(quest, "quest_id: ", f"quest_id: {yaml_str(qid)}", "quest.md")
        quest = replace_line(quest, "title: ", f"title: {yaml_str(name + '：入門委託')}", "quest.md")
        quest = replace_line(quest, "zone_id: ", f"zone_id: {yaml_str(zone_id)}", "quest.md")
        quest = replace_line(quest, "# 委託：", f"# 委託：{name} 入門委託", "quest.md")
        quest = replace_once(quest, "world_flag.zone001_bell_restored", f"world_flag.{flag}", "quest.md")
        declared = set(runtime.FLAG_SET_RE.findall(quest))
        if declared != {flag}:
            raise ToolError("the scaffolded quest would declare world flags "
                            f"{sorted(declared)} instead of [{flag}]; refusing to return it")

        world_pack = self.template("world-pack.yaml")
        world_pack = replace_line(world_pack, "world_id: ", f"world_id: {yaml_str(zone_id + '-world')}",
                                  "world-pack.yaml")
        world_pack = replace_line(world_pack, "display_name: ", f"display_name: {yaml_str(name)}",
                                  "world-pack.yaml")

        files = {
            "README.md": readme,
            "environment.yaml": env,
            f"npcs/{npc_id}.md": npc,
            f"quests/{qid}.md": quest,
        }
        payload = {"files": files, "world_pack": world_pack}
        lines = [f"已依 templates/ 產生區域 {zone_id}（{len(files)} 個檔案；尚未寫入磁碟）"]
        lines += [f"- {rel}（{utf8_len(text)} bytes）" for rel, text in files.items()]
        lines += [f"- world_pack：world-pack.yaml（{utf8_len(world_pack)} bytes）",
                  f"旗標：{flag}；NPC id：{npc_id}；任務 id：{qid}",
                  "下一步：把下面 JSON 的 files 與 world_pack 交給 validate_zone_files，"
                  "errors 清空後再寫入磁碟。",
                  "",
                  "```json",
                  json.dumps(payload, ensure_ascii=False, indent=2),
                  "```"]
        text = "\n".join(lines)
        if utf8_len(text) > MAX_RESULT_TEXT_BYTES:
            raise ToolError("scaffold output does not fit in one tool result")
        return {"ok": True, **payload}, text

    # ---------------------------------------------------------------- JSON-RPC

    def error(self, req_id, code: int, message: str) -> dict:
        """An error response in the form the negotiated protocol version allows (see rpc_error)."""
        return rpc_error(req_id, code, message,
                         omit_null_id=self.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION)

    def tool_specs(self) -> list[dict]:
        return [tool.spec() for tool in self.tools.values()]

    def initialize(self, params: dict) -> dict:
        if self.initialized:
            raise RpcError(-32600, "invalid request: initialize has already been answered "
                                   "in this session")
        requested = params.get("protocolVersion")
        if not isinstance(requested, str) or not requested.strip():
            raise RpcError(-32602, "invalid params: initialize needs a protocolVersion string")
        capabilities = params.get("capabilities")
        if not isinstance(capabilities, dict):
            raise RpcError(-32602, "invalid params: initialize needs a capabilities object")
        client = params.get("clientInfo")
        if not isinstance(client, dict):
            raise RpcError(-32602, "invalid params: initialize needs a clientInfo object")
        for key in ("name", "version"):
            value = client.get(key)
            if not isinstance(value, str) or not value.strip():
                raise RpcError(-32602, f"invalid params: clientInfo.{key} must be a non-empty string")
        version = (requested if requested in SUPPORTED_PROTOCOL_VERSIONS
                   else DEFAULT_PROTOCOL_VERSION)
        self.initialized = True
        self.protocol_version = version
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    def require_initialized(self, method: str) -> None:
        if not self.initialized:
            raise RpcError(-32002, f"server is not initialized: send initialize before {method}")

    def dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            return self.initialize(params)
        if method == "ping":                 # the liveness check is allowed before initialize
            return {}
        if method == "tools/list":
            self.require_initialized(method)
            if "cursor" in params:           # this server never issues one: whatever comes back is invalid
                if not isinstance(params["cursor"], str):
                    raise RpcError(-32602, "invalid params: cursor must be a string")
                raise RpcError(-32602, "invalid params: this server lists every tool in one page and "
                                       "never issues a cursor, so no cursor is valid")
            return {"tools": self.tool_specs()}
        if method == "tools/call":
            self.require_initialized(method)
            return self.call_tool(params)
        raise RpcError(-32601, f"method not found: {clip_chars(method, MAX_ECHO_CHARS)}")

    def call_tool(self, params: dict) -> dict:
        # `params.task` is deliberately not looked at. This server declares no `tasks` capability, and
        # the 2025-11-25 task rules say a receiver without it processes the request normally and
        # ignores the task augmentation: the tool runs once, and the result is the ordinary one.
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(-32602, "invalid params: tools/call needs a tool name")
        if "arguments" in params:            # an explicit null is not the same as no arguments
            arguments = params["arguments"]
            if not isinstance(arguments, dict):
                raise RpcError(-32602, "invalid params: arguments must be an object")
        else:
            arguments = {}
        tool = self.tools.get(name)
        if tool is None:
            raise RpcError(-32602, f"unknown tool: {clip_chars(name, MAX_ECHO_CHARS)}")
        known = set(tool.input_schema["properties"])
        unknown = set(arguments) - known
        missing = [key for key in tool.input_schema.get("required", []) if key not in arguments]
        if unknown or missing:
            problems = []
            if missing:
                problems.append(f"missing argument(s) {missing}")
            if unknown:
                problems.append(f"unknown argument(s) {describe_names(unknown)}")
            # a model can fix its own arguments, so this is a tool result, not a protocol error
            return tool_failure(tool, "invalid input: " + "; ".join(problems)
                                + f"; allowed arguments: {sorted(known)}")
        try:
            structured, text = tool.handler(arguments)
        except ToolError as exc:
            return tool_failure(tool, str(exc))
        # ok: false is a tool-level failure (bad input or a failed validation), reported as a result
        return build_result(tool, structured, text)

    def process(self, raw: bytes) -> dict | list | None:
        """One request line in; one response out: an object, an array for a batch, None for nothing."""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return self.error(None, -32700, "parse error: request is not valid UTF-8")
        try:
            message = json.loads(text, parse_constant=_reject_constant)
        except _NonFiniteNumber:
            return self.error(None, -32700, "parse error: NaN and Infinity are not valid JSON")
        except (ValueError, RecursionError):
            return self.error(None, -32700, "parse error: request is not valid JSON")
        if isinstance(message, list):
            return self.process_batch(message)
        return self.process_message(message)

    def process_batch(self, items: list) -> dict | list | None:
        """A JSON array. Only a session that negotiated 2025-03-26 may send one: that revision
        requires receivers to accept batches, and every later revision removed them.

        The line as a whole is either an array this session may send, or it is rejected; everything
        else is judged per member (JSON-RPC 2.0 section 6). Each member is classified and answered on
        its own: a notification gets nothing, a request gets its own result or error, and a member
        that cannot be used (not an object, an unpaired surrogate, a number that is not finite) gets
        an error of its own without taking the answers to its neighbours with it. The size limit is a
        limit on the *work*: the first MAX_BATCH_ITEMS requests run, a later one is answered with an
        error and not run. Notifications and responses cost nothing and do not count.
        """
        if self.protocol_version != BATCH_PROTOCOL_VERSION:
            return self.error(None, -32600, "invalid request: batch arrays are only accepted in a session "
                                            f"that negotiated protocol version {BATCH_PROTOCOL_VERSION} "
                                            "(send one object per line)")
        if not items:
            return self.error(None, -32600, "invalid request: an empty batch")
        gate = _BatchGate(MAX_BATCH_ITEMS)
        responses = [response for response in (self.process_message(item, gate) for item in items)
                     if response is not None]            # notifications (and responses) get none
        return responses or None                         # never an empty array

    def unusable(self, message, problem: str) -> dict | None:
        """The answer to a message that is JSON but cannot be written back as UTF-8 JSON.

        That is an unpaired surrogate escape or a number that is not finite. What can still be told
        from the message decides: a response is ignored like every response, a notification is never
        answered (not even about this), a request is answered with its own id when that id is itself
        sound, and anything else gets one error with no id.
        """
        echo = None
        if isinstance(message, dict):
            if "method" not in message and ("result" in message or "error" in message):
                return None
            if "id" not in message and isinstance(message.get("method"), str):
                return None
            echo = message.get("id")
            if isinstance(echo, str):
                echo = None if _SURROGATE_RE.search(echo) else echo     # the id itself may be the lone surrogate
            elif not _valid_id(echo):
                echo = None
        return self.error(echo, -32700, f"parse error: request contains {problem}")

    def process_message(self, message, gate: "_BatchGate | None" = None) -> dict | None:
        """One JSON value that should be a request, notification or response object."""
        problem = unwritable_reason(message)
        if problem is not None:
            return self.unusable(message, problem)
        if not isinstance(message, dict):
            return self.error(None, -32600, "invalid request: expected a JSON-RPC object")
        # Classify responses first: this server never sends a request, so anything that carries
        # result/error and no method is a response and is ignored — whatever its id looks like.
        if "method" not in message and ("result" in message or "error" in message):
            return None
        is_request = "id" in message
        req_id = message.get("id")
        echo_id = req_id if (is_request and _valid_id(req_id)) else None
        if message.get("jsonrpc") != "2.0":
            return self.error(echo_id, -32600, 'invalid request: jsonrpc must be "2.0"')
        method = message.get("method")
        if not isinstance(method, str) or not method:
            return self.error(echo_id, -32600, "invalid request: method must be a non-empty string")
        if is_request and not _valid_id(req_id):
            return self.error(None, -32600, "invalid request: id must be a string or an integer")
        if method.startswith("notifications/"):
            if is_request:
                return self.error(req_id, -32601, f"method not found: {clip_chars(method, MAX_ECHO_CHARS)}")
            return None                  # client notifications are never answered
        if not is_request:
            return None                      # a notification never gets a response
        if "params" in message:              # an explicit null is not the same as omitted
            params = message["params"]
            if not isinstance(params, dict):
                return self.error(req_id, -32602, "invalid params: params must be an object")
        else:
            params = {}
        if gate is not None and not gate.take():
            return self.error(req_id, -32600, f"invalid request: a batch runs at most {MAX_BATCH_ITEMS} "
                                              "requests and this one was not run (send it in another line)")
        try:
            result = self.dispatch(method, params)
        except RpcError as exc:
            return self.error(req_id, exc.code, exc.message)
        except Exception as exc:             # never let one call kill the loop
            traceback.print_exc(file=sys.stderr)
            return self.error(req_id, -32603, f"internal error: {type(exc).__name__}")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    # ---------------------------------------------------------------- transport

    def write(self, stdout, payload: dict | list) -> bool:
        data = encode_message(payload, omit_null_id=self.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION)
        try:
            stdout.write(data)
            stdout.flush()
        except (OSError, ValueError):        # a closed pipe, EIO, ECONNRESET, a closed file: nobody is listening
            return False
        return True

    def serve(self, stdin, stdout) -> int:
        while True:
            if _terminating is not None:     # a signal whose exception was lost on the way up still ends the server
                raise TerminationSignal(_terminating)
            try:
                line = self.read_line(stdin)
            except (OSError, ValueError):
                break
            if line is None:
                break
            if line is OVERSIZE:
                if not self.write(stdout, self.error(
                        None, -32600, f"request line exceeds the {MAX_REQUEST_BYTES}-byte limit")):
                    break
                continue
            if not line.strip():
                continue
            try:
                response = self.process(line)
            except Exception as exc:         # last resort: the loop keeps serving whatever happens
                traceback.print_exc(file=sys.stderr)
                response = self.error(None, -32603, f"internal error: {type(exc).__name__}")
            if response is not None and not self.write(stdout, response):
                break
        return 0

    @staticmethod
    def read_line(stream):
        """One line, at most MAX_REQUEST_BYTES of content; OVERSIZE when the limit is passed.
        The terminator (LF or CRLF) is read and does not count against the limit."""
        chunk = stream.readline(MAX_REQUEST_BYTES + 2)
        if not chunk:
            return None
        terminated = chunk.endswith(b"\n")
        content = chunk[:-1] if terminated else chunk
        if terminated and content.endswith(b"\r"):
            content = content[:-1]
        if len(content) > MAX_REQUEST_BYTES:
            if not terminated:
                while True:                   # drain the rest so the stream stays in sync
                    rest = stream.readline(MAX_REQUEST_BYTES + 2)
                    if not rest or rest.endswith(b"\n"):
                        break
            return OVERSIZE
        return chunk


class _BatchGate:
    """How many more requests of one batch may run."""

    def __init__(self, limit: int):
        self.left = limit

    def take(self) -> bool:
        if self.left <= 0:
            return False
        self.left -= 1
        return True


class _Oversize:
    """Sentinel: the request line was longer than MAX_REQUEST_BYTES."""


OVERSIZE = _Oversize()


# --------------------------------------------------------------------------- entry point


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        description="The Seed — MCP stdio server (read-only specs and templates, offline zone validation)")
    parser.add_argument("--root", default=".",
                        help="trusted pack root for zone validation (default: current directory)")
    args = parser.parse_args(argv)
    for name in ("SIGTERM", "SIGHUP"):    # either would otherwise kill the process with a temporary directory still on disk
        try:
            signal.signal(getattr(signal, name), _exit_on_signal)
        except (AttributeError, ValueError):     # no such signal here, or not the main thread: nothing to install
            pass
    out = sys.stdout.buffer
    sys.stdout = sys.stderr               # anything that is not a protocol message goes to stderr
    server = None
    try:
        server = SeedServer(args.root)
        return server.serve(sys.stdin.buffer, out)
    except StartupError as exc:           # unsupported platform, unusable --root or checkout
        print(f"seed_mcp: {exc}", file=sys.stderr)
        return 2
    except KeyboardInterrupt:
        return 130
    except TerminationSignal as exc:      # raised by the signal handler
        return exc.code
    finally:
        if server is not None:
            server.close()                # the retained root and checkout descriptors


if __name__ == "__main__":
    sys.exit(main())
