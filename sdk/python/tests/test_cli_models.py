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
from theseed.llm.client import endpoint_origin  # noqa: E402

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
        models.write_text(json.dumps({"text": {"model": "m", "base_url": stub.url,
                                               "headers": {"X-Tenant": "from-file", "X-Kept": "kept"}},
                                      "decision": {"via": "text"}}), encoding="utf-8")
        code, _, err = self.play(stub, "--models", str(models), "--header", "x-tenant=from-option")
        self.assertEqual(code, 0, err)
        for request in stub.requests:
            self.assertEqual(sent(request, "X-Tenant"), ["from-option"])
            self.assertEqual(sent(request, "X-Kept"), ["kept"])

    def test_the_planner_and_the_writer_of_a_file_carry_fields_of_their_own_and_an_option_replaces_them(self):
        stub = Stub(self)
        models = self.script.parent / "models.json"
        models.write_text(json.dumps({"text": {"model": "m", "base_url": stub.url, "extra_body": {"top_p": 0.9}, "extra_body_by_call": {
            "turn_plan": {"reasoning_effort": "low"}, "turn": {"thinking": {"type": "disabled"}}}}}), encoding="utf-8")
        keys = ("top_p", "reasoning_effort", "thinking")
        for options, told in (((), [(0.9, "low", None), (0.9, None, {"type": "disabled"})]),
                              (("--extra-body", '{"top_p": 0.5}'), [(0.5, None, None)] * 2)):
            stub.requests.clear()
            code, _, err = self.play(stub, "--models", str(models), *options)
            self.assertEqual(code, 0, err)
            self.assertEqual([tuple(request["body"].get(key) for key in keys) for request in stub.requests], told)

    def test_the_headers_of_a_file_that_gives_no_host_are_never_sent(self):
        """The file gives the text model headers but no host: the host --base-url gives is not one the file gave them
        for, so its key must be named and the file's headers stay behind; the --header options still go."""
        stub = Stub(self)
        models = self.script.parent / "models.json"
        models.write_text(json.dumps({"text": {"model": "m", "headers": {"X-Kept": "from-file"}}}), encoding="utf-8")
        code, _, err = self.play(stub, "--models", str(models), "--header", "X-Tenant=from-option")
        self.assertEqual(code, 2)
        self.assertIn("--api-key-env", err)
        self.assertEqual(stub.requests, [])                                   # refused before anything was sent
        code, _, err = self.play(stub, "--models", str(models), "--header", "X-Tenant=from-option",
                                 "--api-key-env", "SEED_LLM_API_KEY")
        self.assertEqual(code, 0, err)
        self.assertEqual(len(stub.requests), 2)
        for request in stub.requests:
            self.assertEqual((sent(request, "X-Tenant"), sent(request, "X-Kept")), (["from-option"], []))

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

    def test_the_environment_never_chooses_where_a_key_goes_with_a_models_file(self):
        """SEED_LLM_BASE_URL may give the host of a capability the file gives none, but never its key: neither one the
        file names nor the default one, unless --api-key-env names it."""
        for models in ({"text": {"model": "m", "api_key_env": "SEED_PRIVATE_KEY"}}, {"text": {"model": "m"}}):
            with self.subTest(models=models):
                why = self.refused(models=models)
                self.assertIn("SEED_LLM_BASE_URL sends the text requests to a host the models file does not give them",
                              why)
                self.assertIn("--api-key-env", why)
                named = self.configure("--api-key-env", "SEED_LLM_API_KEY", models=models)
                self.assertEqual(self.text(named), ("http://stale.invalid:9/v1/chat/completions", "m", "default-key", ()))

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

    def test_the_environments_default_url_takes_no_key_and_no_headers_of_the_file(self):
        stale = {"SEED_LLM_BASE_URL": "https://stale.invalid/v1", **self.ENV}
        cases = [((), {"text": {"model": "t", "headers": {"X-Tenant": "private-tenant"}}}, "text"),
                 (("--embedding-model", "v"), {"api_key_env": "SEED_PRIVATE_KEY",
                                               "text": {"model": "t", "base_url": self.PRIVATE}}, "embedding"),
                 ((), {"text": {"model": "t", "base_url": self.PRIVATE},
                       "embedding": {"model": "v", "headers": {"X-Tenant": "private-tenant"}}}, "embedding"),
                 ((), {"text": {"model": "t", "base_url": self.PRIVATE},
                       "speech": {"model": "s", "api_key_env": "SEED_PRIVATE_KEY"}}, "speech"),
                 (("--embedding-model", "v"), {"text": {"model": "t", "base_url": self.PRIVATE}}, "embedding")]
        for argv, models, name in cases:
            with self.subTest(models=models, argv=argv):
                why = self.refused(*argv, models=models, env=stale)
                self.assertIn(f"SEED_LLM_BASE_URL sends the {name} requests to a host the models file does not give them",
                              why)
                self.assertNotIn("private", why)
                named = self.configure(*argv, "--api-key-env", "SEED_OTHER_KEY", models=models, env=stale)
                endpoint = self.endpoint(named, name)
                self.assertEqual((endpoint.url(None), endpoint.api_key, endpoint.header_names),
                                 ("https://stale.invalid/v1", "other-key", ()))

    def test_an_option_that_gives_a_host_the_file_leaves_open_needs_its_key_named(self):
        """A file that gives a capability no host binds its key and its headers to none: the host an option gives takes
        neither, and needs its key named."""
        models = {"text": {"model": "t", "api_key_env": "SEED_PRIVATE_KEY", "headers": {"X-Tenant": "private-tenant"}}}
        why = self.refused("--base-url", self.ELSE, models=models)
        self.assertIn("--base-url sends the text requests to a host the models file does not give them", why)
        self.assertNotIn("private", why)
        chosen = self.configure("--base-url", self.ELSE, "--api-key-env", "SEED_OTHER_KEY", models=models)
        self.assertEqual(self.text(chosen), ("https://else.invalid/v1/chat/completions", "t", "other-key", ()))


