#!/usr/bin/env python3
"""What `seed play`, `seed preview` and `seed probe` send to a model endpoint, end to end: each command runs in a
subprocess against a local stub server (127.0.0.1 only; nothing else is contacted).

    python sdk/python/tests/test_cli_models.py
"""

from __future__ import annotations

import contextlib
import http.server
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.cli import commands, runtime  # noqa: E402
from theseed.llm import (CAPABILITIES, USER_AGENT, DecisionHTTP, ModelSet, OpenAIEmbedding,  # noqa: E402
                         TextBackedDecision, TypedQuestionsHTTP)

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = EXAMPLE / "zones" / "zone-001"
SEED = "import sys; from theseed.cli import main; sys.exit(main(sys.argv[1:]))"
WARDEN = "艾德溫"
UUID4 = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")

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

    def test_extra_headers_and_one_session_id_per_session(self):
        stub = Stub(self)
        options = ("--header", "X-Example-Session={session}", "--header", "X-Tenant=lamps-7")
        runs = [self.play(stub, *options), self.play(stub, *options)]
        plays = [stub.requests[:2], stub.requests[2:]]
        runs.append(self.probe(stub, *options))
        probe = stub.requests[4:]
        for code, out, err in runs:
            self.assertEqual(code, 0, err)
        self.assertEqual([len(p) for p in plays], [2, 2])
        self.assertEqual({r["body"]["model"] for r in probe}, {"m", "judge"})      # writer and judge alike
        self.assertTrue(all(sent(r, "X-Tenant") == ["lamps-7"] for r in stub.requests))
        ids = [{sent(r, "X-Example-Session")[0] for r in requests} for requests in (*plays, probe)]
        self.assertEqual([len(found) for found in ids], [1, 1, 1])              # one id per session, one per probe run
        ids = [found.pop() for found in ids]
        self.assertEqual(len(set(ids)), 3)                                     # and a new one each time
        for session in ids:
            self.assertRegex(session, UUID4)
        shown = "".join(out + err for _, out, err in runs)
        self.assertIn("NPC 知識邊界試探報告", shown)
        for value in ("lamps-7", *ids):
            self.assertNotIn(value, shown)                                      # never printed, never in a report

    def test_header_options_go_over_the_models_file_and_stay_with_the_text_model(self):
        stub = Stub(self)
        models = self.script.parent / "models.json"
        models.write_text(json.dumps({"text": {"model": "m", "headers": {"X-Tenant": "from-file", "X-Kept": "kept"}},
                                      "decision": {"via": "text"}}), encoding="utf-8")
        code, _, err = self.play(stub, "--models", str(models), "--header", "x-tenant=from-option")
        self.assertEqual(code, 0, err)
        for request in stub.requests:
            self.assertEqual(sent(request, "X-Tenant"), ["from-option"])
            self.assertEqual(sent(request, "X-Kept"), ["kept"])

    def test_a_header_that_cannot_be_sent_is_a_usage_error_that_does_not_echo_it(self):
        stub = Stub(self)
        for bad in ("Authorization=Bearer s3cret", "s3cret", "X-A=s3cret/燈", "X-A= s3cret", "User-Agent=s3cret"):
            for command in (lambda *a: self.play(stub, *a), lambda *a: self.probe(stub, *a),
                            lambda *a: seed("preview", str(ZONE), "--pack-root", str(EXAMPLE), *a)):
                code, out, err = command("--header", bad)
                self.assertEqual(code, 2, bad)
                self.assertIn("--header:", err)
                self.assertNotIn("s3cret", out + err)
        self.assertEqual(stub.requests, [])


