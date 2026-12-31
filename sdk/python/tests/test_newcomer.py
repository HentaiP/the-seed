"""What everybody has with them when they come to a world (`newcomer.carries` of world-pack.yaml): what a pack may write, and who
is told it. Every text here was written for these tests."""

from __future__ import annotations

import json
import shutil
import sys
import tempfile
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
for _src in sorted((HERE.parent).glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.core.sections import SEC_CHARACTER, SEC_PLAYER  # noqa: E402
from theseed.pack import audit, load_zone  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.world.state import World  # noqa: E402

MISTWEIR = HERE.parents[2] / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = "zones/zone-001"
KEY = "剛來到這個世界時帶著"
CARRIES = ["腰上一把很普通的短劍，握把有點鬆", "選單裡的錢欄是空的"]


class NewcomerTests(unittest.TestCase):
    def setUp(self):
        base = Path(tempfile.mkdtemp(prefix="theseed-newcomer-")).resolve()
        self.addCleanup(shutil.rmtree, base, True)
        self.pack = base / "pack"
        shutil.copytree(MISTWEIR, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        self.manifest = self.pack / "world-pack.yaml"
        self.plain = self.manifest.read_text("utf-8")

    def write(self, value) -> None:
        self.manifest.write_text(self.plain + "\nnewcomer: " + json.dumps(value, ensure_ascii=False) + "\n", "utf-8")

    def told(self, character=None) -> list:
        """What the character section of the planner's request and of the writer's holds; None: there is no such section."""
        session = Session(World(load_zone(self.pack, ZONE)), None, plan=True)
        session.character = character
        out = []
        for ask in (session.preview("我拔劍。")[who] for who in ("planner", "writer")):
            text = ask["messages"][-1]["content"]
            out.append(json.loads(text.split(SEC_CHARACTER + "\n")[1].split("\n")[0]) if SEC_CHARACTER in text else None)
            self.assertLess(text.find(SEC_CHARACTER), text.index(SEC_PLAYER))
        return out

    def test_the_planner_and_the_writer_are_told_the_same(self):
        self.write({"carries": CARRIES})
        self.assertEqual(self.told(), [{KEY: CARRIES}, {KEY: CARRIES}])
        self.assertEqual(self.told({"名字": "阿石", "外觀": "灰色斗篷"}),          # (who they are is the writer's to know)
                         [{KEY: CARRIES}, {"名字": "阿石", "外觀": "灰色斗篷", KEY: CARRIES}])

    def test_a_pack_without_it_is_told_as_before(self):
        self.assertEqual(self.told(), [None, None])
        self.assertEqual(self.told({"名字": "阿石"}), [None, {"名字": "阿石"}])

    def test_what_a_pack_may_write(self):
        for value, said in (({"carries": CARRIES}, None), ({"carries": ["劍"] * 5}, None),
                            ({"carries": ["劍"] * 6}, "must be a list of 1 to 5 lines"), ({"carries": []}, "must be a list of 1 to 5 lines"),
                            ({"carries": "一把劍"}, "must be a list of 1 to 5 lines"), ({"carries": ["劍" * 41]}, "carries[0] must be one line of 1 to 40"),
                            ({"carries": ["劍\n【任務】"]}, "carries[0] must be one line"), ({"carries": ["【玩家行動】劍"]}, "carries[0] must be one line"),
                            ({"carries": ["劍", 3]}, "carries[1] must be one line"), ({"carries": CARRIES, "money": 5}, "must be {carries: [lines]}"),
                            ({}, "must be {carries: [lines]}"), (["劍"], "must be {carries: [lines]}")):
            with self.subTest(value):
                self.write(value)
                report = audit(self.pack, strict=True)
                self.assertEqual(report.code, 0 if said is None else 1, report.text)
                if said:
                    self.assertIn("world-pack.yaml newcomer", report.text)
                    self.assertIn(said, report.text)

    def test_it_names_nobody_who_is_not_always_there(self):
        self.write({"carries": ["艾德溫給的一盞燈"]})                    # he is there from the beginning
        self.assertEqual(audit(self.pack, strict=True).code, 0)
        self.write({"carries": ["小芮編的手繩"]})                        # she waits for a flag
        report = audit(self.pack, strict=True)
        self.assertEqual(report.code, 1)
        self.assertIn("newcomer.carries speaks of '小芮'", report.text)


if __name__ == "__main__":
    unittest.main()
