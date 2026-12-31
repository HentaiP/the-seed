"""The present moment of what a zone does by itself (`theseed.pack.living`), worked out from the clock and the weather.

Everything here is a function of a minute and of what the author wrote: nothing is simulated between two questions, so a world
nobody was in is, when it is looked at, where it would be had it been watched all the time.
"""

from __future__ import annotations

import contextlib
import re
from typing import NamedTuple

from theseed.core.ids import NAME_RE
from theseed.core.types import Chimes, Phase, RoutineGroup, RoutineLine, Stage, WorldEvent

from .bag import check_bag, check_stock
from .combat import FIGHT_KEYS, check_fight, fits

DAY_RE = re.compile(r"[1-9][0-9]{0,15}")
#: how many minutes after a bell rang a turn may still be the first to hear it, where a turn is shorter than that: a player
#: of a shared world takes their time over a turn, and its clock goes on
HEARD_WITHIN = 30
#: the most days a host may have given a weather at a time
MAX_SET_DAYS = 64
#: the keys of what a world keeps of all this (`World.living_state`): each is there only when there is something in it. Those of the
#: zone, which a shared world has once for everybody, and those of the player. (What was sold here, and what the player has, are kept with
#: them: `bag`.)
ZONE_KEYS, PLAYER_KEYS = ("weather_days", "event", "past", "hushed", "stock"), ("heard", "finished", "counted", "fight", "bag")
#: what is kept of the event that is on: which and at which stage, the minutes the stage and the event began, how many each count
#: has, the stages it came to so far, which time it is that it is here (`run`, from 1: no two of one event have the same); and, where it is so, that a host stopped it (STOPPED), and that it came to the stage in the course of the minute (LATE)
EVENT_KEYS = {"id", "stage", "since", "started", "counts", "through", "run"}
#: how an event ended: by itself, whatever its stages came to, or because a host stopped it
OVER, STOPPED, LATE = "over", "stopped", "late"
#: the most minutes the clock moves by at once where an event may come again and again: ten years of 1,440 minutes a day
MAX_LEAP = 10 * 365 * 24 * 60
#: how long it is remembered which bells a stage that is over kept silent (`World.hushed`)
HUSHED_FOR = 24 * 60


def line_at(plan: tuple[RoutineLine, ...], into_day: int) -> RoutineLine | None:
    """The line of a plan that holds `into_day` minutes into the day: the last that has begun, and before the first of the day the
    last of the day before."""
    if not plan:
        return None
    return next((line for line in reversed(plan) if line.start <= into_day), plan[-1])


def routine_line(group: RoutineGroup, into_day: int, weather: str | None) -> RoutineLine | None:
    """The one line of a group that holds now: of the plan for this weather where it has one, else of its plan."""
    plan = next((plan for ids, plan in group.by_weather if weather in ids), group.plan)
    return line_at(plan, into_day)


def _due(chimes: Chimes, phases: list[Phase], minute: int) -> tuple[int, bool]:
    """The minute of the last time the bells were due at or before `minute`: every `every_min` minutes from the beginning of
    each day; and whether they ring then: not in a phase in which they are silent."""
    day = sum(phase.minutes for phase in phases)
    into = minute % day // chimes.every_min * chimes.every_min
    if chimes.phases is not None:
        at, left = phases[0], into
        for at in phases:
            if left < at.minutes:
                break
            left -= at.minutes
        if at.id not in chimes.phases:
            return minute - minute % day + into, False
    return minute - minute % day + into, True


def last_ring(chimes: Chimes, phases: list[Phase], minute: int) -> int | None:
    """The minute at which the bells were last due (`_due`), None when they did not ring then."""
    due, rings = _due(chimes, phases, minute)
    return due if rings else None


def ring_heard(chimes: Chimes | None, phases: list[Phase], minute: int, heard: int | None, turn_minutes: int) -> int | None:
    """The minute of the ring that a turn at `minute` is the first to hear, or None: the last one, when the player's turns before heard
    none as late (`heard`) and it is no longer ago than a turn takes, or HEARD_WITHIN."""
    ring = last_ring(chimes, phases, minute) if chimes is not None else None
    if ring is None or heard is not None and ring <= heard or minute - ring >= max(HEARD_WITHIN, turn_minutes):
        return None
    return ring


