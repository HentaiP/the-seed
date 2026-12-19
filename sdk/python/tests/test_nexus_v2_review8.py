#!/usr/bin/env python3
"""Seed Nexus v2, the eighth reviews: what they found.

    python sdk/python/tests/test_nexus_v2_review8.py

Function review 7 (three MAJOR, two MINOR) and security review 8 (m1-m3), and the maintainer's decision: the ledger
format is strict. Every line is one of the seven kinds of record this version writes, with exactly its fields, each
of its type; anything else (a field missing, of another type or unknown, an `event` this version does not know, a
line that is not an object) refuses the whole ledger in one line that names the line (exit status 2).
- F-M1 an import without `origin_deployment`, `packet_id`, `nonce` or `imported_at` is refused, not read in part.
- F-M2, S-m1 a kind of record this version does not know is refused, whatever it carries (`imported_at`, a
  deployment, a list for one, a home snapshot): it never counts as an arrival or a restore, and never ends in a
  `KeyError` or a `TypeError` (exit 3). The message says a newer version may have written it.
- S-m2 the message for a record that lacks a field says what deleting a deployment's own ledger would do.
- F-minor 1 a path held out of a printed command is shown as a JSON string: a tab and a backslash followed by `t`
  never print alike. S-m3 `_release_command`, which printed without `paste_command`, is gone.
- F-minor 2 the documents say a query may make the lock file, and never changes the ledger or its archive.
- F-M3 (Windows) review 7's tests that make a directory with a tab in its name are skipped on Windows.

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import json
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

from test_nexus_v2 import (FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, REPO, TOWER, Keys, export,  # noqa: E402
                           ledger_import, seed)
from test_nexus_v2_review5 import CommandLineWorld  # noqa: E402
from test_nexus_v2_review6 import three_deployments  # noqa: E402
from theseed.cli import nexus as cli_nexus  # noqa: E402
from theseed.nexus import (FileLedger, MemoryLedger, NexusError, away_status, convert_avatar,  # noqa: E402
                           import_avatar, pending_export, release_avatar)
from theseed.nexus.exchange import (IMPORTED, IMPORTED_V1, RECORD_FIELDS, RESTORED, TIME, LedgerIndex,  # noqa: E402
                                    check_record, record_kind)

NEWER = "a newer version of Nexus may have written this ledger: open it with the same version or a newer one"
DEVELOPMENT = ("unreleased development version", "first release of v2", "delete it (and its archive)",
               "do not delete it", "taken once more", "put that line back as it was")
# The fields that say which kind a record is: without one, it is read as another kind (and refused as that kind).
KIND_FIELDS = ("event", "legacy_integrity", "home_snapshot_id")


def every_kind() -> tuple[dict[str, dict], dict]:
    """One record of each of the seven kinds, as this version writes them, by kind; and an unsigned import."""
    keys = Keys()
    home, visit, tower = MemoryLedger(), MemoryLedger(), MemoryLedger()
    out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)                          # home_sealed
    visiting = import_avatar(out, MIST, keys.trust, visit, deployment_id="mw-main", now=NOW)     # an import
    back = export(visiting.character, MIST, keys.mist, FANTASY, ledger=visit)              # visitor_departed
    release_avatar(visit, "sylph_07", deployment_id="mw-main", now=NOW)                    # visitor_released
    import_avatar(back, FANTASY, keys.trust, home, deployment_id="wr-main", now=NOW)       # a restore
    export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)                                 # sealed again
    release_avatar(home, "sylph_07", deployment_id="wr-main", now=NOW)                     # home_released
    unsigned = export(MAGE, FANTASY, None, MIST, unsigned=True)
    import_avatar(unsigned, MIST, None, visit, deployment_id="mw-main", allow_unsigned=True, now=NOW)
    v1 = convert_avatar({"avatar_id": "pioneer_001", "display_name": "Vanguard", "origin_world": "winged_fantasy_realm",
                         "height_m": 1.74, "skills": {"one_handed_sword": 940}, "titles": [],
                         "exclusive_items_count": 0}, "floating_tower_melee")
    import_avatar(v1, TOWER, None, tower, deployment_id="st-main", allow_unsigned=True, now=NOW)   # a v1 import
    kinds: dict[str, dict] = {}
    for ledger in (home, visit, tower):
        for entry in [*ledger.archived, *ledger.entries]:
            kinds.setdefault(record_kind(entry), dict(entry))
    unsigned_import = next(e for e in visit.entries if e.get("packet_id") == unsigned["packet_id"])
    return kinds, dict(unsigned_import)


def refusal(record: dict) -> str:
    """The message `record`, alone in a ledger, is refused with (the test fails when it is read)."""
    with unittest.TestCase().assertRaises(NexusError) as caught:
        LedgerIndex([record])
    return str(caught.exception)


# ================================================================================================ the strict format

@NEEDS_SIGNING
class StrictRecordTests(unittest.TestCase):
    """The decision: a record of each kind, as this version writes it, has exactly its fields; any change refuses."""

    @classmethod
    def setUpClass(cls):
        cls.kinds, cls.unsigned = every_kind()

    def test_every_kind_is_written_as_the_table_says(self):
        self.assertEqual(sorted(self.kinds), sorted(RECORD_FIELDS))
        for kind, record in self.kinds.items():
            with self.subTest(kind=kind):
                self.assertEqual(sorted(record), sorted(RECORD_FIELDS[kind]))
                check_record(record, "here")
        self.assertEqual(record_kind(self.unsigned), IMPORTED)
        self.assertEqual(self.unsigned["trust"], "unsigned (development mode)")
        check_record(self.unsigned, "here")

    def test_each_field_taken_out(self):
        for kind, record in self.kinds.items():
            for field in record:
                with self.subTest(kind=kind, field=field):
                    message = refusal({k: v for k, v in record.items() if k != field})
                    self.assertIn("the ledger's record 1 (", message)
                    if field not in KIND_FIELDS:
                        self.assertIn(f"({kind}) has no {field}:", message)
                        for words in DEVELOPMENT:
                            self.assertIn(words, message)

    def test_each_field_of_another_type(self):
        for kind, record in self.kinds.items():
            for field in record:
                for value in (7, None, ["wr-second"], {"a": "b"}, True):
                    with self.subTest(kind=kind, field=field, value=value):
                        message = refusal({**record, field: value})
                        if field == "event":
                            self.assertIn("record 1 is a kind of record this version does not know (an event that "
                                          "is not text)", message)
                        else:
                            self.assertIn(f"({kind}) has a field {field} that is not text", message)
                        self.assertNotIn("wr-second", message)               # never a value

    def test_each_time_that_is_not_a_time(self):
        for kind, record in self.kinds.items():
            for field, holds in RECORD_FIELDS[kind].items():
                if holds != TIME:
                    continue
                for value in ("yesterday", "2026-12-19 03:00:00", "2026-02-30T00:00:00Z", "9999-12-31T23:59:59Z"):
                    with self.subTest(kind=kind, field=field, value=value):
                        self.assertIn(f"({kind}) has a field {field} that is not a UTC time", refusal({**record,
                                                                                                       field: value}))

    def test_a_field_this_version_never_writes(self):
        for kind, record in self.kinds.items():
            with self.subTest(kind=kind):
                message = refusal({**record, "released_by": "wr-main"})
                self.assertIn(f"({kind}) holds what this version never writes into it (['released_by'])", message)
                self.assertIn(NEWER, message)
                self.assertIn("unreleased development version", message)

    def test_a_trust_its_kind_never_records(self):
        for kind, trust in ((RESTORED, "unsigned (development mode)"), (IMPORTED, "legacy v1 (development mode)"),
                            (IMPORTED_V1, "signed"), (IMPORTED, "trusted")):
            with self.subTest(kind=kind, trust=trust):
                self.assertIn(f"({kind}) has a trust {kind} never records", refusal({**self.kinds[kind],
                                                                                    "trust": trust}))

    def test_an_unknown_kind(self):
        for event in ("a_later_kind", "", "Home_Sealed", "\u202ehome_sealed"):
            with self.subTest(event=event):
                message = refusal({"event": event, "avatar_id": "sylph_07"})
                self.assertIn("record 1 is a kind of record this version does not know (", message)
                self.assertIn(NEWER, message)
                self.assertNotIn("\u202e", message)                          # shown escaped

    def test_a_line_without_event_or_import_time(self):
        self.assertIn("(an import) has no imported_at, deployment_id, origin_world, trust, packet_id",
                      refusal({"avatar_id": "sylph_07"}))
        self.assertIn("(an import) has no imported_at", refusal({}))

    def test_what_is_not_an_object(self):
        for value in ([], "text", 3, None):
            with self.subTest(value=value):
                self.assertIn("record 1 is not a record (a JSON object): the ledger is damaged there",
                              refusal(value))   # type: ignore[arg-type]

    def test_the_index_looks_up_only_what_every_record_holds(self):
        index = LedgerIndex([self.kinds[IMPORTED], self.kinds[IMPORTED_V1], self.unsigned])
        record = self.kinds[IMPORTED]
        self.assertTrue(index.seen_from("packet_id", record["origin_world"], record["origin_deployment"],
                                        record["packet_id"]))
        self.assertTrue(index.seen("legacy_integrity", self.kinds[IMPORTED_V1]["legacy_integrity"]))
        with self.assertRaises(ValueError):
            index.seen("snapshot_id", "s1")                                 # not a key the index keeps


# ================================================================================================ the reviewers' cases

@NEEDS_SIGNING
class ReviewersCasesTests(unittest.TestCase):
    """F-M1, F-M2, S-m1, S-m2: wr-main sealed, wr-second imported the visitor and sent it on, one ledger. One record
    changed as the reviewers changed it: every operation is refused, nothing recorded, never a KeyError."""

    def setUp(self):
        self.keys, self.deployment_keys, self.trust = three_deployments()
        self.shared = MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=self.shared)      # record 1: home_sealed
        self.visitor = import_avatar(out, FANTASY, self.trust, self.shared, deployment_id="wr-second",
                                     now=NOW).character                                   # record 2: an import
        self.lost = self.send("wr-second")                                                # record 3: departed

    def send(self, at):
        return export(self.visitor, FANTASY, self.deployment_keys[at], FANTASY, ledger=self.shared)

    def assert_refused(self, where: str, *words: str):
        before = [dict(e) for e in self.shared.entries]
        operations = {
            "export": lambda: self.send("wr-third"),
            "export from wr-second": lambda: self.send("wr-second"),
            "export from home": lambda: export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=self.shared),
            "release": lambda: release_avatar(self.shared, "sylph_07", deployment_id="wr-main", now=NOW),
            "release by packet": lambda: release_avatar(self.shared, "sylph_07", deployment_id="wr-second",
                                                        packet_id=self.lost["packet_id"], now=NOW),
            "away_status": lambda: away_status(self.shared, "sylph_07"),
            "pending_export": lambda: pending_export(self.shared, "sylph_07", self.lost["packet_id"]),
            "import": lambda: import_avatar(self.lost, FANTASY, self.trust, self.shared, deployment_id="wr-third",
                                            now=NOW),
        }
        for name, operation in operations.items():
            with self.subTest(operation=name), self.assertRaises(NexusError) as caught:
                operation()
            for said in (where, *words):
                self.assertIn(said, str(caught.exception))
        self.assertEqual(self.shared.entries, before)

    def test_an_import_without_what_the_index_reads(self):                    # F-M1
        for field in ("origin_deployment", "packet_id", "nonce", "imported_at", "expires_at", "trust",
                      "origin_world"):
            with self.subTest(field=field):
                self.setUp()
                self.shared.entries[1].pop(field)
                self.assert_refused(f"record 2 (an import) has no {field}", *DEVELOPMENT)

    def test_a_kind_this_version_does_not_know(self):                         # F-M2, S-m1
        arrival = {k: self.shared.entries[1][k] for k in ("imported_at", "avatar_id", "origin_world", "trust")}
        cases = {
            "an arrival without its deployment": {"event": "a_later_arrival", **arrival},
            "an arrival with one": {"event": "a_later_arrival", **arrival, "deployment_id": "wr-second"},
            "a deployment that is a list": {"event": "a_later_arrival", **arrival, "deployment_id": ["wr-second"]},
            "an event that is a number": {"event": 7, **arrival, "deployment_id": "wr-second"},
        }
        for name, record in cases.items():
            with self.subTest(case=name):
                self.setUp()
                self.shared.entries[1] = record                                # in place of wr-second's import
                self.assert_refused("record 2 is a kind of record this version does not know", NEWER)

    def test_a_kind_that_names_a_snapshot_never_ends_the_away(self):          # F-M2
        sealed = self.shared.entries[0]
        self.shared.entries.append({"event": "a_later_restore", "avatar_id": "sylph_07",
                                    "home_snapshot_id": sealed["snapshot_id"], "imported_at": "2026-12-19T03:00:00Z"})
        self.assert_refused("record 4 is a kind of record this version does not know", NEWER)

    def test_the_command_line_is_exit_2_never_3(self):                       # F-M2: was 3 and KeyError
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        path = world.ledger / "nexus-imports.jsonl"
        row = json.loads(path.read_text(encoding="utf-8").splitlines()[0])
        unknown = {"event": "a_later_arrival", "imported_at": row["recorded_at"], "avatar_id": "sylph_07"}
        path.write_bytes(path.read_bytes() + (json.dumps(unknown) + "\n").encode("utf-8"))
        code, out, err = seed("nexus", "status", "sylph_07", "--ledger", str(world.ledger))
        self.assertEqual((code, out), (2, ""), err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("line 2 is a kind of record this version does not know ('a_later_arrival')", err)
        self.assertNotIn("KeyError", err)


# ================================================================================================ the ledger file

@NEEDS_SIGNING
class StrictLedgerFileTests(unittest.TestCase):
    """The command line: every command that reads the ledger is exit 2, one line naming the line, nothing printed;
    the ledger and its archive untouched, whatever is wrong with line 2."""

    def test_refused_and_untouched(self):
        world = CommandLineWorld(self)
        code, packet, err = seed(*world.export_argv(MAGE, world.main_file))
        self.assertEqual(code, 0, err)
        code, out, err = seed(*world.import_argv(packet, "mw-second"))
        self.assertEqual(code, 0, err)
        code, lost, err = seed(*world.export_argv(json.loads(out)["character"], world.second_file))
        self.assertEqual(code, 0, err)
        path = world.ledger / "nexus-imports.jsonl"
        lines = path.read_bytes().split(b"\n")
        arrival = json.loads(lines[1])
        cases = {
            "an import without its origin's deployment": (
                {k: v for k, v in arrival.items() if k != "origin_deployment"}, "(an import) has no origin_deployment"),
            "an import without its time": (
                {k: v for k, v in arrival.items() if k != "imported_at"}, "(an import) has no imported_at"),
            "a kind not known, without a deployment": (
                {"event": "a_later_arrival", "imported_at": arrival["imported_at"], "avatar_id": "sylph_07"},
                "is a kind of record this version does not know ('a_later_arrival')"),
            "a time that is a number": ({**arrival, "imported_at": 1},
                                        "(an import) has a field imported_at that is not text"),
            "a list": ([arrival], "is not a record (a JSON object)"),
            "a text": ("visitor_departed", "is not a record (a JSON object)"),
        }
        for name, (row, said) in cases.items():
            with self.subTest(case=name):
                lines[1] = json.dumps(row).encode("utf-8")
                path.write_bytes(b"\n".join(lines))
                before = path.read_bytes()
                commands = {
                    "status": ("nexus", "status", "sylph_07", "--ledger", str(world.ledger)),
                    "release": ("nexus", "release", "sylph_07", "--ledger", str(world.ledger), "--deployment",
                                "mw-second", "--packet", json.loads(lost)["packet_id"]),
                    "export": tuple(world.export_argv(MAGE, world.main_file)),
                    "import": tuple(world.import_argv(lost, "mw-main")),
                }
                for command, argv in commands.items():
                    with self.subTest(command=command):
                        code, out, err = seed(*argv)
                        self.assertEqual((code, out), (2, ""), err)
                        self.assertEqual(len(err.strip().splitlines()), 1, err)
                        self.assertIn(f"the ledger's line 2 {said}", err)
                self.assertEqual(path.read_bytes(), before)
                self.assertEqual(sorted(p.name for p in world.ledger.iterdir()),
                                 ["nexus-imports.jsonl", "nexus-imports.lock"])     # no archive either

    def test_a_line_separator_inside_a_record(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        record = ledger_import(origin_world="far\u2028away\x85there")       # text a record may hold
        ledger = FileLedger(tmp / "ledger")
        with ledger.transaction():
            ledger.record(record)
        self.assertIn("\u2028", (tmp / "ledger" / "nexus-imports.jsonl").read_text(encoding="utf-8"))
        self.assertEqual(FileLedger(tmp / "ledger").entries(), [record])     # one line, one record


class WriteGuardTests(unittest.TestCase):
    """A record this version would not read back is never written: in memory or on disk."""

    def test_memory(self):
        ledger = MemoryLedger()
        with ledger.transaction():
            with self.assertRaises(NexusError) as caught:
                ledger.record({**ledger_import(), "nonce": None})
        self.assertIn("a record about to be written (an import) has a field nonce that is not text, which this "
                      "version could not read back: nothing is recorded", str(caught.exception))
        self.assertEqual(ledger.entries, [])

    def test_file(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        ledger = FileLedger(tmp / "ledger")
        with ledger.transaction():
            ledger.record(ledger_import())
            with self.assertRaises(NexusError):
                ledger.record({"event": "a_later_kind", "avatar_id": "sylph_07"})
        self.assertEqual(FileLedger(tmp / "ledger").entries(), [ledger_import()])


# ================================================================================================ printed paths

class ShownPathTests(unittest.TestCase):
    """F-minor 1: a tab and a backslash followed by `t`, in either order, print as two paths; each reads back (as
    JSON) to its own. S-m3: no command is printed without `paste_command`."""

    @staticmethod
    def shown(text: str) -> str:
        return text.split("(DIR: ", 1)[1].split(": type that path in yourself", 1)[0]

    def test_swapped(self):
        for windows, pair in ((False, ("/srv/a\tb\\tc", "/srv/a\\tb\tc")),
                              (True, ("C:\\a\tb\\tc", "C:\\a\\tb\tc")),
                              (False, ("/srv/\u202eone\\u202e", "/srv/\\u202eone\u202e"))):
            with self.subTest(windows=windows, pair=pair):
                texts = [cli_nexus.paste_command(cli_nexus._release_parts("sylph_07", path, "mw-main", "p-1"),
                                                 windows=windows) for path in pair]
                self.assertNotEqual(texts[0], texts[1])
                for path, text in zip(pair, texts):
                    self.assertEqual(json.loads(self.shown(text)), path)
                    self.assertEqual(len(text.splitlines()), 1)
                    self.assertNotIn("\t", text)
                    self.assertNotIn("\u202e", text)

    def test_a_windows_quote_reads_back(self):
        text = cli_nexus.paste_command(cli_nexus._release_parts("sylph_07", 'C:\\a"&calc', "mw-main", "p-1"),
                                       windows=True)
        self.assertEqual(json.loads(self.shown(text)), 'C:\\a"&calc')
        self.assertNotIn("calc", text.split("`")[1])

    def test_no_command_is_printed_another_way(self):
        self.assertFalse(hasattr(cli_nexus, "_release_command"))
        source = (REPO / "sdk" / "python" / "the-seed" / "src" / "theseed" / "cli" / "nexus.py").read_text(
            encoding="utf-8")
        self.assertEqual(source.count("command_line(shown"), 1)              # only inside paste_command
        self.assertEqual(source.count("paste_command("), 3)                  # its definition and its two callers


# ================================================================================================ the documents

class DocumentTests(unittest.TestCase):
    """The protocol and the invariants say what the code does."""

    def test_the_documents(self):
        protocol = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        for words in ("完全嚴格", "record_kind", "相同或更新的版本", "**不要刪**", "JSON 字串", "nexus-imports.lock",
                      "`home_world`、`home_deployment`", "`origin_key_id`", "`legacy_integrity`", "封存檔不檢查"):
            self.assertIn(words, protocol)
        for gone in ("一律保留，過期也不清", "不檢查，照下面的規則保留", "以跳脫寫法顯示", "IMPORT_FIELDS"):
            self.assertNotIn(gone, protocol)
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        for words in ("TRUST_LEVELS", "record_kind", "_checked_for_writing", "_shown_path", "test_nexus_v2_review8.py",
                      "making `nexus-imports.lock` when it is missing", "never changes the ledger or its archive"):
            self.assertIn(words, invariants)
        for gone in ("A record whose `event` this version does not know is kept",
                     "makes nothing, not even the lock file: a directory"):
            self.assertNotIn(gone, invariants)
        source = (REPO / "sdk" / "python" / "theseed-nexus" / "src" / "theseed" / "nexus" / "exchange.py").read_text(
            encoding="utf-8")
        for gone in ("\nIMPORT_FIELDS", '.get("event")', 'entry.get("origin_world")', 'latest.get('):
            self.assertNotIn(gone, source)
        store = (REPO / "sdk" / "python" / "theseed-nexus" / "src" / "theseed" / "nexus" / "store.py").read_text(
            encoding="utf-8")
        self.assertNotIn("splitlines()\n        for number, line in enumerate(lines", store)
        api = (REPO / "kernel" / "skills" / "the-seed-kernel" / "references" / "sdk-api.md").read_text(encoding="utf-8")
        self.assertIn("RECORD_FIELDS", api)


if __name__ == "__main__":
    unittest.main()
