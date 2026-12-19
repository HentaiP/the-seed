"""Auditing a pack: every zone below a root found, validated, and reported in one bounded report."""

from __future__ import annotations

import os
import re
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from theseed.core.errors import BudgetSpent
from theseed.core.limits import Meter, ValidationLimits
from theseed.core.text import safe_line
from theseed.fs.access import PackRoot, lexists_beneath, scan_beneath

from .loader import ValidationSession, load_zone_at


def find_zone_dirs(root, errors: list[str] | None = None, max_zones: int | None = None,
                   meter: "Meter | None" = None, *, pack: PackRoot | None = None) -> list[Path]:
    """Directories (below ROOT, excluding .git/ and templates/) that hold an environment.yaml.
    Directories that cannot be read, and links (never followed and never resolved, so a zone behind one would silently
    never be audited; every link alike, whatever it points to), are reported in `errors` instead of being skipped
    silently.
    `max_zones` stops the walk at that many zones and reports the truncation in `errors`.

    The walk is iterative and every directory is listed by `scan_beneath`. With a `meter` each entry is charged to it
    and the walk goes at most `meter.limits.max_depth` levels down: a walk that stopped half-way would be an audit of
    something else, so passing either budget is BudgetSpent, not a shorter list.

    `root` is a path or a PackRoot. Everything is looked at and listed through one root descriptor: `pack` when the
    caller has the root open already (the paths returned are then still spelled from `root`), else ROOT opened here."""
    if isinstance(root, PackRoot):
        pack, root = root, root.path
    root = root if Path(root).is_absolute() else Path(os.getcwd()) / root
    if pack is not None:
        return _find_zone_dirs(root, pack, errors, max_zones, meter)
    try:
        pack = PackRoot.open(root)
    except OSError as e:
        if errors is not None:
            errors.append(f"{root}: cannot be read during discovery ({e.strerror or type(e).__name__})")
        return []
    with pack:
        return _find_zone_dirs(root, pack, errors, max_zones, meter)


def _spelled(root: Path, parts: tuple[str, ...]) -> str:
    """`root/parts...` as a message names it: the root as it is spelled here, then the components below it joined with
    `/` on every platform (a relative path inside a pack is written with `/`)."""
    text = str(root)
    return text if not parts else text.rstrip("/\\") + "/" + "/".join(parts)


def _find_zone_dirs(root: Path, pack: PackRoot, errors: list[str] | None, max_zones: int | None,
                    meter: "Meter | None") -> list[Path]:
    depth_cap = meter.limits.max_depth if meter is not None else None
    out: list[Path] = []
    pending: list[tuple[str, ...]] = [()]
    while pending:
        parts = pending.pop()
        here = root.joinpath(*parts)
        try:
            entries = scan_beneath(pack, parts, meter)
        except OSError as e:
            if errors is not None:
                errors.append(f"{_spelled(root, parts)}: cannot be read during discovery ({e.strerror or type(e).__name__})")
            continue
        if (any(name == "environment.yaml" for name, _ in entries)
                or lexists_beneath(pack, parts + ("environment.yaml",))):
            out.append(here)
            if max_zones is not None and len(out) > max_zones:
                out = out[:max_zones]
                if errors is not None:
                    errors.append(f"more than {max_zones} zones below {Path(root).name or root}: "
                                  "the walk stopped at the cap")
                break
        for name, kind in reversed(entries):        # reversed: the stack then hands the subdirectories back in name order
            if name == ".git" or (not parts and name == "templates"):
                continue
            if kind == "dir":
                if depth_cap is not None and len(parts) + 1 > depth_cap:
                    raise BudgetSpent(f"directories below the audit target are nested more than {depth_cap} levels deep")
                pending.append(parts + (name,))
            elif kind == "link" and errors is not None:
                # Every link alike, whatever it points to: it is never resolved, not even to see whether a directory is
                # behind it, so the report says nothing about its target.
                errors.append(f"{_spelled(root, parts + (name,))}: a link is not followed (what it points to is never "
                              "looked at; a zone behind it would not be audited)")
    return sorted(out)


@dataclass
class AuditReport:
    """An audit's report text and the counters of the whole audit.

    With limits the text is built under a byte cap and leaves lines out when it reaches it; the counters
    are not affected: `failed` and `errors` are what the complete report would have held.
    """

    text: str
    code: int
    zones: int = 0          # zones found
    failed: int = 0         # blocks that start with "## ✗" in the complete report
    errors: int = 0         # errors found in all, listed or not
    truncated: bool = False  # lines were left out to stay under `max_report_bytes`
    stopped: bool = False   # the aggregate YAML budget ran out before every zone was validated


class _ReportBuffer:
    """The lines of a report, added one by one; once `cap` bytes are reached the rest is not kept."""

    RESERVE = 512           # room kept back for the closing line that says lines were left out

    def __init__(self, cap: int | None):
        self.cap = cap
        self.lines: list[str] = []
        self.size = 0
        self.truncated = False

    def add(self, line: str) -> None:
        if self.cap is not None:
            cost = len(line.encode("utf-8", "replace")) + 1
            if self.truncated or self.size + cost > self.cap - self.RESERVE:
                self.truncated = True
                return
            self.size += cost
        self.lines.append(line)

    def text(self, closing: str) -> str:
        if self.truncated:
            self.lines.append(closing)
        return "\n".join(self.lines).rstrip()


