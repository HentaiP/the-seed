#!/usr/bin/env python3
"""
Offline tests for scripts/seed_mcp.py (no network, no model, no external service).

The server is spawned as a subprocess and spoken to over its stdin/stdout pipes with
newline-delimited JSON-RPC 2.0, which is exactly what an MCP client does: the harness sends
`initialize`, then `notifications/initialized`, before any other call.

    python3 scripts/test_seed_mcp.py
"""

from __future__ import annotations

import collections
import errno
import json
import io
import os
import queue
import random
import re
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
import types
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SERVER = HERE / "seed_mcp.py"
EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
EXAMPLE_ZONE = "zones/zone-001"
NEXUS_SCHEMA = REPO / "nexus" / "character-conversion.schema.json"

if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))
import seed_mcp as M  # noqa: E402  (unit tests for the pure helpers)

TOOL_NAMES = ["audit_pack", "get_spec", "get_template", "list_templates",
              "nexus_convert", "scaffold_zone", "validate_zone", "validate_zone_files"]

MINIMAL_WORLD = 'display_name: 測試世界\nruleset:\n  magic_system: none\n'
MINIMAL_FILES = {
    "README.md": '---\nzone_id: "zone-x"\nname: "X"\n---\n\n# X\n',
    "environment.yaml": (
        'zone_id: "zone-x"\n'
        "atmosphere:\n  temperature_c: 18\n"
        "hearing:\n  layers: [wind]\n"
        "touch:\n  ground_materials: [stone]\n"
        "smell:\n  primary_notes: [rain]\n"
    ),
    "quests/q-x.md": ('---\nquest_id: "q-x"\ntitle: "T"\nzone_id: "zone-x"\n'
                      'flag_rules:\n  x_done: {}\n---\n\n# Q\n'),
}
BROKEN_ENV = MINIMAL_FILES["environment.yaml"].replace("smell:\n  primary_notes: [rain]\n", "")
OMIT = object()

CLIENT_INFO = {"name": "test-harness", "version": "1"}


def initialize_params(version: str = M.DEFAULT_PROTOCOL_VERSION) -> dict:
    return {"protocolVersion": version, "capabilities": {}, "clientInfo": dict(CLIENT_INFO)}


def fake_checkout(base: Path) -> Path:
    """A minimal repository checkout (empty templates/, the real nexus converter) for REPO_DIR patches."""
    (base / "templates").mkdir(parents=True)
    (base / "scripts").mkdir()
    shutil.copy(REPO / "scripts" / "nexus_convert.py", base / "scripts" / "nexus_convert.py")
    return base


# --------------------------------------------------------------------------- harness


def typed_id(value) -> tuple:
    """A JSON-RPC id as a dictionary key: `1` and `true` are different ids, though Python says 1 == True."""
    return (type(value).__name__, value)


def is_sound_id(value) -> bool:
    return isinstance(value, str) or (isinstance(value, int) and not isinstance(value, bool))


def requests_in(payload) -> list:
    """The ids a message (or batch) obliges a server to answer: every object with an id that is not a response."""
    members = payload if isinstance(payload, list) else [payload]
    ids = []
    for member in members:
        if not isinstance(member, dict) or "id" not in member or not is_sound_id(member["id"]):
            continue
        if "method" not in member and ("result" in member or "error" in member):
            continue
        ids.append(member["id"])
    return ids


def check_stdout(lines: list[bytes], outstanding: collections.Counter, negotiated_at: int | None,
                 version: str | None) -> list[dict]:
    """Every line the server wrote is one well-formed JSON-RPC response, and answers something that was asked.

    A message has exactly one of `result` and `error`; an error is an object with an integer code and a
    string message; a response that carries an id answers a request that is still outstanding (once); a
    response that carries none can only be an error for a request whose id could not be read, and it
    follows the negotiated version: `"id": null` before a version is negotiated and in 2025-03-26 and
    2025-06-18, and no `id` member at all in 2025-11-25 (its error schema forbids null).
    Returns the messages that were checked.
    """
    outstanding = collections.Counter(outstanding)
    messages: list[dict] = []
    for index, line in enumerate(lines):
        text = line.decode("utf-8")
        if not text.strip() or text.count("\n") != 1:
            raise AssertionError(f"stdout line {index} is not a single non-blank line: {text[:80]!r}")
        payload = json.loads(text)
        if isinstance(payload, list):                      # a batch response: never an empty array
            if not payload:
                raise AssertionError("an empty array on stdout")
        for message in (payload if isinstance(payload, list) else [payload]):
            where = f"stdout line {index}: {text[:160]!r}"
            if not isinstance(message, dict) or message.get("jsonrpc") != "2.0":
                raise AssertionError(f"not a JSON-RPC 2.0 object: {where}")
            if ("result" in message) == ("error" in message):
                raise AssertionError(f"must hold exactly one of result and error: {where}")
            if "error" in message:
                error = message["error"]
                if not (isinstance(error, dict) and set(error) <= {"code", "message", "data"}
                        and isinstance(error.get("code"), int) and not isinstance(error["code"], bool)
                        and isinstance(error.get("message"), str) and error["message"]):
                    raise AssertionError(f"not a valid error object: {where}")
            elif not isinstance(message["result"], dict):
                raise AssertionError(f"an MCP result is an object: {where}")
            identified = "id" in message and message["id"] is not None
            if identified:
                if not is_sound_id(message["id"]):
                    raise AssertionError(f"the id is neither a string nor an integer: {where}")
                key = typed_id(message["id"])
                if outstanding[key] <= 0:
                    raise AssertionError(f"a response to a request nobody has outstanding: {where}")
                outstanding[key] -= 1
            else:
                if "error" not in message or message["error"]["code"] not in (-32700, -32600):
                    raise AssertionError(f"a response without an id can only be a parse or invalid-request error: {where}")
                omitted = version == "2025-11-25" and negotiated_at is not None and index >= negotiated_at
                if omitted and "id" in message:
                    raise AssertionError(f"2025-11-25 omits an id that cannot be known, never sends null: {where}")
                if not omitted and message.get("id", "missing") is not None:
                    raise AssertionError(f"before 2025-11-25 an unknown id is `null`: {where}")
            messages.append(message)
    return messages


class Server:
    """One `python scripts/seed_mcp.py --root <root>` subprocess speaking JSON-RPC over pipes.

    `launch` replaces that command line (a test that has to hold the server at a known point starts it
    through a few lines of Python that wrap one function, then call the server's own `main`).
    """

    def __init__(self, root: Path, env: dict | None = None, handshake: bool = True,
                 launch: list[str] | None = None):
        self.raw: list[bytes] = []
        self.stderr_chunks: list[bytes] = []
        self.consumed = 0
        self.next_id = 1
        self.outstanding: collections.Counter = collections.Counter()   # requests sent and not yet answered
        self.negotiated_at: int | None = None       # index of the first stdout line the negotiated version covers
        self.version: str | None = None
        self._queue: queue.Queue = queue.Queue()
        environ = dict(os.environ)
        environ["PYTHONDONTWRITEBYTECODE"] = "1"
        for key, value in (env or {}).items():
            if value is None:                      # None removes the variable from the child's environment
                environ.pop(key, None)
            else:
                environ[key] = value
        self.proc = subprocess.Popen(
            launch or [sys.executable, str(SERVER), "--root", str(root)],
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=str(REPO), env=environ)
        self._out = threading.Thread(target=self._pump_out, daemon=True)
        self._err = threading.Thread(target=self._pump_err, daemon=True)
        self._out.start()
        self._err.start()
        if handshake:
            self.handshake()

    def _pump_out(self) -> None:
        for line in self.proc.stdout:
            self.raw.append(line)
            self._queue.put(line)
        self._queue.put(None)

    def _pump_err(self) -> None:
        for line in self.proc.stderr:
            self.stderr_chunks.append(line)

    @property
    def stderr_text(self) -> str:
        return b"".join(self.stderr_chunks).decode("utf-8", "replace")

    def id(self) -> int:
        self.next_id += 1
        return self.next_id

    def send(self, message: dict) -> None:
        self.send_raw(json.dumps(message).encode("utf-8") + b"\n")

    def send_raw(self, data: bytes) -> None:
        try:
            sent = json.loads(data)
        except (ValueError, RecursionError):
            sent = None                              # unreadable lines are answered without an id
        for request_id in requests_in(sent):
            self.outstanding[typed_id(request_id)] += 1
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def read(self, timeout: float = 20.0) -> dict:
        try:
            line = self._queue.get(timeout=timeout)
        except queue.Empty:
            raise AssertionError(
                f"timed out waiting for a server response; stderr so far:\n{self.stderr_text}") from None
        if line is None:
            raise AssertionError(f"server closed stdout unexpectedly; stderr:\n{self.stderr_text}")
        self.consumed += 1
        return json.loads(line)

    def request(self, method: str, params=OMIT, req_id=None) -> dict:
        message = {"jsonrpc": "2.0", "id": self.id() if req_id is None else req_id, "method": method}
        if params is not OMIT:
            message["params"] = params
        self.send(message)
        return self.read()

    def handshake(self, version: str = M.DEFAULT_PROTOCOL_VERSION, req_id=None) -> dict:
        response = self.request("initialize", initialize_params(version), req_id)
        if "result" not in response:
            raise AssertionError(f"initialize failed: {response}")
        self.version = response["result"]["protocolVersion"]
        self.negotiated_at = self.consumed          # lines from here on are written under that version
        self.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        return response

    def call_tool(self, name: str, arguments=OMIT, req_id=None) -> dict:
        params = {"name": name}
        if arguments is not OMIT:
            params["arguments"] = arguments
        response = self.request("tools/call", params, req_id)
        return response["result"]

    def close(self) -> None:
        try:
            self.proc.stdin.close()
        except (OSError, ValueError):
            pass
        try:
            self.proc.wait(timeout=10)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait(timeout=10)
        self._out.join(timeout=5)
        self._err.join(timeout=5)
        for stream in (self.proc.stdout, self.proc.stderr):
            try:
                stream.close()
            except (OSError, ValueError):
                pass

    def terminate(self, signum: int = signal.SIGTERM) -> int:
        """Ask the server to stop the way a process supervisor (or a closing terminal) does; returns its exit code."""
        self.proc.send_signal(signum)
        try:
            return self.proc.wait(timeout=20)
        finally:
            self._out.join(timeout=5)
            self._err.join(timeout=5)


class ServerTestCase(unittest.TestCase):
    root: Path | None = None
    server_env: dict | None = None

    def start(self, root: Path | None = None, handshake: bool = True) -> Server:
        self.server = Server(Path(root or self.root), self.server_env, handshake=handshake)
        self.addCleanup(self._stop)
        return self.server

    def _stop(self) -> None:
        self.server.close()
        self.assert_protocol_only(self.server)
        self.assertEqual(len(self.server.raw), self.server.consumed,
                         "stdout carried a message no test asked for")
        self.assertEqual(self.server.proc.returncode, 0,
                         f"server did not exit cleanly; stderr:\n{self.server.stderr_text}")

    def assert_protocol_only(self, server: Server) -> None:
        """Every line that ever appeared on stdout is one well-formed response to something that was asked
        (see check_stdout): exactly one of result/error, a valid error object, ids that correlate."""
        check_stdout(server.raw, server.outstanding, server.negotiated_at, server.version)

    def assert_error(self, response: dict, code: int) -> dict:
        self.assertNotIn("result", response, response)
        self.assertIn("error", response, response)
        self.assertEqual(response["error"]["code"], code, response)
        return response["error"]

    def assert_is_error(self, result: dict) -> str:
        """ok: false ⇒ isError: true (bad input or a failed validation)."""
        self.assertTrue(result["isError"], result)
        self.assertEqual(result["structuredContent"]["ok"], False, result)
        self.assertEqual(len(result["content"]), 1)
        self.assertEqual(result["content"][0]["type"], "text")
        return result["content"][0]["text"]

    def assert_ok(self, result: dict) -> dict:
        self.assertFalse(result["isError"], result)
        self.assertEqual(result["structuredContent"]["ok"], True, result)
        self.assertEqual(result["content"][0]["type"], "text")
        self.assertTrue(result["content"][0]["text"].strip())
        return result["structuredContent"]

    def assert_result_bytes(self, response: dict, extra: int = 512) -> int:
        """The whole serialized response (escapes and multibyte text included) is under budget."""
        size = len(M.encode_message(response))
        self.assertLessEqual(size, M.MAX_RESULT_BYTES + extra, size)
        return size


# --------------------------------------------------------------------------- unit helpers


