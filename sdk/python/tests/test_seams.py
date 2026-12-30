#!/usr/bin/env python3
"""What only shows when several parts work together: the opening of every player's own zone, somebody who is known in one zone and
waits in another, a turn that is judged by a newer world, and a preview in the middle of a turn.

    python sdk/python/tests/test_seams.py
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_known_npcs import KEEPER, KEEPER_ID, KnownCase, card  # noqa: E402
from test_shared_world import LIT, PLAIN, contents, plan, scene, script  # noqa: E402

from theseed.core.sections import SEC_OPENING  # noqa: E402
from theseed.pack import analysis, run_audit_report, validate_zone  # noqa: E402
from theseed.pack.analysis import cross_zone_validate  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.shared import reply_digest  # noqa: E402
from theseed.world import World  # noqa: E402

TIDE = [plan("敲潮鐘", [], ["tide_bell_tolled"]), scene("潮鐘響了一聲，海面像被誰撫平了一瞬。")]


class SeamCase(KnownCase):
    def quest(self, zone: str, name: str, title: str, *lines: str, rules: str = "", text: str = "") -> None:
        (self.zone_dir(zone) / "quests" / f"{name}.md").write_text(
            f'---\nquest_id: "{name}"\ntitle: "{title}"\ntype: "side_story"\nzone_id: "{zone}"\nrecommended_level: 1\nrepeatable: false\n'
            + "".join(line + "\n" for line in lines) + (f"flag_rules:\n{rules}" if rules else "") + f"---\n\n# {title}\n\n{text}\n", "utf-8")

    def sent(self, w, player="alice", action="我走上石階。", replies=None) -> list[str]:
        self.n = getattr(self, "n", 0) + 1
        model = script(*(replies or (PLAIN[0], scene(f"第 {self.n} 陣風吹過，{'浪雲燈繩石木沙'[self.n % 7] * 12}。"))))
        result = w.act(player, action, model)
        self.assertTrue(result.committed, result.notes)
        return [contents(c["messages"]) for c in model.calls]


class OpeningTests(SeamCase):
    A, B = "港口的舊燈塔旁有一座", "隔著海峽的市集不大"

    def opened(self, w, player="alice") -> list[tuple[bool, bool]]:
        return [(f'{SEC_OPENING}\n"{self.A}' in text, f'{SEC_OPENING}\n"{self.B}' in text) for text in self.sent(w, player)]

    def test_every_player_has_the_opening_of_every_zone_they_come_to(self):
        """With the first turn there of each, whatever turn of the world it is; again when they come back, as the card is shown."""
        for memory in (False, True):
            with self.subTest(memory=memory):
                w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=memory, save=False)
                self.assertEqual(self.opened(w), [(True, False)] * 2)
                self.assertEqual(self.opened(w), [(False, False)] * 2)
                self.assertEqual(self.opened(w, "bob"), [(True, False)] * 2)
                w.enter("alice", "zone-b")
                self.assertEqual(self.opened(w), [(False, True)] * 2)
                self.assertEqual(self.opened(w), [(False, False)] * 2)
                self.assertEqual(self.opened(w, "bob"), [(False, False)] * 2)
                w.enter("alice", "zone-a")
                self.assertEqual(self.opened(w), [(True, False)] * 2)

    def test_a_turn_that_was_void_has_not_shown_it(self):
        w = self.make_world(save=False)
        self.assertEqual(w.act("alice", "我走上石階。", script(PLAIN[0], TimeoutError(), TimeoutError())).status, "discarded")
        self.assertEqual(self.opened(w), [(True, False)] * 2)

    def test_a_game_of_one_has_it_with_its_first_turn(self):
        model = script(*PLAIN, PLAIN[0], scene("石階往上，風很冷。"))
        session = Session(World(self.zones["zone-a"]), model)
        for _ in range(2):
            self.assertTrue(session.act("我走上石階。").committed)
        self.assertEqual([SEC_OPENING in contents(c["messages"][-1:]) for c in model.calls], [True, True, False, False])


class KnownHereTests(SeamCase):
    """The keeper of zone-a is there from the beginning, and waits for a flag in zone-b."""

    def setUp(self):
        super().setUp()
        card(self.zone_dir("zone-b"), KEEPER_ID, KEEPER, requires=["tide_bell_tolled"])
        self.quest("zone-a", "quest-keeper", f"{KEEPER}的委託", text="修好纜繩 → `world_flag.rope_mended = true`")
        self.quest("zone-b", "quest-rope", f"{KEEPER}的纜繩", text="找到纜繩 → `world_flag.rope_found = true`")
        self.reload()

    def test_a_quest_that_names_them_is_told_of_where_they_are_known(self):
        w = self.make_world(memory=False)
        for text in self.sent(w):
            self.assertIn(f"{KEEPER}的委託", text)
            self.assertIn("rope_mended", text)
        self.assertEqual(w.act("alice", "我修好纜繩。", script(plan("修纜繩", [], ["rope_mended"]), scene("纜繩繃緊了，船不再晃。"))).flags_set, ("rope_mended",))
        for text in self.sent(w, "bob"):                                             # and not where they are not there yet
            self.assertNotIn(f"{KEEPER}的纜繩", text)
            self.assertNotIn("rope_found", text)
        self.sent(w, "bob", "我敲潮鐘。", TIDE)
        self.assertIn(f"{KEEPER}的纜繩", self.sent(w, "bob")[0])

    def test_in_a_game_of_one_too(self):
        world = World(self.zones["zone-a"])
        world.join_pack(self.zones)
        self.assertNotIn(KEEPER, world.absent_names())
        self.assertIn("rope_mended", world.settable_flags())
        other = World(self.zones["zone-b"])
        other.join_pack(self.zones)
        self.assertIn(KEEPER, other.absent_names())
        self.assertNotIn("rope_found", other.settable_flags())

    def test_and_by_the_audit(self):
        """The tide bell asks for the flag of the keeper's own quest: no loop, for that quest waits for nobody."""
        path = self.zone_dir("zone-b") / "quests" / "quest-tide.md"
        path.write_text(path.read_text("utf-8").replace('tide_bell_tolled:\n    scope: "world"\n    requires_flags: []', 'tide_bell_tolled:\n    scope: "world"\n    requires_flags: ["zone-a/rope_mended"]'), "utf-8")
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text("utf-8").replace("shared_flags:\n", 'shared_flags:\n  rope_mended:\n    owner: "zone-a"\n', 1), "utf-8")
        self.quest("zone-a", "quest-keeper", f"{KEEPER}的委託", text="修好纜繩 → `world_flag.rope_mended = true`")
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual(report.failed, 0, report.text)

    def test_the_audit_asks_the_card_of_that_zone_when_they_wait_in_both(self):
        """The keeper waits for the lantern in zone-a and for the tide bell in zone-b, which asks for the flag of the quest in zone-a: that
        quest is begun with the lantern, and no loop."""
        card(self.zone_dir("zone-a"), KEEPER_ID, KEEPER, requires=["lantern_lit"])
        path = self.zone_dir("zone-b") / "quests" / "quest-tide.md"
        path.write_text(path.read_text("utf-8").replace('tide_bell_tolled:\n    scope: "world"\n    requires_flags: []', 'tide_bell_tolled:\n    scope: "world"\n    requires_flags: ["zone-a/rope_mended"]'), "utf-8")
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text("utf-8").replace("shared_flags:\n", 'shared_flags:\n  rope_mended:\n    owner: "zone-a"\n', 1), "utf-8")
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual(report.failed, 0, report.text)
        self.reload()
        w = self.make_world(memory=False, save=False)
        self.assertNotIn("rope_mended", self.sent(w)[0])
        self.sent(w, action="我點亮燈籠。", replies=LIT)
        self.assertIn("rope_mended", self.sent(w)[0])

    def test_what_a_card_elsewhere_waits_for_is_not_sure_to_hold(self):
        """`taught` comes with the lantern alone, whatever the heron's card in zone-b waits for: who appears with it may not say the name
        that only that card tells."""
        card(self.zone_dir("zone-a"), "npc-heron", "青鷺", requires=["lantern_lit"])
        card(self.zone_dir("zone-b"), "npc-heron", "青鷺", requires=["tide_bell_tolled"], aliases=["白狼"])
        card(self.zone_dir("zone-a"), "npc-pupil", "白狼的徒弟", requires=["taught"])
        self.quest("zone-a", "quest-heron", "青鷺的委託", text="完成 → `world_flag.taught = true`")
        report = run_audit_report(self.pack, strict=True)
        self.assertIn("the name '白狼的徒弟' holds '白狼'", report.text)
        self.assertEqual(report.failed, 1)

    def test_nor_does_a_text_of_that_zone_speak_of_somebody_too_soon(self):
        readme = self.zone_dir("zone-a") / "README.md"
        readme.write_text(readme.read_text("utf-8") + f"\n## 地圖\n\n- **船塢**：{KEEPER}的船停在這裡。\n", "utf-8")
        self.reload()
        found: list[str] = []
        self.assertEqual(cross_zone_validate(list(self.zones.values()), None, found), [])
        self.assertEqual([w for w in found if "船塢" in w], [])

    def test_nor_what_is_said_of_who_has_left_there(self):
        for zone, told in (("zone-a", 0), ("zone-b", 1)):
            path = card(self.zone_dir(zone), f"npc-smith-{zone[-1]}", "鐵匠", requires=[])
            text, until = path.read_text("utf-8"), "lantern_lit" if zone == "zone-a" else "tide_bell_tolled"
            self.assertIn("  requires_flags: []\n", text)
            path.write_text(text.replace("  requires_flags: []\n", f'  until_flags: ["{until}"]\n  afterwards: "跟著{KEEPER}出海了"\n'), "utf-8")
            self.reload()
            found: list[str] = []
            self.assertEqual(cross_zone_validate(list(self.zones.values()), None, found), [])
            self.assertEqual(len([w for w in (*found, *self.zones[zone].warnings) if "afterwards speaks of" in w and f"npc-smith-{zone[-1]}" in w]), told, found)

    def test_nor_does_a_title_where_the_zones_are_played_one_by_one(self):
        manifest = self.pack / "world-pack.yaml"
        text = manifest.read_text("utf-8")
        manifest.write_text(text[:text.index("shared_flags:")], "utf-8")
        for path in self.pack.rglob("quest-*.md"):
            path.write_text(path.read_text("utf-8").replace('"zone-a/relic_found"', "").replace('"zone-a/keepsake_received"', ""), "utf-8")
        self.quest("zone-a", "quest-other", "霧娘的委託", text="談過 → `world_flag.told_other = true`")
        card(self.zone_dir("zone-b"), "npc-mist", "霧娘", requires=["tide_bell_tolled"])
        text = run_audit_report(self.pack, strict=True).text
        self.assertIn("the title '霧娘的委託' holds", text)
        self.assertNotIn(f"the title '{KEEPER}的委託' holds", text)


