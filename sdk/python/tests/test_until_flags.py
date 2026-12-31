#!/usr/bin/env python3
"""NPCs and quests that end (`until_flags`): who may appear and what is told once an end holds, for whom, and what the
validation and the audit say of an end that comes too early.

    python sdk/python/tests/test_until_flags.py
"""

from __future__ import annotations

import json
import re
import shutil
import sys
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_known_npcs import KEEPER, KEEPER_ID, TALK, KnownCase, card  # noqa: E402
from test_shared_world import BELL, KEEPSAKE, LIT, PLAIN, RELIC, contents, plan, scene, script  # noqa: E402

from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.core.sections import SEC_DEPARTED, SEC_NOTE, SEC_PLAYER  # noqa: E402
from theseed.memory import InMemoryStore  # noqa: E402
from theseed.pack import load_zone, run_audit_report, validate_zone  # noqa: E402
from theseed.pack.analysis import cross_zone_validate  # noqa: E402
from theseed.session import Session, shared  # noqa: E402
from theseed.session.engine import DEPARTED_ASK  # noqa: E402
from theseed.session.memory import appears_to_some  # noqa: E402
from theseed.session.prompts import DEPARTED_RULE  # noqa: E402
from theseed.session.shared import SaveError, SharedWorld  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402

AFTER = "跟著車隊往南邊去了，說好月底回來"
GUARD = [plan("和守門人說話", ["守門人"]), scene("他點點頭。", ["守門人"], [("守門人", "路上小心。")])]


class UntilCase(KnownCase):
    def guard(self, *, zone="zone-a", requires=None, until=(), npc_id="npc-gate", name="守門人", after=AFTER) -> Path:
        """An NPC card with `until_flags`, and what is said of them afterwards (`after`; None: nothing)."""
        path = card(self.zone_dir(zone), npc_id, name, requires=requires)
        text = path.read_text("utf-8")
        ends = f"  until_flags: {json.dumps(list(until))}\n" + ("" if after is None else f"  afterwards: {json.dumps(after, ensure_ascii=False)}\n")
        text = text.replace("appears_when:\n", "appears_when:\n" + ends) if "appears_when:\n" in text \
            else text.replace("is_ai_npc: true\n", "is_ai_npc: true\nappears_when:\n" + ends)
        self.assertIn(ends, text)
        path.write_text(text, "utf-8")
        return path

    def quest(self, name: str, *lines: str, zone="zone-a", rules=()) -> Path:
        """A quest of its own with `lines` in its frontmatter and `rules` (flag -> its rule, as YAML) below it."""
        path = self.zone_dir(zone) / "quests" / f"{name}.md"
        body = "".join(f"  {flag}: {rule}\n" for flag, rule in rules)
        path.write_text(f'---\nquest_id: "{name}"\ntitle: "{name}的委託"\ntype: "side_story"\nzone_id: "{zone}"\n'
                        "recommended_level: 1\nrepeatable: false\n" + "".join(line + "\n" for line in lines)
                        + f"flag_rules:\n{body}---\n\n# {name}\n\n{name}的內文。\n", "utf-8")
        return path

    def names(self, w, player="alice") -> list[str]:
        return sorted(npc.name for npc in w.appearing(w.players[player]))

    def asked(self, w, player="alice") -> str:
        """Both requests of a plain turn of that player."""
        self.told = getattr(self, "told", 0) + 1
        model = script(PLAIN[0], scene(f"第 {self.told} 陣風吹過，{'浪雲燈繩石木沙'[self.told % 7] * 12}。"))
        self.assertTrue(w.act(player, "我看看那盞燈籠。", model).committed)
        return "\n".join(contents(c["messages"]) + json.dumps(c["schema"], ensure_ascii=False) for c in model.calls)


