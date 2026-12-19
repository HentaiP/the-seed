#!/usr/bin/env python3
"""Offline tests for Seed Nexus v2: profiles as data, signed packets, trust lists, replay, the round trip home.

    python sdk/python/tests/test_nexus_v2.py

The signing tests need `cryptography` (CI installs it); without it they are skipped, and the fail-closed tests below
still run.
"""

from __future__ import annotations

import base64
import contextlib
import copy
import io
import json
import os
import shutil
import stat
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

sys.dont_write_bytecode = True

from theseed.cli.commands import main as seed_main  # noqa: E402
from theseed.nexus import (FileLedger, ImportRefused, MemoryLedger, NexusError, ProfileError,  # noqa: E402
                           SigningUnavailable, World, audit_problem, check_packet_v2, convert_avatar, export_avatar,
                           generate_key, import_avatar, integrity_of, load_domains, load_profile, parse_trust_list,
                           read_world, signing_available, verify_packet)
from theseed.nexus import convert as legacy  # noqa: E402
from theseed.nexus.canonical import CanonicalError, canonical_bytes, parse_json  # noqa: E402
from theseed.nexus.packet import HOME_KEYS, PACKET_KEYS, PACKET_REQUIRED, PacketError  # noqa: E402
from theseed.nexus.profiles import ProfileCatalog, default_dir, list_profiles  # noqa: E402
from theseed.nexus.trust import sign_packet  # noqa: E402
from theseed.pack.auditing import run_audit  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
PROFILES = REPO / "seed" / "profiles"
SCHEMA = REPO / "nexus" / "nexus-avatar-v2.schema.json"
NOW = datetime(2026, 12, 19, 3, 0, 0, tzinfo=timezone.utc)
SIGNING = signing_available()
NEEDS_SIGNING = unittest.skipUnless(SIGNING, "cryptography is not installed")

FANTASY = World("winged-realm", load_profile("winged_fantasy_realm"))             # magic, its own skill names
TOWER = World("steel-tower", load_profile("floating_tower_melee"), magic_none=True)
MIST = read_world(EXAMPLE)                                                          # standard_melee_v1, no magic

MAGE = {"avatar_id": "sylph_07", "display_name": "Aeria", "titles": ["Wind Rider"],
        "appearance": {"height_cm": 168.5, "proportions": {"leg_length": 1.1, "shoulder_width": 0.95},
                       "appearance_ref": "humanoid:aeria-v3"},
        "skills": {"elemental_magic": 810, "melee_blade": 700, "wind_navigation": 640, "glide": 500},
        "currency": {"gold": 12000}, "inventory": [{"item": "storm_staff", "exclusive": True}],
        "quests": {"q1": "done"}}


