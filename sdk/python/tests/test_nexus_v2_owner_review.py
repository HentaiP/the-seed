#!/usr/bin/env python3
"""Seed Nexus v2, the maintainer's review of the pull request: the edges it found.

    python sdk/python/tests/test_nexus_v2_owner_review.py

1. A trust list whose `keys` is missing or not a list (false, {}, "", 0, null) is refused (`NexusTrustError`, saying
   what the format is), not read as an empty list; `keys: []` is still a trust list that trusts no key.
2. (server/seed-server/tests/test_server.py) `/health` checks the conversion profile as `seed audit --strict` does.
3. A domain the profile suspends keeps no local name by `default_ratio`: `local_for` and `domain_of` give none for it,
   so `export_avatar` never sends a local skill of that name as the domain, active, in place of the suspended value
   the avatar holds. Coming home, a native skill whose domain is suspended there is restored as sealed, and that
   domain is not also listed in `not_taken`.
4. `expires_in` under one second is refused before anything is made (the packet's times are whole seconds), on the
   command line too; a v1 packet with more titles than a packet carries fails `verify` as it fails `import`; the
   package's example and the command line's help name what is there.
"""

from __future__ import annotations

import contextlib
import copy
import dataclasses
import io
import json
import shutil
import sys
import tempfile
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

from test_nexus_v2 import EXAMPLE, FANTASY, MAGE, MIST, NOW, SIGNING, Keys, export, seed  # noqa: E402
from theseed import nexus  # noqa: E402
from theseed.nexus import (ImportRefused, MemoryLedger, NexusError, World, import_avatar, parse_trust_list,  # noqa: E402
                           verify_packet)
from theseed.nexus import convert as legacy  # noqa: E402
from theseed.nexus import exchange  # noqa: E402
from theseed.nexus.rules import MAX_TITLES  # noqa: E402
from theseed.nexus.trust import NexusTrustError  # noqa: E402

MISSING = object()


# ============================================================================================ 1. the trust list's keys

