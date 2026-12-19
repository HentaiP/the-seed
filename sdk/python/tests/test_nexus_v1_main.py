#!/usr/bin/env python3
"""The legacy v1 converter prints what main printed, byte for byte, for every target and any avatar.

    python sdk/python/tests/test_nexus_v1_main.py

Main's converter is kept, as it was, in tests/compat/main/nexus_convert.py.txt (its git blob id is checked, so the copy
cannot drift): every test runs it beside this tree's on the same input and compares the JSON it would print. The inputs
cover every canonical domain of seed/profiles/domains.yaml, every skill name of the v1 table (source and target), custom
names, the range edges, values out of range, suspended skills, chained conversions, and a fixed set of random avatars.
A damaged or missing profiles directory changes none of it (v1 reads no profile), nor the MCP server that offers it.
"""

from __future__ import annotations

import contextlib
import copy
import hashlib
import io
import json
import random
import sys
import tempfile
import types
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

sys.dont_write_bytecode = True

import yaml  # noqa: E402

from theseed.cli.commands import main as seed_main  # noqa: E402
from theseed.nexus import convert as v1  # noqa: E402
from theseed.nexus import load_profile, profiles, rules  # noqa: E402

MAIN_COPY = REPO / "tests" / "compat" / "main" / "nexus_convert.py.txt"
MAIN_BLOB = "5944968960be5ba1dc4a0d3ed8c255ad2c65d8f9"   # sdk/python/theseed-nexus/src/theseed/nexus/convert.py at main
DOMAINS = REPO / "seed" / "profiles" / "domains.yaml"
EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
VALUES = (0, 1, 2, 3, 7, 10, 11, 49, 50, 99, 100, 101, 333, 399, 400, 401, 499, 500, 501, 555, 666, 777, 799, 800,
          849, 850, 875, 899, 900, 901, 949, 950, 999, 1000)


def _main_module() -> types.ModuleType:
    data = MAIN_COPY.read_bytes().replace(b"\r\n", b"\n")
    module = types.ModuleType("nexus_convert_main")
    module.__dict__["__file__"] = str(MAIN_COPY)
    exec(compile(data.decode("utf-8"), str(MAIN_COPY), "exec"), module.__dict__)  # noqa: S102 - main's own source
    return module


MAIN = _main_module()


def _names() -> list[str]:
    """Every name a v1 avatar is likely to carry: the canonical domains, every name in the v1 table, custom names."""
    domains = list(yaml.safe_load(DOMAINS.read_text(encoding="utf-8"))["domains"])
    table = set()
    for entry in MAIN.WORLD_PROFILES.values():
        for source, (target, _) in entry["skill_map"].items():
            table.add(source)
            if target is not None:
                table.add(target)
    custom = ["glide", "dark_magic", "magic", "magical_cooking", "Healing Magic", "rune_forging", "x", "料理",
              "emoji_✨", "a" * 64]
    return sorted(set(domains) | table | set(custom))


def _printed(packet: dict) -> bytes:
    """The packet as the commands print it (`--demo`, `--convert`, the MCP text), as bytes."""
    return json.dumps(packet, ensure_ascii=False, indent=2).encode("utf-8")


class MainCopyTests(unittest.TestCase):
    def test_the_copy_of_main_is_main(self):
        data = MAIN_COPY.read_bytes().replace(b"\r\n", b"\n")
        blob = hashlib.sha1(b"blob %d\x00" % len(data) + data).hexdigest()
        self.assertEqual(blob, MAIN_BLOB, "tests/compat/main/nexus_convert.py.txt is not main's convert.py")

    def test_the_table_is_mains(self):
        self.assertEqual(v1.WORLD_PROFILES, MAIN.WORLD_PROFILES)
        self.assertEqual(list(v1.WORLD_PROFILES), list(MAIN.WORLD_PROFILES))       # the same order too


