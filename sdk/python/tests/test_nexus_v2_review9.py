#!/usr/bin/env python3
"""Seed Nexus v2, the ninth reviews: what they found in the layer that reads the ledger file.

    python sdk/python/tests/test_nexus_v2_review9.py

Function review 8 (two MAJOR, two MINOR) and security review 9 (n1-n5):
- F-M1, S-n1 a ledger whose last line does not end with a line feed is refused (exit status 2, one line naming the
  line) by every command, `status` and `release` included, and is left as it was: the next record is never written
  onto that line, and the line is never mended quietly. Every write ends with a line feed.
- F-M2, S-n3 every line is read as strictly as a packet (`canonical.parse_json`): a repeated key (two `event`s), bytes
  that are not UTF-8, nesting deeper than `MAX_DEPTH` (a `RecursionError` on Python 3.11, before), NaN or Infinity,
  an unpaired surrogate: one line, exit status 2, the line named, never exit 3.
- F-minor 1, S-n5 the archive is split at line feeds only, and read as strictly.
- F-minor 2 the documents no longer say a `release` that succeeds leaves the ledger as it was.
- S-n2 a transaction checks each record once, not once for every step that reads it.
- S-n4 an import's record is checked before the character is delivered.
"""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

sys.dont_write_bytecode = True

from test_nexus_v2 import (FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, REPO, Keys, export,  # noqa: E402
                           ledger_import, seed)
from theseed.nexus import FileLedger, MemoryLedger, NexusError, import_avatar  # noqa: E402
from theseed.nexus import exchange  # noqa: E402
from theseed.nexus.canonical import MAX_DEPTH  # noqa: E402
from theseed.nexus.exchange import IMPORTED, RECORD_FIELDS, TEXT  # noqa: E402

LEDGER = "nexus-imports.jsonl"
ARCHIVE = "nexus-archive.jsonl"


def sealed(avatar: str = "sylph_07", deployment: str = "wr-main", packet: str = "pk-1") -> dict:
    """A `home_sealed` record as this version writes it: the avatar away, its packet valid for years yet."""
    return {"event": "home_sealed", "recorded_at": "2026-12-18T00:00:00Z", "avatar_id": avatar,
            "deployment_id": deployment, "snapshot_id": f"s-{packet}", "sealed_at": "2026-12-18T00:00:00Z",
            "key_id": "k1", "exported_packet_id": packet, "target_world": "mistweir-example",
            "expires_at": "2099-01-01T00:00:00Z"}


def line(record) -> bytes:
    return json.dumps(record, sort_keys=True, separators=(",", ":")).encode("utf-8")


class LedgerDir:
    """A ledger directory written as the test says, byte for byte (0700, the file 0600, as `FileLedger` makes it)."""

    def __init__(self, test: unittest.TestCase):
        self.tmp = Path(tempfile.mkdtemp())
        test.addCleanup(shutil.rmtree, self.tmp, True)
        self.dir = self.tmp / "ledger"
        ledger = FileLedger(self.dir)
        with ledger.transaction():
            ledger.record(sealed())                       # made as this version makes it: private, its lock
        self.path = self.dir / LEDGER

    def write(self, data: bytes) -> bytes:
        self.path.write_bytes(data)
        return data

    def names(self) -> list[str]:
        return sorted(p.name for p in self.dir.iterdir())

    def status(self) -> tuple[int, str, str]:
        return seed("nexus", "status", "sylph_07", "--ledger", str(self.dir))

    def release(self) -> tuple[int, str, str]:
        return seed("nexus", "release", "sylph_07", "--ledger", str(self.dir), "--deployment", "wr-main")


# ======================================================================================== function review 8, MAJOR 1

