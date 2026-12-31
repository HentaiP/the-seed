#!/usr/bin/env python3
"""RFC-0002: the save format v2 (multi-zone saves and shared flags), the optional `shared_flags` of world-pack.yaml,
`<zone_id>/<flag>` references and the `seed audit --strict` checks that go with them, and `seed play --save DIR`
continuing from the save's current_zone.

The example pack is `sdk/python/tests/fixtures/two_zones`: zone-a owns the shared flag `relic_found`; zone-b's quest
needs it as `zone-a/relic_found`.

    python sdk/python/tests/test_save_v2.py
"""

from __future__ import annotations

import contextlib
import hashlib
import http.server
import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.fs import PackRoot, SaveRoot  # noqa: E402
from theseed.llm import FakeText  # noqa: E402
from theseed.memory import SqliteStore  # noqa: E402
from theseed.pack import load_zone, validate_zone  # noqa: E402
from theseed.pack.auditing import run_audit  # noqa: E402
from theseed.pack.loader import load_zone_at  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.save import (SAVE_SCHEMA, PackChanged, SaveError, SaveGame, lock_changes,  # noqa: E402
                                  manifest_of, pack_lock, top_pack_lock, zone_pack_lock)
from theseed.world import World, npc_gates, speakable, zones_of_pack  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402
from save_files import another, first_write, put_save, read_save, save_files  # noqa: E402

FIXTURE = HERE / "fixtures" / "two_zones"
SEED = "import sys; from theseed.cli import main; sys.exit(main(sys.argv[1:]))"


def plan(beat, on_stage, flags=()):
    return {"player_intent": beat, "beat": beat, "progress": "推進劇情", "on_stage": on_stage, "set_flags": list(flags)}


def refused(replies) -> list:
    """The replies of a turn whose planner proposes a flag the rules refuse, and proposes it again when it is asked for
    the plan once more: the turn goes on without it (`Session._plan`)."""
    return [replies[0], *replies]


def scene(narration, present, lines=()):
    return {"narration": narration, "present": present, "dialogue": [{"speaker": w, "line": l} for w, l in lines],
            "choices": ["往前走", "回頭"]}


FIND_RELIC = [plan("在舊燈塔工具間找到銅盤", [], ["relic_found"]),
              scene("落灰的木箱裡躺著一只銅盤，邊緣刻著潮時的記號。", [])]
DELIVER_MESSAGE = [plan("把銅盤對上潮時石", [], ["tide_message_delivered"]),
                   scene("銅盤上的刻痕和石上的記號一條一條對上了。", [])]
REFUSE_MESSAGE = [plan("沒有銅盤也報出潮時", [], ["tide_message_refused"]),
                  scene("石堤上的攤販搖了搖頭。", [])]
SHOW_RELIC = [plan("把銅盤拿給船家看", [], ["relic_shown"]),
              scene("船家把銅盤翻過來，手指停在邊緣的刻痕上。", [])]



def add_npc(zone_dir: Path, npc_id: str, name: str, requires: list[str]) -> Path:
    """Write an NPC card into `zone_dir/npcs` whose `appears_when` needs `requires` (RFC-0002 §2.3)."""
    card = zone_dir / "npcs" / f"{npc_id}.md"
    card.parent.mkdir(exist_ok=True)
    flags = ", ".join(f'"{f}"' for f in requires)
    card.write_text(f"""# NPC：{name}

```yaml
npc_id: "{npc_id}"
name: "{name}"
aliases: []
role: "潮時石旁的看守"
is_ai_npc: true
appears_when:
  requires_flags: [{flags}]
persona:
  speech_style: "說話很慢"
  knowledge_scope:
    knows:
      - "潮時石"
    does_not_know:
      - "別處的事"
  values:
    - "記號不會說謊"
  daily_routine:
    morning: "在潮時石旁看潮"
    afternoon: "在潮時石旁看潮"
    evening: "在潮時石旁看潮"
    night: "在潮時石旁看潮"
  boundaries:
    - "不替別人傳話"
```
""", encoding="utf-8")
    return card


class TwoZoneCase(unittest.TestCase):
    """A copy of the two-zone example pack per test, so a test may edit it."""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-v2-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.pack = self.base / "pack"
        shutil.copytree(FIXTURE, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        self.zone_a_dir = self.pack / "zones" / "zone-a"
        self.zone_b_dir = self.pack / "zones" / "zone-b"

    # -- helpers
    def load(self, zone: str):
        with PackRoot.open(self.pack) as root:
            root.record_reads()
            loaded = load_zone_at(self.pack / "zones" / zone, root)
            return loaded, pack_lock(root.reads)

    def session(self, zone: str, script: list, **kw) -> Session:
        return Session(World(zone, seed=1), FakeText([{"reply": r} for r in script]), minutes_per_turn=10, **kw)

    def edit(self, path: Path, *pairs: tuple[str, str]) -> None:
        text = path.read_text(encoding="utf-8")
        for old, new in pairs:
            self.assertIn(old, text)
            text = text.replace(old, new)
        path.write_text(text, encoding="utf-8")

    def share_nothing(self) -> None:
        """The pack as it would be without shared flags: no `shared_flags`, and no reference from zone-b."""
        self.edit(self.pack / "world-pack.yaml", ('shared_flags:\n  relic_found:\n    owner: "zone-a"\n', ""))
        self.edit(self.zone_b_dir / "quests" / "quest-tide.md", ('["zone-a/relic_found"]', "[]"))

    def open_save(self) -> SaveRoot:
        root = SaveRoot.open(self.base / "save", create=True)
        self.addCleanup(root.close)
        return root

    def play_relic(self, root: SaveRoot) -> tuple[Session, dict]:
        zone_a, lock_a = self.load("zone-a")
        s = self.session(zone_a, FIND_RELIC)
        self.assertEqual(s.act("翻找木箱。").status, "committed")
        first_write(SaveGame(root), s, lock_a)
        return s, lock_a

    def play_both(self, root: SaveRoot) -> dict:
        """A save holding zone-a with relic_found established, then zone-b with its dependent flag established."""
        self.play_relic(root)
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, DELIVER_MESSAGE)
        game = SaveGame(root)
        self.assertEqual(game.resume(s, lock_b), [])
        self.assertEqual(s.act("把銅盤對上潮時石。").status, "committed")
        game.write(s, lock_b)
        return read_save(self.base / "save")


# --------------------------------------------------------------------------- world-pack.yaml and seed audit --strict

