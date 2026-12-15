"""A model's reply is untrusted input: decoded strictly, so that every failure is a handled one.

Invalid JSON, duplicate keys, a complete object followed by other text or wrapped in one-element arrays, an integer too
long to read, nesting past what any code that walks the result can follow, and text that is not valid Unicode all come
out as classes the engine handles (and judges, when an object can be identified), never as an error that ends a run.

The object of a reply is found by one helper, `reply_object`, wherever a reply is decoded: the reply's text
(`parse_model_json`) and a value a model hands back already decoded (`unwrap`). It looks through at most MAX_WRAPPING
one-element arrays; an object wrapped deeper is `WrappedTooDeep`, refused as it is (like a repeated key), never a
decoding failure that a retry would answer. Integers are read by `theseed.core.numeric.parse_int`: one too long to
read is INVALID_NUMBER in its own field, so it can never cost the reply around it its judgement.
"""

from __future__ import annotations

import json

from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse, WrappedTooDeep
from theseed.core.numeric import parse_int
from theseed.core.text import _show, has_unpaired_surrogate


MAX_RESPONSE_DEPTH = 16      # nesting a decoded response may have; the schemas the engine sends are four levels deep at most
MAX_WRAPPING = 8             # one-element arrays around a reply's object that are looked through to judge it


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


def reply_object(value) -> tuple[dict | None, int]:
    """(the object a decoded reply holds, how many one-element arrays were around it): the value itself when it is an
    object (0), the object inside one to MAX_WRAPPING one-element arrays, else (None, 0). An object inside more of them
    raises WrappedTooDeep. The chain is walked to its end (a loop, bounded by what the decoder could decode)."""
    layers = 0
    while isinstance(value, list) and len(value) == 1:
        value = value[0]
        layers += 1
    if not isinstance(value, dict):
        return None, 0
    if layers > MAX_WRAPPING:
        raise WrappedTooDeep(f"the object is wrapped in more than {MAX_WRAPPING} one-element arrays")
    return value, layers


def _decoder() -> json.JSONDecoder:
    return json.JSONDecoder(object_pairs_hook=_pairs_hook, parse_int=parse_int)


def parse_model_json(text: str):
    """The JSON value in a model's reply text. The failures of untrusted input are all handled ones: invalid JSON,
    duplicate keys and a complete object followed by other text keep their classes (`MalformedResponse` carries the
    object, so the gatekeeper still judges it), and nesting past the parser's limit, nesting past MAX_RESPONSE_DEPTH and
    text that is not valid Unicode are `UnusableResponse`, never a `RecursionError` that would end the whole run. The
    defects may come together: an object inside one-element arrays (up to MAX_WRAPPING of them) *and* followed by other
    text is still that object, judged the same way, and an integer too long to read is INVALID_NUMBER in its own field,
    so no combination of wrappers or numbers turns a proposal the gatekeeper would refuse into a decoding failure that
    earns a retry. An object wrapped deeper is WrappedTooDeep."""
    decoder = _decoder()
    failure = obj = None
    try:
        try:
            obj = decoder.decode(text)
        except json.JSONDecodeError as caught:      # perhaps a complete value, then other text: what is that value?
            failure = caught
            try:
                obj, _ = decoder.raw_decode(text, json.decoder.WHITESPACE.match(text, 0).end())
            except json.JSONDecodeError:
                obj = None
    except RecursionError:      # nothing was decoded: there is no object to judge
        raise UnusableResponse("nesting is too deep") from None
    candidate, layers = reply_object(obj)            # outside every handler: WrappedTooDeep carries no other error
    if failure is not None and candidate is None:   # nothing to judge in what was found: the plain decoding failure
        raise failure
    try:
        check_decoded_json(obj)
    except UnusableResponse as e:
        e.candidate = candidate
        raise
    if failure is not None:
        raise MalformedResponse("trailing text after the JSON value", candidate)
    if layers:
        raise MalformedResponse("JSON object wrapped in an array", candidate)
    return obj


def unwrap(obj):
    """`obj` itself, unless it is an object inside one-element arrays: that is malformed, but its object is still gatekept
    (MalformedResponse carries it); inside more than MAX_WRAPPING of them, WrappedTooDeep."""
    candidate, layers = reply_object(obj)
    if layers:
        raise MalformedResponse("JSON object wrapped in an array", candidate)
    return obj
