#!/usr/bin/env python3
"""The legacy command line against what main printed: every case of `cases.CASES` is run with this tree's entry points
and compared with its fixture in `main/` (captured from main by `capture_main.py`) byte for byte: standard output,
standard error and the exit status. A case may name exceptions of EXCEPTIONS.md, deliberate changes with a reason each;
an exception is a rule applied to what main printed (or a check of what this tree prints instead), and one that no
longer changes anything fails too, so the list cannot go stale.

    python tests/compat/run_compat.py            # exit 1, and the first difference of each case, when one differs
"""

from __future__ import annotations

import os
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
from theseed.cli.streams import utf8_output  # noqa: E402

TITLE_RE = re.compile(r"你是開源虛擬世界「(.+)」的文字潛行 GM。")
RULES_NOTICE = "（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）"
SERVICE_NOTICE = "（引擎：模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變。）"
MAIN_SERVICE_NOTE_RE = re.compile(r"（模型服務錯誤：HTTP Error (\d{3}): [^）\n]*）")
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


def service_failure_said_as_such(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, with a failed call to the model service named by its kind and status (`HTTPError, HTTP 503`)
    instead of in the words of the service's status line, and a discarded turn whose last note is such a failure
    (its last attempt never reached the model) given the notice that the service could not be used instead of the one
    that the turn broke the world's rules."""
    out, err, code = expected
    lines, changed = out.decode("utf-8").split("\n"), 0
    for i, line in enumerate(lines):
        if line == RULES_NOTICE:
            end = i + 1
            while end < len(lines) and lines[end]:
                end += 1
            if end > i + 1 and MAIN_SERVICE_NOTE_RE.fullmatch(lines[end - 1]):
                lines[i], changed = SERVICE_NOTICE, changed + 1
    for i, line in enumerate(lines):
        new = MAIN_SERVICE_NOTE_RE.sub(lambda found: f"（模型服務錯誤：HTTPError, HTTP {found.group(1)}）", line)
        changed += new != line
        lines[i] = new
    if not changed:
        raise Different("service-failure-said-as-such changes nothing of what main printed: the exception is stale")
    return "\n".join(lines).encode("utf-8"), err, code


MAIN_MAGIC_NOTE_RE = re.compile(r"^（引擎退回：上一段出現了魔法描寫（.*），本世界沒有魔法）$", re.M)


def refused_text_not_quoted(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, the note of a narration written again for magic without the places it quoted."""
    out, err, code = expected
    text, changed = MAIN_MAGIC_NOTE_RE.subn("（引擎退回：上一段出現了魔法描寫，本世界沒有魔法）", out.decode("utf-8"))
    if not changed:
        raise Different("refused-text-not-quoted changes nothing of what main printed: the exception is stale")
    return text.encode("utf-8"), err, code


MAIN_PLAN_FLAG_NOTE_RE = re.compile(r"^⛔ 守門拒絕規劃（(mw_beast_slain（條件不符）)），本回合作廢$", re.M)


def refused_plan_flag_planned_again(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, where it voided a turn for a flag its planner proposed: the note that the flag cannot be
    established, the refusal of the plan made again, for which the first goes on, and that of what the writer made of it
    (`cases.PLAY_ASKED_NOW`)."""
    out, err, code = expected
    text, changed = MAIN_PLAN_FLAG_NOTE_RE.subn(
        r"（規劃提出的旗標不能成立（\1），本回合不成立任何旗標）\n⛔ 守門拒絕規劃（安排了不得登場的人物），採用前一份規劃\n"
        r"⛔ 守門拒絕（敘事者安排了不得登場的人物），本回合作廢", out.decode("utf-8"))
    if changed != 1:
        raise Different("refused-plan-flag-planned-again changes nothing of what main printed: the exception is stale")
    return text.encode("utf-8"), err, code


def refused_cast_asked_again(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What the exception above printed, with the note of the first of the two replies the writer brought someone in."""
    out, err, code = expected
    note = "⛔ 守門拒絕（敘事者安排了不得登場的人物），"
    text = out.decode("utf-8")
    if text.count(note + "本回合作廢") != 1:
        raise Different("refused-cast-asked-again changes nothing of what main printed: the exception is stale")
    return text.replace(note, f"{note}要求重寫\n{note}").encode("utf-8"), err, code


MAIN_NOT_YET_RE = re.compile(r"^- .*：—（未登場）\n", re.M)


def nobody_named_before_they_appear(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, without the lines of `/npcs` that name who does not appear yet."""
    out, err, code = expected
    text, changed = MAIN_NOT_YET_RE.subn("", out.decode("utf-8"))
    if not changed:
        raise Different("nobody-named-before-they-appear changes nothing of what main printed: the exception is stale")
    return text.encode("utf-8"), err, code


MAIN_RULE_2 = "2. 五感優先：每段敘事都要寫到溫度、腳下觸感與聲音、空氣裡的氣味。"
MAIN_RULE_4_START = "4. NPC 只說自己知道的事（knows）"
MAIN_CHOICES = "- choices：2–3 個玩家此刻能做的事"
MAIN_NARRATION = "- narration：環境與動作敘述（第二人稱，150–300 字）"
MAIN_DIALOGUE = "- dialogue：NPC 台詞，speaker 必須列在 present 裡；沒有 NPC 開口就給空陣列"
MAIN_PLANNER_END_START = "set_flags：對照【目前可成立的旗標】每一條的條件與需要在場的人物"
MAIN_PLANNER = "原則：回應玩家的具體行動；讓場面往前走（新資訊、新人物、新阻礙或代價），不要原地重複；"


def narration_rules_rewritten(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, with the writer's and the planner's rules as this tree has them: rule 2 (five senses) as
    rewritten, rules 5 and on after rule 4, the lines on narration, dialogue (with what stands under it) and choices, and the
    planner's principle line and its last, on people who speak. The new lines are read from this tree's prompts, so only main's lines are spelled out here."""
    from theseed.session.prompts import PLANNER_PROMPT, SYSTEM_RULES
    rules = SYSTEM_RULES.split("\n")
    rule_2 = next(line for line in rules if line.startswith("2. "))
    added = [line for line in rules if re.match(r"(\d+)\. ", line) and int(line.split(".")[0]) >= 5]
    choices = next(line for line in rules if line.startswith("- choices："))
    planner = next(line for line in PLANNER_PROMPT.split("\n") if line.startswith("原則："))
    narration = next(line for line in rules if line.startswith("- narration："))
    at = next(n for n, line in enumerate(rules) if line.startswith("- dialogue："))
    dialogue = rules[at:next(n for n, line in enumerate(rules) if n > at and line.startswith("- "))]
    speaking = next(line for line in PLANNER_PROMPT.split("\n") if line.startswith("人物開口的回合，"))
    out, err, code = expected
    lines, changed = [], 0
    for line in out.decode("utf-8").split("\n"):
        if line == MAIN_NARRATION:
            lines.append(narration)
        elif line == MAIN_DIALOGUE:
            lines += dialogue
        elif line.startswith(MAIN_PLANNER_END_START):
            lines += [line, speaking]
        elif line == MAIN_RULE_2:
            lines.append(rule_2)
        elif line.startswith(MAIN_RULE_4_START):
            lines += [line, *added]
        elif line == MAIN_CHOICES:
            lines.append(choices)
        elif line == MAIN_PLANNER:
            lines.append(planner)
        else:
            lines.append(line)
            continue
        changed += 1
    if not changed:
        raise Different("narration-rules-rewritten changes nothing of what main printed: the exception is stale")
    return "\n".join(lines).encode("utf-8"), err, code


MAIN_TIME_RE = re.compile(r' "時間": "第 (\d+) 輪・(.+)（([a-z_]+)）第 (\d+) 分／共 (\d+) 分",')


def time_said_in_words(expected: tuple[bytes, bytes, int]) -> tuple[bytes, bytes, int]:
    """What main printed, with the clock of the engine state (the phase's name, the minutes into it and its length) told
    in words, as this tree's requests tell it: the words are this tree's own for main's pack at the minute main said."""
    from theseed.pack.loader import load_zone
    from theseed.session.daytime import time_text
    from theseed.world.state import World
    zone = load_zone(cases.PACK, "zones/zone-001")

    def words(found) -> str:
        cycle, name, pid, into, length = found.groups()
        world = World(zone)
        before = [p.minutes for p in world.phases[:[p.id for p in world.phases].index(pid)]]
        world.minute = (int(cycle) - 1) * world.cycle_minutes() + sum(before) + int(into)
        phase, at, _ = world.phase()
        if (phase.name, at, phase.minutes) != (name, int(into), int(length)):
            raise Different(f"main's clock does not read as {found.group(0)!r}")
        return f' "時間": {dump_json(time_text(world))},'
    out, err, code = expected
    text, changed = MAIN_TIME_RE.subn(words, out.decode("utf-8"))
    if not changed:
        raise Different("time-said-in-words changes nothing of what main printed: the exception is stale")
    return text.encode("utf-8"), err, code


def refused_at_start(case: cases.Case, expected, actual) -> None:
    """This tree refuses the command before it starts: exit 2, nothing on standard output, and on standard error the
    case's line (`case.says`), alone, or after the usage when it is a usage error (`seed_runtime.py: error: ...`), as
    argparse prints one; where main went on with it: it printed what it was asked for (exit 0), or it ended in a
    traceback (exit 1)."""
    went_on = (expected[2] == 0 and expected[0]) or (expected[2] == 1 and b"Traceback" in expected[1])
    if not went_on or expected == actual:
        raise Different("main did not go on with it: the exception is stale")
    out, err, code = actual
    lines = err.decode("utf-8").rstrip("\n").split("\n")
    before = lines[:-1]
    if ": error: " in case.says:           # argparse's usage first: its first line, then indented ones
        before_ok = bool(before) and before[0].startswith("usage: seed_runtime.py ") and all(
            line[:1].isspace() for line in before[1:])
    else:
        before_ok = not before
    if (code, out) != (2, b"") or lines[-1] != case.says or not before_ok:
        raise Different(f"refused at start: exit {code}, {err[-200:]!r}")


def usage_lists_new_options(case: cases.Case, expected, actual) -> None:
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


TRANSFORMS = {"author-text-as-json": author_text_as_json, "service-failure-said-as-such": service_failure_said_as_such,
              "refused-text-not-quoted": refused_text_not_quoted,
              "refused-plan-flag-planned-again": refused_plan_flag_planned_again,
              "refused-cast-asked-again": refused_cast_asked_again,
              "nobody-named-before-they-appear": nobody_named_before_they_appear,
              "narration-rules-rewritten": narration_rules_rewritten, "time-said-in-words": time_said_in_words}
CHECKS = {"negative-start-minute": refused_at_start, "negative-minutes-per-turn": refused_at_start,
          "finite-temperature": refused_at_start, "extra-body-checked-at-start": refused_at_start,
          "base-url-checked-at-start": refused_at_start, "no-text-model": refused_at_start,
          "unreadable-script": refused_at_start, "usage-lists-new-options": usage_lists_new_options}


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
    try:
        actual = cases.run(REPO, case.of_this_tree(), places)
    except cases.AskedOtherwise as otherwise:      # main was asked for exactly these replies when it was captured
        raise Different(str(otherwise)) from None
    checks = [CHECKS[e] for e in case.exceptions if e in CHECKS]
    for exception in case.exceptions:
        if exception in TRANSFORMS:
            expected = TRANSFORMS[exception](expected)
    if checks:
        for check in checks:
            check(case, expected, actual)
        return
    for label, index in (("standard output", 0), ("standard error", 1)):
        if expected[index] != actual[index]:
            raise Different(f"{label}: {first_difference(expected[index], actual[index])}")
    if expected[2] != actual[2]:
        raise Different(f"exit {actual[2]}, main {expected[2]}")


def main() -> int:
    utf8_output()                       # a Windows pipe would take cp1252, which has no check mark
    used = {e for case in cases.CASES for e in case.exceptions}
    listed, known = listed_exceptions(), set(TRANSFORMS) | set(CHECKS)
    if not (used == listed == known):
        print(f"compat: EXCEPTIONS.md lists {sorted(listed)}, the cases use {sorted(used)}, the runner knows "
              f"{sorted(known)}: they must be the same", file=sys.stderr)
        return 1
    failed = 0
    for case in cases.CASES:
        with tempfile.TemporaryDirectory(prefix="seed-compat-") as tmp:
            try:
                compare(case, cases.places_in(Path(os.path.realpath(tmp))))     # the long spelling the command prints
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
