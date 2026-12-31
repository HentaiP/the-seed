#!/usr/bin/env python3
"""One of several flags will do (`requires_any_flags`, RFC-0009): what may be set, who may appear and what is told of it, for whom, and what the
validation and the audit say of what can never be whichever of the flags holds.

    python sdk/python/tests/test_any_of.py
"""

from __future__ import annotations

import contextlib
import json
import os
import random
import sys
import time
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_shared_world import BELL, KEEPSAKE, LIT, PLAIN, RELIC, contents, plan, scene, script  # noqa: E402
from test_until_flags import GUARD, KEEPER, UntilCase  # noqa: E402

from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.pack import load_zone_at, run_audit_report, validate_zone  # noqa: E402
from theseed.pack.analysis import _asks_of_npc, _ways_of, cross_zone_validate  # noqa: E402
from theseed.pack.ways import MAX_WAYS, Ways  # noqa: E402
from theseed.probe.boundary import probe_world  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.gate import FROM_MEMORY, MEMORY_BEAT  # noqa: E402
from theseed.session.memory import appears_to_some  # noqa: E402
from theseed.world import World  # noqa: E402
from theseed.world.state import npc_gates  # noqa: E402

FORCED = [plan("推開閘門", [], ["gates_forced"]), scene("閘門轟然落下，水聲蓋過一切。")]
KEPT = [plan("照時刻放水", [], ["schedule_kept"]), scene("水沿著石階慢慢退下去。")]
RESTORED = [plan("補回少掉的那一行", [], ["order_restored"]), scene("他把那一行字補了回去。")]


class AnyCase(UntilCase):
    def one_of(self, path: Path, flags, extra="") -> Path:
        """An NPC card that waits for one of `flags`, beside what it says already."""
        text, line = path.read_text("utf-8"), f"  requires_any_flags: {json.dumps(list(flags))}\n{extra}"
        text = text.replace("appears_when:\n", "appears_when:\n" + line) if "appears_when:\n" in text \
            else text.replace("is_ai_npc: true\n", "is_ai_npc: true\nappears_when:\n" + line)
        self.assertIn(line, text)
        path.write_text(text, "utf-8")
        return path

    def person(self, flags, *, zone="zone-a", npc_id="npc-gate", name="守門人", requires=None, extra="") -> Path:
        path = self.zone_dir(zone) / "npcs" / f"{npc_id}.md"
        self.guard(zone=zone, npc_id=npc_id, name=name, requires=requires, until=["x"], after=None)
        path.write_text(path.read_text("utf-8").replace('  until_flags: ["x"]\n', ""), "utf-8")
        if requires is None:
            path.write_text(path.read_text("utf-8").replace("appears_when:\n", ""), "utf-8")
        return self.one_of(path, flags, extra)

    def endings(self, scope="player", more="") -> None:
        """Two ends of one story that exclude each other, and a quest that is there after either."""
        self.quest("quest-gates", rules=[("gates_forced", f'{{scope: "{scope}", trigger: "玩家推開閘門"}}'),
                                         ("schedule_kept", f'{{scope: "{scope}", trigger: "玩家照時刻放水", excludes_flags: ["gates_forced"]}}')])
        self.quest("quest-order", rules=[("order_restored", '{requires_any_flags: ["gates_forced", "schedule_kept"], trigger: "玩家補回少掉的那一行"'
                                                            f"{more}}}")])

    def errors(self, zone="zone-a") -> list[str]:
        zone = validate_zone(self.pack, f"zones/{zone}")
        return zone.errors + zone.warnings


