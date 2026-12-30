"""Numbers that came from JSON (or anything else untrusted): whether one is a finite number a float can hold, and how a
JSON integer is read.

JSON integers have no size, and Python reads them exactly: an integer of 400 digits is a valid JSON number that `float()`
cannot hold, and `math.isfinite()` raises OverflowError on it instead of answering. Every check of an untrusted number
asks `finite_number` instead, so such a number is refused like any other wrong value, never an exception out of the
check. One of more than 4300 digits is worse: the interpreter refuses to convert it at all, and the decoder raises a
ValueError for the whole document. A decoder of untrusted JSON reads integers with `parse_int` instead: one of more than
MAX_INT_DIGITS digits becomes INVALID_NUMBER, a value no field takes, so it is a problem of its own field and never of
the document around it.
"""

from __future__ import annotations

import math

MAX_INT_DIGITS = 64          # digits of a JSON integer that is read as a number
#: The largest minute of a world's clock, and the largest turn: every whole number up to it is exactly a float, so nothing made
#: of one overflows. A save, a snapshot and a memory hold none past it.
MAX_NUMBER = 2 ** 53


class _InvalidNumber:
    """The type of INVALID_NUMBER: neither an int, a float nor a string, so every check of a field refuses it."""

    __slots__ = ()

    def __repr__(self) -> str:
        return "INVALID_NUMBER"

    def __str__(self) -> str:
        return "<a number too long to read>"

    def __reduce__(self):
        return "INVALID_NUMBER"


#: What `parse_int` reads an integer of more than MAX_INT_DIGITS digits as.
INVALID_NUMBER = _InvalidNumber()


def parse_int(text: str):
    """A JSON integer literal (an optional minus, then digits: what the decoder hands its `parse_int`) as an int, or
    INVALID_NUMBER when it has more than MAX_INT_DIGITS digits. The digits are counted before anything is converted, so
    the interpreter's own limit on converting long integers is never reached."""
    digits = len(text) - (1 if text[:1] == "-" else 0)
    return int(text) if digits <= MAX_INT_DIGITS else INVALID_NUMBER


def finite_number(value) -> bool:
    """Whether `value` is an int or a float (a bool is neither) that a float can hold and that is not NaN or infinite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:                 # an int too large for a float
        return False
