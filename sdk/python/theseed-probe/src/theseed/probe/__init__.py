"""The Seed SDK knowledge-boundary probe.

    probes = generate_probes(zone)                    # fixed order: NPC, kind, row
    world, forced = probe_world(zone, npc, seed)      # a probe-only world: this NPC alone, its flags set
    result = probe_npc(world, npc, probe, writer, judge, zone.magic_system)

A sampling check, not a proof: every probe is a single-NPC writer turn judged by deterministic prechecks and a judge
model whose PASS or FAIL must quote the turn word for word. Reports are written through `theseed.fs`.
"""

from .boundary import (Probe, Result, RunInfo, UnsafeReportPath, generate_probes, judge_reply, main, probe_npc, probe_world,
                       render_report, report_json, run, write_report, writer_request)

__all__ = ["Probe", "Result", "RunInfo", "UnsafeReportPath", "generate_probes", "judge_reply", "main", "probe_npc",
           "probe_world", "render_report", "report_json", "run", "write_report", "writer_request"]
