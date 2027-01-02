"""What a player has, and what changes hands: the engine's count, by what the author wrote (`theseed.pack.trades`).

A bag is plain data: `{"money": n, "items": {<item id>: n}, "once": ["<zone id>/<trade id>", ...]}` (the trades that
are made once, and those that came with a flag; one of the pack is `*/<trade id>`), and, where there is something in it, `daily`, what the
player made of the trades that are so often a day (`{<reference>: {"made": n, "since": minute}}`), and `made_up`, the things they were
given to catch up with the pack (`caught_up`) and were not told of yet (`{<item id>: n}`). Nothing here changes one: `settle`
says what a trade makes of it, and whoever commits the turn puts that in its place, or nothing at all. No number comes from a model or
from a player, for no function takes one. Money is in `money` and nowhere else: no item is called so.
"""

from __future__ import annotations

import hashlib
import re
from bisect import bisect_right
from collections import Counter
from dataclasses import replace
from functools import cache
from typing import NamedTuple

from theseed.core.ids import NAME_RE
from theseed.core.numeric import MAX_NUMBER
from theseed.core.text import as_read, names_of, tells_of
from theseed.core.types import asked_holds
from theseed.pack.trades import MAX_MONEY, MONEY, mentions, name_words

from .combat import roll
from .pack import PackZonesError, zones_of_pack

#: more than any count may be, whatever a pack said when it was saved
_MOST = 2 ** 53


# One allowance for the whole migration, not one per candidate, helper or
# recursive date calculation. Bound queued paths as well as visited states.
_SEARCH_STATES = 65_536
_SEARCH_STEPS = 2_000_000


class _Deferred(Exception):
    pass


class _Search:
    def __init__(self):
        self.states = _SEARCH_STATES
        self.steps = _SEARCH_STEPS

    def step(self, count=1):
        self.steps -= count
        if self.steps < 0:
            raise _Deferred

    def queue(self):
        self.states -= 1
        if self.states < 0:
            raise _Deferred


class Dealt(NamedTuple):
    """What a trade did: what the player gave and what they got (of a reward, as much of it as they can have), the bag and the
    stock of the zone after it, and what of a reward there was no room for (`left`)."""

    trade: object
    gave: dict[str, int]
    got: dict[str, int]
    bag: dict
    stock: dict
    left: dict[str, int] = {}


#: the keys of a bag that are there only when there is something in them
DAILY, MADE_UP = "daily", "made_up"
#: marks among the trades made once, which no trade can have for its name: that a night at an inn is over before its time, which inn was the last
#: (each zone may have its own clock), that the first of a thing was had
#: (`Trade.first`), and what was drunk in a 3D scene lately. (There, and in no
#: key of their own, an older engine reads the bag as it always did.)
ADVANCED = "*/advanced:"
STAY, SHIFTED = "*/stay:", "*/shifted:"
WORN, SLEPT, FIRST, DRUNK = "*/worn:", "*/slept:", "*/first:", "*/drunk:"


def opening(zone) -> dict:
    """The bag of somebody who just came to this world."""
    has = zone.starts_with
    return {"money": has.get(MONEY, 0), "items": {key: n for key, n in has.items() if key in (zone.items or {})}, "once": []}


def pack_complete(zones: dict) -> bool:
    """A declared count is a lower bound, not proof that every zone was supplied."""
    first = next(iter(zones.values()))
    if not all(zone.trades_known for zone in zones.values()):
        return False
    if len(zones) < first.world.get("topology", {}).get("total_zones", 0):
        return False
    roster = next((zone.pack_zone_ids for zone in zones.values() if zone.pack_zone_ids is not None), None)
    if roster is None:  # Individually loaded zones have no record of their siblings.
        try:
            roster = zones_of_pack(first.root, [])[0].keys()
        except (PackZonesError, SystemExit, OSError):
            return False
    return zones.keys() == roster


def pending_trades(zones: dict, theirs: dict, done: set):
    """Flag trades not yet accounted for, by their owner's zone."""
    return [(f"{zid}/{trade.id}", trade) for zid, zone in zones.items() if (mine := theirs.get(zid)) for trade in zone.trades
            if trade.flag is not None and trade.flag in mine and f"{zid}/{trade.id}" not in done]


def caught_up(bag: dict | None, zones: dict, theirs: dict, held: dict, *, partial: bool = False, multiplayer: bool = False,
              fights=(), helpers=(), events=()) -> dict:
    """The bag of a player as the pack is now, or `bag` itself when it has nothing to catch up with. A flag may have been set before the pack
    had a trade for it: before anybody kept count (`bag` is None: it is opened, with what somebody new has), or before its author wrote one.
    Of what those trades would have brought, the player is given what is still asked of them and they do not have (MADE_UP). `zones`: every
    zone of the pack by id, as far as it is known; `theirs`: the flags this player set, by zone; `held`: every flag that holds for them,
    whoever set it. `fights`: saved fights by zone. `events`: clock and event state by zone (None if invalid).
    Each helper contributes personal flags, current zone and any fight there.
    Only request a partial advance when all prior spending is known; save migration waits for the whole pack.

    Three loaves were taken and one was handed over before: two are made up for, as two are still to be handed over. A thing nobody will ask
    for any more, and money, are not: that is done. Each such trade is theirs from then on (`once`), and is gone by a single time."""
    if bag is None:
        bag = opening(next(iter(zones.values())))
    if held.keys() - zones.keys():
        return bag
    done = set(bag["once"])
    late = pending_trades(zones, theirs, done)
    if not late or not partial and not pack_complete(zones):
        return bag
    had = Counter()
    for _, trade in late:
        had.update(trade.gets)
        had.subtract(trade.gives)
    wanted: dict[str, int] = {}
    try:
        deliveries = _deliveries(zones, held, multiplayer, dict(fights), helpers, done, dict(events))
    except _Deferred:
        # Incomplete evidence is not a refusal. Keep even partial advances
        # intact and retry against the next save/pack; never consume once.
        return bag
    for trade in deliveries:
        for key, n in trade.gives.items():
            wanted[key] = wanted.get(key, 0) + n
    # Until the whole pack is known, count what was made up, not the trade: another zone may need the rest.
    advanced = Counter()
    for ref in done:
        if ref.startswith(ADVANCED) and (mark := re.fullmatch(r"([0-9]{1,16}):(.+)", ref[len(ADVANCED):])):
            advanced[mark[2]] += int(mark[1])
    had.subtract(advanced)
    items = next(iter(zones.values())).items
    made_up = {key: n for key in items if (n := min(had.get(key, 0), min(wanted.get(key, 0), items[key].most) - has(bag, key))) > 0}
    if partial and not made_up:
        return bag
    once = [ref for ref in bag["once"] if not ref.startswith(ADVANCED)]
    if partial:
        advanced.update(made_up)
        once.extend(f"{ADVANCED}{n}:{key}" for key, n in sorted(advanced.items()))
    else:
        once.extend(ref for ref, _ in late)
    out = {**bag, "once": once}
    if made_up:
        out["items"] = {**bag["items"], **{key: has(bag, key) + n for key, n in made_up.items()}}
        before = bag.get(MADE_UP, {})             # (what they were not told of yet)
        out[MADE_UP] = {**before, **{key: before.get(key, 0) + n for key, n in made_up.items()}}
    return out