#: What an audit asks of a world pack's `nexus_compatibility.conversion_profile`: None when it is usable, else why not.
#: The command line and the MCP server pass `theseed.nexus.audit_problem` (this package does not import Nexus).
ProfileCheck = Callable[[object], "str | None"]

#: The two switches of `nexus_compatibility` that take part in an avatar exchange; absent means on (as Nexus reads them).
EXCHANGE_FLAGS = ("accepts_inbound_avatars", "exports_outbound_avatars")
#: The form a world id takes in an avatar exchange (Nexus `packet.ID_RE`; a test holds the two equal).
EXCHANGE_ID_RE = re.compile(r"\A[a-z0-9][a-z0-9_.-]{0,63}\Z")
#: The most worlds `nexus_compatibility.partners` may name (Nexus `packet.MAX_PARTNERS`; a test holds the two equal).
MAX_PARTNERS = 64


def partner_problem(partners: object, world_id: object) -> str | None:
    """Why `nexus_compatibility.partners` (the worlds whose avatars bring new skills home, when they declare this world
    too) is not what Nexus reads, or None: a list of at most MAX_PARTNERS world ids, none twice, not the world itself."""
    if not isinstance(partners, list) or len(partners) > MAX_PARTNERS:
        return f"must be a list of at most {MAX_PARTNERS} world ids"
    bad = [p for p in partners if not isinstance(p, str) or not EXCHANGE_ID_RE.match(p)]
    if bad:
        return f"{safe_line(repr(bad[0]))[:80]} is not a world id ([a-z0-9][a-z0-9_.-]{{0,63}})"
    if len(set(partners)) != len(partners):
        return "names a world twice"
    if world_id in partners:
        return "names the world itself"
    return None


def run_audit_report(root, strict: bool = False, max_zones: int | None = None,
                     limits: ValidationLimits | None = None, profile_check: ProfileCheck | None = None) -> AuditReport:
    """Validate every zone below `root`: the report and the counters (see AuditReport).

    The zones of one audit share a ValidationSession, so a manifest is parsed once and the YAML, the entries
    and the bytes of the whole audit are bounded by one budget each (the walk that finds the zones has an
    entry budget of its own; spending it, or the depth cap, is an audit that could not run: status 2). With
    limits the report is accumulated under a byte cap while the counters keep the full totals; without them
    nothing is capped. `root` is a path, opened here once for the whole audit, or a PackRoot that is open already:
    every zone of the audit is found, looked at and read through that one descriptor. With `profile_check`, the
    conversion profile every world-pack.yaml of the audit names is checked too: one it refuses is a failed block
    ("## ✗ nexus conversion profile"), so `--strict` exits 1.
    """
    if isinstance(root, PackRoot):
        return _run_audit_report(root.path, root, strict, max_zones, limits, profile_check)
    try:
        pack = PackRoot.open(root)
    except OSError:
        return AuditReport(f"audit root not found: {safe_line(root)}", 2)
    with pack:
        return _run_audit_report(root, pack, strict, max_zones, limits, profile_check)


def _profile_problems(session: ValidationSession, root: Path, profile_check: ProfileCheck) -> list[str]:
    """Why the conversion profile named by each manifest of the audit cannot be used (none when all can)."""
    problems = []
    base = Path(root) if Path(root).is_absolute() else Path(os.getcwd()) / root
    for key, data in session.manifests():
        nexus = data.get("nexus_compatibility") if isinstance(data, dict) else None
        if not isinstance(nexus, dict):
            continue
        try:
            label = Path(key).relative_to(base).as_posix()
        except ValueError:
            label = Path(key).name
        exchanging = [flag for flag in EXCHANGE_FLAGS if nexus.get(flag) is not False]
        if exchanging:
            # what `seed nexus export` and `import` need of the manifest, so a pack the strict audit passes can be used
            if "conversion_profile" not in nexus:
                problems.append(f"{label}: nexus_compatibility turns avatar exchange on ({', '.join(exchanging)}) but "
                                "names no conversion_profile, so no avatar can enter or leave this world: name one "
                                "(seed/profiles/<id>.yaml), or set both switches to false")
            world_id = data.get("world_id")
            if not isinstance(world_id, str) or not EXCHANGE_ID_RE.match(world_id):
                problems.append(f"{label}: world_id must match [a-z0-9][a-z0-9_.-]{{0,63}} to exchange avatars "
                                "(nexus_compatibility turns exchange on)")
        if "partners" in nexus:
            problem = partner_problem(nexus["partners"], data.get("world_id"))
            if problem:
                problems.append(f"{label}: nexus_compatibility.partners {problem}, so Nexus cannot read this world "
                                "pack")
        if "conversion_profile" not in nexus:
            continue
        problem = profile_check(nexus["conversion_profile"])
        if problem:
            problems.append(f"{label}: {problem}")
    return problems


