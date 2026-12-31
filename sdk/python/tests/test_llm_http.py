#!/usr/bin/env python3
"""The one HTTP client's rules, each against a local stub server (127.0.0.1 only; nothing else is contacted).

    python sdk/python/tests/test_llm_http.py
"""

from __future__ import annotations

import contextlib
import email.parser
import email.policy
import email.utils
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
from theseed.llm import (MAX_HEADER_BYTES, MAX_HEADERS, MAX_RESPONSE_BYTES, RESERVED_HEADERS,  # noqa: E402
                         USER_AGENT, DecisionHTTP, Endpoint, ModelSet, OpenAICompatible, OpenAIEmbedding, OpenAISpeech,
                         OpenAITranscription, TextBackedDecision, TypedQuestionsHTTP, bind_session, check_headers,
                         check_user_agent,
                         encode_multipart, error_category, new_session_id, parse_header_options, resolve_api_key,
                         silent_wav, told_of_refusals, too_many)

KEY = "seed-test-key-7f3a9c"
UUID4 = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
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


def raw_server(case: unittest.TestCase, answer: bytes) -> int:
    """A local TCP server (127.0.0.1) that reads one request whole (its head, then its Content-Length body), sends
    `answer` as it is and closes; its port."""
    import socket
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    case.addCleanup(server.close)

    def serve():
        try:
            connection, _ = server.accept()
        except OSError:
            return
        with connection:
            connection.settimeout(10)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = connection.recv(65536)
                if not chunk:
                    break
                data += chunk
            head, _, body = data.partition(b"\r\n\r\n")
            length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
            while length and len(body) < int(length.group(1)):
                chunk = connection.recv(65536)
                if not chunk:
                    break
                body += chunk
            if answer:
                connection.sendall(answer)
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    case.addCleanup(thread.join, 10)
    return server.getsockname()[1]


def slow_server(case: unittest.TestCase, pieces: list[bytes], pause: float) -> int:
    """A local TCP server (127.0.0.1) that reads one request whole, then sends `pieces` one after another with `pause`
    seconds before each, and closes; it stops early when the client has gone away. Its port."""
    import socket
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    case.addCleanup(server.close)

    def serve():
        try:
            connection, _ = server.accept()
        except OSError:
            return
        with connection:
            connection.settimeout(10)
            # Each piece goes out as it is sent: with Nagle's rule a small piece waits for the client's delayed
            # acknowledgement (up to some 200 ms on macOS), and twenty of them would outlast the timeout.
            connection.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            data = b""
            while b"\r\n\r\n" not in data:
                chunk = connection.recv(65536)
                if not chunk:
                    return
                data += chunk
            head, _, body = data.partition(b"\r\n\r\n")
            length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
            while length and len(body) < int(length.group(1)):
                chunk = connection.recv(65536)
                if not chunk:
                    return
                body += chunk
            for piece in pieces:
                time.sleep(pause)
                try:
                    connection.sendall(piece)
                except OSError:                      # the client gave up: nothing more to send
                    return
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    case.addCleanup(thread.join, 30)
    return server.getsockname()[1]


def bytewise(data: bytes) -> list[bytes]:
    return [data[i:i + 1] for i in range(len(data))]


#: Addresses of TEST-NET-1 (RFC 5737): a host the stand-in resolver below names by them is one that never answers, or
#: (SLOW_REFUSAL) one that refuses the connection, but only after 0.8 seconds.
UNREACHABLE = ("192.0.2.1", "192.0.2.2", "192.0.2.3")
SLOW_REFUSAL = "192.0.2.9"


@contextlib.contextmanager
def resolving(name: str, addresses: list[str]):
    """`name` resolved to `addresses` (in that order) and every other name as it is; a connection to an address of
    UNREACHABLE waits as long as its socket's timeout lets it (at most five seconds), then fails as an unanswered one
    does; one to SLOW_REFUSAL is refused after 0.8 seconds. Nothing leaves this machine: those addresses are never
    really connected to."""
    import socket
    real_resolve, real_connect = socket.getaddrinfo, socket.socket.connect

    def resolve(host, port, *args, **kwargs):
        if host != name:
            return real_resolve(host, port, *args, **kwargs)
        return [(socket.AF_INET, socket.SOCK_STREAM, socket.IPPROTO_TCP, "", (address, port)) for address in addresses]

    def connect(sock, address):
        if address[0] in UNREACHABLE:
            time.sleep(min(sock.gettimeout() or 5, 5))
            raise TimeoutError("timed out")
        if address[0] == SLOW_REFUSAL:
            time.sleep(0.8)
            raise ConnectionRefusedError("refused")
        return real_connect(sock, address)
    with mock.patch("socket.getaddrinfo", resolve), mock.patch.object(socket.socket, "connect", connect):
        yield


def self_signed(case: unittest.TestCase) -> Path:
    """A directory holding cert.pem and key.pem: a self-signed certificate for 127.0.0.1 made now with the openssl
    command (the test is skipped, saying why, when there is none or it cannot make one), removed after the test."""
    import shutil
    import subprocess
    import tempfile
    openssl = shutil.which("openssl")
    if openssl is None:
        case.skipTest("no openssl command to make a self-signed certificate with")
    where = Path(tempfile.mkdtemp(prefix="seed-tls-"))
    case.addCleanup(shutil.rmtree, where, True)
    done = subprocess.run([openssl, "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-days", "1",
                           "-keyout", str(where / "key.pem"), "-out", str(where / "cert.pem"), "-subj", "/CN=127.0.0.1",
                           "-addext", "subjectAltName=IP:127.0.0.1"], capture_output=True, timeout=120)
    if done.returncode != 0:
        case.skipTest("openssl could not make a self-signed certificate: "
                      + done.stderr.decode("utf-8", "replace").strip()[-160:])
    return where


