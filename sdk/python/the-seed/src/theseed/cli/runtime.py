"""The runtime's command line: `seed_runtime.py --audit … | --zone … [--dry-run]`, and what `seed audit`, `seed validate`,
`seed play` and `seed preview` share with it.

A zone is validated before anything runs (under the default budgets, `ValidationLimits()`); a zone with any error is
listed and nothing runs. Play reads actions from the terminal or a script; the dry run prints the requests a first turn
would send and calls no model.
"""

from __future__ import annotations

import argparse
import json
import math
import os
import sys
from pathlib import Path

from theseed.core.limits import ValidationLimits
from theseed.core.text import display_text, safe_line
from theseed.llm.client import RESERVED_BODY_KEYS, OpenAICompatible, parse_extra_body, resolve_api_key
from theseed.pack.auditing import run_audit
from theseed.pack.loader import load_zone_at
from theseed.session.engine import Session
from theseed.session.prompts import quest_board
from theseed.world.state import World, npc_gates, routine_now

HELP = "指令：/look（不耗時） /wait 分鐘 /time /flags /npcs /quests /quit；其他輸入都是行動，每回合推進 {m} 分鐘。"
FIRST_ACTION = "我剛抵達這裡，先看看四周。"


def finite_number(text: str) -> float:
    """An argparse type: a number that JSON can carry (`nan`, `inf` and `1e999` would put invalid JSON on the wire)."""
    try:
        value = float(text)
    except ValueError:
        value = math.nan
    if not math.isfinite(value):
        raise argparse.ArgumentTypeError("must be a finite number")
    return value


def handle_command(s: Session, line: str) -> str | None:
    w = s.world
    cmd, _, arg = line.partition(" ")
    if cmd == "/time":
        return f"{w.clock_text()}｜天氣 {w.weather() or '—'}｜{w.temperature()}°C"
    if cmd == "/wait":
        try:
            minutes = int(arg or 30)
        except ValueError:
            return "用法：/wait 分鐘（正整數）"
        if minutes <= 0:
            return "用法：/wait 分鐘（正整數）"
        w.advance(minutes)
        return f"……時間流逝。{w.clock_text()}｜天氣 {w.weather() or '—'}"
    if cmd == "/flags":
        return ("已成立：" + (", ".join(sorted(w.flags)) or "（無）")
                + "\n目前可成立：" + (", ".join(sorted(w.settable_flags())) or "（無）"))
    if cmd == "/npcs":
        ph = w.active_phases()
        return "\n".join(f"- {safe_line(n.name)}（{safe_line(n.role)}）：{safe_line(routine_now(n, ph) or '—')}"
                         + ("（未登場）" if npc_gates(n, w) else "") for n in w.npcs) or "（無 NPC）"
    if cmd == "/quests":
        return "\n".join(f"- {safe_line(q['任務'])}" for q in quest_board(w)) or "（無任務）"
    if cmd == "/help":
        return HELP.format(m=s.minutes_per_turn)
    return None


# --------------------------------------------------------------------------- options

def add_pack_root(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--pack-root", type=Path, default=None,
                    help="trusted directory that contains the world pack (default: current directory)")


