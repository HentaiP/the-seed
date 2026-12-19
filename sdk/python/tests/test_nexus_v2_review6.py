#!/usr/bin/env python3
"""Seed Nexus v2, the sixth reviews: what they found.

    python sdk/python/tests/test_nexus_v2_review6.py

Function review 5 (MAJOR and MINOR) and security review 6 (m1-m6):
- F-M a visit is one deployment's: wr-main -> wr-second -> wr-third sharing one ledger, the import at wr-third never
  lets wr-second send the same visit out again, and wr-third may send it on (both orders: second then third, third
  then second). A visitor's import records the deployment that took it in.
- F-minor 1 the release printed after a failed export runs as printed when the ledger path or the avatar id begins
  with `-`; S-m2, F-minor 1 on Windows an argument the command prompt would read (`&`, `|`, ...) is quoted.
- F-minor 2 the deployment the avatar's home names is this one: no "mistyped --deployment" note.
- F-minor 3, S-m5 a departure an earlier version recorded without its deployment says so, and is released by
  naming its packet.
- F-minor 4 more suspended domains than a packet carries: the export is refused (`unexportable`, exit status 1).
- S-m6 a restore that would not be a valid character says so, not "could never leave again".

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import copy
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

from test_nexus_v2 import EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, REPO, Keys, export, seed  # noqa: E402
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from test_nexus_v2_review5 import CommandLineWorld  # noqa: E402
from theseed.cli import nexus as cli_nexus  # noqa: E402
from theseed.nexus import (ExportRefused, FileLedger, ImportRefused, MemoryLedger, NexusError,  # noqa: E402
                           export_avatar, generate_key, import_avatar, is_away, parse_trust_list, pending_export,
                           release_avatar)
from theseed.nexus.exchange import split_entries  # noqa: E402
from theseed.nexus.packet import MAX_DOMAINS  # noqa: E402

BROKEN_PIPE = BrokenPipeError(errno.EPIPE, "Broken pipe")


def three_deployments():
    """wr-main, wr-second and wr-third, three deployments of the fantasy world, and a trust list that knows them."""
    keys = Keys()
    second, third = generate_key("wr-second", "k2"), generate_key("wr-third", "k3")
    trust = parse_trust_list({"nexus_trust": 1, "keys": [
        keys.fantasy.trust_entry(["winged-realm"]), second.trust_entry(["winged-realm"]),
        third.trust_entry(["winged-realm"])]})
    return keys, {"wr-main": keys.fantasy, "wr-second": second, "wr-third": third}, trust


def entries(ledger) -> list[dict]:
    if isinstance(ledger, MemoryLedger):
        return list(ledger.entries)
    path = Path(ledger.directory) / "nexus-imports.jsonl"
    return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# =============================================================================================== function review 5

@NEEDS_SIGNING
class OneVisitPerDeploymentTests(unittest.TestCase):
    """F-M: the avatar of wr-main travels on through two more deployments sharing its ledger. The deployment it left
    keeps refusing to send that visit out again after the next one took it in; the next one sends it on."""

    def ledgers(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        return {"memory": MemoryLedger(), "file": FileLedger(tmp / "shared")}

    def journey(self, shared, first: str, then: str):
        keys, deployment_keys, trust = three_deployments()
        out = export(MAGE, FANTASY, keys.fantasy, FANTASY, ledger=shared)               # wr-main seals: away

        def take(packet, at):
            return import_avatar(packet, FANTASY, trust, shared, deployment_id=at, now=NOW)

        def send(character, at):
            return export(character, FANTASY, deployment_keys[at], FANTASY, ledger=shared)

        visitor = take(out, first).character
        onward = send(visitor, first)                                                   # first -> then
        with self.assertRaises(ExportRefused) as caught:                                # once per visit
            send(visitor, first)
        self.assertEqual(caught.exception.reason, "departed")
        arrived = take(onward, then)
        imports = [e for e in entries(shared) if "imported_at" in e]
        self.assertEqual([e["deployment_id"] for e in imports], [first, then])          # where each one arrived
        with self.assertRaises(ExportRefused) as caught:                                # the reviewer's case
            send(visitor, first)
        self.assertEqual(caught.exception.reason, "departed")
        self.assertIn(f"recorded by deployment {first}", str(caught.exception))
        traveller = copy.deepcopy(arrived.character)
        traveller["skills"]["melee_blade"] = 760
        back = send(traveller, then)                                                    # `then` sends it on: home
        with self.assertRaises(ExportRefused) as caught:
            send(traveller, then)
        self.assertEqual(caught.exception.reason, "departed")
        home = take(back, "wr-main")
        self.assertTrue(home.report["returned_home"])
        self.assertEqual(home.character["skills"]["melee_blade"], 722)
        self.assertFalse(is_away(shared, "sylph_07"))
        for at in (first, then):                                                        # neither visit came back
            with self.subTest(at=at), self.assertRaises(ExportRefused) as caught:
                send(visitor, at)
            self.assertEqual(caught.exception.reason, "departed")
        return keys, deployment_keys, trust

    def test_second_then_third(self):
        for kind, shared in self.ledgers().items():
            with self.subTest(ledger=kind):
                self.journey(shared, "wr-second", "wr-third")

    def test_third_then_second(self):
        for kind, shared in self.ledgers().items():
            with self.subTest(ledger=kind):
                self.journey(shared, "wr-third", "wr-second")

    def test_a_new_visit_lets_it_leave_again(self):
        shared = MemoryLedger()
        keys, deployment_keys, trust = self.journey(shared, "wr-second", "wr-third")
        out = export(MAGE, FANTASY, keys.fantasy, FANTASY, ledger=shared)               # a new trip from home
        again = import_avatar(out, FANTASY, trust, shared, deployment_id="wr-second", now=NOW)
        export(again.character, FANTASY, deployment_keys["wr-second"], FANTASY, ledger=shared)   # a new visit
        with self.assertRaises(ExportRefused) as caught:                                # wr-third's visit is over
            export(again.character, FANTASY, deployment_keys["wr-third"], FANTASY, ledger=shared)
        self.assertEqual(caught.exception.reason, "departed")

    def test_pruned_the_departure_of_each_deployment_stays(self):
        keys, deployment_keys, trust = three_deployments()
        shared = MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, FANTASY, ledger=shared)
        visitor = import_avatar(out, FANTASY, trust, shared, deployment_id="wr-second", now=NOW).character
        onward = export(visitor, FANTASY, deployment_keys["wr-second"], FANTASY, ledger=shared)
        import_avatar(onward, FANTASY, trust, shared, deployment_id="wr-third", now=NOW)
        later = NOW + timedelta(days=60)                                                # every packet long expired
        kept, _ = split_entries(shared.entries, later)
        self.assertEqual([(e.get("event"), e.get("deployment_id")) for e in kept if "event" in e],
                         [("home_sealed", "wr-main"), ("visitor_departed", "wr-second")])
        with self.assertRaises(ExportRefused) as caught:
            export(visitor, FANTASY, deployment_keys["wr-second"], FANTASY, ledger=shared, now=later)
        self.assertEqual(caught.exception.reason, "departed")

    def test_an_unsigned_export_counts_every_deployments_departure(self):
        keys, deployment_keys, _ = three_deployments()
        trust = parse_trust_list({"nexus_trust": 1, "keys": [
            deployment_keys["wr-second"].trust_entry(["winged-realm"]), keys.mist.trust_entry(["mistweir-example"])]})
        shared = MemoryLedger()                                                         # mw-main's avatar visits
        out = export(MAGE, MIST, keys.mist, FANTASY, ledger=MemoryLedger())
        visitor = import_avatar(out, FANTASY, trust, shared, deployment_id="wr-second", now=NOW).character
        export(visitor, FANTASY, deployment_keys["wr-second"], MIST, ledger=shared)
        with self.assertRaises(ExportRefused) as caught:                                # names no deployment
            export_avatar(visitor, FANTASY, None, target_world="mistweir-example", ledger=shared, unsigned=True,
                          now=NOW)
        self.assertEqual(caught.exception.reason, "departed")


@NEEDS_SIGNING
class PastedCommandTests(unittest.TestCase):
    """F-minor 1: the release printed after a failed export, for a ledger directory `-state` and an avatar
    `-wanderer`, runs as printed."""

    def test_leading_dashes(self):
        world = CommandLineWorld(self)
        here = os.getcwd()
        os.chdir(world.tmp)
        self.addCleanup(os.chdir, here)
        wanderer = {**MAGE, "avatar_id": "-wanderer"}
        code, err = seed_with(FailingOutput(BROKEN_PIPE), "nexus", "export", str(world.file(wanderer)), "--pack",
                              str(EXAMPLE), "--key", str(world.main_file), "--ledger=-state", "--target-world",
                              "mistweir-example")
        self.assertEqual(code, 3, err)
        argv = shlex.split(err.split("`")[1])
        self.assertIn("--ledger=-state", argv)
        self.assertEqual(argv[-2:], ["--", "-wanderer"])
        code, out, err = seed(*argv[1:])
        self.assertEqual(code, 0, err)
        self.assertEqual((json.loads(out)["avatar_id"], json.loads(out)["what"]), ("-wanderer", "home_released"))

    def test_an_ordinary_avatar_comes_first(self):
        command = cli_nexus._release_command("sylph_07", "/srv/the ledger", "mw-main", "p-1")
        self.assertEqual(shlex.split(command), ["seed", "nexus", "release", "sylph_07", "--ledger=/srv/the ledger",
                                                "--deployment", "mw-main", "--packet", "p-1"])


def windows_split(line: str) -> list[str]:
    """`line` split by the Windows argument rules (backslashes count only before a quote)."""
    args, i = [], 0
    while i < len(line):
        while i < len(line) and line[i] in " \t":
            i += 1
        if i == len(line):
            break
        arg, quoted = "", False
        while i < len(line) and (quoted or line[i] not in " \t"):
            if line[i] == "\\":
                j = i
                while j < len(line) and line[j] == "\\":
                    j += 1
                if j < len(line) and line[j] == '"':
                    arg += "\\" * ((j - i) // 2)
                    if (j - i) % 2:
                        arg, i = arg + '"', j + 1
                    else:
                        i = j
                else:
                    arg, i = arg + "\\" * (j - i), j
            elif line[i] == '"':
                quoted, i = not quoted, i + 1
            else:
                arg, i = arg + line[i], i + 1
        args.append(arg)
    return args


def bare_specials(line: str) -> list[str]:
    """The characters the command prompt would read itself: `&|<>^()` outside double quotes."""
    found, quoted = [], False
    for ch in line:
        if ch == '"':
            quoted = not quoted
        elif not quoted and ch in "&|<>^()":
            found.append(ch)
    return found


class WindowsQuotingTests(unittest.TestCase):
    """S-m2, F-minor 1: on Windows every argument the command prompt would read is in double quotes, and the
    arguments come back as they were."""

    PATHS = [r"C:\Seed&Data\ledger", r"C:\a|b", r"C:\x<y>z", r"C:\caret^dir", r"C:\Program Files (x86)\seed",
             r"C:\a&b" + "\\", r"C:\Seed Data\ledger", r"C:\plain\ledger", ""]

    def test_quoted_and_back(self):
        for path in self.PATHS:
            parts = ["seed", "nexus", "release", "sylph_07", f"--ledger={path}", "--deployment", "mw-main"]
            line = cli_nexus.command_line(parts, windows=True)
            with self.subTest(path=path):
                self.assertEqual(windows_split(line), parts)
                self.assertEqual(bare_specials(line), [])

    def test_the_reviewers_path(self):
        line = cli_nexus.command_line(["--ledger", r"C:\Seed&Data\ledger"], windows=True)
        self.assertEqual(line, r'--ledger "C:\Seed&Data\ledger"')
        self.assertEqual(cli_nexus.command_line(["plain", "x\"y"], windows=True), r'plain x\"y')   # as before


@NEEDS_SIGNING
class RightDeploymentNoNoteTests(unittest.TestCase):
    """F-minor 2: the same deployment gives a snapshot up, seals a new one, then takes the old packet as a visitor:
    its home is this deployment, so no "mistyped --deployment" note."""

    def test_no_note(self):
        world = CommandLineWorld(self)
        code, old, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        code, out, err = seed("nexus", "release", "sylph_07", "--ledger", str(world.ledger), "--deployment", "mw-main")
        self.assertEqual(code, 0, err)
        code, new, err = seed(*world.export_argv(MAGE, world.main_file))              # a new snapshot: away
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(old, "mw-main", "--as-visitor"))
        self.assertEqual(code, 0, err)
        report = json.loads(out)["report"]
        self.assertEqual((report["imported_as_visitor"], report["still_away"]), (True, True))
        self.assertNotIn("mistyped", err)
        self.assertNotIn("note:", err)


@NEEDS_SIGNING
class UnnamedDepartureTests(unittest.TestCase):
    """F-minor 3, S-m5: a ledger an earlier version of this branch wrote: its visitor imports and departures name no
    deployment. The refusal says so; any deployment releases it by naming its packet."""

    def setUp(self):
        self.keys, self.deployment_keys, self.trust = three_deployments()
        self.shared = MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=self.shared)
        self.visitor = import_avatar(out, FANTASY, self.trust, self.shared, deployment_id="wr-second",
                                     now=NOW).character
        self.lost = self.send("wr-second")
        for entry in self.shared.entries:                                              # as the earlier version wrote
            if entry.get("event") == "visitor_departed" or "imported_at" in entry:
                entry.pop("deployment_id", None)

    def send(self, at):
        return export(self.visitor, FANTASY, self.deployment_keys[at], FANTASY, ledger=self.shared)

    def test_said_and_released_by_its_packet(self):
        for at in ("wr-second", "wr-third"):                                            # it counts everywhere
            with self.subTest(at=at), self.assertRaises(ExportRefused) as caught:
                self.send(at)
            self.assertEqual(caught.exception.reason, "departed")
            self.assertIn("recorded by an earlier version", str(caught.exception))
            self.assertIn("--packet", str(caught.exception))
            self.assertNotIn("deployment None", str(caught.exception))
        with self.assertRaises(NexusError) as caught:                                   # not without its packet
            release_avatar(self.shared, "sylph_07", deployment_id="wr-second", now=NOW)
        self.assertIn("recorded by an earlier version", str(caught.exception))
        self.assertIn(self.lost["packet_id"], str(caught.exception))
        self.assertNotIn("deployment None", str(caught.exception))
        self.assertEqual(pending_export(self.shared, "sylph_07", self.lost["packet_id"])["event"], "visitor_departed")
        record = release_avatar(self.shared, "sylph_07", deployment_id="wr-third", packet_id=self.lost["packet_id"],
                                now=NOW)
        self.assertEqual((record["event"], record["released_by"]), ("visitor_released", "wr-third"))
        self.assertNotIn("deployment_id", record)
        self.assertTrue(is_away(self.shared, "sylph_07"))                               # wr-main's snapshot stands
        self.send("wr-second")                                                          # it may leave again

    def test_the_command_line_shows_who_released_it(self):
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(packet, "mw-second"))
        self.assertEqual(code, 0, err)
        code, lost, err = seed(*world.export_argv(json.loads(out)["character"], world.second_file))
        self.assertEqual(code, 0, err)
        path = world.ledger / "nexus-imports.jsonl"
        rows = [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]
        for row in rows:
            if row.get("event") == "visitor_departed" or "imported_at" in row:
                row.pop("deployment_id", None)
        path.write_text("".join(json.dumps(row) + "\n" for row in rows), encoding="utf-8")
        code, out, err = seed("nexus", "release", "sylph_07", "--ledger", str(world.ledger), "--deployment",
                              "mw-second", "--packet", json.loads(lost)["packet_id"])
        self.assertEqual(code, 0, err)
        self.assertEqual((json.loads(out)["what"], json.loads(out)["deployment_id"]),
                         ("visitor_released", "mw-second"))


@NEEDS_SIGNING
class TooManySuspendedTests(unittest.TestCase):
    """F-minor 4: a character holding 257 suspended domains is refused `unexportable` (exit status 1), nothing
    recorded; 256 leave."""

    @staticmethod
    def character(count: int) -> dict:
        return {"avatar_id": "many_01", "display_name": "Many", "titles": [], "skills": {},
                "suspended_skills": {f"art_{i:03d}": 100 for i in range(count)}}

    def test_refused_as_unexportable(self):
        keys, home = Keys(), MemoryLedger()
        with self.assertRaises(ExportRefused) as caught:
            export(self.character(MAX_DOMAINS + 1), FANTASY, keys.fantasy, MIST, ledger=home)
        self.assertEqual(caught.exception.reason, "unexportable")
        self.assertIn("257 suspended domains", str(caught.exception))
        self.assertEqual(home.entries, [])
        out = export(self.character(MAX_DOMAINS), FANTASY, keys.fantasy, MIST, ledger=home)
        self.assertEqual(len(out["suspended_skills"]), MAX_DOMAINS)

    def test_exit_status_one(self):
        world = CommandLineWorld(self)
        code, out, err = seed(*world.export_argv(self.character(MAX_DOMAINS + 1), world.main_file))
        self.assertEqual((code, out), (1, ""), err)
        self.assertIn("unexportable", err)
        self.assertFalse((world.ledger / "nexus-imports.jsonl").exists())


# =============================================================================================== security review 6

@NEEDS_SIGNING
class RestoredInvalidTests(unittest.TestCase):
    """S-m6: a restore that would not be a valid character (no packet that verifies makes one: forced here) is
    refused with what happened, and the avatar stays away."""

    def test_the_message(self):
        keys, home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        there = import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        back = export(there.character, MIST, keys.mist, FANTASY)
        with mock.patch("theseed.nexus.exchange.check_character", side_effect=NexusError("forced")):
            with self.assertRaises(ImportRefused) as caught:
                import_avatar(back, FANTASY, keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertIn("restored from its snapshot", str(caught.exception))
        self.assertNotIn("could never leave", str(caught.exception))
        self.assertTrue(is_away(home, "sylph_07"))


class DocumentTests(unittest.TestCase):
    """The protocol and INVARIANTS say what this round changed."""

    def test_the_documents(self):
        protocol = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        for words in ("wr-third", "presence", "released_by", "&", "自稱"):
            self.assertIn(words, protocol)
        self.assertNotIn("latest_presence", protocol)
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        self.assertIn("test_nexus_v2_review6.py", invariants)
        self.assertIn("wr-third", invariants)


if __name__ == "__main__":
    unittest.main()
