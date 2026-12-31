"""The cross-file analysis of a zone: identities, flags, phases, NPC requirements, routines and personas."""

from __future__ import annotations

from collections import deque
from heapq import merge

from theseed.core.ids import NAME_RE, WINDOWS_DEVICE_STEMS
from theseed.core.limits import ValidationLimits
from theseed.core.text import _NameSet, _list_text, _show, legacy_name_key as fold_name, name_in, names_of, tells_of, visible_form
from theseed.core.types import Zone

from .events import EVENTS_DIR, afterwards_problems, event_problems, event_refs, event_texts
from .fields import _strs
from .foes import foe_problems, foe_refs, foe_texts
from .living import living_problems, told_texts
from .trades import MAX_LISTED, PACK_TRADES, TRADES_FILE, trade_problems, trade_refs, trade_texts, trades_across
from .places import extract_places, hidden_places, names_too_short, notes_on_places, opening
from .ways import Ways


class _AnalysisStop(Exception):
    """A budget of the cross-file analysis is spent; the message is the one error that says so."""


class _StepsSpent(_AnalysisStop):
    """The step budget of the prerequisite analysis (`max_graph_steps`) is spent."""


#: what a warning of the prerequisite analysis says, beside it (`seed audit`, `seed validate`)
PREREQUISITE_NOTE = ("warnings do not stop a zone from running: the search for mutually exclusive prerequisites passed "
                     "its work budget, so a flag or an NPC that can never unlock may not be listed")


def warnings_note(warnings) -> str:
    """What is said beneath a list of warnings: that nothing stops for them and, when a search among them was not finished,
    what may be missing."""
    return PREREQUISITE_NOTE if any("steps:" in warning for warning in warnings) else "warnings do not stop a zone from running"


def _diagnostic_sink(errors: list[str], limits: ValidationLimits | None):
    """`errors.append`; with limits, the same call, but the analysis stops at `max_diagnostics`.

    Diagnostics are bounded while they are generated: a zone that could produce millions of
    "mutually exclusive" lines never gets to build them.
    """
    if limits is None:
        return errors.append
    room, used = limits.max_diagnostics, 0

    def add(message: str) -> None:
        nonlocal used
        if used >= room:
            raise _AnalysisStop(f"more than {room} cross-file problems were found: the rest are not listed "
                                "(the analysis stops there so that one validation stays bounded)")
        used += 1
        errors.append(message)

    return add


#: the flags of the longest prerequisite loop a bounded validation writes out whole
MAX_LOOP_SHOWN = 40


#: how one flag comes to need another in a loop, and what is added when one of them has no trigger
_VIA = "via requires_flags / appears_when of npc_present"
_UNTOLD_TOO = (" (a flag without a trigger also needs what its quest waits for before it is told of: prerequisites, requires_flags, an "
               "NPC its title names)")


def _untold_too(loop: list[str], direct: dict[str, set[str]]) -> str:
    """What is added to a loop that is none by what its rules ask alone (`direct`)."""
    return "" if all(b in direct.get(a, ()) for a, b in zip(loop, loop[1:])) else _UNTOLD_TOO


_PAIRS_LEFT = "the mutually exclusive prerequisites across zones were not all looked for"


def _loop_text(loop: list[str], limits: ValidationLimits | None) -> str:
    """A prerequisite loop as text (its first flag again at its end), whole (RFC-0002 §2.5: whoever mends it has to see every
    flag of it); with limits one of more than MAX_LOOP_SHOWN flags keeps both ends, and says how many it leaves out."""
    if limits is None or len(loop) - 1 <= MAX_LOOP_SHOWN:
        return " → ".join(loop)
    return " → ".join(loop[:6]) + f" → … ({len(loop) - 11} more) … → " + " → ".join(loop[-5:])


def zone_identity_of(zone: Zone) -> str | None:
    """The zone id a zone states (`environment.yaml`'s zone_id, else the README's), or None when it states none."""
    env = zone.env if isinstance(zone.env, dict) else {}
    zid = env.get("zone_id") or (zone.readme_meta or {}).get("zone_id")
    return zid if isinstance(zid, str) else None


def shared_flags_of(zone: Zone) -> dict[str, str]:
    """The manifest's optional `shared_flags`: flag name -> owner zone id (empty when the pack declares none)."""
    manifest = zone.world if isinstance(zone.world, dict) else {}
    block = manifest.get("shared_flags")
    out: dict[str, str] = {}
    if isinstance(block, dict):
        for name, spec in block.items():
            owner = spec.get("owner") if isinstance(spec, dict) else None
            if isinstance(name, str) and isinstance(owner, str):
                out[name] = owner
    return out


def near_of(zone: Zone) -> tuple[str, ...]:
    """The zones one step away, as the README's optional `near` lists them (() when it lists none)."""
    named = (zone.readme_meta or {}).get("near")
    return tuple(z for z in named if isinstance(z, str)) if isinstance(named, list) else ()


def _zone_label(zone: Zone) -> str:
    """A zone as a message names it: its directory below the pack root (`zones/zone-a`), else its directory name."""
    try:
        return zone.path.relative_to(zone.root).as_posix()
    except (ValueError, AttributeError, TypeError):
        return getattr(zone.path, "name", str(zone.path))


def _qualified_refs(zone: Zone):
    """Every `<zone_id>/<flag>` reference of a zone: (where, the reference) for each in a flag rule's
    `requires_flags` / `requires_any_flags` / `excludes_flags`, in an NPC's `appears_when`, in a quest's `until_flags`, and in its `prerequisites` when it is a shared flag's
    (any other text there is words for the reader)."""
    shared = {f"{owner}/{flag}" for flag, owner in shared_flags_of(zone).items() if owner != zone_identity_of(zone)}
    for q in zone.quests:
        for ref in _flags_named(q.meta.get("prerequisites"), shared):
            yield f"quests/{q.path.name}: prerequisites", ref
        for ref in q.until_flags:
            if "/" in ref:
                yield f"quests/{q.path.name}: until_flags", ref
        for rname, r in q.rules.items():
            for k in ("requires_flags", "requires_any_flags", "excludes_flags"):
                for ref in r.get(k, []):
                    if isinstance(ref, str) and "/" in ref:
                        yield f"quests/{q.path.name}: flag_rules.{rname}.{k}", ref
    for n in zone.npcs:
        for ref in (*n.waits_for, *n.until_flags):
            if isinstance(ref, str) and "/" in ref:
                yield f"npcs/{n.path.name}: appears_when", ref
        for period in n.periods:
            for ref in period.when_flags:
                if "/" in ref:
                    yield f"npcs/{n.path.name}: periods.{period.id}.when_flags", ref
    yield from ((where, ref) for where, ref in (*event_refs(zone), *foe_refs(zone), *trade_refs(zone)) if "/" in ref)


def nested_packs(zones: list[Zone]) -> list[str]:
    """A message for each world pack that lies inside another one, among the packs `zones` were read with (each zone is
    read with the nearest world-pack.yaml above it, its `root`): the zones of the two are never one world, so
    `zones_of_pack` takes neither the outer pack nor a zone of it that needs the whole pack. Packs side by side in a
    directory that is no pack are none of this."""
    roots = sorted({zone.root for zone in zones if zone.world and zone.root is not None}, key=str)
    out = []
    for inner in roots:
        outer = [root for root in roots if root != inner and root in inner.parents]
        if outer:
            holder = max(outer, key=lambda root: len(root.parts))
            out.append(f"the world pack {_show(holder.name or str(holder))} holds another world pack at "
                       f"{_show(inner.relative_to(holder).as_posix())} (it has a world-pack.yaml of its own): keep one "
                       "world pack outside the directory of another")
    return out


#: how many zones of one main cycle length `main_cycle_lengths` names
CYCLE_ZONES_NAMED = 5


def main_cycle_lengths(zones: list[Zone]) -> str:
    """"" when the main cycle of every zone lasts as long, else the lengths with the zones of each, shortest first. A
    zone's main cycle is the one it runs on: the first of its `cycles`, or the default day (1,440 minutes) of a zone
    that declares none."""
    by_length: dict[int, list[str]] = {}
    for zone in zones:
        length = sum(phase.minutes for phase in zone._primary)      # type: ignore[attr-defined]
        by_length.setdefault(length, []).append(_show(zone_identity_of(zone) or _zone_label(zone)))
    if len(by_length) < 2:
        return ""
    parts = []
    for length, names in sorted(by_length.items()):
        more = f" and {len(names) - CYCLE_ZONES_NAMED} more" if len(names) > CYCLE_ZONES_NAMED else ""
        parts.append(f"{length} minutes in {', '.join(sorted(names)[:CYCLE_ZONES_NAMED])}{more}")
    return "; ".join(parts)


def cross_pack_validate(zones: list[Zone], limits: ValidationLimits | None = None,
                        warnings: list[str] | None = None, name_of=None, public: list[str] | None = None,
                        early: list[str] | None = None, unfinished: list[str] | None = None,
                        together: list[str] | None = None) -> list[str]:
    """`cross_zone_validate` of every world pack among `zones` on its own (RFC-0002 §2.5): the zones read with one
    world-pack.yaml (`Zone.root`) are one pack, so packs side by side may state the same zone id, and none refers to a
    zone of another; the zones read with none are one group, as they always were. A pack that lies inside another is
    looked for among all of them (`nested_packs`). With one group the messages are `cross_zone_validate`'s own; with more
    each says which pack it is of (`name_of(root)`, its directory's name without one). With `limits` the steps of the
    searches are counted over all the packs together."""
    groups: dict[object, list[Zone]] = {}
    for zone in zones:
        groups.setdefault(zone.root if zone.world else None, []).append(zone)
    if len(groups) < 2:
        return cross_zone_validate(zones, limits, warnings, public=public, early=early, unfinished=unfinished,
                                   together=together)
    out = nested_packs(zones)
    charge = _step_counter(limits, "these world packs'")
    for root in sorted(groups, key=lambda root: (root is None, str(root))):
        found: list[str] = []
        named: list[str] = []
        sooner: list[str] | None = None if early is None else []
        stopped: list[str] | None = None if unfinished is None else []
        joined: list[str] | None = None if together is None else []
        issues = cross_zone_validate(groups[root], limits, found, charge=charge, public=named, early=sooner,
                                     unfinished=stopped, together=joined)
        where = "zones without a world-pack.yaml: " if root is None else \
            f"world pack {_show(name_of(root) if name_of is not None else root.name or str(root))}: "
        out += [where + issue for issue in issues]
        if warnings is not None:
            warnings += [where + note for note in found]
        if (told := public if public is not None else warnings) is not None:
            told += [where + note for note in named]
        if early is not None:
            early += [where + note for note in sooner]
        if unfinished is not None:
            unfinished += [where + note for note in stopped]
        if together is not None:
            together += [where + note for note in joined]
    return out


def _pack_trade_problems(by_id: dict[str, Zone]):
    """What only the whole pack shows of the trades of its own file: a zone that is not there, a zone that has one of the same id, and days
    of two lengths for what is counted by the day."""
    every = {trade.id: trade for zone in by_id.values() for trade in zone.pack_trades}
    for trade in every.values():
        for zid in [zid for zid in trade.zones if zid not in by_id][:MAX_LISTED]:
            yield True, f"{PACK_TRADES}: {trade.id}.zones: {_show(zid)} is not a zone of this world pack"
        there = [zone for zid, zone in by_id.items() if not trade.zones or zid in trade.zones]
        if trade.daily is not None and (lengths := main_cycle_lengths([zone for zone in there if zone.valid])):
            yield True, f"{PACK_TRADES}: {trade.id}.daily: a day is not as long in every zone where it is ({lengths})"
        own = [zone for zone in there if any(other.id == trade.id and not other.everywhere for other in zone.trades)]
        for zone in own[:MAX_LISTED]:
            yield False, f"{_zone_label(zone)}/{TRADES_FILE}: {trade.id} is there in place of the one of that id of {PACK_TRADES}; as it is, unless you mean it"


