"""One decision for the entire line, including the weapon in a complement."""
import unittest

import test_fight_grammar as grammar
from theseed.session import fighting
from test_fights import FightCase
from test_bag_fights import GearCase

ASK = """
野狼咬我，我反擊 野狼咬我，我反擊牠 攻擊野狼，改成重擊 攻擊野狼，改成重擊野狼
我要攻击野狼还是要攻击石蟹 我要攻击野狼还是要攻击石蟹？ 我要攻擊野狼還是要攻擊石蟹
我不用長槍，改成攻擊石蟹 我不用長槍，直接攻擊石蟹 我不逃跑，攻擊石蟹
砍一刀就跑 揮劍再來 攻擊石蟹，心想撤銷 刺一劍再逃 先攻擊石蟹，再攻擊石蟹 攻擊石蟹或防守 刺石蟹一劍用長槍 用長槍刺石蟹一劍
攻擊石蟹，取消 攻擊石蟹，還是重擊 小心石蟹偷襲 別攻擊石蟹 砍石蟹，砍石蟹
牠撲過來，我防守 先防守再逃跑 牠攻擊我 攻擊石蟹，心想要不要逃跑 攻擊石蟹，算了
""".split()


class Single(GearCase):
    prepare = grammar.Grammar.prepare

    def test_refusal_is_not_a_turn(self):
        playing = self.prepare(sword=1, spear=1)
        before = self.session()
        before.world.last_reply = "石蟹在這裡。"
        for session in (playing, before):
            state = session.world.snapshot()
            for line in ASK:
                with self.subTest(line=line, playing=session is playing):
                    if session is before and "石蟹" not in line and "野狼" not in line:
                        self.assertFalse(fighting.unclear(session.world, line))
                        self.assertIsNone(fighting.begins(session.world, line))
                        continue
                    result = session.act(line)
                    self.assertFalse(result.committed)
                    self.assertEqual(result.reason, "fight_move")
                    self.assertEqual(session.world.snapshot(), state)
                    self.assertTrue(result.choices)
                    if session is playing:
                        self.assertEqual(result.choices, tuple(fighting.choices(session.world)))

    def test_no_target_transfer(self):
        w = self.prepare(sword=1).world
        for line in ("攻擊牠", "刺牠一劍"):
            self.assertIsNone(fighting.begins(w, line), line)
            self.assertEqual(fighting.in_fight(w, line)[0], "strike")
        self.assertIsNone(fighting.in_fight(w, "攻擊野狼")[0])

    def test_missing_kind_and_missing_name_are_different(self):
        w = self.prepare(spear=1).world
        self.assertIsNone(fighting.in_fight(w, "用短劍攻擊")[0])
        self.assertIsNone(fighting.in_fight(w, "用劍攻擊")[0])
        self.assertEqual(fighting.fighter(w, "用劍攻擊"), fighting.fighter(w, "攻擊"))

    def test_weapon_complements(self):
        def hit(line):
            s = self.prepare(sword=1, spear=1)
            self.assertTrue(s.act(line).committed, line)
            return s.world.fight["foes"], s.world.fight["hp"]
        sword = hit("用短劍攻擊")
        self.assertNotEqual(sword, hit("用長槍攻擊"))
        for line in ("刺牠一劍", "刺牠一剑", "砍石蟹一劍"):
            self.assertEqual(hit(line), sword, line)


class Alone(FightCase):
    def test_one_visible_target_still_needs_a_name(self):
        w = self.alone().world
        self.assertIsNone(fighting.begins(w, "攻擊牠"))


if __name__ == "__main__":
    unittest.main()
