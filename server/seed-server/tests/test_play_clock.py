#!/usr/bin/env python3
"""A world clock that runs faster than its players live (`world_clock_seconds`, `world_clock_minutes`), and what is then set
beside it: how long NPCs remember, how often the weather changes, and how long it is until dark, in the players' own time.

    python server/seed-server/tests/test_play_clock.py
"""

from __future__ import annotations

import json
import shutil
import sys
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402
from test_play import PlayCase, plan, scene  # noqa: E402

from theseed.session.daytime import time_text  # noqa: E402
from theseed.core.sections import SEC_WAITING  # noqa: E402
from theseed.session import MemoryPace, engine  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.world import WeatherPace, state  # noqa: E402
from theseed_server import settings as settings_module  # noqa: E402
from theseed_server.settings import PlaySettings, play_from_config  # noqa: E402

#: a day of the world in 4.4 hours of the players', with what goes with it
FAST = {"world_clock_seconds": 55, "world_clock_minutes": 5}
PACED = {**FAST, "memory_half_life_days": 6, "memory_consolidate_days": 5, "weather_minutes": 180, "weather_stay_percent": 30}


class SettingsTests(unittest.TestCase):
    def test_what_may_be_said(self):
        plain = PlaySettings()
        self.assertEqual((MemoryPace(plain.memory_half_life_days, plain.memory_consolidate_days),
                          WeatherPace(plain.weather_minutes, plain.weather_stay_percent), plain.clock_rate), (MemoryPace(), WeatherPace(), 1.0))
        self.assertAlmostEqual(play_from_config(PACED).check().clock_rate, 300 / 55)
        self.assertEqual(play_from_config({"world_clock_minutes": 0}).check().clock_rate, 0)
        for name, bad in (("memory_half_life_days", 0), ("memory_half_life_days", 366), ("memory_consolidate_days", 0),
                          ("weather_minutes", 0), ("weather_minutes", 7 * 1440 + 1), ("weather_stay_percent", -1), ("weather_stay_percent", 91)):
            with self.subTest(name=name, bad=bad), self.assertRaisesRegex(ValueError, f"play.{name} must be"):
                play_from_config({name: bad}).check()
        for name in ("memory_half_life_days", "memory_consolidate_days", "weather_minutes", "weather_stay_percent"):
            for bad in ("6", 1.5, True, None):
                with self.subTest(name=name, bad=bad), self.assertRaisesRegex(ValueError, name):
                    play_from_config({name: bad})

    def test_the_bounds_are_those_of_the_engine(self):
        self.assertEqual((settings_module.MAX_PACE_DAYS, settings_module.MAX_WEATHER_MIN, settings_module.MAX_STAY_PERCENT),
                         (engine.MAX_PACE_DAYS, state.MAX_WEATHER_MIN, state.MAX_STAY_PERCENT))


class ClockCase(PlayCase):
    def setUp(self):
        super().setUp()
        self.asked = []
        real = self.model.chat_json
        self.model.chat_json = lambda messages, *a, **kw: (self.asked.append("\n".join(m["content"] for m in messages)),
                                                           real(messages, *a, **kw))[1]
        self.model.scripts["等到天黑"] = (plan("等時間過去"), scene("你在石階上坐下來。"))

    def here(self, client) -> dict:
        status, _, _, body = client.call("GET", "/play/v1/world")
        self.assertEqual(status, 200, body)
        return body["here"]


class PaceTests(ClockCase):
    def test_the_world_goes_by_it_made_opened_and_opened_again(self):
        def pace():
            w = self.service.world
            return w.memory_pace, w.weather_pace, w.clock_rate
        given = (MemoryPace(6, 5), WeatherPace(180, 30), 300 / 55)
        self.start(**PACED)
        self.assertEqual(pace(), given)
        self.restart(**PACED)
        self.assertEqual(pace(), given)
        self.restart()
        self.assertEqual(pace(), (MemoryPace(), WeatherPace(), 1.0))
        made = []
        real = SharedWorld.create
        with mock.patch.object(SharedWorld, "create", lambda *a, **kw: made.append(kw) or real(*a, **kw)):
            self.stopper()
            shutil.rmtree(self.base / "data")
            self.start(**PACED)
        self.assertEqual([(kw["memory_pace"], kw["weather_pace"], kw["clock_rate"]) for kw in made], [given])

    def test_what_an_npc_remembers_weighs_what_it_did_with_a_clock_of_the_players_own_pace(self):
        """Half after about a day of the players', whichever clock the world has."""
        def left(hours: float) -> float:
            w = self.service.world
            return 0.5 ** (hours * 60 * w.clock_rate / w.memory_pace.half_life(24 * 60))
        self.start()
        before = [left(hours) for hours in (4.4, 24, 72, 168)]
        self.restart(**PACED)
        for was, now in zip(before, [left(hours) for hours in (4.4, 24, 72, 168)]):
            self.assertAlmostEqual(was, now, delta=0.04)
        self.restart(**FAST)
        self.assertLess(left(24), 0.03)

    def test_left_out_and_said_as_they_are_by_default_is_the_same(self):
        """The requests of the same turns, byte for byte."""
        plain = PlaySettings()
        same = {name: getattr(plain, name) for name in PACED}
        asked = []
        for i, play in enumerate(({}, same)):
            self.start(**play)
            a = self.player("1001", "阿石")
            self.asked.clear()
            self.model.written = 0
            self.service.world.advance_clock(500)
            for line in ("#look 四處看看堤岸", "#lit 我點亮燈籠"):
                self.assertEqual(self.play_turn(a, line)["status"], "committed")
            asked.append(list(self.asked))
            self.stopper()
            shutil.rmtree(self.base / "data")
        self.assertEqual(*asked)