class SharedFlagsDeclarationTests(TwoZoneCase):
    def audit(self):
        return run_audit(self.pack, strict=True)

    def test_the_example_pack_passes_strict_audit(self):
        text, code = self.audit()
        self.assertEqual(code, 0, text)
        self.assertIn("## ✓ zones/zone-a", text)
        self.assertIn("## ✓ zones/zone-b", text)
        self.assertNotIn("shared flags", text)

    def test_a_zone_b_reference_to_a_flag_not_listed_shared_fails_the_audit(self):
        """RFC §5 case 4: zone-b refers to a zone-a flag that is not in shared_flags."""
        manifest = self.pack / "world-pack.yaml"
        text = manifest.read_text(encoding="utf-8")
        self.assertIn("shared_flags:\n  relic_found:\n    owner: \"zone-a\"\n", text)
        manifest.write_text(text.replace("shared_flags:\n  relic_found:\n    owner: \"zone-a\"\n", "shared_flags: {}\n"),
                            encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✗ zones/zone-b", report)
        self.assertIn("zone-a/relic_found", report)
        self.assertIn("relic_found", report)
        self.assertIn("not a shared flag", report)

    def test_a_reference_to_a_zone_that_does_not_exist_fails_the_audit(self):
        """RFC §5 case 5: zone-x/relic_found names a zone the pack does not have."""
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        quest.write_text(quest.read_text(encoding="utf-8").replace("zone-a/relic_found", "zone-x/relic_found"),
                         encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✗ shared flags", report)
        self.assertIn("zone 'zone-x' is not a zone of this world pack", report)
        self.assertIn("zone-x/relic_found", report)

    def test_two_zones_stating_one_zone_id_fail_the_audit_even_when_nothing_names_it(self):
        """RFC-0002 §2.5: a zone id is unique in a world pack: any repeat is an error, named or not."""
        third = self.pack / "zones" / "zone-c"
        shutil.copytree(self.zone_b_dir, third)
        for path in (third / "environment.yaml", third / "README.md", third / "quests" / "quest-tide.md"):
            path.write_text(path.read_text(encoding="utf-8").replace('zone_id: "zone-b"', 'zone_id: "zone-c"'),
                            encoding="utf-8")
        quest = third / "quests" / "quest-tide.md"     # zone-c names no other zone and shares nothing
        quest.write_text(quest.read_text(encoding="utf-8").replace(
            '    requires_flags: ["zone-a/relic_found"]\n', "    requires_flags: []\n").replace(
            '    excludes_flags: ["zone-a/relic_found"]\n', "    excludes_flags: []\n"), encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 0, report)
        for path in (third / "environment.yaml", third / "README.md", third / "quests" / "quest-tide.md"):
            path.write_text(path.read_text(encoding="utf-8").replace('zone_id: "zone-c"', 'zone_id: "zone-b"'),
                            encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✗ shared flags", report)
        self.assertIn("zone id 'zone-b' is stated by more than one zone (zones/zone-b, zones/zone-c)", report)

    def test_a_pack_using_shared_flags_needs_a_zone_id_in_every_zone(self):
        """RFC-0002 §2.5: a pack that uses shared_flags or a <zone_id>/<flag> reference needs a zone id in every zone;
        one that uses neither does not."""
        third = self.pack / "zones" / "zone-c"
        shutil.copytree(self.zone_b_dir, third)
        for path in (third / "environment.yaml", third / "README.md", third / "quests" / "quest-tide.md"):
            path.write_text(path.read_text(encoding="utf-8").replace('zone_id: "zone-b"\n', ""), encoding="utf-8")
        quest = third / "quests" / "quest-tide.md"
        quest.write_text(quest.read_text(encoding="utf-8").replace(
            '    requires_flags: ["zone-a/relic_found"]\n', "    requires_flags: []\n").replace(
            '    excludes_flags: ["zone-a/relic_found"]\n', "    excludes_flags: []\n"), encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("zones/zone-c: states no zone_id, which every zone needs when the world pack uses shared_flags "
                      "or <zone_id>/<flag> references", report)
        # without any shared flag or qualified reference in the pack, a zone may state no zone id
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace(
            "shared_flags:\n  relic_found:\n    owner: \"zone-a\"\n", ""), encoding="utf-8")
        shutil.rmtree(self.zone_b_dir)
        report, code = self.audit()
        self.assertEqual(code, 0, report)

    def test_a_prerequisite_loop_across_zones_fails_the_audit_and_names_the_loop(self):
        """RFC-0002 §2.5, §5: zone-a/relic_found needs zone-b/tide_message_delivered, which needs zone-a/relic_found:
        the whole pack's dependency graph has a loop; the error lists it whole."""
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace(
            '  relic_found:\n    owner: "zone-a"\n',
            '  relic_found:\n    owner: "zone-a"\n  tide_message_delivered:\n    owner: "zone-b"\n'), encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 0, report)                              # sharing it alone is no loop
        quest = self.zone_a_dir / "quests" / "quest-lighthouse.md"
        text = quest.read_text(encoding="utf-8")
        old = "  relic_found:\n    requires_flags: []\n"
        self.assertIn(old, text)
        quest.write_text(text.replace(old, '  relic_found:\n    requires_flags: ["zone-b/tide_message_delivered"]\n'),
                         encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✗ shared flags", report)
        self.assertIn("circular flag prerequisites across zones (via requires_flags / appears_when of npc_present): "
                      "zone-a/relic_found → zone-b/tide_message_delivered → zone-a/relic_found", report)
        self.assertEqual(report.count("circular flag prerequisites across zones"), 1, report)
        with self.assertRaises(PackZonesError):
            zones_of_pack(self.pack)

    def test_zones_without_a_zone_id_are_no_nodes_of_the_pack_graph(self):
        """RFC-0002 §2.5, §2.8 (IMPL B12): two zones that state no zone_id (a pack with no shared flag) are never one
        node `""`: zone-c's `x` needing `y` and zone-d's `y` needing `x` is no loop across zones."""
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace(
            "shared_flags:\n  relic_found:\n    owner: \"zone-a\"\n", ""), encoding="utf-8")
        shutil.rmtree(self.zone_b_dir)
        for zid, needs in (("zone-c", ("x", "y")), ("zone-d", ("y", "x"))):
            zone = self.pack / "zones" / zid
            shutil.copytree(self.zone_a_dir, zone)
            for path in zone.rglob("*"):
                if path.is_file():
                    path.write_text(path.read_text(encoding="utf-8").replace('zone_id: "zone-a"\n', "")
                                    .replace("q-a-relic", f"q-{zid[-1]}-relic"), encoding="utf-8")
            quest = zone / "quests" / "quest-lighthouse.md"
            first, second = needs
            quest.write_text(quest.read_text(encoding="utf-8").replace(
                "flag_rules:\n", f'flag_rules:\n  {first}:\n    requires_flags: ["{second}"]\n    trigger: "甲"\n'
                                 f'  {second}:\n    requires_flags: []\n    trigger: "乙"\n', 1), encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 0, report)
        self.assertNotIn("circular flag prerequisites across zones", report)
        for zid in ("zone-c", "zone-d"):
            self.assertIn(f"## ✓ zones/{zid}", report)

    def test_an_npc_of_zone_b_may_appear_when_a_shared_flag_of_zone_a_holds(self):
        """RFC-0002 §2.3, §5: zone-b's NPC `appears_when` needs `zone-a/relic_found`: it passes the strict audit, does
        not appear before the shared flag holds and appears after."""
        add_npc(self.zone_b_dir, "npc-stone-keeper", "守石人", ["zone-a/relic_found"])
        report, code = self.audit()
        self.assertEqual(code, 0, report)
        zone_b, _ = self.load("zone-b")
        world = World(zone_b, seed=1)
        self.assertNotIn("npc-stone-keeper", {n.id for n in speakable(world)})
        self.assertTrue(any("zone-a/relic_found" in g for g in npc_gates(world.npcs[0], world)))
        world.shared_flags = {"zone-a/relic_found"}
        self.assertIn("npc-stone-keeper", {n.id for n in speakable(world)})

    def test_an_appears_when_naming_a_flag_that_is_not_shared_or_a_zone_that_does_not_exist_fails_the_audit(self):
        """RFC-0002 §2.5: an `appears_when` reference is held to the rules of a flag rule's reference."""
        card = add_npc(self.zone_b_dir, "npc-stone-keeper", "守石人", ["zone-a/relic_shown"])
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✗ zones/zone-b", report)
        self.assertIn("npcs/npc-stone-keeper.md: appears_when: 'zone-a/relic_shown' is not a shared flag", report)
        card.write_text(card.read_text(encoding="utf-8").replace("zone-a/relic_shown", "zone-x/relic_found"),
                        encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✗ shared flags", report)
        self.assertIn("zones/zone-b/npcs/npc-stone-keeper.md: appears_when: zone 'zone-x' is not a zone of this world "
                      "pack (referenced 'zone-x/relic_found')", report)

    def test_a_prerequisite_loop_across_zones_through_an_npc_on_stage_fails_the_audit(self):
        """RFC-0002 §2.5 (second revision): the pack-wide graph follows npc_present into the NPC's appears_when, as one
        zone's analysis does: zone-a/relic_found needs the keeper on stage, the keeper appears when
        zone-b/tide_message_delivered holds, which needs zone-a/relic_found."""
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace(
            '  relic_found:\n    owner: "zone-a"\n',
            '  relic_found:\n    owner: "zone-a"\n  tide_message_delivered:\n    owner: "zone-b"\n'), encoding="utf-8")
        add_npc(self.zone_a_dir, "npc-keeper", "守燈人", ["zone-b/tide_message_delivered"])
        quest = self.zone_a_dir / "quests" / "quest-lighthouse.md"
        text = quest.read_text(encoding="utf-8")
        old = "  relic_found:\n    requires_flags: []\n"
        self.assertIn(old, text)
        quest.write_text(text.replace(old, '  relic_found:\n    requires_flags: []\n    npc_present: ["npc-keeper"]\n'),
                         encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("circular flag prerequisites across zones (via requires_flags / appears_when of npc_present): "
                      "zone-a/relic_found → zone-b/tide_message_delivered → zone-a/relic_found", report)

    def test_an_owner_zone_that_does_not_declare_the_shared_flag_fails_the_audit(self):
        """RFC §2.2: the owner zone must really declare the flag."""
        quest = self.zone_a_dir / "quests" / "quest-lighthouse.md"
        text = quest.read_text(encoding="utf-8")
        quest.write_text(text.replace("relic_found", "relic_token"), encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("## ✓ zones/zone-a", report)
        self.assertIn("owner zone 'zone-a' does not declare flag 'relic_found'", report)
        self.assertIn("## ✗ shared flags", report)

    def test_a_non_owner_zone_may_not_declare_a_shared_flag(self):
        """A shared flag is declared by its owner zone only: another zone declaring the same name is an error (its
        engine would otherwise treat the name as a flag it may set)."""
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        text = quest.read_text(encoding="utf-8")
        quest.write_text(text.replace("flag_rules:\n",
                                      "flag_rules:\n  relic_found:\n    requires_flags: []\n    trigger: \"x\"\n", 1),
                         encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("flag 'relic_found' is a shared flag of 'zone-a': this zone may not declare it", report)

    def test_a_qualified_reference_must_be_a_flag_name_after_a_zone_id(self):
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        quest.write_text(quest.read_text(encoding="utf-8").replace("zone-a/relic_found", "zone-a/relic found"),
                         encoding="utf-8")
        result = validate_zone(self.pack, "zones/zone-b")
        self.assertFalse(result.ok)
        self.assertTrue(any("must be a list of flag names or <zone_id>/<flag> references" in e for e in result.errors),
                        result.errors)

    def test_a_qualified_reference_to_a_flag_whose_owner_is_another_zone_fails(self):
        # zone-a refers to its own shared flag as zone-b/relic_found: shared_flags gives relic_found's owner as zone-a
        quest = self.zone_a_dir / "quests" / "quest-lighthouse.md"
        quest.write_text(quest.read_text(encoding="utf-8").replace('requires_flags: ["relic_found"]',
                                                                    'requires_flags: ["zone-b/relic_found"]'),
                         encoding="utf-8")
        report, code = self.audit()
        self.assertEqual(code, 1, report)
        self.assertIn("shared_flags lists 'relic_found' with owner 'zone-a', not 'zone-b'", report)

    def test_a_qualified_reference_inside_its_own_zone_is_refused(self):
        quest = self.zone_a_dir / "quests" / "quest-lighthouse.md"
        text = quest.read_text(encoding="utf-8")
        quest.write_text(text.replace('requires_flags: ["relic_found"]', 'requires_flags: ["zone-a/relic_found"]'),
                         encoding="utf-8")
        result = validate_zone(self.pack, "zones/zone-a")
        self.assertFalse(result.ok)
        self.assertTrue(any("names this zone" in e for e in result.errors), result.errors)

    def test_shared_flags_are_checked_as_a_mapping_of_flag_name_to_owner(self):
        manifest = self.pack / "world-pack.yaml"
        good = manifest.read_text(encoding="utf-8")
        bad = {
            "not a mapping": ("shared_flags:\n  relic_found:\n    owner: \"zone-a\"\n", "shared_flags: [a, b]\n",
                              "must be a mapping of flag name -> {owner: zone_id}"),
            "an invalid flag name": ("relic_found", "\"bad name\"", "invalid flag name"),
            "a missing owner": ("  relic_found:\n    owner: \"zone-a\"\n", "  relic_found: {}\n",
                                "must be {owner: <zone_id>}"),
            "an owner that is not text": ("owner: \"zone-a\"", "owner: 3", "must be a zone id"),
            "an owner with a slash": ("owner: \"zone-a\"", "owner: \"zone/a\"", "must be a zone id"),
            "an unknown key beside owner": ("owner: \"zone-a\"", "owner: \"zone-a\"\n    extra: 1",
                                            "must be {owner: <zone_id>}"),
        }
        for label, (old, new, said) in bad.items():
            with self.subTest(label):
                text = good.replace(old, new, 1) if label != "an invalid flag name" else \
                    good.replace("  relic_found:", "  \"bad name\":", 1)
                self.assertNotEqual(text, good)
                manifest.write_text(text, encoding="utf-8")
                result = validate_zone(self.pack, "zones/zone-a")
                self.assertFalse(result.ok)
                self.assertTrue(any(said in e for e in result.errors), result.errors)


# --------------------------------------------------------------------------- the engine and shared flags

class SharedFlagEngineTests(TwoZoneCase):
    def test_the_owner_zone_writes_the_flag_into_its_snapshot_and_the_shared_list(self):
        zone_a, _ = self.load("zone-a")
        s = self.session(zone_a, FIND_RELIC)
        result = s.act("翻找木箱。")
        self.assertEqual((result.status, result.flags_set), ("committed", ("relic_found",)))
        self.assertEqual(s.world.flags, {"relic_found"})
        self.assertEqual(s.world.shared_flags, {"zone-a/relic_found"})

    def test_after_the_owner_establishes_it_another_zone_reads_it(self):
        """RFC §5 case 1: established in zone-a, then the zone-b quest's condition holds."""
        root = self.open_save()
        self.play_relic(root)
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, DELIVER_MESSAGE)
        self.assertEqual(SaveGame(root).resume(s, lock_b), [])
        self.assertEqual(s.world.shared_flags, {"zone-a/relic_found"})
        self.assertIn("tide_message_delivered", s.world.settable_flags())
        result = s.act("把銅盤對上潮時石。")
        self.assertEqual((result.status, result.flags_set), ("committed", ("tide_message_delivered",)))

    def test_without_the_shared_flag_the_dependent_flag_is_refused(self):
        """RFC §5 case 2: entering zone-b before relic_found is established."""
        root = self.open_save()
        zone_a, lock_a = self.load("zone-a")
        first_write(SaveGame(root), self.session(zone_a, []), lock_a)       # a save of zone-a with no flag set
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, refused(DELIVER_MESSAGE))
        self.assertEqual(SaveGame(root).resume(s, lock_b), [])
        self.assertEqual(s.world.shared_flags, set())
        self.assertFalse(s.world.rule_ok("tide_message_delivered"))
        self.assertNotIn("tide_message_delivered", s.world.settable_flags())
        result = s.act("把銅盤對上潮時石。")
        self.assertEqual((result.status, result.flags_set), ("committed", ()))
        self.assertTrue(any("tide_message_delivered（條件不符）" in note for note in result.notes), result.notes)
        self.assertEqual(s.world.flags, set())

    def test_another_zone_may_not_establish_a_shared_flag_it_does_not_own(self):
        """RFC §5 case 3: zone-b proposes zone-a/relic_found."""
        zone_b, _ = self.load("zone-b")
        for flag, why in (("zone-a/relic_found", "owner_only"), ("relic_found", "owner_only"),
                          ("zone-a/unknown", "undeclared"), ("unknown", "undeclared")):
            with self.subTest(flag=flag):
                take = [plan("拿起銅盤", [], [flag]), scene("你伸手去拿，架上只有一圈灰。", [])]
                s = self.session(zone_b, refused(take))
                self.assertEqual(s.world.check_flags_detail([flag], set()), ([], [(flag, why)]))
                result = s.act("我拿起銅盤。")
                self.assertEqual((result.status, result.flags_set), ("committed", ()))
                self.assertEqual(result.notes, ("（規劃提出的旗標不能成立（未宣告），本回合不成立任何旗標）",))
                self.assertEqual((s.world.flags, s.world.shared_flags), (set(), set()))

    def test_a_non_owner_zone_may_not_establish_the_bare_name_either(self):
        zone_b, _ = self.load("zone-b")
        s = self.session(zone_b, [])
        self.assertNotIn("relic_found", s.world.allowed_flags)
        self.assertEqual(s.world.check_flags(["relic_found"], cast=set()),
                         ([], ["relic_found（只有 owner 區可以寫入）"]))

    def test_the_owner_may_propose_its_own_shared_flag_qualified_or_by_name(self):
        zone_a, _ = self.load("zone-a")
        w = World(zone_a, seed=1)
        self.assertEqual(w.check_flags(["zone-a/relic_found"], cast=set()), (["relic_found"], []))
        self.assertEqual(w.check_flags(["relic_found"], cast=set()), (["relic_found"], []))
        self.assertEqual(w.commit_flags(["relic_found"], cast=set()), (["relic_found"], []))
        self.assertEqual(w.shared_flags, {"zone-a/relic_found"})

    def test_no_zone_may_withdraw_a_shared_flag(self):
        """RFC-0002 §2.7: flags are monotonic: once the owner established it, the shared flag holds in every zone."""
        zone_a, _ = self.load("zone-a")
        zone_b, _ = self.load("zone-b")
        owner = World(zone_a, seed=1)
        owner.commit_flags(["relic_found"], cast=set())
        other = World(zone_b, seed=1)
        other.shared_flags = set(owner.shared_flags)
        self.assertFalse(hasattr(other, "withdraw_flag"))
        self.assertFalse(hasattr(Session(owner, None), "withdraw_flag"))
        self.assertEqual((owner.flags, owner.shared_flags), ({"relic_found"}, {"zone-a/relic_found"}))
        self.assertTrue(other.ref_is_set("zone-a/relic_found"))

    def test_excludes_flags_accepts_a_qualified_shared_flag(self):
        zone_b, _ = self.load("zone-b")
        w = World(zone_b, seed=1)
        self.assertIn("tide_message_refused", w.settable_flags())
        w.shared_flags.add("zone-a/relic_found")
        self.assertNotIn("tide_message_refused", w.settable_flags())
        self.assertEqual(w.check_flags(["tide_message_refused"], cast=set()),
                         ([], ["tide_message_refused（條件不符）"]))


# --------------------------------------------------------------------------- save v2

class SaveV2Tests(TwoZoneCase):
    def test_zone_lookup_has_one_budget(self):
        from theseed.cli import runtime
        from theseed.core.errors import BudgetSpent
        from theseed.core.limits import ValidationLimits
        self.assertEqual(runtime.zone_dirs_by_id(self.pack, "zone-a"), [self.zone_a_dir])
        for limit in (ValidationLimits(max_entries=1), ValidationLimits(yaml_total_docs=5)):
            with mock.patch.object(runtime, "ValidationLimits", return_value=limit), self.assertRaises(BudgetSpent):
                runtime.zone_dirs_by_id(self.pack, "zone-a")


    def test_a_direct_resume_counts_the_other_zones_turns(self):
        root = self.open_save()
        self.play_relic(root)
        zone, lock = self.load("zone-b")
        s = self.session(zone, [])
        SaveGame(root).resume(s, lock)
        s.resume(s.world.snapshot(), 1)
        self.assertEqual(s.memory_turn_base, 1)
        with self.assertRaises(ValueError):
            s.resume(s.world.snapshot(), 1, memory_turn=1)

    def test_a_failed_direct_return_stops_the_session(self):
        from theseed.memory import ReturnNotKept
        root = self.open_save()
        s, lock = self.play_relic(root)
        for error in (ReturnNotKept("full"), KeyboardInterrupt()):
            with self.subTest(error), mock.patch.object(s, "rewind_memory", side_effect=error):
                with self.assertRaises(type(error)):
                    s.resume(s.world.snapshot(), s.turn)
                self.assertEqual(s.standing(), "over")
            SaveGame(root).resume(s, lock)

    def test_an_interruption_after_restore_also_stops_play(self):
        s, _ = self.play_relic(self.open_save())
        with mock.patch.object(s.world, "phase", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            s.resume(s.world.snapshot(), s.turn)
        self.assertEqual(s.standing(), "over")

    def test_a_direct_return_rebuilds_the_owners_shared_flags(self):
        root = self.open_save()
        zone, lock = self.load("zone-a")
        s = self.session(zone, FIND_RELIC)
        game = SaveGame(root)
        game.start(s)
        before = s.world.snapshot()
        self.assertTrue(s.act("翻找木箱。").committed)
        self.assertTrue(s.world.shared_flags)
        s.resume(before, 0)
        self.assertFalse(s.world.shared_flags)
        game.write(s, lock)

    def test_migration_leaves_unrelated_zone_files_alone(self):
        root = self.open_save()
        raw, zone, lock = self.v1_save()
        put_save(self.base / "save", None, raw=raw)
        folder = self.base / "save" / "zones"
        folder.mkdir(exist_ok=True)
        note = folder / "notes.md"
        note.write_bytes(b"mine")
        self.migrate(root, zone, lock)
        self.assertEqual(note.read_bytes(), b"mine")

    def test_migration_refuses_a_save_in_the_zone_directory(self):
        root = self.open_save()
        raw, zone, lock = self.v1_save()
        put_save(self.base / "save", None, raw=raw)
        folder = self.base / "save" / "zones"
        folder.mkdir(exist_ok=True)
        (folder / "world.json").write_bytes(raw)
        with self.assertRaises(SaveError):
            self.migrate(root, zone, lock)
        self.assertEqual((folder / "world.json").read_bytes(), raw)

    def test_a_v2_save_has_the_documented_shape(self):
        root = self.open_save()
        session, lock = self.play_relic(root)
        data = read_save(self.base / "save")
        self.assertEqual(list(data), ["schema", "pack", "current_zone", "elapsed_minutes", "shared_flags", "zones"])
        self.assertEqual((data["schema"], data["current_zone"], data["shared_flags"]),
                         (SAVE_SCHEMA, "zone-a", ["zone-a/relic_found"]))
        self.assertEqual(data["pack"], {"files": {"world-pack.yaml": lock["files"]["world-pack.yaml"]}})
        entry = data["zones"]["zone-a"]
        self.assertEqual(list(entry), ["pack", "world", "turn", "consolidated_day"])
        self.assertEqual(entry["world"], session.world.snapshot())
        self.assertEqual((entry["turn"], entry["consolidated_day"]), (session.turn, session.consolidated_day))
        self.assertEqual(entry["pack"], {"files": dict(sorted(lock["files"].items()))})     # the manifest it was saved with too
        for path, digest in data["pack"]["files"].items():
            self.assertEqual(digest, "sha256:" + hashlib.sha256((self.pack / path).read_bytes()).hexdigest())

    def test_a_save_holds_each_zone_apart_and_tracks_the_current_one(self):
        root = self.open_save()
        data = self.play_both(root)
        self.assertEqual(data["current_zone"], "zone-b")
        self.assertEqual(sorted(data["zones"]), ["zone-a", "zone-b"])
        self.assertEqual(data["shared_flags"], ["zone-a/relic_found"])
        self.assertEqual(data["zones"]["zone-a"]["world"]["flags"], ["relic_found"])
        self.assertEqual(data["zones"]["zone-b"]["world"]["flags"], ["tide_message_delivered"])
        top = data["pack"]["files"]
        self.assertEqual(list(top), ["world-pack.yaml"])
        self.assertTrue(all(k.startswith("zones/zone-a/") or k == "world-pack.yaml"
                            for k in data["zones"]["zone-a"]["pack"]["files"]))
        self.assertTrue(all(k.startswith("zones/zone-b/") or k == "world-pack.yaml"
                            for k in data["zones"]["zone-b"]["pack"]["files"]))
        # writing one zone again leaves the other zone's entry byte for byte as it was
        before = json.dumps(data["zones"]["zone-a"], sort_keys=True)
        files_a = json.loads((self.base / "save" / "index.json").read_text(encoding="utf-8"))["zones"]["zone-a"]
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, [plan("在潮時石旁多待一會", [], []), scene("海風一陣一陣吹過堤面。", [])])
        game = SaveGame(root)
        game.resume(s, lock_b)
        s.act("我在潮時石旁多待了一會。")
        game.write(s, lock_b)
        after = read_save(self.base / "save")
        self.assertEqual(json.dumps(after["zones"]["zone-a"], sort_keys=True), before)
        index = json.loads((self.base / "save" / "index.json").read_text(encoding="utf-8"))
        self.assertEqual(index["zones"]["zone-a"], files_a)              # zone-a's file is not written again
        self.assertEqual(after["current_zone"], "zone-b")

    def test_only_a_zone_b_file_change_stops_that_zones_resume(self):
        """RFC §5 case 6: a zone-b file changes; zone-a resumes as usual, zone-b lists the change."""
        root = self.open_save()
        self.play_both(root)
        readme = self.zone_b_dir / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "\n", encoding="utf-8")

        zone_a, lock_a = self.load("zone-a")
        fresh_a = Session(World(zone_a, seed=1), None)
        self.assertEqual(SaveGame(root).resume(fresh_a, lock_a), [])
        self.assertEqual((fresh_a.turn, fresh_a.world.flags), (1, {"relic_found"}))

        zone_b, lock_b = self.load("zone-b")
        with self.assertRaises(PackChanged) as caught:
            SaveGame(root).resume(Session(World(zone_b, seed=1), None), lock_b)
        self.assertEqual(caught.exception.changes, ["changed: zones/zone-b/README.md"])
        fresh_b = Session(World(zone_b, seed=1), None)
        warnings = SaveGame(root).resume(fresh_b, lock_b, accept_pack_change=True)
        self.assertIn("the world pack changed since this save: changed: zones/zone-b/README.md", warnings)
        self.assertEqual((fresh_b.turn, fresh_b.world.flags), (1, {"tide_message_delivered"}))

    def test_a_v1_save_is_read_wrapped_and_first_written_back_as_v2_with_a_v1_backup(self):
        """RFC §5 case 7: an existing v1 save resumes as usual; the first write makes it v2 and keeps the v1 file."""
        zone_a, lock_a = self.load("zone-a")
        played = self.session(zone_a, FIND_RELIC)
        self.assertEqual(played.act("翻找木箱。").status, "committed")
        v1 = {"schema": "the-seed/save/v1", "pack": lock_a, "world": played.world.snapshot(), "turn": played.turn,
              "consolidated_day": played.consolidated_day}
        raw = (json.dumps(v1, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
        root = self.open_save()
        put_save(self.base / "save", None, raw=raw)

        game = SaveGame(root)
        wrapped = game.read()
        self.assertEqual((wrapped["schema"], wrapped["current_zone"], wrapped["shared_flags"]),
                         (SAVE_SCHEMA, "zone-a", []))
        self.assertEqual(list(wrapped["zones"]), ["zone-a"])
        self.assertEqual(wrapped["zones"]["zone-a"]["world"], v1["world"])
        self.assertEqual(wrapped["zones"]["zone-a"]["pack"], {"files": dict(sorted(lock_a["files"].items()))})
        resumed = Session(World(zone_a, seed=1), None)
        self.assertEqual(game.resume(resumed, lock_a), ["shared flag zone-a/relic_found is now shared: it is added"])
        self.assertEqual((resumed.turn, resumed.world.flags, resumed.world.minute, resumed.world.shared_flags),
                         (played.turn, {"relic_found"}, played.world.minute, {"zone-a/relic_found"}))

        game.write(resumed, lock_a)
        data = read_save(self.base / "save")
        self.assertEqual(data["schema"], SAVE_SCHEMA)
        self.assertEqual(data["shared_flags"], ["zone-a/relic_found"])
        self.assertEqual((self.base / "save" / "world.v1.json").read_bytes(), raw)
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()),
                         [".lock", "index.json", "world.json", "world.v1.json", "zones"])
        self.assertEqual(len(list((self.base / "save" / "zones").iterdir())), 1)

    def v1_save(self, action="翻找木箱。", minute=None) -> tuple[bytes, object, dict]:
        zone, lock = self.load("zone-a")
        played = self.session(zone, FIND_RELIC)
        self.assertEqual(played.act(action).status, "committed")
        world = played.world.snapshot() if minute is None else {**played.world.snapshot(), "minute": minute}
        v1 = {"schema": "the-seed/save/v1", "pack": lock, "world": world, "turn": played.turn, "consolidated_day": 0}
        return (json.dumps(v1, ensure_ascii=False) + "\n").encode("utf-8"), zone, lock

    def migrate(self, root, zone, lock) -> None:
        session = Session(World(zone, seed=1), None)
        SaveGame(root).resume(session, lock)
        SaveGame(root).write(session, lock)

    def test_a_backup_of_an_earlier_v1_save_is_never_written_over(self):
        """Somebody put a v1 save back, or went on with an older version, in a directory that was brought to v2 before."""
        raw, zone, lock = self.v1_save()
        root, save = self.open_save(), self.base / "save"
        put_save(save, None, raw=raw)
        (save / "world.v1.json").write_bytes(b"what was kept the first time")
        self.migrate(root, zone, lock)
        self.assertEqual((save / "world.v1.json").read_bytes(), b"what was kept the first time")
        kept = [p.name for p in save.glob("world.v*.json")]
        self.assertEqual(len(kept), 2, kept)
        [other] = [name for name in kept if name != "world.v1.json"]
        self.assertRegex(other, r"\Aworld\.v1\.[0-9a-f]{12}\.json\Z")
        self.assertEqual((save / other).read_bytes(), raw)

    def test_a_migration_that_stopped_before_its_commit_keeps_one_backup(self):
        raw, zone, lock = self.v1_save()
        root, save = self.open_save(), self.base / "save"
        put_save(save, None, raw=raw)
        (save / "world.v1.json").write_bytes(raw)
        self.migrate(root, zone, lock)
        self.assertEqual([p.name for p in save.glob("world.v*.json")], ["world.v1.json"])

    def test_version_0_1_0_stops_at_a_save_of_this_one_and_does_not_begin_another_over_its_memory(self):
        """It looks for a world.json: where there is none it begins a new game, and brings the memory in the directory back to turn 0; one
        that is not of its four keys it refuses, and changes nothing. So there is one, of every save, from the first write on; it is
        nobody's save here, and what it stands for is said when the index is gone."""
        raw, zone, lock = self.v1_save()

        def refused_by_0_1_0(save) -> bool:
            held = json.loads((save / "world.json").read_text("ascii"))                 # (absent: it would begin a new game)
            return set(held) - {"consolidated_day"} != {"schema", "pack", "world", "turn"} and held["schema"] != "the-seed/save/v1"
        for begun in ("anew", "of a v1 save", "by a version that left none"):
            with self.subTest(begun):
                shutil.rmtree(self.base / "save", ignore_errors=True)
                root, save = self.open_save(), self.base / "save"
                session, game = Session(World(zone, seed=1), None), SaveGame(root)
                if begun == "of a v1 save":
                    put_save(save, None, raw=raw)
                    game.resume(session, lock)
                else:
                    game.start(session)
                game.write(session, lock)
                if begun == "by a version that left none":
                    (save / "world.json").unlink()
                    game.write(session, lock)
                self.assertTrue(refused_by_0_1_0(save))
                self.assertEqual(json.loads((save / "world.json").read_text("ascii"))["index"], "index.json")
                before = (save / "world.json").stat().st_ino
                game.write(session, lock)
                self.assertEqual((save / "world.json").stat().st_ino, before)              # (written once)
                self.assertEqual(game.read()["current_zone"], "zone-a")
                root.close()
                (save / "index.json").unlink()
                held, root = save_files(save), self.open_save()
                again = SaveGame(root)
                self.assertTrue(again.exists())
                for ask in (again.read, lambda: again.resume(Session(World(zone, seed=1), None), lock), lambda: again.start(Session(World(zone, seed=1), None))):
                    with self.assertRaises(SaveError):
                        ask()
                with self.assertRaisesRegex(SaveError, "the save is in index.json, as world.json says, and it is not there"):
                    again.read()
                self.assertEqual(save_files(save), held)
                root.close()

    def test_a_migration_that_stops_anywhere_leaves_a_save_each_version_reads_or_refuses(self):
        """At each write of the first save, and right after it: what was there is there for 0.1.0 as it left it until the new save is
        whole, and from then on this version goes by that; the next write does what was left."""
        raw, zone, lock = self.v1_save()
        steps = ["world.v1.json", "zones/", "index.json", "world.json"]
        for step in steps:
            for after in (False, True):
                with self.subTest(step, after=after):
                    shutil.rmtree(self.base / "save", ignore_errors=True)
                    root, save = self.open_save(), self.base / "save"
                    put_save(save, None, raw=raw)
                    session, game, real = Session(World(zone, seed=1), None), SaveGame(root), SaveRoot.write_atomic
                    game.resume(session, lock)

                    def stopped(this, rel, data):
                        if rel.startswith(step):
                            if after:
                                real(this, rel, data)
                            raise KeyboardInterrupt
                        return real(this, rel, data)
                    with mock.patch.object(SaveRoot, "write_atomic", stopped), self.assertRaises(KeyboardInterrupt):
                        game.write(session, lock)
                    root.close()
                    done = step == "world.json" and after
                    self.assertEqual((save / "world.json").read_bytes() == raw, not done)
                    committed = steps.index(step) > steps.index("index.json") or step == "index.json" and after
                    self.assertEqual((save / "index.json").exists(), committed)
                    if committed:
                        self.assertEqual((save / "world.v1.json").read_bytes(), raw)
                    root = self.open_save()
                    self.migrate(root, zone, lock)
                    self.assertEqual(json.loads((save / "world.json").read_text("ascii"))["index"], "index.json")
                    self.assertEqual((save / "world.v1.json").read_bytes(), raw)
                    root.close()

    def test_a_world_json_that_could_not_be_replaced_goes_with_a_later_write_and_another_one_stays(self):
        raw, zone, lock = self.v1_save()
        for earlier in (None, b"another backup"):
            with self.subTest(earlier=earlier):
                root, save = self.open_save(), self.base / "save"
                put_save(save, None, raw=raw)
                if earlier is not None:
                    (save / "world.v1.json").write_bytes(earlier)
                session, game, real = Session(World(zone, seed=1), None), SaveGame(root), SaveRoot.write_atomic
                game.resume(session, lock)

                def busy(self_, rel, data):
                    if rel == "world.json":
                        raise PermissionError(13, "in use")
                    return real(self_, rel, data)
                with mock.patch.object(SaveRoot, "write_atomic", busy):
                    game.write(session, lock)
                self.assertEqual((save / "world.json").read_bytes(), raw)
                game.write(session, lock)
                self.assertEqual(json.loads((save / "world.json").read_text("ascii"))["index"], "index.json")
                (save / "world.json").write_bytes(b"put there by somebody")               # none of ours: it stays
                game.write(session, lock)
                self.assertEqual((save / "world.json").read_bytes(), b"put there by somebody")
                root.close()

    def test_a_backups_second_name_is_never_written_over_either(self):
        raw, zone, lock = self.v1_save()
        save, second = self.base / "save", f"world.v1.{hashlib.sha256(raw).hexdigest()[:12]}"
        root = self.open_save()
        put_save(save, None, raw=raw)
        taken = {"world.v1.json": b"one", f"{second}.json": b"two", f"{second}.2.json": b"three"}
        for name, data in taken.items():
            (save / name).write_bytes(data)
        self.migrate(root, zone, lock)
        self.assertEqual({name: (save / name).read_bytes() for name in taken}, taken)
        self.assertEqual((save / f"{second}.3.json").read_bytes(), raw)

    def test_no_name_left_for_the_backup_writes_nothing(self):
        raw, zone, lock = self.v1_save()
        save, second = self.base / "save", f"world.v1.{hashlib.sha256(raw).hexdigest()[:12]}"
        root = self.open_save()
        put_save(save, None, raw=raw)
        for name in ("world.v1.json", f"{second}.json", *(f"{second}.{n}.json" for n in range(2, 10))):
            (save / name).write_bytes(name.encode())
        before = {p.name: p.read_bytes() for p in save.glob("*.json")}
        with self.assertRaisesRegex(SaveError, "no name is free"):
            self.migrate(root, zone, lock)
        self.assertEqual({p.name: p.read_bytes() for p in save.glob("*.json")}, before)

    def test_nothing_that_goes_wrong_in_the_tidying_after_a_commit_undoes_it(self):
        """The index is on the disk: whatever the look for an old world.json or a zone file raises, the write is done, the
        memory stays with it, and the session plays on."""
        for broken in ("look", "listdir", "remove"):
            for failure in (OSError(5, "Input/output error"), RuntimeError("odd")):
                with self.subTest(broken=broken, failure=type(failure).__name__):
                    shutil.rmtree(self.base / "save", ignore_errors=True)
                    root = self.open_save()
                    session, lock = self.play_relic(root)
                    game, real, committed = SaveGame(root), SaveRoot.write_atomic, []
                    game.resume(session, lock)
                    session.turn += 1
                    original = getattr(SaveRoot, broken)

                    def write(self_, rel, data):
                        real(self_, rel, data)
                        committed.append(rel == "index.json")

                    def fails(self_, *args, **kw):
                        if committed and committed[-1]:
                            raise failure
                        return original(self_, *args, **kw)
                    with mock.patch.object(SaveRoot, "write_atomic", write), mock.patch.object(SaveRoot, broken, fails), \
                            mock.patch.object(session, "rewind_memory", side_effect=AssertionError("brought back")):
                        game.write(session, lock)
                    self.assertTrue(committed[-1])
                    self.assertEqual(json.loads((self.base / "save" / "index.json").read_text("utf-8"))["zones"]["zone-a"]["turn"],
                                     session.turn)
                    game.write(session, lock)                                        # it is still its session's
                    root.close()

    def test_a_clock_at_its_end_stays_there_and_the_save_is_read_back(self):
        zone, lock = self.load("zone-a")
        root = self.open_save()
        session = Session(World(zone, seed=1, start_minute=2 ** 53), None)
        game = first_write(SaveGame(root), session, lock)
        session.advance(1)
        game.write(session, lock)
        fresh = Session(World(zone, seed=1), None)
        SaveGame(root).resume(fresh, lock)
        self.assertEqual((fresh.world.minute, fresh.elapsed_minutes), (2 ** 53, 2 ** 53))
        fresh.world.minute = 2 ** 53 + 1                                   # (a host's own doing)
        before = save_files(self.base / "save")
        with self.assertRaisesRegex(SaveError, "minute must be at most"):
            SaveGame(root).write(fresh, lock)
        self.assertEqual(save_files(self.base / "save"), before)

    def test_a_v1_save_whose_clock_is_past_every_number_is_refused(self):
        for minute, good in ((2 ** 53, True), (2 ** 53 + 1, False), (10 ** 40, False)):
            with self.subTest(minute=minute):
                raw, zone, lock = self.v1_save(minute=minute)
                root = self.open_save()
                put_save(self.base / "save", None, raw=raw)
                if good:
                    self.assertEqual(SaveGame(root).read()["elapsed_minutes"], minute)
                else:
                    with self.assertRaisesRegex(SaveError, "minute"):
                        SaveGame(root).read()

    def test_a_failed_write_leaves_the_save_and_its_shared_list_as_they_were(self):
        """RFC §5 case 8: a write that fails midway leaves the last save unchanged, its shared list and snapshot in
        agreement."""
        root = self.open_save()
        session, lock = self.play_relic(root)
        path = self.base / "save" / "index.json"
        before = save_files(path.parent)
        session.turn = 7                                           # what the next write would change
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                SaveGame(root).write(session, lock)
        self.assertEqual(save_files(path.parent), before)
        data = read_save(path.parent)
        self.assertEqual(data["shared_flags"], ["zone-a/relic_found"])
        self.assertIn("relic_found", data["zones"]["zone-a"]["world"]["flags"])
        self.assertEqual(data["zones"]["zone-a"]["turn"], 1)
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()), [".lock", "index.json", "world.json", "zones"])

    def test_a_shared_list_that_disagrees_with_the_snapshots_is_never_written(self):
        root = self.open_save()
        session, lock = self.play_relic(root)
        before = save_files(self.base / "save")
        session.world.shared_flags.add("zone-b/ghost_flag")
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).write(session, lock)
        self.assertIn("shared flag list and the zone snapshots disagree", str(caught.exception))
        self.assertEqual(save_files(self.base / "save"), before)

    def test_a_shared_list_entry_must_be_established_in_its_snapshot(self):
        root = self.open_save()
        self.play_relic(root)
        path = self.base / "save" / "world.json"
        data = read_save(path.parent)
        data["zones"]["zone-a"]["world"]["flags"] = []
        put_save(self.base / "save", None, raw=json.dumps(data).encode("utf-8"))
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).read()
        self.assertIn("shared flag is not established in its zone's snapshot", str(caught.exception))

    def test_a_save_size_is_configurable(self):
        root = self.open_save()
        zone_a, lock = self.load("zone-a")
        session = self.session(zone_a, FIND_RELIC)
        self.assertEqual(session.act("翻找木箱。").status, "committed")
        with self.assertRaises(SaveError) as caught:
            first_write(SaveGame(root, max_bytes=64), session, lock)
        self.assertIn("up to 64", str(caught.exception))
        self.assertEqual([p.name for p in (self.base / "save").iterdir()], [".lock"])      # empty: nothing was written

    def test_the_lock_helpers_split_the_manifest_from_the_zone(self):
        zone_a, lock = self.load("zone-a")
        self.assertEqual(top_pack_lock(lock)["files"].keys(), {"world-pack.yaml"})
        self.assertNotIn("world-pack.yaml", zone_pack_lock(lock)["files"])
        self.assertEqual(dict(top_pack_lock(lock)["files"], **zone_pack_lock(lock)["files"]),
                         dict(sorted(lock["files"].items())))
        self.assertEqual(lock_changes(top_pack_lock(lock), {"files": {}}), ["removed: world-pack.yaml"])