class CostTests(SeamCase):
    def test_a_text_is_compared_with_names_that_are_made_once(self):
        """However many places a zone has, and people who have left: the names of the pack are looked up once for it."""
        readme = self.zone_dir("zone-a") / "README.md"
        readme.write_text(readme.read_text("utf-8") + "\n## 地圖\n\n" + "".join(f"- **船塢{n:02}**：石板路旁有一口井。\n" for n in range(40)), "utf-8")
        for zone in ("zone-a", "zone-b"):
            for n in range(12):
                path = card(self.zone_dir(zone), f"npc-{zone[-1]}-{n:02}", f"船工{zone[-1]}{n:02}", requires=["lantern_lit" if zone == "zone-a" else "tide_bell_tolled"])
                if n < 6:
                    path.write_text(path.read_text("utf-8").replace("  requires_flags:", '  until_flags: ["%s"]\n  afterwards: "出海去了"\n  requires_flags:' % (
                        "relic_found" if zone == "zone-a" else "tide_message_delivered")), "utf-8")
        self.reload()
        zone, everyone = self.zones["zone-a"], [(z, n) for z in self.zones.values() for n in z.npcs]
        for look in (lambda: analysis._absent_in_places(zone, everyone), lambda: analysis._afterwards_too_soon(zone, everyone, [])):
            with unittest.mock.patch.object(analysis, "names_of", side_effect=analysis.names_of) as asked:
                self.assertEqual(look(), [])
            self.assertLessEqual(asked.call_count, 2 * len(everyone))


