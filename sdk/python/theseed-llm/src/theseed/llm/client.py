"""The one HTTP client of the SDK, and what a report may say about an endpoint, a request or a failure."""

from __future__ import annotations

import http.client
import ipaddress
import json
import math
import os
import re
import urllib.error
import urllib.parse
import urllib.request

from theseed.core.errors import UnusableResponse
from theseed.core.text import _short, decoded_nodes

from .contracts import Capability
from .replies import MAX_RESPONSE_DEPTH, _pairs_hook, check_decoded_json, parse_model_json

THINK_RE = re.compile(r"\A\s*<think>.*?</think>", re.S)
# Request fields the client sets itself; --extra-body may not carry them.
RESERVED_BODY_KEYS = ("model", "messages", "temperature", "response_format", "stream", "n", "tools", "tool_choice")
DEFAULT_MAX_TOKENS = 1200       # the client's `max_tokens` unless --extra-body sets its own


def parse_extra_body(text: str) -> dict:
    """The `--extra-body` JSON object, checked before anything runs: it must be an object without repeated
    keys, and it may not set a request field the client controls (RESERVED_BODY_KEYS), because a silently
    replaced model, message list or temperature would make the run something other than what it reports."""
    try:
        extra = json.loads(text, object_pairs_hook=_pairs_hook)
    except ValueError as e:     # JSONDecodeError and DuplicateKeyError
        raise ValueError(f"not valid JSON ({_short(e)})") from None
    except RecursionError:
        raise ValueError("not valid JSON (nesting is too deep)") from None
    if not isinstance(extra, dict):
        raise ValueError("must be a JSON object")
    try:
        check_decoded_json(extra)
    except UnusableResponse as e:
        raise ValueError(f"{e} (at most {MAX_RESPONSE_DEPTH} levels, valid Unicode text)") from None
    check_extra_body(extra)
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


UNPARSEABLE_ENDPOINT = "（無法解析的端點）"


BAD_BASE_URL = "base URL must be http(s)://host/... (the value is not echoed: it may carry credentials)"


BAD_BASE_PARTS = "base URL may not carry user:password@ credentials or a #fragment (the value is not echoed)"


def _split_endpoint(url) -> tuple[urllib.parse.SplitResult, str | None, int | None]:
    """(parts, host, port) of an endpoint URL. A URL that cannot be parsed raises a ValueError that says nothing about
    it: the parser's own message can quote the authority (and so its credentials), and an exception chain would carry
    that message along. The error is raised `from None` and outside the `except` block, so no exception is active when it
    is created and the parser's one is not even kept as its implicit context."""
    try:
        parts = urllib.parse.urlsplit(url)
        found = parts, parts.hostname, parts.port
    except (ValueError, TypeError, AttributeError):
        found = None
    if found is None:
        raise ValueError(BAD_BASE_URL) from None
    return found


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


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        # Neither the destination nor the full request URL goes into the exception: both can carry credentials or
        # tokens (userinfo, query), and an exception message travels into logs, tracebacks and reports. The status
        # code is the whole story.
        raise urllib.error.HTTPError(sanitize_endpoint(req.full_url), code, "redirect refused", headers, fp)


def resolve_api_key() -> str | None:
    """Only SEED_LLM_API_KEY. Other services' variables are never picked up implicitly."""
    return os.environ.get("SEED_LLM_API_KEY") or None


class OpenAICompatible:
    """Any endpoint that serves an OpenAI-compatible `/chat/completions` API with `response_format: json_schema`: the
    `TextGeneration` the engine uses over the network. There is one HTTP client and these are its rules: requests go to
    the configured endpoint only, redirects are refused, proxies from the environment are ignored, the key comes from
    SEED_LLM_API_KEY only, the URL is built from its parsed parts, userinfo and fragments are refused, and an error says
    its category and HTTP status, never its message."""

    def __init__(self, base_url: str, model: str, api_key: str | None = None, temperature: float = 0.8,
                 max_tokens: int = DEFAULT_MAX_TOKENS, extra: dict | None = None, timeout: int = 600):
        parsed, host, _ = _split_endpoint(base_url)     # the port is checked here too, not at the first request
        if parsed.scheme not in ("http", "https") or not host:
            raise ValueError(BAD_BASE_URL) from None
        if "@" in parsed.netloc or "#" in base_url:      # userinfo never reaches a request, and a fragment would swallow the path
            raise ValueError(BAD_BASE_PARTS) from None
        # The endpoint is appended to the path of the parsed URL; a query stays a query (`/v1?api-version=1`).
        self.url = (f"{parsed.scheme}://{parsed.netloc}{parsed.path.rstrip('/')}/chat/completions"
                    + ("?" + parsed.query if parsed.query else ""))
        self.model, self.api_key, self.temperature = model, api_key, temperature
        try:
            check_extra_body(extra or {})
        except ValueError as e:
            raise ValueError(f"extra request body {e}") from None
        self.max_tokens, self.extra, self.timeout = max_tokens, extra or {}, timeout
        # credentials never follow a redirect, and ambient proxy variables are ignored
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)

    def capabilities(self) -> Capability:
        return Capability(configured=True)

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        # The fields this client controls come last, so nothing in `extra` can replace them
        # (the constructor refuses such keys; this order keeps that true even if `extra` is changed later).
        body = {**request_parameters(self.extra, self.max_tokens),
                "model": self.model, "messages": messages,
                "temperature": self.temperature if temperature is None else temperature,
                "response_format": {"type": "json_schema",
                                    "json_schema": {"name": name, "strict": True, "schema": schema}}}
        headers = {"Content-Type": "application/json"}
        if self.api_key:
            headers["Authorization"] = f"Bearer {self.api_key}"
        req = urllib.request.Request(self.url, data=json.dumps(body, allow_nan=False).encode(), headers=headers,
                                     method="POST")
        with self.opener.open(req, timeout=self.timeout) as resp:
            try:
                data = json.load(resp)
            except RecursionError:      # an envelope nested past the parser's limit is an unusable response, not a crash
                raise UnusableResponse("nesting is too deep") from None
        choices = data.get("choices") if isinstance(data, dict) else None
        message = choices[0].get("message") if isinstance(choices, list) and choices and isinstance(choices[0], dict) else None
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str):
            raise ValueError("malformed completion envelope")
        text = THINK_RE.sub("", content, count=1).strip() if content.lstrip().startswith("<think>") else content.strip()
        text = text.removeprefix("```json").removeprefix("```").removesuffix("```").strip()
        return parse_model_json(text)


DECODE_ERRORS = (KeyError, IndexError, TypeError, ValueError, AttributeError)


# Transport/provider failures (429, timeouts, refused connections) also consume the attempt budget.
TRANSPORT_ERRORS = (urllib.error.URLError, TimeoutError, ConnectionError, http.client.HTTPException, OSError)


def error_category(e: BaseException) -> str:
    """All that a report, a player's screen or a prompt may say about a failed call: the exception's class and, for an
    HTTP error, its status code. Never the message and never a URL: a refused redirect names its destination, an
    invalid URL echoes part of itself, and either can carry a credential or a token (userinfo, query string)."""
    name = type(e).__name__
    if isinstance(e, urllib.error.HTTPError):
        code = e.code
        return f"{name}, HTTP {code}" if isinstance(code, int) and 100 <= code <= 599 else name
    if isinstance(e, urllib.error.URLError) and isinstance(e.reason, BaseException):
        return f"{name} ({type(e.reason).__name__})"
    return name
