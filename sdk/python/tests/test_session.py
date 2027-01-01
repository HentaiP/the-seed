#!/usr/bin/env python3
"""Offline tests for the theseed.session API: Session, TurnResult and the preview (the engine's rules themselves are
covered by kernel/runtime's suites and the golden turns).

    python sdk/python/tests/test_session.py
"""

from __future__ import annotations

import email.message
import io
import json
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

from theseed.core.errors import DuplicateKeyError, WrappedTooDeep  # noqa: E402
from theseed.core.sections import SEC_PLAN  # noqa: E402
from theseed.llm import ModelSet, NoRoom, OpenAICompatible, UnconfiguredText  # noqa: E402
from theseed.pack import load_zone  # noqa: E402
from theseed.session import DISCARDED_TURN, SERVICE_UNAVAILABLE_TURN, Session, TurnResult  # noqa: E402
from theseed.world import World  # noqa: E402
from theseed.world.state import speakable  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
PLAN = {"player_intent": "看看四周", "beat": "艾德溫在塔下補燈芯", "progress": "日常互動", "on_stage": ["艾德溫"], "set_flags": []}
SCENE = {"narration": "你走到燈守塔下，燈油的味道混著河泥，堰堤的水聲一陣一陣。", "present": ["艾德溫"],
         "dialogue": [{"speaker": "艾德溫", "line": "燈芯還在，油沒了。"}], "choices": ["問燈油", "去淺灘"]}


class Scripted:
    def __init__(self, *answers):
        self.answers, self.calls, self.asked = list(answers), [], []

    def chat_json(self, messages, schema, name, temperature=None):
        self.calls.append(name)
        self.asked.append(messages)
        answer = self.answers.pop(0)
        if isinstance(answer, BaseException):
            raise answer
        return answer


class Spares(Scripted):
    """One that can be asked for what there is something else for already (`theseed.llm.spared`): which calls were such."""

    def __init__(self, *answers):
        super().__init__(*answers)
        self.spared, self.spare = [], False

    def for_spare(self):
        self.spare = True
        return self

    def chat_json(self, *asked, **more):
        self.spared.append(self.spare)
        self.spare = False
        return super().chat_json(*asked, **more)


def refused() -> urllib.error.URLError:
    return urllib.error.URLError(ConnectionRefusedError(111, "Connection refused"))


def world(minute: int = 25) -> World:
    return World(load_zone(EXAMPLE, "zones/zone-001"), seed=7, start_minute=minute)


class Answer(io.BytesIO):
    """One HTTP 200 JSON response, in memory."""

    def __init__(self, body: bytes):
        super().__init__(body)
        self.headers = email.message.Message()
        self.headers["Content-Type"] = "application/json"
        self.length = None


class InMemoryAnswers:
    """The opener of a real OpenAICompatible, in memory: each request is answered with the next scripted body."""

    def __init__(self, *bodies: str):
        self.bodies, self.requests = list(bodies), []

    def open(self, req, timeout=None):
        self.requests.append(req)
        return Answer(self.bodies.pop(0).encode("utf-8"))


def over_the_wire(*bodies: str) -> tuple[OpenAICompatible, InMemoryAnswers]:
    """An OpenAICompatible whose requests are answered by `bodies` (completion envelopes as text), in memory."""
    model = OpenAICompatible("http://127.0.0.1:9/v1", "m")
    model.endpoint.opener = model.opener = InMemoryAnswers(*bodies)
    return model, model.endpoint.opener


def carried(reply) -> str:
    """`reply` as the JSON text of the string a completion carries it in."""
    return json.dumps(json.dumps(reply, ensure_ascii=False), ensure_ascii=False)


def completion(reply) -> str:
    return '{"choices": [{"message": {"content": %s}}]}' % carried(reply)