# --------------------------------------------------------------------------- review round 1: memory, locks, worlds

MEMORY_FIXTURE = HERE / "fixtures" / "shared_world"      # two_zones plus zone-a's 老船家, who keeps memory
TALK = [plan("和老船家聊潮水", ["老船家"]),
        scene("你和老船家聊起今天的潮水。", ["老船家"], [("老船家", "潮水不會等人。")])]
TALK_AGAIN = [plan("問老船家銅鐘的事", ["老船家"]),
              scene("老船家抬頭看了看港邊那座銅鐘，好一陣子沒說話。", ["老船家"], [("老船家", "那鐘很久沒響了。")])]
LOOK_B = [plan("在潮時石旁看看", []), scene("潮時石上的刻痕在日光下很淺。", [])]
NPC = "npc-harbor-keeper"


class IndexLayoutTests(TwoZoneCase):
    """RFC-0002 §2.6, §5: `index.json` is the one commit point, each zone in a file of its own."""

    def test_one_busy_zone_file_does_not_stop_the_sweep(self):
        root = self.open_save()
        for digit in "123":
            root.write_atomic("zones/" + digit * 32 + ".json", b"old")
        removed = []

        def remove(rel):
            removed.append(rel)
            if len(removed) == 1:
                raise PermissionError("busy")

        with mock.patch.object(root, "remove", remove):
            SaveGame._sweep(root, set(), True, 1000)
        self.assertEqual(len(removed), 3)

    def test_the_shared_list_is_checked_against_each_snapshot_once(self):
        from theseed.session import save

        class Flags(list):
            probes = 0

            def __contains__(self, flag):
                self.probes += 1
                return super().__contains__(flag)

        data = self.play_both(self.open_save())
        flags = Flags(f"f{i}" for i in range(100))
        data["zones"]["zone-a"]["world"]["flags"] = flags
        data["shared_flags"] = ["zone-a/" + f for f in flags]
        save._validate_v2(data)
        self.assertEqual(save.shared_now(dict.fromkeys(data["shared_flags"], "zone-a"), data), sorted(data["shared_flags"]))
        self.assertLessEqual(flags.probes, 2)

    def index(self) -> dict:
        return json.loads((self.base / "save" / "index.json").read_text(encoding="utf-8"))

    def test_the_index_points_to_one_file_per_zone_each_checked_by_its_digest(self):
        root = self.open_save()
        self.play_both(root)
        index = self.index()
        self.assertEqual(list(index), ["schema", "pack", "current_zone", "elapsed_minutes", "shared_flags", "zones"])
        self.assertEqual((index["current_zone"], index["shared_flags"]), ("zone-b", ["zone-a/relic_found"]))
        for zid, entry in index["zones"].items():
            self.assertRegex(entry["file"], r"\Azones/[0-9a-f]{32}\.json\Z")
            data = (self.base / "save" / entry["file"]).read_bytes()
            self.assertEqual(entry["sha256"], "sha256:" + hashlib.sha256(data).hexdigest())
            doc = json.loads(data)
            self.assertEqual((doc["schema"], doc["zone_id"], doc["turn"]), ("the-seed/zone-save/v1", zid, entry["turn"]))
        self.assertEqual(sorted(p.name for p in (self.base / "save" / "zones").iterdir()),
                         sorted(e["file"].split("/")[1] for e in index["zones"].values()))

    def test_a_zone_file_that_does_not_match_its_digest_is_refused_naming_the_zone(self):
        """RFC-0002 §5: a zone file whose content differs from the index's sha256 stops the resume and names it."""
        root = self.open_save()
        self.play_both(root)
        path = self.base / "save" / self.index()["zones"]["zone-a"]["file"]
        path.write_bytes(path.read_bytes().replace(b'"turn": 1', b'"turn": 2', 1))
        zone_b, lock_b = self.load("zone-b")
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).resume(Session(World(zone_b, seed=1), None), lock_b)
        self.assertIn("zone 'zone-a'", str(caught.exception))
        self.assertIn("sha256", str(caught.exception))
        path.unlink()
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).read()
        self.assertIn("the file of zone 'zone-a' cannot be read", str(caught.exception))

    def test_a_write_that_stops_before_the_index_leaves_the_last_commit_and_its_leftover_is_removed_later(self):
        """RFC-0002 §5: the zone file is written, the index is not replaced: the save stays at its last commit, its
        shared list and snapshots in agreement; the file left behind is ignored, and the next write removes it."""
        root = self.open_save()
        session, lock = self.play_relic(root)
        before, files_before = read_save(self.base / "save"), save_files(self.base / "save")
        real = SaveRoot.write_atomic

        def no_index(self_root, rel, data):
            if rel == "index.json":
                raise OSError(28, "No space left on device")
            return real(self_root, rel, data)

        session.turn = 7
        with mock.patch.object(SaveRoot, "write_atomic", no_index), self.assertRaises(OSError):
            SaveGame(root).write(session, lock)
        self.assertEqual(read_save(self.base / "save"), before)
        self.assertEqual(before["shared_flags"], ["zone-a/relic_found"])
        self.assertIn("relic_found", before["zones"]["zone-a"]["world"]["flags"])
        left = set(save_files(self.base / "save")) - set(files_before)
        self.assertEqual(len(left), 1)                                    # the zone file the index never named
        SaveGame(root).write(session, lock)
        self.assertEqual(read_save(self.base / "save")["zones"]["zone-a"]["turn"], 7)
        self.assertFalse(left & set(save_files(self.base / "save")))      # removed by the next write
        self.assertEqual(len(list((self.base / "save" / "zones").iterdir())), 1)

    def test_with_a_hundred_zones_a_turn_writes_two_files_each_within_the_limit(self):
        """RFC-0002 §5: a save with 100 zone snapshots: a write of one zone writes its zone file and the index."""
        root = self.open_save()
        session, lock = self.play_relic(root)
        data = read_save(self.base / "save")
        for n in range(99):
            data["zones"][f"zone-x{n:02d}"] = json.loads(json.dumps(data["zones"]["zone-a"]))
        put_save(self.base / "save", data)
        SaveGame(root).resume(session, lock)
        SaveGame(root).write(session, lock)                                # converted: every zone gets its file
        self.assertEqual(len(list((self.base / "save" / "zones").iterdir())), 100)
        written = []
        real = SaveRoot.write_atomic

        def count(self_root, rel, payload):
            written.append((rel, len(payload)))
            return real(self_root, rel, payload)

        session.turn += 1
        with mock.patch.object(SaveRoot, "write_atomic", count):
            SaveGame(root).write(session, lock)
        self.assertEqual(len(written), 2, written)
        self.assertEqual(written[-1][0], "index.json")
        self.assertTrue(all(size <= 1024 * 1024 for _, size in written))
        self.assertEqual(len(list((self.base / "save" / "zones").iterdir())), 100)
        self.assertEqual(len(read_save(self.base / "save")["zones"]), 100)

    def test_a_single_file_v2_save_is_read_and_turned_into_the_index_on_the_first_write(self):
        root = self.open_save()
        self.play_both(root)
        data = read_save(self.base / "save")
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        put_save(self.base / "save", None, raw=raw)                         # the earlier single-file layout
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()), [".lock", "world.json"])
        zone_a, lock_a = self.load("zone-a")
        s = Session(World(zone_a, seed=1), None)
        game = SaveGame(root)
        self.assertEqual(game.resume(s, lock_a), [])
        self.assertEqual((s.turn, s.world.flags), (1, {"relic_found"}))
        game.write(s, lock_a)
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()),
                         [".lock", "index.json", "world.json", "world.v2.json", "zones"])
        self.assertEqual((self.base / "save" / "world.v2.json").read_bytes(), raw)
        self.assertEqual(read_save(self.base / "save")["zones"], data["zones"])
        self.assertEqual(len(list((self.base / "save" / "zones").iterdir())), 2)


