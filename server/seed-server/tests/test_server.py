#!/usr/bin/env python3
"""The seed-server, in this process on 127.0.0.1 (offline): the token, the routes, the limits, the sessions, and answers
that are byte for byte the stdio transport's for the same requests.

    python server/seed-server/tests/test_server.py
"""

from __future__ import annotations

import contextlib
import http.client
import io
import itertools
import json
import os
import shutil
import signal
import socket
import stat
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted((REPO / "sdk" / "python").glob("*/src"))] + [str(HERE.parent / "src")]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.mcp.stdio import SeedServer  # noqa: E402
from theseed.mcp.tools import SeedTools  # noqa: E402
from theseed_server import token as tokens  # noqa: E402
from theseed_server.app import Handler, start  # noqa: E402
from theseed_server.settings import Settings, read_config  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
WINDOWS = os.name == "nt"
WORLD = 'display_name: 測試世界\nruleset:\n  magic_system: none\n'
ZONE_FILES = {
    "README.md": '---\nzone_id: "zone-x"\nname: "X"\n---\n\n# X\n',
    "environment.yaml": ('zone_id: "zone-x"\natmosphere:\n  temperature_c: 18\nhearing:\n  layers: [wind]\n'
                         "touch:\n  ground_materials: [stone]\nsmell:\n  ambient_scents: [moss]\nvision:\n  sky_preset: clear\n"),
}


def initialize(version: str = "2025-11-25", rid=1) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "initialize",
            "params": {"protocolVersion": version, "capabilities": {}, "clientInfo": {"name": "test", "version": "1"}}}


def call(rid, tool, **arguments) -> dict:
    return {"jsonrpc": "2.0", "id": rid, "method": "tools/call", "params": {"name": tool, "arguments": arguments}}


HEADER_CAP = 64 * 1024      # what a header block may hold in all: every line after the request line, its empty line too


def header_block(size: int, *, width: int = 1024, first: bytes = b"Host: x") -> bytes:
    """A header block of exactly `size` bytes, its empty line included: `first` (one or more header lines), then
    padding headers of `width` bytes each, the last one sized to fit."""
    end = b"\r\n"
    head, tail = first + end, end
    left, lines = size - len(head) - len(tail), []
    while left:
        take = width if left >= width + 32 else left
        prefix = b"X-Pad-%03d: " % len(lines)
        lines.append(prefix + b"a" * (take - len(prefix) - len(end)) + end)
        left -= take
    block = head + b"".join(lines) + tail
    assert len(block) == size, (len(block), size)
    return block


class Running(unittest.TestCase):
    """A server started in this process, served from a thread, stopped and closed when the test ends."""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-server-")))
        self.addCleanup(shutil.rmtree, self.base, True)

    def start(self, root: Path = EXAMPLE, **overrides):
        self.log = io.StringIO()
        settings = Settings(root=root, data=self.base / "data", checkout=REPO, port=0, **overrides).check()
        server, app, made = start(settings, log=self.log)
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()

        def stop():
            server.shutdown()
            server.server_close()
            app.close()
        self.addCleanup(stop)
        self.server, self.app, self.made = server, app, made
        self.port = server.server_address[1]
        return app

    def request(self, method: str, path: str, body=None, headers: dict | None = None, auth: str | None = "token"):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=60)
        try:
            sent = dict(headers or {})
            if auth == "token":
                sent["Authorization"] = f"Bearer {self.app.token}"
            elif auth is not None:
                sent["Authorization"] = auth
            data = None
            if body is not None:
                data = body if isinstance(body, bytes) else json.dumps(body).encode("utf-8")
                sent.setdefault("Content-Type", "application/json")
                sent.setdefault("Accept", "application/json, text/event-stream")
            connection.request(method, path, body=data, headers=sent)
            answer = connection.getresponse()
            return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()
        finally:
            connection.close()

    def rpc(self, message, sid: str | None = None, version: str | None = None, **headers):
        sent = dict(headers)
        if sid is not None:
            sent["Mcp-Session-Id"] = sid
        if version is not None:
            sent["MCP-Protocol-Version"] = version
        return self.request("POST", "/mcp", message, sent)

    def session(self, version: str = "2025-11-25") -> str:
        status, headers, body = self.rpc(initialize(version))
        self.assertEqual(status, 200, body)
        sid = headers["mcp-session-id"]
        self.assertEqual(self.rpc({"jsonrpc": "2.0", "method": "notifications/initialized"}, sid)[0], 202)
        return sid


