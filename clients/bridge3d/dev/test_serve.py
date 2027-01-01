#!/usr/bin/env python3
"""serve.py over real sockets: files, the policy, the import rewrite, and /play passed through unchanged.

    python3 clients/bridge3d/dev/test_serve.py
"""

from __future__ import annotations

import http.client
import json
import re
import socket
import sys
import tempfile
import threading
import unittest
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import serve  # noqa: E402

PAGE = ('<!doctype html><script type="importmap">{"imports":{"three":"https://cdn.example/npm/three@0.170.0/build/three.module.js"}}'
        '</script><script type="module" src="./main.js"></script>')
CODE = "import * as T from 'three';\nimport { L } from 'three/addons/loaders/L.js';\nconst m = import('./three.js'); // from 'three-ish'\n"


class UpgradeTests(unittest.TestCase):
    def test_handshake_and_first_frame_are_preserved(self):
        reply = b"HTTP/1.1 101 Switching Protocols\r\nConnection: Upgrade\r\nUpgrade: websocket\r\n\r\n\x81\x02ok"
        a, b = socket.socketpair()
        with a, b:
            a.sendall(reply)
            code, received = serve.Handler.upgrade_reply(b)
            self.assertEqual(code, 101)
            self.assertEqual(received, reply[:len(received)])
            self.assertIn(b"\r\n\r\n", received)

    def test_declined_upgrade_does_not_become_a_tunnel(self):
        a, b = socket.socketpair()
        with a, b:
            a.sendall(b"HTTP/1.1 429 Too Many Requests\r\nRetry-After: 5\r\n\r\n")
            self.assertEqual(serve.Handler.upgrade_reply(b), (429, [("Retry-After", "5")]))


