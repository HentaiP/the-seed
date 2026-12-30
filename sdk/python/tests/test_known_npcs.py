#!/usr/bin/env python3
"""The NPCs a player knows of (RFC-0004 §2.16, and RFC-0006 on NPCs marked `publicly_known`): whom a
committed turn makes a player meet and where that is kept, who may appear to a player now, and what the strict audit
asks of an NPC card that says everyone knows of its NPC.

    python sdk/python/tests/test_known_npcs.py
"""

from __future__ import annotations

import json
import shutil
import sys
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import test_shared_world  # noqa: E402
from test_shared_world import (BELL, FIXTURE, KEEPSAKE, LIT, PLAIN, RELIC, SharedCase, add_npc, contents,  # noqa: E402
                               plan, scene, script)

from theseed.core import ValidationLimits  # noqa: E402
from theseed.fs import PackRoot, SaveRoot  # noqa: E402
from theseed.pack import load_zone_at, run_audit, run_audit_report, validate_zone  # noqa: E402
from theseed.pack.analysis import rules_that_do_not_wait, titles_too_soon  # noqa: E402
from theseed.session import Session, shared  # noqa: E402
from theseed.session.save import SaveError, SaveGame, pack_lock  # noqa: E402
from theseed.session.shared import PLAYER_KEYS, SharedWorld  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402

KEEPER, KEEPER_ID = "老船家", "npc-harbor-keeper"
TALK = [plan("和船家說話", [KEEPER]), scene("他抬起頭看你。", [KEEPER], [("船家", "潮水會記得。")])]
SHOWN = [plan("走近船家", [KEEPER]), scene("老船家就在那裡，沒有開口。", [KEEPER])]


def card(zone_dir: Path, npc_id: str, name: str, *, requires=None, public=None, aliases=()) -> Path:
    """An NPC card: `requires` None leaves `appears_when` out, `public` None leaves `publicly_known` out."""
    path = add_npc(zone_dir, npc_id, name, requires or [])
    text = path.read_text("utf-8")
    if requires is None:
        text = text.replace("appears_when:\n  requires_flags: []\n", "")
    if public is not None:
        text = text.replace("is_ai_npc: true\n", f"is_ai_npc: true\npublicly_known: {public}\n")
    text = text.replace("aliases: []", "aliases: " + json.dumps(list(aliases), ensure_ascii=False))
    path.write_text(text, "utf-8")
    return path


class KnownCase(SharedCase):
    def reload(self) -> None:
        self.zones, self.lock = zones_of_pack(self.pack)

    def zone_dir(self, zone: str) -> Path:
        return self.pack / "zones" / zone

    def act(self, w, replies, action="我做一件事。"):
        result = w.act("alice", action, script(*replies))
        self.assertTrue(result.committed, result.notes)
        return result


