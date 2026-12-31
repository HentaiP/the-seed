"""The same affirmative commands are required at either end of an encounter."""
import copy
import unittest

from test_fights import FightCase
from theseed.session import fighting


# Each row has traditional and simplified readings.
COMMANDS = """
攻擊石蟹 攻击石蟹
我攻擊石蟹 我攻击石蟹
我要攻擊石蟹 我要攻击石蟹
立刻攻擊石蟹 立刻攻击石蟹
直接攻擊石蟹 直接攻击石蟹
我現在攻擊石蟹 我现在攻击石蟹
重擊石蟹 重击石蟹
我重擊石蟹 我重击石蟹
對石蟹揮拳 对石蟹挥拳
全力攻擊石蟹 全力攻击石蟹
偷襲石蟹 偷袭石蟹
我想攻擊石蟹 我想攻击石蟹
"""
SPEECH = """
揮劍攻擊石蟹 挥剑攻击石蟹
拔劍，攻擊石蟹 拔剑，攻击石蟹
我拔劍衝向石蟹 我拔剑冲向石蟹
我一劍劈向石蟹 我一剑劈向石蟹
我用劍刺石蟹 我用剑刺石蟹
攻擊那隻石蟹 攻击那只石蟹
殺了石蟹 杀了石蟹
我要打倒那隻石蟹 我要打倒那只石蟹
我把那隻石蟹砍了 我把那只石蟹砍了
我不逃跑，攻擊石蟹 我不逃跑，攻击石蟹
毫不遲疑攻擊石蟹 毫不迟疑攻击石蟹
二話不說攻擊石蟹 二话不说攻击石蟹
我想想要不要攻擊石蟹 我想想要不要攻击石蟹
我不想攻擊石蟹 我不想攻击石蟹
我現在不想攻擊石蟹 我现在不想攻击石蟹
我拒絕攻擊石蟹 我拒绝攻击石蟹
我放棄攻擊石蟹 我放弃攻击石蟹
我不是不攻擊石蟹 我不是不攻击石蟹
我沒打算攻擊石蟹 我没打算攻击石蟹
別攻擊石蟹 别攻击石蟹
禁止攻擊石蟹 禁止攻击石蟹
攻擊石蟹，算了 攻击石蟹，算了
攻擊石蟹，先不要 攻击石蟹，先不要
攻擊石蟹，可以嗎？ 攻击石蟹，可以吗？
攻擊石蟹，行嗎 攻击石蟹，行吗
攻擊石蟹，有用嗎 攻击石蟹，有用吗
能攻擊石蟹嗎 能攻击石蟹吗
可以攻擊石蟹 可以攻击石蟹
攻擊石蟹？ 攻击石蟹？
攻擊石蟹，會怎樣 攻击石蟹，会怎样
要不要攻擊石蟹 要不要攻击石蟹
怎麼攻擊石蟹 怎么攻击石蟹
為什麼攻擊石蟹 为什么攻击石蟹
我在考慮是否攻擊石蟹 我在考虑是否攻击石蟹
我猶豫著攻擊石蟹 我犹豫着攻击石蟹
也許攻擊石蟹 也许攻击石蟹
大概攻擊石蟹 大概攻击石蟹
攻擊石蟹，等等 攻击石蟹，等等
如果攻擊石蟹 如果攻击石蟹
假如攻擊石蟹 假如攻击石蟹
要是我攻擊石蟹 要是我攻击石蟹
倘若攻擊石蟹 倘若攻击石蟹
假設，攻擊石蟹 假设，攻击石蟹
萬一攻擊石蟹 万一攻击石蟹
我說，攻擊石蟹 我说，攻击石蟹
我問他，攻擊石蟹 我问他，攻击石蟹
聽說他攻擊石蟹 听说他攻击石蟹
他攻擊石蟹 他攻击石蟹
村長命令我攻擊石蟹 村长命令我攻击石蟹
「攻擊石蟹」 「攻击石蟹」
攻擊石蟹，是他說的 攻击石蟹，是他说的
我剛才攻擊石蟹 我刚才攻击石蟹
我想像攻擊石蟹 我想像攻击石蟹
攻擊石蟹的故事 攻击石蟹的故事
攻擊石蟹的動作 攻击石蟹的动作
攻擊石蟹，或者逃跑 攻击石蟹，或者逃跑
"""


