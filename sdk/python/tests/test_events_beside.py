#!/usr/bin/env python3
"""What a world does by itself (events, bells, the hour) while several turns of one zone run beside each other (`zone_turns`), and while its
clock runs faster than its players live: what goes wrong, if it does, only where the two meet. Whatever a turn began with, what it commits goes
on from the world as it is by then.

    python sdk/python/tests/test_events_beside.py
"""

from __future__ import annotations

import json
import random
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_living import LivingCase, table  # noqa: E402
from test_shared_world import BELL, LIT, plan, scene  # noqa: E402
from test_world_events import CALL, SAFE, simple  # noqa: E402
from test_zone_turns import SCENES, Meeting, ZoneCase  # noqa: E402

from theseed.core.sections import SEC_CHIME, SEC_EVENT, SEC_FINISHED, SEC_LISTED, SEC_MEANWHILE, SEC_QUIET, SEC_ROUTINE, SEC_WAITING  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.session.waiting import long_text  # noqa: E402
from theseed.world import WeatherPace, World  # noqa: E402

DAY = 1440
#: a day with a dusk of three minutes, between 660 and 665
CYCLE = """
cycles:
  - id: "tides"
    phases:
      - {id: "day", name: "白晝", duration_min: 361, temp_c_range: [10, 20]}
      - {id: "late", name: "向晚", duration_min: 300, temp_c_range: [20, 20]}
      - {id: "dusk", name: "黃昏", duration_min: 3, temp_c_range: [20, 20]}
      - {id: "night", name: "夜晚", duration_min: 776, temp_c_range: [20, 10]}
"""
#: a day of the world in 4.4 hours of its players': five minutes every 55 seconds
FAST = 5 * 60 / 55


def once(model, happens, at: int = 2):
    """`model`, and `happens()` while its `at`th answer is being written."""
    real, done = model.chat_json, []

    def chat_json(messages, schema, name, temperature=None):
        if len(model.requests) + 1 == at and not done:
            done.append(1)
            happens()
        return real(messages, schema, name, temperature)
    model.chat_json = chat_json
    return model


class BesideCase(LivingCase, ZoneCase):
    """Zone A with a bell every hour, and an event whose first stage waits for so many who light a lantern."""

    def setUp(self):
        super().setUp()
        path = self.zone_dir("zone-a") / "environment.yaml"
        path.write_text(path.read_text("utf-8") + '\nspecial_weather: [{id: "still", note: "一點風也沒有"}]\n'
                        'chimes:\n  bells:\n    - {id: "tower", name: "塔鐘", say: "塔鐘響了"}\n', "utf-8")
        self.reload()

    def event(self, goal: int = 2, zone: str = "zone-a", **more) -> None:
        data = simple("x", 1000, 1000, counts={"lit": {"name": "點燈的人", "goal": goal, "flags": ["lantern_lit"]}}, **more)
        data["stages"][0].update(done_when={"counts": ["lit"]})
        data["stages"][1].update(announce=CALL)
        folder = self.zone_dir(zone) / "events"
        folder.mkdir(exist_ok=True)
        (folder / "x.yaml").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.reload()

    def quest(self, name: str, front: str, flag: str = "") -> None:
        (self.zone_dir("zone-a") / "quests" / f"{name}.md").write_text(
            f'---\nquest_id: "{name}"\ntitle: "{name}"\ntype: "side_story"\nzone_id: "zone-a"\n{front}---\n\n照著做就好。\n'
            + (f"\nworld_flag.{flag} = true\n" if flag else ""), "utf-8")

    def on(self, w) -> dict | None:
        return w.layer.living.get("zone-a", {}).get("event")

    def calls(self, w) -> list[str]:
        return [e["text"] for e in w.layer.events if e["kind"] == "event"]

    def saved(self, w) -> None:
        """What is on the disk is what the world holds, and opens as that."""
        layer = w.layer
        again = self.reopened()
        self.assertEqual((again.layer.living, again.layer.turn, again.layer.commits, again.notes), (layer.living, layer.turn, layer.commits, []))


