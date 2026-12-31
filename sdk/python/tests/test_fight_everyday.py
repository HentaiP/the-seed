"""Ordinary verbs must not borrow a target from the previous scene."""
import unittest

from test_bag_fights import FightingBagCase, deal, script, shop
from theseed.session import fighting


EVERYDAY = """
我把它丟掉 我把它扔掉 我丟棄它 我放下它 我丢掉它 我扔掉它 我把燈油丟棄 我把短劍放下
我丟垃圾 我朝垃圾桶丟石頭 我把石頭扔進海裡 我擲骰子 我投硬幣 我投票 我砸核桃 把燈油丟給船家
打聽石蟹的事 我想打听石蟹的事 打算拿它點燈 我打算買它 我對石蟹打招呼 牠打了個噴嚏 打開它 我把它打開
打開背包 我去井邊打水 我想打折 我打包燈油 我跟船家打個商量 我打聽價錢 我打賭牠不會動 我打一把傘
我打卡 我打哈欠 我去打工 我打掃門口 我打量石蟹 我打理行李 打結 我打電話
去砍樹 我砍柴 我來砍價 斬斷繩子 我劈柴 我刺繡 我刺青 我捅開窗紙
我戳破氣球 踢球 踢開石頭 我踹門 我蹬車 我踩水 我撞到樹 我搥背
我捶腿 敲門 我敲鐘 我削蘋果 我剁菜 我割草 我射箭練習 我去殺價
我宰魚 我推門 推開窗戶 我絆了一跤 我掐指一算 我咬一口麵包 我摔倒了 我抱貓
放下背包 我放棄交易 我放風箏 我跑腿 我去跑步 我跑去找船家 跑回家 我退貨
我退款 我退房 我想退出公會 我想離開商店 我跑到碼頭 我幫牠擋雨 我擋風 我架住梯子
我閃過水坑 我躲雨 我避雨 我讓路給牠 我側身穿過門 我翻滾麵團 我守住秘密 我穩住船身
我想解決問題 我挑戰新菜色 我出手買下它 我想補上差價 我再補一點錢 我再來一瓶燈油 我還手帕 我幫牠戒備四周的危險
我砍一棵樹 我劈一塊木頭 我刺一朵花 我砍一捆柴 我打掉 我打碎 我打一下 我打
我敲一下 我削掉 我割下 我踩一下 我踢一下 我戳一下 我補上 我再補
""".split()


class Everyday(FightingBagCase):
    def test_beside_a_foe_and_in_a_fight(self):
        self.assertGreaterEqual(len(set(EVERYDAY)), 80)
        s = self.session()
        s.fight_written = "none"
        s.world.last_reply = "石蟹就在你身旁。"
        for line in EVERYDAY:
            with self.subTest(line=line, active=False):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertEqual(fighting.unclear(s.world, line), "石蟹" in line)
        self.assertTrue(s.act("攻擊石蟹").committed)
        before = s.world.snapshot()
        for line in EVERYDAY:
            with self.subTest(line=line, active=True):
                if line in ("我打", "我打一下", "我敲一下", "我踩一下", "我踢一下", "我戳一下"):
                    self.assertEqual(fighting.in_fight(s.world, line)[0], "strike")
                    continue
                self.assertIsNone(fighting.in_fight(s.world, line)[0])
                self.assertEqual(s.act(line).reason, "fight_move")
                self.assertEqual(s.world.snapshot(), before)

    def test_an_object_is_not_necessarily_a_foe(self):
        s = self.session()
        s.fight_written = "none"
        s.world.last_reply = "石蟹在旁邊看著你手中的瓶子。"
        lines = ("我把它敲碎", "我把它打掉", "我把它推倒", "我把它割下", "我把它削掉", "我朝牠跑開")
        for line in lines:
            with self.subTest(line=line):
                self.assertIsNone(fighting.begins(s.world, line))
                self.assertFalse(fighting.unclear(s.world, line))
        s.act("攻擊石蟹")
        for line in lines:
            self.assertIsNone(fighting.in_fight(s.world, line)[0], line)

    def test_trade_with_a_plan_for_the_purchase(self):
        s = self.session(models=script(deal("buy_oil"), shop("老船家把燈油遞過來。")))
        turn = s.act("我買燈油，打算拿它點燈。")
        self.assertTrue(turn.committed, turn.notes)
        self.assertIsNone(turn.fight)
        self.assertEqual(self.has(s.world), (380, {"sword": 1, "oil": 1}))

    def test_real_orders_are_still_intercepted(self):
        world = self.session().world
        for line in ("我打算攻擊石蟹", "打聽完再攻擊牠", "不要打石蟹", "我往石蟹跑", "我朝牠衝", "我不踢牠"):
            self.assertEqual(fighting.unclear(world, line), line in ("我打算攻擊石蟹", "不要打石蟹"), line)
        for line in ("我踢石蟹", "我敲牠的殼", "我打牠", "我砍石蟹"):
            self.assertEqual(bool(fighting.begins(world, line)), "石蟹" in line, line)


if __name__ == "__main__":
    unittest.main()