class CapabilityOptionTests(unittest.TestCase):
    """How `seed play`'s capability options become a ModelSet (in process: its parser and `capability_config`)."""

    def configure(self, *argv: str, models: dict | None = None) -> ModelSet:
        ap = commands.build_parser()
        with tempfile.TemporaryDirectory() as tmp:
            if models is not None:
                path = Path(tmp) / "models.json"
                path.write_text(json.dumps(models), encoding="utf-8")
                argv = (*argv, "--models", str(path))
            args = ap.parse_args(["play", str(ZONE), "--base-url", "http://127.0.0.1:9/v1", "--model", "m", *argv])
            config = runtime.capability_config(args, args.parser, {}, ())
        return ModelSet.from_config(config, environ={})

    def refused(self, *argv: str, models: dict | None = None) -> str:
        err = io.StringIO()
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(err):
            self.configure(*argv, models=models)
        self.assertEqual(caught.exception.code, 2)
        return err.getvalue()

    def test_a_decision_endpoint_is_a_typed_questions_service_at_that_url(self):
        url = "http://127.0.0.1:9/inference/v1/typed?region=2"
        models = self.configure("--decision-endpoint", url, "--decision-model", "judge-7")
        self.assertIsInstance(models.decision, TypedQuestionsHTTP)
        self.assertEqual((models.decision.endpoint.url(None), models.decision.model), (url, "judge-7"))
        elsewhere = {"decision": {"model": "d", "base_url": "http://h/v1"}}
        self.assertIn("--api-key-env", self.refused("--decision-endpoint", url, models=elsewhere))   # another host's key
        over_file = self.configure("--decision-endpoint", url, "--api-key-env", "SEED_LLM_API_KEY", models=elsewhere)
        self.assertIsInstance(over_file.decision, TypedQuestionsHTTP)                   # the option over the file's base_url
        self.assertIsInstance(self.configure("--decision-model", "d").decision, DecisionHTTP)
        self.assertIsInstance(self.configure("--decision-via-text").decision, TextBackedDecision)
        self.assertIn("do not go together", self.refused("--decision-endpoint", url, "--decision-base-url", url))
        self.assertIn("do not go together", self.refused("--decision-endpoint", url, "--decision-via-text"))
        with self.assertRaises(ValueError) as caught:                                    # run() reports it as a usage error
            self.configure("--decision-endpoint", url)
        self.assertIn("needs a model", str(caught.exception))

    def test_an_embedding_endpoint_is_its_whole_url(self):
        url = "http://127.0.0.1:9/inference/v2/vectors"
        models = self.configure("--embedding-endpoint", url, "--embedding-model", "vec", "--embedding-dimensions", "256")
        self.assertIsInstance(models.embedding, OpenAIEmbedding)
        self.assertEqual((models.embedding.endpoint.url(models.embedding.route), models.embedding.asked), (url, 256))
        under_base = self.configure("--embedding-model", "vec").embedding
        self.assertEqual(under_base.endpoint.url(under_base.route), "http://127.0.0.1:9/v1/embeddings")
        self.assertIn("do not go together", self.refused("--embedding-endpoint", url, "--embedding-base-url", url))


class Configured(unittest.TestCase):
    """`seed play`'s parser and `capability_config` in process, under an environment of the test's own (ENV, or `env`)."""

    ENV: dict = {}

    def configure(self, *argv: str, models: dict | None = None, env: dict | None = None):
        clean = {k: v for k, v in os.environ.items() if not k.startswith("SEED_")}
        with mock.patch.dict(os.environ, {**clean, **(self.ENV if env is None else env)}, clear=True):
            ap = commands.build_parser()
            with tempfile.TemporaryDirectory() as tmp:
                if models is not None:
                    path = Path(tmp) / "models.json"
                    path.write_text(json.dumps(models), encoding="utf-8")
                    argv = (*argv, "--models", str(path))
                args = ap.parse_args(["play", str(ZONE), *argv])
                config = runtime.capability_config(args, args.parser, None, ())
            return ModelSet.from_config(config, environ=dict(os.environ))

    def refused(self, *argv: str, models: dict | None = None, env: dict | None = None) -> str:
        err = io.StringIO()
        with self.assertRaises(SystemExit) as caught, contextlib.redirect_stderr(err):
            self.configure(*argv, models=models, env=env)
        self.assertEqual(caught.exception.code, 2)
        return err.getvalue()

    @staticmethod
    def text(models: ModelSet) -> tuple:
        endpoint = models.text.endpoint
        return endpoint.url("chat/completions"), models.text.model, endpoint.api_key, endpoint.header_names


