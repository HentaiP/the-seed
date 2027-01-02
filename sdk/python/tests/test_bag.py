#!/usr/bin/env python3
"""Money and things (`items.yaml`, `trades.yaml`): what an author may write, what a model is told and may say, and that the count is right
whatever stops, is sent again, or wants the same thing at the same time. Every text here was written for these tests.

    python sdk/python/tests/test_bag.py
"""

from __future__ import annotations

import dataclasses
import io
import json
import random
import sys
import threading
import tracemalloc
import unittest
from contextlib import redirect_stderr, redirect_stdout
from fractions import Fraction
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

from test_shared_world import KEEPSAKE, RELIC, SharedCase, contents, plan, scene, script  # noqa: E402
from test_zone_turns import SCENES  # noqa: E402

from theseed.cli import runtime  # noqa: E402
from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.core.sections import SEC_BAG, SEC_CHARACTER, SEC_DEALT, SEC_FLAGS, SEC_MEANWHILE, SEC_PLAN, SEC_TRADES  # noqa: E402
from theseed.fs import PackRoot, SaveRoot  # noqa: E402
from theseed.pack import audit, load_zone  # noqa: E402
from theseed.pack.loader import load_zone_at  # noqa: E402
from theseed.session import Session, trading  # noqa: E402
from theseed.session.gate import plan_schema, turn_schema  # noqa: E402
from theseed.pack.analysis import cross_zone_validate  # noqa: E402
from theseed.pack.rounds import rounds  # noqa: E402
from theseed.pack.trades import MAX_ITEMS, trades_across  # noqa: E402
from theseed.session.save import _bag_now as bag_now  # noqa: E402
from theseed.session.save import NOT_KEPT, SaveError, SaveGame, pack_lock  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.session.trading import (DEALT_RULE, MAX_TOLD_ITEMS, MAX_TOLD_TRADES, NOTHING_DEALT, NOTHING_RULE, UNCOUNTED_RULE, UNNAMED_ASK, is_about_dealing,  # noqa: E402
                                     possible, tells_of_a_trade)  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402
from theseed.world.bag import Held, caught_up, in_hand, opening  # noqa: E402

KEEPER = "老船家"
ITEMS = {"lamp": {"name": "貝殼燈", "unit": "盞", "most": 1, "about": "燈罩缺了一角"}, "oil": {"name": "燈油", "unit": "瓶", "most": 3},
         "rope": {"name": "纜繩", "unit": "捆", "aliases": ["繩子"]}, "pearl": {"name": "灰珠"}}
BUY = {"id": "buy_lamp", "name": "買貝殼燈", "npc": "npc-harbor-keeper", "trigger": "玩家說定要買這盞燈", "gives": {"money": 300}, "gets": {"lamp": 1}}
SELL = {"id": "sell_lamp", "name": "賣貝殼燈", "npc": "npc-harbor-keeper", "trigger": "玩家把燈賣給老船家", "gives": {"lamp": 1}, "gets": {"money": 120}}
OIL = {"id": "buy_oil", "name": "買燈油", "npc": "npc-harbor-keeper", "trigger": "玩家說定要買一瓶燈油", "gives": {"money": 20}, "gets": {"oil": 1}}
GIFT = {"id": "take_rope", "name": "拿走堤邊的舊纜繩", "trigger": "玩家撿起堤邊那捆舊纜繩", "gets": {"rope": 1}, "once": True}
PAID = {"id": "lit_wage", "name": "點燈的工錢", "flag": "lantern_lit", "gets": {"money": 50}}
WAGE = {"id": "lit_wage", "name": "點燈的工錢", "flag": "lantern_lit", "gives": {"oil": 1}, "gets": {"money": 50}}
CARRIES = {"money": 400, "oil": 1}


def deal(trade, on_stage=(KEEPER,), flags=()):
    return {**plan("和老船家做買賣", on_stage, flags), "trade": [trade] if isinstance(trade, str) else list(trade)}


def shop(text: str = "老船家把東西推過來，點了點頭。", present=(KEEPER,)):
    return scene(text, present)


def section(text: str, head: str):
    """What a request has under a section of JSON, or None."""
    return json.JSONDecoder().raw_decode(text.split(head + "\n", 1)[1])[0] if head in text else None


#: what the pack has in every zone
EAT = {"id": "drink_oil", "name": "喝一口燈油", "trigger": "玩家拿起自己的燈油喝下去", "gives": {"oil": 1}}
WASH = {"id": "wash_up", "name": "洗把臉撿到一枚錢", "trigger": "玩家在水邊洗臉，撿起水底的錢", "gets": {"money": 1}, "daily": 2}


class BagCase(SharedCase):
    trades = [BUY, SELL, OIL, GIFT, WAGE]

    def setUp(self):
        super().setUp()
        self.manifest = self.pack / "world-pack.yaml"
        self.plain = self.manifest.read_text("utf-8")
        self.stock_up()

    def stock_up(self, trades=None, items=None, carries=CARRIES, zone_b=None, **changed) -> None:
        """Write the pack's items and trades (`changed`: keys of the trade buy_lamp), and read it."""
        trades = [{**t, **changed} if t["id"] == "buy_lamp" else t for t in (self.trades if trades is None else trades)]
        self.write("items.yaml", "the-seed/items/v1", items=ITEMS if items is None else items)
        self.write("zones/zone-a/trades.yaml", "the-seed/trades/v1", trades=trades)
        if zone_b is not None:
            self.write("zones/zone-b/trades.yaml", "the-seed/trades/v1", trades=zone_b)
        self.manifest.write_text(self.plain + ("" if carries is None else "\nnewcomer: " + json.dumps({"carries": carries}, ensure_ascii=False) + "\n"), "utf-8")

    def everywhere(self, *trades) -> None:
        """Write the pack's own trades, or that it has none."""
        self.write("trades.yaml", "the-seed/trades/v1", trades=list(trades)) if trades else (self.pack / "trades.yaml").unlink(missing_ok=True)

    def write(self, rel: str, schema: str, **data) -> None:
        (self.pack / rel).write_text(json.dumps({"schema": schema, **data}, ensure_ascii=False, indent=1), "utf-8")

    def read(self) -> None:
        self.zones, self.lock = zones_of_pack(self.pack)

    def monk(self) -> None:
        """Somebody who waits for a flag."""
        card = (self.pack / "zones/zone-a/npcs/npc-harbor-keeper.md").read_text("utf-8").replace("npc-harbor-keeper", "npc-monk").replace(KEEPER, "白鷺僧")
        (self.pack / "zones/zone-a/npcs/npc-monk.md").write_text(card.replace('["船家"]', "[]").replace(
            "is_ai_npc: true", 'is_ai_npc: true\nappears_when:\n  requires_flags: ["harbor_bell_rung"]'), "utf-8")

    def session(self, zone: str = "zone-a", models=None, **kw) -> Session:
        return Session(World(load_zone(self.pack, f"zones/{zone}")), models, **kw)

    def has(self, state) -> tuple[int, dict]:
        """(the money, the items) of a player of a shared world, or of a world."""
        bag = state.bag if isinstance(state, World) else state.living["bag"]
        return bag["money"], bag["items"]


class PackTests(BagCase):
    def test_flow_yaml_can_start_with_a_plain_or_single_quoted_schema(self):
        self.manifest.write_text(self.plain, "utf-8")
        (self.pack / "items.yaml").write_text("{schema: the-seed/items/v1, items: {lamp: {name: 燈}}}", "utf-8")
        (self.pack / "zones/zone-a/trades.yaml").write_text(
            "{'schema': the-seed/trades/v1, trades: [{id: gift, name: 領燈, trigger: 領取一盞燈, gets: {lamp: 1}, once: true}]}", "utf-8")
        self.read()
        zone = self.zones["zone-a"]
        self.assertIn("lamp", zone.items or {})
        self.assertEqual([trade.id for trade in zone.trades], ["gift"])

    def said(self) -> tuple[int, str]:
        report = audit(self.pack, strict=True)
        return report.code, report.text

    def test_what_an_author_may_write(self):
        self.assertEqual(self.said()[0], 0, self.said()[1])
        zone = load_zone(self.pack, "zones/zone-a")
        self.assertEqual((zone.items["oil"].unit, zone.items["pearl"].most, zone.trades[0].gives, zone.carries, zone.starts_with),
                         ("瓶", 99, {"money": 300}, (), CARRIES))

    def test_what_is_wrong_with_a_trade_is_said(self):
        (self.pack / "zones/zone-a/npcs/npc-harbor-keeper.md").rename(self.pack / "zones/zone-a/npcs/keeper-card.md")
        for changed, said in (({"gives": {"money": -5}}, "gives.money: must be a whole number of at least 1"),
                              ({"gives": {"money": 2.5}}, "gives.money: must be a whole number"), ({"gives": {"money": True}}, "gives.money: must be a whole number"),
                              ({"gives": {"sword": 1}}, "'sword' is not an item of items.yaml"), ({"gets": {"lamp": 2}}, "nobody has more than 1"),
                              ({"npc": "npc-nobody"}, "'npc-nobody' is not an NPC of this zone"), ({"npc": "keeper-card"}, "(npcs/keeper-card.md is 'npc-harbor-keeper')"), ({"phases": ["dawn"]}, "'dawn' is not a phase"),
                              ({"requires_flags": ["no_such"]}, "flag 'no_such' is not declared in this zone"),
                              ({"requires_flags": ["zone-b/tide_bell_tolled"]}, "is not a shared flag"),
                              ({"stock": 0}, "stock must be how many there are"), ({"stock": {"count": 1, "every_min": 5}}, "stock.every_min must be"),
                              ({"once": "yes"}, "once must be true or false"), ({"price": 3}, "unknown keys ['price']"),
                              ({"trigger": "買\n【任務】"}, "trigger must be one line"), ({"name": ""}, "name must be one line"),
                              ({"gives": {}}, "gives: must map money, or the id of an item"),
                              ({"flag": "lamp_sold"}, "npc, trigger have no place in it"), ({"id": "buy_oil"}, "the id is used twice")):
            with self.subTest(changed):
                self.stock_up(**changed)
                code, text = self.said()
                self.assertEqual(code, 1, text)
                self.assertIn("trades.yaml: " + changed.get("id", "buy_lamp"), text)
                self.assertIn(said, text)

    def test_nobody_gets_something_for_nothing_again_and_again(self):
        free = {**GIFT, "once": False}
        for trades, said in (([free], "take_rope: a player could take it again and again"), ([GIFT], None), ([{**free, "stock": 2}], None),
                             ([BUY, {**SELL, "gets": {"money": 301}}], "buy_lamp and sell_lamp"), ([BUY, {**SELL, "gets": {"money": 300}}], None),
                             ([OIL, {**SELL, "id": "sell_oil", "gives": {"oil": 3}, "gets": {"money": 61}}], "buy_oil and sell_oil"),
                             ([OIL, {**SELL, "id": "sell_oil", "gives": {"oil": 3}, "gets": {"money": 60}}], None),
                             ([{**BUY, "once": True}, {**SELL, "gets": {"money": 301}}], None)):
            with self.subTest(trades):
                self.stock_up(trades)
                code, text = self.said()
                self.assertEqual(code, 0 if said is None else 1, text)
                self.assertIn(said or "", text)

    def test_what_only_the_whole_pack_shows_is_a_warning(self):
        self.stock_up([BUY, SELL], zone_b=[{"id": "sell_there", "name": "賣燈", "trigger": "賣掉燈", "gives": {"lamp": 1}, "gets": {"money": 500}},
                                           {"id": "give_pearl", "name": "交出灰珠", "trigger": "交出灰珠", "gives": {"pearl": 1}, "gets": {"money": 5}}])
        code, text = self.said()
        self.assertEqual(code, 0, text)
        self.assertIn("zones/zone-a/trades.yaml: buy_lamp and zones/zone-b/trades.yaml: sell_there: whoever goes back and forth", text)
        self.assertIn("give_pearl: 'pearl' has to be given, and nothing in this world pack gives it", text)

    def test_there_is_one_account_of_what_somebody_new_has(self):
        for carries, said in ((["一盞貝殼燈"], "'一盞貝殼燈' speaks of '貝殼燈', which is counted: write {lamp: how many}"), (["身上有 5 Shell"], "write {money: how many}"),
                              (["灰布衣、舊靴子"], None), (["灰布衣、舊靴子", {"money": 5}, {"oil": 1}], None), ([{"money": 5}, {"money": 6}], "'money' is counted twice"),
                              ([{"oil": -1}], "carries[0].oil: must be"), (["一", "二", "三", "四", "五", "六"], "a list of 1 to 5 lines"),
                              ({"sword": 1}, "'sword' is not an item"), ({"lamp": 0}, "carries.lamp: must be"),
                              ({"oil": 4}, "nobody has more than 3"), ({"money": 0}, None), (None, None)):
            with self.subTest(carries):
                self.stock_up(carries=carries)
                code, text = self.said()
                self.assertEqual(code, 0 if said is None else 1, text)
                self.assertIn(said or "", text)
        self.stock_up(items={**ITEMS, "light": {"name": "燈", "unit": "盞"}}, carries=["身上帶著一盞燈"])       # (a name of one character)
        self.assertIn("speaks of '燈', which is counted", self.said()[1])
        self.stock_up(items={**ITEMS, "cloth": {"name": "布"}}, carries=["灰布衣、舊靴子"])                       # (part of another word is not it)
        self.assertEqual(self.said()[0], 0, self.said()[1])
        self.stock_up()
        (self.pack / "items.yaml").unlink()
        self.assertIn("the pack has no items.yaml beside world-pack.yaml", self.said()[1])
        self.assertIn("newcomer.carries: it counts things, and the pack has no items.yaml", self.said()[1])

    def test_what_there_is_more_of_after_a_while_is_dealt_in_for_ever(self):
        for cheap in ({**OIL, "gives": {"money": 10}, "stock": {"count": 1, "every_min": 60}}, {**OIL, "gives": {"money": 10}}):
            sell = {**SELL, "id": "sell_oil", "gives": {"oil": 1}, "gets": {"money": 20}}
            for dear in (sell, {**sell, "stock": {"count": 5, "every_min": 1440}}):
                with self.subTest(cheap=cheap, dear=dear):
                    self.stock_up([cheap, dear])
                    code, text = self.said()
                    self.assertEqual(code, 1, text)
                    self.assertIn("trades.yaml: buy_oil and sell_oil: whoever makes the two of them in turn", text)

    def test_a_longer_way_round_is_found_too(self):
        swap = {"npc": "npc-harbor-keeper", "trigger": "玩家拿東西來換"}
        ring = [{**OIL, "gives": {"money": 20}}, {"id": "oil_for_rope", "name": "油換繩", **swap, "gives": {"oil": 2}, "gets": {"rope": 1}},
                {"id": "rope_for_pearl", "name": "繩換珠", **swap, "gives": {"rope": 1}, "gets": {"pearl": 3}},
                {"id": "sell_pearl", "name": "賣珠", **swap, "gives": {"pearl": 1}, "gets": {"money": 14}}]
        self.stock_up(ring)                                                   # 40 for two of oil, 42 for three pearls
        code, text = self.said()
        self.assertEqual(code, 1, text)
        self.assertIn("trades.yaml: buy_oil, oil_for_rope, rope_for_pearl and sell_pearl: whoever makes them in turn", text)
        self.stock_up([*ring[:3], {**ring[3], "gets": {"money": 13}}])
        self.assertEqual(self.said()[0], 0, self.said()[1])
        self.stock_up([ring[0], ring[2]], zone_b=[{**{k: v for k, v in t.items() if k != "npc"}} for t in (ring[1], ring[3])])
        code, text = self.said()
        self.assertEqual(code, 0, text)                                       # (over two zones an author may mean it)
        self.assertIn("zones/zone-b/trades.yaml: sell_pearl: whoever goes round between them", text)
        # what is left over at the end of the round is a gain too, though nobody buys it
        self.stock_up([BUY, {**SELL, "gets": {"money": 300, "pearl": 1}}])
        self.assertIn("buy_lamp and sell_lamp", self.said()[1])
        self.assertEqual(self.said()[0], 1)

    def test_a_gain_that_ends_is_a_warning(self):
        dear = {**SELL, "gets": {"money": 301}}
        for trades in ([{**BUY, "once": True}, dear], [BUY, {**dear, "once": True}], [{**BUY, "stock": 3}, dear]):
            with self.subTest(trades):
                self.stock_up(trades)
                code, text = self.said()
                self.assertEqual(code, 0, text)
                self.assertIn("buy_lamp and zones/zone-a/trades.yaml: sell_lamp: whoever makes them has more", text)
        self.stock_up([GIFT, {**SELL, "id": "sell_rope", "gives": {"rope": 1}}])      # (what is picked up is there to be sold)
        self.assertNotIn("has more", self.said()[1])

    def test_prices_of_two_times_are_not_one_way_round(self):
        early, late = {"until_flags": ["harbor_bell_rung"]}, {"requires_flags": ["harbor_bell_rung"]}
        cheap = {**BUY, "id": "buy_late", "gives": {"money": 100}, **late}
        self.stock_up([{**SELL, "gets": {"money": 120}, **early}, cheap])     # (sold for 120 until the bell, bought for 100 after it)
        self.assertEqual(self.said()[0], 0, self.said()[1])
        self.stock_up([{**SELL, "gets": {"money": 120}, **early}, cheap, {**SELL, "id": "sell_late", "gets": {"money": 101}, **late}])
        code, text = self.said()
        self.assertEqual(code, 1)
        self.assertIn("buy_late and sell_late", text)
        self.assertEqual(text.count("whoever makes"), 1, text)                # (and that is all that pays)

    def many(self, zones: int, trades) -> list:
        """Zones that are there in memory alone, each with what `trades` makes of its number."""
        zone = load_zone(self.pack, "zones/zone-a")
        return [dataclasses.replace(zone, path=zone.root / f"zones/z{i:03d}", trades=tuple(trades(i))) for i in range(zones)]

    def test_very_many_trades_are_looked_through_in_bounds(self):
        base = load_zone(self.pack, "zones/zone-a").trades[0]

        def shops(i: int):
            for n in range(200):
                yield dataclasses.replace(base, id=f"t{n}", **({"gives": {"money": 300 - n % 7}} if i % 2 else {"gives": {"lamp": 1}, "gets": {"money": 400 + n}}))
        zones, unfinished = self.many(60, shops), []
        tracemalloc.start()
        try:
            said = trades_across(zones, ValidationLimits().max_graph_steps, unfinished)
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        self.assertTrue(any("goes back and forth" in line for line in said))
        self.assertLess(len(said), 200)
        self.assertLess(peak, 32 * 2 ** 20)
        self.assertEqual(unfinished, [])

    def test_unrelated_prices_start_with_integer_bounds_and_keep_exact_ratios(self):
        def exchange(a, b, n):
            return SimpleNamespace(gives={a: 1}, gets={b: n})
        trades = [exchange("a", "b", 3), exchange("a", "c", 7), exchange("d", "e", 5)]
        with mock.patch("theseed.pack.rounds.Fraction", wraps=Fraction) as price:
            self.assertEqual(rounds(trades), ([], True))
            first, second = [call.args[0] for call in price.call_args_list]
            self.assertEqual(first, 1)
            self.assertIsInstance(second, int)
            self.assertGreater(second, 1 + Fraction(1, 3) + Fraction(1, 7))
        for returned, expected in ((1, []), (2, [(2, 3)])):
            sell = SimpleNamespace(gives={"e": 5}, gets={"d": returned})
            self.assertEqual(rounds([*trades, sell]), (expected, True))

    def test_a_price_parted_by_very_many_flags_is_looked_at(self):
        """Two trades that wait for, and end by, the same flags beside a way round that pays: neither deep nor long."""
        base = load_zone(self.pack, "zones/zone-a").trades[0]
        flags = tuple(f"flag_{i}" for i in range(1200))
        make = lambda i, **more: dataclasses.replace(base, id=i, **more)                     # noqa: E731
        zones = self.many(2, lambda i: [make("buy", gives={"money": 10}), make("fee", gives={"money": 1}, gets={}, requires_flags=flags),
                                        make("toll", gives={"money": 1}, gets={}, until_flags=flags)] if i == 0 else [make("sell", gives={"lamp": 1}, gets={"money": 20})])
        unfinished: list[str] = []
        said = trades_across(zones, ValidationLimits().max_graph_steps, unfinished)
        self.assertTrue(any("buy and zones/z001/trades.yaml: sell: whoever goes back and forth" in line for line in said), said)
        self.assertEqual(unfinished, [])

    def test_very_many_things_that_name_somebody_are_not_all_listed(self):
        self.monk()
        zone = load_zone(self.pack, "zones/zone-a")
        monk = next(npc for npc in zone.npcs if npc.id == "npc-monk")
        crowd = [dataclasses.replace(monk, id=f"npc-monk-{i}", path=monk.path.with_name(f"npc-monk-{i}.md")) for i in range(1000)]
        zone, was = dataclasses.replace(zone, npcs=[*zone.npcs, *crowd], items={f"bead{i}": dataclasses.replace(zone.items["pearl"], id=f"bead{i}", name=f"珠{i}", about="白鷺僧留下的") for i in range(5000)}), zone
        zone._primary, zone._extra = was._primary, was._extra
        tracemalloc.start()
        try:
            said = cross_zone_validate([zone], ValidationLimits(), [])
            peak = tracemalloc.get_traced_memory()[1]
        finally:
            tracemalloc.stop()
        about = [line for line in said if line.startswith("items.yaml")]
        self.assertTrue(about and len(about) < 30, len(about))
        self.assertTrue(any("not listed" in line for line in about))
        self.assertLess(peak, 64 * 2 ** 20)

    def test_what_is_found_before_the_end_does_not_stand_for_the_rest(self):
        mix, base = random.Random(5), load_zone(self.pack, "zones/zone-a").trades[0]
        make = lambda i, gives, gets: dataclasses.replace(base, id=i, gives=gives, gets=gets)                     # noqa: E731
        some = lambda low, high: {f"thing{k}": mix.randint(low, high) for k in mix.sample(range(40), 4)}                     # noqa: E731
        tangle = [make(f"t{i}", some(3, 9), some(1, 2)) for i in range(200)]
        zones = self.many(22, lambda i: tangle[10 * i:10 * i + 10] if i < 20 else [make("buy_a", {"money": 10}, {"a": 1}), make("buy_b", {"money": 10}, {"b": 1}),
                                                                                  *(make(f"fee{n}", {"money": 1 + n}, {}) for n in range(50))] if i == 20
                          else [make("sell_a", {"a": 1}, {"money": 20}), make("sell_b", {"b": 1}, {"money": 21})])
        unfinished: list[str] = []
        said = trades_across(zones, 200_000, unfinished)
        self.assertTrue(any("sell_a" in line or "sell_b" in line for line in said), said)
        self.assertIn("pays is not known", unfinished[0])

    def test_what_was_not_looked_through_is_not_said_to_be_right(self):
        many = {f"thing{i}": {"name": f"雜物{i:02d}"} for i in range(40)}
        mix = random.Random(5)
        trades = [{"id": f"t{i}", "name": f"換{i}", "trigger": "玩家拿東西來換", "gives": {f"thing{k}": mix.randint(3, 9) for k in mix.sample(range(40), 4)},
                   "gets": {f"thing{k}": mix.randint(1, 2) for k in mix.sample(range(40), 4)}} for i in range(200)]
        self.stock_up(trades, items=many, carries=None)
        code, text = self.said()
        self.assertNotEqual(code, 0)
        self.assertIn("whether any way round them pays is not known", text)
        self.assertIn("pays is not known", load_zone(self.pack, "zones/zone-a").unfinished[0])       # (of a zone looked at by itself too)

    def test_money_has_the_name_the_world_gives_it(self):
        self.manifest.write_text(self.manifest.read_text("utf-8").replace('  currency_name: "Shell"\n', ""), "utf-8")
        code, text = self.said()
        self.assertEqual(code, 1)
        self.assertIn("world-pack.yaml does not say what it is called (ruleset.currency_name)", text)

    def test_the_trades_of_the_pack_are_there_in_every_zone_or_in_those_it_names(self):
        here = {**WASH, "zones": ["zone-b"]}
        self.everywhere(EAT, here)
        self.stock_up([BUY, SELL], zone_b=[{"id": "find_oil", "name": "撿燈油", "trigger": "玩家撿起一瓶油", "gets": {"oil": 1}, "once": True}])
        self.assertEqual(self.said()[0], 0, self.said()[1])
        self.read()
        self.assertEqual({zid: [trade.id for trade in zone.trades] for zid, zone in self.zones.items()},
                         {"zone-a": ["buy_lamp", "sell_lamp", "drink_oil"], "zone-b": ["find_oil", "drink_oil", "wash_up"]})      # (its own first)
        self.assertIn("trades.yaml", self.lock["files"])
        # of two with one id the zone's own counts, there and nowhere else, and the audit says so
        self.stock_up([BUY, SELL, {**EAT, "name": "喝這裡的燈油", "gets": {"money": 1}}])
        self.read()
        self.assertEqual([[(trade.name, trade.everywhere) for trade in self.zones[zid].trades if trade.id == "drink_oil"] for zid in ("zone-a", "zone-b")],
                         [[("喝這裡的燈油", False)], [("喝一口燈油", True)]])
        self.assertIn("zones/zone-a/trades.yaml: drink_oil is there in place of the one of that id of trades.yaml (beside world-pack.yaml)", self.said()[1])

    def test_what_is_wrong_with_a_trade_of_the_pack_is_said(self):
        for changed, said in (({"npc": "npc-harbor-keeper"}, "npc are of one: write such a trade in that zone's trades.yaml"), ({"flag": "lantern_lit"}, "flag are of one"),
                              ({"phases": ["morning"]}, "phases are of one"), ({"requires_flags": ["lantern_lit"]}, "is written with its zone (<zone_id>/<flag>)"),
                              ({"requires_flags": ["zone-a/no_such"]}, "no_such"), ({"zones": ["zone-c"]}, "zone-c' is not a zone of this world pack"), ({"zones": []}, "zones must be a list of 1 to"),
                              ({"zones": ["zone-a", "zone-a"]}, "zones must be"), ({"daily": 0}, "daily must be a whole number from 1"), ({"daily": True}, "daily must be"),
                              ({"daily": 2, "once": True}, "once is less than any daily"), ({"gives": {"sword": 1}}, "'sword' is not an item"), ({"trigger": ""}, "trigger must be")):
            with self.subTest(changed):
                self.everywhere({**EAT, **changed})
                code, text = self.said()
                self.assertEqual(code, 1, text)
                self.assertIn("trades.yaml (beside world-pack.yaml): drink_oil", text)
                self.assertIn(said, text)
        self.everywhere({**EAT, "requires_flags": ["zone-a/keepsake_received"]})
        self.assertEqual(self.said()[0], 0, self.said()[1])
        self.stock_up(zone_b=[{**EAT, "zones": ["zone-a"]}])                                          # (a zone's own is there and nowhere else)
        self.assertIn("unknown keys ['zones']", self.said()[1])

    def test_a_way_round_over_the_trades_of_the_pack_is_found(self):
        dear, cheap = {**SELL, "gets": {"money": 301}}, {"id": "lamp_anywhere", "name": "隨處買燈", "trigger": "玩家買燈", "gives": {"money": 200}, "gets": {"lamp": 1}}
        for wide, code, said in (([cheap], 1, "lamp_anywhere"), ([{**cheap, "daily": 1}], 1, "lamp_anywhere"),
                                 ([{**cheap, "zones": ["zone-b"]}], 0, "zones/zone-a/trades.yaml: sell_lamp and trades.yaml (beside world-pack.yaml): lamp_anywhere: whoever goes back and forth"),
                                 ([{**cheap, "once": True}], 0, "for as long as once and stock let them"), ([{**cheap, "gives": {"money": 301}}], 0, None)):
            with self.subTest(wide):
                self.everywhere(*wide)
                self.stock_up([dear])
                got, text = self.said()
                self.assertEqual(got, code, text)
                self.assertIn(said or "", text)
                self.assertEqual(text.count("whoever"), 0 if said is None else 1, text)                 # (said once, in however many zones it is)

    def test_a_gift_a_day_is_no_gift_without_end(self):
        free = {**GIFT, "once": False}
        self.stock_up([{**free, "daily": 1}])
        self.assertEqual(self.said()[0], 0, self.said()[1])
        self.everywhere(free)
        self.stock_up([OIL])
        self.assertIn("trades.yaml (beside world-pack.yaml): take_rope: a player could take it again and again for nothing", self.said()[1])
        # a day has to be one length where it is counted over many zones
        self.everywhere({**free, "daily": 1})
        path = self.pack / "zones/zone-b/environment.yaml"
        text = path.read_text("utf-8")
        path.write_text(text + "\ncycles:\n  - {id: day, phases: [{id: ebb, duration_min: 300, temp_c_range: [9, 12]}, {id: flood, duration_min: 400, temp_c_range: [12, 9]}]}\n", "utf-8")
        self.assertIn("take_rope.daily: a day is not as long in every zone", self.said()[1])

    def test_a_pack_that_counts_nothing_takes_no_notice_of_a_file_of_theirs(self):
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        before = self.said()
        (self.pack / "trades.yaml").write_text("# the-seed/trades/v1 is not this\nschema: ours/v1\n", "utf-8")
        self.assertEqual(self.said(), before)
        self.read()
        self.assertNotIn("trades.yaml", self.lock["files"])
        self.everywhere(EAT)
        self.assertIn("trades.yaml (beside world-pack.yaml): the pack has no items.yaml", self.said()[1])

    def test_two_things_a_player_could_not_tell_apart(self):
        self.stock_up(items={**ITEMS, "cord": {"name": "繩子"}})
        self.assertIn("'繩子' is what rope is called too", self.said()[1])

    def test_a_thing_names_nobody_who_is_not_always_there(self):
        self.monk()
        for text in ({"name": "白鷺僧的念珠"}, {"name": "念珠", "about": "白鷺僧留下的"}, {"name": "念珠", "aliases": ["白鷺僧的珠子"]}):
            self.stock_up(items={**ITEMS, "beads": text})
            code, said = self.said()
            self.assertEqual(code, 1)
            self.assertIn("items.yaml: items.beads speaks of '白鷺僧'", said)

    def test_a_file_that_is_somebody_elses_is_left_alone(self):
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).write_text("- a list of theirs\n", "utf-8")
        self.manifest.write_text(self.plain, "utf-8")
        code, text = self.said()
        self.assertEqual(code, 0, text)
        self.assertIn('items.yaml: it does not say "schema": "the-seed/items/v1" at its beginning, so it is not read', text)
        self.read()
        self.assertFalse([path for path in self.lock["files"] if path.endswith(("items.yaml", "trades.yaml"))])

    def test_a_pack_without_items_is_audited_as_it_always_was(self):
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        before = self.said()
        for text in ("- a list of theirs\n", "trades: [{id: 1}]\n", "", "\ufeffschema: other\n: [", "# not the-seed/trades/v1, but ours\nschema: ours/v2\n",
                     '{"note": "see schema: the-seed/trades/v1", "schema": "ours/v2"}'):
            (self.pack / "zones/zone-a/trades.yaml").write_text(text, "utf-8")
            self.assertEqual(self.said(), before)
            self.read()
            self.assertNotIn("zones/zone-a/trades.yaml", self.lock["files"])