class NewerWorldTests(SeamCase):
    def test_who_is_there_is_asked_again_at_the_commit(self):
        """While the writer answers, the flag comes that ends one quest and brings somebody whom the title of the other names."""
        card(self.zone_dir("zone-b"), "npc-shen", "沈青", requires=["zone-a/relic_found"])
        self.quest("zone-b", "quest-old", "舊木筏", 'until_flags: ["zone-a/relic_found"]', rules='  raft_built: {scope: "world"}\n')
        self.quest("zone-b", "quest-new", "沈青的委託", text="紮好木筏 → `world_flag.raft_built = true`")
        self.reload()
        w = self.make_world(memory=False, save=False)
        model, out = script(plan("紮木筏", [], ["raft_built"]), scene("木筏晃了晃，浮起來了。")), {}
        real, reached, go_on = model.chat_json, threading.Event(), threading.Event()

        def slow(messages, schema, name, temperature=None):
            reply = real(messages, schema, name, temperature)
            if name == "turn":
                reached.set()
                self.assertTrue(go_on.wait(10))
            return reply
        model.chat_json = slow
        turn = threading.Thread(target=lambda: out.update(r=w.act("bob", "我紮木筏。", model)))
        turn.start()
        self.assertTrue(reached.wait(10))
        w.players["bob"].shared_flags.add("zone-a/relic_found")                     # (as if he had found it himself)
        with w._state_lock:
            layer = w.layer.copy()
            layer.shared_flags.add("zone-a/relic_found")
            layer.version += 1
            w.layer = layer
        go_on.set()
        turn.join(10)
        self.assertEqual((out["r"].status, out["r"].flags_set), ("committed", ("raft_built",)), out["r"].notes)

    def test_a_name_that_surely_comes_later_is_none_too_soon(self):
        """`taught` has no trigger, and its quest is told of once 白狼 appears: whoever waits for it comes after him."""
        card(self.zone_dir("zone-a"), "npc-wolf", "白狼", requires=["lantern_lit"])
        card(self.zone_dir("zone-a"), "npc-pupil", "白狼的徒弟", requires=["taught"])
        self.quest("zone-a", "quest-wolf", "白狼的教誨", text="聽完教誨 → `world_flag.taught = true`")
        self.assertEqual(run_audit_report(self.pack, strict=True).failed, 0, run_audit_report(self.pack, strict=True).text)
        self.quest("zone-a", "quest-wolf", "霧裡的教誨", text="聽完教誨 → `world_flag.taught = true`")
        report = run_audit_report(self.pack, strict=True)
        self.assertIn("the name '白狼的徒弟' holds '白狼'", report.text)
        self.assertEqual(report.failed, 1)


