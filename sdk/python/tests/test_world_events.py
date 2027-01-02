#!/usr/bin/env python3
"""Events that go on by themselves (`<zone>/events/*.yaml`): stages by the clock, counts by what players did, an end that always comes,
a host who can stop them, and models that are told what can be seen and can change none of it.

    python sdk/python/tests/test_world_events.py
"""

from __future__ import annotations

import json
import random
import re
import shutil
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_living import GEESE, LivingCase, table  # noqa: E402
from test_known_npcs import KEEPER, KEEPER_ID, card  # noqa: E402
from test_shared_world import BELL, KEEPSAKE, LIT, PLAIN, RELIC, GateText, contents, plan, scene, script  # noqa: E402

from theseed.cli.runtime import handle_command  # noqa: E402
from theseed.core.sections import SEC_CHIME, SEC_EVENT, SEC_FLAGS, SEC_LISTED, SEC_QUESTS, SEC_QUIET, SEC_ROUTINE, SEC_TRACES  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.pack import run_audit_report  # noqa: E402
from theseed.pack.events import MAX_EVENT_MINUTES  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.save import SaveGame  # noqa: E402
from theseed.session.prompts import LISTED_RULE  # noqa: E402
from theseed.session.shared import FLAGS_REVALIDATION_REFUSED, EventChanged, SaveError, SharedWorld, SharedWorldError  # noqa: E402
from theseed.world import World  # noqa: E402
from theseed.world import living as living_module  # noqa: E402

DAY = 1440
FLAT, ROUND, CALM, MARK = "沒有風，石階邊的水卻平得像鏡子。", "水面底下有什麼繞著船底轉。", "水又開始拍石階了。", "石階最下面一級多了一道白色的水痕。"
TITLE, CALL, SAFE = "水不動的那幾天", "入夜以後請不要靠近石階。", "石階可以走了。"
STILL = {
    "schema": "the-seed/world-event/v1", "event_id": "still-water", "title": TITLE,
    "counts": {"led_home": {"name": "領回岸上的人", "goal": 2, "flags": ["lantern_lit"]}},
    "stages": [
        {"id": "signs", "minutes": DAY, "signs": [{"at": "石燈港", "say": FLAT}]},
        {"id": "alarm", "minutes": 2 * DAY, "signs": [{"at": "石燈港", "say": ROUND}, {"say": "狗朝著海叫。"}], "announce": CALL,
         "routine": {"geese": {"away": True}, "deep": {"name": "水底的影子", "at": "石燈港", "say": "一道長長的影子停在船底。"}},
         "npcs": {KEEPER_ID: {"at": "石燈港", "doing": "把船一艘艘拖上岸", "knows": ["昨晚船底有東西撞了三下"]}},
         "silences": ["tower"], "weather": "salt_haze", "done_when": {"counts": ["led_home"]}, "done_next": "after"},
        {"id": "faded", "minutes": 60, "signs": [{"say": "東西好像自己走了。"}], "next": "after"},
        {"id": "after", "minutes": DAY, "closing": True, "signs": [{"at": "石燈港", "say": CALM}], "announce": SAFE}],
    "traces": [{"at": "石燈港", "say": MARK}]}


def simple(event_id: str, *minutes: int, **more) -> dict:
    """An event of plain stages `s0`, `s1`, ... of so many minutes."""
    return {"schema": "the-seed/world-event/v1", "event_id": event_id, "title": event_id, **more,
            "stages": [{"id": f"s{i}", "minutes": m, "signs": [{"say": f"{event_id} 的第 {i} 段。"}]} for i, m in enumerate(minutes)]}


class EventCase(LivingCase):
    def event(self, data: dict, zone="zone-a", *, load=True, name=None) -> Path:
        path = self.zone_dir(zone) / "events" / f"{name or data.get('event_id', 'x')}.yaml"
        path.parent.mkdir(exist_ok=True)
        path.write_text(json.dumps(data, ensure_ascii=False, indent=1), "utf-8")            # (JSON is YAML)
        if load:
            self.reload()
        return path

    def setUp(self):
        """Zone A has a routine and a bell, for an event to lay something over."""
        super().setUp()
        self.routine(table({**GEESE, "weather": []}), load=False)
        path = self.zone_dir("zone-a") / "environment.yaml"
        path.write_text(path.read_text("utf-8") + '\nchimes:\n  bells:\n    - {id: "tower", name: "塔鐘", say: "塔鐘響了"}\n', "utf-8")
        self.reload()

    def message(self, w, player="alice", action="我看看碼頭。") -> str:
        """What the writer is told in a turn of that player (the planner is told the same of the world)."""
        self.turns = getattr(self, "turns", 0) + 1
        model = script(PLAIN[0], scene(f"第 {self.turns} 陣風吹過，{'浪雲燈繩石木沙'[self.turns % 7] * 12}。"))
        self.assertTrue(w.act(player, action, model).committed)
        asked = [call["messages"][-1]["content"] for call in model.calls]
        for head in (SEC_EVENT, SEC_TRACES, SEC_ROUTINE, SEC_CHIME):
            self.assertEqual(self.section(asked[0], head), self.section(asked[1], head))
        self.schemas = [json.dumps(call["schema"], ensure_ascii=False) for call in model.calls]
        return asked[1]

    def at(self, w) -> tuple | None:
        """(the zone, the event, the stage) that is on in a shared world."""
        found = [(zid, some["event"]["id"], some["event"]["stage"]) for zid, some in w.layer.living.items() if "event" in some]
        self.assertLessEqual(len(found), 1)
        return found[0] if found else None

    def past(self, w) -> dict:
        return {event_id: (some["ended"], some["how"]) for living in w.layer.living.values() for event_id, some in living.get("past", {}).items()}


class CourseTests(EventCase):
    def test_it_goes_from_stage_to_stage_by_the_clock_alone_and_is_over_with_nobody_there(self):
        self.event(STILL)
        w = self.make_world([], memory=False)
        self.assertNotIn("living", self.ledger("world.json"))
        w.start_event("zone-a", "still-water")
        found = []
        for _ in range(200):
            found.append(self.at(w))
            w.advance_clock(30)
        stages = [one[2] for one in found if one is not None]
        self.assertEqual([stages.count(s) for s in ("signs", "alarm", "faded", "after")], [48, 96, 2, 48])
        self.assertEqual((self.at(w), self.past(w)), (None, {"still-water": (4 * DAY + 60, "over")}))
        self.assertEqual([(e["kind"], e["text"]) for e in w.layer.events], [("event", CALL), ("event", SAFE)])
        again = self.on_disk(memory=False)
        self.assertEqual((again.layer.living, again.layer.events), (w.layer.living, w.layer.events))
        w.advance_clock(100 * DAY)
        self.assertIsNone(self.at(w))                              # it was here: it does not come again

    def test_a_request_has_what_can_be_seen_at_this_stage_and_the_event_lies_over_the_zone(self):
        self.event(STILL)
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-b")], memory=False, start_minute=30)
        plain = self.message(w)
        w.start_event("zone-a", "still-water")
        signs = self.message(w)
        self.assertIn(FLAT, self.section(signs, SEC_EVENT))
        self.assertNotIn("領回岸上的人", signs)                          # what a later stage waits for would say what comes
        self.assertEqual(self.section(signs, SEC_ROUTINE), self.section(plain, SEC_ROUTINE))
        self.assertNotIn(SEC_TRACES, signs)
        w.advance_clock(DAY + 45)                                     # ten to nine of the second day: the bell of eight o'clock is due
        alarm = self.message(w)
        told = json.loads(self.section(alarm, SEC_EVENT).partition("\n（")[0])
        self.assertEqual(told, {"看得到": [{"在哪": "石燈港", "看得到": ROUND}, {"看得到": "狗朝著海叫。"}], "進度": ["領回岸上的人：2 裡的 0"]})
        self.assertEqual([one["誰"] for one in json.loads(self.section(alarm, SEC_ROUTINE).partition("\n（")[0])], ["水底的影子"])
        self.assertIn('"此刻行程": "石燈港：把船一艘艘拖上岸"', alarm)
        self.assertIn("昨晚船底有東西撞了三下", alarm)
        self.assertIn('"天氣": "salt_haze"', alarm)
        self.assertIn('"這一次沒有響": true', self.section(alarm, SEC_CHIME))
        self.assertNotIn("塔鐘響了", alarm)
        for hidden in (TITLE, "still-water", "alarm", "led_home", CALL, FLAT, CALM, MARK, str(2 * DAY), "faded"):
            self.assertNotIn(hidden, alarm)
        self.assertTrue(all("event" not in schema and "進度" not in schema for schema in self.schemas))
        there = self.message(w, "bob")
        self.assertFalse(any(head in there for head in (SEC_EVENT, SEC_ROUTINE, SEC_TRACES)))
        w.advance_clock(3 * DAY + 60)
        later = self.message(w)
        self.assertEqual((self.at(w), SEC_EVENT in later, MARK in self.section(later, SEC_TRACES)), (None, False, True))
        self.assertIn("在港邊補網、看潮水", later)
        self.assertNotIn("昨晚船底", later)

    def test_one_long_move_of_the_clock_comes_to_what_many_short_ones_do(self):
        """Thirty worlds drawn by chance: events that begin by themselves on a day, in a phase, after a flag, that rest, that come again
        and that end sooner; each moved minute by minute, by steps of any size, and at once, with a flag set at the same minute in all."""
        rng = random.Random(24)
        for round_ in range(30):
            for old in self.pack.glob("zones/*/events/*.yaml"):
                old.unlink()
            for zone, flag in (("zone-a", "harbor_bell_rung"), ("zone-b", "tide_bell_tolled")):
                for n in range(rng.randint(0, 2)):
                    starts = {"from_day": rng.randint(1, 3), **({"phases": rng.sample(["morning", "afternoon", "evening", "night"], 2)}
                                                                if rng.random() < .5 else {}),
                              **({"requires_flags": [flag]} if rng.random() < .3 else {})}
                    again = rng.random() < .5
                    data = simple(f"e{n}{zone[-1]}", *(rng.randint(1, 900) for _ in range(rng.randint(1, 4))), starts=starts,
                                  rest_minutes=rng.randint(1440 if again else 0, 1500), repeatable=again)
                    for stage in data["stages"]:
                        stage["announce"] = f"{data['event_id']} {stage['id']}"
                        if not data["repeatable"] and rng.random() < .3:
                            stage["done_when"] = {"flags": [flag]}
                    self.event(data, zone, load=False)
            self.reload()
            found, flag_at = [], rng.randint(1, 3 * DAY)
            for steps in ("minutes", "some", "one"):
                w = self.make_world(memory=False, save=False)
                for zone, flag in (("zone-a", "harbor_bell_rung"), ("zone-b", "tide_bell_tolled")):
                    w.layer.world_flags[zone] = {flag} if (round_ + len(zone) + ord(zone[-1])) % 2 else set()
                for left in (flag_at, 4 * DAY - flag_at):
                    while left:
                        step = 1 if steps == "minutes" else min(left, rng.randint(1, 2000)) if steps == "some" else left
                        w.advance_clock(step)
                        left -= step
                    if w.layer.turn == 0 and "harbor_bell_rung" not in w.layer.world_flags["zone-a"]:
                        self.act(w, BELL)
                found.append((w.layer.living, [(e["text"], e["minute"]) for e in w.layer.events if e["kind"] == "event"]))
            self.assertEqual(found[0], found[1], round_)
            self.assertEqual(found[0], found[2], round_)

    def test_the_clock_moves_by_years_at_once_as_by_days_and_no_further_than_can_be_gone_through(self):
        self.event(simple("again", 1, 700, repeatable=True, rest_minutes=DAY, starts={"from_day": 1}))
        found = []
        for step in (1000 * DAY, 7 * DAY + 13):
            w = self.make_world([], memory=False, save=False)
            for _ in range(0, 1000 * DAY - step + 1, step):
                w.advance_clock(step)
            w.advance_clock(1000 * DAY - w.layer.minute)
            found.append(w.layer.living)
        self.assertEqual(found[0], found[1])
        with self.assertRaisesRegex(SharedWorldError, "moves by at most"):
            w.advance_clock(living_module.MAX_LEAP + 1)
        self.assertEqual((w.layer.minute, w.layer.living), (1000 * DAY, found[0]))
        session = Session(World(self.zones["zone-a"]), None)
        self.assertIn("moves by at most", handle_command(session, f"/wait {living_module.MAX_LEAP + 1}"))
        self.assertEqual(session.world.minute, 0)

    def test_it_begins_by_itself_when_what_it_waits_for_holds(self):
        self.event(simple("dusk", 60, starts={"from_day": 2, "phases": ["evening"], "requires_flags": ["harbor_bell_rung"]}))
        w = self.make_world(memory=False)
        w.advance_clock(3 * DAY)
        self.assertIsNone(self.at(w))
        self.act(w, BELL)
        self.assertIsNone(self.at(w))                                                    # the flag alone moves no clock
        w.advance_clock(659)
        self.assertIsNone(self.at(w))
        w.advance_clock(1)
        self.assertEqual((self.at(w), w.layer.living["zone-a"]["event"]["started"]), (("zone-a", "dusk", "s0"), 3 * DAY + 660))

    def test_one_at_a_time_and_a_rest_between_two(self):
        self.event(simple("first", 100, starts={"from_day": 1}), load=False)
        self.event(simple("second", 100, starts={"from_day": 1}, rest_minutes=500), "zone-b")
        w = self.make_world([], memory=False)
        w.advance_clock(1)                                              # (it began with the first minute of the world)
        self.assertEqual(self.at(w), ("zone-a", "first", "s0"))
        with self.assertRaisesRegex(SharedWorldError, "one at a time"):
            w.start_event("zone-b", "second")
        w.advance_clock(598)
        self.assertEqual((self.at(w), self.past(w)), (None, {"first": (100, "over")}))
        w.advance_clock(1)
        self.assertEqual(self.at(w), ("zone-b", "second", "s0"))


