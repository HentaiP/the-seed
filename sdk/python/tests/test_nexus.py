#!/usr/bin/env python3
"""Offline tests for theseed.nexus: one set of input rules, applied by the MCP tool and by `seed nexus --convert` alike.

    python sdk/python/tests/test_nexus.py
"""

from __future__ import annotations

import contextlib
import io
import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

sys.dont_write_bytecode = True

from theseed import nexus  # noqa: E402
from theseed.cli.commands import main as seed_main  # noqa: E402
from theseed.mcp import tools as mcp_tools  # noqa: E402
from theseed.nexus import AvatarError, check_avatar, check_packet, convert_avatar, convert_checked  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
AVATAR = {"avatar_id": "pioneer_001", "display_name": "Vanguard", "origin_world": "floating_tower_melee",
          "height_m": 1.74, "combat_level_normalized": 50,
          "skills": {"one_handed_sword": 940, "parry_deflection": 890, "elemental_magic": 300},
          "titles": ["Tower Architect"], "exclusive_items_count": 5}
BAD = [
    ("not an object", ["a"]),
    ("unknown keys", {**AVATAR, "secret_power": 1, "mana": 2}),
    ("bad id", {**AVATAR, "avatar_id": "A!"}),
    ("empty name", {**AVATAR, "display_name": "  "}),
    ("long name", {**AVATAR, "display_name": "x" * 49}),
    ("long origin", {**AVATAR, "origin_world": "x" * 201}),
    ("skill not a map", {**AVATAR, "skills": [1]}),
    ("bool skill", {**AVATAR, "skills": {"one_handed_sword": True}}),
    ("skill out of range", {**AVATAR, "skills": {"one_handed_sword": 1001}}),
    ("too many skills", {**AVATAR, "skills": {f"s{i}": 1 for i in range(257)}}),
    ("long skill name", {**AVATAR, "skills": {"s" * 65: 1}}),
    ("suspended out of range", {**AVATAR, "suspended_skills": {"elemental_magic": -1}}),
    ("height", {**AVATAR, "height_m": 3.0}),
    ("bool height", {**AVATAR, "height_m": True}),
    ("level", {**AVATAR, "combat_level_normalized": 0}),
    ("float level", {**AVATAR, "combat_level_normalized": 5.0}),
    ("titles", {**AVATAR, "titles": [""]}),
    ("too many titles", {**AVATAR, "titles": ["t"] * 65}),
    ("items", {**AVATAR, "exclusive_items_count": -1}),
]


def seed(*argv: str) -> tuple[int, str, str]:
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = seed_main(list(argv))
        except SystemExit as exc:
            code = exc.code
    return code, out.getvalue(), err.getvalue()


