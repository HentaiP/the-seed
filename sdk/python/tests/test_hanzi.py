"""Simplified characters that slip into a Traditional narration (`theseed.session.hanzi`): which are written the Traditional
way, and which stay. Every text here was written for these tests."""

from __future__ import annotations

import unittest

from test_session_quality import CHOICES, GOOD, SIMPLIFIED, play, reply  # noqa: F401 - (it puts the sources on the path)

from theseed.session.hanzi import ONE_FOR_ONE, strays, to_traditional  # noqa: E402
from theseed.session.quality import Context, _simplified, strays_put_right  # noqa: E402


class TableTests(unittest.TestCase):
    def test_only_what_traditional_text_never_uses_is_in_it_and_each_for_one(self):
        self.assertGreater(len(ONE_FOR_ONE), 2000)
        for simplified, traditional in ONE_FOR_ONE.items():
            self.assertTrue(_simplified(simplified), simplified)
            self.assertFalse(_simplified(traditional), traditional)
            traditional.encode("big5")

    def test_what_may_stand_for_several_is_not_guessed(self):
        for several in "发历钟当尽复获须脏饥汇团坛摆冲别术迹苏纤签赞":
            self.assertNotIn(several, ONE_FOR_ONE)
        for both in "后里台只干面才斗几云丰余著着沈咔":
            self.assertNotIn(both, ONE_FOR_ONE)


class TextTests(unittest.TestCase):
    def test_a_stray_character_is_written_the_traditional_way_and_counted(self):
        self.assertEqual(to_traditional("广場西側比巷子裡暖。他說对你搖頭，说自己不賣。"),
                         ("廣場西側比巷子裡暖。他說對你搖頭，說自己不賣。", 3))
        self.assertEqual(to_traditional(GOOD), (GOOD, 0))
        self.assertFalse(strays(GOOD))
        self.assertEqual(to_traditional("头发很長"), ("頭发很長", 1))

    def test_a_quotation_a_name_and_the_players_own_words_stay(self):
        cases = [("石碑刻著『龙门镇』三個字。", "地點：龙门镇"), ("龙搖頭。", '{"名字": "龙"}'),
                 ("你喊了一聲「东风」。", "我大喊东风"), ("对方遞來一張紙。", "我问对方是誰")]
        for text, known in cases:
            self.assertEqual(to_traditional(text, known), (text, 0), known)
        self.assertEqual(to_traditional("龙门镇外有一条龙。", "龙门镇"), ("龙门镇外有一條龍。", 2))      # the same character in another word

    def test_only_a_world_told_in_traditional_chinese(self):
        texts = ["他对你點頭。"]
        self.assertEqual(strays_put_right(texts, Context("zh-Hant"), ""), (["他對你點頭。"], 1))
        for context in (Context("ja"), Context("zh-Hans"), Context(None), Context("zh-Hant", lambda: SIMPLIFIED)):
            self.assertEqual(strays_put_right(texts, context, ""), (texts, 0))


class TurnTests(unittest.TestCase):
    def test_a_turn_is_put_right_everywhere_and_never_written_again_for_it(self):
        said = {**reply("霧裡的灯籠亮了，船夫对你招手。", ["走过石堤", "回頭找擺渡人"]), "present": ["艾德溫"],
                "dialogue": [{"speaker": "艾德溫", "line": "这邊走。"}]}
        plain = {**reply("霧裡的燈籠亮了，船夫對你招手。", ["走過石堤", "回頭找擺渡人"]), "present": ["艾德溫"],
                 "dialogue": [{"speaker": "艾德溫", "line": "這邊走。"}]}
        flagless = [{**one, "set_flags": []} for one in (said, plain)]
        turn, model = play(flagless[0])
        other, _ = play(flagless[1])
        self.assertEqual((turn.status, turn.mended_chars, len(model.asked), turn.retries), ("committed", 4, 1, ()), turn.notes)
        self.assertEqual((turn.text, turn.choices, turn.passages, turn.notes), (other.text, other.choices, other.passages, other.notes))
        self.assertEqual(other.mended_chars, 0)

    def test_a_quoted_list_keeps_its_first_character_too(self):
        for phrase in ("「东、西、南、北」", "『东、西、南、北』", "“东、西、南、北”", '"东、西、南、北"'):
            turn, _ = play({**reply(f"东邊的紙條上寫著{phrase}。"), "set_flags": []}, action="我在紙條上寫东、西、南、北。")
            self.assertIn(f"東邊的紙條上寫著{phrase}", turn.text)
            self.assertEqual(turn.mended_chars, 1)

    def test_what_the_player_wrote_stays_as_they_wrote_it(self):
        turn, _ = play({**reply("你把写著「东风」的紙條放在石堤上。"), "set_flags": []}, action="我在紙條上写东风。")
        self.assertEqual(turn.mended_chars, 1)
        self.assertIn("寫著「东风」", turn.text)

    def test_a_passage_in_the_other_writing_is_still_written_again(self):
        turn, model = play({**reply(SIMPLIFIED), "set_flags": []}, {**reply(), "set_flags": []})
        self.assertEqual((turn.retries, len(model.asked), turn.mended_chars), (("bad_output_simplified",), 2, 0))


if __name__ == "__main__":
    unittest.main()
