"""A model's reply is untrusted input: decoded strictly, so that every failure is a handled one.

Invalid JSON, duplicate keys, a complete object followed by other text or wrapped in an array, nesting past what any code
that walks the result can follow, and text that is not valid Unicode all come out as classes the engine handles (and
judges, when an object can be identified), never as an error that ends a run.
"""

from __future__ import annotations

import json

from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse
from theseed.core.text import _show, has_unpaired_surrogate


MAX_RESPONSE_DEPTH = 16      # nesting a decoded response may have; the schemas the engine sends are four levels deep at most


def check_decoded_json(obj) -> None:
    """Refuse a decoded model response that nests deeper than MAX_RESPONSE_DEPTH or holds an unpaired surrogate. Both
    decode without complaint (`"\\ud800"` is valid JSON to Python's parser) and fail later: a deep structure when the
    first recursive helper walks it, a surrogate when a report, a request or a terminal has to encode it. Iterative, so
    the check itself cannot be the thing that overflows."""
    stack = [(obj, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, str):
            if has_unpaired_surrogate(node):
                raise UnusableResponse("text that is not valid Unicode")
        elif isinstance(node, dict):
            if depth > MAX_RESPONSE_DEPTH:
                raise UnusableResponse("nesting is too deep")
            for key, value in node.items():
                stack.append((key, depth + 1))
                stack.append((value, depth + 1))
        elif isinstance(node, list):
            if depth > MAX_RESPONSE_DEPTH:
                raise UnusableResponse("nesting is too deep")
            stack.extend((item, depth + 1) for item in node)


def _pairs_hook(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise DuplicateKeyError(f"duplicate key {_show(k)} in model output")
        out[k] = v
    return out


def _wrapped(obj):
    """The object a reply holds: the value itself, or the object a one-element array wraps (what `unwrap` judges)."""
    return obj[0] if isinstance(obj, list) and len(obj) == 1 and isinstance(obj[0], dict) else obj


def parse_model_json(text: str):
    """The JSON value in a model's reply text. The failures of untrusted input are all handled ones: invalid JSON,
    duplicate keys and a complete object followed by other text keep their classes (`MalformedResponse` carries the
    object, so the gatekeeper still judges it), and nesting past the parser's limit, nesting past MAX_RESPONSE_DEPTH and
    text that is not valid Unicode are `UnusableResponse`, never a `RecursionError` that would end the whole run. The
    defects may come together: an object wrapped in a one-element array *and* followed by other text is still that
    object, judged the same way, so no combination of wrappers turns a proposal the gatekeeper would refuse into a
    decoding failure that earns a retry."""
    trailing = False
    try:
        try:
            obj = json.loads(text, object_pairs_hook=_pairs_hook)
        except json.JSONDecodeError:
            obj, _ = json.JSONDecoder(object_pairs_hook=_pairs_hook).raw_decode(text)
            if not isinstance(_wrapped(obj), dict):
                raise
            trailing = True
    except RecursionError:      # nothing was decoded: there is no object to judge
        raise UnusableResponse("nesting is too deep") from None
    candidate = _wrapped(obj)
    try:
        check_decoded_json(obj)
    except UnusableResponse as e:
        e.candidate = candidate if isinstance(candidate, dict) else None
        raise
    if trailing:
        raise MalformedResponse("trailing text after the JSON value", candidate)
    return unwrap(obj)


def unwrap(obj):
    """A one-element array holding an object is malformed, but its object is still gatekept."""
    if isinstance(obj, list) and len(obj) == 1 and isinstance(obj[0], dict):
        raise MalformedResponse("JSON object wrapped in an array", obj[0])
    return obj
