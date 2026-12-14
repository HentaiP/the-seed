"""The seed-server: MCP over HTTP for one trusted pack root, on the standard library's HTTP server.

Routes:

    POST   /mcp        JSON-RPC (one message, or a batch in a 2025-03-26 session) -> application/json, or 202 for none
    DELETE /mcp        ends the session named by Mcp-Session-Id
    GET    /mcp        405: this server opens no event stream
    GET    /health     200 "ok" when the pack root audits cleanly (strict), else 503 "fail"; nothing else is said
    /play, /assets     501: reserved for APIs that are still open RFCs

Everything but /health needs `Authorization: Bearer <token>` (401 otherwise, compared in constant time), and a request
that carries an Origin header is refused (403) unless that origin was allowed: a page in a browser cannot reach the
server through a rebound host name. The JSON-RPC itself is `theseed.mcp`'s, the same code the stdio transport runs: one
`SeedTools` (the roots opened and pinned once, at startup) serves every session, and each session (Mcp-Session-Id,
handed out with the result of initialize) is a `SeedServer.over(tools)` of its own, so for the same requests the
answers are byte for byte what `seed-mcp` writes on stdout. A request that is not initialize needs its session's id
(400 without it, 404 for one that is unknown or ended) and, when it sends MCP-Protocol-Version, the version the session
negotiated (400 otherwise).

Framing: a request's end is never in doubt. A Transfer-Encoding of any kind is refused (411), and so is more than one
Content-Length or one that is not ASCII digits (400); a body is refused where a route that takes none would answer
(GET or HEAD /health, DELETE /mcp: 400); and every answer that may leave bytes of the request unread (any error)
closes the connection, so they are never read as another request.

Limits: the body is read only when its Content-Length is within `max_body_bytes` (411 without one, 413 above it); at most
`max_concurrency` requests are worked on at once (503 with Retry-After beyond that); a request that runs longer than
`request_timeout_seconds` is answered with a JSON-RPC error and 504 (its work goes on to its end, still holding its slot,
and is bounded by the tools' own budgets); a client gets `read_timeout_seconds` to send its request; at most
`max_connections` connections and `max_sessions` sessions are held. The server listens on 127.0.0.1 unless told
otherwise. SIGTERM, SIGINT, SIGHUP and Ctrl+Break stop it: no new request is taken, the ones running finish, and it
exits with 128 + the signal.
"""

from __future__ import annotations

import concurrent.futures
import http.server
import json
import re
import secrets
import signal
import socket
import sys
import threading
import time
from dataclasses import dataclass, field

from theseed.core.text import safe_line
from theseed.fs import SaveRoot
from theseed.mcp.stdio import OPTIONAL_ID_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, SeedServer, encode_message, rpc_error
from theseed.mcp.tools import SeedTools, StartupError
from theseed.pack import audit

from . import token as tokens
from .settings import Settings, build_parser, from_args

MCP_PATH = "/mcp"
HEALTH_PATH = "/health"
RESERVED = {"/play": "the play API (sessions, turns, cancelling) is an open RFC; see rfcs/",
            "/assets": "the asset catalogue and its sources are an open RFC; see rfcs/"}
STOP_SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK")
LENGTH_RE = re.compile(r"\A[0-9]{1,15}\Z")         # a Content-Length: ASCII digits, nothing else (int() takes more)
BODYLESS = {(HEALTH_PATH, "GET"), (HEALTH_PATH, "HEAD"), (MCP_PATH, "DELETE")}     # served without reading a body
TEXT = "text/plain; charset=utf-8"
JSON = "application/json"


class Health:
    """Whether the pack root audits cleanly (strict): checked at most once per `ttl` seconds, one check at a time."""

    def __init__(self, tools: SeedTools, ttl: float):
        self.tools, self.ttl = tools, ttl
        self.lock = threading.Lock()
        self.checked_at: float | None = None
        self.ok = False

    def check(self) -> bool:
        with self.lock:
            if self.checked_at is None or time.monotonic() - self.checked_at >= self.ttl:
                try:
                    self.ok = audit(self.tools.pack, strict=True).code == 0
                except Exception:             # whatever the pack provokes, the answer is "fail", never a traceback
                    self.ok = False
                self.checked_at = time.monotonic()
            return self.ok


@dataclass
class Session:
    """One MCP session: its JSON-RPC state, worked on one request at a time."""

    rpc: SeedServer
    used: float = field(default_factory=time.monotonic)
    lock: threading.Lock = field(default_factory=threading.Lock)


