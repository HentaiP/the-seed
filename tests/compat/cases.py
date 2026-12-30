"""The cases the legacy command line is held to, shared by `capture_main.py` and `run_compat.py`.

Each case runs an entry point that exists on main (`kernel/runtime/seed_runtime.py`, `scripts/nexus_convert.py`) with the
same arguments against the same input: `main/mistweir`, a copy of main's example pack, and `main/mistweir-invalid`, that
copy with INVALID_EDITS applied. A case runs in an empty directory of its own, with no SEED_* variable and no proxy
variable in the environment and stdin closed; what it prints has the paths of its places written back as placeholders
({pack}, {invalid}, {empty}, {cwd}, {checkout}, {script}, {base}, and {stdlib} for the interpreter's standard library,
which a traceback names), path separators as `/` on those lines, and line ends as LF, so the output of one machine
compares with another's byte for byte.

A play case gives the command a `--script` of actions ({script}, written for the run) and a model: the scripted model
of `scripted_model.py` on 127.0.0.1 ({base}), which answers the planner's and the writer's requests with the case's
replies, in order, so main and this tree play the same turns; no request leaves the machine. When the model is asked
otherwise than scripted (a request past its replies, a reply never asked for), the run raises AskedOtherwise.
"""

from __future__ import annotations

import contextlib
import os
import subprocess
import sys
import sysconfig
from dataclasses import dataclass, replace
from pathlib import Path

from scripted_model import ScriptedModel

HERE = Path(__file__).resolve().parent
FIXTURES = HERE / "main"
PACK = FIXTURES / "mistweir"
INVALID = FIXTURES / "mistweir-invalid"

#: How `main/mistweir-invalid` is made from `main/mistweir`: (file, text, replacement), each text found exactly once.
INVALID_EDITS = (
    ("zones/zone-001/environment.yaml", 'zone_id: "zone-001"\n', "zone_id: 42\n"),
    ("zones/zone-001/environment.yaml", '  primary_notes: ["lamp_oil", "river_silt", "wet_reeds"]\n', ""),
)


@dataclass(frozen=True)
class Case:
    name: str
    args: tuple[str, ...]              # the entry point (relative to a checkout), then its arguments, with placeholders
    exceptions: tuple[str, ...] = ()   # the ids of EXCEPTIONS.md that apply to it
    says: str = ""                     # for a command this tree refuses at start: the last line of its standard error
    script: tuple[str, ...] = ()       # a play: the lines of its --script ({script})
    replies: tuple[tuple[str, tuple], ...] = ()     # a play: the replies of its model ({base}), by response format
    #: a play this tree asks more for than main did, for an exception of its own: (format, how many replies before it, reply)
    asked_now: tuple[tuple[str, int, dict], ...] = ()

    def of_this_tree(self) -> "Case":
        """The case with the replies this tree asks for (`asked_now`), where main asked for `replies`."""
        replies = {name: list(given) for name, given in self.replies}
        for name, before, reply in self.asked_now:
            replies[name].insert(before, reply)
        return replace(self, replies=tuple((name, tuple(given)) for name, given in replies.items()), asked_now=())


class AskedOtherwise(Exception):
    """A play's scripted model was asked otherwise than its replies were written for (the message says how)."""


EDWIN, RUI = "艾德溫", "小芮"


def _plan(intent: str, beat: str, on_stage=(), flags=(), progress="推進劇情") -> dict:
    return {"player_intent": intent, "beat": beat, "progress": progress, "on_stage": list(on_stage),
            "set_flags": list(flags)}


def _turn(narration: str, present=(), dialogue=(), choices=("繼續觀察", "離開這裡"), flags=None) -> dict:
    turn = {"narration": narration, "present": list(present),
            "dialogue": [{"speaker": speaker, "line": line} for speaker, line in dialogue], "choices": list(choices)}
    return turn if flags is None else {**turn, "set_flags": list(flags)}


