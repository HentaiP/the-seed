"""Names and intent as read before and during a fight."""

import unittest

from test_fights import FightCase
from theseed.session import fighting
from theseed.world import World


class FoeNames(FightCase):
    def test_displayed_names_and_aliases(self):
        for name in ("雪❄\ufe0f狼", "भेड़िया", "หมาป่า", "ذِئْب", "Red Rat"):
            with self.subTest(name):
                self.foes(self.one(name=name, aliases=["小" + name]))
                world = World(self.zones["zone-a"])
                for called in (name, "小" + name):
                    self.assertIsNotNone(fighting.begins(world, "攻擊" + called))
                    self.assertEqual(fighting.named_here(world, called), name)
                    world.last_reply = called + "在這裡。"
                    self.assertIsNone(fighting.begins(world, "打牠"))

    def test_word_and_clause_boundaries(self):
        self.foes(self.one(name="Rat", aliases=["Red Rat"]))
        world = World(self.zones["zone-a"])
        for word in ("Pirate", "rat2", "Érat", "Red\nRatchet"):
            with self.subTest(word):
                self.assertIsNone(fighting.begins(world, "攻擊 " + word))
                self.assertIsNone(fighting.named_here(world, word))
                world.last_reply = word
                self.assertIsNone(fighting.begins(world, "攻擊牠"))
        self.assertIsNone(fighting.begins(world, "攻擊 the Rat now"))
        for line in ("攻擊 Rat", "攻擊RedRat", "攻擊 R a t"):
            self.assertIsNotNone(fighting.begins(world, line), line)
        self.assertIsNone(fighting.begins(world, "我不逃\n攻擊Rat"))
        self.assertIsNone(fighting.begins(world, "攻擊Ra\nt"))


class FightIntent(FightCase):
    def test_refusals_and_questions_play_no_round(self):
        self.foes(self.one(name="野狼", aliases=[]))
        session = self.alone()
        session.fight_written = "none"
        world = session.world
        session.act("攻击野狼")
        for line in ("我放棄攻擊野狼", "我放弃攻击野狼", "我拒绝攻击野狼", "攻击野狼吗", "攻擊野狼嗎", "我没有要攻击野狼", "我拒绝逃跑", "防守吗", "二话不说攻击野狼", "毫不迟疑攻击野狼", "我不逃跑，攻击野狼"):
            with self.subTest(line):
                self.assertIsNone(fighting.begins(world, line))
                self.assertFalse(session.act(line).committed)
                self.assertEqual(world.fight["foes"], [100])
        for line in ("攻击野狼", "我想攻击野狼"):
            with self.subTest(line):
                self.assertIsNotNone(fighting.begins(world, line))
                self.assertEqual(fighting.read_move(line, world.foes["crab"]), "strike")


if __name__ == "__main__":
    unittest.main()
