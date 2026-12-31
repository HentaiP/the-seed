#!/usr/bin/env python3
"""Seed Nexus v2, the seventh reviews: what they found.

    python sdk/python/tests/test_nexus_v2_review7.py

Function review 6 (two MAJOR, three MINOR) and security review 7 (n1-n5):
- F-M1, F-M2, F-minor 2, S-n3, S-n4 the ledger format starts with the first release of v2: a ledger holding a record
  an unreleased development version wrote (a departure, an arrival or a home event without its `deployment_id`; a
  home event without the packet's `expires_at`) is refused whole, with a message that says so and says to delete it
  and start a new one. Nothing is guessed, nothing is recorded, and no query answers from it. The ledgers of the
  reviewer's two earlier versions are refused, on the command line too (exit status 2, the line named, the file
  untouched).
- F-minor 1 a recovery command whose path holds a tab is never printed with the tab escaped (pasted, it would name
  another path): the path stands as `DIR` (`FILE`), and the message says which path that is; typed in, the command
  runs. S-n1 the same on Windows for a path with a double quote (with `&` after it, the command prompt would run a
  second command).
- F-minor 3, S-n2, S-n5 the documents: one departure per avatar and deployment, "more than 768", the command prompt
  and PowerShell, the INVARIANTS entries.

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import errno
import json
import os
import shlex
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

sys.dont_write_bytecode = True

from test_nexus_v2 import FANTASY, MAGE, NEEDS_SIGNING, NOW, REPO, export, seed  # noqa: E402
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from test_nexus_v2_review5 import CommandLineWorld  # noqa: E402
from test_nexus_v2_review6 import bare_specials, three_deployments, windows_split  # noqa: E402
from theseed.cli import nexus as cli_nexus  # noqa: E402
from theseed.nexus import (FileLedger, MemoryLedger, NexusError, away_status, import_avatar,  # noqa: E402
                           pending_export, release_avatar)
from theseed.nexus.exchange import check_record, split_entries  # noqa: E402

BROKEN_PIPE = BrokenPipeError(errno.EPIPE, "Broken pipe")
SAID = ("unreleased development version", "first release of v2", "delete it")


def is_import(entry: dict) -> bool:
    return "imported_at" in entry and "event" not in entry


def as_1ea6a26(entry: dict) -> None:
    """`entry` as the version at 1ea6a26 wrote it: no deployment on an import or a departure."""
    if is_import(entry) or entry.get("event") == "visitor_departed":
        entry.pop("deployment_id", None)


def as_6b5c31c(entry: dict) -> None:
    """`entry` as the version at 6b5c31c wrote it: a departure names its deployment, an import does not."""
    if is_import(entry):
        entry.pop("deployment_id", None)


def file_rows(directory: Path) -> tuple[Path, list[dict]]:
    path = directory / "nexus-imports.jsonl"
    return path, [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]


# ============================================================================== the records of unreleased versions

@NEEDS_SIGNING
class DevelopmentRecordTests(unittest.TestCase):
    """F-M1, F-M2, S-n3, S-n4: a record an unreleased version wrote refuses the whole ledger, for every operation."""

    def setUp(self):
        self.keys, self.deployment_keys, self.trust = three_deployments()
        self.shared = MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=self.shared)      # wr-main: home_sealed
        self.visitor = import_avatar(out, FANTASY, self.trust, self.shared, deployment_id="wr-second",
                                     now=NOW).character                                   # wr-second: an import
        self.lost = self.send("wr-second")                                                # wr-second: departed

    def send(self, at):
        return export(self.visitor, FANTASY, self.deployment_keys[at], FANTASY, ledger=self.shared)

    def assert_refused(self, ledger, where):
        """Every operation on `ledger` refused with the message, nothing recorded."""
        before = [dict(e) for e in ledger.entries]
        operations = {
            "export": lambda: self.send("wr-third"),
            "export from the deployment that wrote it": lambda: self.send("wr-second"),
            "release": lambda: release_avatar(ledger, "sylph_07", deployment_id="wr-main", now=NOW),
            "release by packet": lambda: release_avatar(ledger, "sylph_07", deployment_id="wr-second",
                                                        packet_id=self.lost["packet_id"], now=NOW),
            "away_status": lambda: away_status(ledger, "sylph_07"),
            "pending_export": lambda: pending_export(ledger, "sylph_07", self.lost["packet_id"]),
            "import": lambda: import_avatar(self.lost, FANTASY, self.trust, ledger, deployment_id="wr-third", now=NOW),
        }
        for name, operation in operations.items():
            with self.subTest(operation=name), self.assertRaises(NexusError) as caught:
                operation()
            for words in (*SAID, where):
                self.assertIn(words, str(caught.exception))
            self.assertNotIn("None", str(caught.exception))
        self.assertEqual(ledger.entries, before)

    def strip(self, test, field="deployment_id"):
        """The first entry `test` picks, `field` taken out; returns where it is (`record N`)."""
        for number, entry in enumerate(self.shared.entries, 1):
            if test(entry):
                entry.pop(field)
                return f"record {number}"
        self.fail("no such entry")

    def test_a_departure_without_its_deployment(self):
        where = self.strip(lambda e: e.get("event") == "visitor_departed")
        self.assert_refused(self.shared, where)

    def test_an_arrival_without_its_deployment(self):
        where = self.strip(is_import)
        self.assert_refused(self.shared, where)

    def test_a_home_event_without_its_deployment(self):
        where = self.strip(lambda e: e.get("event") == "home_sealed")
        self.assert_refused(self.shared, where)

    def test_a_home_event_without_the_packets_expiry(self):           # written before records kept it
        where = self.strip(lambda e: e.get("event") == "home_sealed", "expires_at")
        self.assert_refused(self.shared, where)

    def test_the_releases_without_their_deployment(self):
        released = {"visitor_released": release_avatar(self.shared, "sylph_07", deployment_id="wr-second", now=NOW),
                    "home_released": release_avatar(self.shared, "sylph_07", deployment_id="wr-main", now=NOW)}
        for event, record in released.items():
            with self.subTest(event=event):
                self.assertEqual(record["event"], event)
                entry = {k: v for k, v in record.items() if k not in ("packet_still_valid", "deployment_id")}
                ledger = MemoryLedger([*(dict(e) for e in self.shared.entries), entry])
                with self.assertRaises(NexusError) as caught:
                    away_status(ledger, "sylph_07")
                self.assertIn(f"record {len(ledger.entries)} ({event}) has no deployment_id", str(caught.exception))

    def test_a_current_ledger_is_read(self):
        for entry in self.shared.entries:
            check_record(entry, "here")
        self.assertIsNotNone(away_status(self.shared, "sylph_07"))
        self.assertEqual(pending_export(self.shared, "sylph_07", self.lost["packet_id"])["event"], "visitor_departed")

    def test_split_entries_refuses_them_too(self):
        where = self.strip(is_import)
        with self.assertRaises(NexusError) as caught:
            split_entries(self.shared.entries, NOW)
        self.assertIn(where, str(caught.exception))


@NEEDS_SIGNING
class ReviewersLedgersTests(unittest.TestCase):
    """F-M1, F-M2: the reviewer's ledgers of the versions at 1ea6a26 and 6b5c31c, written as those versions wrote them.
    Each was a way to send one visit out twice, or to keep a visitor that came back from leaving; now the ledger is
    refused, and the reviewer's steps change nothing."""

    def trip(self, earlier):
        """wr-main -> wr-second -> wr-third on a shared ledger, the imports and departures as `earlier` wrote them."""
        keys, deployment_keys, trust = three_deployments()
        shared = MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, FANTASY, ledger=shared)
        visitor = import_avatar(out, FANTASY, trust, shared, deployment_id="wr-second", now=NOW).character
        onward = export(visitor, FANTASY, deployment_keys["wr-second"], FANTASY, ledger=shared)
        import_avatar(onward, FANTASY, trust, shared, deployment_id="wr-third", now=NOW)
        for entry in shared.entries:
            earlier(entry)
        return shared, visitor, deployment_keys

    def test_the_1ea6a26_ledger(self):                  # F-M2: wr-third's import used to free wr-second's departure
        shared, visitor, deployment_keys = self.trip(as_1ea6a26)
        before = [dict(e) for e in shared.entries]
        with self.assertRaises(NexusError) as caught:
            export(visitor, FANTASY, deployment_keys["wr-second"], FANTASY, ledger=shared)
        self.assertIn("record 2 (an import) has no deployment_id", str(caught.exception))
        self.assertEqual(shared.entries, before)

    def test_the_6b5c31c_ledger(self):                  # F-M2: a visitor back at wr-second was taken for departed
        shared, visitor, deployment_keys = self.trip(as_6b5c31c)
        with self.assertRaises(NexusError) as caught:
            export(visitor, FANTASY, deployment_keys["wr-third"], FANTASY, ledger=shared)
        self.assertIn("record 2 (an import)", str(caught.exception))

    def test_a_release_without_its_packet_gives_up_nothing(self):    # F-M1
        keys, deployment_keys, trust = three_deployments()
        shared = MemoryLedger()
        export(MAGE, FANTASY, keys.fantasy, FANTASY, ledger=shared)                  # away from wr-main
        shared.entries.append({"event": "visitor_departed", "departed_at": "2026-12-18T00:00:00Z",
                               "avatar_id": "sylph_07", "exported_packet_id": "a-copy",
                               "target_world": "winged-realm", "expires_at": "2026-12-25T00:00:00Z",
                               "home_world": "winged-realm", "home_deployment": "wr-main"})   # as 1ea6a26 wrote it
        before = [dict(e) for e in shared.entries]
        with self.assertRaises(NexusError) as caught:
            release_avatar(shared, "sylph_07", deployment_id="wr-main", now=NOW)
        self.assertIn("record 2 (visitor_departed) has no deployment_id", str(caught.exception))
        self.assertEqual(shared.entries, before)                                    # no home_released