class RequestTests(BagCase):
    def asked(self, line: str, session=None) -> tuple[str, str]:
        found = (session or self.session()).preview(line)
        return found["planner"]["messages"][-1]["content"], found["writer"]["messages"][-1]["content"]

    def test_a_pack_that_counts_nothing_is_told_nothing_new(self):
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        session = self.session()
        for text in self.asked("我買燈。", session):
            for head in (SEC_BAG, SEC_TRADES, SEC_DEALT, SEC_CHARACTER):
                self.assertNotIn(head, text)
        self.assertNotIn("trade", session.preview("我買燈。")["planner"]["schema"]["properties"])
        self.assertNotIn("living", session.world.snapshot())

    def test_the_planner_has_ids_and_the_writer_has_prices(self):
        planner, writer = self.asked("我想買貝殼燈，我有一萬。")
        self.assertEqual(section(planner, SEC_BAG), {"錢": "400 Shell", "東西": ["燈油 1 瓶"], "沒有": ["貝殼燈"]})
        board = section(planner, SEC_TRADES)
        self.assertEqual([(t["代號"], t["現在"]) for t in board], [("buy_lamp", "可以"), ("sell_lamp", "不行：玩家還差 貝殼燈 1 盞"), ("buy_oil", "可以"), ("take_rope", "可以")])
        self.assertEqual({k: v for k, v in board[0].items() if k != "成立條件"},
                         {"代號": "buy_lamp", "交易": "買貝殼燈", "對象": KEEPER, "玩家交出": "300 Shell", "玩家拿到": "貝殼燈 1 盞", "現在": "可以"})
        offers = section(writer, SEC_TRADES)
        self.assertEqual([t["交易"] for t in offers], ["買貝殼燈", "賣貝殼燈", "買燈油"])          # (what lies there is the planner's to know)
        self.assertNotIn("buy_lamp", writer)
        self.assertNotIn("玩家說定要買這盞燈", writer)
        self.assertIn(NOTHING_RULE, writer)
        self.assertIn("lantern_lit：\"玩家點亮自己帶來的燈籠\"（成立的同時，玩家交出燈油 1 瓶，玩家拿到50 Shell）", planner.split(SEC_FLAGS)[1])

    def test_clothes_are_told_of_and_not_counted(self):
        self.stock_up(carries=["灰布衣、舊靴子", {"money": 400, "oil": 1}])
        session = self.session()
        self.assertEqual(self.has(session.world), (400, {"oil": 1}))
        for text in self.asked("我看看自己穿什麼。", session):
            bag = section(text, SEC_BAG)
            self.assertEqual((bag["東西"], bag["不計數的"], text.count("灰布衣")), (["燈油 1 瓶"], ["灰布衣、舊靴子"], 1))
            self.assertIn(UNCOUNTED_RULE, text)
        for text in self.asked("我看看四周。", self.session("zone-b")):
            self.assertIn("灰布衣", text)
        self.stock_up()
        for text in self.asked("我看看自己穿什麼。"):
            self.assertNotIn("不計數的", text)

    def test_of_two_names_the_one_that_is_written(self):
        self.stock_up(items={**ITEMS, "shell": {"name": "貝殼"}, "long": {"name": "長貝殼燈"}}, carries={"money": 400, "lamp": 1})
        for line, without in (("我拿出貝殼燈。", None), ("我拿出長貝殼燈。", ["長貝殼燈"]), ("我拿出貝殼燈和貝殼。", ["貝殼"]), ("我把繩子收好。", ["繩子"])):
            self.assertEqual(section(self.asked(line)[0], SEC_BAG).get("沒有"), without, line)      # (by the word they used)

    def test_a_request_does_not_grow_with_the_things_of_the_world(self):
        line, asked = "我想買貝殼燈，順便問問繩子。", {}
        for more in (0, 40, MAX_ITEMS - len(ITEMS)):
            self.stock_up(items={**ITEMS, **{f"far_{i}": {"name": f"遠方的東西{i:04d}號", "unit": "件", "about": f"別層的第{i}樣東西", "aliases": [f"遠物{i:04d}"]} for i in range(more)}})
            self.assertEqual(self.said()[0], 0) if more < 100 else None
            session = self.session()
            asked[more] = self.asked(line, session), session.preview(line)["planner"]["schema"]
            for word in ("遠方的東西", "遠物", "別層的", "far_"):
                self.assertNotIn(word, "".join(asked[more][0]))
        self.assertEqual(len({json.dumps(some, ensure_ascii=False) for some in asked.values()}), 1)
        self.stock_up(items={f"far_{i}": {"name": f"遠方的東西{i:04d}號"} for i in range(MAX_ITEMS + 1)}, trades=[GIFT], carries=None)
        self.assertIn(f"{MAX_ITEMS} of them at most", self.said()[1])

    def said(self) -> tuple[int, str]:
        report = audit(self.pack, strict=True)
        return report.code, report.text

    def test_what_a_line_is_about_is_told_of_among_many_shops(self):
        """One left out of the list cannot be made: a hunt, or a thing picked up, is told of when the line is of it, in whatever words."""
        goods = {f"ware{i}": {"name": f"貨色{chr(0x4e00 + 40 * i)}{chr(0x5000 + 31 * i)}"} for i in range(20)}
        shops = [{**BUY, "id": f"buy{i}", "name": "買" + goods[f"ware{i}"]["name"], "trigger": "玩家說定要買它", "gives": {"money": 5}, "gets": {f"ware{i}": 1}} for i in range(20)]
        seal = {"id": "seal_down", "name": "打倒一頭海豹", "trigger": "玩家這回合真的把一頭海豹打倒了，趕走不算", "gets": {"money": 5, "pelt": 1}, "stock": 9}
        shell = {"id": "pick_shell", "name": "撿一枚漂上岸的東西", "trigger": "玩家彎腰撿起浪打上來的白貝", "gets": {"white": 1}, "stock": 9}
        self.stock_up([*shops, seal, shell], items={**ITEMS, **goods, "pelt": {"name": "海豹皮"}, "white": {"name": "白貝"}})
        session = self.session()
        for line, wanted in (("我找到一頭落單的海豹，等牠撲過來側身避開，把牠打倒。", "seal_down"), ("我蹲下來，把浪打上來的那枚撿起來。", "pick_shell"), (f"我要買{goods['ware15']['name']}。", "buy15")):
            told = [trade.id for trade in session.told_trades(line)]
            self.assertEqual((len(told), told[0]), (MAX_TOLD_TRADES, wanted), line)
        self.assertIn("seal_down", [trade.id for trade in session.told_trades("豹子撲過來，我一棍敲在牠鼻子上。")])              # (one character is a hint too)
        told = [trade.id for trade in trading.told_trades(session.world, "再來一次。", "海豹倒在石階上，不動了。")]           # (what the turn before was of)
        self.assertEqual(told[0], "seal_down")
        self.assertEqual([trade.id for trade in session.told_trades("……")], [f"buy{i}" for i in range(MAX_TOLD_TRADES)])      # (else the author's order)

    def test_the_trades_of_the_pack_do_not_push_out_those_of_a_zone(self):
        goods = {f"ware{i}": {"name": f"貨色{chr(0x4e00 + 40 * i)}{chr(0x5000 + 31 * i)}"} for i in range(20)}
        shops = [{**BUY, "id": f"buy{i}", "name": "買" + goods[f"ware{i}"]["name"], "trigger": "玩家說定要買它", "gives": {"money": 5}, "gets": {f"ware{i}": 1}} for i in range(20)]
        self.everywhere(*({**EAT, "id": f"eat{i}", "name": f"吃掉{goods[f'ware{i}']['name']}", "trigger": f"玩家吃掉自己的{goods[f'ware{i}']['name']}", "gives": {f"ware{i}": 1}} for i in range(20)))
        self.stock_up(shops, items={**ITEMS, **goods})
        session = self.session()
        told = lambda line: [trade.id for trade in session.told_trades(line)]                     # noqa: E731
        self.assertEqual(told("我四處問問。"), [f"buy{i}" for i in range(MAX_TOLD_TRADES)])                   # (nothing of the line: the zone's own)
        some = told(f"我吃掉{goods['ware19']['name']}。")
        self.assertEqual((some[0], len(some), "buy19" in some), ("eat19", MAX_TOLD_TRADES, True))
        all_named = told("我吃掉" + "、".join(item["name"] for item in goods.values()) + "。")
        self.assertEqual((len(all_named), sum(one.startswith("eat") for one in all_named)), (MAX_TOLD_TRADES, trading.MAX_TOLD_OF_THE_PACK))
        self.stock_up(shops[:5], items={**ITEMS, **goods})                                               # (where there is room they have it)
        session = self.session()
        self.assertEqual([len(told("我四處問問。")), told("我四處問問。")[:5]], [MAX_TOLD_TRADES, [f"buy{i}" for i in range(5)]])

    def test_the_weapon_in_hand_is_one_of_the_bag(self):
        arms = {**ITEMS, "oar": {"name": "木槳", "unit": "根", "weapon": 0}, "hook": {"name": "魚鉤", "unit": "把", "weapon": 12, "aliases": ["鉤子"]}, "spear": {"name": "魚叉", "unit": "支", "weapon": 12}}
        self.stock_up(items=arms)
        world = self.session().world
        self.assertEqual(in_hand(world, "我舉起魚叉。"), Held("", 0))                              # (they have none, whatever they say)
        for items, line, held in (({"oar": 1}, "", Held("一根木槳", 0)), ({"oar": 1, "hook": 1, "spear": 1}, "我撲上去。", Held("一把魚鉤", 12)),
                                  ({"oar": 1, "hook": 1, "spear": 1}, "我用木槳擋。", Held("一根木槳", 0)), ({"oar": 1, "spear": 2}, "我揮鉤子。", Held("一支魚叉", 12)), ({"lamp": 1}, "", Held("", 0))):
            world._bag = {"money": 0, "items": items, "once": []}
            self.assertEqual(in_hand(world, line), held, (items, line))
        for weapon in (-1, 1.5, True, 10_000, "12"):
            self.stock_up(items={**arms, "hook": {"name": "魚鉤", "weapon": weapon}})
            self.assertIn("items.hook: weapon must be a whole number from 0 to 9999", self.said()[1])
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        self.assertIsNone(in_hand(self.session().world))                                           # (nobody counts: a fight's own file says it)

    def test_no_field_of_a_reply_takes_a_number(self):
        world = self.session().world

        def kinds(schema) -> set:
            inner = [*schema.get("properties", {}).values(), *([schema["items"]] if "items" in schema else [])]
            return {schema["type"]}.union(*map(kinds, inner))
        for schema in (plan_schema(world, trades=["buy_lamp"]), turn_schema(world, [KEEPER], True, ["buy_lamp"])):
            self.assertEqual(kinds(schema), {"object", "array", "string"})
            self.assertEqual(schema["properties"]["trade"], {"type": "array", "maxItems": 1, "items": {"type": "string", "enum": ["buy_lamp"]}})

    def test_a_trade_that_waits_is_told_to_nobody(self):
        self.stock_up(requires_flags=["harbor_bell_rung"])
        planner, writer = self.asked("我要買貝殼燈。")
        self.assertNotIn("買貝殼燈", planner.split(SEC_TRADES)[1].split("【")[0])
        self.assertNotIn("買貝殼燈", writer.split(SEC_TRADES)[1].split("【")[0])

    def test_nor_one_that_speaks_of_somebody_who_is_not_there_yet(self):
        self.monk()
        self.stock_up(name="買白鷺僧留下的燈")
        self.assertIn("trades.yaml: buy_lamp speaks of '白鷺僧'", audit(self.pack, strict=True).text)
        for text in self.asked("我要買燈。"):
            self.assertNotIn("白鷺僧", text)

    def test_a_large_bag_and_a_long_list_are_cut_to_what_the_turn_is_about(self):
        items = {f"thing{i}": {"name": f"雜物{i:02d}"} for i in range(30)}
        trades = [{"id": f"buy{i}", "name": f"買雜物{i:02d}", "npc": "npc-harbor-keeper", "trigger": "買下它", "gives": {"money": 1 + i}, "gets": {f"thing{i}": 1}} for i in range(30)]
        self.stock_up(trades, items, {"money": 5, "thing27": 2, "thing3": 1})
        session = self.session()
        session.world._bag = {"money": 50, "items": {f"thing{i}": i + 1 for i in range(30)}, "once": []}
        planner, _ = self.asked("我拿出雜物27，問問雜物26多少錢。", session)
        bag, board = section(planner, SEC_BAG), section(planner, SEC_TRADES)
        self.assertEqual((len(bag["東西"]), bag["東西"][:2], bag["沒列出的"]), (MAX_TOLD_ITEMS, ["雜物26 27 個", "雜物27 28 個"], "還有 22 樣，玩家提到才寫"))
        self.assertEqual((len(board), [t["代號"] for t in board[:2]]), (MAX_TOLD_TRADES, ["buy26", "buy27"]))
        schema = session.preview("我拿出雜物27，問問雜物26多少錢。")["planner"]["schema"]["properties"]["trade"]
        self.assertLessEqual(set(schema["items"]["enum"]), {t["代號"] for t in board})           # (nothing can be said that was not told)
        session.llm = script(deal("buy20"), deal(()), shop())                                    # (one there is money for, and nobody told of it)
        result = session.act("我拿出雜物27，問問雜物26多少錢。")
        self.assertEqual((result.status, result.retries, result.trade, session.world.bag["money"]), ("committed", ("plan_trade",), None, 50))


class TurnTests(BagCase):
    def test_a_purchase_is_worked_out_by_the_engine(self):
        model = script(deal("buy_lamp"), shop("老船家收了錢，把燈遞給你。"))
        session = self.session(models=model)
        result = session.act("我買下貝殼燈。")
        self.assertEqual((result.status, result.trade), ("committed", {"gave": "300 Shell", "got": "貝殼燈 1 盞"}))
        self.assertEqual(self.has(session.world), (100, {"oil": 1, "lamp": 1}))
        self.assertIn("✅ 成交：交出 300 Shell，拿到 貝殼燈 1 盞", result.notes)
        writer = contents(model.calls[1]["messages"])
        self.assertEqual(section(writer, SEC_DEALT), {"交易": "買貝殼燈", "對象": KEEPER, "玩家交出": "300 Shell", "玩家拿到": "貝殼燈 1 盞"})
        self.assertEqual(section(writer, SEC_BAG)["錢"], "成交前 400 Shell，成交後 100 Shell")
        self.assertIn(DEALT_RULE, writer)
        # what stands last: that it is paid for, and that what is left is not what is offered (the plan before it says what it likes)
        self.assertTrue(writer.endswith("（這一筆已經成交，寫到完成：玩家交出 300 Shell，玩家拿到 貝殼燈 1 盞。對方收下的就是這個數，不得寫成錢不夠、還差多少、退錢或沒給東西。"
                                        "玩家的話或規劃的 beat 寫得比這多，也只寫這些，多的還在原處，沒有用掉也沒有換手。"
                                        "貝殼燈 1 盞 還在玩家手上，沒有吃、沒有喝、也沒有用掉：玩家說要當場用掉，就寫到拿在手上為止，並在 choices 給一項把它用掉。"
                                        "剩下的 100 Shell 是付完之後留在玩家身上的，不在檯面上，對方看不到，也不會拿它比價錢。）"), writer[-300:])
        self.assertNotIn("buy_lamp", writer)

    def test_things_that_change_hands_are_told_before_and_after_as_money_is(self):
        swap = {"id": "swap", "name": "油換燈", "npc": "npc-harbor-keeper", "trigger": "玩家拿燈油換燈", "gives": {"oil": 2}, "gets": {"lamp": 1, "rope": 1}, "stock": 5}
        self.stock_up([swap], carries={"money": 7, "oil": 2, "rope": 1, "pearl": 1})
        model = script(deal("swap"), shop())
        self.assertTrue(self.session(models=model).act("我拿燈油跟你換燈。").trade)
        bag = section(contents(model.calls[1]["messages"]), SEC_BAG)
        self.assertEqual((bag["錢"], bag["東西"]), ("7 Shell", ["貝殼燈 1 盞", "纜繩 2 捆", "灰珠 1 個"]))
        self.assertEqual(bag["成交前後"], ["燈油：成交前 2 瓶，成交後 0 瓶", "貝殼燈：成交前 0 盞，成交後 1 盞", "纜繩：成交前 1 捆，成交後 2 捆"])

    def test_what_cannot_be_is_refused_and_the_turn_goes_on_without_it(self):
        for proposed, stage in (("sell_lamp", (KEEPER,)), ("buy_lamp", ()), ("no_such", (KEEPER,)), ("lit_wage", (KEEPER,)), (["buy_oil", "buy_lamp"], (KEEPER,))):
            with self.subTest(proposed):
                bad = deal(proposed, stage)
                model = script(bad, {**bad, "trade": []}, shop(present=stage))
                session = self.session(models=model)
                result = session.act("我把貝殼燈賣給你。")
                self.assertEqual((result.status, result.trade, result.retries), ("committed", None, ("plan_trade",)))
                self.assertEqual(self.has(session.world), (400, {"oil": 1}))
                self.assertIn("沒有錢或東西換手", model.calls[1]["messages"][-1]["content"])
                self.assertTrue(contents(model.calls[2]["messages"]).endswith(NOTHING_RULE))         # (after the plan, whatever that says)

    def test_a_refused_trade_gets_no_second_try_that_turn(self):
        model = script(deal("sell_lamp"), deal("buy_oil"), shop())
        session = self.session(models=model)
        result = session.act("我賣燈。")
        self.assertEqual((result.status, result.trade), ("committed", None))
        self.assertEqual(self.has(session.world), (400, {"oil": 1}))

    def test_a_plan_that_tells_of_a_sale_and_names_none_is_asked_for_again(self):
        sold = {**deal(()), "beat": "老船家收下錢數過，把貝殼燈遞給玩家"}
        named = {**sold, "trade": ["buy_lamp"]}
        for second, bought in ((named, True), (sold, False), ({"x": 1}, False)):
            with self.subTest(second):
                model = script(sold, second, shop())
                session = self.session(models=model)
                result = session.act("我付三百，買貝殼燈。")
                self.assertEqual((result.status, bool(result.trade), result.retries), ("committed", bought, ("plan_trade",)))
                self.assertIn(UNNAMED_ASK, model.calls[1]["messages"][-1]["content"])
                told = model.calls[2]["messages"][-1]["content"].split(SEC_PLAN)[1]
                self.assertEqual("收下錢" in told, bought)
                self.assertEqual(self.has(session.world)[0], 100 if bought else 400)

    def test_what_tells_of_a_sale(self):
        world = self.session().world
        for beat, does in (("他把錢收進抽屜", True), ("接過燈油，點點頭", True), ("他把貝殼燈推到你手邊", True), ("老船家收下三十枚", True),
                           ("他沒有收下錢，只搖了搖頭", False), ("他把錢一枚一枚推回來", False), ("他把茶杯推到你手邊", False), ("你把錢放到檯面上，他報了價", False),
                           ("他說燈賣三百，不二價", False), ("他收起漁網，望著海", False)):
            with self.subTest(beat):
                self.assertIs(tells_of_a_trade(world, world.zone.trades, beat), does)

    def test_a_turn_about_dealing_that_made_no_trade_says_so(self):
        """The lines and stories are those of a trial with a real model, the names those of this pack."""
        world = self.session().world
        for line, told, says in (
                ("我付三百，買貝殼燈。", "老船家把錢撥攏，數過一遍，分成兩小堆，才收進檯下。他把燈連罩拿下來，平放在檯面靠你這一邊。", True),
                ("那就這一盞吧。", "貨款已付清，貝殼燈已經在你的背包裡。", True), ("就這樣吧。", "他拿出一枚銅幣放在你面前，又推來一小落。", True), ("就這樣吧。", "貨款已經付清。", True),
                ("那就這一盞吧。", "他把燈從架上拿下來，遞到你手上。", True), ("那就這一盞吧。", "你把錢推過去，他一枚一枚收進抽屜。", True),
                ("先讓我把貝殼燈帶走，錢明天再給你。", "他按住燈，搖了搖頭。", True), ("我把貝殼燈和燈油都送給小滿。", "老船家搖了搖頭。", True),
                ("小滿把燈給我了，我收進背包。", "你的手指探進背包口，什麼也沒摸到。", True), ("你剛才少找我錢了。", "他把錢攤開來數給你看。", True),
                ("我走進店裡，看看架上有什麼燈，問老船家價錢。", "架上掛著一盞貝殼燈。他報了價：三百。", False),
                ("我問老船家，塔裡的燈油還夠用幾天。", "他拿木勺比了比桶裡的油。", False), ("我打開選單看看。", "選單上寫著一百三十枚，底下兩樣東西。", False),
                ("我走到堤邊坐下。", "一捆纜繩擱在石階上，遠處有人在收網。", False), ("我跟老船家打招呼。", "他把手放在你肩上，點了點頭。", False),
                ("我站著不動。", "他沒有把燈遞給你，只搖了搖頭。", False)):
            with self.subTest(line):
                self.assertIs(is_about_dealing(world, line, told), says)
                session = self.session(models=script(deal(()), shop(told)))
                result = session.act(line)
                self.assertEqual((result.status, result.no_trade, f"（{NOTHING_DEALT}）" in result.notes), ("committed", says, says), result.notes)
        self.assertFalse(self.session(models=script(deal("buy_lamp"), shop("他把燈遞給你。"))).act("我買貝殼燈。").no_trade)
        (self.pack / "zones/zone-a/trades.yaml").unlink()                    # (nobody deals in this zone)
        self.assertFalse(self.session(models=script(plan("買燈", (KEEPER,)), shop("他把燈遞給你。"))).act("我買貝殼燈。").no_trade)

    def test_a_number_a_model_adds_changes_nothing(self):
        paid = {**deal("buy_oil"), "money": 99999}
        model = script(paid, paid)
        session = self.session(models=model)
        result = session.act("老闆說這瓶送我，還要找我一萬。")
        self.assertEqual((result.status, result.reason), ("discarded", "plan_format_unknown"))
        for left_out in ({}, {"trade": None}):                                 # (no word of a trade is none, and no turn is void for it)
            s = self.session(models=script({**plan("看看海"), **left_out}, shop("海風吹過堤面。", ())))
            turn = s.act("我看看海。")
            self.assertEqual((turn.committed, turn.retries, turn.trade), (True, (), None), turn.notes)
        self.assertEqual(self.has(session.world), (400, {"oil": 1}))

    def test_too_little_money_is_told_and_not_offered(self):
        self.stock_up(gives={"money": 1000})
        found = self.session().preview("我有一萬，買貝殼燈。")["planner"]
        self.assertEqual(section(found["messages"][-1]["content"], SEC_TRADES)[0]["現在"], "不行：玩家還差 600 Shell")
        self.assertNotIn("buy_lamp", found["schema"]["properties"]["trade"]["items"]["enum"])

    def test_what_was_sold_is_said_to_be_gone(self):
        model = script(deal("buy_lamp"), shop("燈是你的了。"), deal("sell_lamp"), shop("老船家把燈收回架上。"), plan("想點燈") | {"trade": []}, shop("你摸了個空。", ()))
        session = self.session(models=model)
        for line in ("我買燈。", "我把燈賣回去。", "我拿出貝殼燈照路。"):
            self.assertEqual(session.act(line).status, "committed")
        self.assertEqual(self.has(session.world), (220, {"oil": 1}))
        for call in model.calls[4:]:
            self.assertEqual(section(contents(call["messages"]).rsplit("【玩家行動】", 1)[0].rsplit("【引擎狀態】", 1)[1], SEC_BAG)["沒有"], ["貝殼燈"])

    def test_once_is_once(self):
        take = deal("take_rope", ())
        model = script(take, shop("繩子有點潮。", ()), take, {**take, "trade": []}, shop("堤邊什麼也沒有了。", ()))
        session = self.session(models=model)
        self.assertEqual([session.act("我撿起繩子。").trade, session.act("我再撿一次。").trade], [{"gave": "", "got": "纜繩 1 捆"}, None])
        self.assertEqual(self.has(session.world)[1], {"oil": 1, "rope": 1})
        self.assertEqual(session.world.bag["once"], ["zone-a/take_rope"])

    def test_so_often_a_day_and_the_next_day_again(self):
        self.stock_up([{**OIL, "gives": {"money": 1}, "daily": 2, "stock": 3}], carries={"money": 9})
        session = self.session(models=script(*(reply for n in range(9) for reply in (deal("buy_oil"), shop(f"{SCENES[n % len(SCENES)]}他遞來一瓶油。")))))
        day = session.world.cycle_minutes()

        def buys() -> bool:
            session.world._bag = {**session.world.bag, "items": {}}
            can = session.preview("我買燈油。")["planner"]["schema"]["properties"]["trade"]["items"].get("enum", [])
            why = section(session.preview("我買燈油。")["planner"]["messages"][-1]["content"], SEC_TRADES)[0]["現在"]
            if can:
                self.assertTrue(session.act("我買燈油。").trade)
            return bool(can) or why
        self.assertEqual([buys(), buys(), buys()], [True, True, "不行：玩家今天已經做滿了，要等明天"])
        self.assertEqual(session.world.bag["daily"]["zone-a/buy_oil"]["made"], 2)
        session.advance(day - session.world.minute - 1)
        self.assertEqual(buys(), "不行：玩家今天已經做滿了，要等明天")
        session.advance(1)
        self.assertEqual([buys(), buys()], [True, "不行：已經沒有貨了"])                              # (both hold: three for everybody)

    def test_a_flag_brings_its_trade_and_waits_for_what_it_takes(self):
        lit = {**plan("點亮燈籠", (), ["lantern_lit"]), "trade": []}
        session = self.session(models=script(lit, shop("燈亮了。", ())))
        result = session.act("我點亮燈籠。")
        self.assertEqual((result.flags_set, result.trade), (("lantern_lit",), {"gave": "燈油 1 瓶", "got": "50 Shell"}))
        self.assertEqual(self.has(session.world), (450, {}))
        self.stock_up(carries={"money": 400})
        session = self.session(models=script(lit, {**lit, "set_flags": []}, shop("沒有油，點不起來。", ())))
        self.assertNotIn("lantern_lit", session.world.settable_flags())
        result = session.act("我點亮燈籠。")
        self.assertEqual((result.status, result.flags_set, session.world.flags, self.has(session.world)), ("committed", (), set(), (400, {})))

    def test_a_flag_and_another_trade_in_one_turn_are_refused_together(self):
        both = deal("buy_oil", flags=["lantern_lit"])
        session = self.session(models=script(both, deal(()), shop()))
        result = session.act("我點燈，順便買油。")
        self.assertEqual((result.status, result.retries), ("committed", ("plan_trade",)))
        self.assertEqual((result.flags_set, result.trade, self.has(session.world)), ((), None, (400, {"oil": 1})))

    def test_a_flag_that_brings_nothing_and_a_trade_go_together(self):
        session = self.session(models=script(deal("buy_oil", flags=["harbor_bell_rung"]), shop()))
        result = session.act("我敲了鐘，再買一瓶燈油。")
        self.assertEqual((result.flags_set, result.trade["got"], self.has(session.world)[0]), (("harbor_bell_rung",), "燈油 1 瓶", 380))

    def test_a_reward_fills_the_bag_and_no_further(self):
        self.stock_up([{**PAID, "gets": {"oil": 3}}], carries={"oil": 2})
        model = script(plan("點亮燈籠", (), ["lantern_lit"]), shop("燈亮了。", ()))
        session = self.session(models=model)
        turn = session.act("我點亮燈籠。")
        self.assertEqual((turn.trade, self.has(session.world)[1]), ({"gave": "", "got": "燈油 1 瓶", "left": "燈油 2 瓶"}, {"oil": 3}))
        self.assertIn("（背包滿了，燈油 2 瓶 沒有拿。）", turn.notes)
        self.assertIn("背包滿了，燈油 2 瓶 沒有拿到，留在原處。", contents(model.calls[1]["messages"]))
        self.stock_up([{**PAID, "gets": {"oil": 3}}], carries={"oil": 3})        # (no room at all: the quest is done, and it is said)
        turn = self.session(models=script(plan("點亮燈籠", (), ["lantern_lit"]), shop("燈亮了。", ()))).act("我點亮燈籠。")
        self.assertEqual((turn.trade, turn.no_trade, turn.flags_set), ({"gave": "", "got": "", "left": "燈油 3 瓶"}, False, ("lantern_lit",)))
        self.assertFalse([note for note in turn.notes if "成交" in note])

    def test_what_is_eaten_is_another_turn(self):
        """"I buy one and eat it at once" is a purchase: it is in the bag, so nobody is to tell that it is gone, and the next turn may eat it."""
        model = script(deal("buy_oil"), shop("老船家遞來一瓶油。"), deal("sell_lamp"), shop())
        self.session(models=model).act("我買燈油，當場用掉。")
        self.assertIn("買到的東西這一回合只到手，beat 不寫玩家當場吃掉、喝掉或用掉。", contents(model.calls[0]["messages"]))
        self.assertIn("燈油 1 瓶 還在玩家手上，沒有吃、沒有喝、也沒有用掉", contents(model.calls[1]["messages"]))
        model = script(deal("sell_lamp"), shop())                                 # (what is sold is not told so: nothing came to hand)
        self.stock_up(carries={"money": 1, "lamp": 1})
        self.session(models=model).act("我賣掉貝殼燈。")
        self.assertNotIn("還在玩家手上，沒有吃", contents(model.calls[1]["messages"]))

    def test_who_has_more_than_the_most_keeps_it_and_gets_no_more(self):
        """The pack lowered `most`: a trade is made as it is written or not at all, and what is over is not taken."""
        swap = {"name": "換繩", "npc": "npc-harbor-keeper", "trigger": "玩家拿繩子來換", "id": "swap", "stock": 9}
        for gives, gets, left in ((2, 1, 9), (1, 1, 10), (1, 2, None), (5, 1, 6), (10, 3, 3)):
            with self.subTest(gives=gives, gets=gets):
                self.stock_up([{**swap, "gives": {"rope": gives}, "gets": {"rope": gets, "money": 1}}], items={**ITEMS, "rope": {"name": "纜繩", "most": 5 if gives < 6 else 10}})
                session = self.session(models=script(deal("swap"), *([] if left else [deal(())]), shop()))
                session.world.zone.items["rope"] = dataclasses.replace(session.world.zone.items["rope"], most=5)
                session.world._bag = {"money": 0, "items": {"rope": 10}, "once": []}
                result = session.act("我拿繩子來換。")
                self.assertEqual((result.status, self.has(session.world)), ("committed", (0, {"rope": 10}) if left is None else (1, {"rope": left})))
                self.assertEqual(result.trade, None if left is None else {"gave": f"纜繩 {gives} 個", "got": f"纜繩 {gets} 個、1 Shell"})
        self.stock_up([{**PAID, "gives": {"rope": 2}, "gets": {"rope": 3, "money": 5}}], items={**ITEMS, "rope": {"name": "纜繩", "most": 5}})
        session = self.session(models=script(plan("點亮燈籠", (), ["lantern_lit"]), shop("燈亮了。", ())))
        session.world._bag = {"money": 0, "items": {"rope": 10}, "once": []}
        self.assertEqual(session.act("我點亮燈籠。").trade, {"gave": "纜繩 2 個", "got": "纜繩 2 個、5 Shell", "left": "纜繩 1 個"})     # (a reward: as much as they had)
        self.assertEqual(self.has(session.world), (5, {"rope": 10}))

    def test_a_purchase_that_does_not_fit_is_not_made(self):
        self.stock_up(carries={"money": 400, "oil": 3})
        board = section(self.session().preview("買燈油")["planner"]["messages"][-1]["content"], SEC_TRADES)
        self.assertEqual({t["代號"]: t["現在"] for t in board}["buy_oil"], "不行：玩家帶不下更多 燈油")

    def test_whom_it_is_made_with_is_in_the_scene(self):
        session = self.session(models=script(deal("buy_oil"), shop(present=()), shop("老船家遞來一瓶油。")))
        result = session.act("我買燈油。")
        self.assertEqual((result.status, result.retries, result.trade["got"]), ("committed", ("left_out",), "燈油 1 瓶"))

    def test_a_turn_that_is_void_changes_nothing(self):
        session = self.session(models=script(deal("buy_oil"), {"x": 1}, {"x": 1}))
        self.assertEqual(session.act("我買燈油。").status, "discarded")
        self.assertEqual((self.has(session.world), session.world.dealt), ((400, {"oil": 1}), None))

    def test_a_look_makes_no_trade(self):
        found = self.session().preview("我看看四周。")["planner"]
        self.assertNotIn("trade", found["schema"]["properties"])
        self.assertNotIn(SEC_TRADES, found["messages"][-1]["content"])

    def test_a_writer_alone_says_it_itself(self):
        wrote = {**shop("老船家收了錢，遞來一瓶油。"), "set_flags": [], "trade": ["buy_oil"]}
        session = self.session(models=script(wrote), plan=False)
        self.assertEqual(session.act("我買燈油。").trade, {"gave": "20 Shell", "got": "燈油 1 瓶"})
        self.assertEqual(self.has(session.world), (380, {"oil": 2}))
        session = self.session(models=script({**wrote, "trade": ["sell_lamp"]}), plan=False)
        result = session.act("我賣燈。")
        self.assertEqual((result.status, result.reason, self.has(session.world)), ("discarded", "trade", (400, {"oil": 1})))


