#!/usr/bin/env python3
"""What the console makes of the model usage: the price that held on the day and at the minute (peak and off-peak, by the
UTC week), the sums of a page checked against a count by hand, what has no price or could not be read said to be so, and
the program that looks prices up, against answers made here.

    python server/gm-console/tests/test_console_usage.py
"""

from __future__ import annotations

import calendar
import contextlib
import http.server
import io
import json
import shutil
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_case import CONSOLE, STONE_DISCORD, ConsoleCase  # noqa: E402

from theseed_gm import update_prices as up  # noqa: E402
from theseed_gm.prices import PriceError, PriceList, read  # noqa: E402
from theseed_gm.settings import ConfigError, from_dict  # noqa: E402
from theseed_gm.world import time_of_day  # noqa: E402

WEEKDAYS = ["monday", "tuesday", "wednesday", "thursday", "friday"]


def usd(**prices) -> dict:
    return {{"input": "prompt", "cached": "input_cache_read", "output": "completion"}[k]: v for k, v in prices.items()}


LOW = usd(input="0.00000015", cached="0.000000003", output="0.0000006")
HIGH = usd(input="0.0000003", cached="0.000000006", output="0.0000012")
#: as OpenRouter gives it: weekdays 01:00-04:00 and 06:00-10:00 UTC at twice the price
OVERRIDES = [{"utc_days": ["saturday", "sunday"], **LOW},
             *({"utc_days": WEEKDAYS, "utc_start": a, "utc_end": b, **(HIGH if peak else LOW)} for a, b, peak in
               ((0, 100, 0), (100, 400, 1), (400, 600, 0), (600, 1000, 1), (1000, 0, 0)))]


def entry(model="text-model", since="2026-12-01", **changed) -> dict:
    out = {"model": model, "id": f"vendor/{model}", "from": since, "input": "0.00000015", "cached": "0.000000003",
           "output": "0.0000006", "overrides": OVERRIDES}
    out.update(changed)
    return {k: v for k, v in out.items() if v is not None}


def utc(text: str) -> float:
    return float(calendar.timegm(time.strptime(text, "%Y-%m-%d %H:%M")))


def taipei(text: str) -> float:
    return utc(text) - 8 * 3600


class ClockTests(unittest.TestCase):
    """2026-12-25 is a Friday, 2026-12-28 a Monday."""

    def setUp(self):
        self.entry = PriceList({"prices": [entry()]}).entry("text-model", utc("2026-12-22 00:00"))

    def said(self, at: float) -> tuple:
        rate = self.entry.at(at)
        return self.entry.when(at), rate.input, rate.cached, rate.output

    def test_a_minute_before_and_after_each_edge(self):
        off, peak = ("off", 1.5e-7, 3e-9, 6e-7), ("peak", 3e-7, 6e-9, 1.2e-6)
        for edge, before, after in (("01:00", off, peak), ("04:00", peak, off), ("06:00", off, peak), ("10:00", peak, off)):
            at = utc(f"2026-12-23 {edge}")
            self.assertEqual((self.said(at - 60), self.said(at - 1), self.said(at), self.said(at + 60)),
                             (before, before, after, after), edge)

    def test_the_same_in_taipei(self):
        for clock, when in (("08:59", "off"), ("09:00", "peak"), ("11:59", "peak"), ("12:00", "off"), ("13:59", "off"),
                            ("14:00", "peak"), ("17:59", "peak"), ("18:00", "off"), ("23:59", "off")):
            self.assertEqual(self.entry.when(taipei(f"2026-12-23 {clock}")), when, clock)

    def test_friday_night_the_weekend_and_monday_morning(self):
        """The weekday is the UTC one: Saturday morning in Taipei is still Friday in UTC until 08:00, and Monday's first
        eight hours there are Sunday."""
        self.assertEqual(self.entry.when(taipei("2026-12-25 17:59")), "peak")
        for at in ("2026-12-25 18:00", "2026-12-25 23:59", "2026-12-26 00:01", "2026-12-26 07:59", "2026-12-26 09:30"):
            self.assertEqual(self.entry.when(taipei(at)), "off", at)
        for hour in range(48):
            self.assertEqual(self.entry.when(utc("2026-12-26 00:00") + hour * 3600 + 59), "off", hour)
        for at, when in (("2026-12-28 07:59", "off"), ("2026-12-28 08:59", "off"), ("2026-12-28 09:00", "peak")):
            self.assertEqual(self.entry.when(taipei(at)), when, at)

    def test_when_it_next_changes(self):
        for now, then in (("2026-12-23 00:30", "2026-12-23 01:00"), ("2026-12-23 01:00", "2026-12-23 04:00"),
                          ("2026-12-23 04:00", "2026-12-23 06:00"), ("2026-12-25 09:59", "2026-12-25 10:00"),
                          ("2026-12-25 10:00", "2026-12-28 01:00"), ("2026-12-27 23:59", "2026-12-28 01:00")):
            self.assertEqual(self.entry.next_change(utc(now)), utc(then), now)

    def test_other_shapes_of_the_same_thing(self):
        """No days: every day; no start or end: the whole day; past midnight; a price left out: the model's own."""
        one = PriceList({"prices": [entry(overrides=[{"utc_start": 2200, "utc_end": 200, "completion": "0.0000012"}])]}) \
            .entry("text-model", utc("2026-12-23 00:00"))
        self.assertEqual([one.when(utc(f"2026-12-26 {c}")) for c in ("21:59", "22:00", "23:59", "01:59", "02:00")],
                         ["off", "peak", "peak", "peak", "off"])
        self.assertEqual(one.at(utc("2026-12-26 22:00")).input, 1.5e-7)
        flat = PriceList({"prices": [entry(overrides=None)]}).entry("text-model", utc("2026-12-23 00:00"))
        self.assertEqual((flat.timed, flat.when(0), flat.next_change(0), flat.low), (False, None, None, flat.base))

    def test_a_price_whose_cached_input_alone_goes_by_the_clock(self):
        """The input and the output cost the same all day; cached input is cheap at night and costs what any other does by day."""
        night = {"utc_start": 0, "utc_end": 600, "input_cache_read": "0.000000003"}
        one = PriceList({"prices": [entry(cached=None, overrides=[night])]}).entry("text-model", utc("2026-12-23 00:00"))
        used = {"input": 1_000_000, "cached": 1_000_000, "output": 0}
        self.assertEqual((one.timed, one.tells_cached), (True, True))
        self.assertEqual([one.when(utc(f"2026-12-23 {c}")) for c in ("05:59", "06:00")], ["off", "peak"])
        self.assertEqual(one.next_change(utc("2026-12-23 05:00")), utc("2026-12-23 06:00"))
        self.assertAlmostEqual(one.low.of(used), 0.003, 12)
        self.assertAlmostEqual(one.high.of(used), 0.15, 12)

    def test_a_price_that_never_holds_decides_nothing(self):
        """The entry's own price has a discount, and every hour of the week is written over by one that has none."""
        flat = {"prompt": "0.0000002", "input_cache_read": "0.0000002", "completion": "0.0000006"}
        one = PriceList({"prices": [entry(overrides=[{"utc_start": 0, "utc_end": 1200, **flat}, {"utc_start": 1200, "utc_end": 0, **flat}])]}) \
            .entry("text-model", utc("2026-12-23 00:00"))
        self.assertEqual((one.timed, one.tells_cached, one.when(utc("2026-12-23 02:00"))), (False, False, None))
        # stating what cached input costs, the same as any other, is no other price than leaving it out
        same = PriceList({"prices": [entry(cached=None, overrides=[{"utc_start": 100, "utc_end": 400, "input_cache_read": "0.00000015"}])]}) \
            .entry("text-model", utc("2026-12-23 00:00"))
        self.assertFalse(same.timed)

    def test_what_does_not_go_by_the_clock_is_kept_and_not_applied(self):
        odd = [{"min_prompt_tokens": 272000, **HIGH}, {"min_prompt_tokens": 1, "utc_start": 0, "utc_end": 0, **HIGH},
               {"utc_days": ["someday"], **HIGH}, {"utc_start": 175, **HIGH}, "x", {"utc_start": 0, "prompt": "-1"}]
        odd.extend({"utc_start": 0, **HIGH, **extra} for extra in
                   ({"min_prompt_tokens": "200000"}, {"service_tier": "fast"}, {"region": []}, {"rule": {}}))
        one = PriceList({"prices": [entry(overrides=odd)]}).entry("text-model", utc("2026-12-23 00:00"))
        self.assertEqual((one.timed, one.unread, one.at(utc("2026-12-23 02:00"))), (False, len(odd), one.base))