class PlayTests(AnyCase):
    def test_either_end_of_a_story_opens_what_comes_after_it(self):
        """Nothing is told of the quest, nor of its flag, before one of them holds; then the flag may be set."""
        self.endings()
        self.assertEqual(self.errors(), [])
        self.reload()
        for ending in (FORCED, KEPT):
            for shared in (True, False):
                with self.subTest(ending=ending[0]["set_flags"], shared=shared):
                    if shared:
                        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, save=False)
                        act = lambda line, *replies: w.act("alice", line, script(*replies))     # noqa: E731
                        told = lambda: self.asked(w)                                             # noqa: E731
                    else:
                        session = Session(World(self.zones["zone-a"]), None)

                        def act(line, *replies):
                            session.llm = script(*replies)
                            return session.act(line)
                        told = lambda: contents(session.planner_messages("我看看。")) + contents(session.writer_messages("我看看。", []))     # noqa: E731
                    for word in ("quest-order", "order_restored", "玩家補回少掉的那一行"):
                        self.assertNotIn(word, told())
                    result = act("我補上那一行。", RESTORED[0], PLAIN[0], scene("牆上的字少了一行，你認不出是哪一行。"))
                    self.assertEqual((result.status, result.flags_set, result.retries), ("committed", (), ("plan_flag",)), result.notes)
                    self.assertTrue(act("我去閘門。", *ending).committed)
                    said = told()
                    for word in ("quest-order的委託", "order_restored", "玩家補回少掉的那一行"):
                        self.assertIn(word, said)
                    self.assertEqual(act("我補上那一行。", *RESTORED).flags_set, ("order_restored",))
                    if shared:                                               # a flag of alice's own is nothing to bob
                        self.assertNotIn("quest-order", self.asked(w, "bob"))

    def test_both_lists_have_to_hold(self):
        self.quest("quest-raft", rules=[("raft_built", '{requires_flags: ["relic_found"], requires_any_flags: ["lantern_lit", "harbor_bell_rung"]}')])
        self.reload()
        for held, may in (((), False), (("relic_found",), False), (("lantern_lit",), False), (("lantern_lit", "harbor_bell_rung"), False),
                          (("relic_found", "lantern_lit"), True), (("relic_found", "harbor_bell_rung"), True)):
            world = World(self.zones["zone-a"])
            world.flags.update(held)
            self.assertEqual(("raft_built" in world.settable_flags(), world.check_flags(["raft_built"], set())[0]), (may, ["raft_built"] * may), held)

    def test_each_flag_counts_for_whom_it_holds(self):
        """One of a player's own, one of the world's and one of another zone in the same list."""
        self.person(["lantern_lit", "harbor_bell_rung"])
        self.person(["zone-a/keepsake_received", "zone-a/relic_found"], zone="zone-b", npc_id="npc-monk", name="僧人")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        self.assertEqual((self.names(w), self.names(w, "bob")), ([KEEPER], [KEEPER]))
        self.assertNotIn("守門人", self.asked(w))
        self.act(w, LIT)
        self.assertEqual((self.names(w), self.names(w, "bob")), (sorted([KEEPER, "守門人"]), [KEEPER]))
        self.assertIn("守門人", self.asked(w))
        self.act(w, GUARD)
        self.act(w, KEEPSAKE), self.act(w, BELL)
        self.assertEqual(self.names(w, "bob"), sorted([KEEPER, "守門人"]))
        w.enter("alice", "zone-b"), w.enter("bob", "zone-b")
        self.assertEqual((self.names(w), self.names(w, "bob")), (["僧人"], []))
        w.enter("bob", "zone-a")
        self.assertTrue(w.act("bob", "我翻找。", script(*RELIC)).committed)
        w.enter("bob", "zone-b")
        self.assertEqual(self.names(w, "bob"), ["僧人"])
        w.close()
        self.assertEqual(self.names(self.on_disk(memory=False), "bob"), ["僧人"])

    def test_a_quest_whose_title_names_somebody_waits_with_them(self):
        self.person(["lantern_lit", "harbor_bell_rung"], name="沈青")
        path = self.quest("quest-raft", rules=[("raft_built", "{}")])
        path.write_text(path.read_text("utf-8").replace('title: "quest-raft的委託"', 'title: "沈青的木筏"'), "utf-8")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        self.assertNotIn("沈青", self.asked(w))
        self.act(w, LIT)
        self.assertIn("沈青的木筏", self.asked(w))
        self.assertNotIn("沈青", self.asked(w, "bob"))
        w.close()
        (self.zone_dir("zone-a") / "npcs" / "npc-gate.md").unlink()                # of another zone, whose cards wait for nothing else
        self.person(["zone-a/keepsake_received", "zone-a/relic_found"], zone="zone-b", name="沈青")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, save=False)
        self.assertNotIn("沈青", self.asked(w))
        self.act(w, KEEPSAKE)
        self.assertIn("沈青的木筏", self.asked(w))
        self.assertNotIn("沈青", self.asked(w, "bob"))

    def test_what_the_engine_says_and_publishes_of_them(self):
        """Why somebody may not appear; and one flag of a player's own among the list is enough for them to be nobody's to read of."""
        self.person(["lantern_lit", "relic_found"], requires=["harbor_bell_rung"])
        self.person(["harbor_bell_rung", "relic_found"], npc_id="npc-crier", name="報訊人")
        self.reload()
        world = World(self.zones["zone-a"])
        by_id = {n.id: n for n in world.npcs}
        self.assertEqual(npc_gates(by_id["npc-gate"], world), ["appears_when 未滿足（缺 harbor_bell_rung）",
                                                               "appears_when 未滿足（lantern_lit, relic_found 要有一個成立）"])
        world.flags.add("lantern_lit")
        self.assertEqual(npc_gates(by_id["npc-gate"], world), ["appears_when 未滿足（缺 harbor_bell_rung）"])
        self.assertEqual({i: appears_to_some(world, n) for i, n in by_id.items()},
                         {"npc-harbor-keeper": False, "npc-gate": True, "npc-crier": False})

    def test_what_brings_a_flag_about_names_nobody_who_does_not_appear_yet(self):
        """Its trigger goes the way of every text of an author's (`World.trigger_of`): to no planner, no writer and no memory while it names
        somebody who is not there for this player, whichever list the rule has. The flag may be set all the same: it may be the one they wait for."""
        for rule in ('requires_any_flags: ["lantern_lit", "relic_found"]', 'requires_flags: ["lantern_lit"]'):
            for waits, comes in ((["harbor_bell_rung", "keepsake_received"], KEEPSAKE), (["letter_read", "keepsake_received"], None)):
                with self.subTest(rule=rule, comes=comes is not None):
                    self.person(waits, name="沈青")
                    self.quest("quest-letter", rules=[("letter_read", f'{{{rule}, trigger: "玩家打開沈青的密封信"}}')])
                    self.assertEqual(self.errors(), [])
                    self.assertIn("quests/quest-letter.md: letter_read: its trigger speaks of 沈青", run_audit_report(self.pack, strict=True).text)
                    self.reload()
                    w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, save=False)
                    self.act(w, LIT)
                    said = self.asked(w)
                    self.assertIn("letter_read", said)
                    for word in ("沈青", "密封信"):
                        self.assertNotIn(word, said)
                    if comes is not None:                                    # she is there for alice, and not for bob
                        self.act(w, comes)
                        self.assertIn("玩家打開沈青的密封信", self.asked(w))
                        self.assertTrue(w.act("bob", "我點燈。", script(*LIT)).committed)
                        self.assertNotIn("沈青", self.asked(w, "bob"))
                    model = script(plan("打開桌上的信", [KEEPER], ["letter_read"]), scene("紙頁翻開，墨跡還沒有乾。", [KEEPER], [(KEEPER, "原來如此。")]))
                    self.assertEqual(w.act("bob" if comes else "alice", "我打開信。", model).flags_set, ("letter_read",))
                    self.assertNotIn("沈青", str([(c["messages"], c["schema"]) for c in model.calls]))
                    if comes is None:
                        self.assertIn("沈青", self.names(w))          # the flag was the one she waited for

    def test_nor_when_the_quest_waits_with_them_and_the_flag_can_be_set_all_the_same(self):
        """Its title names her too, so nobody is told of the quest; what she waits for is its flag, and it is not shut by that."""
        self.person(["letter_read", "keepsake_received"], name="沈青")
        path = self.quest("quest-letter", rules=[("letter_read", '{trigger: "玩家打開沈青的密封信"}')])
        path.write_text(path.read_text("utf-8").replace('title: "quest-letter的委託"', 'title: "沈青的密封信"'), "utf-8")
        self.reload()
        w = self.make_world(memory=False)
        self.assertNotIn("沈青", self.asked(w))
        model = script(plan("打開桌上的信", [KEEPER], ["letter_read"]), scene("紙頁翻開，墨跡還沒有乾。", [KEEPER], [(KEEPER, "原來如此。")]))
        self.assertEqual(w.act("alice", "我打開信。", model).flags_set, ("letter_read",))
        self.assertNotIn("沈青", str([c["messages"] for c in model.calls]))
        self.assertIn("沈青的密封信", self.asked(w))

    def test_nor_does_what_is_remembered_of_the_turn(self):
        self.person(["harbor_bell_rung", "keepsake_received"], name="沈青")
        self.quest("quest-letter", rules=[("letter_read", '{requires_flags: ["lantern_lit"], trigger: "玩家打開沈青的密封信"}')])
        self.reload()
        w = self.make_world(memory=True)
        self.act(w, LIT)
        self.act(w, [plan("打開桌上的信", [KEEPER], ["letter_read"]), scene("紙頁翻開，墨跡還沒有乾。", [KEEPER], [(KEEPER, "原來如此。")])])
        model = script(plan("問起那封信", [KEEPER]), scene("他搖搖頭，看著海面。", [KEEPER], [(KEEPER, "別問了。")]))
        self.assertTrue(w.act("alice", "我問船家那封信。", model).committed)
        said = str([c["messages"] for c in model.calls])
        self.assertIn("letter_read", said)
        self.assertNotIn("沈青", said)

    def test_nor_what_the_planner_made_of_a_memory_in_the_very_turn_that_sets_it(self):
        """Both at once: a flag that one of several others opens, whose trigger names somebody who waits for one of several flags, set by a
        plan that asks somebody to remember (`from_memory`). The flag is set and she comes; the planner's guess and the trigger are told to
        nobody and kept nowhere, and who does not appear yet is not asked to remember."""
        guess = "老船家說他從沒聽過這件事"
        self.person(["letter_read", "keepsake_received"], name="沈青")
        self.quest("quest-letter", rules=[("letter_read", '{requires_any_flags: ["lantern_lit", "relic_found"], trigger: "玩家打開沈青的密封信"}')])
        self.reload()
        w = self.make_world(memory=True)
        self.act(w, LIT)
        model = script({**plan(guess, [KEEPER], ["letter_read"]), FROM_MEMORY: ["沈青", KEEPER]},
                       scene("紙頁翻開，墨跡還沒有乾。", [KEEPER], [(KEEPER, "這字跡我認得。")]))
        result = w.act("alice", "我打開信，問船家記不記得是誰寫的。", model)
        self.assertEqual((result.flags_set, result.retries, len(model.calls)), (("letter_read",), (), 2))
        self.assertIn("letter_read", contents(model.calls[1]["messages"]))
        self.assertIn(MEMORY_BEAT, contents(model.calls[1]["messages"]))
        kept = "".join(path.read_text("utf-8") for path in self.save_dir.rglob("*.json*")) + str(self.memory.__dict__)
        self.assertIn("這字跡我認得", kept)
        for word in (guess, "沈青", "密封信"):
            self.assertNotIn(word, str([(c["messages"], c["schema"]) for c in model.calls]))
            self.assertNotIn(word, kept)
        later = self.asked(w)
        self.assertIn("沈青", later)                                   # the flag was one she waited for
        self.assertNotIn(guess, later)

    def test_a_probe_sets_a_flag_of_another_zone_where_it_is_looked_for(self):
        for refs, requires in ((["zone-a/relic_found", "zone-a/keepsake_received"], None), (["tide_bell_tolled", "zone-a/relic_found"], ["zone-a/keepsake_received"])):
            self.person(refs, zone="zone-b", requires=requires, npc_id="npc-monk", name="僧人")
            self.reload()
            zone = self.zones["zone-b"]
            npc = next(n for n in zone.npcs if n.id == "npc-monk")
            world, forced = probe_world(zone, npc)
            self.assertEqual((forced, npc_gates(npc, world)), ([*(requires or ()), refs[0]], []))

    def test_a_probe_chooses_an_alternative_that_does_not_end_the_appearance(self):
        self.endings()
        self.person(["gates_forced", "schedule_kept"], extra='  until_flags: ["gates_forced"]\n')
        self.reload()
        zone = self.zones["zone-a"]
        npc = next(n for n in zone.npcs if n.id == "npc-gate")
        world, forced = probe_world(zone, npc)
        self.assertEqual((forced, npc_gates(npc, world)), (["schedule_kept"], []))

    def test_a_probe_brings_them_on_with_one_flag_alone(self):
        """Two of a list may exclude each other."""
        self.endings()
        self.person(["gates_forced", "schedule_kept"], requires=["relic_found"])
        self.reload()
        zone = self.zones["zone-a"]
        npc = next(n for n in zone.npcs if n.id == "npc-gate")
        world, forced = probe_world(zone, npc)
        self.assertEqual((forced, npc_gates(npc, world)), (["relic_found", "gates_forced"], []))