class SaveV2ReviewTests(TwoZoneCase):
    def memory_pack(self) -> Path:
        pack = self.base / "mem-pack"
        shutil.copytree(MEMORY_FIXTURE, pack, ignore=shutil.ignore_patterns("__pycache__"))
        return pack

    def load_from(self, pack: Path, zone: str):
        with PackRoot.open(pack) as root:
            root.record_reads()
            return load_zone_at(pack / "zones" / zone, root), pack_lock(root.reads)

    def test_entering_a_zone_never_discards_the_memory_other_zones_committed(self):
        """One save, one memory, one commit point: the turns of all its zones. A first entry into a zone without a
        snapshot (turn 0) and a return to a zone with fewer turns used to bring the whole memory back to that zone's
        own turn, discarding what the other zones had committed."""
        pack = self.memory_pack()
        root = self.open_save()
        store = SqliteStore(root)
        self.addCleanup(store.close)
        zone_a, lock_a = self.load_from(pack, "zone-a")
        zone_b, lock_b = self.load_from(pack, "zone-b")

        s = self.session(zone_a, TALK + TALK_AGAIN, memory=store)
        game = SaveGame(root)
        game.start(s)
        for _ in range(2):
            self.assertEqual(s.act("我和老船家聊潮水。").status, "committed")
            game.write(s, lock_a)
        committed = [(e.id, e.turn) for e in store.events(NPC)]
        self.assertEqual(sorted({turn for _, turn in committed}), [1, 2])

        cases = [("first entry into zone-b (no snapshot)", zone_b, lock_b, LOOK_B),
                 ("back to zone-a", zone_a, lock_a, []),
                 ("zone-b again (1 turn, fewer than zone-a's 2)", zone_b, lock_b, [])]
        for label, zone, lock, script in cases:
            with self.subTest(label):
                store = another(store)
                self.addCleanup(store.close)
                entered = self.session(zone, script, memory=store)
                notes = SaveGame(root).resume(entered, lock)
                self.assertFalse(any("已丟棄" in n for n in notes), notes)
                self.assertEqual([(e.id, e.turn) for e in store.events(NPC)], committed)
                if script:
                    self.assertEqual(entered.act("我在潮時石旁看看。").status, "committed")
                    SaveGame(root).write(entered, lock)
        # a zone-a turn after all that is recorded after every turn the save committed (2 in zone-a, 1 in zone-b)
        store = another(store)
        self.addCleanup(store.close)
        again = self.session(zone_a, TALK, memory=store)
        game = SaveGame(root)
        game.resume(again, lock_a)
        self.assertEqual((again.turn, again.memory_turn_base, game.saved_turn()), (2, 1, 3))
        self.assertEqual(again.act("我和老船家聊潮水。").status, "committed")
        self.assertEqual({e.turn for e in store.events(NPC)} - {1, 2}, {4})
        game.write(again, lock_a)
        self.assertEqual(game.saved_turn(), 4)

    def test_a_failed_write_still_discards_only_what_it_did_not_commit(self):
        """The commit point a failed write brings the memory back to is the save's (all zones), not the zone's."""
        pack = self.memory_pack()
        root = self.open_save()
        store = SqliteStore(root)
        self.addCleanup(store.close)
        zone_a, lock_a = self.load_from(pack, "zone-a")
        zone_b, lock_b = self.load_from(pack, "zone-b")
        s = self.session(zone_a, TALK, memory=store)
        SaveGame(root).start(s)
        self.assertEqual(s.act("我和老船家聊潮水。").status, "committed")
        SaveGame(root).write(s, lock_a)
        b = self.session(zone_b, LOOK_B)
        SaveGame(root).resume(b, lock_b)
        self.assertEqual(b.act("我在潮時石旁看看。").status, "committed")
        SaveGame(root).write(b, lock_b)
        kept = [(e.id, e.turn) for e in store.events(NPC)]

        store = another(store)
        self.addCleanup(store.close)
        a = self.session(zone_a, TALK, memory=store)
        game = SaveGame(root)
        game.resume(a, lock_a)
        self.assertEqual(a.act("我和老船家聊潮水。").status, "committed")
        self.assertEqual({e.turn for e in store.events(NPC)} - {t for _, t in kept}, {3})
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "No space left on device")):
            with self.assertRaises(OSError):
                game.write(a, lock_a)
        self.assertEqual([(e.id, e.turn) for e in store.events(NPC)], kept)

    def test_a_zone_without_a_snapshot_is_checked_against_the_manifest_and_the_world(self):
        """A zone the save holds no snapshot of used to start at once, its manifest never compared and the save's world
        never checked: another world's save was merged into silently."""
        root = self.open_save()
        self.play_relic(root)                     # a save of zone-a only
        manifest = self.pack / "world-pack.yaml"
        original = manifest.read_text(encoding="utf-8")
        cases = [("the manifest changed", original.replace('display_name: "', 'display_name: "新'), PackChanged),
                 ("another world", original.replace('world_id: "twin-harbors-example"', 'world_id: "elsewhere"'),
                  SaveError)]
        path = self.base / "save" / "world.json"
        before = save_files(path.parent)
        for label, text, error in cases:
            with self.subTest(label):
                manifest.write_text(text, encoding="utf-8")
                zone_b, lock_b = self.load("zone-b")
                with self.assertRaises(error):
                    SaveGame(root).resume(Session(World(zone_b, seed=1), None), lock_b)
                if error is SaveError:
                    with self.assertRaises(SaveError):        # nor is a zone of another world written into it
                        SaveGame(root).write(self.session(zone_b, []), lock_b)
                    with self.assertRaises(SaveError):        # accepting a pack change does not make it one world
                        SaveGame(root).resume(Session(World(zone_b, seed=1), None), lock_b, accept_pack_change=True)
                else:
                    fresh = Session(World(zone_b, seed=1), None)
                    warnings = SaveGame(root).resume(fresh, lock_b, accept_pack_change=True)
                    self.assertIn("the world pack changed since this save: changed: world-pack.yaml", warnings)
                self.assertEqual(save_files(path.parent), before)
                manifest.write_text(original, encoding="utf-8")

    def test_a_manifest_change_accepted_in_one_zone_still_stops_the_others(self):
        """The top-level lock is rewritten by every write: zone-b's confirmation used to vanish once zone-a accepted
        the change and was saved."""
        root = self.open_save()
        self.play_both(root)
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('display_name: "', 'display_name: "新'),
                            encoding="utf-8")
        zone_a, lock_a = self.load("zone-a")
        a = Session(World(zone_a, seed=1), None)
        game = SaveGame(root)
        self.assertIn("the world pack changed since this save: changed: world-pack.yaml",
                      game.resume(a, lock_a, accept_pack_change=True))
        game.write(a, lock_a)
        self.assertEqual(SaveGame(root).resume(Session(World(zone_a, seed=1), None), lock_a), [])
        zone_b, lock_b = self.load("zone-b")
        with self.assertRaises(PackChanged) as caught:
            SaveGame(root).resume(Session(World(zone_b, seed=1), None), lock_b)
        self.assertEqual(caught.exception.changes, ["changed: world-pack.yaml"])

    def test_the_second_of_two_cross_zone_exclusive_flags_is_refused_in_either_order(self):
        """zone-b's tide_message_refused excludes zone-a/relic_found. The host joins no pack: the save does it, begun or
        resumed, so the second of the two is refused whichever zone declares the pair, and the save resumes in both
        zones. Both used to be committed, and then no zone resumed."""
        bell = ("zone-b", REFUSE_MESSAGE, "tide_message_refused")
        relic = ("zone-a", FIND_RELIC, "relic_found")
        for first, second in ((bell, relic), (relic, bell)):
            with self.subTest(first=first[2]):
                shutil.rmtree(self.base / "save", ignore_errors=True)
                for (zone_id, script, flag), committed in ((first, True), (second, False)):
                    with SaveRoot.open(self.base / "save", create=True) as root:
                        zone, lock = self.load(zone_id)
                        session = self.session(zone, script if committed else refused(script))
                        game = SaveGame(root)
                        self.assertEqual(game.resume(session, lock) if game.exists() else game.start(session), [])
                        self.assertEqual(session.act("我照著做。").flags_set, (flag,) if committed else ())
                        game.write(session, lock)
                for zone_id, held in ((first[0], {first[2]}), (second[0], set())):
                    with SaveRoot.open(self.base / "save") as root:
                        zone, lock = self.load(zone_id)
                        back = self.session(zone, [])
                        SaveGame(root).resume(back, lock)
                        self.assertEqual(back.world.flags, held)

    def test_a_save_that_holds_both_flags_of_a_cross_zone_pair_refuses_the_resume(self):
        """RFC-0002 §2.6, an existing conflict: a save written before the pair was looked for."""
        root = self.open_save()
        self.play_relic(root)
        zone_b, lock_b = self.load("zone-b")
        held = World(zone_b, seed=1)
        held.flags = {"tide_message_refused"}
        data = read_save(self.base / "save")
        data["zones"]["zone-b"] = {"pack": lock_b, "world": held.snapshot(), "turn": 1, "consolidated_day": 0}
        put_save(self.base / "save", data)
        back = Session(World(zone_b, seed=1), None)
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).resume(back, lock_b)
        self.assertIn("tide_message_refused", str(caught.exception))
        self.assertIn("relic_found", str(caught.exception))
        # a pair of two flags of the zone itself is still checked
        with self.assertRaises(ValueError):
            w = World(zone_b, seed=1)
            w.exclusive.add(frozenset({"tide_message_refused", "tide_message_delivered"}))
            w.restore({**w.snapshot(), "flags": ["tide_message_delivered", "tide_message_refused"]})

    def v1_save_of(self, zone_dir: Path, *, day: bool = True) -> tuple[SaveRoot, dict, bytes]:
        zone, lock = self.load(zone_dir.name)
        played = self.session(zone, FIND_RELIC if zone_dir.name == "zone-a" else REFUSE_MESSAGE)
        self.assertEqual(played.act("翻找。").status, "committed")
        v1 = {"schema": "the-seed/save/v1", "pack": lock, "world": played.world.snapshot(), "turn": played.turn}
        if day:
            v1["consolidated_day"] = played.consolidated_day
        raw = (json.dumps(v1, ensure_ascii=False, indent=1) + "\n").encode("utf-8")
        root = self.open_save()
        put_save(self.base / "save", None, raw=raw)
        return root, lock, raw

    def test_a_v1_save_of_any_zone_id_resumes_again_after_its_first_write(self):
        """A v1 zone id may hold '/', and an old zone may state none ("", in a pack without shared flags: one that has
        them needs an id in every zone): the first v2 write used to succeed and the next read refuse the save (or
        `seed play --save` find no zone for "")."""
        from theseed.cli.runtime import zone_dir_by_id
        cases = [("a zone id holding a slash", "region/harbor", "region/harbor"), ("no zone id", None, "")]
        for label, zone_id, key in cases:
            with self.subTest(label):
                self.setUp()
                if zone_id is None:
                    self.share_nothing()
                env = self.zone_b_dir / "environment.yaml"
                readme = self.zone_b_dir / "README.md"
                for path in (env, readme, self.zone_b_dir / "quests" / "quest-tide.md"):
                    text = path.read_text(encoding="utf-8")
                    line = f'zone_id: "{zone_id}"\n' if zone_id is not None else ""
                    path.write_text(text.replace('zone_id: "zone-b"\n', line), encoding="utf-8")
                root, lock, _ = self.v1_save_of(self.zone_b_dir)
                game = SaveGame(root)
                self.assertEqual(game.read()["current_zone"], key)
                zone_b, lock_b = self.load("zone-b")
                first = Session(World(zone_b, seed=1), None)
                self.assertEqual(game.resume(first, lock_b), [])
                game.write(first, lock_b)
                data = SaveGame(root).read()               # read back: the save it wrote is one it reads
                self.assertEqual((data["schema"], data["current_zone"], list(data["zones"])), (SAVE_SCHEMA, key, [key]))
                again = Session(World(zone_b, seed=1), None)
                self.assertEqual(SaveGame(root).resume(again, lock_b), [])
                self.assertEqual(again.world.flags, {"tide_message_refused"})
                self.assertEqual(zone_dir_by_id(self.pack, key), self.zone_b_dir)

    def test_an_early_v1_save_without_a_consolidated_day_counts_its_day_as_handled(self):
        """A v1 save written before consolidated_day was kept counts the day its world is in as handled (README); the
        wrapper used to give it day 0, so the next turn consolidated the memory again."""
        root, lock, _ = self.v1_save_of(self.zone_a_dir, day=False)
        data = SaveGame(root).read()
        self.assertNotIn("consolidated_day", data["zones"]["zone-a"])
        zone_a, lock_a = self.load("zone-a")
        snapshot = data["zones"]["zone-a"]["world"]
        late = {**snapshot, "minute": 3 * World(zone_a).cycle_minutes() + 7}    # a world three days on
        data["zones"]["zone-a"]["world"] = late
        put_save(self.base / "save", None, raw=json.dumps(
            {"schema": "the-seed/save/v1", "pack": lock, "world": late, "turn": 1}).encode("utf-8"))
        s = Session(World(zone_a, seed=1), None)
        SaveGame(root).resume(s, lock_a)
        self.assertEqual(s.consolidated_day, 3)

    def test_a_shared_list_naming_a_flag_the_pack_does_not_share_is_recomputed(self):
        """RFC-0002 §2.6: every resume recomputes the list from the pack and the owner zone's snapshot; a hand-edited
        entry the manifest does not share is dropped and named."""
        root = self.open_save()
        self.play_relic(root)
        data = read_save(self.base / "save")
        data["zones"]["zone-a"]["world"]["flags"] = ["lantern_lit", "relic_found"]
        data["shared_flags"] = ["zone-a/lantern_lit", "zone-a/relic_found"]
        put_save(self.base / "save", None, raw=json.dumps(data, ensure_ascii=False).encode("utf-8"))
        zone_b, lock_b = self.load("zone-b")
        s = Session(World(zone_b, seed=1), None)
        warnings = SaveGame(root).resume(s, lock_b)
        self.assertEqual(warnings, ["shared flag zone-a/lantern_lit is no longer shared: it is dropped"])
        self.assertEqual(s.world.shared_flags, {"zone-a/relic_found"})

    def test_every_save_written_is_one_read_accepts(self):
        """`write` checks what it writes as `read` does, before anything is replaced."""
        root = self.open_save()
        session, lock = self.play_relic(root)
        before = save_files(self.base / "save")
        with mock.patch("theseed.session.save.zone_id_of", return_value="bad\x00zone"):
            with self.assertRaises(SaveError) as caught:
                SaveGame(root).write(session, lock)
        self.assertIn("it was not written", str(caught.exception))
        self.assertEqual(save_files(self.base / "save"), before)