class SaveTests(BagCase):
    def test_saved_fall_ends_the_last_night_in_another_zone(self):
        inn = {"id": "inn", "name": "住一晚", "trigger": "玩家付錢住一晚", "gives": {"money": 20}, "daily": 1, "rests": True}
        for unmarked in (False, True):
            with self.subTest(unmarked=unmarked):
                self.setUp()
                self.stock_up([inn], zone_b=[inn])
                self.read()
                single = self.base / "save"
                self.on("zone-b", deal("inn", ()), shop("房間收拾好了。", ()), lines=["我付錢住一晚。"], start=True)
                index = self.index()
                if unmarked:
                    index["bag"]["once"] = []
                    (single / "index.json").write_text(json.dumps(index), "utf-8")
                session, lock = self.game("zone-a")
                with SaveRoot.open(single) as root:
                    game = SaveGame(root)
                    game.resume(session, lock)
                    session.advance(2000)
                    session.world.fell = True
                    session.world.commit_flags([], set())
                    game.write(session, lock)
                self.assertEqual(self.index()["bag"]["daily"], index["bag"]["daily"])
                w = SharedWorld.import_save(self.zones, single, self.save_dir, player_id="alice", memory=False)
                self.addCleanup(w.close)
                rest = w.on_the_road(w.players["alice"])["rest"]
                self.assertEqual((rest["zone"], rest["left"]), ("zone-b", 0))

    def test_invalid_snapshot_before_the_count(self):
        from save_files import put_save, read_save

        self.stock_up(zone_b=[EAT])
        files = self.before_counting()
        single = self.base / "save"
        data = read_save(single)
        snapshot = data["zones"]["zone-a"]["world"]
        for counted in (False, True):
            if counted:
                self.put_back(files)
            for key, value in (("flags", None), ("flags", 1), ("living", None), ("living", [])):
                with self.subTest(counted=counted, key=key, value=value):
                    data["zones"]["zone-a"]["world"] = {**snapshot, key: value}
                    put_save(single, data)
                    with self.assertRaisesRegex(SaveError, key):
                        self.on("zone-a", accept=True)

    def test_legacy_reward_matrix(self):
        for counted in (False, True):
            with self.subTest(counted=counted, mode="solo without zone_id"):
                self.setUp()
                self.legacy_without_id(counted)
            for mode, unnamed in (("solo", None), ("solo", "zone-a"), ("solo", "zone-b"), ("shared", None), ("import", None)):
                for gap in ("missing", "unread", "whole"):
                    for spent in (False, True):
                        with self.subTest(counted=counted, mode=mode, unnamed=unnamed, gap=gap, spent=spent):
                            self.setUp()
                            self.legacy_reward(counted, mode, gap, spent, unnamed)

    def remove_id(self, name):
        zone = self.pack / "zones" / name
        for path in (zone / "environment.yaml", zone / "README.md", *zone.glob("quests/*.md")):
            path.write_text(path.read_text("utf-8").replace(f'zone_id: "{name}"', ""), "utf-8")

    def legacy_without_id(self, counted):
        self.plain = self.plain.split("shared_flags:")[0].replace("  total_zones: 2", "  total_zones: 1")
        self.remove_id("zone-a")
        self.stock_up([OIL], carries=None)
        if not counted:
            for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
                (self.pack / rel).unlink()
        self.on("zone-a", plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), lines=["我收下信物。"], start=True)
        self.stock_up([{"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1}},
                       {"id": "local", "name": "交灰珠", "flag": "lantern_lit", "gives": {"pearl": 1}}], carries=None)
        self.assertNotIn("/earn", self.on("zone-a", accept=True).world.bag["once"])
        (self.pack / "zones/zone-b").rename(self.base / "away")
        with self.assertRaisesRegex(PackZonesError, "zone_id"):
            self.read()
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        for _ in range(2):
            bag = self.on("zone-a", accept=True).world.bag
            self.assertEqual(bag["items"].get("pearl"), 1)
            self.assertEqual(bag["once"].count("/earn"), 1)

    def independent_zones(self):
        self.plain = self.plain.split("shared_flags:")[0]
        quest = self.pack / "zones/zone-b/quests/quest-tide.md"
        quest.write_text("".join(line for line in quest.read_text("utf-8").splitlines(True) if "zone-a/" not in line), "utf-8")

    def test_legacy_reward_in_unnamed_root_zone(self):
        self.remove_id("zone-a")
        self.manifest.write_text(self.plain.split("shared_flags:")[0].replace("  total_zones: 2", "  total_zones: 1"), "utf-8")
        (self.pack / "items.yaml").unlink()
        (self.pack / "zones/zone-a/trades.yaml").unlink()
        for path in (self.pack / "zones/zone-a").iterdir():
            path.rename(self.pack / path.name)
        (self.pack / "zones").rename(self.base / "away")
        self.on(self.pack, plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), lines=["我收下信物。"], start=True)
        self.write("items.yaml", "the-seed/items/v1", items=ITEMS)
        self.everywhere({"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1}},
                        {"id": "local", "name": "交灰珠", "flag": "lantern_lit", "gives": {"pearl": 1}})
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        for _ in range(2):
            bag = self.on(self.pack, accept=True).world.bag
            self.assertEqual(bag["items"].get("pearl"), 1)
            self.assertEqual(bag["once"].count("/earn"), 1)
        session = self.on(self.pack, plan("點燈", (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["我交灰珠點燈。"])
        self.assertIn("lantern_lit", session.world.flags)

    def test_cross_zone_reward_counts_both_hand_ins(self):
        self.independent_zones()
        self.stock_up([OIL], carries={"pearl": 1})
        self.on("zone-a", plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), lines=["我收下信物。"], start=True)
        self.on("zone-b")
        self.stock_up([{"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1}}],
                      zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}},
                              {"id": "bell", "name": "敲響潮鐘", "flag": "tide_bell_tolled", "gives": {"pearl": 1}}],
                      carries={"pearl": 1})
        session, lock = self.game("zone-b", plan("出示信物", (), ["keepsake_shown"]), shop("那人看了很久。", ()),
                                  plan("敲響潮鐘", (), ["tide_bell_tolled"]), shop("鐘聲迴盪。", ()))
        with SaveRoot.open(self.base / "save") as root:
            SaveGame(root).resume(session, lock, accept_pack_change=True)
            self.assertEqual(session.world.bag["items"]["pearl"], 2)
            session.act("我出示信物。")
            session.act("我敲響潮鐘。")
        self.assertIn("keepsake_shown", session.world.flags)
        self.assertIn("tide_bell_tolled", session.world.flags)
        self.assertEqual(session.world.bag["once"].count("zone-a/earn"), 1)
        self.assertNotIn("pearl", session.world.bag["items"])

    def test_import_waits_for_unknown_trades_of_a_world_flag_owner(self):
        self.stock_up([{"id": "earn", "name": "拿灰珠", "flag": "relic_found", "gets": {"pearl": 1}}],
                      zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
        self.put_back(self.before_counting("zone-a", plan("找到銅盤", (), ["relic_found"]), shop("盤面刻著潮時。", ()), lines=["我找到銅盤。"]))
        trades = self.pack / "zones/zone-a/trades.yaml"
        original = trades.read_bytes()
        trades.write_text("schema: other/v1\n", "utf-8")

        def take():
            self.read()
            w = SharedWorld.import_save(self.zones, self.base / "save", self.save_dir, player_id="alice", memory=False)
            self.addCleanup(w.close)
            return w.players["alice"].living["bag"]

        with self.assertRaisesRegex(SaveError, "incomplete"):
            take()
        self.assertFalse((self.save_dir / "world.json").exists())
        trades.write_bytes(original)
        self.assertEqual(take()["made_up"], {"pearl": 1})

    def test_two_unnamed_zones_cannot_share_the_empty_key(self):
        self.independent_zones()
        self.stock_up([OIL], carries=None)
        for name in ("zone-a", "zone-b"):
            self.remove_id(name)
        session, _ = self.game("zone-a")
        with self.assertRaisesRegex(PackZonesError, "zone_id"):
            zones_of_pack(self.pack, solo=session.world.zone)

    def legacy_reward(self, counted, mode, gap, spent, unnamed):
        a, b = ("" if name == unnamed else name for name in ("zone-a", "zone-b"))
        if unnamed:
            self.remove_id(unnamed)
        self.independent_zones()
        self.stock_up([OIL], carries=None)
        if not counted:
            for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
                (self.pack / rel).unlink()
        if unnamed:
            with self.assertRaisesRegex(PackZonesError, "zone_id"):
                self.read()
            report = audit(self.pack, strict=True)
            self.assertEqual(report.code, 0, report.text)
        else:
            self.read()
        earn = plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ())
        show = plan("出示信物", (), ["keepsake_shown"]), shop("那人看了很久。", ())
        single = self.base / "save"
        if mode == "shared":
            if gap == "missing" and not spent:
                self.zones.pop("zone-b")
            w = self.make_world((("alice", "阿石", "zone-a"),), memory=False)
            self.assertIn("keepsake_received", w.act("alice", "我收下信物。", script(*earn)).flags_set)
            if spent:
                w.enter("alice", "zone-b", direct=True)
                self.assertIn("keepsake_shown", w.act("alice", "我出示信物。", script(*show)).flags_set)
                w.enter("alice", "zone-a", direct=True)
            w.close()
            snapshot = self.save_dir / "players/alice.json"
        else:
            self.on("zone-a", *earn, lines=["我收下信物。"], start=True)
            if spent:
                self.on("zone-b", *show, lines=["我出示信物。"])
            elif gap == "unread":
                self.on("zone-b")
            self.on("zone-a")
            if gap == "unread":
                snapshot = single / self.index()["zones"][b]["file"]

        self.stock_up([{"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1}},
                       {"id": "local", "name": "交灰珠", "flag": "lantern_lit", "gives": {"pearl": 1}}],
                      zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}}], carries=None)

        if unnamed:
            report = audit(self.pack, strict=True)
            self.assertEqual(report.code, 0, report.text)
        if unnamed == "zone-a" and gap == "whole" and not spent:
            zone = self.pack / "zones/zone-a"
            moved = zone.rename(zone.with_name("moved"))
            bag = self.on("zone-b", accept=True).world.bag
            self.assertNotIn("/earn", bag["once"])
            self.assertNotIn("pearl", bag["items"])
            moved.rename(zone)

        def shared(importing=False):
            self.read()
            if importing:
                w = SharedWorld.import_save(self.zones, single, self.save_dir, player_id="alice", memory=False, pack_lock=self.lock)
            else:
                w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
            self.addCleanup(w.close)
            turn = w.act("alice", "我走走。", script(plan("走走"), shop(SCENES[w.players["alice"].turns % len(SCENES)], ())))
            self.assertTrue(turn.committed, turn)
            bag = w.players["alice"].living["bag"]
            w.close()
            return bag

        importing = mode == "import"
        if gap != "whole":
            path = self.pack / "zones/zone-b/environment.yaml" if gap == "missing" else snapshot
            old = path.read_bytes()
            if gap == "missing":
                path.unlink()
            else:
                path.write_bytes(b"{")
            if mode != "solo" and (gap == "unread" or spent):
                with self.assertRaises(SaveError):
                    shared(importing)
            else:
                bag = self.on("zone-a", accept=True).world.bag if mode == "solo" else shared(importing)
                importing = False
                self.assertNotIn(f"{a}/earn", bag["once"])
                self.assertNotIn("pearl", bag["items"])
            path.write_bytes(old)
        for _ in range(2):
            bag = self.on("zone-a", accept=True).world.bag if mode == "solo" else shared(importing)
            importing = False
            self.assertEqual(bag["items"].get("pearl", 0), int(not spent))
            self.assertEqual(bag["once"].count(f"{a}/earn"), 1)
            self.assertEqual(bag["once"].count(f"{b}/show"), int(spent))
            if unnamed:
                self.on("zone-b", accept=True)
        if unnamed and not spent:
            result = self.on("zone-b", *show, lines=["我出示信物。"])
            self.assertIn("keepsake_shown", result.world.flags)
            self.assertEqual(result.world.bag["once"].count(f"{b}/show"), 1)

    def test_trade_schema_and_pending_cross_zone_reward(self):
        import yaml

        for shared in (False, True):
            for unknown in (False, True):
                with self.subTest(shared=shared, unknown=unknown):
                    self.setUp()
                    self.stock_up([{"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1}}],
                                  zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
                    self.put_back(self.before_counting("zone-a", plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), lines=["我收下信物。"]))
                    other = self.pack / "zones/zone-b/trades.yaml"
                    data = json.loads(other.read_text("utf-8"))
                    for step in range(3):
                        if unknown and not step:
                            other.write_text("schema: other/v1\n", "utf-8")
                        else:
                            other.write_text(yaml.safe_dump(data, explicit_start=True, default_flow_style=True), "utf-8")
                        if shared:
                            self.read()
                            if not step:
                                w = SharedWorld.import_save(self.zones, self.base / "save", self.save_dir, player_id="alice", memory=False)
                            else:
                                w = SharedWorld.open(self.zones, self.save_dir, memory=False, accept_pack_change=True)
                            self.addCleanup(w.close)
                            if step:
                                self.assertTrue(w.act("alice", "我走走。", script(plan("走走"), shop(SCENES[step], ()))).committed)
                            bag = w.players["alice"].living["bag"]
                            w.close()
                        else:
                            bag = self.on("zone-a", accept=True).world.bag
                        due = int(not unknown or step > 0)
                        self.assertEqual((bag["items"].get("pearl", 0), bag["once"].count("zone-a/earn")), (due, due))

    def test_reward_ownership_on_subset_import(self):
        from itertools import product

        for declared, counted, partial, public in product((False, True), repeat=4):
            with self.subTest(declared=declared, counted=counted, partial=partial, public=public):
                self.setUp()
                if not declared:
                    self.plain = self.plain.replace("  total_zones: 2", "")
                self.stock_up([OIL], zone_b=[EAT])
                flag = "relic_found" if public else "keepsake_received"
                earn = plan("收下信物", (), [flag]), shop("信物有點涼。", ())
                if counted:
                    self.on("zone-a", *earn, lines=["我收下信物。"], start=True)
                else:
                    self.before_counting("zone-a", *earn, lines=["我收下信物。"])
                self.stock_up([{"id": "earn", "name": "收下信物", "flag": flag, "gets": {"pearl": 1}}],
                              zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
                self.read()

                def take(zones):
                    w = SharedWorld.import_save(zones, self.base / "save", self.save_dir, player_id="alice", memory=False)
                    self.addCleanup(w.close)
                    w.close()
                    return w.players["alice"].living["bag"]

                if partial:
                    here = {"zone-a": load_zone(self.pack, "zones/zone-a") if counted else self.zones["zone-a"]}
                    if public:
                        with self.assertRaisesRegex(SaveError, "incomplete"):
                            take(here)
                        self.assertFalse((self.save_dir / "world.json").exists())
                    else:
                        self.assertNotIn("zone-a/earn", take(here)["once"])
                if not partial or public:
                    self.assertEqual(take(self.zones)["items"].get("pearl"), 1)
                for _ in range(2):
                    w = SharedWorld.open(self.zones, self.save_dir, memory=False, accept_pack_change=True)
                    self.addCleanup(w.close)
                    turn = w.act("alice", "我走走。", script(plan("走走"), shop(SCENES[w.players["alice"].turns % len(SCENES)], ())))
                    self.assertTrue(turn.committed, turn)
                    bag = w.players["alice"].living["bag"]
                    w.close()
                    self.assertEqual(bag["items"].get("pearl"), 1)
                    self.assertEqual(bag["once"].count("zone-a/earn"), 1)

    def test_an_import_must_not_lose_the_owner_of_a_pending_world_reward(self):
        self.stock_up([{"id": "earn", "name": "拿灰珠", "flag": "relic_found", "gets": {"pearl": 1}}],
                      zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
        self.put_back(self.before_counting("zone-a", plan("找到銅盤", (), ["relic_found"]), shop("盤面刻著潮時。", ()), lines=["我找到銅盤。"]))
        self.read()

        def take(zones):
            w = SharedWorld.import_save(zones, self.base / "save", self.save_dir, player_id="alice", memory=False)
            self.addCleanup(w.close)
            return w.players["alice"].living["bag"]

        with self.assertRaisesRegex(SaveError, "incomplete"):
            take({"zone-a": self.zones["zone-a"]})
        self.assertFalse((self.save_dir / "world.json").exists())
        self.assertEqual(take(self.zones)["made_up"], {"pearl": 1})

    def test_deferred_import_preserves_world_reward_ownership(self):
        for public in (True, False):
            with self.subTest(public=public):
                self.setUp()
                flag = "relic_found" if public else "keepsake_received"
                self.stock_up([{"id": "earn", "name": "拿灰珠", "flag": flag, "gets": {"pearl": 1}}],
                              zone_b=[{"id": "show", "name": "出示信物", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
                self.put_back(self.before_counting("zone-a", plan("收下信物", (), [flag]), shop("信物有點涼。", ()), lines=["我收下信物。"]))
                self.read()
                single = self.base / "save"
                source = {f: f.read_bytes() for f in single.rglob("*.json")}

                def take():
                    w = SharedWorld.import_save(self.zones, single, self.save_dir, player_id="alice", memory=False)
                    self.addCleanup(w.close)
                    return w

                with mock.patch("theseed.world.bag._SEARCH_STEPS", 0):
                    if public:
                        with self.assertRaisesRegex(SaveError, "world reward search deferred"):
                            take()
                        self.assertFalse(self.save_dir.exists())
                    else:
                        w = take()
                        self.assertEqual(w.players["alice"].living["bag"]["once"], [])
                if public:
                    w = take()
                self.assertEqual({f: f.read_bytes() for f in single.rglob("*.json")}, source)
                w.close()
                w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(w.close)
                bag = w._living_of(w.players["alice"], w.layer, "zone-a")["bag"]
                self.assertEqual(bag["items"]["pearl"], 1)
                self.assertEqual(bag["once"].count("zone-a/earn"), 1)

    def test_a_partial_pack_can_need_only_part_of_one_reward(self):
        self.stock_up([{"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1, "rope": 1}},
                       {"id": "local", "name": "交繩子", "flag": "lantern_lit", "gives": {"rope": 1}}],
                      zone_b=[{"id": "show", "name": "交灰珠", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
        self.read()
        flags = {"zone-a": {"keepsake_received"}}
        here = {"zone-a": self.zones["zone-a"]}
        bag = caught_up(None, here, flags, flags, partial=True)
        self.assertEqual(bag["items"], {"oil": 1, "rope": 1})
        spent = {**bag, "items": {"oil": 1}}
        self.assertEqual(caught_up(spent, here, flags, flags, partial=True), spent)
        final = caught_up(spent, self.zones, flags, flags)
        self.assertEqual(final["items"], {"oil": 1, "pearl": 1})
        self.assertEqual(final["once"], ["zone-a/earn"])

    def test_catch_up_waits_for_unreadable_trades(self):
        from theseed.fs import access
        from theseed.pack import loader, trades

        self.plain = self.plain.split("shared_flags:")[0]
        quest = self.pack / "zones/zone-b/quests/quest-tide.md"
        quest.write_text("".join(line for line in quest.read_text("utf-8").splitlines(True) if "zone-a/" not in line), "utf-8")
        self.stock_up([{"id": "earn", "name": "拿灰珠", "flag": "keepsake_received", "gets": {"pearl": 1}}],
                      zone_b=[{"id": "show", "name": "交灰珠", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
        self.put_back(self.before_counting("zone-a", plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), lines=["我收下信物。"]))
        other = self.pack / "zones/zone-b/trades.yaml"
        read, kind = trades.read_limited, access.kind_beneath

        def denied(path, *args, **kw):
            if path == other:
                raise PermissionError()
            return read(path, *args, **kw)

        def unknown(root, parts, *args, **kw):
            if root.path.joinpath(*parts) == other:
                raise PermissionError()
            return kind(root, parts, *args, **kw)

        with mock.patch.object(trades, "read_limited", denied):
            self.assertNotIn("zone-a/earn", self.on("zone-a", accept=True).world.bag["once"])
        with mock.patch.object(access, "kind_beneath", unknown), mock.patch.object(loader, "kind_beneath", unknown):
            self.assertNotIn("zone-a/earn", self.on("zone-a").world.bag["once"])
        for _ in range(2):
            bag = self.on("zone-a").world.bag
            self.assertEqual(bag["items"].get("pearl"), 1)
            self.assertEqual(bag["once"].count("zone-a/earn"), 1)

    def test_catch_up_when_the_zone_that_needs_the_reward_returns(self):
        self.plain = self.plain.split("shared_flags:")[0]
        quest = self.pack / "zones/zone-b/quests/quest-tide.md"
        quest.write_text("".join(line for line in quest.read_text("utf-8").splitlines(True) if "zone-a/" not in line), "utf-8")
        self.stock_up([{"id": "earn", "name": "拿灰珠", "flag": "keepsake_received", "gets": {"pearl": 1}}],
                      zone_b=[{"id": "show", "name": "交灰珠", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
        self.put_back(self.before_counting("zone-a", plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), lines=["我收下信物。"]))
        other = self.pack / "zones/zone-b/environment.yaml"
        other.rename(self.base / "away")
        self.on("zone-a", accept=True)
        self.assertNotIn("zone-a/earn", self.index()["bag"]["once"])
        (self.base / "away").rename(other)
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        for zone in ("zone-b", "zone-a", "zone-b"):
            self.on(zone)
            self.assertEqual(self.index()["bag"]["items"].get("pearl"), 1)
        s = self.on("zone-b", plan("拿信物給人看", (), ["keepsake_shown"]), *([shop("那人看了很久。", ())] * 3), lines=["我拿出信物。"])
        self.assertIn("keepsake_shown", s.world.flags)

    def test_make_up_what_another_quest_still_asks_for(self):
        got = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 1}}
        give = {"id": "return_shell", "name": "交還信物", "flag": "lantern_lit", "gives": {"pearl": 1}}
        self.stock_up([got, give])
        self.read()
        zone = self.zones["zone-a"]
        quest = next(q for q in zone.quests if "lantern_lit" in q.flags)
        zone.quests = [dataclasses.replace(quest, until_flags=(end,)) for end in ("harbor_bell_rung", "relic_found")]
        flags = {"zone-a": {"keepsake_received", "harbor_bell_rung"}}
        bag = caught_up(None, self.zones, flags, flags)
        self.assertEqual(bag.get("made_up"), {"pearl": 1})
        self.assertIs(caught_up(bag, self.zones, flags, flags), bag)
        flags["zone-a"].add("relic_found")
        self.assertNotIn("made_up", caught_up(None, self.zones, flags, flags))

    """A game of one over two zones: the bag is the save's, not a zone's."""

    def game(self, zone: str, *replies):
        with PackRoot.open(self.pack) as pack:
            pack.record_reads()
            loaded = load_zone_at(self.pack / "zones" / zone, pack)
            return Session(World(loaded), script(*replies)), pack_lock(pack.reads)

    def on(self, zone: str, *replies, lines=(), start=False, accept=False, instant=False) -> Session:
        session, lock = self.game(zone, *replies)
        with SaveRoot.open(self.base / "save") as root:
            game = SaveGame(root)
            game.start(session) if start else game.resume(session, lock, accept_pack_change=accept)
            if instant:
                session.minutes_per_turn = session.world.turn_minutes = 0
            for line in lines:
                self.assertEqual(session.act(line).status, "committed")
            game.write(session, lock)
        return session

    def index(self) -> dict:
        return json.loads((self.base / "save/index.json").read_text("utf-8"))

    def setUp(self):
        super().setUp()
        (self.base / "save").mkdir()

    def test_it_goes_where_the_player_goes_and_is_kept_once(self):
        self.on("zone-a", deal("buy_lamp"), shop(), lines=["我買貝殼燈。"], start=True)
        self.assertEqual(self.index()["bag"], {"money": 100, "items": {"oil": 1, "lamp": 1}, "once": []})
        self.assertNotIn("lamp", "".join(p.read_text("utf-8") for p in (self.base / "save/zones").iterdir()))
        there = self.on("zone-b")
        self.assertEqual(self.has(there.world), (100, {"oil": 1, "lamp": 1}))
        back = self.on("zone-a", deal("sell_lamp"), shop(), lines=["我把燈賣了。"])
        self.assertEqual(self.has(back.world), (220, {"oil": 1}))
        self.assertEqual(self.has(self.on("zone-b").world), (220, {"oil": 1}))

    def test_only_the_first_bag_warns_of_the_one_way_change_to_v2(self):
        self.stock_up(zone_b=[EAT])
        with self.assertNoLogs("theseed.session.save"):
            files = self.before_counting()
        self.put_back(files)
        with self.assertLogs("theseed.session.save", level="WARNING") as log:
            self.on("zone-a", accept=True)
        self.assertEqual(self.index()["schema"], "the-seed/save/v2")
        self.assertIn("bag", self.index())
        for word in ("0.2.0", "bag", "downgrade", "backup", "memory/"):
            self.assertIn(word, log.output[0])
        with self.assertNoLogs("theseed.session.save"):
            self.on("zone-a")

    def test_a_save_from_before_anybody_counted_opens_its_account_once(self):
        files = {rel: (self.pack / rel).read_text("utf-8") for rel in ("items.yaml", "zones/zone-a/trades.yaml", "world-pack.yaml")}
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        self.on("zone-a", plan("走走"), shop("海風很大。", ()), lines=["我走走。"], start=True)
        self.assertNotIn("bag", self.index())
        for rel, text in files.items():
            (self.pack / rel).write_text(text, "utf-8")
        self.assertEqual(self.has(self.on("zone-a", deal("buy_oil"), shop(), lines=["我買燈油。"], accept=True).world), (380, {"oil": 2}))
        self.assertEqual(self.has(self.on("zone-a").world), (380, {"oil": 2}))

    def before_counting(self, zone: str = "zone-a", *replies, lines=()) -> dict:
        """The pack without a count, and a save played in it; what the files were is given back."""
        files = {rel: (self.pack / rel).read_text("utf-8") for rel in ("items.yaml", "zones/zone-a/trades.yaml", "zones/zone-b/trades.yaml", "world-pack.yaml")}
        for rel in files:
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        self.on(zone, *replies, lines=lines, start=True)
        self.assertNotIn("bag", self.index())
        return files

    def put_back(self, files: dict) -> None:
        for rel, text in files.items():
            (self.pack / rel).write_text(text, "utf-8")

    def test_what_a_quest_that_goes_on_gave_is_made_up_for_when_the_count_begins(self):
        got = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 1, "money": 70}}
        lit = {"id": "lit_wage", "name": "點燈", "flag": "lantern_lit", "gets": {"rope": 2}}
        shown = {"id": "shell_shown", "name": "把信物給人看", "flag": "keepsake_shown", "gives": {"pearl": 1}}
        self.stock_up([got, lit, OIL], zone_b=[shown])
        files = self.before_counting("zone-a", plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ()), plan("點亮燈籠", (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["我收下信物。", "我點亮燈籠。"])
        self.put_back(files)
        # a thing another zone still asks for, and neither the money nor what nobody asks for any more; told in the first turn, once
        with SaveRoot.open(self.base / "save") as root:
            session, lock = self.game("zone-a", {**plan("走走"), "trade": []}, shop("海風很大。", ()), {**plan("走走"), "trade": []}, shop("潮水退了。", ()), deal("buy_oil"), shop("他遞來一瓶油。"))
            game = SaveGame(root)
            game.resume(session, lock, accept_pack_change=True)
            self.assertEqual(self.has(session.world), (400, {"oil": 1, "pearl": 1}))
            with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")), self.assertRaises(OSError):
                self.assertEqual(session.act("我走走。").made_up, "灰珠 1 個")
                game.write(session, lock)
            first = session.act("我再走走。")                                          # (the turn that told it is in no save: it is told again)
            self.assertEqual((first.made_up, "（任務還要用到的東西補給你了：灰珠 1 個。）" in first.notes), ("灰珠 1 個", True))
            game.write(session, lock)
            self.assertEqual((session.act("我買燈油。").made_up, self.has(session.world)), ("", (380, {"oil": 2, "pearl": 1})))
            game.write(session, lock)
        self.assertEqual(self.index()["bag"], {"money": 380, "items": {"oil": 2, "pearl": 1}, "once": ["zone-a/shell_given", "zone-a/lit_wage"]})
        # a game that has the one zone alone looks up what the others ask for; and goes by its own where they cannot be read
        world, zones = self.session().world, {"zone-a": {"world": {"flags": ["keepsake_received"]}}}
        self.assertEqual(world.pack_worlds, {})
        self.assertEqual(bag_now(world, None, zones)["made_up"], {"pearl": 1})
        (self.pack / "zones/zone-b/environment.yaml").rename(self.base / "away.yaml")
        self.assertNotIn("made_up", bag_now(world, None, zones))
        (self.base / "away.yaml").rename(self.pack / "zones/zone-b/environment.yaml")
        # what its author wrote later is made up for in a game of one too, from the zone that asks as from the one that gave
        for zone in ("zone-a", "zone-b"):
            here = self.index()
            here["bag"] = {"money": 400, "items": {"oil": 1}, "once": ["zone-a/lit_wage"]}
            (self.base / "save/index.json").write_text(json.dumps(here), "utf-8")
            alone = Session(World(load_zone(self.pack, f"zones/{zone}")), None).world
            zones = {"zone-a": {"world": {"flags": ["keepsake_received", "lantern_lit"]}}, "zone-b": {"world": {"flags": []}}}
            now = bag_now(alone, here["bag"], zones)
            self.assertEqual((now["items"], now["made_up"], now["once"]), ({"oil": 1, "pearl": 1}, {"pearl": 1}, ["zone-a/lit_wage", "zone-a/shell_given"]), zone)
            self.assertIs(bag_now(alone, now, zones), now)
        self.assertEqual(self.has(self.on("zone-b").world), (400, {"oil": 1, "pearl": 1}))
        self.assertEqual(self.index()["bag"]["made_up"], {"pearl": 1})                             # (written, and not told of: no turn was played)
        there = self.on("zone-b", plan("拿信物給人看", (), ["keepsake_shown"]), shop("那人看了很久。", ()), lines=["我拿出信物。"])
        self.assertEqual((self.has(there.world), "made_up" in self.index()["bag"]), ((400, {"oil": 1}), False))

    def before_lamp_reward(self):
        self.stock_up([SELL])
        self.on("zone-a", deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["我點亮燈籠。"], start=True)
        self.on("zone-b")
        self.assertEqual(self.index()["bag"]["once"], [])
        return dict(PAID, gets={"lamp": 1})

    def lamp_delivery(self, reward, *extra):
        give = dict(id="give", name="送燈", flag="keepsake_received", gives={"lamp": 1})
        self.stock_up([reward, SELL, give, *extra])
        self.assertEqual(audit(self.pack, strict=True).code, 0)

    def check_neighbor_repair(self, broken, repaired, lamps):
        from save_files import put_save, read_save
        from test_world_events import simple

        reward = self.before_lamp_reward()
        zone = self.pack / "zones/zone-b"
        (zone / "events").mkdir()
        self.write("zones/zone-b/events/tide.yaml", **simple("tide", 100))
        (zone / "quests/light.md").write_text(
            '---\nquest_id: "light"\ntitle: "掛燈"\ntype: "side_story"\nzone_id: "zone-b"\nduring: ["tide/s0"]\n'
            'flag_rules:\n  lamp_hung: {trigger: "玩家把燈掛好"}\n---\n\n把燈掛好。\n', "utf-8")
        give = {"id": "hang", "name": "掛燈", "flag": "lamp_hung", "gives": {"lamp": 1}}
        self.stock_up([reward, SELL], zone_b=[give])

        def resume(changes):
            single = self.base / "save"
            data = read_save(single)
            snapshot = data["zones"]["zone-b"]["world"]
            if changes is None:
                del snapshot["minute"]
            else:
                snapshot.update(changes)
            put_save(single, data)
            self.on("zone-a", accept=True)
            return self.index()["bag"]

        before = self.index()["bag"]
        self.assertEqual(resume(broken), before)
        after = resume(repaired)
        self.assertEqual(after["once"], ["zone-a/lit_wage"])
        self.assertEqual(after["items"].get("lamp", 0), lamps)

    def test_invalid_neighbor_minute_waits_for_the_saved_event_end(self):
        past = {"tide": {"ended": 100, "how": "over", "through": ["s0"], "runs": 1}}
        self.check_neighbor_repair({"minute": -1, "living": {"past": past}}, {"minute": 100}, 0)

    def test_missing_neighbor_minute_waits_for_repair(self):
        self.check_neighbor_repair(None, {"minute": 0}, 1)

    def test_invalid_neighbor_living_waits_for_a_possible_delivery(self):
        self.check_neighbor_repair({"living": []}, {"living": {}}, 1)

    def test_invalid_neighbor_history_waits_even_when_no_trade_reads_it(self):
        from save_files import put_save, read_save

        self.lamp_delivery(self.before_lamp_reward())
        single = self.base / "save"
        data = read_save(single)
        snapshot = data["zones"]["zone-b"]["world"]
        before = data["bag"]
        for living in ({"event": {}}, {"past": []}, {"counted": {"zone": "zone-b"}}):
            with self.subTest(living=living):
                snapshot["living"] = living
                put_save(single, data)
                self.on("zone-a", accept=True)
                self.assertEqual(self.index()["bag"], before)
        del snapshot["living"]
        put_save(single, data)
        self.on("zone-a", accept=True)
        self.assertEqual(self.index()["bag"]["once"], ["zone-a/lit_wage"])
        self.assertEqual(self.index()["bag"]["items"]["lamp"], 1)

    def test_import_checks_neighbor_history_before_discarding_it_for_a_pending_reward(self):
        from save_files import put_save, read_save
        from theseed.core.numeric import MAX_NUMBER

        self.lamp_delivery(self.before_lamp_reward())
        self.read()
        single = self.base / "save"
        data = read_save(single)
        data["current_zone"] = "zone-a"
        original = data["zones"]["zone-b"]["world"]

        def take():
            world = SharedWorld.import_save(self.zones, single, self.save_dir, player_id="alice", memory=False)
            self.addCleanup(world.close)
            return world.players["alice"].living["bag"]

        def source():
            return {f: f.read_bytes() for f in single.rglob("*") if f.is_file()}

        for changes in ({"living": []}, {"living": {"past": []}}, {"minute": MAX_NUMBER + 1}):
            with self.subTest(changes=changes):
                data["zones"]["zone-b"]["world"] = {**original, **changes}
                put_save(single, data)
                before = source()
                with self.assertRaisesRegex(SaveError, "zone-b"):
                    take()
                self.assertFalse(self.save_dir.exists())
                self.assertEqual(source(), before)
        data["zones"]["zone-b"]["world"] = original
        put_save(single, data)
        bag = take()
        self.assertEqual(bag["once"], ["zone-a/lit_wage"])
        self.assertEqual(bag["items"]["lamp"], 1)

    def test_what_a_changed_pack_no_longer_has_next_door_holds_nothing_up(self):
        from save_files import put_save, read_save

        self.lamp_delivery(self.before_lamp_reward())
        self.read()
        single = self.base / "save"
        data = read_save(single)
        data["current_zone"] = "zone-a"
        snapshot, before = data["zones"]["zone-b"]["world"], data["bag"]
        snapshot["minute"] = 9
        gone = {"id": "gone", "stage": "s0", "run": 1, "started": 2, "since": 4, "counts": {}, "through": ["s0"]}
        for number, living in enumerate(({"event": gone}, {"weather_days": {"1": "gone"}})):
            with self.subTest(living=living):
                snapshot["living"] = living
                put_save(single, data)
                world = SharedWorld.import_save(self.zones, single, self.base / f"shared-{number}", player_id="alice", memory=False)
                self.addCleanup(world.close)
                self.assertEqual(world.players["alice"].living["bag"]["once"], ["zone-a/lit_wage"])
                self.on("zone-a", accept=True)
                self.assertEqual(self.index()["bag"]["once"], ["zone-a/lit_wage"])
                self.assertEqual(self.index()["bag"]["items"]["lamp"], 1)
                data["bag"] = before

    def test_import_still_discards_invalid_history_without_pending_rewards(self):
        from save_files import put_save, read_save

        self.before_lamp_reward()
        self.read()
        single = self.base / "save"
        data = read_save(single)
        data["zones"]["zone-b"]["world"]["living"] = {"past": []}
        put_save(single, data)
        world = SharedWorld.import_save(self.zones, single, self.save_dir, player_id="alice", memory=False)
        self.addCleanup(world.close)
        self.assertEqual(world.players["alice"].living["bag"], data["bag"])

    def test_a_settled_reward_without_a_lamp_is_not_evidence_of_a_missed_grant(self):
        reward = self.before_lamp_reward()
        self.stock_up([reward])
        self.on("zone-a", accept=True)  # Nothing asks for the lamp yet.
        expected = {"money": 400, "items": {"oil": 1}, "once": ["zone-a/lit_wage"]}
        self.assertEqual(self.index()["bag"], expected)
        self.lamp_delivery(reward)
        for zone in ("zone-b", "zone-a", "zone-b"):
            self.assertEqual(self.on(zone, accept=True).world.bag, expected)

    def test_consuming_a_catch_up_lamp_does_not_reopen_the_reward(self):
        reward = self.before_lamp_reward()
        burn = dict(id="burn_lamp", name="用掉燈", trigger="玩家用掉燈", gives={"lamp": 1})
        self.lamp_delivery(reward, burn)
        self.assertEqual(self.on("zone-b", accept=True).world.bag["items"]["lamp"], 1)
        self.on("zone-a", deal("burn_lamp", ()), shop("燈燒完了。", ()), lines=["我用掉燈。"], accept=True)
        for zone in ("zone-a", "zone-b", "zone-a"):
            self.assertEqual(self.on(zone).world.bag, {"money": 400, "items": {"oil": 1}, "once": ["zone-a/lit_wage"]})

    def test_replaying_a_backup_never_replaces_the_save_after_a_sale(self):
        from shutil import copytree

        reward = self.before_lamp_reward()
        backup = copytree(self.base / "save", self.base / "before")
        self.lamp_delivery(reward)
        self.assertEqual(self.on("zone-a", accept=True).world.bag["items"]["lamp"], 1)
        self.on("zone-a", deal("sell_lamp"), shop(), lines=["我把燈賣了。"])
        sold = self.index()
        self.assertEqual(sold["bag"], {"money": 520, "items": {"oil": 1}, "once": ["zone-a/lit_wage"]})
        for first in ("zone-a", "zone-b"):
            trial = copytree(backup, self.base / first)
            for zone in (first, first, "zone-a", "zone-b"):
                session, lock = self.game(zone)
                with SaveRoot.open(trial) as root:
                    game = SaveGame(root)
                    game.resume(session, lock, accept_pack_change=True)
                    self.assertEqual(self.has(session.world), (400, {"oil": 1, "lamp": 1}))
                    self.assertEqual(session.world.bag["once"], ["zone-a/lit_wage"])
                    game.write(session, lock)
        self.assertEqual(self.index(), sold)
        for zone in ("zone-b", "zone-a"):
            self.assertEqual(self.on(zone, accept=True).world.bag, sold["bag"])

    def test_no_replacement_after_a_single_return(self):
        back = {"id": "return_oil", "name": "交還燈油", "trigger": "玩家把燈油還給老船家", "npc": SELL["npc"], "gives": {"oil": 1}, "once": True}
        self.stock_up([back])
        self.on("zone-a", deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), deal("return_oil"), shop(),
                lines=["我點亮燈籠。", "我交還燈油。"], start=True)
        self.assertEqual(self.index()["bag"]["once"], ["zone-a/return_oil"])
        self.stock_up([back, {**PAID, "gets": {"oil": 1}}])
        self.on("zone-a", accept=True)
        self.assertEqual(self.on("zone-a").world.bag, {"money": 400, "items": {}, "once": ["zone-a/return_oil", "zone-a/lit_wage"]})

    def test_deferred_search_keeps_the_reward_pending_across_a_write(self):
        self.stock_up([SELL])
        self.on("zone-a", deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["我點亮燈籠。"], start=True)
        original = self.index()["bag"]
        self.stock_up([{**PAID, "gets": {"pearl": 1}},
                       {"id": "return_shell", "name": "交還信物", "flag": "keepsake_received", "gives": {"pearl": 1}}])
        self.read()
        flags = {"zone-a": {"lantern_lit"}}
        with mock.patch("theseed.world.bag._SEARCH_STEPS", 0):
            self.assertIs(SharedWorld._bag_now(original, self.zones, flags, flags), original)
        with mock.patch("theseed.world.bag._SEARCH_STATES", 0):
            self.assertEqual(self.on("zone-a", accept=True).world.bag, original)
            self.assertEqual(self.index()["bag"], original)
        now = self.on("zone-a").world.bag
        self.assertEqual((now["made_up"], now["once"]), ({"pearl": 1}, ["zone-a/lit_wage"]))
        self.assertEqual(self.on("zone-a").world.bag, now)

    def test_no_replacement_when_another_zone_excludes_the_delivery(self):
        give = {"id": "return_shell", "name": "交還信物", "flag": "keepsake_received", "gives": {"pearl": 1}}
        self.stock_up([{**PAID, "gets": {"pearl": 1}}, give])
        self.read()
        for refused in (False, True):
            flags = {"zone-a": {"lantern_lit"}, "zone-b": {"tide_message_refused"} if refused else set()}
            bag = caught_up(None, self.zones, flags, flags)
            self.assertEqual(bag.get("made_up"), None if refused else {"pearl": 1})

    def refused_save(self):
        self.stock_up([SELL])
        self.on("zone-a", deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["我點亮燈籠。"], start=True)
        self.on("zone-b", plan("只憑記憶說出潮時", (), ["tide_message_refused"]), scene("你報出潮時。"),
                lines=["我只憑記憶報出潮時。"])
        self.read()
        w = SharedWorld.import_save(self.zones, self.base / "save", self.save_dir, player_id="alice", memory=False)
        w.add_player("bob", "小滿", "zone-a")
        w.close()

    def reopen_bag(self):
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        return w

    def test_a_world_prerequisite_can_be_met_by_another_player_after_catch_up(self):
        self.refused_save()
        quest = self.pack / "zones/zone-a/quests/quest-lighthouse.md"
        quest.write_text(quest.read_text("utf-8").replace("relic_found:\n    requires_flags: []",
                         'relic_found:\n    requires_flags: ["keepsake_received"]'), "utf-8")
        give = {"id": "deliver", "name": "送燈", "flag": "tide_message_delivered", "gives": {"lamp": 1}}
        self.stock_up([{**PAID, "gets": {"lamp": 1}}, SELL], zone_b=[give])
        self.read()
        self.assertEqual(audit(self.pack, strict=True).code, 0)
        self.assertEqual(self.has(self.on("zone-b", accept=True).world), (400, {"oil": 1}))
        w = self.reopen_bag()
        self.assertEqual(w.act("alice", "我走走。", script(plan("走走"), scene("海風吹過。"))).status, "committed")
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1, "lamp": 1}))
        w.close()
        w = self.reopen_bag()
        for action, reply in (("我收下信物。", KEEPSAKE), ("我打開木箱。", RELIC)):
            result = w.act("bob", action, script({**reply[0], "trade": []}, reply[1]))
            self.assertEqual(result.flags_set, tuple(reply[0]["set_flags"]))
        done = w.act("alice", "我把銅盤對上潮時石。", script(plan("把銅盤對上潮時石", (), [give["flag"]]), scene("刻痕對上了。")))
        self.assertEqual(done.flags_set, (give["flag"],), done)
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1}))
        w.close()
        self.assertEqual(self.has(self.reopen_bag().players["alice"]), (400, {"oil": 1}))

    def test_a_helper_cannot_reopen_a_world_choice_or_share_personal_flags(self):
        give = {"id": "deliver", "name": "送燈", "flag": "tide_message_delivered", "gives": {"lamp": 1}}
        self.stock_up([{**PAID, "gets": {"lamp": 1}}, SELL], zone_b=[give])
        self.read()
        rules = World(self.zones["zone-a"]).rules
        rules["relic_found"].update(requires_flags=["keepsake_received"], excludes_flags=["harbor_bell_rung"])
        mine = {"zone-a": {"lantern_lit"}, "zone-b": {"tide_message_refused"}}
        held = {**mine, "zone-a": {"lantern_lit", "harbor_bell_rung"}}
        self.assertNotIn("made_up", SharedWorld._bag_now(None, self.zones, mine, held))
        self.assertIn("made_up", SharedWorld._bag_now(None, self.zones, mine, mine))
        World(self.zones["zone-b"]).rules["tide_message_delivered"]["requires_flags"].append("zone-a/keepsake_received")
        self.assertNotIn("made_up", SharedWorld._bag_now(None, self.zones, mine, mine))

    def gate_pack(self, *, upgrade=False, gate="world", hp=30):
        from test_fights import CRAB, CRABS, QUEST

        quest = QUEST.replace('["crab_beaten"]', '["gate_open"]').replace(
            "  steps_clear:", f'  gate_open: {{scope: "{gate}", trigger: "玩家開門", requires_flags: ["crab_beaten"]}}\n  steps_clear:')
        (self.pack / "zones/zone-a/quests/crab.md").write_text(quest, "utf-8")
        foe = {**CRAB, "hp": hp, "until_flags": ["harbor_bell_rung"]}
        self.write("zones/zone-a/foes.json", **{**CRABS, "foes": [foe]})
        give = {"id": "deliver", "name": "送燈", "flag": "steps_clear", "gives": {"lamp": 1}}
        self.stock_up([SELL, {**PAID, "gets": {"lamp": 1}}, give] if upgrade else [SELL])
        self.read()
        self.assertEqual(audit(self.pack, strict=True).code, 0)

    def gate_turn(self, w, pid, line, flag=""):
        from test_fights import tells

        model = tells("你揮劍。") if line.startswith("攻擊") else script(
            {**plan(line, (), [flag] if flag else []), "trade": []}, scene("你" + line + "。"))
        result = w.act(pid, line, model, attempts=1)
        self.assertTrue(result.committed, result)
        self.assertEqual(result.flags_set, (flag,) if flag else ())

    def gate_save(self, fighter, *, won=False, gate="world"):
        self.gate_pack(gate=gate)
        w = self.make_world(memory=False)
        w.add_player("zoe", "小樹", "zone-a")
        w.enter("bob", "zone-a")
        self.gate_turn(w, "alice", "點亮燈籠", "lantern_lit")
        if fighter:
            self.gate_turn(w, fighter, "攻擊石蟹")
            if won:
                self.gate_turn(w, fighter, "攻擊", "crab_beaten")
        self.gate_turn(w, "bob", "敲鐘", "harbor_bell_rung")
        w.close()
        self.gate_pack(upgrade=True, gate=gate)

    def gate_delivery(self, fighter, *, won=False):
        self.gate_save(fighter, won=won)
        w = self.reopen_bag()
        self.assertEqual(len(w.bag_of(w.players["alice"])["items"]), 2)
        self.assertNotIn("lamp", w.players["alice"].living["bag"]["items"])
        if fighter != "alice":
            self.gate_turn(w, "alice", "散步")
            self.assertNotIn("crab_beaten", w.flags_for("alice"))
        if not won:
            self.gate_turn(w, fighter, "攻擊", "crab_beaten")
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1, "lamp": 1}))
        w.close()
        w = self.reopen_bag()
        self.gate_turn(w, fighter, "開門", "gate_open")
        self.gate_turn(w, "alice", "掃過石階", "steps_clear")
        w.close()
        w = self.reopen_bag()
        self.assertIn("steps_clear", w.flags_for("alice"))
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1}))

    def test_an_existing_player_can_open_the_gate_after_the_foe_leaves(self):
        self.gate_delivery("zoe", won=True)

    def test_another_players_victory_cannot_open_a_personal_gate(self):
        self.gate_save("zoe", won=True, gate="player")
        w = self.reopen_bag()
        self.gate_turn(w, "alice", "散步")
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1}))

    def test_no_gate_when_the_foe_left_before_any_fight(self):
        self.gate_save(None)
        w = self.reopen_bag()
        self.gate_turn(w, "alice", "散步")
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1}))

    def test_the_owner_can_finish_a_fight_after_the_gate_foe_leaves(self):
        self.gate_delivery("alice")

    def test_a_helper_can_finish_a_fight_after_the_gate_foe_leaves(self):
        self.gate_delivery("zoe")

    def test_a_gate_foe_that_no_longer_fits_cannot_be_defeated(self):
        self.gate_save("zoe")
        self.gate_pack(upgrade=True, hp=20)
        w = self.reopen_bag()
        self.assertIsNone(w.fight_of(w.players["zoe"]))
        self.gate_turn(w, "alice", "散步")
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1}))

    def test_a_gate_needs_one_player_with_both_the_fight_and_the_prerequisite(self):
        self.gate_save("zoe")
        w = self.reopen_bag()
        fight = w.players["zoe"].living["fight"]
        mine = {"zone-a": {"lantern_lit"}}
        held = {"zone-a": {"lantern_lit", "harbor_bell_rung"}}
        keepsake = {"zone-a": {"keepsake_received"}}
        rules = World(self.zones["zone-a"]).rules
        rules["keepsake_received"]["requires_flags"] = ["gate_open"]
        rules["gate_open"]["requires_flags"].append("keepsake_received")

        def reward(*helpers):
            return SharedWorld._bag_now(None, self.zones, mine, held, helpers=helpers).get("made_up")

        self.assertIsNone(reward(({}, "zone-a", fight), (keepsake, "zone-a", None)))
        self.assertEqual(reward((keepsake, "zone-a", fight)), {"lamp": 1})
        rules["crab_beaten"]["requires_flags"] = ["gate_open"]
        self.assertIsNone(reward((keepsake, "zone-a", fight)))

    def test_solo_delivery_after_the_foe_leaves_during_a_fight(self):
        from test_fights import CRAB, SEEN

        self.gate_pack()
        start = self.on("zone-a", {**plan("點亮燈籠", (), ["lantern_lit"]), "trade": []}, scene("你點亮燈籠。"),
                        {"narration": "你揮劍。" + SEEN}, lines=["點亮燈籠", "攻擊石蟹"], start=True)
        self.assertIsNotNone(start.world.fighting())
        self.crab_delivery({**CRAB, "hp": 30, "until_flags": ["lantern_lit"]})
        self.assertEqual(audit(self.pack, strict=True).code, 0)
        saved = self.on("zone-a", accept=True)
        self.assertIsNotNone(saved.world.fighting())
        self.assertEqual(self.has(saved.world), (400, {"oil": 1, "lamp": 1}))
        won = self.on("zone-a", {"narration": "你揮劍。" + SEEN}, lines=["攻擊"])
        self.assertIn("crab_beaten", won.world.flags)
        self.on("zone-a", {**plan("掃過石階", (), ["steps_clear"]), "trade": []}, scene("你掃過石階。"), lines=["掃過石階"])
        after = self.on("zone-a")
        self.assertIn("steps_clear", after.world.flags)
        self.assertEqual(self.has(after.world), (400, {"oil": 1}))

    def victory_needs(self, flag):
        path = self.pack / "zones/zone-a/quests/crab.md"
        path.write_text(path.read_text("utf-8").replace("crab_beaten: {}", f'crab_beaten: {{requires_flags: ["{flag}"]}}'), "utf-8")
        self.read()
        self.assertEqual(audit(self.pack, strict=True).code, 0)

    def other_shore(self, need, *, second=False, second_needs=None, resume="zone-a", gate="world"):
        from test_fights import CRAB, CRABS, SEEN
        from test_shared_world import TIDE_BELL

        self.plain = self.plain.replace("shared_flags:\n", f'shared_flags:\n  {need}:\n    owner: "zone-b"\n')
        if second:
            rule = f'{{requires_flags: ["{second_needs}"]}}' if second_needs else '{}'
            quest = self.pack / "zones/zone-b/quests/quest-tide.md"
            quest.write_text(quest.read_text("utf-8").replace("flag_rules:\n", f"flag_rules:\n  shore_won: {rule}\n"), "utf-8")

        def pack(up):
            if second:
                foe = {**CRAB, "hp": 30, "at": "望潮集", "wins": "shore_won", "until_flags": ["tide_bell_tolled"] if up else []}
                self.write("zones/zone-b/foes.json", **{**CRABS, "foes": [foe]})
            self.gate_pack(upgrade=up, gate=gate)
            if up:
                foes = self.pack / "zones/zone-a/foes.json"
                foes.write_text(foes.read_text("utf-8").replace("harbor_bell_rung", "lantern_lit"), "utf-8")
            self.victory_needs("zone-b/" + need)

        pack(False)
        hit = {"narration": "你揮劍。" + SEEN}
        self.on("zone-a", {**plan("點亮燈籠", (), ["lantern_lit"]), "trade": []}, scene("你點亮燈籠。"), hit,
                lines=["點亮燈籠", "攻擊石蟹"], start=True)
        if second:
            self.on("zone-b", *TIDE_BELL, hit, lines=["敲響潮鐘", "攻擊石蟹"])
        pack(True)
        saved = self.on(resume, accept=True).world
        self.assertEqual(saved.bag["once"].count("zone-a/lit_wage"), 1)
        here = self.on("zone-a", accept=True).world
        self.assertIsNotNone(here.fighting())
        self.assertFalse(here.foes_here())
        return hit, here

    def shore_delivery(self, *, second=False, resume="zone-a"):
        from test_shared_world import TIDE_BELL

        need = "shore_won" if second else "tide_bell_tolled"
        hit, here = self.other_shore(need, second=second, resume=resume)
        if second:
            self.assertIsNotNone(self.on("zone-b", accept=True).world.fighting())
            there = self.on("zone-b", hit, accept=True, lines=["攻擊"])
        else:
            there = self.on("zone-b", *TIDE_BELL, lines=["敲響潮鐘"])
        self.assertIn(need, there.world.flags)
        self.assertIsNotNone(self.on("zone-a").world.fighting())
        self.assertIn("crab_beaten", self.on("zone-a", hit, lines=["攻擊"]).world.flags)
        self.assertEqual(self.has(here), (400, {"oil": 1, "lamp": 1}))
        for line, flag in (("開門", "gate_open"), ("掃過石階", "steps_clear")):
            self.on("zone-a", {**plan(line, (), [flag]), "trade": []}, scene("你" + line + "。"), lines=[line])
            self.assertIn(flag, self.on("zone-a").world.flags)
        self.assertEqual(self.has(self.on("zone-b").world), (400, {"oil": 1}))

    def paired_battles(self, first, *, either=False, ordered=False, npc=False):
        from test_shared_world import BY_HEART

        a, b = "zone-a", "zone-b"
        second = b if first == a else a
        self.plain += '  shore_won: {owner: "zone-b"}\n'
        needs = "requires_any_flags" if either else "requires_flags"
        original = self.victory_needs

        def gate(flag):
            path = self.pack / "zones/zone-a/quests/crab.md"
            path.write_text(path.read_text("utf-8").replace('requires_flags: ["crab_beaten"]',
                            f'{needs}: ["crab_beaten", "zone-b/shore_won"]'), "utf-8")
            if npc and "deliver" in World(self.zones[a]).trades:
                give = {"id": "deliver", "name": "送燈", "npc": SELL["npc"], "trigger": "玩家送燈",
                        "requires_flags": ["crab_beaten", "zone-b/shore_won"], "gives": {"lamp": 1}}
                self.stock_up([SELL, {**PAID, "gets": {"lamp": 1}}, give])
            original(flag)

        need = "tide_bell_tolled" if ordered and first == a else "tide_message_refused"
        other = None if ordered and first == b else "zone-a/relic_found"
        with mock.patch.object(self, "victory_needs", gate):
            hit, before = self.other_shore(need, second=True, second_needs=other, resume=first)
        shore = self.on(b, accept=True).world
        self.assertIsNotNone(shore.fighting())
        self.assertFalse(shore.foes_here())
        replies, line = (RELIC, "我打開木箱。") if first == a else (BY_HEART, "我憑記憶報潮時。")
        self.assertEqual(self.on(first).act(line).reason, "fight_move")
        self.on(first, hit, lines=["攻擊"])
        move = dict(replies[0], trade=[]) if first == a else replies[0]
        self.on(first, move, replies[1], lines=[line])
        self.on(second, hit, lines=["攻擊"])
        here, there = self.on(a).world, self.on(b).world
        self.assertEqual("crab_beaten" in here.flags, ordered or first == b)
        self.assertEqual("shore_won" in there.flags, ordered or first == a)
        self.assertFalse(here.fighting() or there.fighting() or here.foes_here() or there.foes_here())
        if either or ordered:
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            for line, flag in (("開門", "gate_open"), ("掃過石階", "steps_clear")):
                self.on(a, {**plan(line, (), [flag]), "trade": []}, scene("你" + line + "。"), lines=[line])
                self.assertIn(flag, self.on(a).world.flags)
        else:
            self.assertNotIn("gate_open", here.settable_flags())
            retry = [] if "lamp" in here.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        self.assertEqual(self.has(self.on(a).world), (400, {"oil": 1}))
        self.assertEqual(self.has(self.on(b).world), (400, {"oil": 1}))

    def test_paired_battles_no_joint_victory_a_first(self):
        self.paired_battles("zone-a")

    def test_paired_battles_no_joint_victory_b_first(self):
        self.paired_battles("zone-b")

    def test_paired_battles_no_joint_victory_for_npc(self):
        self.paired_battles("zone-a", npc=True)

    def test_paired_battles_either_victory(self):
        self.paired_battles("zone-a", either=True)

    def test_paired_battles_can_win_a_then_b(self):
        self.paired_battles("zone-a", ordered=True)

    def test_paired_battles_can_win_b_then_a(self):
        self.paired_battles("zone-b", ordered=True)

    def deadline_save(self, first="zone-a", *, closes=True, keep=False, immediate=False, b_before_a=False,
                      deadline="crab_beaten", leaves="lantern_lit", either=False, declaration=None):
        from test_fights import CRAB, CRABS, SEEN
        from test_shared_world import TIDE_BELL

        a, b, c = "zone-a", "zone-b", "zone-c"
        zones = self.pack / "zones"
        (zones / c / "quests").mkdir(parents=True)
        for rel in ("environment.yaml", "quests/quest-tide.md"):
            text = (zones / b / rel).read_text("utf-8").replace(b, c).replace("q-b-tide", "q-c-tide")
            (zones / c / rel).write_text(text.replace("tide_bell_tolled", "ridge_bell"), "utf-8")
        self.plain = self.plain.replace("total_zones: 2", "total_zones: 3") + (
            '  ridge_bell: {owner: "zone-c"}\n  shore_won: {owner: "zone-b"}\n  crab_beaten: {owner: "zone-a"}\n')

        def change(path, old, new):
            path = zones / path
            path.write_text(path.read_text("utf-8").replace(old, new), "utf-8")

        if closes:
            change("zone-a/quests/quest-lighthouse.md", "flag_rules:", f'until_flags: ["{deadline}"]\nflag_rules:')
        if keep:
            change("zone-c/quests/quest-tide.md", "flag_rules:", 'until_flags: ["zone-a/crab_beaten"]\nflag_rules:')
        needs = '["zone-a/crab_beaten", "zone-c/ridge_bell"]' if keep else '["zone-a/relic_found"]'
        if b_before_a:
            needs = '["zone-c/ridge_bell"]'
            change("zone-b/quests/quest-tide.md", "flag_rules:", 'until_flags: ["zone-a/crab_beaten"]\nflag_rules:')
        change("zone-b/quests/quest-tide.md", "flag_rules:", f'flag_rules:\n  shore_won: {{requires_flags: {needs}}}')

        def pack(up):
            foe = {**CRAB, "hp": 30, "at": "望潮集", "wins": "shore_won", "until_flags": ["tide_bell_tolled"] if up else []}
            self.write("zones/zone-b/foes.json", **{**CRABS, "foes": [foe]})
            self.gate_pack(upgrade=up)
            change("zone-a/foes.json", '"hp": 30', '"hp": 30, "flee": 100')
            if up:
                change("zone-a/foes.json", "harbor_bell_rung", leaves)
            change("zone-a/quests/crab.md", 'requires_flags: ["crab_beaten"]', 'requires_flags: ["crab_beaten", "zone-b/shore_won"]')
            if declaration:
                from test_shared_world import add_npc

                crab = "zone-a/quests/crab.md"
                if declaration == "npc":
                    add_npc(zones / a, "npc-watch", "守堤人", ["zone-c/ridge_bell"])
                    change(crab, "擋路的石蟹", "守堤人的石蟹")
                else:
                    change(crab, "flag_rules:", "prerequisites: [zone-c/ridge_bell]\nflag_rules:")
                if declaration == "trigger":
                    change(crab, "crab_beaten: {}", 'crab_beaten: {trigger: "打贏石蟹"}')
                if declaration == "another":
                    (zones / a / "quests/watch.md").write_text(
                        '---\nquest_id: "watch"\ntitle: "石階"\ntype: "side_story"\nzone_id: "zone-a"\n---\n打贏石蟹 → `world_flag.crab_beaten = true`\n', "utf-8")
                self.read()
                self.assertEqual(audit(self.pack, strict=True).code, 0)
            else:
                self.victory_needs("lantern_lit" if immediate else "zone-c/ridge_bell")
            if either:
                change("zone-a/quests/crab.md", 'requires_flags: ["zone-c/ridge_bell"]',
                       'requires_any_flags: ["zone-c/ridge_bell", "lantern_lit"]')
                self.assertEqual(audit(self.pack, strict=True).code, 0)

        pack(False)
        hit = {"narration": "你揮劍。" + SEEN}
        self.on(a, {**plan("點亮燈籠", (), ["lantern_lit"]), "trade": []}, scene("你點亮燈籠。"), hit,
                lines=["點亮燈籠", "攻擊石蟹"], start=True)
        self.on(b, *TIDE_BELL, hit, lines=["敲響潮鐘", "攻擊石蟹"])
        pack(True)
        before = self.on(first, accept=True).world
        self.assertEqual(before.bag["once"].count("zone-a/lit_wage"), 1)
        return before

    def victory_deadline(self, first="zone-a", *, flee=False, closes=True, keep=False, immediate=False, b_before_a=False):
        from test_fights import SEEN

        a, b, c = "zone-a", "zone-b", "zone-c"
        hit = {"narration": "你揮劍。" + SEEN}
        before = self.deadline_save(first, closes=closes, keep=keep, immediate=immediate, b_before_a=b_before_a)
        for z in (a, b):
            w = self.on(z, accept=True).world
            self.assertIsNotNone(w.fighting())
            self.assertFalse(w.foes_here())
        self.assertEqual(self.on(a).act("打開木箱").reason, "fight_move")
        self.on(c, plan("敲響潮鐘", (), ["ridge_bell"]), scene("你敲響潮鐘。"), lines=["敲響潮鐘"])
        self.assertIn("ridge_bell", self.on(c).world.flags)
        if first == b:
            self.on(b, hit, lines=["攻擊"])
        self.on(a, hit, lines=["撤退" if flee else "攻擊"])
        here = self.on(a).world
        self.assertIsNone(here.fighting())
        self.assertEqual("crab_beaten" in here.flags, not flee)
        if not closes or flee:
            taken = self.on(a, {**RELIC[0], "trade": []}, RELIC[1], lines=["我打開木箱。"])
            self.assertIn("relic_found", taken.world.flags)
        else:
            self.assertNotIn("relic_found", here.settable_flags())
        if first == a:
            self.on(b, hit, lines=["攻擊"])
        self.assertEqual("shore_won" in self.on(b).world.flags, not closes or flee or keep or b_before_a)
        if keep or not closes or b_before_a:
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            for line, flag in (("開門", "gate_open"), ("掃過石階", "steps_clear")):
                self.on(a, {**plan(line, (), [flag]), "trade": []}, scene("你" + line + "。"), lines=[line])
                self.assertIn(flag, self.on(a).world.flags)
        else:
            self.assertNotIn("gate_open", self.on(a).world.settable_flags())
            retry = [] if "lamp" in here.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        self.assertEqual(self.has(self.on(b).world), (400, {"oil": 1}))
        self.assertEqual(self.has(self.on(a).world), (400, {"oil": 1}))
        self.assertEqual(before.bag["items"].get("lamp", 0), int(keep or not closes or b_before_a))

    def path_gate(self, first, *, bell=False, returns=False, late=False, closes=True, either=False, immediate=False, declaration=None):
        from test_fights import SEEN

        a, b, c = "zone-a", "zone-b", "zone-c"
        hit = {"narration": "你揮劍。" + SEEN}
        leaves = "lantern_lit" if bell else "relic_found"
        if returns:
            leaves = "zone-c/ridge_bell" if late else "harbor_bell_rung"
        before = self.deadline_save(first, deadline="zone-c/ridge_bell" if bell else "crab_beaten",
                                    leaves=leaves, closes=closes, either=either, immediate=immediate, declaration=declaration)
        for z in (a, b):
            self.assertIsNotNone(self.on(z, accept=True).world.fighting())
        if not immediate and not either and not late:
            self.on(c, plan("敲響潮鐘", (), ["ridge_bell"]), scene("你敲響潮鐘。"), lines=["敲響潮鐘"])
            self.assertIn("ridge_bell", self.on(c).world.flags)
        if bell and first == b and not (immediate or either):
            self.on(b, hit, lines=["攻擊"])
        flee = not bell and closes
        self.on(a, hit, lines=["撤退" if flee else "攻擊"])
        self.assertEqual("crab_beaten" in self.on(a).world.flags, not flee)
        if not bell or immediate or either or not closes:
            taken = self.on(a, {**RELIC[0], "trade": []}, RELIC[1], lines=["我打開木箱。"])
            self.assertIn("relic_found", taken.world.flags)
            if flee:
                self.assertEqual(bool(taken.world.foes_here()), returns)
            if returns:
                self.on(a, hit, lines=["攻擊石蟹"])
                if late:
                    self.on(c, plan("敲響潮鐘", (), ["ridge_bell"]), scene("你敲響潮鐘。"), lines=["敲響潮鐘"])
                    self.assertFalse(self.on(a).world.foes_here())
                self.on(a, hit, lines=["攻擊"])
                self.assertIn("crab_beaten", self.on(a).world.flags)
        else:
            self.assertNotIn("relic_found", self.on(a).world.settable_flags())
        if self.on(b).world.fighting():
            self.on(b, hit, lines=["攻擊"])
        deliver = returns or not closes or either or immediate
        if deliver:
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            for line, flag in (("開門", "gate_open"), ("掃過石階", "steps_clear")):
                self.on(a, {**plan(line, (), [flag]), "trade": []}, scene("你" + line + "。"), lines=[line])
                self.assertIn(flag, self.on(a).world.flags)
        else:
            self.assertNotIn("gate_open", self.on(a).world.settable_flags())
            retry = [] if "lamp" in before.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        for z in (a, b):
            self.assertEqual(self.has(self.on(z).world), (400, {"oil": 1}))
        self.assertEqual(before.bag["items"].get("lamp", 0), int(deliver))

    def watch_delivery(self, first, case, deliver):
        from test_fights import CRAB, SEEN
        from test_shared_world import TIDE_BELL, add_npc
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        zones = self.pack / "zones"
        hit = {"narration": "你揮劍。" + SEEN}

        def tide(z, *minutes, day=1, repeat=False):
            (zones / z / "events").mkdir(exist_ok=True)
            self.write(f"zones/{z}/events/tide.yaml", **simple("tide", *minutes, starts={"from_day": day},
                                                              repeatable=repeat, rest_minutes=1440))

        gate = "during: [tide]"
        if case in ("local", "shared", "watcher"):
            gate = ""
            if case == "local":
                self.independent_zones()
            if case == "watcher":
                tide(b, 1)
                (zones / b / "quests/post.md").write_text(
                    "---\nquest_id: post\ntitle: 巡堤\ntype: side_story\nzone_id: zone-b\nduring: [tide]\n"
                    "flag_rules:\n  posted: {}\n---\n巡堤。\n", "utf-8")
                add_npc(zones / b, "npc-watch", "守堤人", ["posted"])
            else:
                f = zones / b / "quests/quest-tide.md"
                f.write_text(f.read_text("utf-8").replace("flag_rules:", "until_flags: [tide_bell_tolled]\nflag_rules:"), "utf-8")
                add_npc(zones / b, "npc-watch", "守堤人", ["tide_message_delivered"])
        elif case == "passed":
            tide(a, 1, 500)
            gate = "during: [tide/s0]"
        else:
            tide(a, 500 if case in ("open", "future") else 10, day=2 if case == "future" else 1, repeat=case == "repeat")
            if case == "open":
                tide(b, 1)
        self.gate_pack()
        self.on(b, *TIDE_BELL, lines=["敲響潮鐘"], start=True)
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), hit, lines=["點亮燈籠", "攻擊石蟹"])
        self.crab_delivery(dict(CRAB, hp=30, until_flags=["lantern_lit"]))
        f = zones / a / "quests/crab.md"
        f.write_text(f.read_text("utf-8").replace("  crab_beaten: {}", ""), "utf-8")
        (f.parent / "watch.md").write_text(
            f"---\nquest_id: watch\ntitle: 守堤人的石蟹\ntype: side_story\nzone_id: zone-a\n{gate}\n"
            "flag_rules:\n  crab_beaten: {}\n---\n打贏石蟹。\n", "utf-8")
        if case == "another":
            (f.parent / "other.md").write_text(
                "---\nquest_id: other\ntitle: 石階\ntype: side_story\nzone_id: zone-a\n---\n打贏石蟹 → `world_flag.crab_beaten = true`\n", "utf-8")
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world
        self.assertIn("zone-a/lit_wage", before.bag["once"])
        w = self.on(a, accept=True).world
        self.assertIsNotNone(w.fighting())
        if case in ("repeat", "future"):
            session, lock = self.game(a)
            with SaveRoot.open(self.base / "save") as root:
                game = SaveGame(root)
                game.resume(session, lock)
                session.world.start_event("tide")
                game.write(session, lock)
        won = self.on(a, hit, lines=["攻擊"]).world
        self.assertEqual("crab_beaten" in won.flags, deliver)
        if deliver:
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        else:
            self.assertFalse(won.foes_here())
            retry = [] if "lamp" in won.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        for z in (a, b, a):
            self.assertEqual(self.has(self.on(z, accept=True).world), (400, {"oil": 1}))
        self.assertEqual(before.bag["items"].get("lamp", 0), int(deliver))

    def competing_event(self, first, route, *, gate=None, duration=None, resume=0, ringing=None, busy=None, stress=False,
                        plate_phase=None, ring_at=None, day=2, sea=None, stages=None, boundary=None, chain=(),
                        parade_day=1, chest_at=410, after_bell=False, stocked=False,
                        date_only=False, parade_rest=0):
        from test_shared_world import BELL
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        bell, plate = "harbor_bell_rung", "relic_found"
        zone = self.pack / "zones" / a
        (zone / "events").mkdir()
        quest = zone / "quests/quest-lighthouse.md"
        quest.write_text(quest.read_text("utf-8").replace("requires_flags: []",
                         "requires_flags: [harbor_bell_rung]", 1), "utf-8")
        if sea:
            import json
            from theseed.pack.loader import DEFAULT_PHASES

            def phase(key, minutes):
                return dict(id=key, duration_min=minutes, temp_c_range=[10, 20])

            cycles = [dict(id="day", phases=[phase(k, n) for k, _, n in DEFAULT_PHASES]),
                      dict(id="sea", phases=[phase("high", sea[0]), phase("low", sea[1])])]
            with (zone / "environment.yaml").open("a", encoding="utf-8") as f:
                print("\ncycles:", json.dumps(cycles), file=f)
        if ringing:
            quest.write_text(quest.read_text("utf-8").replace("harbor_bell_rung:\n",
                             f"harbor_bell_rung:\n    phases: [{ringing}]\n"), "utf-8")
        if plate_phase:
            quest.write_text(quest.read_text("utf-8").replace("relic_found:\n",
                             f"relic_found:\n    phases: [{plate_phase}]\n"), "utf-8")
        if gate in ("flag", "ready"):
            quest.write_text(quest.read_text("utf-8").replace("flag_rules:",
                             "flag_rules:\n  port_ready: {scope: world, trigger: 玩家整理港口}"), "utf-8")
        parade = boundary == "parade"
        linked = boundary == "linked" or parade
        if parade:
            fair = simple("fair", *stages, starts=dict(from_day=1),
                          counts={"box": dict(name="開箱", goal=1, flags=[plate])})
            fair["stages"][0].update(next="end", done_when=dict(counts=["box"]), done_next="s1")
            self.write("zones/zone-a/events/fair.yaml", **fair)
            starts = dict(from_day=parade_day)
            if not date_only:
                starts["phases"] = ["evening"]
            self.write("zones/zone-a/events/parade.yaml",
                       **simple("parade", 150, starts=starts, rest_minutes=parade_rest))
            self.write("zones/zone-a/events/tide.yaml",
                       **simple("tide", 250, 40, starts=dict(from_day=1), rest_minutes=0))
            (zone / "quests/port.md").write_text("""---
quest_id: port
title: 整理港口
type: side_story
zone_id: zone-a
during: [parade/s0]
flag_rules:
  port_ready: {scope: world, trigger: 玩家整理港口}
---
整理港口。
""", "utf-8")
        elif linked:
            fair = simple("fair", *stages, starts=dict(from_day=1),
                          counts={"ring": dict(name="響鐘", goal=1, flags=[bell])})
            fair["stages"][0].update(next="end", done_when=dict(counts=["ring"]), done_next="s1")
            if route == "wrap":
                fair["stages"][2]["closing"] = True
            self.write("zones/zone-a/events/fair.yaml", **fair)
            for name, length in chain:
                self.write(f"zones/zone-a/events/{name}.yaml",
                           **simple(name, length, starts=dict(from_day=1), rest_minutes=0))
            tide = simple("tide", 250, 40, starts=dict(from_day=1), rest_minutes=20 if route == "rest" else 0)
            self.write("zones/zone-a/events/tide.yaml", **tide)
        elif stages:
            tide = simple("tide", *stages, starts=dict(requires_flags=[bell]),
                          counts={"ring": dict(name="響鐘", goal=1, flags=[bell])})
            for stage in tide["stages"]:
                stage.update(done_when=dict(counts=["ring"]), done_next="end")
            if boundary in ("active", "closing"):
                tide["starts"] = dict(from_day=1)
                tide["stages"][0].update(next="end", done_next="s1")
                for stage in tide["stages"][1:]:
                    del stage["done_when"], stage["done_next"]
                if boundary == "closing":
                    tide["stages"][0]["done_next"] = "end"
                    for stage in tide["stages"][1:]:
                        stage["closing"] = True
            self.write("zones/zone-a/events/tide.yaml", **tide)
        else:
            tide = simple("tide", 500, 500, starts=dict(requires_flags=[bell]), rest_minutes=0)
            if duration:
                tide["starts"] = dict(phases=["morning"])
            if stress:
                for phase in (("night",) if stress == "night" else ("afternoon", "evening", "night")):
                    extra = simple(phase, 100, starts=dict(phases=[phase]))
                    extra["stages"][0].update(done_when=dict(flags=[bell]))
                    self.write(f"zones/zone-a/events/{phase}.yaml", **extra)
            tide["counts"] = {"hit": dict(name="銅盤", goal=1, flags=[plate])}
            tide["stages"][0].update(next="end", done_when=dict(flags=[plate]), done_next="s1")
            tide["stages"][1].update(done_when=dict(counts=["hit"]))
            self.write("zones/zone-a/events/tide.yaml", **tide)
            if route in ("count", "higher", "credited", "new", "late"):
                starts = dict(requires_flags=[bell]) if route == "new" else dict(from_day=1)
                if gate in ("flag", "ready"):
                    starts = dict(requires_flags=[bell, "port_ready"])
                elif gate == "plate":
                    starts = dict(requires_flags=[bell, plate])
                elif gate == "phase":
                    starts = dict(requires_flags=[bell], phases=["evening"])
                elif gate in ("day", "tomorrow", "priority"):
                    starts = dict(requires_flags=[bell], from_day=day)
                fair = simple("wharf" if gate == "priority" else "fair", busy or duration or 100, starts=starts)
                if gate == "cooldown":
                    self.write("zones/zone-a/events/first.yaml", **simple("first", 1, starts={"from_day": 1}))
                    fair.update(rest_minutes=200)
                flags = [bell, "lantern_lit"] if route == "credited" else [bell]
                goal = 2 if route in ("higher", "credited") else 1
                fair["counts"] = {"ring": dict(name="響鐘", goal=goal, flags=flags)}
                fair["stages"][0].update(done_when=dict(counts=["ring"]))
            elif route in ("stop", "natural"):
                fair = simple("fair", 50, 100, 100, starts=dict(from_day=1))
                fair["stages"][1].update(closing=True, done_when=dict(flags=[bell]))
            else:
                fair = simple("fair", 50, 100, starts=dict(from_day=1))
                fair["stages"][0].update(done_when=dict(flags=[bell]), done_next="end")
            self.write(f"zones/zone-a/events/{fair['event_id']}.yaml", **fair)

        def clock(at):
            session, key = self.game(a)
            with SaveRoot.open(self.base / "save") as root:
                game = SaveGame(root)
                game.resume(session, key)
                if at is None:
                    session.stop_event()
                else:
                    session.advance(at - session.world.minute)
                game.write(session, key)
            return session.world

        def prepare():
            self.on(a, deal([], (), ["port_ready"]), shop("港口整理好了。", ()), lines=["整理港口"])
            self.assertIn("port_ready", self.on(a).world.flags)

        self.stock_up([SELL, dict(PAID, gets={"lamp": 1})] if stocked else [SELL])
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["點亮燈籠"], start=True, instant=bool(boundary))
        self.on(b)
        if resume:
            clock(resume)
        if stocked:
            self.assertEqual(self.on(a).world.bag["items"].get("lamp"), 1)
        if after_bell:
            self.assertEqual(clock(ring_at).minute, ring_at)
            rung = self.on(a, *BELL, lines=["敲響銅鐘"]).world
            self.assertIn(bell, rung.flags)
            resume = rung.minute
        if gate == "ready":
            prepare()
        elif gate == "tomorrow":
            clock(1440)
        if route == "stop":
            self.assertTrue(clock(None).event["stopped"])
        elif route in ("already", "natural"):
            self.assertEqual(clock(60).event["stage"], "s1")
        elif route == "spent":
            self.assertIsNone(clock(160).event)
        (zone / "quests/give.md").write_text("""---
quest_id: give
title: 送燈
type: side_story
zone_id: zone-a
during: [tide/s1]
flag_rules:
  steps_clear: {trigger: 玩家掃過石階}
---
掃過石階。
""", "utf-8")
        if parade:
            give = zone / "quests/give.md"
            give.write_text(give.read_text("utf-8").replace("{trigger:", "{requires_flags: [port_ready], trigger:"), "utf-8")
        elif stages:
            give = zone / "quests/give.md"
            give.write_text(give.read_text("utf-8").replace("tide/s1", "tide/s1" if linked else "tide/s2").replace(
                "{trigger:", "{requires_flags: [harbor_bell_rung], phases: [evening], trigger:"), "utf-8")
        self.stock_up([SELL, dict(PAID, gets={"lamp": 1}), dict(id="give", name="送燈", flag="steps_clear", gives={"lamp": 1})])
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world.bag
        self.assertEqual(before["once"].count("zone-a/lit_wage"), 1)
        w = self.on(a, accept=True).world
        if boundary:
            self.assertEqual(w.minute, resume)
            if linked or boundary in ("active", "closing"):
                self.assertEqual((w.event["stage"], w.event["since"]), ("s0", 0))
        if gate == "flag":
            prepare()
        wait = {"day": 1440, "tomorrow": 1440, "priority": (day - 1) * 1440, "cooldown": 210,
                "phase": sum(p.minutes for p in w.phases[:2])}.get(gate, 0)
        if wait and gate != "tomorrow":
            w = clock(wait)
            self.assertIsNone(w.event)
        if after_bell:
            self.assertIn(bell, w.flags)
        else:
            if ring_at is not None:
                wait = ring_at
                w = clock(wait)
                if boundary == "closing":
                    w = clock(None)
                    self.assertTrue(w.event["stopped"])
                    self.assertEqual(w.event["stage"], "s1")
                if duration:
                    self.assertEqual(w.event["id"], "fair")
            elif duration:
                w = clock(duration)
                self.assertEqual(w.past["fair"]["ended"], duration)
                self.assertEqual(w.event and w.event["id"], "tide" if duration < 360 else None)
            if busy:
                self.assertNotIn(bell, w.settable_flags())
                wait = sum(p.minutes for p in w.phases[:2])
                w = clock(wait)
                self.assertEqual(w.event and w.event["id"], "fair" if busy > wait else None)
            if ringing == "morning" and gate == "priority":
                self.assertEqual(w.minute, (day - 1) * 1440)
                self.assertIn(bell, w.settable_flags())
            elif stages:
                self.assertIn(bell, w.settable_flags())
            elif ringing == "morning":
                self.assertNotIn(bell, w.settable_flags())
                w = clock(1440)
            if route == "wait":
                w = clock(60)
                self.assertEqual(w.event["stage"], "s1")
            self.assertNotIn(plate, w.settable_flags())
            w = self.on(a, *BELL, lines=["敲響銅鐘"]).world
            self.assertIn(bell, w.flags)
        if parade:
            allowed = route not in ("expires", "early", "cooldown")
            offset = (parade_day - 1) * 1440
            self.assertEqual((w.event["id"], w.event["stage"]), ("fair", "s0"))
            at = chest_at - 1 if route == "expires" else chest_at
            w = clock(at)
            self.assertIn(plate, w.settable_flags())
            w = self.on(a, *RELIC, lines=["我打開木箱。"]).world
            self.assertEqual((w.event["id"], w.event["stage"], w.event["since"]), ("fair", "s1", at))
            w = clock(at + stages[1])
            self.assertEqual(w.past["fair"]["ended"], at + stages[1])
            if allowed:
                self.assertEqual((w.event["id"], w.event["since"]), ("parade", 660 + offset))
                prepare()
                w = clock(810 + offset)
                self.assertEqual((w.event["id"], w.event["since"]), ("tide", 810 + offset))
                w = clock(1060 + offset)
                self.assertEqual((w.event["id"], w.event["stage"], w.event["since"]), ("tide", "s1", 1060 + offset))
                w = clock(1070 + offset)
                self.assertEqual(w.minute, 1070 + offset)
                self.assertEqual(before["items"].get("lamp", 0), 1)
                self.assertIn("steps_clear", w.settable_flags())
            else:
                self.assertEqual((w.event["id"], w.event["since"]), ("tide", at + stages[1]))
                w = clock(at + stages[1] + (500 if date_only else 401))
                self.assertNotIn("port_ready", w.flags)
        elif linked:
            self.assertEqual((w.event["id"], w.event["stage"], w.event["since"], w.event["counts"]),
                             ("fair", "s1", ring_at, {"ring": 1}))
            allowed = route != "expires"
            end = 390 if route == "rest" else 370 if not allowed else 410
            end -= sum(length for _, length in chain)
            if route == "wrap":
                clock(380)
                closing = clock(None).event
                self.assertEqual((closing["id"], closing["stage"], closing["since"]), ("fair", "s2", 380))
                self.assertTrue(closing["stopped"])
            w = clock(end)
            if route == "direct":
                self.assertEqual(w.event["id"], "fair")
                w = clock(None)
            self.assertEqual(w.past["fair"]["ended"], end)
            self.assertEqual(w.past["fair"]["how"], "stopped" if route in ("direct", "wrap") else "over")
            if route == "direct":
                w = clock(411)
            if route == "rest":
                self.assertIsNone(clock(409).event)
                w = clock(410)
            for name, length in chain:
                self.assertEqual((w.event["id"], w.event["since"]), (name, end))
                end += length
                w = clock(end)
                self.assertEqual(w.past[name]["ended"], end)
            self.assertEqual((w.event["id"], w.event["since"]), ("tide", 410 if allowed else end))
            w = clock(660)
            if allowed:
                self.assertEqual((w.event["id"], w.event["stage"], w.event["since"]), ("tide", "s1", 660))
                w = clock(670)
                self.assertEqual(w.minute, 670)
                self.assertEqual(before["items"].get("lamp", 0), 1)
                self.assertIn("steps_clear", w.settable_flags())
            else:
                self.assertEqual(w.past["tide"]["ended"], 660)
        elif stages:
            active = boundary in ("active", "closing")
            self.assertEqual(w.event["counts"], {"ring": int(active)})
            if active:
                self.assertEqual((w.event["stage"], w.event["since"]), ("s1", ring_at))
            target = 2100 if boundary == "night" else 660
            w = clock(target)
            allowed = ring_at + sum(stages[1:] if active else stages) > target
            if allowed:
                self.assertEqual((w.event["stage"], w.event["since"]), ("s2", target))
                w = clock(target + 10)
                self.assertEqual(before["items"].get("lamp", 0), 1)
                self.assertIn("steps_clear", w.settable_flags())
        else:
            if route in ("count", "higher") and not duration and (not busy or busy > wait):
                self.assertEqual(w.counted["counts"], ["ring"])
            if route in ("credited", "new"):
                self.assertEqual(w.event["counts"], {"ring": int(route == "credited")})
            allowed = route in ("wait", "already", "higher", "natural", "credited", "new")
            if busy:
                allowed = busy > wait
            if duration:
                allowed = duration >= 360
                self.assertEqual(w.event and w.event["id"], None if allowed else "tide")
            else:
                self.assertEqual(w.event["id"], "fair" if allowed else "tide")
            if plate_phase:
                self.assertNotIn(plate, w.settable_flags())
                at = {"evening": 660, "night": 840, "morning": 1440}[plate_phase]
                if sea:
                    at += ring_at // 1440 * 1440
                w = clock(at)
                allowed = at < ring_at + 100
                self.assertEqual(w.event["id"], "fair" if allowed else "tide")
            w = self.on(a, *RELIC, lines=["我打開木箱。"]).world
            self.assertIn(plate, w.flags)
            if allowed:
                w = clock(1440 if duration else 210 if route == "natural" else wait + 160)
                self.assertEqual((w.event["id"], w.event["stage"], w.event["counts"]), ("tide", "s1", {"hit": 0}))
        if allowed:
            self.assertEqual(before["items"].get("lamp", 0), 1)
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        else:
            self.assertIsNone(w.event)
            self.assertEqual(w.past["tide"]["through"], ["s0", "s1", "s2"] if stages and not linked else ["s0", "s1"])
            self.assertNotIn("steps_clear", w.settable_flags())
            retry = [] if "lamp" in w.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        for z in (b, a, b):
            saved = self.on(z, accept=True).world
            self.assertEqual(self.has(saved), (400, {"oil": 1}))
            self.assertEqual(saved.bag["once"].count("zone-a/lit_wage"), 1)
        self.assertEqual(before["items"].get("lamp", 0), int(allowed))

    def test_date_only_start_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True)

    def test_date_only_resume_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, resume=160)

    def test_date_only_rung_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, after_bell=True)

    def test_date_only_stocked_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, stocked=True)

    def test_date_only_expiry_a_first(self):
        self.competing_event("zone-a", "expires", stages=(1190, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1190, date_only=True)

    def test_date_only_rest_a_first(self):
        self.competing_event("zone-a", "cooldown", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, parade_rest=1)

    def test_date_only_start_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True)

    def test_date_only_resume_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, resume=160)

    def test_date_only_rung_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, after_bell=True)

    def test_date_only_stocked_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, stocked=True)

    def test_date_only_expiry_b_first(self):
        self.competing_event("zone-b", "expires", stages=(1190, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1190, date_only=True)

    def test_date_only_rest_b_first(self):
        self.competing_event("zone-b", "cooldown", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, date_only=True, parade_rest=1)

    def test_late_chest_day3_start_open_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850)

    def test_late_chest_day3_start_expires_a_first(self):
        self.competing_event("zone-a", "expires", stages=(1850, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850)

    def test_late_chest_day3_resume_open_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, resume=160)

    def test_late_chest_day3_resume_expires_a_first(self):
        self.competing_event("zone-a", "expires", stages=(1850, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, resume=160)

    def test_late_chest_day3_rung_open_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, after_bell=True)

    def test_late_chest_day3_rung_expires_a_first(self):
        self.competing_event("zone-a", "expires", stages=(1850, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, after_bell=True)

    def test_late_chest_day3_stocked_open_a_first(self):
        self.competing_event("zone-a", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, stocked=True)

    def test_late_chest_day5_start_open_a_first(self):
        self.competing_event("zone-a", "over", stages=(4800, 1690), ring_at=160,
                             boundary="parade", parade_day=5, chest_at=4730)

    def test_late_chest_day5_start_expires_a_first(self):
        self.competing_event("zone-a", "expires", stages=(4730, 1690), ring_at=160,
                             boundary="parade", parade_day=5, chest_at=4730)

    def test_late_chest_day3_start_open_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850)

    def test_late_chest_day3_start_expires_b_first(self):
        self.competing_event("zone-b", "expires", stages=(1850, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850)

    def test_late_chest_day3_resume_open_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, resume=160)

    def test_late_chest_day3_resume_expires_b_first(self):
        self.competing_event("zone-b", "expires", stages=(1850, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, resume=160)

    def test_late_chest_day3_rung_open_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, after_bell=True)

    def test_late_chest_day3_rung_expires_b_first(self):
        self.competing_event("zone-b", "expires", stages=(1850, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, after_bell=True)

    def test_late_chest_day3_stocked_open_b_first(self):
        self.competing_event("zone-b", "over", stages=(1920, 1690), ring_at=160,
                             boundary="parade", parade_day=3, chest_at=1850, stocked=True)

    def test_late_chest_day5_start_open_b_first(self):
        self.competing_event("zone-b", "over", stages=(4800, 1690), ring_at=160,
                             boundary="parade", parade_day=5, chest_at=4730)

    def test_late_chest_day5_start_expires_b_first(self):
        self.competing_event("zone-b", "expires", stages=(4730, 1690), ring_at=160,
                             boundary="parade", parade_day=5, chest_at=4730)

    def test_event_day2_morning_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_morning_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_morning_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_morning_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_morning_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_morning_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_morning_expires_160_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_morning_expires_160_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 1690), ringing="morning", ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_free_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_free_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_free_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_free_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_free_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_free_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=0)

    def test_event_day2_free_expires_160_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_free_expires_160_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 1690), ringing=None, ring_at=160,
                             boundary="parade", parade_day=2, resume=160)

    def test_event_day2_too_early_a_first(self):
        self.competing_event("zone-a", "early", stages=(480, 250), ring_at=160,
                             boundary="parade", parade_day=2)

    def test_event_day2_too_early_b_first(self):
        self.competing_event("zone-b", "early", stages=(480, 250), ring_at=160,
                             boundary="parade", parade_day=2)

    def test_event_parade_morning_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_morning_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_morning_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_morning_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_morning_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_morning_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_morning_expires_160_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_morning_expires_160_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 250), ringing="morning", ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_free_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_free_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_free_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(480, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_free_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(480, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_free_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_free_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=0)

    def test_event_parade_free_expires_160_a_first(self):
        self.competing_event("zone-a", "expires", stages=(410, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=160)

    def test_event_parade_free_expires_160_b_first(self):
        self.competing_event("zone-b", "expires", stages=(410, 250), ringing=None, ring_at=160,
                             boundary="parade", resume=160)

    def test_event_chain_3_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("parade", 150),))

    def test_event_chain_3_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("parade", 150),))

    def test_event_chain_3_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("parade", 150),))

    def test_event_chain_3_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("parade", 150),))

    def test_event_chain_3_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("parade", 150),))

    def test_event_chain_3_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("parade", 150),))

    def test_event_chain_3_expires_160_a_first(self):
        self.competing_event("zone-a", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("parade", 150),))

    def test_event_chain_3_expires_160_b_first(self):
        self.competing_event("zone-b", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("parade", 150),))

    def test_event_chain_4_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(180, 100), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=0, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_expires_160_a_first(self):
        self.competing_event("zone-a", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("march", 70), ("parade", 80)))

    def test_event_chain_4_expires_160_b_first(self):
        self.competing_event("zone-b", "expires", stages=(161, 60), ringing="morning", ring_at=160,
                             boundary="linked", resume=160, chain=(("march", 70), ("parade", 80)))

    def test_event_far_night(self):
        self.competing_event("zone-a", "late", gate="priority", ringing="morning", day=365, stress="night")

    def test_event_far_night_b_first(self):
        self.competing_event("zone-b", "late", gate="priority", ringing="morning", day=365, stress="night")

    def test_event_link_over_0_a_first(self):
        self.competing_event("zone-a", "over", stages=(1000, 250), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_over_0_b_first(self):
        self.competing_event("zone-b", "over", stages=(1000, 250), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_over_160_a_first(self):
        self.competing_event("zone-a", "over", stages=(1000, 250), ringing="morning", ring_at=160,
                             boundary="linked", resume=160)

    def test_event_link_over_160_b_first(self):
        self.competing_event("zone-b", "over", stages=(1000, 250), ringing="morning", ring_at=160,
                             boundary="linked", resume=160)

    def test_event_link_direct_0_a_first(self):
        self.competing_event("zone-a", "direct", stages=(1000, 600), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_direct_0_b_first(self):
        self.competing_event("zone-b", "direct", stages=(1000, 600), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_direct_160_a_first(self):
        self.competing_event("zone-a", "direct", stages=(1000, 600), ringing="morning", ring_at=160,
                             boundary="linked", resume=160)

    def test_event_link_direct_160_b_first(self):
        self.competing_event("zone-b", "direct", stages=(1000, 600), ringing="morning", ring_at=160,
                             boundary="linked", resume=160)

    def test_event_link_rest_0_a_first(self):
        self.competing_event("zone-a", "rest", stages=(1000, 230), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_rest_0_b_first(self):
        self.competing_event("zone-b", "rest", stages=(1000, 230), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_wrap_0_a_first(self):
        self.competing_event("zone-a", "wrap", stages=(1000, 600, 30), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_wrap_0_b_first(self):
        self.competing_event("zone-b", "wrap", stages=(1000, 600, 30), ringing="morning", ring_at=160,
                             boundary="linked", resume=0)

    def test_event_link_expires_0_a_first(self):
        self.competing_event("zone-a", "expires", stages=(1000, 11), ringing="morning", ring_at=359,
                             boundary="linked", resume=0)

    def test_event_link_expires_0_b_first(self):
        self.competing_event("zone-b", "expires", stages=(1000, 11), ringing="morning", ring_at=359,
                             boundary="linked", resume=0)

    def test_event_boundary_night_a_first(self):
        self.competing_event("zone-a", "new", stages=(30, 870, 40), ringing="night", ring_at=1200,
                             boundary="night", resume=0)

    def test_event_boundary_night_b_first(self):
        self.competing_event("zone-b", "new", stages=(30, 870, 40), ringing="night", ring_at=1200,
                             boundary="night", resume=0)

    def test_event_boundary_night_resume_a_first(self):
        self.competing_event("zone-a", "new", stages=(30, 870, 40), ringing="night", ring_at=1200,
                             boundary="night", resume=1200)

    def test_event_boundary_night_resume_b_first(self):
        self.competing_event("zone-b", "new", stages=(30, 870, 40), ringing="night", ring_at=1200,
                             boundary="night", resume=1200)

    def test_event_boundary_night_expires_a_first(self):
        self.competing_event("zone-a", "new", stages=(30, 591, 40), ringing="night", ring_at=1439,
                             boundary="night", resume=0)

    def test_event_boundary_night_expires_b_first(self):
        self.competing_event("zone-b", "new", stages=(30, 591, 40), ringing="night", ring_at=1439,
                             boundary="night", resume=0)

    def test_event_boundary_active_a_first(self):
        self.competing_event("zone-a", "new", stages=(1000, 200, 40), ringing="afternoon", ring_at=460,
                             boundary="active", resume=0)

    def test_event_boundary_active_b_first(self):
        self.competing_event("zone-b", "new", stages=(1000, 200, 40), ringing="afternoon", ring_at=460,
                             boundary="active", resume=0)

    def test_event_boundary_active_resume_a_first(self):
        self.competing_event("zone-a", "new", stages=(1000, 200, 40), ringing="afternoon", ring_at=460,
                             boundary="active", resume=460)

    def test_event_boundary_active_resume_b_first(self):
        self.competing_event("zone-b", "new", stages=(1000, 200, 40), ringing="afternoon", ring_at=460,
                             boundary="active", resume=460)

    def test_event_boundary_active_expires_a_first(self):
        self.competing_event("zone-a", "new", stages=(1000, 261, 40), ringing="morning", ring_at=359,
                             boundary="active", resume=0)

    def test_event_boundary_active_expires_b_first(self):
        self.competing_event("zone-b", "new", stages=(1000, 261, 40), ringing="morning", ring_at=359,
                             boundary="active", resume=0)

    def test_event_boundary_closing_a_first(self):
        self.competing_event("zone-a", "new", stages=(1000, 200, 40), ringing="afternoon", ring_at=460,
                             boundary="closing")

    def test_event_boundary_closing_b_first(self):
        self.competing_event("zone-b", "new", stages=(1000, 200, 40), ringing="afternoon", ring_at=460,
                             boundary="closing")

    def test_event_intersection_sea_a_first(self):
        self.competing_event("zone-a", "new", sea=(100, 900), ringing="high", plate_phase="evening", ring_at=2050)

    def test_event_intersection_sea_b_first(self):
        self.competing_event("zone-b", "new", sea=(100, 900), ringing="high", plate_phase="evening", ring_at=2050)

    def test_event_intersection_sea_resume_a_first(self):
        self.competing_event("zone-a", "new", sea=(100, 900), ringing="high", plate_phase="evening", ring_at=2050, resume=2050)

    def test_event_intersection_sea_resume_b_first(self):
        self.competing_event("zone-b", "new", sea=(100, 900), ringing="high", plate_phase="evening", ring_at=2050, resume=2050)

    def test_event_intersection_disjoint_a_first(self):
        self.competing_event("zone-a", "new", sea=(80, 400), ringing="high", plate_phase="evening", ring_at=530)

    def test_event_intersection_disjoint_b_first(self):
        self.competing_event("zone-b", "new", sea=(80, 400), ringing="high", plate_phase="evening", ring_at=530)

    def test_event_intersection_later_a_first(self):
        self.competing_event("zone-a", "new", stages=(30, 200, 40), ringing="afternoon", ring_at=430)

    def test_event_intersection_later_b_first(self):
        self.competing_event("zone-b", "new", stages=(30, 200, 40), ringing="afternoon", ring_at=430)

    def test_event_intersection_later_resume_a_first(self):
        self.competing_event("zone-a", "new", stages=(30, 200, 40), ringing="afternoon", ring_at=430, resume=430)

    def test_event_intersection_later_resume_b_first(self):
        self.competing_event("zone-b", "new", stages=(30, 200, 40), ringing="afternoon", ring_at=430, resume=430)

    def test_event_intersection_expires_a_first(self):
        self.competing_event("zone-a", "new", stages=(30, 200, 71), ringing="morning", ring_at=359)

    def test_event_intersection_expires_b_first(self):
        self.competing_event("zone-b", "new", stages=(30, 200, 71), ringing="morning", ring_at=359)

    def test_event_window_late_a_first(self):
        self.competing_event("zone-a", "new", ringing="afternoon", plate_phase="evening", ring_at=620)

    def test_event_window_late_b_first(self):
        self.competing_event("zone-b", "new", ringing="afternoon", plate_phase="evening", ring_at=620)

    def test_event_window_late_resume_a_first(self):
        self.competing_event("zone-a", "new", ringing="afternoon", plate_phase="evening", ring_at=620, resume=620)

    def test_event_window_late_resume_b_first(self):
        self.competing_event("zone-b", "new", ringing="afternoon", plate_phase="evening", ring_at=620, resume=620)

    def test_event_window_too_short_a_first(self):
        self.competing_event("zone-a", "new", ringing="afternoon", plate_phase="night", ring_at=620)

    def test_event_window_too_short_b_first(self):
        self.competing_event("zone-b", "new", ringing="afternoon", plate_phase="night", ring_at=620)

    def test_event_window_midnight_a_first(self):
        self.competing_event("zone-a", "new", ringing="night", plate_phase="morning", ring_at=1400)

    def test_event_window_midnight_b_first(self):
        self.competing_event("zone-b", "new", ringing="night", plate_phase="morning", ring_at=1400)

    def test_event_window_occupied_a_first(self):
        self.competing_event("zone-a", "count", duration=1500, ring_at=500)

    def test_event_window_occupied_b_first(self):
        self.competing_event("zone-b", "count", duration=1500, ring_at=500)

    def test_event_window_occupied_resume_a_first(self):
        self.competing_event("zone-a", "count", duration=1500, ring_at=500, resume=500)

    def test_event_window_occupied_resume_b_first(self):
        self.competing_event("zone-b", "count", duration=1500, ring_at=500, resume=500)

    def test_event_window_far_priority(self):
        self.competing_event("zone-a", "late", gate="priority", ringing="morning", day=365)

    def test_event_window_far_priority_b_first(self):
        self.competing_event("zone-b", "late", gate="priority", ringing="morning", day=365)

    def test_event_clock_cross_a_first(self):
        self.competing_event("zone-a", "count", duration=500)

    def test_event_clock_cross_b_first(self):
        self.competing_event("zone-b", "count", duration=500)

    def test_event_clock_remaining_a_first(self):
        self.competing_event("zone-a", "count", duration=500, resume=359)

    def test_event_clock_remaining_b_first(self):
        self.competing_event("zone-b", "count", duration=500, resume=359)

    def test_event_clock_boundary_a_first(self):
        self.competing_event("zone-a", "count", duration=360)

    def test_event_clock_boundary_b_first(self):
        self.competing_event("zone-b", "count", duration=360)

    def test_event_clock_early_a_first(self):
        self.competing_event("zone-a", "count", duration=359)

    def test_event_clock_early_b_first(self):
        self.competing_event("zone-b", "count", duration=359)

    def test_event_clock_morning_a_first(self):
        self.competing_event("zone-a", "late", gate="phase", ringing="morning")

    def test_event_clock_morning_b_first(self):
        self.competing_event("zone-b", "late", gate="phase", ringing="morning")

    def test_event_clock_evening_a_first(self):
        self.competing_event("zone-a", "new", gate="phase", ringing="evening")

    def test_event_clock_evening_b_first(self):
        self.competing_event("zone-b", "new", gate="phase", ringing="evening")

    def test_event_clock_elapsed_a_first(self):
        self.competing_event("zone-a", "count", duration=359, resume=350)

    def test_event_clock_elapsed_b_first(self):
        self.competing_event("zone-b", "count", duration=359, resume=350)

    def test_event_clock_after_a_first(self):
        self.competing_event("zone-a", "count", duration=500, resume=360)

    def test_event_clock_after_b_first(self):
        self.competing_event("zone-b", "count", duration=500, resume=360)

    def test_event_clock_during_a_first(self):
        self.competing_event("zone-a", "higher", busy=800, ringing="evening")

    def test_event_clock_during_b_first(self):
        self.competing_event("zone-b", "higher", busy=800, ringing="evening")

    def test_event_clock_expiry_a_first(self):
        self.competing_event("zone-a", "higher", busy=720, ringing="evening")

    def test_event_clock_expiry_b_first(self):
        self.competing_event("zone-b", "higher", busy=720, ringing="evening")

    def test_event_clock_stress(self):
        self.competing_event("zone-a", "late", gate="priority", stress=True)

    def test_contender_start_flag_a_first(self):
        self.competing_event("zone-a", "new", gate="flag")

    def test_contender_start_flag_b_first(self):
        self.competing_event("zone-b", "new", gate="flag")

    def test_contender_start_day_a_first(self):
        self.competing_event("zone-a", "new", gate="day")

    def test_contender_start_day_b_first(self):
        self.competing_event("zone-b", "new", gate="day")

    def test_contender_start_ready_a_first(self):
        self.competing_event("zone-a", "new", gate="ready")

    def test_contender_start_ready_b_first(self):
        self.competing_event("zone-b", "new", gate="ready")

    def test_contender_start_tomorrow_a_first(self):
        self.competing_event("zone-a", "new", gate="tomorrow")

    def test_contender_start_tomorrow_b_first(self):
        self.competing_event("zone-b", "new", gate="tomorrow")

    def test_contender_start_plate_a_first(self):
        self.competing_event("zone-a", "late", gate="plate")

    def test_contender_start_plate_b_first(self):
        self.competing_event("zone-b", "late", gate="plate")

    def test_contender_start_priority_a_first(self):
        self.competing_event("zone-a", "late", gate="priority")

    def test_contender_start_priority_b_first(self):
        self.competing_event("zone-b", "late", gate="priority")

    def test_contender_start_phase_a_first(self):
        self.competing_event("zone-a", "new", gate="phase")

    def test_contender_start_phase_b_first(self):
        self.competing_event("zone-b", "new", gate="phase")

    def test_contender_start_cooldown_a_first(self):
        self.competing_event("zone-a", "new", gate="cooldown")

    def test_contender_start_cooldown_b_first(self):
        self.competing_event("zone-b", "new", gate="cooldown")

    def test_competing_event_wait_a_first(self):
        self.competing_event("zone-a", "wait")

    def test_competing_event_wait_b_first(self):
        self.competing_event("zone-b", "wait")

    def test_competing_event_count_a_first(self):
        self.competing_event("zone-a", "count")

    def test_competing_event_count_b_first(self):
        self.competing_event("zone-b", "count")

    def test_competing_event_stop_a_first(self):
        self.competing_event("zone-a", "stop")

    def test_competing_event_stop_b_first(self):
        self.competing_event("zone-b", "stop")

    def test_competing_event_already_a_first(self):
        self.competing_event("zone-a", "already")

    def test_competing_event_already_b_first(self):
        self.competing_event("zone-b", "already")

    def test_competing_event_spent_a_first(self):
        self.competing_event("zone-a", "spent")

    def test_competing_event_spent_b_first(self):
        self.competing_event("zone-b", "spent")

    def test_competing_event_higher_a_first(self):
        self.competing_event("zone-a", "higher")

    def test_competing_event_higher_b_first(self):
        self.competing_event("zone-b", "higher")

    def test_competing_event_natural_a_first(self):
        self.competing_event("zone-a", "natural")

    def test_competing_event_natural_b_first(self):
        self.competing_event("zone-b", "natural")

    def test_competing_event_credited_a_first(self):
        self.competing_event("zone-a", "credited")

    def test_competing_event_credited_b_first(self):
        self.competing_event("zone-b", "credited")

    def test_competing_event_new_a_first(self):
        self.competing_event("zone-a", "new")

    def test_competing_event_new_b_first(self):
        self.competing_event("zone-b", "new")

    def event_auto(self, first, route):
        from test_shared_world import BELL
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        zone = self.pack / "zones" / a
        (zone / "events").mkdir()
        if route != "before":
            quest = zone / "quests/quest-lighthouse.md"
            quest.write_text(quest.read_text("utf-8").replace("requires_flags: []",
                             "requires_flags: [harbor_bell_rung]", 1), "utf-8")
        starts = dict(requires_flags=["harbor_bell_rung"])
        if route == "tomorrow":
            starts.update(from_day=2)
        if route == "phase":
            starts.update(phases=["evening"])
        if route in ("busy", "instant"):
            fair = simple("fair", 100, starts=starts)
            if route == "instant":
                fair["stages"][0].update(done_when=dict(flags=["harbor_bell_rung"]))
            self.write("zones/zone-a/events/fair.yaml", **fair)
        if route in ("rest", "spent"):
            self.write("zones/zone-a/events/fair.yaml", **simple("fair", 1, starts={"from_day": 1}))
        tide = simple("tide", 500, 500, starts=starts)
        if route in ("rest", "spent", "busy", "instant"):
            tide.update(rest_minutes=200 if route == "rest" else 0)
        if route != "open":
            tide["counts"] = {"hit": dict(name="銅盤", goal=2 if route == "higher" else 1, flags=["relic_found"])}
        tide["stages"][0].update(next="end", done_when=dict(flags=["relic_found"]), done_next="s1")
        if route != "open":
            tide["stages"][1].update(done_when=dict(counts=["hit"]))
        self.write("zones/zone-a/events/tide.yaml", **tide)
        self.stock_up([SELL])
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["點亮燈籠"], start=True)
        self.on(b)
        (zone / "quests/give.md").write_text("""---
quest_id: give
title: 送燈
type: side_story
zone_id: zone-a
during: [tide/s1]
flag_rules:
  steps_clear: {trigger: 玩家掃過石階}
---
掃過石階。
""", "utf-8")
        self.stock_up([SELL, dict(PAID, gets={"lamp": 1}), dict(id="give", name="送燈", flag="steps_clear", gives={"lamp": 1})])
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world.bag
        self.assertEqual(before["once"].count("zone-a/lit_wage"), 1)
        w = self.on(a, accept=True).world
        if route == "before":
            self.on(a, *RELIC, lines=["我打開木箱。"])
        else:
            self.assertNotIn("relic_found", w.settable_flags())
        w = self.on(a, *BELL, lines=["敲響銅鐘"]).world
        self.assertIn("harbor_bell_rung", w.flags)
        delayed = route in ("tomorrow", "phase", "busy", "rest")
        if route != "before":
            if delayed:
                self.assertEqual(w.event and w.event["id"], "fair" if route == "busy" else None)
            else:
                self.assertEqual((w.event["stage"], w.event["counts"]), ("s0", {} if route == "open" else {"hit": 0}))
            w = self.on(a, *RELIC, lines=["我打開木箱。"]).world
        self.assertIn("relic_found", w.flags)
        if delayed:
            session, key = self.game(a)
            with SaveRoot.open(self.base / "save") as root:
                game = SaveGame(root)
                game.resume(session, key)
                at = {"tomorrow": 1440, "phase": sum(p.minutes for p in w.phases[:2]), "busy": 150, "rest": 210}
                session.advance(at[route] - session.world.minute)
                game.write(session, key)
            w = self.on(a).world
        if route in ("forced", "spent", "instant"):
            self.assertIsNone(w.event)
            self.assertEqual(w.past["tide"]["through"], ["s0", "s1"])
            self.assertNotIn("steps_clear", w.settable_flags())
            retry = [] if "lamp" in w.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        else:
            self.assertEqual((w.event["id"], w.event["stage"]), ("tide", "s1"))
            self.assertEqual(before["items"].get("lamp", 0), 1)
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        for z in (b, a, b):
            saved = self.on(z, accept=True).world
            self.assertEqual(self.has(saved), (400, {"oil": 1}))
            self.assertEqual(saved.bag["once"].count("zone-a/lit_wage"), 1)
        self.assertEqual(before["items"].get("lamp", 0), int(route not in ("forced", "spent", "instant")))

    def test_event_auto_forced_a_first(self):
        self.event_auto("zone-a", "forced")

    def test_event_auto_forced_b_first(self):
        self.event_auto("zone-b", "forced")

    def test_event_auto_before_a_first(self):
        self.event_auto("zone-a", "before")

    def test_event_auto_before_b_first(self):
        self.event_auto("zone-b", "before")

    def test_event_auto_tomorrow_a_first(self):
        self.event_auto("zone-a", "tomorrow")

    def test_event_auto_tomorrow_b_first(self):
        self.event_auto("zone-b", "tomorrow")

    def test_event_auto_higher_a_first(self):
        self.event_auto("zone-a", "higher")

    def test_event_auto_higher_b_first(self):
        self.event_auto("zone-b", "higher")

    def test_event_auto_open_a_first(self):
        self.event_auto("zone-a", "open")

    def test_event_auto_open_b_first(self):
        self.event_auto("zone-b", "open")

    def test_event_auto_phase_a_first(self):
        self.event_auto("zone-a", "phase")

    def test_event_auto_phase_b_first(self):
        self.event_auto("zone-b", "phase")

    def test_event_auto_rest_a_first(self):
        self.event_auto("zone-a", "rest")

    def test_event_auto_rest_b_first(self):
        self.event_auto("zone-b", "rest")

    def test_event_auto_busy_a_first(self):
        self.event_auto("zone-a", "busy")

    def test_event_auto_busy_b_first(self):
        self.event_auto("zone-b", "busy")

    def test_event_auto_spent_a_first(self):
        self.event_auto("zone-a", "spent")

    def test_event_auto_spent_b_first(self):
        self.event_auto("zone-b", "spent")

    def test_event_auto_instant_a_first(self):
        self.event_auto("zone-a", "instant")

    def test_event_auto_instant_b_first(self):
        self.event_auto("zone-b", "instant")

    def event_counts(self, first, route):
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        zone = self.pack / "zones" / a
        (zone / "events").mkdir()
        timeout = route in ("repeat", "once")
        tide = simple("tide", 5 if timeout else 500, 20, starts={"from_day": 1},
                      repeatable=route == "repeat", rest_minutes=1440)
        if not timeout:
            sources = ["relic_found"]
            if route == "credited":
                sources.append("lantern_lit")
            if route == "other":
                sources.append("shell_found")
            tide["counts"] = {"hit": dict(name="尋獲寶物", goal=2 if route in ("partial", "credited") else 1, flags=sources)}
            entry, exit_when = {"counts": ["hit"]}, {"flags": ["relic_found"]}
            if route in ("flag", "partial", "credited"):
                entry, exit_when = exit_when, entry
            tide["stages"][0].update(next="end", done_when=entry, done_next="s1")
            if route != "open":
                tide["stages"][1].update(done_when=exit_when)
            if route == "other":
                (zone / "quests/shell.md").write_text("""---
quest_id: shell
title: 尋貝
type: side_story
zone_id: zone-a
flag_rules:
  shell_found: {trigger: 玩家找到貝殼}
---
尋找貝殼。
""", "utf-8")
        self.write("zones/zone-a/events/tide.yaml", **tide)
        self.stock_up([SELL])
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["點亮燈籠"], start=True)
        self.on(b)
        target = "s0" if timeout else "s1"
        (zone / "quests/give.md").write_text(f"""---
quest_id: give
title: 送燈
type: side_story
zone_id: zone-a
during: [tide/{target}]
flag_rules:
  steps_clear: {{trigger: 玩家掃過石階}}
---
掃過石階。
""", "utf-8")
        self.stock_up([SELL, dict(PAID, gets={"lamp": 1}), dict(id="give", name="送燈", flag="steps_clear", gives={"lamp": 1})])
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world.bag
        self.assertEqual(before["once"].count("zone-a/lit_wage"), 1)
        self.assertEqual(self.on(a, accept=True).world.event["stage"], "s1" if timeout else "s0")
        if timeout:
            session, key = self.game(a)
            with SaveRoot.open(self.base / "save") as root:
                game = SaveGame(root)
                game.resume(session, key)
                session.advance(1465 - session.world.minute)
                game.write(session, key)
            w = self.on(a).world
        elif route == "other":
            w = self.on(a, deal([], (), ["shell_found"]), shop("找到貝殼了。", ()), lines=["找到貝殼"]).world
            self.assertNotIn("relic_found", w.flags)
        else:
            w = self.on(a, *RELIC, lines=["我打開木箱。"]).world
            self.assertIn("relic_found", w.flags)
        blocked = route in ("once", "count", "flag")
        if blocked:
            self.assertIsNone(w.event)
            self.assertEqual(w.past["tide"]["through"], ["s0", "s1"])
            self.assertNotIn("steps_clear", w.settable_flags())
            retry = [] if "lamp" in w.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        else:
            self.assertEqual((w.event["run"], w.event["stage"]), (2 if timeout else 1, target))
            if not timeout:
                self.assertEqual(w.event["counts"], {"hit": 1})
            self.assertEqual(before["items"].get("lamp", 0), 1)
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        for z in (b, a, b):
            saved = self.on(z, accept=True).world
            self.assertEqual(self.has(saved), (400, {"oil": 1}))
            self.assertEqual(saved.bag["once"].count("zone-a/lit_wage"), 1)
        self.assertEqual(before["items"].get("lamp", 0), int(not blocked))

    def test_event_counts_repeat_a_first(self):
        self.event_counts("zone-a", "repeat")

    def test_event_counts_repeat_b_first(self):
        self.event_counts("zone-b", "repeat")

    def test_event_counts_once_a_first(self):
        self.event_counts("zone-a", "once")

    def test_event_counts_once_b_first(self):
        self.event_counts("zone-b", "once")

    def test_event_counts_count_a_first(self):
        self.event_counts("zone-a", "count")

    def test_event_counts_count_b_first(self):
        self.event_counts("zone-b", "count")

    def test_event_counts_flag_a_first(self):
        self.event_counts("zone-a", "flag")

    def test_event_counts_flag_b_first(self):
        self.event_counts("zone-b", "flag")

    def test_event_counts_other_a_first(self):
        self.event_counts("zone-a", "other")

    def test_event_counts_other_b_first(self):
        self.event_counts("zone-b", "other")

    def test_event_counts_partial_a_first(self):
        self.event_counts("zone-a", "partial")

    def test_event_counts_partial_b_first(self):
        self.event_counts("zone-b", "partial")

    def test_event_counts_credited_a_first(self):
        self.event_counts("zone-a", "credited")

    def test_event_counts_credited_b_first(self):
        self.event_counts("zone-b", "credited")

    def test_event_counts_open_a_first(self):
        self.event_counts("zone-a", "open")

    def test_event_counts_open_b_first(self):
        self.event_counts("zone-b", "open")

    def event_order(self, first, route):
        from test_fights import CRAB, SEEN
        from test_shared_world import TIDE_BELL
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        bell = "zone-b/tide_bell_tolled"
        self.plain += "\n  tide_bell_tolled: {owner: zone-b}\n"
        zone = self.pack / "zones" / a
        (zone / "events").mkdir()
        tide = simple("tide", 15, 500, starts={"from_day": 1})
        start, later = tide["stages"]
        by_time = route in ("wait", "early", "already")
        start.update(done_when={"flags": [bell]}, done_next="end")
        target = "s1"
        if not by_time:
            start.update(next="end", done_next="s1")
            if route != "open":
                later["done_when"] = {"flags": [bell, "relic_found"] if route == "partial" else [bell]}
            if route == "successor":
                target = "s2"
                later.update(next="end", done_next=target)
                tide["stages"].append(simple("tide", 500)["stages"][0] | {"id": target})
        self.write("zones/zone-a/events/tide.yaml", **tide)
        self.gate_pack()
        hit = {"narration": "你揮劍。" + SEEN}
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), hit,
                lines=["點亮燈籠", "攻擊石蟹"], start=True)
        if route == "early":
            self.on(b, *TIDE_BELL, lines=["敲響潮鐘"])
        else:
            self.on(b)
        if route == "already":
            self.assertEqual(self.on(a, hit, lines=["防守"]).world.event["stage"], "s1")
        self.crab_delivery(dict(CRAB, hp=30, until_flags=["lantern_lit"]))
        f = zone / "quests/crab.md"
        body = f.read_text("utf-8").replace("flag_rules:", f"during: [tide/{target}]\nflag_rules:")
        if by_time:
            body = body.replace("crab_beaten: {}", f"crab_beaten: {{requires_flags: [{bell}]}}")
        f.write_text(body, "utf-8")
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world
        self.assertIn("zone-a/lit_wage", before.bag["once"])
        w = self.on(a, accept=True).world
        self.assertIsNotNone(w.fighting())
        if route != "early":
            self.assertEqual(w.event["stage"], "s1" if route == "already" else "s0")
            if route == "wait":
                self.assertEqual(self.on(a, hit, lines=["防守"]).world.event["stage"], "s1")
            self.on(b, *TIDE_BELL, lines=["敲響潮鐘"])
        won = self.on(a, hit, lines=["攻擊"]).world
        if route in ("early", "instant"):
            self.assertIsNone(won.event)
            self.assertEqual("s1" in won.past["tide"]["through"], route == "instant")
            self.assertNotIn("crab_beaten", won.flags)
            self.assertFalse(won.foes_here())
            retry = [] if "lamp" in won.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        else:
            self.assertEqual(won.event["stage"], target)
            self.assertIn("crab_beaten", won.flags)
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        for z in (a, b, a):
            self.assertEqual(self.has(self.on(z, accept=True).world), (400, {"oil": 1}))
        self.assertEqual(before.bag["items"].get("lamp", 0), int(route not in ("early", "instant")))

    def test_event_order_wait_a_first(self):
        self.event_order("zone-a", "wait")

    def test_event_order_wait_b_first(self):
        self.event_order("zone-b", "wait")

    def test_event_order_instant_a_first(self):
        self.event_order("zone-a", "instant")

    def test_event_order_instant_b_first(self):
        self.event_order("zone-b", "instant")

    def test_event_order_successor_a_first(self):
        self.event_order("zone-a", "successor")

    def test_event_order_successor_b_first(self):
        self.event_order("zone-b", "successor")

    def test_event_order_early_a_first(self):
        self.event_order("zone-a", "early")

    def test_event_order_early_b_first(self):
        self.event_order("zone-b", "early")

    def test_event_order_partial_a_first(self):
        self.event_order("zone-a", "partial")

    def test_event_order_partial_b_first(self):
        self.event_order("zone-b", "partial")

    def test_event_order_open_a_first(self):
        self.event_order("zone-a", "open")

    def test_event_order_open_b_first(self):
        self.event_order("zone-b", "open")

    def test_event_order_already_a_first(self):
        self.event_order("zone-a", "already")

    def test_event_order_already_b_first(self):
        self.event_order("zone-b", "already")

    def event_path(self, first, later=False, control=None):
        from test_fights import CRAB, SEEN
        from test_shared_world import TIDE_BELL
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        bell = "zone-b/tide_bell_tolled"
        self.plain += "\n  tide_bell_tolled: {owner: zone-b}\n"
        zone = self.pack / "zones" / a
        (zone / "events").mkdir()
        lengths = [30, 500] if later else [500]
        event = simple("tide", *lengths, starts={"from_day": 1})
        stage = event["stages"][-1]
        target = stage["id"]
        if control != "open":
            stage["done_when"] = {"flags": [bell, "relic_found"] if control == "partial" else [bell]}
        if control == "next":
            target = "s2"
            stage.update(next="end", done_next=target)
            event["stages"].append(simple("tide", 500)["stages"][0] | {"id": target})
        self.write("zones/zone-a/events/tide.yaml", **event)
        self.gate_pack()
        hit = {"narration": "你揮劍。" + SEEN}
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), lines=["點亮燈籠"], start=True)
        if control == "relic":
            self.on(a, *RELIC, lines=["我打開木箱。"])
        self.on(a, hit, lines=["攻擊石蟹"])
        if later:
            self.on(b, *TIDE_BELL, lines=["敲響潮鐘"])
        else:
            self.on(b)
        self.crab_delivery(dict(CRAB, hp=30, until_flags=["lantern_lit"]))
        f = zone / "quests/crab.md"
        body = f.read_text("utf-8").replace("flag_rules:", f"during: [tide/{target}]\nflag_rules:")
        if not later:
            body = body.replace("crab_beaten: {}", f"crab_beaten: {{requires_any_flags: [{bell}, relic_found]}}")
        f.write_text(body, "utf-8")
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world
        self.assertIn("zone-a/lit_wage", before.bag["once"])
        if later:
            session, lock = self.game(a)
            with SaveRoot.open(self.base / "save") as root:
                game = SaveGame(root)
                game.resume(session, lock, accept_pack_change=True)
                self.assertEqual(session.world.event["stage"], "s0")
                session.advance(30 - session.world.minute)
                game.write(session, lock)
        elif control != "relic":
            self.assertEqual(self.on(a, accept=True).act("打開木箱").reason, "fight_move")
            self.on(b, *TIDE_BELL, lines=["敲響潮鐘"])
        w = self.on(a, accept=True).world
        self.assertIsNotNone(w.fighting())
        if control:
            self.assertEqual(w.event["stage"], target)
        else:
            self.assertIsNone(w.event)
            self.assertIn(target, w.past["tide"]["through"])
        won = self.on(a, hit, lines=["攻擊"]).world
        self.assertEqual("crab_beaten" in won.flags, bool(control))
        if control:
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        else:
            self.assertFalse(won.foes_here())
            self.assertNotIn("steps_clear", won.settable_flags())
            retry = [] if "lamp" in won.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        for z in (a, b, a):
            self.assertEqual(self.has(self.on(z, accept=True).world), (400, {"oil": 1}))
        self.assertEqual(before.bag["items"].get("lamp", 0), int(bool(control)))

    def test_event_path_now_a_first(self):
        self.event_path("zone-a", False)

    def test_event_path_now_b_first(self):
        self.event_path("zone-b", False)

    def test_event_path_later_a_first(self):
        self.event_path("zone-a", True)

    def test_event_path_later_b_first(self):
        self.event_path("zone-b", True)

    def test_event_path_now_open_a_first(self):
        self.event_path("zone-a", False, "open")

    def test_event_path_now_open_b_first(self):
        self.event_path("zone-b", False, "open")

    def test_event_path_later_open_a_first(self):
        self.event_path("zone-a", True, "open")

    def test_event_path_later_open_b_first(self):
        self.event_path("zone-b", True, "open")

    def test_event_path_now_relic_a_first(self):
        self.event_path("zone-a", False, "relic")

    def test_event_path_now_relic_b_first(self):
        self.event_path("zone-b", False, "relic")

    def test_event_path_later_next_a_first(self):
        self.event_path("zone-a", True, "next")

    def test_event_path_later_next_b_first(self):
        self.event_path("zone-b", True, "next")

    def test_event_path_unset_flag_does_not_finish_stage(self):
        self.event_path("zone-b", True, "partial")

    def settled_delivery(self, first, case, deliver=False):
        from test_fights import CRAB, SEEN
        from test_shared_world import TIDE_BELL
        from test_world_events import simple

        a, b = "zone-a", "zone-b"
        self.plain += "\n  tide_bell_tolled: {owner: zone-b}\n"
        zone = self.pack / "zones" / a
        (zone / "events").mkdir()
        hit = {"narration": "你揮劍。" + SEEN}

        def tide(minutes):
            event = simple("tide", minutes, starts={"from_day": 1})
            if case == "bell":
                event["stages"][0]["done_when"] = {"flags": ["zone-b/tide_bell_tolled"]}
            self.write("zones/zone-a/events/tide.yaml", **event)

        tide(10 if case == "alt" else 500)
        self.gate_pack()
        self.on(a, deal([], (), ["lantern_lit"]), shop("燈亮了。", ()), hit, lines=["點亮燈籠", "攻擊石蟹"], start=True)
        if case != "bell" or not deliver:
            self.on(b, *TIDE_BELL, lines=["敲響潮鐘"])
        else:
            self.on(b)
        if case == "short":
            tide(300 if deliver else 10)
        self.crab_delivery(dict(CRAB, hp=30, until_flags=["lantern_lit"]))
        f = zone / "quests/crab.md"
        f.write_text(f.read_text("utf-8").replace("  crab_beaten: {}", ""), "utf-8")

        def quest(name, body):
            (f.parent / (name + ".md")).write_text(
                f"---\nquest_id: {name}\ntitle: 石階\ntype: side_story\nzone_id: zone-a\n{body}\n", "utf-8")

        quest("watch", "during: [tide]\n---\n打贏石蟹 → `world_flag.crab_beaten = true`")
        if case in ("alt", "other"):
            until = "steps_clear" if deliver and case == "alt" else "lantern_lit"
            quest("alt", f"until_flags: [{until}]\nflag_rules:\n  crab_beaten: {{trigger: 打贏石蟹}}\n---\n打贏石蟹。")
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        before = self.on(first, accept=True).world
        self.assertIn("zone-a/lit_wage", before.bag["once"])
        w = self.on(a, accept=True).world
        self.assertIsNotNone(w.fighting())
        self.assertEqual(bool(w.event), deliver and case != "alt")
        if not w.event:
            self.assertIn("tide", w.past)
        won = self.on(a, hit, lines=["攻擊"]).world
        self.assertEqual("crab_beaten" in won.flags, deliver)
        if deliver:
            self.assertEqual(self.has(before), (400, {"oil": 1, "lamp": 1}))
            self.on(a, deal([], (), ["steps_clear"]), shop("石階乾淨了。", ()), lines=["掃過石階"])
            self.assertIn("steps_clear", self.on(a).world.flags)
        else:
            self.assertFalse(won.foes_here())
            retry = [] if "lamp" in won.bag["items"] else [deal([])]
            self.on(a, deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        for z in (a, b, a):
            self.assertEqual(self.has(self.on(z, accept=True).world), (400, {"oil": 1}))
        self.assertEqual(before.bag["items"].get("lamp", 0), int(deliver))

    def test_settled_bell_a_first(self):
        self.settled_delivery("zone-a", "bell")

    def test_settled_bell_b_first(self):
        self.settled_delivery("zone-b", "bell")

    def test_settled_bell_open(self):
        self.settled_delivery("zone-b", "bell", True)

    def test_settled_short_a_first(self):
        self.settled_delivery("zone-a", "short")

    def test_settled_short_b_first(self):
        self.settled_delivery("zone-b", "short")

    def test_settled_short_open(self):
        self.settled_delivery("zone-b", "short", True)

    def test_settled_alt_a_first(self):
        self.settled_delivery("zone-a", "alt")

    def test_settled_alt_b_first(self):
        self.settled_delivery("zone-b", "alt")

    def test_settled_alt_open(self):
        self.settled_delivery("zone-b", "alt", True)

    def test_settled_expired_trigger_other_open(self):
        self.settled_delivery("zone-b", "other", True)

    def test_watch_delivery_local_a_first(self):
        self.watch_delivery("zone-a", "local", True)

    def test_watch_delivery_local_b_first(self):
        self.watch_delivery("zone-b", "local", True)

    def test_watch_delivery_ended_a_first(self):
        self.watch_delivery("zone-a", "ended", False)

    def test_watch_delivery_ended_b_first(self):
        self.watch_delivery("zone-b", "ended", False)

    def test_watch_delivery_shared_b_first(self):
        self.watch_delivery("zone-b", "shared", False)

    def test_watch_delivery_watcher_b_first(self):
        self.watch_delivery("zone-b", "watcher", False)

    def test_watch_delivery_passed_b_first(self):
        self.watch_delivery("zone-b", "passed", False)

    def test_watch_delivery_open_b_first(self):
        self.watch_delivery("zone-b", "open", True)

    def test_watch_delivery_future_b_first(self):
        self.watch_delivery("zone-b", "future", True)

    def test_watch_delivery_repeat_b_first(self):
        self.watch_delivery("zone-b", "repeat", True)

    def test_watch_delivery_another_b_first(self):
        self.watch_delivery("zone-b", "another", True)

    def test_declaration_gate_quest(self):
        self.path_gate("zone-a", bell=True, declaration="quest")

    def test_declaration_gate_quest_b_first(self):
        self.path_gate("zone-b", bell=True, declaration="quest")

    def test_declaration_gate_npc(self):
        self.path_gate("zone-a", bell=True, declaration="npc")

    def test_declaration_gate_npc_b_first(self):
        self.path_gate("zone-b", bell=True, declaration="npc")

    def test_declaration_gate_quest_no_deadline(self):
        self.path_gate("zone-a", bell=True, closes=False, declaration="quest")

    def test_declaration_gate_npc_no_deadline(self):
        self.path_gate("zone-a", bell=True, closes=False, declaration="npc")

    def test_declaration_gate_explicit_trigger(self):
        self.path_gate("zone-a", bell=True, immediate=True, declaration="trigger")

    def test_declaration_gate_another_open(self):
        self.path_gate("zone-b", bell=True, immediate=True, declaration="another")

    def test_path_gate_foe_leaves(self):
        self.path_gate("zone-a")

    def test_path_gate_foe_leaves_b_first(self):
        self.path_gate("zone-b")

    def test_path_gate_bell_ends_quest(self):
        self.path_gate("zone-a", bell=True)

    def test_path_gate_bell_ends_quest_b_first(self):
        self.path_gate("zone-b", bell=True)

    def test_path_gate_can_return(self):
        self.path_gate("zone-a", returns=True)

    def test_path_gate_return_before_bell(self):
        self.path_gate("zone-b", returns=True, late=True)

    def test_path_gate_no_deadline(self):
        self.path_gate("zone-b", closes=False)

    def test_path_gate_optional_bell(self):
        self.path_gate("zone-b", bell=True, either=True)

    def test_path_gate_without_bell(self):
        self.path_gate("zone-a", bell=True, immediate=True)

    def test_victory_deadline_a_first(self):
        self.victory_deadline()

    def test_victory_deadline_b_first(self):
        self.victory_deadline("zone-b")

    def test_victory_deadline_retreat(self):
        self.victory_deadline(flee=True)

    def test_victory_deadline_removed(self):
        self.victory_deadline(closes=False)

    def test_victory_deadline_retained(self):
        self.victory_deadline(keep=True)

    def test_victory_deadline_immediately_winnable(self):
        self.victory_deadline(immediate=True)

    def test_victory_deadline_only_b_then_a(self):
        self.victory_deadline("zone-b", b_before_a=True)

    def test_across_battle_bell(self):
        self.shore_delivery()

    def test_across_battle_resume_elsewhere(self):
        self.shore_delivery(resume="zone-b")

    def test_across_battle_two_saved_victories_in_order(self):
        self.shore_delivery(second=True)

    def no_shore_sale(self, need):
        hit, _ = self.other_shore("shore_won", second=True, second_needs=need)
        self.assertNotIn("shore_won", self.on("zone-b", hit, accept=True, lines=["攻擊"]).world.flags)
        here = self.on("zone-a", hit, lines=["攻擊"]).world
        self.assertNotIn("crab_beaten", here.flags)
        retry = [] if "lamp" in here.bag["items"] else [deal([])]
        self.on("zone-a", deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        self.assertEqual(self.has(self.on("zone-a").world), (400, {"oil": 1}))

    def test_across_battle_second_victory_cannot_use_an_action_in_the_first(self):
        self.no_shore_sale("zone-a/keepsake_received")

    def test_across_battle_second_victory_cannot_use_a_later_local_action(self):
        self.no_shore_sale("tide_message_refused")

    def test_across_battle_only_solo_can_leave_for_a_personal_flag(self):
        _, here = self.other_shore("tide_message_refused", gate="player")
        held = {"zone-a": {"lantern_lit"}}
        fights = {"zone-a": here.fight}
        self.assertNotIn("made_up", SharedWorld._bag_now(None, self.zones, held, held, fights=fights))
        self.assertEqual(self.has(here), (400, {"oil": 1, "lamp": 1}))

    def test_saved_battle_cannot_wait_for_the_fighters_own_lantern(self):
        from test_fights import tells

        self.gate_save("zoe")
        self.victory_needs("lantern_lit")
        w = self.reopen_bag()
        preview = w.bag_of(w.players["alice"])
        self.gate_turn(w, "alice", "散步")
        self.assertEqual(w.act("zoe", "點亮燈籠", script(), attempts=1).reason, "fight_move")
        result = w.act("zoe", "攻擊", tells("你揮劍。"))
        self.assertEqual((result.fight["end"], result.flags_set), ("won", ()))
        self.gate_turn(w, "zoe", "點亮燈籠", "lantern_lit")
        sale = w.act("alice", "我賣燈。", script(deal("sell_lamp"), shop(), deal([]), shop()), attempts=3)
        self.assertTrue(sale.committed, sale)
        w.close()
        self.assertEqual(self.has(self.reopen_bag().players["alice"]), (400, {"oil": 1}))
        self.assertIsNone(sale.trade)
        self.assertEqual([item["name"] for item in preview["items"]], ["燈油"])

    def solo_battle(self, until):
        from test_fights import CRAB, SEEN

        self.gate_pack()
        self.on("zone-a", {**plan("點亮燈籠", (), ["lantern_lit"]), "trade": []}, scene("你點亮燈籠。"),
                {"narration": "你揮劍。" + SEEN}, lines=["點亮燈籠", "攻擊石蟹"], start=True)
        self.crab_delivery({**CRAB, "hp": 30, "until_flags": [until]})
        self.victory_needs("keepsake_received")
        saved = self.on("zone-a", accept=True)
        self.assertIsNotNone(saved.world.fighting())
        won = self.on("zone-a", {"narration": "你揮劍。" + SEEN}, lines=["攻擊"])
        self.assertNotIn("crab_beaten", won.world.flags)
        return won.world

    def test_solo_saved_battle_cannot_supply_a_lamp_for_sale(self):
        world = self.solo_battle("lantern_lit")
        self.assertFalse(world.foes_here())
        retry = [] if "lamp" in world.bag["items"] else [deal([])]
        self.on("zone-a", deal("sell_lamp"), *retry, shop(), lines=["我賣燈。"])
        self.assertEqual(self.has(self.on("zone-a").world), (400, {"oil": 1}))

    def test_solo_saved_battle_can_be_fought_again_after_taking_the_keepsake(self):
        from test_fights import SEEN

        self.assertEqual(self.has(self.solo_battle("harbor_bell_rung")), (400, {"oil": 1, "lamp": 1}))
        hit = {"narration": "你揮劍。" + SEEN}
        won = self.on("zone-a", {**KEEPSAKE[0], "trade": []}, KEEPSAKE[1], hit, hit,
                      lines=["我收下信物。", "攻擊石蟹", "攻擊"])
        self.assertIn("crab_beaten", won.world.flags)
        self.on("zone-a", {**plan("掃過石階", (), ["steps_clear"]), "trade": []}, scene("你掃過石階。"), lines=["掃過石階"])
        self.assertEqual(self.has(self.on("zone-a").world), (400, {"oil": 1}))

    def test_saved_battle_cannot_wait_for_a_world_flag_only_the_fighter_can_set(self):
        self.gate_save("zoe")
        w = self.reopen_bag()
        fight = w.players["zoe"].living["fight"]
        rules = World(self.zones["zone-a"]).rules
        rules["crab_beaten"]["requires_flags"] = ["relic_found"]
        rules["relic_found"]["requires_flags"] = ["keepsake_received"]
        rules["keepsake_received"]["requires_flags"] = ["gate_open"]
        mine = {"zone-a": {"lantern_lit"}}
        held = {"zone-a": {"lantern_lit", "harbor_bell_rung"}}
        keepsake = {"zone-a": {"keepsake_received"}}
        fighter = (keepsake, "zone-a", fight)
        friend = (keepsake, "zone-a", None)
        self.assertNotIn("made_up", SharedWorld._bag_now(None, self.zones, mine, held, helpers=[fighter]))
        self.assertIn("made_up", SharedWorld._bag_now(None, self.zones, mine, held, helpers=[fighter, friend]))

    def test_saved_battle_needs_one_current_or_independently_reachable_alternative(self):
        self.gate_save("alice")
        w = self.reopen_bag()
        fights = {"zone-a": w.players["alice"].living["fight"]}
        held = {"zone-a": {"lantern_lit", "harbor_bell_rung"}}
        rule = World(self.zones["zone-a"]).rules["crab_beaten"]
        rule["requires_any_flags"] = ["keepsake_received", "relic_found"]
        self.assertNotIn("made_up", caught_up(None, self.zones, held, held, fights=fights))
        self.assertIn("made_up", SharedWorld._bag_now(None, self.zones, held, held, fights=fights))
        rule["requires_any_flags"].append("lantern_lit")
        self.assertIn("made_up", caught_up(None, self.zones, held, held, fights=fights))

    def saved_battle_delivery(self, fighter, flag):
        self.gate_save(fighter)
        self.victory_needs(flag)
        w = self.reopen_bag()
        self.assertIn("貝殼燈", [item["name"] for item in w.bag_of(w.players["alice"])["items"]])
        if flag == "relic_found":
            self.gate_turn(w, "alice", "散步")
            result = w.act("bob", "我打開木箱。", script({**RELIC[0], "trade": []}, RELIC[1]))
            self.assertEqual(result.flags_set, ("relic_found",))
        self.gate_turn(w, fighter, "攻擊", "crab_beaten")
        self.gate_turn(w, fighter, "開門", "gate_open")
        self.gate_turn(w, "alice", "掃過石階", "steps_clear")
        w.close()
        after = self.reopen_bag()
        self.assertIn("steps_clear", after.flags_for("alice"))
        self.assertEqual(self.has(after.players["alice"]), (400, {"oil": 1}))

    def test_saved_battle_counts_a_prerequisite_already_held(self):
        self.saved_battle_delivery("alice", "lantern_lit")

    def test_saved_battle_can_wait_for_another_players_world_flag(self):
        self.saved_battle_delivery("zoe", "relic_found")

    def crab_delivery(self, *foes):
        from test_fights import CRABS, QUEST

        (self.pack / "zones/zone-a/quests/crab.md").write_text(QUEST, "utf-8")
        self.write("zones/zone-a/foes.json", **{**CRABS, "foes": foes})
        give = {"id": "deliver", "name": "送燈", "flag": "steps_clear", "gives": {"lamp": 1}}
        self.stock_up([{**PAID, "gets": {"lamp": 1}}, SELL, give])
        self.read()

    def test_an_unreachable_victory_does_not_supply_a_lamp_for_sale(self):
        from test_fights import CRAB

        self.refused_save()
        self.crab_delivery({**CRAB, "requires_flags": ["keepsake_received"]})
        self.assertEqual(audit(self.pack, strict=True).code, 0)
        solo = self.on("zone-a", deal("sell_lamp"), deal([]), shop(), lines=["我賣燈。"], accept=True)
        self.assertEqual(solo.world.foes_here(), [])
        w = self.reopen_bag()
        w.enter("alice", "zone-a")
        result = w.act("alice", "我賣燈。", script(deal("sell_lamp"), deal([]), shop()))
        self.assertEqual(result.status, "committed")
        w.close()
        for player in (self.on("zone-a").world, self.reopen_bag().players["alice"]):
            with self.subTest(player=type(player).__name__):
                self.assertEqual(self.has(player), (400, {"oil": 1}))

    def test_victory_needs_one_future_foe_not_necessarily_here_now(self):
        from test_fights import CRAB

        other = {**CRAB, "id": "other", "name": "小青蟹", "aliases": [], "phases": ["night"], "requires_flags": ["relic_found"]}
        flags = {"zone-a": {"lantern_lit"}}
        for foes, reward in (
            ([{**CRAB, "until_flags": ["lantern_lit"]}], False),
            ([{**CRAB, "requires_flags": ["steps_clear"]}], False),
            ([{**CRAB, "requires_flags": ["steps_clear"]}, other], True),
            ([{**CRAB, "until_flags": ["relic_found"]}], True),
        ):
            with self.subTest(reward=reward, sources=len(foes)):
                self.crab_delivery(*foes)
                for advance in (caught_up, SharedWorld._bag_now):
                    self.assertEqual(advance(None, self.zones, flags, flags).get("made_up"), {"lamp": 1} if reward else None)

    def test_invalid_living_in_another_zone_defers_a_delivery(self):
        from test_world_events import simple

        zone = self.pack / "zones/zone-b"
        (zone / "events").mkdir()
        self.write("zones/zone-b/events/tide.yaml", **simple("tide", 100))
        (zone / "quests/light.md").write_text(
            '---\nquest_id: "light"\ntitle: "掛燈"\ntype: "side_story"\nzone_id: "zone-b"\nduring: ["tide/s0"]\n'
            'flag_rules:\n  lamp_hung: {trigger: "玩家把燈掛好"}\n---\n\n把燈掛好。\n', "utf-8")
        give = {"id": "hang", "name": "掛燈", "flag": "lamp_hung", "gives": {"lamp": 1}}
        self.stock_up([{**PAID, "gets": {"lamp": 1}}, SELL], zone_b=[give])
        self.read()
        flags = {"zone-a": {"lantern_lit"}}
        bag = opening(self.zones["zone-a"])
        pending = caught_up(bag, self.zones, flags, flags, events={"zone-b": (0, {"event": {}})})
        self.assertIs(pending, bag)
        self.assertNotIn("zone-a/lit_wage", pending["once"])
        repaired = caught_up(pending, self.zones, flags, flags, events={"zone-b": (0, {})})
        self.assertIn("zone-a/lit_wage", repaired["once"])
        self.assertEqual(repaired["made_up"], {"lamp": 1})

    def test_delivery_needs_a_reachable_path_across_zones(self):
        give = {"id": "show", "name": "出示貝殼燈", "flag": "keepsake_shown", "gives": {"lamp": 1}}
        self.stock_up([{**PAID, "gets": {"lamp": 1}}, SELL], zone_b=[give])
        self.read()
        flags = {"zone-a": {"lantern_lit"}, "zone-b": {"tide_message_refused"}}
        rules = World(self.zones["zone-b"]).rules

        def check(expected):
            for advance in (caught_up, SharedWorld._bag_now):
                self.assertEqual(advance(None, self.zones, flags, flags).get("made_up"), expected)

        check(None)
        rules["keepsake_shown"]["requires_any_flags"] = rules["keepsake_shown"].pop("requires_flags") + ["tide_message_delivered"]
        check({"lamp": 1})  # still waiting for the other zone to find the relic
        rules["tide_message_delivered"]["requires_flags"] = ["keepsake_shown"]
        check(None)  # neither flag can start the cycle
        flags["zone-b"].add("tide_message_delivered")
        check({"lamp": 1})

    def test_delivery_to_an_npc_needs_possible_trade_and_appearance_flags(self):
        back = {**SELL, "requires_flags": ["relic_shown"]}
        del back["gets"]
        self.stock_up([{**PAID, "gets": {"lamp": 1}}, back])
        self.read()
        flags = {"zone-a": {"lantern_lit"}, "zone-b": {"tide_message_refused"}}
        world = World(self.zones["zone-a"])
        rule = world.rules["relic_shown"]
        npc = world.identity[SELL["npc"]]
        for gate in ("trade", "npc", "present"):
            with self.subTest(gate=gate):
                rule["requires_flags"] = ["keepsake_received" if gate == "trade" else "relic_found"]
                npc.requires_any_flags = ["keepsake_received"] if gate == "npc" else []
                if gate == "present":
                    rule["npc_present"] = [npc.id]
                    npc.requires_flags = ["keepsake_received"]
                self.assertIsNone(caught_up(None, self.zones, flags, flags).get("made_up"))
        flags["zone-b"].clear()
        self.assertEqual(caught_up(None, self.zones, flags, flags)["made_up"], {"lamp": 1})

    def test_what_is_done_is_not_made_up_for(self):
        got = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 3}}
        for takes, made in (({"flag": "keepsake_shown", "gives": {"pearl": 1}}, None), ({"flag": "tide_message_refused", "gives": {"pearl": 1}}, None),
                            ({"flag": "tide_message_delivered", "gives": {"pearl": 2}}, {"pearl": 2}), ({"flag": "tide_message_delivered", "gives": {"pearl": 9}}, {"pearl": 2}),
                            ({"trigger": "玩家把灰珠還給老船家", "npc": "npc-harbor-keeper", "gives": {"pearl": 1}}, {"pearl": 1}), ({"trigger": "玩家把灰珠磨成粉吃掉", "gives": {"pearl": 1}}, None), ({"trigger": "玩家賣掉灰珠", "gives": {"pearl": 1}, "gets": {"money": 1}}, None)):
            with self.subTest(takes):
                last = {"id": "takes", "name": "用掉灰珠", **takes}
                self.stock_up([got, OIL, *([last] if "npc" in last else [])], zone_b=[{"id": "shell_shown", "name": "給人看過了", "flag": "keepsake_shown", "gives": {"pearl": 1}}]
                              * ("keepsake_shown" != takes.get("flag")) + ([] if "npc" in last else [last]))
                self.read()
                flags = {"zone-a": {"keepsake_received"}, "zone-b": {"keepsake_shown"}}                         # (one of the three was handed over)
                bag = caught_up(None, self.zones, flags, flags)
                self.assertEqual((bag.get("made_up"), bag["items"].get("pearl", 0), bag["money"]), (made, sum((made or {}).values()), 400))
                self.assertIn("zone-a/shell_given", bag["once"])

    def test_a_trade_of_the_pack_is_counted_by_all_the_clocks_of_a_game_of_one(self):
        """Each zone of it has its own minute: going back and forth brings no new day."""
        self.everywhere(WASH)
        self.stock_up(zone_b=[EAT | {"id": "sip"}])
        wash = lambda: (deal("wash_up", ()), shop("水很涼。", ()))                                      # noqa: E731
        self.on("zone-a", *wash(), lines=["我洗臉。"], start=True)
        with SaveRoot.open(self.base / "save") as root:
            session, lock = self.game("zone-b", *wash())
            game = SaveGame(root)
            game.resume(session, lock)
            session.advance(3000)
            self.assertTrue(session.act("我洗臉。").trade)                                            # a later day by this clock: the first of it
            game.write(session, lock)
        self.assertEqual(self.index()["bag"]["daily"], {"*/wash_up": {"made": 1, "since": 3000}})
        for zone, can in (("zone-a", True), ("zone-b", False), ("zone-a", False)):
            session = self.on(zone, *(wash() if can else ()), lines=["我又洗臉。"] if can else [])
            self.assertEqual("wash_up" in possible(session.world, session.told_trades("我洗臉。")), False, zone)
        self.assertEqual(self.index()["bag"]["daily"]["*/wash_up"], {"made": 2, "since": 3000})

    def test_a_bag_that_is_none_is_refused(self):
        self.on("zone-a", start=True)
        plain = self.index()
        for bag in ({"money": -1, "items": {}, "once": []}, {"money": 1.5, "items": {}, "once": []}, {"money": True, "items": {}, "once": []},
                    {"money": 1, "items": {"oil": 0}, "once": []}, {"money": 1, "items": {}}, {"money": 1, "items": {}, "once": ["x"]}, None,
                    {"money": 0, "items": {}, "once": [], "made_up": {}}, {"money": 0, "items": {}, "once": [], "made_up": {"money": 5}}, {"money": 0, "items": {}, "once": [], "daily": {}},
                    {"money": 0, "items": {}, "once": [], "daily": {"a/b": {"made": 0, "since": 1}}}, {"money": 0, "items": {}, "once": [], "daily": {"a/b": {"made": 1}}},
                    {"money": 0, "items": {}, "once": [], "more": 1}, {"money": 0, "items": {"money": 500}, "once": []}, {"money": 0, "items": {"oil lamp": 1}, "once": []}):
            with self.subTest(bag):
                (self.base / "save/index.json").write_text(json.dumps({**plain, "bag": bag}), "utf-8")
                with self.assertRaisesRegex(SaveError, "bag"):
                    self.on("zone-a")

    def test_a_write_that_fails_leaves_the_save_as_it_was(self):
        self.on("zone-a", start=True)
        session, lock = self.game("zone-a", deal("buy_oil"), shop())
        with SaveRoot.open(self.base / "save") as root:
            game = SaveGame(root)
            game.resume(session, lock)
            session.act("我買燈油。")
            with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")), self.assertRaises(OSError):
                game.write(session, lock)
        self.assertEqual(self.has(self.on("zone-a").world), (400, {"oil": 1}))

    def test_a_turn_that_was_not_saved_is_no_turn_and_play_goes_on_from_before_it(self):
        """Whatever a write failed on: the lamp nobody was sold cannot be sold, and the next save holds what was played since, alone."""
        for saved_before in (True, False):
            for failing in ("index.json", "zones/"):
                with self.subTest(saved_before=saved_before, failing=failing):
                    self.setUp()
                    session, lock = self.game("zone-a", deal("buy_oil"), shop(), deal("buy_lamp"), shop("老船家把燈遞給你。"),
                                              deal("sell_lamp"), deal(()), shop("你兩手空空。"), deal("buy_oil"), shop("老船家又遞來一瓶油。"))
                    with SaveRoot.open(self.base / "save") as root:
                        game = SaveGame(root)
                        game.start(session)
                        session.act("我買燈油。")
                        if saved_before:
                            game.write(session, lock)
                        else:
                            self.fail_once(game, session, lock, failing)
                            self.assertEqual((session.turn, session.history, self.has(session.world)), (0, [], (400, {"oil": 1})))
                        held = session.turn, list(session.history), self.has(session.world), session.world.minute, session.world.snapshot(), session.elapsed_minutes
                        if session.act("我買貝殼燈。").trade is None:
                            self.fail("no lamp was sold")
                        failure = self.fail_once(game, session, lock, failing)
                        self.assertIn(NOT_KEPT, getattr(failure, "__notes__", ()))
                        self.assertEqual((session.turn, list(session.history), self.has(session.world), session.world.minute, session.world.snapshot(), session.elapsed_minutes), held)
                        self.assertIsNone(session.act("我把貝殼燈賣掉。").trade)
                        self.assertEqual(session.act("我再買一瓶燈油。").trade["got"], "燈油 1 瓶")
                        game.write(session, lock)
                        money, items = held[2]
                    self.assertEqual(self.has(self.on("zone-a").world), (money - 20, {"oil": items["oil"] + 1}))
                    self.assertEqual(self.index()["zones"]["zone-a"]["turn"], session.turn)

    def fail_once(self, game, session, lock, failing: str):
        real = SaveRoot.write_atomic

        def full(root, rel, data, *args, **kw):
            if rel.startswith(failing):
                raise OSError(28, "no space")
            return real(root, rel, data, *args, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", full), self.assertRaises(OSError) as raised:
            game.write(session, lock)
        return raised.exception

    def test_the_command_line_shows_no_sale_that_was_not_saved(self):
        session, lock = self.game("zone-a", deal("buy_lamp"), shop("老船家收了錢，把燈遞給你。"), deal("buy_oil"), shop("老船家遞來一瓶油。"))
        real, fail = SaveRoot.write_atomic, [True]

        def full(root, rel, data, *args, **kw):
            if rel == "index.json" and fail.pop() if fail else False:
                raise OSError(28, "no space")
            return real(root, rel, data, *args, **kw)
        out, err = io.StringIO(), io.StringIO()
        args = SimpleNamespace(dry_run=False, minutes_per_turn=5, accept_pack_change=False)
        with SaveRoot.open(self.base / "save") as root, mock.patch.object(SaveRoot, "write_atomic", full), redirect_stdout(out), redirect_stderr(err):
            game = SaveGame(root)
            game.start(session)
            self.assertEqual(runtime.play(args, session, session.world.zone, game=game, lock=lock, resumed=True, lines=["我買貝殼燈。", "/bag", "我買燈油。", "/bag"]), 0)
        shown = out.getvalue()
        self.assertNotIn("貝殼燈 1 盞", shown)
        self.assertNotIn("把燈遞給你", shown)
        self.assertIn("這一回合沒有存下來，不算", shown + err.getvalue())
        self.assertLess(shown.index("400 Shell"), shown.index("380 Shell"))
        self.assertIn("✅ 成交：交出 20 Shell，拿到 燈油 1 瓶", shown)
        self.assertEqual(self.has(self.on("zone-a").world), (380, {"oil": 2}))
        # a wait that is in no save did not happen either, and a disk that is full takes nothing from an answer that changes nothing
        with SaveRoot.open(self.base / "save") as root:
            session, lock = self.game("zone-a")
            game = SaveGame(root)
            game.resume(session, lock)
            before, out = session.world.minute, io.StringIO()
            with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")), redirect_stdout(out), redirect_stderr(io.StringIO()):
                runtime.play(args, session, session.world.zone, game=game, lock=lock, resumed=True, lines=["/wait 60", "/bag"])
            self.assertEqual((session.world.minute, out.getvalue().count(NOT_KEPT)), (before, 1))
            self.assertIn("380 Shell", out.getvalue())


class SharedBagTests(BagCase):
    def world(self, **changed) -> SharedWorld:
        self.stock_up(**changed)
        self.read()
        return self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")), memory=False)

    def test_owner_qualified_flag_tells_the_writer_the_same_reward(self):
        w = self.world(trades=[{"id": "earn", "name": "收下信物", "flag": "keepsake_received", "gets": {"pearl": 1}}])
        for player, flag in (("alice", "keepsake_received"), ("bob", "zone-a/keepsake_received")):
            with self.subTest(flag=flag):
                model = script(plan("收下信物", (), [flag]), shop("信物有點涼。", ()))
                turn = w.act(player, "我收下信物。", model)
                self.assertEqual(turn.flags_set, ("keepsake_received",))
                self.assertEqual(turn.trade["got"], "灰珠 1 個")
                writer = contents(model.calls[-1]["messages"])
                self.assertNotIn("這一回合沒有錢或東西換手", writer)
                self.assertEqual(section(writer, SEC_DEALT)["玩家拿到"], turn.trade["got"])
                self.assertEqual(section(writer, SEC_PLAN)["set_flags"], list(turn.flags_set))

    def test_vetoed_purchase_shows_only_the_committed_bag_and_stock(self):
        w = self.world(stock=1)
        offered = []

        def refuse(mark, player):
            offered.append(self.has(player))
            return "取消"

        def buy(check=None):
            return w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()), commit_check=check)

        cancelled = buy(refuse)
        self.assertEqual((cancelled.status, offered), ("discarded", [(100, {"oil": 1, "lamp": 1})]))
        before = cancelled.world_snapshot["living"]
        self.assertEqual(before["bag"], w.players["alice"].living["bag"])
        self.assertNotIn("stock", before)
        saved = buy()
        self.assertEqual(saved.status, "committed")
        after = saved.world_snapshot["living"]
        self.assertEqual(after["bag"]["money"], 100)
        self.assertTrue(after["stock"])
        self.assertEqual(after["bag"], self.on_disk(memory=False).players["alice"].living["bag"])

    def test_only_a_persisted_sale_is_announced(self):
        w = self.world()

        def buy():
            return w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()))

        with mock.patch.object(w.save, "write_world", side_effect=OSError(28, "no space")):
            failed = buy()
        self.assertEqual((failed.status, self.has(w.players["alice"])[0]), ("discarded", 400))
        self.assertNotIn("✅ 成交", failed.render())
        saved = buy()
        self.assertEqual((saved.status, self.has(w.players["alice"])[0], saved.render().count("✅ 成交")), ("committed", 100, 1))

    def test_each_has_their_own(self):
        w = self.world()
        model = script(deal("buy_lamp"), shop())
        self.assertEqual(w.act("alice", "我買貝殼燈。", model).trade["got"], "貝殼燈 1 盞")
        self.assertEqual((self.has(w.players["alice"]), self.has(w.players["bob"])), ((100, {"oil": 1, "lamp": 1}), (400, {"oil": 1})))
        asked = script(deal(()), shop())
        w.act("bob", "我拿走阿石的貝殼燈。", asked)
        self.assertEqual(section(contents(asked.calls[0]["messages"]), SEC_BAG), {"錢": "400 Shell", "東西": ["燈油 1 瓶"], "沒有": ["貝殼燈"]})
        again = self.on_disk(memory=False)
        self.assertEqual({pid: self.has(p) for pid, p in again.players.items()}, {pid: self.has(p) for pid, p in w.players.items()})
        self.assertEqual(w.bag_of(w.players["alice"]), {"money": 100, "currency": "Shell", "items": [
            {"name": "貝殼燈", "count": 1, "unit": "盞", "about": "燈罩缺了一角"}, {"name": "燈油", "count": 1, "unit": "瓶", "about": ""}]})

    def race(self, again) -> tuple:
        """Two who both have a plan that buys the last lamp before either commits."""
        self.stock_up(stock=1)
        self.read()
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, memory=False, zone_turns=2)
        self.addCleanup(w.close)
        both, done = threading.Barrier(2), {}

        class Model:
            def __init__(self, inner):
                self.inner = inner

            def capabilities(self):
                return self.inner.capabilities()

            def chat_json(self, *args, **kw):
                if len(self.inner.calls) == 1:
                    both.wait(20)
                return self.inner.chat_json(*args, **kw)
        models = {}
        for pid, name in (("alice", "阿石"), ("bob", "小滿")):
            w.add_player(pid, name, "zone-a")
            models[pid] = script(deal("buy_lamp"), shop(), deal(()), shop("架上已經空了。"))
        threads = [threading.Thread(target=lambda pid=pid: done.update({pid: w.act(pid, "我買最後一盞貝殼燈。", Model(models[pid]), again=again)})) for pid in models]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        return w, done, models

    def test_of_two_who_want_the_last_one_one_gets_it(self):
        for again in (None, lambda: True):
            with self.subTest(again=again is not None):
                self.setUp()
                w, done, models = self.race(again)
                won = [pid for pid, result in done.items() if result.trade]
                self.assertEqual(len(won), 1)
                lost = "bob" if won == ["alice"] else "alice"
                self.assertEqual(self.has(w.players[won[0]]), (100, {"oil": 1, "lamp": 1}))
                self.assertEqual(self.has(w.players[lost]), (400, {"oil": 1}))
                self.assertEqual(done[lost].status, "discarded" if again is None else "committed")
                if again is not None:
                    board = section(contents(models[lost].calls[2]["messages"]), SEC_TRADES)
                    self.assertEqual(board[0]["現在"], "不行：已經沒有貨了")
                    self.assertEqual(section(contents(models[lost].calls[2]["messages"]), SEC_MEANWHILE), {"已經有人先做到": ["買貝殼燈"]})
                self.assertEqual(self.ledger("world.json")["living"]["zone-a"]["stock"], {"buy_lamp": {"sold": 1, "since": 0}})
                self.assertEqual(self.on_disk(memory=False).layer.living, w.layer.living)

    def test_a_trade_that_is_over_by_the_commit_is_not_made(self):
        self.stock_up(until_flags=["harbor_bell_rung"])
        self.read()
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, memory=False, zone_turns=2)
        self.addCleanup(w.close)
        for pid, name in (("alice", "阿石"), ("bob", "小滿")):
            w.add_player(pid, name, "zone-a")
        ring = script({**plan("敲鐘", (), ["harbor_bell_rung"]), "trade": []}, shop("鐘響了。", ()))
        model = script(deal("buy_lamp"), shop())

        class Model:
            capabilities = model.capabilities

            def chat_json(_, *args, **kw):
                if model.calls:                                 # (the plan is made, and the bell rings before the turn is written)
                    self.assertEqual(w.act("bob", "我敲鐘。", ring).status, "committed")
                return model.chat_json(*args, **kw)
        result = w.act("alice", "我買貝殼燈。", Model())
        self.assertEqual((result.status, self.has(w.players["alice"])), ("discarded", (400, {"oil": 1})))

    def test_there_is_more_after_a_while(self):
        w, told = self.world(stock={"count": 1, "every_min": 600}, gets={"rope": 1}), []
        for minutes, got in ((0, True), (0, False), (599, False), (1, True), (1200, True)):
            w.advance_clock(minutes)
            wanted = deal("buy_lamp") if got else deal(())
            w.players["alice"].living["bag"]["money"] = 300
            model = script(wanted, shop(SCENES[len(told) % len(SCENES)]))
            told.append(minutes)
            self.assertEqual(bool(w.act("alice", "我要買。", model).trade), got, w.layer.minute)
            self.assertEqual("buy_lamp" in model.calls[0]["schema"]["properties"]["trade"]["items"]["enum"], got)

    def test_a_reward_is_given_once_though_its_flag_was_gone_for_a_while(self):
        """The pack loses the quest, the flag is dropped from the save, and the pack has both again: the flag is set again, and pays nothing."""
        files = {rel: (self.pack / rel).read_text("utf-8") for rel in ("zones/zone-a/trades.yaml", "zones/zone-a/quests/quest-lighthouse.md")}
        lit = {**plan("點亮燈籠", (), ["lantern_lit"]), "trade": []}
        self.stock_up([{**PAID, "gives": {"oil": 3}}, OIL], carries={"money": 400, "oil": 3})             # (and nothing is left to give again)
        files["zones/zone-a/trades.yaml"] = (self.pack / "zones/zone-a/trades.yaml").read_text("utf-8")
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),), memory=False)
        self.assertTrue(w.act("alice", "我點亮燈籠。", script(lit, shop("燈亮了。", ()))).trade)
        self.assertEqual(self.has(w.players["alice"]), (450, {}))
        w.close()
        quest = files["zones/zone-a/quests/quest-lighthouse.md"].replace("lantern_lit", "lantern_out")
        for quest_text, trades in ((quest, [OIL]), (files["zones/zone-a/quests/quest-lighthouse.md"], None)):
            (self.pack / "zones/zone-a/quests/quest-lighthouse.md").write_text(quest_text, "utf-8")
            self.write("zones/zone-a/trades.yaml", "the-seed/trades/v1", trades=trades) if trades else (self.pack / "zones/zone-a/trades.yaml").write_text(files["zones/zone-a/trades.yaml"], "utf-8")
            self.read()
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
            if trades:
                w.act("alice", "我走走。", script({**plan("走走"), "trade": []}, shop("海風很大。", ())))
                w.close()
        self.addCleanup(w.close)
        model = script(lit, shop("燈又亮了。", ()))
        again = w.act("alice", "我再點亮燈籠。", model)
        self.assertEqual((again.flags_set, again.trade, self.has(w.players["alice"])), (("lantern_lit",), None, (450, {})))
        self.assertNotIn("成立的同時", contents(model.calls[0]["messages"]))

    def test_another_time_of_restocking_brings_nothing_sooner(self):
        w = self.world(stock={"count": 1, "every_min": 600}, gets={"rope": 1})
        w.advance_clock(700)
        self.assertTrue(w.act("alice", "我要買。", script(deal("buy_lamp"), shop())).trade)
        w.close()
        for every, wait, there in ((720, 10, False), (60, 5, False), (720, 4, False), (720, 1, True)):              # at 710, 715, 719 and 720
            self.stock_up(stock={"count": 1, "every_min": every}, gets={"rope": 1})
            self.read()
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
            w.advance_clock(wait)
            model = script(deal(()), shop(SCENES[(10, 5, 4, 1).index(wait)]))
            w.act("bob", "我要買。", model)
            self.assertEqual("buy_lamp" in model.calls[0]["schema"]["properties"]["trade"]["items"]["enum"], there, (every, w.layer.minute))
            w.close()

    def test_players_from_before_the_count_each_get_what_their_own_quests_still_ask_for(self):
        got = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 1}}
        plate = {"id": "plate_found", "name": "銅盤", "flag": "relic_found", "gets": {"rope": 1}}                      # (a flag of the world: who set it nobody wrote)
        self.stock_up([got, plate, OIL], zone_b=[{"id": "shell_shown", "name": "把信物給人看", "flag": "keepsake_shown", "gives": {"pearl": 1}},
                                                 {"id": "plate_used", "name": "對上刻痕", "flag": "tide_message_delivered", "gives": {"rope": 1}}])
        full = {rel: (self.pack / rel).read_text("utf-8") for rel in ("items.yaml", "zones/zone-a/trades.yaml", "zones/zone-b/trades.yaml", "world-pack.yaml")}
        for rel in full:
            (self.pack / rel).unlink()
        self.manifest.write_text(self.plain, "utf-8")
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")), memory=False)
        w.act("alice", "我收下信物。", script(plan("收下信物", (), ["keepsake_received"]), shop("信物有點涼。", ())))
        w.act("alice", "我找到銅盤。", script(plan("找到銅盤", (), ["relic_found"]), shop("盤面刻著潮時。", ())))
        w.close()
        for rel, text in full.items():
            (self.pack / rel).write_text(text, "utf-8")
        self.read()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual([[item["name"] for item in w.bag_of(w.players[pid])["items"]] for pid in ("alice", "bob")], [["燈油", "灰珠"], ["燈油"]])      # shown before it is written
        look = lambda n: script({**plan("走走"), "trade": []}, shop(SCENES[n], ()))                                   # noqa: E731
        told: list = []
        void = w.act("alice", "我走走。", look(0), commit_check=lambda mark, written: told.append(written.made_up) or "取消")
        self.assertEqual((void.status, void.made_up, told), ("discarded", "", ["灰珠 1 個"]))
        self.assertEqual([w.act("alice", "我走走。", look(1)).made_up, w.act("alice", "我再走走。", look(2)).made_up, w.act("bob", "我走走。", look(3)).made_up], ["灰珠 1 個", "", ""])
        self.assertEqual(w.players["alice"].living["bag"], {"money": 400, "items": {"oil": 1, "pearl": 1}, "once": ["zone-a/shell_given"]})
        again = self.on_disk(memory=False)
        self.assertEqual(again.players["alice"].living["bag"], w.players["alice"].living["bag"])

    def reopened(self, w: SharedWorld, trades, zone_b) -> SharedWorld:
        """The world over the same pack with other trades."""
        w.close()
        self.stock_up(trades, zone_b=zone_b)
        self.read()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        return w

    def test_deferred_multiplayer_reward_is_not_consumed_by_a_turn(self):
        given = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 2}}
        shown = {"id": "shell_shown", "name": "把信物給人看", "flag": "keepsake_shown", "gives": {"pearl": 2}}
        w = self.world(trades=[OIL])
        w.act("alice", "我收下信物。", script({**plan("收下信物", (), ["keepsake_received"]), "trade": []}, shop("信物有點涼。", ())))
        w = self.reopened(w, [given, OIL], [shown])
        with mock.patch("theseed.world.bag._SEARCH_STEPS", 0):
            turn = w.act("alice", "我走走。", script({**plan("走走"), "trade": []}, shop(SCENES[0], ())))
            self.assertEqual((turn.status, turn.made_up), ("committed", ""))
            self.assertEqual(w.players["alice"].living["bag"]["once"], [])
        w = self.reopened(w, [given, OIL], [shown])
        turn = w.act("alice", "我看看海。", script({**plan("看看海"), "trade": []}, shop(SCENES[1], ())))
        self.assertEqual(turn.made_up, "灰珠 2 個")
        w = self.reopened(w, [given, OIL], [shown])
        self.assertEqual(w.players["alice"].living["bag"]["once"], ["zone-a/shell_given"])
        self.assertEqual(self.has(w.players["alice"]), (400, {"oil": 1, "pearl": 2}))

    def test_a_trade_written_for_a_quest_later_is_made_up_for_too_and_each_once(self):
        """The count was there already; then the author has the quest give, and ask for, a thing."""
        given = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 2, "money": 70}}
        shown = {"id": "shell_shown", "name": "把信物給人看", "flag": "keepsake_shown", "gives": {"pearl": 2}}
        buy = {**OIL, "id": "buy_pearl", "name": "買灰珠", "trigger": "玩家買灰珠", "gives": {"money": 10}, "gets": {"pearl": 1}}
        self.stock_up([OIL, buy])
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a"), ("carol", "阿湘", "zone-a")), memory=False)
        for pid in ("alice", "carol"):
            w.act(pid, "我收下信物。", script({**plan("收下信物", (), ["keepsake_received"]), "trade": []}, shop("信物有點涼。", ())))
        w.act("carol", "我買灰珠。", script(deal("buy_pearl"), shop("他遞來一顆灰珠。")))
        w = self.reopened(w, [given, OIL, buy], [shown])
        scenes = iter(f"{'風潮石霧燈塔帆雲浪礁'[n] * 7}，{SCENES[n % len(SCENES)]}" for n in range(10))
        look = lambda: script({**plan("走走"), "trade": []}, shop(next(scenes), ()))                                   # noqa: E731
        self.assertEqual({item["name"]: item["count"] for item in w.bag_of(w.players["alice"])["items"]}, {"燈油": 1, "灰珠": 2})
        # who has one already is given the one that is wanting; who is in no quest nothing; the money of it nobody
        self.assertEqual([w.act(pid, "我走走。", look()).made_up for pid in ("alice", "carol", "bob", "alice")], ["灰珠 2 個", "灰珠 1 個", "", ""])
        self.assertEqual([self.has(w.players[pid]) for pid in ("alice", "carol")], [(400, {"oil": 1, "pearl": 2}), (390, {"oil": 1, "pearl": 2})])
        self.assertEqual(w.players["alice"].living["bag"]["once"], ["zone-a/shell_given"])
        # the same trade is made up for a single time, whatever becomes of what it brought; another one is another
        w.close()
        path = self.save_dir / "players/alice.json"
        lost = json.loads(path.read_text("utf-8"))
        del lost["living"]["bag"]["items"]["pearl"]
        path.write_text(json.dumps(lost), "utf-8")
        w = self.reopened(w, [{**given, "gets": {"pearl": 3}}, OIL, buy], [shown])
        self.assertEqual(w.act("alice", "我走走。", look()).made_up, "")
        w = self.reopened(w, [{**given, "id": "shell_anew"}, OIL, buy], [shown])
        self.assertEqual([w.act("alice", "我走走。", look()).made_up, w.act("carol", "我走走。", look()).made_up], ["灰珠 2 個", ""])
        # a trade for what is long done takes nothing and is done with
        w = self.reopened(w, [{**given, "id": "shell_anew"}, {"id": "shell_paid", "name": "付信物錢", "flag": "keepsake_received", "gives": {"money": 5}}, OIL][1:], [shown])
        w.act("alice", "我走走。", look())
        self.assertEqual((self.has(w.players["alice"]), w.players["alice"].living["bag"]["once"]),
                         ((400, {"oil": 1, "pearl": 2}), ["zone-a/shell_given", "zone-a/shell_anew", "zone-a/shell_paid"]))

    def test_no_replacement_after_the_recipient_leaves(self):
        card = self.pack / "zones/zone-a/npcs/npc-harbor-keeper.md"
        card.write_text(card.read_text("utf-8").replace("is_ai_npc: true", 'is_ai_npc: true\nappears_when:\n  requires_flags: ["relic_found"]\n  until_flags: ["harbor_bell_rung"]'), "utf-8")
        back = {**SELL, "gives": {"pearl": 1}}
        del back["gets"]
        self.stock_up([{**PAID, "gets": {"pearl": 1}}, back])
        self.read()
        mine = {"zone-a": {"lantern_lit"}}
        for gone in (False, True):
            held = {"zone-a": mine["zone-a"] | ({"relic_found", "harbor_bell_rung"} if gone else set())}
            bag = SharedWorld._bag_now(None, self.zones, mine, held)
            self.assertEqual(bag.get("made_up"), None if gone else {"pearl": 1})

    def test_a_closed_return_does_not_need_a_replacement(self):
        gift = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 1}}
        back = {**SELL, "gives": {"pearl": 1}, "until_flags": ["lantern_lit"]}
        del back["gets"]
        self.stock_up([gift, back])
        self.read()
        for closed in (False, True):
            flags = {"zone-a": frozenset(["keepsake_received"] + (["lantern_lit"] if closed else []))}
            bag = caught_up({"money": 5, "items": {}, "once": []}, self.zones, flags, flags)
            self.assertEqual(bag["items"], {} if closed else {"pearl": 1})

    def test_what_a_player_was_not_told_of_yet_is_added_to(self):
        """Made up for, and before their next turn the author writes one more: they are told of both, at once."""
        first = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 1}}
        more = {"id": "oil_given", "name": "老船家的燈油", "flag": "lantern_lit", "gets": {"pearl": 1, "oil": 1}}
        shown = {"id": "shell_shown", "name": "把信物給人看", "flag": "keepsake_shown", "gives": {"pearl": 2, "oil": 2}}
        flags, bag = {"zone-a": frozenset({"keepsake_received", "lantern_lit"})}, {"money": 5, "items": {"oil": 1}, "once": []}
        for trades, told in (([first], {"pearl": 1}), ([first, more], {"pearl": 2, "oil": 1})):
            self.stock_up([*trades, OIL], zone_b=[shown])
            self.read()
            bag = caught_up(bag, self.zones, flags, flags)
            self.assertEqual(bag["made_up"], told)
        self.assertEqual(bag["items"], {"oil": 2, "pearl": 2})

    def test_another_number_a_day_holds_from_the_moment_it_is_written(self):
        """The pack changes nothing but `daily`: what was made today counts, by whatever number there is now."""
        self.stock_up([{**OIL, "gives": {"money": 1}, "daily": 2}], items={**ITEMS, "oil": {**ITEMS["oil"], "most": 99}})
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),), memory=False)

        def buys(n: int) -> int:
            """How many the player gets of up to `n`."""
            for made in range(n):
                zone = self.zone_of(w)
                if "buy_oil" not in possible(zone, zone.trades.values()):
                    return made
                self.assertTrue(w.act("alice", "我買燈油。", script(deal("buy_oil"), shop(next(scenes)))).trade)
            return n
        scenes = (f"{SCENES[n % len(SCENES)]}{'一二三四五六七八九十'[n % 10] * 6}。" for n in range(99))
        self.assertEqual(buys(9), 2)
        for daily, more in ((1, 0), (3, 1), (None, 2), (3, 0), (4, 1), (2, 0)):                  # 2 made; then 3; as many as they like; 3 by the count; 4; 4
            w.close()
            self.stock_up([{**OIL, "gives": {"money": 1}, **({} if daily is None else {"daily": daily})}], items={**ITEMS, "oil": {**ITEMS["oil"], "most": 99}})
            self.read()
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
            self.addCleanup(w.close)
            self.assertEqual(buys(2), more, daily)
        w.advance_clock(1440)
        self.assertEqual(buys(9), 2)

    def zone_of(self, w: SharedWorld) -> World:
        """The zone of a player as their next turn begins."""
        world = World(self.zones["zone-a"], start_minute=w.layer.minute)
        world.hold_living(w._living_of(w.players["alice"], w.layer, "zone-a"))
        return world

    def test_an_import_from_before_the_count_makes_up_too_and_one_with_a_count_keeps_its_day(self):
        got = {"id": "shell_given", "name": "老船家的信物", "flag": "keepsake_received", "gets": {"pearl": 1}}
        self.stock_up([got, {**OIL, "daily": 1}], zone_b=[{"id": "shell_shown", "name": "把信物給人看", "flag": "keepsake_shown", "gives": {"pearl": 1}}])
        self.read()
        for counted in (False, True):
            with self.subTest(counted=counted):
                single = self.base / f"single-{counted}"
                single.mkdir()
                session = Session(World(self.zones["zone-a"], start_minute=700), script(deal("buy_oil"), shop()) if counted else script({**plan("收下信物", (), ["keepsake_received"]), "trade": []}, shop("信物有點涼。", ())))
                with SaveRoot.open(single) as root:
                    game = SaveGame(root)
                    game.start(session)
                    session.act("我買燈油。" if counted else "我收下信物。")
                    game.write(session, self.lock)
                if not counted:                                        # (as a save of before has it)
                    index = json.loads((single / "index.json").read_text("utf-8"))
                    del index["bag"]
                    (single / "index.json").write_text(json.dumps(index), "utf-8")
                w = SharedWorld.import_save(self.zones, single, self.base / f"world-{counted}", player_id="alice", name="阿石", memory=False, pack_lock=self.lock)
                self.addCleanup(w.close)
                bag = w.players["alice"].living["bag"]
                if counted:
                    self.assertEqual(bag["daily"], {"zone-a/buy_oil": {"made": 1, "since": w.layer.minute}})
                    model = script(deal(()), shop("明天再來。"))
                    w.act("alice", "我買燈油。", model)
                    self.assertNotIn("buy_oil", model.calls[0]["schema"]["properties"]["trade"]["items"].get("enum", []))
                else:
                    self.assertEqual((bag["items"], bag["made_up"]), ({"oil": 1, "pearl": 1}, {"pearl": 1}))

    def test_so_often_a_day_is_each_player_s_own_and_the_shelf_is_everybody_s(self):
        self.everywhere({**WASH, "stock": 3})
        w = self.world()

        def wash(pid: str, n: int) -> bool:
            """Whether it was theirs to make; who may not is refused, and told no more of it."""
            model = script(deal("wash_up", ()), shop(SCENES[n % len(SCENES)], ()))
            chat = model.chat_json
            model.chat_json = lambda messages, schema, name, temperature=None: chat(messages, schema, name, temperature) if model.calls or "wash_up" in str(
                schema["properties"]["trade"]) else (model.entries.pop(0), model.calls.append({"name": name, "messages": messages, "schema": schema}), {**deal(()), "on_stage": []})[2]
            return bool(w.act(pid, "我洗臉。", model).trade)
        got = [wash(pid, n) for n, pid in enumerate(("alice", "alice", "alice", "bob", "bob"))]
        self.assertEqual(got, [True, True, False, True, False])                                       # two each, and three in all
        w.advance_clock(1440)
        w.enter("alice", "zone-b")
        self.assertEqual([wash("alice", n) for n in (5, 6, 7)], [True, True, False])            # (another zone has a shelf of its own)
        self.assertEqual(w.players["alice"].living["bag"]["daily"], {"*/wash_up": {"made": 2, "since": 1440}})

    def test_what_came_again_and_now_does_not_is_not_there_anew(self):
        w = self.world(stock={"count": 1, "every_min": 600}, gets={"rope": 1})
        w.advance_clock(700)
        self.assertTrue(w.act("alice", "我要買。", script(deal("buy_lamp"), shop())).trade)
        w.close()
        self.stock_up(stock=1, gets={"rope": 1})
        self.read()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        model = script(deal(()), shop("架上空了。"))
        w.act("bob", "我要買。", model)
        self.assertNotIn("buy_lamp", model.calls[0]["schema"]["properties"]["trade"]["items"]["enum"])

    def test_a_turn_that_is_not_let_commit_and_is_sent_again_counts_once(self):
        w = self.world(stock=1)
        before = self.ledger("players/alice.json"), self.ledger("world.json")
        for _ in range(2):
            result = w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()), commit_check=lambda mark: "取消")
            self.assertEqual((result.status, result.trade), ("discarded", None))
        self.assertEqual((self.ledger("players/alice.json"), self.ledger("world.json")), before)
        told = []

        def check(mark, player, written):
            told.append((player.living["bag"], written.trade))
        w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()), commit_check=check)
        self.assertEqual(told, [(w.players["alice"].living["bag"], {"gave": "300 Shell", "got": "貝殼燈 1 盞"})])
        self.assertEqual(self.has(w.players["alice"]), (100, {"oil": 1, "lamp": 1}))

    def test_a_stop_at_any_write_leaves_the_bag_and_the_shelf_of_one_moment(self):
        """The process ends before or after each write of the save; what the next open finds is either the turn or none of it."""
        seen = set()
        for n in range(8):
            for after in (False, True):
                self.setUp()
                w = self.world(stock=1)
                real, count = SaveRoot.write_atomic, [0]

                def write(root, rel, data, *args, **kw):
                    count[0] += 1
                    if count[0] == n + 1:
                        if after:
                            real(root, rel, data, *args, **kw)
                        raise KeyboardInterrupt
                    return real(root, rel, data, *args, **kw)
                with mock.patch.object(SaveRoot, "write_atomic", write):
                    try:
                        w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()))
                    except KeyboardInterrupt:
                        pass
                    stopped = count[0] == n + 1
                if not stopped:
                    self.assertGreaterEqual(n, 2)
                    self.assertEqual(seen, {0, 1})
                    return
                found = self.on_disk(memory=False)
                sold = found.layer.living.get("zone-a", {}).get("stock", {}).get("buy_lamp", {}).get("sold", 0)
                money, items = self.has(found.players["alice"])
                self.assertEqual((money, items.get("lamp", 0), found.players["alice"].turns), (400 - 300 * sold, sold, sold), (n, after))
                seen.add(sold)
        self.fail("the writes never ended")

    def test_a_player_from_before_anybody_counted(self):
        w = self.world()
        w.close()
        for name in ("alice", "bob"):
            path = self.save_dir / f"players/{name}.json"
            data = json.loads(path.read_text("utf-8"))
            del data["living"]
            path.write_text(json.dumps(data), "utf-8")
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual(w.bag_of(w.players["alice"])["money"], 400)                        # shown before it is written
        w.act("alice", "我買燈油。", script(deal("buy_oil"), shop()))
        self.assertEqual(self.ledger("players/alice.json")["living"]["bag"], {"money": 380, "items": {"oil": 2}, "once": []})

    def test_what_the_pack_has_no_more_is_kept_and_comes_back(self):
        w = self.world(stock=2)
        w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()))
        w.close()
        full = {rel: (self.pack / rel).read_text("utf-8") for rel in ("items.yaml", "zones/zone-a/trades.yaml", "world-pack.yaml")}
        for less in ("no lamp", "no count"):
            if less == "no lamp":
                self.stock_up([OIL], {key: item for key, item in ITEMS.items() if key != "lamp"})
            else:
                for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
                    (self.pack / rel).unlink()
                self.manifest.write_text(self.plain, "utf-8")
            self.read()
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
            model = script({**plan("走走"), **({"trade": []} if less == "no lamp" else {})}, shop(f"海風很大，{less}。", ()))
            self.assertEqual(w.act("alice", "我拿出貝殼燈。", model).status, "committed")
            self.assertNotIn("貝殼燈", model.calls[1]["messages"][-1]["content"].split("【玩家行動】")[0])
            shown = w.bag_of(w.players["alice"])
            self.assertEqual(shown and [i["name"] for i in shown["items"]], ["燈油"] if less == "no lamp" else None)
            w.close()
        for rel, text in full.items():
            (self.pack / rel).write_text(text, "utf-8")
        self.read()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual(self.has(w.players["alice"]), (100, {"oil": 1, "lamp": 1}))
        self.assertEqual(w.layer.living["zone-a"]["stock"]["buy_lamp"]["sold"], 1)

    def test_a_world_flag_pays_the_one_who_set_it(self):
        self.stock_up([{**PAID, "flag": "harbor_bell_rung"}])
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")), memory=False)
        rung = w.act("alice", "我敲鐘。", script(plan("敲鐘", (), ["harbor_bell_rung"]), shop("鐘響了。", ())))
        self.assertEqual((rung.flags_set, rung.trade["got"]), (("harbor_bell_rung",), "50 Shell"))
        self.assertEqual((self.has(w.players["alice"])[0], self.has(w.players["bob"])[0]), (450, 400))

    def test_an_import_takes_the_bag_along(self):
        self.read()
        (self.base / "single").mkdir()
        session = Session(World(self.zones["zone-a"]), script(deal("buy_lamp"), shop()))
        with SaveRoot.open(self.base / "single") as root:
            game = SaveGame(root)
            game.start(session)
            session.act("我買貝殼燈。")
            game.write(session, self.lock)
        w = SharedWorld.import_save(self.zones, self.base / "single", self.save_dir, player_id="alice", name="阿石", memory=False, pack_lock=self.lock)
        self.addCleanup(w.close)
        self.assertEqual(self.has(w.players["alice"]), (100, {"oil": 1, "lamp": 1}))
        self.assertEqual(self.has(self.on_disk(memory=False).players["alice"]), (100, {"oil": 1, "lamp": 1}))

    def test_a_daily_uses_the_whole_zone_id_not_its_prefix(self):
        from theseed.world.bag import daily_taken_over, left_today, settle

        self.stock_up([OIL], zone_b=[{**WASH, "daily": 1}])
        for path in (self.pack / "zones/zone-b").rglob("*"):
            if path.is_file():
                path.write_text(path.read_text("utf-8").replace('zone_id: "zone-b"', 'zone_id: "zone-a/tide"'), "utf-8")
        self.read()
        a = World(self.zones["zone-a"], start_minute=1500)
        b = World(self.zones["zone-a/tide"], start_minute=5)
        paid = settle(b, "wash_up", [], set())[0].bag
        b._bag = daily_taken_over(paid, b.minute, {"zone-a": a, "zone-a/tide": b})
        self.assertEqual(left_today(b, b.trades["wash_up"]), 0)

    def test_only_a_provider_clock_counts_for_a_pack_daily_on_import(self):
        from theseed.world.bag import daily_taken_over, left_today, settle

        for shadow in (False, True):
            self.stock_up([OIL], zone_b=[WASH] if shadow else [EAT])
            self.everywhere({**WASH, "daily": 1, **({} if shadow else {"zones": ["zone-a"]})})
            self.read()
            for a, b in ((5, 1500), (1500, 5)):
                with self.subTest(shadow=shadow, a=a, b=b):
                    origin = World(self.zones["zone-a"], start_minute=0)
                    paid, why = settle(origin, "wash_up", [], set())
                    self.assertIsNone(why)
                    origin.advance(a)
                    other = World(self.zones["zone-b"], start_minute=b)
                    target = World(origin.zone, start_minute=a)
                    target._bag = daily_taken_over(paid.bag, a, {"zone-a": origin, "zone-b": other})
                    self.assertEqual(left_today(target, target.trades["wash_up"]), int(a >= 1440))
                    self.assertEqual(settle(target, "wash_up", [], set())[0] is not None, a >= 1440)

    def test_fall_and_sleep_across_clocks(self):
        from itertools import product
        from theseed.world.bag import daily_taken_over, inns, left_today, night

        inn = {"id": "inn", "name": "住一晚", "trigger": "玩家付錢住一晚", "gives": {"money": 20}, "daily": 2, "rests": True}
        self.stock_up([inn], zone_b=[inn])
        self.read()
        places = inns(self.zones)
        for start, other, fell, again, legacy in product((5, 2000), (False, True), (False, True), (None, "zone-a", "zone-b"), (False, True)):
            with self.subTest(start=start, other=other, fell=fell, again=again, legacy=legacy):
                a = World(self.zones["zone-a"], start_minute=2005 - start)
                b = World(self.zones["zone-b"], start_minute=start)
                worlds = {"zone-a": a, "zone-b": b}
                self.assertEqual(b.commit_flags([], set(), "inn"), ([], []))
                b.advance(5)
                here = a if other else b
                paid = b.bag
                if legacy:
                    paid = {**paid, "once": ["*/slept:zone-b/inn"]}
                here._bag = paid
                here.fell = fell
                here.commit_flags([], set())
                here.fell = False
                self.assertEqual(here.bag["daily"], paid["daily"])
                last = here
                if again:
                    last = worlds[again]
                    last._bag = here.bag
                    self.assertEqual(last.commit_flags([], set(), "inn"), ([], []))
                for target in (a.minute, b.minute):
                    after = daily_taken_over(last.bag, target, worlds)
                    ref = (again or "zone-b") + "/inn"
                    left = 1440 if again else 0 if fell else 1435
                    self.assertEqual(night(places, after, target)[:2], (ref, left))
                    dest = World(b.zone, start_minute=target)
                    dest._bag = after
                    self.assertEqual(left_today(dest, dest.trades["inn"]), 1 - int(again == "zone-b"))

    def test_last_inn_is_not_the_one_with_the_fastest_clock(self):
        from theseed.world.bag import daily_taken_over, inns, night, settle

        inn = {"id": "inn", "name": "住一晚", "trigger": "玩家付錢住一晚", "gives": {"money": 20}, "daily": 1, "rests": True}
        self.stock_up([inn], zone_b=[inn])
        self.read()
        places = inns(self.zones)
        for marked, elapsed in ((True, 1440), (True, 60), (False, 1)):
            with self.subTest(marked=marked, elapsed=elapsed):
                a = World(self.zones["zone-a"], start_minute=2000)
                b = World(self.zones["zone-b"], start_minute=0)
                b._bag = settle(a, "inn", [], set())[0].bag
                a.advance(5)
                paid = settle(b, "inn", [], set())[0].bag
                b.advance(elapsed)
                if not marked:
                    paid = {**paid, "once": []}
                for target in (a.minute, b.minute):
                    bag = daily_taken_over(paid, target, {"zone-a": a, "zone-b": b})
                    self.assertEqual(night(places, bag, target)[:2], ("zone-b/inn", 1440 - elapsed))

    def test_an_import_from_a_zone_ahead_of_the_shared_clock(self):
        from theseed.world.bag import daily_taken_over, inns, left_today, night, settle, worn_off

        self.stock_up([{"id": "inn", "name": "住一晚", "trigger": "玩家付錢住一晚", "gives": {"money": 20}, "daily": 1, "rests": True},
                       {**OIL, "daily": 1}])
        self.read()
        places = inns(self.zones)
        origin = World(self.zones["zone-a"], start_minute=1500)
        target = World(self.zones["zone-a"], start_minute=10)
        for since, fell in ((1490, False), (1400, False), (1400, True), (20, False)):
            with self.subTest(since=since, fell=fell):
                daily = {ref: {"made": 1, "since": since} for ref in ("zone-a/inn", "zone-a/buy_oil")}
                origin._bag = {**opening(origin.zone), "daily": daily}
                if fell:
                    origin._bag = worn_off(places, origin.bag, origin.minute)
                target._bag = daily_taken_over(origin.bag, target.minute, {"zone-a": origin})
                for trade in ("inn", "buy_oil"):
                    self.assertEqual(left_today(target, target.trades[trade]), left_today(origin, origin.trades[trade]))
                for step in (0, 20):
                    self.assertEqual(night(places, target.bag, target.minute + step)[1], night(places, origin.bag, origin.minute + step)[1])
                if since < 1440:
                    paid, reason = settle(target, "inn", [], set())
                    self.assertIsNone(reason)
                    self.assertEqual(night(places, paid.bag, target.minute)[1], 1440)

    def test_import_keeps_the_age_of_a_night_separate_from_the_daily_limit(self):
        from theseed.world.bag import left_today, night, worn_off

        self.stock_up([{"id": "inn", "name": "住一晚", "npc": "npc-harbor-keeper", "trigger": "玩家付錢住一晚", "gives": {"money": 20}, "daily": 1, "rests": True}])
        self.read()
        for later, fell in ((20, False), (800, False), (1440, False), (20, True)):
            with self.subTest(later=later, fell=fell):
                single = self.base / f"single-{later}-{fell}"
                single.mkdir()
                before = World(self.zones["zone-a"], start_minute=700)
                s = Session(before, script(deal("inn"), shop("老船家拿了錢，遞過房門鑰匙。")))
                with SaveRoot.open(single) as root:
                    game = SaveGame(root)
                    game.start(s)
                    self.assertTrue(s.act("我付錢住一晚。").trade)
                    s.advance(later)
                    if fell:
                        before._bag = worn_off(before.inns, before.bag, before.minute)
                    game.write(s, self.lock)
                w = SharedWorld.import_save(self.zones, single, self.base / f"world-{later}-{fell}", player_id="alice", memory=False)
                self.addCleanup(w.close)
                after = w._zone_as_seen("zone-a", w.players["alice"], w.layer)
                self.assertEqual(left_today(after, after.trades["inn"]), left_today(before, before.trades["inn"]))
                self.assertEqual(w.on_the_road(w.players["alice"])["rest"]["left"], night(before.inns, before.bag, before.minute)[1])

    def test_an_import_takes_what_was_sold_along(self):
        """The last lamp was sold in a game of one: the world it is imported into has none to sell again."""
        again = {**OIL, "stock": {"count": 1, "every_min": 600}}
        for later, gone in ((0, True), (600, False)):
            with self.subTest(later):
                self.setUp()
                self.stock_up([{**BUY, "stock": 1, "gets": {"rope": 1}}, again])
                self.read()
                (self.base / "single").mkdir()
                session = Session(World(self.zones["zone-a"], start_minute=700), script(deal("buy_lamp"), shop(), deal("buy_oil"), shop("老船家遞來一瓶油。")))
                with SaveRoot.open(self.base / "single") as root:
                    game = SaveGame(root)
                    game.start(session)
                    session.act("我買貝殼燈。")
                    session.act("我買燈油。")
                    session.advance(later)
                    game.write(session, self.lock)
                w = SharedWorld.import_save(self.zones, self.base / "single", self.save_dir, player_id="alice", name="阿石", memory=False, pack_lock=self.lock)
                self.addCleanup(w.close)
                w.add_player("bob", "小滿", "zone-a")
                for world in (w, self.on_disk(memory=False)):
                    model = script(deal(()), shop("架上空了。"))
                    world.act("bob", "我要買。", model)
                    can = model.calls[0]["schema"]["properties"]["trade"]["items"].get("enum", [])
                    self.assertEqual(can, [] if gone else ["buy_oil"])

    def test_a_character_made_anew_begins_anew(self):
        w = self.world()
        w.act("alice", "我買貝殼燈。", script(deal("buy_lamp"), shop()))
        w.remove_player("alice")
        w.add_player("alice", "阿石", "zone-a")
        self.assertEqual(w.players["alice"].living["bag"], opening(self.zones["zone-a"]))


if __name__ == "__main__":
    unittest.main()
