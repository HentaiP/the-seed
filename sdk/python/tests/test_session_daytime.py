"""The clock a request tells (`theseed.session.daytime`): words, never the engine's minutes; the light only for the
engine's own day."""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
for _src in sorted((HERE.parent).glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.core.types import Phase  # noqa: E402
from theseed.pack.loader import DEFAULT_PHASES, load_zone  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.daytime import DAYLIGHT, cycle_texts, daylight, span_text, time_text  # noqa: E402
from theseed.world.state import World, phase_at  # noqa: E402

MISTWEIR = HERE.parents[2] / "kernel" / "runtime" / "examples" / "mistweir"
DAY = [Phase(pid, name, minutes, (10.0, 20.0)) for pid, name, minutes in DEFAULT_PHASES]
TIDE = [Phase("low", "退潮", 100, (0.0, 0.0), "露出石灘"), Phase("high", "漲潮", 50, (0.0, 0.0))]


def world(phases, minute, extra=()):
    return SimpleNamespace(phases=phases, minute=minute, extra_cycles=list(extra), phase=lambda: phase_at(phases, minute),
                           real_minutes=lambda minutes: None,                     # (a host that does not say how fast its clock runs)
                           phases_ahead=lambda of: World.phases_ahead(SimpleNamespace(minute=minute, clock_step=1), of))


class TimeTextTests(unittest.TestCase):
    def test_the_engines_day_says_part_next_phase_and_light(self):
        self.assertEqual(tuple(DAYLIGHT), tuple(pid for pid, _, _ in DEFAULT_PHASES))
        self.assertEqual(time_text(world(DAY, 300)),
                         "第 1 輪・上午（morning）後段；大約一小時後是「下午」；戶外光線：太陽接近頭頂，影子很短")
        self.assertIn("第 2 輪・夜晚（night）中段", time_text(world(DAY, 1440 + 840 + 300)))
        self.assertIn("是「上午」", time_text(world(DAY, 1439)))             # the next phase of the last is the first

    def test_no_minute_of_the_clock_is_said_at_any_time_of_the_day(self):
        for minute in range(1440):
            text = time_text(world(DAY, minute))
            self.assertEqual(re.findall(r"\d+", text), ["1"], text)          # the round alone, as a memory says it
            self.assertNotRegex(text, r"\d 分|／共")

    def test_the_light_follows_the_day(self):
        light = [daylight(DAY, minute) for minute in range(1440)]
        self.assertEqual(len(dict.fromkeys(light)), 12)
        self.assertIn("頭頂", light[359])
        self.assertIn("頭頂", light[360])
        self.assertIn("貼近地平線", light[660])
        self.assertTrue(all("沒有日光" in text or "全黑" in text for text in light[840:]))

    def test_a_cycle_of_the_packs_own_has_no_light_guessed(self):
        own = [Phase("morning", "上午", 60, (0.0, 0.0)), Phase("night", "夜晚", 60, (0.0, 0.0))]     # no afternoon
        for phases in (own, TIDE, DAY[1:] + DAY[:1]):
            with self.subTest(first=phases[0].id, count=len(phases)):
                self.assertEqual(daylight(phases, 5), "")
                self.assertNotIn("光線", time_text(world(phases, 5)))
        self.assertEqual(time_text(world(TIDE, 90)), "第 1 輪・退潮（low）後段；再過一會兒是「漲潮」")

    def test_a_cycle_of_one_phase_and_a_phase_of_one_minute(self):
        always = [Phase("always", "always", 1, (0.0, 0.0))]
        self.assertEqual(time_text(world(always, 0)), "第 1 輪・always早段")

    def test_the_other_cycles_say_no_minute_either(self):
        self.assertEqual(cycle_texts(world(DAY, 60, [("tide", TIDE)])),
                         {"tide": {"階段": "退潮", "進度": "中段", "接下來": "大約半小時後是「漲潮」", "說明": "露出石灘"}})

    def test_spans_are_rounded_words(self):
        said = [span_text(m) for m in (1, 10, 15, 30, 60, 90, 120, 299, 600, 100000)]
        self.assertEqual(said, ["再過一會兒", "再過一會兒", "大約一刻鐘後", "大約半小時後", "大約一小時後", "大約一個半小時後",
                                "大約兩小時後", "大約五小時後", "大約十小時後", "還要很久才"])
        for minutes in range(1, 3000):
            self.assertNotRegex(span_text(minutes), r"\d")


class RequestTests(unittest.TestCase):
    def test_english_destination_without_its_floor_number(self):
        from theseed.world import zones_meant
        names = ["第 33 層：Silver Bay"]
        self.assertEqual(zones_meant(names, "渡口鎮", "我要去 Silver Bay"), ["silver bay"])
        self.assertEqual(zones_meant(names, "渡口鎮", "我要去 Silver Bays"), [])
        self.assertEqual(zones_meant(names, "渡口鎮", "我要去 Silver Bay", ("Silver Bay",)), [])

    def test_neither_the_planner_nor_the_writer_is_sent_the_minutes(self):
        """At every minute of the example's day, and one into the next, every message of both requests; the command line's
        clock still says them."""
        zone = load_zone(MISTWEIR, "zones/zone-001")
        minutes = World(zone).cycle_minutes()
        self.assertGreater(minutes, 60)
        for minute in range(minutes + 1):
            clock = World(zone, start_minute=minute)
            requests = Session(clock, None).preview("我問現在是什麼時候。")
            for part in ("planner", "writer"):
                sent = [m["content"] for m in requests[part]["messages"]]
                self.assertIn(time_text(clock), sent[-1])
                self.assertNotRegex("\n".join(sent), r"第 \d+ 分|共 \d+ 分|已進行_分|時長_分")
            self.assertRegex(clock.clock_text(), r"第 \d+ 分／共 \d+ 分")


if __name__ == "__main__":
    unittest.main()
