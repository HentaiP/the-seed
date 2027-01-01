#!/usr/bin/env python3
"""The two sites of a 3D scene on your own machine: the shell with the player API, and the scenes, on another origin.
Python standard library only.

    python3 clients/bridge3d/dev/serve.py --docs DOCS --scenes SCENES.json [--play fake | --play http://127.0.0.1:8791]
        [--port 8790] [--scene-port 8792]

The shell's site, http://127.0.0.1:PORT:

  /                          the text web client (sign-in ends here; characters are made here)
  /clients/shell/?scene=ID   the shell page, and /clients/bridge3d/src/..., /clients/web/... the modules it uses
  /clients/shell/scenes.json SCENES.json, with `{scenes}` written as the address of the other site
  /play/...                  the player API: the fake of clients/web/dev in this process, or a seed-server (reverse proxy;
                             Origin, Cookie and streams pass as they are)

The scenes' site, http://localhost:SCENE_PORT/SECRET, which knows nothing of players. SECRET is another one each time it
starts: with CORS open, any web page you visit meanwhile could read your unpublished scenes if it knew where they are.

  /docs/...                  DOCS, a static site with the scenes
  /vendor/three/...          an unpacked three package, with --three DIR (build/, examples/jsm/)
  /scene-storage.js          with --rewrite
  /hostile/...               with --hostile: the scene of clients/shell/dev/hostile, which tries what it must not be able to

They have different names and ports on purpose: a browser takes them for two sites, as they have to be when deployed. A
scene is never served on the shell's site.

A scene runs in a frame without an origin, so its files are asked for from "null" and need CORS: the scenes' site sends
Access-Control-Allow-Origin: * with everything, as a deployment has to.

--three also points a page's import map at that copy, so nothing is loaded from elsewhere. An inline import map is a
script, so 'self' refuses it: with --rewrite the files are sent with their bare `three` imports already written as paths
and the page without its import map, and with the storage the frame does not have (clients/shell/kit/scene-storage.js):
what clients/shell/tools/deploy_files.py does for a deployment. --csp is the policy of the scenes' site:

  none     no policy (a static host such as a pages site)
  scene    what a scene needs (SCENE_CSP below)

The shell's site always sends its own: SHELL_CSP for the shell page, the text client's (its README) for everything else.

For the fake: --speaking makes the character a turn speaks to answer with a line, --zone ID=NAME (repeatable, in order)
names its zones, and --return-path PATH (repeatable) is a page a sign-in may end on. This is a development aid: no TLS, no
cache, one machine.

Each answers only requests addressed to it by its own name (Host 127.0.0.1 or localhost, with its port) and, for /play,
sent by its own pages (Origin): a page of another site whose name was pointed at 127.0.0.1 gets nothing.
"""

from __future__ import annotations

import argparse
import gzip
import http.client
import mimetypes
import re
import secrets
import socket
import sys
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, unquote, urlsplit

sys.dont_write_bytecode = True
HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))
from read_js import Unread, rewrite_imports, text_of  # noqa: E402

CLIENTS = HERE.parents[1]
WEB = CLIENTS / "web"
SHELL = CLIENTS / "shell"
STRICT = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
          "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
#: What a scene with compressed models needs beyond STRICT: 'wasm-unsafe-eval' (three's meshopt decoder is WebAssembly),
#: connect-src blob: (GLTFLoader reads a model's embedded textures through blob: URLs) and img-src data: (its WebP test),
#: media-src (audio files), font-src (its own fonts), style-src 'unsafe-inline' (style attributes and injected style elements in scene code).
#: img-src blob: is the same textures in browsers where the loader uses <img>.
SCENE_CSP = ("default-src 'none'; script-src 'self' 'wasm-unsafe-eval'; style-src 'self' 'unsafe-inline'; "
             "img-src 'self' data: blob:; connect-src 'self' blob:; media-src 'self'; font-src 'self'; worker-src 'none'; frame-src 'none'; "
             "form-action 'none'; base-uri 'none'; webrtc 'block'")