class PriceTests(unittest.TestCase):
    def test_the_cost_of_some_tokens(self):
        """Cached input at its own price (or at the input's when it has none), the reasoning within the output."""
        rate = PriceList({"prices": [entry()]}).entry("text-model", utc("2026-12-23 02:00")).at(utc("2026-12-23 02:00"))
        used = {"input": 1_000_000, "cached": 600_000, "output": 100_000, "reasoning": 90_000}
        self.assertAlmostEqual(rate.of(used), 0.4 * 0.30 + 0.6 * 0.006 + 0.1 * 1.20, 12)
        plain = PriceList({"prices": [entry(cached=None, overrides=None)]}).entries["text-model"][0].base
        self.assertAlmostEqual(plain.of(used), 1.0 * 0.15 + 0.1 * 0.60, 12)
        self.assertEqual((plain.of({"input": None, "output": None}), plain.of({"input": 0, "output": 0})), (None, 0))

    def test_what_was_used_before_a_price_changed_costs_what_it_did(self):
        prices = PriceList({"prices": [entry(since="2026-12-20", output="0.000009"), entry(since="2026-12-01"),
                                       entry(since="2026-12-20", output="0.000003")]})
        got = [prices.entry("text-model", utc(d)) for d in ("2026-11-30 23:59", "2026-12-01 00:00", "2026-12-19 23:59",
                                                           "2026-12-20 00:00", "2027-05-01 00:00")]
        self.assertEqual([e and e.base.output for e in got], [None, 6e-7, 6e-7, 3e-6, 3e-6])
        self.assertIsNone(prices.entry("another", utc("2026-12-20 00:00")))

    def test_a_list_that_is_none(self):
        for bad in ({}, {"prices": {}}, {"prices": [{}]}, {"prices": [entry(since="today")]}, {"prices": [entry(input="x")]},
                    {"prices": [entry(output="-1")]}, {"prices": [entry(input="5")]}, {"prices": [entry(output=None)]},
                    {"prices": [entry(input="NaN")]}, {"prices": [entry(overrides={"a": 1})]}, {"prices": [], "checked": 1}):
            with self.assertRaises(PriceError, msg=bad):
                PriceList(bad)

    def test_the_example_is_the_list_of_today(self):
        prices = read(CONSOLE / "deploy" / "prices.example.json")
        text = prices.entry("text-model-a", utc("2026-12-23 02:00"))
        self.assertEqual((text.id, text.low.output, text.high.output, text.when(utc("2026-12-23 02:00"))),
                         ("vendor-a/text-model-a-1214", 4e-6, 8e-6, "peak"))

    def test_the_price_list_is_not_in_data(self):
        with self.assertRaises(ConfigError):
            from_dict({"data": "/srv/data", "state": "/srv/gm", "allowed_logins": ["a@b.c"], "allowed_hosts": ["h:1"],
                       "prices": "/srv/data/prices.json"})


