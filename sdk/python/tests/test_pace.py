#!/usr/bin/env python3
"""A world whose clock runs faster than its players live: how often its weather may change (`WeatherPace`), and how long it
is until an hour of the day, in the players' own time (`World.clock_rate`, `theseed.session.waiting`).

    python sdk/python/tests/test_pace.py
"""

from __future__ import annotations

import collections
import copy
import json
import random
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

from test_shared_world import SharedCase, contents, plan, scene, script  # noqa: E402

from theseed.core.sections import SEC_WAITING  # noqa: E402
from theseed.core.types import Phase  # noqa: E402
from theseed.session.daytime import time_text  # noqa: E402
from theseed.session.shared import SharedWorld, SharedWorldError  # noqa: E402
from theseed.session.waiting import hours_ahead, long_text, waits  # noqa: E402
from theseed.world import WeatherPace, World  # noqa: E402

DAY = 24 * 60
SCENES = ("海風吹過堤面，遠處傳來水聲。", "雲影慢慢移過石階。", "有人在屋簷下收起漁網。", "一只水桶滾過你腳邊，停在牆角。")
#: a day of the world in 4.4 hours of the players': 5 of its minutes every 55 seconds
FAST = 5 * 60 / 55


def spells(world: World, days: int) -> list[tuple[str, int]]:
    """(weather, how many minutes it lasted), one after another."""
    out: list[list] = []
    for world.minute in range(0, days * DAY, 5):
        now = world.weather()
        if out and out[-1][0] == now:
            out[-1][1] += 5
        else:
            out.append([now, 5])
    return [tuple(one) for one in out]


class WeatherTests(SharedCase):
    def zone(self, **kw) -> World:
        return World(self.zones["zone-a"], **kw)

    def test_unless_it_is_told_otherwise_the_weather_is_the_one_it_always_was(self):
        """The formula of before, written out: the half hour and the seed say it."""
        for seed in (0, 7, 12345):
            for world in (self.zone(seed=seed), self.zone(seed=seed, weather_pace=WeatherPace()), self.zone(seed=seed, weather_pace=WeatherPace(30, 0))):
                names = world.zone.env["atmosphere"]["weather_cycle"]
                for world.minute in range(0, 5 * DAY, 7):
                    self.assertEqual(world.weather(), random.Random(f"{seed}:{world.minute // 30}").choice(names))

    def test_it_changes_no_more_often_than_the_pace_says(self):
        """Never three weathers within one interval, wherever it begins."""
        for pace in (WeatherPace(180), WeatherPace(180, 30), WeatherPace(45, 50)):
            for seed in range(3):
                world = self.zone(seed=seed, weather_pace=pace)
                lasted = spells(world, 30)
                self.assertGreater(len(lasted), 10)
                self.assertTrue(all(minutes >= pace.minutes for _, minutes in lasted[1:-1]))

    def test_a_draw_that_stays_makes_a_weather_last_and_no_weather_rarer(self):
        """With the same table, half of the draws staying: a spell is about twice as long, and each weather is there about as
        much of the time as its author has it."""
        mean, share = {}, {}
        for stay in (0, 50):
            minutes, count = collections.Counter(), 0
            for seed in range(6):
                for name, lasted in spells(self.zone(seed=seed, weather_pace=WeatherPace(60, stay)), 120):
                    minutes[name] += lasted
                    count += 1
            mean[stay] = sum(minutes.values()) / count
            share[stay] = {name: lasted / sum(minutes.values()) for name, lasted in minutes.items()}
        self.assertGreater(mean[50], 1.6 * mean[0])
        self.assertLess(mean[50], 2.4 * mean[0])
        for name, part in share[0].items():
            self.assertAlmostEqual(share[50][name], part, delta=0.08)

    def test_it_is_the_same_however_the_clock_got_there(self):
        pace = WeatherPace(90, 60)
        walked = self.zone(seed=3, weather_pace=pace)
        for minute in range(0, 4 * DAY, 5):
            self.assertEqual(walked.minute, minute)
            self.assertEqual(walked.weather(), self.zone(seed=3, start_minute=minute, weather_pace=pace).weather())
            walked.advance(5)

    def test_what_a_pace_may_say(self):
        for bad in (dict(minutes=0), dict(minutes=True), dict(minutes=1.5), dict(minutes=7 * DAY + 1), dict(stay_percent=-1),
                    dict(stay_percent=91), dict(stay_percent="5")):
            with self.subTest(bad), self.assertRaises(ValueError):
                WeatherPace(**bad)

    def test_a_zone_without_a_weather_has_none(self):
        zone = self.zones["zone-a"]
        zone.env["atmosphere"].pop("weather_cycle", None)
        self.assertIsNone(World(zone, weather_pace=WeatherPace(180, 30)).weather())


