#!/usr/bin/env python3
"""The agent skill in kernel/skills/the-seed-kernel/ says what the code does: its frontmatter, links, commands, quoted validation
messages and characters are held to the repository, and its helper script is run.

    python sdk/python/tests/test_skill_docs.py

* SKILL.md opens with YAML frontmatter whose `name` is the skill's directory and whose `description` says when to use it,
  and it stays short enough to be read whole (at most MAX_SKILL_LINES lines);
* every relative link of every Markdown file of the skill resolves to a file or directory of the repository;
* every `seed …`, `seed-mcp …`, `seed-server …` and `python -m theseed.cli …` line of a shell block (and every such line
  after a `$ ` prompt in a text block) names a real subcommand, and each of its options is one the real argparse parser
  of that command has: the parsers are built, nothing is run;
* every message quoted in the first column of a table of references/validation-errors.md is one the SDK writes: it
  matches a string of the SDK's source, the parts the code fills in standing for any text;
* the opening of the `scaffold_zone` answer that references/mcp.md quotes (zone-002), the byte sizes of its files
  included, is what the tool answers;
* no file of the skill holds a raw invisible character (format characters, line or paragraph separators, fillers,
  variation selectors, control characters other than the line feed and the tab, unusual spaces, a carriage return that
  does not end a line);
* scripts/new_zone.py writes a zone that validates, and refuses to overwrite one or to take input the MCP tool refuses.
"""

from __future__ import annotations

import argparse
import ast
import os
import re
import shlex
import subprocess
import sys
import tempfile
import unicodedata
import unittest
from pathlib import Path
from unittest import mock

import yaml

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SKILL = REPO / "kernel" / "skills" / "the-seed-kernel"
SDK_SOURCES = sorted(p for p in (REPO / "sdk" / "python").glob("*/src/theseed/**/*.py") if "__pycache__" not in p.parts)
for _src in sorted(HERE.parent.glob("*/src"), reverse=True) + [REPO / "server" / "seed-server" / "src"]:
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
sys.dont_write_bytecode = True

MAX_SKILL_LINES = 500
FRONTMATTER_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
SKILL_NAME_RE = re.compile(r"\A[a-z0-9]+(?:-[a-z0-9]+)*\Z")
SHELL_BLOCKS = {"bash", "sh", "shell", "zsh"}
COMMANDS = ("seed", "seed-mcp", "seed-server")
MIN_LITERAL_CHARS = 10          # a message template must say at least this much of its own to vouch for a quote

#: Code points a reader cannot see: fillers, the Braille blank, the combining grapheme joiner, the Khmer inherent vowels,
#: the Mongolian free variation selectors and the variation selectors (with those, Cf, Zl, Zp, Co, Cs, Cn, the control
#: characters and every space but the plain and the ideographic one are refused).
INVISIBLE = ({0x034F, 0x115F, 0x1160, 0x17B4, 0x17B5, 0x180B, 0x180C, 0x180D, 0x180F, 0x2800, 0x3164, 0xFFA0}
             | set(range(0xFE00, 0xFE10)) | set(range(0xE0100, 0xE01F0)))
VISIBLE_SPACES = {" ", chr(0x3000)}


def skill_files(suffix: str | None = None) -> list[Path]:
    return sorted(p for p in SKILL.rglob("*") if p.is_file() and "__pycache__" not in p.parts
                  and (suffix is None or p.suffix == suffix))


# --------------------------------------------------------------------------- Markdown

FENCE_RE = re.compile(r"^(```|~~~)\s*([A-Za-z0-9_+-]*)\s*$")


def fenced_blocks(text: str) -> list[tuple[str, list[str]]]:
    """(info string, lines) of every fenced block, in order."""
    blocks, current, info, fence = [], None, "", ""
    for line in text.split("\n"):
        match = FENCE_RE.match(line)
        if current is None and match:
            current, info, fence = [], match.group(2).lower(), match.group(1)
        elif current is not None and line.strip() == fence:
            blocks.append((info, current))
            current = None
        elif current is not None:
            current.append(line)
    return blocks


def prose(text: str) -> str:
    """`text` without its fenced blocks and inline code spans: where links live."""
    out, inside, fence = [], False, ""
    for line in text.split("\n"):
        match = FENCE_RE.match(line)
        if not inside and match:
            inside, fence = True, match.group(1)
        elif inside and line.strip() == fence:
            inside = False
        elif not inside:
            out.append(re.sub(r"(`+).*?\1", "", line))
    return "\n".join(out)


LINK_RE = re.compile(r"\[[^\]\n]*\]\(([^)\s]+)\)")


