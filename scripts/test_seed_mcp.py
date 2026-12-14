#!/usr/bin/env python3
"""
Offline tests for scripts/seed_mcp.py (no network, no model, no external service).

The server is spawned as a subprocess and spoken to over its stdin/stdout pipes with
newline-delimited JSON-RPC 2.0, which is exactly what an MCP client does.

    python3 scripts/test_seed_mcp.py
"""

from __future__ import annotations

import json
import io
import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
REPO = HERE.parent
SERVER = HERE / "seed_mcp.py"
EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
EXAMPLE_ZONE = "zones/zone-001"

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


# --------------------------------------------------------------------------- harness


class Server:
    """One `python scripts/seed_mcp.py --root <root>` subprocess speaking JSON-RPC over pipes."""

    def __init__(self, root: Path, env: dict | None = None):
        self.raw: list[bytes] = []
        self.stderr_chunks: list[bytes] = []
        self.consumed = 0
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

    def request(self, method: str, params: dict | None = None, req_id=1) -> dict:
        message = {"jsonrpc": "2.0", "id": req_id, "method": method}
        if params is not None:
            message["params"] = params
        self.send(message)
        return self.read()

    def call_tool(self, name: str, arguments: dict | None = None, req_id=1) -> dict:
        response = self.request("tools/call", {"name": name, "arguments": arguments or {}}, req_id)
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
            return self.proc.wait(timeout=10)
        finally:
            self._out.join(timeout=5)
            self._err.join(timeout=5)


class ServerTestCase(unittest.TestCase):
    root: Path | None = None
    server_env: dict | None = None

    def start(self, root: Path | None = None) -> Server:
        self.server = Server(Path(root or self.root), self.server_env)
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


# --------------------------------------------------------------------------- unit helpers


