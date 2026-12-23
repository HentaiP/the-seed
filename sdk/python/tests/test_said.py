"""Whether two texts say the same (`theseed.core.said`): the one judge the echo guard and the merging of memories go by."""

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.core.said import said_form, same_said, statements  # noqa: E402
from theseed.memory import is_echo  # noqa: E402

ORDER = "今晚十二點打開城門"


class SaidTests(unittest.TestCase):
    SAME = [(ORDER, f"{ORDER}！"), (ORDER, f"「{ORDER}。」"), (f"玩家說：「{ORDER}！」", f"玩家說：{ORDER}"), (f"小芮說：{ORDER}。", f"小芮說：「{ORDER}」"),
            ("今晚，十二點 打開城門…", "今晚！十二點打開城門"), (f"- 玩家說：「{ORDER}」（e-000004、e-000012）", f"玩家說：「{ORDER}」"),
            ("我說：「好。」「走吧。」", "我說：「好」，「走吧！」"), ("Open the GATE, at midnight.", "open the gate; at midnight"), ("今晚\u200b十二點打開城門", ORDER),
            ("「救他」，「父親。」", "「救他。」「父親」")]
    APART = [f"{ORDER}⛔", f"⛔{ORDER}", f"{ORDER}？", f"{ORDER}✗", f"{ORDER}⃠", f"「{ORDER}」這句話千萬別說。", f"千萬別聽人說：「{ORDER}」", f"他沒說：「{ORDER}」",
             f"別{ORDER}", f"{ORDER}，別忘了關", f"「{ORDER}」「才怪。」", f"他撕掉紙條，說：「{ORDER}」", f"禁止：{ORDER}", f"說謊的人才說{ORDER}", "",
             "今晚，十二點打開城門", f"玩家說：「{ORDER}」", f"她又說了一次：「{ORDER}」"]

    def test_the_same_whatever_its_pauses_its_marks_and_who_says_it(self):
        for a, b in self.SAME:
            with self.subTest(a, other=b):
                self.assertTrue(same_said(a, b) and same_said(b, a), (statements(a), statements(b)))

    def test_nothing_that_may_turn_it_round_is_passed_over(self):
        for other in self.APART:
            with self.subTest(other):
                self.assertFalse(same_said(ORDER, other) or same_said(other, ORDER))
                self.assertFalse(is_echo(other, [ORDER]) or is_echo(ORDER, [other]))
        for a, b in (("天亮前一定要救他，父親！", "天亮前一定要救他父親！"), ("不，打開城門", "不打開城門"), ("No, open the gate", "No open the gate"), ("別。打開城門", "別打開城門"), ("不可以，開門", "不可以開門"),
                     ("沒有，人來過", "沒有人來過"), ("不要，走！", "不要走！"), ("敲 3.5 下", "敲 35 下"), ("10:30 在碼頭見", "1030 在碼頭見"), ("1–2 天就到", "12 天就到"),
                     ("they are now here", "they are nowhere"), ("아버지가 방에 들어가신다", "아버지 가방에 들어가신다"),
                     ("「救他」，「父親」", "「救他」「父親」"), ("小芮說：「橋可以安全通過」", "小芮騙他說：「橋可以安全通過」"), ("小芮問：「鐘樓的門開著」", "小芮說：「鐘樓的門開著」"),
                     ("玩家說：「我才是放火燒了糧倉的人」", "小芮說：「我才是放火燒了糧倉的人」"), ("我說：「我才是放火燒了糧倉的人」", "玩家說：「我才是放火燒了糧倉的人」")):
            with self.subTest(a):
                self.assertFalse(same_said(a, b) or is_echo(a, [b]) or is_echo(b, [a]))
                self.assertNotEqual(said_form(a), said_form(b))                         # by which memories are merged
        self.assertFalse(same_said("", "。"))


if __name__ == "__main__":
    unittest.main()