class HoursTests(SharedCase):
    def test_the_phases_ahead_are_all_the_others_each_when_the_clock_gets_there(self):
        world = World(self.zones["zone-a"])
        for minute in range(0, DAY, 17):
            world.minute = minute
            ahead = world.phases_ahead()
            self.assertEqual({p.id for p, _ in ahead}, {p.id for p in world.phases} - {world.phase()[0].id})
            for phase, minutes in ahead:
                world.minute = minute + minutes
                self.assertEqual(world.phase()[:2], (phase, 0))

    def test_a_clock_of_the_players_own_pace_says_what_was_always_said(self):
        world = World(self.zones["zone-a"])
        for world.minute in range(0, 2 * DAY, 1):
            world.clock_rate = None
            said = time_text(world)
            for world.clock_rate in (0, 1.0):
                self.assertEqual(time_text(world), said)

    def test_a_faster_clock_is_told_in_the_players_time(self):
        """An hour before the evening is eleven minutes of theirs, and nobody says an hour."""
        world = World(self.zones["zone-a"])
        first, second = world.phases[:2]
        world.minute = first.minutes - 60
        self.assertIn(f"大約一小時後是「{second.name}」", time_text(world))
        world.clock_rate = FAST
        self.assertEqual(world.real_minutes(60), 11)
        self.assertIn(f"大約一刻鐘後是「{second.name}」", time_text(world))
        self.assertEqual(hours_ahead(world)["還要多久"][second.name], "大約 10 分鐘")

    def test_how_long_is_said(self):
        for minutes, said in ((1, "不到 5 分鐘"), (4, "不到 5 分鐘"), (5, "大約 5 分鐘"), (23, "大約 25 分鐘"), (57, "大約 55 分鐘"),
                              (60, "大約一小時"), (88, "大約一個半小時"), (165, "大約三小時"), (800, "還要很久")):
            self.assertEqual(long_text(minutes), said)

    #: lines that wait for an hour, or ask how long it is until one
    WAIT = ("我等到天黑", "我在這裡等到晚上再出發。", "睡到天亮", "找個地方休息到明天早上", "還要多久才天黑？", "什麼時候天亮", "我坐到日出", "等天黑", "等太阳下山",
            "过夜，明早再走", "我问他几点天黑", "等到下午", "打發時間到傍晚", "快轉到晚上", "我靠著牆，一直等到入夜。", "我躺下來睡到隔天早上，再去找他", "離天黑還要多久",
            "天什麼時候會黑？", "我對凜說：「還要多久才天亮？」", "我在旅店過夜", "先睡一覺再說", "我們在營火旁守到黎明。", "天亮還要多久", "我就這樣坐著，直到黃昏",
            "等到中午就出發", "我對老船家說：「幾點天黑？」", "待到傍晚為止")
    #: lines that do something else, whatever words are in them
    ELSE = ("我待在夜市買東西", "我在夜市等他回答", "我等他回答", "我四處看看", "晚上好", "我對老船家說：「早上那艘船呢？」", "我的等級是多少", "今晚的月亮真圓", "我走向市集", "",
            "我不等到天黑了，現在就走", "別等到天亮，快跑", "我在早上的市集等朋友", "我問他昨天晚上什麼時候回來的", "等等我，天黑路滑", "這附近哪裡能過夜？", "我等她把晚上的事說完",
            "我對凜說：「我會等到天黑。」", "我睡不著，起來看月亮", "我坐到日出客棧的門口", "我把休息時間留到下午茶", "太陽好大，我躲到樹下等船", "我守著夜裡的篝火", "他說等到晚上的鐘聲響起",
            "多久沒見到黃昏了", "我跳到早上那艘船上", "我等了好久，天還是黑的", "上午的課什麼時候開始")

    def test_which_lines_wait(self):
        phases = World(self.zones["zone-a"]).phases
        self.assertGreaterEqual(min(len(self.WAIT), len(self.ELSE)), 20)
        for line in self.WAIT:
            with self.subTest(line):
                self.assertTrue(waits(line, phases))
        for line in self.ELSE:
            with self.subTest(line):
                self.assertFalse(waits(line, phases))

    def test_declining_to_wait_in_either_script(self):
        for line in ("我不應該等到天黑，現在就走。", "我不应该等到天黑，现在就走。", "我不该等到天黑。"):
            self.assertFalse(waits(line), line)

    def test_declining_to_wait_or_stay_the_night_is_not_a_wait(self):
        for line in ("别等到天亮，快跑", "我没等到天亮", "我在旅店不過夜", "我在旅店不想睡覺", "我在旅店不要过夜"):
            with self.subTest(line):
                self.assertFalse(waits(line))
        self.assertTrue(waits("我在不夜城過夜"))

    def test_the_hours_of_a_zone_are_read_like_the_players_words(self):
        for name in ("开市", "ＰＭ"):
            with self.subTest(name):
                phases = [Phase("market", name, 60, (0.0, 0.0))]
                self.assertTrue(waits(f"我等到{name}", phases))
                self.assertTrue(waits(f"還要多久才{name}？", phases))

    def test_an_hour_only_this_zone_has(self):
        tide = [Phase("low", "退潮", 60, (0.0, 0.0)), Phase("high", "漲潮", 60, (0.0, 0.0)), Phase("x", "零", 60, (0.0, 0.0))]
        for line, said in (("我坐在石頭上等到退潮。", True), ("還要多久漲潮？", True), ("我在退潮的灘上等人", False), ("我等到零", False)):
            self.assertEqual((waits(line, tide), waits(line)), (said, False), line)

    def test_an_hour_the_clock_passes_over_is_not_promised(self):
        """Five minutes at a time, and a dusk of three: from where it is, the clock goes from 660 to 665, and dusk is 661 to 663."""
        zone = copy.copy(self.zones["zone-a"])
        zone._primary = [Phase(pid, name, minutes, (0.0, 0.0)) for pid, name, minutes in
                         (("day", "白晝", 361), ("late", "向晚", 300), ("dusk", "黃昏", 3), ("night", "夜晚", 776))]
        for minute, dusk in ((655, False), (656, True), (657, True), (658, True), (0, False), (2, True)):
            world = World(zone, start_minute=minute)
            world.clock_rate, world.clock_step = FAST, 5
            ahead = {phase.id: left for phase, left in world.phases_ahead()}
            seen = {}
            for k in range(1, 288):
                there = World(zone, start_minute=minute + 5 * k)
                if there.phase()[0] is not world.phase()[0]:
                    seen.setdefault(there.phase()[0].id, 5 * k)
                elif seen:
                    break
            self.assertEqual((ahead, "dusk" in ahead), (seen, dusk))                 # said is what the clock then shows, and when
            self.assertEqual("黃昏" in time_text(world) + json.dumps(hours_ahead(world), ensure_ascii=False), dusk)
        self.assertEqual([p.id for p in world.phases_passed_over()], ["dusk"])
        world.clock_step = 1
        self.assertEqual((world.phases_passed_over(), [p.id for p, _ in world.phases_ahead()]), ([], ["late", "dusk", "night"]))

