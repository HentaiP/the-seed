#!/usr/bin/env python3
"""Where the scene shows somebody (`staged`), together with what a zone does by itself: turns played again, and routines.

    python sdk/python/tests/test_staged_beside.py
"""

from __future__ import annotations

import re
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_known_npcs import KEEPER  # noqa: E402
from test_living import LivingCase, table  # noqa: E402
from test_shared_world import BELL, PLAIN, scene, script  # noqa: E402
from test_zone_turns import LIT, Meeting, ZoneCase, plan  # noqa: E402

from theseed.core.sections import SEC_MEANWHILE, SEC_ROUTINE, SEC_STAGED  # noqa: E402
from theseed.llm import FakeDecision, ModelSet  # noqa: E402
from theseed.world import zones_of_pack  # noqa: E402

SPOT = "站在告示牌前，看著上面的紙"


class PlayedAgainTests(ZoneCase):
    def test_a_turn_that_is_played_again_is_told_where_they_stand_as_the_first_time(self):
        self.zones["zone-a"].quests[0].rules["lantern_lit"]["phases"] = ["morning"]
        w = self.world(2, 1)
        model = Meeting().model(*LIT, plan("天色已經變了"), scene("日頭已經偏西，燈籠還沒有點上。"))
        real = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn" and len(model.requests) == 1:
                w.advance_clock(400)
            return real(messages, schema, name, temperature)
        model.chat_json = chat_json
        who = w.zones["zone-a"].npcs[0].name
        self.assertTrue(w.act("p0", "我點亮燈籠。", model, again=lambda: True, staged={who: SPOT}).committed)
        self.assertEqual([(SEC_MEANWHILE in r, SEC_STAGED in r, SPOT in r) for r in model.requests],
                         [(False, True, True)] * 2 + [(True, True, True)] * 2)

    def leaves_with_the_bell(self):
        card = self.pack / "zones/zone-a/npcs/npc-harbor-keeper.md"
        card.write_text(re.sub(r"(?m)^role:", 'appears_when:\n  until_flags: ["harbor_bell_rung"]\nrole:', card.read_text("utf-8"), count=1), "utf-8")
        self.zones, self.lock = zones_of_pack(self.pack)
        return self.world(2, 2)

    def test_a_step_this_very_line_was_found_not_to_do_is_not_asked_of_again(self):
        """He leaves while the scene is written, so the turn is played again, and proposes the same flag: a second question might be
        answered otherwise. One that nobody could answer is asked again."""
        for first, flags, asked in (("no", (), 1), ("nobody", ("lantern_lit",), 2)):
            with self.subTest(first):
                self.setUp()
                w, rivals = self.leaves_with_the_bell(), [BELL]
                looks = lambda: sum("undone" in call["questions"] for call in decision.calls)       # noqa: E731
                decision = FakeDecision(lambda state, questions: {"done": {"yes": False}} if "done" in questions else      # (of the text: `donecheck`)
                                        {"undone": {"yes": False}} if looks() > 1 else {"undone": {"yes": True}} if first == "no" else {})
                model = Meeting().model(plan("點燈", [KEEPER], ["lantern_lit"]), LIT[1], plan("點燈", [], ["lantern_lit"]), scene("鐘槌還在輕輕地晃。"))
                real = model.chat_json

                def chat_json(messages, schema, name, temperature=None):
                    if name == "turn" and rivals:
                        self.assertTrue(w.act("p1", "我先敲。", Meeting().model(*rivals.pop())).committed)
                    return real(messages, schema, name, temperature)
                model.chat_json = chat_json
                turn = w.act("p0", "我和老船家去點燈。", ModelSet(text=model, decision=decision), again=lambda: True, check_flags=True)
                self.assertEqual((turn.committed, turn.flags_set, looks(), len(model.requests)), (True, flags, asked, 4))

    def test_who_has_left_by_then_stands_nowhere_any_more(self):
        """The scene still shows him, for its page has not heard: the second time he is one who has left, and no more."""
        w = self.leaves_with_the_bell()
        rivals = [BELL]
        model = Meeting().model(plan("敲鐘", [KEEPER], ["harbor_bell_rung"]), BELL[1], plan("鐘已經響過"), scene("鐘槌還在輕輕地晃。"))
        real = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn" and rivals:
                self.assertTrue(w.act("p1", "我先敲。", Meeting().model(*rivals.pop())).committed)
            return real(messages, schema, name, temperature)
        model.chat_json = chat_json
        self.assertTrue(w.act("p0", "我和老船家去敲鐘。", model, again=lambda: True, staged={KEEPER: SPOT}).committed)
        self.assertEqual([(SEC_STAGED in r, SPOT in r, '{"已經不在這裡": ["老船家"]}' in r) for r in model.requests],
                         [(True, True, False)] * 2 + [(False, False, True)] * 2)


class RoutineAndSceneTests(LivingCase):
    def test_the_scene_goes_before_the_routine_of_the_same_person_and_the_request_says_so(self):
        self.routine(table())
        w = self.make_world(memory=False, start_minute=self.minute(but="salt_haze", start=60))
        self.addCleanup(w.close)
        model = script(*PLAIN)
        self.assertTrue(w.act("alice", "我看看石堤。", model, staged={KEEPER: SPOT}).committed)
        for call in model.calls:
            text = call["messages"][-1]["content"]
            self.assertIn('"此刻行程": "石燈港：蹲著補網，手邊放著一碗涼茶"', text)
            self.assertIn(f'"此刻": "{SPOT}"', text)
            self.assertIn("和「此刻行程」不同時以這裡為準", text)
            self.assertNotIn(KEEPER, self.section(text, SEC_ROUTINE))          # (only those who are nobody one can talk to)


if __name__ == "__main__":
    unittest.main(verbosity=2)
