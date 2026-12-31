#!/usr/bin/env python3
"""Seed Nexus v2, the fifth reviews: what they found.

    python sdk/python/tests/test_nexus_v2_review5.py

Function review 4 (MAJOR 1-3 and MINOR) and security review 5 (n1-n7):
- F-M1 every import names its deployment (`deployment_id`, `--deployment`): without it nothing is taken, so a ledger
  several deployments share can never restore a snapshot at the wrong one.
- F-M2 a release undoes only what the deployment that runs it recorded: a visitor's departure from wr-second never
  gives up wr-main's snapshot; the command an export failure prints undoes exactly that export.
- F-M3 a snapshot restored at home is never refused because the avatar could not leave again (its home's profile
  maps more of its skills now): the report warns, and the next export is refused (`unexportable`).
- F-minor 1, S-n7 an export that failed after it was recorded says what was recorded (a snapshot, or a visitor).
- F-minor 2 a retried archive batch gives each record once.
- F-minor 3 the command printed for the operator is quoted for the command prompt on Windows.
- S-n1 an unsigned export never passes for another deployment's visitor.
- S-n2 a copy marked `imported_as_visitor` needs the ledger like any character that carries this deployment's block.
- S-n3 a restore is not a visitor's arrival; a release names the packet when a snapshot and a departure are pending.
- S-n4 a query leaves no lock file in a directory that holds no ledger.
- S-n5 an import of an avatar still away from another deployment of this world says so (a mistyped --deployment).
- S-n6 a packet id or a nonce is a replay only from the same origin.

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import copy
import dataclasses
import errno
import io
import json
import os
import shlex
import shutil
import sys
import tempfile
import types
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

from test_nexus_v2 import EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, REPO, Keys, export, seed  # noqa: E402
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from theseed.cli import nexus as cli_nexus  # noqa: E402
from theseed.nexus import (ExportRefused, FileLedger, ImportRefused, ImportResult, MemoryLedger,  # noqa: E402
                           NexusError, World, export_avatar, generate_key, import_avatar, integrity_of, is_away,
                           parse_trust_list, pending_export, release_avatar, write_key)
from theseed.nexus.packet import MAX_DOMAINS  # noqa: E402
from theseed.nexus.profiles import Domains  # noqa: E402
from theseed.nexus.trust import sign_packet  # noqa: E402

BROKEN_PIPE = BrokenPipeError(errno.EPIPE, "Broken pipe")


def shared_setup():
    """wr-main and wr-second, two deployments of the fantasy world sharing one ledger, and the example world."""
    keys = Keys()
    second = generate_key("wr-second", "k1")
    trust = parse_trust_list({"nexus_trust": 1, "keys": [
        keys.fantasy.trust_entry(["winged-realm"]), second.trust_entry(["winged-realm"]),
        keys.mist.trust_entry(["mistweir-example"])]})
    return keys, second, trust


def events(ledger: MemoryLedger) -> list[str]:
    return [e.get("event", "import") for e in ledger.entries]


class CommandLineWorld:
    """Two deployments of the example world (mw-main, mw-second), their keys and a trust list, in a temporary
    directory; `ledger` is the one they share."""

    def __init__(self, test: unittest.TestCase):
        self.tmp = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.keys = self.tmp / "keys"
        self.main, self.second = generate_key("mw-main", "k1"), generate_key("mw-second", "k2")
        self.main_file, self.second_file = write_key(self.keys, self.main), write_key(self.keys, self.second)
        self.trust = self.tmp / "trust.yaml"
        self.trust.write_text(yaml.safe_dump({"nexus_trust": 1, "keys": [
            self.main.trust_entry(["mistweir-example"]), self.second.trust_entry(["mistweir-example"])]}),
            encoding="utf-8")
        os.chmod(self.trust, 0o600)
        self.ledger = self.tmp / "shared ledger"
        self.n = 0

    def file(self, value, name=None) -> Path:
        self.n += 1
        path = self.tmp / (name or f"f{self.n}.json")
        path.write_text(value if isinstance(value, str) else json.dumps(value), encoding="utf-8")
        return path

    def export_argv(self, character: dict, key_file: Path) -> list[str]:
        return ["nexus", "export", str(self.file(character)), "--pack", str(EXAMPLE), "--key", str(key_file),
                "--ledger", str(self.ledger), "--target-world", "mistweir-example"]

    def import_argv(self, packet: str, deployment: str, *more: str) -> list[str]:
        return ["nexus", "import", str(self.file(packet)), "--pack", str(EXAMPLE), "--trust", str(self.trust),
                "--ledger", str(self.ledger), "--deployment", deployment, *more]


# =============================================================================================== function review 4

@NEEDS_SIGNING
class DeploymentRequiredTests(unittest.TestCase):
    """F-M1: an import without this deployment's id takes nothing; with it, a shared ledger restores only at the
    deployment that sealed the snapshot."""

    def test_the_reviewers_case_is_refused_and_the_named_deployment_is_a_visitor(self):
        keys, second, trust = shared_setup()
        shared = MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, FANTASY, ledger=shared)          # wr-main seals, the avatar away
        before, delivered = list(shared.entries), []
        with self.assertRaises(NexusError) as caught:                              # wr-second forgot its id
            import_avatar(out, FANTASY, trust, shared, now=NOW, deliver=delivered.append)
        self.assertNotIsInstance(caught.exception, ImportRefused)                  # a bad request: exit status 2
        message = str(caught.exception)
        for words in ("needs this deployment's id", "deployment_id", "--deployment", "keygen --deployment"):
            self.assertIn(words, message)
        self.assertEqual((shared.entries, delivered), (before, []))               # nothing taken, nothing recorded
        self.assertTrue(is_away(shared, "sylph_07"))
        there = import_avatar(out, FANTASY, trust, shared, deployment_id="wr-second", now=NOW)
        self.assertFalse(there.report["returned_home"])
        self.assertTrue(is_away(shared, "sylph_07"))                               # the lock stands
        self.assertNotIn("deployment_checked", there.report)                       # nothing is guessed any more

    def test_a_malformed_id_is_a_bad_request(self):
        keys = Keys()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=MemoryLedger())
        for bad in ("", "../x", "MW", 7):
            with self.subTest(bad=bad), self.assertRaises(NexusError) as caught:
                import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id=bad, now=NOW)
            self.assertNotIsInstance(caught.exception, ImportRefused)

    def test_the_command_line_requires_it(self):
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        before = (world.ledger / "nexus-imports.jsonl").read_bytes()
        argv = world.import_argv(packet, "mw-main")[:-2]                           # without --deployment
        code, out, err = seed(*argv)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("--deployment", err)
        self.assertEqual((world.ledger / "nexus-imports.jsonl").read_bytes(), before)
        code, out, err = seed(*world.import_argv(packet, "mw-main"))
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["report"]["returned_home"])


@NEEDS_SIGNING
class PreciseReleaseTests(unittest.TestCase):
    """F-M2: wr-second sends wr-main's visitor home, the packet is lost; the release undoes wr-second's departure and
    never gives up wr-main's snapshot, so the visitor can leave again and come home."""

    def setUp(self):
        self.keys, self.second, self.trust = shared_setup()
        self.shared = MemoryLedger()
        self.out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=self.shared)
        there = import_avatar(self.out, FANTASY, self.trust, self.shared, deployment_id="wr-second", now=NOW)
        self.visitor = copy.deepcopy(there.character)
        self.visitor["skills"]["melee_blade"] = 760

    def send_home(self):
        return export(self.visitor, FANTASY, self.second, FANTASY, ledger=self.shared, now=NOW)

    def test_the_departure_is_undone_and_the_snapshot_stands(self):
        lost = self.send_home()                                                    # never delivered
        departed = [e for e in self.shared.entries if e.get("event") == "visitor_departed"]
        self.assertEqual([e["deployment_id"] for e in departed], ["wr-second"])   # who recorded it
        with self.assertRaises(ExportRefused) as caught:
            self.send_home()
        self.assertEqual(caught.exception.reason, "departed")
        self.assertIn("recorded by deployment wr-second", str(caught.exception))
        record = release_avatar(self.shared, "sylph_07", deployment_id="wr-second", now=NOW)
        self.assertEqual((record["event"], record["deployment_id"], record["exported_packet_id"]),
                         ("visitor_released", "wr-second", lost["packet_id"]))
        self.assertTrue(is_away(self.shared, "sylph_07"))                          # wr-main's snapshot is untouched
        self.assertNotIn("home_released", events(self.shared))
        back = self.send_home()                                                    # it may leave again
        home = import_avatar(back, FANTASY, self.trust, self.shared, deployment_id="wr-main", now=NOW)
        self.assertTrue(home.report["returned_home"])                              # and comes home
        self.assertEqual(home.character["skills"]["melee_blade"], 722)
        self.assertFalse(is_away(self.shared, "sylph_07"))

    def test_a_repeated_release_does_not_archive_the_seal(self):
        packet_id = self.out["packet_id"]
        release_avatar(self.shared, "sylph_07", deployment_id="wr-main", packet_id=packet_id, now=NOW)
        before = copy.deepcopy((self.shared.entries, self.shared.archived))
        with self.assertRaises(NexusError):
            release_avatar(self.shared, "sylph_07", deployment_id="wr-main", packet_id=packet_id, now=NOW)
        self.assertEqual((self.shared.entries, self.shared.archived), before)

    def test_another_deployments_record_is_never_released(self):
        with self.assertRaises(NexusError) as caught:                              # wr-second has nothing of its own
            release_avatar(self.shared, "sylph_07", deployment_id="wr-second", now=NOW)
        self.assertIn("recorded by deployment wr-main", str(caught.exception))
        self.assertIn("only the deployment that recorded it releases it", str(caught.exception))
        self.assertTrue(is_away(self.shared, "sylph_07"))
        lost = self.send_home()
        with self.assertRaises(NexusError) as caught:                              # a packet id that is not its own
            release_avatar(self.shared, "sylph_07", deployment_id="wr-second", packet_id=self.out["packet_id"],
                           now=NOW)
        self.assertIn(f"for packet {self.out['packet_id']}", str(caught.exception))
        with self.assertRaises(NexusError) as caught:
            release_avatar(self.shared, "sylph_07", now=NOW)                       # no deployment: a bad request
        self.assertIn("needs this deployment's id", str(caught.exception))
        record = release_avatar(self.shared, "sylph_07", deployment_id="wr-main", now=NOW)
        self.assertEqual((record["event"], record["exported_packet_id"]), ("home_released", self.out["packet_id"]))
        self.assertEqual(pending_export(self.shared, "sylph_07", lost["packet_id"])["event"], "visitor_departed")

    def test_the_command_line_prints_the_release_that_undoes_it(self):
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))       # mw-main seals: away
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(packet, "mw-second"))             # a visitor at mw-second
        self.assertEqual(code, 0, err)
        visitor = json.loads(out)["character"]
        code, err = seed_with(FailingOutput(BROKEN_PIPE), *world.export_argv(visitor, world.second_file))
        self.assertEqual(code, 3, err)
        self.assertIn("recorded as gone from this deployment (a visitor)", err)
        argv = shlex.split(err.split("`")[1])
        self.assertEqual(argv[:4], ["seed", "nexus", "release", "sylph_07"])
        self.assertIn(f"--ledger={world.ledger}", argv)                           # the path, quoted
        self.assertEqual(argv[argv.index("--deployment") + 1], "mw-second")
        code, out, err = seed(*argv[1:])
        self.assertEqual(code, 0, err)
        self.assertEqual((json.loads(out)["what"], json.loads(out)["deployment_id"]), ("visitor_released", "mw-second"))
        code, out, err = seed("nexus", "status", "sylph_07", "--ledger", str(world.ledger))
        self.assertEqual((json.loads(out)["away"], json.loads(out)["deployment_id"]), (True, "mw-main"))
        code, back, err = seed(*world.export_argv(visitor, world.second_file))
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(back, "mw-main"))
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["report"]["returned_home"])