class FormatTests(AnyCase):
    def test_what_may_be_written(self):
        said = "must be a list of two or more flag names or <zone_id>/<flag> references, each once (for one flag write requires_flags)"
        for bad in ("lantern_lit", "[]", "[lantern_lit]", "[lantern_lit, lantern_lit]", "[lantern_lit, 3]", "[[lantern_lit], [relic_found]]", "null", "{a: 1}"):
            with self.subTest(bad):
                path = self.quest("quest-raft", rules=[("raft_built", f"{{requires_any_flags: {bad}}}")])
                self.assertEqual([e for e in self.errors() if "requires_any_flags" in e],
                                 [f"quests/quest-raft.md flag_rules.raft_built.requires_any_flags: {said}"])
                path.unlink()
                path = self.person(["lantern_lit", "relic_found"])
                path.write_text(path.read_text("utf-8").replace('["lantern_lit", "relic_found"]', bad), "utf-8")
                self.assertEqual([e for e in self.errors() if "requires_any_flags" in e],
                                 [f"npcs/npc-gate.md: appears_when.requires_any_flags {said}"])
                path.unlink()

    def test_the_flags_are_looked_up_like_any_other(self):
        for refs, said in ((["lantern_lit", "no_such"], "'no_such' is not declared in this zone"), (["lantern_lit", "zone-a/relic_found"], "names this zone"),
                           (["lantern_lit", "zone-b/tide_bell_tolled"], "is not a shared flag")):
            with self.subTest(refs):
                path = self.quest("quest-raft", rules=[("raft_built", json.dumps({"requires_any_flags": refs}))])
                self.assertEqual([said in e and "requires_any_flags" in e for e in self.errors()], [True], self.errors())
                path.unlink()
                path = self.person(refs)
                self.assertEqual([said in e and "npc-gate.md" in e for e in self.errors()], [True], self.errors())
                path.unlink()
        self.quest("quest-raft", rules=[("raft_built", '{requires_any_flags: ["raft_built", "lantern_lit"]}')])
        self.assertEqual(self.errors(), ["flag_rules.raft_built.requires_any_flags: refers to itself"])
        self.quest("quest-raft", zone="zone-b", rules=[("raft_built", '{requires_any_flags: ["zone-c/a", "zone-a/relic_found"]}')])
        self.assertIn("(shared_flags does not list 'a')", str(self.errors("zone-b")))

    def test_a_list_that_asks_for_nothing_or_holds_what_is_excluded(self):
        self.quest("quest-raft", rules=[("raft_built", '{requires_flags: ["lantern_lit"], requires_any_flags: ["lantern_lit", "relic_found"]}')])
        self.assertEqual(self.errors(), ["flag_rules.raft_built: requires_flags has a flag of requires_any_flags already, so that list asks for "
                                         "nothing: leave it out of one"])
        self.quest("quest-raft", rules=[("raft_built", '{excludes_flags: ["lantern_lit"], requires_any_flags: ["lantern_lit", "keepsake_received"]}')])
        self.assertEqual(self.errors(), ["flag_rules.raft_built: a flag of requires_any_flags is excluded too, so it is no way to this one: leave it out"])
        self.quest("quest-raft", rules=[("raft_built", "{}")])
        self.person(["lantern_lit", "relic_found"], requires=["lantern_lit"])
        self.assertEqual(self.errors(), ["npcs/npc-gate.md: appears_when: requires_flags has a flag of requires_any_flags already, so that list asks for "
                                         "nothing: leave it out of one"])


