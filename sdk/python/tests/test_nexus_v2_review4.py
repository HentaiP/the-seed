#!/usr/bin/env python3
"""Seed Nexus v2, the fourth reviews: what they found.

    python sdk/python/tests/test_nexus_v2_review4.py

Security review 4 (M1, m1-m7) and function review 3 (MAJOR 1-2 and MINOR):
- S-M1 a copy imported as a visitor never seals a home snapshot: it leaves with the block it came with, which is never
  restored, so it never comes back `returned_home` over the avatar the home keeps, and that avatar is never away.
- F-M1 a ledger several deployments share: only the deployment that sealed a snapshot restores it; the other one
  keeps the home block, and the avatar stays away from the first.
- F-M2 an import whose character could not leave again is refused (`unexportable`); a partner's new skill is not
  added past what a packet carries.
- S-m1 an import that could not tell this deployment's id says so (`deployment_checked`).
- S-m2 the protocol says to keep an old key on the trust list until its snapshots are back.
- S-m3 the size message names the departures an operator may move.
- S-m4 a query on a directory that holds no ledger is an error.
- S-m5, F-minor 2 the archive: a cut-off batch never swallows the next one; read errors are NexusErrors.
- S-m6 a record of a kind this version does not know is kept.
- S-m7, F-minor 3 the keygen recovery command quotes its path; too many --world is a bad request (2).
- F-minor 1 a domain carried back suspended is listed in `not_taken`.
- F-minor 4 the documents: a superseded snapshot is refused at home, the CI step name.

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import copy
import dataclasses
import errno
import json
import os
import shlex
import shutil
import sys
import tempfile
import unittest
from datetime import timedelta
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

sys.dont_write_bytecode = True

import yaml  # noqa: E402

from test_nexus_v2 import (EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, PROFILES, REPO, Keys,  # noqa: E402
                           export, seed)
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from theseed.nexus import (ExportRefused, FileLedger, ImportRefused, MemoryLedger, NexusError, World,  # noqa: E402
                           check_character, generate_key, import_avatar, is_away, load_domains, parse_trust_list,
                           release_avatar)
from theseed.nexus import exchange  # noqa: E402
from theseed.nexus.packet import MAX_DOMAINS  # noqa: E402
from theseed.nexus.profiles import parse_profile  # noqa: E402


def fantasy(partners=()) -> World:
    doc = yaml.safe_load((PROFILES / "winged_fantasy_realm.yaml").read_text(encoding="utf-8"))
    return World("winged-realm", parse_profile(doc, "winged_fantasy_realm", load_domains(PROFILES)),
                 partners=frozenset(partners))


def mist(partners=()) -> World:
    return dataclasses.replace(MIST, partners=frozenset(partners))


def seals(ledger: MemoryLedger) -> list[dict]:
    """The `home_sealed` records of a memory ledger, live and archived."""
    return [e for e in [*ledger.entries, *ledger.archived] if e.get("event") == "home_sealed"]


def save_layer(save: dict):
    """A player layer that follows the contract: it overwrites the avatar it keeps only when returned_home."""
    def deliver(result):
        if result.report["returned_home"] or result.character["avatar_id"] not in save:
            save[result.character["avatar_id"]] = result.character
        else:
            save.setdefault("visitors", []).append(result.character)
    return deliver


# =============================================================================================== security review 4

@NEEDS_SIGNING
class VisitorCopyTests(unittest.TestCase):
    """S-M1: release, the late packet imported as a visitor, that copy exported and back: never `returned_home`, the
    950 the home kept stands, and the avatar the home keeps is never marked away."""

    def setUp(self):
        self.keys, self.home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home)
        self.s1 = out["home"]
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        self.late = export(visiting.character, MIST, self.keys.mist, FANTASY)
        release_avatar(self.home, "sylph_07", now=NOW)
        self.save = {"sylph_07": {**MAGE, "skills": {**MAGE["skills"], "melee_blade": 950}}}   # trained since

    def visitor_copy(self):
        result = import_avatar(self.late, FANTASY, self.keys.trust, self.home, now=NOW, as_visitor=True,
                               deliver=save_layer(self.save))
        self.assertTrue(result.report["imported_as_visitor"])
        self.assertIs(result.character["imported_as_visitor"], True)       # the mark
        self.assertEqual(result.character["home"], self.s1)
        return result.character

    def out_and_back(self, character, at=NOW):
        """`character` exported from home to the example world, imported there, and its packet back home."""
        out = export(character, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=at)
        self.assertEqual(out["home"], self.s1)                               # carried, never sealed again
        there = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=at)
        return export(there.character, MIST, self.keys.mist, FANTASY, now=at)

    def test_release_late_as_visitor_out_and_back(self):
        copy_here = self.visitor_copy()
        self.assertEqual(self.save["sylph_07"]["skills"]["melee_blade"], 950)
        back = self.out_and_back(copy_here)
        self.assertEqual(len(seals(self.home)), 1)                           # S1 only: no S2 from the copy
        self.assertFalse(is_away(self.home, "sylph_07"))                     # the kept avatar is not away
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(back, FANTASY, self.keys.trust, self.home, now=NOW, deliver=save_layer(self.save))
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        again = import_avatar(back, FANTASY, self.keys.trust, self.home, now=NOW, as_visitor=True,
                              deliver=save_layer(self.save))
        self.assertFalse(again.report["returned_home"])
        self.assertEqual(self.save["sylph_07"]["skills"]["melee_blade"], 950)
        self.assertFalse(is_away(self.home, "sylph_07"))
        # the avatar the home keeps (no home block) still leaves as itself, with a new snapshot
        own = export(self.save["sylph_07"], FANTASY, self.keys.fantasy, MIST, ledger=self.home)
        self.assertNotEqual(own["home"]["snapshot_id"], self.s1["snapshot_id"])
        self.assertEqual(own["home"]["native_skills"]["melee_blade"], 950)

    def test_without_the_mark_the_ledger_tells(self):
        copy_here = self.visitor_copy()
        del copy_here["imported_as_visitor"]                                 # a save layer that drops what it knows not
        self.out_and_back(copy_here)
        self.assertEqual(len(seals(self.home)), 1)
        self.assertFalse(is_away(self.home, "sylph_07"))

    def test_a_block_restored_since_is_not_sealed_over_either(self):
        keys, home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, keys.trust, MemoryLedger(), now=NOW)
        back = export(visiting.character, MIST, keys.mist, FANTASY)
        self.assertTrue(import_avatar(back, FANTASY, keys.trust, home, now=NOW).report["returned_home"])
        stale = {**MAGE, "home": out["home"]}                                # a character still carrying S1
        again = export(stale, FANTASY, keys.fantasy, MIST, ledger=home)
        self.assertEqual(again["home"], out["home"])
        self.assertFalse(is_away(home, "sylph_07"))

    def test_a_copy_needs_the_ledger_or_its_mark(self):
        copy_here = self.visitor_copy()
        out = exchange.export_avatar(copy_here, FANTASY, self.keys.fantasy, target_world="mistweir-example", now=NOW)
        self.assertEqual(out["home"], self.s1)                               # marked: a visitor without a ledger
        unmarked = {k: v for k, v in copy_here.items() if k != "imported_as_visitor"}
        with self.assertRaises(NexusError) as caught:
            exchange.export_avatar(unmarked, FANTASY, self.keys.fantasy, target_world="mistweir-example", now=NOW)
        self.assertIn("only by that ledger", str(caught.exception))

    def test_the_mark_is_checked(self):
        for bad in ({**MAGE, "imported_as_visitor": False}, {**MAGE, "imported_as_visitor": 1},
                    {**MAGE, "imported_as_visitor": True}):                  # the last: no home block
            with self.subTest(bad=bad["imported_as_visitor"]), self.assertRaises(NexusError):
                check_character(bad)

    def test_the_command_line(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "keys"
        self.assertEqual(seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example")[0], 0)
        trust = tmp / "trust.yaml"
        trust.write_text(seed("nexus", "trust-entry", "--key", str(keys / "k1.key"), "--world",
                              "mistweir-example")[1], encoding="utf-8")
        os.chmod(trust, 0o600)
        character = tmp / "c.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        ledger = tmp / "ledger"
        exporting = ["--pack", str(EXAMPLE), "--key", str(keys / "k1.key"), "--ledger", str(ledger),
                     "--target-world", "mistweir-example"]
        code, packet, err = seed("nexus", "export", str(character), *exporting)
        self.assertEqual(code, 0, err)
        first = tmp / "p1.json"
        first.write_text(packet, encoding="utf-8")
        self.assertEqual(seed("nexus", "release", "sylph_07", "--ledger", str(ledger))[0], 0)
        code, out, err = seed("nexus", "import", str(first), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(ledger), "--deployment", "mw-main", "--as-visitor")
        self.assertEqual(code, 0, err)
        copy_here = json.loads(out)["character"]
        self.assertIs(copy_here["imported_as_visitor"], True)
        character.write_text(json.dumps(copy_here), encoding="utf-8")
        code, packet, err = seed("nexus", "export", str(character), *exporting)
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(packet)["home"], json.loads(first.read_text(encoding="utf-8"))["home"])
        code, out, err = seed("nexus", "status", "sylph_07", "--ledger", str(ledger))
        self.assertEqual((code, json.loads(out)["away"]), (0, False))


@NEEDS_SIGNING
class DeploymentNotGivenTests(unittest.TestCase):
    """S-m1: an import of an avatar whose home names this world, without this deployment's id, says so."""

    def test_the_report_and_the_note(self):
        keys, home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, keys.trust, MemoryLedger(), now=NOW)
        self.assertTrue(visiting.report["deployment_checked"])              # its home is another world
        back = export(visiting.character, MIST, keys.mist, FANTASY)
        result = import_avatar(back, FANTASY, keys.trust, home, now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertFalse(result.report["deployment_checked"])
        self.assertIn("was not given", result.report["home"])
        stranger = MemoryLedger()                                            # a ledger with no record of it
        other = export(visiting.character, MIST, keys.mist, FANTASY)
        quiet = import_avatar(other, FANTASY, keys.trust, stranger, now=NOW)
        self.assertEqual((quiet.report["returned_home"], quiet.report["deployment_checked"]), (False, False))
        named = import_avatar(export(visiting.character, MIST, keys.mist, FANTASY), FANTASY, keys.trust,
                              MemoryLedger(), deployment_id="wr-main", as_visitor=True, now=NOW)
        self.assertTrue(named.report["deployment_checked"])

    def test_the_command_line_prints_a_note(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = Keys()
        trust = tmp / "trust.yaml"
        trust.write_text(yaml.safe_dump({"nexus_trust": 1, "keys": [keys.mist.trust_entry(["mistweir-example"]),
                                                                    keys.fantasy.trust_entry(["winged-realm"])]}),
                         encoding="utf-8")
        os.chmod(trust, 0o600)
        out = export(MAGE, MIST, keys.mist, FANTASY, ledger=MemoryLedger(),
                     now=exchange._now(None))                                 # its home: the example world
        visiting = import_avatar(out, FANTASY, keys.trust, MemoryLedger(), now=exchange._now(None))
        back = export(visiting.character, FANTASY, keys.fantasy, MIST, now=exchange._now(None))
        packet = tmp / "back.json"
        packet.write_text(json.dumps(back), encoding="utf-8")
        code, printed, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                                  "--ledger", str(tmp / "ledger"))
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(printed)["report"]["deployment_checked"])
        self.assertIn("--deployment was not given", err)