def seed(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = seed_main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


@contextlib.contextmanager
def no_cryptography():
    """`cryptography` made unimportable, as on a system without it."""
    hidden = {name: None for name in list(sys.modules) if name == "cryptography" or name.startswith("cryptography.")}
    hidden["cryptography"] = None
    with mock.patch.dict(sys.modules, hidden):
        yield


class Keys:
    """Two deployments: the fantasy world's and the example world's, and a trust list that knows both."""

    def __init__(self):
        self.fantasy = generate_key("wr-main", "k1")
        self.mist = generate_key("mw-main", "k1")
        self.stranger = generate_key("elsewhere", "k9")
        self.trust = parse_trust_list({"nexus_trust": 1, "keys": [self.fantasy.trust_entry(["winged-realm"]),
                                                                  self.mist.trust_entry(["mistweir-example"])]})


# --------------------------------------------------------------------------------------------------- profiles as data

class ProfileTests(unittest.TestCase):
    def test_every_profile_of_the_repository_loads_and_the_package_ships_the_same_files(self):
        shipped = sorted(p.name for p in default_dir().glob("*.yaml"))
        source = sorted(p.name for p in PROFILES.glob("*.yaml"))
        self.assertEqual(shipped, source, "copy seed/profiles/*.yaml into theseed/nexus/profiles/")
        for name in source:
            with self.subTest(name):
                self.assertEqual((default_dir() / name).read_bytes(), (PROFILES / name).read_bytes(),
                                 "copy seed/profiles/*.yaml into theseed/nexus/profiles/")
        domains = load_domains(PROFILES)
        for profile_id in list_profiles(PROFILES):
            with self.subTest(profile_id):
                load_profile(profile_id, PROFILES, domains)
        self.assertIn("standard_melee_v1", list_profiles())
        self.assertIn("social_crafting_v1", list_profiles())

    def test_the_example_world_declares_a_profile_that_exists(self):
        self.assertEqual(MIST.world_id, "mistweir-example")
        self.assertEqual(MIST.profile.profile_id, "standard_melee_v1")
        self.assertTrue(MIST.magic_none)

    def test_the_legacy_targets_are_the_three_demonstration_profiles_and_convert_as_before(self):
        self.assertEqual(sorted(legacy.WORLD_PROFILES), ["ballistic_frontier", "floating_tower_melee",
                                                         "winged_fantasy_realm"])
        before = {   # what convert.py held, written out, before the profiles became data
            "floating_tower_melee": (False, {"one_handed_sword": ("one_handed_sword", 1.0),
                                             "parry_deflection": ("parry_deflection", 1.0),
                                             "blacksmithing": ("blacksmithing", 1.0),
                                             "tracking_scouting": ("tracking_scouting", 1.0),
                                             "elemental_magic": (None, 0.0)}),
            "winged_fantasy_realm": (True, {"one_handed_sword": ("melee_blade", 0.95),
                                            "parry_deflection": ("aerial_parry", 0.90),
                                            "blacksmithing": ("rune_forging", 0.90),
                                            "tracking_scouting": ("wind_navigation", 1.0),
                                            "elemental_magic": ("elemental_magic", 1.0)}),
            "ballistic_frontier": (False, {"one_handed_sword": ("photon_melee_blade", 0.85),
                                           "parry_deflection": ("bullet_line_evasion", 0.90),
                                           "blacksmithing": ("weapon_engineering", 0.85),
                                           "tracking_scouting": ("tactical_recon", 1.0),
                                           "elemental_magic": (None, 0.0)}),
        }
        for profile_id, (magic, skill_map) in before.items():
            with self.subTest(profile_id):
                now = legacy.WORLD_PROFILES[profile_id]
                self.assertEqual(now["magic_enabled"], magic)
                for skill, entry in skill_map.items():
                    self.assertEqual(now["skill_map"][skill], entry)
        packet = convert_avatar({"avatar_id": "abc", "display_name": "d", "origin_world": "o",
                                 "skills": {"one_handed_sword": 920, "cooking": 500}}, "winged_fantasy_realm")
        self.assertEqual(packet["skills"], {"melee_blade": 874, "cooking": 400})     # the 80 % fallback, as before

    def test_a_profile_id_cannot_leave_the_profiles_directory(self):
        for bad in ("../standard_melee_v1", "..", "a/b", "a\\b", "/etc/passwd", "Standard", "x" * 65, "", "a.b",
                    "standard_melee_v1\n", None, 7, ["standard_melee_v1"]):
            with self.subTest(bad=bad):
                with self.assertRaises(ProfileError) as caught:
                    load_profile(bad)
                self.assertFalse(caught.exception.missing)
                self.assertIn("must match [a-z0-9_]{1,64}", str(caught.exception))
                self.assertIsNotNone(audit_problem(bad))

    def test_a_link_in_the_profiles_directory_is_not_followed(self):
        with tempfile.TemporaryDirectory() as tmp:
            profiles, outside = Path(tmp) / "profiles", Path(tmp) / "outside"
            shutil.copytree(PROFILES, profiles)
            outside.mkdir()
            shutil.copy(PROFILES / "standard_melee_v1.yaml", outside / "linked.yaml")
            try:
                os.symlink(outside / "linked.yaml", profiles / "linked.yaml")
            except (OSError, NotImplementedError):
                self.skipTest("no symbolic links here")
            with self.assertRaises(ProfileError):
                load_profile("linked", profiles)

    def test_a_malformed_profile_is_refused_with_its_reason(self):
        good = (PROFILES / "standard_melee_v1.yaml").read_text(encoding="utf-8")
        cases = [
            ("format version", good.replace("nexus_profile: 1", "nexus_profile: 2"), "nexus_profile must be 1"),
            ("wrong id", good.replace("profile_id: standard_melee_v1", "profile_id: other"), "file's name"),
            ("inflation", good.replace("{local: one_handed_sword, ratio: 0.85}", "{local: one_handed_sword, ratio: 1.5}"),
             "no inflation"),
            ("unknown domain", good.replace("    parry_deflection: {", "    dancing: {"), "not a domain"),
            ("currency travels", good.replace("currency: stays_in_origin", "currency: convert"), "never leave"),
            ("height range", good.replace("{min: 140, max: 210}", "{min: 210, max: 140}"), "min <= max"),
            ("unknown key", good + "\nmagic_power: 9000\n", "unknown keys"),
            ("alias", good + "\nnotes: &a x\ncurrency: *a\n", "does not parse"),
            ("python tag", good + "\nnotes: !!python/object/apply:os.system ['true']\n", "does not parse"),
            ("repeated key", good + "\nstatus: stable\n", "does not parse"),
            ("mapped and suspended", good.replace("domains: [firearms]", "domains: [one_handed_sword]"),
             "both mapped and suspended"),
        ]
        for label, text, message in cases:
            with self.subTest(label):
                with tempfile.TemporaryDirectory() as tmp:
                    shutil.copy(PROFILES / "domains.yaml", Path(tmp) / "domains.yaml")
                    (Path(tmp) / "standard_melee_v1.yaml").write_text(text, encoding="utf-8")
                    with self.assertRaises(ProfileError) as caught:
                        load_profile("standard_melee_v1", Path(tmp))
                    self.assertIn(message, str(caught.exception))
                    self.assertIn(message, audit_problem("standard_melee_v1", Path(tmp)))
                    self.assertIn(message, ProfileCatalog.load(Path(tmp)).audit_problem("standard_melee_v1"))


class AuditTests(unittest.TestCase):
    def pack(self, tmp: str, profile: str) -> Path:
        root = Path(tmp) / "pack"
        shutil.copytree(EXAMPLE, root)
        manifest = root / "world-pack.yaml"
        manifest.write_text(manifest.read_text(encoding="utf-8").replace('"standard_melee_v1"', f'"{profile}"'),
                            encoding="utf-8")
        return root

    def test_the_example_pack_passes_with_its_profile(self):
        text, code = run_audit(EXAMPLE, True, profile_check=audit_problem)
        self.assertEqual(code, 0, text)
        self.assertNotIn("conversion profile", text)
        self.assertEqual(seed("audit", str(EXAMPLE), "--strict")[0], 0)

    def test_a_missing_or_invalid_profile_fails_the_strict_audit(self):
        for profile, message in (("no_such_profile", "is not a known profile"),
                                 ("../../etc/passwd", "must match [a-z0-9_]{1,64}")):
            with self.subTest(profile):
                with tempfile.TemporaryDirectory() as tmp:
                    root = self.pack(tmp, profile)
                    code, out, err = seed("audit", str(root), "--strict")
                    self.assertEqual(code, 1, out + err)
                    self.assertIn("## ✗ nexus conversion profile", out)
                    self.assertIn(message, out)
                    self.assertEqual(seed("audit", str(root))[0], 0)          # reported, but only --strict fails
                    text, code = run_audit(root, True, profile_check=ProfileCatalog.load().audit_problem)
                    self.assertEqual(code, 1)
                    self.assertIn(message, text)

    def test_a_malformed_profile_fails_the_strict_audit(self):
        with tempfile.TemporaryDirectory() as tmp:
            root = self.pack(tmp, "standard_melee_v1")
            profiles = Path(tmp) / "profiles"
            shutil.copytree(PROFILES, profiles)
            path = profiles / "standard_melee_v1.yaml"
            path.write_text(path.read_text(encoding="utf-8").replace("ratio: 0.85}", "ratio: 2}", 1), encoding="utf-8")
            text, code = run_audit(root, True, profile_check=lambda p: audit_problem(p, profiles))
            self.assertEqual(code, 1)
            self.assertIn("no inflation", text)


# --------------------------------------------------------------------------------------------------- canonical form

class CanonicalTests(unittest.TestCase):
    def test_one_value_has_one_form(self):
        self.assertEqual(canonical_bytes({"b": 174.0, "a": [1, 2.5]}), b'{"a":[1,2.5],"b":174}')
        self.assertEqual(canonical_bytes({"name": "霧堰"}), '{"name":"霧堰"}'.encode("utf-8"))
        self.assertEqual(parse_json(b'{"h": 174.0}'), {"h": 174})

    def test_nan_huge_numbers_and_what_is_not_json_are_refused(self):
        for value in (float("nan"), float("inf"), -float("inf"), 2**53, -(2**53), 1e300, 1e-9, {1: "x"}, (1, 2),
                      b"x", {"s": "\ud800"}, set()):
            with self.subTest(value=repr(value)[:30]):
                with self.assertRaises(CanonicalError):
                    canonical_bytes(value)
        deep: list = []
        for _ in range(40):
            deep = [deep]
        with self.assertRaises(CanonicalError):
            canonical_bytes(deep)

    def test_the_strict_reader_refuses_what_it_should(self):
        for raw in (b'{"a": NaN}', b'{"a": Infinity}', b'{"a": -Infinity}', b'{"a": 1, "a": 2}', b"\xff",
                    b"[" * 200 + b"]" * 200, b"{} {}", b'{"a": 1e400}', b'{"a": 99999999999999999999}',
                    b" " * 300_000):
            with self.subTest(raw=raw[:20]):
                with self.assertRaises(CanonicalError):
                    parse_json(raw)


# --------------------------------------------------------------------------------------------------- packets

class SchemaTests(unittest.TestCase):
    def test_the_schema_file_and_the_code_name_the_same_fields(self):
        schema = json.loads(SCHEMA.read_text(encoding="utf-8"))
        self.assertFalse(schema["additionalProperties"])
        self.assertEqual(set(schema["properties"]), PACKET_KEYS)
        self.assertEqual(set(schema["required"]), PACKET_REQUIRED)
        self.assertEqual(set(schema["properties"]["home"]["properties"]), HOME_KEYS)
        for name in ("origin", "appearance", "home", "signature"):
            self.assertFalse(schema["properties"][name]["additionalProperties"], name)
        self.assertEqual(schema["properties"]["schema"]["const"], "the-seed/nexus-avatar/v2")


@NEEDS_SIGNING
class SigningTests(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()
        self.packet = export_avatar(MAGE, FANTASY, self.keys.fantasy, now=NOW, expires_in=timedelta(hours=1))

    def test_a_signed_packet_verifies_and_carries_no_currency_or_items(self):
        check_packet_v2(self.packet, require_signature=True)
        verified = verify_packet(self.packet, self.keys.trust, now=NOW)
        self.assertEqual(verified.trust, "signed")
        self.assertEqual(verified.report["origin"], {"world_id": "winged-realm", "deployment_id": "wr-main",
                                                     "key_id": "k1"})
        text = json.dumps(self.packet)
        for leaked in ("gold", "12000", "storm_staff", "inventory", "currency", "quests"):
            self.assertNotIn(leaked, text)
        self.assertEqual(self.packet["origin_vault_ref"], "winged-realm:sylph_07")
        self.assertEqual(self.packet["integrity"], integrity_of(self.packet))

    def test_changing_one_byte_is_refused(self):
        raw = json.dumps(self.packet, sort_keys=True).encode("utf-8")
        start = raw.index(b'"elemental_magic": 810')
        for at in range(start, start + len(b'"elemental_magic": 810')):
            changed = bytearray(raw)
            changed[at] ^= 0x01
            with self.subTest(at=at):
                with self.assertRaises((CanonicalError, ImportRefused)):
                    verify_packet(parse_json(bytes(changed)), self.keys.trust, now=NOW)
        edited = copy.deepcopy(self.packet)
        edited["skills"]["elemental_magic"] = 811
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(edited, self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "damaged")
        edited["integrity"] = integrity_of(edited)               # anyone can recompute the digest: the signature holds
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(edited, self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "bad_signature")

    def test_a_key_not_in_the_trust_list_is_refused(self):
        packet = export_avatar(MAGE, World("elsewhere-world", FANTASY.profile), self.keys.stranger, now=NOW)
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(packet, self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "untrusted_key")
        self.assertIn("elsewhere/k9 is not in the trust list", str(caught.exception))
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(self.packet, None, now=NOW)
        self.assertEqual(caught.exception.reason, "no_trust_list")

    def test_a_trusted_key_signing_for_another_world_is_refused(self):
        packet = export_avatar(MAGE, World("not-its-world", FANTASY.profile), self.keys.fantasy, now=NOW)
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(packet, self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "world_not_allowed")
        self.assertIn("not for world not-its-world", str(caught.exception))

    def test_an_expired_or_future_packet_is_refused(self):
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(self.packet, self.keys.trust, now=NOW + timedelta(hours=1))
        self.assertEqual(caught.exception.reason, "expired")
        verify_packet(self.packet, self.keys.trust, now=NOW + timedelta(minutes=59))
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(self.packet, self.keys.trust, now=NOW - timedelta(minutes=10))
        self.assertEqual(caught.exception.reason, "future")

    def test_a_replay_is_refused_by_packet_id_and_by_nonce(self):
        ledger = MemoryLedger()
        import_avatar(self.packet, MIST, self.keys.trust, ledger, now=NOW)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.packet, MIST, self.keys.trust, ledger, now=NOW)
        self.assertEqual(caught.exception.reason, "replay")
        same_nonce = {k: v for k, v in self.packet.items() if k != "signature"}
        same_nonce["packet_id"] = "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f"
        same_nonce["integrity"] = integrity_of(same_nonce)
        same_nonce = sign_packet(same_nonce, self.keys.fantasy)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(same_nonce, MIST, self.keys.trust, ledger, now=NOW)
        self.assertIn("nonce", str(caught.exception))
        self.assertEqual(len(ledger.entries), 1)                  # a refusal records nothing

    def test_the_file_ledger_remembers_across_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            import_avatar(self.packet, MIST, self.keys.trust, FileLedger(Path(tmp) / "ledger"), now=NOW)
            with self.assertRaises(ImportRefused):
                import_avatar(self.packet, MIST, self.keys.trust, FileLedger(Path(tmp) / "ledger"), now=NOW)
            entries = FileLedger(Path(tmp) / "ledger").entries()
            self.assertEqual([e["packet_id"] for e in entries], [self.packet["packet_id"]])
            if os.name == "posix":
                mode = stat.S_IMODE(os.stat(Path(tmp) / "ledger" / "nexus-imports.jsonl").st_mode)
                self.assertEqual(mode, 0o600)

    def test_unsigned_packets_are_refused_unless_in_development_mode(self):
        unsigned = export_avatar(MAGE, FANTASY, None, unsigned=True, now=NOW)
        self.assertNotIn("signature", unsigned)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(unsigned, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertEqual(caught.exception.reason, "unsigned")
        result = import_avatar(unsigned, MIST, self.keys.trust, MemoryLedger(), allow_unsigned=True, now=NOW)
        self.assertEqual(result.report["trust"], "unsigned (development mode)")
        stripped = {k: v for k, v in self.packet.items() if k != "signature"}
        with self.assertRaises(ImportRefused):
            verify_packet(stripped, self.keys.trust, now=NOW)
        with self.assertRaises(NexusError):
            export_avatar(MAGE, FANTASY, None, now=NOW)                     # no key and not asked for unsigned

    def test_development_mode_never_accepts_a_bad_signature(self):
        edited = copy.deepcopy(self.packet)
        edited["display_name"] = "Mallory"
        edited["integrity"] = integrity_of(edited)
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(edited, self.keys.trust, allow_unsigned=True, now=NOW)
        self.assertEqual(caught.exception.reason, "bad_signature")

    def test_a_world_that_takes_no_avatars_refuses(self):
        closed = World(MIST.world_id, MIST.profile, magic_none=True, accepts_inbound=False)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.packet, closed, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertEqual(caught.exception.reason, "closed")
        with self.assertRaises(NexusError):
            export_avatar(MAGE, World("winged-realm", FANTASY.profile, exports_outbound=False), self.keys.fantasy)


class LegacyPacketTests(unittest.TestCase):
    def setUp(self):
        self.v1 = convert_avatar({"avatar_id": "pioneer_001", "display_name": "Vanguard",
                                  "origin_world": "floating_tower_melee", "height_m": 1.74,
                                  "skills": {"one_handed_sword": 940, "elemental_magic": 300},
                                  "titles": ["Tower Architect"], "exclusive_items_count": 5}, "winged_fantasy_realm")

    def test_a_v1_packet_is_read_only_in_development_mode_as_legacy(self):
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.v1, MIST, None, MemoryLedger(), now=NOW)
        self.assertEqual(caught.exception.reason, "legacy_unsigned")
        ledger = MemoryLedger()
        result = import_avatar(self.v1, MIST, None, ledger, allow_unsigned=True, now=NOW)
        self.assertEqual(result.report["trust"], "legacy v1 (development mode)")
        self.assertEqual(result.character["appearance"]["height_cm"], 174)
        # magic is suspended here; melee_blade (a v1 target's own name) is no canonical domain: kept, never dropped
        self.assertEqual(result.character["suspended_skills"], {"elemental_magic": 300, "melee_blade": 893})
        self.assertEqual(result.report["suspended"]["melee_blade"], "not a known domain")
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.v1, MIST, None, ledger, allow_unsigned=True, now=NOW)
        self.assertEqual(caught.exception.reason, "replay")

    def test_an_edited_v1_packet_is_refused(self):
        edited = {**self.v1, "skills": {**self.v1["skills"], "melee_blade": 1000}}
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(edited, None, allow_unsigned=True, now=NOW)
        self.assertIn("integrity_hash does not match", str(caught.exception))


