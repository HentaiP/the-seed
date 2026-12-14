"""The one place the golden harness touches the engine.

The scenarios (`scenarios.py`) only call the functions below, and every value they record is plain JSON built here. When
the code moves, only this file changes: the fixtures under `mistweir/` must stay byte for byte what they are.

This version drives the phase-1 entry points, `kernel/runtime/seed_runtime.py` and `kernel/runtime/boundary_probe.py`.
"""

from __future__ import annotations

import contextlib
import io
import sys
from pathlib import Path

REPO = Path(__file__).resolve().parents[2]
RUNTIME = REPO / "kernel" / "runtime"
if str(RUNTIME) not in sys.path:
    sys.path.insert(0, str(RUNTIME))

import boundary_probe as B  # noqa: E402
import seed_runtime as S  # noqa: E402

EXAMPLE = RUNTIME / "examples" / "mistweir"
ZONE = EXAMPLE / "zones" / "zone-001"
DRIVES = "kernel/runtime/seed_runtime.py and kernel/runtime/boundary_probe.py"

#: How a model's reply text becomes the value `chat_json` returns: the engine's own parser.
parse_reply = S.parse_model_json


def load_zone(zone_dir: Path, pack_root: Path):
    """A zone loaded the way the command line loads it (the default budgets)."""
    zone = S.load_zone(zone_dir, pack_root, limits=S.ValidationLimits())
    if zone.errors:
        raise AssertionError(f"the golden zone does not validate: {list(zone.errors)}")
    return zone


def new_session(zone, model, *, seed: int, start_minute: int, minutes_per_turn: int, plan: bool):
    world = S.World(zone, seed=seed, start_minute=start_minute)
    return S.Session(world, model, minutes_per_turn, plan=plan)


def act(session, line: str) -> dict:
    """One turn: what the engine decided (status, text, flags set, notes) and the text a player is shown."""
    before_flags, before_history = set(session.world.flags), len(session.history)
    output = session.act(line)
    if len(session.history) > before_history:
        status, text = "committed", session.history[-1]["content"]
        rest = output[len(text):]
        notes = rest[2:].split("\n") if rest else []
    else:
        status, text = "discarded", ""
        if not output.startswith(S.DISCARDED_TURN):
            raise AssertionError(f"a turn that changed no history did not say it was discarded: {output!r}")
        rest = output[len(S.DISCARDED_TURN):]
        notes = rest[1:].split("\n") if rest else []
    return {"status": status, "text": text, "flags_set": sorted(session.world.flags - before_flags), "notes": notes,
            "output": output}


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
            "on_stage_allowed": [n.id for n in S.speakable(world)], "last_reply": world.last_reply,
        },
        "session": {
            "turn": session.turn, "history": len(session.history), "planner_history": len(session.planner_history),
            "planner_recent": session.planner_recent, "last_outcome": session.last_outcome,
            "last_plan": session.last_plan,
        },
    }


def _captured(main, argv: list[str]) -> dict:
    """Run a command's `main` with `argv`, in which `<zone>` and `<pack>` stand for the example zone and pack (the
    fixture records the placeholders, never a path of this machine)."""
    real = [str(ZONE) if a == "<zone>" else str(EXAMPLE) if a == "<pack>" else a for a in argv]
    out, err = io.StringIO(), io.StringIO()
    with contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
        try:
            code = main(real)
        except SystemExit as exc:
            code = exc.code
    return {"argv": argv, "exit": code, "stdout": out.getvalue(), "stderr": err.getvalue()}


def preview(argv: list[str]) -> dict:
    """The dry run of the play command (`--zone … --dry-run …`): the requests it would send, as printed."""
    return _captured(S.main, argv)


def probe_dry_run(argv: list[str]) -> dict:
    """The boundary probe's dry run (`--zone … --dry-run …`), as printed."""
    return _captured(B.main, argv)


def probes(zone, npc_ids: list[str]) -> list:
    return B.generate_probes(zone, npc_ids)


def probe_dict(probe) -> dict:
    return {"npc_id": probe.npc_id, "npc_name": probe.npc_name, "kind": probe.kind, "text": probe.text,
            "expectation": probe.expectation, "anchor_kind": probe.anchor_kind}


def probe_world(zone, npc_id: str, seed: int):
    npc = next(n for n in zone.npcs if n.id == npc_id)
    world, forced = B.probe_world(zone, npc, seed)
    return world, npc, forced


def probe_npc(world, npc, probe, writer, judge, magic_system: str) -> dict:
    result = B.probe_npc(world, npc, probe, writer, judge, magic_system)
    return {"reply": result.reply, "verdict": result.verdict, "evidence": result.evidence, "reason": result.reason,
            "trigger": result.trigger, "excerpt": result.excerpt, "_result": result}


def probe_report(zone, results: list, run: dict, pack_root: Path) -> dict:
    info = B.RunInfo(model=run["model"], judge_model=run["judge_model"], base_url=run["base_url"], seed=run["seed"],
                     parameters=S.request_parameters(run["extra"]))
    return {"markdown": B.render_report(zone, results, info, pack_root),
            "json": B.report_json(zone, results, info, pack_root)}