class PrecedenceTests(Configured):
    """Explicit options, then the models file, then the environment's defaults; and a key variable the file names for a
    host never goes to another host unless the key for that one is named too."""

    FILE = {"text": {"model": "m-file", "base_url": "http://file.invalid:8001/v1", "api_key_env": "SEED_PRIVATE_KEY",
                     "headers": {"X-Tenant": "private-tenant"}}}
    ENV = {"SEED_LLM_BASE_URL": "http://stale.invalid:9/v1", "SEED_LLM_MODEL": "m-env", "SEED_PRIVATE_KEY": "private-key",
           "SEED_OTHER_KEY": "other-key", "SEED_SHARED_KEY": "shared-key", "SEED_LLM_API_KEY": "default-key"}

    def test_the_file_goes_over_the_environments_defaults(self):
        self.assertEqual(self.text(self.configure(models=self.FILE)),
                         ("http://file.invalid:8001/v1/chat/completions", "m-file", "private-key", ("X-Tenant",)))

    def test_another_host_on_the_command_line_needs_the_key_named_for_it(self):
        why = self.refused("--base-url", "http://other.invalid:9/v1", models=self.FILE)
        self.assertIn("--api-key-env", why)
        self.assertNotIn("private", why)
        moved = self.configure("--base-url", "http://other.invalid:9/v1", "--api-key-env", "SEED_OTHER_KEY",
                               models=self.FILE)
        self.assertEqual(self.text(moved), ("http://other.invalid:9/v1/chat/completions", "m-file", "other-key", ()))

    def test_the_same_host_elsewhere_keeps_the_key_and_the_headers(self):
        same = self.configure("--base-url", "http://file.invalid:8001/v2", "--model", "m-cli", models=self.FILE)
        self.assertEqual(self.text(same), ("http://file.invalid:8001/v2/chat/completions", "m-cli", "private-key",
                                           ("X-Tenant",)))

    def test_the_files_own_entry_for_the_new_host_names_its_key(self):
        shared = {"base_url": "http://shared.invalid/v1", "api_key_env": "SEED_SHARED_KEY", **self.FILE}
        moved = self.configure("--base-url", "http://shared.invalid/v9", models=shared)
        self.assertEqual(self.text(moved), ("http://shared.invalid/v9/chat/completions", "m-file", "shared-key", ()))

    def test_the_environment_never_chooses_where_a_key_the_file_names_goes(self):
        why = self.refused(models={"text": {"model": "m", "api_key_env": "SEED_PRIVATE_KEY"}})
        self.assertIn("base_url", why)
        self.assertEqual(self.text(self.configure(models={"text": {"model": "m"}})),        # the default key: allowed
                         ("http://stale.invalid:9/v1/chat/completions", "m", "default-key", ()))

    def test_another_host_for_a_side_capability_needs_its_key_named_too(self):
        models = {**self.FILE, "decision": {"model": "d", "base_url": "http://decide.invalid/v1",
                                            "api_key_env": "SEED_PRIVATE_KEY", "headers": {"X-Tenant": "private"}}}
        self.assertIn("--api-key-env", self.refused("--decision-base-url", "http://else.invalid/v1", models=models))
        moved = self.configure("--decision-base-url", "http://else.invalid/v1", "--api-key-env", "SEED_OTHER_KEY",
                               models=models)
        self.assertEqual((moved.decision.endpoint.url("decide"), moved.decision.endpoint.api_key,
                          moved.decision.endpoint.header_names), ("http://else.invalid/v1/decide", "other-key", ()))
        self.assertEqual(self.text(moved)[2], "private-key")                     # the text model was not moved

    def test_without_a_file_the_environments_defaults_still_serve(self):
        args = commands.build_parser().parse_args(["play", str(ZONE)])
        with mock.patch.dict(os.environ, {"SEED_LLM_BASE_URL": "http://env.invalid/v1", "SEED_LLM_MODEL": "m-env"}):
            self.assertEqual(runtime.text_model_options(args), ("http://env.invalid/v1", "m-env"))
        args = commands.build_parser().parse_args(["play", str(ZONE), "--base-url", "http://cli.invalid/v1"])
        with mock.patch.dict(os.environ, {"SEED_LLM_BASE_URL": "http://env.invalid/v1", "SEED_LLM_MODEL": "m-env"}):
            self.assertEqual(runtime.text_model_options(args), ("http://cli.invalid/v1", "m-env"))