class OldKeyDocumentTests(unittest.TestCase):
    """S-m2: the protocol says to keep a key on the trust list until the snapshots it sealed are back."""

    def test_the_protocol_says_so(self):
        text = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn("舊金鑰", text)
        self.assertIn("封存的快照都回來", text)


class DepartureSizeTests(unittest.TestCase):
    """S-m3: the size message names the departures an operator may move, and what moving one means."""

    def test_the_message(self):
        from theseed.nexus import store
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        FileLedger(tmp / "l").entries()
        (tmp / "l" / "nexus-imports.jsonl").write_bytes(b"{}\n")
        os.chmod(tmp / "l" / "nexus-imports.jsonl", 0o600)
        with mock.patch.object(store, "MAX_LEDGER_BYTES", 1), self.assertRaises(NexusError) as caught:
            FileLedger(tmp / "l").entries()
        message = str(caught.exception)
        self.assertIn("never move a line that carries either", message)
        self.assertIn('except a "visitor_departed" line', message)
        self.assertIn("leave this deployment once more", message)


class EmptyDirectoryQueryTests(unittest.TestCase):
    """S-m4: a query on a directory that is there but holds no ledger is an error, not "not away"."""

    def test_status_release_and_archive(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "ledger"
            empty.mkdir(mode=0o700)
            for call in (lambda: is_away(FileLedger(empty), "sylph_07"),
                         lambda: release_avatar(FileLedger(empty), "sylph_07", now=NOW),
                         lambda: FileLedger(empty).archived()):
                with self.assertRaises(NexusError) as caught:
                    call()
                self.assertIn("there is no ledger in that directory", str(caught.exception))
            code, out, err = seed("nexus", "status", "sylph_07", "--ledger", str(empty))
            self.assertEqual((code, out), (2, ""))
            self.assertIn("no ledger in that directory", err)
            self.assertFalse((empty / "nexus-imports.jsonl").exists())


@NEEDS_SIGNING
class ArchiveTests(unittest.TestCase):
    """S-m5, F-minor 2: a batch of the archive cut off midway (a full disk) does not swallow the next one; an archive
    that cannot be read is a NexusError."""

    def setUp(self):
        self.keys = Keys()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = FileLedger(self.tmp / "home")

    def trip(self, at):
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=at)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=at)
        back = export(visiting.character, MIST, self.keys.mist, FANTASY, now=at)
        self.assertTrue(import_avatar(back, FANTASY, self.keys.trust, self.home, now=at).report["returned_home"])

    def test_a_cut_off_batch_then_a_retry(self):
        from theseed.fs import SaveRoot
        self.trip(NOW)
        real = SaveRoot.append

        def half_then_full_disk(root, rel, data):
            if rel == "nexus-archive.jsonl":
                real(root, rel, data[: len(data) // 2])
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(root, rel, data)

        later = NOW + timedelta(days=40)
        with mock.patch.object(SaveRoot, "append", half_then_full_disk), self.assertRaises(OSError):
            export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=later)
        self.assertFalse(is_away(self.home, "sylph_07"))                     # the ledger is as it was
        self.trip(later)                                                     # the retry
        self.trip(later + timedelta(days=40))
        archived = self.home.archived()
        unreadable = [e for e in archived if "unreadable_line" in e]
        self.assertEqual(len(unreadable), 1)                                 # the half line, alone
        readable = [e for e in archived if "unreadable_line" not in e]
        self.assertEqual(len([e for e in readable if e.get("event") == "home_sealed"]), 2)
        self.assertEqual(len([e for e in readable if "home_snapshot_id" in e]), 2)

    def test_an_archive_that_cannot_be_read(self):
        from theseed.fs import SaveRoot
        self.trip(NOW)
        self.trip(NOW + timedelta(days=40))
        archive = self.tmp / "home" / "nexus-archive.jsonl"
        self.assertTrue(archive.exists())
        real = SaveRoot.read_private

        def too_large(root, rel, *, limit):
            if rel == "nexus-archive.jsonl":
                raise OSError(errno.EFBIG, "File too large")
            return real(root, rel, limit=limit)

        with mock.patch.object(SaveRoot, "read_private", too_large), self.assertRaises(NexusError) as caught:
            self.home.archived()
        self.assertIn("move nexus-archive.jsonl away", str(caught.exception))
        if os.name == "posix" and os.geteuid() != 0:
            os.chmod(archive, 0o644)
            with self.assertRaises(NexusError) as caught:
                self.home.archived()
            self.assertIn("not private", str(caught.exception))


class UnknownEventTests(unittest.TestCase):
    """S-m6: a record of a kind this version does not know is kept, expired or not."""

    def test_kept(self):
        old = "2026-01-01T00:00:00Z"
        entries = [{"event": "a_later_kind", "avatar_id": "aaa", "expires_at": old},
                   {"imported_at": old, "avatar_id": "bbb", "packet_id": "p1", "expires_at": old}]
        kept, archived = exchange.split_entries(entries, NOW)
        self.assertEqual((kept, archived), ([entries[0]], []))


@NEEDS_SIGNING
class KeygenQuotingTests(unittest.TestCase):
    """S-m7, F-minor 3: the recovery command quotes a path with a space; 257 --world is a bad request (2)."""

    def test_a_path_with_a_space(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "my keys"
        code, err = seed_with(FailingOutput(BrokenPipeError(errno.EPIPE, "Broken pipe")), "nexus", "keygen",
                              "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example")
        self.assertEqual(code, 3, err)
        command = err.split("`")[1]
        argv = shlex.split(command)
        self.assertEqual(argv, ["seed", "nexus", "trust-entry", "--key", str(keys / "k1.key"), "--world",
                                "mistweir-example"])
        code, out, err = seed(*argv[1:])
        self.assertEqual(code, 0, err)
        self.assertIn("public_key", out)

    def test_too_many_worlds(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        self.assertEqual(seed("nexus", "keygen", "--keys", str(tmp / "k"), "--deployment", "mw-main", "--key-id",
                              "k1", "--world", "mistweir-example")[0], 0)
        worlds = [part for i in range(257) for part in ("--world", f"w{i}")]
        code, out, err = seed("nexus", "trust-entry", "--key", str(tmp / "k" / "k1.key"), *worlds)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("at most 256 worlds", err)
        code, out, err = seed("nexus", "keygen", "--keys", str(tmp / "k2"), "--deployment", "mw-main", *worlds)
        self.assertEqual((code, out), (2, ""))
        self.assertFalse((tmp / "k2").exists())                              # nothing written


# =============================================================================================== function review 3

@NEEDS_SIGNING
class SharedLedgerTests(unittest.TestCase):
    """F-M1: wr-main and wr-second share one ledger. A packet that comes to wr-second is not restored there: the
    avatar keeps its home block, stays away from wr-main, may leave wr-second, and is restored at wr-main."""

    def setUp(self):
        self.keys = Keys()
        self.second = generate_key("wr-second", "k1")
        self.trust = parse_trust_list({"nexus_trust": 1, "keys": [
            self.keys.fantasy.trust_entry(["winged-realm"]), self.second.trust_entry(["winged-realm"]),
            self.keys.mist.trust_entry(["mistweir-example"])]})
        self.shared = MemoryLedger()

    def test_wr_main_to_wr_second_and_home(self):
        out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=self.shared)
        there = import_avatar(out, FANTASY, self.trust, self.shared, deployment_id="wr-second", now=NOW)
        self.assertFalse(there.report["returned_home"])
        self.assertIn("not this deployment (wr-second)", there.report["home"])
        self.assertNotIn("returned", there.report)
        self.assertEqual(there.character["home"], out["home"])               # kept
        self.assertTrue(there.report["still_away"])
        self.assertTrue(is_away(self.shared, "sylph_07"))                    # the lock stands
        trained = copy.deepcopy(there.character)
        trained["skills"]["melee_blade"] = 760
        back = export(trained, FANTASY, self.second, FANTASY, ledger=self.shared, now=NOW)
        self.assertEqual(back["home"], out["home"])                          # a visitor on its way, never sealed over
        self.assertEqual(len(seals(self.shared)), 1)
        home = import_avatar(back, FANTASY, self.trust, self.shared, deployment_id="wr-main", now=NOW)
        self.assertTrue(home.report["returned_home"])
        self.assertEqual(home.character["skills"]["melee_blade"], 722)       # 760 x 0.95
        self.assertNotIn("home", home.character)
        self.assertFalse(is_away(self.shared, "sylph_07"))

    def test_the_other_deployment_still_cannot_send_out_anything_else(self):
        export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.shared)
        for character in (MAGE, {**MAGE, "home": {**export(MAGE, FANTASY, self.keys.fantasy, MIST,
                                                            ledger=MemoryLedger())["home"]}}):
            with self.subTest(home="home" in character), self.assertRaises(ExportRefused) as caught:
                export(character, FANTASY, self.second, MIST, ledger=self.shared)
            self.assertEqual(caught.exception.reason, "away")

    def test_a_copy_at_wr_main_carrying_the_away_snapshot_is_refused(self):
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.shared)
        with self.assertRaises(ExportRefused) as caught:
            export({**MAGE, "home": out["home"]}, FANTASY, self.keys.fantasy, MIST, ledger=self.shared)
        self.assertEqual(caught.exception.reason, "away")