class ServeTests(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        base = Path(temp.name).resolve()
        self.docs, self.three = base / "docs", base / "three"
        (self.docs / "scene").mkdir(parents=True)
        (self.docs / "scene" / "index.html").write_text(PAGE)
        (self.docs / "scene" / "main.js").write_bytes(CODE.encode())        # (the same line ends on every system)
        (self.docs / ".hidden").write_text("no")
        self.list = base / "scenes.json"
        self.list.write_text('{"scenes": {"one": {"url": "{scenes}/docs/scene/"}}}')
        (base / "secret.txt").write_text("secret")
        (self.docs / "out").symlink_to(base / "secret.txt")
        (self.docs / "indexed").mkdir()
        (self.docs / "indexed" / "index.html").symlink_to(base / "secret.txt")      # a directory's index, out of the root
        (self.docs / "away").symlink_to(base)
        (self.docs / "same").mkdir()
        (self.docs / "same" / "index.html").symlink_to(self.docs / "scene" / "index.html")
        (self.three / "build").mkdir(parents=True)
        (self.three / "build" / "three.module.js").write_text("export {};")
        self.fake = serve.speaking_fake([("z-1", "廣場"), ("z-2", "小徑")], True, speed=0.02, phantoms=0)
        self.addCleanup(self.fake.server_close)
        self.addCleanup(self.fake.shutdown)

    def start(self, play=None, **options):
        """Both sites. `self.port` and `self.origin` are the shell's, `self.scenes` the port of the scenes'."""
        here, there = serve.make_sites(0, 0, docs=self.docs, scenes=self.list, play=play or ("127.0.0.1", self.fake.server_address[1]), quiet=True,
                                       fake=self.fake, **{"secret": "s", **options})
        for site in (here, there):
            threading.Thread(target=site.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
            self.addCleanup(site.server_close)
            self.addCleanup(site.shutdown)
        self.here, self.there = here, there
        self.port, self.scenes = here.server_address[1], there.server_address[1]
        self.origin = f"http://127.0.0.1:{self.port}"

    def raw(self, *lines, port=None, body=b"") -> bytes:
        """Send these header lines as they are; the answer up to the end of the connection."""
        with socket.create_connection(("127.0.0.1", port or self.port), timeout=10) as s:
            s.sendall("\r\n".join([*lines, "", ""]).encode() + body)
            out = b""
            while chunk := s.recv(65536):
                out += chunk
            return out

    def call(self, method, path, body=None, port=None, **headers):
        """One request. On the scenes' site everything is below its secret, "s" here."""
        if port is not None and port == self.scenes:
            path = "/s" + path
        c = http.client.HTTPConnection("127.0.0.1", port or self.port, timeout=10)
        try:
            data = None if body is None else json.dumps(body).encode()
            if data is not None:
                headers["Content-Type"] = "application/json"
            c.request(method, path, body=data, headers={k.replace("_", "-"): v for k, v in headers.items()})
            r = c.getresponse()
            return r.status, dict(r.getheaders()), r.read()
        finally:
            c.close()

    def test_presence_upgrade_requires_get_without_a_body(self):
        self.start()
        for method, body, status in (("POST", None, 405), ("GET", {"data": 1}, 400)):
            with self.subTest(method):
                self.assertEqual(self.call(method, serve.PRESENCE, body, Upgrade="websocket")[0], status)

    def test_each_site_has_its_own_files(self):
        """No scene on the shell's site, and nothing of a player on the scenes'."""
        self.start(three=self.three)
        shell = ("/", "/src/app.js", "/styles.css", "/clients/web/styles.css", "/clients/web/src/turns.js", "/clients/bridge3d/src/bridge.js", "/clients/shell/",
                 "/clients/shell/?scene=one", "/clients/shell/shell.css", "/clients/shell/src/shell.js", "/clients/shell/scenes.json", "/__sign_in")
        scenes = ("/docs/same/", "/docs/scene/", "/docs/scene/main.js", "/vendor/three/build/three.module.js")
        for path in shell:
            self.assertEqual((self.call("GET", path)[0], self.call("GET", path, port=self.scenes)[0]), (200, 404), path)
        for path in scenes:
            self.assertEqual((self.call("GET", path)[0], self.call("GET", path, port=self.scenes)[0]), (404, 200), path)
        self.assertEqual((self.call("GET", "/play/v1/session")[0], self.call("GET", "/play/v1/session", port=self.scenes)[0]), (401, 404))
        self.assertEqual(self.call("GET", "/play/v1/auth/login", port=self.scenes)[0], 404)
        self.assertEqual(self.call("GET", "/hostile/", port=self.scenes)[0], 404)
        self.assertEqual(json.loads(self.call("GET", "/clients/shell/scenes.json")[2])["scenes"]["one"]["url"], f"http://localhost:{self.scenes}/s/docs/scene/")
        status, headers, _ = self.call("GET", "/docs/scene?a=1", port=self.scenes)
        self.assertEqual((status, headers["Location"]), (301, "/s/docs/scene/?a=1"))
        for path in ("/docs/../secret.txt", "/docs/%2e%2e/secret.txt", "/docs/.hidden", "/docs/out", "/docs/none", "/docs/indexed/", "/docs/away/", "/docs/away/secret.txt",
                     "/docs/away", "/clients/bridge3d/dev/serve.py", "/clients/shell/dev/hostile/hostile.js", "/clients/shell/kit/scene-port.js",
                     "/clients/web/src/../dev/fake_play_server.py"):
            for port in (self.port, self.scenes):
                self.assertEqual(self.call("GET", path, port=port)[0], 404, path)
        self.assertEqual(self.call("POST", "/docs/scene/", {}, port=self.scenes)[0], 405)
        self.start(hostile=True)
        self.assertEqual((self.call("GET", "/hostile/")[0], self.call("GET", "/hostile/", port=self.scenes)[0]), (404, 200))

    def test_the_scenes_are_below_a_path_nobody_can_guess(self):
        """With CORS open any page the developer visits could read them."""
        paths = set()
        for _ in range(2):
            self.start(secret=None)
            url = json.loads(self.call("GET", "/clients/shell/scenes.json")[2])["scenes"]["one"]["url"]
            path = url.split(str(self.scenes), 1)[1]
            self.assertRegex(path, r"^/[\w-]{16,}/docs/scene/$")
            paths.add(path)
            get = lambda p: int(self.raw(f"GET {p} HTTP/1.1", f"Host: localhost:{self.scenes}", "Origin: https://elsewhere.test", "Connection: close", port=self.scenes).split()[1])  # noqa: E731
            self.assertEqual(get(path), 200)
            for guess in ("/", "/docs/scene/", "/docs/", "/s/docs/scene/", path[:-13], path.replace("/docs/scene/", "/")):
                self.assertEqual(get(guess), 404, guess)
        self.assertEqual(len(paths), 2)

    def test_a_scene_s_files_are_for_a_page_without_an_origin(self):
        """A frame without allow-same-origin asks from "null", with CORS; the shell's site says nothing of the kind."""
        self.start(three=self.three)
        for path in ("/docs/scene/", "/docs/scene/main.js", "/vendor/three/build/three.module.js"):
            status, headers, _ = self.call("GET", path, port=self.scenes, Origin="null")
            self.assertEqual((status, headers["Access-Control-Allow-Origin"]), (200, "*"), path)
        for path in ("/", "/clients/shell/", "/clients/shell/scenes.json", "/play/v1/session"):
            self.assertEqual(self.call("GET", path, Origin="null")[0], 403, path)
            self.assertNotIn("Access-Control-Allow-Origin", self.call("GET", path)[1], path)

    def test_the_shell_s_policies(self):
        """The shell page may show one frame, of the scenes' origin; every other page none; and a service worker is refused."""
        self.start()
        policy = self.call("GET", "/clients/shell/?scene=one")[1]["Content-Security-Policy"]
        self.assertIn(f"frame-src http://localhost:{self.scenes}/s/;", policy)
        for part in ("default-src 'none'", "script-src 'self';", "style-src 'self';", "worker-src 'none'", "form-action 'none'", "frame-ancestors 'none'"):
            self.assertIn(part, policy)
        self.assertNotIn("unsafe", policy)
        self.assertIn("webrtc 'block'", serve.SCENE_CSP)         # (for browsers that come to know it)
        for path in ("/", "/clients/shell/src/shell.js"):
            self.assertEqual(self.call("GET", path)[1]["Content-Security-Policy"], serve.STRICT)
        for port in (self.port, self.scenes):
            for path in ("/src/app.js", "/docs/scene/main.js"):
                self.assertEqual(self.call("GET", path, port=port, Service_Worker="script")[0], 403)

    def test_no_policy_and_unchanged_files_by_default(self):
        self.start()
        _, headers, body = self.call("GET", "/docs/scene/", port=self.scenes)
        self.assertNotIn("Content-Security-Policy", headers)
        self.assertEqual(body.decode(), PAGE)
        self.assertEqual(self.call("GET", "/docs/scene/main.js", port=self.scenes)[2].decode(), CODE)

    def test_local_three_policy_and_rewrite(self):
        self.start(three=self.three, csp=serve.SCENE_CSP)
        _, headers, body = self.call("GET", "/docs/scene/", port=self.scenes)
        # (its own address is written out: in a frame without an origin WebKit takes none for 'self' when a file is fetched)
        self.assertEqual(headers["Content-Security-Policy"], serve.SCENE_CSP.replace("connect-src 'self'", f"connect-src 'self' http://localhost:{self.scenes}/s/"))
        self.assertIn('"/s/vendor/three/build/three.module.js"', body.decode())
        self.start(three=self.three, csp=serve.SCENE_CSP, rewrite=True)
        page = self.call("GET", "/docs/scene/", port=self.scenes)[2].decode()
        self.assertNotIn("importmap", page)
        self.assertLess(page.index('<script src="/s/scene-storage.js">'), page.index("main.js"))       # before anything that reads it
        self.assertIn(b"localStorage", self.call("GET", "/scene-storage.js", port=self.scenes)[2])
        code = self.call("GET", "/docs/scene/main.js", port=self.scenes)[2].decode()
        self.assertIn("from '/s/vendor/three/build/three.module.js'", code)
        self.assertIn("from '/s/vendor/three/examples/jsm/loaders/L.js'", code)
        self.assertIn("import('./three.js'); // from 'three-ish'", code)

    def test_a_refusal_is_heard_whatever_was_not_read(self):
        """A connection that is closed over bytes nobody read is cut: on some systems the answer goes with it."""
        self.start()
        body = b"x" * 300_000                                   # (more than is read ahead with the headers)
        for port, line, status in ((self.scenes, "POST /s/docs/scene/ HTTP/1.1", b"413"), (self.port, "POST /play/v1/turns HTTP/1.1", b"403")):
            host = "localhost" if port == self.scenes else "127.0.0.1"
            origin = "http://elsewhere.test" if port == self.port else f"http://localhost:{port}"
            server, left, closed = self.there if port == self.scenes else self.here, [], threading.Event()

            def close(request, server=server, left=left, closed=closed, real=type(server).close_request):
                request.setblocking(False)
                try:
                    left.append(request.recv(1, socket.MSG_PEEK))
                except BlockingIOError:
                    left.append(b"")
                real(server, request)
                closed.set()

            server.close_request = close
            answer = self.raw(line, f"Host: {host}:{port}", f"Origin: {origin}", f"Content-Length: {len(body)}", port=port, body=body)
            self.assertEqual(answer.split()[1], status)
            self.assertTrue(closed.wait(30))                    # (the answer is here before the thread that gave it is done)
            self.assertEqual(left, [b""])

    def test_a_mark_at_the_beginning_and_two_import_maps(self):
        self.start(three=self.three, rewrite=True)
        (self.docs / "scene" / "marked.html").write_bytes(b"\xef\xbb\xbf" + PAGE.replace("</script>", "</script ><script type = 'importmap'>{}</SCRIPT><script data-type=importmap src='a.js'></script>", 1).encode())
        page = self.call("GET", "/docs/scene/marked.html", port=self.scenes)[2].decode()
        self.assertEqual((page.startswith("<!doctype html>"), page.count("importmap"), page.count("</script"), "main.js" in page), (True, 1, 3, True), page)
        (self.docs / "scene" / "marked.js").write_bytes(b"\xef\xbb\xbfimport 'three';")
        self.assertEqual(self.call("GET", "/docs/scene/marked.js", port=self.scenes)[2], b"import '/s/vendor/three/build/three.module.js';")
        (self.docs / "scene" / "odd.js").write_bytes(b"a;\n\xff")
        (self.docs / "scene" / "odd.html").write_bytes(PAGE.encode() + "\n廣場".encode("big5"))
        for options in ({"rewrite": True}, {}):                 # (a page is looked into for either: its import map goes, or leads to our three)
            self.start(three=self.three, **options)
            for name in ("odd.html", "odd.js") if options else ("odd.html",):
                with self.subTest(name, **options):
                    status, _, body = self.call("GET", f"/docs/scene/{name}", port=self.scenes)
                    self.assertEqual((status, body.startswith(f"{name}: line 2: not utf-8 ".encode())), (500, True), body)

    def test_of_a_file_that_changes_only_the_last_is_kept(self):
        """The site runs as long as somebody works on a scene, and each time it is saved it is another file."""
        self.start(three=self.three, rewrite=True)
        site, file = self.there.RequestHandlerClass.site, self.docs / "scene" / "more.js"
        for n in range(40):
            new = file.with_name("new")                         # (another file in its place, whatever the clock of the disk tells apart)
            new.write_text(f"import 'three'; const a = {'9' * n};\n")
            new.replace(file)
            for packed in ({}, {"Accept_Encoding": "gzip"}):
                self.assertEqual(self.call("GET", "/docs/scene/more.js", port=self.scenes, **packed)[0], 200)
            self.assertIn(f"const a = {'9' * n};", self.call("GET", "/docs/scene/more.js", port=self.scenes)[2].decode())
        self.assertEqual(sorted((path.name, packed) for path, packed in site.loaded), [("more.js", False), ("more.js", True)])
        self.assertFalse(hasattr(serve.rewrite_imports, "cache_info") or hasattr(sys.modules["read_js"].program, "cache_info"))

    def test_a_program_with_the_line_ends_of_windows(self):
        self.start(three=self.three, rewrite=True)
        code = "const a = 'x\\\r\ny';\r\nconst from = 1, b = from\r\n\"three\".length;\r\nimport 'three/addons/loaders/G.js?v=2';\r\n"
        (self.docs / "scene" / "more.js").write_bytes(code.encode())
        status, _, body = self.call("GET", "/docs/scene/more.js", port=self.scenes)
        self.assertEqual((status, body.decode()), (200, code.replace("three/addons", "/s/vendor/three/examples/jsm")))

    def test_the_rewrite_changes_imports_and_no_other_string(self):
        self.start(three=self.three, rewrite=True)
        other = "const a = \"loaded from 'three'\", b = `import 'three'`; // from 'three'\r\nconst c = 'import(\\'three/addons/a.js\\')', d = 'three', e = import('three' + d);\n"
        write = lambda text: (self.docs / "scene" / "more.js").write_bytes(text.encode())  # noqa: E731
        write(other + "import(`three`);\n")
        self.assertEqual(self.call("GET", "/docs/scene/more.js", port=self.scenes)[2].decode(), other + "import('/s/vendor/three/build/three.module.js');\n")
        (self.docs / "scene" / "odd.js").write_text("import 'three';\nconst a = 'b\n")
        status, _, body = self.call("GET", "/docs/scene/odd.js", port=self.scenes)       # as it would be refused for a deployment, and where
        self.assertEqual((status, body.startswith(b"odd.js: line 2: ")), (500, True), body)

    def test_only_its_own_name_and_its_own_pages(self):
        self.start()
        host = f"Host: 127.0.0.1:{self.port}"
        get = lambda path, *lines: int(self.raw(f"GET {path} HTTP/1.1", *lines, "Connection: close").split()[1])  # noqa: E731
        for path in ("/", "/clients/shell/", "/clients/bridge3d/src/bridge.js", "/__sign_in"):
            self.assertEqual(get(path, host), 200, path)
            self.assertEqual(get(path, f"Host: localhost:{self.port}"), 200, path)
        self.assertEqual(get("/play/v1/session", host), 401)
        for path in ("/", "/clients/shell/", "/__sign_in", "/play/v1/session", "/play/v1/auth/login"):
            for bad in ([f"Host: rebound.test:{self.port}"], ["Host: 127.0.0.1"], [f"Host: 127.0.0.1:{self.port + 1}"], [], [host, host],
                        [host, "Host: rebound.test"]):
                self.assertIn(get(path, *bad), (400, 421), f"{path} {bad}")
        for origin in (f"http://localhost:{self.scenes}", f"http://rebound.test:{self.port}", f"https://127.0.0.1:{self.port}", "http://127.0.0.1", "null"):
            self.assertEqual(get("/play/v1/session", host, f"Origin: {origin}"), 403, origin)
        self.assertEqual(get("/play/v1/session", host, f"Origin: {self.origin}", "Origin: http://elsewhere.test"), 403)
        self.assertEqual(get("/play/v1/session", host, f"Origin: {self.origin}"), 401)

    def test_a_sign_in_that_comes_back_from_another_site_reaches_the_play_server(self):
        self.fake.RequestHandlerClass = type("Real", (self.fake.RequestHandlerClass,), {"origin_ok": lambda self: True})   # as seed-server
        self.start()
        for path in ("/play/v1/auth/login", "/play/v1/auth/callback?code=user-a&state=x"):
            out = self.raw(f"GET {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", "Origin: null", "Connection: close")
            self.assertEqual(out.split()[1], b"302", path)

    def test_the_fake_answers_to_the_site_only(self):
        self.start()
        port = self.fake.server_address[1]
        for host, status in ((f"rebound.test:{port}", b"421"), (f"127.0.0.1:{port}", b"421"), (f"127.0.0.1:{self.port}", b"401")):
            self.assertEqual(self.raw("GET /play/v1/session HTTP/1.1", f"Host: {host}", port=port).split()[1], status, host)

    def test_a_body_is_judged_before_it_is_read(self):
        """No byte of these bodies is sent: an answer means that none was waited for."""
        self.start()
        head = ("POST /play/v1/turns HTTP/1.1", f"Host: 127.0.0.1:{self.port}", f"Origin: {self.origin}", "Content-Type: application/json")
        for lines, status in (((f"Content-Length: {serve.MAX_BODY + 1}",), b"413"), (("Content-Length: 99999999999999999999",), b"400"),
                              (("Content-Length: 5", "Content-Length: 5"), b"400"), (("Content-Length: 5", "Content-Length: 6"), b"400"),
                              (("Content-Length: +5",), b"400"), (("Content-Length: -1",), b"400"), (("Content-Length: x",), b"400"),
                              (("Transfer-Encoding: chunked",), b"400"), (("Content-Length: 5", "Transfer-Encoding: chunked"), b"400")):
            self.assertEqual(self.raw(*head, *lines).split()[1], status, lines)

    def test_a_client_that_never_sends_its_body_is_let_go(self):
        self.start()
        self.assertLessEqual(serve.Handler.timeout, 30)
        original, serve.Handler.timeout = serve.Handler.timeout, 0.2
        self.addCleanup(setattr, serve.Handler, "timeout", original)
        self.assertEqual(self.raw("POST /play/v1/turns HTTP/1.1", f"Host: 127.0.0.1:{self.port}", f"Origin: {self.origin}",
                                  "Content-Length: 50", body=b"{"), b"")

    def sign_in(self):
        _, headers, _ = self.call("GET", "/play/v1/auth/login")
        cookie = headers["Set-Cookie"].split(";")[0]
        state = headers["Location"].split("state=")[1]
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.request("GET", f"/play/v1/auth/callback?code=user-a&state={state}", headers={"Cookie": cookie})
        r = c.getresponse()
        r.read()
        cookies = [v for k, v in r.getheaders() if k == "Set-Cookie"]        # (the sign-in's own runs out by itself)
        self.assertEqual(len(cookies), 1, cookies)
        cookie = cookies[0].split(";")[0]
        csrf = json.loads(self.call("GET", "/play/v1/session", Cookie=cookie)[2])["session"]["csrf"]
        return {"Cookie": cookie, "Origin": self.origin, "X_Seed_CSRF": csrf}

    def test_every_cookie_of_an_answer_passes_the_proxy(self):
        self.start()
        plain = self.fake.RequestHandlerClass.redirect
        self.fake.RequestHandlerClass.redirect = lambda h, location, cookies=(): plain(h, location, [*cookies, "second=2; Path=/"])
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(c.close)
        c.request("GET", "/play/v1/auth/login")
        r = c.getresponse()
        r.read()
        cookies = [v for k, v in r.getheaders() if k == "Set-Cookie"]
        self.assertEqual((len(cookies), cookies[-1]), (2, "second=2; Path=/"))

    def test_a_turn_through_the_proxy(self):
        self.start()
        who = self.sign_in()
        self.assertEqual(self.call("POST", "/play/v1/character", {"name": "旅人"}, **who)[0], 201)
        other = dict(who, Origin="http://elsewhere.test")
        self.assertEqual(self.call("POST", "/play/v1/turns", {"client_turn_id": "a", "action": "x"}, **other)[0], 403)
        go = threading.Event()                                  # the turn does not end before this
        self.addCleanup(go.set)
        self.fake.world.nap = self.fake.world.think = lambda *_: go.wait(30)       # (every wait of the fake: its queue, its model, its pieces)
        turn_body = {"client_turn_id": "a", "action": "我對守門人說：「早」"}
        status, _, body = self.call("POST", "/play/v1/turns", turn_body, **who)
        self.assertEqual(status, 202)
        turn = json.loads(body)["turn"]["id"]
        self.assertEqual(self.call("POST", "/play/v1/turns", turn_body, **who)[0], 200)      # sent again: the same turn
        c = http.client.HTTPConnection("127.0.0.1", self.port, timeout=5)
        self.addCleanup(c.close)
        c.request("GET", f"/play/v1/turns/{turn}/events", headers={"Accept": "text/event-stream", "Cookie": who["Cookie"]})
        r = c.getresponse()
        self.assertEqual((r.status, r.headers["Content-Type"]), (200, "text/event-stream; charset=utf-8"))
        first = b""
        while b"event: started" not in first:                   # read while the turn is still held: nothing is kept back
            piece = r.read1(65536)
            self.assertTrue(piece, first)
            first += piece
        self.assertFalse(go.is_set())
        self.assertEqual(json.loads(self.call("GET", f"/play/v1/turns/{turn}", **who)[2])["turn"]["status"], "running")
        go.set()
        text = (first + r.read()).decode()
        pieces = [json.loads(m)["text"] for m in re.findall(r"event: narration\nid: \d+\ndata: (.*)\n", text)]
        committed = json.loads(re.search(r"event: committed\nid: \d+\ndata: (.*)\n", text).group(1))
        full = committed["narration"]
        self.assertGreater(len(pieces), 3)
        self.assertEqual("".join(pieces), full)
        self.assertIn("\n\n守門人：「我聽見了。", full)
        kinds = [(p["kind"], p.get("name")) for p in committed["passages"]]
        self.assertEqual(kinds, [("narration", None), ("line", "守門人"), ("line", "守門人")])
        said = [p["text"] if p["kind"] == "narration" else f"{p['name']}：「{p['text']}」" for p in committed["passages"]]
        self.assertEqual("\n\n".join(said), full.split("\n\n你可以：")[0])
        self.assertEqual(json.loads(self.call("GET", "/play/v1/npcs", **who)[2]), {"zone": "z-1", "npcs": [{"name": "守門人"}]})
        self.assertEqual(json.loads(self.call("GET", "/play/v1/me", **who)[2])["me"]["location"]["zone"], "z-1")

    def test_no_play_server_is_a_plain_502(self):
        with socket.socket() as s:
            s.bind(("127.0.0.1", 0))
            port = s.getsockname()[1]
        self.start(play=("127.0.0.1", port))
        status, headers, _ = self.call("GET", "/play/v1/session")
        self.assertEqual((status, headers["Content-Type"]), (502, "text/plain; charset=utf-8"))


if __name__ == "__main__":
    unittest.main()