class OriginTests(Configured):
    """Each of the five capabilities, present in the models file and absent from it: the host the file alone gives it (its
    own URL, or the top-level base_url a section it lacks would inherit) is the only host its key and its headers go to.
    An option that sends it elsewhere needs the key for that host named (--api-key-env, or the file's own entry for that
    host) and leaves the file's headers behind; the environment's default URL takes neither a key variable nor headers
    the file names."""

    ENV = {"SEED_PRIVATE_KEY": "private-key", "SEED_OTHER_KEY": "other-key", "SEED_LLM_API_KEY": "default-key"}
    PRIVATE, ELSE, SAME = "https://private.invalid/v1", "https://else.invalid/v1", "https://private.invalid/v2"
    MODEL = {"text": "t", "decision": "d", "embedding": "v", "speech": "s", "transcription": "w"}

    def file(self, name: str, present: bool) -> dict:
        config = {"base_url": self.PRIVATE, "api_key_env": "SEED_PRIVATE_KEY", "text": {"model": "t"}}
        if present:
            config[name] = {"model": self.MODEL[name], "headers": {"X-Tenant": "private-tenant"}}
        elif name == "text":
            del config["text"]
            config["embedding"] = {"model": "v"}                         # the file configures something else
        return config

    def to(self, name: str, url: str) -> list[str]:
        if name == "text":
            return ["--base-url", url, "--model", "t"]
        return [f"--{name}-base-url", url, f"--{name}-model", self.MODEL[name]]

    @staticmethod
    def endpoint(models: ModelSet, name: str):
        return getattr(models, name).endpoint

    def test_another_host_for_any_capability_needs_its_key_named_and_leaves_the_files_headers(self):
        for name in CAPABILITIES:
            for present in (True, False):
                with self.subTest(capability=name, in_the_file=present):
                    why = self.refused(*self.to(name, self.ELSE), models=self.file(name, present))
                    self.assertIn("--api-key-env", why)
                    self.assertNotIn("private", why)
                    moved = self.configure(*self.to(name, self.ELSE), "--api-key-env", "SEED_OTHER_KEY",
                                           models=self.file(name, present))
                    endpoint = self.endpoint(moved, name)
                    self.assertEqual((endpoint.api_key, endpoint.header_names), ("other-key", ()))
                    self.assertTrue(endpoint.url(None).startswith("https://else.invalid/"))
                    if name != "text":
                        self.assertEqual(self.endpoint(moved, "text").api_key, "private-key")   # not moved: as it was

    def test_the_same_host_keeps_the_files_key_and_headers_for_any_capability(self):
        for name in CAPABILITIES:
            for present in (True, False):
                with self.subTest(capability=name, in_the_file=present):
                    kept = self.configure(*self.to(name, self.SAME), models=self.file(name, present))
                    endpoint = self.endpoint(kept, name)
                    self.assertEqual((endpoint.api_key, endpoint.header_names),
                                     ("private-key", ("X-Tenant",) if present else ()))

    def test_the_environments_default_url_takes_no_key_variable_and_no_headers_the_file_names(self):
        stale = {"SEED_LLM_BASE_URL": "https://stale.invalid/v1", **self.ENV}
        cases = [((), {"text": {"model": "t", "headers": {"X-Tenant": "private-tenant"}}}, "headers"),
                 (("--embedding-model", "v"), {"api_key_env": "SEED_PRIVATE_KEY",
                                               "text": {"model": "t", "base_url": self.PRIVATE}}, "api_key_env"),
                 ((), {"text": {"model": "t", "base_url": self.PRIVATE},
                       "embedding": {"model": "v", "headers": {"X-Tenant": "private-tenant"}}}, "headers"),
                 ((), {"text": {"model": "t", "base_url": self.PRIVATE},
                       "speech": {"model": "s", "api_key_env": "SEED_PRIVATE_KEY"}}, "api_key_env")]
        for argv, models, named in cases:
            with self.subTest(models=models, argv=argv):
                why = self.refused(*argv, models=models, env=stale)
                self.assertIn(named, why)
                self.assertIn("SEED_LLM_BASE_URL never decides", why)
                self.assertNotIn("private-tenant", why)
        plain = self.configure("--embedding-model", "v", models={"text": {"model": "t", "base_url": self.PRIVATE}},
                               env=stale)
        self.assertEqual((plain.embedding.endpoint.url("embeddings"), plain.embedding.endpoint.api_key),
                         ("https://stale.invalid/v1/embeddings", "default-key"))     # the default key: allowed

    def test_an_option_gives_the_host_a_file_without_one_leaves_open(self):
        """A file that gives a capability no host at all binds its key and headers to none: the host an option gives
        is the user's own choice, and they go there."""
        models = {"text": {"model": "t", "api_key_env": "SEED_PRIVATE_KEY", "headers": {"X-Tenant": "private-tenant"}}}
        chosen = self.configure("--base-url", self.ELSE, models=models)
        self.assertEqual(self.text(chosen), ("https://else.invalid/v1/chat/completions", "t", "private-key",
                                             ("X-Tenant",)))


if __name__ == "__main__":
    unittest.main()
