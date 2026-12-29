#!/usr/bin/env python3
"""deploy_files.py on a small site: only what is listed, ready for a static host, and checked where it is."""

import contextlib
import http.server
from email.message import Message
import io
import json
import os
import re
import subprocess
import sys
import tempfile
import threading
import unittest
import urllib.request
from functools import partial
from html import escape as html_escape
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parent))
import deploy_files as d  # noqa: E402
from serve import STRICT  # noqa: E402

PAGE = ('<!DOCTYPE html>\n<html><head>\n<meta charset="utf-8">\n<link rel="stylesheet" href="a.css">\n'
        '<script type="importmap">{"imports":{"three":"https://cdn.example/three.js"}}</script>\n'
        '<meta name="robots" content="index, follow" />\n<script type="module" src="main.js"></script></head><body></body></html>\n')

V1, V2 = "0123456789abcdef", "fedcba9876543210"


class DeployFiles(unittest.TestCase):
    def setUp(self):
        # The checks talk to a local server: a proxy named in the environment must not answer for it.
        self.addCleanup(setattr, urllib.request, "getproxies", urllib.request.getproxies)
        urllib.request.getproxies = lambda: {}
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.dir = Path(temp.name).resolve()
        for path, text in {"docs/one/index.html": PAGE, "docs/one/main.js": "import * as T from 'three';\nimport { G } from 'three/addons/loaders/G.js';\n",
                           "docs/one/a.css": "a{}", "docs/one/tour.js": "// a tool", "three/build/three.module.js": "export {};",
                           "three/examples/jsm/loaders/G.js": "import { X } from 'three';"}.items():
            file = self.dir / path
            file.parent.mkdir(parents=True, exist_ok=True)
            file.write_text(text, encoding="utf-8")
        self.list = self.dir / "files.txt"
        self.list.write_text("# one\ndocs/one/index.html\ndocs/one/main.js\ndocs/one/a.css  # its style\n"
                             "vendor/three/build/three.module.js\nvendor/three/examples/jsm/loaders/G.js\n", encoding="utf-8")

    def run_it(self, *args):
        out, err = io.StringIO(), io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = d.main([str(a) for a in args])
        return code, out.getvalue(), err.getvalue()

    def pack(self, out="out"):
        code, said, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / out)
        self.assertEqual(code, 0, err)
        manifest = Path(said.splitlines()[-1])
        return self.dir / out / manifest.name.removesuffix(".manifest.json"), manifest

    def test_request_paths_include_literal_sums_template_tails_and_module_resolution(self):
        files = {"docs/one/index.html", "docs/one/main.js", "docs/one/local.json"}
        for code in ("fetch(`${'a'}${[]}/../../../other/secret.json`)", "fetch('' + '../../../other/secret.json')",
                     "fetch('.' + './../../../other/secret.js')", "fetch(import.meta.resolve('./../../../other/secret.js'))",
                     "import.meta.resolve('/other/secret')"):
            with self.subTest(code=code):
                self.assertTrue(d.strangers("docs/one/main.js", code.encode(), files, set()))
        for code in ("fetch('images' + '/one.jpg')", "fetch(import.meta.resolve('./local.json'))", "fetch(`${base}/local.json`)",
                     "Promise.resolve('/label')", "fetch('' + './local.json')"):
            with self.subTest(code=code):
                self.assertEqual(d.strangers("docs/one/main.js", code.encode(), files, set()), [])

    def test_a_request_checks_the_tail_of_an_uncertain_template(self):
        for prefix in ("[]", "'' || ''", "null ?? ''", "false ? 'x' : ''", "([])", "f()"):
            for tail in ("../../../other/secret.json", "/other-scene/secret", "https://other.example/x"):
                with self.subTest(prefix=prefix, tail=tail):
                    body = ("fetch(`${" + prefix + "}" + tail + "`)").encode()
                    self.assertTrue(d.troubles("main.js", body) or d.strangers("main.js", body, {"index.html"}, set()))

    def test_a_request_checks_the_base_of_a_url(self):
        for ask in ("fetch", "new Request", "navigator.sendBeacon", "importScripts", "(fetch)", "(0, fetch)"):
            for base in ("'/other-scene/'", "'/other-scene/secret'", "'a/../../../../../other/'", "'https://other.example/'", "choose()"):
                with self.subTest(ask=ask, base=base):
                    body = f"{ask}(new URL('x', {base}))".encode()
                    self.assertTrue(d.troubles("main.js", body) or d.strangers("main.js", body, {"index.html"}, set()))
        self.assertTrue(d.code_troubles("importScripts('a', new URL('b', base))"))
        self.assertTrue(d.code_troubles("importScripts('a', 'https://other.example/b')"))
        for call in ("(fetch)", "(0, fetch)", "((window.fetch))"):
            self.assertTrue(d.code_troubles(f"{call}('https://other.example/')"), call)

    def test_url_in_a_request_keeps_the_request_context(self):
        url = 'new URL("https://example.org/x")'
        for call in ("fetch", "new Request", "navigator.sendBeacon", "importScripts", "fetch?."):
            with self.subTest(call):
                self.assertTrue(d.code_troubles(f"{call}({url})"))
        self.assertTrue(d.code_troubles(f"fetch(new Request({url}))"))
        self.assertTrue(d.code_troubles("fetch(`${" + url + "}`)"))
        self.assertEqual(d.code_troubles(f"const link = {url}; fetch(path, {url})"), [])
        path = "docs/one/main.js"
        files = {path, "index.html"}
        for base in ("location.href", "String(import.meta.url)"):
            with self.subTest(base):
                self.assertTrue(d.strangers(path, f'fetch(new URL("../data.json", {base}))'.encode(), files, set()))
        self.assertEqual(d.strangers(path, b'fetch(new URL("../data.json", import.meta.url))', files, set()), [])

    def test_a_scene_is_its_listed_files_ready_for_a_static_host(self):
        made, manifest = self.pack()
        listed = json.loads(manifest.read_text(encoding="utf-8"))["files"]
        self.assertEqual({p.relative_to(made).as_posix() for p in made.rglob("*") if p.is_file()}, set(listed))
        self.assertEqual((made / "scene-storage.js").read_bytes(), d.STORAGE.read_bytes())
        self.assertFalse((made / "docs/one/tour.js").exists())
        page = (made / "docs/one/index.html").read_text(encoding="utf-8")
        self.assertNotIn("importmap", page)
        self.assertNotIn("index, follow", page)
        self.assertIn('content="noindex"', page)
        self.assertIn(d.SCENE_CSP, page)
        self.assertLess(page.index("Content-Security-Policy"), page.index('<script src="../../scene-storage.js">'))
        self.assertLess(page.index("scene-storage.js"), page.index("<link"))
        self.assertEqual((made / "docs/one/main.js").read_text(encoding="utf-8"),
                         "import * as T from '../../vendor/three/build/three.module.js';\nimport { G } from '../../vendor/three/examples/jsm/loaders/G.js';\n")
        self.assertEqual((made / "vendor/three/examples/jsm/loaders/G.js").read_text(encoding="utf-8"),
                         "import { X } from '../../../build/three.module.js';")

    def test_the_policy_is_the_first_thing_of_a_page_whatever_is_in_it(self):
        page = self.dir / "docs/one/index.html"
        for body in ("<!-- <head><meta charset=\"utf-8\"> -->\n<html><head><meta charset='utf-8'><title>x</title></head>", "<header>x</header><meta charset=utf-8>",
                     "<script src=\"main.js\"></script><head><meta charset=\"utf-8\">", "<html lang=zh><head>\n<link rel=stylesheet href=a.css><meta charset=\"utf-8\">"):
            page.write_text("\n<!DOCTYPE HTML>\n" + body, encoding="utf-8")
            made, _ = self.pack(f"p{len(list(self.dir.iterdir()))}")
            text = (made / "docs/one/index.html").read_text(encoding="utf-8")
            self.assertTrue(text.startswith('\n<!DOCTYPE HTML>\n<meta http-equiv="Content-Security-Policy"'), text[:80])
            self.assertLess(text.encode().index(b"charset"), 1024 if "main.js" not in body else 9999)       # a browser looks no further for it
        for bad in ("<html><head></head></html>", "<!-- <!DOCTYPE html> --><html>", "<script src='main.js'></script><!DOCTYPE html>", "<!DOCTYPE svg><svg></svg>"):
            page.write_text(bad, encoding="utf-8")
            code, _, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / "bad")
            self.assertEqual((code, "begin with <!DOCTYPE html>" in err), (2, True), bad)

    def test_a_file_that_opens_as_a_page_of_its_own_is_refused(self):
        for name in ("x.svg", "x.htm", "x.XHTML", "x.HTML", "x.Html", "x.JS", "x.xml", "x.pdf", "x", "x.html.bak"):
            (self.dir / "docs/one" / name).write_text("<svg xmlns='http://www.w3.org/2000/svg'><script>1</script></svg>", encoding="utf-8")
            text = self.list.read_text(encoding="utf-8")
            self.list.write_text(text + f"docs/one/{name}\n", encoding="utf-8")
            code, _, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / "bad")
            self.assertEqual(code, 2, name)
            self.assertIn(f"docs/one/{name}: a file of this kind", err)
            self.list.write_text(text, encoding="utf-8")

    def test_what_is_different_in_the_shell_is_said_and_stops_nothing(self):
        code = self.dir / "docs/one/main.js"
        code.write_text("const db = globalThis.indexedDB;\n// document.cookie\nnavigator.locks.request('a', () => {});\nglobalThis.navigator?.locks?.request;\nawait caches?.open('c'); document.cookie = 'a';\nindexedDB?.open('x'); const caches2 = 1;\n", encoding="utf-8")
        status, _, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / "said")
        self.assertEqual(status, 0)
        for line, what in ((1, "IndexedDB"), (3, "locks"), (4, "locks"), (5, "Cache"), (5, "cookie"), (6, "IndexedDB")):
            self.assertRegex(err, rf"note: docs/one/main\.js:{line}: .*{what}")
        self.assertEqual(err.count("note:"), 6)

    def test_the_version_is_of_the_contents(self):
        first, _ = self.pack()
        self.assertEqual(self.pack("again")[0].name, first.name)
        (self.dir / "docs/one/a.css").write_text("a{color:red}", encoding="utf-8")
        self.assertNotEqual(self.pack()[0].name, first.name)
        code, _, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / "out")
        self.assertEqual(code, 2)                               # nothing is written over
        self.assertIn("already", err)

    def test_a_list_names_files_below_the_two_roots_and_nothing_else(self):
        (self.dir / "secret").write_text("x", encoding="utf-8")
        for bad in ("docs/../secret", "secret", "docs/one/none.js", "docs/.git/config", "/docs/one/a.css", "docs/one", "", "docs/one/a.css\ndocs/one/a.css"):
            self.list.write_text(bad, encoding="utf-8")
            code, _, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / "bad")
            self.assertEqual(code, 2, bad)
            self.assertTrue(err, bad)
            self.assertFalse((self.dir / "bad").exists(), bad)

    def test_check_finds_what_is_changed_missing_or_too_many(self):
        made, manifest = self.pack()
        self.assertEqual(self.run_it("check", manifest, made)[:2], (0, "as listed\n"))
        headers = {"Access-Control-Allow-Origin": "*"}
        asked = []
        url = self.serve(made, lambda path: headers, asked)
        self.assertEqual(self.run_it("check", manifest, url)[:2], (0, "as listed\n"))
        self.assertEqual(set(asked), {"null"})                  # as the frame asks: a store may answer with CORS only then
        for sent in ({}, {"Access-Control-Allow-Origin": "https://play.example"}):
            headers = sent
            code, said, _ = self.run_it("check", manifest, url)     # the frame could load nothing of it
            self.assertEqual((code, said.count("no Access-Control-Allow-Origin: *")), (1, 6))
        headers = {"Access-Control-Allow-Origin": "*"}
        (made / "docs/one/main.js").write_text("import 'https://elsewhere.example/x.js'", encoding="utf-8")
        (made / "docs/one/a.css").unlink()
        (made / "docs/one/more.js").write_text("", encoding="utf-8")
        code, said, _ = self.run_it("check", manifest, made)
        self.assertEqual((code, said), (1, "missing    docs/one/a.css\ndifferent  docs/one/main.js\nnot listed docs/one/more.js\n"))
        self.assertEqual(self.run_it("check", manifest, url)[:2], (1, "missing    docs/one/a.css\ndifferent  docs/one/main.js\n"))

    def serve(self, directory, headers, asked=None, instead=lambda path: {}):
        class Quiet(http.server.SimpleHTTPRequestHandler):
            def log_message(self, *a):
                pass

            def do_GET(self):
                other = instead(self.path)
                if "status" in other or "body" in other:
                    self.send_response(other.get("status", 200))
                    self.send_header("Content-Length", str(len(other.get("body", b""))))
                    self.end_headers()
                    self.wfile.write(other.get("body", b""))
                    return
                super().do_GET()

            def end_headers(self):
                if asked is not None:
                    asked.append(self.headers.get("Origin"))
                sent = headers(self.path)
                for key, value in (sent.items() if isinstance(sent, dict) else sent):
                    self.send_header(key, value)
                super().end_headers()

        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), partial(Quiet, directory=str(directory)))
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return f"http://127.0.0.1:{server.server_address[1]}"

    def test_a_page_names_every_module_it_will_ask_for(self):
        one = self.dir / "docs/one"
        (one / "main.js").write_text("import './a.js?v=2';\nimport { b } from '../two/b.js';\nimport * as T from 'three';\n// import './no.js'\n/*\nimport './no.js';\n*/\nconst late = () => import('./late.js');\n", encoding="utf-8")
        (one / "a.js").write_text("export * from './deep.js';\n", encoding="utf-8")
        (one / "index.html").write_text(PAGE.replace("main.js", "main.js#x"), encoding="utf-8")
        for name in ("deep.js", "late.js", "no.js"):
            (one / name).write_text("export const x = 1;\n", encoding="utf-8")
        (self.dir / "docs/two").mkdir(exist_ok=True)
        (self.dir / "docs/two/b.js").write_text("import './../one/deep.js';\nexport const b = 1;\n", encoding="utf-8")
        files = d.scene_files(self.dir / "docs", self.dir / "three", ["docs/one/index.html", "docs/one/main.js", "docs/one/a.css", "docs/one/a.js", "docs/one/deep.js", "docs/one/late.js", "docs/one/no.js", "docs/two/b.js", "vendor/three/build/three.module.js"])
        page = files["docs/one/index.html"].decode()
        named = re.findall(r'<link rel="modulepreload" href="([^"]+)">', page)
        self.assertEqual(named, ["./main.js#x", "./a.js?v=2", "../two/b.js", "../../vendor/three/build/three.module.js", "./deep.js"])
        self.assertLess(page.index("modulepreload"), page.lower().index("</head"))
        self.assertLess(page.index("Content-Security-Policy"), page.index("modulepreload"))

    def test_what_would_not_work_in_the_shell_is_refused_with_its_file_and_line(self):
        page, code, style = (self.dir / "docs/one" / name for name in ("index.html", "main.js", "a.css"))
        good = {f: f.read_text(encoding="utf-8") for f in (page, code, style)}
        cases = [
            (page, "<body>", "<body>\n<script type=\"module\">start();</script>", "docs/one/index.html:8: an inline script"),
            (page, "<body>", "<body><script>\nstart()</script>", "index.html:7: an inline script"),
            (page, "<body>", "<body>\n\n<button class=a onclick='go(1 > 0)'>x</button>", "index.html:9: onclick="),
            (page, "<body>", '<body><a href="JavaScript:go()">x</a>', 'href="javascript:'),
            (page, "<body>", '<body><script src="https://cdn.example/x.js"></script>', "<script> loads from another site"),
            (page, "<body>", '<body><img src=//cdn.example/x.png>', "<img> loads from another site"),
            (page, "<head>", '<head>\n<meta charset="utf-8"><link href="https://fonts.example/x.css" rel="stylesheet">', "index.html:3: <link> loads from another site"),
            (page, "<body>", '<body><iframe src="x.html"></iframe>', "<iframe>"),
            (code, "import *", "const w = new Worker('w.js');\nimport *", "main.js:1: a worker"),
            (code, "import *", "\nnavigator.serviceWorker.register('s.js');\nimport *", "main.js:2: a service worker"),
            (code, "import *", "import x from 'https://cdn.example/x.js';\nimport *", "main.js:1: a module of another site"),
            (code, "import *", "const r = fetch(`https://api.example/x`);\nimport *", "main.js:1: a file of another site"),
            (code, "import *", "import {\n  gsap,\n} from 'gsap';\nimport *", "main.js:3: the bare import 'gsap'"),
            (code, "import *", "const m = import('three-mesh-bvh');\nimport *", "the bare import 'three-mesh-bvh'"),
            (page, "<head>", '<head>\n<link rel="preconnect" href="https://elsewhere.example">', "index.html:3: <link rel="),
            (page, "<head>", '<head><link rel="DNS-Prefetch" href="//elsewhere.example">', "<link rel="),
            (page, "<head>", '<head><link rel="prefetch" href="https://elsewhere.example/x">', "<link> loads from another site"),
            (page, "<head>", '<head><link rel="prerender" href="https://elsewhere.example/x">', "<link> loads from another site"),
            (code, "import *", "\nconst P = window.RTCPeerConnection ?? webkitRTCPeerConnection;\nimport *", "main.js:2: a WebRTC"),
            (style, "a{}", "a{}\n@font-face{src:url(https://fonts.example/x.woff2)}", "a.css:2: a style loads from another site"),
        ]
        for file, old, new, why in cases:
            for f, text in good.items():
                f.write_text(text, encoding="utf-8")
            file.write_text(good[file].replace(old, new, 1), encoding="utf-8")
            out = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / "no")
            self.assertEqual(out[0], 2, new)
            self.assertIn(why, out[2])
            self.assertFalse((self.dir / "no").exists())
        for f, text in good.items():
            f.write_text(text, encoding="utf-8")
        page.write_text(good[page].replace("<body>", '<body><!-- <button onclick="x()"> --><script type="application/ld+json">{"a": "<img src=https://x.example/>"}</script>'
                                           '<a href="https://elsewhere.example/">x</a><a data-on="click">y</a>'), encoding="utf-8")
        code.write_text("// new Worker('x'); import a from 'b'\n/* fetch('https://x.example') */\nconst t = 'from the north'; import './more.js?v=2';\n" + good[code], encoding="utf-8")
        (self.dir / "docs/one/more.js").write_text("export {};", encoding="utf-8")
        self.list.write_text(self.list.read_text(encoding="utf-8") + "docs/one/more.js\n", encoding="utf-8")
        self.pack("fine")

    def test_what_a_program_asks_for_is_listed_or_left_out_on_purpose(self):
        code, listed = self.dir / "docs/one/main.js", self.list.read_text(encoding="utf-8")
        good = code.read_text(encoding="utf-8")
        asks = "if (location.search) import('./tour.js').then((m) => m.go());\n// import('./tour.js')\n"
        run = lambda out: self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", self.dir / out)
        code.write_text(good + asks, encoding="utf-8")
        said = run("no")
        self.assertEqual((said[0], "main.js:3: imports ./tour.js, which is not in the list" in said[2]), (2, True), said)
        self.list.write_text(listed + "- docs/one/tour.js  # a tool\n", encoding="utf-8")
        made, manifest = self.pack("left")
        text = (made / "docs/one/main.js").read_text(encoding="utf-8")
        self.assertIn("if (location.search) Promise.reject(new Error('left out of this package')).then((m) => m.go());", text)
        self.assertNotIn("docs/one/tour.js", json.loads(manifest.read_text(encoding="utf-8"))["files"])
        code.write_text(good + "import { go } from './tour.js';\n", encoding="utf-8")       # that one the program does not start without
        self.assertEqual(run("no")[0], 2)

    def test_page_checks_read_what_a_browser_reads(self):
        bad = [
            ('<a href="&#106;avascript:alert(1)">x</a>', "javascript:"),
            ('<a href="&#x6A;avascript:alert(1)">x</a>', "javascript:"),
            ('<a href="&#x09;javascript:alert(1)">x</a>', "javascript:"),
            ('<img src="&#104;ttps://cdn.example/x.png">', "<img> loads from another site"),
            ('<IMG SRC="&#X48;TTPS://CDN.EXAMPLE/x.png">', "<img> loads from another site"),
            ('<img srcset="small.png 1x, https://cdn.example/big.png 2x">', "<img> loads from another site"),
            ('<source srcset="//cdn.example/x.webp 2x">', "<source> loads from another site"),
            ('<video poster="https://cdn.example/p.jpg"></video>', "<video> loads from another site"),
            ('<link rel="preload" as="image" imagesrcset="https://cdn.example/a.png 1x">', "<link> loads from another site"),
            ('<a ping="https://tracker.example/p">x</a>', "<a> loads from another site"),
            ('<button formaction="https://elsewhere.example/submit">go</button>', "<button> loads from another site"),
            ('<button formaction="javascript:go()">go</button>', "javascript:"),
            ('<meta http-equiv="Refresh" content="0;url=https://elsewhere.example/">', "meta refresh"),
            ('<meta http-equiv="refresh" content="0;url=/local">', "meta refresh"),
            ('<base href="https://elsewhere.example/">', "<base>"),
            ('<svg><image href="https://cdn.example/a.png"></image></svg>', "<image> loads from another site"),
            ('<svg><use xlink:href="https://cdn.example/s.svg#icon"></use></svg>', "<use> loads from another site"),
            ('<svg><a xlink:href="javascript:alert(1)">x</a></svg>', "<a> in <svg>"),
            ('<iframe srcdoc="&lt;script&gt;alert(1)&lt;/script&gt;"></iframe>', "<iframe>"),
            ('<style>@import "https://fonts.example/x.css";</style>', "a style loads from another site"),
            ('<style>@import"https://fonts.example/x.css";</style>', "a style loads from another site"),
            ("<style>@import/**/'https://fonts.example/x.css';</style>", "a style loads from another site"),
            ('<style>@import url(https://fonts.example/x.css);</style>', "a style loads from another site"),
            ('<style>\n.a { background: url("https://cdn.example/x.png") }</style>', "a style loads from another site"),
            (r'<style>.a{background:url("\68 ttps://cdn.example/x.png")}</style>', "a style loads from another site"),
            (r'<style>.a{background:url(\68 ttps://cdn.example/x.png)}</style>', "in strings only"),
            (r'<style>.a{background:url("https\3a \2f \2f cdn.example/x.png")}</style>', "a style loads from another site"),
            (r'<style>@\69 mport "https://fonts.example/x.css";</style>', "in strings only"),
            ('<img src="https://cdn.example/x.png" src="ok.png">', "<img> loads from another site"),
            ('<a href="https://ok.example/" href="javascript:alert(1)">x</a>', "javascript:"),
            ('<link rel="stylesheet" href="&#47;&#47;cdn.example/x.css">', "<link> loads from another site"),
        ]
        for html, why in bad:
            troubles = d.page_troubles(f"<!DOCTYPE html>\n<body>{html}")
            self.assertTrue(any(why in text for _, text in troubles), f"{html}: {troubles}")
        troubles = d.page_troubles('<!DOCTYPE html>\n<body>\n<style>\n.a{background:url(https://cdn.example/x.png)}\n</style>')
        self.assertIn((4, "a style loads from another site"), troubles)
        good = [
            '<style>/* url(https://fonts.example/x.css) @import "https://x" */ .a{color:red}</style>',
            '<style>.a{background:url(data:image/png;base64,AAAA)}</style>',
            '<style>.a{background:url("local.png")}</style>',
            '<img srcset="data:image/png;base64,AAAA 1x, ok.png 2x">',
            '<img srcset="a.png 1x, b.png 2x" src="ok.png">',
            '<a href="https://elsewhere.example/" ping="/local/collect">x</a>',
            '<button formaction="/local">go</button>',
            '<svg><use href="#icon"></use><image xlink:href="local.png"/></svg>',
            '<link rel="icon" href="icon.png"><video src="a.mp4" poster="local.jpg"></video>',
            '<meta name="description" content="https://elsewhere.example/">',
            '<script type="application/ld+json">{"url":"https://elsewhere.example/"}</script>',
            # a value's syntax in a style and HTML in data are no markup, whatever came before
            *(before + text for before in ("", '<svg viewBox="0 0 1 1"><path d="M0 0"/></svg>', "<svg/>", "<svg><g><path d='M0 0'></path></g></svg>", "<SVG><title>a</title><desc>b</desc><linearGradient id='a'/></SVG>",
                                           "<title>a &lt; b</title>", "<select><optgroup label=a><option>a</option></optgroup><hr></select>", "<noscript><p>a <a href='https://x.example/'>b</a></p></noscript>", "<textarea>&lt;svg></textarea>", "<br/><p>a<p>b</div>")
              for text in ('<style>@property --a { syntax: "<color>"; inherits: false; initial-value: red }</style>', '<script type="application/json">{"a": "<b>x</b><br/>"}</script>',
                           '<script type="application/json">{"a": "<![CDATA[text]]>", "b": "\\u003c!--> --!>"}</script>', "<style>/*<![CDATA[*/ .a{color:red} /*]]>*/</style >")),
        ]
        for html in good:
            self.assertEqual(d.page_troubles(f"<!DOCTYPE html>\n<body>{html}"), [], html)
        for path in (Path(__file__).resolve().parents[3] / "clients" / "shell" / name for name in ("index.html", "signed-in.html")):
            self.assertEqual(d.page_troubles(path.read_text(encoding="utf-8")), [], str(path))
        self.assertEqual(d.page_troubles(PAGE), [])

    def test_a_string_of_a_style_opens_no_comment(self):
        """A comment begins outside strings and addresses, and what is behind one that does not is read."""
        away = 'background:url("https://evil.example/x.png")'
        for before in ('content:"/*";', "content:'/*';", 'content:"\\"/*";', "content:'\\'/*';", 'content:"/*\n;', "content:\\\"/**/;", 'content:\\";content:"/*";', "background:url(x/*);",
                       "background:URL( a/*b );", "background:\\75 rl(x/*);", 'background:url(a"/*);', 'content:"*/" /* " */;'):
            css = f".a{{{before}}}\n.b{{{away}}}"
            with self.subTest(before):
                found = d.troubles("docs/one/a.css", css.encode())
                if re.search(r"^[^\"']*\\|\n|a\"", before):      # (not as styles are written here: refused where it is)
                    self.assertRegex(found[0], r"^docs/one/a\.css:1: .* in strings only")
                else:
                    self.assertEqual(found, ["docs/one/a.css:2: a style loads from another site"])
                self.assertIn(found[0].split(": ", 1)[1], [why for _, why in d.page_troubles(f"<!DOCTYPE html><style>{css}</style>")])
                self.assertTrue(d.page_troubles(f'<!DOCTYPE html><p style="{html_escape(before + away)}">'))
        for fine in (f"/* {away} */", f'/* " */ .a{{color:red}} /* {away} */', f'.a{{content:"a"}} /* it\'s {away} */', f'.a{{content:"\\""}} /* {away} */'):
            with self.subTest(fine):
                self.assertEqual(d.troubles("docs/one/a.css", fine.encode()), [])

    def test_an_address_of_another_site_however_a_browser_spells_it(self):
        away = ["//evil.example/a", r"\\evil.example/a", r"/\evil.example/a", r"\/evil.example/a", r"https:\\evil.example/a", r"https:/\evil.example/a", "http:evil.example/a",
                "HTTPS:evil.example/a", "https:/evil.example/a", "ws:evil.example", "wss://evil.example", "ftp:evil.example/a", " \t/\n/evil.example/a", "\x01https:evil.example/a"]
        here = ["a.png", "./a.png", "../a.png", "/a.png", "data:image/png;base64,AA//", "#https://x", "?u=//x", "a//b.png", "https.png", "httpsx:a", "blob:x", ""]
        for url in away:
            with self.subTest(url):
                self.assertTrue(d.is_external(url))
                self.assertIn("loads from another site", str(d.page_troubles(f'<!DOCTYPE html><img src="{html_escape(url).replace(chr(1), "&#1;")}">')))
        for url in here:
            with self.subTest(url):
                self.assertFalse(d.is_external(url))
        self.assertIn("another site", str(d.troubles("a.css", rb'a{background:url("\\\\evil.example/a")}')))       # (two for one in a string)
        for code in ("import 'http:evil.example/x.js';", "import x from '/\\\\evil.example/x.js';", "fetch('https:evil.example/x');", "fetch('\\\\\\\\evil.example/x');",
                     "import 'https://evil.example/x.js';"):
            with self.subTest(code):
                self.assertIn("of another site", str(d.code_troubles(code)))
        for code in (r'fetch("\/\/evil.example\/x");', r'fetch("https:\/\/evil.example/x");', r'fetch("\\/evil.example/x");', r'import "\/\\evil.example/x.js";'):      # (as JSON's writers do)
            with self.subTest(code):
                self.assertIn("of another site", str(d.code_troubles(code)))
        self.assertEqual(d.code_troubles("import './a.js'; import x from '../b.js'; fetch('/c.json'); fetch('d//e.json');"), [])
        self.assertEqual(d.code_troubles(r"""fetch("\/assets\/data.json"); fetch('\/a.json'); import "\/b.js"; import x from '.\/c.js'; fetch("\\assets/d.json");"""), [])

    def packed(self, **files):
        """What `scene` says to docs/one with these files in it, and what it wrote."""
        for name, text in files.items():
            (self.dir / "docs/one" / name.replace("_", ".")).write_bytes(text.encode("utf-8"))
        out = self.dir / f"packed{len(list(self.dir.iterdir()))}"
        code, _, err = self.run_it("scene", "--docs", self.dir / "docs", "--three", self.dir / "three", "--files", self.list, "--out", out)
        return code, err, {p.relative_to(out).as_posix().partition("/")[2]: p.read_bytes() for p in out.rglob("*") if p.is_file()} if out.exists() else {}

    BEHIND = '<meta http-equiv="refresh" content="0;url=https://evil.example"><link rel="preconnect" href="https://evil.example">'

    def test_a_page_that_can_be_read_in_two_ways_is_refused(self):
        """Not one case after another: only what is written in the one plain way is taken."""
        behind = self.BEHIND
        own_end = [f"<svg><foreignObject><{tag}/></foreignObject></svg><style></{tag}>{behind}</style>" for tag in ("title", "textarea", "xmp", "noscript")]
        own_end += [f"<svg>{out}<title/></svg><style></title>{behind}</style>" for out in ("<br>", "<div>", "<p>", "<img>", "<span>", "</p>", "</br>", "<desc>", '<font color="red">', "<desc><br></desc>")]
        own_end += [f'<math><annotation-xml encoding="text/html"><title/></annotation-xml></math><style></title>{behind}</style>', f"<math><mi><title/></mi></math><style></title>{behind}</style>",
                    f"<title/><style></title>{behind}</style>", "<svg><title/></svg>", "<svg><title/>a</title></svg>", "<div/>", "<p>a<textarea/>"]
        script = [f"<script{more}><!--{gap}<{word}></script><style>--></script>{behind}</style>" for more in ("", ' type="application/json"', ' src="main.js"', ' type="module" src="main.js"')
                  for gap in ("", " x ", "\n") for word in ("script", "SCRIPT", "script ", "script/")]
        script += ['<script type="application/json">{"a": "<!-- b -->"}</script>', '<script type="application/json">{}</scripty></script>', "<script src='main.js'>", '<script src="main.js"></script x>',
                   "<script src='main.js'></\u017fcript><style></script><img src='a.png' onerror='a()'></style>"]
        inside = [f"<select><style></select>{behind}</style></select>", f"<noscript><style></noscript>{behind}</style></noscript>", f'<noscript><p title="</noscript>{html_escape(behind)}"></p></noscript>',
                  f"<noscript><!-- </noscript>{behind} --></noscript>", "<noscript><svg></noscript>", f"<template><style></template>{behind}</style></template>", f"<title><style></title>{behind}</style>",
                  f"<textarea><style></textarea>{behind}</style>", "<svg><g></svg>", "<svg><g></g>", "<svg></g></svg>", "<svg><style>a{}</style></svg>", "<svg><script></script></svg>", "<svg><desc><b>x</b></desc></svg>",
                  "<svg><set attributeName='href' to='javascript:x'/></svg>", f"<plaintext>{behind}", f"<xmp>{behind}</xmp>", f"<frameset>{behind}</frameset>"]
        tag = ["<a title='a'title='b'>x</a>", "<a/title='b'>x</a>", '<a ="b">x</a>', '<a title="b>x</a>', "<a title=a`b>x</a>", "<a title=\"<b>\">x</a>", "< a>", "a < b", "<3", "<", "</>", "</ a>", "<a title='a' title='b'>x</a>", '<link rel="pingback" href="a">', '<link href="a.css">', "<?php ?>", "<!ELEMENT a>", "<![CDATA[a]]>",
               "<!doctype html>", "<!-- a", "<!-->a-->", "<!--->a-->", "<!-- a --!> b -->", "<!-- a <!-- b -->", "<a\x0ctitle='b'>x</a>", "<b\x00>", "a\x1b(B", '<script src="main.js" charset="shift_jis"></script>', "<b>\rx</b>", '<meta charset="shift_jis">', '<meta http-equiv="Content-Type" content="text/html; charset=big5">']
        for html in (*own_end, *script, *inside, *tag):
            with self.subTest(html):
                found = d.page_troubles(f"<!DOCTYPE html>\n<body>\n{html}")
                self.assertTrue(found)
                self.assertGreaterEqual(min(line for line, _ in found), 3)
        self.assertEqual(self.packed(index_html=PAGE.replace("<body>", f"<body>\n{own_end[0]}"))[0], 2)

    def test_what_was_read_is_what_is_written_out(self):
        """Taking the import map and the robots line away must not put something together that nobody read."""
        for html in ('<me<meta name="robots" content="x">ta http-equiv="refresh" content="0;url=https://evil.example">', '<li<script type="importmap">{}</script>nk rel="preconnect" href="https://evil.example">',
                     '<!-<meta name="robots" content="x">- a -->', "<script type='importmap'>{}</script\u00a0>"):
            with self.subTest(html):
                code, err, made = self.packed(index_html=PAGE.replace("<body>", f"<body>\n{html}"))
                self.assertEqual((code, made), (2, {}))
                self.assertIn("docs/one/index.html:8: ", err)
        kept = '<!-- <meta name="robots" content="x"><script type="importmap">{}</script></head> --><p title=\'type="importmap"\'>x</p>'
        code, err, made = self.packed(index_html=PAGE.replace("<head>", f"<head>{kept}"))
        self.assertEqual(code, 0, err)
        page = made["docs/one/index.html"].decode("utf-8")
        self.assertIn(kept, page)                               # (what is a comment to a browser is one here)
        self.assertEqual((page.count("importmap"), page.count('"robots"'), page.count("</head>")), (3 - 1, 2, 2))
        self.assertGreater(page.index("modulepreload"), page.index(kept) + len(kept))
        for path, body in made.items():
            if not path.endswith(".manifest.json"):
                self.assertEqual(d.troubles(path, body), [], path)
        three = self.dir / "three/build/three.module.js"
        kept = three.read_bytes()
        three.write_text("export {};\n/* a", encoding="utf-8")
        self.assertIn("vendor/three/build/three.module.js:2: ", self.packed(index_html=PAGE)[1])
        three.write_bytes(kept)
        real, d.prepared = d.prepared, lambda path, body: body + b"<form></form>" if path.endswith(".html") else body
        try:                                                    # whatever is done to a page: its last form is the one that is looked at
            code, err, made = self.packed(index_html=PAGE)
        finally:
            d.prepared = real
        self.assertEqual((code, "as it would be written out" in err and "<form>" in err, made), (2, True, {}), err)

    def test_an_address_of_another_site_in_a_program(self):
        away = ["HTTPS://evil.example/x.js", " https://evil.example/x.js", " //evil.example/x.js", "\\x68ttps://evil.example/x.js", "\\u0068ttps://evil.example/x.js", "\\u{68}ttps://evil.example/x.js", "\\u{0000068}ttps://evil.example/x.js", "\\u{000000000000000000068}ttps://evil.example/x.js", "ht\\\u2028tps://evil.example/x.js", "ht\\\u2029tps://evil.example/x.js", "\\150ttps://evil.example/x.js", "ht\\\ntps://evil.example/x.js",
                "ht\\ttps://evil.example/x.js", "Http:evil.example/x.js", "///evil.example/x.js", "https://evil.example/x.js", "\\x01//evil.example/x.js"]
        for url in away:
            for code, why in (("import '{}';", "a module"), ('import("{}");', "a module"), ("import(`{}`);", "a module"), ("import(`{}?${{1}}`);", "a module"), ("import a from '{}';", "a module"), ("export * from '{}';", "a module"),
                              ("import /* a */ ( // b\n '{}');", "a module"), ("fetch('{}');", "a file"), ("fetch(`{}`);", "a file"), ("importScripts('{}');", "a file"), ("window.fetch('{}');", "a file"), ("self?.fetch(`{}`);", "a file"), ("globalThis . importScripts('{}');", "a file"),
                              ("fetch?.('{}');", "a file"), ("fetch ?. /* a */ ( // b\n '{}');", "a file"), ("self?.fetch?.(`{}`);", "a file"), ("importScripts?.('{}');", "a file"), ("fetch((('{}')));", "a file"), ("import(('{}'));", "a module"),
                              ("new Request('{}');", "a file"), ("navigator.sendBeacon?.('{}');", "a file")):
                code = code.format(url)
                with self.subTest(code):
                    self.assertIn(f"{why} of another site", str(d.code_troubles(code)))
        for code in ("import('https://' + a);", "import(`https://${a}/x.js`);", "import(`//${a}`);", "fetch('https://' + a);", "fetch(`//${a}`);", "fetch(`HTTPS:${a}`);"):       # as far as it is written
            with self.subTest(code):
                self.assertIn("of another site", str(d.code_troubles(code)))
        for url in away:                                        # anywhere else: written out, so that whoever reads the program sees it, or not at all
            with self.subTest(url):
                self.assertEqual(bool(d.code_troubles(f"const a = '{url}';")), url != "https://evil.example/x.js")
        self.assertEqual(d.code_troubles("const a = 'http://www.w3.org/2000/svg', b = '// a shader\\nx', c = '//', e = 'https:', g = `https://x.example/${a}`; import('./a.js'); import(`./a/${a}.js`); fetch(a);"), [])
        for code in ("fetch('\\u{110000}');", "const a = `\\u{fffffffffffffffff}`;"):
            with self.subTest(code):
                self.assertIn("no character has such a number", str(d.code_troubles(code)))
        for code in ("import.source('./a.wasm');", "import.defer('https://evil.example/x.js');", "import /* a */ . defer('./a.js');"):
            with self.subTest(code):
                self.assertIn("write import … from or import(…)", str(d.code_troubles(code)))
        self.assertEqual(d.code_troubles("const a = b?.5:1, c = b?.d, e = b?.[0] / 2, f = b?.fetch / 2, g = b?.(1) / 2, h = 'import.html', i = import.meta.url, j = x.import.y;"), [])
        for code in ("new window.Worker('./a.js');", "new globalThis . SharedWorker('./a.js');", "navigator.serviceWorker?.register('./a.js');", "new self.WebSocket(a);"):
            with self.subTest(code):
                self.assertEqual(len(d.code_troubles(code)), 1)
        for code in ("import(`gsap`);", "import/**/'gsap';", "import(/* a */ 'gsap');"):
            with self.subTest(code):
                self.assertIn("the bare import 'gsap'", str(d.code_troubles(code)))

    def test_three_is_written_as_a_path_or_said(self):
        """The import map is gone in what goes out: a `three` that was not rewritten is one nobody finds."""
        for code in ("import('three' + a);", "import('three/addons/loaders/G' + '.js');", "import 'three/webgpu';", "import 'three/addons/';", "import 'three/addons//a.js';", "import 'three/addons/.a.js';", "import 'three/addons/a\\\\b.js';"):
            with self.subTest(code):
                status, said, files = self.packed(main_js=f"const a = 1;\n{code}\n")
                self.assertEqual((status, files), (2, {}))
                self.assertRegex(said, r"main\.js:2: (the bare import|import\()")
        self.assertIn("main.js:1: import('./main.js' and more: write the whole name", self.packed(main_js="import('./main.js' + a);")[1])
        path = b"'../../vendor/three/build/three.module.js'"
        for code, made in ((b"import('three');", b"import(" + path + b");"), (b'import "three";', b"import " + path.replace(b"'", b'"') + b";"), (b'import { a } from "three";', b"import { a } from " + path.replace(b"'", b'"') + b";"),
                           (b"import(`three`);", b"import(" + path + b");"), (b"import/**/'three';", b"import/**/" + path + b";"), (b"import('\\x74hree', {});", b"import(" + path + b", {});"),
                           (b"import { a } from /* 'three' */ 'three';", b"import { a } from /* 'three' */ " + path + b";"), (b"export * from 'three'", b"export * from " + path)):
            with self.subTest(code):
                status, said, files = self.packed(main_js=code.decode())
                self.assertEqual((status, files.get("docs/one/main.js")), (0, made), said)

    def test_from_is_a_word_of_an_import_only_in_one(self):
        """`from`, `of`, `async` … are names like any other: what is imported is told from where an import begins."""
        path = "'../../vendor/three/build/three.module.js'"
        kept = ("const from = 1, start = from\n'three'.length;", "let a = from /* a */\r\n`three`.length;", "class A { from\n'three'() {} static\n'three/addons/a.js' = 1; import\n'three'() {} }", "const b = { import: 'three', from: 'three', export: 'three', get from() { return from } };",
                "from = 'three';", "f(from, 'three');", "x.import('three'); x?.import\n'three';", "of\n'three'; async\n'three'; get\n'three'; as\n'three'; set\n'three'; type\n'three';", "export { from }\n;'three';", "export { from }\n{ a }\nfrom\n'three';", "export const c = from\n'three';", "export default from\n'three';", "for (const d of ['three']) d;")
        for code in kept:
            with self.subTest(code):
                status, said, files = self.packed(main_js=code)
                self.assertEqual((status, files.get("docs/one/main.js")), (0, code.replace("\r\n", "\n").encode()), said)
        for code in ("import from from {};", "import a, {{ b as from }} from {};", "import {{ from as c, 'x y' as d }} from\n{};", "import * as from from {}", "import d, * as as from {};", "export * as from from {};", "export {{ from }} from {};", "export {{}}\nfrom\n{};", "import {{}} from {} with {{ type: 'three' }};",
                     "const x = {{ import: import((({}))) }};", "import({},);", "import((\n{} // a\n) , {{}});"):
            with self.subTest(code):
                status, said, files = self.packed(main_js=code.format("'three'"))
                self.assertEqual((status, files.get("docs/one/main.js")), (0, code.format(path).encode()), said)
        for code, why in (("import from 'three';", "write import … from"), ("import type a from 'three';", "write import … from"), ("import defer * as a from 'three';", "write import … from"), ("import source a from './a.wasm';", "write import … from"), ("export { a } from b;", "write export … from"), ("import `three`;", "write import … from"),
                          ("import a, from 'three';", "write import … from"), ("import a {b} from 'three';", "write import … from"), ("import a, b from 'three';", "write import … from"), ("import './main.js'\n/a/.test(b);", "end the import with a ;"), ("export * from './main.js'\n/a/.b", "end the export with a ;")):
            with self.subTest(code):
                self.refused("main.js:[12]", why, main_js=code)

    def test_the_name_in_an_import_is_all_that_is_in_its_brackets(self):
        for code in ('import(("three") + "/addons/loaders/G.js");', "import((('./main.js') + a));", "import(('./main.js', a));", "import(('three')\n/ 2);", "import(('./main.js') || a, {});"):
            with self.subTest(code):
                self.refused("main.js:1", "and more: write the whole name", main_js=code)
        listed = self.list.read_text(encoding="utf-8")
        self.list.write_text(listed + "- docs/one/tour.js  # a tool\n", encoding="utf-8")
        left = "Promise.reject(new Error('left out of this package'))"
        for code, made in (("import(('./tour.js'));", f"{left};"), ("f(import( (( './tour.js' ) ) ,), 1);", f"f({left}, 1);"), ("import('./tour.js'); import(`./tour.js?v=2`).then(a); // import('./tour.js')", f"{left}; {left}.then(a); // import('./tour.js')")):
            with self.subTest(code):
                status, said, files = self.packed(main_js=code)
                self.assertEqual((status, files.get("docs/one/main.js", b"").decode()), (0, made), said)

        self.refused("main.js:1", "imports ./tour.js, which is not in the list", main_js="import('./tour.js', { with: {} });")

    def test_what_is_chosen_in_an_import_is_refused(self):
        """One name, or one template: which of several it is, or what becomes of a string there, nobody can say."""
        self.list.write_text(self.list.read_text(encoding="utf-8") + "docs/one/a/b/c/d/deep.js\n", encoding="utf-8")       # (more ../ than from there lead out from anywhere)
        (self.dir / "docs/one/a/b/c/d").mkdir(parents=True)
        (self.dir / "docs/one/a/b/c/d/deep.js").write_text("", encoding="utf-8")
        for code in ("import(ok ? '../../../other/mod.js' : './main.js');", "import(ok || './main.js');", "import(ok && ('./main.js'));", "import(!(('./main.js')), {});", "import((a, './main.js'));", "import(at('./main.js'), {});", "import(names['main']);", "import(`./${ok ? '../../../../other' : 'a'}/main.js`);", "import(`./${`b`}.js`);", "import(new URL('./main.js', import.meta.url));",
                     "import(new URL('../../../other/mod.js', import.meta.url,));", "import(ok ? 'three' : a);", "import(`./${a}.js` + b);", "import('data:text/javascript,' + a);"):
            with self.subTest(code):
                code, said, made = self.packed(main_js="const a = 1;\n" + code)
                self.assertEqual((code, made), (2, {}))
                self.assertRegex(said, r"docs/one/main\.js:2: (import\(.* and more: write the whole name|a module of another site)")
        for code in ("import(a);", "import(`./${a}.js`);", "import((`./${a}/${b}.js`), { with: { type: 'json' } });", "import(a, { with: { type: './none.js' } });", "f(import('./main.js'), './none.js');", "f('./none.js', a => import(a));", "x.import(ok ? './none.js' : a);"):
            with self.subTest(code):
                self.assertEqual(self.packed(main_js=code)[0], 0)
        out = "leads out of the scene's own directory"
        for code in ("new URL('../../../other/a.bin', import.meta.url,);", "new URL(\n  '../../../other/a.bin',\n  import.meta.url,\n);", "new URL(('../../../other/a.bin'), (import.meta.url));", "new URL(ok ? '../../../other/a.bin' : './a.bin', import.meta.url);", "new URL(`../../../${a}`, import.meta.url,);", "new URL(a ?? '../../../a.bin', import /* a */ . meta . url);",
                     "fetch(ok ? '/other/a' : b);", "fetch((a, '/other/a'));", "s.src = '../../../other/mod.js';", "s.src = '../../../other/mod.mjs?v=1';", "l.href = '../../../other/a.css';", "new URL('../../../other/mod.js', base);"):
            with self.subTest(code):
                code, said, made = self.packed(main_js="const a = 1;\n" + code)
                self.assertEqual((code, made), (2, {}))
                self.assertRegex(said, rf"docs/one/main\.js:[2-4]: .*{out}")
        for code in ("fetch(base + (q ? '/a' : '/b'));", "fetch(base + ((q ? '/a.json' : '/b.json')));", "fetch(`${a}` + ('/a.json'));", "s.src = base + (q ? '/a.js' : '../../../../../../../../b.js');", "fetch(base + (q ? c + ('/a.json') : (d, '/b.json')));", "s.src = a + [q ? '/a.js' : b][0];"):       # (the end of an address, as in base + '/a')
            with self.subTest(code):
                status, said, _ = self.packed(main_js=code)
                self.assertEqual(status, 0, said)
        for code in ("fetch(((q ? '/a' : '/b')) + base);", "fetch(base + f('/a.json'), (q ? '/b.json' : c));", "fetch((q ? '/a' : b + ('/c')));", "s.src = (q ? '/a.js' : b);", "f(a + b, ('/a.js'));"):
            with self.subTest(code):
                self.refused("main.js:1", out, main_js=code)
        for code in ("fetch(f('/a'), '/b');", "fetch(a + '/x.json');", "new URL('../../../a.bin', base);", "fetch(table['/a']);", "s.src = '../../docs/one/main.js';"):
            with self.subTest(code):
                code, said, _ = self.packed(main_js=code)
                self.assertEqual(code, 0, said)

    def test_whatever_may_become_the_first_argument_is_looked_at(self):
        out, away = "leads out of the scene's own directory", "a file of another site"
        asks = ("fetch({});", "fetch?.({});", "new Request({});", "navigator.sendBeacon({}, b);")
        for put in ("a = {}", "a ||= {}", "a &&= {}", "a ??= {}", "a.b = {}", "a[0]={}", "a = b = {}", "await {}", "await await {}", "(await ({}))", "a = (b, {})", "a = c ? b : {}", "a??={}", "a || {}", "a && {}", "a ?? {}", "a??{}", "a?{}:b", "c?b:(d=({}))", "[{}]", "['b', {}][i]", "[a = {}]", "{{ b: {} }}[k]", "{{ 'b': c ? d : {} }}.b", "({{ b: {} }}).b", "(a || {{ b: {{ c: {} }} }})?.[k].c", "[{{ b: {} }}][0].b",
                    "a = /* += */ {}", "a // !\n = {}", "!a || {}", "-a || await {}"):
            for ask in asks if put in ("a = {}", "await {}") else asks[:1]:
                for address, why in (("'/other-repo/secret'", out), ("'https://evil.example/x'", away), ("`/other-repo/${b}`", out)):
                    code = ask.format(put.format(address))
                    with self.subTest(code):
                        self.assertRegex(" ".join(d.troubles("docs/one/main.js", code.encode()) or d.strangers("docs/one/main.js", code.encode(), {"docs/one/main.js", "docs/one/index.html"}, set())), why)
        self.refused("main.js:1", out, main_js="new URL(a = '../../../x', import.meta.url);")
        self.refused("main.js:1", out, main_js="fetch(await '/other-repo/secret');")
        for code in ("fetch(raw`/a`);", "fetch(String.raw`/a`);", "fetch(a || b()`/a`);", "function* g() { fetch(yield '/a'); }", "function* g() { fetch(b, yield, '/a'); fetch((yield ('/a'))); }", "fetch(...'/a');", "fetch([...'/a']);", "fetch(...(c ? '/a' : b));"):       # (what becomes of it there, nobody can say)
            with self.subTest(code):
                self.refused("main.js:1", "what becomes of the string", main_js=code)
        for code in ("fetch(a += '/b');", "fetch(a += (c ? '/b.json' : '/d.json'));", "fetch(a + '/b');", "s.src += '/b.js';", "s.src += (c ? '/b.js' : '/d.js');", "fetch(a === '/b' ? c : d);", "fetch(a == '/b' || c);", "fetch(a !== ('/b') && c);", "fetch(a <= '/b' || c);", "fetch('b' in a ? c : d);", "fetch(!'/b' || c);", "fetch(a=!'/b');", "fetch(a - - '/b' || c);", "fetch(typeof '/b');", "fetch(void ('/b') || c);", "fetch(() => '/b');", "fetch(a => ('/b'));",
                     "fetch(a['/b']);", "fetch(a[c ? '/b' : '/d']);", "fetch(f('/b'));", "fetch(f?.('/b'));", "fetch(a?.['/b']);", "fetch({ a: '/b' });", "fetch(({ a: '/b' }));", "fetch({ a: '/b' }, c.d);", "fetch({ '/b': a }['/b']);", "fetch({ ['/b']: a }.c);", "fetch({ a() { return '/b'; } }.a());", "fetch(a, b = '/c');", "fetch(raw(`/a`));", "f(raw`/a`);", "fetch(a, ...['/b']);", "a.await('/b'); fetch(a.await);", "fetch(a - '/b' || c);", "fetch(a >>>= '/b');", "fetch((a = b) + '/c');"):
            with self.subTest(code):
                status, said, _ = self.packed(main_js=code)
                self.assertEqual(status, 0, said)

    def test_a_template_can_begin_with_what_is_put_in_it(self):
        files = {"index.html", "main.js", "sub/a.js"}
        for ask in ("fetch", "window.fetch", "fetch?.", "navigator.sendBeacon", "new Request", "new URL"):
            for path in ("/other-scene/secret", "../other-scene/data.json", "https://other.example/x"):
                if ask == "new URL" and path.startswith("https:"):       # it may be for a link
                    continue
                for template in ("`${'X'}`", "`${''}${'X'}`", "`${(\"\")}${``}${''}${'X'}`", "`${`${'X'}`}`", "`${`${''}`}X`", "`${a, 'X'}`", "`\\\n${'X'}`"):
                    code = ask + "(" + template.replace("X", path) + (", import.meta.url" if ask == "new URL" else "") + ")"
                    with self.subTest(code):
                        body = code.encode()
                        self.assertRegex(" ".join(d.troubles("main.js", body) or d.strangers("main.js", body, files, set())),
                                         "another site" if path.startswith("https:") else "leads out")
        for code in ("fetch(`prefix${'/x'}`)", "fetch(`${'prefix'}${'/x'}`)", "fetch(`${a}` + ('/a.json'))", "fetch(`${a}/a.json`)", "fetch(a + `${'/x'}`)"):
            with self.subTest(code):
                self.assertEqual(self.packed(main_js=code)[0], 0)

    def test_a_literal_template_is_one_path_not_its_parts(self):
        for template in ("`${'..'}-cache/menu.json`", "`${`${'..'}`}-cache/menu.json`",
                         "`${'..'.length}.json`", "`${('..')?.length}.json`", "`${'..'['length']}.json`",
                         "`${'..'?.[`length`]}.json`", "`${`${'..'}`.length}.json`"):
            with self.subTest(template):
                self.assertEqual(d.strangers("main.js", f"fetch({template})".encode(), {"index.html", "main.js"}, set()), [])

        self.assertTrue(d.strangers("main.js", b"fetch(`${fetch('..').length}`)", {"index.html", "main.js"}, set()))

    def test_a_base_is_no_element_of_our_pages(self):
        for html in ('<base href="./">', "<base target=_top>", "<BASE HREF='/'>"):
            self.assertNotIn("base", d.HTML | d.VOID)
            self.refused("index.html:8", "<base>: the policy does not allow it, or it is not an element", index_html=PAGE.replace("<body>", "<body>\n" + html))

    def test_a_path_that_is_right_from_its_program_and_wrong_from_a_page_says_what_to_write(self):
        (self.dir / "docs/one/src").mkdir()
        self.list.write_text(self.list.read_text(encoding="utf-8") + "docs/one/src/load.js\n", encoding="utf-8")
        load, name = self.dir / "docs/one/src/load.js", "../../../vendor/three/build/three.module.js"
        load.write_text(f"const LIB = '{name}';\nimport(LIB);", encoding="utf-8")
        code, said, made = self.packed()
        self.assertEqual((code, made), (2, {}))
        self.assertRegex(said, r"docs/one/src/load\.js:1: has the path .*: it is right from this file, and not from every page: write new URL\('…', import\.meta\.url\)")
        self.assertNotIn("fewer ../", said)
        load.write_text(f"const LIB = new URL('{name}', import.meta.url);\nimport(LIB);", encoding="utf-8")       # as it says
        self.assertEqual(self.packed()[0], 0)
        load.write_text(f"const LIB = '../{name}';", encoding="utf-8")                    # (wrong from the file as well)
        self.assertRegex(self.packed()[1], r"load\.js:1: has the path .*: write it relative to this file, with fewer \.\./")

    def test_where_a_line_ends_a_slash_may_begin_a_regular_expression(self):
        """`let a`, a line end and /'/ is a regular expression: whoever divides there reads the import behind it as a string."""
        hidden = """/'/;import"../../../other/mod.js";/'/"""
        ends = ("let a", "var a", "let a, b", "let x", "var a = 1, x", "export let a", "debugger", "for (;;) { break", "for (;;) { continue", "b: for (;;) { break b", "x: for (;;) { continue x", "a", "x", "this", "a = b", "a => a", "do a; while (b) a", "of", "async", "new A", "throw a", "yield", "await", "f(); a\n++", "{}", "a = {}", "import './main.js'", "export * from './main.js'")
        for before in ends:
            for line in ("\n", "\r\n", "\u2028", "\u2029", " // a\n", " /* a\n */ ", "\n/* a */ ", "\n\n"):
                code = before + line + hidden + " }" * before.count("{ ")
                with self.subTest(code):
                    found = d.troubles("docs/one/main.js", code.encode())
                    self.assertEqual(len(found), 1)
                    self.assertRegex(found[0], r"docs/one/main\.js:\d+: (a / after |'.* in a program: end every)")
        for before in ("function* a() { yield", "await", "for (const a of", "for (a.b of", "do {}", "a = {}", "else ++", "return --"):       # (on one line too)
            with self.subTest(before):
                found = d.troubles("docs/one/main.js", f"{before} {hidden}{' }' * before.count('() {')}".encode())
                self.assertRegex(found[0], r"docs/one/main\.js:1: a / after ")
        for before in ("if (a)", "while (a)", "for (const b of c)", "return_ =>", "a =", "a = [", "a = b ?", "throw", "typeof", "else_:", "a;", "a = b,", "case_ = !", "a = `${"):       # (a regular expression to everybody: what is behind it is found)
            code = f"{before}\n{hidden}" + ("]" if before.endswith("[") else ":1" if before.endswith("?") else "}`" if before.endswith("${") else "")
            with self.subTest(code):
                self.assertIn("../../../other/mod.js", [said.value for said in d.read_program(code)[1]])
        for fine in ("a.b\n/ 2 / '3';", "a?.b\n/ 2 / '3';", "f(a)\n/ 2 / '3';", "a[0]\n/ 2 / '3';", "1\n/ 2 / '3';", ".5\n/ 2 / '3';", "'a'\n/ 2 / '3';", "`a`\n/ 2 / '3';", "a++\n/ 2 / '3';", "a.of\n/ 2 / '3';", "a.x\n/ 2 / '3';", "a / b /\n '3';", "a /* b */ / 2 / '3';", "/a/\n/ 2 / '3';", "(a)\n/ 2 / '3';", "of / 2 / '3';", "x / 2 / '3';"):
            with self.subTest(fine):
                self.assertEqual([said.value for said in d.read_program(fine)[1]][-1], "3")
                self.assertEqual(d.troubles("docs/one/main.js", fine.encode()), [])

    def test_a_mark_at_the_beginning_of_a_file_hides_nothing(self):
        """Editors put one there, and a browser takes it off before it reads."""
        mark, out = "\ufeff", "leads out of the scene's own directory"
        self.refused("a.css:1", out, a_css=mark + '@import "../../../other/x.css";')
        self.refused("a.css:1", '@charset: every file is "utf-8"', a_css=mark + '@charset "big5";')
        self.refused("a.css:2", out, a_css=mark + 'a{}\r\n@import url("../../../other/x.css");')
        self.packed(a_css=mark + '@charset "utf-8";a{}')
        self.refused("main.js:1", out, main_js=mark + "import '../../../other/x.js';")
        self.refused("index.html:8", out, index_html=mark + PAGE.replace("<body>", '<body>\n<script src="/x.js"></script>'))
        code, said, files = self.packed(index_html=mark + PAGE, main_js=mark + "import 'three';\n")
        self.assertEqual((code, files["docs/one/main.js"][:7], files["docs/one/index.html"][:9]), (0, b"import ", b"<!DOCTYPE"), said)
        listed = self.list.read_text(encoding="utf-8")
        self.list.write_text(mark + listed + "docs/one/m.json\ndocs/one/m.gltf\n", encoding="utf-8")
        for name, body in (("m.json", '{"a": "/other/a.js"}'), ("m.gltf", '{"images": [{"uri": "/other/a.png"}]}')):
            with self.subTest(name):
                (self.dir / "docs/one/m.json").write_text("{}", encoding="utf-8")
                (self.dir / "docs/one/m.gltf").write_text("{}", encoding="utf-8")
                self.assertEqual(self.packed()[0], 0)
                (self.dir / "docs/one" / name).write_text(mark + body, encoding="utf-8")
                self.assertRegex(self.packed()[1], rf"docs/one/{re.escape(name)}:1: .*{out}")

    def test_a_style_gives_a_string_away_by_a_variable(self):
        out = "leads out of the scene's own directory"
        for css in ('@property --a { syntax: "*"; inherits: false; initial-value: "/x.png" }', '@property --a { INITIAL-VALUE /* a */ : "/x.png" }', 'b{}/* a *//* b */ /* c */@import/**/"/x.css";', '.a{color:red;/* a */ /* b */--b:"/x.png"}'):
            with self.subTest(css):
                self.refused("a.css:1", out, a_css=css)
        self.assertEqual(self.packed(a_css='/* c */ a[type="/x.js"]{} /* c */ b{/* d */content:"/x.png"} c{initial-value-x:"/x.png"}')[0], 0)
        for html in ('<img srcset="a.png&#13;1x,/x.png 2x">', "<p style='content:\"&#13;;background:url(/x.png);\"'>", '<img src="a&#12;b.png">', '<a title="a&#xD;b">x</a>'):
            with self.subTest(html):
                self.refused("index.html:8", "write a space", index_html=PAGE.replace("<body>", "<body>\n" + html))

    def test_the_time_for_a_file_grows_as_the_file(self):
        """Each of these took the square of its length, or doubled with every pair, for something that was here. Four times the length has to take
        about four times the time, not sixteen: a try that takes too long is tried again (another program may have had the machine), and what is
        over at once is not looked at. In a process of its own, for what does not end at all."""
        case = r"""
import sys, time; sys.path[:0] = [%r, %r]
import deploy_files as d, serve as s
page = "<!DOCTYPE html>"
def look(path, text):
    d.program.cache_clear()
    return d.troubles(path, text.encode()) or d.strangers(path, text.encode(), {path}, set())
css, js, html = (lambda text, path=path, before=before: look(path, before + text) for path, before in (("a.css", ""), ("a.js", ""), ("a.html", page)))
cases = {
    "comments before a rule": lambda n: css('/* c */ a[type="x"]{}' + "/**/ " * n), "comments": lambda n: css("/**/" * n + 'a[b="c"]{}'), "url( and spaces": lambda n: css("url(" + " " * 8 * n), "url( and spaces, a name": lambda n: css("a:url(" + " " * 8 * n + "a"),
    "a string of a style": lambda n: css('a{b:"' + "\\a" * n + '"}'), "brackets of a style": lambda n: css("(" * n), "many wrong lines": lambda n: css("a{b:url(//a.b/c)}\n" * (n // 4)), "blocks": lambda n: css("a{" * n + '--a:"/x"'),
    "new a.a.a": lambda n: js("new " + "a . " * n), "many workers": lambda n: js("new Worker('a');\n" * (n // 4)), "import( in import(": lambda n: js("import(" * (n // 4) + "'a'" + ")" * (n // 4)), "import((((": lambda n: js("import(" + "(" * n + "'a'" + ")" * n + ");"),
    "fetch( in fetch(": lambda n: js("fetch(" * (n // 4) + "'/a'" + ")" * (n // 4)), "!!!": lambda n: js("fetch(" + "!" * n + "'/a');"), "a = a =": lambda n: js("fetch(" + "a = " * n + "'/a');"), "objects in objects": lambda n: js("fetch(" + "{a:" * (n // 4) + "'/a'" + "}.a" * (n // 4) + ");"), "strings in a list": lambda n: js("fetch([" + "'/a'," * (n // 4) + "][0]);"),
    "templates in templates": lambda n: js("`${" * (n // 4) + "a" + "}`" * (n // 4)), "import() of templates": lambda n: js("import(`" + "${a}" * (n // 4) + "`);" ), "escapes": lambda n: js("a = '" + "\\u{0" * n + "'"),
    "a class of a regular expression": lambda n: js("a = /" + "[" * n), ".js?.js?": lambda n: js("a = '/a" + ".js?" * n + " x';"), "comments before a /": lambda n: js("a " + "/* */ " * n + "/ 2"), "many imports": lambda n: js("import 'three';\n" * (n // 4)), "a++": lambda n: js("a\n++\n" * n),
    "$$$": lambda n: js("x = `" + "$" * n + "`"), "many new URL": lambda n: js("new URL(`a${b}`, c);" * (n // 4)), "names of an import": lambda n: js("import {" + "a," * n + "} from './a.js'"), "many ../": lambda n: js("a = '" + "../" * n + "a.js'"),
    "commas of a srcset": lambda n: html('<img srcset="' + "," * 8 * n + '">'), "brackets of a srcset": lambda n: html('<img srcset="' + "a 1x (" * n + '">'), "attributes": lambda n: html("<a" + " a" * n), "spaces of a tag": lambda n: html("<a a" + " " * n), "values": lambda n: html("<a" + ' a="b"' * n + "<"),
    "a comment": lambda n: html("<!--" + " -" * n), "many titles": lambda n: html("<title>a</title>\n" * (n // 4)), "many rel": lambda n: html("<link" + " rel=a" * (n // 4) + ">"), "many wrong pictures": lambda n: html("<p>\n" * n + '<img src="/a">\n' * (n // 4)), "scripts without an end": lambda n: html("<script>" * n),
    "many lines to take out": lambda n: d.page_ready(page + '<meta name="robots">\n<p>abc</p>' * n, "a.html"), "a rewrite": lambda n: s.rewrite_imports("import 'three';\n" * n, "x"),
    **{f"a font's address, {i}": lambda n, a=a, b=b: d.FONT_URL.findall(a + b * n) for i, (a, b) in enumerate((("", "url("), ("url(a", " " * 8), ("url( ", "a "), ("", "/*"), ("", "url( ")))},
    **{f"an import map, {i}": lambda n, a=a, b=b: s.without_import_map(a + b * n) for i, (a, b) in enumerate((("", "<script "), ("<script type", " " * 8), ("", "<script type=importmap>"), ("<script a", " a"), ("<script type=importmap></script", " " * 8)))}}
def took(run, n):
    began = time.process_time(); run(n)
    return time.process_time() - began
for name, run in cases.items():
    tries = 4
    while (long := took(run, 48_000)) > 0.1 and long > 9 * (short := took(run, 12_000)):
        if (tries := tries - 1) == 0 or long > 20:
            print(f"{name}: {short:.2f} s, and for four times as much {long:.2f} s")
            break
print("done")
""" % (str(Path(d.__file__).parent), str(Path(sys.modules["serve"].__file__).parent))
        done = subprocess.run([sys.executable, "-c", case], capture_output=True, text=True, timeout=600, check=False)
        self.assertEqual((done.returncode, done.stdout.split("\n")), (0, ["done", ""]), done.stderr[-2000:])

    def test_a_query_stays_behind_the_name_of_an_addon(self):
        addon = "../../vendor/three/examples/jsm/loaders/G.js"
        code, said, files = self.packed(main_js='import "three/addons/loaders/G.js?v=2";\nimport("three/addons/loaders/G.js#a?b/../c");')
        self.assertEqual((code, files.get("docs/one/main.js", b"").decode()), (0, f'import "{addon}?v=2";\nimport("{addon}#a?b/../c");'), said)
        self.assertIn(f'<link rel="modulepreload" href="{addon}?v=2">', files["docs/one/index.html"].decode())
        for name in ("three?v=2", "three/addons/?v=2", "three/addons/loaders/G.js?'", "three/addons/a/../loaders/G.js?v=2"):
            with self.subTest(name):
                self.refused("main.js:1", "the bare import", main_js=f'import "{name}";')

    def test_a_program_is_read_the_same_whatever_ends_its_lines(self):
        for end in ("\n", "\r\n"):
            code = f"const a = 'three\\{end}/*', c = \"c\\{end}'\";{end}// it's{end}const b = `a\\{end}b{end}c`;{end}import 'three';{end}"
            with self.subTest(end):
                clean, said = d.read_program(code)
                self.assertEqual([s.value for s in said], ["three/*", "c'", "ab\nc", "three"])
                self.assertEqual((said[-1].how, clean), ("import", code.replace("// it's", "       ")))
        self.assertEqual([s.value for s in d.read_program("// a\r'b'")[1]], ["b"])       # (a line ends there too)

    def test_a_picture_with_commas_in_its_address_is_one(self):
        for html in ('<img srcset="data:image/jpeg;base64,/9j/4AAQ 1x">', '<img srcset="data:image/jpeg;base64,/9j//4AAQ">', '<img srcset="a.png 1x, data:image/jpeg;base64,/9j/4AAQ 2x,b.png 3x">', '<source srcset="a,//b.png 100w, c.png (1x, /d.png 2x) 3x">', '<img srcset="data:, 1x">', '<img srcset=" , a.png,, ">'):
            with self.subTest(html):
                code, said, _ = self.packed(index_html=PAGE.replace("<body>", f"<body>{html}"))
                self.assertEqual(code, 0, said)
        for value, found in (("a.png 1x,/x.png 2x", ["a.png", "/x.png"]), ("a.png, /x.png", ["a.png", "/x.png"]), ("a.png,/x.png", ["a.png,/x.png"]), ("a.png,,, //e/x.png 1x", ["a.png", "//e/x.png"]), ("a 1x ( , /b ) 2x,/c", ["a", "/c"]), ("a (1x,/b", ["a"]), ("\n a \t1x\n,\nb", ["a", "b"]), ("", []), (" , ", [])):
            with self.subTest(value):
                self.assertEqual(d.loaded(d.Tag(0, 0, "img", []), set(), "srcset", value), found)

    def test_a_string_that_reads_like_an_import_stays_as_it_is(self):
        kept = ("const a = \"loaded from 'three'\";", "const b = 'import \"three\"';", "const c = `from 'three' import('three/addons/a.js')`;", "// from 'three'", "/* import 'three'; */", "const d = /from 'three'/;",
                "const e = { from: 'three' }, f = a.from ? 'three' : 'three/addons/a.js';", "x.import('three');")
        code, said, files = self.packed(main_js="import * as T from 'three';\n" + "\n".join(kept) + "\n")
        self.assertEqual(code, 0, said)
        self.assertEqual(files["docs/one/main.js"].decode(), "import * as T from '../../vendor/three/build/three.module.js';\n" + "\n".join(kept) + "\n")

    AWAY = ("/other-repo/mod.js", "../../../other-repo/mod.js", "../../../../../other-repo/mod.js", "./../../../other-repo/mod.js", "a/../../../../mod.js", "\\\\other-repo/mod.js".replace("\\\\", "\\", 1), "..\\..\\..\\mod.js", "%2e%2e/../../mod.js", ".%2E/%2e./../mod.js",
            " /other-repo/mod.js", "\t../\n../../mod.js", "..%2f..%2f..%2fmod.js", "a%5c..%5c..%5cmod.js", "%252e%252e/mod.js", "../../../" + "0" * 16 + "/docs/one/main.js", "a//../../../../../mod.js")
    HERE = ("main.js", "./main.js", "../one/main.js", "../../docs/one/main.js", "./main.js?v=/../../../x", "main.js#/x", "%6dain.js", "../two/../one/main.js", ".\\main.js", " main.js ")

    def test_an_address_leads_to_a_file_of_the_package_or_out_of_it(self):
        for url in self.AWAY:
            self.assertIsNone(d.within("docs/one/index.html", url), url)
        for url in self.HERE:
            self.assertEqual(d.within("docs/one/index.html", url), "docs/one/main.js", url)
        for url, there in (("", "docs/one/a.html"), ("?a", "docs/one/a.html"), ("#a", "docs/one/a.html"), ("..", "docs/"), ("../..", ""), ("a.js/.", "docs/one/a.js/"), ("../../..", None), ("a//../b", "docs/one/a/b"), ("a//b", "docs/one/a//b"), ("mailto:a", None), ("https:a", None)):
            self.assertEqual(d.within("docs/one/a.html", url), there, url)

    def refused(self, line, why, **files):
        code, said, made = self.packed(**files)
        self.assertEqual((code, made), (2, {}), files)
        self.assertRegex(said, rf"docs/one/{line}: .*{why}")

    def test_nothing_outside_the_scene_s_own_directory_is_loaded(self):
        """To the policy the whole site is 'self': what lies beside <version>/ there, nobody has read."""
        main, style = (self.dir / "docs/one" / name for name in ("main.js", "a.css"))
        fine, plain = main.read_text(encoding="utf-8"), style.read_text(encoding="utf-8")
        out = "leads out of the scene's own directory"
        for url in self.AWAY:
            text = json.dumps(url)
            attribute = html_escape(url).replace("\t", "&#9;").replace("\n", "&#10;")
            for html in ('<script src="{}"></script>', '<script type="module" src="{}"></script>', '<link rel="stylesheet" href="{}">', '<link rel="modulepreload" href="{}">', '<link rel="preload" as="script" href="{}">', '<img src="{}">',
                         '<video poster="{}"></video>', '<svg><use href="{}#a"></use></svg>', '<svg><image xlink:href="{}"/></svg>', '<button formaction="{}">a</button>'):
                with self.subTest(html.format(url)):
                    self.refused("index.html:8", "in strings only" if "<svg>" in html and "\\" in url else out, index_html=PAGE.replace("<body>", "<body>\n" + html.format(attribute)))
            self.packed(index_html=PAGE)
            for code in ("import {};", "import a from {};", "export * from {};", "import({});", "new URL({}, import.meta.url);", "fetch({});", "fetch?.({});", "new Request({});", "navigator.sendBeacon({});"):
                with self.subTest(code.format(text)):
                    bare = code[:6] in ("import", "export") and not url.startswith(("/", "./", "../"))         # (no path to a browser, whatever it looks like)
                    self.refused("main.js:2", "the bare import" if bare else out, main_js="const a = 1;\n" + code.format(text))
            main.write_text(fine, encoding="utf-8")
            for css in ("@import {};", ".a{{background:url({})}}", ".a{{background:image-set({} 1x)}}", ".a{{--b:{}}}", ".a{{background:url( {} )}}", "a{{}} @import }} {};", ".b{{c:d; --e:{}}}", "/* a */ @IMPORT/**/{} screen;", "@font-face{{src:src({})}}"):
                with self.subTest(css.format(text)):
                    value = '"' + url.replace("\\", "\\\\").replace("\n", "\\a ").replace("\t", "\\9 ") + '"'
                    self.refused("a.css:2", out, a_css="a{}\n" + css.format(value))
                    self.refused("index.html:8", out, index_html=PAGE.replace("<body>", "<body>\n<style>" + css.format(value) + "</style>"), a_css=plain)
            self.packed(index_html=PAGE)
        self.refused("a.css:1", out, a_css="a{background:url( /other/x.png )}")
        style.write_text(plain, encoding="utf-8")
        for html in ('<p style="background:url(/x.png)">', '<svg><path fill="url(../../../x.svg#a)"/></svg>', '<img srcset="a.png 1x, /x.png 2x">', '<img srcset="../a,b/../../../x.png 2x">', '<img srcset="a.png 1x,/x.png 2x">', '<a ping="/collect">a</a>', '<a ping="here /collect">a</a>', '<script type="application/json">{"a": ["/x/a.glb"]}</script>'):
            with self.subTest(html):
                self.refused("index.html:8", out, index_html=PAGE.replace("<body>", "<body>\n" + html))
        self.packed(index_html=PAGE)
        for code in ("import(`/${a}`);", "import(`../../../${a}.js`);", "fetch(`/${a}`);", "new URL(`../../../${a}`, import /* a */ . meta.url);", "new URL('/a', location.href);", "const a = '/other/mod.js';", "s.src = '/other/mod.js?v=1';", "const a = '../../../../../../../x/';",
                     "load(`../../../../../../../${a}.glb`);"):
            with self.subTest(code):
                self.refused("main.js:2", out, main_js="const a = 1;\n" + code)
        good = ("import(`./${a}.js`);", "new URL('../../docs/', import.meta.url);", "new URL('https://x.example/', location.href);", "fetch('../one/a.css');", "fetch(a + '/x.json');", "const a = `${b}/x.js`;", "const a = '/s', b = '/ a.js', c = '/', d = '../../';", "location.pathname.endsWith('/boss.html');",
                "if (a === '/x.html') b();", "const a = 'a/../../../../../b.js';", "fetch('data:text/plain,/../..');")
        code, said, _ = self.packed(main_js=fine + "\n".join(good), index_html=PAGE.replace("<body>", '<body><a href="/">home</a><img src="data:image/png;base64,AA//"><img src="" srcset="data:image/png;base64,AAAA 1x"><svg><use href="#a"></use></svg>'),
                                    a_css='.a::before{content:"/";quotes:"../../../" "/"} a[href="/x.js"],a:not([href="/"]){color:red} .b{background:url("../../docs/one/a.png"), url(data:image/png;base64,AA//)}')
        self.assertEqual(code, 0, said)

    def test_what_a_page_starts_with_is_in_the_list(self):
        for html, why in (('<script src="none.js"></script>', "none.js"), ('<link rel="stylesheet" href="none.css">', "none.css"), ('<link rel="modulepreload" href="./none.js">', "./none.js"), ('<script src="a.css"></script>', "a.css"), ('<script type="module" src=""></script>', ""),
                          ('<script type="module" src="index.html"></script>', "index.html"), ('<script src="tour.js"></script>', "tour.js"), ('<link rel="StyleSheet alternate" href="main.js">', "main.js"), ('<script src=".//main.js"></script>', ".//main.js")):
            with self.subTest(html):
                self.refused("index.html:8", re.escape(f"loads {why}, which is not in the list"), index_html=PAGE.replace("<body>", "<body>\n" + html))
        self.packed(index_html=PAGE)
        for code in ("import './index.html';", "import './/a.css';", "import './';"):
            with self.subTest(code):
                self.refused("main.js:1", "which is not in the list", main_js=code)

    def test_a_three_file_asks_only_for_what_came_along(self):
        file = self.dir / "three/examples/jsm/loaders/G.js"
        for code, why in (("import './none.js';", "imports ./none.js, which is not in the list"), ("import 'three/addons/none.js';", "examples/jsm/none.js, which is not in the list"), ("import '/x.js';", "leads out"), ("import 'https://x.example/a.js';", "leads out"),
                          ("import '../../../../../../x.js';", "leads out"), ("import 'fflate';", "the bare import 'fflate'"), ("import 'three/addons/../../../../../../x.js';", "the bare import 'three/addons/../")):
            with self.subTest(code):
                file.write_text("const a = 1;\n" + code, encoding="utf-8")
                code, said, made = self.packed()
                self.assertEqual((code, made), (2, {}))
                self.assertRegex(said, rf"vendor/three/examples/jsm/loaders/G\.js:2: .*{re.escape(why)}")
        file.write_text("new Worker('/x.js'); const a = '/x.js';", encoding="utf-8")       # (else it is not ours to judge)
        self.assertEqual(self.packed()[0], 0)

    def test_the_paths_in_data_and_in_models_stay_in_the_package(self):
        def glb(*parts, version=2, more=0):
            padded = ((kind, b + b" " * (-len(b) % 4)) for kind, b in parts)
            body = b"".join(len(b).to_bytes(4, "little") + kind + b for kind, b in padded)
            return b"glTF" + version.to_bytes(4, "little") + (12 + len(body) + more).to_bytes(4, "little") + body

        listed = self.list.read_text(encoding="utf-8")
        self.list.write_text(listed + "docs/one/m.json\ndocs/one/m.gltf\ndocs/one/m.glb\ndocs/one/m.bin\n- docs/one/left.png\n", encoding="utf-8")
        one = self.dir / "docs/one"
        uri = lambda s: json.dumps({"buffers": [{"uri": s}]})  # noqa: E731
        good = {"m.json": b'\xef\xbb\xbf{"file": "a.glb", "schema": "../../docs/a.json", "say": "/ a", "how": "/s", "uri": "none.bin", "of": "https://x.example/a.js"}', "m.bin": b"",
                "m.gltf": uri("m.bin?v=2").encode(), "m.glb": glb((b"JSON", b'{"images":[{"uri":"./%6D.bin"},{"uri":"data:image/png;base64,AA//"},{"uri":"left.png"},{"name":"a/b.png"}]}'), (b"BIN\0", b"JSON"))}
        for name, body in good.items():
            (one / name).write_bytes(body)
        code, said, _ = self.packed()
        self.assertEqual(code, 0, said)
        out, absent = "leads out of", "which is not in the list"
        cases = [("m.json", json.dumps({"a": [url]}).encode(), out) for url in ("/other/a.glb", "/a.JS?v=2", "../../../../../../a")]
        cases += [("m.json", b'{"a": "\\u002fother/a.glb"}', out), ("m.json", b'{"a": "/other/a.glb", "a": "b"}', out), ("m.json", b'{"/other/a.js": 1}', out), ("m.json", b"{a: 1}", "not JSON"), ("m.json", b"[" * 200000, "not JSON"), ("m.json", b'{"a": "\xff"}', "not utf-8")]
        for url, why in (("/other/m.bin", out), ("../../../m.bin", out), ("https://x.example/m.bin", out), ("//x.example/m.bin", out), ("%2e%2e/%2e%2e/%2e%2e/m.bin", out), ("none.bin", absent)):
            cases += [("m.gltf", uri(url).encode(), why), ("m.glb", glb((b"JSON", uri(url).encode())), why), ("m.glb", glb((b"BIN\0", b""), (b"JSON", json.dumps({"extensions": {"a": {"uri": url}}}).encode())), why)]
        cases += [("m.glb", body, why) for body, why in ((b"", "not a .glb"), (b"{}", "not a .glb"), (glb((b"JSON", b"{}"), version=1), "not a .glb"), (glb((b"JSON", b"{}"), more=4), "not a .glb"), (glb((b"JSON", b"{}")) + b"more", "not a .glb"),
                                                         (glb((b"JSON", b"{}"), (b"JSON", uri("/x.bin").encode())), "2 parts of JSON"), (glb((b"BIN\0", b"")), "0 parts of JSON"), (glb((b"JSON", b"{")), "not JSON"), (glb((b"JSON", b"\xff")), "not utf-8"),
                                                         (b"glTF\2\0\0\0\x14\0\0\0\x63\0\0\0JSON", "longer than the file"))]
        for name, body, why in cases:
            with self.subTest(name=name, body=body[:80]):
                (one / name).write_bytes(body)
                code, said, made = self.packed()
                self.assertEqual((code, made), (2, {}))
                self.assertRegex(said, rf"docs/one/{name}:1: .*{why}")
                (one / name).write_bytes(good[name])
        main = one / "main.js"
        main.write_bytes(b"const a = 1;\n// \xff")
        self.assertIn("docs/one/main.js:2: not utf-8", self.packed()[1])

    def test_a_comment_of_a_program_begins_outside_its_strings(self):
        for before in ('const a = "image/*";', "const a = 'image/*';", "const a = `image/*`;", 'const a = "x//";', 'const a = "\\"/*";', "const a = /[/*]/;", "const a = /[\"]/, b = '/*';", "const a = /\\/*/;", "const a = b / c; const e = '/*';",
                       "const a = `${`/*`}/*`;", "const a = `${{b: '}'}}/*`;", "if (a) /['/*]/.test(b);", "return /['/*]/;", "const a = (b) / c, e = '//';", "const a = b[0] / 2 / 1, e = '/*';", "const a = b.return / 2, e = '/*' /1;", "const a = 1. / 2, e = '/*';",
                       "export default /['/*]/;", "for await (const a of b) /['/*]/.test(a);", "class A extends /['/*]/ {}", "const a = b.default / 2, e = '/*';", "const a = b.fetch / 2, e = '/*';",
                       "const a = b++ / 2, e = '/*';", "const a = b[0]-- / 2, e = '/*';", "const a = (b.c++) / 2, e = '/*';", "const a = 1..in / 2, e = '/*';", "const a = 1.5.in / .5 / 2, e = '/*';"):
            code = f"{before} new RTCPeerConnection();\nimport './none.js'; /* a comment */\n"
            with self.subTest(before):
                self.assertEqual(d.code_troubles(code), [(1, d.CODE[-1][1])])
                self.assertIn("main.js:2: imports ./none.js", self.packed(main_js=code.replace("new RTCPeerConnection();", ""))[1])
        for fine in ("// new RTCPeerConnection()", "/* 'a\n new RTCPeerConnection() */", "const a = 1; // it's `new RTCPeerConnection()", "const a = /'/; /* new RTCPeerConnection() ' */"):
            with self.subTest(fine):
                self.assertEqual(d.code_troubles(fine), [])
        for odd in ("a\n<!-- /*\nb /* */", "a\n--> /*\nb /* */", "#!/*\na /* */", "const a = 'b\n';", "const a = `b", "/* a", "a }", "(a]", "f(", "new \\u0057orker('a')", "if (a) {} /'/*/.test(b)", "const a = {} / 2;", "++/'/.a; b = '/*'; new RTCPeerConnection(); '*/'; // '", "--/a/.b;", "a\n++/a/.b;", "a = ++/a/.b;", "return ++/a/.b;", "if (a) ++/a/.b;", "const a = b ? {} / c : /d/;", "if (a) {} /\"/; '\"/*'; new RTCPeerConnection(); /* */", "// a\u2028/* new RTCPeerConnection() */ '", "a\r// b"):
            with self.subTest(odd):
                self.assertTrue(d.code_troubles(odd))
        self.assertEqual(d.code_troubles("// a\u2028new RTCPeerConnection()")[0][1], d.CODE[-1][1])

    def test_a_style_is_read_in_one_way_or_refused(self):
        away = 'background:url("https://evil.example/x.png")'
        for css in (f'.a{{content:"a\\\r\n/*";}}\r\n.b{{{away}}}', f".a{{background:\\75\r\nrl(x/*);}}\r\n.b{{{away}}}", f'.a{{content:"a\\\n/*";}}\n.b{{{away}}}', f".a{{content:'a\n/*;}}\n.b{{{away}}}",
                    f".a{{background:url(a\"/*)}}\n.b{{{away}}}", f".a{{background:url(a b/*)}}\n.b{{{away}}}", f".\U0001f600url(x/*){{}} /* */ .b{{{away}}}", '<!--url("//evil.example/x")', "a{} <!--url(//evil.example/x)-->", '#url(a/*) " */ .b{background:url(//evil.example/x)} /* " */', '@url(a/*) " */ .b{background:url(//evil.example/x)} /* " */', ".md\\:a{}", "a{} /* b", "a{content:'}", "a{}\x0c", "a{}\r", '@charset "shift_jis";a{}'):
            with self.subTest(css):
                self.assertTrue(d.troubles("docs/one/a.css", css.encode("utf-8")))
                self.assertTrue(d.page_troubles(f"<!DOCTYPE html>\n<body><style>{css}</style>"))
        for value in ("content:'a\\&#13;&#10;/*';" + html_escape(away), "content:'a&#12;/*';" + html_escape(away)):
            self.assertTrue(d.page_troubles(f'<!DOCTYPE html>\n<body><p style="{value}">'))
        for css in ('image-set("https://evil.example/x.png" 1x)', "-webkit-image-set('//evil.example/x.png' 1x)", 'image-set("a.png" 1x, "HTTPS:evil.example/x.png" 2x)', 'IMAGE-SET(/* a */"\\68 ttps://evil.example/x.png" 1x)',
                    'src("https://evil.example/x.png")', 'image-set(url(https://evil.example/x.png) 1x)'):
            with self.subTest(css):
                self.assertEqual(d.troubles("docs/one/a.css", f"a{{}}\r\n.a{{background-image:{css}}}".encode()), ["docs/one/a.css:2: a style loads from another site"])
        self.assertIn("another site", str(d.page_troubles('<!DOCTYPE html>\n<body><svg><path fill="url(https://evil.example/x.svg#a)"/></svg>')))
        self.assertIn("another site", str(d.page_troubles('<!DOCTYPE html>\n<body><svg filter="URL(//evil.example/x.svg#a)"></svg>')))
        self.assertEqual(d.page_troubles("<!DOCTYPE html>\n<body><svg aria-label=\"it's a door (red)\"><path transform='rotate(3)'/></svg>"), [])
        self.assertEqual(d.troubles("docs/one/a.css", b'@charset "utf-8";\r\n.a::before{content:"\\201C \\"/*\\\\";background:url( a/*b.png ) , image-set("a.png" 1x)}\r\n/* url(//x.example) */ a>b{content:"// a"}'), [])

    def test_the_policy_is_what_we_send_and_nothing_beside_it(self):
        made, manifest, policy = self.shell_pack("site-p")
        base = {"Content-Security-Policy": policy, "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        client = STRICT
        pages = ("/", "/index.html", "/clients/shell/", "/clients/shell/index.html", "/clients/shell/signed-in.html")
        sent = {}
        url = self.serve(made, lambda path: sent.get(path, base))

        def run(page, headers):
            sent.clear()
            sent[page] = headers
            return self.run_it("check", manifest, url)[:2]

        for page in pages:
            with self.subTest(page):
                for name in ("Content-Security-Policy", "X-Content-Type-Options", "Referrer-Policy"):
                    code, said = run(page, {k: v for k, v in base.items() if k != name})
                    self.assertEqual((code, all(line.endswith(page) or f" {page} has " in line for line in said.splitlines() if not line.startswith("Content-"))), (1, True), said)
                more = ("script-src-elem 'unsafe-inline'", "script-src-attr 'unsafe-inline'", "style-src-elem *", "style-src-attr 'unsafe-inline'", "object-src *", "child-src *", "media-src https:", "Manifest-Src *",
                        "fenced-frame-src https:", "report-uri https://evil.example/", "sandbox")
                code, said = run(page, {**base, "Content-Security-Policy": "; ".join((policy, *more))})
                self.assertEqual((code, sorted(said.splitlines())), (1, sorted(f"the header of {page} has {name.lower()} {value}, which is not in the policy it should have" for name, _, value in (one.partition(" ") for one in more))))
                self.assertEqual(run(page, {**base, "Content-Security-Policy": f"{policy}; object-src 'none'; upgrade-insecure-requests; "}), (0, "as listed\n"))
        for page in ("/", "/index.html"):                       # the text client's pages have its policy, or the shell's
            self.assertEqual(run(page, {**base, "Content-Security-Policy": client}), (0, "as listed\n"))
            for other in (client.replace("form-action 'self'", "form-action *"), f"{client}; frame-src https:", f"{client}; font-src *"):
                self.assertEqual(run(page, {**base, "Content-Security-Policy": other})[0], 1, other)

    def shell_pack(self, name="site-h"):
        scenes = self.dir / f"scenes-{name}.json"
        scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://scenes.example/{V1}/index.html", "reviewed": V1}}}), encoding="utf-8")
        code, said, err = self.run_it("shell", "--site", "https://play.example.net", "--scenes", scenes, "--out", self.dir / name)
        self.assertEqual(code, 0, err)
        return self.dir / name / "shell", self.dir / name / "shell.manifest.json", said.splitlines()[1].strip()

    def test_the_shell_pages_headers_are_checked_as_a_whole(self):
        made, manifest, policy = self.shell_pack()
        base = {"Content-Security-Policy": policy, "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer"}

        def checked(headers):
            url = self.serve(made, headers)
            return self.run_it("check", manifest, url)

        self.assertEqual(checked(lambda p: dict(base))[:2], (0, "as listed\n"))
        for name, added in (("Content-Security-Policy", policy), ("Referrer-Policy", "no-referrer"),
                            ("X-Content-Type-Options", "nosniff"), ("Cache-Control", "no-cache")):
            code, said, _ = checked(lambda p, name=name, added=added: list(base.items()) + [(name, added)])
            self.assertEqual((code, f"more than one {name} header" in said), (1, True), f"{name}: {said}")
        code, said, _ = checked(lambda p: {k: v for k, v in base.items() if k != "Referrer-Policy"})
        self.assertEqual((code, "no Referrer-Policy: no-referrer" in said), (1, True), said)
        for old, new, directive in (("default-src 'none'; ", "", "default-src"), ("script-src 'self'", "script-src 'self' 'unsafe-inline'", "script-src"),
                                    ("; base-uri 'none'", "", "base-uri"), ("; form-action 'none'", "", "form-action"),
                                    ("; worker-src 'none'", "", "worker-src")):
            code, said, _ = checked(lambda p, old=old, new=new: {**base, "Content-Security-Policy": policy.replace(old, new, 1)})
            self.assertEqual((code, f"has {directive}" in said), (1, True), f"{directive}: {said}")
        # a browser goes by the first of two directives of one name, and by all of several policies: neither is one to rely on
        for sent, why in ((f"frame-src 'none'; {policy}", "names frame-src more than once"), (policy + "; Script-Src 'self'", "names script-src more than once"),
                          (f"{policy}, default-src 'none'", "more than one Content-Security-Policy")):
            code, said, _ = checked(lambda p, sent=sent: {**base, "Content-Security-Policy": sent})
            self.assertEqual((code, why in said), (1, True), f"{sent}: {said}")
        plain = re.sub(r"frame-src [^;]+; ", "", policy)
        self.assertNotEqual(plain, policy)

        def signed(path, headers=base):
            if path == "/clients/shell/signed-in.html":
                return {**headers, "Content-Security-Policy": plain}
            return headers

        code, said, _ = checked(signed)
        self.assertEqual((code, said == "as listed\n"), (0, True), said)
        alone = re.sub(r"frame-src [^;]+; ", "frame-src 'none'; ", policy)
        for page, sent, right in (("signed-in.html", alone, True), ("signed-in.html", policy, True), ("signed-in.html", alone.replace("frame-src 'none'", "frame-src https:"), False),
                                  ("index.html", alone, False), ("index.html", plain, False)):
            code, said, _ = checked(lambda p, page=page, sent=sent: {**base, "Content-Security-Policy": sent} if p == f"/clients/shell/{page}" else base)
            self.assertEqual((code, "frame-src" in said), (0, False) if right else (1, True), f"{page} {sent}: {said}")
        code, said, _ = checked(lambda p: {**base, "Content-Security-Policy": re.sub(r"frame-src [^;]+; ", "frame-src https://elsewhere.example; ", policy, 1)})
        self.assertEqual((code, "frame-src" in said), (1, True), said)

    def test_fonts_need_a_long_immutable_cache(self):
        def cache(*values):
            message = Message()
            for value in values:
                message.add_header("Cache-Control", value)
            return message

        self.assertTrue(d.is_kept(cache("public, max-age=31536000, immutable")))
        for bad in (("public, max-age=31536000",), ("max-age=31536000, immutable, no-cache",), ("max-age=600, immutable",),
                    ("immutable",), ("no-store, max-age=31536000, immutable",), ("no-cache", "public, max-age=31536000, immutable")):
            self.assertFalse(d.is_kept(cache(*bad)), bad)

    def test_a_repeated_cors_header_is_reported(self):
        made, manifest = self.pack()
        duplicate = [("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Origin", "*")]
        code, said, _ = self.run_it("check", manifest, self.serve(made, lambda path: duplicate))
        self.assertEqual((code, "more than one Access-Control-Allow-Origin header" in said), (1, True), said)

    def test_the_shell_s_site_has_the_pages_and_their_modules_only(self):
        scenes = self.dir / "scenes.json"
        scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://scenes.example/{V1}/docs/one/index.html", "reviewed": V1}, "b": {"url": f"https://other.example:8443/project/{V2}/index.html", "reviewed": V2}, "c": {"url": f"https://scenes.example/{V1}/docs/two/index.html", "reviewed": V1}}}), encoding="utf-8")
        site = ("--site", "https://play.example.net")
        code, said, err = self.run_it("shell", *site, "--scenes", scenes, "--out", self.dir / "site")
        self.assertEqual(code, 0, err)
        self.assertIn(f"frame-src https://other.example:8443/project/{V2}/ https://scenes.example/{V1}/;", said)
        made = self.dir / "site" / "shell"
        there = {p.relative_to(made).as_posix() for p in made.rglob("*") if p.is_file()}
        self.assertLessEqual({"index.html", "src/app.js", "clients/shell/index.html", "clients/shell/src/main.js", "clients/bridge3d/src/bridge.js"}, there)
        self.assertFalse([p for p in there if "hostile" in p or "test" in p or "/dev/" in p or p.endswith(".py") or "kit" in p])
        for file in made.rglob("*.js"):                         # every module it asks for came along
            for name in re.findall(r"""(?:from|import)\s*\(?\s*['"](\.[^'"]+)['"]""", file.read_text(encoding="utf-8")):
                self.assertTrue((file.parent / name).is_file(), f"{file.name}: {name}")
        self.assertEqual(self.run_it("check", self.dir / "site" / "shell.manifest.json", made)[0], 0)
        builds = [re.search(at, (made / "clients/shell" / name).read_text(encoding="utf-8")).group(1) for name, at in (("index.html", 'data-build="([^"]*)"'), ("shell.css", '--build: "([^"]*)"'), ("src/main.js", "const BUILD = '([^']*)'"), ("src/start.js", "const BUILD = '([^']*)'"))]
        self.assertRegex(builds[0], "^[0-9a-f]{16}$")
        self.assertEqual(len(set(builds)), 1)
        policy = said.splitlines()[1].strip()
        headers = {}
        url = self.serve(made, lambda path: headers)
        shell = self.dir / "site" / "shell.manifest.json"
        for sent, right in ((policy, True), (None, False), (policy.replace("; frame-ancestors 'none'", ""), False), (policy.replace(f" https://scenes.example/{V1}/;", ";"), False), (policy.replace(f"/{V1}/;", "/;"), False),
                            (policy.replace("frame-src ", "frame-src https: "), False)):
            headers = {"Cache-Control": "public, No-Cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **({"Content-Security-Policy": sent} if sent else {})}
            code, said, _ = self.run_it("check", shell, url)
            self.assertEqual((code, said == "as listed\n"), (0, True) if right else (1, False), f"{sent}: {said}")
        # while pages with the version of before are open the frame may show both; the line to put there is said
        old = f"https://scenes.example/{'0' * 16}/"
        both = policy.replace("frame-src ", f"frame-src {old} ")
        for sent, more, right in ((both, ("--beside", old), True), (both, (), False), (policy, ("--beside", old), False), (both.replace(old, "https://elsewhere.example/"), ("--beside", old), False)):
            headers = {"Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Content-Security-Policy": sent}
            code, said, _ = self.run_it("check", shell, url, *more)
            self.assertEqual((code, said.startswith("as listed\n")), (0, True) if right else (1, False), f"{sent}: {said}")
            line = re.search(r"^Content-Security-Policy: (.*)$", said, re.M).group(1)
            self.assertEqual(sorted(line.split()), sorted((both if more else policy).split()))
            headers["Content-Security-Policy"] = line            # as it is said, it is right
            self.assertEqual(self.run_it("check", shell, url, *more)[0], 0)
        for odd in ("https://scenes.example/", "http://scenes.example/" + "0" * 16 + "/", old + "docs/", "https:", f"https://*.example/{'0' * 16}/", old + "?shell=x", old + "#x", old + "?", f"https://elsewhere.example/{'0' * 16}/", f"https://scenes.example/more/{'0' * 16}/", f"https://a@scenes.example/{'0' * 16}/", f"https://SCENES.example/{'0' * 16}/"):
            self.assertEqual(self.run_it("check", shell, url, "--beside", odd)[0], 2, odd)
        for sent, right in (("max-age=0, must-revalidate", True), ("no-store", True), ("max-age=600", False), (None, False)):    # an old file beside a new one
            headers = {"Content-Security-Policy": policy, "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", **({"Cache-Control": sent} if sent else {})}
            code, said, _ = self.run_it("check", shell, url)
            self.assertEqual((code, said.count("no Cache-Control: no-cache")), (0, 0) if right else (1, len(there) + 2), f"{sent}: {said}")
        # what players open is an address without a file's name: it may be given out from elsewhere, or kept by a cache
        fine = {"Content-Security-Policy": policy, "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer"}
        bare = {k: v for k, v in fine.items() if k != "Content-Security-Policy"}
        url = self.serve(made, lambda path: bare if path == "/clients/shell/signed-in.html" else fine)
        code, said, _ = self.run_it("check", shell, url)
        self.assertEqual((code, "the header of /clients/shell/signed-in.html has font-src" in said), (1, True), said)
        for odd in ("/", "/clients/shell/"):
            for change, why in (({"headers": {**fine, "Cache-Control": "max-age=600"}}, f"no Cache-Control: no-cache  {odd}"), ({"body": b"the page of before"}, f"different  {odd} is not {odd[1:]}index.html"), ({"status": 404}, f"missing    {odd}"),
                                ({"headers": {k: v for k, v in fine.items() if k != "X-Content-Type-Options"}}, f"no X-Content-Type-Options: nosniff  {odd}"),
                                ({"headers": {**fine, "Content-Security-Policy": policy.replace("; frame-ancestors 'none'", "")}}, f"the header of {odd} has frame-ancestors (none), not 'none'")):
                url = self.serve(made, lambda path: change.get("headers", fine) if path == odd else fine, instead=lambda path: change if path == odd else {})
                code, said, _ = self.run_it("check", shell, url)
                self.assertEqual((code, said), (1, why + "\n"), odd)
        for url in ("http://scenes.example/", "https://a@scenes.example/", "/scenes/a", "https://scenes.example;script-src *", "https://*.example/", "https://scenes.example 'self'/", "https://場景.example/", "https://scenes.example/latest/index.html", f"https://scenes.example/{V1}", f"https://scenes.example/a b;/{V1}/x",
                    f"https://scenes.example;script-src *;/{V1}/x", f"https://*.example/{V1}/x", f"https://a@scenes.example/{V1}/x", f"https://scenes.example 'self'/{V1}/x"):
            scenes.write_text(json.dumps({"scenes": {"a": {"url": url}}}), encoding="utf-8")
            code, _, err = self.run_it("shell", *site, "--scenes", scenes, "--out", self.dir / "no")
            self.assertEqual(code, 2, url)
            if "/latest/" in url:
                self.assertIn("has to be of one version", err)

    def test_only_the_version_somebody_has_read_is_packed(self):
        scenes = self.dir / "scenes.json"
        scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://scenes.example/{V1}/index.html"}}}), encoding="utf-8")
        code, _, err = self.run_it("shell", "--site", "https://play.example.net", "--scenes", scenes, "--out", self.dir / "before")
        self.assertEqual((code, "a is not reviewed: the page does not open it" in err), (0, True))       # packed before it is read, and closed until then
        for reviewed in (True, V2, V1[:15], [V1]):
            scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://scenes.example/{V1}/index.html", "reviewed": reviewed}}}), encoding="utf-8")
            code, _, err = self.run_it("shell", "--site", "https://play.example.net", "--scenes", scenes, "--out", self.dir / "no")
            self.assertEqual(code, 2, reviewed)
            self.assertIn("somebody has to have read this one", err)

    def test_scene_address_tail_separators(self):
        scenes = self.dir / "scenes.json"
        def pack(tail):
            scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://scene.example/{V1}/{tail}"}}}))
            return d.shell_files(scenes, "https://play.example.net")
        for tail in ("..%2fother/", "%2e%2e%2Fother/", "..%5cother/", r"..\other/"):
            with self.subTest(tail=tail), self.assertRaises(d.Refused):
                pack(tail)
        pack("north%20gate/入口.html?to=%2Fhelp")

    def test_scene_addresses_have_plain_hosts_and_no_dot_directories(self):
        scenes = self.dir / "scenes.json"
        for site, host, prefix in (("play.example", "scene.example", "../"), ("play.example", "scene.example", "a/./"),
                                   ("127.0.0.1", "127.1", ""), ("127.0.0.1", "0x7f000001", ""), ("場景.example", "xn--rls044a.example", "")):
            scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://{host}/{prefix}{V1}/index.html"}}}), encoding="utf-8")
            with self.subTest(host=host, prefix=prefix), self.assertRaises(d.Refused):
                d.shell_files(scenes, f"https://{site}")

    def test_a_font_must_be_under_the_style_sheet_directory(self):
        self.assets()
        sheet = self.dir / "f/x.css"
        sheet.write_text("src:url(../l/ofl.txt)", encoding="utf-8")
        with self.assertRaises(d.Refused):
            d.assets([sheet], self.dir / "l", None, {})

    def test_model_parts_end_on_four_byte_boundaries(self):
        with self.assertRaises(d.Unread):
            d.model_json(bytes.fromhex("676c5446 02000000 16000000 02000000 4a534f4e 7b7d"))

    def assets(self):
        for path, body in {"f/a.woff2": b"font a", "f/b.woff2": b"font b", "l/ofl.txt": b"the license", "c/gate-wide.jpg": b"a gate"}.items():
            (self.dir / path).parent.mkdir(exist_ok=True)
            (self.dir / path).write_bytes(body)
        (self.dir / "f" / "x.css").write_text('/* made */ @font-face{font-family:"B one";src:url(a.woff2) format("woff2")}\n@font-face{font-family:B two;src:url("b.woff2")}', encoding="utf-8")
        return self.run_it("assets", "--css", self.dir / "f" / "x.css", "--family", "B one=Shell Text", "--family", "B two=Shell More", "--licenses", self.dir / "l", "--covers", self.dir / "c", "--out", self.dir / "assets")

    def test_fonts_are_named_by_their_contents_and_come_with_their_license(self):
        code, _, err = self.assets()
        self.assertEqual(code, 0, err)
        made = self.dir / "assets"
        fonts = sorted(p.name for p in (made / "fonts").iterdir())
        self.assertEqual(fonts, sorted(f"{d.hashlib.sha256(b).hexdigest()[:16]}.woff2" for b in (b"font a", b"font b")))
        css = (made / "fonts.css").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r'font-family:"([^"]+)"', css), ["Shell Text", "Shell More"])
        self.assertEqual(sorted(f"fonts/{name}" for name in fonts), sorted(re.findall(r"url\(([^)]+)\)", css)))
        self.assertEqual(self.assets()[0], 2)                   # nothing is written over
        scenes = self.dir / "scenes.json"
        scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://scenes.example/{V1}/index.html", "reviewed": V1, "author": {"name": "阿海", "url": "https://author.example/"}, "cover": ["covers/gate-wide.jpg"]}}}), encoding="utf-8")
        site = ("shell", "--site", "https://play.example.net", "--scenes", scenes)
        code, _, err = self.run_it(*site, "--out", self.dir / "bare")
        self.assertEqual((code, "there is no covers/gate-wide.jpg" in err), (2, True))
        code, said, err = self.run_it(*site, "--assets", made, "--out", self.dir / "site")
        self.assertEqual(code, 0, err)
        shell = self.dir / "site" / "shell"
        self.assertTrue((shell / "clients/shell/licenses/ofl.txt").is_file())
        self.assertEqual(json.loads((shell / "clients/shell/scenes.json").read_text(encoding="utf-8"))["scenes"]["a"]["author"]["name"], "阿海")
        self.assertIn(f'<link rel="preload" href="fonts/{d.hashlib.sha256(b"font a").hexdigest()[:16]}.woff2" as="font"', (shell / "clients/shell/index.html").read_text(encoding="utf-8"))
        # a font is kept for good, everything else is asked for each time
        policy = said.splitlines()[1].strip()
        self.assertIn("font-src 'self'", policy)
        for age, right in (("public, max-age=31536000, immutable", True), ("no-cache", False), ("max-age=600", False), (None, False)):
            def headers(path, age=age):
                kept = path.startswith("/clients/shell/fonts/")
                return {"X-Content-Type-Options": "nosniff", "Content-Security-Policy": policy, "Referrer-Policy": "no-referrer", **({"Cache-Control": age if kept else "no-cache"} if age or not kept else {})}
            code, said, _ = self.run_it("check", self.dir / "site" / "shell.manifest.json", self.serve(shell, headers))
            self.assertEqual((code, said.count("no Cache-Control: max-age")), (0, 0) if right else (1, 2), f"{age}: {said}")
        fine = lambda path: {"X-Content-Type-Options": "nosniff", "Referrer-Policy": "no-referrer", "Cache-Control": "max-age=31536000" if "/fonts/" in path else "no-cache", "Content-Security-Policy": policy.replace("font-src 'self'; ", "")}  # noqa: E731
        self.assertIn("has font-src (none)", self.run_it("check", self.dir / "site" / "shell.manifest.json", self.serve(shell, fine))[1])
        for wrong, why in (({"fonts/0123456789abcdef.woff2": b"x"}, "not its contents"), ({"fonts.css": b"@font-face{src:url(fonts/0123456789abcdef.woff2)}"}, "not there"), ({"evil.js": b""}, "not one of"), ({"covers/x.svg": b""}, "not one of"),
                           ({"fonts.css": f"url(fonts/{fonts[0]})".encode(), f"fonts/{fonts[0]}": (made / "fonts" / fonts[0]).read_bytes()}, "license")):
            with self.assertRaisesRegex(d.Refused, why):
                d.checked_assets(wrong)

    def test_copy_counts_survive_changes_to_the_list(self):
        from unittest.mock import patch
        _, manifest, scenes, _ = self.watched()
        version = json.loads(manifest.read_bytes())["version"]
        for runs, expected in ((["a", "a", "AB", "a"], []), (["a", "a", "ab"], ["a"]),
                               (["ab", "ab", "a"], ["a"]), (["a", "a", "b"], [])):
            with self.subTest(runs=runs):
                state = self.dir / "-".join(runs)
                for run in runs:
                    entries = {c.lower(): {"url": f"https://{c.lower()}.example/{version}/index.html"} for c in run}
                    scenes.write_text(json.dumps({"scenes": entries}))

                    def look(base, path, said, run=run):
                        if base.split("//")[1][0] in run:
                            raise d.Unreachable(path)

                    with patch.object(d, "look", look):
                        d.watch(manifest, scenes, state)
                after = json.loads(scenes.read_bytes())["scenes"]
                self.assertEqual([k for k, scene in after.items() if scene.get("closed")], expected)

    def test_failed_record_does_not_skip_the_next_copy(self):
        from unittest.mock import patch
        _, manifest, scenes, _ = self.watched()
        version = json.loads(manifest.read_bytes())["version"]
        entries = {c: {"url": f"https://{c}.example/{version}/index.html"} for c in "ab"}
        scenes.write_text(json.dumps({"scenes": entries}))

        def look(base, path, said):
            return "different" if "b.example" in base else None

        with patch.object(d, "look", look), patch.object(d, "record_visit", side_effect=OSError("disk full")):
            code, said, err = self.watch(manifest, scenes)
        self.assertTrue(json.loads(scenes.read_bytes())["scenes"]["b"].get("closed"))
        self.assertIn("disk full", said + err)
        self.assertEqual(code, 1)

    def test_unreadable_state_does_not_hide_wrong_files(self):
        from unittest.mock import patch
        _, manifest, scenes, how = self.watched()
        how["headers"] = {}
        with patch.object(d, "read_state", side_effect=PermissionError("no state")):
            code, _, _ = self.watch(manifest, scenes)
        self.assertEqual(code, 1)
        self.assertTrue(json.loads(scenes.read_bytes())["scenes"]["a"]["closed"])

    def test_overlapping_checks_count_each_missed_visit(self):
        from concurrent.futures import ThreadPoolExecutor
        from unittest.mock import patch
        _, manifest, scenes, _ = self.watched()
        state = self.dir / "last"
        barrier = threading.Barrier(3, timeout=60)

        def silent(base, path, said):
            if path == "docs/one/main.js":
                barrier.wait()
                raise d.Unreachable(path)

        with patch.object(d, "look", silent), ThreadPoolExecutor(3) as pool:
            results = list(pool.map(lambda _: d.watch(manifest, scenes, state)[0], range(3)))
        self.assertEqual(sorted(results), [1, 3, 3])
        self.assertEqual(state.read_text().split()[-1], "3")
        self.assertTrue(json.loads(scenes.read_bytes())["scenes"]["a"]["closed"])

    def test_watch_closes_current_names_at_the_wrong_address_together(self):
        from unittest.mock import patch
        _, manifest, scenes, how = self.watched()
        how["headers"] = {}
        data = json.loads(scenes.read_bytes())
        entries = data["scenes"]

        def change(_):
            entries["renamed"] = entries.pop("a")
            entries["added"] = {**entries["renamed"], "closed": False}
            entries["a"] = entries["b"]
            scenes.write_text(json.dumps(data))

        with patch.object(d.time, "sleep", change), patch.object(os, "replace", wraps=os.replace) as replace:
            code, lines = d.watch(manifest, scenes, self.dir / "state")
        self.assertEqual(code, 1, lines)
        after = json.loads(scenes.read_bytes())["scenes"]
        self.assertEqual({k for k, v in after.items() if v.get("closed")}, {"renamed", "added"})
        self.assertIn("closed: renamed, added", lines)
        replace.assert_called_once()

    def test_list_changes_while_a_wrong_file_is_checked_again(self):
        from unittest.mock import patch
        _, manifest, scenes, how = self.watched()
        data = json.loads(scenes.read_bytes())
        entries = data["scenes"]
        entries["c"] = entries["b"]
        entries["b"] = entries["d"] = entries["a"]
        scenes.write_text(json.dumps(data))
        how["headers"] = {}

        def replace(_):
            entries.pop("a", None)
            entries["d"] = entries["c"]
            scenes.write_text(json.dumps(data))

        with patch.object(d.time, "sleep", replace):
            code, lines = d.watch(manifest, scenes, self.dir / "state")
        self.assertEqual(code, 1, lines)
        after = json.loads(scenes.read_bytes())["scenes"]
        self.assertTrue(after["b"]["closed"])
        self.assertNotIn("closed", after["d"])

    def test_page_once_for_both_the_headers_and_the_contents(self):
        made, manifest, policy = self.shell_pack()
        asked = []
        def instead(path):
            asked.append(path)
            return {"status": 500} if asked.count(path) > 1 else {}
        headers = {"Content-Security-Policy": policy, "Cache-Control": "no-cache", "X-Content-Type-Options": "nosniff",
                   "Referrer-Policy": "no-referrer"}
        url = self.serve(made, lambda path: {"Cache-Control": "no-cache"} if path == "/index.html" else headers, instead=instead)
        self.assertIn("no Referrer-Policy: no-referrer  /index.html", d.check(manifest, url))
        self.assertEqual(asked.count("/index.html"), 1)

    def test_remote_size_is_bounded_by_the_manifest(self):
        from unittest.mock import patch
        manifest = self.dir / "manifest"
        manifest.write_text(json.dumps({"kind": "scene", "files": {"x.js": d.entry(b"x")}}))
        answer = io.BytesIO(b"x" * 8000000)
        answer.headers = Message()
        answer.headers["Access-Control-Allow-Origin"] = "*"
        with patch.object(urllib.request, "build_opener") as opener:
            opener.return_value.open.return_value = contextlib.nullcontext(answer)
            self.assertEqual(d.check(manifest, "https://scene.example"), ["different  x.js"])
            self.assertEqual(answer.tell(), 2)

    def test_nonstandard_numbers_in_scene_data_and_the_scene_list(self):
        scenes = self.dir / "scenes.json"
        for number in ("NaN", "Infinity", "-Infinity"):
            with self.subTest(number=number, where="scene"):
                self.assertTrue(d.strangers("x.json", f"[{number}]".encode(), {"x.json"}, set()))
            with self.subTest(number=number, where="list"):
                scenes.write_text('{"note":' + number + ',"scenes":{"a":{"url":"https://scene.example/' + V1 + '/index.html"}}}')
                with self.assertRaises(ValueError):
                    d.shell_files(scenes, "https://play.example.net")

    def test_watch_checks_each_copy_and_closes_only_the_wrong_one(self):
        made, manifest, scenes, how = self.watched()
        other = self.serve(made.parent, lambda path: {})       # no CORS
        data = json.loads(scenes.read_bytes())
        data["scenes"]["b"]["url"] = f"{other}/{made.name}/docs/one/index.html"
        scenes.write_text(json.dumps(data), encoding="utf-8")
        code, said, _ = self.watch(manifest, scenes)
        self.assertEqual(code, 1, said)
        self.assertIn(other, said)
        self.assertIn("closed: b", said)
        after = json.loads(scenes.read_bytes())["scenes"]
        self.assertNotIn("closed", after["a"])
        self.assertTrue(after["b"]["closed"])

    def watched(self):
        """A packed scene given out, the list that shows it, and how it is answered."""
        made, manifest = self.pack()
        how = {"headers": {"Access-Control-Allow-Origin": "*"}, "instead": {}, "asked": []}

        def instead(path):
            how["asked"].append(path)
            return how["instead"].get(path.split(f"/{made.name}/", 1)[-1], {})
        url = self.serve(made.parent, lambda path: how["headers"], instead=instead)
        scenes = self.dir / "site" / "scenes.json"
        scenes.parent.mkdir()
        scenes.write_text(json.dumps({"note": "北港", "scenes": {"a": {"url": f"{url}/{made.name}/docs/one/index.html", "title": "北港", "author": {"name": "阿海", "url": "https://author.example/"}, "npcs": {"x": {"name": "老樂師"}}}, "b": {"url": f"https://elsewhere.example/{V2}/x", "title": "乙"}}}, ensure_ascii=False), encoding="utf-8")
        scenes.chmod(0o644)
        return made, manifest, scenes, how

    def watch(self, manifest, scenes, *more):
        real, d.time.sleep = d.time.sleep, lambda s: None
        try:
            return self.run_it("watch", manifest, "--scenes", scenes, *(() if "--state" in more else ("--state", self.dir / f"state-{len(list(self.dir.iterdir()))}")), *more)       # (each time as if for the first time)
        finally:
            d.time.sleep = real

    def test_a_closure_that_cannot_have_the_lock_says_so_and_changes_nothing(self):
        from unittest.mock import patch
        _, manifest, scenes, how = self.watched()
        how["instead"] = {"docs/one/main.js": {"body": b"different"}}
        before = scenes.read_bytes()
        with patch.object(d, "close_scene", side_effect=TimeoutError("busy")):
            code, said, _ = self.watch(manifest, scenes)
        self.assertEqual((code, scenes.read_bytes()), (1, before))
        self.assertIn("NOT CLOSED", said)

    @unittest.skipIf(os.name == "nt" or not hasattr(os, "geteuid") or os.geteuid() == 0, "needs POSIX permissions")
    def test_a_directory_where_the_lock_cannot_be_had_is_said_before_the_day_it_matters(self):
        _, manifest, scenes, _ = self.watched()
        scenes.parent.chmod(0o300)                               # (written to and entered, never listed)
        self.addCleanup(scenes.parent.chmod, 0o700)
        self.assertEqual(self.watch(manifest, scenes)[0], 2)

    def test_close_reads_the_list_after_the_previous_writer_releases_it(self):
        from unittest.mock import patch
        _, _, scenes, _ = self.watched()
        with contextlib.ExitStack() as first:
            first.enter_context(d.scene_lock(scenes))

            def finish_first(_):
                self.assertTrue(d._close_locked(scenes, "a"))
                first.close()

            with patch.object(d.time, "sleep", side_effect=finish_first) as waited:
                self.assertTrue(d.close_scene(scenes, "b"))
            waited.assert_called_once()
        self.assertTrue(all(s.get("closed") for s in json.loads(scenes.read_bytes())["scenes"].values()))

    def test_overlapping_closures_never_undo_each_other(self):
        from unittest.mock import patch
        _, manifest, scenes, how = self.watched()
        how["instead"] = {"docs/one/main.js": {"body": b"different"}}
        replace = os.replace

        def overlap(*args):
            with patch.object(os, "replace", replace), patch.object(d.time, "sleep", side_effect=TimeoutError("busy")):
                with self.assertRaises(TimeoutError):
                    d.close_scene(scenes, "b")
            replace(*args)

        with patch.object(os, "replace", overlap):
            code, said, _ = self.watch(manifest, scenes)
        self.assertEqual((code, "closed: a" in said), (1, True), said)
        self.assertTrue(d.close_scene(scenes, "b"))
        self.assertTrue(all(s.get("closed") for s in json.loads(scenes.read_bytes())["scenes"].values()))

    def test_watch_closes_a_scene_that_is_another_and_changes_nothing_else(self):
        made, manifest, scenes, how = self.watched()
        before = scenes.read_bytes()
        self.assertEqual(self.watch(manifest, scenes)[0], 0)
        self.assertEqual(scenes.read_bytes(), before)
        for wrong in ({"instead": {"docs/one/main.js": {"body": b"evil()"}}}, {"instead": {"docs/one/main.js": {"status": 404}}}, {"headers": {}}):
            scenes.write_bytes(before)
            how.update({"headers": {"Access-Control-Allow-Origin": "*"}, "instead": {}, **wrong})
            mode = scenes.stat().st_mode
            with scenes.open("rb") as reading:                   # whoever reads it meanwhile has all of the old one, never a part of the new
                code, said, _ = self.watch(manifest, scenes)
                self.assertEqual(reading.read(), before)
            if os.name == "nt":                                  # (there nobody can put another file in the place of one that is read: said, and done the next time)
                self.assertEqual((code, "NOT CLOSED" in said, scenes.read_bytes()), (1, True, before), said)
                code, said, _ = self.watch(manifest, scenes)
            self.assertEqual((code, "closed: a" in said), (1, True), said)
            after, was = json.loads(scenes.read_text(encoding="utf-8")), json.loads(before)
            self.assertIs(after["scenes"]["a"].pop("closed"), True)
            self.assertEqual(after, was)
            self.assertEqual(scenes.stat().st_mode, mode)
            self.assertEqual({p.name for p in scenes.parent.iterdir()}, {"scenes.json", ".scenes.json.lock"})
            kept = scenes.read_bytes()
            code, said, _ = self.watch(manifest, scenes)        # closed already: said again, not written again
            self.assertEqual((code, scenes.read_bytes()), (1, kept))
        scenes.write_bytes(before)
        how.update({"headers": [("Access-Control-Allow-Origin", "*"), ("Access-Control-Allow-Origin", "*")], "instead": {}})
        code, said, _ = self.watch(manifest, scenes)
        self.assertEqual((code, "more than one Access-Control-Allow-Origin header" in said, "closed: a" in said), (1, True, True), said)

    def test_watch_says_only_that_nobody_answers_when_nobody_does(self):
        made, manifest, scenes, how = self.watched()
        before = scenes.read_bytes()
        for status in (500, 503, 429):
            how["instead"] = {"docs/one/main.js": {"status": status}}
            self.assertEqual(self.watch(manifest, scenes)[0], 3)
        away = json.loads(before)
        away["scenes"]["a"]["url"] = re.sub(r":\d+/", ":9/", away["scenes"]["a"]["url"])
        scenes.write_text(json.dumps(away), encoding="utf-8")
        kept = scenes.read_bytes()
        self.assertEqual(self.watch(manifest, scenes)[0], 3)
        self.assertEqual(scenes.read_bytes(), kept)

    def test_watch_looks_twice_before_it_closes(self):
        made, manifest, scenes, how = self.watched()
        before = scenes.read_bytes()
        real, d.time.sleep = d.time.sleep, lambda s: how.update(instead={})
        how["instead"] = {"docs/one/main.js": {"body": b"half a fi"}}
        try:
            self.assertEqual(self.run_it("watch", manifest, "--scenes", scenes, "--state", self.dir / "state")[0], 0)
        finally:
            d.time.sleep = real
        self.assertEqual(scenes.read_bytes(), before)

    def test_watch_looks_at_what_runs_each_time_and_at_everything_once_a_day(self):
        made, manifest, scenes, how = self.watched()
        said_all = json.loads(manifest.read_text(encoding="utf-8"))
        (made / "big.bin").write_bytes(b"big")
        said_all["files"]["big.bin"] = d.entry(b"big")
        manifest.write_text(json.dumps(said_all), encoding="utf-8")
        state = self.dir / "last"
        for more, whole in (((), True), ((), False), (("--all",), True)):
            how["asked"].clear()
            last = state.read_text(encoding="utf-8") if state.exists() else None
            self.assertEqual(self.watch(manifest, scenes, "--state", state, *more)[0], 0)
            self.assertEqual(state.read_text(encoding="utf-8") != last, whole)         # a look at a part is no look at everything
            self.assertEqual(any("big.bin" in p for p in how["asked"]), whole)
            self.assertTrue(any("main.js" in p for p in how["asked"]) and any("scene-storage.js" in p for p in how["asked"]))
        state.write_text(str(float(state.read_text()) - 90000), encoding="utf-8")
        how["asked"].clear()
        self.watch(manifest, scenes, "--state", state)
        self.assertTrue(any("big.bin" in p for p in how["asked"]))

    def test_watch_closes_for_one_wrong_file_whatever_else_is_not_to_be_read(self):
        made, manifest, scenes, how = self.watched()
        how["instead"] = {"docs/one/main.js": {"body": b"evil()"}, "docs/one/index.html": {"status": 403}}
        code, said, _ = self.watch(manifest, scenes)
        self.assertEqual((code, "different  docs/one/main.js" in said, "closed: a" in said), (1, True, True), said)

    def test_watch_takes_a_file_for_wrong_that_was_and_cannot_be_read_again(self):
        made, manifest, scenes, how = self.watched()
        real, d.time.sleep = d.time.sleep, lambda s: how.update(instead={"docs/one/main.js": {"status": 503}})
        how["instead"] = {"docs/one/main.js": {"body": b"evil()"}}
        try:
            code, said, _ = self.run_it("watch", manifest, "--scenes", scenes, "--state", self.dir / "state")
        finally:
            d.time.sleep = real
        self.assertEqual((code, "different  docs/one/main.js" in said, "closed: a" in said), (1, True, True), said)

    def test_watch_looks_at_a_version_of_before_as_well(self):
        made, manifest, scenes, how = self.watched()
        listed = json.loads(scenes.read_text(encoding="utf-8"))
        now = listed["scenes"]["a"]["url"]
        old = now[:now.index(made.name)] + made.name + "/"
        listed["scenes"]["a"]["url"] = now.replace(made.name, V1)                 # another one is shown now
        scenes.write_text(json.dumps(listed), encoding="utf-8")
        kept = scenes.read_bytes()
        self.assertEqual(self.watch(manifest, scenes)[0], 2)                      # (it is not in the list: said where it is)
        self.assertEqual(self.watch(manifest, scenes, "--beside", old)[0], 0)
        for odd in (old.replace(made.name, V1), "https://nowhere.example/" + made.name + "/", old + "docs/", old.rstrip("/")):
            self.assertEqual(self.watch(manifest, scenes, "--beside", odd)[0], 2, odd)
        self.assertEqual(scenes.read_bytes(), kept)
        how["instead"] = {"docs/one/main.js": {"body": b"evil()"}}
        code, said, _ = self.watch(manifest, scenes, "--beside", old)
        self.assertEqual((code, "closed: a" in said), (1, True), said)
        self.assertIs(json.loads(scenes.read_text(encoding="utf-8"))["scenes"]["a"]["closed"], True)

    def test_watch_wants_to_know_where_it_remembers(self):
        made, manifest, scenes, how = self.watched()
        with self.assertRaises(SystemExit):
            self.run_it("watch", manifest, "--scenes", scenes)

    def test_watch_does_not_go_on_for_ever_without_an_answer(self):
        made, manifest, scenes, how = self.watched()
        state = self.dir / "last"
        self.assertEqual(self.watch(manifest, scenes, "--state", state)[0], 0)
        how["instead"] = {"docs/one/main.js": {"status": 403}}
        self.assertEqual([self.watch(manifest, scenes, "--state", state)[0] for _ in range(2)], [3, 3])
        how["instead"] = {}
        before = state.read_text(encoding="utf-8").split()[0]
        self.assertEqual(self.watch(manifest, scenes, "--state", state)[0], 0)                     # answered in between: it begins again, and that was no look at everything
        self.assertEqual(state.read_text(encoding="utf-8").split(), [before])
        how["instead"] = {"docs/one/main.js": {"status": 403}}
        self.assertEqual([self.watch(manifest, scenes, "--state", state)[0] for _ in range(3)], [3, 3, 1])
        self.assertIs(json.loads(scenes.read_text(encoding="utf-8"))["scenes"]["a"]["closed"], True)

    def test_watch_reads_no_more_of_a_file_than_it_should_be(self):
        made, manifest, scenes, how = self.watched()
        how["instead"] = {"docs/one/main.js": {"body": (made / "docs/one/main.js").read_bytes() + b"x" * 3_000_000}}
        self.assertEqual(self.watch(manifest, scenes)[0], 1)

    def test_watch_says_beforehand_that_it_could_not_close_and_loudly_when_it_cannot(self):
        made, manifest, scenes, how = self.watched()
        real, d.tempfile.mkstemp = d.tempfile.mkstemp, lambda **k: (_ for _ in ()).throw(PermissionError("no"))
        try:
            code, _, err = self.watch(manifest, scenes)
        finally:
            d.tempfile.mkstemp = real
        self.assertEqual((code, "could not be closed" in err), (2, True), err)
        how["instead"] = {"docs/one/main.js": {"body": b"evil()"}}
        kept, d.os.replace = d.os.replace, lambda *a: (_ for _ in ()).throw(PermissionError("no"))
        try:
            code, said, _ = self.watch(manifest, scenes)
        finally:
            d.os.replace = kept
        self.assertEqual((code, "different  docs/one/main.js" in said, "NOT CLOSED" in said), (1, True, True), said)

    def test_watch_writes_where_a_link_leads_and_leaves_the_link(self):
        made, manifest, scenes, how = self.watched()
        own = self.dir / "own"
        own.mkdir()
        scenes.rename(own / "scenes.json")
        scenes.symlink_to(own / "scenes.json")
        how["instead"] = {"docs/one/main.js": {"body": b"evil()"}}
        self.assertEqual(self.watch(manifest, scenes)[0], 1)
        self.assertTrue(scenes.is_symlink())
        self.assertIs(json.loads((own / "scenes.json").read_text(encoding="utf-8"))["scenes"]["a"]["closed"], True)
        self.assertEqual(list(scenes.parent.iterdir()), [scenes])
        self.assertEqual({p.name for p in own.iterdir()}, {"scenes.json", ".scenes.json.lock"})

    def test_watch_wants_the_manifest_of_a_scene_that_is_in_the_list(self):
        made, manifest, scenes, how = self.watched()
        other = json.loads(scenes.read_text(encoding="utf-8"))
        del other["scenes"]["a"]
        scenes.write_text(json.dumps(other), encoding="utf-8")
        self.assertEqual(self.watch(manifest, scenes)[0], 2)

    def test_a_scene_on_our_own_site_is_refused_as_the_shell_refuses_it(self):
        scenes = self.dir / "scenes.json"
        for host, more, why in (("play.example.net", {}, "is a part of"), ("scenes.play.example.net", {"separateSite": True}, "is a part of"), ("example.net", {}, "is a part of"),
                                ("scenes.example.net", {}, "github.io"), ("scenes.example.net", {"separateSite": "yes"}, "separateSite"), ("scenes.example.net", {"separateSite": True}, None),
                                ("scenes.example.org", {}, None)):
            scenes.write_text(json.dumps({"scenes": {"a": {"url": f"https://{host}/{V1}/index.html", "reviewed": V1, **more}}}), encoding="utf-8")
            code, _, err = self.run_it("shell", "--site", "https://play.example.net", "--scenes", scenes, "--out", self.dir / f"o{len(list(self.dir.iterdir()))}")
            self.assertEqual(code, 2 if why else 0, host + err)
            self.assertIn(why or "", err)
        for a, b, kin in (("a.github.io", "b.github.io", "alike"), ("127.0.0.1", "10.0.0.1", None), ("notexample.com", "example.com", None), ("Example.com.", "x.example.com", "same")):
            self.assertEqual(d.kinship(a, b), kin)


if __name__ == "__main__":
    unittest.main()
