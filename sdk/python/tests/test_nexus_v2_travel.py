#!/usr/bin/env python3
"""Seed Nexus v2: an avatar away from home is locked there.

    python sdk/python/tests/test_nexus_v2_travel.py

- Away: a signed export from the avatar's home marks it away (`is_away`); the home refuses to export it again
  (`ExportRefused`, reason `away`) until its snapshot is restored there or the operator releases it (`release_avatar`,
  `seed nexus release`), which gives that snapshot up for good.

The tests need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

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

from test_nexus_v2 import EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, Keys, export, seed  # noqa: E402
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from theseed.nexus import (ExportRefused, MemoryLedger, NexusError, away_status, export_avatar,  # noqa: E402
                           import_avatar, is_away, release_avatar)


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


if __name__ == "__main__":
    unittest.main()
