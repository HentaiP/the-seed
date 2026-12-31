"""The one HTTP client of the SDK, and what a report may say about an endpoint, a request or a failure.

Every adapter that talks to a model service (`OpenAICompatible` here, the embedding, speech, transcription and decision
adapters elsewhere in this package) sends its requests through an `Endpoint`, and these are its rules: requests go to the
configured endpoint only, built from its parsed parts (scheme, authority, path and query; userinfo and a fragment are
refused when the endpoint is configured); redirects are refused; proxies from the environment are ignored; the timeout is
one deadline for the whole request (connecting to every address the host resolves to in turn, the TLS handshake,
sending, the status line, the headers and every byte of the body each wait only for what is left of it), never a
limit on each read, or on each address, that an answer dripped a few bytes at a time, or a host with several
addresses that never answer, would stretch without end; the key comes
from SEED_LLM_API_KEY or another variable named SEED_<NAME> (`resolve_api_key`), and is sent as a bearer token and never
shown; every request says `User-Agent: the-seed/<version>` (`USER_AGENT`) unless a `user_agent` replaces it, never the
library's own; extra headers (`check_headers`) are sent as configured, never shown, and `{session}` in one of their
values is an id made once per Session (`new_session_id`, `bind_session`); a response is read up to a byte limit and no
further; JSON is checked for nesting depth and Unicode before anyone walks it; and a failure says its category and HTTP
status, never its message, its URL or its body: what the client raises is an HTTPError with a status alone (and, of a
429 or 503 that said how long to wait, that number of seconds: `retry_after`) or a
TransportFailure with a category alone, nothing chained to either, and a key or a URL a request could not carry is
refused when the endpoint is made.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import datetime
import email.message
import email.utils
import errno
import functools
import http.client
import io
import ipaddress
import json
import math
import os
import re
import secrets
import socket
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid

from theseed.core.errors import DuplicateKeyError, UnusableResponse
from theseed.core.numeric import finite_number
from theseed.core.text import _short, decoded_nodes, json_nesting_exceeds

from .contracts import Capability
from .replies import MAX_RESPONSE_DEPTH, REPEATED_KEY, _UnsafeReply, _pairs_hook, check_decoded_json, decode_strict, parse_model_json
from .usage import watched

#: The SDK's version: every package of it has this one (a test holds it to their pyproject.toml files).
VERSION = "0.2.0"
#: What a request says it is unless `user_agent` says otherwise. Never the HTTP library's default: some services refuse it.
USER_AGENT = f"the-seed/{VERSION}"
MAX_USER_AGENT = 256

THINK_RE = re.compile(r"\A\s*<think>.*?</think>", re.S)
# Request fields the client sets itself; --extra-body may not carry them.
RESERVED_BODY_KEYS = ("model", "messages", "temperature", "response_format", "stream", "n", "tools", "tool_choice")
DEFAULT_MAX_TOKENS = 1200       # the client's `max_tokens` unless --extra-body sets its own


def parse_extra_body(text: str) -> dict:
    """The `--extra-body` JSON object, checked before anything runs: it must be an object without repeated
    keys, and it may not set a request field the client controls (RESERVED_BODY_KEYS), because a silently
    replaced model, message list or temperature would make the run something other than what it reports."""
    try:
        if json_nesting_exceeds(text, MAX_RESPONSE_DEPTH):
            raise ValueError("nesting is too deep")
        extra = json.loads(text, object_pairs_hook=_pairs_hook)
    except ValueError as e:     # JSONDecodeError and DuplicateKeyError
        raise ValueError(f"not valid JSON ({_short(e)})") from None
    except RecursionError:
        raise ValueError("not valid JSON (nesting is too deep)") from None
    if not isinstance(extra, dict):
        raise ValueError("must be a JSON object")
    check_extra_body(extra)
    try:
        check_decoded_json(extra)
    except UnusableResponse as e:
        raise ValueError(f"{e} (at most {MAX_RESPONSE_DEPTH} levels, valid Unicode text)") from None
    return extra


def check_extra_body(extra: dict) -> None:
    reserved = [k for k in RESERVED_BODY_KEYS if k in extra]
    if reserved:
        raise ValueError("may not set " + ", ".join(reserved)
                         + " (the client sets these request fields itself; use the dedicated option)")
    if any(isinstance(n, float) and not math.isfinite(n) for n in decoded_nodes(extra)):   # json.loads reads NaN and 1e999
        raise ValueError("may not hold NaN, Infinity or a number too large for JSON such as 1e999 (not valid JSON on the wire)")


def request_parameters(extra: dict | None = None, max_tokens: int = DEFAULT_MAX_TOKENS) -> dict:
    """The request fields a call carries besides the ones the client sets from its own arguments (model, messages,
    temperature, response format): `max_tokens` and whatever `--extra-body` added, which may replace it. The one
    definition: `OpenAICompatible.chat_json` builds its body from it and a report states the same dictionary."""
    return {"max_tokens": max_tokens, **(extra or {})}


def _printable_ascii(text: str) -> bool:
    return all(" " <= ch <= "~" for ch in text)


BAD_USER_AGENT = (f"a User-Agent is 1-{MAX_USER_AGENT} printable ASCII characters, without control characters or spaces "
                  "at either end (the value is not echoed)")


def check_user_agent(value) -> str:
    """`value` when it can be sent as the User-Agent: 1-MAX_USER_AGENT printable ASCII characters (no control character,
    nothing a header cannot carry), not starting or ending with a space. ValueError otherwise, without the value."""
    if (not isinstance(value, str) or not 1 <= len(value) <= MAX_USER_AGENT or not _printable_ascii(value)
            or value != value.strip()):
        raise ValueError(BAD_USER_AGENT)
    return value


MAX_HEADERS = 16                # extra headers of one endpoint
MAX_HEADER_BYTES = 1024         # one extra header: its name and its value as sent
#: In an extra header's value, replaced by the id of the Session (or probe run) the request belongs to.
SESSION_PLACEHOLDER = "{session}"
#: What an extra header may not set, in any case: what the client sets itself, credentials, and what frames the
#: connection or the body. The User-Agent has an option of its own.
RESERVED_HEADERS = ("Authorization", "Proxy-Authorization", "Host", "Content-Length", "Content-Type", "Transfer-Encoding",
                    "Connection", "Cookie", "User-Agent", "Keep-Alive", "Proxy-Connection", "TE", "Trailer", "Upgrade",
                    "Expect")
_RESERVED = {name.lower(): name for name in RESERVED_HEADERS}
_TOKEN_RE = re.compile(r"\A[!#$%&'*+.^_`|~0-9A-Za-z-]+\Z")        # an HTTP field name (RFC 9110 token)
_SESSION_ID_RE = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
_SESSION_ID_CHARS = 36


def new_session_id() -> str:
    """A fresh id for `{session}`: a random uuid4, made from randomness alone (never from a key, a user or a pack)."""
    return str(uuid.uuid4())


def _check_session_id(session_id) -> str:
    if not isinstance(session_id, str) or not _SESSION_ID_RE.match(session_id):
        raise ValueError("a session id is a random uuid4 (new_session_id())")
    return session_id


def check_headers(headers) -> tuple[tuple[str, str], ...]:
    """Extra request headers (a mapping, or (name, value) pairs, in order) as (name, value) pairs, when they may be sent:
    at most MAX_HEADERS; a name is an HTTP token (RFC 9110) that is none of RESERVED_HEADERS and appears once (any case);
    a value is printable ASCII, not empty, with no space at either end; a header, name and value as sent (every
    `{session}` replaced by an id), is at most MAX_HEADER_BYTES. ValueError otherwise, naming a header by its position
    only: a value can carry a token, and a name that is not one can be a pasted secret, so neither is ever echoed."""
    if headers is None:
        return ()
    if isinstance(headers, dict):
        pairs = list(headers.items())
    elif isinstance(headers, (list, tuple)) and all(isinstance(p, (list, tuple)) and len(p) == 2 for p in headers):
        pairs = [tuple(p) for p in headers]
    else:
        raise ValueError("headers are an object of names and values")
    if len(pairs) > MAX_HEADERS:
        raise ValueError(f"at most {MAX_HEADERS} extra headers")
    seen = set()
    for number, (name, value) in enumerate(pairs, 1):
        if not isinstance(name, str) or not _TOKEN_RE.match(name):
            raise ValueError(f"header {number}: a name is an HTTP token (letters, digits and !#$%&'*+-.^_`|~)")
        if name.lower() in _RESERVED:
            raise ValueError(f"header {number}: may not set {_RESERVED[name.lower()]}"
                             + (" (use the User-Agent option)" if name.lower() == "user-agent" else
                                " (the client sets it, or it carries credentials or frames the request)"))
        if name.lower() in seen:
            raise ValueError(f"header {number}: the same name is given twice")
        seen.add(name.lower())
        if not isinstance(value, str) or not value or not _printable_ascii(value) or value != value.strip():
            raise ValueError(f"header {number}: a value is printable ASCII (no control characters), not empty, "
                             "with no space at either end (the value is not echoed)")
        sent = len(name) + len(value) + value.count(SESSION_PLACEHOLDER) * (_SESSION_ID_CHARS - len(SESSION_PLACEHOLDER))
        if sent > MAX_HEADER_BYTES:
            raise ValueError(f"header {number}: a header, name and value as sent, is at most {MAX_HEADER_BYTES} bytes")
    return tuple((name, value) for name, value in pairs)


def parse_header_options(options) -> tuple[tuple[str, str], ...]:
    """Repeated `--header NAME=VALUE` options as checked headers (`check_headers`); ValueError without echoing either."""
    pairs = []
    for number, option in enumerate(options or [], 1):
        name, separator, value = option.partition("=") if isinstance(option, str) else ("", "", "")
        if not separator:
            raise ValueError(f"header {number}: give NAME=VALUE (the option is not echoed)")
        pairs.append((name, value))
    return check_headers(pairs)


def bind_session(model, session_id: str):
    """`model` for one Session: a copy whose `{session}` headers say `session_id`, from its class's `for_session`, or
    `model` itself when it has no such method or nothing to bind (a stand-in, a fake, an adapter without `{session}`)."""
    bind = getattr(type(model), "for_session", None)
    return bind(model, session_id) if callable(bind) else model


UNPARSEABLE_ENDPOINT = "（無法解析的端點）"


BAD_BASE_URL = "base URL must be http(s)://host/... (the value is not echoed: it may carry credentials)"


BAD_BASE_PARTS = "base URL may not carry user:password@ credentials or a #fragment (the value is not echoed)"


BAD_TARGET = ("base URL may hold no space or control character, and its path and query ASCII only: percent-encode the "
              "rest (the value is not echoed)")


BAD_KEY = ("the key holds a space, a line break or a character a request header cannot carry (it is not shown): the "
           "variable must hold the key alone")
_KEY_RE = re.compile(r"\A[!-~]+\Z")              # what a bearer credential may be: visible ASCII, nothing else
_UNSENDABLE_RE = re.compile(r"[\x00-\x20\x7f]")   # what no request line or Host header can carry


class TransportFailure(urllib.error.URLError):
    """A request to a model service that failed before a status came back, or whose answer could not be read whole: a
    refused or cut connection, a timeout, a status line or a body the endpoint got wrong. It says the category of what
    failed (`error_category`: a class, and for a URLError its reason's class) and nothing else: no message, no URL, no
    header, nothing the endpoint sent. It is raised outside the handler of the original failure, so that one is neither
    its cause nor its context. A URLError, so every handler of a transport failure handles it."""

    def __init__(self, category: str):
        super().__init__(category)
        self.category = category

    def __str__(self) -> str:
        return f"model service request failed: {self.category}"

    def __repr__(self) -> str:
        return f"TransportFailure({self.category!r})"


def _split_endpoint(url) -> tuple[urllib.parse.SplitResult, str | None, int | None]:
    """(parts, host, port) of an endpoint URL. A URL that cannot be parsed raises a ValueError that says nothing about
    it: the parser's own message can quote the authority (and so its credentials), and an exception chain would carry
    that message along. The error is raised `from None` and outside the `except` block, so no exception is active when it
    is created and the parser's one is not even kept as its implicit context."""
    try:
        parts = urllib.parse.urlsplit(url)
        if parts.port != 0 and not parts.netloc.endswith(":") and "\\" not in parts.netloc:
            return parts, parts.hostname, parts.port
    except (ValueError, TypeError, AttributeError):
        pass
    raise ValueError(BAD_BASE_URL) from None


def check_endpoint_url(url) -> tuple[urllib.parse.SplitResult, str]:
    """The parsed parts and the host of an endpoint URL a request can be sent to: http or https, a host, no userinfo, no
    fragment, and nothing a request line or a Host header cannot carry; ValueError otherwise, whose message never quotes
    the value. What `Endpoint` and a models file's destinations are checked with."""
    if not isinstance(url, str):
        raise ValueError(BAD_BASE_URL)
    parsed, host, _ = _split_endpoint(url)     # the port is checked here too, not at the first request
    if parsed.scheme not in ("http", "https") or not host:
        raise ValueError(BAD_BASE_URL) from None
    if "@" in parsed.netloc or "#" in url:      # userinfo never reaches a request, and a fragment would swallow the path
        raise ValueError(BAD_BASE_PARTS) from None
    # what the request line and the Host header cannot carry is refused here: the library would refuse it at the first
    # request with an error that quotes the URL (urlsplit even drops a tab or a line break without a word)
    if _UNSENDABLE_RE.search(url) or not (parsed.path + parsed.query).isascii():
        raise ValueError(BAD_TARGET) from None
    return parsed, host


def endpoint_origin(url) -> tuple | None:
    """(scheme, host, port) of an endpoint URL, in lower case with the port spelled out: what decides whether two URLs
    send requests (and a key) to the same place. None when the URL cannot be parsed (a configuration refuses such a URL
    itself, without echoing it)."""
    try:
        parts, host, port = _split_endpoint(url)
    except ValueError:
        return None
    scheme = parts.scheme.lower()
    if port is None:
        port = {"http": 80, "https": 443}.get(scheme)
    return scheme, (host or "").lower(), port


def _shown_host(host: str) -> str | None:
    """The host as a report may show it, or None when what the URL calls its host is not one: a name or IPv4 address
    (letters, digits, `-`, `_`, `.` of any script) or an IPv6 literal (its address only, without a zone id). Whatever else
    sits in the authority (`host;token=x`) is not a host."""
    if ":" in host:
        try:
            return f"[{ipaddress.ip_address(host.partition('%')[0])}]"
        except ValueError:
            return None
    return host if host and all(ch.isalnum() or ch in ".-_" for ch in host) else None


def sanitize_endpoint(url: str) -> str:
    """An endpoint as a shared report may show it: scheme, host, port and path only. Userinfo (`user:secret@`), the query
    string, the fragment and `;parameters` are dropped, because they are where credentials live. Parameters are cut from
    every path segment: `urlparse` separates them from the last segment only, so `/v1;token=x/` keeps them there."""
    if not url:
        return ""
    try:
        parts, host, port = _split_endpoint(str(url))
    except ValueError:
        return UNPARSEABLE_ENDPOINT
    shown = _shown_host(host) if host else None
    if not parts.scheme or shown is None:
        return UNPARSEABLE_ENDPOINT
    segments = [(segment.split(";", 1)[0], segment) for segment in parts.path.split("/")]
    path = "/".join(kept for kept, original in segments if kept or not original)     # a segment of parameters only is gone
    if parts.path.startswith("/") and not path.startswith("/"):
        path = "/" + path
    return f"{parts.scheme}://{shown}{':' + str(port) if port else ''}{path}"


MAX_RETRY_AFTER = 86_400.0


def _retry_after(headers) -> float | None:
    """The seconds a `Retry-After` header says (RFC 9110: a whole number of them, or a date), from 0 to MAX_RETRY_AFTER; None without
    one, or when it says neither. A number is all that is taken of it."""
    said = headers.get("Retry-After") if isinstance(headers, email.message.Message) else None
    said = said.strip() if isinstance(said, str) else ""
    if re.fullmatch(r"[0-9]{1,9}", said):
        return min(float(said), MAX_RETRY_AFTER)
    try:
        when = email.utils.parsedate_to_datetime(said)
        if when.tzinfo is None:                   # (an HTTP date is GMT, whichever of its three forms says so or not: RFC 9110 §5.6.7)
            when = when.replace(tzinfo=datetime.timezone.utc)
        return min(max(0.0, when.timestamp() - time.time()), MAX_RETRY_AFTER)
    except (TypeError, ValueError, IndexError, OverflowError):
        return None


def too_many(failure: BaseException) -> bool:
    """Whether a service refused a call for being too many: 429, or 503 with a time to wait."""
    return isinstance(failure, urllib.error.HTTPError) and (
        failure.code == 429 or failure.code == 503 and getattr(failure, "retry_after", None) is not None)


_REFUSALS: contextvars.ContextVar = contextvars.ContextVar("theseed_llm_refusals", default=None)


@contextlib.contextmanager
def told_of_refusals(listener):
    """Give `listener` the seconds to wait (None: not said) of every request an `Endpoint` was refused for being too many (`too_many`)
    while the block runs, in this thread, as it is refused, once: also of one whose adapter makes a result of it and raises nothing."""
    token = _REFUSALS.set(listener)
    try:
        yield
    finally:
        _REFUSALS.reset(token)


@contextlib.contextmanager
def telling_refusals():
    """Around a call of a model that may speak to its service by itself, not through an `Endpoint`: a refusal it raises is told, and goes on."""
    try:
        yield
    except BaseException as failure:
        _tell_refusal(failure)
        raise


def _tell_refusal(failure: BaseException) -> None:
    """Tell the listener of `failure`, once, when it is such a refusal: its number, and nothing else of it."""
    listener = _REFUSALS.get()
    if listener is not None and too_many(failure) and not getattr(failure, "told", False):
        failure.told = True
        listener(getattr(failure, "retry_after", None))


def _settled_error(code: int, reason: str, retry_after: float | None = None) -> urllib.error.HTTPError:
    """An HTTPError that holds a status code, how long to wait when that was said (`retry_after`, a number), and nothing else: no URL (not even the endpoint's sanitised path: a status
    is the whole story, and an exception is logged), no headers, an empty body, and already closed, so a handler that
    only reports its category (all a handler may do with it) leaves nothing to clean up. `reason` is the caller's own
    constant, never the server's reason phrase."""
    error = urllib.error.HTTPError("", code, reason, email.message.Message(), io.BytesIO(b""))
    error.close()
    error.retry_after = retry_after
    return error


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """Every redirect status is refused here, before anything of the answer is looked at. The library's own handler
    reads Location first: it refuses some targets itself (another scheme), with an exception that quotes the target and
    keeps the headers and the open response, and fails outright on a malformed one. Neither the destination nor the
    full request URL goes into the exception: both can carry credentials or tokens (userinfo, query), and an exception
    message travels into logs, tracebacks and reports. The status code is the whole story: the response is closed, and
    neither its body nor its headers (Location names the destination) are kept. Being a subclass of the library's
    handler keeps that one out of the opener."""

    def _refuse(self, req, fp, code, msg, headers):
        if fp is not None:
            fp.close()
        raise _settled_error(code, "redirect refused")

    http_error_301 = http_error_302 = http_error_303 = http_error_307 = http_error_308 = _refuse

    def redirect_request(self, req, fp, code, msg, headers, newurl):
        self._refuse(req, fp, code, msg, headers)


class _QuietErrors(urllib.request.HTTPDefaultErrorHandler):
    """An error status becomes an HTTPError that holds the status code and nothing the server sent: its reason phrase,
    headers and body are dropped (a server may echo the request, the key included, in any of them) and its URL is the
    sanitised endpoint."""

    def http_error_default(self, req, fp, code, msg, hdrs):
        if fp is not None:
            fp.close()
        error = _settled_error(code, "HTTP error", _retry_after(hdrs) if code in (429, 503) else None)
        _tell_refusal(error)
        raise error


def _time_left(deadline: float) -> float:
    """The seconds left before `deadline` (a `time.monotonic()` value); TimeoutError, quoting nothing, when none are."""
    left = deadline - time.monotonic()
    if left <= 0:
        raise TimeoutError(errno.ETIMEDOUT, "the request took longer than its timeout")
    return left


class _TimedReader(io.RawIOBase):
    """The answer to one request as it arrives, every read of the socket waiting only for what is left of the request's
    time: a status line, headers or a body dripped a few bytes at a time end at the deadline, however short each wait."""

    def __init__(self, raw, sock, deadline: float):
        super().__init__()
        self._raw, self._sock, self._deadline = raw, sock, deadline

    def readable(self) -> bool:
        return True

    def readinto(self, buffer) -> int | None:
        self._sock.settimeout(_time_left(self._deadline))
        return self._raw.readinto(buffer)

    def fileno(self) -> int:
        return self._raw.fileno()

    def close(self) -> None:
        if not self.closed:
            try:
                self._raw.close()
            finally:
                super().close()


class _TimedResponse(http.client.HTTPResponse):
    """An HTTPResponse read through a `_TimedReader`: from its status line to the last byte of its body."""

    def __init__(self, sock, *args, deadline: float, **kwargs):
        super().__init__(sock, *args, **kwargs)
        self.fp = io.BufferedReader(_TimedReader(self.fp.detach(), sock, deadline))


class _HandshakeWithin:
    """The SSL context of an HTTPS connection made with one deadline: right before the handshake the socket is given
    only what is left of the request's time, so connecting and the handshake together never take longer than it (the
    library would let the handshake wait for the timeout left when connecting began). Everything else is the context's
    own."""

    def __init__(self, context, deadline: float):
        self._context, self._deadline = context, deadline

    def wrap_socket(self, sock, *args, **kwargs):
        sock.settimeout(_time_left(self._deadline))
        return self._context.wrap_socket(sock, *args, **kwargs)

    def __getattr__(self, name):
        return getattr(self._context, name)


class _TimedConnection:
    """An HTTP(S) connection made for one request with one deadline: connecting (to every address the host resolves to,
    in turn), the TLS handshake and every send wait only for what is left of the request's time, and the answer is read
    through a `_TimedResponse` (mixed into the library's classes)."""

    def __init__(self, *args, deadline: float, **kwargs):
        super().__init__(*args, **kwargs)
        self._deadline = deadline
        self.response_class = functools.partial(_TimedResponse, deadline=deadline)
        self._create_connection = self._connect_within
        context = getattr(self, "_context", None)
        if context is not None:                          # HTTPS: its handshake waits only for what is left
            self._context = _HandshakeWithin(context, deadline)

    def _connect_within(self, address, timeout=None, source_address=None, *args, **kwargs):
        """What `socket.create_connection` does, within the deadline: the host is resolved once and its addresses are
        tried in turn, each with only what is left of the request's time (the library gives each one a whole timeout,
        so a host with several addresses that never answer would hold a request for a multiple of it). Name resolution
        is the system's own and is not cut short, but nothing is tried once the deadline has passed. The last failure
        is raised when no address could be connected to."""
        host, port = address[0], address[1]
        failure = None
        for family, kind, protocol, _name, where in socket.getaddrinfo(host, port, 0, socket.SOCK_STREAM):
            left = _time_left(self._deadline)
            sock = socket.socket(family, kind, protocol)
            try:
                sock.settimeout(left)
                if source_address:
                    sock.bind(source_address)
                sock.connect(where)
            except OSError as error:
                sock.close()
                failure = error
                continue
            return sock
        if failure is not None:
            raise failure
        raise OSError("the host resolves to no address")

    def connect(self) -> None:
        self.timeout = _time_left(self._deadline)   # what the library's own code may still read; the deadline decides
        super().connect()

    def send(self, data) -> None:
        if self.sock is None and self.auto_open:
            self.connect()
        if self.sock is not None:
            self.sock.settimeout(_time_left(self._deadline))
        super().send(data)


@functools.lru_cache(maxsize=None)
def _timed_class(connection_class: type) -> type:
    return type(f"Timed{connection_class.__name__}", (_TimedConnection, connection_class), {})


class _OneDeadline:
    """What the HTTP and HTTPS handlers of an `Endpoint`'s opener add: the connection of a request is made with one
    deadline, the request's timeout from the moment it is opened (a request without a number for its timeout waits as
    the library does)."""

    def do_open(self, http_class, req, **kwargs):
        timeout = req.timeout
        if isinstance(timeout, (int, float)) and not isinstance(timeout, bool):
            deadline, timed = time.monotonic() + timeout, _timed_class(http_class)
            http_class = functools.partial(timed, deadline=deadline)
        return super().do_open(http_class, req, **kwargs)


class _TimedHTTP(_OneDeadline, urllib.request.HTTPHandler):
    pass


_HANDLERS = [_TimedHTTP]
if hasattr(urllib.request, "HTTPSHandler"):        # absent where Python was built without ssl
    class _TimedHTTPS(_OneDeadline, urllib.request.HTTPSHandler):
        pass
    _HANDLERS.append(_TimedHTTPS)


#: The variable the key is read from unless another is named; a named one must be SEED_<NAME> too.
KEY_VARIABLE = "SEED_LLM_API_KEY"
KEY_VARIABLE_RE = re.compile(r"\ASEED_[A-Z0-9_]{1,64}\Z")
BAD_KEY_VARIABLE = "a key variable must be named SEED_<NAME> (capital letters, digits and _)"


def resolve_api_key(variable: str = KEY_VARIABLE) -> str | None:
    """The key in the environment variable `variable`: SEED_LLM_API_KEY unless a capability names another, which must be
    a SEED_<NAME> variable too (ValueError). Other services' variables are never picked up, implicitly or by a name in a
    configuration file: a file naming one could otherwise send that secret to the endpoint it configures."""
    if not isinstance(variable, str) or not KEY_VARIABLE_RE.match(variable):
        raise ValueError(BAD_KEY_VARIABLE)
    return os.environ.get(variable) or None


MAX_RESPONSE_BYTES = 8 * 1024 * 1024        # one JSON response: a completion envelope, embeddings, an answer
MAX_AUDIO_BYTES = 32 * 1024 * 1024          # one synthesised clip


def decode_json_response(data: bytes, *, check: bool = True):
    """The JSON value of a response body, read whole by the one strict decoder of every model response
    (`theseed.llm.replies.decode_strict`, which reads a completion's reply too). A key repeated anywhere in it is a
    DuplicateKeyError: the response is ambiguous, refused as it is, never a format failure a retry would answer (an
    envelope that repeats `content` could otherwise hide the copy a gatekeeper would refuse). Not JSON (or not text) is
    a ValueError that quotes nothing; nesting past MAX_RESPONSE_DEPTH is an UnusableResponse, refused by the decoder's
    bracket pre-scan on the text before the parser runs (whatever `check` says), never a RecursionError; an integer too
    long to read is INVALID_NUMBER in its own field (`parse_int`), never the end of the whole body; with `check`, text
    that is not valid Unicode is UnusableResponse too (`check_decoded_json`). Every one of them is raised after the
    decoder's own error is gone: nothing of the body is kept in a message, an attribute or a chained exception."""
    value = failed = None
    try:
        value = decode_strict(data)
    except DuplicateKeyError:
        failed = DuplicateKeyError(REPEATED_KEY)
    except UnusableResponse as error:
        failed = type(error)(str(error))
    except RecursionError:
        failed = _UnsafeReply("nesting is too deep")
    except ValueError:
        failed = ValueError("the response is not JSON")
    if failed is not None:      # raised here, outside the handler: the decoder's error (which holds the body) is gone
        raise failed
    if check:
        check_decoded_json(value)
    return value


def encode_multipart(fields: dict[str, str], files: dict[str, tuple[str, str, bytes]]) -> tuple[bytes, str]:
    """A multipart/form-data body and its content type, with the standard library only. `fields` maps a name to a text
    value, `files` a name to (file name, content type, bytes). Names, file names and content types are the caller's own
    constants; a text value may not hold a line break. The boundary is random and absent from every part."""
    for name, value in fields.items():
        if not isinstance(value, str) or "\r" in value or "\n" in value:
            raise ValueError(f"multipart field {name} must be one line of text")
    while True:
        boundary = "seed-" + secrets.token_hex(16)
        marker = boundary.encode("ascii")
        if not any(marker in value.encode("utf-8") for value in fields.values()) and \
                not any(marker in data for _, _, data in files.values()):
            break
    out = bytearray()
    for name, value in fields.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"\r\n\r\n").encode("ascii")
        out += value.encode("utf-8") + b"\r\n"
    for name, (filename, content_type, data) in files.items():
        out += (f"--{boundary}\r\nContent-Disposition: form-data; name=\"{name}\"; filename=\"{filename}\"\r\n"
                f"Content-Type: {content_type}\r\n\r\n").encode("ascii")
        out += data + b"\r\n"
    out += f"--{boundary}--\r\n".encode("ascii")
    return bytes(out), f"multipart/form-data; boundary={boundary}"