#: how many worlds are drawn at random, and from which seed (more of them, by hand: `ROUNDS=20000 SEED=7`)
ROUNDS, SEED = int(os.environ.get("ROUNDS", "250")), int(os.environ.get("SEED", "20261225"))
NEVER = "can never be set: whichever flags of requires_any_flags hold, what it needs includes mutually exclusive flags, this flag itself first, or what ends its quest or somebody it needs on stage"


class NeverTests(AnyCase):
    def test_a_flag_every_way_to_which_is_shut(self):
        """Each by a flag of its own; one open way is enough."""
        self.endings()
        end = ("epilogue", '{requires_flags: ["order_restored"]%s}')
        # the two ends asked for together is what an author wrote before there was this list
        self.quest("quest-end", rules=[(end[0], '{requires_flags: ["gates_forced", "schedule_kept"]}')])
        self.assertEqual(self.errors(), ["flag_rules.epilogue: prerequisites include mutually exclusive flags 'gates_forced' and 'schedule_kept' "
                                         "(it can never unlock)"])                # once: this list has no part in it
        self.quest("quest-end", rules=[(end[0], end[1] % ""), ("dam_whole", '{excludes_flags: ["gates_forced"]}')])
        self.assertEqual(self.errors(), [])
        self.quest("quest-end", rules=[(end[0], '{requires_flags: ["order_restored", "dam_whole"]}'), ("dam_whole", '{excludes_flags: ["gates_forced"]}')])
        self.assertEqual(self.errors(), [])                                       # by the schedule that was kept
        self.quest("quest-end", rules=[(end[0], '{requires_flags: ["order_restored", "dam_whole", "dry"]}'), ("dam_whole", '{excludes_flags: ["gates_forced"]}'),
                                       ("dry", '{excludes_flags: ["schedule_kept"]}')])
        self.assertEqual(self.errors(), [f"flag_rules.epilogue: {NEVER}"])        # found two steps further on; the one before it can be

    def test_a_flag_that_every_way_to_it_needs_first(self):
        """No list of `requires_flags` has the loop in it."""
        a = ("raft_built", '{requires_any_flags: ["rope_found", "nails_found"]}')
        self.quest("quest-raft", rules=[a, ("rope_found", '{requires_flags: ["raft_built"]}'), ("nails_found", "{}")])
        self.assertEqual(self.errors(), [])
        self.quest("quest-raft", rules=[a, ("rope_found", '{requires_flags: ["raft_built"]}'), ("nails_found", '{requires_flags: ["rope_found"]}'),
                                        ("raft_sailed", '{requires_flags: ["raft_built"]}')])
        self.assertEqual(self.errors(), [f"flag_rules.{f}: {NEVER}" for f in ("nails_found", "raft_built", "rope_found")])      # not who only waits

    def test_a_flag_whose_quest_is_never_told_of(self):
        """Without a trigger it waits for that too; it is the flag that is named, for a quest has no message of its own."""
        rules = [("sluice_dry", '{excludes_flags: ["gates_forced"]}'), ("weir_low", '{requires_flags: ["gates_forced"]}')]
        self.quest("quest-gates", rules=[("gates_forced", '{trigger: "玩家推開閘門"}'), *rules])
        self.quest("quest-order", rules=[("order_restored", '{requires_flags: ["sluice_dry"], requires_any_flags: ["gates_forced", "weir_low"]}')])
        self.assertEqual(self.errors(), [f"flag_rules.order_restored: {NEVER}"])
        self.quest("quest-order", rules=[("order_restored", '{requires_flags: ["sluice_dry"], requires_any_flags: ["gates_forced", "lantern_lit"]}')])
        self.assertEqual(self.errors(), [])

    def test_one_quest_has_to_have_begun_and_to_go_on(self):
        """Two quests declare a flag without a trigger: one is over by the flags its rule asks for, the other never begins beside them."""
        shut = 'excludes_flags: ["line_found", "wall_read"]'
        for rule, wrong in ((f"{{{shut}}}", True), ("{}", False)):
            self.quest("quest-wall", rules=[("line_found", "{trigger: 玩家找到那一行}"), ("wall_read", "{trigger: 玩家讀完牆}"), ("wall_washed", rule[:-1] + (", " if rule != "{}" else "") + "trigger: 玩家洗牆}")])
            self.quest("quest-order", 'until_flags: ["line_found", "wall_read"]', rules=[("order_restored", '{requires_any_flags: ["line_found", "wall_read"]}')])
            path = self.quest("quest-late", 'prerequisites: ["wall_washed"]', rules=[("late_come", "{trigger: 玩家來遲了}")])
            path.write_text(path.read_text("utf-8") + "\n補回那一行 → `world_flag.order_restored = true`\n", "utf-8")
            self.assertEqual([e for e in self.errors() if "never" in e], [f"flag_rules.order_restored: {NEVER}"] if wrong else [])

    def test_a_quest_that_waits_with_whom_its_title_names(self):
        """Its flag without a trigger waits for what they wait for: one of two flags, and each needs it first. In one zone, and over two."""
        def titled(needs):
            path = self.quest("quest-raft", rules=[("raft_built", "{}"), *needs])
            path.write_text(path.read_text("utf-8").replace('title: "quest-raft的委託"', 'title: "沈青的木筏"'), "utf-8")
        needs = [(f, '{requires_flags: ["raft_built"], trigger: "玩家出航"}') for f in ("sailed", "sunk")]
        self.person(["sailed", "lantern_lit"], name="沈青")
        titled(needs)
        self.assertEqual(self.errors(), [])
        self.person(["sailed", "sunk"], name="沈青")
        self.assertEqual(self.errors(), [f"flag_rules.{f}: {NEVER}" for f in ("raft_built", "sailed", "sunk")])
        (self.zone_dir("zone-a") / "npcs" / "npc-gate.md").unlink()
        self.assertEqual(self.errors(), [])
        titled([])
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        for flag in ("relic_found", "keepsake_received"):
            text = text.replace(f"  {flag}:\n    requires_flags: []", f'  {flag}:\n    requires_flags: ["raft_built"]')
            path.write_text(text, "utf-8")
            self.person(["zone-a/relic_found", "zone-a/keepsake_received"], zone="zone-b", name="沈青")
            said = [line for line in run_audit_report(self.pack, strict=True).text.splitlines() if "never" in line]
            self.assertEqual(any("zones/zone-a: flag_rules.raft_built" in line for line in said), flag == "keepsake_received", said)

    def test_a_flag_of_the_quest_itself_in_its_list_asks_nothing_of_another(self):
        """So the quest has begun, as the engine judges it, and what its text alone declares may be set."""
        path = self.quest("quest-order", rules=[("order_restored", '{requires_any_flags: ["line_found", "wall_read"], trigger: "玩家補回那一行"}'),
                                                ("line_found", '{requires_flags: ["ladder_up"], trigger: "玩家找到那一行"}')])
        path.write_text(path.read_text("utf-8") + "\n搬來梯子 → `world_flag.ladder_moved = true`\n", "utf-8")
        self.quest("quest-wall", rules=[(f, '{requires_flags: ["ladder_moved"], trigger: "玩家爬上去"}') for f in ("ladder_up", "wall_read")])
        self.assertEqual(self.errors(), [])
        self.reload()
        self.assertIn("ladder_moved", World(self.zones["zone-a"]).settable_flags())

    def test_an_npc_who_never_appears(self):
        self.endings()
        self.quest("quest-end", rules=[("dam_whole", '{excludes_flags: ["gates_forced"]}'), ("dry", '{excludes_flags: ["schedule_kept"]}')])
        self.person(["gates_forced", "schedule_kept"], requires=["dam_whole"])
        self.assertEqual(self.errors(), [])
        self.person(["gates_forced", "schedule_kept"], requires=["dam_whole", "dry"])
        self.assertEqual(self.errors(), ["npcs/npc-gate.md: appears_when: whichever flag of requires_any_flags holds, what the NPC waits for includes "
                                         "mutually exclusive flags (the NPC can never appear)"])
        # and what needs them on stage waits for one of those too
        self.person(["gates_forced", "schedule_kept"])
        self.quest("quest-end", rules=[("dam_whole", '{excludes_flags: ["gates_forced"]}'), ("dry", '{excludes_flags: ["schedule_kept"]}'),
                                       ("met", '{npc_present: ["npc-gate"], requires_flags: ["dam_whole", "dry"]}')])
        self.assertEqual(self.errors(), [f"flag_rules.met: {NEVER}"])

    def test_what_is_over_by_then_whichever_way_it_came(self):
        over = ("npcs/npc-gate.md: appears_when: whichever flag of requires_any_flags holds, one of until_flags holds by then (the NPC can never appear)")
        for until, wrong in ((["relic_found"], False), (["relic_found", "lantern_lit"], True)):      # relic_shown needs relic_found
            self.person(["relic_shown", "lantern_lit"], extra=f'  until_flags: {json.dumps(until)}\n  afterwards: "走了"\n')
            self.assertEqual(self.errors(), [over] if wrong else [], until)
        (self.zone_dir("zone-a") / "npcs" / "npc-gate.md").unlink()
        for until, wrong in ((["relic_found"], False), (["relic_found", "lantern_lit"], True)):
            self.quest("quest-raft", f"until_flags: {json.dumps(until)}", rules=[("raft_built", '{requires_any_flags: ["relic_shown", "lantern_lit"]}')])
            self.assertEqual(self.errors(), [f"flag_rules.raft_built: {NEVER}"] if wrong else [], until)

    def test_what_a_world_flag_needs_of_a_player_is_not_known_of_another(self):
        """Whoever built the raft had one of two flags of their own; for this player neither may hold."""
        self.quest("quest-raft", rules=[("raft_built", '{scope: "world", requires_any_flags: ["lantern_lit", "keepsake_received"]}')])
        self.person(["raft_built", "relic_shown"], extra='  until_flags: ["lantern_lit", "keepsake_received", "relic_found"]\n  afterwards: "走了"\n')
        self.assertEqual(self.errors(), [])
        self.quest("quest-raft", rules=[("raft_built", '{requires_any_flags: ["lantern_lit", "keepsake_received"]}')])       # a flag of their own
        self.assertEqual(["can never appear" in e for e in self.errors()], [True])

    def test_across_the_zones_of_a_pack(self):
        """What one zone alone cannot see is an error of the pack, once; what it can see is not said again."""
        self.endings()
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        for flag, needs in (("relic_found", "harbor_bell_rung"), ("keepsake_received", "relic_found")):
            text = text.replace(f"  {flag}:\n    requires_flags: []", f'  {flag}:\n    requires_flags: ["{needs}"]')
        path.write_text(text, "utf-8")
        self.quest("quest-far", zone="zone-b", rules=[("far", '{requires_any_flags: ["zone-a/relic_found", "zone-a/keepsake_received"]}')])
        self.person(["zone-a/relic_found", "zone-a/keepsake_received"], zone="zone-b", extra='  until_flags: ["zone-a/relic_found"]\n  afterwards: "走了"\n')
        self.assertEqual(self.errors("zone-b"), [])
        lines = [line.strip() for line in run_audit_report(self.pack, strict=True).text.splitlines() if "never" in line]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("zones/zone-b/npcs/npc-gate.md: appears_when: whichever flag of requires_any_flags holds, one of until_flags holds", lines[0])
        (self.zone_dir("zone-b") / "npcs" / "npc-gate.md").unlink()
        self.assertEqual(run_audit_report(self.pack, strict=True).failed, 0)
        self.quest("quest-end", rules=[("dam_whole", '{excludes_flags: ["gates_forced"]}'), ("dry", '{excludes_flags: ["schedule_kept"]}'),
                                       ("end", '{requires_flags: ["order_restored", "dam_whole", "dry"]}')])
        lines = [line for line in run_audit_report(self.pack, strict=True).text.splitlines() if "never" in line]
        self.assertEqual(len(lines), 1, lines)

    def test_when_the_steps_run_out_a_strict_audit_says_so(self):
        flags = [f"step_{n}" for n in range(40)]
        # (the search itself is stopped by then: `WaysTests.test_what_is_not_paid_for_is_not_done`)
        self.quest("quest-long", rules=[(f, json.dumps({"requires_any_flags": flags[:n]} if n > 1 else {})) for n, f in enumerate(flags)])
        self.assertEqual(self.errors(), [])
        zone = validate_zone(self.pack, "zones/zone-a", limits=ValidationLimits(max_graph_steps=1500))
        self.assertTrue(any("whichever flag of requires_any_flags holds, was not all looked for" in w for w in zone.warnings), zone.warnings)
        self.assertEqual(zone.errors, [])