class EndTests(UntilCase):
    def test_restoring_the_owner_restores_both_names_of_a_shared_flag(self):
        world = World(self.zones["zone-a"])
        world.shared_flags.add("zone-b/other")
        before = world.snapshot()
        self.assertEqual(world.commit_flags(["keepsake_received"], set()), (["keepsake_received"], []))
        after = world.snapshot()
        for snapshot, held in ((before, False), (after, True)):
            world.restore(snapshot)
            self.assertEqual(world.ref_is_set("keepsake_received"), held)
            self.assertEqual(world.ref_is_set("zone-a/keepsake_received"), held)
            self.assertTrue(world.ref_is_set("zone-b/other"))

    def test_a_refused_preview_cannot_drop_the_proposal(self):
        s = Session(World(self.zones["zone-a"]), script(*LIT))
        context = s._output_context

        def meanwhile(line):
            s.world.rules["lantern_lit"] = {"requires_flags": ["relic_found"]}
            return context(line)
        s._output_context = meanwhile
        self.assertEqual(s.act("我點亮燈籠。").status, "discarded")
        self.assertEqual(s.turn, 0)

    def test_composition_before_a_departed_name(self):
        from theseed.session.engine import _without_names
        from theseed.core.text import legacy_name_key
        exact = {legacy_name_key(n) for n in ("Ali", "Alİ")}
        for prefix in ("\u1100\u200b\u1161" * 4, "가\u0300\u11a8 ", "Ali 和 "):
            with self.subTest(prefix):
                self.assertEqual(_without_names(prefix + "Alİ", [("Alİ",)], exact), prefix + "那個人")


    def test_mask_spelling(self):
        from theseed.session.engine import _without_names
        text = "Mira、mira、ＭＩＲＡ、Mi\u200bra 與 Miracle"
        self.assertEqual(_without_names(text, [("Mira",)]), "那個人、那個人、那個人、那個人 與 Miracle")

        self.assertEqual(_without_names("Mira Bellows，Ａ！", [("Mira", "Mira Bell")]), "那個人 Bellows，Ａ！")
        self.assertEqual(_without_names("Café、Cafe\u0301！", [("Café",)]), "那個人、那個人！")

    def test_one_visible_letter_is_not_a_name_to_mask(self):
        from theseed.session.engine import _without_names
        for alias in ("A\u200b", "A\u0331", "青\ufe0f"):
            self.assertEqual(_without_names("Mira 畫青石，a stone", [("Mira", alias)]), "那個人 畫青石，a stone")

    def test_no_names_need_no_history(self):
        from unittest.mock import patch
        from theseed.session import engine
        with patch.object(engine, "fold_name", wraps=engine.fold_name) as fold:
            self.assertEqual(engine.unseen_entities("回頭", set(), "岸" * 20000), [])
            self.assertFalse(fold.called)

    def test_one_check_per_quest(self):
        from unittest.mock import patch
        self.quest("quest-find", rules=[(f"found_{i}", "{}") for i in range(30)])
        self.reload()
        world = World(self.zones["zone-a"])
        with patch.object(world, "absent_names", wraps=world.absent_names) as absent:
            self.assertIn("found_1", world.settable_flags())
            self.assertLessEqual(absent.call_count, len(world.zone.quests))

    def test_exclusions_share_a_set(self):
        class Flags(list):
            scans = 0

            def __iter__(self):
                self.scans += 1
                return super().__iter__()

        world = World(self.zones["zone-a"])
        world.exclusive = {frozenset(("lantern_lit", str(i))) for i in range(30)}
        flags = Flags(["lantern_lit"])
        world.check_snapshot({**world.snapshot(), "flags": flags})
        self.assertLess(flags.scans, 5)

    def test_a_direct_session_rechecks_the_cast_at_commit(self):
        self.guard(until=["lantern_lit"])
        self.reload()
        model = script(*GUARD)
        s = Session(World(self.zones["zone-a"], seed=1), model)
        commit = s._commit

        def meanwhile(*args, **options):
            s.world.flags.add("lantern_lit")
            return commit(*args, **options)
        s._commit = meanwhile
        self.assertEqual(s.act("我和守門人說話。").status, "discarded")
        self.assertFalse(s.history)

    def test_an_npc_goes_for_whom_the_flag_holds(self):
        """A flag of the player's own ends it for them alone, a world flag for everyone; a shared flag of another zone the
        same way, each by its scope. Whom they met stays met, and is not among those who may appear."""
        self.guard(until=["lantern_lit"])
        self.guard(npc_id="npc-crier", name="報訊人", until=["harbor_bell_rung", "keepsake_received"])       # either ends it
        self.guard(zone="zone-b", npc_id="npc-pal", name="同伴", until=["zone-a/keepsake_received"])
        self.guard(zone="zone-b", npc_id="npc-monk", name="僧人", until=["zone-a/relic_found"])
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        self.assertEqual(self.names(w), sorted([KEEPER, "守門人", "報訊人"]))
        self.act(w, GUARD)
        self.assertIn("守門人", self.asked(w))
        self.act(w, LIT)
        self.assertEqual((self.names(w), self.names(w, "bob")), (sorted([KEEPER, "報訊人"]), sorted([KEEPER, "守門人", "報訊人"])))
        self.assertIn("npc-gate", w.players["alice"].met_npcs["zone-a"])
        self.act(w, KEEPSAKE)
        self.assertEqual((self.names(w), self.names(w, "bob")), ([KEEPER], sorted([KEEPER, "守門人", "報訊人"])))
        w.enter("alice", "zone-b"), w.enter("bob", "zone-b")
        self.assertEqual((self.names(w), self.names(w, "bob")), (["僧人"], sorted(["僧人", "同伴"])))
        w.enter("bob", "zone-a")
        for replies in (BELL, RELIC):
            self.assertTrue(w.act("bob", "我做一件事。", script(*replies)).committed)
        self.assertEqual((self.names(w), self.names(w, "bob")), ([], sorted([KEEPER, "守門人"])))
        w.enter("alice", "zone-a")
        self.assertNotIn("報訊人", self.asked(w))
        w.close()
        reopened = self.on_disk(memory=False)
        self.assertEqual(self.names(reopened), [KEEPER])

    def test_one_who_is_gone_is_nobody_the_turn_may_have_on_stage(self):
        self.guard(until=["lantern_lit"])
        self.reload()
        w = self.make_world(memory=False)
        self.act(w, LIT)
        for replies in ((GUARD[0],) * 2, (PLAIN[0],) + (GUARD[1],) * 2):       # by the planner; by the writer; twice each
            result = w.act("alice", "我找守門人。", script(*replies))
            self.assertEqual((result.status, result.text), ("discarded", ""), result.notes)
        # in the very turn that ends it they are there still
        w.act("bob", "x", script(*PLAIN))
        w.enter("bob", "zone-a")
        last = [plan("守門人陪你點燈", ["守門人"], ["lantern_lit"]), scene("燈籠亮起。", ["守門人"], [("守門人", "我該走了。")])]
        result = w.act("bob", "我點燈。", script(*last))
        self.assertEqual((result.status, result.flags_set, result.speakers), ("committed", ("lantern_lit",), ("npc-gate",)))
        self.assertNotIn("守門人", self.names(w, "bob"))

    def test_a_quest_that_is_over_is_told_no_model_and_none_of_its_flags_can_be_set(self):
        self.quest("quest-raft", 'until_flags: ["raft_sunk"]',
                   rules=[("raft_built", '{trigger: "玩家把木筏紮好"}'), ("raft_sunk", '{trigger: "木筏沉了"}')])
        self.reload()
        w = self.make_world(memory=False)
        said = self.asked(w)
        for word in ("quest-raft的委託", "quest-raft的內文", "raft_built", "玩家把木筏紮好"):
            self.assertIn(word, said)
        self.act(w, [plan("木筏沉了", [], ["raft_sunk"]), scene("木筏慢慢沉下去。")])
        said = self.asked(w)
        self.assertIn("燈塔下的銅盤", said)                                     # the zone's other quest goes on
        for word in ("quest-raft", "raft_built", "玩家把木筏紮好"):
            self.assertNotIn(word, said)
        result = w.act("alice", "我紮木筏。", script(plan("紮木筏", [], ["raft_built"]), PLAIN[0], PLAIN[1]))
        self.assertEqual((result.status, result.flags_set, result.retries), ("committed", (), ("plan_flag",)))
        w.enter("bob", "zone-a")
        self.assertIn("quest-raft的委託", self.asked(w, "bob"))                   # his own goes on

    def test_an_end_that_holds_by_the_commit_refuses_the_turn_that_began_before_it(self):
        """As for any condition the world changed meanwhile (RFC-0003 §2.3)."""
        self.guard(until=["harbor_bell_rung"])
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        model = script(*GUARD)
        real = model.chat_json

        def meanwhile(messages, schema, name, temperature=None):
            reply = real(messages, schema, name, temperature)
            if name == "turn":
                with w._state_lock:                                            # (what another zone's turn would commit)
                    layer = w.layer.copy()
                    layer.world_flags.setdefault("zone-a", set()).add("harbor_bell_rung")
                    layer.version += 1
                    w.layer = layer
            return reply
        model.chat_json = meanwhile
        result = w.act("alice", "我和守門人說話。", model)
        self.assertEqual(result.status, "discarded")
        self.assertIn("登場條件已不成立", "".join(result.notes))

    def twice_declared(self):
        """`raft_built`, of a quest that ends with `harbor_bell_rung` and of one that waits for `lantern_lit`, whose text alone declares it."""
        self.quest("quest-raft", 'until_flags: ["harbor_bell_rung"]', rules=[("raft_built", '{scope: "world"}')])
        path = self.quest("quest-sail", 'prerequisites: ["lantern_lit"]', rules=[("raft_sailed", "{}")])
        path.write_text(path.read_text("utf-8") + "\n紮好木筏 → `world_flag.raft_built = true`\n", "utf-8")
        self.reload()

    def test_a_flag_of_a_quest_that_is_over_and_one_that_is_not_begun_cannot_be_set(self):
        """Each of its quests is one that is told of or not: one that has begun and another that goes on are none together."""
        self.twice_declared()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        self.assertIn("raft_built", self.asked(w))
        self.assertTrue(w.act("bob", "我敲鐘。", script(*BELL)).committed)
        said = self.asked(w)
        for word in ("raft_built", "quest-raft", "quest-sail"):
            self.assertNotIn(word, said)
        build = [plan("紮木筏", [], ["raft_built"]), PLAIN[0], scene("浪拍著岸，木頭滾來滾去。")]
        self.assertEqual(w.act("alice", "我紮木筏。", script(*build)).flags_set, ())
        self.act(w, LIT)                                                      # the second one begins, and tells of it
        said = self.asked(w)
        self.assertIn("quest-sail的委託", said)
        self.assertNotIn("quest-raft的委託", said)
        self.assertEqual(w.act("alice", "我紮木筏。", script(build[0], scene("木筏晃了晃，浮起來了。"))).flags_set, ("raft_built",))

    def test_nor_by_a_turn_that_began_before_the_end(self):
        """Two threads: the bell ends the first quest while the writer of the other turn answers, and the second has not begun."""
        self.twice_declared()
        for held in ("turn_plan", "turn"):
            with self.subTest(held):
                w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, save=False)
                model, out = script(plan("紮木筏", [], ["raft_built"]), scene("木筏晃了晃，浮起來了。")), {}
                real, reached, go_on = model.chat_json, threading.Event(), threading.Event()

                def slow(messages, schema, name, temperature=None):
                    reply = real(messages, schema, name, temperature)
                    if name == held:
                        reached.set()
                        self.assertTrue(go_on.wait(10))
                    return reply
                model.chat_json = slow
                turn = threading.Thread(target=lambda: out.update(r=w.act("alice", "我紮木筏。", model)))
                turn.start()
                self.assertTrue(reached.wait(10))
                with w._state_lock:                                            # (what another zone's turn would commit)
                    layer = w.layer.copy()
                    layer.world_flags.setdefault("zone-a", set()).add("harbor_bell_rung")
                    layer.version += 1
                    w.layer = layer
                go_on.set()
                turn.join(10)
                self.assertEqual((out["r"].status, out["r"].flags_set), ("discarded", ()), out["r"].notes)
                self.assertNotIn("raft_built", w.layer.world_flags["zone-a"])

    def test_a_flag_the_text_alone_declares_is_the_quests_own(self):
        """`key_found` has no rule, and the rule of another flag of the quest asks for it: the quest has begun, and both can be set."""
        path = self.quest("quest-gate", rules=[("gate_open", '{requires_flags: ["key_found"]}')])
        path.write_text(path.read_text("utf-8") + "\n先到港口取回鑰匙 → `world_flag.key_found = true`\n用鑰匙打開大門 → `world_flag.gate_open = true`\n", "utf-8")
        self.assertEqual(validate_zone(self.pack, "zones/zone-a").errors, [])
        self.reload()
        w = self.make_world(memory=False)
        self.assertEqual(self.act(w, [plan("取回鑰匙", [], ["key_found"]), scene("鑰匙沉甸甸的。")]).flags_set, ("key_found",))
        self.assertEqual(self.act(w, [plan("打開大門", [], ["gate_open"]), scene("大門慢慢開了，風灌進來。")]).flags_set, ("gate_open",))

    def test_the_words_of_a_quest_that_is_over_are_told_to_no_writer(self):
        """The rule of the flag stands in the quest that is over; the other one goes on, and the flag with it."""
        self.quest("quest-raft", 'until_flags: ["lantern_lit"]', rules=[("raft_built", '{trigger: "用白帆紮成木筏"}')])
        path = self.quest("quest-sail", rules=[("raft_sailed", "{}")])
        path.write_text(path.read_text("utf-8") + "\n紮好木筏 → `world_flag.raft_built = true`\n", "utf-8")
        self.reload()
        w = self.make_world(memory=False)
        self.act(w, LIT)
        planner, writer = (contents(c["messages"]) for c in self.told_calls(w))
        self.assertIn("用白帆紮成木筏", planner)                                  # what it cannot do without: the flag may be set
        for word in ("用白帆紮成木筏", "quest-raft"):
            self.assertNotIn(word, writer)
        self.assertNotIn("quest-raft", planner)

    def told_calls(self, w) -> list:
        model = script(PLAIN[0], scene("石階往上，風很冷，沒有人應聲。"))
        self.assertTrue(w.act("alice", "我走上石階。", model).committed)
        return model.calls

    def test_a_quest_goes_on_though_whom_its_title_names_has_left(self):
        """They were there; one who is not there yet holds it back (`test_save_review`)."""
        self.guard(until=["lantern_lit"], name="沈青")
        path = self.quest("quest-raft", rules=[("raft_built", "{}")])
        path.write_text(path.read_text("utf-8").replace('title: "quest-raft的委託"', 'title: "沈青的木筏"'), "utf-8")
        self.reload()
        w = self.make_world(memory=False)
        self.act(w, LIT)
        self.assertIn("沈青的木筏", self.asked(w))
        alone = Session(World(self.zones["zone-a"]), script(*LIT, *PLAIN))              # and in a game of one player
        self.assertEqual(alone.act("我點燈。").flags_set, ("lantern_lit",))
        self.assertIn("沈青的木筏", contents(alone.planner_messages("我走上石階。")))

    def test_a_single_player_session_reads_them_the_same_way(self):
        self.guard(until=["lantern_lit"])
        self.reload()
        session = Session(World(self.zones["zone-a"]), script(*GUARD, *LIT, *PLAIN, GUARD[0], GUARD[0]))
        for action, status in (("我說話。", "committed"), ("我點燈。", "committed"), ("我看看。", "committed"), ("我找他。", "discarded")):
            self.assertEqual(session.act(action).status, status)

    def test_an_npc_ended_by_a_players_own_flag_is_named_in_nothing_public(self):
        """For another player they may be gone already, or not yet (`appears_to_some`)."""
        self.guard(until=["lantern_lit"])
        self.guard(npc_id="npc-crier", name="報訊人", until=["harbor_bell_rung"])
        self.reload()
        world = World(self.zones["zone-a"])
        self.assertEqual({n.id: appears_to_some(world, n) for n in world.npcs},
                         {KEEPER_ID: False, "npc-gate": True, "npc-crier": False})