def scene_csp(at: str | None = None) -> str:
    """SCENE_CSP, for scenes that are given out below the address `at`. The shell's frame has no origin, and there WebKit (every
    browser of an iPhone) takes no address for 'self' when a file is asked for with fetch: models, skies and sounds did not
    come. Written out it does. This allows nothing more: 'self' is the whole of that site in the other browsers."""
    return SCENE_CSP.replace("connect-src 'self'", f"connect-src 'self' {at}") if at else SCENE_CSP


#: The shell page: as strict as the text client, and one frame, of the scenes' site, from a path of it.
SHELL_CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; font-src 'self'; img-src 'self'; connect-src 'self'; frame-src {scenes}; "
             "worker-src 'none'; form-action 'none'; base-uri 'none'; frame-ancestors 'none'")
POLICIES = {"none": None, "scene": SCENE_CSP}
TYPES = {".js": "text/javascript; charset=utf-8", ".mjs": "text/javascript; charset=utf-8",
         ".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".json": "application/json; charset=utf-8",
         ".glb": "model/gltf-binary", ".wasm": "application/wasm", ".hdr": "application/octet-stream",
         ".webp": "image/webp", ".jpg": "image/jpeg", ".mp3": "audio/mpeg", ".ogg": "audio/ogg", ".woff2": "font/woff2"}
TEXT = {".js", ".mjs", ".html", ".css", ".json", ".svg", ".txt"}
THREE_URL = re.compile(r"https://[a-z.]+/(?:npm/)?three@[0-9.]+/")
IMPORT_MAP = re.compile(r'''<script\b(?=[^<>]*?\stype\s*=\s*["']?importmap["'\s>])[^<>]*>''', re.I)
SCRIPT_END = re.compile(r"</script\s*>", re.I)
HOP = {"connection", "keep-alive", "transfer-encoding", "te", "trailer", "upgrade", "proxy-authorization", "server", "date"}
HOSTS = ("127.0.0.1", "localhost")
MAX_BODY = 64 * 1024                        # more than any /play request; the play server has its own, smaller limit
READ_SECONDS = 15                           # how long a client may take over its request
#: a sign-in comes back from another site: some browsers then say `Origin: null` (RFC-0004 §2.3)
SIGN_IN = ("/play/v1/auth/login", "/play/v1/auth/callback")
PRESENCE = "/play/v1/presence"              # a WebSocket (play.presence of a seed-server)
PLAYERS = [("user-a", "以「Aria」（玩家 A）登入"), ("user-b", "以「阿樹」（玩家 B）登入")]


def with_storage(page: str, src: str, before: str = "") -> str:
    """A scene's page with the storage script (and `before` it, more for the head) ahead of everything it loads."""
    # Right after the doctype, whatever is in the page: a browser puts it in the head, and nothing can come before it (a
    # comment, or something that looks like <head>, could be mistaken for the place)
    at = re.match(r"\ufeff?\s*<!doctype html[^<>]*>", page, re.I)
    if not at:
        raise ValueError("a page has to begin with <!DOCTYPE html>")
    end = at.end()
    return f'{page[:end]}\n{before}<script src="{src}"></script>{page[end:]}'