class AloneTests(SeamCase):
    def test_what_ends_too_early_over_the_zones_is_a_warning_where_they_are_played_one_by_one(self):
        """Without `shared_flags` only a shared world holds a quest back for somebody of another zone."""
        for zone, npc, flag, other in (("zone-a", "沈青", "a_done", "白狼"), ("zone-b", "白狼", "b_done", "沈青")):
            self.quest(zone, f"quest-{flag[0]}", "舊事", rules=f"  {flag}: {{trigger: \"做完了\"}}\n")
            card(self.zone_dir(zone), f"npc-{flag[0]}", npc, requires=[flag])
        manifest = self.pack / "world-pack.yaml"
        text = manifest.read_text("utf-8")
        self.quest("zone-a", "quest-x", "白狼的委託", 'until_flags: ["a_done"]', text="聽完 → `world_flag.x_told = true`")
        self.quest("zone-b", "quest-b", "沈青的舊事", text="做完 → `world_flag.b_done = true`")
        for zone in ("zone-a", "zone-b"):
            self.assertEqual(validate_zone(self.pack, f"zones/{zone}").errors, [])                 # (neither sees it alone)
        shared = run_audit_report(self.pack, strict=True)
        self.assertTrue(shared.failed)
        self.assertIn("x_told", shared.text)
        for path in self.pack.rglob("quest-*.md"):
            path.write_text(path.read_text("utf-8").replace('"zone-a/relic_found"', "").replace('"zone-a/keepsake_received"', ""), "utf-8")
        manifest.write_text(text[:text.index("shared_flags:")], "utf-8")
        alone = run_audit_report(self.pack, strict=True)
        self.assertEqual(alone.failed, 0, alone.text)
        self.assertRegex(alone.text, r"- warning: .*x_told.*in a shared world, where every zone counts, it never can")
        block = alone.text.split("## ⚠ played as one shared world\n")[1].split("\n\n")[0].splitlines()
        self.assertTrue(all("in a shared world, where every zone counts, it never can" in line for line in block), block)
        self.assertNotIn("it never can", alone.text.partition("## ⚠ names of NPCs")[2])
        self.assertEqual(alone.warnings, alone.text.count("- warning: "))


