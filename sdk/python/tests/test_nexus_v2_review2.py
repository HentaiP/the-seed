#!/usr/bin/env python3
"""Seed Nexus v2, review round 2: the functional review's MAJOR and MINOR items and the security review's N1-N8.

    python sdk/python/tests/test_nexus_v2_review2.py

Each class names the item it reproduces. The signing tests need `cryptography` (CI installs it); without it they are
skipped.
"""

from __future__ import annotations

import contextlib
import copy
import errno
import io
import json
import os
import shutil
import sys
import tempfile
import unittest
from datetime import datetime, timedelta, timezone
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

sys.dont_write_bytecode = True

import yaml  # noqa: E402

from test_nexus_v2 import (EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, PROFILES, Keys, export,  # noqa: E402
                           ledger_import, seed)
from theseed.nexus import (ImportRefused, MemoryLedger, NexusError, ProfileError, audit_problem,  # noqa: E402
                           check_packet_v2, import_avatar, load_domains, verify_packet)
from theseed.nexus.profiles import Profile, parse_domains, parse_profile  # noqa: E402

WRONG_KINDS = (None, False, True, 0, 2, 1.5, "", "x", "melee", [], ["melee"], [["melee"]], [None], {}, {"a": 1},
               {"min": "1", "max": 2})


def _profile_doc(name: str = "standard_melee_v1") -> dict:
    return yaml.safe_load((PROFILES / f"{name}.yaml").read_text(encoding="utf-8"))


def _paths(value, prefix=()):
    """Every path into a parsed document (dict keys and list indexes)."""
    yield prefix
    if isinstance(value, dict):
        for key, item in value.items():
            yield from _paths(item, prefix + (key,))
    elif isinstance(value, list):
        for index, item in enumerate(value):
            yield from _paths(item, prefix + (index,))


def _replaced(doc, path, value):
    doc = copy.deepcopy(doc)
    if not path:
        return value
    holder = doc
    for step in path[:-1]:
        holder = holder[step]
    holder[path[-1]] = value
    return doc


# --------------------------------------------------------------------------------------------------- A: MAJOR 2

class MapCollisionTests(unittest.TestCase):
    """MAJOR 2: a map entry may not take the name a domain keeps by default_ratio."""

    def setUp(self):
        self.domains = load_domains(PROFILES)

    def test_a_map_entry_onto_a_default_kept_name_is_refused(self):
        doc = _profile_doc()
        doc["skills"]["map"]["one_handed_sword"] = {"local": "cooking", "ratio": 0.85}
        with self.assertRaises(ProfileError) as caught:
            parse_profile(doc, "standard_melee_v1", self.domains)
        self.assertIn("two domains would become the local skill cooking", str(caught.exception))

    def test_the_reviewers_profile_fails_the_audit(self):
        doc = _profile_doc()
        doc["skills"]["map"]["one_handed_sword"] = {"local": "cooking", "ratio": 0.85}
        with tempfile.TemporaryDirectory() as tmp:
            shutil.copy(PROFILES / "domains.yaml", tmp)
            (Path(tmp) / "standard_melee_v1.yaml").write_text(yaml.safe_dump(doc), encoding="utf-8")
            problem = audit_problem("standard_melee_v1", Path(tmp))
        self.assertIsNotNone(problem)
        self.assertIn("cooking", problem)

    def test_the_name_is_free_once_its_own_domain_is_mapped_suspended_or_no_default(self):
        for label, change in (
                ("cooking mapped elsewhere", lambda d: d["skills"]["map"].update(cooking={"local": "chef", "ratio": 1})),
                ("cooking suspended", lambda d: d["skills"]["suspend"]["domains"].append("cooking")),
                ("crafting suspended", lambda d: d["skills"]["suspend"]["categories"].append("crafting")),
                ("no default ratio", lambda d: d["skills"].update(default_ratio=None))):
            with self.subTest(label):
                doc = _profile_doc()
                doc["skills"]["map"]["one_handed_sword"] = {"local": "cooking", "ratio": 0.85}
                change(doc)
                profile = parse_profile(doc, "standard_melee_v1", self.domains)
                self.assertEqual(profile.domain_of("cooking"), "one_handed_sword")

    def test_identity_maps_and_swaps_stay_valid(self):
        doc = _profile_doc()
        doc["skills"]["map"]["cooking"] = {"local": "mining", "ratio": 0.5}
        doc["skills"]["map"]["mining"] = {"local": "cooking", "ratio": 0.5}
        profile = parse_profile(doc, "standard_melee_v1", self.domains)
        self.assertEqual((profile.domain_of("cooking"), profile.domain_of("mining")), ("mining", "cooking"))