class CountTests(EventCase):
    def test_each_player_who_does_it_counts_once_and_enough_of_them_end_the_stage(self):
        self.event(STILL)
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a"), ("carol", "阿蘭", "zone-a")], memory=False)
        self.act(w, LIT)                                                                 # before it is on: counts for nothing
        w.start_event("zone-a", "still-water")
        w.advance_clock(DAY)
        counts = lambda: w.layer.living["zone-a"]["event"]["counts"]["led_home"]         # noqa: E731
        version = w.layer.version
        self.assertTrue(w.act("bob", "我點燈。", script(*LIT)).committed)
        self.assertEqual((counts(), w.layer.version, self.at(w)[2]), (1, version, "alarm"))      # no other turn is judged by it
        self.assertIn("領回岸上的人：2 裡的 1", self.message(w))
        again = [plan("再點一次", [], ["lantern_lit"]), plan("再點一次", [], ["lantern_lit"]), scene("燈還亮著。")]
        self.assertTrue(w.act("bob", "我再點一次。", script(*again)).committed)
        self.assertEqual(counts(), 1)
        version = w.layer.version
        self.assertTrue(w.act("carol", "我點燈。", script(*LIT)).committed)
        self.assertEqual((self.at(w)[2], w.layer.version), ("after", version + 1))
        self.assertEqual(self.on_disk(memory=False).layer.living, w.layer.living)
        self.assertEqual([e["text"] for e in w.layer.events if e["kind"] == "event"], [CALL, SAFE])

    def test_more_than_enough_is_enough(self):
        """Before the stage that waits for it a count goes no further than its goal, the save opens, and that stage is over as it begins."""
        self.event(STILL)
        w = self.make_world([(name, name * 2, "zone-a") for name in ("alice", "bob", "carol")], memory=False)
        w.start_event("zone-a", "still-water")
        for name in ("alice", "bob", "carol"):
            self.assertTrue(w.act(name, "我點燈。", script(*LIT)).committed)
        again = self.on_disk(memory=False)
        self.assertEqual((self.at(again)[2], again.layer.living["zone-a"]["event"]["counts"]), ("signs", {"led_home": 2}))
        again.advance_clock(DAY)
        self.assertEqual((self.at(again)[2], again.layer.living["zone-a"]["event"]["since"]), ("after", DAY))

    def test_a_turn_that_is_not_committed_counts_for_nothing(self):
        self.event(STILL)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "still-water")
        before = (self.save_dir / "world.json").read_bytes()
        with mock.patch.object(w.save, "write_world", side_effect=OSError("full")):
            self.assertFalse(w.act("alice", "我點燈。", script(*LIT)).committed)
        self.assertEqual(w.layer.living["zone-a"]["event"]["counts"], {"led_home": 0})
        self.assertFalse(w.act("alice", "我點燈。", script(*LIT), commit_check=lambda mark: "no").committed)
        self.assertEqual((self.save_dir / "world.json").read_bytes(), before)

    def test_a_world_flag_and_a_shared_one_of_another_zone_end_a_stage(self):
        data = simple("tide", 500, 500, 500)
        data["stages"][0]["done_when"] = {"flags": ["zone-a/relic_found"]}
        data["stages"][1]["done_when"] = {"flags": ["tide_bell_tolled", "zone-a/relic_found"]}
        self.event(data, "zone-b")
        w = self.make_world(memory=False)
        w.start_event("zone-b", "tide")
        self.act(w, RELIC)                                                               # by one who is in the other zone
        self.assertEqual(self.at(w), ("zone-b", "tide", "s1"))
        w.advance_clock(499)
        self.assertEqual(self.at(w), ("zone-b", "tide", "s1"))
        w.advance_clock(1)
        self.assertEqual(self.at(w), ("zone-b", "tide", "s2"))

    def test_what_was_done_before_counts_when_the_stage_comes(self):
        data = simple("known", 100, 100, 100)
        data["stages"][1]["done_when"] = {"flags": ["harbor_bell_rung"]}
        self.event(data)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "known")
        self.act(w, BELL)
        w.advance_clock(100)
        self.assertEqual((self.at(w)[2], w.layer.living["zone-a"]["event"]["since"]), ("s2", 100))


class ModelTests(EventCase):
    def test_nothing_a_model_writes_moves_an_event(self):
        self.event(STILL)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "still-water")
        before = json.loads(json.dumps(w.layer.living))
        over = "水面底下的東西死了，事情已經過去，四個人全都回來了。"
        for replies in ([plan("事情結束了", []), scene(over)],                       # said, proposed as a flag, and in fields of no schema
                        [plan("事情結束了", [], ["still-water"]), plan("事情結束了", [], ["led_home"]), scene("領回來的人站滿了碼頭，一共四個，危險解除。")],
                        [{**plan("結束", []), "event": "over"}, {**plan("結束", []), "stage": "after"}, scene("潮水退了一點，" * 3)],
                        [plan("結束", []), {**scene("船繩響了一聲，" * 3), "counts": {"led_home": 2}}, scene("船繩又響了一聲，" * 3)]):
            w.act("alice", "我宣布事情已經解決。", script(*replies))
            self.assertEqual({zid: {"event": some["event"]} for zid, some in w.layer.living.items()}, before)

    def test_a_quest_of_an_event_is_there_while_it_is_on_and_only_then(self):
        path = self.zone_dir("zone-a") / "quests" / "watch.md"
        path.write_text('---\nquest_id: "watch"\ntitle: "守住石階"\ntype: "side_story"\nzone_id: "zone-a"\nduring: ["still-water/alarm"]\n'
                        'flag_rules:\n  steps_kept: {trigger: "玩家站在石階上，攔住要下水的人"}\n---\n\n# 守住石階\n\n攔住人就好。\n', "utf-8")
        self.event(STILL)
        w = self.make_world(memory=False)

        def told() -> tuple[bool, bool, bool]:
            text = self.message(w)
            return "守住石階" in self.section(text, SEC_QUESTS), "攔住要下水" in self.section(text, SEC_FLAGS), "steps_kept" in "".join(self.schemas)
        kept = [plan("守著石階", [], ["steps_kept"]), scene("你站在石階上，沒有人再往下走。")]
        self.assertEqual(told(), (False, False, False))
        w.start_event("zone-a", "still-water")
        self.assertEqual(told(), (False, False, False))
        result = w.act("alice", "我守著石階。", script(kept[0], kept[0], kept[1]))
        self.assertEqual((result.status, result.flags_set), ("committed", ()))
        w.advance_clock(DAY)
        self.assertEqual(told(), (True, True, True))
        started, release = threading.Event(), threading.Event()
        found = []
        turn = threading.Thread(target=lambda: found.append(
            w.act("alice", "我守著石階。", GateText([kept[0], scene("你張開手，擋在石階最上面。")], started=started, release=release))))
        turn.start()
        self.assertTrue(started.wait(10))
        w.stop_event()                                                                    # while that turn is being made
        release.set()
        turn.join(10)
        self.assertEqual(found[0].status, "discarded")
        self.assertTrue(any(FLAGS_REVALIDATION_REFUSED in note for note in found[0].notes), found[0].notes)
        self.assertEqual(told(), (False, False, False))


class HostTests(EventCase):
    def test_one_word_stops_it_at_any_stage(self):
        self.event(STILL)
        for minutes, stage, then in ((0, "signs", "after"), (DAY, "alarm", "after"), (3 * DAY, "faded", "after"), (3 * DAY + 60, "after", None)):
            with self.subTest(stage):
                w = self.make_world([], memory=False, save=False)
                w.start_event("zone-a", "still-water")
                w.advance_clock(minutes)
                self.assertEqual(self.at(w)[2], stage)
                w.stop_event()
                self.assertEqual(self.at(w), ("zone-a", "still-water", then) if then else None)
                if then:
                    self.assertTrue(w.layer.living["zone-a"]["event"]["stopped"])
                    w.stop_event()
                self.assertEqual((self.at(w), self.past(w)), (None, {"still-water": (minutes, "stopped")}))
                with self.assertRaisesRegex(SharedWorldError, "no event is on"):
                    w.stop_event()
        self.event(simple("bare", 100, 100))
        w = self.make_world([], memory=False, save=False)
        w.start_event("zone-a", "bare")
        w.stop_event()                                                                    # no stage that closes: over at once
        self.assertIsNone(self.at(w))

    def test_one_that_was_stopped_leaves_no_trace_and_ends_by_itself_once_it_closes(self):
        self.event(STILL)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "still-water")
        w.stop_event()
        self.assertIn(CALM, self.message(w))
        self.assertTrue(self.on_disk(memory=False).layer.living["zone-a"]["event"]["stopped"])
        w.advance_clock(DAY)
        self.assertEqual((self.at(w), self.past(w)), (None, {"still-water": (DAY, "stopped")}))
        after = self.message(w)
        self.assertFalse(SEC_EVENT in after or SEC_TRACES in after)

    def test_what_a_host_may_not(self):
        self.event(STILL)
        w = self.make_world(memory=False)
        for args, said in ((("zone-b", "still-water"), "no such event"), (("zone-a", "nothing"), "no such event")):
            with self.assertRaisesRegex(SharedWorldError, said):
                w.start_event(*args)
        w.start_event("zone-a", "still-water")
        w.stop_event(), w.stop_event()
        with self.assertRaisesRegex(SharedWorldError, "was here already"):
            w.start_event("zone-a", "still-water")
        self.event(simple("again", 10, repeatable=True), load=False)
        self.reload()
        w = self.make_world([], memory=False, save=False)
        for _ in range(2):
            w.start_event("zone-a", "again")
            w.advance_clock(10)
        self.assertEqual(self.past(w), {"again": (20, "over")})

    def test_a_write_that_fails_leaves_the_event_as_it_was(self):
        self.event(STILL)
        w = self.make_world([], memory=False)
        with mock.patch.object(w.save, "write_world", side_effect=OSError("full")), self.assertRaises(OSError):
            w.start_event("zone-a", "still-water")
        self.assertEqual((w.layer.living, w.layer.version, w.layer.events), ({}, 0, []))
        w.start_event("zone-a", "still-water")
        before = json.loads(json.dumps(w.layer.living))
        for change in (w.stop_event, lambda: w.advance_clock(DAY)):
            with mock.patch.object(w.save, "write_world", side_effect=OSError("full")), self.assertRaises(OSError):
                change()
            self.assertEqual((w.layer.living, w.layer.minute, w.layer.events), (before, 0, []))
        self.assertEqual(self.on_disk(memory=False).layer.living, before)


