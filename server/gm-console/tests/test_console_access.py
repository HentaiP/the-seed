#!/usr/bin/env python3
"""Who the GM console lets in: every route of `ROUTES`, asked by nobody, by someone else, from another site, from another
port of the same host name, under another name and through a funnel. A route that is not in `CASES` below fails here, so
one that is added comes with its tests.

    python server/gm-console/tests/test_console_access.py
"""

from __future__ import annotations

import io
import json
import os
import re
import shlex
import shutil
import socket
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_case import GM, ORIGIN, REPO, SITE, STONE_DISCORD, ConsoleCase  # noqa: E402

from theseed_gm import confine, web  # noqa: E402
from theseed_gm import settings as gm_settings  # noqa: E402
from theseed_gm.web import FILES, MAX_BODY, ROUTES, STATIC, main  # noqa: E402

HOST = SITE.split(":")[0]

#: route name -> (a path of it, the body of a write that would do something)
CASES = {
    "session": ("/api/session", None), "status": ("/api/status", None), "overview": ("/api/overview", None),
    "players": ("/api/players", None), "player": ("/api/players/{pid}", None), "world": ("/api/world", None),
    "usage": ("/api/usage", None), "records": ("/api/records", None), "record": ("/api/records/reports/" + "0" * 20, None),
    "audit": ("/api/audit", None), "action": ("/api/actions/{op}", None),
    "show_discord": ("/api/players/{pid}/discord", {}),
    "show_content": ("/api/players/{pid}/content", {"reason": "玩家回報敘事有問題", "character": "{character}"}),
    "move": ("/api/players/{pid}/move", {"op": "{op}", "zone": "zone-b", "character": "{character}"}),
    "revoke_sessions": ("/api/players/{pid}/revoke-sessions", {"op": "{op}"}),
    "reset": ("/api/players/{pid}/reset", {"op": "{op}", "character": "{character}", "confirm": "阿石", "reason": "玩家要求"}),
    "delete_actions": ("/api/players/{pid}/delete-actions", {"op": "{op}", "character": "{character}", "confirm": "阿石",
                                                             "reason": "玩家要求"}),
    "pause": ("/api/world/pause", {"op": "{op}"}), "resume": ("/api/world/resume", {"op": "{op}"}),
    "stop_event": ("/api/world/stop-event", {"op": "{op}", "event": "0" * 32}),
    "cancel": ("/api/actions/{op}/cancel", {}), "notice": ("/api/world/notice", {"op": "{op}", "text": "今晚十點維護"}),
    **{name: ("/" if name == "index.html" else f"/{name}", None) for name in FILES},
}

#: what is wrong with a request, as changes of what the console's own page sends (None: the header is not there)
STRANGERS = {
    "no identity": {"Tailscale-User-Login": None},
    "an empty identity": {"Tailscale-User-Login": ""},
    "someone else": {"Tailscale-User-Login": "someone@example.com"},
    "a name that begins like the operator's": {"Tailscale-User-Login": GM + ".example.net"},
    "two names in one": {"Tailscale-User-Login": f"someone@example.com, {GM}"},
    "another site": {"Sec-Fetch-Site": "cross-site", "Origin": "https://evil.example"},
    "another site, no Origin sent": {"Sec-Fetch-Site": "cross-site", "Origin": None},
    "another site, a sandboxed frame": {"Sec-Fetch-Site": "cross-site", "Origin": "null"},
    "a browser that does not say where from": {"Sec-Fetch-Site": None},
    # the public site: the same host name, another port
    "another port of this host": {"Sec-Fetch-Site": "same-site", "Origin": f"https://{HOST}"},
    "another port of this host, no Origin sent": {"Sec-Fetch-Site": "same-site", "Origin": None},
    "another port of this host, its cookies along": {"Sec-Fetch-Site": "same-site", "Origin": f"https://{HOST}",
                                                     "Cookie": "__Host-seed_play=secret-of-a-player"},
    "another port of this host, by its Origin alone": {"Origin": f"https://{HOST}"},
    "a third port of this host, by its Origin alone": {"Origin": f"https://{HOST}:9443"},
    "a third port of this host": {"Sec-Fetch-Site": "same-site", "Origin": f"https://{HOST}:9443"},
    "this host over plain HTTP": {"Origin": f"http://{SITE}"},
    "no host": {"Host": None},
    "another host": {"Host": "evil.example"},
    "another host that points here": {"Host": "evil.example:8443", "Origin": "https://evil.example:8443"},
    "this host on another port": {"Host": HOST, "Origin": f"https://{HOST}"},
    "the port itself": {"Host": "127.0.0.1:8790", "Origin": "http://127.0.0.1:8790"},
    "a funnel": {"Tailscale-Funnel-Request": "?1"},
}