class TestHelpers(unittest.TestCase):
    def test_clip_text_keeps_short_text(self):
        text, truncated = M.clip_text("hello")
        self.assertEqual(text, "hello")
        self.assertFalse(truncated)

    def test_clip_text_truncates_with_marker(self):
        text, truncated = M.clip_text("a" * (M.MAX_RESULT_TEXT_BYTES + 10))
        self.assertTrue(truncated)
        self.assertTrue(text.endswith(M.TRUNCATION_MARKER))
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_RESULT_TEXT_BYTES)

    def test_clip_text_respects_character_boundaries(self):
        text, truncated = M.clip_text("霧" * (M.MAX_RESULT_TEXT_BYTES // 3 + 10))
        self.assertTrue(truncated)
        text.encode("utf-8")                                  # decodes cleanly
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_RESULT_TEXT_BYTES)

    def test_clip_text_never_raises_on_an_unpaired_surrogate(self):
        text, truncated = M.clip_text("\ud800" * 10, 8)
        text.encode("utf-8")                                  # sanitized, not a surrogate
        self.assertTrue(truncated)

    def test_sanitize_and_utf8_len_replace_surrogates(self):
        self.assertEqual(M.sanitize_text("a\ud800b").encode("utf-8"), b"a?b")
        self.assertEqual(M.utf8_len("\ud800"), 1)

    def test_bounded_repr_cuts_long_input(self):
        self.assertEqual(M.bounded_repr("abc"), "'abc'")
        long = M.bounded_repr("x" * 1000)
        self.assertLessEqual(len(long), M.MAX_ECHO_CHARS + 4)
        self.assertTrue(long.endswith("…'"))
        self.assertLessEqual(len(M.bounded_repr(list(range(10_000)))), M.MAX_ECHO_CHARS + 1)

    def test_cap_errors_reports_what_was_left_out(self):
        errors = [f"e{i}" for i in range(10)]
        capped = M.cap_errors(errors, 3)
        self.assertEqual(capped[:2], ["e0", "e1"])
        self.assertEqual(len(capped), 3)                     # the marker is one of the three
        self.assertIn("另有 8 個", capped[-1])
        self.assertIn("共 10 個", capped[-1])
        self.assertEqual(M.cap_errors(errors[:3], 3), errors[:3])     # exactly at the limit: nothing left out
        self.assertEqual(M.cap_errors(errors[:2], 3), errors[:2])

    def test_cap_errors_also_respects_a_byte_budget(self):
        errors = ["e" * 100 for _ in range(100)]
        kept = M.cap_errors(errors, 200, 500)
        self.assertLessEqual(sum(len(e.encode()) for e in kept), 500)      # the marker included
        self.assertIn("未列出", kept[-1])

    def test_unwritable_reason_rejects_lone_surrogates_and_non_finite_numbers(self):
        self.assertIsNone(M.unwritable_reason("plain"))
        self.assertIsNone(M.unwritable_reason({"a": [1, "fine", True, None, 1.5, 2 ** 60]}))
        # json.loads joins an escaped pair by itself, so a surrogate that survives parsing is never half of one
        joined = json.loads('{"a": ["\\ud83d\\ude00"], "\\ud83d\\ude00": 5, "k": 1}')
        self.assertEqual(joined, {"a": ["😀"], "😀": 5, "k": 1})
        self.assertIsNone(M.unwritable_reason(joined))
        for bad in ("\ud800", {"a": [1, {"b": "\udfff"}]}, {"a": "ok", "\ud800": 5}, ["\ude00\ud83d"]):
            self.assertIn("surrogate", M.unwritable_reason(bad), bad)
        for bad in ({"a": float("inf")}, [float("nan")], {"a": {"b": [float("-inf")]}}):
            self.assertIn("not finite", M.unwritable_reason(bad), bad)

    def test_a_request_keeps_every_entry_it_carries(self):
        server = M.SeedServer(REPO)
        self.addCleanup(server.close)
        server.initialized = True
        line = ('{"jsonrpc":"2.0","id":1,"method":"tools/call","params":{"name":"list_templates",'
                '"arguments":{"\\ud83d\\ude00":5,"k":1}}}').encode()
        text = server.process(line)["result"]["content"][0]["text"]
        self.assertIn("'k'", text)
        self.assertIn("'😀'", text)                       # an escaped pair is one character, and its entry is still there

    def test_a_stdout_that_fails_ends_the_session_instead_of_the_process(self):
        class Failing:
            def write(self, data):
                raise OSError(errno.EIO, "Input/output error")

            def flush(self):
                raise AssertionError("nothing was written, nothing to flush")

        server = M.SeedServer(REPO)
        self.addCleanup(server.close)
        self.assertFalse(server.write(Failing(), {"jsonrpc": "2.0", "id": 1, "result": {}}))
        ping = b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'
        self.assertEqual(server.serve(io.BytesIO(ping * 2), Failing()), 0)

    def test_encoded_messages_are_always_json(self):
        for payload in ({"a": "ok"}, {"a": "\ud800"}, {"a": float("nan")},
                        {"a": float("inf")}, {"a": {1, 2}}):
            data = M.encode_message(payload)
            self.assertTrue(data.endswith(b"\n"), payload)
            self.assertEqual(data.count(b"\n"), 1, payload)
            decoded = json.loads(data.decode("utf-8"))
            self.assertIsInstance(decoded, dict)
        error = json.loads(M.encode_message({"a": float("nan")}).decode("utf-8"))
        self.assertEqual(error["error"]["code"], -32603)

    def test_clean_relpath_accepts_plain_paths(self):
        for value in ("zones/zone-001", "world-pack.yaml", "a..b/c", "."):
            self.assertEqual(M.clean_relpath(value, allow_root=True), value)

    def test_clean_relpath_refuses_traversal_and_absolute(self):
        for value in ("../x", "zones/../../x", "/etc/passwd", "a\\b", "a\x00b",
                      "~/x", "C:/x", "", "zones//zone", "zones/./zone"):
            with self.assertRaises(M.ToolError, msg=value):
                M.clean_relpath(value)

    def test_clean_relpath_root_only_when_allowed(self):
        with self.assertRaises(M.ToolError):
            M.clean_relpath(".")

    def test_clean_relpath_refuses_overlong_paths(self):
        self.assertEqual(M.clean_relpath("a" * M.MAX_PATH_LENGTH), "a" * M.MAX_PATH_LENGTH)
        with self.assertRaises(M.ToolError):
            M.clean_relpath("a" * (M.MAX_PATH_LENGTH + 1))

    def test_clean_relpath_message_is_bounded(self):
        with self.assertRaises(M.ToolError) as caught:
            M.clean_relpath("/" + "x" * 200_000)
        self.assertLess(len(str(caught.exception)), 1000)

    def test_zone_file_allowlist(self):
        allowed = ["README.md", "environment.yaml", "npcs/npc-a.md", "quests/q-1.md", "npcs/a.md"]
        refused = ["personas/p.md", "world-pack.yaml", "npcs/Bad.md", "npcs/a b.md",
                   "npcs/a/b.md", "npcs/.md", "npcs/" + "a" * 65 + ".md", "npcs/npc-a.txt",
                   "../README.md", "/README.md"]
        for value in allowed:
            self.assertIsNotNone(M.ZONE_FILE_RE.match(value), value)
        for value in refused:
            self.assertIsNone(M.ZONE_FILE_RE.match(value), value)

    def test_windows_device_names_are_refused(self):
        for name in ("CON", "con", "PRN", "aux", "NUL", "nul", "COM1", "com9", "LPT1", "lpt9",
                     "CON.md", "nul.md", "Com5.MD"):
            self.assertTrue(M.windows_device_stem(name), name)
        for name in ("console", "npc-con", "com10", "lpt0", "con-artist", "COM", "NPC"):
            self.assertFalse(M.windows_device_stem(name), name)
        for rel in ("npcs/con.md", "npcs/CON.md", "quests/nul.md", "npcs/com1.md",
                    "npcs/lpt9.md", "npcs/aux.md", "npcs/prn.md"):
            with self.assertRaises(M.ToolError, msg=rel):
                M.check_zone_relpath(rel)
        for rel in ("README.md", "environment.yaml", "npcs/npc-con.md", "quests/q-com1x.md"):
            self.assertEqual(M.check_zone_relpath(rel), rel)

    def test_tool_registry_shape(self):
        server = M.SeedServer(REPO)
        self.assertEqual(sorted(server.tools), TOOL_NAMES)
        for name, tool in server.tools.items():
            self.assertEqual(tool.name, name)
            self.assertTrue(tool.description.strip(), name)
            self.assertEqual(tool.input_schema["type"], "object", name)
            self.assertIs(tool.input_schema["additionalProperties"], False, name)
            if "required" in tool.input_schema:            # empty `required` breaks draft-04
                self.assertTrue(tool.input_schema["required"], name)
                for key in tool.input_schema["required"]:
                    self.assertIn(key, tool.input_schema["properties"], (name, key))
            self.assertEqual(tool.output_schema["type"], "object", name)
            self.assertIs(tool.output_schema["additionalProperties"], False, name)
            self.assertIn("ok", tool.output_schema["required"], name)
            for key in tool.output_schema["required"]:
                self.assertIn(key, tool.output_schema["properties"], (name, key))
            for key in tool.empty:
                self.assertIn(key, tool.output_schema["properties"], (name, key))

    def test_nexus_enum_lists_every_profile(self):
        server = M.SeedServer(REPO)
        enum = server.tools["nexus_convert"].input_schema["properties"]["target_profile"]["enum"]
        self.assertEqual(enum, ["ballistic_frontier", "floating_tower_melee", "winged_fantasy_realm"])


class TestNexusSchemaAlignment(unittest.TestCase):
    """The MCP input schema and the handler have to mirror the repository's packet schema."""

    def setUp(self):
        self.schema = json.loads(NEXUS_SCHEMA.read_text(encoding="utf-8"))
        server = M.SeedServer(REPO)
        self.avatar = server.tools["nexus_convert"].input_schema["properties"]["avatar"]["properties"]

    def test_avatar_id_matches_the_canonical_pattern(self):
        canonical = self.schema["properties"]["avatar_id"]
        self.assertEqual(canonical["pattern"], "^[a-z0-9_-]{3,40}$")
        self.assertEqual(self.avatar["avatar_id"]["pattern"], canonical["pattern"])
        self.assertEqual(self.avatar["avatar_id"]["minLength"], 3)
        self.assertEqual(self.avatar["avatar_id"]["maxLength"], 40)
        for value in ("abc", "a" * 40, "wanderer_001", "a-b_c"):
            self.assertTrue(M.AVATAR_ID_RE.match(value), value)
        for value in ("ab", "a" * 41, "ABC", "a b", "", "a.b"):
            self.assertIsNone(M.AVATAR_ID_RE.match(value), value)

    def test_display_name_matches_the_canonical_maximum(self):
        self.assertEqual(self.schema["properties"]["display_name"]["maxLength"], 48)
        self.assertEqual(self.avatar["display_name"]["maxLength"], 48)

    def test_height_matches_the_canonical_range(self):
        canonical = self.schema["properties"]["height_m"]
        self.assertEqual(self.avatar["height_m"]["minimum"], canonical["minimum"])
        self.assertEqual(self.avatar["height_m"]["maximum"], canonical["maximum"])

    def test_combat_level_matches_the_canonical_range(self):
        canonical = self.schema["properties"]["combat_level_normalized"]
        self.assertEqual(self.avatar["combat_level_normalized"]["minimum"], canonical["minimum"])
        self.assertEqual(self.avatar["combat_level_normalized"]["maximum"], canonical["maximum"])

    def test_skills_match_the_canonical_range(self):
        canonical = self.schema["properties"]["skills"]["additionalProperties"]
        self.assertEqual(self.avatar["skills"]["additionalProperties"]["minimum"], canonical["minimum"])
        self.assertEqual(self.avatar["skills"]["additionalProperties"]["maximum"], canonical["maximum"])

    def test_a_converted_packet_satisfies_the_canonical_schema(self):
        server = M.SeedServer(REPO)
        avatar = {"avatar_id": "abc", "display_name": "N" * 48, "origin_world": "floating_tower_melee",
                  "skills": {"one_handed_sword": 1000}, "height_m": 2.6, "combat_level_normalized": 200}
        structured, _ = server.tool_nexus_convert(
            {"avatar": avatar, "target_profile": "winged_fantasy_realm"})
        packet = structured["packet"]
        self.assertEqual(packet["schema"], self.schema["properties"]["schema"]["const"])
        self.assertRegex(packet["avatar_id"], self.schema["properties"]["avatar_id"]["pattern"])
        self.assertLessEqual(len(packet["display_name"]),
                             self.schema["properties"]["display_name"]["maxLength"])
        low, high = self.schema["properties"]["height_m"]["minimum"], self.schema["properties"]["height_m"]["maximum"]
        self.assertTrue(low <= packet["height_m"] <= high)
        low = self.schema["properties"]["combat_level_normalized"]["minimum"]
        high = self.schema["properties"]["combat_level_normalized"]["maximum"]
        self.assertTrue(low <= packet["combat_level_normalized"] <= high)
        self.assertRegex(packet["integrity_hash"], self.schema["properties"]["integrity_hash"]["pattern"])
        self.assertEqual(set(packet["vaulted_origin_assets"]),
                         set(self.schema["properties"]["vaulted_origin_assets"]["required"]))


# --------------------------------------------------------------------------- protocol


class TestProtocol(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-proto-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def test_handshake_then_tools_list(self):
        tools = self.server.request("tools/list")["result"]["tools"]
        self.assertEqual(sorted(tool["name"] for tool in tools), TOOL_NAMES)
        for tool in tools:
            self.assertTrue(tool["description"].strip(), tool["name"])
            self.assertIs(tool["inputSchema"]["additionalProperties"], False, tool["name"])
            self.assertIs(tool["outputSchema"]["additionalProperties"], False, tool["name"])

    def test_notifications_get_no_response(self):
        self.server.send({"jsonrpc": "2.0", "method": "notifications/initialized"})
        self.server.send({"jsonrpc": "2.0", "method": "some/unknown_notification"})
        response = self.server.request("ping", req_id="after-notifications")
        self.assertEqual(response["id"], "after-notifications")
        self.assertEqual(response["result"], {})

    def test_notification_with_an_id_gets_an_answer(self):
        error = self.assert_error(self.server.request("notifications/initialized", req_id=8), -32601)
        self.assertIn("notifications/initialized", error["message"])

    def test_client_responses_are_ignored(self):
        self.server.send({"jsonrpc": "2.0", "id": 9, "result": {}})
        self.server.send({"jsonrpc": "2.0", "id": 9, "error": {"code": -1, "message": "x"}})
        self.server.send({"jsonrpc": "2.0", "id": None, "error": {"code": -1, "message": "x"}})
        self.server.send({"jsonrpc": "2.0", "result": {}})
        self.assertEqual(self.server.request("ping", req_id=17)["result"], {})

    def test_ping(self):
        response = self.server.request("ping", req_id=7)
        self.assertEqual(response["result"], {})
        self.assertEqual(response["id"], 7)

    def test_string_and_integer_ids_are_echoed(self):
        self.assertEqual(self.server.request("ping", req_id="abc")["id"], "abc")
        self.assertEqual(self.server.request("ping", req_id=0)["id"], 0)
        self.assertEqual(self.server.request("ping", req_id=2 ** 60)["id"], 2 ** 60)

    def test_null_boolean_and_float_ids_are_rejected(self):
        for raw in (b'{"jsonrpc":"2.0","id":null,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":true,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":1.5,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":{},"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":[1],"method":"ping"}'):
            self.server.send_raw(raw + b"\n")
            error = self.assert_error(self.server.read(), -32600)
            self.assertIsNone(error.get("data"))
        self.assertEqual(self.server.request("ping")["result"], {})     # still serving

    def test_surrogate_escapes_are_rejected_and_serving_continues(self):
        triggers = [
            b'{"jsonrpc":"2.0","id":"\\ud800","method":"ping"}',
            b'{"jsonrpc":"2.0","id":1,"method":"pi\\ud800ng"}',
            b'{"jsonrpc":"2.0","id":2,"method":"tools/call",'
            b'"params":{"name":"ge\\ud800t_template","arguments":{}}}',
            b'{"jsonrpc":"2.0","id":3,"method":"tools/call","params":{"name":"validate_zone",'
            b'"arguments":{"path":"zo\\ud800nes"}}}',
        ]
        for raw in triggers:
            self.server.send_raw(raw + b"\n")
            error = self.assert_error(self.server.read(), -32700)
            self.assertIn("surrogate", error["message"])
        self.assertEqual(self.server.request("ping", req_id=12)["result"], {})

    def test_bottomless_nesting_is_rejected_and_serving_continues(self):
        self.server.send_raw(b"[" * 200_000 + b"\n")
        error = self.assert_error(self.server.read(), -32700)
        self.assertIn("JSON", error["message"])
        self.assertEqual(self.server.request("ping", req_id=13)["result"], {})

    def test_non_finite_numbers_are_rejected_and_serving_continues(self):
        for raw in (b'{"jsonrpc":"2.0","id":NaN,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":Infinity,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":-Infinity,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":1e999,"method":"ping"}',
                    b'{"jsonrpc":"2.0","id":4,"method":"tools/call","params":{"name":"ping",'
                    b'"arguments":{"x":NaN}}}'):
            self.server.send_raw(raw + b"\n")
            self.assert_error(self.server.read(), -32700)
        self.assertEqual(self.server.request("ping", req_id=14)["result"], {})

    def test_invalid_utf8_bytes_are_rejected_and_serving_continues(self):
        self.server.send_raw(b'{"jsonrpc":"2.0","id":5,"method":"pi\xff\xfeng"}\n')
        error = self.assert_error(self.server.read(), -32700)
        self.assertIn("UTF-8", error["message"])
        self.assertEqual(self.server.request("ping", req_id=15)["result"], {})

    def test_line_limit_counts_content_and_ignores_the_terminator(self):
        head = b'{"jsonrpc":"2.0","id":1,"method":"ping","params":{"pad":"'
        tail = b'"}}'
        exact = head + b"a" * (M.MAX_REQUEST_BYTES - len(head) - len(tail)) + tail
        self.assertEqual(len(exact), M.MAX_REQUEST_BYTES)
        self.server.send_raw(exact + b"\r\n")
        self.assertEqual(self.server.read()["result"], {})
        self.server.send_raw(exact + b"a" + b"\n")          # one byte over the limit
        self.assert_error(self.server.read(), -32600)
        self.assertEqual(self.server.request("ping", req_id=16)["result"], {})

    def test_unknown_method(self):
        error = self.assert_error(self.server.request("does/not/exist", req_id=3), -32601)
        self.assertIn("does/not/exist", error["message"])
        self.assertEqual(self.server.request("ping")["result"], {})     # still serving

    def test_malformed_json(self):
        self.server.send_raw(b'{"jsonrpc": "2.0", "id": 1, "method": \n')
        error = self.assert_error(self.server.read(), -32700)
        self.assertIsNone(error.get("data"))
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_batch_arrays_are_rejected(self):
        self.server.send_raw(b'[{"jsonrpc": "2.0", "id": 1, "method": "ping"}]\n')
        response = self.server.read()
        self.assert_error(response, -32600)
        self.assertNotIn("id", response)                 # a negotiated 2025-11-25 session: no null id

    def test_non_object_message(self):
        self.server.send_raw(b'"ping"\n')
        self.assert_error(self.server.read(), -32600)

    def test_missing_method(self):
        self.server.send({"jsonrpc": "2.0", "id": 5})
        self.assert_error(self.server.read(), -32600)

    def test_wrong_jsonrpc_version(self):
        self.server.send({"jsonrpc": "1.0", "id": 5, "method": "ping"})
        self.assert_error(self.server.read(), -32600)

    def test_tools_call_invalid_params(self):
        self.server.send({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {}})
        self.assert_error(self.server.read(), -32602)
        self.server.send({"jsonrpc": "2.0", "id": 2, "method": "tools/call",
                          "params": {"name": "ping", "arguments": "nope"}})
        self.assert_error(self.server.read(), -32602)
        error = self.assert_error(self.server.request(
            "tools/call", {"name": "nope", "arguments": {}}, 3), -32602)
        self.assertIn("nope", error["message"])
        self.assert_error(self.server.request("tools/call", {"name": 5, "arguments": {}}, 4), -32602)
        self.assertEqual(self.server.request("ping", req_id=18)["result"], {})

    def test_request_too_large_is_rejected_and_serving_continues(self):
        payload = (b'{"jsonrpc":"2.0","id":9,"method":"ping","params":{"pad":"'
                   + b"a" * (M.MAX_REQUEST_BYTES + 1024) + b'"}}\n')
        self.server.send_raw(payload)
        response = self.server.read()
        self.assert_error(response, -32600)
        self.assertNotIn("id", response)                 # a negotiated 2025-11-25 session: no null id
        self.assertIn(str(M.MAX_REQUEST_BYTES), response["error"]["message"])
        self.assertEqual(self.server.request("ping", req_id=10)["result"], {})
        self.assertEqual(self.server.request("ping", req_id=11)["result"], {})


class TestLifecycle(unittest.TestCase):
    """The initialize sequence, on fresh in-process sessions (state lives per session)."""

    def setUp(self):
        self.server = M.SeedServer(REPO)

    def send(self, message) -> dict | None:
        return self.server.process(json.dumps(message).encode("utf-8"))

    def test_tools_list_and_call_need_initialize(self):
        for method, params in (("tools/list", {}), ("tools/call", {"name": "list_templates",
                                                                  "arguments": {}})):
            error = self.send({"jsonrpc": "2.0", "id": 1, "method": method,
                               "params": params})["error"]
            self.assertEqual(error["code"], -32002, error)
            self.assertIn("initialize", error["message"])

    def test_ping_is_allowed_before_initialize(self):
        self.assertEqual(self.send({"jsonrpc": "2.0", "id": 1, "method": "ping"})["result"], {})

    def test_initialize_requires_every_field(self):
        broken = [
            {},
            {"protocolVersion": 5, "capabilities": {}, "clientInfo": dict(CLIENT_INFO)},
            {"protocolVersion": "2025-06-18", "clientInfo": dict(CLIENT_INFO)},
            {"protocolVersion": "2025-06-18", "capabilities": [], "clientInfo": dict(CLIENT_INFO)},
            {"protocolVersion": "2025-06-18", "capabilities": {}},
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {}},
            {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "x"}},
            {"protocolVersion": "2025-06-18", "capabilities": {},
             "clientInfo": {"name": "", "version": "1"}},
            {"protocolVersion": "2025-06-18", "capabilities": {},
             "clientInfo": {"name": "x", "version": 2}},
        ]
        for params in broken:
            error = self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                               "params": params})["error"]
            self.assertEqual(error["code"], -32602, params)

    def test_initialize_params_null_is_not_omitted(self):
        error = self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                           "params": None})["error"]
        self.assertEqual(error["code"], -32602)

    def test_a_second_initialize_is_rejected(self):
        self.assertIn("result", self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                           "params": initialize_params()}))
        error = self.send({"jsonrpc": "2.0", "id": 2, "method": "initialize",
                           "params": initialize_params()})["error"]
        self.assertEqual(error["code"], -32600)
        self.assertIn("already", error["message"])

    def test_version_negotiation_per_fresh_session(self):
        for version in M.SUPPORTED_PROTOCOL_VERSIONS:
            server = M.SeedServer(REPO)
            response = server.process(json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                 "params": initialize_params(version)}).encode("utf-8"))
            result = response["result"]
            self.assertEqual(result["protocolVersion"], version)
            self.assertEqual(server.protocol_version, version)
            self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
            self.assertEqual(result["serverInfo"]["name"], "the-seed")
            self.assertEqual(result["serverInfo"]["version"], M.SERVER_VERSION)
            self.assertIsInstance(result["instructions"], str)

    def test_unknown_version_falls_back_to_the_newest(self):
        response = self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                              "params": initialize_params("1999-01-01")})
        self.assertEqual(response["result"]["protocolVersion"], M.SUPPORTED_PROTOCOL_VERSIONS[0])

    def test_every_tool_is_usable_after_the_handshake(self):
        params = initialize_params()
        self.assertIn("result", self.send({"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                           "params": params}))
        tools = self.send({"jsonrpc": "2.0", "id": 2, "method": "tools/list"})["result"]["tools"]
        self.assertEqual(sorted(t["name"] for t in tools), TOOL_NAMES)


class TestMessageClassification(unittest.TestCase):
    def setUp(self):
        self.server = M.SeedServer(REPO)
        self.server.initialized = True

    def send(self, message) -> dict | None:
        return self.server.process(json.dumps(message).encode("utf-8"))

    def test_empty_object_is_an_invalid_request(self):
        response = self.send({})
        self.assertEqual(response["error"]["code"], -32600)
        self.assertIsNone(response["id"])

    def test_malformed_objects_are_invalid_requests(self):
        for message in ({"jsonrpc": "2.0"}, {"jsonrpc": "2.0", "id": 1},
                        {"jsonrpc": "2.0", "method": ""}, {"id": 1},
                        {"jsonrpc": "2.0", "method": 5}, {"jsonrpc": "2.0", "params": {}}):
            response = self.send(message)
            self.assertIsNotNone(response, message)
            self.assertEqual(response["error"]["code"], -32600, message)

    def test_an_error_response_with_a_null_id_is_ignored(self):
        self.assertIsNone(self.send({"jsonrpc": "2.0", "id": None,
                                     "error": {"code": -1, "message": "x"}}))

    def test_a_result_response_without_an_id_is_ignored(self):
        self.assertIsNone(self.send({"jsonrpc": "2.0", "result": {}}))

    def test_a_valid_notification_is_never_answered(self):
        self.assertIsNone(self.send({"jsonrpc": "2.0", "method": "notifications/initialized"}))
        self.assertIsNone(self.send({"jsonrpc": "2.0", "method": "anything/else"}))


# --------------------------------------------------------------------------- example pack


class TestExamplePack(ServerTestCase):
    def setUp(self):
        self.root = EXAMPLE
        self.start()

    def test_validate_example_zone(self):
        result = self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE})
        summary = self.assert_ok(result)
        self.assertEqual(summary["errors"], [])
        self.assertEqual(summary["zone_id"], "zone-001")
        self.assertEqual(summary["npcs"], ["npc-mw-ferry-girl", "npc-mw-lamp-warden"])
        self.assertEqual(summary["quests"], ["q-mw-shallows-lanterns"])
        self.assertEqual(summary["flags"], ["mw_beast_driven_off", "mw_beast_slain", "mw_shallows_relit"])
        self.assertIn("通過驗證", result["content"][0]["text"])

    def test_validate_pack_root_reports_missing_environment(self):
        text = self.assert_is_error(self.server.call_tool("validate_zone", {"path": "."}))
        self.assertIn("environment.yaml", text)

    def test_validate_zone_path_rules(self):
        for bad in ("../mistweir", "/etc", "zones\\zone-001", "zones/../zones", "~/x"):
            result = self.server.call_tool("validate_zone", {"path": bad})
            self.assert_is_error(result)
        self.assert_is_error(self.server.call_tool("validate_zone", {"path": "zones/nope"}))

    def test_audit_pack(self):
        summary = self.assert_ok(self.server.call_tool("audit_pack", {"path": "."}))
        self.assertEqual(summary["exit_status"], 0)
        self.assertIn("✓ zones/zone-001", summary["report"])

    def test_audit_pack_missing_dir_reports_exit_status_2(self):
        result = self.server.call_tool("audit_pack", {"path": "nope"})
        self.assert_is_error(result)
        self.assertEqual(result["structuredContent"]["exit_status"], 2)

    def test_audit_pack_target_that_is_a_file_reports_exit_status_2(self):
        result = self.server.call_tool("audit_pack", {"path": "world-pack.yaml"})
        self.assert_is_error(result)
        self.assertEqual(result["structuredContent"]["exit_status"], 2)


# --------------------------------------------------------------------------- tools


class TestTools(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-tools-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def test_list_templates(self):
        structured = self.assert_ok(self.server.call_tool("list_templates"))
        names = [entry["name"] for entry in structured["templates"]]
        expected = sorted(p.name for p in (REPO / "templates").iterdir()
                          if p.is_file() and not p.is_symlink())
        self.assertEqual(names, expected)
        for name in ("world-pack.yaml", "zone-README.md", "environment.yaml",
                     "npc-persona.md", "quest.md"):
            self.assertIn(name, names)
        for entry in structured["templates"]:
            self.assertTrue(entry["description"].strip(), entry)
            self.assertGreater(entry["bytes"], 0)

    def test_get_template(self):
        structured = self.assert_ok(self.server.call_tool("get_template", {"name": "world-pack.yaml"}))
        self.assertEqual(structured["name"], "world-pack.yaml")
        self.assertIn("the-seed/world-pack/v1", structured["text"])
        self.assertFalse(structured["truncated"])

    def test_get_template_refuses_unknown_and_paths(self):
        for bad in ("nope.md", "../README.md", "templates/quest.md", "/etc/passwd", "", "CON.md"):
            self.assert_is_error(self.server.call_tool("get_template", {"name": bad}))

    def test_get_spec_every_allowlisted_name(self):
        for name, path in M.SPECS.items():
            structured = self.assert_ok(self.server.call_tool("get_spec", {"name": name}))
            self.assertEqual(structured["path"], path)
            self.assertGreater(structured["bytes"], 0)
            self.assertEqual(structured["text"], (REPO / path).read_text(encoding="utf-8"))
        self.assert_is_error(self.server.call_tool("get_spec", {"name": "SECRET_SPEC"}))

    def test_get_spec_runtime_readme_mentions_trust_boundary(self):
        structured = self.assert_ok(self.server.call_tool("get_spec", {"name": "RUNTIME_README"}))
        self.assertIn("信任邊界", structured["text"])

    def test_validate_zone_files_minimal(self):
        summary = self.assert_ok(self.server.call_tool(
            "validate_zone_files", {"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD}))
        self.assertTrue(summary["ok"], summary["errors"])
        self.assertEqual(summary["zone_id"], "zone-x")
        self.assertEqual(summary["quests"], ["q-x"])
        self.assertEqual(summary["flags"], ["x_done"])

    def test_validate_zone_files_without_world_pack(self):
        result = self.server.call_tool("validate_zone_files", {"files": MINIMAL_FILES})
        self.assertIn("world-pack.yaml", self.assert_is_error(result))
        self.assertEqual(result["structuredContent"]["errors"],
                         ["world-pack.yaml: not found between the zone and the pack root"])

    def test_validate_zone_files_reports_errors(self):
        files = dict(MINIMAL_FILES)
        files["environment.yaml"] = BROKEN_ENV
        result = self.server.call_tool("validate_zone_files", {"files": files, "world_pack": MINIMAL_WORLD})
        text = self.assert_is_error(result)
        self.assertTrue(any("smell" in e for e in result["structuredContent"]["errors"]),
                        result["structuredContent"])
        self.assertIn("✗", text)
        self.assertEqual(result["structuredContent"]["zone_id"], "zone-x")

    def test_validate_zone_files_limits_and_allowlist(self):
        big = self.server.call_tool("validate_zone_files",
                                    {"files": {"README.md": "a" * (M.MAX_FILE_BYTES + 1)}})
        self.assertIn(str(M.MAX_FILE_BYTES), self.assert_is_error(big))

        many = {f"npcs/a{i}.md": "x" for i in range(M.MAX_FILES + 1)}
        self.assertIn(str(M.MAX_FILES), self.assert_is_error(
            self.server.call_tool("validate_zone_files", {"files": many})))

        for rel in ("personas/p.md", "npcs/Bad_Slug.md", "world-pack.yaml", "npcs/a/b.md",
                    "environment.yaml/../x.md", "npcs/con.md", "quests/nul.md"):
            result = self.server.call_tool("validate_zone_files", {"files": {**MINIMAL_FILES, rel: "x"}})
            self.assert_is_error(result)

        self.assert_is_error(self.server.call_tool("validate_zone_files", {"files": {}}))
        self.assert_is_error(self.server.call_tool("validate_zone_files", {"files": {"README.md": 1}}))

    def test_aggregate_input_limit_is_two_mebibytes(self):
        """Spec B: 2 MiB total. The transport line limit makes it unreachable from one request."""
        self.assertEqual(M.MAX_TOTAL_BYTES, 2 * 1024 * 1024)
        per_file = M.MAX_FILE_BYTES - 1024
        files = {f"npcs/npc-{index}.md": "a" * per_file for index in range(9)}
        self.assertGreater(sum(len(v) for v in files.values()), M.MAX_TOTAL_BYTES)
        server = M.SeedServer(self.root)
        with self.assertRaises(M.ToolError) as caught:
            server.tool_validate_zone_files({"files": files})
        self.assertIn(str(M.MAX_TOTAL_BYTES), str(caught.exception))

    def test_world_pack_counts_toward_the_aggregate_limit(self):
        per_file = M.MAX_FILE_BYTES - 1024
        files = {f"npcs/npc-{index}.md": "a" * per_file for index in range(8)}
        world_pack = "a" * 16_384
        self.assertLessEqual(sum(len(v) for v in files.values()), M.MAX_TOTAL_BYTES)
        self.assertGreater(sum(len(v) for v in files.values()) + len(world_pack), M.MAX_TOTAL_BYTES)
        server = M.SeedServer(self.root)
        with self.assertRaises(M.ToolError) as caught:
            server.tool_validate_zone_files({"files": files, "world_pack": world_pack})
        self.assertIn("world_pack included", str(caught.exception))

    def test_missing_and_unknown_arguments_are_tool_errors(self):
        text = self.assert_is_error(self.server.call_tool("get_template", {}))
        self.assertIn("name", text)
        text = self.assert_is_error(self.server.call_tool(
            "get_template", {"name": "quest.md", "x": 1}))
        self.assertIn("x", text)
        self.assertIn("invalid input", text)
        self.assert_is_error(self.server.call_tool("validate_zone_files", {}))
        self.assert_is_error(self.server.call_tool("scaffold_zone", {"zone_id": "z"}))
        # the server keeps serving after a rejected call
        self.assert_ok(self.server.call_tool("get_template", {"name": "quest.md"}))

    def test_validate_zone_files_text_stays_within_the_cap(self):
        result = self.server.call_tool("validate_zone_files", {"files": MINIMAL_FILES,
                                                               "world_pack": MINIMAL_WORLD})
        self.assertLessEqual(len(result["content"][0]["text"].encode("utf-8")), M.MAX_RESULT_BYTES)
        self.assertEqual(result["content"][0]["type"], "text")

    def test_scaffold_then_validate_round_trip(self):
        scaffold = self.assert_ok(self.server.call_tool(
            "scaffold_zone", {"zone_id": "zone-scaffold", "name": "測試谷地"}))
        files, world_pack = scaffold["files"], scaffold["world_pack"]
        self.assertEqual(sorted(files), ["README.md", "environment.yaml",
                                         "npcs/npc-zone-scaffold-keeper.md",
                                         "quests/q-zone-scaffold-intro.md"])
        summary = self.assert_ok(self.server.call_tool(
            "validate_zone_files", {"files": files, "world_pack": world_pack}))
        self.assertTrue(summary["ok"], summary["errors"])
        self.assertEqual(summary["zone_id"], "zone-scaffold")
        self.assertEqual(summary["npcs"], ["npc-zone-scaffold-keeper"])
        self.assertEqual(summary["quests"], ["q-zone-scaffold-intro"])
        self.assertEqual(summary["flags"], ["zone_scaffold_intro_done"])

    def test_scaffold_declares_exactly_the_intended_flag(self):
        for zone_id, expected in (("zone-flags", "zone_flags_intro_done"),
                                  ("a-b", "a_b_intro_done"),
                                  ("0", "z_0_intro_done")):
            scaffold = self.assert_ok(self.server.call_tool(
                "scaffold_zone", {"zone_id": zone_id, "name": "旗標谷地"}))
            quest = scaffold["files"][f"quests/q-{zone_id}-intro.md"]
            self.assertEqual(M.runtime.FLAG_SET_RE.findall(quest), [expected], zone_id)
            summary = self.assert_ok(self.server.call_tool(
                "validate_zone_files", {"files": scaffold["files"],
                                         "world_pack": scaffold["world_pack"]}))
            self.assertEqual(summary["flags"], [expected], zone_id)

    def test_scaffold_rejects_names_that_would_declare_a_flag(self):
        for name in ("x world_flag.evil = true", "a=b", "世界旗標 world_flag.evil=true",
                     "world_flag.evil = true"):
            result = self.server.call_tool("scaffold_zone", {"zone_id": "zone-evil", "name": name})
            self.assert_is_error(result)
        result = self.server.call_tool(
            "scaffold_zone", {"zone_id": "zone-evil", "name": "ok", "en_name": "a world_flag.x = true"})
        self.assert_is_error(result)
        self.assert_ok(self.server.call_tool("scaffold_zone", {"zone_id": "zone-ok", "name": "ok"}))

    def test_scaffold_files_are_readable_from_the_text_block(self):
        result = self.server.call_tool("scaffold_zone", {"zone_id": "zone-text", "name": "文字谷地"})
        structured = self.assert_ok(result)
        text = result["content"][0]["text"]
        start = text.index("```json\n") + len("```json\n")
        end = text.rindex("\n```")
        rebuilt = json.loads(text[start:end])
        self.assertEqual(rebuilt["files"], structured["files"])
        self.assertEqual(rebuilt["world_pack"], structured["world_pack"])
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_RESULT_TEXT_BYTES)
        summary = self.assert_ok(self.server.call_tool(
            "validate_zone_files", {"files": rebuilt["files"],
                                     "world_pack": rebuilt["world_pack"]}))
        self.assertTrue(summary["ok"], summary["errors"])

    def test_scaffold_edge_ids_and_names_validate(self):
        names = ['quote " backslash \\ hash # colon: ok', "has 'single' quotes",
                 "冒號：全形", "  padded  name  "]
        cases = [{"zone_id": "0", "name": "零號"}, {"zone_id": "a-", "name": "a"},
                 {"zone_id": "a" * 32, "name": "長" * 40},
                 {"zone_id": "zone-punct", "name": names[0], "en_name": names[1]},
                 {"zone_id": "zone-full", "name": names[2]},
                 {"zone_id": "zone-pad", "name": names[3]}]
        for case in cases:
            scaffold = self.assert_ok(self.server.call_tool("scaffold_zone", case))
            summary = self.assert_ok(self.server.call_tool(
                "validate_zone_files", {"files": scaffold["files"],
                                         "world_pack": scaffold["world_pack"]}))
            self.assertEqual(summary["errors"], [], case)

    def test_scaffold_rejects_unprintable_names(self):
        for bad in ("del\x7fname", "c1\x9fname", "noncharacter\ufffename"):
            self.assert_is_error(self.server.call_tool(
                "scaffold_zone", {"zone_id": "zone-bad", "name": bad}))

    def test_scaffold_written_to_disk_validates_and_audits(self):
        scaffold = self.assert_ok(self.server.call_tool(
            "scaffold_zone", {"zone_id": "zone-disk", "name": "Disk Zone", "en_name": "Disk Zone"}))
        (self.root / "world-pack.yaml").write_text(scaffold["world_pack"], encoding="utf-8")
        zone = self.root / "zones" / "zone-disk"
        for rel, text in scaffold["files"].items():
            target = zone / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        summary = self.assert_ok(self.server.call_tool("validate_zone", {"path": "zones/zone-disk"}))
        self.assertTrue(summary["ok"], summary["errors"])
        audit = self.assert_ok(self.server.call_tool("audit_pack", {"path": "."}))
        self.assertEqual(audit["exit_status"], 0)
        self.assertIn("✓ zones/zone-disk", audit["report"])

    def test_scaffold_accepts_a_name_with_an_escaped_non_bmp_character(self):
        # A JSON client that escapes non-BMP characters sends a surrogate pair; it is one character.
        scaffold = self.assert_ok(self.server.call_tool(
            "scaffold_zone", {"zone_id": "zone-emoji", "name": "星落谷地 😀"}))
        self.assertIn("😀", scaffold["files"]["README.md"])
        summary = self.assert_ok(self.server.call_tool(
            "validate_zone_files", {"files": scaffold["files"], "world_pack": scaffold["world_pack"]}))
        self.assertEqual(summary["errors"], [])

    def test_scaffold_input_validation(self):
        for bad in ({"zone_id": "Zone_X", "name": "n"}, {"zone_id": "z", "name": ""},
                    {"zone_id": "", "name": "n"}, {"zone_id": "z", "name": 5}):
            self.assert_is_error(self.server.call_tool("scaffold_zone", bad))

    def test_validate_zone_errors_are_capped(self):
        zone = self.root / "zones" / "zone-wide"
        (zone / "npcs").mkdir(parents=True, exist_ok=True)
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        for index in range(600):                  # one error each: a file lists its first few, so it takes many files
            (zone / "npcs" / f"n{index:03d}.md").write_text("no yaml block here\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-wide"})
        text = self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertEqual(len(errors), M.MAX_ERRORS)                          # the marker included
        self.assertIn("未列出", errors[-1])
        self.assertRegex(errors[-1], r"共 601 個")                               # 600 cards and the missing manifest
        # the heading says how many errors there are, not how many fit (and says how many it shows)
        self.assertTrue(text.startswith(f"✗ zones/zone-wide：601 個錯誤（僅列出前 {M.MAX_ERRORS - 1} 個）\n"), text[:80])

    def test_the_heading_counts_the_errors_there_are_when_there_are_a_thousand(self):
        """The heading used to announce the capped number (200) while the omission marker said 1,000."""
        zone = self.root / "zones" / "zone-thousand"
        (zone / "npcs").mkdir(parents=True, exist_ok=True)
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        for index in range(1000):
            (zone / "npcs" / f"n{index:04d}.md").write_text("no yaml block here\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-thousand"})
        text = self.assert_is_error(result)
        self.assertTrue(text.startswith("✗ zones/zone-thousand：1000 個錯誤（僅列出前 199 個）\n"), text[:80])
        self.assertIn("（共 1000 個）", result["structuredContent"]["errors"][-1])
        self.assertEqual(text.count("\n- "), M.MAX_ERRORS)                  # 199 errors and the marker
        small = zone / "npcs"
        for index in range(3, 1000):
            (small / f"n{index:04d}.md").unlink()
        text = self.assert_is_error(self.server.call_tool("validate_zone", {"path": "zones/zone-thousand"}))
        self.assertTrue(text.startswith("✗ zones/zone-thousand：3 個錯誤\n"), text[:60])      # nothing is hidden: no qualifier

    def test_zone_summary_dedupes_flags_across_quests(self):
        zone = self.root / "zones" / "zone-dupes"
        (zone / "quests").mkdir(parents=True, exist_ok=True)
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        for index in range(50):
            (zone / "quests" / f"q-{index}.md").write_text(
                f'---\nquest_id: "q-{index}"\ntitle: "T"\n---\n\n# Q\n'
                "world_flag.shared_done = true\n", encoding="utf-8")
        structured, _ = M.SeedServer(self.root).tool_validate_zone({"path": "zones/zone-dupes"})
        self.assertEqual(structured["flags"], ["shared_done"])

    def audit_with_report_cap(self, zones: int, cap: int) -> dict:
        """audit_pack over `zones` failing zones while the runtime is only allowed `cap` bytes of report."""
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        for index in range(zones):
            zone = self.root / "zones" / f"zone-{index:03d}"
            zone.mkdir(parents=True)
            (zone / "environment.yaml").write_text(BROKEN_ENV, encoding="utf-8")
        with mock.patch.object(M, "LIMITS", M.runtime.ValidationLimits(max_report_bytes=cap)):
            server = local_server(self, self.root)
            return call(server, "audit_pack", path=".")

    def test_audit_report_is_truncated_with_a_marker_and_keeps_the_count(self):
        """The runtime builds the report under a byte cap; the header carries the count of the *complete* one."""
        result = self.audit_with_report_cap(zones=90, cap=8_192)
        self.assertTrue(result["isError"])
        text = result["content"][0]["text"]
        header = "（報告已截斷；完整報告共 90 個失敗區塊）\n"
        self.assertTrue(text.startswith(header), text[:80])                  # 90 failed zones, not the few that fit
        self.assertEqual(result["structuredContent"]["report"], text)       # both copies
        self.assertIn("✗ zones/zone-000", text)
        self.assertNotIn("✗ zones/zone-089", text)                            # the tail was cut, the head was not
        self.assertIn("8192-byte limit", text)
        self.assertIn("90 blocks with problems and 90 errors were found in all", text)
        self.assertLessEqual(len(text.encode("utf-8")), 8_192 + 256)
        self.assertEqual(result["structuredContent"]["exit_status"], 1)

    def test_a_report_that_fits_has_no_truncation_header(self):
        result = self.audit_with_report_cap(zones=3, cap=M.runtime.ValidationLimits().max_report_bytes)
        text = result["content"][0]["text"]
        self.assertFalse(text.startswith("（報告已截斷"), text[:60])
        self.assertEqual(text.count("## ✗"), 3)

    def fake_report(self, text: str, failed: int):
        server = local_server(self, self.root)
        report = M.runtime.AuditReport(text, 1, zones=failed, failed=failed, errors=failed)
        with mock.patch.object(M.runtime, "run_audit_report", return_value=report):
            return call(server, "audit_pack", path=".")

    def test_an_escape_heavy_report_below_the_text_limit_still_carries_the_count(self):
        """114 KB of text is under the 128 KiB text limit, but every newline is two bytes of JSON and the text
        is carried twice: the pair is over 256 KiB. Deciding on the raw length used to cut it without the header."""
        text = "## ✗ zones/z（1 errors）\n" + "\n" * 114_000
        self.assertLess(len(text.encode("utf-8")), M.MAX_RESULT_TEXT_BYTES)
        result = self.fake_report(text, failed=7)
        shown = result["content"][0]["text"]
        header = "（報告已截斷；完整報告共 7 個失敗區塊）\n"
        self.assertTrue(shown.startswith(header), shown[:60])
        self.assertEqual(result["structuredContent"]["report"], shown)       # in both copies
        self.assertLessEqual(len(M.encode_message({"result": result})), M.MAX_RESULT_BYTES + 512)
        self.assertTrue(shown.endswith(M.TRUNCATION_MARKER))
        self.assertEqual(result["structuredContent"]["exit_status"], 1)

    def test_escape_heavy_reports_of_every_size_around_the_limit_are_decided_on_the_final_size(self):
        for newlines in (60_000, 90_000, 100_000, 125_000, 130_000):
            with self.subTest(newlines=newlines):
                text = "## ✗ zones/z（1 errors）\n" + "\n" * newlines
                result = self.fake_report(text, failed=2)
                shown = result["content"][0]["text"]
                size = len(M.encode_message({"result": result}))
                self.assertLessEqual(size, M.MAX_RESULT_BYTES + 512)
                cut = shown.endswith(M.TRUNCATION_MARKER)
                self.assertEqual(shown.startswith("（報告已截斷"), cut)             # cut exactly when it has the header
                self.assertEqual(result["structuredContent"]["report"], shown)

    def test_a_report_the_runtime_already_cut_always_carries_the_count(self):
        server = local_server(self, self.root)
        report = M.runtime.AuditReport("## ✗ zones/a（1 errors）\n- x", 1, zones=40, failed=40, errors=40, truncated=True)
        with mock.patch.object(M.runtime, "run_audit_report", return_value=report):
            result = call(server, "audit_pack", path=".")
        self.assertTrue(result["content"][0]["text"].startswith("（報告已截斷；完整報告共 40 個失敗區塊）\n"))

    def test_audit_pack_zone_walk_is_capped(self):
        for index in range(3):
            zone = self.root / "zones" / f"zone-{index}"
            zone.mkdir(parents=True)
            (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
            (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "MAX_AUDIT_ZONES", 2):
            structured, text = server.tool_audit_pack({"path": "."})
        self.assertFalse(structured["ok"])
        self.assertEqual(structured["exit_status"], 1)
        self.assertIn("2 zones", text)
        self.assertIn("cap", text)

    def test_audit_snapshot_entry_budget_is_enforced(self):
        zone = self.root / "zones" / "zone-big"
        (zone / "npcs").mkdir(parents=True, exist_ok=True)
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        for index in range(6):
            (zone / "npcs" / f"npc-{index}.md").write_text("x", encoding="utf-8")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_ENTRIES", 3):
            result = server.call_tool({"name": "audit_pack", "arguments": {"path": "."}})
        structured, text = result["structuredContent"], result["content"][0]["text"]
        self.assertTrue(result["isError"])
        self.assertFalse(structured["ok"])
        self.assertEqual(structured["exit_status"], 2)
        self.assertIn("entries", text)

    def test_audit_snapshot_byte_budget_is_enforced(self):
        zone = self.root / "zones" / "zone-fat"
        zone.mkdir(parents=True)
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_BYTES", 100):
            result = server.call_tool({"name": "audit_pack", "arguments": {"path": "."}})
        structured, text = result["structuredContent"], result["content"][0]["text"]
        self.assertTrue(result["isError"])
        self.assertFalse(structured["ok"])
        self.assertEqual(structured["exit_status"], 2)
        self.assertIn("bytes", text)

    def test_zone_snapshot_budget_is_enforced(self):
        zone = self.root / "zones" / "zone-many"
        (zone / "npcs").mkdir(parents=True, exist_ok=True)
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        for index in range(6):
            (zone / "npcs" / f"npc-{index}.md").write_text("x", encoding="utf-8")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "MAX_ZONE_SNAPSHOT_ENTRIES", 3):
            with self.assertRaises(M.ToolError) as caught:
                server.tool_validate_zone({"path": "zones/zone-many"})
        self.assertIn("entries", str(caught.exception))

    def test_oversized_file_on_disk_is_refused(self):
        zone = self.root / "zones" / "zone-heavy"
        zone.mkdir(parents=True)
        (zone / "environment.yaml").write_text("x" * (M.MAX_SNAPSHOT_FILE_BYTES + 1), encoding="utf-8")
        server = M.SeedServer(self.root)
        with self.assertRaises(M.ToolError) as caught:
            server.tool_validate_zone({"path": "zones/zone-heavy"})
        self.assertIn("limit for one file", str(caught.exception))

    def test_tool_text_is_truncated_with_a_marker(self):
        server = M.SeedServer(self.root)
        server.initialized = True
        big = "x" * (M.MAX_RESULT_BYTES + 4096)
        server.tools["oversized"] = M.Tool(
            name="oversized", description="test only",
            input_schema=M.input_schema({}),
            output_schema=M.output_schema({"truncated": {"type": "boolean"}},
                                          ["truncated"]),
            empty={"ok": False, "truncated": False},
            handler=lambda args: ({"ok": True, "truncated": False}, big))
        response = server.process(
            b'{"jsonrpc":"2.0","id":1,"method":"tools/call",'
            b'"params":{"name":"oversized","arguments":{}}}')
        result = response["result"]
        self.assertFalse(result["isError"])
        self.assertTrue(result["structuredContent"]["truncated"])
        text = result["content"][0]["text"]
        self.assertTrue(text.endswith(M.TRUNCATION_MARKER))
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_RESULT_BYTES)

    def test_spec_and_template_text_is_capped_once(self):
        server = M.SeedServer(self.root)
        server.initialized = True
        for tool, args in (("get_spec", {"name": "KERNEL_SPEC"}),
                           ("get_template", {"name": "world-pack.yaml"})):
            response = server.process(json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": tool, "arguments": args}}).encode("utf-8"))
            result = response["result"]
            self.assertEqual(result["structuredContent"]["text"], result["content"][0]["text"])
            self.assertLessEqual(len(M.encode_message(response)), M.MAX_RESULT_BYTES)

    def test_duplicated_text_is_clipped_once_per_copy(self):
        repo = fake_checkout(Path(self.tmp) / "bigrepo")
        (repo / "big-spec.md").write_text("x" * (M.MAX_RESULT_BYTES * 2), encoding="utf-8")
        with mock.patch.object(M, "REPO_DIR", repo), \
                mock.patch.dict(M.SPECS, {"BIG_SPEC": "big-spec.md"}):
            server = M.SeedServer(self.root)            # the checkout is opened once, here
            self.addCleanup(server.close)
            structured, text = server.tool_get_spec({"name": "BIG_SPEC"})
        self.assertTrue(structured["truncated"])
        self.assertEqual(structured["text"], text)
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_RESULT_TEXT_BYTES)

    def test_unexpected_handler_error_is_reported_and_serving_continues(self):
        server = M.SeedServer(self.root)
        server.initialized = True

        def explode(_args):
            raise ZeroDivisionError("handler blew up")

        server.tools["explode"] = M.Tool(
            name="explode", description="test only", input_schema=M.input_schema({}),
            output_schema=M.output_schema({}), empty={"ok": False}, handler=explode)
        with mock.patch.object(M.traceback, "print_exc"):
            response = server.process(
                b'{"jsonrpc":"2.0","id":7,"method":"tools/call",'
                b'"params":{"name":"explode","arguments":{}}}')
        self.assertEqual(response["id"], 7)
        self.assertEqual(response["error"]["code"], -32603)
        self.assertIn("ZeroDivisionError", response["error"]["message"])
        self.assertEqual(server.process(b'{"jsonrpc":"2.0","id":8,"method":"ping"}')["result"], {})

    def test_serve_loop_survives_a_dispatcher_that_raises(self):
        server = M.SeedServer(self.root)
        out = io.BytesIO()
        with mock.patch.object(M.SeedServer, "process", side_effect=RuntimeError("boom")), \
                mock.patch.object(M.traceback, "print_exc"):
            code = server.serve(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'), out)
        self.assertEqual(code, 0)
        lines = out.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        message = json.loads(lines[0].decode("utf-8"))
        self.assertEqual(message["error"]["code"], -32603)
        self.assertIsNone(message["id"])

    def test_audit_pack_strict_fails_without_zones(self):
        result = self.server.call_tool("audit_pack", {"path": "."})
        text = self.assert_is_error(result)
        self.assertEqual(result["structuredContent"]["exit_status"], 1)
        self.assertIn("no zones found", text)

    def test_nexus_convert(self):
        avatar = {"avatar_id": "wanderer_001", "display_name": "Kuroha",
                  "origin_world": "floating_tower_melee",
                  "skills": {"one_handed_sword": 920, "elemental_magic": 300}}
        structured = self.assert_ok(self.server.call_tool(
            "nexus_convert", {"avatar": avatar, "target_profile": "winged_fantasy_realm"}))
        packet = structured["packet"]
        self.assertEqual(packet["skills"]["melee_blade"], 874)
        self.assertEqual(packet["target_world"], "winged_fantasy_realm")
        self.assertTrue(packet["integrity_hash"].startswith("sha256:"))

        zero_magic = self.assert_ok(self.server.call_tool(
            "nexus_convert", {"avatar": avatar, "target_profile": "floating_tower_melee"}))["packet"]
        self.assertNotIn("elemental_magic", zero_magic["skills"])
        self.assertEqual(zero_magic["suspended_skills"]["elemental_magic"], 300)

    def test_nexus_convert_rejects_bad_input(self):
        avatar = {"avatar_id": "abc", "display_name": "b", "origin_world": "c",
                  "skills": {"one_handed_sword": 920}}
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": avatar, "target_profile": "no_such_world"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {**avatar, "skills": {"x": 1.5}}, "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {**avatar, "extra": 1}, "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {"avatar_id": "abc"}, "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": [], "target_profile": "ballistic_frontier"}))

    def test_nexus_convert_boundaries_match_the_canonical_schema(self):
        base = {"display_name": "N", "origin_world": "c"}
        for avatar_id in ("abc", "a" * 40):
            self.assert_ok(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": avatar_id},
                                  "target_profile": "ballistic_frontier"}))
        for avatar_id in ("ab", "a" * 41, "ABC", "a b"):
            self.assert_is_error(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": avatar_id},
                                  "target_profile": "ballistic_frontier"}))
        for name in ("N", "名" * 48):
            self.assert_ok(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": "abc", "display_name": name},
                                  "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {**base, "avatar_id": "abc", "display_name": "N" * 49},
                              "target_profile": "ballistic_frontier"}))
        for height in (0.8, 2.6, 1.72):
            self.assert_ok(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": "abc", "height_m": height},
                                  "target_profile": "ballistic_frontier"}))
        for height in (0.79, 2.61, 0, -1, 10):
            self.assert_is_error(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": "abc", "height_m": height},
                                  "target_profile": "ballistic_frontier"}))
        for level in (1, 200):
            self.assert_ok(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": "abc",
                                             "combat_level_normalized": level},
                                  "target_profile": "ballistic_frontier"}))
        for level in (0, 201, 1000):
            self.assert_is_error(self.server.call_tool(
                "nexus_convert", {"avatar": {**base, "avatar_id": "abc",
                                             "combat_level_normalized": level},
                                  "target_profile": "ballistic_frontier"}))


