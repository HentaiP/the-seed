"""The seed-server: MCP over HTTP for one trusted pack root, on the standard library's HTTP server.

Routes:

    POST   /mcp        JSON-RPC (one message, or a batch in a 2025-03-26 session) -> application/json, or 202 for none
    DELETE /mcp        ends the session named by Mcp-Session-Id
    GET    /mcp        405: this server opens no event stream
    GET    /health     200 "ok" when the pack root audits cleanly (strict), else 503 "fail"; nothing else is said but the
                       answer's Age (seconds since that audit) when there is one
    GET    /health/services   (with the token) how the services the players' turns ask went lately, in numbers: 503 while one is failing.
                       Apart from /health, which says whether this server is well: a restart puts no service of others right
    /play, /assets     501: reserved for APIs that are still open RFCs; with `play.enabled`, /play is the play API of
                       RFC-0004 (`theseed_server.play_http`: /play/v1/*, its own cookie sessions, never the token)

Everything but /health (and, when the play API is enabled, /play, which takes the players' session cookies and never
the token) needs `Authorization: Bearer <token>` (401 otherwise, compared in constant time), and a request
that carries an Origin header is refused (403) unless that origin was allowed, on every route and before anything else
is looked at (one exception: a single `Origin: null` on GET /play/v1/auth/login and /play/v1/auth/callback, which a
browser may send after a cross-site redirect, counts as none there, RFC-0004 §2.3): a page in a browser cannot reach the server through a rebound host name. The JSON-RPC itself is `theseed.mcp`'s, the same code the stdio transport runs: one
`SeedTools` (the roots opened and pinned once, at startup) serves every session, and each session (Mcp-Session-Id,
handed out with the result of initialize) is a `SeedServer.over(tools)` of its own (`RpcSession`, which answers a
call that fails unexpectedly as stdio does, without the traceback stdio writes to stderr), so for the same requests
the answers are byte for byte what `seed-mcp` writes on stdout. A request that is not initialize needs its session's id
(400 without it, 404 for one that is unknown or ended) and, when it sends MCP-Protocol-Version, the version the session
negotiated (400 otherwise).

Framing: a request's end is never in doubt. The header block is judged as physical lines while they are read, before
the email-style parser takes them: a line holding a carriage return, a line that is no header (name a token, a colon,
one line of text, not folded), the first one included, and a block that ends at the end of the file without its empty
line are refused (400, the connection closed) before anything is routed or Expect: 100-continue is answered, as is a
request that names no HTTP version (0.9 has no header block); the block is read up to `MAX_HEADER_BYTES` in all (its
empty line too) and never a byte past that: the line that would take it further is refused the same way (431).
Expect: 100-continue is answered only when a body is about to be read, after everything that could refuse the request
(the framing, the origin, the token, the route and its method, the content type, Accept and the length) was judged: a
request refused before then gets its final answer and no 100. A Transfer-Encoding of any kind is refused (411), and so
is more than one Content-Length or one that is not ASCII digits
(400); a body is refused where a route that takes none would answer
(GET or HEAD /health, DELETE /mcp: 400); and every answer that may leave bytes of the request unread (any error)
closes the connection, so they are never read as another request.

The access log says the client's address, the method, the route (/mcp, /health, /play, /assets, or "(other)") and the
status of each request: never the request target as it was sent, whose query or path may carry a token, nor a request
line the server could not parse. A request whose handling raises is answered with a 500 that says nothing of it (or,
when its answer was begun already, its connection is closed), and the log says the route and the exception's type in
one line: never a traceback or the exception's text, either of which may quote the request; what escapes a
connection's handler otherwise is one such line as well.

Limits: the body is read only when its Content-Length is within `max_body_bytes` (411 without one, 413 above it); a
client gets `read_timeout_seconds` to send its whole request, line, headers and body (a deadline, not a time between two
bytes: one that keeps sending a byte now and then is cut off all the same); at most `max_concurrency` requests are worked
on at once (503 with Retry-After beyond that), and the work of one, decoding its JSON (once), answering it and encoding
the answer, is done by one of that many workers, never before one was free; a request that runs longer than
`request_timeout_seconds` is answered with a JSON-RPC error and 504 (its work goes on to its end, still holding its slot,
and is bounded by the tools' own budgets); /health takes a worker for its audit like any request, waits for it at most
`health_timeout_seconds`, and otherwise says the last answer (or "fail" when there is none yet), one audit at a time,
at most every `health_cache_seconds`; at most `max_connections` connections and `max_sessions` sessions are held. The server listens on 127.0.0.1 unless told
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
from dataclasses import dataclass, field, replace

from theseed.core.text import safe_line
from theseed.fs import SaveRoot
from theseed.mcp.stdio import (OPTIONAL_ID_PROTOCOL_VERSION, SUPPORTED_PROTOCOL_VERSIONS, RpcError, SeedServer,
                               encode_message, rpc_error)
from theseed.mcp.tools import SeedTools, StartupError
from theseed.pack import audit

from . import token as tokens
from .settings import Settings, build_parser, from_args

PLAY_PREFIX = "/play"

MCP_PATH = "/mcp"
#: the two sign-in GETs (RFC-0004 §2.3): a browser coming back from a cross-site redirect may send `Origin: null`, taken
#: there as no Origin (each is judged by its state, the state's cookie binding and PKCE); nowhere else
SIGN_IN_PATHS = ("/play/v1/auth/login", "/play/v1/auth/callback")
HEALTH_PATH = "/health"
SERVICES_PATH = "/health/services"        # how the services the players' turns ask went lately: for whoever runs the server, with the token
RESERVED = {"/play": "the play API (sessions, turns, cancelling) is an open RFC; see rfcs/",
            "/assets": "the asset catalogue and its sources are an open RFC; see rfcs/"}
STOP_SIGNALS = ("SIGTERM", "SIGINT", "SIGHUP", "SIGBREAK")
LENGTH_RE = re.compile(r"\A[0-9]{1,15}\Z")         # a Content-Length: ASCII digits, nothing else (int() takes more)
MAX_HEADER_BYTES = 64 * 1024        # a request's header block in all: every line after the request line, its empty one too
FIELD_NAME_RE = re.compile(r"\A[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")     # a header's name: an RFC 9110 token
FIELD_VALUE_RE = re.compile(r"\A[\t\x20-\x7e\x80-\xff]*\Z")         # its value: no CR, LF or other control character
BODYLESS = {(HEALTH_PATH, "GET"), (HEALTH_PATH, "HEAD"), (SERVICES_PATH, "GET"), (SERVICES_PATH, "HEAD"), (MCP_PATH, "DELETE")}     # served without reading a body
TEXT = "text/plain; charset=utf-8"
JSON = "application/json"


class Health:
    """Whether the pack root audits cleanly: strict, as `seed audit` and `audit_pack` judge it, and with the play API on as a pack
    that is being run (`audit(serving=True)`). An answer older
    than `ttl` is refreshed by an audit that takes a worker like any request (none free: the last answer stands), one
    audit at a time; a caller waits for it at most `timeout` seconds, and otherwise gets the last answer, or "fail" when
    there is none yet."""

    def __init__(self, app: "App", ttl: float, timeout: float):
        self.app, self.ttl, self.timeout = app, ttl, timeout
        self.lock = threading.Lock()
        self.answer: tuple[bool, float] | None = None     # (healthy, when it was checked): one value, one assignment
        self.running: concurrent.futures.Future | None = None

    def check(self) -> tuple[bool, float | None]:
        """(healthy, the answer's age in seconds, None when there is no answer yet). The worker publishes the answer
        before its job completes (`_audit`), so a caller that finds the job done sees it; what runs when a job is done
        (`_done`, which takes the lock) is registered after the lock is let go: a job that is done already runs it at
        once, in this thread."""
        started = None
        with self.lock:
            stale = self.answer is None or time.monotonic() - self.answer[1] >= self.ttl
            if stale and self.running is None and self.app.slots.acquire(blocking=False):
                try:
                    started = self.running = self.app.work.submit(self._audit)
                except RuntimeError:           # the server is stopping
                    self.app.slots.release()
            running = self.running if stale else None
        if started is not None:
            started.add_done_callback(self._done)
        if running is not None:
            try:
                running.result(timeout=self.timeout)
            except concurrent.futures.TimeoutError:
                pass
        answer = self.answer
        if answer is None:
            return False, None
        return answer[0], time.monotonic() - answer[1]

    def _audit(self) -> bool:
        """The audit, and its result published as the answer before the job completes: whoever sees the job done sees
        this answer, never a stale failure."""
        try:
            # the profile checked as `seed audit --strict` and MCP `audit_pack` check it: one verdict for the pack
            ok = audit(self.app.tools.pack, strict=True, serving=self.app.settings.play.enabled,
                       profile_check=self.app.tools.profile_catalog.audit_problem).code == 0
        except Exception:             # whatever the pack provokes, the answer is "fail", never a traceback
            ok = False
        self.answer = (ok, time.monotonic())
        return ok

    def _done(self, job: concurrent.futures.Future) -> None:
        with self.lock:
            self.running = None
        self.app.slots.release()


class RpcSession(SeedServer):
    """One session's JSON-RPC: `SeedServer`'s own but for a call that fails unexpectedly (a fault, not one of its
    refusals). That is answered with the very error the stdio transport gives for it (-32603 and the exception's type),
    without the traceback that transport writes to stderr: here stderr is the server's log, which never quotes a
    request, and `report` gets one line naming the exception's type instead."""

    report = staticmethod(lambda line: None)

    def dispatch(self, method: str, params: dict) -> dict:
        try:
            return super().dispatch(method, params)
        except RpcError:
            raise
        except Exception as failure:          # noqa: BLE001 - stdio's answer to it, without stdio's traceback
            self.report(f"a JSON-RPC call failed: {type(failure).__name__}")
            raise RpcError(-32603, f"internal error: {type(failure).__name__}") from None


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
        self.play = None                       # the play API's service and routes, when it is enabled (`start`)
        self.play_routes = None
        self.log_stream = log if log is not None else sys.stderr
        self.sessions: dict[str, Session] = {}
        self.sessions_lock = threading.Lock()
        self.slots = threading.BoundedSemaphore(settings.max_concurrency)
        self.work = concurrent.futures.ThreadPoolExecutor(max_workers=settings.max_concurrency,
                                                          thread_name_prefix="seed-call")
        self.health = Health(self, settings.health_cache_seconds, settings.health_timeout_seconds)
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
        if self.play_routes is not None:
            self.play_routes.close()
        if self.play is not None:
            self.play.close()
        self.work.shutdown(wait=True)
        self.tools.close()

    def new_rpc(self) -> RpcSession:
        """The JSON-RPC of a new session over the shared tools, its faults reported to this server's log."""
        rpc = RpcSession.over(self.tools)
        rpc.report = self.log
        return rpc

    # ------------------------------------------------------------------ the work of one POST /mcp, in a worker

    def answer(self, body: bytes, sid: str | None, version: str | None, echo: dict) -> tuple:
        """(status, body, content type, headers) of one POST /mcp: its JSON decoded here, once, then routed to its
        session and answered there, and the answer encoded here as well: all of it in the worker that holds a slot.
        `echo["id"]` is the request's id once it is known (what a 504 echoes)."""
        session = self.session(sid) if sid is not None else None
        rpc = session.rpc if session is not None else self.new_rpc()
        message, problem = rpc.decode(body)
        omit = rpc.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION
        if problem is not None:               # not JSON at all: the protocol's own parse error, no session needed
            return 400, encode_message(problem, omit_null_id=omit), JSON, None
        found = message.get("id") if isinstance(message, dict) else None
        echo["id"] = found if isinstance(found, (str, int)) and not isinstance(found, bool) else None
        initialize = isinstance(message, dict) and message.get("method") == "initialize" and "id" in message
        if initialize:
            session, rpc = None, self.new_rpc()
        else:
            if sid is None:
                return 400, encode_message(rpc_error(None, -32600, "invalid request: an Mcp-Session-Id header is "
                                                                   "required; send initialize first")), JSON, None
            if session is None:
                return 404, encode_message(rpc_error(None, -32600, "invalid request: this session is unknown or has "
                                                                   "ended; send initialize again")), JSON, None
            negotiated = session.rpc.protocol_version
            if version is not None and (version not in SUPPORTED_PROTOCOL_VERSIONS
                                        or (negotiated is not None and version != negotiated)):
                return 400, encode_message(rpc_error(None, -32600, "invalid request: MCP-Protocol-Version is not the "
                                                                   "version this session negotiated")), JSON, None
        if session is None:
            payload = rpc.handle(message)
        else:
            with session.lock:
                session.used = time.monotonic()
                payload = rpc.handle(message)
        if payload is None:                   # notifications and responses only
            return 202, b"", TEXT, None
        headers = None
        if initialize and isinstance(payload, dict) and "result" in payload:
            sid = self.add_session(rpc)
            if sid is None:
                return 503, b"503 busy: too many sessions are held; end one or retry later\n", TEXT, {"Retry-After": "5"}
            headers = {"Mcp-Session-Id": sid}
        unknowable = isinstance(payload, dict) and "error" in payload and payload.get("id") is None
        omit = rpc.protocol_version == OPTIONAL_ID_PROTOCOL_VERSION
        return (400 if unknowable else 200), encode_message(payload, omit_null_id=omit), JSON, headers


def accepts_json(value: str | None) -> bool:
    """Whether an Accept header allows an application/json answer (no header allows anything)."""
    from .play_http import accepts
    return accepts(value, JSON, match_charset=False)        # MCP declares no charset


class DeadlineReader:
    """The reading side of one connection: every read waits at most until the deadline of the request being read (set
    when the server starts waiting for it), so a client gets so many seconds for its whole request however it spaces its
    bytes; TimeoutError when that passes (the request is dropped and the connection closed). What
    BaseHTTPRequestHandler asks of its rfile: `readline(limit)`, `read(n)`, `close()`."""

    def __init__(self, sock: socket.socket, seconds: float):
        self.sock, self.seconds = sock, seconds
        self.buffer = bytearray()
        self.deadline = time.monotonic() + seconds

    def begin(self) -> None:
        self.deadline = time.monotonic() + self.seconds

    def _fill(self) -> bool:
        remaining = self.deadline - time.monotonic()
        if remaining <= 0:
            raise TimeoutError("the request did not arrive in time")
        self.sock.settimeout(remaining)
        chunk = self.sock.recv(65536)
        if not chunk:
            return False
        self.buffer += chunk
        return True

    def readline(self, limit: int = -1) -> bytes:
        while True:
            end = self.buffer.find(b"\n")
            if end >= 0 and (limit < 0 or end < limit):
                take = end + 1
                break
            if 0 <= limit <= len(self.buffer):
                take = limit
                break
            if not self._fill():
                take = len(self.buffer)
                break
        out = bytes(self.buffer[:take])
        del self.buffer[:take]
        return out

    def read(self, size: int = -1) -> bytes:
        while size < 0 or len(self.buffer) < size:
            if not self._fill():
                break
        take = len(self.buffer) if size < 0 else min(size, len(self.buffer))
        out = bytes(self.buffer[:take])
        del self.buffer[:take]
        return out

    def taken(self) -> bytes:
        """What came after the request that was read, for whoever goes on reading the connection in its place."""
        out = bytes(self.buffer)
        self.buffer.clear()
        return out

    def close(self) -> None:
        self.buffer.clear()


class HeaderLineError(ValueError):
    """A physical line of a header block is not a header line, or the block ends at the end of the file."""

    status = 400


class HeaderBlockTooLarge(HeaderLineError):
    """A header block goes on past what one may hold in all."""

    status = 431


def header_line_problem(line: bytes) -> str | None:
    """Why one physical line read from a header block cannot stand there (None when it can): the block ends at an empty
    line, never at the end of the file; a carriage return belongs to the line's end only; every other line is a header:
    a token name, a colon, and a value of tab and visible bytes, not folded into another line."""
    if not line:
        return "the header block ends at the end of the file, without its empty line"
    if not line.endswith(b"\r\n"):
        return "a header line does not end with CRLF"
    line = line[:-2]
    if b"\r" in line:
        return "a header line holds a carriage return"
    if not line:
        return None
    name, colon, value = line.decode("iso-8859-1").partition(":")
    if not colon:
        return "a line is not a header line"
    if not FIELD_NAME_RE.match(name):
        return "a header name is not a token"
    if not FIELD_VALUE_RE.match(value):
        return "a header value is folded or holds a control character"
    return None


class HeaderLines:
    """The reading side of one header block as http.client's parser asks of its file (`readline`), one physical line at
    a time: a line that cannot be a header line is refused before the email-style parser sees it, and a block that
    ends at the end of the file instead of at its empty line with it. The block is read up to `limit` bytes in all, its
    empty line too, and never a byte past that: the line that would take it further is refused (431), however short
    each line and however few they are. The lines read are the lines the parser would have read: one too long for it
    is left to it to refuse."""

    def __init__(self, stream, request_line: bytes, limit: int = MAX_HEADER_BYTES):
        self.bad_request_line = not request_line.endswith(b"\r\n") or b"\r" in request_line[:-2]
        self.stream, self.limit, self.left = stream, limit, limit

    def readline(self, limit: int = -1) -> bytes:
        if self.bad_request_line:
            raise HeaderLineError("the request line must end with CRLF and contain no other carriage return")
        room = self.left + 1                 # one byte more than is left: a line that takes it goes past the cap
        line = self.stream.readline(room if limit < 0 else min(limit, room))
        self.left -= len(line)
        if self.left < 0:
            raise HeaderBlockTooLarge(f"the header block is larger than {self.limit} bytes")
        if 0 <= limit == len(line):          # the parser's own line limit: LineTooLong, its refusal, not ours
            return line
        problem = header_line_problem(line)
        if problem is not None:
            raise HeaderLineError(problem)
        return line

    def read(self, size: int = -1) -> bytes:
        return self.stream.read(size)

    def close(self) -> None:
        self.stream.close()


def header_problem(headers) -> str | None:
    """Why this request's header block cannot be taken whole (None when it can). Its physical lines were already
    judged as they were read (`HeaderLines`); this asks the same of what the email-style parser made of them. The
    parser takes a line that is no header (no colon, a space before it, a continuation first) and every line after
    it for the body: whatever Content-Length or Origin stood there is unseen, so it is a defect, never a shorter
    block. A name must be a token and a value one line of text: no folding, no control character."""
    if headers.defects or headers.get_payload():
        return "a header line is not a header"
    for name, value in headers.items():
        if not FIELD_NAME_RE.match(name):
            return "a header name is not a token"
        if not FIELD_VALUE_RE.match(value):
            return "a header value is folded or holds a control character"
    return None


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    server_version = "seed-server"
    sys_version = ""

    @property
    def app(self) -> App:
        return self.server.app

    def setup(self) -> None:
        self.timeout = self.server.app.settings.read_timeout_seconds      # applied to the socket by setup()
        super().setup()
        self.rfile.close()
        self.rfile = DeadlineReader(self.connection, self.timeout)

    def handle_one_request(self) -> None:
        self.rfile.begin()                      # the whole next request, line to body, within read_timeout_seconds
        self.answered = False
        self.status_sent = 500                  # no success yet, even on a reused connection
        self.request_id = None                  # a /play request's X-Request-Id (RFC-0004 §2.1), set by `route`
        self.view_checked = False               # a /play request's X-Seed-View was compared: its answer says so
        # the client a /play request names (behind a proxy), read before its framing and its Origin are judged (so a
        # refusal of either logs the client): never the last request's on this connection, which a proxy may share
        # among clients (a request that is not /play, or one refused before its request line, logs the peer)
        self.log_address = None
        # what a failure before the request line is parsed answers and logs with, never the last request's
        self.command, self.path, self.request_version, self.requestline = None, "", "", ""
        try:
            super().handle_one_request()
        except Exception as failure:          # noqa: BLE001 - answered and logged by its type alone, never its text
            self.fail(failure)

    def fail(self, failure: Exception) -> None:
        """What handling one request raised: one line in the log naming the route and the exception's type, never a
        traceback or the exception's text (either may quote the request); a 500 that says nothing of it when no answer
        was begun yet, and the connection closed either way."""
        self.close_connection = True
        method = getattr(self, "command", None)
        method = method if method in self.METHODS else "-"
        rid = f" {self.request_id}" if self.request_id else ""
        address = getattr(self, "log_address", None) or self.client_address[0]      # /play: the client, as logged
        self.app.log(f"{address} {method} {self.route_name()} failed: {type(failure).__name__}{rid}")
        if self.answered:
            return
        try:
            if self.request_id:                # the play API's error format, which says nothing but the request id
                self.reply(500, json.dumps({"error": {"code": "internal", "message": "伺服器內部錯誤。",
                                                      "request_id": self.request_id}},
                                           ensure_ascii=False).encode("utf-8"),
                           content_type="application/json; charset=utf-8")
                return
            self.reply(500, b"500 internal error: the request could not be answered\n")
        except Exception:                     # noqa: BLE001 - the connection may be gone: it is closed all the same
            pass

    def send_error(self, code, message=None, explain=None) -> None:
        """What the base class refuses by itself (a method nobody has, a request line or a header too long, a version that is
        none): one line and the headers of any other answer. Its own words quote the request, and say nothing of `nosniff`.
        It may not have come to the version nor the method when it refuses: until then it takes the request for one of
        HTTP/0.9, whose answer has no status line, and no header with it."""
        if self.request_version == "HTTP/0.9":
            self.request_version = self.protocol_version
        if self.command is None and self.requestline.split(maxsplit=1)[:1] == ["HEAD"]:
            self.command = "HEAD"
        self.reply(code, f"{code:d} {http.HTTPStatus(code).phrase.lower()}\n".encode("ascii"), head=self.command == "HEAD")

    def send_response(self, code, message=None) -> None:
        self.answered = True                   # a final answer was begun: a failure from here on only closes
        self.status_sent = code
        super().send_response(code, message)

    # ------------------------------------------------------------------ the header block, taken whole or refused

    def parse_request(self) -> bool:
        """The request line and the headers, as the base class reads them, with the header block's physical lines judged
        as they are read (`HeaderLines`), before the email-style parser takes them: anything that is not a header line
        or a block without its empty line is refused (400, the connection closed), and so is a block larger than
        `MAX_HEADER_BYTES` (431), before anything is routed. A request without an HTTP version has no header block and
        nothing that frames it: refused as well. Expect: 100-continue is only noted here (`handle_expect_100`); the
        route answers it when it reads the body (`read_body`)."""
        self.expects_continue = False
        lines = HeaderLines(self.rfile, self.raw_requestline)
        self.rfile = lines
        try:
            if not super().parse_request():
                return False
        except HeaderLineError as problem:
            self.reply(problem.status, f"{problem.status} {problem}\n".encode())
            return False
        finally:
            self.rfile = lines.stream
        if self.request_version == "HTTP/0.9":       # no version named: no header block, nothing that frames it
            self.reply(400, b"400 a request must name its HTTP version\n")
            return False
        return self._headers_whole()

    def handle_expect_100(self) -> bool:
        """Noted, never answered here: 100 Continue would ask for a body before anything that could refuse the request
        was judged. `read_body` sends it when the body is about to be read."""
        self.expects_continue = True
        return True

    def _headers_whole(self) -> bool:
        problem = header_problem(self.headers)
        if problem is None:
            return True
        self.reply(400, f"400 {problem}\n".encode())         # an error: the connection is closed after it
        return False

    # ------------------------------------------------------------------ the access log

    METHODS = ("GET", "HEAD", "POST", "DELETE", "PUT", "PATCH", "OPTIONS")

    def route_name(self) -> str:
        """The route a request was for, as the log names it: one of the server's own, never the request target as sent
        (a query string or a path can carry a token someone put there by mistake)."""
        path = (getattr(self, "path", "") or "").split("?", 1)[0]
        if path in (MCP_PATH, HEALTH_PATH, SERVICES_PATH):
            return path
        for prefix in RESERVED:
            if path == prefix or path.startswith(prefix + "/"):
                return prefix
        return "(other)"

    def log_request(self, code="-", size="-") -> None:
        method = getattr(self, "command", None)
        method = method if method in self.METHODS else "-"
        rid = f" {self.request_id}" if getattr(self, "request_id", None) else ""
        address = getattr(self, "log_address", None) or self.client_address[0]      # /play: the client behind a proxy
        self.app.log(f"{address} {method} {self.route_name()} {int(code)}{rid}")

    def log_error(self, format: str, *args) -> None:        # noqa: A002 - the base class quotes the request line in them
        if format.startswith("Request timed out"):
            self.app.log(f"{self.client_address[0]} the request did not arrive in time")

    def log_message(self, format: str, *args) -> None:       # noqa: A002 - the name the base class calls
        self.app.log(f"{self.client_address[0]} {format % args}")

    # ------------------------------------------------------------------ answers

    def reply(self, code: int, body: bytes = b"", *, content_type: str = TEXT, headers=None,
              head: bool = False) -> None:
        """One whole answer. `headers` is a dict, or a list of (name, value) pairs when a name comes more than once
        (Set-Cookie). A /play request's answer carries its X-Request-Id, and whether its view was compared."""
        self.connection.settimeout(self.app.settings.read_timeout_seconds)     # what writing the answer may take
        self.send_response(code)
        if body:
            self.send_header("Content-Type", content_type)
        if code != 204:                        # a 204 has no body, and says no length
            self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if getattr(self, "request_id", None):
            self.send_header("X-Request-Id", self.request_id)
        if getattr(self, "view_checked", False):
            self.send_header("X-Seed-View-Checked", "1")
        for key, value in (headers.items() if isinstance(headers, dict) else headers or ()):
            self.send_header(key, value)
        if code >= 400:                       # a body that was not read must not be taken for the next request
            self.close_connection = True
            self.send_header("Connection", "close")
        self.end_headers()
        if body and not head and self.command != "HEAD":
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
        play = self.app.play_routes is not None and (path == PLAY_PREFIX or path.startswith(PLAY_PREFIX + "/"))
        if play:
            self.request_id = "r_" + secrets.token_hex(8)        # random: nothing of the request is in it
            self.app.play_routes.address_of(self)               # the client, for the log of whatever answers it
        size = self.framing(method, path)
        if size is None:
            return
        origins = self.headers.get_all("Origin") or []
        if play and method == "GET" and origins == ["null"] and path in SIGN_IN_PATHS:
            origins = []        # RFC-0004 §2.3: a cross-site redirect's `Origin: null`; state, its cookie and PKCE judge
        if origins and (len(origins) > 1 or origins[0] not in self.app.settings.allowed_origins):
            return self.reply(403, b"403 requests from this origin are not allowed\n")     # every route, before all else
        if play:                               # the play API: its own credentials (a session cookie), never the token
            return self.app.play_routes.handle(self, method, path, size)
        if path == HEALTH_PATH:
            if method not in ("GET", "HEAD"):
                return self.reply(405, b"405 method not allowed\n", headers={"Allow": "GET, HEAD"})
            ok, age = self.app.health.check()
            return self.reply(200 if ok else 503, b"ok\n" if ok else b"fail\n", head=method == "HEAD",
                              headers={"Age": str(int(age))} if age is not None else None)
        if not self.authorized():
            return self.reply(401, b"401 a bearer token is required\n",
                              headers={"WWW-Authenticate": 'Bearer realm="seed-server"'})
        if path == MCP_PATH:
            if method == "POST":
                return self.post_mcp(size)
            if method == "DELETE":
                return self.delete_session()
            return self.reply(405, b"405 method not allowed: POST JSON-RPC here (this server opens no event stream)\n",
                              headers={"Allow": "POST, DELETE"})
        if path == SERVICES_PATH:
            if method not in ("GET", "HEAD"):
                return self.reply(405, b"405 method not allowed\n", headers={"Allow": "GET, HEAD"})
            services = self.app.play.services() if self.app.play is not None else {}
            failing = any(one is not None and one["failing"] for one in services.values())
            return self.reply(503 if failing else 200, json.dumps(services).encode() + b"\n", content_type=JSON, head=method == "HEAD")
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
        already been sent instead. The only place a body is read, so the only place Expect: 100-continue is answered:
        after the framing, the origin, the token and the route (`route`), and the content type, Accept and the length
        (here) let the request through, and only when there is a body to send."""
        if self.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != JSON:
            self.reply(415, b"415 the body must be application/json\n")
            return None
        if not accepts_json(", ".join(self.headers.get_all("Accept", ["*/*"]))):
            self.reply(406, b"406 the answer is application/json, which the Accept header does not allow\n")
            return None
        if self.headers.get("Content-Length") is None:
            self.reply(411, b"411 a Content-Length is required\n")
            return None
        if size > self.app.settings.max_body_bytes:
            self.reply(413, f"413 a request may be at most {self.app.settings.max_body_bytes} bytes\n".encode())
            return None
        if size and self.expects_continue:     # everything that could refuse it let it through: the body may come
            self.connection.settimeout(self.app.settings.read_timeout_seconds)
            self.send_response_only(100)
            self.end_headers()
        body = self.rfile.read(size)
        if len(body) < size:
            self.close_connection = True
            return None
        return body

    def post_mcp(self, size: int) -> None:
        body = self.read_body(size)
        if body is None:
            return
        if not self.app.slots.acquire(blocking=False):           # a worker first: nothing is decoded without one
            return self.reply(503, b"503 busy: too many requests are being worked on; retry\n",
                              headers={"Retry-After": "1"})
        echo: dict = {"id": None}
        try:
            job = self.app.work.submit(self.app.answer, body, self.headers.get("Mcp-Session-Id"),
                                       self.headers.get("MCP-Protocol-Version"), echo)
        except RuntimeError:                     # the server is stopping
            self.app.slots.release()
            return self.reply(503, b"503 the server is stopping\n")
        job.add_done_callback(lambda _: self.app.slots.release())
        try:
            status, data, content_type, headers = job.result(timeout=self.app.settings.request_timeout_seconds)
        except concurrent.futures.TimeoutError:
            return self.rpc_reply(504, rpc_error(echo["id"], -32603, f"internal error: the request did not finish "
                                                                     f"within {self.app.settings.request_timeout_seconds:g}"
                                                                     " seconds"))
        self.reply(status, data, content_type=content_type, headers=headers)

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
    request_queue_size = 128                    # who comes at the same moment (everybody, after a restart) waits a little: with 5 some are cut off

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

    def handle_error(self, request, client_address) -> None:
        """What escaped a connection's handler (a request's own failure is answered by `Handler.fail`): one line naming
        the exception's type, never the traceback socketserver would print, which may quote the request."""
        failure = sys.exc_info()[1]
        address = client_address[0] if isinstance(client_address, tuple) and client_address else "-"
        self.app.log(f"{address} the connection failed: {type(failure).__name__}")


def open_play(settings: Settings, app: App, play: dict | None = None):
    """The play API's service (RFC-0004) for an app whose settings enable it. `play` may give what a deployment does
    not (tests): `discord`, `models`, `support`, `now`, `background`. Otherwise Discord is discord.com with the secrets
    from the environment or `<data>/secrets/`, and the models come from the models file (none: every turn is voided
    `model_unavailable`). Raises ValueError (a secret or a file that is missing or unusable) or OSError."""
    from .play import PlayService
    from .play_discord import HttpDiscord, load_secrets
    from .play_http import PlayRoutes
    given = dict(play or {})
    data = SaveRoot.open(settings.data, create=True)
    try:
        discord = given.get("discord")
        if discord is None:
            client_secret, bot_token = load_secrets(data)
            discord = HttpDiscord(settings.play.auth.discord_client_id, settings.play.auth.discord_guild_id,
                                  client_secret, bot_token)
        if "models" in given:
            models = given["models"]
        elif settings.models is not None:
            from theseed.llm import ModelSet, parse_config
            with open(settings.models, "rb") as f:
                raw = f.read(64 * 1024 + 1)
            try:
                models = ModelSet.from_config(parse_config(raw.decode("utf-8")))
            except UnicodeDecodeError:
                raise ValueError("the models file is not UTF-8") from None
        else:
            models = None
        if settings.play.check_flags:
            from theseed.llm import is_configured
            if getattr(models, "decision", None) is None or not is_configured(models.decision):
                raise ValueError("play.check_flags asks the decision model of the models file, which has none: no flag would ever be "
                                 "established")
        if "support" in given:
            support = given["support"]
        else:
            support = None
            persona_file = settings.play.support.persona_file
            text_model = models.text if hasattr(models, "text") else models
            if persona_file is not None:
                from theseed.llm import is_configured
                from .play_support import ModelSupport, load_persona
                persona = load_persona(data, persona_file)
                if is_configured(text_model):
                    support = ModelSupport(text_model, persona)
                else:
                    app.log("support is not offered: play.support.persona_file is given but no text model is")
        scenes = {}
        if settings.play.scenes_file is not None:
            from .play_scenes import load_scenes
            scenes = load_scenes(settings.play.scenes_file)
        service = PlayService(settings, data, discord=discord, models=models, support=support, scenes=scenes,
                              now=given.get("now", time.time), background=given.get("background", True), log=app.log)
    except BaseException:
        data.close()
        raise
    app.play = service
    app.play_routes = PlayRoutes(service)
    return service


def start(settings: Settings, log=None, *, play: dict | None = None) -> tuple[Server, App, bool]:
    """Open the roots and the token, and bind the server (not serving yet): (server, app, whether a token was made).
    The log says where the token is and its fingerprint, never the token. With `play.enabled` the play API is opened
    too (`open_play`; `play` gives what tests replace). Raises StartupError, OSError, TokenError or ValueError."""
    tools = SeedTools(settings.root, settings.checkout)
    app = None
    try:
        with SaveRoot.open(settings.data, create=True) as data:
            token, made = tokens.load_or_create(data)
        app = App(settings, tools, token, log)
        if settings.play.enabled:
            open_play(settings, app, play)
        server = Server(app)
    except BaseException:
        if app is not None and app.play_routes is not None:
            app.play_routes.close()
        if app is not None and app.play is not None:
            app.play.close()
        tools.close()
        raise
    host, port = server.server_address[:2]
    if ":" in host:
        host = f"[{host}]"
    app.log(f"{'made a new token' if made else 'using the token'} in <data>/{tokens.TOKEN_FILE} "
            f"(fingerprint {tokens.fingerprint(token)})")
    app.log(f"serving MCP at http://{host}:{port}{MCP_PATH} for the pack root {settings.root}")
    if app.play is not None:
        app.log(f"serving the play API at http://{host}:{port}/play/v1 ({len(app.play.zones)} zones, the world "
                f"saved below <data>/play/world)")
        if app.play.unchecked_players:
            app.log(f"{app.play.unchecked_players} player(s) not checked against the world save at this start: their "
                    "turn records could not be read (RFC-0004 §2.5)")
    return server, app, made


def restore_only(settings: Settings, log=None, *, play: dict | None = None) -> None:
    """What `--after-restore` asks and nothing else: the play API is opened, which does all of it before it is ready
    (`PlayService._after_restore`), and closed again. Nothing is bound, so no player and no client gets in before the
    operator has looked the data over. Raises what `start` does; then it is not done, and the same command goes on."""
    tools, app = SeedTools(settings.root, settings.checkout), None
    try:
        with SaveRoot.open(settings.data, create=True) as data:
            token, _ = tokens.load_or_create(data)
        app = App(settings, tools, token, log)
        given = dict(play or {})
        given["background"] = False               # no periodic work: nothing is asked of anybody, no command is taken
        open_play(replace(settings, restore_only=True), app, given)
    except BaseException:
        if app is not None and app.play_routes is not None:
            app.play_routes.close()
        if app is not None and app.play is not None:
            app.play.close()
        tools.close()
        raise
    app.close()
    app.log("the restore is done, and nothing was served; start the server without --after-restore and --restore-only when "
            "players may come in")


def main(argv: list[str] | None = None) -> int:
    """`seed-server`: serve until a stop signal arrives (exit 128 + it); 2 when it cannot start. `seed-server play admin
    ...` operates the play API instead (`theseed_server.play_admin`)."""
    given = sys.argv[1:] if argv is None else list(argv)
    if given[:2] == ["play", "admin"]:
        from .play_admin import main as admin
        return admin(given[2:])
    args = build_parser().parse_args(argv)
    try:
        settings = from_args(args)
        if settings.restore_only:
            restore_only(settings)
            return 0
        server, app, made = start(settings)
    except (StartupError, tokens.TokenError, ValueError, OSError) as exc:      # play's StoreError is a ValueError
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