class OnePlayerTests(EventCase):
    def test_a_game_of_one_has_it_too_and_its_save_goes_on_from_there(self):
        self.event(STILL)
        session = Session(World(self.zones["zone-a"], start_minute=DAY - 5), None)
        with SaveRoot.open(self.base / "one", create=True) as root:
            game = SaveGame(root)
            game.start(session)
            self.assertIn("still-water", handle_command(session, "/event"))
            self.assertIn("still-water（signs）", handle_command(session, "/event start still-water"))
            self.assertIn("one at a time", handle_command(session, "/event start still-water"))
            self.assertIn(CALL, handle_command(session, f"/wait {DAY}"))
            session.llm = script(*LIT)
            self.assertTrue(session.act("我點亮燈籠。").committed)
            self.assertEqual((session.world.event["stage"], session.world.event["counts"]), ("alarm", {"led_home": 1}))
            game.write(session, self.lock)
        with SaveRoot.open(self.base / "one") as root:
            again = Session(World(self.zones["zone-a"]), None)
            SaveGame(root).resume(again, self.lock)
            self.assertEqual((again.world.event, again.world.snapshot()), (session.world.event, session.world.snapshot()))
            self.assertIn(ROUND, again.preview("我看看四周。")["writer"]["messages"][-1]["content"])
            self.assertIn(SAFE, handle_command(again, "/event stop"))
            self.assertIn("現在沒有事件", handle_command(again, "/event stop"))
            again.llm = script(PLAIN[0], scene("浪輕輕拍著石階。"))
            result = again.act("我走走。")
            self.assertEqual((result.committed, any("公告" in note for note in result.notes)), (True, False))
        w = SharedWorld.import_save(self.zones, self.base / "one", self.save_dir, player_id="alice", name="阿石", memory=False)
        self.addCleanup(w.close)
        self.assertEqual(w.layer.living, {})
        self.assertIsNone(handle_command(Session(World(self.zones["zone-b"]), None), "/event"))        # a zone without: an action like any other

    def test_the_turn_that_begins_a_stage_says_what_it_announces(self):
        self.event(STILL)
        session = Session(World(self.zones["zone-a"]), script(PLAIN[0], scene("風停了。")))
        session.start_event("still-water")
        session.advance(DAY - 5)
        self.assertIn(f"（公告：{CALL}）", session.act("我看看四周。").notes)


class SaveTests(EventCase):
    def on(self) -> SharedWorld:
        self.event(STILL)
        w = self.make_world([], memory=False)
        w.start_event("zone-a", "still-water")
        w.advance_clock(DAY)
        w.close()
        return w

    def test_a_pack_that_has_the_event_or_its_stage_no_more(self):
        self.on()
        before = self.lock
        gone = {**STILL, "stages": [{**s, "id": "other"} if s["id"] == "alarm" else s for s in STILL["stages"]]}
        for data, past in ((None, {"still-water": (DAY, "stopped")}), (gone, {"still-water": (DAY, "stopped")})):
            with self.subTest(past=past):
                path = self.zone_dir("zone-a") / "events" / "still-water.yaml"
                path.unlink(missing_ok=True)
                if data is not None:
                    self.event(data)
                self.reload()
                w = self.on_disk_as(self.lock)
                self.assertEqual((self.at(w), self.past(w)), (None, past))
                self.assertTrue(any("'still-water', or the stage it was at" in note for note in w.notes), w.notes)
        self.assertNotEqual(self.lock, before)
        more = {**STILL, "counts": {"led_home": {**STILL["counts"]["led_home"], "goal": 5}, "seen": {"name": "看見的人", "goal": 1, "flags": ["relic_shown"]}},
                "stages": [{**s, "done_when": {"counts": ["led_home", "seen"]}} if s["id"] == "alarm" else s for s in STILL["stages"]]}
        self.event(more)
        w = self.on_disk_as(self.lock)
        self.assertEqual((self.at(w)[2], w.layer.living["zone-a"]["event"]["counts"]), ("alarm", {"led_home": 0, "seen": 0}))

    def on_disk_as(self, lock) -> SharedWorld:
        return self.on_disk(memory=False, pack_lock=lock, accept_pack_change=True)

    def test_a_save_that_says_what_cannot_be_is_refused(self):
        self.event(simple("other", 10), "zone-b", load=False)
        self.on()
        path = self.save_dir / "world.json"
        data = json.loads(path.read_text("utf-8"))
        good = data["living"]["zone-a"]["event"]
        other = {"id": "other", "stage": "s0", "since": 0, "started": 0, "counts": {}, "through": ["s0"], "run": 1}
        for living in ({"zone-a": {"event": {**good, "stage": "nowhere"}}}, {"zone-a": {"event": {**good, "id": "nothing"}}},
                       {"zone-a": {"event": {**good, "since": DAY + 1}}}, {"zone-a": {"event": {**good, "started": DAY + 1}}},
                       {"zone-a": {"event": {**good, "counts": {}}}}, {"zone-a": {"event": {**good, "counts": {"led_home": 3}}}},
                       {"zone-a": {"event": {**good, "stopped": False}}}, {"zone-a": {"event": None}}, {"zone-a": {"past": {}}},
                       {"zone-a": {"past": {"still-water": {"ended": 1, "how": "won", "through": ["signs"], "runs": 1}}}},
                       {"zone-a": {"past": {"x": {"ended": DAY + 1, "how": "over", "through": ["signs"], "runs": 1}}}},
                       {"zone-a": {"past": {"still-water": {"ended": 1, "how": "over"}}}}, {"zone-a": {"event": {**good, "through": ["signs"]}}},
                       {"zone-a": {"hushed": []}}, {"zone-a": {"hushed": [{"since": 5, "until": 5, "bells": ["tower"]}]}},
                       {"zone-a": {"event": {**good, "late": 1}}},
                       {"zone-a": {"event": good}, "zone-b": {"event": other}}):
            with self.subTest(living):
                path.write_text(json.dumps({**data, "living": living}, ensure_ascii=False), "utf-8")
                with self.assertRaises(SaveError):
                    SharedWorld.open(self.zones, self.save_dir, memory=False)
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        SharedWorld.open(self.zones, self.save_dir, memory=False).close()


GRAZE, LEFT = "水獺伏在石階邊喝水。", "石階邊只剩一串濕腳印。"


