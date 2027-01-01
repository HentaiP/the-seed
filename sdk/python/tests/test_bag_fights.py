#!/usr/bin/env python3
"""A world that keeps count (`items.yaml`) and has foes (`foes.json`): what a player holds in a fight is of their bag, what a foe leaves comes to
it once, a turn that fights deals in nothing, and a trade goes the way of the flag it was planned with.

    python sdk/python/tests/test_bag_fights.py
"""

from __future__ import annotations

import json
import sys
import unittest
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from threading import Event
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_bag import BUY, OIL, SELL, BagCase, deal, section, shop  # noqa: E402
from test_fights import CRAB, CRABS, QUEST, tells  # noqa: E402
from test_known_npcs import KEEPER  # noqa: E402
from test_shared_world import plan, script  # noqa: E402

from theseed.core.sections import SEC_BAG, SEC_DEALT, SEC_FIGHT, SEC_TRADES  # noqa: E402
from theseed.llm import FakeDecision, FakeText, ModelSet, NoRoom  # noqa: E402
from theseed.pack import audit  # noqa: E402
from theseed.pack.trades import MOVE_WORDS  # noqa: E402
from theseed.session import fighting  # noqa: E402
from theseed.session.engine import SessionHalted  # noqa: E402
from theseed.session.fight_prose import HOLDS, LINES  # noqa: E402
from theseed.session.gate import OWN_BEAT, UNDONE_BEAT  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.world import combat  # noqa: E402
from theseed.world.bag import check_bag, settle, told  # noqa: E402
from theseed.world.combat import FELL, WON  # noqa: E402

THINGS = {"claw": {"name": "蟹螯", "unit": "隻", "most": 3}, "sword": {"name": "短劍", "unit": "把", "weapon": 20}, "spear": {"name": "長槍", "unit": "把", "weapon": 35},
          "lamp": {"name": "貝殼燈", "unit": "盞", "most": 1}, "oil": {"name": "燈油", "unit": "瓶", "most": 3}}
LEFT = {"id": "crab_left", "name": "石蟹身上的東西", "foe": "crab", "gets": {"money": 5, "claw": 1}}
SOME = {**LEFT, "gets": {"money": [3, 7], "claw": [0, 2]}}
SELDOM = {**LEFT, "gets": {"money": 5, "claw": {"count": 1, "one_in": 4, "once": True}}}
INN = {**OIL, "id": "inn", "name": "住一晚", "gives": {"money": 9}, "gets": {}, "daily": 1, "rests": True}
del INN["gets"]
PRIZE = {"id": "crab_prize", "name": "清出石階的謝禮", "flag": "crab_beaten", "gets": {"money": 50}}
SWORD = {**BUY, "id": "buy_sword", "name": "買短劍", "trigger": "玩家說定要買短劍", "gives": {"money": 100}, "gets": {"sword": 1}}


class Says(FakeText):
    """`script`, in which an exception is what a call comes to."""

    def __init__(self, *replies):
        super().__init__([])
        self.entries = [{"reply": reply} for reply in replies]

    def chat_json(self, *args, **more):
        if self.entries and isinstance(failure := self.entries[0]["reply"], Exception):
            self.calls.append({})
            self.entries.pop(0)
            raise failure
        return super().chat_json(*args, **more)


class Silent(FakeDecision):
    def evaluate(self, state, questions):
        raise TimeoutError()


def told_as(*texts, seen="石蟹壓低身子，又張開大螯，晃了一下。") -> list:
    return [entry["reply"] for entry in tells(*texts, seen=seen).entries]


class FightingBagCase(BagCase):
    trades = [SWORD, OIL, LEFT]
    foes = CRABS

    def stock_up(self, trades=None, items=None, carries=None, zone_b=None, **changed) -> None:
        super().stock_up(trades, THINGS if items is None else items, {"money": 400, "sword": 1} if carries is None else carries, zone_b, **changed)
        zone = self.pack / "zones/zone-a"
        (zone / "foes.json").write_text(json.dumps(self.foes, ensure_ascii=False), "utf-8")
        (zone / "quests/crab.md").write_text(QUEST, "utf-8")

    def told(self) -> tuple[int, str]:
        report = audit(self.pack, strict=True)
        return report.code, report.text

    def round(self, w, who: str, line: str, **more):
        """A turn of a fight in a shared world, told by the engine."""
        return w.act(who, line, None, aside="engine", **more)

    def beat(self, act) -> list:
        """A fight that is won, told by the engine: its turns. (`act` plays a line.)"""
        out = [act("攻擊石蟹")]
        while out[-1].fight["end"] is None:
            out.append(act("防守" if out[-1].fight["now"]["coming"] and "壓低" in out[-1].fight["now"]["coming"] else "重擊"))
            self.assertLess(len(out), 40)
        self.assertEqual(out[-1].fight["end"], WON)
        return out