#: A play with the planner: every command, a flag set, a plan the gatekeeper refuses, a writer retried for its shape,
#: names given by alias, a writer that proposes a flag, a turn the model service fails twice and one it fails once.
PLAY = (
    "/time", "/npcs", "/quests", "/flags", "/help", "/wait abc", "", "  /wait 20  ",
    "我帶著燈油到蘆葦淺灘，把熄掉的燈籠重新點亮。", "/flags", "/npcs",
    "我拔刀砍向淺灘的水面。",
    "/look",
    "我向擺渡人打招呼。",
    "我請燈守把塔頂的燈點亮。",
    "我等水獸上岸。",
    "我再等一會兒。",
    "/wait 60", "/time", "/quit", "這一行在 /quit 之後，不會被讀到。",
)
PLAY_REPLIES = (
    ("turn_plan", (
        _plan("四處看看", "晨霧裡的堰堤", [EDWIN]),
        _plan("點亮淺灘的燈籠", "燈籠重新亮起", [], ["mw_shallows_relit"]),
        _plan("砍水面", "擊殺水獸", [], ["mw_beast_slain"]),       # not now: refused, on main the turn void (PLAY_ASKED_NOW)
        _plan("觀察", "停下來看", [EDWIN]),
        _plan("打招呼", "擺渡人回應", ["擺渡人"]),                             # an alias
        _plan("請燈守點燈", "燈守爬上塔", [EDWIN]),
        503, 503,                                                              # both attempts fail
        503, _plan("再等一會兒", "霧更濃了", [EDWIN], progress="日常互動"),      # the second attempt answers
    )),
    ("turn", (
        _turn("霧貼著水面，堰堤上的燈籠剛熄。燈守塔下有人在擦燈罩。", [EDWIN], [(EDWIN, "燈油還夠三晚。")],
              ("問燈守淺灘的事", "去蘆葦淺灘看看")),
        _turn("你把燈芯撥正，火光在蘆葦間一盞接一盞亮起。", [], [], ("回村裡", "沿淺灘再走一段")),
        _turn("只有一個選項", [EDWIN], [], ("只有一個",)),                       # one choice: retried
        _turn("你停下腳步，聽見燈罩上的水珠一滴滴落下。", [EDWIN], [(EDWIN, "「別站在風口。」")]),
        _turn("擺渡人把篙插進泥裡，朝你揮手。", [RUI], [("Rui", "你就是點燈的人？")], ("上船", "問她水獸的事")),
        _turn("燈守點亮了大燈籠。", [EDWIN], [(EDWIN, "好。")], flags=["mw_beast_driven_off"]),   # refused
        _turn("霧從堰堤上漫過來，燈守塔的大燈籠還沒點。", [EDWIN], [(EDWIN, "再等一刻。")], ("留在塔下", "回村裡")),
    )),
)
#: What this tree asks for besides (`refused-plan-flag-planned-again`): the refused flag is planned again, and that plan
#: brings someone who may not appear, so the turn goes on with the first one, without its flag. Then the writer brings them
#: too, both times it is asked (`refused-cast-asked-again`), so the turn is void here as it was on main and everything after
#: it is the same.
PLAY_ASKED_NOW = (("turn_plan", 3, _plan("砍水面", "擺渡人在水裡攔住你", ["霧裡的人"])),
                  ("turn", 2, _turn("水面裂開，霧裡有人攔住你。", ["霧裡的人"])),
                  ("turn", 3, _turn("水面裂開，霧裡有人攔住你。", ["霧裡的人"])))
#: A play without the planner (`--no-plan --minutes-per-turn 7 --seed 3`): the writer's flags set, refused for the
#: hour or for being left out, a reply retried for magic in a world without it and one for repeating the last turn.
PLAY_NO_PLAN = (
    "/time", "/wait 21",
    "我帶著燈油到蘆葦淺灘，把熄掉的燈籠重新點亮。", "/flags",
    "我向擺渡人打招呼。",
    "我拔刀砍向淺灘的水面。",
    "我四處走走。",
    "我看著河霧。",
    "/look", "/wait 30", "/time", "/npcs",
)
_FOG = "河霧慢慢爬上堰堤，燈籠一盞盞亮著。"
PLAY_NO_PLAN_REPLIES = (
    ("turn", (
        _turn("霧貼著水面。", [EDWIN], [(EDWIN, "燈油還夠三晚。")], ("問燈守", "去淺灘"), flags=[]),
        _turn("你把燈芯撥正，火光一盞接一盞亮起。", [], [], ("回村裡", "再走一段"), flags=["mw_shallows_relit"]),
        _turn("擺渡人朝你揮手。", ["擺渡人"], [(RUI, "你就是點燈的人？")], ("上船", "問水獸"), flags=[]),
        _turn("你砍向水面，什麼也沒砍中。", [], [], ("收刀", "再砍"), flags=["mw_beast_slain"]),   # not now
        _turn("你沿著堰堤走。", [EDWIN], [], ("回塔下", "去淺灘")),                          # set_flags left out
        _turn("你施展魔法驅散了霧。", [], [], ("看河", "回村"), flags=[]),                     # magic: retried
        _turn(_FOG, [], [], ("看河", "回村"), flags=[]),
        _turn(_FOG, [], [], ("看河", "回村"), flags=[]),                                        # repeated: retried
        _turn("你停下來，聽見遠處有水聲。", [EDWIN], [(EDWIN, "別靠近水邊。")], flags=[]),
    )),
)