class Endpoint:
    """One configured service endpoint, and the one HTTP client every model adapter of the SDK talks through.

    `Endpoint(base_url, api_key=None, timeout=600, user_agent=None)` checks the URL once (http or https, a host, no
    userinfo, no fragment: ValueError otherwise, whose message never quotes the value) and keeps its parsed parts;
    `url(route)` is the URL of one route below it, built from those parts (`/v1?api-version=1` and `chat/completions` give
    `/v1/chat/completions?api-version=1`), and `url(None)` the configured URL itself, its path exactly as given (for a
    service configured by its whole URL). `post` sends one request there and reads at most `limit` bytes of the answer
    (UnusableResponse when there are more), all of it within `timeout` seconds: one deadline for the whole request, a
    TransportFailure saying TimeoutError when it passes; `post_json`, `post_multipart` and `post_for_bytes` build on it.
    Every request says `User-Agent: <user_agent>` (`USER_AGENT` when None; `check_user_agent` decides what may be sent)
    and carries the extra `headers` (`check_headers`), each `{session}` in a value replaced by `session_id` (a new random
    one when None; `for_session` makes a copy that says another). Redirects are refused, environment proxies ignored, an
    error status is an HTTPError holding the status alone, and every other failure of the request or of reading its
    answer is a TransportFailure holding its category alone (`error_category` is what a report may say about any
    failure); a key or a URL that a request could not carry is refused here, when the endpoint is made, without being
    quoted. `repr()` shows the sanitised endpoint, never the key, never a header."""

    def __init__(self, base_url: str, *, api_key: str | None = None, timeout: float = 600, user_agent: str | None = None,
                 headers=None, session_id: str | None = None):
        parsed, _ = check_endpoint_url(base_url)
        if not finite_number(timeout) or not 0 < timeout <= threading.TIMEOUT_MAX:
            raise ValueError("timeout must be a positive number of seconds within the platform limit")
        if api_key is not None and api_key != "" and (not isinstance(api_key, str) or not _KEY_RE.match(api_key)):
            raise ValueError(BAD_KEY) from None
        self._base = f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}"
        self._exact = f"{parsed.scheme}://{parsed.netloc}{parsed.path or '/'}"
        self._query = parsed.query
        self.api_key, self.timeout = api_key, timeout
        self.user_agent = USER_AGENT if user_agent is None else check_user_agent(user_agent)
        self._headers = check_headers(headers)
        self._session_id = new_session_id() if session_id is None else _check_session_id(session_id)
        # credentials never follow a redirect, ambient proxy variables are ignored, an error keeps its status only, and
        # the timeout is one deadline for the whole request
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect, _QuietErrors, *_HANDLERS)
        self.opener.addheaders = []         # the library's own User-Agent is never added; every request sets ours

    def url(self, route: str | None) -> str:
        """The URL of `route` (a fixed path such as `embeddings`) below the endpoint, or of the endpoint itself when
        `route` is None (nothing appended, the path as configured); a query stays a query."""
        base = self._exact if route is None else f"{self._base}/{route}"
        return base + ("?" + self._query if self._query else "")

    @property
    def header_names(self) -> tuple[str, ...]:
        """The names of the extra headers, in order (their values are never shown)."""
        return tuple(name for name, _ in self._headers)

    @property
    def uses_session(self) -> bool:
        """Whether an extra header's value holds `{session}`."""
        return any(SESSION_PLACEHOLDER in value for _, value in self._headers)

    def for_session(self, session_id: str) -> "Endpoint":
        """This endpoint with `{session}` saying `session_id`: a copy, or this endpoint when no header holds `{session}`."""
        _check_session_id(session_id)
        if not self.uses_session or session_id == self._session_id:
            return self
        clone = copy.copy(self)
        clone._session_id = session_id
        return clone

    def post(self, route: str | None, body: bytes, content_type: str, *,
             limit: int = MAX_RESPONSE_BYTES) -> tuple[bytes, str]:
        """POST `body` to `route` (None: the endpoint itself, `url`): (the response bytes, at most `limit` of them, and the
        response's content type)."""
        headers = {"Content-Type": content_type, "User-Agent": self.user_agent}
        for name, value in self._headers:          # no extra header can be one of the above (RESERVED_HEADERS)
            headers[name] = value.replace(SESSION_PLACEHOLDER, self._session_id)
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url(route), data=body, headers=headers, method="POST")
        failed = None
        try:
            if not req.host.isascii() and not req.host.startswith("["):
                host, colon, port = req.host.partition(":")
                req.host = host.encode("idna").decode("ascii") + colon + port
            with self.opener.open(req, timeout=self.timeout) as resp:
                data = resp.read(limit + 1)
                info = getattr(resp, "headers", None)
                kind = info.get_content_type() if isinstance(info, email.message.Message) else ""
                left = getattr(resp, "length", None)        # what its Content-Length promised and has not come
                if isinstance(left, int) and left > 0 and len(data) <= limit:
                    failed = "IncompleteRead"               # the connection ended before the body did
        except urllib.error.HTTPError:
            raise                                         # a status alone: the handlers above made it so
        except Exception as failure:                      # whatever else failed, only its category goes on
            failed = error_category(failure)
        if failed is not None:                            # raised here, outside the handler: nothing chained to it
            raise TransportFailure(failed)
        if len(data) > limit:
            raise UnusableResponse(f"the response is larger than {limit} bytes")
        return data, kind

    def post_json(self, route: str | None, payload: dict, *, limit: int = MAX_RESPONSE_BYTES, check: bool = True):
        """POST `payload` as JSON (NaN and Infinity refused before anything is sent) and decode the JSON answer
        (`decode_json_response`)."""
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        data, _ = self.post(route, body, "application/json", limit=limit)
        return decode_json_response(data, check=check)

    def post_multipart(self, route: str | None, fields: dict[str, str], files: dict[str, tuple[str, str, bytes]], *,
                       limit: int = MAX_RESPONSE_BYTES):
        """POST a multipart/form-data body (`encode_multipart`) and decode the JSON answer."""
        body, content_type = encode_multipart(fields, files)
        data, _ = self.post(route, body, content_type, limit=limit)
        return decode_json_response(data)

    def post_for_bytes(self, route: str | None, payload: dict, *, limit: int = MAX_AUDIO_BYTES) -> tuple[bytes, str]:
        """POST `payload` as JSON and return the raw answer (at most `limit` bytes) and its content type."""
        body = json.dumps(payload, allow_nan=False).encode("utf-8")
        return self.post(route, body, "application/json", limit=limit)

    def shown(self) -> str:
        """The endpoint as a report may show it (`sanitize_endpoint`)."""
        return sanitize_endpoint(self._base + ("?" + self._query if self._query else ""))

    def __repr__(self) -> str:
        return f"Endpoint({self.shown()!r})"