class UpdateTests(unittest.TestCase):
    def setUp(self):
        self.folder = tempfile.TemporaryDirectory()
        self.addCleanup(self.folder.cleanup)
        self.file = Path(self.folder.name) / "prices.json"
        self.answers = {
            "models": [{"id": "vendor/text", "pricing": {**LOW, "web_search": "0.01", "overrides": OVERRIDES}},
                       {"id": "vendor/text:free", "pricing": usd(input="0", output="0")}, "x", {"id": 5}],
            "embeddings/models": [{"id": "vendor/embed", "pricing": usd(input="0.00000001", output="0")}],
            "models/vendor/decide/endpoints": {"endpoints": [
                {"pricing": {**usd(input=p, output="0"), "discount": 0.5}} for p in ("0.0000003", "0.0000001", "0.0000002")]}}
        self.asked: list[str] = []

    def get(self, route: str):
        self.asked.append(route)
        if self.answers.get(route) is None:
            raise PriceError(f"{route}: URLError")
        return self.answers[route]

    def run_it(self, *maps: str, day="2026-12-22") -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        cut = maps.index("--from") if "--from" in maps else len(maps)
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            code = up.main(["--file", str(self.file), *(x for m in maps[:cut] for x in ("--map", m)), *maps[cut:]], get=self.get,
                           now=lambda: utc(f"{day} 12:00"))
        return code, out.getvalue(), err.getvalue()

    def kept(self) -> list[dict]:
        return json.loads(self.file.read_text("utf-8"))["prices"]

    MAPS = ("t=vendor/text", "e=vendor/embed", "d=vendor/decide")

    def test_malformed_lists_do_not_replace_the_price(self):
        self.assertEqual(self.run_it(self.MAPS[0])[0], 0)
        before = self.file.read_bytes()
        self.answers["models/vendor/text/endpoints"] = self.answers["models/vendor/decide/endpoints"]
        for bad in ({}, [{"id": "vendor/text", "pricing": None}]):
            with self.subTest(bad=bad):
                self.answers["models"] = bad
                self.assertEqual(self.run_it(day="2026-12-23")[0], 1)
                self.assertEqual(self.file.read_bytes(), before)
        self.answers["models"] = []
        self.assertEqual(self.run_it(day="2026-12-23")[0], 0)

    def test_the_price_list_is_given_once(self):
        """`--file` names the console's price list and is the unit's own argument: a second one (a way to point the run
        at another file from the arguments) is refused before anything is read or written."""
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            code = up.main(["--file", str(self.file), "--file", str(self.file.with_name("other.json"))],
                           get=self.get, now=lambda: utc("2026-12-22 12:00"))
        self.assertEqual(code, 2)
        self.assertIn("--file", err.getvalue())
        self.assertEqual(self.asked, [])
        self.assertFalse(self.file.exists())
        self.assertFalse(self.file.with_name("other.json").exists())

    def test_the_first_time_and_a_day_when_nothing_changed(self):
        self.assertEqual(self.run_it(*self.MAPS)[0], 0)
        first = self.kept()
        self.assertEqual({p["model"]: (p["id"], p["from"], float(p["input"])) for p in first},
                         {"t": ("vendor/text", "2026-12-22", 1.5e-7), "e": ("vendor/embed", "2026-12-22", 1e-8),
                          "d": ("vendor/decide", "2026-12-22", 2e-7)})            # (the median, no discount)
        self.assertEqual(next(p for p in first if p["model"] == "t")["overrides"], OVERRIDES)
        self.assertEqual(self.run_it(day="2026-12-23")[0], 0)
        self.assertEqual(self.kept(), first)
        self.assertEqual(read(self.file).checked, dict.fromkeys("ted", "2026-12-23"))

    def test_a_change_of_a_price_or_of_the_hours_is_a_new_entry(self):
        self.run_it(*self.MAPS)
        first = self.kept()
        self.answers["embeddings/models"][0]["pricing"]["prompt"] = "0.00000002"
        self.answers["models"][0]["pricing"]["overrides"] = OVERRIDES[:2]
        self.assertEqual(self.run_it(day="2027-01-05")[0], 0)
        self.assertEqual(self.kept()[:3], first)
        self.assertEqual([(p["model"], p["from"]) for p in self.kept()[3:]], [("e", "2027-01-05"), ("t", "2027-01-05")])

    def test_what_does_not_come_leaves_the_list_as_it_was(self):
        self.run_it(*self.MAPS)
        before = self.file.read_bytes()
        whole, self.answers = self.answers, {}
        code, _, err = self.run_it(day="2026-12-30")
        self.assertEqual((code, self.file.read_bytes()), (1, before))
        self.assertIn("not looked up: t: models: URLError", err)
        # one list came: what is on it is looked up, the others keep their day; a model is not taken for gone meanwhile
        self.answers = {"models": whole["models"]}
        self.asked.clear()
        self.assertEqual(self.run_it(day="2026-12-31")[0], 1)
        self.assertEqual(read(self.file).checked, {"t": "2026-12-31", "e": "2026-12-22", "d": "2026-12-22"})
        self.assertEqual(self.asked, ["models", "embeddings/models"])

    def test_a_model_whose_first_look_up_failed_is_looked_up_again(self):
        """Taken up with --map on a day nothing was said of it: the daily run goes on asking, and fails, until there is a
        price or the model is retired. Forgotten, it would never have had one, and nothing would have said so."""
        whole = self.answers["models/vendor/decide/endpoints"]
        self.answers["models/vendor/decide/endpoints"] = None
        code, _, err = self.run_it(*self.MAPS)
        self.assertEqual((code, {p["model"] for p in self.kept()}), (1, {"t", "e"}))
        self.assertIn("not looked up: d: ", err)
        self.assertEqual(read(self.file).models, {"t": "vendor/text", "e": "vendor/embed", "d": "vendor/decide"})
        self.assertEqual(self.run_it(day="2026-12-23")[0], 1)                 # still none, and still said
        self.answers["models/vendor/decide/endpoints"] = whole
        self.assertEqual(self.run_it(day="2026-12-24")[0], 0)
        self.assertEqual([p["from"] for p in self.kept() if p["model"] == "d"], ["2026-12-24"])
        # pointed at an id there is no price of yet: it is that one that is asked about from then on
        self.answers["models/vendor/later/endpoints"] = None
        self.assertEqual(self.run_it("t=vendor/later", day="2026-12-25")[0], 1)
        self.answers["models/vendor/later/endpoints"] = whole
        self.assertEqual(self.run_it(day="2026-12-26")[0], 0)
        self.assertEqual([(p["id"], p["from"]) for p in self.kept() if p["model"] == "t"],
                         [("vendor/text", "2026-12-22"), ("vendor/later", "2026-12-26")])

    def test_two_at_once_do_one_after_the_other_and_neither_is_lost(self):
        """An operator points a model somewhere while the daily run is at it: the second waits, and goes by what the first
        wrote."""
        self.run_it("t=vendor/text")
        began, go_on, real, codes = threading.Event(), threading.Event(), self.get, []
        self.addCleanup(go_on.set)

        def slow(route):
            began.set()
            go_on.wait(20)
            return real(route)
        say = lambda *args, get: codes.append(up.main(["--file", str(self.file), *args], get=get, now=lambda: utc("2026-12-24 12:00")))      # noqa: E731
        self.answers["models"][0]["pricing"]["prompt"] = "0.0000002"
        with contextlib.redirect_stdout(io.StringIO()):
            daily = threading.Thread(target=say, kwargs={"get": slow})
            daily.start()
            self.assertTrue(began.wait(10))
            by_hand = threading.Thread(target=say, args=("--map", "e=vendor/embed"), kwargs={"get": real})
            by_hand.start()
            time.sleep(0.4)
            self.assertTrue(by_hand.is_alive())
            go_on.set()
            daily.join(20)
            by_hand.join(20)
        self.assertEqual(codes, [0, 0])
        self.assertEqual([(p["model"], float(p["input"])) for p in self.kept()], [("t", 1.5e-7), ("t", 2e-7), ("e", 1e-8)])
        with unittest.mock.patch.object(up, "LOCK_SECONDS", 0.2), up.alone(self.file):
            before = self.file.read_bytes()
            self.assertEqual(self.run_it("t=vendor/embed")[0], 2)
            self.assertEqual(self.file.read_bytes(), before)

    def test_nothing_was_said_on_the_very_first_day(self):
        whole, self.answers = self.answers, {}
        self.assertEqual(self.run_it(*self.MAPS)[0], 1)
        self.assertEqual((self.kept(), len(read(self.file).models)), ([], 3))
        self.answers = whole
        self.assertEqual(self.run_it(day="2026-12-23")[0], 0)
        self.assertEqual({p["model"] for p in self.kept()}, {"t", "e", "d"})

    def test_a_model_that_never_had_a_price_can_be_given_up(self):
        self.answers["models/vendor/decide/endpoints"] = None
        self.run_it(*self.MAPS)
        self.assertEqual(self.run_it("--from", "2026-12-20", "--retire", "d")[0], 2)      # (--from is for --map)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(up.main(["--file", str(self.file), "--retire", "d"], get=self.get, now=lambda: utc("2026-12-23 12:00")), 0)
        self.assertEqual((read(self.file).models, self.run_it(day="2026-12-24")[0]), ({"t": "vendor/text", "e": "vendor/embed"}, 0))

    def test_a_list_of_before_the_models_were_kept_goes_on(self):
        self.file.write_text(json.dumps({"prices": [entry("t", id="vendor/text"), entry("e", id="vendor/embed")], "retired": ["e"]}), "utf-8")
        self.assertEqual(self.run_it(day="2026-12-23")[0], 0)
        self.assertEqual(read(self.file).models, {"t": "vendor/text"})
        for bad in ([], {"t": 5}, {"t": ""}):
            with self.assertRaises(PriceError):
                PriceList({"prices": [], "models": bad})

    def test_invalid_saved_ids_make_no_request(self):
        for ident in ("../../other/path", "vendor/text:free", "vendor/.."):
            get = unittest.mock.Mock(return_value=[])
            with self.assertRaises(PriceError):
                up.look_up([ident], get)
            get.assert_not_called()

    def test_price_keys_may_not_repeat(self):
        self.file.write_bytes(b'{"prices":[],"prices":[]}')
        with self.assertRaises(PriceError):
            read(self.file)

    def test_an_answer_that_is_no_price_is_not_taken(self):
        self.run_it(*self.MAPS)
        before = self.kept()
        for pricing in ({}, usd(input="-1", output="-1"), usd(input="0", output="0"), usd(input="9", output="1"),
                        {"prompt": None}, {**LOW, "overrides": "x"}):
            self.answers["models"][0]["pricing"] = pricing
            self.assertEqual(self.run_it(day="2026-12-25")[0], 1, pricing)
            self.assertEqual(self.kept(), before)

    def test_a_list_that_cannot_be_read_is_not_written_over(self):
        self.file.write_text("{not json", "utf-8")
        self.assertEqual(self.run_it(*self.MAPS)[0], 2)
        self.assertEqual(self.file.read_text("utf-8"), "{not json")
        for bad in ("t", "=vendor/x", "t=vendor", "t=../../x/y", "t=vendor/text:free", "t=https://x/y"):
            self.assertEqual(self.run_it(bad)[0], 2, bad)

    @unittest.skipIf(sys.platform == "win32", "a link needs a privilege there")
    def test_a_link_in_the_place_of_the_list_is_neither_read_nor_written_through(self):
        other = Path(self.folder.name) / "other.json"
        other.write_text(json.dumps({"prices": [entry("t")]}), "utf-8")
        before = other.read_bytes()
        self.file.symlink_to(other)
        self.assertEqual(self.run_it(*self.MAPS)[0], 2)
        self.assertEqual((other.read_bytes(), self.file.is_symlink()), (before, True))

    def test_an_entry_larger_than_a_price_is_not_kept(self):
        self.answers["models"][0]["pricing"]["overrides"] = [{"utc_start": 0, "note": "x" * 70000}]
        self.assertEqual(self.run_it(*self.MAPS)[0], 1)
        self.assertEqual({p["model"] for p in self.kept()}, {"e", "d"})

    def test_what_the_web_may_answer(self):
        """The real `fetch`, against a service here: JSON of a bounded size within a bounded time, no redirect."""
        said = {"status": 200, "type": "application/json; charset=utf-8", "body": b'{"data": [1]}', "drip": False}

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                self.send_response(said["status"])
                self.send_header("Content-Type", said["type"])
                self.send_header("Location", "/v1/elsewhere")
                self.end_headers()
                try:
                    self.wfile.write(said["body"])
                    while said["drip"]:
                        self.wfile.write(b" ")
                        time.sleep(0.02)
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        with unittest.mock.patch.multiple(up, API=f"http://127.0.0.1:{server.server_address[1]}/v1/", MAX_ANSWER=1000,
                                          ANSWER_SECONDS=0.5):
            self.assertEqual(up.fetch("models"), [1])
            said["body"] = b'{"data": [1, ' + b"9" * 5000 + b"]}"                              # one of them alone is no number
            with unittest.mock.patch.object(up, "MAX_ANSWER", 6000):
                self.assertEqual(up.fetch("models")[0], 1)
            said["body"] = b'{"data": [1]}'
            for changed in ({"body": b'{"data": [], "data": []}'}, {"type": "text/html"}, {"status": 302}, {"status": 404}, {"body": b"x" * 2000}, {"body": b"[1]"},
                            {"body": b"{"}, {"body": b'{"data": [NaN]}'}, {"body": b'{"data": [-Infinity]}'}, {"body": b"\xff"}, {"body": b"[" * 900}, {"drip": True, "body": b"{"}):
                kept = dict(said)
                said.update(changed)
                began = time.monotonic()
                with self.assertRaises(PriceError, msg=changed):
                    up.fetch("models")
                self.assertLess(time.monotonic() - began, 5)
                said.update(kept)

    def test_an_answer_that_is_cut_off_is_one_that_did_not_come(self):
        """In chunks, the last of them cut short: `http.client.IncompleteRead`, which is no OSError. What else was looked up is kept."""
        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def do_GET(self):
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Transfer-Encoding", "chunked")
                self.end_headers()
                self.wfile.write(b'40\r\n{"data": ')

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        self.run_it(*self.MAPS)
        given = self.get
        self.get = lambda route: up.fetch(route) if route.endswith("/endpoints") else given(route)
        self.answers["models"][0]["pricing"]["prompt"] = "0.0000004"
        with unittest.mock.patch.object(up, "API", f"http://127.0.0.1:{server.server_address[1]}/v1/"):
            code, out, err = self.run_it(day="2026-12-23")
        self.assertEqual((code, [p["input"] for p in self.kept() if p["model"] == "t"]), (1, [LOW["prompt"], "0.0000004"]))
        self.assertIn("d: models/vendor/decide/endpoints: IncompleteRead", err)

    def test_a_model_that_is_suddenly_free_is_taken_when_it_is_mapped_as_the_message_says(self):
        self.run_it(*self.MAPS)
        self.answers["models"][0]["pricing"] = usd(input="0", output="0")
        before = self.kept()
        code, _, err = self.run_it(day="2026-12-23")
        self.assertEqual((code, self.kept()), (1, before))
        self.assertIn("--map", err)
        self.assertEqual(self.run_it("e=vendor/embed", day="2026-12-24")[0], 1)               # another one mapped takes nothing for it
        self.assertEqual(self.run_it("t=vendor/text", day="2026-12-24")[0], 0)
        taken = self.kept()
        self.assertEqual([(p["from"], p["input"]) for p in taken if p["model"] == "t"], [("2026-12-22", LOW["prompt"]), ("2026-12-24", "0")])
        self.assertEqual(self.run_it(day="2026-12-25")[0], 0)                                 # and is one price from then on
        self.assertEqual(self.kept(), taken)

    def test_a_number_that_is_none_is_neither_read_nor_written(self):
        """NaN is not the same as itself: an override that held one was a new entry every day."""
        self.run_it(*self.MAPS)
        before = self.kept()
        for number in (float("nan"), float("inf"), float("-inf")):
            self.answers["models"][0]["pricing"] = {**LOW, "overrides": [*OVERRIDES, {"min_prompt_tokens": number, **HIGH}]}
            for day in ("2026-12-23", "2026-12-24"):
                code, _, err = self.run_it(day=day)
                self.assertEqual((code, self.kept()), (1, before), number)
                self.assertIn("t: vendor/text: a number that is none", err)
        good = self.file.read_text("utf-8")
        for number in ("NaN", "Infinity", "-Infinity", "1e999", "-1e999"):
            self.file.write_text(good.replace('"prices": [', '"prices": [' + json.dumps(entry("x", overrides=[{"min_prompt_tokens": 5}]))
                                              .replace("5}", number + "}") + ",", 1), "utf-8")
            kept = self.file.read_bytes()
            code, _, err = self.run_it(day="2026-12-24")
            self.assertEqual((code, self.file.read_bytes()), (2, kept), number)
            self.assertIn(number, err)

    def test_an_hour_that_is_written_as_one_now_is_a_change(self):
        """`900.0` is no hour and `900` is one, though Python calls them equal; and so with `true` and 1. What only stands in another
        order is the same."""
        override = {"utc_start": 900.0, "utc_end": 1200, **HIGH}
        self.answers["models"][0]["pricing"] = {**LOW, "overrides": [override]}
        self.run_it("t=vendor/text")
        self.assertFalse(read(self.file).entry("t", utc("2026-12-23 09:00")).timed)
        for day, start, count in ((23, 900, 2), (24, 900, 2), (25, True, 3), (26, 1, 4), (27, 1, 4)):
            self.answers["models"][0]["pricing"]["overrides"] = [dict(reversed({**override, "utc_start": start}.items()))]
            self.assertEqual(self.run_it(day=f"2026-12-{day}")[0], 0)
            self.assertEqual(len(self.kept()), count, day)
        self.assertTrue(read(self.file).entry("t", utc("2026-12-23 09:00")).timed)

    def test_what_cannot_be_written_is_the_trouble_of_its_own_model(self):
        """Half a character is JSON (`\\ud800`) and no UTF-8, and a number may be too long to read: the others are looked up all the same."""
        for odd in ({"note": "\ud800"}, {"\udfff": 1}, {"min_prompt_tokens": up.parse_int("9" * 5000)}):
            with self.subTest(ascii(odd)[:40]):
                self.setUp()
                self.answers["models"][0]["pricing"] = {**LOW, "overrides": [{**odd, **HIGH}]}
                code, _, err = self.run_it(*self.MAPS)
                self.assertEqual((code, {p["model"] for p in self.kept()}), (1, {"d", "e"}))
                self.assertIn("t: vendor/text: ", err)
        self.file.write_text(json.dumps({"prices": [entry("x", overrides=[{"note": "\ud800"}])]}), "utf-8")
        before = self.file.read_bytes()
        code, _, err = self.run_it(day="2026-12-24")
        self.assertEqual((code, self.file.read_bytes()), (2, before))
        self.assertIn("half a character", err)

    def test_a_model_mapped_late_gets_the_price_for_the_days_before(self):
        self.assertEqual(self.run_it("t=vendor/text", "--from", "2026-12-19")[0], 0)
        self.assertEqual([(p["model"], p["from"]) for p in self.kept()], [("t", "2026-12-19")])
        self.assertEqual(self.run_it("e=vendor/embed")[0], 0)                 # mapped today, thought of the days before later
        self.assertEqual(self.run_it("e=vendor/embed", "--from", "2026-12-20", day="2026-12-24")[0], 0)
        self.assertEqual([p["from"] for p in self.kept() if p["model"] == "e"], ["2026-12-22", "2026-12-20"])
        self.answers["embeddings/models"][0]["pricing"]["prompt"] = "0.00000005"
        self.assertEqual(self.run_it("e=vendor/embed", "--from", "2026-12-10", day="2026-12-26")[0], 0)
        listed = read(self.file)
        self.assertEqual([listed.entry("e", utc(f"2026-12-{d} 01:00")).base.input for d in ("10", "19", "20", "25", "26")],
                         [5e-8, 5e-8, 1e-8, 1e-8, 5e-8])                      # what was there holds as it did
        before = self.file.read_bytes()
        for args in (("e=vendor/embed", "--from", "2026-12-21"), ("t=vendor/text", "--from", "2027-01-01"),
                     ("t=vendor/text", "--from", "yesterday"), ("t=vendor/text", "--from", "2026-02-30")):
            code, _, err = self.run_it(*args, day="2026-12-26")
            self.assertEqual((code, self.file.read_bytes()), (2, before), args)
        with contextlib.redirect_stderr(io.StringIO()):
            self.assertEqual(up.main(["--file", str(self.file), "--from", "2026-12-01"], get=self.get), 2)

    def test_a_model_no_longer_used_is_retired_and_no_longer_fails_the_day(self):
        self.run_it(*self.MAPS)
        before = self.kept()
        del self.answers["models/vendor/decide/endpoints"]                    # taken down
        self.assertEqual(self.run_it(day="2026-12-23")[0], 1)
        out = io.StringIO()
        retire = lambda *more: up.main(["--file", str(self.file), *more], get=self.get, now=lambda: utc("2026-12-24 12:00"))  # noqa: E731
        with contextlib.redirect_stdout(out), contextlib.redirect_stderr(out):
            self.assertEqual(retire("--retire", "d"), 0)
            self.assertEqual(retire(), 0)
            self.assertEqual((read(self.file).retired, self.kept()), (frozenset("d"), before))
            self.assertEqual(retire("--retire", "nobody"), 2)
            self.assertEqual(retire("--map", "d=vendor/embed"), 0)            # mapped again: looked up again
        self.assertEqual(read(self.file).retired, frozenset())

    @unittest.skipIf(sys.platform == "win32", "modes are POSIX's")
    def test_the_list_is_for_another_user_to_read(self):
        """The program that looks prices up runs as a user of its own; the console only reads."""
        self.run_it(*self.MAPS)
        self.assertEqual(self.file.stat().st_mode & 0o777, 0o644)
        listed = lambda: sorted(p.name for p in self.file.parent.iterdir())      # noqa: E731
        self.assertEqual(listed(), [up.LOCK, "prices.json"])
        with unittest.mock.patch.object(up.os, "replace", side_effect=OSError("no")):
            self.assertEqual(self.run_it("x=vendor/text")[0], 2)
        self.assertEqual(listed(), [up.LOCK, "prices.json"])

    def test_a_model_pointed_elsewhere(self):
        self.run_it(*self.MAPS)
        self.assertEqual(self.run_it("t=vendor/embed", day="2026-12-24")[0], 0)
        self.assertEqual([(p["id"], p["from"]) for p in self.kept() if p["model"] == "t"],
                         [("vendor/text", "2026-12-22"), ("vendor/embed", "2026-12-24")])