class SharedPaceTests(SharedCase):
    def made(self, **kw) -> SharedWorld:
        w = SharedWorld.create(self.zones, memory=False, pack_lock=self.lock, **kw)
        self.addCleanup(w.close)
        w.add_player("alice", "阿石", "zone-a")
        return w

    def asked(self, w: SharedWorld, line: str) -> list[str]:
        self.told = getattr(self, "told", -1) + 1                  # (a scene told as the last was is asked for again)
        model = script(plan("往前走"), scene(SCENES[self.told % len(SCENES)]))
        self.assertEqual(w.act("alice", line, model).status, "committed")
        return [contents(call["messages"]) for call in model.calls]

    def test_a_turn_is_told_the_weather_a_host_shows(self):
        """At every pace: the weather and the hour of the request are those of `SharedWorld.hour`."""
        for pace in (WeatherPace(), WeatherPace(180, 30), WeatherPace(7, 80)):
            w = self.made(weather_pace=pace, clock_rate=FAST)
            for _ in range(8):
                w.advance_clock(215)
                shown = w.hour("zone-a")
                for request in self.asked(w, "我走上堤岸。"):
                    state = json.loads(request.split("【引擎狀態】\n", 1)[1].split("\n【", 1)[0])
                    self.assertEqual((state["天氣"], state["時間"]), (shown.weather(), time_text(shown)))

    def test_who_waits_is_told_how_long_and_the_clock_stays(self):
        w = self.made(clock_rate=FAST)
        minute = w.layer.minute
        requests = self.asked(w, "我坐下來等到天黑。")
        self.assertEqual(len(requests), 2)                         # the planner's and the writer's: both say it
        said = hours_ahead(w.hour("zone-a"))
        self.assertEqual(set(said["還要多久"]), {p.name for p in w.hour("zone-a").phases[1:]})
        for request in requests:
            self.assertEqual(json.loads(request.split(SEC_WAITING + "\n", 1)[1].split("\n", 1)[0]), said)
        self.assertEqual(w.layer.minute, minute)

    def test_nobody_else_is_told_anything_new(self):
        """A line that waits for nothing; a clock that stands still; a host that does not say how fast its clock runs."""
        for rate, line in ((FAST, "我走上堤岸。"), (0, "我等到天黑。"), (None, "我等到天黑。")):
            with self.subTest(rate=rate, line=line):
                for request in self.asked(self.made(clock_rate=rate), line):
                    self.assertNotIn(SEC_WAITING, request)

    def test_it_is_no_part_of_a_save(self):
        """Another pace at every open, and the files do not say which."""
        files = []
        for i, kw in enumerate(({}, {"weather_pace": WeatherPace(180, 30), "clock_rate": FAST})):
            w = SharedWorld.create(self.zones, self.base / f"s{i}", pack_lock=self.lock, memory=False, **kw)
            w.advance_clock(300)
            w.close()
            files.append((self.base / f"s{i}" / "world.json").read_bytes())
        self.assertEqual(*files)
        w = SharedWorld.open(self.zones, self.base / "s0", memory=False, weather_pace=WeatherPace(180, 30), clock_rate=FAST)
        self.addCleanup(w.close)
        self.assertEqual((w.hour("zone-a").weather_pace, w.hour("zone-a").clock_rate), (WeatherPace(180, 30), FAST))

    def test_what_a_rate_may_be(self):
        for bad in (-1, float("nan"), float("inf"), "5", True):
            with self.subTest(bad), self.assertRaises(SharedWorldError):
                SharedWorld.create(self.zones, memory=False, clock_rate=bad)


if __name__ == "__main__":
    unittest.main()
