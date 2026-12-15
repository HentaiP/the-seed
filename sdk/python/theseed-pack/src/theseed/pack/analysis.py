"""The cross-file analysis of a zone: identities, flags, phases, NPC requirements, routines and personas."""

from __future__ import annotations

from theseed.core.limits import ValidationLimits
from theseed.core.text import _list_text, _show, visible_form
from theseed.core.types import Zone


class _AnalysisStop(Exception):
    """A budget of the cross-file analysis is spent; the message is the one error that says so."""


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


def _loop_text(loop: list[str], limits: ValidationLimits | None) -> str:
    """A prerequisite loop as text; with limits a long one keeps both ends so a message stays short."""
    if limits is None or len(loop) <= 12:
        return " → ".join(loop)
    return " → ".join(loop[:6]) + f" → … ({len(loop) - 11} more) … → " + " → ".join(loop[-5:])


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
    for n in zone.npcs:
        for k in dict.fromkeys((n.id, n.name, *n.aliases)):    # each once, in the card's order: a set's order changes
            # with the hash seed of the process, and with it the order of these messages and which ones a cap keeps
            read = " ".join(visible_form(k).split())        # two identities that read the same are one identity: a filler or
            if read in keys and keys[read] != n.path.name:   # a different run of spaces does not make a second name
                add(f"identity {_show(k)} is used by both {keys[read]} and {n.path.name}")
            keys.setdefault(read, n.path.name)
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
        edges = sum(len(r.get("requires_flags", [])) + len(r.get("excludes_flags", []))
                    + len(r.get("npc_present", [])) + len(r.get("phases", []))
                    for r in rules.values())
        edges += sum(len(n.requires_flags or ()) for n in zone.npcs)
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
    for name, r in rules.items():
        for k in ("requires_flags", "excludes_flags"):
            for f in r.get(k, []):
                if f not in declared:
                    add(f"flag_rules.{name}.{k}: {_show(f)} is not declared in this zone")
                if f == name:
                    add(f"flag_rules.{name}.{k}: refers to itself")
        if set(r.get("requires_flags", [])) & set(r.get("excludes_flags", [])):
            add(f"flag_rules.{name}: a flag cannot be both required and excluded")
        for p in r.get("phases", []):
            if p not in phases:
                add(f"flag_rules.{name}.phases: {_show(p)} is not a phase of this zone")
        for i in r.get("npc_present", []):
            if i not in npc_ids:
                add(f"flag_rules.{name}.npc_present: {_show(i)} is not an NPC of this zone")
    env_zone = zone.env.get("zone_id") if isinstance(zone.env, dict) else None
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
    _analyse_prerequisites(zone, rules, npc_req, limits, add)
    for n in zone.npcs:
        for f in n.requires_flags or []:
            if f not in declared:
                add(f"npcs/{n.path.name}: appears_when flag {_show(f)} is not declared in this zone")
        unknown = sorted(set(n.persona["daily_routine"]) - phases)
        if unknown:
            add(f"npcs/{n.path.name}: daily_routine keys {_list_text(unknown)} are not phases of this zone")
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


def _analyse_prerequisites(zone: Zone, rules: dict[str, dict], npc_req: dict[str, list[str]],
                           limits: ValidationLimits | None, add) -> None:
    """Circular prerequisites, then mutually exclusive prerequisites (flag rules and NPCs).

    Every flag name gets a bit, in name order. A flag's transitive prerequisites are one integer
    (`closure`), computed once per flag in post-order from its direct ones, so a zone of N flags
    costs one big-integer union per edge instead of building N sets of up to N names. Exclusion pairs are
    stored once per flag as a mask and are never sorted per rule: walking the set bits in
    ascending order lists the pairs in name order, which is the order the old per-rule scan of
    the sorted pairs produced.
    """
    deps = {f: set(r.get("requires_flags", [])) | {x for i in r.get("npc_present", []) for x in npc_req.get(i, [])}
            for f, r in rules.items()}
    exclusions = [(a, b) for a, r in rules.items() for b in r.get("excludes_flags", []) if a != b]
    universe = set(deps)
    for members in deps.values():
        universe |= members
    for a, b in exclusions:
        universe.update((a, b))
    for n in zone.npcs:
        universe.update(n.requires_flags or ())
    names = sorted(universe)
    index = {name: i for i, name in enumerate(names)}
    steps = 0

    def charge(amount: int = 1) -> None:
        nonlocal steps
        steps += amount
        if limits is not None and steps > limits.max_graph_steps:
            raise _AnalysisStop(f"the flag-prerequisite analysis needs more than {limits.max_graph_steps} steps: "
                                "this zone's flag graph is too large to analyse in one validation")

    state: dict[str, int] = {}          # 1 = on the current path, 2 = finished
    closure: dict[str, int] = {}        # flag -> bit set of everything it transitively requires
    cycle_found = False
    for root in sorted(deps):
        if state.get(root) == 2:
            continue
        state[root] = 1
        path = [root]
        charge(len(deps[root]) + 1)
        frames = [iter(sorted(deps[root]))]
        while path:
            advanced = False
            for d in frames[-1]:
                seen = state.get(d)
                if seen == 2:
                    continue
                if seen == 1:
                    cycle_found = True
                    add("circular flag prerequisites (via requires_flags / appears_when of npc_present): "
                        + _loop_text(path[path.index(d):] + [d], limits))
                    continue
                state[d] = 1
                path.append(d)
                below = deps.get(d, ())
                charge(len(below) + 1)
                frames.append(iter(sorted(below)))
                advanced = True
                break
            if advanced:
                continue
            f = path.pop()               # every prerequisite of f is finished (when there is no cycle)
            frames.pop()
            mask = 0
            for d in deps.get(f, ()):
                mask |= (1 << index[d]) | closure.get(d, 0)
            closure[f] = mask
            state[f] = 2
    if cycle_found:
        return
    partners: dict[int, int] = {}       # flag bit index -> bit set of the flags it excludes (and vice versa)
    for a, b in exclusions:
        ia, ib = index[a], index[b]
        partners[ia] = partners.get(ia, 0) | (1 << ib)
        partners[ib] = partners.get(ib, 0) | (1 << ia)
    charge(len(exclusions) + 1)
    if not partners:
        return
    with_partner = 0
    for i in partners:
        with_partner |= 1 << i

    def clashes(need: int):
        """(a, b) with a before b by name: mutually exclusive flags that are both in `need`."""
        candidates = need & with_partner
        while candidates:
            low = candidates & -candidates
            candidates ^= low
            first = low.bit_length() - 1
            charge(1)
            hits = partners[first] & need & ~((low << 1) - 1)        # only the partners after `first`
            while hits:
                high = hits & -hits
                hits ^= high
                charge(1)
                yield names[first], names[high.bit_length() - 1]

    for f in sorted(rules):
        charge(1)
        need = closure.get(f, 0) | (1 << index[f])
        for a, b in clashes(need):
            add(f"flag_rules.{f}: prerequisites include mutually exclusive flags {a!r} and {b!r} "
                "(it can never unlock)")
    for n in zone.npcs:
        required = n.requires_flags or []
        charge(len(required) + 1)
        need = 0
        for f in required:
            need |= (1 << index[f]) | closure.get(f, 0)
        for a, b in clashes(need):
            add(f"npcs/{n.path.name}: appears_when needs mutually exclusive flags {a!r} and {b!r} "
                "(the NPC can never appear)")