class IntentTable(FightCase):
    def test_whole_line_before_and_during(self):
        session = self.alone()
        session.fight_written = "none"
        session.act("攻擊石蟹")
        world = session.world
        before = copy.deepcopy(world.fight)
        for table, yes in ((COMMANDS, True), (SPEECH, False)):
            for row in table.strip().splitlines():
                traditional, simplified = row.split()
                for line in (traditional, simplified):
                    with self.subTest(line=line):
                        self.assertIs(bool(fighting.begins(world, line)), yes)
                        self.assertIs(bool(fighting.in_fight(world, line)[0]), yes)
                        if not yes:
                            self.assertFalse(session.act(line).committed)
                            self.assertEqual(world.fight, before)

    def test_willingness_does_not_choose_a_target(self):
        session = self.alone()
        session.fight_written = "none"
        session.act("攻擊石蟹")
        world = session.world
        for yes, lines in (
            (True, ("我想攻擊", "我想攻击")),
            (False, ("二話不說攻擊", "毫不遲疑攻擊", "我不逃跑，攻擊", "我想想要不要攻擊", "我想想要不要攻击", "我不想攻擊", "我不想攻击")),
        ):
            for line in lines:
                with self.subTest(line=line):
                    world.last_reply = "石蟹舉起大螯。"
                    self.assertIsNone(fighting.begins(world, line))
                    self.assertIs(bool(fighting.in_fight(world, line)[0]), yes)
                    for prior in ("前方一片寂靜。", "〔勝利〕石蟹不動了。"):
                        world.last_reply = prior
                        self.assertIsNone(fighting.begins(world, line))

    def test_a_trailing_tag_cannot_supply_a_command_or_hide_a_qualifier(self):
        session = self.alone()
        session.fight_written = "none"
        session.act("攻擊石蟹")
        for line, yes in (("我拔劍砍向石蟹 #battle", False), ("攻击石蟹 #round2", False),
                          ("#battle", False), ("攻擊石蟹 #不要", False), ("攻擊石蟹？ #tag", False),
                          ("先別，攻擊石蟹 #tag", False), ("攻擊石蟹 #tag 算了", False)):
            with self.subTest(line=line):
                self.assertIs(bool(fighting.begins(session.world, line)), yes)
                self.assertIs(bool(fighting.in_fight(session.world, line)[0]), yes)

    def test_no_negative_or_second_deed(self):
        session = self.alone()
        session.fight_written = "none"
        session.act("攻擊石蟹")
        for yes, lines in (
            (False, ("我攻擊石蟹，心裡想著朋友", "攻击石蟹，心里想着家人")),
            (False, ("不喝藥，直接攻擊石蟹", "我不防守，攻擊石蟹", "我不想，攻擊石蟹", "我不逃跑，攻击石蟹，可以吗", "不喝藥，別攻擊石蟹", "我不逃跑，如果攻擊石蟹",
                     "攻擊石蟹，心裡想著要不要打", "我攻擊石蟹，心裡想著如果逃跑", "我不防守也不攻擊石蟹", "我不逃跑，考慮攻擊石蟹",
                     "我不逃跑，攻擊石蟹，他說", "攻擊石蟹，心裡想著不打", "我不是不想攻擊石蟹",
                     "攻击石蟹，心里想着假设", "攻击石蟹，心里想着万一", "攻击石蟹，心里想着谁允许", "攻擊石蟹，心裡想著該不該")),
        ):
            for line in lines:
                with self.subTest(line=line):
                    self.assertIs(bool(fighting.begins(session.world, line)), yes)
                    self.assertIs(bool(fighting.in_fight(session.world, line)[0]), yes)

    def test_other_moves_also_require_a_positive_command(self):
        for line in ("我要離開這裡", "我要离开这里"):
            self.assertEqual(fighting.read_move(line), "flee")
        for line in ("防守，可以嗎？", "我在考虑，逃跑", "如果要離開這裡", "我问他，重击", "不逃，我要防守", "攻擊石蟹的動作"):
            self.assertIsNone(fighting.read_move(line), line)


if __name__ == "__main__":
    unittest.main()