class TokenTests(Running):
    def test_the_token_is_made_once_privately_and_shown_only_by_its_fingerprint(self):
        self.start()
        token_file = self.base / "data" / "secrets" / "token"
        token = token_file.read_bytes().decode("ascii")
        self.assertEqual((self.made, token), (True, self.app.token))
        self.assertRegex(token, r"\A[A-Za-z0-9_-]{43}\Z")
        if not WINDOWS:
            self.assertEqual(stat.S_IMODE(token_file.stat().st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(token_file.parent.stat().st_mode), 0o700)
        else:
            from theseed.fs import SaveRoot, _windows
            with SaveRoot.open(self.base / "data") as data, _windows.open_file(data.handle, ["secrets", "token"]) as h:
                self.assertEqual(_windows.security_text(h), _windows.private_text(False))
        self.assertEqual(tokens.fingerprint(token), __import__("hashlib").sha256(token_file.read_bytes()).hexdigest()[:8])
        self.assertIn(f"fingerprint {tokens.fingerprint(token)}", self.log.getvalue())
        self.assertNotIn(token, self.log.getvalue())
        self.request("GET", "/health")
        self.request("POST", "/mcp", initialize())
        self.assertNotIn(token, self.log.getvalue())                 # nor in a line about a request
        again = Settings(root=EXAMPLE, data=self.base / "data", checkout=REPO, port=0).check()
        server, app, made = start(again, log=io.StringIO())
        server.server_close()
        app.close()
        self.assertEqual((made, app.token), (False, token))         # the next start uses the same token

    class Refusing:
        """A data directory whose `read_private` refuses as theseed.fs does: `where` is the path below it that is not
        private ("" for the data directory itself)."""

        def __init__(self, where: str):
            self.where = where

        def read_private(self, rel, *, limit):
            from theseed.fs.saves import NotPrivate
            failure = NotPrivate(13, f"{self.where or 'the save directory itself'}: its group or others may change it")
            failure.where = self.where
            raise failure

    def test_a_start_refused_for_privacy_says_what_to_make_private(self):
        """A data directory that is not the server's alone stops the start, whether a token is there yet or not, and
        the advice is to make that directory the server's alone (removing the secrets directory, the advice for a token
        or a secrets directory that is not private, would not help it); a token or secrets directory that is not
        private keeps the advice to remove the secrets directory. Whatever the platform: the choice is made on what
        theseed.fs says it refused."""
        for where, says, never in (("", "the data directory itself is not private", "remove the secrets directory"),
                                   ("secrets", "remove the secrets directory", "the data directory itself"),
                                   ("secrets/token", "remove that token file", "remove the secrets directory")):
            with self.subTest(where=where or "the data directory"):
                with self.assertRaises(tokens.TokenError) as caught:
                    tokens.load_or_create(self.Refusing(where))
                self.assertIn(says, str(caught.exception))
                self.assertNotIn(never, str(caught.exception))

    @unittest.skipIf(WINDOWS or getattr(os, "geteuid", lambda: 0)() == 0, "a file its owner may not read is a mode's doing")
    def test_a_token_that_cannot_be_opened_costs_nothing_but_itself(self):
        """The system's own refusal says no path: the advice is of what could not be opened, never the whole directory for a
        token alone."""
        from theseed.fs import SaveRoot
        data = self.base / "data"
        with SaveRoot.open(data, create=True) as root:
            root.publish(tokens.TOKEN_FILE, self.GOOD.encode("ascii"))
            for path, says, never in (("secrets/token", "remove that token file", "remove the secrets directory"),
                                      ("secrets", "remove the secrets directory", "remove that token file")):
                with self.subTest(path):
                    was = (data / path).stat().st_mode & 0o777
                    (data / path).chmod(0)
                    try:
                        with self.assertRaises(tokens.TokenError) as caught:
                            tokens.load_or_create(root)
                    finally:
                        (data / path).chmod(was)
                    self.assertIn(says, str(caught.exception))
                    self.assertNotIn(never, str(caught.exception))
            self.assertEqual(tokens.load_or_create(root), (self.GOOD, False))

    @unittest.skipIf(WINDOWS, "a data directory's mode bits (the same rule is held on Windows by test_fs_windows)")
    def test_a_data_directory_others_may_change_stops_the_start_until_it_is_private(self):
        """On a real data directory: with group or others let in, the start stops with the advice to make it private,
        a token made yet or not; made private again, the start goes on with the token it kept."""
        from theseed.fs import SaveRoot
        data = self.base / "data"
        for mode, made_before in ((0o750, False), (0o705, False), (0o770, True), (0o755, True)):
            with self.subTest(mode=oct(mode), token_made_before=made_before):
                shutil.rmtree(data, ignore_errors=True)
                with SaveRoot.open(data, create=True) as root:
                    if made_before:
                        root.publish(tokens.TOKEN_FILE, self.GOOD.encode("ascii"))
                os.chmod(data, mode)
                settings = Settings(root=EXAMPLE, data=data, checkout=REPO, port=0).check()
                with self.assertRaises(tokens.TokenError) as caught:
                    start(settings, log=io.StringIO())
                self.assertIn("the data directory itself is not private", str(caught.exception))
                self.assertNotIn("remove the secrets directory", str(caught.exception))
                self.assertEqual((data / "secrets" / "token").exists(), made_before)     # nothing made or removed
                os.chmod(data, 0o700)
                server, app, made = start(settings, log=io.StringIO())
                server.server_close()
                app.close()
                self.assertEqual(made, not made_before)
                if made_before:
                    self.assertEqual(app.token, self.GOOD)

    def test_a_token_file_that_holds_no_token_stops_the_start(self):
        (self.base / "data" / "secrets").mkdir(parents=True)
        (self.base / "data" / "secrets" / "token").write_bytes(b"short")
        with self.assertRaises(tokens.TokenError) as caught:
            self.start()
        self.assertNotIn("short", str(caught.exception))

    GOOD = "a" * 20 + "B" * 20 + "_-9"           # a token as the server makes one: 43 of A-Z, a-z, 0-9, _ and -

    #: label -> what the token file holds: anything around the token, or anything that is no token
    UNUSABLE = {"a line feed after it": GOOD + "\n", "a carriage return and a line feed after it": GOOD + "\r\n",
                "a space before it": " " + GOOD, "a tab after it": GOOD + "\t", "a line feed before it": "\n" + GOOD,
                "spaces around it": " " + GOOD + " ", "a form feed after it": GOOD + "\x0c",
                "a NUL after it": GOOD + "\x00", "too short": GOOD[:31], "too long": "a" * 257,
                "a character outside the alphabet": GOOD[:-1] + ".", "an 8-bit byte": GOOD[:-1] + "\xe9", "empty": ""}
    USABLE = {"32 characters": "a" * 32, "256 characters": "Z" * 256, "one made by the server": GOOD}

    def test_a_token_file_is_the_token_alone_byte_for_byte(self):
        """What the token file holds is used as it is, never trimmed, so its SHA-256 (what the run scripts print) is the
        token's (what the log says). A file with anything around the token, or anything that is no token, stops the
        start without saying what it holds; a private file that holds a token alone is used."""
        from theseed.fs import SaveRoot
        for number, (label, content) in enumerate({**self.UNUSABLE, **self.USABLE}.items()):
            with self.subTest(label):
                data = self.base / f"data-{number}"
                with SaveRoot.open(data, create=True) as root:          # private, as the server publishes one
                    root.publish(tokens.TOKEN_FILE, content.encode("latin-1"))
                settings = Settings(root=EXAMPLE, data=data, checkout=REPO, port=0).check()
                if label in self.UNUSABLE:
                    with self.assertRaises(tokens.TokenError) as caught:
                        start(settings, log=io.StringIO())
                    self.assertIn("holds no usable token", str(caught.exception))
                    self.assertIn("nothing around it, not even a line end", str(caught.exception))
                    if content.strip():
                        self.assertNotIn(content.strip(), str(caught.exception))
                    continue
                log = io.StringIO()
                server, app, made = start(settings, log=log)
                server.server_close()
                app.close()
                fingerprint = __import__("hashlib").sha256(content.encode("ascii")).hexdigest()[:8]
                self.assertEqual((made, app.token), (False, content))
                self.assertIn(f"fingerprint {fingerprint}", log.getvalue())    # the file's, as the scripts print it

    def test_two_first_starts_at_once_agree_on_one_token(self):
        """Two servers started together on a new data directory: one token is published, exclusively, and the other
        start reads it back instead of writing its own over it."""
        from theseed.fs import SaveRoot
        made, barrier, real = [], threading.Barrier(2), tokens.secrets.token_urlsafe

        def together(size):
            value = real(size)
            barrier.wait(10)                    # both have read "no token yet" and made one before either is written
            return value
        results = []

        def start():
            with SaveRoot.open(self.base / "data", create=True) as data:
                results.append(tokens.load_or_create(data))
        with mock.patch.object(tokens.secrets, "token_urlsafe", side_effect=together):
            threads = [threading.Thread(target=start) for _ in range(2)]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(30)
        self.assertEqual(len(results), 2)
        written = (self.base / "data" / "secrets" / "token").read_text(encoding="ascii")
        self.assertEqual({token for token, _ in results}, {written})            # one token, the one in the file
        self.assertEqual(sorted(fresh for _, fresh in results), [False, True])  # one made it, one read it
        self.assertEqual(sorted(p.name for p in (self.base / "data" / "secrets").iterdir()), ["token"])

    @unittest.skipIf(WINDOWS, "POSIX modes and owners (the Windows ACL test is below)")
    def test_a_token_others_could_read_or_change_is_refused(self):
        self.start()
        self.server.shutdown()                  # stop the loop first: Windows fails a select on a closed socket
        self.server.server_close()
        self.app.close()
        token_file = self.base / "data" / "secrets" / "token"
        for path, mode in ((token_file, 0o644), (token_file, 0o620), (token_file.parent, 0o755), (token_file.parent, 0o770)):
            with self.subTest(path=path.name, mode=oct(mode)):
                before = stat.S_IMODE(path.stat().st_mode)
                path.chmod(mode)
                try:
                    with self.assertRaises(tokens.TokenError) as caught:
                        start(Settings(root=EXAMPLE, data=self.base / "data", checkout=REPO, port=0).check(), log=io.StringIO())
                finally:
                    path.chmod(before)
                self.assertIn("private", str(caught.exception))
                self.assertNotIn(token_file.read_text(encoding="ascii"), str(caught.exception))
        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):          # another user's token
            with self.assertRaises(tokens.TokenError):
                start(Settings(root=EXAMPLE, data=self.base / "data", checkout=REPO, port=0).check(), log=io.StringIO())

    @unittest.skipIf(WINDOWS, "POSIX modes (the Windows access-list test is below)")
    def test_a_token_that_is_not_private_is_never_offered_back_and_the_way_out_makes_a_new_one(self):
        """A token others could read or replace is no secret any more: the start stops saying it must never be used
        again, without offering to make it private and keep it, and what it says to do makes a new token on the next
        start: the token file alone when it is the token that is not private (the rest of the secrets directory, which
        holds play_key and, with the play API, the Discord secrets and the support persona, stays), the secrets
        directory when it is the directory that others could get into (removing the token alone would leave the start
        stopping on the directory), there also saying to put the others back and to rotate the Discord secrets."""
        for name, mode in (("secrets/token", 0o644), ("secrets", 0o755)):
            with self.subTest(open=name, mode=oct(mode)):
                data = self.base / name.replace("/", "-")

                def again():
                    server, app, made = start(Settings(root=EXAMPLE, data=data, checkout=REPO, port=0).check(),
                                              log=io.StringIO())
                    server.server_close()
                    app.close()
                    return made
                self.assertTrue(again())
                old = (data / "secrets" / "token").read_text(encoding="ascii")
                (data / "secrets" / "play_key").write_bytes(b"k" * 43)     # (a file of the play API's beside it)
                (data / name).chmod(mode)
                with self.assertRaises(tokens.TokenError) as caught:
                    again()
                message = str(caught.exception)
                self.assertIn("must never be used again", message)
                self.assertNotIn("yours alone", message)
                self.assertNotIn(old, message)
                if name == "secrets":
                    self.assertIn("remove the secrets directory", message)
                    self.assertIn("play_key", message)
                    self.assertIn("rotate the Discord client secret and bot token", message)
                    (data / "secrets" / "token").unlink()
                    with self.assertRaises(tokens.TokenError):              # the token alone: still stopped
                        again()
                    shutil.rmtree(data / "secrets")
                    self.assertTrue(again())
                    self.assertNotEqual((data / "secrets" / "token").read_text(encoding="ascii"), old)
                else:
                    self.assertIn("remove that token file", message)
                    self.assertNotIn("rotate the Discord", message)
                    (data / "secrets" / "token").unlink()                   # the token file alone: enough
                    self.assertTrue(again())
                    self.assertEqual((data / "secrets" / "play_key").read_bytes(), b"k" * 43)
                    self.assertNotEqual((data / "secrets" / "token").read_text(encoding="ascii"), old)
                    self.assertFalse(again())                               # (the next start reads the new one back)

    @unittest.skipUnless(WINDOWS, "a Windows access list")
    def test_a_token_whose_access_list_lets_others_in_is_refused(self):
        self.start()
        self.server.shutdown()                  # stop the loop first: Windows fails a select on a closed socket
        self.server.server_close()
        self.app.close()
        token_file = self.base / "data" / "secrets" / "token"
        for grant in ("*S-1-1-0:R", "*S-1-5-32-545:W", "*S-1-5-11:M", "*S-1-1-0:(WDAC)"):
            with self.subTest(grant=grant):
                subprocess.run(["icacls", str(token_file), "/grant", grant], capture_output=True, check=True)
                try:
                    with self.assertRaises(tokens.TokenError) as caught:
                        start(Settings(root=EXAMPLE, data=self.base / "data", checkout=REPO, port=0).check(), log=io.StringIO())
                    self.assertIn("private", str(caught.exception))
                    self.assertIn("must never be used again", str(caught.exception))
                    self.assertIn("remove that token file", str(caught.exception))
                finally:
                    subprocess.run(["icacls", str(token_file), "/remove:g", grant.split(":")[0]], capture_output=True,
                                   check=True)
        server, app, made = start(Settings(root=EXAMPLE, data=self.base / "data", checkout=REPO, port=0).check(),
                                  log=io.StringIO())                            # private again: used
        server.server_close()
        app.close()
        self.assertFalse(made)

    def test_the_comparison_takes_the_whole_token(self):
        self.assertTrue(tokens.matches("a" * 40, "a" * 40))
        for given in (None, "", "a" * 39, "a" * 41, "b" + "a" * 39, "a" * 40 + "é"):
            self.assertFalse(tokens.matches(given, "a" * 40), given)


class RouteTests(Running):
    def setUp(self):
        super().setUp()
        self.start()

    def test_every_route_but_health_needs_the_token(self):
        for method, path, body in (("POST", "/mcp", initialize()), ("GET", "/mcp", None), ("DELETE", "/mcp", None),
                                   ("GET", "/play/session", None), ("GET", "/assets/a.glb", None), ("GET", "/nope", None)):
            for auth in (None, "Bearer wrong-token-of-the-right-length-not-the-token", "Basic dXNlcjpwYXNz",
                         f"Bearer {self.app.token}x", self.app.token):
                with self.subTest(method=method, path=path, auth=auth and auth[:12]):
                    status, headers, _ = self.request(method, path, body, auth=auth)
                    self.assertEqual(status, 401)
                    self.assertEqual(headers["www-authenticate"], 'Bearer realm="seed-server"')
        self.assertEqual(self.request("POST", "/mcp", initialize(), auth=f"bearer {self.app.token}")[0], 200)

    def test_health_says_ok_or_fail_and_nothing_else(self):
        self.assertEqual(self.request("GET", "/health", auth=None), (200, mock.ANY, b"ok\n"))
        status, headers, body = self.request("HEAD", "/health", auth=None)
        self.assertEqual((status, body, headers["content-length"]), (200, b"", "3"))
        self.assertEqual(self.request("POST", "/health", b"{}", auth=None)[0], 405)

    def test_the_reserved_routes_answer_501_in_one_line(self):
        for path in ("/play", "/play/turn", "/assets", "/assets/models/a.glb"):
            with self.subTest(path):
                status, headers, body = self.request("GET", path)
                self.assertEqual(status, 501)
                self.assertEqual(body.count(b"\n"), 1)
                self.assertIn(b"RFC", body)

    def test_unknown_routes_and_methods(self):
        self.assertEqual(self.request("GET", "/nope")[0], 404)
        status, headers, body = self.request("GET", "/mcp")
        self.assertEqual((status, headers["allow"]), (405, "POST, DELETE"))
        self.assertEqual(self.request("PUT", "/mcp", b"{}")[0], 405)

    def test_an_origin_that_was_not_allowed_is_refused(self):
        self.assertEqual(self.rpc(initialize(), Origin="http://evil.example")[0], 403)
        self.assertEqual(self.rpc(initialize(), Origin="null")[0], 403)
        self.assertEqual(self.rpc(initialize())[0], 200)                       # no Origin: not a browser page


class BodyTests(Running):
    def setUp(self):
        super().setUp()
        self.start(max_body_bytes=4096)

    def raw(self, head: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(head)
            chunks = []
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)

    def test_an_oversized_body_is_refused_before_it_is_read(self):
        answer = self.raw(b"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + self.app.token.encode()
                          + b"\r\nContent-Type: application/json\r\nContent-Length: 10000000\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 413 "), answer[:80])       # answered without the body ever coming
        self.assertEqual(self.rpc(b"[" + b"1," * 2100 + b"1]")[0], 413)

    def test_json_may_be_refused_even_by_a_client_accepting_anything_else(self):
        for accept in ("application/json; q=0", "*/*;q=0", "*/*, application/json;q=0"):
            self.assertEqual(self.request("POST", "/mcp", b"{}", {"Accept": accept})[0], 406, accept)
        self.assertNotEqual(self.request("POST", "/mcp", b"{}", {"Accept": "*/*;q=0, application/json;q=1"})[0], 406)

    def test_mcp_json_has_no_charset_parameter(self):
        accept = "application/json; charset=utf-8;q=0, application/json"
        status, headers, _ = self.request("POST", "/mcp", initialize(), {"Accept": accept})
        self.assertEqual(status, 200)
        self.assertEqual(headers["content-type"], "application/json")

    def test_split_accept_matches_one_line(self):
        for first, last in (("*/*;q=0", "application/json"), ("*/*", "application/json;q=0")):
            with self.subTest(first=first):
                single = self.request("POST", "/mcp", b"{}", {"Accept": first + ", " + last})[0]
                head = (f"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer {self.app.token}\r\n"
                        f"Accept: {first}\r\nAccept: {last}\r\nContent-Type: application/json\r\n"
                        "Content-Length: 2\r\nConnection: close\r\n\r\n{}")
                self.assertEqual(int(self.raw(head.encode()).split()[1]), single)

    def test_the_body_must_be_json_with_a_length(self):
        self.assertEqual(self.request("POST", "/mcp", b"{}", {"Content-Type": "text/plain"})[0], 415)
        self.assertEqual(self.request("POST", "/mcp", b"{}", {"Accept": "text/html"})[0], 406)
        answer = self.raw(b"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + self.app.token.encode()
                          + b"\r\nContent-Type: application/json\r\nTransfer-Encoding: chunked\r\n\r\n2\r\n{}\r\n0\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 411 "), answer[:80])
        status, _, body = self.rpc(b"{not json")
        self.assertEqual((status, json.loads(body)["error"]["code"]), (400, -32700))