class KeyRuleTests(Configured):
    """Where a key variable and a header may go, as one table: each capability; the host the models file gives it (in
    its own section, at the top level, nowhere, or the capability absent from the file and inheriting the top level's);
    its final host from the file, from an option naming the same host or another one, or from SEED_LLM_BASE_URL; with
    and without --api-key-env. `expected` is the rule itself: the file's key variable and headers go only to the host the
    file gives the capability, when its requests end up there; any other host takes the key --api-key-env names and no
    header of the file, and without --api-key-env seed play stops; --api-key-env never names the key of a capability
    the file sends to its own host."""

    ENV = {"SEED_PRIVATE_KEY": "private-key", "SEED_OTHER_KEY": "other-key", "SEED_LLM_API_KEY": "default-key"}
    HOST, SAME, ELSE = "https://private.invalid/v1", "https://private.invalid/v2", "https://else.invalid/v1"
    MODEL = {"text": "t", "decision": "d", "embedding": "v", "speech": "s", "transcription": "w"}
    HEADERS = {"X-Tenant": "private-tenant"}
    SHAPES = ("own", "top", "nowhere", "absent")
    WHERE = ("file", "same", "other", "environment")

    def models_file(self, name: str, shape: str) -> dict:
        section = {"model": self.MODEL[name], "headers": self.HEADERS}
        if shape == "own":
            return {name: {**section, "base_url": self.HOST, "api_key_env": "SEED_PRIVATE_KEY"}}
        if shape == "top":
            return {"base_url": self.HOST, "api_key_env": "SEED_PRIVATE_KEY", name: section}
        if shape == "nowhere":
            return {name: {**section, "api_key_env": "SEED_PRIVATE_KEY"}}
        return {"base_url": self.HOST, "api_key_env": "SEED_PRIVATE_KEY"}          # the capability is not in the file

    def argv(self, name: str, shape: str, where: str, key: bool) -> list[str]:
        option = "--base-url" if name == "text" else f"--{name}-base-url"
        argv = ["--model" if name == "text" else f"--{name}-model", self.MODEL[name]] if shape == "absent" else []
        argv += {"same": [option, self.SAME], "other": [option, self.ELSE]}.get(where, [])
        return argv + (["--api-key-env", "SEED_OTHER_KEY"] if key else [])

    def expected(self, shape: str, where: str, key: bool):
        """(url, key, header names); "refused" (seed play stops); or "no host" (ModelSet: base_url is needed)."""
        filed = None if shape == "nowhere" else self.HOST               # the host the file alone gives the capability
        final = {"same": self.SAME, "other": self.ELSE, "environment": filed or self.ELSE, "file": filed}[where]
        if final is None:
            return "refused" if key else "no host"                      # --api-key-env would bind nothing
        if filed is not None and endpoint_origin(final) == endpoint_origin(filed):
            headers = () if shape == "absent" else ("X-Tenant",)
            if where in ("file", "environment"):                         # the file's own URL: --api-key-env binds nothing
                return "refused" if key else (final, "private-key", headers)
            return final, "other-key" if key else "private-key", headers
        return (final, "other-key", ()) if key else "refused"

    def outcome(self, name: str, shape: str, where: str, key: bool):
        env = {**self.ENV, "SEED_LLM_BASE_URL": self.ELSE} if where == "environment" else self.ENV
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                models = self.configure(*self.argv(name, shape, where, key), models=self.models_file(name, shape),
                                        env=env)
        except SystemExit:
            self.assertIn("--api-key-env", err.getvalue())
            self.assertNotIn("private", err.getvalue())
            return "refused"
        except ValueError as e:
            return "no host" if "base_url is needed" in str(e) else f"invalid: {e}"
        endpoint = getattr(models, name).endpoint
        return endpoint.url(None), endpoint.api_key, endpoint.header_names

    def test_the_rule_for_every_capability_host_and_key(self):
        cases = 0
        for name in CAPABILITIES:
            for shape in self.SHAPES:
                for where in self.WHERE:
                    for key in (False, True):
                        with self.subTest(capability=name, file=shape, host_from=where, api_key_env=key):
                            self.assertEqual(self.outcome(name, shape, where, key), self.expected(shape, where, key))
                        cases += 1
        self.assertEqual(cases, 160)