class OutingTests(EventCase):
    """Within one stage some animals go a while after a bell and are back later, by the clock and by nothing that is kept."""

    def outing(self, *, chimes: str = "", minutes=(300, 100), group="otters", **more) -> None:
        env = self.zone_dir("zone-a") / "environment.yaml"
        text = env.read_text("utf-8")
        env.write_text(text.replace("chimes:\n", f"chimes:\n{chimes}", 1), "utf-8")
        data = simple("x", *minutes)
        self.leaves = {"bell": "tower", "leaves_after": 5, "away_for": 20, **more}
        data["stages"][0]["routine"] = {group: {**({"name": "水獺"} if group == "otters" else {}), "at": "石燈港", "say": GRAZE, "after_bell": self.leaves}}
        self.event(data)

    def seen(self, world) -> str:
        return next((line.say for group, line in world.routine_lines() if group.id in ("otters", "geese") and line.say in (GRAZE, LEFT)), "")

    def test_they_go_after_each_ring_and_are_back_before_the_next(self):
        self.outing(at="舊燈塔工具間", say=LEFT)
        for begun in (0, 7, 60):                                      # a ring before the stage began moves nobody
            world = World(self.zones["zone-a"], start_minute=begun)
            world.start_event("x")
            for minute in range(begun, begun + 300):
                world.minute = minute
                ring = minute // 60 * 60
                away = 5 <= minute - ring < 25 and ring > begun
                self.assertEqual((minute, self.seen(world)), (minute, LEFT if away else GRAZE))
            self.assertNotIn("otters", json.dumps(world.living_state()))
        world.advance(400)
        self.assertEqual(self.seen(world), "")                         # it went with its stage

    def test_a_ring_that_does_not_come_moves_nobody(self):
        self.outing(chimes='  every_min: 30\n  phases: ["morning"]\n', say=LEFT, leaves_after=10, away_for=20, minutes=(DAY, 10))
        world = World(self.zones["zone-a"])
        world.start_event("x")
        gone = []
        for minute in range(DAY):
            world.minute = minute
            if self.seen(world) == LEFT:
                gone.append(minute)
        morning = next(p.minutes for p in world.phases if p.id == "morning")
        self.assertEqual(gone, [m for m in range(1, morning + 30) if m % 30 >= 10 and m // 30 * 30 < morning and m >= 30])

    def test_a_day_that_is_no_whole_number_of_rings_and_a_ring_of_the_day_before(self):
        """The bells begin anew with each day: with rings 1,400 minutes apart the last interval of a day is of 40."""
        self.outing(chimes="  every_min: 1400\n", say=LEFT, leaves_after=30, away_for=20, minutes=(3 * DAY, 10))
        world = World(self.zones["zone-a"])
        world.start_event("x")
        gone = []
        for minute in range(3 * DAY):
            world.minute = minute
            if self.seen(world) == LEFT:
                gone.append(minute)
        self.assertEqual(gone, [ring + n for ring in (1400, DAY, DAY + 1400, 2 * DAY, 2 * DAY + 1400) for n in range(30, 50) if ring + n < 3 * DAY])

    def test_both_requests_have_the_one_line_that_holds_and_nothing_of_the_going(self):
        for more, meanwhile in (({"say": LEFT}, LEFT), ({}, "")):
            for group in ("otters", "geese"):
                with self.subTest(more=more, group=group):
                    self.setUp()
                    self.outing(group=group, **more)
                    w = self.make_world([("alice", "阿石", "zone-a")], memory=False, save=False, start_minute=1)
                    w.start_event("zone-a", "x")
                    for minutes, line in ((0, GRAZE), (69, meanwhile), (20, GRAZE)):               # 0:01, 1:10, 1:30 (and the turns between)
                        w.advance_clock(minutes)
                        told = self.message(w)
                        for one in (GRAZE, LEFT):
                            self.assertEqual((line, one, one in told), (line, one, one == line))
                        for never in ("after_bell", "leaves_after", "away_for", "otters", "geese"):
                            self.assertNotIn(never, told)
                        if group == "geese":
                            self.assertNotIn("灰雁散在", told)

    def test_a_line_of_an_outing_is_judged_like_every_other_and_what_is_wrong_says_where(self):
        card(self.zone_dir("zone-a"), "npc-monk", "白鷺僧", requires=["relic_found"])
        self.outing(say="白鷺僧跟在後面走了。")
        self.assertTrue(any("stages.s0 speaks of '白鷺僧'" in n for n in self.zones["zone-a"].warnings), self.zones["zone-a"].warnings)
        w = self.make_world([("alice", "阿石", "zone-a")], memory=False, save=False)
        w.start_event("zone-a", "x")
        w.advance_clock(70)
        self.assertNotIn("白鷺僧", self.message(w))
        good = {"bell": "tower", "leaves_after": 5, "away_for": 20}
        for outing, said in (({**good, "bell": "horn"}, "'horn' is not a bell"), ({**good, "leaves_after": 41}, "together no more than the 60"),
                             ({**good, "away_for": 0}, "whole minutes"), ({**good, "leaves_after": True}, "whole minutes"), ({**good, "leaves_after": -1}, "whole minutes"),
                             ({"bell": "tower"}, "after_bell: must be {bell"), ({**good, "at": "石燈港"}, "after_bell: must be {bell"), ([], "after_bell: must be {bell"),
                             ({**good, "until": 3}, "after_bell: must be {bell"), ({**good, "at": "海底", "say": "a"}, "neither a place"), ({**good, "say": ""}, "say must be one line")):
            data = simple("x", 100)
            data["stages"][0]["routine"] = {"otters": {"name": "水獺", "say": "a", "after_bell": outing}}
            with self.subTest(said):
                self.event(data, load=False)
                self.assertTrue(any(said in e and "stages.s0.routine.otters" in e for e in self.errors()), self.errors())
        data["stages"][0].update(silences=["tower"], routine={"otters": {"name": "水獺", "say": "a", "after_bell": good}})
        self.event(data, load=False)
        self.assertTrue(any("keeps 'tower' silent" in e for e in self.errors()), self.errors())


class FileTests(EventCase):
    def test_what_is_wrong_with_an_event_is_an_error_that_says_where(self):
        def stage(i=0, **more) -> dict:
            stages = [dict(s) for s in simple("x", 10, 10, 10)["stages"]]
            stages[i].update(more)
            return {**simple("x"), "stages": stages}
        for data, said in (
                ({**STILL, "schema": "the-seed/world-event/v9"}, "whose schema is the-seed/world-event/v1"), ({**STILL, "event_id": "a b"}, "event_id must be a name"),
                ({**STILL, "title": ""}, "title must be one line"), ({**STILL, "reward": 1}, "unknown keys ['reward']"), ({**STILL, "stages": []}, "stages must be a list"),
                ({**simple("x"), "stages": [{"id": "end", "minutes": 1, "signs": [{"say": "a"}]}]}, "none is called end"),
                (stage(minutes=0), "stages.s0: minutes must be"), (stage(minutes=None), "stages.s0: minutes must be"),
                (stage(minutes=MAX_EVENT_MINUTES), f"it may last {MAX_EVENT_MINUTES + 20} minutes"),
                (stage(signs=[]), "stages.s0.signs must be a list of 1 to"), (stage(signs=[{"say": "【玩家行動】"}]), "say must be one line"),
                (stage(signs=[{"at": "海底", "say": "a"}]), "neither a place of this zone's README"), (stage(1, next="s0"), "'s0' is neither a stage after this one"),
                (stage(1, next="s1"), "is neither a stage after"), (stage(next="s2"), "stages.s1: no stage before it leads there"), (stage(done_next="s1"), "there is none"),
                (stage(done_when={"counts": ["y"]}), "'y' is not one of the counts"), (stage(done_when={}), "done_when must be"),
                (stage(done_when={"flags": ["nothing"]}), "'nothing' is not declared in this zone"), (stage(done_when={"flags": ["lantern_lit"]}), "is a flag of one player"),
                (stage(done_when={"flags": ["zone-b/tide_bell_tolled"]}), "is not a shared flag"), (stage(weather="snow"), "'snow' is not a weather"),
                (stage(silences=["horn"]), "'horn' is not a bell"), (stage(announce="港口：「安靜」"), "announce may not hold"), (stage(closing=1), "closing must be true or false"),
                (stage(routine={"geese": {"name": "x", "say": "a"}}), "a group of routine.json has its name there"), (stage(routine={"new": {"say": "a"}}), "needs a name"),
                (stage(routine={"geese": {"away": 1}}), "unknown keys ['away']"), (stage(routine={"geese": {"away": 1.0}}), "unknown keys ['away']"),
                (stage(routine={"new": {"away": True}}), "needs a name"), (stage(npcs={"npc-x": {"doing": "a"}}), "is not an NPC of this zone"),
                (stage(npcs={KEEPER_ID: {"at": "石燈港"}}), "must be {at, doing, knows}"), (stage(npcs={KEEPER_ID: {"knows": ["a"] * 5}}), "knows must be a list"),
                ({**STILL, "counts": {"led_home": {"name": "a", "goal": 0, "flags": ["lantern_lit"]}}}, "goal must be a whole number"),
                ({**STILL, "counts": {"led_home": {"name": "a", "goal": 1, "flags": ["nothing"]}}}, "flag 'nothing' is not declared"),
                ({**simple("x", 1), "counts": STILL["counts"]}, "no stage waits for it"),
                ({**STILL, "traces": [{"say": "a"}] * 4}, "traces must be a list of 0 to 3"), ({**STILL, "repeatable": True}, "a flag holds for good"),
                (simple("x", 1, repeatable=True, rest_minutes=0), "rests for 1440 minutes or more"), (simple("x", 1, starts={}), "starts must say when"),
                (simple("x", 1, starts={"from_day": 0}), "from_day must be a day"), (simple("x", 1, starts={"phases": ["noon"]}), "'noon' is not a phase"),
                (simple("x", 1, starts={"requires_flags": ["lantern_lit"]}), "is a flag of one player")):
            with self.subTest(said=said):
                self.event(data, load=False, name="x")
                self.assertTrue(any(said in e and "events/x.yaml" in e for e in self.errors()), self.errors())
        self.event(STILL, load=False, name="x"), self.event(STILL, load=False, name="y")
        self.assertTrue(any("is used by x.yaml too" in e for e in self.errors()), self.errors())
        (self.zone_dir("zone-a") / "events" / "y.yaml").unlink()
        quest = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = quest.read_text("utf-8")
        for during, said in (("still-water", "during: invalid value"), ('["nothing"]', "'nothing' is not an event"), ('["still-water/x"]', "'x' is not a stage of event")):
            quest.write_text(text.replace("repeatable: false\n", f"repeatable: false\nduring: {during}\n"), "utf-8")
            self.assertTrue(any(said in e for e in self.errors()), self.errors())

    def test_a_player_flag_of_another_zone_moves_no_event(self):
        data = simple("tide", 500, 500)
        data["stages"][0]["done_when"] = {"flags": ["zone-a/keepsake_received"]}
        self.event(data, "zone-b", load=False)
        self.assertEqual(self.errors("zone-b"), [])
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual(report.code, 1)
        self.assertIn("'zone-a/keepsake_received' is a flag of one player", report.text)

    def test_files_that_are_somebody_elses_are_not_read_and_a_text_that_names_who_is_not_there_is_warned_of(self):
        plain = Session(World(self.zones["zone-a"]), None).preview("我看看四周。")
        folder = self.zone_dir("zone-a") / "events"
        folder.mkdir()
        (folder / "notes.md").write_text("# 筆記\n", "utf-8"), (folder / "old.yaml").write_text("a: [", "utf-8")
        self.reload()
        self.assertEqual(Session(World(self.zones["zone-a"]), None).preview("我看看四周。"), plain)
        self.assertEqual([n for n in self.zones["zone-a"].warnings if "events/" in n], ['events/: \'old.yaml\': not read, for it does not say schema: "the-seed/world-event/v1" at its beginning'])
        card(self.zone_dir("zone-a"), "npc-gate", "守門人", requires=["lantern_lit"])
        data = simple("x", 10)
        data["stages"][0].update(signs=[{"say": "守門人站在路口。"}], npcs={"npc-gate": {"doing": "守門人關上門"}})
        self.event(data)
        self.assertEqual([n for n in self.zones["zone-a"].warnings if "events/x.yaml" in n and "守門人" in n][0].partition(" (")[0], "events/x.yaml: stages.s0 speaks of '守門人'")
        self.assertEqual(len([n for n in self.zones["zone-a"].warnings if "events/x.yaml" in n]), 1)


class HeldTests(EventCase):
    """What an event may not do whatever the order of things: go on once it was stopped, count one player twice, be somewhere else for
    who comes back, name whom not everybody knows, or be changed by who looks at it."""

    def test_a_stopped_event_comes_to_nothing_but_what_closes_it(self):
        data = simple("x", 10, 10, 10, 10)
        data["stages"][1]["closing"] = data["stages"][2]["closing"] = True
        data["stages"][3].update(weather="salt_haze", announce=CALL)
        self.event(data)
        w = self.make_world([], memory=False)
        w.start_event("zone-a", "x")
        w.advance_clock(5)
        w.stop_event()
        found = []
        for world in (w, self.on_disk(memory=False)):
            stages = []
            for _ in range(40):
                stages.append(self.at(world) and self.at(world)[2])
                world.advance_clock(1)
            found.append(stages)
            self.assertEqual((self.past(world), [e for e in world.layer.events if e["kind"] == "event"]), ({"x": (25, "stopped")}, []))
        self.assertEqual(found, [["s1"] * 10 + ["s2"] * 10 + [None] * 20] * 2)

    def test_one_player_counts_for_one_however_many_of_the_flags_they_set(self):
        data = {**STILL, "counts": {"led_home": {"name": "領回岸上的人", "goal": 2, "flags": ["lantern_lit", "keepsake_received"]}}}
        self.event(data)
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        w.start_event("zone-a", "still-water")
        w.advance_clock(DAY)
        counts = lambda world: world.layer.living["zone-a"]["event"]["counts"]["led_home"]         # noqa: E731
        self.act(w, LIT)
        self.assertEqual(self.ledger("players/alice.json")["living"]["counted"],
                         {"zone": "zone-a", "event": "still-water", "started": 0, "counts": ["led_home"]})
        again = self.on_disk(memory=False)
        for world in (w, again):
            self.act(world, KEEPSAKE)
            self.assertEqual((counts(world), self.at(world)[2]), (1, "alarm"))
            self.assertTrue(world.act("bob", "我收下貝殼。", script(*KEEPSAKE)).committed)
            self.assertEqual(self.at(world)[2], "after")
        w.stop_event()
        self.message(w)
        self.assertNotIn("counted", self.ledger("players/alice.json")["living"])                    # nothing of an event that is over
        session = Session(World(self.zones["zone-a"]), None)
        session.start_event("still-water")
        for replies in (LIT, KEEPSAKE):
            session.llm = script(*replies)
            self.assertTrue(session.act("我做一件事。").committed)
        self.assertEqual(session.world.event["counts"], {"led_home": 1})

    def test_who_comes_back_to_a_zone_finds_a_stage_that_was_done_over_at_once(self):
        data = simple("tide", 10, 10)
        data["stages"][0]["done_when"] = {"flags": ["zone-a/relic_found"]}
        self.event(data, "zone-b")
        found = []
        for steps in ([100], [1] * 100):
            world = World(self.zones["zone-b"], start_minute=50)
            world.start_event("tide")
            world.shared_flags.add("zone-a/relic_found")                                             # set while the player was elsewhere
            for step in steps:
                world.advance(step)
            found.append((world.event, world.past))
        self.assertEqual(found, [(None, {"tide": {"ended": 60, "how": "over", "through": ["s0", "s1"], "runs": 1}})] * 2)

    def test_a_flag_set_in_the_last_minute_that_allows_it_begins_the_event_then(self):
        self.event(simple("dawn", 60, starts={"phases": ["morning"], "requires_flags": ["harbor_bell_rung"]}))
        w = self.make_world(memory=False, start_minute=359)
        version = w.layer.version
        self.act(w, BELL)
        self.assertEqual((self.at(w), w.layer.living["zone-a"]["event"]["since"], w.layer.version), (("zone-a", "dawn", "s0"), 359, version + 1))
        self.assertEqual(self.on_disk(memory=False).layer.living, w.layer.living)
        session = Session(World(self.zones["zone-a"], start_minute=359), script(*BELL))
        self.assertTrue(session.act("我敲鐘。").committed)
        self.assertEqual((session.world.event["id"], session.world.event["since"]), ("dawn", 359))

    def test_whether_a_bell_rang_is_a_matter_of_that_minute_and_not_of_when_somebody_asks(self):
        for silent, minutes, at, rang in ((0, (30, 40, 60), 72, False), (1, (65, 60, 60), 72, True), (1, (60, 60, 60), 72, False),
                                          (0, (60, 60, 60), 72, True), (1, (50, 10, 60), 61, True), (1, (50, 11, 60), 72, False)):
            with self.subTest(silent=silent, minutes=minutes, at=at):
                data = simple("x", *minutes)
                data["stages"][silent]["silences"] = ["tower"]
                if silent == 0:                                                                       # silent from 30 to 70
                    data["stages"][0]["minutes"], start = minutes[0] + 40 if minutes[0] == 30 else 60, 30 if minutes[0] == 30 else 0
                else:
                    start = 0
                self.event(data)
                w = self.make_world(memory=False, save=False, start_minute=start)
                w.start_event("zone-a", "x")
                w.advance_clock(at - start)
                told = self.section(self.message(w), SEC_CHIME)
                self.assertEqual(("塔鐘響了" in told, '"這一次沒有響": true' in told), (rang, not rang))

    def test_a_stop_after_the_hour_takes_nothing_back_for_who_hears_later(self):
        data = simple("x", 500, 500)
        data["stages"][0]["silences"] = ["tower"]
        self.event(data)
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, start_minute=30)
        w.start_event("zone-a", "x")
        w.advance_clock(30)
        self.assertIn('"這一次沒有響": true', self.section(self.message(w, "alice"), SEC_CHIME))
        w.stop_event()                                                                                # in the same minute, after the bell was due
        for world in (self.on_disk(memory=False), w):
            self.assertIn('"這一次沒有響": true', self.section(self.message(world, "bob"), SEC_CHIME))
        w.advance_clock(60)
        self.assertIn("塔鐘響了", self.section(self.message(w, "bob"), SEC_CHIME))
        w.advance_clock(2 * DAY)
        w.set_weather("zone-a", 5, "salt_haze")
        self.assertNotIn("hushed", w.layer.living["zone-a"])                                          # and it is not kept for ever

    def test_nobody_reads_a_name_in_an_announcement_before_they_may_know_it(self):
        card(self.zone_dir("zone-b"), "npc-monk", "白鷺僧", requires=["tide_message_delivered"])
        data = simple("x", 10, 10)
        data["stages"][0]["announce"], data["stages"][1]["announce"] = "白鷺僧請大家留在屋裡。", CALL
        self.event(data)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "x")
        w.advance_clock(10)
        self.assertEqual([e["text"] for e in w.visible_events("bob")], ["石燈港發生了變化", CALL])
        self.assertNotIn("白鷺僧", (self.save_dir / "world.json").read_text("utf-8"))
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual(report.code, 1)
        self.assertIn("stages.s0.announce speaks of '白鷺僧' (zones/zone-b/npcs/npc-monk.md), who does not appear to everybody", report.text)
        self.assertNotIn("s1.announce", report.text)
        card(self.zone_dir("zone-a"), "npc-gate", "守門人", requires=["lantern_lit"])                    # in a game of one, by that player's flags
        self.event({**data, "stages": [{**data["stages"][0], "announce": "守門人請大家留在屋裡。"}]})
        world = World(self.zones["zone-a"])
        self.assertEqual(Session(world, None).start_event("x"), ["（公告：石燈港發生了變化）"])
        world = World(self.zones["zone-a"])
        world.flags.add("lantern_lit")
        self.assertEqual(Session(world, None).start_event("x"), ["（公告：守門人請大家留在屋裡。）"])

    def test_who_changes_what_a_turn_gave_them_changes_nothing_of_the_world(self):
        self.event(STILL)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "still-water")
        before = json.loads(json.dumps(w.layer.living))
        result = w.act("alice", "我看看四周。", script(*PLAIN))
        result.world_snapshot["living"]["event"]["counts"].clear()
        result.world_snapshot["living"]["event"]["stage"] = "after"
        self.assertEqual(w.layer.living, before)
        given = {"event": json.loads(json.dumps(before["zone-a"]["event"]))}
        world = World(self.zones["zone-a"])
        world.restore({**world.snapshot(), "living": given})
        given["event"]["counts"].clear(), world.snapshot()["living"]["event"].clear()
        self.assertEqual(world.living_state(), {"event": before["zone-a"]["event"]})
        w.advance_clock(DAY)

    def test_each_announcement_is_of_the_minute_its_stage_began(self):
        data = simple("x", 10, 10, starts={"from_day": 1, "phases": ["afternoon"]})
        data["stages"][0]["announce"], data["stages"][1]["announce"] = CALL, SAFE
        self.event(data)
        w = self.make_world([], memory=False)
        w.advance_clock(700)
        self.assertEqual([(e["minute"], e["text"]) for e in w.layer.events], [(360, CALL), (370, SAFE)])
        self.assertEqual(self.on_disk(memory=False).layer.events, w.layer.events)

    def test_nothing_of_an_event_goes_with_a_change_of_the_pack_without_a_word(self):
        self.event(simple("old", 10, starts={"from_day": 1}), load=False)
        self.event(STILL)
        w = self.make_world(memory=False)
        w.advance_clock(10)
        w.start_event("zone-a", "still-water")
        self.act(w, LIT)
        w.close()
        old = self.zone_dir("zone-a") / "events" / "old.yaml"
        text = old.read_text("utf-8")
        old.unlink()
        renamed = json.loads(json.dumps(STILL).replace("led_home", "brought_back"))
        self.event(renamed)
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.assertEqual((w.layer.living["zone-a"]["event"]["counts"], self.past(w)), ({"brought_back": 0}, {"old": (10, "over")}))
        notes = "\n".join(w.notes)
        for said in ("no count 'led_home' any more: the 1 it had are dropped", "a new count 'brought_back': it begins at 0"):
            self.assertIn(said, notes)
        self.message(w)                                                                               # (what an event left that is gone is told of no more)
        w.close()
        old.write_text(text, "utf-8")
        self.reload()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        w.stop_event(), w.stop_event()
        w.advance_clock(60 * DAY)
        self.assertEqual((self.at(w), self.past(w)["old"]), (None, (10, "over")))                     # it was here, and does not come again

    def test_a_goal_that_is_less_now_says_what_no_longer_counts(self):
        self.event(STILL)
        w = self.make_world([(name, name * 2, "zone-a") for name in ("alice", "bob")], memory=False)
        w.start_event("zone-a", "still-water")
        for name in ("alice", "bob"):
            w.act(name, "我點燈。", script(*LIT))
        w.close()
        self.event({**STILL, "counts": {"led_home": {**STILL["counts"]["led_home"], "goal": 1}}})
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual(w.layer.living["zone-a"]["event"]["counts"], {"led_home": 1})
        self.assertTrue(any("waits for 1 now: it had 2" in note for note in w.notes), w.notes)