def wide_world(mapped: int) -> World:
    """The fantasy world with a profile that maps `mapped` of 257 domains (art_000...) to skills (skill_000...)."""
    domains = Domains(("craft",), {f"art_{i:03d}": "craft" for i in range(MAX_DOMAINS + 1)})
    profile = dataclasses.replace(FANTASY.profile, profile_id="wide_v1", default_ratio=None, domains=domains,
                                  skill_map={f"art_{i:03d}": (f"skill_{i:03d}", 1.0) for i in range(mapped)},
                                  suspend_categories=frozenset(), suspend_domains=frozenset(), no_return=frozenset())
    return World("winged-realm", profile)


@NEEDS_SIGNING
class RestoredPastWhatAPacketCarriesTests(unittest.TestCase):
    """F-M3: 257 native skills, 256 of them mapped when the avatar left (a valid packet); the home's profile maps the
    257th while it is away. Back home the snapshot is restored all the same, with a warning; the next export is
    refused (`unexportable`), nothing recorded."""

    AVATAR = {"avatar_id": "wide_01", "display_name": "Wide", "titles": [],
              "skills": {f"skill_{i:03d}": 300 for i in range(MAX_DOMAINS + 1)}}

    def setUp(self):
        self.keys, self.home = Keys(), MemoryLedger()
        out = export(self.AVATAR, wide_world(MAX_DOMAINS), self.keys.fantasy, MIST, ledger=self.home)
        self.assertEqual(len(out["skills"]), MAX_DOMAINS)                          # 256 domains: a valid packet
        self.assertEqual(len(out["home"]["native_skills"]), MAX_DOMAINS + 1)       # the snapshot holds all 257
        there = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.back = export(there.character, MIST, self.keys.mist, FANTASY)

    def test_the_snapshot_comes_home_with_a_warning(self):
        world = wide_world(MAX_DOMAINS + 1)                                        # the 257th mapped since
        result = import_avatar(self.back, world, self.keys.trust, self.home, deployment_id="wr-main", now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertEqual(result.character["skills"], self.AVATAR["skills"])        # restored as it left
        self.assertFalse(is_away(self.home, "sylph_07"))
        self.assertFalse(is_away(self.home, "wide_01"))
        self.assertEqual(len(result.report["warnings"]), 1)
        self.assertIn("cannot leave again", result.report["warnings"][0])
        self.assertIn("257 domains", result.report["warnings"][0])
        recorded = list(self.home.entries)
        with self.assertRaises(ExportRefused) as caught:
            export(result.character, world, self.keys.fantasy, MIST, ledger=self.home)
        self.assertEqual(caught.exception.reason, "unexportable")
        self.assertIn("cannot leave world winged-realm", str(caught.exception))
        self.assertIn("a packet carries at most 256", str(caught.exception))
        self.assertEqual(self.home.entries, recorded)                              # nothing sealed, nothing away
        self.assertFalse(is_away(self.home, "wide_01"))
        fewer = {**result.character, "skills": dict(list(result.character["skills"].items())[:MAX_DOMAINS])}
        export(fewer, world, self.keys.fantasy, MIST, ledger=self.home)            # once it can, it leaves

    def test_under_the_profile_it_left_with_there_is_no_warning(self):
        result = import_avatar(self.back, wide_world(MAX_DOMAINS), self.keys.trust, self.home,
                               deployment_id="wr-main", now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertEqual(result.report["warnings"], [])

    def test_the_command_line_prints_the_warning(self):
        result = ImportResult({"avatar_id": "wide_01", "skills": {}}, {},
                              {"warnings": ["restored at home, but avatar wide_01 cannot leave again as it is"],
                               "still_away": False})

        def fake_import(packet, world, trust, ledger, *, deliver, **options):
            deliver(result)
            return result

        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        with mock.patch("theseed.nexus.import_avatar", fake_import):
            code, out, err = seed(*world.import_argv(packet, "mw-main"))
        self.assertEqual(code, 0, err)
        self.assertIn("seed nexus import: warning: restored at home, but avatar wide_01 cannot leave again", err)


@NEEDS_SIGNING
class FailedExportMessageTests(unittest.TestCase):
    """F-minor 1, S-n7: the message after a failed export says what the ledger recorded, read back."""

    def test_a_snapshot_and_a_copy(self):
        world = CommandLineWorld(self)
        code, err = seed_with(FailingOutput(BROKEN_PIPE), *world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 3, err)
        self.assertIn("its home snapshot is recorded and avatar sylph_07 is now away", err)
        code, out, err = seed(*shlex.split(err.split("`")[1])[1:])
        self.assertEqual((code, json.loads(out)["what"]), (0, "home_released"), err)
        # the late packet of the released snapshot, taken as a visitor: a copy of mw-main's own avatar
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        self.assertEqual(seed("nexus", "release", "sylph_07", "--ledger", str(world.ledger), "--deployment",
                              "mw-main")[0], 0)
        code, out, err = seed(*world.import_argv(packet, "mw-main", "--as-visitor"))
        self.assertEqual(code, 0, err)
        copy_here = json.loads(out)["character"]
        code, err = seed_with(FailingOutput(BROKEN_PIPE), *world.export_argv(copy_here, world.main_file))
        self.assertEqual(code, 3, err)
        self.assertNotIn("now away", err)                                         # it was not: a visitor left
        self.assertIn("recorded as gone from this deployment (a visitor)", err)
        code, out, err = seed(*shlex.split(err.split("`")[1])[1:])
        self.assertEqual((code, json.loads(out)["what"]), (0, "visitor_released"), err)
        code, out, err = seed("nexus", "status", "sylph_07", "--ledger", str(world.ledger))
        self.assertFalse(json.loads(out)["away"])


@NEEDS_SIGNING
class ArchiveRetryTests(unittest.TestCase):
    """F-minor 2: the archive was written, the ledger was not (a full disk); the retry writes the batch again, and
    `archived()` gives each record once."""

    def test_each_record_once(self):
        from theseed.fs import SaveRoot
        keys = Keys()
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        home = FileLedger(tmp / "home")

        def trip(at):
            out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home, now=at)
            there = import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=at)
            back = export(there.character, MIST, keys.mist, FANTASY, now=at)
            import_avatar(back, FANTASY, keys.trust, home, deployment_id="wr-main", now=at)

        for minutes in (0, 1, 2):
            trip(NOW + timedelta(minutes=minutes))
        later = NOW + timedelta(days=40)
        real = SaveRoot.write_atomic

        def full_disk(root, rel, data):
            if rel == "nexus-imports.jsonl":
                raise OSError(errno.ENOSPC, "No space left on device")
            return real(root, rel, data)

        with mock.patch.object(SaveRoot, "write_atomic", full_disk), self.assertRaises(OSError):
            export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home, now=later)
        export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home, now=later)          # the retry
        lines = [line for line in (tmp / "home" / "nexus-archive.jsonl").read_text(encoding="utf-8").splitlines()
                 if line.strip()]
        archived = home.archived()
        self.assertGreater(len(lines), len(archived))                              # the batch is there twice
        shown = [json.dumps(r, sort_keys=True) for r in archived]
        self.assertEqual(len(shown), len(set(shown)))                              # but given once
        self.assertEqual(len([r for r in archived if r.get("event") == "home_sealed"]), 3)
        self.assertEqual(len([r for r in archived if "home_snapshot_id" in r]), 2)


