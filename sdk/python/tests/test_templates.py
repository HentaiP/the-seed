#!/usr/bin/env python3
"""The commented-out optional blocks of the templates stay valid, so the examples they show can never go stale.

A template shows an optional field as a comment: a few lines of prose, then the example, one `# ` and a YAML line
each (`# flag_rules:` and the lines under it). A pack written from the templates, and a zone the MCP tool
`scaffold_zone` made from them, are audited here with those blocks uncommented: each block alone, then all of them at
once, and every time `seed audit --strict` must pass. A block must also be read by the runtime (the zone it loads is
not the zone it loads without the block) and must declare no flag of its own: a flag it names is one the zone declares
anyway. That is what a stale example name looks like. A `flag_rules` key spelled with a name nobody else uses still
passes the audit (it declares a flag of its own, which is why the flags are compared); an `appears_when` that waits
for a flag no quest declares does not.

    python sdk/python/tests/test_templates.py
"""

from __future__ import annotations

import os
import re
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

from theseed.core import FLAG_SET_RE  # noqa: E402
from theseed.mcp.tools import EXAMPLE_FLAG, SeedTools  # noqa: E402
from theseed.pack import audit, validate_zone  # noqa: E402

TEMPLATES = REPO / "templates"

#: One line of a commented-out example: `# `, then what the line would be, after the indentation the example keeps: a
#: YAML key or a list item. The prose around an example is a comment too, but none of it starts like this.
EXAMPLE_LINE = re.compile(r"\A# (\s*(?:[A-Za-z_][A-Za-z0-9_]*:(?:\s|\Z)|-\s).*)\Z")
KEY = re.compile(r"\s*([A-Za-z_][A-Za-z0-9_]*)")

#: The optional fields the runtime README says the templates show.
SHOWN = {"cycles", "aliases", "appears_when", "flag_rules", "periods", "chimes", "special_weather", "afterwards"}


def template(name: str) -> str:
    text = (TEMPLATES / name).read_bytes().decode("utf-8")
    return text.replace("\r\n", "\n")                         # a checkout may end lines with CRLF


def example_blocks(text: str) -> list[range]:
    """The examples in `text`: each run of consecutive example lines, as the range of its line numbers."""
    blocks, first = [], None
    for number, line in enumerate(text.split("\n") + [""]):     # the empty line ends a run that reaches the last line
        if EXAMPLE_LINE.match(line):
            first = number if first is None else first
        elif first is not None:
            blocks.append(range(first, number))
            first = None
    return blocks


def uncomment(text: str, blocks: list[range]) -> str:
    """`text` with the lines of these blocks written as the YAML they show (the number of lines does not change)."""
    lines = text.split("\n")
    for block in blocks:
        for number in block:
            lines[number] = EXAMPLE_LINE.match(lines[number]).group(1)
    return "\n".join(lines)


def audited(kit: dict[str, str], zone_rel: str):
    """The strict audit of a pack written from `kit` (pack-relative path -> text), and the zone `zone_rel` as the
    runtime read it."""
    with tempfile.TemporaryDirectory(prefix="seed-templates-") as tmp:
        root = Path(os.path.realpath(tmp))
        for rel, text in kit.items():
            path = root.joinpath(*rel.split("/"))
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(text.encode("utf-8"))              # the bytes as given: no newline translation anywhere
        return audit(root, strict=True), validate_zone(root, zone_rel).zone


def read(zone) -> tuple:
    """What the runtime read from a zone, as plain data: the environment, every NPC card and every quest."""
    return (zone.env,
            [(n.id, n.name, n.aliases, n.requires_flags, n.persona, [(p.id, p.when_flags, p.card.role, p.card.persona) for p in n.periods]) for n in zone.npcs],
            [(q.meta, q.flags, q.rules) for q in zone.quests])


def declared(zone) -> list[str]:
    return sorted(flag for quest in zone.quests for flag in quest.flags)