# --------------------------------------------------------------------------------------------------- A: MAJOR 3

class WrongKindTests(unittest.TestCase):
    """MAJOR 3: a value of the wrong kind is a ProfileError: never read as something else, never a TypeError."""

    def setUp(self):
        self.domains = load_domains(PROFILES)

    def test_the_two_reproductions(self):
        doc = _profile_doc()
        doc["skills"]["suspend"]["domains"] = False
        with self.assertRaises(ProfileError) as caught:
            parse_profile(doc, "standard_melee_v1", self.domains)
        self.assertIn("skills.suspend.domains", str(caught.exception))
        listed = yaml.safe_load((PROFILES / "domains.yaml").read_text(encoding="utf-8"))
        listed["domains"]["one_handed_sword"]["category"] = ["melee"]
        with self.assertRaises(ProfileError) as caught:
            parse_domains(listed)
        self.assertIn("one_handed_sword", str(caught.exception))

    def test_null_or_false_is_no_empty_list_or_map(self):
        for path in (("skills", "map"), ("skills", "suspend"), ("skills", "suspend", "categories"),
                     ("skills", "suspend", "domains")):
            for value in (None, False, 0, ""):
                with self.subTest(path=path, value=value):
                    with self.assertRaises(ProfileError):
                        parse_profile(_replaced(_profile_doc(), path, value), "standard_melee_v1", self.domains)

    def test_every_field_of_a_profile_given_every_wrong_kind(self):
        for name in ("standard_melee_v1", "winged_fantasy_realm", "social_crafting_v1"):
            base = _profile_doc(name)
            for path in _paths(base):
                for value in WRONG_KINDS:
                    with self.subTest(name=name, path=path, value=value):
                        try:
                            result = parse_profile(_replaced(base, path, value), name, self.domains)
                        except ProfileError:
                            continue
                        self.assertIsInstance(result, Profile)

    def test_every_field_of_the_domain_list_given_every_wrong_kind(self):
        base = yaml.safe_load((PROFILES / "domains.yaml").read_text(encoding="utf-8"))
        for path in _paths(base):
            for value in WRONG_KINDS:
                with self.subTest(path=path, value=value):
                    try:
                        parse_domains(_replaced(base, path, value))
                    except ProfileError:
                        pass


# --------------------------------------------------------------------------------------------------- A: MAJOR 4

