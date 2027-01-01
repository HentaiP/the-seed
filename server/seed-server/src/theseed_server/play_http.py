"""The routes of `/play/v1/*` (RFC-0004), on the server's own handler (`theseed_server.app.Handler`).

The handler has judged the framing and the Origin by the time a request gets here (those refusals stay one line of
text). From here on: the credentials (the session cookie; `auth/login` and `auth/callback` need none), the membership,
the view the page says it shows (`X-Seed-View`, when it says one: `409 view_changed` when the session's is another by
now, whatever the path, before anything else is looked at; every answer after that comparison says `X-Seed-View-Checked:
1`, so a page whose header was lost on the way can tell), the route and its method, the CSRF check of a POST, PUT or
DELETE, then the body; every refusal is the JSON error object of RFC-0004 §2.9 with the request's `X-Request-Id`, which the access log line carries too. `OPTIONS` and `HEAD` are 405
on every path below /play, with one `Allow` for all of them (they are never allowed there, so saying so first tells nothing). A path below /play that is
no route is `404 not_found` once the credentials are judged: nothing about the routes is said to a request without them.

Streams (`.../events`) are Server-Sent Events: `id:`, `event:` and one line of JSON `data:` per event, a `: ping` comment
every 15 seconds, `Last-Event-ID` to resume, and the connection closed after the terminal event, after the stream's
longest life, or once the session stops letting the player in (a logout, a revocation, a removal). The events are what
the turn's record says now (`PlayService._turn_events`): a first connection gets the current state, a resumed one what
followed its last id. A stream holds a connection, never a worker.

With the rate limits on, a read is counted when it is taken (so reads sent together never pass the window) and given
back when it is refused; every answer of the turn and support routes, refusals included, carries the `RateLimit-*`
headers of its kind.

`GET /presence` (`play_presence`, only with `play.presence` on) is a WebSocket: judged here like any other request up to
its 101, and then the hub's.
"""

from __future__ import annotations

import hmac
import json
import re
import time
import urllib.parse

from theseed.core.text import json_nesting_exceeds

from .play import LOGIN_ERRORS, OAUTH_COOKIE, OAUTH_SECONDS, SESSION_COOKIE, PlayError, PlayService, plain_address

PREFIX = "/play/v1"
JSON_TYPE = "application/json; charset=utf-8"
EVENT_STREAM = "text/event-stream; charset=utf-8"
ID = r"([A-Za-z0-9_-]{1,64})"
ROUTES = [
    (re.compile(r"\A/play/v1/auth/logout\Z"), "logout", ("POST",)),
    (re.compile(r"\A/play/v1/session\Z"), "session", ("GET",)),
    (re.compile(r"\A/play/v1/character\Z"), "character", ("GET", "POST")),
    (re.compile(r"\A/play/v1/me\Z"), "me", ("GET",)),
    (re.compile(r"\A/play/v1/me/consent\Z"), "consent", ("PUT",)),        # only with play.consent on (RFC-0004 §2.18)
    (re.compile(r"\A/play/v1/turns\Z"), "turns", ("GET", "POST")),
    (re.compile(r"\A/play/v1/turns/" + ID + r"\Z"), "turn", ("GET", "DELETE")),
    (re.compile(r"\A/play/v1/turns/" + ID + r"/events\Z"), "turn_events", ("GET",)),
    (re.compile(r"\A/play/v1/travel\Z"), "travel", ("POST",)),
    (re.compile(r"\A/play/v1/hunts\Z"), "hunts", ("POST",)),              # these two only with play.hunts on
    (re.compile(r"\A/play/v1/hunts/" + ID + r"/won\Z"), "hunt_won", ("POST",)),
    (re.compile(r"\A/play/v1/drinks\Z"), "drinks", ("POST",)),            # these three only with play.loop on
    (re.compile(r"\A/play/v1/fell\Z"), "fell", ("POST",)),
    (re.compile(r"\A/play/v1/learned\Z"), "learned", ("POST",)),
    (re.compile(r"\A/play/v1/npcs\Z"), "npcs", ("GET",)),
    (re.compile(r"\A/play/v1/world\Z"), "world", ("GET",)),
    (re.compile(r"\A/play/v1/announcements\Z"), "announcements", ("GET",)),
    (re.compile(r"\A/play/v1/support/messages\Z"), "messages", ("GET", "POST")),
    (re.compile(r"\A/play/v1/support/messages/" + ID + r"\Z"), "message", ("GET",)),
    (re.compile(r"\A/play/v1/support/messages/" + ID + r"/events\Z"), "message_events", ("GET",)),
    (re.compile(r"\A/play/v1/presence\Z"), "presence", ("GET",)),       # only with play.presence on
]
LOGIN = "/play/v1/auth/login"
CALLBACK = "/play/v1/auth/callback"
LOGOUT = "/play/v1/auth/logout"
WITH_BODY = {("character", "POST"), ("turns", "POST"), ("messages", "POST"), ("travel", "POST"), ("consent", "PUT"), ("hunts", "POST"), ("drinks", "POST"), ("fell", "POST"), ("learned", "POST")}
#: routes there only when a setting turns them on: off, the path is no route (`404 not_found`, `405` never says it)
OPTIONAL_ROUTES = {"consent": lambda cfg: cfg.consent.enabled, "hunts": lambda cfg: cfg.hunts, "hunt_won": lambda cfg: cfg.hunts,
                   **dict.fromkeys(("drinks", "fell", "learned"), lambda cfg: cfg.loop),
                   "presence": lambda cfg: cfg.presence.enabled}
