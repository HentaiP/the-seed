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
import errno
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
                           SigningUnavailable, World, audit_problem, check_character, check_packet_v2, convert_avatar,
                           export_avatar, generate_key, import_avatar, integrity_of, load_domains, load_profile,
                           parse_trust_list, read_world, release_avatar, signing_available, verify_packet)
from theseed.nexus import convert as legacy  # noqa: E402
from theseed.nexus.canonical import CanonicalError, canonical_bytes, parse_json  # noqa: E402
from theseed.nexus.packet import HOME_KEYS, PACKET_KEYS, PACKET_REQUIRED, TARGET_KEYS, PacketError  # noqa: E402
from theseed.nexus.profiles import ProfileCatalog, default_dir, list_profiles  # noqa: E402
from theseed.nexus.trust import NexusTrustError, sign_packet  # noqa: E402
from theseed.fs import PackRoot  # noqa: E402
from theseed.pack.auditing import audit, run_audit  # noqa: E402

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


def ledger_import(avatar: str = "aaa", **more) -> dict:
    """An import record as this version writes it (a v2 packet's), `more` replacing or adding fields."""
    return {"imported_at": "2026-12-18T00:00:00Z", "avatar_id": avatar, "deployment_id": "mw-main",
            "origin_world": "fw", "trust": "signed", "packet_id": f"p-{avatar}", "nonce": f"n-{avatar}",
            "origin_deployment": "fw-main", "expires_at": "2026-12-25T00:00:00Z", **more}


def export(character, world, key, to, ledger=None, **options):
    """`export_avatar` for the world `to` (a World or a world id) at NOW, the home snapshot (if one is sealed) recorded in
    `ledger` (a fresh one when None: then it can never be restored)."""
    options.setdefault("now", NOW)
    return export_avatar(character, world, key, target_world=getattr(to, "world_id", to),
                         ledger=MemoryLedger() if ledger is None else ledger, **options)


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

class CatalogErrorTests(unittest.TestCase):
    def test_catalog_queries_do_not_extend_cached_tracebacks(self):
        with tempfile.TemporaryDirectory() as tmp:
            catalog = ProfileCatalog.load(Path(tmp) / "profiles")
        error = catalog.domains_error
        self.assertIsNotNone(error)
        individual = ProfileCatalog({}, {"standard_melee_v1": error}, None)
        for source in (catalog, individual):
            with self.subTest(source=source):
                original = error.__traceback__
                for _ in range(3):
                    self.assertIn(str(error), source.audit_problem("standard_melee_v1"))
                self.assertIs(error.__traceback__, original)
                with self.assertRaises(ProfileError) as caught:
                    source.get("standard_melee_v1")
                self.assertEqual(caught.exception.missing, error.missing)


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
                    for serving in (False, True):                             # by a root that is open, as a server's is, too
                        with PackRoot.open(root) as opened:
                            report = audit(opened, strict=True, serving=serving, profile_check=audit_problem)
                        self.assertEqual((report.code, message in report.text), (1, True))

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
        self.assertEqual(set(schema["properties"]["target"]["properties"]), TARGET_KEYS)
        self.assertEqual(schema["properties"]["target"]["required"], ["world_id"])
        self.assertIn("expires_at", schema["required"])
        for name in ("origin", "target", "appearance", "home", "signature"):
            self.assertFalse(schema["properties"][name]["additionalProperties"], name)
        self.assertEqual(schema["properties"]["schema"]["const"], "the-seed/nexus-avatar/v2")