class PackTests(FightingBagCase):
    def test_what_is_wrong_with_what_a_foe_leaves_is_said(self):
        self.assertEqual(self.told()[0], 0, self.told()[1])
        for changed, said in (({"foe": "whale"}, "foe: 'whale' is not a foe of this zone"), ({"foe": "a b"}, "foe must be the id of a foe"), ({"gives": {"oil": 1}}, "gives have no place in it"),
                              ({"once": True}, "once have no place in it"), ({"stock": 3}, "stock have no place in it"), ({"flag": "crab_beaten"}, "foe have no place in it"),
                              ({"trigger": "打倒"}, "trigger have no place in it"), ({"daily": 0}, "daily must be a whole number"), ({"gets": {"whale": 1}}, "'whale' is not an item")):
            with self.subTest(changed):
                self.stock_up([OIL, {**LEFT, **changed}])
                code, text = self.told()
                self.assertEqual(code, 1, text)
                self.assertIn(said, text)
        self.stock_up([OIL, LEFT, {**LEFT, "id": "more"}])
        self.assertIn("'crab' leaves crab_left already; one foe, one trade", self.told()[1])
        self.stock_up([OIL, {key: value for key, value in LEFT.items() if key != "gets"}])
        self.assertIn("gets (what they are given)", self.told()[1])
        self.stock_up([OIL])
        self.everywhere({**LEFT})
        self.assertIn("foe are of one: write such a trade in that zone's trades.yaml", self.told()[1])

    def test_a_win_may_not_ask_for_a_thing(self):
        """Whoever has none of it could never win: the last round would be refused for ever."""
        self.stock_up([OIL, {**PRIZE, "gives": {"oil": 1}}])
        code, text = self.told()
        self.assertEqual(code, 1, text)
        self.assertIn("is set by beating 'crab' (foes.json, wins), and a fight that is won takes nothing", text)

    def test_what_a_foe_leaves_again_and_again_is_no_gift_and_pays_for_no_way_round(self):
        self.stock_up([OIL, LEFT, {**SELL, "id": "sell_claw", "gives": {"claw": 1}, "gets": {"money": 9}}])
        code, text = self.told()
        self.assertEqual((code, "again and again" in text, "in turn" in text, "has more" in text), (0, False, False, False), text)


    def test_a_range_is_of_a_foe_alone_and_never_of_nothing(self):
        self.stock_up([OIL, SOME, {**SELL, "id": "sell_claw", "gives": {"claw": 1}, "gets": {"money": 9}}])
        self.assertEqual(self.told()[0], 0, self.told()[1])
        for gets, said in (({"money": [7, 3]}, "crab_left: gets.'money': must be a whole number, or [fewest, most]"), ({"money": [3, 3]}, "or [fewest, most]"), ({"money": [3]}, "or [fewest, most]"),
                           ({"money": [-1, 3]}, "or [fewest, most]"), ({"money": [1.5, 3]}, "or [fewest, most]"), ({"money": [True, 3]}, "or [fewest, most]"), ({"money": ["1", "3"]}, "or [fewest, most]"),
                           ({"money": [0, 3], "claw": [0, 2]}, "there may be nothing at all"), ({"money": [0, 3]}, "there may be nothing at all"),
                           ({"money": 1, "claw": [0, 4]}, "4 of 'claw', and nobody has more than 3 (most)"), ({"money": [1, 10 ** 12]}, "must be a whole number of at least 1 and at most")):
            with self.subTest(gets):
                self.stock_up([OIL, {**LEFT, "gets": gets}])
                code, text = self.told()
                self.assertEqual(code, 1, text)
                self.assertIn(said, text)
        for other in ({**OIL, "gets": {"oil": [1, 2]}}, {**PRIZE, "gets": {"money": [1, 2]}}, {**OIL, "gives": {"money": [1, 2]}},
                      {"id": "pick", "name": "撿燈油", "trigger": "玩家撿起一瓶燈油", "gets": {"oil": [1, 2]}, "daily": 2}):
            with self.subTest(other["id"]):
                self.stock_up([LEFT, other])
                code, text = self.told()
                self.assertEqual(code, 1, text)
                self.assertIn("([fewest, most] is for what a foe leaves)", text)


    def test_what_is_seldom_or_there_once_is_of_a_foe_alone_and_beside_something_certain(self):
        self.stock_up([OIL, SELDOM])
        self.assertEqual(self.told()[0], 0, self.told()[1])
        for gets, said in (({"money": 5, "claw": {"one_in": 1}}, "one_in must be a whole number from 2 to 10000"), ({"money": 5, "claw": {"one_in": 2.5}}, "one_in must be"),
                           ({"money": 5, "claw": {"once": 1}}, "once must be true or false"), ({"money": 5, "claw": {"count": 0}}, "must be a whole number of at least 1"),
                           ({"money": 5, "claw": {"count": [0, 2], "first": 1}}, "first is true beside a count of [0, most]"), ({"money": 5, "claw": {"count": [1, 2], "first": True}}, "first is true"),
                           ({"money": 5, "claw": {"count": 1, "first": True}}, "first is true"), ({"money": 5, "claw": {"count": [0, 2], "first": True, "one_in": 3}}, "first is true"),
                           ({"money": 5, "claw": {"first": True}}, "first is true"), ({"money": [0, 5], "claw": {"count": [0, 2], "first": True}}, "there may be nothing at all"),
                           ({"money": 5, "claw": {"often": 3}}, "often"), ({"claw": {"one_in": 4}}, "there may be nothing at all"),
                           ({"money": [0, 5], "claw": {"once": True}}, "there may be nothing at all"), ({"money": 5, "claw": {"count": 9}}, "nobody has more than 3 (most)")):
            with self.subTest(gets):
                self.stock_up([OIL, {**LEFT, "gets": gets}])
                code, text = self.told()
                self.assertEqual(code, 1, text)
                self.assertIn(said, text)
        self.stock_up([LEFT, {**OIL, "gets": {"oil": {"count": 1, "one_in": 3}}}])
        self.assertEqual(self.told()[0], 1)

    def test_a_night_at_an_inn_says_how_often(self):
        self.stock_up([LEFT, OIL, INN])
        self.assertEqual(self.told()[0], 0, self.told()[1])
        for trades, said in (([{key: value for key, value in INN.items() if key != "daily"}], "rests is a night at an inn"), ([{**INN, "rests": 1}], "rests must be true or false"),
                             ([{**PRIZE, "rests": True}], "rests have no place in it")):
            with self.subTest(said):
                self.stock_up(trades)
                self.assertIn(said, self.told()[1])