#: what a method no path takes (HEAD, OPTIONS) is told, before the credentials: the API's methods, the same everywhere
ANY_METHOD = "GET, POST, PUT, DELETE"
TURN_KINDS = {"turns", "turn", "turn_events"}
SUPPORT_KINDS = {"messages", "message", "message_events"}
LAST_EVENT_RE = re.compile(r"\A[0-9]{1,9}\Z")


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


def _not_json(name):
    raise ValueError(f"{name} is not JSON")


def accepts(value: str | None, kind: str, *, match_charset: bool = True) -> bool:
    """Whether an Accept header allows `kind` (no header allows anything): the most specific range that matches it
    decides, and a range of `q=0` refuses (RFC 9110 §12.5.1)."""
    if value is None:
        return True
    major = kind.split("/", 1)[0]
    best = None                                     # (type specificity, explicit UTF-8, q)
    for item in value.split(","):
        media, *params = item.split(";")
        media = media.strip().lower()
        specificity = {kind: 3, f"{major}/*": 2, "*/*": 1}.get(media)
        if specificity is None:
            continue
        q = 1.0
        charset = None
        for param in params:
            name, _, argument = param.strip().partition("=")
            name = name.strip().lower()
            if name == "charset" and match_charset:
                charset = argument.strip().strip('"').lower()
            elif name == "q":
                try:
                    q = float(argument.strip())
                except ValueError:
                    q = 0.0
                if not 0.0 <= q <= 1.0 or q != q:
                    q = 0.0
        if charset is not None and charset not in ("utf-8", "utf8"):
            continue
        match = (specificity, charset is not None, q)
        if best is None or match > best:
            best = match
    return best is not None and best[2] > 0


def cookie_values(headers, name: str) -> list[str]:
    """Every value of the cookie `name` in a request's Cookie headers (more than one is refused by the caller)."""
    out = []
    for header in headers.get_all("Cookie") or []:
        for part in header.split(";"):
            key, eq, value = part.strip().partition("=")
            if eq and key == name:
                out.append(value.strip().strip('"'))
    return out


def cookie(name: str, value: str, max_age: int, same_site: str) -> str:
    return f"{name}={value}; Max-Age={max_age}; Path=/; Secure; HttpOnly; SameSite={same_site}"


def trusted_peer(peer: str, trusted: tuple[str, ...]) -> bool:
    """Whether `peer` is one of the `trusted` proxies (compared as addresses)."""
    address = plain_address(peer)
    return address is not None and any(plain_address(value) == address for value in trusted)