@NEEDS_SIGNING
class LeavesAgainTests(unittest.TestCase):
    """F-M2: 256 suspended domains and an active magic skill, into a world without magic: 257 suspended, which no
    packet carries. The import is refused before anything is delivered or recorded; 255 go through and leave again."""

    def character(self, suspended: int) -> dict:
        return {**MAGE, "suspended_skills": {f"lost_art_{i:03d}": 100 for i in range(suspended)}}

    def test_257_is_refused(self):
        keys = Keys()
        packet = export(self.character(MAX_DOMAINS), FANTASY, keys.fantasy, MIST, ledger=MemoryLedger())
        self.assertEqual(len(packet["suspended_skills"]), MAX_DOMAINS)       # a valid packet
        target, delivered = MemoryLedger(), []
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(packet, MIST, keys.trust, target, now=NOW, deliver=delivered.append)
        self.assertEqual(caught.exception.reason, "unexportable")
        self.assertIn("could never leave again", str(caught.exception))
        self.assertEqual((delivered, target.entries), ([], []))

    def test_up_to_256_goes_through_and_leaves_again(self):
        keys = Keys()
        probe = export(self.character(0), FANTASY, keys.fantasy, MIST, ledger=MemoryLedger())
        moved = len(import_avatar(probe, MIST, keys.trust, MemoryLedger(), now=NOW).character["suspended_skills"])
        self.assertGreaterEqual(moved, 1)                                    # the magic skill at least
        packet = export(self.character(MAX_DOMAINS - moved), FANTASY, keys.fantasy, MIST, ledger=MemoryLedger())
        there = import_avatar(packet, MIST, keys.trust, MemoryLedger(), now=NOW)
        self.assertEqual(len(there.character["suspended_skills"]), MAX_DOMAINS)
        onward = export(there.character, MIST, keys.mist, FANTASY, ledger=MemoryLedger())
        self.assertEqual(len(onward["suspended_skills"]), MAX_DOMAINS)

    def test_a_partner_skill_past_what_a_packet_carries_stays_out(self):
        world = fantasy({"mistweir-example"})
        home = {"native_skills": {"melee_blade": 700, "wind_navigation": 640, "elemental_magic": 810},
                "native_suspended": {}}
        view = {"skills": {"parry_deflection": 800}, "suspended_skills": {},
                "origin": {"world_id": "mistweir-example", "partners": ["winged-realm"]}}
        with mock.patch.object(exchange, "MAX_DOMAINS", 3):
            skills, _, report = exchange._restore_home(home, view, world, True)
        self.assertNotIn("aerial_parry", skills)
        self.assertIn("could not leave again", report["not_taken"]["parry_deflection"]["note"])
        with mock.patch.object(exchange, "MAX_DOMAINS", 4):
            skills, _, report = exchange._restore_home(home, view, world, True)
        self.assertEqual(skills["aerial_parry"], 720)


