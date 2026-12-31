#!/usr/bin/env python3
"""Offline tests for the theseed.pack API: load_zone, validate_zone and audit, named relative to a pack root.

The formats themselves are covered by kernel/runtime/test_seed_runtime.py; this file covers the package's own calls.

    python sdk/python/tests/test_pack.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

import links  # noqa: E402,F401
from theseed.core import PackError, ValidationLimits, ValidationResult, Zone  # noqa: E402
from theseed.fs import PackRoot  # noqa: E402
from theseed.pack import audit, load_zone, load_zone_at, validate_zone  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = "zones/zone-001"


class PackTreeCase(unittest.TestCase):
    def test_a_public_map_can_explain_what_it_omits(self):
        from theseed.pack.places import extract_places
        for title in ("公開地圖（不含隱藏地點）", "地圖（沒有隱藏地點）", "公开地图 Map（不含隐藏地点）", "地圖（未列出隱藏地點）", "公開地圖"):
            self.assertEqual(list(extract_places(f"## {title}\n- **舊燈塔**：海邊。")), ["舊燈塔"], title)
        for title in ("地圖（隱藏）", "Map [隐藏]", "隱藏地圖", "地圖：隱藏", "地圖【隱藏區域】", "地圖 隱藏", "Map｜隱藏",
                      "隱藏區域地圖", "隱藏的地圖", "地圖（隱藏內容）", "地圖（GM、隱藏）", "地圖／隱藏"):
            self.assertFalse(extract_places(f"## {title}\n- **鹽窖**：暗號。"), title)

    def test_a_literal_comment_cannot_cut_the_map_title(self):
        from theseed.pack.places import extract_places
        for mark in (r"\<!-- -->", "&lt;!-- --&gt;", "<!-- note -->"):
            with self.subTest(mark):
                body = f"## 地圖（{mark}隱藏）\n- **密室**：秘密。\n## 公開地圖（不含隱藏地點）\n- **碼頭**：船。"
                self.assertEqual(list(extract_places(body)), ["碼頭"])

        body = "## 地圖（\\<!-- -->隱藏）<!-- 說明\n舊稿 -->\n\n- **密室**：秘密。"
        self.assertFalse(extract_places(body))
        body = "## 地圖 <!-- 隱藏\n舊稿 -->\n\n- **碼頭**：船。"
        self.assertEqual(list(extract_places(body)), ["碼頭"])

    def test_heading_hides_its_children(self):
        from theseed.pack.places import extract_places, hidden_places
        for comment in ("", "<!-- GM -->\n  "):
            body = f"## 地圖\n- {comment}### **密道（隱藏）**\n  - **石室**：暗號山海。\n- ### **碼頭**：坐船。"
            with self.subTest(comment):
                self.assertEqual(list(extract_places(body)), ["碼頭"])
                self.assertEqual(hidden_places(body), ["密道", "石室"])

    def test_the_second_heading_can_hide_an_item(self):
        from theseed.pack.places import extract_places, hidden_places
        body = "## 地圖\n- <!-- note -->\n  ### **密室**\n  ### （隱藏）\n  - **石室**：秘密。\n- ### **海港**\n  ### 交通"
        self.assertEqual(list(extract_places(body)), ["海港"])
        self.assertEqual(hidden_places(body), ["密室", "石室"])

    def test_a_second_heading_hides_the_branch_with_or_without_bold(self):
        from theseed.pack.places import extract_places, hidden_places
        for title in ("北區", "**北區**"):
            with self.subTest(title):
                body = (f"## 地圖\n- ### {title}\n  ### （隱藏）\n  - **密室**：暗號山海。\n"
                        "- ### 南區\n  ### 交通\n  - **碼頭**：坐船。")
                self.assertEqual(list(extract_places(body)), ["碼頭"])
                self.assertEqual(hidden_places(body), ["北區", "密室"])

    def test_comment_before_hidden_name(self):
        from theseed.pack.places import extract_places, hidden_places
        body = "## 地圖\n- <!-- GM -->\n  **密道（隱藏）**\n  - **石室**：暗號山海。\n- **碼頭**：公開"
        self.assertEqual(list(extract_places(body)), ["碼頭"])
        self.assertEqual(hidden_places(body), ["密道", "石室"])

    def test_hidden_map_keeps_its_names_for_audit(self):
        from theseed.pack.places import extract_places, hidden_places
        body = "## 地圖（隱藏）\n- **鹽窖（隱藏）**\n  - **石室**：暗號山海。\n- **南港**：船。\n## 地圖\n- **碼頭**：公開"
        self.assertEqual(list(extract_places(body)), ["碼頭"])
        self.assertIn("鹽窖", hidden_places(body))
        self.assertIn("石室", hidden_places(body))

    def test_a_comment_before_a_hidden_marker_hides_the_whole_item(self):
        from theseed.pack.places import extract_places, hidden_places
        body = "## 地圖\n\n- **舊場**\n\n  <!-- 待編輯 -->\n\n  隱藏：第二章才開放\n  - **密室**：暗號山海。\n- **碼頭**：公開"
        self.assertEqual(list(extract_places(body)), ["碼頭"])
        self.assertEqual(hidden_places(body), ["舊場", "密室"])

    def test_the_opening_and_map_must_be_public(self):
        from theseed.pack.places import extract_places, notes_on_places, opening
        for tag in ("textarea", "details"):
            with self.subTest(tag):
                self.assertFalse(opening(f"> <{tag}> https://example.org/\n\n> 白狼\n\n</{tag}>")[0])
        for word in ("隱藏", "隐\u200b藏"):
            body = f"## 地圖（{word}）\n- **白狼**：河\n\n## Map\n- **碼頭**：海\n"
            with self.subTest(word):
                self.assertEqual(list(extract_places(body)), ["碼頭"])
                self.assertTrue(notes_on_places(body))

    def test_place_name_line_breaks(self):
        from theseed.pack.places import _name
        for left, right in (("海", "港"), ("a", "港"), ("a", "b")):
            space = "\t" * 10000
            self.assertEqual(_name(left + space + "\n" + space + right),
                             left + (space + " " + space if right == "b" else "") + right)

    def test_an_underlined_heading_can_span_lines(self):
        from theseed.pack.loader import split_anchor_section
        errors = []
        split_anchor_section("測試錨點\n\n說明文字\n---", "card", errors)
        self.assertFalse(errors)
        split_anchor_section("測試錨點\n說明文字\n---\n|秘密|", "card", errors)
        self.assertTrue(errors)

    def test_underlined_anchor_headings_are_near_misses(self):
        from theseed.pack.loader import split_anchor_section
        for rule in ("---", "===", "  -  "):
            errors = []
            split_anchor_section(f"故事\n\n測試錨點\n{rule}\n|秘密|", "test", errors)
            self.assertTrue(errors)

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-pack-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.pack = self.base / "pack"
        shutil.copytree(EXAMPLE, self.pack, ignore=shutil.ignore_patterns("__pycache__"))

    def env(self, extra: str) -> None:
        path = self.pack / ZONE / "environment.yaml"
        path.write_text(path.read_text(encoding="utf-8") + extra, encoding="utf-8")


class LoadZoneTests(PackTreeCase):
    def test_windows_root_spelling_is_rebased_like_a_windows_path(self):
        from pathlib import PureWindowsPath
        from unittest.mock import Mock, patch
        from theseed.pack import loader

        root = Mock(spec=PackRoot)
        root.given = root.path = PureWindowsPath(r"C:\Games\Pack")
        with patch.object(loader, "Path", PureWindowsPath), patch.object(loader, "_load_zone") as load:
            load_zone_at(r"C:\games\pack\zones\zone-001", root)
        load.assert_called_once_with(root.path / ZONE, root, None, None)
        self.assertEqual(load.call_args.args[0].parts, (root.path / ZONE).parts)

    def test_a_zone_is_named_relative_to_an_open_root(self):
        with PackRoot.open(self.pack) as root:
            zone = load_zone(root, ZONE)
        self.assertIsInstance(zone, Zone)
        self.assertEqual(zone.errors, [])
        self.assertEqual(sorted(n.id for n in zone.npcs), ["npc-mw-ferry-girl", "npc-mw-lamp-warden"])
        self.assertEqual(zone.path, self.pack / "zones" / "zone-001")

    def test_a_path_is_opened_for_the_one_call_and_gives_the_same_zone_as_the_path_based_call(self):
        zone = load_zone(str(self.pack), ZONE)
        legacy = load_zone_at(self.pack / ZONE, self.pack, ValidationLimits())
        self.assertEqual((zone.name, zone.world, zone.env, [n.id for n in zone.npcs], [q.flags for q in zone.quests]),
                         (legacy.name, legacy.world, legacy.env, [n.id for n in legacy.npcs], [q.flags for q in legacy.quests]))

    def test_a_zone_that_does_not_validate_raises_with_every_error(self):
        self.env("unknown_one: 1\nunknown_two: 2\n")
        with self.assertRaises(PackError) as caught:
            load_zone(self.pack, ZONE)
        self.assertEqual(caught.exception.total, 2)
        self.assertEqual(len(caught.exception.errors), 2)
        self.assertIn("unknown key 'unknown_one'", caught.exception.errors[0])
        self.assertIn("and 1 more", str(caught.exception))


class ValidateZoneTests(PackTreeCase):
    def test_invalid_zone_lists_are_diagnostics(self):
        readme = self.pack / ZONE / "README.md"
        plain = readme.read_text(encoding="utf-8")
        for line in ("near: true", "opening_quests: 1", "opening_quests: [[x]]"):
            with self.subTest(line):
                readme.write_text(plain.replace("---\n", "---\n" + line + "\n", 1), encoding="utf-8")
                result = validate_zone(self.pack, ZONE)
                self.assertFalse(result.ok)
                self.assertIn("README.md: " + line.split(":")[0], "\n".join(result.errors))

    def test_it_never_raises_and_says_why(self):
        self.env("unknown_one: 1\n")
        result = validate_zone(self.pack, ZONE)
        self.assertIsInstance(result, ValidationResult)
        self.assertFalse(result.ok)
        self.assertEqual((result.error_total, result.stopped), (1, False))
        self.assertTrue(validate_zone(EXAMPLE, ZONE).ok)

    def test_a_zone_path_that_cannot_be_used_is_one_error(self):
        os.symlink(self.pack / "zones", self.pack / "linked")
        for rel, needle in (("zones/missing", "zone directory not found"), ("../pack/zones/zone-001", "plain path"),
                            ("/etc", "plain path"), ("linked/zone-001", "symlinked directory")):
            with self.subTest(rel):
                result = validate_zone(self.pack, rel)
                self.assertFalse(result.ok)
                self.assertEqual(len(result.errors), 1)
                self.assertIn(needle, result.errors[0])
        result = validate_zone(self.base / "nowhere", ZONE)
        self.assertIn("cannot be opened", result.errors[0])

    def test_the_default_budgets_are_the_command_lines_and_none_means_none(self):
        path = self.pack / ZONE / "environment.yaml"
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text.count("diameter_km: 3.0\n"), 1)
        path.write_text(text.replace("diameter_km: 3.0\n", "diameter_km: " + "1" * 65 + "\n"), encoding="utf-8")
        self.assertIn("a number is longer than 64 characters", validate_zone(self.pack, ZONE).errors[0])
        self.assertTrue(validate_zone(self.pack, ZONE, limits=None).ok)


#: Two NPC cards whose aliases name the same six identities, in the order the second card declares them.
SHARED = ("乙", "丙", "丁", "戊", "己", "庚")
CARD = """# NPC

