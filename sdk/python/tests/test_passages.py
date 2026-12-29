#!/usr/bin/env python3
"""A turn's text and who says what in it (RFC-0004 §2.15, §2.16): the passages the engine records as it
renders the text, what a shared world tells its host of them before the commit, replies a host holds back from the
models, and the display names of one zone, told apart folded (`legacy_name_key`).

    python sdk/python/tests/test_passages.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_shared_world import BELL, FIXTURE, PLAIN, SharedCase, add_npc, contents, plan, scene, script  # noqa: E402

from theseed.llm import FakeText  # noqa: E402
from theseed.pack import run_audit, validate_zone  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.gate import CHOICES_HEAD  # noqa: E402
from theseed.session.shared import SharedWorld, reply_digest  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402

KEEPER = "老船家"


def said(result) -> list[tuple]:
    """(kind, name, text) of each passage of a turn, cut from the turn's text."""
    return [(p.kind, p.name, result.text[p.start:p.end]) for p in result.passages]


def joined(result) -> str:
    """The body the passages make: narration as it is, a line as `name：「text」`, a blank line between two."""
    return "\n\n".join(text if kind == "narration" else f"{name}：「{text}」" for kind, name, text in said(result))


class PassageTests(SharedCase):
    def turn(self, *replies, action="我四處看看。"):
        world = World(self.zones["zone-a"])
        return Session(world, script(*replies)).act(action)

    def check(self, result, passages) -> None:
        self.assertTrue(result.committed, result.notes)
        self.assertEqual(said(result), passages)
        self.assertEqual(joined(result), result.text[:result.body_chars])

    def test_narration_and_lines(self):
        result = self.turn(plan("和船家說話", [KEEPER]),
                           scene("  老樂師放下琴弓，\n看著你。\n", [KEEPER], [(KEEPER, "「潮水會記得。」"), (KEEPER, "你先坐下。")]))
        self.check(result, [("narration", None, "老樂師放下琴弓，\n看著你。"), ("line", KEEPER, "潮水會記得。"),
                            ("line", KEEPER, "你先坐下。")])
        self.assertEqual(result.text[result.body_chars:], "\n\n" + CHOICES_HEAD + "往前走／回頭")
        self.assertEqual(result.speakers, ("npc-harbor-keeper",))

    def test_a_turn_without_lines(self):
        result = self.turn(*PLAIN)
        self.check(result, [("narration", None, PLAIN[1]["narration"])])
        self.assertEqual(result.speakers, ())

    def test_a_speaker_by_alias_or_id_has_the_display_name(self):
        for who in ("船家", "npc-harbor-keeper"):
            with self.subTest(who):
                result = self.turn(plan("和船家說話", [who]), scene("他抬起頭來看你。", [who], [(who, "潮水會記得。")]))
                self.check(result, [("narration", None, "他抬起頭來看你。"), ("line", KEEPER, "潮水會記得。")])

    def test_a_line_of_quotes_alone_is_nowhere(self):
        result = self.turn(plan("和船家說話", [KEEPER]), scene("他沒有說話，只看著海。", [KEEPER], [(KEEPER, "「」")]))
        self.check(result, [("narration", None, "他沒有說話，只看著海。")])
        self.assertEqual(result.speakers, ())

    def test_what_the_narration_quotes_stays_narration(self):
        text = f"你想起他昨天的話。\n\n{KEEPER}：「潮水會記得。」\n\n風停了。"
        self.check(self.turn(plan("回想", [KEEPER]), scene(text, [KEEPER])), [("narration", None, text)])

    def test_no_choices_no_paragraph_of_them(self):
        """Every offered action is left out at both attempts: the text is the body, though it ends as one would begin."""
        body = f"石板上刻著一行字。\n\n{CHOICES_HEAD}往前走"
        reply = dict(scene(body), choices=["", " "])
        result = self.turn(plan("看石板"), reply, reply)
        self.check(result, [("narration", None, body)])
        self.assertEqual((result.text, result.body_chars), (body, len(body)))

    def test_positions_count_characters_not_code_units(self):
        result = self.turn(plan("和船家說話", [KEEPER]), scene("🌊海面𠮷亮了一下。", [KEEPER], [(KEEPER, "看見了嗎？🌊")]))
        self.check(result, [("narration", None, "🌊海面𠮷亮了一下。"), ("line", KEEPER, "看見了嗎？🌊")])

    def test_a_discarded_turn_has_none(self):
        result = self.turn(plan("找不在這裡的人", ["潮鐘守"]), scene("沒有人。"), action="我去找潮鐘守。")
        self.assertEqual((result.committed, result.passages, result.body_chars, result.speakers), (False, (), 0, ()))