class TrustKeysTests(unittest.TestCase):
    def test_keys_that_are_missing_or_not_a_list_are_refused(self):
        for value in (MISSING, None, False, {}, "", 0, 0.0, "keys", {"a": 1}, True, 1):
            with self.subTest(keys=value):
                data = {"nexus_trust": 1} if value is MISSING else {"nexus_trust": 1, "keys": value}
                with self.assertRaises(NexusTrustError) as caught:
                    parse_trust_list(data)
                self.assertIn("keys must be a list", str(caught.exception))

    def test_an_empty_list_is_still_a_trust_list(self):
        self.assertEqual(parse_trust_list({"nexus_trust": 1, "keys": []}).keys, {})

    def test_a_trust_file_without_keys_is_refused_on_the_command_line(self):
        tmp = Path(tempfile.mkdtemp(prefix="nexus-owner-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "trust.yaml").write_text("nexus_trust: 1\nkeys:\n", encoding="utf-8")
        packet = export(MAGE, FANTASY, None, MIST, unsigned=True)
        (tmp / "packet.json").write_text(json.dumps(packet), encoding="utf-8")
        code, out, err = seed("nexus", "verify", str(tmp / "packet.json"), "--trust", str(tmp / "trust.yaml"))
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertIn("keys must be a list", err)
        self.assertNotIn("Traceback", err)


# ================================================================================== 3. domains a profile suspends

class SuspendedDomainTests(unittest.TestCase):
    def test_a_suspended_domain_keeps_no_local_name_by_default_ratio(self):
        profile = MIST.profile                                 # standard_melee_v1: magic and firearms suspended
        self.assertEqual(profile.default_ratio, 0.85)
        for domain in ("elemental_magic", "healing_magic", "enchantment", "firearms"):
            with self.subTest(domain=domain):
                self.assertTrue(profile.suspends(domain))
                self.assertIsNone(profile.local_for(domain))
                self.assertIsNone(profile.domain_of(domain))
        self.assertEqual(profile.local_for("archery"), ("archery", 0.85))         # what it does not suspend: as before
        self.assertEqual(profile.domain_of("archery"), "archery")
        self.assertEqual(profile.local_for("one_handed_sword"), ("one_handed_sword", 0.85))

    def test_export_keeps_the_suspended_value_not_a_local_skill_of_that_name(self):
        character = dict(copy.deepcopy(MAGE), skills={"elemental_magic": 300, "archery": 400},
                         suspended_skills={"elemental_magic": 810, "firearms": 200})
        character["skills"]["firearms"] = 50
        packet = export(character, MIST, None, FANTASY, unsigned=True)
        self.assertEqual(packet["skills"], {"archery": 400})
        self.assertEqual(packet["suspended_skills"], {"elemental_magic": 810, "firearms": 200})

    def test_coming_home_a_domain_suspended_there_is_not_also_not_taken(self):
        tower_fantasy = World("winged-realm", FANTASY.profile, magic_none=True)   # the ruleset suspends magic too
        for world, local in ((tower_fantasy, "elemental_magic"), (MIST, "elemental_magic"), (MIST, "firearms")):
            with self.subTest(world=world.world_id, local=local):
                home = {"native_skills": {local: 700, "archery": 100}, "native_suspended": {}}
                view = {"skills": {"elemental_magic": 900, "firearms": 900, "archery": 300},
                        "origin": {"world_id": "elsewhere"}}
                skills, _, report = exchange._restore_home(home, view, world, True)
                self.assertEqual(skills[local], 700)                              # restored as sealed, never grown
                restored = {row["domain"] for row in report["skills"].values()} - {None}
                self.assertEqual(restored & set(report["not_taken"]), set(), report)
                for domain in view["skills"]:                                     # each named once, in one place
                    self.assertTrue((domain in restored) != (domain in report["not_taken"]), (domain, report))

    def test_a_round_trip_home_names_the_suspended_domain_once(self):
        tower_fantasy = dataclasses.replace(FANTASY, magic_none=True)
        result = self._trip(tower_fantasy)
        returned = result.report["returned"]
        self.assertEqual(result.character["skills"]["elemental_magic"], 810)
        self.assertIn("suspended in this world", returned["skills"]["elemental_magic"]["note"])
        self.assertNotIn("elemental_magic", returned["not_taken"])

    def _trip(self, home_world: World):
        """MAGE leaves `home_world` (signed, its snapshot recorded) for a world where magic stays active, and comes
        back with the domain carried active."""
        if not SIGNING:
            self.skipTest("cryptography is not installed")
        keys = Keys()
        home = MemoryLedger()
        away = World("mistweir-example", FANTASY.profile)                          # magic there: it stays active
        out = export(MAGE, home_world, keys.fantasy, away, ledger=home)
        visiting = import_avatar(out, away, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertIn("elemental_magic", visiting.character["skills"])
        back = export(visiting.character, away, keys.mist, home_world)
        self.assertIn("elemental_magic", back["skills"])
        return import_avatar(back, home_world, keys.trust, home, deployment_id="wr-main", now=NOW)


# ================================================================================================ 4. the small things

class LifetimeTests(unittest.TestCase):
    def test_under_a_second_is_refused_before_anything_is_made(self):
        for lifetime in (timedelta(microseconds=1), timedelta(milliseconds=500), timedelta(seconds=0.999999)):
            with self.subTest(lifetime=lifetime):
                ledger = MemoryLedger()
                with self.assertRaises(NexusError) as caught:
                    export(MAGE, FANTASY, None, MIST, ledger=ledger, unsigned=True, expires_in=lifetime)
                self.assertIn("at least 1 second", str(caught.exception))
                self.assertEqual(ledger.entries, [])
        packet = export(MAGE, FANTASY, None, MIST, unsigned=True, expires_in=timedelta(seconds=1))
        self.assertEqual(packet["exported_at"], "2026-12-19T03:00:00Z")
        self.assertEqual(packet["expires_at"], "2026-12-19T03:00:01Z")

    def test_the_command_line_says_so_in_one_line(self):
        tmp = Path(tempfile.mkdtemp(prefix="nexus-owner-"))
        self.addCleanup(shutil.rmtree, tmp, True)
        (tmp / "character.json").write_text(json.dumps(MAGE), encoding="utf-8")
        code, out, err = seed("nexus", "export", str(tmp / "character.json"), "--pack", str(EXAMPLE),
                              "--target-world", "winged-realm", "--unsigned", "--expires-in", "0.0001")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("expires_in must be at least 1 second", err)
        self.assertNotIn("expires_at must come after exported_at", err)


class LegacyTitlesTests(unittest.TestCase):
    def v1_packet(self, titles: int) -> dict:
        avatar = {"avatar_id": "sylph_07", "display_name": "Aeria", "origin_world": "mistweir-example",
                  "height_m": 1.7, "skills": {"one_handed_sword": 500}, "titles": ["Wind Rider"]}
        packet = legacy.convert_avatar(avatar, "winged_fantasy_realm")
        packet["titles"] = [f"Title {i}" for i in range(titles)]
        packet["integrity_hash"] = legacy.compute_integrity_hash(packet)
        return packet

    def test_verify_and_import_agree_on_too_many_titles(self):
        verify_packet(self.v1_packet(MAX_TITLES), None, allow_unsigned=True)
        packet = self.v1_packet(MAX_TITLES + 1)
        with self.assertRaises(ImportRefused) as verified:
            verify_packet(packet, None, allow_unsigned=True)
        self.assertEqual(verified.exception.reason, "invalid")
        self.assertIn(f"at most {MAX_TITLES}", str(verified.exception))
        world = World("winged-realm", FANTASY.profile)
        with self.assertRaises(ImportRefused) as imported:
            import_avatar(packet, world, None, MemoryLedger(), deployment_id="wr-main", allow_unsigned=True, now=NOW)
        self.assertEqual(imported.exception.reason, "invalid")


class DocumentationTests(unittest.TestCase):
    def test_the_package_example_passes_what_export_needs(self):
        example = nexus.__doc__.split("\n\n")[1]
        self.assertIn("export_avatar(", example)
        self.assertIn("target_world=", example)
        self.assertIn("ledger=", example)

    def test_the_help_names_every_subcommand(self):
        from theseed.cli import commands
        top = commands.__doc__.splitlines()
        line = next(text for text in top if "seed nexus keygen" in text)
        for action in ("keygen", "trust-entry", "export", "verify", "import", "status", "release"):
            with self.subTest(action=action):
                self.assertIn(f" {action} ", f"{line} ")
        nexus_parser = commands.build_parser()._subparsers._group_actions[0].choices["nexus"]
        for action in ("keygen", "trust-entry", "export", "verify", "import", "status", "release"):
            with self.subTest(described=action):
                self.assertIn(action, nexus_parser.description)
        out = io.StringIO()
        with contextlib.redirect_stdout(out), self.assertRaises(SystemExit):
            commands.main(["nexus", "--help"])
        self.assertIn("trust-entry", out.getvalue())


if __name__ == "__main__":
    unittest.main(verbosity=2)