class CaughtUpTests(EventCase):
    """A world that was just made, or read, is where it is due before anybody is told of it or sets a flag in it."""

    def test_an_event_of_the_first_minute_is_on_when_the_world_is_made(self):
        data = simple("x", 100, 100, starts={"from_day": 1}, counts={"lit": {"name": "點燈的人", "goal": 1, "flags": ["lantern_lit"]}})
        data["stages"][0].update(done_when={"counts": ["lit"]}, announce=CALL)
        self.event(data)
        w = self.make_world(memory=False)
        self.assertEqual((self.at(w), self.ledger("world.json")["living"]["zone-a"]["event"]["since"]), (("zone-a", "x", "s0"), 0))
        self.assertEqual([e["text"] for e in w.visible_events("alice")], [CALL])
        model = script(*LIT)
        self.assertTrue(w.act("alice", "我點燈。", model).committed)
        self.assertIn("x 的第 0 段。", contents(model.calls[1]["messages"]))
        self.assertEqual((self.at(w)[2], w.layer.living["zone-a"]["event"]["counts"]), ("s1", {"lit": 1}))
        session = Session(World(self.zones["zone-a"], start_minute=700), None)
        self.assertEqual(session.world.event["since"], 700)
        self.assertIn("x 的第 0 段。", session.preview("我看看。")["planner"]["messages"][-1]["content"])

    def test_who_comes_back_plays_no_stage_that_is_over(self):
        """Away in A a flag is set that ends the stage in B: back there the first request is of the next one, and the quest of the stage
        before is told to nobody, nor can its flag be set."""
        data = simple("storm", 100, 100)
        data["stages"][0]["done_when"] = {"flags": ["zone-a/relic_found"]}
        self.event(data, "zone-b", load=False)
        (self.zone_dir("zone-b") / "quests" / "calm.md").write_text(
            '---\nquest_id: "calm"\ntitle: "趁著還平靜"\ntype: "side_story"\nzone_id: "zone-b"\nduring: ["storm/s0"]\n'
            'flag_rules:\n  boat_tied: {trigger: "玩家把船綁好"}\n---\n\n把船綁好。\n', "utf-8")
        self.reload()
        place = self.base / "one"

        def visit(zone: str, work) -> None:
            with SaveRoot.open(place, create=True) as root:
                game, session = SaveGame(root), Session(World(self.zones[zone], start_minute=40), None)
                (game.resume if game.exists() else game.start)(session, *([self.lock] if game.exists() else []))
                work(session)
                game.write(session, self.lock)
        visit("zone-b", lambda s: (s.start_event("storm"), s.advance(10)))
        visit("zone-a", lambda s: (setattr(s, "llm", script(*RELIC)), self.assertTrue(s.act("我打開木箱。").committed)))

        def back(session) -> None:
            self.assertEqual((session.world.event["stage"], session.world.event["since"]), ("s1", 50))
            tied = [plan("把船綁好", [], ["boat_tied"]), plan("把船綁好", [], ["boat_tied"]), scene("繩子繞了兩圈。")]
            session.llm = model = script(*tied)
            result = session.act("我把船綁好。")
            self.assertEqual((result.committed, result.flags_set), (True, ()))
            asked = "\n".join(contents(c["messages"]) for c in model.calls)
            self.assertIn("storm 的第 1 段。", asked)
            for past in ("storm 的第 0 段。", "趁著還平靜", "玩家把船綁好"):
                self.assertNotIn(past, asked)
        visit("zone-b", back)

    def test_a_stage_that_is_shorter_in_the_new_pack_is_over_from_when_it_is_opened(self):
        """It was on until then, whatever the new pack says of it: the next stage begins now, with all of its minutes."""
        self.event(simple("x", 100, 20))
        w = self.make_world([], memory=False)
        w.start_event("zone-a", "x")
        w.advance_clock(80)
        w.close()
        for minutes in (10, 70, 80):
            self.event(simple("x", minutes, 20))
            w = self.on_disk(memory=False, pack_lock=self.lock, accept_pack_change=True)
            self.assertEqual((self.at(w), w.layer.living["zone-a"]["event"]["since"], self.past(w)), (("zone-a", "x", "s1"), 80, {}))
            with SaveRoot.open(Path(w.save.root.path)) as root:
                kept = json.loads(root.read_bytes("world.json", limit=1 << 20))
            self.assertEqual((kept["living"], kept["version"]), (w.layer.living, w.layer.version))
            session = Session(World(self.zones["zone-a"]), None)
            session.resume({**session.world.snapshot(), "minute": 80, "living": {"event": {
                "id": "x", "stage": "s0", "since": 0, "started": 0, "counts": {}, "through": ["s0"], "run": 1}}}, 0)
            session.world.settle()
            self.assertEqual((session.world.event["stage"], session.world.event["since"]), ("s1", 80))
            w.advance_clock(20)
            self.assertEqual((self.at(w), self.past(w)), (None, {"x": (100, "over")}))


