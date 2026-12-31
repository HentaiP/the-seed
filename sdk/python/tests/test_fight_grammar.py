"""Orders with complements, corrections and unconsumed words."""
import itertools
import unittest

from test_fight_intent import COMMANDS
from test_fights import FightCase
from test_bag_fights import GearCase, CRAB, CRABS
from theseed.session import fighting


class Movement(FightCase):
    def test_approaching_is_not_leaving(self):
        for seed in (1, 2):
            s = self.alone(seed=seed)
            s.fight_written = "none"
            s.world.last_reply = "石蟹在前方。"
            lines = [f"我{way}{who}{verb}" for way in ("朝", "向", "往")
                     for who in ("石蟹", "牠", "它") for verb in ("跑", "衝", "衝過去", "逃跑")]
            lines += ["我跑", "跑！", "我衝向石蟹", "我冲向它", "我拿劍往牠跑", "往石蟹跑去"]
            for line in lines:
                self.assertIsNone(fighting.begins(s.world, line), line)
            s.act("攻擊石蟹")
            before = s.turn, fighting.view(s.world)
            for line in lines:
                with self.subTest(seed=seed, line=line):
                    result = s.act(line)
                    self.assertEqual((result.committed, result.reason), (False, "fight_move"))
                    self.assertEqual((s.turn, fighting.view(s.world)), before)
            for line in ("我逃跑", "撤退", "我跑開", "我轉身就跑", "往後跑"):
                self.assertEqual(fighting.in_fight(s.world, line)[0], "flee", line)
            self.assertTrue(s.act("我逃跑").committed)


class FixedGear(FightCase):
    def test_only_the_fixed_weapon_can_be_named(self):
        s = self.alone()
        s.fight_written = "none"
        s.act("攻擊石蟹")
        for tool in ("一把短劍", "短劍", "長槍"):
            for line in ("用" + tool + "攻擊石蟹", "攻擊石蟹，用" + tool):
                yes = tool == "一把短劍" and line.startswith("用")
                with self.subTest(line=line):
                    self.assertEqual(bool(fighting.begins(s.world, line)), yes)
                    self.assertEqual(bool(fighting.in_fight(s.world, line)[0]), yes)