def _told_to_all(zones, charge):
    """Of what everybody is told of wherever they are, the lines of `newcomer.carries` and the things of items.yaml, what speaks of an NPC
    who is not always there, one after another: there may be thousands of things and as many people, so whoever asks says when it is enough."""
    lines = {line: None for zone in zones for line in zone.carries}
    things = {key: item for zone in zones for key, item in (zone.items or {}).items()}
    if not lines and not things:
        return
    said = {line: fold_name(line) for line in lines}
    texts = {key: fold_name(" ".join((item.name, item.unit, item.about, *item.aliases))) for key, item in things.items()}
    every = "\n".join((*said.values(), *texts.values()))
    for zone in zones:
        for npc in zone.npcs:
            names = names_of(npc) if _conditional(npc) else ()
            charge(1 + len(names) * (1 + len(every) // 1000))
            if not any(name in every for name in names):
                continue
            charge(len(said) + len(texts))
            whom = f"{_show(npc.name)} ({_zone_label(zone)}/npcs/{npc.path.name}), who is not always there (appears_when)"
            for text in said.values():
                if any(name_in(name, text) for name in names):
                    yield f"world-pack.yaml newcomer.carries speaks of {whom}: everybody has these things from the first turn; leave them out of it"
            for key, text in texts.items():
                if any(name_in(name, text) for name in names):
                    yield f"items.yaml: items.{key} speaks of {whom}: a thing is told of wherever somebody has it; leave them out of it"


def cross_zone_validate(zones: list[Zone], limits: ValidationLimits | None = None,
                        warnings: list[str] | None = None, *, charge=None, public: list[str] | None = None,
                        early: list[str] | None = None, unfinished: list[str] | None = None,
                        together: list[str] | None = None, check_tiers: bool = True) -> list[str]:
    """Checks over a whole world pack (`seed audit --strict`, RFC-0002 §2.5): a zone id is stated by one valid zone
    only (a zone that fails its own validation is reported there, and not counted again here); a
    pack that uses `shared_flags` or any `<zone_id>/<flag>` reference states a zone id in every zone; every shared
    flag's owner is a zone that declares it; every `<zone_id>/<flag>` reference names a zone that exists and a
    shared flag its owner declares; the main cycles of a pack that declares `shared_flags` last as long in every zone
    (`main_cycle_lengths`); no prerequisite loops across zones; and no flag or NPC needs, across zones, both
    flags of an exclusive pair (`cross_zone_prerequisites`); no NPC marked `publicly_known` gives away one who is not
    there yet, or one of its own zone who is not marked (`_public_npcs`, whose warnings go to `public`, or to `warnings`
    without it); no NPC who may appear sooner than one with a condition has a name that gives that one away (`_early_names`:
    errors, or added to `early` by a caller that runs the pack all the same, as a server does); and no other world pack
    lies inside this one (`nested_packs`). With `limits` the last two searches share one step
    budget; when it is spent the rest is not looked for, and `unfinished` says so (`warnings` without it): no error was
    found then, and that there is none is not known, so whoever needs that answer takes it for a no; `charge` is the caller's step counter, when it goes on over several packs
    (`cross_pack_validate`). What can be checked inside one zone (the flag is listed in shared_flags and its owner is the zone named) is reported by
    `cross_validate`; these are the checks that need the other zones. In a pack that declares no `shared_flags`, whose zones a
    single-player game plays one by one, a loop over the zones is one of a shared world alone: it goes to `together`, for a caller
    that says so (an audit), and is an error without it (a pack that is loaded whole)."""
    out: list[str] = []
    by_id: dict[str, Zone] = {}
    stated: dict[str, list[str]] = {}
    memories: dict[str, tuple[str, Zone]] = {}
    # Single-player loads can still play these packs: only a shared policy learns every zone's NPCs.
    tiers: dict[str, str] = {}
    homes: dict[str, Zone] = {}
    zone_dirs: dict[str, str] = {}
    for z in zones:
        # Only these personas keep memories directly under memory/<npc_id>, across zones.
        if z.valid:
            for p in z.personas:
                first = tiers.setdefault(p.npc_id, p.tier)
                if check_tiers and first != p.tier:
                    out.append(f"{_zone_label(z)}: NPC {_show(p.npc_id)} has tier {p.tier} here but {first} elsewhere")
                if p.tier in ("COMPANION", "WORLD_UNIQUE"):
                    other, home = memories.setdefault(p.npc_id.casefold(), (p.npc_id, z))
                    if other != p.npc_id:
                        out.append(f"NPC ids {_show(other)} ({_zone_label(home)}) and {_show(p.npc_id)} ({_zone_label(z)}) "
                                   "differ only in case and may share a memory directory")
            for npc in (z.npcs if check_tiers else ()):    # even a card without a persona inherits the tier declared in another zone
                home = homes.setdefault(npc.id, z)
                if tiers.get(npc.id) == "VENDOR" and zone_identity_of(home) != zone_identity_of(z):
                    out.append(f"VENDOR {_show(npc.id)} belongs to one zone but appears in "
                               f"{_zone_label(home)} and {_zone_label(z)}")
        zid = zone_identity_of(z)
        if zid is None:
            continue
        if z.valid:                  # a zone that fails reports its own errors; a repeat among valid zones is this one
            stated.setdefault(zid, []).append(_zone_label(z))
            if any(p.tier == "VENDOR" for p in z.personas):
                other = zone_dirs.setdefault(zid.casefold(), zid)
                if other != zid:
                    out.append(f"zone_id values {_show(other)} and {_show(zid)} differ only in case and may share a memory directory")
        by_id.setdefault(zid, z)
    duplicated = {zid for zid, where in stated.items() if len(where) > 1}
    out += nested_packs(zones)

    # A zone id is unique in a world pack, whether something names it or not.
    for zid in sorted(duplicated):
        out.append(f"zone id {_show(zid)} is stated by more than one zone ({', '.join(sorted(stated[zid]))}): a zone "
                   "id is unique in a world pack")
    # A pack that uses shared flags or qualified references needs a zone id in every zone.
    if any(shared_flags_of(z) for z in zones) or any(True for z in zones for _ in _qualified_refs(z)):
        for z in sorted(zones, key=_zone_label):
            if zone_identity_of(z) is None:
                out.append(f"{_zone_label(z)}: states no zone_id, which every zone needs when the world pack uses "
                           "shared_flags or <zone_id>/<flag> references")

    # The memory of an NPC of several zones fades by the main cycle: one length, or it fades at two speeds.
    lengths = main_cycle_lengths([z for z in zones if z.valid]) if any(shared_flags_of(z) for z in zones) else ""
    if lengths:
        out.append(f"the zones' main cycles are not of one length ({lengths}): a world pack that declares shared_flags "
                   "needs the same in every zone (the first of `cycles`; 1440 minutes in a zone that declares none)")

    reported: set[str] = set()

    def add(message: str) -> None:
        if message not in reported:
            reported.add(message)
            out.append(message)

    if warnings is not None:             # (a part of a pack is played as it is: a zone that is not there is none one can go to)
        nowhere = [(zone, z) for zone in by_id.values() for z in near_of(zone) if z not in by_id]
        warnings += [f"{_zone_label(zone)}/README.md: near: {_show(z)} is not a zone of this world pack; nobody is told of it" for zone, z in nowhere[:MAX_LISTED]]
        if len(nowhere) > MAX_LISTED:
            warnings.append(f"near: {len(nowhere) - MAX_LISTED} more are not zones of this world pack, and are not listed")
    try:
        for n, said in enumerate(_told_to_all(by_id.values(), _step_counter(limits, "this world pack's"))):
            if n == MAX_LISTED:
                add("items.yaml, or world-pack.yaml newcomer.carries: more of them speak of somebody who is not always there, and are not listed")
                break
            add(said)
    except _StepsSpent as stop:
        if (told := unfinished if unfinished is not None else warnings) is not None:
            told.append(f"{stop} (whether what everybody has speaks of somebody too soon was not all looked for)")
    for wrong, said in _pack_trade_problems(by_id):
        if wrong:
            add(said)
        elif warnings is not None:
            warnings.append(said)
    declared_by = {zid: {flag for q in zone.quests for flag in q.flags} for zid, zone in by_id.items()}
    for zid, zone in by_id.items():
        for flag, owner in shared_flags_of(zone).items():
            if owner in duplicated:
                continue
            if owner not in by_id:
                add(f"shared_flags.{flag}: owner {_show(owner)} is not a zone of this world pack")
            elif flag not in declared_by[owner]:
                add(f"shared_flags.{flag}: owner zone {_show(owner)} does not declare flag {_show(flag)}")
    for zid, zone in by_id.items():           # flag rules and NPCs' appears_when alike (RFC-0002 §2.5)
        shared = shared_flags_of(zone)
        for where, ref in _qualified_refs(zone):
            z, _, flag = ref.partition("/")
            if z in duplicated:
                continue
            if z not in by_id:
                add(f"zones/{zid}/{where}: zone {_show(z)} is not a zone of this world pack (referenced {_show(ref)})")
            elif shared.get(flag) == z:
                if flag not in declared_by[z]:
                    add(f"zones/{zid}/{where}: owner zone {_show(z)} does not declare flag {_show(flag)} (referenced "
                        f"{_show(ref)})")
    scopes = pack_ref_scopes({zid: zone for zid, zone in by_id.items() if zid not in duplicated})
    for zid, zone in by_id.items():                 # RFC-0003 §2.5: a pair across zones is of one scope too
        if zid in duplicated:
            continue
        rules: dict[str, dict] = {}
        for q in zone.quests:
            for f, r in q.rules.items():
                rules.setdefault(f, r)
        for q in zone.quests:
            for rname, r in q.rules.items():
                for ref in r.get("excludes_flags", []):
                    if isinstance(ref, str) and ref in scopes:
                        mine, theirs = flag_layer(rname, rules), scopes[ref]
                        if mine != theirs:
                            add(_scope_pair_text(f"zones/{zid}/quests/{q.path.name}: flag_rules.{rname}.excludes_flags",
                                                 rname, mine, ref, theirs))
        for where, ref in event_refs(zone):
            if scopes.get(ref) == "player":
                add(f"zones/{zid}/{where}: {_show(ref)} is a flag of one player: what moves an event is a flag of scope world (or a count)")
    # the loops and the pairs are looked for within one step budget
    charge = charge or _step_counter(limits, "this world pack's")
    spent = False
    loops: list[str] = []
    list_loop = _diagnostic_sink(loops, limits)
    try:
        _pack_loops({zid: zone for zid, zone in by_id.items() if zid not in duplicated}, charge, lambda loop, too: list_loop(
            f"circular flag prerequisites across zones ({_VIA}): "
            + _loop_text(loop, limits) + too), lambda flag: list_loop(
                f"zones/{flag.partition('/')[0]}: {_never_told_text(flag.partition('/')[2])}"))
    except _StepsSpent as stop:
        spent = True
        if (told := unfinished if unfinished is not None else warnings) is not None:
            told.append(f"{stop} (the circular and the mutually exclusive prerequisites across zones were not all "
                            "looked for)")
    except _AnalysisStop as full:
        loops.append(str(full))
    alone = together is not None and not any(shared_flags_of(z) for z in zones)
    if alone:
        together += [f"{message}: in a shared world, where every zone counts, it never can" for message in loops]
    else:
        for message in loops:
            add(message)
    for message in _world_ids_naming_personal_npcs([z for z in zones if z.valid], scopes):
        add(message)
    told = public if public is not None else warnings
    for message in _public_npcs([z for z in zones if z.valid], scopes, told if told is not None else []):
        add(message)
    try:
        whole = [z for z in zones if z.valid]
        for message in [*_early_names(whole, _step_counter(limits, "this world pack's")), *_announced_names(whole, scopes)]:
            if early is None:
                add(message)
            else:
                early.append(message)
    except _StepsSpent as stop:
        if (told := unfinished if unfinished is not None else warnings) is not None:
            told.append(f"{stop} (the names that tell of somebody too soon were not all looked for)")
    if warnings is not None:                      # one zone's own are said by that zone
        warnings.extend(trades_across([zone for zone in zones if zone.valid], None if limits is None else limits.max_graph_steps, unfinished))
        everyone = [(zone, n) for zone in zones if zone.valid for n in zone.npcs]
        for zone in zones:
            if zone.valid:
                warnings.extend(f"zones/{zone_identity_of(zone)}/README.md: {note}"
                                for note in _absent_in_places(zone, [(home, n) for home, n in everyone if home is not zone]))
                warnings.extend(f"zones/{zone_identity_of(zone)}/{note}" for note in _absent_in_living(
                    zone, [(home, n) for home, n in everyone if home is not zone]))
                warnings.extend(f"zones/{zone_identity_of(zone)}/{note}" for note in _afterwards_too_soon(
                    zone, [(home, n) for home, n in everyone if home is not zone], [z for z in zones if z.valid and z is not zone]))
    if any(_ends_anything(zone) for zone in by_id.values()):
        # a budget of its own: what it finds is an NPC who can never appear, and the steps the rest of a large pack
        # takes may not turn that error into a warning
        ends = _step_counter(limits, "this world pack's")
        try:
            whole = {zid: zone for zid, zone in by_id.items() if zid not in duplicated and zone.valid}
            _, notes = _until_problems(whole, ends, add if not alone else lambda message: together.append(       # (a zone with an error
                f"{message}: in a shared world, where every zone counts, it never can"))                         # of its own is not here)
            if notes and warnings is not None:                       # what one zone sees on its own is that zone's
                own = {key for zid, zone in whole.items() for key in _until_problems({zid: zone}, ends, lambda message: None)[1]}
                warnings.extend(message for key, message in notes.items() if key not in own)
        except _StepsSpent as stop:
            if (told := unfinished if unfinished is not None else warnings) is not None:
                told.append(f"{stop} (what until_flags ends too early was not all looked for)")
    whole = {zid: zone for zid, zone in by_id.items() if zid not in duplicated and zone.valid}
    if len(whole) > 1 and any(map(_chooses, whole.values())):      # a budget of its own, as for the ends: what it finds is an error
        try:                                                       # (a zone with one of its own is not among these)
            _choice_problems(whole, _step_counter(limits, "this world pack's"), add if not alone else lambda message: together.append(
                f"{message}: in a shared world, where every zone counts, it never can"))
        except _StepsSpent as stop:
            if (told := unfinished if unfinished is not None else warnings) is not None:
                told.append(f"{stop} (what can never be, whichever flag of requires_any_flags holds, was not all looked for)")
    if not spent:
        for message in cross_zone_prerequisites(zones, limits, unfinished if unfinished is not None else warnings,
                                                charge=charge):
            if alone:
                together.append(f"{message}: in a shared world, where every zone counts, it never can")
            else:
                add(message)
    return out


def _zone_rules(zone: Zone) -> dict[str, dict]:
    rules: dict[str, dict] = {}
    for q in zone.quests:
        for f, r in q.rules.items():
            rules.setdefault(f, r)
    return rules


def _world_ids_naming_personal_npcs(zones: list[Zone], scopes: dict[str, str]) -> list[str]:
    """RFC-0003 §2.3: a `scope: world` flag's id is public content, so it may not hold the id, the name or an alias of an
    NPC of the pack that appears to some players alone (its `appears_when` names a `player` scope flag, to begin or to end
    it, as `memory.appears_to_some` has it: a flag of its zone whose rule says no `scope: world`, or a `<zone_id>/<flag>`
    whose owner's rule does not). Names are compared folded (`fold_name`: NFKC, no invisible characters, no case; `name_in`: an end of
    a name that is a Latin letter or a digit on a word boundary, `_` and `-` being boundaries)."""
    personal = []
    for zone in zones:
        rules = _zone_rules(zone)
        for npc in zone.npcs:
            refs = [f for f in (*npc.waits_for, *npc.until_flags) if isinstance(f, str)]
            if any((scopes.get(f, "player") if "/" in f else flag_layer(f, rules)) == "player" for f in refs):
                names = []
                for name in (npc.id, npc.name, *npc.aliases):
                    if isinstance(name, str) and fold_name(name) and fold_name(name) not in names:
                        names.append(fold_name(name))
                personal.append((npc.id, _zone_label(zone), names))
    out = []
    if not personal:
        return out
    for zone in sorted(zones, key=_zone_label):
        for q in zone.quests:
            for flag, rule in q.rules.items():
                if not (isinstance(rule, dict) and rule.get("scope") == "world"):
                    continue
                said = fold_name(flag)
                for npc_id, where, names in personal:
                    hit = next((n for n in names if name_in(n, said)), None)
                    if hit is not None:
                        out.append(f"{_zone_label(zone)}/quests/{q.path.name}: flag_rules.{flag}: the id of a world "
                                   f"flag holds {_show(hit)} of NPC {_show(npc_id)} ({where}), who appears to some "
                                   "players alone (its appears_when names a player-scope flag): a world flag's id is "
                                   "public, so it may not name such an NPC")
    return out


def titles_too_soon(zones: list[Zone], limits: ValidationLimits | None = None) -> list[str]:
    """What an audit warns of for a single-player game (RFC-0004 §2.4): a quest whose title names an NPC of another zone who
    has a condition for appearing. A pack that declares `shared_flags` is played loaded whole, and a shared world always is:
    there the quest is held back until that NPC may appear. A single-player game of any other pack knows the zone it plays
    alone, and tells its models of the quest from the start. (An NPC whom the quest's own zone has a card of without a
    condition is known there.) Names are compared folded, as the engine compares them."""
    packs: dict[object, list[Zone]] = {}
    for zone in zones:
        packs.setdefault(zone.root if zone.world else None, []).append(zone)
    out: list[str] = []
    found = 0
    left = limits.max_graph_steps if limits is not None else None
    for root in sorted(packs, key=lambda root: (root is None, str(root))):
        pack = sorted(packs[root], key=_zone_label)
        if any(isinstance(zone.world, dict) and zone.world.get("shared_flags") for zone in pack):
            continue
        waiting = [(zone, npc, names_of(npc)) for zone in pack for npc in zone.npcs if npc.waits_for]
        for zone in pack if waiting else ():
            met = {name for npc in zone.npcs for name in names_of(npc)}       # (theirs is the card of this zone: `_named_here`)
            keys = _NameSet((n for _, _, names in waiting for n in names), among=met)
            for quest in zone.quests:
                if left is not None and (left := left - len(waiting)) < 0:
                    return [*out, "the titles of quests that name an NPC of another zone were not all looked "
                                                           f"for: that needs more than {limits.max_graph_steps} steps"]
                mentions = keys.in_text(quest.title)
                for other_zone, npc, names in waiting:
                    hit = next((n for n in names if n not in met and mentions(n)), None)
                    if other_zone is zone or hit is None:
                        continue
                    found += 1
                    if limits is not None and found > limits.max_diagnostics:
                        continue                  # (counted, and never written out)
                    out.append(f"{_zone_label(zone)}/quests/{quest.path.name}: the title {_show(quest.title)} holds "
                               f"{_show(hit)} of NPC {_show(npc.id)} ({_zone_label(other_zone)}/npcs/{npc.path.name}), who has a "
                               "condition for appearing: a single-player game of a pack without shared_flags knows only the zone "
                               "it plays, and tells its models of this quest before that holds")
    return out + ([f"… {found - len(out)} more titles that name an NPC of another zone"] if found > len(out) else [])


def rules_that_do_not_wait(zone: Zone, limits: ValidationLimits | None = None) -> list[str]:
    """What an audit warns of: a quest waits for a flag (its `prerequisites`), and nothing one of its own flags asks for
    (`requires_flags`), nor what that asks for, is that flag: only the rules decide when a flag is set. (One the quest declares
    in its text alone has no rule, and no trigger.) With `limits` as much is written, and as many steps are taken, as they allow."""
    rules, out, found = _zone_rules(zone), [], 0
    charge = _step_counter(limits, "this zone's")
    known = {flag for quest in zone.quests for flag in quest.flags} | {f"{owner}/{flag}" for flag, owner in shared_flags_of(zone).items()}
    chooses, after = _chooses(zone), {}           # where one of several flags will do: a flag -> every one no way to which goes around it
    try:
        for quest in zone.quests:
            waits = _flags_named(quest.meta.get("prerequisites"), known)
            for flag in sorted(set(quest.flags)) if waits else ():
                rule = rules.get(flag, {})
                asked, left = {flag}, [flag]
                while left:
                    needs = rules.get(left.pop(), {}).get("requires_flags", ())
                    charge(len(needs) + 1)
                    new = {n for n in needs if isinstance(n, str)} - asked
                    asked |= new
                    left += new
                missing = [p for p in waits if p not in asked]
                if chooses and missing:
                    for p in missing:
                        if p not in after:
                            after[p] = _always_after(p, rules, charge)
                    missing = [p for p in missing if flag not in after[p]]
                found += bool(missing)
                if missing and (limits is None or found <= limits.max_diagnostics):
                    out.append(f"quests/{quest.path.name}: flag_rules.{flag}: the quest waits for {', '.join(missing)} (prerequisites), "
                               "and requires_flags does not name it: " + (
                                   "the flag may be set before the quest is begun" if rule.get("trigger") else
                                   "without a trigger the flag is not offered before the quest is told of, but nothing here says so"))
    except _StepsSpent as spent:
        return [*out, f"{spent} (the rules that do not ask for what their quest waits for were not all looked for)"]
    return out + ([f"… {found - len(out)} more flags whose rule does not ask for what their quest waits for"] if found > len(out) else [])


def _always_after(first: str, rules: dict[str, dict], charge) -> set[str]:
    """The flags of a zone whose rules ask for `first` whichever way they come about: by one of `requires_flags`, or by each of
    `requires_any_flags`."""
    out, more = {first}, True
    while more:
        charge(len(rules) + 1)
        new = set()
        for flag, rule in rules.items():
            every, one_of = rule.get("requires_flags", ()), rule.get("requires_any_flags", ())
            if flag not in out:
                charge(1 + (len(every) + len(one_of)) // 16)
                if not out.isdisjoint(every) or one_of and out.issuperset(one_of):
                    new.add(flag)
        out |= new
        more = bool(new)
    return out


def _flags_named(prerequisites, known: set[str]) -> list[str]:
    """Those of a quest's `prerequisites` that are flags (`known`), each once; the others are words for the reader."""
    written = prerequisites if isinstance(prerequisites, list) else []
    return list(dict.fromkeys(p for p in written if isinstance(p, str) and p in known))


class _Told:
    """When a quest is told of (`theseed.world.state.quest_waits`), as flags of the graph: every one of `all_of` holds (its own
    prerequisites, and what every NPC its title names waits for to appear), and every one of one of `one_of` (what one at least of
    its rules asks of other quests; the shortest first). `asks` is all of it, with what `requires_any_flags` adds (`Ways`), which
    `all_of` and `one_of` leave out: who goes by them alone takes nothing for needed that is not. `until` is what ends the quest."""

    __slots__ = ("all_of", "one_of", "asks", "until")

    def __init__(self, all_of: set[str], one_of: list[frozenset[str]], asks: list[list[frozenset[str]]], until: set[str]):
        self.all_of, self.one_of, self.asks, self.until = all_of, one_of, asks, until

    def always(self) -> set[str]:
        return self.all_of | frozenset.intersection(*self.one_of)


class _Untold:
    """The flags of a zone that no trigger tells of (`by`: each with the quests that declare it, `_Told`): one may be set only while
    one of those is told of. `waiting` is every NPC with a condition, of another zone of the pack too (`_waiting_npcs`).
    `node` names a flag of this zone in the graph."""

    def __init__(self, zone: Zone, waiting: list[tuple[list[str], set[str], list]], node, charge):
        rules = _zone_rules(zone)
        known = {flag for quest in zone.quests for flag in quest.flags} | {f"{o}/{f}" for f, o in shared_flags_of(zone).items()}
        self.by: dict[str, list[_Told]] = {}
        self._surely: dict[str, frozenset[str]] | None = None
        here = _named_here(zone, node)
        keys = _NameSet((n for names, _, _ in waiting for n in names), among=here)
        for quest in zone.quests:
            untold = [flag for flag in dict.fromkeys(quest.flags) if not rules.get(flag, {}).get("trigger")]
            if not untold:
                continue
            charge(len(waiting) + len(here) + len(untold))
            mentions = keys.in_text(quest.title)
            all_of = {node(p) for p in _flags_named(quest.meta.get("prerequisites"), known)}
            some: list[list[frozenset[str]]] = []
            for needs, one_will_do in (said for name, said in here.items() if mentions(name)):
                all_of |= needs
                some += one_will_do
            for names, needs, one_will_do in waiting:
                if any(name not in here and mentions(name) for name in names):
                    all_of |= needs
                    some += one_will_do
            own = set(quest.flags)
            one_of = {frozenset(node(ref) for ref in rule.get("requires_flags", ()) if isinstance(ref, str) and ref not in own)
                      for rule in quest.rules.values()} or {frozenset()}
            charge(len(all_of) + sum(map(len, one_of)))
            ways: set[frozenset[str]] = set()
            for rule in quest.rules.values():     # (a flag of the quest itself asks nothing of another: `theseed.world.state.begun_by`)
                every = frozenset(node(ref) for ref in rule.get("requires_flags", ()) if isinstance(ref, str) and ref not in own)
                refs = rule.get("requires_any_flags", ())
                charge((len(every) + 1) * len(refs))
                ways.update((every | {node(ref)} for ref in refs) if refs and own.isdisjoint(refs) else (every,))
            told = _Told(all_of, sorted(one_of, key=lambda way: (len(way), sorted(way))), [[frozenset(all_of)], sorted(ways or one_of, key=sorted), *some], {node(ref) for ref in quest.until_flags})
            for flag in untold:
                self.by.setdefault(node(flag), []).append(told)

    def edges(self) -> int:
        """How many needs `always` gives, one that is written twice once."""
        return sum(len(needs) for needs in self.always().values())

    def always(self) -> dict[str, frozenset[str]]:
        """What each of the flags surely needs, whichever quest of its is told of: one set for all the flags of the same quests, so it
        takes the room of what the quests wait for, however many flags they declare."""
        if self._surely is None:
            told = dict.fromkeys(tuple(quests) for quests in self.by.values())
            each = {one: frozenset(one.always()) for one in dict.fromkeys(one for quests in told for one in quests)}
            both = {quests: frozenset.intersection(*(each[one] for one in quests)) for quests in told}
            self._surely = {flag: both[tuple(quests)] for flag, quests in self.by.items()}
        return self._surely


def _one_will_do(refs, node) -> list[list[frozenset[str]]]:
    """A `requires_any_flags` as `Ways` takes what is needed: no group without one, else one, of which each flag alone will do."""
    return [[frozenset((node(ref),)) for ref in refs]] if refs else []


def _named_here(zone: Zone, node) -> dict[str, tuple[set[str], list]]:
    """What each NPC of a zone is called, folded, with what they wait for to appear in it (nothing: they are there from the beginning),
    and that of which one will do (`_one_will_do`).
    In their zone that alone counts for the name, whatever a card with it in another zone waits for (`theseed.world.state.names_absent`)."""
    out: dict[str, tuple[set[str], list]] = {}
    for npc in zone.npcs:
        needs = {node(ref) for ref in npc.requires_flags or () if isinstance(ref, str)}
        for name in names_of(npc):          # (two of one name are an error: what both need is sure)
            out[name] = (out[name][0] & needs, []) if name in out else (needs, _one_will_do(npc.requires_any_flags, node))
    return out


def _waiting_npcs(zones, node) -> list[tuple[list[str], set[str], list]]:
    """(what an NPC with a condition is called, folded; what all of has to hold; that of which one will do) for every one of `zones`, (zone
    id, zone) each."""
    return [(names_of(npc), {node(zid, ref) for ref in npc.requires_flags or () if isinstance(ref, str)},
             _one_will_do(npc.requires_any_flags, lambda ref, zid=zid: node(zid, ref)))
            for zid, zone in zones for npc in zone.npcs if npc.waits_for]


def _chooses(zone: Zone) -> bool:
    """Whether one of several flags will do for anything in a zone (`requires_any_flags`)."""
    return any(n.requires_any_flags for n in zone.npcs) or any(r.get("requires_any_flags") for q in zone.quests for r in q.rules.values())


def _asks_of_npc(zid: str, npc) -> list[list[frozenset[str]]]:
    """What an NPC card waits for, as `Ways` takes it."""
    return [[frozenset(_node(zid, ref) for ref in npc.requires_flags or ())], *_one_will_do(npc.requires_any_flags, lambda ref: _node(zid, ref))]


def _ways_of(by_id: dict[str, Zone], charge, marks=()) -> tuple[Ways, Ways]:
    """Every way the flags of some zones come about (`Ways`), and the same as if no `requires_any_flags` were written: what is found there
    the other searches tell of. Only a pair both ends of which are flags of these zones counts, and of one layer (any other is an error of its own)."""
    waiting = _waiting_npcs(by_id.items(), _node)
    whole: dict[object, list] = {}
    plain: dict[object, list] = {}
    pairs, world = [], {_node(zid, f) for zid, zone in by_id.items() for f, r in _zone_rules(zone).items() if r.get("scope") == "world"}
    declared = {_node(zid, f) for zid, zone in by_id.items() for q in zone.quests for f in q.flags}
    over: dict[str, list] = {}
    for zid, zone in by_id.items():
        npcs = {n.id: n for n in zone.npcs}
        declared_by: dict[str, list] = {}
        for q in zone.quests:
            for flag in dict.fromkeys(q.flags):
                declared_by.setdefault(flag, []).append(q)
        for flag, rule in _zone_rules(zone).items():
            mine = _node(zid, flag)
            cards = [_asks_of_npc(zid, npcs[i]) for i in rule.get("npc_present", ()) if i in npcs]
            every = frozenset(_node(zid, ref) for ref in rule.get("requires_flags", ())).union(*(way for card in cards for way in card[0]))
            plain[mine] = [[every]]
            whole[mine] = [[every], *_one_will_do(rule.get("requires_any_flags"), lambda ref, zid=zid: _node(zid, ref)),
                           *(group for card in cards for group in card[1:])]
            quests = declared_by[flag]
            charge(len(quests))
            ends = [[{_node(zid, f) for f in npcs[i].until_flags}] for i in rule.get("npc_present", ()) if i in npcs and npcs[i].until_flags] \
                + ([[{_node(zid, f) for f in q.until_flags} for q in quests]] if all(q.until_flags for q in quests) else [])
            if ends:                              # (of no quest without an end)
                over[mine] = ends
            charge(len(every) + len(whole[mine]))
            for other in (_node(zid, ref) for ref in rule.get("excludes_flags", ())):
                if other != mine and other in declared and (other in world) == (mine in world):
                    pairs.append((mine, other, "world" if mine in world else "player"))
        for flag, quests in _Untold(zone, waiting, lambda ref, zid=zid: _node(zid, ref), charge).by.items():
            # one quest has to be told of and go on, not one of them the one and another the other: so the flag comes about by a quest
            for graph in (whole, plain):
                rest = graph.get(flag, [])
                graph[flag] = [[frozenset(((flag, quest),)) for quest in quests]]
                for quest in quests:
                    charge(1 + len(rest))
                    graph[flag, quest] = [*rest, [frozenset((quest,))]]
            for quest in quests:
                whole[quest], plain[quest] = quest.asks, [[frozenset(quest.all_of)], quest.one_of]
                if quest.until:
                    over[flag, quest] = [[quest.until]]
    return Ways(whole, pairs, over, marks, world, charge), Ways(plain, pairs, over, marks, world, charge)


def _choice_problems(by_id: dict[str, Zone], charge, add) -> dict[tuple, str]:
    """What can never be in some zones though one of several flags would do for it (`requires_any_flags`), each by what it is about and
    given to `add` as it is found: a flag, or an NPC, every way to which needs both flags of an exclusive pair, that flag itself first, or
    one by which it is over (`until_flags`). What is so whatever such a list says is not told of here."""
    if not any(map(_chooses, by_id.values())):
        return {}
    ways, plain = _ways_of(by_id, charge, {_node(zid, f) for zid, zone in by_id.items() for npc in zone.npcs for f in npc.until_flags})
    many, found = len(by_id) > 1, {}

    def wrong(key: tuple, message: str) -> None:
        if key not in found:
            found[key] = message
            add(message)

    known = {node for node in plain.asks if not plain.found.get(node)}
    for node in ways.dead_ends():
        if node not in known:
            zid, _, flag = node.rpartition("/")
            wrong(("flag", node), (f"zones/{zid}: " if many else "") + f"flag_rules.{flag}: can never be set: whichever flags of requires_any_flags "
                  "hold, what it needs includes mutually exclusive flags, this flag itself first, or what ends its quest or somebody it needs on stage")
    for zid, zone in by_id.items():
        at = f"zones/{zid}/" if many else ""
        for n in zone.npcs:
            asks, until = _asks_of_npc(zid, n), [_node(zid, f) for f in n.until_flags]
            some = ways.together(asks)
            if not some and ways.each_can_be(asks) and plain.together(asks[:1]):
                wrong(("npc", zid, n.id), f"{at}npcs/{n.path.name}: appears_when: whichever flag of requires_any_flags holds, what the NPC waits for "
                      "includes mutually exclusive flags (the NPC can never appear)")
            elif some and until and all(ways.holds(way, until) for way in some) \
                    and not all(plain.holds(way, until) for way in plain.together(asks[:1])):
                wrong(("npc", zid, n.id), f"{at}npcs/{n.path.name}: appears_when: whichever flag of requires_any_flags holds, one of until_flags "
                      "holds by then (the NPC can never appear)")
    return found


def _never_told_of(deps: dict[str, set[str]], by: dict[str, list[_Told]], charge) -> list[str]:
    """The flags without a trigger that no order of play brings about though no single loop says so: each of the ways their quests
    come to be told of waits for something that waits for them. `deps` is what every flag needs in any case; a flag that is not in
    it is taken to come about."""
    quests = list(dict.fromkeys(told for some in by.values() for told in some))
    if all(len(told.one_of) == 1 for told in quests) and all(len(some) == 1 for some in by.values()):
        return []                                 # one way for each: what it needs is all in `deps`
    # what is still waited for: a flag for all its needs and for one of its quests, a quest for all of `all_of` and one of `one_of`
    waits: dict[object, int] = {}
    one: dict[object, list[int]] = {}
    needed_by: dict[object, list[tuple[object, int | None]]] = {}

    def wait(node, needs, ways) -> None:
        charge(len(needs) + sum(map(len, ways)) + 1)
        waits[node], one[node] = len(needs), [len(way) for way in ways]
        for n, some in ((None, needs), *enumerate(ways)):
            for need in some:
                needed_by.setdefault(need, []).append((node, n))
    for told in quests:
        wait(told, told.all_of & deps.keys(), [way & deps.keys() for way in told.one_of])
    for flag, needs in deps.items():
        wait(flag, needs & deps.keys(), [{told} for told in by[flag]] if flag in by else [])
    left = [node for node in waits if not waits[node] and (not one[node] or 0 in one[node])]
    held = set(left)
    while left:
        for node, way in needed_by.get(left.pop(), ()):
            if way is None:
                waits[node] -= 1
            else:
                one[node][way] -= 1
            if node not in held and not waits[node] and (not one[node] or 0 in one[node]):
                held.add(node)
                left.append(node)
    return sorted(flag for flag in by if flag in deps and flag not in held)


def _clashing_ways(direct: dict[str, set[str]], by: dict[str, list[_Told]], pairs, world: set[str], charge,
                   max_edges: int | None = None) -> tuple[dict[str, bool], "_Prerequisites"]:
    """What is left of the ways the flags without a trigger come to be told of, once those are taken out that need both flags of an
    exclusive pair, or a flag that is out of reach, until no more go: (the flags no way is left of, one of which went for a pair,
    each with whether they all did: whoever only waits for those is not named; the graph of what the others surely need then,
    `_Prerequisites`, with all it needs worked out). `direct` is what every flag needs
    whatever its quests do. Each way is looked at by itself, beside what is needed whichever is taken: a dead end that shows only when
    the ways are weighed against what comes later, or against one another, is not looked for. What
    is left of the ways may need more than all of them did: past `max_edges` in all it is `_StepsSpent`, before it is written out."""
    needs: dict[tuple, frozenset[str]] = {}       # (a quest, which of its ways) -> all that needs
    ways: dict[str, list[tuple]] = {}
    for flag, quests in by.items():
        charge(len(quests) + 1)
        if any(not told.all_of and not told.one_of[0] for told in quests):
            continue                              # one of them waits for nothing (the shortest of a quest's ways is its first)
        ways[flag] = [(told, n) for told in quests for n in range(len(told.one_of))]
        charge(len(ways[flag]))
        for told, n in ways[flag]:
            if (told, n) not in needs:
                charge(len(told.all_of) + len(told.one_of[n]))
                needs[told, n] = frozenset(told.all_of | told.one_of[n])
    went: dict[str, list[bool]] = {flag: [] for flag in ways}      # the ways that were taken out: whether for a pair

    def drop(flag: str, lost: list[tuple], for_a_pair: bool) -> bool:
        ways[flag] = [way for way in ways[flag] if way not in lost]
        went[flag] += [for_a_pair] * len(lost)
        return bool(lost)

    while True:
        held = _within_reach(direct, ways, needs, charge)
        order = {flag: n for n, flag in enumerate(held)}
        surely: dict[tuple, frozenset[str]] = {}  # some ways -> what all of them need
        implied: dict[str | None, int] = {}              # how many needs each flag's ways come to, and all of them (None)

        def of_all_its_ways(flag: str) -> set[str]:
            if flag not in ways or not ways[flag]:
                return direct[flag]
            key = tuple(ways[flag])
            if key not in surely:
                charge(sum(len(needs[way]) for way in key))
                surely[key] = frozenset.intersection(*(needs[way] for way in key))
            implied[None] = implied.get(None, 0) - implied.get(flag, 0) + len(surely[key])
            implied[flag] = len(surely[key])
            if max_edges is not None and implied[None] > max_edges:
                raise _StepsSpent(f"what the quests of this zone's flags wait for comes to more than {max_edges} dependency edges once "
                                  "the ways that cannot be are left out")
            charge(len(surely[key]) + 1)
            return direct[flag] | surely[key]

        for flag in held:
            if flag in ways:
                drop(flag, [way for way in ways[flag] if any(n in direct and n not in held for n in needs[way])], False)
        deps = {flag: of_all_its_ways(flag) for flag in held}
        needed_by: dict[str, list[str]] = {}
        for flag, some in deps.items():
            for need in some:
                needed_by.setdefault(need, []).append(flag)
        changed = False
        for flag in (flag for flag in held if flag in ways):
            # whatever surely comes after it is no way to it (nothing of what came about before it is). A flag of the world does not:
            # another player may have brought it about, for whom this one held
            after, left = {flag}, [flag] if any(order.get(n, -1) > order[flag] for way in ways[flag] for n in needs[way]) else []
            while left:
                more = [f for f in needed_by.get(left.pop(), ()) if f not in after and (f not in world or flag in world)]
                charge(len(more) + 1)
                after.update(more)
                left += more
            changed |= drop(flag, [way for way in ways[flag] if not after.isdisjoint(needs[way])], False)
        graph = _Prerequisites(deps, pairs, world, charge)

        # what a way that goes changes for the flags that ask for its own is followed at once: only those are looked at again
        flags_asking: dict[str, list[str]] = {}
        ways_asking: dict[str, list[tuple]] = {}
        told_by: dict[tuple, list[str]] = {}
        for flag in held:
            for need in direct[flag]:
                flags_asking.setdefault(need, []).append(flag)
            for way in ways.get(flag, ()):
                told_by.setdefault(way, []).append(flag)
        for way in told_by:
            charge(len(needs[way]) + 1)
            for need in needs[way]:
                ways_asking.setdefault(need, []).append(way)
        waiting, left = set(held), deque(held)
        while left:
            flag = left.popleft()
            waiting.discard(flag)
            lost = []
            for way in ways.get(flag, ()):
                charge(len(direct[flag]) + len(needs[way]) + 1)
                if next(graph.clashes_of_all(direct[flag] | needs[way] | {flag}), None) is not None:
                    lost.append(way)
            if lost:
                changed = drop(flag, lost, True)
                deps[flag] = of_all_its_ways(flag)
            charge(len(deps[flag]) + 1)
            if graph.finish(flag):
                for other in (*flags_asking.get(flag, ()), *(f for way in ways_asking.get(flag, ()) for f in told_by[way])):
                    charge(1)
                    if other not in waiting:
                        waiting.add(other)
                        left.append(other)
        if not changed:
            return {flag: all(went[flag]) and not ways[flag] for flag in ways if flag not in held and any(went[flag])}, graph


def _within_reach(direct: dict[str, set[str]], ways: dict[str, list[tuple]], needs: dict[tuple, frozenset[str]], charge) -> dict[str, None]:
    """The flags that some order of play brings about, in such an order, pairs aside: all that `direct` says holds, and all of one of the `ways` of
    a flag that has any. (A flag `direct` does not know is taken to come about.)"""
    waits: dict[object, int] = {}
    needed_by: dict[object, list] = {}
    for node, some in (*direct.items(), *((way, needs[way]) for way in dict.fromkeys(way for left in ways.values() for way in left))):
        charge(len(some) + 1)
        some = [n for n in some if n in direct]
        waits[node] = len(some)
        for n in some:
            needed_by.setdefault(n, []).append(node)
    told_by: dict[tuple, list[str]] = {}
    for flag, left in ways.items():
        for way in left:
            told_by.setdefault(way, []).append(flag)
    open_, held = {flag for flag in direct if flag not in ways}, {}
    ready = [node for node, count in waits.items() if not count]
    while ready:
        node = ready.pop()
        if isinstance(node, tuple):               # a quest is told of, by this way of it
            for flag in told_by[node]:
                if flag not in open_:
                    open_.add(flag)
                    if not waits[flag]:
                        ready.append(flag)
            continue
        if node in held or node not in open_:
            continue
        held[node] = None
        for other in needed_by.get(node, ()):
            waits[other] -= 1
            if not waits[other]:
                ready.append(other)
    return held


def _dead_ways_text(flag: str, all_for_a_pair: bool = True) -> str:
    return (f"flag_rules.{flag}: can never be set: it has no trigger, so it waits until a quest that declares it is told of, and what "
            "each of them waits for includes mutually exclusive flags" + ("" if all_for_a_pair else ", or a flag that needs it first"))


class _DeadEnds:
    """What the exclusive pairs put out of reach in a graph that has no loop: of what every flag surely needs (`deps`), and of what
    is left of that once the ways that cannot be are taken out (`_clashing_ways`)."""

    def __init__(self, graph: "_Prerequisites", direct: dict[str, set[str]], by: dict[str, list[_Told]], pairs, world: set[str], charge,
                 max_edges: int | None = None):
        self.graphs, self.no_way = [graph], {}
        if any(sum(len(told.one_of) for told in quests) > 1 for quests in by.values()):
            before = set(_never_told_of(graph.deps, by, charge))        # (said already, without a word of any pair)
            gone, left = _clashing_ways(direct, by, pairs, world, charge, max_edges)
            self.graphs.append(left)
            self.no_way = {flag: for_pairs for flag, for_pairs in gone.items() if flag not in before}

    def of_flag(self, flag: str) -> list[tuple[str, str]]:
        return next(filter(None, (list(graph.clashes_of_flag(flag)) for graph in self.graphs if flag in graph.deps)), [])

    def of_all(self, flags) -> list[tuple[str, str]]:
        return next(filter(None, (list(graph.clashes_of_all(flags)) for graph in self.graphs)), [])


def _never_told_text(flag: str) -> str:
    return (f"flag_rules.{flag}: can never be set: it has no trigger, so it waits until a quest that declares it is told of, and each "
            "of them waits (prerequisites, requires_flags, an NPC its title names) for a flag that needs it first")


def public_npc_problems(zones: list[Zone]) -> list[str]:
    """What `cross_zone_validate` refuses of the NPC cards of a pack's zones marked `publicly_known` (`_public_npcs`)."""
    by_id = {zid: zone for zone in zones if (zid := zone_identity_of(zone)) is not None}
    return _public_npcs(zones, pack_ref_scopes(by_id), []) if any(n.publicly_known for z in zones for n in z.npcs) else []


def _public_npcs(zones: list[Zone], scopes: dict[str, str], warnings: list[str]) -> list[str]:
    """What an NPC card marked `publicly_known` may not be, for a client is told its name before its player met them:
    one who appears to some players alone from the first (a flag of the `player` scope in what it waits for, `Npc.waits_for`: nobody
    everyone knows of, and the list would say that a personal story moved on; one whom such a flag ends was there for
    everyone, so everyone may know of them, and who has left is on that player's list no more); one whose name holds the id, the name or an alias of another NPC
    that has a condition, of either scope, in any zone (the list would name them before they are there), or that of another
    NPC of its own zone whose card is not marked (a player who has met neither would learn of both); one whose NPC has
    a card with a condition in another zone. The name of an NPC of another zone whose card is not marked is a warning
    (added to `warnings`): it says no more than that such a person is somewhere. Names are compared folded (`fold_name`), and any part of the name counts,
    whatever stands beside it: the gate lets `Annual` pass for `Ann`, this does not. One message each, naming both cards."""
    def where(zone: Zone, npc) -> str:
        return f"{_zone_label(zone)}/npcs/{npc.path.name}"

    ordered = [(zone, npc) for zone in sorted(zones, key=_zone_label) for npc in zone.npcs]
    if not any(npc.publicly_known for _, npc in ordered):
        return []
    named = [(zone, npc, [n for n in map(fold_name, dict.fromkeys((npc.id, npc.name, *npc.aliases))) if n])
             for zone, npc in ordered]
    waiting = [entry for entry in named if entry[1].waits_for]
    unmarked = [entry for entry in named if not entry[1].waits_for and not entry[1].publicly_known]
    out = []
    for zone, npc in ordered:
        if not npc.publicly_known:
            continue
        rules, name = _zone_rules(zone), fold_name(npc.name)
        personal = next((f for f in npc.waits_for
                         if (scopes.get(f, "player") if "/" in f else flag_layer(f, rules)) == "player"), None)
        if personal is not None:
            out.append(f"{where(zone, npc)}: publicly_known: NPC {_show(npc.id)} appears to some players alone (its "
                       f"appears_when names the player-scope flag {_show(personal)}): not everyone knows of them")
        for other_zone, other, names in waiting:
            if other.id == npc.id:
                if other_zone is not zone:
                    out.append(f"{where(zone, npc)}: publicly_known: NPC {_show(npc.id)} has a condition for appearing in "
                               f"another zone ({where(other_zone, other)}): the list would say they are about before that "
                               "holds")
                    break
                continue
            hit = next((n for n in names if n in name), None)
            if hit is not None:
                out.append(f"{where(zone, npc)}: publicly_known: the name {_show(npc.name)} holds {_show(hit)} of NPC "
                           f"{_show(other.id)} ({where(other_zone, other)}), who has a condition for appearing: the list "
                           "would name them before that holds")
                break
        else:                                     # nobody who is not there yet: then those there who are not marked
            hits = [(other_zone, other, hit) for other_zone, other, names in unmarked if other.id != npc.id
                    and (hit := next((n for n in names if n in name), None)) is not None]
            for other_zone, other, hit in sorted(hits, key=lambda h: h[0] is not zone)[:1]:       # this zone's first
                said = (f"{where(zone, npc)}: publicly_known: the name {_show(npc.name)} holds {_show(hit)} of NPC "
                        f"{_show(other.id)} ({where(other_zone, other)}), who is not marked publicly_known: the list ")
                if other_zone is zone:
                    out.append(said + "would name them to a player who has not met them")
                else:
                    warnings.append(said + "may tell a player of them before they meet")
    return out


def _announced_names(zones: list[Zone], scopes: dict[str, str]) -> list[str]:
    """The lines of events (`Stage.announce`) that speak of an NPC, of any zone, who waits for flags, or whom a flag of one player ends:
    everybody reads them, those too to whom that NPC does not appear, so in a world that is played no more than that the zone changed is
    published in their place."""
    waiting = []
    for zone in zones:
        rules = _zone_rules(zone)
        waiting += [(zone, npc, names_of(npc)) for npc in zone.npcs if npc.waits_for or any(
            (scopes.get(f, "player") if "/" in f else flag_layer(f, rules)) == "player" for f in npc.until_flags)]
    return [f"{_zone_label(zone)}/{EVENTS_DIR}/{event.path.name}: stages.{stage.id}.announce speaks of {_show(npc.name)} "
            f"({_zone_label(home)}/npcs/{npc.path.name}), who does not appear to everybody (appears_when): everybody would read that name, so the line "
            "is not published"
            for zone in sorted(zones, key=_zone_label) for event in zone.events for stage in event.stages if stage.announce
            for home, npc, names in waiting if tells_of(names, stage.announce)]


def _early_names(zones: list[Zone], charge) -> list[str]:
    """The NPC cards that are not marked `publicly_known` (`_public_npcs` asks more of those) whose name holds the id, the
    name or an alias of another NPC who waits for flags, when the card itself may appear before those flags hold: the first
    line its NPC says shows the name to a player (a turn's passages, the NPCs met, what others may remember of it) who
    should not know of the other yet. A card that waits for the same flags, or for flags that need them, never comes first.
    Names are compared as `_public_npcs` does. One message a card, naming both."""
    cards = [(zone, npc) for zone in sorted(zones, key=_zone_label) for npc in zone.npcs]
    hidden = [(zone, npc, [n for n in map(fold_name, dict.fromkeys((npc.id, npc.name, *npc.aliases))) if n])
              for zone, npc in cards if npc.waits_for]
    if not hidden:
        return []
    label = {id(zone): zone_identity_of(zone) or _zone_label(zone) for zone in zones}
    rules, needs = {}, {}                         # a flag of the pack (`_node`): its rule; what it needs directly
    for zone in zones:
        zid, npc_req = label[id(zone)], {n.id: list(n.requires_flags or ()) for n in zone.npcs}
        for flag, rule in _zone_rules(zone).items():
            rules[f"{zid}/{flag}"] = rule
            needs[f"{zid}/{flag}"] = {_node(zid, f) for f in _direct_prerequisites(rule, npc_req) if isinstance(f, str)}
    by_label = {label[id(zone)]: zone for zone in zones}
    choice = _ways_of(by_label, charge, {_node(label[id(zone)], f) for zone, npc, _ in hidden for f in npc.waits_for}
                      | {_node(label[id(zone)], f) for zone, npc in cards for f in npc.until_flags})[0] \
        if any(map(_chooses, zones)) else None
    # what a flag no trigger tells of waits for with its quests, too (`_Untold`)
    waiting = _waiting_npcs([(label[id(zone)], zone) for zone in zones], _node)
    for zone in zones:
        untold = _Untold(zone, waiting, lambda ref, zid=label[id(zone)]: _node(zid, ref), charge)
        charge(untold.edges())
        for flag, some in untold.always().items():
            needs[flag] = needs.get(flag, set()) | some

    def layer(flag: str) -> str:
        return "world" if rules.get(flag, {}).get("scope") == "world" else "player"

    def waited_for(zone: Zone, npc) -> set[str]:
        """Every flag that surely holds for a player this card may appear to: its own, and what those need. (A flag of the
        world may have been set by someone else, so what it needs of that player alone is not known of this one.)"""
        left = [_node(label[id(zone)], f) for f in npc.requires_flags or ()]
        found: set[str] = set()
        while left:
            flag = left.pop()
            if flag not in found:
                found.add(flag)
                left += [need for need in needs.get(flag, ()) if layer(need) == "world" or layer(flag) == "player"]
        return found

    out = []
    for zone, npc in cards:
        if npc.publicly_known:
            continue
        name, mine = fold_name(npc.name), None
        for other_zone, other, names in hidden:
            hit = next((n for n in names if n in name), None) if other.id != npc.id else None
            if hit is None:
                continue
            if choice is not None:                # one of several flags may do: then in each of the ways this card may come to appear, not gone yet
                asks, until = _asks_of_npc(label[id(zone)], npc), [_node(label[id(zone)], f) for f in npc.until_flags]
                mine = mine if mine is not None else [way for way in choice.together(asks) if not choice.holds(way, until)]
                if not choice.tells_apart(asks) or all(other.begins(lambda f, way=way: choice.holds(way, (_node(label[id(other_zone)], f),))) for way in mine):
                    continue
            else:
                mine = mine if mine is not None else waited_for(zone, npc)
                if {_node(label[id(other_zone)], f) for f in other.requires_flags} <= mine:
                    continue                      # never before the other may appear
            out.append(f"{_zone_label(zone)}/npcs/{npc.path.name}: the name {_show(npc.name)} holds {_show(hit)} of NPC "
                       f"{_show(other.id)} ({_zone_label(other_zone)}/npcs/{other.path.name}), who has a condition for "
                       "appearing that this NPC does not wait for: a player would read that name before it holds")
            break
    return out


def _ends_anything(zone: Zone) -> bool:
    return any(n.until_flags for n in zone.npcs) or any(q.until_flags for q in zone.quests)


def _conditional(npc) -> bool:
    return bool(npc.waits_for or npc.until_flags)


def _not_always(zone: Zone, npcs) -> list[tuple]:
    """Those of `npcs` (each with its zone) who are not always there: (their zone, the NPC, what a text of `zone` speaks of them by: the
    name, the aliases and the id). A name that somebody has in `zone` itself is theirs there (`_named_here`), and their own card is asked."""
    here = {name for n in zone.npcs for name in names_of(n)}
    return [(home, n, names if home is zone else [name for name in names if name not in here])
            for home, n in npcs if _conditional(n) for names in [names_of(n)]]


def _absent_in_living(zone: Zone, npcs) -> list[str]:
    """The texts of what a zone does by itself (`living.told_texts`) that speak of one of `npcs` (each with its zone) who is not always
    there, but for the NPC a text is about."""
    texts = [*told_texts(zone), *event_texts(zone), *foe_texts(zone), *trade_texts(zone)]
    watched = _not_always(zone, npcs) if texts else []
    return [f"{what} speaks of {_show(n.name)} ({'' if home is zone else f'zones/{zone_identity_of(home)}/'}npcs/{n.path.name}), "
            "who is not always there (appears_when): the lines that speak of them are not told while they are away; leave them out of it"
            for what, text, about in texts for said in [fold_name(text)] for home, n, names in watched
            if not (home is zone and n.id == about) and any(name_in(name, said) for name in names)]


def _absent_in_places(zone: Zone, npcs) -> list[str]:
    """The places of a zone's README whose text speaks of one of `npcs` (each with its zone) who is not always there."""
    places = extract_places(zone.readme_body or "")
    watched = _not_always(zone, npcs) if places else []
    return [f"the place {_show(place)} speaks of {_show(n.name)} ({'' if home is zone else f'zones/{zone_identity_of(home)}/'}npcs/{n.path.name}), "
            "who is not always there (appears_when): a place's text is told to the models whatever flags hold; leave them out of it"
            for place, text in places.items() for said in [fold_name(text)] for home, n, names in watched if any(name_in(name, said) for name in names)]


def _afterwards_too_soon(zone: Zone, npcs, homes) -> list[str]:
    """The NPCs of a zone whose `afterwards` speaks of one of `npcs` (each with its zone) who is not always there, or of a place
    that the README of one of the zones `homes` calls hidden."""
    out, leaving = [], [n for n in zone.npcs if n.afterwards]
    watched = _not_always(zone, npcs) if leaving else []
    for n in leaving:
        said = fold_name(n.afterwards)
        for home, other, names in watched:
            if other is not n and any(name_in(name, said) for name in names):
                out.append(f"npcs/{n.path.name}: appears_when.afterwards speaks of {_show(other.name)} "
                           f"({'' if home is zone else f'zones/{zone_identity_of(home)}/'}npcs/{other.path.name}), who is not always there "
                           "(appears_when): it is told whatever flags of theirs hold; leave them out of it")
        for home in homes:
            out += [f"npcs/{n.path.name}: appears_when.afterwards speaks of {_show(name)}, which {'the README' if home is zone else f'zones/{zone_identity_of(home)}/README.md'} "
                    "calls hidden: leave it out of it" for name in hidden_places(home.readme_body or "") if tells_of([fold_name(name)], n.afterwards)]
    return out


def _until_problems(by_id: dict[str, Zone], charge, add) -> tuple[dict[tuple, str], dict[tuple, str]]:
    """What `until_flags` ends too early among the zones given: (errors, warnings), each by what it is about, so a zone's
    own are told from those that only the whole pack shows. Each error goes to `add` as soon as it is found: `charge` may stop
    what is left to look for, and an error that is sure is one all the same. A flag that holds never stops holding, so an end is for good.

    An error: an NPC, or a flag, that is over whenever its own conditions hold (every flag that surely holds by then is
    followed, from zone to zone, as `_early_names` does): it can never appear, or never be established. A flag is over
    when every quest that declares it is, or an NPC its rule wants on stage (`npc_present`). What a flag without a trigger waits
    for, with a quest that is told of (`_Untold`), holds as well by then. A warning: a flag that something still waits for
    can be over before it was established: the end does not wait for it, so a player who comes to the end first can never
    go on there."""
    if not any(map(_ends_anything, by_id.values())):
        return {}, {}
    rules, needs, ends, cards = {}, {}, {}, []
    shared_ends: dict[str, list] = {}              # a flag of more than one quest -> what each of them waits for, and its ends
    waiting = _waiting_npcs(by_id.items(), _node)
    for zid, zone in by_id.items():
        npcs = {n.id: n for n in zone.npcs}
        npc_req = {n.id: list(n.requires_flags or ()) for n in zone.npcs}
        for flag, rule in _zone_rules(zone).items():
            node = _node(zid, flag)
            rules[node], needs[node] = rule, {_node(zid, f) for f in _direct_prerequisites(rule, npc_req)}
            for n in (npcs[i] for i in rule.get("npc_present", []) if i in npcs):
                for f in n.until_flags:
                    ends.setdefault(node, {}).setdefault(_node(zid, f), f"NPC {_show(n.id)}, whom its rule wants on stage, is gone")
        untold = _Untold(zone, waiting, lambda ref, zid=zid: _node(zid, ref), charge)
        charge(untold.edges())
        for node, surely_needed in untold.always().items():
            needs[node] = needs.get(node, set()) | surely_needed
        for flag in dict.fromkeys(f for q in zone.quests for f in q.flags):
            told = [q for q in zone.quests if flag in q.flags]
            for f in told[0].until_flags if len(told) == 1 else ():
                ends.setdefault(_node(zid, flag), {}).setdefault(_node(zid, f), f"quests/{told[0].path.name} is over")
            if len(told) > 1:
                common = set.intersection(*(set(q.until_flags) for q in told))
                for f in sorted(common):               # over with any of these, as the flag of one quest is
                    ends.setdefault(_node(zid, flag), {}).setdefault(_node(zid, f), "every quest that declares it is over")
                waits_for = [quest.always() for quest in untold.by.get(_node(zid, flag), ())] or [set()] * len(told)
                shared_ends[_node(zid, flag)] = [(some, {_node(zid, f) for f in q.until_flags}) for some, q in zip(waits_for, told, strict=True)]
        cards += [(zid, n) for n in zone.npcs]

    def world(flag: str) -> bool:
        return rules.get(flag, {}).get("scope") == "world"

    def surely(flags) -> set[str]:
        """Every flag that holds for a player for whom `flags` do. A world flag may be someone else's doing: what it needs
        of a player alone is not known of this one, but it held for that other, and so did all it needs in turn, of which
        every world flag holds for this one too."""
        left, found = [(flag, True) for flag in flags], {}
        while left:
            flag, mine = left.pop()                # (whether it holds for this player, or only for whoever came before)
            charge(1)
            if found.get(flag) or flag in found and not mine:
                continue
            found[flag] = mine
            left += [(need, world(need) or mine and not world(flag)) for need in needs.get(flag, ())]
        return {flag for flag, mine in found.items() if mine}

    def spelled(zid: str, node: str) -> str:
        return _show(node[len(zid) + 1:] if node.rpartition("/")[0] == zid else node)

    many = len(by_id) > 1                         # then each message says the zone, as the pack's others do
    errors, warnings = {}, {}

    def wrong(key: tuple, message: str) -> None:
        if key not in errors:
            errors[key] = message
            add(message)

    waits: dict[str, dict[str, str]] = {}          # a flag -> what waits for it: a flag (its node) or an NPC card
    for flag, deps in needs.items():
        for need in deps:
            waits.setdefault(need, {}).setdefault(flag, f"flag_rules.{flag.rpartition('/')[2]}")
    for zid, n in cards:
        at = f"zones/{zid}/npcs/{n.path.name}" if many else f"npcs/{n.path.name}"
        held = surely(_node(zid, f) for f in n.requires_flags or ()) if n.until_flags else set()
        for f in n.until_flags:
            if _node(zid, f) in held:
                wrong(("npc", zid, n.id, _node(zid, f)),
                      f"{at}: appears_when: until_flags {_show(f)} holds as soon as its requires_flags do (the NPC can never "
                      "appear)")
        for f in n.requires_flags or ():
            waits.setdefault(_node(zid, f), {}).setdefault(f"npc {zid} {n.id}", at)
            ends.setdefault(f"npc {zid} {n.id}", {}).update({_node(zid, u): "" for u in n.until_flags})
    for flag in [f for f in ends if "/" in f]:                # (an NPC's key holds none)
        zid, _, name = flag.rpartition("/")
        at = f"zones/{zid}: flag_rules.{name}" if many else f"flag_rules.{name}"
        held = surely(needs.get(flag, ()))
        for end, why in ends[flag].items():
            if end in held:
                wrong(("flag", flag, end), f"{at}: needs {spelled(zid, end)}, and once that holds {why} (it can never "
                                           "be established)")
            elif end != flag and flag not in surely([end]):
                waiting = next((said for who, said in waits.get(flag, {}).items() if end not in ends.get(who, {})), None)
                if waiting is not None:
                    warnings["flag", flag, end] = (
                        f"{at}: once {spelled(zid, end)} holds {why}, though that does not wait for this flag and {waiting} "
                        "does: whoever comes to the end first can never go on there")
    for flag, quests in shared_ends.items():       # over once every quest that declares it is
        zid, _, name = flag.rpartition("/")
        held = surely(needs.get(flag, ()))
        if all(over and (held | surely(some)) & over for some, over in quests) and not any(key[:2] == ("flag", flag) for key in errors):     # (one without an end is never over)
            wrong(("flag", flag, "every quest"), (f"zones/{zid}: " if many else "") + f"flag_rules.{name}: once what it needs "
                  "holds, every quest that declares it is over (it can never be established)")
    return errors, warnings


def _own_node(zone_id: str | None):
    """What names a flag of a zone in its own graph: a flag of its own however it is written, by its name; another zone's, whole."""
    mine = f"{zone_id}/"
    return lambda ref: ref.removeprefix(mine)


def _pack_loops(by_id: dict[str, Zone], charge, on_loop, on_never) -> None:
    """The loops of the whole pack's prerequisite graph (RFC-0002 §2.5) that one zone alone does not show, each to `on_loop`: every
    zone's `flag_rules.<flag>.requires_flags`, the `appears_when` flags of the NPCs its `npc_present` names, and what a flag no
    trigger tells of waits for (`_Untold`), a node per flag as `<zone_id>/<flag>` (`_node`), walked in name order (`_walk`). Each
    loop is given once, from the node the walk met it at, closed by that node again. Without any, each flag no trigger tells of that
    no order of play over the zones brings about goes to `on_never`. What a zone's own graph shows (`cross_validate`: its own rules,
    and its own NPCs) is that zone's own error, and is not said again. The work is counted by `charge`, the zones that do not
    validate included (nothing bounded theirs)."""
    deps: dict[str, set[str]] = {}                # over the whole pack; as each zone sees it alone; by the rules alone
    alone: dict[str, set[str]] = {}
    direct: dict[str, set[str]] = {}
    by: dict[str, list[_Told]] = {}
    alone_by: dict[str, list[_Told]] = {}
    waiting = _waiting_npcs(by_id.items(), _node)
    for zid, zone in by_id.items():
        npc_req = {n.id: list(n.requires_flags or ()) for n in zone.npcs}
        own = _waiting_npcs([(zid, zone)], _node)
        for graph, quests, npcs in ((deps, by, waiting), (alone, alone_by, own)):
            untold = _Untold(zone, npcs, lambda ref, zid=zid: _node(zid, ref), charge)
            charge(untold.edges())
            quests.update(untold.by)
            for flag, needs in untold.always().items():
                graph.setdefault(flag, set()).update(needs)
                direct.setdefault(flag, set())
        for q in zone.quests:
            for flag, rule in q.rules.items():
                needs = [rule.get("requires_flags", []), *(npc_req.get(i, ()) for i in rule.get("npc_present", []))]
                charge(sum(map(len, needs)) + 1)
                nodes = {_node(zid, ref) for refs in needs for ref in refs if isinstance(ref, str)}
                for graph in (deps, alone, direct):
                    graph.setdefault(f"{zid}/{flag}", set()).update(nodes)

    def across(loop: list[str]) -> None:
        if len({node.partition("/")[0] for node in loop}) > 1 or any(b not in alone.get(a, ()) for a, b in zip(loop, loop[1:])):
            on_loop(loop, _untold_too(loop, direct))

    if _walk(deps, charge, across, lambda _flag: None):
        for flag in _never_told_of(deps, by, charge):
            mine = flag.partition("/")[0] + "/"
            own = {f: needs for f, needs in alone.items() if f.startswith(mine)}
            if flag not in _never_told_of(own, {f: quests for f, quests in alone_by.items() if f in own}, charge):
                on_never(flag)


def cross_validate(zone: Zone, limits: ValidationLimits | None = None) -> None:
    """References between files: identities, flags, phases, NPC requirements, routines.

    The prerequisite analysis is iterative (a long chain of flags is a loop, not a recursion depth)
    and works on bit sets, so its cost follows the size of the dependency graph. With `limits` it
    is also bounded: see ValidationLimits. Without them nothing is capped.
    """
    errors = zone.errors
    add = _diagnostic_sink(errors, limits)
    try:
        _cross_validate(zone, limits, add)
        _cross_validate_personas(zone, add)
    except _AnalysisStop as stop:
        errors.append(str(stop))


def _cross_validate(zone: Zone, limits: ValidationLimits | None, add) -> None:
    keys: dict[str, str] = {}
    ids: dict[str, str] = {}
    for n in zone.npcs:
        prior = ids.setdefault(n.id.casefold(), n.id)
        if prior != n.id:
            add(f"NPC ids {_show(prior)} and {_show(n.id)} differ only in case and may share a memory directory")
        for k in dict.fromkeys((n.id, n.name, *n.aliases)):    # each once, in the card's order: a set's order changes
            # with the hash seed of the process, and with it the order of these messages and which ones a cap keeps
            read = " ".join(visible_form(k).split())        # two identities that read the same are one identity: a filler or
            if read in keys and keys[read] != n.path.name:   # a different run of spaces does not make a second name
                add(f"identity {_show(k)} is used by both {keys[read]} and {n.path.name}")
            keys.setdefault(read, n.path.name)
    # a display name is what a player's client knows an NPC by (the play API gives no id): two that are one
    # once folded (`fold_name`: full-width letters, case, a mark or a character nobody sees) could not be told apart
    names: dict[str, object] = {}
    for n in zone.npcs:
        other = names.setdefault(fold_name(n.name), n)
        if other is not n and " ".join(visible_form(other.name).split()) != " ".join(visible_form(n.name).split()):
            add(f"the names {_show(other.name)} (npcs/{other.path.name}) and {_show(n.name)} (npcs/{n.path.name}) are one "
                "name once folded (full-width letters, case, marks and invisible characters set aside): the names of a "
                "zone's NPCs must differ")
    phases = {p.id for p in zone._primary} | {p.id for _, ph in zone._extra for p in ph}  # type: ignore[attr-defined]
    declared: set[str] = set()
    rules: dict[str, dict] = {}
    owner: dict[str, str] = {}
    for q in zone.quests:
        declared.update(q.flags)
        for f, r in q.rules.items():
            if f in owner:
                add(f"flag_rules.{f}: defined in both {owner[f]} and {q.path.name}")
            owner.setdefault(f, q.path.name)
            rules.setdefault(f, r)
    npc_req = {n.id: list(n.requires_flags or []) for n in zone.npcs}
    if limits is not None:
        # Everything the analysis would build is sized first, from lengths alone: the flags, the
        # edges (flag rules and NPC appears_when lists), and the dependency graph once `npc_present`
        # is expanded into the NPCs' own requirements (a rule naming many NPCs multiplies).
        edges = sum(len(r.get("requires_flags", [])) + len(r.get("requires_any_flags", [])) + len(r.get("excludes_flags", []))
                    + len(r.get("npc_present", [])) + len(r.get("phases", []))
                    for r in rules.values())
        edges += sum(len(n.waits_for) + len(n.until_flags) + sum(len(p.when_flags) for p in n.periods) for n in zone.npcs) \
            + sum(len(q.until_flags) for q in zone.quests)
        expanded = sum(len(r.get("requires_flags", []))
                       + sum(len(npc_req.get(i, ())) for i in r.get("npc_present", []))
                       for r in rules.values())
        if len(declared) > limits.max_flags:
            add(f"this zone declares {len(declared)} world flags; more than {limits.max_flags} "
                "is refused for one validation (the reference analysis is bounded)")
        if edges > limits.max_edges:
            add(f"this zone declares {edges} flag-rule and appears_when edges; more than {limits.max_edges} "
                "is refused for one validation (the reference analysis is bounded)")
        if expanded > limits.max_dependency_edges:
            add(f"this zone's flag rules expand to {expanded} dependency edges once npc_present is replaced "
                f"by the NPCs' appears_when requirements; more than {limits.max_dependency_edges} "
                "is refused for one validation (the reference analysis is bounded)")
        if (len(declared) > limits.max_flags or edges > limits.max_edges
                or expanded > limits.max_dependency_edges):
            return
    npc_ids = {n.id for n in zone.npcs}
    shared = shared_flags_of(zone)             # bare flag -> owner zone id (the manifest's optional shared_flags)
    zone_id = zone_identity_of(zone)
    def qualified(where: str, f: str) -> None:
        """A `<zone_id>/<flag>` reference, in a flag rule or an `appears_when` (RFC-0002 §2.3): another zone's flag
        that shared_flags lists with that zone as its owner."""
        z, _, flag = f.partition("/")
        if z == zone_id:
            add(f"{where}: {_show(f)} names this zone; write a flag of this zone by its name, not as a qualified "
                "reference")
        elif flag in shared and shared[flag] != z:
            add(f"{where}: {_show(f)}: shared_flags lists {_show(flag)} with owner {_show(shared[flag])}, not "
                f"{_show(z)}")
        elif flag not in shared:
            add(f"{where}: {_show(f)} is not a shared flag (shared_flags does not list {_show(flag)})")

    for name, r in rules.items():
        for k in ("requires_flags", "requires_any_flags", "excludes_flags"):
            for f in r.get(k, []):
                if isinstance(f, str) and "/" in f:
                    if f.partition("/")[2] == name:
                        add(f"flag_rules.{name}.{k}: refers to itself")
                    qualified(f"flag_rules.{name}.{k}", f)
                else:
                    if f not in declared:
                        add(f"flag_rules.{name}.{k}: {_show(f)} is not declared in this zone")
                    if f == name:
                        add(f"flag_rules.{name}.{k}: refers to itself")
        for f in r.get("excludes_flags", []):           # RFC-0003 §2.5: one scope at both ends of a pair
            if isinstance(f, str) and "/" not in f and f in declared and f != name:
                mine, theirs = flag_layer(name, rules), flag_layer(f, rules)
                if mine != theirs:
                    add(_scope_pair_text(f"flag_rules.{name}.excludes_flags", name, mine, f, theirs))
        if set(r.get("requires_flags", [])) & set(r.get("excludes_flags", [])):
            add(f"flag_rules.{name}: a flag cannot be both required and excluded")
        one_of = set(r.get("requires_any_flags", []))
        if one_of & set(r.get("requires_flags", [])):
            add(f"flag_rules.{name}: requires_flags has a flag of requires_any_flags already, so that list asks for nothing: leave it out of one")
        if one_of & set(r.get("excludes_flags", [])):
            add(f"flag_rules.{name}: a flag of requires_any_flags is excluded too, so it is no way to this one: leave it out")
        for p in r.get("phases", []):
            if p not in phases:
                add(f"flag_rules.{name}.phases: {_show(p)} is not a phase of this zone")
        for i in r.get("npc_present", []):
            if i not in npc_ids:
                add(f"flag_rules.{name}.npc_present: {_show(i)} is not an NPC of this zone")
    env_zone = zone.env.get("zone_id") if isinstance(zone.env, dict) else None
    for f in sorted(declared):
        if f in shared and shared[f] != zone_id:
            add(f"flag {_show(f)} is a shared flag of {_show(shared[f])}: this zone may not declare it")
    # A legacy zone may state no id (no VENDOR memory); only a VENDOR uses it as a directory.
    if zone_id and any(p.tier == "VENDOR" for p in zone.personas):
        if zone_id.upper() in WINDOWS_DEVICE_STEMS:
            add(f"environment.yaml: zone_id {_show(zone_id)} names a device on Windows")
        elif not NAME_RE.fullmatch(zone_id):
            add("environment.yaml: a VENDOR needs a zone_id that can name its memory directory (a letter followed by "
                "up to 63 letters, digits, _ or -)")
    declared_elsewhere = "zone_id" in zone.readme_meta or any("zone_id" in q.meta for q in zone.quests)
    if declared_elsewhere and not isinstance(env_zone, str):
        add("environment.yaml: zone_id is required when README.md or a quest declares a zone_id")
    if isinstance(env_zone, str):
        if "zone_id" in zone.readme_meta and zone.readme_meta["zone_id"] != env_zone:
            add(f"README.md: zone_id {_show(zone.readme_meta['zone_id'])} does not match "
                f"environment.yaml {_show(env_zone)}")
        for q in zone.quests:
            if "zone_id" in q.meta and q.meta["zone_id"] != env_zone:
                add(f"quests/{q.path.name}: zone_id {_show(q.meta['zone_id'])} does not match "
                    f"environment.yaml {_show(env_zone)}")
    quest_ids = {q.meta.get("quest_id") for q in zone.quests}
    opening_quests = zone.readme_meta.get("opening_quests")
    for named in opening_quests if _strs(opening_quests) else ():
        if named not in quest_ids:
            add(f"README.md: opening_quests: {_show(named)} is not the quest_id of a quest of this zone")
    near = zone.readme_meta.get("near")
    if zone_id is not None and _strs(near) and zone_id in near:
        add(f"README.md: near: {_show(zone_id)} is this zone itself")
    _analyse_prerequisites(zone, rules, npc_req, limits, add)
    for where, refs in [(f"npcs/{n.path.name}: appears_when", dict.fromkeys((*n.waits_for, *n.until_flags)))
                        for n in zone.npcs] + [(f"quests/{q.path.name}: until_flags", q.until_flags) for q in zone.quests] \
            + [(f"npcs/{n.path.name}: periods.{p.id}.when_flags", dict.fromkeys(p.when_flags)) for n in zone.npcs for p in n.periods] \
            + [(where, (ref,)) for where, ref in (*event_refs(zone), *foe_refs(zone), *trade_refs(zone))]:
        for f in refs:
            if isinstance(f, str) and "/" in f:
                qualified(where, f)
            elif f not in declared:
                add(f"{where} flag {_show(f)} is not declared in this zone")
    try:
        _, warnings = _until_problems({zone_id or "": zone}, _step_counter(limits, "this zone's"), add)
        zone.warnings.extend(warnings.values())
    except _StepsSpent as spent:
        zone.unfinished.append(f"{spent} (what until_flags ends too early was not all looked for)")
        zone.warnings.append(zone.unfinished[-1])
    try:
        _choice_problems({zone_id or "": zone}, _step_counter(limits, "this zone's"), add)
    except _StepsSpent as spent:
        zone.unfinished.append(f"{spent} (what can never be, whichever flag of requires_any_flags holds, was not all looked for)")
        zone.warnings.append(zone.unfinished[-1])
    if why := opening(zone.readme_body or "")[1]:
        zone.warnings.append(f"README.md: the zone has no opening line: {why}; an opening is a quotation of plain text, by itself, "
                             "before the first `## `")
    zone.warnings.extend(f"README.md: {note}" for note in notes_on_places(zone.readme_body or ""))
    for name in names_too_short(zone.readme_body or ""):
        zone.warnings.append(f"README.md: the place {_show(name)} has a name of one character, too short to be told from the "
                             "same character in any other word: no model is told of it as a place of this zone; give it a "
                             "name of two characters or more")
    for n in zone.npcs:
        if set(n.requires_any_flags).intersection(n.requires_flags or ()):
            add(f"npcs/{n.path.name}: appears_when: requires_flags has a flag of requires_any_flags already, so that list asks for nothing: "
                "leave it out of one")
        if n.until_flags and not n.afterwards:
            zone.warnings.append(f"npcs/{n.path.name}: until_flags without afterwards: once {_show(n.name)} has left, nobody here can say "
                                 "where to; write a line of what anybody may say of it (appears_when.afterwards)")
    zone.warnings.extend(f"README.md: {note}" for note in _absent_in_places(zone, [(zone, n) for n in zone.npcs]))
    zone.warnings.extend(_afterwards_too_soon(zone, [(zone, n) for n in zone.npcs], [zone]))
    zone.warnings.extend(_absent_in_living(zone, [(zone, n) for n in zone.npcs]))
    living_problems(zone, add)
    event_problems(zone, rules, declared, add)
    foe_problems(zone, rules, declared, add)
    afterwards_problems(zone, add)
    if (open_still := trade_problems(zone, phases, declared, add, None if limits is None else limits.max_graph_steps)) is not None:
        zone.unfinished.append(open_still)
        zone.warnings.append(open_still)
    for n in zone.npcs:
        unknown = sorted(set(n.persona["daily_routine"]) - phases)
        if unknown:
            add(f"npcs/{n.path.name}: daily_routine keys {_list_text(unknown)} are not phases of this zone")
        for period in n.periods:
            other = sorted(set(period.card.persona["daily_routine"]) - phases - set(unknown))
            if other:
                add(f"npcs/{n.path.name}: periods.{period.id}: daily_routine keys {_list_text(other)} are not phases of this zone")
    if not zone.quests:
        return
    for q in zone.quests:
        if not q.flags:
            add(f"quests/{q.path.name}: declares no world flags")


def _cross_validate_personas(zone: Zone, add) -> None:
    """Persona files reference an NPC of this zone; persona_id and npc_id are both one-of-a-kind."""
    npc_ids = {n.id for n in zone.npcs}
    by_persona_id: dict[str, str] = {}
    by_npc_id: dict[str, str] = {}
    for p in zone.personas:
        where = f"personas/{p.path.name}"
        if p.npc_id not in npc_ids:
            add(f"{where}: npc_id {_show(p.npc_id)} is not an NPC of this zone")
        if p.id in by_persona_id:
            add(f"persona_id {_show(p.id)} is used by both {by_persona_id[p.id]} and {p.path.name}")
        by_persona_id.setdefault(p.id, p.path.name)
        if p.npc_id in by_npc_id:
            add(f"{where}: npc_id {_show(p.npc_id)} already has a persona ({by_npc_id[p.npc_id]})")
        by_npc_id.setdefault(p.npc_id, p.path.name)
    periods = {(n.id, period.id) for n in zone.npcs for period in n.periods}
    tiers = {p.npc_id: p.tier for p in reversed(zone.personas)}
    taken: dict[tuple[str, str], str] = {}
    for p in zone.period_personas:
        where = f"personas/{p.path.name}"
        if (p.npc_id, p.period) not in periods:
            add(f"{where}: period {_show(p.period)} is not a period of the card of NPC {_show(p.npc_id)} in this zone")
        elif p.npc_id not in tiers:
            add(f"{where}: NPC {_show(p.npc_id)} has no persona for the time before: a persona of a period stands for another one")
        elif tiers[p.npc_id] != p.tier:
            add(f"{where}: tier {p.tier} is not that of the NPC's other persona ({tiers[p.npc_id]}): what they remember does not change "
                "with a period")
        if p.id in by_persona_id:
            add(f"persona_id {_show(p.id)} is used by both {by_persona_id[p.id]} and {p.path.name}")
        by_persona_id.setdefault(p.id, p.path.name)
        if (p.npc_id, p.period) in taken:
            add(f"{where}: period {_show(p.period)} of {_show(p.npc_id)} already has a persona ({taken[p.npc_id, p.period]})")
        taken.setdefault((p.npc_id, p.period), p.path.name)


def flag_layer(flag: str, rules: dict[str, dict], shared: dict[str, str] | None = None,
               ref_scopes: dict[str, str] | None = None) -> str | None:
    """The layer a flag of a zone belongs to (RFC-0003 §2.1, as `World.rule_scope` tells it): its rule's `scope`,
    "player" when it says none, a shared flag too (scope and sharing are two dimensions, RFC-0002 §2.2). A
    `<zone_id>/<flag>` reference has its owner zone's scope: `ref_scopes` (the whole pack's, `pack_ref_scopes`) tells
    it; without them (one zone's validation) it is None, unknown (the audit of the whole pack judges it)."""
    if "/" in flag:
        return None if ref_scopes is None else ref_scopes.get(flag, "player")
    rule = rules.get(flag)
    return "world" if isinstance(rule, dict) and rule.get("scope") == "world" else "player"


def _scope_pair_text(where: str, name: str, scope: str, other: str, other_scope: str) -> str:
    """The error of an exclusive pair whose two ends are of two scopes (RFC-0003 §2.5, RFC-0002 §2.4)."""
    return (f"{where}: {_show(other)} is scope {other_scope} and {_show(name)} scope {scope}: the two ends of an "
            "exclusive pair must be of one scope")


def _one_layer(a: str | None, b: str | None) -> bool:
    """Whether two flags' layers (`flag_layer`) are one: an unknown layer (a reference, in one zone's validation) is
    taken as the other end's, since the audit of the whole pack refuses a pair of two scopes."""
    return a is None or b is None or a == b


def pack_ref_scopes(zones: dict[str, Zone]) -> dict[str, str]:
    """The scope of every shared flag of a pack as `<owner>/<flag>` -> "player" or "world": its owner zone's rule,
    "player" when it says none. `zones` maps each zone id to its Zone."""
    out: dict[str, str] = {}
    for zid, zone in zones.items():
        rules: dict[str, dict] = {}
        for q in zone.quests:
            for f, r in q.rules.items():
                rules.setdefault(f, r)
        for flag, owner in shared_flags_of(zone).items():
            if owner == zid:
                out[f"{zid}/{flag}"] = flag_layer(flag, rules)
    return out


def _step_counter(limits: ValidationLimits | None, whose: str):
    """`charge(amount)`: counts the steps of one prerequisite analysis; past `max_graph_steps` it is `_StepsSpent`."""
    steps = 0

    def charge(amount: int = 1) -> None:
        nonlocal steps
        steps += amount
        if limits is not None and steps > limits.max_graph_steps:
            raise _StepsSpent(f"the flag-prerequisite analysis needs more than {limits.max_graph_steps} steps: "
                              f"{whose} flag graph is too large to analyse in one validation")

    return charge


def _walk(deps: dict[str, set[str]], charge, on_loop, finished) -> bool:
    """Walk a graph of flags depth first, in name order, iteratively (a long chain is a loop here, not a recursion
    depth): `finished` gets each flag after everything it needs, `on_loop` each loop, from the flag the walk met it at
    and closed by that flag again; without `on_loop` the walk ends at the first loop. False when there was one. Every
    edge, and the length of every loop, is counted by `charge`."""
    place: dict[str, int] = {}          # the flags on the current path, and where on it
    done: set[str] = set()
    loop_found = False
    for root in sorted(deps):
        if root in done:
            continue
        path, place[root] = [root], 0
        charge(len(deps[root]) + 1)
        frames = [iter(sorted(deps[root]))]
        while path:
            advanced = False
            for d in frames[-1]:
                if d in done:
                    continue
                if d in place:
                    loop_found = True
                    if on_loop is None:
                        return False
                    charge(len(path) - place[d])
                    on_loop(path[place[d]:] + [d])
                    continue
                place[d] = len(path)
                path.append(d)
                below = deps.get(d, ())
                charge(len(below) + 1)
                frames.append(iter(sorted(below)))
                advanced = True
                break
            if advanced:
                continue
            f = path.pop()               # everything f needs is finished (when there is no loop)
            frames.pop()
            del place[f]
            done.add(f)
            finished(f)
    return not loop_found


class _LayerPairs:
    """The exclusive pairs of one layer, and which of their flags each flag needs.

    Each flag that is an end of a pair gets a bit, in name order. What a flag needs is two integers, made once from
    those of its direct prerequisites: the ends of pairs among its transitive prerequisites, and the flags those ends
    exclude. A flag both in the one and in the other is an end of a pair the flag needs whole, so a graph without a
    dead end costs a few unions per edge however many pairs there are. What a flag of `stops` needs is not passed on to
    the flags that need it."""

    def __init__(self, pairs: list[tuple[str, str]], stops: set[str], charge):
        self.stops, self.charge = stops, charge
        self.names = sorted({end for pair in pairs for end in pair})
        self.bit = {name: 1 << i for i, name in enumerate(self.names)}
        self.partners: dict[str, int] = {}
        for a, b in pairs:
            self.partners[a] = self.partners.get(a, 0) | self.bit[b]
            self.partners[b] = self.partners.get(b, 0) | self.bit[a]
        self.needs: dict[str, tuple[int, int]] = {}

    def need(self, flags) -> tuple[int, int]:
        """(the ends of pairs, what they exclude) once all of `flags` must hold."""
        ends = excluded = 0
        for d in flags:
            ends |= self.bit.get(d, 0)
            excluded |= self.partners.get(d, 0)
            if d not in self.stops:
                below = self.needs.get(d, (0, 0))
                ends |= below[0]
                excluded |= below[1]
        return ends, excluded

    def with_itself(self, flag: str) -> tuple[int, int]:
        """`need` for establishing `flag`: its prerequisites, and the flag itself."""
        ends, excluded = self.needs.get(flag, (0, 0))
        return ends | self.bit.get(flag, 0), excluded | self.partners.get(flag, 0)

    def clashes(self, need: tuple[int, int]):
        """(a, b), a before b, in name order: every pair with both ends in `need`."""
        ends, excluded = need
        dead = ends & excluded
        while dead:
            low = dead & -dead
            dead ^= low
            first = self.names[low.bit_length() - 1]
            self.charge(1)
            hits = self.partners[first] & ends & ~((low << 1) - 1)        # only the partners after `first`
            while hits:
                high = hits & -hits
                hits ^= high
                self.charge(1)
                yield first, self.names[high.bit_length() - 1]


class _Prerequisites:
    """The prerequisites of a graph of flags, and the exclusive pairs among them (RFC-0002 §2.5).

    `deps` maps a flag to the flags it needs directly, `pairs` lists the exclusive pairs as (flag, flag, layer: "world"
    or "player"), `world` holds the `scope: world` flags. Flags are monotonic and a pair is symmetric, so a flag or an
    NPC whose prerequisites hold both ends of a pair can never be reached. Which prerequisites count depends on the
    layer of the pair (RFC-0003 §2.5):

    - a pair of world flags: all of them, transitively. The world layer is one layer, whoever established what;
    - a pair of player flags: they exclude each other for one player only, and a world flag met on the way may have
      been established by another player, so what that world flag needs is not counted. The flag looked at is
      established by the player it is looked at for: its own prerequisites count, whatever its scope."""

    def __init__(self, deps: dict[str, set[str]], pairs: list[tuple[str, str, str]], world: set[str], charge):
        self.deps, self.world, self.charge = deps, world, charge
        self.layers = [_LayerPairs([(a, b) for a, b, layer in pairs if layer == name], stops, charge)
                       for name, stops in (("world", set()), ("player", world))]
        # the size of what is kept per flag, so that a pack of many flags and many pairs stays bounded
        charge(len(deps) * (sum(len(layer.names) for layer in self.layers) // 256))

    def walk(self, on_loop=None) -> bool:
        """Follow every prerequisite (`_walk`), each loop to `on_loop`; without one the walk ends at the first. False
        when there was a loop: then nothing is known of the pairs."""
        return _walk(self.deps, self.charge, on_loop, self.finish)

    def finish(self, flag: str) -> bool:
        """Work out which flags of a pair `flag` needs, as far as that is worked out for what it needs itself: whether it is more than
        was known."""
        more = False
        for layer in self.layers:
            need = layer.need(self.deps.get(flag, ()))
            more |= need != layer.needs.get(flag, (0, 0))
            layer.needs[flag] = need
        return more

    def clashes_of_flag(self, flag: str):
        """The pairs (a, b), a before b and in name order, that establishing `flag` needs both ends of."""
        return merge(*(layer.clashes(layer.with_itself(flag)) for layer in self.layers))

    def clashes_of_all(self, flags):
        """The same once all of `flags` must hold together (an NPC's `appears_when`)."""
        return merge(*(layer.clashes(layer.need(flags)) for layer in self.layers))


def _direct_prerequisites(rule: dict, npc_req: dict[str, list[str]]) -> set[str]:
    """What a flag rule needs directly: its `requires_flags`, and the `appears_when` flags of its `npc_present`."""
    return set(rule.get("requires_flags", [])) | {f for npc in rule.get("npc_present", []) for f in npc_req.get(npc, [])}


def _analyse_prerequisites(zone: Zone, rules: dict[str, dict], npc_req: dict[str, list[str]],
                           limits: ValidationLimits | None, add) -> None:
    """Circular prerequisites, then prerequisites that include both flags of an exclusive pair (`_Prerequisites`): flag
    rules and NPCs. Both are errors: a loop can never be met, and neither can a pair whose two flags exclude each
    other for good (RFC-0002 §2.5). Only when the step budget is spent while looking for the pairs is there a warning
    instead (`Zone.warnings`: not all were looked for), and the validation goes on; `Zone.unfinished` holds it too, for
    who needs the answer: a strict audit, a pack loaded whole.

    Only a pair of one layer (`flag_layer`) is counted; a pair of two layers is an error of its own (RFC-0003 §2.5:
    `_cross_validate` in one zone, `cross_zone_validate` across zones), and a `<zone_id>/<flag>` reference, whose layer
    one zone cannot know, is taken as its other end's (`_one_layer`). A reference is a flag without prerequisites
    here: what it needs in its own zone is followed by `cross_zone_prerequisites`."""
    charge = _step_counter(limits, "this zone's")
    node = _own_node(zone_identity_of(zone))
    untold = _Untold(zone, _waiting_npcs([(None, zone)], lambda _zid, ref: node(ref)), node, charge)
    if limits is not None and (implied := untold.edges()) > limits.max_dependency_edges:
        add(f"this zone's flags without a trigger wait for {implied} dependency edges in all (what their quests wait for); more than "
            f"{limits.max_dependency_edges} is refused for one validation (the reference analysis is bounded)")
        return
    always = untold.always()
    direct = {f: _direct_prerequisites(rules.get(f, {}), npc_req) for f in dict.fromkeys((*rules, *always))}
    deps = {f: needs | always.get(f, set()) for f, needs in direct.items()}
    pairs = [(a, b, flag_layer(a, rules)) for a, r in rules.items() for b in r.get("excludes_flags", [])
             if a != b and _one_layer(flag_layer(a, rules), flag_layer(b, rules))]
    graph = _Prerequisites(deps, pairs, {f for f in rules if flag_layer(f, rules) == "world"}, charge)
    sound = graph.walk(lambda loop: add(f"circular flag prerequisites ({_VIA}): " + _loop_text(loop, limits)
                                       + _untold_too(loop, direct)))
    if sound:
        for flag in _never_told_of(deps, untold.by, charge):
            add(_never_told_text(flag))
    if not sound or not pairs:
        return
    try:
        charge(len(pairs) + 1)
        ends = _DeadEnds(graph, direct, untold.by, pairs, graph.world, charge,
                         limits.max_dependency_edges if limits is not None else None)
        for f in sorted(deps):
            charge(1)
            clashes = ends.of_flag(f)
            for a, b in clashes:
                add(_dead_flag_text(f, a, b))
            if not clashes and f in ends.no_way:
                add(_dead_ways_text(f, ends.no_way[f]))
        for n in zone.npcs:
            required = n.requires_flags or []
            charge(len(required) + 1)
            for a, b in ends.of_all(required):
                add(_dead_npc_text(n, a, b))
    except _StepsSpent as spent:
        zone.unfinished.append(f"{spent} (the mutually exclusive prerequisites were not all looked for)")
        zone.warnings.append(zone.unfinished[-1])


def _dead_flag_text(flag: str, a: str, b: str, where: str = "") -> str:
    return (f"flag_rules.{flag}: prerequisites include mutually exclusive flags {a!r} and {b!r} "
            f"(it can never unlock{where})")


def _dead_npc_text(npc, a: str, b: str, where: str = "") -> str:
    return (f"npcs/{npc.path.name}: appears_when needs mutually exclusive flags {a!r} and {b!r} "
            f"(the NPC can never appear{where})")


def cross_zone_prerequisites(zones: list[Zone], limits: ValidationLimits | None = None,
                             warnings: list[str] | None = None, *, charge=None) -> list[str]:
    """The flags and the NPCs of a world pack whose prerequisites, followed from zone to zone, include both flags of an
    exclusive pair, whichever zone declares it (RFC-0002 §2.5): the errors of `cross_zone_validate`.

    The graph is the one `_pack_loops` looks for loops in: a node per flag as `<zone_id>/<flag>`, a reference being the
    owner's flag. So a pair one zone declares is looked for in every zone, and what a shared flag needs in its own zone
    counts for the zones that need it. What one zone sees on its own is that zone's error (`cross_validate`), and only
    zones that validate, with a zone id no other zone states, are looked at: nothing is listed twice. A pack in which
    nothing of one zone needs a flag of another has nothing to follow. Each message starts with `zones/<zone_id>: `, names a flag of
    that zone by its name and any other as `<zone_id>/<flag>`, and says which zones declare the pair. With limits at
    most `max_diagnostics` are listed; when the step budget is spent (`charge` goes on counting where the caller's work
    ended) the rest is not looked for, and `warnings` (when given) says so."""
    by_id: dict[str, Zone] = {}
    repeated: set[str] = set()
    for z in zones:
        zid = zone_identity_of(z)
        if zid is None or not z.valid:
            continue
        if zid in by_id:
            repeated.add(zid)
        by_id.setdefault(zid, z)
    for zid in repeated:
        del by_id[zid]
    deps: dict[str, set[str]] = {}
    direct: dict[str, set[str]] = {}
    world: set[str] = set()
    declared: dict[tuple[str, str], list[str]] = {}         # an exclusive pair -> the zones that declare it
    order = sorted(by_id)
    rules_of = {zid: _zone_rules(by_id[zid]) for zid in order}
    charge = charge if charge is not None else _step_counter(limits, "this world pack's")
    waiting = _waiting_npcs(by_id.items(), _node)
    by: dict[str, list[_Told]] = {}
    try:
        for zid in order:
            npc_req = {n.id: list(n.requires_flags or []) for n in by_id[zid].npcs}
            untold = _Untold(by_id[zid], waiting, lambda ref, zid=zid: _node(zid, ref), charge)
            charge(untold.edges())
            by.update(untold.by)
            for flag, needs in untold.always().items():
                deps.setdefault(flag, set()).update(needs)
                direct.setdefault(flag, set())
            for flag, rule in rules_of[zid].items():
                node = f"{zid}/{flag}"
                needs = {_node(zid, ref) for ref in _direct_prerequisites(rule, npc_req)}
                deps.setdefault(node, set()).update(needs)
                direct.setdefault(node, set()).update(needs)
                if flag_layer(flag, rules_of[zid]) == "world":
                    world.add(node)
                for ref in rule.get("excludes_flags", []):
                    if ref != flag:
                        where = declared.setdefault(tuple(sorted((node, _node(zid, ref)))), [])
                        if zid not in where:
                            where.append(zid)
    except _StepsSpent as spent:
        if warnings is not None:
            warnings.append(f"{spent} ({_PAIRS_LEFT})")
        return []
    # a pair of two scopes, or with a zone that is not looked at, is another error's
    pairs = [(a, b, "world" if a in world else "player") for a, b in sorted(declared)
             if (a in world) == (b in world) and all(end.rpartition("/")[0] in by_id for end in (a, b))]
    if not pairs or not (any(True for z in by_id.values() for _ in _qualified_refs(z))
                         or any(need.rpartition("/")[0] != flag.rpartition("/")[0]
                                for flag, quests in by.items() for told in quests for some in (told.all_of, *told.one_of) for need in some)):
        return []
    out: list[str] = []
    add = _diagnostic_sink(out, limits)

    def spelled(zid: str, a: str, b: str) -> tuple[str, str, str]:
        ends = sorted(end[len(zid) + 1:] if end.rpartition("/")[0] == zid else end for end in (a, b))
        where = ", ".join(repr(z) for z in declared[(a, b)])
        return ends[0], ends[1], f"; the pair is declared in zone {where}"

    try:
        graph = _Prerequisites(deps, pairs, world, charge)
        charge(len(pairs) + 1)
        if not graph.walk():                                    # `_pack_loops` lists the loops
            return out
        ends = _DeadEnds(graph, direct, by, pairs, world, charge)
        of_zone: dict[str, list[str]] = {}
        for node in sorted(deps):
            of_zone.setdefault(node.rpartition("/")[0], []).append(node)
        for zid in order:
            for node in of_zone.get(zid, ()):
                charge(1)
                flag, clashes = node.rpartition("/")[2], ends.of_flag(node)
                for a, b in clashes:
                    add(f"zones/{zid}: {_dead_flag_text(flag, *spelled(zid, a, b))}")
                if not clashes and node in ends.no_way:
                    add(f"zones/{zid}: {_dead_ways_text(flag, ends.no_way[node])}")
            for n in by_id[zid].npcs:
                required = [_node(zid, ref) for ref in n.requires_flags or []]
                charge(len(required) + 1)
                for a, b in ends.of_all(required):
                    add(f"zones/{zid}: {_dead_npc_text(n, *spelled(zid, a, b))}")
    except _StepsSpent as spent:
        if warnings is not None:
            warnings.append(f"{spent} ({_PAIRS_LEFT})")
    except _AnalysisStop as full:
        out.append(str(full))
    return out


def _node(zid: str, ref: str) -> str:
    """A flag reference of zone `zid` as a node of the pack's graph: `<zone_id>/<flag>`."""
    return ref if "/" in ref else f"{zid}/{ref}"
