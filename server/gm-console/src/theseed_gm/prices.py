"""What a token costs: a deployment's price list, by the day a price held and by the hour of the week.

    {"models": {"text-model": "vendor/text-model"}, "checked": {"text-model": "2026-12-22"}, "retired": ["an-older-model"],
     "prices": [{"model": "text-model", "id": "vendor/text-model", "from": "2026-12-22",
                 "input": "0.00000015", "cached": "0.000000003", "output": "0.0000006", "overrides": [...]}]}

`model` is the name the server's models file has, `id` OpenRouter's name of it, the prices US dollars per token, `from`
the UTC day they began. An entry is never changed: a new price is a new entry, so what was used before it goes on costing
what it did. `models` is what is looked up every day, OpenRouter's name of each model of ours, kept apart from the prices:
one there was no price of yet is asked about until there is. Of two entries of one day the later one holds. What was used before a model's first entry, or by a model
without one, has no price, which is not a price of nothing. A model on `retired` is no longer looked up; what it was used
for goes on costing what it did.

The server says the hour a turn began, not the minute. A price that changes within an hour is taken as it was when that
hour began, and says so (`Entry.rough`).

`overrides` is OpenRouter's list as it gives it. The ones that go by the clock are read here (`utc_days`, `utc_start`,
`utc_end` as HHMM, an end of 0 being the end of the day; the first that holds is taken, the entry's own price when none
does). One that goes by anything else (a prompt past some length) is kept in the file and not applied: the server's
records do not say how long each prompt was.

The list is made and kept by `theseed_gm.update_prices`, a program of its own: nothing here reaches out or writes.
"""

from __future__ import annotations

import datetime
import json
import math
import re
import time
from dataclasses import dataclass, field
from pathlib import Path

from theseed.core.text import decoded_strings, has_unpaired_surrogate, json_nesting_exceeds
from theseed.fs import PackRoot

MAX_FILE = 4 * 1024 * 1024
MAX_PRICE = 0.01                                # US dollars a token: more is no price
MAX_OVERRIDES = 200
DATE_RE = re.compile(r"\A[0-9]{4}-[0-9]{2}-[0-9]{2}\Z")
DAYS = ("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday")
CLOCK_KEYS = {"utc_days", "utc_start", "utc_end"}
#: our name of a price -> OpenRouter's
FIELDS = {"input": "prompt", "cached": "input_cache_read", "output": "completion"}
MINUTE, DAY, WEEK = 60, 86400, 7 * 86400


class PriceError(ValueError):
    """The price list, or an answer about prices, cannot be used."""


def price_of(value) -> float | None:
    """A price as a number, None for what is none (OpenRouter writes them as text, and -1 for "it varies")."""
    if isinstance(value, bool) or not isinstance(value, (str, int, float)):
        return None
    try:
        number = float(value)
    except (ValueError, OverflowError):           # (a whole number no float can hold)
        return None
    return number if math.isfinite(number) and 0 <= number <= MAX_PRICE else None


def _minutes(value, default: int) -> int | None:
    """HHMM as minutes of the day."""
    if value is None:
        return default
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= 2400 or value % 100 >= 60:
        return None
    return value // 100 * 60 + value % 100


@dataclass(frozen=True)
class Rate:
    input: float
    output: float
    cached: float | None = None                 # None: cached input costs what any other does

    @property
    def tells_cached(self) -> bool:
        """Whether it matters to the cost how much of the input was cached."""
        return self.cached is not None and self.cached != self.input

    def of(self, tokens: dict) -> float | None:
        """What a group of calls costs; None when nothing is known of what it used. The reasoning is in the output. Input
        nobody said of whether it was cached (`open_input`) is taken at the lower of the two prices: the sum is then the
        least it can have cost, and whoever shows it says so."""
        sent, back = tokens.get("input"), tokens.get("output")
        if sent is None and back is None:
            return None
        sent = sent or 0
        unsaid = min(tokens.get("open_input") or 0, sent)
        cached = min(tokens.get("cached") or 0, sent - unsaid)
        rate = self.input if self.cached is None else self.cached
        return (sent - cached - unsaid) * self.input + cached * rate + unsaid * min(rate, self.input) + (back or 0) * self.output


