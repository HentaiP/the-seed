"""The MCP tools of The Seed, without a transport.

They serve The Seed's specs and templates to a coding agent and let it run a write → validate → fix loop for new zones,
entirely offline: `list_templates`, `get_template`, `get_spec`, `validate_zone`, `validate_zone_files`, `audit_pack`,
`nexus_convert` and `scaffold_zone`. `theseed.mcp.stdio` serves them over stdin/stdout; another transport can serve the
same `SeedTools`.

Trust boundary
--------------
The pack root is the trusted root (`--root`). Every path argument is a path relative to it: absolute paths, `..`, NUL
bytes and backslashes are refused, and the path must stay inside the root. Packs are read by `theseed.pack` through
`theseed.fs` and by nothing else: every file is opened by walking down from the root's descriptor with `O_NOFOLLOW`,
one component at a time, its type is checked with `fstat()` before anything is read, at most a fixed number of bytes is
read, and directories are listed lazily through a descriptor. The budgets passed (`ValidationLimits`: entries visited,
bytes read, directory depth, YAML work, diagnostics, report size) are enforced there too, for every tool, and a spent
budget is a bounded error, never an exception. The repository's own `templates/` and specs are read the same way,
anchored at the checkout (`REPO_DIR`), never at the pack root. Both the root and the checkout are opened once, when the
tools are made, and kept open: renaming or replacing either, or an ancestor, afterwards changes nothing that is served.
Nothing here opens a socket or spawns a process.

Writes
------
Only `validate_zone_files` writes: the caller's file contents go into a private scratch directory (`theseed.fs.Scratch`)
that is removed when the call ends, however it ends; creating and removing it are sections a termination request
waits for (`theseed.mcp.termination`). The zone is then read back through the scratch directory's own descriptor.
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

from theseed.core.errors import BudgetSpent
from theseed.core.ids import FLAG_SET_RE
from theseed.core.limits import Meter, ValidationLimits
from theseed.core.text import bounded_repr
from theseed.fs.access import PackRoot, is_dir_beneath, scan_beneath
from theseed.fs.scratch import ScratchError, create_scratch, fs_support_problem
from theseed.nexus import convert as nexus_convert
from theseed.pack.auditing import run_audit_report
from theseed.pack.loader import check_chain, load_zone_at, read_text

from . import termination


def _checkout() -> Path:
    """The repository checkout this package belongs to: the nearest directory above it that holds `templates/` and the
    kernel spec (a checkout's `sdk/python/theseed-mcp/src/theseed/mcp`). A command line that knows better sets REPO_DIR."""
    here = Path(__file__).resolve()
    for parent in here.parents:
        if (parent / "templates").is_dir() and (parent / "kernel" / "KERNEL_SPEC.md").is_file():
            return parent
    return here.parents[6] if len(here.parents) > 6 else here.parent


#: The checkout whose templates/ and specs the tools serve (never the pack root).
REPO_DIR = _checkout()

MAX_RESULT_BYTES = 262_144         # one serialized tool result (content + structuredContent)
MAX_RESULT_TEXT_BYTES = MAX_RESULT_BYTES // 2     # text that a result carries twice
MAX_MESSAGE_BYTES = 4_096          # one error message, after clipping
MAX_DIAGNOSTIC_BYTES = 32_768      # all error strings of one result together
MAX_ERROR_ENTRY_CHARS = 400        # one error string (and never more than MAX_MESSAGE_BYTES)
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
MAX_REPO_FILE_BYTES = 1_048_576    # one template, spec or script of the checkout
MAX_TEMPLATE_ENTRIES = 1_024       # entries visited in templates/
MAX_TITLES = 64                    # nexus_convert: keeps a packet bounded
MAX_TITLE_CHARS = 200
TRUNCATION_MARKER = "\n…（內容超過上限，已截斷）"
OMISSION_PREFIX = "…另有 "           # starts the last errors[] entry when some errors are not listed
RESULT_TOO_LARGE = ("the result would exceed the 256 KiB response budget; "
                    "narrow the request and call the tool again")

#: YAML, file and reference-analysis budgets handed to the runtime: the same defaults its own command line uses.
LIMITS = ValidationLimits()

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


# --------------------------------------------------------------------------- scratch space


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
    termination._hold()
    try:
        scratch = create_scratch()
    except ScratchError as exc:            # no directory could be made: a tool error, like every other refusal
        termination._release()
        raise ToolError(str(exc)) from None
    except BaseException:
        termination._release()
        raise
    try:
        termination._release()
        yield scratch
    finally:
        received = None
        while True:
            try:
                termination._hold(received)
                break
            except termination.TerminationSignal as exc:
                received = exc.signum
        try:
            for problem in scratch.remove():
                print(f"seed_mcp: {problem}", file=sys.stderr)
        finally:
            termination._release()


# --------------------------------------------------------------------------- templates


def refusal(exc: OSError, path: Path) -> str:
    """Why `path` could not be opened, a link named as one (the kernel says ELOOP, or ENOTDIR, for it)."""
    if exc.errno in (errno.ELOOP, errno.ENOTDIR) and path.is_symlink():
        return "symlinks are refused"
    return exc.strerror or type(exc).__name__


def template_names(checkout: PackRoot | None = None) -> list[str]:
    """The regular files in templates/ of the checkout, sorted (dotfiles are not templates). `checkout` is the checkout
    the server opened at startup; without it REPO_DIR is opened for this one call."""
    meter = Meter(ValidationLimits(max_entries=MAX_TEMPLATE_ENTRIES))
    root = checkout if checkout is not None else REPO_DIR
    base = checkout.path if checkout is not None else REPO_DIR
    try:
        entries = scan_beneath(root, ["templates"], meter)
    except OSError as exc:
        raise ToolError("templates/ is missing from the repository checkout "
                        f"({refusal(exc, base / 'templates')})") from None
    except BudgetSpent:
        raise ToolError(f"templates/ holds more than {MAX_TEMPLATE_ENTRIES} entries") from None
    return [name for name, kind in entries if kind == "file" and not name.startswith(".")]


def read_repo_text(parts: list[str], label: str, checkout: PackRoot | None = None) -> str:
    """One text file of the checkout, read by the runtime's loader (no link on the way is followed): through the
    checkout the server opened at startup, or REPO_DIR opened for this one call."""
    problems: list[str] = []
    base = checkout.path if checkout is not None else REPO_DIR
    text = read_text(base.joinpath(*parts), label, problems, limit=MAX_REPO_FILE_BYTES,
                             root=checkout if checkout is not None else REPO_DIR)
    if text is None:
        raise ToolError(problems[0])
    return text


def read_template(name: str, checkout: PackRoot | None = None) -> str:
    if windows_device_stem(name):
        raise ToolError(f"template {bounded_repr(name)} is a reserved device name on Windows")
    text = read_repo_text(["templates", name], f"templates/{bounded_repr(name)}", checkout)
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


# --------------------------------------------------------------------------- the tools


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
        if "=" in value or FLAG_SET_RE.search(value):
            raise ToolError(f"{field} must not contain '=' or a world_flag.<name> = true pattern: "
                            "the scaffolded text is scanned for flag declarations")
    return zone_id, name, en_name


class SeedTools:
    """The tools over one trusted pack root, without a transport (`theseed.mcp.stdio.SeedServer` serves them).

    The root is opened once, here, and so is the repository checkout the specs and templates come from: every call
    reads them through those two descriptors (`theseed.fs.PackRoot`), so swapping either directory, or an ancestor of
    it, after startup cannot change what is served. Where the descriptor-relative calls are not available (see
    fs_support_problem) the tools refuse to start. `run_tool(tool, arguments)` runs one tool and returns its result;
    `close()` releases the two descriptors.
    """

    def __init__(self, root: Path | str):
        problem = fs_support_problem()
        if problem:
            raise StartupError(f"unsupported platform: {problem}; the descriptor-based containment "
                               "checks cannot run here, so the server does not start")
        shown = os.fspath(root)
        if not os.path.exists(root):
            raise StartupError(f"--root {shown!r} cannot be used: not found")
        if not os.path.isdir(root):
            raise StartupError(f"--root {shown!r} cannot be used: not a directory")
        try:          # the operator's own --root may be a symlink: resolved once, here, and pinned
            self.pack = PackRoot.open(root)
        except OSError as exc:
            raise StartupError(f"--root {shown!r} cannot be used: {exc.strerror or type(exc).__name__}") from None
        self.root = self.pack.path
        try:
            try:
                self.checkout = PackRoot.open(REPO_DIR)
            except OSError as exc:
                raise ToolError("templates/ is missing from the repository checkout "
                                f"({exc.strerror or type(exc).__name__})") from None
            self.templates = template_names(self.checkout)
        except ToolError as exc:
            self.close()
            raise StartupError(str(exc)) from None
        self.nexus = nexus_convert
        self.tools: dict[str, Tool] = self._build_tools()

    def close(self) -> None:
        """Release the descriptors of the pack root and the checkout."""
        for held in (getattr(self, "pack", None), getattr(self, "checkout", None)):
            if held is not None:
                held.close()

    def nexus_profiles(self) -> list[str]:
        return sorted(self.nexus.WORLD_PROFILES)

    def template(self, name: str) -> str:
        return read_template(name, self.checkout)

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

    def scrub(self, message: str, *places: Path) -> str:
        """`message` without the absolute path of the pack root (or of any of `places`): an agent is told where
        in the pack a problem is, not where the pack is on this machine."""
        for place in (self.root, *places):
            message = message.replace(str(place), "<root>" if place == self.root else "<scratch>")
        return message

    def load_zone(self, target: Path, boundary: PackRoot | Path):
        # BaseException-only failures (the termination signal) are deliberately not caught here:
        # `except SystemExit` must not turn "the supervisor asked us to stop" into a tool error.
        place = boundary.path if isinstance(boundary, PackRoot) else boundary
        try:
            return load_zone_at(target, boundary=boundary, limits=LIMITS)
        except SystemExit as exc:
            raise ToolError(self.scrub(str(exc), place) or "zone path rejected by the runtime") from None
        except OSError as exc:
            raise ToolError(f"cannot read the zone: {exc.strerror or type(exc).__name__}") from None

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
        text = read_repo_text(SPECS[name].split("/"), SPECS[name], self.checkout)
        clipped, truncated = clip_text(text, MAX_RESULT_TEXT_BYTES)
        structured = {"ok": True, "name": name, "path": SPECS[name],
                      "bytes": utf8_len(text), "truncated": truncated, "text": clipped}
        return structured, clipped

    def tool_validate_zone(self, args: dict) -> tuple[dict, str]:
        rel, parts = self.parts(args.get("path"))
        zone = self.load_zone(self.root.joinpath(*parts), boundary=self.pack)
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
            scratch.verify()                   # the name must still be the pinned directory before and after:
            with scratch.root() as written:    # what is read is reached from its descriptor, and a moved directory
                zone = self.load_zone(zone_dir, boundary=written)      # is refused rather than read where it went
            scratch.verify()
            summary = zone_summary(zone)
        return summary, zone_text("validate_zone_files", summary, zone.error_total)

    def tool_audit_pack(self, args: dict) -> tuple[dict, str]:
        # A failure before the audit runs (bad path, a link in the way) is a ToolError: call_tool turns it
        # into an isError result whose exit_status is the default 2. The runtime's own "could not run" (a
        # budget spent while looking for zones) comes back as status 2 in the report.
        rel, parts = self.parts(args.get("path"))
        target = self.root.joinpath(*parts)
        try:
            check_chain(target, self.pack)          # no link between the pack root and the audit target
        except SystemExit as exc:
            raise ToolError(self.scrub(str(exc))) from None
        if not is_dir_beneath(self.pack, parts):
            raise ToolError(f"{rel}: not found or not a directory")
        try:
            audited = self.pack.sub(parts)                  # reached from the pinned root, not by its name
        except OSError:
            raise ToolError(f"{rel}: not found or not a directory") from None
        with audited:
            audit = run_audit_report(audited, strict=True, max_zones=MAX_AUDIT_ZONES, limits=LIMITS)
        text = self.scrub(audit.text)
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
        declared = set(FLAG_SET_RE.findall(quest))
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

    # ---------------------------------------------------------------- running a tool

    def run_tool(self, tool: Tool, arguments: dict) -> dict:
        """One tool call on `arguments` (an object): the tool result. Arguments the tool does not take, or required ones
        that are missing, are a tool result too (a model can fix its own arguments); so is every refusal of the tool."""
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
        except (ToolError, ScratchError) as exc:     # the scratch directory's refusals are tool errors too
            return tool_failure(tool, str(exc))
        # ok: false is a tool-level failure (bad input or a failed validation), reported as a result
        return build_result(tool, structured, text)