class DepartedTests(UntilCase):
    """The turns before still have them there, so the requests say who has left; but only of whom this player has seen."""

    def world(self, *, until=("lantern_lit",), memory=False, save=True, after=AFTER):
        self.guard(until=until, after=after)
        self.reload()
        return self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=memory, save=save)

    def told(self, w, action="我和守門人道別。", player="alice", replies=PLAIN):
        """(who each request of a turn says has left, the turn, its model); `self.said` is that section as it was sent"""
        model = script(*replies)
        result = w.act(player, action, model)
        said = []
        for call in model.calls:
            lines = call["messages"][-1]["content"].split("\n") if SEC_DEPARTED in call["messages"][-1]["content"] else \
                "\n".join(m["content"] for m in call["messages"] if m["role"] == "user").split("\n")
            at = [i for i, line in enumerate(lines) if line == SEC_DEPARTED]
            self.said = json.loads(lines[at[-1] + 1]) if at else []
            said.append([d["名字"] for d in self.said])
            if at:
                self.assertEqual(lines[at[-1] + 2], DEPARTED_RULE)
        return said, result, model

    def test_both_requests_say_who_has_left_from_the_next_line_on(self):
        w = self.world()
        self.act(w, GUARD)
        self.assertEqual(self.told(w, "我點燈。", replies=LIT)[0], [[], []])        # the turn that ends it began before
        said, result, _ = self.told(w, replies=[plan("找他"), scene("你回頭時他已經走遠了，只剩門邊的腳印。")])
        self.assertEqual((said, result.status, result.retries), ([["守門人"]] * 2, "committed", ()))

    def test_a_model_that_still_has_them_there_is_asked_again_and_told_why(self):
        w = self.world()
        self.act(w, GUARD), self.act(w, LIT)
        for replies, code in (([GUARD[0], *PLAIN], "plan_cast"), ([PLAIN[0], GUARD[1], scene("門邊空了，風把燈吹得搖晃。")], "cast")):
            with self.subTest(code):
                _, result, model = self.told(w, replies=replies)
                self.assertEqual((result.status, result.retries), ("committed", (code,)), result.notes)
                asked = [c["messages"][-1]["content"] for c in model.calls if c["messages"][-1]["content"].startswith(SEC_NOTE)]
                self.assertEqual([text.endswith(DEPARTED_ASK) for text in asked], [True])
                self.assertNotIn("路上小心", result.text)

    def test_a_player_who_never_saw_them_is_told_nothing_whatever_they_type(self):
        """Not after the text said the name back to them either, nor a line in the form of that person's own: that there was
        somebody of that name is what they would learn. A name nobody has goes the same way, request for request."""
        w = self.world(until=["harbor_bell_rung"])
        self.act(w, GUARD)
        self.assertTrue(w.act("alice", "我敲鐘。", script(*BELL)).committed)            # a world flag: gone for bob as well

        def tried(name):
            requests = []
            for n, line in enumerate((f"我找{name}。", f"{name}在哪裡？", f"我大喊{name}。")):
                echo = scene(f"你沒有看到{name}，{'浪雲燈'[n] * 20}。\n\n{name}：「我在這裡。」")
                said, result, model = self.told(w, line, "bob", [PLAIN[0], echo])
                self.assertEqual((said, result.status), ([[], []], "committed"), result.notes)
                requests += [[m["content"].replace(name, "某某") for m in c["messages"]] for c in model.calls]
            w.trim_history("bob", keep=0)
            return requests
        self.assertTrue(w.act("bob", "我走過來。", script(PLAIN[0], scene("石階往上，風很冷。"))).committed)       # (his first turn here has the opening)
        w.trim_history("bob", keep=0)
        first = tried("守門人")
        self.assertEqual(first, tried("報訊者"))                                         # every word of all six
        self.assertNotIn(AFTER, str(first))
        self.assertEqual(self.told(w)[0], [["守門人"]] * 2)                             # alice did

    def test_whom_only_a_turn_held_back_had_there_is_nobody_the_player_met(self):
        """A host cannot vouch for the turn: nobody is told of whom it alone had speak. One who spoke in another turn too was met."""
        for again in (False, True):
            with self.subTest(again=again):
                w = self.world(memory=True, save=False)
                self.act(w, GUARD)
                mark = w.players["alice"].commit
                if again:
                    self.act(w, [GUARD[0], scene("他又看了你一眼。", ["守門人"], [("守門人", "天黑前回來。")])])
                self.act(w, LIT)
                model = script(*PLAIN)
                self.assertTrue(w.act("alice", "我找守門人。", model, withheld=[mark]).committed)
                self.assertEqual([SEC_DEPARTED in contents(c["messages"]) for c in model.calls], [again] * 2)

    def test_one_who_left_before_a_player_came_is_refused_like_a_name_nobody_has(self):
        """What the models are asked, what becomes of the turn and what is said of it: the same, letter for letter."""
        def tried(name, where, second_good):
            w = self.world(until=["harbor_bell_rung"], save=False)
            self.act(w, GUARD)
            self.assertTrue(w.act("alice", "我敲鐘。", script(*BELL)).committed)
            bad_plan, bad = plan("找他", [name]), scene("門邊有人。", [name], [{"speaker": name, "line": "嗯。"}])
            replies = [bad_plan, PLAIN[0] if second_good else bad_plan, PLAIN[1]] if where == "plan" else \
                [PLAIN[0], bad, PLAIN[1] if second_good else bad]
            _, r, model = self.told(w, "我找那個人。", "bob", replies)
            return r.status, r.reason, r.retries, r.notes, r.text, [c["messages"] for c in model.calls]
        for where, code in (("plan", "plan_cast"), ("reply", "cast")):
            for second_good in (True, False):
                with self.subTest(where, second_good=second_good):
                    gone = tried("守門人", where, second_good)
                    self.assertEqual((gone[0], gone[2]), ("committed" if second_good else "discarded", (code,)), gone[3])
                    self.assertNotIn(DEPARTED_ASK, str(gone[5]))
                    self.assertEqual(gone, tried("報訊者", where, second_good))

    def test_only_a_line_of_their_own_tells_who_they_are(self):
        """A name in the text may be a word, or what the player called them: neither says that this is their name."""
        for name, action, text in (("Mira", "我喊 mira，有人回應嗎？", "你喊著「Mira」，門邊的灰衣人沒有應聲。"), ("Mira", "我喊 Mira，有人回應嗎？", "你喊著「Mira」，門邊的灰衣人沒有應聲。"),
                                   ("Ann", "我讀告示。", "告示上印著 Annual Festival，灰衣人站在旁邊。"), ("青", "我抬起頭。", "灰衣人默默走過青石板。"), ("守門人", "我走近門邊。", "守門人靠在門邊，沒有開口。")):
            with self.subTest(name=name, action=action):
                self.guard(until=["lantern_lit"], name=name)
                self.reload()
                w = self.make_world([("alice", "阿石", "zone-a")], memory=True, save=False)
                self.assertTrue(w.act("alice", action, script(plan("在場", [name]), scene(text, [name]))).committed)
                self.assertNotIn("there", w.players["alice"].talk("zone-a").history[-1])
                self.act(w, LIT)
                self.assertEqual(self.told(w, "我等著。")[0], [[], []])

    def test_the_planners_history_is_without_who_left_and_was_never_met(self):
        """On stage in a plan, and gone before the player heard the name: the name in the history would say that it is one.
        Every request after that is the one of a name nobody has, to the letter."""
        def tried(name):
            w = self.world(memory=True, save=False)
            self.act(w, [plan("守門人和報信的人走遠", ["守門人"]), scene("門口的灰衣人默默走遠了。", ["守門人"])])
            self.act(w, LIT)
            requests = []
            for n, line in enumerate((f"我找{name}。", f"我大喊{name}。", f"{name}去哪了？")):
                _, result, model = self.told(w, line, replies=[PLAIN[0], scene(f"你沒有看到{name}，{'浪雲燈'[n] * 12}。")])
                self.assertEqual(result.status, "committed", result.notes)
                requests += [[m["content"].replace(name, "某某") for m in c["messages"]] for c in model.calls]
            self.kept = json.dumps(w.players["alice"].talk("zone-a").planner_history, ensure_ascii=False)
            return requests
        first = tried("守門人")
        self.assertIn("守門人", self.kept)                                                # (what is kept stays as it was)
        self.assertEqual(first, tried("報訊者"))
        self.assertTrue(any("那個人和報信的人走遠" in text for request in first for text in request))
        self.assertFalse(any(SEC_DEPARTED in text for request in first for text in request))

    def test_what_the_engine_wrote_of_flags_stays_and_no_word_is_taken_apart(self):
        """Names go from the lists of people and from what is told, not from a flag's id that holds one (`bell`), nor does a
        name of one character go from the words it is in; one in Latin letters is a word of its own."""
        for name, aliases, beat, sent in (("守門人", ("bell", "harbor_bell_rung"), "守門人敲響 bell，doorbell 也響了", "那個人敲響 那個人，doorbell 也響了"), ("青", (), "青走過青石板", "青走過青石板")):
            with self.subTest(name):
                path = self.guard(until=["harbor_bell_rung"], name=name)
                path.write_text(path.read_text("utf-8").replace("aliases: []", "aliases: " + json.dumps(aliases)), "utf-8")
                self.reload()
                w = self.make_world(save=False)
                self.assertEqual(self.act(w, [plan(beat, [name], ["harbor_bell_rung"]), scene("有人敲響了港鐘，灰衣人退到一旁。", [name])]).flags_set,
                                 ("harbor_bell_rung",))
                asked = self.told(w)[2].calls[0]["messages"]
                self.assertEqual(json.loads(next(m["content"] for m in asked if m["role"] == "assistant")),
                                 {"player_intent": sent, "beat": sent, "progress": "推進劇情", "on_stage": [], "set_flags": ["harbor_bell_rung"],
                                  "from_memory": []})                 # (a world whose NPCs keep memory: `FROM_MEMORY`)
                self.assertIn('{"成立旗標":["harbor_bell_rung"],"實際在場":[]}', asked[-1]["content"].replace(" ", ""))

    def test_who_was_to_remember_something_is_a_list_of_people_too(self):
        self.guard(until=["harbor_bell_rung"])
        self.reload()
        w = self.make_world(save=False)
        asks = plan("守門人想了想", ["守門人"], ["harbor_bell_rung"])
        asks["from_memory"] = ["守門人"]
        self.assertTrue(self.act(w, [asks, scene("有人敲響了港鐘，灰衣人退到一旁。", ["守門人"])]).committed)
        kept = json.loads(next(m["content"] for m in self.told(w)[2].calls[0]["messages"] if m["role"] == "assistant"))
        self.assertEqual((kept["on_stage"], kept["from_memory"]), ([], []))

    def test_a_name_no_card_has_any_more_is_in_no_list_of_people(self):
        """On stage without a word, gone, and given another name by the pack: neither is told."""
        w = self.world(memory=True)
        self.act(w, [plan("守門人在場", ["守門人"]), scene("門口的灰衣人默默走遠了。", ["守門人"])])
        self.act(w, LIT)
        w.close()
        self.guard(until=["lantern_lit"], name="密探首領")
        self.reload()
        w = SharedWorld.open(self.zones, self.save_dir, memory=InMemoryStore())
        self.addCleanup(w.close)
        said, _, model = self.told(w)
        self.assertEqual(said, [[], []])
        asked = json.dumps([c["messages"][:-1] for c in model.calls], ensure_ascii=False) + model.calls[0]["messages"][-1]["content"].split(SEC_PLAYER)[0]
        self.assertNotIn("守門人", asked)
        self.assertNotIn("密探首領", asked)
        self.assertIn("那個人在場", asked)

    def test_a_name_of_one_character_is_called_only_where_it_stands_like_one(self):
        self.guard(until=["lantern_lit"], name="青")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a")], save=False)
        self.act(w, [plan("說話", ["青"]), scene("他點點頭。", ["青"], [("青", "路上小心。")])])
        self.act(w, LIT)
        w.trim_history("alice", keep=0)
        for line, told in (("我看看青石板。", []), ("青草長得很高。", []), ("我找青。", ["青"]), ("青去哪了？", ["青"])):
            with self.subTest(line):
                self.assertEqual(self.told(w, line, replies=[PLAIN[0], scene(line * 4)])[0], [told] * 2)
                w.trim_history("alice", keep=0)

    def test_where_somebody_went_is_no_place_that_is_written_nowhere(self):
        from theseed.core.sections import SEC_UNWRITTEN
        readme = self.zone_dir("zone-a") / "README.md"
        readme.write_text(readme.read_text("utf-8") + "\n## 地圖\n\n- **廣場**：石板。\n", "utf-8")
        w = self.world(after="去藏寶室守夜了")
        self.act(w, GUARD), self.act(w, LIT)
        for line, text, unwritten in (("我去藏寶室找守門人。", "石階往上，風很冷，沒有人應聲。", []), ("我去密室找守門人。", "霧裡只有海浪聲，燈籠晃了兩下。", ["密室"])):
            _, result, model = self.told(w, line, replies=[PLAIN[0], scene(text)])
            self.assertTrue(result.committed, result.notes)
            for call in model.calls:
                said = call["messages"][-1]["content"].split("\n")
                self.assertEqual(json.loads(said[said.index(SEC_UNWRITTEN) + 1]) if SEC_UNWRITTEN in said else [], unwritten)

    def test_another_name_on_the_card_is_not_told_before_they_say_it(self):
        """The pack changed: the id is the same, who they are said to be is new to the player."""
        w = self.world()
        self.act(w, GUARD), self.act(w, LIT)
        self.assertEqual(self.told(w, "我等著。")[0], [["守門人"]] * 2)
        w.close()
        self.guard(until=["lantern_lit"], name="密探首領")
        self.reload()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        for line in ("我等著。", "密探首領在哪？"):
            said, _, model = self.told(w, line, replies=[PLAIN[0], scene(f"{line[:2] * 14}。")])
            self.assertEqual(said, [[], []])
            self.assertNotIn("密探首領", str([c["messages"] for c in model.calls]).replace(line, ""))

    def test_who_was_met_is_told_of_again_when_the_player_names_them(self):
        """Long after, and by the whole name alone; for a player who never met them it is a name like any other."""
        w = self.world(until=["harbor_bell_rung"])
        self.act(w, GUARD)
        self.assertTrue(w.act("alice", "我敲鐘。", script(*BELL)).committed)
        w.trim_history("alice", keep=0)
        for n, (player, line, there) in enumerate((("alice", "我等著。", []), ("alice", "守門的去哪了？", []), ("alice", "守門人去哪了？", ["守門人"]), ("alice", "我等著。", []), ("bob", "守門人去哪了？", []))):
            with self.subTest(player=player, line=line):
                self.assertEqual(self.told(w, line, player, [PLAIN[0], scene("浪雲燈繩石"[n] * 20 + "，風停了。")])[0], [there] * 2)

    def test_what_is_said_of_them_is_told_with_that_and_nowhere_before(self):
        w = self.world(memory=True)
        requests = []

        def play(player, line, replies):
            model = script(*replies)
            self.assertTrue(w.act(player, line, model).committed)
            requests.append(str([(c["messages"], c["schema"]) for c in model.calls]))
        play("alice", "我和守門人說話。", GUARD), play("alice", "我點燈。", LIT)
        self.assertEqual([AFTER in text for text in requests], [False, False])               # nor in the turn that ends it
        self.assertEqual(self.told(w)[0], [["守門人"]] * 2)
        self.assertEqual(self.said, [{"名字": "守門人", "離開之後": AFTER}])
        play("bob", "守門人去哪了？", PLAIN)                                              # there for him still
        self.assertNotIn(AFTER, requests[-1])
        self.assertNotIn(AFTER, (self.save_dir / "world.json").read_text("utf-8"))
        # where the author wrote none the request has none, and the rule says what goes then
        w = self.world(save=False, after=None)
        self.act(w, GUARD), self.act(w, LIT)
        self.assertEqual((self.told(w)[0], self.said), ([["守門人"]] * 2, [{"名字": "守門人"}]))
        self.assertIn("前文也沒有才說沒有人知道", DEPARTED_RULE)

    def test_once_the_turns_with_them_are_gone_so_is_the_note(self):
        w = self.world()
        self.act(w, GUARD), self.act(w, LIT)
        w.trim_history("alice", keep=0)
        self.assertEqual(self.told(w, "我等著。")[0], [[], []])

    def test_one_who_has_not_left_is_not_among_them(self):
        w = self.world(until=["harbor_bell_rung"])
        self.act(w, GUARD), self.act(w, LIT)
        self.assertEqual(self.told(w)[0], [[], []])

    def test_a_single_player_session_and_one_without_a_planner(self):
        self.guard(until=["lantern_lit"])
        self.reload()
        session = Session(World(self.zones["zone-a"]), script(*GUARD, *LIT))
        session.act("我說話。"), session.act("我點燈。")
        self.assertEqual(session.departed(), [{"名字": "守門人", "離開之後": AFTER}])
        session = Session(World(self.zones["zone-a"]), script(*({**r, "set_flags": f} for r, f in ((GUARD[1], []), (LIT[1], ["lantern_lit"])))),
                          plan=False)
        session.act("我說話。"), session.act("我點燈。")
        self.assertEqual(session.departed(), [{"名字": "守門人", "離開之後": AFTER}])
        self.assertIn(SEC_DEPARTED, session.messages_for("我找他。")[-1]["content"])

    def test_only_the_turns_a_request_has_with_it_count(self):
        w = self.world()
        self.act(w, GUARD), self.act(w, LIT)
        for n in range(5):
            self.assertEqual(self.told(w, "我坐著。", replies=[PLAIN[0], scene(f"第 {n} 陣風吹過，{'浪雲燈繩石'[n] * 12}。")])[0], [["守門人"]] * 2, n)
        self.assertEqual(self.told(w, "我找他。")[0], [[], []])                         # the turn they spoke in is no longer sent
        for history_turns, there in ((0, []), (1, []), (32, ["守門人"])):
            model = script(PLAIN[0], scene("霧鐘石繩"[history_turns % 4] * 20 + "，潮水退了一些。"))
            self.assertTrue(w.act("alice", "我坐著。", model, history_turns=history_turns).committed)
            self.assertEqual([SEC_DEPARTED in c["messages"][-1]["content"] for c in model.calls], [bool(there)] * 2, history_turns)

    def test_who_was_there_is_kept_with_the_turn_and_only_where_it_can_matter(self):
        w = self.world()
        self.act(w, GUARD)
        saved = json.loads((self.save_dir / "players" / "alice.json").read_text("utf-8"))["zones"]["zone-a"]["history"]
        self.assertEqual([m.get("there") for m in saved], [None, {"npc-gate": "守門人"}])
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(again.close)
        self.act(again, LIT)
        self.assertEqual(self.told(again)[0], [["守門人"]] * 2)
        # nobody else is in it, so a pack without `until_flags` has the saves it had
        self.act(again, [plan("說話", [KEEPER]), scene("老船家點點頭。", [KEEPER], [(KEEPER, "好。")])])
        self.assertNotIn("there", again.players["alice"].talk("zone-a").history[-1])
        # one from before it was kept says nothing, and one that says it otherwise is no save
        session = Session(World(self.zones["zone-a"]), script())
        session.world.flags.add("lantern_lit")
        session.history = [{"role": "user", "content": "x"}, {"role": "assistant", "content": "他點點頭。\n\n守門人：「路上小心。」"}]
        session.planner_history = [{"role": "assistant", "content": '{"on_stage": ["守門人"]}'}]
        self.assertEqual(session.departed(), [])
        # nor does a plan nested deeper than any the engine wrote stop a request: it is no plan of the engine's
        session.planner_history = [{"role": "assistant", "content": '{"on_stage": ["守門人"], "x": ' + "[" * 700 + "]" * 700 + "}"}]
        self.assertEqual(session._planner_sent()[0], [{"role": "assistant", "content": "{}"}])
        again.close()
        path = self.save_dir / "players" / "alice.json"
        good = path.read_text("utf-8")
        for bad in ('"npc-gate"', "[3]", '{"npc-gate": 3}', "null", json.dumps(["n"] * 65), json.dumps({"npc-gate": "守" * 201})):
            path.write_text(good.replace(re.search(r'"there": (\{[^}]*\})', good)[1], bad), "utf-8")
            with self.assertRaises(SaveError, msg=bad):
                SharedWorld.open(self.zones, self.save_dir, memory=False)

    def test_a_save_of_the_version_that_kept_ids_alone_opens_and_says_nothing(self):
        """`fixtures/save_list_there` was written by that version (two turns with the guard): its players' files, the state of
        the turn before in them and what an accepted pack change kept of them are read as if nobody had been noted."""
        self.guard(until=["lantern_lit"])
        self.reload()
        before = shutil.copytree(HERE / "fixtures" / "save_list_there", self.save_dir)
        path = before / "players" / "alice.json"
        self.assertEqual(path.read_text("utf-8").count('"there": ['), 3)                  # two, and one in `previous`
        for back in (False, True):
            with self.subTest(back=back):
                if back:                                    # the world does not know of the last turn: the one before it holds
                    shutil.rmtree(self.save_dir)
                    shutil.copytree(HERE / "fixtures" / "save_list_there", self.save_dir)
                    world = json.loads((before / "world.json").read_text("utf-8"))
                    world["commits"]["alice"] = json.loads(path.read_text("utf-8"))["previous"]["commit"]
                    (before / "world.json").write_text(json.dumps(world), "utf-8")
                w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)     # (the card has `afterwards` now)
                self.addCleanup(w.close)
                self.assertEqual(w.players["alice"].turns, 1 if back else 2)
                self.act(w, LIT)
                self.assertEqual(Session._recorded(w.players["alice"].talk("zone-a").history), {})
                self.assertEqual(self.told(w)[0], [["守門人"]] * 2)                       # (whom they met is kept beside it)
                w.close()
        kept = shared.SharedSave.open(self.save_dir)
        self.addCleanup(kept.close)
        shutil.copy(HERE / "fixtures" / "save_list_there" / "players" / "alice.json", path)
        was, state = path.read_bytes(), shared._player_from_json(kept.read_player("alice"))
        state.name = "阿岩"                                     # (what the change is to write over it)
        world = kept.read_world()
        kept.keep_before_change([state], self.lock, {**world, "turn": world["turn"] + 1})
        path.write_bytes(kept._player_file(state.to_json())[1])
        self.assertEqual(kept.before_change(), {"alice": was})                             # (that copy is read)
        self.assertIn('"there": [', (self.save_dir / shared.CHANGE_DIR / "alice.json").read_text("utf-8"))

    def test_the_longest_name_there_is_kept_and_one_longer_is_not_noted(self):
        for chars, noted in ((200, True), (201, False)):
            with self.subTest(chars):
                name = "守" * chars
                self.guard(until=["lantern_lit"], name=name)
                self.reload()
                w = self.make_world(memory=False)
                result = w.act("alice", "我說話。", script(plan("說話", [name]), scene("他點點頭。", [name], [(name, "路上小心。")])))
                self.assertTrue(result.committed, result.notes)
                self.assertEqual("there" in w.players["alice"].talk("zone-a").history[-1], noted)
                w.close()
                SharedWorld.open(self.zones, self.save_dir, memory=False).close()
                shutil.rmtree(self.save_dir)