class SaveV2Round2Tests(TwoZoneCase):
    """Second review (functional): a v1 zone without a zone id plays on, an older v2 save keeps every zone's manifest
    confirmation, a refused resume changes nothing."""

    v1_save_of = SaveV2ReviewTests.v1_save_of

    def strip_zone_b_id(self) -> None:
        for path in (self.zone_b_dir / "environment.yaml", self.zone_b_dir / "README.md",
                     self.zone_b_dir / "quests" / "quest-tide.md"):
            text = path.read_text(encoding="utf-8")
            path.write_text(text.replace('zone_id: "zone-b"\n', ""), encoding="utf-8")

    def test_a_v1_save_of_a_zone_without_an_id_plays_on_and_is_written_again(self):
        """A flag of the zone was taken for its own shared flag (no owner, and no zone id: None == None) and written
        as `None/<flag>`, which every write then refused."""
        self.share_nothing()                                   # a pack with shared flags needs an id in every zone
        self.strip_zone_b_id()
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        text = quest.read_text(encoding="utf-8")
        quest.write_text(text.replace("flag_rules:\n", 'flag_rules:\n  stone_wiped:\n    scope: "player"\n'
                                      '    requires_flags: []\n    trigger: "玩家把潮時石上的泥沙擦乾淨"\n', 1),
                         encoding="utf-8")
        result = validate_zone(self.pack, "zones/zone-b")
        self.assertTrue(result.ok, result.errors)              # `scope: player` in a zone without an id is accepted
        root, _, _ = self.v1_save_of(self.zone_b_dir)
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, [plan("擦乾淨潮時石", [], ["stone_wiped"]), scene("你把石上的泥沙擦乾淨了。", [])])
        game = SaveGame(root)
        self.assertEqual(game.resume(s, lock_b), [])
        self.assertEqual(s.act("我擦乾淨潮時石。").flags_set, ("stone_wiped",))
        self.assertEqual(s.world.shared_flags, set())
        game.write(s, lock_b)
        again = Session(World(zone_b, seed=1), None)
        self.assertEqual(SaveGame(root).resume(again, lock_b), [])
        self.assertEqual(again.world.flags, {"tide_message_refused", "stone_wiped"})

    def test_an_older_save_keeps_each_zones_manifest_confirmation(self):
        """A save written before a zone lock held the manifest: zone-a accepted a manifest change and was written, and
        zone-b, compared with the new top-level lock, then resumed without being asked."""
        root = self.open_save()
        self.play_both(root)
        path = self.base / "save" / "world.json"
        data = read_save(path.parent)
        for entry in data["zones"].values():                 # the older format: a zone lock without the manifest
            entry["pack"] = zone_pack_lock(entry["pack"])
        put_save(path.parent, None, raw=json.dumps(data, ensure_ascii=False).encode("utf-8"))
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('display_name: "', 'display_name: "新'),
                            encoding="utf-8")
        zone_a, lock_a = self.load("zone-a")
        a = Session(World(zone_a, seed=1), None)
        game = SaveGame(root)
        self.assertIn("the world pack changed since this save: changed: world-pack.yaml",
                      game.resume(a, lock_a, accept_pack_change=True))
        game.write(a, lock_a)
        zone_b, lock_b = self.load("zone-b")
        with self.assertRaises(PackChanged) as caught:
            SaveGame(root).resume(Session(World(zone_b, seed=1), None), lock_b)
        self.assertEqual(caught.exception.changes, ["changed: world-pack.yaml"])
        b = Session(World(zone_b, seed=1), None)
        SaveGame(root).resume(b, lock_b, accept_pack_change=True)
        self.assertEqual(b.world.flags, {"tide_message_delivered"})

    def test_a_refused_resume_leaves_the_shared_flags_as_they_were(self):
        zone_b, _ = self.load("zone-b")
        s = Session(World(zone_b, seed=1), None)
        s.world.shared_flags = {"zone-a/relic_found"}
        bad = {**s.world.snapshot(), "flags": ["no_such_flag"]}
        with self.assertRaises(ValueError):
            s.resume(bad, 1, shared_flags=[])
        self.assertEqual(s.world.shared_flags, {"zone-a/relic_found"})

    def test_a_turn_past_what_memory_ranks_is_refused(self):
        from theseed.session.save import MAX_SAVE_TURN
        root = self.open_save()
        self.play_both(root)
        path = self.base / "save" / "world.json"
        data = read_save(path.parent)
        for turn_a, turn_b in ((MAX_SAVE_TURN + 1, 0), (MAX_SAVE_TURN, 1)):
            with self.subTest(turns=(turn_a, turn_b)):
                data["zones"]["zone-a"]["turn"], data["zones"]["zone-b"]["turn"] = turn_a, turn_b
                put_save(path.parent, None, raw=json.dumps(data, ensure_ascii=False).encode("utf-8"))
                with self.assertRaises(SaveError):
                    SaveGame(root).read()