class AheadTests(ClockCase):
    def test_the_hours_to_come_are_when_the_clock_says(self):
        """What a player reads, held against the clock the server then moves: each phase begins within two of its steps."""
        self.start(**PACED)
        a = self.player("1001", "阿石")
        self.service.world.advance_clock(37)
        here = self.here(a)
        self.assertEqual(len({one["period"] for one in here["ahead"]} | {here["period"]}), len(here["ahead"]) + 1)
        began, now, self.service.next_clock = {}, self.clock[0], self.clock[0] + 55
        zone = self.service.world.players[a.player_id].zone_id
        for step in range(24 * 60 // 5):
            self.clock[0] += 55
            self.service.advance_clock()
            began.setdefault(self.service.world.hour(zone).phase()[0].id, (self.clock[0] - now) / 60)
        for one in here["ahead"]:
            self.assertAlmostEqual(one["minutes"], began[one["period"]], delta=2 * 55 / 60)

    def test_which_third_of_the_hour_it_is_is_what_the_writer_is_told(self):
        self.start(**PACED)
        a, seen = self.player("1001", "阿石"), []
        for _ in range(24):
            self.service.world.advance_clock(60)
            here = self.here(a)
            phase, into, _cycle = self.service.world.hour(here["zone"]).phase()
            self.assertIn(phase.name + "（" + phase.id + "）" + ("早段", "中段", "後段")[here["part"]], time_text(self.service.world.hour(here["zone"])))
            self.assertEqual(here["part"], min(2, 3 * into // phase.minutes))
            seen.append(here["part"])
        self.assertEqual(set(seen), {0, 1, 2})

    def test_a_clock_that_stands_still_says_none(self):
        self.start(world_clock_minutes=0)
        self.assertEqual(self.here(self.player("1001", "阿石"))["ahead"], [])

    def test_a_phase_the_clock_passes_over_is_said_at_the_start_and_not_promised(self):
        zone = self.base / "pack" / "zones" / "zone-b"
        shutil.copytree(test_play.PACK, self.base / "pack")
        env = zone / "environment.yaml"
        env.write_text(env.read_text("utf-8") + """
cycles:
  - id: "tides"
    phases:
      - {id: "day", name: "白晝", duration_min: 361, temp_c_range: [10, 20]}
      - {id: "late", name: "向晚", duration_min: 300, temp_c_range: [20, 20]}
      - {id: "dusk", name: "黃昏", duration_min: 3, temp_c_range: [20, 20]}
      - {id: "night", name: "夜晚", duration_min: 776, temp_c_range: [20, 10]}
""", "utf-8")
        plain = self.settings
        self.settings = lambda **play: replace(plain(**play), root=self.base / "pack").check()
        self.start(**PACED)
        said = [line for line in self.log.getvalue().splitlines() if "may pass over" in line]
        self.assertEqual(len(said), 1)
        for word in ("play.world_clock_minutes is 5", "zone-b", "dusk (3 min)"):
            self.assertIn(word, said[0])
        a = self.player("1001", "阿石", "zone-b")
        self.service.world.advance_clock(655)
        self.assertEqual([(one["period"], one["minutes"]) for one in self.here(a)["ahead"][:1]], [("night", 2)])
        self.asked.clear()
        self.play_turn(a, "我坐下來等到天黑。")
        self.assertNotIn("黃昏", "".join(self.asked))
        self.restart()                                                  # a minute at a time: nothing is passed over
        self.assertNotIn("may pass over", self.log.getvalue())
        self.assertEqual(self.here(a)["ahead"][0]["period"], "dusk")

    def test_it_is_the_players_own_and_not_in_the_public_summary(self):
        self.start(**PACED)
        body = self.player("1001", "阿石").call("GET", "/play/v1/world")[3]
        self.assertNotIn("ahead", json.dumps(body["world"]))

    def test_who_waits_is_told_what_the_page_shows_and_it_does_not_get_dark(self):
        self.start(**PACED)
        a = self.player("1001", "阿石")
        here, minute = self.here(a), self.service.world.layer.minute
        self.asked.clear()
        self.assertEqual(self.play_turn(a, "我坐下來等到天黑。")["status"], "committed")
        self.assertEqual(len(self.asked), 2)
        ahead = {one["period"]: one["minutes"] for one in here["ahead"]}
        there = self.service.world.hour(here["zone"])
        from theseed.session.waiting import long_text
        for request in self.asked:
            said = json.loads(request.split(SEC_WAITING + "\n", 1)[1].split("\n", 1)[0])
            self.assertEqual(said["還要多久"], {p.name: long_text(ahead[p.id]) for p in there.phases if p.id in ahead})
        self.assertEqual((self.service.world.layer.minute, self.here(a)["period"]), (minute, here["period"]))


class WeatherTests(ClockCase):
    def test_the_page_and_the_writer_have_the_same_weather(self):
        self.start(**PACED)
        a = self.player("1001", "阿石")
        seen = set()
        for _ in range(12):
            self.service.world.advance_clock(185)
            self.clock[0] += 61
            weather = self.here(a)["weather"]
            seen.add(weather)
            self.asked.clear()
            self.play_turn(a, "#look 四處看看堤岸")
            for request in self.asked:
                self.assertIn(f'"天氣": "{weather}"', request)
        self.assertGreater(len(seen), 1)


if __name__ == "__main__":
    unittest.main()
