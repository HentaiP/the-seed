"""A model's reply is untrusted input: decoded strictly, so that every failure is a handled one.

Every response is read by one decoder, `decode_strict`: the HTTP response as a whole (`theseed.llm.client.
decode_json_response`, a completion's envelope included) and the reply text inside it (`parse_model_json`). Invalid JSON,
duplicate keys (anywhere: an envelope that repeats `content`, `message` or `choices` is as ambiguous as a reply that
repeats a field), a complete object followed by other text or wrapped in one-element arrays, an integer too long to
read, nesting past what any code that walks the result can follow, and text that is not valid Unicode all come out as
classes the engine handles (and judges, when an object can be identified), never as an error that ends a run. What is
raised carries nothing of the response: no key it repeated, no text it could not decode (a JSONDecodeError's `doc` is
empty), nothing chained to it.

The object of a reply is found by one helper, `reply_object`, wherever a reply is decoded: the reply's text
(`parse_model_json`) and a value a model hands back already decoded (`unwrap`). A reply whose start decodes to no object
(text before it: prose, a code fence, a list number, a placeholder in braces) is read again from each brace in turn, up
to MAX_BRACES_TRIED of them, for the gatekeeper only: the first object holding something found there is judged, and
the reply stays malformed. It looks through at most MAX_WRAPPING
one-element arrays; an object wrapped deeper is `WrappedTooDeep`, refused as it is (like a repeated key), never a
decoding failure that a retry would answer. Integers are read by `theseed.core.numeric.parse_int`: one too long to
read is INVALID_NUMBER in its own field, so it can never cost the reply around it its judgement.
"""

from __future__ import annotations

import json
import math

from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse, WrappedTooDeep
from theseed.core.numeric import parse_int
from theseed.core.text import MAX_JSON_DEPTH, _nesting_exceeds, has_unpaired_surrogate, json_nesting_exceeds


MAX_RESPONSE_DEPTH = MAX_JSON_DEPTH      # nesting a decoded response may have; the schemas the engine sends are four levels deep at most
MAX_CANDIDATE_DEPTH = 128    # leave room to judge an over-deep proposal before refusing the reply
MAX_WRAPPING = 8             # one-element arrays around a reply's object that are looked through to judge it
MAX_BRACES_TRIED = 16        # braces after text before the object that a reply is read from, in turn, to find it


class _UnsafeReply(UnusableResponse):
    """The reply is too deep to judge or contains a non-finite number. Never ask for a new proposal."""


def check_decoded_json(obj) -> None:
    """Refuse a decoded model response that nests deeper than MAX_RESPONSE_DEPTH or holds an unpaired surrogate. Both
    decode without complaint (`"\\ud800"` is valid JSON to Python's parser) and fail later: a deep structure when the
    first recursive helper walks it, a surrogate when a report, a request or a terminal has to encode it. Iterative, so
    the check itself cannot be the thing that overflows."""
    stack = [(obj, 1)]
    while stack:
        node, depth = stack.pop()
        if isinstance(node, float) and not math.isfinite(node):
            raise _UnsafeReply("not a finite number")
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


#: What a repeated key is said to be: never which key (a response chooses its keys, and an exception is logged).
REPEATED_KEY = "a JSON object repeats a key"


def _pairs_hook(pairs):
    out = {}
    for k, v in pairs:
        if k in out:
            raise DuplicateKeyError(REPEATED_KEY)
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


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise _UnsafeReply("not a finite number")
    return value


def _decoder(number=_finite) -> json.JSONDecoder:
    return json.JSONDecoder(object_pairs_hook=_pairs_hook, parse_int=parse_int, parse_constant=number, parse_float=number)


def decode_strict(data):
    """The JSON value of `data` (text, or bytes in a JSON encoding), as every model response is read, its envelope and
    its reply alike: a repeated key is DuplicateKeyError, an integer too long to read INVALID_NUMBER in its own field.
    Nesting past MAX_RESPONSE_DEPTH is UnusableResponse, refused by a bracket pre-scan of the text before the parser
    runs, so the limit is the same on every Python version (a parser may have no recursion limit to hit); invalid JSON is
    the decoder's JSONDecodeError (or a UnicodeDecodeError), which the callers turn into failures that carry nothing of
    `data`."""
    if isinstance(data, (bytes, bytearray)):
        data = bytes(data).decode(json.detect_encoding(data), "surrogatepass")
    if json_nesting_exceeds(data, MAX_RESPONSE_DEPTH):
        raise _UnsafeReply("nesting is too deep")
    return _decoder().decode(data)


def _not_json(failure: json.JSONDecodeError) -> json.JSONDecodeError:
    """`failure` without the text it was decoding: the same class and position, a message of its own and an empty `doc`
    (the decoder keeps the whole reply there, which a caller that logs the error would write out)."""
    quiet = json.JSONDecodeError("the reply is not JSON", "", 0)
    quiet.pos, quiet.lineno, quiet.colno = failure.pos, failure.lineno, failure.colno
    quiet.args = (f"the reply is not JSON: line {failure.lineno} column {failure.colno} (char {failure.pos})",)
    return quiet


