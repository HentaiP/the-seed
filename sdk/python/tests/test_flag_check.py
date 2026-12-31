#!/usr/bin/env python3
"""Offline tests for the second look at a flag before a turn establishes it (`Session.check_flags`, `theseed.session.flagcheck`):
when it is taken, what it is told, what its answer does to the turn, and what is told of a step that was not done.

    python sdk/python/tests/test_flag_check.py
"""

from __future__ import annotations

import contextlib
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

from test_session_memory import ASK, FERRY, MEET, RELIGHT, ZONE, plan, scene  # noqa: E402
from theseed.llm import FakeDecision, FakeText, ModelSet, NoRoom  # noqa: E402
from theseed.memory import InMemoryStore, TierPolicy  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.gate import _MEMORY_BEAT, MEMORY_BEAT, OWN_BEAT, OWN_INTENT, UNDONE_BEAT, undone_beat  # noqa: E402
from theseed.session.flagcheck import BEFORE_CHARS, INSTRUCTIONS, NOT_YET, QUEST_CHARS, SURE, condition_of, did_it, turns_before, unjudged  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.world import World  # noqa: E402

LINE, FLAG = "我帶燈油去淺灘把燈點亮。", "mw_shallows_relit"
TRIGGER = "玩家帶燈油到蘆葦淺灘，重新點亮熄掉的燈籠"
AGAIN = plan("玩家在淺灘蹲下來看燈芯", [])
DONE, NOT = {"undone": False, "done": False}, {"undone": True, "done": False}
UNDONE = undone_beat(f"「{TRIGGER}」")
SCENE = scene("你蹲在淺灘邊，燈芯還是黑的。", [])


class Broken(FakeDecision):
    """A Decision that raises, or answers with whatever it is given."""

    def __init__(self, answer):
        super().__init__()
        self.answer = answer

    def evaluate(self, state, questions):
        self.calls.append(state)
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


def play(script, decision, *, check=True, line=LINE, minute=25, attempts=2, memory=None, before=()):
    """(the session, the turn, the text model): the lines `before` played first, unchecked."""
    text = FakeText(script)
    s = Session(World(ZONE, seed=7, start_minute=minute), ModelSet(text=text, decision=decision), memory=memory, minutes_per_turn=10, attempts=attempts)
    for earlier in before:
        assert s.act(earlier).committed
    s.check_flags = check
    return s, s.act(line), text