class MetTests(KnownCase):
    def test_who_speaks_to_a_player_is_met_by_that_player_in_that_zone(self):
        w = self.make_world(memory=False)
        self.act(w, SHOWN)
        self.assertEqual(w.players["alice"].met_npcs, {})
        self.act(w, TALK)
        self.assertEqual(w.players["alice"].met_npcs, {"zone-a": {KEEPER_ID: KEEPER}})
        self.assertEqual(w.players["bob"].met_npcs, {})
        saved = self.ledger("players/alice.json")
        self.assertEqual((saved["met_npcs"], saved["previous"]["met_npcs"]), ({"zone-a": {KEEPER_ID: KEEPER}}, {}))
        self.assertEqual(list(saved), list(PLAYER_KEYS))
        w.enter("alice", "zone-b")
        self.act(w, [PLAIN[0], scene("攤販在喊價。")])
        w.trim_history("alice", keep=0)
        self.assertEqual(w.players["alice"].met_npcs, {"zone-a": {KEEPER_ID: KEEPER}})

    def test_a_narration_written_again_counts_alone(self):
        """One that repeats the turn before, or is no answer of the form asked for, is written again: who it had speak is
        not met, and no passage is of it."""
        card(self.zone_dir("zone-a"), "npc-gate", "守門人")
        self.reload()
        planned = plan("打聽", [KEEPER, "守門人"])
        before = "他壓低聲音，把帳本往燈下推了推，指著昨夜漲潮那一行，又搖搖頭，好一會兒沒有作聲。"
        repeated = scene(before, ["守門人"], [("守門人", "是你。")])
        taken = scene("他抬起頭看你。", [KEEPER], [("船家", "沒有人來過。")])
        for why, refused in (("repeat", repeated), ("format", {**repeated, "narration": 1})):
            with self.subTest(why):
                shutil.rmtree(self.save_dir, True)
                w = self.make_world(memory=False)
                self.act(w, [planned, scene(before, [KEEPER])])
                self.assertEqual(w.players["alice"].met_npcs, {})
                writings = []
                result = w.act("alice", "我打聽。", script(planned, refused, taken),
                               commit_check=lambda mark, written: writings.append(written))
                self.assertTrue(result.committed, result.notes)
                self.assertEqual(([r.split("_")[0] for r in result.retries], result.speakers), ([why], (KEEPER_ID,)))
                self.assertEqual([p.name for p in result.passages], [None, KEEPER])
                self.assertEqual((writings[0].text, writings[0].passages), (result.text, result.passages))
                self.assertEqual(w.players["alice"].met_npcs, {"zone-a": {KEEPER_ID: KEEPER}})
                self.assertNotIn("是你。", json.dumps(w.players["alice"].to_json(), ensure_ascii=False))
                self.act(w, [planned, scene(before, [KEEPER])])
                result = w.act("alice", "我打聽。", script(planned, refused, refused))
                self.assertFalse(result.committed)
                self.assertEqual((result.passages, result.speakers), ((), ()))
                self.assertEqual(w.players["alice"].met_npcs, {"zone-a": {KEEPER_ID: KEEPER}})
                w.close()

    def test_a_turn_that_does_not_commit_and_one_rolled_back(self):
        w = self.make_world(memory=False)
        result = w.act("alice", "我說話。", script(*TALK), commit_check=lambda mark: "no")
        self.assertFalse(result.committed)
        self.assertEqual(w.players["alice"].met_npcs, {})
        before = (self.save_dir / "world.json").read_bytes()
        self.act(w, TALK)
        w.close()
        (self.save_dir / "world.json").write_bytes(before)
        again = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(again.close)
        self.assertEqual(again.players["alice"].met_npcs, {})

    def test_a_file_of_before_and_one_that_is_not_right(self):
        w = self.make_world(memory=False)
        self.act(w, TALK)
        w.close()
        path = self.save_dir / "players" / "alice.json"
        data = json.loads(path.read_text("utf-8"))
        old = {k: v for k, v in data.items() if k != "met_npcs"}
        old["previous"] = {k: v for k, v in data["previous"].items() if k != "met_npcs"}
        raw = json.dumps(old, ensure_ascii=False)
        path.write_text(raw, "utf-8")
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.assertEqual((w.players["alice"].met_npcs, w.unmigrated), ({}, set()))
        self.assertEqual(path.read_text("utf-8"), raw)           # nothing to bring up to date: it is written with the next
        w.enter("alice", "zone-b")
        self.assertEqual(self.ledger("players/alice.json")["met_npcs"], {})
        w.close()
        good = path.read_text("utf-8")
        for bad in ([], {"zone-a": []}, {"zone-a": {"npc-x": 1}}, {"zone-a": {"npc-x": ""}}, {"zone-a": {"not an id": "x"}},
                    {"zone\0a": {}}, None):
            for where in ("state", "previous"):
                with self.subTest(bad, where=where):
                    data = json.loads(good)
                    (data if where == "state" else data["previous"])["met_npcs"] = bad
                    path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
                    with self.assertRaisesRegex(SaveError, "met_npcs"):
                        SharedWorld.open(self.zones, self.save_dir, memory=False)

    def test_what_fits_the_pack_no_more_goes_from_the_state_alone_at_the_next_turn_or_move(self):
        w = self.make_world(memory=False)
        self.act(w, TALK)
        self.act(w, PLAIN)                                        # the rollback copy holds the keeper too
        w.close()
        keeper = self.zone_dir("zone-a") / "npcs" / "npc-harbor-keeper.md"
        keeper.write_text(keeper.read_text("utf-8").replace(f'name: "{KEEPER}"', 'name: "蒙面客"'), "utf-8")
        self.reload()
        path = self.save_dir / "players" / "alice.json"
        before = path.read_bytes()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual(path.read_bytes(), before)
        w.trim_history("alice", keep=2)                           # a retention period, then a deletion: whom she met is kept
        w.trim_history("alice", keep=0)
        w.forget_player_memory("alice")
        saved = self.ledger("players/alice.json")
        self.assertNotEqual(path.read_bytes(), before)
        self.assertEqual((saved["zones"], saved["met_npcs"]), ({}, {"zone-a": {KEEPER_ID: KEEPER}}))
        self.assertFalse(any(w.has_met(w.players["alice"], npc) for npc in self.zones["zone-a"].npcs))    # nor told meanwhile
        w.enter("alice", "zone-b")
        saved = self.ledger("players/alice.json")
        self.assertEqual((saved["met_npcs"], saved["previous"]["met_npcs"]), ({}, {"zone-a": {KEEPER_ID: KEEPER}}))
        w.enter("alice", "zone-a")
        self.act(w, [plan("說話", ["蒙面客"]), scene("那人轉過身。", ["蒙面客"], [("蒙面客", "又見面了。")])])
        self.assertEqual(w.players["alice"].met_npcs, {"zone-a": {KEEPER_ID: "蒙面客"}})

    def test_a_name_that_comes_back_after_a_deletion_is_one_they_know(self):
        w = self.make_world(memory=False)
        self.act(w, TALK)
        w.close()
        keeper = self.zone_dir("zone-a") / "npcs" / "npc-harbor-keeper.md"
        real = keeper.read_text("utf-8")
        for text in (real.replace(f'name: "{KEEPER}"', 'name: "蒙面客"'), real):
            keeper.write_text(text, "utf-8")
            self.reload()
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
            w.trim_history("alice", keep=0)
            w.close()
        self.assertTrue(any(w.has_met(w.players["alice"], npc) for npc in self.zones["zone-a"].npcs))

    def test_an_imported_save_has_met_no_one(self):
        """The keeper spoke in the single-player save, and its memory says so; the player meets them when they speak again."""
        legacy = test_shared_world.ImportSaveTests.build_legacy_save(self)
        w = SharedWorld.import_save(self.zones, legacy, self.base / "shared", player_id="alice", name="阿石")
        self.addCleanup(w.close)
        self.assertEqual(w.players["alice"].met_npcs, {})
        self.act(w, TALK)
        self.assertEqual(w.players["alice"].met_npcs, {"zone-a": {KEEPER_ID: KEEPER}})


