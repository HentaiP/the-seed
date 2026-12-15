"""The cases the legacy command line is held to, shared by `capture_main.py` and `run_compat.py`.

Each case runs an entry point that exists on main (`kernel/runtime/seed_runtime.py`, `scripts/nexus_convert.py`) with the
same arguments against the same input: `main/mistweir`, a copy of main's example pack, and `main/mistweir-invalid`, that
copy with INVALID_EDITS applied. A case runs in an empty directory of its own, with no SEED_* variable in the
environment and stdin closed; what it prints has the paths of its places written back as placeholders ({pack},
{invalid}, {empty}, {cwd}, {checkout}, and {stdlib} for the interpreter's standard library, which a traceback names),
path separators as `/` on those lines, and line ends as LF, so the output of one machine compares with another's byte
for byte.
"""

from __future__ import annotations

import os
import subprocess
import sys
import sysconfig
from dataclasses import dataclass
from pathlib import Path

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


RUNTIME = "kernel/runtime/seed_runtime.py"
ZONE = "{pack}/zones/zone-001"
AS_JSON = ("author-text-as-json",)
USAGE_ERROR = "seed_runtime.py: error: "
NOT_NEGATIVE = "must be a whole number that is not negative"
CASES = (
    Case("dry_run", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run"), AS_JSON),
    Case("dry_run_no_plan", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--no-plan"), AS_JSON),
    Case("dry_run_options", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--start-minute", "47",
                             "--minutes-per-turn", "7", "--seed", "3"), AS_JSON),
    Case("dry_run_late_no_plan", (RUNTIME, "--zone", ZONE, "--pack-root", "{pack}", "--dry-run", "--start-minute", "1000",
                                  "--seed", "11", "--no-plan"), AS_JSON),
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
    Case("nexus_test", ("scripts/nexus_convert.py", "--test")),
    Case("nexus_demo", ("scripts/nexus_convert.py", "--demo")),
)


def places_in(tmp: Path) -> dict[str, Path]:
    """The places of one case run in the temporary directory `tmp`: the packs, a new empty directory and a new working
    directory below `tmp`, and the standard library of the interpreter that runs the cases."""
    places = {"pack": PACK, "invalid": INVALID, "empty": tmp / "empty", "cwd": tmp / "cwd",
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


def run(checkout: Path, case: Case, places: dict[str, Path]) -> tuple[bytes, bytes, int]:
    """(stdout, stderr, exit status) of `case` run with the entry point of `checkout`: its placeholders filled from
    `places` (which must name an empty working directory as `cwd`), no SEED_* variable, no colour, stdin closed."""
    filled = [arg.format(**{name: str(path) for name, path in places.items()}) for arg in case.args]
    command = [sys.executable, "-B", str(checkout / filled[0]), *filled[1:]]
    env = {k: v for k, v in os.environ.items()
           if not k.startswith("SEED_") and k not in ("FORCE_COLOR", "PYTHON_COLORS", "PYTHONWARNINGS")}
    env.update(PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8", PYTHONUTF8="1", NO_COLOR="1")
    done = subprocess.run(command, capture_output=True, cwd=places["cwd"], env=env, stdin=subprocess.DEVNULL,
                          timeout=300)
    every = {**places, "checkout": checkout}
    return normalized(done.stdout, every), normalized(done.stderr, every), done.returncode