class SecondLookTests(unittest.TestCase):
    def test_a_yes_establishes_the_flag_with_one_question_and_no_other_call(self):
        decision = FakeDecision(DONE)
        s, turn, text = play(RELIGHT, decision)
        self.assertEqual((turn.flags_set, turn.retries, len(text.calls), len(decision.calls)), ((FLAG,), (), 2, 1))
        (asked,) = decision.calls
        self.assertEqual(asked["state"], {"旗標": FLAG, "條件": TRIGGER, "前面的回合": [], "玩家這一回合寫的": LINE})
        self.assertEqual(asked["questions"], {"undone": {"type": "yes_no", "instructions": INSTRUCTIONS, "criteria": {}}})

    def test_a_no_costs_the_flag_and_neither_the_turn_nor_a_call(self):
        """No plan is made again: the text kept for the narration is the narration's (`play_pace`), whatever is left of the attempts."""
        for attempts in (1, 2):
            with self.subTest(attempts):
                s, turn, text = play([RELIGHT[0], SCENE], FakeDecision(NOT), attempts=attempts)
                self.assertEqual((turn.committed, turn.flags_set, turn.retries, turn.flag_doubt, s.world.flags, len(text.calls)),
                                 (True, (), (), "plan_flag_unmet", set(), 2))
                self.assertTrue(any("玩家這一回合沒有做到" in note for note in turn.notes))

    def test_a_step_that_was_not_done_is_told_as_not_done_and_never_as_it_was_planned(self):
        """The plan has the lanterns lit. Neither the writer, nor the planner's history, nor what is remembered is given a word of that."""
        planned, line, driven = "火光逼得水獸退回水裡，再也不敢上岸", "我照她說的，用火光把牠逼回去。", "mw_beast_driven_off"
        beast = [plan(planned, ["小芮"], [driven]), scene("火把劈啪作響，水面還在晃。", ["小芮"], [("小芮", "牠還在看你。")])]
        for decision in (FakeDecision(NOT), Broken(TimeoutError()), None):
            with self.subTest(repr(decision)):
                store, text = InMemoryStore(policy=TierPolicy({FERRY: "COMPANION"})), FakeText(RELIGHT + MEET + ASK + beast)
                s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=decision), memory=store, minutes_per_turn=10)
                for earlier in (LINE, "小芮，你今天要撐船嗎？", "燈籠線是哪裡被撞熄的？"):
                    self.assertTrue(s.act(earlier).committed)
                self.assertEqual(s.advance(20), [])
                s.check_flags = True
                self.assertEqual((s.act(line).flags_set, s.world.flags), ((), {FLAG}))
                request = text.calls[-1]["messages"][-1]["content"]
                told, undone = json.loads(request.rsplit("\n", 1)[-1]), undone_beat(f"「{s.world.trigger_of(driven)}」")
                self.assertEqual((told["player_intent"], told["beat"], told["set_flags"], told["progress"]), (OWN_INTENT, undone, [], "日常互動"))
                self.assertIn("這一回合還沒有完成", undone)
                kept = [event.text for event in store.events(FERRY)]
                self.assertIn(line, "".join(kept))                                                 # (the turn is remembered, as it was told)
                self.assertNotIn(UNDONE_BEAT, "".join(kept))
                self.assertNotIn(planned, json.dumps([request, s.planner_history, s.planner_recent, s.last_outcome, s.history, kept], ensure_ascii=False))
                self.assertEqual(json.loads(s.planner_history[-1]["content"])["beat"], undone)

    def test_whoever_is_asked_to_remember_in_such_a_turn_does_and_the_step_is_still_not_done(self):
        s = Session(World(ZONE, seed=7, start_minute=25), None)
        s._stead = UNDONE
        told = s._told_plan({**RELIGHT[0]["reply"], "from_memory": ["小芮"], "set_flags": []})
        self.assertEqual(told["beat"], MEMORY_BEAT + UNDONE)

    def test_nothing_is_said_of_which_step_it_was_where_that_is_not_to_be_told(self):
        with mock.patch("theseed.session.engine.flags_withheld", lambda world: {FLAG}):
            s, turn, text = play([RELIGHT[0], SCENE], FakeDecision(NOT))
        said = json.loads(text.calls[1]["messages"][-1]["content"].rsplit("\n", 1)[-1])["beat"]
        self.assertEqual(said, undone_beat())

    def test_a_step_without_a_trigger_is_told_by_the_name_of_its_quest(self):
        s = Session(World(ZONE, seed=7), None)
        title = next(q.title for q in s.world.zone.quests if FLAG in q.flags)
        with mock.patch.object(World, "written_trigger", lambda self, flag: ""):
            self.assertEqual(s._undone_stead(FLAG), undone_beat(f"《{title}》要他做的那一步"))

    def test_without_an_answer_no_flag_is_established_and_the_turn_goes_on(self):
        for answer in (TimeoutError("late"), ConnectionError(), ValueError("x"), {"status": "error", "answers": {}}, {"status": "not_configured", "answers": {}},
                       {"status": "selected", "answers": {}}, {"status": "selected", "answers": {"undone": {"yes": None}}}, {"status": "selected", "answers": {"undone": {"yes": "true"}}},
                       {"status": "selected", "answers": {"undone": True}}, {"status": "selected", "answers": None},
                       {"status": "selected", "answers": [True]}, None, [], "yes"):
            with self.subTest(repr(answer)):
                s, turn, text = play([RELIGHT[0], SCENE], Broken(answer))
                self.assertEqual((turn.committed, turn.flags_set, turn.retries, turn.unconfirmed, turn.flag_doubt), (True, (), (), True, "plan_flag_unchecked"))
        s, turn, text = play([RELIGHT[0], SCENE], None)                                           # no such model at all
        self.assertEqual((turn.committed, turn.flags_set, turn.flag_doubt), (True, (), "plan_flag_unchecked"))
        text = FakeText([RELIGHT[0], SCENE])
        s = Session(World(ZONE, seed=7, start_minute=25), text)                                   # a text model alone, no ModelSet
        s.check_flags = True
        self.assertEqual((s.act(LINE).flags_set, s.turn), ((), 1))

    def test_a_turn_that_proposes_none_is_asked_of_nobody_and_is_the_same_to_the_byte(self):
        sent = []
        for check in (False, True):
            decision = FakeDecision(NOT)
            s, turn, text = play([AGAIN, SCENE], decision, check=check)
            self.assertEqual((turn.committed, decision.calls), (True, []))
            sent.append((text.calls, turn, s.history))
        self.assertEqual(*sent)

    def test_a_host_that_does_not_want_it_is_never_asked(self):
        decision = FakeDecision(NOT)
        s, turn, text = play(RELIGHT, decision, check=False)
        self.assertEqual((turn.flags_set, decision.calls), ((FLAG,), []))
        self.assertFalse(Session(World(ZONE), None).check_flags)

    def test_a_flag_the_rules_refuse_is_not_asked_of(self):
        for proposed in (["mw_beast_slain"], ["no_such_flag"], [FLAG, "mw_beast_slain"]):          # no prerequisite, undeclared, two at once
            with self.subTest(proposed):
                decision = FakeDecision(DONE)
                s, turn, text = play([plan("x", [], proposed), AGAIN, SCENE], decision)
                self.assertEqual((turn.committed, turn.flags_set, turn.retries), (True, (), ("plan_flag",)))
                self.assertNotIn("undone", [name for call in decision.calls for name in call["questions"]])

    def test_a_plan_that_is_made_again_for_its_shape_is_asked_of_when_it_is_sound(self):
        decision = FakeDecision(DONE)
        broken = {"reply": {**RELIGHT[0]["reply"], "beat": ""}}
        s, turn, text = play([broken, *RELIGHT], decision)
        self.assertEqual((turn.flags_set, len(decision.calls)), ((FLAG,), 1))