class NoFinalLineFeedTests(unittest.TestCase):
    """F-M1, S-n1: a last line without a line feed refuses the ledger; nothing is appended to it, nothing mended."""

    SAID = "the import ledger's last line (2) does not end with a line feed"

    def test_the_reviewers_case(self):
        where = LedgerDir(self)
        before = where.write(line(ledger_import()) + b"\n" + line(sealed()))       # whole, but no line feed
        for command in (where.status, where.release, where.status):
            code, out, err = command()
            self.assertEqual((code, out), (2, ""), err)
            self.assertEqual(len(err.strip().splitlines()), 1, err)
            self.assertIn(self.SAID, err)
            self.assertIn("end the file with a line feed", err)
        self.assertEqual(where.path.read_bytes(), before)                            # never mended, never appended
        self.assertEqual(where.names(), [LEDGER, "nexus-imports.lock"])              # no archive either

    def test_once_the_line_feed_is_there(self):
        where = LedgerDir(self)
        where.write(line(ledger_import()) + b"\n" + line(sealed()) + b"\n")
        code, out, err = where.status()
        self.assertEqual(code, 0, err)
        code, out, err = where.release()
        self.assertEqual(code, 0, err)
        code, out, err = where.status()
        self.assertEqual(code, 0, err)
        rows = where.path.read_bytes().split(b"\n")
        self.assertEqual(rows[-1], b"")
        self.assertEqual([json.loads(r)["event"] for r in rows[:-1] if b'"event"' in r],
                         ["home_sealed", "home_released"])

    def test_every_operation_refuses_it(self):
        where = LedgerDir(self)
        before = where.write(where.path.read_bytes().rstrip(b"\n"))
        ledger = FileLedger(where.dir)
        for name, call in (("entries", ledger.entries), ("archived", ledger.archived),
                           ("record", lambda: self._record(ledger))):
            with self.subTest(operation=name):
                with self.assertRaises(NexusError) as caught:
                    call()
                self.assertIn("the import ledger's last line (1) does not end with a line feed", str(caught.exception))
        self.assertEqual(where.path.read_bytes(), before)

    @staticmethod
    def _record(ledger: FileLedger) -> None:
        with ledger.transaction():
            ledger.record(ledger_import())

    def test_a_carriage_return_is_not_a_line_feed(self):
        where = LedgerDir(self)
        where.write(line(sealed()) + b"\r")
        with self.assertRaises(NexusError) as caught:
            FileLedger(where.dir).entries()
        self.assertIn("last line (1) does not end with a line feed", str(caught.exception))
        where.write(line(sealed()) + b"\r\n")                                          # a CRLF ledger still reads
        self.assertEqual(FileLedger(where.dir).entries(), [sealed()])

    def test_blanks_after_the_last_line_feed(self):
        where = LedgerDir(self)
        where.write(line(sealed()) + b"\n  \t")                     # nothing a record could be written onto
        self.assertEqual(FileLedger(where.dir).entries(), [sealed()])

    def test_an_unfinished_last_line_is_still_called_so(self):
        where = LedgerDir(self)
        where.write(line(sealed()) + b"\n" + line(ledger_import())[:-5])
        with self.assertRaises(NexusError) as caught:
            FileLedger(where.dir).entries()
        self.assertIn("last line (2) is unfinished", str(caught.exception))
        self.assertIn("ending it with a line feed", str(caught.exception))

    def test_every_write_ends_with_a_line_feed(self):
        where = LedgerDir(self)
        ledger = FileLedger(where.dir)
        self.assertTrue(where.path.read_bytes().endswith(b"\n"))                     # the first record
        with ledger.transaction():
            ledger.record(ledger_import("bbb"))                                      # appended
        self.assertTrue(where.path.read_bytes().endswith(b"\n"))
        with ledger.transaction():
            ledger.record({**sealed(packet="pk-2"), "recorded_at": "2026-12-19T00:00:00Z"})
        with ledger.transaction():
            ledger.prune(NOW)                                        # the first seal superseded: archived
            ledger.record(ledger_import("ccc"))                      # the ledger rewritten
        self.assertTrue(where.path.read_bytes().endswith(b"\n"))
        self.assertTrue((where.dir / ARCHIVE).read_bytes().endswith(b"\n"))
        self.assertEqual([r["exported_packet_id"] for r in ledger.archived()], ["pk-1"])


# ======================================================================================== function review 8, MAJOR 2