class FormatTests(UntilCase):
    def errors(self, zone="zone-a") -> list[str]:
        return validate_zone(self.pack, f"zones/{zone}").errors

    def test_similar_names_in_quests_and_choices(self):
        for here, later in (("Ivan", "İvan"), ("İvan", "Ivan")):
            card(self.zone_dir("zone-a"), "npc-first", here)
            card(self.zone_dir("zone-a"), "npc-next", later, requires=["relic_found"])
            path = self.quest("quest-help", rules=[("helped", "{}")])
            path.write_text(path.read_text("utf-8").replace("quest-help的委託", here + " 的委託"), "utf-8")
            self.reload()
            for shared_game in (False, True):
                with self.subTest(here=here, shared=shared_game):
                    reply = scene(here + " 接過你手中的油燈。", [here])
                    reply["choices"] = ["去找" + later, "跟著" + here, "走回岸邊"]
                    model = script(plan("幫忙", [here], ["helped"]), reply)
                    if shared_game:
                        w = self.make_world(save=False, memory=False)
                        result = w.act("alice", "我把燈還給 " + here, model, attempts=1)
                    else:
                        result = Session(World(self.zones["zone-a"]), model, attempts=1).act("我把燈還給 " + here)
                    self.assertEqual(result.flags_set, ("helped",))
                    self.assertEqual(result.choices, ("跟著" + here, "走回岸邊"))

    def test_a_trigger_can_name_the_person_already_here(self):
        from theseed.pack.triggers import triggers_not_told
        card(self.zone_dir("zone-a"), "npc-first", "Ivan")
        card(self.zone_dir("zone-a"), "npc-next", "İvan", requires=["relic_found"])
        self.quest("quest-help", rules=[("helped", '{trigger: "幫 Ivan 拿油燈"}'), ("met", '{trigger: "找 İvan"}')])
        self.reload()
        world = World(self.zones["zone-a"])
        self.assertEqual((world.trigger_of("helped"), world.trigger_of("met")), ("幫 Ivan 拿油燈", ""))
        self.assertFalse(any("helped" in warning for warning in triggers_not_told(world.zone)))

    def test_only_the_departed_spelling_is_masked(self):
        card(self.zone_dir("zone-a"), "npc-first", "Ivan")
        self.guard(name="İvan", until=["lantern_lit"])
        self.reload()
        s = Session(World(self.zones["zone-a"]), None)
        s.world.flags.add("lantern_lit")
        s.planner_history = [{"role": "assistant", "content": json.dumps({"beat": "Ivan 和 İvan"})}]
        self.assertEqual(json.loads(s._planner_sent()[0][0]["content"])["beat"], "Ivan 和 那個人")

    def test_distinct_names_do_not_create_a_quest_cycle(self):
        card(self.zone_dir("zone-a"), "npc-first", "Ivan")
        card(self.zone_dir("zone-a"), "npc-next", "İvan", requires=["helped"])
        path = self.quest("quest-help", rules=[("helped", "{}")])
        path.write_text(path.read_text("utf-8").replace("quest-help的委託", "Find Ivan"), "utf-8")
        self.assertEqual(self.errors(), [])
        path.write_text(path.read_text("utf-8").replace("Find Ivan", "Find İvan"), "utf-8")
        self.assertTrue(any("helped" in e for e in self.errors()))

    def test_a_quest_title_waits_for_the_same_names_as_in_play(self):
        self.guard(name="İpek", requires=["meet"], after=None)
        path = self.quest("quest-find", rules=[("meet", "{}")])
        self.assertEqual(self.errors(), [])
        path.write_text(path.read_text("utf-8").replace("quest-find的委託", "Find Ipek"), "utf-8")
        self.assertTrue(any("meet" in e for e in self.errors()), self.errors())

    def test_what_may_be_written(self):
        path = self.guard(until=["lantern_lit"])
        self.assertEqual(self.errors(), [])
        good = path.read_text("utf-8")
        for bad in ('"lantern_lit"', "[3]", '["a b"]', "null", '{"a": 1}'):
            path.write_text(good.replace('["lantern_lit"]', bad), "utf-8")
            self.assertTrue(any("npc-gate.md: appears_when must be" in e for e in self.errors()), bad)
        path.write_text(good.replace('["lantern_lit"]', '["no_such_flag"]'), "utf-8")
        self.assertTrue(any("npc-gate.md: appears_when flag 'no_such_flag' is not declared" in e for e in self.errors()))
        path.write_text(good.replace('["lantern_lit"]', '["zone-a/lantern_lit"]'), "utf-8")
        self.assertTrue(any("names this zone" in e for e in self.errors()))
        path.write_text(good.replace("until_flags", "untill_flags"), "utf-8")
        self.assertTrue(any("appears_when must be" in e for e in self.errors()))
        path.unlink()
        for bad, said in (('"a"', "until_flags: invalid value"), ('["no_such_flag"]', "until_flags flag 'no_such_flag' is not declared"),
                          ('["zone-b/tide_bell_tolled"]', "is not a shared flag")):
            self.quest("quest-raft", f"until_flags: {bad}", rules=[("raft_built", "{}")])
            self.assertTrue(any("quest" in e and said in e for e in self.errors()), (bad, self.errors()))

    def test_what_may_be_said_of_them_afterwards(self):
        path = self.guard(until=["lantern_lit"], after="他說：「往南邊去」")
        zone = validate_zone(self.pack, "zones/zone-a")
        self.assertEqual((zone.errors, zone.warnings), ([], []))
        self.assertEqual(next(n for n in zone.zone.npcs if n.id == "npc-gate").afterwards, "他說：「往南邊去」")
        good = path.read_text("utf-8")
        for bad in ('""', '"  "', "3", "[]", '"a\\nb"', '"【任務】x"', '" ===== x"', '"︻任務︼x"', '"＝＝＝＝＝"', '"\u0307【任務】x"', json.dumps("長" * 121, ensure_ascii=False)):
            path.write_text(good.replace(json.dumps("他說：「往南邊去」", ensure_ascii=False), bad), "utf-8")
            self.assertTrue(any("npc-gate.md: appears_when.afterwards must be one line" in e for e in self.errors()), (bad, self.errors()))
        path.write_text(good.replace('  until_flags: ["lantern_lit"]\n', ""), "utf-8")
        self.assertTrue(any("afterwards is what is said once until_flags ended it: there are none" in e for e in self.errors()), self.errors())
        # none is a warning; so is one that speaks of somebody who may not be there
        self.guard(until=["lantern_lit"], after=None)
        self.assertEqual([w.split(":")[1] for w in validate_zone(self.pack, "zones/zone-a").warnings], [" until_flags without afterwards"])
        card(self.zone_dir("zone-a"), "npc-hidden", "白狼", requires=["lantern_lit"])
        for after, said in (("去找白狼了", 1), ("去找老船家了", 0)):
            self.guard(until=["lantern_lit"], after=after)
            warnings = validate_zone(self.pack, "zones/zone-a").warnings
            self.assertEqual([("afterwards speaks of '白狼'" in w) for w in warnings], [True] * said, warnings)
        # nor of one of another zone, nor of a place that is hidden in this one or that
        card(self.zone_dir("zone-b"), "npc-owl", "夜梟", requires=["tide_bell_tolled"])
        for zone, place in (("zone-a", "舊礦道"), ("zone-b", "鹽窖")):
            readme = self.zone_dir(zone) / "README.md"
            readme.write_text(readme.read_text("utf-8") + f"\n## 地圖\n\n1. **{place}（隱藏）**：x\n", "utf-8")
        for after, where in (("去找夜梟了", "zones/zone-b/npcs/npc-owl.md"), ("去舊礦道了", "which the README calls hidden"), ("去鹽窖了", "which zones/zone-b/README.md calls hidden"), ("去鎮上了", None)):
            with self.subTest(after):
                self.guard(until=["lantern_lit"], after=after)
                self.reload()
                found = [w for z in ("zone-a", "zone-b") for w in validate_zone(self.pack, f"zones/{z}").warnings]
                self.assertEqual(cross_zone_validate([load_zone(self.pack, f"zones/{z}") for z in ("zone-a", "zone-b")], ValidationLimits(), found), [])
                found = [w for w in found if "afterwards speaks of" in w]
                self.assertEqual(len(found), where is not None, found)
                self.assertTrue(where is None or where in found[0], found)

    def test_a_place_that_speaks_of_somebody_of_any_zone_who_is_not_always_there(self):
        readme = self.zone_dir("zone-a") / "README.md"
        plain = readme.read_text("utf-8")
        card(self.zone_dir("zone-a"), "npc-hidden", "霜", requires=["lantern_lit"])
        card(self.zone_dir("zone-b"), "npc-wolf", "白狼", requires=["tide_bell_tolled"])
        for text, here, there in (("這是霜的藏身處", 1, 0), ("霜住在這裡", 1, 0), ("霜降的早晨", 1, 0), ("屋頂上結了霜", 1, 0), ("白狼的藏身處", 0, 1), ("石板路", 0, 0)):
            with self.subTest(text):
                readme.write_text(plain + f"\n## 地圖\n\n- **船塢**：{text}。\n", "utf-8")
                self.assertEqual(len(validate_zone(self.pack, "zones/zone-a").warnings), here)
                zones, told = [load_zone(self.pack, f"zones/{z}") for z in ("zone-a", "zone-b")], []
                self.assertEqual(cross_zone_validate(zones, ValidationLimits(), told), [])
                self.assertEqual([("zones/zone-a/README.md: the place '船塢' speaks of '白狼' (zones/zone-b/npcs/" in w) for w in told], [True] * there, told)
        # and a player who asks for that one is told as much as of a name nobody has
        readme.write_text(plain + "\n## 地圖\n\n- **船塢**：白狼的藏身處。\n", "utf-8")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a")], memory=False, save=False)
        self.assertNotIn("藏身處", self.asked_for(w, "我去找白狼"))
        self.assertIn("藏身處", self.asked_for(w, "我去船塢"))

    def asked_for(self, w, line) -> str:
        model = script(PLAIN[0], scene(line * 5))
        self.assertTrue(w.act("alice", line, model).committed)
        return "\n".join(c["messages"][-1]["content"] for c in model.calls)

    def test_a_pack_without_them_is_as_it_was(self):
        self.reload()
        for zone in self.zones.values():
            self.assertEqual([n.until_flags for n in zone.npcs] + [q.until_flags for q in zone.quests],
                             [()] * (len(zone.npcs) + len(zone.quests)))
            self.assertEqual((World(zone).ending, zone.warnings), ({}, []))