class KeyRuleCaseTests(Configured):
    """The rule in the cases that come up: a capability that takes its host from --base-url because the file gives it
    none, the file's own key for a host an option names, two keys the file gives one host, --api-key-env where it would
    bind nothing, a decision answered by the text model, and no models file at all."""

    ENV = {**KeyRuleTests.ENV, "SEED_SHARED_KEY": "shared-key"}
    T, P, NEW, ELSE = ("https://text.invalid/v1", "https://private.invalid/v1", "https://new.invalid/v1",
                       "https://else.invalid/v1")
    H = {"X-Tenant": "private-tenant"}

    def outcome(self, *argv: str, models: dict | None = None, env: dict | None = None):
        err = io.StringIO()
        try:
            with contextlib.redirect_stderr(err):
                built = self.configure(*argv, models=models, env=env)
        except SystemExit:
            return "refused", err.getvalue()
        found = {}
        for name in CAPABILITIES:
            adapter = getattr(built, name)
            if isinstance(adapter, TextBackedDecision):
                found[name] = "the text model" if adapter.text is built.text else "another text model"
            elif built.configured()[name]:
                found[name] = (adapter.endpoint.url(None), adapter.endpoint.api_key, adapter.endpoint.header_names)
        return found

    def test_the_cases(self):
        T, P, NEW, ELSE, H = self.T, self.P, self.NEW, self.ELSE, self.H
        moved_by_default = {"api_key_env": "SEED_PRIVATE_KEY", "text": {"model": "t", "base_url": T},
                            "embedding": {"model": "v", "headers": H}}
        two_keys = {"text": {"model": "t", "base_url": T, "api_key_env": "SEED_PRIVATE_KEY"},
                    "decision": {"model": "d", "base_url": T, "api_key_env": "SEED_OTHER_KEY"},
                    "embedding": {"model": "v", "base_url": ELSE}}
        env_only = {**self.ENV, "SEED_LLM_BASE_URL": ELSE, "SEED_LLM_MODEL": "m"}
        cases = [
            ("a capability the file gives no host takes the one --base-url gives, without the file's key or headers",
             moved_by_default, ("--base-url", NEW, "--api-key-env", "SEED_OTHER_KEY"), None,
             {"text": (NEW, "other-key", ()), "embedding": (NEW, "other-key", ())}),
            ("... and without --api-key-env seed play stops",
             moved_by_default, ("--base-url", NEW), None,
             ("refused", "--base-url sends the text requests to a host the models file does not give them")),
            ("the file's own key for the host an option names, without the headers of the capability's old host",
             {"base_url": P, "api_key_env": "SEED_SHARED_KEY",
              "text": {"model": "t", "base_url": T, "api_key_env": "SEED_PRIVATE_KEY", "headers": H}},
             ("--base-url", "https://private.invalid/v9"), None, {"text": ("https://private.invalid/v9", "shared-key", ())}),
            ("two keys the file gives one host: none of them is chosen",
             two_keys, ("--embedding-base-url", T), None,
             ("refused", "--embedding-base-url sends the embedding requests to a host the models file does not give them")),
            ("the default key the file gives its host never goes to another one",
             {"base_url": P, "text": {"model": "t"}}, ("--embedding-model", "v", "--embedding-base-url", ELSE), None,
             ("refused", "--embedding-base-url sends the embedding requests")),
            ("--api-key-env where the file gives every host binds nothing: refused",
             {"base_url": P, "text": {"model": "t"}}, ("--api-key-env", "SEED_OTHER_KEY"), None,
             ("refused", "--api-key-env names the key for a host an option or SEED_LLM_BASE_URL gives")),
            ("a section's own host takes the top level's key: the file names it for every host it gives",
             {"base_url": P, "api_key_env": "SEED_PRIVATE_KEY", "text": {"model": "t"},
              "embedding": {"model": "v", "base_url": ELSE, "headers": H}}, (), None,
             {"text": (P, "private-key", ()), "embedding": (ELSE, "private-key", ("X-Tenant",))}),
            ("a decision answered by the text model sends what the text model sends",
             {"base_url": P, "api_key_env": "SEED_PRIVATE_KEY", "text": {"model": "t", "headers": H},
              "decision": {"via": "text"}}, (), None,
             {"text": (P, "private-key", ("X-Tenant",)), "decision": "the text model"}),
            ("a file that gives no host and names no key: SEED_LLM_BASE_URL's host still needs its key named",
             {"decision": {"via": "text"}}, (), env_only,
             ("refused", "SEED_LLM_BASE_URL sends the text requests to a host the models file does not give them")),
            ("... named, it goes there",
             {"decision": {"via": "text"}}, ("--api-key-env", "SEED_LLM_API_KEY"), env_only,
             {"text": (ELSE, "default-key", ()), "decision": "the text model"}),
            ("no models file: the hosts the options give take SEED_LLM_API_KEY",
             None, ("--base-url", ELSE, "--model", "m", "--embedding-model", "v"), None,
             {"text": (ELSE, "default-key", ()), "embedding": (ELSE, "default-key", ())}),
            ("no models file: --api-key-env names the key of every capability",
             None, ("--base-url", ELSE, "--model", "m", "--embedding-model", "v", "--embedding-base-url", NEW,
                    "--api-key-env", "SEED_OTHER_KEY"), None,
             {"text": (ELSE, "other-key", ()), "embedding": (NEW, "other-key", ())}),
            ("no models file: SEED_LLM_BASE_URL's host takes SEED_LLM_API_KEY",
             None, ("--embedding-model", "v"), env_only,
             {"text": (ELSE, "default-key", ()), "embedding": (ELSE, "default-key", ())}),
        ]
        for said, models, argv, env, expected in cases:
            with self.subTest(said):
                found = self.outcome(*argv, models=models, env=env)
                if isinstance(expected, tuple):
                    self.assertEqual(found[0], "refused")
                    self.assertIn(expected[1], found[1])
                    self.assertNotIn("private", found[1])
                else:
                    self.assertEqual(found, expected)