class AppearingTests(KnownCase):
    def names(self, w, player="alice") -> list[str]:
        return [npc.name for npc in w.appearing(w.players[player])]

    def test_who_may_appear_to_a_player_now(self):
        here = self.zone_dir("zone-a")
        card(here, "npc-one", "甲", requires=["lantern_lit"])
        card(here, "npc-two", "乙", requires=["harbor_bell_rung"])
        card(self.zone_dir("zone-b"), "npc-three", "丙", requires=["zone-a/keepsake_received"])
        card(self.zone_dir("zone-b"), "npc-four", "丁", requires=["zone-a/relic_found"])
        self.reload()
        w = self.make_world(memory=False)
        self.assertEqual((self.names(w), self.names(w, "bob")), ([KEEPER], []))
        self.act(w, LIT)
        self.act(w, BELL)
        self.act(w, KEEPSAKE)
        self.act(w, RELIC)
        self.assertEqual(sorted(self.names(w)), sorted([KEEPER, "甲", "乙"]))
        self.assertEqual(self.names(w, "bob"), ["丁"])            # a world flag is everyone's, a personal one is not
        w.enter("alice", "zone-b")
        self.assertEqual(sorted(self.names(w)), ["丁", "丙"])

    def test_the_zone_is_read_once_and_never_with_the_world_held(self):
        """A client asks this again and again, and every commit of everyone needs the world lock."""
        card(self.zone_dir("zone-a"), "npc-one", "甲", requires=["lantern_lit"])
        self.reload()
        made, real, held = [], shared.World, []

        def counted(zone, *args, **kw):
            made.append(zone.env["zone_id"])
            held.append(worlds[-1]._state_lock._is_owned())
            return real(zone, *args, **kw)
        worlds = [self.make_world(memory=False)]
        shared.World = counted                                   # (a turn asks it too: whom it may name)
        self.addCleanup(setattr, shared, "World", real)
        self.act(worlds[0], LIT)
        for _ in range(3):                                       # and one player's flags are never another's
            self.assertEqual((sorted(self.names(worlds[0])), self.names(worlds[0], "bob")), (sorted([KEEPER, "甲"]), []))
        self.assertEqual((sorted(made), any(held)), (["zone-a", "zone-b"], False))
        # opened again with another pack: read anew
        worlds[0].close()
        card(self.zone_dir("zone-a"), "npc-one", "甲", requires=["harbor_bell_rung"])
        self.reload()
        worlds.append(SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True))
        self.addCleanup(worlds[1].close)
        made.clear()
        self.assertEqual((self.names(worlds[1]), self.names(worlds[1])), ([KEEPER], [KEEPER]))
        self.assertEqual((made, any(held)), (["zone-a"], False))


