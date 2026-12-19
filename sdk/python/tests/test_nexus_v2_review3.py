#!/usr/bin/env python3
"""Seed Nexus v2, the third reviews: what they found.

    python sdk/python/tests/test_nexus_v2_review3.py

Function review 2 (MAJOR 1-5 and MINOR) and security review 3 (R1-R9):
- M1 a home snapshot belongs to one deployment: another deployment of the same world carries it, never seals over it.
- M2 a return that cannot be restored at the avatar's home is refused (`home_not_restorable`) unless imported as a
  visitor, so a late packet never replaces the avatar the home keeps.
- M3 the cap bounds only the value that comes back: adopted = max(sealed, min(carried x ratio, cap)).
- M4 every ratio is computed in the package's own decimal context, whatever the caller set.
- M5 a profiles directory that cannot be listed is a ProfileError: the MCP server still starts.
- MINOR format versions are the integer 1; a number too large for a float is a ProfileError.
- R1 the ledger archives what no longer decides anything: it grows with avatars, not trips.
- R2 a closed pipe is one line and exit 3, also when the interpreter exits.
- R3 a v1 packet without target_world is refused as invalid.
- R4 a visitor import says whether the avatar is still away; an export with the ledger checks away whatever home.
- R5 queries never make a ledger directory.
- R7 keygen whose entry was not printed says how to print it (`seed nexus trust-entry`).
- R6 a visitor exported with the ledger leaves once per visit; release undoes an undelivered departure.
- R8 the home record keeps the packet's expiry; status and release show it.

The tests that sign need `cryptography` (CI installs it); without it they are skipped.
"""

from __future__ import annotations

import copy
import decimal
import errno
import json
import os
import shutil
import subprocess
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

import yaml  # noqa: E402

from test_nexus_v2 import (EXAMPLE, FANTASY, MAGE, MIST, NEEDS_SIGNING, NOW, PROFILES, REPO, Keys, export,  # noqa: E402
                           seed)
from test_nexus_v2_review2 import FailingOutput, seed_with  # noqa: E402
from theseed.core.errors import BudgetSpent  # noqa: E402
from theseed.nexus import (ExportRefused, FileLedger, ImportRefused, MemoryLedger, NexusError,  # noqa: E402
                           ProfileError, World, convert_avatar, generate_key, import_avatar, is_away, load_domains,
                           parse_trust_list, release_avatar, returned_value, verify_packet)
from theseed.nexus import exchange, profiles  # noqa: E402
from theseed.nexus.convert import compute_integrity_hash  # noqa: E402
from theseed.nexus.profiles import ProfileCatalog, parse_domains, parse_profile  # noqa: E402

SRC = [str(p) for p in sorted(HERE.parent.glob("*/src"), reverse=True)]


def fantasy_doc() -> dict:
    return yaml.safe_load((PROFILES / "winged_fantasy_realm.yaml").read_text(encoding="utf-8"))


def fantasy(cap: int) -> World:
    """The fantasy world with another cap."""
    doc = fantasy_doc()
    doc["skills"]["cap"] = cap
    return World("winged-realm", parse_profile(doc, "winged_fantasy_realm", load_domains(PROFILES)))


# =============================================================================================== function review 2