class CountTests(BesideCase):
    def test_two_at_once_are_two_and_the_last_one_moves_the_stage_once(self):
        """Both scenes are written before either counts, so neither turn began with the other's."""
        for goal, players, stage, have in ((2, 2, "s1", 2), (3, 2, "s0", 2), (2, 4, "s1", 2)):
            with self.subTest(goal=goal, players=players):
                self.setUp()
                self.event(goal)
                w, meeting = self.world(4, players), Meeting(together=players)
                w.start_event("zone-a", "x")
                version = w.layer.version
                done = self.play(w, {f"p{i}": ("我點燈。", meeting.model(*LIT, at=2)) for i in range(players)})
                self.assertEqual([(r.status, r.flags_set) for r in done.values()], [("committed", ("lantern_lit",))] * players)
                self.assertEqual(meeting.most, players)
                self.assertEqual((self.on(w)["stage"], self.on(w)["counts"]), (stage, {"lit": have}))
                self.assertEqual((len(self.calls(w)), w.layer.version - version), (stage == "s1", stage == "s1"))
                self.assertTrue(all(p.living["counted"]["counts"] == ["lit"] for p in w.players.values()))     # each did it, more than were needed too
                self.saved(w)

    def test_one_player_is_in_a_count_once_whoever_else_counts_meanwhile(self):
        self.event(9)
        self.quest("two", 'flag_rules:\n  other: {trigger: "玩家添燈油"}\n')
        path = self.zone_dir("zone-a") / "events" / "x.yaml"
        path.write_text(path.read_text("utf-8").replace('["lantern_lit"]', '["lantern_lit", "other"]'), "utf-8")
        self.reload()
        w = self.world(3, 3)
        w.start_event("zone-a", "x")
        for n, flag in enumerate(("lantern_lit", "other")):
            meeting = Meeting(together=3)
            self.play(w, {f"p{i}": ("我做一件事。", meeting.model(plan("做", [], [flag]), scene(SCENES[3 * n + i]), at=2)) for i in range(3)})
        self.assertEqual(self.on(w)["counts"], {"lit": 3})
        self.saved(w)