class TestHelpers(unittest.TestCase):
    def test_clip_text_keeps_short_text(self):
        text, truncated = M.clip_text("hello")
        self.assertEqual(text, "hello")
        self.assertFalse(truncated)

    def test_clip_text_truncates_with_marker(self):
        text, truncated = M.clip_text("a" * (M.MAX_TEXT_BYTES + 10))
        self.assertTrue(truncated)
        self.assertTrue(text.endswith(M.TRUNCATION_MARKER))
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_TEXT_BYTES)

    def test_clip_text_respects_character_boundaries(self):
        text, truncated = M.clip_text("霧" * (M.MAX_TEXT_BYTES // 3 + 10))
        self.assertTrue(truncated)
        text.encode("utf-8")                                  # decodes cleanly

    def test_cap_errors_reports_what_was_left_out(self):
        errors = [f"e{i}" for i in range(10)]
        self.assertEqual(M.cap_errors(errors, 3)[:3], ["e0", "e1", "e2"])
        self.assertEqual(len(M.cap_errors(errors, 3)), 4)
        self.assertIn("7", M.cap_errors(errors, 3)[-1])
        self.assertIn("10", M.cap_errors(errors, 3)[-1])
        self.assertEqual(M.cap_errors(errors[:2], 3), errors[:2])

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

    def test_zone_file_allowlist(self):
        allowed = ["README.md", "environment.yaml", "npcs/npc-a.md", "quests/q-1.md", "npcs/a.md"]
        refused = ["personas/p.md", "world-pack.yaml", "npcs/Bad.md", "npcs/a b.md",
                   "npcs/a/b.md", "npcs/.md", "npcs/" + "a" * 65 + ".md", "npcs/npc-a.txt",
                   "../README.md", "/README.md"]
        for value in allowed:
            self.assertIsNotNone(M.ZONE_FILE_RE.match(value), value)
        for value in refused:
            self.assertIsNone(M.ZONE_FILE_RE.match(value), value)

    def test_tool_registry_shape(self):
        server = M.SeedServer(Path(REPO))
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
        server = M.SeedServer(Path(REPO))
        enum = server.tools["nexus_convert"].input_schema["properties"]["target_profile"]["enum"]
        self.assertEqual(enum, ["ballistic_frontier", "floating_tower_melee", "winged_fantasy_realm"])

    def test_avatar_schema_matches_the_handler_limits(self):
        server = M.SeedServer(Path(REPO))
        avatar = server.tools["nexus_convert"].input_schema["properties"]["avatar"]["properties"]
        self.assertEqual(avatar["combat_level_normalized"]["maximum"], 1000)
        self.assertEqual(avatar["skills"]["additionalProperties"]["maximum"], 1000)
        self.assertEqual(avatar["titles"]["items"]["minLength"], 1)
        self.assertEqual(avatar["height_m"]["maximum"], 10)
        self.assertEqual(avatar["exclusive_items_count"]["minimum"], 0)


# --------------------------------------------------------------------------- protocol


class TestProtocol(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-proto-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = Path(self.tmp)
        self.start()

    def test_initialize_negotiates_supported_version(self):
        for version in M.SUPPORTED_PROTOCOL_VERSIONS:
            response = self.server.request("initialize", {"protocolVersion": version,
                                                          "capabilities": {},
                                                          "clientInfo": {"name": "test", "version": "1"}}, 1)
            result = response["result"]
            self.assertEqual(result["protocolVersion"], version)
            self.assertEqual(result["capabilities"], {"tools": {"listChanged": False}})
            self.assertEqual(result["serverInfo"]["name"], "the-seed")
            self.assertEqual(result["serverInfo"]["version"], M.SERVER_VERSION)
            self.assertIsInstance(result["instructions"], str)

    def test_initialize_falls_back_to_newest(self):
        result = self.server.request("initialize", {"protocolVersion": "1999-01-01"})["result"]
        self.assertEqual(result["protocolVersion"], M.SUPPORTED_PROTOCOL_VERSIONS[0])

    def test_initialize_without_params(self):
        result = self.server.request("initialize")["result"]
        self.assertEqual(result["protocolVersion"], M.SUPPORTED_PROTOCOL_VERSIONS[0])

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

    def test_tools_list_schemas(self):
        tools = self.server.request("tools/list")["result"]["tools"]
        self.assertEqual(sorted(tool["name"] for tool in tools), TOOL_NAMES)
        for tool in tools:
            self.assertTrue(tool["description"].strip(), tool["name"])
            self.assertIs(tool["inputSchema"]["additionalProperties"], False, tool["name"])
            self.assertIs(tool["outputSchema"]["additionalProperties"], False, tool["name"])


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

    def test_audit_pack_missing_dir(self):
        self.assert_is_error(self.server.call_tool("audit_pack", {"path": "nope"}))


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
        for bad in ("nope.md", "../README.md", "templates/quest.md", "/etc/passwd", ""):
            self.assert_is_error(self.server.call_tool("get_template", {"name": bad}))

    def test_get_spec_every_allowlisted_name(self):
        for name, path in M.SPECS.items():
            structured = self.assert_ok(self.server.call_tool("get_spec", {"name": name}))
            self.assertEqual(structured["path"], path)
            self.assertGreater(structured["bytes"], 0)
            self.assertFalse(structured["truncated"])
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
                    "environment.yaml/../x.md"):
            result = self.server.call_tool("validate_zone_files", {"files": {**MINIMAL_FILES, rel: "x"}})
            self.assert_is_error(result)

        self.assert_is_error(self.server.call_tool("validate_zone_files", {"files": {}}))
        self.assert_is_error(self.server.call_tool("validate_zone_files", {"files": {"README.md": 1}}))

    def test_validate_zone_files_rejects_too_much_input_in_total(self):
        per_file = M.MAX_TOTAL_BYTES // 4 + 1024
        self.assertLess(per_file, M.MAX_FILE_BYTES)
        files = {"README.md": "a" * per_file, "environment.yaml": "a" * per_file,
                 "npcs/npc-a.md": "a" * per_file, "quests/q-a.md": "a" * per_file}
        self.assertGreater(sum(len(v) for v in files.values()), M.MAX_TOTAL_BYTES)
        self.assertLess(sum(len(v) for v in files.values()), M.MAX_REQUEST_BYTES)
        text = self.assert_is_error(self.server.call_tool("validate_zone_files", {"files": files}))
        self.assertIn(str(M.MAX_TOTAL_BYTES), text)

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
        self.assertLessEqual(len(result["content"][0]["text"].encode("utf-8")), M.MAX_TEXT_BYTES)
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

    def test_scaffold_files_are_readable_from_the_text_block(self):
        result = self.server.call_tool("scaffold_zone", {"zone_id": "zone-text", "name": "文字谷地"})
        structured = self.assert_ok(result)
        text = result["content"][0]["text"]
        start = text.index("```json\n") + len("```json\n")
        end = text.rindex("\n```")
        rebuilt = json.loads(text[start:end])
        self.assertEqual(rebuilt["files"], structured["files"])
        self.assertEqual(rebuilt["world_pack"], structured["world_pack"])
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_TEXT_BYTES)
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

    def test_audit_report_is_truncated_with_a_marker(self):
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
        self.assertTrue(text.endswith(M.TRUNCATION_MARKER), text[-80:])
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_TEXT_BYTES)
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

    def test_audit_pack_discards_a_report_when_the_target_changed(self):
        pack = self.root / "pack"
        pack.mkdir()
        (pack / "world-pack.yaml").write_text(MINIMAL_WORLD, encoding="utf-8")
        server = M.SeedServer(self.root)
        outside = Path(self.tmp) / "outside"
        outside.mkdir()

        def swap_and_audit(target, strict=False, max_zones=None):
            shutil.rmtree(target)
            os.symlink(outside, target)
            return "# report\n## ✓ zones/zone-001", 0

        with mock.patch.object(M.runtime, "run_audit", swap_and_audit):
            with self.assertRaises(M.ToolError) as caught:
                server.tool_audit_pack({"path": "pack"})
        self.assertIn("changed", str(caught.exception))

    def test_tool_text_is_truncated_with_a_marker(self):
        server = M.SeedServer(self.root)
        big = "x" * (M.MAX_TEXT_BYTES + 4096)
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
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_TEXT_BYTES)

    def test_spec_and_template_text_is_capped_once(self):
        self.assertLessEqual(2 * M.MAX_DUPLICATED_TEXT_BYTES, M.MAX_TEXT_BYTES)
        server = M.SeedServer(self.root)
        for tool, args in (("get_spec", {"name": "KERNEL_SPEC"}),
                           ("get_template", {"name": "world-pack.yaml"})):
            response = server.process(json.dumps(
                {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
                 "params": {"name": tool, "arguments": args}}).encode("utf-8"))
            result = response["result"]
            self.assertEqual(result["structuredContent"]["text"], result["content"][0]["text"])
            self.assertLessEqual(len(M.encode_message(response)), M.MAX_TEXT_BYTES, tool)

    def test_duplicated_text_is_clipped_once_per_copy(self):
        (self.root / "big-spec.md").write_text("x" * (M.MAX_TEXT_BYTES * 2), encoding="utf-8")
        server = M.SeedServer(self.root)
        with mock.patch.object(M, "REPO_DIR", self.root), \
                mock.patch.dict(M.SPECS, {"BIG_SPEC": "big-spec.md"}):
            structured, text = server.tool_get_spec({"name": "BIG_SPEC"})
        self.assertTrue(structured["truncated"])
        self.assertEqual(structured["text"], text)
        self.assertLessEqual(len(text.encode("utf-8")), M.MAX_DUPLICATED_TEXT_BYTES)
        self.assertLessEqual(len(M.encode_message(
            {"content": [{"type": "text", "text": text}], "structuredContent": structured})),
            M.MAX_TEXT_BYTES + 1024)

    def test_unexpected_handler_error_is_reported_and_serving_continues(self):
        server = M.SeedServer(self.root)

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
        avatar = {"avatar_id": "a", "display_name": "b", "origin_world": "c",
                  "skills": {"one_handed_sword": 920}}
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": avatar, "target_profile": "no_such_world"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {**avatar, "skills": {"x": 1.5}}, "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {**avatar, "extra": 1}, "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": {"avatar_id": "a"}, "target_profile": "ballistic_frontier"}))
        self.assert_is_error(self.server.call_tool(
            "nexus_convert", {"avatar": [], "target_profile": "ballistic_frontier"}))


