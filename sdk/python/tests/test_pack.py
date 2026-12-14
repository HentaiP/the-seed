#!/usr/bin/env python3
"""Offline tests for the theseed.pack API: load_zone, validate_zone and audit, named relative to a pack root.

The formats themselves are covered by kernel/runtime/test_seed_runtime.py; this file covers the package's own calls.

    python sdk/python/tests/test_pack.py
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.core import PackError, ValidationLimits, ValidationResult, Zone  # noqa: E402
from theseed.fs import PackRoot  # noqa: E402
from theseed.pack import audit, load_zone, load_zone_at, validate_zone  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = "zones/zone-001"


class PackTreeCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-pack-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.pack = self.base / "pack"
        shutil.copytree(EXAMPLE, self.pack, ignore=shutil.ignore_patterns("__pycache__"))

    def env(self, extra: str) -> None:
        path = self.pack / ZONE / "environment.yaml"
        path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")


class LoadZoneTests(PackTreeCase):
    def test_a_zone_is_named_relative_to_an_open_root(self):
        with PackRoot.open(self.pack) as root:
            zone = load_zone(root, ZONE)
        self.assertIsInstance(zone, Zone)
        self.assertEqual(zone.errors, [])
        self.assertEqual(sorted(n.id for n in zone.npcs), ["npc-mw-ferry-girl", "npc-mw-lamp-warden"])
        self.assertEqual(zone.path, self.pack / "zones" / "zone-001")

    def test_a_path_is_opened_for_the_one_call_and_gives_the_same_zone_as_the_path_based_call(self):
        zone = load_zone(str(self.pack), ZONE)
        legacy = load_zone_at(self.pack / ZONE, self.pack, ValidationLimits())
        self.assertEqual((zone.name, zone.world, zone.env, [n.id for n in zone.npcs], [q.flags for q in zone.quests]),
                         (legacy.name, legacy.world, legacy.env, [n.id for n in legacy.npcs], [q.flags for q in legacy.quests]))

    def test_a_zone_that_does_not_validate_raises_with_every_error(self):
        self.env("unknown_one: 1\nunknown_two: 2\n")
        with self.assertRaises(PackError) as caught:
            load_zone(self.pack, ZONE)
        self.assertEqual(caught.exception.total, 2)
        self.assertEqual(len(caught.exception.errors), 2)
        self.assertIn("unknown key 'unknown_one'", caught.exception.errors[0])
        self.assertIn("and 1 more", str(caught.exception))


class ValidateZoneTests(PackTreeCase):
    def test_it_never_raises_and_says_why(self):
        self.env("unknown_one: 1\n")
        result = validate_zone(self.pack, ZONE)
        self.assertIsInstance(result, ValidationResult)
        self.assertFalse(result.ok)
        self.assertEqual((result.error_total, result.stopped), (1, False))
        self.assertTrue(validate_zone(EXAMPLE, ZONE).ok)

    def test_a_zone_path_that_cannot_be_used_is_one_error(self):
        os.symlink(self.pack / "zones", self.pack / "linked")
        for rel, needle in (("zones/missing", "zone directory not found"), ("../pack/zones/zone-001", "plain path"),
                            ("/etc", "plain path"), ("linked/zone-001", "symlinked directory")):
            with self.subTest(rel):
                result = validate_zone(self.pack, rel)
                self.assertFalse(result.ok)
                self.assertEqual(len(result.errors), 1)
                self.assertIn(needle, result.errors[0])
        result = validate_zone(self.base / "nowhere", ZONE)
        self.assertIn("cannot be opened", result.errors[0])

    def test_the_default_budgets_are_the_command_lines_and_none_means_none(self):
        path = self.pack / ZONE / "environment.yaml"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("diameter_km: 3.0\n"), 1)
        path.write_text(text.replace("diameter_km: 3.0\n", "diameter_km: " + "1" * 65 + "\n"), encoding="utf-8")
        self.assertIn("a number is longer than 64 characters", validate_zone(self.pack, ZONE).errors[0])
        self.assertTrue(validate_zone(self.pack, ZONE, limits=None).ok)


class AuditTests(PackTreeCase):
    def test_the_whole_pack_and_a_directory_below_it(self):
        report = audit(self.pack, strict=True)
        self.assertEqual((report.code, report.zones, report.failed), (0, 1, 0), report.text)
        below = audit(self.pack, "zones", strict=True)        # the audited directory is the trust boundary
        self.assertEqual((below.code, below.zones), (1, 1))
        self.assertIn("world-pack.yaml: not found", below.text)
        with PackRoot.open(self.pack) as root:
            self.assertEqual(audit(root, strict=True).text, report.text)

    def test_what_cannot_be_audited_is_status_2(self):
        self.assertEqual(audit(self.base / "nowhere").code, 2)
        os.symlink(self.pack / "zones", self.pack / "linked")
        self.assertEqual(audit(self.pack, "linked").code, 2)                 # reached without following the link
        self.assertEqual(audit(self.pack, "zones/missing").code, 2)


if __name__ == "__main__":
    unittest.main()
