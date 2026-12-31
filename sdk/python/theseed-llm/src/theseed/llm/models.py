"""ModelSet: every capability the engine may use, in one object; whatever is not given is the Unconfigured stand-in.

    models = ModelSet(text=OpenAICompatible(url, "m"), decision=TextBackedDecision(...))
    models = ModelSet.from_config(json.loads(text))          # a configuration object (`seed play --models FILE`)

A configuration object (strict: unknown keys are refused, numbers are finite):

    {"base_url": "http://127.0.0.1:8080/v1",          default endpoint of every capability
     "api_key_env": "SEED_LLM_API_KEY",               default key variable (SEED_<NAME>)
     "user_agent": "my-game/1.0",                     default User-Agent (otherwise the-seed/<version>)
     "text":          {"model": "...", "temperature": 0.8, "max_tokens": 1200, "extra_body": {...},
                       "headers": {"X-Example-Session": "{session}"}},
                       (and "extra_body_by_call": {"turn_plan": {...}, "turn": {...}}: see `TEXT_CALLS`)
                       ("temperature": null for a model that takes none; "schema_limits": false for an endpoint
                       that refuses maxItems and the like: see `without_limits`)
     "decision":      {"via": "text"}  or  {"model": "..."}           (a dedicated service: POST <base>/decide)
                      or  {"model": "...", "endpoint": "https://host/path"}   (a typed-questions service at that URL)
     "embedding":     {"model": "...", "dimensions": 256}     (POST <base>/embeddings; or "endpoint": its whole URL)
     "speech":        {"model": "...", "voice": "..."},
     "transcription": {"model": "..."}}

Every capability section may also set its own `base_url`, `api_key_env`, `timeout` and `user_agent`, and `headers`: extra
request headers of that capability only (`check_headers`: no credentials or framing headers, values never shown; every
`{session}` in a value becomes an id made once per Session, `bind_session`). A section without a `model` (and
a decision without `via: text`) leaves that capability unconfigured. Keys are never written in a configuration: it names
the environment variable that holds one, and only a SEED_<NAME> variable may be named. Model names are opaque strings:
nothing here, or anywhere in the engine, branches on one.
"""

from __future__ import annotations

import json
import math
import os
from collections.abc import Mapping
from dataclasses import dataclass

from theseed.core.numeric import finite_number
from theseed.core.text import decoded_nodes, json_nesting_exceeds

from .adapters import OpenAIEmbedding, OpenAISpeech, OpenAITranscription
from .client import (BAD_KEY_VARIABLE, DEFAULT_MAX_TOKENS, KEY_VARIABLE, KEY_VARIABLE_RE, OpenAICompatible, bind_session,
                     check_extra_body, check_headers, check_user_agent)
from .contracts import (UnconfiguredDecision, UnconfiguredEmbedding, UnconfiguredSpeech, UnconfiguredText,
                        UnconfiguredTranscription, is_configured)
from .decision import DecisionHTTP, TextBackedDecision, TypedQuestionsHTTP
from .replies import MAX_RESPONSE_DEPTH, _pairs_hook, check_decoded_json

CAPABILITIES = ("text", "decision", "embedding", "speech", "transcription")
_STAND_INS = {"text": UnconfiguredText, "decision": UnconfiguredDecision, "embedding": UnconfiguredEmbedding,
              "speech": UnconfiguredSpeech, "transcription": UnconfiguredTranscription}
_COMMON = {"model", "base_url", "api_key_env", "timeout", "user_agent", "headers"}       # headers: never at the top
#: the text calls a configuration may give request fields of their own (`extra_body_by_call`), by the name each is asked
#: with: a turn's plan and its narration, a decision answered `via: text`, a server's support reply. Any other is refused:
#: a name misspelt would otherwise change nothing and say nothing
TEXT_CALLS = ("turn_plan", "turn", "decision", "support_reply")
_SECTION_KEYS = {"text": _COMMON | {"temperature", "max_tokens", "extra_body", "extra_body_by_call", "schema_limits"},
                 "decision": _COMMON | {"via", "temperature", "endpoint"},
                 "embedding": _COMMON | {"dimensions", "endpoint"},
                 "speech": _COMMON | {"voice"},
                 "transcription": set(_COMMON)}
_TOP_KEYS = {"base_url", "api_key_env", "timeout", "user_agent", *CAPABILITIES}
MAX_CONFIG_BYTES = 65_536