# --------------------------------------------------------------------------- containment


class TestTemplateListing(unittest.TestCase):
    """A file in templates/ that is not a template (or cannot be read) must not take the listing down."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-listing-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        templates = fake_checkout(Path(self.tmp) / "repo") / "templates"
        (templates / "quest.md").write_text("# 委託\n", encoding="utf-8")
        (templates / ".DS_Store").write_bytes(b"\x00\x00\x00\x01Bud1\xff\xfe")
        (templates / "._quest.md").write_bytes(b"\x00\x05\x16\x07\xff")
        (templates / ".gitkeep").write_text("", encoding="utf-8")
        (templates / "broken.bin").write_bytes(b"\xff\xfe\x00")
        (templates / "empty.md").write_text("", encoding="utf-8")
        patcher = mock.patch.object(M, "REPO_DIR", Path(self.tmp) / "repo")
        patcher.start()
        self.addCleanup(patcher.stop)
        self.server = M.SeedServer(self.tmp)
        self.addCleanup(self.server.close)

    def test_dotfiles_are_not_templates(self):
        self.assertEqual(self.server.templates, ["broken.bin", "empty.md", "quest.md"])
        text = call(self.server, "get_template", name=".DS_Store")["content"][0]["text"]
        self.assertIn("unknown template", text)

    def test_a_file_that_cannot_be_read_is_listed_as_such_and_hides_nothing(self):
        result = call(self.server, "list_templates")
        self.assertFalse(result["isError"], result)
        entries = {entry["name"]: entry for entry in result["structuredContent"]["templates"]}
        self.assertEqual(list(entries), ["broken.bin", "empty.md", "quest.md"])
        self.assertEqual(entries["quest.md"]["description"], "委託")
        for name in ("broken.bin", "empty.md"):
            self.assertTrue(entries[name]["description"].startswith("(unreadable: "), entries[name])
            self.assertEqual(entries[name]["bytes"], 0)
        self.assertIn("(unreadable: ", result["content"][0]["text"])


class TestInputSchemas(ServerTestCase):
    """The schema a client sees states the rules the server enforces, and says what each property is for."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-schema-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()
        self.tools = {tool["name"]: tool["inputSchema"]["properties"]
                      for tool in self.server.request("tools/list")["result"]["tools"]}

    def test_every_input_property_has_a_description(self):
        def walk(properties, where):
            for name, schema in properties.items():
                self.assertTrue(str(schema.get("description", "")).strip(), f"{where}.{name} says nothing about itself")
                walk(schema.get("properties", {}), f"{where}.{name}")

        for tool, properties in self.tools.items():
            walk(properties, tool)

    def test_the_file_schema_carries_the_name_and_size_rules(self):
        files = self.tools["validate_zone_files"]["files"]
        pattern = files["propertyNames"]["pattern"]
        for name in ("README.md", "environment.yaml", "npcs/npc-a.md", "quests/q-1.md", "npcs/" + "a" * 64 + ".md",
                     "world-pack.yaml", "personas/p.md", "npcs/Bad.md", "npcs/a/b.md", "npcs/.md", "npcs/-a.md",
                     "npcs/" + "a" * 65 + ".md", "readme.md", "../README.md", "README.md/x"):
            with self.subTest(name):
                self.assertEqual(re.search(pattern, name) is not None, M.ZONE_FILE_RE.match(name) is not None)
        self.assertEqual(files["additionalProperties"], {"type": "string", "maxLength": M.MAX_FILE_BYTES})
        self.assertEqual(files["maxProperties"], M.MAX_FILES)
        self.assertEqual(self.tools["validate_zone_files"]["world_pack"]["maxLength"], M.MAX_FILE_BYTES)

    def test_the_zone_id_pattern_is_the_one_that_is_enforced(self):
        zone_id = self.tools["scaffold_zone"]["zone_id"]
        for value in ("zone-a", "0", "a" * 32, "a" * 33, "-a", "A", "a_b", "a b", ""):
            with self.subTest(value):
                self.assertEqual(re.search(zone_id["pattern"], value) is not None, M.ZONE_ID_RE.match(value) is not None)
        self.assertEqual(self.tools["get_template"]["name"]["maxLength"], M.MAX_TEMPLATE_NAME_LENGTH)
        for tool in ("validate_zone", "audit_pack"):
            self.assertEqual(self.tools[tool]["path"]["maxLength"], M.MAX_PATH_LENGTH)


class TestContainment(ServerTestCase):
    """Symlinks and swapped entries are refused on the descriptors, not on the names."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-symlink-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        base = Path(self.tmp)
        self.base = base
        self.root = base / "pack"
        shutil.copytree(EXAMPLE, self.root)
        self.outside = base / "outside"
        shutil.copytree(EXAMPLE, self.outside)
        os.symlink(self.outside, self.root / "escape")
        self.start()

    def test_symlinked_directory_is_refused(self):
        for path in ("escape", "escape/zones/zone-001"):
            text = self.assert_is_error(self.server.call_tool("validate_zone", {"path": path}))
            self.assertIn("symlink", text)

    def test_symlinked_zone_file_is_refused(self):
        zone = self.root / "zones" / "zone-001"
        os.symlink(self.outside / "zones" / "zone-001" / "npcs" / "npc-ferry-girl.md",
                   zone / "npcs" / "npc-evil.md")
        result = self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE})
        text = self.assert_is_error(result)
        self.assertIn("symlink", text)

    def test_symlinked_npcs_directory_is_refused(self):
        zone = self.root / "zones" / "zone-001"
        shutil.rmtree(zone / "npcs")
        os.symlink(self.outside / "zones" / "zone-001" / "npcs", zone / "npcs")
        text = self.assert_is_error(self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE}))
        self.assertIn("symlink", text)

    def test_audit_refuses_symlinked_root(self):
        text = self.assert_is_error(self.server.call_tool("audit_pack", {"path": "escape"}))
        self.assertIn("symlink", text)
        result = self.server.call_tool("audit_pack", {"path": "escape"})
        self.assertEqual(result["structuredContent"]["exit_status"], 2)

    def test_audit_refuses_a_symlink_inside_the_subtree(self):
        # The fixture's top-level `escape` symlink sorts first and would be refused before the walk ever
        # reached the nested one, so it goes: only the nested symlink may be what fails this audit.
        (self.root / "escape").unlink()
        os.symlink(self.outside / "world-pack.yaml", self.root / "zones" / "linked.yaml")
        result = self.server.call_tool("audit_pack", {"path": "."})
        text = self.assert_is_error(result)
        self.assertIn("zones/linked.yaml", text)
        self.assertIn("symlink", text)
        self.assertNotIn("escape", text)
        self.assertEqual(result["structuredContent"]["exit_status"], 2)

    def test_audit_names_a_symlink_buried_deeper_in_the_tree(self):
        (self.root / "escape").unlink()
        os.symlink(self.outside / "zones" / "zone-001" / "npcs" / "npc-ferry-girl.md",
                   self.root / "zones" / "zone-001" / "npcs" / "ghost.md")
        text = self.assert_is_error(self.server.call_tool("audit_pack", {"path": "."}))
        self.assertIn("zones/zone-001/npcs/ghost.md", text)

    def test_audit_names_the_top_level_symlink_when_that_is_the_one_it_meets(self):
        text = self.assert_is_error(self.server.call_tool("audit_pack", {"path": "."}))
        self.assertIn("escape", text)
        self.assertIn("symlink", text)

    def test_valid_zone_still_works_next_to_a_symlink(self):
        summary = self.assert_ok(self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE}))
        self.assertTrue(summary["ok"], summary["errors"])

    def test_a_file_replaced_between_inspection_and_opening_is_refused(self):
        """The directory entry is regular when inspected, a symlink when opened (with either resolver)."""
        dest_dir = Path(self.tmp) / "dest"
        dest_dir.mkdir()
        dest_fd = M.open_root(dest_dir)
        self.addCleanup(os.close, dest_fd)
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        zone_fd = M.open_below(root_fd, ["zones", "zone-001"], "zones/zone-001")
        self.addCleanup(os.close, zone_fd)
        name = "environment.yaml"
        self.assertTrue(stat.S_ISREG(M.entry_mode_or_none(zone_fd, name, "zones/zone-001")))
        (self.root / "zones" / "zone-001" / name).unlink()
        os.symlink(self.outside / "zones" / "zone-001" / name, self.root / "zones" / "zone-001" / name)
        for label, resolver in resolvers():
            with self.subTest(label), mock.patch.object(M, "_OPENAT2", resolver):
                budget = M.SnapshotBudget("test", 10, 10_000)
                with self.assertRaises(M.ToolError) as caught:
                    M.copy_file(root_fd, ["zones", "zone-001", name], dest_fd, "copy.yaml", "zones/zone-001", budget)
                self.assertIn("symlink", str(caught.exception))
                self.assertFalse((dest_dir / "copy.yaml").exists())

    def test_same_object_rejects_an_fd_for_a_different_file(self):
        root_fd = M.open_root(self.root)
        try:
            fd = os.open("world-pack.yaml", os.O_RDONLY, dir_fd=root_fd)
            try:
                with self.assertRaises(M.ToolError) as caught:
                    M._same_object(root_fd, "zones", fd, "pack")
                self.assertIn("changed", str(caught.exception))
            finally:
                os.close(fd)
        finally:
            os.close(root_fd)

    def test_a_swap_after_the_snapshot_cannot_change_what_is_validated(self):
        server = M.SeedServer(self.root)
        real = M.runtime.load_zone

        def racing(target, boundary=None, limits=None):
            # The real pack is broken (and then replaced by a symlink) after the snapshot was
            # taken: the validated bytes still come from the snapshot.
            zone = self.root / "zones" / "zone-001"
            shutil.rmtree(zone)
            os.symlink(self.outside / "zones" / "zone-001", zone)
            return real(target, boundary=boundary, limits=limits)

        with mock.patch.object(M.runtime, "load_zone", racing):
            structured, _ = server.tool_validate_zone({"path": EXAMPLE_ZONE})
        self.assertTrue(structured["ok"], structured["errors"])
        self.assertEqual(structured["zone_id"], "zone-001")

    def test_a_symlinked_spec_file_is_refused(self):
        repo = fake_checkout(self.base / "repo")
        (repo / "specs").mkdir()
        (self.base / "secret.md").write_text("secret", encoding="utf-8")
        os.symlink(self.base / "secret.md", repo / "specs" / "linked.md")
        with mock.patch.object(M, "REPO_DIR", repo), mock.patch.dict(M.SPECS, {"LINKED": "specs/linked.md"}):
            server = M.SeedServer(self.root)
            self.addCleanup(server.close)
            with self.assertRaises(M.ToolError) as caught:
                server.tool_get_spec({"name": "LINKED"})
        self.assertIn("symlink", str(caught.exception))

    def test_a_symlinked_templates_directory_is_refused(self):
        repo = fake_checkout(self.base / "repo2")
        (repo / "templates").rmdir()
        os.symlink(REPO / "templates", repo / "templates")
        with mock.patch.object(M, "REPO_DIR", repo):
            with self.assertRaises(M.StartupError) as caught:
                M.SeedServer(self.root)
        self.assertIn("symlink", str(caught.exception))

    def test_a_traversing_component_is_never_opened(self):
        server = M.SeedServer(self.root)
        for bad in ("zones/../../../etc", "escape/../escape", "zones/./zone-001"):
            with self.assertRaises(M.ToolError):
                server.tool_validate_zone({"path": bad})


# --------------------------------------------------------------------------- yaml limits


class TestYamlLimits(ServerTestCase):
    """Pathological YAML is a bounded file error, never unbounded work or an internal error."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-yaml-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def validate_files(self, files: dict, world_pack: str = MINIMAL_WORLD) -> dict:
        return self.server.call_tool("validate_zone_files", {"files": files, "world_pack": world_pack})

    def test_alias_bomb_is_refused(self):
        bomb = ("a: &a [x, x, x, x, x, x, x, x, x]\n"
                "b: &b [*a, *a, *a, *a, *a, *a, *a, *a, *a]\n"
                "c: &c [*b, *b, *b, *b, *b, *b, *b, *b, *b]\n"
                "atmosphere: *c\n")
        started = time.monotonic()
        result = self.validate_files({"environment.yaml": bomb})
        self.assertLess(time.monotonic() - started, 10.0)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("alias" in e.lower() or "anchor" in e.lower() for e in errors), errors)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_anchors_are_refused(self):
        text = "atmosphere: &anchor\n  temperature_c: 1\n"
        result = self.validate_files({"environment.yaml": text})
        self.assertTrue(any("anchor" in e.lower() for e in result["structuredContent"]["errors"]))
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_deeply_nested_documents_are_file_errors(self):
        deep = "[" * 20_000 + "]" * 20_000
        for payload in ({"environment.yaml": "atmosphere: " + deep + "\n"},
                        {"README.md": "---\n" + deep + "\n---\n\n# z\n"}):
            started = time.monotonic()
            result = self.validate_files(payload)
            self.assertLess(time.monotonic() - started, 10.0)
            self.assertTrue(result["structuredContent"]["errors"], payload.keys())
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_a_very_long_number_is_a_file_error_not_an_internal_error(self):
        env = ("atmosphere:\n  temperature_c: 17\n  humidity_pct: " + "9" * 400 + "\n"
               "hearing:\n  layers: [a]\ntouch:\n  ground_materials: [b]\nsmell:\n  primary_notes: [c]\n")
        result = self.validate_files({"environment.yaml": env})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("environment.yaml: does not parse" in e and "longer than 64 characters" in e
                            for e in errors), errors)
        self.assertLessEqual(max(len(e) for e in errors), M.MAX_ERROR_ENTRY_CHARS + 1)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_a_long_sexagesimal_integer_is_a_file_error_through_every_tool(self):
        """One node whose construction is quadratic in its length: refused as text, before anything is built."""
        number = ":".join(["1"] * 80)
        env = MINIMAL_FILES["environment.yaml"].replace("temperature_c: 18", f"temperature_c: {number}")

        def refusals(errors):
            return [e for e in errors if "environment.yaml: does not parse" in e and "longer than 64 characters" in e]

        self.assertEqual(len(refusals(self.validate_files({**MINIMAL_FILES, "environment.yaml": env})
                                      ["structuredContent"]["errors"])), 1)
        zone = zone_on_disk(self.root)
        (self.root / zone / "environment.yaml").write_text(env, encoding="utf-8")
        self.assertEqual(len(refusals(self.server.call_tool("validate_zone", {"path": zone})
                                      ["structuredContent"]["errors"])), 1)
        audit = self.server.call_tool("audit_pack", {"path": "."})["structuredContent"]
        self.assertEqual(audit["exit_status"], 1)
        self.assertIn("longer than 64 characters", audit["report"])
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_an_unpaired_surrogate_in_yaml_is_a_file_error(self):
        env = ('zone_id: "a\\uD800"\natmosphere:\n  temperature_c: 18\n'
               "hearing:\n  layers: [wind]\ntouch:\n  ground_materials: [stone]\n"
               "smell:\n  primary_notes: [rain]\n")
        result = self.validate_files({"environment.yaml": env})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("unpaired surrogate" in e for e in errors), errors)
        text = result["content"][0]["text"]
        text.encode("utf-8")                     # the response never carries a lone surrogate
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_the_node_budget_is_a_file_error(self):
        items = ", ".join(["x"] * (M.LIMITS.yaml_nodes + 100))
        env = ("atmosphere:\n  temperature_c: 17\n  weather_cycle: [" + items + "]\n"
               "hearing:\n  layers: [a]\ntouch:\n  ground_materials: [b]\nsmell:\n  primary_notes: [c]\n")
        started = time.monotonic()
        result = self.validate_files({"environment.yaml": env})
        self.assertLess(time.monotonic() - started, 10.0)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("nodes" in e for e in errors), errors)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_too_many_flags_is_refused_by_the_budget(self):
        server = M.SeedServer(self.root)
        quests = {}
        for index in range(3):
            body = "".join(f"world_flag.flag_{index}_{n} = true\n" for n in range(1200))
            quests[f"quests/q-{index}.md"] = ("---\nquest_id: q\n---\n\n# q\n" + body)
        with mock.patch.object(M, "LIMITS", M.runtime.ValidationLimits(max_flags=100)):
            structured, _ = server.tool_validate_zone_files({"files": quests, "world_pack": MINIMAL_WORLD})
        self.assertFalse(structured["ok"])
        self.assertTrue(any("world flags" in e for e in structured["errors"]), structured["errors"])

    def test_validate_zone_on_disk_uses_the_same_limits(self):
        zone = self.root / "zones" / "zone-deep"
        zone.mkdir(parents=True)
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        (zone / "environment.yaml").write_text(
            "atmosphere: " + "[" * 2000 + "]" * 2000 + "\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-deep"})
        self.assert_is_error(result)
        self.assertTrue(any("nesting" in e for e in result["structuredContent"]["errors"]))
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_validate_zone_on_disk_reports_numbers_and_scalars_as_errors(self):
        zone = self.root / "zones" / "zone-numbers"
        zone.mkdir(parents=True)
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        (zone / "environment.yaml").write_text(
            'zone_id: "a\\uD800"\natmosphere:\n  temperature_c: 17\n  humidity_pct: '
            + "55"
            + "\nhearing:\n  layers: [w]\ntouch:\n  ground_materials: [s]\n"
              "smell:\n  primary_notes: [r]\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-numbers"})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("unpaired surrogate" in e for e in errors), errors)
        self.assertEqual(self.server.request("ping")["result"], {})

        (zone / "environment.yaml").write_text(
            "atmosphere:\n  temperature_c: 17\n  humidity_pct: " + "9" * 400
            + "\nhearing:\n  layers: [w]\ntouch:\n  ground_materials: [s]\n"
              "smell:\n  primary_notes: [r]\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-numbers"})
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("longer than 64 characters" in e for e in errors), errors)
        self.assertLessEqual(max(len(e) for e in errors), M.MAX_ERROR_ENTRY_CHARS + 1)
        self.assertEqual(self.server.request("ping")["result"], {})

    def assert_validation_errors(self, result: dict) -> list[str]:
        """A bounded failure that still reports validation errors (not an internal error)."""
        self.assertTrue(result["isError"], result)
        self.assertTrue(result["structuredContent"]["errors"], result["structuredContent"])
        return result["structuredContent"]["errors"]

    HUGE = "0x" + "f" * 5000            # 20,000 bits: hexadecimal has no digit limit, turning it into decimal text does

    def test_a_huge_integer_key_is_a_file_error_in_every_kind_of_mapping_and_the_server_keeps_serving(self):
        """It is refused as a number wherever a key sits; `str()` on it would have raised and become -32603."""
        phases = ("cycles:\n  - id: day\n    phases:\n      - id: dawn\n        duration_min: 10\n"
                  f"        temp_c_range: [1, 2]\n        ? {self.HUGE}\n        : 1\n")
        rules = (f'---\nquest_id: "q-x"\ntitle: "T"\nzone_id: "zone-x"\nflag_rules:\n  x_done:\n'
                 f"    ? {self.HUGE}\n    : 1\n---\n\n# Q\n")
        readme = f'---\nzone_id: "zone-x"\nname: "X"\n? {self.HUGE}\n: 1\n---\n\n# X\n'
        needle = "a number is longer than 64 characters"
        cases = (("phase mapping", "environment.yaml", MINIMAL_FILES["environment.yaml"] + phases),
                 ("quest rule mapping", "quests/q-x.md", rules),
                 ("zone README", "README.md", readme))
        for label, rel, text in cases:
            with self.subTest(label):
                result = self.validate_files({**MINIMAL_FILES, rel: text})
                self.assertTrue(result["isError"], result)
                errors = result["structuredContent"]["errors"]
                self.assertEqual(len([e for e in errors if needle in e]), 1, errors)       # a file error, not -32603
                self.assertEqual(self.server.request("ping")["result"], {})
        zone = zone_on_disk(self.root)
        (self.root / zone / "quests" / "q-x.md").write_text(rules, encoding="utf-8")
        on_disk = self.server.call_tool("validate_zone", {"path": zone})                    # the same through a snapshot
        self.assertTrue(any(needle in e for e in on_disk["structuredContent"]["errors"]))
        audit = self.server.call_tool("audit_pack", {"path": "."})
        self.assertEqual(audit["structuredContent"]["exit_status"], 1)
        self.assertIn(needle, audit["structuredContent"]["report"])
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_the_budgets_are_only_there_when_asked_for(self):
        """The runtime's own command line passes no ValidationLimits: no depth, node or number cap. Anchors and
        aliases are refused either way."""
        deep = "[" * (M.LIMITS.yaml_depth * 2) + "]" * (M.LIMITS.yaml_depth * 2)
        self.assertEqual(len(M.runtime.load_yaml(deep)), 1)
        with self.assertRaises(M.runtime.yaml.YAMLError):
            M.runtime.load_yaml(deep, M.LIMITS)
        for limits in (None, M.LIMITS):
            with self.assertRaises(M.runtime.yaml.YAMLError, msg=limits):
                M.runtime.load_yaml("a: &x 1\nb: *x\n", limits)


# --------------------------------------------------------------------------- response size


class TestResponseSize(ServerTestCase):
    """Every result is bounded as serialized bytes, on success and on failure."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-size-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def test_unknown_spec_with_a_huge_name_is_bounded(self):
        response = self.server.request("tools/call", {"name": "get_spec",
                                                      "arguments": {"name": "x" * 270_000}})
        self.assertTrue(response["result"]["isError"])
        self.assertLess(self.assert_result_bytes(response), 4096)

    def test_unknown_template_with_a_multibyte_name_is_bounded(self):
        response = self.server.request("tools/call", {"name": "get_template",
                                                      "arguments": {"name": "霧" * 90_000}})
        self.assertTrue(response["result"]["isError"])
        self.assertLess(self.assert_result_bytes(response), 4096)

    def test_unknown_tool_name_is_bounded(self):
        response = self.server.request("tools/call", {"name": "t" * 500_000, "arguments": {}})
        self.assertEqual(response["error"]["code"], -32602)
        self.assertLess(len(M.encode_message(response)), 4096)

    def test_unknown_argument_names_are_bounded(self):
        response = self.server.request("tools/call", {"name": "get_template",
                                                      "arguments": {"z" * 200_000: 1}})
        self.assertTrue(response["result"]["isError"])
        self.assertLess(len(M.encode_message(response)), 4096)

    def test_path_errors_are_bounded(self):
        response = self.server.request("tools/call", {"name": "validate_zone",
                                                      "arguments": {"path": "/" + "x" * 200_000}})
        self.assertTrue(response["result"]["isError"])
        self.assertLess(len(M.encode_message(response)), 4096)

    def test_nexus_packet_with_huge_titles_stays_bounded(self):
        avatar = {"avatar_id": "abc", "display_name": "d", "origin_world": "o",
                  "titles": ["標題" * 2000] * 40}
        response = self.server.request("tools/call", {"name": "nexus_convert",
                                                      "arguments": {"avatar": avatar,
                                                                    "target_profile": "ballistic_frontier"}})
        self.assertTrue(response["result"]["isError"])
        self.assertLess(self.assert_result_bytes(response), 4096)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_a_full_size_spec_result_stays_under_the_budget(self):
        response = self.server.request("tools/call", {"name": "get_spec",
                                                      "arguments": {"name": "KERNEL_SPEC"}})
        self.assertTrue(response["result"]["structuredContent"]["ok"])
        self.assertLessEqual(self.assert_result_bytes(response, 0), M.MAX_RESULT_BYTES)

    def test_a_packet_that_cannot_be_shrunk_becomes_a_bounded_error(self):
        server = M.SeedServer(self.root)
        server.initialized = True

        def huge(_args):
            return {"ok": True, "packet": {"data": "x" * (M.MAX_RESULT_BYTES * 2)}}, "text"

        server.tools["huge"] = M.Tool(
            name="huge", description="test only", input_schema=M.input_schema({}),
            output_schema=M.output_schema({"packet": {"type": ["object", "null"]}}, ["packet"]),
            empty={"ok": False, "packet": None}, handler=huge)
        response = server.process(json.dumps(
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "huge", "arguments": {}}}).encode("utf-8"))
        self.assertLessEqual(len(M.encode_message(response)), M.MAX_RESULT_BYTES)
        self.assertTrue(response["result"]["isError"])

    def test_the_failure_text_and_the_structured_error_agree(self):
        response = self.server.request("tools/call", {"name": "get_spec",
                                                      "arguments": {"name": "y" * 300_000}})
        result = response["result"]
        self.assertEqual(result["content"][0]["text"], result["structuredContent"]["error"])


# --------------------------------------------------------------------------- temp dirs


class TestTempDirCleanup(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-tmpdir-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tmpdir = Path(self.tmp) / "spool"
        self.tmpdir.mkdir()
        self.root = Path(self.tmp) / "root"
        self.root.mkdir()
        self.server_env = {"TMPDIR": str(self.tmpdir)}
        self.start()

    def assert_spool_empty(self):
        left = sorted(p.name for p in self.tmpdir.iterdir())
        self.assertEqual(left, [], f"temp dir was not cleaned up: {left}")

    def test_temp_dir_is_removed_after_success(self):
        self.assert_ok(self.server.call_tool("validate_zone_files",
                                             {"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD}))
        self.assert_spool_empty()

    def test_temp_dir_is_removed_after_validation_errors(self):
        files = dict(MINIMAL_FILES, **{"environment.yaml": BROKEN_ENV})
        result = self.server.call_tool("validate_zone_files",
                                       {"files": files, "world_pack": MINIMAL_WORLD})
        self.assert_is_error(result)
        self.assert_spool_empty()

    def test_temp_dir_is_removed_after_tool_error(self):
        self.assert_is_error(self.server.call_tool(
            "validate_zone_files", {"files": {"README.md": "a" * (M.MAX_FILE_BYTES + 1)}}))
        self.assert_spool_empty()
        self.assert_is_error(self.server.call_tool("validate_zone_files", {"files": {}}))
        self.assert_spool_empty()

    def test_validate_zone_snapshot_is_cleaned_up(self):
        pack = self.root / "pack"
        pack.mkdir()
        (pack / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        zone = pack / "zone-a"
        zone.mkdir()
        for rel, text in MINIMAL_FILES.items():
            target = zone / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_text(text, encoding="utf-8")
        self.assert_ok(self.server.call_tool("validate_zone", {"path": "pack/zone-a"}))
        self.assert_spool_empty()
        self.assert_ok(self.server.call_tool("audit_pack", {"path": "pack"}))
        self.assert_spool_empty()

    def test_temp_dir_is_removed_when_the_loader_raises_inside_the_block(self):
        server = M.SeedServer(self.root)

        def boom(*_args, **_kwargs):
            raise RuntimeError("loader exploded")

        server.load_zone = boom
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.tmpdir)}):
            with self.assertRaises(RuntimeError):
                server.tool_validate_zone_files({"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})
        self.assert_spool_empty()

    def test_temp_dir_is_removed_when_a_termination_signal_unwinds_the_call(self):
        server = M.SeedServer(self.root)

        def interrupted(*_args, **_kwargs):
            raise M.TerminationSignal(signal.SIGTERM)

        server.load_zone = interrupted
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.tmpdir)}):
            with self.assertRaises(M.TerminationSignal):
                server.tool_validate_zone_files({"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})
        self.assert_spool_empty()


class TestTermination(unittest.TestCase):
    """SIGTERM is a BaseException: nothing in the server or the runtime may swallow it."""

    def setUp(self):
        self.addCleanup(setattr, M, "_terminating", None)          # the handler remembers the signal process-wide
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-term-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.tmpdir = Path(self.tmp) / "spool"
        self.tmpdir.mkdir()
        self.root = Path(self.tmp) / "root"
        self.root.mkdir()

    def test_the_signal_handler_raises_a_base_exception(self):
        self.assertTrue(issubclass(M.TerminationSignal, BaseException))
        self.assertFalse(issubclass(M.TerminationSignal, Exception))
        with self.assertRaises(M.TerminationSignal) as caught:
            M._exit_on_signal(signal.SIGTERM, None)
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)

    def test_a_termination_whose_exception_was_lost_still_stops_the_serve_loop(self):
        """If an error handler replaces TerminationSignal with some other exception (it happened: a double
        close raised in place of it), the request to stop is not forgotten: the loop ends at the next message."""
        server = M.SeedServer(self.root)
        self.addCleanup(server.close)
        try:
            M._exit_on_signal(signal.SIGTERM, None)
        except M.TerminationSignal:
            pass                                                   # ...and something up the stack swallowed it
        out = io.BytesIO()
        with self.assertRaises(M.TerminationSignal) as caught:
            server.serve(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'), out)
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assertEqual(out.getvalue(), b"", "a server that was told to stop answered another request")

    def test_the_serve_loop_is_unaffected_until_a_signal_has_arrived(self):
        server = M.SeedServer(self.root)
        self.addCleanup(server.close)
        out = io.BytesIO()
        self.assertEqual(server.serve(io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'), out), 0)
        self.assertEqual(json.loads(out.getvalue())["result"], {})

    def test_the_loader_wrapper_does_not_swallow_it(self):
        server = M.SeedServer(self.root)
        with mock.patch.object(M.runtime, "load_zone",
                               side_effect=M.TerminationSignal(signal.SIGTERM)):
            with self.assertRaises(M.TerminationSignal):
                server.load_zone(self.root, self.root)
        # a SystemExit from the runtime is still an ordinary tool error
        with mock.patch.object(M.runtime, "load_zone", side_effect=SystemExit("outside the root")):
            with self.assertRaises(M.ToolError):
                server.load_zone(self.root, self.root)

    def test_the_dispatcher_does_not_swallow_it(self):
        server = M.SeedServer(self.root)
        server.initialized = True

        def interrupted(_args):
            raise M.TerminationSignal(signal.SIGTERM)

        server.tools["boom"] = M.Tool(
            name="boom", description="test only", input_schema=M.input_schema({}),
            output_schema=M.output_schema({}), empty={"ok": False}, handler=interrupted)
        with self.assertRaises(M.TerminationSignal):
            server.process(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                                       "params": {"name": "boom", "arguments": {}}}).encode("utf-8"))

    def test_a_signal_when_idle_exits_without_extra_output(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal.Signals(signum).name):
                server = Server(self.root, handshake=False)
                self.addCleanup(server.close)
                self.assertEqual(server.request("ping")["result"], {})
                self.assertEqual(server.terminate(signum), 128 + signum)
                self.assert_protocol_lines(server)
                self.assertEqual(len(server.raw), server.consumed)

    def assert_protocol_lines(self, server: Server) -> None:
        check_stdout(server.raw, server.outstanding, server.negotiated_at, server.version)


# --------------------------------------------------------------------------- shared helpers for the hardening tests


def write_tree(root: Path, files: dict) -> None:
    for rel, text in files.items():
        target = root / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")


def zone_on_disk(root: Path, zone: str = "zones/zone-a") -> str:
    """A valid one-zone pack below `root`; returns the zone's relative path."""
    write_tree(root, {"world-pack.yaml": MINIMAL_WORLD,
                      **{f"{zone}/{rel}": text for rel, text in MINIMAL_FILES.items()}})
    return zone