def check_living(world, living, of=("zone", "player"), minute: int | None = None) -> None:
    """ValueError, naming the rule, unless `living` may be what `world` keeps (`World.living_state`): of its zone, of its player, with
    its clock at `minute`."""
    known = {key for whose, keys in (("zone", ZONE_KEYS), ("player", PLAYER_KEYS)) if whose in of for key in keys}
    if not isinstance(living, dict) or not living or set(living) - known:
        raise ValueError(f"living holds one or more of {', '.join(sorted(known))}")
    days = living.get("weather_days", {"1": None})
    if not isinstance(days, dict) or not 0 < len(days) <= MAX_SET_DAYS or not all(
            isinstance(day, str) and DAY_RE.fullmatch(day) for day in days):
        raise ValueError("living: weather_days must map a day, counted from 1, to a weather")
    if "weather_days" in living and not all(isinstance(weather, str) and weather in world.weathers for weather in days.values()):
        raise ValueError("living: weather_days gives a day a weather this zone does not have")
    if "heard" in living and (isinstance(living["heard"], bool) or not isinstance(living["heard"], int) or living["heard"] < 0):
        raise ValueError("living: heard must be the minute of a ring")
    into = living.get("counted", {"zone": "", "event": "", "started": 0, "counts": [""]})
    if not isinstance(into, dict) or set(into) != {"zone", "event", "started", "counts"} or not _minute(into["started"], None) \
            or not isinstance(into["zone"], str) or not isinstance(into["event"], str) or not isinstance(into["counts"], list) \
            or not into["counts"] or not all(isinstance(some, str) for some in into["counts"]):
        raise ValueError("living: counted must be an event (its zone, its id, when it began) and the counts of it the player is in")
    done = living.get("finished", {"zone": "", "flag": "", "line": ""})
    if not isinstance(done, dict) or set(done) != {"zone", "flag", "line"} or not all(isinstance(some, str) for some in done.values()):
        raise ValueError("living: finished must be the zone, the flag and the mark of the line of what the player finished in their last turn")
    if "fight" in living:
        check_fight(living["fight"])
    if "event" in living:
        _check_event(world, living["event"], minute, living.get("past", {}))
    past = living.get("past", {"": {}})
    if not isinstance(past, dict) or not past or "past" in living and not all(
            NAME_RE.fullmatch(event_id) and isinstance(some, dict) and set(some) == {"ended", "how", "through", "runs"} and _minute(some["ended"], minute)
            and _stages(some["through"]) and _minute(some["runs"], None) and some["runs"] > 0
            and some["how"] in (OVER, STOPPED) for event_id, some in past.items()):
        raise ValueError("living: past must map an event to the minute it ended, how, the stages it came to and how often it was here")
    hushed = living.get("hushed", [{"since": 0, "until": 1, "bells": [""]}])
    if not isinstance(hushed, list) or not hushed or not all(
            isinstance(some, dict) and set(some) == {"since", "until", "bells"} and _minute(some["since"], minute) and _minute(some["until"], None)
            and some["since"] < some["until"] and isinstance(some["bells"], list) and all(isinstance(bell, str) for bell in some["bells"])
            for some in hushed):
        raise ValueError("living: hushed must be a list of which bells were silent from one minute to another")
    for key, check in (("stock", check_stock), ("bag", check_bag)):
        if key in living:
            try:
                check(living[key])
            except ValueError as failure:
                raise ValueError(f"living: {failure}") from None


def _minute(value, now: int | None) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and value >= 0 and (now is None or value <= now)


def _stages(value) -> bool:
    return isinstance(value, list) and bool(value) and all(isinstance(stage, str) for stage in value)


def _check_event(world, event, now: int | None, past: dict) -> None:
    if not isinstance(event, dict) or set(event) - {STOPPED, LATE} != EVENT_KEYS or not event.get(STOPPED, True) is event.get(LATE, True) is True:
        raise ValueError(f"living: event holds {', '.join(sorted(EVENT_KEYS))}")
    held = world.events.get(event["id"]) if isinstance(event["id"], str) else None
    if held is None or event["stage"] not in [stage.id for stage in held.stages]:
        raise ValueError("living: event is at no stage of an event of the zone")
    if not _stages(event["through"]) or event["stage"] not in event["through"]:
        raise ValueError("living: event names the stages it came to, the one it is at among them")
    ended = past.get(event["id"]) if isinstance(past, dict) and isinstance(event["id"], str) else None
    ran = ended.get("runs", 0) if isinstance(ended, dict) else 0
    if not _minute(event["run"], None) or isinstance(ran, int) and event["run"] <= ran:
        raise ValueError("living: event says which time it is that it is here, after those that ended")
    if not _minute(event["since"], now) or not _minute(event["started"], event["since"]):
        raise ValueError("living: event began, and came to its stage, at minutes that have passed")
    counts, goals = event["counts"], {count.id: count.goal for count in held.counts}
    if not isinstance(counts, dict) or set(counts) != set(goals) or not all(_minute(n, goals[cid]) for cid, n in counts.items()):
        raise ValueError("living: event has a number for each of its counts, from 0 to its goal")


