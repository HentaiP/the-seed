"""The one place the golden harness touches the engine.

The scenarios (`scenarios.py`) only call the functions below, and every value they record is plain JSON built here. When
the code moves, only this file changes: the fixtures under `mistweir/` must stay byte for byte what they are.

This version drives The Seed SDK packages under sdk/python (put on the path from this checkout, installed or not):
`theseed.pack`, `theseed.world`, `theseed.session`, `theseed.probe`, and the `seed` command line (`theseed.cli`).
The fixtures were recorded from the phase-1 entry points, `kernel/runtime/seed_runtime.py` and `boundary_probe.py`.
"""

from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
for _src in sorted((REPO / "sdk" / "python").glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.cli import main as seed_main  # noqa: E402
from theseed.llm import parse_model_json, request_parameters  # noqa: E402
from theseed.pack import load_zone as _load_zone  # noqa: E402
from theseed.probe import boundary as probe  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.world import World, speakable  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = EXAMPLE / "zones" / "zone-001"
DRIVES = "the sdk/python packages (theseed.pack, .world, .session, .probe, .cli)"

#: How a model's reply text becomes the value `chat_json` returns: the engine's own parser.
parse_reply = parse_model_json


def load_zone(zone_dir: Path, pack_root: Path):
    """A zone loaded the way the command line loads it (the default budgets); PackError when it does not validate."""
    return _load_zone(pack_root, zone_dir.relative_to(pack_root).as_posix())


def new_session(zone, model, *, seed: int, start_minute: int, minutes_per_turn: int, plan: bool):
    world = World(zone, seed=seed, start_minute=start_minute)
    return Session(world, model, plan=plan, minutes_per_turn=minutes_per_turn)


def act(session, line: str) -> dict:
    """One turn: what the engine decided (status, text, flags set, notes) and the text a player is shown."""
    result = session.act(line)
    return {"status": result.status, "text": result.text, "flags_set": sorted(result.flags_set),
            "notes": list(result.notes), "output": result.render()}


def state(session) -> dict:
    """Everything the engine holds after a turn: the world's clock, cycles, weather and flags, and the session's history."""
    world = session.world
    phase, into, cycle = world.phase()
    return {
        "world": {
            "minute": world.minute, "clock": world.clock_text(), "phase": phase.id, "minute_in_phase": into,
            "cycle": cycle, "active_phases": [p.id for p in world.active_phases()],
            "extra_cycles": world.extra_cycle_state(), "weather": world.weather(), "temperature": world.temperature(),
            "flags": sorted(world.flags), "settable_flags": sorted(world.settable_flags()),
            "on_stage_allowed": [n.id for n in speakable(world)], "last_reply": world.last_reply,
        },
        "session": {
            "turn": session.turn, "history": len(session.history), "planner_history": len(session.planner_history),
            "planner_recent": session.planner_recent, "last_outcome": session.last_outcome,
            "last_plan": session.last_plan,
        },
    }


def _seed(command: str, argv: list[str]) -> dict:
    """The `seed <command>` equivalent of an old entry point's `argv` (`--zone <zone> … [--dry-run]`), run in this
    process. `<zone>` and `<pack>` stand for the example zone and pack: the fixture records the old argv with the
    placeholders, never a path of this machine."""
    rest, i = [], 0
    while i < len(argv):
        if argv[i] == "--zone":
            i += 2
            continue
        if not (command == "preview" and argv[i] == "--dry-run"):
            rest.append(argv[i])
        i += 1
    real = [str(ZONE) if a == "<zone>" else str(EXAMPLE) if a == "<pack>" else a for a in [command, "<zone>", *rest]]
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = seed_main(real)
        except SystemExit as exc:
            code = exc.code
    return {"argv": argv, "exit": code, "stdout": out.getvalue(), "stderr": err.getvalue()}


def preview(argv: list[str]) -> dict:
    """The dry run of the play command: `seed preview`, the requests it would send, as printed."""
    return _seed("preview", argv)


def probe_dry_run(argv: list[str]) -> dict:
    """The boundary probe's dry run: `seed probe … --dry-run`, as printed."""
    return _seed("probe", argv)


def probes(zone, npc_ids: list[str]) -> list:
    return probe.generate_probes(zone, npc_ids)


def probe_dict(p) -> dict:
    return {"npc_id": p.npc_id, "npc_name": p.npc_name, "kind": p.kind, "text": p.text,
            "expectation": p.expectation, "anchor_kind": p.anchor_kind}


def probe_world(zone, npc_id: str, seed: int):
    npc = next(n for n in zone.npcs if n.id == npc_id)
    world, forced = probe.probe_world(zone, npc, seed)
    return world, npc, forced


def probe_npc(world, npc, p, writer, judge, magic_system: str) -> dict:
    result = probe.probe_npc(world, npc, p, writer, judge, magic_system)
    return {"reply": result.reply, "verdict": result.verdict, "evidence": result.evidence, "reason": result.reason,
            "trigger": result.trigger, "excerpt": result.excerpt, "_result": result}


def probe_report(zone, results: list, run: dict, pack_root: Path) -> dict:
    info = probe.RunInfo(model=run["model"], judge_model=run["judge_model"], base_url=run["base_url"], seed=run["seed"],
                         parameters=request_parameters(run["extra"]))
    return {"markdown": probe.render_report(zone, results, info, pack_root),
            "json": probe.report_json(zone, results, info, pack_root)}