def call(server: "M.SeedServer", tool: str, **arguments) -> dict:
    """A tools/call on an in-process server: the result object (isError, structuredContent, content)."""
    return server.call_tool({"name": tool, "arguments": arguments})


def local_server(case: unittest.TestCase, root: Path) -> "M.SeedServer":
    server = M.SeedServer(root)
    case.addCleanup(server.close)
    return server


def resolvers() -> list:
    """The two ways a whole relative path is resolved from the root: the kernel's openat2 (where there is one)
    and the descent that is verified from below. Tests that are about containment run with both."""
    return ([("openat2", M._OPENAT2)] if M._OPENAT2 is not None else []) + [("descent", None)]


def frames_here() -> int:
    depth, frame = 0, sys._getframe()
    while frame is not None:
        depth, frame = depth + 1, frame.f_back
    return depth


class RecordingOs:
    """Stands in for `os` inside seed_mcp only (shutil and tempfile keep the real one) and logs open() calls."""

    def __init__(self, real, log):
        self._real, self._log = real, log

    def __getattr__(self, name):
        return getattr(self._real, name)

    def open(self, path, flags, mode=0o777, *, dir_fd=None):
        self._log.append((path, dir_fd))
        return self._real.open(path, flags, mode, dir_fd=dir_fd)


def run_snippet(code: str, *args: str, timeout: float = 30.0) -> subprocess.CompletedProcess:
    """Run `code` in a fresh interpreter with scripts/ importable; a hang is a TimeoutExpired."""
    prelude = ("import os, sys\nsys.dont_write_bytecode = True\n"
               f"sys.path.insert(0, {str(HERE)!r})\nimport seed_mcp as M\n")
    return subprocess.run([sys.executable, "-c", prelude + textwrap.dedent(code), *args],
                          capture_output=True, text=True, timeout=timeout, cwd=str(REPO),
                          env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})


# --------------------------------------------------------------------------- the root is opened once


class TestRootLifetime(ServerTestCase):
    """The trusted root is opened and verified once, at startup, and then only used through that descriptor.

    Replacing the root directory, or one of its ancestors, with a symlink afterwards must not change
    which directory is served: the server keeps answering from the original (or refuses cleanly) and
    never reaches the other tree.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-life-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = Path(self.tmp)
        self.pack = self.base / "outer" / "inner" / "pack"            # the trusted root
        shutil.copytree(EXAMPLE, self.pack)
        self.evil = self.base / "evil" / "inner" / "pack"             # what a swap would like to serve
        shutil.copytree(EXAMPLE, self.evil)
        (self.evil / "zones" / "zone-001").rename(self.evil / "zones" / "zone-evil")
        self.root = self.pack
        self.start()

    def assert_original(self):
        summary = self.assert_ok(self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE}))
        self.assertEqual(summary["zone_id"], "zone-001")
        audit = self.assert_ok(self.server.call_tool("audit_pack", {"path": "."}))
        self.assertIn("✓ zones/zone-001", audit["report"])
        self.assertNotIn("zone-evil", audit["report"])
        text = self.assert_is_error(self.server.call_tool("validate_zone", {"path": "zones/zone-evil"}))
        self.assertIn("not found", text)                 # the swapped-in tree is never reached

    def test_the_root_replaced_by_a_symlink_after_startup(self):
        self.assert_original()
        self.pack.rename(self.pack.with_name("pack.orig"))
        os.symlink(self.evil, self.pack)
        self.assert_original()

    def test_an_ancestor_replaced_by_a_symlink_after_startup(self):
        self.assert_original()
        outer = self.base / "outer"
        outer.rename(self.base / "outer.orig")
        os.symlink(self.base / "evil", outer)
        self.assertTrue((outer / "inner" / "pack" / "zones" / "zone-evil").is_dir())   # the trap is set
        self.assert_original()

    def test_the_root_replaced_by_an_empty_directory(self):
        self.pack.rename(self.pack.with_name("pack.orig"))
        self.pack.mkdir()
        self.assert_original()

    def test_a_root_that_is_deleted_is_refused_cleanly(self):
        self.assert_original()
        shutil.rmtree(self.pack)
        for tool, args in (("validate_zone", {"path": EXAMPLE_ZONE}), ("audit_pack", {"path": "."})):
            result = self.server.call_tool(tool, args)
            self.assert_is_error(result)
            self.assertNotIn("zone-evil", json.dumps(result))
        self.assertEqual(self.server.call_tool("audit_pack", {"path": "."})["structuredContent"]["exit_status"], 2)
        self.assertEqual(self.server.request("ping")["result"], {})


class TestRootDescriptorHandling(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-fd-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pack"
        shutil.copytree(EXAMPLE, self.root)

    def test_requests_only_open_relative_to_a_descriptor(self):
        """Nothing below the trusted root or the checkout is ever opened by a pathname, with either resolver.

        The one open by name is the scratch directory's parent (TMPDIR), which is neither of them."""
        spool = Path(self.tmp) / "spool"
        spool.mkdir()
        server = local_server(self, self.root)
        for label, resolver in resolvers():
            with self.subTest(label):
                opened, kernel = [], []

                def recording(dir_fd, path, flags, real=resolver):
                    kernel.append((path, dir_fd))
                    return real(dir_fd, path, flags)

                with mock.patch.dict(os.environ, {"TMPDIR": str(spool)}), \
                        mock.patch.object(M, "os", RecordingOs(os, opened)), \
                        mock.patch.object(M, "_OPENAT2", recording if resolver else None):
                    self.assertTrue(call(server, "validate_zone", path=EXAMPLE_ZONE)["structuredContent"]["ok"])
                    self.assertTrue(call(server, "audit_pack", path=".")["structuredContent"]["ok"])
                    self.assertTrue(call(server, "get_spec", name="KERNEL_SPEC")["structuredContent"]["ok"])
                    self.assertTrue(call(server, "get_template", name="quest.md")["structuredContent"]["ok"])
                    self.assertTrue(call(server, "scaffold_zone", zone_id="zone-fd", name="fd")["structuredContent"]["ok"])
                self.assertGreater(len(opened) + len(kernel), 20)
                by_name = {path for path, dir_fd in opened if dir_fd is None}
                self.assertEqual(by_name, {str(spool)}, "a request opened something by pathname")
                if resolver:
                    self.assertGreater(len(kernel), 20)
                    for path, dir_fd in kernel:
                        self.assertGreaterEqual(dir_fd, 0)
                        self.assertFalse(path.startswith("/") or ".." in path.split("/"), path)

    def test_a_request_never_reuses_the_retained_description_for_listing(self):
        """A dup() shares the directory position, which hides entries created after the open on btrfs."""
        root = Path(self.tmp) / "empty"
        root.mkdir()
        server = local_server(self, root)                  # the root is empty when the server starts
        zone_on_disk(root)                                 # ...and the agent writes the pack afterwards
        self.assertTrue(call(server, "validate_zone", path="zones/zone-a")["structuredContent"]["ok"])
        audit = call(server, "audit_pack", path=".")["structuredContent"]
        self.assertTrue(audit["ok"], audit)
        self.assertIn("✓ zones/zone-a", audit["report"])
        fd = server.pack_fd()
        try:
            self.assertEqual(os.fstat(fd).st_ino, os.fstat(server.root_fd).st_ino)
            self.assertNotEqual(fd, server.root_fd)
            self.assertEqual(sorted(os.listdir(fd)), ["world-pack.yaml", "zones"])
        finally:
            os.close(fd)

    def test_the_repository_checkout_is_pinned_like_the_root(self):
        """Specs, templates and the converter come from the checkout opened at startup, not from its path."""
        trusted = fake_checkout(Path(self.tmp) / "trusted" / "checkout")
        (trusted / "templates" / "quest.md").write_text("ORIGINAL TEMPLATE\n", encoding="utf-8")
        (trusted / "specs").mkdir()
        (trusted / "specs" / "s.md").write_text("ORIGINAL SPEC\n", encoding="utf-8")
        decoy = fake_checkout(Path(self.tmp) / "decoy" / "checkout")
        (decoy / "templates" / "quest.md").write_text("DECOY TEMPLATE\n", encoding="utf-8")
        (decoy / "specs").mkdir()
        (decoy / "specs" / "s.md").write_text("DECOY SPEC\n", encoding="utf-8")
        with mock.patch.object(M, "REPO_DIR", trusted), mock.patch.dict(M.SPECS, {"PINNED": "specs/s.md"}):
            server = local_server(self, self.root)
            self.assertEqual(call(server, "get_spec", name="PINNED")["structuredContent"]["text"], "ORIGINAL SPEC\n")
            (Path(self.tmp) / "trusted").rename(Path(self.tmp) / "trusted.orig")        # an ancestor is swapped
            os.symlink(Path(self.tmp) / "decoy", Path(self.tmp) / "trusted")
            self.assertTrue((Path(self.tmp) / "trusted" / "checkout" / "specs" / "s.md").is_file())     # the trap is set
            self.assertEqual(call(server, "get_spec", name="PINNED")["structuredContent"]["text"], "ORIGINAL SPEC\n")
            self.assertEqual(call(server, "get_template", name="quest.md")["structuredContent"]["text"],
                             "ORIGINAL TEMPLATE\n")
            self.assertEqual(call(server, "list_templates")["structuredContent"]["templates"][0]["name"], "quest.md")
            self.assertTrue(call(server, "nexus_convert", avatar={"avatar_id": "abc", "display_name": "d",
                                                                   "origin_world": "o"},
                                 target_profile="ballistic_frontier")["structuredContent"]["ok"])

    def test_close_releases_both_descriptors_and_is_idempotent(self):
        server = M.SeedServer(self.root)
        fds = (server.root_fd, server.repo_fd)
        for fd in fds:
            os.fstat(fd)
        server.close()
        server.close()
        for fd in fds:
            with self.assertRaises(OSError):
                os.fstat(fd)
        self.assertEqual((server.root_fd, server.repo_fd), (-1, -1))
        with self.assertRaises(M.ToolError):
            server.pack_fd()
        with M.SeedServer(self.root) as managed:
            held = managed.root_fd
        with self.assertRaises(OSError):
            os.fstat(held)

    def test_a_server_that_is_dropped_releases_its_descriptors(self):
        server = M.SeedServer(self.root)
        fds = (server.root_fd, server.repo_fd)
        del server
        import gc
        gc.collect()
        for fd in fds:
            with self.assertRaises(OSError):
                os.fstat(fd)

    def test_a_failed_start_leaves_nothing_open(self):
        before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
        with self.assertRaises(M.StartupError):
            M.SeedServer(Path(self.tmp) / "does-not-exist")
        with self.assertRaises(M.StartupError):
            M.SeedServer(self.root / "world-pack.yaml")           # a file, not a directory
        if before is not None:
            self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_the_root_is_resolved_once_through_a_symlink(self):
        """The operator's own --root may be a symlink: the kernel resolves it once, to the descriptor."""
        link = Path(self.tmp) / "current"
        os.symlink(self.root, link)
        server = local_server(self, link)
        self.assertTrue(call(server, "validate_zone", path=EXAMPLE_ZONE)["structuredContent"]["ok"])
        link.unlink()
        os.symlink(Path(self.tmp), link)                       # now points somewhere else entirely
        self.assertTrue(call(server, "validate_zone", path=EXAMPLE_ZONE)["structuredContent"]["ok"])

    def test_main_closes_the_descriptors_when_the_input_ends(self):
        made = []
        real = M.SeedServer

        def tracking(root):
            server = real(root)
            made.append((server.root_fd, server.repo_fd))
            return server

        saved = signal.getsignal(signal.SIGTERM)
        self.addCleanup(signal.signal, signal.SIGTERM, saved)
        stdin = types.SimpleNamespace(buffer=io.BytesIO(b'{"jsonrpc":"2.0","id":1,"method":"ping"}\n'))
        stdout = types.SimpleNamespace(buffer=io.BytesIO())
        with mock.patch.object(M, "SeedServer", tracking), mock.patch.object(sys, "stdin", stdin), \
                mock.patch.object(sys, "stdout", stdout), mock.patch.object(sys, "stderr", io.StringIO()):
            self.assertEqual(M.main(["--root", str(self.root)]), 0)
        self.assertEqual(json.loads(stdout.buffer.getvalue())["result"], {})
        for fd in made[0]:
            with self.assertRaises(OSError):
                os.fstat(fd)


# --------------------------------------------------------------------------- a FIFO cannot hang an open


class TestNonBlockingOpens(ServerTestCase):
    """Every open happens before the type is known; none of them may be able to block the server."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-fifo-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pack"
        self.root.mkdir()
        self.zone = zone_on_disk(self.root)

    def test_the_open_flags_include_o_nonblock_everywhere(self):
        for flags in (M._FILE_FLAGS, M._DIR_FLAGS):
            self.assertTrue(flags & os.O_NONBLOCK)
            self.assertTrue(flags & os.O_NOFOLLOW)
            self.assertTrue(flags & os.O_NOCTTY)
        self.assertTrue(M._DIR_FLAGS & os.O_DIRECTORY)

    def test_a_fifo_where_the_snapshot_expects_a_file_is_reported_not_waited_for(self):
        for name in ("README.md", "environment.yaml"):
            (self.root / self.zone / name).unlink()
            os.mkfifo(self.root / self.zone / name)
        self.start()
        result = self.server.call_tool("validate_zone", {"path": self.zone})     # bounded by Server.read's timeout
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("README.md" in e and "regular file" in e for e in errors), errors)
        self.assertTrue(any("environment.yaml" in e for e in errors), errors)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_a_fifo_swapped_in_after_the_entry_was_listed_never_blocks(self):
        """The listing says "regular file"; by the time it is opened the entry is a FIFO."""
        (self.root / self.zone / "environment.yaml").unlink()
        os.mkfifo(self.root / self.zone / "environment.yaml")
        for rel in ("README.md", "npcs"):
            target = self.root / self.zone / rel
            if target.is_file():
                target.unlink()
        os.mkfifo(self.root / self.zone / "README.md")
        os.mkdir(self.root / self.zone / "npcs")
        os.mkfifo(self.root / self.zone / "npcs" / "swapped.md")
        for resolver in ("kernel", "descent"):
            completed = run_snippet('''
                from pathlib import Path
                if sys.argv[3] == "descent":
                    M._OPENAT2 = None
                os.environ["TMPDIR"] = sys.argv[2]
                root = Path(sys.argv[1])
                real_scan, real_kind = M.scan_dir, M.kind_of
                def lying_scan(dir_fd, label, budget):          # whatever is listed is claimed to be a plain file
                    return [(name, M.FILE if kind == M.OTHER else kind) for name, kind in real_scan(dir_fd, label, budget)]
                def lying_kind(mode):
                    kind = real_kind(mode)
                    return M.FILE if kind == M.OTHER else kind
                M.scan_dir, M.kind_of = lying_scan, lying_kind
                fd = M.open_root(root)
                with M.private_scratch() as scratch:
                    try:
                        M.snapshot_zone_tree(fd, ["zones", "zone-a"], "zones/zone-a", scratch)
                    except M.ToolError as exc:
                        print("refused:", exc)
                    else:
                        print("snapshot completed")
                    for name in ("environment.yaml", "README.md"):
                        try:
                            M.copy_file(fd, ["zones", "zone-a", name], scratch.fd, "x", "zone: " + name,
                                        M.SnapshotBudget("t", 5, 10**6))
                        except M.ToolError as exc:
                            print("copy refused:", exc)
                try:
                    M.read_below(fd, ["zones", "zone-a", "README.md"], "zones/zone-a/README.md")
                except M.ToolError as exc:
                    print("read refused:", exc)
            ''', str(self.root), self.tmp, resolver, timeout=20)
            with self.subTest(resolver):
                self.assertEqual(completed.returncode, 0, completed.stderr)
                self.assertIn("refused:", completed.stdout)
                self.assertIn("not a regular file", completed.stdout)
                self.assertEqual(completed.stdout.count("copy refused:"), 2, completed.stdout)
                self.assertIn("read refused:", completed.stdout)

    def test_the_blocking_flavour_really_would_hang(self):
        """Control: without O_NONBLOCK the same open waits for a writer, and a bounded wait proves it."""
        fifo = Path(self.tmp) / "control.fifo"
        os.mkfifo(fifo)
        blocked = subprocess.Popen(
            [sys.executable, "-c",
             "import os, sys\nprint('ready', flush=True)\n"
             "os.open(sys.argv[1], os.O_RDONLY | os.O_NOFOLLOW)\nprint('opened')", str(fifo)],
            stdout=subprocess.PIPE, text=True)
        self.addCleanup(blocked.stdout.close)
        self.addCleanup(blocked.wait)
        self.addCleanup(blocked.kill)
        self.assertEqual(blocked.stdout.readline().strip(), "ready")
        with self.assertRaises(subprocess.TimeoutExpired):
            blocked.wait(timeout=1.0)                              # still inside open(): it has no writer
        completed = run_snippet('''
            fd = os.open(sys.argv[1], M._FILE_FLAGS)
            import stat
            print("opened", stat.S_ISFIFO(os.fstat(fd).st_mode))
        ''', str(fifo), timeout=10)
        self.assertEqual(completed.stdout.strip(), "opened True")

    def test_repository_reads_cannot_hang_either(self):
        repo = fake_checkout(Path(self.tmp) / "repo")
        os.mkfifo(repo / "templates" / "weird.md")
        completed = run_snippet('''
            from pathlib import Path
            fd = M.open_root(sys.argv[1])
            try:
                M.read_template(fd, "weird.md")
            except M.ToolError as exc:
                print("refused:", exc)
            names = M.template_names(fd)
            print("listed:", names)
        ''', str(repo), timeout=20)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("refused:", completed.stdout)
        self.assertIn("listed: []", completed.stdout)               # a FIFO is not a template

    def test_a_fifo_in_the_audited_tree_is_refused_not_opened(self):
        os.mkfifo(self.root / "zones" / "zone-a" / "pipe")
        self.start()
        result = self.server.call_tool("audit_pack", {"path": "."})
        text = self.assert_is_error(result)
        self.assertEqual(result["structuredContent"]["exit_status"], 2)
        self.assertIn("zones/zone-a/pipe", text)
        self.assertIn("special file", text)


# --------------------------------------------------------------------------- unexpected types are not omitted


class TestSnapshotTypes(unittest.TestCase):
    """The snapshot must reject (or reproduce) every wrong type the runtime rejects.

    Differential: the same malformed layout goes through the MCP snapshot and straight through the
    runtime on the real tree; the errors have to be the same, not merely both non-empty.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-types-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pack"
        self.root.mkdir()
        self.zone = zone_on_disk(self.root)
        self.zone_dir = self.root / self.zone

    def direct(self) -> list[str]:
        try:
            return list(M.runtime.load_zone(self.zone_dir, boundary=self.root).errors)
        except SystemExit as exc:
            return [str(exc)]

    def through_mcp(self) -> tuple[list[str], dict]:
        server = local_server(self, self.root)
        result = call(server, "validate_zone", path=self.zone)
        return result["structuredContent"]["errors"], result

    def assert_agree(self, expect_errors: bool = True):
        direct = self.direct()
        via_mcp, result = self.through_mcp()
        self.assertEqual(bool(direct), expect_errors, direct)
        self.assertEqual(via_mcp, direct, "the snapshot and the runtime disagree")
        self.assertEqual(result["isError"], expect_errors)
        return direct

    def assert_audit_agrees(self, root: Path | None = None) -> tuple[int, str]:
        """audit_pack says what the runtime says when it audits the original tree itself; (status, report)."""
        root = root or self.root
        direct, code = M.runtime.run_audit(root, strict=True, max_zones=M.MAX_AUDIT_ZONES, limits=M.LIMITS)
        with M.SeedServer(root) as server:
            result = call(server, "audit_pack", path=".")["structuredContent"]
        self.assertEqual((result["exit_status"], result["report"]), (code, direct))
        return code, direct

    def replace(self, rel: str, make):
        target = self.zone_dir / rel
        if target.is_dir() and not target.is_symlink():
            shutil.rmtree(target)
        elif target.exists() or target.is_symlink():
            target.unlink()
        make(target)

    def test_a_directory_named_readme(self):
        self.replace("README.md", lambda p: p.mkdir())
        errors = self.assert_agree()
        self.assertTrue(any("README.md: must be a regular file" in e for e in errors), errors)

    def test_a_fifo_named_readme(self):
        self.replace("README.md", os.mkfifo)
        errors = self.assert_agree()
        self.assertTrue(any("README.md: must be a regular file" in e for e in errors), errors)

    def test_a_directory_named_environment_yaml(self):
        self.replace("environment.yaml", lambda p: p.mkdir())
        errors = self.assert_agree()
        self.assertTrue(any("environment.yaml" in e for e in errors), errors)

    def test_a_regular_file_named_npcs(self):
        self.replace("npcs", lambda p: p.write_text("not a directory", encoding="utf-8"))
        errors = self.assert_agree()
        self.assertIn("npcs/: must be a real directory inside the pack root", errors)

    def test_a_regular_file_named_quests(self):
        self.replace("quests", lambda p: p.write_text("not a directory", encoding="utf-8"))
        errors = self.assert_agree()
        self.assertIn("quests/: must be a real directory inside the pack root", errors)

    def test_a_fifo_named_npcs_or_quests(self):
        self.replace("quests", os.mkfifo)
        self.assertIn("quests/: must be a real directory inside the pack root", self.assert_agree())

    def test_a_directory_named_like_an_npc_card(self):
        (self.zone_dir / "npcs").mkdir()
        (self.zone_dir / "npcs" / "example.md").mkdir()
        errors = self.assert_agree()
        self.assertIn("npcs/example.md: must be a regular file inside the pack root (symlinks are refused)", errors)

    def test_a_directory_or_fifo_named_like_a_quest(self):
        (self.zone_dir / "quests" / "dir.md").mkdir()
        os.mkfifo(self.zone_dir / "quests" / "pipe.md")
        errors = self.assert_agree()
        self.assertEqual(sum("must be a regular file" in e for e in errors), 2, errors)

    def test_the_nearest_manifest_is_a_directory_and_the_search_stops_there(self):
        (self.zone_dir / "world-pack.yaml").mkdir()          # the valid manifest one level up is not reached
        errors = self.assert_agree()
        self.assertEqual(errors, ["world-pack.yaml: must be a regular file"])

    def test_a_manifest_directory_between_the_zone_and_the_root_stops_the_search(self):
        (self.root / "zones" / "world-pack.yaml").mkdir()
        self.assertEqual(self.assert_agree(), ["world-pack.yaml: must be a regular file"])

    def test_a_fifo_manifest_stops_the_search_too(self):
        os.mkfifo(self.root / "zones" / "world-pack.yaml")
        self.assertEqual(self.assert_agree(), ["world-pack.yaml: must be a regular file"])

    def test_a_manifest_at_the_root_is_still_found(self):
        self.assert_agree(expect_errors=False)
        (self.root / "world-pack.yaml").unlink()
        self.assertEqual(self.assert_agree(), ["world-pack.yaml: not found between the zone and the pack root"])

    def test_irrelevant_special_files_are_ignored_by_both(self):
        os.mkfifo(self.zone_dir / "notes.fifo")
        os.mkfifo(self.zone_dir / "quests" / "notes.fifo")
        (self.zone_dir / "junk").mkdir()
        self.assert_agree(expect_errors=False)

    def test_symlinks_stay_refused_outright(self):
        os.symlink(self.root / "world-pack.yaml", self.zone_dir / "npcs-link")
        server = local_server(self, self.root)
        result = call(server, "validate_zone", path=self.zone)
        self.assertIn("symlink", result["content"][0]["text"])
        self.assertTrue(result["isError"])

    def test_a_valid_zone_still_matches(self):
        self.assert_agree(expect_errors=False)

    def test_audit_snapshots_keep_directories_and_files_where_the_runtime_looks(self):
        other = zone_on_disk(self.root, "zones/zone-b")
        (self.root / other / "README.md").unlink()
        (self.root / other / "README.md").mkdir()
        (self.root / other / "environment.yaml").unlink()
        (self.root / other / "environment.yaml").mkdir()
        self.assertEqual(self.assert_audit_agrees()[0], 1)

    def test_an_audit_snapshot_holds_only_what_the_runtime_opens(self):
        """Models, audio and textures are charged as entries and then ignored, as the runtime ignores them: they
        neither hit the per-file limit nor spend the byte budget, and the report is the runtime's own."""
        big = 2 * M.MAX_SNAPSHOT_FILE_BYTES
        for rel, size in (("assets/model.glb", big), ("zones/zone-a/portrait.png", big), ("zones/zone-a/npcs/face.png", big),
                          ("zones/zone-a/quests/map.json", 2), ("docs/notes.md", big), ("docs/README.txt", 3)):
            target = self.root / rel
            target.parent.mkdir(parents=True, exist_ok=True)
            target.write_bytes(b"x" * size)
        self.assertEqual(self.assert_audit_agrees()[0], 0)
        snapshot = Path(self.tmp) / "snapshot"
        snapshot.mkdir()
        root_fd, snapshot_fd = M.open_root(self.root), M.open_root(snapshot)
        self.addCleanup(os.close, root_fd)
        self.addCleanup(os.close, snapshot_fd)
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_BYTES", 4096):                  # a few small files, 8 MiB of assets
            M.snapshot_tree(root_fd, [], ".", snapshot_fd)
        self.assertEqual(sorted(p.relative_to(snapshot).as_posix() for p in snapshot.rglob("*")), [
            "assets", "docs", "world-pack.yaml", "zones", "zones/zone-a", "zones/zone-a/README.md",
            "zones/zone-a/environment.yaml", "zones/zone-a/npcs", "zones/zone-a/quests", "zones/zone-a/quests/q-x.md"])

    def test_random_packs_are_audited_the_way_the_runtime_audits_them(self):
        """What the snapshot leaves out must never change the report: trees built from the names the runtime
        looks at (as files and as folders, valid or not) and from names it never opens."""
        junk = "not: [valid\n"
        card = ("# N\n\n```yaml\nnpc_id: npc-a\nname: A\npersona:\n  speech_style: s\n  knowledge_scope:\n"
                "    knows: [x]\n    does_not_know: [y]\n  daily_routine:\n    morning: x\n```\n")
        bodies = {"environment.yaml": [MINIMAL_FILES["environment.yaml"], junk], "world-pack.yaml": [MINIMAL_WORLD, junk],
                  ".md": [card, MINIMAL_FILES["quests/q-x.md"], "# plain\n"]}
        names = ["README.md", "environment.yaml", "world-pack.yaml", "a.md", "notes.txt", "x.png", "npcs", "quests"]
        folders = ["npcs", "quests", "zones", "z1", "assets", "README.md", "environment.yaml"]

        def grow(directory: Path, rng: random.Random, depth: int) -> None:
            directory.mkdir(parents=True, exist_ok=True)
            for name in rng.sample(names, rng.randint(0, 5)):
                if not (directory / name).exists():
                    options = bodies.get(name) or bodies.get(".md" if name.endswith(".md") else "", ["xyz"])
                    (directory / name).write_text(rng.choice(options), encoding="utf-8")
            for name in rng.sample(folders, rng.randint(0, 3) if depth < 3 else 0):
                if not (directory / name).exists():
                    grow(directory / name, rng, depth + 1)

        for seed in range(60):
            root = Path(self.tmp) / f"random-{seed}"
            grow(root, random.Random(seed), 0)
            with self.subTest(seed=seed):
                self.assert_audit_agrees(root)

    def test_what_the_runtime_does_open_is_still_limited_and_a_file_standing_in_for_a_folder_still_counts(self):
        (self.zone_dir / "npcs").mkdir()
        (self.zone_dir / "npcs" / "huge.md").write_bytes(b"x" * (M.MAX_SNAPSHOT_FILE_BYTES + 1))
        result = call(local_server(self, self.root), "audit_pack", path=".")
        self.assertTrue(result["isError"], result)
        self.assertIn("npcs/huge.md", result["content"][0]["text"])
        self.assertIn("byte limit for one file", result["content"][0]["text"])
        (self.zone_dir / "npcs" / "huge.md").unlink()
        (self.zone_dir / "npcs").rmdir()
        (self.zone_dir / "npcs").write_bytes(b"x" * (M.MAX_SNAPSHOT_FILE_BYTES + 1))   # a file where a folder belongs
        self.assertIn("npcs/: must be a real directory inside the pack root", self.assert_audit_agrees()[1])

    def test_links_and_special_files_are_refused_even_where_nothing_would_be_copied(self):
        (self.root / "assets").mkdir()
        os.symlink(self.root / "world-pack.yaml", self.root / "assets" / "link.glb")
        result = call(local_server(self, self.root), "audit_pack", path=".")
        self.assertTrue(result["isError"], result)
        self.assertIn("assets/link.glb: symlinks are refused", result["content"][0]["text"])
        (self.root / "assets" / "link.glb").unlink()
        os.mkfifo(self.root / "assets" / "pipe.wav")
        result = call(local_server(self, self.root), "audit_pack", path=".")
        self.assertTrue(result["isError"], result)
        self.assertIn("assets/pipe.wav: is a special file", result["content"][0]["text"])

    def test_audit_refuses_special_files_anywhere_in_the_tree(self):
        """The audit cannot represent a FIFO, socket or device, so a pack that holds one is not audited.

        This is deliberately stricter than the runtime's own walk (which ignores a FIFO that is not named
        like something it reads); the point is that it is never *silently omitted* from the snapshot.
        """
        cases = {
            "where the runtime looks for environment.yaml": lambda r: (
                (r / "zones/zone-a/environment.yaml").unlink(), os.mkfifo(r / "zones/zone-a/environment.yaml")),
            "in an unrelated place": lambda r: os.mkfifo(r / "zones" / "stray"),
            "where an npc card would be": lambda r: (
                (r / "zones/zone-a/npcs").mkdir(), os.mkfifo(r / "zones/zone-a/npcs/x.md")),
        }
        for index, (label, mutate) in enumerate(cases.items()):
            with self.subTest(label):
                root = Path(self.tmp) / f"audit-{index}"
                root.mkdir()
                zone_on_disk(root)
                mutate(root)
                server = local_server(self, root)
                result = call(server, "audit_pack", path=".")
                self.assertTrue(result["isError"], result)
                self.assertFalse(result["structuredContent"]["ok"])
                self.assertEqual(result["structuredContent"]["exit_status"], 2)
                self.assertIn("special file", result["content"][0]["text"])


