#!/usr/bin/env python3
"""The one HTTP client's rules, each against a local stub server (127.0.0.1 only; nothing else is contacted).

    python sdk/python/tests/test_llm_http.py
"""

from __future__ import annotations

import contextlib
import email.parser
import email.policy
import http.server
import io
import json
import logging
import os
import re
import sys
import threading
import time
import unittest
import urllib.error
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.core.errors import UnusableResponse  # noqa: E402
from theseed.llm import (MAX_RESPONSE_BYTES, USER_AGENT, DecisionHTTP, Endpoint, ModelSet,  # noqa: E402
                         OpenAICompatible, OpenAIEmbedding, OpenAISpeech, OpenAITranscription, check_user_agent,
                         encode_multipart, error_category, resolve_api_key, silent_wav)

KEY = "seed-test-key-7f3a9c"
QUESTIONS = {"pick": {"type": "choice", "instructions": "x", "criteria": {"a": "A", "b": "B"}}}


class Stub:
    """A local HTTP server answering from `routes` ({path: callable(handler) -> (status, headers, body)}), recording
    every request (method, path, headers, every header line as sent, body). Unknown paths get 404."""

    def __init__(self, case: unittest.TestCase, routes=None):
        self.requests, self.routes = [], dict(routes or {})
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):          # quiet
                pass

            def _serve(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = self.rfile.read(length) if length else b""
                stub.requests.append({"method": self.command, "path": self.path, "headers": dict(self.headers),
                                      "lines": list(self.headers.items()), "body": body})
                route = stub.routes.get(self.path.split("?", 1)[0])
                status, headers, payload = route(self) if route else (404, {}, b"nope")
                try:
                    self.send_response(status, headers.pop("_reason", None))
                    for name, value in headers.items():
                        self.send_header(name, value)
                    if "Content-Length" not in headers:
                        self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    if callable(payload):
                        payload(self.wfile)
                    else:
                        self.wfile.write(payload)
                except (BrokenPipeError, ConnectionResetError):
                    pass

            do_POST = do_GET = _serve

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        case.addCleanup(self.close)

    @property
    def base(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


def json_answer(value, status=200, **headers):
    data = json.dumps(value, ensure_ascii=False).encode("utf-8")
    return lambda handler: (status, {"Content-Type": "application/json", **headers}, data)


def completion(content: str):
    return json_answer({"choices": [{"message": {"content": content}}]})


def sent(request: dict, name: str) -> list[str]:
    """Every value of the header `name` (any case) in one recorded request, in the order sent."""
    return [value for key, value in request["lines"] if key.lower() == name.lower()]


def every_adapter(base: str, **options) -> list:
    """One call of every network adapter against a stub serving `every_route()`, made with `options`."""
    return [lambda: OpenAICompatible(base + "/v1", "m", KEY, **options).chat_json([], {}, "t"),
            lambda: OpenAIEmbedding(base + "/v1", "e", **options).embed(["a"]),
            lambda: OpenAISpeech(base + "/v1", "s", voice="alto", **options).synthesize(None, "x"),
            lambda: OpenAITranscription(base + "/v1", "r", **options).transcribe(silent_wav(0.05)),
            lambda: DecisionHTTP(base + "/v1", "d", **options).evaluate({}, QUESTIONS)]


def every_route() -> dict:
    return {"/v1/chat/completions": completion('{"ok": 1}'),
            "/v1/embeddings": json_answer({"data": [{"index": 0, "embedding": [1.0]}]}),
            "/v1/audio/speech": lambda h: (200, {"Content-Type": "audio/wav"}, silent_wav(0.05)),
            "/v1/audio/transcriptions": json_answer({"text": "x"}),
            "/v1/decide": json_answer({"status": "selected", "answers": {"pick": {"choice": "a"}}})}


class NetworkRuleTests(unittest.TestCase):
    """Every rule of the shared client, as one adapter or another meets it."""

    def setUp(self):
        patcher = mock.patch.dict(os.environ, {k: v for k, v in os.environ.items()
                                               if k.lower() not in ("http_proxy", "https_proxy", "all_proxy", "no_proxy")},
                                  clear=True)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_the_request_goes_to_the_configured_endpoint_built_from_its_parts(self):
        stub = Stub(self, {"/v1/chat/completions": completion('{"ok": 1}'), "/v1/embeddings": json_answer(
            {"data": [{"index": 0, "embedding": [1.0, 0.0]}]})})
        self.assertEqual(OpenAICompatible(stub.base + "/v1/?api-version=2", "m", KEY).chat_json([], {}, "t"), {"ok": 1})
        OpenAIEmbedding(stub.base + "/v1?x=1", "e").embed(["a"])
        self.assertEqual([r["path"] for r in stub.requests], ["/v1/chat/completions?api-version=2", "/v1/embeddings?x=1"])
        self.assertEqual(stub.requests[0]["headers"]["Authorization"], f"Bearer {KEY}")
        self.assertNotIn("Authorization", stub.requests[1]["headers"])        # no key, none sent

    def test_userinfo_a_fragment_or_another_scheme_is_refused_without_quoting_the_url(self):
        for url in ("http://user:pw-s3cret@127.0.0.1:1/v1", "http://127.0.0.1:1/v1#s3cret", "ftp://127.0.0.1/s3cret",
                    "file:///etc/s3cret", "http:///s3cret", "http://127.0.0.1:99999999/s3cret"):
            for build in (lambda u: Endpoint(u), lambda u: OpenAICompatible(u, "m"), lambda u: OpenAIEmbedding(u, "e"),
                          lambda u: OpenAISpeech(u, "s"), lambda u: OpenAITranscription(u, "r"), lambda u: DecisionHTTP(u)):
                with self.subTest(url=url), self.assertRaises(ValueError) as caught:
                    build(url)
                self.assertNotIn("s3cret", str(caught.exception) + repr(caught.exception))
                self.assertIsNone(caught.exception.__context__)

    def test_a_redirect_is_refused_and_its_target_never_contacted(self):
        target = Stub(self, {"/steal": json_answer({"data": []})})
        source = Stub(self, {"/v1/embeddings": lambda h: (307, {"Location": target.base + "/steal"}, b""),
                             "/v1/decide": lambda h: (302, {"Location": target.base + "/steal"}, b"")})
        with self.assertRaises(urllib.error.HTTPError) as caught:
            OpenAIEmbedding(source.base + "/v1", "e", api_key=KEY).embed(["a"])
        self.assertEqual(caught.exception.code, 307)
        caught.exception.close()
        self.assertEqual(DecisionHTTP(source.base + "/v1", api_key=KEY).evaluate({}, QUESTIONS),
                         {"status": "error", "answers": {}, "error": "HTTPError, HTTP 302"})
        self.assertEqual(target.requests, [])
        self.assertEqual(len(source.requests), 2)

    def test_proxies_from_the_environment_are_ignored(self):
        proxy = Stub(self, {})
        stub = Stub(self, {"/v1/embeddings": json_answer({"data": [{"index": 0, "embedding": [0.5]}]})})
        with mock.patch.dict(os.environ, {"http_proxy": proxy.base, "HTTP_PROXY": proxy.base, "all_proxy": proxy.base}):
            self.assertEqual(OpenAIEmbedding(stub.base + "/v1", "e").embed(["a"]), [[0.5]])
        self.assertEqual(proxy.requests, [])
        self.assertEqual(len(stub.requests), 1)

    def test_a_body_larger_than_the_limit_is_refused_without_reading_it_all(self):
        sent = []

        def endless(handler):
            def stream(out):
                chunk, total = b"[" * 65536, 0
                try:
                    for _ in range(4096):                     # 256 MiB if anyone read it all
                        out.write(chunk)
                        total += len(chunk)
                finally:
                    sent.append(total)
            return 200, {"Content-Type": "application/json", "Content-Length": str(65536 * 4096)}, stream
        stub = Stub(self, {"/v1/embeddings": endless, "/v1/chat/completions": endless,
                           "/v1/small": lambda h: (200, {}, b"x" * 2001)})
        for call in (lambda: OpenAIEmbedding(stub.base + "/v1", "e").embed(["a"]),
                     lambda: OpenAICompatible(stub.base + "/v1", "m").chat_json([], {}, "t")):
            started = time.monotonic()
            with self.assertRaises(UnusableResponse) as caught:
                call()
            self.assertIn(f"larger than {MAX_RESPONSE_BYTES} bytes", str(caught.exception))
            self.assertLess(time.monotonic() - started, 20)
        deadline = time.monotonic() + 10
        while len(sent) < 2 and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(len(sent), 2)
        self.assertTrue(all(total < 64 * 1024 * 1024 for total in sent), sent)     # the rest was never read
        with self.assertRaises(UnusableResponse):
            Endpoint(stub.base + "/v1").post("small", b"", "text/plain", limit=2000)
        self.assertEqual(Endpoint(stub.base + "/v1").post("small", b"", "text/plain", limit=2001)[0], b"x" * 2001)

    def test_an_error_status_says_its_status_and_nothing_the_server_sent(self):
        def leaky(handler):
            seen = handler.headers.get("Authorization", "")
            return 500, {"_reason": f"Broken {seen}", "X-Echo": seen}, f"echo {seen}".encode()
        stub = Stub(self, {"/v1/chat/completions": leaky, "/v1/embeddings": leaky, "/v1/audio/speech": leaky})
        failures = []
        for call in (lambda: OpenAICompatible(stub.base + "/v1", "m", KEY).chat_json([], {}, "t"),
                     lambda: OpenAIEmbedding(stub.base + "/v1", "e", api_key=KEY).embed(["a"]),
                     lambda: OpenAISpeech(stub.base + "/v1", "s", voice="alto", api_key=KEY).synthesize(None, "x")):
            with self.assertRaises(urllib.error.HTTPError) as caught:
                call()
            failures.append(caught.exception)
        for failure in failures:
            self.addCleanup(failure.close)
            self.assertEqual(error_category(failure), "HTTPError, HTTP 500")
            shown = str(failure) + repr(failure) + str(failure.url) + str(failure.reason) + str(dict(failure.headers or {}))
            self.assertNotIn(KEY, shown)
            self.assertNotIn("Broken", shown)
            self.assertTrue(failure.fp.closed)                        # nothing the server sent is kept, nothing left open
        self.assertTrue(all(r["headers"]["Authorization"] == f"Bearer {KEY}" for r in stub.requests))

    def test_the_key_never_appears_in_errors_reprs_or_logs(self):
        refused = Endpoint("http://127.0.0.1:9/v1", api_key=KEY)       # port 9: nothing listens there
        adapters = [OpenAICompatible("http://127.0.0.1:9/v1", "m", KEY), OpenAIEmbedding("http://127.0.0.1:9/v1", "e", api_key=KEY),
                    OpenAISpeech("http://127.0.0.1:9/v1", "s", voice="v", api_key=KEY),
                    OpenAITranscription("http://127.0.0.1:9/v1", "r", api_key=KEY), DecisionHTTP("http://127.0.0.1:9/v1", api_key=KEY),
                    refused]
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        root = logging.getLogger()
        root.addHandler(handler)
        old_level = root.level
        root.setLevel(logging.DEBUG)
        try:
            shown = [repr(a) for a in adapters]
            for call in (lambda: adapters[0].chat_json([], {}, "t"), lambda: adapters[1].embed(["a"]),
                         lambda: adapters[2].synthesize(None, "x"), lambda: adapters[3].transcribe(b"RIFF")):
                try:
                    call()
                except Exception as failure:          # whatever it is, what it says is checked
                    shown += [str(failure), repr(failure), error_category(failure)]
            shown.append(json.dumps(adapters[4].evaluate({}, QUESTIONS)))
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        text = "\n".join(shown) + log.getvalue()
        self.assertNotIn(KEY, text)
        self.assertIn("URLError (ConnectionRefusedError)", text)

    def test_the_key_comes_from_a_seed_variable_only(self):
        with mock.patch.dict(os.environ, {"SEED_LLM_API_KEY": "a", "SEED_VOICE_KEY": "b", "OPENAI_API_KEY": "c"}, clear=True):
            self.assertEqual((resolve_api_key(), resolve_api_key("SEED_VOICE_KEY")), ("a", "b"))
            for name in ("OPENAI_API_KEY", "seed_llm_api_key", "SEED_", "SEED_X;Y", "HOME"):
                with self.subTest(name), self.assertRaises(ValueError):
                    resolve_api_key(name)
            models = ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "text": {"model": "m"},
                                           "embedding": {"model": "e", "api_key_env": "SEED_VOICE_KEY"}})
        self.assertEqual((models.text.api_key, models.embedding.endpoint.api_key), ("a", "b"))

    def test_json_is_checked_for_depth_and_unicode_before_anyone_walks_it(self):
        deep = ("[" * 200 + "]" * 200).encode()
        stub = Stub(self, {"/v1/embeddings": lambda h: (200, {}, b'{"data": ' + deep + b"}"),
                           "/v1/audio/transcriptions": lambda h: (200, {}, b'{"text": "\\ud800"}'),
                           "/v1/decide": lambda h: (200, {}, b"{" * 100000),
                           "/v2/embeddings": lambda h: (200, {}, b"not json")})
        with self.assertRaises(UnusableResponse):
            OpenAIEmbedding(stub.base + "/v1", "e").embed(["a"])
        with self.assertRaises(UnusableResponse):
            OpenAITranscription(stub.base + "/v1", "r").transcribe(b"RIFF....WAVE")
        self.assertEqual(DecisionHTTP(stub.base + "/v1").evaluate({}, QUESTIONS)["status"], "error")
        with self.assertRaises(ValueError) as caught:
            OpenAIEmbedding(stub.base + "/v2", "e").embed(["a"])
        self.assertEqual(str(caught.exception), "the response is not JSON")