def link_problems(path: Path, text: str) -> list[str]:
    problems = []
    for target in LINK_RE.findall(prose(text)):
        if re.match(r"\A[a-z][a-z0-9+.-]*:", target) or target.startswith("#"):
            continue
        rel = target.split("#", 1)[0]
        where = (path.parent / rel).resolve()
        if "\\" in rel or not where.exists():
            problems.append(f"{path.relative_to(REPO).as_posix()}: {target} does not resolve")
            continue
        try:
            where.relative_to(REPO)
        except ValueError:
            problems.append(f"{path.relative_to(REPO).as_posix()}: {target} leaves the repository")
    return problems


# --------------------------------------------------------------------------- commands

class _Captured(Exception):
    """Carries the parser a command's `main` built, before it parses anything."""


def _capture(parser, args=None, namespace=None):
    raise _Captured(parser)


def parsers() -> dict[str, argparse.ArgumentParser]:
    """The real parser of each command: `seed` and `seed-server` build theirs in a function, `seed-mcp` in its `main`, which
    is stopped at `parse_args` (nothing is started)."""
    from theseed.cli.commands import build_parser as seed_parser
    from theseed.mcp import stdio
    from theseed_server.settings import build_parser as server_parser
    with mock.patch.object(argparse.ArgumentParser, "parse_args", _capture):
        try:
            stdio.main([])
        except _Captured as captured:
            mcp_parser = captured.args[0]
    return {"seed": seed_parser(), "seed-mcp": mcp_parser, "seed-server": server_parser()}


def subcommands(parser: argparse.ArgumentParser) -> dict[str, argparse.ArgumentParser]:
    for action in parser._actions:
        if isinstance(action, argparse._SubParsersAction):
            return dict(action.choices)
    return {}


def command_lines(text: str) -> list[str]:
    """The command lines the checker reads: in a shell block every line, in any other block the lines after a `$ `
    prompt; a line ending in a backslash goes on in the next one."""
    found = []
    for info, lines in fenced_blocks(text):
        joined, pending = [], ""
        for line in lines:
            if line.rstrip().endswith("\\"):
                pending += line.rstrip()[:-1] + " "
                continue
            joined.append(pending + line)
            pending = ""
        for line in joined:
            stripped = line.strip()
            if info in SHELL_BLOCKS:
                found.append(stripped[2:] if stripped.startswith("$ ") else stripped)
            elif stripped.startswith("$ "):
                found.append(stripped[2:])
    return found


def command_problems(text: str, known: dict[str, argparse.ArgumentParser]) -> tuple[list[str], int]:
    """(problems, how many command lines were checked)."""
    problems, checked = [], 0
    for line in command_lines(text):
        try:
            words = shlex.split(line, comments=True)
        except ValueError:
            continue
        while words and re.match(r"\A[A-Za-z_][A-Za-z0-9_]*=", words[0]):      # VAR=value before the command
            words = words[1:]
        if words[:3] == ["python", "-m", "theseed.cli"]:
            words = ["seed", *words[3:]]
        if not words or words[0] not in COMMANDS:
            continue
        checked += 1
        parser, rest = known[words[0]], words[1:]
        choices = subcommands(parser)
        if choices and rest and not rest[0].startswith("-"):
            if rest[0] not in choices:
                problems.append(f"{line}: {words[0]} has no subcommand {rest[0]!r}")
                continue
            parser, rest = choices[rest[0]], rest[1:]
        elif choices and not any(word in ("-h", "--help") for word in rest):
            problems.append(f"{line}: {words[0]} needs a subcommand")
            continue
        for word in rest:
            option = word.split("=", 1)[0]
            if option.startswith("-") and option not in ("-", "--") and not re.fullmatch(r"-\d+(\.\d+)?", option):
                if option not in parser._option_string_actions:
                    problems.append(f"{line}: {parser.prog} has no option {option}")
    return problems, checked


# --------------------------------------------------------------------------- messages

def _parts(node) -> list[str | None]:
    """A string expression as literal parts and holes (None): what the code fills in is a hole."""
    if isinstance(node, ast.Constant) and isinstance(node.value, str):
        return [node.value]
    if isinstance(node, ast.JoinedStr):
        out: list[str | None] = []
        for value in node.values:
            out += _parts(value) if isinstance(value, ast.Constant) else [None]
        return out
    if isinstance(node, ast.BinOp) and isinstance(node.op, ast.Add):
        return _parts(node.left) + _parts(node.right)
    return [None]