class PreviewTests(SeamCase):
    def test_a_preview_in_the_middle_of_a_turn_changes_nothing_of_it(self):
        """The turn only looks and the preview does not, and the other way round; from the same thread and from another."""
        for line, preview, kept in (("我四處看看。", "我點亮燈籠。", ()), ("我點亮燈籠。", "我四處看看。", ("lantern_lit",))):
            for apart in (False, True):
                with self.subTest(line, apart=apart):
                    model = script(*LIT) if kept else script(LIT[0], *PLAIN)
                    session = Session(World(self.zones["zone-a"]), model)
                    real, may = model.chat_json, []

                    def asked(*args, **options):
                        reply = real(*args, **options)
                        look = threading.Thread(target=session.preview, args=(preview,))
                        look.start(), look.join(10)
                        if not apart:
                            session.preview(preview)
                        may.append("lantern_lit" in session.world.settable_flags())
                        return reply
                    model.chat_json = asked
                    self.assertEqual(session.act(line).flags_set, kept)
                    self.assertEqual(set(may), {bool(kept)})

    def test_who_asks_from_elsewhere_is_told_what_may_be_set(self):
        model = script(LIT[0], *PLAIN)
        session, other = Session(World(self.zones["zone-a"]), model), World(self.zones["zone-a"])
        real, seen = model.chat_json, []

        def asked(*args, **options):
            seen.append(("lantern_lit" in session.world.settable_flags(), "lantern_lit" in other.settable_flags()))
            return real(*args, **options)
        model.chat_json = asked
        session.act("我四處看看。")
        self.assertEqual(set(seen), {(False, True)})
        self.assertIn("lantern_lit", session.world.settable_flags())