class AccessTests(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.player_client = self.player(STONE_DISCORD, "阿石")
        self.play_turn(self.player_client, "#look 看看四周")
        self.console(records=[{"id": "reports", "title": "回報", "path": str(self.base / "reports"), "format": "markdown"}])

    def request_of(self, route):
        path, body = CASES[route.name]
        pid = self.player_client.player_id
        mark = self.mark(f"/api/players/{pid}") if "{character}" in json.dumps(body) else ""
        fill = lambda text: text.replace("{pid}", pid).replace("{op}", self.op()).replace("{character}", mark)  # noqa: E731
        return fill(path), None if body is None else fill(json.dumps(body, ensure_ascii=False)).encode("utf-8")

    def test_every_route_has_its_case(self):
        self.assertEqual({r.name for r in ROUTES}, set(CASES), "a route was added without a case (or a case left over)")
        for route in ROUTES:
            path, _ = self.request_of(route)
            self.assertIsNotNone(route.match(route.method, path), route)
            self.assertIn(route.kind, ("static", "read", "write"))
            self.assertEqual(route.kind == "write", route.method == "POST", route)

    def test_a_stranger_is_told_nothing_and_does_nothing_on_every_route(self):
        """No identity, someone else, another site, another port of the same host name, another host, a funnel: one
        answer for all of them, on every route and on one that does not exist."""
        before = self.files()
        for route in ROUTES:
            path, body = self.request_of(route)
            for who, changed in STRANGERS.items():
                with self.subTest(route=route.name, who=who):
                    headers = {**self.good_headers(route.method), **changed}
                    status, got, raw = self.raw(route.method, path, [(k, v) for k, v in headers.items() if v is not None],
                                                body)
                    self.assertEqual((status, raw), (403, b"403\n"))
                    self.assertNotIn("server", got)
        for who, changed in STRANGERS.items():
            headers = {**self.good_headers(), **changed}
            status, _, raw = self.raw("GET", "/api/nothing", [(k, v) for k, v in headers.items() if v is not None])
            self.assertEqual((status, raw), (403, b"403\n"), who)
        self.assertEqual(self.files(), before)
        self.assertEqual(self.audit_lines(), [])
        log = self.gm_log.getvalue()
        self.assertIn("WARNING: a request came through a public funnel", log)
        for secret in ("someone@example.com", "evil.example", "secret-of-a-player", "阿石"):
            self.assertNotIn(secret, log)

    def wire(self, head: str, body: bytes = b"") -> tuple[bytes, bytes]:
        """(what came before the body was sent, what came after) of a request that waits to be told to send its body: it is
        sent once a 100 came, and never when a final answer did."""
        with socket.create_connection(("127.0.0.1", self.gm_port), timeout=30) as s:
            s.sendall(head.encode("ascii"))
            first = b""
            while not first.endswith(b"\r\n\r\n") and (got := s.recv(1)):
                first += got
            if first.startswith(b"HTTP/1.1 100 "):
                s.sendall(body)
            rest = b""
            while got := s.recv(65536):
                rest += got
            return first, rest

    def test_the_console_requires_a_whole_header_block(self):
        head = "GET /api/status HTTP/1.1\r\n" + "".join(f"{k}: {v}\r\n" for k, v in self.good_headers().items())
        for data in (head.replace("\r\n", "\n", 1) + "\r\n", head.replace("GET ", "GET\r") + "\r\n",
                     head + "X: a\rb\r\n\r\n", head + "X: a\n\r\n", head + "\n", head.replace("\r\n", "\n") + "\n"):
            with self.subTest(data):
                self.assertTrue(self.wire(data)[0].startswith(b"HTTP/1.1 403 "))
        for line in ("Not a header", "X: a\r\n folded", "X: a\u0001b", ("X: " + "x" * 33000 + "\r\n") * 2):
            with self.subTest(line[:15]):
                answer, body = self.wire(head + line + "\r\n\r\n")
                self.assertTrue(answer.startswith(b"HTTP/1.1 403 "), answer[:60])
                self.assertEqual(body, b"403\n")
        self.assertTrue(self.wire(head + "X: ok\r\n\r\n")[0].startswith(b"HTTP/1.1 200 "))

    def test_what_is_no_request_of_a_known_version_gets_the_one_answer_with_its_headers(self):
        for line in ("GET / HTTP/2.0", "GET / HTTP/x", "GET", "PUT /", "HEAD / HTTP/2.0", "BREW / HTTP/1.1"):
            with self.subTest(line):
                head, rest = self.wire(f"{line}\r\nHost: x\r\n\r\n")
                self.assertTrue(head.startswith(b"HTTP/1.1 403 "), head[:60])
                self.assertIn(b"\r\nX-Content-Type-Options: nosniff\r\n", head)
                self.assertEqual(rest, b"" if line.startswith("HEAD") else b"403\n")

    def test_nobody_is_asked_for_a_body_before_the_request_was_let_in(self):
        """Expect: 100-continue: a stranger gets the one answer strangers get, at once, and no word before it; so does whoever
        is let in for something that takes no such body. What is judged is judged on the headers alone."""
        good = self.good_headers("POST")
        body = json.dumps({"text": "維護公告", "op": self.op()}, ensure_ascii=False).encode("utf-8")

        def head(line="POST /api/world/notice HTTP/1.1", size=len(body), **changed):
            headers = {**good, "Content-Length": str(size), "Expect": "100-continue", **{k.replace("_", "-"): v for k, v in changed.items()}}
            return "\r\n".join([line, *(f"{k}: {v}" for k, v in headers.items() if v is not None)]) + "\r\n\r\n"
        waited, drain = [], web.Handler._drain

        def draining(handler):
            handler.rfile = unittest.mock.Mock(wraps=handler.rfile)
            drain(handler)
            waited.extend(handler.rfile.read.mock_calls)
        patched = unittest.mock.patch.object(web.Handler, "_drain", draining)
        patched.start()
        self.addCleanup(patched.stop)
        for what, given, status in (
                ("a stranger", head(Tailscale_User_Login=None), 403), ("a funnel", head(Tailscale_Funnel_Request="?1"), 403),
                ("another site", head(Origin="https://evil.example"), 403), ("no token", head(X_GM_CSRF=None), 403),
                ("no such route", head("POST /api/nothing HTTP/1.1"), 404), ("a method it does not take", head("GET /api/world/notice HTTP/1.1"), 405),
                ("a stranger who reads", head("GET / HTTP/1.1", Tailscale_User_Login=None), 403),
                ("no JSON", head(Content_Type="text/plain"), 415), ("too much", head(size=MAX_BODY + 1), 413), ("a static file", head("GET /styles.css HTTP/1.1"), 200)):
            with self.subTest(what):
                first, rest = self.wire(given)
                self.assertTrue(first.startswith(b"HTTP/1.1 %d " % status), first[:60])
                self.assertNotIn(b" 100 ", first + rest)
        self.assertEqual(waited, [], "it waited for a body nobody was asked for")
        self.assertEqual(self.audit_lines(), [])
        first, rest = self.wire(head(), body)
        self.assertEqual(first, b"HTTP/1.1 100 Continue\r\n\r\n")
        self.assertTrue(rest.startswith(b"HTTP/1.1 200 "), rest[:80])
        self.assertEqual(rest.count(b"HTTP/1.1 "), 1)

    def files(self) -> dict:
        return {str(p.relative_to(self.base)): p.read_bytes() for p in (self.base / "data").rglob("*")
                if p.is_file() and not p.name.endswith(".lock")}       # (Windows lets nobody read one that is held)

    def test_every_route_answers_its_own_page(self):
        for route in sorted(ROUTES, key=lambda r: r.name == "reset"):       # (after it there is no name to type)
            path, body = self.request_of(route)
            with self.subTest(route=route.name):
                status, got, raw = self.raw(route.method, path, list(self.good_headers(route.method).items()), body)
                self.assertEqual(status, 404 if route.name in ("record", "action", "cancel") else 200, raw[:200])
                self.assert_hardened(got)

    def assert_hardened(self, got: dict) -> None:
        policy = got["content-security-policy"]
        for part in ("default-src 'none'", "script-src 'self'", "frame-ancestors 'none'", "connect-src 'self'"):
            self.assertIn(part, policy)
        self.assertNotIn("unsafe", policy)
        self.assertNotIn("http", policy)
        self.assertEqual((got["cache-control"], got["x-frame-options"], got["cross-origin-resource-policy"]),
                         ("no-store", "DENY", "same-origin"))
        self.assertEqual(got["origin-agent-cluster"], "?1")
        self.assertFalse({"set-cookie", "server", "access-control-allow-origin"} & set(got))

    def test_the_address_bar_opens_the_first_page_and_nothing_else(self):
        for route in ROUTES:
            path, body = self.request_of(route)
            headers = {**self.good_headers(route.method), "Sec-Fetch-Site": "none"}
            status, _, _ = self.raw(route.method, path, list(headers.items()), body)
            self.assertEqual(status, 200 if path == "/" else 403, route)
        self.assertEqual(self.ask("HEAD", "/", Sec_Fetch_Site="none")[0], 403)

    def test_a_write_needs_the_origin_the_token_and_json(self):
        for route in (r for r in ROUTES if r.kind == "write"):
            path, body = self.request_of(route)
            for what, changed, status in (
                    ("no origin", {"Origin": None}, 403), ("no token", {"X-GM-CSRF": None}, 403),
                    ("another token", {"X-GM-CSRF": "A" * 43}, 403),
                    ("a form", {"Content-Type": "application/x-www-form-urlencoded"}, 415),
                    ("text", {"Content-Type": "text/plain"}, 415), ("no type", {"Content-Type": None}, 415)):
                with self.subTest(route=route.name, what=what):
                    headers = {**self.good_headers("POST"), **changed}
                    got = self.raw("POST", path, [(k, v) for k, v in headers.items() if v is not None], body)
                    self.assertEqual(got[0], status, got[2])
            for bad in (b"", b"[]", b"{", b'{"op":1,"op":2}', b'"x"', b"\xff", b'{"extra":1}'):
                self.assertIn(self.raw("POST", path, list(self.good_headers("POST").items()), bad)[0], (400, 422), bad)
            self.assertEqual(self.raw("POST", path, list(self.good_headers("POST").items()), b" " * 20000)[0], 413)
        self.assertEqual(self.audit_lines(), [])

    def test_the_token_is_one_persons(self):
        self.close_console()
        self.console(allowed_logins=[GM, "second@example.com"])
        token = self.gm.csrf("second@example.com")
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": self.op()}, X_GM_CSRF=token),
                         (403, {"error": "csrf"}))

    def test_a_repeated_header_is_refused(self):
        for name, value in (("Tailscale-User-Login", GM), ("Host", SITE), ("Sec-Fetch-Site", "same-origin")):
            headers = [*self.good_headers().items(), (name, value)]
            self.assertEqual(self.raw("GET", "/api/status", headers)[0], 403, name)

    def test_other_methods_and_paths(self):
        for method in ("PUT", "DELETE", "PATCH", "OPTIONS", "TRACE"):
            self.assertEqual(self.ask(method, "/api/world/pause", Origin=ORIGIN)[0], 405, method)
        for path in ("/api/status?x=1", "/../settings.py", "/src/../../web.py", "/%2e%2e/web.py", "//evil.example/",
                     "/src/", "/api/players/p_0", "/tests/x"):
            self.assertEqual(self.ask("GET", path)[0], 404, path)
        self.assertEqual(self.ask("GET", "/api/players/p_" + "0" * 20), (404, {"error": "not_found"}))

    def test_what_is_no_http_is_refused_without_a_word(self):
        for sent in (b"nonsense\r\n\r\n", b"GET /\r\n\r\n", b"GET / HTTP/1.1\r\nHost : x\r\n\r\n", b"\x16\x03\x01\r\n\r\n"):
            with socket.create_connection(("127.0.0.1", self.gm_port), timeout=10) as s:
                s.sendall(sent)
                got = b""
                while chunk := s.recv(4096):
                    got += chunk
            self.assertNotIn(b"200", got.split(b"\r\n")[0])
            self.assertNotRegex(got, rb"(?i)python|nonsense|error response")

    def test_a_stranger_who_sends_no_body_holds_no_place(self):
        """More of them than there are places, each promising a body that never comes: answered at once, and the console's
        own page with them."""
        head = f"POST /api/world/pause HTTP/1.1\r\nHost: {SITE}\r\nTailscale-User-Login: x@example.com\r\n" \
               "Content-Length: 65536\r\n\r\n"
        began = time.monotonic()
        for _ in range(3):
            many = [socket.create_connection(("127.0.0.1", self.gm_port), timeout=10) for _ in range(web.MAX_CONNECTIONS - 2)]
            for s in many:
                s.sendall(head.encode("ascii"))
            self.assertEqual(self.ask("GET", "/api/status")[0], 200)
            for s in many:
                self.assertTrue(s.recv(100).startswith(b"HTTP/1.1 403"))
                s.close()
        self.assertLess(time.monotonic() - began, 5)
        with unittest.mock.patch.object(web.Handler, "_drain", side_effect=AssertionError("waited for a stranger")), \
                socket.create_connection(("127.0.0.1", self.gm_port), timeout=10) as s:
            s.sendall(head.encode("ascii"))
            self.assertTrue(s.recv(100).startswith(b"HTTP/1.1 403"))        # (the wait is for those let in alone)

    def test_a_connection_has_a_time_however_slowly_it_goes_on(self):
        with unittest.mock.patch.object(web, "CONNECTION_SECONDS", 1.0):
            with socket.create_connection(("127.0.0.1", self.gm_port), timeout=10) as s:
                began = time.monotonic()
                with self.assertRaises(OSError):
                    s.sendall(b"GET / HTTP/1.1\r\nX: ")
                    while time.monotonic() - began < 8:             # a byte now and then, well within the time of one read
                        s.sendall(b"x")
                        time.sleep(0.1)
                        s.settimeout(0.01)
                        try:
                            if s.recv(1) == b"":
                                raise ConnectionResetError
                        except TimeoutError:
                            pass
                self.assertLess(time.monotonic() - began, 4)
        self.assertEqual(self.ask("GET", "/api/status")[0], 200)
        until = time.monotonic() + 10                                  # (a thread ends a moment after its answer came)
        while self.gm_web.open and time.monotonic() < until:
            time.sleep(0.01)
        self.assertEqual(self.gm_web.open, {})

    def test_it_listens_on_this_host_alone(self):
        self.assertEqual(self.gm_web.server_address[0], "127.0.0.1")


