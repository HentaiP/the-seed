"""What the model usage the server recorded comes to: the tokens as it wrote them (`theseed_server.play_usage`), and
their cost by the price list (`theseed_gm.prices`) at the hour each turn or message began.

A cost is what OpenRouter lists for those tokens, whoever served them: nothing a provider said of money is in the records.
What is not known is never taken for nothing. Each cost is told with its gaps (`_amount`): `cost`, what is known of it (None
when nothing is), `gaps`, how many calls are not in it or not wholly, and `n`, of how many calls it is. A gap is a call of a
model without a price (`unpriced` names them), one that did not say what it used (`unknown`; a request that failed may be
paid for all the same), one that had not come back when the server stopped (`unfinished`), and one that did not say how much
of its input was cached where that decides the price (`no_cached`). A line, or a whole file, that cannot be read (`lost`) is a
gap in every one of them. So a cost with gaps is the least it can have been.

An average is of the turns whose cost is known whole (`whole`), at the hour they began and at any other, for the estimate
asks what they would have cost then: no gap in any call of theirs. A turn that is not one (`part`)
is counted and named, and is in no average: its missing part would be taken for nothing.

A share (of the input that was cached, of the output that was reasoning) is of the calls that said both the part and the
whole. Which day is today is the server's to say (`sure`): its files go by the time zone of its daily limits. Without its
configuration no cost is called today's, and none is summed as that of the last thirty days: its files are shown by their
own dates.
"""

from __future__ import annotations

import calendar
import datetime
import json
import os
import time

from theseed.core.text import json_nesting_exceeds, safe_line
from theseed_server.play_usage import COUNTS, PARTS

from .prices import PriceError, PriceList, read
from .store import DAMAGED, MISSING, OK, UNREADABLE, Store

DAYS = 30
#: what is added up of some calls: as the server wrote it, and what `_known` made of it
SUMS = ("n", "length", "error", "unknown", "written", "cut", *COUNTS, "cost", "low", "high", "gaps", "no_cached",
        *(f"{part}_{what}" for part in PARTS for what in ("told", "of")))
USES = ("plan", "narration", "support", "decision", "embedding", "other")
#: the uses that write text, for a line that does not say which calls did (`written`)
WRITING = ("plan", "narration", "support", "other")
SPENT = ("all", "peak", "off", "flat", "voided", "again", "support")
#: what a day without a file, or with one nobody can read, says of each of its numbers
DAILY = ("turns", "whole_turns", "part_turns", "lost", "spent", "turn_cost", "turn_low", "turn_high", "length", "input", "output")