# --------------------------------------------------------------------------- enumeration is bounded


class FakeEntry:
    def __init__(self, name: str, kind: str = "file"):
        self.name, self.kind = name, kind

    def is_symlink(self):
        return self.kind == "symlink"

    def is_dir(self, follow_symlinks=True):
        return self.kind == "dir"

    def is_file(self, follow_symlinks=True):
        return self.kind == "file"


class FakeScandir:
    """An endless directory that counts how many entries the caller actually pulled out of it."""

    def __init__(self, total: int, reverse: bool = False):
        self.total, self.pulled, self.reverse = total, 0, reverse
        self.closed = False

    def __call__(self, fd):
        return self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.closed = True
        return False

    def __iter__(self):
        for index in range(self.total):
            self.pulled += 1
            number = (self.total - index) if self.reverse else index
            yield FakeEntry(f"f{number:09d}")


class TestEnumerationBudgets(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-scan-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pack"
        self.root.mkdir()
        self.fd = M.open_root(self.root)
        self.addCleanup(os.close, self.fd)

    def dest_fd(self, path: Path) -> int:
        """A snapshot destination: an existing directory, as a descriptor (that is what snapshots are written to)."""
        fd = M.open_root(path)
        self.addCleanup(os.close, fd)
        return fd

    def test_a_huge_directory_stops_at_the_budget_without_being_materialised(self):
        fake = FakeScandir(10_000_000)
        with mock.patch.object(M.os, "scandir", fake):
            with self.assertRaises(M.ToolError) as caught:
                M.scan_dir(self.fd, "huge", M.SnapshotBudget("huge snapshot", 50, 0))
        self.assertIn("more than 50 entries", str(caught.exception))
        self.assertEqual(fake.pulled, 51)                    # never the other 9,999,949
        self.assertTrue(fake.closed)

    def test_every_visited_entry_is_charged_before_it_is_filtered(self):
        zone = zone_on_disk(self.root)
        for index in range(20):
            (self.root / zone / f"junk-{index}.txt").write_text("x", encoding="utf-8")     # never copied
        server = local_server(self, self.root)
        visited = 3 + 20 + 1             # README.md environment.yaml quests + the junk | quests/q-x.md
        with mock.patch.object(M, "MAX_ZONE_SNAPSHOT_ENTRIES", visited):
            self.assertTrue(call(server, "validate_zone", path=zone)["structuredContent"]["ok"])
        with mock.patch.object(M, "MAX_ZONE_SNAPSHOT_ENTRIES", visited - 1):
            result = call(server, "validate_zone", path=zone)
        self.assertTrue(result["isError"])
        self.assertIn(f"more than {visited - 1} entries", result["content"][0]["text"])

    def test_a_real_directory_with_thousands_of_entries_is_cut_off_early(self):
        crowded = self.root / "zones" / "crowded"
        crowded.mkdir(parents=True)
        for index in range(5000):
            (crowded / f"n{index}.txt").write_text("", encoding="utf-8")
        server = local_server(self, self.root)
        started = time.monotonic()
        with mock.patch.object(M, "MAX_ZONE_SNAPSHOT_ENTRIES", 100):
            result = call(server, "validate_zone", path="zones/crowded")
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertTrue(result["isError"])
        self.assertIn("more than 100 entries", result["content"][0]["text"])

    def test_the_audit_walk_is_charged_per_entry_and_exact(self):
        write_tree(self.root, {"a.txt": "", "README.md": "", "b/c.txt": "", "b/d/e.txt": "", "b/d/environment.yaml": ""})
        (self.root / ".git").mkdir()
        for name in ("one", "two", "three"):
            (self.root / ".git" / name).write_text("", encoding="utf-8")      # not descended into: not charged
        entries = 8                                            # a.txt README.md b .git | c.txt d | e.txt environment.yaml
        dest = Path(self.tmp) / "snap-ok"
        dest.mkdir()
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_ENTRIES", entries):
            M.snapshot_tree(self.fd, [], ".", self.dest_fd(dest))
        self.assertEqual(sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")),
                         ["README.md", "b", "b/d", "b/d/environment.yaml"])    # all are charged; the runtime's are copied
        dest = Path(self.tmp) / "snap-over"
        dest.mkdir()
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_ENTRIES", entries - 1):
            with self.assertRaises(M.ToolError) as caught:
                M.snapshot_tree(self.fd, [], ".", self.dest_fd(dest))
        self.assertIn("entries", str(caught.exception))

    def test_only_the_bounded_collection_is_sorted(self):
        fake = FakeScandir(200, reverse=True)
        with mock.patch.object(M.os, "scandir", fake):
            found = M.scan_dir(self.fd, "x", M.SnapshotBudget("x", 200, 0))
        names = [name for name, _ in found]
        self.assertEqual(names, sorted(names))
        self.assertEqual(len(names), 200)

    def nest(self, depth: int) -> Path:
        deep = self.root
        for _ in range(depth):
            deep = deep / "d"
        deep.mkdir(parents=True)
        (deep / "environment.yaml").write_text("x", encoding="utf-8")
        return deep

    def test_the_walk_is_iterative_and_depth_limited(self):
        self.nest(M.MAX_SNAPSHOT_DEPTH)
        dest = Path(self.tmp) / "deep-ok"
        dest.mkdir()
        dest_fd = self.dest_fd(dest)
        before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
        saved = sys.getrecursionlimit()
        sys.setrecursionlimit(frames_here() + 40)     # a recursive walk needs several frames per level
        try:
            M.snapshot_tree(self.fd, [], ".", dest_fd)
        finally:
            sys.setrecursionlimit(saved)
        self.assertTrue(next(dest.rglob("environment.yaml")).is_file())
        if before is not None:
            self.assertEqual(len(os.listdir("/proc/self/fd")), before)            # no descriptor left open

    def test_a_tree_below_the_depth_limit_is_refused_with_a_bounded_error(self):
        self.nest(M.MAX_SNAPSHOT_DEPTH + 1)
        server = local_server(self, self.root)
        result = call(server, "audit_pack", path=".")
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["exit_status"], 2)
        self.assertIn(f"more than {M.MAX_SNAPSHOT_DEPTH} levels deep", result["content"][0]["text"])
        self.assertLessEqual(len(result["content"][0]["text"].encode("utf-8")), M.MAX_MESSAGE_BYTES)

    def test_a_very_deep_tree_does_not_recurse(self):
        deep = self.root
        for _ in range(300):
            deep = deep / "n"
        deep.mkdir(parents=True)
        server = local_server(self, self.root)
        started = time.monotonic()
        result = call(server, "audit_pack", path=".")
        self.assertLess(time.monotonic() - started, 5.0)
        self.assertEqual(result["structuredContent"]["exit_status"], 2)
        self.assertIn("levels deep", result["content"][0]["text"])

    def test_templates_listing_is_bounded_too(self):
        repo = fake_checkout(Path(self.tmp) / "repo")
        for index in range(30):
            (repo / "templates" / f"t{index}.md").write_text("x", encoding="utf-8")
        repo_fd = M.open_root(repo)
        self.addCleanup(os.close, repo_fd)
        with mock.patch.object(M, "MAX_TEMPLATE_ENTRIES", 10):
            with self.assertRaises(M.ToolError):
                M.template_names(repo_fd)
        self.assertEqual(len(M.template_names(repo_fd)), 30)


# --------------------------------------------------------------------------- scratch inside the audited tree


class TestScratchInsideTheAuditedTree(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-inside-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp) / "pack"
        shutil.copytree(EXAMPLE, self.root)
        self.spool = self.root / "spool"                       # TMPDIR lives inside --root
        self.spool.mkdir()
        self.server_env = {"TMPDIR": str(self.spool)}

    def assert_spool_empty(self):
        self.assertEqual(sorted(p.name for p in self.spool.iterdir()), [], "scratch directory was not removed")

    def test_audit_of_the_root_with_tmpdir_inside_it(self):
        self.start()
        started = time.monotonic()
        result = self.server.call_tool("audit_pack", {"path": "."})
        self.assertLess(time.monotonic() - started, 20.0)
        summary = self.assert_ok(result)
        self.assertEqual(summary["exit_status"], 0)
        self.assertIn("✓ zones/zone-001", summary["report"])
        self.assertNotIn("seed-mcp-", summary["report"])
        self.assert_spool_empty()
        self.assertEqual(self.server.request("ping")["result"], {})

    def make_scratch(self) -> "M.Scratch":
        """A real scratch directory in the spool, which is inside the tree that is about to be snapshotted."""
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.spool)}):
            scratch = M.create_scratch()
        self.addCleanup(scratch.remove)
        return scratch

    def test_the_scratch_directory_is_not_copied_into_itself(self):
        """The old behaviour: the snapshot destination existed below the source, so the copy walked into it."""
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        scratch = self.make_scratch()
        dest_fd = M.make_dir_at(scratch.fd, "pack")
        self.addCleanup(os.close, dest_fd)
        M.snapshot_tree(root_fd, [], ".", dest_fd, skip=scratch.identity)
        dest = scratch.path / "pack"
        names = sorted(p.name for p in dest.iterdir())
        self.assertIn("spool", names)                          # the pack's own directory is copied...
        self.assertEqual(list((dest / "spool").iterdir()), [])  # ...without the scratch directory in it
        self.assertEqual(names, sorted(p.name for p in self.root.iterdir()))

    def test_without_the_exclusion_the_copy_does_walk_into_itself(self):
        """Control for the test above: this is what the exclusion prevents."""
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        scratch = self.make_scratch()
        dest_fd = M.make_dir_at(scratch.fd, "pack")
        self.addCleanup(os.close, dest_fd)
        with mock.patch.object(M, "MAX_SNAPSHOT_DEPTH", 4):
            with self.assertRaises(M.ToolError) as caught:
                M.snapshot_tree(root_fd, [], ".", dest_fd)
        self.assertIn("levels deep", str(caught.exception))

    def test_the_scratch_directory_is_excluded_by_identity_not_by_name(self):
        link = Path(self.tmp) / "spool-link"
        os.symlink(self.spool, link)                            # TMPDIR is a symlink into the tree
        self.server_env = {"TMPDIR": str(link)}
        self.start()
        summary = self.assert_ok(self.server.call_tool("audit_pack", {"path": "."}))
        self.assertEqual(summary["exit_status"], 0)
        self.assert_spool_empty()

    def test_auditing_the_tmpdir_itself(self):
        self.start()
        result = self.server.call_tool("audit_pack", {"path": "spool"})
        self.assertEqual(result["structuredContent"]["exit_status"], 1)         # no zones in it: strict fails
        self.assertIn("no zones found", result["content"][0]["text"])
        self.assert_spool_empty()

    def test_validating_a_zone_with_tmpdir_inside_it(self):
        zone_spool = self.root / "zones" / "zone-001" / "spool"
        zone_spool.mkdir()
        self.server_env = {"TMPDIR": str(zone_spool)}
        self.start()
        self.assert_ok(self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE}))
        self.assertEqual(list(zone_spool.iterdir()), [])


# --------------------------------------------------------------------------- malformed scalars are file errors


class TestMalformedYamlScalars(ServerTestCase):
    """`!!int ''`, `!!bool hi` and `!!timestamp abc` leave PyYAML as IndexError, KeyError and AttributeError.

    They used to reach the dispatcher as -32603 plus a traceback; they are per-file validation errors.
    """

    SCALARS = ("!!int ''", "!!bool hi", "!!timestamp abc")

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-scalar-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def env(self, scalar: str) -> str:
        return MINIMAL_FILES["environment.yaml"].replace("temperature_c: 18", f"temperature_c: {scalar}")

    def tool_result(self, tool: str, arguments: dict) -> dict:
        response = self.server.request("tools/call", {"name": tool, "arguments": arguments})
        self.assertIn("result", response, f"{tool} leaked a protocol error: {response}")
        self.assertTrue(response["result"]["isError"])
        return response["result"]

    def assert_file_error(self, errors: list, filename: str = "environment.yaml"):
        self.assertTrue(any(filename in e and "does not parse" in e for e in errors), errors)
        self.assertFalse(any("Traceback" in e for e in errors), errors)

    def test_through_validate_zone_files(self):
        for scalar in self.SCALARS:
            result = self.tool_result("validate_zone_files", {
                "files": {**MINIMAL_FILES, "environment.yaml": self.env(scalar)}, "world_pack": MINIMAL_WORLD})
            self.assert_file_error(result["structuredContent"]["errors"])
            self.assertEqual(self.server.request("ping")["result"], {}, scalar)

    def test_through_validate_zone(self):
        zone = zone_on_disk(self.root)
        for scalar in self.SCALARS:
            (self.root / zone / "environment.yaml").write_text(self.env(scalar), encoding="utf-8")
            result = self.tool_result("validate_zone", {"path": zone})
            self.assert_file_error(result["structuredContent"]["errors"])
            self.assertEqual(self.server.request("ping")["result"], {}, scalar)

    def test_through_audit_pack(self):
        zone = zone_on_disk(self.root)
        for scalar in self.SCALARS:
            (self.root / zone / "environment.yaml").write_text(self.env(scalar), encoding="utf-8")
            result = self.tool_result("audit_pack", {"path": "."})
            self.assertEqual(result["structuredContent"]["exit_status"], 1)
            self.assertIn("environment.yaml: does not parse", result["structuredContent"]["report"])
            self.assertEqual(self.server.request("ping")["result"], {}, scalar)

    def test_every_file_kind_reports_it_as_that_files_error(self):
        scaffold = self.server.call_tool("scaffold_zone", {"zone_id": "zone-yaml", "name": "yaml"})
        files = scaffold["structuredContent"]["files"]
        npc_name = next(rel for rel in files if rel.startswith("npcs/"))
        for scalar in self.SCALARS:
            broken = {
                "README.md": files["README.md"].replace('name: "yaml"', f"name: {scalar}"),
                npc_name: files[npc_name].replace("role:", f"role: {scalar}\n#", 1),
                "quests/q-zone-yaml-intro.md": files["quests/q-zone-yaml-intro.md"].replace(
                    "quest_id:", f"title: {scalar}\n#", 1),
            }
            for rel, content in broken.items():
                self.assertNotEqual(content, files[rel], (rel, "the test did not change the file"))
                result = self.tool_result("validate_zone_files", {
                    "files": {**files, rel: content}, "world_pack": scaffold["structuredContent"]["world_pack"]})
                self.assertTrue(any(rel.split("/")[-1] in e and "does not parse" in e
                                    for e in result["structuredContent"]["errors"]),
                                (rel, scalar, result["structuredContent"]["errors"]))
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_unsupported_explicit_tags_are_refused_but_plain_text_is_not(self):
        result = self.tool_result("validate_zone_files", {
            "files": {**MINIMAL_FILES, "environment.yaml": self.env("!!timestamp 2020-01-01")},
            "world_pack": MINIMAL_WORLD})
        self.assertTrue(any("not accepted" in e for e in result["structuredContent"]["errors"]))
        ok = self.server.call_tool("validate_zone_files", {
            "files": {**MINIMAL_FILES, "environment.yaml": self.env("!!int '18'")}, "world_pack": MINIMAL_WORLD})
        self.assert_ok(ok)


# --------------------------------------------------------------------------- versions, batches, error ids