def tls_server(case: unittest.TestCase, certificate: Path, pieces: list[bytes] | None, pause: float = 0.0) -> int:
    """A local TLS server (127.0.0.1) for one connection, with the certificate of `certificate`: with `pieces` None it
    takes the connection and never says a word (the handshake never comes); otherwise it completes the handshake, reads
    one request whole and sends `pieces` with `pause` seconds before each, then closes. Its port."""
    import socket
    import ssl
    context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    context.load_cert_chain(str(certificate / "cert.pem"), str(certificate / "key.pem"))
    server = socket.socket()
    server.bind(("127.0.0.1", 0))
    server.listen(4)
    case.addCleanup(server.close)
    held = []

    def serve():
        try:
            connection, _ = server.accept()
        except OSError:
            return
        if pieces is None:
            held.append(connection)
            return
        with connection:
            connection.settimeout(10)
            try:
                tls = context.wrap_socket(connection, server_side=True)
            except OSError:                          # the client gave up during the handshake
                return
            with tls:
                data = b""
                while b"\r\n\r\n" not in data:
                    chunk = tls.recv(65536)
                    if not chunk:
                        return
                    data += chunk
                head, _, body = data.partition(b"\r\n\r\n")
                length = re.search(rb"(?im)^content-length:\s*(\d+)", head)
                while length and len(body) < int(length.group(1)):
                    chunk = tls.recv(65536)
                    if not chunk:
                        return
                    body += chunk
                for piece in pieces:
                    time.sleep(pause)
                    try:
                        tls.sendall(piece)
                    except OSError:
                        return
    thread = threading.Thread(target=serve, daemon=True)
    thread.start()
    case.addCleanup(thread.join, 30)
    case.addCleanup(lambda: [connection.close() for connection in held])
    return server.getsockname()[1]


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

    def test_a_redirect_the_library_would_refuse_or_fail_on_is_answered_with_its_status_alone(self):
        """urllib's own redirect handler refuses some targets (another scheme) before it asks whether to follow, and
        fails outright on a malformed one: either way its exception would carry the server's Location, its headers and
        an open response. Every redirect status is answered by the client itself, from the status alone."""
        cases = [(301, "ftp://user:s3cret@example.invalid/x?token=s3cret"), (302, "http://[s3cret/x"),
                 (303, "file:///s3cret/passwd"), (307, "javascript:s3cret()"), (308, "ftp://example.invalid/s3cret")]
        for status, location in cases:
            stub = Stub(self, {"/v1/embeddings": lambda h, s=status, loc=location: (s, {"Location": loc,
                                                                                        "X-Echo": "s3cret"}, b"s3cret")})
            with self.subTest(status=status, location=location):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    OpenAIEmbedding(stub.base + "/v1", "e", api_key=KEY).embed(["a"])
                error = caught.exception
                shown = " ".join(str(part) for part in (error, repr(error), error.url, error.msg, error.hdrs, error.reason))
                self.assertNotIn("s3cret", shown)
                self.assertEqual(error.code, status)
                self.assertTrue(error.fp.closed)                       # settled: nothing of the answer is kept open
                self.assertEqual(error_category(error), f"HTTPError, HTTP {status}")

    def test_a_vector_with_a_number_too_large_for_a_float_is_malformed(self):
        huge = json.dumps({"data": [{"index": 0, "embedding": [0.5, 10 ** 401]}]}).encode("ascii")
        stub = Stub(self, {"/v1/embeddings": lambda h: (200, {"Content-Type": "application/json"}, huge)})
        with self.assertRaises(ValueError) as caught:
            OpenAIEmbedding(stub.base + "/v1", "e").embed(["a"])
        self.assertIn("malformed embeddings", str(caught.exception))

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

    def test_a_refusal_for_being_too_many_says_how_long_to_wait_as_a_number(self):
        soon = email.utils.formatdate(time.time() + 90, usegmt=True)
        for status, said, seconds in ((429, "49", 49), (503, " 7 ", 7), (429, "0", 0), (429, "999999999", 86_400), (429, soon, 90),
                                      (429, time.asctime(time.gmtime(time.time() + 90)), 90),
                                      (429, "Sat, 01 Jan 2000 00:00:00 GMT", 0), (429, None, None), (429, f"soon {KEY}", None), (429, "-5", None),
                                      (429, "1.5", None), (429, "٤٩", None), (500, "49", None)):
            with self.subTest(status=status, said=said):
                stub = Stub(self, {"/v1/embeddings": lambda _h, a=(status, said): (a[0], {} if a[1] is None else {"Retry-After": a[1].encode().decode("latin-1")}, b"later")})
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    OpenAIEmbedding(stub.base + "/v1", "m").embed(["x"])
                self.assertEqual(caught.exception.code, status)
                self.assertEqual(caught.exception.retry_after if seconds is None else round(caught.exception.retry_after, -1 if seconds == 90 else 0), seconds)
                self.assertNotIn(KEY, repr(vars(caught.exception)))

    def test_whoever_listens_hears_of_every_refusal_though_its_adapter_raises_nothing(self):
        stub = Stub(self, {f"/v1/{path}": lambda _h, a=answer: a for path, answer in (
            ("decide", (429, {"Retry-After": "9"}, b"")), ("chat/completions", (503, {"Retry-After": "4"}, b"")), ("embeddings", (503, {}, b"")))})
        heard = []
        with told_of_refusals(heard.append):
            for decision in (DecisionHTTP(stub.base + "/v1"), TextBackedDecision(OpenAICompatible(stub.base + "/v1", "m"))):
                self.assertEqual(decision.evaluate({}, QUESTIONS)["status"], "error")
            with self.assertRaises(urllib.error.HTTPError) as caught:
                OpenAIEmbedding(stub.base + "/v1", "m").embed(["x"])
        self.assertEqual((heard, too_many(caught.exception)), ([9, 4], False))
        DecisionHTTP(stub.base + "/v1").evaluate({}, QUESTIONS)
        self.assertEqual(heard, [9, 4])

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

    def test_a_key_or_a_url_a_request_cannot_carry_is_refused_when_configured_without_quoting_it(self):
        """A key with a line break, a space or a character a header cannot hold, and a URL whose path or query holds
        a space, a control character or what is not ASCII, are refused when the endpoint is made: the message quotes
        neither, and no other error travels with it (as context or cause) that would."""
        secret = "SECRET-7f3a"
        for key in (f"sk-{secret}\nX", f"sk-{secret} ", f"sk-{secret}ē", f"sk-{secret}\x00", f"\t{secret}"):
            with self.subTest(key=repr(key)), self.assertRaises(ValueError) as caught:
                Endpoint("http://127.0.0.1:9/v1", api_key=key)
            self.assert_quiet(caught.exception, secret)
        for url in (f"http://127.0.0.1:9/v1 path?token={secret}", f"http://127.0.0.1:9/v1/\x01?sig={secret}",
                    f"http://127.0.0.1:9/v1/燈?sig={secret}", f"http://127.0.0.1:9/v1?sig={secret}\n",
                    f"http://127.0.0.1:9/v1?a=\t{secret}", f"http://127.0.0.1:9/{secret}\x7f"):
            with self.subTest(url=repr(url)), self.assertRaises(ValueError) as caught:
                OpenAICompatible(url, "m")
            self.assert_quiet(caught.exception, secret)
        Endpoint("http://127.0.0.1:9/v1?api-version=2024-01-01&a=%E7%87%88", api_key="sk-abc_DEF.123~+/=")   # all fine

    def assert_quiet(self, failure: BaseException, secret: str) -> None:
        """Nothing `failure` says, carries or chains holds `secret`."""
        seen = set()
        while failure is not None and id(failure) not in seen:
            seen.add(id(failure))
            shown = [str(failure), repr(failure), error_category(failure), repr(failure.args)]
            shown += [repr(getattr(failure, name, "")) for name in ("object", "reason", "filename", "partial", "line")]
            self.assertFalse([s for s in shown if secret in s], shown)
            failure = failure.__cause__ or failure.__context__

    def test_a_transport_or_protocol_failure_says_its_category_and_carries_nothing_else(self):
        """What reaches a caller of the client is a URLError that says the failure's category (and an HTTPError its
        status) and nothing the request or the endpoint carried: a status line the endpoint made up, a connection
        closed early, a body cut short. Nothing else is chained to it."""
        secret = "SECRET-ECHO-7f3a"
        answers = {"made-up status line": (b"HTTP/1.1 2OO " + secret.encode() + b"\r\n\r\n", "BadStatusLine"),
                   "not HTTP at all": (secret.encode() + b" " + KEY.encode() + b"\r\n\r\n", "BadStatusLine"),
                   "closed at once": (b"", "RemoteDisconnected"),
                   "a body cut short": (b"HTTP/1.1 200 OK\r\nContent-Length: 100\r\n\r\n{\"" + secret.encode(),
                                        "IncompleteRead")}
        for label, (answer, category) in answers.items():
            with self.subTest(label):
                port = raw_server(self, answer)
                endpoint = Endpoint(f"http://127.0.0.1:{port}/v1?sig={secret}", api_key=KEY)
                with self.assertRaises(urllib.error.URLError) as caught:
                    endpoint.post_json("x", {"q": 1})
                failure = caught.exception
                self.assertEqual(error_category(failure), category)
                self.assertIsNone(failure.__cause__)
                self.assertIsNone(failure.__context__)
                self.assert_quiet(failure, secret)
                self.assert_quiet(failure, KEY)
        refused = Endpoint(f"http://127.0.0.1:9/v1?sig={secret}", api_key=KEY)          # nothing listens on port 9
        with self.assertRaises(urllib.error.URLError) as caught:
            refused.post_json("x", {})
        self.assertEqual(error_category(caught.exception), "URLError (ConnectionRefusedError)")
        self.assertIsNone(caught.exception.__context__)
        self.assert_quiet(caught.exception, secret)

    def test_a_request_ends_at_its_timeout_however_slowly_the_answer_comes(self):
        """The timeout is one deadline for the whole request, not a limit on each read: an endpoint that answers a few
        bytes at a time, each piece well inside the timeout, is cut off at the deadline wherever it is in its answer
        (the status line, the headers, a body with a length, a chunked body, a body that ends with the connection),
        through the client and through an adapter; an answer that is slow but whole within the timeout still comes."""
        text = b'"' + b"x" * 30 + b'"'                                    # valid JSON: a slow answer would be accepted
        chunked = b"".join(b"1\r\n" + byte + b"\r\n" for byte in bytewise(text)) + b"0\r\n\r\n"
        status = bytewise(b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n") + [b"{}"]
        headers = [b"HTTP/1.1 200 OK\r\n"] + [b"X-Drip-%d: 1\r\n" % n for n in range(30)] + [b"Content-Length: 2\r\n\r\n{}"]
        length = [b"HTTP/1.1 200 OK\r\nContent-Length: %d\r\n\r\n" % len(text)] + bytewise(text)
        chunks = [b"HTTP/1.1 200 OK\r\nTransfer-Encoding: chunked\r\n\r\n"] + [chunked[i:i + 6]
                                                                              for i in range(0, len(chunked), 6)]
        closing = [b"HTTP/1.1 200 OK\r\nConnection: close\r\n\r\n"] + bytewise(text)
        timeout, pause = 0.6, 0.12                       # every piece comes well inside the timeout: 30 of them do not

        def post(port):
            return Endpoint(f"http://127.0.0.1:{port}/v1", timeout=timeout).post_json("x", {"q": 1})

        def embed(port):
            return OpenAIEmbedding(f"http://127.0.0.1:{port}/v1", "e", timeout=timeout).embed(["a"])

        def chat(port):
            return OpenAICompatible(f"http://127.0.0.1:{port}/v1", "m", timeout=timeout).chat_json([], {}, "t")
        cases = [("the status line, a byte at a time", status, post), ("the headers, a line at a time", headers, post),
                 ("a body with a length, a byte at a time", length, post),
                 ("a chunked body, a chunk at a time", chunks, post),
                 ("a body until the connection closes, a byte at a time", closing, post),
                 ("the headers, through the embedding adapter", headers, embed),
                 ("a body with a length, through the text adapter", length, chat)]
        for label, pieces, call in cases:
            with self.subTest(label):
                port = slow_server(self, pieces, pause)
                started = time.monotonic()
                with self.assertRaises(urllib.error.URLError) as caught:
                    call(port)
                elapsed = time.monotonic() - started
                self.assertLess(elapsed, timeout + 1.0, "the answer was waited for past the timeout")
                self.assertIn("TimeoutError", error_category(caught.exception))
                self.assertIsNone(caught.exception.__context__)
        with self.subTest("a slow connection, then a request the endpoint never reads"):
            import socket
            server = socket.socket()
            server.bind(("127.0.0.1", 0))
            server.listen(4)
            self.addCleanup(server.close)
            held = []                                           # accepted and never read: the send fills the buffers
            accepting = threading.Thread(target=lambda: held.append(server.accept()[0]), daemon=True)
            accepting.start()
            self.addCleanup(lambda: [connection.close() for connection in held])
            real = socket.socket.connect

            def slow_connect(sock, address):
                time.sleep(0.8)                                  # most of the time goes in connecting
                return real(sock, address)
            started = time.monotonic()
            with mock.patch.object(socket.socket, "connect", slow_connect), \
                    self.assertRaises(urllib.error.URLError) as caught:
                Endpoint(f"http://127.0.0.1:{server.getsockname()[1]}/v1", timeout=1.0).post(
                    "x", b"x" * (64 << 20), "application/octet-stream")
            self.assertLess(time.monotonic() - started, 1.6, "the send was given a whole timeout of its own")
            self.assertIn("TimeoutError", error_category(caught.exception))
        # Twenty pauses of 0.05 s are a second in theory; a laptop that coalesces its timers can take three, so the
        # deadline is well above that: what is checked is that a slow answer within it is not cut, not how fast.
        for label, pieces, limit in (("slow but whole within the timeout", bytewise(b"HTTP/1.1 200 OK\r\n")
                                      + [b"Content-Length: 2\r\n\r\n", b"{", b"}"], 10.0),
                                     ("at once", [b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"], 0.6)):
            with self.subTest(label):
                port = slow_server(self, pieces, 0.05 if len(pieces) > 1 else 0)
                self.assertEqual(Endpoint(f"http://127.0.0.1:{port}/v1", timeout=limit).post_json("x", {}), {})

    def test_a_request_ends_at_its_timeout_whatever_its_host_resolves_to(self):
        """The one deadline covers every address the host resolves to: an address that never answers takes what is left
        of the request's time, never a whole timeout of its own, so a host with several of them, or with a working one
        after them, is given up at the deadline (a TransportFailure saying TimeoutError)."""
        import socket
        answer = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
        timeout = 1.0
        for label, addresses in (("three addresses that never answer", list(UNREACHABLE)),
                                 ("two that never answer, then one that does", [*UNREACHABLE[:2], "127.0.0.1"]),
                                 ("one refused after most of the time, then one that never answers",
                                  [SLOW_REFUSAL, UNREACHABLE[0]])):
            with self.subTest(label), resolving("seed-model.invalid", addresses):
                listener = socket.socket()                   # connected to, if it is reached in time at all
                listener.bind(("127.0.0.1", 0))
                listener.listen(4)
                self.addCleanup(listener.close)
                port = listener.getsockname()[1]
                started = time.monotonic()
                with self.assertRaises(urllib.error.URLError) as caught:
                    Endpoint(f"http://seed-model.invalid:{port}/v1", timeout=timeout).post_json("x", {})
                self.assertLess(time.monotonic() - started, timeout + 0.6, "an address got a whole timeout of its own")
                self.assertIn("TimeoutError", error_category(caught.exception))
        with self.subTest("one that answers, first"), resolving("seed-model.invalid", ["127.0.0.1", *UNREACHABLE]):
            port = raw_server(self, answer)
            self.assertEqual(Endpoint(f"http://seed-model.invalid:{port}/v1", timeout=timeout).post_json("x", {}), {})

    def test_the_deadline_holds_over_tls_from_the_connection_to_the_last_byte(self):
        """Over HTTPS (a local endpoint with a self-signed certificate made for the test), the handshake waits only for
        what is left of the request's time after connecting, and the answer is read within the same deadline: a slow
        connection followed by a handshake that never comes, and an answer sent a byte at a time, each end at the
        deadline; an answer that comes at once is read as it is."""
        import socket
        import ssl
        certificate = self_signed(self)
        trusted = lambda *args, **kwargs: ssl.create_default_context(cafile=str(certificate / "cert.pem"))
        answer = b"HTTP/1.1 200 OK\r\nContent-Length: 2\r\n\r\n{}"
        timeout = 1.0
        with mock.patch("ssl._create_default_https_context", trusted):
            with self.subTest("an answer at once"):
                port = tls_server(self, certificate, [answer])
                self.assertEqual(Endpoint(f"https://127.0.0.1:{port}/v1", timeout=timeout).post_json("x", {}), {})
            real_connect = socket.socket.connect

            def slow_connect(sock, address):
                time.sleep(0.9)                               # most of the time goes in connecting
                return real_connect(sock, address)
            for label, pieces, slow in (("a slow connection, then a handshake that never comes", None, True),
                                        ("an answer a byte at a time", bytewise(answer), False)):
                with self.subTest(label):
                    port = tls_server(self, certificate, pieces, pause=0.1)
                    endpoint = Endpoint(f"https://127.0.0.1:{port}/v1", timeout=timeout)
                    started = time.monotonic()
                    with contextlib.ExitStack() as stack:
                        if slow:
                            stack.enter_context(mock.patch.object(socket.socket, "connect", slow_connect))
                        with self.assertRaises(urllib.error.URLError) as caught:
                            endpoint.post_json("x", {})
                    self.assertLess(time.monotonic() - started, timeout + 0.6, "waited past the deadline")
                    self.assertIn("TimeoutError", error_category(caught.exception))

    def test_the_key_comes_from_a_seed_variable_only(self):
        without_seed = {k: v for k, v in os.environ.items() if not k.upper().startswith("SEED_")}   # Windows keeps SystemRoot
        with mock.patch.dict(os.environ, {**without_seed, "SEED_LLM_API_KEY": "a", "SEED_VOICE_KEY": "b",
                                          "OPENAI_API_KEY": "c"}, clear=True):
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


class HeaderTests(unittest.TestCase):
    """Extra request headers: sent as configured, `{session}` one random id per session, never shown, and refused when
    they would carry credentials, frame the request or break the header line."""

    def test_extra_headers_go_with_every_request_of_every_adapter(self):
        stub = Stub(self, every_route())
        for call in every_adapter(stub.base, headers={"X-Example-Session": "{session}", "X-Tenant": "lamps"}):
            call()
        self.assertEqual(len(stub.requests), 5)
        ids = set()
        for request in stub.requests:
            with self.subTest(request["path"]):
                self.assertEqual(sent(request, "X-Tenant"), ["lamps"])
                (session,) = sent(request, "X-Example-Session")
                self.assertRegex(session, UUID4)
                ids.add(session)
                self.assertEqual(sent(request, "User-Agent"), [USER_AGENT])
        self.assertEqual(len(ids), 5)                    # an adapter made alone has its own id

    def test_session_is_one_random_id_for_each_session(self):
        stub = Stub(self, every_route())
        model = OpenAICompatible(stub.base + "/v1", "m", headers={"X-Example-Session": "conv-{session}"})
        model.chat_json([], {}, "t")
        model.chat_json([], {}, "t")
        first, second = new_session_id(), new_session_id()
        self.assertNotEqual(first, second)
        self.assertRegex(first, UUID4)
        bound = bind_session(model, first)
        self.assertIsNot(bound, model)
        self.assertIs(bound.opener, model.opener)
        bound.chat_json([], {}, "t")
        bind_session(model, first).chat_json([], {}, "t")
        bind_session(model, second).chat_json([], {}, "t")
        said = [sent(r, "X-Example-Session")[0] for r in stub.requests]
        self.assertEqual(said[0], said[1])               # one adapter, one id
        self.assertEqual(said[2:], [f"conv-{first}", f"conv-{first}", f"conv-{second}"])
        self.assertNotEqual(said[0], said[2])
        plain = OpenAICompatible(stub.base + "/v1", "m", headers={"X-Tenant": "lamps"})
        self.assertIs(bind_session(plain, first), plain)              # nothing to bind
        stand_in = mock.MagicMock()
        self.assertIs(bind_session(stand_in, first), stand_in)        # only a class's own for_session binds
        self.assertIs(bind_session(None, first), None)
        with self.assertRaises(ValueError):
            bind_session(model, "not-an-id")
        models = ModelSet.from_config({"base_url": stub.base + "/v1", "embedding": {"model": "e"},
                                       "text": {"model": "t", "headers": {"X-Example-Session": "{session}"}},
                                       "decision": {"via": "text"}}, environ={})
        session_set = models.for_session(first)
        self.assertIsNot(session_set.text, models.text)
        self.assertIs(session_set.embedding, models.embedding)       # no {session} there
        self.assertIsInstance(session_set.decision, TextBackedDecision)
        stub.requests.clear()
        session_set.text.chat_json([], {}, "t")
        session_set.decision.evaluate({}, QUESTIONS)
        self.assertEqual([sent(r, "X-Example-Session") for r in stub.requests], [[first], [first]])
        quiet = ModelSet.from_config({"base_url": stub.base + "/v1", "text": {"model": "t"}}, environ={})
        self.assertIs(quiet.for_session(first), quiet)

    def test_a_header_breaking_a_rule_is_refused_without_quoting_it(self):
        secret = "s3cret"
        bad = [{name: secret} for name in RESERVED_HEADERS]
        bad += [{"authorization": secret}, {"PROXY-AUTHORIZATION": secret}, {"uSeR-aGeNt": secret},
                {f"X-{secret} bad": "1"}, {f"{secret}:x": "1"}, {"": secret}, {f"X-A\r\n{secret}": "1"},
                {f"X-{secret}\u71c8": "1"}, {"X-A": f"{secret}\r\nX-Injected: 1"}, {"X-A": f"{secret}\n"},
                {"X-A": f"{secret}\x00"}, {"X-A": f"{secret}\x7f"}, {"X-A": f"{secret}\t"}, {"X-A": f"{secret}\u71c8"},
                {"X-A": ""}, {"X-A": f" {secret}"}, {"X-A": f"{secret} "}, {"X-A": 7}, {"X-A": None}, {"X-A": [secret]},
                {"X-A": secret, "x-a": secret}, {f"X-{i}-{secret}": "1" for i in range(MAX_HEADERS + 1)},
                {"X-A": secret * 200}, {"X-A": secret + "{session}" * 30}]
        for headers in bad:
            builds = (lambda h: check_headers(h), lambda h: Endpoint("http://127.0.0.1:9/v1", headers=h),
                      lambda h: OpenAICompatible("http://127.0.0.1:9/v1", "m", headers=h),
                      lambda h: OpenAIEmbedding("http://127.0.0.1:9/v1", "e", headers=h),
                      lambda h: ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1",
                                                      "text": {"model": "t", "headers": h}}, environ={}))
            for build in builds:
                with self.subTest(headers=repr(headers)[:50]), self.assertRaises(ValueError) as caught:
                    build(headers)
                self.assertNotIn(secret, str(caught.exception))
        for shape in ("X-A: 1", ["X-A"], [("X-A", "1", "2")], 5):
            with self.subTest(shape=shape), self.assertRaises(ValueError):
                check_headers(shape)
        for options in ([secret], [f"{secret}:1"], ["=1"], [f"Cookie={secret}"], [f"X-A={secret}", f"x-A={secret}"]):
            with self.subTest(options=options), self.assertRaises(ValueError) as caught:
                parse_header_options(options)
            self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(parse_header_options(["X-A=1=2", "X-B={session}"]), (("X-A", "1=2"), ("X-B", "{session}")))
        self.assertEqual(len(check_headers({f"X-{i}": "1" for i in range(MAX_HEADERS)})), MAX_HEADERS)
        self.assertEqual(check_headers({"X-A": "v" * (MAX_HEADER_BYTES - 3)}), (("X-A", "v" * (MAX_HEADER_BYTES - 3)),))
        with self.assertRaises(ValueError):
            check_headers({"X-A": "v" * (MAX_HEADER_BYTES - 2)})
        for config, why in (({"headers": {"X-A": "1"}}, "unknown keys"),
                            ({"text": {"model": "t"}, "decision": {"via": "text", "headers": {"X-A": "1"}}}, "via text"),
                            ({"text": {"model": "t", "headers": "X-A: 1"}}, "object")):
            with self.subTest(config=config), self.assertRaises(ValueError) as caught:
                ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", **config}, environ={})
            self.assertIn(why, str(caught.exception))

    def test_header_values_never_appear_in_errors_reprs_or_logs(self):
        secret = "hdr-s3cret-91c2"
        headers = {"X-Example-Session": f"{secret}-{{session}}", "X-Token": secret}

        def leaky(handler):
            seen = " ".join(f"{k}={v}" for k, v in handler.headers.items())
            return 500, {"_reason": f"Broken {seen}", "X-Echo": seen}, f"echo {seen}".encode()
        stub = Stub(self, {path: leaky for path in every_route()})
        adapters = [OpenAICompatible(stub.base + "/v1", "m", headers=headers),
                    OpenAIEmbedding(stub.base + "/v1", "e", headers=headers),
                    OpenAISpeech(stub.base + "/v1", "s", voice="v", headers=headers),
                    OpenAITranscription(stub.base + "/v1", "r", headers=headers),
                    DecisionHTTP(stub.base + "/v1", headers=headers),
                    OpenAICompatible("http://127.0.0.1:9/v1", "m", headers=headers)]          # nothing listens there
        log = io.StringIO()
        handler = logging.StreamHandler(log)
        root = logging.getLogger()
        root.addHandler(handler)
        old_level = root.level
        root.setLevel(logging.DEBUG)
        shown = [repr(a) for a in adapters] + [repr(a.endpoint) for a in adapters]
        try:
            for call in (lambda: adapters[0].chat_json([], {}, "t"), lambda: adapters[1].embed(["a"]),
                         lambda: adapters[2].synthesize(None, "x"), lambda: adapters[3].transcribe(b"RIFF"),
                         lambda: adapters[5].chat_json([], {}, "t")):
                try:
                    call()
                except Exception as failure:          # whatever it is, what it says is checked
                    shown += [str(failure), repr(failure), error_category(failure)]
                    if isinstance(failure, urllib.error.HTTPError):
                        shown += [str(failure.reason), str(dict(failure.headers or {})), str(failure.url)]
                        self.assertTrue(failure.fp.closed)               # nothing the server sent is kept
            shown.append(json.dumps(adapters[4].evaluate({}, QUESTIONS)))
        finally:
            root.removeHandler(handler)
            root.setLevel(old_level)
        self.assertEqual(len(stub.requests), 5)
        self.assertTrue(all(sent(r, "X-Token") == [secret] for r in stub.requests))    # it was sent
        text = "\n".join(shown) + log.getvalue()
        self.assertNotIn(secret, text)
        self.assertIn("HTTPError, HTTP 500", text)
        self.assertEqual(adapters[0].endpoint.header_names, ("X-Example-Session", "X-Token"))


TYPED = {"m1": {"type": "yes_no", "instructions": "這段記憶和此刻相關嗎？", "criteria": {}},
         "who": {"type": "choice", "instructions": "誰先開口？", "criteria": {"warden": "燈守", "ferry": "擺渡人"}},
         "fog": {"type": "score", "instructions": "霧有多濃？",
                 "criteria": [["thin", "薄霧"], ["thick", "濃霧"], ["blind", "伸手不見五指"]]}}
LEGEND = {"0": "薄霧", "1": "濃霧", "2": "伸手不見五指"}


def typed_answers(**changes) -> dict:
    """A typed-questions service's reply to TYPED; `changes` replace whole answers (None: leave one out)."""
    answers = {"m1": {"type": "noul", "noul": 0.83},
               "who": {"type": "choice", "choice": "ferry", "confidence": 0.9, "probabilities": {"warden": 0.1, "ferry": 0.9}},
               "fog": {"type": "score", "score": 0.6, "confidence": 0.7, "legend": dict(LEGEND),
                       "probabilities": {"0": 0.2, "1": 0.7, "2": 0.1}}}
    for name, answer in changes.items():
        if answer is None:
            answers.pop(name)
        else:
            answers[name] = answer
    return {"answers": answers}


class TypedQuestionsTests(unittest.TestCase):
    """The typed-questions decision service: what goes out, and every rule its reply is read by."""

    def test_mixed_state_keys_are_reported_before_sending(self):
        model = TypedQuestionsHTTP("http://127.0.0.1:31011/typed", "judge-7")
        with mock.patch.object(Endpoint, "post_json") as send:
            result = model.evaluate({1: "北岸", "current": 1}, {"m1": TYPED["m1"]})
        send.assert_not_called()
        self.assertEqual((result["status"], result["answers"]), ("error", {}))
        self.assertIn("keys", result["error"])

    def evaluate(self, reply, state=None, questions=TYPED):
        """`questions` asked of a stub that answers `reply` (one stub per test, its reply replaced each time)."""
        if getattr(self, "stub", None) is None:
            self.stub = Stub(self, {"/inference/v1/typed": lambda handler: json_answer(self.reply)(handler)})
        self.reply = reply
        self.stub.requests.clear()
        model = TypedQuestionsHTTP(self.stub.base + "/inference/v1/typed?region=2", "judge-7", api_key=KEY)
        return model.evaluate({"此刻": "霧起了", "記憶": {"e-1": "燈亮了"}} if state is None else state, questions), self.stub

    def test_the_three_types_go_out_as_the_service_asks_them_and_come_back_checked(self):
        result, stub = self.evaluate(typed_answers())
        self.assertEqual(result, {"status": "selected", "answers": {
            "m1": {"choice": None, "yes": True, "probability": 0.83},
            "who": {"choice": "ferry", "yes": None, "probability": 0.9},
            "fog": {"choice": "thick", "yes": None, "probability": 0.7}}})
        (request,) = stub.requests
        self.assertEqual((request["method"], request["path"]), ("POST", "/inference/v1/typed?region=2"))  # nothing appended
        self.assertEqual(sent(request, "Authorization"), [f"Bearer {KEY}"])
        body = json.loads(request["body"])
        self.assertEqual(list(body), ["model", "state", "questions"])
        self.assertEqual(body["model"], "judge-7")
        self.assertEqual(body["state"], '{"此刻":"霧起了","記憶":{"e-1":"燈亮了"}}')                  # compact, sorted text
        self.assertEqual(body["questions"], {
            "m1": {"type": "noul", "instructions": "這段記憶和此刻相關嗎？"},
            "who": {"type": "choice", "instructions": "誰先開口？", "criteria": {"warden": "燈守", "ferry": "擺渡人"}},
            "fog": {"type": "score", "instructions": "霧有多濃？", "criteria": ["薄霧", "濃霧", "伸手不見五指"]}})
        self.assertEqual(json.loads(json.dumps(body["state"], sort_keys=True)), body["state"])

    def test_how_a_probability_becomes_an_answer(self):
        for p, yes in ((0.5, True), (0.4999, False), (1, True), (0, False)):
            result, _ = self.evaluate(typed_answers(m1={"type": "noul", "noul": p}))
            self.assertEqual(result["answers"]["m1"], {"choice": None, "yes": yes, "probability": float(p)})
        tie = {"type": "score", "score": 0.5, "confidence": 0.5, "legend": dict(LEGEND),
               "probabilities": {"0": 0.1, "1": 0.45, "2": 0.45}}
        self.assertEqual(self.evaluate(typed_answers(fog=tie))[0]["answers"]["fog"],
                         {"choice": "thick", "yes": None, "probability": 0.45})                   # a tie: the lower level
        some = {**tie, "probabilities": {"2": 0.3}}
        self.assertEqual(self.evaluate(typed_answers(fog=some))[0]["answers"]["fog"]["choice"], "blind")
        extra = typed_answers()
        extra["answers"]["unasked"] = {"type": "noul", "noul": 2}
        self.assertEqual(self.evaluate(extra)[0]["status"], "selected")                      # an answer not asked for is ignored

    def test_a_reply_that_breaks_a_rule_is_an_error_and_quotes_nothing(self):
        choice, score = typed_answers()["answers"]["who"], typed_answers()["answers"]["fog"]
        bad = {"off-list choice": typed_answers(who={**choice, "choice": "dragon"}),
               "probabilities of an unlisted key": typed_answers(who={**choice, "probabilities": {"dragon": 0.9, "ferry": 0.1}}),
               "the chosen key without a probability": typed_answers(who={**choice, "probabilities": {"warden": 0.1}}),
               "legend in another order": typed_answers(fog={**score, "legend": {"0": "濃霧", "1": "薄霧", "2": "伸手不見五指"}}),
               "legend with another label": typed_answers(fog={**score, "legend": {**LEGEND, "2": "sk-dragon"}}),
               "legend short of a level": typed_answers(fog={**score, "legend": {"0": "薄霧", "1": "濃霧"}}),
               "a level that was not sent": typed_answers(fog={**score, "probabilities": {"0": 0.2, "3": 0.8}}),
               "noul above 1": typed_answers(m1={"type": "noul", "noul": 1.2}),
               "noul as text": typed_answers(m1={"type": "noul", "noul": "0.8"}),
               "noul as a boolean": typed_answers(m1={"type": "noul", "noul": True}),
               "a negative confidence": typed_answers(who={**choice, "confidence": -0.1}),
               "no confidence": typed_answers(fog={k: v for k, v in score.items() if k != "confidence"}),
               "a level probability above 1": typed_answers(fog={**score, "probabilities": {"0": 1.5}}),
               "a score above 1": typed_answers(fog={**score, "score": 2}),
               "no score": typed_answers(fog={k: v for k, v in score.items() if k != "score"}),
               "a missing answer": typed_answers(fog=None),
               "the wrong type": typed_answers(m1={"type": "choice", "noul": 0.8}),
               "no type": typed_answers(m1={"noul": 0.8}),
               "an answer that is not an object": typed_answers(who=["ferry"]),
               "no answers": {"result": "ok"}, "answers that are a list": {"answers": []}, "a list": [1]}
        for label, reply in bad.items():
            with self.subTest(label):
                result, _ = self.evaluate(reply)
                self.assertEqual((result["status"], result["answers"]), ("error", {}))
                self.assertNotIn("dragon", result["error"])

    def test_a_request_that_breaks_a_rule_is_never_sent(self):
        stub = Stub(self, {"/typed": json_answer(typed_answers())})
        model = TypedQuestionsHTTP(stub.base + "/typed", "judge-7")
        too_big = model.evaluate({"x": "霧" * 9000}, TYPED)
        self.assertEqual((too_big["status"], too_big["answers"]), ("error", {}))
        self.assertIn("24576", too_big["error"])
        unlabelled = {"fog": {"type": "score", "instructions": "x", "criteria": [["thin", "薄霧"], ["thick", " "]]}}
        self.assertEqual(model.evaluate({}, unlabelled)["status"], "error")                  # a level's text is its label
        self.assertEqual(model.evaluate({}, {"q": {"type": "pick", "instructions": "x", "criteria": {}}})["status"], "error")
        self.assertEqual(stub.requests, [])                                                   # nothing was sent
        for name in ("", " ", "two\nlines", None):
            with self.subTest(model=name), self.assertRaises(ValueError):
                TypedQuestionsHTTP(stub.base + "/typed", name)

    def test_a_failed_call_is_an_error_result(self):
        stub = Stub(self, {"/typed": lambda h: (503, {}, b"busy"), "/text": lambda h: (200, {}, b"<html>busy</html>")})
        self.assertEqual(TypedQuestionsHTTP(stub.base + "/typed", "m").evaluate({}, TYPED),
                         {"status": "error", "answers": {}, "error": "HTTPError, HTTP 503"})
        self.assertEqual(TypedQuestionsHTTP(stub.base + "/text", "m").evaluate({}, TYPED)["status"], "error")
        self.assertEqual(TypedQuestionsHTTP("http://127.0.0.1:9/typed", "m").evaluate({}, TYPED)["error"],
                         "URLError (ConnectionRefusedError)")

    def test_a_models_file_names_the_service_by_its_whole_url(self):
        stub = Stub(self, {"/inference/v1/typed": json_answer(typed_answers())})
        url = stub.base + "/inference/v1/typed"
        models = ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "text": {"model": "t"},
                                       "decision": {"model": "judge-7", "endpoint": url,
                                                    "headers": {"X-Example-Session": "{session}"}}}, environ={})
        self.assertIsInstance(models.decision, TypedQuestionsHTTP)
        self.assertEqual(models.decision.endpoint.url(None), url)
        self.assertEqual(models.decision.evaluate({}, TYPED)["status"], "selected")
        self.assertRegex(sent(stub.requests[0], "X-Example-Session")[0], UUID4)
        for decision, why in (({"model": "d", "endpoint": url, "base_url": url}, "not both"),
                              ({"endpoint": url}, "needs a model"), ({"via": "text", "endpoint": url}, "do not go together"),
                              ({"model": "d", "endpoint": "ftp://h/x"}, "base URL must be"),
                              ({"model": "d", "endpoint": 7}, "endpoint must be text")):
            with self.subTest(decision=decision), self.assertRaises(ValueError) as caught:
                ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "text": {"model": "t"}, "decision": decision},
                                     environ={})
            self.assertIn(why, str(caught.exception))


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

    def test_an_embedding_endpoint_can_be_its_whole_url(self):
        answer = json_answer({"data": [{"index": 0, "embedding": [0.5, 0.5, 0.0, 0.0]}]})
        stub = Stub(self, {"/inference/v2/vectors": answer, "/v1/embeddings": answer})
        url = stub.base + "/inference/v2/vectors?tier=b"
        whole = OpenAIEmbedding(url, "vec-model", dimensions=4, route=None)
        self.assertEqual(whole.embed(["燈亮了"]), [[0.5, 0.5, 0.0, 0.0]])
        models = ModelSet.from_config({"base_url": stub.base + "/v1", "text": {"model": "t"},
                                       "embedding": {"model": "vec-model", "endpoint": url, "dimensions": 4}}, environ={})
        models.embedding.embed(["燈亮了"])
        ModelSet.from_config({"base_url": stub.base + "/v1", "embedding": {"model": "e"}}, environ={}).embedding.embed(["x"])
        self.assertEqual([r["path"] for r in stub.requests], ["/inference/v2/vectors?tier=b"] * 2 + ["/v1/embeddings"])
        self.assertEqual([json.loads(r["body"]).get("dimensions") for r in stub.requests], [4, 4, None])
        for section, why in (({"model": "e", "endpoint": url, "base_url": url}, "not both"),
                             ({"model": "e", "endpoint": "file:///etc/x"}, "base URL must be")):
            with self.subTest(section=section), self.assertRaises(ValueError) as caught:
                ModelSet.from_config({"embedding": section}, environ={})
            self.assertIn(why, str(caught.exception))
        with self.assertRaises(ValueError) as caught:                         # the text model takes a base URL only
            ModelSet.from_config({"text": {"model": "t", "endpoint": url}}, environ={})
        self.assertIn("unknown keys", str(caught.exception))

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