class RawRequests(Running):
    """A server started with a small body limit, and requests sent as raw bytes, answered until the connection ends."""

    def setUp(self):
        super().setUp()
        self.start(max_body_bytes=4096)

    def exchange(self, data: bytes) -> bytes:
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(data)
            chunks = []
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                chunks.append(chunk)
            return b"".join(chunks)

    def post(self, headers: bytes, body: bytes = b"{}") -> bytes:
        return self.exchange(b"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + self.app.token.encode()
                             + b"\r\nContent-Type: application/json\r\n" + headers + b"\r\n" + body)


class FramingTests(RawRequests):
    """Where a request ends is never in doubt: one Content-Length, ASCII digits only, no transfer coding, no body on a
    route that takes none; and a connection whose next bytes cannot be trusted is closed after the answer."""

    def test_head_on_mcp_returns_only_the_headers_of_the_405(self):
        reply = self.exchange(b"HEAD /mcp HTTP/1.1\r\nHost: localhost\r\nAuthorization: Bearer "
                              + self.app.token.encode() + b"\r\nConnection: close\r\n\r\n")
        headers, body = reply.split(b"\r\n\r\n", 1)
        self.assertIn(b" 405 ", headers.splitlines()[0])
        self.assertIn(b"Allow: POST, DELETE", headers)
        self.assertEqual(body, b"")

    def test_a_length_that_is_not_one_ascii_decimal_number_is_refused(self):
        for lengths in ([b"2", b"2"], [b"2", b"3"], [b"+2"], [b" 2x"], [b"2_0"], [b"\xd9\xa2"], [b"0x2"], [b"-0"],
                        [b"9" * 30]):
            with self.subTest(lengths=lengths):
                answer = self.post(b"".join(b"Content-Length: " + n + b"\r\n" for n in lengths))
                self.assertTrue(answer.startswith(b"HTTP/1.1 400 ") or answer.startswith(b"HTTP/1.1 413 "), answer[:60])
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)                   # one answer, then the end

    def test_a_transfer_coding_is_refused_whatever_it_is(self):
        for coding in (b"chunked", b"gzip", b"identity", b"gzip, chunked"):
            with self.subTest(coding=coding):
                answer = self.post(b"Transfer-Encoding: " + coding + b"\r\nContent-Length: 2\r\n")
                self.assertTrue(answer.startswith(b"HTTP/1.1 411 "), answer[:60])
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)

    def test_a_body_on_a_route_that_takes_none_is_refused_and_never_read_as_a_request(self):
        smuggled = b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n"
        for method, path, status in ((b"GET", b"/health", b"400"), (b"HEAD", b"/health", b"400"),
                                     (b"DELETE", b"/mcp", b"400"), (b"GET", b"/mcp", b"405"), (b"GET", b"/play/x", b"501"),
                                     (b"GET", b"/nope", b"404"), (b"POST", b"/health", b"405")):
            with self.subTest(method=method, path=path):
                answer = self.exchange(method + b" " + path + b" HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer "
                                       + self.app.token.encode() + b"\r\nMcp-Session-Id: s\r\nContent-Length: "
                                       + str(len(smuggled)).encode() + b"\r\n\r\n" + smuggled)
                self.assertTrue(answer.startswith(b"HTTP/1.1 " + status + b" "), answer[:60])
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)                   # the body was not a second request

    def test_a_bodyless_request_on_a_kept_connection_is_still_served(self):
        two = b"GET /health HTTP/1.1\r\nHost: x\r\n\r\nGET /health HTTP/1.1\r\nHost: x\r\nConnection: close\r\n\r\n"
        answer = self.exchange(two)
        self.assertEqual(answer.count(b"HTTP/1.1 200 "), 2)


class HeaderBlockTests(RawRequests):
    """A header block the request parser could not read whole is refused before anything is routed or acknowledged:
    a line that is no header (the parser would take it, and every line after it, for the body, hiding a Content-Length
    or an Origin), a name that is no token, a folded or a control character in a value. One answer, 400, and the
    connection closed: nothing of the request is read as another one."""

    CASES = {"a line that is no header, hiding the ones after it":
             b"GET /health HTTP/1.1\r\nHost: x\r\nno colon here\r\nOrigin: http://evil.example\r\nContent-Length: 5\r\n\r\nhello",
             "a space before the colon":
             b"GET /health HTTP/1.1\r\nHost: x\r\nContent-Length : 5\r\nOrigin: http://evil.example\r\n\r\nhello",
             "a name that is no token": b"GET /health HTTP/1.1\r\nHost: x\r\nX(A): 1\r\n\r\n",
             "obsolete folding": b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\n folded\r\n\r\n",
             "a continuation line first": b"GET /health HTTP/1.1\r\n X-A: 1\r\nHost: x\r\n\r\n",
             "a control character in a value": b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: a\x01b\r\n\r\n"}

    def test_a_header_block_the_parser_could_not_read_whole_is_refused_and_the_connection_closed(self):
        for label, data in self.CASES.items():
            with self.subTest(label):
                answer = self.exchange(data)
                self.assertTrue(answer.startswith(b"HTTP/1.1 400 "), answer[:80])
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)              # one answer, then the end
        served = self.exchange(b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\nConnection: close\r\n\r\n")
        self.assertRegex(served[:13], rb"\AHTTP/1\.1 (200|503) ")              # the control: a sound block is served

    def test_physical_lines_the_parser_would_have_read_differently_are_refused_on_the_wire(self):
        for label, data in (
                ("a carriage return inside a line",
                 b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\rX-B: 2\r\nOrigin: http://evil.example\r\n\r\n"),
                ("an initial non-header line read as an envelope",
                 b"GET /health HTTP/1.1\r\nFrom seed\r\nHost: x\r\nOrigin: http://evil.example\r\n\r\n")):
            with self.subTest(label):
                answer = self.exchange(data)
                self.assertTrue(answer.startswith(b"HTTP/1.1 400 "), answer[:80])
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:   # a block ending at end of request
            s.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\n")
            s.shutdown(socket.SHUT_WR)
            answer = b""
            while True:
                chunk = s.recv(65536)
                if not chunk:
                    break
                answer += chunk
        self.assertTrue(answer.startswith(b"HTTP/1.1 400 "), answer[:80])
        self.assertEqual(answer.count(b"HTTP/1.1 "), 1)

    def test_expect_100_continue_is_never_acknowledged_for_such_a_block(self):
        answer = self.exchange(b"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + self.app.token.encode()
                               + b"\r\nContent-Type: application/json\r\nContent-Length: 2\r\nExpect: 100-continue\r\n"
                               b"broken line\r\nOrigin: http://evil.example\r\n\r\n{}")
        self.assertTrue(answer.startswith(b"HTTP/1.1 400 "), answer[:80])
        self.assertNotIn(b" 100 ", answer)
        self.assertEqual(answer.count(b"HTTP/1.1 "), 1)

    def test_a_header_block_past_its_cap_is_refused_on_the_wire(self):
        """A header block holds at most 64 KiB in all (its empty line too): the line that takes it past that is answered
        with 431 and the connection closed, on every route, before the token or anything else is looked at, and
        Expect: 100-continue is never acknowledged for it; a block of exactly 64 KiB is served."""
        token = self.app.token.encode()
        post = b"Host: x\r\nConnection: close\r\nContent-Type: application/json\r\nContent-Length: 2"
        for label, data in {
                "GET /health": b"GET /health HTTP/1.1\r\n" + header_block(HEADER_CAP + 1, first=b"Host: x\r\nConnection: close"),
                "POST /mcp without the token": b"POST /mcp HTTP/1.1\r\n" + header_block(HEADER_CAP + 1, first=post),
                "POST /mcp with the token, expecting 100-continue":
                    b"POST /mcp HTTP/1.1\r\n" + header_block(HEADER_CAP + 1, first=post + b"\r\nAuthorization: Bearer "
                                                              + token + b"\r\nExpect: 100-continue"),
                "lines of 40 KiB":
                    b"GET /health HTTP/1.1\r\n" + header_block(HEADER_CAP + 1, width=40 * 1024,
                                                             first=b"Host: x\r\nConnection: close")}.items():
            with self.subTest(label):
                answer = self.exchange(data)
                self.assertTrue(answer.startswith(b"HTTP/1.1 431 "), answer[:80])
                self.assertIn(b"the header block is larger than 65536 bytes", answer)
                self.assertNotIn(b" 100 ", answer)
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)              # one answer, then the end
        served = self.exchange(b"GET /health HTTP/1.1\r\n" + header_block(HEADER_CAP, first=b"Host: x\r\nConnection: close"))
        self.assertRegex(served[:13], rb"\AHTTP/1\.1 (200|503) ")              # the control: exactly the cap is served


class ContinueTests(RawRequests):
    """Expect: 100-continue is answered only when the body is about to be read: after the framing, the origin, the
    token, the route and its method, the content type, Accept and the length were all judged. A request any of them
    refuses gets its final answer and no 100, and the body it has not sent is never waited for."""

    @staticmethod
    def head(line: bytes, *headers: bytes) -> bytes:
        return line + b"\r\nHost: x\r\n" + b"".join(h + b"\r\n" for h in headers) + b"Expect: 100-continue\r\n\r\n"

    def test_a_request_refused_before_its_body_is_read_gets_no_100(self):
        auth, kind, two = b"Authorization: Bearer " + self.app.token.encode(), b"Content-Type: application/json", b"Content-Length: 2"
        post = b"POST /mcp HTTP/1.1"
        cases = {
            "no token": (self.head(post, kind, two), 401),
            "a wrong token": (self.head(post, b"Authorization: Bearer " + b"x" * 43, kind, two), 401),
            "an origin that was not allowed": (self.head(post, auth, kind, two, b"Origin: http://evil.example"), 403),
            "a transfer coding": (self.head(post, auth, kind, b"Transfer-Encoding: chunked"), 411),
            "two lengths": (self.head(post, auth, kind, two, b"Content-Length: 3"), 400),
            "a length that is not ASCII digits": (self.head(post, auth, kind, b"Content-Length: +2"), 400),
            "a length past max_body_bytes": (self.head(post, auth, kind, b"Content-Length: 4097"), 413),
            "a body that is not JSON": (self.head(post, auth, b"Content-Type: text/plain", two), 415),
            "an Accept without JSON": (self.head(post, auth, kind, two, b"Accept: text/html"), 406),
            "a method the route does not take": (self.head(b"PUT /mcp HTTP/1.1", auth, kind, two), 405),
            "an unknown route": (self.head(b"POST /nope HTTP/1.1", auth, kind, two), 404),
            "a reserved route": (self.head(b"POST /play/turn HTTP/1.1", auth, kind, two), 501),
            "a body for a route that takes none": (self.head(b"DELETE /mcp HTTP/1.1", auth, b"Mcp-Session-Id: s", two), 400),
            "a body for /health": (self.head(b"GET /health HTTP/1.1", two), 400),
            "no body to send at all": (self.head(post, auth, kind, b"Content-Length: 0", b"Connection: close"), 400),
        }
        for label, (data, status) in cases.items():
            with self.subTest(label):
                answer = self.exchange(data)                     # the headers alone: the body is never sent
                self.assertTrue(answer.startswith(b"HTTP/1.1 %d " % status), answer[:80])
                self.assertNotIn(b"100 Continue", answer)
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)

    def test_a_request_whose_body_is_wanted_gets_its_100_then_its_answer(self):
        body = json.dumps(initialize()).encode()
        head = self.head(b"POST /mcp HTTP/1.1", b"Authorization: Bearer " + self.app.token.encode(),
                         b"Content-Type: application/json", b"Content-Length: %d" % len(body), b"Connection: close")
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(head)
            interim = b""
            while not interim.endswith(b"\r\n\r\n"):
                chunk = s.recv(1)
                self.assertTrue(chunk, interim)
                interim += chunk
            self.assertEqual(interim, b"HTTP/1.1 100 Continue\r\n\r\n")
            s.sendall(body)
            answer = b""
            while chunk := s.recv(65536):
                answer += chunk
        self.assertTrue(answer.startswith(b"HTTP/1.1 200 "), answer[:80])
        self.assertEqual(answer.count(b"HTTP/1.1 "), 1)