class PublicFieldTests(KnownCase):
    def test_the_field_is_a_boolean_and_off_by_default(self):
        a = self.zone_dir("zone-a")
        for written, read in (("true", True), ("false", False), (None, False)):
            card(a, "npc-gate", "守門人", public=written)
            self.reload()
            [npc] = [n for n in self.zones["zone-a"].npcs if n.id == "npc-gate"]
            self.assertIs(npc.publicly_known, read)
        for bad in ('"yes"', "1", "[]", "null"):
            card(a, "npc-gate", "守門人", public=bad)
            errors = validate_zone(self.pack, "zones/zone-a").errors
            self.assertTrue(any("npc-gate.md" in e and "publicly_known" in e for e in errors), errors)
            with self.assertRaisesRegex(PackZonesError, "npc-gate.md.*publicly_known"):
                zones_of_pack(self.pack)

    def test_it_changes_nothing_a_model_is_given_nor_what_a_turn_does(self):
        def played(public):
            shutil.rmtree(self.pack)
            shutil.copytree(FIXTURE, self.pack)
            card(self.zone_dir("zone-a"), "npc-gate", "守門人", public=public)
            self.reload()
            shutil.rmtree(self.base / "saves", True)
            w = self.make_world()
            model = script(*TALK, *BELL, *PLAIN)
            for action in ("我說話。", "我敲鐘。", "我看看。"):
                self.assertTrue(w.act("alice", action, model).committed)
            state = w.players["alice"].to_json()
            for layer in (state, state["previous"]):
                layer["commit"] = None
                for message in (m for talk in layer["zones"].values() for m in (*talk["history"], *talk["planner_history"])):
                    message.pop("commit", None)
            return [c["messages"] for c in model.calls], [c["schema"] for c in model.calls], state
        self.assertEqual(played("true"), played(None))

    def test_an_offered_action_that_names_them_is_judged_as_before(self):
        """RFC-0006 §2.4: a name the player was shown nowhere is left out, marked or not."""
        intro = "港口的舊燈塔旁有一座"
        for public in ("true", None):
            for where, action, choice, kept in (("nowhere", "我看看。", "去找守門人", False),
                                                ("typed", "我去找守門人。", "去找守門人", True),
                                                ("intro", "我看看。", "去找守門人", True),
                                                ("alias", "我看看。", "去找老鐵門", True)):
                with self.subTest(where, public=public):
                    shutil.rmtree(self.pack)
                    shutil.copytree(FIXTURE, self.pack)
                    card(self.zone_dir("zone-a"), "npc-gate", "守門人", public=public, aliases=["老鐵門"])
                    if where == "intro":
                        readme = self.zone_dir("zone-a") / "README.md"
                        readme.write_text(readme.read_text("utf-8").replace(intro, "守門人說，" + intro), "utf-8")
                    self.reload()
                    w = self.make_world(memory=False, save=False)
                    result = w.act("alice", action, script(PLAIN[0], dict(PLAIN[1], choices=[choice, "往前走", "回頭"])))
                    self.assertEqual(choice in result.choices, kept, result.notes)
                    w.close()