def check_blocks(case: unittest.TestCase, kit: dict[str, str], zone_rel: str) -> tuple[set[str], list[str]]:
    """Audit `kit` with its optional blocks uncommented, each alone and then all of them. Returns the field each
    block shows, and the flags the zone declares. A persona is Markdown, whose `# ` lines are headings: it is left as
    it is."""
    plain_report, plain = audited(kit, zone_rel)
    case.assertEqual((plain_report.code, plain_report.zones), (0, 1), plain_report.text)
    blocks = [(rel, block) for rel, text in kit.items() if "/personas/" not in "/" + rel
              for block in example_blocks(text)]
    shown = set()
    for rel, block in blocks:
        found = KEY.match(EXAMPLE_LINE.match(kit[rel].split("\n")[block.start]).group(1))
        shown.add(found.group(1) if found else "")
    variants = [(f"{rel}, lines {block.start + 1}-{block.stop}", [(rel, block)]) for rel, block in blocks]
    variants.append(("every block at once", blocks))
    for label, chosen in variants:
        with case.subTest(uncommented=label):
            changed = dict(kit)
            for rel, block in chosen:
                changed[rel] = uncomment(changed[rel], [block])
            report, zone = audited(changed, zone_rel)
            case.assertEqual((report.code, report.zones), (0, 1), report.text)
            case.assertEqual(declared(zone), declared(plain),
                             "the example declares a flag of its own, or leaves one the zone declared")
            case.assertNotEqual(read(zone), read(plain), "the runtime read nothing from this block")
    return shown, declared(plain)


class OptionalBlockTests(unittest.TestCase):
    def test_an_example_is_the_run_of_lines_that_start_like_yaml_and_prose_is_not(self):
        text = ("# 選填：flag_rules（旗標的成立條件）\n# 取消下面整段的註解\n# flag_rules:\n#   a: {}\nbody: 1\n"
                "# aliases: [x]\n")
        self.assertEqual(example_blocks(text), [range(2, 4), range(5, 6)])
        self.assertEqual(uncomment(text, example_blocks(text)),
                         "# 選填：flag_rules（旗標的成立條件）\n# 取消下面整段的註解\nflag_rules:\n  a: {}\nbody: 1\naliases: [x]\n")

    def test_every_optional_block_of_the_templates_passes_the_strict_audit(self):
        zone_rel = "zones/zone-001"
        kit = {"world-pack.yaml": template("world-pack.yaml"),
               f"{zone_rel}/README.md": template("zone-README.md"),
               f"{zone_rel}/environment.yaml": template("environment.yaml"),
               f"{zone_rel}/npcs/npc.md": template("npc-persona.md"),
               f"{zone_rel}/personas/p.md": template("persona.md"),
               f"{zone_rel}/quests/q.md": template("quest.md")}
        self.assertEqual(FLAG_SET_RE.findall(template("quest.md")), [EXAMPLE_FLAG])    # the one scaffold_zone renames
        shown, flags = check_blocks(self, kit, zone_rel)
        self.assertLessEqual(SHOWN, shown)
        self.assertEqual(flags, [EXAMPLE_FLAG])


class ScaffoldedZoneTests(unittest.TestCase):
    #: The flag is made from the id alone: these ids shape it differently (a dash, a leading digit, the longest id).
    ZONES = (("zone-002", "霧港", "zone_002_intro_done"), ("a-b", "Salt Flats", "a_b_intro_done"),
             ("0", "零", "z_0_intro_done"), ("z" * 32, "Longest id", "z" * 32 + "_intro_done"))

    def scaffold(self, zone_id: str, name: str) -> dict:
        tools = SeedTools(REPO, REPO)           # scaffold_zone reads the checkout's templates only, never the pack root
        try:
            result = tools.run_tool(tools.tools["scaffold_zone"], {"zone_id": zone_id, "name": name})
        finally:
            tools.close()
        self.assertFalse(result.get("isError"), result["content"][0]["text"])
        return result["structuredContent"]

    def test_every_optional_block_of_a_scaffolded_zone_passes_the_strict_audit(self):
        for zone_id, name, flag in self.ZONES:
            with self.subTest(zone_id=zone_id):
                scaffold = self.scaffold(zone_id, name)
                zone_rel = f"zones/{zone_id}"
                kit = {"world-pack.yaml": scaffold["world_pack"],
                       **{f"{zone_rel}/{rel}": text for rel, text in scaffold["files"].items()}}
                for rel, text in kit.items():
                    self.assertNotIn(EXAMPLE_FLAG, text, f"{rel} still names the template's example flag")
                shown, flags = check_blocks(self, kit, zone_rel)
                self.assertLessEqual(SHOWN, shown)
                self.assertEqual(flags, [flag])


if __name__ == "__main__":
    unittest.main()