class PageTests(ConsoleCase):
    """2026-12-23 is a Wednesday; the server's day is UTC's here."""

    def setUp(self):
        super().setUp()
        self.folder = self.base / "data" / "play" / "usage"
        self.folder.mkdir(parents=True)
        self.prices = self.base / "prices.json"
        self.price([entry(), entry("embed", input="0.00000001", cached=None, output="0", overrides=None)])
        self.clock[0] = utc("2026-12-23 12:00")

    def price(self, prices: list, **more) -> None:
        self.prices.write_text(json.dumps({"prices": prices, **more}), "utf-8")

    @staticmethod
    def group(use="narration", model="text-model", again=False, n=1, **counts) -> dict:
        out = {"use": use, "again": again, "model": model, "n": n, "length": 0, "error": 0, "unknown": 0, "seconds": 1.0,
               "input": 1000, "cached": 400, "output": 500, "reasoning": 300, **counts}
        out.setdefault("written", n if use in ("plan", "narration", "support") else 0)
        for part, whole, of, missing in (("cached", "input", "cached_input", "no_cached"),
                                         ("reasoning", "output", "reasoning_output", "no_reasoning")):
            out.setdefault(of, out[whole] if out[part] is not None else None)
            out.setdefault(missing, n if out[whole] and out[part] is None else 0)
        return out

    @staticmethod
    def older(group: dict) -> dict:
        """The same as a server of before wrote it: without of how much the parts were stated, and what was written."""
        return {k: v for k, v in group.items() if k not in ("written", "cached_input", "no_cached", "reasoning_output", "no_reasoning")}

    def spent(self, sums: dict, what: str, cost: float | None, gaps: int, n: int) -> None:
        """What a sum says of a kind of cost: what is known of it, how many calls are not (wholly) in it, and of how many."""
        got = sums["spent"][what]
        self.assertEqual((got["gaps"], got["n"], got["cost"] is None), (gaps, n, cost is None), (what, got))
        if cost is not None:
            self.assertAlmostEqual(got["cost"], cost, 15, what)

    def line(self, at: str, *calls, kind="turn", zone="zone-a", outcome="committed", reason=None, unfinished=0,
             **more) -> None:
        with open(self.folder / f"{at[:10]}.jsonl", "ab") as f:
            f.write(b"\n" + json.dumps({"at": at.replace(" ", "T") + ":00Z", "kind": kind, "zone": zone, "outcome": outcome,
                                        "reason": reason, "calls": list(calls), "unfinished": unfinished, **more}).encode("utf-8") + b"\n")

    def usage(self, **given):
        """The page, of a console that knows the server's configuration (its days are UTC's) unless `given` says otherwise."""
        config = self.base / "server.json"
        if "server" not in given:
            config.write_text(json.dumps({"play": {"enabled": True}}), "utf-8")
        self.console(prices=str(self.prices), **{"server": {"config": str(config)}, **given})
        return self.get("/api/usage")

    OFF = 600 * 1.5e-7 + 400 * 3e-9 + 500 * 6e-7            # one `group` off-peak; at peak it is twice this

    def test_long_model_names_are_priced_and_grouped_before_display(self):
        name = "m" * 120
        self.price([entry(name + end, input=rate, output="0.000001", cached=None, overrides=None)
                    for end, rate in (("", "0.000001"), ("B", "0.000003"))])
        self.line("2026-12-23 11:00", self.older(self.group(model=name, output=100, reasoning=0, cached=0)),
                  self.group("embedding", name + "B", output=0, reasoning=0, cached=0))
        got = self.usage()
        self.spent(got["today"], "all", 0.0041, 0, 2)
        self.assertEqual([m["id"] for m in got["models"]], [name, name])

    def test_long_model_labels_do_not_decide_whether_a_price_exists(self):
        name = "m" * 120
        self.price([entry(name)])
        self.line("2026-12-23 11:01", self.group(model=name), self.group("embedding", name + "C"))
        self.assertEqual([m["priced"] for m in self.usage()["models"]], [True, False])

    def test_the_sums_against_a_count_by_hand(self):
        self.line("2026-12-23 00:59", self.group(), self.group(again=True))                              # off, 2 calls
        self.line("2026-12-23 01:00", self.group(), self.group("embedding", "embed", output=0, reasoning=0))    # peak
        self.line("2026-12-23 09:59", self.group(length=1), outcome="voided", reason="format_cut", zone="zone-b")   # peak
        self.line("2026-12-23 10:00", outcome="voided", reason="queue_timeout")                       # nothing was asked
        self.line("2026-12-22 23:00", self.group("support"), kind="support", zone=None, outcome="answered")
        self.line("2026-11-24 05:00", self.group())                                                     # the 30th day back
        self.line("2026-11-23 05:00", self.group(n=99))                                                 # the 31st
        self.price([entry(since="2026-11-01"), entry("embed", input="0.00000001", cached=None, output="0", overrides=None)])
        got = self.usage()
        embed = 1000 * 1e-8
        today, month, off = got["today"], got["month"], self.OFF
        self.assertEqual((today["turns"], today["whole_turns"], today["voided"], today["support"], today["n"], today["length"]),
                         (4, 3, 2, 0, 5, 1))
        for key, value in {"cost": off * 2 + off * 2 + embed + off * 2, "per_turn": (off * 6 + embed) / 3,
                           "turn_low": off * 4 + embed, "turn_high": off * 8 + embed, "cached_share": 0.4}.items():
            self.assertAlmostEqual(today[key], value, 15, key)
        for what, cost, n in (("all", off * 6 + embed, 5), ("off", off * 2, 2), ("peak", off * 4, 2), ("flat", embed, 1),
                              ("voided", off * 2, 1), ("again", off, 1), ("support", 0, 0)):
            self.spent(today, what, cost, 0, n)
        self.assertAlmostEqual(month["cost"], today["cost"] + off * 2, 15)
        self.assertEqual((month["turns"], month["support"]), (5, 1))
        self.spent(month, "support", off, 0, 1)
        self.assertAlmostEqual(month["reasoning_share"], 0.6 * 6 / 6, 15)
        self.assertEqual((len(got["days"]), got["days"][0]["day"], got["days"][0]["turns"], got["days"][-1]["turns"]),
                         (30, "2026-11-24", 1, 4))
        self.assertAlmostEqual(sum(d["spent"][k]["cost"] for d in got["days"] if d["state"] == "ok" for k in ("peak", "off", "flat")),
                               month["cost"], 15)
        for rows in ("uses", "zones", "models"):
            total = sum(r["cost"] for r in got[rows])
            self.assertAlmostEqual(total, month["cost"] - (off if rows == "zones" else 0), 15, rows)
        self.assertEqual([(z["id"], z["turns"]) for z in sorted(got["zones"], key=lambda z: z["id"])], [("zone-a", 4), ("zone-b", 1)])
        self.assertEqual((today["part_turns"], today["written"]), (0, 4))
        self.assertAlmostEqual(today["length_share"], 1 / 4, 15)            # of the calls that write, not of the embedding
        self.assertEqual(got["clock"], [{"model": "text-model", "when": "off", "until": utc("2026-12-24 01:00")}])
        short = self.get("/api/overview")["usage"]
        self.assertEqual((short["today"], short["month"]), (today, month))

    def test_a_turn_without_its_whole_price_is_in_no_average(self):
        """A model nobody had mapped, turns whose service was down, one that failed twice and then came right, one that did
        not say what it used, one still running at a stop: in no average and no estimate, and counted. A request that failed
        may have been paid for all the same: that it said nothing of its use does not make it free."""
        embed = self.group("embedding", "embed", output=0, reasoning=0)
        failed = self.group(input=None, cached=None, output=None, reasoning=None, n=2, error=2, unknown=2)
        silent = self.group(input=None, cached=None, output=None, reasoning=None, unknown=1)
        for hour in ("11:00", "12:00"):
            self.line(f"2026-12-23 {hour}", self.group(), embed)
        self.line("2026-12-23 11:00", self.group(again=True), failed)                          # retries, and one came right
        for calls in ((self.group("narration", "new-model"), embed), (failed,), (self.group(), silent)):
            self.line("2026-12-23 11:00", *calls)
        self.line("2026-12-23 11:00", self.group(), unfinished=1)
        self.line("2026-12-23 11:00", outcome="voided", reason="queue_timeout")
        got = self.usage()
        today, last = got["today"], got["days"][-1]
        each = (2 * self.OFF + 2 * 1e-5) / 2
        self.assertEqual((today["turns"], today["whole_turns"], today["part_turns"], today["unfinished"]), (8, 2, 5, 1))
        self.assertAlmostEqual(today["per_turn"], each, 15)
        self.assertAlmostEqual(today["cost"], 5 * self.OFF + 3 * 1e-5, 15)                     # the sum holds what is known
        self.spent(today, "all", 5 * self.OFF + 3 * 1e-5, 2 + 1 + 2 + 1 + 1, 4 + 3 + 2 + 2 + 2 + 2)
        self.spent(today, "again", self.OFF, 0, 1)
        self.assertEqual((last["whole_turns"], last["part_turns"]), (2, 5))
        for key in ("turn_cost", "turn_low"):
            self.assertAlmostEqual(last[key], each * 2, 15)
        self.assertAlmostEqual(last["turn_high"], 4 * self.OFF + 2 * 1e-5, 15)
        self.assertEqual(self.get("/api/overview")["usage"]["today"]["part_turns"], 5)

    def test_a_group_in_which_one_call_said_nothing_is_not_whole(self):
        """Two calls of one use and model, one of them without a word of its use: the sum has the tokens of the other."""
        self.line("2026-12-23 11:00", self.group(n=2, unknown=1))
        self.line("2026-12-23 11:00", self.group(n=2, unknown=1, error=1))
        today = self.usage()["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"], today["per_turn"]), (0, 2, None))
        self.spent(today, "all", 2 * self.OFF, 2, 4)

    def test_a_part_that_was_not_stated_is_not_nought(self):
        """Two calls, 1,000 in and 100 out each: the first says 800 were cached and 60 were reasoning, the
        second says neither."""
        first = self.group(cached=800, output=100, reasoning=60)
        second = self.group(cached=None, output=100, reasoning=None)
        both = self.group(again=True, n=2, input=2000, cached=800, output=200, reasoning=60, cached_input=1000, no_cached=1,
                          reasoning_output=100, no_reasoning=1)
        for calls in ([[first], [second]], [[both]], [[self.older(first)], [self.older(second)]]):
            with self.subTest(calls=calls):
                for path in self.folder.iterdir():
                    path.unlink()
                for one in calls:
                    self.line("2026-12-23 11:00", *one)
                today = self.usage()["today"]
                self.close_console()
                self.assertAlmostEqual(today["cached_share"], 0.8, 15)
                self.assertAlmostEqual(today["reasoning_share"], 0.6, 15)
                self.assertEqual((today["unknown"], today["whole_turns"], today["part_turns"]), (0, len(calls) - 1, 1))
                # how much of the second's input was cached decides its price: the sum has the least it can have cost
                least = (200 * 1.5e-7 + 800 * 3e-9 + 100 * 6e-7) + (1000 * 3e-9 + 100 * 6e-7)
                self.spent(today, "all", least, 1, 2)
                self.assertEqual(today["no_cached"], 1)
        # where cached input costs what any other does, nothing is missing
        self.price([entry(cached=None, overrides=None)])
        self.line("2026-12-23 11:00", second)
        today = self.usage()["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"], today["no_cached"]), (3, 0, 0))

    def test_zero_totals_with_impossible_cached_input_have_no_price_gap(self):
        group = self.group(input=0, output=0, cached=1, reasoning=0)
        for call in (group, self.older(group)):
            self.line("2026-12-23 11:00", call)
        today = self.usage()["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"]), (0, 2))
        self.spent(today, "all", 0, 0, 2)
        self.assertEqual(today["no_cached"], 0)

    def test_parts_above_their_totals_are_not_whole_turns(self):
        self.price([entry(cached=None, overrides=None)])
        for group in (self.older(self.group(reasoning=501)), self.older(self.group(cached=1001)),
                      self.group(output=0, reasoning=1), self.group(input=0, cached=1),
                      self.older(self.group(n=2)), self.group(input=0, cached=0),
                      self.group(input=0, output=0, cached=1, reasoning=0)):
            self.line("2026-12-23 11:00", group)
        today = self.usage()["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"]), (2, 5))
        self.assertEqual(today["spent"]["all"]["gaps"], 4)

    def test_what_an_older_line_leaves_open_is_open(self):
        """Of several calls in one group of a server of before nobody knows how many stated the part."""
        group = self.older(self.group(again=True, n=3, input=3000, cached=800, reasoning=60))
        self.line("2026-12-23 11:00", group)
        today = self.usage()["today"]
        self.assertEqual((today["cached_share"], today["reasoning_share"], today["whole_turns"], today["part_turns"]), (None, None, 0, 1))
        self.spent(today, "all", 3000 * 3e-9 + 500 * 6e-7, 3, 3)                              # the least: all of it may be
        self.line("2026-12-23 11:00", self.older(self.group(n=3, unknown=2, error=2)))
        self.assertIsNone(self.get("/api/usage")["today"]["cached_share"])

    def test_an_older_line_whose_calls_left_different_things_out(self):
        """What a server of before wrote of two calls, the second of which had its input and neither output nor cached, or its
        cached and no input: `unknown` is 1 both times, and it was no call that said nothing. The first call said 800 of
        1,000 and 100 out. No share is made of it (it was 40% and 140%), and "at least" is never more than it cost."""
        first = 200 * 1.5e-7 + 800 * 3e-9 + 100 * 6e-7
        for left_out, group, least in (("output and cached", {"input": 2000, "cached": 800, "output": 100}, first),
                                       ("input", {"input": 1000, "cached": 1400, "output": 200}, first + 100 * 6e-7)):
            with self.subTest(left_out=left_out):
                for path in self.folder.iterdir():
                    path.unlink()
                self.line("2026-12-23 11:00", self.older(self.group(again=True, n=2, unknown=1, reasoning=None, **group)))
                today = self.usage()["today"]
                self.close_console()
                self.assertEqual((today["cached_share"], today["whole_turns"], today["spent"]["all"]["gaps"]), (None, 0, 2))
                self.assertLessEqual(today["cost"], least)
                self.assertGreater(today["cost"], 0)

    def test_what_the_version_before_wrote_of_nothing_cached(self):
        """Its own records (`fixtures/usage-5ad29b2.json`) of text decisions. Two calls in one group of which it says 0 cached:
        both may have said 0, or one said nothing, and it writes the same of the two. So it is no whole turn and no share, and
        what it cost is a least, not above what either would have. One call alone is what it says."""
        older = json.loads((CONSOLE / "tests" / "fixtures" / "usage-5ad29b2.json").read_text("utf-8"))["calls"]
        full = 1000 * 1.5e-7 + 100 * 6e-7                              # one call with nothing cached
        self.assertEqual(older["two decisions, nothing cached"], older["two decisions, one of them silent on it"])
        for name, most in (("two decisions, nothing cached", 2 * full), ("two decisions, 800 cached and then none", 2 * full - 800 * (1.5e-7 - 3e-9))):
            with self.subTest(name):
                for path in self.folder.iterdir():
                    path.unlink()
                self.line("2026-12-23 11:00", *older[name])
                today = self.usage()["today"]
                self.close_console()
                self.spent(today, "all", 2000 * 3e-9 + 200 * 6e-7, 2, 2)
                self.assertLess(today["cost"], most)
                self.assertEqual((today["whole_turns"], today["part_turns"], today["cached_share"], today["turn_high"]), (0, 1, None, None))
        for path in self.folder.iterdir():
            path.unlink()
        self.line("2026-12-23 11:00", *older["one decision, nothing cached"])
        today = self.usage()["today"]
        self.spent(today, "all", full, 0, 1)
        self.assertEqual((today["whole_turns"], today["cached_share"]), (1, 0.0))

    def test_a_share_of_what_was_cut_is_of_the_calls_known_to_write(self):
        """The version before does not say which decisions a text model wrote: four of them, one cut. How many were cut is said
        all the same; of how many, is not known, and no share is made of it (it was 100%)."""
        older = json.loads((CONSOLE / "tests" / "fixtures" / "usage-5ad29b2.json").read_text("utf-8"))["calls"]
        for name in ["one decision, nothing cached"] * 3 + ["one decision, cut at its length"]:
            self.line("2026-12-23 11:00", *older[name])
        got = self.usage()
        self.assertEqual((got["today"]["length"], got["today"]["cut"], got["today"]["written"], got["today"]["length_share"]), (1, 0, 0, None))
        self.assertEqual([(u["use"], u["length"], u["written"]) for u in got["uses"]], [("decision", 1, 0)])
        for n in range(4):                                             # beside the narrations, whose number is known
            self.line("2026-12-23 11:00", self.older(self.group(length=int(n == 0))))
        today = self.get("/api/usage")["today"]
        self.assertEqual((today["length"], today["cut"], today["written"], today["length_share"]), (2, 1, 4, 0.25))

    def test_a_file_that_ends_in_the_middle_of_a_line(self):
        """A write that was cut, or is being made: what it says is not known, and it is not nothing. An empty file has no record."""
        path = self.folder / "2026-12-23.jsonl"
        path.write_bytes(b'\n{"at":')
        got = self.usage()
        self.assertEqual((got["today"], got["today_state"], got["month"]["lost"]), (None, "unreadable", 1))
        self.spent(got["month"], "all", None, 1, 0)
        path.write_bytes(b"\n")
        got = self.get("/api/usage")
        self.assertEqual((got["state"], got["today_state"]), ("missing", "missing"))
        path.write_bytes(b"")
        self.line("2026-12-23 11:00", self.group())
        with open(path, "ab") as f:
            f.write(b'\n{"at":"2026-12-23T11')
        got = self.get("/api/usage")
        self.spent(got["today"], "all", self.OFF, 1, 1)
        with open(path, "ab") as f:                                    # (it was being made, and is whole now)
            f.write(b':00:00Z","kind":"turn","zone":"zone-a","outcome":"voided","calls":[],"unfinished":0}\n')
        got = self.get("/api/usage")
        self.spent(got["today"], "all", self.OFF, 0, 1)
        self.assertEqual(got["today"]["turns"], 2)

    def test_a_part_larger_than_its_whole_is_no_share(self):
        """Whoever wrote it, and in either format."""
        odd = self.group(cached=1400, reasoning=900)
        self.line("2026-12-23 11:00", odd)
        self.line("2026-12-23 11:00", self.older(odd))
        self.line("2026-12-23 11:00", self.older(self.group(input=None, cached=700, reasoning=None, unknown=1)))
        today = self.usage()["today"]
        self.assertEqual((today["cached_share"], today["reasoning_share"], today["whole_turns"]), (None, None, 0))
        self.line("2026-12-23 11:00", self.group())
        today = self.get("/api/usage")["today"]
        self.assertAlmostEqual(today["cached_share"], 0.4, 15)
        self.assertAlmostEqual(today["reasoning_share"], 0.6, 15)

    def test_a_price_that_goes_by_what_was_cached_at_other_hours_alone(self):
        """Off-peak cached input costs what any other does, at peak it does not. What the turn cost is known; what it would
        have cost at peak is not, so it is in no average the estimate is made of."""
        peak = [{"utc_start": 100, "utc_end": 400, "prompt": "0.0000003", "input_cache_read": "0.000000006", "completion": "0.0000012"}]
        self.price([entry(cached="0.00000015", overrides=peak)])
        silent = self.group(input=1_000_000, cached=None, output=0, reasoning=None)
        self.line("2026-12-23 11:00", silent)
        today = self.usage()["today"]
        self.spent(today, "all", 0.15, 0, 1)
        self.assertEqual((today["whole_turns"], today["part_turns"], today["no_cached"], today["turn_high"]), (0, 1, 0, None))
        self.line("2026-12-23 11:00", self.group(input=1_000_000, cached=500_000, output=0, reasoning=None))
        today = self.get("/api/usage")["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"]), (1, 1))
        self.assertAlmostEqual(today["turn_high"], 0.153, 12)

    def test_a_kind_of_cost_without_a_price_is_not_free(self):
        """A turn voided, one written again and a message to support, all of a model nobody has a price of: not $0 but not
        known; with one that has a price beside them, what is known of it."""
        new = lambda **more: self.group(model="new-model", **more)      # noqa: E731
        self.line("2026-12-23 11:00", new(), outcome="voided", reason="repeat")
        self.line("2026-12-23 11:00", new(), new(again=True))
        self.line("2026-12-23 11:00", new(use="support"), kind="support", zone=None, outcome="answered")
        got = self.usage()
        for what, n in (("all", 4), ("voided", 1), ("again", 1), ("support", 1)):
            self.spent(got["today"], what, None, n, n)
        for what in ("peak", "off", "flat"):                                                  # (nobody can say which)
            self.spent(got["today"], what, 0, 0, 0)
        self.assertEqual([(z["cost"], z["gaps"], z["n"]) for z in got["zones"]], [(None, 3, 3)])
        self.line("2026-12-23 11:00", self.group(), outcome="voided", reason="repeat")
        self.line("2026-12-23 11:00", self.group("embedding", "embed", input=0, output=0, reasoning=None), kind="support", zone=None, outcome="answered")
        self.line("2026-12-23 11:00", outcome="voided", reason="cancelled", unfinished=1)
        today = self.get("/api/usage")["today"]
        self.spent(today, "voided", self.OFF, 2, 3)
        self.spent(today, "again", None, 1, 1)
        self.spent(today, "support", 0, 1, 2)

    def test_a_decision_a_text_model_writes_is_in_both_parts_of_the_share(self):
        cut = self.group("decision", n=2, length=2, written=2)
        self.line("2026-12-23 11:00", self.group("plan"), cut)
        got = self.usage()
        self.assertAlmostEqual(got["today"]["length_share"], 2 / 3, 15)
        self.assertEqual({u["use"]: (u["length"], u["written"]) for u in got["uses"]}, {"plan": (0, 1), "decision": (2, 2)})
        # as a server of before wrote it: nobody can say which decisions a text model wrote, so they are in neither part
        for path in self.folder.iterdir():
            path.unlink()
        self.line("2026-12-23 11:00", self.older(self.group("plan")), self.older(cut), self.older(self.group("decision", "other", n=5)))
        today = self.get("/api/usage")["today"]
        self.assertEqual((today["length"], today["length_share"]), (2, 0.0))

    def test_inconsistent_auxiliary_counts_are_not_whole_turns(self):
        bad = [dict(n=True), dict(cached_input=True), dict(no_cached=2), dict(reasoning_output=501),
               dict(length=-1), dict(written=2), dict(error=1, length=1), dict(cached_input=500),
               dict(no_cached=1), dict(reasoning_output=None)]
        for change in bad:
            self.line("2026-12-23 11:00", self.group(**change))
        today = self.usage()["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"]), (0, len(bad)))
        self.assertGreaterEqual(today["spent"]["all"]["gaps"], len(bad))

    def test_invalid_counts_do_not_make_a_whole_turn(self):
        for bad in (True, 1e300):
            self.line("2026-12-23 11:00", self.group(input=bad, cached=0))
        today = self.usage()["today"]
        self.assertEqual((today["whole_turns"], today["part_turns"], today["per_turn"]), (0, 2, None))
        self.assertGreater(today["cost"], 0)

    def test_impossible_price_and_check_dates(self):
        bad = "2026-02-30"
        self.assertFalse(PriceList({"prices": [], "checked": {"m": bad}}).checked)
        with self.assertRaises(PriceError):
            PriceList({"prices": [entry(since=bad)]})

    def test_a_number_beyond_float_range_is_no_timestamp(self):
        from theseed_gm.store import number
        self.assertIsNone(number(10 ** 400))

    def test_an_impossible_day_cannot_be_today(self):
        self.clock[0] = utc("2026-02-28 18:00")
        self.line("2026-02-28 11:00", self.group())
        (self.folder / "2026-02-30.jsonl").touch()
        got = self.usage(timezone="UTC", server={})
        self.assertEqual(got["days"][-1]["day"], "2026-02-28")

    def test_reversing_all_costs_leaves_zero(self):
        from theseed_gm.costs import _add
        sums = {}
        for sign in (1, -1):
            for cost in (0.1, 0.2):
                _add(sums, {"n": 1, "cost": cost}, sign)
        self.assertEqual(sums["cost"], 0)

    def test_which_day_is_today_is_the_servers_to_say(self):
        """02:00 in Taipei on the 23rd: the server goes by UTC and still writes the 22nd. A console that was not told says no
        cost of today, and holds the newest day for no other than it is."""
        self.clock[0] = utc("2026-12-22 18:00")
        self.line("2026-12-22 17:00", self.group())
        config = self.base / "server.json"
        config.write_text(json.dumps({"play": {"enabled": True}}), "utf-8")
        got = self.usage(timezone="Asia/Taipei", server={"config": str(config)})
        self.assertEqual((got["today_name"], got["today_state"], got["days"][-1]["day"]), ("2026-12-22", "ok", "2026-12-22"))
        self.assertAlmostEqual(got["today"]["cost"], self.OFF, 15)
        config.unlink()
        for page in ("/api/usage", "/api/overview"):
            got = self.get(page)
            got = got.get("usage", got)
            self.assertEqual((got["today"], got["today_state"], got["month"]), (None, "unsure", None), page)
        page = self.get("/api/usage")
        self.assertEqual((page["today_name"], page["uses"], page["zones"], page["models"]), (None, [], [], []))
        self.assertEqual([(d["day"], d["state"], d["turns"]) for d in page["days"][-2:]],     # (its days by their own dates)
                         [("2026-12-22", "ok", 1), ("2026-12-23", "missing", None)])
        # and a server east of the console: its day has begun already, and its file is not left out
        self.close_console()
        self.clock[0] = utc("2026-12-22 18:00")
        with open(self.folder / "2026-12-23.jsonl", "wb") as f:
            f.write((self.folder / "2026-12-22.jsonl").read_bytes())
        got = self.usage(timezone="UTC", server={})
        self.assertEqual(([(d["day"], d["turns"]) for d in got["days"][-2:]], got["month"], got["today_state"]),
                         ([("2026-12-22", 1), ("2026-12-23", 1)], None, "unsure"))

    def test_what_is_long_past_is_not_the_last_thirty_days(self):
        """The server's time zone is not known, and the last file is of 8, 31 or 52 days ago: the days shown are the ones up to
        now, and nothing is summed or estimated as if they were its last thirty."""
        for last, state in (("2026-12-15", "ok"), ("2026-11-22", "missing"), ("2026-11-01", "missing")):
            for path in self.folder.iterdir():
                path.unlink()
            self.line(f"{last} 11:00", self.group())
            got = self.usage(server={})
            self.assertEqual((got["state"], got["month"], got["today_state"]), (state, None, "unsure"), last)
            self.assertEqual((got["days"][0]["day"], got["days"][-1]["day"]), ("2026-11-24", "2026-12-23"), last)
            self.assertEqual([d["day"] for d in got["days"] if d["state"] == "ok"], [last] if state == "ok" else [], last)
            self.assertEqual(self.get("/api/overview")["usage"]["month"], None)
            self.close_console()
            got = self.usage()                                         # known: the thirty days up to today, whenever the last was
            self.assertEqual((got["month"]["turns"], got["days"][-1]["day"]), (int(state == "ok"), "2026-12-23"), last)
            self.close_console()

    def test_what_cannot_be_read_is_not_nought(self):
        """The one file there is cannot be read, or none of its lines can: nothing is known of the thirty days, and no cost of
        them is $0. With a line that can, what is known is the least there was."""
        path = self.folder / "2026-12-23.jsonl"
        path.write_bytes(b"not json\n")
        got = self.usage()
        month = got["month"]
        self.assertEqual((got["today"], got["today_state"], got["days"][-1]["state"], got["unread"]), (None, "unreadable", "unreadable", 1))
        self.assertEqual((month["turns"], month["lost"]), (0, 1))
        for what in month["spent"]:
            self.assertEqual((month["spent"][what]["cost"], month["spent"][what]["gaps"]), (None, 1), what)
        self.line("2026-12-23 11:00", self.group())
        self.line("2026-12-23 11:00", outcome="voided", reason="queue_timeout")
        got = self.get("/api/usage")
        for sums in (got["today"], got["month"], got["days"][-1]):
            self.assertEqual((sums["turns"], sums["lost"]), (2, 1))
            self.spent(sums, "all", self.OFF, 1, 1)
            self.spent(sums, "voided", None, 1, 0)
        self.assertEqual({r["gaps"] for rows in ("uses", "zones", "models") for r in got[rows]}, {1})
        path.unlink()
        self.line("2026-12-22 11:00", outcome="voided", reason="queue_timeout")               # read whole, and nothing was asked
        self.assertEqual(self.get("/api/usage")["month"]["spent"]["all"], {"cost": 0, "gaps": 0, "n": 0})

    def test_what_went_by_the_clock_before_is_still_told_apart(self):
        """The price stopped going by the clock today: what was used at peak and off it before is still said to be that."""
        self.price([entry(), entry(since="2026-12-23", overrides=None)])
        self.line("2026-12-22 02:00", self.group())
        self.line("2026-12-22 11:00", self.group())
        self.line("2026-12-23 02:00", self.group())
        got = self.usage()
        for what, cost in (("peak", 2 * self.OFF), ("off", self.OFF), ("flat", self.OFF)):
            self.spent(got["month"], what, cost, 0, 1)
        self.assertIsNone(got["prices"][0]["high"])

    def test_a_day_without_a_record_is_not_a_day_without_a_turn(self):
        self.line("2026-12-21 11:00", self.group())
        self.line("2026-12-22 11:00", outcome="voided", reason="queue_timeout")
        (self.folder / "2026-12-20.jsonl").mkdir()                                            # (no file: not listed)
        self.line("2026-12-19 11:00", self.group())
        self.usage()
        store = self.gm.store
        real = store.usage
        with unittest.mock.patch.object(store, "usage", lambda day, *more: real(day, *more) if day != "2026-12-19" else type(real("2026-12-21", *more))("unreadable")):
            got = self.get("/api/usage")
        days = {d["day"][-2:]: d for d in got["days"][-5:]}
        self.assertEqual({k: d["state"] for k, d in days.items()}, {"19": "unreadable", "20": "missing", "21": "ok", "22": "ok", "23": "missing"})
        for k in ("19", "20", "23"):
            self.assertEqual({v for key, v in days[k].items() if key not in ("day", "state")}, {None}, k)
        self.assertEqual((days["22"]["turns"], days["22"]["spent"]["all"]), (1, {"cost": 0, "gaps": 0, "n": 0}))
        self.assertEqual((got["today"], got["today_state"], got["unread"]), (None, "missing", 1))

    def test_one_price_all_day_is_neither_peak_nor_off(self):
        self.line("2026-12-23 11:00", self.group("embedding", "embed", output=0, reasoning=None, cached=None))
        self.line("2026-12-23 11:00", self.group())
        got = self.usage()
        for sums in (got["today"], got["days"][-1]):
            self.spent(sums, "flat", 1e-5, 0, 1)
            self.spent(sums, "off", self.OFF, 0, 1)
            self.spent(sums, "peak", 0, 0, 0)

    def test_a_price_given_late_for_the_days_before_puts_them_right(self):
        self.price([entry(since="2026-12-23")])
        for day in ("20", "21", "22", "23"):
            self.line(f"2026-12-{day} 11:00", self.group())
        month = self.usage()["month"]
        self.assertEqual((month["whole_turns"], month["part_turns"]), (1, 3))
        self.price([entry(since="2026-12-23"), entry(since="2026-12-20")])
        month = self.get("/api/usage")["month"]
        self.assertEqual((month["whole_turns"], month["part_turns"], month["unpriced"]), (4, 0, []))
        self.assertAlmostEqual(month["per_turn"], self.OFF, 15)

    def test_only_a_matching_line_can_be_corrected_once(self):
        at = "2026-12-23 11:00"
        self.line(at, self.group(), outcome=1)
        self.line(at, self.group(), corrects={"outcome": []})
        self.line(at, self.group(), outcome="voided")
        self.line(at, self.group(n=2), corrects={"outcome": "voided"})
        for _ in range(2):
            self.line(at, self.group(), corrects={"outcome": "voided"})
        today = self.usage()["today"]
        self.assertEqual((today["lost"], today["voided"], today["turns"], today["n"]), (4, 0, 1, 1))

    def test_a_correction_takes_the_first_line_back(self):
        calls = [self.group(), self.group("embedding", "embed", output=0, reasoning=0)]
        self.line("2026-12-23 11:00", *calls, outcome="voided", reason="internal")
        self.line("2026-12-23 11:00", *calls)
        before = self.usage()["today"]
        self.line("2026-12-23 11:00", *calls, corrects={"outcome": "voided", "reason": "internal"})
        after = self.get("/api/usage")["today"]
        self.assertEqual((before["voided"], after["voided"], after["turns"], after["n"], after["whole_turns"]), (1, 0, 2, 4, 2))
        self.assertGreater(before["spent"]["voided"]["cost"], 0)
        self.spent(after, "voided", 0, 0, 0)
        for key in ("cost", "per_turn", "input", "output"):
            self.assertAlmostEqual(after[key], before[key], 15, key)

    def test_a_price_that_changes_within_an_hour_is_said_to_be_about_right(self):
        half = [{"utc_start": 130, "utc_end": 1000, **HIGH}]
        self.price([entry(overrides=half)])
        self.line("2026-12-23 01:00", self.group())
        got = self.usage()
        self.assertEqual((got["today"]["rough"], got["prices"][0]["rough"]), (True, True))
        self.assertAlmostEqual(got["today"]["cost"], self.OFF, 15)                             # as that hour began
        self.price([entry()])
        got = self.get("/api/usage")
        self.assertEqual((got["today"]["rough"], got["prices"][0]["rough"]), (False, False))

    def test_a_model_that_has_no_price_yet_is_named(self):
        self.price([entry()], models={"text-model": "vendor/text-model", "new-model": "vendor/new"})
        self.line("2026-12-23 11:00", self.group())
        self.assertEqual(self.usage()["awaited"], [{"model": "new-model", "id": "vendor/new", "using": None}])

    def test_a_model_pointed_at_an_id_without_a_price_yet_is_named_and_so_is_the_price_it_goes_by(self):
        self.price([entry()], models={"text-model": "vendor/later"})
        awaited = [{"model": "text-model", "id": "vendor/later", "using": "vendor/text-model"}]
        got = self.usage()                                             # nobody has played yet
        self.assertEqual((got["state"], got["awaited"], len(got["prices"])), ("missing", awaited, 1))
        self.folder.rmdir()                                            # and before the server records anything at all
        got = self.get("/api/usage")
        self.assertEqual((got["state"], got["awaited"]), ("missing", awaited))
        self.price([entry(), entry(since="2026-12-23", id="vendor/later")], models={"text-model": "vendor/later"})
        self.assertEqual(self.get("/api/usage")["awaited"], [])

    def test_the_hours_are_told_of_models_in_use_alone(self):
        self.price([entry(), entry("an-older-model"), entry("gone")], retired=["gone"])
        self.line("2026-12-23 11:00", self.group(), self.group(model="gone"))
        got = self.usage()
        self.assertEqual([c["model"] for c in got["clock"]], ["text-model"])
        self.assertEqual({p["model"]: p["retired"] for p in got["prices"]},
                         {"text-model": False, "an-older-model": False, "gone": True})
        self.assertAlmostEqual(got["today"]["cost"], 2 * self.OFF, 15)                         # its history has its price

    def test_a_list_that_provokes_an_error_costs_a_card_and_no_page(self):
        self.line("2026-12-23 11:00", self.group())
        self.console(prices=str(self.prices))
        self.price([entry(input=10 ** 400)])                                                   # no float holds it
        self.assertEqual(self.get("/api/overview")["usage"]["prices_state"], "damaged")
        self.assertEqual(self.get("/api/usage")["prices_state"], "damaged")
        with unittest.mock.patch.object(self.gm.views.costs, "_read", side_effect=RuntimeError("no")):
            got = self.get("/api/overview")
        self.assertEqual((got["usage"], got["players_state"]), ({"state": "unreadable"}, "missing"))
        self.assertIn("the model usage could not be worked out: RuntimeError", self.gm_log.getvalue())

    def test_a_new_price_leaves_the_old_days_alone(self):
        self.line("2026-12-22 12:00", self.group())
        self.line("2026-12-23 11:00", self.group())
        before = self.usage()["days"][-2:]
        self.price([entry(), entry(since="2026-12-23", output="0.000006", overrides=None)])
        after = self.get("/api/usage")["days"][-2:]
        self.assertEqual(after[0], before[0])
        self.assertGreater(after[1]["spent"]["all"]["cost"], before[1]["spent"]["all"]["cost"] * 5)

    def test_a_model_without_a_price_is_tokens_and_never_nothing(self):
        self.line("2026-12-23 11:00", self.group(), self.group("decision", "new-model"))
        got = self.usage()
        self.assertAlmostEqual(got["today"]["cost"], self.OFF, 15)
        self.assertEqual(got["today"]["unpriced"], [{"model": "new-model", "tokens": 1500}])
        self.assertEqual({m["id"]: m["cost"] is None for m in got["models"]}, {"text-model": False, "new-model": True})
        for state, spoil in (("damaged", lambda: self.prices.write_text("x", "utf-8")), ("missing", self.prices.unlink)):
            spoil()
            got = self.get("/api/usage")
            self.assertEqual((got["prices_state"], got["today"]["cost"], got["today"]["per_turn"], got["today"]["input"]),
                             (state, None, None, 2000))
        self.close_console()
        self.console()
        self.assertEqual(self.get("/api/usage")["prices_state"], "off")

    def test_a_server_that_records_nothing_and_lines_nobody_can_read(self):
        self.folder.rmdir()
        got = self.usage()
        self.assertEqual((got["state"], self.get("/api/overview")["usage"]["state"]), ("missing", "missing"))
        self.folder.mkdir()
        self.line("2026-12-23 11:00", self.group(input="7", cached=-1, output=True, n="x"), "x", self.group(use="new", model=5))
        with open(self.folder / "2026-12-23.jsonl", "ab") as f:
            f.write(b"not json\n[1]\n{\"at\": \"today\"}\n\xff\n" + b"[" * 100000 + b"\n" + b'{"at":"2026-12-23T1')
        got = self.get("/api/usage")
        self.assertEqual((got["state"], got["today"]["turns"], got["today"]["bad"]), ("ok", 1, 6))      # (its last line has no end)
        self.assertEqual(got["today"]["input"], 1000)

    def test_calls_must_be_a_list_even_when_empty(self):
        for calls in ("", {}, []):
            self.line("2026-12-23 10:00", calls=calls)
        today = self.usage()["today"]
        self.assertEqual((today["turns"], today["bad"]), (1, 2))

    def test_a_line_that_is_no_json_is_a_line_nobody_can_read(self):
        """`NaN` and `Infinity` are not JSON, and the server writes neither. Taken for a line with nothing in it, its turn would
        look like one that cost nothing; it is said to be lost instead, and the lines around it count."""
        self.line("2026-12-23 10:00", self.group())
        for bad in ("NaN", "Infinity", "-Infinity"):
            self.line("2026-12-23 10:00", self.group(input="@@"))
            path = self.folder / "2026-12-23.jsonl"
            path.write_text(path.read_text("utf-8").replace('"@@"', bad), "utf-8")
        today = self.usage()["today"]
        self.assertEqual((today["turns"], today["bad"]), (1, 3))

    def test_what_a_real_server_wrote(self):
        """From a turn at `/play` to the page: the model of these tests says nothing of its usage, and the page says so."""
        shutil.rmtree(self.base / "data")             # (the server makes its own, private to it)
        self.start()
        stone = self.player(STONE_DISCORD, "阿石")
        self.play_turn(stone, "#look 看看")
        self.play_turn(stone, "#bad 敲鐘")
        self.service.usage.flush()
        got = self.usage()
        self.assertEqual((got["today"]["turns"], got["today"]["voided"], got["today"]["cost"]), (2, 1, None))
        self.assertEqual(got["today"]["unknown"], got["today"]["n"])
        self.assertEqual([z["name"] for z in got["zones"]], [self.service.zones["zone-a"].name])


class TimeOfDayTests(unittest.TestCase):
    def test_noon_is_where_the_afternoon_begins(self):
        from types import SimpleNamespace as P
        day = [P(id=i, minutes=m) for i, m in (("morning", 360), ("afternoon", 300), ("evening", 180), ("night", 600))]
        for minute, said in ((0, "06:00"), (359, "11:59"), (360, "12:00"), (840, "20:00"), (1079, "23:59"), (1080, "00:00"),
                             (1439, "05:59"), (1440, "06:00"), (1440 * 9 + 30, "06:30")):
            self.assertEqual(time_of_day(day, minute), said, minute)
        self.assertIsNone(time_of_day(day[:2], 5))
        self.assertIsNone(time_of_day([P(id="tide", minutes=1440)], 5))


if __name__ == "__main__":
    unittest.main()