@NEEDS_SIGNING
class TwoDeploymentsTests(unittest.TestCase):
    """M1: A(dep1) -> A(dep2) -> A(dep1). The second deployment carries dep1's snapshot unread; back at dep1 it is
    restored, and neither deployment holds the avatar away."""

    def setUp(self):
        self.keys = Keys()
        self.second = generate_key("wr-second", "k1")
        self.trust = parse_trust_list({"nexus_trust": 1, "keys": [
            self.keys.fantasy.trust_entry(["winged-realm"]), self.second.trust_entry(["winged-realm"]),
            self.keys.mist.trust_entry(["mistweir-example"])]})

    def test_the_same_world_twice_then_home(self):
        dep1, dep2 = MemoryLedger(), MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=dep1, target_deployment="wr-second")
        self.assertTrue(is_away(dep1, "sylph_07"))
        there = import_avatar(out, FANTASY, self.trust, dep2, deployment_id="wr-second", now=NOW)
        self.assertFalse(there.report["returned_home"])                     # a visitor at dep2
        self.assertEqual(there.character["home"], out["home"])
        trained = copy.deepcopy(there.character)
        trained["skills"]["melee_blade"] = 760
        back = export(trained, FANTASY, self.second, FANTASY, ledger=dep2, target_deployment="wr-main")
        self.assertEqual(back["home"], out["home"])                         # carried, never sealed over
        self.assertEqual([e for e in dep2.entries if e.get("event") == "home_sealed"], [])
        self.assertFalse(is_away(dep2, "sylph_07"))
        home = import_avatar(back, FANTASY, self.trust, dep1, deployment_id="wr-main", now=NOW)
        self.assertTrue(home.report["returned_home"])
        self.assertEqual(home.character["skills"]["melee_blade"], 722)      # 760 x 0.95: progress at dep2 too
        self.assertFalse(is_away(dep1, "sylph_07"))
        self.assertFalse(is_away(dep2, "sylph_07"))

    def test_the_deployment_id_tells_home_from_visit(self):
        dep1, dep2 = MemoryLedger(), MemoryLedger()
        out = export(MAGE, FANTASY, self.keys.fantasy, FANTASY, ledger=dep1)
        there = import_avatar(out, FANTASY, self.trust, dep2, deployment_id="wr-second", now=NOW)     # a visit
        self.assertFalse(there.report["returned_home"])
        back = export(there.character, FANTASY, self.second, FANTASY, ledger=dep2)
        self.assertTrue(import_avatar(back, FANTASY, self.trust, dep1,
                                      deployment_id="wr-main", now=NOW).report["returned_home"])
        self.assertFalse(is_away(dep1, "sylph_07"))


