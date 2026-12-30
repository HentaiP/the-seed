#!/usr/bin/env python3
"""What the audit says of a flag without a `trigger` (`theseed.pack.triggers`) and of what a README hides; that no model is
given any of it.

    python sdk/python/tests/test_flags_without_trigger.py
"""

from __future__ import annotations

import sys
import time
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_shared_world import PLAIN, scene, script  # noqa: E402
from test_until_flags import UntilCase  # noqa: E402

from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.pack import run_audit_report  # noqa: E402
from theseed.pack.triggers import LINE_CHARS, flags_without_trigger  # noqa: E402

SAYS = "a planner judges by its name and the quest's first 900 characters; write what brings it about (flag_rules)"


def zone(body: str, *flags: str, rules=None):
    quest = SimpleNamespace(path=Path("quest-raft.md"), body=body, flags=list(flags), rules=rules or {})
    return SimpleNamespace(quests=[quest])


class LineTests(unittest.TestCase):
    def shown(self, body: str, *flags: str) -> list[str]:
        """For each flag, the line that is shown for it, with its number ("" for none)."""
        out = []
        for flag, note in zip(flags or ("raft_built",), flags_without_trigger(zone(body, *(flags or ("raft_built",)))), strict=True):
            begins = f"quests/quest-raft.md: {flag} has no trigger: {SAYS}"
            self.assertTrue(note.startswith(begins), note)
            out.append(note[len(begins):].removeprefix(". Line ").replace(" of the quest's text has it: ", " | "))
        return out

    def test_the_line_is_shown_as_it_is_written(self):
        for body, shown in (("# 木筏\n\n- **分支 A**：綁好浮木。寫入 `raft_built`。\n", "3 | - **分支 A**：綁好浮木。寫入 `raft_built`。"),
                            ("- 玩家若離開渡口，就不會寫入 `raft_built`。\n", "1 | - 玩家若離開渡口，就不會寫入 `raft_built`。"),            # no view of what it means
                            ("把木筏燒掉 → `world_flag.raft_built = false`\n", "1 | 把木筏燒掉 → `world_flag.raft_built = false`"),
                            ("- **旗標**：`raft_built`\n- 綁好六根浮木（`raft_built`）\n", "2 | - 綁好六根浮木（`raft_built`）"),                  # the first that says more than the id
                            ("寫入：`raft_built`\n", "1 | 寫入：`raft_built`"), ("沒有寫到它。\n", ""), ("", ""),
                            ("- 獻上紅寶石，寫入 `raft_built-red`。\n- zone-b/raft_built 也算。\n- old_raft_built\n", "")):                # other ids
            with self.subTest(body):
                self.assertEqual(self.shown(body), [shown])
        self.assertEqual(self.shown("- 獻上紅寶石，寫入 `raft_built-red`。\n- 獻上藍寶石，寫入 `raft_built`。\n", "raft_built", "raft_built-red"),
                         ["2 | - 獻上藍寶石，寫入 `raft_built`。", "1 | - 獻上紅寶石，寫入 `raft_built-red`。"])
        both = zone("獎勵：打開北門，寫入 world_flag.raft_built- = true。\n升帆出海後寫入 world_flag.raft_built = true。\n", "raft_built", "raft_built-",
                    rules={"raft_built-": {"trigger": "打開北門"}})
        self.assertTrue(flags_without_trigger(both)[0].endswith("Line 2 of the quest's text has it: 升帆出海後寫入 world_flag.raft_built = true。"))
        long = self.shown("綁好浮木" * 100 + " raft_built\n")[0]
        self.assertEqual((len(long), long[-1]), (LINE_CHARS + len("1 | "), "…"))

    def test_one_with_a_trigger_in_any_quest_is_not_listed(self):
        both = zone("`raft_built`", "raft_built")
        both.quests.append(zone("", "raft_built", rules={"raft_built": {"trigger": "綁好浮木"}}).quests[0])
        self.assertEqual(flags_without_trigger(both), [])

    def test_a_text_is_gone_through_once_whatever_it_declares(self):
        flags = [f"flag_{n}" for n in range(2000)]
        began = time.monotonic()
        self.assertEqual(len(flags_without_trigger(zone("".join(f"把第 {f} 根浮木綁好，寫入 {f}\n" for f in flags) * 8, *flags))), 2000)
        flags_without_trigger(zone("這些旗標列在一起：" + "、".join(flags) + "\n", *flags))
        with mock.patch("theseed.pack.triggers._says", side_effect=lambda line: 9) as says:
            flags_without_trigger(zone("這些旗標列在一起：" + "、".join(flags) + "\n", *flags))
        self.assertEqual(says.call_count, 1)
        for line in ("a_b , " * 40 + "做完後 world_flag.x_done = true", "a_b、" * 100000, "a" * 500000, "-/" * 200000 + "x_done", "（" * 200000 + "x_done"):
            flags_without_trigger(zone(line, "x_done"))
        self.assertLess(time.monotonic() - began, 5)