```yaml
npc_id: "{id}"
name: "{name}"
aliases: [{aliases}]
role: "村民"
is_ai_npc: true
persona:
  speech_style: "慢"
  knowledge_scope:
    knows: ["堰"]
    does_not_know: ["塔"]
  values: ["安靜"]
  daily_routine:
    clear_day: "在堰邊"
  boundaries: ["不出村"]
```
"""
#: validate_zone in a process of its own: the messages it keeps, as JSON (the diagnostics cap, or "none" for no limits).
VALIDATE = ("import json, sys; from theseed.core import ValidationLimits; from theseed.pack import validate_zone; "
            "limits = None if sys.argv[2] == 'none' else ValidationLimits(max_diagnostics=int(sys.argv[2])); "
            "print(json.dumps(validate_zone(sys.argv[1], 'zones/zone-001', limits=limits).errors))")


class IdentityOrderTests(PackTreeCase):
    """Which identities collide is said in the order the cards declare them (id, name, aliases), in every process: the
    order a set of strings would give changes with the hash seed of the process, and with a cap on the diagnostics it
    would also change which of them are kept."""

    def test_identity_diagnostics_come_in_the_order_declared_whatever_the_hash_seed(self):
        npcs = self.pack / ZONE / "npcs"
        aliases = ", ".join(f'"{a}"' for a in SHARED)
        (npcs / "npc-x.md").write_text(CARD.format(id="npc-x", name="甲", aliases=aliases), encoding="utf-8")
        (npcs / "npc-y.md").write_text(CARD.format(id="npc-y", name="辛", aliases=aliases), encoding="utf-8")
        sources = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
        path = os.pathsep.join(sources + [os.environ["PYTHONPATH"]] if os.environ.get("PYTHONPATH") else sources)
        for cap, kept in (("none", len(SHARED)), ("3", 3)):
            with self.subTest(cap=cap):
                seen = {}
                for seed in range(8):
                    done = subprocess.run([sys.executable, "-B", "-c", VALIDATE, str(self.pack), cap], capture_output=True,
                                          text=True, encoding="utf-8", timeout=120,
                                          env={**os.environ, "PYTHONHASHSEED": str(seed), "PYTHONPATH": path})
                    self.assertEqual(done.returncode, 0, done.stderr)
                    seen[seed] = json.loads(done.stdout)
                self.assertEqual(len({json.dumps(errors) for errors in seen.values()}), 1, seen)
                said = [message for message in seen[0] if message.startswith("identity ")]
                self.assertEqual([next(a for a in SHARED if a in message) for message in said], list(SHARED[:kept]))
                self.assertTrue(all("npc-x.md and npc-y.md" in message for message in said), said)


class ProbeReportTests(unittest.TestCase):
    def test_report_output_respects_a_narrow_stdout_encoding(self):
        import io
        from contextlib import redirect_stderr, redirect_stdout
        from unittest.mock import patch
        from theseed.probe import boundary

        def result(*args, **kw):
            return boundary.Result(args[2], "測試", "PASS")

        with tempfile.TemporaryDirectory() as folder, io.TextIOWrapper(io.BytesIO(), encoding="cp1252") as out:
            path = Path(folder) / "結果.md"
            err = io.StringIO()
            with patch.object(boundary, "make_llm"), patch.object(boundary, "probe_npc", side_effect=result), \
                    redirect_stdout(out), redirect_stderr(err):
                code = boundary.main(["--pack-root", str(EXAMPLE), "--zone", str(EXAMPLE / ZONE),
                                      "--base-url", "http://127.0.0.1:31011", "--model", "demo", "--strict", "--out", str(path)])
            self.assertIn("測試", path.read_text(encoding="utf-8"))
            self.assertNotIn("cannot write", err.getvalue())
            self.assertEqual(code, 0)
            out.flush()
            self.assertIn(b"report written:", out.buffer.getvalue())


class AuditTests(PackTreeCase):
    def test_absolute_string_roots_work_like_paths(self):
        from theseed.pack.auditing import find_zone_dirs, run_audit_report
        root = str(self.pack.resolve())
        self.assertEqual(find_zone_dirs(root), [self.pack.resolve() / ZONE])
        self.assertEqual(run_audit_report(root, strict=True).text, run_audit_report(self.pack.resolve(), strict=True).text)

    def test_the_whole_pack_and_a_directory_below_it(self):
        report = audit(self.pack, strict=True)
        self.assertEqual((report.code, report.zones, report.failed), (0, 1, 0), report.text)
        below = audit(self.pack, "zones", strict=True)        # the audited directory is the trust boundary
        self.assertEqual((below.code, below.zones), (1, 1))
        self.assertIn("world-pack.yaml: not found", below.text)
        with PackRoot.open(self.pack) as root:
            self.assertEqual(audit(root, strict=True).text, report.text)

    def test_what_somebody_new_is_shown_first_names_what_there_is(self):
        """A zone README's `opening_quests` and `near` (docs: world-pack-format.md)."""
        readme = self.pack / ZONE / "README.md"
        plain = readme.read_text(encoding="utf-8")
        for line, status, said in (('opening_quests: ["q-mw-shallows-lanterns"]', 0, ""),
                                   ('opening_quests: ["no-such"]', 1, "opening_quests: 'no-such' is not the quest_id of a quest of this zone"),
                                   ('opening_quests: "q-mw-shallows-lanterns"', 1, "README.md: opening_quests"),
                                   ('near: ["zone-001"]', 1, "near: 'zone-001' is this zone itself"),
                                   ('near: ["zone-002", "zone-002"]', 1, "README.md: near"),
                                   ('near: ["zone-002"]', 0, "zones/zone-001/README.md: near: 'zone-002' is not a zone of this world pack")):
            with self.subTest(line):
                readme.write_text(plain.replace("---\n", "---\n" + line + "\n", 1), encoding="utf-8")
                report = audit(self.pack, strict=True)
                self.assertEqual(report.code, status, report.text)
                self.assertIn(said, report.text)

    def test_what_cannot_be_audited_is_status_2(self):
        self.assertEqual(audit(self.base / "nowhere").code, 2)
        os.symlink(self.pack / "zones", self.pack / "linked")
        self.assertEqual(audit(self.pack, "linked").code, 2)                 # reached without following the link
        self.assertEqual(audit(self.pack, "zones/missing").code, 2)


if __name__ == "__main__":
    unittest.main()
