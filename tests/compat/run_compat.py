#!/usr/bin/env python3
"""The legacy command line against what main printed: every case of `cases.CASES` is run with this tree's entry points
and compared with its fixture in `main/` (captured from main by `capture_main.py`) byte for byte: standard output,
standard error and the exit status. A case may name exceptions of EXCEPTIONS.md, deliberate changes with a reason each;
an exception is a rule applied to what main printed (or a check of what this tree prints instead), and one that no
longer changes anything fails too, so the list cannot go stale.

    python tests/compat/run_compat.py            # exit 1, and the first difference of each case, when one differs
"""

from __future__ import annotations

import re
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[1]
sys.dont_write_bytecode = True
for _src in sorted((REPO / "sdk" / "python").glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cases  # noqa: E402
from theseed.core.text import dump_json  # noqa: E402

TITLE_RE = re.compile(r"你是開源虛擬世界「(.+)」的文字潛行 GM。")
OPENING = "【開場（區域作者撰寫）】"
PLACES = "【本區地點】"
FLAGS = "【目前可成立的旗標（名稱：條件）】"
NEEDED = "（需要在場："
OPTION_RE = re.compile(r"(?<![\w-])--[a-z][a-z-]*")


class Different(Exception):
    """What this tree printed is not what the case expects (the message says where)."""


def _flag_line(line: str) -> str:
    suffix = ""
    if line.endswith("）") and NEEDED in line:
        line, _, names = line.rpartition(NEEDED)
        suffix = NEEDED + dump_json(names[:-1].split("、")) + "）"
    flag, colon, trigger = line.partition("：")
    return (f"{flag}：{dump_json(trigger)}" if colon else flag) + suffix


def author_text_as_json(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, with every author text in a request written as the JSON value the engine writes it as: the
    world name in the system rules, the opening line, the place names, each settable flag's trigger text and the names
    it needs on stage."""
    out, err, code = expected
    lines, mode, changed = [], None, 0
    for line in out.decode("utf-8").split("\n"):
        title = TITLE_RE.fullmatch(line)
        if title:
            lines.append(f"你是開源虛擬世界 {dump_json(title.group(1))} 的文字潛行 GM。")
            changed += 1
            continue
        if mode == "opening":
            lines.append(dump_json(line))
            mode, changed = None, changed + 1
            continue
        if mode == "places":
            lines.append(dump_json(line.split("、")))
            mode, changed = None, changed + 1
            continue
        if mode == "flags":
            if line.startswith("【") or line.startswith("====="):
                mode = None
            elif line != "（無）":
                new = _flag_line(line)
                changed += new != line
                lines.append(new)
                continue
        mode = {OPENING: "opening", PLACES: "places", FLAGS: "flags"}.get(line, mode)
        lines.append(line)
    if not changed:
        raise Different("author-text-as-json changes nothing of what main printed: the exception is stale")
    return "\n".join(lines).encode("utf-8"), err, code


def negative_start_minute(expected, actual) -> None:
    """Refused as a usage error (exit 2, nothing on standard output) where main printed a state of a minute before the
    clock starts."""
    out, err, code = actual
    lines = err.decode("utf-8").rstrip("\n").split("\n")
    if expected[2] != 0 or not expected[0]:
        raise Different("main no longer printed a state for a negative minute: the exception is stale")
    if (code, out) != (2, b"") or not lines[0].startswith("usage: seed_runtime.py") or lines[-1] != (
            "seed_runtime.py: error: argument --start-minute: must be a whole number that is not negative"):
        raise Different(f"a negative --start-minute: exit {code}, {err[-160:]!r}")


def no_text_model(expected, actual) -> None:
    """One line and exit 2 before anything is printed, where main printed its banner and ended with a traceback."""
    if expected[2] != 1 or b"Traceback" not in expected[1]:
        raise Different("main no longer ended without a model in a traceback: the exception is stale")
    wanted = (b"", b"seed_runtime.py: --base-url and --model are required to play; --dry-run shows the prompts\n", 2)
    if actual != wanted:
        raise Different(f"playing without a text model: exit {actual[2]}, {actual[1][-160:]!r}")


def usage_lists_new_options(expected, actual) -> None:
    """The usage and the help list the options added since and describe the ones main had; every option main had is
    still there, the exit status is main's, and the line after the usage (an error) is main's."""
    for stream in (0, 1):
        missing = set(OPTION_RE.findall(expected[stream].decode("utf-8"))) - set(
            OPTION_RE.findall(actual[stream].decode("utf-8")))
        if missing:
            raise Different(f"options of main missing from the usage: {sorted(missing)}")
    if actual[2] != expected[2]:
        raise Different(f"exit {actual[2]}, main {expected[2]}")
    last = [stream.rstrip(b"\n").rsplit(b"\n", 1)[-1] for stream in (expected[1], actual[1])]
    if expected[1] and last[0] != last[1]:
        raise Different(f"the last line: {last[1]!r}, main {last[0]!r}")
    if expected == actual:
        raise Different("the usage is what main printed: the exception is stale")


TRANSFORMS = {"author-text-as-json": author_text_as_json}
CHECKS = {"negative-start-minute": negative_start_minute, "no-text-model": no_text_model,
          "usage-lists-new-options": usage_lists_new_options}


def listed_exceptions() -> set[str]:
    """The ids EXCEPTIONS.md lists: every line that starts with a dash, the id in backquotes, a colon and the reason."""
    text = (HERE / "EXCEPTIONS.md").read_text(encoding="utf-8")
    return set(re.findall(r"(?m)^- `([a-z-]+)`: \S", text))


def first_difference(expected: bytes, actual: bytes) -> str:
    a, b = expected.decode("utf-8", "replace").split("\n"), actual.decode("utf-8", "replace").split("\n")
    for number, (x, y) in enumerate(zip(a, b), 1):
        if x != y:
            return f"line {number}: main {x[:120]!r}, now {y[:120]!r}"
    return f"main has {len(a)} lines, now {len(b)}"


def compare(case: cases.Case, places: dict) -> None:
    name = case.name
    expected = ((cases.FIXTURES / f"{name}.stdout").read_bytes(), (cases.FIXTURES / f"{name}.stderr").read_bytes(),
                int((cases.FIXTURES / f"{name}.exit").read_text(encoding="utf-8")))
    actual = cases.run(REPO, case, places)
    checks = [CHECKS[e] for e in case.exceptions if e in CHECKS]
    for exception in case.exceptions:
        if exception in TRANSFORMS:
            expected = TRANSFORMS[exception](expected)
    if checks:
        for check in checks:
            check(expected, actual)
        return
    for label, index in (("standard output", 0), ("standard error", 1)):
        if expected[index] != actual[index]:
            raise Different(f"{label}: {first_difference(expected[index], actual[index])}")
    if expected[2] != actual[2]:
        raise Different(f"exit {actual[2]}, main {expected[2]}")


def main() -> int:
    used = {e for case in cases.CASES for e in case.exceptions}
    listed, known = listed_exceptions(), set(TRANSFORMS) | set(CHECKS)
    if not (used == listed == known):
        print(f"compat: EXCEPTIONS.md lists {sorted(listed)}, the cases use {sorted(used)}, the runner knows "
              f"{sorted(known)}: they must be the same", file=sys.stderr)
        return 1
    failed = 0
    for case in cases.CASES:
        with tempfile.TemporaryDirectory(prefix="seed-compat-") as tmp:
            places = {"pack": cases.PACK, "invalid": cases.INVALID, "empty": Path(tmp) / "empty",
                      "cwd": Path(tmp) / "cwd"}
            places["empty"].mkdir()
            places["cwd"].mkdir()
            try:
                compare(case, places)
            except Different as difference:
                failed += 1
                print(f"✗ {case.name}: {difference}")
                continue
        print(f"✓ {case.name}" + (f" ({', '.join(case.exceptions)})" if case.exceptions else ""))
    excepted = sum(1 for case in cases.CASES if case.exceptions)
    print(f"compat: {len(cases.CASES) - failed} of {len(cases.CASES)} cases as main printed them "
          f"({excepted} with a documented exception; main {cases.FIXTURES.joinpath('SOURCE').read_text().strip()[:12]})")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(main())