class StaticTests(unittest.TestCase):
    """The page itself: no markup is ever made of text, nothing inline, nothing from elsewhere. (That no
    file names a work is `scripts/validate_world.py`'s to say.)"""

    def test_the_files_served_are_the_files_there(self):
        self.assertEqual({p.relative_to(STATIC).as_posix() for p in STATIC.rglob("*") if p.is_file()}, set(FILES))

    def test_no_text_becomes_markup_or_code(self):
        for name in FILES:
            text = (STATIC / name).read_text("utf-8")
            code = re.sub(r"(?m)^\s*(//|\*|/\*).*$", "", text)
            for word in ("innerHTML =", ".innerHTML", ".outerHTML", "insertAdjacentHTML", "document.write", "eval(",
                         "new Function", "DOMParser", "localStorage", "sessionStorage", "document.cookie", "javascript:"):
                self.assertNotIn(word, code, name)
            if not name.endswith(".svg"):
                self.assertEqual([u for u in re.findall(r"https?://[^\s'\"]+", code) if "www.w3.org" not in u], [], name)
        html = (STATIC / "index.html").read_text("utf-8")
        self.assertNotRegex(html, r"<style|\sstyle=|\son[a-z]+=|<script(?![^>]*\ssrc=)")


@unittest.skipUnless(sys.platform != "win32", "the limits are a Linux service manager's")
class ConfinementTests(ConsoleCase):
    """The console looks whether the unit's limits are there, and changes nothing by looking."""

    def seen(self) -> dict:
        return {p: (p.stat().st_mtime_ns, p.stat().st_ctime_ns, p.stat().st_size) for p in (self.base / "data").rglob("*")}

    def test_without_limits_it_says_so_or_does_not_start(self):
        self.start()
        self.player(STONE_DISCORD, "阿石")
        self.stop_server()
        before = self.seen()
        self.assertEqual(confine.problems(self.base / "data"), ["data_writable", "secrets_readable"])
        self.console()
        self.assertEqual(self.get("/api/overview")["unconfined"], ["data_writable", "secrets_readable"])
        self.assertIn("WARNING: not confined: the service manager's limits are not in force", self.gm_log.getvalue())
        self.assertEqual(self.seen(), before)
        self.close_console()
        with self.assertRaises(gm_settings.ConfigError):
            self.console(confinement="refuse")
        self.assertEqual(self.seen(), before)
        given = self.config()
        del given["confinement"]                              # (what a test sets: nothing said is refuse)
        with self.assertRaisesRegex(gm_settings.ConfigError, "limits of the unit are not in force"):
            web.App(gm_settings.from_dict(given), log=self.gm_log, health=self.health)
        self.assertEqual(self.seen(), before)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root writes everywhere")
    def test_each_thing_left_open_is_found(self):
        """The limits stood in for by modes: nothing to write but the inbox and the answers, no secret to list."""
        self.start()
        self.player(STONE_DISCORD, "阿石")
        self.service.pause()
        self.stop_server()
        data = self.base / "data"
        for name in ("inbox", "taken", "done"):
            (data / "play" / "admin" / name).mkdir(parents=True, exist_ok=True)
        modes = {p: p.stat().st_mode for p in [data, *data.rglob("*")]}
        self.addCleanup(lambda: [p.chmod(m) for p, m in modes.items() if p.exists()])
        for path in sorted(modes, reverse=True):
            if path.parent.name != "admin" or path.name == "taken":
                path.chmod(0o500 if path.is_dir() else 0o400)
        (data / "secrets").chmod(0)
        self.assertEqual(confine.problems(data), [])
        self.console(confinement="refuse")
        self.assertEqual(self.get("/api/overview")["unconfined"], [])
        self.assertIn("confined: ", self.gm_log.getvalue())
        self.do("/api/world/pause", until=("waiting",))
        for path, mode, said in ((data / "play" / "players.json", 0o600, "data_writable"),
                                 (data / "play" / "world" / "world.json", 0o600, "data_writable"),
                                 (data / "play" / "admin" / "taken", 0o700, "data_writable"),
                                 (data / "play" / "admin", 0o700, "data_writable"),
                                 (data / "play", 0o700, "data_writable"), (data / "secrets", 0o500, "secrets_readable")):
            was = path.stat().st_mode
            path.chmod(mode)
            self.assertEqual(confine.problems(data), [said], path)
            path.chmod(was)

    @unittest.skipIf(os.name != "posix" or os.geteuid() == 0, "modes are POSIX, and root reads everything")
    def test_secrets_that_are_not_there_yet_are_not_hidden_ones(self):
        """A server that never ran, or whose secrets were removed for new ones, makes them beside a console that runs: whether
        the unit hides them is not known, and `refuse` does not start. Only what the system keeps from it is hidden."""
        self.start()
        self.player(STONE_DISCORD, "阿石")
        self.stop_server()
        data, secrets = self.base / "data", self.base / "data" / "secrets"
        for name in ("inbox", "done"):
            (data / "play" / "admin" / name).mkdir(parents=True, exist_ok=True)
        modes = {p: p.stat().st_mode for p in [data, *data.rglob("*")] if secrets not in (p, p.parent)}
        self.addCleanup(lambda: [p.chmod(m) for p, m in modes.items()])

        def close():
            for path in sorted(modes, reverse=True):
                if path.parent.name != "admin":
                    path.chmod(0o500 if path.is_dir() else 0o400)

        def not_let_in(said):
            self.assertEqual(confine.problems(data), [said])
            with self.assertRaises(gm_settings.ConfigError):
                self.console(confinement="refuse")
            self.assertIn(said, self.gm_log.getvalue())
        shutil.rmtree(secrets)
        close()
        not_let_in("secrets_missing")
        self.assertIn("start seed-server once", self.gm_log.getvalue())
        data.chmod(0o700)
        secrets.symlink_to(self.base / "nowhere")              # (a link to nothing: what comes there later is read)
        close()
        not_let_in("secrets_missing")
        data.chmod(0o700)
        secrets.unlink()
        secrets.write_text("", "utf-8")
        close()
        not_let_in("secrets_unknown")
        data.chmod(0o700)
        secrets.unlink()
        secrets.mkdir()
        secrets.chmod(0o100)                                   # its names cannot be listed, and one that is known is opened
        close()
        not_let_in("secrets_readable")
        secrets.chmod(0)
        self.addCleanup(secrets.chmod, 0o700)
        self.assertEqual(confine.problems(data), [])
        self.console(confinement="refuse")
        with unittest.mock.patch.object(confine.os, "scandir", side_effect=OSError(5, "Input/output error")):
            self.assertEqual(confine.problems(data), ["secrets_unknown"])

    def test_the_page_has_words_for_each_limit_that_is_not_there(self):
        words = (STATIC / "src" / "strings.js").read_text("utf-8")
        said = re.findall(r"(\w+): '", re.search(r"export const UNCONFINED = \{(.*?)\};", words, re.S)[1])
        self.assertEqual(sorted(said), sorted(confine.SAID))

    def test_the_units_are_the_systems_and_the_example_refuses(self):
        """A user unit's limits can be missing without a word (measured on a deployment's host): these are system units."""
        deploy = STATIC.parents[2] / "deploy"
        for name in ("gm-console.service.example", "gm-prices@.service.example"):
            unit = (deploy / name).read_text("utf-8")
            directives = [line for line in unit.splitlines() if line and line[0] not in "#["]
            for want in ("ProtectSystem=strict", "ProtectHome=read-only", "NoNewPrivileges=yes", "CapabilityBoundingSet="):
                self.assertIn(want, directives, name)
            self.assertNotRegex("\n".join(directives), r"%h|default\.target|PrivateUsers", name)
        console = (deploy / "gm-console.service.example").read_text("utf-8")
        for want in ("WantedBy=multi-user.target", "IPAddressDeny=any", "IPAddressAllow=localhost",
                     "InaccessiblePaths=/srv/seed/data/secrets", "RestrictAddressFamilies=AF_INET AF_INET6"):
            self.assertIn(want, console.splitlines())     # ([::1] is a loopback health_url the settings accept)
        prices = (deploy / "gm-prices@.service.example").read_text("utf-8").splitlines()
        for want in ("User=seed-prices", "IPAddressDeny=localhost link-local", "IPAddressAllow=127.0.0.53 127.0.0.54",
                     "InaccessiblePaths=/srv/seed/data", "InaccessiblePaths=-/srv/seed/backups"):
            self.assertIn(want, prices)            # what reaches out reaches nothing here
        # with arguments too it runs as the unit and in no other way: an instance of its own for each run, whose file no
        # other run reads or takes away, the daily one least of all
        for want in ("ExecStart=/srv/seed/gm-console-app/venv/bin/seed-gm-prices --file /srv/seed/gm-prices/prices.json $GM_PRICES_ARGS",
                     "Environment=GM_PRICES_ARGS=", "EnvironmentFile=-/run/gm-prices/%i", "ExecStopPost=+/usr/bin/rm -f /run/gm-prices/%i"):
            self.assertIn(want, prices)
        readme = (deploy.parent / "README.md").read_text("utf-8")
        self.assertNotRegex(readme + "\n".join(prices), r"sudo -u seed-prices")
        self.assertNotIn("gm-prices.once", readme + "\n".join(prices))
        self.assertIn("Unit=gm-prices@daily.service", (deploy / "gm-prices.timer.example").read_text("utf-8").splitlines())
        # both of what a start says of its limits have the word the README looks for, in this start's lines alone
        self.assertRegex(readme, r"_SYSTEMD_INVOCATION_ID=.*InvocationID.*gm-console")
        self.assertIn("systemctl is-active gm-console", readme)
        self.assertIn("User=seed", console.splitlines())
        written = re.findall(r"(?m)^ReadWritePaths=(.*)$", console)
        self.assertEqual(written, ["/srv/seed/data/play/admin/inbox", "/srv/seed/data/play/admin/done", "/srv/seed/gm-console"])
        self.assertEqual(json.loads((deploy / "gm-console.example.json").read_text("utf-8"))["confinement"], "refuse")


