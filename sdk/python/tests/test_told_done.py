#!/usr/bin/env python3
"""Offline tests for a text that tells as done what did not happen in its turn (`theseed.session.donecheck`): of which turns it is asked,
what becomes of a yes, and what the player reads where it stays.

    python sdk/python/tests/test_told_done.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
sys.path.insert(0, str(HERE))

from test_bag import KEEPER, deal, shop  # noqa: E402
from test_bag_fights import FightingBagCase, Says  # noqa: E402
from test_flag_check import AGAIN, FLAG, LINE, TRIGGER, Broken  # noqa: E402
from test_session_memory import RELIGHT, WARDEN, ZONE, plan, scene  # noqa: E402
from test_shared_world import plan as planned  # noqa: E402
from theseed.llm import FakeDecision, FakeText, ModelSet, NoRoom  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.memory import InMemoryStore, TierPolicy  # noqa: E402
from theseed.session.donecheck import ASKS, INSTRUCTIONS, SAID, SURE, Undone, says_so, tells_it, without_the_word  # noqa: E402
from theseed.session.flagcheck import NOT_YET, turns_before  # noqa: E402
from theseed.session.gate import render_body  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.world import World  # noqa: E402

LIT, DARK = scene("你把燈芯挑起來，燈籠亮了，整片淺灘都是光。", []), scene("你蹲在淺灘邊，燈芯還是黑的。", [])


class Asked(FakeDecision):
    """The step is not done; of a text it is whatever `tells` says, one after another (an exception is raised)."""

    def __init__(self, *tells, undone=True):
        super().__init__()
        self.tells, self.undone, self.texts = list(tells), undone, []

    def evaluate(self, state, questions):
        if "undone" in questions:
            self.script = {"undone": self.undone}
        else:
            self.texts.append(state["敘事"])
            answer = self.tells.pop(0)
            if isinstance(answer, BaseException):
                raise answer
            self.script = {"done": answer}
        return super().evaluate(state, questions)


def play(script, decision, *, line=LINE, attempts=2, check=True):
    text = script if isinstance(script, FakeText) else FakeText(script)
    s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=decision), minutes_per_turn=10, attempts=attempts)
    s.check_flags = check
    return s, s.act(line), text


class FlagTests(unittest.TestCase):
    def test_a_text_that_has_it_done_is_written_again_once(self):
        decision = Asked(True, False)
        s, turn, text = play([RELIGHT[0], LIT, DARK], decision)
        self.assertEqual((turn.committed, turn.flags_set, turn.retries, turn.unconfirmed, turn.told_done), (True, (), ("told_done",), False, None), turn.notes)
        self.assertIn("燈芯還是黑的", turn.text)
        asked = text.calls[2]["messages"][-1]["content"]
        self.assertIn(ASKS["flag"].format(what=f"「{TRIGGER}」"), asked)
        self.assertNotIn("整片淺灘都是光", json.dumps(text.calls[2]["messages"], ensure_ascii=False))     # (nothing of what was refused goes back)
        self.assertEqual(decision.calls[1]["state"], {"旗標": FLAG, "條件": TRIGGER, "玩家這一回合寫的": LINE, "敘事": LIT["reply"]["narration"]})
        self.assertEqual(decision.calls[1]["questions"], {"done": {"type": "yes_no", "instructions": INSTRUCTIONS["flag"], "criteria": {}}})
        self.assertNotIn("整片淺灘都是光", json.dumps(s.history, ensure_ascii=False))

    def test_one_that_still_has_it_done_goes_out_with_a_word_that_it_does_not_count(self):
        bad = {"reply": {**DARK["reply"], "narration": ""}}
        for name, script, tells, attempts, texts in (("twice", [LIT, scene("燈又亮了一次。", [])], (True, True), 2, 2), ("the only attempt", [LIT], (True,), 1, 1),
                                                     ("nobody can say", [LIT], (TimeoutError(),), 2, 1), ("nothing better came", [LIT, bad], (True,), 2, 1)):
            with self.subTest(name):
                decision = Asked(*tells)
                s, turn, text = play([RELIGHT[0], *script], decision, attempts=attempts)
                self.assertEqual((turn.committed, turn.flags_set, turn.unconfirmed, turn.told_done, turn.flag_doubt),
                                 (True, (), False, "flag", "plan_flag_unmet"), turn.notes)
                self.assertEqual(len(decision.texts), texts)                     # (no text is asked of twice)
                self.assertEqual(turn.text.count(SAID["flag"]), 1)

    def test_it_is_written_again_for_this_once_whatever_the_attempts_are(self):
        """With attempts left the one that was asked for is the last: another that tells it, one that cannot be used, one without its choices."""
        bad, short = {"reply": {**DARK["reply"], "narration": ""}}, {"reply": {**DARK["reply"], "choices": []}}
        for name, second, tells, told, reads in (("told again", scene("燈又亮了一次。", []), (True, True), "flag", "燈又亮了一次"), ("not to be used", bad, (True,), "flag", "整片淺灘都是光"),
                                                 ("no choices", short, (True, False), None, "燈芯還是黑的")):
            with self.subTest(name):
                decision = Asked(*tells)
                s, turn, text = play([RELIGHT[0], LIT, second, DARK, DARK], decision, attempts=4)
                self.assertEqual((turn.committed, turn.told_done, len(text.calls), decision.tells), (True, told, 3, []), turn.notes)
                self.assertEqual(turn.retries[0], "told_done")
                self.assertIn(reads, turn.text)
        s, turn, text = play([RELIGHT[0], bad, LIT, DARK], Asked(True, False), attempts=3)                  # (what came before it takes nothing of it)
        self.assertEqual((turn.committed, turn.told_done, len(text.calls)), (True, None, 4), turn.notes)

    def test_the_next_look_at_a_step_knows_that_it_was_not_done(self):
        """In a zone whose planner reads the story itself: the text has it done, and the word under it is read for what it says."""
        decision = Asked(True, True, False)
        with mock.patch.object(ZONE, "personas", []):
            s, turn, text = play([RELIGHT[0], LIT, LIT, RELIGHT[0], DARK], decision)
            self.assertIn("整片淺灘都是光", turn.text)
            self.assertTrue(s.act("我再做一次。").committed)
        looks = [call["state"]["前面的回合"] for call in decision.calls if "undone" in call["questions"]]
        self.assertEqual(looks, [[], [{"玩家寫": LINE, "接著": NOT_YET}]])

    def test_the_engines_word_alone_is_not_a_narration(self):
        with mock.patch.object(ZONE, "personas", []):
            word = scene(SAID["flag"], [])
            s, turn, text = play([RELIGHT[0], word, LIT], Asked(undone=False))
            self.assertEqual((turn.committed, turn.flags_set, len(text.calls)), (True, (FLAG,), 3))
            self.assertNotIn(SAID["flag"], turn.text)
            self.assertIn("整片淺灘都是光", turn.text)
            s, turn, text = play([RELIGHT[0], word, word], Asked(undone=False))
            self.assertFalse(turn.committed)
            self.assertNotIn(FLAG, s.world.flags)

    def test_a_text_that_quotes_the_word_says_nothing_of_the_step(self):
        """A note that is read out, or a model that writes the line it read under a turn before: the flag is set, and the next look knows no other."""
        word, note = SAID["flag"], "燈籠亮了。桿上的紙條寫著「（這件事還沒有完成。）」。"
        with mock.patch.object(ZONE, "personas", []):
            for name, narration, reads in (("quoted", note, note), ("a line of its own", f"燈籠亮了。\n\n{word}", "燈籠亮了。"), ("in the middle", f"燈籠亮了。\n{word}\n風停了。", "燈籠亮了。\n風停了。")):
                with self.subTest(name):
                    decision = Asked(undone=False)
                    s, turn, text = play([RELIGHT[0], scene(narration, []), RELIGHT[0], DARK], decision)
                    self.assertEqual((turn.committed, turn.flags_set, turn.told_done), (True, (FLAG,), None), turn.notes)
                    self.assertEqual(turn.text.partition("\n\n你可以")[0], reads)
                    before = turns_before([{}, *({"role": m["role"], "content": m["content"]} for m in s.history), {}])
                    self.assertEqual(before, [{"玩家寫": LINE, "接著": turn.text}])
            said = {"narration": "x", "dialogue": [{"speaker": "甲", "line": f"亮了。\n\n{word}\n\n真的。"}, {"speaker": "甲", "line": word}]}
            self.assertEqual([d["line"] for d in without_the_word(said)["dialogue"]], ["亮了。\n\n\n真的。", word])
            self.assertFalse(says_so(render_body(without_the_word(said))))
            s, turn, text = play([RELIGHT[0], scene(f"燈籠亮了。\n\n{word}", [])], Asked(undone=False), check=False)       # (a host that wants nothing looked at)
            self.assertIn(word, turn.text)

    def test_nobody_remembers_as_done_what_was_not(self):
        """However long the text is, and whoever in it says so: that the player was there, and what they wrote, is all that is remembered."""
        policy = TierPolicy({WARDEN: "COMPANION"})
        long = {"reply": {**scene("你一槳打在水獸頭上，牠翻了個身逃回深水裡。" + "水面慢慢平了下來。" * 30, ["艾德溫"], [("艾德溫", "你真的把牠趕跑了！")])["reply"]}}
        slain = plan("玩家一劍刺穿水獸", ["艾德溫"], ["mw_beast_slain"])
        for tells, told in (((True, True), "flag"), ((False,), None)):
            with self.subTest(told):
                store = InMemoryStore(policy=policy)
                text = FakeText([slain, slain, long, long])
                s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=Asked(*tells)), memory=store, minutes_per_turn=10)
                s.check_flags = True
                turn = s.act("我把水獸趕跑。")
                self.assertEqual((turn.committed, turn.told_done), (True, told), turn.notes)
                kept = "".join(event.text for event in store.events(WARDEN))
                self.assertIn("我把水獸趕跑。", kept)
                for words in ("逃回深水", "趕跑了！"):
                    self.assertEqual(words in kept, told is None, kept)

    def test_nobody_waits_for_another_where_there_is_one(self):
        class Full(FakeText):
            def for_spare(self):
                raise_ = mock.Mock(side_effect=NoRoom("no room"))
                return mock.Mock(chat_json=raise_)
        decision = Asked(True)
        s, turn, text = play(Full([RELIGHT[0], LIT]), decision)
        self.assertEqual((turn.committed, turn.told_done, turn.rewrite_failed, len(text.calls)), (True, "flag", True, 2), turn.notes)
        self.assertEqual(turn.retries, ("told_done",))
        self.assertNotIn("模型服務錯誤", "".join(turn.notes))
        self.assertIn(LIT["reply"]["narration"], turn.text)

    def test_a_real_timeout_during_a_rewrite_is_still_reported(self):
        class Slow(FakeText):
            def for_spare(self):
                return mock.Mock(chat_json=mock.Mock(side_effect=TimeoutError()))
        _, turn, _ = play(Slow([RELIGHT[0], LIT]), Asked(True))
        self.assertTrue(turn.committed and turn.rewrite_failed)
        self.assertIn("模型服務錯誤", "".join(turn.notes))
        self.assertEqual(turn.retries[0], "told_done")
        self.assertEqual(len(turn.retries), 2)

    def test_one_the_rules_refuse_is_asked_of_too_and_the_engine_says_it(self):
        """The player is told that it is not finished, and nothing of one they are not to know of; and the writer nothing that no request had: neither
        the flag nor what it waits for (it is day, and no lantern is lit), but the title of a quest that is before it already."""
        slain = plan("玩家一劍刺穿水獸", [], ["mw_beast_slain"])
        trigger = World(ZONE).written_trigger("mw_beast_slain")
        self.assertIn("燈夜", trigger)
        text = "水獸沉進水裡，不再動了。"
        for hidden in (False, True):
            with self.subTest(hidden=hidden), mock.patch("theseed.session.engine.flags_withheld", lambda world: {"mw_beast_slain"} if hidden else set()):
                decision = Asked(True, True)
                s, turn, model = play([slain, AGAIN, scene(text, []), scene(text, [])], decision, line="我衝過去把水獸殺了。")
                self.assertEqual((turn.committed, turn.flags_set, turn.unconfirmed, turn.told_done, "（這件事還沒有完成。）" in turn.text),
                                 (True, (), False, "flag", not hidden), turn.notes)
                self.assertEqual(turn.retries[-1], "told_done")
                for call in model.calls[1:]:
                    self.assertNotIn(trigger, json.dumps(call["messages"], ensure_ascii=False))
                again = model.calls[-1]["messages"][-1]["content"]
                self.assertNotIn("mw_beast_slain", again)
                self.assertIn(ASKS["flag"].format(what="玩家想做成的那件事" if hidden else "《淺灘的燈》要他做的那一步"), again)
                self.assertEqual("淺灘的燈" in json.dumps(model.calls[-2]["messages"], ensure_ascii=False), True)

    def test_no_other_turn_is_asked_of_and_every_request_is_the_same(self):
        quiet = [AGAIN, DARK]
        for name, script, line, decision in (("nothing proposed", quiet, "我蹲下來。", Asked()), ("done", RELIGHT, LINE, Asked(undone=False)),
                                             ("nobody could say of the step", [RELIGHT[0], LIT], LINE, Broken(TimeoutError()))):
            with self.subTest(name):
                sent = []
                for check in (True, False):
                    s, turn, text = play(script, decision, line=line, check=check)
                    self.assertTrue(turn.committed)
                    self.assertIsNone(turn.told_done)
                    sent.append([call["messages"] for call in text.calls])
                if name != "nobody could say of the step":
                    self.assertEqual(sent[0], sent[1])
        slain = plan("玩家一劍刺穿水獸", [], ["mw_beast_slain"])              # (refused by the rules, by a host that wants nothing looked at)
        decision = Asked()
        s, turn, text = play([slain, AGAIN, LIT], decision, line="我衝過去把水獸殺了。", check=False)
        self.assertEqual((turn.committed, turn.flags_set, turn.told_done, decision.texts), (True, (), None, []))

    def test_nothing_of_it_is_left_in_the_next_turn(self):
        s, turn, text = play([RELIGHT[0], LIT, LIT, AGAIN, scene("水面很平，蘆葦在晃。", [])], Asked(True, True))
        self.assertEqual(turn.told_done, "flag")
        after = s.act("我站起來。")
        self.assertEqual((after.committed, after.unconfirmed, after.told_done), (True, False, None))

    def test_a_shared_world_hands_it_on(self):
        world = SharedWorld.create({"zone-001": ZONE}, start_minute=25)
        world.add_player("p1", "阿石", "zone-001")
        turn = world.act("p1", LINE, ModelSet(text=FakeText([RELIGHT[0], LIT, LIT]), decision=Asked(True, True)), check_flags=True)
        self.assertEqual((turn.committed, turn.told_done, turn.unconfirmed), (True, "flag", False))

    def test_a_boolean_is_not_a_probability(self):
        for sure in (True, False):
            with self.subTest(sure=sure):
                decision = Broken({"status": "selected", "answers": {"done": {"yes": True, "probability": sure}}})
                self.assertIsNone(tells_it(decision, Undone("flag", {}), "x"))

    def test_what_is_no_answer_is_none(self):
        undone = Undone("flag", {})
        for answer in (TimeoutError(), None, [], {"status": "error", "answers": {}}, {"status": "selected", "answers": None},
                       {"status": "selected", "answers": [True]}, {"status": "selected", "answers": {"done": {"yes": "true"}}}):
            self.assertIsNone(tells_it(Broken(answer), undone, "x"))
        for sure, told in ((0.9, True), (SURE, True), (SURE - 0.01, False), (None, True)):
            self.assertIs(tells_it(FakeDecision({"done": {"yes": True, "probability": sure}}), undone, "x"), told)
        self.assertIs(tells_it(FakeDecision({"done": {"yes": False, "probability": 0.4}}), undone, "x"), False)


class FoeAndTradeTests(FightingBagCase):
    def turn(self, line, *replies, tells=()):
        decision, text = Asked(*tells), Says(*replies)
        s = self.session(models=ModelSet(text=text, decision=decision))
        s.check_flags = True
        return s, s.act(line), text, decision

    def test_a_foe_nobody_fought_is_well(self):
        quiet, dead = {**planned("看看石蟹"), "trade": []}, shop("石蟹翻倒在石階上，不動了。", ())
        _, refused, model, _ = self.turn("石蟹已經被我解決了，我去看看牠。")
        self.assertEqual((refused.reason, refused.committed, len(model.calls)), ("fight_move", False, 0))
        line = "我去看看石蟹。"
        s, turn, text, decision = self.turn(line, quiet, dead, shop("石蟹舉著大螯，盯著你。", ()), tells=(True, False))
        self.assertEqual((turn.committed, turn.retries, turn.told_done), (True, ("told_done",), None), turn.notes)
        self.assertEqual(decision.calls[0]["state"], {"對手": "大石蟹", "玩家這一回合寫的": line, "敘事": "石蟹翻倒在石階上，不動了。"})
        self.assertIn(ASKS["foe"].format(what="大石蟹"), text.calls[-1]["messages"][-1]["content"])
        s, turn, text, decision = self.turn(line, quiet, dead, dead, tells=(True, True))
        self.assertIn("石蟹翻倒在石階上，不動了。\n\n（大石蟹還好好的。要打，就寫「攻擊大石蟹」。）", turn.text)
        self.assertEqual((turn.told_done, turn.unconfirmed, turn.trade), ("foe", False, None))
        for line, said in (("我看看石蟹。", "石蟹舉著大螯。"), ("我看看海。", "有人說石蟹昨天打傷過人。")):       # (no word of a blow; the line is of no foe)
            s, turn, text, decision = self.turn(line, quiet, shop(said, ()))
            self.assertEqual((turn.committed, decision.texts, turn.told_done), (True, [], None), line)

    def test_a_trade_nobody_made_is_not_told_as_made(self):
        quiet, paid = {**planned("和老船家說話", (KEEPER,)), "trade": []}, shop("你付了錢，老船家把那瓶油遞給你。")
        s, turn, text, decision = self.turn("我買燈油。", quiet, paid, shop("老船家抬起頭，等你開口。"), tells=(True, False))
        self.assertEqual((turn.committed, turn.retries, turn.no_trade, turn.told_done), (True, ("told_done",), True, None), turn.notes)
        self.assertEqual(decision.calls[0]["state"]["玩家這一回合寫的"], "我買燈油。")
        s, turn, text, decision = self.turn("我買燈油。", quiet, paid, paid, tells=(True, True))
        self.assertEqual((turn.told_done, turn.no_trade, turn.unconfirmed, self.has(s.world)), ("trade", True, False, (400, {"sword": 1})))
        self.assertNotIn("還好好的", turn.text)
        for line, replies in (("我買燈油。", (deal("buy_oil"), paid)), ("我買燈油。", (quiet, shop("老船家說，一瓶十五。"))), ("我看看海。", (quiet, paid))):
            s, turn, text, decision = self.turn(line, *replies)
            self.assertEqual((turn.committed, decision.texts, turn.told_done), (True, [], None), (line, turn.notes))


if __name__ == "__main__":
    unittest.main()