class HistoryTests(EventCase):
    """What has happened stands as the save has it, whatever becomes of the pack: which events were here and when, how often, and the
    stages they came to. `old` was here in zone A from 0 to 60, `tide` is since 1500, and the pack is changed at 2500."""

    SINCE, AT, REST = 1500, 2500, 1440

    def tide(self, *minutes, first="s0") -> dict:
        data = simple("tide", *minutes, starts={"from_day": 2}, repeatable=True, rest_minutes=self.REST)
        data["stages"][0].update(id=first, announce=CALL)
        return data

    def file(self, name) -> Path:
        return self.zone_dir("zone-a") / "events" / f"{name}.yaml"

    def rename_zone(self) -> None:
        for name in ("README.md", "environment.yaml"):
            path = self.zone_dir("zone-a") / name
            path.write_text(path.read_text("utf-8").replace('"石燈港"', '"新燈港"'), "utf-8")

    #: the change of the pack -> (what is made of it, the stage that is on right after it, the minute at which another event may begin)
    CHANGES = {
        "the event is taken out": (lambda t: t.file("tide").unlink(), None, AT + REST),
        "every event of the zone is taken out": (lambda t: (t.file("tide").unlink(), t.file("old").unlink()), None, AT + REST),
        "its stage has another id": (lambda t: t.event(t.tide(3000, 60, first="other"), load=False), None, AT + REST),
        "its stage is shorter": (lambda t: t.event(t.tide(100, 60), load=False), "s1", AT + 60 + REST),
        "both stages are shorter": (lambda t: t.event(t.tide(100, 10), load=False), "s1", AT + 10 + REST),
        "its stage is longer": (lambda t: t.event(t.tide(9000, 60), load=False), "s0", None),
        "what was here before is taken out": (lambda t: t.file("old").unlink(), "s0", None),
        "the zone has another name": (rename_zone, "s0", None)}
    OLD = {"ended": 60, "how": "over", "through": ["s0"], "runs": 1}

    def packs(self):
        """(what is changed, whether the pack is then put back as it was, `changed`, the stage, the minute), each on a pack of its own."""
        for change, (make, on, begins) in self.CHANGES.items():
            for back in (False, True):
                self.setUp()
                self.event(simple("old", 60, starts={"from_day": 1}), load=False)
                self.event(self.tide(3000, 60), load=False)
                self.event(simple("next", 100, starts={"from_day": 3}, rest_minutes=self.REST), "zone-b", load=False)
                self.reload()
                was = {path: path.read_bytes() for path in self.zone_dir("zone-a").rglob("*") if path.is_file()}

                def changed(again, make=make, was=was, back=back) -> None:
                    make(self)
                    self.reload()
                    again()
                    if back:
                        for path, data in was.items():
                            path.write_bytes(data)
                        self.reload()
                        again()
                yield {"change": change, "back": back}, changed, on, self.AT + 60 + self.REST if back and on == "s1" else begins

    def stands(self, kept: dict, on: str | None) -> None:
        """What is kept of zone A right after the change."""
        self.assertEqual(kept["past"]["old"], self.OLD)
        if on is None:
            self.assertNotIn("event", kept)
            self.assertEqual(kept["past"]["tide"], {"ended": self.AT, "how": "stopped", "through": ["s0"], "runs": 1})
            return
        event = kept["event"]
        self.assertEqual((event["id"], event["stage"], event["started"], event["run"]), ("tide", on, self.SINCE, 1))
        self.assertEqual((event["since"], event["through"]), (self.SINCE, ["s0"]) if on == "s0" else (self.AT, ["s0", "s1"]))

    def test_a_shared_world_goes_by_what_was(self):
        for case, changed, on, begins in self.packs():
            with self.subTest(**case):
                w = self.make_world([], memory=False)
                w.advance_clock(self.AT)
                self.assertEqual((self.at(w), [e["text"] for e in w.layer.events]), (("zone-a", "tide", "s0"), [CALL]))
                w.close()

                def again():
                    w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
                    w.close()
                    w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)        # (and it is written so)
                    self.addCleanup(w.close)
                    self.stands(w.layer.living["zone-a"], on)
                    self.assertEqual([e["text"] for e in w.layer.events], [CALL])         # said once
                    w.close()
                changed(again)
                w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
                self.addCleanup(w.close)
                if begins is None:
                    w.advance_clock(self.SINCE + 2999 - self.AT)
                    self.assertEqual(self.at(w), ("zone-a", "tide", "s0"))
                    continue
                w.advance_clock(begins - 1 - self.AT)
                self.assertEqual((self.at(w), [e["text"] for e in w.layer.events]), (None, [CALL]))
                w.advance_clock(1)
                self.assertIsNotNone(self.at(w))
                self.assertEqual(w.layer.living["zone-a"]["past"]["old"], self.OLD)
                self.assertEqual(w.layer.living["zone-a"]["past"]["tide"]["runs"], 1)

    def test_a_game_of_one_goes_by_the_same(self):
        for case, changed, on, begins in self.packs():
            with self.subTest(**case):
                place = self.base / "one"

                def visit(work, **accept):
                    with SaveRoot.open(place, create=True) as root:
                        game, session = SaveGame(root), Session(World(self.zones["zone-a"]), None)
                        if game.exists():
                            game.resume(session, self.lock, **accept)
                        else:
                            game.start(session)
                        work(session)
                        game.write(session, self.lock)

                def again():
                    visit(lambda s: (s.world.settle(), self.stands(s.world.living_state(), on), self.assertEqual(s.world.announced, [])), accept_pack_change=True)
                    visit(lambda s: (s.world.settle(), self.stands(s.world.living_state(), on)))
                visit(lambda s: s.advance(self.AT))
                changed(again)

                def later(session):
                    if begins is None:
                        session.advance(self.SINCE + 2999 - self.AT)
                        self.assertEqual(session.world.event["stage"], "s0")
                        return
                    session.advance(begins - 1 - self.AT)
                    self.assertIsNone(session.world.event)
                    session.advance(1)
                    self.assertEqual(session.world.event and session.world.event["run"], 2 if "tide" in session.world.events else None)
                visit(later)

    def test_what_it_came_to_the_times_before_is_kept_when_the_pack_cuts_it_short(self):
        """The first time it came to both of its stages, the second time to the first alone: the history has both."""
        self.event({**self.tide(100, 60), "starts": {"from_day": 1}})
        w = self.make_world([], memory=False)
        w.advance_clock(160 + self.REST + 10)
        self.assertEqual(w.layer.living["zone-a"]["event"]["run"], 2)
        w.close()
        self.file("tide").unlink()
        self.reload()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual(w.layer.living["zone-a"]["past"]["tide"], {"ended": 160 + self.REST + 10, "how": "stopped", "through": ["s0", "s1"], "runs": 2})

    def test_a_zone_that_is_not_in_the_pack_any_more_opens_no_world_and_changes_none(self):
        self.event(simple("old", 60, starts={"from_day": 1}), "zone-b")
        w = self.make_world([], memory=False)
        w.advance_clock(100)
        w.close()
        before = (self.save_dir / "world.json").read_bytes()
        kept = self.base / "zone-b"
        shutil.move(self.zone_dir("zone-b"), kept)
        zones, lock = {zid: zone for zid, zone in self.zones.items() if zid == "zone-a"}, {"files": {k: v for k, v in self.lock["files"].items() if "/zone-b/" not in k}}
        with self.assertRaisesRegex(SaveError, "zone 'zone-b' is not a zone of this pack"):
            SharedWorld.open(zones, self.save_dir, memory=False, pack_lock=lock, accept_pack_change=True)
        self.assertEqual((self.save_dir / "world.json").read_bytes(), before)
        shutil.move(kept, self.zone_dir("zone-b"))
        self.reload()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(w.close)
        self.assertEqual(self.past(w), {"old": (60, "over")})


