"""`seed` and `seed-mcp`: the command line of the whole SDK.

    seed validate <zone> [--pack-root DIR]
    seed audit <root> [--strict]
    seed play <zone> [--pack-root DIR] [--script FILE] [--base-url URL --model NAME] [--save DIR | --memory DIR] [...]
    seed preview <zone> [--pack-root DIR] [--no-plan] [--save DIR | --memory DIR] [...]
    seed fights <zone> [--pack-root DIR] [--foe ID] [--weapon ID] [--wears ID]... [--times N] [--seed N]
    seed probe <zone> [--pack-root DIR] [--npc ID] [--base-url URL --model NAME] [--dry-run] [...]
    seed nexus keygen | trust-entry | export | verify | import | status | release ...   (signed v2: theseed.cli.nexus)
    seed nexus [--test | --demo | --convert AVATAR.json --target PROFILE]   (legacy v1 packets)
    seed-mcp [--root DIR] [--checkout DIR]

Each subcommand runs the same code as the entry point it replaces (`seed_runtime.py`, `boundary_probe.py`,
`nexus_convert.py`, `seed_mcp.py`) and prints the same output.
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

from . import signals, streams


def _validate(args, parser) -> int:
    from . import runtime
    return runtime.validate(args)


def _runtime(args, parser) -> int:
    from . import runtime
    return runtime.run(args, parser)


def _probe(args, parser) -> int:
    from theseed.probe import boundary
    return boundary.run(args, parser)


def _fights(args, parser) -> int:
    from . import fights
    return fights.run(args, parser)


def _nexus(args, parser) -> int:
    if getattr(args, "nexus_action", None):
        if args.test or args.demo or args.convert is not None or args.target is not None:
            parser.error(f"{args.nexus_action} cannot be combined with --test, --demo, --convert or --target")
        from . import nexus
        return nexus.run(args, parser)
    from theseed.nexus import convert
    if args.convert is not None or args.target is not None:
        if args.convert is None or args.target is None:
            parser.error("--convert and --target go together")
        if args.test or args.demo:
            parser.error("--convert cannot be combined with --test or --demo")
        return _convert_avatar(args.convert, args.target)
    return convert.main(["--test"] if args.test else ["--demo"] if args.demo else [])


MAX_AVATAR_BYTES = 1_048_576        # one avatar file


def _unique_keys(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


def _not_json(name: str):
    raise ValueError(f"{name} is not a JSON number")


def _convert_avatar(path: Path, target: str) -> int:
    """`seed nexus --convert`: the avatar in `path` (a JSON object), checked by the rules the MCP `nexus_convert` tool
    applies (`theseed.nexus.rules`), converted to `target`; the packet is printed as that tool returns its text."""
    import errno
    import json

    from theseed.core.text import json_nesting_exceeds, safe_line
    from theseed.fs import read_named
    from theseed.nexus import AvatarError, convert_checked
    try:
        data = read_named(path, limit=MAX_AVATAR_BYTES)
    except OSError as exc:
        if exc.errno == errno.EFBIG:
            print(f"seed nexus: the avatar file is larger than {MAX_AVATAR_BYTES // 1024} KiB", file=sys.stderr)
        else:
            print(f"seed nexus: {safe_line(path)}: cannot be read ({exc.strerror or type(exc).__name__})",
                  file=sys.stderr)
        return 2
    try:
        text = data.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("nesting is too deep")
        avatar = json.loads(text, object_pairs_hook=_unique_keys, parse_constant=_not_json)
    except (UnicodeDecodeError, ValueError, RecursionError):
        print("seed nexus: the avatar file is not one valid JSON document (UTF-8, no repeated keys, no NaN)",
              file=sys.stderr)
        return 2
    try:
        packet = convert_checked(avatar, target)
    except AvatarError as exc:
        print(f"seed nexus: {safe_line(exc)}", file=sys.stderr)
        return 2
    print(json.dumps(packet, ensure_ascii=False, indent=2))
    return 0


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
                            description="Play a zone: the planner, the gatekeeper and the writer, a turn per action. "
                                        "With --save the world is saved after every action (and resumed); with "
                                        "--memory the NPCs remember too.")
    p.add_argument("zone", type=Path, nargs="?", default=None,
                   help="zone directory (may be left out with --save/--memory: the save's current_zone is played)")
    runtime.add_pack_root(p)
    runtime.add_script(p)
    runtime.add_model_options(p)
    runtime.add_world_options(p)
    runtime.add_save_options(p)
    runtime.add_capability_options(p)
    p.set_defaults(handler=_runtime, parser=p, audit=None, strict=False, dry_run=False)

    p = commands.add_parser("preview", help="print the requests a first turn would send (no model)",
                            description="Print the planner and writer requests of a first turn, without calling a model. "
                                        "With --save or --memory: the next turn of that save, with the memory blocks "
                                        "its NPCs would recall; the save is only read, never written.")
    p.add_argument("zone", type=Path, help="zone directory")
    runtime.add_pack_root(p)
    runtime.add_model_options(p)
    runtime.add_world_options(p)
    runtime.add_preview_save_options(p)
    p.set_defaults(handler=_runtime, parser=p, audit=None, strict=False, dry_run=True, script=None)

    p = commands.add_parser("fights", help="fights with a zone's foes, as the engine tells them (no model)",
                            description="Of each foe of the zone's foes.json: how often a player wins, by three ways to play, and some fights with the "
                                        "sentences they are told in. No model is called and nothing is written.")
    p.add_argument("zone", type=Path, help="zone directory")
    runtime.add_pack_root(p)
    p.add_argument("--foe", metavar="ID", help="only this one of the zone's foes")
    p.add_argument("--weapon", metavar="ID", help="what the player holds, of the pack's items.yaml (default: nothing, where it has weapons)")
    p.add_argument("--wears", action="append", default=[], metavar="ID", help="what the player has on, of the pack's items.yaml; may be given more than once, and the best of each part counts (default: nothing)")
    p.add_argument("--times", type=int, default=3, metavar="N", help="how many fights of each to show, one player's, one after another (default: 3)")
    p.add_argument("--seed", type=int, default=1, metavar="N", help="which fights: the same number, the same ones (default: 1)")
    p.set_defaults(handler=_fights, parser=p)

    p = commands.add_parser("probe", help="the NPC knowledge-boundary probe (a sampling check, not proof)",
                            description="The Seed knowledge-boundary probe (sampling check, not proof)")
    p.add_argument("zone", type=Path, help="zone directory")
    add_probe_arguments(p, zone_option=False)
    p.set_defaults(handler=_probe, parser=p)

    p = commands.add_parser("nexus", help="the Seed Nexus: signed avatar exchange (and the legacy v1 converter)",
                            description="The Seed Nexus. keygen, trust-entry, export, verify, import, status and release "
                                        "exchange signed v2 packets and keep track of them; the options below are "
                                        "the legacy v1 converter (unsigned v1 packets).")
    p.add_argument("--demo", action="store_true", help="legacy v1: run a live cross-world conversion demo")
    p.add_argument("--test", action="store_true", help="legacy v1: run built-in unit self-tests")
    p.add_argument("--convert", type=Path, metavar="AVATAR_JSON",
                   help="legacy v1: convert the avatar in this JSON file (checked like the MCP nexus_convert tool's "
                        "input)")
    p.add_argument("--target", metavar="PROFILE", help="legacy v1: the target world profile of --convert")
    from . import nexus as nexus_cli
    nexus_cli.add_subcommands(p)
    p.set_defaults(handler=_nexus, parser=p)
    return ap


def main(argv: list[str] | None = None) -> int:
    """`seed`: termination signals end it through `signals.Terminated` (exit 128 + the signal), Ctrl+C with 130. What it
    prints is UTF-8 (`streams.utf8_output`)."""
    streams.utf8_output()
    signals.install()
    try:
        ap = build_parser()
        args = ap.parse_args(argv)
        return args.handler(args, args.parser)
    except signals.Terminated as exc:
        return exc.code
    except KeyboardInterrupt:
        return 130
    finally:
        signals.uninstall()


def mcp_main(argv: list[str] | None = None) -> int:
    """`seed-mcp`: the MCP stdio server (`theseed.mcp.stdio`), which handles its own signals. It writes no bytecode."""
    sys.dont_write_bytecode = True
    from theseed.mcp.stdio import main as serve
    return serve(argv)