def without_import_map(page: str) -> str:
    out, at = [], 0
    while (begin := IMPORT_MAP.search(page, at)) and (end := SCRIPT_END.search(page, begin.end())):
        out.append(page[at:begin.start()])
        at = end.end()
    return "".join([*out, page[at:]])


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "Bridge3dDev/1"
    timeout = READ_SECONDS
    site: "Site"

    def log_message(self, fmt, *args):
        if not self.site.quiet:
            super().log_message(fmt, *args)

    def log_request(self, code="-", size="-"):                 # no query string: a callback's holds its code
        self.log_message("%s %s %s", self.command, urlsplit(self.path).path, code)

    def do_GET(self):
        self.route()

    do_HEAD = do_POST = do_DELETE = do_PUT = do_OPTIONS = do_GET

    def refusal(self, path) -> tuple[int, bytes] | None:
        """Why a request is not answered at all: before any route, any file and any byte of its body."""
        hosts, origins = self.headers.get_all("Host") or [], self.headers.get_all("Origin") or []
        lengths = self.headers.get_all("Content-Length") or []
        if len(hosts) != 1 or hosts[0].lower() not in self.site.hosts:
            return 421, b"not this server's name\n"
        if origins and (len(origins) != 1 or origins[0] not in self.site.origins) and not self.site.shared \
                and not (origins == ["null"] and self.command == "GET" and path in SIGN_IN):
            return 403, b"not this server's page\n"
        if self.headers.get("Transfer-Encoding") is not None:
            return 400, b"Transfer-Encoding is not accepted\n"
        if len(lengths) > 1 or (lengths and not re.fullmatch(r"[0-9]{1,18}", lengths[0])):
            return 400, b"bad Content-Length\n"
        if lengths and int(lengths[0]) > MAX_BODY:
            return 413, b"too large\n"
        return None

    def route(self):
        path = urlsplit(self.path).path
        self.csp = self.site.policy(unquote(path))
        try:
            if refused := self.refusal(path):
                self.close_connection = True                    # whatever follows it was not read
                self.answer(*refused, headers=[("Connection", "close")])
            elif self.site.play and path == PRESENCE and "websocket" in (self.headers.get("Upgrade") or "").lower():
                if self.command != "GET" or int(self.headers.get("Content-Length", "0")):
                    self.close_connection = True
                    self.answer(405 if self.command != "GET" else 400, b"expected a GET without a body\n",
                                headers=[("Connection", "close")])
                else:
                    self.tunnel()
            elif self.site.play and (path.startswith("/play/") or path == "/__fake_discord"):
                self.proxy()
            elif self.command not in ("GET", "HEAD"):
                self.close_connection = True                    # its body was not read
                self.answer(405, b"method not allowed\n", headers=[("Connection", "close")])
            elif self.headers.get("Service-Worker") is not None:
                self.answer(403, b"no service worker\n")
            elif self.site.play and path == "/__sign_in":
                self.sign_in()
            else:
                self.static(unquote(path))
        except (BrokenPipeError, ConnectionResetError, TimeoutError):
            self.close_connection = True
        finally:
            self.connection.settimeout(self.timeout)            # for the next request on this connection

    def finish(self):
        """The end of a connection. What was sent and not read (a refused request's body) is taken in after our end is closed: closed over it,
        the connection is cut, and on some systems the answer with it."""
        super().finish()
        try:
            self.connection.shutdown(socket.SHUT_WR)
            self.connection.settimeout(1)
            left = 16 * MAX_BODY
            while left > 0 and (got := self.connection.recv(65536)):
                left -= len(got)
        except OSError:
            pass                                                 # gone, or silent

    def answer(self, status, body: bytes, kind="text/plain; charset=utf-8", headers=()):
        self.connection.settimeout(None)                        # the limit is on reading a request, not on a large file
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store" if status != 200 else "no-cache")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if self.csp:
            self.send_header("Content-Security-Policy", self.csp)
        if self.site.shared:
            self.send_header("Access-Control-Allow-Origin", "*")
        for key, value in headers:
            self.send_header(key, value)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    # files -----------------------------------------------------------------------------------------------
    def static(self, path):
        found = self.site.find(path)
        if found is None:
            self.answer(404, b"not found\n")
            return
        if isinstance(found, str):
            query = urlsplit(self.path).query
            self.answer(301, b"", headers=[("Location", found + (f"?{query}" if query else ""))])
            return
        packed = "gzip" in (self.headers.get("Accept-Encoding") or "") and found.suffix in TEXT
        try:
            body = self.site.load(found, packed)
        except ValueError as failure:                           # a page or a program that could not be made ready
            self.answer(500, f"{found.name}: {failure}\n".encode())
            return
        kind = TYPES.get(found.suffix) or mimetypes.guess_type(found.name)[0] or "application/octet-stream"
        self.answer(200, body, kind, [("Content-Encoding", "gzip"), ("Vary", "Accept-Encoding")] if packed else ())

    def sign_in(self):
        """The page a scripted seed-server's sign-in goes to instead of Discord."""
        state = quote((parse_qs(urlsplit(self.path).query).get("state") or [""])[0])
        items = "".join(f'<li><a class="btn btn-block" href="/play/v1/auth/callback?code={code}&amp;state={state}">{label}</a></li>'
                        for code, label in PLAYERS)
        page = ('<!doctype html><html lang="zh-Hant" data-theme="dark"><head><meta charset="utf-8"><title>本機登入</title>'
                '<link rel="stylesheet" href="/styles.css"></head><body><main class="view view-center"><div class="card card-narrow">'
                f'<h1>本機登入</h1><p class="hint">代替 Discord 的本機頁面。</p><ul class="plain-list">{items}</ul></div></main></body></html>')
        self.answer(200, page.encode(), TYPES[".html"])

    # the player API --------------------------------------------------------------------------------------
    def proxy(self):
        """Pass the request to the play server and its answer back as it arrives. Origin and Host are not touched."""
        self.close_connection = True
        size = int(self.headers.get("Content-Length") or 0)
        body = self.rfile.read(size) if size else None          # a client too slow over it: TimeoutError, the end
        if body is not None and len(body) < size:
            return
        host, port = self.site.play
        upstream = http.client.HTTPConnection(host, port, timeout=300)
        try:
            try:
                upstream.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
                for key, value in self.headers.items():
                    if key.lower() not in HOP and key.lower() != "x-forwarded-for":
                        upstream.putheader(key, value)
                upstream.putheader("X-Forwarded-For", self.client_address[0])
                upstream.putheader("Connection", "close")
                upstream.endheaders(body)
                answer = upstream.getresponse()
            except (OSError, http.client.HTTPException):
                self.answer(502, b"the play server does not answer\n")
                return
            self.connection.settimeout(None)                    # a stream lasts as long as it lasts
            self.send_response(answer.status)
            for key, value in answer.getheaders():
                if key.lower() not in HOP:
                    self.send_header(key, value)
            self.send_header("Connection", "close")
            self.end_headers()
            while chunk := answer.read1(65536):
                self.wfile.write(chunk)
                self.wfile.flush()
        except (http.client.HTTPException, OSError):
            pass                                                 # cut on either side: the client sees the end
        finally:
            upstream.close()


    @staticmethod
    def upgrade_reply(upstream):
        """Read one bounded header block, preserving any first frame received with it."""
        deadline = time.monotonic() + READ_SECONDS
        data = bytearray()
        while b"\r\n\r\n" not in data:
            left = deadline - time.monotonic()
            if left <= 0 or len(data) >= 65536:
                raise OSError("incomplete upgrade")
            upstream.settimeout(left)
            part = upstream.recv(4096)
            if not part:
                raise OSError("no upgrade answer")
            data.extend(part)
        header = data.partition(b"\r\n\r\n")[0]
        lines = header.decode("latin-1").split("\r\n")
        status = re.fullmatch(r"HTTP/1\.[01] ([1-5][0-9]{2})(?: .*)?", lines[0])
        if not status or len(header) > 65536:
            raise OSError("bad upgrade response")
        code = int(status[1])
        headers = {}
        for line in lines[1:]:
            key, sep, value = line.partition(":")
            if not sep or not key or key.strip() != key or "\r" in value or "\n" in value:
                raise OSError("bad upgrade header")
            headers.setdefault(key.lower(), []).append(value.strip().lower())
        if code != 101:
            retry = headers.get("retry-after", [""])[0]
            return code if code >= 400 else 502, [("Retry-After", retry)] if re.fullmatch("[0-9]+", retry) else []
        if headers.get("upgrade") != ["websocket"] or "upgrade" not in [
                w.strip() for v in headers.get("connection", []) for w in v.split(",")]:
            raise OSError("missing upgrade confirmation")
        return 101, data

    def tunnel(self):
        """A WebSocket: the request as it came, and from then on the bytes of both sides."""
        self.close_connection = True
        try:
            upstream = socket.create_connection(self.site.play, timeout=READ_SECONDS)
        except OSError:
            self.answer(502, b"the play server does not answer\n")
            return
        with upstream:
            lines = [f"GET {PRESENCE} HTTP/1.1", *(f"{k}: {v}" for k, v in self.headers.items() if k.lower() != "x-forwarded-for"),
                     f"X-Forwarded-For: {self.client_address[0]}"]
            try:
                upstream.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("latin-1"))
                status, answer = self.upgrade_reply(upstream)
            except OSError:
                self.answer(502, b"no WebSocket response\n")
                return
            if status != 101:
                self.answer(status, b"upgrade declined\n", headers=answer)
                return
            self.connection.sendall(answer)
            self.connection.settimeout(None)
            upstream.settimeout(None)

            def pump(there, back):
                try:
                    while data := there.recv(65536):
                        back.sendall(data)
                except OSError:
                    pass
                finally:
                    for side in (there, back):                  # either side's end is the other's
                        try:
                            side.shutdown(socket.SHUT_RDWR)
                        except OSError:
                            pass
            answers = threading.Thread(target=pump, args=(upstream, self.connection), daemon=True)
            answers.start()
            pump(self.connection, upstream)
            answers.join()