# --------------------------------------------------------------------------------------------------- the round trip

@NEEDS_SIGNING
class RoundTripTests(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()

    def test_magic_is_suspended_in_a_world_without_it_and_restored_at_home(self):
        out = export_avatar(MAGE, FANTASY, self.keys.fantasy, now=NOW)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertEqual(visiting.suspended, {"elemental_magic": 810})
        self.assertEqual(visiting.report["suspended"], {"elemental_magic": "suspended by this world's rules"})
        self.assertNotIn("elemental_magic", visiting.character["skills"])
        self.assertEqual(visiting.character["skills"], {"one_handed_sword": 595, "tracking_scouting": 544})
        self.assertFalse(visiting.report["returned_home"])
        self.assertNotIn("glide", json.dumps(visiting.character["skills"]))     # native snapshot not used elsewhere

        back = export_avatar(visiting.character, MIST, self.keys.mist, now=NOW)
        self.assertEqual(back["suspended_skills"], {"elemental_magic": 810})
        self.assertEqual(back["home"], out["home"])                      # carried unread
        home = MemoryLedger()
        result = import_avatar(back, FANTASY, self.keys.trust, home, now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertEqual(result.character["skills"], MAGE["skills"])     # as it left, glide included
        self.assertEqual(result.suspended, {})
        self.assertNotIn("home", result.character)
        self.assertEqual(result.report["vault"]["home_vault_ref"], "winged-realm:sylph_07")

    def test_a_suspended_domain_wakes_in_a_world_that_has_it(self):
        key = generate_key("st-main", "k1")
        trust = parse_trust_list({"nexus_trust": 1, "keys": [key.trust_entry(["steel-tower"])]})
        packet = export_avatar({**MAGE, "skills": {"one_handed_sword": 900}, "suspended_skills":
                                {"elemental_magic": 640}}, TOWER, key, now=NOW)
        woken = import_avatar(packet, FANTASY, trust, MemoryLedger(), now=NOW)
        self.assertEqual(woken.character["skills"], {"melee_blade": 855, "elemental_magic": 640})
        self.assertEqual(woken.suspended, {})

    def test_a_home_snapshot_edited_on_the_way_is_not_restored(self):
        out = export_avatar(MAGE, FANTASY, self.keys.fantasy, now=NOW)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        forged = copy.deepcopy(visiting.character)
        forged["home"]["native_skills"]["elemental_magic"] = 1000            # the visited world lies about home
        back = export_avatar(forged, MIST, self.keys.mist, now=NOW)
        result = import_avatar(back, FANTASY, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertFalse(result.report["returned_home"])
        self.assertIn("signature does not match", result.report["home"])
        self.assertEqual(result.character["skills"]["elemental_magic"], 810)  # converted, not the forged 1000

    def test_a_home_snapshot_is_restored_once(self):
        out = export_avatar(MAGE, FANTASY, self.keys.fantasy, now=NOW)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        home = MemoryLedger()
        first = import_avatar(export_avatar(visiting.character, MIST, self.keys.mist, now=NOW), FANTASY,
                              self.keys.trust, home, now=NOW)
        second = import_avatar(export_avatar(visiting.character, MIST, self.keys.mist, now=NOW), FANTASY,
                               self.keys.trust, home, now=NOW)
        self.assertTrue(first.report["returned_home"])
        self.assertFalse(second.report["returned_home"])
        self.assertIn("already restored", second.report["home"])

    def test_currency_and_exclusive_items_stay_and_their_vault_is_named(self):
        out = export_avatar(MAGE, FANTASY, self.keys.fantasy, vault_ref="vault/wr/0042", now=NOW)
        result = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        for key in ("currency", "inventory", "quests"):
            self.assertNotIn(key, out)
            self.assertNotIn(key, result.character)
        self.assertEqual(result.report["vault"], {"origin_vault_ref": "vault/wr/0042",
                                                  "home_vault_ref": "vault/wr/0042"})
        self.assertEqual(result.report["not_transferred"], ["currency", "world_exclusive_items"])
        onward = export_avatar(result.character, MIST, self.keys.mist, vault_ref="vault/mw/7", now=NOW)
        self.assertEqual(onward["origin_vault_ref"], "vault/mw/7")
        self.assertEqual(onward["home"]["origin_vault_ref"], "vault/wr/0042")

    def test_appearance_crosses_and_a_value_out_of_range_is_clamped_with_its_original_kept(self):
        tall = {**MAGE, "appearance": {"height_cm": 230, "proportions": {"leg_length": 1.35, "head": 1.0},
                                       "appearance_ref": "humanoid:tall"}}
        out = export_avatar(tall, FANTASY, self.keys.fantasy, now=NOW)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertEqual(visiting.character["appearance"], {"height_cm": 210,
                                                            "proportions": {"head": 1, "leg_length": 1.25},
                                                            "appearance_ref": "humanoid:tall"})
        self.assertEqual(visiting.character["appearance_original"], {"height_cm": 230,
                                                                     "proportions": {"leg_length": 1.35}})
        self.assertEqual(visiting.report["appearance_clamped"]["height_cm"], {"original": 230, "applied": 210})
        onward = export_avatar(visiting.character, MIST, self.keys.mist, now=NOW)
        self.assertEqual(onward["appearance"], tall["appearance"])          # the next world sees the original
        home = import_avatar(onward, FANTASY, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertEqual(home.character["appearance"], tall["appearance"])
        self.assertNotIn("appearance_original", home.character)
        plain = import_avatar(export_avatar(MAGE, FANTASY, self.keys.fantasy, now=NOW), MIST, self.keys.trust,
                              MemoryLedger(), now=NOW)
        self.assertEqual(plain.character["appearance"], MAGE["appearance"])  # in range: unchanged
        self.assertEqual(plain.report["appearance_clamped"], {})


# --------------------------------------------------------------------------------------------------- bounded input

@NEEDS_SIGNING
class BoundedInputTests(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()
        self.packet = export_avatar(MAGE, FANTASY, self.keys.fantasy, now=NOW)

    def test_out_of_range_values_are_refused(self):
        cases = [
            ("NaN height", ("appearance", "height_cm"), float("nan")),
            ("infinite height", ("appearance", "height_cm"), float("inf")),
            ("huge height", ("appearance", "height_cm"), 1e12),
            ("huge skill", ("skills", "elemental_magic"), 2**60),
            ("skill over 1000", ("skills", "elemental_magic"), 1001),
            ("float skill", ("skills", "elemental_magic"), 810.5),
            ("bool skill", ("skills", "elemental_magic"), True),
            ("proportion", ("appearance", "proportions", "leg_length"), 2.5),
            ("long name", ("display_name",), "x" * 49),
            ("control character", ("display_name",), "Ae\x1bria"),
            ("long reference", ("appearance", "appearance_ref"), "r" * 257),
            ("long vault", ("origin_vault_ref",), "v" * 257),
            ("long title", ("titles",), ["t" * 201]),
            ("many titles", ("titles",), ["t"] * 65),
            ("bad nonce", ("nonce",), "short"),
            ("bad id", ("origin", "world_id"), "../etc"),
            ("extra key", ("extra",), 1),
            ("many skills", ("skills",), {f"s{i}": 1 for i in range(257)}),
        ]
        for label, path, value in cases:
            with self.subTest(label):
                edited = copy.deepcopy(self.packet)
                target = edited
                for key in path[:-1]:
                    target = target[key]
                target[path[-1]] = value
                with self.assertRaises((PacketError, ImportRefused, CanonicalError)):
                    check_packet_v2(edited)
                with self.assertRaises(ImportRefused):
                    verify_packet(edited, self.keys.trust, now=NOW)

    def test_an_oversized_home_snapshot_or_character_is_refused(self):
        huge = {**MAGE, "skills": {f"skill_{i}": 1000 for i in range(513)}}
        with self.assertRaises(NexusError):
            export_avatar(huge, FANTASY, self.keys.fantasy, now=NOW)
        for bad in ({**MAGE, "display_name": "x" * 49}, {**MAGE, "appearance": {"height_cm": float("nan"),
                                                                                "proportions": {}}},
                    {**MAGE, "skills": {"elemental_magic": 10**20}}, {**MAGE, "avatar_id": "../x"}, []):
            with self.subTest(bad=str(bad)[:40]):
                with self.assertRaises(NexusError):
                    export_avatar(bad, FANTASY, self.keys.fantasy, now=NOW)


# --------------------------------------------------------------------------------------------------- fail closed

class FailClosedTests(unittest.TestCase):
    def test_without_cryptography_nothing_is_signed_or_verified(self):
        signed = None
        if SIGNING:
            keys = Keys()
            signed = export_avatar(MAGE, FANTASY, keys.fantasy, now=NOW)
            key = keys.fantasy
        with no_cryptography():
            self.assertFalse(signing_available())
            with self.assertRaises(SigningUnavailable) as caught:
                generate_key("mw-main", "k1")
            self.assertIn("theseed-nexus[sign]", str(caught.exception))
            if signed is not None:
                with self.assertRaises(SigningUnavailable):
                    verify_packet(signed, keys.trust, now=NOW)
                with self.assertRaises(SigningUnavailable):          # development mode does not lower the bar
                    verify_packet(signed, keys.trust, allow_unsigned=True, now=NOW)
                with self.assertRaises(SigningUnavailable):
                    import_avatar(signed, MIST, keys.trust, MemoryLedger(), now=NOW)
                with self.assertRaises(SigningUnavailable):
                    export_avatar(MAGE, FANTASY, key, now=NOW)
                with tempfile.TemporaryDirectory() as tmp:
                    path = Path(tmp) / "p.json"
                    path.write_text(json.dumps(signed), encoding="utf-8")
                    code, out, err = seed("nexus", "verify", str(path))
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn('pip install "theseed-nexus[sign]"', err)
            code, out, err = seed("nexus", "keygen", "--keys", "unused", "--deployment", "d", "--world", "w")
            self.assertEqual((code, out), (2, ""))
            self.assertIn("cryptography", err)
            # an unsigned packet still needs development mode, and it verifies nothing
            unsigned = export_avatar(MAGE, FANTASY, None, unsigned=True, now=NOW)
            with self.assertRaises(ImportRefused):
                verify_packet(unsigned, None, now=NOW)

    def test_ci_installs_cryptography_on_every_system(self):
        workflow = (REPO / ".github" / "workflows" / "validate.yml").read_text(encoding="utf-8")
        tests_job = workflow[workflow.index("\n  tests:"):workflow.index("\n  docker:")]
        step = tests_job[tests_job.index("- name: PyYAML and cryptography"):]
        step = step[:step.index("\n      - name:")]
        self.assertIn('"cryptography==', step)
        self.assertNotIn("if:", step)                                  # no system left out


# --------------------------------------------------------------------------------------------------- the command line

@NEEDS_SIGNING
class CommandLineTests(unittest.TestCase):
    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def test_keygen_export_verify_import(self):
        keys = self.tmp / "keys"
        code, out, err = seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example")
        self.assertEqual(code, 0, err)
        key_text = (keys / "k1.key").read_text(encoding="utf-8")
        private = json.loads(key_text)["private_key"]
        self.assertNotIn(private, out + err)
        if os.name == "posix":
            self.assertEqual(stat.S_IMODE(os.stat(keys / "k1.key").st_mode), 0o600)
            self.assertEqual(stat.S_IMODE(os.stat(keys).st_mode), 0o700)
        self.assertEqual(seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example")[0], 2)                  # never overwritten
        self.assertEqual((keys / "k1.key").read_text(encoding="utf-8"), key_text)
        trust = self.tmp / "trust.yaml"
        trust.write_text(out, encoding="utf-8")
        character = self.tmp / "character.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        code, packet_text, err = seed("nexus", "export", str(character), "--pack", str(EXAMPLE), "--key",
                                      str(keys / "k1.key"), "--expires-in", "2")
        self.assertEqual(code, 0, err)
        packet = self.tmp / "packet.json"
        packet.write_text(packet_text, encoding="utf-8")
        self.assertNotIn(private, packet_text)
        code, out, err = seed("nexus", "verify", str(packet), "--trust", str(trust))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["trust"], "signed")
        code, out, err = seed("nexus", "verify", str(packet))
        self.assertEqual(code, 1)
        self.assertIn("refused (no_trust_list)", err)
        ledger = self.tmp / "ledger"
        code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(ledger))
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["report"]["returned_home"])
        code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(ledger))
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused (replay)", err)
        tampered = self.tmp / "tampered.json"
        tampered.write_text(packet_text.replace('"Aeria"', '"Mallory"'), encoding="utf-8")
        code, out, err = seed("nexus", "verify", str(tampered), "--trust", str(trust))
        self.assertEqual(code, 1)
        self.assertIn("refused (damaged)", err)

    def test_a_key_others_can_read_is_not_used(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions")
        keys = self.tmp / "keys"
        self.assertEqual(seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example")[0], 0)
        os.chmod(keys / "k1.key", 0o644)
        character = self.tmp / "character.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        code, out, err = seed("nexus", "export", str(character), "--pack", str(EXAMPLE), "--key", str(keys / "k1.key"))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not private", err)

    def test_usage_errors(self):
        character = self.tmp / "character.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        for argv in (["nexus", "export", str(character), "--pack", str(EXAMPLE)],
                     ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--unsigned", "--key", "k"],
                     ["nexus", "--test", "verify", "x.json"],
                     ["nexus", "keygen", "--keys", "k", "--deployment", "../x", "--world", "w"],
                     ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--unsigned", "--expires-in", "-1"]):
            with self.subTest(argv):
                self.assertEqual(seed(*argv)[0], 2)

    def test_the_legacy_commands_still_work(self):
        code, out, _ = seed("nexus", "--test")
        self.assertEqual(code, 0)
        self.assertIn("PASSED", out)


if __name__ == "__main__":
    unittest.main()