class RefusedByTheRulesTests(unittest.TestCase):
    """A flag the rules refuse, where the host wants flags looked at: a plan that goes on without it is not told in words that have the
    thing done."""

    SLAIN = plan("玩家一劍刺穿水獸，水獸沉進水裡不再動了", [], ["mw_beast_slain"])

    def told(self, script, *, flags=(), attempts=2, line="我衝過去把水獸殺了。", check=True):
        text, decision = FakeText(script), FakeDecision(DONE)
        s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=decision), attempts=attempts)
        s.check_flags = check
        s.world.flags |= set(flags)
        turn = s.act(line)
        self.assertEqual((turn.committed, turn.flags_set, turn.flag_doubt, turn.unconfirmed), (True, (), None, False), turn.notes)
        self.assertNotIn("undone", [name for call in decision.calls for name in call["questions"]])     # (the rules said it: nobody is asked)
        request = text.calls[-1]["messages"][-1]["content"]
        return json.loads(request.rsplit("\n", 1)[-1]), json.dumps([request, s.planner_history, s.planner_recent, s.last_plan], ensure_ascii=False)

    def test_when_nothing_better_comes_the_first_goes_on_without_its_words(self):
        bad = {"reply": {**self.SLAIN["reply"], "beat": ""}}
        stranger = {"reply": {**AGAIN["reply"], "on_stage": ["路人甲"]}}
        for name, script, attempts in (("the only attempt", [self.SLAIN], 1), ("a second out of shape", [self.SLAIN, bad], 2),
                                       ("a second with a stranger", [self.SLAIN, stranger], 2), ("refused again", [self.SLAIN, self.SLAIN], 2),
                                       ("a legal one the second time", [self.SLAIN, plan("水獸死了，燈也亮了", [], [FLAG])], 2),
                                       ("two at once", [plan("水獸死了，燈也亮了", [], [FLAG, "mw_beast_slain"]), bad], 2),
                                       ("an undeclared one", [plan("水獸死了", [], ["no_such_flag"]), bad], 2)):
            with self.subTest(name):
                told, everywhere = self.told([*script, SCENE], attempts=attempts)
                self.assertEqual((told["player_intent"], told["beat"], told["progress"], told["set_flags"]), (OWN_INTENT, undone_beat(), "日常互動", []))
                for planned in ("刺穿水獸", "水獸死了", "燈也亮了"):
                    self.assertNotIn(planned, everywhere)

    def test_a_plan_kept_for_want_of_room_goes_on_without_its_words_too(self):
        """No second plan is waited for where there is no room for it now (`NoRoom`): the first goes on, as when a second is no better."""
        class Full(FakeText):
            def chat_json(self, messages, schema, name, temperature=None):
                if name == "turn_plan" and any(call["name"] == name for call in self.calls):
                    raise NoRoom("no room")
                return super().chat_json(messages, schema, name, temperature)
        for check, beat in ((True, undone_beat()), (False, self.SLAIN["reply"]["beat"])):
            text = Full([self.SLAIN, SCENE])
            s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=FakeDecision(DONE)))
            s.check_flags = check
            turn = s.act("我衝過去把水獸殺了。")
            self.assertEqual((turn.committed, turn.flags_set, turn.retries), (True, (), ()), turn.notes)
            self.assertEqual(json.loads(text.calls[-1]["messages"][-1]["content"].rsplit("\n", 1)[-1])["beat"], beat)

    def test_a_plan_made_again_that_proposes_none_is_told_in_its_own_words(self):
        told, _ = self.told([self.SLAIN, AGAIN, SCENE])
        self.assertEqual((told["beat"], told["progress"]), (AGAIN["reply"]["beat"], AGAIN["reply"]["progress"]))

    def test_a_host_that_does_not_want_it_has_every_request_as_it_was(self):
        for script in ([self.SLAIN, self.SLAIN, SCENE], [self.SLAIN, {"reply": {**self.SLAIN["reply"], "beat": ""}}, SCENE]):
            told, _ = self.told(script, check=False)
            self.assertEqual(told, {**self.SLAIN["reply"], "set_flags": []})

    def test_what_is_done_already_is_not_said_to_be_undone(self):
        told, everywhere = self.told([RELIGHT[0], RELIGHT[0], SCENE], flags=[FLAG], line=LINE)
        self.assertEqual((told["beat"], told["progress"]), (OWN_BEAT, RELIGHT[0]["reply"]["progress"]))
        self.assertNotIn(RELIGHT[0]["reply"]["beat"], everywhere)

    def test_nothing_is_left_of_it_in_the_next_turn(self):
        text = FakeText([self.SLAIN, self.SLAIN, SCENE, AGAIN, scene("水面很平，蘆葦在晃。", [])])
        s = Session(World(ZONE, seed=7, start_minute=25), text)
        s.check_flags = True
        self.assertTrue(s.act("我衝過去把水獸殺了。").committed)
        self.assertTrue(s.act("我蹲下來。").committed)
        self.assertIn(AGAIN["reply"]["beat"], text.calls[-1]["messages"][-1]["content"].rsplit("\n", 1)[-1])


