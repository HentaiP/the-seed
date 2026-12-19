"""Canonical JSON: the one byte form of a packet that is digested and signed.

`canonical_bytes(value)` is UTF-8 JSON with the keys sorted, no whitespace (`,` and `:`), no ASCII escaping, and the
numbers in one form: an integer as an integer, a float with an integral value (`174.0`) as that integer, any other float
in Python's shortest round-trip form. What cannot be put in that form is refused (`CanonicalError`) rather than
approximated: NaN and the infinities, an integer outside +-(2**53 - 1) (what every JSON reader holds exactly), a
non-integral float whose magnitude is outside `FLOAT_RANGE` (1e-4 included up to 1e15 excluded: inside it repr() writes
plain digits, never an exponent, so another language's writer has one form to match: below 1e-4 Python writes `1e-05`),
a key that is not a string, a string with an unpaired surrogate, nesting deeper than `MAX_DEPTH`, anything that is not
JSON (a tuple, a set, bytes, None as a key).

`parse_json(data, limit=...)` is the strict reader of a packet from outside: UTF-8, one document, no repeated key, no
NaN or Infinity literal, bounded in size and nesting. A float the reader gives back with an integral value is given back
as an int, so a packet read and canonicalised again yields the same bytes it was signed as.
"""

from __future__ import annotations

import json
import math
from typing import Any

MAX_DEPTH = 32
MAX_SAFE_INT = 2**53 - 1
FLOAT_RANGE = (1e-4, 1e15)          # magnitudes repr() writes without an exponent (it uses one below 1e-4)
MAX_PACKET_BYTES = 262_144          # one packet file


class CanonicalError(ValueError):
    """A value that has no canonical JSON form (the message says where and why)."""


class NotJSON(CanonicalError):
    """`parse_json`: text that does not parse as one JSON document (cut off, or not JSON at all). Its other
    CanonicalErrors refuse what does parse, or what is not text: a repeated key, NaN, nesting too deep, not UTF-8."""


def normalise(value: Any, where: str = "$", depth: int = 0) -> Any:
    """`value` with every number in its canonical form, or CanonicalError."""
    if depth > MAX_DEPTH:
        raise CanonicalError(f"{where}: nested deeper than {MAX_DEPTH} levels")
    if value is None or isinstance(value, bool):
        return value
    if isinstance(value, int):
        if not -MAX_SAFE_INT <= value <= MAX_SAFE_INT:
            raise CanonicalError(f"{where}: integer outside +-(2**53 - 1)")
        return value
    if isinstance(value, float):
        if math.isnan(value) or math.isinf(value):
            raise CanonicalError(f"{where}: NaN and Infinity are not JSON numbers")
        if value == int(value):
            return normalise(int(value), where, depth)
        low, high = FLOAT_RANGE
        if not low <= abs(value) < high:
            raise CanonicalError(f"{where}: number out of the range a packet can hold")
        return value
    if isinstance(value, str):
        try:
            value.encode("utf-8")
        except UnicodeEncodeError:
            raise CanonicalError(f"{where}: text with an unpaired surrogate") from None
        return value
    if isinstance(value, dict):
        out = {}
        for key, item in value.items():
            if not isinstance(key, str):
                raise CanonicalError(f"{where}: an object key is not a string")
            normalise(key, f"{where} key", depth + 1)
            out[key] = normalise(item, f"{where}.{key}"[:120], depth + 1)
        return out
    if isinstance(value, list):
        return [normalise(item, f"{where}[{i}]", depth + 1) for i, item in enumerate(value)]
    raise CanonicalError(f"{where}: {type(value).__name__} is not a JSON value")


def canonical_bytes(value: Any) -> bytes:
    """The canonical JSON of `value` (see the module docstring), or CanonicalError."""
    return json.dumps(normalise(value), sort_keys=True, separators=(",", ":"), ensure_ascii=False,
                      allow_nan=False).encode("utf-8")


def _unique_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise CanonicalError("a key is repeated")
        out[key] = value
    return out


def _no_constant(name: str):
    raise CanonicalError(f"{name} is not a JSON number")


def _too_deep(text: str) -> bool:
    if text.count("[") + text.count("{") <= MAX_DEPTH:     # never deeper than it opens: no need to walk it
        return False
    depth = 0
    in_string = escaped = False
    for ch in text:
        if in_string:
            if escaped:
                escaped = False
            elif ch == "\\":
                escaped = True
            elif ch == '"':
                in_string = False
        elif ch == '"':
            in_string = True
        elif ch in "[{":
            depth += 1
            if depth > MAX_DEPTH:
                return True
        elif ch in "]}":
            depth -= 1
    return False


def parse_json(data: bytes | str, *, limit: int = MAX_PACKET_BYTES) -> Any:
    """One JSON document from outside, read strictly (see the module docstring), or CanonicalError."""
    if isinstance(data, str):
        data = data.encode("utf-8", "surrogatepass")
    if len(data) > limit:
        raise CanonicalError(f"larger than {limit // 1024} KiB")
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        raise CanonicalError("not UTF-8") from None
    if _too_deep(text):
        raise CanonicalError(f"nested deeper than {MAX_DEPTH} levels")
    try:
        value = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_no_constant)
    except CanonicalError:
        raise
    except json.JSONDecodeError:
        raise NotJSON("not one valid JSON document") from None
    except (ValueError, RecursionError):            # an integer too long to read, say: it parses, and is refused
        raise CanonicalError("not one valid JSON document") from None
    return normalise(value)