def _count(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and 0 <= value < 1 << 53 else None


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def _whole(value) -> int:
    return _count(value) or 0


def _add(into: dict, more: dict, sign: int = 1) -> None:
    for key in SUMS:
        if more.get(key) is not None:
            into[key] = (into.get(key) or 0) + sign * more[key]
    if sign < 0 and into.get("n") == 0:
        for key in ("cost", "low", "high"):
            if key in into:
                into[key] = 0


def _known(group: dict, use: str) -> dict:
    """The counts of one group of a line, and what they say of the parts: `cached_told` of `cached_of` and the like, for a
    share; `open_input`, the input nobody said of whether it was cached, and `no_cached`, in how many calls. A line of a
    server that did not keep apart who stated a part says it of a single call alone: of several, nobody can tell whose input
    the cached part is of, a part of 0 no less than any other (its `unknown` is also a call that left out its output, or its
    input, and nothing else). Then, and where a part is larger than its whole, no share is made of it and all of the input is
    open. `cut` is how many of the calls known to write text (`written`) were cut at the limit of their length."""
    out = {k: _whole(group.get(k)) for k in ("n", "length", "error", "unknown")}
    out.update({k: _count(group.get(k)) for k in COUNTS}, open_input=0, no_cached=0)
    invalid = not out["n"] or any(group.get(k) is not None and out[k] is None for k in COUNTS)
    out["n"] = out["n"] or 1  # a group represents at least one call
    invalid |= any(k in group and (_count(group[k]) is None or group[k] > out["n"])
                   for k in ("length", "error", "unknown", "written"))
    invalid |= out["length"] + out["error"] > out["n"]
    for part, (whole, of, missing) in PARTS.items():
        total, told = out[whole] or 0, out[part]
        if missing in group:
            stated, silent = _whole(group.get(of)), _whole(group[missing])
            if (_count(group[missing]) is None or silent > out["n"] or stated > total
                    or bool(silent) != (stated < total) or stated and silent == out["n"]
                    or (told or 0) > stated or group.get(of) is not None and _count(group[of]) is None):
                invalid = True
                stated, silent = 0, out["n"]
        elif told is None:
            stated, silent = 0, out["n"] if total else 0
        else:
            stated, silent = (total, 0) if out["n"] == 1 else (0, out["n"])
        if (told or 0) > stated:
            invalid |= (told or 0) > total
            told, stated, silent = 0, 0, out["n"]
        out[f"{part}_told"], out[f"{part}_of"] = told or 0, stated
        if part == "cached":
            out["open_input"], out["no_cached"] = max(0, total - stated), silent
    written = group.get("written")                # (a line of before does not say of a decision whether a text model wrote it)
    out["written"] = _whole(written) if written is not None else out["n"] if use in WRITING else 0
    out["cut"] = out["length"] if written is not None or use in WRITING else 0
    out["inconsistent"] = invalid or out["cut"] > out["written"]
    # Contradictory parts rule out a whole turn, but add no cost gap to two explicit zero totals.
    if out["input"] == out["output"] == 0:
        out["no_cached"] = 0
    elif out["inconsistent"]:
        out["unknown"] = out["n"]
    return out


def _price(sums: dict, entry, at: float) -> None:
    """Put what some calls cost beside their counts, how many of them are not wholly in it (`gaps`), and whether that or
    what they would have cost at another hour is not known (`open`)."""
    if entry is None:
        sums["gaps"], sums["no_cached"] = sums["n"] if sums["input"] or sums["output"] else sums["unknown"], 0
        sums["open"] = sums["gaps"] > 0
        return
    rate = entry.at(at)
    sums["open"] = sums["unknown"] > 0 or sums["no_cached"] > 0 and entry.tells_cached
    if not rate.tells_cached:
        sums["no_cached"] = 0
    sums.update(cost=rate.of(sums), low=entry.low.of(sums), high=entry.high.of(sums),
                gaps=min(sums["n"], sums["unknown"] + sums["no_cached"]))


def _amount(sums: dict, lost: int = 0) -> dict:
    if not sums.get("n"):                         # nothing was asked: that is known to have cost nothing, if all could be read
        return {"cost": None if lost else 0, "gaps": lost, "n": 0}
    return {"cost": sums.get("cost"), "gaps": (sums.get("gaps") or 0) + lost, "n": sums["n"]}


def _state(groups: list[dict], unfinished: int) -> str:
    """`whole`, `part` or `none` (nothing was asked): whether the sums of a line's calls are all it cost."""
    if not any(g["n"] for g in groups) and not unfinished:
        return "none"
    return "part" if unfinished or any(g["open"] or g["inconsistent"] for g in groups) else "whole"


class Costs:
    def __init__(self, store: Store, path, log=None):
        self.store, self.path = store, path
        self.log = log or (lambda line: None)
        self.kept: tuple | None = None

    # -- the price list

    def prices(self) -> tuple[str, PriceList, object]:
        """(ok, off, missing, damaged or unreadable; the list, empty when it is not ok; what changes when it does)."""
        if self.path is None:
            return "off", PriceList(), None
        try:
            info = os.lstat(self.path)
            stamp = (info.st_ino, info.st_size, info.st_mtime_ns)
            if self.kept is None or self.kept[0] != stamp:
                self.kept = (stamp, read(self.path))
            return OK, self.kept[1], stamp
        except FileNotFoundError:
            return MISSING, PriceList(), None
        except PriceError:
            return DAMAGED, PriceList(), None
        except OSError:
            return UNREADABLE, PriceList(), None

    # -- one day

    def _take(self, prices: PriceList):
        def take(raw: bytes) -> dict:
            """{"calls": {(kind, zone, outcome, state, when, use, again, model, priced): sums}, "ended": {(kind, zone,
            outcome, state): how many}, "left": {the same: calls that had not come back}, "bad": lines that cannot be read,
            "rough": whether a price changed within an hour}. `when` is peak or off for calls whose price goes by the clock,
            flat for those with one price all day, None for those without a price. A line that corrects another is taken
            away where that one put it."""
            *lines, rest = raw.split(b"\n")
            # a last line without its end is being written, or was cut for good: looked at again when the file has changed
            calls, ended, left, bad, rough = {}, {}, {}, int(bool(rest.strip())), False
            available = {}   # multiplicity of matching, not yet reversed lines of this day
            for line in lines:
                if not line.strip():
                    continue
                try:
                    text = line.decode("utf-8")
                    if json_nesting_exceeds(text):
                        raise ValueError("too deep")
                    said = json.loads(text, parse_constant=_no_constant)
                    at = float(calendar.timegm(time.strptime(said["at"], "%Y-%m-%dT%H:%M:%SZ")))
                    kind = said["kind"] if said["kind"] in ("turn", "support") else "other"
                    zone = safe_line(said["zone"])[:120] if isinstance(said.get("zone"), str) else None
                    if not isinstance(said["outcome"], str) or (said.get("corrects") is not None
                            and not isinstance(said["corrects"]["outcome"], str)):
                        raise ValueError("not an outcome")
                    outcome = safe_line(said["outcome"])[:40]
                    was = safe_line(said["corrects"]["outcome"])[:40] if said.get("corrects") is not None else None
                    if not isinstance(said["calls"], list):
                        raise ValueError("not a list of calls")
                    groups = [g for g in said["calls"] if isinstance(g, dict)]
                    entries = [prices.entry(g["model"], at) if isinstance(g.get("model"), str) else None for g in groups]
                    key = json.dumps([said["at"], kind, said.get("zone"), said["calls"], said.get("unfinished")], sort_keys=True)
                    if was is not None:
                        if not available.get((key, said["corrects"]["outcome"])):
                            raise ValueError("unmatched correction")
                        available[key, said["corrects"]["outcome"]] -= 1
                    available[key, said["outcome"]] = available.get((key, said["outcome"]), 0) + 1
                except (UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
                    bad += 1
                    continue
                parts, unfinished = [], _whole(said.get("unfinished"))
                for group, entry in zip(groups, entries):
                    use = group.get("use") if group.get("use") in USES else "other"
                    sums = _known(group, use)
                    _price(sums, entry, at)
                    rough = rough or entry is not None and entry.rough
                    when = None if entry is None else entry.when(at) or "flat"
                    model = group["model"] if isinstance(group.get("model"), str) else ""
                    parts.append(((when, use, group.get("again") is True, model, entry is not None), sums))
                state = _state([sums for _, sums in parts], unfinished)
                for how, sign in ((outcome, 1), *(((was, -1),) if was is not None else ())):
                    key = (kind, zone, how, state)
                    ended[key] = ended.get(key, 0) + sign
                    left[key] = left.get(key, 0) + sign * unfinished
                    for rest, sums in parts:
                        _add(calls.setdefault((*key, *rest), {}), sums, sign)
            return {"calls": calls, "ended": ended, "left": left, "bad": bad, "rough": rough}
        return take

    # -- sums

    @staticmethod
    def total(days: list[dict], unread: int = 0) -> dict:
        """The numbers of some days, as a page shows them; `spent` holds each kind of cost (`_amount`). `unread`: the files of
        that time nobody can read; with the lines nobody can, they are `lost`, and every number is the least there was."""
        out = {"turns": 0, "whole_turns": 0, "part_turns": 0, "voided": 0, "support": 0, "bad": 0, "unfinished": 0,
               "rough": any(day["rough"] for day in days)}
        every: dict = {}
        turn: dict = {}
        spent: dict[str, dict] = {what: {} for what in SPENT}
        unpriced: dict[str, int] = {}
        for day in days:
            out["bad"] += day["bad"]
            for (kind, _, outcome, state), n in day["ended"].items():
                if kind == "turn":
                    out["turns"] += n
                    if state != "none":
                        out[f"{state}_turns"] += n
                    out["voided"] += n if outcome == "voided" else 0
                elif kind == "support":
                    out["support"] += n
            for (kind, _, outcome, _), n in day["left"].items():
                out["unfinished"] += n
                for what in ("all", *(("support",) if kind == "support" else ("voided",) if outcome == "voided" else ())):
                    _add(spent[what], {"n": n, "gaps": n})
            for (kind, _, outcome, state, when, _, again, model, priced), sums in day["calls"].items():
                _add(every, sums)
                if kind == "turn" and state == "whole":
                    _add(turn, sums)
                of = {"support"} if kind == "support" else set() if kind != "turn" else {"voided"} if outcome == "voided" \
                    else {"again"} if again else set()
                for what in ("all", when, *of):
                    if what is not None:
                        _add(spent[what], sums)
                if not priced and (sums.get("input") or sums.get("output")):
                    unpriced[model] = unpriced.get(model, 0) + (sums.get("input") or 0) + (sums.get("output") or 0)
        whole, out["lost"] = out["whole_turns"], out["bad"] + unread
        out.update({k: every.get(k) for k in ("cost", *COUNTS)},
                   **{k: every.get(k) or 0 for k in ("n", "length", "error", "unknown", "written", "cut", "no_cached")})
        out["spent"] = {what: _amount(sums, out["lost"]) for what, sums in spent.items()}
        out["turn_cost"], out["turn_low"], out["turn_high"] = (turn.get(k) for k in ("cost", "low", "high"))
        out["per_turn"] = turn["cost"] / whole if whole and turn.get("cost") is not None else None
        out["length_share"] = out["cut"] / out["written"] if out["written"] else None
        out["unpriced"] = [{"model": safe_line(m)[:120] or "?", "tokens": n} for m, n in sorted(unpriced.items())]
        for part in PARTS:
            of = every.get(f"{part}_of")
            out[f"{part}_share"] = every[f"{part}_told"] / of if of else None
        return out

    @staticmethod
    def _by(days: list[dict], place: int, lost: int, *, turns: bool = False, prices: PriceList | None = None) -> list[dict]:
        """The sums of some days by one part of their key, the dearest first; `turns`: of turns alone, and how many."""
        out: dict = {}
        for day in days:
            for key, sums in day["calls"].items():
                if not turns or key[0] == "turn":
                    ident = key[place]
                    row = out.setdefault(ident, {"id": ident})
                    if prices is not None:
                        row.update(id=safe_line(ident)[:120], priced=ident in prices.entries)
                    _add(row, sums)
            for key, n in day["ended"].items() if turns else ():
                if key[0] == "turn":
                    one = out.setdefault(key[place], {"id": key[place]})
                    one["turns"] = one.get("turns", 0) + n
                    _add(one, {"n": day["left"][key], "gaps": day["left"][key]})
        rows = [{"turns": None, **dict.fromkeys(SUMS), **one, **_amount(one, lost)} for one in out.values()]
        return sorted(rows, key=lambda r: (-(r["cost"] or 0), -((r["input"] or 0) + (r["output"] or 0)), str(r["id"])))

    @staticmethod
    def _uses(days: list[dict], lost: int) -> list[dict]:
        out: dict = {}
        for day in days:
            for (_, _, _, _, _, use, again, _, _), sums in day["calls"].items():
                _add(out.setdefault((use, again), {"use": use, "again": again}), sums)
        return [{**dict.fromkeys(SUMS), **out[key], **_amount(out[key], lost)} for key in sorted(out, key=lambda k: (USES.index(k[0]), k[1]))]

    # -- the pages

    def _read(self, today: str, sure: bool, now: float, prices: PriceList, version) -> tuple[str, str, dict[str, dict], set[str]]:
        """(state, the last of the DAYS shown, those of them there is a record of, those whose record cannot be read, not a line
        of it). Not `sure` which day it is for the server, the last one is the console's today or a day later, when there is
        a file of it already: never an earlier one, however long ago the last file is of."""
        names = self.store.usage_days()
        if not names.ok:
            return names.state, today, {}, set()
        days = []
        for day in names.value:
            try:
                datetime.date.fromisoformat(day)
            except ValueError:
                continue
            days.append(day)
        if not sure:
            latest = time.strftime("%Y-%m-%d", time.gmtime(now + 14 * 3600))      # (no time zone is further ahead)
            today = max([today, *(day for day in days if day <= latest)])
        first = (datetime.date.fromisoformat(today) - datetime.timedelta(days=DAYS - 1)).isoformat()
        found, unread = {}, set()
        for day in days:
            if first <= day <= today:
                one = self.store.usage(day, self._take(prices), version)
                if one.ok and one.value["ended"]:
                    found[day] = one.value
                elif one.ok and one.value["bad"] or not one.ok and one.state != MISSING:      # (an empty file is no record)
                    unread.add(day)
        return OK if found or unread else MISSING, today, found, unread

    def _today(self, last: str, sure: bool, days: dict, unread: set) -> dict:
        """`today`: the numbers of the server's day, None when there are none; `today_state`: ok, missing (nothing was
        recorded of it yet), unreadable, or unsure (which day it is for the server is not known)."""
        state = "unsure" if not sure else self._day_state(last, days, unread)
        return {"today": self.total([days[last]]) if state == OK else None, "today_state": state}

    @staticmethod
    def _day_state(day: str, days: dict, unread: set) -> str:
        return OK if day in days else UNREADABLE if day in unread else MISSING

    @staticmethod
    def _now(prices: PriceList, now: float, days: list[dict]) -> list[dict]:
        """The models in use (these last days) whose price goes by the clock: what it is now, and until when."""
        used = {key[7] for day in days for key in day["calls"]}
        out = []
        for model in sorted((set(prices.entries) - prices.retired) & used):
            entry = prices.entry(model, now)
            if entry is not None and entry.timed:
                out.append({"model": safe_line(model)[:120], "when": entry.when(now), "until": entry.next_change(now)})
        return out

    def short(self, today: str, now: float, sure: bool = True) -> dict:
        """What the overview shows. Whatever goes wrong in here is a card that says so, never a page that is none."""
        try:
            return self._short(today, now, sure)
        except Exception as failure:              # noqa: BLE001 - said on the page, and by its type in the log
            self.log(f"the model usage could not be worked out: {type(failure).__name__}")
            return {"state": UNREADABLE}

    def _short(self, today: str, now: float, sure: bool) -> dict:
        state, prices, version = self.prices()
        usage, last, days, unread = self._read(today, sure, now, prices, version)
        return {"state": usage, "prices_state": state, "unread": len(unread),
                "clock": self._now(prices, now, list(days.values())),
                **self._today(last, sure, days, unread), "month": self.total(list(days.values()), len(unread)) if sure else None}

    def page(self, today: str, now: float, sure: bool = True) -> dict:
        state, prices, version = self.prices()
        usage, last, days, unread = self._read(today, sure, now, prices, version)
        every = list(days.values())
        month = self.total(every, len(unread)) if sure else None
        summed, lost = (every, month["lost"]) if sure else ([], 0)
        listed = []
        for model in sorted(prices.entries):
            entry = prices.entry(model, now) or prices.entries[model][0]
            rate = lambda r: {"input": r.input, "cached": r.cached, "output": r.output}      # noqa: E731
            listed.append({"model": safe_line(model)[:120], "id": safe_line(entry.id)[:120], "since": entry.since,
                           "checked": prices.checked.get(model), "low": rate(entry.low),
                           "high": rate(entry.high) if entry.timed else None, "unread": entry.unread,
                           "rough": entry.rough, "retired": model in prices.retired})
        series = []
        for back in range(DAYS - 1, -1, -1):
            day = (datetime.date.fromisoformat(last) - datetime.timedelta(days=back)).isoformat()
            total = self.total([days[day]]) if day in days else dict.fromkeys(DAILY)
            series.append({"day": day, "state": self._day_state(day, days, unread), **{k: total[k] for k in DAILY}})
        return {"state": usage, "prices_state": state, "unread": len(unread), "now": now, "today_name": last if sure else None,
                "clock": self._now(prices, now, every), "prices": listed,
                "awaited": self._awaited(prices), **self._today(last, sure, days, unread),
                "month": month, "days": series, "uses": self._uses(summed, lost),
                "zones": self._by(summed, 1, lost, turns=True), "models": self._by(summed, 7, lost, prices=prices)}

    @staticmethod
    def _awaited(prices: PriceList) -> list[dict]:
        """The models whose price is still looked for: `id`, what is asked about, and `using`, the id whose price holds
        meanwhile (None: there is none)."""
        out = []
        for model, ident in sorted(prices.models.items()):
            using = prices.entries[model][-1].id if model in prices.entries else None
            if using != ident:
                out.append({"model": safe_line(model)[:120], "id": safe_line(ident)[:120],
                            "using": safe_line(using)[:120] if using is not None else None})
        return out
