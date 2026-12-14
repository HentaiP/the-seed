"""The Seed SDK model contracts.

`TextGeneration` is what the engine asks of a text model: one JSON object under a JSON schema per call.
`OpenAICompatible(base_url, model)` serves it over any OpenAI-compatible `/chat/completions` endpoint (one HTTP client,
with the rules its docstring lists), and `UnconfiguredText` stands in when no model is configured. A model's reply is
decoded by `parse_model_json`, whose failures are all handled ones. The engine never branches on a model's name.
"""

from .client import (DECODE_ERRORS, DEFAULT_MAX_TOKENS, RESERVED_BODY_KEYS, TRANSPORT_ERRORS, OpenAICompatible,
                     check_extra_body, error_category, parse_extra_body, request_parameters, resolve_api_key,
                     sanitize_endpoint)
from .contracts import Capability, NotConfigured, TextGeneration, UnconfiguredText, is_configured
from .replies import MAX_RESPONSE_DEPTH, check_decoded_json, parse_model_json, unwrap

__all__ = ["Capability", "DECODE_ERRORS", "DEFAULT_MAX_TOKENS", "MAX_RESPONSE_DEPTH", "NotConfigured", "OpenAICompatible",
           "RESERVED_BODY_KEYS", "TRANSPORT_ERRORS", "TextGeneration", "UnconfiguredText", "check_decoded_json",
           "check_extra_body", "error_category", "is_configured", "parse_extra_body", "parse_model_json",
           "request_parameters", "resolve_api_key", "sanitize_endpoint", "unwrap"]