class PublicAuditTests(KnownCase):
    """What every zone's cards are asked for together: the strict audit fails, and so does a shared world."""

    def setUp(self):
        super().setUp()
        self.a, self.b = self.zone_dir("zone-a"), self.zone_dir("zone-b")

    def assert_refused(self, *said) -> None:
        text, code = run_audit(self.pack, strict=True)
        self.assertEqual(code, 1, text)
        self.assertEqual(run_audit(self.pack)[1], 0)
        self.assertNotIn("would read that name", text)       # a marked card is asked more, and told once
        lines = [line for line in text.splitlines() if "publicly_known" in line]
        self.assertTrue(any(all(word in line for word in said) for line in lines), (said, text))
        with self.assertRaisesRegex(PackZonesError, "publicly_known"):
            zones_of_pack(self.pack)

    def assert_passes(self) -> None:
        text, code = run_audit(self.pack, strict=True)
        self.assertEqual(code, 0, text)
        zones_of_pack(self.pack)

    def scope(self, flag: str, scope: str) -> None:
        quest = self.a / "quests" / "quest-lighthouse.md"
        quest.write_text(quest.read_text("utf-8").replace(f"  {flag}:\n", f'  {flag}:\n    scope: "{scope}"\n', 1), "utf-8")

    def test_no_condition_or_world_flags_alone(self):
        for requires in (None, [], ["harbor_bell_rung"], ["harbor_bell_rung", "relic_found"]):
            with self.subTest(requires):
                card(self.a, "npc-gate", "守門人", requires=requires, public="true")
                self.assert_passes()
        card(self.b, "npc-far", "遠客", requires=["zone-a/relic_found", "tide_bell_tolled"], public="true")
        self.assert_passes()

    def test_a_condition_only_some_players_meet(self):
        self.scope("lantern_lit", "player")
        for zone, requires, flag in ((self.a, ["lantern_lit"], "lantern_lit"), (self.a, ["relic_shown"], "relic_shown"),
                                     (self.b, ["zone-a/keepsake_received"], "zone-a/keepsake_received"),
                                     (self.a, ["harbor_bell_rung", "relic_shown"], "relic_shown")):
            with self.subTest(requires):
                path = card(zone, "npc-gate", "守門人", requires=requires, public="true")
                self.assert_refused("npc-gate.md", flag)
                path.unlink()
        card(self.a, "npc-gate", "守門人", requires=["lantern_lit"], public="false")
        self.assert_passes()

    def test_a_name_that_gives_away_someone_who_is_not_there_yet(self):
        conditions = {"a personal flag of another zone": (self.b, ["zone-a/keepsake_received"]),
                      "a world flag of another zone": (self.b, ["tide_bell_tolled"]),
                      "a world flag of this zone": (self.a, ["harbor_bell_rung"])}
        named = {"name": ("找白狼的旅人", "npc-white", "白狼", ()), "alias": ("找白狼的旅人", "npc-white", "某人", ("白狼",)),
                 "id": ("找wolf的旅人", "wolf", "某人", ())}
        for where, (zone, requires) in conditions.items():
            for how, (says, npc_id, name, aliases) in named.items():
                with self.subTest(where, how=how):
                    seeker = card(self.a, "npc-seeker", says, public="true")
                    other = card(zone, npc_id, name, requires=requires, aliases=aliases)
                    self.assert_refused("npc-seeker.md", other.name)
                    other.unlink()
                    seeker.unlink()
        # written another way, and with the very same condition
        card(self.a, "npc-seeker", "找ＷＯＬＦ的旅人", requires=["harbor_bell_rung"], public="true")
        card(self.a, "npc-white", "Wolf", requires=["harbor_bell_rung"])
        self.assert_refused("npc-seeker.md", "npc-white.md")

    def titled(self, zone, title: str) -> None:
        (zone / "quests" / "quest-wolf.md").write_text(f"""---
quest_id: "q-wolf-{zone.name}"
title: "{title}"
type: "side_story"
zone_id: "{zone.name}"
recommended_level: 2
repeatable: false
prerequisites: []
---

# 任務

1. **見到它** → `world_flag.wolf_met_{zone.name[-1]} = true`
""", "utf-8")

    def shares_nothing(self) -> None:
        manifest = self.pack / "world-pack.yaml"
        text = manifest.read_text("utf-8")
        manifest.write_text(text[:text.index("shared_flags:")], "utf-8")
        for quest in self.pack.rglob("quests/*.md"):
            quest.write_text(quest.read_text("utf-8").replace('"zone-a/relic_found"', '').replace('"zone-a/keepsake_received"', ''), "utf-8")

    def warned(self, **how) -> str:
        """What the audit finds wrong, or warns of: not what it tells the author beside that."""
        return run_audit_report(self.pack, strict=True, **how).text.split("## for the author")[0]

    def test_a_title_that_names_somebody_of_another_zone_is_a_warning_where_one_zone_is_played_alone(self):
        card(self.b, "npc-wolf", "灰毛", requires=["tide_bell_tolled"], aliases=["白狼"])
        self.titled(self.a, "霧裡的白狼")
        self.assertNotIn("quest-wolf.md", self.warned())               # loaded whole: it is held back
        self.shares_nothing()
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual((report.code, report.failed, report.warnings), (0, 0, 1), report.text)
        block = report.text.split("## ⚠ names of NPCs\n")[1]
        for words in ("- warning: ", "zone-a/quests/quest-wolf.md", "'霧裡的白狼'", "'白狼' of NPC 'npc-wolf'", "zone-b/npcs/npc-wolf.md"):
            self.assertIn(words, block)
        self.assertNotIn("quest-wolf.md", self.warned(serving=True))
        told: list[str] = []
        zones_of_pack(self.pack, told)                                                         # nor in the log of a server
        self.assertEqual(told, [])
        card(self.b, "npc-other", "另一位", requires=["tide_bell_tolled"])
        few = run_audit_report(self.pack, limits=ValidationLimits(max_graph_steps=1)).text
        self.assertIn("were not all looked for: that needs more than 1 steps", few)

    def test_a_rule_that_does_not_wait_for_what_its_quest_waits_for_is_a_warning(self):
        quest = self.a / "quests" / "quest-wolf.md"
        self.titled(self.a, "霧裡的燈")
        text = quest.read_text("utf-8").replace("prerequisites: []", 'prerequisites: ["lantern_lit", "relic_shown", "帶一盞燈"]')
        for rules, warned in (("  wolf_met_a: {}\n", ("lantern_lit, relic_shown", "without a trigger")),
                              ('  wolf_met_a:\n    trigger: "見到牠"\n', ("lantern_lit, relic_shown", "may be set before")),
                              ('  wolf_met_a:\n    requires_flags: ["relic_shown"]\n    trigger: "見到牠"\n', ("for lantern_lit (", "may be set before")),
                              ('  wolf_met_a:\n    requires_flags: ["relic_shown", "lantern_lit"]\n', ())):
            with self.subTest(rules):
                quest.write_text(text.replace("---\n\n#", "flag_rules:\n" + rules + "---\n\n#"), "utf-8")
                for serving in (False, True):
                    report = run_audit_report(self.pack, strict=True, serving=serving)
                    self.assertEqual((report.code, report.failed, report.warnings), (0, 0, bool(warned)), report.text)
                    for words in ("quests/quest-wolf.md: flag_rules.wolf_met_a: ", *warned) if warned else ():
                        self.assertIn(words, report.text)

    def test_nobody_is_called_as_the_engine_calls_whoever_plays(self):
        """What an NPC with that id said would be remembered as the player's words."""
        for npc_id, refused in (("player", True), ("Player", True), ("player-one", False), ("npc-player", False)):
            with self.subTest(npc_id):
                path = card(self.a, npc_id, "路人甲")
                errors = validate_zone(self.pack, "zones/zone-a").zone.errors
                self.assertEqual([("npc_id 'player' is what the engine calls whoever plays" in e) for e in errors], [True] * refused, errors)
                path.unlink()

    def test_a_warning_of_a_quest_is_no_search_given_up(self):
        self.titled(self.a, "霧裡的燈")
        quest = self.a / "quests" / "quest-wolf.md"
        quest.write_text(quest.read_text("utf-8").replace("prerequisites: []", 'prerequisites: ["lantern_lit"]'), "utf-8")
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual((report.code, report.warnings), (0, 1), report.text)            # declared in the text alone: warned of too
        self.assertIn("flag_rules.wolf_met_a: the quest waits for lantern_lit", report.text)
        self.assertNotIn("passed its work budget", report.text)

    def test_the_warnings_that_are_written_are_as_many_as_are_shown(self):
        self.shares_nothing()
        card(self.b, "npc-wolf", "白狼", requires=["tide_bell_tolled"])
        for n in range(30):
            self.titled(self.a, "霧裡的白狼")
            (self.a / "quests" / "quest-wolf.md").rename(self.a / "quests" / f"quest-{n:02}.md")
            path = self.a / "quests" / f"quest-{n:02}.md"
            path.write_text(path.read_text("utf-8").replace("wolf_met_a", f"wolf_{n:02}").replace("q-wolf-", f"q-{n}-")
                            .replace("prerequisites: []", 'prerequisites: ["lantern_lit"]'), "utf-8")
        zones = [validate_zone(self.pack, f"zones/{z}").zone for z in ("zone-a", "zone-b")]
        limits = ValidationLimits(max_diagnostics=5)
        for found, more in ((titles_too_soon(zones, limits), "25 more titles"), (rules_that_do_not_wait(zones[0], limits), "25 more flags")):
            self.assertEqual(len(found), 6)
            self.assertIn(more, found[-1])
        self.assertIn("needs more than 20 steps", rules_that_do_not_wait(zones[0], ValidationLimits(max_graph_steps=20))[-1])

    def test_a_title_that_gives_nothing_away_is_none(self):
        self.shares_nothing()
        self.titled(self.a, "霧裡的白狼")
        for label, make in (("nobody waits", lambda: card(self.b, "npc-wolf", "白狼")),
                            ("it is only a part of a word", lambda: (self.titled(self.a, "Ruins"), card(self.b, "npc-wolf", "Rui", requires=["tide_bell_tolled"]))),
                            ("they wait in the quest's own zone, which holds it back", lambda: card(self.a, "npc-wolf", "白狼", requires=["harbor_bell_rung"])),
                            ("they are met there already", lambda: (card(self.b, "npc-wolf", "白狼", requires=["tide_bell_tolled"]), card(self.a, "npc-wolf", "白狼")))):
            with self.subTest(label):
                make()
                self.assertNotIn("quest-wolf.md", self.warned())
                for path in (self.a, self.b):
                    (path / "npcs" / "npc-wolf.md").unlink(missing_ok=True)

    def test_a_name_that_holds_someone_who_is_not_marked(self):
        """There from the start, and still no one a player who met nobody should be told of: an error in the zone whose
        list says it, a warning when the other is of another zone. A name that everyone knows gives nothing away."""
        named = {"name": ("老樂師的徒弟", "npc-musician", "老樂師", ()), "alias": ("老樂師的徒弟", "npc-musician", "某人", ("樂師",)),
                 "id": ("Wolf 的徒弟", "wolf", "某人", ()), "folded": ("ＡＮＮ的徒弟", "npc-other", "Ann", ())}
        for how, (says, npc_id, name, aliases) in named.items():
            with self.subTest(how):
                public = card(self.a, "npc-pupil", says, public="true")
                here = card(self.a, npc_id, name, aliases=aliases)
                self.assert_refused("npc-pupil.md", f"zone-a/npcs/{npc_id}.md", "not marked publicly_known")
                card(self.a, npc_id, name, aliases=aliases, public="false")
                self.assert_refused("npc-pupil.md", f"zone-a/npcs/{npc_id}.md")
                card(self.a, npc_id, name, aliases=aliases, public="true")
                self.assert_passes()
                self.assertNotIn("## ⚠", run_audit(self.pack, strict=True)[0])
                here.unlink()
                there = card(self.b, npc_id, name, aliases=aliases)
                self.assert_passes()
                report = run_audit_report(self.pack, strict=True)
                self.assertEqual((report.code, report.failed, report.warnings), (0, 0, 1))
                block = report.text.split("## ⚠ names of NPCs\n")[1]
                self.assertIn("- warning: ", block)
                self.assertIn(f"zone-b/npcs/{npc_id}.md", block)
                self.assertNotIn("work budget", report.text)       # (what the other warnings mean is not said of this one)
                told: list[str] = []
                zones_of_pack(self.pack, told)
                self.assertEqual([("npc-pupil.md" in w, f"{npc_id}.md" in w) for w in told], [(True, True)])
                card(self.a, npc_id, name, aliases=aliases)        # in both: the one of this zone is what is said
                self.assert_refused("npc-pupil.md", f"zone-a/npcs/{npc_id}.md")
                for path in (public, here, there):
                    path.unlink()
        for zone, other in ((self.a, "zone-b"), (self.b, "zone-a")):    # whichever zone comes first in the pack
            public = card(zone, "npc-pupil", "老樂師的徒弟", public="true")
            cards = [card(z, "npc-musician", "老樂師") for z in (self.a, self.b)]
            text, code = run_audit(self.pack, strict=True)
            self.assertEqual((code, "## ⚠" in text, f"{other}/npcs/npc-musician.md" in text), (1, False, False), text)
            for path in (public, *cards):
                path.unlink()
        card(self.a, "npc-pupil", "老樂師的徒弟")                     # nobody is marked: no name is told before it is met
        card(self.a, "npc-musician", "老樂師")
        self.assert_passes()

    def test_one_who_is_not_there_yet_is_said_before_one_who_is_not_marked(self):
        card(self.a, "npc-pupil", "老樂師與白狼的徒弟", public="true")
        card(self.a, "npc-musician", "老樂師")
        card(self.b, "npc-white", "白狼", requires=["tide_bell_tolled"])
        self.assert_refused("npc-pupil.md", "npc-white.md", "has a condition")
        self.assertEqual(run_audit(self.pack)[0].count("publicly_known:"), 1)

    def test_a_part_of_a_word_counts(self):
        card(self.a, "npc-ann", "Annual7", public="true")
        for alias in ("Ann", "7"):
            with self.subTest(alias):
                card(self.b, "npc-other", "某人", requires=["tide_bell_tolled"], aliases=[alias])
                self.assert_refused("npc-ann.md", "npc-other.md")

    def test_a_card_of_the_same_npc_that_has_a_condition(self):
        card(self.a, "npc-gate", "守門人", public="true", aliases=["門房"])
        card(self.b, "npc-gate", "陌生人", requires=["tide_bell_tolled"], aliases=["過客"])
        self.assert_refused("zone-a/npcs/npc-gate.md", "zone-b/npcs/npc-gate.md")
        card(self.b, "npc-gate", "陌生人", aliases=["過客"])
        self.assert_passes()
        self.reload()
        self.assertEqual([n.publicly_known for z in ("zone-a", "zone-b") for n in self.zones[z].npcs if n.id == "npc-gate"],
                         [True, False])