def environment_file(text: str) -> dict[str, str]:
    """What systemd reads of an EnvironmentFile (measured on systemd 262): one `KEY=VALUE` a line, quotes around the
    value and backslashes taken, no variable expansion; a line that is no such line is skipped."""
    out = {}
    for line in text.splitlines():
        line = line.strip()
        if not line or line[0] in "#;" or "=" not in line:
            continue
        key, _, value = line.partition("=")
        key, value = key.strip(), value.strip()
        if not key or any(ch.isspace() for ch in key):
            continue
        if len(value) >= 2 and value[0] == value[-1] and value[0] in "\"'":
            value = value[1:-1]
        if not value.startswith("'"):
            value = re.sub(r"\\(.)", r"\1", value)
        out[key] = value
    return out


def exec_words(value: str) -> list[str]:
    """What ExecStart makes of one `$WORD` from the environment (`$GM_PRICES_ARGS`): split at whitespace, quotes keep
    their words together and are taken, backslashes are taken, nothing inside the value is expanded."""
    words, word, quote, i = [], "", "", 0
    while i < len(value):
        ch = value[i]
        if quote:
            if ch == quote:
                quote = ""
            elif ch == "\\" and quote == '"' and i + 1 < len(value):
                i += 1
                word += value[i]
            else:
                word += ch
        elif ch in " \t\n":
            if word:
                words.append(word)
                word = ""
        elif ch in "\"'":
            quote = ch
        elif ch == "\\" and i + 1 < len(value):
            i += 1
            word += value[i]
        else:
            word += ch
        i += 1
    if word:
        words.append(word)
    return words


@unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("bash"), "a function for the shell of a Linux host")
class PriceFunctionTests(unittest.TestCase):
    """`gm_prices` as the README gives it, with stand-ins for what it runs as root."""

    #: functions of the same shell, which come before any program: nothing here can reach the system's own `sudo`
    FAKES = """
sudo() { "$@"; }
journalctl() { echo "said: $*"; }
systemctl() {
  echo "$*" >> "$BASE/asked"
  [ "$1" = start ] || return 0
  local id=${2#gm-prices@}; cat "$BASE/run/${id%.service}" >> "$BASE/given"
  return "$FAIL"
}
"""

    #: arguments (each one word, as the operator typed it) that must not reach the EnvironmentFile: a newline writes a
    #: line of its own (another variable for the unit), a space would be two words in ExecStart, quotes and a backslash
    #: are read by systemd, and `--file` is the unit's own argument (a second one points the run at another list).
    HOSTILE = (
        ("--retire", "a\nLD_PRELOAD=/tmp/x.so"),
        ("--retire", "a\n--file", "/tmp/other.json"),
        ("--retire", "a b"),
        ("--retire", "a'b"),
        ("--retire", 'a"b'),
        ("--retire", "a\\b"),
        ("--retire", "$HOME"),
        ("--retire", "a;b"),
        ("--retire", "a%n"),
        ("--retire", "a#b"),
        ("--file", "/tmp/other.json"),
        ("--file=/tmp/other.json",),
        ("--map", "a=v/a", "--file", "/tmp/other.json"),
        ("--map", "a=b/c d"),
        ("--map", "a=b/c\n--file=/tmp/other.json"),
        ("--map", "=v/a"),
        ("--map", "a="),
        ("--map", "a=b/c/d"),
        ("--from", "2026-12-20\nSEED_INJECTED=1"),
        ("--from", "2026-1-1"),
        ("--retire",),
        ("--map",),
        ("--from",),
        ("--", "--file", "/tmp/other.json"),
        ("--retire", "a", "extra"),
        ("--retire", "--file", "--from", "2026-12-20"),
        ("--map", "--file=v/a"),
    )

    def setUp(self):
        self.base = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.base, True)
        self.run_dir = self.base / "run"
        readme = (STATIC.parents[2] / "README.md").read_text("utf-8")
        self.function = re.search(r"(?ms)^gm_prices\(\) \{.*?^\}$", readme)[0].replace("/run/gm-prices", str(self.run_dir))

    def call(self, *args: str, fail: int = 0, more: str = "") -> subprocess.CompletedProcess:
        script = f"{self.FAKES}{more}\n{self.function}\ngm_prices {' '.join(args)}"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                              env={"PATH": "/usr/bin:/bin", "BASE": str(self.base), "FAIL": str(fail)})

    def call_words(self, *args: str, fail: int = 0) -> subprocess.CompletedProcess:
        """`gm_prices` given each argument as the shell hands words to it (quoted as a person would have quoted them)."""
        script = f"{self.FAKES}\n{self.function}\ngm_prices {shlex.join(args)}"
        return subprocess.run(["bash", "-c", script], capture_output=True, text=True, timeout=30, stdin=subprocess.DEVNULL,
                              env={"PATH": "/usr/bin:/bin", "BASE": str(self.base), "FAIL": str(fail)})

    def test_it_says_how_the_run_went_and_leaves_nothing_behind(self):
        for fail in (0, 1, 5):
            ran = self.call("--map a=v/a --map b=v/b", fail=fail)
            self.assertEqual(ran.returncode, fail, ran.stderr)
            self.assertIn("said: ", ran.stdout)
            self.assertEqual(list(self.run_dir.iterdir()), [])
        self.assertEqual((self.base / "given").read_text("utf-8"), "GM_PRICES_ARGS=--map a=v/a --map b=v/b\n" * 3)
        started = [line for line in (self.base / "asked").read_text("utf-8").splitlines() if line.startswith("start ")]
        self.assertEqual(len(set(started)), 3)                        # each run is one of its own
        self.assertTrue(all(re.fullmatch(r"start gm-prices@[0-9a-z_]+\.service", line) for line in started), started)

    def test_without_its_file_nothing_is_run(self):
        for tee in ("tee() { return 1; }", 'tee() { head -c 9 > "$1"; return 1; }'):          # (the disk was full at once, or half way)
            self.assertNotEqual(self.call("--retire a", more=tee).returncode, 0)
            self.assertFalse((self.base / "asked").exists())
            self.assertEqual(list(self.run_dir.iterdir()), [], tee)

    def test_arguments_the_unit_could_not_take_as_words_are_refused_and_nothing_is_written(self):
        """gm_prices writes its arguments as one line of a systemd EnvironmentFile (which reads quotes and backslashes,
        and where a newline is a line of its own: another variable for the unit) and the unit splits them into words at
        `$GM_PRICES_ARGS`. So only `--map MODEL=vendor/name`, `--from YYYY-MM-DD` and `--retire MODEL` go through, of
        A-Z a-z 0-9 . _ - / =; everything else, `--file` among it, is refused before a file is made."""
        for args in self.HOSTILE:
            with self.subTest(args=args):
                ran = self.call_words(*args)
                self.assertEqual(ran.returncode, 2, ran.stderr)
                self.assertIn("gm_prices:", ran.stderr)
                self.assertFalse((self.base / "asked").exists(), args)
                self.assertFalse((self.base / "given").exists(), args)
                self.assertEqual(list(self.run_dir.iterdir()) if self.run_dir.exists() else [], [], args)

    def test_local_model_names_can_include_a_slash(self):
        for words in (("--map", "vendor/model=vendor/model"), ("--retire", "vendor/model")):
            with self.subTest(words=words):
                ran = self.call_words(*words)
                self.assertEqual(ran.returncode, 0, ran.stderr)
                self.assertEqual((self.base / "given").read_text("utf-8").splitlines()[-1], "GM_PRICES_ARGS=" + " ".join(words))

    def test_the_accepted_arguments_are_the_words_of_the_unit(self):
        ran = self.call_words("--map", "text-model-a=vendor-a/text-model-a-1214", "--from", "2026-12-20",
                              "--retire", "old-model", "--map", "b=v/b")
        self.assertEqual(ran.returncode, 0, ran.stderr)
        line = "GM_PRICES_ARGS=--map text-model-a=vendor-a/text-model-a-1214 --from 2026-12-20 --retire old-model --map b=v/b\n"
        self.assertEqual((self.base / "given").read_text("utf-8"), line)
        self.assertEqual(exec_words(environment_file(line)["GM_PRICES_ARGS"]),
                         ["--map", "text-model-a=vendor-a/text-model-a-1214", "--from", "2026-12-20",
                          "--retire", "old-model", "--map", "b=v/b"])
        self.assertEqual(list(self.run_dir.iterdir()), [])

    def test_what_systemd_reads_of_an_environment_file(self):
        """The two rules gm_prices guards against, as systemd reads them: a newline in the line writes a second
        variable for the unit, and words are split at whitespace when `$GM_PRICES_ARGS` is expanded."""
        self.assertEqual(environment_file("GM_PRICES_ARGS=--retire a\nLD_PRELOAD=/tmp/x.so\n"),
                         {"GM_PRICES_ARGS": "--retire a", "LD_PRELOAD": "/tmp/x.so"})     # what the whitelist stops
        self.assertEqual(exec_words("--retire a b"), ["--retire", "a", "b"])               # (a space: two arguments)
        self.assertEqual(exec_words(environment_file(
            "GM_PRICES_ARGS=--retire \"a b\" --map c=d/e\\ f --retire $HOME --retire \"q;r\"\n")["GM_PRICES_ARGS"]),
            ["--retire", "a b", "--map", "c=d/e", "f", "--retire", "$HOME", "--retire", "q;r"])

    @unittest.skipUnless(shutil.which("systemd-run"), "systemd-run is not installed here")
    def test_systemd_itself_reads_the_file_and_splits_the_words_so(self):
        """The same against a real systemd (its user manager, a temporary unit of its own, none installed or changed):
        the unguarded line writes a second variable, and the accepted line gives the unit exactly the words given."""
        run = ["systemd-run", "--user", "--wait", "--pipe", "-q"]
        try:
            probe = subprocess.run([*run, "/bin/true"], capture_output=True, timeout=30)
        except (OSError, subprocess.TimeoutExpired) as failure:
            self.skipTest(f"no user systemd manager here: {failure}")
        if probe.returncode != 0:
            self.skipTest("no user systemd manager here")
        injected = self.base / "injected"
        injected.write_text("GM_PRICES_ARGS=--retire a\nSEED_INJECTED=1\n", "utf-8")
        got = subprocess.run([*run, f"--property=EnvironmentFile={injected}", sys.executable, "-c",
                              "import os; print(os.environ.get('SEED_INJECTED'))"], capture_output=True, text=True, timeout=30)
        self.assertEqual(got.stdout.strip(), "1", got.stderr)             # the newline the whitelist refuses does this
        ran = self.call_words("--map", "a=v/a", "--retire", "b")
        self.assertEqual(ran.returncode, 0, ran.stderr)
        accepted = self.base / "accepted"
        accepted.write_text((self.base / "given").read_text("utf-8"), "utf-8")
        got = subprocess.run([*run, f"--property=EnvironmentFile={accepted}", sys.executable, "-c",
                              "import os, sys; print(sys.argv[1:], os.environ.get('SEED_INJECTED'))",
                              "$GM_PRICES_ARGS"], capture_output=True, text=True, timeout=30)
        self.assertEqual(got.stdout.strip(), "['--map', 'a=v/a', '--retire', 'b'] None", got.stderr)


