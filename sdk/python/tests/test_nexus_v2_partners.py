#!/usr/bin/env python3
"""Seed Nexus v2, decision 8b: a skill learned away comes home only between worlds that declare each other partners.

    python sdk/python/tests/test_nexus_v2_partners.py

- The home world declares its partners in its world pack (`nexus_compatibility.partners`); the world that signs the
  packet bringing the avatar home declares its own inside that packet (`origin.partners`, from its world pack), where
  the signature covers it.
- Both, with a signed and trusted packet whose home snapshot is restored: a domain the avatar took up away and has no
  native skill for is added at the home ratio, within the cap; never one the home profile does not know, suspends,
  maps to nothing or closes (`returns: false`), nor one held suspended at home. Anything else is listed in `not_taken`
  with the reason.
- One side only, ids that do not match, or a declaration edited on the way (the signature fails): nothing new is added.
- The declaration's form: the packet, its schema, `world_from_manifest` and the strict audit.

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import copy
import dataclasses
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

import yaml  # noqa: E402

from test_nexus_v2 import EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, PROFILES, REPO, Keys, export  # noqa: E402
from theseed.nexus import (ImportRefused, MemoryLedger, NexusError, World, import_avatar, load_domains,  # noqa: E402
                           world_from_manifest)
from theseed.nexus import exchange  # noqa: E402
from theseed.nexus.packet import MAX_PARTNERS, ORIGIN_KEYS, PacketError, check_packet_v2, integrity_of  # noqa: E402
from theseed.nexus.profiles import parse_profile  # noqa: E402
from theseed.nexus.trust import sign_packet  # noqa: E402


def fantasy(**change) -> World:
    """The fantasy world, its profile or its partners changed: `cap`, `returns_false` (domains), `partners`."""
    doc = yaml.safe_load((PROFILES / "winged_fantasy_realm.yaml").read_text(encoding="utf-8"))
    if "cap" in change:
        doc["skills"]["cap"] = change["cap"]
    for domain in change.get("returns_false", ()):
        doc["skills"]["map"][domain]["returns"] = False
    profile = parse_profile(doc, "winged_fantasy_realm", load_domains(PROFILES))
    return World("winged-realm", profile, partners=frozenset(change.get("partners", ())))


def mist(partners=()) -> World:
    return dataclasses.replace(MIST, partners=frozenset(partners))


@NEEDS_SIGNING
class PartnerTests(unittest.TestCase):
    """8b: a skill the avatar took up away comes home only when the two worlds declare each other partners: the home
    in its world pack, the other inside the packet it signed."""

    def setUp(self):
        self.keys = Keys()

    def trip(self, home_world: World, away_world: World, learn: dict, edit=None):
        """MAGE leaves `home_world` for `away_world`, learns `learn` there (local skills of that world), comes back."""
        home = MemoryLedger()
        out = export(MAGE, home_world, self.keys.fantasy, away_world, ledger=home)
        visiting = import_avatar(out, away_world, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        trained = copy.deepcopy(visiting.character)
        trained["skills"].update(learn)
        back = export(trained, away_world, self.keys.mist, home_world)
        if edit is not None:
            back = edit(back)
        return import_avatar(back, home_world, self.keys.trust, home, deployment_id="wr-main", now=NOW)

    LEARN = {"parry_deflection": 800, "two_handed_weapon": 500}

    def test_one_side_only_brings_nothing_new(self):
        for home_partners, away_partners, says in (({"mistweir-example"}, (), "does not declare this world"),
                                                   ((), {"winged-realm"}, "this world does not declare"),
                                                   ((), (), "are not partners")):
            with self.subTest(home=home_partners, away=away_partners):
                result = self.trip(fantasy(partners=home_partners), mist(away_partners), self.LEARN)
                self.assertTrue(result.report["returned_home"])
                self.assertEqual(sorted(result.character["skills"]), sorted(MAGE["skills"]))
                returned = result.report["returned"]
                self.assertEqual(returned["added"], {})
                self.assertFalse(returned["partners"]["mutual"])
                for domain, value in (("parry_deflection", 800), ("two_handed_weapon", 500)):
                    self.assertEqual(returned["not_taken"][domain]["carried"], value)
                    self.assertIn(says, returned["not_taken"][domain]["note"])

    def test_both_sides_bring_it_home_at_the_home_ratio_within_the_cap(self):
        result = self.trip(fantasy(partners={"mistweir-example"}), mist({"winged-realm"}), self.LEARN)
        returned = result.report["returned"]
        self.assertTrue(returned["partners"]["mutual"])
        self.assertEqual(result.character["skills"]["aerial_parry"], 720)              # 800 x 0.9
        self.assertEqual(result.character["skills"]["two_handed_weapon"], 400)         # 500 x 0.8 (default_ratio)
        self.assertEqual(returned["added"]["aerial_parry"], {"domain": "parry_deflection", "carried": 800,
                                                             "converted": 720, "adopted": 720})
        self.assertEqual(result.character["skills"]["melee_blade"], 700)               # the natives as before
        capped = self.trip(fantasy(partners={"mistweir-example"}, cap=600), mist({"winged-realm"}), self.LEARN)
        self.assertEqual(capped.character["skills"]["aerial_parry"], 600)
        closed = self.trip(fantasy(partners={"mistweir-example"}, returns_false=["parry_deflection"]),
                           mist({"winged-realm"}), self.LEARN)
        self.assertNotIn("aerial_parry", closed.character["skills"])
        self.assertIn("returns: false", closed.report["returned"]["not_taken"]["parry_deflection"]["note"])

    def test_a_declaration_edited_on_the_way_breaks_the_signature(self):
        def claim_partnership(packet):
            forged = copy.deepcopy(packet)
            forged["origin"]["partners"] = ["winged-realm"]
            forged["integrity"] = integrity_of(forged)                        # integrity is anyone's to recompute
            return forged
        with self.assertRaises(ImportRefused) as caught:
            self.trip(fantasy(partners={"mistweir-example"}), mist(), self.LEARN, edit=claim_partnership)
        self.assertEqual(caught.exception.reason, "bad_signature")

    def test_declarations_naming_other_worlds(self):
        for home_partners, away_partners in (({"mistweir-example"}, {"another-world"}),
                                             ({"another-world"}, {"winged-realm"}),
                                             ({"another-world"}, {"another-world"})):
            with self.subTest(home=home_partners, away=away_partners):
                result = self.trip(fantasy(partners=home_partners), mist(away_partners), self.LEARN)
                self.assertFalse(result.report["returned"]["partners"]["mutual"])
                self.assertEqual(result.report["returned"]["added"], {})
                self.assertIn("parry_deflection", result.report["returned"]["not_taken"])

    def test_what_the_home_profile_cannot_take_stays_out_between_partners_too(self):
        world = fantasy(partners={"mistweir-example"})
        home = {"native_skills": {"melee_blade": 700}, "native_suspended": {"blacksmithing": 300}}
        view = {"skills": {"underwater_basketry": 500, "blacksmithing": 900, "one_handed_sword": 10},
                "origin": {"world_id": "mistweir-example", "partners": ["winged-realm"]}}
        skills, suspended, report = exchange._restore_home(home, view, world, True)
        self.assertEqual(skills, {"melee_blade": 700})
        self.assertEqual(suspended, {"blacksmithing": 300})
        self.assertIn("does not grow away", report["not_taken"]["blacksmithing"]["note"])
        self.assertIn("not a domain", report["not_taken"]["underwater_basketry"]["note"])
        unsigned = exchange._restore_home(home, view, world, False)[2]
        self.assertIn("not signed", unsigned["not_taken"]["underwater_basketry"]["note"])

    def test_the_packet_carries_the_declaration_and_checks_its_form(self):
        packet = export(MAGE, fantasy(partners={"mistweir-example", "b-world"}), self.keys.fantasy, MIST,
                        ledger=MemoryLedger())
        self.assertEqual(packet["origin"]["partners"], ["b-world", "mistweir-example"])
        self.assertNotIn("partners", export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=MemoryLedger())["origin"])
        self.assertEqual(ORIGIN_KEYS, {"world_id", "deployment_id", "key_id", "partners"})
        schema = json.loads((REPO / "nexus" / "nexus-avatar-v2.schema.json").read_text(encoding="utf-8"))
        self.assertEqual(set(schema["properties"]["origin"]["properties"]), ORIGIN_KEYS)
        self.assertEqual(schema["properties"]["origin"]["properties"]["partners"]["maxItems"], MAX_PARTNERS)
        for bad in ([], ["b-world", "a-world"], ["a-world", "a-world"], ["winged-realm"], ["Bad"],
                    ["w%d" % i for i in range(MAX_PARTNERS + 1)]):
            edited = copy.deepcopy(packet)
            edited["origin"]["partners"] = bad
            edited["integrity"] = integrity_of(edited)
            edited = sign_packet({k: v for k, v in edited.items() if k != "signature"}, self.keys.fantasy)
            with self.subTest(bad=bad[:3]), self.assertRaises(PacketError):
                check_packet_v2(edited)


class PartnerDeclarationTests(unittest.TestCase):
    """8b: the world pack's declaration, as Nexus reads it and as the strict audit checks it."""

    def manifest(self, partners) -> dict:
        data = yaml.safe_load((EXAMPLE / "world-pack.yaml").read_text(encoding="utf-8"))
        data["nexus_compatibility"]["partners"] = partners
        return data

    BAD = ("winged-realm", ["Bad Id"], ["a", "a"], ["mistweir-example"], [1], ["w%d" % i for i in range(65)])

    def test_nexus_reads_it(self):
        world = world_from_manifest(self.manifest(["winged-realm", "steel-tower"]))
        self.assertEqual(world.partners, frozenset({"winged-realm", "steel-tower"}))
        self.assertEqual(world_from_manifest(self.manifest([])).partners, frozenset())
        for bad in self.BAD:
            with self.subTest(bad=str(bad)[:40]), self.assertRaises(NexusError):
                world_from_manifest(self.manifest(bad))

    def test_the_strict_audit_checks_its_form(self):
        from theseed.nexus import audit_problem
        from theseed.pack.auditing import MAX_PARTNERS as AUDIT_MAX, run_audit
        self.assertEqual(AUDIT_MAX, MAX_PARTNERS)
        for partners, passes in ((["winged-realm"], True), *((bad, False) for bad in self.BAD)):
            with self.subTest(partners=str(partners)[:40]), tempfile.TemporaryDirectory() as tmp:
                pack = Path(tmp) / "pack"
                shutil.copytree(EXAMPLE, pack)
                (pack / "world-pack.yaml").write_text(yaml.safe_dump(self.manifest(partners), allow_unicode=True,
                                                                     sort_keys=False), encoding="utf-8")
                report, code = run_audit(pack, strict=True, profile_check=audit_problem)
                self.assertEqual(code == 0, passes, report[-600:])
                if not passes:
                    self.assertIn("nexus_compatibility.partners", report)


if __name__ == "__main__":
    unittest.main()