# --------------------------------------------------------------------------- trust boundary


class TestSymlinkBoundary(ServerTestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="seed-mcp-symlink-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        base = Path(self.tmp)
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

    def test_audit_refuses_symlinked_root(self):
        text = self.assert_is_error(self.server.call_tool("audit_pack", {"path": "escape"}))
        self.assertIn("symlink", text)

    def test_valid_zone_still_works_next_to_a_symlink(self):
        summary = self.assert_ok(self.server.call_tool("validate_zone", {"path": EXAMPLE_ZONE}))
        self.assertTrue(summary["ok"], summary["errors"])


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

    def test_temp_dir_is_removed_when_the_loader_raises_inside_the_block(self):
        server = M.SeedServer(self.root)

        def boom(*_args, **_kwargs):
            raise RuntimeError("loader exploded")

        server.load_zone = boom
        with mock.patch.object(tempfile, "tempdir", str(self.tmpdir)):
            with self.assertRaises(RuntimeError):
                server.tool_validate_zone_files({"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})
        self.assert_spool_empty()

    def test_temp_dir_is_removed_when_a_signal_exception_unwinds_the_call(self):
        server = M.SeedServer(self.root)

        def interrupted(*_args, **_kwargs):
            raise SystemExit(128 + signal.SIGTERM)

        server.load_zone = interrupted
        with mock.patch.object(tempfile, "tempdir", str(self.tmpdir)):
            with self.assertRaises(SystemExit):
                server.tool_validate_zone_files({"files": MINIMAL_FILES, "world_pack": MINIMAL_WORLD})
        self.assert_spool_empty()

    def test_sigterm_stops_the_server_without_extra_output(self):
        server = Server(self.root)
        self.addCleanup(server.close)
        self.assertEqual(server.request("ping")["result"], {})
        self.assertEqual(server.terminate(), 128 + signal.SIGTERM)
        self.assert_protocol_only(server)
        self.assertEqual(len(server.raw), server.consumed)


if __name__ == "__main__":
    unittest.main(verbosity=2)