class App:
    """What every request of one server shares: the settings, the tools, the token, the sessions and the slots."""

    def __init__(self, settings: Settings, tools: SeedTools, token: str, log=None):
        self.settings, self.tools, self.token = settings, tools, token
        self.log_stream = log if log is not None else sys.stderr
        self.sessions: dict[str, Session] = {}
        self.sessions_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(settings.max_concurrency)
        self.work = concurrent.futures.ThreadPoolExecutor(max_workers=settings.max_concurrency,
                                                          thread_name_prefix="seed-call")
        self.health = Health(tools, settings.health_cache_seconds)
        self.log_lock = threading.Lock()

    def log(self, line: str) -> None:
        with self.log_lock:
            print(f"seed-server: {safe_line(line)}", file=self.log_stream, flush=True)

    def session(self, sid: str) -> Session | None:
        with self.sessions_lock:
            self._expire()
            found = self.sessions.get(sid)
            if found is not None:
                found.used = time.monotonic()
            return found

    def add_session(self, rpc: SeedServer) -> str | None:
        """Keep a new session; its id, or None when `max_sessions` are held already."""
        with self.sessions_lock:
            self._expire()
            if len(self.sessions) >= self.settings.max_sessions:
                return None
            sid = secrets.token_urlsafe(24)
            self.sessions[sid] = Session(rpc)
            return sid

    def end_session(self, sid: str) -> bool:
        with self.sessions_lock:
            return self.sessions.pop(sid, None) is not None

    def _expire(self) -> None:
        idle = time.monotonic() - self.settings.session_idle_seconds
        for sid in [sid for sid, s in self.sessions.items() if s.used < idle and not s.lock.locked()]:
            del self.sessions[sid]

    def close(self) -> None:
        self.work.shutdown(wait=True)
        self.tools.close()


