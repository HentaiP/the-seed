"""The Seed SDK world packs: every file format, parsed strictly and validated as a whole.

    from theseed.fs import PackRoot
    from theseed.pack import audit, load_zone, validate_zone

    with PackRoot.open("kernel/runtime/examples/mistweir") as root:
        zone = load_zone(root, "zones/zone-001")          # PackError when it does not match the Seed formats
        report = audit(root, strict=True)                 # report.text, report.code (0, 1 or 2)

`validate_zone` is `load_zone` without the exception. All reads go through `theseed.fs`, from the pack root's descriptor;
`limits` defaults to the budgets the command line uses (`ValidationLimits()`).
"""

from importlib import import_module

#: where each name is made. It is imported when it is first asked for: who needs one YAML file read (`theseed.nexus`) needs no reader
#: of Markdown installed
_MADE_IN = {name: module for module, names in {
    "analysis": ("cross_validate",),
    "auditing": ("AuditReport", "audit", "find_zone_dirs", "run_audit", "run_audit_report"),
    "loader": ("ValidationSession", "load_zone", "load_zone_at", "parse_environment", "parse_manifest", "parse_npc", "parse_persona",
               "parse_quest", "read_text", "validate_zone"),
    "yaml_loader": ("load_yaml",)}.items() for name in names}

__all__ = sorted(_MADE_IN)


def __getattr__(name: str):
    if name not in _MADE_IN:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    value = globals()[name] = getattr(import_module(f".{_MADE_IN[name]}", __name__), name)
    return value


def __dir__() -> list[str]:
    return sorted({*globals(), *__all__})
