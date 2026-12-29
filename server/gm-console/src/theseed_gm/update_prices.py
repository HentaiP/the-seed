"""Look OpenRouter's public prices up and add the ones that changed to the console's price list (`theseed_gm.prices`).

    seed-gm-prices --file PRICES                             look the prices up again
    seed-gm-prices --file PRICES --map MODEL=OPENROUTER_ID   and take up (or point elsewhere) a model of ours
    ... --map MODEL=OPENROUTER_ID --from 2026-12-20          taken up late: today's price also for the days since then
    seed-gm-prices --file PRICES --retire MODEL              no longer look a model up (its history stays)

One at a time (`alone`): a run by hand while the daily one is at it waits, and goes by the list that one wrote.
A model taken up is in the list from then on (`models`), whether there was a price of it that day or not.

The one part of the console that reaches out, and a program of its own, run by a timer: the page never imports it. It
needs no key. A price is the model's own (`pricing`, its `overrides` with it), not that of whichever provider is the
cheapest, and no batch price or discount is taken. A model that is on neither list gets the median of the providers of
its `/endpoints`. When a look-up fails the list stays as it is, and `checked` says since when.
"""

from __future__ import annotations

import argparse
import contextlib
import datetime
import http.client
import json
import os
import re
import secrets
import stat
import statistics
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from theseed.core.numeric import parse_int
from theseed.core.text import json_nesting_exceeds, safe_line
from theseed.fs import SaveRoot
from .prices import DATE_RE, FIELDS, MAX_FILE, PriceError, PriceList, entry_of, no_constant, price_of, read, unique_keys

API = "https://openrouter.ai/api/v1/"
LISTS = ("models", "embeddings/models")
MAX_ANSWER = 32 * 1024 * 1024
ANSWER_SECONDS = 60.0                           # of one answer, whole
MAX_ENTRY = 64 * 1024                           # of one entry as it is kept, its overrides with it
LOCK = ".gm-prices.lock"                        # beside the list, held from before it is read until it is written
LOCK_SECONDS = 300.0                            # how long to wait for another run (half of the unit's own time)
ID_RE = re.compile(r"\A[a-z0-9][a-z0-9._-]*/[a-z0-9][a-z0-9._-]*\Z")       # (no `:free`, `:batch`: other prices)


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, *args, **kwargs):
        return None