class LootTests(FightingBagCase):
    def test_what_is_seldom_comes_so_often_and_what_is_there_once_comes_once(self):
        self.stock_up([OIL, SELDOM])
        world = self.session().world
        met = 0
        for seed in range(8000):
            world.beaten, world.beaten_by = "crab", seed
            dealt, why = settle(world, None, (), ())
            self.assertEqual((why, settle(world, None, (), ())[0], dealt.got["money"]), (None, dealt, 5))
            met += "claw" in dealt.got
            self.assertEqual(dealt.bag["once"], ["zone-a/crab_left:claw"] * ("claw" in dealt.got))
        self.assertAlmostEqual(met / 8000, 1 / 4, delta=0.02)
        seed = next(n for n in range(99) if not combat.roll(n, 0, "odds claw", 4))
        world.beaten_by = seed
        world._bag = settle(world, None, (), ())[0].bag
        check_bag(world.bag)
        self.assertEqual(world.bag["items"]["claw"], 1)
        world._bag = {**world.bag, "items": {}}                                  # (whatever became of it)
        self.assertEqual(settle(world, None, (), ())[0].got, {"money": 5})

    def test_the_first_time_there_is_one_and_after_that_it_is_thrown_as_ever(self):
        some = {"money": 5, "claw": [0, 2]}
        seen = {}
        for first in (True, False):
            self.stock_up([OIL, {**LEFT, "gets": {**some, "claw": {"count": [0, 2], "first": True}} if first else some}])
            self.assertEqual(self.told()[0], 0, self.told()[1])
            world = self.session().world
            for once in ((), ("*/first:claw",)) if first else ((),):
                world._bag = {"money": 0, "items": {}, "once": list(once)}
                seen[first, once] = []
                for seed in range(900):
                    world.beaten, world.beaten_by = "crab", seed
                    dealt, why = settle(world, None, (), ())
                    self.assertEqual((why, settle(world, None, (), ())[0]), (None, dealt))
                    seen[first, once].append(dealt.got.get("claw", 0))
                    self.assertEqual(dealt.bag["once"], ["*/first:claw"] if first else [])
                    check_bag(dealt.bag)
        self.assertEqual({n: seen[True, ()].count(n) > 390 for n in set(seen[True, ()])}, {1: True, 2: True})
        self.assertEqual(seen[True, ("*/first:claw",)], seen[False, ()])                 # (the very same throws)
        self.assertEqual(set(seen[False, ()]), {0, 1, 2})
        self.stock_up([OIL, {**LEFT, "gets": {**some, "claw": {"count": [0, 2], "first": True}}}])
        world = self.session().world
        world.beaten, world.beaten_by = "crab", 1
        world._bag = {"money": 0, "items": {"claw": 3}, "once": []}
        self.assertEqual(settle(world, None, (), ())[0].bag["once"], [])                 # (no room: it is still to come)

    def test_what_there_was_no_room_for_may_still_come(self):
        self.stock_up([OIL, {**LEFT, "gets": {"money": 5, "claw": {"count": 1, "once": True}}}])
        world = self.session().world
        world.beaten, world._bag = "crab", {**world.bag, "items": {"claw": 3}}
        full = settle(world, None, (), ())[0]
        self.assertEqual((full.got, full.left, full.bag["once"]), ({"money": 5}, {"claw": 1}, []))
        world._bag = {**full.bag, "items": {}}
        self.assertEqual(settle(world, None, (), ())[0].bag["once"], ["zone-a/crab_left:claw"])

    def test_how_many_is_thrown_for_the_fight_each_as_likely_and_none_is_not_spoken_of(self):
        self.stock_up([OIL, SOME])
        world = self.session().world
        met = Counter()
        for seed in range(6000):
            world.beaten, world.beaten_by = "crab", seed
            dealt, why = settle(world, None, (), ())
            self.assertIsNone(why)
            self.assertEqual(settle(world, None, (), ())[0], dealt)          # (asked again)
            met[dealt.got["money"], dealt.got.get("claw", 0)] += 1
            self.assertEqual("蟹螯" in told(dealt, world.zone)["got"], "claw" in dealt.got)
            self.assertNotIn(0, dealt.got.values())
        self.assertEqual(set(met), {(money, claws) for money in range(3, 8) for claws in range(3)})
        self.assertTrue(all(300 < n < 500 for n in met.values()), met)       # 400 of each of the fifteen
        self.assertAlmostEqual(sum(money * n for (money, _), n in met.items()) / 6000, 5, delta=0.1)
        self.assertAlmostEqual(sum(claws * n for (_, claws), n in met.items()) / 6000, 1, delta=0.05)

    def test_the_writer_the_player_and_the_bag_have_the_number_that_was_thrown(self):
        self.stock_up([OIL, SOME])
        for claws in (0, 2):
            with self.subTest(claws):
                seed = next(n for n in range(99) if combat.roll(n, 0, "left claw", 3) == claws)
                money = 3 + combat.roll(seed, 0, "left money", 5)
                got = f"{money} Shell" + (f"、蟹螯 {claws} 隻" if claws else "")
                s = self.session(models=tells(*("你揮了一下。" for _ in range(40)), seen="石蟹翻過去，慢慢縮回水裡。"))
                s.fight_seed = lambda seed=seed: seed
                last = self.beat(s.act)[-1]
                self.assertEqual((last.trade, self.has(s.world)), ({"gave": "", "got": got}, (400 + money, {**({"claw": claws} if claws else {}), "sword": 1})))
                self.assertIn(f"✅ 成交：拿到 {got}", last.notes)
                asked = s.llm.calls[-1]["messages"][-1]["content"]
                self.assertEqual(section(asked, SEC_FIGHT)["玩家得到"], f"{got}（已經在他的背包裡）")
                if not claws:
                    self.assertNotIn("蟹螯", json.dumps(s.llm.calls[-1]["messages"], ensure_ascii=False) + "".join(last.notes))

    def test_the_round_that_is_played_again_throws_the_same_also_after_a_stop(self):
        self.stock_up([OIL, {**LEFT, "gets": {"money": [1, 100_000]}}])
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        w.fight_written = "none"
        turn, seen = self.round(w, "alice", "攻擊石蟹"), []
        look = lambda mark, written: seen.append(written.trade) or "拿回去了"                       # noqa: E731
        while True:
            line = "防守" if turn.fight["now"]["coming"] and "壓低" in turn.fight["now"]["coming"] else "重擊"
            for _ in range(3):
                self.assertFalse(self.round(w, "alice", line, commit_check=look).committed)
            if seen[-1] is not None:
                break
            turn = self.round(w, "alice", line)
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(again.close)
        again.fight_written = "none"
        self.assertEqual([self.round(again, "alice", line).trade], seen[-1:])
        self.assertEqual(seen[-3:], seen[-1:] * 3)
        self.assertEqual(f"{self.has(again.players['alice'])[0] - 400} Shell", seen[-1]["got"])

    def test_resume_during_a_win_keeps_the_loot_out_of_the_next_turn(self):
        s = self.session(models=tells(*(["你揮了一下。"] * 40)))
        s.fight_seed = lambda: 42
        start = s.world.snapshot()
        waiting, release = Event(), Event()
        chat = s.llm.chat_json

        def ask(*args, **kw):
            if s.world.winning:
                waiting.set()
                self.assertTrue(release.wait(5))
            return chat(*args, **kw)

        s.llm.chat_json = ask
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(self.beat, s.act)
            try:
                self.assertTrue(waiting.wait(5))
                s.resume(start, 0)
                s.llm = Says({**plan("看看海"), "trade": []}, shop("海風吹過堤面。", ()))
                turn = s.act("我看看海。")
                self.assertTrue(turn.committed, turn.notes)
            finally:
                release.set()
            with self.assertRaises(SessionHalted):
                old.result(5)
        self.assertIsNone(turn.trade)
        self.assertEqual(self.has(s.world), (400, {"sword": 1}))

    def test_an_overlapping_win_cannot_collect_twice(self):
        s = self.session(models=tells(*(["你揮了一下。"] * 40)))
        s.fight_seed = lambda: 42
        self.beat(s.act)
        chat = s.llm.chat_json
        waiting, release = Event(), Event()

        def ask(*args, **kw):
            if s.world.winning and not waiting.is_set():
                waiting.set()
                release.wait(5)
            return chat(*args, **kw)

        s.llm.chat_json = ask
        with ThreadPoolExecutor(1) as pool:
            old = pool.submit(self.beat, s.act)
            try:
                self.assertTrue(waiting.wait(5))
                self.assertEqual(s.act("重擊").fight["end"], WON)
            finally:
                release.set()
            with self.assertRaises(SessionHalted):
                old.result(5)
        self.assertEqual(self.has(s.world), (410, {"sword": 1, "claw": 2}))

    def test_preview_during_a_win_leaves_both_the_first_and_later_rewards(self):
        for threaded in (False, True):
            with self.subTest(threaded=threaded), ThreadPoolExecutor(1) as pool:
                s = self.session(models=tells(*(["你揮了一下。"] * 40)))
                s.fight_seed = lambda: 42
                chat = s.llm.chat_json
                seen = []

                def ask(*args, **kw):
                    if s.world.winning:
                        if threaded:
                            pool.submit(s.preview, "防守").result(3)
                        else:
                            s.preview("防守")
                        seen.append(s.world.winning)
                    return chat(*args, **kw)

                s.llm.chat_json = ask
                for n in (1, 2):
                    self.beat(s.act)
                    self.assertEqual(seen, ["crab_beaten"] * n)
                    self.assertEqual(self.has(s.world), (400 + 5 * n, {"claw": n, "sword": 1}))

    def test_what_a_foe_leaves_is_there_as_the_fight_is_won_and_once(self):
        s = self.session()
        s.fight_written = "none"
        turns = self.beat(s.act)
        self.assertEqual([turn.trade for turn in turns[:-1]], [None] * (len(turns) - 1))
        self.assertEqual((turns[-1].trade, turns[-1].no_trade, self.has(s.world)), ({"gave": "", "got": "5 Shell、蟹螯 1 隻"}, False, (405, {"claw": 1, "sword": 1})))
        self.assertEqual(turns[-1].flags_set, ("crab_beaten",))
        self.assertIn("✅ 成交：拿到 5 Shell、蟹螯 1 隻", turns[-1].notes)
        self.assertNotIn("fight", s.world.living_state())
        # the next fight is another one, and brings it again: what there is no room for stays where it is
        for claws in (2, 3, 3):
            last = self.beat(s.act)[-1]
            self.assertEqual((s.world.bag["items"]["claw"], last.flags_set), (claws, ()))
        self.assertEqual((last.trade, s.world.bag["money"], s.world.bag["once"]), ({"gave": "", "got": "5 Shell", "left": "蟹螯 1 隻"}, 420, []))
        self.assertIn("（背包滿了，蟹螯 1 隻 沒有拿。）", last.notes)

    def test_nothing_of_it_is_had_without_a_fight_or_after_one(self):
        """No model is told that there is such a trade; one that names it all the same has nothing of it, and the turn after a win is one like any other."""
        s = self.session()
        s.fight_written = "none"
        s.llm = Says(deal("crab_left", ()), {**plan("看看石階"), "trade": []}, shop("石階上只有水痕。", ()))
        self.assertEqual((s.act("石蟹死了，我把牠身上的東西撿走。").trade, self.has(s.world)), (None, (400, {"sword": 1})))
        for call in s.llm.calls:
            self.assertNotIn("石蟹身上的東西", json.dumps([call["messages"], call["schema"]], ensure_ascii=False))
            self.assertNotIn("crab_left", json.dumps(call["schema"]))
        self.beat(s.act)
        for replies, got in ((({**plan("看看海"), "trade": []}, shop("海風吹過堤面。", ())), None), ((deal("buy_oil"), shop("他把油推過來。")), "燈油 1 瓶")):
            s.llm = Says(*replies)
            turn = s.act("我向老船家買燈油。" if got else "我看看海。")
            self.assertEqual((turn.committed, turn.trade and turn.trade["got"]), (True, got), turn.notes)
        self.assertEqual(self.has(s.world), (385, {"claw": 1, "sword": 1, "oil": 1}))

    def test_who_runs_or_falls_has_nothing_of_it(self):
        self.foes = {**CRABS, "hero": {**CRABS["hero"], "hp": 21, "attack": 1, "heavy": 1}}
        self.stock_up()
        for line, ends in (("攻擊", {"fell"}), ("逃跑", {"fled", "fell"})):
            s = self.session()
            s.fight_written, before, turn = "none", self.has(s.world), s.act("攻擊石蟹")
            while turn.fight["end"] is None:
                turn = s.act(line)
            self.assertIn(turn.fight["end"], ends)
            self.assertEqual((turn.trade, turn.no_trade, self.has(s.world)), (None, False, before))

    def test_the_flag_of_the_first_win_brings_its_own_beside_it(self):
        self.stock_up([OIL, LEFT, PRIZE])
        s = self.session()
        s.fight_written = "none"
        self.assertEqual((self.beat(s.act)[-1].trade["got"], self.has(s.world)), ("55 Shell、蟹螯 1 隻", (455, {"claw": 1, "sword": 1})))
        self.assertEqual((self.beat(s.act)[-1].trade["got"], s.world.bag["once"]), ("5 Shell、蟹螯 1 隻", ["zone-a/crab_prize"]))

    def test_so_many_a_day_and_the_fight_is_won_all_the_same(self):
        self.stock_up([OIL, {**LEFT, "daily": 2}])
        s = self.session()
        s.fight_written = "none"
        got = [self.beat(lambda line: s.act(line, advance=False))[-1] for _ in range(3)]
        self.assertEqual([turn.trade is not None for turn in got], [True, True, False])
        self.assertTrue(got[-1].committed and not got[-1].no_trade)
        s.advance(1440)
        self.assertIsNotNone(self.beat(s.act)[-1].trade)

    def test_the_writer_of_the_last_round_is_told_what_is_left_and_of_no_dealing(self):
        s = self.session(models=tells(*("你揮了一下。" for _ in range(40)), seen="石蟹翻過去，慢慢縮回水裡。"))
        self.beat(s.act)
        asked = s.llm.calls[-1]["messages"][-1]["content"]
        self.assertEqual(section(asked, SEC_FIGHT)["玩家得到"], "5 Shell、蟹螯 1 隻（已經在他的背包裡）")
        for call in s.llm.calls:
            text = call["messages"][-1]["content"]
            self.assertFalse([head for head in (SEC_BAG, SEC_TRADES, SEC_DEALT) if head in text])
            self.assertNotIn("沒有錢或東西換手", text)
        self.assertNotIn("玩家得到", s.llm.calls[0]["messages"][-1]["content"])
        s.world._bag = {**s.world.bag, "items": {"claw": 3}}
        s.llm = tells(*("你揮了一下。" for _ in range(40)), seen="石蟹翻過去，慢慢縮回水裡。")
        self.beat(s.act)
        board = section(s.llm.calls[-1]["messages"][-1]["content"], SEC_FIGHT)
        self.assertEqual((board["玩家得到"], board["背包滿了沒有拿"]), ("5 Shell（已經在他的背包裡）", "蟹螯 1 隻（留在原處，不要寫他拿走）"))

    def test_a_round_that_was_taken_back_brings_it_once(self):
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        w.fight_written = "none"
        self.round(w, "alice", "攻擊石蟹")
        while True:
            state = json.dumps(w.players["alice"].living, sort_keys=True)
            refused = self.round(w, "alice", "重擊", commit_check=lambda mark: "拿回去了")
            self.assertFalse(refused.committed)
            self.assertEqual(json.dumps(w.players["alice"].living, sort_keys=True), state)     # (not a coin of it, and the fight as it was)
            turn = self.round(w, "alice", "重擊")
            if turn.fight["end"] is not None:
                break
        won = turn.fight["end"] == WON
        self.assertEqual(self.has(w.players["alice"]), (405, {"claw": 1, "sword": 1}) if won else (400, {"sword": 1}))
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(again.close)
        self.assertEqual(self.has(again.players["alice"]), (405, {"claw": 1, "sword": 1}) if won else (400, {"sword": 1}))

    def test_a_game_of_one_that_goes_back_to_its_save_has_the_fight_and_the_bag_of_then(self):
        s = self.session()
        s.fight_written = "none"
        s.act("攻擊石蟹")
        s.act("防守")
        kept, fight, lately = s.kept(), json.loads(json.dumps(s.world.fight)), list(s.told_lately)
        while s.act("重擊").fight["end"] is None:
            pass
        self.assertNotEqual((self.has(s.world), s.told_lately), ((400, {"sword": 1}), lately))
        s.go_back(kept)
        self.assertEqual((self.has(s.world), s.world.fight, s.told_lately, s.world.beaten), ((400, {"sword": 1}), fight, lately, None))

    def test_who_wins_after_another_set_the_flag_is_told_of_what_is_theirs_alone(self):
        """The flag is the world's, and somebody else sets it while the last blow is told: it is won, and the flag brings nothing."""
        quest = self.pack / "zones/zone-a/quests/crab.md"
        self.stock_up([OIL, LEFT, PRIZE])
        quest.write_text(QUEST.replace("crab_beaten: {}", 'crab_beaten: {scope: "world"}'), "utf-8")
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")))
        w.fight_written = "none"
        for pid in ("alice", "bob"):
            self.round(w, pid, "攻擊石蟹")
            for _ in range(20):
                fight = w.players[pid].living.get("fight")
                if fight is None or fight["foes"][0] <= 40 and not fight["open"]:
                    break
                self.round(w, pid, "防守" if fight["next"] == "ram" and not fight["open"] else "攻擊")
            self.assertIn("fight", w.players[pid].living)
        inner, first = type(w)._zone_for, []

        def overtaken(self_, state, layer, txn):
            world = inner(self_, state, layer, txn)
            if txn is not None and state.player_id == "alice" and not first:
                first.append(1)
                while "fight" in w.players["bob"].living:          # (bob ends his between alice's reading of the world and her commit)
                    first.append(self.round(w, "bob", "重擊"))
            return world
        with mock.patch.object(type(w), "_zone_for", overtaken):
            turn = self.round(w, "alice", "重擊")
        self.assertEqual((first[-1].fight["end"], first[-1].trade["got"], first[-1].flags_set), (WON, "55 Shell、蟹螯 1 隻", ("crab_beaten",)))
        self.assertEqual((turn.fight["end"], turn.trade["got"], turn.flags_set), (WON, "5 Shell、蟹螯 1 隻", ()))
        self.assertEqual(self.has(w.players["alice"]), (405, {"claw": 1, "sword": 1}))