class ToldInTimeTests(EventCase):
    def test_what_ended_the_stage_is_remembered_whole(self):
        """A world flag that ends the stage its quest is there during: who was there remembers what brought it about."""
        data = simple("x", 100, 100)
        data["stages"][0]["done_when"] = {"flags": ["gate_barred"]}
        self.event(data, load=False)
        (self.zone_dir("zone-a") / "quests" / "gate.md").write_text(
            '---\nquest_id: "gate"\ntitle: "擋住閘門"\ntype: "side_story"\nzone_id: "zone-a"\nduring: ["x/s0"]\n'
            'flag_rules:\n  gate_barred: {scope: "world", trigger: "玩家用木條抵住閘門"}\n---\n\n抵住閘門。\n', "utf-8")
        self.reload()
        w = self.make_world()
        w.start_event("zone-a", "x")
        result = w.act("alice", "我抵住閘門。", script(plan("抵住閘門", [KEEPER], ["gate_barred"]), scene("木條卡進門槽，閘門不再晃了。", [KEEPER], [(KEEPER, "好，撐住了。")])))
        self.assertEqual((result.flags_set, self.at(w)[2]), (("gate_barred",), "s1"))
        found = {event.audience: event.text for event in self.memory.events(KEEPER_ID) if event.origin == "witnessed"}
        self.assertIn("玩家用木條抵住閘門", found["player:alice"])
        self.assertNotIn("玩家用木條抵住閘門", found["world"])

    def test_who_left_for_one_player_or_whom_a_new_pack_has_wait_is_in_nothing_everybody_reads(self):
        """Neither when it is announced, nor from the log of before; the strict audit names the line."""
        path = card(self.zone_dir("zone-a"), "npc-gate", "守門人")
        plain = path.read_text("utf-8")
        data = simple("x", 10, 10)
        data["stages"][1]["announce"] = "守門人請大家留在屋裡。"
        self.event(data)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "x")
        w.advance_clock(10)
        texts = lambda world: [e["text"] for view in (world.visible_events, world.unseen_events) for e in view("bob")]         # noqa: E731
        self.assertEqual(texts(w), ["守門人請大家留在屋裡。"] * 2)
        w.close()
        for condition in ('{until_flags: ["lantern_lit"], afterwards: "回家去了"}', '{requires_flags: ["lantern_lit"]}'):
            path.write_text(plain.replace("is_ai_npc: true\n", f"is_ai_npc: true\nappears_when: {condition}\n"), "utf-8")
            self.reload()
            w = self.on_disk(memory=False, pack_lock=self.lock, accept_pack_change=True)
            self.assertEqual(texts(w), ["世界發生了變化"] * 2)
            new = self.make_new(memory=False)
            new.start_event("zone-a", "x")
            new.advance_clock(10)
            self.assertEqual(texts(new), ["石燈港發生了變化"] * 2)
            report = run_audit_report(self.pack, strict=True)
            self.assertEqual((report.code, "stages.s1.announce speaks of '守門人'" in report.text), (1, True))
        path.write_text(plain.replace("is_ai_npc: true\n", 'is_ai_npc: true\nappears_when: {until_flags: ["harbor_bell_rung"], afterwards: "回家去了"}\n'), "utf-8")
        self.reload()
        w = self.on_disk(memory=False, pack_lock=self.lock, accept_pack_change=True)                   # who leaves for everybody at once
        self.assertEqual(texts(w), ["守門人請大家留在屋裡。"] * 2)
        self.act(w, BELL)
        self.assertEqual([t for t in texts(w) if "使世界旗標" not in t], ["世界發生了變化"] * 2)

    def test_the_name_of_a_count_is_told_to_models_and_audited_like_every_text_of_an_event(self):
        card(self.zone_dir("zone-a"), "npc-monk", "白鷺僧", requires=["relic_found"])
        data = simple("x", 100, counts={"letters": {"name": "交給白鷺僧的信", "goal": 3, "flags": ["lantern_lit"]}})
        data["stages"][0]["done_when"] = {"counts": ["letters"]}
        self.event(data)
        self.assertTrue(any("events/x.yaml speaks of '白鷺僧' (npcs/npc-monk.md)" in n for n in self.zones["zone-a"].warnings), self.zones["zone-a"].warnings)
        w = self.make_world(memory=False)
        w.start_event("zone-a", "x")
        for known in (False, True):
            model = script(PLAIN[0], scene("貝殼風鈴叮叮響了幾下。" if known else "雨點打在石板上。"))
            self.assertTrue(w.act("alice", "我站著。", model).committed)
            self.assertEqual("交給白鷺僧的信" in "\n".join(contents(c["messages"]) for c in model.calls), known)
            if not known:
                self.act(w, RELIC)

    def make_new(self, **kw) -> SharedWorld:
        world = SharedWorld.create(self.zones, None, pack_lock=self.lock, **kw)
        self.addCleanup(world.close)
        world.add_player("bob", "小滿", "zone-b")
        return world

    def test_nothing_an_author_wrote_for_another_time_is_in_any_request(self):
        """A pack in which every line that is told at some time alone has a mark of its own, and one that names a monk nobody knows yet has the
        monk in it; played from before the event to after it. At each moment every mark in the requests is one whose time has come."""
        monk = "白鷺僧"
        card(self.zone_dir("zone-a"), "npc-monk", monk, requires=["keepsake_received"])
        both = lambda mark: (mark, f"{monk}帶著{mark}m")                                    # noqa: E731
        lines = lambda mark: [{"say": some} for some in both(mark)]                          # noqa: E731
        stages = [{"id": s, "minutes": 100, "signs": lines(f"MK{s}sign"), "announce": f"MK{s}call",
                   "routine": {f"{s}a": {"name": f"MK{s}gname", "say": f"MK{s}gsay"}, f"{s}b": {"name": monk, "say": f"MK{s}gsaym"}},
                   "npcs": {KEEPER_ID: {"doing": f"MK{s}doing", "knows": list(both(f"MK{s}knows"))}}, "weather": f"w{s}",
                   "done_when": {"counts": [f"{s}n", f"{s}m"]}} for s in ("one", "two", "three")]
        self.event({"schema": "the-seed/world-event/v1", "event_id": "MKid", "title": "MKtitle", "stages": stages, "traces": lines("MKtrace"),
                    "counts": {f"{s}{k}": {"name": some, "goal": 9, "flags": ["relic_shown"]} for s in ("one", "two", "three")
                               for k, some in zip("nm", both(f"MK{s}count"))}}, load=False)
        env = self.zone_dir("zone-a") / "environment.yaml"
        env.write_text(env.read_text("utf-8") + "\nspecial_weather:\n" + "".join(
            f'  - {{id: "w{s}", note: "MK{s}note"}}\n' for s in ("one", "two", "three", "never")), "utf-8")
        self.routine(table({"id": "day", "name": "MKdayname", "plan": [{"phase": "morning", "say": "MKmorning"}, {"phase": "night", "say": "MKnight"}],
                            "weather": [{"in": ["wnever"], "plan": [{"say": "MKneverplan"}]}]}), load=False)
        for s in ("one", "two", "three"):
            (self.zone_dir("zone-a") / "quests" / f"{s}.md").write_text(
                f'---\nquest_id: "MK{s}qid"\ntitle: "MK{s}qtitle"\ntype: "side_story"\nzone_id: "zone-a"\nduring: ["MKid/{s}"]\n'
                f'afterwards: {{lit_{s}: "MK{s}after"}}\nflag_rules:\n  lit_{s}: {{trigger: "MK{s}trigger"}}\n---\n\nMK{s}qbody\n', "utf-8")
        (self.zone_dir("zone-a") / "quests" / "late.md").write_text(
            '---\nquest_id: "MKlateqid"\ntitle: "MKlateqtitle"\ntype: "side_story"\nzone_id: "zone-a"\nprerequisites: ["harbor_bell_rung"]\n'
            'afterwards: {lantern_lit: "MKlateafter"}\nflag_rules:\n  late: {requires_flags: ["harbor_bell_rung"], trigger: "MKlatetrigger"}\n---\n\n'
            'MKlateqbody\n\nworld_flag.lantern_lit = true\n', "utf-8")
        keeper = self.zone_dir("zone-a") / "npcs" / "npc-harbor-keeper.md"
        keeper.write_text(keeper.read_text("utf-8").replace("is_ai_npc: true\n", 'is_ai_npc: true\nperiods:\n  - {id: "p", when_flags: ["harbor_bell_rung"], '
                                                            'role: "MKperiodrole", persona: {speech_style: "MKperiodstyle"}}\n'), "utf-8")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a"), ("carol", "阿蘭", "zone-a")], memory=False)
        of = lambda s: {f"MK{s}{k}" for k in ("sign", "gname", "gsay", "doing", "knows", "count", "note", "qtitle", "qbody", "trigger")}     # noqa: E731
        day = {"MKdayname", "MKmorning"}

        def told(player="alice", replies=None) -> set[str]:
            self.turns = getattr(self, "turns", 0) + 1
            model = script(*(replies or (PLAIN[0], scene(f"第 {self.turns} 陣風吹過，{'浪雲燈繩石木沙'[self.turns % 7] * 12}。"))))
            self.assertTrue(w.act(player, "我看看碼頭。", model).committed)
            asked = "\n".join("\n".join(m["content"] for m in c["messages"] if m["role"] != "assistant") + json.dumps(c["schema"], ensure_ascii=False)
                              for c in model.calls)
            self.assertEqual(monk in asked, player == "bob")
            return set(re.findall(r"MK[a-z]+", asked))
        public = lambda: set(re.findall(r"MK[a-z]+", json.dumps(w.visible_events("carol"), ensure_ascii=False)))      # noqa: E731
        self.assertEqual((told(), public()), (day, set()))
        lit = [plan("點燈", [], ["lantern_lit"]), scene("燈亮了，影子退到牆角。")]
        self.assertEqual((told("carol", lit), told("carol")), (day, day))                                 # `late` waits, and says nothing of it
        self.assertTrue(w.act("bob", "我收下貝殼。", script(*KEEPSAKE)).committed)
        self.assertIn(monk, "".join(n.name for n in w.appearing(w.players["bob"])))
        w.start_event("zone-a", "MKid")
        called = {"MKonecall"}
        for s, before in (("one", None), ("two", "one"), ("three", "two")):
            if before:
                w.advance_clock(100)
                called.add(f"MK{s}call")
            self.assertEqual((told(), public()), (day | of(s), called))
            with_monk = {f"MK{s}{k}m" for k in ("sign", "gsay", "knows", "count")}
            self.assertEqual(told("bob"), day | of(s) | with_monk)
            done = [plan("做完", [], [f"lit_{s}"]), scene(f"你把第{'一二三'[len(called) - 1]}件事做完，手心都是汗。")]
            told("alice", done)
            self.assertEqual(told(), (day | of(s) | {f"MK{s}after"}) - {f"MK{s}trigger"})
        w.advance_clock(100)
        self.assertEqual((told(), told("bob"), public()), (day | {"MKtrace"}, day | {"MKtrace", "MKtracem"}, called))
        self.act(w, BELL)
        self.assertEqual(told(), day | {"MKtrace", "MKlateqtitle", "MKlateqbody", "MKlatetrigger", "MKperiodrole", "MKperiodstyle"})

    def test_who_left_another_zone_is_not_seen_in_this_one(self):
        """The keeper leaves zone A for good by a flag of this player's alone: a sign of zone B that has him on its quay is for whom he has not left."""
        path = card(self.zone_dir("zone-a"), "npc-gate", "守門人")
        path.write_text(path.read_text("utf-8").replace("is_ai_npc: true\n", 'is_ai_npc: true\nappears_when: {until_flags: ["lantern_lit"], afterwards: "回家去了"}\n'), "utf-8")
        data = simple("z", 100)
        data["stages"][0]["signs"] = [{"say": "守門人在碼頭看著水。"}]
        self.event(data, "zone-b")
        w = self.make_new(memory=False)
        w.add_player("alice", "阿石", "zone-a")
        self.act(w, LIT)
        w.enter("alice", "zone-b")
        w.start_event("zone-b", "z")
        for player, there in (("alice", False), ("bob", True)):
            self.assertEqual("守門人在碼頭" in self.message(w, player), there)
        one = Session(World(self.zones["zone-b"]), None)
        one.world.join_pack(self.zones)
        one.world.zone_flags = {"zone-a": {"lantern_lit"}}
        one.world.start_event("z")
        self.assertNotIn("守門人在碼頭", json.dumps(one.preview("我看看碼頭。"), ensure_ascii=False))

    def test_a_quest_of_an_event_that_waits_says_nothing_of_a_flag_it_shares(self):
        for name, front in (("daily", ""), ("inner", 'prerequisites: ["relic_found"]\nduring: ["x/s0"]\nflag_rules:\n  gate_barred: {trigger: "關上通往秘密內庭的門"}\n')):
            (self.zone_dir("zone-a") / "quests" / f"{name}.md").write_text(
                f'---\nquest_id: "{name}"\ntitle: "{name}"\ntype: "side_story"\nzone_id: "zone-a"\n{front}---\n\n把門關上。\n\nworld_flag.gate_barred = true\n', "utf-8")
        self.event(simple("x", 100))
        w = self.make_new(memory=False)
        w.add_player("alice", "阿石", "zone-a")
        w.start_event("zone-a", "x")
        model = script(plan("把門閂上", [], ["gate_barred"]), scene("門閂落下，木頭悶悶地響了一聲。"))
        result = w.act("alice", "我把門閂上。", model)
        self.assertEqual(result.flags_set, ("gate_barred",))
        self.assertNotIn("內庭", "\n".join(contents(c["messages"]) for c in model.calls))