class Grammar(GearCase):
    def prepare(self, **items):
        wolf = dict(CRAB, id="wolf", name="野狼", aliases=[], wins=None)
        self.foes = dict(CRABS, foes=[CRAB, wolf])
        self.stock_up(carries=items)
        s = self.session()
        s.fight_written = "none"
        s.fight_seed = lambda: 11
        s.act("攻擊石蟹")
        s.world.last_reply = "石蟹在這裡。"
        return s

    def test_past_actions_neither_start_nor_spend_a_round(self):
        self.stock_up(carries={"sword": 1})
        for active in (False, True):
            for line in ("我打過石蟹了", "我打过石蟹了", "我攻擊過牠", "我重击过石蟹", "我防守過了", "我防守过了",
                         "我打過", "剛剛打了", "我刚刚打了石蟹", "我打了石蟹", "我攻擊石蟹了", "我防守了"):
                with self.subTest(active=active, line=line):
                    s = self.session()
                    s.fight_written = "none"
                    if active:
                        s.act("攻擊石蟹")
                    s.world.last_reply = "石蟹在這裡。"
                    if not active and "石蟹" not in line:
                        self.assertIsNone(fighting.begins(s.world, line))
                        self.assertFalse(fighting.unclear(s.world, line))
                        continue
                    result = s.act(line)
                    self.assertEqual((result.committed, result.reason), (False, "fight_move"))
                    self.assertEqual(s.world.fight and s.world.fight["round"], 1 if active else None)

    def test_directions_and_repeating_a_move(self):
        s = self.prepare(sword=1)
        for line in ("我刺過去", "我打过来", "我衝過去", "再來一次攻擊", "我要攻擊了", "我再來一次 #hit"):
            self.assertIsNone(fighting.begins(s.world, line), line)
            self.assertIsNone(fighting.in_fight(s.world, line)[0], line)
        for line in ("再來一劍", "再來", "再來一次", "再来一次！"):
            self.assertIsNone(fighting.begins(s.world, line), line)
            self.assertEqual(fighting.in_fight(s.world, line)[0], "strike", line)

    def test_repetition_and_numbered_asides(self):
        s = self.prepare(sword=1)
        for line, yes in (("我又砍一下 #hit", False), ("我又攻擊石蟹", True),
                          ("我攻擊石蟹，心裡想著鯨九三 #look", False),
                          ("我攻擊石蟹，心裡想著三", False),
                          ("我攻擊石蟹，心裡想著三次攻擊", False),
                          ("我攻擊石蟹，心裡想著小心三", False),
                          ("我又芒果砍一下", False)):
            with self.subTest(line=line):
                self.assertEqual(bool(fighting.begins(s.world, line)), yes)
                self.assertEqual(bool(fighting.in_fight(s.world, line)[0]), yes)

    def test_named_foe_never_defaults(self):
        s = self.prepare(sword=1)
        for line in ("攻擊：野狼", "攻击:野狼", "重擊：野狼"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertFalse(s.act(line).committed)
        self.assertEqual(s.world.fight["round"], 1)

    def test_unmatched_target_in_a_sequence(self):
        s = self.prepare(sword=1)
        self.assertFalse(s.act("先防守，再攻擊野狼").committed)
        self.assertFalse(s.act("攻擊野狼，改成防守").committed)

    def test_clarify_without_a_round(self):
        s = self.prepare(spear=1)
        for line in ("請問能攻擊嗎", "小心石蟹偷襲", "小心，攻擊", "趁牠逃跑，攻擊牠", "攻擊：", "攻擊，野狼", "攻擊，用短劍",
                     "用短劍攻擊石蟹", "用長刀攻擊", "攻擊，用燈油", "攻擊，用", "用長槍攻擊，用短劍",
                     "攻擊，心裡想著石蟹", "攻擊，心裡想著防守", "攻擊，心裡想著牠", "攻擊，心裡想著長槍",
                     "攻擊，改成", "我用攻擊", "用大劍攻擊", "攻擊（剩2瓶）", "攻擊，改成，再防守", "攻擊的", "攻擊頭", "把攻擊", "攻擊左", "攻擊，還是防守？"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertFalse(s.act(line).committed)
                self.assertEqual(s.world.fight["round"], 1)

    def test_replacements_and_sequences(self):
        s = self.prepare(sword=1)
        for line, move in (("我攻擊石蟹，心裡想著朋友的事", None), ("請攻擊石蟹", None), ("我直接攻擊", "strike"),
                           ("再來一次，防守", None), ("再來一次防守", None), ("再來一次重擊", None)):
            self.assertEqual(fighting.in_fight(s.world, line)[0], move, line)
        for line in ("攻擊，改成防守", "攻擊還是逃跑", "不攻擊，防守", "先攻擊，再防守", "防守，攻擊，改成逃跑", "用長槍重擊，改成攻擊，用短劍"):
            self.assertFalse(s.act(line).committed, line)

    def test_thrown_weapons(self):
        for verb in "丟扔擲投砸":
            line = f"把短劍{verb}向石蟹"
            with self.subTest(line=line):
                s = self.prepare(spear=1)
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertEqual(s.act(line).reason, "fight_move")
                self.assertEqual(s.world.fight["round"], 1)
            with self.subTest(line=line, sword=True):
                s = self.prepare(spear=1, sword=1)
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertEqual(s.act(line).reason, "fight_move")
                line = f"用短劍{verb}石蟹"
                self.assertEqual(s.act(line).fight["now"]["foes"][0], 42)

    def test_postposed_weapon(self):
        for line in ("攻擊，用短劍", "攻擊石蟹用短劍", "用劍攻擊", "攻擊，用劍"):
            with self.subTest(line=line):
                s = self.prepare(spear=1, sword=1)
                self.assertEqual(s.act(line).reason, "fight_move")
                self.assertEqual(s.act("用短劍攻擊").fight["now"]["foes"][0], 42)

    def test_intrusions(self):
        world = self.prepare(sword=1).world
        combinations = itertools.product(("", "我現在", "我用短劍"), ("攻擊", "重擊"), ("", "石蟹", "牠"))
        for valid in COMMANDS.split() + ["".join(parts) for parts in combinations]:
            self.assertIsNotNone(fighting.in_fight(world, valid)[0], valid)
            self.assertEqual(bool(fighting.begins(world, valid)), "石蟹" in valid, valid)
            for i in range(len(valid) + 1):
                line = valid[:i] + "芒果" + valid[i:]
                self.assertIsNone(fighting.begins(world, line), line)
                self.assertIsNone(fighting.in_fight(world, line)[0], line)


    def test_withdrawal_and_unknown_clauses(self):
        s = self.prepare(sword=1)
        for line in ("攻击，取消", "攻擊，不打了", "攻擊，算了", "攻擊，等等", "攻擊，別打了", "防守，不打了",
                     "心裡想著朋友，攻擊", "攻擊，芒果", "芒果，攻擊", "攻擊，取消 #hit", "攻擊，心裡想著取消", "攻擊，不攻擊"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertFalse(s.act(line).committed)
                self.assertEqual(s.world.fight["round"], 1)
        for line in ("攻擊，心裡想著家人", "我心裡想著朋友，攻擊", "我攻擊，心裡想著家人 #hit", "攻擊 #hit"):
            self.assertIsNone(fighting.in_fight(s.world, line)[0], line)

    def test_enemy_antecedents(self):
        s = self.prepare(sword=1)
        for line in ("野狼咬我，我反擊牠", "野狼咬我，我反击它", "野狼咬我反擊牠", "野狼咬我，我對牠反擊"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.in_fight(s.world, line)[0])
                self.assertIsNone(fighting.begins(s.world, line))
        for line in ("野狼和石蟹咬我，我反擊牠", "野狼咬我，石蟹咬我，我反擊牠"):
            self.assertIsNone(fighting.begins(s.world, line), line)
            self.assertIsNone(fighting.in_fight(s.world, line)[0], line)
        self.assertIsNone(fighting.in_fight(s.world, "石蟹咬我，我反擊牠")[0])

    def test_asides_follow_the_actor(self):
        w = self.prepare(sword=1).world
        for prefix in ("心裡想", "心里想着", "心想", "一邊想著", "一边想着"):
            for thought, yes in (("家人", False), ("取消", False), ("不打", False), ("攻擊", False), ("不", False)):
                line = "攻擊石蟹，" + prefix + thought
                with self.subTest(line=line):
                    self.assertEqual(bool(fighting.begins(w, line)), yes)
                    self.assertEqual(bool(fighting.in_fight(w, line)[0]), yes)
        for line in ("石蟹咬我，心想家人，我攻擊石蟹", "心想家人，攻擊石蟹"):
            self.assertIsNone(fighting.begins(w, line), line)
            self.assertIsNone(fighting.in_fight(w, line)[0], line)

    def test_missing_kind_in_a_verb_uses_the_normal_attack(self):
        w = self.prepare(spear=1).world
        for line in ("揮劍石蟹", "挥剑石蟹", "出劍石蟹", "揮斧石蟹"):
            with self.subTest(line=line):
                self.assertIsNotNone(fighting.begins(w, line))
                self.assertEqual(fighting.in_fight(w, line)[0], "strike")
                self.assertEqual(fighting.fighter(w, line), fighting.fighter(w, "攻擊石蟹"))
        self.assertIsNone(fighting.begins(w, "用短劍攻擊石蟹"))

    def test_weapon_in_verb(self):
        from test_bag_fights import GEAR
        self.stock_up(items=dict(GEAR, spear=dict(GEAR["spear"], hands=2), blade=dict(GEAR["sword"], name="青銅劍")),
                      carries=dict(sword=1, spear=1, shield=1))
        def hit(line):
            s = self.session()
            s.fight_written = "none"
            s.fight_seed = lambda: 11
            s.act("攻擊石蟹")
            self.assertTrue(s.act(line).committed, line)
            return s.world.fight["foes"], s.world.fight["hp"]
        sword, spear = hit("用短劍攻擊"), hit("用長槍攻擊")
        self.assertNotEqual(sword, spear)
        for line in ("揮劍", "挥剑", "出劍", "一劍", "挺槍", "揮槍"):
            with self.subTest(line=line):
                self.assertEqual(hit(line), spear if "槍" in line else sword)
        w = self.session().world
        for line in ("一刀秒了石蟹", "揮斧攻擊石蟹"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(w, line))
        self.assertEqual(hit("揮斧石蟹"), hit("攻擊石蟹"))
        for extra, line in (({}, "用長槍揮劍"), ({"blade": 1}, "揮劍")):
            w._bag = dict(w.bag, items={**w.bag["items"], **extra})
            self.assertIsNone(fighting.begins(w, line + "石蟹"), line)

    def test_sword_technique_requires_one_sword(self):
        from test_bag_fights import GEAR
        self.foes = dict(CRABS, foes=[dict(CRAB, hp=120)])
        self.stock_up(items=dict(GEAR, blade=dict(GEAR["sword"], name="青銅劍")), carries={"spear": 1, "sword": 1})
        def result(line):
            s = self.session()
            s.fight_written = "none"
            s.fight_seed = lambda: 11
            self.assertIsNotNone(fighting.begins(s.world, line + "石蟹"))
            self.assertTrue(s.act("攻擊石蟹").committed)
            turn = s.act(line)
            self.assertTrue(turn.committed)
            return turn.fight, turn.flags_set
        sword = result("用短劍重擊")
        self.assertNotEqual(sword, result("用長槍重擊"))
        for line in ("劍技", "剑技"):
            with self.subTest(line=line):
                self.assertEqual(result(line), sword)
        for swords in ({}, {"sword": 1, "blade": 1}):
            s = self.session()
            s.fight_written = "none"
            s.world._bag = dict(s.world.bag, items={"spear": 1, **swords})
            self.assertIsNone(fighting.begins(s.world, "劍技石蟹"))
            self.assertTrue(s.act("攻擊石蟹").committed)
            before = fighting.view(s.world)
            self.assertEqual(s.act("剑技").reason, "fight_move")
            self.assertEqual(fighting.view(s.world), before)

if __name__ == "__main__":
    unittest.main()