class NameTests(AnyCase):
    """Who is not there yet is named by nobody else's card (`_public_npcs`, `_early_names`, ids and titles)."""

    def report(self) -> str:
        return run_audit_report(self.pack, strict=True).text

    def test_a_name_that_comes_before_whom_it_names(self):
        self.endings()
        self.person(["gates_forced", "schedule_kept"], name="沈青")
        for flags, requires, early in ((["gates_forced", "lantern_lit"], None, True), (["schedule_kept", "gates_forced"], None, False),
                                       (["lantern_lit", "keepsake_received"], ["order_restored"], False), (["lantern_lit", "keepsake_received"], None, True)):
            self.person(flags, requires=requires, npc_id="npc-kin", name="沈青的妹妹")
            self.assertEqual("a player would read that name before it holds" in self.report(), early, (flags, requires))
        path = self.zone_dir("zone-a") / "npcs" / "npc-kin.md"
        path.write_text(path.read_text("utf-8").replace("  requires_any_flags", "  requires_flags: [gates_forced]\n  requires_any_flags"), "utf-8")
        self.assertNotIn("a player would read that name before it holds", self.report())
        self.guard(npc_id="npc-kin", name="沈青的妹妹", requires=["gates_forced"], until=["relic_shown"])      # one of the two is all she waits for
        self.assertNotIn("a player would read that name before it holds", self.report())
        self.guard(npc_id="npc-kin", name="沈青的妹妹", requires=["relic_found"], until=["relic_shown"])
        self.assertIn("a player would read that name before it holds", self.report())
        for until, early in (("lantern_lit", False), ("relic_found", True)):       # by the lantern she never appears: she is gone with it
            self.person(["gates_forced", "lantern_lit"], npc_id="npc-kin", name="沈青的妹妹", extra=f'  until_flags: [{until}]\n  afterwards: "走了"\n')
            self.assertEqual("a player would read that name before it holds" in self.report(), early, until)

    def test_more_ways_than_are_told_apart_are_no_word_of_a_name_that_comes_too_soon(self):
        """Each of 128 ways has the one she waits for; what all of them share has not."""
        pairs = [(f"left_{n}", f"right_{n}") for n in range(7)]
        self.quest("quest-paths", rules=[r for a, b in pairs for r in ((a, "{trigger: 走左邊}"), (b, f"{{trigger: 走右邊, excludes_flags: [{a}]}}"))])
        self.quest("quest-forks", rules=[(f"fork_{n}", f"{{requires_any_flags: [{a}, {b}], trigger: 走過岔路}}") for n, (a, b) in enumerate(pairs)])
        self.person(pairs[3], name="沈青")
        self.guard(npc_id="npc-kin", name="沈青的妹妹", requires=[f"fork_{n}" for n in range(7)], until=["relic_shown"])
        self.assertNotIn("a player would read that name before it holds", self.report())
        self.quest("quest-end", rules=[("walked", json.dumps({"requires_flags": [f"fork_{n}" for n in range(7)], "trigger": "走完了"}, ensure_ascii=False)),
                                       ("rested", '{requires_flags: ["walked"], trigger: "歇過了"}')])
        for flag in ("walked", "rested"):                                         # nor one or two steps further on
            self.guard(npc_id="npc-kin", name="沈青的妹妹", requires=[flag], until=["relic_shown"])
            self.assertNotIn("a player would read that name before it holds", self.report())

    def test_what_a_quest_waits_for_is_asked_for_by_every_flag_that_will_do(self):
        """`rules_that_do_not_wait`: the rule names neither, and there is no way around it."""
        for second, warned in (('{requires_flags: ["lantern_lit"], trigger: 玩家搬梯子}', False), ("{trigger: 玩家搬梯子}", True)):
            self.quest("quest-wall", rules=[("ladder_up", '{requires_flags: ["lantern_lit"], trigger: 玩家架梯子}'), ("ladder_moved", second)])
            self.quest("quest-order", 'prerequisites: ["lantern_lit"]', rules=[("order_restored", '{requires_any_flags: ["ladder_up", "ladder_moved"], trigger: 玩家補回那一行}')])
            self.assertEqual("flag_rules.order_restored: the quest waits for lantern_lit" in self.report(), warned)

    def test_one_flag_of_a_players_own_makes_it_a_personal_story(self):
        for flags, personal in ((["harbor_bell_rung", "relic_found"], False), (["harbor_bell_rung", "lantern_lit"], True)):
            path = self.person(flags)
            path.write_text(path.read_text("utf-8").replace("aliases: []", 'aliases: ["gatekeeper"]'), "utf-8")
            self.quest("quest-raft", rules=[("gatekeeper_found", '{scope: "world"}')])
            self.assertEqual("may not name such an NPC" in self.report(), personal, flags)
            (self.zone_dir("zone-a") / "quests" / "quest-raft.md").unlink()
            path.write_text(path.read_text("utf-8").replace("is_ai_npc: true\n", "is_ai_npc: true\npublicly_known: true\n"), "utf-8")
            self.assertEqual("not everyone knows of them" in self.report(), personal, flags)

    def test_a_text_that_speaks_of_them(self):
        self.person(["harbor_bell_rung", "relic_found"])
        path = self.zone_dir("zone-a") / "README.md"
        text = path.read_text("utf-8")
        spot = next(line for line in text.splitlines() if line.startswith("- **"))
        path.write_text(text.replace(spot, spot + "守門人在那裡。"), "utf-8")
        self.assertIn("who is not always there (appears_when)", self.report())