@NEEDS_SIGNING
class SuspendedOnTheWayTests(unittest.TestCase):
    """F-minor 1: a domain the avatar took up away and the world that signed the packet holds suspended is listed in
    `not_taken`, between partners too."""

    def test_healing_magic_through_a_world_without_magic(self):
        keys, home = Keys(), MemoryLedger()
        world = fantasy({"mistweir-example"})
        out = export(MAGE, world, keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, mist({"winged-realm"}), keys.trust, MemoryLedger(), now=NOW)
        trained = copy.deepcopy(visiting.character)
        trained["suspended_skills"]["healing_magic"] = 500                  # learnt at B, carried through C
        back = export(trained, mist({"winged-realm"}), keys.mist, world)
        self.assertEqual(back["suspended_skills"]["healing_magic"], 500)
        result = import_avatar(back, world, keys.trust, home, now=NOW)
        returned = result.report["returned"]
        self.assertTrue(returned["partners"]["mutual"])
        self.assertNotIn("healing_magic", returned["added"])
        self.assertEqual(returned["not_taken"]["healing_magic"]["carried"], 500)
        self.assertIn("carried back suspended", returned["not_taken"]["healing_magic"]["note"])
        self.assertNotIn("elemental_magic", returned["not_taken"])           # a native skill: restored as sealed
        self.assertEqual(result.character["skills"]["elemental_magic"], 810)


class DocumentTests(unittest.TestCase):
    """F-minor 4: what the documents say."""

    def test_a_superseded_snapshot_is_refused_at_home(self):
        text = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertNotIn("S1 都只走換算", text)
        line = next(line for line in text.splitlines() if "比較舊的快照永遠不用" in line)
        self.assertIn("home_not_restorable", line)

    def test_the_ci_step_name(self):
        text = (REPO / ".github" / "workflows" / "validate.yml").read_text(encoding="utf-8")
        names = [line for line in text.splitlines() if "name: PyYAML" in line and "converter" in line]
        self.assertTrue(names)
        for line in names:
            self.assertNotIn("reads its conversion profiles", line)
            self.assertIn("v1 reads no profile", line)

    def test_the_protocol_names_the_copy_and_the_shared_ledger(self):
        text = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        for word in ("imported_as_visitor", "deployment_checked", "unexportable", "共用"):
            self.assertIn(word, text)
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        self.assertIn("test_nexus_v2_review4.py", invariants)


if __name__ == "__main__":
    unittest.main()