@NEEDS_SIGNING
class LateReturnTests(unittest.TestCase):
    """M2: after a release, the packet that comes back late cannot replace the avatar the home world kept playing."""

    def save_layer(self, save: dict):
        """A player layer that follows the contract: it overwrites the avatar it keeps only when returned_home."""
        def deliver(result):
            if result.report["returned_home"] or result.character["avatar_id"] not in save:
                save[result.character["avatar_id"]] = result.character
            else:
                save.setdefault("visitors", []).append(result.character)
        return deliver

    def test_950_is_not_overwritten_by_565(self):
        keys, home = Keys(), MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        self.assertEqual(visiting.character["skills"]["one_handed_sword"], 595)
        late = export(visiting.character, MIST, keys.mist, FANTASY)
        release_avatar(home, "sylph_07", deployment_id="wr-main", now=NOW)
        save = {"sylph_07": {**MAGE, "skills": {**MAGE["skills"], "melee_blade": 950}}}   # trained at home since
        kept = copy.deepcopy(save)
        with self.assertRaises(ImportRefused) as caught:
            import_avatar(late, FANTASY, keys.trust, home,
                          deployment_id="wr-main", now=NOW, deliver=self.save_layer(save))
        self.assertEqual(caught.exception.reason, "home_not_restorable")
        self.assertEqual(save, kept)                                         # nothing delivered
        self.assertFalse(any("packet_id" in e for e in home.entries))       # nothing recorded
        result = import_avatar(late, FANTASY, keys.trust, home, deployment_id="wr-main", now=NOW, as_visitor=True,
                               deliver=self.save_layer(save))
        self.assertEqual(result.character["skills"]["melee_blade"], 565)    # 595 x 0.95, as a visitor
        self.assertEqual((result.report["returned_home"], result.report["imported_as_visitor"]), (False, True))
        self.assertEqual(save["sylph_07"]["skills"]["melee_blade"], 950)    # the kept avatar stands

    def test_the_command_line_refuses_it_and_takes_it_with_as_visitor(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "keys"
        self.assertEqual(seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example")[0], 0)
        trust = tmp / "trust.yaml"
        code, entry, _ = seed("nexus", "trust-entry", "--key", str(keys / "k1.key"), "--world", "mistweir-example")
        self.assertEqual(code, 0)
        trust.write_text(entry, encoding="utf-8")
        os.chmod(trust, 0o600)
        character = tmp / "c.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        ledger = tmp / "ledger"
        argv = ["nexus", "export", str(character), "--pack", str(EXAMPLE), "--key", str(keys / "k1.key"),
                "--ledger", str(ledger), "--target-world", "mistweir-example"]
        code, packet, err = seed(*argv)
        self.assertEqual(code, 0, err)
        first = tmp / "p1.json"
        first.write_text(packet, encoding="utf-8")
        self.assertEqual(seed("nexus", "release", "sylph_07", "--ledger", str(ledger), "--deployment", "mw-main")[0], 0)
        importing = ["nexus", "import", str(first), "--pack", str(EXAMPLE), "--trust", str(trust), "--ledger",
                     str(ledger), "--deployment", "mw-main"]
        code, out, err = seed(*importing)
        self.assertEqual((code, out), (1, ""))
        self.assertIn("refused (home_not_restorable)", err)
        code, out, err = seed(*importing, "--as-visitor")
        self.assertEqual(code, 0, err)
        self.assertTrue(json.loads(out)["report"]["imported_as_visitor"])


class CapOrderTests(unittest.TestCase):
    """M3 (decision 8 as corrected): adopted = max(sealed, min(carried x ratio rounded half up, cap)): the cap bounds
    only what comes back, and a sealed value above it is kept."""

    def test_every_sealed_and_carried_value(self):
        world = fantasy(cap=900)
        for sealed in (0, 500, 855, 899, 900, 950, 1000, 5000):
            for carried in range(0, 1001, 25):
                home = {"native_skills": {"melee_blade": sealed}, "native_suspended": {}}
                view = {"skills": {"one_handed_sword": carried}, "origin": {"world_id": "mistweir-example"}}
                skills, _, report = exchange._restore_home(home, view, world, True)
                back = int(decimal.Decimal(carried * 95).scaleb(-2).quantize(decimal.Decimal(1),
                                                                            rounding=decimal.ROUND_HALF_UP))
                with self.subTest(sealed=sealed, carried=carried):
                    self.assertEqual(skills["melee_blade"], max(sealed, min(back, 900)))
                    self.assertEqual(report["skills"]["melee_blade"]["converted"], min(back, 900))


@NEEDS_SIGNING
class DecimalContextTests(unittest.TestCase):
    """M4: the caller's decimal context changes nothing."""

    def test_a_coarse_context_changes_no_value(self):
        keys = Keys()
        home = MemoryLedger()
        out = export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)
        visiting = import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
        trained = copy.deepcopy(visiting.character)
        trained["skills"]["one_handed_sword"] = 990
        back = export(trained, MIST, keys.mist, FANTASY)
        expected_visit = import_avatar(out, MIST, keys.trust, MemoryLedger(),
                                       deployment_id="mw-main", now=NOW).character
        with decimal.localcontext() as context:
            context.prec = 3
            context.rounding = decimal.ROUND_FLOOR
            context.traps[decimal.Inexact] = True
            context.traps[decimal.Rounded] = True
            self.assertEqual(returned_value(990, 0.95, 1000), 941)          # 940.5, half up; prec 3 said 940
            self.assertEqual(returned_value(1000, 1.0, 1000), 1000)         # prec 3 raised InvalidOperation
            self.assertEqual(returned_value(999, 0.85, 1000), 849)
            visit = import_avatar(out, MIST, keys.trust, MemoryLedger(), deployment_id="mw-main", now=NOW)
            result = import_avatar(back, FANTASY, keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertEqual(visit.character, expected_visit)
        self.assertEqual(result.character["skills"]["melee_blade"], 941)


class CatalogListingTests(unittest.TestCase):
    """M5: a profiles directory that cannot be listed (no permission, too many entries) is a ProfileError of the
    catalog; the MCP server still starts and serves what needs no profile."""

    def failing_listdir(self, where: Path, error: BaseException):
        real = profiles.PackRoot.listdir

        def listdir(root, rel=".", **options):
            if Path(root.path).resolve() == where.resolve():
                raise error
            return real(root, rel, **options)
        return mock.patch.object(profiles.PackRoot, "listdir", listdir)

    def test_the_catalog_and_the_server(self):
        from theseed.mcp import tools as mcp_tools
        for error in (PermissionError(errno.EACCES, "Permission denied"), BudgetSpent("too many entries")):
            with self.subTest(type(error).__name__), tempfile.TemporaryDirectory() as tmp:
                where = Path(tmp)
                for name in ("domains.yaml", "standard_melee_v1.yaml"):
                    shutil.copy(PROFILES / name, where / name)
                with self.failing_listdir(where, error), mock.patch.object(profiles, "default_dir", lambda: where):
                    catalog = ProfileCatalog.load()
                    with self.assertRaises(ProfileError) as caught:
                        catalog.get("standard_melee_v1")
                    self.assertIn("cannot be listed" if isinstance(error, OSError) else "entries",
                                  str(caught.exception))
                    with self.assertRaises(ProfileError):
                        profiles.list_profiles(where)
                    served = mcp_tools.SeedTools(EXAMPLE, REPO)
                self.addCleanup(served.close)
                listed = served.run_tool(served.tools["list_templates"], {})
                self.assertFalse(listed["isError"], listed)
                audit = served.run_tool(served.tools["audit_pack"], {"path": "."})
                self.assertTrue(audit["isError"])
                self.assertIn("nexus conversion profile", audit["structuredContent"]["report"])


class FormatNumberTests(unittest.TestCase):
    """MINOR: the format versions are the integer 1 (not 1.0, not true); a number too large for a float is a
    ProfileError, not an OverflowError."""

    def test_format_versions(self):
        domains_doc = yaml.safe_load((PROFILES / "domains.yaml").read_text(encoding="utf-8"))
        domains = parse_domains(domains_doc)
        for value in (1.0, True, "1", 2):
            with self.subTest(value=value):
                with self.assertRaises(ProfileError):
                    parse_domains({**domains_doc, "nexus_domains": value})
                with self.assertRaises(ProfileError):
                    parse_profile({**fantasy_doc(), "nexus_profile": value}, "winged_fantasy_realm", domains)

    def test_a_number_too_large_for_a_float(self):
        domains = load_domains(PROFILES)
        for where in (("appearance", "height_cm", "min"), ("appearance", "proportions", "max")):
            doc = fantasy_doc()
            doc[where[0]][where[1]][where[2]] = 10 ** 400
            with self.subTest(where=where), self.assertRaises(ProfileError):
                parse_profile(doc, "winged_fantasy_realm", domains)
        doc = fantasy_doc()
        doc["skills"]["default_ratio"] = 10 ** 400
        with self.assertRaises(ProfileError):
            parse_profile(doc, "winged_fantasy_realm", domains)


class DocumentTests(unittest.TestCase):
    """MINOR: the documents say what v2 carries."""

    def test_the_readmes_name_skills_and_titles(self):
        for name, words in (("README.md", ("熟練度", "稱號")), ("README.en.md", ("proficienc", "title")),
                            ("README.ja.md", ("熟練度", "称号"))):
            text = (REPO / name).read_text(encoding="utf-8")
            line = next(line for line in text.splitlines() if "Nexus" in line and ("|" in line or "-" in line))
            with self.subTest(name):
                for word in words:
                    self.assertIn(word, text)
                self.assertNotIn("reputation", line.lower())
                self.assertNotIn("聲望", line)
                self.assertNotIn("評判", line)

    def test_the_legacy_script_says_where_v1_targets_come_from(self):
        head = (REPO / "scripts" / "nexus_convert.py").read_text(encoding="utf-8").split('"""')[1]
        self.assertNotIn("YAML", head.replace("PyYAML", ""))
        self.assertIn("WORLD_PROFILES", head)

    def test_the_protocol_ties_returned_to_returned_home(self):
        text = (REPO / "nexus" / "NEXUS_PROTOCOL.md").read_text(encoding="utf-8")
        self.assertIn("returned_home: true", text)
        self.assertIn("home_not_restorable", text)


# =============================================================================================== security review 3

@NEEDS_SIGNING
class LedgerGrowthTests(unittest.TestCase):
    """R1: what no longer decides anything is archived; the ledger holds one record per avatar that left, plus the
    imports of the last month, whatever the number of trips. A snapshot is still restored once."""

    def setUp(self):
        self.keys = Keys()
        self.tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = FileLedger(self.tmp / "home")

    def trip(self, at):
        out = export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=at)
        visiting = import_avatar(out, MIST, self.keys.trust, MemoryLedger(), deployment_id="mw-main", now=at)
        back = export(visiting.character, MIST, self.keys.mist, FANTASY, now=at)
        self.assertTrue(import_avatar(back, FANTASY, self.keys.trust, self.home,
                                      deployment_id="wr-main", now=at).report["returned_home"])
        return visiting, back

    def test_many_trips_a_bounded_ledger(self):
        for number in range(12):
            self.trip(NOW + timedelta(days=40 * number))
            self.assertLessEqual(len(self.home.entries()), 2)
        self.assertEqual(len([e for e in self.home.archived() if "home_snapshot_id" in e]), 11)
        self.assertEqual(len([e for e in self.home.archived() if e.get("event") == "home_sealed"]), 11)  # superseded
        mode = os.stat(self.tmp / "home" / "nexus-archive.jsonl").st_mode & 0o777
        if os.name == "posix":
            self.assertEqual(mode, 0o600)

    def test_a_snapshot_is_still_used_once(self):
        visiting, back = self.trip(NOW)
        export(MAGE, FANTASY, self.keys.fantasy, MIST, ledger=self.home, now=NOW + timedelta(hours=1))   # S2
        with self.assertRaises(ImportRefused) as caught:                    # the restoring packet itself: a replay
            import_avatar(back, FANTASY, self.keys.trust, self.home,
                          deployment_id="wr-main", now=NOW + timedelta(hours=2))
        self.assertEqual(caught.exception.reason, "replay")
        other = export(visiting.character, MIST, self.keys.mist, FANTASY, now=NOW + timedelta(hours=2))
        with self.assertRaises(ImportRefused) as caught:                    # another packet with S1: not latest
            import_avatar(other, FANTASY, self.keys.trust, self.home,
                          deployment_id="wr-main", now=NOW + timedelta(hours=2))
        self.assertEqual(caught.exception.reason, "home_not_restorable")

    def test_the_size_message_says_which_lines_stay(self):
        from theseed.nexus import store
        self.trip(NOW)
        with mock.patch.object(store, "MAX_LEDGER_BYTES", 16), self.assertRaises(NexusError) as caught:
            self.home.entries()
        self.assertIn("never move a line that carries either", str(caught.exception))


@NEEDS_SIGNING
class ClosedPipeTests(unittest.TestCase):
    """R2: a real closed pipe: one line on standard error and exit 3 (not 120 from the interpreter's exit flush)."""

    def test_verify_into_a_closed_pipe(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        packet = tmp / "p.json"
        packet.write_text(json.dumps(export(MAGE, FANTASY, None, MIST, unsigned=True,
                                            now=exchange._now(None))), encoding="utf-8")
        code = ("import sys; sys.path[:0] = %r\n"
                "from theseed.cli.commands import main\n"
                "sys.exit(main(sys.argv[1:]))\n") % SRC
        read_end, write_end = os.pipe()
        os.close(read_end)                                                  # nobody will ever read: EPIPE
        try:
            done = subprocess.run([sys.executable, "-I", "-c", code, "nexus", "verify", str(packet),
                                   "--allow-unsigned"], stdout=write_end, stderr=subprocess.PIPE, text=True,
                                  timeout=120)
        finally:
            os.close(write_end)
        self.assertEqual(done.returncode, 3, done.stderr)
        self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)
        self.assertIn("system error", done.stderr)
        self.assertNotIn("Exception ignored", done.stderr)


class V1TargetTests(unittest.TestCase):
    """R3: a v1 packet without target_world is invalid, never a KeyError."""

    def test_refused_as_invalid(self):
        v1 = convert_avatar({"avatar_id": "pioneer_001", "display_name": "Vanguard",
                             "origin_world": "winged_fantasy_realm", "height_m": 1.74,
                             "skills": {"one_handed_sword": 940}}, "floating_tower_melee")
        del v1["target_world"]
        v1["integrity_hash"] = compute_integrity_hash(v1)
        tower = World("floating_tower_melee", FANTASY.profile)
        for call in (lambda: verify_packet(v1, None, allow_unsigned=True, now=NOW),
                     lambda: import_avatar(v1, tower, None, MemoryLedger(),
                                           deployment_id="st-main", allow_unsigned=True, now=NOW)):
            with self.assertRaises(ImportRefused) as caught:
                call()
            self.assertEqual(caught.exception.reason, "invalid")


@NEEDS_SIGNING
class AwayEverywhereTests(unittest.TestCase):
    """R4: an export given the home ledger checks away whatever home block the character carries; a visitor import
    of an away avatar says it is still away."""

    def test_a_home_naming_another_world_is_still_checked(self):
        keys, home = Keys(), MemoryLedger()
        export(MAGE, FANTASY, keys.fantasy, MIST, ledger=home)               # sylph_07 away from the fantasy world
        claimed = export(MAGE, MIST, keys.mist, FANTASY, ledger=MemoryLedger())   # a trusted world: "its home is mine"
        copy_here = import_avatar(claimed, FANTASY, keys.trust, home, deployment_id="wr-main", now=NOW)
        self.assertEqual(copy_here.character["home"]["world_id"], "mistweir-example")
        self.assertTrue(copy_here.report["still_away"])
        with self.assertRaises(ExportRefused) as caught:
            export(copy_here.character, FANTASY, keys.fantasy, MIST, ledger=home)
        self.assertEqual(caught.exception.reason, "away")


class QueryTests(unittest.TestCase):
    """R5: status, is_away and release never make a ledger directory; one that is not there is an error."""

    def test_no_directory_is_made(self):
        with tempfile.TemporaryDirectory() as tmp:
            missing = Path(tmp) / "typo" / "ledger"
            for call in (lambda: is_away(FileLedger(missing), "sylph_07"),
                         lambda: release_avatar(FileLedger(missing), "sylph_07", deployment_id="wr-main", now=NOW)):
                with self.assertRaises(NexusError) as caught:
                    call()
                self.assertIn("no ledger directory", str(caught.exception))
            self.assertFalse((Path(tmp) / "typo").exists())
            code, out, err = seed("nexus", "release", "sylph_07", "--ledger", str(missing), "--deployment",
                                  "mw-main")
            self.assertEqual((code, out), (2, ""))
            self.assertFalse((Path(tmp) / "typo").exists())


@NEEDS_SIGNING
class DepartureTests(unittest.TestCase):
    """R6: an undelivered visitor export is undone with release; the departure is archived once superseded."""

    def test_release_undoes_a_departure(self):
        keys = Keys()
        visiting = import_avatar(export(MAGE, FANTASY, keys.fantasy, MIST), MIST, keys.trust, MemoryLedger(),
                                 deployment_id="mw-main",
                                 now=NOW)
        here = MemoryLedger()
        export(visiting.character, MIST, keys.mist, FANTASY, ledger=here)
        record = release_avatar(here, "sylph_07", deployment_id="mw-main", now=NOW)
        self.assertEqual(record["event"], "visitor_released")
        self.assertTrue(record["packet_still_valid"])
        export(visiting.character, MIST, keys.mist, FANTASY, ledger=here)
        with here.transaction():
            here.prune(NOW)
        self.assertEqual([e["event"] for e in here.entries], ["visitor_departed"])
        self.assertEqual(sorted(e["event"] for e in here.archived), ["visitor_departed", "visitor_released"])


@NEEDS_SIGNING
class KeygenRecoveryTests(unittest.TestCase):
    """R7: the key is written but its entry not printed: the message says how to print it, and that works."""

    def test_trust_entry_prints_it_again(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "keys"
        code, err = seed_with(FailingOutput(BrokenPipeError(errno.EPIPE, "Broken pipe")), "nexus", "keygen",
                              "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
                              "--world", "mistweir-example", "--world", "123")
        self.assertEqual(code, 3, err)
        self.assertEqual(len(err.strip().splitlines()), 1)
        self.assertIn("seed nexus trust-entry --key", err)
        self.assertIn("--world mistweir-example --world 123", err)
        self.assertTrue((keys / "k1.key").exists())
        code, out, err = seed("nexus", "trust-entry", "--key", str(keys / "k1.key"), "--world", "mistweir-example",
                              "--world", "123")
        self.assertEqual(code, 0, err)
        trust = parse_trust_list(yaml.safe_load(out))
        from theseed.nexus import read_key
        self.assertEqual(json.dumps(read_key(keys / "k1.key").trust_entry(["mistweir-example", "123"]),
                                    sort_keys=True),
                         json.dumps(yaml.safe_load(out)["keys"][0], sort_keys=True))
        self.assertIsNotNone(trust)
        self.assertNotIn("private", out)


@NEEDS_SIGNING
class ExpiryRecordTests(unittest.TestCase):
    """R8: release warns while the packet the avatar left with is still valid."""

    def test_release_says_the_packet_is_still_valid(self):
        tmp = Path(tempfile.mkdtemp())
        self.addCleanup(shutil.rmtree, tmp, True)
        keys = tmp / "keys"
        seed("nexus", "keygen", "--keys", str(keys), "--deployment", "mw-main", "--key-id", "k1",
             "--world", "mistweir-example")
        character = tmp / "c.json"
        character.write_text(json.dumps(MAGE), encoding="utf-8")
        ledger = tmp / "ledger"
        code, packet, err = seed("nexus", "export", str(character), "--pack", str(EXAMPLE), "--key",
                                 str(keys / "k1.key"), "--ledger", str(ledger), "--target-world", "winged-realm",
                                 "--expires-in", "2")
        self.assertEqual(code, 0, err)
        code, out, err = seed("nexus", "release", "sylph_07", "--ledger", str(ledger), "--deployment", "mw-main")
        self.assertEqual(code, 0, err)
        shown = json.loads(out)
        self.assertEqual((shown["packet_expires_at"], shown["packet_still_valid"]),
                         (json.loads(packet)["expires_at"], True))
        self.assertIn("is valid until", err)
        self.assertIn("there as well as here", err)


if __name__ == "__main__":
    unittest.main()
