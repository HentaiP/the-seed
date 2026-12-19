#!/usr/bin/env python3
"""Seed Nexus v2, the tenth reviews: where the ledger file may be written.

    python sdk/python/tests/test_nexus_v2_review10.py

Function review 9 (two MAJOR, two MINOR) and security review 10 (m1, m2):
- F-M1, S-m1 only JSON's white space (space, tab, carriage return; the line feed ends a line) is passed over between
  and after the lines: a vertical tab, a form feed or any other control character is a damaged line, refused (exit
  status 2, one line naming the line and the character), with or without a line feed after it, in the ledger and in
  the archive alike. `status`, `release`, `status` never leave a ledger they then cannot read.
- F-M2 no write makes the ledger larger than it may be read (64 MiB): an append or a rewrite that would is refused
  before any file is changed (exit status 2, one line saying what to do), an import before it delivers. A ledger of
  exactly 64 MiB still reads.
- F-minor 1 a last line without its line feed that parses but is refused (a repeated key, bytes that are not UTF-8,
  nesting too deep) is called damaged, with its reason, not unfinished.
- F-minor 2, S-m1 the protocol, the invariants and the help say so; `release` is not called a query that makes nothing.
- S-m2 `archived()` gives a line that is a JSON value but not an object as `unreadable_line`.
"""

from __future__ import annotations

import hashlib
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

from test_nexus_v2 import FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, REPO, Keys, export  # noqa: E402
from test_nexus_v2_review9 import ARCHIVE, LEDGER, LedgerDir, line, sealed  # noqa: E402
from theseed.nexus import FileLedger, NexusError, import_avatar  # noqa: E402
from theseed.nexus import store  # noqa: E402
from theseed.nexus.canonical import NotJSON, parse_json  # noqa: E402

OTHER = sealed("wren_02", packet="pk-7")            # a second record, its packet valid for years: nothing is pruned