class EndpointAdapter:
    """What every adapter on an `Endpoint` (its `endpoint`) shares: `for_session(session_id)` is the adapter for one
    Session, a copy whose `{session}` headers say that id, or the adapter itself when none of its headers holds `{session}`."""

    endpoint: Endpoint

    def for_session(self, session_id: str):
        endpoint = self.endpoint.for_session(session_id)
        if endpoint is self.endpoint:
            return self
        clone = copy.copy(self)
        clone.endpoint = endpoint
        return clone


#: limits of a JSON schema that some endpoints refuse in a `strict` one, as the words that say each instead
SCHEMA_LIMITS = {"minItems": "at least {} items", "maxItems": "at most {} items",
                 "minLength": "at least {} characters", "maxLength": "at most {} characters",
                 "minimum": "at least {}", "maximum": "at most {}"}


def without_limits(schema):
    """`schema` with every limit of `SCHEMA_LIMITS` told in the `description` of what it limits and not as a keyword: what
    keys there are, of what type and out of which values stays the endpoint's to hold, and so does a list always empty. How many and how long is held by
    whoever asked, as ever (the engine checks every reply against the schema it wrote)."""
    if isinstance(schema, list):
        return [without_limits(part) for part in schema]
    if not isinstance(schema, dict):
        return schema
    if not isinstance(schema.get("type"), (str, list)):         # the names of `properties`, not a schema: one may be called `minimum`
        return {key: without_limits(part) for key, part in schema.items()}
    if schema.get("maxItems") == 0:             # nothing may be in it: no words hold a model to that as well as a type nobody means
        return {"type": "array", "items": {"type": "null"}, "description": "always empty: []"}
    kept = {key: without_limits(part) for key, part in schema.items() if key not in SCHEMA_LIMITS}
    told = [words.format(schema[key]) for key, words in SCHEMA_LIMITS.items() if key in schema]
    if told:
        kept["description"] = "; ".join([*filter(None, [schema.get("description")]), *told])
    return kept