class WaysTests(unittest.TestCase):
    def test_what_is_not_paid_for_is_not_done(self):
        """180 flags with 64 ways each, one of which will do for another: a spent budget stops the work, and does not only say so afterwards."""
        asks = {f"g{i}": [[frozenset((f"a{i}",)), frozenset((f"b{i}",))]] for i in range(6)}
        asks |= {f"x{n}": [[frozenset(f"g{i}" for i in range(6))]] for n in range(180)}
        asks["any"] = [[frozenset((f"x{n}",)) for n in range(180)]]
        pairs = [(f"a{i}", f"b{i}", "player") for i in range(6)]
        marks = [f"x{n}" for n in range(180)]

        class Spent(Exception):
            pass
        took = {}
        for budget in (20_000, 1_000_000):
            steps, most = 0, 0

            def charge(amount):
                nonlocal steps, most
                steps, most = steps + amount, max(most, amount)
                if steps > budget:
                    raise Spent
            began = time.perf_counter()
            with contextlib.suppress(Spent):
                Ways(asks, pairs, {}, marks, set(), charge)
            took[budget] = time.perf_counter() - began
            self.assertLess(most, 1000)                                          # never much at once
        self.assertLess(took[20_000], 1.0, took)
        self.assertLess(took[1_000_000], 20.0, took)

    def test_more_ways_than_are_told_apart(self):
        """Then what all of them share is known, and no more is claimed."""
        n = 10
        pairs = [(f"a{i}", f"b{i}", "player") for i in range(n)]
        asks = {f"g{i}": [[frozenset((f"a{i}", "s")), frozenset((f"b{i}", "s"))]] for i in range(n)}
        asks["all"] = [[frozenset(f"g{i}" for i in range(n))]]
        ways = Ways(asks, [*pairs, ("s", "t", "player")], {}, [], set(), lambda amount: None)
        self.assertGreater(2 ** n, MAX_WAYS)
        self.assertEqual((ways.dead_ends(), len(ways.found["all"])), ([], 1))
        self.assertTrue(ways.holds(ways.found["all"][0], ["s"]))
        self.assertFalse(ways.holds(ways.found["all"][0], ["a0", "b0"]))
        self.assertEqual(Ways({**asks, "end": [[frozenset(("all", "t"))]]}, [*pairs, ("s", "t", "player")], {}, [], set(), lambda amount: None).dead_ends(), ["end"])

    def test_the_same_whatever_order_it_is_written_in(self):
        rng = random.Random(5)
        flags = [f"f{i}" for i in range(9)]
        for _ in range(60):
            asks = {f: [[frozenset(rng.sample(flags, rng.randint(0, 2)))], [frozenset((g,)) for g in rng.sample(flags, 2)]] for f in flags[2:]}
            pairs = [(*rng.sample(flags, 2), "player") for _ in range(3)]
            first = Ways(asks, pairs, {}, [], set(), lambda amount: None)
            again = Ways(dict(reversed(asks.items())), pairs[::-1], {}, [], set(), lambda amount: None)
            self.assertEqual({f: sorted(w) for f, w in first.found.items() if w}, {f: sorted(w) for f, w in again.found.items() if w})