RUNTIME = "kernel/runtime/seed_runtime.py"
ZONE = "{pack}/zones/zone-001"
AS_JSON = ("author-text-as-json",)
DRY_RUN = (*AS_JSON, "narration-rules-rewritten", "time-said-in-words")   # a dry run prints whole requests
USAGE_ERROR = "seed_runtime.py: error: "
NOT_NEGATIVE = "must be a whole number that is not negative"
CASES = (
    Case("dry_run", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run"), DRY_RUN),
    Case("dry_run_no_plan", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--no-plan"), DRY_RUN),
    Case("dry_run_options", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--start-minute", "47",
                             "--minutes-per-turn", "7", "--seed", "3"), DRY_RUN),
    Case("dry_run_late_no_plan", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--start-minute", "1000",
                                  "--seed", "11", "--no-plan"), DRY_RUN),
    Case("audit", (RUNTIME, "--audit", "{pack}")),
    Case("audit_strict", (RUNTIME, "--audit", "{pack}", "--strict")),
    Case("audit_no_zone", (RUNTIME, "--audit", "{empty}")),
    Case("audit_no_zone_strict", (RUNTIME, "--audit", "{empty}", "--strict")),
    Case("invalid_zone", (RUNTIME, "--zone", "{invalid}/zones/zone-001", "--pack-root", "{invalid}", "--dry-run")),
    Case("invalid_audit", (RUNTIME, "--audit", "{invalid}")),
    Case("invalid_audit_strict", (RUNTIME, "--audit", "{invalid}", "--strict")),
    Case("missing_zone", (RUNTIME, "--zone", "{empty}/zones/zone-001", "--pack-root", "{empty}", "--dry-run")),
    Case("negative_start_minute", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--start-minute", "-5"),
         ("negative-start-minute",), says=f"{USAGE_ERROR}argument --start-minute: {NOT_NEGATIVE}"),
    Case("negative_minutes_per_turn", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--minutes-per-turn",
                                       "-5"),
         ("negative-minutes-per-turn",), says=f"{USAGE_ERROR}argument --minutes-per-turn: {NOT_NEGATIVE}"),
    Case("temperature_not_finite", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--temperature", "nan"),
         ("finite-temperature",), says=f"{USAGE_ERROR}argument --temperature: must be a finite number"),
    Case("extra_body_not_json", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--extra-body", "broken"),
         ("extra-body-checked-at-start",),
         says=f"{USAGE_ERROR}--extra-body: not valid JSON (Expecting value: line 1 column 1 (char 0))"),
    Case("extra_body_request_field", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--extra-body",
                                      '{{"model": "other"}}'),       # braces doubled: the arguments are formatted
         ("extra-body-checked-at-start",),
         says=f"{USAGE_ERROR}--extra-body: may not set model (the client sets these request fields itself; use the "
              "dedicated option)"),
    Case("base_url_with_credentials", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--base-url",
                                       "http://user:secret@127.0.0.1:9/v1", "--model", "compat"),
         ("base-url-checked-at-start",),
         says=f"{USAGE_ERROR}base URL may not carry user:password@ credentials or a #fragment (the value is not echoed)"),
    Case("no_text_model", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}"), ("no-text-model",),
         says="seed_runtime.py: --base-url and --model are required to play; --dry-run shows the prompts"),
    Case("unreadable_script", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--script", "{empty}/no-actions.txt",
                               "--base-url", "http://127.0.0.1:9/v1", "--model", "compat"),
         ("unreadable-script",), says="seed_runtime.py: --script cannot be read (No such file or directory)"),
    Case("no_command", (RUNTIME,), ("usage-lists-new-options",)),
    Case("help", (RUNTIME, "--help"), ("usage-lists-new-options",)),
    Case("play", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--script", "{script}", "--base-url", "{base}",
                  "--model", "compat"), ("service-failure-said-as-such", "refused-plan-flag-planned-again",
                                                        "refused-cast-asked-again", "nobody-named-before-they-appear"),
         script=PLAY, replies=PLAY_REPLIES, asked_now=PLAY_ASKED_NOW),
    Case("play_no_plan", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--script", "{script}", "--base-url", "{base}",
                          "--model", "compat", "--no-plan", "--minutes-per-turn", "7", "--seed", "3"),
         ("refused-text-not-quoted",), script=PLAY_NO_PLAN, replies=PLAY_NO_PLAN_REPLIES),
    Case("nexus_test", ("scripts/nexus_convert.py", "--test")),
    Case("nexus_demo", ("scripts/nexus_convert.py", "--demo")),
)