class StrictLineTests(unittest.TestCase):
    """F-M2, S-n3: each line read as strictly as a packet. One line, exit status 2, the line named; the ledger as it
    was; never exit 3, never a `RecursionError`."""

    def cases(self) -> dict[str, bytes]:
        record = line(sealed())
        deep = b'{"a":' + b"[" * 200_000 + b"]" * 200_000 + b"}"
        return {
            # the reviewer's case: an event not known, then home_sealed; json.loads kept the last, so it read as away
            "two events": record.replace(b'{"avatar_id"', b'{"event":"a_later_kind","avatar_id"'),
            "a repeated key, the first of another type": record.replace(b'{"avatar_id"', b'{"key_id":7,"avatar_id"'),
            "a repeated key, the same value": record.replace(b'{"avatar_id"', b'{"key_id":"k1","avatar_id"'),
            "bytes that are not UTF-8": record.replace(b'"k1"', b'"k\xff1"'),
            "an overlong encoding": record.replace(b'"k1"', b'"k\xc0\xb11"'),
            "an encoded surrogate": record.replace(b'"k1"', b'"k\xed\xa0\x801"'),
            "an unpaired surrogate escape": record.replace(b'"k1"', b'"k\\ud8001"'),
            f"nested deeper than {MAX_DEPTH}": deep,
            "nested just past the limit": b'{"a":' + b"[" * MAX_DEPTH + b"]" * MAX_DEPTH + b"}",
            "NaN": record.replace(b'"k1"', b"NaN"),
            "Infinity": record.replace(b'"k1"', b"Infinity"),
            "-Infinity": record.replace(b'"k1"', b"-Infinity"),
            "two documents": record + b" " + record,
        }

    def test_the_file_ledger(self):
        for name, bad in self.cases().items():
            with self.subTest(case=name):
                where = LedgerDir(self)
                before = where.write(line(ledger_import()) + b"\n" + bad + b"\n" + line(sealed(packet="pk-3")) + b"\n")
                with self.assertRaises(NexusError) as caught:
                    FileLedger(where.dir).entries()
                said = str(caught.exception)
                self.assertTrue(said.startswith("the import ledger is damaged at line 2 ("), said)
                self.assertIn("put that line back as it was", said)
                self.assertNotIn("\n", said)
                self.assertEqual(where.path.read_bytes(), before)

    def test_the_command_line(self):
        for name, bad in self.cases().items():
            with self.subTest(case=name):
                where = LedgerDir(self)
                before = where.write(line(ledger_import()) + b"\n" + bad + b"\n")
                for command in (where.status, where.release):
                    code, out, err = command()
                    self.assertEqual((code, out), (2, ""), err)
                    self.assertEqual(len(err.strip().splitlines()), 1, err)
                    self.assertIn("the import ledger is damaged at line 2", err)
                    for leaked in ("RecursionError", "system error", "Traceback", "\udcff"):
                        self.assertNotIn(leaked, err)
                self.assertEqual(where.path.read_bytes(), before)
                self.assertEqual(where.names(), [LEDGER, "nexus-imports.lock"])

    def test_what_each_says(self):
        expected = {"two events": "a key is repeated", "bytes that are not UTF-8": "not UTF-8",
                    f"nested deeper than {MAX_DEPTH}": f"nested deeper than {MAX_DEPTH} levels",
                    "NaN": "NaN is not a JSON number", "Infinity": "Infinity is not a JSON number",
                    "two documents": "not one valid JSON document"}
        cases = self.cases()
        for name, why in expected.items():
            with self.subTest(case=name):
                where = LedgerDir(self)
                where.write(cases[name] + b"\n")
                with self.assertRaises(NexusError) as caught:
                    FileLedger(where.dir).entries()
                self.assertIn(f"damaged at line 1 ({why})", str(caught.exception))

    def test_a_deep_line_in_a_fresh_interpreter(self):
        """Where `json.loads` overflows the stack (Python 3.11: `RecursionError`), the default recursion limit."""
        import subprocess
        where = LedgerDir(self)
        where.write(b"[" * 100_000 + b"]" * 100_000 + b"\n")
        src = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
        probe = ("import sys; sys.path[:0] = sys.argv[2:]; from theseed.nexus import FileLedger, NexusError\n"
                 "try:\n    FileLedger(sys.argv[1]).entries()\nexcept NexusError as exc:\n    print(exc)\n")
        done = subprocess.run([sys.executable, "-I", "-c", probe, str(where.dir), *src], capture_output=True,
                              text=True, timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr)
        self.assertIn(f"damaged at line 1 (nested deeper than {MAX_DEPTH} levels)", done.stdout)

    def test_the_depth_a_record_may_reach(self):
        where = LedgerDir(self)
        where.write(b'{"a":' + b"[" * (MAX_DEPTH - 1) + b"]" * (MAX_DEPTH - 1) + b"}\n")
        with self.assertRaises(NexusError) as caught:              # parsed, then refused as no record of this version
            FileLedger(where.dir).entries()
        self.assertIn("the ledger's line 1", str(caught.exception))
        self.assertNotIn("is damaged at line", str(caught.exception))

    def test_a_bracket_inside_a_text(self):
        record = sealed(packet="[{" * 40)                           # brackets in a text are no nesting
        where = LedgerDir(self)
        where.write(line(record) + b"\n")
        self.assertEqual(FileLedger(where.dir).entries(), [record])


# ======================================================================================== function review 8, MINOR 1