@NEEDS_SIGNING
class SigningTests(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()
        self.packet = export(MAGE, FANTASY, self.keys.fantasy, MIST, expires_in=timedelta(hours=1))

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
        packet = export(MAGE, World("elsewhere-world", FANTASY.profile), self.keys.stranger, MIST)
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(packet, self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "untrusted_key")
        self.assertIn("elsewhere/k9 is not in the trust list", str(caught.exception))
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(self.packet, None, now=NOW)
        self.assertEqual(caught.exception.reason, "no_trust_list")

    def test_a_trusted_key_signing_for_another_world_is_refused(self):
        packet = export(MAGE, World("not-its-world", FANTASY.profile), self.keys.fantasy, MIST)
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
        import_avatar(self.packet, MIST, self.keys.trust, ledger, deployment_id="mw-main", now=NOW)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.packet, MIST, self.keys.trust, ledger, deployment_id="mw-main", now=NOW)
        self.assertEqual(caught.exception.reason, "replay")
        same_nonce = {k: v for k, v in self.packet.items() if k != "signature"}
        same_nonce["packet_id"] = "0f0f0f0f-0f0f-4f0f-8f0f-0f0f0f0f0f0f"
        same_nonce["integrity"] = integrity_of(same_nonce)
        same_nonce = sign_packet(same_nonce, self.keys.fantasy)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(same_nonce, MIST, self.keys.trust, ledger, deployment_id="mw-main", now=NOW)
        self.assertIn("nonce", str(caught.exception))
        self.assertEqual(len(ledger.entries), 1)                  # a refusal records nothing

    def test_the_file_ledger_remembers_across_processes(self):
        with tempfile.TemporaryDirectory() as tmp:
            import_avatar(self.packet, MIST, self.keys.trust, FileLedger(Path(tmp) / "ledger"),
                          deployment_id="mw-main", now=NOW)
            with self.assertRaises(ImportRefused):
                import_avatar(self.packet, MIST, self.keys.trust, FileLedger(Path(tmp) / "ledger"),
                              deployment_id="mw-main", now=NOW)
            entries = FileLedger(Path(tmp) / "ledger").entries()
            self.assertEqual([e["packet_id"] for e in entries], [self.packet["packet_id"]])
            if os.name == "posix":
                mode = stat.S_IMODE(os.stat(Path(tmp) / "ledger" / "nexus-imports.jsonl").st_mode)
                self.assertEqual(mode, 0o600)

    def test_unsigned_packets_are_refused_unless_in_development_mode(self):
        unsigned = export(MAGE, FANTASY, None, MIST, unsigned=True)
        self.assertNotIn("signature", unsigned)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(unsigned, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertEqual(caught.exception.reason, "unsigned")
        result = import_avatar(unsigned, MIST, self.keys.trust, MemoryLedger(),
                               deployment_id="mw-main", allow_unsigned=True, now=NOW)
        self.assertEqual(result.report["trust"], "unsigned (development mode)")
        stripped = {k: v for k, v in self.packet.items() if k != "signature"}
        with self.assertRaises(ImportRefused):
            verify_packet(stripped, self.keys.trust, now=NOW)
        with self.assertRaises(NexusError):
            export(MAGE, FANTASY, None, MIST)                               # no key and not asked for unsigned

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
            import_avatar(self.packet, closed, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertEqual(caught.exception.reason, "closed")
        with self.assertRaises(NexusError):
            export(MAGE, World("winged-realm", FANTASY.profile, exports_outbound=False), self.keys.fantasy, MIST)


class LegacyPacketTests(unittest.TestCase):
    def setUp(self):
        self.v1 = convert_avatar({"avatar_id": "pioneer_001", "display_name": "Vanguard",
                                  "origin_world": "winged_fantasy_realm", "height_m": 1.74,
                                  "skills": {"one_handed_sword": 940, "elemental_magic": 300, "glide": 500},
                                  "titles": ["Tower Architect"], "exclusive_items_count": 5}, "floating_tower_melee")

    def test_a_v1_packet_is_read_only_in_development_mode_as_legacy(self):
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.v1, TOWER, None, MemoryLedger(), deployment_id="st-main", now=NOW)
        self.assertEqual(caught.exception.reason, "legacy_unsigned")
        ledger = MemoryLedger()
        result = import_avatar(self.v1, TOWER, None, ledger, deployment_id="st-main", allow_unsigned=True, now=NOW)
        self.assertEqual(result.report["trust"], "legacy v1 (development mode)")
        self.assertEqual(result.character["appearance"]["height_cm"], 174)
        self.assertEqual(result.character["skills"], {"one_handed_sword": 940})
        # magic is suspended here; glide (kept by v1 under its own name) is no canonical domain: kept, never dropped
        self.assertEqual(result.character["suspended_skills"], {"elemental_magic": 300, "glide": 400})
        self.assertEqual(result.report["suspended"]["glide"], "not a known domain")
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(self.v1, TOWER, None, ledger, deployment_id="st-main", allow_unsigned=True, now=NOW)
        self.assertEqual(caught.exception.reason, "replay")

    def test_a_v1_packet_goes_only_to_the_target_it_names(self):
        """Review 2, N7: a v1 packet names a v1 target profile; development mode takes it only into a world with that
        id or that conversion profile. It carries no times, so no expiry is checked (the report says both)."""
        for world in (MIST, FANTASY):
            with self.subTest(world.world_id):
                with self.assertRaises(ImportRefused) as caught:
                    import_avatar(self.v1, world, None, MemoryLedger(), deployment_id="dev", allow_unsigned=True,
                                  now=NOW)
                self.assertEqual(caught.exception.reason, "wrong_target")
        named = World("floating_tower_melee", load_profile("standard_melee_v1"))        # by world id
        import_avatar(self.v1, named, None, MemoryLedger(), deployment_id="dev", allow_unsigned=True, now=NOW)
        report = verify_packet(self.v1, None, allow_unsigned=True, now=NOW).report
        self.assertEqual((report["target_checked"], report["expiry_checked"]), (False, False))
        self.assertEqual(report["target"], {"v1_target_profile": "floating_tower_melee"})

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
        home = MemoryLedger()                                            # the fantasy world's own ledger
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertEqual(visiting.suspended, {"elemental_magic": 810})
        self.assertEqual(visiting.report["suspended"], {"elemental_magic": "suspended by this world's rules"})
        self.assertNotIn("elemental_magic", visiting.character["skills"])
        self.assertEqual(visiting.character["skills"], {"one_handed_sword": 595, "tracking_scouting": 544})
        self.assertFalse(visiting.report["returned_home"])
        self.assertNotIn("glide", json.dumps(visiting.character["skills"]))     # native snapshot not used elsewhere

        back = export(visiting.character, MIST, self.keys.mist, FANTASY)
        self.assertEqual(back["suspended_skills"], {"elemental_magic": 810})
        self.assertEqual(back["home"], out["home"])                      # carried unread
        result = import_avatar(back, FANTASY, self.keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertTrue(result.report["returned_home"])
        self.assertEqual(result.character["skills"], MAGE["skills"])     # as it left, glide included
        self.assertEqual(result.suspended, {})
        self.assertNotIn("home", result.character)
        self.assertEqual(result.report["vault"]["home_vault_ref"], "winged-realm:sylph_07")

    def test_a_suspended_domain_wakes_in_a_world_that_has_it(self):
        key = generate_key("st-main", "k1")
        trust = parse_trust_list({"nexus_trust": 1, "keys": [key.trust_entry(["steel-tower"])]})
        packet = export({**MAGE, "skills": {"one_handed_sword": 900}, "suspended_skills": {"elemental_magic": 640}},
                        TOWER, key, FANTASY)
        woken = import_avatar(packet, FANTASY, trust, MemoryLedger(), deployment_id="wr-main", now=NOW)
        self.assertEqual(woken.character["skills"], {"melee_blade": 855, "elemental_magic": 640})
        self.assertEqual(woken.suspended, {})

    def test_a_home_snapshot_edited_on_the_way_is_not_restored(self):
        home = MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        forged = copy.deepcopy(visiting.character)
        forged["home"]["native_skills"]["elemental_magic"] = 1000            # the visited world lies about home
        back = export(forged, MIST, self.keys.mist, FANTASY)
        with self.assertRaises(ImportRefused) as caught:                    # it would replace the avatar kept here
            import_avatar(back, FANTASY, self.keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        self.assertIn("signature does not match", str(caught.exception))
        result = import_avatar(back, FANTASY, self.keys.trust, home, deployment_id="wr-main", now=NOW, as_visitor=True)
        self.assertFalse(result.report["returned_home"])
        self.assertTrue(result.report["imported_as_visitor"])
        self.assertIn("signature does not match", result.report["home"])
        self.assertEqual(result.character["skills"]["elemental_magic"], 810)  # converted, not the forged 1000

    def test_a_home_snapshot_is_restored_once(self):
        home = MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        first = import_avatar(export(visiting.character, MIST, self.keys.mist, FANTASY), FANTASY,
                              self.keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertTrue(first.report["returned_home"])
        again = export(visiting.character, MIST, self.keys.mist, FANTASY)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(again, FANTASY, self.keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        second = import_avatar(again, FANTASY, self.keys.trust, home, deployment_id="wr-main", now=NOW, as_visitor=True)
        self.assertFalse(second.report["returned_home"])
        self.assertIn("already restored", second.report["home"])

    def test_currency_and_exclusive_items_stay_and_their_vault_is_named(self):
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, vault_ref="vault/wr/0042")
        result = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        for key in ("currency", "inventory", "quests"):
            self.assertNotIn(key, out)
            self.assertNotIn(key, result.character)
        self.assertEqual(result.report["vault"], {"origin_vault_ref": "vault/wr/0042"})   # home's: not read here
        self.assertEqual(result.report["not_transferred"], ["currency", "world_exclusive_items"])
        onward = export(result.character, MIST, self.keys.mist, FANTASY, vault_ref="vault/mw/7")
        self.assertEqual(onward["origin_vault_ref"], "vault/mw/7")
        self.assertEqual(onward["home"]["origin_vault_ref"], "vault/wr/0042")

    def test_appearance_crosses_and_a_value_out_of_range_is_clamped_with_its_original_kept(self):
        tall = {**MAGE, "appearance": {"height_cm": 230, "proportions": {"leg_length": 1.35, "head": 1.0},
                                       "appearance_ref": "humanoid:tall"}}
        out = export(tall, FANTASY, self.keys.fantasy, MIST)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertEqual(visiting.character["appearance"], {"height_cm": 210,
                                                            "proportions": {"head": 1, "leg_length": 1.25},
                                                            "appearance_ref": "humanoid:tall"})
        self.assertEqual(visiting.character["appearance_original"], {"height_cm": 230,
                                                                     "proportions": {"leg_length": 1.35}})
        self.assertEqual(visiting.report["appearance_clamped"]["height_cm"], {"original": 230, "applied": 210})
        onward = export(visiting.character, MIST, self.keys.mist, FANTASY)
        self.assertEqual(onward["appearance"], tall["appearance"])          # the next world sees the original
        home = import_avatar(onward, FANTASY, self.keys.trust, MemoryLedger(), deployment_id="wr-second", now=NOW)
        self.assertEqual(home.character["appearance"], tall["appearance"])
        self.assertNotIn("appearance_original", home.character)
        plain = import_avatar(export(MAGE, FANTASY, self.keys.fantasy, MIST), MIST, self.keys.trust,
                              MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertEqual(plain.character["appearance"], MAGE["appearance"])  # in range: unchanged
        self.assertEqual(plain.report["appearance_clamped"], {})


# --------------------------------------------------------------------------------------------------- bounded input

@NEEDS_SIGNING
class BoundedInputTests(unittest.TestCase):
    def setUp(self):
        self.keys = Keys()
        self.packet = export(MAGE, FANTASY, self.keys.fantasy, MIST)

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
            export(huge, FANTASY, self.keys.fantasy, MIST)
        for bad in ({**MAGE, "display_name": "x" * 49}, {**MAGE, "appearance": {"height_cm": float("nan"),
                                                                                "proportions": {}}},
                    {**MAGE, "skills": {"elemental_magic": 10**20}}, {**MAGE, "avatar_id": "../x"}, []):
            with self.subTest(bad=str(bad)[:40]):
                with self.assertRaises(NexusError):
                    export(bad, FANTASY, self.keys.fantasy, MIST)


# --------------------------------------------------------------------------------------------------- fail closed

class FailClosedTests(unittest.TestCase):
    def test_without_cryptography_nothing_is_signed_or_verified(self):
        signed = None
        if SIGNING:
            keys = Keys()
            signed = export(MAGE, FANTASY, keys.fantasy, MIST)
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
                    import_avatar(signed, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
                with self.assertRaises(SigningUnavailable):
                    export(MAGE, FANTASY, key, MIST)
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
            unsigned = export(MAGE, FANTASY, None, MIST, unsigned=True)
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
        ledger = self.tmp / "ledger"                      # this deployment's: its home snapshots and its imports
        code, packet_text, err = seed("nexus", "export", str(character), "--pack", str(EXAMPLE), "--key",
                                      str(keys / "k1.key"), "--ledger", str(ledger), "--target-world",
                                      "mistweir-example", "--expires-in", "2")
        self.assertEqual(code, 0, err)
        packet = self.tmp / "packet.json"
        packet.write_text(packet_text, encoding="utf-8")
        self.assertNotIn(private, packet_text)
        code, out, err = seed("nexus", "verify", str(packet), "--trust", str(trust))
        self.assertEqual(code, 0, err)
        self.assertEqual(json.loads(out)["trust"], "signed")
        self.assertEqual(json.loads(out)["target"], {"world_id": "mistweir-example"})
        code, out, err = seed("nexus", "verify", str(packet), "--trust", str(trust), "--world", "winged-realm")
        self.assertEqual(code, 1)
        self.assertIn("refused (wrong_target)", err)
        code, out, err = seed("nexus", "verify", str(packet))
        self.assertEqual(code, 1)
        self.assertIn("refused (no_trust_list)", err)
        code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(ledger), "--deployment", "mw-main")
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["report"]["returned_home"])
        code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(ledger), "--deployment", "mw-main")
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
        code, out, err = seed("nexus", "export", str(character), "--pack", str(EXAMPLE), "--key", str(keys / "k1.key"),
                              "--ledger", str(self.tmp / "ledger"), "--target-world", "winged-realm")
        self.assertEqual((code, out), (2, ""))
        self.assertIn("not private", err)

    def test_usage_errors(self):
        character = self.tmp / "character.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        for argv in (["nexus", "export", str(character), "--pack", str(EXAMPLE)],
                     ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--unsigned", "--key", "k"],
                     ["nexus", "--test", "verify", "x.json"],
                     ["nexus", "keygen", "--keys", "k", "--deployment", "../x", "--world", "w"],
                     ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--unsigned", "--expires-in", "-1",
                      "--target-world", "w"],
                     ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--unsigned", "--expires-in", "721",
                      "--target-world", "w"],
                     ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--unsigned", "--target-world", "../w"],
                     ["nexus", "verify", "x.json", "--deployment", "d"]):
            with self.subTest(argv):
                self.assertEqual(seed(*argv)[0], 2)

    def test_the_legacy_commands_still_work(self):
        code, out, _ = seed("nexus", "--test")
        self.assertEqual(code, 0)
        self.assertIn("PASSED", out)


