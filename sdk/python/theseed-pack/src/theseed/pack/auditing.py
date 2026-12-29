"""Auditing a pack: every zone below a root found, validated, and reported in one bounded report."""

from __future__ import annotations

import os
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Callable

from theseed.core.errors import BudgetSpent
from theseed.core.limits import Meter, ValidationLimits
from theseed.core.text import safe_line
from theseed.fs.access import PackRoot, lexists_beneath, scan_beneath

from .analysis import PREREQUISITE_NOTE, cross_pack_validate, rules_that_do_not_wait, titles_too_soon, zone_identity_of
from .loader import ValidationSession, load_zone_at
from .places import taken_as_hidden
from .triggers import flags_without_trigger, triggers_not_told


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


def _below(root: Path, directory: Path) -> str:
    """`directory` as a report names it: its path below the audit root (`packs/one`), else its name (the audit root
    itself, or a pack around it)."""
    root = root if Path(root).is_absolute() else Path(os.getcwd()) / root
    try:
        rel = Path(directory).relative_to(root).as_posix()
    except ValueError:
        rel = "."
    return rel if rel != "." else Path(directory).name or str(directory)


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
    warnings: int = 0       # warnings listed (a prerequisite analysis, of a zone or across zones, that passed its work
    #                         budget; a publicly known name that holds another zone's NPC): they never change `code`, strict or not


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
                      limits: ValidationLimits | None = None, profile_check: ProfileCheck | None = None, *,
                      serving: bool = False) -> AuditReport:
    """Validate every zone below `root`: the report and the counters (see AuditReport).

    The zones of one audit share a ValidationSession, so a manifest is parsed once and the YAML, the entries
    and the bytes of the whole audit are bounded by one budget each (the walk that finds the zones has an
    entry budget of its own; spending it, or the depth cap, is an audit that could not run: status 2). With
    limits the report is accumulated under a byte cap while the counters keep the full totals; without them
    nothing is capped. `root` is a path, opened here once for the whole audit, or a PackRoot that is open already:
    every zone of the audit is found, looked at and read through that one descriptor. `serving` asks what a server
    asks of a pack it runs: a name that gives an NPC away too soon (`_early_names`) is a warning then, not an error. With
    `profile_check`, the conversion profile every world-pack.yaml of the audit names is checked too: one it refuses is a failed
    block ("## ✗ nexus conversion profile"), so `--strict` exits 1.
    """
    if isinstance(root, PackRoot):
        return _run_audit_report(root.path, root, strict, max_zones, limits, serving, profile_check)
    try:
        pack = PackRoot.open(root)
    except OSError:
        return AuditReport(f"audit root not found: {safe_line(root)}", 2)
    with pack:
        return _run_audit_report(root, pack, strict, max_zones, limits, serving, profile_check)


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
                      limits: ValidationLimits | None, serving: bool = False,
                      profile_check: ProfileCheck | None = None) -> AuditReport:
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
    failed = found = warned = named = 0
    stopped_after: int | None = None
    cut_short = False                              # whether a search was given up before its end
    for_authors: list[str] = []               # what an author may want to know of a zone that is in order
    loaded: list = []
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
        notes = [*zone.warnings, *(rules_that_do_not_wait(zone, limits) if not total else [])] if zone is not None else []
        if total:
            failed += 1
            found += total
            out.add(f"## ✗ {safe_line(label)}（{total} errors）")
            for e in errs:
                out.add(f"- {safe_line(e)}")
            if total > len(errs):
                out.add(f"- … {total - len(errs)} more errors are not listed")
        elif notes:
            out.add(f"## ⚠ {safe_line(label)}（{len(notes)} warnings）")
        else:
            out.add(f"## ✓ {safe_line(label)}")
        for note in notes:
            out.add(f"- warning: {safe_line(note)}")
        if zone is not None and zone.valid:
            for_authors += [f"- note: {label}/README.md: {note}" for note in taken_as_hidden(zone.readme_body or "")]
            for_authors += [f"- suggestion: {label}/{note}" for note in (*flags_without_trigger(zone), *triggers_not_told(zone))]
        warned += len(notes)
        cut_short = cut_short or zone is not None and bool(zone.unfinished)
        out.add("")
        if zone is not None:
            loaded.append(zone)
        if zone is not None and zone.stopped:
            stopped_after = index
            break
    if stopped_after is None:
        across: list[str] = []
        public: list[str] = []
        together: list[str] = []                   # what is wrong only where every zone is one world
        unfinished = [f"zones/{zone.zone_dir.name}: {note}" if hasattr(zone, "zone_dir") else note
                      for zone in loaded for note in zone.unfinished]
        shared_issues = cross_pack_validate(loaded, limits, across, lambda pack_root: _below(root, pack_root), public,
                                            public if serving else None, unfinished, None if serving else together)
        if not serving:                            # (a server plays the pack loaded whole: nothing of this is true there)
            # Only an author audit: older packs and saves may use these ids. Graphs use "/" for zone/flag.
            for zone in loaded:
                zid = zone_identity_of(zone)
                if zone.valid and zid and ("/" in zid or any(unicodedata.category(c) in ("Cc", "Cf") for c in zid)):
                    shared_issues.append(f"{_below(root, zone.path)}: zone_id must not contain '/' or control or format characters")
            public += titles_too_soon(loaded, limits)
        if shared_issues:
            failed += 1
            found += len(shared_issues)
            out.add("## ✗ shared flags")
            for issue in shared_issues:
                out.add(f"- {safe_line(issue)}")
            out.add("")
        if unfinished:                             # nothing wrong was found there, and nobody can say that nothing is
            if strict:
                failed += 1
                found += len(unfinished)
            else:
                warned += len(unfinished)
            out.add(f"## {'✗' if strict else '⚠'} checks that were not finished")
            for note in unfinished:
                out.add(f"- {'' if strict else 'warning: '}{safe_line(note)}")
            out.add("")
        cut_short = cut_short or bool(unfinished)
        if across:
            warned += len(across)
            out.add("## ⚠ prerequisites across zones")
            for note in across:
                out.add(f"- warning: {safe_line(note)}")
            out.add("")
        if together:
            warned += len(together)
            out.add("## ⚠ played as one shared world")
            for note in together:
                out.add(f"- warning: {safe_line(note)}")
            out.add("")
        if public:
            named = len(public)
            out.add("## ⚠ names of NPCs")
            for note in public:
                out.add(f"- warning: {safe_line(note)}")
            out.add("")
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
    if for_authors:                                   # after all that is wrong, for a report has an end: none of it is
        out.add("")
        out.add("## for the author")
        for note in for_authors:
            out.add(safe_line(note))
    if not zone_dirs:
        out.add("no zones found (a zone is a directory with environment.yaml)")
    if cut_short:
        out.add("")
        out.add(f"Note: {PREREQUISITE_NOTE}.")
    code = 1 if strict and (failed or not zone_dirs) else 0
    closing = (f"… the report reached its {limits.max_report_bytes if limits else 0}-byte limit and the lines after "
               f"this point are not listed; {failed} blocks with problems and {found} errors were found in all")
    return AuditReport(out.text(closing), code, len(zone_dirs), failed, found, out.truncated,
                       stopped_after is not None, warned + named)


def run_audit(root: Path, strict: bool = False, max_zones: int | None = None,
              limits: ValidationLimits | None = None, profile_check: ProfileCheck | None = None) -> tuple[str, int]:
    """`run_audit_report` as (report text, exit status): 0 passed, 1 a zone failed (or none found, in
    strict mode), 2 the audit could not start."""
    report = run_audit_report(root, strict, max_zones, limits, profile_check=profile_check)
    return report.text, report.code


def audit(root, rel: str = ".", *, strict: bool = False, limits: ValidationLimits | None = ValidationLimits(),
          max_zones: int | None = None, serving: bool = False, profile_check: ProfileCheck | None = None) -> AuditReport:
    """Validate every zone below `rel` (a `/`-separated path below the pack root `root`, `.` for all of it): the report
    and its counters (see AuditReport). `root` is a PackRoot, or a path that is opened for this call; the directory
    audited is reached from it without following a link. `limits` defaults to the budgets the command line uses; `serving` is
    as `run_audit_report` takes it."""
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
            return run_audit_report(target if target is not None else root, strict, max_zones, limits,
                                    serving=serving, profile_check=profile_check)
        finally:
            if target is not None:
                target.close()
    finally:
        if owned is not None:
            owned.close()