class RefusedByTheParserTests(RawRequests):
    """What the base class refuses by itself is answered as everything else is: the headers every answer has, and nothing of
    what was sent."""

    def test_it_has_the_headers_of_every_answer_and_quotes_nothing(self):
        whole = {b"cache-control": b"no-store", b"x-content-type-options": b"nosniff", b"connection": b"close",
                 b"content-type": b"text/plain; charset=utf-8"}
        for data, status, said in (
                (b"<IMG/SRC=X> /health HTTP/1.1\r\nHost: x\r\n\r\n", 501, b"501 not implemented\n"),
                (b"QUERY /mcp HTTP/1.1\r\nHost: x\r\nContent-Length: 40\r\n\r\nGET /health HTTP/1.1\r\nHost: smuggled\r\n\r\n", 501,
                 b"501 not implemented\n"),
                (b"GET /health HTTP/1.1\r\n" + b"".join(b"X-<b>%d: y\r\n" % n if n == 0 else b"X-%d: y\r\n" % n for n in range(1, 150)) + b"\r\n", 431,
                 b"431 request header fields too large\n"),
                (b"GET /health HTTP/1.1\r\nX-B: " + b"<b>" * 22000 + b"\r\n\r\n", 431, None),
                (b"GET /" + b"<b>" * 23000 + b" HTTP/1.1\r\nHost: x\r\n\r\n", 414, None)):
            with self.subTest(data[:30]):
                head, _, body = self.exchange(data).partition(b"\r\n\r\n")
                line, *lines = head.split(b"\r\n")
                headers = dict((name.lower(), value.strip()) for name, _, value in (one.partition(b":") for one in lines))
                self.assertTrue(line.startswith(b"HTTP/1.1 %d " % status), line)
                self.assertEqual({name: headers.get(name) for name in whole}, whole)
                self.assertEqual(int(headers[b"content-length"]), len(body))
                self.assertEqual(body.count(b"\n"), 1)
                if said is not None:
                    self.assertEqual(body, said)
                for sent in (b"<", b"IMG", b"QUERY", b"smuggled"):
                    self.assertNotIn(sent, head + body)

    def test_a_version_it_does_not_speak_is_answered_with_a_status_line_too(self):
        """It refuses the version before it has noted it, or the method: what it says is an answer all the same."""
        for line, status in ((b"GET /health HTTP/2.0", 505), (b"GET /health HTTP/9.9", 505), (b"GET /health HTTP/x", 400), (b"GET /health <b>", 400),
                             (b"HEAD /health HTTP/2.0", 505), (b"HEAD /health HTTP/x", 400), (b"GET", 400), (b"PUT /health", 400),
                             (b"GET /health a b HTTP/1.1", 400)):
            with self.subTest(line):
                head, _, body = self.exchange(line + b"\r\nHost: x\r\n\r\n").partition(b"\r\n\r\n")
                self.assertTrue(head.startswith(b"HTTP/1.1 %d " % status), head[:80])
                for header in (b"Cache-Control: no-store", b"X-Content-Type-Options: nosniff", b"Connection: close"):
                    self.assertIn(b"\r\n" + header, head)
                self.assertEqual(body.startswith(b"%d " % status), not line.startswith(b"HEAD"), body)
                self.assertNotIn(b"<b>", body)

    def test_a_head_request_it_refuses_has_no_body(self):
        head, _, body = self.exchange(b"HEAD /health HTTP/1.1\r\n" + b"".join(b"X-%d: y\r\n" % n for n in range(150)) + b"\r\n").partition(b"\r\n\r\n")
        self.assertTrue(head.startswith(b"HTTP/1.1 431 "), head[:80])
        self.assertEqual(body, b"")