@dataclass(frozen=True)
class ModelSet:
    """The five capabilities (`text`, `decision`, `embedding`, `speech`, `transcription`); None becomes the Unconfigured
    stand-in, so every one of them can always be asked what it can do."""

    text: object = None
    decision: object = None
    embedding: object = None
    speech: object = None
    transcription: object = None

    def __post_init__(self):
        for name, stand_in in _STAND_INS.items():
            if getattr(self, name) is None:
                object.__setattr__(self, name, stand_in())

    def configured(self) -> dict[str, bool]:
        """Which capabilities a model serves."""
        return {name: is_configured(getattr(self, name)) for name in CAPABILITIES}

    def for_session(self, session_id: str) -> "ModelSet":
        """The set for one Session: every capability bound to `session_id` (`bind_session`); this set when none changes."""
        bound = {name: bind_session(getattr(self, name), session_id) for name in CAPABILITIES}
        return self if all(bound[name] is getattr(self, name) for name in CAPABILITIES) else ModelSet(**bound)

    @classmethod
    def from_config(cls, config: Mapping | None, *, environ: Mapping | None = None) -> "ModelSet":
        """The ModelSet a configuration object describes (see the module docstring); ValueError names the section and
        the rule, never a value (a URL can carry a credential)."""
        return _build(config or {}, os.environ if environ is None else environ)


def parse_config(text: str) -> dict:
    """A configuration file's text as an object: JSON, at most MAX_CONFIG_BYTES, no repeated keys, no NaN or Infinity,
    nested at most as deep as a model response may be. ValueError otherwise."""
    if len(text.encode("utf-8", "replace")) > MAX_CONFIG_BYTES:
        raise ValueError(f"the models file is larger than {MAX_CONFIG_BYTES // 1024} KiB")
    try:
        if json_nesting_exceeds(text, MAX_RESPONSE_DEPTH):
            raise ValueError("nesting is too deep")
        config = json.loads(text, object_pairs_hook=_pairs_hook, parse_constant=_no_constant)
        check_decoded_json(config)
    except (ValueError, RecursionError):
        config = None
    if not isinstance(config, dict):
        raise ValueError("the models file must be one JSON object (no repeated keys, no NaN)")
    return config


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _text(value, label: str) -> str:
    if not isinstance(value, str) or not value.strip() or not value.isprintable():
        raise ValueError(f"{label} must be one line of printable text")
    return value


def _number(value, label: str, low: float, high: float, integer: bool = False):
    if not finite_number(value) or (integer and not isinstance(value, int)) or not low <= value <= high:
        kind = "an integer" if integer else "a number"
        raise ValueError(f"{label} must be {kind} from {low:g} to {high:g}")
    return value


def _build(config: Mapping, environ: Mapping) -> ModelSet:
    if not isinstance(config, Mapping):
        raise ValueError("the configuration must be an object")
    if "api_key" in config:
        raise ValueError("keys are never written in a configuration: name the variable that holds one in api_key_env")
    unknown = sorted(str(k) for k in set(config) - _TOP_KEYS)
    if unknown:
        raise ValueError(f"unknown keys {unknown}; the configuration takes {sorted(_TOP_KEYS)}")
    defaults = {k: config[k] for k in ("base_url", "api_key_env", "timeout", "user_agent") if k in config}
    sections = {}
    for name in CAPABILITIES:
        section = config.get(name)
        if section is None:
            continue
        if not isinstance(section, Mapping):
            raise ValueError(f"{name}: the section must be an object")
        if "api_key" in section:
            raise ValueError(f"{name}: keys are never written in a configuration: name the variable in api_key_env")
        unknown = sorted(str(k) for k in set(section) - _SECTION_KEYS[name])
        if unknown:
            raise ValueError(f"{name}: unknown keys {unknown}; the section takes {sorted(_SECTION_KEYS[name])}")
        if "endpoint" in section and "base_url" in section:
            raise ValueError(f"{name}: give the endpoint (the whole URL) or a base_url, not both")
        sections[name] = {**defaults, **section}
    built = {}
    for name in ("text", "embedding", "speech", "transcription"):
        section = sections.get(name)
        if section is not None and "model" in section:
            try:
                built[name] = _make(name, section, environ)
            except ValueError as problem:
                raise ValueError(f"{name}: {problem}") from None
    decision = sections.get("decision")
    if decision is not None:
        via = decision.get("via", "http")
        if via == "text":
            if "text" not in built:
                raise ValueError("decision: via text needs a configured text model")
            if "headers" in config["decision"]:
                raise ValueError("decision: via text sends what the text model sends; give headers in the text section")
            if "endpoint" in config["decision"]:
                raise ValueError("decision: via text and an endpoint do not go together")
            temperature = _number(decision.get("temperature", 0.0), "decision: temperature", 0, 2)
            built["decision"] = TextBackedDecision(built["text"], temperature)
        elif via != "http":
            raise ValueError("decision: via is text or http")
        elif "endpoint" in decision:
            if "model" not in decision:
                raise ValueError("decision: a typed-questions endpoint needs a model")
            try:
                built["decision"] = _make("decision", decision, environ)
            except ValueError as problem:
                raise ValueError(f"decision: {problem}") from None
        elif "model" in decision:
            try:
                built["decision"] = _make("decision", decision, environ)
            except ValueError as problem:
                raise ValueError(f"decision: {problem}") from None
    return ModelSet(**built)