class RulesTests(unittest.TestCase):
    def test_a_valid_avatar_passes_and_keeps_only_its_own_keys(self):
        checked = check_avatar(AVATAR)
        self.assertEqual(checked, AVATAR)
        self.assertIsNot(checked, AVATAR)
        self.assertEqual(check_avatar({"avatar_id": "abc", "display_name": "d", "origin_world": "o"}),
                         {"avatar_id": "abc", "display_name": "d", "origin_world": "o", "skills": {}})

    def test_every_rule_refuses_with_an_avatar_error(self):
        for label, avatar in BAD:
            with self.subTest(label):
                with self.assertRaises(AvatarError) as caught:
                    check_avatar(avatar)
                self.assertIsInstance(caught.exception, ValueError)
                self.assertLess(len(str(caught.exception)), 400)          # a message quotes a bounded piece of the input

    def test_unknown_keys_are_listed_bounded(self):
        with self.assertRaises(AvatarError) as caught:
            check_avatar({**AVATAR, **{f"k{i:03d}" + "x" * 100: 1 for i in range(50)}})
        self.assertIn("and 42 more", str(caught.exception))

    def test_a_packet_outside_the_schema_is_refused(self):
        packet = convert_avatar(check_avatar(AVATAR), "ballistic_frontier")
        check_packet(packet)
        for field, value in (("schema", "x"), ("height_m", 9), ("integrity_hash", "sha256:00"), ("titles", None)):
            with self.subTest(field):
                with self.assertRaises(AvatarError) as caught:
                    check_packet({**packet, field: value})
                self.assertIn(field, str(caught.exception))

    def test_convert_checked_is_check_convert_check(self):
        self.assertEqual(convert_checked(AVATAR, "winged_fantasy_realm"), convert_avatar(AVATAR, "winged_fantasy_realm"))
        with self.assertRaises(AvatarError):
            convert_checked(AVATAR, "nowhere")
        with self.assertRaises(AvatarError):
            convert_checked(BAD[1][1], "winged_fantasy_realm")

    def test_the_self_tests_still_pass(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(nexus.run_self_tests(), 0)


class SharedWithTheMcpToolTests(unittest.TestCase):
    """The MCP tool applies these rules: the same refusals with the same words, and the same packet."""

    def setUp(self):
        self.tools = mcp_tools.SeedTools(EXAMPLE)
        self.addCleanup(self.tools.close)

    def call(self, **arguments) -> dict:
        return self.tools.run_tool(self.tools.tools["nexus_convert"], arguments)

    def test_the_tool_refuses_what_the_rules_refuse_in_the_same_words(self):
        for label, avatar in BAD:
            with self.subTest(label):
                with self.assertRaises(AvatarError) as caught:
                    check_avatar(avatar)
                result = self.call(avatar=avatar, target_profile="ballistic_frontier")
                self.assertTrue(result["isError"])
                self.assertEqual(result["structuredContent"]["error"], str(caught.exception))

    def test_the_tool_check_functions_are_the_rules(self):
        self.assertIs(mcp_tools.AVATAR_ID_RE, nexus.rules.AVATAR_ID_RE)
        with self.assertRaises(mcp_tools.ToolError) as caught:
            mcp_tools.check_avatar(BAD[2][1])
        self.assertEqual(str(caught.exception), "avatar.avatar_id must match [a-z0-9_-]{3,40}")
        with self.assertRaises(mcp_tools.ToolError):
            mcp_tools._skill_map({"x": 2000}, "avatar.skills")

    def test_the_command_line_prints_the_packet_the_tool_returns(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "avatar.json"
            path.write_text(json.dumps(AVATAR, ensure_ascii=False), encoding="utf-8")
            for target in sorted(nexus.WORLD_PROFILES):
                with self.subTest(target):
                    code, out, err = seed("nexus", "--convert", str(path), "--target", target)
                    self.assertEqual((code, err), (0, ""))
                    result = self.call(avatar=AVATAR, target_profile=target)
                    self.assertFalse(result["isError"])
                    self.assertEqual(out, result["content"][0]["text"] + "\n")
                    self.assertEqual(json.loads(out), result["structuredContent"]["packet"])

    def test_the_command_line_refuses_what_the_tool_refuses(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "avatar.json"
            for label, avatar in BAD:
                with self.subTest(label):
                    path.write_text(json.dumps(avatar), encoding="utf-8")
                    code, out, err = seed("nexus", "--convert", str(path), "--target", "ballistic_frontier")
                    self.assertEqual((code, out), (2, ""))
                    result = self.call(avatar=avatar, target_profile="ballistic_frontier")
                    self.assertEqual(err, "seed nexus: " + result["structuredContent"]["error"] + "\n")
            path.write_text(json.dumps(AVATAR), encoding="utf-8")
            code, out, err = seed("nexus", "--convert", str(path), "--target", "nowhere")
            self.assertEqual(code, 2)
            self.assertIn("unknown target_profile 'nowhere'; valid profiles: ballistic_frontier", err)

    def test_the_command_line_refuses_a_file_that_is_not_one_json_document(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp) / "avatar.json"
            for raw in (b'{"avatar_id": "abc", "avatar_id": "abd"}', b'{"height_m": NaN}', b"\xff", b"[" * 100000,
                        b"{} {}"):
                with self.subTest(raw=raw[:20]):
                    path.write_bytes(raw)
                    code, out, err = seed("nexus", "--convert", str(path), "--target", "ballistic_frontier")
                    self.assertEqual((code, out), (2, ""))
                    self.assertIn("not one valid JSON document", err)
            path.write_bytes(b" " * (1_048_576 + 1))
            self.assertIn("larger than", seed("nexus", "--convert", str(path), "--target", "ballistic_frontier")[2])
            self.assertIn("cannot be read", seed("nexus", "--convert", str(Path(tmp) / "nope"), "--target", "x")[2])

    def test_convert_and_target_go_together(self):
        for argv in (["--convert", "x.json"], ["--target", "ballistic_frontier"],
                     ["--convert", "x.json", "--target", "ballistic_frontier", "--test"]):
            with self.subTest(argv):
                self.assertEqual(seed("nexus", *argv)[0], 2)


if __name__ == "__main__":
    unittest.main()