class PlayedOutTests(AnyCase):
    """What the validation says can never be, beside every order in which three players can set the flags: the engine is the judge."""

    PLAYERS = 3

    def reached(self, zone) -> tuple[set[str], set[str], bool]:
        """(the flags somebody can set, the NPCs somebody can meet, whether somebody can meet `npc-kin` before `npc-gate` is there) in some
        order of play, by `World.settable_flags` and `npc_gates`."""
        world = World(zone)
        of_all = {f for f in world.allowed_flags if world.rule_scope(f) == "world"}
        start = (frozenset(), (frozenset(),) * self.PLAYERS)
        seen, left, flags, npcs, early = {start}, [start], set(), set(), False
        while left:
            shared, own = left.pop()
            for i, mine in enumerate(own):
                world.flags = set(shared | mine)
                there = {n.id for n in zone.npcs if not npc_gates(n, world)}
                npcs |= there
                early |= "npc-kin" in there and "npc-gate" not in there
                for flag in world.settable_flags():
                    flags.add(flag)
                    after = (shared | {flag}, own) if flag in of_all else (shared, tuple(sorted((*own[:i], mine | {flag}, *own[i + 1:]), key=sorted)))
                    if after not in seen:
                        seen.add(after)
                        left.append(after)
        return flags, npcs, early

    def write(self, rng, *, scopes=("player", "player", "world"), end=0.6) -> list[str]:
        """Two quests of flags with rules drawn at random; the flags."""
        flags = [f"f{i}" for i in range(rng.randint(4, 5))]
        scope = {f: rng.choice(scopes) for f in flags}
        quests: dict[str, list] = {"q0": [], "q1": []}
        for f in flags:
            rule, others = {"scope": scope[f]}, [g for g in flags if g != f]
            if rng.random() < 0.8:
                rule["trigger"] = "玩家做了那件事"
            needs = rng.sample(others, rng.choice((0, 0, 1)))
            if rng.random() < 0.55:
                rule["requires_any_flags"] = rng.sample([g for g in others if g not in needs], 2)
            if needs:
                rule["requires_flags"] = needs
            shut = [g for g in others if scope[g] == scope[f] and g not in needs and g not in rule.get("requires_any_flags", ())]
            if shut and rng.random() < 0.45:
                rule["excludes_flags"] = [rng.choice(shut)]
            quests[rng.choice(("q0", "q1"))].append((f, json.dumps(rule, ensure_ascii=False)))
        ended = rng.choice(("q0", "q1", None))        # (of two quests that end each other whichever comes first shuts the other: not followed)
        for path in (self.zone_dir("zone-a") / "quests").glob("*.md"):
            path.unlink()
        for name, rules in quests.items():
            if rules:
                lines = [f"until_flags: [{rng.choice(flags)}]"] if name == ended and rng.random() < end else []
                if rng.random() < 0.2:
                    lines.append(f'prerequisites: ["{rng.choice(flags)}"]')
                path = self.quest(name, *lines, rules=rules)
                if rng.random() < 0.3:                      # a flag of the other quest too, by its text alone
                    path.write_text(path.read_text("utf-8") + f"\n做到了 → `world_flag.{rng.choice(flags)} = true`\n", "utf-8")
        return flags

    def written(self) -> str:
        return "\n".join(path.read_text("utf-8") for path in sorted(self.zone_dir("zone-a").glob("*/*.md")) if path.name[:2] in ("q0", "q1", "np"))

    def test_what_can_never_be_and_nothing_else(self):
        rng, dead, alive, shut_npcs, missed = random.Random(SEED), 0, 0, 0, 0
        for n in range(ROUNDS):
            flags = self.write(rng)
            some = rng.sample(flags, 4)
            self.person(some[:2], requires=some[2:3] if rng.random() < 0.6 else None,
                        extra=f'  until_flags: [{some[3]}]\n  afterwards: "走了"\n' if rng.random() < 0.6 else "")
            zone = load_zone_at(self.zone_dir("zone-a"), self.pack)
            self.assertEqual(zone.unfinished, [])
            said = list(zone.errors)
            self.assertEqual([e for e in said if "never" not in e and "circular" not in e], [])
            plain = _ways_of({"zone-a": zone}, lambda amount: None, [f"zone-a/{f}" for f in flags])[1]     # as if no list were written: the other searches' to tell
            zone.errors.clear()                                                  # (so that it can be played out)
            can, met, _ = self.reached(zone)
            for flag in can:                                                     # nothing that can be is said never to be
                self.assertFalse(any(e.startswith(f"flag_rules.{flag}:") for e in said), (n, flag, said, self.written()))
            if "npc-gate" in met:
                self.assertFalse(any("npc-gate.md" in e for e in said), (n, said, self.written()))
            missing = set(flags) - can
            if not said and (missing or "npc-gate" not in met):
                # what is shut without the lists too, and by more than one quest of a flag without a trigger, those searches may not find
                gate = next(npc for npc in zone.npcs if npc.id == "npc-gate")
                until = [f"zone-a/{f}" for f in gate.until_flags]
                self.assertTrue(any(not plain.found.get(f"zone-a/{f}") for f in missing) if missing else
                                all(plain.holds(way, until) for way in plain.together(_asks_of_npc("zone-a", gate)[:1])),
                                (n, sorted(missing), met, self.written()))
                missed += 1
                continue
            dead, alive, shut_npcs = dead + bool(missing), alive + (not missing), shut_npcs + ("npc-gate" not in met and not missing)
        self.assertGreater(min(dead, alive, shut_npcs), 2, (dead, alive, shut_npcs))
        self.assertLess(missed * 500, ROUNDS + 500, missed)                      # (two of 32,000)

    def test_a_name_is_too_early_when_some_order_of_play_shows_it_so(self):
        """`_early_names`: somebody whose name holds that of another, who does not appear yet."""
        rng, early, late = random.Random(SEED), 0, 0
        for n in range(ROUNDS * 2):
            flags = self.write(rng, end=0.2)
            one, two = rng.sample(flags, 3), rng.sample(flags, 3)
            self.person(one[:2], requires=one[2:] if rng.random() < 0.3 else None)
            self.person(two[:2], requires=two[2:] if rng.random() < 0.6 else None, npc_id="npc-kin", name="守門人的妹妹",
                        extra=f'  until_flags: [{rng.choice(flags)}]\n  afterwards: "走了"\n' if rng.random() < 0.3 else "")
            zone = load_zone_at(self.zone_dir("zone-a"), self.pack)
            if zone.errors:
                continue
            leaks = self.reached(zone)[2]
            said = [e for e in cross_zone_validate([zone]) if "a player would read that name before it holds" in e]
            self.assertEqual(len(said), leaks, (n, said, self.written()))
            early, late = early + leaks, late + (not leaks)
        self.assertGreater(min(early, late), 2, (early, late))


if __name__ == "__main__":
    unittest.main()
