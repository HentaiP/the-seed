"""The Seed SDK world packs: every file format, parsed strictly and validated as a whole.

    from theseed.fs import PackRoot
    from theseed.pack import audit, load_zone, validate_zone

    with PackRoot.open("kernel/runtime/examples/mistweir") as root:
        zone = load_zone(root, "zones/zone-001")          # PackError when it does not match the Seed formats
        report = audit(root, strict=True)                 # report.text, report.code (0, 1 or 2)

`validate_zone` is `load_zone` without the exception. All reads go through `theseed.fs`, from the pack root's descriptor;
`limits` defaults to the budgets the command line uses (`ValidationLimits()`).
"""

from .analysis import cross_validate
from .auditing import AuditReport, audit, find_zone_dirs, run_audit, run_audit_report
from .loader import (ValidationSession, load_zone, load_zone_at, parse_environment, parse_manifest, parse_npc,
                     parse_persona, parse_quest, read_text, validate_zone)
from .yaml_loader import load_yaml

__all__ = ["AuditReport", "ValidationSession", "audit", "cross_validate", "find_zone_dirs", "load_yaml", "load_zone",
           "load_zone_at", "parse_environment", "parse_manifest", "parse_npc", "parse_persona", "parse_quest",
           "read_text", "run_audit", "run_audit_report", "validate_zone"]