class UnconfirmedTests(unittest.TestCase):
    """`TurnResult.unconfirmed`: a step nobody could confirm, which the player may be told does not count yet."""

    def test_only_a_step_that_could_not_be_looked_at_is_unconfirmed_and_only_in_its_own_turn(self):
        for answer, unconfirmed in ((True, False), (False, False), (None, True)):
            with self.subTest(answer):
                decision = FakeDecision({"undone": not answer, "done": False}) if answer is not None else Broken(TimeoutError())
                s, turn, text = play([RELIGHT[0], SCENE, AGAIN, scene("水面很平。", [])], decision)
                self.assertEqual((turn.committed, turn.unconfirmed), (True, unconfirmed))
                self.assertFalse(s.act("我站起來。").unconfirmed)

    def test_nothing_is_said_of_a_step_of_a_quest_that_is_not_to_be_told_of(self):
        with mock.patch("theseed.session.engine.flags_withheld", lambda world: {FLAG}):
            s, turn, text = play([RELIGHT[0], SCENE], Broken(TimeoutError()))
        self.assertEqual((turn.committed, turn.flags_set, turn.unconfirmed), (True, (), False))
        self.assertEqual(turn.flag_doubt, "plan_flag_unchecked")                                  # (the host's log has it)

    def test_a_shared_world_hands_it_on(self):
        world = SharedWorld.create({"zone-001": ZONE}, start_minute=25)
        world.add_player("p1", "阿石", "zone-001")
        turn = world.act("p1", LINE, ModelSet(text=FakeText([RELIGHT[0], SCENE]), decision=Broken(TimeoutError())), check_flags=True)
        self.assertEqual((turn.committed, turn.unconfirmed, turn.flag_doubt), (True, True, "plan_flag_unchecked"))

    def test_the_look_is_asked_of_the_model_a_host_gives_for_what_cannot_be_done_without(self):
        class Sparing(FakeDecision):
            def for_need(self):
                return waiting
        waiting, sparing = FakeDecision(DONE), Sparing(NOT)
        s, turn, text = play(RELIGHT, sparing)
        self.assertEqual((turn.flags_set, len(waiting.calls), sparing.calls), ((FLAG,), 1, []))


