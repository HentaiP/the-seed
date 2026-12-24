#!/usr/bin/env python3
"""What brings a flag about (`trigger`) names nobody who does not appear yet to the player: to no planner, to no writer and in no memory, and the
flag may be set all the same.

    python sdk/python/tests/test_trigger_names.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_known_npcs import KEEPER, KnownCase, card  # noqa: E402
from test_shared_world import KEEPSAKE, LIT, PLAIN, contents, plan, scene, script  # noqa: E402

from theseed.pack import run_audit_report, validate_zone  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.world import World  # noqa: E402

TRIGGER = "玩家打開沈青的密封信"
OPENS = [plan("打開桌上的信", [KEEPER], ["letter_read"]), scene("紙頁翻開，墨跡還沒有乾。", [KEEPER], [(KEEPER, "原來如此。")])]


class TriggerNameTests(KnownCase):
    def letter(self, waits, rule='requires_flags: ["lantern_lit"], ', title="桌上的信") -> None:
        """沈青 waits for the flags `waits`; a quest whose flag is brought about with her letter."""
        card(self.zone_dir("zone-a"), "npc-shen", "沈青", requires=list(waits))
        (self.zone_dir("zone-a") / "quests" / "quest-letter.md").write_text(
            f'---\nquest_id: "q-letter"\ntitle: "{title}"\ntype: "side_story"\nzone_id: "zone-a"\nrecommended_level: 1\nrepeatable: false\n'
            f'flag_rules:\n  letter_read: {{{rule}trigger: "{TRIGGER}"}}\n---\n\n# {title}\n\n桌上放著一封信。\n', "utf-8")
        self.assertEqual(validate_zone(self.pack, "zones/zone-a").errors, [])
        self.reload()

    def sent(self, w, player="alice", replies=PLAIN, line="我做一件事。") -> str:
        """All that a committed turn of that player had its models sent."""
        model = script(*replies)
        result = w.act(player, line, model)
        self.assertTrue(result.committed, result.notes)
        self.flags = result.flags_set
        return str([(c["messages"], c["schema"]) for c in model.calls])

    def test_it_is_told_to_whom_they_appear_and_to_nobody_else(self):
        self.letter(["keepsake_received"])
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        for player in ("alice", "bob"):
            said = self.sent(w, player, LIT) + self.sent(w, player, [PLAIN[0], scene("石階往上，風很冷，沒有人應聲。")])
            self.assertIn("letter_read", said)                                        # it may be set, and is spoken of by its name
            for word in ("沈青", "密封信"):
                self.assertNotIn(word, said)
        self.sent(w, "alice", KEEPSAKE)
        self.assertIn(TRIGGER, self.sent(w, "alice", [PLAIN[0], scene("燈下有一封信，封口的蠟是紅的。")]))
        self.assertNotIn("沈青", self.sent(w, "bob", OPENS, "我打開信。"))
        self.assertEqual(self.flags, ("letter_read",))

    def test_the_flag_they_wait_for_is_not_shut_by_it(self):
        """Their name in the title too: then nobody is told of the quest before, and its flag may be set as ever."""
        for title in ("桌上的信", "沈青的密封信"):
            with self.subTest(title):
                self.letter(["letter_read"], rule="", title=title)
                w = self.make_world(memory=False, save=False)
                self.assertNotIn("沈青", self.sent(w))
                self.assertNotIn("沈青", self.sent(w, replies=OPENS, line="我打開信。"))
                self.assertEqual(self.flags, ("letter_read",))
                self.assertIn("沈青", self.sent(w, replies=[PLAIN[0], scene("門邊多了一個人，衣角還滴著水。")]))

    def test_nor_is_it_in_what_the_turn_is_remembered_by(self):
        self.letter(["keepsake_received"])
        w = self.make_world(memory=True)
        self.sent(w, replies=LIT), self.sent(w, replies=OPENS, line="我打開信。")
        said = self.sent(w, replies=[plan("問起那封信", [KEEPER]), scene("他搖搖頭，看著海面。", [KEEPER], [(KEEPER, "別問了。")])], line="我問船家那封信。")
        self.assertIn("引擎確認成立：letter_read", said)
        self.assertNotIn("沈青", said)

    def test_a_game_of_one_and_a_run_without_a_planner(self):
        self.letter(["keepsake_received"])
        for planner in (True, False):
            session = Session(World(self.zones["zone-a"]), None, plan=planner)
            session.world.flags.add("lantern_lit")
            asked = (lambda: contents(session.planner_messages("我看看。"))) if planner else (lambda: contents(session.messages_for("我看看。")))
            self.assertIn("letter_read", asked())
            self.assertNotIn("沈青", asked())
            session.world.flags.add("keepsake_received")
            self.assertIn(TRIGGER, asked())

    def test_the_audit_tells_the_author(self):
        """A suggestion, not a warning; and none where the rule asks for what they wait for, or for them."""
        note = "quests/quest-letter.md: letter_read: its trigger speaks of 沈青 (npcs/npc-shen.md), who may not appear yet"
        for rule, told in (("", True), ('requires_flags: ["lantern_lit"], ', True), ('requires_flags: ["keepsake_received"], ', False),
                           ('npc_present: ["npc-shen"], ', False)):
            self.letter(["keepsake_received"], rule=rule)
            report = run_audit_report(self.pack, strict=True)
            self.assertEqual((note in report.text, report.failed, report.warnings), (told, 0, 0), rule)


if __name__ == "__main__":
    unittest.main()
