"""`seed` and `seed-mcp`: the command line of the whole SDK.

    seed validate <zone> [--pack-root DIR]
    seed audit <root> [--strict]
    seed play <zone> [--pack-root DIR] [--script FILE] [--base-url URL --model NAME] [...]
    seed preview <zone> [--pack-root DIR] [--no-plan] [...]
    seed probe <zone> [--pack-root DIR] [--npc ID] [--base-url URL --model NAME] [--dry-run] [...]
    seed nexus [--test | --demo]
    seed-mcp [--root DIR]

Each subcommand runs the same code as the entry point it replaces (`seed_runtime.py`, `boundary_probe.py`,
`nexus_convert.py`, `seed_mcp.py`) and prints the same output.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import signals


def _validate(args, parser) -> int:
    from . import runtime
    return runtime.validate(args)


def _runtime(args, parser) -> int:
    from . import runtime
    return runtime.run(args, parser)


def _probe(args, parser) -> int:
    from theseed.probe import boundary
    return boundary.run(args, parser)


def _nexus(args, parser) -> int:
    from theseed.nexus import convert
    return convert.main(["--test"] if args.test else ["--demo"] if args.demo else [])


def build_parser() -> argparse.ArgumentParser:
    from theseed.probe.boundary import add_arguments as add_probe_arguments

    from . import runtime

    ap = argparse.ArgumentParser(prog="seed", description="The Seed: validate, audit and play world packs, probe NPCs, "
                                                          "convert avatars")
    commands = ap.add_subparsers(dest="command", metavar="COMMAND")
    commands.required = True

    p = commands.add_parser("validate", help="check one zone against the Seed formats",
                            description="Check one zone against the Seed formats: every error, or one line that it validates.")
    p.add_argument("zone", type=Path, help="zone directory (README.md / environment.yaml / npcs/ / quests/)")
    runtime.add_pack_root(p)
    p.set_defaults(handler=_validate, parser=p)

    p = commands.add_parser("audit", help="validate every zone below ROOT (no model)",
                            description="Validate every zone below ROOT (no model): the report of seed_runtime.py --audit.")
    p.add_argument("audit", type=Path, metavar="ROOT", help="the directory to audit; it is the trust boundary")
    p.add_argument("--strict", action="store_true", help="exit 1 if any zone fails or none is found")
    p.set_defaults(handler=_runtime, parser=p, zone=None, dry_run=False)

    p = commands.add_parser("play", help="play a zone with a model",
                            description="Play a zone: the planner, the gatekeeper and the writer, a turn per action.")
    p.add_argument("zone", type=Path, help="zone directory")
    runtime.add_pack_root(p)
    runtime.add_script(p)
    runtime.add_model_options(p)
    runtime.add_world_options(p)
    p.set_defaults(handler=_runtime, parser=p, audit=None, strict=False, dry_run=False)

    p = commands.add_parser("preview", help="print the requests a first turn would send (no model)",
                            description="Print the planner and writer requests of a first turn, without calling a model.")
    p.add_argument("zone", type=Path, help="zone directory")
    runtime.add_pack_root(p)
    runtime.add_model_options(p)
    runtime.add_world_options(p)
    p.set_defaults(handler=_runtime, parser=p, audit=None, strict=False, dry_run=True, script=None)

    p = commands.add_parser("probe", help="the NPC knowledge-boundary probe (a sampling check, not proof)",
                            description="The Seed knowledge-boundary probe (sampling check, not proof)")
    p.add_argument("zone", type=Path, help="zone directory")
    add_probe_arguments(p, zone_option=False)
    p.set_defaults(handler=_probe, parser=p)

    p = commands.add_parser("nexus", help="the Seed Nexus cross-world avatar converter",
                            description="The Seed Nexus Cross-World Character Converter")
    p.add_argument("--demo", action="store_true", help="Run a live cross-world conversion demo")
    p.add_argument("--test", action="store_true", help="Run built-in unit self-tests")
    p.set_defaults(handler=_nexus, parser=p)
    return ap


def main(argv: list[str] | None = None) -> int:
    """`seed`: termination signals end it through `signals.Terminated` (exit 128 + the signal), Ctrl+C with 130."""
    signals.install()
    try:
        ap = build_parser()
        args = ap.parse_args(argv)
        return args.handler(args, args.parser)
    except signals.Terminated as exc:
        return exc.code
    except KeyboardInterrupt:
        return 130


def mcp_main(argv: list[str] | None = None) -> int:
    """`seed-mcp`: the MCP stdio server (`theseed.mcp.stdio`), which handles its own signals. It writes no bytecode."""
    sys.dont_write_bytecode = True
    from theseed.mcp.stdio import main as serve
    return serve(argv)