def _with_ended(past: dict, event: dict, at: int, how: str) -> dict:
    """`past` with the event that was on (`event`), over at the minute `at`: the one way it is written down, whatever ended it. What it came
    to the times before stays (one that comes again)."""
    before = past[event["id"]]["through"] if event["id"] in past else ()
    return {**past, event["id"]: {"ended": at, "how": how, "through": list(dict.fromkeys((*before, *event["through"]))), "runs": event["run"]}}


def living_that_fits(world, living: dict, minute: int) -> tuple[dict, list[str]]:
    """(what of `living` the zone of `world` still has, a note of each thing it has no more): for a save, whose clock is at `minute`, taken
    over to a pack that changed. What has happened stands as the save has it, whatever the pack says now: an event that is on and that the
    pack has no more was on until this minute. What is no such state at all is left for `check_living` to refuse."""
    out, notes = dict(living), []
    days = living.get("weather_days")
    if isinstance(days, dict):
        gone = sorted(day for day, weather in days.items() if isinstance(weather, str) and weather not in world.weathers)
        if gone:
            kept = {day: weather for day, weather in days.items() if day not in gone}
            out = {**out, "weather_days": kept} if kept else {key: value for key, value in out.items() if key != "weather_days"}
            notes += [f"the weather {days[day]!r} given to day {day} is no weather of the zone any more: it is dropped" for day in gone]
    fight = living.get("fight")
    if isinstance(fight, dict) and set(fight) - {"drink_at"} == FIGHT_KEYS and isinstance(fight["foe"], str):
        with contextlib.suppress(ValueError):     # (what is no fight at all is left for `check_living`)
            check_fight(fight)
            if not fits(fight, world.foes.get(fight["foe"]), world.hero):
                del (out := dict(out))["fight"]
                notes.append(f"the fight with {fight['foe']!r} is not one the zone has any more: it is over, and nobody won it")
    # (an event that was here stays among those that ended, though the zone has it no more: were it written again, it would not come again)
    event, past = living.get("event"), living.get("past", {})
    if isinstance(event, dict) and set(event) - {STOPPED, LATE} == EVENT_KEYS and isinstance(event["id"], str) and isinstance(event["counts"], dict) \
            and isinstance(past, dict) and all(isinstance(some, dict) and _stages(some.get("through")) for some in (event, *past.values())):
        held = world.events.get(event["id"])
        if held is None or event["stage"] not in [stage.id for stage in held.stages]:
            del out["event"]
            notes.append(f"the event {event['id']!r}, or the stage it was at, is not there any more: it is over")
            out["past"] = _with_ended(past, event, minute, STOPPED)
        else:
            had, goals = event["counts"], {count.id: count.goal for count in held.counts}
            out["event"] = {**event, "counts": {cid: min(n, goal) if _minute(n := had.get(cid, 0), None) else n for cid, goal in goals.items()}}
            notes += [f"the event {held.id!r} has no count {cid!r} any more: the {n} it had are dropped" for cid, n in had.items() if cid not in goals]
            notes += [f"the event {held.id!r} has a new count {cid!r}: it begins at 0" for cid in goals if cid not in had]
            notes += [f"the count {cid!r} of the event {held.id!r} waits for {goals[cid]} now: it had {n}, and more than that do not count"
                      for cid, n in had.items() if cid in goals and _minute(n, None) and n > goals[cid]]
    return out, notes


# --------------------------------------------------------------------------- events: only the engine moves one


class Move(NamedTuple):
    """One step of an event: of which zone (its World), to which stage (None: it is over), at which minute."""

    world: object
    event: WorldEvent
    stage: Stage | None
    at: int
    #: whether the clock brought it, as that minute came; else it was in the course of the minute, after its bells
    due: bool


def stage_of(event: WorldEvent, stage_id: str) -> Stage:
    return next(stage for stage in event.stages if stage.id == stage_id)


def _covers(event: dict) -> int:
    """The first minute whose bells the stage that is on has a say in."""
    return event["since"] + bool(event.get(LATE))


