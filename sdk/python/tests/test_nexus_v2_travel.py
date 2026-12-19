#!/usr/bin/env python3
"""Seed Nexus v2: an avatar away from home is locked there, and what it learned away comes home with it.

    python sdk/python/tests/test_nexus_v2_travel.py

- Away: a signed export from the avatar's home marks it away (`is_away`); the home refuses to export it again
  (`ExportRefused`, reason `away`) until its snapshot is restored there or the operator releases it (`release_avatar`,
  `seed nexus release`), which gives that snapshot up for good.
- Progress: restored at home, each native skill takes max(its sealed value, the value its domain is carried back at,
  times the home profile's ratio, rounded half up, at most the cap); a domain marked `returns: false`, a domain
  suspended at home or carried back suspended keeps its sealed value; the report lists the snapshot, the converted and
  the adopted value of each.

The tests need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import copy
import errno
import json
import shutil
import sys
import tempfile
import threading
import unittest
from datetime import timedelta
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

sys.dont_write_bytecode = True

import yaml  # noqa: E402

from test_nexus_v2 import EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, PROFILES, TOWER, Keys, export, seed  # noqa: E402
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from theseed.nexus import (ExportRefused, MemoryLedger, NexusError, World, away_status, export_avatar,  # noqa: E402
                           generate_key, import_avatar, is_away, load_domains, parse_trust_list, release_avatar,
                           returned_value)
from theseed.nexus.profiles import parse_profile  # noqa: E402


def winged(**change) -> World:
    """The fantasy world with its profile changed: `returns_false` (domains), `cap`."""
    doc = yaml.safe_load((PROFILES / "winged_fantasy_realm.yaml").read_text(encoding="utf-8"))
    for domain in change.get("returns_false", ()):
        doc["skills"]["map"][domain]["returns"] = False
    if "cap" in change:
        doc["skills"]["cap"] = change["cap"]
    return World("winged-realm", parse_profile(doc, "winged_fantasy_realm", load_domains(PROFILES)))


@NEEDS_SIGNING
class AwayTests(unittest.TestCase):
    """Decision 7: an avatar that left home is away until it comes back or is released."""

    def setUp(self):
        self.keys = Keys()
        self.home = MemoryLedger()                     # the fantasy world's ledger

    def leave(self, character=MAGE, at=NOW):
        return export(character, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=at)

    def come_back(self, out, at=NOW, **options):
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=at)
        back = export(visiting.character, MIST, self.keys.mist, FANTASY, now=at, **options)
        return back

    def test_a_signed_export_from_home_makes_the_avatar_away_and_a_second_is_refused(self):
        self.assertFalse(is_away(self.home, "sylph_07"))
        out = self.leave()
        status = away_status(self.home, "sylph_07")
        self.assertEqual((status["snapshot_id"], status["target_world"], status["exported_packet_id"]),
                         (out["home"]["snapshot_id"], "mistweir-example", out["packet_id"]))
        before = list(self.home.entries)
        with self.assertRaises(ExportRefused) as caught:
            self.leave(at=NOW + timedelta(minutes=1))
        self.assertEqual(caught.exception.reason, "away")
        self.assertIn("seed nexus release", str(caught.exception))
        self.assertEqual(self.home.entries, before)                          # nothing recorded
        with self.assertRaises(ExportRefused):                                 # unsigned, with the ledger: refused too
            export_avatar(MAGE, FANTASY, None, target_world="mistweir-example", ledger=self.home, now=NOW,
                          unsigned=True)

    def test_the_restore_at_home_ends_it(self):
        out = self.leave()
        result = import_avatar(self.come_back(out), FANTASY, self.keys.trust, self.home, now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertFalse(is_away(self.home, "sylph_07"))
        self.leave(at=NOW + timedelta(minutes=1))                             # it may leave again
        self.assertTrue(is_away(self.home, "sylph_07"))

    def test_a_return_that_restores_nothing_does_not_end_it(self):
        out = self.leave()
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        unsigned = export_avatar(visiting.character, MIST, None, target_world="winged-realm", now=NOW, unsigned=True)
        result = import_avatar(unsigned, FANTASY, self.keys.trust, self.home, allow_unsigned=True, now=NOW)
        self.assertFalse(result.report["returned_home"])
        self.assertTrue(is_away(self.home, "sylph_07"))

    def test_release_gives_the_snapshot_up_and_lets_it_leave_again(self):
        out = self.leave()
        entry = release_avatar(self.home, "sylph_07", now=NOW + timedelta(minutes=1))
        self.assertEqual((entry["event"], entry["snapshot_id"]), ("home_released", out["home"]["snapshot_id"]))
        self.assertFalse(is_away(self.home, "sylph_07"))
        result = import_avatar(self.come_back(out), FANTASY, self.keys.trust, self.home, now=NOW + timedelta(minutes=2))
        self.assertFalse(result.report["returned_home"])
        self.assertIn("released by this world's operator", result.report["home"])
        with self.assertRaises(NexusError):
            release_avatar(self.home, "sylph_07", now=NOW)                      # not away: nothing to release
        self.leave(at=NOW + timedelta(minutes=3))
        with self.home.transaction():
            self.home.prune(NOW + timedelta(days=400))
        self.assertIn(entry, self.home.entries)                                  # a release is kept for good

    def test_two_exports_at_once_leave_once(self):
        outcomes: list[str] = []
        start = threading.Barrier(6)

        def leave():
            start.wait()
            try:
                self.leave()
                outcomes.append("left")
            except ExportRefused as exc:
                outcomes.append(exc.reason)
        threads = [threading.Thread(target=leave) for _ in range(6)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), ["away"] * 5 + ["left"])
        self.assertEqual(len([e for e in self.home.entries if e.get("event") == "home_sealed"]), 1)

    def test_an_avatar_away_from_another_world_is_not_away_here(self):
        out = self.leave()
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        mist_ledger = MemoryLedger()
        export(visiting.character, MIST, self.keys.mist, FANTASY, ledger=mist_ledger)     # not its home: no seal
        export(visiting.character, MIST, self.keys.mist, FANTASY, ledger=mist_ledger)     # nor a lock
        self.assertEqual(mist_ledger.entries, [])


@NEEDS_SIGNING
class AwayCommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        keys = self.tmp / "keys"
        code, _, err = seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                            "--world", "mistweir-example")
        self.assertEqual(code, 0, err)
        self.character = self.tmp / "character.json"
        self.character.write_text(json.dumps(MAGE), encoding="utf-8")
        self.ledger = self.tmp / "ledger"
        self.export_argv = ["nexus", "export", str(self.character), "--pack", str(EXAMPLE), "--key",
                            str(keys / "k1.key"), "--ledger", str(self.ledger), "--target-world", "winged-realm"]

    def status(self) -> dict:
        code, out, err = seed("nexus", "status", "sylph_07", "--ledger", str(self.ledger))
        self.assertEqual(code, 0, err)
        return json.loads(out)

    def test_export_status_release(self):
        self.assertEqual(self.status(), {"avatar_id": "sylph_07", "away": False})
        code, packet, err = seed(*self.export_argv)
        self.assertEqual(code, 0, err)
        status = self.status()
        self.assertTrue(status["away"])
        self.assertEqual(status["snapshot_id"], json.loads(packet)["home"]["snapshot_id"])
        code, out, err = seed(*self.export_argv)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused (away)", err)
        code, out, err = seed("nexus", "release", "sylph_07", "--ledger", str(self.ledger))
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["released"])
        self.assertFalse(self.status()["away"])
        code, out, err = seed("nexus", "release", "sylph_07", "--ledger", str(self.ledger))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not away", err)
        self.assertEqual(seed(*self.export_argv)[0], 0)
        self.assertEqual(seed("nexus", "status", "../x", "--ledger", str(self.ledger))[0], 2)

    def test_an_export_whose_output_fails_says_to_release(self):
        code, err = seed_with(FailingOutput(BrokenPipeError(errno.EPIPE, "Broken pipe")), *self.export_argv)
        self.assertEqual(code, 3, err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("seed nexus release sylph_07", err)
        self.assertTrue(self.status()["away"])


class ReturnedValueTests(unittest.TestCase):
    """Decision 8: the direction and the rounding of what comes back."""

    def test_times_the_home_ratio_rounded_half_up_at_most_the_cap(self):
        self.assertEqual(returned_value(990, 0.95, 1000), 941)          # 940.5 -> 941 (half up)
        self.assertEqual(returned_value(1, 0.5, 1000), 1)                # 0.5 -> 1
        self.assertEqual(returned_value(3, 0.5, 1000), 2)                # 1.5 -> 2
        self.assertEqual(returned_value(999, 0.85, 1000), 849)           # 849.15 -> 849
        self.assertEqual(returned_value(1000, 1.0, 900), 900)            # the cap
        self.assertEqual(returned_value(0, 0.9, 1000), 0)
        for carried in range(0, 1001, 7):                                 # never more than was carried: no inflation
            self.assertLessEqual(returned_value(carried, 0.95, 1000), carried)

    def test_returns_is_true_or_false(self):
        from theseed.nexus import ProfileError
        doc = yaml.safe_load((PROFILES / "winged_fantasy_realm.yaml").read_text(encoding="utf-8"))
        for value in ("no", 0, None, [], "false"):
            doc["skills"]["map"]["one_handed_sword"]["returns"] = value
            with self.subTest(value=value), self.assertRaises(ProfileError):
                parse_profile(doc, "winged_fantasy_realm", load_domains(PROFILES))
        doc["skills"]["map"]["one_handed_sword"]["returns"] = True
        self.assertTrue(parse_profile(doc, "winged_fantasy_realm", load_domains(PROFILES)).returns("one_handed_sword"))


@NEEDS_SIGNING
class ProgressTests(unittest.TestCase):
    """Decision 8: what an avatar learned away is taken back where its home profile allows."""

    def setUp(self):
        self.keys = Keys()

    def trip(self, home_world: World, train=None):
        """MAGE leaves `home_world` (the fantasy world, maybe with another profile) for the example world, trains there
        (`train` changes its skills there), and comes back: the import at home."""
        home = MemoryLedger()
        out = export(MAGE, home_world, self.keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        trained = copy.deepcopy(visiting.character)
        if train:
            trained["skills"].update(train)
        back = export(trained, MIST, self.keys.mist, home_world)
        result = import_avatar(back, home_world, self.keys.trust, home, now=NOW)
        self.assertTrue(result.report["returned_home"])
        return result

    def test_progress_comes_home_and_the_report_lists_every_skill(self):
        result = self.trip(FANTASY, train={"one_handed_sword": 990})
        self.assertEqual(result.character["skills"], {"elemental_magic": 810, "glide": 500, "melee_blade": 941,
                                                      "wind_navigation": 640})
        rows = result.report["returned"]["skills"]
        self.assertEqual(rows["melee_blade"], {"domain": "one_handed_sword", "snapshot": 700, "converted": 941,
                                               "adopted": 941})
        self.assertEqual({k: rows["wind_navigation"][k] for k in ("snapshot", "converted", "adopted")},
                         {"snapshot": 640, "converted": 544, "adopted": 640})          # less than it left with
        self.assertEqual((rows["glide"]["converted"], rows["glide"]["adopted"]), (None, 500))
        self.assertIn("no canonical domain", rows["glide"]["note"])
        self.assertEqual((rows["elemental_magic"]["converted"], rows["elemental_magic"]["adopted"]), (None, 810))
        self.assertIn("not carried back active", rows["elemental_magic"]["note"])     # suspended away: no growth
        self.assertEqual(sorted(rows), sorted(MAGE["skills"]))

    def test_no_progress_restores_the_snapshot_as_it_was(self):
        self.assertEqual(self.trip(FANTASY).character["skills"], MAGE["skills"])

    def test_a_domain_marked_returns_false_keeps_its_sealed_value(self):
        world = winged(returns_false=["one_handed_sword"])
        result = self.trip(world, train={"one_handed_sword": 1000})
        self.assertEqual(result.character["skills"]["melee_blade"], 700)
        row = result.report["returned"]["skills"]["melee_blade"]
        self.assertEqual((row["converted"], row["adopted"]), (None, 700))
        self.assertIn("returns: false", row["note"])
        self.assertFalse(world.profile.returns("one_handed_sword"))
        self.assertTrue(world.profile.returns("tracking_scouting"))                    # the default

    def test_the_cap_bounds_what_comes_back_never_the_sealed_value(self):
        world = winged(cap=900)
        result = self.trip(world, train={"one_handed_sword": 1000})
        self.assertEqual(result.report["returned"]["skills"]["melee_blade"]["converted"], 900)
        self.assertEqual(result.character["skills"]["melee_blade"], 900)
        strong = {**MAGE, "skills": {**MAGE["skills"], "melee_blade": 950}}
        home = MemoryLedger()
        out = export(strong, world, self.keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        back = export({**visiting.character, "skills": {**visiting.character["skills"], "one_handed_sword": 1000}},
                      MIST, self.keys.mist, world)
        result = import_avatar(back, world, self.keys.trust, home, now=NOW)
        self.assertEqual(result.character["skills"]["melee_blade"], 950)              # above the cap, kept

    def test_a_domain_suspended_at_home_does_not_grow_away(self):
        key = generate_key("st-main", "k1")
        trust = parse_trust_list({"nexus_trust": 1, "keys": [key.trust_entry(["steel-tower"]),
                                                            self.keys.fantasy.trust_entry(["winged-realm"])]})
        knight = {**MAGE, "skills": {"one_handed_sword": 900}, "suspended_skills": {"elemental_magic": 640}}
        home = MemoryLedger()
        out = export(knight, TOWER, key, FANTASY, ledger=home)
        visiting = import_avatar(out, FANTASY, trust, MemoryLedger(), now=NOW)
        self.assertEqual(visiting.character["skills"]["elemental_magic"], 640)        # wakes in a world of magic
        trained = copy.deepcopy(visiting.character)
        trained["skills"]["elemental_magic"] = 900
        result = import_avatar(export(trained, FANTASY, self.keys.fantasy, TOWER), TOWER, trust, home, now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertEqual(result.character["suspended_skills"], {"elemental_magic": 640})
        self.assertEqual(result.report["returned"]["suspended"]["elemental_magic"],
                         {"snapshot": 640, "adopted": 640, "note": "suspended at home: restored as sealed"})
        self.assertEqual(result.report["returned"]["not_taken"], {"elemental_magic": 900})
        self.assertEqual(result.character["skills"], {"one_handed_sword": 900})        # 855 back: less, not taken

    def test_nothing_comes_back_unless_the_snapshot_is_restored(self):
        home = MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        back = export({**visiting.character, "skills": {**visiting.character["skills"], "one_handed_sword": 990}},
                      MIST, self.keys.mist, FANTASY)
        elsewhere = import_avatar(back, FANTASY, self.keys.trust, MemoryLedger(), now=NOW)  # not this ledger's seal
        self.assertFalse(elsewhere.report["returned_home"])
        self.assertNotIn("returned", elsewhere.report)
        self.assertEqual(elsewhere.character["skills"]["melee_blade"], 941)            # converted, as anywhere


if __name__ == "__main__":
    unittest.main()