class OpenAICompatible(EndpointAdapter):
    """Any endpoint that serves an OpenAI-compatible `/chat/completions` API with `response_format: json_schema`: the
    `TextGeneration` the engine uses over the network. It talks through the one `Endpoint` client, whose rules hold: the
    configured endpoint only, no redirects, no environment proxies, the key from SEED_LLM_API_KEY (or the variable a
    capability names), the URL built from its parsed parts, userinfo and fragments refused, the response read up to a
    limit, and an error saying its category and HTTP status, never its message."""

    tells_usage = True                          # every request it sends is told to a recorder (`theseed.llm.usage`)

    def __init__(self, base_url: str, model: str, api_key: str | None = None, temperature: float | None = 0.8,
                 max_tokens: int = DEFAULT_MAX_TOKENS, extra: dict | None = None, timeout: int = 600, *,
                 user_agent: str | None = None, headers=None, session_id: str | None = None,
                 extra_by_call: dict[str, dict] | None = None, schema_limits: bool = True):
        self.endpoint = Endpoint(base_url, api_key=api_key, timeout=timeout, user_agent=user_agent, headers=headers,
                                 session_id=session_id)
        self.url = self.endpoint.url("chat/completions")
        #: a `temperature` of None: the model takes none, so none is sent, not even the one a call asks for
        self.model, self.temperature = model, temperature
        self.schema_limits = schema_limits      # False: the endpoint refuses them (`without_limits`)
        #: what the calls of one name (`chat_json`'s) carry besides, over what `extra` gives every call: a planner may
        #: think where a writer does not. A name that is not here sends what it always did.
        self.extra_by_call = extra_by_call or {}
        try:
            for fields in (extra or {}, *self.extra_by_call.values()):
                check_extra_body(fields)
        except ValueError as e:
            raise ValueError(f"extra request body {e}") from None
        self.max_tokens, self.extra = max_tokens, extra or {}
        self.opener = self.endpoint.opener

    @property
    def api_key(self) -> str | None:
        return self.endpoint.api_key

    @property
    def timeout(self):
        return self.endpoint.timeout

    def capabilities(self) -> Capability:
        return Capability(configured=True)

    def __repr__(self) -> str:
        return f"OpenAICompatible({self.endpoint.shown()!r}, model={self.model!r})"

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        # The fields this client controls come last, so nothing in `extra` can replace them
        # (the constructor refuses such keys; this order keeps that true even if `extra` is changed later).
        extra = {**self.extra, **self.extra_by_call[name]} if name in self.extra_by_call else self.extra
        body = {**request_parameters(extra, self.max_tokens),
                "model": self.model, "messages": messages,
                "temperature": self.temperature if temperature is None else temperature,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": name, "strict": True,
                                                    "schema": schema if self.schema_limits else without_limits(schema)}}}
        if self.temperature is None:
            del body["temperature"]
        # The envelope is not checked as a whole (its nesting depth still is, by the decoder): only the content is used,
        # and `parse_model_json` checks it while keeping the object it could decode, so that an unusable reply is still
        # judged.
        with watched("text", name, self.model) as call:
            data = call.answer = self.endpoint.post_json("chat/completions", body, check=False)
            choices = data.get("choices") if isinstance(data, dict) else None
            choice = choices[0] if isinstance(choices, list) and choices and isinstance(choices[0], dict) else {}
            call.cut = choice.get("finish_reason") == "length"
            message = choice.get("message")
            content = message.get("content") if isinstance(message, dict) else None
            try:
                if not isinstance(content, str):
                    raise ValueError("malformed completion envelope")
                text = THINK_RE.sub("", content, count=1).strip() if content.lstrip().startswith("<think>") else content.strip()
                text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
                return parse_model_json(text)
            except ValueError as failure:
                # what the reply itself cannot say: whether it was cut at the limit of its length, or never came. A code
                # (`reply_fault`), nothing of the reply
                if choice.get("finish_reason") == "length":
                    failure.fault = "cut"
                elif content is None or isinstance(content, str) and not content.strip():
                    failure.fault = "empty"
                raise


def reply_fault(failure: BaseException, default: str = "json") -> str:
    """What was wrong with a reply no usable object came of, as a code for the host's records: "cut" (the model stopped
    at the limit of its length: `max_tokens` is too small for what it thinks and writes), "empty" (it answered with
    nothing), else `default`."""
    fault = getattr(failure, "fault", None)
    return fault if fault in ("cut", "empty") else default


DECODE_ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError)


# Transport/provider failures (429, timeouts, refused connections) also consume the attempt budget.
TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError)


def error_category(e: BaseException) -> str:
    """All that a report, a player's screen or a prompt may say about a failed call: the exception's class and, for an
    HTTP error, its status code. Never the message and never a URL: a refused redirect names its destination, an
    invalid URL echoes part of itself, and either can carry a credential or a token (userinfo, query string)."""
    if isinstance(e, TransportFailure):
        return e.category
    name = type(e).__name__
    if isinstance(e, urllib.error.HTTPError):
        code = e.code
        return f"{name}, HTTP {code}" if isinstance(code, int) and 100 <= code <= 599 else name
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, BaseException):
        return f"{name} ({type(e.reason).__name__})"
    return name