@NEEDS_SIGNING
class DevelopmentLedgerFileTests(unittest.TestCase):
    """The command line: exit status 2, one line naming the ledger's line, the ledger file not touched."""

    def test_refused_and_untouched(self):
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(packet, "mw-second"))
        self.assertEqual(code, 0, err)
        code, lost, err = seed(*world.export_argv(json.loads(out)["character"], world.second_file))
        self.assertEqual(code, 0, err)
        path, rows = file_rows(world.ledger)
        for row in rows:
            as_1ea6a26(row)
        path.write_bytes("".join(json.dumps(row) + "\n" for row in rows).encode("utf-8"))   # \n on every platform
        before = path.read_bytes()
        commands = {
            "release": ("nexus", "release", "sylph_07", "--ledger", str(world.ledger), "--deployment", "mw-second",
                        "--packet", json.loads(lost)["packet_id"]),
            "status": ("nexus", "status", "sylph_07", "--ledger", str(world.ledger)),
            "export": tuple(world.export_argv(MAGE, world.main_file)),
            "import": tuple(world.import_argv(lost, "mw-main")),
        }
        for name, argv in commands.items():
            with self.subTest(command=name):
                code, out, err = seed(*argv)
                self.assertEqual(code, 2, err)
                self.assertEqual(out, "")
                self.assertEqual(len(err.strip().splitlines()), 1, err)
                self.assertIn("line 2 (an import) has no deployment_id", err)
                for words in SAID:
                    self.assertIn(words, err)
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(sorted(p.name for p in world.ledger.iterdir()),
                         ["nexus-imports.jsonl", "nexus-imports.lock"])     # no archive written either