class AuditTests(UntilCase):
    def test_the_audit_lists_them_and_fails_for_none(self):
        path = self.quest("quest-raft", rules=[("raft_built", "{}"), ("raft_sunk", '{trigger: "木筏沉了"}')])
        path.write_text(path.read_text("utf-8") + "\n綁好六根浮木，寫入 `raft_built`。\u2028## x\n", "utf-8")
        readme = self.zone_dir("zone-a") / "README.md"
        readme.write_text(readme.read_text("utf-8") + "\n## 地圖\n\n- **舊場（隱藏）**\n  - **密室**：x\n- **廣場**：石板。\n", "utf-8")
        for strict in (False, True):
            report = run_audit_report(self.pack, strict=strict)
            self.assertEqual((report.failed, report.warnings), (0, 0), report.text)
        self.assertRegex(report.text, r"(?m)^- suggestion: zones/zone-a/quests/quest-raft\.md: raft_built has no trigger: .* Line \d+ of the quest's text has it: 綁好六根浮木")
        self.assertNotIn("raft_sunk has no trigger", report.text)
        self.assertNotIn("\n## x", report.text)
        self.assertIn("\n- note: zones/zone-a/README.md: taken as hidden, and told to nobody: '舊場', '密室'\n", report.text)

    def test_what_is_wrong_is_told_before_them_whatever_room_there_is(self):
        flags = [f"flag_{n}" for n in range(300)]
        self.quest("quest-many", rules=[(flag, "{}") for flag in flags])
        readme = self.zone_dir("zone-b") / "README.md"
        readme.write_text(readme.read_text("utf-8").replace("zone_id:", "zone_idd:", 1) + "\n## 地圖\n\n- **塔**：x\n", "utf-8")
        report = run_audit_report(self.pack, strict=True, limits=ValidationLimits(max_report_bytes=6000))
        self.assertTrue(report.failed)
        self.assertLess(report.text.index("## ✗ zones/zone-b"), report.text.index("## for the author"))
        self.assertIn("flag_0 has no trigger", report.text)
        self.assertNotIn("flag_299 has no trigger", report.text)

    def test_no_model_is_given_the_line(self):
        path = self.quest("quest-raft", rules=[("raft_built", "{}")])
        path.write_text(path.read_text("utf-8") + "字" * 900 + "\n綁好六根浮木，寫入 `raft_built`。\n", "utf-8")
        self.reload()
        for memory in (False, True):
            model = script(PLAIN[0], scene("海風吹過堤面。" * 3))
            self.assertTrue(self.make_world(memory=memory, save=False).act("alice", "我走到岸邊。", model).committed)
            for call in model.calls:
                said = "\n".join(m["content"] for m in call["messages"])
                self.assertIn("\nraft_built\n", said)
                self.assertNotIn("六根浮木", said)


if __name__ == "__main__":
    unittest.main()