class TooEarlyTests(UntilCase):
    """An end is for good, so one that comes with the beginning, or before what is still waited for, is said."""

    def report(self):
        return run_audit_report(self.pack, strict=True)

    def test_an_npc_who_can_never_appear(self):
        self.guard(requires=["relic_shown"], until=["relic_found"])              # relic_shown needs relic_found
        errors = validate_zone(self.pack, "zones/zone-a").errors
        self.assertEqual([e for e in errors if "never" in e],
                         ["npcs/npc-gate.md: appears_when: until_flags 'relic_found' holds as soon as its requires_flags do "
                          "(the NPC can never appear)"])
        self.guard(requires=["relic_found"], until=["relic_shown"])              # the other way round is what it is for
        self.assertEqual(self.errors(), [])

    def errors(self):
        zone = validate_zone(self.pack, "zones/zone-a")
        return zone.errors + zone.warnings

    def test_a_flag_that_can_never_be_established(self):
        self.guard(until=["lantern_lit"])
        self.quest("quest-raft", rules=[("raft_built", '{requires_flags: ["lantern_lit"], npc_present: ["npc-gate"]}')])
        self.assertEqual(self.errors(), ["flag_rules.raft_built: needs 'lantern_lit', and once that holds NPC 'npc-gate', whom its "
                                         "rule wants on stage, is gone (it can never be established)"])
        self.quest("quest-raft", 'until_flags: ["lantern_lit"]', rules=[("raft_built", '{requires_flags: ["lantern_lit"]}')])
        self.assertEqual(self.errors(), ["flag_rules.raft_built: needs 'lantern_lit', and once that holds quests/quest-raft.md is "
                                         "over (it can never be established)"])
        # the flag that ends them is itself set while they are there
        self.guard(until=["raft_built"])
        self.quest("quest-raft", 'until_flags: ["raft_built"]', rules=[("raft_built", '{npc_present: ["npc-gate"]}')])
        self.assertEqual(self.errors(), [])

    def test_a_flag_still_waited_for_that_an_end_may_come_before(self):
        """A warning: some players will not run into it."""
        self.quest("quest-raft", 'until_flags: ["raft_sunk"]', rules=[("raft_built", "{}"), ("raft_sunk", "{}")])
        self.quest("quest-sail", rules=[("raft_sailed", '{requires_flags: ["raft_built"]}')])
        self.assertEqual(self.errors(), ["flag_rules.raft_built: once 'raft_sunk' holds quests/quest-raft.md is over, though that does "
                                         "not wait for this flag and flag_rules.raft_sailed does: whoever comes to the end first can "
                                         "never go on there"])
        report = self.report()
        self.assertEqual((report.failed, report.warnings), (0, 1))
        self.assertIn("whoever comes to the end first can never go on there", report.text)
        self.quest("quest-raft", 'until_flags: ["raft_sunk"]',                    # the end waits for it: nothing to miss
                   rules=[("raft_built", "{}"), ("raft_sunk", '{requires_flags: ["raft_built"]}')])
        self.assertEqual(self.errors(), [])
        self.quest("quest-raft", 'until_flags: ["raft_sunk"]', rules=[("raft_built", "{}"), ("raft_sunk", "{}")])
        self.quest("quest-sail", 'until_flags: ["raft_sunk"]', rules=[("raft_sailed", '{requires_flags: ["raft_built"]}')])
        self.assertEqual(self.errors(), [])                                       # what waits is over with it

    def test_what_a_world_flag_needs_of_a_player_is_not_known_of_another(self):
        """`harbor_bell_rung` is the world's: whoever rang it had the lantern lit, this player may not have."""
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        old = 'harbor_bell_rung:\n    scope: "world"\n    requires_flags: []'
        self.assertIn(old, text)
        path.write_text(text.replace(old, old.replace("[]", '["lantern_lit"]')), "utf-8")
        self.guard(requires=["harbor_bell_rung"], until=["lantern_lit"])
        self.assertEqual(self.errors(), [])

    def test_a_world_flag_behind_a_players_own_is_followed_all_the_same(self):
        """Whoever rang the bell had shown the relic, for which the world's `raft_sunk` had to hold: it holds for all."""
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        old = 'harbor_bell_rung:\n    scope: "world"\n    requires_flags: []'
        path.write_text(text.replace(old, old.replace("[]", '["raft_built"]')), "utf-8")
        self.quest("quest-raft", rules=[("raft_built", '{requires_flags: ["raft_sunk"]}'), ("raft_sunk", '{scope: "world"}')])
        self.guard(requires=["harbor_bell_rung"], until=["raft_sunk"])
        self.assertEqual(self.errors(), ["npcs/npc-gate.md: appears_when: until_flags 'raft_sunk' holds as soon as its requires_flags "
                                         "do (the NPC can never appear)"])
        self.guard(requires=["harbor_bell_rung"], until=["raft_built"])            # his own, which this player may not have
        self.assertEqual(self.errors(), [])

    def test_what_its_quest_waits_for_holds_when_a_flag_without_a_trigger_is_set(self):
        """The quest waits for the lantern, and is over with it: the flag never comes about, unless a trigger tells of it."""
        lines = ('prerequisites: ["lantern_lit"]', 'until_flags: ["lantern_lit"]')
        self.quest("quest-raft", *lines, rules=[("raft_built", "{}")])
        self.assertEqual(self.errors(), ["flag_rules.raft_built: needs 'lantern_lit', and once that holds quests/quest-raft.md is over (it can never "
                                         "be established)"])
        self.quest("quest-raft", *lines, rules=[("raft_built", '{trigger: "紮好木筏"}')])
        self.assertEqual(self.errors(), [])
        # of two quests each waits for what ends it; when one of them does not, the flag may be set
        self.quest("quest-raft", *lines, rules=[("raft_built", "{}")])
        for second, told in ((('prerequisites: ["relic_found"]', 'until_flags: ["relic_found"]'), 1), (('prerequisites: ["relic_found"]',), 0)):
            path = self.quest("quest-sail", *second, rules=[("raft_sailed", '{trigger: "揚帆"}')])
            path.write_text(path.read_text("utf-8") + "\n紮好木筏 → `world_flag.raft_built = true`\n", "utf-8")
            self.assertEqual(len([e for e in self.errors() if "raft_built" in e]), told, self.errors())

    def test_a_flag_of_two_quests_is_over_when_both_are(self):
        first = [("raft_built", '{requires_flags: ["lantern_lit"]}')]
        self.quest("quest-raft", 'until_flags: ["lantern_lit"]', rules=first)
        def second(*lines):                         # (a flag of another quest's rules, declared by the text)
            path = self.quest("quest-sail", *lines, rules=[("raft_sailed", "{}")])
            path.write_text(path.read_text("utf-8") + "\n紮好木筏 → `world_flag.raft_built = true`\n", "utf-8")
        second('until_flags: ["lantern_lit"]')
        told = [e for e in self.errors() if "raft_built" in e]
        self.assertEqual(told, ["flag_rules.raft_built: needs 'lantern_lit', and once that holds every quest that declares it is over (it "
                                "can never be established)"], self.errors())
        # each by a flag of its own, and both hold by then
        self.quest("quest-raft", 'until_flags: ["relic_found"]', rules=[("raft_built", '{requires_flags: ["lantern_lit", "relic_found"]}')])
        self.assertEqual([e for e in self.errors() if "raft_built" in e],
                         ["flag_rules.raft_built: once what it needs holds, every quest that declares it is over (it can never be established)"])
        self.quest("quest-raft", 'until_flags: ["lantern_lit"]', rules=first)
        second()                                                                  # one of them goes on, and the flag with it
        self.assertEqual([e for e in self.errors() if "raft_built" in e], [])
        # an end they share, and one of its own each, both of which hold by then
        needs = [("raft_built", '{requires_flags: ["relic_found", "harbor_bell_rung"]}')]
        self.quest("quest-raft", 'until_flags: ["lantern_lit", "relic_found"]', rules=needs)
        second('until_flags: ["lantern_lit", "harbor_bell_rung"]')
        self.assertEqual([e for e in self.errors() if "raft_built" in e],
                         ["flag_rules.raft_built: once what it needs holds, every quest that declares it is over (it can never be established)"])

    def test_what_waits_for_a_flag_of_two_quests_is_told_as_for_one(self):
        self.guard(requires=["raft_built"], until=["raft_sunk"], after=AFTER)
        self.quest("quest-raft", 'until_flags: ["lantern_lit"]', rules=[("raft_built", "{}"), ("raft_sunk", "{}")])
        one = [e for e in self.errors() if "raft_built" in e]
        self.assertEqual(len(one), 1, self.errors())
        self.assertIn("whoever comes to the end first can never go on there", one[0])
        path = self.quest("quest-sail", 'until_flags: ["lantern_lit"]', rules=[("raft_sailed", "{}")])
        path.write_text(path.read_text("utf-8") + "\n紮好木筏 → `world_flag.raft_built = true`\n", "utf-8")
        self.assertEqual([e for e in self.errors() if "raft_built" in e],
                         [one[0].replace("quests/quest-raft.md is over", "every quest that declares it is over")])

    def test_an_error_found_before_the_steps_ran_out_is_told(self):
        self.guard(requires=["relic_found"], until=["relic_found"])
        many = [f"step_{n}" for n in range(60)]
        self.quest("quest-long", 'until_flags: ["lantern_lit"]',
                   rules=[(f, json.dumps({"requires_flags": many[:n]})) for n, f in enumerate(many)])
        zone = validate_zone(self.pack, "zones/zone-a", limits=ValidationLimits(max_graph_steps=3000))
        self.assertTrue(any("what until_flags ends too early was not all looked for" in w for w in zone.warnings), zone.warnings)
        self.assertEqual([e for e in zone.errors if "can never appear" in e],
                         ["npcs/npc-gate.md: appears_when: until_flags 'relic_found' holds as soon as its requires_flags do (the NPC "
                          "can never appear)"])

    def test_the_rest_of_a_large_pack_does_not_use_up_what_this_takes(self):
        """The search for ends that come too early has steps of its own: an NPC who can never appear stays an error,
        however many the search for loops and for prerequisites that exclude each other takes."""
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        path.write_text(text.replace('keepsake_received:\n    requires_flags: []',
                                     'keepsake_received:\n    requires_flags: ["relic_found"]'), "utf-8")
        self.guard(zone="zone-b", requires=["zone-a/keepsake_received"], until=["zone-a/relic_found"])
        many = [f"step_{n}" for n in range(60)]
        self.quest("quest-long", zone="zone-b", rules=[(f, json.dumps({"requires_flags": many[:n]})) for n, f in enumerate(many)])
        zones = [load_zone(self.pack, f"zones/{zone}") for zone in ("zone-a", "zone-b")]
        warnings = []
        errors = cross_zone_validate(zones, ValidationLimits(max_graph_steps=1500), warnings)
        self.assertEqual([("across zones were not all looked for" in w) for w in warnings], [True], warnings)
        self.assertEqual([("npc-gate" in e and "can never appear" in e) for e in errors], [True], errors)

    def test_the_id_of_a_world_flag_may_not_name_one_a_players_own_flag_ends(self):
        """For one player they are gone, for the next they are there: `appears_to_some` has it so, and so has the audit."""
        self.quest("quest-raft", rules=[("gatekeeper_found", '{scope: "world"}')])
        for until, said in (("lantern_lit", True), ("harbor_bell_rung", False)):
            path = self.guard(until=[until])
            path.write_text(path.read_text("utf-8").replace("aliases: []", 'aliases: ["gatekeeper"]'), "utf-8")
            text = self.report().text
            self.assertEqual("may not name such an NPC" in text, said, (until, text))
        # and everyone may know of them all the same: they were there for everyone
        path = self.guard(until=["lantern_lit"])
        (self.zone_dir("zone-a") / "quests" / "quest-raft.md").unlink()
        path.write_text(path.read_text("utf-8").replace("is_ai_npc: true\n", "is_ai_npc: true\npublicly_known: true\n"), "utf-8")
        self.assertEqual((self.report().failed, self.report().warnings), (0, 0), self.report().text)

    def test_across_the_zones_of_a_pack(self):
        """What a shared flag needs in its own zone counts in another; one zone alone cannot know it."""
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        old = 'keepsake_received:\n    requires_flags: []'
        self.assertIn(old, text)
        path.write_text(text.replace(old, old.replace("[]", '["relic_found"]')), "utf-8")
        self.guard(zone="zone-b", requires=["zone-a/keepsake_received"], until=["zone-a/relic_found"])
        self.assertEqual(validate_zone(self.pack, "zones/zone-b").errors, [])
        with self.assertRaisesRegex(PackZonesError, "zones/zone-b/npcs/npc-gate.md: appears_when: until_flags 'zone-a/relic_found' "
                                                    "holds as soon as its requires_flags do"):
            zones_of_pack(self.pack)
        self.assertTrue(self.report().failed)
        self.guard(zone="zone-b", until=["zone-a/keepsake_received"])
        self.reload()
        # what one zone sees on its own is said once
        self.guard(requires=["relic_shown"], until=["relic_found"])
        said = [line for line in self.report().text.splitlines() if "can never appear" in line]
        self.assertEqual(len(said), 1, said)


if __name__ == "__main__":
    unittest.main()