# ======================================================================================== commands printed to paste

# NTFS takes no tab in a name: on Windows the directories cannot be made (the printed commands are tested without
# them, `WindowsQuoteInThePathTests` and review 8's `ShownPathTests`)
NO_TAB_IN_NAMES = unittest.skipIf(os.name == "nt", "a file name cannot hold a tab on Windows")


@NEEDS_SIGNING
class TabInThePathTests(unittest.TestCase):
    """F-minor 1: a ledger directory and a key directory whose names hold a tab. The command printed never holds the
    tab escaped (`\\t`, pasted, is another path): the path stands as DIR or FILE, the message names it, and the
    command with it typed in runs."""

    @NO_TAB_IN_NAMES
    def test_the_release(self):
        world = CommandLineWorld(self)
        world.ledger = world.tmp / "led\tger"
        code, err = seed_with(FailingOutput(BROKEN_PIPE), *world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 3, err)
        command = err.split("`")[1]
        self.assertNotIn("\\t", command)
        self.assertIn("--ledger=DIR", shlex.split(command))
        self.assertIn("DIR: " + json.dumps(str(world.ledger), ensure_ascii=False) + ":", err)
        self.assertIn("type that path in yourself", err)
        argv = [f"--ledger={world.ledger}" if part == "--ledger=DIR" else part for part in shlex.split(command)]
        code, out, err = seed(*argv[1:])
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["what"], "home_released")

    @NO_TAB_IN_NAMES
    def test_the_trust_entry(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "my\tkeys"
        code, err = seed_with(FailingOutput(BROKEN_PIPE), "nexus", "keygen", "--keys", str(keys), "--deployment",
                              "mw-main", "--world", "mistweir-example", "--key-id", "k1")
        self.assertEqual(code, 3, err)
        command = err.split("`")[1]
        self.assertNotIn("\\t", command)
        self.assertIn("--key=FILE", shlex.split(command))
        argv = [f"--key={keys / 'k1.key'}" if part == "--key=FILE" else part for part in shlex.split(command)]
        code, out, err = seed(*argv[1:])
        self.assertEqual(code, 0, err)
        self.assertIn("mw-main", out)

    def test_an_ordinary_path_is_printed_as_before(self):
        parts = cli_nexus._release_parts("sylph_07", "/srv/the ledger", "mw-main", "p-1")
        text = cli_nexus.paste_command(parts, windows=False)
        self.assertEqual(text, f"`{cli_nexus.command_line(parts, windows=False)}`")
        self.assertEqual(shlex.split(text.strip("`")), parts)


class WindowsQuoteInThePathTests(unittest.TestCase):
    """S-n1: on Windows a path with a double quote (and `&` after it) is never printed in the command: the command
    prompt would end the quoted argument at the quote and run `&calc` as a second command."""

    def test_held_out(self):
        for path in (r'C:\a"&calc', r'C:\Seed "Data"\ledger', 'C:\\a\tb'):
            with self.subTest(path=path):
                text = cli_nexus.paste_command(cli_nexus._release_parts("sylph_07", path, "mw-main", "p-1"),
                                               windows=True)
                line = text.split("`")[1]
                self.assertNotIn("calc", line)
                self.assertNotIn('"', line)
                self.assertEqual(bare_specials(line), [])
                self.assertEqual(windows_split(line), ["seed", "nexus", "release", "sylph_07", "--ledger=DIR",
                                                       "--deployment", "mw-main", "--packet", "p-1"])
                self.assertIn("DIR: ", text)

    def test_percent_paths_are_placeholders_only_on_windows(self):
        for option, word in (("--ledger", "DIR"), ("--key", "FILE")):
            for path in (r"C:\Seed Data\%SAVE%", r"C:\100%"):
                with self.subTest(option=option, path=path):
                    parts = ["seed", "nexus", f"{option}={path}"]
                    text = cli_nexus.paste_command(parts, windows=True)
                    self.assertEqual(text.split("`")[1], f"seed nexus {option}={word}")
                    self.assertIn(f"{word}: {json.dumps(path)}", text)
                    self.assertIn("type that path", text)
                    self.assertIn("cmd.exe", text)
                    self.assertEqual(cli_nexus.paste_command(parts, windows=False).strip("`"), shlex.join(parts))

    def test_a_path_the_command_prompt_reads_is_still_quoted(self):        # review 6, unchanged
        text = cli_nexus.paste_command(["seed", "nexus", "release", "sylph_07", r"--ledger=C:\Seed&Data\ledger"],
                                       windows=True)
        self.assertEqual(text, r'`seed nexus release sylph_07 "--ledger=C:\Seed&Data\ledger"`')


# ============================================================================================== the documents

class DocumentTests(unittest.TestCase):
    """F-minor 3, S-n2, S-n5, and the ledger format."""

    def test_the_documents(self):
        protocol = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        for words in ("v2 首次發佈", "開發中間版本", "超過 768 個", "PowerShell", "DIR"):
            self.assertIn(words, protocol)
        for gone in ("released_by", "768 個以上", "`None` 底下", "較早版本"):
            self.assertNotIn(gone, protocol)
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        for words in ("first release of v2", "check_record", "paste_command", "_windows_argument",
                      "test_nexus_v2_review7.py", "every deployment that sent it on"):
            self.assertIn(words, invariants)
        for gone in ("_lane", "the latest departure of every avatar"):
            self.assertNotIn(gone, invariants)
        source = (REPO / "sdk" / "python" / "theseed-nexus" / "src" / "theseed" / "nexus" / "exchange.py").read_text(
            encoding="utf-8")
        self.assertNotIn("earlier version", source)
        self.assertNotIn("released_by", source)


if __name__ == "__main__":
    unittest.main()