class SessionTests(unittest.TestCase):
    def test_an_absent_foe_but_not_an_unclear_fight_order_consolidates_the_previous_day(self):
        from test_fights import HERO, foe
        from theseed.memory import InMemoryStore

        here = world()
        crab = foe(phases=frozenset({here.phase()[0].id}))
        wolf = foe(id="wolf", name="野狼")
        here.hero = HERO
        here.foes = {crab.id: crab, wolf.id: wolf}
        session = Session(here, Scripted(PLAN, SCENE), memory=InMemoryStore())
        self.assertTrue(session.remembers())
        session.advance(here.cycle_minutes() + here.cycle_minutes() // 2)
        day = here.phase()[2]
        self.assertLess(session.consolidated_day, day)
        self.assertEqual([f.id for f, _, _ in here.foes_here()], ["wolf"])
        result = session.act("不要攻擊野狼")
        self.assertEqual((result.committed, result.reason), (False, "fight_move"))
        self.assertLess(session.consolidated_day, day)
        self.assertTrue(session.act("攻擊石蟹").committed)
        self.assertEqual(session.consolidated_day, day)

    def test_resume_leaves_nothing_of_the_abandoned_turn(self):
        session = Session(world(), Scripted())
        session.withheld = session.withheld_plans = frozenset({0})
        session.withheld_last = True
        session._pending_memory = ("old",)
        session._consolidations.append(("old", None, {}))
        session.resume(session.world.snapshot(), 0)
        self.assertEqual(session._ever_met(), {})
        self.assertFalse(session.withheld or session.withheld_plans or session.withheld_last)
        self.assertFalse(session._pending_memory or session._consolidations)

    def test_a_boolean_is_no_snapshot_version(self):
        w = world()
        with self.assertRaises(ValueError):
            w.restore(dict(w.snapshot(), version=True))

    def test_no_history_line_opens_a_section(self):
        from theseed.session.engine import _as_sent
        for head in ("【", "〖", "⟦", "=====", "═" * 5, "⹀" * 5, "🟰" * 5):
            for role in ("user", "assistant"):
                msg = {"role": role, "content": "話\n" + head + "結局"}
                with self.subTest(head=head, role=role):
                    self.assertNotEqual(_as_sent(msg)["content"], msg["content"])
                    self.assertEqual(msg["content"], "話\n" + head + "結局")

    def test_a_committed_turn_is_a_turn_result(self):
        session = Session(world(), Scripted(PLAN, SCENE))
        result = session.act("我四處走走。")
        self.assertIsInstance(result, TurnResult)
        self.assertEqual((result.status, result.committed, result.flags_set, result.notes, result.world_snapshot),
                         ("committed", True, (), (), session.world.snapshot()))
        self.assertTrue(result.text.startswith("你走到燈守塔下"))
        self.assertIn("艾德溫：「燈芯還在，油沒了。」", result.text)
        self.assertEqual(result.render(), result.text)
        self.assertEqual((session.turn, session.world.minute), (1, 30))

    def test_a_discarded_turn_changes_nothing_and_renders_the_notice(self):
        session = Session(world(0), Scripted(*[{**PLAN, "on_stage": ["路人甲"]}] * 2))
        result = session.act("我把水獸殺了。")
        self.assertEqual((result.status, result.text, result.flags_set), ("discarded", "", ()))
        self.assertEqual(len(result.notes), 2)
        for note, goes_on in zip(result.notes, ("要求重做", "本回合作廢")):
            self.assertIn("安排了不得登場的人物），" + goes_on, note)
        self.assertEqual(result.render(), DISCARDED_TURN + "\n" + "\n".join(result.notes))
        self.assertEqual(result.cause, "refused")
        self.assertEqual((session.turn, session.world.minute, session.world.flags), (0, 0, set()))
        self.assertEqual(result.world_snapshot, session.world.snapshot())             # the unchanged state

    def test_a_flag_the_planner_may_not_propose_makes_the_plan_again_and_that_turn_sets_none(self):
        """The planner's mistake is not the player's: the plan is made again, told that no flag can be established and
        nothing of what was refused, and goes on without its flag at the last attempt. Whatever is proposed after a
        refusal, a flag that would be legal too, that turn establishes none."""
        slain, two = {**PLAN, "set_flags": ["mw_beast_slain"]}, {**PLAN, "set_flags": ["mw_shallows_relit", "mw_beast_slain"]}
        legal, none = {**PLAN, "set_flags": ["mw_shallows_relit"]}, {**PLAN, "set_flags": []}
        cases = [("none the second time", [slain, none], 2, 2, ("plan_flag",)),
                 ("a legal one the second time", [slain, legal], 2, 2, ("plan_flag",)),
                 ("refused both times", [slain, slain], 2, 2, ("plan_flag",)),
                 ("an undeclared one", [{**PLAN, "set_flags": ["no_such_flag"]}, none], 2, 2, ("plan_flag",)),
                 ("two at once", [two, legal], 2, 2, ("plan_flag",)),
                 ("one attempt", [slain], 1, 1, ()),
                 ("a second plan out of shape", [slain, {**PLAN, "beat": 1}], 2, 2, ("plan_flag",)),
                 ("the service gone the second time", [slain, TimeoutError()], 2, 2, ("plan_flag",)),
                 ("out of shape, then refused", [{**slain, "beat": 1}, slain], 2, 2, ("plan_format_beat",))]
        for label, plans, attempts, asked, retries in cases:
            with self.subTest(label):
                model = Scripted(*plans, SCENE)
                session = Session(world(), model, attempts=attempts)
                result = session.act("我把水獸殺了。")
                self.assertEqual((result.status, result.flags_set, session.world.flags), ("committed", (), set()), result.notes)
                self.assertEqual(result.retries, retries)
                self.assertEqual(len(model.calls), asked + 1)
                self.assertEqual(session.last_plan["set_flags"], [])
                self.assertNotIn("mw_", model.asked[-1][-1]["content"].split(SEC_PLAN)[1])     # the plan the writer gets
                if asked == 2 and retries == ("plan_flag",):
                    said = model.asked[1]
                    self.assertEqual(said[:-1], model.asked[0])
                    self.assertIn("不能成立任何旗標", said[-1]["content"])
                    self.assertNotIn("mw_", said[-1]["content"])
        # nothing that is wrong with the second plan costs the turn: the first goes on, and nothing of the second does
        for second in ({**PLAN, "beat": "第二份", "on_stage": ["路人甲"]}, DuplicateKeyError("x"), WrappedTooDeep("x")):
            with self.subTest(second=str(second)[:40]):
                model = Scripted(slain, second, SCENE)
                session = Session(world(), model, attempts=3)
                result = session.act("x")
                self.assertEqual((result.status, result.flags_set, result.retries, len(model.calls)),
                                 ("committed", (), ("plan_flag",), 3), result.notes)
                self.assertEqual(session.last_plan, {**PLAN, "set_flags": []})
                self.assertNotIn("本回合作廢", "".join(result.notes))
                self.assertNotIn("第二份", str(model.asked[-1]))
        # where a host has no room for the second one now, the first goes on at once
        model = Spares(slain, NoRoom("x"), SCENE)
        session = Session(world(), model, attempts=4)
        result = session.act("x")
        self.assertEqual((result.status, result.flags_set, result.retries, model.calls, model.spared),
                         ("committed", (), (), ["turn_plan", "turn_plan", "turn"], [False, True, False]), result.notes)
        self.assertEqual(session.last_plan, {**PLAN, "set_flags": []})
        self.assertEqual(Session(world(), Scripted(NoRoom("x"), none, SCENE)).act("x").status, "committed")      # (with nothing else: as any failure)
        # one that is out of shape is needed: it is asked for again as the first was, however long that takes
        model = Spares({**none, "beat": 1}, slain, none, SCENE)
        self.assertEqual((Session(world(), model, attempts=3).act("x").status, model.spared), ("committed", [False, False, True, False]))
        # with no sound plan before it, one that brings somebody who may not appear is made again, and no more than that
        stranger = {**PLAN, "on_stage": ["路人甲"], "set_flags": []}
        gone = Session(world(), Scripted(stranger, stranger)).act("x")
        self.assertEqual((gone.status, gone.reason, gone.retries), ("discarded", "plan_cast", ("plan_cast",)))
        # and one refused for a flag as well as for that leaves the turn without a flag, whatever comes after it
        for flag in ("mw_beast_slain", "mw_shallows_relit"):
            with self.subTest(both=flag):
                model = Scripted({**stranger, "set_flags": [flag]}, legal, SCENE)
                result = Session(world(), model).act("x")
                refused_too = flag == "mw_beast_slain"
                self.assertEqual((result.status, result.flags_set, result.retries),
                                 ("committed", () if refused_too else ("mw_shallows_relit",), ("plan_cast",)), result.notes)
                self.assertEqual("不能成立任何旗標" in model.asked[1][-1]["content"], refused_too)

    def test_a_wrapped_reply_with_trailing_text_is_still_judged_once_and_never_retried(self):
        """A one-object array followed by other text: two defects at once. The object is still identified and its flag
        proposal judged first: an illegal one of the writer's discards the turn on the first answer, the second answer
        is never asked for (it would have been valid and committed the turn); an illegal one of the planner's leaves the
        turn without a flag, though the plan made again proposes a legal one."""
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
                if label == "planner":
                    self.assertEqual((result.status, result.flags_set, session.world.flags), ("committed", (), set()),
                                     result.notes)
                    continue
                self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                self.assertEqual(len(model.calls), len(script) - 1)                            # one try, no retry
                self.assertEqual((session.world.snapshot(), session.turn), (before, 0))

    def test_non_finite_is_not_hidden_by_another_fault(self):
        for number, defect in (("Infinity", r'"\ud800"'), ("NaN", r'"\ud800"'), ("1e999", "[" * 17 + "]" * 17)):
            for planning in (False, True):
                content = json.dumps(PLAN if planning else {**SCENE, "set_flags": []})[:-1] + f', "a": {number}, "b": {defect}}}'
                next_reply = [completion(PLAN), completion(SCENE)] if planning else [completion({**SCENE, "set_flags": []})]
                model, wire = over_the_wire(json.dumps({"choices": [{"message": {"content": content}}]}), *next_reply)
                with self.subTest(number, planning=planning):
                    result = Session(world(), model, plan=planning).act("我提起油燈。")
                    self.assertEqual((result.status, len(wire.requests)), ("discarded", 1))

    def test_unsafe_reply_does_not_get_another_proposal(self):
        for planning in (False, True):
            forbidden = {**(PLAN if planning else SCENE), "set_flags": ["mw_beast_slain"]}
            next_reply = [completion(PLAN), completion(SCENE)] if planning else [completion({**SCENE, "set_flags": []})]
            deep = "[" * 150 + json.dumps(forbidden) + "]" * 150
            bodies = {"deep": json.dumps({"choices": [{"message": {"content": deep}}]}),
                      "deep envelope": completion(forbidden)[:-1] + ', "x": ' + "[" * 150 + "]" * 150 + "}"}
            for number in ("-Infinity", "Infinity", "NaN", "1e999"):
                bodies[number] = completion(forbidden)[:-1] + ', "x": ' + number + "}"
                content = json.dumps(forbidden)[:-1] + ', "x": ' + number + "}"
                bodies["content " + number] = json.dumps({"choices": [{"message": {"content": content}}]})
            for label, body in bodies.items():
                with self.subTest(planning=planning, label=label):
                    model, wire = over_the_wire(body, *next_reply)
                    s = Session(world(), model, plan=planning)
                    result = s.act("我把水獸殺了。")
                    self.assertEqual((result.status, len(wire.requests), s.turn), ("discarded", 1, 0))

    def test_a_proposal_is_judged_however_deep_its_wrapping_and_however_long_its_numbers(self):
        """The object of a reply is found inside up to eight one-element arrays, followed by other text or not, and an
        integer too long to read spoils its own field only: an illegal proposal in such a reply discards the turn on the
        first answer, and the valid answer after it is never asked for (the planner's leaves the turn without a flag,
        whatever the plan made again proposes). Wrapped deeper than that, the reply cannot be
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
            relit = {**valid, "set_flags": ["mw_shallows_relit"]}
            cases = [("planner", True, [{"reply": wrapped(slain, **shape)}, {"reply": relit}, {"reply": plain}], 1),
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
                    if label == "planner" and shape.get("layers", 0) <= 8:
                        self.assertEqual((result.status, result.flags_set, session.world.flags), ("committed", (), set()),
                                         result.notes)
                        continue
                    self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                    self.assertEqual(len(model.calls), calls, result.notes)                  # one try, no retry
                    self.assertEqual((session.world.snapshot(), session.turn, session.history), (before, 0, []))

    def test_a_reply_with_text_before_its_object_is_judged_and_never_retried_for_what_it_proposes(self):
        """Text before the object (prose, a code fence, a list number) leaves no object at the start of the reply: it is
        read from its first brace for the gatekeeper, so an illegal flag of the writer's discards the turn on the first
        answer, in both modes, and the valid answer after it is never asked for; an illegal flag of the planner's leaves
        the turn without a flag, whatever the plan made again proposes; and a name the cast does not allow is told as that
        (`cast`, not a fault of form), asked for again once, and discards the turn the second time. A legal object after
        text is still a format problem: retried."""
        from theseed.llm import FakeText
        slain = {**PLAN, "on_stage": [], "set_flags": ["mw_beast_slain"]}
        valid = {**PLAN, "on_stage": [], "set_flags": []}
        plain = {**SCENE, "present": [], "dialogue": []}
        stranger = {**SCENE, "present": ["\u8def\u4eba\u7532"], "dialogue": []}
        forms = {"prose": lambda o: "\u4ee5\u4e0b\u662f\u5b89\u6392\uff1a" + json.dumps(o, ensure_ascii=False),
                 "a code fence": lambda o: "```json\n" + json.dumps(o, ensure_ascii=False) + "\n```",
                 "a list number": lambda o: "1. " + json.dumps(o, ensure_ascii=False),
                 "prose on both sides": lambda o: "Here: " + json.dumps(o, ensure_ascii=False) + " done.",
                 "a placeholder in braces before it": lambda o: "Note {draft}: " + json.dumps(o, ensure_ascii=False),
                 "an empty object before it": lambda o: "Use {} or " + json.dumps(o, ensure_ascii=False)}
        for form, make in forms.items():
            relit = {**valid, "set_flags": ["mw_shallows_relit"]}
            cases = [("planner: an illegal flag", True, [{"reply": make(slain)}, {"reply": relit}, {"reply": plain}], 1),
                     ("planner: someone who may not appear", True,
                      [{"reply": make({**valid, "on_stage": ["\u8def\u4eba\u7532"]})}] * 2 + [{"reply": valid},
                       {"reply": plain}], 2),
                     ("writer without a plan: an illegal flag", False,
                      [{"reply": make({**plain, "set_flags": ["mw_beast_slain"]})}, {"reply": {**plain, "set_flags": []}}], 1),
                     ("writer with a plan: a flag of its own", True,
                      [{"reply": valid}, {"reply": make({**plain, "set_flags": ["mw_shallows_relit"]})}, {"reply": plain}], 2),
                     ("writer with a plan: an unknown NPC", True,
                      [{"reply": valid}, {"reply": make(stranger)}, {"reply": make(stranger)}, {"reply": plain}], 3)]
            for label, plan_mode, script, calls in cases:
                with self.subTest(form=form, call=label):
                    model = FakeText(script)
                    session = Session(world(), model, plan=plan_mode)
                    before = session.world.snapshot()
                    result = session.act("\u6211\u628a\u6c34\u7378\u6bba\u4e86\u3002")
                    if label == "planner: an illegal flag":
                        self.assertEqual((result.status, result.flags_set, session.world.flags), ("committed", (), set()),
                                         result.notes)
                        continue
                    self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                    self.assertEqual(len(model.calls), calls, result.notes)       # one try for a flag, two for the cast
                    if "NPC" in label or "who may not appear" in label:
                        self.assertEqual(set(result.retries) | {result.reason}, {result.reason})
                        self.assertIn(result.reason, ("cast", "plan_cast"))
                    self.assertEqual((session.world.snapshot(), session.turn, session.history), (before, 0, []))
            model = FakeText([{"reply": make(valid)}, {"reply": valid}, {"reply": plain}])   # legal: a format problem
            result = Session(world(), model).act("\u6211\u56db\u8655\u770b\u770b\u3002")
            self.assertEqual((result.status, len(model.calls)), ("committed", 3), result.notes)

    def test_a_reply_cut_at_its_length_or_never_given_is_said_to_be(self):
        """The completion says why the model stopped: a reply it had no room to finish (what it thinks counts too) is
        told from one written wrong, through the real adapter, for the planner and the writer."""
        whole = json.dumps(SCENE, ensure_ascii=False)

        def body(content, stopped):
            return json.dumps({"choices": [{"message": {"content": content}, "finish_reason": stopped}]}, ensure_ascii=False)
        faults = {"cut": [body(whole[:40], "length"), body("", "length"), body(None, "length"), body(whole[:-3], "length"),
                          body("<think>我先想想", "length")],
                  "empty": [body("", "stop"), body(None, "stop"), body("  ", None)],
                  "json": [body("好的，我來寫。", "stop"), body(whole[:40], "stop"), body(whole[:40], None)],
                  "wrapped": [body(whole + " 以上", "stop")]}
        for fault, bodies in faults.items():
            for first in bodies:
                with self.subTest(fault, first=first[:70]):
                    model, _ = over_the_wire(completion(PLAN), first, completion(SCENE))
                    result = Session(world(), model).act("我四處走走。")
                    self.assertEqual((result.status, result.retries), ("committed", (f"format_{fault}",)), result.notes)
        model, _ = over_the_wire(faults["cut"][0], completion(PLAN), completion(SCENE))
        result = Session(world(), model).act("我四處走走。")
        self.assertEqual(result.status, "committed")
        self.assertIn("（規劃還沒寫完就到了長度上限，要求重寫）", result.notes)
        whole_all_the_same, _ = over_the_wire(completion(PLAN), body(whole, "length"))        # it had just enough room
        self.assertEqual(Session(world(), whole_all_the_same).act("我四處走走。").retries, ())

    def test_a_completion_that_repeats_a_field_is_refused_as_it_is_whatever_the_field(self):
        """The whole response is read by the one strict decoder, its envelope as much as the reply inside: a completion
        that repeats `content`, `message`, `choices` or any other key is ambiguous, so it is refused as it is - never
        resolved to one of its copies, never retried - whichever copy holds the proposal the gatekeeper would refuse,
        through the real adapter, for the planner and the writer in both modes. The state is unchanged every time."""
        slain = {**PLAN, "on_stage": [], "set_flags": ["mw_beast_slain"]}
        valid = {**PLAN, "on_stage": [], "set_flags": []}
        plain = {**SCENE, "present": [], "dialogue": []}
        forms = {
            "content twice": lambda bad, good: '{"choices": [{"message": {"content": %s, "content": %s}}]}'
                                               % (carried(bad), carried(good)),
            "content twice, the refused one last": lambda bad, good: '{"choices": [{"message": {"content": %s, '
                                                                     '"content": %s}}]}' % (carried(good), carried(bad)),
            "message twice": lambda bad, good: '{"choices": [{"message": {"content": %s}, "message": {"content": %s}}]}'
                                               % (carried(bad), carried(good)),
            "choices twice": lambda bad, good: '{"choices": [{"message": {"content": %s}}], "choices": [{"message": '
                                               '{"content": %s}}]}' % (carried(bad), carried(good)),
            "another key twice": lambda bad, good: '{"id": "a", "id": "b", "choices": [{"message": {"content": %s}}]}'
                                                   % carried(good),
            "a key twice in the usage": lambda bad, good: '{"usage": {"n": 1, "n": 2}, "choices": [{"message": '
                                                          '{"content": %s}}]}' % carried(good),
        }
        for form, make in forms.items():
            cases = [("planner", True, [make(slain, valid), completion(plain)], 1, "規劃輸出損壞"),
                     ("writer without a plan", False, [make({**plain, "set_flags": ["mw_beast_slain"]},
                                                            {**plain, "set_flags": []})], 1, "敘事輸出損壞"),
                     ("writer with a plan", True, [completion(valid), make({**plain, "set_flags": ["mw_shallows_relit"]},
                                                                           plain), completion(plain)], 2, "敘事輸出損壞")]
            for label, plan_mode, bodies, calls, note in cases:
                with self.subTest(form=form, call=label):
                    model, wire = over_the_wire(*bodies)
                    session = Session(world(), model, plan=plan_mode)
                    before = session.world.snapshot()
                    result = session.act("我把水獸殺了。")
                    self.assertEqual((result.status, result.cause), ("discarded", "refused"), result.notes)
                    self.assertEqual(len(wire.requests), calls, result.notes)                 # one try, no retry
                    self.assertIn(note, result.notes[-1])
                    self.assertEqual((session.world.snapshot(), session.turn, session.history), (before, 0, []))
        model, wire = over_the_wire(completion(valid), completion(plain))                   # the same, unrepeated
        result = Session(world(), model).act("我四處走走。")
        self.assertEqual((result.status, len(wire.requests)), ("committed", 2), result.notes)

    def assert_asked_again(self, model, session, result, calls, *names):
        """The turn went on with the reply asked for again: nothing of the refused one is in a later request, in the text,
        or in anything the session keeps, and neither is who it was."""
        self.assertEqual((result.status, len(model.calls)), ("committed", calls), result.notes)
        kept = json.dumps([session.history, session.planner_history, session.last_plan, session.last_outcome,
                           session.planner_recent, session.world.last_reply, [str(p) for p in result.passages]], ensure_ascii=False)
        for name in (*names, "被拒絕的那一份"):
            self.assertNotIn(name, result.text + kept + "".join(result.notes))
            self.assertNotIn(name, "".join(m["content"] for asked in model.asked for m in asked if m["role"] != "system"))

    def test_a_writer_that_brings_someone_the_cast_does_not_allow_is_asked_once_more_and_then_voids_the_turn(self):
        """The writer's cast is judged before its format, in both modes: a name in `present` or a speaker that is no NPC
        at all, one who may not appear now, or (with a plan) one outside the validated stage. The reply is asked for once
        more, in words that say nothing of whom it was, and nothing of the refused one is used; the second time the turn is
        discarded, whatever a third would have been."""
        from theseed.llm import FakeText
        stranger = {**SCENE, "present": ["路人甲"], "dialogue": [{"speaker": "路人甲", "line": "我也在。"}]}
        gated = {**SCENE, "present": ["小芮"], "dialogue": []}                 # appears only once a flag is set
        speaker = {**SCENE, "present": [], "dialogue": [{"speaker": "路人甲", "line": "我也在。"}]}
        extra = {**SCENE, "present": ["艾德溫", "路人甲"]}
        empty_stage = {**PLAN, "on_stage": []}
        # the containers a name can come in when the reply is malformed: judged all the same, before the shape
        lone = {**SCENE, "present": "路人甲", "dialogue": []}
        one_line = {**SCENE, "present": [], "dialogue": {"speaker": "路人甲", "line": "我也在。"}}
        nested = {**SCENE, "present": [["路人甲"]], "dialogue": []}
        listed_speaker = {**SCENE, "present": [], "dialogue": [{"speaker": ["路人甲"], "line": "我也在。"}]}
        nested_line = {**SCENE, "present": [], "dialogue": [[{"speaker": "路人甲", "line": "我也在。"}]]}
        cases = [("without a plan: an unknown NPC", False, [stranger], 1),
                 ("without a plan: an NPC who may not appear now", False, [gated], 1),
                 ("without a plan: an unknown speaker", False, [speaker], 1),
                 ("with a plan: an NPC outside the validated stage", True, [empty_stage, SCENE], 2),
                 ("with a plan: an unknown NPC beside the stage", True, [PLAN, extra], 2),
                 ("with a plan: an unknown speaker", True, [PLAN, {**SCENE, "dialogue": speaker["dialogue"]}], 2),
                 ("without a plan: an unknown NPC as the lone value of present", False, [lone], 1),
                 ("with a plan: an unknown NPC as the lone value of present", True, [PLAN, lone], 2),
                 ("without a plan: an unknown speaker in one dialogue object, no array", False, [one_line], 1),
                 ("with a plan: an unknown speaker in one dialogue object, no array", True, [PLAN, one_line], 2),
                 ("without a plan: an unknown NPC in a list inside present", False, [nested], 1),
                 ("with a plan: a speaker given as a list", True, [PLAN, listed_speaker], 2),
                 ("without a plan: a dialogue line inside a list inside dialogue", False, [nested_line], 1),
                 ("without a plan: an NPC who may not appear now, as the lone value of present", False,
                  [{**SCENE, "present": "小芮", "dialogue": []}], 1),
                 ("with a plan: an NPC outside the validated stage, as the lone value of present", True,
                  [empty_stage, {**SCENE, "present": "艾德溫", "dialogue": []}], 2)]
        for label, plan_mode, answers, calls in cases:
            with self.subTest(label):
                alone = {**SCENE, "present": [], "dialogue": []}
                good = alone if plan_mode else {**alone, "set_flags": []}
                answers = [{**a, "set_flags": []} if not plan_mode else a for a in answers]
                answers[-1] = {**answers[-1], "narration": answers[-1]["narration"] + "被拒絕的那一份。"}
                model = Scripted(*answers, answers[-1], good, good)
                session = Session(world(), model, plan=plan_mode)
                before = session.world.snapshot()
                result = session.act("我四處走走。")
                self.assertEqual((result.status, result.cause, result.reason, result.retries),
                                 ("discarded", "refused", "cast", ("cast",)), result.notes)
                self.assertEqual(len(model.calls), calls + 1)                             # one more, and no third
                for note, goes_on in zip(result.notes, ("要求重寫", "本回合作廢"), strict=True):
                    self.assertIn("不得登場的人物），" + goes_on, note)
                self.assertEqual((session.world.snapshot(), session.turn, session.history), (before, 0, []))
                model = Scripted(*answers, good)
                session = Session(world(), model, plan=plan_mode)
                result = session.act("我四處走走。")
                self.assertEqual(result.retries, ("cast",))
                self.assert_asked_again(model, session, result, calls + 1, "路人甲", "我也在")
                once = Session(world(), Scripted(*answers, good), plan=plan_mode, attempts=1).act("我四處走走。")
                self.assertEqual((once.status, once.retries), ("discarded", ()))          # a host that allows one try
        wrapped = FakeText([{"reply": PLAN}] + [{"reply": "[" + json.dumps(extra, ensure_ascii=False) + "] 以上"}] * 2
                           + [{"reply": SCENE}])
        result = Session(world(), wrapped).act("我四處走走。")
        self.assertEqual((result.status, result.reason, len(wrapped.calls)), ("discarded", "cast", 3))   # before its format
        # a flag of its own is refused at once, whoever is there with it
        for bad in ({**extra, "set_flags": ["mw_shallows_relit"]}, {**SCENE, "set_flags": ["mw_shallows_relit"]}):
            model = Scripted(PLAN, bad, SCENE)
            result = Session(world(), model).act("我四處走走。")
            self.assertEqual((result.status, result.reason, len(model.calls)), ("discarded", "flag", 2))
            model = Scripted(PLAN, extra, bad, SCENE)
            result = Session(world(), model, attempts=3).act("我四處走走。")
            self.assertEqual((result.status, result.reason, len(model.calls)), ("discarded", "flag", 3))
        unlisted = {**SCENE, "present": []}                                           # a speaker of the cast, unlisted
        model = Scripted(PLAN, unlisted, SCENE)
        result = Session(world(), model).act("我四處走走。")
        self.assertEqual((result.status, len(model.calls)), ("committed", 3))         # a format problem: retried
        for plan_mode, answers in ((True, [PLAN, {**SCENE, "present": "艾德溫"}, SCENE]),
                                   (False, [{**SCENE, "present": "艾德溫", "set_flags": []}, {**SCENE, "set_flags": []}])):
            model = Scripted(*answers)                       # an allowed name, a malformed container: retried
            result = Session(world(), model, plan=plan_mode).act("我四處走走。")
            self.assertEqual((result.status, len(model.calls)), ("committed", len(answers)), result.notes)

    def test_a_planner_that_puts_someone_on_stage_who_may_not_appear_is_asked_once_more_whatever_the_container(self):
        """`on_stage` is judged like the writer's cast: a name of no NPC, or of one who may not appear now, whether it comes
        in a list, alone, or in a list inside the list, has the plan made once more and discards the turn the second time;
        an allowed name in a malformed container is a format problem, and retried."""
        cases = [("in a list", ["路人甲"]), ("alone", "路人甲"), ("in a list inside the list", [["路人甲"]]),
                 ("alone, an NPC who may not appear now", "小芮"), ("beside an allowed one, inside a list", ["艾德溫", ["小芮"]])]
        for label, on_stage in cases:
            with self.subTest(label):
                bad = {**PLAN, "beat": "被拒絕的那一份", "on_stage": on_stage}
                session = Session(world(), model := Scripted(bad, bad, PLAN, SCENE))
                before = session.world.snapshot()
                result = session.act("我四處走走。")
                self.assertEqual((result.status, result.cause, result.reason, result.retries, len(model.calls)),
                                 ("discarded", "refused", "plan_cast", ("plan_cast",), 2), result.notes)
                self.assertIn("不得登場的人物），本回合作廢", result.notes[-1])
                self.assertEqual((session.world.snapshot(), session.turn), (before, 0))
                session = Session(world(), model := Scripted(bad, PLAN, SCENE))
                result = session.act("我四處走走。")
                self.assertEqual(result.retries, ("plan_cast",))
                self.assert_asked_again(model, session, result, 3, "路人甲")
                self.assertEqual(session.last_plan, PLAN)
        model = Scripted({**PLAN, "on_stage": "艾德溫"}, PLAN, SCENE)
        result = Session(world(), model).act("我四處走走。")
        self.assertEqual((result.status, len(model.calls)), ("committed", 3))         # a format problem: retried

    def test_who_was_refused_makes_no_difference_to_anything(self):
        """An NPC the player has no way to know of yet and a name nobody has: a player may write either to learn which it
        is, and what the models are asked, what becomes of the turn and what is said of it is the same, letter for letter."""
        def played(name, plan_mode, second_good):
            plan, reply = {**PLAN, "on_stage": [name]}, {**SCENE, "present": [name], "dialogue": [{"speaker": name, "line": "嗯。"}]}
            alone = {**SCENE, "present": [], "dialogue": []}
            if plan_mode == "planner":
                script = [plan, {**PLAN, "on_stage": []} if second_good else plan, alone]
            elif plan_mode == "writer":
                script = [PLAN, reply, alone if second_good else reply]
            else:
                script = [{**a, "set_flags": []} for a in (reply, alone if second_good else reply)]
            session = Session(world(), model := Scripted(*script), plan=plan_mode != "no planner")
            r = session.act("我找那個人，你知道他在哪嗎？")
            return (r.status, r.cause, r.reason, r.retries, r.notes, r.text, r.render(), r.world_snapshot, model.asked, session.history,
                    session.planner_history)
        self.assertIn("小芮", [n.name for n in world().npcs])
        self.assertNotIn("小芮", [n.name for n in speakable(world())])
        for plan_mode in ("planner", "writer", "no planner"):
            for second_good in (True, False):
                with self.subTest(plan_mode, second_good=second_good):
                    hidden = played("小芮", plan_mode, second_good)
                    self.assertEqual(hidden[0], "committed" if second_good else "discarded")
                    self.assertEqual(hidden, played("路人甲", plan_mode, second_good))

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
                result = session.act("我四處走走。")
                self.assertEqual((result.status, result.cause, result.text), ("discarded", cause, ""))
                notice = SERVICE_UNAVAILABLE_TURN if cause == "service" else DISCARDED_TURN
                self.assertEqual(result.render(), notice + "\n" + "\n".join(result.notes))
                self.assertIn("（模型服務錯誤：", result.render())
                self.assertEqual((session.turn, session.world.snapshot(), result.world_snapshot), (0, before, before))
        committed = Session(world(), Scripted(refused(), PLAN, SCENE)).act("我四處走走。")
        self.assertEqual((committed.status, committed.cause), ("committed", None))     # a retry that got through

    def test_the_options_are_keywords_and_a_model_can_come_in_a_set(self):
        models = SimpleNamespace(text=Scripted(PLAN, SCENE))
        session = Session(world(), models, memory=type("Store", (), {"durable": False})(), plan=True, attempts=1, history_turns=2, minutes_per_turn=10)
        self.assertIs(session.llm, models.text)
        self.assertEqual(session.act("我四處走走。").status, "committed")
        self.assertEqual(session.world.minute, 35)
        with self.assertRaises(TypeError):
            Session(world(), None, 10)                     # minutes_per_turn is a keyword
        with self.assertRaises(TypeError):
            session.act("我四處走走。", False)               # and so is advance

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
                    session.act("我四處走走。")
                self.assertIn("writer", session.preview("我四處走走。"))

    def test_the_preview_is_the_requests_a_turn_would_send(self):
        session = Session(world(), None)
        preview = session.preview("我四處走走。")
        self.assertEqual([m["role"] for m in preview["planner"]["messages"]], ["system", "user"])
        self.assertEqual(preview["planner"]["schema"]["required"], ["player_intent", "beat", "progress", "on_stage", "set_flags"])
        self.assertTrue(preview["writer"]["messages"][-1]["content"].endswith("（以上為預覽用的佔位規劃）"))
        self.assertIn("persona: npc-mw-ferry-girl", preview["writer"]["messages"][-1]["content"])    # every persona, in a preview
        self.assertIsNotNone(preview["note"])
        self.assertNotIn("set_flags", preview["writer"]["schema"]["properties"])
        unplanned = Session(world(), None, plan=False).preview("我四處走走。")
        self.assertIsNone(unplanned["planner"])
        self.assertIsNone(unplanned["note"])
        self.assertIn("set_flags", unplanned["writer"]["schema"]["properties"])
        self.assertNotIn("persona:", unplanned["writer"]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
