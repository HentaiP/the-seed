#!/usr/bin/env python3
"""Capture the fixtures of `run_compat.py` from a checkout of main (not this tree): its example pack is copied to
`main/mistweir` (and, with `cases.INVALID_EDITS`, to `main/mistweir-invalid`), every case of `cases.CASES` is run with
that checkout's entry points (a play against the scripted model of `scripted_model.py`, on 127.0.0.1; the capture
stops when main asks it otherwise than its replies were written for), and what each printed is written to
`main/<case>.stdout`, `.stderr` and `.exit`; the commit the checkout is at goes to `main/SOURCE`. Run it only to capture
main again (a new main), never to make this tree pass: what changed on purpose is listed in EXCEPTIONS.md instead.

    git worktree add --detach /tmp/seed-main origin/main
    python tests/compat/capture_main.py /tmp/seed-main
"""

from __future__ import annotations

import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import cases  # noqa: E402


def main() -> int:
    if len(sys.argv) != 2:
        print(__doc__, file=sys.stderr)
        return 2
    checkout = Path(sys.argv[1]).resolve()
    if (checkout / "tests" / "compat").exists():
        print("capture_main.py: that checkout already has tests/compat: capture from main, not from this branch",
              file=sys.stderr)
        return 2
    commit = subprocess.run(["git", "-C", str(checkout), "rev-parse", "HEAD"], capture_output=True, text=True,
                            check=True).stdout.strip()
    root = cases.FIXTURES
    with tempfile.TemporaryDirectory(dir=root.parent, prefix="seed-capture-") as tmp:
        staged = Path(tmp) / "main"
        capture(checkout, commit, staged)
        # The v1 converter is a separate baseline, not an output of these cases.
        converter = root / "nexus_convert.py.txt"
        if converter.exists():
            shutil.copy2(converter, staged / converter.name)
        previous = Path(tmp) / "previous"
        if root.exists():
            root.rename(previous)
        try:
            staged.rename(root)
        except BaseException:
            if previous.exists():
                previous.rename(root)
            raise
    print(f"captured {len(cases.CASES)} cases from {commit}")
    return 0


def capture(checkout: Path, commit: str, staged: Path) -> None:
    pack, invalid = staged / cases.PACK.name, staged / cases.INVALID.name
    shutil.copytree(checkout / "kernel" / "runtime" / "examples" / "mistweir", pack,
                    ignore=shutil.ignore_patterns("__pycache__"))
    shutil.copytree(pack, invalid)
    for name, old, new in cases.INVALID_EDITS:
        path = invalid / name
        text = path.read_bytes().decode("utf-8")
        if text.count(old) != 1:
            raise SystemExit(f"capture_main.py: {name}: the edit's text is not there exactly once")
        path.write_bytes(text.replace(old, new).encode("utf-8"))
    (staged / "SOURCE").write_text(f"{commit}\n", encoding="utf-8")
    for case in cases.CASES:
        with tempfile.TemporaryDirectory(prefix="seed-compat-") as tmp:
            out, err, code = cases.run(checkout, case, dict(cases.places_in(Path(tmp)), pack=pack, invalid=invalid))
        (staged / f"{case.name}.stdout").write_bytes(out)
        (staged / f"{case.name}.stderr").write_bytes(err)
        (staged / f"{case.name}.exit").write_text(f"{code}\n", encoding="utf-8")
        print(f"captured {case.name} (exit {code})")


if __name__ == "__main__":
    sys.exit(main())