class WindowsCommandTests(unittest.TestCase):
    """F-minor 3: the command printed for the operator is quoted for the platform's shell."""

    PARTS = ["seed", "nexus", "release", "sylph_07", "--ledger", r"C:\Seed Data\ledger", "--deployment", "mw-main",
             "--packet", "p-1"]

    def test_both_quotings(self):
        self.assertEqual(cli_nexus.command_line(self.PARTS, windows=True),
                         r'seed nexus release sylph_07 --ledger "C:\Seed Data\ledger" --deployment mw-main '
                         r'--packet p-1')
        self.assertEqual(shlex.split(cli_nexus.command_line(self.PARTS, windows=False)), self.PARTS)

    @NEEDS_SIGNING
    def test_keygen_on_windows(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "my keys"
        with mock.patch.object(cli_nexus, "os", types.SimpleNamespace(name="nt")):
            code, err = seed_with(FailingOutput(BROKEN_PIPE), "nexus", "keygen", "--keys", str(keys),
                                  "--deployment", "mw-main", "--key-id", "k1", "--world", "mistweir-example")
        self.assertEqual(code, 3, err)
        self.assertIn(f'"--key={keys / "k1.key"}"', err)
        self.assertNotIn("'", err.split("`")[1])                                   # no POSIX quotes for cmd.exe


# =============================================================================================== security review 5

@NEEDS_SIGNING
class UnsignedNeverPassesTests(unittest.TestCase):
    """S-n1: an unsigned export of a character carrying the snapshot its avatar is away with is refused (`away`)."""

    def test_refused(self):
        keys, home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        with self.assertRaises(ExportRefused) as caught:
            export_avatar({**MAGE, "home": out["home"]}, FANTASY, None, target_world="mistweir-example",
                          ledger=home, unsigned=True, now=NOW)
        self.assertEqual(caught.exception.reason, "away")


@NEEDS_SIGNING
class MarkedCopyTests(unittest.TestCase):
    """S-n2: a marked copy carrying the snapshot still out: without a ledger it is refused (a bad request), with it
    `away`."""

    def test_the_mark_is_not_a_pass(self):
        keys, home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        marked = {**MAGE, "home": out["home"], "imported_as_visitor": True}
        with self.assertRaises(NexusError) as caught:
            export_avatar(marked, FANTASY, keys.fantasy, target_world="mistweir-example", now=NOW)
        self.assertIn("marked or not", str(caught.exception))
        with self.assertRaises(ExportRefused) as caught:
            export(marked, FANTASY, keys.fantasy, MIST, ledger=home)
        self.assertEqual(caught.exception.reason, "away")


@NEEDS_SIGNING
class CopyAndKeptAvatarTests(unittest.TestCase):
    """S-n3: a copy imported as a visitor leaves; then the avatar the home keeps leaves too. Its restore is not the
    copy's arrival, and a release must name the packet while both are pending."""

    def setUp(self):
        self.keys, self.home = Keys(), MemoryLedger()
        first = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home)
        there = import_avatar(first, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        late = export(there.character, MIST, self.keys.mist, FANTASY)
        release_avatar(self.home, "sylph_07", deployment_id="wr-main", now=NOW)
        copy_here = import_avatar(late, FANTASY, self.keys.trust, self.home, deployment_id="wr-main",
                                  as_visitor=True, now=NOW).character
        self.copy_here = copy_here
        self.copy_out = export(copy_here, FANTASY, self.keys.fantasy, MIST, ledger=self.home)   # departed
        self.kept_out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home)        # sealed: away

    def test_a_release_names_the_packet(self):
        with self.assertRaises(NexusError) as caught:
            release_avatar(self.home, "sylph_07", deployment_id="wr-main", now=NOW)
        self.assertIn("name the packet", str(caught.exception))
        self.assertIn(self.copy_out["packet_id"], str(caught.exception))
        self.assertIn(self.kept_out["packet_id"], str(caught.exception))
        record = release_avatar(self.home, "sylph_07", deployment_id="wr-main", packet_id=self.copy_out["packet_id"],
                                now=NOW)
        self.assertEqual(record["event"], "visitor_released")
        self.assertTrue(is_away(self.home, "sylph_07"))                            # the kept avatar's snapshot stands
        record = release_avatar(self.home, "sylph_07", deployment_id="wr-main", now=NOW)   # one left: no packet needed
        self.assertEqual((record["event"], record["exported_packet_id"]), ("home_released", self.kept_out["packet_id"]))

    def test_the_kept_avatar_coming_home_does_not_let_the_copy_out_again(self):
        there = import_avatar(self.kept_out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        back = export(there.character, MIST, self.keys.mist, FANTASY)
        self.assertTrue(import_avatar(back, FANTASY, self.keys.trust, self.home, deployment_id="wr-main",
                                      now=NOW).report["returned_home"])
        with self.assertRaises(ExportRefused) as caught:
            export(self.copy_here, FANTASY, self.keys.fantasy, MIST, ledger=self.home)
        self.assertEqual(caught.exception.reason, "departed")


class NoLockFileTests(unittest.TestCase):
    """S-n4: a query on a directory that holds no ledger leaves nothing in it, not even the lock file."""

    def test_nothing_is_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            empty = Path(tmp) / "ledger"
            empty.mkdir(mode=0o700)
            for call in (lambda: is_away(FileLedger(empty), "sylph_07"),
                         lambda: release_avatar(FileLedger(empty), "sylph_07", deployment_id="mw-main", now=NOW),
                         lambda: pending_export(FileLedger(empty), "sylph_07", "p-1"),
                         lambda: FileLedger(empty).archived()):
                with self.assertRaises(NexusError):
                    call()
            self.assertEqual(list(empty.iterdir()), [])


@NEEDS_SIGNING
class MistypedDeploymentTests(unittest.TestCase):
    """S-n5: the avatar's home is this world, another deployment of it, and the avatar is still away from there:
    taken as a visitor, and the command line says so (a mistyped --deployment shows)."""

    def test_the_note(self):
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(packet, "mw-mian"))
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["report"]["returned_home"])
        self.assertIn("home is deployment mw-main of this world, not mw-mian", err)
        self.assertIn("--deployment was mistyped", err)
        code, out, err = seed(*world.import_argv(packet, "mw-main"))
        self.assertEqual((code, out), (1, ""))                                     # the packet is used up
        self.assertIn("refused (replay)", err)