def places_in(tmp: Path) -> dict[str, Path]:
    """The places of one case run in the temporary directory `tmp`: the packs, a new empty directory and a new working
    directory below `tmp`, and the standard library of the interpreter that runs the cases."""
    places = {"pack": PACK, "invalid": INVALID, "empty": tmp / "empty", "cwd": tmp / "cwd", "script": tmp / "actions.txt",
              "stdlib": Path(sysconfig.get_paths()["stdlib"])}
    places["empty"].mkdir()
    places["cwd"].mkdir()
    return places


def normalized(data: bytes, places: dict[str, Path]) -> bytes:
    """`data` with LF line ends and every place's path written as its placeholder (longest path first), separators `/`
    on the lines that hold one."""
    text = data.decode("utf-8", "surrogateescape").replace("\r\n", "\n")
    for name, path in sorted(places.items(), key=lambda item: -len(str(item[1]))):
        text = text.replace(str(path), "{" + name + "}")
    lines = [line.replace("\\", "/") if any("{" + name + "}" in line for name in places) else line
             for line in text.split("\n")]
    return "\n".join(lines).encode("utf-8", "surrogateescape")


PROXY_VARIABLES = ("http_proxy", "https_proxy", "all_proxy", "no_proxy")


def run(checkout: Path, case: Case, places: dict[str, Path]) -> tuple[bytes, bytes, int]:
    """(stdout, stderr, exit status) of `case` run with the entry point of `checkout`: its placeholders filled from
    `places` (which must name an empty working directory as `cwd`, and where a play's script is written as `script`),
    no SEED_* or proxy variable, no colour, stdin closed; a play against its scripted model on 127.0.0.1, which must
    be asked exactly for its replies (AskedOtherwise when it is not)."""
    if case.script:
        places["script"].write_bytes("".join(line + "\n" for line in case.script).encode("utf-8"))
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("SEED_") and k.lower() not in PROXY_VARIABLES
           and k not in ("FORCE_COLOR", "PYTHON_COLORS", "PYTHONWARNINGS")}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1", NO_COLOR="1")
    model = ScriptedModel({name: list(replies) for name, replies in case.replies}) if case.replies else None
    with model or contextlib.nullcontext():
        every = {**places, "checkout": checkout, **({"base": model.base_url} if model else {})}
        filled = [arg.format(**{name: str(path) for name, path in every.items()}) for arg in case.args]
        command = [sys.executable, "-B", str(checkout / filled[0]), *filled[1:]]
        done = subprocess.run(command, capture_output=True, cwd=places["cwd"], env=env, stdin=subprocess.DEVNULL,
                              timeout=300)
    if model and model.problems():
        raise AskedOtherwise(f"the model was asked otherwise than scripted (exit {done.returncode}): "
                             + "; ".join(model.problems()))
    return normalized(done.stdout, every), normalized(done.stderr, every), done.returncode