class ConfigTests(unittest.TestCase):
    def good(self, **changed) -> dict:
        base = Path(REPO.anchor) / "srv"
        out = {"data": str(base / "data"), "state": str(base / "gm"), "allowed_logins": [GM], "allowed_hosts": [SITE]}
        out.update(changed)
        return {k: v for k, v in out.items() if v is not ...}

    def test_health_url_has_no_credentials_or_zero_port(self):
        for host in (":pw@127.0.0.1", "@127.0.0.1", "127.0.0.1:0", "127.\t0.0.1", "[::1", "127.0.0.1:"):
            with self.subTest(host), self.assertRaises(gm_settings.ConfigError):
                gm_settings.from_dict(self.good(server={"health_url": f"http://{host}/health"}))
        gm_settings.from_dict(self.good(server={"health_url": "http://[::1]:8080/health"}))

    def test_nobody_let_in_is_no_start(self):
        for key in ("allowed_logins", "allowed_hosts"):
            for value in ([], [""], ["  "], "gm@example.com", None, ...):
                with self.assertRaises(gm_settings.ConfigError, msg=(key, value)):
                    gm_settings.from_dict(self.good(**{key: value}))

    def test_what_is_refused(self):
        data = self.good()["data"]
        for changed in ({"allowed_logins": ["*"]}, {"allowed_logins": ["*@example.com"]},
                        {"allowed_hosts": ["https://x.example"]}, {"allowed_hosts": ["x.example/"]},
                        {"host": "0.0.0.0"}, {"port": 70000}, {"port": True}, {"data": "data"}, {"state": data},
                        {"state": data + "/gm"}, {"server": {"health_url": "http://example.com/health"}},
                        {"server": {"health_url": "http://localhost:8765/health"}},
                        {"server": {"health_url": "http://127.0.0.1:8765/mcp"}}, {"server": {"token": "x"}},
                        {"timezone": "Nowhere/None"}, {"title": "a\nb"}, {"confinement": "off"}, {"content_turns": 0}, {"content_turns": 500},
                        {"records": [{"id": "x", "title": "x", "path": data + "/play/turns", "format": "markdown"}]},
                        {"records": [{"id": "../x", "title": "x", "path": "/x", "format": "markdown"}]},
                        {"unknown": 1}):
            with self.assertRaises(gm_settings.ConfigError, msg=changed):
                gm_settings.from_dict(self.good(**changed))

    def test_the_example_is_one_that_reads_and_the_command_says_why_it_does_not_start(self):
        example = json.loads((STATIC.parents[2] / "deploy" / "gm-console.example.json").read_text("utf-8"))
        if sys.platform != "win32":                 # (its paths are a Linux host's)
            self.assertEqual(gm_settings.from_dict(example).port, 8790)
        err, sys.stderr = sys.stderr, io.StringIO()
        try:
            self.assertEqual(main(["--config", str(REPO / "no-such-file.json")]), 2)
            self.assertIn("cannot start", sys.stderr.getvalue())
        finally:
            sys.stderr = err


if __name__ == "__main__":
    unittest.main()