def _asked(rate: Rate) -> tuple[float, float, float]:
    """What a rate asks, to tell two apart and the cheaper from the dearer: one that does not state its cached input and one
    that states the price of any other input ask the same."""
    return rate.output, rate.input, rate.input if rate.cached is None else rate.cached


@dataclass(frozen=True)
class Window:
    """One override that goes by the clock."""

    days: frozenset[int]
    start: int
    end: int
    rate: Rate

    def holds(self, weekday: int, minute: int) -> bool:
        if weekday not in self.days:
            return False
        if self.start < self.end:
            return self.start <= minute < self.end
        return minute >= self.start or minute < self.end


@dataclass(frozen=True)
class Entry:
    model: str
    id: str
    since: str
    base: Rate
    windows: tuple[Window, ...] = ()
    unread: int = 0                             # overrides that go by something else than the clock
    #: the cheapest and the dearest rate of the week; the same one when the clock changes nothing
    low: Rate = field(init=False)
    high: Rate = field(init=False)
    week: tuple[Rate, ...] = field(init=False)  # every rate that holds at some hour of it

    def __post_init__(self):
        object.__setattr__(self, "week", tuple({self._rate(minute * MINUTE) for minute in self._edges()}))
        object.__setattr__(self, "low", min(self.week, key=_asked))
        object.__setattr__(self, "high", max(self.week, key=_asked))

    def _edges(self) -> list[int]:
        """Each minute of a week at which a price may change."""
        return sorted({day * 1440 + minute for day in range(7)
                       for minute in {0, *(w.start for w in self.windows), *(w.end % 1440 for w in self.windows)}})

    def _rate(self, second: float) -> Rate:
        """The rate at a second of the week, which begins on Monday 00:00 UTC."""
        minute = int(second // MINUTE) % (7 * 1440)
        return next((w.rate for w in self.windows if w.holds(minute // 1440, minute % 1440)), self.base)

    @staticmethod
    def _of_week(at: float) -> float:
        return (at + 3 * DAY) % WEEK              # (the epoch was a Thursday)

    def at(self, at: float) -> Rate:
        return self._rate(self._of_week(at))

    @property
    def timed(self) -> bool:
        return _asked(self.low) != _asked(self.high)

    @property
    def tells_cached(self) -> bool:
        """`Rate.tells_cached` at any hour of the week."""
        return any(rate.tells_cached for rate in self.week)

    @property
    def rough(self) -> bool:
        """Whether a price changes within an hour: what is known by the hour alone is then only about right."""
        return self.timed and any(minute % 60 for minute in self._edges())

    def when(self, at: float) -> str | None:
        """`peak` when the price is above the week's lowest, `off` when it is the lowest, None when the clock changes
        nothing."""
        if not self.timed:
            return None
        return "off" if _asked(self.at(at)) == _asked(self.low) else "peak"

    def next_change(self, at: float) -> float | None:
        """When `when` next says something else."""
        if not self.timed:
            return None
        monday, now = at - self._of_week(at), self.when(at)
        for week in (0, 1):
            for minute in self._edges():
                then = monday + week * WEEK + minute * MINUTE
                if then > at and self.when(then) != now:
                    return then
        return None


def _day(text) -> bool:
    try:
        return isinstance(text, str) and bool(DATE_RE.match(text)) and datetime.date.fromisoformat(text).isoformat() == text
    except ValueError:
        return False


def entry_of(given) -> Entry:
    if not isinstance(given, dict) or not all(isinstance(given.get(k), str) and given[k] for k in ("model", "id", "from")):
        raise PriceError("an entry names its model, its id and the day it began")
    if not _day(given["from"]):
        raise PriceError("an entry begins on a day (YYYY-MM-DD)")
    base = _rate_of(given, {k: k for k in FIELDS}, None)
    if base is None:
        raise PriceError("an entry states the price of the input and of the output")
    windows, unread = [], 0
    overrides = given.get("overrides") or []
    if not isinstance(overrides, list) or len(overrides) > MAX_OVERRIDES:
        raise PriceError("overrides is a list")
    for one in overrides:
        window = _window(one, base)
        if window is None:
            unread += 1
        else:
            windows.append(window)
    return Entry(given["model"], given["id"], given["from"], base, tuple(windows), unread)


def _rate_of(given: dict, names: dict, base: Rate | None) -> Rate | None:
    """The rate an object states (`names`: our name -> its), what it leaves out from `base`; None when it is none."""
    found = {}
    for key, name in names.items():
        if given.get(name) is None:
            found[key] = getattr(base, key) if base is not None else None
        else:
            found[key] = price_of(given[name])
            if found[key] is None:
                return None
    return Rate(found["input"], found["output"], found["cached"]) if None not in (found["input"], found["output"]) else None


def _window(given, base: Rate) -> Window | None:
    """An override that goes by the clock alone; None for any other."""
    if not isinstance(given, dict) or not CLOCK_KEYS & set(given):
        return None
    if any(v is not None for k, v in given.items() if k not in CLOCK_KEYS | set(FIELDS.values())):
        return None                               # it asks for something else too (min_prompt_tokens)
    days = given.get("utc_days", list(DAYS))
    start, end = _minutes(given.get("utc_start"), 0), _minutes(given.get("utc_end"), 1440)
    rate = _rate_of(given, FIELDS, base)
    if not isinstance(days, list) or not days or not all(d in DAYS for d in days) or None in (start, end, rate):
        return None
    return Window(frozenset(DAYS.index(d) for d in days), start, end or 1440, rate)


class PriceList:
    """The entries of one file."""

    def __init__(self, data: dict | None = None):
        data = {"prices": []} if data is None else data
        if not isinstance(data.get("prices"), list) or not isinstance(data.get("checked", {}), dict):
            raise PriceError("the price list is {\"prices\": [...], \"checked\": {...}}")
        self.data = data
        self.checked = {k: v for k, v in data.get("checked", {}).items() if _day(v)}
        retired = data.get("retired", [])
        if not isinstance(retired, list) or not all(isinstance(m, str) for m in retired):
            raise PriceError("retired is a list of models")
        self.retired = frozenset(retired)
        models = data.get("models", {})
        if not isinstance(models, dict) or not all(k and isinstance(v, str) and v for k, v in models.items()):
            raise PriceError("models is {our name of a model: OpenRouter's}")
        self.entries: dict[str, list[Entry]] = {}
        for given in data["prices"]:
            entry = entry_of(given)
            self.entries.setdefault(entry.model, []).append(entry)
        for entries in self.entries.values():
            entries.sort(key=lambda e: e.since)        # (stable: of one day the later in the file is the later)
        #: what is looked up: `models`, and in a list of before that was kept, what has a price
        self.models: dict[str, str] = {m: e[-1].id for m, e in self.entries.items() if m not in self.retired} | models

    def entry(self, model: str, at: float) -> Entry | None:
        """The entry that held at a time."""
        day = time.strftime("%Y-%m-%d", time.gmtime(at))
        return next((e for e in reversed(self.entries.get(model, [])) if e.since <= day), None)


def unique_keys(pairs):
    obj = dict(pairs)
    if len(obj) != len(pairs):
        raise PriceError("a repeated key")
    return obj


def no_constant(name: str):
    """(what `json.loads` asks of `NaN`, `Infinity` and `-Infinity`, which are not JSON)"""
    raise PriceError(f"{name} is not JSON")


def _number(text: str) -> float:
    """A number of the list with a point or an exponent; one no float can hold (`1e999`) would be written as `Infinity`."""
    number = float(text)
    if not math.isfinite(number):
        raise PriceError(f"{text[:20]} is no number")
    return number


def parse(raw: bytes) -> PriceList:
    try:
        text = raw.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("too deep")
        data = json.loads(text, parse_constant=no_constant, parse_float=_number, object_pairs_hook=unique_keys)
        if not isinstance(data, dict):
            raise ValueError("not an object")
        if any(map(has_unpaired_surrogate, decoded_strings(data))):       # (it could be neither written again nor shown)
            raise PriceError("half a character, \\ud800 to \\udfff")
    except PriceError as failure:                 # NaN is not even itself: an entry that holds one would be new every day
        raise PriceError(f"the price list is not JSON ({failure}): that entry is taken out by hand") from None
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise PriceError("the price list is not one JSON object") from None
    return PriceList(data)


def read(path: Path) -> PriceList:
    """The list at `path`: PriceError when it cannot be used, OSError when it cannot be read."""
    with PackRoot.open(path.parent) as root:
        return parse(root.read_bytes(path.name, limit=MAX_FILE))