class HeaderLineTests(Running):
    """The header block is judged as physical lines while they are read, before the email-style parser takes them: a
    carriage return inside a line, a line that is no header (the first one too, which the parser would read as an
    envelope), a folded line and a block that ends at the end of the file without its empty line are refused (400, the
    connection closed) through the real Handler.parse_request; a well-formed block still parses and its body stays in
    the stream for the route."""

    def test_a_new_request_does_not_inherit_a_successful_status(self):
        import http.server
        handler = Handler.__new__(Handler)
        handler.rfile = mock.Mock()
        handler.status_sent = 200
        with mock.patch.object(http.server.BaseHTTPRequestHandler, "handle_one_request"):
            handler.handle_one_request()
        self.assertGreaterEqual(getattr(handler, "status_sent", 500), 400)

    class Connection:
        def settimeout(self, seconds):
            pass

    def parse_request(self, data: bytes):
        """The real Handler.parse_request over in-memory streams, after what handle_one_request does first: the request
        line is read (at most 65537 bytes) and parse_request is given the rest as its rfile."""
        handler = Handler.__new__(Handler)
        handler.server = type("Server", (), {"app": self.app})()
        handler.client_address = ("127.0.0.1", 0)
        handler.connection = self.Connection()
        handler.rfile = io.BytesIO(data)
        handler.wfile = io.BytesIO()
        handler.close_connection = True
        handler.requestline = ""
        handler.request_version = "HTTP/1.1"
        handler.command = None
        handler.raw_requestline = handler.rfile.readline(65537)
        ok = handler.parse_request()
        return ok, handler.wfile.getvalue(), handler

    CR, NOT_A_HEADER, NOT_A_TOKEN = ("a header line holds a carriage return", "a line is not a header line",
                                     "a header name is not a token")
    BAD_VALUE = "a header value is folded or holds a control character"
    AT_EOF = "the header block ends at the end of the file, without its empty line"

    #: label -> (the request, the reason its 400 gives): each row is refused by the physical line that breaks a rule,
    #: as that line is read, and its answer names that rule.
    REFUSED = {
        "line feeds alone": (b"GET /health HTTP/1.1\nHost: x\nX-A: 1\n\n", "request line"),
        "line feed after request": (b"GET /health HTTP/1.1\nHost: x\r\n\r\n", "request line"),
        "bare CR in request": (b"GET\r/health HTTP/1.1\r\nHost: x\r\n\r\n", "request line"),
        "line feed after header": (b"GET /health HTTP/1.1\r\nHost: x\n\r\n", "CRLF"),
        "line feed as empty line": (b"GET /health HTTP/1.1\r\nHost: x\r\n\n", "CRLF"),
        "a carriage return inside a header line":
            (b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\rX-B: 2\r\nOrigin: http://evil.example\r\n\r\n", CR),
        "a second carriage return at the end of a line":
            (b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\r\n\r\n", CR),
        "an initial non-header line the parser would read as an envelope":
            (b"GET /health HTTP/1.1\r\nFrom seed\r\nHost: x\r\nOrigin: http://evil.example\r\n\r\n", NOT_A_HEADER),
        "a line that is no header, hiding the ones after it":
            (b"GET /health HTTP/1.1\r\nHost: x\r\nno colon here\r\nOrigin: http://evil.example\r\n"
             b"Content-Length: 5\r\n\r\nhello", NOT_A_HEADER),
        "a space before the colon":
            (b"GET /health HTTP/1.1\r\nHost: x\r\nContent-Length : 5\r\n\r\nhello", NOT_A_TOKEN),
        "a name that is no token": (b"GET /health HTTP/1.1\r\nHost: x\r\nX(A): 1\r\n\r\n", NOT_A_TOKEN),
        "obsolete folding": (b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\n folded\r\n\r\n", NOT_A_HEADER),
        "a continuation line first": (b"GET /health HTTP/1.1\r\n X-A: 1\r\nHost: x\r\n\r\n", NOT_A_TOKEN),
        "a control character in a value": (b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: a\x01b\r\n\r\n", BAD_VALUE),
        "a block of headers that ends at the end of the file":
            (b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\n", AT_EOF),
        "a request that ends right after its line, with no empty line":
            (b"GET /health HTTP/1.1\r\n", AT_EOF),
    }

    WELL_FORMED = {
        "a plain block": b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: 1\r\nConnection: close\r\n\r\n",
        "a value with a tab, an empty value and an 8-bit one":
            b"GET /health HTTP/1.1\r\nHost: x\r\nX-A: a\tb\r\nX-Empty:\r\nX-Raw: \x80\xff\r\n\r\n",
        "every token character in a name":
            b"GET /health HTTP/1.1\r\nHost: x\r\n!#$%&'*+.^_`|~0-9A-Za-z-: 1\r\n\r\n",
    }

    def test_a_physical_line_that_cannot_be_a_header_is_refused_before_parsing(self):
        self.start()
        for label, (data, reason) in self.REFUSED.items():
            with self.subTest(label):
                ok, answer, handler = self.parse_request(data)
                self.assertFalse(ok)
                self.assertTrue(answer.startswith(b"HTTP/1.1 400 "), answer[:80])
                self.assertIn(reason.encode(), answer)          # refused by the line it read, for that line's reason
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
                self.assertTrue(handler.close_connection)

    def test_a_header_block_past_its_cap_is_refused_as_it_is_read(self):
        """A header block (every line after the request line, its empty line too) is read up to 64 KiB in all: the line
        that takes it past that is refused with 431 and the connection closed, before anything is routed or
        Expect: 100-continue is answered, and nothing past the cap is read (98 lines of 1 KiB after Host, each line and
        their number within what the parser takes, no longer make 98 KiB); a block of exactly 64 KiB still parses."""
        self.start()
        get, post = b"GET /health HTTP/1.1\r\n", b"POST /mcp HTTP/1.1\r\n"
        expect = b"Host: x\r\nContent-Length: 2\r\nExpect: 100-continue"
        cases = {
            "exactly the cap": (get + header_block(HEADER_CAP), True),
            "exactly the cap, in lines of 40 KiB": (get + header_block(HEADER_CAP, width=40 * 1024), True),
            "one byte past the cap (its empty line)": (get + header_block(HEADER_CAP + 1), False),
            "a header line across the cap": (get + header_block(HEADER_CAP + 1000), False),
            "98 lines of 1 KiB": (get + header_block(98 * 1024 + 11), False),
            "two lines of 40 KiB": (get + header_block(80 * 1024 + 11, width=40 * 1024), False),
            "a line of 60000 bytes and one of 6000": (get + header_block(66011, width=60000), False),
            "past the cap, a POST that expects 100-continue":
                (post + header_block(HEADER_CAP + 1, first=expect) + b"{}", False),
            "one line longer than the parser takes":
                (get + b"Host: x\r\nX-Long: " + b"a" * 70000 + b"\r\n\r\n", False),
        }
        for label, (data, served) in cases.items():
            with self.subTest(label):
                ok, answer, handler = self.parse_request(data)
                line = len(data.split(b"\n", 1)[0]) + 1
                if served:
                    self.assertTrue(ok, answer[:80])
                    self.assertEqual(answer, b"")
                    self.assertEqual((handler.command, handler.path), ("GET", "/health"))
                    continue
                self.assertFalse(ok)
                self.assertTrue(answer.startswith(b"HTTP/1.1 431 "), answer[:80])
                self.assertNotIn(b" 100 ", answer)
                self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
                self.assertTrue(handler.close_connection)
                self.assertLessEqual(handler.rfile.tell() - line, HEADER_CAP + 1)    # nothing read past the cap

    def test_a_well_formed_block_still_parses(self):
        self.start()
        for label, data in self.WELL_FORMED.items():
            with self.subTest(label):
                ok, answer, handler = self.parse_request(data)
                self.assertTrue(ok, answer[:80])
                self.assertEqual(answer, b"")
                self.assertEqual((handler.command, handler.path), ("GET", "/health"))

    def test_a_request_without_a_version_is_refused_and_never_a_traceback(self):
        self.start()
        ok, answer, handler = self.parse_request(b"GET /health\r\n\r\n")
        self.assertFalse(ok)                       # a 0.9 answer has no status line: its body says why
        self.assertEqual(answer, b"400 a request must name its HTTP version\n")
        self.assertTrue(handler.close_connection)

    def test_expect_100_continue_is_never_answered_while_the_headers_are_parsed(self):
        self.start()
        ok, answer, handler = self.parse_request(
            b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nExpect: 100-continue\r\n\r\n{}")
        self.assertTrue(ok)
        self.assertEqual(answer, b"")                   # nothing yet: the route answers it when it reads the body
        self.assertEqual(handler.rfile.read(2), b"{}")

    def test_the_body_is_left_in_the_stream_for_the_route(self):
        self.start()
        ok, answer, handler = self.parse_request(b"POST /mcp HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\n\r\n{}")
        self.assertTrue(ok)
        self.assertEqual(answer, b"")
        self.assertEqual(handler.rfile.read(2), b"{}")


class DeadlineTests(Running):
    """A client gets `read_timeout_seconds` for its whole request, not per byte: one that sends a byte now and then is
    cut off all the same, and work begins only with a worker."""

    def trickle(self, head: bytes, drip: bytes, seconds: float) -> float | None:
        """Send `head`, then one byte of `drip` every 0.2 s; when the server closed the connection (seconds after the
        start), or None when it was still open after `seconds`."""
        started = time.monotonic()
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
            s.sendall(head)
            s.settimeout(0.2)
            for byte in drip:
                if time.monotonic() - started > seconds:
                    return None
                try:
                    if s.recv(65536) == b"":
                        return time.monotonic() - started
                except socket.timeout:
                    pass
                except OSError:
                    return time.monotonic() - started
                try:
                    s.sendall(bytes([byte]))
                except OSError:
                    return time.monotonic() - started
        return None

    def test_headers_sent_a_byte_at_a_time_do_not_hold_the_connection(self):
        self.start(read_timeout_seconds=1.0)
        closed = self.trickle(b"GET /health HTTP/1.1\r\nHost: x\r\n", b"X-Slow: " + b"a" * 200, 4.0)
        self.assertIsNotNone(closed, "still open after 4 s")
        self.assertLess(closed, 2.5)

    def test_a_body_sent_a_byte_at_a_time_does_not_hold_the_connection(self):
        self.start(read_timeout_seconds=1.0)
        head = (b"POST /mcp HTTP/1.1\r\nHost: x\r\nAuthorization: Bearer " + self.app.token.encode()
                + b"\r\nContent-Type: application/json\r\nContent-Length: 200\r\n\r\n")
        closed = self.trickle(head, b" " * 200, 4.0)
        self.assertIsNotNone(closed, "still open after 4 s")
        self.assertLess(closed, 2.5)

    def test_a_request_is_decoded_once_and_only_with_a_worker(self):
        self.start(max_concurrency=1, max_connections=8)
        sid = self.session()
        real, decoded = json.loads, []
        text = json.dumps(call(2, "list_templates"))

        def counting(value, *args, **kwargs):
            if value == text or value == text.encode():
                decoded.append(threading.current_thread().name)
            return real(value, *args, **kwargs)
        with mock.patch("json.loads", side_effect=counting):
            self.assertEqual(self.request("POST", "/mcp", text.encode(), {"Mcp-Session-Id": sid})[0], 200)
            self.assertEqual(len(decoded), 1, decoded)                          # once
            self.assertTrue(decoded[0].startswith("seed-call"), decoded)        # in a worker
            decoded.clear()
            release, entered = threading.Event(), threading.Event()
            real_run = SeedTools.run_tool

            def held(tool_self, tool, arguments):
                entered.set()
                release.wait(30)
                return real_run(tool_self, tool, arguments)
            with mock.patch.object(SeedTools, "run_tool", held):
                worker = threading.Thread(target=lambda: self.rpc(call(3, "list_templates"), sid))
                worker.start()
                self.assertTrue(entered.wait(30))
                decoded.clear()
                self.assertEqual(self.request("POST", "/mcp", text.encode(), {"Mcp-Session-Id": sid})[0], 503)
                self.assertEqual(decoded, [])                                    # turned away undecoded
                release.set()
                worker.join(60)


class HealthBoundTests(Running):
    def slow_audit(self, gate: threading.Event, calls: list):
        from theseed_server import app as APP
        real = APP.audit

        def audit(*args, **kwargs):
            calls.append(1)
            gate.wait(30)
            return real(*args, **kwargs)
        return mock.patch.object(APP, "audit", audit)

    def test_a_slow_audit_never_holds_health_past_its_bound_and_the_last_answer_is_served_with_its_age(self):
        self.start(health_cache_seconds=0.2, health_timeout_seconds=0.5)
        gate, calls = threading.Event(), []
        with self.slow_audit(gate, calls):
            started = time.monotonic()
            status, headers, body = self.request("GET", "/health", auth=None)
            self.assertLess(time.monotonic() - started, 2.0)
            self.assertEqual((status, body), (503, b"fail\n"))                  # no answer yet: not healthy
            for _ in range(3):                                                   # one audit at a time
                self.assertEqual(self.request("GET", "/health", auth=None)[0], 503)
            self.assertEqual(len(calls), 1)
            gate.set()
            deadline = time.monotonic() + 30
            while time.monotonic() < deadline and self.request("GET", "/health", auth=None)[0] != 200:
                time.sleep(0.05)
            gate.clear()
            time.sleep(0.3)                                                      # the answer gets old
            started = time.monotonic()
            status, headers, body = self.request("GET", "/health", auth=None)      # a new audit runs, slowly
            self.assertLess(time.monotonic() - started, 2.0)
            self.assertEqual((status, body), (200, b"ok\n"))                    # the last answer, served at once
            self.assertIn("age", headers)
            gate.set()

    def test_health_takes_a_worker_like_any_request(self):
        self.start(max_concurrency=1, max_connections=8, health_cache_seconds=0.05, health_timeout_seconds=0.5)
        release, entered = threading.Event(), threading.Event()
        real_run = SeedTools.run_tool

        def held(tool_self, tool, arguments):
            entered.set()
            release.wait(30)
            return real_run(tool_self, tool, arguments)
        sid = self.session()
        time.sleep(0.1)
        with mock.patch.object(SeedTools, "run_tool", held):
            worker = threading.Thread(target=lambda: self.rpc(call(3, "list_templates"), sid))
            worker.start()
            self.assertTrue(entered.wait(30))
            from theseed_server import app as APP
            audits = []
            with mock.patch.object(APP, "audit", side_effect=lambda *a, **k: audits.append(1)):
                status, _, _ = self.request("GET", "/health", auth=None)
                self.assertIn(status, (200, 503))                                # the last answer, or none
                release.set()
                worker.join(60)
                time.sleep(0.3)                                                  # an audit queued behind it would run now
            self.assertEqual(audits, [])                                         # none was started without a worker

    def test_an_audit_done_before_its_callback_is_registered_never_deadlocks_health(self):
        """A worker can finish the audit before check() registers what runs when it is done, which then runs at once,
        in check()'s own thread. /health still answers within its bound, a second request too, and every worker slot
        comes back."""
        import concurrent.futures
        app = self.start(max_concurrency=2, max_connections=8, health_cache_seconds=0.01, health_timeout_seconds=5)

        class DoneAtSubmit:                              # the job is done by the time submit() returns
            def __init__(self, real):
                self.real = real

            def submit(self, fn, *args, **kwargs):
                job = self.real.submit(fn, *args, **kwargs)
                concurrent.futures.wait([job])
                return job

            def shutdown(self, *args, **kwargs):
                return self.real.shutdown(*args, **kwargs)
        app.work = DoneAtSubmit(app.work)
        for attempt in range(2):
            with self.subTest(attempt=attempt):
                time.sleep(0.05)                                                 # the last answer gets old
                connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
                try:
                    connection.request("GET", "/health")
                    answer = connection.getresponse()
                    self.assertEqual((answer.status, answer.read()), (200, b"ok\n"))
                finally:
                    connection.close()
        taken = [app.slots.acquire(blocking=False) for _ in range(2)]
        for got in taken:
            if got:
                app.slots.release()
        self.assertEqual(taken, [True, True])                                    # every slot is free again
        self.assertIsNone(app.health.running)

    def test_a_completed_audit_is_never_a_stale_failure_to_a_concurrent_check(self):
        """The worker publishes an audit's result before its job completes, so a second check() that finds the job done
        returns that result and its age, never (False, None), even while the first caller has not yet registered what
        runs when the job is done. The callback is held at a gate to make that window stand still."""
        app = self.start(max_concurrency=2, max_connections=8, health_cache_seconds=1000, health_timeout_seconds=5)
        health = app.health
        completed, gate, released = threading.Event(), threading.Event(), threading.Event()
        real_done = health._done

        def delayed_done(job):
            completed.set()                # the job is done; its callback has not published anything yet
            gate.wait(30)
            real_done(job)
            released.set()

        health._done = delayed_done
        first = []
        try:
            worker = threading.Thread(target=lambda: first.append(health.check()))
            worker.start()
            self.assertTrue(completed.wait(30))
            second = health.check()
            gate.set()
            self.assertTrue(released.wait(30))
            worker.join(60)
        finally:
            gate.set()
        self.assertEqual(second[0], True, second)
        self.assertIsNotNone(second[1])
        self.assertEqual(first[0][0], True, first)
        taken = [app.slots.acquire(blocking=False) for _ in range(2)]
        for got in taken:
            if got:
                app.slots.release()
        self.assertEqual(taken, [True, True])                              # every slot is free again
        self.assertIsNone(health.running)

    def test_an_origin_that_was_not_allowed_is_refused_on_every_route(self):
        self.start()
        for method, path in (("GET", "/health"), ("HEAD", "/health"), ("GET", "/nope"), ("GET", "/play/x")):
            with self.subTest(method=method, path=path):
                self.assertEqual(self.request(method, path, headers={"Origin": "http://evil.example"}, auth=None)[0], 403)


class SessionTests(Running):
    def setUp(self):
        super().setUp()
        self.start(max_sessions=2)

    def test_a_session_is_named_by_its_id_until_it_ends(self):
        status, headers, body = self.rpc(initialize())
        self.assertEqual(status, 200)
        sid = headers["mcp-session-id"]
        self.assertTrue(len(sid) >= 32 and all(0x21 <= ord(c) <= 0x7E for c in sid))
        self.assertEqual(json.loads(body)["result"]["protocolVersion"], "2025-11-25")
        ping = {"jsonrpc": "2.0", "id": 2, "method": "ping"}
        status, _, body = self.rpc(ping)
        self.assertEqual((status, json.loads(body)["error"]["code"]), (400, -32600))         # no session named
        self.assertEqual(self.rpc(ping, "no-such-session")[0], 404)
        self.assertEqual(self.rpc(ping, sid)[0], 200)
        self.assertEqual(self.rpc(ping, sid, "2025-11-25")[0], 200)
        self.assertEqual(self.rpc(ping, sid, "2025-06-18")[0], 400)                         # not what was negotiated
        self.assertEqual(self.rpc(ping, sid, "2024-11-05")[0], 400)                         # not a version this server speaks
        self.assertEqual(self.request("DELETE", "/mcp", headers={"Mcp-Session-Id": sid})[0], 200)
        self.assertEqual(self.rpc(ping, sid)[0], 404)
        self.assertEqual(self.request("DELETE", "/mcp", headers={"Mcp-Session-Id": sid})[0], 404)

    def test_tools_need_the_session_initialized_and_a_failed_initialize_opens_none(self):
        bad = initialize()
        del bad["params"]["clientInfo"]
        status, headers, body = self.rpc(bad)
        self.assertEqual((status, json.loads(body)["error"]["code"]), (200, -32602))
        self.assertNotIn("mcp-session-id", headers)

    def test_sessions_are_bounded(self):
        self.session()
        self.session()
        status, headers, _ = self.rpc(initialize())
        self.assertEqual((status, headers.get("retry-after")), (503, "5"))

    def test_a_march_session_may_send_a_batch(self):
        sid = self.session("2025-03-26")
        status, _, body = self.rpc([{"jsonrpc": "2.0", "id": 7, "method": "ping"},
                                    {"jsonrpc": "2.0", "method": "notifications/progress"}], sid)
        self.assertEqual((status, json.loads(body)), (200, [{"jsonrpc": "2.0", "id": 7, "result": {}}]))
        later = self.session()
        status, _, body = self.rpc([{"jsonrpc": "2.0", "id": 8, "method": "ping"}], later)
        self.assertEqual(json.loads(body)["error"]["code"], -32600)                       # batches only in 2025-03-26
        from theseed.mcp.stdio import MAX_BATCH_MEMBERS
        status, _, body = self.rpc([1] * (MAX_BATCH_MEMBERS + 1), sid)                     # too many members: one error
        self.assertEqual(status, 400)
        self.assertLess(len(body), 400)
        self.assertEqual(json.loads(body)["error"]["code"], -32600)


class ParityTests(Running):
    """The same requests, through the stdio transport and through HTTP: the same bytes back."""

    MESSAGES = [initialize("2025-11-25"), {"jsonrpc": "2.0", "method": "notifications/initialized"},
                {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
                call(3, "validate_zone", path="zones/zone-001"), call(4, "audit_pack", path="."),
                call(5, "get_spec", name="KERNEL_SPEC"), call(6, "list_templates"),
                call(7, "get_template", name="quest.md"), call(8, "scaffold_zone", zone_id="zone-x", name="X"),
                call(9, "nexus_convert", avatar={"avatar_id": "abc", "display_name": "d", "origin_world": "o"},
                     target_profile="ballistic_frontier"),
                call(10, "validate_zone_files", files=ZONE_FILES, world_pack=WORLD),
                call(11, "validate_zone", path="zones/nowhere"), call(12, "no_such_tool"),
                {"jsonrpc": "2.0", "id": 13, "method": "ping"}, {"jsonrpc": "2.0", "id": 14, "method": "nope/nope"},
                call(15, "audit_pack", path="../outside")]

    def stdio_lines(self) -> list[bytes]:
        stdin = io.BytesIO(b"".join(json.dumps(m).encode("utf-8") + b"\n" for m in self.MESSAGES))
        out = io.BytesIO()
        server = SeedServer(EXAMPLE, REPO)
        try:
            with mock.patch.dict(os.environ, {"TMPDIR": str(self.base)}):
                server.serve(stdin, out)
        finally:
            server.close()
        return out.getvalue().splitlines(keepends=True)

    def test_every_answer_is_byte_for_byte_the_stdio_answer(self):
        expected = self.stdio_lines()
        self.start()
        sid, answers = None, []
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.base)}):
            for message in self.MESSAGES:
                status, headers, body = self.rpc(message, sid)
                if sid is None:
                    sid = headers["mcp-session-id"]
                if "id" not in message:
                    self.assertEqual((status, body), (202, b""))
                    continue
                self.assertEqual(status, 200, body)
                answers.append(body)
        self.assertEqual(len(answers), len(expected))
        for message, http_body, stdio_line in zip([m for m in self.MESSAGES if "id" in m], answers, expected):
            with self.subTest(message.get("params", {}).get("name") or message["method"]):
                self.assertEqual(http_body, stdio_line)
        self.assertEqual([p.name for p in self.base.iterdir() if p.name.startswith("seed-mcp-")], [])

    def test_a_session_over_shared_tools_closes_nothing(self):
        tools = SeedTools(EXAMPLE, REPO)
        try:
            session = SeedServer.over(tools)
            self.assertFalse(session.initialized)
            session.close()
            self.assertTrue(tools.pack.read_bytes("world-pack.yaml", limit=1 << 20))   # still open
        finally:
            tools.close()


class LimitTests(Running):
    def blocking(self, release: threading.Event, entered: threading.Event):
        real = SeedTools.run_tool

        def run_tool(tool_self, tool, arguments):
            entered.set()
            release.wait(30)
            return real(tool_self, tool, arguments)
        return mock.patch.object(SeedTools, "run_tool", run_tool)

    def test_requests_beyond_the_concurrency_limit_are_turned_away(self):
        self.start(max_concurrency=1, max_connections=8)
        sid = self.session()
        release, entered = threading.Event(), threading.Event()
        results = []
        with self.blocking(release, entered):
            worker = threading.Thread(target=lambda: results.append(self.rpc(call(2, "list_templates"), sid)))
            worker.start()
            self.assertTrue(entered.wait(30))
            status, headers, _ = self.rpc(call(3, "list_templates"), sid)
            self.assertEqual((status, headers.get("retry-after")), (503, "1"))
            release.set()
            worker.join(60)
        self.assertEqual(results[0][0], 200)
        self.assertEqual(self.rpc(call(4, "list_templates"), sid)[0], 200)                  # the slot came back

    def test_a_request_that_runs_too_long_is_answered_with_its_id_and_keeps_its_slot(self):
        self.start(max_concurrency=1, request_timeout_seconds=0.5)
        sid = self.session()
        release, entered = threading.Event(), threading.Event()
        with self.blocking(release, entered):
            status, _, body = self.rpc(call(2, "list_templates"), sid)
            self.assertEqual(status, 504)
            error = json.loads(body)
            self.assertEqual((error["id"], error["error"]["code"]), (2, -32603))
            self.assertEqual(self.rpc(call(3, "list_templates"), sid)[0], 503)             # still at work: still counted
            release.set()
        deadline = time.monotonic() + 30
        while time.monotonic() < deadline and self.rpc({"jsonrpc": "2.0", "id": 4, "method": "ping"}, sid)[0] == 503:
            time.sleep(0.05)
        self.assertEqual(self.rpc(call(5, "list_templates"), sid)[0], 200)

    def test_connections_beyond_the_limit_are_closed(self):
        self.start(max_concurrency=1, max_connections=1)
        held = socket.create_connection(("127.0.0.1", self.port), timeout=30)      # a connection that sends nothing
        self.addCleanup(held.close)
        time.sleep(0.2)
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as second:
            second.sendall(b"GET /health HTTP/1.1\r\nHost: x\r\n\r\n")
            try:
                got = second.recv(100)
            except (ConnectionResetError, ConnectionAbortedError):          # Windows and macOS reset a socket
                if sys.platform not in ("win32", "darwin"):                     # closed unread; Linux ends it
                    raise
                got = b""
            self.assertEqual(got, b"")                                          # closed, nothing answered

    def test_the_default_address_is_the_loopback(self):
        self.assertEqual(Settings(root=EXAMPLE, data=self.base).host, "127.0.0.1")
        app = self.start()
        self.assertEqual(self.server.server_address[0], "127.0.0.1")
        self.assertIs(app, self.app)


class HealthTests(Running):
    def test_health_follows_the_pack(self):
        pack = self.base / "pack"
        shutil.copytree(EXAMPLE, pack, ignore=shutil.ignore_patterns("__pycache__"))
        self.start(root=pack, health_cache_seconds=0.05)
        self.assertEqual(self.request("GET", "/health", auth=None)[2], b"ok\n")
        (pack / "zones" / "zone-001" / "environment.yaml").write_bytes(b"atmosphere: [unclosed\n")
        time.sleep(0.1)
        self.assertEqual(self.request("GET", "/health", auth=None)[:3:2], (503, b"fail\n"))

    def test_health_checks_the_conversion_profile_as_the_strict_audit_does(self):
        """A world pack whose conversion profile cannot be used fails `seed audit --strict` and MCP `audit_pack`: it is
        not healthy either. The same pack naming a profile that exists is."""
        from theseed.nexus.profiles import audit_problem
        from theseed.pack import audit as audited
        for profile, expected in (("standard_melee_v1", (200, b"ok\n")), ("no_such_profile_v1", (503, b"fail\n")),
                                  ("Not An Id", (503, b"fail\n"))):
            with self.subTest(profile=profile):
                pack = self.base / f"pack-{len(expected[1])}-{profile.replace(' ', '_')}"
                shutil.copytree(EXAMPLE, pack, ignore=shutil.ignore_patterns("__pycache__"))
                manifest = pack / "world-pack.yaml"
                text = manifest.read_text(encoding="utf-8")
                self.assertIn('conversion_profile: "standard_melee_v1"', text)
                manifest.write_text(text.replace('conversion_profile: "standard_melee_v1"',
                                                 f'conversion_profile: "{profile}"'), encoding="utf-8")
                strict = audited(pack, strict=True, profile_check=audit_problem).code
                self.assertEqual(strict == 0, expected[0] == 200)              # what `seed audit --strict` says
                self.start(root=pack)
                self.assertEqual(self.request("GET", "/health", auth=None)[:3:2], expected)
                answer = self.rpc(call(1, "audit_pack", path="."), self.session())
                self.assertEqual(json.loads(answer[2])["result"]["structuredContent"]["ok"], expected[0] == 200)

    def test_a_pack_with_no_zone_is_not_healthy(self):
        (self.base / "empty").mkdir()
        self.start(root=self.base / "empty")
        self.assertEqual(self.request("GET", "/health", auth=None)[:3:2], (503, b"fail\n"))

    def test_an_error_no_message_was_kept_of_still_fails_health(self):
        """Health is the audit's verdict, and the audit counts every error it finds, kept or not: audited with no room
        for a message (max_zone_errors=0), a zone with an error still fails, and the same pack without it is ok."""
        import theseed_server.app as served
        from theseed.core.limits import ValidationLimits
        from theseed.pack import audit as audited
        zero = ValidationLimits(max_zone_errors=0)
        for error, expected in (("", (200, b"ok\n")), ("mood: grim\n", (503, b"fail\n"))):
            with self.subTest(with_an_error=bool(error)):
                pack = self.base / ("with-an-error" if error else "clean")
                shutil.copytree(EXAMPLE, pack, ignore=shutil.ignore_patterns("__pycache__"))
                env = pack / "zones" / "zone-001" / "environment.yaml"
                env.write_text(env.read_text(encoding="utf-8") + error, encoding="utf-8")
                with mock.patch.object(served, "audit", lambda root, **kw: audited(root, **{**kw, "limits": zero})):
                    self.start(root=pack)
                    self.assertEqual(self.request("GET", "/health", auth=None)[:3:2], expected)


class FailureTests(Running):
    """A request whose handling raises is answered with a 500 that says nothing of it (or, when its answer was begun
    already, its connection is closed), the server goes on serving, and the log holds one line naming the exception's
    type: never a traceback, nothing of the request or of the exception's text, and nothing at all on stderr."""

    MARK = "leak-6f1e2d"           # in the request and in the exception's text: never shown anywhere

    def raising(self, kind):
        def raiser(*args, **kwargs):
            raise kind(self.MARK)
        return raiser

    def test_a_failure_while_a_request_is_handled_is_one_line_and_a_clean_end(self):
        from theseed_server import app as served
        real_end_headers = served.Handler.end_headers

        def end_then_fail(handler):
            real_end_headers(handler)
            raise RuntimeError(self.MARK)
        post, get = "POST", "GET"
        cases = {        # label -> (what fails, request method and path, what the client gets, the line the log holds)
            "in the route, before any answer":
                (mock.patch.object(served.Handler, "framing", self.raising(RuntimeError)), post, "/mcp", 500,
                 "POST /mcp failed: RuntimeError"),
            "in the worker, raised again by its result":
                (mock.patch.object(served.App, "answer", self.raising(KeyError)), post, "/mcp", 500,
                 "POST /mcp failed: KeyError"),
            "in /health":
                (mock.patch.object(served.Health, "check", self.raising(ValueError)), get, "/health", 500,
                 "GET /health failed: ValueError"),
            "while the request is read":
                (mock.patch.object(served.DeadlineReader, "readline", self.raising(ConnectionResetError)), get,
                 "/health", 500, "failed: ConnectionResetError"),
            "after the answer's head was sent":
                (mock.patch.object(served.Handler, "end_headers", end_then_fail), get, "/health", "begun",
                 "GET /health failed: RuntimeError"),
            "while the connection is set up, before any request":
                (mock.patch.object(served.DeadlineReader, "__init__", self.raising(RuntimeError)), get, "/health",
                 "closed", "the connection failed: RuntimeError"),
        }
        unread = {"while the request is read", "while the connection is set up, before any request"}
        self.start()
        body = json.dumps(call(2, "list_templates", note=self.MARK)).encode()
        for label, (failing, method, path, expected, line) in cases.items():
            with self.subTest(label):
                head = (f"{method} {path}?q={self.MARK} HTTP/1.1\r\nHost: x\r\nX-Note: {self.MARK}\r\n"
                        f"Authorization: Bearer {self.app.token}\r\nContent-Type: application/json\r\n").encode()
                data = head + (b"Content-Length: %d\r\n\r\n" % len(body) + body if method == post else b"\r\n")
                before = len(self.log.getvalue())
                with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr, failing:
                    with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:
                        s.sendall(data)
                        answer, reset = b"", False
                        try:
                            while chunk := s.recv(65536):
                                answer += chunk
                        except (ConnectionResetError, ConnectionAbortedError):
                            # Windows and macOS reset a connection closed with the request unread, and may drop what
                            # was sent before the reset
                            if label not in unread or sys.platform not in ("win32", "darwin"):
                                raise
                            reset = True
                logged = self.log.getvalue()[before:]
                self.assertEqual(stderr.getvalue(), "")                        # no traceback, nothing at all
                self.assertIn(line, logged)
                self.assertNotIn("Traceback", logged)
                self.assertNotIn(self.MARK, logged)
                self.assertNotIn(self.MARK.encode(), answer)
                if reset:
                    pass                                                        # the log above is what is left
                elif expected == 500:
                    self.assertTrue(answer.startswith(b"HTTP/1.1 500 "), answer[:80])
                    self.assertTrue(answer.endswith(b"\r\n\r\n500 internal error: the request could not be answered\n"),
                                    answer[-80:])
                elif expected == "begun":                                      # the answer it began, then the end
                    self.assertTrue(answer.startswith(b"HTTP/1.1 200 "), answer[:80])
                    self.assertEqual(answer.count(b"HTTP/1.1 "), 1)
                else:
                    self.assertEqual(answer, b"")
                self.assertEqual(self.request("GET", "/health", auth=None)[2], b"ok\n")      # still serving
        taken = [self.app.slots.acquire(blocking=False) for _ in range(self.app.settings.max_concurrency)]
        for got in taken:
            if got:
                self.app.slots.release()
        self.assertTrue(all(taken))                                             # every worker slot came back

    def test_a_call_that_fails_unexpectedly_is_answered_as_stdio_answers_it_and_logged_in_one_line(self):
        """A tool or method that raises (a fault, not one of its refusals) is answered with the very error the stdio
        transport gives for it (-32603 and the exception's type), but nothing goes to stderr, which is the server's log:
        one line there names the exception's type, never its text or a traceback."""
        from theseed.mcp.stdio import encode_message
        self.start()
        sid = self.session()
        cases = {"a tool": (call(5, "list_templates"), mock.patch.object(SeedTools, "run_tool", self.raising(RuntimeError)),
                            "RuntimeError"),
                 "a method": ({"jsonrpc": "2.0", "id": 6, "method": "tools/list"},
                              mock.patch.object(SeedServer, "tool_specs", self.raising(LookupError)), "LookupError")}
        for label, (message, failing, kind) in cases.items():
            with self.subTest(label), failing:
                stdio = SeedServer(EXAMPLE, REPO)
                try:
                    with mock.patch("sys.stderr", new_callable=io.StringIO):     # stdio writes its traceback there
                        stdio.handle(initialize())
                        stdio.handle({"jsonrpc": "2.0", "method": "notifications/initialized"})
                        expected = stdio.handle(message)
                finally:
                    stdio.close()
                before = len(self.log.getvalue())
                with mock.patch("sys.stderr", new_callable=io.StringIO) as stderr:
                    status, _, body = self.rpc(message, sid)
                logged = self.log.getvalue()[before:]
                self.assertEqual(status, 200)
                self.assertEqual(json.loads(body)["error"], {"code": -32603, "message": f"internal error: {kind}"})
                self.assertEqual(body, encode_message(expected))                # what stdio answers, byte for byte
                self.assertEqual(stderr.getvalue(), "")
                self.assertIn(f"a JSON-RPC call failed: {kind}", logged)
                self.assertNotIn("Traceback", logged)
                self.assertNotIn(self.MARK, logged)
                self.assertNotIn(self.MARK.encode(), body)


class LogTests(Running):
    def test_ipv6_urls_enclose_the_address_in_brackets(self):
        if not socket.has_ipv6:
            self.skipTest("no IPv6 support")
        try:
            with socket.socket(socket.AF_INET6) as probe:
                probe.bind(("::1", 0))
        except OSError:
            self.skipTest("no IPv6 loopback")
        self.start(host="::1")
        self.assertIn(f"serving MCP at http://[::1]:{self.port}/mcp ", self.log.getvalue())

    def test_the_log_names_the_route_and_the_status_and_never_the_request_target(self):
        self.start()
        self.request("GET", "/health?token=s3cret-in-a-query", auth=None)
        self.request("POST", "/mcp?key=s3cret-in-a-query", initialize(), auth=None)          # refused: 401
        self.request("GET", "/play/s3cret-in-a-path")
        with socket.create_connection(("127.0.0.1", self.port), timeout=30) as s:       # a request line that is wrong
            s.sendall(b"GET /health?token=s3cret-in-a-bad-line HTTP/9.9\r\n\r\n")
            s.recv(65536)
        log = self.log.getvalue()
        self.assertNotIn("s3cret", log)
        self.assertIn("GET /health 200", log)
        self.assertIn("POST /mcp 401", log)
        self.assertIn("GET /play 501", log)


class CheckServerTests(unittest.TestCase):
    """server/check_server.py sends the token only to a server that answered the first two checks as one should."""

    def fake(self, health: tuple, unauthenticated: int) -> tuple:
        import http.server
        seen = []

        class Handler(http.server.BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def answer(self, status, body=b""):
                seen.append((self.command, self.path, self.headers.get("Authorization")))
                self.send_response(status)
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                self.answer(*health)

            def do_POST(self):
                self.rfile.read(int(self.headers.get("Content-Length") or 0))
                self.answer(unauthenticated, b"{}")

            do_DELETE = do_POST
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1], seen

    def test_a_token_file_with_anything_around_the_token_is_refused_before_anything_is_sent(self):
        """check_server.py reads the token file as the server does, the token alone: a file with anything around it, or
        anything that is no token, is refused before any request is made."""
        sys.path.insert(0, str(HERE.parents[1]))
        import check_server
        base = Path(tempfile.mkdtemp(prefix="seed-check-"))
        self.addCleanup(shutil.rmtree, base, True)
        token = base / "token"
        port, seen = self.fake((200, b"ok\n"), 401)
        for label, content in TokenTests.UNUSABLE.items():
            with self.subTest(label):
                token.write_bytes(content.encode("latin-1"))
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    code = check_server.main(["--port", str(port), "--token-file", str(token)])
                self.assertEqual(code, 1)
                self.assertIn("holds no usable token", out.getvalue())
                self.assertEqual(seen, [])                                              # nothing was asked

    def test_the_token_never_goes_to_a_server_that_failed_the_first_checks(self):
        sys.path.insert(0, str(HERE.parents[1]))
        import check_server
        base = Path(tempfile.mkdtemp(prefix="seed-check-"))
        self.addCleanup(shutil.rmtree, base, True)
        token = base / "token"
        token.write_text("t" * 43, encoding="ascii")
        for label, health, unauthenticated in (("no 401", (200, b"ok\n"), 200), ("health not ok", (503, b"fail\n"), 401),
                                               ("something else on the port", (200, b"<html>"), 401)):
            with self.subTest(label):
                port, seen = self.fake(health, unauthenticated)
                with contextlib.redirect_stdout(io.StringIO()):
                    code = check_server.main(["--port", str(port), "--token-file", str(token)])
                self.assertEqual(code, 1)
                self.assertEqual([auth for _, _, auth in seen if auth], [])              # never sent

    def test_a_token_file_that_is_not_a_file_of_its_own_is_never_read(self):
        """The container writes below the data directory and may put anything at secrets/ or its token, so
        check_server.py takes the token file and the directory it is in as themselves: a token that is a link (to
        anywhere), a FIFO (never waited on) or a directory, or a directory of it that is a link or a junction, is
        refused before any request is made, and nothing of what it leads to is read or sent."""
        sys.path.insert(0, str(HERE.parents[1]))
        import check_server
        base = Path(tempfile.mkdtemp(prefix="seed-check-"))
        self.addCleanup(shutil.rmtree, base, True)
        outside = base / "outside"
        outside.mkdir()
        (outside / "token").write_bytes(b"e" * 40)                # token-shaped: it would be sent, were it read
        cases = {}                                                  # label -> the token file given
        places = (base / f"data-{n}" for n in itertools.count())    # each its own, one that could not be made too

        def case(label: str, make) -> None:
            data = next(places)
            (data / "secrets").mkdir(parents=True)
            try:
                make(data / "secrets")
            except OSError as failure:                             # a link needs a privilege on Windows
                with self.subTest(label):
                    self.skipTest(f"it cannot be made here ({failure.strerror})")
                return
            cases[label] = data / "secrets" / "token"
        case("the token is a link to a file elsewhere", lambda s: (s / "token").symlink_to(outside / "token"))
        case("the token is a link to a token beside it", lambda s: ((s / "real").write_bytes(b"t" * 43),
                                                                    (s / "token").symlink_to("real")))
        case("the token is a directory", lambda s: (s / "token").mkdir())

        def linked(secrets: Path) -> None:
            secrets.rmdir()
            secrets.symlink_to(outside, target_is_directory=True)
        case("its directory is a link to a directory elsewhere", linked)
        if WINDOWS:
            import _winapi

            def junction(secrets: Path) -> None:
                secrets.rmdir()
                _winapi.CreateJunction(str(outside), str(secrets))
            case("its directory is a junction to a directory elsewhere", junction)
            case("the token is a junction to a directory elsewhere",
                 lambda s: _winapi.CreateJunction(str(outside), str(s / "token")))
        else:
            case("the token is a FIFO", lambda s: os.mkfifo(s / "token"))
        port, seen = self.fake((200, b"ok\n"), 401)
        for label, token in cases.items():
            with self.subTest(label):
                done = subprocess.run([sys.executable, str(HERE.parents[1] / "check_server.py"), "--port", str(port),
                                       "--token-file", str(token)], capture_output=True, timeout=60)
                out = done.stdout.decode("utf-8", "replace")
                self.assertEqual(done.returncode, 1, out + done.stderr.decode("utf-8", "replace"))
                self.assertIn("is not a file of its own", out)
                self.assertIn("nothing was sent", out)
                self.assertEqual(seen, [])                                              # nothing was asked
        missing = base / "nowhere" / "token"
        with contextlib.redirect_stdout(io.StringIO()) as out:
            self.assertEqual(check_server.main(["--port", str(port), "--token-file", str(missing)]), 1)
        self.assertIn("cannot be read", out.getvalue())
        self.assertEqual(seen, [])
        token = base / "token"
        token.write_bytes(b"t" * 43)
        with contextlib.redirect_stdout(io.StringIO()):                               # the control: it is sent
            check_server.main(["--port", str(port), "--token-file", str(token)])
        self.assertIn("Bearer " + "t" * 43, [auth for _, _, auth in seen])

    #: --host values that are no loopback address as written (a name among them, localhost too: none is looked up)
    NOT_LOOPBACK = ("192.0.2.1", "10.0.0.1", "0.0.0.0", "::", "::ffff:192.0.2.1", "fe80::1", "[192.0.2.1]",
                    "localhost", "LOCALHOST", "localhost.", "example.invalid", "127.1", "2130706433", "0x7f000001",
                    "127.0.0.01", "127.0.0.1.", " 127.0.0.1", "127.0.0.1 ", "127.0.0.1:8765", "١٢٧.0.0.1", "")
    #: --host values that are loopback addresses as written
    LOOPBACK = ("127.0.0.1", "127.0.0.2", "127.255.255.254", "::1", "[::1]", "0:0:0:0:0:0:0:1", "::ffff:127.0.0.1",
                "[127.0.0.1]")

    def test_the_token_goes_to_a_loopback_address_alone_unless_remote_is_allowed(self):
        """The token goes over plain HTTP, readable on its way: check_server.py refuses a --host that is not a loopback
        address as written (127.0.0.0/8 or ::1, an IPv4-mapped 127.x.y.z too; judged by the text alone, a name never
        looked up, localhost included) unless --allow-remote is given. A refusal is a usage error (exit 2) that reads no
        token file, looks nothing up and opens no connection."""
        sys.path.insert(0, str(HERE.parents[1]))
        import check_server
        base = Path(tempfile.mkdtemp(prefix="seed-check-"))
        self.addCleanup(shutil.rmtree, base, True)
        missing = base / "no-token"                     # were it read, the run would stop on it, not on the host
        for host in self.NOT_LOOPBACK:
            with self.subTest(host=host):
                err = io.StringIO()
                with mock.patch("http.client.HTTPConnection") as connection, \
                        mock.patch("socket.getaddrinfo") as lookup, mock.patch("socket.create_connection") as connect, \
                        contextlib.redirect_stdout(io.StringIO()), contextlib.redirect_stderr(err):
                    with self.assertRaises(SystemExit) as stop:
                        check_server.main(["--host", host, "--port", "1", "--token-file", str(missing)])
                self.assertEqual(stop.exception.code, 2)
                self.assertIn("is not a loopback address", err.getvalue())
                self.assertIn("--allow-remote", err.getvalue())
                self.assertEqual((connection.call_count, lookup.call_count, connect.call_count), (0, 0, 0))
                self.assertFalse(check_server.loopback(host))
        for host in self.LOOPBACK:
            with self.subTest(host=host):
                self.assertTrue(check_server.loopback(host))
        token = base / "token"
        token.write_text("t" * 43, encoding="ascii")
        for label, args in (("a loopback address", ["--host", "127.0.0.1"]), ("the default", []),
                            ("a name, allowed", ["--host", "localhost", "--allow-remote"])):
            with self.subTest(label):
                port, seen = self.fake((200, b"ok\n"), 401)       # passes the first two checks: the token goes
                with contextlib.redirect_stdout(io.StringIO()):
                    check_server.main([*args, "--port", str(port), "--token-file", str(token)])
                self.assertIn("Bearer " + "t" * 43, [auth for _, _, auth in seen])
        with mock.patch("http.client.HTTPConnection") as connection, contextlib.redirect_stdout(io.StringIO()):
            check_server.main(["--host", "192.0.2.1", "--allow-remote", "--port", "1", "--token-file", str(token)])
        self.assertEqual(connection.call_args.args[:2], ("192.0.2.1", 1))      # allowed: asked, as told


class SettingsTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(tempfile.mkdtemp(prefix="seed-server-settings-"))
        self.addCleanup(shutil.rmtree, self.base, True)

    def test_a_configuration_key_may_be_set_only_once(self):
        config = self.base / "server.json"
        for raw in ('{"allowed_origins": [], "allowed_origins": []}', '{"play":{"enabled":true,"enabled":false}}'):
            with self.subTest(raw):
                config.write_text(raw, "utf-8")
                with self.assertRaises(ValueError):
                    read_config(config)

    def test_a_configuration_file_sets_known_keys_only(self):
        config = self.base / "server.json"
        config.write_text(json.dumps({"port": 9000, "max_concurrency": 2, "allowed_origins": ["http://localhost:3000"]}),
                          encoding="utf-8")
        self.assertEqual(read_config(config), {"port": 9000, "max_concurrency": 2,
                                               "allowed_origins": ("http://localhost:3000",)})
        for bad, why in (({"port": "9000"}, "wrong type"), ({"token": "x"}, "unknown configuration key"),
                         ([1], "one JSON object"), ({"max_concurrency": True}, "wrong type")):
            with self.subTest(bad):
                config.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    read_config(config)
                self.assertIn(why, str(caught.exception))

    def test_a_configuration_directory_is_read_when_it_holds_server_json(self):
        from theseed_server.settings import build_parser, from_args
        argv = ["--root", str(EXAMPLE), "--data", str(self.base / "d"), "--config-dir", str(self.base)]
        self.assertEqual(from_args(build_parser().parse_args(argv)).port, 8765)          # none there: the defaults
        (self.base / "server.json").write_text('{"port": 9100, "max_sessions": 3}', encoding="utf-8")
        got = from_args(build_parser().parse_args(argv))
        self.assertEqual((got.port, got.max_sessions), (9100, 3))
        self.assertEqual(from_args(build_parser().parse_args(argv + ["--port", "9200"])).port, 9200)   # options win
        (self.base / "server.json").write_text('{"secret": 1}', encoding="utf-8")
        with self.assertRaises(ValueError):
            from_args(build_parser().parse_args(argv))

    def test_settings_are_checked(self):
        base = Settings(root=EXAMPLE, data=self.base)
        for change, why in (({"host": "localhost"}, "IP address"), ({"port": 70000}, "port"),
                            ({"max_concurrency": 0}, "at least 1"), ({"request_timeout_seconds": float("inf")}, "seconds"),
                            ({"max_connections": 1, "max_concurrency": 4}, "max_connections"),
                            ({"allowed_origins": ("http://x/",)}, "origin")):
            with self.subTest(change):
                with self.assertRaises(ValueError) as caught:
                    Settings(**{**base.__dict__, **change}).check()
                self.assertIn(why, str(caught.exception))
        self.assertEqual(Settings(**{**base.__dict__, "host": "::1"}).check().host, "::1")
        for name in ("request_timeout_seconds", "read_timeout_seconds", "session_idle_seconds", "health_cache_seconds"):
            with self.subTest(name), self.assertRaises(ValueError):         # a JSON integer float() cannot hold
                Settings(**{**base.__dict__, name: 10 ** 401}).check()


class CommandTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-server-cmd-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.env = {**os.environ, "PYTHONPATH": os.pathsep.join(SOURCES), "PYTHONDONTWRITEBYTECODE": "1"}

    def test_a_start_that_cannot_happen_is_one_line_and_status_2(self):
        for argv, why in ((["--root", str(self.base / "missing"), "--data", str(self.base / "d")], "not found"),
                          (["--root", str(EXAMPLE), "--data", str(self.base / "d"), "--host", "localhost"], "IP address")):
            with self.subTest(why):
                done = subprocess.run([sys.executable, "-m", "theseed_server", *argv, "--checkout", str(REPO)],
                                      capture_output=True, encoding="utf-8", errors="replace", timeout=60, env=self.env)
                self.assertEqual((done.returncode, done.stdout), (2, ""))
                self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
                self.assertIn(why, done.stderr)

    @unittest.skipIf(WINDOWS, "on Windows a signal cannot be sent to another process (os.kill ends it outright)")
    def test_sigterm_stops_the_server_after_the_running_requests(self):
        proc = subprocess.Popen([sys.executable, "-m", "theseed_server", "--root", str(EXAMPLE), "--data",
                                 str(self.base / "d"), "--checkout", str(REPO), "--port", "0"],
                                stderr=subprocess.PIPE, stdout=subprocess.DEVNULL, env=self.env)
        try:
            port = None
            deadline = time.monotonic() + 60
            while port is None and time.monotonic() < deadline:
                line = proc.stderr.readline().decode("utf-8", "replace")
                if "serving MCP at http://127.0.0.1:" in line:
                    port = int(line.split("http://127.0.0.1:")[1].split("/")[0])
            self.assertIsNotNone(port)
            connection = http.client.HTTPConnection("127.0.0.1", port, timeout=30)
            connection.request("GET", "/health")
            self.assertEqual(connection.getresponse().read(), b"ok\n")
            connection.close()
            proc.send_signal(signal.SIGTERM)
            self.assertEqual(proc.wait(timeout=60), 128 + signal.SIGTERM)
        finally:
            if proc.poll() is None:
                proc.kill()
                proc.wait()
            proc.stderr.close()


if __name__ == "__main__":
    unittest.main()