class ArchiveTests(unittest.TestCase):
    """F-minor 1, S-n5: the archive is split at line feeds only, and each line read as strictly as the ledger's."""

    def test_a_line_separator_inside_an_archived_record(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        ledger = FileLedger(tmp / "ledger")
        released = {"event": "visitor_released", "released_at": "2026-12-18T01:00:00Z", "avatar_id": "sylph_07",
                    "deployment_id": "mw-main", "departed_at": "2026-12-18T00:00:00Z",
                    "exported_packet_id": "pk-1", "target_world": "far\u2028away\x85there",
                    "expires_at": "2099-01-01T00:00:00Z"}
        with ledger.transaction():
            ledger.record(released)
        with ledger.transaction():
            ledger.prune(NOW)                                        # a release is archived at once
            ledger.record(ledger_import())
        self.assertIn("\u2028", (tmp / "ledger" / ARCHIVE).read_text(encoding="utf-8"))
        self.assertEqual(ledger.archived(), [released])               # one record, not three unreadable lines

    def test_a_line_that_does_not_read_strictly(self):
        where = LedgerDir(self)
        good = sealed(packet="pk-9")
        (where.dir / ARCHIVE).write_bytes(
            b"\n" + line(good).replace(b'{"avatar_id"', b'{"key_id":"k0","avatar_id"') + b"\n"     # a repeated key
            + line(good).replace(b'"k1"', b'"k\xff"') + b"\n" + b"[" * 1000 + b"\n" + line(good) + b"\n")
        (where.dir / ARCHIVE).chmod(0o600)
        self.assertEqual(FileLedger(where.dir).archived(),
                         [{"unreadable_line": 2}, {"unreadable_line": 3}, {"unreadable_line": 4}, good])


# ================================================================================================ security review 9

class CheckedOnceTests(unittest.TestCase):
    """S-n2: a transaction reads, prunes, indexes and appends with each record checked once (and the new one once)."""

    def test_file(self):
        where = LedgerDir(self)
        rows = [sealed(f"av_{i:03d}", packet=f"pk-{i}") for i in range(50)]
        where.write(b"".join(line(r) + b"\n" for r in rows))
        real = exchange._record_problem
        with mock.patch.object(exchange, "_record_problem", side_effect=real) as counted:
            ledger = FileLedger(where.dir)
            with ledger.transaction():
                ledger.prune(NOW)
                ledger.record(ledger_import())
        self.assertEqual(counted.call_count, len(rows) + 1)

    def test_memory(self):
        ledger = MemoryLedger([sealed(f"av_{i:03d}", packet=f"pk-{i}") for i in range(50)])
        real = exchange._record_problem
        with mock.patch.object(exchange, "_record_problem", side_effect=real) as counted:
            with ledger.transaction():
                ledger.prune(NOW)
                ledger.record(ledger_import())
        self.assertEqual(counted.call_count, 51)

    def test_the_public_functions_still_check(self):
        for call in (lambda e: exchange.LedgerIndex(e), lambda e: exchange.split_entries(e, NOW)):
            with self.assertRaises(NexusError):
                call([sealed(), {**sealed(), "key_id": 7}])


@NEEDS_SIGNING
class CheckedBeforeDeliveryTests(unittest.TestCase):
    """S-n4: an import whose record could not be written delivers nothing (a program error, made here on purpose)."""

    def test_nothing_delivered(self):
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        ledger, delivered = MemoryLedger(), []
        stricter = {**RECORD_FIELDS, IMPORTED: {**RECORD_FIELDS[IMPORTED], "a_later_field": TEXT}}
        with mock.patch.object(exchange, "RECORD_FIELDS", stricter), self.assertRaises(NexusError) as caught:
            import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW, deliver=delivered.append)
        self.assertIn("could not read back: nothing is recorded", str(caught.exception))
        self.assertEqual((delivered, ledger.entries), ([], []))
        import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW, deliver=delivered.append)
        self.assertEqual((len(delivered), len(ledger.entries)), (1, 1))     # the packet can come again


# ================================================================================================ the documents

class DocumentTests(unittest.TestCase):
    """F-minor 2 and the strict reading of a line, in the protocol, the invariants and the command's help."""

    def test_the_documents(self):
        protocol = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        cli = (REPO / "sdk" / "python" / "the-seed" / "src" / "theseed" / "cli" / "nexus.py").read_text(
            encoding="utf-8")
        for words in ("重複的鍵", "不是 UTF-8", "NaN", "換行字元（LF）結尾", "`release` 成功時"):
            self.assertIn(words, protocol)
        for words in ("a repeated key", "not UTF-8", "does not end with a line feed", "test_nexus_v2_review9.py",
                      "a `release` that succeeds"):
            self.assertIn(words, invariants)
        self.assertNotIn("Neither changes the ledger or its archive", cli)
        self.assertIn("a repeated key", cli)
        for text in (protocol, invariants, cli):
            self.assertNotIn("`status` 與 `release` 都不改動", text)


if __name__ == "__main__":
    unittest.main()