class DestinationTests(Configured):
    """A capability's destination options replace what the models file says about where its requests go, as one
    operation: a base URL replaces a whole endpoint and `via: text`, an endpoint a base URL and `via: text`,
    --decision-model `via: text` (a model of its own is a decision service), --decision-via-text the whole section;
    options that contradict each other stop seed play; and the key rule is applied to where the requests end up."""

    ENV = KeyRuleTests.ENV
    P, SAME, ELSE = "https://private.invalid/v1", "https://private.invalid/v2", "https://else.invalid/v1"

    @staticmethod
    def sent_to(adapter) -> str | None:
        if isinstance(adapter, TypedQuestionsHTTP):
            return adapter.endpoint.url(None)
        if isinstance(adapter, DecisionHTTP):
            return adapter.endpoint.url("decide")
        if isinstance(adapter, OpenAIEmbedding):
            return adapter.endpoint.url(adapter.route)
        return None

    def test_an_option_replaces_the_files_destination_of_its_capability(self):
        P, SAME, ELSE = self.P, self.SAME, self.ELSE
        base = {"base_url": P, "api_key_env": "SEED_PRIVATE_KEY", "text": {"model": "t"}}
        other = ("--api-key-env", "SEED_OTHER_KEY")
        cases = [
            ({**base, "decision": {"via": "text"}}, ("--decision-model", "judge", "--decision-base-url", ELSE, *other),
             "decision", DecisionHTTP, ELSE + "/decide", "other-key"),
            ({**base, "decision": {"via": "text"}}, ("--decision-model", "judge"),
             "decision", DecisionHTTP, P + "/decide", "private-key"),
            ({**base, "decision": {"model": "d", "endpoint": P + "/typed"}}, ("--decision-base-url", SAME),
             "decision", DecisionHTTP, SAME + "/decide", "private-key"),
            ({**base, "decision": {"model": "d", "base_url": SAME}}, ("--decision-endpoint", ELSE + "/typed", *other),
             "decision", TypedQuestionsHTTP, ELSE + "/typed", "other-key"),
            ({**base, "embedding": {"model": "v", "endpoint": P + "/whole"}}, ("--embedding-base-url", ELSE, *other),
             "embedding", OpenAIEmbedding, ELSE + "/embeddings", "other-key"),
            ({**base, "embedding": {"model": "v", "base_url": SAME}}, ("--embedding-endpoint", ELSE + "/whole", *other),
             "embedding", OpenAIEmbedding, ELSE + "/whole", "other-key"),
            ({**base, "decision": {"model": "d", "base_url": SAME}}, ("--decision-via-text",),
             "decision", TextBackedDecision, None, None),
        ]
        for models, argv, name, kind, url, key in cases:
            with self.subTest(models=models, argv=argv):
                adapter = getattr(self.configure(*argv, models=models), name)
                self.assertIsInstance(adapter, kind)
                if url is not None:
                    self.assertEqual((self.sent_to(adapter), adapter.endpoint.api_key), (url, key))

    def test_options_that_contradict_each_other_stop_seed_play(self):
        url = "https://else.invalid/typed"
        for argv in (("--decision-via-text", "--decision-model", "d"), ("--decision-via-text", "--decision-base-url", url),
                     ("--decision-via-text", "--decision-endpoint", url), ("--decision-endpoint", url, "--decision-base-url", url),
                     ("--embedding-endpoint", url, "--embedding-base-url", url)):
            with self.subTest(argv=argv):
                why = self.refused("--base-url", self.ELSE, "--model", "t", *argv)
                self.assertIn("do not go together", why)


