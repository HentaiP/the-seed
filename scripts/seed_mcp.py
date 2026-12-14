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
Batch arrays, oversized lines and malformed JSON are rejected without stopping the loop.

Trust boundary
--------------
`--root` is the trusted pack root (default: the current directory). Every path argument
is a path relative to that root: absolute paths, `..`, NUL bytes and backslashes are
refused, symlinks are refused, and the resolved path must stay inside the root.
The repository's own `templates/` and specs are read from the checkout that holds this
script, never from `--root`. The server never opens a socket and never spawns a process.

Writes
------
Only `validate_zone_files` writes anything, and only into a private
`tempfile.TemporaryDirectory()` that is removed when the call ends.

    python scripts/seed_mcp.py --root .
    python scripts/test_seed_mcp.py
"""

from __future__ import annotations

import argparse
import importlib.util
import json
import os
import re
import sys
import tempfile
import traceback
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

REPO_DIR = Path(__file__).resolve().parent.parent
TEMPLATES_DIR = REPO_DIR / "templates"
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

MAX_REQUEST_BYTES = 1_048_576      # one JSON-RPC line
MAX_TEXT_BYTES = 262_144           # human-readable text returned per tool call
MAX_FILES = 64                     # validate_zone_files
MAX_FILE_BYTES = 262_144
MAX_TOTAL_BYTES = 2_097_152
TRUNCATION_MARKER = "\n…（內容超過 256 KiB，已截斷）"

#: relpaths accepted by validate_zone_files: the files a zone may contain.
ZONE_FILE_RE = re.compile(r"\A(?:README\.md|environment\.yaml|(?:npcs|quests)/[a-z0-9][a-z0-9-]{0,63}\.md)\Z")
ZONE_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9-]{0,31}\Z")
NAME_PART_RE = re.compile(r"[^a-z0-9_]")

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
    "只有 validate_zone_files 會寫入私有暫存目錄（呼叫結束即刪除）。"
    "建議流程：get_spec／get_template 讀規格 → scaffold_zone 取得起點 → "
    "validate_zone_files 在寫入磁碟前驗證 → 依 errors 修正 → 寫檔後用 validate_zone 與 audit_pack 複驗。"
)


# --------------------------------------------------------------------------- errors


class ToolError(Exception):
    """A tool-level failure. Reported as an isError result, never as a JSON-RPC error."""


class RpcError(Exception):
    """A protocol-level failure, reported as a JSON-RPC error object."""

    def __init__(self, code: int, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def rpc_error(req_id, code: int, message: str) -> dict:
    return {"jsonrpc": "2.0", "id": req_id, "error": {"code": code, "message": message}}


# --------------------------------------------------------------------------- helpers


def clip_text(text: str, limit: int = MAX_TEXT_BYTES) -> tuple[str, bool]:
    """(text, truncated) — cut to `limit` UTF-8 bytes with a visible marker."""
    raw = text.encode("utf-8")
    if len(raw) <= limit:
        return text, False
    budget = max(0, limit - len(TRUNCATION_MARKER.encode("utf-8")))
    return raw[:budget].decode("utf-8", errors="ignore") + TRUNCATION_MARKER, True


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
        raise ToolError(f"{field} must be relative to the pack root, not {value!r}")
    if re.match(r"\A[A-Za-z]:", value):
        raise ToolError(f"{field} must be relative to the pack root (no drive letters)")
    if any(ord(ch) < 32 or ord(ch) == 127 for ch in value):
        raise ToolError(f"{field} must not contain control characters")
    if any(part in ("", ".", "..") for part in value.split("/")):
        raise ToolError(f"{field} must not contain empty, '.' or '..' segments: {value!r}")
    return value


def yaml_str(value: str) -> str:
    """A YAML-safe double-quoted scalar (JSON string escaping is a YAML subset)."""
    return json.dumps(value, ensure_ascii=False)


def zone_summary(zone) -> dict:
    zone_id = zone.readme_meta.get("zone_id") or zone.env.get("zone_id")
    flags: list[str] = []
    for quest in zone.quests:
        for flag in quest.flags:
            if flag not in flags:
                flags.append(flag)
    return {
        "ok": not zone.errors,
        "errors": list(zone.errors),
        "zone_id": zone_id if isinstance(zone_id, str) and zone_id.strip() else None,
        "npcs": sorted({npc.id for npc in zone.npcs}),
        "quests": sorted(str(q.meta.get("quest_id") or q.path.stem) for q in zone.quests),
        "flags": sorted(flags),
    }


def zone_text(label: str, summary: dict) -> str:
    if summary["ok"]:
        lines = [f"✓ {label}：通過驗證（zone_id {summary['zone_id'] or '(未宣告)'}）"]
        for key, caption in (("npcs", "NPC"), ("quests", "任務"), ("flags", "旗標")):
            values = summary[key]
            lines.append(f"- {caption} {len(values)}" + (f"：{', '.join(values)}" if values else ""))
        return "\n".join(lines)
    lines = [f"✗ {label}：{len(summary['errors'])} 個錯誤"]
    lines += [f"- {error}" for error in summary["errors"]]
    return "\n".join(lines)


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


# --------------------------------------------------------------------------- templates


def template_names() -> list[str]:
    if not TEMPLATES_DIR.is_dir():
        raise ToolError("templates/ is missing from the repository checkout")
    return sorted(p.name for p in TEMPLATES_DIR.iterdir() if p.is_file() and not p.is_symlink())


def read_template(name: str) -> str:
    path = TEMPLATES_DIR / name
    if not path.is_file() or path.is_symlink():
        raise ToolError(f"template {name!r} is missing from the repository checkout")
    text = path.read_text(encoding="utf-8")
    if not text:
        raise ToolError(f"template {name!r} is empty in the repository checkout")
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


_NEXUS = None


def nexus_module():
    """Import scripts/nexus_convert.py as a module (never executed as a script)."""
    global _NEXUS
    if _NEXUS is None:
        path = REPO_DIR / "scripts" / "nexus_convert.py"
        spec = importlib.util.spec_from_file_location("seed_nexus_convert", path)
        if spec is None or spec.loader is None:
            raise ToolError("scripts/nexus_convert.py is missing from the repository checkout")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        _NEXUS = module
    return _NEXUS


def nexus_profiles() -> list[str]:
    return sorted(nexus_module().WORLD_PROFILES)


# --------------------------------------------------------------------------- schemas


def input_schema(properties: dict, required: list[str] | tuple = ()) -> dict:
    return {"type": "object", "additionalProperties": False,
            "properties": properties, "required": list(required)}


def output_schema(properties: dict, required: list[str] | tuple = ()) -> dict:
    merged = {"ok": {"type": "boolean"}, **properties, "error": {"type": ["string", "null"]}}
    return {"type": "object", "additionalProperties": False,
            "properties": merged, "required": ["ok", *required]}


def _string_array() -> dict:
    return {"type": "array", "items": {"type": "string"}}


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

    def spec(self) -> dict:
        return {"name": self.name, "description": self.description,
                "inputSchema": self.input_schema, "outputSchema": self.output_schema}


AVATAR_KEYS = {"avatar_id", "display_name", "origin_world", "skills", "suspended_skills",
               "height_m", "combat_level_normalized", "titles", "exclusive_items_count"}
AVATAR_REQUIRED = ("avatar_id", "display_name", "origin_world")
TEXT_FIELD_MAX = 200


def _skill_map(value: Any, field: str) -> dict:
    if not isinstance(value, dict):
        raise ToolError(f"{field} must be an object mapping skill name to an integer (0-1000)")
    out = {}
    for key, val in value.items():
        if not isinstance(key, str) or not key.strip():
            raise ToolError(f"{field} keys must be non-empty strings")
        if isinstance(val, bool) or not isinstance(val, int):
            raise ToolError(f"{field}[{key!r}] must be an integer (0-1000)")
        if not 0 <= val <= 1000:
            raise ToolError(f"{field}[{key!r}] must be between 0 and 1000")
        out[key] = val
    return out


def check_avatar(avatar: Any) -> dict:
    if not isinstance(avatar, dict):
        raise ToolError("avatar must be an object")
    unknown = sorted(set(avatar) - AVATAR_KEYS)
    if unknown:
        raise ToolError(f"avatar has unknown keys {unknown}; allowed: {sorted(AVATAR_KEYS)}")
    for key in AVATAR_REQUIRED:
        value = avatar.get(key)
        if not isinstance(value, str) or not value.strip():
            raise ToolError(f"avatar.{key} must be a non-empty string")
        if len(value) > TEXT_FIELD_MAX:
            raise ToolError(f"avatar.{key} must be at most {TEXT_FIELD_MAX} characters")
    checked = {key: avatar[key] for key in AVATAR_REQUIRED}
    checked["skills"] = _skill_map(avatar.get("skills", {}), "avatar.skills")
    if "suspended_skills" in avatar:
        checked["suspended_skills"] = _skill_map(avatar["suspended_skills"], "avatar.suspended_skills")
    if "height_m" in avatar:
        height = avatar["height_m"]
        if isinstance(height, bool) or not isinstance(height, (int, float)) or not 0 < height <= 10:
            raise ToolError("avatar.height_m must be a number in (0, 10]")
        checked["height_m"] = height
    if "combat_level_normalized" in avatar:
        level = avatar["combat_level_normalized"]
        if isinstance(level, bool) or not isinstance(level, int) or not 1 <= level <= 1000:
            raise ToolError("avatar.combat_level_normalized must be an integer between 1 and 1000")
        checked["combat_level_normalized"] = level
    if "titles" in avatar:
        titles = avatar["titles"]
        if not isinstance(titles, list) or not all(isinstance(t, str) and t.strip() for t in titles):
            raise ToolError("avatar.titles must be a list of non-empty strings")
        checked["titles"] = list(titles)
    if "exclusive_items_count" in avatar:
        count = avatar["exclusive_items_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise ToolError("avatar.exclusive_items_count must be a non-negative integer")
        checked["exclusive_items_count"] = count
    return checked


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
    if not isinstance(en_name, str):
        raise ToolError("en_name must be a string")
    en_name = " ".join(en_name.split()) or name
    if len(en_name) > 120:
        raise ToolError("en_name must be at most 120 characters")
    return zone_id, name, en_name


class SeedServer:
    def __init__(self, root: Path):
        self.root = Path(os.path.realpath(root))
        self.templates = template_names()
        self.tools: dict[str, Tool] = self._build_tools()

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
                input_schema=input_schema({"name": {"type": "string", "minLength": 1, "maxLength": 128}},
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
                input_schema=input_schema({"name": {"type": "string", "enum": sorted(SPECS)}}, ["name"]),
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
                input_schema=input_schema({"path": {"type": "string", "minLength": 1, "maxLength": 512}},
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
                              "additionalProperties": {"type": "string"}},
                    "world_pack": {"type": "string"},
                }, ["files"]),
                output_schema=output_schema(ZONE_OUTPUT, ZONE_OUTPUT_REQUIRED),
                empty=dict(ZONE_EMPTY),
                handler=self.tool_validate_zone_files,
            ),
            Tool(
                name="audit_pack",
                description="對 --root 底下的世界包執行 runtime 的 --audit（strict），回傳報告與結束碼。唯讀。",
                input_schema=input_schema({"path": {"type": "string", "minLength": 1, "maxLength": 512}},
                                          ["path"]),
                output_schema=output_schema({
                    "exit_status": {"type": "integer"},
                    "report": {"type": "string"},
                }, ["exit_status", "report"]),
                empty={"ok": False, "exit_status": 0, "report": ""},
                handler=self.tool_audit_pack,
            ),
            Tool(
                name="nexus_convert",
                description=("用 scripts/nexus_convert.py 的規則把角色轉換到另一個世界設定檔，"
                             "回傳含 integrity_hash 的 packet。target_profile 只接受 schema enum 列出的值。"),
                input_schema=input_schema({
                    "avatar": {
                        "type": "object", "additionalProperties": False,
                        "required": list(AVATAR_REQUIRED),
                        "properties": {
                            "avatar_id": {"type": "string", "minLength": 1, "maxLength": TEXT_FIELD_MAX},
                            "display_name": {"type": "string", "minLength": 1, "maxLength": TEXT_FIELD_MAX},
                            "origin_world": {"type": "string", "minLength": 1, "maxLength": TEXT_FIELD_MAX},
                            "skills": {"type": "object", "additionalProperties":
                                       {"type": "integer", "minimum": 0, "maximum": 1000}},
                            "suspended_skills": {"type": "object", "additionalProperties":
                                                 {"type": "integer", "minimum": 0, "maximum": 1000}},
                            "height_m": {"type": "number", "exclusiveMinimum": 0, "maximum": 10},
                            "combat_level_normalized": {"type": "integer", "minimum": 1},
                            "titles": {"type": "array", "items": {"type": "string"}},
                            "exclusive_items_count": {"type": "integer", "minimum": 0},
                        }},
                    "target_profile": {"type": "string", "enum": nexus_profiles()},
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
                    "zone_id": {"type": "string", "minLength": 1, "maxLength": 32},
                    "name": {"type": "string", "minLength": 1, "maxLength": 80},
                    "en_name": {"type": "string", "maxLength": 120},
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

    def resolve(self, rel: str) -> Path:
        """Map a cleaned relative path onto the pack root, refusing symlinks."""
        if rel == ".":
            return self.root
        current = self.root
        for part in rel.split("/"):
            current = current / part
            try:
                if current.is_symlink():
                    raise ToolError(f"path must not contain symlinks: {rel}")
            except OSError as exc:
                raise ToolError(f"cannot inspect {rel}: {exc.strerror or exc}") from None
        try:
            inside = runtime._inside(current, self.root)
        except OSError as exc:
            raise ToolError(f"cannot resolve {rel}: {exc.strerror or exc}") from None
        if not inside:
            raise ToolError(f"path must stay inside the pack root: {rel}")
        return current

    def zone_path(self, value: Any) -> Path:
        rel = clean_relpath(value, "path", allow_root=True)
        target = self.resolve(rel)
        try:
            is_dir = target.is_dir()
        except OSError as exc:
            raise ToolError(f"cannot inspect {rel}: {exc.strerror or exc}") from None
        if not is_dir:
            raise ToolError(f"zone directory not found below the pack root: {rel}")
        return target

    def load_zone(self, target: Path, boundary: Path | None = None):
        try:
            return runtime.load_zone(target, boundary=self.root if boundary is None else boundary)
        except SystemExit as exc:
            raise ToolError(str(exc) or "zone path rejected by the runtime") from None
        except OSError as exc:
            raise ToolError(f"cannot read the zone: {exc.strerror or exc}") from None

    # ---------------------------------------------------------------- tools

    def tool_list_templates(self, args: dict) -> tuple[dict, str]:
        entries = []
        for name in self.templates:
            text = read_template(name)
            entries.append({"name": name,
                            "description": template_description(name, text),
                            "bytes": len(text.encode("utf-8"))})
        lines = [f"templates/（{len(entries)} 個檔案）"]
        lines += [f"- {e['name']}（{e['bytes']} bytes）：{e['description']}" for e in entries]
        return {"ok": True, "templates": entries}, "\n".join(lines)

    def tool_get_template(self, args: dict) -> tuple[dict, str]:
        name = args.get("name")
        if not isinstance(name, str) or name not in self.templates:
            raise ToolError(f"unknown template {name!r}; known templates: {', '.join(self.templates)}")
        text = read_template(name)
        clipped, truncated = clip_text(text)
        structured = {"ok": True, "name": name, "bytes": len(text.encode("utf-8")),
                      "truncated": truncated, "text": clipped}
        return structured, clipped

    def tool_get_spec(self, args: dict) -> tuple[dict, str]:
        name = args.get("name")
        if not isinstance(name, str) or name not in SPECS:
            raise ToolError(f"unknown spec {name!r}; known specs: {', '.join(sorted(SPECS))}")
        path = REPO_DIR / SPECS[name]
        if not path.is_file():
            raise ToolError(f"{SPECS[name]} is missing from the repository checkout")
        text = path.read_text(encoding="utf-8")
        clipped, truncated = clip_text(text)
        structured = {"ok": True, "name": name, "path": SPECS[name],
                      "bytes": len(text.encode("utf-8")), "truncated": truncated, "text": clipped}
        return structured, clipped

    def tool_validate_zone(self, args: dict) -> tuple[dict, str]:
        rel = clean_relpath(args.get("path"), "path", allow_root=True)
        zone = self.load_zone(self.zone_path(rel))
        summary = zone_summary(zone)
        return summary, zone_text(rel, summary)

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
            if not isinstance(rel, str) or not ZONE_FILE_RE.match(rel):
                raise ToolError(
                    f"relpath {rel!r} is not allowed; allowed: README.md, environment.yaml, "
                    "npcs/<slug>.md, quests/<slug>.md (slug [a-z0-9][a-z0-9-]{0,63})")
            if not isinstance(content, str):
                raise ToolError(f"{rel}: content must be a string")
            size = len(content.encode("utf-8"))
            if size > MAX_FILE_BYTES:
                raise ToolError(f"{rel}: {size} bytes exceeds the {MAX_FILE_BYTES}-byte limit per file")
            total += size
            if total > MAX_TOTAL_BYTES:
                raise ToolError(f"total input exceeds the {MAX_TOTAL_BYTES}-byte limit")
            checked.append((rel, content))
        world_pack = args.get("world_pack")
        if world_pack is not None:
            if not isinstance(world_pack, str):
                raise ToolError("world_pack must be a string holding world-pack.yaml")
            size = len(world_pack.encode("utf-8"))
            if size > MAX_FILE_BYTES:
                raise ToolError(f"world_pack: {size} bytes exceeds the {MAX_FILE_BYTES}-byte limit")
        with tempfile.TemporaryDirectory(prefix="seed-mcp-") as tmp:
            base = Path(tmp)
            if world_pack is not None:
                (base / "world-pack.yaml").write_text(world_pack, encoding="utf-8", newline="\n")
            zone_dir = base / "zones" / "zone"
            zone_dir.mkdir(parents=True)
            for rel, content in checked:
                target = zone_dir.joinpath(*rel.split("/"))
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_text(content, encoding="utf-8", newline="\n")
            summary = zone_summary(self.load_zone(zone_dir, boundary=base))
        return summary, zone_text("validate_zone_files", summary)

    def tool_audit_pack(self, args: dict) -> tuple[dict, str]:
        rel = clean_relpath(args.get("path"), "path", allow_root=True)
        target = self.resolve(rel)
        try:
            is_dir = target.is_dir()
        except OSError as exc:
            raise ToolError(f"cannot inspect {rel}: {exc.strerror or exc}") from None
        if not is_dir:
            raise ToolError(f"audit root is not a directory below the pack root: {rel}")
        report, code = runtime.run_audit(target, strict=True)
        clipped, _ = clip_text(report)
        return {"ok": code == 0, "exit_status": code, "report": clipped}, clipped

    def tool_nexus_convert(self, args: dict) -> tuple[dict, str]:
        avatar = check_avatar(args.get("avatar"))
        target = args.get("target_profile")
        profiles = nexus_profiles()
        if not isinstance(target, str) or target not in profiles:
            raise ToolError(f"unknown target_profile {target!r}; valid profiles: {', '.join(profiles)}")
        try:
            packet = nexus_module().convert_avatar(avatar, target)
        except ValueError as exc:
            raise ToolError(str(exc)) from None
        return {"ok": True, "packet": packet}, json.dumps(packet, ensure_ascii=False, indent=2)

    def tool_scaffold_zone(self, args: dict) -> tuple[dict, str]:
        zone_id, name, en_name = check_scaffold_inputs(args)
        qid = f"q-{zone_id}-intro"
        npc_id = f"npc-{zone_id}-keeper"
        flag = NAME_PART_RE.sub("_", zone_id) + "_intro_done"
        if flag[0].isdigit():
            flag = "z_" + flag

        readme = read_template("zone-README.md")
        readme = replace_line(readme, "zone_id: ", f"zone_id: {yaml_str(zone_id)}", "zone-README.md")
        readme = replace_line(readme, "name: ", f"name: {yaml_str(name)}", "zone-README.md")
        readme = replace_line(readme, "en_name: ", f"en_name: {yaml_str(en_name)}", "zone-README.md")
        readme = replace_line(readme, "# Zone 001", f"# {zone_id}：{name}", "zone-README.md")

        env = read_template("environment.yaml")
        env = replace_line(env, "zone_id: ", f"zone_id: {yaml_str(zone_id)}", "environment.yaml")
        env = replace_line(env, "zone_name: ", f"zone_name: {yaml_str(name)}", "environment.yaml")

        npc = read_template("npc-persona.md")
        npc = replace_line(npc, "npc_id: ", f"npc_id: {yaml_str(npc_id)}", "npc-persona.md")

        quest = read_template("quest.md")
        quest = replace_line(quest, "quest_id: ", f"quest_id: {yaml_str(qid)}", "quest.md")
        quest = replace_line(quest, "title: ", f"title: {yaml_str(name + '：入門委託')}", "quest.md")
        quest = replace_line(quest, "zone_id: ", f"zone_id: {yaml_str(zone_id)}", "quest.md")
        quest = replace_line(quest, "# 委託：", f"# 委託：{name} 入門委託", "quest.md")
        quest = replace_once(quest, "world_flag.zone001_bell_restored", f"world_flag.{flag}", "quest.md")

        world_pack = read_template("world-pack.yaml")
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
        lines = [f"已依 templates/ 產生區域 {zone_id}（{len(files)} 個檔案；尚未寫入磁碟）"]
        lines += [f"- {rel}（{len(text.encode('utf-8'))} bytes）" for rel, text in files.items()]
        lines += [f"- world_pack：world-pack.yaml（{len(world_pack.encode('utf-8'))} bytes，另附在 structuredContent）",
                  f"旗標：{flag}；NPC id：{npc_id}；任務 id：{qid}",
                  "下一步：把 files 與 world_pack 交給 validate_zone_files，errors 清空後再寫入磁碟。"]
        return {"ok": True, "files": files, "world_pack": world_pack}, "\n".join(lines)

    # ---------------------------------------------------------------- JSON-RPC

    def tool_specs(self) -> list[dict]:
        return [tool.spec() for tool in self.tools.values()]

    def initialize(self, params: dict) -> dict:
        requested = params.get("protocolVersion")
        version = (requested if isinstance(requested, str) and requested in SUPPORTED_PROTOCOL_VERSIONS
                   else DEFAULT_PROTOCOL_VERSION)
        return {
            "protocolVersion": version,
            "capabilities": {"tools": {"listChanged": False}},
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
            "instructions": INSTRUCTIONS,
        }

    def dispatch(self, method: str, params: dict) -> dict:
        if method == "initialize":
            return self.initialize(params)
        if method == "ping":
            return {}
        if method == "tools/list":
            return {"tools": self.tool_specs()}
        if method == "tools/call":
            return self.call_tool(params)
        raise RpcError(-32601, f"method not found: {method}")

    def call_tool(self, params: dict) -> dict:
        name = params.get("name")
        if not isinstance(name, str) or not name:
            raise RpcError(-32602, "invalid params: tools/call needs a tool name")
        arguments = params.get("arguments", {})
        if arguments is None:
            arguments = {}
        if not isinstance(arguments, dict):
            raise RpcError(-32602, "invalid params: arguments must be an object")
        tool = self.tools.get(name)
        if tool is None:
            raise RpcError(-32602, f"unknown tool: {name}")
        known = set(tool.input_schema["properties"])
        unknown = sorted(set(arguments) - known)
        if unknown:
            raise RpcError(-32602, f"invalid params: unknown argument(s) {unknown}")
        missing = [key for key in tool.input_schema.get("required", []) if key not in arguments]
        if missing:
            raise RpcError(-32602, f"invalid params: missing argument(s) {missing}")
        try:
            structured, text = tool.handler(arguments)
        except ToolError as exc:
            structured, text = dict(tool.empty, ok=False, error=str(exc)), str(exc)
        # ok: false is a tool-level failure (bad input or a failed validation), reported as a result
        is_error = not bool(structured.get("ok"))
        clipped, truncated = clip_text(text)
        if truncated and "truncated" in structured:
            structured = {**structured, "truncated": True}
        return {"content": [{"type": "text", "text": clipped}],
                "structuredContent": structured,
                "isError": is_error}

    def process(self, raw: bytes) -> dict | None:
        """One request line in, one response object out (None = no response)."""
        try:
            text = raw.decode("utf-8")
        except UnicodeDecodeError:
            return rpc_error(None, -32700, "parse error: request is not valid UTF-8")
        try:
            message = json.loads(text)
        except ValueError:
            return rpc_error(None, -32700, "parse error: request is not valid JSON")
        if isinstance(message, list):
            return rpc_error(None, -32600,
                             "invalid request: batch arrays are not supported (send one object per line)")
        if not isinstance(message, dict):
            return rpc_error(None, -32600, "invalid request: expected a JSON-RPC object")
        is_request = "id" in message
        req_id = message.get("id")
        if is_request and isinstance(req_id, (dict, list)):
            return rpc_error(None, -32600, "invalid request: id must be a string, number or null")
        if message.get("jsonrpc") != "2.0":
            if is_request:
                return rpc_error(req_id, -32600, 'invalid request: jsonrpc must be "2.0"')
            return None
        method = message.get("method")
        if not isinstance(method, str) or not method:
            if is_request:
                return rpc_error(req_id, -32600, "invalid request: method must be a non-empty string")
            return None
        if method.startswith("notifications/"):
            return None                      # client notifications are never answered
        params = message.get("params", {})
        if params is None:
            params = {}
        if not isinstance(params, dict):
            if is_request:
                return rpc_error(req_id, -32602, "invalid params: params must be an object")
            return None
        if not is_request:
            return None                      # a notification never gets a response
        try:
            result = self.dispatch(method, params)
        except RpcError as exc:
            return rpc_error(req_id, exc.code, exc.message)
        except Exception as exc:             # never let one call kill the loop
            traceback.print_exc(file=sys.stderr)
            return rpc_error(req_id, -32603, f"internal error: {type(exc).__name__}")
        return {"jsonrpc": "2.0", "id": req_id, "result": result}

    # ---------------------------------------------------------------- transport

    def write(self, stdout, payload: dict) -> bool:
        data = json.dumps(payload, ensure_ascii=False, separators=(",", ":")).encode("utf-8") + b"\n"
        try:
            stdout.write(data)
            stdout.flush()
        except (BrokenPipeError, ValueError):
            return False
        return True

    def serve(self, stdin, stdout) -> int:
        while True:
            try:
                line = self.read_line(stdin)
            except (OSError, ValueError):
                break
            if line is None:
                break
            if line is OVERSIZE:
                if not self.write(stdout, rpc_error(
                        None, -32600, f"request line exceeds the {MAX_REQUEST_BYTES}-byte limit")):
                    break
                continue
            if not line.strip():
                continue
            response = self.process(line)
            if response is not None and not self.write(stdout, response):
                break
        return 0

    @staticmethod
    def read_line(stream):
        """One line, at most MAX_REQUEST_BYTES of content; OVERSIZE when the limit is passed."""
        chunk = stream.readline(MAX_REQUEST_BYTES + 1)
        if not chunk:
            return None
        if len(chunk) > MAX_REQUEST_BYTES and not chunk.endswith(b"\n"):
            while True:                       # drain the rest so the stream stays in sync
                rest = stream.readline(MAX_REQUEST_BYTES + 1)
                if not rest or rest.endswith(b"\n"):
                    break
            return OVERSIZE
        return chunk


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
    root = Path(args.root)
    if not root.is_dir():
        print(f"seed_mcp: --root is not a directory: {args.root}", file=sys.stderr)
        return 2
    out = sys.stdout.buffer
    sys.stdout = sys.stderr               # anything that is not a protocol message goes to stderr
    try:
        return SeedServer(root).serve(sys.stdin.buffer, out)
    except KeyboardInterrupt:
        return 130


if __name__ == "__main__":
    sys.exit(main())