class SameBytesTests(unittest.TestCase):
    """Both converters on the same input: the same printed packet, or the same exception."""

    def same(self, avatar: dict, target: str) -> None:
        results = []
        for module in (MAIN, v1):
            try:
                results.append(_printed(module.convert_avatar(copy.deepcopy(avatar), target)))
            except Exception as exc:       # noqa: BLE001 - the same failure is the same behaviour
                results.append((type(exc), str(exc)))
        self.assertEqual(results[1], results[0], f"{target}: {avatar}")

    def test_every_name_at_every_value_into_every_target(self):
        names = _names()
        for target in MAIN.WORLD_PROFILES:
            for name in names:
                for value in VALUES:
                    with self.subTest(target=target, name=name, value=value):
                        self.same({"avatar_id": "probe_01", "display_name": "Probe", "origin_world": "elsewhere",
                                   "skills": {name: value}}, target)

    def test_every_name_suspended_and_carried_into_every_target(self):
        for target in MAIN.WORLD_PROFILES:
            for name in _names():
                with self.subTest(target=target, name=name):
                    self.same({"avatar_id": "probe_02", "display_name": "Probe", "origin_world": "elsewhere",
                               "skills": {"one_handed_sword": 640}, "suspended_skills": {name: 500}}, target)

    def test_the_magic_skills_the_review_found(self):
        avatar = {"avatar_id": "probe_03", "display_name": "Probe", "origin_world": "winged_fantasy_realm",
                  "skills": {"healing_magic": 500, "enchantment": 500, "elemental_magic": 500}}
        for target in ("ballistic_frontier", "floating_tower_melee", "winged_fantasy_realm"):
            with self.subTest(target):
                self.same(avatar, target)
                packet = v1.convert_avatar(avatar, target)
                self.assertEqual((packet["skills"]["healing_magic"], packet["skills"]["enchantment"]), (400, 400))

    def test_out_of_range_values_odd_fields_and_the_defaults(self):
        cases = [
            {"avatar_id": "probe_04", "display_name": "Probe", "origin_world": "w", "skills": {"cooking": -5,
                                                                                               "mining": 1500}},
            {"avatar_id": "probe_05", "display_name": "Probe", "origin_world": "w", "skills": {"cooking": 500.7}},
            {"avatar_id": "probe_06", "display_name": "Ünïcødé 名前", "origin_world": "w", "height_m": 2.2,
             "combat_level_normalized": 199, "titles": ["A", "B", "称号"], "exclusive_items_count": 12,
             "skills": {}},
            {"avatar_id": "probe_07", "display_name": "Probe", "origin_world": "w"},
            {"avatar_id": "probe_08", "display_name": "Probe", "origin_world": "w",
             "skills": {"elemental_magic": 300}, "suspended_skills": {"elemental_magic": 900, "dark_magic": 10}},
        ]
        for target in MAIN.WORLD_PROFILES:
            for avatar in cases:
                with self.subTest(target=target, avatar=avatar["avatar_id"]):
                    self.same(avatar, target)
        self.same(cases[0], "no_such_world")                                 # the same ValueError

    def test_chained_conversions(self):
        rng = random.Random(20261219)
        names = _names()
        targets = list(MAIN.WORLD_PROFILES)
        for number in range(150):
            avatar = {"avatar_id": f"chain_{number:03d}", "display_name": "Chain", "origin_world": "w",
                      "skills": {name: rng.randint(0, 1000) for name in rng.sample(names, rng.randint(1, 12))}}
            ours, theirs = copy.deepcopy(avatar), copy.deepcopy(avatar)
            for step in range(4):
                target = rng.choice(targets)
                ours, theirs = v1.convert_avatar(ours, target), MAIN.convert_avatar(theirs, target)
                with self.subTest(number=number, step=step, target=target):
                    self.assertEqual(_printed(ours), _printed(theirs))

    def test_random_avatars(self):
        rng = random.Random(1219)
        names = _names()
        for number in range(2000):
            avatar = {"avatar_id": f"rand_{number:04d}", "display_name": "Random", "origin_world": rng.choice(
                          ["floating_tower_melee", "winged_fantasy_realm", "ballistic_frontier", "other"]),
                      "skills": {name: rng.randint(0, 1000) for name in rng.sample(names, rng.randint(0, 20))},
                      "suspended_skills": {name: rng.randint(0, 1000) for name in rng.sample(names, rng.randint(0, 4))},
                      "titles": [f"t{i}" for i in range(rng.randint(0, 3))],
                      "exclusive_items_count": rng.randint(0, 9)}
            if rng.random() < 0.5:
                avatar["height_m"] = round(rng.uniform(0.8, 2.6), 2)
            with self.subTest(number=number):
                self.same(avatar, rng.choice(list(MAIN.WORLD_PROFILES)))

    def test_the_commands_print_what_main_printed(self):
        for argv in (["--test"], ["--demo"]):
            printed = []
            for module in (MAIN, v1):
                out = io.StringIO()
                with contextlib.redirect_stdout(out):
                    self.assertEqual(module.main(argv), 0)
                printed.append(out.getvalue())
            self.assertEqual(printed[1], printed[0], argv)

    def test_checked_conversion_is_the_same_packet(self):
        """`seed nexus --convert` and the MCP `nexus_convert` tool run `convert_checked`: main's packet too."""
        avatar = {"avatar_id": "probe_09", "display_name": "Probe", "origin_world": "winged_fantasy_realm",
                  "skills": {"healing_magic": 500, "enchantment": 500, "one_handed_sword": 777}}
        for target in MAIN.WORLD_PROFILES:
            with self.subTest(target):
                self.assertEqual(_printed(rules.convert_checked(avatar, target)),
                                 _printed(MAIN.convert_avatar(avatar, target)))