class MovedOnTests(BesideCase):
    """The event goes on, is over or is stopped while somebody's scene is still being written."""

    def setUp(self):
        super().setUp()
        self.quest("watch", 'during: ["x/s0"]\nflag_rules:\n  steps_kept: {trigger: "玩家攔住要下水的人"}\n')

    KEEP = [plan("攔住人", [], ["steps_kept"]), scene("你伸手攔住了他。")]
    AFTER = [plan("看看四周"), scene("石階上已經沒有人了，水聲低低的。")]

    def test_a_turn_for_a_stage_that_is_over_is_played_again_in_the_one_that_is_on(self):
        """The last lantern is lit while it is written. What it asks then is of the new stage alone, and nobody is said to have been first."""
        self.event(1)
        w = self.world(2, 2)
        w.start_event("zone-a", "x")
        lights = lambda: self.assertTrue(w.act("p1", "我點燈。", Meeting().model(*LIT)).committed)          # noqa: E731
        model = once(Meeting().model(*self.KEEP, *self.AFTER), lights)
        result = w.act("p0", "我攔住他。", model, again=lambda: True)
        self.assertEqual((result.status, result.flags_set, len(model.requests), self.on(w)["stage"]), ("committed", (), 4, "s1"))
        for request in model.requests[:2]:
            self.assertIn("x 的第 0 段。", request)
            self.assertNotIn(SEC_MEANWHILE, request)
        for request in model.requests[2:]:
            self.assertIn("x 的第 1 段。", request)
            for past in ("x 的第 0 段。", "點燈的人", "玩家攔住要下水的人", "已經有人先做到", "旅人"):
                self.assertNotIn(past, request)
            self.assertIn(SEC_MEANWHILE, request)
        self.assertNotIn("steps_kept", w.players["p0"].personal_flags.get("zone-a", ()))
        self.saved(w)

    def test_without_time_for_another_it_is_void_and_the_event_stays_where_it_went(self):
        for happens, on in ((lambda w: w.advance_clock(1000), "s1"), (lambda w: w.advance_clock(2000), None), (lambda w: w.stop_event(), None)):
            with self.subTest(on=on):
                self.setUp()
                self.event(1)
                w = self.world(2, 1)
                w.start_event("zone-a", "x")
                result = w.act("p0", "我攔住他。", once(Meeting().model(*self.KEEP), lambda: happens(w)))
                self.assertEqual((result.status, w.layer.turn), ("discarded", 0))
                self.assertEqual(self.on(w) and self.on(w)["stage"], on)
                self.saved(w)

    def test_a_turn_that_counts_in_an_event_that_ended_meanwhile_brings_none_of_it_back(self):
        """Its flag holds, for it is the player's own; the event that is over stays over, however it ended, and counts nobody any more."""
        for happens, how in ((lambda w: w.stop_event(), "stopped"), (lambda w: w.advance_clock(2000), "over")):
            with self.subTest(how):
                self.setUp()
                self.event(1)
                w = self.world(2, 1)
                w.start_event("zone-a", "x")
                result = w.act("p0", "我點燈。", once(Meeting().model(*LIT), lambda: happens(w)))
                self.assertEqual((result.status, result.flags_set), ("committed", ("lantern_lit",)))
                self.assertEqual((self.on(w), w.layer.living["zone-a"]["past"]["x"]["how"]), (None, how))
                self.assertNotIn("counted", w.players["p0"].living)
                self.saved(w)

    def test_the_clock_that_moves_no_stage_changes_nothing_of_a_count(self):
        self.event(5)
        w = self.world(2, 2)
        w.start_event("zone-a", "x")
        counts = lambda: self.assertTrue(w.act("p1", "我點燈。", Meeting().model(*LIT)).committed)                 # noqa: E731
        self.assertTrue(w.act("p0", "我點燈。", once(Meeting().model(*LIT), lambda: (counts(), w.advance_clock(30)))).committed)
        self.assertEqual((self.on(w)["counts"], self.on(w)["since"]), ({"lit": 2}, 0))
        self.saved(w)

    def test_what_is_seen_after_a_quest_is_told_to_who_did_it_and_not_to_who_came_second(self):
        """Two after one flag of the world: only the one who set it has the lines after it, though both were written."""
        self.event(9)
        self.quest("bell", 'flag_rules:\n  gate_barred: {scope: "world", trigger: "玩家把門閂上"}\nafterwards: {gate_barred: "門後有人輕輕道了聲謝。"}\n')
        self.reload()
        w, meeting = self.world(2, 2), Meeting(together=2)
        barred = [plan("把門閂上", [], ["gate_barred"]), scene("門閂落下，木頭悶悶地響了一聲。")]
        done = self.play(w, {f"p{i}": ("我把門閂上。", meeting.model(*barred, *self.AFTER, at=2)) for i in range(2)}, again=lambda: True)
        first = next(p for p, r in done.items() if r.flags_set)
        for i in range(2):
            model = Meeting().model(*self.plain(i + 2))
            w.act(f"p{i}", "我站著。", model)
            self.assertEqual([SEC_FINISHED in request for request in model.requests], [f"p{i}" == first] * 2)

    def test_what_was_kept_from_a_turn_is_not_told_it_when_it_is_played_again(self):
        """A flag of the world two quests share: one everybody knows, one of a stage that waits for something else. Who comes second is told that
        somebody was first in the words their own requests had, not in those of the quest that is kept from them."""
        self.event(9)
        self.quest("daily", "", "gate_barred")
        self.quest("inner", 'prerequisites: ["relic_found"]\nduring: ["x/s0"]\nflag_rules:\n  gate_barred: {scope: "world", trigger: "關上通往秘密內庭的門"}\n')
        self.reload()
        w, meeting = self.world(2, 2), Meeting(together=2)
        w.start_event("zone-a", "x")
        barred = [plan("把門閂上", [], ["gate_barred"]), scene("門閂落下，木頭悶悶地響了一聲。")]
        models = {f"p{i}": meeting.model(*barred, *self.AFTER, at=2) for i in range(2)}
        done = self.play(w, {pid: ("我把門閂上。", model) for pid, model in models.items()}, again=lambda: True)
        late = next(p for p, r in done.items() if not r.flags_set)
        self.assertEqual(len(models[late].requests), 4)
        for request in models[late].requests:
            self.assertNotIn("內庭", request)
        for request in models[late].requests[2:]:
            told = json.loads(request.split(SEC_MEANWHILE + "\n", 1)[1].split("\n", 1)[0])
            self.assertEqual(told, {"已經有人先做到": ["gate_barred"]})