def settle(worlds: list, minute: int) -> list[Move]:
    """Bring the events of a world that was just made, or read, to the minute it is at: the one way it is done, for a game of one
    (`World.settle`) and a shared world alike, once everything that was read is in its place. (Where an event ended in this very minute and none
    has begun, a host stopped it: the minute's bells have rung, and what begins now begins after them.)"""
    return run_events(worlds, minute, minute, due=all(some["ended"] < minute for world in worlds for some in world.past.values()))


def is_silenced(world, bell_id: str, ring: int) -> bool:
    """Whether a bell was kept from ringing at the minute `ring`: by the stage that was on then, whatever is on by now."""
    if world.event is not None and ring >= _covers(world.event):
        return bell_id in stage_of(world.events[world.event["id"]], world.event["stage"]).silences
    return any(one["since"] <= ring < one["until"] and bell_id in one["bells"] for one in world.hushed)


def line_now(world, line: RoutineLine | None) -> RoutineLine | None:
    """What holds this very minute of a line that the stage that is on lays over the routine: the line, or, while its group is away by
    a bell (`Outing`), what is told meanwhile, None when that is nothing. It is away by a ring since the stage began, in a phase in which the
    bells ring; and by no bell the stage keeps silent, for no pack may say so."""
    if line is None or line.outing is None:
        return line
    outing, since, at = line.outing, _covers(world.event), world.minute
    while at >= since and at > world.minute - outing.leaves - outing.away:
        ring, rings = _due(world.zone.chimes, world.phases, at)
        if ring < since:
            break
        if rings and ring + outing.leaves <= world.minute < ring + outing.leaves + outing.away:
            return RoutineLine(line.start, outing.at, outing.say) if outing.say else None
        at = ring - 1
    return line


def _enter(world, event: WorldEvent, stage_id: str | None, at: int, due: bool) -> Move:
    """The event comes to a stage of its own at the minute `at`, or is over. Once a host stopped it, it comes to none that does not
    close it (`Stage.closing`). The bells the stage before kept silent are remembered for a while: who hears of a ring hears of it later."""
    now = world.event
    if stage_id is not None and now.get(STOPPED) and not stage_of(event, stage_id).closing:
        stage_id = None
    hushed, since, until = stage_of(event, now["stage"]).silences, _covers(now), at + (not due)
    if hushed and since < until:
        world.hushed = [*world.hushed, {"since": since, "until": until, "bells": sorted(hushed)}]
    if stage_id is not None:
        world.event = {**{key: value for key, value in now.items() if key != LATE}, "stage": stage_id, "since": at,
                       "through": [*now["through"], stage_id], **({} if due else {LATE: True})}
        return Move(world, event, stage_of(event, stage_id), at, due)
    world.event = None
    world.past = _with_ended(world.past, now, at, STOPPED if now.get(STOPPED) else OVER)
    return Move(world, event, None, at, due)


def stage_done(world, event: WorldEvent, stage: Stage, counts: dict) -> bool:
    return bool(stage.done_flags or stage.done_counts) and all(map(world.ref_is_set, stage.done_flags)) and all(
        counts[count.id] >= count.goal for count in event.counts if count.id in stage.done_counts)


def _step(world, at: int, due: bool, now: int) -> Move | None:
    """The next step of the event that is on, or None while its stage goes on: to where the stage leads once it is done, which it is
    from the minute `at` on if at all, else to where it leads when its minutes are up."""
    event = world.events[world.event["id"]]
    stage = stage_of(event, world.event["stage"])
    ends = world.event["since"] + stage.minutes
    if ends <= at:                                # its minutes are up already, whatever is done by now. Up before this very minute: a pack made
        return _enter(world, event, stage.next, at, due and ends == at)         # it shorter, and it was on until now all the same
    if stage_done(world, event, stage, world.event["counts"]):
        return _enter(world, event, stage.done_next, at, due)
    return _enter(world, event, stage.next, ends, True) if now >= ends else None


def _begins(world, event: WorldEvent, first: int, rested: int | None) -> int | None:
    """The first minute from `first` on at which the event may begin by itself, the last one of the world having ended at `rested`;
    None when it does not, as the flags are now."""
    starts = event.starts
    if starts is None or event.id in world.past and not event.repeatable or not all(map(world.ref_is_set, starts.requires_flags)):
        return None
    at = max(first, (starts.from_day - 1) * world.cycle_minutes(), 0 if rested is None else rested + event.rest_minutes)
    if starts.phases:
        into, begins = at % world.cycle_minutes(), 0
        waits = []
        for phase in world.phases:
            if phase.id in starts.phases:
                waits.append(0 if begins <= into < begins + phase.minutes else (begins - into) % world.cycle_minutes())
            begins += phase.minutes
        at += min(waits)
    return at