class WeaponTests(FightingBagCase):
    def test_a_weapon_alias_selects_the_named_weapon_over_a_stronger_one(self):
        self.stock_up(items={**THINGS, "sword": {**THINGS["sword"], "aliases": ["青鋒"]}}, carries={"sword": 1, "spear": 1})
        world = self.session().world
        line = "我用青鋒攻擊石蟹"
        self.assertIsNotNone(fighting.begins(world, line))
        self.assertEqual(fighting.fighter(world, line).wields, "一把短劍")

    def test_what_is_held_is_of_the_bag_and_adds_to_every_blow(self):
        """attack 40 and heavy 70 are of empty hands: a sword of 20 makes them 60 and 105."""
        for items, line, attack, heavy, wields in (({"sword": 1}, "攻擊", 60, 105, "一把短劍"), ({}, "攻擊", 40, 70, ""), ({"sword": 1, "spear": 1}, "攻擊", 75, 131, "一把長槍"),
                                                   ({"sword": 1, "spear": 1}, "我用短劍攻擊", 60, 105, "一把短劍"), ({"claw": 2}, "我舉起短劍攻擊", 40, 70, "")):
            with self.subTest(items=items, line=line):
                world = self.session().world
                world._bag = {"money": 1, "items": items, "once": []}
                hero = fighting.fighter(world, line)
                self.assertEqual((hero.attack, hero.heavy, hero.wields, hero.hp, hero.defense), (attack, heavy, wields, 200, 0))

    def test_the_blow_is_the_heavier_for_it_in_the_very_fight(self):
        dealt = {}
        for name, items in (("bare", {}), ("sword", {"sword": 1})):
            for move in ("攻擊", "重擊"):
                s = self.session()
                s.fight_seed, s.fight_written, s.world._bag = lambda: 7, "none", {"money": 0, "items": items, "once": []}
                s.act("攻擊石蟹")
                s.act(move)
                dealt[name, move] = 100 - s.world.fight["foes"][0] if s.world.fight else 100
        self.assertEqual([dealt["sword", move] - dealt["bare", move] * 3 // 2 for move in ("攻擊", "重擊")], [1, 0], dealt)     # (one is lost in rounding)

    def test_a_sword_that_is_sold_between_two_fights_is_in_nobodys_hand(self):
        self.stock_up([OIL, LEFT, {**SELL, "id": "sell_sword", "name": "賣短劍", "gives": {"sword": 1}, "gets": {"money": 60}}])
        s = self.session(models=script(*told_as("你拔出短劍。"), deal("sell_sword"), shop("他把劍收進櫃子，數了錢。"), *told_as("你握緊拳頭。")))
        s.fight_written = "ends"
        s.act("攻擊石蟹")
        self.assertEqual(section(s.llm.calls[0]["messages"][-1]["content"], SEC_FIGHT)["玩家拿著"], "一把短劍")
        s.world.fight = None
        s.act("我把短劍賣給老船家。")
        s.act("攻擊石蟹")
        asked = s.llm.calls[-1]["messages"][-1]["content"]
        self.assertEqual(section(asked, SEC_FIGHT)["玩家拿著"], "什麼也沒有，空手")
        self.assertIn("玩家空著手，不寫他拿著或拔出武器。", asked)
        self.assertNotIn("不寫他空手或找不到武器", asked)

    def test_empty_hands_are_told_with_no_sentence_of_what_is_held(self):
        crab = {**CRAB, "hp": 900, "lines": {"strike": ["你的劍劃過蟹殼。"], "rush_in": ["你挺劍就刺。"], "heavy": ["你雙手舉劍劈下。"]}}
        self.foes = {**CRABS, "hero": {**CRABS["hero"], "hp": 4000}, "foes": [crab]}
        self.stock_up()
        for items, held in (({}, False), ({"sword": 1}, True)):
            s = self.session()
            s.fight_written, s.world._bag = "none", {"money": 0, "items": items, "once": []}
            s.act("攻擊石蟹")
            told = "".join(s.act("攻擊").text.split("〔")[0] for _ in range(6))
            self.assertEqual(HOLDS.search(told) is not None, held, told)
        self.assertFalse([line for lines in LINES.values() for line in lines if HOLDS.search(line)])

    def test_a_pack_whose_things_are_no_weapons_leaves_the_fight_as_its_author_wrote_it(self):
        self.stock_up(items={key: {name: some for name, some in item.items() if name != "weapon"} for key, item in THINGS.items()})
        world = self.session().world
        self.assertIs(fighting.fighter(world, "我用長槍攻擊"), world.hero)
        self.assertEqual(world.hero.wields, "一把短劍")

    def test_whether_a_model_is_asked_is_judged_with_the_same_weapon(self):
        """A shared world says beforehand whether a round is one a writer tells: by the blow as it is going to fall."""
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        w.fight_written = "ends"
        w.act("alice", "攻擊石蟹", tells("你拔出短劍。"))
        said = []
        while "fight" in w.players["alice"].living:
            said.append(w.fight_turn(w.players["alice"], "重擊"))
            turn = w.act("alice", "重擊", tells("你劈了下去。", seen="石蟹翻過去，慢慢縮回水裡。"))
            self.assertEqual(said[-1] == "model", turn.fight["end"] is not None)
        self.assertEqual(turn.fight["end"], WON)


GEAR = {**THINGS, "coat": {"name": "皮外套", "unit": "件", "armor": 30, "part": "body"}, "mail": {"name": "青銅鎧", "unit": "副", "armor": 90, "part": "body"},
        "shield": {"name": "小圓盾", "unit": "面", "armor": 20, "part": "shield"}, "ring": {"name": "戒指", "unit": "枚", "armor": 5},
        "potion": {"name": "回復藥水", "unit": "瓶", "most": 9, "aliases": ["藥水"], "heals": 80}, "broth": {"name": "熱湯", "unit": "碗", "heals": 30},
        "antidote": {"name": "解毒藥水", "unit": "瓶"}}


class GearCase(FightingBagCase):
    def stock_up(self, trades=None, items=None, *args, **more):
        super().stock_up(trades, GEAR if items is None else items, *args, **more)


class ArmorTests(GearCase):
    def test_what_is_in_the_bag_is_worn_the_best_of_each_part(self):
        for items, defense, wears in (({}, 0, ""), ({"claw": 3, "potion": 1}, 0, ""), ({"coat": 1}, 30, "皮外套"), ({"coat": 9}, 30, "皮外套"), ({"coat": 1, "mail": 1}, 90, "青銅鎧"),
                                      ({"shield": 1, "mail": 1, "coat": 1}, 110, "青銅鎧、小圓盾"), ({"ring": 1, "shield": 1}, 25, "小圓盾、戒指")):
            with self.subTest(items):
                world = self.session().world
                world._bag = {"money": 1, "items": items, "once": []}
                hero = fighting.fighter(world, "攻擊")
                self.assertEqual((hero.defense, hero.wears, hero.attack), (defense, wears, 40))

    def test_it_adds_to_what_the_author_wrote_and_needs_no_weapon_among_the_things(self):
        self.foes = {**CRABS, "hero": {**CRABS["hero"], "defense": 7}}
        self.stock_up(items={key: {name: some for name, some in item.items() if name != "weapon"} for key, item in GEAR.items()}, carries={"coat": 1})
        world = self.session().world
        hero = fighting.fighter(world, "攻擊")
        self.assertEqual((hero.defense, hero.wields, hero.attack), (37, "一把短劍", 40))
        world._bag = {"money": 0, "items": {"potion": 1}, "once": []}
        self.assertIs(fighting.fighter(world, "攻擊"), world.hero)

    def test_a_weapon_for_both_hands_leaves_none_for_a_shield_in_the_round_it_is_used(self):
        self.stock_up(items={**GEAR, "spear": {**GEAR["spear"], "hands": 2}})
        world = self.session().world
        world._bag = {"money": 1, "items": {"spear": 1, "sword": 1, "coat": 1, "shield": 1}, "once": []}
        for line, wields, defense, wears in (("攻擊", "一把長槍", 30, "皮外套"), ("我用短劍攻擊", "一把短劍", 50, "皮外套、小圓盾"), ("防守", "一把長槍", 30, "皮外套")):
            hero = fighting.fighter(world, line)
            self.assertEqual((hero.wields, hero.defense, hero.wears), (wields, defense, wears))

    def test_the_very_blow_is_the_lighter_for_it_and_both_the_player_and_the_writer_are_told_what_is_on(self):
        taken = {}
        for name, items in (("bare", {}), ("coat", {"coat": 1}), ("both", {"mail": 1, "shield": 1})):
            s = self.session(models=tells("你擺好架勢。"))
            s.fight_seed, s.world._bag = lambda: 7, {"money": 0, "items": items, "once": []}
            text = s.act("攻擊石蟹").text
            board = section(s.llm.calls[0]["messages"][-1]["content"], SEC_FIGHT)
            self.assertEqual(("護具：" in text, "玩家的護具" in board), (bool(items), bool(items)))
            s.fight_written = "none"
            s.act("攻擊")
            taken[name] = 200 - s.world.fight["hp"]
        self.assertIn("護具：青銅鎧、小圓盾\n", text)
        self.assertEqual(board["玩家的護具"], "青銅鎧、小圓盾")
        stands = 180 + 18 * 2                                                  # (of the crab, level 2)
        self.assertAlmostEqual(taken["coat"], taken["bare"] * stands / (stands + 30), delta=1)
        self.assertAlmostEqual(taken["both"], taken["bare"] * stands / (stands + 110), delta=1)

    def test_what_is_wrong_with_it_is_said(self):
        self.assertEqual(self.told()[0], 0, self.told()[1])
        for key, changed, said in (("coat", {"armor": 0}, "items.coat: armor must be a whole number from 1 to 9999"), ("coat", {"armor": True}, "armor must be a whole number"),
                                   ("coat", {"armor": 10_000}, "armor must be a whole number"), ("potion", {"heals": 0}, "items.potion: heals must be a whole number from 1 to 9999"),
                                   ("potion", {"heals": "80"}, "heals must be a whole number"), ("coat", {"part": "a b"}, "items.coat: part must be a name"),
                                   ("claw", {"part": "body"}, "items.claw: part must be a name, and stand beside armor"),
                                   ("sword", {"hands": 3}, "items.sword: hands must be 1 or 2, and stand beside weapon"), ("coat", {"hands": 2}, "items.coat: hands must be 1 or 2, and stand beside weapon")):
            with self.subTest(changed):
                self.stock_up(items={**GEAR, key: {**GEAR[key], **changed}})
                code, text = self.told()
                self.assertEqual(code, 1, text)
                self.assertIn(said, text)


class DrinkTests(GearCase):
    """A drink of what heals: a bottle less, so much life more, and the round is gone."""

    def hurt(self, items=None, hp=50, **more):
        """A session in a fight, the player with `hp` of 200 left."""
        s = self.session(**more)
        s.fight_seed, s.fight_written, s.world._bag = lambda: 7, "none", {"money": 5, "items": {"potion": 2} if items is None else items, "once": []}
        s.act("攻擊石蟹")
        s.world.fight = {**s.world.fight, "hp": hp}
        return s

    def test_a_drink_gives_back_what_it_heals_takes_one_and_the_foe_strikes_all_the_same(self):
        s = self.hurt()
        turn = s.act("喝回復藥水")
        self.assertIn("你喝了回復藥水，回復 80 血。你受到 ", turn.text)
        taken = int(turn.text.split("你受到 ")[1].split(" ")[0])
        self.assertTrue(54 <= taken <= 66, taken)                              # (its big move, as at anybody who is not on guard)
        self.assertEqual((s.world.fight["hp"], s.world.fight["foes"], s.world.fight["round"], self.has(s.world)), (130 - taken, [100], 2, (5, {"potion": 1})))
        self.assertEqual((turn.trade, turn.no_trade, turn.fight["told_by"]), (None, False, "engine"))
        self.assertEqual(turn.choices[-1], "喝回復藥水（剩 1 瓶）")
        self.assertEqual(turn.fight["now"], fighting.view(s.world))              # (what the turn says is what `/me` says after it)
        last = s.act(turn.choices[-1])                                          # (what is pressed is a line as it stands)
        self.assertEqual((last.choices, self.has(s.world)), (("攻擊", "防守", "重擊", "逃跑"), (5, {})))
        self.assertEqual(s.world.fight["told"]["log"], ["cx", "cx"])
        self.assertEqual(fighting.so_far(s.world.fight), "挨了兩下，喝了兩次藥")

    def test_it_gives_back_no_more_than_was_lost(self):
        with self.assertRaisesRegex(ValueError, "drink with something to drink"):
            combat.play(self.hurt().world.fight, *(lambda w: (w.foes["crab"], w.hero))(self.session().world), combat.DRINK)
        s = self.hurt(hp=190)
        self.assertIn("回復 10 血。", s.act("喝藥水").text)

    def test_a_foe_off_balance_lets_one_drink_in_peace(self):
        s = self.hurt()
        s.act("防守")
        turn = s.act("喝藥水")
        self.assertEqual((s.world.fight["hp"], "你受到" in turn.text), (130, False))

    def test_who_is_felled_after_a_drink_has_drunk_it(self):
        self.foes = {**CRABS, "foes": [{**CRAB, "moves": [{**CRAB["moves"][0], "hit": 900}, CRAB["moves"][1]]}]}
        self.stock_up()
        s = self.hurt()
        turn = s.act("喝藥水")
        self.assertEqual((turn.fight["end"], turn.choices, self.has(s.world)), (FELL, (), (5, {"potion": 1})))

    def test_nothing_is_used_up_by_who_is_whole_or_has_none(self):
        for items, hp, line, code in (({"potion": 1}, 200, "喝回復藥水", "fight_unhurt"), ({}, 50, "喝回復藥水", "fight_no_drink"), ({"broth": 1}, 50, "喝回復藥水", "fight_no_drink"),
                                      ({"potion": 1}, 50, "喝藥", "fight_move"), ({"antidote": 1, "potion": 1}, 50, "喝解毒藥水", "fight_move")):
            with self.subTest(line=line, items=items):
                s = self.hurt(items, hp)
                fight = json.dumps(s.world.fight)
                turn = s.act(line)
                self.assertEqual((turn.committed, turn.reason, self.has(s.world), json.dumps(s.world.fight)), (False, code, (5, items), fight))
                self.assertIn(fighting.NO_ROUND[code], turn.notes[0])

    def test_a_line_that_is_the_drink_and_nothing_else_drinks_and_no_other(self):
        """Mixed orders neither drink nor play another move."""
        s = self.hurt({"broth": 1, "potion": 1})
        for line, drunk in (("喝回復藥水", "potion"), ("喝藥水", "potion"), ("我喝回復藥水。", "potion"), ("我喝一瓶回復藥水！", "potion"), ("喝 回復藥水（剩 1 瓶）", "potion"), ("喝回复药水", "potion"), ("喝熱湯", "broth"),
                            ("喝一碗熱湯～", "broth")):
            with self.subTest(line):
                self.assertEqual((lambda got: (got[0], got[1].id))(fighting.in_fight(s.world, line)), ("drink", drunk))
        for line, did in (("藥水先不喝，攻擊", None), ("喝回復藥水（剩2瓶，先別喝，攻擊）", None), ("喝回復藥水（剩很多瓶）", None), ("喝回復藥水（剩 2 碗）", None), ("喝回復藥水（剩 2 瓶）然後逃跑", None), ("不喝藥水，喝熱湯", None), ("我喝掉藥水，再砍牠", None), ("砍牠一刀，再喝藥水", None), ("防守，然後喝藥水", None), ("退後一步喝藥水", None), ("不喝藥水", None),
                          ("喝藥水？", None), ("喝藥水會好嗎？", None), ("把藥水往牠臉上丟過去", None), ("喝藥水 #heal", None), ("喝\n藥水", None), ("牠喝了藥水", None), ("喝解毒藥水", None), ("喝藥", None), ("回復藥水", None), ("「喝藥水」", None), ("逃跑", "flee")):
            with self.subTest(line):
                self.assertEqual(fighting.in_fight(s.world, line), (did, None, "fight_move"))
        for line in ("藥水先不喝，攻擊", "砍牠一刀，再喝藥水"):
            self.assertFalse(s.act(line).committed)
        self.assertEqual(self.has(s.world), (5, {"broth": 1, "potion": 1}))

    def test_the_whole_name_goes_before_one_with_a_measure_taken_off(self):
        """「一瓶藥水」 is the name of one, and one 「藥水」 of the other: whichever is first in the pack, and whichever the player has."""
        both = {"potion": {"name": "藥水", "unit": "瓶", "heals": 80}, "flask": {"name": "一瓶藥水", "unit": "支", "heals": 30}}
        for order in (("potion", "flask"), ("flask", "potion")):
            self.stock_up(items={**THINGS, **{key: both[key] for key in order}}, trades=[SWORD, OIL, LEFT])
            for items in ({"flask": 2}, {"potion": 2}, {"flask": 2, "potion": 2}):
                s = self.hurt(items)
                button = fighting.choices(s.world)[-1]
                key = next(key for key in order if key in items)
                self.assertEqual(fighting.in_fight(s.world, button)[1].id, key, button)
                self.assertEqual([(got := fighting.in_fight(s.world, line))[1] and got[1].id for line in ("喝一瓶藥水", "喝藥水", "喝一瓶一瓶藥水")],
                                 ["flask" if "flask" in items else None, "potion" if "potion" in items else None, None])

    def test_no_name_of_what_heals_is_a_move_or_a_foe(self):
        """「逃跑」 as an alias of a drink would have it drunk by who runs; and 「喝石蟹湯」 names a crab."""
        for name, more, word in (("逃跑", {}, "逃跑"), ("攻击", {}, "攻擊"), ("石 蟹湯", {}, "石蟹"), ("攻擊藥水", {}, "攻擊"), ("跑", {}, "逃跑"), ("石蟹湯", {}, "石蟹"), ("蟹", {}, "蟹"), ("熱湯", {"aliases": ["大石蟹"]}, "石蟹")):
            with self.subTest(name):
                self.stock_up(items={**GEAR, "broth": {"name": name, "heals": 30, **more}})
                code, text = self.told()
                self.assertEqual(code, 1, text)
                self.assertRegex(text, f"items.broth: '.*' heals, and is drunk by its name: '.*{word}.*' is (a move of a fight|what 'crab' is called)")
        self.stock_up(items={**GEAR, "claw": {"name": "石蟹殼"}})                  # (one that heals nothing is called what it likes)
        self.assertEqual(self.told()[0], 0, self.told()[1])
        self.assertEqual(MOVE_WORDS, tuple(fighting.MOVE_NAMES.values()))

    def test_out_of_a_fight_the_engine_tells_of_every_line_that_speaks_of_drinking_it(self):
        s = self.session()                                                     # (no model at all)
        s.world._bag = {"money": 5, "items": {"potion": 2}, "once": []}
        said = "你沒有受傷，現在不用喝。回復藥水（剩 2 瓶）還在。"
        self.assertEqual(s.act("喝光藥水，攻擊石蟹").reason, "fight_move")
        for line, more in (("喝回復藥水", ""), ("我喝一瓶藥水。", ""), ("我拿出回復藥水，一口喝光", "其他的事請再寫一次。"), ("我喝掉回復藥水，然後跟老船家打招呼", "其他的事請再寫一次。"), ("我不喝藥水", "其他的事請再寫一次。"),
                           ("把回复药水灌下去", "其他的事請再寫一次。"), ("一飲而盡：回復藥水", "其他的事請再寫一次。")):
            turn = s.act(line)
            self.assertEqual((turn.committed, turn.text.split("\n")[0], turn.fight["end"], self.has(s.world), s.world.fight), (True, said + more, "unhurt", (5, {"potion": 2}), None), line)
        for line in ("我把藥水交給老船家", "喝解毒藥水", "喝熱湯", "喝口水", "我把藥水收進衣服口袋", "把藥水放回背包，再使用升降梯", "用掉一瓶藥水"):
            self.assertIsNone(fighting.unhurt(s.world, line), line)

    def test_a_writer_who_tells_of_it_is_told_what_was_drunk_and_no_number(self):
        s = self.hurt(hp=120, models=tells(*("你揮了一下。" for _ in range(9))))
        s.fight_written = "turns"
        s.world.fight = {**s.world.fight, "hp": 60}
        s.act("喝藥水")                                                          # (less than half is left: a turn of the fight)
        board = section(s.llm.calls[-1]["messages"][-1]["content"], SEC_FIGHT)
        self.assertEqual(board["玩家這一下"], "喝下回復藥水，傷好了一些，沒有出手")
        self.assertNotIn("80", json.dumps(board))

    def test_a_drink_that_was_taken_back_is_there_and_one_is_drunk_once(self):
        self.stock_up(carries={"potion": 3})
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        w.fight_written = "none"
        self.round(w, "alice", "攻擊石蟹")
        self.round(w, "alice", "攻擊")
        before = json.dumps(w.players["alice"].living, sort_keys=True)
        self.assertEqual([w.fight_turn(w.players["alice"], line) for line in ("喝藥水", "喝熱湯", "唱歌")], ["engine", "fight_no_drink", "fight_move"])
        self.assertFalse(self.round(w, "alice", "喝藥水", commit_check=lambda mark: "拿回去了").committed)
        self.assertEqual(json.dumps(w.players["alice"].living, sort_keys=True), before)
        self.assertTrue(self.round(w, "alice", "喝藥水").committed)
        after = w.players["alice"].living
        self.assertEqual(self.has(w.players["alice"]), (0, {"potion": 2}))
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(again.close)
        self.assertEqual(again.players["alice"].living, after)
        self.assertEqual(again.fight_of(again.players["alice"])["moves"][-1], "喝回復藥水（剩 2 瓶）")

    def test_a_host_is_told_beforehand_who_tells_of_the_round_as_it_will_be(self):
        self.stock_up(carries={"potion": 3})
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        state = w.players["alice"]
        self.assertEqual([w.fight_turn(state, line) for line in ("喝藥水", "我看看海")], ["engine", None])       # (in no fight: nobody waits for a model to hear that)
        w.enter("alice", "zone-b")
        self.assertEqual([w.fight_turn(w.players["alice"], line) for line in ("喝藥水", "攻擊石蟹")], ["engine", None])       # (nor where there is nobody to fight)
        w.enter("alice", "zone-a")
        self.round(w, "alice", "攻擊石蟹")
        state = w.players["alice"]
        state.living["fight"].update(hp=105, next="pinch")                      # (on guard they would come to have less than half, and not after a drink)
        self.assertEqual([w.fight_turn(state, line) for line in ("喝藥水", "防守")], ["engine", "model"])

    def test_a_trade_that_takes_it_for_nothing_is_refused(self):
        drink = {"id": "drink", "name": "喝藥水", "trigger": "玩家喝掉藥水", "gives": {"potion": 1}}
        for trade, bad in ((drink, True), ({**drink, "npc": SWORD["npc"]}, False), ({**drink, "gets": {"money": 1}}, False), ({**drink, "gives": {"oil": 1}}, False)):
            self.stock_up([SWORD, OIL, LEFT, trade], carries={"potion": 3, "oil": 1, "money": 1})
            code, text = self.told()
            self.assertEqual((code, "drink: 'potion' heals, and is drunk in a fight and nowhere else" in text), (int(bad), bad), text)


class OrderTests(FightingBagCase):
    """A turn fights or deals, and never both: the line that strikes is a turn of a fight, whatever else it says."""

    def test_a_line_that_buys_and_strikes_does_neither(self):
        s = self.session()
        s.fight_written = "none"
        turn = s.act("我買下燈油，然後攻擊石蟹。")
        self.assertEqual((turn.reason, turn.trade, turn.no_trade, self.has(s.world)), ("fight_move", None, False, (400, {"sword": 1})))
        self.assertEqual(s.act("攻擊石蟹").fight["round"], 0)
        refused = s.act("我跟老船家買燈油。")                                 # (no dealing in a fight: it is no move)
        self.assertEqual((refused.committed, refused.reason, self.has(s.world)), (False, "fight_move", (400, {"sword": 1})))

    def test_a_turn_that_deals_beside_a_foe_deals(self):
        s = self.session(models=script(deal("buy_oil"), shop("他把油推過來。")))
        self.assertEqual((s.act("我跟老船家買一瓶燈油。").trade, s.world.fight), ({"gave": "20 Shell", "got": "燈油 1 瓶"}, None))

    def test_no_word_of_a_fight_is_taken_for_dealing(self):
        s = self.session()
        s.fight_written = "none"
        s.act("攻擊石蟹")
        for line in ("我給牠一劍，攻擊", "我把短劍換到左手，攻擊", "防守，等牠付出代價"):
            if s.world.fighting() is None:
                break
            self.assertFalse(s.act(line).no_trade, line)


class PlanTests(FightingBagCase):
    """A trade that was planned with a flag goes with it, whichever way the flag is lost."""

    trades = [SWORD, OIL, LEFT, {"id": "keep", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"claw": 1}}]

    def play(self, *replies, line="我收下信物，也買燈油。", undone=None, model=None, **kw):
        text = model or Says(*replies)
        s = self.session(models=ModelSet(text=text, decision=FakeDecision({"undone": undone, "done": False})) if undone is not None else ModelSet(text=text), **kw)
        s.check_flags = undone is not None
        return s, s.act(line), text

    def nothing(self, s, turn, text) -> dict:
        """That nobody gave or got anything, that every text and record says so; the plan the writer had."""
        self.assertTrue(turn.committed, turn.notes)
        self.assertEqual((turn.trade, turn.flags_set, self.has(s.world), s.world.bag["once"], s.world.stock), (None, (), (400, {"sword": 1}), [], {}))
        self.assertFalse(any("成交" in note and "✅" in note for note in turn.notes), turn.notes)
        asked = text.calls[-1]["messages"][-1]["content"]
        self.assertNotIn(SEC_DEALT, asked)
        self.assertIn("這一回合沒有錢或東西換手", asked)
        self.assertEqual((s.last_plan.get("trade"), s.last_plan["set_flags"]), ([], []))
        return s.last_plan

    def test_a_flag_that_is_not_done_takes_its_trade_and_the_one_beside_it_along(self):
        for trade in ([], ["buy_oil"]):
            for sure in (True, False):                                        # (it is not done; nobody can say)
                with self.subTest(trade=trade, sure=sure):
                    flag = "keepsake_received" if not trade else "lantern_lit"         # (one that brings a trade of its own allows no other beside it)
                    text = script({**plan("老船家把信物交到你手上，你付錢買了油", (KEEPER,), [flag]), "trade": trade}, shop("他看了看你，搖搖頭。"))
                    s = self.session(models=ModelSet(text=text, decision=FakeDecision({"undone": True, "done": False}) if sure else Silent()))
                    s.check_flags = True
                    turn = s.act("我收下信物。")
                    self.assertEqual(turn.flag_doubt, "plan_flag_unmet" if sure else "plan_flag_unchecked")
                    told = self.nothing(s, turn, text)
                    self.assertTrue(told["beat"].startswith(UNDONE_BEAT), told)
                    self.assertNotIn("信物交到你手上", text.calls[-1]["messages"][-1]["content"])
                    self.assertEqual(len(text.calls), 2)

    def test_one_that_is_done_brings_it(self):
        s, turn, _ = self.play({**plan("收下信物", (KEEPER,), ["keepsake_received"]), "trade": []}, shop("信物有點涼。"), undone=False)
        self.assertEqual((turn.flags_set, turn.trade, self.has(s.world)), (("keepsake_received",), {"gave": "", "got": "蟹螯 1 隻"}, (400, {"claw": 1, "sword": 1})))

    def test_a_refused_flag_takes_the_trade_beside_it_and_no_second_plan_brings_either_back(self):
        """The rules refuse the flag; what is made then proposes the trade again, or the flag, or cannot be had, or cannot be read."""
        bad = {**plan("敲響銅鐘，也買了油", (KEEPER,), ["crab_beaten"]), "trade": ["buy_oil"]}
        again = {**plan("買下燈油，錢付清了", (KEEPER,), []), "trade": ["buy_oil"]}
        for checked in (None, False):
            for second in (again, bad, {"beat": 3}, NoRoom("full")):
                with self.subTest(checked=checked, second=str(second)[:30]):
                    s, turn, text = self.play(bad, second, shop("他把油放回架上。"), undone=checked)
                    told = self.nothing(s, turn, text)
                    self.assertTrue(checked is None or told["beat"].startswith(UNDONE_BEAT), told)
                    self.assertNotIn("錢付清了", json.dumps(told, ensure_ascii=False))

    def test_a_trade_that_cannot_be_takes_the_flag_along(self):
        s, turn, text = self.play({**plan("收下信物，買下一把很貴的", (KEEPER,), ["keepsake_received"]), "trade": ["buy_oil"]},
                                  {**plan("他搖搖頭", (KEEPER,), []), "trade": []}, shop("他搖搖頭，把東西收回去。"), undone=False)
        self.nothing(s, turn, text)                                           # (a flag that brings a trade, and another trade: one turn, one trade)

    def test_a_sale_nobody_named_is_planned_again_where_there_is_room_and_else_goes_on_without_it(self):
        """The first plan is good but for its words. Where a second cannot be had at once nobody waits for it, and it is not counted as made again."""
        told_of = {**plan("老船家收下錢，把燈油推給你", (KEEPER,), []), "trade": []}
        s, turn, text = self.play(told_of, {**plan("買下燈油", (KEEPER,), []), "trade": ["buy_oil"]}, shop("他把油推過來。"), line="我買燈油。")
        self.assertEqual((turn.trade["got"], turn.retries), ("燈油 1 瓶", ("plan_trade",)))
        for second in (NoRoom("full"), {"beat": 3}, TimeoutError()):
            with self.subTest(repr(second)):
                s, turn, text = self.play(told_of, second, shop("他等著你把錢拿出來。"), line="我買燈油。")
                self.assertEqual(self.nothing(s, turn, text)["beat"], OWN_BEAT)
                self.assertTrue(turn.no_trade)
                self.assertEqual(turn.retries, () if isinstance(second, NoRoom) else ("plan_trade",))

    def test_the_second_plan_is_asked_for_as_one_that_can_be_done_without(self):
        """(`spared`: it takes no place that is kept for the narration)"""
        asked = []

        class Text(Says):
            def for_spare(self):
                asked.append(len(self.calls))
                return self
        model = Text({**plan("老船家收下錢，把燈油推給你", (KEEPER,), []), "trade": []}, {**plan("買下燈油", (KEEPER,), []), "trade": ["buy_oil"]}, shop("他把油推過來。"))
        s, turn, _ = self.play(model=model, line="我買燈油。")
        self.assertEqual((turn.trade["got"], asked), ("燈油 1 瓶", [1]))


if __name__ == "__main__":
    unittest.main()
