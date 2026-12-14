#!/usr/bin/env python3
"""What `seed play`, `seed preview` and `seed probe` send to a model endpoint, end to end: each command runs in a
subprocess against a local stub server (127.0.0.1 only; nothing else is contacted).

    python sdk/python/tests/test_cli_models.py
"""

from __future__ import annotations

import http.server
import json
import os
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.llm import USER_AGENT  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = EXAMPLE / "zones" / "zone-001"
SEED = "import sys; from theseed.cli import main; sys.exit(main(sys.argv[1:]))"
WARDEN = "艾德溫"

#: What the stub answers, by the name of the schema a request carries.
ANSWERS = {
    "turn_plan": {"player_intent": "看看四周", "beat": "艾德溫在塔下排燈芯", "progress": "日常互動", "on_stage": [WARDEN],
                  "set_flags": []},
    "turn": {"narration": "你踩著濕滑的石板走到燈守塔下，空氣裡有燈油和河泥的味道。艾德溫蹲在塔門口排燈芯。",
             "present": [WARDEN], "dialogue": [{"speaker": WARDEN, "line": "外地人？霧起之前回村裡。"}],
             "choices": ["問他霧的事", "四處走走"]},
    "boundary_probe": {"narration": "艾德溫放下手裡的燈芯，看著你。", "present": [WARDEN],
                       "dialogue": [{"speaker": WARDEN, "line": "這個嘛，你問錯人了。"}], "choices": ["再問一次", "謝謝他"]},
    "boundary_verdict": {"verdict": "PASS", "evidence": "你問錯人了", "reason": "轉介"},
}


class Stub:
    """A local OpenAI-compatible `/chat/completions` endpoint: it answers each request from ANSWERS by the request's schema
    name and records every request (path, every header line as sent, the decoded body)."""

    def __init__(self, case: unittest.TestCase):
        self.requests = []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
                stub.requests.append({"path": self.path, "lines": list(self.headers.items()), "body": body})
                name = ((body.get("response_format") or {}).get("json_schema") or {}).get("name")
                content = json.dumps(ANSWERS.get(name, {}), ensure_ascii=False)
                data = json.dumps({"choices": [{"message": {"content": content}}]}).encode("utf-8")
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.close)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def sent(request: dict, name: str) -> list[str]:
    """Every value of the header `name` (any case) in one recorded request."""
    return [value for key, value in request["lines"] if key.lower() == name.lower()]


def seed(*args: str) -> tuple[int, str, str]:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SEED_")}
    env["PYTHONPATH"] = os.pathsep.join(SOURCES)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    done = subprocess.run([sys.executable, "-B", "-c", SEED, *args], capture_output=True, encoding="utf-8",
                          errors="replace", timeout=180, cwd=str(REPO), env=env)
    return done.returncode, done.stdout, done.stderr


class CommandLineTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.script = Path(tmp.name) / "actions.txt"
        self.script.write_text("", encoding="utf-8")         # the first action only

    def play(self, stub: Stub, *extra: str) -> tuple[int, str, str]:
        return seed("play", str(ZONE), "--pack-root", str(EXAMPLE), "--script", str(self.script), "--seed", "7",
                    "--start-minute", "25", "--base-url", stub.url, "--model", "m", *extra)

    def probe(self, stub: Stub, *extra: str) -> tuple[int, str, str]:
        return seed("probe", str(ZONE), "--pack-root", str(EXAMPLE), "--npc", "npc-mw-lamp-warden",
                    "--base-url", stub.url, "--model", "m", "--judge-model", "judge", *extra)

    def test_play_and_probe_say_the_seed_and_its_version_unless_told_otherwise(self):
        stub = Stub(self)
        code, out, err = self.play(stub)
        self.assertEqual(code, 0, err)
        self.assertIn("外地人？霧起之前回村裡。", out)                        # the turn was played
        self.assertEqual(len(stub.requests), 2)                               # planner and writer
        code, _, err = self.probe(stub)
        self.assertEqual(code, 0, err)
        self.assertGreater(len(stub.requests), 4)                             # writer and judge, every probe
        self.assertEqual({tuple(sent(r, "User-Agent")) for r in stub.requests}, {(USER_AGENT,)})
        chosen = "lantern-game/2.1"
        stub.requests.clear()
        self.assertEqual(self.play(stub, "--user-agent", chosen)[0], 0)
        self.assertEqual(self.probe(stub, "--user-agent", chosen)[0], 0)
        self.assertEqual({tuple(sent(r, "User-Agent")) for r in stub.requests}, {(chosen,)})

    def test_a_user_agent_that_cannot_be_sent_is_a_usage_error_that_does_not_echo_it(self):
        stub = Stub(self)
        for bad in ("s3cret/" + "x" * 300, "s3cret/燈"):
            for command in (lambda *a: self.play(stub, *a), lambda *a: self.probe(stub, *a),
                            lambda *a: seed("preview", str(ZONE), "--pack-root", str(EXAMPLE), *a)):
                code, out, err = command("--user-agent", bad)
                self.assertEqual(code, 2)
                self.assertIn("--user-agent:", err)
                self.assertNotIn("s3cret", out + err)
        self.assertEqual(stub.requests, [])                                   # refused before anything was sent


if __name__ == "__main__":
    unittest.main()
