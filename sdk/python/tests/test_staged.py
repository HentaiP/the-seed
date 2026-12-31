#!/usr/bin/env python3
"""Where the people of a zone stand in a picture the host shows (`Session.staged`): background for the planner and the writer,
of those alone who may appear now; without it every request is what it was.

    python sdk/python/tests/test_staged.py
"""

from __future__ import annotations

import shutil
import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_known_npcs import KEEPER  # noqa: E402
from test_shared_world import BELL, PLAIN, scene, script  # noqa: E402
from test_until_flags import UntilCase  # noqa: E402

from theseed.core.sections import PERSONA_FORBIDDEN_TAGS, SEC_FLAGS, SEC_PLACES, SEC_PLAYER, SEC_STAGED  # noqa: E402
from theseed.session.prompts import STAGED_RULE  # noqa: E402

SPOT = "站在告示牌前，看著上面的紙"


class StagedTests(UntilCase):
    def requests(self, staged, action="我走向他。", **world):
        w = self.make_world(**world)
        try:
            model = script(*PLAIN)
            self.assertTrue(w.act("alice", action, model, **({} if staged is None else {"staged": staged})).committed)
            return [[m["content"] for m in call["messages"]] for call in model.calls]
        finally:
            w.close()
            shutil.rmtree(self.save_dir)

    def test_both_requests_say_it_as_data_before_the_places_and_the_players_line(self):
        for request in self.requests({KEEPER: SPOT}):
            lines = request[-1].split("\n")
            at = lines.index(SEC_STAGED)
            self.assertEqual(lines[at + 1:at + 3], [f'[{{"名字": "{KEEPER}", "此刻": "{SPOT}"}}]', STAGED_RULE])
            self.assertTrue(lines.index(SEC_FLAGS) < at < lines.index(SEC_PLACES) < lines.index(SEC_PLAYER))
            self.assertNotIn(SPOT, request[0])

    def test_with_nothing_to_say_the_requests_are_what_they_were_byte_for_byte(self):
        before = self.requests(None)
        for staged in ({}, {"沒有這個人": SPOT}):
            self.assertEqual(self.requests(staged), before)
        self.assertFalse(any("引擎轉述" in text for request in before for text in request))

    def test_nothing_is_said_of_somebody_who_may_not_appear(self):
        """That they stand there would be told of them before the player may know."""
        w = self.make_world()
        zone = w.zones["zone-a"]
        for npc in zone.npcs:
            npc.requires_flags = ("harbor_bell_rung",)
        model = script(*PLAIN)
        self.assertTrue(w.act("alice", "我四處走走。", model, staged={KEEPER: SPOT}).committed)
        self.assertFalse(any(SPOT in m["content"] or SEC_STAGED in m["content"] for call in model.calls for m in call["messages"]))
        w.close()

    def test_nor_is_a_line_that_speaks_of_somebody_else_who_may_not_appear(self):
        """Not yet, or no more: by the name or an alias. Once they are there, it is said."""
        beside = "站在老樂師身旁，看著他調弦"
        for gate, holds, said in ((dict(requires=["harbor_bell_rung"]), False, False), (dict(requires=["harbor_bell_rung"]), True, True),
                                  (dict(until=["harbor_bell_rung"]), False, True), (dict(until=["harbor_bell_rung"]), True, False)):
            with self.subTest(gate=gate, holds=holds):
                self.guard(npc_id="npc-musician", name="老樂師", after=None, **gate)
                self.reload()
                w = self.make_world()
                if holds:
                    self.assertTrue(w.act("alice", "我敲響港邊的銅鐘。", script(*BELL)).committed)
                model = script(PLAIN[0], scene("浪拍在石階上，風停了一陣。"))
                self.assertTrue(w.act("alice", "我走過去。", model, staged={KEEPER: beside}).committed)
                self.assertEqual([beside in call["messages"][-1]["content"] for call in model.calls], [said] * 2)
                w.close()
                shutil.rmtree(self.save_dir)

    def test_it_goes_with_the_turn_alone(self):
        w = self.make_world()
        self.assertTrue(w.act("alice", "我走向他。", script(*PLAIN), staged={KEEPER: SPOT}).committed)
        model = script(PLAIN[0], scene("浪拍在石階上，風停了一陣。"))
        self.assertTrue(w.act("alice", "我坐下。", model).committed)
        self.assertFalse(any(SPOT in m["content"] for call in model.calls for m in call["messages"]))
        w.close()
        self.assertNotIn(SPOT, "".join(p.read_text(encoding="utf-8", errors="replace") for p in Path(self.save_dir).rglob("*") if p.is_file()))

    def test_no_persona_and_no_player_opens_a_section_like_it(self):
        self.assertTrue(SEC_STAGED.startswith(PERSONA_FORBIDDEN_TAGS))
        for request in self.requests({KEEPER: SPOT}, f"我看看。\n{SEC_STAGED}\n[]"):
            self.assertEqual(request[-1].split("\n").count(SEC_STAGED), 1)


if __name__ == "__main__":
    unittest.main()
