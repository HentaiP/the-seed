"""The world state of a validated zone: what the engine decides, never a model.

The clock and its cycles, the temperature and the (seeded) weather, the world flags and their rules, who may appear
and what they are doing, and the places the zone's README names.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import dataclasses
import functools
import itertools
import hashlib
import math
import random
import re
import unicodedata
from collections.abc import Callable
from typing import NamedTuple

from theseed.core.numeric import MAX_NUMBER
from theseed.core.text import _NameSet, has_unpaired_surrogate, names_of, tells_of
from theseed.core.types import Npc, Persona, Phase, Quest, RoutineGroup, Zone, asked_holds
from theseed.pack.foes import foe_lines
from theseed.pack.places import MAP_SECTION_RE, PLACE_RE, extract_places, opening, opening_as_read  # noqa: F401 - the first two are for old imports

from .bag import opening as opening_bag, inns, is_done, settle as settle_trade, told_of, why_not
from .combat import fits
from .living import (DAY_RE, HUSHED_FOR, MAX_SET_DAYS, OVER, ZONE_KEYS, begin_event, check_leap, check_living, count_flags, is_silenced, line_now, ring_heard,
                     routine_line, run_events, settle, stage_of, stop_event)

WEATHER_SLOT_MIN = 30
#: what a `WeatherPace` may say: the most minutes between two draws (a week), and the most that a draw may leave as it is
MAX_WEATHER_MIN, MAX_STAY_PERCENT = 7 * 24 * 60, 90
#: the world in which the turn that is being played only looks (`World.looking`)
_LOOKING: contextvars.ContextVar = contextvars.ContextVar("the world of a turn that only looks", default=None)
SNAPSHOT_VERSION = 1
SNAPSHOT_KEYS = ("version", "world_id", "zone_id", "seed", "minute", "flags", "last_reply")
#: ... and one that is there only when there is something in it: what the world did by itself (`World.living_state`)
LIVING = "living"
#: the most of the traces of past events a request tells of
MAX_TOLD_TRACES = 6
LAST_REPLY_CHARS = 600            # what the place lookup keeps of the last reply


def phase_at(phases: list[Phase], minute: int) -> tuple[Phase, int, int]:
    total = sum(p.minutes for p in phases)
    cycle, t = divmod(minute, total)
    for p in phases:
        if t < p.minutes:
            return p, t, cycle
        t -= p.minutes
    return phases[-1], 0, cycle  # pragma: no cover


def weather_for_slot(names: list[str], seed: int, slot: int) -> str:
    return random.Random(f"{seed}:{slot}").choice(names)  # path-independent: same slot -> same weather


@dataclasses.dataclass(frozen=True)
class WeatherPace:
    """How often the weather of a world may change, as its host has it: every `minutes` of the world one is drawn from the
    zone's `weather_cycle`, and `stay_percent` of the draws leave the weather as it is. The defaults are what a world whose day
    is about a day of its players' has always had; where the clock runs faster than they live, a weather drawn as often would
    not last a talk. Like the hour, the weather follows from the clock and the seed alone: nothing of it is saved, it is the
    same however the clock got there, and it may have another pace at every start. How often each weather comes is the author's
    either way (a draw that stays keeps one that was drawn by the same table)."""

    minutes: int = WEATHER_SLOT_MIN
    stay_percent: int = 0

    def __post_init__(self):
        for name, least, most in (("minutes", 1, MAX_WEATHER_MIN), ("stay_percent", 0, MAX_STAY_PERCENT)):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
                raise ValueError(f"{name} is a whole number from {least} to {most}")

    def slot(self, seed: int, minute: int) -> int:
        """Which draw the weather of `minute` is: the last one that did not leave it as it was. (The first of all is one.)"""
        slot = minute // self.minutes
        while slot > 0 and self.stay_percent and random.Random(f"{seed}:{slot}:stays").randrange(100) < self.stay_percent:
            slot -= 1
        return slot


class Meanwhile(NamedTuple):
    """What of a turn did not hold any more at its commit: the flags of it that somebody else had established by then, each with what brings
    it about as the requests of that turn said it (`World.trigger_of`, else its name), the ids of its cast who may not appear any more, and what
    the trade is called that it could not make any more ("" for none).
    For the engine: what a model may be told of it is judged where it is told, by the flag and by the words."""

    beaten: tuple[tuple[str, str], ...] = ()
    gone: tuple[str, ...] = ()
    trade: str = ""


class World:
    def __init__(self, zone: Zone, seed: int = 0, start_minute: int = 0, weather_pace: WeatherPace = WeatherPace()):
        if not zone.valid:          # errors were found, whether or not a message of them was kept
            raise ValueError("zone has validation errors; run --audit to see them")
        if isinstance(start_minute, bool) or not isinstance(start_minute, int) or start_minute < 0:
            raise ValueError("the start minute is a whole number that is not negative")    # as a snapshot's minute is
        if start_minute > MAX_NUMBER:
            raise ValueError(f"the start minute is at most {MAX_NUMBER}")
        self.zone = zone
        self.seed = seed
        self.minute = start_minute
        #: how often the weather may change: the host's, no part of a snapshot
        self.weather_pace = weather_pace
        #: how many minutes of the world go by in one of the player's, where a host says it (the clock of a shared world runs by
        #: itself); None: not known, and nothing is said of the player's time
        self.clock_rate: float | None = None
        #: how many of its minutes the clock moves at a time (the host's too)
        self.clock_step = 1
        #: a turn played again because the world had changed by its commit: what did not hold any more (a shared world says
        #: it); None for any other turn
        self.meanwhile: Meanwhile | None = None
        self.flags: set[str] = set()
        self.phases: list[Phase] = zone._primary  # type: ignore[attr-defined]
        self.extra_cycles: list[tuple[str, list[Phase]]] = zone._extra  # type: ignore[attr-defined]
        self.cycle_source = "cycles" if "cycles" in zone.env else "default-24h"
        self.npcs = zone.npcs
        manifest = zone.world if isinstance(zone.world, dict) else {}
        block = manifest.get("shared_flags") if isinstance(manifest.get("shared_flags"), dict) else {}
        #: shared flag -> the zone that alone may make it hold (the manifest's optional shared_flags)
        self.shared_owner: dict[str, str] = {}
        #: "<owner>/<flag>" -> owner, every shared flag the pack declares
        self.shared_declared: dict[str, str] = {}
        for name, spec in block.items():
            owner = spec.get("owner") if isinstance(spec, dict) else None
            if isinstance(name, str) and isinstance(owner, str):
                self.shared_owner[name] = owner
                self.shared_declared[f"{owner}/{name}"] = owner
        zid = zone.env.get("zone_id") or zone.readme_meta.get("zone_id")
        self.zone_id: str | None = zid if isinstance(zid, str) else None
        #: the established shared flags, each written "<owner>/<flag>": carried across zones by the save
        self.shared_flags: set[str] = set()
        self.may_hold = lambda ref: True          # catch-up narrows this to reachable prerequisites across the pack
        self.rules: dict[str, dict] = {}
        self.allowed_flags: set[str] = set()
        for q in zone.quests:
            self.rules.update(q.rules)
            self.allowed_flags.update(q.flags)
        # a shared flag is written only by its owner zone: another zone's quest may not make the bare name settable
        self.allowed_flags = {f for f in self.allowed_flags
                              if self.shared_owner.get(f) in (None, self.zone_id)}
        #: the minute of the last ring of the time this player heard (`ring`), or None
        self.heard: int | None = None
        #: the flag this player's last turn set, with its zone, when a quest has something to tell after it (`Quest.afterwards`), or None
        self.finished: dict | None = None
        #: the weather a host gave some days (counted from 0): it goes over the author's
        self.set_days: dict[int, str] = {}
        #: the events that may come over the zone, by id; the one that is on (`living.EVENT_KEYS`) or None; and those that ended, each id
        #: with the minute and how. Replaced whole at every change, never changed
        self.events = {event.id: event for event in zone.events}
        self._event: dict | None = None
        #: whether the event is where it is due (`settle`): not yet of a world that was only made, or read, for its flags may still be put in
        self._settled = False
        self.past: dict[str, dict] = {}
        #: the bells that stages which are over kept silent, and from when until when (`living.is_silenced`)
        self.hushed: list[dict] = []
        #: the counts of an event this player is in: {"zone", "event", "started", "counts"}, or None
        self.counted: dict | None = None
        #: whom a player may fight here, by id, and what they fight with; the fight this player is in (`combat.FIGHT_KEYS`) or None
        self.foes = {foe.id: foe for foe in zone.foes}
        self.hero, self.fight = zone.hero, None
        #: the flags that a won fight sets, and nothing else does; and the one that the turn that is played wins, or None
        self.fought_for = {foe.wins for foe in zone.foes if foe.wins is not None}
        self.winning: str | None = None
        self.beaten: str | None = None            # ... and the foe who is beaten in it: what they leave comes with that turn (`bag.settle`)
        self.beaten_by = 0                        # ... and the seed of that fight: how many of it
        self.drunk: str | None = None             # ... and the thing (its id) that is drunk in it: one less of it after that turn
        self.fell = False                         # ... and whether the player goes down in it: the good of a night at an inn is over (`bag.worn_off`)
        #: the nights at an inn there are, of the whole pack where a shared world says so (`bag.inns`)
        self.inns = inns({self.zone_id or "": zone})
        self.unlogged = False                     # whether the turn that commits now stands in no log of the world (`SharedWorld`)
        #: the round of a fight that the requests of a turn tell of, with the rule that stands under it (`theseed.session.fighting`); None in every other turn
        self.told_round: tuple[dict, str] | None = None
        #: what `finished` is once the turn is whole that commits, or committed last, its flags (`commit_flags`)
        self.finishes: dict | None = None
        #: a flag that the turn that commits, or committed last, set -> what its rule told of it then (`trigger_of`): once it holds an event
        #: may have moved on, and the quest that gives the rule be there no more
        self.brought: dict[str, str] = {}
        #: a flag -> the quest that has a rule for it
        self.rule_of: dict[str, Quest] = {f: q for q in zone.quests for f in q.rules}
        #: the lines published by the events since somebody took them (`Session`: a game of one)
        self.announced: list[str] = []
        #: what may change hands here: the trades by id, and those that come with a flag by that flag
        self.trades = {trade.id: trade for trade in zone.trades}
        self.flag_trades = {trade.flag: trade for trade in zone.trades if trade.flag is not None}
        self.foe_trades = {trade.foe: trade for trade in zone.trades if trade.foe is not None}
        #: what the player has (`bag`; None: nobody wrote it down yet), and what was sold of the trades that have a stock
        self._bag: dict | None = None
        self.stock: dict[str, dict] = {}
        #: what changed hands in the turn that commits, or committed last (`bag.Dealt`), or None
        self.dealt = None
        #: how many minutes a turn takes here (the session says it)
        self.turn_minutes = 0
        #: a flag of a quest that may end (`Quest.until_flags`), or is there only while an event is (`Quest.during`) -> every quest that
        #: declares it
        self.ending: dict[str, list[Quest]] = {}
        for f in {f for q in zone.quests if q.until_flags or q.during for f in q.flags}:
            self.ending[f] = [q for q in zone.quests if f in q.flags]
        self.exclusive = {frozenset((a, b)) for a, r in self.rules.items() for b in r.get("excludes_flags", [])}
        self.identity: dict[str, Npc] = {}
        for n in self.npcs:
            for k in (n.id, n.name, *n.aliases):
                self.identity[k] = n
        self.personas: dict[str, Persona] = {p.npc_id: p for p in zone.personas}
        #: the personas that are of one period of a card, by the NPC's id and the period's
        self.period_personas: dict[tuple[str, str], Persona] = {(p.npc_id, p.period): p for p in zone.period_personas}
        self.max_cast = max([3] + [len(r.get("npc_present", [])) for r in self.rules.values()])
        self.places = extract_places(zone.readme_body)
        #: what every NPC is called, whether or not they appear to anybody: the zone's, and the pack's once it is known
        self.people = people_of([zone])
        #: what the pack's other zones are called: they exist, though not here (`join_pack`, or the shared world's to give)
        self.elsewhere: tuple[str, ...] = ()
        self.last_reply = ""
        #: every world-layer exclusive pair of the zone's pack, whatever zone declares it (`world_layer_pairs`), as
        #: `{key: {the keys it excludes}}` (`world_key`); empty until `join_pack`, and then this zone's own pairs are
        #: checked as before and the pack's on top
        self.pack_pairs: dict[tuple, set] = {}
        #: the same for the pairs of two player-scope flags of the pack (`player_layer_pairs`): in one save (or one
        #: player's layer of a shared world) they are refused second in either order too (RFC-0002 §2.4)
        self.player_pack_pairs: dict[tuple, set] = {}
        #: whether `join_pack` gave the two above (a pack may have no such pair)
        self.pack_joined = False
        #: the other zones of the pack by zone id, as `join_pack` was given them
        self.pack_worlds: dict[str, World] = {}
        #: the flags the other zones of the save hold (zone id -> the flags of its snapshot), as `SaveGame.resume`
        #: hands them over: what a pair of the pack that names another zone's world flag is checked against
        self.zone_flags: dict[str, set[str]] = {}
        #: the scope of each `<zone_id>/<flag>` reference this zone makes, as the owner zone's rule says it
        #: (`ref_scope`); filled by `join_pack` (a zone alone does not know another zone's rules)
        self.ref_scopes: dict[str, str] = {}

    # clock
    def phase(self) -> tuple[Phase, int, int]:
        return phase_at(self.phases, self.minute)

    def phases_ahead(self, phases: list[Phase] | None = None) -> list[tuple[Phase, int]]:
        """The phases of a cycle (the main one unless told) that come before the one of now comes again, each with the minutes
        until the clock shows it. A clock that moves several minutes at a time (`clock_step`) shows a phase from its first
        move on that ends within it; one it passes over, for it is over before the next move, does not come."""
        phases = self.phases if phases is None else phases
        now, into, _ = phase_at(phases, self.minute)
        at = next(i for i, phase in enumerate(phases) if phase is now)
        left, out = now.minutes - into, []
        for phase in phases[at + 1:] + phases[:at]:
            shown = -(-left // self.clock_step) * self.clock_step
            left += phase.minutes
            if shown < left:
                out.append((phase, shown))
        return out

    def phases_passed_over(self) -> list[Phase]:
        """The phases, of every cycle, that are shorter than one move of the clock (`clock_step`): it may pass over them."""
        return [phase for phases in (self.phases, *(ph for _, ph in self.extra_cycles)) for phase in phases if phase.minutes < self.clock_step]

    def real_minutes(self, minutes: int) -> int | None:
        """About how many minutes of the player's so many of the world's take (`clock_rate`), at least one; None where the
        clock stands still or nobody said how fast it runs."""
        return max(1, round(minutes / self.clock_rate)) if self.clock_rate else None

    def active_phases(self) -> list[Phase]:
        return [self.phase()[0]] + [phase_at(ph, self.minute)[0] for _, ph in self.extra_cycles]

    def temperature(self) -> float:
        """The phase's range interpolated over the phase, held between the range's two ends, then rounded to a tenth:
        always a finite number, whatever finite ends the pack gives, within the range when its ends are tenths and at
        most 0.05 outside an end that is not ([0.01, 0.02] gives 0.0). The difference of the ends can overflow a float
        (two ends of opposite signs near the largest one); then each end is weighted on its own, which cannot overflow,
        so the state a request carries never holds NaN or Infinity."""
        p, t, _ = self.phase()
        a, b = p.temp_range
        share = t / p.minutes
        span = b - a
        value = a + span * share if math.isfinite(span) else a * (1 - share) + b * share
        return round(min(max(value, min(a, b)), max(a, b)), 1)

    def weather(self) -> str | None:
        given = self.weather_given()
        if given is not None:
            return given
        names = self.zone.env["atmosphere"].get("weather_cycle")
        return weather_for_slot(names, self.seed, self.weather_pace.slot(self.seed, self.minute)) if names else None

    def day(self) -> int:
        """Which day it is, counted from 0: how many loops of the main cycle have ended."""
        return self.minute // self.cycle_minutes()

    def weather_given(self) -> str | None:
        """The weather somebody gave this moment, or None: the event that is on, else this day's, by a host (`set_weather`), else by the
        author (`weather_days`), the entry of this very day before one that comes again."""
        stage = self.stage()
        if stage is not None and stage.weather is not None:
            return stage.weather
        today = self.day()
        if today in self.set_days:
            return self.set_days[today]
        come = [(every > 0, day, weather) for day, every, weather in self.zone.weather_days
                if day - 1 == today or every and today >= day - 1 and (today - day + 1) % every == 0]
        return min(come, key=lambda one: (one[0], -one[1]))[2] if come else None

    def set_weather(self, day: int, weather: str | None) -> None:
        """Give a day (counted from 0), this one or one to come, a weather of the zone; None takes it back. ValueError otherwise."""
        if isinstance(day, bool) or not isinstance(day, int) or day < self.day() or not DAY_RE.fullmatch(str(day + 1)):
            raise ValueError("a weather is given to this day or to one that is to come")
        if weather is not None and weather not in self.weathers:
            raise ValueError("this zone has no such weather")
        days = {at: some for at, some in self.set_days.items() if at >= self.day() and at != day}
        if weather is not None:
            days[day] = weather
        if len(days) > MAX_SET_DAYS:
            raise ValueError(f"at most {MAX_SET_DAYS} days have a weather given to them at a time")
        self.set_days = days

    @property
    def weathers(self) -> frozenset[str]:
        """The ids of every weather the zone may have, those that never come by themselves too."""
        return frozenset((*(self.zone.env["atmosphere"].get("weather_cycle") or ()), *self.zone.special_weather))

    @property
    def event(self) -> dict | None:
        """The event that is on here (`living.EVENT_KEYS`), or None."""
        self.settle()
        return self._event

    @event.setter
    def event(self, event: dict | None) -> None:
        self._event, self._settled = event, True

    def advance(self, minutes: int) -> None:
        """Move the clock on; at MAX_NUMBER it stands still, for no snapshot holds a later minute."""
        self.settle()
        minutes, before = max(0, min(int(minutes), MAX_NUMBER - self.minute)), self.minute
        check_leap([self], minutes)
        self.minute += minutes
        self._run_events(before)

    # events
    def settle(self) -> None:
        """Bring the event of this zone to this very minute, once, when it is first asked of (by whoever tells of the zone, moves its clock
        or sets a flag in it): a world that was just made, or read from a save (`restore`), is then where it would be had somebody watched it
        all the time, whatever was set in other zones or changed in the pack since; what was over before is over from the minute it was.
        Not sooner: until then what a save holds may still be put in, and nothing has begun, nor been announced, that never was. (Of a
        shared world the world does it for all its zones, and a zone is given where it stands: `hold_living`.)"""
        if not self._settled:
            self._settled = True
            if self.events:
                self._announce(settle([self], self.minute))

    def _run_events(self, before: int, moves=(), *, begin: bool = True) -> None:
        """Bring the event of this zone from the minute `before` to now, after `moves`, in a game of one (a shared world does it for all
        its zones)."""
        self._announce([*moves, *(run_events([self], before, self.minute, begin=begin) if self.events else [])])

    def _announce(self, moves) -> None:
        said = [move.stage.announce for move in moves if move.stage is not None and move.stage.announce]
        if said:
            reader = self.reader()
            self.announced += [line if reader.line(line) else f"{self.zone.name}發生了變化" for line in said]

    def stage(self):
        """The stage of the event that is on here (`theseed.core.types.Stage`), or None."""
        return None if self.event is None else stage_of(self.events[self.event["id"]], self.event["stage"])

    def start_event(self, event_id: str) -> None:
        """(a host's) Begin an event of this zone now, whatever it waits for (`starts`, `rest_minutes`). ValueError when one is on, there
        is none of that id, or it was here and does not come again."""
        if event_id not in self.events:
            raise ValueError("this zone has no such event")
        if self.event is not None:
            raise ValueError("an event is on already: one at a time")
        if event_id in self.past and not self.events[event_id].repeatable:
            raise ValueError("that event was here already, and it is not one that comes again")
        self._run_events(self.minute, [begin_event(self, self.events[event_id], self.minute)], begin=False)

    def stop_event(self) -> None:
        """(a host's) Stop the event that is on (`living.stop_event`); ValueError when none is."""
        if self.event is None:
            raise ValueError("no event is on")
        self._run_events(self.minute, [stop_event(self, self.minute)], begin=False)

    def is_during(self, refs) -> bool:
        """Whether one of `refs`, each an event or a stage of one (`<event>/<stage>`), is on."""
        return self.event is not None and any(ref in (self.event["id"], f"{self.event['id']}/{self.event['stage']}") for ref in refs)

    def traces(self) -> list:
        """What can be seen here of the events that ran their course (`WorldEvent.traces`), of the last MAX_TOLD_TRACES of them; one a
        host stopped left none."""
        self.settle()
        over = sorted((some["ended"], event_id) for event_id, some in self.past.items() if some["how"] == OVER and event_id in self.events
                      and not (self.event is not None and self.event["id"] == event_id))
        return self._told([sign for _, event_id in over for sign in self.events[event_id].traces])[-MAX_TOLD_TRACES:]

    # What follows is what an author wrote of this moment alone, and all of it a player may be told now (`reader`): whoever tells a model,
    # a player or a command line of it asks here, and nobody reads the pack for it.
    def _told(self, signs) -> list:
        reader = self.reader() if signs else None
        return [sign for sign in signs if reader.line(f"{sign.at} {sign.say}")]

    def signs(self) -> list:
        """What can be seen of the event that is on, at the stage it is at (`Stage.signs`)."""
        stage = self.stage()
        return self._told(stage.signs) if stage is not None else []

    def counts(self) -> list[tuple[str, int, int]]:
        """(what it is called, how far it is, its goal) of the counts that the stage that is on waits for (one of a later stage would say
        what is to come)."""
        stage = self.stage()
        waits = [count for count in self.events[self.event["id"]].counts if count.id in stage.done_counts] if stage is not None else []
        reader = self.reader() if waits else None
        return [(count.name, self.event["counts"][count.id], count.goal) for count in waits if reader.line(count.name)]

    def weather_note(self) -> str:
        """What a weather that never comes by itself is like, while it is so (`special_weather`); "" when nothing is said of it."""
        note = self.zone.special_weather.get(self.weather() or "")
        return note if note and self.reader().line(note) else ""

    def title_of(self, event) -> str:
        """What an event is called, for whoever plays from the command line and is the host too; "" while it names somebody who is not
        there for the player."""
        return event.title if self.reader().line(event.title) else ""

    def fighting(self) -> tuple | None:
        """(the fight this player is in here, the foe), or None. One the pack has no more as it was (`combat.fits`) is none."""
        fight = self.fight
        foe = self.foes.get(fight["foe"]) if fight is not None and fight["zone"] == (self.zone_id or "") else None
        return (fight, foe) if foe is not None and fits(fight, foe, self.hero) else None

    def _foe_flags(self, foe, *, later=False) -> bool:
        return all(map(self.may_hold if later else self.ref_is_set, foe.requires_flags)) and not any(map(self.ref_is_set, foe.until_flags))

    def foes_here(self) -> list[tuple]:
        """Whom the player may fight now: each foe with where they are and what is seen of them, by the routine where the foe is a group of
        it. One of whom there is a word the player may not be told now is not there."""
        if not self.foes:
            return []
        now, reader = self.phase()[0].id, self.reader()
        groups = {group.id: line for group, line in self.routine_lines()} if any(foe.group for foe in self.foes.values()) else {}
        out = []
        for foe in self.foes.values():
            if foe.phases and now not in foe.phases or not self._foe_flags(foe) \
                    or foe.group is not None and foe.group not in groups:
                continue
            line = groups.get(foe.group)
            at, look = (line.at, line.say) if line is not None else (foe.at, foe.look)
            if reader.line(" ".join((foe.name, *foe.aliases, at, look, foe.won, self.zone.wakes, self.hero.wields, *foe_lines(foe)))):
                out.append((foe, at, look))
        return out

    def called(self, npc_id: str | None) -> list[str]:
        return names_of(self.identity[npc_id]) if npc_id in self.identity else []

    def may_appear(self, npc_id: str, *, later=False) -> bool:
        return npc_id in self.identity and not npc_gates(self.identity[npc_id], self, later=later)

    @property
    def bag(self) -> dict:
        """What the player has (`bag`), who had nothing written down before: what everybody comes with. Never changed, but replaced."""
        return opening_bag(self.zone) if self._bag is None else self._bag

    def cycle_minutes(self) -> int:
        """How long one loop of the main cycle (one day of this world) lasts."""
        return sum(p.minutes for p in self.phases)

    def into_day(self) -> int:
        """How many minutes of this day (one loop of the main cycle) have passed."""
        return self.minute % self.cycle_minutes()

    def routine_lines(self) -> list[tuple]:
        """Who is where now by the zone's `routine.json` and the event that is on: each group with the one line of it that holds."""
        into, weather, stage = self.into_day(), self.weather(), self.stage()
        out = [(group, line) for group in self.zone.routine if (line := routine_line(group, into, weather)) is not None]
        if stage is not None and stage.routine:
            laid = {gid: (RoutineGroup(gid, name, None, ()), line_now(self, line)) for gid, name, line in stage.routine}   # over the day's, in its place
            out = [one for one in [laid.pop(group.id, (group, line)) for group, line in out] + list(laid.values()) if one[1] is not None]
        reader = self.reader() if out else None
        return [(group, line) for group, line in out if reader.line(f"{group.name} {line.at} {line.say}", about=self.called(group.npc_id))]

    def npc_doing(self) -> dict[str, str]:
        """What each NPC who has a routine there, or a part in the event that is on, does now, by id: it stands for what their card
        says of this hour."""
        def said(at: str, what: str) -> str:
            return f"{at}：{what}" if at else what
        stage = self.stage()
        acts = {npc_id: said(acting.at, acting.doing) for npc_id, acting in stage.npcs.items() if acting.doing} if stage else {}
        reader = self.reader() if acts else None
        return {**{group.npc_id: said(line.at, line.say) for group, line in self.routine_lines() if group.npc_id is not None},
                **{npc_id: what for npc_id, what in acts.items() if reader.line(what, about=self.called(npc_id))}}

    def npc_knows(self, npc_id: str) -> tuple[str, ...]:
        """What an NPC knows of the event that is on, besides what their card says."""
        stage = self.stage()
        knows = stage.npcs[npc_id].knows if stage is not None and npc_id in stage.npcs else ()
        reader = self.reader() if knows else None
        return tuple(line for line in knows if reader.line(line, about=self.called(npc_id)))

    def ring(self) -> int | None:
        """The minute of the ring of the time that a turn now is the first to hear, or None (`living.ring_heard`)."""
        return ring_heard(self.zone.chimes, self.phases, self.minute, self.heard, self.turn_minutes)

    def finished_now(self, flags) -> dict | None:
        """What `finished` is after a turn that sets `flags`, asked before they hold: the one of them after which a quest that this player
        is told of now (`quest_open`) has something to tell, with a mark of that very line, or None."""
        reader = self.reader() if any(quest.afterwards for quest in self.zone.quests) and flags else None
        return next(({"zone": self.zone_id or "", "flag": flag, "line": line_mark(quest.afterwards[flag])}
                     for flag in flags for quest in self.zone.quests if flag in quest.afterwards and reader.quest(quest)), None)

    def aftermath(self) -> str:
        """What is still to be seen of what the player finished in their last turn, "" when that was nothing, or in another zone, or the
        pack says something else of it by now: that is of another quest, or another time, than the one they were promised."""
        done = self.finished
        if done is None or done["zone"] != (self.zone_id or ""):
            return ""
        line = next((line for quest in self.zone.quests if (line := quest.afterwards.get(done["flag"])) and line_mark(line) == done["line"]), "")
        return line if line and self.reader().line(line) else ""

    def silenced(self, bell, ring: int) -> bool:
        """Whether an event kept a bell from ringing at the minute `ring` (`living.is_silenced`)."""
        return is_silenced(self, bell.id, ring)

    def trigger_of(self, flag: str, absent=None) -> str:
        """What a flag's rule says brings it about (`written_trigger`), as far as this player may be told: "" as well while it names an NPC who does
        not appear yet to them. Every text that says it asks here: the requests of a turn, what is remembered of it, a turn that is played
        again. The flag may be set all the same, and is spoken of by its name alone: it may be the very one by which they appear.
        `absent`: `absent_names`, for who asks of many flags."""
        said = self.written_trigger(flag)
        return "" if said and tells_of(self.absent_names() if absent is None else absent, said) else said

    def written_trigger(self, flag: str) -> str:
        """What brings a flag about, as its rule has it; "" when it has none, and when the quest that gives it is one of an event
        (`Quest.during`) that is not told of now (`quest_open`: its stage is not on, it waits, or is over): those are words of what is to come,
        and nothing of such a quest is told, though another has the flag as well. (Of any other quest that waits they are told all the same,
        to who has to judge the flag by them: `quests_planned`.)"""
        quest = self.rule_of.get(flag)
        if quest is None or quest.during and not quest_open(self, quest):
            return ""
        return quest.rules[flag].get("trigger") or ""

    def bells(self, near=()) -> list:
        """The bells a turn is told of: those at the places it is about (`near`), or, where it is about none of theirs, every one of the
        zone."""
        bells = self.zone.chimes.bells if self.zone.chimes is not None else ()
        reader = self.reader() if bells else None
        bells = [bell for bell in bells if reader.line(f"{bell.name} {bell.place} {bell.say}")]
        return [bell for bell in bells if bell.place in near] or list(bells)

    # save format
    def living_state(self) -> dict:
        """What the engine decided of what the world does by itself, as plain JSON data: {} while there is nothing. (A day that is
        over is nothing any more.) Of a world nobody asked anything of yet it is what was put in: looking at it settles nothing (`settle`)."""
        days = {str(day + 1): weather for day, weather in sorted(self.set_days.items()) if day >= self.day()}
        hushed = [some for some in self.hushed if some["until"] > self.minute - HUSHED_FOR]
        into = self.counted
        if into is not None and into["zone"] == (self.zone_id or "") and (
                self._event is None or (self._event["id"], self._event["started"]) != (into["event"], into["started"])):
            into = None                           # (of an event that is over)
        return copy.deepcopy({**({"weather_days": days} if days else {}), **({"event": self._event} if self._event is not None else {}),
                              **({"past": dict(sorted(self.past.items()))} if self.past else {}), **({"hushed": hushed} if hushed else {}),
                              **({} if self.heard is None else {"heard": self.heard}), **({} if self.finished is None else {"finished": self.finished}),
                              **({} if into is None else {"counted": into}), **({} if self.fighting() is None else {"fight": self.fight}), **({"stock": self.stock} if self.stock else {}),
                              **({"bag": self.bag} if self._bag is not None or self.zone.items is not None else {})})

    def zone_living(self) -> dict:
        """What of `living_state` is the zone's, not the player's."""
        return {key: value for key, value in self.living_state().items() if key in ZONE_KEYS}

    def zone_identity(self) -> tuple[str | None, str | None]:
        """(world id, zone id) as the pack states them: what a snapshot is checked against when it is restored."""
        world_id = self.zone.world.get("world_id")
        zone_id = self.zone.env.get("zone_id") or self.zone.readme_meta.get("zone_id")
        return (world_id if isinstance(world_id, str) else None, zone_id if isinstance(zone_id, str) else None)

    def snapshot(self) -> dict:
        """The world's state as plain JSON data, its keys always in the order of SNAPSHOT_KEYS: what a save file holds and
        what golden tests compare. It is what the engine decided and nothing derived: the clock (`minute`), the seed of the
        weather, the established flags (sorted) and the tail of the last reply the place lookup matches against. The phase,
        the other cycles, the weather, the temperature and who may appear all follow from these and the zone. LIVING is there
        only when there is something in it."""
        world_id, zone_id = self.zone_identity()
        living = self.living_state()
        return {"version": SNAPSHOT_VERSION, "world_id": world_id, "zone_id": zone_id, "seed": self.seed,
                "minute": self.minute, "flags": sorted(self.flags), "last_reply": self.last_reply,
                **({LIVING: living} if living else {})}

    def restore(self, snapshot: dict) -> None:
        """Set the world back to what `snapshot()` returned, checked whole before anything changes (`check_snapshot`)."""
        self.check_snapshot(snapshot)
        self.seed, self.minute = snapshot["seed"], snapshot["minute"]
        self.flags, self.last_reply = set(snapshot["flags"]), snapshot["last_reply"]
        if self.zone_id:
            self.shared_flags = {ref for ref in self.shared_flags if ref.partition("/")[0] != self.zone_id}
            self.shared_flags.update(f"{self.zone_id}/{f}" for f in self.flags if self._owns(f))
        self.hold_living(snapshot.get(LIVING, {}))
        self._settled, self.announced = False, []        # (what was said belongs to what was here before)

    def hold_living(self, living: dict) -> None:
        """Set what `living_state` gives back to one that was checked (`living.check_living`): to a copy, for whoever gave it may change it."""
        living = copy.deepcopy(living)
        self.heard, self.finished = living.get("heard"), living.get("finished")
        self.set_days = {int(day) - 1: weather for day, weather in living.get("weather_days", {}).items()}
        self.event, self.past = living.get("event"), living.get("past", {})
        self.hushed, self.counted, self.fight = living.get("hushed", []), living.get("counted"), living.get("fight")
        self.stock, self._bag = living.get("stock", {}), living.get("bag")

    def check_snapshot(self, snapshot: dict) -> None:
        """ValueError, naming the rule, unless this world can be set back to `snapshot`: exactly the snapshot's keys, this version, this world and
        zone, integers for the seed and a minute that is not negative (and at most MAX_NUMBER), flags this zone declares, each once and no two of
        them that exclude each other (a pair that names another zone's shared flag is not the snapshot's to hold: the
        two may have been established in either order, each zone checking only when it establishes its own, so a
        snapshot is never refused for what another zone established after it), and a last reply of at most
        LAST_REPLY_CHARS characters of valid Unicode (an escaped lone surrogate decodes from JSON without complaint, and
        would fail only when the world is saved again)."""
        if not isinstance(snapshot, dict) or set(snapshot) - {LIVING} != set(SNAPSHOT_KEYS):
            raise ValueError(f"a world snapshot has exactly the keys {list(SNAPSHOT_KEYS)}, and {LIVING} when there is something in it")
        if type(snapshot["version"]) is not int or snapshot["version"] != SNAPSHOT_VERSION:
            raise ValueError(f"this engine restores world snapshots of version {SNAPSHOT_VERSION}")
        if (snapshot["world_id"], snapshot["zone_id"]) != self.zone_identity():
            raise ValueError("the snapshot is of another world or zone")
        seed, minute, flags, last = snapshot["seed"], snapshot["minute"], snapshot["flags"], snapshot["last_reply"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("the seed must be an integer")
        if isinstance(minute, bool) or not isinstance(minute, int) or minute < 0:
            raise ValueError("the minute must be an integer that is not negative")
        if minute > MAX_NUMBER:
            raise ValueError(f"the minute must be at most {MAX_NUMBER}")
        if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags) or len(set(flags)) != len(flags):
            raise ValueError("the flags must be a list of distinct names")
        local = set(flags)
        undeclared = sorted(local - self.allowed_flags)
        if undeclared:
            raise ValueError(f"this zone declares no flag {undeclared[0]!r}")
        held = sorted(sorted(pair) for pair in self.exclusive
                      if not any("/" in ref for ref in pair) and self._pair_holds(pair, local))
        if held:
            raise ValueError(f"the snapshot holds two flags that exclude each other: {' and '.join(held[0])}")
        if not isinstance(last, str) or len(last) > LAST_REPLY_CHARS:
            raise ValueError(f"the last reply must be text of at most {LAST_REPLY_CHARS} characters")
        if has_unpaired_surrogate(last):
            raise ValueError("the last reply is not valid Unicode text")
        if LIVING in snapshot:
            check_living(self, snapshot[LIVING], minute=minute)

    def clock_text(self) -> str:
        p, t, cycle = self.phase()
        return f"第 {cycle + 1} 輪・{p.name}（{p.id}）第 {t} 分／共 {p.minutes} 分"

    def extra_cycle_state(self) -> dict:
        out = {}
        for cid, ph in self.extra_cycles:
            p, t, _ = phase_at(ph, self.minute)
            out[cid] = {"階段": p.id, "已進行_分": t, "時長_分": p.minutes, "說明": p.note or None}
        return out

    # gatekeeper
    def ref_is_set(self, ref: str, local: set[str] | None = None) -> bool:
        """Whether a flag reference holds: a bare name is a flag of this zone (its snapshot flags), a qualified
        `<zone_id>/<flag>` is a shared flag (the shared list carried by the save)."""
        if "/" in ref:
            return ref in self.shared_flags
        return ref in (self.flags if local is None else local)

    def _pair_holds(self, pair: frozenset, local: set[str] | None = None) -> bool:
        return all(self.ref_is_set(x, local) for x in pair)

    def rule_scope(self, flag: str) -> str:
        """The layer a flag of this zone belongs to (RFC-0003 §2.1): "world" for a flag whose `flag_rules` rule declares
        `scope: world`; "player" otherwise (the default, and every flag without a rule). Scope and sharing are two
        dimensions (RFC-0002 §2.2): a shared flag's scope is its owner zone's rule, `player` when it says none. A
        `<zone_id>/<flag>` reference is `ref_scope`'s."""
        if "/" in flag:
            return self.ref_scope(flag)
        return "world" if self.rules.get(flag, {}).get("scope") == "world" else "player"

    def ref_scope(self, ref: str) -> str:
        """The scope of a `<zone_id>/<flag>` reference: the owner zone's rule (`ref_scopes`, which `join_pack` fills),
        "player" (the default) when this World does not know the pack. A single-player game reads both scopes alike
        (RFC-0002 §2.2): the scope only says which layer a shared world holds the flag in."""
        return self.ref_scopes.get(ref, "player")

    def excludes_hold(self, flag: str, ref: str) -> bool:
        """Whether `ref`, a flag that excludes `flag` (or that `flag` excludes), holds against establishing `flag`: here
        whenever it holds (`ref_is_set`). A shared world's view of a zone asks only the layer `flag` belongs to."""
        return self.ref_is_set(ref)

    def blocked_by_exclusivity(self, flag: str) -> bool:
        """Whether establishing `flag` is refused by exclusivity: a pair of this zone whose other flag holds against it
        (`excludes_hold`), or, for a world flag, a world-layer pair of the pack (`pack_pairs`, once `join_pack` gave
        them) whose other end holds, whichever zone declares the pair: a world flag of this zone, or the shared flag it
        owns, is refused when a world flag of another zone, or a shared flag, that excludes it holds. So the second of
        two world-layer flags of two zones is refused in either order, as a shared world refuses it, and a
        single-player save never holds what a shared world would refuse to import."""
        if any(flag in pair and all(self.excludes_hold(flag, x) for x in pair - {flag}) for pair in self.exclusive):
            return True
        world = self.rule_scope(flag) == "world"
        pairs = self.pack_pairs if world else self.player_pack_pairs       # the pairs of the pack of the flag's layer
        if not pairs:
            return False
        holds = self.world_key_holds if world else self.player_key_holds
        zid = self.zone_identity()[1] or ""
        keys = [("zone", zid, flag)]
        if zid and self.shared_owner.get(flag) == zid:
            keys.append(("shared", f"{zid}/{flag}"))
        return any(holds(other) for key in keys for other in pairs.get(key, ()))

    def player_key_holds(self, key: tuple) -> bool:
        """Whether a player-layer flag (`world_key`) holds for the player of this World: in a single-player game the one
        save holds every layer, so it is `world_key_holds`."""
        return self.world_key_holds(key)

    def world_key_holds(self, key: tuple) -> bool:
        """Whether a world-layer flag (`world_key`) holds here: a shared flag in the shared list, a world flag of this
        zone in its flags, one of another zone in what the save holds of that zone (`zone_flags`)."""
        if key[0] == "shared":
            return key[1] in self.shared_flags
        if key[1] == (self.zone_identity()[1] or ""):
            return key[2] in self.flags
        return key[2] in self.zone_flags.get(key[1], ())

    def join_pack(self, zones: dict) -> None:
        """Know the world-layer pairs of the whole pack this zone belongs to (`zones`: every zone of it by zone id, as
        `zones_of_pack` gives them; this zone among them), so a commit here also refuses a world flag that a pair
        another zone declares excludes (`blocked_by_exclusivity`). ValueError when this zone is not one of them, or
        one of them is of another world (`world_id`)."""
        zid = self.zone_identity()[1] or ""
        if zid not in zones:
            raise ValueError("this zone is not a zone of that pack")
        worlds = {}
        for key, zone in zones.items():
            other = self if key == zid else World(zone)
            if other.zone_identity()[0] != self.zone_identity()[0]:
                raise ValueError("a zone of that pack is of another world")
            worlds[key] = other
        self.pack_worlds = {key: other for key, other in worlds.items() if other is not self}
        self.pack_pairs = world_layer_pairs(worlds)
        self.player_pack_pairs = player_layer_pairs(worlds)
        self.ref_scopes = ref_scopes_of(worlds)
        self.elsewhere = tuple(zone.name for key, zone in zones.items() if key != zid)
        self.people = people_of(zones.values())
        self.pack_joined = True

    def absent_names(self) -> set[str]:
        """What the NPCs who do not appear yet are called, folded (`names_of`): the id, the name and the aliases of every one
        of this zone and of the pack, as far as this world knows it (`join_pack`), who waits for a flag."""
        return names_absent(self._everywhere())

    def gone_names(self) -> set[str]:
        """The same of those who have left (`Npc.until_flags`), here or in another zone of the pack (`names_gone`)."""
        return names_gone(self._everywhere())

    def _everywhere(self) -> list[tuple]:
        """The NPC cards of this zone and of the pack's others, as `names_absent` takes them, each by the flags of its zone."""
        zones = [(self.zone.npcs, self.ref_is_set, True)]
        for zid, other in self.pack_worlds.items():
            other = copy.copy(other)              # its flags are this look's; the rest is only read
            other.flags, other.shared_flags = set(self.zone_flags.get(zid, ())), self.shared_flags
            zones.append((other.zone.npcs, other.ref_is_set, False))
        return zones

    def reader(self) -> "Reader":
        """What this player may be told of now: the one judge of every text of an author's that is told at some times alone."""
        declared = {flag for quest in self.zone.quests for flag in quest.flags} | set(self.shared_declared)
        return Reader(self.absent_names(), self.gone_names(), self.ref_is_set, declared, self.is_during)

    def _not_told_of(self, flag: str) -> bool:
        """Whether nobody is told of any quest that declares `flag`: each of them waits yet or has ended (`quest_open`)."""
        quests = [quest for quest in self.zone.quests if flag in quest.flags]
        return bool(quests) and not any(quest_open(self, quest) for quest in quests)

    def rule_ok(self, flag: str, cast: set[str] | None = None) -> bool:
        """`cast` = NPC ids actually on stage. None = eligibility preview (offering the flag)."""
        return self._rule_ok(flag, cast, self._not_told_of)

    def can_set_later(self, flag: str, *, started=False) -> bool:
        """One catch-up step, possibly finishing a battle started before the foe left."""
        return flag in self.allowed_flags and flag not in self.flags and not self.blocked_by_exclusivity(flag) and self._rule_ok(
            flag, None, None, later=True, started=started)

    def _rule_ok(self, flag, cast, not_told_of, *, later=False, started=False) -> bool:
        rule = self.rules.get(flag, {})
        if flag in self.ending and all(map(self.quest_ended if later else self.quest_over, self.ending[flag])):
            return False
        if not asked_holds(rule.get("requires_flags"), rule.get("requires_any_flags"), self.may_hold if later else self.ref_is_set):
            return False
        if later:
            if flag in self.fought_for and not started and not any(foe.wins == flag and self._foe_flags(foe, later=True) for foe in self.foes.values()):
                ongoing = self.fighting()
                if ongoing is None or ongoing[1].wins != flag:
                    return False
            return all(self.may_appear(npc, later=later) for npc in rule.get("npc_present", ()))
        if flag in self.fought_for and flag != self.winning:
            return False                          # only the engine says that a fight was won
        if not self.written_trigger(flag) and not_told_of(flag):
            return False                          # nobody is told of the quest, and nothing says what would bring the flag about
        if any(self.excludes_hold(flag, f) for f in rule.get("excludes_flags", [])):
            return False
        phases = rule.get("phases", [])
        if phases and not ({p.id for p in self.active_phases()} & set(phases)):
            return False
        if (trade := self.flag_trades.get(flag)) is not None and not is_done(self, trade, self.bag) and why_not(self, trade, self.bag) is not None:
            return False                          # what is handed over with it the player does not have
        present = set(rule.get("npc_present", []))
        if present:
            if not present <= {n.id for n in speakable(self)}:
                return False
            if cast is not None and not present <= cast:
                return False
        return True

    @property
    def only_looked(self) -> bool:
        """Whether in the turn that is being played here the player only looks, and at nothing in particular: no flag can be
        established then (`theseed.session.looking`). It is that turn's, not the world's: who asks from elsewhere is told no."""
        return _LOOKING.get() is self

    @contextlib.contextmanager
    def looking(self, only: bool):
        """A turn, or the preview of one, on a line that only looks (`only`) or does not; what was before holds after it again."""
        before = _LOOKING.set(self if only else None)
        try:
            yield
        finally:
            _LOOKING.reset(before)

    def quest_ended(self, quest: Quest) -> bool:
        """Whether a flag that ends the quest holds (`Quest.until_flags`): no model is told of it any more, and none of
        its flags can be established."""
        return any(map(self.ref_is_set, quest.until_flags))

    def quest_over(self, quest: Quest) -> bool:
        """Whether a quest is not there now, neither told of nor to be done: it has ended (`quest_ended`), or the events while which
        alone it is there (`Quest.during`) are not on."""
        return self.quest_ended(quest) or bool(quest.during) and not self.is_during(quest.during)

    def settable_flags(self, *, later=False) -> set[str]:
        """With later, check possible prerequisites but ignore temporary gates such as the clock and inventory."""
        if self.only_looked and not later:
            return set()
        candidates = self.allowed_flags - self.flags
        untold = set() if later else {f for f in candidates if not self.written_trigger(f)}
        if untold:
            for quest in self.zone.quests:
                if not untold.isdisjoint(quest.flags) and quest_open(self, quest):
                    untold.difference_update(quest.flags)
        return {f for f in candidates if not self.blocked_by_exclusivity(f) and self._rule_ok(f, None, untold.__contains__, later=later)}

    REASON_TEXT = {"only_looked": "玩家只是看看四周", "established": "已成立", "one_per_turn": "每回合限一個", "undeclared": "未宣告",
                   "conditions": "條件不符", "cast": "需要的人物不在場", "owner_only": "只有 owner 區可以寫入"}

    def check_flags_detail(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[tuple[str, str]]]:
        """(accepted, [(exact proposed value, reason code)])."""
        accepted, rejected = [], []
        for flag in proposals:
            name = flag
            if not isinstance(flag, str):
                rejected.append((flag, "undeclared"))
                continue
            if self.only_looked:
                rejected.append((flag, "only_looked"))
                continue
            if "/" in flag:                          # a qualified reference: only its owner zone may write it
                _, _, base = flag.partition("/")
                if flag in self.shared_declared and self.shared_declared[flag] == self.zone_id:
                    name = base                     # the owner writes its shared flag through its own name
                elif base in self.shared_owner:
                    rejected.append((flag, "owner_only"))
                    continue
                else:
                    rejected.append((flag, "undeclared"))
                    continue
            elif name in self.shared_owner and self.shared_owner[name] != self.zone_id:
                rejected.append((flag, "owner_only"))
                continue
            if name in self.flags:
                rejected.append((flag, "established"))
            elif accepted:
                rejected.append((flag, "one_per_turn"))
            elif name not in self.allowed_flags:
                rejected.append((flag, "undeclared"))
            elif self.blocked_by_exclusivity(name) or not self.rule_ok(name, None):
                rejected.append((flag, "conditions"))
            elif not self.rule_ok(name, cast):
                rejected.append((flag, "cast"))
            else:
                accepted.append(name)
        return accepted, rejected

    def check_flags(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[str]]:
        accepted, rejected = self.check_flags_detail(proposals, cast)
        return accepted, [f"{f}（{self.REASON_TEXT[r]}）" for f, r in rejected]

    def commit_flags(self, proposals: list[str], cast: set[str], trade: str | None = None) -> tuple[list[str], list[str]]:
        """Commit requires a concrete cast (NPC ids on stage this turn). `trade`: the trade the turn made; it, or the one a flag brings,
        is done with the flags or nothing is (`dealt`)."""
        self.settle()                             # (a flag counts in the event that was on before it)
        accepted, rejected = self.check_flags(proposals, set(cast))
        self.dealt, why = settle_trade(self, trade, accepted, set(cast))
        if why is not None:
            return [], [*rejected, why]
        self._keep_bag()
        self.finishes, self.brought = self.finished_now(accepted), {flag: self.trigger_of(flag) for flag in accepted}
        self.flags.update(accepted)
        for f in accepted:                       # the owner writes the flag into both its snapshot and the shared list
            if self._owns(f):
                self.shared_flags.add(f"{self.zone_id}/{f}")
        if accepted and self.events:
            self.counted = count_flags(self, accepted, self.counted)
            self._run_events(self.minute)
        return accepted, rejected

    def _keep_bag(self) -> None:
        """The bag, and the shelves, as the turn that commits leaves them: what was dealt, and what was made up is told in it."""
        if self.dealt is not None:
            self._bag, self.stock = self.dealt.bag, self.dealt.stock
        if self.zone.items is not None:
            self._bag = told_of(self.bag)

    def _owns(self, flag: str) -> bool:
        """Whether this zone is the owner of the shared flag `flag` (a zone that states no zone id owns none: a flag
        that is not shared has no owner, and None is not one)."""
        return self.zone_id is not None and self.shared_owner.get(flag) == self.zone_id


# --------------------------------------------------------------------------- the world layer of a pack

def world_key(zid: str, ref: str) -> tuple:
    """Where a world-layer flag reference of zone `zid` holds: `("shared", "<owner>/<flag>")` for a shared flag (the
    shared list), `("zone", zid, flag)` for a world flag of the zone (its own flags)."""
    return ("shared", ref) if "/" in ref else ("zone", zid, ref)


def ref_scopes_of(worlds: dict) -> dict[str, str]:
    """The scope of every shared flag of a pack as `<owner>/<flag>` -> "player" or "world": the owner zone's rule
    (`World.rule_scope`), "player" when it says none (RFC-0002 §2.2). `worlds` maps each zone id to its World."""
    out: dict[str, str] = {}
    for zid, world in worlds.items():
        for flag, owner in world.shared_owner.items():
            if owner == zid:
                out[f"{zid}/{flag}"] = world.rule_scope(flag)
    return out


def world_layer_pairs(worlds: dict) -> dict:
    """Every exclusive pair of a pack whose two flags are both of the world layer (a `scope: world` flag of the zone
    that declares the pair, its own shared flag when its rule says `scope: world`, or a `<owner>/<flag>` reference to a
    shared flag whose owner's rule says `scope: world`), whichever zone declares it, as `{key: {the keys it excludes}}`
    (`world_key`); `worlds` maps each zone id to its World. The world layer is one layer across zones: a single-player
    World (`World.join_pack`) and a shared world check it whole on every commit, and a shared world on `open` and
    `import_save`."""
    return _layer_pairs(worlds, "world")


def player_layer_pairs(worlds: dict) -> dict:
    """Every exclusive pair of a pack whose two flags are both of the player layer (`scope: player`, the default; a
    reference by its owner's scope), whichever zone declares it, keyed as `world_layer_pairs`: one player's layer is one
    layer across zones too (RFC-0003 §2.5), so a single-player World and each player of a shared world refuse the second
    of the two in either order."""
    return _layer_pairs(worlds, "player")


def _layer_pairs(worlds: dict, layer: str) -> dict:
    """The exclusive pairs of a pack whose two ends are both of `layer` ("world" or "player"), keyed by `world_key`."""
    partners: dict[tuple, set] = {}
    scopes = ref_scopes_of(worlds)
    for zid, world in worlds.items():
        for pair in world.exclusive:
            refs = sorted(pair)
            if len(refs) != 2 or not all((scopes.get(ref, "player") if "/" in ref else world.rule_scope(ref)) == layer
                                         for ref in refs):
                continue
            a, b = (world_key(zid, ref) for ref in refs)
            partners.setdefault(a, set()).add(b)
            partners.setdefault(b, set()).add(a)
    return partners


# --------------------------------------------------------------------------- NPC logic

def routine_now(npc: Npc, phases: list[Phase]) -> str | None:
    routine = npc.persona["daily_routine"]
    for p in phases:
        if p.id in routine:
            return routine[p.id]
    return None


def people_of(zones) -> tuple[str, ...]:
    """The names, ids and aliases of every NPC of some zones."""
    return tuple(dict.fromkeys(name for zone in zones for n in zone.npcs for name in (n.name, n.id, *n.aliases)))


def npc_gates(npc: Npc, world: World, *, later=False) -> list[str]:
    """Why an NPC may not appear: the `appears_when` flags that do not hold, each judged by `ref_is_set` (a bare name a
    flag of this zone; `<zone_id>/<flag>` a shared flag, in a shared world in the layer of its scope: RFC-0002 §2.3), those one of which
    has to while none does (`Npc.requires_any_flags`), and those that end it and hold (`Npc.until_flags`)."""
    holds = world.may_hold if later else world.ref_is_set
    missing = [f for f in npc.requires_flags or [] if not holds(f)]
    ended = [f for f in npc.until_flags if world.ref_is_set(f)]
    none_of = () if asked_holds((), npc.requires_any_flags, holds) else npc.requires_any_flags
    return ([f"appears_when 未滿足（缺 {', '.join(missing)}）"] if missing else []) \
        + ([f"appears_when 未滿足（{', '.join(none_of)} 要有一個成立）"] if none_of else []) \
        + ([f"appears_when 已結束（{', '.join(ended)} 已成立）"] if ended else [])


@dataclasses.dataclass(frozen=True)
class Reader:
    """Somebody who may be told what an author wrote for some time alone, and whether it is that time: one player at one moment
    (`World.reader`; the play service's, for an opening card), or everybody at once (`SharedWorld.everybody`), for whom nothing counts that
    is only somebody's. What comes with an event, a quest's title in what is published, what is still to be seen after it, a line that is
    announced: whoever tells any of these asks here first.

    `absent` is what the NPCs are called who do not appear yet, `gone` those who have left (folded: `names_of`); `holds(flag)` and
    `during(events or stages)` say what is so for the reader, `declared` which prerequisites of a quest are flags."""

    absent: set | frozenset
    gone: set | frozenset
    holds: Callable
    declared: frozenset
    during: Callable

    def quest(self, quest, title: str | None = None, *, ended: bool = False) -> bool:
        """Whether a quest is told of: it has begun, no flag that ends it holds (unless `ended`: what is told is that something of it came
        about), the events while which alone it is there are on, and what it is called (`title`, else its own) names nobody who does not
        appear yet. (Who has left was there: the title of a quest may go on naming them.)"""
        return (ended or not any(map(self.holds, quest.until_flags))) and (not quest.during or self.during(quest.during)) \
            and begun_by(quest, self.holds, self.declared) and not tells_of(self.absent, quest.title if title is None else title)

    def line(self, text: str, about=()) -> bool:
        """Whether a line may be told: it names nobody who does not appear yet, nor who has left, but for `about`, the names of whom it is
        of."""
        if not self.absent and not self.gone:
            return True
        hidden = (self.absent | self.gone).difference(about)
        exact = getattr(self.absent, "exact", set()) | getattr(self.gone, "exact", set())
        return not tells_of(_NameSet(hidden, among=exact), text)


def line_mark(line: str) -> str:
    """What tells one line of an author's from another in a save: a part of its digest, never a word of it."""
    return hashlib.sha256(line.encode("utf-8")).hexdigest()[:16]


def quest_begun(world: World, quest) -> bool:
    """Whether what a quest waits for holds, as the opening card of the play API judges it: every one of its `prerequisites`
    that is a flag of the zone or a shared one, and, for one of its own flags at least, what that needs of other quests.
    Any other prerequisite is words for the reader."""
    declared = {flag for q in world.zone.quests for flag in q.flags} | set(world.shared_declared)
    return begun_by(quest, world.ref_is_set, declared)


def begun_by(quest, holds, declared) -> bool:
    """`quest_begun`, for a player for whom `holds(flag)` says what holds; `declared` are the flags a quest of the zone may name."""
    written = quest.meta.get("prerequisites")
    if any(isinstance(p, str) and p in declared and not holds(p) for p in (written if isinstance(written, list) else [])):
        return False
    rules = [rule if isinstance(rule, dict) else {} for rule in quest.rules.values()]
    return not rules or any(asked_holds(rule.get("requires_flags"), rule.get("requires_any_flags"), lambda ref: ref in quest.flags or holds(ref))
                            for rule in rules)


def quest_waits(world: World, quest) -> bool:
    """Whether a quest is not to be told of yet: it is not begun (`quest_begun`), or its title names an NPC, of any zone of the
    pack, who does not appear yet to this player (`World.absent_names`; a Latin name as a word: `name_in`). (`Reader.quest`, but for
    whether it is over.)"""
    return not quest_begun(world, quest) or tells_of(world.absent_names(), quest.title)


def quest_open(world: World, quest) -> bool:
    """Whether a quest is told of now: it does not wait (`quest_waits`) and is not over (`World.quest_over`). What
    a model is told of quests, what may be set of a flag without a trigger, and that again at the commit, all go by this."""
    return world.reader().quest(quest)


def names_absent(zones) -> set[str]:
    """What the NPCs who do not appear yet are called (`names_of`): of `zones`, each (its NPC cards, whether a flag as they name it
    holds, whether it is the zone it is asked for), every one whose card still waits for flags (`Npc.begins`); but no name of somebody who is
    in the zone it is asked for, for there they are known, whatever a card of theirs in another zone waits for. The one judge of it:
    for a game of one, a shared world and the play API. (Who has left was there: a quest of theirs goes on until it ends itself.)"""
    absent, there = set(), set()
    for npcs, holds, here in zones:
        for npc in npcs:
            if not npc.begins(holds):
                absent.update(names_of(npc))
            elif here:
                there.update(names_of(npc))
    return _NameSet(absent - there, among=there)


def names_gone(zones) -> set[str]:
    """What the NPCs who have left (`Npc.until_flags`) are called, of `zones` as `names_absent` takes them: who left the zone it is asked for
    is gone for it, and who left another one is while they are in none; but no name of somebody who is there."""
    left, left_here, there, there_here = set(), set(), set(), set()
    for npcs, holds, here in zones:
        for npc in npcs:
            if any(map(holds, npc.until_flags)):
                (left_here if here else left).update(names_of(npc))
            elif npc.begins(holds):
                (there_here if here else there).update(names_of(npc))
    return _NameSet((left - there | left_here) - there_here, among=there_here)


def period_now(npc: Npc, world: World):
    """The period of an NPC's card that holds (`Npc.periods`), each flag judged by `ref_is_set`: the last whose flags all do, or None."""
    return next((p for p in reversed(npc.periods) if all(map(world.ref_is_set, p.when_flags))), None)


def card_now(npc: Npc, world: World) -> Npc:
    """An NPC's card as it is now: the one of the period that holds, whole, or the card itself. What anybody is told of an NPC is of
    this one alone, so no model has two times of a life before it. What only this time says and the player may not be told now
    (`World.reader`: it names somebody who is not there) stays as the card itself has it, and of a list that line is left out."""
    period = period_now(npc, world)
    if period is None:
        return npc
    card, reader, called = period.card, world.reader(), names_of(npc)

    def told(new, old):
        if isinstance(new, str):
            return new if new == old or reader.line(new, about=called) else old if isinstance(old, str) else None
        if isinstance(new, list):
            was = old if isinstance(old, list) else []
            return [line for line in new if line in was or told(line, None) is not None]
        if isinstance(new, dict):
            was = old if isinstance(old, dict) else {}
            return {key: kept for key, some in new.items() if (kept := told(some, was.get(key))) is not None}
        return new
    return dataclasses.replace(card, role=told(card.role, npc.role), persona=told(card.persona, npc.persona))


def persona_now(npc: Npc, world: World) -> Persona | None:
    """The persona an NPC has now: the one of the period that holds where it has one that names nobody who is not there for the player,
    else their other."""
    period = period_now(npc, world)
    later = world.period_personas.get((npc.id, period.id)) if period is not None else None
    return later if later is not None and world.reader().line(later.body, about=names_of(npc)) else world.personas.get(npc.id)


def speakable(world: World) -> list[Npc]:
    """The NPCs who may appear now, each by the card of now (`card_now`)."""
    return [card_now(n, world) for n in world.npcs if not npc_gates(n, world)]


def canonical_speaker(world: World, name: str) -> Npc | None:
    return world.identity.get(name)


# --------------------------------------------------------------------------- places

def opening_paragraph(body: str) -> str:
    """The opening of a zone as its README gives it (`theseed.pack.places.opening`), "" when there is none. The one rule of
    what players are shown (`/me.opening`: `opening_text`), of what a model is told of it and of the names it makes known
    (`offered_choices`)."""
    return opening(body)[0]


#: the most of a zone's opening a player is shown, in characters
OPENING_CHARS = 600


def opening_text(body: str, limit: int) -> str:
    """The opening of a zone as players read it: the text of `opening_paragraph` without what marks it up, at most `limit` characters;
    "" when a README has none, for any other paragraph may be the author's to the author."""
    text = "".join(ch for ch in opening_as_read(body).strip() if ch.isprintable())
    return text if len(text) <= limit else text[:limit - 1] + "…"


#: words for a place that is there only when an author wrote of it: what is hidden, below or locked away. Not a cave or a
#: harbour, which an author may have called by another word: those are for the rules alone (23)
_PLACE_WORDS = re.compile("[暗密]門|[暗密]道|密室|地[窖窟]|[酒油冰]窖|窖口|地下(?:室|道|通道)|藏寶[室庫]|寶庫|祕密(?:房間|通道)")
_SIMPLIFIED = str.maketrans("门宝库秘", "門寶庫祕")


def unwritten_places(said: str, written: str, turns=()) -> list[str]:
    """The words for a place in a player's line that nothing `written` for the turn holds (what the request says, the texts
    of the zone's places), nor the `turns` before, each (the player's line, what was told): there only where the text spoke
    of it before the player did, for 「你沒有看到地窖」 is no cellar. At most MAX_RELATED_PLACES. By a list of words
    (_PLACE_WORDS), so a place that is not in it is left to the rules; one that is in it and was meant otherwise costs
    nothing: it is only not to be there."""
    line, known = _plain(said).translate(_SIMPLIFIED), _plain(written).translate(_SIMPLIFIED)
    words = [word for word in dict.fromkeys(m[0] for m in _PLACE_WORDS.finditer(line)) if word not in known]
    by_player: set[str] = set()
    for asked, told in turns if words else ():
        asked, told = _plain(asked).translate(_SIMPLIFIED), _plain(told).translate(_SIMPLIFIED)
        by_player |= {word for word in words if word in asked}
        words = [word for word in words if word in by_player or word not in told]
    return words[:MAX_RELATED_PLACES]


#: how many places a request describes
MAX_RELATED_PLACES = 3
#: what the end of a place's name says of no place in particular: `野外區域` is not what 「這個區域」 means
GENERAL_ENDS = frozenset(("區域 地區 地方 地點 地帶 一帶 附近 周圍 範圍 外圍 內部 中心 門口 入口 出口 裡面 外面 前面 後面 上面 下面 旁邊 對面 "
                          "深處 盡頭 角落 樓層 樓上 樓下 一樓 二樓 三樓").split())
#: two characters that are a word of their own, and mean no place by the second: 「在場的人」, 「回家」, 「令牌」
SET_PHRASES = frozenset(("在場 上場 下場 到場 進場 出場 現場 當場 到底 回家 在家 上樓 下樓 上台 下台 上山 下山 上課 下課 上船 下船 "
                         "森林 醫院 學院 法院 戲院 令牌 盾牌 打牌 洗牌 出牌 紙牌 身子 日子 樣子 孩子 妻子 房子").split())
#: characters at the end of a place's name that end too many other words (「在地上」, 「進門」, 「路上」) to mean the place alone
_COMMON_CORES = "區點處所地邊口門路道面頭上下裡外"
#: the same character written another way
_VARIANTS = str.maketrans("臺檯裏峯牀羣巖舘滙綫麪", "台台裡峰床群岩館匯線麵")
#: what a noun's own character may be followed by where the word ends with it: 「木牌看看」 names a 牌, 「牌價」 does not
_WORD_ENDS = r"(?=$|[^\w]|[_的上下裡里內外前後旁邊那這是有在和跟與還或了嗎呢吧啊看瞧去走說寫問])"
#: a word that points at one thing, before it (up to four characters of what kind it is between them)
_ONE_THING = r"[這那哪一某每][座塊間家條棵口面片個處道扇棟張根堵尊匹艘輛](?:[^\W\d_]){0,4}?"
_THERE = r"[去到回往進在向看過下上](?:[那這])?"          # ... or that the player goes there, or is, or looks at it
_AT_FIRST = r"(?:(?<![\w])(?=.[裡里上邊旁]))"            # ... or the line, or a part of it, begins with it: 「井裡有什麼」
#: where the text of a place is taken apart into the things it speaks of
_APART = re.compile(r"[^\w]+|[的了是在有和與及或到從由被把都也就]")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().translate(_VARIANTS)


def _common_run(name: str, said: str) -> str:
    """The longest run of characters of `name` that `said` holds too, the first of the longest."""
    best, i = "", 0
    while i + len(best) < len(name):              # only a longer one than the best so far is looked for
        while i + len(best) < len(name) and name[i:i + len(best) + 1] in said:
            best = name[i:i + len(best) + 1]
        i += 1
    return best


@functools.lru_cache(maxsize=512)
def _one_character(core: str, bare: bool) -> re.Pattern:
    """How a line means a place by the one character that says what it is (`_parts`); `bare`: of a name that is that
    character and a 子 or 兒."""
    core = re.escape(core)
    return re.compile(rf"[^\W\d_]?{core}{_WORD_ENDS}" if bare else
                      rf"{core}[子兒]|(?:{_ONE_THING}|{_THERE}|{_AT_FIRST}){core}{_WORD_ENDS}")


def _found(part: str, said: str, most: int = 3):
    """Where `said` holds `part`, the first `most` times (a line may say one thing a thousand times)."""
    at = said.find(part)
    while at >= 0 and most > 0:
        yield at, at + len(part)
        at, most = said.find(part, at + 1), most - 1


def _parts(name: str, said: str, *, one: bool = True):
    """Where a line means a place without its whole name, as (start, end), the surest first. By the letters alone, so an
    author can tell beforehand. Of a name in Latin letters, its last word. Of any other: three characters in a row, or the
    last two (what kind of place it is: `草原` of `蘆花草原`), neither across a 的 nor said of any place (GENERAL_ENDS); and,
    with `one`, the one character that says what it is, its last without a 子 or 兒, where a word ends with it: said with
    子 or 兒 (`牌子` for `木牌`), of a name that has one (「木牌」 for `牌子`), pointed at (「那座橋」 for `舊石橋`), gone to
    (「去田裡」 for `菜田`) or first in the line (「井裡」), but in no word of its own (SET_PHRASES). It is the letters that
    agree, not the sense, which is why a request says which they were."""
    if re.search("[a-z]", name):
        last = re.findall(r"[a-z0-9']+", name)[-1]
        if len(last) >= 3:
            yield from (m.span() for m in itertools.islice(re.finditer(rf"\b{re.escape(last)}\b", said), 3))
        return
    pieces = [piece for piece in name.split("的") if piece] or [name]
    for run in {_common_run(piece, said): None for piece in pieces}:
        if len(run) >= 3 and run[1:] not in GENERAL_ENDS:
            yield from _found(run, said)
    end = pieces[-1][-2:]
    if len(name) > 2 and len(end) == 2 and end not in GENERAL_ENDS and end not in SET_PHRASES:
        yield from _found(end, said)
    bare = len(name) == 2 and name[-1] in "子兒"
    core = name[0] if bare else name[-1]
    if not one or core not in said or not core.isalpha() or core.isascii() or core in _COMMON_CORES \
            or len(end) == 2 and end in GENERAL_ENDS:
        return
    for m in itertools.islice(_one_character(core, bare).finditer(said), 3):
        if m[0][-2:] not in SET_PHRASES:
            at = m.start() + m[0].rindex(core)
            yield max(m.start(), at - bare), min(m.end(), at + 1 + (m[0][-1] in "子兒" and not bare))


#: words that are in the text of many a place and in many a line, and mean no place in either
_COMMON_WORDS = re.compile("玩家|你|我|他|她|它|自己|大家|有人|別人|左[邊側右]|右[邊側]|兩[邊側]|[前後裡外上下]面|[東西南北]邊|旁邊|中間|這[裡邊個些]|那[裡邊個些]|哪[裡邊個些]|"
                           "今[天晚]|明天|昨[天晚]|現在|早上|晚上|白天|夜裡|時候|有時|平常|東西|事情|地方|什麼|怎麼|可以|不能|沒有|所有|其他|附近|四周|走[進出上下過來去到]|[進出回過上下起][來去]|[看聽找遇]得?[見到]|坐[下在]|一起|一樣|一[些點個]|不同")
#: where a line says it goes, or asks where something is: the words of a place's text are looked for there alone when they
#: are but two characters, for two characters agree by chance
_GOING = re.compile(r"[去到回往進找逛看](?:[那這][座塊間家條棵口面片個處道扇棟張尊艘]?)?(?=(?P<there>[^\W_]{2,12}))")
_WHERE = re.compile(r"(?P<there>[^\W_]{2,12}?)(?:在哪|怎麼走|怎麼去)")


#: an amount or a price in words: `一百元`, `三十萬`, `五百枚銀幣`
_AMOUNT = re.compile("[零〇一二兩三四五六七八九十百千萬億半幾數]+[多餘]?[枚元塊文兩錢個張瓶份次天夜人名位隻條把步里尺斤]?(?:[金銀銅]?[幣錢]|[金銀銅])?")
#: ... with what is counted out: `十枚銅板`, `十個麵包` (not `七夜橋`, `百步石階`; and `五文宮廣場` has too much after it for one)
_COUNTED = re.compile("(?<![零〇一二兩三四五六七八九十百千萬億半幾數])[零〇一二兩三四五六七八九十百千萬億半幾數]+[多餘]?(?:[枚元塊文個張瓶份隻條把]|[金銀銅]?[幣錢])")


def _mean_something(words: str) -> bool:
    return not (re.search("[0-9a-z]", words) or words in GENERAL_ENDS or words in SET_PHRASES or _COMMON_WORDS.search(words)
                or _AMOUNT.fullmatch(words) or (m := _COUNTED.search(words)) and len(words) - len(m[0]) < 3)


def _things(text: str) -> list[str]:
    """What the text of a place speaks of, as runs of two characters and more without a mark or a small word between them:
    `傳送門廣場、工匠工坊` are two."""
    return [thing[:40] for thing in dict.fromkeys(_APART.split(text)) if len(thing) > 1]


def _spoken_of(thing: str, line: str, going: list[tuple[str, int]], asked: list[tuple[str, int]]):
    """Where a line speaks of a thing in the text of a place, as (start, end), once: three characters in a row that both have,
    anywhere; two where the line says it goes or asks where (_GOING, _WHERE), when they are all of the thing or its last two
    (`酒館` of `冒險者酒館`). Never words that mean nothing in particular (_COMMON_WORDS), nor a price, a number or a word in
    Latin letters (`100 Gold`)."""
    run = _common_run(thing, line)
    if len(run) > 2:
        at = line.find(run)
        if any(m.start() < at <= m.end() for m in _COUNTED.finditer(line)):
            return                                # what is left of an amount, or of a name that begins like one, is no name
        if _mean_something(run):
            yield at, at + len(run)
            return
    end = thing[-2:]
    if len(thing) > 12 or not _mean_something(end) or not _mean_something(thing):
        return
    for there, at in going:
        if there.startswith(end):
            yield at, at + 2
            return
    for there, at in asked:
        if there.endswith(end):
            yield at + len(there) - 2, at + len(there)
            return


def places_named(places: dict[str, str], said: str, recent: str = "", people=()) -> list[tuple[str, str]]:
    """The places a turn is about, at most MAX_RELATED_PLACES, in the order the author wrote them, each as (its name, the
    player's words that agreed with a part of it, "" when it is named whole): those the player's line `said` names whole,
    longest first, then those it means by a part (`_parts`), then those the text `recent` names whole, one of which has
    its place kept from the parts. What the line says beside those names is looked for in the text of the other places
    (`_spoken_of`): what an author wrote of is there, though it is no place of the list. The names of `people` count for
    nothing in a text, whoever they are, so a request says no more of one who does not appear yet than of a name nobody
    has. Of two places that the same words may mean
    the one of whose name more is said is taken (`鐵匠鋪後院`, not `鐵匠鋪`, where the line holds both; `西邊草原` for 「西邊的
    草原」); two that are meant equally are both given, for their texts tell them apart. Full and half width, case and the
    other way to write a character (臺, 台) are one."""
    line, late = _plain(said), _plain(recent)
    folded = {name: _plain(name) for name in places}

    def best(entries) -> dict[str, str]:
        """The places of the entries (what they rank by, name, start, end), each once, by the words it is meant by best."""
        out: dict[str, str] = {}
        taken: list[tuple] = []
        for rank, _, name, start, end in sorted(entries):
            if name in out or any(start < e and s < end and other != rank for other, s, e in taken):
                continue                          # these words said another place better: by other words it may be meant yet
            taken.append((rank, start, end))
            out[name] = "" if rank[0] == 0 else line[start:end]
            if len(out) == MAX_RELATED_PLACES:
                break
        return out
    entries = []
    for order, (name, own) in enumerate(folded.items()):
        latin = re.search("[a-z]", own)
        whole = [m.span() for m in re.finditer(rf"\b{re.escape(own)}\b", line)] if latin else list(_found(own, line, 8))
        entries += [((0, -len(own), 0), order, name, *span) for span in whole]
        if not whole:
            entries += [((1, start - end, -len(set(own) & set(line))), order, name, start, end)
                        for start, end in _parts(own, line)]
    out = best(entries)
    now = [name for name, own in folded.items() if own in late and name not in out]
    if now and len(out) == MAX_RELATED_PLACES and list(out.values())[-1]:
        del out[list(out)[-1]]
    room = MAX_RELATED_PLACES - len(out) - bool(now)
    if room > 0 and line.strip():
        rest = line                               # what the names have said already, set aside
        for word in {called or folded[name] for name, called in out.items()}:
            rest = rest.replace(word, "\n" * len(word))
        going = [(m["there"], m.start("there")) for m in itertools.islice(_GOING.finditer(rest), 8)]
        asked = [(m["there"], m.start("there")) for m in itertools.islice(_WHERE.finditer(rest), 8)]
        nobody = re.compile("|".join(re.escape(_plain(name)) for name in sorted(people, key=len, reverse=True) if name) or r"(?!)")
        spoken = best(((2, start - end, 0), order, name, start, end) for order, (name, text) in enumerate(places.items())
                      if name not in out for thing in _things(nobody.sub("，", _plain(text)))
                      for start, end in _spoken_of(thing, rest, going, asked))
        out.update(list(spoken.items())[:room])
        now = [name for name in now if name not in out]
    out.update((name, "") for name in now[:MAX_RELATED_PLACES - len(out)])
    return [(name, out[name]) for name in places if name in out]


_DIGITS = {ch: n for n, ch in enumerate("零一二三四五六七八九")} | {"〇": 0, "兩": 2, "两": 2}
_ORDINAL = r"第([0-9]{1,4}|[零〇一二兩两三四五六七八九十百]{1,7})([層层區区])"
#: a zone by its number, where a line says it goes there or asks of it (`我要去第 2 層`, `第二層怎麼走`): not the second
#: shelf (`書架第二層`, `第二層的抽屜`), nor a floor of a house (`旅館的第二層`, `第二層樓`, `爬上第二層`)
_ORDINAL_SAID = re.compile(rf"(?:(?<![^\W_])|(?<=[去到回往向從在問於是和跟])|(?<=(?<![爬放搬擺踏跳掛疊蓋走])[上下])){_ORDINAL}(?![樓楼]|的?(?:抽屜|抽屉|架|櫃|柜|格|書|书|房|箱|床|窗|台階|台阶|階|阶))")


def _number(text: str) -> int:
    """A number as a zone's name or a player writes it: `045`, `四十五`, `一百零二`, `二一`."""
    if text.isdecimal():
        return int(text)
    if not set(text) & set("十百"):
        return int("".join(str(_DIGITS[ch]) for ch in text))
    total, digit = 0, None
    for ch in text:
        if ch in "十百":
            total += (1 if digit is None else digit) * (10 if ch == "十" else 100)
            digit = 0
        else:
            digit = _DIGITS[ch]
    return total + (digit or 0)


def _ordinals(text: str, pattern=re.compile(_ORDINAL)) -> dict[tuple[str, int], str]:
    """(層 or 區, the number) -> the words, of every `第 N 層` / `第 N 區` of a text without its spaces."""
    return {("層" if m[2] in "層层" else "區", _number(m[1])): m[0] for m in pattern.finditer(text)}


#: where a line goes, at its end or before a mark: what may be half of a zone's name (`我要回渡口鎮`)
_GOING_THERE = re.compile(r"(?:回到|回去|去到|前往|[去回到往])(?P<there>[^\W_]{2,20})(?=$|[^\w])")


def zones_meant(names, here: str, said: str, places=(), text: str = "") -> list[str]:
    """Which other zones a player's line names, as the player wrote them: `names` are what those are called, `here` what
    this one is, `places` the names of its places and `text` its README. A zone is named by its whole name, by its whole name
    after its number (`松林與石橋` of `第 33 層：松林與石橋`), with or without what it has in brackets at its end, or by its
    number (`第33層`, `第三十三層`: spaces and leading zeros count for nothing). By one of the names it is made of (`石橋`) only
    where the line goes there and says no more, never by a piece anywhere, which may be anything (`70`, `竹林`). None that
    is a name of this zone or in one of a place here, nor a name that is written of here: what is here is not elsewhere."""
    line, own, local = (re.sub(r"\s+", "", _plain(some)) for some in (said, "\n".join((here, *places)), text))
    asked, mine, found = _ordinals(line, _ORDINAL_SAID), _ordinals(own), []
    bound = {m["there"] for m in itertools.islice(_GOING_THERE.finditer(line), 4)}

    def elsewhere(part: str) -> bool:
        return len(part) > 1 and part not in GENERAL_ENDS and part not in own and part not in local \
            and not part.isdecimal() and not re.fullmatch(_ORDINAL, part)
    for name in names:
        plain = _plain(name)
        whole = re.sub(r"\s+", "", plain)
        found += [asked[number] for number in _ordinals(whole) if number in asked and number not in mine]
        titled = re.sub(rf"^{_ORDINAL}[^\w]*", "", whole)
        bare = re.sub(r"\([^()]*\)$", "", titled)
        for part in filter(elsewhere, dict.fromkeys((whole, titled, bare))):
            if part.isascii():
                # Recover the spaces of this part, not the floor number or the bracketed suffix.
                letters = [i for i, ch in enumerate(plain) if not ch.isspace()]
                start = 0 if part == whole else len(whole) - len(titled)
                part = plain[letters[start]:letters[start + len(part) - 1] + 1]
                if re.search(rf"\b{re.escape(part)}\b", _plain(said)):
                    found.append(part)
            elif part in line:
                found.append(part)
        found += [half for half in re.split(r"[^\w]+|[與及]", bare) if half in bound and not half.isascii() and elsewhere(half)]
    found = list(dict.fromkeys(found))
    return [part for part in found if not any(part != other and part in other for other in found)][:MAX_RELATED_PLACES]
