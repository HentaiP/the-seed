#!/usr/bin/env python3
"""Offline tests for the theseed.session API: Session, TurnResult and the preview (the engine's rules themselves are
covered by kernel/runtime's suites and the golden turns).

    python sdk/python/tests/test_session.py
"""

from __future__ import annotations

import re
import sys
import unittest
import urllib.error
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.llm import ModelSet, OpenAICompatible, UnconfiguredText  # noqa: E402
from theseed.pack import load_zone  # noqa: E402
from theseed.session import DISCARDED_TURN, SERVICE_UNAVAILABLE_TURN, Session, TurnResult  # noqa: E402
from theseed.world import World  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
PLAN = {"player_intent": "看看四周", "beat": "艾德溫在塔下補燈芯", "progress": "日常互動", "on_stage": ["艾德溫"], "set_flags": []}
SCENE = {"narration": "你走到燈守塔下，燈油的味道混著河泥，堰堤的水聲一陣一陣。", "present": ["艾德溫"],
         "dialogue": [{"speaker": "艾德溫", "line": "燈芯還在，油沒了。"}], "choices": ["問燈油", "去淺灘"]}


class Scripted:
    def __init__(self, *answers):
        self.answers, self.calls = list(answers), []

    def chat_json(self, messages, schema, name, temperature=None):
        self.calls.append(name)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def world(minute: int = 25) -> World:
    return World(load_zone(EXAMPLE, "zones/zone-001"), seed=7, start_minute=minute)


