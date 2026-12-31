"""The GM console over HTTP: who is let in, the routes, and the few static files.

Who is let in, judged before anything else and answered one way whatever was wrong (`403`, no word of why; the log says
it in a code):

 1. it did not come from the internet: a request with `Tailscale-Funnel-Request` is refused, with a warning;
 2. `Host` is one of `allowed_hosts` (a name another site pointed at this address is not);
 3. exactly one `Tailscale-User-Login`, on the list. The proxy on this host (Tailscale Serve) sets it and drops what a
    client sent; a tagged device has none;
 4. the browser says the request is of this very origin: `Sec-Fetch-Site: same-origin`, or `none` for the first page
    opened from the address bar, and nothing else. `same-site` is refused like `cross-site`: the public site may be the
    same host name on another port, which a browser calls the same site. An `Origin` that is there is this one, port
    included.

The proxy vouches for the person on every request, whoever made their browser send it, like a cookie. So a write also
needs this origin's `Origin`, the token `GET /api/session` gives (`X-GM-CSRF`), and a JSON body.

The console sets no cookie and reads none. Those of a site on another port of the same host name come along with every
request (a cookie knows no port); they decide nothing here and are written nowhere.

Any process of this host can connect to the port and write the header itself: see the README ("已知的邊界").

Every route is in `ROUTES`, and the tests go through that table: a new one without its tests fails them.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import hmac
import http.server
import json
import os
import re
import secrets
import signal
import socket
import sys
import threading
import time
import urllib.parse
from dataclasses import dataclass
from pathlib import Path

from theseed.core.text import fold_name, json_nesting_exceeds, name_in, safe_line
from theseed_server.app import HeaderLineError, HeaderLines, header_problem
from theseed_server.play_names import plain_text

from . import __version__, confine, sources
from .actions import ActionError, Actions, fingerprint
from .audit import Audit, AuditError
from .settings import ConfigError, Settings, read_config
from .store import Store
from .views import Views
from .world import Pack

HOST = "127.0.0.1"
STATIC = Path(__file__).resolve().parent / "static"
MAX_BODY = 16 * 1024
MAX_CONNECTIONS = 32
READ_TIMEOUT = 10.0                             # of one wait for more of a request
CONNECTION_SECONDS = 30.0                       # of a whole connection, whatever comes and however slowly
NOTICE_MAX = 1000
REASON_MIN, REASON_MAX = 2, 200
AUDIT_SHOWN = 200
WARN_EVERY = 60.0
PID = r"(?P<pid>p_[0-9a-f]{20})"
MARK_RE = re.compile(r"\A[0-9a-f]{32}\Z")        # which character of a player's, or which event (`theseed_server.play_admin`: `character_mark`, `event_mark`)
CSP = "; ".join(("default-src 'none'", "script-src 'self'", "style-src 'self'", "img-src 'self'", "connect-src 'self'",
                 "base-uri 'none'", "form-action 'none'", "frame-ancestors 'none'", "require-trusted-types-for 'script'",
                 "trusted-types 'none'"))
HEADERS = (("Content-Security-Policy", CSP), ("Cache-Control", "no-store"), ("X-Content-Type-Options", "nosniff"),
           ("X-Frame-Options", "DENY"), ("Referrer-Policy", "same-origin"), ("Cross-Origin-Opener-Policy", "same-origin"),
           ("Cross-Origin-Resource-Policy", "same-origin"), ("Origin-Agent-Cluster", "?1"), ("X-Robots-Tag", "noindex, nofollow"),
           ("Permissions-Policy", "camera=(), geolocation=(), microphone=()"))
TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8", ".js": "text/javascript; charset=utf-8",
         ".svg": "image/svg+xml"}
FILES = ("index.html", "styles.css", "icon.svg", "src/api.js", "src/app.js", "src/chart.js", "src/dialogs.js", "src/dom.js",
         "src/format.js", "src/pages.js", "src/strings.js", "src/usage.js", "src/weather.js")


@dataclass(frozen=True)
class Route:
    method: str
    path: str                                   # a whole path, or a pattern with named groups
    kind: str                                   # static (a file), read (an API GET), write (anything that changes or reveals)
    name: str                                   # the method of `Api`, or the file

    def match(self, method: str, path: str) -> dict | None:
        found = re.fullmatch(self.path, path) if method == self.method else None
        return found.groupdict() if found else None


ROUTES = (
    Route("GET", "/", "static", "index.html"),
    *(Route("GET", re.escape("/" + name), "static", name) for name in FILES if name != "index.html"),
    Route("GET", "/api/session", "read", "session"),
    Route("GET", "/api/status", "read", "status"),
    Route("GET", "/api/overview", "read", "overview"),
    Route("GET", "/api/players", "read", "players"),
    Route("GET", f"/api/players/{PID}", "read", "player"),
    Route("GET", "/api/world", "read", "world"),
    Route("GET", "/api/usage", "read", "usage"),
    Route("GET", "/api/records", "read", "records"),
    Route("GET", r"/api/records/(?P<source>[a-z0-9-]{1,32})/(?P<entry>[0-9a-f]{20})", "read", "record"),
    Route("GET", "/api/audit", "read", "audit"),
    Route("GET", r"/api/actions/(?P<op>[0-9a-f-]{36})", "read", "action"),
    Route("POST", f"/api/players/{PID}/discord", "write", "show_discord"),
    Route("POST", f"/api/players/{PID}/content", "write", "show_content"),
    Route("POST", f"/api/players/{PID}/move", "write", "move"),
    Route("POST", f"/api/players/{PID}/revoke-sessions", "write", "revoke_sessions"),
    Route("POST", f"/api/players/{PID}/reset", "write", "reset"),
    Route("POST", f"/api/players/{PID}/delete-actions", "write", "delete_actions"),
    Route("POST", "/api/world/pause", "write", "pause"),
    Route("POST", "/api/world/resume", "write", "resume"),
    Route("POST", "/api/world/notice", "write", "notice"),
    Route("POST", "/api/world/stop-event", "write", "stop_event"),
    Route("POST", r"/api/actions/(?P<op>[0-9a-f-]{36})/cancel", "write", "cancel"),
)


class Refused(Exception):
    """A request that is not let in: `why` is for the log alone."""

    def __init__(self, why: str):
        super().__init__(why)
        self.why = why


class Problem(Exception):
    """A request let in and not carried out: a status and a code the page has words for."""

    def __init__(self, status: int, code: str):
        super().__init__(code)
        self.status, self.code = status, code


# --------------------------------------------------------------------------- the application


class App:
    """What every request shares."""

    def __init__(self, settings: Settings, *, now=time.time, log=None, health: sources.Health | None = None,
                 answer_seconds: dict | None = None):
        self.settings, self.now = settings, now
        self.log_stream = log if log is not None else sys.stderr
        self.log_lock = threading.Lock()
        self.unsaid = 0
        self.warned: dict[str, tuple[float, int]] = {}
        self.key = secrets.token_bytes(32)          # a console started again asks its pages for a new token
        unconfined = confine.problems(settings.data)
        if unconfined:
            self.log(f"WARNING: not confined: the service manager's limits are not in force ({', '.join(unconfined)}): see the README, "
                     "`confinement`")
            if "secrets_missing" in unconfined:
                self.log("<data>/secrets is not there, so whether the unit hides it cannot be told: start seed-server once, which "
                         "makes it, and then the console")
            if settings.confinement == "refuse":
                raise ConfigError("the limits of the unit are not in force, and `confinement` is refuse")
        else:
            self.log("confined: <data> cannot be written but for the command directory, and its secrets cannot be read")
        self.audit = Audit(settings.state, now, echo=self.log)
        try:
            self.store = Store(settings.data)
            self.pack = Pack(settings.pack, self.log)
            self.views = Views(settings, self.store, health or sources.Health(settings.health_url), self.pack, now,
                               unconfined, self.log)
            self.actions = Actions(settings.data, self.audit, now, answer_seconds=answer_seconds, log=self.log)
        except BaseException:
            self.audit.close()
            raise

    def close(self) -> None:
        self.actions.close()
        self.audit.close()

    def log(self, line: str) -> None:
        """One line to stderr. A journal that takes none is no reason to stop what the line is about."""
        with self.log_lock:
            try:
                print(f"gm-console: {safe_line(line)}", file=self.log_stream, flush=True)
            except (OSError, ValueError):
                self.unsaid += 1

    def refused(self, why: str) -> None:
        """One line of each kind of refusal a minute, with how many there were: a stranger does not fill the log."""
        now = time.monotonic()
        with self.log_lock:
            since, count = self.warned.get(why, (-WARN_EVERY, 0))
            say = now - since >= WARN_EVERY
            self.warned[why] = (now, 0) if say else (since, count + 1)
        if say:
            word = "WARNING: a request came through a public funnel" if why == "funnel" else "a request was refused"
            self.log(f"{word}: {why}" + (f" ({count} more since the last such line)" if count else ""))

    def csrf(self, login: str) -> str:
        mac = hmac.new(self.key, b"csrf:" + login.encode("ascii"), hashlib.sha256).digest()
        return base64.urlsafe_b64encode(mac).rstrip(b"=").decode("ascii")


def judge(app: App, headers, route: Route | None, method: str) -> str:
    """Who asks (their login), or Refused. `route` is None when there is no such route: that too is only told to who is
    let in."""
    settings = app.settings
    if any(name.lower() == "tailscale-funnel-request" for name in headers.keys()):
        raise Refused("funnel")

    def one(name: str) -> str | None:
        values = headers.get_all(name) or []
        if len(values) > 1:
            raise Refused("repeated_header")
        return values[0].strip() if values else None

    host, login, origin, site = one("Host"), one("Tailscale-User-Login"), one("Origin"), one("Sec-Fetch-Site")
    if host is None or host.lower() not in settings.allowed_hosts:
        raise Refused("host")
    if not login:
        raise Refused("no_identity")
    login = login.lower()
    if login not in settings.allowed_logins:
        raise Refused("not_on_the_list")
    if site != "same-origin" and not (site == "none" and method == "GET" and route is ROUTES[0]):
        raise Refused("cross_site")
    if origin is not None and origin != f"https://{host.lower()}":
        raise Refused("origin")
    if method not in ("GET", "HEAD") and origin is None:
        raise Refused("no_origin")
    return login


class Api:
    """The routes' work: each takes the login, the path's parts and (a write) the body, and gives a JSON value."""

    def __init__(self, app: App):
        self.app, self.views, self.settings = app, app.views, app.settings

    # -- reads

    def session(self, login: str) -> dict:
        s = self.settings
        return {"login": login, "csrf": self.app.csrf(login), "title": s.title, "records_title": s.records_title,
                "timezone": s.timezone, "version": __version__}

    def status(self, login: str) -> dict:
        return self.views.status()

    def overview(self, login: str) -> dict:
        return {**self.views.overview(), "pending": self.app.actions.pending()}

    def players(self, login: str) -> dict:
        return self.views.players()

    def player(self, login: str, pid: str) -> dict:
        return self._there(self.views.player(pid))

    def world(self, login: str) -> dict:
        return {**self.views.world(), "pending": self.app.actions.pending()}

    def usage(self, login: str) -> dict:
        return self.views.usage()

    def records(self, login: str) -> dict:
        return self.views.records()

    def record(self, login: str, source: str, entry: str) -> dict:
        return self._there(self.views.record(source, entry))

    def audit(self, login: str) -> dict:
        try:
            lines = self.app.audit.newest(AUDIT_SHOWN)
        except (OSError, ValueError):
            return {"state": "unreadable", "entries": []}
        shown = ("at", "login", "event", "action", "target", "reason", "result", "code")
        return {"state": "ok", "entries": [
            {k: safe_line(e[k])[:300] for k in shown if e.get(k) is not None} if e is not None else None for e in lines]}

    def action(self, login: str, op: str) -> dict:
        return self.app.actions.get(op, login)

    @staticmethod
    def _there(value):
        if value is None:
            raise Problem(404, "not_found")
        return value

    # -- what is shown only when it is asked for, and recorded first

    def _player(self, pid: str) -> dict:
        character = self.views.character(pid)
        if character is None:
            if not self.views.store.players().ok:
                raise Problem(503, "players_unreadable")
            raise Problem(404, "not_found")
        return character

    def _shown(self, pid: str, body: dict) -> dict:
        """The player's character, which is the one the page showed when the person asked (`character` of the body): two
        people may have one page open, and one of the same name may have been made since."""
        said, character = body.get("character"), self._player(pid)
        if not isinstance(said, str) or not MARK_RE.match(said):
            raise Problem(400, "bad_request")
        if said != character["mark"]:
            raise Problem(409, "character_changed")
        return character

    def _reason(self, body: dict, name: str | None) -> str:
        reason = plain_text(body.get("reason"), max_chars=REASON_MAX, newlines=False) \
            if isinstance(body.get("reason"), str) else None
        if reason is None or len(reason) < REASON_MIN:
            raise Problem(422, "reason_needed")
        if name and name_in(fold_name(name), fold_name(reason)):
            raise Problem(422, "reason_names_player")       # the audit log holds no character name
        return reason

    def _record(self, **entry) -> None:
        try:
            self.app.audit.write(**entry)
        except AuditError as failure:
            self.app.log(str(failure))
            raise Problem(503, "audit_unavailable") from None

    def show_discord(self, login: str, pid: str, body: dict) -> dict:
        self._only(body)
        self._player(pid)
        self._record(event="view", login=login, action="view-discord", target=pid)
        return {"discord_id": self._there(self.views.discord_id(pid))}

    def show_content(self, login: str, pid: str, body: dict) -> dict:
        self._only(body, "reason", "character")
        reason = self._reason(body, self._shown(pid, body)["name"])
        self._record(event="view", login=login, action="view-content", target=pid, reason=reason)
        content = self.views.content(pid)
        self._shown(pid, body)
        return content

    # -- the commands

    @staticmethod
    def _only(body: dict, *keys: str) -> None:
        if set(body) - set(keys):
            raise Problem(400, "bad_request")

    def _ask(self, login: str, body: dict, action: str, target: str | None = None, reason: str | None = None,
             **args) -> dict:
        return self.app.actions.ask(body.get("op"), login, action, target, reason, **args)

    def pause(self, login: str, body: dict) -> dict:
        """The one that may be urgent: the server is asked now, for two seconds at most, so that the page says at once
        when nobody is there to take it; it is left for the server whatever the answer."""
        self._only(body, "op")
        health = self.views.health.look(fresh=True, timeout=2.0)
        return {**self._ask(login, body, "pause"), "health": health}

    def resume(self, login: str, body: dict) -> dict:
        self._only(body, "op")
        return self._ask(login, body, "resume")

    def stop_event(self, login: str, body: dict) -> dict:
        """Stop the event the page showed (`event`, its mark), and no other: a second person who saw it before the first stopped it would
        cut short what the first left to close. As urgent as a pause, and left for the server in the same way."""
        self._only(body, "op", "event")
        if not isinstance(body.get("event"), str) or not MARK_RE.match(body["event"]):
            raise Problem(400, "bad_request")
        health = self.views.health.look(fresh=True, timeout=2.0)
        return {**self._ask(login, body, "event-stop", event=body["event"]), "health": health}

    def notice(self, login: str, body: dict) -> dict:
        self._only(body, "op", "text")
        text = plain_text(body.get("text"), max_chars=NOTICE_MAX, newlines=False) \
            if isinstance(body.get("text"), str) else None
        if text is None:
            raise Problem(422, "bad_notice")
        return self._ask(login, body, "notice", text=text)

    def move(self, login: str, pid: str, body: dict) -> dict:
        self._only(body, "op", "zone", "character")
        character = self._shown(pid, body)
        zones = self.views.zone_ids()
        if zones is None:
            raise Problem(503, "world_unreadable")
        if not isinstance(body.get("zone"), str) or body["zone"] not in zones:
            raise Problem(422, "no_such_zone")
        return self._ask(login, body, "move", pid, character=character["mark"], zone=body["zone"])

    def revoke_sessions(self, login: str, pid: str, body: dict) -> dict:
        self._only(body, "op")
        self._player(pid)
        return self._ask(login, body, "revoke-sessions", pid)

    def _confirmed(self, login: str, pid: str, body: dict, action: str) -> dict:
        """A command that removes something: of the character the page showed, its name typed again, and a reason; for the
        server that is there and takes commands now, and no later one. An action sent again is not judged anew (after a
        reset there is no name to compare with): what became of it is told, and only for the same request — the fingerprint
        of the character in the body, the one `ask` kept, is compared under the lock the actions hold: another one is
        `op_conflict`, as it is for any other action."""
        self._only(body, "op", "confirm", "reason", "character")
        character, op = body.get("character"), body.get("op")
        own = fingerprint({"command": action, "player": pid, "character": character}) \
            if isinstance(character, str) else None
        with self.app.actions.cond:
            known = self.app.actions.ops.get(op) if isinstance(op, str) else None
            if known is not None and (known.get("login"), known.get("action"), known.get("target")) == (login, action, pid):
                if known.get("print") != own:
                    raise Problem(409, "op_conflict")
                return self.app.actions.view(known)
        health = self.views.health.look(fresh=True)          # never left to be done whenever a server starts next:
        if health not in ("ok", "fail"):                     # one that does not answer in time may be none,
            raise Problem(503, "server_slow" if health == "slow" else "server_down")
        server = self.views.store.server()                   # and one that answers may take no commands
        if not server.ok:
            raise Problem(503, "server_not_taking")
        character = self._shown(pid, body)
        name = character["name"]
        if body.get("confirm") != (safe_line(name) if name is not None else pid):
            raise Problem(422, "confirm_mismatch")
        return self._ask(login, body, action, pid, self._reason(body, name), character=character["mark"], server=server.value)

    def cancel(self, login: str, op: str, body: dict) -> dict:
        self._only(body)
        return self.app.actions.cancel(op, login)

    def reset(self, login: str, pid: str, body: dict) -> dict:
        return self._confirmed(login, pid, body, "reset")

    def delete_actions(self, login: str, pid: str, body: dict) -> dict:
        return self._confirmed(login, pid, body, "delete-actions")


# --------------------------------------------------------------------------- HTTP


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


class Handler(http.server.BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"
    timeout = READ_TIMEOUT
    server: "Console"

    def _answer(self, status: int, payload: bytes, kind: str, *, body: bool = True) -> None:
        self.close_connection = True
        self.send_response_only(status)             # no Server header, no word of what this is
        for name, value in HEADERS:
            self.send_header(name, value)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(payload)))
        self.send_header("Connection", "close")
        self.end_headers()
        if body:
            self.wfile.write(payload)

    def _json(self, status: int, value) -> None:
        self._answer(status, json.dumps(value, ensure_ascii=False, allow_nan=False).encode("utf-8"),
                     "application/json; charset=utf-8", body=self.command != "HEAD")

    def _forbid(self) -> None:
        self._answer(403, b"403\n", "text/plain; charset=utf-8", body=getattr(self, "command", None) != "HEAD")

    def send_error(self, code, message=None, explain=None) -> None:
        """What the base class cannot read is refused like anything else: nothing is quoted, nothing explained. (Until it came
        to the version it takes a request for one of HTTP/0.9, whose answer would have no status line and no headers.)"""
        self.server.app.refused("not_http")
        if self.request_version == "HTTP/0.9":
            self.request_version = self.protocol_version
        if self.command is None and self.requestline.split(maxsplit=1)[:1] == ["HEAD"]:
            self.command = "HEAD"
        try:
            self._forbid()
        except OSError:
            pass

    def log_message(self, format: str, *args) -> None:       # noqa: A002 - the name the base class calls
        pass                                        # (no access log: a request line may quote anything)

    def handle_expect_100(self) -> bool:
        """Noted, never answered here: a 100 would ask a stranger for a body, and be another answer than the one they get.
        `_body` sends it, once everything that could refuse the request let it through."""
        self.expects_continue = True
        return True

    def parse_request(self) -> bool:
        """Read the same bounded, unfolded headers as the server, with the console's one refusal."""
        lines = HeaderLines(self.rfile, self.raw_requestline)
        self.rfile = lines
        try:
            if not super().parse_request():
                return False
            if self.request_version != "HTTP/0.9" and header_problem(self.headers) is None:
                return True
        except HeaderLineError:
            pass
        finally:
            self.rfile = lines.stream
        self.send_error(403)
        return False

    def handle_one_request(self) -> None:
        self.command, self.expects_continue = None, False
        try:
            super().handle_one_request()
        except (ConnectionError, TimeoutError):
            self.close_connection = True

    def _any(self) -> None:
        app = self.server.app
        self.body_read = False
        try:
            self._route(app)
        except Refused as refusal:
            app.refused(refusal.why)
            self._drop_arrived()
            self._forbid()
        except (Problem, ActionError) as problem:
            self._drain()
            self._json(problem.status, {"error": problem.code})
        except (ConnectionError, TimeoutError):
            self.close_connection = True
        except Exception as failure:              # noqa: BLE001 - one line of its type; nothing of the request
            app.log(f"a request failed: {type(failure).__name__}")
            self._json(500, {"error": "internal"})

    def _drop_arrived(self) -> None:
        """Take what of the body is here already, and wait for nothing: a stranger holds no place in the server by a body
        that never comes. (What is left unread resets the connection, perhaps before the answer is read.)"""
        try:
            self.connection.setblocking(False)
            taken = 0
            while taken < 4 * MAX_BODY and (got := self.connection.recv(16384)):
                taken += len(got)
        except OSError:
            pass
        finally:
            self.connection.settimeout(READ_TIMEOUT)

    def _drain(self) -> None:
        """(of someone let in) Take a small body that was not read, so that closing the connection does not reset it under the
        answer. One that waits to be asked for its body (`Expect: 100-continue`) was not, and is not waited for."""
        if self.expects_continue and not self.body_read:
            return self._drop_arrived()
        size = self.headers.get("Content-Length", "")
        if self.body_read or not re.fullmatch(r"[0-9]{1,6}", size) or int(size) > 4 * MAX_BODY:
            return
        try:
            self.connection.settimeout(1.0)
            self.rfile.read(int(size))
        except OSError:
            pass

    do_GET = do_HEAD = do_POST = do_PUT = do_PATCH = do_DELETE = do_OPTIONS = do_TRACE = do_CONNECT = _any

    def _route(self, app: App) -> None:
        method = "GET" if self.command == "HEAD" else self.command
        path = self.path
        route, parts = None, {}
        for one in ROUTES:
            found = one.match(method, path)
            if found is not None:
                route, parts = one, found
                break
        login = judge(app, self.headers, route, self.command)
        if route is None:
            known = any(re.fullmatch(one.path, path) for one in ROUTES)
            raise Problem(405 if known else 404, "method_not_allowed" if known else "not_found")
        if self.headers.get("Transfer-Encoding") is not None:
            raise Problem(411, "bad_request")
        if route.kind == "static":
            return self._answer(200, self.server.files[route.name], TYPES[Path(route.name).suffix],
                                body=self.command != "HEAD")
        work = getattr(self.server.api, route.name)
        if route.kind == "read":
            return self._json(200, work(login, **parts))
        tokens = self.headers.get_all("X-GM-CSRF") or []
        if len(tokens) != 1 or not hmac.compare_digest(tokens[0].encode("utf-8", "replace"),
                                                       app.csrf(login).encode("ascii")):
            raise Problem(403, "csrf")
        return self._json(200, work(login, **parts, body=self._body()))

    def _body(self) -> dict:
        kinds, sizes = self.headers.get_all("Content-Type") or [], self.headers.get_all("Content-Length") or []
        if len(kinds) != 1 or not re.fullmatch(r"application/json(?:;\s*charset=utf-8)?", kinds[0].strip().lower()):
            raise Problem(415, "bad_request")
        if len(sizes) != 1 or not re.fullmatch(r"[0-9]{1,9}", sizes[0]):
            raise Problem(411, "bad_request")
        size = int(sizes[0])
        if size > MAX_BODY:
            raise Problem(413, "too_large")
        self.body_read = True
        if self.expects_continue and size:
            self.send_response_only(100)
            self.end_headers()
        raw = self.rfile.read(size)
        try:
            if len(raw) != size:
                raise ValueError("cut short")
            text = raw.decode("utf-8")
            if json_nesting_exceeds(text):
                raise ValueError("too deep")
            body = json.loads(text, object_pairs_hook=_unique)
            if not isinstance(body, dict):
                raise ValueError("not an object")
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise Problem(400, "bad_request") from None
        return body