# --------------------------------------------------------------------------- seed play --save DIR
class ExclusiveConflictResumeTests(TwoZoneCase):
    """RFC-0002 §2.6: a save whose snapshots hold both ends of an exclusive pair the pack now declares refuses every
    resume, whether or not a pack change is accepted; only the zone declaring the pair changed."""

    def test_a_new_pair_between_a_zone_flag_and_a_shared_flag_refuses_every_zone(self):
        root = self.open_save()
        self.play_relic(root)             # zone-a relic_found (shared)
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        text = quest.read_text(encoding="utf-8")
        flag = '  tide_echoed:\n    requires_flags: []\n    trigger: "玩家在潮時石旁聽見回音"\n'
        quest.write_text(text.replace("flag_rules:\n", "flag_rules:\n" + flag, 1), encoding="utf-8")
        zone_b, lock_b = self.load("zone-b")
        echo = [plan("在潮時石旁聽一聽", [], ["tide_echoed"]), scene("潮聲在石縫裡來回。", [])]
        b = self.session(zone_b, echo)
        game = SaveGame(root)
        game.resume(b, lock_b)
        self.assertEqual(b.act("我聽一聽潮聲。").flags_set, ("tide_echoed",))
        game.write(b, lock_b)
        text = quest.read_text(encoding="utf-8")
        self.assertIn(flag, text)
        quest.write_text(text.replace(flag, flag + '    excludes_flags: ["zone-a/relic_found"]\n'), encoding="utf-8")
        zone_a, lock_a = self.load("zone-a")              # zone-a's own files did not change
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).resume(self.session(zone_a, []), lock_a)
        self.assertIn("tide_echoed", str(caught.exception))
        self.assertIn("relic_found", str(caught.exception))
        zone_b, lock_b = self.load("zone-b")
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).resume(self.session(zone_b, []), lock_b, accept_pack_change=True)
        self.assertIn("tide_echoed", str(caught.exception))
        self.assertIn("relic_found", str(caught.exception))


class PackLoadedWholeTests(TwoZoneCase):
    """RFC-0002 §2.4: a pack that declares shared_flags is played whole or not at all. When another zone of it fails, a
    pair that zone declares would be missed, so no zone starts or resumes; a pack without shared flags loads the zone
    that is played and nothing else."""

    WHOLE = "the world pack declares shared_flags, so every zone of it must load: "

    def break_zone_b(self) -> str:
        """zone-b no longer validates; what the first error says."""
        self.edit(self.zone_b_dir / "quests" / "quest-tide.md",
                  ("  tide_message_refused:\n", "  tide_message_refused:\n    phases: [\"no_such_phase\"]\n"))
        return "flag_rules.tide_message_refused.phases: 'no_such_phase' is not a phase of this zone"

    def test_a_save_is_not_resumed_while_another_zone_fails(self):
        root = self.open_save()
        _, lock_a = self.play_relic(root)
        before = save_files(self.base / "save")
        why = self.break_zone_b()
        for accept in (False, True):
            with self.subTest(accept=accept):
                zone_a, lock_a = self.load("zone-a")
                session = self.session(zone_a, [])
                with self.assertRaises(SaveError) as caught:
                    SaveGame(root).resume(session, lock_a, accept_pack_change=accept)
                self.assertEqual(str(caught.exception), f"{self.WHOLE}zone zone-b does not match the Seed formats: {why}")
                self.assertEqual((session.turn, session.world.flags), (0, set()))
        self.assertEqual(save_files(self.base / "save"), before)

    def test_a_check_across_the_zones_that_fails_refuses_too(self):
        """Every zone validates alone, but zone-b states no zone id, which a pack with shared flags needs."""
        root = self.open_save()
        self.play_relic(root)
        SaveV2Round2Tests.strip_zone_b_id(self)
        zone_a, lock_a = self.load("zone-a")
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).resume(self.session(zone_a, []), lock_a)
        self.assertIn(self.WHOLE + "zone zone-b states no zone_id", str(caught.exception))

    def test_a_save_is_not_begun_while_another_zone_fails(self):
        why = self.break_zone_b()
        root = self.open_save()
        zone_a, lock_a = self.load("zone-a")
        with self.assertRaises(SaveError) as caught:
            SaveGame(root).start(self.session(zone_a, []))
        self.assertEqual(str(caught.exception), f"{self.WHOLE}zone zone-b does not match the Seed formats: {why}")
        self.assertEqual(save_files(self.base / "save"), {})

    def test_a_write_that_would_leave_a_save_no_zone_resumes_is_refused(self):
        """The world was made to hold what a turn never lets it: the write judges the save as a whole all the same."""
        root = self.open_save()
        self.play_relic(root)
        before = save_files(self.base / "save")
        zone_b, lock_b = self.load("zone-b")
        session = self.session(zone_b, [])
        game = SaveGame(root)
        game.resume(session, lock_b)
        session.world.flags.add("tide_message_refused")
        with self.assertRaises(SaveError) as caught:
            game.write(session, lock_b)
        self.assertEqual(str(caught.exception), "the save would hold two flags that exclude each other: "
                         "zone-a/relic_found excludes zone-b/tide_message_refused: it was not written (the last one "
                         "stays)")
        self.assertEqual(save_files(self.base / "save"), before)

    def test_a_pack_whose_checks_were_not_finished_is_not_played(self):
        """RFC-0002 §2.4: that the pack holds what it must not cannot be told, so neither is a save begun nor resumed."""
        root = self.open_save()
        zone_a, lock_a = self.load("zone-a")
        session = self.session(zone_a, [])
        SaveGame(root).start(session)
        SaveGame(root).write(session, lock_a)
        before = save_files(self.base / "save")
        with mock.patch("theseed.world.pack.ValidationLimits", lambda: ValidationLimits(max_graph_steps=5)):
            other = SaveRoot.open(self.base / "other", create=True)
            self.addCleanup(other.close)
            for ask in (lambda: SaveGame(other).start(self.session(zone_a, [])),
                        lambda: SaveGame(root).resume(self.session(zone_a, []), lock_a)):
                with self.assertRaisesRegex(SaveError, "is not known: zones/zone-b: the flag-prerequisite analysis needs more"):
                    ask()
        self.assertEqual(save_files(self.base / "save"), before)

    def test_a_world_that_joined_its_pack_is_not_loaded_again(self):
        root = self.open_save()
        self.play_relic(root)
        zone_a, lock_a = self.load("zone-a")
        session = self.session(zone_a, [])
        session.world.join_pack(zones_of_pack(self.pack)[0])
        with mock.patch("theseed.session.save.pack_of_zone", side_effect=AssertionError("loaded again")):
            SaveGame(root).resume(session, lock_a)
        self.assertEqual(session.world.flags, {"relic_found"})

    def test_a_pack_without_shared_flags_loads_only_the_zone_that_is_played(self):
        self.share_nothing()
        root = self.open_save()
        self.play_relic(root)
        self.break_zone_b()
        zone_a, lock_a = self.load("zone-a")
        session = self.session(zone_a, [])
        SaveGame(root).resume(session, lock_a)
        self.assertEqual(session.world.flags, {"relic_found"})


class RefusalScopeTests(TwoZoneCase):
    """RFC-0002 §2.4, §2.6: in a pack without shared flags a pair is between two flags of one zone, and an existing
    conflict refuses that zone alone; an import reads every zone, so any conflict refuses it. The one thing still
    asked of other zones is that the save agrees with itself: each entry of its shared list holds in the snapshot of
    the zone it names."""

    EXCLUDE = ('    requires_flags: ["relic_found"]\n', '    requires_flags: []\n    excludes_flags: ["relic_found"]\n')

    def played_in_both(self) -> SaveRoot:
        """zone-a holds relic_found and relic_shown, zone-b tide_message_delivered."""
        root = self.open_save()
        for zone_id, script, actions in (("zone-a", FIND_RELIC + SHOW_RELIC, 2), ("zone-b", DELIVER_MESSAGE, 1)):
            zone, lock = self.load(zone_id)
            session, game = self.session(zone, script), SaveGame(root)
            if game.exists():
                game.resume(session, lock)
            else:
                game.start(session)
            for _ in range(actions):
                self.assertEqual(session.act("我照著做。").status, "committed")
            game.write(session, lock)
        return root

    def resume(self, root: SaveRoot, zone_id: str) -> tuple[Session, list[str]]:
        zone, lock = self.load(zone_id)
        session = self.session(zone, [])
        return session, SaveGame(root).resume(session, lock, accept_pack_change=True)

    def assert_zone_a_refuses(self, root: SaveRoot) -> None:
        with self.assertRaises(SaveError) as caught:
            self.resume(root, "zone-a")
        self.assertIn("relic_found excludes zone-a/relic_shown", str(caught.exception))

    def test_a_conflict_in_one_zone_does_not_stop_another_without_shared_flags(self):
        from theseed.session.shared import SharedWorld
        self.share_nothing()
        root = self.played_in_both()
        self.edit(self.zone_a_dir / "quests" / "quest-lighthouse.md", self.EXCLUDE)
        self.assert_zone_a_refuses(root)
        session, _ = self.resume(root, "zone-b")
        self.assertEqual(session.world.flags, {"tide_message_delivered"})
        root.close()
        target = self.base / "shared"
        with self.assertRaises(SaveError) as caught:                 # an import reads every zone
            SharedWorld.import_save(zones_of_pack(self.pack)[0], self.base / "save", target, player_id="alice",
                                    memory=False)
        self.assertIn("zone 'zone-a'", str(caught.exception))
        self.assertIn("exclude each other: relic_found and relic_shown", str(caught.exception))
        self.assertEqual([p for p in target.rglob("*") if p.is_file()], [])

    def test_the_same_conflict_stops_every_zone_with_shared_flags(self):
        root = self.played_in_both()
        self.edit(self.zone_a_dir / "quests" / "quest-lighthouse.md", self.EXCLUDE)
        self.assert_zone_a_refuses(root)
        with self.assertRaises(SaveError) as caught:
            self.resume(root, "zone-b")
        self.assertIn("relic_found excludes zone-a/relic_shown", str(caught.exception))

    def test_a_pack_that_stopped_sharing_judges_only_the_zone_resumed(self):
        """The list the save kept is checked against zone-a's snapshot and then recomputed (empty); what zone-a holds
        is not judged when zone-b is resumed."""
        root = self.played_in_both()
        self.assertEqual(read_save(self.base / "save")["shared_flags"], ["zone-a/relic_found"])
        self.share_nothing()
        self.edit(self.zone_a_dir / "quests" / "quest-lighthouse.md", self.EXCLUDE)
        session, warnings = self.resume(root, "zone-b")
        self.assertIn("shared flag zone-a/relic_found is no longer shared: it is dropped", warnings)
        self.assertEqual((session.world.flags, session.world.shared_flags), ({"tide_message_delivered"}, set()))
        self.assert_zone_a_refuses(root)

    def test_a_missing_shared_flag_owner_is_refused_even_when_no_snapshot_can_be_read(self):
        self.share_nothing()
        root = self.open_save()
        self.play_relic(root)
        index = self.base / "save" / "index.json"
        data = json.loads(index.read_text(encoding="utf-8"))
        (index.parent / data["zones"]["zone-a"]["file"]).unlink()
        zone, lock = self.load("zone-b")
        session, game = self.session(zone, []), SaveGame(root)
        self.assertEqual(game.read_for(session.world)["zones"], {})
        data["shared_flags"] = ["zone-c/relic_found"]
        index.write_text(json.dumps(data), encoding="utf-8")
        for read, args in ((game.read_for, (session.world,)), (game.resume, (session, lock))):
            with self.subTest(read=read.__name__), self.assertRaisesRegex(SaveError, "a shared flag is not established"):
                read(*args)

    def test_a_list_the_snapshots_do_not_hold_is_refused_whatever_the_pack_shares_now(self):
        root = self.played_in_both()
        self.share_nothing()
        index = self.base / "save" / "index.json"
        data = json.loads(index.read_text(encoding="utf-8"))
        for ref in ("zone-a/never_established", "zone-c/relic_found"):
            with self.subTest(ref=ref):
                index.write_text(json.dumps({**data, "shared_flags": [ref]}), encoding="utf-8")
                before = save_files(self.base / "save")
                with self.assertRaises(SaveError) as caught:
                    self.resume(root, "zone-b")
                self.assertIn("a shared flag is not established in its zone's snapshot", str(caught.exception))
                self.assertEqual(save_files(self.base / "save"), before)


