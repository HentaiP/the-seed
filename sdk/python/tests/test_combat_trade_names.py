"""One reading of names for packs, commands and trades."""
import unittest

from test_bag_fights import GEAR, LEFT, OIL, SWORD, GearCase
from test_fights import CRAB, CRABS
from theseed.session import fighting, trading
from theseed.world.bag import wielded


class NameKeys(GearCase):
    def test_distinct_ids_must_not_share_a_reading(self):
        for first, second in (("Red Rat", "RedRat"), ("HP Plus", "ＨＰplus"), ("龍王", "龙 王"), ("Á B", "A\u0301b")):
            for kind in ("foe", "item", "trade"):
                with self.subTest(first=first, kind=kind):
                    items = GEAR
                    self.foes = CRABS
                    trades = self.trades
                    if kind == "foe":
                        self.foes = {**CRABS, "foes": [{**CRAB, "name": first}, {**CRAB, "name": "巨王", "id": "king",
                                                                               "wins": None, "aliases": [second]}]}
                    elif kind == "item":
                        items = {**GEAR, "broth": {**GEAR["broth"], "name": first, "heals": 1},
                                 "potion": {**GEAR["potion"], "aliases": [second]}}
                    else:
                        trades = [{**SWORD, "name": first}, {**OIL, "name": second}, LEFT]
                    self.stock_up(items=items, trades=trades)
                    self.assertIn({"foe": "another foe", "item": "is called too", "trade": "another trade"}[kind], self.told()[1])

    def test_word_boundaries_and_compatible_spellings(self):
        for first, second in (("Red Rat", "ＲＥＤrat"), ("HP Plus", "hpplus"), ("龍王", "龙 王"), ("Á B", "A\u0301b")):
            with self.subTest(first=first):
                items = {**GEAR, "potion": {**GEAR["potion"], "name": first}}
                self.stock_up(items=items, carries={"potion": 2})
                self.assertEqual(self.told()[0], 0)
                world = self.session().world
                self.assertEqual(trading._named(world.zone, "take " + second + " now"), {"potion": first})
                self.assertEqual(fighting._drunk("喝" + second, items=world.zone.items).id, "potion")
                self.assertIsNotNone(fighting.unhurt(world, "喝" + second))
                if first != "龍王":
                    self.assertFalse(trading._named(world.zone, "x" + second + "2"))

    def test_weapon_and_trade_use_the_same_key(self):
        items = {**GEAR, "sword": {**GEAR["sword"], "name": "Red 劍"}}
        self.stock_up(items=items, carries={"sword": 1, "spear": 1})
        world = self.session().world
        self.assertEqual(wielded(world, "用ＲＥＤ剑").id, "sword")
        self.assertTrue(trading.is_about_dealing(world, "拿ＲＥＤ剑", ""))
        self.assertTrue(trading.tells_of_a_trade(world, list(world.trades.values()), "你收下ＲＥＤ剑。"))

    def test_pack_trade_and_zone_trade_share_a_namespace_when_offered_together(self):
        self.stock_up(trades=[{**SWORD, "name": "Red Sale"}, OIL, LEFT])
        self.everywhere({"name": "RedSale", "id": "red", "gets": {"oil": 1}, "once": True, "trigger": "拿油"})
        self.assertIn("another trade", self.told()[1])

    def test_named_trade_survives_the_offer_limit(self):
        offers = [{**OIL, "id": f"offer{i}", "name": f"offer {i}"} for i in range(trading.MAX_TOLD_TRADES)]
        self.stock_up(trades=[*offers, {**OIL, "name": "龍 Sale"}, LEFT])
        session = self.session()
        self.assertNotIn(OIL["id"], [trade.id for trade in session.told_trades("看看")])
        self.assertEqual(session.told_trades("我要龙ＳＡＬＥ")[0].id, OIL["id"])


if __name__ == "__main__":
    unittest.main()