def _first_window(start, step, period, width):
    """First n >= 0 with (start + n * step) % period < width, or None."""
    if start < width:
        return 0
    if not step:
        return None
    # Reflect a backwards walk so each recursion at least halves the period.
    if step * 2 > period:
        start, step = (width - 1 - start) % period, period - step
    # Only the first point after a wrap can enter the window. Its overshoot
    # follows the same problem modulo the step, starting at the first wrap.
    skips = _first_window((start - period) % step, -period % step, step, width)
    if skips is not None:
        return ((skips + 1) * period - start + step - 1) // step


def _intersections(clocks, lengths, cut, budget):
    """First phase edges and pairwise intersections, including shifted deadlines."""
    windows = {}
    for clock in clocks:
        period = sum(clock)
        boundaries = windows.setdefault(period, set())
        edge = 0
        for minutes in clock:
            budget.step(1 + len(lengths.get(period, ())))
            boundaries.add(edge)
            for length in lengths.get(period, ()):
                boundaries.update(((edge - length) % period, (edge - length + 1) % period))
            edge += minutes
    for step, edges in windows.items():
        # A deadline can land in a later cycle than the action that starts it.
        for edge in edges:
            yield cut + (edge - cut) % step
        for period, boundaries in windows.items():
            if step == period:
                continue
            budget.step(len(edges) * len(boundaries))
            ordered = sorted(boundaries)
            for edge in edges:
                at = cut + (edge - cut) % step
                for left, right in zip(ordered, ordered[1:] + [period]):
                    n = _first_window((at - left) % period, step % period, period, right - left)
                    if n is not None:
                        yield at + n * step


class _EventRun(NamedTuple):
    # Absent: may start. No stage: spent. Otherwise keep the stage across flag changes.
    zone: str
    key: str
    stage: str | None
    stopped: bool = False
    contributed: frozenset = frozenset()
    ended: int | None = None
    since: int = 0


def saved_living(world, minute, living) -> dict:
    """What the zone still has of the living state of a solo snapshot, for catch-up; ValueError when its clock or that state is none.
    What a changed pack no longer has goes first, as when the save itself is opened. Nothing kept is an empty view."""
    from .living import check_living, living_that_fits

    if type(minute) is not int or not 0 <= minute <= MAX_NUMBER:
        raise ValueError(f"the minute must be an integer from 0 to {MAX_NUMBER}")
    if isinstance(living, dict):
        living, _ = living_that_fits(world, living, minute)
    if living != {}:
        check_living(world, living, minute=minute)
    return living