class EarlyNameTests(KnownCase):
    """A card that everyone may meet, not marked at all: its name is told by the first line its NPC says."""

    def setUp(self):
        super().setUp()
        self.a, self.b = self.zone_dir("zone-a"), self.zone_dir("zone-b")
        self.scope = PublicAuditTests.scope.__get__(self)

    def found(self) -> list[str]:
        """What the strict audit fails for; the same a world that is opened is only warned of, and a server that runs the
        pack is told in its health."""
        report = run_audit_report(self.pack, strict=True)
        lines = [line[2:] for line in report.text.splitlines() if "would read that name" in line]
        self.assertEqual((report.code, report.errors), (1, len(lines)) if lines else (0, 0), report.text)
        serving = run_audit_report(self.pack, strict=True, serving=True)
        self.assertEqual((serving.code, serving.warnings), (0, len(lines)), serving.text)
        told: list[str] = []
        zones_of_pack(self.pack, told)
        self.assertEqual(told, lines)
        return lines

    def test_a_name_told_before_the_other_may_appear(self):
        self.scope("lantern_lit", "player")
        for how, (says, names) in {"name": ("白狼的徒弟", ("白狼", ())), "alias": ("白狼的徒弟", ("某人", ("白狼",))),
                                   "folded": ("ＷＯＬＦ的徒弟", ("Wolf", ())), "id": ("NPC-Wolf的徒弟", ("某人", ()))}.items():
            for zone, requires in ((self.a, ["lantern_lit"]), (self.a, ["harbor_bell_rung"]),
                                   (self.b, ["zone-a/keepsake_received"])):
                with self.subTest(how, requires=requires):
                    pupil = card(self.a, "npc-pupil", says)
                    wolf = card(zone, "npc-wolf", names[0], requires=requires, aliases=names[1])
                    [line] = self.found()
                    self.assertIn("zones/zone-a/npcs/npc-pupil.md", line)
                    self.assertIn(f"zones/{zone.name}/npcs/npc-wolf.md", line)
                    card(self.a, "npc-pupil", says, public="false")
                    self.assertEqual(len(self.found()), 1)
                    pupil.unlink()
                    wolf.unlink()

    def test_one_who_is_never_sooner_gives_nothing_away(self):
        """The same flags, more of them, or ones that need them; not a flag of the world that somebody else may have set by
        meeting what this player has not."""
        quest = self.a / "quests" / "quest-lighthouse.md"
        text = quest.read_text("utf-8")
        for needs, wants, told in ((["lantern_lit"], ["lantern_lit"], 0), (["lantern_lit"], ["lantern_lit", "relic_found"], 0),
                                   (["relic_found"], ["relic_shown"], 0), (["relic_found"], ["zone-a/keepsake_received"], 1),
                                   (["lantern_lit", "relic_found"], ["lantern_lit"], 1)):
            with self.subTest(needs, wants=wants):
                card(self.a, "npc-wolf", "白狼", requires=needs)
                card(self.b if "/" in wants[0] else self.a, "npc-pupil", "白狼的徒弟", requires=wants)
                self.assertEqual(len(self.found()), told)
                (self.b / "npcs" / "npc-pupil.md").unlink(missing_ok=True)
                (self.a / "npcs" / "npc-pupil.md").unlink(missing_ok=True)
        # the bell of the world now needs the lantern of whoever rings it: another player hears it without one of theirs
        changed = text.replace('  harbor_bell_rung:\n    scope: "world"\n    requires_flags: []',
                               '  harbor_bell_rung:\n    scope: "world"\n    requires_flags: ["lantern_lit"]')
        self.assertNotEqual(changed, text)
        quest.write_text(changed, "utf-8")
        card(self.a, "npc-wolf", "白狼", requires=["lantern_lit"])
        card(self.a, "npc-pupil", "白狼的徒弟", requires=["harbor_bell_rung"])
        self.assertEqual(len(self.found()), 1)

    def test_a_name_that_holds_someone_who_is_there_and_the_same_person_elsewhere(self):
        card(self.a, "npc-pupil", "老樂師的徒弟")
        card(self.a, "npc-musician", "老樂師")
        card(self.a, "npc-wolf", "白狼")
        card(self.b, "npc-wolf", "白狼", requires=["tide_bell_tolled"])
        self.assertEqual(self.found(), [])