def digest(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def released_line() -> bytes:
    """The line `release` appends for `sealed()`, as this version writes it (its time as long as any other)."""
    record = {**sealed(), "event": "home_released", "released_at": "2026-12-19T00:00:00Z"}
    del record["recorded_at"]
    return line(record) + b"\n"


def one_line(test: unittest.TestCase, err: str) -> None:
    test.assertEqual(len(err.strip().splitlines()), 1, err)
    test.assertNotIn("Traceback", err)


# ======================================================================================== function review 9, MAJOR 1

class JsonBlanksOnlyTests(unittest.TestCase):
    """F-M1, S-m1: a vertical tab or a form feed is not white space to JSON, nor to the ledger."""

    def test_the_reviewers_case(self):
        for tail in (b"\x0b", b"\x0c", b"\x0b\n", b"\x0c\n", b" \x0b \n"):
            with self.subTest(tail=tail):
                where = LedgerDir(self)
                before = where.write(line(sealed()) + b"\n" + line(OTHER) + b"\n" + tail)
                for command in (where.status, where.release, where.status):
                    code, out, err = command()
                    self.assertEqual((code, out), (2, ""), err)
                    one_line(self, err)
                    self.assertIn("the import ledger is damaged at line 3", err)
                    self.assertIn(f"0x{tail.strip(b' ')[0]:02X}", err)
                self.assertEqual(where.path.read_bytes(), before)                   # never appended to
                self.assertEqual(where.names(), [LEDGER, "nexus-imports.lock"])

    def test_inside_a_line_and_between_lines(self):
        for data in (line(sealed()) + b"\n\x0c\n" + line(OTHER) + b"\n",           # a line of its own
                     line(sealed()) + b"\n\x0b" + line(OTHER) + b"\n",             # before a record
                     line(sealed()) + b"\n" + line(OTHER) + b"\x0c\n"):            # after one
            with self.subTest(data=data[-40:]):
                where = LedgerDir(self)
                where.write(data)
                with self.assertRaises(NexusError) as caught:
                    FileLedger(where.dir).entries()
                self.assertIn("damaged at line 2 (a control character, 0x0", str(caught.exception))

    def test_every_control_character_but_the_blanks(self):
        where = LedgerDir(self)
        for byte in [*range(0x00, 0x20)]:
            if byte in (0x09, 0x0A, 0x0D):
                continue
            with self.subTest(byte=f"0x{byte:02X}"):
                where.write(line(sealed()) + b"\n" + bytes([byte]) + b"\n")
                with self.assertRaises(NexusError) as caught:
                    FileLedger(where.dir).entries()
                self.assertIn(f"damaged at line 2 (a control character, 0x{byte:02X},", str(caught.exception))

    def test_json_blanks_still_pass_status_release_status(self):
        """The blanks JSON allows, with and without a line feed after them: `release` appends, and both reads before
        and after it give the ledger."""
        for tail in (b" ", b"\t", b"\r", b" \t\r", b" \n", b"\t\n", b"\r\n", b" \t\r\n", b"\n \t\r\n"):
            with self.subTest(tail=tail):
                where = LedgerDir(self)
                where.write(line(sealed()) + b"\n" + tail)
                for command in (where.status, where.release, where.status):
                    code, out, err = command()
                    self.assertEqual(code, 0, err)
                data = where.path.read_bytes()
                self.assertTrue(data.endswith(b"\n"))
                self.assertEqual([r["event"] for r in FileLedger(where.dir).entries()],
                                 ["home_sealed", "home_released"])

    def test_the_archive_reads_alike(self):
        where = LedgerDir(self)
        good = sealed(packet="pk-9")
        (where.dir / ARCHIVE).write_bytes(b"\n" + b"\x0b\n" + b"\x0c" + line(good) + b"\n" + b" \t\r\n"
                                          + line(good) + b"\n" + b"\x0b")
        (where.dir / ARCHIVE).chmod(0o600)
        self.assertEqual(FileLedger(where.dir).archived(),
                         [{"unreadable_line": 2}, {"unreadable_line": 3}, good, {"unreadable_line": 6}])


# ======================================================================================= function review 9, MINOR 1

class LastLineReasonTests(unittest.TestCase):
    """F-minor 1: a last line without its line feed that parses but is refused is named for what it is."""

    def test_a_reason_a_line_feed_would_not_mend(self):
        whole = line(OTHER)
        for reason, last in (("a key is repeated", whole.replace(b'{"avatar_id"', b'{"key_id":"k0","avatar_id"')),
                             ("not UTF-8", whole.replace(b'"k1"', b'"k\xff"')),
                             ("nested deeper than 32 levels", b"[" * 40 + b"]" * 40),
                             ("NaN is not a JSON number", b'{"a":NaN}')):
            with self.subTest(reason=reason):
                where = LedgerDir(self)
                before = where.write(line(sealed()) + b"\n" + last)
                for command in (where.status, where.release):
                    code, out, err = command()
                    self.assertEqual((code, out), (2, ""), err)
                    one_line(self, err)
                    self.assertIn(f"damaged at line 2 ({reason}", err)
                    self.assertIn("and it does not end with a line feed", err)
                    self.assertNotIn("unfinished", err)
                self.assertEqual(where.path.read_bytes(), before)

    def test_a_line_cut_off_is_still_unfinished(self):
        where = LedgerDir(self)
        where.write(line(sealed()) + b"\n" + line(OTHER)[:-7])
        code, out, err = where.status()
        self.assertEqual(code, 2, err)
        self.assertIn("last line (2) is unfinished", err)

    def test_not_json_is_its_own_error(self):
        with self.assertRaises(NotJSON):
            parse_json(b'{"a":')
        for refused in (b'{"a":1,"a":2}', b"\xff", b"[" * 40 + b"]" * 40, b"1" * 5000):
            with self.subTest(refused=refused[:12]):
                with self.assertRaises(Exception) as caught:
                    parse_json(refused)
                self.assertNotIsInstance(caught.exception, NotJSON)


# ======================================================================================== function review 9, MAJOR 2

class SizeLimitTests(unittest.TestCase):
    """F-M2: a write never makes the ledger larger than it may be read; one that would changes no file."""

    LIMIT = store.MAX_LEDGER_BYTES

    def _filled(self, size: int) -> LedgerDir:
        """A ledger of exactly `size` bytes: `sealed()`, then a line of spaces (JSON's white space: passed over)."""
        where = LedgerDir(self)
        head = line(sealed()) + b"\n"
        where.write(head + b" " * (size - len(head) - 1) + b"\n")
        self.assertEqual(where.path.stat().st_size, size)
        return where

    def test_at_the_limit_release_is_refused_and_status_still_reads(self):
        where = self._filled(self.LIMIT)                                  # 64 MiB exactly: it reads
        before = digest(where.path)
        code, out, err = where.status()
        self.assertEqual(code, 0, err)
        code, out, err = where.release()
        self.assertEqual((code, out), (2, ""), err)
        one_line(self, err)
        self.assertIn("would be larger than 64 MiB with this record", err)
        self.assertIn("nothing is written", err)
        self.assertIn("never move a line that carries either", err)          # what to do
        self.assertEqual(digest(where.path), before)
        self.assertEqual(where.names(), [LEDGER, "nexus-imports.lock"])
        code, out, err = where.status()
        self.assertEqual(code, 0, err)
        self.assertIn("away", out)

    def test_a_record_that_fills_it_exactly_is_written(self):
        where = self._filled(self.LIMIT - len(released_line()))
        code, out, err = where.release()
        self.assertEqual(code, 0, err)
        self.assertEqual(where.path.stat().st_size, self.LIMIT)            # the line this test expected, exactly
        code, out, err = where.status()
        self.assertEqual(code, 0, err)

    def test_a_rewrite_past_the_limit(self):
        """The first seal superseded: `release` would archive it and rewrite the ledger two bytes longer. Refused:
        neither the ledger nor the archive is written."""
        where = LedgerDir(self)
        newer = {**sealed(packet="pk-2"), "recorded_at": "2026-12-19T00:00:00Z"}
        before = where.write(line(sealed()) + b"\n" + line(newer) + b"\n")
        with mock.patch.object(store, "MAX_LEDGER_BYTES", len(before)):
            code, out, err = where.release()
            self.assertEqual((code, out), (2, ""), err)
            one_line(self, err)
            self.assertIn("would be larger than", err)
            self.assertEqual(where.path.read_bytes(), before)
            self.assertEqual(where.names(), [LEDGER, "nexus-imports.lock"])         # no archive either
            code, out, err = where.status()
            self.assertEqual(code, 0, err)
        code, out, err = where.release()                                             # with room: archived, rewritten
        self.assertEqual(code, 0, err)
        self.assertEqual([r["exported_packet_id"] for r in FileLedger(where.dir).archived()], ["pk-1"])

    @NEEDS_SIGNING
    def test_an_import_delivers_nothing(self):
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        where = LedgerDir(self)
        before = where.path.read_bytes()
        ledger, delivered = FileLedger(where.dir), []
        with mock.patch.object(store, "MAX_LEDGER_BYTES", len(before)), self.assertRaises(NexusError) as caught:
            import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW, deliver=delivered.append)
        self.assertIn("would be larger than", str(caught.exception))
        self.assertEqual(delivered, [])
        self.assertEqual(where.path.read_bytes(), before)
        import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW, deliver=delivered.append)
        self.assertEqual(len(delivered), 1)                                          # the packet can come again

    @NEEDS_SIGNING
    def test_an_export_hands_out_no_packet(self):
        keys = Keys()
        where = LedgerDir(self)
        before = where.write(line(OTHER) + b"\n")              # not the mage's seal: it is at home, not away
        with mock.patch.object(store, "MAX_LEDGER_BYTES", len(before)), self.assertRaises(NexusError) as caught:
            export(MAGE, FANTASY, keys.fantasy, MIST, ledger=FileLedger(where.dir))
        self.assertIn("would be larger than", str(caught.exception))
        self.assertEqual(where.path.read_bytes(), before)
        export(MAGE, FANTASY, keys.fantasy, MIST, ledger=FileLedger(where.dir))     # with room: sealed, recorded
        self.assertEqual([r["avatar_id"] for r in FileLedger(where.dir).entries()], ["wren_02", "sylph_07"])