@NEEDS_SIGNING
class ReplayByOriginTests(unittest.TestCase):
    """S-n6: another trusted origin sends a packet with the id and nonce of one it saw; the real packet is still
    taken, and a replay of either is refused."""

    def test_an_id_cannot_be_used_up_by_another_origin(self):
        keys, second, trust = shared_setup()
        real = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=MemoryLedger())
        other = {**MAGE, "avatar_id": "squatter", "display_name": "Squatter"}
        forged = {k: v for k, v in export(other, FANTASY, second, MIST, ledger=MemoryLedger()).items()
                  if k != "signature"}
        forged.update(packet_id=real["packet_id"], nonce=real["nonce"])
        forged["integrity"] = integrity_of(forged)
        forged = sign_packet(forged, second)
        target = MemoryLedger()
        import_avatar(forged, MIST, trust, target, deployment_id="mw-main", now=NOW)
        taken = import_avatar(real, MIST, trust, target, deployment_id="mw-main", now=NOW)
        self.assertEqual(taken.character["avatar_id"], "sylph_07")
        for packet in (real, forged):
            with self.subTest(origin=packet["origin"]["deployment_id"]), self.assertRaises(ImportRefused) as caught:
                import_avatar(packet, MIST, trust, target, deployment_id="mw-main", now=NOW)
            self.assertEqual(caught.exception.reason, "replay")


class DocumentTests(unittest.TestCase):
    """The protocol, INVARIANTS and the README say what this round changed."""

    def test_the_documents(self):
        protocol = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertNotIn("deployment_checked", protocol)
        for words in ("--deployment", "--packet", "warnings", "unexportable", "seen_from"):
            self.assertIn(words, protocol)
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        self.assertIn("test_nexus_v2_review5.py", invariants)
        self.assertNotIn("deployment_checked", invariants)
        readme = (REPO / "sdk" / "python" / "README.md").read_text(encoding="utf-8")
        self.assertNotIn("deployment_checked", readme)
        self.assertIn("--deployment", readme)


if __name__ == "__main__":
    unittest.main()
