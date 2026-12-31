"""A drink's wait belongs to the fight, not the player's dialogue."""

import unittest

from test_bag_fights import GEAR, GearCase
from theseed.session.shared import SharedWorld
from theseed.world import combat


class DrinkWait(GearCase):
    def after_drinking(self, line="喝藥水"):
        self.stock_up(items={**GEAR, "potion": {**GEAR["potion"], "wait": 2}}, carries={"potion": 2, "broth": 2})
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        w.fight_written = "none"
        for action in ("攻擊石蟹", "攻擊", line):
            self.assertTrue(self.round(w, "alice", action).committed)
        return w

    def test_wait_covers_other_drinks_and_buttons(self):
        w = self.after_drinking()
        state = w.players["alice"]
        self.assertEqual(w.fight_turn(state, "喝熱湯"), "fight_drink_wait")
        self.assertEqual(len(w.fight_of(state)["moves"]), 4)
        self.assertFalse(self.round(w, "alice", "喝熱湯").committed)
        self.assertEqual(self.has(w.players["alice"]), (0, {"potion": 1, "broth": 2}))

    def test_wait_survives_history_removal_and_reopening(self):
        w = self.after_drinking()
        w.trim_history("alice", keep=0)
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(again.close)
        again.fight_written = "none"
        self.assertEqual(again.players["alice"].living["fight"]["told"]["log"], [])
        for _ in range(2):
            self.assertEqual(again.fight_turn(again.players["alice"], "喝藥水"), "fight_drink_wait")
            self.assertTrue(self.round(again, "alice", "防守").committed)
        self.assertEqual(again.fight_turn(again.players["alice"], "喝藥水"), "engine")
        self.assertTrue(self.round(again, "alice", "喝藥水").committed)

    def test_a_drink_without_a_wait_does_not_borrow_the_next_ones(self):
        w = self.after_drinking("喝熱湯")
        self.assertEqual(w.fight_turn(w.players["alice"], "喝藥水"), "engine")

    def test_a_fight_with_a_wait_is_dropped_if_the_foe_is_gone(self):
        from types import SimpleNamespace
        from theseed.world.living import living_that_fits

        w = self.after_drinking()
        fight = w.players["alice"].living["fight"]
        changed = SimpleNamespace(foes={}, hero=None)
        kept, notes = living_that_fits(changed, {"fight": fight}, 0)
        self.assertNotIn("fight", kept)
        self.assertTrue(notes)

    def test_old_save_and_invalid_wait(self):
        w = self.after_drinking()
        state = w.players["alice"]
        fight = state.living["fight"]
        fight.pop("drink_at", None)
        combat.check_fight(fight)
        self.assertEqual(w.fight_turn(state, "喝藥水"), "fight_drink_wait")
        for value in (False, -1, "3", 1.5, combat.MAX_ROUND + 1):
            with self.assertRaises(ValueError):
                combat.check_fight({**fight, "drink_at": value})


if __name__ == "__main__":
    unittest.main()
