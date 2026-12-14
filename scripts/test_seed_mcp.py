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
import threading
import time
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
            message = json.loads(text)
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
        self.assertEqual(M.cap_errors(errors, 3)[:3], ["e0", "e1", "e2"])
        self.assertEqual(len(M.cap_errors(errors, 3)), 4)
        self.assertIn("7", M.cap_errors(errors, 3)[-1])
        self.assertIn("10", M.cap_errors(errors, 3)[-1])
        self.assertEqual(M.cap_errors(errors[:2], 3), errors[:2])

    def test_cap_errors_also_respects_a_byte_budget(self):
        errors = ["e" * 100 for _ in range(100)]
        kept = M.cap_errors(errors, 200, 500)
        self.assertLessEqual(sum(len(e.encode()) for e in kept), 500 + 200)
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
        self.assertIsNone(response["id"])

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
        self.assertIsNone(response["id"])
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
        keys = "".join(f"k{i}: 1\n" for i in range(M.MAX_ERRORS * 20))
        (zone / "README.md").write_text(
            f'---\nzone_id: "zone-wide"\nname: "W"\n{keys}---\n\n# W\n', encoding="utf-8")
        result = self.server.call_tool("validate_zone", {"path": "zones/zone-wide"})
        self.assert_is_error(result)
        errors = result["structuredContent"]["errors"]
        self.assertLessEqual(len(errors), M.MAX_ERRORS + 1)
        self.assertIn("未列出", errors[-1])
        self.assertRegex(errors[-1], r"共 4\d{3} 個")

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

    def test_audit_report_is_truncated_with_a_marker_and_keeps_the_count(self):
        zone = self.root / "zones" / "zone-huge"
        (zone / "npcs").mkdir(parents=True, exist_ok=True)
        (self.root / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        (zone / "environment.yaml").write_text(MINIMAL_FILES["environment.yaml"], encoding="utf-8")
        keys = "".join(f"key_number_{i}: 1\n" for i in range(6000))
        (zone / "README.md").write_text(
            f'---\nzone_id: "zone-huge"\nname: "H"\n{keys}---\n\n# H\n', encoding="utf-8")
        result = self.server.call_tool("audit_pack", {"path": "."})
        self.assert_is_error(result)
        text = result["content"][0]["text"]
        self.assertTrue(text.startswith("（報告已截斷；完整報告共 1 個失敗區塊）"), text[:80])
        self.assertIn("✗ zones/zone-huge", text)
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_RESULT_TEXT_BYTES + 128)
        self.assertEqual(result["structuredContent"]["exit_status"], 1)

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
            structured, text = server.tool_audit_pack({"path": "."})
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
            structured, text = server.tool_audit_pack({"path": "."})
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
        (self.root / "big-spec.md").write_text("x" * (M.MAX_RESULT_BYTES * 2), encoding="utf-8")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "REPO_DIR", self.root), \
                mock.patch.dict(M.SPECS, {"BIG_SPEC": "big-spec.md"}):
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
        os.symlink(self.outside / "world-pack.yaml", self.root / "zones" / "linked.yaml")
        result = self.server.call_tool("audit_pack", {"path": "."})
        self.assert_is_error(result)
        self.assertIn("symlink", result["content"][0]["text"])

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
        repo = self.base / "repo"
        (repo / "specs").mkdir(parents=True)
        (self.base / "secret.md").write_text("secret", encoding="utf-8")
        os.symlink(self.base / "secret.md", repo / "specs" / "linked.md")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "REPO_DIR", repo), mock.patch.dict(M.SPECS, {"LINKED": "specs/linked.md"}):
            with self.assertRaises(M.ToolError) as caught:
                server.tool_get_spec({"name": "LINKED"})
        self.assertIn("symlink", str(caught.exception))

    def test_a_symlinked_templates_directory_is_refused(self):
        repo = self.base / "repo2"
        repo.mkdir()
        os.symlink(REPO / "templates", repo / "templates")
        with mock.patch.object(M, "REPO_DIR", repo):
            with self.assertRaises(M.ToolError):
                M.template_names()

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
                server.load_zone(self.root)
        # a SystemExit from the runtime is still an ordinary tool error
        with mock.patch.object(M.runtime, "load_zone", side_effect=SystemExit("outside the root")):
            with self.assertRaises(M.ToolError):
                server.load_zone(self.root)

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

    def test_sigterm_during_a_runtime_call_exits_143_cleanly(self):
        """A termination request lands inside the validator, not between two requests."""
        spool = self.tmpdir
        server = Server(self.root, env={"TMPDIR": str(spool)})
        self.addCleanup(server.close)
        self.assertEqual(len(server.raw), server.consumed)      # only the handshake was answered
        files = {"environment.yaml": (
            "atmosphere:\n  temperature_c: 17\n  weather_cycle: ["
            + ", ".join(["a"] * 40_000) + "]\n"
            "hearing:\n  layers: [x]\ntouch:\n  ground_materials: [y]\n"
            "smell:\n  primary_notes: [z]\n")}
        for index in range(6):
            files[f"quests/q-{index}.md"] = (
                "---\nquest_id: q\nprerequisites: [" + ", ".join(["p"] * 8000) + "]\n---\n# q\n")
        server.send({"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                     "params": {"name": "validate_zone_files",
                                "arguments": {"files": files, "world_pack": MINIMAL_WORLD}}})
        time.sleep(0.15)
        self.assertEqual(len(server.raw), server.consumed,
                         "the call should still be running when SIGTERM arrives")
        started = time.monotonic()
        code = server.terminate()
        self.assertLess(time.monotonic() - started, 15.0)
        self.assertEqual(code, 128 + signal.SIGTERM)
        self.assert_protocol_lines(server)
        self.assertEqual(len(server.raw), server.consumed, "a terminated call must not answer")
        left = sorted(p.name for p in spool.iterdir())
        self.assertEqual(left, [], f"temp dir was not cleaned up after SIGTERM: {left}")

    def assert_protocol_lines(self, server: Server) -> None:
        for line in server.raw:
            message = json.loads(line.decode("utf-8"))
            self.assertEqual(message.get("jsonrpc"), "2.0")
            self.assertIn("result" if "result" in message else "error", message)


# --------------------------------------------------------------------------- docs


class TestDocumentation(unittest.TestCase):
    """docs/MCP.md has to describe what the code actually does (m2, m5)."""

    def setUp(self):
        self.text = (REPO / "docs" / "MCP.md").read_text(encoding="utf-8")

    def test_march_version_is_described_as_partial(self):
        self.assertIn("2025-03-26", self.text)
        self.assertTrue(any(word in self.text for word in ("部分", "partial")),
                        "March 2025 support has to be documented as partial")

    def test_id_types_are_described_correctly(self):
        self.assertIn("id", self.text)
        for phrase in ("字串", "整數"):
            self.assertIn(phrase, self.text)
        self.assertNotIn("JSON-RPC 允許的 `null`、布林、浮點數", self.text)

    def test_the_flag_normalization_is_documented(self):
        self.assertIn("z_", self.text)
        self.assertIn("_intro_done", self.text)

    def test_the_result_budget_and_audit_status_are_documented(self):
        self.assertIn("256 KiB", self.text)
        self.assertIn("exit_status", self.text)


if __name__ == "__main__":
    unittest.main(verbosity=2)
