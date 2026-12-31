"""Round records from older saves."""

import unittest

from test_fights import HERO, foe
from theseed.world import combat
from test_bag_fights import GEAR, GearCase
from theseed.session.shared import SharedWorld


class LegacyDrink(GearCase):
    def test_clear_legacy_log_keeps_each_items_wait_across_reopen(self):
        self.stock_up(items={**GEAR, "potion": {**GEAR["potion"], "wait": 3}}, carries={"potion": 2, "broth": 2})
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        w.fight_written = "none"
        for action in ("攻擊石蟹", "攻擊", "喝藥水", "防守"):
            self.assertTrue(self.round(w, "alice", action).committed)
        w.players["alice"].living["fight"].pop("drink_at")
        w.trim_history("alice", keep=0)
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(again.close)
        again.fight_written = "none"
        self.assertEqual(again.players["alice"].living["fight"]["told"]["log"], [])
        for _ in range(2):
            self.assertEqual(again.fight_turn(again.players["alice"], "喝藥水"), "fight_drink_wait")
            self.assertEqual(again.fight_turn(again.players["alice"], "喝熱湯"), "engine")
            self.assertTrue(self.round(again, "alice", "防守").committed)
            again.trim_history("alice", keep=0)
        self.assertEqual(again.fight_turn(again.players["alice"], "喝藥水"), "engine")


class RoundRecords(unittest.TestCase):
    def test_round_word_format(self):
        fight = combat.begin(foe(), HERO, "z", 11)
        for word in ("s-", "hxddw", "g*", "f-w", "cx"):
            fight["told"]["log"] = [word]
            combat.check_fight(fight)
        for word in ("", "g", "g?", "s-x", "sw-", "c*ww", "x-", "g-\n", "g-" + "d" * 13):
            fight["told"]["log"] = [word]
            with self.subTest(word), self.assertRaises(ValueError):
                combat.check_fight(fight)


if __name__ == "__main__":
    unittest.main()