# --------------------------------------------------------------------------------------------------- review 1: M1

@NEEDS_SIGNING
class TargetTests(unittest.TestCase):
    """A packet is for one world (and, when named, one deployment); it expires within 30 days."""

    def setUp(self):
        self.keys = Keys()
        self.tower_trust = parse_trust_list({"nexus_trust": 1, "keys": [self.keys.fantasy.trust_entry(["winged-realm"])]})

    def test_a_packet_imported_by_its_target_is_refused_by_another_world_that_trusts_the_same_key(self):
        packet = export(MAGE, FANTASY, self.keys.fantasy, MIST)
        self.assertEqual(packet["target"], {"world_id": "mistweir-example"})
        import_avatar(packet, MIST, self.keys.trust, MemoryLedger(),
                      deployment_id="mw-main", now=NOW)            # its target takes it
        other = MemoryLedger()
        with self.assertRaises(ImportRefused) as caught:                                 # a second world does not
            import_avatar(packet, TOWER, self.tower_trust, other, deployment_id="st-main", now=NOW)
        self.assertEqual(caught.exception.reason, "wrong_target")
        self.assertIn("for world mistweir-example, not steel-tower", str(caught.exception))
        self.assertEqual(other.entries, [])                                              # a refusal records nothing

    def test_a_packet_for_one_deployment_is_refused_by_the_others(self):
        packet = export(MAGE, FANTASY, self.keys.fantasy, MIST, target_deployment="mw-a")
        self.assertEqual(packet["target"], {"world_id": "mistweir-example", "deployment_id": "mw-a"})
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(packet, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-b", now=NOW)
        self.assertEqual(caught.exception.reason, "wrong_target")
        with self.assertRaises(NexusError) as caught:                     # every import names its deployment
            import_avatar(packet, MIST, self.keys.trust, MemoryLedger(), now=NOW)
        self.assertIn("needs this deployment's id", str(caught.exception))
        import_avatar(packet, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-a", now=NOW)
        verify_packet(packet, self.keys.trust, now=NOW)                  # no world asked for: the check is not made

    def test_the_target_is_covered_by_the_signature(self):
        packet = export(MAGE, FANTASY, self.keys.fantasy, MIST)
        edited = copy.deepcopy(packet)
        edited["target"]["world_id"] = "steel-tower"
        edited["integrity"] = integrity_of(edited)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(edited, TOWER, self.tower_trust, MemoryLedger(), deployment_id="st-main", now=NOW)
        self.assertEqual(caught.exception.reason, "bad_signature")
        for bad in ({}, {"world_id": "../x"}, {"world_id": "w", "extra": 1}, {"world_id": "w", "deployment_id": ""}):
            with self.subTest(target=bad):
                edited = copy.deepcopy(packet)
                edited["target"] = bad
                with self.assertRaises(PacketError):
                    check_packet_v2(edited)
        with self.assertRaises(NexusError):
            export(MAGE, FANTASY, self.keys.fantasy, "../elsewhere")

    def test_expiry_is_required_defaults_to_seven_days_and_is_at_most_thirty(self):
        packet = export(MAGE, FANTASY, self.keys.fantasy, MIST)
        self.assertEqual(packet["exported_at"], "2026-12-19T03:00:00Z")
        self.assertEqual(packet["expires_at"], "2026-12-26T03:00:00Z")                   # DEFAULT_LIFETIME
        self.assertEqual(export(MAGE, FANTASY, self.keys.fantasy, MIST, expires_in=timedelta(days=30))["expires_at"],
                         "2027-01-18T03:00:00Z")
        for lifetime in (timedelta(days=30, seconds=1), timedelta(0), timedelta(hours=-1)):
            with self.subTest(lifetime=lifetime):
                with self.assertRaises(NexusError):
                    export(MAGE, FANTASY, self.keys.fantasy, MIST, expires_in=lifetime)
        without = {k: v for k, v in packet.items() if k not in ("expires_at", "signature")}
        without["integrity"] = integrity_of(without)
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(sign_packet(without, self.keys.fantasy), self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "invalid")
        self.assertIn("missing expires_at", str(caught.exception))
        too_long = {k: v for k, v in packet.items() if k != "signature"}                # signed by a trusted key,
        too_long["expires_at"] = "2027-01-18T03:00:01Z"                                  # but 30 days and a second
        too_long["integrity"] = integrity_of(too_long)
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(sign_packet(too_long, self.keys.fantasy), self.keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "invalid")
        self.assertIn("at most 30 days", str(caught.exception))
        with self.assertRaises(ImportRefused) as caught:
            verify_packet(packet, self.keys.trust, now=NOW + timedelta(days=7))
        self.assertEqual(caught.exception.reason, "expired")


# --------------------------------------------------------------------------------------------------- review 1: M2

@NEEDS_SIGNING
class HomeSnapshotTests(unittest.TestCase):
    """Only the latest snapshot the home world's ledger recorded for an avatar is restored, once."""

    def setUp(self):
        self.keys = Keys()
        self.home = MemoryLedger()                     # the fantasy world's ledger: its home seals and its imports

    def leave_and_come_back(self, character, at):
        """`character` leaves the fantasy world at `at` (a snapshot sealed and recorded), visits the example world,
        and comes back: the packet that brings it home."""
        out = export(character, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=at)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=at)
        return export(visiting.character, MIST, self.keys.mist, FANTASY, now=at)

    def test_an_older_snapshot_cannot_roll_the_avatar_back(self):
        strong = {**MAGE, "skills": {**MAGE["skills"], "elemental_magic": 900}}
        weak = {**MAGE, "skills": {**MAGE["skills"], "elemental_magic": 100}}
        back_s1 = self.leave_and_come_back(strong, NOW)                         # S1: sealed at 900
        release_avatar(self.home, "sylph_07",
                       deployment_id="wr-main", now=NOW)                          # away: only a release lets it leave
        back_s2 = self.leave_and_come_back(weak, NOW + timedelta(minutes=1))    # S2: sealed later at 100
        later = NOW + timedelta(minutes=2)
        second = import_avatar(back_s2, FANTASY, self.keys.trust, self.home, deployment_id="wr-main", now=later)
        self.assertTrue(second.report["returned_home"])
        self.assertEqual(second.character["skills"]["elemental_magic"], 100)
        with self.assertRaises(ImportRefused) as caught:                    # S2, then S1: S1 not used
            import_avatar(back_s1, FANTASY, self.keys.trust, self.home, deployment_id="wr-main", now=later)
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        first = import_avatar(back_s1, FANTASY, self.keys.trust, self.home,
                              deployment_id="wr-main", now=later, as_visitor=True)
        self.assertFalse(first.report["returned_home"])
        self.assertIn("not the latest one", first.report["home"])
        self.assertNotIn("glide", first.character["skills"])                    # converted, not the native 900 set

    def test_the_older_snapshot_is_refused_in_either_order(self):
        back_s1 = self.leave_and_come_back(MAGE, NOW)
        release_avatar(self.home, "sylph_07", deployment_id="wr-main", now=NOW)
        back_s2 = self.leave_and_come_back(MAGE, NOW + timedelta(minutes=1))
        later = NOW + timedelta(minutes=2)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(back_s1, FANTASY, self.keys.trust, self.home, deployment_id="wr-main", now=later)
        self.assertIn("not the latest one", str(caught.exception))
        first = import_avatar(back_s1, FANTASY, self.keys.trust, self.home,
                              deployment_id="wr-main", now=later, as_visitor=True)
        self.assertFalse(first.report["returned_home"])
        self.assertIn("not the latest one", first.report["home"])
        self.assertTrue(import_avatar(back_s2, FANTASY, self.keys.trust, self.home,
                                      deployment_id="wr-main", now=later).report["returned_home"])

    def test_a_snapshot_this_ledger_did_not_record_is_not_restored(self):
        back = self.leave_and_come_back(MAGE, NOW)
        with self.assertRaises(ImportRefused) as caught:                  # its own deployment, a ledger without it
            import_avatar(back, FANTASY, self.keys.trust, MemoryLedger(), deployment_id="wr-main", now=NOW)
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        self.assertIn("no record of sealing", str(caught.exception))
        result = import_avatar(back, FANTASY, self.keys.trust, MemoryLedger(), deployment_id="wr-second", now=NOW)
        self.assertFalse(result.report["returned_home"])                   # another deployment: a visitor
        self.assertIn("only the deployment that sealed the snapshot restores it", result.report["home"])

    def test_a_signed_export_at_home_needs_the_ledger(self):
        with self.assertRaises(NexusError) as caught:
            export_avatar(MAGE, FANTASY, self.keys.fantasy, target_world="mistweir-example", now=NOW)
        self.assertIn("ledger", str(caught.exception))
        visiting = import_avatar(export(MAGE, FANTASY, self.keys.fantasy, MIST), MIST, self.keys.trust,
                                 MemoryLedger(), deployment_id="mw-main", now=NOW)
        export_avatar(visiting.character, MIST, self.keys.mist, target_world="winged-realm", now=NOW)  # no seal: none
        sealed = [e for e in self.home.entries if e.get("event") == "home_sealed"]
        self.assertEqual(sealed, [])
        self.leave_and_come_back(MAGE, NOW)
        sealed = [e for e in self.home.entries if e.get("event") == "home_sealed"]
        self.assertEqual(len(sealed), 1)
        self.assertEqual(sealed[0]["avatar_id"], "sylph_07")
        self.assertNotIn("packet_id", sealed[0])            # the outgoing packet is not one this ledger imported

    def test_a_home_block_sealed_after_the_packet_carrying_it_is_invalid(self):
        packet = export(MAGE, FANTASY, self.keys.fantasy, MIST)
        edited = copy.deepcopy(packet)
        edited["home"]["sealed_at"] = "2026-12-19T03:05:01Z"         # exported_at + 5 minutes + 1 second
        with self.assertRaises(PacketError) as caught:
            check_packet_v2(edited)
        self.assertIn("sealed_at must not come after exported_at", str(caught.exception))
        edited["home"]["sealed_at"] = "2026-12-19T03:05:00Z"         # within the skew: well formed
        check_packet_v2(edited)

    def test_another_trusted_world_can_use_up_the_snapshot_but_not_read_a_different_one(self):
        """The known limit (NEXUS_PROTOCOL.md): a world the home trusts and the avatar visited holds the sealed block
        and may send it home first. The home restores it once, as it would for the avatar (no skill is gained), and
        the ledger names who sent it; the avatar's own return is then converted."""
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        early = import_avatar(export(visiting.character, MIST, self.keys.mist, FANTASY), FANTASY, self.keys.trust,
                              self.home, deployment_id="wr-main", now=NOW)
        self.assertTrue(early.report["returned_home"])
        self.assertEqual(early.character["skills"], MAGE["skills"])              # what it left with, no more
        restored = [e for e in self.home.entries if "home_snapshot_id" in e]
        self.assertEqual(restored[0]["origin_world"], "mistweir-example")
        late_packet = export(visiting.character, MIST, self.keys.mist, FANTASY)
        with self.assertRaises(ImportRefused) as caught:                     # never over the avatar kept here
            import_avatar(late_packet, FANTASY, self.keys.trust, self.home, deployment_id="wr-main", now=NOW)
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        late = import_avatar(late_packet, FANTASY, self.keys.trust, self.home,
                             deployment_id="wr-main", now=NOW, as_visitor=True)
        self.assertFalse(late.report["returned_home"])
        self.assertIn("already restored", late.report["home"])


# --------------------------------------------------------------------------------------------------- review 1: MINOR

class StrictFormTests(unittest.TestCase):
    """MINOR 1-4 and 9: one written form for a time, a signature and a key; no invisible text; signing prefixes."""

    def test_a_time_takes_ascii_digits_only(self):
        from theseed.nexus.packet import parse_time
        self.assertEqual(parse_time("2026-12-19T03:00:00Z", "t"), NOW)
        for bad in ("\uff12\uff10\uff12\uff16-12-19T03:00:00Z",          # full-width digits
                    "2026-12-19T03:00:0\u0660Z",                          # an Arabic-Indic zero
                    "2026-12-19T03:00:00", "2026-12-19 03:00:00Z"):
            with self.subTest(bad=bad):
                with self.assertRaises(PacketError):
                    parse_time(bad, "t")

    def test_text_with_bidi_zero_width_or_line_separators_is_refused(self):
        from theseed.nexus.packet import _clean_text
        for bad in ("Ae\u202eria", "Ae\u200bria", "Ae\u2028ria", "Ae\u2029ria", "\ufeffAeria", "Ae\u2066ria",
                    "Ae\u00adria", "Ae\u2060ria", "Ae\x85ria", "Ae\x1bria", "\u200b", "\u3164", " "):
            with self.subTest(bad=repr(bad)):
                with self.assertRaises(PacketError):
                    _clean_text(bad, "display_name", 48)
                with self.assertRaises(NexusError):
                    check_character({**MAGE, "display_name": bad})
                with self.assertRaises(NexusError):
                    check_character({**MAGE, "titles": [bad]})
        for good in ("\u9727\u5830\u306e\u30a2\u30a8\u30ea\u30a2", "Aeria the Wind",
                     "\U0001f469\u200d\U0001f680",                     # an emoji sequence: the joiner is allowed
                     "\u0645\u0631\u062d\u0628\u0627", "Zo\u00eb", "Aeria\u00a0II"):
            with self.subTest(good=good):
                self.assertEqual(_clean_text(good, "display_name", 48), good)

    def test_a_float_has_no_exponent_form(self):
        self.assertEqual(canonical_bytes(0.0001), b"0.0001")
        self.assertEqual(canonical_bytes(123456789012345.5), b"123456789012345.5")
        for value in (1e-5, 9.99e-5, 1e15 + 0.5):
            with self.subTest(value=value):
                with self.assertRaises(CanonicalError):
                    canonical_bytes(value)
        for value in (0.0001, 0.00012345, 0.5, 1.25, 174.5, 9999.999, 123456789012345.5):
            self.assertNotIn(b"e", canonical_bytes(value))

    @NEEDS_SIGNING
    def test_a_signature_or_a_key_has_one_base64_form(self):
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        value = packet["signature"]["value"]
        self.assertIn(value[-3], "AQgw")
        other = {"A": "B", "Q": "R", "g": "h", "w": "x"}[value[-3]]       # the same 64 bytes, another spelling
        self.assertEqual(base64.b64decode(value[:-3] + other + "=="), base64.b64decode(value))
        edited = copy.deepcopy(packet)
        edited["signature"]["value"] = value[:-3] + other + "=="
        with self.assertRaises(PacketError):
            check_packet_v2(edited)
        entry = keys.fantasy.trust_entry(["winged-realm"])
        public = entry["public_key"]
        bits = "AEIMQUYcgkosw048"
        self.assertIn(public[-2], bits)
        alphabet = "ABCDEFGHIJKLMNOPQRSTUVWXYZabcdefghijklmnopqrstuvwxyz0123456789+/"
        spelled = public[:-2] + alphabet[alphabet.index(public[-2]) + 1] + "="     # same 32 bytes, non-zero pad bits
        self.assertEqual(base64.b64decode(spelled), base64.b64decode(public))
        with self.assertRaises(NexusTrustError):
            parse_trust_list({"nexus_trust": 1, "keys": [{**entry, "public_key": spelled}]})

    @NEEDS_SIGNING
    def test_packet_signatures_and_home_seals_are_made_over_different_prefixes(self):
        from theseed.nexus.packet import (HOME_SIGNING_PREFIX, PACKET_SIGNING_PREFIX, home_signing_bytes,
                                          signing_bytes)
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        self.assertTrue(signing_bytes(packet).startswith(PACKET_SIGNING_PREFIX))
        self.assertTrue(home_signing_bytes(packet["home"]).startswith(HOME_SIGNING_PREFIX))
        self.assertNotEqual(PACKET_SIGNING_PREFIX, HOME_SIGNING_PREFIX)
        body = {k: v for k, v in packet.items() if k != "signature"}
        bare = {**body, "signature": {"alg": "ed25519", "value": keys.fantasy.sign(canonical_bytes(body))}}
        with self.assertRaises(ImportRefused) as caught:                 # signed without the prefix: refused
            verify_packet(bare, keys.trust, now=NOW)
        self.assertEqual(caught.exception.reason, "bad_signature")
        home = packet["home"]                                            # a seal's bytes never verify as a packet's
        as_packet = {**body, "signature": {"alg": "ed25519", "value": home["seal"]["value"]}}
        with self.assertRaises(ImportRefused):
            verify_packet(as_packet, keys.trust, now=NOW)


class LedgerTests(unittest.TestCase):
    """MINOR 5 and 8: the ledger forgets what expired, stays bounded, and a MemoryLedger is one step per thread."""

    @NEEDS_SIGNING
    def test_expired_imports_are_pruned_so_the_ledger_does_not_fill(self):
        keys = Keys()
        ledger = MemoryLedger()
        first = export(MAGE, FANTASY, keys.fantasy, MIST, expires_in=timedelta(hours=1))
        import_avatar(first, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW)
        self.assertEqual([e["packet_id"] for e in ledger.entries], [first["packet_id"]])
        later = NOW + timedelta(hours=1) + timedelta(days=1)                 # expired, and the grace day gone
        second = export(MAGE, FANTASY, keys.fantasy, MIST, now=later)
        import_avatar(second, MIST, keys.trust, ledger, deployment_id="mw-main", now=later + timedelta(seconds=1))
        self.assertEqual([e["packet_id"] for e in ledger.entries], [second["packet_id"]])
        with self.assertRaises(ImportRefused) as caught:                      # the forgotten one is still refused
            import_avatar(first, MIST, keys.trust, ledger, deployment_id="mw-main", now=later)
        self.assertEqual(caught.exception.reason, "expired")

    def test_pruning_keeps_the_latest_home_event_of_every_avatar(self):
        from theseed.nexus.exchange import prune_entries
        old = "2026-01-01T00:00:00Z"

        def sealed(avatar, snapshot):                 # a home_sealed record as this version writes it
            return {"event": "home_sealed", "recorded_at": old, "avatar_id": avatar, "snapshot_id": snapshot,
                    "deployment_id": "mw-main", "sealed_at": old, "key_id": "k1", "exported_packet_id": f"x-{snapshot}",
                    "target_world": "fw", "expires_at": old}

        def imported(avatar, packet_id, **more):     # an import as this version writes it
            return ledger_import(avatar, imported_at=old, packet_id=packet_id, nonce=f"n-{packet_id}", **more)

        def restored(avatar, packet_id, snapshot):    # an import that restored the home snapshot
            return imported(avatar, packet_id, expires_at=old, home_snapshot_id=snapshot, origin_key_id="k1",
                            home_sealed_at=old, home_deployment_id="mw-main")

        v1 = {"imported_at": old, "avatar_id": "ddd", "deployment_id": "mw-main", "origin_world": "fw",
              "trust": "legacy v1 (development mode)", "legacy_integrity": "sha256:x"}
        entries = [
            sealed("aaa", "s1"),                                                                  # superseded by s2
            sealed("aaa", "s2"),                                                                  # superseded: restored
            restored("aaa", "p1", "s2"),                                                          # latest: kept
            sealed("bbb", "s3"),                                                                  # latest: kept
            imported("ccc", "p2", expires_at=old),                                                # expired: dropped
            imported("ccc", "p3", expires_at="2026-12-19T00:00:00Z"),                             # grace
            v1,                                                                                   # no expiry: kept
        ]
        kept = prune_entries(entries, NOW)
        self.assertEqual(kept, [entries[2], entries[3], entries[5], entries[6]])

    @NEEDS_SIGNING
    def test_the_file_ledger_is_rewritten_without_what_was_pruned(self):
        keys = Keys()
        with tempfile.TemporaryDirectory() as tmp:
            directory = Path(tmp) / "ledger"
            for hour in range(3):
                at = NOW + timedelta(hours=hour)
                import_avatar(export(MAGE, FANTASY, keys.fantasy, MIST, expires_in=timedelta(hours=1), now=at),
                              MIST, keys.trust, FileLedger(directory), deployment_id="mw-main", now=at)
            path = directory / "nexus-imports.jsonl"
            self.assertEqual(len(path.read_text(encoding="utf-8").splitlines()), 3)
            later = NOW + timedelta(days=3)
            last = export(MAGE, FANTASY, keys.fantasy, MIST, now=later)
            import_avatar(last, MIST, keys.trust, FileLedger(directory), deployment_id="mw-main", now=later)
            lines = path.read_text(encoding="utf-8").splitlines()
            self.assertEqual([json.loads(line)["packet_id"] for line in lines], [last["packet_id"]])
            if os.name == "posix":
                self.assertEqual(stat.S_IMODE(os.stat(path).st_mode), 0o600)
            with self.assertRaises(ImportRefused):
                import_avatar(last, MIST, keys.trust, FileLedger(directory), deployment_id="mw-main", now=later)

    @NEEDS_SIGNING
    def test_a_memory_ledger_shared_by_threads_takes_a_packet_once(self):
        import threading
        keys = Keys()
        packet = export(MAGE, FANTASY, keys.fantasy, MIST)
        ledger = MemoryLedger()
        outcomes: list[str] = []
        start = threading.Barrier(8)

        def take():
            start.wait()
            try:
                import_avatar(packet, MIST, keys.trust, ledger, deployment_id="mw-main", now=NOW)
                outcomes.append("taken")
            except ImportRefused as exc:
                outcomes.append(exc.reason)
        threads = [threading.Thread(target=take) for _ in range(8)]
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join()
        self.assertEqual(sorted(outcomes), ["replay"] * 7 + ["taken"])
        self.assertEqual(len(ledger.entries), 1)


class FormatTests(unittest.TestCase):
    """MINOR 8 and 12: a format number is an integer, and a time without a zone is refused."""

    def test_true_is_not_format_1(self):
        for value in (True, 1.0, "1"):
            with self.subTest(value=value):
                with self.assertRaises(NexusTrustError):
                    parse_trust_list({"nexus_trust": value, "keys": []})
        parse_trust_list({"nexus_trust": 1, "keys": []})
        from theseed.nexus.trust import key_from_file_bytes
        doc = {"nexus_key": True, "algorithm": "ed25519", "deployment_id": "d", "key_id": "k",
               "private_key": base64.b64encode(bytes(32)).decode(), "public_key": "x"}
        with self.assertRaises(NexusTrustError) as caught:
            key_from_file_bytes(json.dumps(doc).encode())
        self.assertIn("nexus_key: 1", str(caught.exception))
        for data in (b"[" * 200_000, b'{"nexus_key": NaN}', b'{"nexus_key": 1, "nexus_key": 1}', b"\xff", b"{"):
            with self.assertRaisesRegex(NexusTrustError, "the key file is not JSON"):
                key_from_file_bytes(data)

    def test_a_naive_now_is_refused(self):
        naive = datetime(2026, 12, 19, 3, 0, 0)
        with self.assertRaises(NexusError):
            export_avatar(MAGE, FANTASY, None, target_world="w", unsigned=True, now=naive)
        unsigned = export(MAGE, FANTASY, None, MIST, unsigned=True)
        with self.assertRaises(NexusError):
            verify_packet(unsigned, None, allow_unsigned=True, now=naive)
        with self.assertRaises(NexusError):
            import_avatar(unsigned, MIST, None, MemoryLedger(), deployment_id="mw-main", allow_unsigned=True, now=naive)
        taipei = timezone(timedelta(hours=8))
        verify_packet(unsigned, None, allow_unsigned=True, now=datetime(2026, 12, 19, 11, 0, 0, tzinfo=taipei))


class LazyProfileTests(unittest.TestCase):
    """MINOR 11: importing the package reads no profile; a damaged one fails only what uses it (and v1 uses none)."""

    def test_a_broken_profiles_directory_does_not_break_the_import(self):
        import importlib
        from theseed.nexus import profiles
        with tempfile.TemporaryDirectory() as tmp:
            (Path(tmp) / "domains.yaml").write_text("nexus_domains: [unclosed\n", encoding="utf-8")
            try:
                with mock.patch.object(profiles, "default_dir", lambda: Path(tmp)):
                    importlib.reload(legacy)                       # what importing the package runs: nothing read
                    self.assertIn("winged_fantasy_realm", legacy.WORLD_PROFILES)     # v1 reads no profile at all
                    from theseed.nexus.rules import check_target
                    self.assertEqual(check_target("winged_fantasy_realm"), "winged_fantasy_realm")
                    with self.assertRaises(ProfileError):
                        load_profile("standard_melee_v1")         # what needs a profile says why it cannot have it
            finally:
                importlib.reload(legacy)
        self.assertIn("winged_fantasy_realm", legacy.WORLD_PROFILES)

    def test_importing_the_package_in_a_fresh_interpreter_reads_no_profile(self):
        code = ("import sys; sys.path[:0] = %r\n"
                "from pathlib import Path\n"
                "import theseed.nexus.profiles as p\n"
                "p.default_dir = lambda: Path('/nonexistent/profiles')\n"
                "import theseed.nexus, theseed.nexus.convert as c, theseed.pack.auditing\n"
                "print(sorted(theseed.nexus.WORLD_PROFILES) == sorted(c.WORLD_PROFILES))\n") % [
                    str(p) for p in sorted(HERE.parent.glob("*/src"), reverse=True)]
        import subprocess
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual(out.returncode, 0, out.stderr)
        self.assertEqual(out.stdout.split(), ["True"])

    def test_the_converter_does_without_the_markdown_parser(self):
        """`scripts/nexus_convert.py` needs PyYAML alone: what reads a README is loaded when one is read."""
        code = ("import sys; sys.path[:0] = %r; sys.modules['markdown_it'] = None\n"
                "import theseed.nexus, theseed.nexus.profiles, theseed.nexus.convert\n"
                "import theseed.pack\n"
                "try:\n    theseed.pack.audit\n    print('loaded')\nexcept ImportError as exc:\n    print('markdown' in str(exc))\n") % [
                    str(p) for p in sorted(HERE.parent.glob("*/src"), reverse=True)]
        import subprocess
        out = subprocess.run([sys.executable, "-I", "-c", code], capture_output=True, text=True, timeout=120)
        self.assertEqual((out.returncode, out.stdout.split()), (0, ["True"]), out.stderr)


@NEEDS_SIGNING
class CommandLineFixTests(unittest.TestCase):
    """MINOR 6, 7 and 8 on the command line; M1 and M2 through it."""

    def setUp(self):
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.character = self.tmp / "character.json"
        self.character.write_text(json.dumps(MAGE), encoding="utf-8")

    def keygen(self, keys: Path, key_id: str = "k1", world: str = "mistweir-example") -> tuple[int, str, str]:
        return seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", key_id,
                    "--world", world)

    def test_a_system_error_is_one_line_and_exit_3(self):
        keys = self.tmp / "keys"
        code, trust_text, err = self.keygen(keys)
        self.assertEqual(code, 0, err)
        trust = self.tmp / "trust.yaml"
        trust.write_text(trust_text, encoding="utf-8")
        code, packet_text, err = seed("nexus", "export", str(self.character), "--pack", str(EXAMPLE), "--key",
                                      str(keys / "k1.key"), "--ledger", str(self.tmp / "ledger"),
                                      "--target-world", "mistweir-example")
        self.assertEqual(code, 0, err)
        packet = self.tmp / "packet.json"
        packet.write_text(packet_text, encoding="utf-8")
        from theseed.fs import SaveRoot
        timeout = TimeoutError(errno.ETIMEDOUT, "the lock was not obtained in time", "nexus-imports.lock")
        with mock.patch.object(SaveRoot, "lock", side_effect=timeout):
            code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                                  "--ledger", str(self.tmp / "ledger"), "--deployment", "mw-main")
        self.assertEqual((code, out), (3, ""))
        self.assertIn("seed nexus import: system error: nexus-imports.lock: the lock was not obtained in time", err)
        self.assertNotIn("Traceback", err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        with mock.patch.object(SaveRoot, "append", side_effect=OSError(errno.ENOSPC, "No space left on device")):
            code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                                  "--ledger", str(self.tmp / "ledger"), "--deployment", "mw-main")
        self.assertEqual(code, 3)
        self.assertIn("No space left on device", err)
        code, out, err = seed("nexus", "import", str(packet), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(self.tmp / "ledger"), "--deployment", "mw-main")
        self.assertEqual(code, 0, err)                                       # nothing was recorded by the failures

    def test_no_command_for_an_escaped_path(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions")
        keys = self.tmp / "keys\tdir"
        keys.mkdir()
        os.chmod(keys, 0o755)
        code, _, err = self.keygen(keys)
        self.assertEqual(code, 2)
        self.assertNotIn("chmod 700", err)
        self.assertIn(r"keys\tdir", err)


    def test_keygen_refuses_an_existing_directory_others_may_use(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions")
        keys = self.tmp / "shared"
        keys.mkdir()
        os.chmod(keys, 0o755)
        code, out, err = self.keygen(keys)
        self.assertEqual((code, out), (2, ""))
        self.assertIn("is not private", err)
        self.assertIn("chmod 700", err)
        self.assertEqual(list(keys.iterdir()), [])                            # nothing written
        os.chmod(keys, 0o700)
        self.assertEqual(self.keygen(keys)[0], 0)
        os.chmod(keys / "k1.key", 0o644)                                        # an existing key: never overwritten
        code, out, err = self.keygen(keys)
        self.assertEqual(code, 2)
        self.assertIn("already in", err)

    def test_a_trust_list_others_may_write_is_not_used(self):
        if os.name != "posix":
            self.skipTest("POSIX permissions")
        keys = self.tmp / "keys"
        code, trust_text, err = self.keygen(keys)
        self.assertEqual(code, 0, err)
        trust = self.tmp / "trust.yaml"
        trust.write_text(trust_text, encoding="utf-8")
        code, packet_text, err = seed("nexus", "export", str(self.character), "--pack", str(EXAMPLE), "--key",
                                      str(keys / "k1.key"), "--ledger", str(self.tmp / "ledger"),
                                      "--target-world", "mistweir-example")
        packet = self.tmp / "packet.json"
        packet.write_text(packet_text, encoding="utf-8")
        os.chmod(trust, 0o666)
        code, out, err = seed("nexus", "verify", str(packet), "--trust", str(trust))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("group or others may write to it", err)
        os.chmod(trust, 0o644)
        self.assertEqual(seed("nexus", "verify", str(packet), "--trust", str(trust))[0], 0)

    def test_export_names_its_target_and_another_world_refuses_it(self):
        keys = self.tmp / "keys"
        code, trust_text, err = self.keygen(keys)
        trust = self.tmp / "trust.yaml"
        trust.write_text(trust_text.replace("[mistweir-example]", "[mistweir-example, other-world]"),
                         encoding="utf-8")
        code, packet_text, err = seed("nexus", "export", str(self.character), "--pack", str(EXAMPLE), "--key",
                                      str(keys / "k1.key"), "--ledger", str(self.tmp / "ledger"),
                                      "--target-world", "other-world", "--target-deployment", "ow-1")
        self.assertEqual(code, 0, err)
        packet = json.loads(packet_text)
        self.assertEqual(packet["target"], {"world_id": "other-world", "deployment_id": "ow-1"})
        path = self.tmp / "packet.json"
        path.write_text(packet_text, encoding="utf-8")
        code, out, err = seed("nexus", "import", str(path), "--pack", str(EXAMPLE), "--trust", str(trust),
                              "--ledger", str(self.tmp / "elsewhere"), "--deployment", "mw-main")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused (wrong_target)", err)
        code, out, err = seed("nexus", "verify", str(path), "--trust", str(trust), "--world", "other-world",
                              "--deployment", "ow-1")
        self.assertEqual(code, 0, err)
        code, out, err = seed("nexus", "export", str(self.character), "--pack", str(EXAMPLE), "--key",
                              str(keys / "k1.key"), "--target-world", "other-world")       # home, but no ledger
        self.assertEqual((code, out), (2, ""))
        self.assertIn("ledger", err)


if __name__ == "__main__":
    unittest.main()