class Site:
    """What one of the two sites serves: files below its roots, and with `play` the player API."""

    def __init__(self, roots, *, play: tuple[str, int] | None = None, files=None, three: Path | None = None, policy=lambda path: None,
                 rewrite=False, quiet=False, shared=False, below=""):
        self.below = below                                      # the path everything is under
        self.roots = [(prefix, Path(root).resolve()) for prefix, root in roots]
        self.play, self.files, self.policy, self.rewrite, self.quiet = play, files or {}, policy, rewrite, quiet
        self.shared = shared                                    # for pages of any origin, and of none: nothing private is here
        self.three = three.resolve() if three else None
        if self.three:
            self.roots.append((f"{below}/vendor/three/", self.three))
        self.hosts: set[str] = set()                            # what this server is called (`listen_as`)
        self.origins: set[str] = set()
        self.written: dict = {}                                 # file → what is done to it before it is sent
        self.loaded: dict = {}                                  # (file, packed) → which one of it, and what is sent

    def listen_as(self, port: int):
        self.hosts |= {f"{host}:{port}" for host in HOSTS}
        self.origins |= {f"http://{host}" for host in self.hosts}

    def find(self, path: str) -> Path | str | None:
        """The file of a path, a path to redirect to (a directory without its slash), or None."""
        if path in self.files:
            return self.files[path]
        for prefix, root in self.roots:
            if not path.startswith(prefix) or "\\" in path or "\x00" in path:
                continue
            parts = path[len(prefix):].split("/")
            if any(p.startswith(".") for p in parts):           # no parent, no hidden file
                return None
            target = (root / "/".join(parts)).resolve()
            if target.is_dir() and target.is_relative_to(root):
                if not path.endswith("/"):
                    return quote(path) + "/"
                target = (target / "index.html").resolve()
            # the file that will be read, links followed: nothing outside the root
            return target if target.is_relative_to(root) and target.is_file() else None
        return None

    def load(self, file: Path, packed: bool) -> bytes:
        """What is sent of a file. Kept until it is another one: of each file the last, however often it is changed."""
        now = file.stat()
        now = (now.st_mtime_ns, now.st_size, now.st_ino)
        kept = self.loaded.get((file, packed))
        if kept is None or kept[0] != now:
            self.loaded[file, packed] = kept = (now, self._load(file, packed))
        return kept[1]

    def _load(self, file: Path, packed: bool) -> bytes:
        body = file.read_bytes()
        if file in self.written:
            body = self.written[file](body)
        try:
            if self.three and file.suffix == ".html":
                text = text_of(body)
                text = (with_storage(without_import_map(text), f"{self.below}/scene-storage.js") if self.rewrite
                        else THREE_URL.sub(f"{self.below}/vendor/three/", text))
                body = text.encode("utf-8")
            elif self.rewrite and file.suffix in (".js", ".mjs") and WEB not in file.parents:
                body = rewrite_imports(text_of(body), f"{self.below}/vendor/three").encode("utf-8")
        except Unread as failure:                               # as deploy_files.py refuses it
            line = body.decode("utf-8", "replace").count("\n", 0, failure.at) + 1
            raise ValueError(f"line {line}: {failure}") from None
        return gzip.compress(body, 6, mtime=0) if packed else body


