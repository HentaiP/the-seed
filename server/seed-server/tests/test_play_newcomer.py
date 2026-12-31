#!/usr/bin/env python3
"""What helps somebody new: which quests the opening card shows first, which zones are one step away, and a narration
without stray simplified characters.

    python server/seed-server/tests/test_play_newcomer.py
"""

from __future__ import annotations

import sys
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import plan, scene  # noqa: E402
from test_play_living import LivingCase  # noqa: E402

from theseed_server.settings import PlayTravel  # noqa: E402

QUEST = """---
quest_id: "{id}"
title: "{title}"
type: "{type}"
zone_id: "zone-a"
flag_rules:
{rules}
---

# {title}

一件小事。
"""


class NewcomerCase(LivingCase):
    def readme(self, zone: str, text: str) -> None:
        """A line of the frontmatter of a zone's README."""
        path = self.pack / "zones" / zone / "README.md"
        path.write_text(path.read_text("utf-8").replace("status:", text + "\nstatus:", 1), "utf-8")

    def quest(self, name: str, title: str, rules: str, type_: str = "side_story") -> None:
        path = self.pack / "zones/zone-a/quests" / f"{name}.md"
        path.write_text(QUEST.format(id=name, title=title, rules=rules, type=type_), "utf-8")

    def me(self, client) -> dict:
        return client.call("GET", "/play/v1/me")[3]["me"]


class OpeningTests(NewcomerCase):
    def setUp(self):
        super().setUp()
        for name, title in (("x-bread", "趁熱"), ("a-pose", "停住再放"), ("b-cart", "坐後面")):
            self.quest(name, title, f'  {name[2:]}_done:\n    trigger: "做完"')
        self.quest("z-main", "跨越恐懼", '  main_done:\n    trigger: "做完"', "main_story")

    def test_the_author_says_what_somebody_new_is_shown_first(self):
        self.start()
        plain = self.me(self.player("1001", "阿石"))["opening"]
        self.assertEqual(plain["quests"], ["跨越恐懼", "停住再放", "坐後面", "燈塔下的銅盤", "趁熱"])
        self.stopper()
        self.readme("zone-a", 'opening_quests: ["x-bread", "a-pose"]')
        self.accept = True
        self.start()
        card = self.me(self.player("1002", "小滿"))["opening"]
        self.assertEqual(card["quests"], ["趁熱", "停住再放", "跨越恐懼", "坐後面", "燈塔下的銅盤"])
        self.assertEqual(card["suggestions"][:2], ["打聽「趁熱」的事", "打聽「停住再放」的事"])

    def test_a_quest_with_nothing_left_to_do_is_not_shown_again(self):
        self.quest("c-side", "選一邊", '  side_left:\n    trigger: "選左"\n    excludes_flags: ["side_right"]\n'
                                    '  side_right:\n    trigger: "選右"')
        self.start()
        a = self.player("1001", "阿石")
        for n, flag in enumerate(("bread_done", "side_right")):
            self.model.scripts[f"#do{n}"] = (plan("做完", [], [flag]), scene(f"第{n}件事做完了，風從海上來。"))
            self.assertEqual(self.play_turn(a, f"#do{n} 做完")["status"], "committed")
        for zone in ("zone-b", "zone-a"):
            self.clock[0] += 61
            self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": zone})[0], 200)
        self.assertEqual(self.me(a)["opening"]["quests"], ["跨越恐懼", "停住再放", "坐後面", "燈塔下的銅盤"])
        b = self.player("1002", "小滿")                    # what one did is another's still to do
        self.assertEqual(len(self.me(b)["opening"]["quests"]), 5)


class NearTests(NewcomerCase):
    def near(self, client) -> dict:
        found = self.me(client)["travel"]["destinations"]
        for d in found:
            self.assertIs(d.get("near", True), True)                   # said only where it holds
        return {d["zone_id"]: "near" in d for d in found}

    def test_a_zone_one_step_away_says_so_from_both_sides(self):
        self.start()
        self.assertEqual(self.near(self.player("1001", "阿石")), {"zone-b": False})
        self.stopper()
        self.readme("zone-b", 'near: ["zone-a"]')
        self.accept = True
        self.start(travel=PlayTravel(open_zones=("zone-b",)))
        a = self.player("1002", "小滿")
        self.assertEqual(self.near(a), {"zone-b": True})
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.assertEqual(self.near(a), {"zone-a": True})

    def test_a_zone_the_pack_does_not_have_is_said_once_in_the_log(self):
        self.readme("zone-a", 'near: ["zone-b", "zone-z"]')
        self.start()
        self.assertEqual(self.near(self.player("1001", "阿石")), {"zone-b": True})
        self.assertIn("near: 'zone-z' is not a zone of this world pack", self.log.getvalue())


class StrayCharacterTests(NewcomerCase):
    def test_the_record_says_how_many_were_put_right_and_only_then(self):
        self.model.scripts["#stray"] = (plan("看海"), scene("海风对你說了一句話。"))
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#stray 看海")
        self.assertTrue(turn["passages"][0]["text"].endswith("海風對你說了一句話。"))
        self.assertEqual(self.service.turn_index[turn["id"]].rec["mended_chars"], 2)
        self.assertNotIn("mended_chars", turn)
        plain = self.play_turn(a, "#look 看看")
        self.assertNotIn("mended_chars", self.service.turn_index[plain["id"]].rec)


if __name__ == "__main__":
    unittest.main()