def check_leap(worlds, minutes: int) -> None:
    """ValueError for a move of the clock by more than MAX_LEAP minutes at once in a world with an event that begins again and again by
    itself: each time it does is gone through, for the world has to come to where many short moves would bring it."""
    if minutes > MAX_LEAP and any(event.repeatable and event.starts is not None for world in worlds for event in world.events.values()):
        raise ValueError(f"the clock of a world with an event that comes again moves by at most {MAX_LEAP} minutes at once")


def run_events(worlds: list, before: int, now: int, *, begin: bool = True, due: bool = False) -> list[Move]:
    """Bring the events of a world from the minute `before` to `now`: `worlds` are its zones that have any (each with the flags, `event`
    and `past` of its own, which this sets), and one event is on at a time in all of them. The steps, in order. With `before` and `now`
    one, what is due in this very minute: what a flag that was set makes of them; or, with `due`, what this minute brings as it comes, its bells
    after it, to a world that was only now made or read: where it stands is the same as had it come to the minute by the clock. `begin` False:
    none begins by itself (a host just began or stopped one).

    Each step is at the minute it was due, not at `now`, so one long move of the clock comes to the same as many short ones, and a world
    nobody was in is where it would be: what is done already is done at `before`, for no flag is set while the clock moves. An event that
    begins by itself does so in the first minute its conditions hold; of several, the first by zone and id."""
    moves: list[Move] = []
    worlds = sorted(worlds, key=lambda world: world.zone_id or "")
    at = before
    while True:
        on = next((world for world in worlds if world.event is not None), None)
        if on is not None:
            move = _step(on, at, due, now)
            if move is None:
                return moves
            moves.append(move)
            at, due = move.at, move.due
            continue
        if not begin:
            return moves
        rested = max((some["ended"] for world in worlds for some in world.past.values()), default=None)
        ready = [(begins, world.zone_id or "", event.id, world, event) for world in worlds for event in world.events.values()
                 if (begins := _begins(world, event, max(before, at), rested)) is not None and begins <= now]
        if not ready:
            return moves
        begins, _, _, world, event = min(ready, key=lambda one: one[:3])
        at, due = begins, begins > at or due
        moves.append(begin_event(world, event, at, due))


def begin_event(world, event: WorldEvent, at: int, due: bool = False) -> Move:
    world.event = {"id": event.id, "stage": event.stages[0].id, "since": at, "started": at, "counts": {count.id: 0 for count in event.counts},
                   "through": [event.stages[0].id], "run": world.past.get(event.id, {}).get("runs", 0) + 1,
                   **({} if due else {LATE: True})}
    return Move(world, event, event.stages[0], at, due)


def count_flags(world, flags, counted: dict | None) -> dict | None:
    """Flags of the zone that a player set just now, for the counts of the event that is on there: a player counts for one in each count
    that waits for one of them, however many of its flags they set, and no count goes past its goal. `counted` is what is kept with the
    player of the counts they are in (`World.counted`); what it is then."""
    if world.event is None:
        return counted
    event, now = world.events[world.event["id"]], world.event
    mine = {"zone": world.zone_id or "", "event": event.id, "started": now["started"]}
    into = counted["counts"] if counted is not None and {key: counted[key] for key in mine} == mine else []
    new = [count.id for count in event.counts if count.id not in into and any(flag in count.flags for flag in flags)]
    if not new:
        return counted
    world.event = {**now, "counts": {count.id: min(count.goal, now["counts"][count.id] + (count.id in new)) for count in event.counts}}
    return {**mine, "counts": [*into, *new]}


def stop_event(world, at: int) -> Move:
    """A host stops the event that is on: it goes to its next stage that closes, or, where there is none, or it is at one, is over."""
    event = world.events[world.event["id"]]
    here = next(i for i, stage in enumerate(event.stages) if stage.id == world.event["stage"])
    closing = None if event.stages[here].closing else next((stage.id for stage in event.stages[here + 1:] if stage.closing), None)
    world.event = {**world.event, STOPPED: True}
    return _enter(world, event, closing, at, False)