def accepts_json(value: str | None) -> bool:
    """Whether an Accept header allows an application/json answer (no header allows anything)."""
    if value is None:
        return True
    for item in value.split(","):
        kind = item.split(";", 1)[0].strip().lower()
        if kind in ("application/json", "application/*", "*/*"):
            return True
    return False


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "seed-server"
    sys_version = ""
    error_content_type = TEXT
    error_message_format = "%(code)d %(message)s\n"

    @property
    def app(self) -> App:
        return self.server.app

    def setup(self) -> None:
        self.timeout = self.server.app.settings.read_timeout_seconds      # applied to the socket by setup()
        super().setup()

    def log_message(self, format: str, *args) -> None:       # noqa: A002 - the name the base class calls
        self.app.log(f"{self.client_address[0]} {format % args}")

    # ------------------------------------------------------------------ answers

    def reply(self, code: int, body: bytes = b"", *, content_type: str = TEXT, headers: dict | None = None,
              head: bool = False) -> None:
        self.send_response(code)
        if body:
            self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        for key, value in (headers or {}).items():
            self.send_header(key, value)
        if code >= 400:                       # a body that was not read must not be taken for the next request
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        if body and not head:
            self.wfile.write(body)

    def rpc_reply(self, code: int, payload, *, omit_null_id: bool = False, headers: dict | None = None) -> None:
        self.reply(code, encode_message(payload, omit_null_id=omit_null_id), content_type=JSON, headers=headers)

    # ------------------------------------------------------------------ routing

    def do_GET(self) -> None:
        self.route("GET")

    def do_HEAD(self) -> None:
        self.route("HEAD")

    def do_POST(self) -> None:
        self.route("POST")

    def do_DELETE(self) -> None:
        self.route("DELETE")

    def do_PUT(self) -> None:
        self.route("PUT")

    def do_PATCH(self) -> None:
        self.route("PATCH")

    def do_OPTIONS(self) -> None:
        self.route("OPTIONS")

    def framing(self, method: str, path: str) -> int | None:
        """The length of this request's body (0 for none), or None when an answer has been sent instead (and the
        connection is closed by it): a transfer coding of any kind, more than one Content-Length or one that is not
        ASCII digits, or a body on a route that would answer it without reading it (an error closes the connection
        anyway)."""
        if self.headers.get_all("Transfer-Encoding"):
            self.reply(411, b"411 a Content-Length is required: transfer codings are not accepted\n")
            return None
        lengths = [value.strip(" \t") for value in self.headers.get_all("Content-Length") or []]
        if len(lengths) > 1 or (lengths and not LENGTH_RE.match(lengths[0])):
            self.reply(400, b"400 a request has at most one Content-Length, of ASCII digits\n")
            return None
        size = int(lengths[0]) if lengths else 0
        if size and (path, method) in BODYLESS:
            self.reply(400, b"400 this route takes no request body\n")
            return None
        return size

    def route(self, method: str) -> None:
        path = self.path.split("?", 1)[0]
        size = self.framing(method, path)
        if size is None:
            return
        if path == HEALTH_PATH:
            if method not in ("GET", "HEAD"):
                return self.reply(405, b"405 method not allowed\n", headers={"Allow": "GET, HEAD"})
            ok = self.app.health.check()
            return self.reply(200 if ok else 503, b"ok\n" if ok else b"fail\n", head=method == "HEAD")
        if not self.authorized():
            return self.reply(401, b"401 a bearer token is required\n",
                              headers={"WWW-Authenticate": 'Bearer realm="seed-server"'})
        if self.headers.get("Origin") is not None and self.headers.get("Origin") not in self.app.settings.allowed_origins:
            return self.reply(403, b"403 requests from this origin are not allowed\n")
        if path == MCP_PATH:
            if method == "POST":
                return self.post_mcp(size)
            if method == "DELETE":
                return self.delete_session()
            return self.reply(405, b"405 method not allowed: POST JSON-RPC here (this server opens no event stream)\n",
                              headers={"Allow": "POST, DELETE"})
        for prefix, note in RESERVED.items():
            if path == prefix or path.startswith(prefix + "/"):
                return self.reply(501, f"501 not implemented: {note}\n".encode())
        return self.reply(404, b"404 not found\n")

    def authorized(self) -> bool:
        value = self.headers.get("Authorization")
        if value is None:
            return False
        scheme, _, given = value.partition(" ")
        return scheme.lower() == "bearer" and tokens.matches(given.strip(), self.app.token)

    # ------------------------------------------------------------------ the MCP endpoint

    def read_body(self, size: int) -> bytes | None:
        """The request body (`size` bytes, as `framing` read its length) within the limit; None when an answer has
        already been sent instead."""
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != JSON:
            self.reply(415, b"415 the body must be application/json\n")
            return None
        if not accepts_json(self.headers.get("Accept")):
            self.reply(406, b"406 the answer is application/json, which the Accept header does not allow\n")
            return None
        if self.headers.get("Content-Length") is None:
            self.reply(411, b"411 a Content-Length is required\n")
            return None
        if size > self.app.settings.max_body_bytes:
            self.reply(413, f"413 a request may be at most {self.app.settings.max_body_bytes} bytes\n".encode())
            return None
        body = self.rfile.read(size)
        if len(body) < size:
            self.close_connection = True
            return None
        return body

    def post_mcp(self, size: int) -> None:
        body = self.read_body(size)
        if body is None:
            return
        try:
            message = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError, RecursionError):
            message = None
        initialize = isinstance(message, dict) and message.get("method") == "initialize" and "id" in message
        session = None
        if message is None:                    # not JSON at all: the protocol's own parse error, no session needed
            return self.rpc_reply(400, SeedServer.over(self.app.tools).process(body))
        if not initialize:
            sid = self.headers.get("Mcp-Session-Id")
            if sid is None:
                return self.rpc_reply(400, rpc_error(None, -32600, "invalid request: an Mcp-Session-Id header is "
                                                                   "required; send initialize first"))
            session = self.app.session(sid)
            if session is None:
                return self.rpc_reply(404, rpc_error(None, -32600, "invalid request: this session is unknown or has "
                                                                   "ended; send initialize again"))
            version = self.headers.get("MCP-Protocol-Version")
            negotiated = session.rpc.protocol_version
            if version is not None and (version not in SUPPORTED_PROTOCOL_VERSIONS
                                        or (negotiated is not None and version != negotiated)):
                return self.rpc_reply(400, rpc_error(None, -32600, "invalid request: MCP-Protocol-Version is not the "
                                                                   "version this session negotiated"))
        rpc = session.rpc if session is not None else SeedServer.over(self.app.tools)
        if not self.app.slots.acquire(blocking=False):
            return self.reply(503, b"503 busy: too many requests are being worked on; retry\n",
                              headers={"Retry-After": "1"})
        try:
            job = self.app.work.submit(self.process, rpc, session, body)
        except RuntimeError:                     # the server is stopping
            self.app.slots.release()
            return self.reply(503, b"503 the server is stopping\n")
        job.add_done_callback(lambda _: self.app.slots.release())
        try:
            payload = job.result(timeout=self.app.settings.request_timeout_seconds)
        except concurrent.futures.TimeoutError:
            echo = message.get("id") if isinstance(message, dict) else None
            echo = echo if isinstance(echo, (str, int)) and not isinstance(echo, bool) else None
            return self.rpc_reply(504, rpc_error(echo, -32603, f"internal error: the request did not finish within "
                                                               f"{self.app.settings.request_timeout_seconds:g} seconds"))
        omit = rpc.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION
        if payload is None:                      # notifications and responses only
            return self.reply(202)
        headers = None
        if initialize and isinstance(payload, dict) and "result" in payload:
            sid = self.app.add_session(rpc)
            if sid is None:
                return self.reply(503, b"503 busy: too many sessions are held; end one or retry later\n",
                                  headers={"Retry-After": "5"})
            headers = {"Mcp-Session-Id": sid}
        unknowable = isinstance(payload, dict) and "error" in payload and payload.get("id") is None
        self.rpc_reply(400 if unknowable else 200, payload, omit_null_id=omit, headers=headers)

    @staticmethod
    def process(rpc: SeedServer, session: Session | None, body: bytes):
        """One message of one session, the session's requests one at a time: what the stdio transport would answer."""
        if session is None:
            return rpc.process(body)
        with session.lock:
            session.used = time.monotonic()
            return rpc.process(body)

    def delete_session(self) -> None:
        sid = self.headers.get("Mcp-Session-Id")
        if sid is None:
            return self.reply(400, b"400 an Mcp-Session-Id header names the session to end\n")
        if not self.app.end_session(sid):
            return self.reply(404, b"404 this session is unknown or has ended\n")
        self.reply(200)