# ================================================================================================ security review 10

class ArchiveObjectsTests(unittest.TestCase):
    """S-m2: `archived()` returns records only: a JSON value that is not an object is an unreadable line."""

    def test_values_that_are_not_records(self):
        where = LedgerDir(self)
        good = sealed(packet="pk-9")
        (where.dir / ARCHIVE).write_bytes(b"\n123\n[]\n\"text\"\nnull\n" + line(good) + b"\n")
        (where.dir / ARCHIVE).chmod(0o600)
        self.assertEqual(FileLedger(where.dir).archived(),
                         [{"unreadable_line": n} for n in (2, 3, 4, 5)] + [good])


# ================================================================================================ the documents

class DocumentTests(unittest.TestCase):
    """F-minor 2, S-m1: the documents say what the program does."""

    def test_the_documents(self):
        protocol = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        invariants = (REPO / "sdk" / "python" / "INVARIANTS.md").read_text(encoding="utf-8")
        cli = (REPO / "sdk" / "python" / "the-seed" / "src" / "theseed" / "cli" / "nexus.py").read_text(
            encoding="utf-8")
        for words in ("垂直定位", "換頁", "寫入後的大小", "FileLedger.room_for"):
            self.assertTrue(words in protocol, words)                    # the documents are long: no dump
        self.assertFalse("`release`、函式 `is_away`、`away_status`、`release_avatar`、`pending_export`）不建立任何東西"
                         in protocol)
        for words in ("a vertical tab", "larger than it may be read", "test_nexus_v2_review10.py",
                      "JSON's white space", "FileLedger.room_for"):
            self.assertTrue(words in invariants, words)
        self.assertFalse("is refused, whole or not (whole," in invariants)
        for words in ("a vertical tab", "the ledger has no room for its record"):
            self.assertTrue(words in cli, words)


if __name__ == "__main__":
    unittest.main()