class Console(http.server.ThreadingHTTPServer):
    daemon_threads = True
    #: (on Windows the option lets another process take the port over: never there)
    allow_reuse_address = os.name != "nt"
    request_queue_size = 16

    def __init__(self, app: App):
        self.app, self.api = app, Api(app)
        self.files = {name: (STATIC / name).read_bytes() for name in FILES}
        self.slots = threading.BoundedSemaphore(MAX_CONNECTIONS)
        self.open: dict = {}                        # each connection -> when it is ended, whatever it is at
        self.open_lock = threading.Lock()
        super().__init__((HOST, app.settings.port), Handler)

    def server_bind(self) -> None:                  # (the base class looks the host's name up)
        http.server.socketserver.TCPServer.server_bind(self)
        self.server_name, self.server_port = self.server_address[:2]

    def process_request(self, request, client_address) -> None:
        if not self.slots.acquire(blocking=False):
            self.shutdown_request(request)
            return
        with self.open_lock:
            self.open[request] = time.monotonic() + CONNECTION_SECONDS
        try:
            super().process_request(request, client_address)
        except BaseException:
            self._done(request)
            raise

    def process_request_thread(self, request, client_address) -> None:
        try:
            super().process_request_thread(request, client_address)
        finally:
            self._done(request)

    def _done(self, request) -> None:
        with self.open_lock:
            self.open.pop(request, None)
        self.slots.release()

    def service_actions(self) -> None:
        """(each half second) End the connections whose time is over: a time for each read alone would let one that sends
        a byte now and then stay for ever."""
        now = time.monotonic()
        with self.open_lock:
            late = [request for request, until in self.open.items() if now >= until]
            for request in late:
                del self.open[request]
        for request in late:
            try:
                request.shutdown(socket.SHUT_RDWR)
            except OSError:                       # it ended by itself
                pass

    def handle_error(self, request, client_address) -> None:
        failure = sys.exc_info()[1]
        if not isinstance(failure, (ConnectionError, TimeoutError)):
            self.app.log(f"a connection failed: {type(failure).__name__}")