class WithheldTests(SeamCase):
    def test_a_turn_a_host_cannot_vouch_for_is_in_no_request(self):
        for memory in (False, True):                                             # (the writer's history, and the planner's own)
            with self.subTest(memory=memory):
                w = self.make_world(memory=memory, save=False)
                self.sent(w, action="我拾起一枚黃玉石，走向小屋。", replies=[plan("拾起黃玉石"), scene("黃玉石在掌心發涼。")])
                mark = w.players["alice"].commit
                self.sent(w, action="我坐在堤邊。", replies=[plan("坐在堤邊"), scene("潮水慢慢退了下去。")])
                self.assertIn("黃玉石", "".join(self.sent(w)))
                model = script(PLAIN[0], scene("石階往上，風很冷。"))
                self.assertTrue(w.act("alice", "我走上石階。", model, withheld=[mark]).committed)
                said = [contents(c["messages"]) for c in model.calls]
                self.assertEqual(["黃玉石" in text for text in said], [False, False])
                self.assertEqual(["坐在堤邊" in text for text in said], [True, True])

    def test_nor_what_is_kept_of_the_last_one(self):
        w = self.make_world(memory=True, save=False)
        self.sent(w, action="我點亮黃玉石燈。", replies=[plan("點亮黃玉石燈", [], ["lantern_lit"]), LIT[1]])
        model = script(*PLAIN)
        self.assertTrue(w.act("alice", "我走上石階。", model, withheld=[w.players["alice"].commit]).committed)
        said = contents(model.calls[0]["messages"])
        self.assertNotIn("黃玉石", said)
        self.assertNotIn('"成立旗標"', said)

    def test_nor_where_its_plan_went(self):
        """The places a planner is told of are those of the last plan as well: not of one that is held back."""
        w = self.make_world(memory=True, save=False)
        self.sent(w, action="我坐下。", replies=[plan("走進舊燈塔工具間"), scene("木門咿呀一聲。")])
        for withheld, there in ((), True), ([w.players["alice"].commit], False):
            model = script({**PLAIN[0], "beat": 1}, {**PLAIN[0], "beat": 1})
            self.assertEqual(w.act("alice", "我站起來。", model, withheld=withheld).status, "discarded")
            self.assertEqual("落灰的木箱" in contents(model.calls[0]["messages"][-1:]), there)

    def test_a_plan_that_outlives_its_reply_is_held_back_as_long_as_it_is_there(self):
        """The third way is what a server wrote for a while: the reply has its mark, and the plan had none yet."""
        for marked in (True, False, "the reply"):
            with self.subTest(marked=marked):
                w = self.make_world(memory=True, save=False)
                self.sent(w, action="我拾起一枚黃玉石。", replies=[plan("拾起黃玉石"), scene("黃玉石在掌心發涼。")])
                state = w.players["alice"]
                named = [state.commit, "zone-a/" + reply_digest(state.talk("zone-a").history[-1]["content"])]
                if marked == "the reply":
                    state.talk("zone-a").planner_history[-1].pop("commit")
                if not marked:
                    for message in (*state.talk("zone-a").history, *state.talk("zone-a").planner_history):
                        message.pop("commit", None)
                self.sent(w, action="我坐在堤邊。", replies=[plan("坐在堤邊"), scene("潮水慢慢退了下去。")])
                w.trim_history("alice", keep=2, planner_keep=4)
                self.assertNotIn("黃玉石", json.dumps(w.players["alice"].talk("zone-a").history, ensure_ascii=False))
                self.assertIn(named[0] if marked else named[1], w.holds_replies("alice", named))
                model = script(*PLAIN)
                self.assertTrue(w.act("alice", "我走上石階。", model, withheld=named).committed)
                self.assertNotIn("黃玉石", contents(model.calls[0]["messages"]))
                w.trim_history("alice", keep=0, planner_keep=0)
                self.assertEqual(w.holds_replies("alice", named), set())

    def test_nor_what_the_engine_makes_of_the_history_itself(self):
        """The writing the player used, that they looked before and whom they met: none of it is known by a turn that is held back."""
        with self.subTest("another writing system"):
            said = "招牌上寫著「さくらさくらがさいている」。"
            for held_back in (False, True):
                w = self.make_world(memory=False, save=False)
                self.sent(w, action="我唸出「さくらさくらがさいている」。", replies=PLAIN)
                self.sent(w, action="我坐在堤邊。")
                mark = w.players["alice"].talk("zone-a").history[1]["commit"]
                model = script(PLAIN[0], scene(said), scene("招牌上的字已經褪色了。"))
                result = w.act("alice", "我看招牌。", model, withheld=[mark] if held_back else [])
                self.assertEqual((result.status, "さくら" in result.text), ("committed", not held_back), result.notes)
        with self.subTest("the first look"):
            for held_back in (False, True):
                w = self.make_world(memory=False, save=False)
                self.sent(w, action="我坐下。", replies=PLAIN)
                result = w.act("alice", "我四處看看。", script(PLAIN[0], scene("嗯。", ["沒有這個人"]), scene("嗯。", ["沒有這個人"])),
                               withheld=[w.players["alice"].commit, "zone-a/" + reply_digest(w.players["alice"].last_replies["zone-a"])] if held_back else [])
                self.assertEqual((result.told_by_engine, "港口的舊燈塔旁有一座" in result.text), (True, held_back), result.notes)

    def test_plans_from_before_they_had_marks_are_all_held_back(self):
        w = self.make_world(memory=True, save=False)
        self.sent(w, action="我拾起一枚黃玉石。", replies=[plan("拾起黃玉石"), scene("黃玉石在掌心發涼。")])
        mark = w.players["alice"].commit
        for message in w.players["alice"].talk("zone-a").planner_history:
            message.pop("commit", None)
        self.sent(w, action="我坐在堤邊。", replies=[plan("坐在堤邊"), scene("潮水慢慢退了下去。")])
        model = script(*PLAIN)
        self.assertTrue(w.act("alice", "我走上石階。", model, withheld=[mark]).committed)
        self.assertNotIn("黃玉石", contents(model.calls[0]["messages"]))
        self.assertIn("坐在堤邊", contents(model.calls[0]["messages"]))


class ClosedTests(SeamCase):
    def test_a_last_reply_that_is_no_good_does_not_hide_that_the_world_was_closed(self):
        for replies, step in ((({**PLAIN[0], "beat": 1},) * 2, "turn_plan"), ((PLAIN[0], {"x": 1}, {"x": 1}), "turn")):
            for line in ("我走上石階。", "我四處看看。"):
                with self.subTest(step, line=line):
                    w = self.make_world(memory=False, save=False)
                    model = script(*replies)
                    real = model.chat_json

                    def last(messages, schema, name, temperature=None):
                        reply = real(messages, schema, name, temperature)
                        if len(model.calls) == len(replies):
                            w.needs_reopen = "a test"
                        return reply
                    model.chat_json = last
                    self.assertEqual(w.act("alice", line, model).cause, "closed")


if __name__ == "__main__":
    unittest.main()
