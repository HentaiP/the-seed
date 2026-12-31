"""Read the same order before and during combat."""
import itertools
import unittest

from test_bag_fights import GEAR, GearCase
from test_fights import CRAB, CRABS, foe
from theseed.session import fighting
from theseed.cli.fights import SAYS

# Foe, order, opening target, move. The last reply points at the wolf.
REVIEWS = [
    *((name, "攻擊 " + name, "crab", "strike")
      for name in ("石蟹", "雪❄\ufe0f狼", "भेड़िया", "หมาป่า", "ذِئْب", "Rat", "吉他手", "鼓手", "躲貓")),
    ("Rat", "攻擊 Pirate", None, None),
    ("Rat", "攻擊 Red Rat", None, None),
    *(("野狼", line, None, None) for line in (
        "我放棄攻擊野狼", "我放弃攻击野狼", "我拒绝攻击野狼", "攻击野狼吗", "攻擊野狼嗎", "我没有要攻击野狼")),
    ("野狼", "攻击野狼", "crab", "strike"),
    *(("石蟹", line, None, None) for line in (
        "我拒绝攻击石蟹", "我现在不想攻击石蟹", "我現在不想攻擊石蟹", "攻击石蟹，可以吗？", "我在考虑是否攻击石蟹",
        "我不想攻击石蟹", "我不躲开石蟹的攻击", "石蟹的攻擊", "牠撲過來", "我不擋住石蟹的攻擊")),
    ("石蟹", "我擋住石蟹的攻擊", None, None),
    ("石蟹", "舉起武器擋住", None, None),
    ("石蟹", "我出手，攻擊石蟹", None, None),
    ("石蟹", "我揮劍，攻擊石蟹", None, None),
    ("石蟹", "我攻擊石蟹", "crab", "strike"),
    ("石蟹", "全力逃跑", None, "flee"),
    *(("石蟹", "用" + weapon + "攻擊", None, "strike" if weapon == "雷閃刀" else None) for weapon in ("雷閃刀", "斬馬刀", "雷鳴刀", "吉他")),
    *(("石蟹", "先" + verb + comma + "再逃跑", None, None)
      for verb in ("防守", "重擊") for comma in ("", "，")),
]