def message_templates(sources: list[Path] | None = None) -> list[re.Pattern]:
    """Every string the SDK's source can write, as a pattern: its literal text, and any text where the code fills in."""
    patterns = {}
    for path in (SDK_SOURCES if sources is None else sources):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if isinstance(node, (ast.Constant, ast.JoinedStr, ast.BinOp)):
                parts = _parts(node)
                literal = "".join(p for p in parts if p is not None)
                if len(literal) < MIN_LITERAL_CHARS or all(p is None for p in parts):
                    continue
                source = "".join(".*?" if p is None else re.escape(p) for p in parts)
                patterns[source] = re.compile(source, re.S)
    return list(patterns.values())


CELL_CODE_RE = re.compile(r"\A(`+)(.+?)\1\Z")
CELL_SPLIT_RE = re.compile(r"(?<!\\)\|")
ESCAPED_PIPE = chr(92) + "|"          # a table cell writes a | as a backslash and a |, even inside a code span


def quoted_messages(text: str) -> list[str]:
    """The messages in the first column of the tables: a cell that is one code span (its escaped pipes read as pipes)."""
    found = []
    for line in text.split("\n"):
        if not line.startswith("|"):
            continue
        cell = CELL_SPLIT_RE.split(line[1:], 1)[0].strip()
        match = CELL_CODE_RE.match(cell)
        if match:
            found.append(match.group(2).strip().replace(ESCAPED_PIPE, "|"))
    return found


def message_problems(text: str, templates: list[re.Pattern]) -> tuple[list[str], int]:
    messages = quoted_messages(text)
    return [f"the SDK writes no message like {m!r}" for m in messages
            if not any(t.fullmatch(m) for t in templates)], len(messages)


# --------------------------------------------------------------------------- characters

def character_problems(name: str, text: str) -> list[str]:
    problems = []
    for number, line in enumerate(text.split("\n"), 1):
        for ch in line:
            kind = unicodedata.category(ch)
            if (kind in ("Cf", "Zl", "Zp", "Co", "Cs", "Cn") or ord(ch) in INVISIBLE
                    or (kind == "Cc" and ch != "\t") or (kind == "Zs" and ch not in VISIBLE_SPACES)):
                problems.append(f"{name}:{number}: U+{ord(ch):04X}")
    return problems


# --------------------------------------------------------------------------- the tests