class ElapsedMinutesTests(TwoZoneCase):
    """RFC-0002 §2.6, §2.8: the index holds the minutes the save has played (`elapsed_minutes`), the current zone's
    clock advances add to it at each commit, a v1 save takes its zone's minute, and a zone entered fresh starts
    from the save's elapsed minutes rather than its own clock."""

    LOOK = [plan("四處看看", []), scene("海風吹過堤面，遠處傳來水聲。", [])]

    def elapsed(self) -> int:
        return json.loads((self.base / "save" / "index.json").read_text(encoding="utf-8"))["elapsed_minutes"]

    def test_direct_resume_preserves_elapsed_time(self):
        root = self.open_save()
        self.play_relic(root)
        zone, lock = self.load("zone-b")
        s = self.session(zone, self.LOOK)
        game = SaveGame(root)
        game.resume(s, lock)
        with mock.patch.object(s, "rewind_memory", return_value=[]) as rewind:
            s.resume(s.world.snapshot(), s.turn)
        self.assertEqual(s.elapsed_minutes, 10)
        rewind.assert_called_once_with(1, now_minute=10, zone_minutes={"zone-a": 10, "zone-b": 0})
        with self.assertRaises(ValueError):
            s.resume(s.world.snapshot(), s.turn, elapsed_minutes=0)
        self.assertTrue(s.act("四處看看。").committed)
        s.resume(s.world.snapshot(), s.turn)
        game.write(s, lock)
        self.assertEqual(self.elapsed(), 20)

    def test_a_new_save_starts_at_the_world_clock_and_adds_each_turn(self):
        root = self.open_save()
        zone_a, lock_a = self.load("zone-a")
        s = Session(World(zone_a, seed=1, start_minute=25), FakeText([{"reply": r} for r in FIND_RELIC]),
                    minutes_per_turn=10)
        self.assertEqual(s.act("翻找木箱。").status, "committed")
        first_write(SaveGame(root), s, lock_a)
        self.assertEqual((self.elapsed(), read_save(self.base / "save")["zones"]["zone-a"]["world"]["minute"]),
                         (35, 35))

    def test_a_v1_save_takes_its_zone_minute_and_each_turn_adds_its_clock(self):
        zone_a, lock_a = self.load("zone-a")
        played = self.session(zone_a, FIND_RELIC)
        self.assertEqual(played.act("翻找木箱。").status, "committed")
        v1 = {"schema": "the-seed/save/v1", "pack": lock_a, "world": played.world.snapshot(), "turn": played.turn,
              "consolidated_day": played.consolidated_day}
        root = self.open_save()
        put_save(self.base / "save", None, raw=json.dumps(v1, ensure_ascii=False).encode("utf-8"))
        self.assertEqual(read_save(self.base / "save")["elapsed_minutes"], 10)       # the zone's minute
        resumed = self.session(zone_a, self.LOOK)
        game = SaveGame(root)
        game.resume(resumed, lock_a)
        self.assertEqual(resumed.elapsed_minutes, 10)
        self.assertEqual(resumed.act("四處看看。").status, "committed")
        game.write(resumed, lock_a)
        self.assertEqual((self.elapsed(), read_save(self.base / "save")["zones"]["zone-a"]["world"]["minute"]),
                         (20, 20))

    def test_a_zone_entered_fresh_starts_from_the_saves_elapsed_minutes(self):
        root = self.open_save()
        self.play_relic(root)                                    # zone-a: one turn, minute 10
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, self.LOOK)
        game = SaveGame(root)
        game.resume(s, lock_b)                                   # no snapshot of zone-b yet: minute 0
        self.assertEqual((s.elapsed_minutes, s.world.minute), (10, 0))
        self.assertEqual(s.act("四處看看。").status, "committed")
        game.write(s, lock_b)
        self.assertEqual((self.elapsed(), read_save(self.base / "save")["zones"]["zone-b"]["world"]["minute"]),
                         (20, 10))


class MemoryClockTests(TwoZoneCase):
    """RFC-0002 §2.8: the memory brought back to a save is brought back at that save's clocks: its `elapsed_minutes`,
    and for the memories a zone owns the minute of that zone's snapshot, never the clock of the session at hand."""

    def test_a_resume_and_a_failed_write_bring_the_memory_back_at_the_clocks_of_the_save(self):
        root = self.open_save()
        self.play_both(root)                                                # zone-a at minute 10, then zone-b at 10
        clocks = {"now_minute": 20, "zone_minutes": {"zone-a": 10, "zone-b": 10}}
        store = SqliteStore(root)
        self.addCleanup(store.close)
        zone_b, lock_b = self.load("zone-b")
        s = self.session(zone_b, ElapsedMinutesTests.LOOK, memory=store)
        game = SaveGame(root)
        with mock.patch.object(store, "discard_after", wraps=store.discard_after) as brought_back:
            game.resume(s, lock_b)
            self.assertEqual(brought_back.call_args.args, (2,))
            self.assertEqual({k: brought_back.call_args.kwargs[k] for k in clocks}, clocks)
            s.advance(2880)                                                 # a wait the save does not hold yet
            with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space left")), \
                    self.assertRaises(OSError):
                game.write(s, lock_b)
            self.assertEqual(brought_back.call_count, 2)
            self.assertEqual({k: brought_back.call_args.kwargs[k] for k in clocks}, clocks)      # still the save's
            game.write(s, lock_b)                                           # the wait is saved now
            with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space left")), \
                    self.assertRaises(OSError):
                game.write(s, lock_b)
            self.assertEqual({k: brought_back.call_args.kwargs[k] for k in clocks},
                             {"now_minute": 2900, "zone_minutes": {"zone-a": 10, "zone-b": 2890}})


class SharedListRecomputedTests(TwoZoneCase):
    """RFC-0002 §2.6: the shared flag list is recomputed on every resume from the pack as it is now and the owner
    zone's snapshot, whether or not a pack change was accepted; the next write records it."""

    def test_a_private_flag_made_shared_is_added_on_resume_and_read_elsewhere(self):
        root = self.open_save()
        zone_a, lock_a = self.load("zone-a")
        s = self.session(zone_a, FIND_RELIC + SHOW_RELIC)
        self.assertEqual(s.act("翻找木箱。").flags_set, ("relic_found",))
        self.assertEqual(s.act("把銅盤拿給船家看。").flags_set, ("relic_shown",))
        first_write(SaveGame(root), s, lock_a)
        self.assertEqual(read_save(self.base / "save")["shared_flags"], ["zone-a/relic_found"])
        manifest = self.pack / "world-pack.yaml"
        text = manifest.read_text(encoding="utf-8")
        self.assertIn('shared_flags:\n  relic_found:\n    owner: "zone-a"\n', text)
        manifest.write_text(text.replace('  relic_found:\n    owner: "zone-a"\n',
                                         '  relic_found:\n    owner: "zone-a"\n  relic_shown:\n    owner: "zone-a"\n'),
                            encoding="utf-8")
        zone_a, lock_a = self.load("zone-a")
        a = self.session(zone_a, [])
        warnings = SaveGame(root).resume(a, lock_a, accept_pack_change=True)
        self.assertIn("shared flag zone-a/relic_shown is now shared: it is added", warnings)
        self.assertEqual(a.world.shared_flags, {"zone-a/relic_found", "zone-a/relic_shown"})
        SaveGame(root).write(a, lock_a)
        self.assertEqual(read_save(self.base / "save")["shared_flags"], ["zone-a/relic_found", "zone-a/relic_shown"])
        zone_b, lock_b = self.load("zone-b")
        other = self.session(zone_b, [])
        SaveGame(root).resume(other, lock_b, accept_pack_change=True)
        self.assertTrue(other.world.ref_is_set("zone-a/relic_shown"))

    def test_a_flag_no_longer_shared_is_removed_and_returns_when_the_pack_does(self):
        """P1 -> P2 (accepting in zone-a and writing) -> P1: zone-b's lock matches P1 again, and the list recomputed
        at its resume adds the flag the index lost."""
        root = self.open_save()
        self.play_both(root)
        manifest = self.pack / "world-pack.yaml"
        quest_b = self.zone_b_dir / "quests" / "quest-tide.md"
        original_manifest, original_quest = manifest.read_bytes(), quest_b.read_bytes()
        text = original_manifest.decode("utf-8")
        manifest.write_text(text.replace('shared_flags:\n  relic_found:\n    owner: "zone-a"\n', "shared_flags: {}\n"),
                            encoding="utf-8")
        quest_b.write_text(original_quest.decode("utf-8").replace('requires_flags: ["zone-a/relic_found"]',
                                                                  "requires_flags: []"), encoding="utf-8")
        zone_a, lock_a = self.load("zone-a")
        a = self.session(zone_a, [])
        game = SaveGame(root)
        warnings = game.resume(a, lock_a, accept_pack_change=True)
        self.assertIn("shared flag zone-a/relic_found is no longer shared: it is dropped", warnings)
        self.assertEqual(a.world.shared_flags, set())
        game.write(a, lock_a)
        self.assertEqual(read_save(self.base / "save")["shared_flags"], [])
        manifest.write_bytes(original_manifest)
        quest_b.write_bytes(original_quest)
        zone_b, lock_b = self.load("zone-b")
        b = self.session(zone_b, [])
        game2 = SaveGame(root)
        self.assertEqual(game2.resume(b, lock_b), ["shared flag zone-a/relic_found is now shared: it is added"])
        self.assertEqual(b.world.shared_flags, {"zone-a/relic_found"})
        self.assertTrue(b.world.ref_is_set("zone-a/relic_found"))
        game2.write(b, lock_b)
        self.assertEqual(read_save(self.base / "save")["shared_flags"], ["zone-a/relic_found"])

    def test_an_owner_changed_away_and_back_is_added_again_when_the_old_owner_never_accepted(self):
        root = self.open_save()
        self.play_both(root)
        manifest = self.pack / "world-pack.yaml"
        quest_a = self.zone_a_dir / "quests" / "quest-lighthouse.md"
        quest_b = self.zone_b_dir / "quests" / "quest-tide.md"
        originals = [path.read_bytes() for path in (manifest, quest_a, quest_b)]
        text = originals[0].decode("utf-8")
        self.assertIn('owner: "zone-a"', text)
        manifest.write_text(text.replace('owner: "zone-a"', 'owner: "zone-b"'), encoding="utf-8")
        a_text = originals[1].decode("utf-8")
        block = ('  relic_found:\n    requires_flags: []\n    trigger: "玩家在舊燈塔工具間的落灰木箱裡找到那只刻著潮時刻度的銅盤"\n')
        self.assertIn(block, a_text)
        quest_a.write_text(a_text.replace(block, "").replace('requires_flags: ["relic_found"]', "requires_flags: []")
                           .replace("world_flag.relic_found", "world_flag.relic_shown"), encoding="utf-8")
        b_text = originals[2].decode("utf-8")
        quest_b.write_text(b_text.replace("zone-a/relic_found", "relic_found").replace(
            "flag_rules:\n", 'flag_rules:\n  relic_found:\n    requires_flags: []\n    trigger: "玩家在望潮集找到銅盤"\n'),
            encoding="utf-8")
        zone_b, lock_b = self.load("zone-b")
        b = self.session(zone_b, [])
        game = SaveGame(root)
        warnings = game.resume(b, lock_b, accept_pack_change=True)
        self.assertIn("shared flag zone-a/relic_found is no longer shared: it is dropped", warnings)
        self.assertEqual(b.world.shared_flags, set())
        game.write(b, lock_b)
        self.assertEqual(read_save(self.base / "save")["shared_flags"], [])
        for path, data in zip((manifest, quest_a, quest_b), originals):
            path.write_bytes(data)
        zone_a, lock_a = self.load("zone-a")
        a = self.session(zone_a, [])
        game2 = SaveGame(root)
        self.assertEqual(game2.resume(a, lock_a), ["shared flag zone-a/relic_found is now shared: it is added"])
        self.assertEqual(a.world.shared_flags, {"zone-a/relic_found"})
        self.assertEqual(a.world.flags, {"relic_found"})
        game2.write(a, lock_a)
        self.assertEqual(read_save(self.base / "save")["shared_flags"], ["zone-a/relic_found"])


class SaveLockTests(TwoZoneCase):
    """RFC-0002 §2.6: one single-player save has one writer at a time (the save directory's lock, `SAVE_LOCK`), held
    from the resume or the new save until the session ends (`SaveRoot.close`)."""

    LOOK = [plan("四處看看", []), scene("海風吹過堤面，遠處傳來水聲。", [])]

    def test_a_second_process_cannot_resume_a_save_in_use_and_the_first_writes_on(self):
        earlier = self.open_save()
        self.play_relic(earlier)
        earlier.close()                             # a session that ended: the lock is anyone's
        root = self.open_save()
        zone_a, lock_a = self.load("zone-a")
        code = ("import sys\n"
                "from theseed.fs import SaveRoot\n"
                "from theseed.session.save import SAVE_LOCK\n"
                "r = SaveRoot.open(sys.argv[1])\n"
                "r.hold_lock(SAVE_LOCK)\n"
                "print('locked', flush=True)\n"
                "sys.stdin.readline()\n"
                "r.release_lock(SAVE_LOCK)\n"
                "r.close()\n")
        child = subprocess.Popen([sys.executable, "-B", "-c", code, str(self.base / "save")],
                                 stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True,
                                 env={**os.environ, "PYTHONPATH": os.pathsep.join(SOURCES),
                                      "PYTHONDONTWRITEBYTECODE": "1"})
        try:
            self.assertEqual(child.stdout.readline().strip(), "locked")
            with mock.patch("theseed.session.save.LOCK_WAIT", 0.2):
                with self.assertRaises(SaveError) as caught:
                    SaveGame(root).resume(self.session(zone_a, []), lock_a)
            self.assertIn("in use", str(caught.exception))
        finally:
            child.stdin.write("\n")
            child.stdin.flush()
            child.wait(timeout=10)
        first = self.session(zone_a, self.LOOK)
        game = SaveGame(root)
        game.resume(first, lock_a)                 # the other process is gone: the lock is given
        self.assertEqual(first.act("四處看看。").status, "committed")
        game.write(first, lock_a)
        self.assertEqual(read_save(self.base / "save")["zones"]["zone-a"]["turn"], 2)

    def test_a_new_save_session_holds_its_lock_too(self):
        first_root = SaveRoot.open(self.base / "fresh", create=True)
        self.addCleanup(first_root.close)
        zone_a, lock_a = self.load("zone-a")
        SaveGame(first_root).start(self.session(zone_a, []))
        second_root = SaveRoot.open(self.base / "fresh")
        self.addCleanup(second_root.close)
        with mock.patch("theseed.session.save.LOCK_WAIT", 0.05):
            with self.assertRaises(SaveError) as caught:
                SaveGame(second_root).start(self.session(zone_a, []))
        self.assertIn("in use", str(caught.exception))