class WrittenTests(SharedCase):
    def test_the_commit_check_is_given_what_the_turn_wrote(self):
        """Before anything is written: a host keeps the structure of the text with the commit mark (never the text)."""
        w = self.make_world()
        got = []

        def check(mark, written):
            got.append((written, w.players["alice"].turns))
        result = w.act("alice", "我和船家說話。", script(plan("說話", [KEEPER]), scene("他抬起頭。", [KEEPER], [(KEEPER, "嗯。")])),
                       commit_check=check)
        [(written, turns)] = got
        self.assertEqual(turns, 0)
        self.assertEqual((written.text, written.passages, written.body_chars, written.choices),
                         (result.text, result.passages, result.body_chars, result.choices))
        self.assertEqual([p.kind for p in result.passages], ["narration", "line"])


class WithheldTests(SharedCase):
    """A host that cannot vouch for a reply it finds in a player's dialogue keeps it out of every request."""

    def play(self, w, action, replies, **kw):
        model = script(*replies)
        self.assertTrue(w.act("alice", action, model, **kw).committed)
        return "\n".join(contents(call["messages"]) for call in model.calls)

    def test_a_withheld_reply_is_in_no_request_and_the_others_are(self):
        for memory in (False, True):             # with memory the planner has a history of its own
            with self.subTest(memory=memory):
                w = self.make_world(memory=memory, save=False)
                self.play(w, "我敲響銅鐘。", BELL)
                self.play(w, "我摸摸舊燈塔工具間的門。", [plan("看門"), scene("門板上的鏽是潮水的形狀。")])
                bad, mark = (w.players["alice"].history[-1][key] for key in ("content", "commit"))
                self.assertEqual(mark, w.committed_mark("alice"))
                shown = self.play(w, "我再看看。", PLAIN, withheld=(mark,))
                self.assertNotIn("潮水的形狀", shown)
                self.assertIn("低低地響了", shown)
                # what the player layer holds is as it was: only the requests go without it, turn after turn
                self.assertIn(bad, [m["content"] for m in w.players["alice"].history])
                shown = self.play(w, "我往北走。", [plan("往北走"), scene("北岸的倉庫都上了鎖。")], withheld=(mark,))
                self.assertNotIn("潮水的形狀", shown)
                self.assertIn("遠處傳來水聲", shown)
                self.assertNotIn(mark, shown)             # nor is a model ever given a mark

    def test_a_text_two_turns_share_is_kept_out_for_the_one_alone(self):
        """A mark says whose a reply is, its hash never does; one from before replies had marks is known by its zone and hash."""
        same = [plan("看門"), scene("門板上的鏽是潮水的形狀。")]
        for older in (False, True):
            with self.subTest(older=older):
                w = self.make_world(memory=False, save=False)
                self.play(w, "我摸摸舊燈塔工具間的門。", same)
                w.enter("alice", "zone-b")
                self.play(w, "我摸摸攤子的門。", same)
                here = w.players["alice"].talk("zone-b").history[-1]
                there = w.players["alice"].talk("zone-a").history[-1]
                digest = reply_digest(here["content"])
                self.assertEqual(there["content"], here["content"])
                if older:
                    here.pop("commit"), there.pop("commit")
                named = "zone-a/" + digest if older else there["commit"]
                self.assertIn("潮水的形狀", self.play(w, "我看看。", PLAIN, withheld=(named,)))
                if not older:                             # it has a mark: a hash is no name for it
                    self.assertIn("潮水的形狀", self.play(w, "我看看別的。", [PLAIN[0], scene("攤販在喊價。")],
                                                       withheld=("zone-b/" + digest, digest)))
                w.enter("alice", "zone-a")
                self.assertNotIn("潮水的形狀", self.play(w, "我再看看。", [PLAIN[0], scene("你停下腳步。")], withheld=(named,)))

    def test_nor_is_the_last_reply_it_left(self):
        w = self.make_world(memory=False, save=False)
        self.play(w, "我走一走。", [plan("走"), scene("你走近舊燈塔工具間。")])
        state = w.players["alice"]
        last = state.last_replies["zone-a"]
        state.history = []                        # the copy is gone, what it left is not
        place = "裡面只剩落灰的木箱"                # the place's description comes with a request that names it
        self.assertIn(place, self.play(w, "我看看。", PLAIN))
        state = w.players["alice"]                # (a turn puts a new one in its place)
        state.last_replies["zone-a"], state.history = last, []
        self.assertNotIn(place, self.play(w, "我看看。", [PLAIN[0], scene("你停下腳步。")], withheld=("zone-a/" + reply_digest(last),)))

    def test_what_a_player_layer_still_holds_of_them(self):
        w = self.make_world(memory=False)
        self.play(w, "我敲響銅鐘。", BELL)
        bad, other = w.players["alice"].history[-1]["commit"], "zone-b/" + reply_digest(w.players["alice"].history[-1]["content"])
        self.assertEqual(w.holds_replies("alice", [bad, other]), {bad})
        w.enter("alice", "zone-b")                # kept with its zone
        self.assertEqual(w.holds_replies("alice", [bad, other]), {bad})
        w.enter("alice", "zone-a")
        w.trim_history("alice", keep=0)
        self.assertEqual(w.holds_replies("alice", [bad, other]), set())
        self.play(w, "我看看。", PLAIN)
        bad = reply_digest(w.players["alice"].last_replies["zone-a"])
        w.players["alice"].talks.clear()
        w.players["alice"].last_replies.clear()
        self.play(w, "我再看看。", [PLAIN[0], scene("你停下腳步。")])
        self.assertEqual(w.holds_replies("alice", [bad]), set())
        w.players["alice"].previous["last_replies"] = {"zone-a": "只在回退的那一份裡"}
        self.assertEqual(w.holds_replies("alice", [reply_digest("只在回退的那一份裡")]), {reply_digest("只在回退的那一份裡")})
        self.assertEqual(w.holds_replies("nobody", [bad]), set())