class UserAgentTests(unittest.TestCase):
    """Every request says what it is: the-seed and its version, or what the caller chose; never the library's default."""

    def test_every_adapter_says_the_seed_and_its_version_and_nothing_else(self):
        version = re.search(r'^version = "([^"]+)"', (HERE.parent / "theseed-llm" / "pyproject.toml").read_text(
            encoding="utf-8"), re.M).group(1)
        self.assertEqual(USER_AGENT, f"the-seed/{version}")
        stub = Stub(self, every_route())
        for call in every_adapter(stub.base):
            call()
        self.assertEqual(len(stub.requests), 5)
        for request in stub.requests:
            with self.subTest(request["path"]):
                self.assertEqual(sent(request, "User-Agent"), [USER_AGENT])          # exactly one, ours
                self.assertNotIn("python", json.dumps(request["lines"]).lower())

    def test_a_chosen_user_agent_replaces_it_everywhere(self):
        stub = Stub(self, every_route())
        for call in every_adapter(stub.base, user_agent="lantern-game/2.1 (+https://example.org/bot)"):
            call()
        config = {"base_url": stub.base + "/v1", "user_agent": "from-the-file/1",
                  "text": {"model": "t"}, "embedding": {"model": "e", "user_agent": "the-embedder/3"}}
        models = ModelSet.from_config(config, environ={})
        models.text.chat_json([], {}, "t")
        models.embedding.embed(["a"])
        agents = [sent(r, "User-Agent") for r in stub.requests]
        self.assertEqual(agents, [["lantern-game/2.1 (+https://example.org/bot)"]] * 5
                         + [["from-the-file/1"], ["the-embedder/3"]])

    def test_a_user_agent_that_cannot_be_sent_is_refused_without_echoing_it(self):
        secret = "s3cret"
        for bad in ("", " ", f"{secret}\r\nX-Injected: 1", f"{secret}\n", f"{secret}\x00", f"{secret}\x7f",
                    f"{secret}\t", f"{secret}/\u71c8", f" {secret}", f"{secret} ", secret * 60, None, 7, b"seed/1"):
            with self.subTest(repr(bad)[:40]):
                for build in (lambda v: check_user_agent(v), lambda v: Endpoint("http://127.0.0.1:9/v1", user_agent=v),
                              lambda v: OpenAICompatible("http://127.0.0.1:9/v1", "m", user_agent=v),
                              lambda v: ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "user_agent": v,
                                                              "text": {"model": "m"}}, environ={})):
                    if bad is None and build is not check_user_agent:
                        continue                                                    # None is the default there
                    with self.assertRaises(ValueError) as caught:
                        build(bad)
                    self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(check_user_agent("a" * 256), "a" * 256)
        with self.assertRaises(ValueError):
            check_user_agent("a" * 257)


