"""Whole orders only; the previous story and its suggestions do not supply a target."""
import unittest

from test_bag_fights import FightingBagCase
from theseed.session import fighting


class Templates(FightingBagCase):
    def test_scene_hunts_observe_cross_zone_visibility(self):
        from test_bag_fights import CRAB, CRABS, LEFT, OIL, SWORD
        from test_known_npcs import card

        name = "白鷺僧的石蟹"
        self.foes = dict(CRABS, foes=[dict(CRAB, name=name, wins=None)])
        self.stock_up([SWORD, OIL, dict(LEFT, daily=2)])
        card(self.pack / "zones/zone-b", "npc-monk", "白鷺僧", requires=["tide_message_delivered"])
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        self.addCleanup(w.close)
        state = w.players["alice"]
        self.assertEqual(w.hunts_of(state), [])
        self.assertIsNone(w.quarry(state, name))

    def test_buttons_round_trip_even_when_names_contain_moves(self):
        from test_bag_fights import CRAB, CRABS

        self.foes = dict(CRABS, foes=[dict(CRAB, name="攻擊", aliases=["防守"])])
        self.stock_up()
        s = self.session()
        s.fight_written = "none"
        for choice in fighting.alternatives(s.world):
            self.assertIsNotNone(fighting.begins(s.world, choice), choice)
        self.assertTrue(s.act("攻擊攻擊").committed)
        for choice in fighting.choices(s.world):
            self.assertIsNotNone(fighting.in_fight(s.world, choice)[0], choice)

    def test_before(self):
        s = self.session()
        s.fight_written = "none"
        s.world.last_reply = "石蟹在眼前。"
        for line in ("我把它砍斷", "我給牠撞飛", "攻擊", "攻擊牠", "我劈它", "防守", "逃跑"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertFalse(fighting.unclear(s.world, line))
        for line in ("我給石蟹撞倒", "攻擊石蟹，心想家人", "攻擊石蟹 #hit", "把石蟹砍了", "我被石蟹撞飛"):
            with self.subTest(line=line):
                before = s.world.snapshot()
                r = s.act(line)
                self.assertEqual(r.reason, "fight_move")
                self.assertEqual(before, s.world.snapshot())
                self.assertTrue(r.choices)
                for choice in r.choices:
                    self.assertIsNotNone(fighting.begins(s.world, choice), choice)

    def test_during(self):
        s = self.session()
        s.fight_written = "none"
        self.assertTrue(s.act("我現在用短劍攻擊石蟹一下！").committed)
        for line in ("我把它砍斷", "我給牠撞飛", "給牠一拳", "攻擊，心想家人", "攻擊 #hit", "我被石蟹撞飛"):
            with self.subTest(line=line):
                before = s.world.snapshot()
                r = s.act(line)
                self.assertEqual(r.reason, "fight_move")
                self.assertEqual(before, s.world.snapshot())
                self.assertEqual(r.choices, tuple(fighting.choices(s.world)))
                for choice in r.choices:
                    self.assertIsNotNone(fighting.in_fight(s.world, choice)[0], choice)
        for line in ("攻擊", "重擊牠", "朝石蟹砍", "防守", "閃避", "逃跑"):
            self.assertIsNotNone(fighting.in_fight(s.world, line)[0], line)


if __name__ == "__main__":
    unittest.main()