class ModelsFileTests(Configured):
    """Where the models file sends a capability is checked before an option or the environment is put together with it:
    a destination that is not an http(s) URL with a host (null included), a key variable that is not SEED_<NAME>, or a
    decision answered by the text model that gives its own headers or endpoint is refused whatever the options say,
    and never quoted."""

    ENV = {**KeyRuleTests.ENV, "SEED_LLM_BASE_URL": "https://else.invalid/v1"}

    def test_a_file_destination_that_is_not_a_url_is_refused_whatever_the_options(self):
        cases = [({"text": {"model": "t", "base_url": None}}, "--models: text: base_url must be text"),
                 ({"base_url": None, "text": {"model": "t"}}, "--models: base_url must be text"),
                 ({"embedding": {"model": "v", "endpoint": None}}, "--models: embedding: endpoint must be text"),
                 ({"decision": {"model": "d", "base_url": 7}}, "--models: decision: base_url must be text"),
                 ({"text": {"model": "t", "base_url": "ftp://s3cret.invalid/v1"}}, "--models: text: base URL must be http(s)"),
                 ({"text": {"model": "t", "base_url": "https://user:s3cret@h.invalid/v1"}},
                  "--models: text: base URL may not carry"),
                 ({"speech": {"model": "s", "base_url": "https://h.invalid/v1 s3cret"}},
                  "--models: speech: base URL may hold no space"),
                 ({"text": {"model": "t", "base_url": "https://h.invalid/v1", "api_key_env": "S3CRET_KEY"}},
                  "--models: text: a key variable must be named SEED_"),
                 ({"api_key_env": "s3cret"}, "--models: a key variable must be named SEED_"),
                 ({"decision": {"via": "text", "headers": {"X-A": "s3cret"}}},
                  "--models: decision: via text and headers do not go together"),
                 ({"decision": {"via": "text", "endpoint": "https://h.invalid/typed"}},
                  "--models: decision: via text and endpoint do not go together")]
        options = ("--base-url", "https://else.invalid/v1", "--model", "t", "--decision-model", "d",
                   "--decision-base-url", "https://else.invalid/v1", "--embedding-base-url", "https://else.invalid/v1",
                   "--speech-base-url", "https://else.invalid/v1", "--api-key-env", "SEED_OTHER_KEY")
        for models, said in cases:
            for argv in ((), options):
                with self.subTest(models=models, options=bool(argv)):
                    why = self.refused(*argv, models=models)
                    self.assertIn(said, why)
                    self.assertNotIn("s3cret", why)


if __name__ == "__main__":
    unittest.main()