class HourTests(BesideCase):
    """The clock goes on while they write: over a ring, over midnight."""

    def heard(self, w, pid: str, i: int, happens=lambda: None) -> str:
        model = once(Meeting().model(*self.plain(i)), happens)
        self.assertTrue(w.act(pid, "我四下走走。", model).committed)
        first, second = (("ring" if SEC_CHIME in r else "") + ("none" if SEC_QUIET in r else "") for r in model.requests)
        self.assertEqual(first, second)                          # both requests of a turn are of one moment
        return first

    def test_each_hears_each_ring_once_whoever_writes_beside_them_when_it_comes(self):
        w = self.world(3, 3, start_minute=50)
        self.assertEqual(self.heard(w, "p0", 0, lambda: w.advance_clock(12)), "none")        # it came while they wrote: 1:02
        meeting = Meeting(together=3)
        models = {f"p{i}": meeting.model(*self.plain(i + 1), at=1) for i in range(3)}
        self.play(w, {pid: ("我四下走走。", model) for pid, model in models.items()})
        for model in models.values():
            self.assertEqual([SEC_CHIME in r for r in model.requests], [True, True])
        self.assertEqual([p.living["heard"] for p in w.players.values()], [{"zone-a": 60}] * len(w.players))
        self.assertEqual(self.heard(w, "p1", 4), "none")
        w.advance_clock(58)                                      # 2:00
        self.assertEqual(self.heard(w, "p2", 5, lambda: w.advance_clock(61)), "ring")        # and 3:00 while they write this one
        self.assertEqual(self.heard(w, "p2", 3), "ring")
        self.assertEqual(self.heard(w, "p2", 4), "none")
        self.saved(w)

    def test_a_turn_played_again_hears_the_ring_it_would_have_heard(self):
        """The first time came to nothing: nothing was heard."""
        w = self.world(2, 2, start_minute=60)
        rings = lambda: self.assertTrue(w.act("p1", "我敲鐘。", Meeting().model(*BELL)).committed)                 # noqa: E731
        model = once(Meeting().model(*BELL, plan("看看"), scene("銅鐘還在輕輕晃。")), rings)
        self.assertTrue(w.act("p0", "我敲鐘。", model, again=lambda: True).committed)
        self.assertEqual([SEC_CHIME in r for r in model.requests], [True] * 4)
        self.assertEqual(self.heard(w, "p0", 1), "none")

    def test_over_midnight_the_day_is_handled_once_and_what_comes_with_it_comes_once(self):
        """The second day brings an event and a weather. A crowd is in the zone when it breaks."""
        env = self.zone_dir("zone-a") / "environment.yaml"
        env.write_text(env.read_text("utf-8") + '\nweather_days: [{day: 2, weather: "still"}]\n', "utf-8")
        self.event(9, starts={"from_day": 2})
        path = self.zone_dir("zone-a") / "events" / "x.yaml"
        data = json.loads(path.read_text("utf-8"))
        data["stages"][0]["announce"] = SAFE
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.reload()
        w, made = self.world(4, 4, start_minute=DAY - 5), []
        real = w.memory.prepare_consolidation
        w.memory.prepare_consolidation = lambda npc, **kw: made.append(w.layer.minute // DAY) or real(npc, **kw)
        talk = lambda i, n: [plan("和老船家聊天", ["老船家"]), scene(SCENES[(i + n) % 6] + f"第{n}回。", ["老船家"], [("老船家", f"第{n}{i}件事。")])]   # noqa: E731
        meeting = Meeting(together=4)
        models = {f"p{i}": meeting.model(*talk(i, 1), at=2) for i in range(4)}
        once(models["p0"], lambda: w.advance_clock(10))
        self.play(w, {pid: ("我說第一天的話。", model) for pid, model in models.items()})
        self.assertEqual((self.on(w)["since"], self.calls(w), w.hour("zone-a").weather()), (DAY, [SAFE], "still"))
        models = {f"p{i}": Meeting(together=2, patience=0.3).model(*talk(i, 2)) for i in range(4)}
        self.play(w, {pid: ("我說第二天的話。", model) for pid, model in models.items()})
        self.assertEqual((made, w.layer.consolidated_days["zone-a"], w.layer.turn, self.calls(w)), ([1], 1, 8, [SAFE]))
        for model in models.values():
            self.assertTrue(all("x 的第 0 段。" in r and "一點風也沒有" in r for r in model.requests))
        self.saved(w)

    def test_a_crowd_a_clock_and_a_host_at_once_leave_a_world_that_opens(self):
        """Six players who light, ring and look, a clock that goes on and a host who begins and stops, for a while: nothing is lost, nothing is
        there twice, and an event is counted once each time it is here."""
        self.event(3, repeatable=False)
        data = {**simple("again", 40, 40), "repeatable": True, "rest_minutes": DAY}
        (self.zone_dir("zone-a") / "events" / "again.yaml").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.reload()
        w, rng, stop, failed, begun = self.world(4, 6), random.Random(11), threading.Event(), [], [0]

        def host() -> None:
            while not stop.wait(0.004):
                try:
                    what = rng.choice(("clock", "clock", "begin", "stop"))
                    if what == "clock":
                        w.advance_clock(rng.choice((7, 25, 60)))
                    elif what == "begin":
                        w.start_event("zone-a", rng.choice(("x", "again", "again")))
                        begun[0] += 1
                    else:
                        w.stop_event()
                except ValueError as refused:
                    if not any(why in str(refused) for why in ("no event is on", "an event is on already", "was here already")):
                        failed.append(refused)
                except BaseException as failure:              # noqa: BLE001 - shown below
                    failed.append(failure)
        thread, committed = threading.Thread(target=host), 0
        thread.start()
        try:
            for n in range(12):
                turns = {f"p{i}": ("我做一件事。", Meeting(together=2, patience=0.02).model(
                    plan("做一件事", [], ["lantern_lit"] if n == i else []), scene(SCENES[(n + i) % 6] + f"這是第{n}次。"))) for i in range(6)}
                done = self.play(w, turns)
                committed += sum(r.committed for r in done.values())
        finally:
            stop.set()
            thread.join(30)
        self.assertEqual((failed, committed, w.layer.turn), ([], 72, 72))
        living = w.layer.living["zone-a"]
        runs = [some["runs"] for some in living.get("past", {}).values()] + [living["event"]["run"] - living.get("past", {}).get(living["event"]["id"], {}).get("runs", 0)
                                                                            for _ in range("event" in living)]
        self.assertEqual(sum(runs), begun[0])
        self.assertEqual(json.loads(json.dumps(living)), self.ledger("world.json")["living"]["zone-a"])
        self.assertEqual({flag for p in w.players.values() for flag in p.personal_flags.get("zone-a", ())}, {"lantern_lit"})
        self.saved(w)


class FastClockTests(BesideCase):
    """A day of 4.4 hours: which minutes are the world's and which are the players'."""

    def test_the_routine_the_bells_and_the_stages_go_by_the_minutes_of_the_world(self):
        """How fast the clock runs, and how often the weather is drawn, changes no hour of any of them."""
        self.routine(table(), load=False)
        self.event(9, starts={"from_day": 1})
        slow = self.world(1, 0)
        slow_moments = []
        fast = SharedWorld.create(self.zones, None, memory=False, clock_rate=FAST, weather_pace=WeatherPace(180, 30))
        self.addCleanup(fast.close)
        for minutes in [0, *([25] * 100)]:
            for w in (slow, fast):
                if minutes:
                    w.advance_clock(minutes)
            seen = [w.hour("zone-a") for w in (slow, fast)]
            for hour in seen:
                hour.weather_pace = WeatherPace()               # (the one thing that may differ: a routine may go by the weather)
            slow_moments.append(tuple((hour.minute, [line.say for _, line in hour.routine_lines()], hour.ring(), hour.event) for hour in seen))
        for one, other in slow_moments:
            self.assertEqual(one, other)
        self.assertEqual(slow.layer.living, fast.layer.living)
        self.assertEqual(slow.layer.living["zone-a"]["past"]["x"]["ended"], 2000)

    def test_what_is_said_of_how_long_it_is_goes_by_the_players_and_stands_beside_the_rest(self):
        """One request with all of it: the hours a waiting player is told are theirs (over five times as few), the ring and what is there are the
        world's of this minute."""
        self.routine(table(), load=False)
        self.event(9)
        for rate, until_noon in ((1, "大約 5 小時"), (FAST, "大約 55 分鐘")):
            with self.subTest(rate=rate):
                w = SharedWorld.create(self.zones, None, memory=False, clock_rate=rate, start_minute=60)
                self.addCleanup(w.close)
                w.add_player("p0", "旅人", "zone-a")
                w.start_event("zone-a", "x")
                w.act("p0", "我四下走走。", Meeting().model(*self.plain(0)))
                model = Meeting().model(*self.plain(1))
                w.advance_clock(1)
                w.act("p0", "我坐著等到下午。", model)
                for request in model.requests:
                    for section in (SEC_WAITING, SEC_EVENT, SEC_ROUTINE, SEC_QUIET, SEC_LISTED):
                        self.assertIn(section, request)
                    told = json.loads(request.split(SEC_WAITING + "\n", 1)[1].split("\n", 1)[0])
                    self.assertIn(until_noon.replace("大約 5 小時", "大約五小時"), told["還要多久"].values(), told)

    def test_an_hour_the_clock_passes_over_is_nowhere_and_what_was_to_begin_in_it_begins(self):
        """Five minutes at a time, and a dusk of three that lies between two moves. The routine has a line for it, an event is to begin in it, and
        that brings a weather: what a host shows of the hour, what the models are told and what the world does are of one moment at each move."""
        zone = self.zone_dir("zone-b")
        env = zone / "environment.yaml"
        env.write_text(env.read_text("utf-8") + CYCLE + 'special_weather: [{id: "still", note: "一點風也沒有"}]\nchimes: {every_min: 331, bells: [{id: "tower", name: "潮鐘", say: "潮鐘響了"}]}\n', "utf-8")
        said = {"day": "灰雁在曬太陽。", "late": "灰雁往回飛。", "dusk": "灰雁停在半空。", "night": "灰雁睡了。"}
        (zone / "routine.json").write_text(json.dumps({"schema": "the-seed/routine/v1", "groups": [
            {"id": "geese", "name": "灰雁", "plan": [{"phase": phase, "say": say} for phase, say in said.items()]}]}, ensure_ascii=False), "utf-8")
        data = simple("x", 9, 1000, starts={"from_day": 1, "phases": ["dusk"]})
        data["stages"][0]["weather"] = "still"
        (zone / "events").mkdir()
        (zone / "events" / "x.yaml").write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.reload()
        w = SharedWorld.create(self.zones, None, memory=False, clock_rate=FAST, clock_step=5, weather_pace=WeatherPace(180, 30), start_minute=650)
        self.addCleanup(w.close)
        w.add_player("p0", "旅人", "zone-b")
        found = []
        for n in range(6):                                       # 650, 655, 660, 665, 670, 675
            hour, model = w.hour("zone-b"), Meeting().model(*self.plain(n))
            self.assertTrue(w.act("p0", "我坐著等到夜晚。", model).committed)
            ahead = {phase.name: long_text(hour.real_minutes(left)) for phase, left in hour.phases_ahead()}
            for request in model.requests:
                state = json.loads(request.split("【引擎狀態】\n", 1)[1].split("\n【", 1)[0])
                told = json.loads(request.split(SEC_WAITING + "\n", 1)[1].split("\n", 1)[0])
                here = json.loads(request.split(SEC_ROUTINE + "\n", 1)[1].split("\n（", 1)[0])
                self.assertEqual((state["天氣"], state.get("天氣說明"), told, [one["看得到"] for one in here]),
                                 (hour.weather(), "一點風也沒有" if hour.weather() == "still" else None, {"現在": hour.phase()[0].name, "還要多久": ahead},
                                  [line.say for _, line in hour.routine_lines()]))
                self.assertIn(hour.phase()[0].name, state["時間"])
                for never in ("黃昏", said["dusk"]):
                    self.assertNotIn(never, request)
            event = w.layer.living.get("zone-b", {}).get("event")
            found.append((hour.phase()[0].id, event and (event["stage"], event["since"]), hour.weather() == "still", SEC_CHIME in model.requests[0]))
            w.advance_clock(5)
        self.assertEqual(found, [("late", None, False, False)] * 3 + [("night", ("s0", 661), True, True)] + [("night", ("s1", 670), False, False)] * 2)

    def test_a_weather_that_was_given_holds_its_whole_day_whatever_the_pace(self):
        """And a page, an event and a request have the same one."""
        self.event(9)
        path = self.zone_dir("zone-a") / "events" / "x.yaml"
        data = json.loads(path.read_text("utf-8"))
        data["stages"][1]["weather"] = "salt_haze"
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.reload()
        w = SharedWorld.create(self.zones, None, memory=False, clock_rate=FAST, weather_pace=WeatherPace(180, 30))
        self.addCleanup(w.close)
        w.add_player("p0", "旅人", "zone-a")
        w.set_weather("zone-a", 1, "still")
        found = []
        for _ in range(DAY // 60):
            found.append(w.hour("zone-a").weather())
            w.advance_clock(60)
        self.assertEqual(set(found), {"still"})
        drawn = World(self.zones["zone-a"], seed=w.seed, start_minute=DAY, weather_pace=WeatherPace(180, 30)).weather()
        self.assertEqual(w.hour("zone-a").weather(), drawn)
        w.start_event("zone-a", "x")
        w.advance_clock(1000)
        model = Meeting().model(*self.plain(0))
        w.act("p0", "我看看天。", model)
        self.assertEqual(w.hour("zone-a").weather(), "salt_haze")
        self.assertTrue(all('"天氣": "salt_haze"' in request for request in model.requests))


if __name__ == "__main__":
    unittest.main()
