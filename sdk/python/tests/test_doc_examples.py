#!/usr/bin/env python3
"""Every Python example of sdk/python/README.md and of the skill's references/sdk-api.md runs as it is written, in the order it is
written, one after another; and what sdk-api.md says it prints is what it prints.

    python sdk/python/tests/test_doc_examples.py

What an example leaves to its reader is given here: a text model that answers as the engine asks (`text_model`, `base_url`,
`model`), a pack at `path/to/pack`, the deliberately broken pack `broken-pack` and the `models.json` of references/models.md. No
request leaves the machine.
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
sys.dont_write_bytecode = True

from theseed.fs import backend_name  # noqa: E402
from theseed.llm import FakeText  # noqa: E402

README = REPO / "sdk" / "python" / "README.md"
REFERENCES = REPO / "kernel" / "skills" / "the-seed-kernel" / "references"
EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
BLOCK_RE = re.compile(r"^```(\w+)\n(.*?)^```$", re.M | re.S)
SCENES = ("海風掠過堤面，浪頭在遠處碎成白線。", "石階上積著昨夜的雨水，倒映出灰色的天。", "幾隻水鳥繞著桅杆打轉，叫聲又尖又短。")


def examples(path: Path) -> list[tuple[str, str | None]]:
    """(a Python block, the text block that follows it as what it prints, or None)"""
    blocks = [(info, body) for info, body in BLOCK_RE.findall(path.read_text("utf-8"))]
    return [(body, blocks[n + 1][1] if n + 1 < len(blocks) and blocks[n + 1][0] == "text" else None)
            for n, (info, body) in enumerate(blocks) if info == "python"]


def answers() -> FakeText:
    """A text model for any number of turns: nothing happens in any of them, told in other words each time."""
    plan = {"player_intent": "四處看看", "beat": "玩家四處看看", "progress": "日常互動", "on_stage": [], "set_flags": []}
    return FakeText([{"reply": reply} for n in range(12) for reply in (
        plan, {"narration": SCENES[n % len(SCENES)], "present": [], "dialogue": [], "choices": ["往前走", "回頭"]})])


def broken_pack(place: Path) -> None:
    """The deliberately broken pack of references/validation-errors.md, as far as sdk-api.md looks at it: its zone-001."""
    shutil.copytree(EXAMPLE, place)
    zone = place / "zones" / "zone-001"
    shutil.rmtree(zone / "personas")
    (zone / "npcs" / "npc-ferry-girl.md").unlink()
    (zone / "npcs" / "npc-lamp-warden.md").rename(zone / "npcs" / "npc-a.md")
    quest, = (zone / "quests").iterdir()
    quest.rename(zone / "quests" / "q-a.md")

    def edit(path: Path, *pairs) -> None:
        text = path.read_text("utf-8")
        for pattern, new in pairs:
            text, found = re.subn(pattern, new, text, count=1, flags=re.M | re.S)
            assert found, (path.name, pattern)
        path.write_text(text, "utf-8")
    edit(place / "world-pack.yaml", (r"\A", "theme: \"霧\"\n"), (r"^  magic_system:[^\n]*\n", ""))
    edit(zone / "README.md", (r'^zone_id: "zone-001"', 'zone_id: "zone-01"\nmood: "濕冷"'))
    edit(zone / "environment.yaml", (r"^(  temperature_c:)[^\n]*", r'\1 "warm"'), (r"^  layers:[^\n]*\n", ""))
    edit(zone / "npcs" / "npc-a.md", (r'^npc_id: [^\n]*', 'npc_id: "npc a"\nmood: "怕水"'),
         (r"^    knows:\n(?:      [^\n]*\n)+", "    knows: []\n"))
    edit(zone / "quests" / "q-a.md", (r'^type: [^\n]*', 'type: "side_quest"'))


class DocumentedExampleTests(unittest.TestCase):
    maxDiff = None

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-docs-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        here = os.getcwd()
        self.addCleanup(os.chdir, here)
        shutil.copytree(EXAMPLE, self.base / "kernel" / "runtime" / "examples" / "mistweir")
        shutil.copytree(HERE / "fixtures" / "two_zones", self.base / "path" / "to" / "pack")
        broken_pack(self.base / "broken-pack")
        config = next(body for info, body in BLOCK_RE.findall((REFERENCES / "models.md").read_text("utf-8")) if info == "json"
                      and '"embedding"' in body and '"text"' in body)
        (self.base / "models.json").write_text(config, "utf-8")
        os.chdir(self.base)

    def run_example(self, source: str, names: dict, label: str) -> str:
        out = io.StringIO()
        with contextlib.redirect_stdout(out), mock.patch("theseed.llm.OpenAICompatible", lambda *a, **kw: answers()):
            exec(compile(source, label, "exec"), names)
        return out.getvalue()

    def test_both_readme_players_pass_the_key_from_the_environment(self):
        names = {}
        with mock.patch.dict(os.environ, SEED_LLM_API_KEY="example-key"), contextlib.redirect_stdout(io.StringIO()), \
                mock.patch("theseed.llm.OpenAICompatible", side_effect=lambda *args, **kw: answers()) as model:
            for source, _ in examples(README)[:3]:
                exec(compile(source, "README.md", "exec"), names)
        self.assertEqual([call.kwargs.get("api_key") for call in model.call_args_list], ["example-key", "example-key"])

    def test_the_readmes_run_one_after_another_and_again(self):
        found = examples(README)
        self.assertEqual(len(found), 4)
        names = {}                                         # each needs what those before it made, and nothing else
        for n, (source, _) in enumerate(found, 1):
            with self.subTest(n):
                self.run_example(source, names, f"README.md example {n}")
        self.assertEqual((names["session"].turn, names["session"].standing()), (1, "closed"))
        self.assertTrue((self.base / "saves" / "one" / "index.json").is_file())
        self.run_example(found[2][0], names, "README.md example 3, again")                    # the save is there now: it goes on
        self.assertEqual((names["session"].turn, json.loads((self.base / "saves/one/index.json").read_text("utf-8"))["zones"]["zone-001"]["turn"]),
                         (2, 2))

    def test_the_references_print_what_they_say(self):
        found = examples(REFERENCES / "sdk-api.md")
        self.assertEqual((len(found), [said is not None for _, said in found]), (4, [True] * 4))
        for n, (source, said) in enumerate(found, 1):
            with self.subTest(n):
                printed = self.run_example(source, {}, f"sdk-api.md example {n}")
                self.assertEqual(printed, said.replace("posix\n", backend_name() + "\n", 1) if n == 1 else said)


if __name__ == "__main__":
    unittest.main()