class StubChat:
    """A local chat-completions endpoint answering from a script, in order."""

    def __init__(self, case: unittest.TestCase, replies: list):
        self.replies, self.requests = [json.dumps(r, ensure_ascii=False) for r in replies], []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                request = json.loads(body)
                stub.requests.append(request)
                data = json.dumps({"choices": [{"message": {"content": stub.replies.pop(0) if stub.replies
                                                             else "{}"}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.close)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class PlayCommandV2Tests(TwoZoneCase):
    def seed(self, *args: str) -> tuple[int, str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("SEED_LLM_")}
        # the output is read as UTF-8 whatever encoding the environment would give the child (cp1252 cannot print ✓)
        env.update({"PYTHONPATH": os.pathsep.join(SOURCES), "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8"})
        done = subprocess.run([sys.executable, "-B", "-c", SEED, *args], capture_output=True, encoding="utf-8",
                              timeout=120, cwd=str(self.base), env=env)
        return done.returncode, done.stdout, done.stderr

    def script(self, *lines: str) -> Path:
        path = self.base / "actions.txt"
        path.write_text("\n".join(lines) + "\n", encoding="utf-8")
        return path

    def test_play_remembers_the_zone_and_no_zone_continues_from_current_zone(self):
        save = self.base / "save"
        # zone-a: the opening turn establishes the shared flag
        stub = StubChat(self, FIND_RELIC)
        code, out, err = self.seed("play", str(self.zone_a_dir), "--pack-root", str(self.pack), "--base-url",
                                   stub.url, "--model", "m", "--script", str(self.script()), "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        data = read_save(save)
        self.assertEqual((data["current_zone"], data["shared_flags"]), ("zone-a", ["zone-a/relic_found"]))

        # no zone given: continues in zone-a from current_zone
        stub = StubChat(self, SHOW_RELIC)
        code, out, err = self.seed("play", "--pack-root", str(self.pack), "--base-url", stub.url, "--model", "m",
                                   "--script", str(self.script("把銅盤拿給船家看。")), "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("（讀取存檔：已進行 1 回合", out)
        data = read_save(save)
        self.assertEqual((data["current_zone"], data["zones"]["zone-a"]["world"]["flags"]),
                         ("zone-a", ["relic_found", "relic_shown"]))

        # zone-b is entered in the same save: the shared flag carries over and its dependent flag is established
        stub = StubChat(self, DELIVER_MESSAGE)
        code, out, err = self.seed("play", str(self.zone_b_dir), "--pack-root", str(self.pack), "--base-url",
                                   stub.url, "--model", "m", "--script", str(self.script("把銅盤對上潮時石。")),
                                   "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        data = read_save(save)
        self.assertEqual((data["current_zone"], data["zones"]["zone-b"]["world"]["flags"]),
                         ("zone-b", ["tide_message_delivered"]))
        self.assertEqual(sorted(data["zones"]), ["zone-a", "zone-b"])

        # now no zone continues in zone-b
        code, out, err = self.seed("play", "--pack-root", str(self.pack), "--base-url", StubChat(self, []).url,
                                   "--model", "m", "--script", str(self.script()), "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        self.assertIn("望潮集", out)

    def test_no_zone_of_a_pack_with_shared_flags_is_played_while_another_fails(self):
        """RFC-0002 §2.4: begun or resumed, with a save or without one, and previewed: refused with the zone and its
        first error, before a model is asked and before a save directory is made or changed."""
        save = self.base / "save"
        stub = StubChat(self, FIND_RELIC)
        common = ("--pack-root", str(self.pack), "--base-url", stub.url, "--model", "m")
        code, out, err = self.seed("play", str(self.zone_a_dir), *common, "--script", str(self.script()), "--save",
                                   str(save))
        self.assertEqual((code, err), (0, ""), out)
        before = save_files(save)
        why = PackLoadedWholeTests.break_zone_b(self)
        refused = ("the zone cannot be played: the world pack declares shared_flags, so every zone of it must load: "
                   f"zone zone-b does not match the Seed formats: {why}\n")
        script = ("--script", str(self.script()))
        for args in ((*script, "--save", str(save)), (*script, "--save", str(save), "--accept-pack-change"),
                     (*script, "--save", str(self.base / "new")), script):
            with self.subTest(args=args):
                self.assertEqual(self.seed("play", str(self.zone_a_dir), *common, *args), (2, "", refused))
        self.assertEqual(self.seed("preview", str(self.zone_a_dir), "--pack-root", str(self.pack)), (2, "", refused))
        self.assertEqual(save_files(save), before)
        self.assertFalse((self.base / "new").exists())
        # the same pack without shared flags: zone-b's errors are zone-b's
        self.share_nothing()
        code, out, err = self.seed("play", str(self.zone_a_dir), "--pack-root", str(self.pack), "--base-url",
                                   StubChat(self, FIND_RELIC).url, "--model", "m", *script, "--save",
                                   str(self.base / "new"))
        self.assertEqual((code, err), (0, ""), out)

    def test_an_analysis_that_passed_its_budget_is_said(self):
        """With shared flags the pack must pass its checks as a whole, and whether it does is not known: not played. Without
        them it is the zone's own warning, on stderr, once, and play goes on."""
        from theseed.cli import main
        spent = lambda: ValidationLimits(max_graph_steps=5)                              # noqa: E731
        pair = "  relic_found:\n    requires_flags: []\n    excludes_flags: [\"relic_seen\"]\n"
        for shared, budget, said in ((True, "theseed.world.pack.ValidationLimits", ""),
                                     (False, "theseed.cli.runtime.ValidationLimits", "this zone's flag graph")):
            with self.subTest(shared=shared):
                if not shared:
                    self.share_nothing()
                    self.edit(self.zone_a_dir / "quests" / "quest-lighthouse.md",
                              ("  relic_found:\n    requires_flags: []\n", "  relic_seen: {}\n" + pair))
                out, err = io.StringIO(), io.StringIO()
                with mock.patch(budget, spent), contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                    code = main(["play", str(self.zone_a_dir), "--pack-root", str(self.pack), "--base-url",
                                 StubChat(self, FIND_RELIC).url, "--model", "m", "--script", str(self.script()),
                                 "--save", str(self.base / f"save-{shared}")])
                if shared:
                    self.assertEqual((code, out.getvalue()), (2, ""), err.getvalue())
                    self.assertIn("zones/zone-b: the flag-prerequisite analysis needs more than 5 steps", err.getvalue())
                    continue
                self.assertEqual(code, 0, err.getvalue())
                self.assertEqual(err.getvalue().count("warning: "), 1, err.getvalue())
                self.assertIn("warning: the flag-prerequisite analysis needs more than 5 steps: " + said, err.getvalue())
                self.assertIn("銅盤", out.getvalue())

    def test_a_zone_is_required_when_the_save_holds_no_current_zone(self):
        code, out, err = self.seed("play", "--pack-root", str(self.pack), "--base-url", "http://127.0.0.1:9/v1",
                                   "--model", "m", "--save", str(self.base / "nothing"))
        self.assertEqual(code, 2)
        self.assertIn("--zone was not given", err)

    def test_a_bad_cross_zone_reference_fails_seed_audit_strict(self):
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        quest.write_text(quest.read_text(encoding="utf-8").replace("zone-a/relic_found", "zone-x/relic_found"),
                         encoding="utf-8")
        code, out, err = self.seed("audit", str(self.pack), "--strict")
        self.assertEqual(code, 1, out + err)
        self.assertIn("zone-x", out)
        self.assertIn("shared flags", out)

    def test_a_pack_root_above_the_pack_still_locks_the_manifest_for_a_zone_entered_first(self):
        """`--pack-root` one directory above the pack: the manifest is `pack/world-pack.yaml` in the lock, and the
        top-level lock used to keep only a key spelled exactly `world-pack.yaml`, so it was empty and zone-b, entered
        for the first time after the manifest changed, played on without asking."""
        save = self.base / "save"
        code, out, err = self.seed("play", str(self.zone_a_dir), "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, FIND_RELIC).url, "--model", "m", "--script", str(self.script()),
                                   "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        data = read_save(save)
        self.assertEqual(list(data["pack"]["files"]), ["pack/world-pack.yaml"])
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        look = [plan("四處看看", []), scene("潮水拍著石堤。", [])]
        code, out, err = self.seed("play", str(self.zone_b_dir), "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, look).url, "--model", "m", "--script", str(self.script()),
                                   "--save", str(save))
        self.assertEqual(code, 2, out + err)
        self.assertIn("changed: pack/world-pack.yaml", err)
        code, out, err = self.seed("play", str(self.zone_b_dir), "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, look).url, "--model", "m", "--script", str(self.script()),
                                   "--save", str(save), "--accept-pack-change")
        self.assertEqual(code, 0, out + err)

    def test_no_zone_continues_in_the_pack_the_save_was_played_with_below_a_root_above_two_packs(self):
        """`--pack-root` above two packs that both hold a zone-a: without `--zone` the command counted both and stopped
        (exit 2), though the save's lock names the manifest it was played with."""
        shutil.copytree(FIXTURE, self.base / "other", ignore=shutil.ignore_patterns("__pycache__"))
        save = self.base / "save"
        code, out, err = self.seed("play", str(self.zone_a_dir), "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, FIND_RELIC).url, "--model", "m", "--script", str(self.script()),
                                   "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        self.assertEqual(list(read_save(save)["pack"]["files"]),
                         ["pack/world-pack.yaml"])
        from theseed.cli.runtime import saved_place, zone_dirs_by_id
        self.assertEqual(saved_place(save), ("zone-a", "pack/world-pack.yaml"))
        self.assertEqual(len(zone_dirs_by_id(self.base, "zone-a")), 2)
        self.assertEqual(zone_dirs_by_id(self.base, "zone-a", "pack/world-pack.yaml"), [self.zone_a_dir])
        code, out, err = self.seed("play", "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, SHOW_RELIC).url, "--model", "m", "--script",
                                   str(self.script("把銅盤拿給船家看。")), "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        data = read_save(save)
        self.assertEqual(data["zones"]["zone-a"]["world"]["flags"], ["relic_found", "relic_shown"])
        # the root moved onto the pack itself: the manifest path of the save is no longer below it, every zone counts
        self.assertEqual(zone_dirs_by_id(self.pack, "zone-a", "pack/world-pack.yaml"), [self.zone_a_dir])


class ManifestPathTests(TwoZoneCase):
    def load_above(self, zone: str):
        """The zone loaded with the pack root one directory above the pack."""
        with PackRoot.open(self.base) as root:
            root.record_reads()
            loaded = load_zone_at(self.pack / "zones" / zone, root)
            return loaded, pack_lock(root.reads)

    def test_the_manifest_is_the_one_the_load_read_wherever_the_root_was(self):
        _zone, lock = self.load_above("zone-a")
        self.assertEqual(manifest_of(lock), "pack/world-pack.yaml")
        self.assertEqual(list(top_pack_lock(lock)["files"]), ["pack/world-pack.yaml"])
        self.assertNotIn("pack/world-pack.yaml", zone_pack_lock(lock)["files"])
        digest = "sha256:" + "0" * 64
        # a file named world-pack.yaml inside the zone is not the manifest; a lock without the manifest has none
        inside = {"files": {"world-pack.yaml": digest, "zones/zone-a/quests/world-pack.yaml": digest,
                            "zones/zone-a/environment.yaml": digest}}
        self.assertEqual(manifest_of(inside), "world-pack.yaml")
        self.assertIsNone(manifest_of({"files": {"zones/zone-a/quests/world-pack.yaml": digest,
                                                 "zones/zone-a/environment.yaml": digest}}))

    def test_a_zone_entered_first_is_held_to_the_manifest_under_a_root_above_the_pack(self):
        root = self.open_save()
        zone_a, lock_a = self.load_above("zone-a")
        s = self.session(zone_a, FIND_RELIC)
        self.assertEqual(s.act("翻找木箱。").status, "committed")
        first_write(SaveGame(root), s, lock_a)
        manifest = self.pack / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8") + "\n# changed\n", encoding="utf-8")
        zone_b, lock_b = self.load_above("zone-b")
        with self.assertRaises(PackChanged) as caught:
            SaveGame(root).resume(self.session(zone_b, []), lock_b)
        self.assertEqual(caught.exception.changes, ["changed: pack/world-pack.yaml"])
        self.assertTrue(SaveGame(root).resume(self.session(zone_b, []), lock_b, accept_pack_change=True))

    def test_a_top_level_lock_holds_one_manifest_and_nothing_else(self):
        root = self.open_save()
        self.play_relic(root)
        path = self.base / "save" / "world.json"
        data = read_save(path.parent)
        digest = data["pack"]["files"]["world-pack.yaml"]
        for files, ok in (({"pack/world-pack.yaml": digest}, True), ({}, True),
                          ({"zones/zone-a/README.md": digest}, False),
                          ({"world-pack.yaml": digest, "pack/world-pack.yaml": digest}, False)):
            with self.subTest(files=files):
                put_save(path.parent, None, raw=json.dumps({**data, "pack": {"files": files}}).encode("utf-8"))
                if ok:
                    SaveGame(root).read()
                else:
                    with self.assertRaises(SaveError):
                        SaveGame(root).read()


TOLL_BELL = [plan("敲響潮時石旁的潮鐘", [], ["tide_bell_tolled"]), scene("潮鐘響了一聲，海面像被誰撫平了一瞬。", [])]


class PlayWorldLayerTests(unittest.TestCase):
    """`seed play --save` checks the world layer of the whole pack: on the shared-world example, where zone-b's world
    flag `tide_bell_tolled` excludes `zone-a/relic_found`, the bell tolled in zone-b and then the relic in zone-a
    commits the bell only, and the save imports as a shared world (both used to commit, and the import refused it)."""

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-v2-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.pack = self.base / "pack"
        shutil.copytree(HERE / "fixtures" / "shared_world", self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        self.zone_a_dir = self.pack / "zones" / "zone-a"
        self.zone_b_dir = self.pack / "zones" / "zone-b"
        quest = self.zone_b_dir / "quests" / "quest-tide.md"
        text = quest.read_text(encoding="utf-8")
        old = '  tide_bell_tolled:\n    scope: "world"\n    requires_flags: []\n'
        self.assertIn(old, text)
        quest.write_text(text.replace(old, old + '    excludes_flags: ["zone-a/relic_found"]\n'), encoding="utf-8")

    seed = PlayCommandV2Tests.seed
    script = PlayCommandV2Tests.script

    def test_the_bell_in_one_zone_and_then_the_relic_in_the_other_commits_the_bell_only(self):
        from theseed.session.shared import SharedWorld
        from theseed.world import zones_of_pack
        save = self.base / "save"
        code, out, err = self.seed("play", str(self.zone_b_dir), "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, TOLL_BELL).url, "--model", "m", "--script",
                                   str(self.script("我敲響潮鐘。")), "--save", str(save))
        self.assertEqual((code, err), (0, ""), out)
        code, out, err = self.seed("play", str(self.zone_a_dir), "--pack-root", str(self.base), "--base-url",
                                   StubChat(self, FIND_RELIC + FIND_RELIC).url, "--model", "m", "--script",
                                   str(self.script("我翻找木箱。")), "--save", str(save))
        self.assertEqual(code, 0, err)
        self.assertIn("relic_found（條件不符）", out)
        data = read_save(save)
        self.assertEqual((data["shared_flags"], data["zones"]["zone-b"]["world"]["flags"]), ([], ["tide_bell_tolled"]))
        self.assertEqual(data["zones"]["zone-a"]["world"]["flags"], [])
        zones, lock = zones_of_pack(self.pack)
        SharedWorld.import_save(zones, save, self.base / "shared", player_id="alice", memory=False).close()


if __name__ == "__main__":
    unittest.main()