class TestBatchesAndErrorIds(ServerTestCase):
    """What a session may send, and how an error without a readable id is written, depends on the version."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-batch-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)

    def session(self, version: str | None) -> Server:
        self.start(handshake=False)
        if version is not None:
            self.server.handshake(version)
        return self.server

    def send_batch(self, items) -> object:
        self.server.send_raw(json.dumps(items).encode("utf-8") + b"\n")
        return self.server.read()

    @staticmethod
    def ping(request_id) -> dict:
        return {"jsonrpc": "2.0", "id": request_id, "method": "ping"}

    # ------------------------------------------------------------------ batches in a 2025-03-26 session

    def test_a_march_session_processes_a_batch_and_answers_with_an_array(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        response = self.send_batch([
            self.ping(1), {"jsonrpc": "2.0", "method": "notifications/initialized"},
            self.ping("b"), {"jsonrpc": "2.0", "id": 3, "method": "tools/list"}])
        self.assertIsInstance(response, list)
        self.assertEqual([item["id"] for item in response], [1, "b", 3])          # the notification has no answer
        self.assertEqual(response[0]["result"], {})
        self.assertEqual(sorted(t["name"] for t in response[2]["result"]["tools"]), TOOL_NAMES)
        self.assertEqual(self.server.request("ping", req_id=9)["id"], 9)          # the stream is still in step

    def test_a_batch_may_hold_tool_calls_and_failures(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        response = self.send_batch([
            {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
             "params": {"name": "get_template", "arguments": {"name": "quest.md"}}},
            {"jsonrpc": "2.0", "id": 2, "method": "no/such"},
            {"jsonrpc": "2.0", "id": True, "method": "ping"},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "list_templates", "arguments": {}}}])
        self.assertEqual(len(response), 4)
        self.assertFalse(response[0]["result"]["isError"])
        self.assertEqual(response[1]["error"]["code"], -32601)
        self.assertEqual(response[1]["id"], 2)
        self.assertEqual(response[2]["error"]["code"], -32600)
        self.assertIsNone(response[2]["id"])
        self.assertFalse(response[3]["result"]["isError"])

    def test_elements_that_are_not_objects_get_an_error_each(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        response = self.send_batch([1, "x", self.ping(5), {"jsonrpc": "2.0", "method": "ping"}])
        self.assertEqual(len(response), 3)                          # the notification-shaped ping gets none
        self.assertEqual([item["error"]["code"] for item in response[:2]], [-32600, -32600])
        self.assertEqual([item["id"] for item in response], [None, None, 5])

    def test_a_batch_of_only_notifications_gets_nothing_at_all(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        self.server.send_raw(json.dumps([{"jsonrpc": "2.0", "method": "notifications/initialized"},
                                         {"jsonrpc": "2.0", "method": "anything/else"}]).encode() + b"\n")
        self.assertEqual(self.server.request("ping", req_id=2)["id"], 2)          # no empty array in between

    def test_responses_inside_a_batch_are_ignored(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        response = self.send_batch([{"jsonrpc": "2.0", "id": 1, "result": {}}, self.ping(2)])
        self.assertEqual([item["id"] for item in response], [2])

    def test_an_empty_batch_is_invalid_in_every_session(self):
        for version in M.SUPPORTED_PROTOCOL_VERSIONS:
            with self.subTest(version):
                response = self.exchange(version, b"[]")
                self.assertIsInstance(response, dict)
                self.assertEqual(response["error"]["code"], -32600)

    def exchange(self, version, raw: bytes):
        """Send one raw line in a (cached) session of that version; the reply. The session stays in step."""
        if not hasattr(self, "_sessions"):
            self._sessions = {}
        if version not in self._sessions:
            server = Server(self.root, handshake=False)
            self.addCleanup(server.close)
            if version is not None:
                server.handshake(version)
            self._sessions[version] = server
        server = self._sessions[version]
        server.send_raw(raw + b"\n")
        response = server.read()
        server.send(self.ping(99))
        self.assertEqual(server.read()["id"], 99)
        return response

    def test_a_batch_runs_a_bounded_number_of_requests_and_answers_each_of_the_rest_with_an_error(self):
        """The limit is on work, not on the whole line: the over-limit requests are answered, not run, and the
        answers of the ones that did run are not thrown away with them."""
        self.session(M.BATCH_PROTOCOL_VERSION)
        exact = self.send_batch([self.ping(i) for i in range(M.MAX_BATCH_ITEMS)])
        self.assertEqual(len(exact), M.MAX_BATCH_ITEMS)
        self.assertTrue(all("result" in item for item in exact))
        over = self.send_batch([self.ping(i) for i in range(M.MAX_BATCH_ITEMS + 4)])
        self.assertEqual([item["id"] for item in over], list(range(M.MAX_BATCH_ITEMS + 4)))
        self.assertTrue(all("result" in item for item in over[:M.MAX_BATCH_ITEMS]))
        for item in over[M.MAX_BATCH_ITEMS:]:
            self.assertEqual(item["error"]["code"], -32600)
            self.assertIn(str(M.MAX_BATCH_ITEMS), item["error"]["message"])
        self.assertEqual(self.server.request("ping", req_id=7)["id"], 7)

    def test_seventeen_notifications_are_not_an_error(self):
        """Notifications never get a response, so a batch of nothing but them is answered with nothing, however long."""
        self.session(M.BATCH_PROTOCOL_VERSION)
        note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
        for count in (M.MAX_BATCH_ITEMS, M.MAX_BATCH_ITEMS + 1, 500):
            self.server.send_raw(json.dumps([note] * count).encode() + b"\n")
        unknown = {"jsonrpc": "2.0", "method": "anything/else", "params": {"x": 1}}
        self.server.send_raw(json.dumps([unknown] * 40).encode() + b"\n")
        self.assertEqual(self.server.request("ping", req_id=2)["id"], 2)       # the first thing back is this answer

    def test_notifications_and_responses_do_not_count_against_the_work_limit(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        note = {"jsonrpc": "2.0", "method": "notifications/x"}
        reply = {"jsonrpc": "2.0", "id": 77, "result": {}}
        items = [note, reply] * 30 + [self.ping(i) for i in range(M.MAX_BATCH_ITEMS)] + [note] * 30
        response = self.send_batch(items)
        self.assertEqual([item["id"] for item in response], list(range(M.MAX_BATCH_ITEMS)))
        self.assertTrue(all("result" in item for item in response))

    def test_a_valid_ping_and_an_unpaired_surrogate_are_answered_separately(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        response = self.send_batch([self.ping(1), {"jsonrpc": "2.0", "id": 2, "method": "pi\ud800ng"}, self.ping(3)])
        self.assertEqual([item["id"] for item in response], [1, 2, 3])        # the readable id is echoed
        self.assertEqual(response[0]["result"], {})
        self.assertEqual(response[1]["error"]["code"], -32700)
        self.assertIn("surrogate", response[1]["error"]["message"])
        self.assertEqual(response[2]["result"], {})
        self.assertEqual(self.server.request("ping", req_id=4)["id"], 4)

    def test_an_unusable_member_never_takes_its_siblings_with_it(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        items = [
            self.ping("a"),
            {"jsonrpc": "2.0", "id": 2, "method": "ping", "params": {"x": "__INF__"}},     # becomes 1e999: not finite
            {"jsonrpc": "2.0", "id": "b\ud800", "method": "ping"},                         # the id itself is unusable
            {"jsonrpc": "2.0", "method": "notifications/x", "params": {"s": "\ud800"}},    # a notification: no answer
            {"jsonrpc": "2.0", "id": 9, "result": "\ud800"},                              # a response: ignored
            7,                                                                              # not even an object
            self.ping("z"),
        ]
        self.server.send_raw(json.dumps(items).replace('"__INF__"', "1e999").encode() + b"\n")
        response = self.server.read()
        self.assertEqual(len(response), 5, response)
        self.assertEqual(response[0], {"jsonrpc": "2.0", "id": "a", "result": {}})
        self.assertEqual((response[1]["id"], response[1]["error"]["code"]), (2, -32700))
        self.assertIsNone(response[2]["id"])
        self.assertEqual(response[2]["error"]["code"], -32700)
        self.assertEqual((response[3]["id"], response[3]["error"]["code"]), (None, -32600))
        self.assertEqual(response[4], {"jsonrpc": "2.0", "id": "z", "result": {}})

    def test_an_unreadable_notification_is_not_answered_outside_a_batch_either(self):
        """JSON-RPC 4.1: a notification never gets a response, whatever it holds."""
        server = self.session(M.DEFAULT_PROTOCOL_VERSION)
        server.send_raw(b'{"jsonrpc":"2.0","method":"notifications/x","params":{"s":"\\ud800"}}\n')
        server.send_raw(b'{"jsonrpc":"2.0","method":"notifications/x","params":{"n":1e999}}\n')
        server.send_raw(b'{"jsonrpc":"2.0","id":5,"result":{"s":"\\ud800"}}\n')       # a response
        response = server.request("ping", req_id=6)
        self.assertEqual(response["id"], 6)
        server.send_raw(b'{"jsonrpc":"2.0","id":7,"method":"ping","params":{"s":"\\ud800"}}\n')
        answered = server.read()
        self.assertEqual((answered["error"]["code"], answered["id"] if "id" in answered else None), (-32700, 7))

    # ------------------------------------------------------------------ batches in every other session

    def test_newer_sessions_reject_batches(self):
        for version in ("2025-06-18", "2025-11-25"):
            with self.subTest(version):
                response = self.exchange(version, json.dumps([self.ping(1)]).encode())
                self.assertIsInstance(response, dict)
                self.assertEqual(response["error"]["code"], -32600)
                self.assertIn("2025-03-26", response["error"]["message"])

    def test_a_batch_before_negotiation_is_rejected(self):
        self.session(None)
        response = self.send_batch([self.ping(1)])
        self.assertEqual(response["error"]["code"], -32600)
        self.assertIsNone(response["id"])                               # nothing negotiated: JSON-RPC's null
        self.assertEqual(self.server.request("ping", req_id=2)["id"], 2)

    # ------------------------------------------------------------------ error ids follow the version

    def error_for(self, version, raw: bytes) -> dict:
        return self.exchange(version, raw)

    def test_a_negotiated_2025_11_25_session_omits_an_id_that_cannot_be_known(self):
        cases = {
            "parse error": b'{"jsonrpc": "2.0", "id": 1, "method": \n',
            "invalid id type": b'{"jsonrpc":"2.0","id":true,"method":"ping"}',
            "null id": b'{"jsonrpc":"2.0","id":null,"method":"ping"}',
            "not an object": b'"ping"',
            "oversized line": b'{"x":"' + b"a" * (M.MAX_REQUEST_BYTES + 10) + b'"}',
        }
        for label, raw in cases.items():
            with self.subTest(label):
                response = self.error_for("2025-11-25", raw)
                self.assertIn("error", response)
                self.assertNotIn("id", response, response)

    def test_older_and_unnegotiated_sessions_keep_a_null_id(self):
        for version in ("2025-06-18", "2025-03-26", None):
            for label, raw in (("parse error", b'{"jsonrpc": "2.0", "id": 1, "method": \n'),
                               ("invalid id", b'{"jsonrpc":"2.0","id":true,"method":"ping"}')):
                with self.subTest(version=version, case=label):
                    response = self.error_for(version, raw)
                    self.assertIn("id", response, response)
                    self.assertIsNone(response["id"])

    def test_errors_that_do_have_an_id_keep_it_in_every_session(self):
        for version in (*M.SUPPORTED_PROTOCOL_VERSIONS, None):
            with self.subTest(version):
                response = self.error_for(version, b'{"jsonrpc":"2.0","id":7,"method":"no/such"}')
                self.assertEqual(response["id"], 7)
                self.assertEqual(response["error"]["code"], -32601)

    def test_the_serializer_follows_the_same_rule(self):
        self.assertNotIn("id", M.rpc_error(None, -32700, "x", omit_null_id=True))
        self.assertIsNone(M.rpc_error(None, -32700, "x")["id"])
        self.assertEqual(M.rpc_error(3, -32601, "x", omit_null_id=True)["id"], 3)
        self.assertEqual(M.rpc_error("a", -32601, "x")["id"], "a")
        broken = {"a": float("nan")}
        self.assertNotIn("id", json.loads(M.encode_message(broken, omit_null_id=True)))
        self.assertIsNone(json.loads(M.encode_message(broken))["id"])
        batch = json.loads(M.encode_message([{"jsonrpc": "2.0", "id": 1, "result": {}}]))
        self.assertEqual(batch[0]["id"], 1)


# --------------------------------------------------------------------------- an audit that never ran is status 2


class TestAuditExitStatus(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-status-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        zone_on_disk(self.root)
        self.start()

    FAILURES = {
        "missing path": {},
        "absolute path": {"path": "/etc"},
        "traversal": {"path": "../outside"},
        "traversal in the middle": {"path": "zones/../.."},
        "empty path": {"path": ""},
        "not a string": {"path": 5},
        "backslash": {"path": "zones\\zone-a"},
        "too long": {"path": "x" * (M.MAX_PATH_LENGTH + 1)},
        "NUL byte": {"path": "zones\x00"},
        "unknown argument": {"path": ".", "extra": 1},
        "does not exist": {"path": "no/such/dir"},
        "is a file": {"path": "world-pack.yaml"},
    }

    def test_every_failure_before_the_audit_runs_reports_status_2_and_says_why(self):
        for label, arguments in self.FAILURES.items():
            with self.subTest(label):
                result = self.server.call_tool("audit_pack", arguments)
                structured = result["structuredContent"]
                self.assertTrue(result["isError"], result)
                self.assertFalse(structured["ok"])
                self.assertEqual(structured["exit_status"], 2, structured)
                self.assertTrue(structured["report"].strip(), "the report must say why nothing ran")
                self.assertEqual(structured["report"], structured["error"])
                self.assertEqual(result["content"][0]["text"], structured["report"])

    def test_the_default_of_every_failure_payload_is_status_2(self):
        server = M.SeedServer(self.root)
        self.addCleanup(server.close)
        self.assertEqual(server.tools["audit_pack"].empty["exit_status"], 2)
        failure = M.tool_failure(server.tools["audit_pack"], "why")
        self.assertEqual((failure["structuredContent"]["exit_status"], failure["structuredContent"]["report"]), (2, "why"))

    def test_the_other_statuses_are_unchanged(self):
        ok = self.server.call_tool("audit_pack", {"path": "."})
        self.assertEqual((ok["structuredContent"]["ok"], ok["structuredContent"]["exit_status"]), (True, 0))
        (self.root / "zones" / "zone-a" / "environment.yaml").write_text("x: 1\n", encoding="utf-8")
        failed = self.server.call_tool("audit_pack", {"path": "."})
        self.assertEqual((failed["structuredContent"]["ok"], failed["structuredContent"]["exit_status"]), (False, 1))
        self.assertTrue(failed["isError"])


# --------------------------------------------------------------------------- documented limits are exact


class TestDiagnosticBounds(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-bounds-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)

    def test_cap_errors_never_exceeds_the_entry_limit_and_the_marker_is_counted(self):
        self.assertEqual(M.MAX_ERRORS, 200)
        for total in (1, 199, 200):
            capped = M.cap_errors([f"e{i}" for i in range(total)])
            self.assertEqual(len(capped), total)
            self.assertFalse(any("未列出" in e for e in capped))
        capped = M.cap_errors([f"e{i}" for i in range(201)])
        self.assertEqual(len(capped), 200)
        self.assertEqual(capped[:199], [f"e{i}" for i in range(199)])
        self.assertEqual(capped[-1], "…另有 2 個錯誤未列出（共 201 個）")
        for total in (1000, 50_000):
            capped = M.cap_errors([f"e{i}" for i in range(total)])
            self.assertEqual(len(capped), 200)
            self.assertIn(f"共 {total} 個", capped[-1])

    def test_cap_errors_never_exceeds_the_byte_limit_and_the_marker_is_counted(self):
        self.assertEqual(M.MAX_DIAGNOSTIC_BYTES, 32_768)
        entries = ["漢" * M.MAX_ERROR_ENTRY_CHARS] * 500
        capped = M.cap_errors(entries)
        self.assertLessEqual(len(capped), M.MAX_ERRORS)
        self.assertLessEqual(sum(len(e.encode("utf-8")) for e in capped), M.MAX_DIAGNOSTIC_BYTES)
        self.assertIn("未列出", capped[-1])
        tight = M.cap_errors(["x" * 100] * 50, 200, 1000)
        self.assertLessEqual(sum(len(e.encode("utf-8")) for e in tight), 1000)
        fits = M.cap_errors(["x" * 100] * 10, 200, 1000)
        self.assertEqual(len(fits), 10)
        self.assertEqual(sum(len(e.encode("utf-8")) for e in fits), 1000)           # exactly on the limit: kept

    def test_one_entry_is_bounded_in_bytes_too(self):
        for text in ("😀" * 5000, "漢" * 5000, "x" * 5000):
            (entry,) = M.cap_errors([text])
            self.assertLessEqual(len(entry), M.MAX_ERROR_ENTRY_CHARS + 1)
            self.assertLessEqual(len(entry.encode("utf-8")), M.MAX_MESSAGE_BYTES)

    def test_clip_bytes_cuts_on_a_character_boundary_and_counts_its_marker(self):
        self.assertEqual(M.clip_bytes("short", 10), "short")
        self.assertEqual(M.clip_bytes("a" * 10, 10), "a" * 10)
        self.assertEqual(M.clip_bytes("a" * 11, 10), "a" * 7 + "…")
        cut = M.clip_bytes("漢" * 10, 8)
        self.assertLessEqual(len(cut.encode("utf-8")), 8)
        cut.encode("utf-8")
        for limit in range(4, 40):
            for text in ("😀" * 30, "a漢😀" * 10):
                clipped = M.clip_bytes(text, limit)
                self.assertLessEqual(len(clipped.encode("utf-8")), limit, (limit, text))
        self.assertEqual(M.clip_bytes("a\ud800b", 100), "a?b")      # a lone surrogate is replaced, never raised

    def test_a_failure_message_is_bounded_in_utf8_bytes_not_characters(self):
        tool = M.SeedServer(REPO).tools["get_spec"]
        self.assertEqual(M.MAX_MESSAGE_BYTES, 4096)
        for text in ("😀" * 10_000, "漢" * 10_000, "x" * 10_000, "é" * 10_000):
            failure = M.tool_failure(tool, text)
            shown = failure["content"][0]["text"]
            self.assertLessEqual(len(shown.encode("utf-8")), M.MAX_MESSAGE_BYTES, text[:1])
            self.assertEqual(shown, failure["structuredContent"]["error"])
            self.assertTrue(failure["isError"])
        self.assertEqual(M.tool_failure(tool, "short")["content"][0]["text"], "short")

    def test_interpolated_avatar_keys_are_bounded(self):
        self.start()
        base = {"avatar_id": "abc", "display_name": "d", "origin_world": "o"}
        many = {f"k{i}": 1 for i in range(10_000)}
        huge = {"k" * 400_000: 1}
        for label, extra in (("many unknown keys", many), ("one huge key", huge),
                             ("wide keys", {"漢" * 1000 + str(i): 1 for i in range(50)})):
            with self.subTest(label):
                result = self.server.call_tool("nexus_convert", {"avatar": {**base, **extra},
                                                                 "target_profile": "ballistic_frontier"})
                text = self.assert_is_error(result)
                self.assertLessEqual(len(text.encode("utf-8")), M.MAX_MESSAGE_BYTES)
                self.assertIn("unknown keys", text)
        text = self.assert_is_error(self.server.call_tool("nexus_convert", {
            "avatar": {**base, **many}, "target_profile": "ballistic_frontier"}))
        self.assertIn(f"and {len(many) - M.MAX_LISTED_NAMES} more", text)
        skills = self.server.call_tool("nexus_convert", {
            "avatar": {**base, "skills": {"s" * 100: "x"}}, "target_profile": "ballistic_frontier"})
        self.assertLessEqual(len(self.assert_is_error(skills)), M.MAX_MESSAGE_BYTES)

    def test_unknown_arguments_are_listed_in_bounded_number_and_width(self):
        self.start()
        arguments = {f"{'z' * 300}{i}": 1 for i in range(2_000)}
        result = self.server.call_tool("get_template", arguments)
        text = self.assert_is_error(result)
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_MESSAGE_BYTES)
        self.assertIn("more", text)
        self.assertLessEqual(text.count("'zzz"), M.MAX_LISTED_NAMES)          # at most that many names are quoted

    def test_describe_names_lists_at_most_the_limit(self):
        names = [f"name-{i:03d}-" + "n" * 200 for i in range(30)]
        shown = M.describe_names(names)
        self.assertEqual(shown.count("name-"), M.MAX_LISTED_NAMES)
        self.assertIn("and 22 more", shown)
        self.assertLessEqual(len(shown), M.MAX_LISTED_NAMES * (M.MAX_NAME_ECHO_CHARS + 8) + 40)
        self.assertEqual(M.describe_names({"only"}), "['only']")

    def test_validate_zone_reports_exactly_the_limits_through_the_transport(self):
        zone = zone_on_disk(self.root)
        self.start()
        for index in range(M.MAX_ERRORS * 2):           # one error per file: a single file lists only its first few
            (self.root / zone / "quests" / f"bad-{index:03d}.md").write_text(
                f'---\nquest_id: "b{index}"\nx{index}: 1\n---\n\n# b\n', encoding="utf-8")
        errors = self.server.call_tool("validate_zone", {"path": zone})["structuredContent"]["errors"]
        self.assertEqual(len(errors), M.MAX_ERRORS)                    # the marker is one of the 200
        self.assertIn("未列出", errors[-1])
        self.assertIn(f"共 {M.MAX_ERRORS * 2} 個", errors[-1])
        for path in (self.root / zone / "quests").glob("bad-*.md"):
            path.unlink()
        for index in range(300):
            (self.root / zone / "quests" / f"wide-{index:03d}.md").write_text(
                f'---\nquest_id: "w{index}"\n{"漢" * 90}{index}: 1\n---\n\n# w\n', encoding="utf-8")
        errors = self.server.call_tool("validate_zone", {"path": zone})["structuredContent"]["errors"]
        self.assertLess(len(errors), M.MAX_ERRORS)                     # the byte budget bites first here
        self.assertLessEqual(sum(len(e.encode("utf-8")) for e in errors), M.MAX_DIAGNOSTIC_BYTES)
        self.assertIn("未列出", errors[-1])
        self.assertIn("共 300 個", errors[-1])

    def test_one_file_with_thousands_of_problems_is_a_bounded_handful_of_lines(self):
        """The unknown keys of one mapping are listed a few at a time and counted, not stored."""
        zone = zone_on_disk(self.root)
        keys = "".join(f"k{i}: 1\n" for i in range(5000))
        (self.root / zone / "README.md").write_text(
            f'---\nzone_id: "zone-x"\nname: "X"\n{keys}---\n\n# X\n', encoding="utf-8")
        self.start()
        result = self.server.call_tool("validate_zone", {"path": zone})
        errors = result["structuredContent"]["errors"]
        # the first few keys, the runtime's line about the rest, and the marker that says the list is partial
        self.assertEqual(len(errors), M.LIMITS.max_unknown_keys + 2)
        self.assertIn("4990 more unknown keys are not listed", errors[-2])
        self.assertIn("共 5000 個", errors[-1])
        text = result["content"][0]["text"]
        self.assertIn(f"：5000 個錯誤（僅列出前 {M.LIMITS.max_unknown_keys + 1} 個）", text.splitlines()[0])


# --------------------------------------------------------------------------- cursors and task augmentation


class TestPaginationAndTasks(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-page-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def test_no_cursor_is_valid_because_none_is_ever_issued(self):
        for cursor in ("abc", "", "eyJwYWdlIjoyfQ==", 5, 1.5, None, True, ["x"], {"page": 2}):
            with self.subTest(cursor=cursor):
                error = self.assert_error(self.server.request("tools/list", {"cursor": cursor}), -32602)
                self.assertIn("cursor", error["message"])
        listed = self.server.request("tools/list")["result"]
        self.assertNotIn("nextCursor", listed)
        self.assertEqual(sorted(t["name"] for t in listed["tools"]), TOOL_NAMES)

    def test_meta_is_not_a_cursor(self):
        listed = self.server.request("tools/list", {"_meta": {"progressToken": "p1"}})
        self.assertEqual(len(listed["result"]["tools"]), len(TOOL_NAMES))

    def test_the_cursor_check_comes_after_the_initialize_check(self):
        fresh = M.SeedServer(REPO)
        self.addCleanup(fresh.close)
        response = fresh.process(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list",
                                             "params": {"cursor": "abc"}}).encode())
        self.assertEqual(response["error"]["code"], -32002)

    def test_task_augmentation_is_ignored_and_the_ordinary_result_comes_back(self):
        """2025-11-25 Tasks: a receiver without the tasks capability processes the request normally and
        ignores the task field. The tool runs, and what is returned is the plain result (no task object)."""
        plain = self.server.request("tools/call", {"name": "get_template", "arguments": {"name": "quest.md"}})
        self.assertIn("result", plain)
        for task in ({"ttl": 60000}, {}, None, "x", 5, [1], {"unknown": {"nested": True}}):
            with self.subTest(task=task):
                augmented = self.server.request(
                    "tools/call", {"name": "get_template", "arguments": {"name": "quest.md"}, "task": task})
                self.assertEqual(augmented["result"], plain["result"])
                self.assertNotIn("task", augmented["result"])
                self.assertNotIn("error", augmented)
        failing = self.server.request(
            "tools/call", {"name": "get_template", "arguments": {"name": "nope.md"}, "task": {"ttl": 1}})
        self.assertTrue(failing["result"]["isError"])          # a tool-level failure stays a tool-level failure

    def test_an_augmented_call_runs_the_tool_exactly_once(self):
        server = M.SeedServer(REPO)
        self.addCleanup(server.close)
        server.initialized = True
        ran = []
        server.tools["counted"] = M.Tool(
            name="counted", description="test only", input_schema=M.input_schema({}),
            output_schema=M.output_schema({}), empty={"ok": False},
            handler=lambda args: (ran.append(1) or {"ok": True}, "ran"))
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "counted", "arguments": {}}}
        plain = server.process(json.dumps(message).encode())
        self.assertEqual(ran, [1])
        message["params"]["task"] = {"ttl": 1}
        augmented = server.process(json.dumps(message).encode())
        self.assertEqual(ran, [1, 1])                       # once more, not zero times and not twice
        self.assertEqual(augmented, plain)
        self.assertEqual(augmented["result"]["structuredContent"], {"ok": True})

    def test_the_task_field_changes_nothing_else_about_the_call(self):
        """An unknown tool, bad arguments and the like are still the errors they always were."""
        self.assert_error(self.server.request(
            "tools/call", {"name": "nope", "arguments": {}, "task": {"ttl": 1}}), -32602)
        self.assert_error(self.server.request(
            "tools/call", {"name": "list_templates", "arguments": "x", "task": {"ttl": 1}}), -32602)

    def test_a_plain_call_is_unaffected(self):
        self.assert_ok(self.server.call_tool("list_templates"))
        self.assert_ok(self.server.call_tool("get_template", {"name": "quest.md"}))


# --------------------------------------------------------------------------- the platform is checked first


class TestPlatformSupport(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-platform-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)

    def test_this_platform_is_supported(self):
        self.assertIsNone(M.fs_support_problem())

    def test_every_missing_capability_is_named(self):
        for flag in ("O_DIRECTORY", "O_NOFOLLOW", "O_NONBLOCK", "O_NOCTTY", "O_CLOEXEC"):
            with self.subTest(flag), mock.patch.object(os, flag):
                delattr(os, flag)
                self.assertIn(f"os.{flag}", M.fs_support_problem())
        for label, patched, function in (("open(dir_fd", "supports_dir_fd", os.open),
                                         ("stat(dir_fd", "supports_dir_fd", os.stat),
                                         ("mkdir(dir_fd", "supports_dir_fd", os.mkdir),
                                         ("unlink(dir_fd", "supports_dir_fd", os.unlink),
                                         ("rmdir(dir_fd", "supports_dir_fd", os.rmdir),
                                         ("stat(follow_symlinks", "supports_follow_symlinks", os.stat),
                                         ("scandir(", "supports_fd", os.scandir)):
            with self.subTest(label):
                with mock.patch.object(os, patched, set(getattr(os, patched)) - {function}):
                    self.assertIn(label, M.fs_support_problem())

    def test_the_server_refuses_to_start_before_it_touches_the_filesystem(self):
        with mock.patch.object(os, "supports_dir_fd", set()), \
                mock.patch.object(M, "open_root", side_effect=AssertionError("the filesystem was touched")):
            with self.assertRaises(M.StartupError) as caught:
                M.SeedServer(self.root)
        self.assertIn("unsupported platform", str(caught.exception))

    def test_the_helpers_refuse_too_instead_of_degrading(self):
        with mock.patch.object(os, "supports_fd", set()):
            with self.assertRaises(M.ToolError) as caught:
                M.open_root(self.root)
        self.assertIn("not available", str(caught.exception))

    def run_main(self, prelude: str, root: Path | str):
        return run_snippet(prelude + "\nsys.exit(M.main(['--root', sys.argv[1]]))\n", str(root), timeout=30)

    def test_main_exits_2_with_one_line_on_stderr_and_nothing_on_stdout(self):
        for prelude, needle in (("os.supports_dir_fd.discard(os.open)", "open(dir_fd"),
                                ("del os.O_NOFOLLOW", "os.O_NOFOLLOW"),
                                ("os.supports_fd.discard(os.scandir)", "scandir")):
            with self.subTest(prelude):
                completed = self.run_main(prelude, self.root)
                self.assertEqual(completed.returncode, 2, completed.stderr)
                self.assertEqual(completed.stdout, "")
                self.assertIn("seed_mcp: unsupported platform", completed.stderr)
                self.assertIn(needle, completed.stderr)
                self.assertEqual(len(completed.stderr.strip().splitlines()), 1, completed.stderr)

    def test_a_missing_root_is_the_same_clean_exit(self):
        completed = self.run_main("pass", self.root / "missing")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        self.assertEqual(completed.stdout, "")
        self.assertIn("--root", completed.stderr)
        completed = self.run_main("pass", REPO / "README.md")
        self.assertEqual(completed.returncode, 2)
        self.assertIn("not a directory", completed.stderr)


# --------------------------------------------------------------------------- SIGTERM and the scratch directory


class TestSigtermDeferral(unittest.TestCase):
    """The scratch directory is created and removed inside a section in which SIGTERM is only noted."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-defer-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.spool = Path(self.tmp) / "spool"
        self.spool.mkdir()
        saved = signal.getsignal(signal.SIGTERM)
        signal.signal(signal.SIGTERM, M._exit_on_signal)
        self.addCleanup(signal.signal, signal.SIGTERM, saved)
        patcher = mock.patch.dict(os.environ, {"TMPDIR": str(self.spool)})
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.assert_quiescent)
        self.addCleanup(setattr, M, "_terminating", None)

    def assert_quiescent(self):
        self.assertEqual((M._critical, M._pending), (0, None), "the deferral state leaked")

    def assert_spool_empty(self):
        self.assertEqual(sorted(p.name for p in self.spool.iterdir()), [], "the scratch directory leaked")

    def test_a_signal_while_the_directory_is_being_created_still_ends_with_it_removed(self):
        real = M.Scratch.make.__func__

        def make_then_signal(cls, *args):
            scratch = real(cls, *args)
            signal.raise_signal(signal.SIGTERM)          # the directory exists, nothing owns it yet
            return scratch

        with mock.patch.object(M.Scratch, "make", classmethod(make_then_signal)):
            with self.assertRaises(M.TerminationSignal) as caught:
                with M.private_scratch():
                    self.fail("the body ran although the signal had already arrived")
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assert_spool_empty()

    def test_a_signal_while_the_directory_is_being_removed_waits_for_the_removal(self):
        real = M._empty_directory

        def signal_then_empty(fd):
            signal.raise_signal(signal.SIGTERM)          # in the middle of cleanup
            return real(fd)

        with mock.patch.object(M, "_empty_directory", signal_then_empty):
            with self.assertRaises(M.TerminationSignal):
                with M.private_scratch() as scratch:
                    scratch.write(["file"], b"x")
        self.assert_spool_empty()

    def test_a_signal_in_the_middle_of_writing_a_file_ends_the_call_with_the_signal_and_closes_the_descriptor_once(self):
        """The regression behind a flaky SIGTERM test: the signal's exception surfaced inside os.fdopen, the
        cleanup closed the descriptor a second time, and the resulting EBADF was raised *instead of* the
        signal -- an ordinary error, which the server answered and went on serving."""
        directory = M.open_root(self.spool)
        self.addCleanup(os.close, directory)
        real = os.fdopen
        seen = []

        def fdopen_then_signal(fd, *args, **kwargs):
            seen.append(fd)
            handle = real(fd, *args, **kwargs)
            handle.close()                               # what happens to a half-built file object when the exception
            #                                              leaves C code: it is gone, and so is the descriptor it owned
            signal.raise_signal(signal.SIGTERM)          # ...and the signal's exception surfaces right here
            return handle

        with mock.patch.object(M.os, "fdopen", fdopen_then_signal):
            with self.assertRaises(M.TerminationSignal):        # not OSError: Bad file descriptor
                M.write_file_at(directory, "half-written", b"data")
        self.assertEqual(len(seen), 1)
        with self.assertRaises(OSError):                        # closed (once: a second close would have raised
            os.fstat(seen[0])                                   # in place of the signal, as asserted above)
        self.assertTrue((self.spool / "half-written").exists())

    def test_a_signal_in_the_body_unwinds_immediately_and_cleans_up(self):
        with self.assertRaises(M.TerminationSignal):
            with M.private_scratch() as scratch:
                scratch.write(["file"], b"x")
                signal.raise_signal(signal.SIGTERM)
                self.fail("the signal should have interrupted the body")
        self.assert_spool_empty()

    def test_a_signal_just_before_the_removal_section_begins_is_deferred_and_the_directory_still_removed(self):
        """It lands after the body has ended but before the removal's `_hold()` takes effect: nothing is held
        yet, so the handler raises right there. That must not skip the removal, and must not lose the signal."""
        real = M._hold
        for burst in (1, 2):                              # a second signal arrives while the first one is dealt with
            with self.subTest(signals=burst):
                calls = []

                def late_hold(received=None):
                    calls.append(received)
                    if 2 <= len(calls) <= 1 + burst:      # call 1 guards the creation; the ones after it, the removal
                        signal.raise_signal(signal.SIGTERM)
                    real(received)

                with mock.patch.object(M, "_hold", late_hold):
                    with self.assertRaises(M.TerminationSignal) as caught:       # delivered once the removal is done
                        with M.private_scratch() as scratch:
                            scratch.write(["file"], b"x")
                self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
                self.assertEqual(len(calls), 2 + burst)
                self.assert_spool_empty()
                self.assert_quiescent()

    def test_every_other_way_out_cleans_up_and_resets_the_state(self):
        with M.private_scratch() as scratch:
            self.assertTrue(scratch.path.is_dir())
        self.assert_spool_empty()
        with self.assertRaises(RuntimeError):
            with M.private_scratch():
                raise RuntimeError("body failed")
        self.assert_spool_empty()
        with self.assertRaises(M.ToolError):
            with M.private_scratch():
                raise M.ToolError("tool failed")
        self.assert_spool_empty()

    def test_sections_nest_and_the_signal_is_raised_by_the_outermost_one(self):
        M._hold()
        M._hold()
        M._exit_on_signal(signal.SIGTERM, None)         # noted, not raised
        M._release()                                    # the inner section ends: still protected
        with self.assertRaises(M.TerminationSignal):
            M._release()                                # the outer one ends: delivered
        self.assertEqual((M._critical, M._pending), (0, None))
        with self.assertRaises(M.TerminationSignal):
            M._exit_on_signal(signal.SIGTERM, None)     # outside any section it raises at once

    def test_an_unusable_temporary_directory_is_a_tool_error(self):
        with mock.patch.dict(os.environ, {"TMPDIR": str(Path(self.tmp) / "nowhere" / "at" / "all")}):
            with self.assertRaises(M.ToolError) as caught:
                with M.private_scratch():
                    self.fail("no directory could have been created")
            self.assertIn("TMPDIR", str(caught.exception))
            server = M.SeedServer(REPO)
            self.addCleanup(server.close)
            result = call(server, "validate_zone_files", files=MINIMAL_FILES, world_pack=MINIMAL_WORLD)
            self.assertTrue(result["isError"])
            self.assertIn("cannot create the private temporary directory", result["content"][0]["text"])

    def test_a_removal_that_fails_is_reported_on_stderr_and_does_not_hide_the_result(self):
        real = os.rmdir

        def refusing(path, *, dir_fd=None):
            if str(path).startswith("seed-mcp-"):         # the scratch directory's own entry, not its contents
                raise OSError(13, "Permission denied")
            return real(path, dir_fd=dir_fd)

        with mock.patch.object(os, "rmdir", refusing), mock.patch.object(sys, "stderr", io.StringIO()) as err:
            with M.private_scratch() as scratch:
                scratch.write(["file"], b"x")
                self.assertTrue(scratch.path.is_dir())
        self.assertIn("could not remove", err.getvalue())
        self.assertIn("Permission denied", err.getvalue())
        (left,) = list(self.spool.iterdir())                 # the empty directory stays, its contents do not
        self.assertEqual(list(left.iterdir()), [])


#: Starts the real server with one function wrapped so that a call stops there for good: the wrapper
#: announces itself by creating a file and then waits until a signal ends the process. argv: the scripts
#: directory, --root, the marker file, "module.function" (seed_mcp or runtime) and how many calls pass first.
HOLD_AT = """
import pathlib, sys, time
sys.dont_write_bytecode = True
sys.path.insert(0, sys.argv[1])
import seed_mcp as M
scope, name = sys.argv[4].split(".")
owner = M if scope == "seed_mcp" else M.runtime
real, passed = getattr(owner, name), [int(sys.argv[5])]
def hold(*args, **kwargs):
    if passed[0] > 0:
        passed[0] -= 1
        return real(*args, **kwargs)
    pathlib.Path(sys.argv[3]).write_text("reached")
    time.sleep(600)
setattr(owner, name, hold)
sys.exit(M.main(["--root", sys.argv[2]]))
"""


