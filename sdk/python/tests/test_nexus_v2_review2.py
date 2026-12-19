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
                           seed)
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
        self.assertIn("## ✗ nexus conversion profile", out)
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


if __name__ == "__main__":
    unittest.main()