class AdapterShapeTests(unittest.TestCase):
    """What each adapter sends and what it accepts back."""

    def test_embeddings(self):
        rows = [{"index": 1, "embedding": [0.0, 1.0]}, {"index": 0, "embedding": [1, 0]}]
        stub = Stub(self, {"/v1/embeddings": json_answer({"data": rows, "model": "whatever"})})
        model = OpenAIEmbedding(stub.base + "/v1", "vec-model", dimensions=2)
        self.assertEqual(model.embed(["first", "second"]), [[1.0, 0.0], [0.0, 1.0]])     # put back in index order
        self.assertEqual(json.loads(stub.requests[0]["body"]), {"model": "vec-model", "input": ["first", "second"],
                                                                "dimensions": 2})
        self.assertEqual((model.capabilities().model_id, model.capabilities().dimensions), ("vec-model", 2))
        learned = OpenAIEmbedding(stub.base + "/v1", "vec-model")
        self.assertEqual(learned.capabilities().dimensions, 0)
        learned.embed(["a", "b"])
        self.assertEqual(learned.capabilities().dimensions, 2)
        self.assertEqual(model.embed([]), [])

    def test_embeddings_that_do_not_fit_the_request_are_refused(self):
        bad = {"count": [{"index": 0, "embedding": [1.0]}],
               "index twice": [{"index": 0, "embedding": [1.0]}, {"index": 0, "embedding": [1.0]}],
               "not a number": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": ["1.0"]}],
               "bool": [{"index": 0, "embedding": [True]}, {"index": 1, "embedding": [1.0]}],
               "sizes differ": [{"index": 0, "embedding": [1.0]}, {"index": 1, "embedding": [1.0, 2.0]}],
               "empty": [{"index": 0, "embedding": []}, {"index": 1, "embedding": []}]}
        routes = {f"/{i}/embeddings": json_answer({"data": rows}) for i, rows in enumerate(bad.values())}
        routes["/nan/embeddings"] = lambda h: (200, {}, b'{"data": [{"index": 0, "embedding": [NaN]}, {"index": 1, "embedding": [1]}]}')
        routes["/size/embeddings"] = json_answer({"data": [{"index": 0, "embedding": [1.0, 2.0]}, {"index": 1, "embedding": [1.0, 2.0]}]})
        stub = Stub(self, routes)
        for i, label in enumerate(list(bad) + ["nan"]):
            path = f"/{i}" if label != "nan" else "/nan"
            with self.subTest(label), self.assertRaises(ValueError):
                OpenAIEmbedding(stub.base + path, "e").embed(["a", "b"])
        with self.assertRaises(ValueError):
            OpenAIEmbedding(stub.base + "/size", "e", dimensions=3).embed(["a", "b"])

    def test_speech(self):
        wav = silent_wav(0.1)
        stub = Stub(self, {"/v1/audio/speech": lambda h: (200, {"Content-Type": "audio/wav"}, wav),
                           "/v2/audio/speech": lambda h: (200, {"Content-Type": "audio/mpeg"}, b"ID3 not a wav file")})
        audio, meta = OpenAISpeech(stub.base + "/v1", "tts", voice="alto").synthesize(None, "燈亮了", "zh-Hant")
        self.assertEqual(audio, wav)
        self.assertEqual(meta, {"format": "wav", "bytes": len(wav), "voice": "alto"})
        self.assertEqual(json.loads(stub.requests[0]["body"]), {"model": "tts", "voice": "alto", "input": "燈亮了",
                                                                "response_format": "wav"})
        with self.assertRaises(ValueError):
            OpenAISpeech(stub.base + "/v2", "tts", voice="alto").synthesize(None, "x")
        for voice, text, lang in ((None, "x", None), ("a b", "x", None), ("alto", "", None), ("alto", "x", "not a tag")):
            with self.subTest(voice=voice, text=text, lang=lang), self.assertRaises(ValueError):
                OpenAISpeech(stub.base + "/v1", "tts").synthesize(voice, text, lang)
        self.assertEqual(len(stub.requests), 2)                      # the refusals sent nothing

    def test_transcription_is_multipart(self):
        clip = silent_wav(0.05)
        stub = Stub(self, {"/v1/audio/transcriptions": json_answer({"text": "燈亮了"}),
                           "/v2/audio/transcriptions": json_answer({"words": []})})
        self.assertEqual(OpenAITranscription(stub.base + "/v1", "asr").transcribe(clip, "zh"), "燈亮了")
        request = stub.requests[0]
        self.assertTrue(request["headers"]["Content-Type"].startswith("multipart/form-data; boundary=seed-"))
        message = email.parser.BytesParser(policy=email.policy.HTTP).parsebytes(
            b"Content-Type: " + request["headers"]["Content-Type"].encode() + b"\r\n\r\n" + request["body"])
        parts = {part.get_param("name", header="content-disposition"): part for part in message.iter_parts()}
        self.assertEqual(sorted(parts), ["file", "language", "model", "response_format"])
        self.assertEqual(parts["file"].get_content(), clip)
        self.assertEqual(parts["file"].get_filename(), "audio.wav")
        self.assertEqual((parts["model"].get_content().strip(), parts["language"].get_content().strip()), ("asr", "zh"))
        with self.assertRaises(ValueError):
            OpenAITranscription(stub.base + "/v2", "asr").transcribe(clip)
        for audio, lang in ((b"", None), ("text", None), (clip, "zh\r\nX: y")):
            with self.subTest(lang=lang), self.assertRaises(ValueError):
                OpenAITranscription(stub.base + "/v1", "asr").transcribe(audio, lang)

    def test_multipart_values_cannot_break_out_of_their_part(self):
        body, kind = encode_multipart({"model": "m"}, {"file": ("audio.wav", "audio/wav", b"--seed-" * 10)})
        boundary = kind.split("boundary=")[1].encode()
        self.assertEqual(body.count(b"--" + boundary), 3)             # two parts and the closing line
        with self.assertRaises(ValueError):
            encode_multipart({"model": "m\r\n--x"}, {})

    def test_decide(self):
        answers = {"status": "selected", "answers": {"pick": {"choice": "b", "probability": 0.7}}}
        stub = Stub(self, {"/v1/decide": json_answer(answers), "/v2/decide": json_answer(
            {"status": "selected", "answers": {"pick": {"choice": "z"}}})})
        model = DecisionHTTP(stub.base + "/v1", "judge")
        self.assertEqual(model.evaluate({"scene": "霧"}, QUESTIONS),
                         {"status": "selected", "answers": {"pick": {"choice": "b", "yes": None, "probability": 0.7}}})
        self.assertEqual(json.loads(stub.requests[0]["body"]), {"model": "judge", "state": {"scene": "霧"},
                                                                "questions": QUESTIONS})
        self.assertEqual(DecisionHTTP(stub.base + "/v2").evaluate({}, QUESTIONS)["status"], "error")   # not a candidate
        self.assertNotIn("model", json.loads(stub.requests[1]["body"]))
        too_big = DecisionHTTP(stub.base + "/v1").evaluate({"x": "y" * 30000}, QUESTIONS)
        self.assertEqual(too_big["status"], "error")
        self.assertEqual(len(stub.requests), 2)                       # refused before it was sent


if __name__ == "__main__":
    unittest.main()
