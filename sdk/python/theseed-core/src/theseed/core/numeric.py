"""Numbers that came from JSON (or anything else untrusted): whether one is a finite number a float can hold.

JSON integers have no size, and Python reads them exactly: an integer of 400 digits is a valid JSON number that `float()`
cannot hold, and `math.isfinite()` raises OverflowError on it instead of answering. Every check of an untrusted number
asks `finite_number` instead, so such a number is refused like any other wrong value, never an exception out of the
check.
"""

from __future__ import annotations

import math


def finite_number(value) -> bool:
    """Whether `value` is an int or a float (a bool is neither) that a float can hold and that is not NaN or infinite."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return False
    try:
        return math.isfinite(value)
    except OverflowError:                 # an int too large for a float
        return False