def fetch(route: str) -> object:
    """The `data` of one public answer of OpenRouter's; PriceError when there is none."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}), _NoRedirect)
    request = urllib.request.Request(API + route, headers={"Accept": "application/json", "User-Agent": "seed-gm-prices"})
    try:
        until, raw = time.monotonic() + ANSWER_SECONDS, bytearray()
        with opener.open(request, timeout=15) as answer:
            if answer.headers.get_content_type() != "application/json":
                raise PriceError(f"{route}: not JSON")
            while len(raw) <= MAX_ANSWER and (got := answer.read1(256 * 1024)):
                raw += got
                if time.monotonic() > until:
                    raise TimeoutError
    except PriceError:
        raise
    except (OSError, http.client.HTTPException, ValueError) as failure:       # (a URLError is an OSError)
        if isinstance(failure, urllib.error.HTTPError):
            failure.close()
        raise PriceError(f"{route}: {type(failure).__name__}") from None
    try:
        if len(raw) > MAX_ANSWER:
            raise ValueError("too large")
        text = raw.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("too deep")
        return json.loads(text, parse_constant=no_constant, parse_int=parse_int, object_pairs_hook=unique_keys)["data"]
    except (UnicodeDecodeError, ValueError, KeyError, TypeError, RecursionError):
        raise PriceError(f"{route}: not an answer about models") from None


def look_up(ids, get=fetch) -> tuple[dict[str, dict], dict[str, str]]:
    """({id: its prices, as an entry holds them}, {id: why there are none})."""
    ids = tuple(ids)
    if any(not isinstance(ident, str) or not ID_RE.fullmatch(ident) for ident in ids):
        raise PriceError("a model id must be vendor/name")
    listed, trouble = {}, {}
    for route in LISTS:
        try:
            data = get(route)
            if not isinstance(data, list):
                raise PriceError(f"{route}: not a list of models")
            for one in data:
                if isinstance(one, dict) and isinstance(one.get("id"), str):
                    listed.setdefault(one["id"], one.get("pricing"))
        except PriceError as failure:
            trouble[route] = str(failure)
    found, missing = {}, {}
    for ident in ids:
        try:
            if ident in listed:
                pricing = listed[ident]
                if not isinstance(pricing, dict):
                    raise PriceError(f"{ident}: not a price")
                given = {key: pricing.get(name) for key, name in FIELDS.items()}
                if pricing.get("overrides"):
                    given["overrides"] = pricing["overrides"]
            elif trouble:                         # (it may be on the list that did not come)
                raise PriceError("; ".join(trouble.values()))
            else:
                given = _median(get(f"models/{ident}/endpoints"))
            given = {k: v for k, v in given.items() if v is not None}
            try:                                  # as it will be written: what cannot be is this one's trouble, not the list's
                size = len(json.dumps(given, ensure_ascii=False, allow_nan=False).encode("utf-8"))
            except UnicodeEncodeError:            # (half a character: JSON says it, UTF-8 does not)
                raise PriceError(f"{ident}: text that is none") from None
            except (ValueError, TypeError):       # (1e999, or a number too long to read: `parse_int`)
                raise PriceError(f"{ident}: a number that is none") from None
            if size > MAX_ENTRY:
                raise PriceError(f"{ident}: more than a price")
            entry_of({"model": "x", "id": ident, "from": "2000-01-01", **given})
            found[ident] = given
        except PriceError as failure:
            missing[ident] = str(failure)
    return found, missing


def _median(data) -> dict:
    """The median of what each provider asks, price by price."""
    endpoints = data.get("endpoints") if isinstance(data, dict) else None
    prices = [e["pricing"] for e in endpoints if isinstance(e, dict) and isinstance(e.get("pricing"), dict)] \
        if isinstance(endpoints, list) else []
    out = {}
    for key, name in FIELDS.items():
        stated = [n for n in (price_of(p.get(name)) for p in prices) if n is not None]
        out[key] = f"{statistics.median(stated):.12f}".rstrip("0").rstrip(".") if stated else None
    return out


def _same(entry: dict, given: dict) -> bool:
    """Whether two entries say the same. Of the overrides, as they are written: `900.0` is no hour and `900` is one (`prices._minutes`),
    and `true` is neither, though Python calls them equal."""
    return all(price_of(entry.get(k)) == price_of(given.get(k)) for k in FIELDS) \
        and json.dumps(entry.get("overrides") or [], sort_keys=True) == json.dumps(given.get("overrides") or [], sort_keys=True)


def _noon(day: str) -> float:
    return datetime.datetime.fromisoformat(f"{day}T12:00:00+00:00").timestamp()


def update(data: dict, mapped: dict[str, str], today: str, get=fetch, *, since: str | None = None,
           retire=()) -> tuple[dict, list[str], list[str]]:
    """(the list with every price looked up again, what was added, what went wrong). `since`: the models of `mapped` that
    have no price for that day get the one of today from then on, until the first they have; a price that is there is
    never changed. `retire`: models that are not looked up any more, until they are mapped again."""
    known = PriceList(data)                       # one that cannot be read is not written over
    unknown = sorted(set(retire) - set(known.entries) - set(known.models))
    if unknown:
        raise PriceError(f"--retire: no such model in the list: {unknown[0]}")
    held = [m for m in sorted(mapped) if since is not None and known.entry(m, _noon(since)) is not None]
    if held:
        raise PriceError(f"--from: {held[0]} has a price for {since} already, and a price is never changed")
    retired = (known.retired | set(retire) & set(known.entries)) - set(mapped)
    latest: dict[str, dict] = {}
    for entry in sorted(data["prices"], key=lambda e: e["from"]):
        latest[entry["model"]] = entry
    ids = {model: ident for model, ident in known.models.items() if model not in set(retire)} | mapped
    found, missing = look_up(sorted(set(ids.values())), get)
    prices, checked = list(data["prices"]), dict(data.get("checked", {}))
    added, wrong = [], []
    for model, ident in sorted(ids.items()):
        given, before = found.get(ident), latest.get(model)
        if given is None:
            wrong.append(f"{model}: {missing[ident]}")
            continue
        if before is not None and before["id"] == ident and price_of(before["input"]) and not price_of(given["input"]) \
                and model not in mapped:          # (whoever maps it was told so, and takes it)
            wrong.append(f"{model}: {ident} is suddenly free; the price is left as it was (point the model at it with "
                         "--map to take it)")
            continue
        checked[model] = today
        if since is not None and model in mapped:
            prices.append({"model": model, "id": ident, "from": since, **given})
            added.append(f"{model}: {ident}, for the days since {since} at the price of today")
            before = None if since == today or not [e for e in known.entries.get(model, []) if e.since > since] else before
            if before is None:                    # (nothing later is there: it holds until a price changes)
                continue
        if before is None or before["id"] != ident or not _same(before, given):
            prices.append({"model": model, "id": ident, "from": today, **given})
            added.append(f"{model}: {ident}, {given['input']} in, {given.get('cached', '-')} cached, {given['output']} out"
                         f", {len(given.get('overrides', []))} override(s)")
    out = {**data, "models": dict(sorted(ids.items())), "checked": checked, "prices": prices}
    if retired or "retired" in data:
        out["retired"] = sorted(retired)
    return out, added, wrong


@contextlib.contextmanager
def alone(path: Path):
    """No other run reads or writes the list at `path` meanwhile; OSError when one is at it for too long."""
    root = SaveRoot.open(path.parent)
    try:
        root.hold_lock(LOCK, timeout=LOCK_SECONDS)
        yield
    finally:
        root.close()


def publish(path: Path, payload: bytes) -> None:
    """Put the list in its place, whole, for everyone to read: what it says is public, and the program that looks prices
    up is another user than the console. A link or anything else that is no file is not written through."""
    try:
        if not stat.S_ISREG(os.lstat(path).st_mode):
            raise OSError(f"{path.name} is not a regular file")
    except FileNotFoundError:
        pass
    made = path.with_name(f".{path.name}.{secrets.token_hex(6)}.tmp")
    fd = os.open(made, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0), 0o600)
    try:
        with os.fdopen(fd, "wb") as f:
            f.write(payload)
            f.flush()
            os.fsync(f.fileno())
            if hasattr(os, "fchmod"):
                os.fchmod(f.fileno(), 0o644)
        os.replace(made, path)
    except BaseException:
        made.unlink(missing_ok=True)
        raise


def main(argv: list[str] | None = None, *, get=fetch, now=time.time) -> int:
    """`seed-gm-prices`: 0 when every price was looked up, 1 when one was not (the rest is kept), 2 when nothing could
    be done."""
    parser = argparse.ArgumentParser(prog="seed-gm-prices", description="Look up OpenRouter's public prices and add those "
                                     "that changed to the GM console's price list. Needs no key.")
    parser.add_argument("--file", type=Path, action="append", default=[], required=True,
                        help="the price list (`prices` of the console's configuration); given once")
    parser.add_argument("--map", action="append", default=[], metavar="MODEL=ID",
                        help="the OpenRouter id of a model of the server's models file (looked up from then on, whether there "
                             "is a price of it today or not)")
    parser.add_argument("--from", dest="since", metavar="YYYY-MM-DD",
                        help="with --map: the price of today also holds for the days since then that have none (a model "
                             "that was in use before it was mapped); no price that is there is changed")
    parser.add_argument("--retire", action="append", default=[], metavar="MODEL",
                        help="no longer look this model up; what it was used for keeps its prices (--map takes it up again)")
    args = parser.parse_args(argv)
    if len(args.file) != 1:                     # (the unit names the list; a second --file would point elsewhere)
        print("seed-gm-prices: --file is given once: the price list is not an argument's to change", file=sys.stderr)
        return 2
    mapped = {}
    for one in args.map:
        model, _, ident = one.partition("=")
        if not model or safe_line(model) != model or not ID_RE.match(ident):
            print("seed-gm-prices: --map is MODEL=vendor/name", file=sys.stderr)
            return 2
        mapped[model] = ident
    path = args.file[0].absolute()
    try:
        with alone(path):
            try:
                data = read(path).data
            except FileNotFoundError:
                data = {"prices": []}
            today = datetime.datetime.fromtimestamp(now(), datetime.timezone.utc).strftime("%Y-%m-%d")
            if args.since is not None:
                try:
                    good = DATE_RE.match(args.since) and datetime.date.fromisoformat(args.since).isoformat() <= today
                except ValueError:
                    good = False
                if not good or not mapped:
                    raise PriceError("--from is a day up to today, given with --map")
            new, added, wrong = update(data, mapped, today, get, since=args.since, retire=args.retire)
            if new != data:
                payload = (json.dumps(new, ensure_ascii=False, indent=1, allow_nan=False) + "\n").encode("utf-8")
                if len(payload) > MAX_FILE:           # (it could not be read back)
                    raise PriceError(f"the price list would be larger than {MAX_FILE // 1024 // 1024} MiB")
                publish(path, payload)
    except (OSError, ValueError) as failure:
        detail = failure.strerror if isinstance(failure, OSError) and failure.strerror else str(failure)
        print(f"seed-gm-prices: {safe_line(detail)}", file=sys.stderr)
        return 2
    for line in added:
        print(f"added {safe_line(line)}")
    for line in wrong:
        print(f"not looked up: {safe_line(line)}", file=sys.stderr)
    print(f"{len(new['prices'])} price(s), {len(added)} added")
    return 1 if wrong else 0


if __name__ == "__main__":
    sys.exit(main())