class WhatItIsToldTests(unittest.TestCase):
    def test_sections_naming_the_flag_share_the_quest_budget(self):
        body = "\n".join(f"## 步驟 {i}\n寫入 {FLAG}。\n" + "走到港邊" * 195 for i in range(5))
        with self.quest_says(body) as (world, quest):
            (told,) = condition_of(world, FLAG)["任務"]
            self.assertIn(FLAG, told["提到這個旗標的地方"])
            self.assertLessEqual(sum(map(len, told.values())) - len(quest.title), QUEST_CHARS)

    def test_the_two_turns_before_come_from_the_planners_own_history(self):
        """Nothing a writer wrote and no memory: where NPCs have personas or keep memory, the plans of those turns."""
        decision = FakeDecision(DONE)
        store = InMemoryStore(policy=TierPolicy({FERRY: "COMPANION"}))
        beast = [plan("火光逼得水獸退回水裡", [], ["mw_beast_driven_off"]), scene("水面合上了。", [])]
        text = FakeText(RELIGHT + MEET + ASK + beast)
        s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=decision), memory=store, minutes_per_turn=10)
        for line in (LINE, "小芮，你今天要撐船嗎？", "燈籠線是哪裡被撞熄的？"):
            self.assertTrue(s.act(line).committed)
        self.assertEqual(s.advance(20), [])
        s.check_flags = True
        self.assertEqual(s.act("我照她說的，用火光把牠逼回去。").flags_set, ("mw_beast_driven_off",))
        state = decision.calls[-1]["state"]
        self.assertEqual(state["前面的回合"], [{"玩家寫": "小芮，你今天要撐船嗎？", "接著": MEET[0]["reply"]["beat"]},
                                              {"玩家寫": "燈籠線是哪裡被撞熄的？", "接著": ASK[0]["reply"]["beat"]}])
        told = json.dumps(state, ensure_ascii=False)
        for kept in ("你要看撞痕", "霧還沒起", "火光逼得水獸退回水裡", "memory", "persona"):          # her words, the prose, this turn's plan
            self.assertNotIn(kept, told)

    def test_of_the_engines_other_words_nothing_is_told_as_what_happened(self):
        for beat, then in ((OWN_BEAT, ""), (MEMORY_BEAT, ""), (MEMORY_BEAT + UNDONE, NOT_YET), (_MEMORY_BEAT, ""), (_MEMORY_BEAT + UNDONE, NOT_YET), (undone_beat(), NOT_YET), ("燈亮了", "燈亮了")):
            with self.subTest(beat[:12]):
                said = [{"role": "system", "content": ""}, {"role": "user", "content": "a"}, {"role": "assistant", "content": json.dumps({"beat": beat})},
                        {"role": "user", "content": "b"}]
                self.assertEqual(turns_before(said), [{"玩家寫": "a", "接著": then}])

    def test_what_is_long_is_cut_and_what_is_no_plan_is_taken_as_it_is(self):
        said = [{"role": "system", "content": "rules"}, {"role": "user", "content": "a" * 999}, {"role": "assistant", "content": "x" + "b" * 999},
                {"role": "user", "content": "now"}]
        self.assertEqual(turns_before(said), [{"玩家寫": "a" * BEFORE_CHARS, "接著": "b" * BEFORE_CHARS}])
        self.assertEqual(turns_before([said[0], said[-1]]), [])

    @contextlib.contextmanager
    def quest_says(self, body, trigger=None):
        """A world the quest of FLAG says `body` in, its rule without a trigger (or with `trigger`)."""
        world = World(ZONE, seed=7)
        quest = next(q for q in world.zone.quests if FLAG in q.flags)
        kept, was = quest.rules[FLAG].pop("trigger"), quest.body
        quest.body = body
        try:
            yield world, quest
        finally:
            quest.body, quest.rules[FLAG]["trigger"] = was, kept

    def test_a_flag_without_a_trigger_is_told_by_its_quest_what_is_to_be_done_first(self):
        """The line that names the flag says when it is written, not what brings it about: the steps go along ("the stuck gate")."""
        steps = "- **流程**：滑塊謎題 → 發現機關被異物卡住 → 清理並校準 → 門打開。"
        with self.quest_says(f"# 卡住的門\n<!-- 給維護者的話 -->\n- **背景**：倉庫的門打不開。\n{steps}\n- **旗標**：`{FLAG}`（任務完成時寫入）") as (world, quest):
            (told,) = condition_of(world, FLAG)["任務"]
            self.assertEqual(told["任務"], quest.title)
            self.assertIn(steps, told["提到這個旗標的地方"])
            self.assertNotIn("給維護者的話", json.dumps(told, ensure_ascii=False))
        with self.quest_says(f"# 門\n\n## 開場\n{'風聲。' * 2000}\n\n## 步驟\n{steps}\n\n## 獎勵\n寫入 `{FLAG}`。") as (world, quest):
            (told,) = condition_of(world, FLAG)["任務"]                                              # the steps, before what is only told
            self.assertEqual(told["提到這個旗標的地方"], f"## 獎勵\n寫入 `{FLAG}`。")
            self.assertIn(steps, told["任務內容"])
            self.assertLessEqual(sum(map(len, told.values())), QUEST_CHARS + len(quest.title) + 9)              # (and what is between the parts)
        with self.quest_says(f"{FLAG}：" + "長" * 9999) as (world, quest):
            self.assertLessEqual(len(json.dumps(condition_of(world, FLAG), ensure_ascii=False)), QUEST_CHARS + 200)
        world = World(ZONE, seed=7)
        self.assertEqual(condition_of(world, FLAG), {"旗標": FLAG, "條件": TRIGGER})
        self.assertEqual(condition_of(world, "no_such_flag"), {})

    def test_a_flag_nobody_wrote_enough_of_goes_by_the_rules_and_is_asked_of_nobody(self):
        """Looked at, it could only ever be refused, and its quest would stand still for good."""
        with self.quest_says(f"# 門\n- 旗標：`{FLAG}`（完成時寫入）") as (world, quest):
            self.assertEqual(condition_of(world, FLAG), {})
            self.assertEqual(unjudged(world), [FLAG])
            with mock.patch.object(World, "rule_ok", lambda self, flag, *a, **k: True):
                decision = FakeDecision(NOT)
                s, turn, text = play(RELIGHT, decision)
            self.assertEqual((turn.flags_set, decision.calls, turn.flag_doubt), ((FLAG,), [], None))
        self.assertEqual(unjudged(World(ZONE, seed=7)), [])

    def test_only_a_model_that_is_sure_of_a_no_stops_a_step(self):
        for sure, met in ((0.99, False), (SURE, False), (SURE - 0.01, True), (0.5, True), (None, False)):
            with self.subTest(sure):
                self.assertIs(did_it(FakeDecision({"undone": {"yes": True, "probability": sure}}), {}), met)
        self.assertIs(did_it(FakeDecision({"undone": {"yes": False, "probability": 0.1}}), {}), True)

    def test_the_engines_own_words_are_not_told_as_what_happened(self):
        """After a step that was not done the plan that is kept says how to write that turn: no account of it. What
        is told is that the step was not done: "once more", of a line that did not do it, is then no more than that line."""
        decision = FakeDecision(NOT)
        text = FakeText([RELIGHT[0], SCENE, *RELIGHT])
        s = Session(World(ZONE, seed=7, start_minute=25), ModelSet(text=text, decision=decision), memory=InMemoryStore(policy=TierPolicy({FERRY: "COMPANION"})),
                    minutes_per_turn=10)
        s.check_flags = True
        self.assertEqual(s.act(LINE).flags_set, ())
        decision.script = DONE
        s.act("我再試一次。")
        self.assertEqual(decision.calls[-1]["state"]["前面的回合"], [{"玩家寫": LINE, "接著": NOT_YET}])

    def test_a_trigger_that_names_somebody_too_soon_is_judged_and_told_to_nobody_else(self):
        """No request says it (`World.trigger_of`). Were it not to be had here either, the flag by which they appear could never be."""
        rule = World(ZONE, seed=7).rules[FLAG]
        kept, rule["trigger"] = rule["trigger"], "玩家重新點亮淺灘的燈籠，讓小芮敢再出船"
        try:
            decision = FakeDecision(DONE)
            s, turn, text = play(RELIGHT, decision)
            self.assertEqual((turn.flags_set, decision.calls[0]["state"]["條件"]), ((FLAG,), rule["trigger"]))
            self.assertNotIn("小芮", json.dumps([call["messages"] for call in text.calls], ensure_ascii=False))
        finally:
            rule["trigger"] = kept


class SharedWorldTests(unittest.TestCase):
    def test_a_shared_world_asks_where_its_host_says_so(self):
        for check, answer, flags, asked in ((False, False, (FLAG,), 0), (True, True, (FLAG,), 1), (True, False, (), 2)):
            with self.subTest(check=check, answer=answer):
                decision = FakeDecision({"undone": not answer, "done": False})
                world = SharedWorld.create({"zone-001": ZONE}, start_minute=25)
                world.add_player("p1", "阿石", "zone-001")
                turn = world.act("p1", LINE, ModelSet(text=FakeText([RELIGHT[0], SCENE]), decision=decision),
                                 **({"check_flags": True} if check else {}))
                self.assertEqual((turn.committed, turn.flags_set, len(decision.calls)), (True, flags, asked))


if __name__ == "__main__":
    unittest.main()