def speaking_fake(zones, speaking, **options):
    """The web client's fake play server on a free port: with these zones, and characters that answer."""
    sys.path.insert(0, str(WEB / "dev"))
    import fake_play_server as fake
    if zones:
        fake.ZONES.clear()
        fake.ZONES.update({zid: {"name": name, "open": True, "intro": f"{name}（本機假伺服器）。", "quests": ["與這裡的人說說話"],
                                 "suggestions": ["看看四周", "向附近的人打聽消息"]} for zid, name in zones})
        fake.ZONE_ORDER[:] = list(fake.ZONES)
        fake.START_ZONE = fake.ZONE_ORDER[0]
    server = fake.make_server(port=0, **options)
    server.quiet = True
    server.hosts = set()                                        # the site it is behind (`make_sites`): asked for by no other name
    if speaking:
        plain = server.world.narrate

        def narrate(turn, player):
            said = re.fullmatch(r"我對(.{1,40}?)說：「.*」", turn.action, re.S)
            if not said:
                return plain(turn, player)
            who = said.group(1)
            turn.lines = [(who, f"我聽見了。這是第 {turn.seq} 次有人這樣問。"), (who, "（本機假伺服器的示範台詞。）")]
            text = (f"{who}停下手邊的事，轉過頭來看你。\n\n四周的聲音像是遠了一些。"
                    + "".join(f"\n\n{who}：「{line}」" for _, line in turn.lines) + "\n\n你可以：看看四周／道謝後離開")
            return re.findall(r".{1,24}", text, re.S)            # small pieces, cut anywhere: as hard as it gets

        server.world.narrate = narrate
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def listen(site: Site, port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), type("Bound", (Handler,), {"site": site}))
    server.daemon_threads = True
    site.listen_as(server.server_address[1])
    return server