def _run_audit_report(root: Path, pack: PackRoot, strict: bool, max_zones: int | None,
                      limits: ValidationLimits | None, profile_check: ProfileCheck | None = None) -> AuditReport:
    """`run_audit_report` once the audit root is open: the zones are found, looked at and read through `pack`."""
    discovery: list[str] = []
    try:
        zone_dirs = find_zone_dirs(root, discovery, max_zones=max_zones,
                                   meter=Meter(limits) if limits is not None else None, pack=pack)
    except BudgetSpent as spent:
        return AuditReport(f"audit could not run: {spent}", 2)
    session = ValidationSession(limits)
    out = _ReportBuffer(limits.max_report_bytes if limits is not None else None)
    for line in ("# World-pack validation", "",
                 "Every zone must match the Seed formats exactly (kernel/runtime/README.md). Zones with errors refuse to run.", ""):
        out.add(line)
    failed = found = 0
    stopped_after: int | None = None
    for index, d in enumerate(zone_dirs):
        zone = None
        try:
            zone = load_zone_at(d, boundary=pack, limits=limits, session=session)
            errs, total = zone.errors, zone.error_total
        except SystemExit as e:
            errs = [str(e)]
            total = 1
        except OSError as e:
            errs = [f"{e.filename or d}: cannot be read ({e.strerror or type(e).__name__})"]
            total = 1
        except Exception as e:      # whatever else a hostile or broken zone provokes: that zone fails, the audit goes on
            errs = [f"internal error while validating this zone ({type(e).__name__})"]
            total = 1
        rr = root if Path(root).is_absolute() else Path(os.getcwd()) / root
        label = Path(*Path(d).parts[len(Path(rr).parts):]).as_posix() or "."
        if total:
            failed += 1
            found += total
            out.add(f"## ✗ {safe_line(label)}（{total} errors）")
            for e in errs:
                out.add(f"- {safe_line(e)}")
            if total > len(errs):
                out.add(f"- … {total - len(errs)} more errors are not listed")
        else:
            out.add(f"## ✓ {safe_line(label)}")
        out.add("")
        if zone is not None and zone.stopped:
            stopped_after = index
            break
    if stopped_after is not None:
        left = len(zone_dirs) - stopped_after - 1
        failed += 1
        found += 1
        out.add("## ✗ audit stopped")
        out.add(f"- the work of this audit passed its budget; {left} more zones were not validated")
        out.add("")
    profile_problems = _profile_problems(session, root, profile_check) if profile_check is not None else []
    if profile_problems:
        failed += 1
        found += len(profile_problems)
        out.add("## ✗ nexus conversion profile")
        for e in profile_problems:
            out.add(f"- {safe_line(e)}")
        out.add("")
    if discovery:
        failed += 1
        found += len(discovery)
        out.add("## ✗ discovery")
        for e in discovery:
            out.add(f"- {safe_line(e)}")
    if not zone_dirs:
        out.add("no zones found (a zone is a directory with environment.yaml)")
    code = 1 if strict and (failed or not zone_dirs) else 0
    closing = (f"… the report reached its {limits.max_report_bytes if limits else 0}-byte limit and the lines after "
               f"this point are not listed; {failed} blocks with problems and {found} errors were found in all")
    return AuditReport(out.text(closing), code, len(zone_dirs), failed, found, out.truncated,
                       stopped_after is not None)


def run_audit(root: Path, strict: bool = False, max_zones: int | None = None,
              limits: ValidationLimits | None = None, profile_check: ProfileCheck | None = None) -> tuple[str, int]:
    """`run_audit_report` as (report text, exit status): 0 passed, 1 a zone failed (or none found, in
    strict mode), 2 the audit could not start."""
    report = run_audit_report(root, strict, max_zones, limits, profile_check)
    return report.text, report.code


def audit(root, rel: str = ".", *, strict: bool = False, limits: ValidationLimits | None = ValidationLimits(),
          max_zones: int | None = None, profile_check: ProfileCheck | None = None) -> AuditReport:
    """Validate every zone below `rel` (a `/`-separated path below the pack root `root`, `.` for all of it): the report
    and its counters (see AuditReport). `root` is a PackRoot, or a path that is opened for this call; the directory
    audited is reached from it without following a link. `limits` defaults to the budgets the command line uses."""
    owned = None
    if not isinstance(root, PackRoot):
        try:
            root = owned = PackRoot.open(root)
        except OSError:
            return AuditReport(f"audit root not found: {safe_line(root)}", 2)
    try:
        try:
            target = root.sub(rel) if rel not in (".", "") else None
        except OSError:
            return AuditReport(f"audit root not found: {safe_line(rel)}", 2)
        try:
            return run_audit_report(target if target is not None else root, strict, max_zones, limits, profile_check)
        finally:
            if target is not None:
                target.close()
    finally:
        if owned is not None:
            owned.close()