class TestSignalsMidCall(unittest.TestCase):
    """A real SIGTERM or SIGHUP, delivered while a call is held at a known point: the call cannot finish first."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-term2-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.spool = Path(self.tmp) / "spool"
        self.spool.mkdir()
        self.root = Path(self.tmp) / "root"
        self.root.mkdir()
        self.marker = Path(self.tmp) / "reached"

    def wait_for(self, predicate, what: str, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.002)
        self.fail(f"timed out waiting for {what}")

    def interrupt(self, target: str, passed: int, request: dict, scratch_has: str) -> None:
        """Hold `request` at `target` (after `passed` calls went through), send each signal in turn, check the outcome."""
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal.Signals(signum).name):
                self.marker.unlink(missing_ok=True)
                launch = [sys.executable, "-c", HOLD_AT, str(HERE), str(self.root), str(self.marker), target, str(passed)]
                server = Server(self.root, env={"TMPDIR": str(self.spool)}, launch=launch)
                self.addCleanup(server.close)
                server.send({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": request})
                self.wait_for(self.marker.exists, "the call to reach the point where it is held")
                self.assertTrue(any(self.spool.glob(scratch_has)), "the scratch directory had nothing in it yet")
                self.assertEqual(server.terminate(signum), 128 + signum)
                check_stdout(server.raw, server.outstanding, server.negotiated_at, server.version)
                self.assertEqual(len(server.raw), server.consumed, "a terminated call must not answer")
                self.assertEqual(sorted(p.name for p in self.spool.iterdir()), [], "the scratch directory was left behind")

    def test_a_signal_during_validation_exits_with_nothing_left_behind(self):
        self.interrupt("runtime.load_zone", 0,
                       {"name": "validate_zone_files", "arguments": {"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD}},
                       "seed-mcp-*/zones/zone/README.md")

    def test_a_signal_halfway_through_a_snapshot_cleans_up_as_well(self):
        zone_on_disk(self.root / "pack")
        # world-pack.yaml and README.md are copied, environment.yaml is the call that is held
        self.interrupt("seed_mcp.copy_file", 2, {"name": "audit_pack", "arguments": {"path": "pack"}},
                       "seed-mcp-*/pack/zones/zone-a/README.md")


# --------------------------------------------------------------------------- flag analysis through the transport


class TestFlagAnalysisOverTheTransport(ServerTestCase):
    """The pathological shapes, end to end: no -32603, bounded diagnostics, bounded time."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-flags-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def quest(self, rules: str, name: str = "q-x") -> str:
        return (f'---\nquest_id: "{name}"\ntitle: "T"\nzone_id: "zone-x"\nflag_rules:\n' + rules + "---\n\n# Q\n")

    def quests(self, rows: list[str], per_file: int = 100) -> dict:
        """The rules spread over quest files: one quest's frontmatter is capped at 64 KiB, a zone's flag graph is not."""
        names = ["q-x"] + [f"q-{n}" for n in range(1, len(rows) // per_file + 1)]       # the first replaces MINIMAL_FILES' quest
        return {f"quests/{names[i // per_file]}.md": self.quest("".join(rows[i:i + per_file]), names[i // per_file])
                for i in range(0, len(rows), per_file)}

    def validate(self, files: dict) -> dict:
        started = time.monotonic()
        response = self.server.request("tools/call", {"name": "validate_zone_files", "arguments": {
            "files": {**MINIMAL_FILES, **files}, "world_pack": MINIMAL_WORLD}})
        self.assertIn("result", response, f"leaked a protocol error: {response}")
        self.assertLess(time.monotonic() - started, 15.0)
        return response["result"]

    def chain(self, length: int, loop: bool = False) -> str:
        rows = [f"  c{i:04d}: {{requires_flags: [c{i + 1:04d}]}}\n" for i in range(length - 1)]
        rows.append(f"  c{length - 1:04d}: {{requires_flags: [c0000]}}\n" if loop else f"  c{length - 1:04d}: {{}}\n")
        return "".join(rows)

    def test_a_1100_flag_acyclic_chain_validates(self):
        result = self.validate({"quests/q-x.md": self.quest(self.chain(1100))})
        self.assert_ok(result)

    def test_the_largest_chain_the_flag_budget_allows_validates(self):
        result = self.validate(self.quests(self.chain(M.LIMITS.max_flags).splitlines(keepends=True), per_file=800))
        self.assert_ok(result)

    def test_a_loop_at_the_end_of_a_chain_is_reported_once_and_briefly(self):
        result = self.validate({"quests/q-x.md": self.quest(self.chain(1100, loop=True))})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        loops = [e for e in errors if "circular" in e]
        self.assertEqual(len(loops), 1, errors)
        self.assertLess(len(loops[0]), 400)

    def test_dense_exclusion_conflicts_are_capped_at_the_documented_limit(self):
        rows = ["  d000: {}\n"]
        for i in range(1, 300):
            excluded = ", ".join(f"d{j:03d}" for j in range(0, i - 1)[:40])
            rows.append(f"  d{i:03d}: {{requires_flags: [d{i - 1:03d}], excludes_flags: [{excluded}]}}\n")
        result = self.validate(self.quests(rows))
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertEqual(len(errors), M.MAX_ERRORS)
        self.assertIn("未列出", errors[-1])
        self.assertTrue(all(len(e) <= M.MAX_ERROR_ENTRY_CHARS + 1 for e in errors))
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_npc_expansion_is_refused_before_it_is_built(self):
        flags = [f"m{i:03d}" for i in range(100)]
        files = {}
        for i in range(40):
            files[f"npcs/npc-{i:02d}.md"] = (
                "```yaml\n" f"npc_id: npc-{i:02d}\nname: N{i:02d}\n"
                "appears_when: {requires_flags: [" + ", ".join(flags) + "]}\n"
                "persona:\n  speech_style: s\n  knowledge_scope:\n    knows: [a]\n    does_not_know: [b]\n"
                "  daily_routine:\n    morning: m\n```\n")
        every_npc = ", ".join(f"npc-{i:02d}" for i in range(40))
        rows = "".join(f"  {flag}: {{npc_present: [{every_npc}]}}\n" for flag in flags[:50])
        rows += "".join(f"  {flag}: {{}}\n" for flag in flags[50:])
        files["quests/q-x.md"] = self.quest(rows)
        result = self.validate(files)
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("dependency edges" in e for e in errors), errors)
        self.assertLessEqual(len(errors), 3)

    def test_a_file_of_blank_lines_is_scanned_in_linear_time(self):
        card = M.SeedServer(REPO).call_tool({"name": "scaffold_zone", "arguments": {"zone_id": "zone-x", "name": "n"}})
        npc_rel, npc_text = next((rel, text) for rel, text in card["structuredContent"]["files"].items()
                                 if rel.startswith("npcs/"))
        filler = "\n" * (M.MAX_FILE_BYTES - len(npc_text.encode("utf-8")) - 16)
        files = {npc_rel: npc_text + filler}
        started = time.monotonic()
        response = self.server.request("tools/call", {"name": "validate_zone_files", "arguments": {
            "files": {**MINIMAL_FILES, **files}, "world_pack": MINIMAL_WORLD}})
        took = time.monotonic() - started
        self.assertIn("result", response)
        self.assertLess(took, 10.0, f"{took:.1f}s for a file of blank lines")
        text_only = {npc_rel: "\n" * (M.MAX_FILE_BYTES - 1)}
        started = time.monotonic()
        response = self.server.request("tools/call", {"name": "validate_zone_files", "arguments": {
            "files": {**MINIMAL_FILES, **text_only}, "world_pack": MINIMAL_WORLD}})
        self.assertIn("result", response)
        self.assertLess(time.monotonic() - started, 10.0)
        self.assertTrue(any("exactly one" in e for e in response["result"]["structuredContent"]["errors"]))


# --------------------------------------------------------------------------- containment across the whole path


def move_out_on_open(case: unittest.TestCase, resolver, victim: Path, away: Path, when) -> tuple[list, object]:
    """Patches that move `victim` to `away` at the moment `when(name_or_path)` first holds during a walk.

    With the kernel resolver the hook sees the complete relative path; with the descent it sees the single
    name being opened below an already open directory. Returns (patches to enter, list that records the move).
    """
    moved: list[bool] = []

    def relocate():
        if not moved:
            os.rename(victim, away)
            moved.append(True)

    if resolver is not None:
        def hooked(dir_fd, path, flags):
            if when(path):
                relocate()
            return resolver(dir_fd, path, flags)

        return [mock.patch.object(M, "_OPENAT2", hooked)], moved

    class Hook(RecordingOs):
        def open(self, path, flags, mode=0o777, *, dir_fd=None):
            if dir_fd is not None and when(path):
                relocate()
            return self._real.open(path, flags, mode, dir_fd=dir_fd)

    return [mock.patch.object(M, "_OPENAT2", None), mock.patch.object(M, "os", Hook(os, []))], moved


class TestContainmentAcrossThePath(unittest.TestCase):
    """An opened directory can be moved out of the tree; nothing read through it may be trusted.

    A descriptor stays valid across a rename, so "each component was opened relative to the previous one"
    does not say the result is below the root. Every open therefore resolves the complete relative path from
    the root descriptor: with openat2 where the kernel has it, otherwise by a descent that is checked from
    below afterwards. Each scenario runs with both.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-moved-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = Path(self.tmp)
        self.root = self.base / "pack"
        shutil.copytree(EXAMPLE, self.root)
        self.away = self.base / "elsewhere"
        self.away.mkdir()

    def fresh(self):
        """A pristine copy of the example pack at `root`, and an empty directory to move things to."""
        shutil.rmtree(self.root, True)
        shutil.rmtree(self.away, True)
        shutil.copytree(EXAMPLE, self.root)
        self.away.mkdir()

    def enter(self, patches):
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)

    def test_the_premise_a_stale_descriptor_still_opens_children_of_a_moved_directory(self):
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        zones = os.open("zones", M._DIR_FLAGS, dir_fd=root_fd)
        self.addCleanup(os.close, zones)
        os.rename(self.root / "zones", self.away / "zones")
        child = os.open("zone-001", M._DIR_FLAGS, dir_fd=zones)                # still works: the hole
        os.close(child)
        for label, resolver in resolvers():
            with self.subTest(label), mock.patch.object(M, "_OPENAT2", resolver):
                with self.assertRaises(M.ToolError):                           # a fresh resolution from the root does not
                    M.open_below(root_fd, ["zones", "zone-001"], "zone")

    def test_a_zone_directory_moved_out_while_it_is_read_is_refused(self):
        for label, resolver in resolvers():
            with self.subTest(label):
                self.fresh()
                server = M.SeedServer(self.root)
                patches, moved = move_out_on_open(
                    self, resolver, self.root / "zones", self.away / "zones",
                    lambda name: name.endswith("environment.yaml"))
                spy = mock.Mock(side_effect=AssertionError("something that had left the tree was validated"))
                with mock.patch.object(M.runtime, "load_zone", spy):
                    for patch in patches:
                        patch.start()
                    try:
                        result = server.call_tool({"name": "validate_zone", "arguments": {"path": EXAMPLE_ZONE}})
                    finally:
                        for patch in reversed(patches):
                            patch.stop()
                server.close()
                self.assertEqual(moved, [True])
                self.assertTrue(result["isError"], result)
                text = result["content"][0]["text"]
                self.assertTrue("not found" in text or "moved" in text, text)
                spy.assert_not_called()

    def test_files_added_to_a_moved_directory_are_never_read(self):
        """The case: the directory was opened, moved out, and then given content of someone's choosing."""
        for label, resolver in resolvers():
            with self.subTest(label):
                self.fresh()
                planted = self.away / "zones" / "zone-001" / "npcs" / "planted.md"
                real_rename = os.rename

                def move_and_plant(src, dst):
                    real_rename(src, dst)
                    planted.write_text("```yaml\nnpc_id: planted\nname: Planted\n```\n", encoding="utf-8")

                server = M.SeedServer(self.root)
                patches, moved = move_out_on_open(
                    self, resolver, self.root / "zones", self.away / "zones",
                    lambda name: name.endswith("npcs"))
                with mock.patch.object(os, "rename", move_and_plant):
                    for patch in patches:
                        patch.start()
                    try:
                        result = server.call_tool({"name": "validate_zone", "arguments": {"path": EXAMPLE_ZONE}})
                    finally:
                        for patch in reversed(patches):
                            patch.stop()
                server.close()
                self.assertEqual(moved, [True])
                self.assertTrue(planted.is_file())
                self.assertTrue(result["isError"], result)
                self.assertNotIn("planted", json.dumps(result))

    def test_an_intermediate_directory_moved_out_during_the_audit_walk_is_refused(self):
        for label, resolver in resolvers():
            with self.subTest(label):
                self.fresh()
                deep = self.root / "a" / "b" / "c"
                deep.mkdir(parents=True)
                (deep / "leaf.txt").write_text("x", encoding="utf-8")
                server = M.SeedServer(self.root)
                patches, moved = move_out_on_open(
                    self, resolver, self.root / "a", self.away / "a",
                    lambda name: name == "a/b/c" or name == "c")
                for patch in patches:
                    patch.start()
                try:
                    result = server.call_tool({"name": "audit_pack", "arguments": {"path": "."}})
                finally:
                    for patch in reversed(patches):
                        patch.stop()
                server.close()
                self.assertEqual(moved, [True])
                self.assertTrue(result["isError"], result)
                self.assertEqual(result["structuredContent"]["exit_status"], 2)

    def test_a_manifest_directory_moved_out_before_the_manifest_is_read_is_refused(self):
        """world-pack.yaml is read last, from the directory the search found it in: by its complete path too."""
        for label, resolver in resolvers():
            with self.subTest(label):
                self.fresh()
                shutil.copytree(EXAMPLE, self.root / "sub")
                server = M.SeedServer(self.root)
                patches, moved = move_out_on_open(
                    self, resolver, self.root / "sub", self.away / "sub",
                    lambda name: name.endswith("world-pack.yaml"))
                for patch in patches:
                    patch.start()
                try:
                    result = server.call_tool({"name": "validate_zone",
                                               "arguments": {"path": f"sub/{EXAMPLE_ZONE}"}})
                finally:
                    for patch in reversed(patches):
                        patch.stop()
                server.close()
                self.assertEqual(moved, [True])
                self.assertTrue(result["isError"], result)
                self.assertFalse(result["structuredContent"]["ok"])                      # not a clean pass
                text = result["content"][0]["text"]
                self.assertTrue("not found" in text or "moved" in text, text)

    def test_verify_ancestry_follows_the_chain_back_to_the_root(self):
        (self.root / "x" / "y").mkdir(parents=True)
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        chain, fds = [], []
        current = os.dup(root_fd)
        fds.append(current)
        info = os.fstat(current)
        chain.append((info.st_dev, info.st_ino))
        for name in ("x", "y"):
            current, info = M.open_dir_below(current, name, "t")
            fds.append(current)
            chain.append((info.st_dev, info.st_ino))
        self.addCleanup(lambda: [os.close(fd) for fd in fds])
        M.verify_ancestry(current, chain, "x/y")                              # intact: fine
        os.rename(self.root / "x", self.away / "x")
        with self.assertRaises(M.ToolError) as caught:
            M.verify_ancestry(current, chain, "x/y")
        self.assertIn("moved or replaced", str(caught.exception))
        os.rename(self.away / "x", self.root / "x")
        M.verify_ancestry(current, chain, "x/y")                              # back where it was: fine again
        os.rename(self.root / "x" / "y", self.root / "y")                     # one level up the tree: still below
        with self.assertRaises(M.ToolError):                                  # ...but not along the chain it was opened by
            M.verify_ancestry(current, chain, "x/y")

    def test_what_cannot_be_shown_to_lie_below_the_root_is_refused(self):
        (self.root / "x").mkdir()
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        x_fd, info = M.open_dir_below(root_fd, "x", "x")
        self.addCleanup(os.close, x_fd)
        chain = [(os.fstat(root_fd).st_dev, os.fstat(root_fd).st_ino), (info.st_dev, info.st_ino)]
        real_open = os.open

        def refusing(path, flags, mode=0o777, *, dir_fd=None):
            if path == "..":
                raise OSError(13, "Permission denied")
            return real_open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.object(M.os, "open", refusing):
            with self.assertRaises(M.ToolError) as caught:
                M.verify_ancestry(x_fd, chain, "x")
        self.assertIn("cannot be shown to lie below the pack root", str(caught.exception))
        with self.assertRaises(M.ToolError):                                  # the chain's last entry must be the directory
            M.verify_ancestry(root_fd, chain, "x")

    def test_the_descent_checks_after_the_final_open_not_only_before_it(self):
        (self.root / "p" / "q").mkdir(parents=True)
        (self.root / "p" / "q" / "f.txt").write_text("data", encoding="utf-8")
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        patches, moved = move_out_on_open(self, None, self.root / "p", self.away / "p", lambda name: name == "f.txt")
        self.enter(patches)
        with self.assertRaises(M.ToolError) as caught:
            M.read_below(root_fd, ["p", "q", "f.txt"], "p/q/f.txt")
        self.assertEqual(moved, [True])
        self.assertIn("no longer lies below the pack root", str(caught.exception))

    def test_the_descent_checks_before_the_final_open_too(self):
        """A file of a directory that has already left the tree is not even opened."""
        (self.root / "p" / "q").mkdir(parents=True)
        (self.root / "p" / "q" / "f.txt").write_text("data", encoding="utf-8")
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        opened, moved = [], []
        root, away = self.root, self.away

        class Hook(RecordingOs):
            def open(self, path, flags, mode=0o777, *, dir_fd=None):
                opened.append(path)
                if path == "q" and dir_fd is not None and not moved:       # as the last directory is opened, `p` leaves the tree
                    os.rename(root / "p", away / "p")
                    moved.append(True)
                return self._real.open(path, flags, mode, dir_fd=dir_fd)

        with mock.patch.object(M, "_OPENAT2", None), mock.patch.object(M, "os", Hook(os, [])):
            with self.assertRaises(M.ToolError) as caught:
                M.read_below(root_fd, ["p", "q", "f.txt"], "p/q/f.txt")
        self.assertEqual(moved, [True])
        self.assertIn("no longer lies below the pack root", str(caught.exception))
        self.assertNotIn("f.txt", opened, "the file was opened although its directory had left the tree")

    @unittest.skipIf(M._OPENAT2 is None, "the kernel (or its sandbox) does not offer openat2")
    def test_openat2_refuses_what_leaves_the_root_or_follows_a_symlink(self):
        os.symlink(self.away, self.root / "escape")
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        for path, errnos in (("../elsewhere", {errno.EXDEV}), ("escape", {errno.ENOTDIR, errno.ELOOP}),
                             ("escape/x", {errno.ELOOP}), ("zones/zone-001/../../..", {errno.EXDEV})):
            with self.subTest(path):
                with self.assertRaises(OSError) as caught:
                    M._OPENAT2(root_fd, path, M._DIR_FLAGS)
                self.assertIn(caught.exception.errno, errnos)
        fd = M._OPENAT2(root_fd, "zones/zone-001", M._DIR_FLAGS)
        os.close(fd)

    @unittest.skipIf(M._OPENAT2 is None, "the kernel (or its sandbox) does not offer openat2")
    def test_the_kernel_resolver_is_what_is_used_when_it_is_there(self):
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        calls = []

        def spying(dir_fd, path, flags, real=M._OPENAT2):
            calls.append(path)
            return real(dir_fd, path, flags)

        with mock.patch.object(M, "_OPENAT2", spying):
            os.close(M.open_below(root_fd, ["zones", "zone-001"], "zone"))
            M.read_below(root_fd, ["zones", "zone-001", "environment.yaml"], "env")
        self.assertEqual(calls, ["zones/zone-001", "zones/zone-001/environment.yaml"])

    def test_without_openat2_every_platform_still_fails_closed(self):
        os.symlink(self.away, self.root / "escape")
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        with mock.patch.object(M, "_OPENAT2", None):
            for path in (["escape"], ["escape", "x"], ["zones", "nope"], ["world-pack.yaml", "x"]):
                with self.subTest(path), self.assertRaises(M.ToolError):
                    M.open_below(root_fd, path, "t")
            os.close(M.open_below(root_fd, ["zones"], "zones"))
            self.assertIn(b"magic_system", M.read_below(root_fd, ["world-pack.yaml"], "world-pack.yaml"))

    def test_both_resolvers_say_the_same_thing_about_the_same_problem(self):
        os.symlink(self.away, self.root / "escape")
        (self.root / "afile").write_text("x", encoding="utf-8")
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        for parts, needle in ((["escape"], "symlinks are refused"), (["escape", "x"], "symlinks are refused"),
                              (["nope"], "not found"), (["afile", "x"], "not a directory"),
                              (["zones", "nope", "deeper"], "not found")):
            messages = []
            for _, resolver in resolvers():
                with mock.patch.object(M, "_OPENAT2", resolver):
                    with self.assertRaises(M.ToolError) as caught:
                        M.open_below(root_fd, parts, "label")
                    messages.append(str(caught.exception))
            for message in messages:
                self.assertIn(needle, message, (parts, messages))
            self.assertEqual(len(set(messages)), 1, (parts, messages))

    def test_both_resolvers_serve_a_normal_request_identically(self):
        results = []
        for _, resolver in resolvers():
            with mock.patch.object(M, "_OPENAT2", resolver):
                server = local_server(self, self.root)
                results.append((call(server, "validate_zone", path=EXAMPLE_ZONE),
                                call(server, "audit_pack", path=".")))
        for other in results[1:]:
            self.assertEqual(other, results[0])
        self.assertTrue(results[0][0]["structuredContent"]["ok"])


# --------------------------------------------------------------------------- writes are anchored to the scratch descriptor


class TestScratchWritesAreAnchored(unittest.TestCase):
    """Renaming the scratch directory (or an ancestor) mid-call cannot redirect a write, and cleanup
    still removes the original."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-anchor-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = Path(self.tmp)
        self.spool = self.base / "spool"
        self.spool.mkdir()
        self.escape = self.base / "escape"                  # where a hostile rename would like the writes to land
        self.escape.mkdir()
        self.root = self.base / "pack"
        self.root.mkdir()
        zone_on_disk(self.root)
        self.server = local_server(self, self.root)
        patcher = mock.patch.dict(os.environ, {"TMPDIR": str(self.spool)})
        patcher.start()
        self.addCleanup(patcher.stop)

    def scratch_name(self) -> str:
        (name,) = [p.name for p in self.spool.iterdir() if p.name.startswith("seed-mcp-")]
        return name

    def hostile(self, after_writes: int, attack):
        """Patch the file writer so `attack()` runs once, right after `after_writes` files have been written."""
        real = M.write_file_at
        state = {"writes": 0, "attacked": False}

        def writer(parent_fd, name, data):
            real(parent_fd, name, data)
            state["writes"] += 1
            if state["writes"] == after_writes and not state["attacked"]:
                state["attacked"] = True
                attack()

        return mock.patch.object(M, "write_file_at", writer), state

    def files_below(self, directory: Path) -> list[str]:
        return sorted(p.relative_to(directory).as_posix() for p in directory.rglob("*"))

    FILES = {"README.md": MINIMAL_FILES["README.md"], "environment.yaml": MINIMAL_FILES["environment.yaml"],
             "quests/q-x.md": MINIMAL_FILES["quests/q-x.md"]}

    def test_the_scratch_directory_renamed_and_replaced_by_a_symlink_mid_write(self):
        moved = self.base / "moved-away"

        def attack():
            name = self.scratch_name()
            os.rename(self.spool / name, moved)
            os.symlink(self.escape, self.spool / name)               # the old name now leads somewhere else

        patch, state = self.hostile(2, attack)
        with patch:
            result = call(self.server, "validate_zone_files", files=self.FILES, world_pack=MINIMAL_WORLD)
        self.assertTrue(state["attacked"])
        self.assertTrue(result["isError"], result)
        self.assertEqual(result["content"][0]["text"], M.MOVED_SCRATCH)
        self.assertEqual(self.files_below(self.escape), [], "a write was redirected")
        # cleanup went through the descriptor: the original (now somewhere else) is gone, not left behind
        if os.path.isdir("/proc/self/fd"):
            self.assertFalse(moved.exists(), self.files_below(moved) if moved.exists() else "")
        else:
            self.assertEqual(self.files_below(moved), [])
        (left,) = list(self.spool.iterdir())                        # only the attacker's own symlink remains
        self.assertTrue(left.is_symlink())

    def test_an_ancestor_of_the_scratch_directory_renamed_mid_write(self):
        nested = self.base / "outer" / "inner" / "spool"
        nested.mkdir(parents=True)
        decoy = self.escape / "inner" / "spool"
        decoy.mkdir(parents=True)

        def attack():
            (name,) = [p.name for p in nested.iterdir()]
            (decoy / name).mkdir()                                  # the same name, ready to catch a path-based write
            os.rename(self.base / "outer", self.base / "outer.orig")
            os.symlink(self.escape, self.base / "outer")

        patch, state = self.hostile(2, attack)
        with mock.patch.dict(os.environ, {"TMPDIR": str(nested)}), patch:
            result = call(self.server, "validate_zone_files", files=self.FILES, world_pack=MINIMAL_WORLD)
        self.assertTrue(state["attacked"])
        self.assertTrue(result["isError"], result)
        self.assertEqual(result["content"][0]["text"], M.MOVED_SCRATCH)
        (decoy_dir,) = list(decoy.iterdir())
        self.assertEqual(self.files_below(decoy_dir), [], "a write followed the renamed ancestor")
        # the pinned parent still names the original directory, so the original is removed where it now is
        self.assertEqual(list((self.base / "outer.orig" / "inner" / "spool").iterdir()), [])

    def test_the_snapshot_of_validate_zone_is_anchored_too(self):
        moved = self.base / "moved-snap"

        def attack():
            name = self.scratch_name()
            os.rename(self.spool / name, moved)
            os.symlink(self.escape, self.spool / name)

        zone = zone_on_disk(self.root, "zones/zone-b")
        real = M.make_dir_at
        state = {"n": 0}

        def maker(parent_fd, name):
            fd = real(parent_fd, name)
            state["n"] += 1
            if state["n"] == 2:                                       # `zone`, then its first inner directory
                attack()
            return fd

        with mock.patch.object(M, "make_dir_at", maker):
            result = call(self.server, "validate_zone", path=zone)
        self.assertGreaterEqual(state["n"], 2)
        self.assertTrue(result["isError"], result)
        self.assertEqual(self.files_below(self.escape), [])
        if os.path.isdir("/proc/self/fd"):
            self.assertFalse(moved.exists())

    def test_the_audit_snapshot_is_anchored_too(self):
        moved = self.base / "moved-audit"
        state = {"n": 0}
        real = M.write_file_at

        def writer(parent_fd, name, data):
            real(parent_fd, name, data)
            state["n"] += 1
            if state["n"] == 3:
                scratch = self.scratch_name()
                os.rename(self.spool / scratch, moved)
                os.symlink(self.escape, self.spool / scratch)

        with mock.patch.object(M, "write_file_at", writer):
            result = call(self.server, "audit_pack", path=".")
        self.assertTrue(result["isError"], result)
        self.assertEqual(self.files_below(self.escape), [])
        self.assertIn("moved or replaced", result["content"][0]["text"])
        if os.path.isdir("/proc/self/fd"):
            self.assertFalse(moved.exists())

    def test_without_an_attack_nothing_changes_and_nothing_is_left(self):
        result = call(self.server, "validate_zone_files", files=self.FILES, world_pack=MINIMAL_WORLD)
        self.assertTrue(result["structuredContent"]["ok"], result)
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_every_creation_is_relative_to_a_descriptor_and_exclusive(self):
        made, created = [], []

        class Recording(RecordingOs):
            def mkdir(self, path, mode=0o777, *, dir_fd=None):
                made.append((path, dir_fd))
                return self._real.mkdir(path, mode, dir_fd=dir_fd)

            def open(self, path, flags, mode=0o777, *, dir_fd=None):
                if flags & self._real.O_CREAT:
                    created.append((path, flags, dir_fd))
                return self._real.open(path, flags, mode, dir_fd=dir_fd)

        zone = zone_on_disk(self.root, "zones/zone-c")
        with mock.patch.object(M, "os", Recording(os, [])):
            call(self.server, "validate_zone_files", files=self.FILES, world_pack=MINIMAL_WORLD)
            call(self.server, "validate_zone", path=zone)
            call(self.server, "audit_pack", path=".")
        self.assertGreater(len(made), 5)
        self.assertGreater(len(created), 10)
        for path, dir_fd in made:
            self.assertIsNotNone(dir_fd, path)                       # mkdirat, never mkdir(path)
            self.assertNotIn("/", path)                              # one component at a time
        for path, flags, dir_fd in created:
            self.assertIsNotNone(dir_fd, path)
            self.assertNotIn("/", path)
            for flag in (os.O_EXCL, os.O_NOFOLLOW, os.O_CREAT):
                self.assertTrue(flags & flag, (path, flags))

    def test_creation_never_reuses_a_name_and_never_follows_a_symlink(self):
        fd = M.open_root(self.escape)
        self.addCleanup(os.close, fd)
        (self.base / "victim").write_text("untouched", encoding="utf-8")
        os.symlink(self.base / "victim", self.escape / "link")
        os.symlink(self.base, self.escape / "dirlink")
        M.write_file_at(fd, "new", b"1")
        for name in ("new", "link", "dirlink"):
            with self.subTest(name), self.assertRaises(M.ToolError):
                M.write_file_at(fd, name, b"overwritten")
        os.close(M.make_dir_at(fd, "sub"))
        for name in ("sub", "new", "link", "dirlink"):
            with self.subTest(dir=name), self.assertRaises(M.ToolError):
                M.make_dir_at(fd, name)
        self.assertEqual((self.base / "victim").read_text(encoding="utf-8"), "untouched")
        self.assertEqual((self.escape / "new").read_bytes(), b"1")
        self.assertEqual(stat.S_IMODE((self.escape / "new").stat().st_mode) & 0o077, 0)     # private files
        self.assertEqual(stat.S_IMODE((self.escape / "sub").stat().st_mode) & 0o077, 0)     # private directories

    def test_a_write_goes_out_through_the_descriptor_it_created(self):
        fd = M.open_root(self.escape)
        self.addCleanup(os.close, fd)
        opened = []
        real = os.fdopen

        def spying(descriptor, *args, **kwargs):
            opened.append((descriptor, args))
            return real(descriptor, *args, **kwargs)

        with mock.patch.object(M.os, "fdopen", spying):
            M.write_file_at(fd, "via-fdopen", "bytes".encode())
        self.assertEqual(len(opened), 1)
        self.assertEqual(opened[0][1], ("wb",))
        self.assertEqual((self.escape / "via-fdopen").read_bytes(), b"bytes")

    def test_the_scratch_directory_is_pinned_when_it_is_made(self):
        scratch = M.create_scratch()
        try:
            self.assertEqual(os.fstat(scratch.fd).st_ino, scratch.path.stat().st_ino)
            self.assertEqual(stat.S_IMODE(scratch.path.stat().st_mode), 0o700)
            scratch.verify()
            os.rename(scratch.path, self.base / "renamed")
            with self.assertRaises(M.ToolError):
                scratch.verify()
            os.rename(self.base / "renamed", scratch.path)
            scratch.verify()
        finally:
            scratch.remove()
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_a_scratch_directory_that_was_deleted_by_someone_else_is_not_an_error_to_clean_up(self):
        scratch = M.create_scratch()
        scratch.write(["a", "b.txt"], b"x")
        shutil.rmtree(scratch.path)
        with mock.patch.object(sys, "stderr", io.StringIO()) as err:
            scratch.remove()
        self.assertEqual(err.getvalue(), "")

    def test_removing_twice_never_closes_a_descriptor_that_belongs_to_something_else(self):
        scratch = M.create_scratch()
        scratch.remove()
        bystander = os.open(self.base, os.O_RDONLY)          # most likely reuses a number the scratch directory gave up
        self.addCleanup(os.close, bystander)
        scratch.remove()
        os.fstat(bystander)                                   # still open
        self.assertEqual(list(self.spool.iterdir()), [])

    def test_cleanup_removes_symlinks_without_following_them(self):
        victim = self.base / "victim-dir"
        victim.mkdir()
        (victim / "keep.txt").write_text("keep", encoding="utf-8")
        scratch = M.create_scratch()
        scratch.write(["sub", "f.txt"], b"x")
        os.symlink(victim, scratch.path / "sub" / "evil")
        os.symlink(victim, scratch.path / "evil2")
        scratch.remove()
        self.assertEqual(list(self.spool.iterdir()), [])
        self.assertEqual((victim / "keep.txt").read_text(encoding="utf-8"), "keep")


class TestTempParentTrust(unittest.TestCase):
    """The scratch directory's parent has to be one nobody else can rename entries in."""

    @staticmethod
    def info(mode: int, uid: int | None = None, gid: int | None = None):
        return types.SimpleNamespace(st_mode=mode, st_uid=os.geteuid() if uid is None else uid,
                                     st_gid=os.getegid() if gid is None else gid)

    def test_trusted_parents(self):
        for mode in (stat.S_IFDIR | 0o700, stat.S_IFDIR | 0o755, stat.S_IFDIR | 0o1777,
                     stat.S_IFDIR | 0o775):                              # group-writable, but the server's own group
            with self.subTest(oct(mode)):
                self.assertIsNone(M.trust_problem(self.info(mode)))
        self.assertIsNone(M.trust_problem(self.info(stat.S_IFDIR | 0o1777, uid=0, gid=0)))      # /tmp

    def test_untrusted_parents(self):
        other = os.getegid() + 1
        for label, info, needle in (
                ("world-writable, not sticky", self.info(stat.S_IFDIR | 0o777), "not sticky"),
                ("group-writable by another group", self.info(stat.S_IFDIR | 0o775, gid=other), "not sticky"),
                ("owned by someone else", self.info(stat.S_IFDIR | 0o755, uid=os.geteuid() + 1), "owned by another user"),
                ("not a directory", self.info(stat.S_IFREG | 0o644), "not a directory")):
            with self.subTest(label):
                self.assertIn(needle, M.trust_problem(info))

    def test_the_candidates_are_explicit(self):
        with mock.patch.dict(os.environ, {"TMPDIR": "/some/where"}):
            self.assertEqual(M.temp_parent_candidates(), ["/some/where"])          # nothing is tried behind it
        with mock.patch.dict(os.environ, {"TMPDIR": ""}):
            self.assertEqual(M.temp_parent_candidates(), list(M.TEMP_PARENT_DEFAULTS))   # empty means unset
        with mock.patch.dict(os.environ):
            os.environ.pop("TMPDIR", None)
            self.assertEqual(M.temp_parent_candidates(), list(M.TEMP_PARENT_DEFAULTS))
        self.assertNotIn(os.getcwd(), M.TEMP_PARENT_DEFAULTS)
        self.assertNotIn(".", M.TEMP_PARENT_DEFAULTS)

    def test_a_symlinked_tmpdir_is_resolved_once_and_pinned(self):
        tmp = Path(tempfile.mkdtemp(prefix="seed-mcp-linkparent-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        real = tmp / "real"
        real.mkdir()
        os.symlink(real, tmp / "link")
        with mock.patch.dict(os.environ, {"TMPDIR": str(tmp / "link")}):
            scratch = M.create_scratch()
        try:
            self.assertEqual(len(list(real.iterdir())), 1)
            scratch.write(["f"], b"x")
            os.unlink(tmp / "link")                                            # re-pointing the name changes nothing
            os.symlink(tmp, tmp / "link")
            scratch.write(["g"], b"y")
        finally:
            scratch.remove()
        self.assertEqual(list(real.iterdir()), [])


class TestTempDirSelection(unittest.TestCase):
    """What happens with an unusable TMPDIR, observed on a real server process (not by patching tempfile)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-select-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = Path(self.tmp)
        self.root = self.base / "root"
        self.root.mkdir()

    def run_with(self, tmpdir, action) -> tuple[dict, Server]:
        server = Server(self.root, env={"TMPDIR": tmpdir})
        self.addCleanup(server.close)
        result = action(server)
        self.assertEqual(server.request("ping")["result"], {})                 # the server is still serving
        return result, server

    def validate(self, server: Server) -> dict:
        return server.call_tool("validate_zone_files", {"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})

    def scratch_dirs_in(self, directory) -> set[str]:
        return {p.name for p in Path(directory).iterdir() if re.fullmatch(r"seed-mcp-[0-9a-f]{16}", p.name)}

    def test_an_unusable_tmpdir_is_a_tool_error_and_never_falls_back_to_somewhere_else(self):
        repo_before = self.scratch_dirs_in(REPO)
        tmp_before = self.scratch_dirs_in("/tmp")
        bad = str(self.base / "does" / "not" / "exist")
        result, server = self.run_with(bad, self.validate)
        self.assertTrue(result["isError"], result)
        text = result["content"][0]["text"]
        self.assertIn("cannot create the private temporary directory", text)
        self.assertIn("TMPDIR", text)
        self.assertIn(bad, text)
        self.assertEqual(self.scratch_dirs_in(REPO), repo_before)               # not the working directory (the server's cwd)
        self.assertEqual(self.scratch_dirs_in("/tmp") - tmp_before, set())      # and not /tmp behind the operator's back
        self.assertEqual(server.proc.poll(), None)

    def test_every_tool_that_writes_reports_it_the_same_way(self):
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        zone_on_disk(self.root)
        bad = str(self.base / "nope")

        def all_three(server):
            return [self.validate(server),
                    server.call_tool("validate_zone", {"path": "zones/zone-a"}),
                    server.call_tool("audit_pack", {"path": "."})]

        results, _ = self.run_with(bad, all_three)
        for result in results:
            self.assertTrue(result["isError"])
            self.assertIn("TMPDIR", result["content"][0]["text"])
        self.assertEqual(results[2]["structuredContent"]["exit_status"], 2)

    def test_a_relative_tmpdir_is_refused(self):
        result, _ = self.run_with("relative/dir", self.validate)
        self.assertTrue(result["isError"])
        self.assertIn("absolute", result["content"][0]["text"])

    def test_a_tmpdir_that_is_a_file_is_refused(self):
        file = self.base / "afile"
        file.write_text("x", encoding="utf-8")
        result, _ = self.run_with(str(file), self.validate)
        self.assertTrue(result["isError"])
        self.assertIn("cannot be opened", result["content"][0]["text"])

    def test_a_world_writable_tmpdir_without_the_sticky_bit_is_refused(self):
        shared = self.base / "shared"
        shared.mkdir()
        os.chmod(shared, 0o777)
        result, _ = self.run_with(str(shared), self.validate)
        self.assertTrue(result["isError"])
        self.assertIn("writable by other users", result["content"][0]["text"])
        self.assertEqual(list(shared.iterdir()), [])

    def test_a_sticky_world_writable_tmpdir_is_fine(self):
        shared = self.base / "sticky"
        shared.mkdir()
        os.chmod(shared, 0o1777)
        result, _ = self.run_with(str(shared), self.validate)
        self.assertTrue(result["structuredContent"]["ok"], result)
        self.assertEqual(list(shared.iterdir()), [])

    @unittest.skipIf(os.geteuid() == 0, "root can write anywhere")
    def test_a_tmpdir_the_server_cannot_write_to_is_refused(self):
        locked = self.base / "locked"
        locked.mkdir()
        os.chmod(locked, 0o500)
        self.addCleanup(os.chmod, locked, 0o700)
        result, _ = self.run_with(str(locked), self.validate)
        self.assertTrue(result["isError"])
        self.assertIn("Permission denied", result["content"][0]["text"])

    def test_without_tmpdir_the_system_default_is_used_and_cleaned_up(self):
        before = self.scratch_dirs_in("/tmp") if Path("/tmp").is_dir() else set()
        for value in (None, ""):
            server = Server(self.root, env={"TMPDIR": value})
            self.addCleanup(server.close)
            result = self.validate(server)
            self.assertTrue(result["structuredContent"]["ok"], (value, result))
        self.assertEqual(self.scratch_dirs_in("/tmp") - before, set())

    def test_the_documented_candidates_are_the_ones_in_the_code(self):
        self.assertEqual(M.TEMP_PARENT_DEFAULTS, ("/tmp", "/var/tmp", "/usr/tmp"))


# --------------------------------------------------------------------------- case-insensitive lookups


class FoldingOs(RecordingOs):
    """Stands in for `os` inside seed_mcp only: a name looked up below a directory descriptor matches an
    entry whose name differs only in case, the way it does on APFS and NTFS. (This machine's filesystem
    is case-sensitive, so the behaviour is injected; creating files and listing are left exactly as they are.)"""

    def __init__(self, real):
        super().__init__(real, [])

    def fold(self, dir_fd, name):
        if dir_fd is None or "/" in name or name in (".", ".."):
            return name
        names = self._real.listdir(dir_fd)
        if name in names:
            return name
        return next((n for n in names if n.casefold() == name.casefold()), name)

    def stat(self, path, *, dir_fd=None, follow_symlinks=True):
        return self._real.stat(self.fold(dir_fd, path), dir_fd=dir_fd, follow_symlinks=follow_symlinks)

    def open(self, path, flags, mode=0o777, *, dir_fd=None):
        if not flags & self._real.O_CREAT:
            path = self.fold(dir_fd, path)
        return self._real.open(path, flags, mode, dir_fd=dir_fd)


def folding_resolver(real):
    """The kernel resolver as a case-folding filesystem would resolve a path: component by component."""
    def resolve(dir_fd, path, flags):
        actual, current, held = [], dir_fd, []
        try:
            for part in path.split("/"):
                names = os.listdir(current)
                name = part if part in names else next((n for n in names if n.casefold() == part.casefold()), part)
                actual.append(name)
                try:
                    current = os.open(name, os.O_RDONLY | os.O_DIRECTORY, dir_fd=current)
                except OSError:
                    break
                held.append(current)
        finally:
            for fd in held:
                os.close(fd)
        return real(dir_fd, "/".join(actual), flags)

    return resolve


class TestCaseInsensitiveParity(unittest.TestCase):
    """What the snapshot holds must be what the runtime would find, on a filesystem that folds case.

    Differential: the same content once under the exact names the runtime uses (read directly by the
    runtime, which is what a case-insensitive filesystem makes of the variant spelling) and once under
    variant spellings (read through the MCP server with case-folding lookups injected): the errors agree.
    """

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-fold-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.base = Path(self.tmp)

    BAD_README = '---\nzone_id: "zone-x"\nname: "X"\nsurprise: 1\n---\n\n# X\n'
    BAD_NPC = "```yaml\nnpc_id: npc-a\nname: A\n```\n"
    BAD_QUEST = '---\nquest_id: "q-x"\nflag_rules:\n  r: 5\n---\n\n# q\n'
    BAD_ENV = BROKEN_ENV
    BAD_WORLD = "display_name: t\nruleset:\n  magic_system: none\nsurprise: 1\n"

    def build(self, name: str, spelling: dict, content: dict) -> Path:
        """A pack whose zone files carry the given spellings (`spelling` maps the runtime's name to the on-disk one)."""
        root = self.base / name
        zone = root / "zones" / "zone-a"
        zone.mkdir(parents=True)
        defaults = {"world-pack.yaml": MINIMAL_WORLD, "README.md": MINIMAL_FILES["README.md"],
                    "environment.yaml": MINIMAL_FILES["environment.yaml"], "npcs": None, "quests": None}
        defaults.update(content)
        for runtime_name, text in defaults.items():
            on_disk = spelling.get(runtime_name, runtime_name)
            if runtime_name == "world-pack.yaml":
                (root / on_disk).write_text(text, encoding="utf-8")
            elif runtime_name == "npcs":
                if "npcs" in content:
                    (zone / on_disk).mkdir()
                    (zone / on_disk / "a.md").write_text(content["npcs"], encoding="utf-8")
            elif runtime_name == "quests":
                if "quests" in content:
                    (zone / on_disk).mkdir()
                    (zone / on_disk / "q.md").write_text(content["quests"], encoding="utf-8")
            else:
                (zone / on_disk).write_text(text, encoding="utf-8")
        return root

    def direct(self, root: Path) -> list[str]:
        return list(M.runtime.load_zone(root / "zones" / "zone-a", boundary=root).errors)

    def through_mcp(self, root: Path, resolver_label: str, resolver, fold: bool = True):
        server = M.SeedServer(root)
        self.addCleanup(server.close)
        patches = [mock.patch.object(M, "_OPENAT2", folding_resolver(resolver) if resolver else None)]
        if fold:
            patches.append(mock.patch.object(M, "os", FoldingOs(os)))
        for patch in patches:
            patch.start()
        try:
            return call(server, "validate_zone", path="zones/zone-a")
        finally:
            for patch in reversed(patches):
                patch.stop()

    SPELLINGS = {
        "README.md": ("readme.md", "Readme.MD", "README.MD"),
        "environment.yaml": ("Environment.yaml", "ENVIRONMENT.YAML"),
        "npcs": ("NPCS", "Npcs"),
        "quests": ("Quests", "QUESTS"),
        "world-pack.yaml": ("World-Pack.yaml", "WORLD-PACK.YAML"),
    }
    BAD = {"README.md": ("README.md", BAD_README), "environment.yaml": ("environment.yaml", BAD_ENV),
           "npcs": ("npcs", BAD_NPC), "quests": ("quests", BAD_QUEST), "world-pack.yaml": ("world-pack.yaml", BAD_WORLD)}

    def test_an_invalid_runtime_file_does_not_disappear_when_its_name_differs_only_in_case(self):
        for runtime_name, variants in self.SPELLINGS.items():
            _, text = self.BAD[runtime_name]
            for variant in variants:
                for label, resolver in resolvers():
                    with self.subTest(file=runtime_name, spelled=variant, resolver=label):
                        exact = self.build(f"exact-{runtime_name}-{variant}-{label}", {}, {runtime_name: text})
                        spelled = self.build(f"spelled-{runtime_name}-{variant}-{label}", {runtime_name: variant},
                                             {runtime_name: text})
                        expected = self.direct(exact)
                        self.assertTrue(expected, "the control must be invalid")
                        result = self.through_mcp(spelled, label, resolver)
                        self.assertEqual(result["structuredContent"]["errors"], expected)
                        self.assertTrue(result["isError"])

    def test_without_case_folding_the_variant_is_simply_not_a_runtime_file(self):
        """Control: on this (case-sensitive) filesystem the runtime itself does not see `readme.md`."""
        spelled = self.build("plain", {"README.md": "readme.md"}, {"README.md": self.BAD_README})
        self.assertEqual(self.direct(spelled), [])                                        # nothing found, nothing wrong
        result = self.through_mcp(spelled, "descent", None, fold=False)
        self.assertEqual(result["structuredContent"]["errors"], [])

    def test_a_valid_pack_in_variant_spellings_validates_like_the_exact_one(self):
        spellings = {name: variants[0] for name, variants in self.SPELLINGS.items()}
        exact = self.build("exact-valid", {}, {"npcs": scaffold_npc(), "quests": MINIMAL_FILES["quests/q-x.md"]})
        spelled = self.build("spelled-valid", spellings, {"npcs": scaffold_npc(), "quests": MINIMAL_FILES["quests/q-x.md"]})
        self.assertEqual(self.direct(exact), [])
        for label, resolver in resolvers():
            with self.subTest(label):
                result = self.through_mcp(spelled, label, resolver)
                self.assertEqual(result["structuredContent"]["errors"], [])
                self.assertTrue(result["structuredContent"]["ok"], result)
                self.assertEqual(result["structuredContent"]["npcs"], ["npc-a"])
                self.assertEqual(result["structuredContent"]["quests"], ["q-x"])

    def test_a_wrong_type_under_a_variant_spelling_is_reproduced_not_hidden(self):
        """A file where `npcs/` should be: the runtime says "must be a real directory", whatever the spelling."""
        spelled = self.build("wrongtype", {}, {})
        (spelled / "zones" / "zone-a" / "NPCS").write_text("not a directory", encoding="utf-8")
        exact = self.build("wrongtype-exact", {}, {})
        (exact / "zones" / "zone-a" / "npcs").write_text("not a directory", encoding="utf-8")
        expected = self.direct(exact)
        self.assertIn("npcs/: must be a real directory inside the pack root", expected)
        for label, resolver in resolvers():
            with self.subTest(label):
                self.assertEqual(self.through_mcp(spelled, label, resolver)["structuredContent"]["errors"], expected)

    def test_the_audit_copies_a_variant_spelling_under_the_name_the_runtime_looks_up(self):
        """audit_pack copies by listing, and the runtime then reads the copy on a filesystem that may not fold."""
        exact = self.build("audit-exact", {}, {"environment.yaml": self.BAD_ENV})
        spelled = self.build("audit-spelled", {"environment.yaml": "Environment.yaml", "README.md": "Readme.md"},
                             {"environment.yaml": self.BAD_ENV})
        want, code = M.runtime.run_audit(exact, strict=True, limits=M.LIMITS)
        self.assertEqual(code, 1)
        for label, resolver in resolvers():
            with self.subTest(label):
                server = M.SeedServer(spelled)
                self.addCleanup(server.close)
                with mock.patch.object(M, "_OPENAT2", folding_resolver(resolver) if resolver else None), \
                        mock.patch.object(M, "os", FoldingOs(os)):
                    result = call(server, "audit_pack", path=".")
                self.assertEqual(result["structuredContent"]["report"], want)
                self.assertEqual(result["structuredContent"]["exit_status"], 1)

    def test_the_audit_leaves_alone_a_name_that_only_looks_like_a_runtime_file(self):
        """On a case-sensitive filesystem `Readme.md` is not README.md: it is not renamed, and it is not an error."""
        spelled = self.build("audit-plain", {"README.md": "Readme.md"}, {"README.md": self.BAD_README})
        server = M.SeedServer(spelled)
        self.addCleanup(server.close)
        result = call(server, "audit_pack", path=".")
        self.assertEqual(result["structuredContent"]["exit_status"], 0, result["content"][0]["text"])

    def test_a_folded_hard_link_is_not_renamed_over_a_real_entry(self):
        zone = self.build("hardlink", {}, {})
        os.link(zone / "zones" / "zone-a" / "README.md", zone / "zones" / "zone-a" / "readme.md")
        server = M.SeedServer(zone)
        self.addCleanup(server.close)
        result = call(server, "audit_pack", path=".")                 # both names are entries of their own here
        self.assertEqual(result["structuredContent"]["exit_status"], 0, result["content"][0]["text"])


def scaffold_npc() -> str:
    """A valid NPC card for the one-zone packs of the parity tests (flag-free, phase ids of the default day)."""
    return ("```yaml\nnpc_id: npc-a\nname: A\npersona:\n  speech_style: s\n  knowledge_scope:\n    knows: [x]\n"
            "    does_not_know: [y]\n  daily_routine:\n    morning: m\n```\n")


# --------------------------------------------------------------------------- names that are not text


class TestUndecodableNames(ServerTestCase):
    """A file name is whatever bytes the filesystem holds; none of them may make a result fail to serialize."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-names-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)

    BAD_NAME = b"q-\xff\xfe.md".decode("utf-8", "surrogateescape")

    def test_an_in_memory_quest_with_an_undecodable_stem_is_a_result_and_the_server_keeps_serving(self):
        server = local_server(self, self.root)
        server.initialized = True
        quest = M.runtime.Quest(Path(self.BAD_NAME), {}, "", ["some_flag"], {})
        zone = M.runtime.Zone(Path("z"), Path("."), {}, {"zone_id": "zone-x"}, "", {}, [], [quest], [])
        with mock.patch.object(server, "load_zone", return_value=zone):
            response = server.process(json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {
                "name": "validate_zone_files", "arguments": {"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD}}}).encode())
        self.assertIn("result", response, response)                       # not -32603
        structured = response["result"]["structuredContent"]
        self.assertEqual(structured["quests"], ["q-??"])
        len(M.encode_message(response))                                    # serializes
        json.dumps(response, ensure_ascii=False).encode("utf-8")           # and is valid UTF-8 text
        self.assertEqual(server.process(b'{"jsonrpc":"2.0","id":2,"method":"ping"}')["result"], {})

    def test_serialized_size_cannot_raise_on_a_stray_surrogate(self):
        self.assertGreater(M.serialized_size({"a": self.BAD_NAME}), 0)
        result = M.build_result(local_server(self, REPO).tools["validate_zone"],
                                {"ok": True, "errors": [self.BAD_NAME], "zone_id": self.BAD_NAME,
                                 "npcs": [], "quests": [self.BAD_NAME], "flags": []}, self.BAD_NAME)
        json.dumps(result, ensure_ascii=False).encode("utf-8")
        self.assertNotIn("\udcff", json.dumps(result, ensure_ascii=False))

    def test_sanitize_structure_cleans_keys_and_values_iteratively(self):
        dirty = {"k" + self.BAD_NAME: [self.BAD_NAME, {"deeper": [1, self.BAD_NAME]}, 3, None, True], "n": 1.5}
        clean = M.sanitize_structure(dirty)
        self.assertEqual(list(clean), ["kq-??.md", "n"])
        self.assertEqual(clean["kq-??.md"], ["q-??.md", {"deeper": [1, "q-??.md"]}, 3, None, True])
        json.dumps(clean, ensure_ascii=False).encode("utf-8")
        self.assertEqual(dirty["n"], 1.5)                                    # the original is not modified
        text = "fine"
        self.assertIs(M.sanitize_text(text), text)                           # sound text is returned as it is
        deep: list = []
        node = deep
        for _ in range(50_000):
            node.append([])
            node = node[0]
        node.append(self.BAD_NAME)
        saved = sys.getrecursionlimit()
        sys.setrecursionlimit(frames_here() + 60)
        try:
            M.sanitize_structure(deep)                                       # a recursive copy would not survive this
        finally:
            sys.setrecursionlimit(saved)

    def make_named_file(self, directory: Path, name: bytes, text: str) -> bool:
        try:
            with open(os.path.join(os.fsencode(directory), name), "w", encoding="utf-8") as handle:
                handle.write(text)
            return True
        except OSError:                                                      # a filesystem that insists on UTF-8 names
            return False

    def test_a_quest_file_with_an_undecodable_name_over_the_transport(self):
        zone = zone_on_disk(self.root)
        quests = self.root / zone / "quests"
        (quests / "q-x.md").unlink()
        text = '---\ntitle: "T"\nflag_rules:\n  named_by_file: {}\n---\n\n# Q\n'
        if not self.make_named_file(quests, b"q-\xff\xfe.md", text):
            self.skipTest("this filesystem refuses file names that are not UTF-8")
        self.start()
        result = self.server.call_tool("validate_zone", {"path": zone})
        self.assertEqual(result["structuredContent"]["quests"], ["q-??"])
        self.assertTrue(result["structuredContent"]["ok"], result)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_an_undecodable_name_inside_an_error_is_part_of_a_result_too(self):
        zone = zone_on_disk(self.root)
        npcs = self.root / zone / "npcs"
        npcs.mkdir()
        if not self.make_named_file(npcs, b"card-\xff.md", "no yaml block\n"):
            self.skipTest("this filesystem refuses file names that are not UTF-8")
        self.start()
        result = self.server.call_tool("validate_zone", {"path": zone})
        self.assertTrue(result["isError"])
        self.assertTrue(any("card-?" in e for e in result["structuredContent"]["errors"]), result["structuredContent"])
        audit = self.server.call_tool("audit_pack", {"path": "."})
        self.assertIn("card-" + chr(92) + "udcff", audit["structuredContent"]["report"])   # the report shows it as a visible escape
        self.assertEqual(self.server.request("ping")["result"], {})


# --------------------------------------------------------------------------- a null world_pack


class TestWorldPackPresence(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-wp-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.server = local_server(self, self.root)

    def test_an_explicit_null_is_a_value_of_the_wrong_type_and_nothing_is_written(self):
        entered = []

        def scratch_must_not_be_made():
            entered.append(True)
            raise AssertionError("a temporary directory was created for a request that is invalid")

        with mock.patch.object(M, "private_scratch", scratch_must_not_be_made):
            for bad in (None, 5, 1.5, True, [], {}, [MINIMAL_WORLD]):
                with self.subTest(world_pack=bad):
                    result = call(self.server, "validate_zone_files", files=MINIMAL_FILES, world_pack=bad)
                    self.assertTrue(result["isError"])
                    self.assertIn("world_pack must be a string", result["content"][0]["text"])
        self.assertEqual(entered, [])

    def test_leaving_it_out_is_still_fine_and_a_string_still_works(self):
        omitted = call(self.server, "validate_zone_files", files=MINIMAL_FILES)
        self.assertEqual(omitted["structuredContent"]["errors"], ["world-pack.yaml: not found between the zone and the pack root"])
        given = call(self.server, "validate_zone_files", files=MINIMAL_FILES, world_pack=MINIMAL_WORLD)
        self.assertTrue(given["structuredContent"]["ok"], given)
        empty = call(self.server, "validate_zone_files", files=MINIMAL_FILES, world_pack="")
        self.assertTrue(empty["isError"])                                    # an empty manifest is a manifest, and invalid
        self.assertNotEqual(empty["structuredContent"]["errors"], omitted["structuredContent"]["errors"])


# --------------------------------------------------------------------------- a shared manifest through the transport


class TestSharedManifestOverTheTransport(ServerTestCase):
    """An invalid manifest shared by many zones, through a real server process."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-shared-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        (self.root / "world-pack.yaml").write_text(
            MINIMAL_WORLD + "".join(f"junk_{i}: 1\n" for i in range(1000)), encoding="utf-8")
        for index in range(300):
            zone = self.root / "zones" / f"zone-{index:03d}"
            zone.mkdir(parents=True)
            (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        self.start()

    def test_the_audit_stays_within_its_caps_and_answers_promptly(self):
        started = time.monotonic()
        response = self.server.request("tools/call", {"name": "audit_pack", "arguments": {"path": "."}})
        took = time.monotonic() - started
        self.assertIn("result", response)
        result = response["result"]
        self.assert_result_bytes(response)
        self.assertLess(took, 20.0, f"{took:.1f}s")
        self.assertTrue(result["isError"])
        self.assertEqual(result["structuredContent"]["exit_status"], 1)
        text = result["content"][0]["text"]
        self.assertTrue(text.startswith("（報告已截斷；完整報告共 300 個失敗區塊）\n"), text[:80])   # all 300, not the ones listed
        self.assertEqual(result["structuredContent"]["report"], text)
        self.assertLess(text.count("unknown key 'junk_0'"), 300)                    # the tail was cut
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_validating_one_zone_lists_a_few_keys_and_says_how_many_there_are(self):
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-007"})
        errors = result["structuredContent"]["errors"]
        self.assertEqual(len(errors), M.LIMITS.max_unknown_keys + 2)
        self.assertIn("990 more unknown keys are not listed", errors[-2])
        self.assertIn("共 1000 個", errors[-1])
        self.assertIn("1000 個錯誤", result["content"][0]["text"].splitlines()[0])


# --------------------------------------------------------------------------- the stdout assertion itself


class TestStdoutAssertion(unittest.TestCase):
    """The check every subprocess test ends with has to reject what it claims to reject."""

    @staticmethod
    def lines(*messages) -> list[bytes]:
        return [json.dumps(message).encode("utf-8") + b"\n" for message in messages]

    OK = {"jsonrpc": "2.0", "id": 1, "result": {}}

    def check(self, messages, asked=(1,), negotiated_at=0, version="2025-11-25"):
        outstanding = collections.Counter(typed_id(i) for i in asked)
        return check_stdout(self.lines(*messages), outstanding, negotiated_at, version)

    def rejects(self, messages, **kwargs):
        with self.assertRaises(AssertionError):
            self.check(messages, **kwargs)

    def test_a_well_formed_response_passes(self):
        self.assertEqual(len(self.check([self.OK])), 1)
        self.check([{"jsonrpc": "2.0", "id": 1, "error": {"code": -32601, "message": "x", "data": [1]}}])

    def test_exactly_one_of_result_and_error(self):
        self.rejects([{**self.OK, "error": {"code": -1, "message": "x"}}])
        self.rejects([{"jsonrpc": "2.0", "id": 1}])

    def test_the_error_object_is_checked(self):
        for bad in ("oops", None, [], {"code": "-1", "message": "x"}, {"code": True, "message": "x"},
                    {"code": 1}, {"code": 1, "message": ""}, {"code": 1, "message": 5},
                    {"code": 1, "message": "x", "extra": 1}):
            with self.subTest(error=bad):
                self.rejects([{"jsonrpc": "2.0", "id": 1, "error": bad}])

    def test_a_result_is_an_object_and_the_version_member_is_exact(self):
        self.rejects([{"jsonrpc": "2.0", "id": 1, "result": 5}])
        self.rejects([{"jsonrpc": "1.0", "id": 1, "result": {}}])
        self.rejects([{"id": 1, "result": {}}])

    def test_ids_must_correlate_with_what_was_asked(self):
        self.rejects([{**self.OK, "id": 2}])                                  # nobody asked 2
        self.rejects([self.OK, self.OK])                                       # answered twice
        self.check([self.OK, {**self.OK, "id": "s"}], asked=(1, "s"))
        self.rejects([{**self.OK, "id": True}])                                # True is not the id 1
        self.rejects([{**self.OK, "id": 1.5}], asked=(1,))
        self.check([self.OK, self.OK], asked=(1, 1))                           # asked twice, answered twice

    def test_an_unreadable_id_depends_on_the_negotiated_version(self):
        parse = {"jsonrpc": "2.0", "error": {"code": -32700, "message": "x"}}
        self.check([parse], asked=(), version="2025-11-25")                   # omitted: allowed
        self.rejects([{**parse, "id": None}], asked=(), version="2025-11-25")  # null is not
        for version in ("2025-06-18", "2025-03-26", None):
            self.check([{**parse, "id": None}], asked=(), version=version)     # null: allowed
            self.rejects([parse], asked=(), version=version)                    # omitted is not
        self.check([{**parse, "id": None}], asked=(), negotiated_at=5, version="2025-11-25")   # before negotiation: null
        self.rejects([parse], asked=(), negotiated_at=5, version="2025-11-25")
        self.rejects([{"jsonrpc": "2.0", "error": {"code": -32601, "message": "x"}}], asked=())  # only parse/invalid-request

    def test_a_batch_response_is_checked_member_by_member(self):
        batch = [self.OK, {**self.OK, "id": 2}]
        self.assertEqual(len(check_stdout(self.lines(batch), collections.Counter([typed_id(1), typed_id(2)]), 0, "2025-03-26")), 2)
        self.rejects([[]])
        self.rejects([batch], asked=(1,))
        self.rejects([[self.OK, {**self.OK, "id": 3}]], asked=(1, 2))

    def test_the_lines_themselves(self):
        with self.assertRaises(AssertionError):
            check_stdout([b"\n"], collections.Counter(), 0, None)
        with self.assertRaises(AssertionError):
            check_stdout([b'{"jsonrpc":"2.0","id":1,"result":{}}\n\n'], collections.Counter([typed_id(1)]), 0, None)

    def test_the_harness_records_what_it_sends(self):
        tmp = Path(tempfile.mkdtemp(prefix="seed-mcp-harness-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        server = Server(tmp, handshake=False)
        self.addCleanup(server.close)
        server.send_raw(b'[{"jsonrpc":"2.0","id":1,"method":"ping"},{"jsonrpc":"2.0","method":"x"},7,'
                        b'{"jsonrpc":"2.0","id":true,"method":"ping"},{"id":4,"result":{}}]\n')
        server.read()
        self.assertEqual(dict(server.outstanding), {typed_id(1): 1})
        server.handshake("2025-06-18")
        self.assertEqual((server.version, server.negotiated_at), ("2025-06-18", server.consumed))
        server.send_raw(b'{"jsonrpc":"2.0",\n')
        self.assertEqual(server.read()["id"], None)
        check_stdout(server.raw, server.outstanding, server.negotiated_at, server.version)


# --------------------------------------------------------------------------- docs


class TestDocumentation(unittest.TestCase):
    """docs/MCP.md has to describe what the code actually does."""

    def setUp(self):
        self.text = (REPO / "docs" / "MCP.md").read_text(encoding="utf-8")
        self.runtime_text = (REPO / "kernel" / "runtime" / "README.md").read_text(encoding="utf-8")

    def assert_mentions(self, *needles):
        for needle in needles:
            self.assertIn(needle, self.text, needle)

    def test_batches_are_documented_per_version_with_the_spec_deviation(self):
        self.assert_mentions("2025-03-26", "批次", "MUST support receiving JSON-RPC batches", "Spec B", "-32600",
                             "與專案規格（Spec B）的差異", f"最多執行 {M.MAX_BATCH_ITEMS} 個請求")
        self.assertNotIn("只支援一部分", self.text)
        self.assertNotIn("批次陣列不收", self.text)

    def test_batch_members_are_documented_as_independent(self):
        self.assert_mentions("逐則獨立處理", "一個壞掉的元素不會讓其他元素的答覆跟著作廢",
                             "17 則通知的批次什麼都不回", "工作量", "JSON-RPC §4.1")
        self.assertNotIn("非空、最多 16 則", self.text)

    def test_error_ids_are_documented_per_version(self):
        self.assert_mentions("2025-11-25", "省略 `id` 成員", '"id": null', "id?: string | number")

    def test_id_types_are_described_correctly(self):
        self.assertIn("id", self.text)
        for phrase in ("字串", "整數"):
            self.assertIn(phrase, self.text)
        self.assertNotIn("JSON-RPC 允許的 `null`、布林、浮點數", self.text)

    def test_cursor_and_task_behaviour_is_documented_with_the_spec_nuance(self):
        self.assert_mentions("`cursor`", "-32602", "`params.task`", "-32601", "MUST 照一般請求處理", "忽略 task 欄位")
        self.assert_mentions("任務擴充（`params.task`）被忽略", "工具照常執行**一次**")
        for stale in ("任務擴充（`params.task`）不支援", "帶 `task` 的 `tools/call`（內容不論，連 `null` 也算）回 `-32601`",
                      "帶 `task` 的 `tools/call`）", "以及不支援的呼叫形式（`task`"):
            self.assertNotIn(stale, self.text)

    def test_the_temporary_directory_choice_and_anchoring_are_documented(self):
        self.assert_mentions("`TMPDIR` 有設（非空字串）就**只**用它", "絕對路徑", "`/tmp`、`/var/tmp`、`/usr/tmp`",
                             "**絕不會用目前工作目錄**", "sticky", "擁有者是伺服器的使用者或 root",
                             "`O_CREAT|O_EXCL|O_NOFOLLOW`", "`os.fdopen`", "`mkdir(dir_fd=)`",
                             "the private scratch directory was moved or replaced while the call was running",
                             "`/proc/self/fd`", "`F_GETPATH`")
        self.assertEqual(M.TEMP_PARENT_DEFAULTS, ("/tmp", "/var/tmp", "/usr/tmp"))
        self.assertIn("the private scratch directory was moved or replaced while the call was running", M.MOVED_SCRATCH)
        self.assertNotIn("暫存目錄建不起來（`TMPDIR` 不可寫）是一般的工具錯誤", self.text)

    def test_whole_path_resolution_is_documented(self):
        self.assert_mentions("**完整的相對路徑**", "`openat2()`", "`RESOLVE_BENEATH|RESOLVE_NO_SYMLINKS`", "`..`", "**一路走回根目錄的描述符**",
                             "無法證明在根目錄之下的結果一律拒絕", "描述符只用來**列舉**目錄")

    def test_case_folding_lookups_are_documented(self):
        self.assert_mentions("快照取的是 runtime 會「查到」的東西", "`readme.md`", "`Environment.yaml`", "`lstat`")

    def test_bounded_diagnostics_and_the_aggregate_budget_are_documented(self):
        limits = M.LIMITS
        self.assert_mentions("診斷在產生的當下就有界，不是事後才截", "照實計數", "只描述前 10 個", "從不對全部的鍵呼叫 `str()`",
                             "不是留下來的條數", "只解析一次", "整個驗證共用一份 YAML 工作預算",
                             "audit stopped", "真正的總數")
        self.assert_mentions(f"{limits.yaml_total_docs:,}", f"{limits.yaml_total_nodes:,}", "32 MiB",
                             f"{limits.max_unknown_keys} 個未知鍵", f"最多留 {limits.max_file_errors} 則",
                             f"一個區域最多留 {limits.max_zone_errors} 則", "256 KiB")
        self.assertEqual(limits.yaml_total_bytes, 32 * 1024 * 1024)
        self.assertEqual(limits.max_report_bytes, 256 * 1024)
        for text in (self.text, self.runtime_text):
            self.assertIn(f"{limits.yaml_total_docs:,}", text)
            self.assertIn(f"{limits.yaml_total_nodes:,}", text)
        self.assertNotIn("一份驗證裡所有 YAML 檔案的節點總數沒有彙總上限", self.text)

    def test_the_truncated_audit_header_and_error_headings_are_documented(self):
        self.assert_mentions("（報告已截斷；完整報告共 N 個失敗區塊）", "**最後序列化的大小**", "✗ 路徑：1000 個錯誤（僅列出前 199 個）")

    def test_the_platform_requirement_matches_the_startup_behaviour(self):
        self.assert_mentions("unsupported platform", "結束碼 2", "dir_fd=", "O_NONBLOCK", "scandir")
        self.assertNotIn("會碰到檔案系統的工具會回報不支援", self.text)

    def test_the_root_lifetime_policy_is_documented(self):
        self.assert_mentions("各開啟一次", "沒有任何要求會再用路徑名稱重開它們", "has been removed since the server started",
                             "btrfs")

    def test_enumeration_and_scratch_policies_are_documented(self):
        self.assert_mentions("os.scandir()", "計入預算", f"最多 {M.MAX_SNAPSHOT_DEPTH} 層", "inode 身分", "不悄悄略過")

    def test_the_sigterm_guarantee_is_qualified(self):
        self.assert_mentions("SIGKILL", "斷電", "只被記下", "這項保證有範圍", "SIGINT")
        self.assert_mentions("另外被記下", "主迴圈在每則訊息之間也會先看這個記錄")
        self.assertNotIn("都會在呼叫結束時刪除。`SIGKILL` 與斷電沒有辦法保證。", self.text)

    def test_the_flag_normalization_is_documented(self):
        self.assertIn("z_", self.text)
        self.assertIn("_intro_done", self.text)

    def test_the_result_budget_and_audit_status_are_documented(self):
        self.assertIn("256 KiB", self.text)
        self.assertIn("exit_status", self.text)
        self.assert_mentions("**稽核根本沒跑起來**", "每個失敗酬載的 `exit_status` 預設都是 `2`")

    def test_the_documented_limits_are_the_ones_in_the_code(self):
        self.assertEqual((M.MAX_ERRORS, M.MAX_DIAGNOSTIC_BYTES, M.MAX_MESSAGE_BYTES), (200, 32_768, 4_096))
        self.assert_mentions("最多 200 條，最後那條", "32 KiB", "4 KiB", "UTF-8 位元組計",
                             f"最多 {M.MAX_LISTED_NAMES} 個", f"每個最多 {M.MAX_NAME_ECHO_CHARS} 字元")
        self.assert_mentions("2,048", "20,000", "64 MiB", "8 MiB")
        limits = M.LIMITS
        self.assert_mentions(f"{limits.max_flags:,}", f"{limits.max_dependency_edges:,}", f"{limits.max_graph_steps:,}",
                             f"{limits.max_diagnostics}", f"{limits.yaml_nodes:,}")

    def test_the_audit_snapshot_copy_rule_is_documented(self):
        self.assert_mentions("只複製 runtime 會打開的檔案", "走訪整棵樹、每個項目都計入預算", "素材", "（素材也計）", "`run_audit_report`")
        self.assertNotIn("整棵樹照列舉複製", self.text)
        self.assertNotIn("直接呼叫 `run_audit`，", self.text)
        self.assertEqual(M.RUNTIME_FILES, ("README.md", "environment.yaml", "world-pack.yaml"))
        self.assertEqual(M.CARD_DIRS, ("npcs", "quests"))

    def test_the_number_cap_and_the_signals_are_documented(self):
        cap = M.LIMITS.yaml_number_chars
        self.assert_mentions(f"每個數字（整數或浮點數）最多 {cap} 個字元", "`SIGHUP`", "結束碼 143（`SIGHUP` 是 129）")
        self.assertIn(f"每個數字最多 {cap} 個字元", self.runtime_text)
        self.assertIn("invalid value (a list)", self.runtime_text)
        self.assertIn("invalid value (a list)", self.text)
        self.assertNotIn("（MCP 這條路徑才有，CLI 不變）：一個映射最多逐一列出", self.text)

    def test_the_listing_and_schema_behaviour_is_documented(self):
        self.assert_mentions("`.` 開頭的檔案不算範本", "(unreadable: …)", "每個輸入欄位都附 `description`", "`propertyNames`")

    def test_the_platform_and_the_client_command_agree(self):
        self.assert_mentions("**不支援 Windows**", '"command": "python3"')
        self.assertNotIn('"command": "python"', self.text)

    def test_yaml_tag_policy_is_documented_in_both_readmes(self):
        for text in (self.text, self.runtime_text):
            for tag in ("!!str", "!!int", "!!float", "!!bool", "!!null", "!!seq", "!!map", "!!timestamp"):
                self.assertIn(tag, text, tag)
        self.assertIn("!!int ''", self.text)
        self.assertIn("20,000", self.runtime_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