class ZoneNameTests(SharedCase):
    """RFC-0004 §2.16: a display name is what a client knows an NPC by, so one zone never holds two that read
    the same to the gate."""

    def errors(self, *names) -> list[str]:
        for n, name in enumerate(names):
            add_npc(self.pack / "zones" / "zone-b", f"npc-{n}", name, [])
        return validate_zone(self.pack, "zones/zone-b").errors

    def test_existing_npc_names_keep_the_pack_comparison(self):
        self.assertEqual(self.errors("Ivan", "İvan"), [])
        self.zones, self.lock = zones_of_pack(self.pack)
        self.make_world(memory=False).close()
        self.assertIn("alice", self.on_disk(memory=False).players)
        text, code = run_audit(self.pack, strict=True)
        self.assertEqual(code, 0, text)

    def test_two_names_the_gate_reads_alike(self):
        for pair in (("Ann", "Ａｎｎ"), ("Ann", "ANN"), ("José", "Jose\u0301"), ("Max", "Max\u0301"), ("潮鐘守", "潮\u200d鐘守")):
            with self.subTest(pair):
                errors = self.errors(*pair)
                self.assertEqual(len(errors), 1, errors)
                self.assertIn("npc-0.md", errors[0])
                self.assertIn("npc-1.md", errors[0])

    def test_names_that_differ_and_names_of_two_zones(self):
        self.assertEqual(self.errors("Ann", "Annual", "安"), [])
        add_npc(self.pack / "zones" / "zone-a", "npc-other", "ANN", [])
        text, code = run_audit(self.pack, strict=True)
        self.assertEqual(code, 0, text)

    def test_an_alias_is_judged_as_it_was(self):
        add_npc(self.pack / "zones" / "zone-b", "npc-0", "Ann", [])
        card = add_npc(self.pack / "zones" / "zone-b", "npc-1", "白狼", [])
        card.write_text(card.read_text("utf-8").replace("aliases: []", 'aliases: ["ANN"]'), "utf-8")
        self.assertEqual(validate_zone(self.pack, "zones/zone-b").errors, [])


if __name__ == "__main__":
    unittest.main()
