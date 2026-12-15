#!/usr/bin/env python3
"""Scaffold a zone on disk from the repository's templates: the MCP `scaffold_zone` tool, written out and validated.

    python kernel/skills/the-seed-kernel/scripts/new_zone.py --pack PACK --zone-id ZONE_ID --name NAME [--en-name EN_NAME]

The files come from `theseed.mcp.tools.SeedTools` (the code `seed-mcp` serves), so the zone, NPC, quest and flag ids and
every edit of the templates follow that tool's rules, not rules of this script: its refusals are printed as they are.
Everything is written through `theseed.fs.SaveRoot` opened on PACK (made when it is not there): the pack directory is
opened once and every directory and file below it is made relative to the one before it, never through a link (on
Windows, never through any reparse point: a junction is refused as a symbolic link is), so a `zones` that leads
elsewhere, or a directory replaced while the script runs, cannot send a file out of PACK. What it makes is yours alone,
as everything the SDK writes (directories 0700, files 0600; on Windows an owner-only access list). The zone directory
PACK/zones/ZONE_ID/ is made exclusively: when anything has that name already the script stops before a file is written.
The four zone files are then created in it exclusively, and the scaffolded world-pack.yaml in PACK only when PACK has
none yet (an existing one is kept). Nothing is ever overwritten. The new zone is validated by the strict loader
(`theseed.pack.validate_zone`, the defaults the command line uses, through the same opened root) and the result printed
the way `seed validate` prints it.

Exit status: 0 written and valid; 1 written but the zone does not validate (an existing world-pack.yaml of PACK can
cause that); 2 nothing written (the tool refused the input, the zone directory exists, or a link or a file is in the
way), or the writing stopped on an error, printed with what had been written by then. Run it from a checkout: the
templates are that checkout's (the SDK packages are taken from it as well when they are not installed).
"""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.dont_write_bytecode = True
REPO = Path(__file__).resolve().parents[4]

try:
    import theseed.mcp.tools  # noqa: F401
except ImportError:             # not installed: the packages of this checkout, as the repository's entry points do
    for _src in sorted((REPO / "sdk" / "python").glob("*/src"), reverse=True):
        if str(_src) not in sys.path:
            sys.path.insert(0, str(_src))

from theseed.core.limits import ValidationLimits  # noqa: E402
from theseed.core.text import safe_line  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.mcp.tools import SeedTools, StartupError  # noqa: E402
from theseed.pack import validate_zone  # noqa: E402


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(description="Scaffold a zone from templates/ (the MCP scaffold_zone tool), write it "
                                             "and validate it")
    ap.add_argument("--pack", type=Path, required=True, help="the world-pack root (made when it is not there)")
    ap.add_argument("--zone-id", required=True, help="the zone id ([a-z0-9][a-z0-9-]{0,31}); the NPC, quest and flag "
                                                     "ids are derived from it")
    ap.add_argument("--name", required=True, help="the zone's name (at most 80 characters, no '=')")
    ap.add_argument("--en-name", default=None, help="its English name (optional; default: --name)")
    ap.add_argument("--checkout", type=Path, default=REPO,
                    help="the checkout whose templates/ are used (default: the one this script sits in)")
    return ap


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    try:        # scaffold_zone reads the templates only, never the pack root: the checkout stands in for it
        tools = SeedTools(args.checkout, args.checkout)
    except StartupError as exc:
        print(f"new_zone: {safe_line(exc)}", file=sys.stderr)
        return 2
    try:
        arguments = {"zone_id": args.zone_id, "name": args.name}
        if args.en_name is not None:
            arguments["en_name"] = args.en_name
        result = tools.run_tool(tools.tools["scaffold_zone"], arguments)
    finally:
        tools.close()
    if result.get("isError"):
        print(f"new_zone: {safe_line(result['content'][0]['text'])}", file=sys.stderr)
        return 2
    scaffold = result["structuredContent"]
    zone = f"zones/{args.zone_id}"
    try:
        pack = SaveRoot.open(args.pack, create=True)
    except OSError as exc:
        print(f"new_zone: {safe_line(args.pack)} cannot be opened ({safe_line(exc.strerror or exc)}); nothing was "
              "written", file=sys.stderr)
        return 2
    with pack:
        try:
            pack.mkdir(zone)
        except FileExistsError:
            print(f"new_zone: {safe_line(args.pack / 'zones' / args.zone_id)} already exists; nothing was written",
                  file=sys.stderr)
            return 2
        except OSError as exc:
            print(f"new_zone: {zone} cannot be made below {safe_line(args.pack)} ({safe_line(exc.strerror or exc)}: a "
                  "link, a junction or a file is in the way, and none is followed); nothing was written",
                  file=sys.stderr)
            return 2
        written = []
        try:
            for rel, text in scaffold["files"].items():
                pack.publish(f"{zone}/{rel}", text.encode("utf-8"))
                written.append(rel)
            try:
                pack.publish("world-pack.yaml", scaffold["world_pack"].encode("utf-8"))
                manifest = "wrote world-pack.yaml"
            except FileExistsError:
                manifest = "kept the pack's own world-pack.yaml"
        except OSError as exc:
            print(f"new_zone: writing {zone}/ stopped ({safe_line(exc.strerror or exc)}); written by then: "
                  f"{zone}/ " + (", ".join(written) or "(empty)"), file=sys.stderr)
            return 2
        print(manifest)
        print(f"wrote {zone}/: " + ", ".join(written))
        checked = validate_zone(pack, zone, limits=ValidationLimits())
    if not checked.ok:
        print("zone does not match the Seed formats:", file=sys.stderr)
        for error in checked.errors:
            print(f"  - {safe_line(error)}", file=sys.stderr)
        return 1
    found = checked.zone
    print(f"✓ {safe_line(found.name)}（zones/{args.zone_id}）: matches the Seed formats")
    print("NPC " + ", ".join(n.id for n in found.npcs) + "; quest " + ", ".join(str(q.meta.get("quest_id")) for q in
          found.quests) + "; flag " + ", ".join(f for q in found.quests for f in q.flags))
    print("next: replace the template text with your own, then run seed validate and seed audit --strict")
    return 0


if __name__ == "__main__":
    from theseed.cli.streams import utf8_output      # what it prints is UTF-8 on every code page
    utf8_output()
    sys.exit(main())