class SessionTests(unittest.TestCase):
    def test_a_committed_turn_is_a_turn_result(self):
        session = Session(world(), Scripted(PLAN, SCENE))
        result = session.act("我四處看看。")
        self.assertIsInstance(result, TurnResult)
        self.assertEqual((result.status, result.committed, result.flags_set, result.notes, result.world_snapshot),
                         ("committed", True, (), (), session.world.snapshot()))
        self.assertTrue(result.text.startswith("你走到燈守塔下"))
        self.assertIn("艾德溫：「燈芯還在，油沒了。」", result.text)
        self.assertEqual(result.render(), result.text)
        self.assertEqual((session.turn, session.world.minute), (1, 30))

    def test_a_discarded_turn_changes_nothing_and_renders_the_notice(self):
        session = Session(world(0), Scripted({**PLAN, "set_flags": ["mw_beast_slain"]}))
        result = session.act("我把水獸殺了。")
        self.assertEqual((result.status, result.text, result.flags_set), ("discarded", "", ()))
        self.assertEqual(len(result.notes), 1)
        self.assertIn("mw_beast_slain", result.notes[0])
        self.assertEqual(result.render(), DISCARDED_TURN + "\n" + result.notes[0])
        self.assertEqual(result.cause, "refused")
        self.assertEqual((session.turn, session.world.minute, session.world.flags), (0, 0, set()))
        self.assertEqual(result.world_snapshot, session.world.snapshot())             # the unchanged state

    def test_a_wrapped_reply_with_trailing_text_is_still_judged_once_and_never_retried(self):
        """A one-object array followed by other text: two defects at once. The object is still identified and its flag
        proposal judged first: an illegal one discards the turn on the first answer, the second answer is never asked
        for (it would have been valid and committed the turn)."""
        from theseed.llm import FakeText
        slain = {**PLAN, "on_stage": [], "set_flags": ["mw_beast_slain"]}
        valid = {**PLAN, "on_stage": [], "set_flags": ["mw_shallows_relit"]}
        writer_flag = {**SCENE, "present": [], "dialogue": [], "set_flags": ["mw_beast_slain"]}
        import json as _json

        def wrapped(obj) -> dict:
            return {"reply": "[" + _json.dumps(obj, ensure_ascii=False) + "] 以上是這回合的安排。"}
        cases = [("planner", True, [wrapped(slain), {"reply": valid}, {"reply": {**SCENE, "present": [], "dialogue": []}}]),
                 ("writer without a plan", False, [wrapped(writer_flag), {"reply": {**SCENE, "present": [], "dialogue": [],
                                                                                     "set_flags": []}}]),
                 ("writer with a plan", True, [{"reply": {**PLAN, "on_stage": []}},
                                               wrapped({**SCENE, "present": [], "dialogue": [],
                                                        "set_flags": ["mw_shallows_relit"]}),
                                               {"reply": {**SCENE, "present": [], "dialogue": []}}])]
        for label, plan_mode, script in cases:
            with self.subTest(label):
                model = FakeText(script)
                session = Session(world(), model, plan=plan_mode)
                before = session.world.snapshot()
                result = session.act("我把水獸殺了。")
                self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                self.assertEqual(len(model.calls), len(script) - (2 if label == "planner" else 1))   # one try, no retry
                self.assertEqual((session.world.snapshot(), session.turn), (before, 0))

    def test_a_proposal_is_judged_however_deep_its_wrapping_and_however_long_its_numbers(self):
        """The object of a reply is found inside up to eight one-element arrays, followed by other text or not, and an
        integer too long to read spoils its own field only: an illegal proposal in such a reply discards the turn on the
        first answer, and the valid answer after it is never asked for. Wrapped deeper than that, the reply cannot be
        judged and is refused as a repeated key is: no retry either. The state is unchanged every time."""
        from theseed.llm import FakeText
        import json as _json
        slain = {**PLAN, "on_stage": [], "set_flags": ["mw_beast_slain"]}
        valid = {**PLAN, "on_stage": [], "set_flags": []}
        plain = {**SCENE, "present": [], "dialogue": []}
        huge = "9" * 4400                                       # past the integer conversion limit of the interpreter

        def wrapped(obj, layers: int, tail: str = "", number: bool = False) -> str:
            text = _json.dumps(obj, ensure_ascii=False)
            if number:
                text = text[:-1] + ', "x": ' + huge + "}"
            return "[" * layers + text + "]" * layers + tail
        forms = {"two arrays, then text": dict(layers=2, tail=" 以上是這回合的安排。"),
                 "eight arrays": dict(layers=8),
                 "nine arrays": dict(layers=9),
                 "nine arrays, then text": dict(layers=9, tail=" 以上"),
                 "a 4400-digit number": dict(layers=0, number=True),
                 "a 4400-digit number in two arrays, then text": dict(layers=2, tail=" 以上", number=True)}
        for form, shape in forms.items():
            cases = [("planner", True, [{"reply": wrapped(slain, **shape)}, {"reply": valid}, {"reply": plain}], 1),
                     ("writer without a plan", False, [{"reply": wrapped({**plain, "set_flags": ["mw_beast_slain"]}, **shape)},
                                                     {"reply": {**plain, "set_flags": []}}], 1),
                     ("writer with a plan", True, [{"reply": valid},
                                                  {"reply": wrapped({**plain, "set_flags": ["mw_shallows_relit"]}, **shape)},
                                                  {"reply": plain}], 2)]
            for label, plan_mode, script, calls in cases:
                with self.subTest(form=form, call=label):
                    model = FakeText(script)
                    session = Session(world(), model, plan=plan_mode)
                    before = session.world.snapshot()
                    result = session.act("我把水獸殺了。")
                    self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                    self.assertEqual(len(model.calls), calls, result.notes)                  # one try, no retry
                    self.assertEqual((session.world.snapshot(), session.turn, session.history), (before, 0, []))

    def test_a_writer_that_brings_someone_the_cast_does_not_allow_voids_the_turn_at_once(self):
        """The writer's cast is judged before its format, in both modes: a name in `present` or a speaker that is no NPC
        at all, one who may not appear now, or (with a plan) one outside the validated stage discards the turn on the first
        answer; the valid answer after it is never asked for. A speaker of the cast missing from `present` is a format
        problem, and retried."""
        from theseed.llm import FakeText
        stranger = {**SCENE, "present": ["路人甲"], "dialogue": [{"speaker": "路人甲", "line": "我也在。"}]}
        gated = {**SCENE, "present": ["小芮"], "dialogue": []}                 # appears only once a flag is set
        speaker = {**SCENE, "present": [], "dialogue": [{"speaker": "路人甲", "line": "我也在。"}]}
        extra = {**SCENE, "present": ["艾德溫", "路人甲"]}
        empty_stage = {**PLAN, "on_stage": []}
        cases = [("without a plan: an unknown NPC", False, [stranger], 1),
                 ("without a plan: an NPC who may not appear now", False, [gated], 1),
                 ("without a plan: an unknown speaker", False, [speaker], 1),
                 ("with a plan: an NPC outside the validated stage", True, [empty_stage, SCENE], 2),
                 ("with a plan: an unknown NPC beside the stage", True, [PLAN, extra], 2),
                 ("with a plan: an unknown speaker", True, [PLAN, {**SCENE, "dialogue": speaker["dialogue"]}], 2)]
        for label, plan_mode, answers, calls in cases:
            with self.subTest(label):
                good = {**SCENE, "set_flags": []} if not plan_mode else SCENE
                answers = [{**a, "set_flags": []} if not plan_mode else a for a in answers]
                model = Scripted(*answers, good, good)
                session = Session(world(), model, plan=plan_mode)
                before = session.world.snapshot()
                result = session.act("我四處看看。")
                self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                self.assertEqual(len(model.calls), calls)                                 # no second writer call
                self.assertIn("不得登場的人物", result.notes[-1])
                self.assertEqual((session.world.snapshot(), session.turn), (before, 0))
        wrapped = FakeText([{"reply": PLAN}, {"reply": "[" + __import__("json").dumps(extra, ensure_ascii=False) + "] 以上"},
                            {"reply": SCENE}])
        result = Session(world(), wrapped).act("我四處看看。")
        self.assertEqual((result.status, len(wrapped.calls)), ("discarded", 2))       # judged before its format
        unlisted = {**SCENE, "present": []}                                           # a speaker of the cast, unlisted
        model = Scripted(PLAN, unlisted, SCENE)
        result = Session(world(), model).act("我四處看看。")
        self.assertEqual((result.status, len(model.calls)), ("committed", 3))         # a format problem: retried

    def test_a_turn_the_model_service_failed_says_so_and_not_that_it_broke_a_rule(self):
        cases = [("planner never answers", (refused(), refused()), "service"),
                 ("writer never answers", (PLAN, TimeoutError("timed out"), refused()), "service"),
                 ("writer answers badly, then cannot be reached", (PLAN, "not an object", refused()), "service"),
                 ("writer cannot be reached, then answers badly", (PLAN, refused(), "not an object"), "refused"),
                 ("planner cannot be reached, then proposes a refused flag",
                  (refused(), {**PLAN, "set_flags": ["mw_beast_slain"]}), "refused")]
        for label, answers, cause in cases:
            with self.subTest(label):
                session = Session(world(), Scripted(*answers))
                before = session.world.snapshot()
                result = session.act("我四處看看。")
                self.assertEqual((result.status, result.cause, result.text), ("discarded", cause, ""))
                notice = SERVICE_UNAVAILABLE_TURN if cause == "service" else DISCARDED_TURN
                self.assertEqual(result.render(), notice + "\n" + "\n".join(result.notes))
                self.assertIn("（模型服務錯誤：", result.render())
                self.assertEqual((session.turn, session.world.snapshot(), result.world_snapshot), (0, before, before))
        committed = Session(world(), Scripted(refused(), PLAN, SCENE)).act("我四處看看。")
        self.assertEqual((committed.status, committed.cause), ("committed", None))     # a retry that got through

    def test_the_options_are_keywords_and_a_model_can_come_in_a_set(self):
        models = SimpleNamespace(text=Scripted(PLAN, SCENE))
        session = Session(world(), models, memory=object(), plan=True, attempts=1, history_turns=2, minutes_per_turn=10)
        self.assertIs(session.llm, models.text)
        self.assertEqual(session.act("我四處看看。").status, "committed")
        self.assertEqual(session.world.minute, 35)
        with self.assertRaises(TypeError):
            Session(world(), None, 10)                     # minutes_per_turn is a keyword
        with self.assertRaises(TypeError):
            session.act("我四處看看。", False)               # and so is advance

    def test_each_session_has_its_own_id_for_the_session_header(self):
        uuid4 = re.compile(r"\A[0-9a-f]{8}-[0-9a-f]{4}-4[0-9a-f]{3}-[89ab][0-9a-f]{3}-[0-9a-f]{12}\Z")
        model = OpenAICompatible("http://127.0.0.1:9/v1", "m", headers={"X-Example-Session": "{session}"})
        one, two = Session(world(), model), Session(world(), ModelSet(text=model))
        self.assertRegex(one.session_id, uuid4)
        self.assertNotEqual(one.session_id, two.session_id)
        for session in (one, two):
            self.assertIsNot(session.llm, model)                         # the session's own copy of the model
            self.assertIs(session.llm.endpoint.for_session(session.session_id), session.llm.endpoint)
        self.assertIs(two.models.text, two.llm)
        plain = OpenAICompatible("http://127.0.0.1:9/v1", "m", headers={"X-Tenant": "lamps"})
        self.assertIs(Session(world(), plain).llm, plain)                  # nothing to bind: the model itself

    def test_without_a_configured_model_a_turn_can_be_previewed_but_not_played(self):
        for model in (None, UnconfiguredText()):
            with self.subTest(model=type(model).__name__):
                session = Session(world(), model)
                with self.assertRaises(RuntimeError):
                    session.act("我四處看看。")
                self.assertIn("writer", session.preview("我四處看看。"))

    def test_the_preview_is_the_requests_a_turn_would_send(self):
        session = Session(world(), None)
        preview = session.preview("我四處看看。")
        self.assertEqual([m["role"] for m in preview["planner"]["messages"]], ["system", "user"])
        self.assertEqual(preview["planner"]["schema"]["required"], ["player_intent", "beat", "progress", "on_stage", "set_flags"])
        self.assertTrue(preview["writer"]["messages"][-1]["content"].endswith("（以上為預覽用的佔位規劃）"))
        self.assertIn("persona: npc-mw-ferry-girl", preview["writer"]["messages"][-1]["content"])    # every persona, in a preview
        self.assertIsNotNone(preview["note"])
        self.assertNotIn("set_flags", preview["writer"]["schema"]["properties"])
        unplanned = Session(world(), None, plan=False).preview("我四處看看。")
        self.assertIsNone(unplanned["planner"])
        self.assertIsNone(unplanned["note"])
        self.assertIn("set_flags", unplanned["writer"]["schema"]["properties"])
        self.assertNotIn("persona:", unplanned["writer"]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