class ProfileAgreementTests(unittest.TestCase):
    """The v2 profiles of the three v1 worlds (`legacy_v1: true`) agree with the frozen table on what both say."""

    def test_the_legacy_profiles_are_the_v1_targets_and_map_the_same_skills(self):
        legacy = sorted(p for p in profiles.list_profiles() if load_profile(p).legacy_v1)
        self.assertEqual(legacy, sorted(v1.WORLD_PROFILES))
        for profile_id, entry in v1.WORLD_PROFILES.items():
            profile = load_profile(profile_id)
            with self.subTest(profile_id):
                self.assertEqual(profile.display_name, entry["display_name"])
                self.assertEqual("magic" not in profile.suspend_categories, entry["magic_enabled"])
                for domain, (local, ratio) in entry["skill_map"].items():
                    if local is None:
                        self.assertTrue(profile.suspends(domain), domain)
                    else:
                        self.assertEqual(profile.skill_map[domain], (local, ratio), domain)


class NoProfileNeededTests(unittest.TestCase):
    """Review 2, MAJOR 1: a damaged or missing profiles directory stops neither v1, nor the MCP server and its unrelated
    tools; the audit names the problem."""

    def broken(self, tmp: str):
        (Path(tmp) / "domains.yaml").write_text("nexus_domains: [unclosed\n", encoding="utf-8")
        return mock.patch.object(profiles, "default_dir", lambda: Path(tmp))

    def test_the_legacy_command_and_converter_read_no_profile(self):
        for setup in ("broken", "missing"):
            with self.subTest(setup), tempfile.TemporaryDirectory() as tmp:
                where = Path(tmp) / "gone" if setup == "missing" else Path(tmp)
                if setup == "broken":
                    (where / "domains.yaml").write_text("nexus_domains: [unclosed\n", encoding="utf-8")
                with mock.patch.object(profiles, "default_dir", lambda: where):
                    out, err = io.StringIO(), io.StringIO()
                    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
                        code = seed_main(["nexus", "--test"])
                    self.assertEqual(code, 0, err.getvalue())
                    self.assertIn("PASSED", out.getvalue())
                    self.assertEqual(rules.check_target("ballistic_frontier"), "ballistic_frontier")

    def test_the_mcp_server_starts_and_serves_its_other_tools(self):
        from theseed.mcp import tools as mcp_tools
        for setup in ("broken", "missing"):
            with self.subTest(setup), tempfile.TemporaryDirectory() as tmp:
                where = Path(tmp) / "gone" if setup == "missing" else Path(tmp)
                if setup == "broken":
                    (where / "domains.yaml").write_text("nexus_domains: [unclosed\n", encoding="utf-8")
                with mock.patch.object(profiles, "default_dir", lambda: where):
                    served = mcp_tools.SeedTools(EXAMPLE, REPO)
                self.addCleanup(served.close)
                self.assertEqual(served.nexus_profiles(), sorted(v1.WORLD_PROFILES))
                listed = served.run_tool(served.tools["list_templates"], {})
                self.assertFalse(listed["isError"], listed)
                converted = served.run_tool(served.tools["nexus_convert"], {
                    "avatar": {"avatar_id": "probe_10", "display_name": "P", "origin_world": "w",
                               "skills": {"healing_magic": 500}}, "target_profile": "ballistic_frontier"})
                self.assertFalse(converted["isError"], converted)
                self.assertEqual(converted["structuredContent"]["packet"]["skills"], {"healing_magic": 400})
                audit = served.run_tool(served.tools["audit_pack"], {"path": "."})
                self.assertTrue(audit["isError"])                            # the profile cannot be checked: said so
                self.assertIn("nexus conversion profile", audit["structuredContent"]["report"])


if __name__ == "__main__":
    unittest.main()