def _deliveries(zones: dict, held: dict, multiplayer: bool, fights: dict, helpers, done, events):
    """A future world flag may come from another player. Even an exported player flag is still personal."""
    from .state import Reader, World, names_absent, player_layer_pairs, world_layer_pairs

    if None in events.values():
        raise _Deferred
    budget = _Search()
    worlds = {zid: World(zone) for zid, zone in zones.items()}
    # A search need not visit every saved zone. Check them before projecting away the rest of their state.
    try:
        events = {zid: (minute, saved_living(worlds[zid], minute, living)) for zid, (minute, living) in events.items()}
    except ValueError as exc:
        raise _Deferred from exc
    pairs, personal = world_layer_pairs(worlds), player_layer_pairs(worlds)
    unknown = {ref for ref, owner in next(iter(worlds.values())).shared_declared.items() if owner not in worlds}

    def explore(current, ongoing, future, exported):
        shared = {f"{zid}/{flag}" for zid, flags in current.items() for flag in flags if worlds[zid]._owns(flag)}
        exports = shared | unknown | exported
        possible = {zid: future[zid].union(current.get(zid, ())) for zid in zones}
        for zid, world in worlds.items():
            world.fight = ongoing.get(zid)
            world.flags, world.shared_flags, world.zone_flags = set(current.get(zid, ())), shared, current
            world.pack_pairs, world.player_pack_pairs = pairs, personal
            world.may_hold = lambda ref, local=possible[zid]: ref in local or ref in exports
        # Possible choices open prerequisites but never close off alternatives.
        changed_world = False
        while True:
            changed = False
            for zid, world in worlds.items():
                budget.step(1 + len(world.rules) + len(possible[zid]))
                new = world.settable_flags(later=True) - possible[zid]
                if new:
                    changed = True
                    possible[zid].update(new)
                    exports.update(f"{zid}/{f}" for f in new if world._owns(f))
                    gained = {f for f in new if world.rule_scope(f) == "world"}
                    if gained:
                        changed_world = True
                        future[zid].update(gained)
                        exported.update(f"{zid}/{f}" for f in gained if world._owns(f))
            if not changed:
                return changed_world, possible

    players = []
    if multiplayer:
        common = {zid: {f for f in flags if worlds[zid].rule_scope(f) == "world"} for zid, flags in held.items()}
        # Keep a newcomer and one representative per history. A second identical fighter can help the first.
        histories = {(frozenset(), None): ({}, {})}
        for flags, zone, fight in helpers:
            budget.step(1 + sum(map(len, flags.values())))
            progress = frozenset((zid, f) for zid, fs in flags.items() for f in fs)
            battle = None
            if fight is not None:
                worlds[zone].fight = fight
                if worlds[zone].fighting() is not None:
                    battle = (zone, fight["foe"])
            if battle and (progress, battle) in histories:
                histories[progress, None] = flags, {}
            histories[progress, battle] = flags, {zone: fight} if battle else {}
        for flags, ongoing in histories.values():
            current = {**common, **{zid: common.get(zid, set()) | fs for zid, fs in flags.items()}}
            players.append((current, ongoing))
    players.append((held, fights))

    def reach(except_for=None):
        future = {zid: set() for zid in zones}
        exported = set()
        while True:
            changed = False
            for current, ongoing in players:
                if ongoing is not except_for:
                    changed |= explore(current, ongoing, future, exported)[0]
            if not multiplayer or not changed:
                return future

    # A shared fighter can wait for others, but not make personal progress elsewhere.
    def ready(zid, rule, current, others):
        def holds(ref):
            owner, flag = ref.split("/", 1) if "/" in ref else (zid, ref)
            if flag in current.get(owner, ()):
                return True
            if others is None:
                return owner in worlds and worlds[owner].rule_scope(flag) == "world"
            return flag in others.get(owner, ())
        return asked_holds(rule.get("requires_flags"), rule.get("requires_any_flags"), holds)

    solo = {}
    waiting = []
    for current, ongoing in players:
        for zid, fight in list(ongoing.items()):
            if fight is None:
                continue
            world = worlds[zid]
            world.fight = fight
            if (battle := world.fighting()) is not None:
                rule = world.rules.get(battle[1].wins, {})
                if not multiplayer:
                    solo[zid] = battle[1].wins
                elif not ready(zid, rule, current, {}):
                    del ongoing[zid]
                    if ready(zid, rule, current, None):
                        waiting.append((current, ongoing, zid, fight, rule))

    while waiting:
        pending = []
        for entry in waiting:
            current, ongoing, zid, fight, rule = entry
            if ready(zid, rule, current, reach(ongoing)):
                ongoing[zid] = fight
            else:
                pending.append(entry)
        if len(pending) == len(waiting):
            break
        waiting = pending

    def open_deliveries():
        for zid, world in worlds.items():
            budget.step(1 + len(world.rules) + len(world.trades))
            flags = world.settable_flags(later=True)
            for trade in world.trades.values():
                if not trade.gives or _already_dealt(world, trade, done):
                    continue
                if trade.flag is not None:
                    if trade.flag not in flags:
                        continue
                elif trade.npc is None or trade.gets or not is_open(world, trade, later=True):
                    continue
                yield (zid, trade.id), trade

    if multiplayer:
        reach()
        return [trade for _, trade in open_deliveries()]

    # The fixed point is only an upper bound: opening one gate can close another.
    _, upper = explore(held, fights, {z: set() for z in zones}, set())
    candidates = list(open_deliveries())
    if not candidates:
        return []
    for world in worlds.values():
        world.fight = None
        world.may_hold = lambda ref, w=world: w.ref_is_set(ref) or ref in unknown

    # Only an untriggered flag needs a visible declaration. A future event can
    # still start, but its quest must be readable at this step of the path.
    declarations = {}
    declared = {}
    for z, w in worlds.items():
        declared[z] = {f for q in w.zone.quests for f in q.flags} | set(w.shared_declared)
        for q in w.zone.quests:
            for f in q.flags:
                if not w.rules.get(f, {}).get("trigger") or w.rule_of[f].during:
                    declarations.setdefault((z, f), []).append(q)

    def scope(z):
        # A solo save joins the pack only when it declares shared flags.
        return zones if worlds[z].shared_declared else (z,)

    @cache
    def title_npcs(z, title):
        return [(owner, card) for owner in scope(z) for card in zones[owner].npcs if tells_of(names_of(card), title)]

    @cache
    def settled(z):
        from .living import settle

        # Settle the save, never the hypothetical flags of a search branch.
        preview = World(zones[z])
        preview.minute, living = events.get(z, (preview.minute, {}))
        preview.flags = set(held.get(z, ()))
        preview.shared_flags = {ref for ref, owner in preview.shared_declared.items()
                                if ref.partition("/")[2] in held.get(owner, ())}
        preview.hold_living({key: living[key] for key in ("event", "past", "counted") if key in living})
        settle([preview], preview.minute)
        return preview

    @cache
    def automatic(z, key):
        # No save clock can reach a later date. This only rules out the
        # automatic start; moves() still tries a manual start at this minute.
        event = worlds[z].events[key]
        return (not event.repeatable and event.starts is not None
                and event.starts.from_day <= 1 + MAX_NUMBER // worlds[z].cycle_minutes())

    @cache
    def contenders(z, key):
        # Only an automatic start still ahead can be delayed by occupying the
        # zone. Track competitors as runs so waits, stops and credit apply too.
        saved = settled(z)
        event = worlds[z].events[key]
        if (not automatic(z, key) or key in saved.past
                or saved.event and saved.event["id"] == key):
            return (event,)
        return tuple(e for e in saved.events.values() if e.repeatable or e.id not in saved.past)

    def initial(wanted):
        from .living import STOPPED

        for z, key in wanted:
            saved = settled(z)
            if (now := saved.event) and now["id"] == key:
                yield _EventRun(z, key, now["stage"], bool(now.get(STOPPED)), since=now["since"])
            elif key in saved.past and not saved.events[key].repeatable:
                yield _EventRun(z, key, None)

    def advance(run, minute):
        from .living import stage_done, stage_of

        if run.stage is None:
            return run
        w = worlds[run.zone]
        event = w.events[run.key]
        now = settled(run.zone).event
        counts = now["counts"] if now and now["id"] == run.key else {}
        totals = {c.id: counts.get(c.id, 0) + (c.id in run.contributed) for c in event.counts}
        # Settle forced steps before offering a turn, including on entry.
        while run.stage is not None:
            stage = stage_of(event, run.stage)
            if run.stopped and not stage.closing:
                break
            if not stage_done(w, event, stage, totals):
                return run
            run = run._replace(stage=stage.done_next, since=minute)
        return None if event.repeatable else _EventRun(run.zone, run.key, None, ended=minute)

    def last_end(z, runs):
        saved = settled(z)
        ends = [past["ended"] for past in saved.past.values()]
        ends.extend(r.ended for r in runs if r.zone == z and r.ended is not None)
        return max(ends, default=None)

    @cache
    def deadlines(z, key, current=None):
        from theseed.pack.events import _closing_after

        # Stages only lead forward. A timeout uses the whole stage;
        # completion or a host stop can lead straight into another one.
        stages = worlds[z].events[key].stages
        arrivals = {stage.id: set() for stage in stages}
        arrivals[current if current is not None else stages[0].id].add(0)
        ends, exits = set(), set()
        for i, stage in enumerate(stages):
            starts = arrivals[stage.id]
            budget.step(1 + len(starts))
            # An active stage has a fixed expiry. Only immediate transitions
            # can move its successors' deadlines with the chosen action time.
            times = set() if stage.id == current else {start + stage.minutes for start in starts}
            ends.update(times)
            if stage.next is not None:
                arrivals[stage.next].update(times)
            else:
                exits.update(times)
            targets = [_closing_after(stages, i)]
            if stage.done_flags or stage.done_counts:
                targets.append(stage.done_next)
            for to in targets:
                if to is None:
                    exits.update(starts)
                else:
                    arrivals[to].update(starts)
        return ends, exits

    @cache
    def linked_deadlines(z, keys, active, *, limit=None, period=None):
        # A chain shifts a deadline by the sum of exits and entry cooldowns.
        # Fold each possible intermediate once, merging equal minute offsets
        # instead of permuting events. Only moves/settle_runs authorize starts.
        def shifted(times, offsets):
            budget.step(1 + len(times) * len(offsets))
            if period:
                return {(t + d) % period for t in times for d in offsets}
            return {t + d for t in times for d in offsets if t + d <= limit}

        pending = {k: deadlines(z, k) for k in keys}
        budget.step(1 + sum(len(edges) for edges, _ in pending.values()))
        lengths = set().union(*(edges for edges, _ in pending.values()))
        if active:
            edges, exits = deadlines(z, *active)
            lengths.update(edges)
        auto = {k: worlds[z].events[k].rest_minutes for k in keys if automatic(z, k)}
        for key, rest in auto.items():
            # In an idle zone any first event can be started manually.
            # Track sums without that first event separately until it is chosen.
            budget.step(1 + (len(exits) if active else 0))
            before = set(exits) if active else set()
            tail = set() if active else {0}
            for other, (_, ends) in pending.items():
                if other == key:
                    continue
                first = shifted(tail, ends)
                if other in auto:
                    budget.step(len(ends))
                    offsets = {auto[other] + end for end in ends}
                    before |= shifted(before, offsets)
                    tail |= shifted(tail, offsets)
                before |= first
            starts = shifted(before, (rest,))
            lengths.update(starts)
            lengths.update(shifted(starts, pending[key][0]))
        return lengths

    @cache
    def moments(z, keys, rested, first, until, clocks, active):
        # Within a date/cooldown interval visit the cycles at its edges,
        # not every intervening day. A late start can outlast a phase.
        w = worlds[z]
        day = w.cycle_minutes()
        budget.step(1 + len(keys))
        cuts = {first}
        phased = None
        for key in keys:
            event = w.events[key]
            starts = event.starts
            if automatic(z, key):
                cooled = first if rested is None else max(first, rested + event.rest_minutes)
                ready = max(cooled, (starts.from_day - 1) * day)
                if until is None or ready < until:
                    cuts.add(ready)
                elif not starts.phases:
                    # A successor can carry the last action across the opening date.
                    cuts.add(until - 1)
                # A transition today may reach a phased start on a later day.
                if starts.phases and (until is None or cooled < until):
                    phased = cooled if phased is None else min(phased, cooled)
        # The last cycle may lead into a later opening day than the first.
        if phased is not None and until is not None and until - day > phased:
            cuts.add(until - day)
        edges = set(cuts)
        if phased is not None:
            budget.step(len(cuts) * len(w.phases))
            for cut in cuts:
                if cut < phased:
                    continue
                base = cut - cut % day
                for phase in w.phases:
                    edges.add(base if base > cut else base + day)
                    base += phase.minutes
        if until is not None:
            cuts.add(until)
        for clock in clocks:
            budget.step(len(clock) * len(cuts))
            period = sum(clock)
            for cut in cuts:
                base = cut - cut % period
                for length in clock:
                    after = base if base > cut else base + period
                    edges.update((after - period, after))
                    base += length
        # Absolute offsets beyond the last cut cannot move an action into
        # this window. For repeating edges only each clock's residue matters.
        lengths = linked_deadlines(z, keys, active, limit=max(edges) - first) if clocks else set()
        # Phased starts still need periodic offsets after the last timed flag.
        periods = {sum(c) for c in clocks} | ({day} if phased is not None else set())
        shifts = {period: linked_deadlines(z, keys, active, period=period) for period in periods}
        if lengths:
            # The event is no longer active on the minute of expiry.
            budget.step(len(edges) * (1 + len(lengths)))
            for t in tuple(edges):
                edges.add(t - 1)
                for length in lengths:
                    edges.update((t - length, t - length + 1))
        for cut in cuts:
            if cut == until:
                continue
            relevant = clocks
            if phased is not None and cut >= phased:
                relevant = clocks | {tuple(p.minutes for p in w.phases)}
            if any(shifts.values()) or len(relevant) > 1:
                edges.update(_intersections(relevant, shifts, cut, budget))
        return sorted(t for t in edges if first < t <= MAX_NUMBER and (until is None or t < until))

    def pending_events(wanted, runs):
        return wanted - {(r.zone, r.key) for r in runs
                         if r.ended is None or not worlds[r.zone].events[r.key].repeatable}

    def settle_runs(wanted, runs, minutes):
        from .living import _begins

        # Credit the old event before checking starts at this branch's clock.
        runs = frozenset(step for r in runs if (step := advance(r, minutes[r.zone])) is not None)
        busy = {r.zone for r in runs if r.stage is not None}
        for z, key in sorted(pending_events(wanted, runs)):
            if z in busy:
                continue
            w = worlds[z]
            event = w.events[key]
            # Repeating events have no counts or flag transitions and can reopen.
            if not automatic(z, key):
                continue
            at = minutes[z]
            if _begins(w, event, at, last_end(z, runs)) != at:
                continue
            step = advance(_EventRun(z, key, event.stages[0].id, since=at), at)
            runs |= {step}
            if step.stage is not None:
                busy.add(z)
        return runs

    def moves(pending, runs, minutes, cycles, origins):
        from theseed.pack.events import _closing_after

        from .living import stage_of

        busy = {r.zone: r for r in runs if r.stage is not None}
        waits = {}
        for z, minute in minutes.items():
            keys = frozenset(key for owner, key in pending if owner == z)
            if not keys and z not in cycles:
                continue
            end = last_end(z, runs)
            first, until = max(origins[z], end or 0), None
            if z in busy:
                run = busy[z]
                first = max(first, run.since)
                until = run.since + stage_of(worlds[z].events[run.key], run.stage).minutes
            active = (busy[z].key, busy[z].stage) if z in busy else None
            times = moments(z, keys, end, first, until, cycles.get(z, frozenset()), active)
            i = bisect_right(times, minute)
            if i < len(times):
                waits[z] = times[i]
        for z, key in pending:
            if z not in busy:
                rest = frozenset(r for r in runs if (r.zone, r.key) != (z, key))
                yield rest | {_EventRun(z, key, worlds[z].events[key].stages[0].id, since=minutes[z])}, minutes
        for run in runs:
            if run.stage is None:
                continue
            event = worlds[run.zone].events[run.key]
            stages = event.stages
            i = next(i for i, s in enumerate(stages) if s.id == run.stage)
            stage = stages[i]
            rest = runs - {run}
            at = run.since + stage.minutes
            later = minutes | {run.zone: at}
            if at <= MAX_NUMBER:
                if stage.next is None:
                    yield rest | {_EventRun(run.zone, run.key, None, ended=at)}, later
                else:
                    yield rest | {run._replace(stage=stage.next, since=at)}, later
            if closing := _closing_after(stages, i):
                yield rest | {run._replace(stage=closing, stopped=True, since=minutes[run.zone])}, minutes
            else:
                yield rest | {_EventRun(run.zone, run.key, None, ended=minutes[run.zone])}, minutes

        for z, at in waits.items():
            yield runs, minutes | {z: at}

    @cache
    def contributions(z, key):
        # A solo player can add one per count. Only reaching its goal affects a stage.
        saved = settled(z)
        now, mine = saved.event, saved.counted
        totals, already = {}, ()
        if now and now["id"] == key:
            totals = now["counts"]
            if mine and (mine["zone"], mine["event"], mine["started"]) == (saved.zone_id or "", key, now["started"]):
                already = mine["counts"]
        return tuple(c for c in saved.events[key].counts if c.id not in already and totals.get(c.id, 0) + 1 == c.goal)

    def credit(runs, z, flag):
        # Credit the event on before setting the flag, then settle both together.
        for run in runs:
            if run.zone == z and run.stage is not None:
                new = {c.id for c in contributions(z, run.key) if flag in c.flags}
                if new:
                    return (runs - {run}) | {run._replace(contributed=run.contributed | new)}
        return runs

    def visible(z, flag, current, runs):
        w = worlds[z]

        def during(refs):
            return any(r.zone == z and r.stage is not None and
                       (r.key in refs or f"{r.key}/{r.stage}" in refs) for r in runs)

        # A trigger can replace being told of a quest, not extend its lifetime.
        if flag in w.ending and not any(not w.quest_ended(q) and (not q.during or during(q.during)) for q in w.ending[flag]):
            return False
        quests = declarations.get((z, flag))
        if not quests:
            return True

        def holds(owner):
            return lambda ref: ref in unknown or w.ref_is_set(ref, current.get(owner, ()))

        absent = names_absent((zones[owner].npcs, holds(owner), owner == z) for owner in scope(z))
        reader = Reader(absent, set(), w.may_hold, declared[z], during)
        return any(not w.quest_ended(q) and reader.quest(q, ended=True) for q in quests)

    def dependencies(zid, trade, current):
        wanted = set()
        # A stage may only open by completing an earlier one.
        pending = []
        needed = set()

        def ask(z, every, any_of=()):
            def key(ref):
                return tuple(ref.split("/", 1)) if "/" in ref else (z, ref)

            def have(ref):
                owner, flag = key(ref)
                return flag in current.get(owner, ()) or ref in unknown

            pending.extend(key(ref) for ref in every or () if not have(ref))
            if any_of and not any(map(have, any_of)):
                pending.extend(map(key, any_of))

        def npc(z, name):
            if (card := worlds[z].identity.get(name)) is not None:
                ask(z, card.requires_flags, card.requires_any_flags)

        if trade.flag is None:
            ask(zid, trade.requires_flags)
            npc(zid, trade.npc)
        else:
            pending.append((zid, trade.flag))
        while pending:
            budget.step()
            z, flag = pending.pop()
            if (z, flag) in needed or flag not in upper.get(z, ()):
                continue
            needed.add((z, flag))
            w = worlds[z]
            rule = w.rules.get(flag, {})
            ask(z, rule.get("requires_flags"), rule.get("requires_any_flags"))
            for q in w.ending.get(flag, ()):
                for ref in q.during:
                    key = ref.partition("/")[0]
                    for event in contenders(z, key):
                        if (z, event.id) in wanted:
                            continue
                        wanted.add((z, event.id))
                        if event.starts:
                            ask(z, event.starts.requires_flags)
                        for stage in event.stages:
                            if stage.done_next is not None:
                                ask(z, stage.done_flags)
                                for count in contributions(z, event.id):
                                    if count.id in stage.done_counts:
                                        ask(z, count.flags)
            for quest in declarations.get((z, flag), ()):
                written = quest.meta.get("prerequisites")
                if isinstance(written, list):
                    ask(z, [ref for ref in written if isinstance(ref, str) and ref in declared[z]])
                if flag not in quest.rules:
                    for other in quest.rules.values():
                        ask(z, other.get("requires_flags"), other.get("requires_any_flags"))
                for owner, card in title_npcs(z, quest.title):
                    ask(owner, card.requires_flags, card.requires_any_flags)
            for name in rule.get("npc_present", ()):
                npc(z, name)
            for foe in w.foes.values():
                if foe.wins == flag:
                    ask(z, foe.requires_flags)
        return needed, wanted

    def reachable(zid, trade):
        needed, wanted = dependencies(zid, trade, held)
        remaining = {frozenset(): needed}
        active = {zid} | {z for z, _ in needed}
        limited = {(z, flag): worlds[z].rules.get(flag, {}).get("phases") for z, flag in needed}
        cycles = {}
        for z in active:
            phases = {name for (owner, _), names in limited.items() if owner == z for name in names or ()}
            if phases:
                w = worlds[z]
                cycles[z] = frozenset(tuple(p.minutes for p in ph) for ph in (w.phases, *(ph for _, ph in w.extra_cycles))
                                      if any(p.id in phases for p in ph))
        clocks = {z: events.get(z, (0,))[0] for z in cycles.keys() | {z for z, _ in wanted}}

        # Beyond the last date only cycle positions and unexpired cooldowns
        # matter. A repeatable stage must not make time grow without bound.
        @cache
        def limits(z, keys):
            w = worlds[z]
            auto = [w.events[k] for k in keys if automatic(z, k)]
            day = w.cycle_minutes()
            periods = {sum(clock) for clock in cycles.get(z, ())}
            if any(e.starts.phases for e in auto):
                periods.add(day)
            return (max(((e.starts.from_day - 1) * day for e in auto), default=0),
                    max((e.rest_minutes for e in auto), default=0), sorted(periods))

        def timing(z, at, pending, runs):
            date, cooldown, periods = limits(z, frozenset(k for owner, k in pending if owner == z))
            end = last_end(z, runs) if cooldown else None
            return (max(0, date - at), tuple(at % n for n in periods),
                    0 if end is None else max(0, end + cooldown - at))

        # A spent one-shot event cannot satisfy any later declaration.
        gates = worlds[zid].ending.get(trade.flag, ())
        windows = {ref.partition("/")[0] for q in gates for ref in q.during} if all(q.during for q in gates) else set()

        required = next(iter(windows)) if len(windows) == 1 else None
        if required and worlds[zid].events[required].repeatable:
            required = None

        @cache
        def waiting_clocks(gained):
            return {z: clock for z, clock in cycles.items()
                    if any(key[0] == z and names and key not in gained for key, names in limited.items())}

        budget.queue()
        paths = [(frozenset(), frozenset(solo.items()) & needed, frozenset(initial(wanted)), clocks, clocks)]
        seen = set()
        while paths:
            # A new flag may require another cycle. Waiting alone must not
            # restart the window and enumerate every day up to a distant date.
            gained, started, runs, minutes, origins = paths.pop()
            budget.step(1 + len(gained) + len(runs) + len(wanted) + len(needed))
            current = {z: set(held.get(z, ())) for z in active}
            for z, flag in gained:
                current[z].add(flag)
            current = held | current
            shared = {f"{z}/{f}" for z, fs in current.items() for f in fs if worlds[z]._owns(f)}
            for z in active:
                w = worlds[z]
                w.flags, w.shared_flags, w.zone_flags = current[z], shared, current
            if wanted:
                runs = settle_runs(wanted, runs, minutes)
                if windows and windows.issubset(r.key for r in runs if r.zone == zid and r.stage is None
                                                and not worlds[zid].events[r.key].repeatable):
                    continue
            # A spent event cannot start again. Only the latest end in each
            # zone affects cooldowns, not the order of all earlier endings.
            progress = frozenset((r.zone, r.key) if r.stage is None else
                                 r._replace(since=r.since - minutes[r.zone]) for r in runs)
            pending = pending_events(wanted, runs)
            # Once the only delivery window is running, no later event
            # in that zone can change the outcome before the window closes.
            if required and any(r.zone == zid and r.key == required for r in runs):
                pending = {pair for pair in pending if pair[0] != zid}
            state = gained, started, progress, tuple(timing(z, at, pending, runs) for z, at in minutes.items())
            if state in seen:
                continue
            seen.add(state)
            if trade.flag is None and is_open(worlds[zid], trade, later=True):
                return True
            # A fight can start before progress elsewhere hides the foe. Any local
            # action consumes that opportunity; a fresh encounter must qualify again.
            battles = started | {(z, foe.wins) for z in active for foe in worlds[z].foes.values()
                                 if (z, foe.wins) in needed and worlds[z]._foe_flags(foe, later=True)}
            for step, times in moves(pending, runs, minutes, waiting_clocks(gained), origins):
                budget.queue()
                paths.append((gained, started, step, times, origins))
            if gained not in remaining:
                remaining[gained] = dependencies(zid, trade, current)[0]
            for z, flag in remaining[gained]:
                w = worlds[z]
                if phases := limited.get((z, flag)):
                    w.minute = minutes[z]
                    if not any(p.id in phases for p in w.active_phases()):
                        continue
                if not w.can_set_later(flag, started=(z, flag) in battles) or not visible(z, flag, current, runs):
                    continue
                if (z, flag) == (zid, trade.flag):
                    return True
                budget.queue()
                paths.append((gained | {(z, flag)}, frozenset(pair for pair in battles if pair[0] != z),
                              credit(runs, z, flag), minutes, minutes))
        return False

    return [trade for (z, _), trade in candidates if reachable(z, trade)]


def told_of(bag: dict) -> dict:
    """A bag once its player was told what was made up for them."""
    return {key: value for key, value in bag.items() if key != MADE_UP}


def check_bag(bag) -> None:
    """ValueError, naming the rule, unless `bag` may be one. An item the pack has no more stays (it is told to nobody): it is the player's
    again when the pack has it again."""
    if not isinstance(bag, dict) or set(bag) - {DAILY, MADE_UP} != {"money", "items", "once"} or not _count(bag["money"]) or not _things(bag["items"]):
        raise ValueError(f"bag holds money (a whole number that is not negative), items (an id, and not {MONEY}: how many, one or more) and once")
    once = bag["once"]
    if not isinstance(once, list) or not all(isinstance(ref, str) and "/" in ref for ref in once) or len(set(once)) != len(once):
        raise ValueError("bag: once must be a list of distinct <zone_id>/<trade id>")
    if any(not re.fullmatch(r"[0-9]{1,16}:.+", ref[len(DRUNK):]) for ref in once if ref.startswith(DRUNK)):
        raise ValueError("bag: a drink receipt needs a timestamp and an id")
    if MADE_UP in bag and not (bag[MADE_UP] and _things(bag[MADE_UP])):
        raise ValueError("bag: made_up must map the id of an item to how many (one or more)")
    if DAILY in bag and not (isinstance(bag[DAILY], dict) and bag[DAILY] and all(
            isinstance(ref, str) and "/" in ref and isinstance(some, dict) and set(some) == {"made", "since"} and _count(some["made"]) and some["made"]
            and _count(some["since"]) for ref, some in bag[DAILY].items())):
        raise ValueError("bag: daily must map a <zone_id>/<trade id> to how often it was made (one or more) and the minute of the last")


def _things(value) -> bool:
    return isinstance(value, dict) and all(isinstance(key, str) and NAME_RE.fullmatch(key) and key != MONEY and _count(n) and n for key, n in value.items())


def check_stock(stock) -> None:
    if not isinstance(stock, dict) or not stock or not all(
            isinstance(key, str) and NAME_RE.fullmatch(key) and isinstance(some, dict) and set(some) == {"sold", "since"}
            and _count(some["sold"]) and some["sold"] and _count(some["since"]) for key, some in stock.items()):
        raise ValueError("stock must map a trade to how many were sold (one or more) and the minute of the last")


def _count(n) -> bool:
    return isinstance(n, int) and not isinstance(n, bool) and 0 <= n <= _MOST


def stock_taken_over(world, minute: int) -> dict:
    """What was sold in the zone of `world`, by its own clock, as it is told where the clock says `minute`: what is there again since is left
    out, and of the rest there is more when that clock says so. (What the pack sells no more is kept as it is.)"""
    out = {}
    for key, some in world.stock.items():
        trade = world.trades.get(key)
        if trade is None or trade.stock is None:
            out[key] = dict(some)
        elif _counts(some, trade, world.minute):
            out[key] = {**some, "since": minute}
    return out


def daily_taken_over(bag: dict, minute: int, worlds: dict | None = None) -> dict:
    """Count only trades still current on their own clocks. A night's duration need not end at a day boundary."""
    if DAILY not in bag:
        return bag
    if not worlds:               # Older callers have no clocks to compare.
        return {**bag, DAILY: {ref: {**some, "since": minute} for ref, some in bag[DAILY].items()}}
    # A pack trade has one count but no recorded origin. Keep it if any provider still counts it.
    providers = {}
    for world in worlds.values():
        for trade in world.trades.values():
            if trade.everywhere:
                providers.setdefault(reference(world, trade), []).append(world)
    daily = {}
    for ref, some in bag[DAILY].items():
        zid = ref.rpartition("/")[0]
        clocks = providers.get(ref) if zid == "*" else [worlds[zid]] if zid in worlds else []
        if not clocks or any(_current(world, some) for world in clocks):
            daily[ref] = {**some, "since": minute}
    out = {key: value for key, value in bag.items() if key != DAILY}
    if daily:
        out[DAILY] = daily
    clocks = {zid: world.minute for zid, world in worlds.items()}
    last = _last_night(inns({zid: world.zone for zid, world in worlds.items()}), bag, clocks)
    if last is not None and not last.shifted and last.zone in clocks:
        since = minute - max(0, clocks[last.zone] - last.since)
        return last._replace(since=since, shifted=True).save(out)
    return out


def has(bag: dict, key: str) -> int:
    return bag["money"] if key == MONEY else bag["items"].get(key, 0)


def without(bag: dict, key: str) -> dict:
    """The bag with one less of a thing (with none of it, as it is)."""
    left = has(bag, key) - 1
    return {**bag, "items": {**{item: n for item, n in bag["items"].items() if item != key or left > 0}, **({key: left} if left > 0 else {})}}


def most(zone, key: str) -> int:
    return MAX_MONEY if key == MONEY else zone.items[key].most


def reference(world, trade) -> str:
    """How a bag names a trade: with its zone, for two zones may have one of the same id. One of the pack is one in every zone."""
    return f"{'*' if trade.everywhere else world.zone_id or ''}/{trade.id}"


def _current(world, some: dict) -> bool:
    day = max(1, world.cycle_minutes())
    return world.minute // day * day <= some["since"]


def _today(world, trade, bag: dict) -> dict | None:
    """What the player made of a trade since the day of the world began, or None. (A day is a loop of the main cycle; by the minute of the last,
    as the pack counts days now.)"""
    some = bag.get(DAILY, {}).get(reference(world, trade))
    return some if some is not None and _current(world, some) else None


def _done_today(world, trade, bag: dict) -> bool:
    return trade.daily is not None and (today := _today(world, trade, bag)) is not None and today["made"] >= trade.daily


def left_today(world, trade) -> int:
    """How often the player may still make a trade with a `daily` today."""
    return max(0, trade.daily - (_today(world, trade, world.bag) or {"made": 0})["made"])


def inns(zones: dict) -> dict[str, tuple[str, str | None, int]]:
    """Every night at an inn there is (a trade that `rests`), by its reference: the zone, the NPC it is with (or None), and how many minutes a day of that zone has."""
    return {f"{zid}/{trade.id}": (zid, trade.npc, max(1, sum(phase.minutes for phase in zone._primary))) for zid, zone in zones.items()
            for trade in zone.trades if trade.rests}


class _Night(NamedTuple):
    ref: str
    since: int
    made: int
    shifted: bool = False  # Shared clock after import; otherwise the inn's own zone.
    worn: bool = False

    @property
    def zone(self):
        return self.ref.rpartition("/")[0]

    @property
    def mark(self):
        return hashlib.sha256(f"night:{self.ref}:{self.since}:{self.made}".encode()).hexdigest()[:12]

    def left(self, places, now):
        return 0 if self.worn else max(0, self.since + places[self.ref][2] - now)

    def save(self, bag):
        once = [ref for ref in bag["once"] if not ref.startswith((SLEPT, STAY, SHIFTED, WORN))]
        once.extend((SLEPT + self.ref, f"{SHIFTED if self.shifted else STAY}{self.since}:{self.made}:{self.ref}"))
        if self.worn:
            once.append(WORN + self.mark)
        return {**bag, "once": once}


def _last_night(places, bag, clocks=None) -> _Night | None:
    for mark in bag["once"]:
        if mark.startswith((STAY, SHIFTED)) and (parts := re.fullmatch(r"(-?[0-9]{1,16}):([0-9]{1,16}):(.+)", mark.partition(":")[2])):
            last = _Night(parts[3], int(parts[1]), int(parts[2]), mark.startswith(SHIFTED))
            break
    else:
        daily = bag.get(DAILY, {})
        ref = next((mark[len(SLEPT):] for mark in bag["once"] if mark.startswith(SLEPT)), None)
        if ref is None:  # Before the last inn was recorded, compare ages, not timestamps.
            ref = max(daily.keys() & places.keys(), default=None,
                      key=lambda key: (daily[key]["since"] - (clocks[places[key][0]] if clocks else 0), key))
        if ref not in daily:
            return None
        last = _Night(ref, daily[ref]["since"], daily[ref]["made"])
    return last._replace(worn=WORN + last.mark in bag["once"])


def remember_night(bag, zones, clocks):
    """Recover a legacy night before a solo turn sees only one zone."""
    if any(mark.startswith((STAY, SHIFTED, SLEPT)) for mark in bag["once"]):
        return bag
    if any(ref.rpartition("/")[0] not in zones for ref in bag[DAILY] if not ref.startswith("*/")):
        try:
            zones = zones_of_pack(next(iter(zones.values())).root, [])[0]
        except (PackZonesError, SystemExit, OSError):
            return bag
    last = _last_night(inns({key: zone for key, zone in zones.items() if key in clocks}), bag, clocks)
    return last.save(bag) if last else bag


def night(world_inns: dict, bag: dict, minute: int, *, worlds: dict | None = None) -> tuple[str, int, str] | None:
    """The last inn, the time left on its clock and the mark of that night."""
    clocks = {key: world.minute for key, world in worlds.items()} if worlds else None
    last = _last_night(world_inns, bag, clocks)
    if last is None or last.ref not in world_inns:
        return None
    now = clocks[last.zone] if clocks and not last.shifted else minute
    return last.ref, last.left(world_inns, now), last.mark


def worn_off(world_inns: dict, bag: dict, minute: int) -> dict:
    """Defeat ends the last night even away from its clock; the daily count is untouched."""
    last = _last_night(world_inns, bag)
    if last is None or last.worn or last.ref in world_inns and not last.left(world_inns, minute):
        return bag
    return last._replace(worn=True).save(bag)


def drunk(bag: dict, key: str, drink: str, at: int, kept: int, *, heals: int | None = None) -> dict:
    """The bag with one less of a thing, and with the mark of this drink, by which whoever asks again is known (`has_drunk`); marks older than `kept` seconds go."""
    once = [ref for ref in bag["once"] if not ref.startswith(DRUNK) or int(ref[len(DRUNK):].partition(":")[0]) > at - kept]
    amount = "" if heals is None else f"{heals}:"
    return {**without(bag, key), "once": [*once, f"{DRUNK}{at}:{amount}{drink}"]}


def drink_healing(bag: dict, drink: str) -> int | None:
    """Old receipts only have the time and id. Keep the id last for older readers."""
    for ref in bag["once"]:
        if ref.startswith(DRUNK) and ref.endswith(f":{drink}"):
            _, _, detail = ref[len(DRUNK):].partition(":")
            amount, sep, _ = detail.partition(":")
            if sep and re.fullmatch(r"[0-9]{1,16}", amount):
                return int(amount)
    return None


def has_drunk(bag: dict, drink: str) -> bool:
    return any(ref.startswith(DRUNK) and ref.endswith(f":{drink}") for ref in bag["once"])


def _since(minute: int, trade) -> int:
    """The minute the shelf of a trade was filled last, at `minute`."""
    return minute // trade.every_min * trade.every_min if trade.every_min else 0


def _sold(world, trade) -> int:
    some = world.stock.get(trade.id)
    return some["sold"] if some is not None and _counts(some, trade, world.minute) else 0


def _counts(some: dict, trade, minute: int) -> bool:
    """Whether what was sold counts still at `minute`: until the shelf was filled again since the last of it was sold (`since`), and for good
    of what never comes again; by the pack as it is now, whatever it said when that was sold."""
    return _since(minute, trade) <= some["since"]


def is_open(world, trade, reader=None, *, later=False) -> bool:
    """Whether anybody is to be told of a trade now: its flags and phases hold, the NPC it is with may appear, and nothing it says speaks
    of somebody who is not there. (One that comes with a flag is told of with the flag, and what a foe leaves by nobody.)"""
    if trade.brought or any(map(world.ref_is_set, trade.until_flags)):
        return False
    if trade.npc is not None and not world.may_appear(trade.npc, later=later):
        return False
    if not all(map(world.may_hold if later else world.ref_is_set, trade.requires_flags)):
        return False
    if later:
        return True
    if trade.phases and not {phase.id for phase in world.active_phases()} & set(trade.phases):
        return False
    items = world.zone.items
    return (reader or world.reader()).line(" ".join((trade.name, trade.trigger, *(items[key].name for key in (*trade.gives, *trade.gets)
                                                                                  if key != MONEY))), about=world.called(trade.npc))


def open_trades(world) -> list:
    """The trades of the zone anybody may be told of now, in their author's order; none in a turn that only looks."""
    reader = world.reader() if world.trades and not world.only_looked else None
    return [trade for trade in world.trades.values() if is_open(world, trade, reader)] if reader is not None else []


def _after(zone, trade, bag: dict) -> tuple[dict[str, int], dict, dict[str, int]]:
    """(what the player gets, the bag after it, how much too much there would be of what), of a trade they have enough for: the one place that says
    what a trade makes of a bag. The count at the end is what is judged. Nobody comes to have more than the most of a thing, or, where they
    have more already (the pack lowered it since), more than they had; what is over is not taken. Of what there would be too much, as much
    is given as there is room for."""
    ends, got, full = {}, {}, {}
    for key in dict.fromkeys((*trade.gives, *trade.gets)):
        had, wanted = has(bag, key), trade.gets.get(key, 0)
        end = had - trade.gives.get(key, 0) + wanted
        over = max(0, end - max(had, most(zone, key)))
        ends[key] = end - over
        if wanted > over:
            got[key] = wanted - over
        if over:
            full[key] = over
    items = {**bag["items"], **{key: n for key, n in ends.items() if key != MONEY}}
    return got, {**bag, "money": ends.get(MONEY, bag["money"]), "items": {key: n for key, n in items.items() if n}, "once": list(bag["once"])}, full


def _already_dealt(world, trade, done) -> bool:
    return (trade.once or trade.flag is not None) and reference(world, trade) in done


def is_done(world, trade, bag: dict) -> bool:
    """Whether a player has had what comes with a flag. It is given once: when a pack lost the flag for a while, and the save with it, it may
    be set again, and brings nothing more."""
    return trade.flag is not None and _already_dealt(world, trade, bag["once"])


def why_not(world, trade, bag: dict) -> str | None:
    """Why a player with this bag cannot make a trade now, in words for a request (and what is missing, by the engine's count); None when
    they can. What a flag or a won fight brings is not refused for want of room: a quest is done though the bag is full."""
    zone = world.zone
    if trade.once and _already_dealt(world, trade, bag["once"]):
        return "不行：玩家已經做過，不能再一次"
    if _done_today(world, trade, bag):
        return "不行：玩家今天已經做滿了，要等明天"
    if trade.stock is not None and _sold(world, trade) >= trade.stock:
        return "不行：已經沒有貨了"
    short = {key: n - has(bag, key) for key, n in trade.gives.items() if has(bag, key) < n}
    if short:
        return f"不行：玩家還差 {worded(zone, short)}"
    full = _after(zone, trade, bag)[2] if not trade.brought else []
    return f"不行：玩家帶不下更多 {worded(zone, dict.fromkeys(full))}" if full else None


def _only(world, trade, key: str) -> str:
    """How a bag names a thing that a foe leaves a player once (`single`), among the trades made once."""
    return f"{reference(world, trade)}:{key}"


def _fallen(world, trade, bag: dict):
    """What a foe leaves this time, as a trade of so many: each number from the fewest to the most as likely as any other, and what is there one time in
    so many, or once, when it is (and one at least of what is `first`, until they had it), by the die of the fight (`combat.roll`, of no round: 0). The same seed says the same, however often it is asked."""
    seed = world.beaten_by
    gets = {key: low + roll(seed, 0, f"left {key}", most - low + 1) for key, most in trade.gets.items() for low in [1 if key in trade.first and FIRST + key not in bag["once"] else trade.least.get(key, most)]
            if not (key in trade.odds and roll(seed, 0, f"odds {key}", trade.odds[key]) or key in trade.single and _only(world, trade, key) in bag["once"])}
    return replace(trade, gets=gets, least={}, odds={})


def settle(world, trade_id: str | None, flags, cast) -> tuple[Dealt | None, str | None]:
    """(what changes hands in a turn, None for nothing; why the turn cannot be, None when it can). `trade_id` is the one a model says
    the turn made, `flags` those the turn sets: one of them may bring a trade of its own, and so may the foe that is beaten in it
    (`World.beaten`), each time but for `daily`, how many by the seed of that fight (`World.beaten_by`); the two are one deal. A turn of a fight makes no other, but that what is drunk in it is gone
    (`World.drunk`: a deal without a trade, of which nobody is told but by the round). `cast` is who is on stage. Asked of the
    world as it is now, and it changes nothing: what is offered, what is written of and what is committed are all judged here. (Who goes down in it,
    `World.fell`, has slept for nothing: `worn_off`.)"""
    had = world.bag
    bag = worn_off(world.inns, had, world.minute) if world.fell else had
    if world.drunk is not None:
        return Dealt(None, {}, {}, without(bag, world.drunk), world.stock), None
    brought = [trade for flag in flags if (trade := world.flag_trades.get(flag)) is not None and not is_done(world, trade, bag)]
    if (left := world.foe_trades.get(world.beaten)) is not None and not _done_today(world, left, bag):
        brought.append(_fallen(world, left, bag) if left.least or left.odds or left.single else left)
    if trade_id is None and not brought:
        return (None if bag is had else Dealt(None, {}, {}, bag, world.stock)), None
    trade = world.trades.get(trade_id) if trade_id is not None else brought[0]
    if trade is None or trade_id is not None and (trade.brought or world.only_looked or not is_open(world, trade)):
        return None, "沒有這筆交易"
    if trade_id is not None and brought:
        return None, "一回合只有一筆交易"
    if trade_id is not None and trade.npc is not None and trade.npc not in cast:
        return None, "交易的對象不在場"
    gave, got, left, after = Counter(), Counter(), Counter(), bag
    for one in [trade] if trade_id is not None else brought:
        if (why := why_not(world, one, after)) is not None:
            return None, why
        more, after, over = _after(world.zone, one, after)
        gave.update(one.gives)
        got.update(more)
        left.update(over)
        if one.once or one.flag is not None:
            after["once"].append(reference(world, one))
        after["once"] += [_only(world, one, key) for key in one.single if key in more]
        after["once"] += [FIRST + key for key in one.first if key in more and FIRST + key not in after["once"]]
        if one.daily is not None:
            # (in a game of one each zone has its own clock, and one of the pack is counted by them all: by the latest, so going back and forth
            # brings no day sooner)
            today = _today(world, one, after) or {"made": 0, "since": 0}
            after[DAILY] = {**after.get(DAILY, {}), reference(world, one): {"made": today["made"] + 1, "since": max(today["since"], world.minute)}}
            if one.rests:
                after = _Night(reference(world, one), world.minute, today["made"] + 1).save(after)
    stock = world.stock if trade.stock is None else {**world.stock, trade.id: {"sold": _sold(world, trade) + 1, "since": world.minute}}
    return Dealt(trade, dict(gave), dict(got), after, stock, dict(left)), None


class Held(NamedTuple):
    """What a player holds in a fight: how a text calls it ("" for empty hands), what it adds to a blow, and whether it takes both hands."""

    name: str
    adds: int
    both: bool = False


def in_hand(world, line: str = "", *, exclude=()) -> Held | None:
    """The weapon the player has in their hand on a turn of this line: of those in their bag the one the line names, else the one that adds
    the most (of two alike the first of the pack). Held("", 0) when they have none, whatever they say; None in a world that keeps no
    count, or has no weapon among its things, where whoever tells of a fight says it. Nothing is written of it: what is in the bag is all there is to know."""
    zone = world.zone
    if zone.items is None or all(item.weapon is None for item in zone.items.values()):
        return None
    held = wielded(world, line, exclude=exclude)
    return Held("", 0) if held is None else Held(f"一{held.unit}{held.name}", held.weapon, held.hands == 2)


def wielded(world, line: str = "", *, exclude=()):
    """The thing itself (`in_hand`), or None."""
    mine = [item for key, item in (world.zone.items or {}).items()
            if key not in exclude and item.weapon is not None and world.bag["items"].get(key)]
    if not mine:
        return None
    said = name_words(line)
    named = [(len(name), item) for item in mine for name in map(as_read, (item.name, *item.aliases)) if mentions(name, *said)]
    return max(named, key=lambda some: some[0])[1] if named else max(mine, key=lambda item: item.weapon)


def carried(world) -> list:
    """The things the player has, of those the pack has, in its order."""
    return [item for key, item in (world.zone.items or {}).items() if world.bag["items"].get(key)]


def worn(items) -> list:
    """What somebody with these things has on: of the armour among them the best for each `part`, and of two alike the first. Like a weapon it is
    worn for being there, and nothing is written of it."""
    best = {}
    for item in items:
        if item.armor and (item.part not in best or item.armor > best[item.part].armor):
            best[item.part] = item
    return list(best.values())


# --------------------------------------------------------------------------- in words


def worded(zone, amounts: dict) -> str:
    """`300 枚、短劍 1 把`: amounts as an author would say them. A count of None is left out."""
    def one(key: str, n: int | None) -> str:
        name, unit = ("", zone.currency) if key == MONEY else (zone.items[key].name, zone.items[key].unit)
        return name or unit if n is None else f"{name} {n} {unit}".strip()
    return "、".join(one(key, n) for key, n in amounts.items() if key == MONEY or key in zone.items)


def made_up(zone, bag: dict) -> str:
    """What was made up for a player and they were not told of yet, in the engine's words; "" for nothing."""
    return worded(zone, bag.get(MADE_UP, {}))


def told(dealt: Dealt | None, zone) -> dict | None:
    """What a turn's result, and the player, are told of a trade: what they gave and what they got, in the engine's words; and what there was no
    room for (`left`), where there is any."""
    if dealt is None or dealt.trade is None:
        return None
    return {"gave": worded(zone, dealt.gave), "got": worded(zone, dealt.got), **({"left": worded(zone, dealt.left)} if dealt.left else {})}


def listed(zone, bag: dict) -> dict:
    """A bag as its player is shown it: the money and what it is called, and each item in the order of the pack. No id: one may say what the
    name does not. What the pack does not have (any more) is not there."""
    return {"money": bag["money"], "currency": zone.currency,
            "items": [{"name": item.name, "count": bag["items"][key], "unit": item.unit, "about": item.about}
                      for key, item in zone.items.items() if bag["items"].get(key)]}