def add_script(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--script", type=Path, help="read actions line by line (non-interactive)")


def add_model_options(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--base-url", default=os.environ.get("SEED_LLM_BASE_URL"))
    ap.add_argument("--model", default=os.environ.get("SEED_LLM_MODEL"))
    ap.add_argument("--extra-body", default="{}", help="extra request JSON object, e.g. '{\"top_p\":0.9}' (may not set "
                         + ", ".join(RESERVED_BODY_KEYS) + ")")
    ap.add_argument("--temperature", type=finite_number, default=0.8)


def add_world_options(ap: argparse.ArgumentParser) -> None:
    ap.add_argument("--seed", type=int, default=0,
                    help="seeds the engine's weather only; it is not sent to the model, whose replies vary from run to run")
    ap.add_argument("--start-minute", type=int, default=0)
    ap.add_argument("--minutes-per-turn", type=int, default=5)
    ap.add_argument("--no-plan", action="store_true", help="skip the planning call (the writer proposes flags)")


def build_parser() -> argparse.ArgumentParser:
    """The command line of `seed_runtime.py`."""
    ap = argparse.ArgumentParser(description="The Seed kernel runtime (narrative layer reference implementation)")
    ap.add_argument("--zone", type=Path, help="zone directory (README.md / environment.yaml / npcs/ / quests/)")
    add_pack_root(ap)
    ap.add_argument("--audit", type=Path, metavar="ROOT", help="validate every zone under ROOT (no LLM)")
    ap.add_argument("--strict", action="store_true", help="with --audit: exit 1 if any zone fails or none is found")
    ap.add_argument("--dry-run", action="store_true", help="print the planner and writer requests, no LLM")
    add_script(ap)
    add_model_options(ap)
    add_world_options(ap)
    return ap


def main(argv: list[str] | None = None) -> int:
    ap = build_parser()
    return run(ap.parse_args(argv), ap)


# --------------------------------------------------------------------------- what the options do

def print_zone_errors(zone, consequence: str | None = "nothing will run") -> None:
    print("zone does not match the Seed formats" + (f"; {consequence}" if consequence else "") + ":", file=sys.stderr)
    for err in zone.errors:
        print(f"  - {safe_line(err)}", file=sys.stderr)


def print_preview(preview: dict) -> None:
    """The dry run as printed: the planner's request and schema, the note, the writer's request and schema."""
    if preview["planner"] is not None:
        for m in preview["planner"]["messages"]:
            print(f"===== planner/{m['role']} =====\n{display_text(m['content'])}\n")
        print("===== planner response_format =====\n"
              + display_text(json.dumps(preview["planner"]["schema"], ensure_ascii=False, indent=1)))
    if preview["note"]:
        print(preview["note"] + "\n")
    for m in preview["writer"]["messages"]:    # what is printed is escaped for the terminal; the messages are not touched
        print(f"===== writer/{m['role']} =====\n{display_text(m['content'])}\n")
    print("===== writer response_format（cast = 全部可登場 NPC；實際遊玩時為驗證後的登場名單）=====\n"
          + display_text(json.dumps(preview["writer"]["schema"], ensure_ascii=False, indent=1)))


def run(args: argparse.Namespace, ap: argparse.ArgumentParser) -> int:
    """The runtime command on parsed arguments (see `build_parser`); `ap.error` reports a usage error."""
    if args.audit:
        report, code = run_audit(args.audit, args.strict, limits=ValidationLimits())
        print(report, file=sys.stderr if code == 2 else sys.stdout)
        return code
    if not args.zone:
        ap.error("--zone or --audit is required")
    zone = load_zone_at(args.zone, args.pack_root, limits=ValidationLimits())
    if zone.errors:
        print_zone_errors(zone)
        return 2
    try:
        extra = parse_extra_body(args.extra_body)
    except ValueError as e:
        ap.error(f"--extra-body: {e}")
    world = World(zone, seed=args.seed, start_minute=args.start_minute)
    try:
        llm = OpenAICompatible(args.base_url, args.model, resolve_api_key(), args.temperature,
                               extra=extra) if args.base_url and args.model else None
    except ValueError as e:     # the messages of this constructor never quote the value that was wrong
        ap.error(str(e))
    session = Session(world, llm, plan=not args.no_plan, minutes_per_turn=args.minutes_per_turn)
    first = FIRST_ACTION
    if args.dry_run:
        print_preview(session.preview(first))
        return 0

    print(f"⚡ {safe_line(zone.world_name)} — {safe_line(zone.name)}\n{HELP.format(m=args.minutes_per_turn)}\n")
    lines = args.script.read_text(encoding="utf-8").splitlines() if args.script else None
    pending = [first]
    while True:
        if pending:
            line = pending.pop(0)
        elif lines is not None:
            if not lines:
                break
            line = lines.pop(0).strip()
            if not line:
                continue
        else:
            try:
                line = input("\n> ").strip()
            except EOFError:
                break
        if lines is not None or line == first:
            print(f"\n> {display_text(line)}")
        if line in ("/quit", "/exit"):
            break
        if line == "/look":
            print("\n" + display_text(session.act("我停下來，仔細觀察周圍的環境。", advance=False).render()))
            continue
        out = handle_command(session, line) if line.startswith("/") else None
        print(display_text(out) if out is not None else "\n" + display_text(session.act(line).render()))
    return 0


def validate(args: argparse.Namespace) -> int:
    """`seed validate`: the zone's errors as the runtime lists them (status 2), or one line that it validates."""
    zone = load_zone_at(args.zone, args.pack_root, limits=ValidationLimits())
    if zone.errors:
        print_zone_errors(zone, None)
        return 2
    root = Path(os.path.realpath(args.pack_root if args.pack_root is not None else os.getcwd()))
    try:
        label = zone.path.relative_to(root).as_posix() or "."
    except ValueError:
        label = zone.path.name
    print(f"✓ {safe_line(zone.name)}（{safe_line(label)}）: matches the Seed formats")
    return 0