class Orders(GearCase):
    def test_review_examples(self):
        for name, rows in itertools.groupby(REVIEWS, key=lambda r: r[0]):
            other = "荒狼" if name == "野狼" else "野狼"
            self.foes = {**CRABS, "foes": [{**CRAB, "name": name, "aliases": []},
                         {**CRAB, "id": "wolf", "name": other, "aliases": [], "wins": None},
                         {**CRAB, "id": "rat", "name": "Red Rat", "aliases": [], "wins": None, "phases": ["night"]}]}
            self.stock_up(items={**GEAR, "sword": {**GEAR["sword"], "name": "雷閃刀", "aliases": ["斬馬刀", "雷鳴刀", "吉他"]}})
            session = self.session()
            session.fight_written = "none"
            session.act("攻擊" + name)
            world = session.world
            world.last_reply = other + "在前方。"
            for _, line, target, move in rows:
                with self.subTest(line=line):
                    begun = fighting.begins(world, line)
                    self.assertEqual(begun and begun[0].id, target)
                    self.assertEqual(fighting.in_fight(world, line)[0], move)
                    if line == "攻擊 Red Rat":
                        self.assertEqual(session.act(line).reason, "fight_move")

    def test_actor_and_object_scope(self):
        enemy = foe()
        for line in ("我跳", "打開", "我退", "我靠", "牠撲過來再攻擊", "石蟹逃跑，然後攻擊我", "我不揮劍攻擊石蟹", "不攻擊石蟹一刀",
                     "我不躲開牠的重擊", "攻擊石頭", "踢開石頭", "牠的攻擊", "我不想，攻擊牠", "我不攻擊牠，算了"):
            self.assertIsNone(fighting.read_move(line, enemy), line)
        for line in ("牠撲過來，我攻擊", "牠撲過來我攻擊", "我不逃跑直接攻擊石蟹"):
            self.assertIsNone(fighting.read_move(line, enemy), line)
        for first, second in itertools.permutations(fighting.MOVE_NAMES, 2):
            for sep in ("再", "，再", "然後", "，然後"):
                line = "先" + fighting.MOVE_NAMES[first] + sep + fighting.MOVE_NAMES[second]
                self.assertIsNone(fighting.read_move(line, enemy), line)

    def test_weapon_and_second_move(self):
        self.stock_up(items={**GEAR, "sword": {**GEAR["sword"], "name": "雷閃刀"}})
        session = self.session()
        session.fight_written = "none"
        session.act("攻擊石蟹")
        result = session.act("用雷閃刀攻擊，再逃跑")
        self.assertEqual(result.reason, "fight_move")
        self.assertEqual(session.world.fight["round"], 1)

    def test_demo_orders(self):
        for move, lines in SAYS.items():
            for line in lines:
                self.assertEqual(fighting.read_move(line, foe()), move, line)

    def test_questions_and_unclear_objects_do_not_commit(self):
        self.stock_up()
        s = self.session()
        s.fight_written = "none"
        s.act("攻擊石蟹")
        s.world.last_reply = "石蟹在前方。"
        for line in ("打不打石蟹", "攻擊不攻擊石蟹", "有沒有攻擊石蟹", "要不要攻擊", "攻擊小樹和石蟹",
                     "打石蟹後修劍", "攻擊老船家", "砍柴", "我不想冲上去重击它", "現在石蟹要攻擊了"):
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertFalse(s.act(line).committed)
                self.assertEqual(s.world.fight["round"], 1)

    def test_generated_scopes(self):
        enemy = foe()
        for verb, move in fighting.MOVE_NAMES.items():
            self.assertEqual(fighting.read_move("我想" + move, enemy), verb)
            for prefix in ("現在", "剛才", "馬上", "立刻", "慢慢", "立即", "現在就", "很快"):
                for subject in ("石蟹", "牠"):
                    line = prefix + subject + "要" + move + "了"
                    self.assertIsNone(fighting.read_move(line, enemy), line)
            for question in (move + "不" + move, "有沒有" + move, "要不要" + move):
                self.assertIsNone(fighting.read_move(question, enemy), question)
        for no, first, sep, last in itertools.product(("不想", "別", "不要"), ("衝上去", "揮劍", "攻擊"),
                                                       ("", "再", "，再", "然後", "，"), ("攻擊", "重擊")):
            line = "我" + no + first + sep + last + "石蟹"
            self.assertIsNone(fighting.read_move(line, enemy), line)
            self.assertIsNone(fighting._attacked(line, [enemy]), line)
        for turn in ("但是", "改成", "而是", "直接"):
            for sep in ("", "，"):
                line = "不攻擊石蟹" + sep + turn + "重擊石蟹"
                self.assertIsNone(fighting.read_move(line, enemy), line)

    def test_only_the_selected_move_supplies_a_weapon_and_target(self):
        self.stock_up(carries=dict(spear=1, sword=1))
        s = self.session()
        s.fight_written = "none"
        s.act("攻擊石蟹")
        for first, second in itertools.permutations(("長槍", "短劍")):
            for sep in ("，不用", "，再用", "再用"):
                line = "我用" + first + "攻擊" + sep + second + "攻擊"
                self.assertFalse(s.act(line).committed, line)
            line = "不用" + second + "攻擊，改成用" + first + "攻擊"
            self.assertFalse(s.act(line).committed, line)
        for line in ("攻擊，不用長槍攻擊", "牠用短劍攻擊我，我用長槍攻擊", "我不逃跑，改成防守", "我不用長槍，改成用短劍攻擊", "牠用短劍攻擊我還手"):
            self.assertFalse(s.act(line).committed, line)
        self.assertEqual(fighting.fighter(s.world, "拿短劍攻擊").wields, "一把短劍")
        other = foe(name="野狼")
        enemies = [foe(), other]
        self.assertIsNone(fighting._attacked("不打野狼，改成攻擊石蟹", enemies))
        self.assertIsNone(fighting._attacked("我揮劍，再攻擊野狼", enemies))
        self.assertIsNone(fighting._attacked("攻擊，再重擊野狼", enemies))
        self.assertIsNone(fighting._attacked("攻擊，再重擊野狼", enemies))

    def test_damage_is_independent_of_weapon_order(self):
        for items in (GEAR, dict(reversed(GEAR.items()))):
            self.stock_up(items=items, carries=dict(spear=1, sword=1))
            for first, second, hp in (("長槍", "短劍", 27), ("短劍", "長槍", 42)):
                s = self.session()
                s.fight_written = "none"
                s.fight_seed = lambda: 11
                s.act("攻擊石蟹")
                result = s.act(f"我用{first}攻擊，不用{second}攻擊")
                self.assertFalse(result.committed)
                self.assertEqual(s.act(f"我用{first}攻擊").fight["now"]["foes"][0], hp)

    def test_generated_orders(self):
        moves = {"攻擊": "strike", "重擊": "heavy", "防守": "guard", "逃跑": "flee"}
        simplify = str.maketrans("擊馬閃貓劍別牠嗎", "击马闪猫剑别它吗")
        distinct = set()
        for name, verb, refusal, actor, stop, simple, comma, second in itertools.product(
                ("吉他手", "雷閃刀", "斬馬刀", "躲貓", "石蟹"), moves, ("", "不", "別", "不想"),
                ("我", "牠", "名字"), ("！", "？", "可以嗎", "。"), (False, True), ("", "，"), ("", *moves)):
            subject = name if actor == "名字" else actor
            target = name if actor == "我" and verb in ("攻擊", "重擊") else ""
            next_action = comma + "再" + refusal + second + (name if actor == "我" and second in ("攻擊", "重擊") else "")
            line = subject + refusal + verb + target + (next_action if second else "") + stop
            if simple:
                line = line.translate(simplify)
            distinct.add(line)
            yes = actor == "我" and not second and not refusal and stop in ("！", "。")
            enemy = foe(name=name)
            self.assertEqual(fighting.read_move(line, enemy), moves[verb] if yes else None, line)
            self.assertEqual(bool(fighting._attacked(line, [enemy])), yes and bool(target), line)
        self.assertGreaterEqual(len(distinct), 3000)


if __name__ == "__main__":
    unittest.main()