def make_sites(port=8790, scene_port=8792, *, docs: Path, scenes: Path, play: tuple[str, int], fake=None, three: Path | None = None,
               csp: str | None = None, rewrite=False, hostile=False, quiet=False, secret: str | None = None, assets: Path | None = None, looks: dict[str, Path] | None = None) -> tuple[ThreadingHTTPServer, ThreadingHTTPServer]:
    """(the shell's server, the scenes' server), not started. `fake`: the fake play server behind the shell's, which then
    answers to that site's names only. `secret`: the path the scenes are below (another one each time, when not given)."""
    below = f"/{secret or secrets.token_urlsafe(12)}"
    roots = [(f"{below}/docs/", docs)] + ([(f"{below}/hostile/", SHELL / "dev" / "hostile")] if hostile else [])
    there = listen(Site(roots, three=three, policy=lambda path: scene_csp(there.scenes_at + "/") if csp == SCENE_CSP else csp, rewrite=rewrite, quiet=quiet, shared=True, below=below,
                        files={f"{below}/scene-storage.js": SHELL / "kit" / "scene-storage.js"}), scene_port)
    origin = f"http://localhost:{there.server_address[1]}"
    shell_csp = SHELL_CSP.format(scenes=f"{origin}{below}/")
    files = {"/": WEB / "index.html", "/index.html": WEB / "index.html", "/styles.css": WEB / "styles.css",
             "/clients/web/styles.css": WEB / "styles.css", "/clients/shell/": SHELL / "index.html",
             "/clients/shell/shell.css": SHELL / "shell.css", "/clients/shell/window.css": SHELL / "window.css", "/clients/shell/signed-in.html": SHELL / "signed-in.html",
             "/clients/shell/fonts.css": (assets / "fonts.css" if assets and (assets / "fonts.css").is_file() else SHELL / "fonts.css").resolve(),
             "/clients/shell/scenes.json": scenes.resolve(),
             **{f"/clients/shell/looks/{name}/look.css": sheet.resolve() for name, sheet in (looks or {}).items()}}
    site = Site([("/src/", WEB / "src"), ("/clients/web/src/", WEB / "src"), ("/clients/bridge3d/src/", CLIENTS / "bridge3d" / "src"),
                 ("/clients/shell/src/", SHELL / "src"), *((f"/clients/shell/{d}/", assets / d) for d in ("fonts", "covers", "licenses") if assets),
                 *((f"/clients/shell/looks/{name}/", sheet.resolve().parent) for name, sheet in (looks or {}).items())], play=play, files=files, quiet=quiet,
                policy=lambda path: shell_csp if path in ("/clients/shell/", "/clients/shell/signed-in.html") else STRICT)
    site.written[scenes.resolve()] = lambda body: body.replace(b"{scenes}", (origin + below).encode())
    here = listen(site, port)
    there.scenes_at = origin + below
    if fake is not None:
        fake.hosts |= site.hosts
    return here, there


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="The shell with the player API, and the scenes on another local origin.")
    ap.add_argument("--docs", type=Path, required=True, help="the static site with the scenes, served at /docs/ of the scenes' site")
    ap.add_argument("--scenes", type=Path, required=True, help="the shell's list of scenes (clients/shell/scenes.example.json)")
    ap.add_argument("--scene-port", type=int, default=8792)
    ap.add_argument("--hostile", action="store_true", help="also serve the hostile test scene, at /hostile/")
    ap.add_argument("--play", default="fake", help="'fake', or the address of a seed-server (http://127.0.0.1:8791)")
    ap.add_argument("--port", type=int, default=8790)
    ap.add_argument("--three", type=Path, help="an unpacked three package to serve instead of the CDN")
    ap.add_argument("--csp", default="none", metavar="|".join(POLICIES), help="the policy sent (or a policy written out)")
    ap.add_argument("--rewrite", action="store_true", help="write bare three imports as paths and drop the import map (needs --three)")
    ap.add_argument("--speaking", action="store_true", help="fake: the character spoken to answers")
    ap.add_argument("--zone", action="append", default=[], metavar="ID=NAME", help="fake: its zones, in order")
    ap.add_argument("--speed", type=float, default=1.0, help="fake: multiply its delays")
    ap.add_argument("--queue", type=int, default=1, help="fake: pretended turns ahead of each turn")
    ap.add_argument("--consent", action="store_true", help="fake: ask about the use of the player's data")
    ap.add_argument("--linger", type=float, default=0.0, metavar="SECONDS", help="fake: the model call of a cancelled turn goes on this long")
    ap.add_argument("--direct", action="append", default=[], metavar="ID", help="fake: a zone everyone can come to, ahead of their own way")
    ap.add_argument("--return-path", action="append", default=[], metavar="PATH", help="fake: a page a sign-in may end on")
    ap.add_argument("--assets", type=Path, help="fonts, pictures of the doors and licenses for the shell (deploy_files.py assets)")
    ap.add_argument("--look", action="append", default=[], metavar="NAME=SHEET.css", help="a look a scene of the list asks for (`appearance`; deploy_files.py shell --look)")
    ap.add_argument("--quiet", action="store_true")
    args = ap.parse_args(argv)
    if args.rewrite and not args.three:
        ap.error("--rewrite needs --three")
    if args.csp not in POLICIES and "-src " not in args.csp:
        ap.error(f"--csp is one of {', '.join(POLICIES)}, or a policy written out")
    if not args.docs.is_dir():
        ap.error("--docs is not a directory")
    if not args.scenes.is_file():
        ap.error("--scenes is not a file")
    fake = None
    if args.play == "fake":
        zones = [tuple(z.split("=", 1)) for z in args.zone]
        if any(len(z) != 2 for z in zones):
            ap.error("--zone is ID=NAME")
        fake = speaking_fake(zones, args.speaking, speed=args.speed, phantoms=args.queue, return_paths=args.return_path, consent=args.consent, open_zones=args.direct, linger=args.linger)
        play = ("127.0.0.1", fake.server_address[1])
    else:
        url = urlsplit(args.play)
        if url.scheme != "http" or url.hostname not in ("127.0.0.1", "localhost") or not url.port:
            ap.error("--play is 'fake' or a local http://127.0.0.1:PORT")
        play = (url.hostname, url.port)
    server, there = make_sites(args.port, args.scene_port, docs=args.docs, scenes=args.scenes, play=play, fake=fake, three=args.three,
                               csp=POLICIES.get(args.csp, args.csp), rewrite=args.rewrite, hostile=args.hostile, quiet=args.quiet, assets=args.assets,
                               looks={name: Path(sheet) for name, _, sheet in (one.partition("=") for one in args.look)})
    threading.Thread(target=there.serve_forever, daemon=True).start()
    print(f"open http://127.0.0.1:{server.server_address[1]}/ (text client) and /clients/shell/?scene=ID; scenes: "
          f"{there.scenes_at}/; play: {args.play}; csp: {args.csp}", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()
        there.server_close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