class ExchangeNeedsAProfileTests(unittest.TestCase):
    """MAJOR 4: a pack that turns exchange on fails the strict audit unless export and import could use it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.pack = self.tmp / "pack"
        shutil.copytree(EXAMPLE, self.pack)
        self.manifest = self.pack / "world-pack.yaml"
        self.text = self.manifest.read_text(encoding="utf-8")

    def audit(self) -> tuple[int, str]:
        code, out, err = seed("audit", str(self.pack), "--strict")
        return code, out + err

    def test_exchange_on_without_a_profile_fails_the_strict_audit(self):
        self.manifest.write_text(self.text.replace('  conversion_profile: "standard_melee_v1"\n', ""), encoding="utf-8")
        code, out = self.audit()
        self.assertEqual(code, 1, out)
        self.assertIn("## \u2717 nexus conversion profile", out)
        self.assertIn("names no conversion_profile", out)
        from theseed.nexus import read_world
        with self.assertRaises(NexusError):
            read_world(self.pack)                                        # what the audit now says first

    def test_one_switch_on_is_enough(self):
        text = self.text.replace('  conversion_profile: "standard_melee_v1"\n', "")
        self.manifest.write_text(text.replace("accepts_inbound_avatars: true", "accepts_inbound_avatars: false"),
                                 encoding="utf-8")
        code, out = self.audit()
        self.assertEqual(code, 1, out)
        self.assertIn("(exports_outbound_avatars)", out)

    def test_exchange_off_needs_no_profile(self):
        text = self.text.replace('  conversion_profile: "standard_melee_v1"\n', "")
        text = text.replace("accepts_inbound_avatars: true", "accepts_inbound_avatars: false")
        self.manifest.write_text(text.replace("exports_outbound_avatars: true", "exports_outbound_avatars: false"),
                                 encoding="utf-8")
        code, out = self.audit()
        self.assertEqual(code, 0, out)
        self.assertNotIn("nexus conversion profile", out)

    def test_a_world_id_export_and_import_cannot_use_fails_too(self):
        self.manifest.write_text(self.text.replace('world_id: "mistweir-example"', 'world_id: "Mist Weir"'),
                                 encoding="utf-8")
        self.assertNotEqual(self.text, self.manifest.read_text(encoding="utf-8"))
        code, out = self.audit()
        self.assertEqual(code, 1, out)
        self.assertIn("world_id must match", out)

    def test_the_audit_and_nexus_agree_on_the_id_form(self):
        from theseed.nexus.packet import ID_RE
        from theseed.pack.auditing import EXCHANGE_ID_RE
        self.assertEqual(EXCHANGE_ID_RE.pattern, ID_RE.pattern)


# --------------------------------------------------------------------------------------------------- A: MAJOR 5, MINOR

@NEEDS_SIGNING
class KeygenOutputTests(unittest.TestCase):
    """MAJOR 5: the trust-list entry keygen prints is written by a serializer: every id reads back as written."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_ids_yaml_would_read_as_other_types_read_back_as_text(self):
        from theseed.nexus import read_trust
        worlds = ["yes", "no", "on", "off", "null", "true", "123", "0x1f", "1e3", "1.0", "0o17", "1_000",
                  "2026-12-19", "mistweir-example"]
        argv = ["nexus", "keygen", "--keys", str(self.tmp / "keys"), "--deployment", "123", "--key-id", "yes"]
        for world in worlds:
            argv += ["--world", world]
        code, out, err = seed(*argv)
        self.assertEqual(code, 0, err)
        trust_file = self.tmp / "trust.yaml"
        trust_file.write_text(out, encoding="utf-8")
        trust = read_trust(trust_file)
        entry = trust.find("123", "yes")
        self.assertIsNotNone(entry, out)
        self.assertEqual(entry.world_ids, frozenset(worlds))
        character = self.tmp / "character.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        code, packet, err = seed("nexus", "export", str(character), "--pack", str(EXAMPLE), "--key",
                                 str(self.tmp / "keys" / "yes.key"), "--ledger", str(self.tmp / "ledger"),
                                 "--target-world", "mistweir-example")
        self.assertEqual(code, 0, err)
        (self.tmp / "packet.json").write_text(packet, encoding="utf-8")
        code, out, err = seed("nexus", "verify", str(self.tmp / "packet.json"), "--trust", str(trust_file))
        self.assertEqual(code, 0, err)                                   # the printed entry is usable as it is

    def test_a_key_that_cannot_be_written_is_a_system_error(self):
        from theseed.fs import SaveRoot
        with mock.patch.object(SaveRoot, "publish", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            code, out, err = seed("nexus", "keygen", "--keys", str(self.tmp / "keys"), "--deployment", "d1",
                                  "--world", "w1")
        self.assertEqual((code, out), (3, ""))
        self.assertIn("system error", err)
        self.assertIn("No space left on device", err)
        self.assertEqual(len(err.strip().splitlines()), 1)


class HelpTests(unittest.TestCase):
    """MINOR: what the help says is what the commands do."""

    def help(self, *argv) -> str:
        code, out, err = seed("nexus", *argv, "--help")
        self.assertEqual(code, 0, err)
        return " ".join(out.split())

    def test_every_subcommand_lists_the_four_exit_statuses(self):
        for action in ("keygen", "export", "verify", "import"):
            with self.subTest(action):
                text = self.help(action)
                for status in ("0 done", "1 refused", "2 a bad request", "3 a system error"):
                    self.assertIn(status, text)

    def test_export_says_which_options_it_needs(self):
        text = self.help("export")
        self.assertIn("exactly one of --key (signed) and --unsigned", text)
        self.assertIn("also needs --ledger", text)

    def test_verify_says_the_target_is_compared_only_with_world(self):
        self.assertIn("Without --world the target is not compared", self.help("verify"))


# --------------------------------------------------------------------------------------------------- B: security

class FailingOutput(io.StringIO):
    """Standard output that cannot be written (a closed pipe), or that cannot hold what is not `encoding`."""

    def __init__(self, error: BaseException | None = None, encoding: str = "utf-8"):
        super().__init__()
        self.error, self._encoding = error, encoding

    @property
    def encoding(self):
        return self._encoding

    def write(self, text):
        if self.error is not None:
            raise self.error
        text.encode(self._encoding)
        return super().write(text)


def seed_with(stdout, *argv: str) -> tuple[int, str]:
    err = io.StringIO()
    with contextlib.redirect_stdout(stdout), contextlib.redirect_stderr(err):
        from theseed.cli.commands import main as seed_main
        try:
            code = seed_main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, err.getvalue()


@NEEDS_SIGNING
class CommandLineSetup(unittest.TestCase):
    """A key, its trust list, and a signed packet from the example world to itself (its home: a snapshot is sealed)."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.keys = self.tmp / "keys"
        code, trust_text, err = seed("nexus", "keygen", "--keys", str(self.keys), "--deployment", "mw-main",
                                     "--key-id", "k1", "--world", "mistweir-example")
        self.assertEqual(code, 0, err)
        self.trust = self.tmp / "trust.yaml"
        self.trust.write_text(trust_text, encoding="utf-8")
        self.character = self.tmp / "character.json"
        self.character.write_text(json.dumps({**MAGE, "display_name": "Aeria \u98a8"}), encoding="utf-8")
        self.ledger = self.tmp / "ledger"
        code, packet_text, err = seed("nexus", "export", str(self.character), "--pack", str(EXAMPLE), "--key",
                                      str(self.keys / "k1.key"), "--ledger", str(self.ledger),
                                      "--target-world", "mistweir-example")
        self.assertEqual(code, 0, err)
        self.packet = self.tmp / "packet.json"
        self.packet.write_text(packet_text, encoding="utf-8")

    def import_argv(self) -> list[str]:
        return ["nexus", "import", str(self.packet), "--pack", str(EXAMPLE), "--trust", str(self.trust), "--ledger",
                str(self.ledger), "--deployment", "mw-main"]

    def assert_one_line_exit_3(self, code: int, err: str) -> None:
        self.assertEqual(code, 3, err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.strip().splitlines()), 1, err)
        self.assertIn("system error", err)


class ExtremeTimeTests(unittest.TestCase):
    """N1: a time near the end of the calendar is refused as invalid before any sum is made with it."""

    @NEEDS_SIGNING
    def test_a_packet_from_the_year_9999_is_invalid_not_an_overflow(self):
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        packet["exported_at"], packet["expires_at"] = "9999-12-31T23:56:00Z", "9999-12-31T23:59:59Z"
        packet["home"]["sealed_at"] = "9999-12-31T23:56:00Z"
        with self.assertRaises(Exception) as caught:
            check_packet_v2(packet)
        self.assertIs(type(caught.exception).__name__, "PacketError")
        with self.assertRaises(ImportRefused) as refused:
            verify_packet(packet, keys.trust, now=NOW)
        self.assertEqual(refused.exception.reason, "invalid")
        with self.assertRaises(ImportRefused):
            import_avatar(packet, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)

    @NEEDS_SIGNING
    def test_on_the_command_line_it_is_one_line_and_exit_1(self):
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        packet["exported_at"], packet["expires_at"] = "9999-12-31T23:56:00Z", "9999-12-31T23:59:59Z"
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "packet.json"
            path.write_text(json.dumps(packet), encoding="utf-8")
            code, out, err = seed("nexus", "verify", str(path))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused (invalid)", err)
        self.assertNotIn("Traceback", err)

    def test_the_bounds_and_a_now_outside_them(self):
        from theseed.nexus.packet import EARLIEST, LATEST, MAX_LIFETIME, PacketError, parse_time
        self.assertEqual(parse_time("9000-12-31T23:59:59Z", "t"), LATEST)
        self.assertEqual(parse_time("2000-01-01T00:00:00Z", "t"), EARLIEST)
        for text in ("9001-01-01T00:00:00Z", "9999-12-31T23:59:59Z", "1999-12-31T23:59:59Z", "0001-01-01T00:00:00Z"):
            with self.subTest(text), self.assertRaises(PacketError):
                parse_time(text, "t")
        LATEST + MAX_LIFETIME + timedelta(days=2)                         # every sum made with a time still fits
        with self.assertRaises(NexusError):
            verify_packet({}, None, now=datetime(9999, 12, 31, tzinfo=timezone.utc))

    def test_a_ledger_entry_with_an_extreme_expiry_is_kept_not_a_crash(self):
        from theseed.nexus.exchange import prune_entries
        entries = [ledger_import(expires_at="9000-12-31T23:59:59Z")]                 # the latest time: kept
        self.assertEqual(prune_entries(entries, NOW), entries)
        with self.assertRaises(NexusError) as caught:                                 # past it: refused, one error
            prune_entries([ledger_import(expires_at="9999-12-31T23:59:59Z")], NOW)
        self.assertIn("record 1 (an import) has a field expires_at that is not a UTC time", str(caught.exception))


class OutputThenRecordTests(CommandLineSetup):
    """N2: import prints the character first and records it only once printed; if printing fails, nothing is recorded
    and the same packet imports later. N3: whatever fails is one line and exit 3."""

    def test_a_release_that_cannot_print_reports_what_changed(self):
        packet = json.loads(self.packet.read_text(encoding="utf-8"))
        output = FailingOutput(OSError(errno.ENOSPC, "No space left on device"))
        code, err = seed_with(output, "nexus", "release", packet["avatar_id"], "--ledger", str(self.ledger),
                              "--deployment", "mw-main")
        self.assert_one_line_exit_3(code, err)
        self.assertIn(packet["packet_id"], err)
        self.assertIn("snapshot", err)
        self.assertIn("cannot be restored", err)
        self.assertIn(f"valid until {packet['expires_at']}", err)
        code, out, err = seed("nexus", "status", packet["avatar_id"], "--ledger", str(self.ledger))
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["away"])

    def test_a_closed_output_records_nothing_and_the_packet_imports_again(self):
        code, err = seed_with(FailingOutput(BrokenPipeError(errno.EPIPE, "Broken pipe")), *self.import_argv())
        self.assert_one_line_exit_3(code, err)
        self.assertNotIn("NOT recorded", err)
        code, out, err = seed(*self.import_argv())
        self.assertEqual(code, 0, err)                                    # not a replay: nothing was recorded
        self.assertTrue(json.loads(out)["report"]["returned_home"])

    def test_an_output_that_cannot_hold_the_name_records_nothing(self):
        output = FailingOutput(encoding="ascii")
        code, err = seed_with(output, *self.import_argv())
        self.assert_one_line_exit_3(code, err)
        self.assertIn("UnicodeEncodeError", err)
        self.assertEqual(output.getvalue(), "")                           # nothing half printed
        self.assertEqual(seed(*self.import_argv())[0], 0)

    def test_a_record_that_fails_after_printing_says_the_output_is_void(self):
        from theseed.nexus import FileLedger
        with mock.patch.object(FileLedger, "record", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            code, out, err = seed(*self.import_argv())
        self.assert_one_line_exit_3(code, err)
        self.assertIn("NOT recorded: do not use it", err)
        self.assertIn('"character"', out)
        code, out, err = seed(*self.import_argv())
        self.assertEqual(code, 0, err)                                    # imports again once fixed

    def test_an_unforeseen_error_is_one_line_and_exit_3(self):
        with mock.patch("theseed.nexus.read_world", side_effect=RuntimeError("unforeseen")):
            code, out, err = seed(*self.import_argv())
        self.assert_one_line_exit_3(code, err)
        self.assertIn("RuntimeError: unforeseen", err)
        self.assertEqual(out, "")

    def test_the_library_delivery_hook(self):
        keys = Keys()
        ledger = MemoryLedger()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)

        def refuse(result):
            raise OSError(errno.EPIPE, "gone")

        with self.assertRaises(OSError):
            import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW, deliver=refuse)
        self.assertEqual(ledger.entries, [])
        got = []
        import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW, deliver=got.append)
        self.assertEqual(len(got), 1)
        self.assertEqual(len(ledger.entries), 1)


class LedgerDamageTests(unittest.TestCase):
    """N4: a ledger whose last write was cut off says so, and what to do (it stays closed until someone looks)."""

    def test_an_unfinished_last_line(self):
        from theseed.nexus import FileLedger
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "ledger"
            ledger = FileLedger(directory)
            with ledger.transaction():
                ledger.record(ledger_import())
            with open(directory / "nexus-imports.jsonl", "ab") as handle:
                handle.write(b'{"packet_id": "b", "no')
            with self.assertRaises(NexusError) as caught:
                ledger.entries()
            self.assertIn("last line (2) is unfinished", str(caught.exception))
            with open(directory / "nexus-imports.jsonl", "ab") as handle:
                handle.write(b'\n{"packet_id": "c"}\n')
            with self.assertRaises(NexusError) as caught:
                ledger.entries()
            self.assertIn("damaged at line 2", str(caught.exception))


@NEEDS_SIGNING
class RestoreEvidenceTests(unittest.TestCase):
    """N5: the record of who used a home snapshot names the key too, and is never lost: superseded, it is archived
    (third review R1), never dropped."""

    def test_the_restore_record_is_complete_and_outlives_pruning(self):
        keys = Keys()
        home = MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        back = export(visiting.character, MIST, keys.mist, FANTASY)
        import_avatar(back, FANTASY, keys.trust, home, deployment_id="wr-main", now=NOW)
        restored = [e for e in home.entries if "home_snapshot_id" in e]
        self.assertEqual(len(restored), 1)
        self.assertEqual((restored[0]["origin_world"], restored[0]["origin_deployment"], restored[0]["origin_key_id"]),
                         ("mistweir-example", "mw-main", "k1"))
        self.assertEqual(restored[0]["home_sealed_at"], out["home"]["sealed_at"])
        later = NOW + timedelta(days=90)
        export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home, now=later)        # a newer home event for the avatar
        with home.transaction():
            home.prune(later + timedelta(days=90))
        self.assertNotIn(restored[0], home.entries)                           # superseded, its packet long expired:
        self.assertIn(restored[0], home.archived)                             # archived, not lost


class VisibleTextTests(unittest.TestCase):
    """N6: no private-use, unassigned or noncharacter code point; no white space at either end; no tall mark stacks."""

    def test_what_is_refused_and_what_is_not(self):
        from theseed.nexus.packet import MAX_MARK_RUN, PacketError, _clean_text
        refused = ["Ali\ue000ce", "Alice\U000f0000", "A\u0378B", "Alice\uffff", "Ali\ufdd0ce", "Alice ", " Alice",
                   "Alice\u3000", "\u00a0Alice", "Alice\u2003", "Z" + "\u0301" * (MAX_MARK_RUN + 1)]
        for text in refused:
            with self.subTest(text=ascii(text)), self.assertRaises(PacketError):
                _clean_text(text, "display_name", 200)
        allowed = ["Alice", "A\u00a0B", "Nguy\u1ec5n", "Z" + "\u0301" * MAX_MARK_RUN, "\u98a8\u306e\u65c5\u4eba",
                   "\U0001f469\u200d\U0001f680", "\u0645\u064e\u0631\u0652\u062d\u064e\u0628\u064b\u0627"]
        for text in allowed:
            with self.subTest(text=ascii(text)):
                self.assertEqual(_clean_text(text, "display_name", 200), text)

    @NEEDS_SIGNING
    def test_a_character_with_a_trailing_space_is_not_exported(self):
        keys = Keys()
        with self.assertRaises(NexusError):
            export({**MAGE, "display_name": "Aeria "}, FANTASY, keys.fantasy, MIST)


class VerifyTargetNoteTests(CommandLineSetup):
    """N8: verify without --world says, in the report and on standard error, that the target was not compared."""

    def test_without_and_with_world(self):
        code, out, err = seed("nexus", "verify", str(self.packet), "--trust", str(self.trust))
        self.assertEqual(code, 0, err)
        self.assertFalse(json.loads(out)["target_checked"])
        self.assertIn("the target was not compared", err)
        code, out, err = seed("nexus", "verify", str(self.packet), "--trust", str(self.trust), "--world",
                              "mistweir-example")
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["target_checked"])
        self.assertEqual(err, "")


if __name__ == "__main__":
    unittest.main()