class Server(http.server.ThreadingHTTPServer):
    """A threading HTTP server that holds at most `max_connections` connections (more are closed at once)."""

    daemon_threads = True

    def __init__(self, app: App):
        self.app = app
        self.connections = threading.BoundedSemaphore(app.settings.max_connections)
        if ":" in app.settings.host:
            self.address_family = socket.AF_INET6
        super().__init__((app.settings.host, app.settings.port), Handler)

    def process_request(self, request, client_address) -> None:
        if not self.connections.acquire(blocking=False):
            self.shutdown_request(request)
            return
        try:
            super().process_request(request, client_address)
        except BaseException:
            self.connections.release()
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self.connections.release()


def start(settings: Settings, log=None) -> tuple[Server, App, bool]:
    """Open the roots and the token, and bind the server (not serving yet): (server, app, whether a token was made).
    The log says where the token is and its fingerprint, never the token. Raises StartupError, OSError or TokenError."""
    tools = SeedTools(settings.root, settings.checkout)
    try:
        with SaveRoot.open(settings.data, create=True) as data:
            token, made = tokens.load_or_create(data)
        app = App(settings, tools, token, log)
        server = Server(app)
    except BaseException:
        tools.close()
        raise
    host, port = server.server_address[:2]
    app.log(f"{'made a new token' if made else 'using the token'} in <data>/{tokens.TOKEN_FILE} "
            f"(fingerprint {tokens.fingerprint(token)})")
    app.log(f"serving MCP at http://{host}:{port}{MCP_PATH} for the pack root {settings.root}")
    return server, app, made


def main(argv: list[str] | None = None) -> int:
    """`seed-server`: serve until a stop signal arrives (exit 128 + it); 2 when it cannot start."""
    args = build_parser().parse_args(argv)
    try:
        settings = from_args(args)
        server, app, made = start(settings)
    except (StartupError, tokens.TokenError, ValueError, OSError) as exc:
        detail = exc.strerror if isinstance(exc, OSError) and exc.strerror else str(exc)
        print(f"seed-server: cannot start: {safe_line(detail)}", file=sys.stderr)
        return 2
    stopped: list[int] = []

    def stop(signum, _frame) -> None:
        if not stopped:
            stopped.append(signum)
            threading.Thread(target=server.shutdown, daemon=True).start()

    for name in STOP_SIGNALS:
        number = getattr(signal, name, None)
        if number is not None:
            try:
                signal.signal(number, stop)
            except (ValueError, OSError):
                pass
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        app.close()
    if stopped:
        app.log(f"stopped by signal {stopped[0]}")
        return 128 + stopped[0]
    return 0