class SkillDocs(unittest.TestCase):

    def test_the_skill_names_itself_after_its_directory_and_says_when_to_use_it(self):
        text = (SKILL / "SKILL.md").read_text(encoding="utf-8")
        match = re.match(r"\A---\n(.*?)\n---\n", text, re.S)
        self.assertIsNotNone(match, "SKILL.md must open with YAML frontmatter")
        meta = yaml.safe_load(match.group(1))
        self.assertIsInstance(meta, dict)
        self.assertLessEqual(set(meta), FRONTMATTER_KEYS)
        self.assertEqual(meta.get("name"), SKILL.name)
        self.assertRegex(meta["name"], SKILL_NAME_RE)
        self.assertLessEqual(len(meta["name"]), 64)
        description = meta.get("description")
        self.assertIsInstance(description, str)
        self.assertTrue(description.strip())
        self.assertLessEqual(len(description), 1024)

    def test_skill_md_can_be_read_whole(self):
        lines = (SKILL / "SKILL.md").read_text(encoding="utf-8").count("\n")
        self.assertLessEqual(lines, MAX_SKILL_LINES)

    def test_every_relative_link_of_the_skill_resolves(self):
        problems = []
        for path in skill_files(".md"):
            problems += link_problems(path, path.read_text(encoding="utf-8"))
        self.assertEqual(problems, [])
        self.assertGreater(len(skill_files(".md")), 1)

    def test_every_command_line_names_real_subcommands_and_options(self):
        known = parsers()
        problems, checked = [], 0
        for path in skill_files(".md"):
            found, count = command_problems(path.read_text(encoding="utf-8"), known)
            problems += [f"{path.relative_to(REPO).as_posix()}: {p}" for p in found]
            checked += count
        self.assertEqual(problems, [])
        self.assertGreater(checked, 20)            # the checker really read the commands

    def test_a_command_with_an_option_its_subcommand_lacks_is_caught(self):
        known = parsers()
        bad = "```bash\nseed play zone --dry-run\nseed probe zone --dry-run\nseed scaffold x\nseed-mcp --rot .\n```\n"
        problems, checked = command_problems(bad, known)
        self.assertEqual(checked, 4)
        self.assertEqual(len(problems), 3, problems)          # play has no --dry-run, there is no scaffold, no --rot
        self.assertTrue(any("--dry-run" in p and "seed play" in p for p in problems))
        text = "```text\n$ seed audit pack --strict\nseed play: error: base URL must be http(s)://host/...\n```\n"
        self.assertEqual(command_problems(text, known), ([], 1))      # output lines are not commands

    def test_every_quoted_validation_message_is_one_the_sdk_writes(self):
        text = (SKILL / "references" / "validation-errors.md").read_text(encoding="utf-8")
        problems, checked = message_problems(text, message_templates())
        self.assertEqual(problems, [])
        self.assertGreater(checked, 40)

    def test_a_message_the_sdk_never_writes_is_caught(self):
        table = ("| Message | Meaning |\n| :--- | :--- |\n| `npcs/a.md: unknown key 'mood'` | ok |\n"
                 "| `npcs/a.md: the card is too sad` | invented |\n")
        problems, checked = message_problems(table, message_templates())
        self.assertEqual(checked, 2)
        self.assertEqual(problems, ["the SDK writes no message like 'npcs/a.md: the card is too sad'"])

    def test_the_world_pack_format_scopes_the_cast_cap_to_the_planner(self):
        """`world-pack-format.md`: the cast cap (the largest `npc_present` list, at least 3) is the planner's `on_stage`
        limit; without a planner (`--no-plan`) the writer may put every NPC who may appear now on stage."""
        text = (SKILL / "references" / "world-pack-format.md").read_text(encoding="utf-8")
        self.assertIn("In planner mode the number of NPCs", text)
        self.assertIn("without a planner (`--no-plan`) the cast is every NPC who may appear now", " ".join(text.split()))

    def test_the_probe_evidence_rule_applies_to_judge_verdicts_alone(self):
        """`personas-and-probe.md`: the quote requirement is the judge's; a deterministic precheck FAIL (an empty reply,
        an out-of-world word, magic the runtime rejects) carries no quote."""
        text = (SKILL / "references" / "personas-and-probe.md").read_text(encoding="utf-8")
        flat = " ".join(text.split())
        self.assertIn("The evidence rule (judge-issued verdicts):", flat)
        self.assertIn("every `PASS` and every `FAIL` the judge gives must quote the turn", flat)
        self.assertIn("A `FAIL` from a deterministic precheck", flat)
        self.assertIn("carries no quote", flat)

    def test_the_token_message_quoted_in_the_troubleshooting_table_is_the_server_s_message(self):
        """`SKILL.md` quotes the message of a token file holding no usable token as the server writes it, its
        parenthetical included (or `...` in its place)."""
        token_source = REPO / "server" / "seed-server" / "src" / "theseed_server" / "token.py"
        rows = [m for m in quoted_messages((SKILL / "SKILL.md").read_text(encoding="utf-8"))
                if "holds no usable token" in m]
        self.assertEqual(len(rows), 1)
        self.assertTrue(any(t.fullmatch(rows[0]) for t in message_templates([token_source])), rows[0])

    def test_the_scaffold_answer_quoted_in_the_mcp_reference_is_the_one_the_tool_gives(self):
        """references/mcp.md shows how an answer of `scaffold_zone` begins (zone-002, 霧港): a change to a template or
        to the tool that moves the sizes it quotes is caught here."""
        from theseed.mcp.tools import SeedTools
        text = (SKILL / "references" / "mcp.md").read_bytes().decode("utf-8").replace("\r\n", "\n")
        quoted = [lines for info, lines in fenced_blocks(text)
                  if info == "text" and lines and "產生區域 zone-002" in lines[0]]
        self.assertEqual(len(quoted), 1)
        tools = SeedTools(REPO, REPO)           # scaffold_zone reads the checkout's templates only, never the pack root
        try:
            result = tools.run_tool(tools.tools["scaffold_zone"], {"zone_id": "zone-002", "name": "霧港"})
        finally:
            tools.close()
        self.assertFalse(result.get("isError"), result)
        self.assertEqual(result["content"][0]["text"].split("\n\n```json", 1)[0], "\n".join(quoted[0]))

    def test_no_file_of_the_skill_holds_a_raw_invisible_character(self):
        problems = []
        for path in skill_files():
            text = path.read_bytes().decode("utf-8").replace("\r\n", "\n")    # a checkout may end lines with CRLF
            problems += character_problems(path.relative_to(REPO).as_posix(), text)  # a lone CR is still refused
        self.assertEqual(problems, [])

    def test_an_invisible_character_is_caught(self):
        for code in (0x200B, 0x202E, 0x00A0, 0x3164, 0xFE0F, 0x2028, 0x0007, 0x000D):
            with self.subTest(code=hex(code)):
                self.assertEqual(character_problems("x.md", "a" + chr(code) + "b"), [f"x.md:1: U+{code:04X}"])
        self.assertEqual(character_problems("x.md", "霧堰\t" + chr(0x3000) + "燈 籠\n"), [])

    def test_new_zone_writes_a_zone_that_validates_and_never_overwrites(self):
        script = SKILL / "scripts" / "new_zone.py"
        env = {**os.environ, "PYTHONDONTWRITEBYTECODE": "1"}

        def run(*args):
            done = subprocess.run([sys.executable, str(script), *args], capture_output=True, text=True,
                                  encoding="utf-8", env=env, timeout=300)
            return done.returncode, done.stdout, done.stderr

        with tempfile.TemporaryDirectory(prefix="seed-skill-") as tmp:
            pack = Path(tmp) / "pack"
            code, out, err = run("--pack", str(pack), "--zone-id", "zone-002", "--name", "霧港")
            self.assertEqual(code, 0, out + err)
            self.assertIn("matches the Seed formats", out)
            self.assertIn("zone_002_intro_done", out)
            self.assertTrue((pack / "world-pack.yaml").is_file())
            for rel in ("README.md", "environment.yaml", "npcs/npc-zone-002-keeper.md", "quests/q-zone-002-intro.md"):
                self.assertTrue((pack / "zones" / "zone-002" / rel).is_file(), rel)
            before = (pack / "zones" / "zone-002" / "README.md").read_bytes()
            code, out, err = run("--pack", str(pack), "--zone-id", "zone-002", "--name", "別的名字")
            self.assertEqual(code, 2)
            self.assertIn("already exists; nothing was written", err)
            self.assertEqual((pack / "zones" / "zone-002" / "README.md").read_bytes(), before)
            code, out, err = run("--pack", str(pack), "--zone-id", "zone-003", "--name", "鹽灘")
            self.assertEqual(code, 0, out + err)
            self.assertIn("kept the pack's own world-pack.yaml", out)
            fresh = Path(tmp) / "fresh"
            code, out, err = run("--pack", str(fresh), "--zone-id", "Zone_4", "--name", "x")
            self.assertEqual(code, 2)
            self.assertIn("zone_id must match", err)
            self.assertFalse(fresh.exists())

    @staticmethod
    def link_directory(target: Path, link: Path) -> None:
        """A symbolic link, or on Windows a junction: one no is_link() check of the old kind ever saw."""
        if os.name == "nt":
            subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=True)
        else:
            os.symlink(target, link, target_is_directory=True)

    def test_new_zone_never_writes_through_a_link_or_junction(self):
        script = SKILL / "scripts" / "new_zone.py"
        with tempfile.TemporaryDirectory(prefix="seed-skill-") as tmp:
            pack, outside = Path(tmp) / "pack", Path(tmp) / "outside"
            pack.mkdir()
            outside.mkdir()
            self.link_directory(outside, pack / "zones")
            done = subprocess.run([sys.executable, str(script), "--pack", str(pack), "--zone-id", "zone-002", "--name",
                                   "霧港"], capture_output=True, text=True, encoding="utf-8", timeout=300,
                                  env={**os.environ, "PYTHONDONTWRITEBYTECODE": "1"})
            self.assertEqual(done.returncode, 2, done.stdout + done.stderr)
            self.assertIn("nothing was written", done.stderr)
            self.assertEqual(list(outside.iterdir()), [])
            self.assertEqual(sorted(p.name for p in pack.iterdir()), ["zones"])

    def test_new_zone_writes_nothing_elsewhere_when_zones_is_replaced_while_it_runs(self):
        """`zones` is swapped for a link to a directory outside the pack right after the zone directory was made: every
        file after that is refused, none lands outside."""
        import importlib.util
        from theseed.fs import SaveRoot
        spec = importlib.util.spec_from_file_location("new_zone_under_test", SKILL / "scripts" / "new_zone.py")
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        real = SaveRoot.mkdir
        with tempfile.TemporaryDirectory(prefix="seed-skill-") as tmp:
            pack, outside = Path(tmp) / "pack", Path(tmp) / "outside"
            outside.mkdir()

            def then_swapped(save, rel):
                real(save, rel)
                (pack / "zones").rename(pack / "zones-made")
                self.link_directory(outside, pack / "zones")
            with mock.patch.object(SaveRoot, "mkdir", then_swapped):
                code = module.main(["--pack", str(pack), "--zone-id", "zone-002", "--name", "霧港"])
            self.assertEqual(code, 2)
            self.assertEqual(list(outside.iterdir()), [])
            self.assertEqual(list((pack / "zones-made" / "zone-002").iterdir()), [])


if __name__ == "__main__":
    unittest.main()
