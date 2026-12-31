"""The zones of a whole world pack, as a shared world needs them (RFC-0003): every zone, by its zone id.

    from theseed.world import zones_of_pack
    zones, lock = zones_of_pack("path/to/pack")      # {"zone-a": Zone, "zone-b": Zone}, the pack's lock

A shared world is one world pack: every zone of the pack is loaded and validated (the same call the audit makes), the
whole pack is checked as `seed audit --strict` checks it across zones (shared flags and `<zone_id>/<flag>` references,
`cross_zone_validate`; a directory the walk could not read or a link it does not follow), and a zone that states no
zone id, two zones that state the same one, zones read with two manifests (a root above two packs), or a pack with
no zone at all is refused. The walk and the loads are bounded as the audit's are (`ValidationLimits()`). The pack
lock is the SHA-256 of every file read through the pack root, the `{"files": {path: "sha256:<hex>"}}` a save stores.
"""

from __future__ import annotations

import os
from pathlib import Path

from theseed.core.errors import BudgetSpent
from theseed.core.limits import Meter, ValidationLimits
from theseed.core.text import safe_line
from theseed.core.types import Zone
from theseed.fs import PackRoot
from theseed.pack import find_zone_dirs, load_zone_at
from theseed.pack.analysis import (cross_zone_validate, main_cycle_lengths,  # noqa: F401 - these two for a shared world
                                   public_npc_problems)
from theseed.pack.loader import ValidationSession


class PackZonesError(ValueError):
    """A pack that cannot be a shared world: no zone, a zone without a zone id, two zones with one id, zones of two
    manifests, a pack the strict audit refuses across its zones. Its message is one printable line (`safe_line`): it
    holds names from the pack."""

    def __init__(self, message: str):
        super().__init__(safe_line(message))


def zone_id_of(zone: Zone) -> str | None:
    """The zone id a zone states: `environment.yaml`'s `zone_id`, else the README's; None when it states none."""
    env = zone.env if isinstance(zone.env, dict) else {}
    zid = env.get("zone_id") if isinstance(env, dict) else None
    if isinstance(zid, str) and zid:
        return zid
    meta = zone.readme_meta if isinstance(zone.readme_meta, dict) else {}
    zid = meta.get("zone_id")
    return zid if isinstance(zid, str) and zid else None


