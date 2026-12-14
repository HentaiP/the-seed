#!/usr/bin/env python3
"""
Offline tests for scripts/seed_mcp.py (no network, no model, no external service).

The server is spawned as a subprocess and spoken to over its stdin/stdout pipes with
newline-delimited JSON-RPC 2.0, which is exactly what an MCP client does: the harness sends
`initialize`, then `notifications/initialized`, before any other call.

    python3 scripts/test_seed_mcp.py
"""

from __future__ import annotations

import json
import io
import os
import queue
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


class Server:
    """One `python scripts/seed_mcp.py --root <root>` subprocess speaking JSON-RPC over pipes."""

    def __init__(self, root: Path, env: dict | None = None, handshake: bool = True):
        self.raw: list[bytes] = []
        self.stderr_chunks: list[bytes] = []
        self.consumed = 0
        self.next_id = 1
        self._queue: queue.Queue = queue.Queue()
        environ = dict(os.environ)
        environ["PYTHONDONTWRITEBYTECODE"] = "1"
        if env:
            environ.update(env)
        self.proc = subprocess.Popen(
            [sys.executable, str(SERVER), "--root", str(root)],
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

    def terminate(self) -> int:
        """Ask the server to stop the way a process supervisor does; returns its exit code."""
        self.proc.terminate()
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
        """Every line that ever appeared on stdout is one JSON-RPC message."""
        for line in server.raw:
            text = line.decode("utf-8")
            self.assertTrue(text.strip(), "blank line on stdout")
            self.assertEqual(text.count("\n"), 1, "stdout line is not a single line")
            payload = json.loads(text)
            if isinstance(payload, list):                      # a batch response: never an empty array
                self.assertTrue(payload, "an empty array on stdout")
            for message in (payload if isinstance(payload, list) else [payload]):
                self.assertIsInstance(message, dict)
                self.assertEqual(message.get("jsonrpc"), "2.0")
                self.assertIn("result" if "result" in message else "error", message)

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

    def test_repair_surrogates_combines_pairs_and_rejects_lone_ones(self):
        self.assertEqual(M.repair_surrogates("plain"), None)
        self.assertEqual(M.repair_surrogates({"a": [1, "fine"]}), None)
        message = {"a": ["\ud83d\ude00"]}
        self.assertIsNone(M.repair_surrogates(message))
        self.assertEqual(message, {"a": ["😀"]})
        keyed = {"\ud83d\ude00": "x"}
        self.assertIsNone(M.repair_surrogates(keyed))
        self.assertEqual(keyed, {"😀": "x"})
        for bad in ("\ud800", {"a": [1, {"b": "\udfff"}]}, {"a": "ok", "\ud800": "x"}):
            self.assertIsNotNone(M.repair_surrogates(bad), bad)

    def test_non_finite_reason(self):
        self.assertIsNotNone(M.non_finite_reason({"a": float("inf")}))
        self.assertIsNotNone(M.non_finite_reason([float("nan")]))
        self.assertIsNotNone(M.non_finite_reason({"a": {"b": [float("-inf")]}}))
        self.assertIsNone(M.non_finite_reason({"a": [1, "text", True, None, 1.5, 2 ** 60]}))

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
        """The directory entry is regular when inspected, a symlink when opened."""
        root_fd = M.open_root(self.root)
        try:
            zone_fd = M.open_below(root_fd, ["zones", "zone-001"], "zones/zone-001")
            try:
                name = "environment.yaml"
                self.assertTrue(stat.S_ISREG(M.entry_mode(zone_fd, name, "zones/zone-001")))
                dest = Path(self.tmp) / "copy.yaml"
                (self.root / "zones" / "zone-001" / name).unlink()
                os.symlink(self.outside / "zones" / "zone-001" / name,
                           self.root / "zones" / "zone-001" / name)
                budget = M.SnapshotBudget("test", 10, 10_000)
                with self.assertRaises(M.ToolError) as caught:
                    M.copy_file(zone_fd, name, dest, "zones/zone-001", budget)
                self.assertIn("symlink", str(caught.exception))
                self.assertFalse(dest.exists())
            finally:
                os.close(zone_fd)
        finally:
            os.close(root_fd)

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
            structured, text = server.tool_validate_zone({"path": EXAMPLE_ZONE})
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
        for tool, payload in (("files", {"environment.yaml": "atmosphere: " + deep + "\n"}),
                              ("files", {"README.md": "---\n" + deep + "\n---\n\n# z\n"})):
            started = time.monotonic()
            result = self.validate_files(payload)
            self.assertLess(time.monotonic() - started, 10.0)
            self.assertTrue(result["structuredContent"]["errors"], payload.keys())
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_a_310_digit_integer_is_an_invalid_value_not_an_internal_error(self):
        env = ("atmosphere:\n  temperature_c: 17\n  humidity_pct: " + "9" * 400 + "\n"
               "hearing:\n  layers: [a]\ntouch:\n  ground_materials: [b]\nsmell:\n  primary_notes: [c]\n")
        result = self.validate_files({"environment.yaml": env})
        text = self.assert_is_error(result)
        self.assertTrue(text)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("humidity_pct" in e and "invalid value" in e for e in errors), errors)
        self.assertLessEqual(max(len(e) for e in errors), M.MAX_ERROR_ENTRY_CHARS + 1)
        self.assertEqual(self.server.request("ping")["result"], {})

    def test_an_unpaired_surrogate_in_yaml_is_a_file_error(self):
        env = ('zone_id: "a\\uD800"\natmosphere:\n  temperature_c: 18\n'
               "hearing:\n  layers: [wind]\ntouch:\n  ground_materials: [stone]\n"
               "smell:\n  primary_notes: [rain]\n")
        result = self.validate_files({"environment.yaml": env})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("Unicode scalar" in e for e in errors), errors)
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
            structured, text = server.tool_validate_zone_files({"files": quests,
                                                                "world_pack": MINIMAL_WORLD})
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
            + "9" * 400
            + "\nhearing:\n  layers: [w]\ntouch:\n  ground_materials: [s]\n"
              "smell:\n  primary_notes: [r]\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-numbers"})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("Unicode scalar" in e for e in errors), errors)
        self.assertEqual(self.server.request("ping")["result"], {})

        (zone / "environment.yaml").write_text(
            "atmosphere:\n  temperature_c: 17\n  humidity_pct: " + "9" * 400
            + "\nhearing:\n  layers: [w]\ntouch:\n  ground_materials: [s]\n"
              "smell:\n  primary_notes: [r]\n", encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-numbers"})
        errors = result["structuredContent"]["errors"]
        self.assertTrue(any("humidity_pct" in e for e in errors), errors)
        self.assertLessEqual(max(len(e) for e in errors), M.MAX_ERROR_ENTRY_CHARS + 1)
        self.assertEqual(self.server.request("ping")["result"], {})

    def assert_validation_errors(self, result: dict) -> list[str]:
        """A bounded failure that still reports validation errors (not an internal error)."""
        self.assertTrue(result["isError"], result)
        self.assertTrue(result["structuredContent"]["errors"], result["structuredContent"])
        return result["structuredContent"]["errors"]

    def test_the_cli_defaults_stay_unbounded(self):
        """The runtime's own command line keeps its old behaviour: anchors parse, no node cap."""
        parsed = M.runtime.load_yaml("a: &x 1\nb: *x\n")
        self.assertEqual(parsed, {"a": 1, "b": 1})
        with self.assertRaises(M.runtime.yaml.YAMLError):
            M.runtime.load_yaml("a: &x 1\nb: *x\n", M.LIMITS)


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
        with mock.patch.object(tempfile, "tempdir", str(self.tmpdir)):
            with self.assertRaises(RuntimeError):
                server.tool_validate_zone_files({"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})
        self.assert_spool_empty()

    def test_temp_dir_is_removed_when_a_termination_signal_unwinds_the_call(self):
        server = M.SeedServer(self.root)

        def interrupted(*_args, **_kwargs):
            raise M.TerminationSignal(signal.SIGTERM)

        server.load_zone = interrupted
        with mock.patch.object(tempfile, "tempdir", str(self.tmpdir)):
            with self.assertRaises(M.TerminationSignal):
                server.tool_validate_zone_files({"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})
        self.assert_spool_empty()


class TestTermination(unittest.TestCase):
    """SIGTERM is a BaseException: nothing in the server or the runtime may swallow it."""

    def setUp(self):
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

    def test_sigterm_when_idle_exits_143_without_extra_output(self):
        server = Server(self.root, handshake=False)
        self.addCleanup(server.close)
        self.assertEqual(server.request("ping")["result"], {})
        self.assertEqual(server.terminate(), 128 + signal.SIGTERM)
        self.assert_protocol_lines(server)
        self.assertEqual(len(server.raw), server.consumed)

    def assert_protocol_lines(self, server: Server) -> None:
        for line in server.raw:
            message = json.loads(line.decode("utf-8"))
            self.assertEqual(message.get("jsonrpc"), "2.0")
            self.assertIn("result" if "result" in message else "error", message)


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


# --------------------------------------------------------------------------- B1: the root is opened once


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
        server = local_server(self, self.root)
        opened = []
        with mock.patch.object(M, "os", RecordingOs(os, opened)):
            self.assertTrue(call(server, "validate_zone", path=EXAMPLE_ZONE)["structuredContent"]["ok"])
            self.assertTrue(call(server, "audit_pack", path=".")["structuredContent"]["ok"])
            self.assertTrue(call(server, "get_spec", name="KERNEL_SPEC")["structuredContent"]["ok"])
            self.assertTrue(call(server, "get_template", name="quest.md")["structuredContent"]["ok"])
            self.assertTrue(call(server, "scaffold_zone", zone_id="zone-fd", name="fd")["structuredContent"]["ok"])
        self.assertGreater(len(opened), 20)
        absolute = [path for path, dir_fd in opened if dir_fd is None]
        self.assertEqual(absolute, [], "a request opened something by pathname")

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


# --------------------------------------------------------------------------- M2: a FIFO cannot hang an open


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
        completed = run_snippet('''
            from pathlib import Path
            root = Path(sys.argv[1])
            real_scan = M.scan_dir
            def lying_scan(dir_fd, label, budget):          # whatever is listed is claimed to be a plain file
                return [(name, M.FILE if kind == M.OTHER else kind) for name, kind in real_scan(dir_fd, label, budget)]
            M.scan_dir = lying_scan
            fd = M.open_root(root)
            try:
                M.snapshot_zone_tree(fd, ["zones", "zone-a"], "zones/zone-a", Path(sys.argv[2]))
            except M.ToolError as exc:
                print("refused:", exc)
            else:
                print("snapshot completed")
            for name in ("environment.yaml", "README.md"):
                zone_fd = M.open_below(fd, ["zones", "zone-a"], "zone")
                try:
                    M.copy_file(zone_fd, name, Path(sys.argv[2]) / "x", "zone: " + name, M.SnapshotBudget("t", 5, 10**6))
                except M.ToolError as exc:
                    print("copy refused:", exc)
                os.close(zone_fd)
            try:
                M.read_below(fd, ["zones", "zone-a", "README.md"], "zones/zone-a/README.md")
            except M.ToolError as exc:
                print("read refused:", exc)
        ''', str(self.root), self.tmp, timeout=20)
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


# --------------------------------------------------------------------------- M3: unexpected types are not omitted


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
        server = local_server(self, self.root)
        result = call(server, "audit_pack", path=".")
        direct, code = M.runtime.run_audit(self.root, strict=True, max_zones=M.MAX_AUDIT_ZONES, limits=M.LIMITS)
        self.assertEqual(code, 1)
        self.assertEqual(result["structuredContent"]["exit_status"], 1)
        self.assertEqual(result["structuredContent"]["report"], direct)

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


# --------------------------------------------------------------------------- M4: enumeration is bounded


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
        write_tree(self.root, {"a.txt": "", "b/c.txt": "", "b/d/e.txt": ""})
        (self.root / ".git").mkdir()
        for name in ("one", "two", "three"):
            (self.root / ".git" / name).write_text("", encoding="utf-8")      # not descended into: not charged
        entries = 6                                                           # a.txt b .git | c.txt d | e.txt
        dest = Path(self.tmp) / "snap-ok"
        dest.mkdir()
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_ENTRIES", entries):
            M.snapshot_tree(self.fd, [], ".", dest)
        self.assertEqual(sorted(p.relative_to(dest).as_posix() for p in dest.rglob("*")),
                         ["a.txt", "b", "b/c.txt", "b/d", "b/d/e.txt"])
        dest = Path(self.tmp) / "snap-over"
        dest.mkdir()
        with mock.patch.object(M, "MAX_AUDIT_SNAPSHOT_ENTRIES", entries - 1):
            with self.assertRaises(M.ToolError) as caught:
                M.snapshot_tree(self.fd, [], ".", dest)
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
        (deep / "leaf.txt").write_text("x", encoding="utf-8")
        return deep

    def test_the_walk_is_iterative_and_depth_limited(self):
        self.nest(M.MAX_SNAPSHOT_DEPTH)
        dest = Path(self.tmp) / "deep-ok"
        dest.mkdir()
        before = len(os.listdir("/proc/self/fd")) if os.path.isdir("/proc/self/fd") else None
        saved = sys.getrecursionlimit()
        sys.setrecursionlimit(frames_here() + 40)     # a recursive walk needs several frames per level
        try:
            M.snapshot_tree(self.fd, [], ".", dest)
        finally:
            sys.setrecursionlimit(saved)
        self.assertTrue(next(dest.rglob("leaf.txt")).is_file())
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


# --------------------------------------------------------------------------- M5: scratch inside the audited tree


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

    def test_the_scratch_directory_is_not_copied_into_itself(self):
        """The old behaviour: the snapshot destination existed below the source, so the copy walked into it."""
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        scratch = Path(tempfile.mkdtemp(prefix="seed-mcp-", dir=self.spool))
        self.addCleanup(shutil.rmtree, scratch, True)
        dest = scratch / "pack"
        dest.mkdir()
        info = os.stat(scratch)
        M.snapshot_tree(root_fd, [], ".", dest, skip=(info.st_dev, info.st_ino))
        names = sorted(p.name for p in dest.iterdir())
        self.assertIn("spool", names)                          # the pack's own directory is copied...
        self.assertEqual(list((dest / "spool").iterdir()), [])  # ...without the scratch directory in it
        self.assertEqual(names, sorted(p.name for p in self.root.iterdir()))

    def test_without_the_exclusion_the_copy_does_walk_into_itself(self):
        """Control for the test above: this is what the exclusion prevents."""
        root_fd = M.open_root(self.root)
        self.addCleanup(os.close, root_fd)
        scratch = Path(tempfile.mkdtemp(prefix="seed-mcp-", dir=self.spool))
        self.addCleanup(shutil.rmtree, scratch, True)
        dest = scratch / "pack"
        dest.mkdir()
        with mock.patch.object(M, "MAX_SNAPSHOT_DEPTH", 4):
            with self.assertRaises(M.ToolError) as caught:
                M.snapshot_tree(root_fd, [], ".", dest)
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


# --------------------------------------------------------------------------- M6: malformed scalars are file errors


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


# --------------------------------------------------------------------------- M7 / M8: versions, batches, error ids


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

    def test_the_size_of_a_batch_is_bounded(self):
        self.session(M.BATCH_PROTOCOL_VERSION)
        exact = self.send_batch([self.ping(i) for i in range(M.MAX_BATCH_ITEMS)])
        self.assertEqual(len(exact), M.MAX_BATCH_ITEMS)
        over = self.send_batch([self.ping(i) for i in range(M.MAX_BATCH_ITEMS + 1)])
        self.assertEqual(over["error"]["code"], -32600)
        self.assertIn(str(M.MAX_BATCH_ITEMS), over["error"]["message"])
        self.assertEqual(self.server.request("ping", req_id=7)["id"], 7)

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


# --------------------------------------------------------------------------- M9: an audit that never ran is status 2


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


# --------------------------------------------------------------------------- m1: documented limits are exact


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
        for index in range(150):
            (self.root / zone / "quests" / f"wide-{index:03d}.md").write_text(
                f'---\nquest_id: "w{index}"\n{"漢" * 90}{index}: 1\n---\n\n# w\n', encoding="utf-8")
        errors = self.server.call_tool("validate_zone", {"path": zone})["structuredContent"]["errors"]
        self.assertLess(len(errors), M.MAX_ERRORS)                     # the byte budget bites first here
        self.assertLessEqual(sum(len(e.encode("utf-8")) for e in errors), M.MAX_DIAGNOSTIC_BYTES)
        self.assertIn("未列出", errors[-1])
        self.assertIn("共 150 個", errors[-1])

    def test_one_file_with_thousands_of_problems_is_a_bounded_handful_of_lines(self):
        """B1: the unknown keys of one mapping are listed a few at a time and counted, not stored."""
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


# --------------------------------------------------------------------------- m2: cursors and task augmentation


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

    def test_task_augmentation_is_method_not_found_and_the_tool_does_not_run(self):
        for task in ({"ttl": 60000}, {}, None):
            with self.subTest(task=task):
                error = self.assert_error(self.server.request(
                    "tools/call", {"name": "list_templates", "arguments": {}, "task": task}), -32601)
                self.assertIn("task", error["message"])
        server = M.SeedServer(REPO)
        self.addCleanup(server.close)
        server.initialized = True
        ran = []
        server.tools["counted"] = M.Tool(
            name="counted", description="test only", input_schema=M.input_schema({}),
            output_schema=M.output_schema({}), empty={"ok": False},
            handler=lambda args: (ran.append(1) or {"ok": True}, "ran"))
        message = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                   "params": {"name": "counted", "arguments": {}, "task": {"ttl": 1}}}
        self.assertEqual(server.process(json.dumps(message).encode())["error"]["code"], -32601)
        self.assertEqual(ran, [])
        del message["params"]["task"]
        self.assertIn("result", server.process(json.dumps(message).encode()))
        self.assertEqual(ran, [1])

    def test_a_plain_call_is_unaffected(self):
        self.assert_ok(self.server.call_tool("list_templates"))
        self.assert_ok(self.server.call_tool("get_template", {"name": "quest.md"}))


# --------------------------------------------------------------------------- m3: the platform is checked first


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


# --------------------------------------------------------------------------- m5: SIGTERM and the scratch directory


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
        patcher = mock.patch.object(tempfile, "tempdir", str(self.spool))
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.assert_quiescent)

    def assert_quiescent(self):
        self.assertEqual((M._critical, M._pending), (0, None), "the deferral state leaked")

    def assert_spool_empty(self):
        self.assertEqual(sorted(p.name for p in self.spool.iterdir()), [], "the scratch directory leaked")

    def test_a_signal_while_the_directory_is_being_created_still_ends_with_it_removed(self):
        real = tempfile.mkdtemp

        def mkdtemp_then_signal(*args, **kwargs):
            path = real(*args, **kwargs)
            signal.raise_signal(signal.SIGTERM)          # the directory exists, nothing owns it yet
            return path

        with mock.patch.object(tempfile, "mkdtemp", mkdtemp_then_signal):
            with self.assertRaises(M.TerminationSignal) as caught:
                with M.private_tempdir():
                    self.fail("the body ran although the signal had already arrived")
        self.assertEqual(caught.exception.code, 128 + signal.SIGTERM)
        self.assert_spool_empty()

    def test_a_signal_while_the_directory_is_being_removed_waits_for_the_removal(self):
        real = shutil.rmtree

        def signal_then_remove(path, *args, **kwargs):
            signal.raise_signal(signal.SIGTERM)          # in the middle of cleanup
            return real(path, *args, **kwargs)

        with mock.patch.object(shutil, "rmtree", signal_then_remove):
            with self.assertRaises(M.TerminationSignal):
                with M.private_tempdir() as base:
                    (base / "file").write_text("x", encoding="utf-8")
        self.assert_spool_empty()

    def test_a_signal_in_the_body_unwinds_immediately_and_cleans_up(self):
        with self.assertRaises(M.TerminationSignal):
            with M.private_tempdir() as base:
                (base / "file").write_text("x", encoding="utf-8")
                signal.raise_signal(signal.SIGTERM)
                self.fail("the signal should have interrupted the body")
        self.assert_spool_empty()

    def test_every_other_way_out_cleans_up_and_resets_the_state(self):
        with M.private_tempdir() as base:
            self.assertTrue(base.is_dir())
        self.assert_spool_empty()
        with self.assertRaises(RuntimeError):
            with M.private_tempdir():
                raise RuntimeError("body failed")
        self.assert_spool_empty()
        with self.assertRaises(M.ToolError):
            with M.private_tempdir():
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
        with mock.patch.object(tempfile, "tempdir", str(Path(self.tmp) / "nowhere" / "at" / "all")):
            with self.assertRaises(M.ToolError) as caught:
                with M.private_tempdir():
                    self.fail("no directory could have been created")
            self.assertIn("TMPDIR", str(caught.exception))
            server = M.SeedServer(REPO)
            self.addCleanup(server.close)
            result = call(server, "validate_zone_files", files=MINIMAL_FILES, world_pack=MINIMAL_WORLD)
            self.assertTrue(result["isError"])
            self.assertIn("cannot create the private temporary directory", result["content"][0]["text"])

    def test_a_removal_that_fails_is_reported_on_stderr_and_does_not_hide_the_result(self):
        real_cleanup = tempfile.TemporaryDirectory.cleanup

        def failing_cleanup(holder):
            real_cleanup(holder)                         # (the directory really goes; only the report is staged)
            raise OSError(13, "Permission denied")

        with mock.patch.object(tempfile.TemporaryDirectory, "cleanup", failing_cleanup), \
                mock.patch.object(sys, "stderr", io.StringIO()) as err:
            with M.private_tempdir() as base:
                self.assertTrue(base.is_dir())
        self.assertIn("could not remove", err.getvalue())
        self.assertIn("Permission denied", err.getvalue())
        self.assert_spool_empty()


class TestSigtermLifecycle(unittest.TestCase):
    """A real SIGTERM, delivered once the server has reached an observable point (not after a sleep)."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-term2-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.spool = Path(self.tmp) / "spool"
        self.spool.mkdir()
        self.root = Path(self.tmp) / "root"
        self.root.mkdir()

    def wait_for(self, predicate, what: str, timeout: float = 30.0) -> None:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if predicate():
                return
            time.sleep(0.002)
        self.fail(f"timed out waiting for {what}")

    def heavy_files(self) -> dict:
        files = {"environment.yaml": (
            "atmosphere:\n  temperature_c: 17\n  weather_cycle: [" + ", ".join(["a"] * 40_000) + "]\n"
            "hearing:\n  layers: [x]\ntouch:\n  ground_materials: [y]\nsmell:\n  primary_notes: [z]\n")}
        for index in range(6):
            files[f"quests/q-{index}.md"] = (
                "---\nquest_id: q\nprerequisites: [" + ", ".join(["p"] * 8000) + "]\n---\n# q\n")
        return files

    def test_sigterm_during_validation_exits_143_with_nothing_left_behind(self):
        server = Server(self.root, env={"TMPDIR": str(self.spool)})
        self.addCleanup(server.close)
        server.send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "validate_zone_files",
                                "arguments": {"files": self.heavy_files(), "world_pack": MINIMAL_WORLD}}})
        # The observable event: the last file of the request is on disk, so the validator is next.
        self.wait_for(lambda: any(self.spool.glob("seed-mcp-*/zones/zone/quests/q-5.md")),
                      "the request to reach the validator")
        self.assertEqual(len(server.raw), server.consumed, "the call finished before SIGTERM could arrive")
        started = time.monotonic()
        code = server.terminate()
        self.assertLess(time.monotonic() - started, 15.0)
        self.assertEqual(code, 128 + signal.SIGTERM)
        for line in server.raw:
            message = json.loads(line.decode("utf-8"))
            self.assertEqual(message.get("jsonrpc"), "2.0")
        self.assertEqual(len(server.raw), server.consumed, "a terminated call must not answer")
        self.assertEqual(sorted(p.name for p in self.spool.iterdir()), [], "the scratch directory was left behind")

    def test_sigterm_during_a_snapshot_cleans_up_as_well(self):
        pack = self.root / "pack"
        zone_on_disk(pack)
        for index in range(1500):
            (pack / "zones" / "zone-a" / "quests").mkdir(exist_ok=True)
            (pack / "zones" / "zone-a" / "quests" / f"q-{index:04d}.md").write_text(
                f'---\nquest_id: "q-{index}"\nprerequisites: [' + ", ".join(["p"] * 400) + "]\n---\n# q\n",
                encoding="utf-8")
        server = Server(self.root, env={"TMPDIR": str(self.spool)})
        self.addCleanup(server.close)
        server.send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "audit_pack", "arguments": {"path": "pack"}}})
        self.wait_for(lambda: any(self.spool.glob("seed-mcp-*/pack/zones")), "the snapshot to start")
        code = server.terminate()
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.assertEqual(len(server.raw), server.consumed)
        self.assertEqual(sorted(p.name for p in self.spool.iterdir()), [])


# --------------------------------------------------------------------------- B2 / M1 through the transport


class TestFlagAnalysisOverTheTransport(ServerTestCase):
    """The reviewer's shapes, end to end: no -32603, bounded diagnostics, bounded time."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-flags-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def quest(self, rules: str) -> str:
        return ('---\nquest_id: "q-x"\ntitle: "T"\nzone_id: "zone-x"\nflag_rules:\n' + rules + "---\n\n# Q\n")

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
        result = self.validate({"quests/q-x.md": self.quest(self.chain(M.LIMITS.max_flags))})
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
        result = self.validate({"quests/q-x.md": self.quest("".join(rows))})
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
                             "與專案規格（Spec B）的差異", f"最多 {M.MAX_BATCH_ITEMS} 則")
        self.assertNotIn("只支援一部分", self.text)
        self.assertNotIn("批次陣列不收", self.text)

    def test_error_ids_are_documented_per_version(self):
        self.assert_mentions("2025-11-25", "省略 `id` 成員", '"id": null', "id?: string | number")

    def test_id_types_are_described_correctly(self):
        self.assertIn("id", self.text)
        for phrase in ("字串", "整數"):
            self.assertIn(phrase, self.text)
        self.assertNotIn("JSON-RPC 允許的 `null`、布林、浮點數", self.text)

    def test_cursor_and_task_behaviour_is_documented_with_the_spec_nuance(self):
        self.assert_mentions("`cursor`", "-32602", "`params.task`", "-32601", "MUST 照一般請求處理", "SHOULD")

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

    def test_yaml_tag_policy_is_documented_in_both_readmes(self):
        for text in (self.text, self.runtime_text):
            for tag in ("!!str", "!!int", "!!float", "!!bool", "!!null", "!!seq", "!!map", "!!timestamp"):
                self.assertIn(tag, text, tag)
        self.assertIn("!!int ''", self.text)
        self.assertIn("20,000", self.runtime_text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