class SinglePlayerTests(KnownCase):
    """A single-player save in zone-a while a card of zone-b is wrong: a pack that shares flags is checked whole."""

    def test_a_wrong_card_elsewhere(self):
        for shares in (True, False):
            with self.subTest(shares=shares):
                self.setUp()
                if not shares:
                    manifest = self.pack / "world-pack.yaml"
                    manifest.write_text(manifest.read_text("utf-8").split("# Flags that travel")[0], "utf-8")
                    shutil.rmtree(self.zone_dir("zone-b") / "quests")
                directory = self.base / "single"
                lock = pack_lock(self.reads())
                root = SaveRoot.open(directory, create=True)
                session = Session(World(validate_zone(self.pack, "zones/zone-a").zone), script(*PLAIN))
                game = SaveGame(root)
                game.start(session)
                self.assertTrue(session.act("我看看。").committed)
                game.write(session, lock)
                root.close()
                files = {p: p.read_bytes() for p in directory.rglob("*") if p.is_file()}
                card(self.zone_dir("zone-b"), "npc-gate", "守門人", requires=["tide_bell_tolled"] if shares else None)
                card(self.zone_dir("zone-b"), "npc-seeker", "找守門人的旅人", public="true")
                if not shares:                        # (without shared flags zone-b holds no flag here: the same id twice)
                    card(self.zone_dir("zone-b"), "npc-gate", "守門人", public='"yes"')
                again = Session(World(validate_zone(self.pack, "zones/zone-a").zone), script(*PLAIN))
                root = SaveRoot.open(directory)
                self.addCleanup(root.close)
                if shares:
                    with self.assertRaisesRegex(SaveError, "npc-seeker.md.*npc-gate.md"):
                        SaveGame(root).resume(again, lock)
                    self.assertEqual({p: p.read_bytes() for p in files}, files)
                else:
                    SaveGame(root).resume(again, lock)
                    self.assertEqual(again.turn, 1)

    def reads(self) -> dict:
        with PackRoot.open(self.pack) as pack:
            pack.record_reads()
            load_zone_at(self.pack / "zones" / "zone-a", pack)
            return dict(pack.reads)


if __name__ == "__main__":
    unittest.main()