def zones_of_pack(pack_root, warnings: list[str] | None = None,
                  unfinished: list[str] | None = None, *, solo: Zone | None = None) -> tuple[dict[str, Zone], dict]:
    """(zones by zone id, the pack lock) of the whole world pack at `pack_root`. Every zone below the root is loaded and
    validated (PackZonesError when one does not match the Seed formats): a shared world needs all of them, so one
    invalid zone fails the load. A zone that states no zone id (`environment.yaml` or the README), two zones with one id, a
    pack with no zone at all, a pack that fails the checks `seed audit --strict` makes across its zones (a shared flag
    whose owner is no zone of the pack or does not declare it, a `<zone_id>/<flag>` reference to no shared flag of the
    pack, a flag or an NPC whose prerequisites include both flags of an exclusive pair), a walk that found a directory it could not read or a link it does not follow or that passed the walk's
    budget, or zones read with two manifests (each zone is read with the nearest world-pack.yaml above it: a root above
    two packs holds two worlds, whatever their `world_id`), raises PackZonesError. What does not stop the load is added to
    `warnings` when it is given: each zone's own (`Zone.warnings`, after `zones/<zone_id>: `), then the pack's (a public
    name that holds another zone's NPC, and a name that gives away an NPC who may not appear yet: the strict audit fails
    for that one, a world that is played goes on).

    Only for a solo save, a single unnamed zone may go by the empty key.

    A check of the prerequisites that passed its work budget before its end leaves open whether the pack is one the strict
    audit takes (which fails for it). It is said to whoever listens, in `unfinished`, else in `warnings`, and is theirs to
    judge; when neither is given it raises PackZonesError: it never passes for a check that found nothing."""
    root = Path(pack_root if pack_root is not None else os.getcwd())
    with PackRoot.open(root) as pack:
        pack.record_reads()
        discovery: list[str] = []
        try:
            found = find_zone_dirs(pack.path, discovery, meter=Meter(ValidationLimits()), pack=pack)
        except BudgetSpent as spent:
            raise PackZonesError(f"the pack cannot be walked whole: {spent}") from None
        if discovery:
            raise PackZonesError(f"the pack cannot be walked whole: {discovery[0]}")
        zones: dict[str, Zone] = {}
        manifest: Path | None = None
        session = ValidationSession(ValidationLimits())
        for directory in sorted(found):
            zone = load_zone_at(directory, pack, limits=ValidationLimits(), session=session)
            if not zone.valid:
                why = zone.errors[0] if zone.errors else "it does not match the Seed formats"
                raise PackZonesError(f"zone {directory.name} does not match the Seed formats: {why}")
            if manifest is None:
                manifest = zone.root
            elif zone.root != manifest:
                raise PackZonesError(f"zone {directory.name} is read with the manifest of "
                                     f"{_below(zone.root, pack.path)}, another zone with the one of "
                                     f"{_below(manifest, pack.path)}: a shared world is one world pack (give the "
                                     "directory of one pack)")
            zid = zone_id_of(zone)
            if zid is None and solo is not None and (zone.path == solo.path or zone_id_of(solo) is not None):
                zid = ""
            if zid is None:
                raise PackZonesError(f"zone {directory.name} states no zone_id (environment.yaml or README.md): a "
                                     "shared world needs one for every zone")
            if zid in zones:
                raise PackZonesError(f"two zones of the pack state the zone id {zid!r}: a shared world needs one id "
                                     "for every zone")
            zones[zid] = zone
        if not zones:
            raise PackZonesError("the pack holds no zone")
        found = warnings if warnings is not None else []
        found += [f"zones/{zid}: {warning}" for zid in sorted(zones) for warning in zones[zid].warnings]
        open_still = [f"zones/{zid}: {note}" for zid in sorted(zones) for note in zones[zid].unfinished]
        issues = cross_zone_validate(list(zones.values()), ValidationLimits(), found, early=found,
                                     unfinished=open_still, check_tiers=False)
        if issues:
            raise PackZonesError(f"the pack fails the checks across its zones ({len(issues)}): {issues[0]}")
        listener = unfinished if unfinished is not None else warnings
        if open_still and listener is None:
            raise PackZonesError(_not_known(open_still))
        if listener is not None:
            listener += [note for note in open_still if note not in listener]      # (a zone's own is a warning of it too)
        lock = {"files": dict(sorted((pack.reads or {}).items()))}
    roster = frozenset(zones)
    for zone in zones.values():
        zone.pack_zone_ids = roster
    return zones, lock


def _not_known(unfinished: list[str]) -> str:
    return f"whether the pack passes the checks across its zones is not known: {unfinished[0]}"


def pack_of_zone(zone: Zone, warnings: list[str] | None = None) -> dict[str, Zone]:
    """Every zone (by zone id) of the pack `zone` was read with, for a pack that declares `shared_flags`: a zone of one
    is played only with the whole pack loaded and checked (RFC-0002 §2.4), since any zone may declare the pair that
    refuses a flag here. PackZonesError, saying why the whole pack is needed, when it is not one `zones_of_pack` takes
    or cannot be read, or when a check of it was not made to its end. `warnings` as `zones_of_pack` takes it."""
    unfinished: list[str] = []
    try:
        zones = zones_of_pack(zone.root, warnings, unfinished)[0]
        if unfinished:
            raise PackZonesError(_not_known(unfinished))
        return zones
    except (PackZonesError, SystemExit) as failure:
        why = str(failure)
    except OSError as failure:
        why = f"it cannot be read ({failure.strerror or type(failure).__name__})"
    raise PackZonesError(f"the world pack declares shared_flags, so every zone of it must load: {why}")


def _below(path: Path, root: Path) -> str:
    """`path` as the pack root spells it ("." for the root itself), for a message."""
    try:
        rel = Path(path).relative_to(root).as_posix()
    except ValueError:
        return str(path)
    return rel if rel not in ("", ".") else "."


def pack_world_id(zones: dict[str, Zone]) -> str | None:
    """The `world_id` of the pack's manifest (from its first zone, in name order), or None when it states none."""
    for zid in sorted(zones):
        manifest = zones[zid].world if isinstance(zones[zid].world, dict) else {}
        wid = manifest.get("world_id")
        if isinstance(wid, str):
            return wid
    return None