class SettledTests(EventCase):
    """Nothing begins, and nothing is announced, before all that a world is read with is in its place; then it is where it is due, once."""

    def test_preview_does_not_publish_the_first_announcement(self):
        event = simple("fog", 60, starts={"from_day": 1})
        event["stages"][0]["announce"] = CALL
        self.event(event)
        session = Session(World(self.zones["zone-a"]), None)
        for _ in range(2):
            session.preview("我看看碼頭。")
        self.assertEqual(session.world.announced, [])
        self.assertEqual(session.advance(1).count(f"（公告：{CALL}）"), 1)

    def test_a_first_visit_begins_what_is_due_by_all_that_was_done_before(self):
        """A flag of zone A is among what zone B's first event waits for: the player's first steps there find that one, not the other."""
        aa, bb = simple("aa", 100, starts={"from_day": 1, "requires_flags": ["zone-a/relic_found"]}), simple("bb", 100, starts={"from_day": 1})
        self.event(aa, "zone-b", load=False)
        self.event(bb, "zone-b")
        place = self.base / "one"
        for zone, act in (("zone-a", lambda s: (setattr(s, "llm", script(*RELIC)), self.assertTrue(s.act("我打開木箱。").committed))), ("zone-b", lambda s: None)):
            with SaveRoot.open(place, create=True) as root:
                game, session = SaveGame(root), Session(World(self.zones[zone]), None)
                (game.resume if game.exists() else game.start)(session, *([self.lock] if game.exists() else []))
                act(session)
                if zone == "zone-b":
                    self.assertEqual(session.world.event["id"], "aa")
                game.write(session, self.lock)

    def test_what_never_happened_is_not_announced_when_a_save_is_opened(self):
        """Not an event the pack has now though another is on, nor one of the first day that was over long ago."""
        first = simple("first", 10, starts={"from_day": 1})
        first["stages"][0]["announce"] = CALL
        self.event(simple("on", 500))
        world = World(self.zones["zone-a"])
        world.start_event("on")
        running = world.snapshot()
        self.event(first)
        over = World(self.zones["zone-a"])
        over.advance(200)
        self.assertEqual((over.announced, over.past["first"]["how"]), ([CALL], "over"))
        for snapshot, event in ((running, "on"), (over.snapshot(), None)):
            session = Session(World(self.zones["zone-a"]), None)
            session.resume(snapshot, 0)
            self.assertEqual(session.advance(1), [])
            self.assertEqual(session.world.event and session.world.event["id"], event)

    def test_a_world_made_in_the_minute_of_a_ring_is_as_one_that_came_to_it(self):
        data = simple("x", 300, starts={"from_day": 2})
        data["stages"][0]["routine"] = {"otters": {"name": "水獺", "say": GRAZE, "after_bell": {"bell": "tower", "leaves_after": 5, "away_for": 20, "say": LEFT}}}
        self.event(data)

        def seen(zone: World) -> tuple:
            return zone.event["since"], [line.say for group, line in zone.routine_lines() if group.id == "otters"]
        for begin, minutes in ((DAY - 1, 6), (DAY, 5)):
            alone = World(self.zones["zone-a"], start_minute=begin)
            alone.advance(minutes)
            shared = self.make_world([], memory=False, save=False, start_minute=begin)
            shared.advance_clock(minutes)
            self.assertEqual([seen(alone), seen(shared.zone_now("zone-a"))], [(DAY, [LEFT])] * 2)

    def test_whoever_uses_the_world_alone_gets_the_same(self):
        """`World` without a session: the first flag counts in the event that was due before it, and what is read back is where it is due."""
        data = simple("x", 100, 100, starts={"from_day": 1}, counts={"lit": {"name": "點燈的人", "goal": 1, "flags": ["lantern_lit"]}})
        data["stages"][0]["done_when"] = {"counts": ["lit"]}
        self.event(data)
        world = World(self.zones["zone-a"])
        self.assertNotIn("living", world.snapshot())                    # (a look settles nothing)
        self.assertEqual(world.commit_flags(["lantern_lit"], set())[0], ["lantern_lit"])
        self.assertEqual((world.event["stage"], world.event["counts"]), ("s1", {"lit": 1}))
        again = World(self.zones["zone-a"])
        again.restore({**world.snapshot(), "minute": 150})
        self.assertEqual((again.event, again.past["x"]["ended"]), (None, 150))          # (it was on until the minute of the save)

    def test_what_was_over_by_the_clock_gains_no_time_by_an_easier_count(self):
        """The new pack makes the first stage shorter and its count easier at once: it is over by the clock, now, and leads to where the clock
        does, whatever is reached."""
        def data(minutes: int, goal: int) -> dict:
            out = simple("x", minutes, 20, counts={"lit": {"name": "點燈的人", "goal": goal, "flags": ["lantern_lit"]}})
            out["stages"][0].update(done_when={"counts": ["lit"]}, done_next="end")
            return out
        self.event(data(100, 2))
        world = World(self.zones["zone-a"])
        world.start_event("x")
        world.commit_flags(["lantern_lit"], set())
        world.advance(80)
        kept = world.snapshot()
        self.event(data(10, 1))
        after = World(self.zones["zone-a"])
        after.restore(kept)
        self.assertEqual((after.event["stage"], after.event["since"], after.past), ("s1", 80, {}))


    def test_a_bell_that_rang_is_not_silent_for_who_comes_after_a_stop_and_a_start(self):
        """All in one minute: it rings, a host stops the event, the server starts again, and another event, which silences that bell, begins."""
        self.event(simple("aa", 500, starts={"from_day": 1}, rest_minutes=0), load=False)
        quiet = simple("bb", 500, starts={"from_day": 1}, rest_minutes=0)
        quiet["stages"][0]["silences"] = ["tower"]
        self.event(quiet)
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, start_minute=1)
        w.advance_clock(59)
        self.assertIn("塔鐘響了", self.section(self.message(w), SEC_CHIME))
        w.stop_event()
        w.close()
        w = self.on_disk(memory=False, pack_lock=self.lock)
        self.assertEqual(self.at(w)[1], "bb")
        self.assertIn("塔鐘響了", self.section(self.message(w, "bob"), SEC_CHIME))
        w.advance_clock(60)
        self.assertIn("這一次沒有響", self.section(self.message(w, "bob"), SEC_CHIME))


class OneChangeTests(EventCase):
    """A host's word is for the event they saw: that is asked in the change that stops it."""

    def test_an_event_that_began_in_between_is_not_the_one_that_was_meant(self):
        first, second = simple("first", 100, starts={"from_day": 1}, rest_minutes=0), \
            simple("second", 100, starts={"from_day": 1, "requires_flags": ["harbor_bell_rung"]}, rest_minutes=0)
        first["stages"][0]["done_when"] = {"flags": ["harbor_bell_rung"]}
        self.event(first, load=False)
        self.event(second)
        w = self.make_world(memory=False)
        saw = dict(w.layer.living["zone-a"]["event"])
        meant = lambda zone, event: (zone, event["id"], event["run"]) == ("zone-a", saw["id"], saw["run"])       # noqa: E731
        self.act(w, BELL)
        self.assertEqual(self.at(w)[1], "second")
        with self.assertRaises(EventChanged):
            w.stop_event(meant)
        self.assertEqual((self.at(w)[1], self.past(w)), ("second", {"first": (0, "over")}))
        w.stop_event()
        with self.assertRaises(EventChanged):
            w.stop_event(meant)

    def test_one_that_is_begun_again_is_another_one_and_a_save_knows_it(self):
        self.event(simple("x", 100, repeatable=True, rest_minutes=DAY))
        w = self.make_world(memory=False)
        runs = []
        for again in range(3):
            if again == 2:
                w.close()
                w = self.on_disk(memory=False, pack_lock=self.lock)
            w.start_event("zone-a", "x")
            runs.append((w.layer.living["zone-a"]["event"]["since"], w.layer.living["zone-a"]["event"]["run"]))
            w.stop_event()
        self.assertEqual(runs, [(0, 1), (0, 2), (0, 3)])
        world = World(self.zones["zone-a"])
        world.start_event("x")
        for change in ({"run": 0}, {"run": "1"}):
            with self.assertRaises(ValueError):
                world.check_snapshot({**world.snapshot(), "living": {"event": {**world.event, **change}}})
        with self.assertRaises(ValueError):
            world.check_snapshot({**world.snapshot(), "living": {"event": world.event, "past": {"x": {"ended": 0, "how": "over", "through": ["s0"], "runs": 1}}}})

    def test_nobody_reads_a_change_that_is_not_written_yet(self):
        """Whoever looks at the layer without waiting for the world sees the one on the disk: a write that fails takes nothing back."""
        self.event(simple("x", 10, 10))
        w = self.make_world(memory=False)
        w.start_event("zone-a", "x")
        real, seen = w.save.write_world, []

        def write(data):
            seen.append((w.layer.minute, self.at(w)[2]))
            raise OSError("no space")
        w.save.write_world = write
        with self.assertRaises(OSError):
            w.advance_clock(10)
        w.save.write_world = real
        self.assertEqual((seen, w.layer.minute, self.at(w)[2]), ([(0, "s0")], 0, "s0"))
        w.advance_clock(10)
        self.assertEqual((w.layer.minute, self.at(w)[2]), (10, "s1"))


class StillThereTests(EventCase):
    """What the text before spoke of and this moment does not have: a bell that does not ring, a thing that went."""

    def asked(self, w, player="alice", text="海面很平。") -> list[str]:
        model = script(PLAIN[0], scene(text))
        self.assertTrue(w.act(player, "我看看碼頭。", model).committed)
        return [call["messages"][-1]["content"] for call in model.calls]

    def test_a_turn_that_hears_no_bell_is_told_that_none_rings(self):
        w = self.make_world([("alice", "阿石", "zone-a")], memory=False, start_minute=41)

        def quiet(text: str) -> list:
            return [some and json.loads(some[:some.rindex("（")]) for some in (self.section(one, SEC_QUIET) for one in self.asked(w, text=text))]
        self.assertEqual(quiet("海面很平。"), [["塔鐘"]] * 2)
        w.advance_clock(20)
        self.assertEqual([quiet(text) for text in ("塔鐘響了，聲音散在風裡。", "纜繩輕輕晃。")], [["", ""], [["塔鐘"]] * 2])
        bare = Session(World(self.zones["zone-b"]), None).preview("我看看四周。")
        self.assertNotIn(SEC_QUIET, json.dumps(bare, ensure_ascii=False))                 # a zone without bells

    def test_with_a_text_before_it_a_request_says_that_what_it_does_not_list_is_gone(self):
        """In the same words whatever the text had, what is on, and what was: there is nothing in them for a model to learn."""
        data = simple("x", 100, 100)
        data["stages"][0]["routine"] = {"deep": {"name": "水底的影子", "at": "石燈港", "say": "一道長長的影子停在船底。"}}
        self.event(data)
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, start_minute=1)
        self.assertEqual([SEC_LISTED in one for one in self.asked(w)], [False, False])                      # no text before
        w.start_event("zone-a", "x")
        self.asked(w, "bob", "你背對晨光，自己的影子被拉得很長。")
        said = set()
        for minutes, text in ((0, "水底有一道長長的影子。"), (100, "石階濕濕的。"), (100, "繩索磨出細響。")):
            w.advance_clock(minutes)
            for player in ("alice", "bob"):
                said |= {self.section(one, SEC_LISTED) for one in self.asked(w, player, text + player)}
        self.assertEqual(said, {LISTED_RULE})
        self.assertNotIn("影子", LISTED_RULE)
        self.assertNotIn("影子", self.asked(w, "alice", "鹽粒結成白線。")[1])
        self.assertEqual({key for state in w.players.values() for talk in state.talks.values() for m in talk.history for key in m},
                         {"role", "content", "body_chars", "commit"})                                        # and nothing of it is kept

    def test_a_zone_in_which_nothing_comes_and_goes_is_asked_for_as_ever(self):
        w = self.make_world([("bob", "小滿", "zone-b")], memory=False)
        for text in ("海面很平。", "纜繩輕輕晃。"):
            self.assertFalse(any(SEC_LISTED in one for one in self.asked(w, "bob", text)))


if __name__ == "__main__":
    unittest.main()