def main(argv: list[str] | None = None) -> int:
    """`seed-gm-console`: serve until a stop signal (exit 0); 2 when it cannot start."""
    parser = argparse.ArgumentParser(prog="seed-gm-console", description="A local web console for the operator of a "
                                     "seed-server. Listens on 127.0.0.1 only; see server/gm-console/README.md.")
    parser.add_argument("--config", required=True, help="the configuration file (deploy/gm-console.example.json)")
    parser.add_argument("--check", action="store_true", help="read the configuration, say whether it can be served, stop")
    args = parser.parse_args(argv)
    try:
        settings = read_config(args.config)
        if not settings.data.is_dir():
            raise ConfigError("data is not a directory")
        if args.check:
            print(f"the configuration can be served: {len(settings.allowed_logins)} login(s), "
                  f"{len(settings.allowed_hosts)} host name(s), {len(settings.records)} record source(s)")
            return 0
        app = App(settings)
    except (ConfigError, OSError, ValueError) as failure:
        detail = failure.strerror if isinstance(failure, OSError) and failure.strerror else str(failure)
        print(f"seed-gm-console: cannot start: {safe_line(detail)}", file=sys.stderr)
        return 2
    try:
        server = Console(app)
    except OSError as failure:
        app.close()
        print(f"seed-gm-console: cannot start: the port {settings.port}: {safe_line(failure.strerror)}", file=sys.stderr)
        return 2
    for name in ("SIGTERM", "SIGINT", "SIGBREAK"):
        number = getattr(signal, name, None)
        if number is not None:
            signal.signal(number, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    app.log(f"serving at http://{HOST}:{server.server_address[1]}/ for {len(settings.allowed_logins)} login(s)")
    try:
        server.serve_forever(poll_interval=0.5)
    finally:
        server.server_close()
        app.close()
    app.log("stopped")
    return 0
