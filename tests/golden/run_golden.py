#!/usr/bin/env python3
"""Golden turns for the mistweir example (no network, no model).

Every scenario of `scenarios.py` is run with scripted models and compared, field by field, with its fixture in
`mistweir/<scenario>.json`: what the engine decided each turn, every request it sent to the planner and the writer, and
the world and session state after the turn; for the boundary probe, every request, verdict and the reports; for the
memory scenarios (`memory_*`), also the world snapshot of every turn, the consolidations and what each NPC's memory
files hold. The scenarios without memory are the engine with memory off: their fixtures predate memory and must not
change.

    python tests/golden/run_golden.py            # compare; exit 1 and a short field-level diff on any difference
    python tests/golden/run_golden.py --update   # rewrite the fixtures (only for an intended change of behaviour)

A change of engine behaviour has to update the fixtures in the same commit and say why.
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.dont_write_bytecode = True

HERE = Path(__file__).resolve().parent
if str(HERE) not in sys.path:
    sys.path.insert(0, str(HERE))

import adapter  # noqa: E402
import scenarios  # noqa: E402

FIXTURES = HERE / "mistweir"
SHOWN_DIFFERENCES = 12
SHOWN_CHARS = 160


def encode(data) -> str:
    """The fixture text: sorted keys, one space of indentation, CJK as it is, a final line break."""
    return json.dumps(data, ensure_ascii=False, sort_keys=True, indent=1) + "\n"


def short(value) -> str:
    text = json.dumps(value, ensure_ascii=False, sort_keys=True)
    return text if len(text) <= SHOWN_CHARS else text[:SHOWN_CHARS] + "…"


def differences(expected, actual, path: str = "$"):
    """(path, expected, actual) for every place the two JSON values differ, depth first."""
    if isinstance(expected, dict) and isinstance(actual, dict):
        for key in sorted(set(expected) | set(actual)):
            if key not in actual:
                yield f"{path}.{key}", expected[key], "<missing>"
            elif key not in expected:
                yield f"{path}.{key}", "<missing>", actual[key]
            else:
                yield from differences(expected[key], actual[key], f"{path}.{key}")
    elif isinstance(expected, list) and isinstance(actual, list):
        for index in range(max(len(expected), len(actual))):
            if index >= len(actual):
                yield f"{path}[{index}]", expected[index], "<missing>"
            elif index >= len(expected):
                yield f"{path}[{index}]", "<missing>", actual[index]
            else:
                yield from differences(expected[index], actual[index], f"{path}[{index}]")
    elif expected != actual or type(expected) is not type(actual):
        yield path, expected, actual


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Golden turns for the mistweir example")
    parser.add_argument("--update", action="store_true", help="rewrite the fixtures from the current engine")
    parser.add_argument("scenario", nargs="*", help="only these scenarios (default: all)")
    args = parser.parse_args(argv)
    names = args.scenario or list(scenarios.SCENARIOS)
    unknown = [n for n in names if n not in scenarios.SCENARIOS]
    if unknown:
        parser.error(f"unknown scenario(s) {unknown}; known: {list(scenarios.SCENARIOS)}")
    print(f"golden: engine reached through {adapter.DRIVES}")
    failed = 0
    for name in names:
        actual = json.loads(encode(scenarios.SCENARIOS[name]()))        # exactly what a fixture can hold
        fixture = FIXTURES / f"{name}.json"
        if args.update:
            fixture.parent.mkdir(parents=True, exist_ok=True)
            fixture.write_text(encode(actual), encoding="utf-8")
            print(f"  wrote {fixture.relative_to(HERE.parent.parent).as_posix()}")
            continue
        if not fixture.is_file():
            print(f"✗ {name}: no fixture {fixture.name} (run with --update to record it)")
            failed += 1
            continue
        expected = json.loads(fixture.read_text(encoding="utf-8"))
        found = list(differences(expected, actual))
        if not found and fixture.read_text(encoding="utf-8") == encode(actual):
            print(f"✓ {name}")
            continue
        failed += 1
        print(f"✗ {name}: {len(found)} field(s) differ" if found else f"✗ {name}: same values, different encoding")
        for path, want, got in found[:SHOWN_DIFFERENCES]:
            print(f"    {path}\n      expected {short(want)}\n      actual   {short(got)}")
        if len(found) > SHOWN_DIFFERENCES:
            print(f"    … and {len(found) - SHOWN_DIFFERENCES} more")
    if not args.update:
        print(f"golden: {len(names) - failed} of {len(names)} scenarios identical")
    return 1 if failed else 0


if __name__ == "__main__":
    from theseed.cli.streams import utf8_output      # the check marks print on any code page
    utf8_output()
    sys.exit(main())