def parse_model_json(text: str):
    """The JSON value in a model's reply text. The failures of untrusted input are all handled ones: invalid JSON,
    duplicate keys and a complete object followed by other text keep their classes (`MalformedResponse` carries the
    object, so the gatekeeper still judges it), and nesting past the parser's limit, nesting past MAX_RESPONSE_DEPTH and
    text that is not valid Unicode are `UnusableResponse`, never a `RecursionError` that would end the whole run. The
    defects may come together: an object inside one-element arrays (up to MAX_WRAPPING of them) *and* followed by other
    text is still that object, judged the same way, and an integer too long to read is INVALID_NUMBER in its own field,
    so no combination of wrappers or numbers turns a proposal the gatekeeper would refuse into a decoding failure that
    earns a retry. A reply whose start decodes to no object, or to an empty one followed by other text, is read again
    from each brace in turn (`_after_text`): the first object holding something there is judged the same way, and the
    reply is still MalformedResponse. An object wrapped deeper is WrappedTooDeep. Nothing raised here holds the text (`_not_json`), and
    every second step runs outside the handler of the first, so no exception is chained to another."""
    start = json.decoder.WHITESPACE.match(text, 0).end()
    if text.startswith(("[", "{"), start) and _nesting_exceeds(text, MAX_CANDIDATE_DEPTH, start):
        # An array with no object cannot hide a proposal: still an ordinary format failure.
        if "{" in text:
            raise _UnsafeReply("nesting is too deep")
        raise UnusableResponse("nesting is too deep")
    non_finite = False

    def number(token):
        nonlocal non_finite
        value = float(token)
        non_finite |= not math.isfinite(value)
        return value

    decoder = _decoder(number)
    failure = obj = None
    deep = False
    try:
        obj = decoder.decode(text)
    except json.JSONDecodeError as caught:          # perhaps a complete value, then other text: what is that value?
        failure = caught
    except RecursionError:                          # nothing was decoded: there is no object to judge
        deep = True
    if failure is not None:
        try:
            obj, _ = decoder.raw_decode(text, start)
        except json.JSONDecodeError:
            obj = None
        except RecursionError:
            deep = True
    if deep:
        raise _UnsafeReply("nesting is too deep")
    candidate, layers = reply_object(obj)            # outside every handler: WrappedTooDeep carries no other error
    after_text = False
    if failure is not None and not candidate:       # no object at the start, or an empty one: the first one after it
        found = _after_text(decoder, text)
        if found is not None:
            obj, (candidate, layers), after_text = found, reply_object(found), True
    if non_finite:                                # another defect cannot make this proposal retryable
        raise _UnsafeReply("not a finite number", candidate)
    if failure is not None and candidate is None:   # nothing to judge in what was found: the plain decoding failure
        raise _not_json(failure)
    try:
        check_decoded_json(obj)
    except UnusableResponse as e:
        e.candidate = candidate
        raise
    if failure is not None:
        raise MalformedResponse("text before the JSON value" if after_text else "trailing text after the JSON value",
                                candidate)
    if layers:
        raise MalformedResponse("JSON object wrapped in an array", candidate)
    return obj


def _after_text(decoder: json.JSONDecoder, text: str):
    """The object a reply holds after text before it (prose, a code fence, a list number, a placeholder in braces), for
    the gatekeeper only (the reply stays malformed): read from each brace in turn after the start (which was read
    already), up to MAX_BRACES_TRIED of them, the first object that holds something (an empty one is no proposal, and
    the search goes on past it); None when none is found. A brace whose nesting goes past the parser's limit is passed
    over like one that decodes to nothing; when no object is found and one did, it is UnusableResponse, raised outside
    the handler. Each try reads at most the rest of the reply, so the search costs at most MAX_BRACES_TRIED readings."""
    start = json.decoder.WHITESPACE.match(text, 0).end()
    deep = False
    at = start
    for _ in range(MAX_BRACES_TRIED):
        brace = text.find("{", at + 1 if at == start else at)
        if brace < 0:
            break
        at = brace + 1
        if _nesting_exceeds(text, MAX_CANDIDATE_DEPTH, brace):
            deep = True
            continue
        try:
            obj, _ = decoder.raw_decode(text, brace)
        except json.JSONDecodeError:
            continue
        except RecursionError:
            deep = True
            continue
        if obj:                                     # a brace always decodes to an object: one that holds something
            return obj
    if deep:
        raise _UnsafeReply("nesting is too deep")
    return None


def unwrap(obj):
    """`obj` itself, unless it is an object inside one-element arrays: that is malformed, but its object is still gatekept
    (MalformedResponse carries it); inside more than MAX_WRAPPING of them, WrappedTooDeep."""
    candidate, layers = reply_object(obj)
    if layers:
        raise MalformedResponse("JSON object wrapped in an array", candidate)
    return obj
