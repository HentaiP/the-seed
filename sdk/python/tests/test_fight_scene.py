"""An offered action is not part of the scene a fight may start in."""

import unittest

from test_bag_fights import FightingBagCase, deal, plan, script, shop
from theseed.session.gate import BODY_CHARS, reply_body
from theseed.session.shared import SharedWorld
from theseed.world.state import LAST_REPLY_CHARS


def oil(body="老船家把燈油遞過來。", other="觀察石蟹"):
    return deal("buy_oil"), {**shop(body), "choices": ["再來一次", other]}


class FightSceneTests(FightingBagCase):
    def test_discarding_the_purchase_is_not_a_throw_at_the_foe(self):
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        self.addCleanup(w.close)
        w.fight_written = "none"
        self.assertTrue(w.act("alice", "我買燈油。", script(*oil("老船家指了指石蟹，遞過燈油。"))).committed)
        state = w.players["alice"]
        ordinary = [line for verb in ("丟掉", "扔掉", "丟棄", "放下") for item in ("燈油", "它", "石頭")
                    for line in (f"我把{item}{verb}", f"{verb}{item}")]
        uncertain = ["把它丟", "把牠扔", "將石蟹丟出去", "丟它", "扔它", "丟掉牠", "扔掉石蟹"]
        aimed = ["把燈油丟向石蟹", "我往牠丟石頭", "撿石頭丟牠", "把短劍往石蟹扔過去"]
        for line in ordinary + uncertain + aimed:
            with self.subTest(line=line):
                want = "fight_move" if "石蟹" in line else None
                self.assertEqual(w.fight_turn(state, line), want)
        self.assertTrue(w.act("alice", "攻擊石蟹", None).committed)
        state = w.players["alice"]
        for line in ordinary + uncertain:
            self.assertEqual(w.fight_turn(state, line), "fight_move", line)
        for line in aimed:
            self.assertEqual(w.fight_turn(state, line), "fight_move", line)

    def test_a_repeat_purchase_is_not_an_attack(self):
        for body in ("老船家把燈油遞過來。", "老船家指了指石蟹，遞過燈油。"):
            with self.subTest(body=body):
                s = self.session(models=script(*oil(body), *oil("又一瓶橙黃的油擺在櫃上。")))
                s.fight_written = "none"
                first = s.act("我買燈油。")
                self.assertEqual(first.choices, ("再來一次", "觀察石蟹"))
                self.assertIsNotNone(s.preview(first.choices[0])["planner"])
                again = s.act(first.choices[0])
                self.assertTrue(again.committed, again.notes)
                self.assertIsNone(again.fight)
                self.assertEqual(self.has(s.world), (360, {"sword": 1, "oil": 2}))

    def test_only_the_current_order_can_name_the_target(self):
        for body, other, line, begins in (
                ("他收下錢。", "攻擊石蟹", "攻擊", False),
                ("他收下錢。", "攻擊石蟹", "攻擊石蟹", True),
                ("石蟹爬上岸。", "離開碼頭", "攻擊", False)):
            with self.subTest(body=body, line=line):
                s = self.session(models=script(*oil(body, other), dict(plan("練習"), trade=[]), shop("風停了。", ())))
                s.fight_written = "none"
                self.assertTrue(s.act("我買燈油。").committed)
                self.assertEqual(s.preview(line)["planner"] is None, begins)
                self.assertEqual(bool(s.act(line).fight), begins)

    def test_reply_boundaries_in_saved_history(self):
        body = "風" * LAST_REPLY_CHARS + "\n\n你可以：看見石蟹。"
        text = body + "\n\n你可以：停下來\n\n觀察野狼／離開碼頭"
        message = {"role": "assistant", "content": text, BODY_CHARS: len(body)}
        self.assertEqual(reply_body(text[-LAST_REPLY_CHARS:], [message]), body[-LAST_REPLY_CHARS:])
        old = "風停了。\n\n你可以：停下來\n\n觀察野狼／離開碼頭"
        for history in ([], [{"role": "assistant", "content": old}]):
            self.assertEqual(reply_body(old, history), "風停了。")

    def test_shared_routing_and_play_after_reload(self):
        self.read()
        w = self.make_world((("alice", "阿石", "zone-a"),))
        self.assertTrue(w.act("alice", "我買燈油。", script(*oil())).committed)
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(again.close)
        again.fight_written = "none"
        state = again.players["alice"]
        self.assertIsNone(again.fight_turn(state, "再來一次"))
        self.assertIsNone(again.fight_turn(state, "攻擊"))
        self.assertEqual(again.fight_turn(state, "攻擊石蟹"), "engine")
        self.assertEqual(again.act("alice", "不要攻擊石蟹", None).reason, "fight_move")
        turn = again.act("alice", "再來一次", script(*oil("又一瓶橙黃的油擺在櫃上。")))
        self.assertTrue(turn.committed, turn.notes)
        self.assertEqual(self.has(again.players["alice"]), (360, {"sword": 1, "oil": 2}))


if __name__ == "__main__":
    unittest.main()