def _key(section: Mapping, environ: Mapping) -> str | None:
    variable = section.get("api_key_env", KEY_VARIABLE)
    if not isinstance(variable, str) or not KEY_VARIABLE_RE.match(variable):
        raise ValueError(BAD_KEY_VARIABLE)
    return environ.get(variable) or None


def _make(name: str, section: Mapping, environ: Mapping):
    model = _text(section["model"], "model")
    where = "endpoint" if "endpoint" in section else "base_url"       # an endpoint is the whole URL of the service
    if where not in section:
        raise ValueError("base_url is needed (in the section or at the top of the configuration)")
    base_url = section[where]
    if not isinstance(base_url, str):
        raise ValueError(f"{where} must be text")
    key = _key(section, environ)
    timeout = _number(section.get("timeout", 600 if name == "text" else 120), "timeout", 1, 3600)
    agent = {"user_agent": check_user_agent(section["user_agent"])} if "user_agent" in section else {}
    if "headers" in section:
        if not isinstance(section["headers"], Mapping):
            raise ValueError("headers must be an object of names and values")
        agent["headers"] = check_headers(dict(section["headers"]))
    if name == "text":
        extra, by_call = section.get("extra_body", {}), section.get("extra_body_by_call", {})
        if not isinstance(extra, dict):
            raise ValueError("extra_body must be an object")
        if not isinstance(by_call, dict) or not all(isinstance(fields, dict) for fields in by_call.values()):
            raise ValueError("extra_body_by_call must be an object of objects, one for each call it names")
        if set(by_call) - set(TEXT_CALLS):
            raise ValueError(f"extra_body_by_call names a call that is none of {list(TEXT_CALLS)}")
        for fields in (extra, *by_call.values()):
            check_extra_body(fields)
            if any(isinstance(n, float) and not math.isfinite(n) for n in decoded_nodes(fields)):
                raise ValueError("extra_body may not hold NaN or Infinity")
        temperature, limits = section.get("temperature", 0.8), section.get("schema_limits", True)
        if not isinstance(limits, bool):
            raise ValueError("schema_limits is true or false")
        return OpenAICompatible(base_url, model, key,
                                None if temperature is None else _number(temperature, "temperature", 0, 2),
                                _number(section.get("max_tokens", DEFAULT_MAX_TOKENS), "max_tokens", 1, 1_000_000, True),
                                extra=extra, extra_by_call=by_call, schema_limits=limits, timeout=timeout, **agent)
    if name == "decision":
        if where == "endpoint":
            return TypedQuestionsHTTP(base_url, model, api_key=key, timeout=timeout, **agent)
        return DecisionHTTP(base_url, model, api_key=key, timeout=timeout, **agent)
    if name == "embedding":
        dimensions = section.get("dimensions")
        if dimensions is not None:
            _number(dimensions, "dimensions", 1, 16_384, True)
        return OpenAIEmbedding(base_url, model, api_key=key, dimensions=dimensions, timeout=timeout,
                               route=None if where == "endpoint" else "embeddings", **agent)
    if name == "speech":
        voice = section.get("voice")
        return OpenAISpeech(base_url, model, voice=voice, api_key=key, timeout=timeout, **agent)
    return OpenAITranscription(base_url, model, api_key=key, timeout=timeout, **agent)