def client_address(peer: str, forwarded: list[str], trusted: tuple[str, ...]) -> str:
    """The client's address (RFC-0004 §2.14): X-Forwarded-For is read only when the peer is a trusted proxy, and then
    its rightmost address that is not a trusted proxy is the client; anything else is the peer."""
    proxies = {plain_address(t) for t in trusted} - {None}
    if plain_address(peer) not in proxies or not forwarded:
        return peer
    hops = [h for header in forwarded for h in header.split(",")]
    for hop in reversed(hops):
        address = plain_address(hop)
        if address is None:
            return peer
        if address not in proxies:
            return str(address)
    return peer


class PlayRoutes:
    """`/play/v1/*` over a PlayService, answered on the server's handler."""

    ping_seconds = 15.0

    def __init__(self, service: PlayService):
        self.service = service
        self.cfg = service.cfg
        self.routes = [r for r in ROUTES if r[1] not in OPTIONAL_ROUTES or OPTIONAL_ROUTES[r[1]](self.cfg)]
        self.presence = None
        if self.cfg.presence.enabled:
            from .play_presence import Hub
            # Leave room for the configured streams and at least one ordinary HTTP request.
            limit = service.settings.max_connections - self.cfg.max_streams - 1
            self.presence = Hub(self.cfg.presence, connection_limit=limit, ask=service.presence_of,
                                csrf_for=service.csrf_for, key=service.key, blocks=service.blocks, log=service.log)

    def close(self) -> None:
        if self.presence is not None:
            self.presence.close()

    # ------------------------------------------------------------------ answers

    def error(self, h, failure: PlayError, extra: dict | None = None) -> None:
        body = {"code": failure.code, "message": failure.message, "request_id": h.request_id}
        headers = dict(failure.headers)
        if failure.retry_after is not None:
            body["retry_after"] = failure.retry_after
            headers["Retry-After"] = str(failure.retry_after)
        if failure.details:
            body["details"] = failure.details
        if failure.status == 405 and "Allow" not in headers:
            headers["Allow"] = (extra or {}).get("Allow", "GET, POST, DELETE")
        headers.update({k: v for k, v in (extra or {}).items() if k != "Allow"})
        self.json(h, failure.status, {"error": body}, headers)

    def json(self, h, status: int, body: dict, headers: dict | None = None) -> None:
        if status < 400 and getattr(h, "command", None) == "GET" and h.still is not None:
            h.still()                             # made anew while the answer was put together: it is not told
        data = json.dumps(body, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        h.reply(status, data, content_type=JSON_TYPE, headers=headers, head=getattr(h, "command", None) == "HEAD")

    # ------------------------------------------------------------------ the request

    def handle(self, h, method: str, path: str, size: int) -> None:
        try:
            self._handle(h, method, path, size)
        except PlayError as failure:
            self.error(h, failure)

    def address_of(self, h) -> str:
        """The client a request comes from (`client_address`), which the access log says rather than the proxy; the
        server reads it before anything else of a /play request (its framing, its Origin), so a refusal names the
        client too. X-Forwarded-For from a peer that is not a trusted proxy is noted (`note_untrusted_forwarding`);
        from a trusted one it is read, and when it names no client (every hop a trusted proxy, or one that is no
        address) that is noted too (`note_client_is_proxy`)."""
        peer = h.client_address[0]
        forwarded = h.headers.get_all("X-Forwarded-For") or []
        address = client_address(peer, forwarded, self.cfg.trusted_proxies)
        h.log_address = address                    # the access log says the client, not the proxy
        if forwarded and not trusted_peer(peer, self.cfg.trusted_proxies):
            self.service.note_untrusted_forwarding()
        elif forwarded and address == peer:
            self.service.note_client_is_proxy()
        return address

    def _still(self, h, pid: str, key: str):
        """None for a request that does not say which view its page shows, else what asks whether that is still the
        session's (`PlayService.check_view`: it raises 409 `view_changed`)."""
        said = h.headers.get_all("X-Seed-View")
        return None if said is None else lambda: self.service.check_view(pid, key, said)

    def _handle(self, h, method: str, path: str, size: int) -> None:
        h.still = None                            # (a connection carries one request after another)
        query = h.path.split("?", 1)[1] if "?" in h.path else ""
        address = self.address_of(h)
        if method in ("OPTIONS", "HEAD"):
            # whoever asks, for whatever path: nothing is judged, so nothing is said of the view, of their limits, nor of
            # what is there (a route a setting turns on would tell that it is on)
            raise PlayError(405, "method_not_allowed", "這個方法不能用在這裡。", headers={"Allow": ANY_METHOD})
        if path in (LOGIN, CALLBACK):
            if method != "GET":
                raise PlayError(405, "method_not_allowed", "這個方法不能用在這裡。", headers={"Allow": "GET"})
            if size:
                raise PlayError(400, "bad_request", "這個路徑不接受本文。")
            return self.login(h, query, address) if path == LOGIN else self.callback(h, query, address)
        leaving = (method, path) == ("POST", LOGOUT)
        pid, key, member = self.service.credentials(cookie_values(h.headers, SESSION_COOKIE), address, leaving=leaving)
        if not member and not leaving:            # a revoked session may be signed out, no more
            raise self.service.not_member()
        h.still = self._still(h, pid, key)
        if h.still is not None:                   # the one place every route goes through, the unknown ones too
            h.view_checked = True                 # (whatever is answered from here on says that it was compared)
            h.still()
        for pattern, kind, methods in self.routes:
            found = pattern.match(path)
            if found:
                break
        else:
            raise PlayError(404, "not_found", "沒有這個路徑。")
        limited = "turns" if kind in TURN_KINDS else "support" if kind in SUPPORT_KINDS else None
        stamp = None
        try:
            if method not in methods:
                raise PlayError(405, "method_not_allowed", "這個方法不能用在這裡。",
                                headers={"Allow": ", ".join(methods)})
            if method in ("POST", "PUT", "DELETE"):
                self.check_csrf(h, key if member else None)
            arg = found.group(1) if found.groups() else None
            params = self.params(query)
            stream = kind in ("turn_events", "message_events")
            accept = ", ".join(h.headers.get_all("Accept", ["*/*"]))
            if not accepts(accept, "text/event-stream" if stream else "application/json"):
                raise PlayError(406, "not_acceptable", "Accept 標頭不接受這個回應的格式。")
            body = None
            if (kind, method) in WITH_BODY:
                body = self.read_body(h, size)
                if body is None:
                    return
                if h.still is not None:           # a body may be long in coming
                    h.still()
            elif size:
                raise PlayError(400, "bad_request", "這個路徑不接受本文。")
            if method == "GET":
                stamp = self.service.take_read(pid)
            getattr(self, f"do_{kind}")(h, method, pid, key, arg, params, body)
        except PlayError as failure:
            self.service.give_back_read(pid, stamp)
            if limited is not None and failure.code != "view_changed":
                for name, value in self.service.limit_headers(pid, limited).items():
                    failure.headers.setdefault(name, value)
            raise
        if stamp is not None and getattr(h, "status_sent", 500) >= 400:
            self.service.give_back_read(pid, stamp)

    def check_csrf(self, h, key: str | None) -> None:
        """The Origin, sent and allowed, and the session's CSRF token. `key` None is the logout of a session revoked
        with its player's membership (RFC-0004 §2.3): `GET /session` gives that player no token, so the Origin alone
        is asked for."""
        origins = h.headers.get_all("Origin") or []
        tokens = h.headers.get_all("X-Seed-CSRF") or []
        ok = len(origins) == 1 and origins[0] in self.service.settings.allowed_origins
        if key is not None:
            ok = ok and len(tokens) == 1 and hmac.compare_digest(tokens[0].encode("utf-8", "surrogateescape"),
                                                                 self.service.csrf_for(key).encode("ascii"))
        if not ok:
            raise PlayError(403, "csrf_failed", "請求缺少有效的來源或 CSRF token。")

    @staticmethod
    def params(query: str) -> dict:
        try:
            parsed = urllib.parse.parse_qs(query, keep_blank_values=True, max_num_fields=16)
        except ValueError:
            raise PlayError(400, "bad_request", "查詢參數太多。") from None
        out = {}
        for name, values in parsed.items():
            if len(values) != 1:
                raise PlayError(400, "bad_request", "查詢參數重複。")
            out[name] = values[0]
        return out

    def read_body(self, h, size: int):
        if h.headers.get("Content-Type", "").split(";", 1)[0].strip().lower() != "application/json":
            raise PlayError(415, "unsupported_media_type", "本文必須是 application/json。")
        if h.headers.get("Content-Length") is None:
            raise PlayError(411, "length_required", "需要 Content-Length。")
        if size > self.cfg.max_body_bytes:
            raise PlayError(413, "payload_too_large", f"本文最多 {self.cfg.max_body_bytes} 位元組。")
        if size and h.expects_continue:
            h.connection.settimeout(h.app.settings.read_timeout_seconds)
            h.send_response_only(100)
            h.end_headers()
        raw = h.rfile.read(size)
        if len(raw) < size:
            h.close_connection = True
            return None
        try:
            text = raw.decode("utf-8")
            if json_nesting_exceeds(text):
                raise ValueError("too deep")
            body = json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json)
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise PlayError(400, "bad_request", "本文不是合法的 JSON。") from None
        if not isinstance(body, dict):
            raise PlayError(400, "bad_request", "本文必須是一個 JSON 物件。")
        return body

    @staticmethod
    def int_param(params: dict, name: str, default: int | None, low: int, high: int) -> int | None:
        value = params.get(name)
        if value is None:
            return default
        if not re.fullmatch(r"[1-9][0-9]{0,15}", value) or not low <= int(value) <= high:
            raise PlayError(400, "bad_request", f"{name} 必須是 {low}～{high} 的整數。")
        return int(value)

    # ------------------------------------------------------------------ sign-in

    @staticmethod
    def _navigation(query: str) -> dict[str, list[str]]:
        """The parameters of one of the two navigations, each decoded once ({} when there are too many to read)."""
        try:
            return urllib.parse.parse_qs(query, keep_blank_values=True, max_num_fields=16)
        except ValueError:
            return {}

    def login(self, h, query: str, address: str = "-") -> None:
        wanted = self._navigation(query).get("return_to") or []
        url, binding = self.service.begin_login(address, wanted[0] if len(wanted) == 1 else None)
        h.reply(302, headers=[("Location", url),
                              ("Set-Cookie", cookie(OAUTH_COOKIE, binding, OAUTH_SECONDS, "Lax")),
                              ("Referrer-Policy", "no-referrer")])

    def callback(self, h, query: str, address: str = "-") -> None:
        """Where the sign-in ends. The binding cookie is left to run out, however it ends (RFC-0004 §2.3): it may
        already be a later sign-in's, begun in the same browser while this one waited for Discord."""
        bindings = cookie_values(h.headers, OAUTH_COOKIE)
        binding = bindings[0] if len(set(bindings)) == 1 else None
        code, value, target = self.service.finish_login(self._navigation(query), binding, address)
        headers = [("Referrer-Policy", "no-referrer")]
        if code is not None:
            assert code in LOGIN_ERRORS
            target += ("&" if "?" in target else "?") + f"login_error={code}"      # (`return_paths`: a name of its own is none of an entry's)
        else:
            headers.append(("Set-Cookie", cookie(SESSION_COOKIE, value, max(1, int(self.cfg.session_max_seconds)), "Strict")))
        h.reply(302, headers=[("Location", target)] + headers)

    # ------------------------------------------------------------------ the routes

    def do_logout(self, h, method, pid, key, arg, params, body) -> None:
        cleared = cookie(SESSION_COOKIE, "", 0, "Strict")
        try:
            self.service.logout(key, h.still)
        except PlayError as failure:
            if failure.code != "view_changed":    # not recorded yet: the browser forgets the session all the same
                failure.headers["Set-Cookie"] = cleared
            raise                                 # (a page of another character ended nothing: the session stays)
        h.reply(204, headers=[("Set-Cookie", cleared)])

    def do_session(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.session_view(pid, key))

    def do_character(self, h, method, pid, key, arg, params, body) -> None:
        if method == "GET":
            return self.json(h, 200, self.service.character_view(pid))
        self.json(h, 201, self.service.make_character(pid, body, key, h.still), {"Location": f"{PREFIX}/character"})

    def do_me(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.me_answer(pid, key))

    def do_consent(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.set_consent(pid, body, key, h.still))

    def _turn_headers(self, pid: str) -> dict:
        return self.service.limit_headers(pid, "turns")

    def do_turns(self, h, method, pid, key, arg, params, body) -> None:
        if method == "GET":
            limit = self.int_param(params, "limit", 20, 1, 50)
            before = self.int_param(params, "before", None, 1, 10 ** 15)
            return self.json(h, 200, self.service.turns_view(pid, limit, before), self._turn_headers(pid))
        status, out, headers = self.service.submit_turn(pid, body, h.request_id, h.still)
        headers = dict(headers)
        headers["Location"] = f"{PREFIX}/turns/{out['turn']['id']}"
        self.json(h, status, out, headers)

    def do_turn(self, h, method, pid, key, arg, params, body) -> None:
        if method == "GET":
            return self.json(h, 200, self.service.turn_view(pid, arg), self._turn_headers(pid))
        status, out = self.service.cancel_turn(pid, arg, h.still)
        self.json(h, status, out, self._turn_headers(pid))

    def do_turn_events(self, h, method, pid, key, arg, params, body) -> None:
        self.service.check_stream(pid, "turn", arg)
        self.stream(h, pid, key, "turn", arg, self._turn_headers(pid))

    def do_travel(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.travel(pid, body, key, h.still))

    def do_hunts(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 201, self.service.hunt(pid, body, h.still))

    def do_hunt_won(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.hunt_won(pid, arg, key, h.still))

    def do_drinks(self, h, method, pid, key, arg, params, body) -> None:
        headers = {}
        answer = self.service.drink(pid, body, key, h.still, headers=headers)
        self.json(h, 200, answer, headers)

    def do_fell(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.fell(pid, body, key, h.still))

    def do_learned(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.learned(pid, body, key, h.still))

    def do_npcs(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.npcs_view(pid))

    def do_world(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.world_answer(pid))

    def do_announcements(self, h, method, pid, key, arg, params, body) -> None:
        limit = self.int_param(params, "limit", 20, 1, 50)
        self.json(h, 200, self.service.announcements_view(params.get("after"), limit))

    def do_messages(self, h, method, pid, key, arg, params, body) -> None:
        if method == "GET":
            limit = self.int_param(params, "limit", 20, 1, 50)
            return self.json(h, 200, self.service.messages_view(pid, params.get("after"), limit),
                             self.service.limit_headers(pid, "support"))
        language = (h.headers.get("Accept-Language") or "").split(",", 1)[0].split(";", 1)[0].strip() or None
        status, out, headers = self.service.submit_message(pid, body, h.request_id, language, h.still)
        self.json(h, status, out, headers)

    def do_message(self, h, method, pid, key, arg, params, body) -> None:
        self.json(h, 200, self.service.message_view(pid, arg), self.service.limit_headers(pid, "support"))

    def do_message_events(self, h, method, pid, key, arg, params, body) -> None:
        self.service.check_stream(pid, "message", arg)
        self.stream(h, pid, key, "message", arg, self.service.limit_headers(pid, "support"))

    def do_presence(self, h, method, pid, key, arg, params, body) -> None:
        from .play_presence import PROTOCOL, accept_of
        origins = h.headers.get_all("Origin") or []          # a browser always says it here, and SameSite is not asked of old ones
        if len(origins) != 1 or origins[0] not in self.service.settings.allowed_origins:
            raise PlayError(403, "csrf_failed", "請求缺少有效的來源或 CSRF token。")
        said = {name: h.headers.get_all(name) or [] for name in ("Upgrade", "Connection", "Sec-WebSocket-Version", "Sec-WebSocket-Key",
                                                                   "Sec-WebSocket-Protocol")}
        words = [w.strip().lower() for value in said["Connection"] for w in value.split(",")]
        keys = said["Sec-WebSocket-Key"]
        answer = accept_of(keys[0].strip()) if len(keys) == 1 else None
        if [v.strip().lower() for v in said["Upgrade"]] != ["websocket"] or "upgrade" not in words or answer is None \
                or [v.strip() for v in said["Sec-WebSocket-Version"]] != ["13"] \
                or PROTOCOL not in [w.strip() for value in said["Sec-WebSocket-Protocol"] for w in value.split(",")]:
            raise PlayError(426, "upgrade_required", "這個路徑只接受 WebSocket。", headers={"Upgrade": "websocket", "Sec-WebSocket-Version": "13"})
        order, wait = self.presence.begin(pid)
        if wait is not None:
            raise PlayError(429, "rate_limited", "連線太頻繁或人數已滿，請稍後再試。", retry_after=wait)
        handed = False
        try:
            h.close_connection = True
            h.connection.settimeout(h.app.settings.read_timeout_seconds)
            h.send_response(101)
            for name, value in (("Upgrade", "websocket"), ("Connection", "Upgrade"), ("Sec-WebSocket-Accept", answer),
                                ("Sec-WebSocket-Protocol", PROTOCOL), ("X-Request-Id", h.request_id)):
                h.send_header(name, value)
            h.end_headers()
            h.wfile.flush()
            sock, inbox = h.connection, h.rfile.taken()
            handed = True
        except OSError:
            return
        finally:
            if not handed:
                self.presence.drop(pid)
        self.presence.hold(sock, pid, key, inbox, order=order)

    # ------------------------------------------------------------------ streams

    def stream(self, h, pid: str, key: str, kind: str, ident: str, headers: dict) -> None:
        values = h.headers.get_all("Last-Event-ID") or []
        sent = int(values[0]) if len(values) == 1 and LAST_EVENT_RE.match(values[0].strip()) else 0
        self.service.open_stream(pid)
        try:
            if h.still is not None:
                h.still()
            h.close_connection = True
            h.connection.settimeout(h.app.settings.read_timeout_seconds)       # what one write may take
            h.send_response(200)
            checked = (("X-Seed-View-Checked", "1"),) if h.view_checked else ()
            for name, value in (("Content-Type", EVENT_STREAM), ("Cache-Control", "no-store"), *checked,
                                ("X-Content-Type-Options", "nosniff"), ("X-Accel-Buffering", "no"),
                                ("X-Request-Id", h.request_id), ("Connection", "close"), *headers.items()):
                h.send_header(name, value)
            h.end_headers()
            h.wfile.flush()
            ends, held = time.monotonic() + self.service.stream_lifetime(), None if sent else False       # (None: one that goes on)
            while True:
                wait = min(self.ping_seconds, max(0.0, ends - time.monotonic()))
                fresh, done = self.service.wait_stream(pid, key, kind, ident, sent, wait, held)
                for event in fresh:
                    data = json.dumps(event["data"], ensure_ascii=False, separators=(",", ":"))
                    if event["id"] is None:       # (how it is now, for this stream alone: nothing to come back to)
                        held = event["data"]["held"]
                        h.wfile.write(f"event: {event['event']}\ndata: {data}\n\n".encode("utf-8"))
                        continue
                    h.wfile.write(f"id: {event['id']}\nevent: {event['event']}\ndata: {data}\n\n".encode("utf-8"))
                    sent = event["id"]
                if done or time.monotonic() >= ends:
                    h.wfile.flush()
                    break
                if not fresh:
                    h.wfile.write(b": ping\n\n")
                h.wfile.flush()
        except OSError:
            pass                                  # the client went away: it reconnects with Last-Event-ID
        finally:
            self.service.close_stream(pid)
