"""An event of a zone, as its author writes it (`<zone>/events/*.yaml`): stages one after another, each with an end by the clock,
what can be seen of it, and what it lays over the zone while it lasts.

An event only ever goes forward: each stage leads to one after it, or to the end, when its minutes are up at the latest. So whatever
players do, and with nobody there, it is over after a number of minutes the validation knows (`longest`).
"""

from __future__ import annotations

from pathlib import Path

import yaml

from theseed.core.errors import BudgetSpent
from theseed.core.ids import NAME_RE
from theseed.core.limits import Meter
from theseed.core.text import _short, _show, names_of, reject_format_characters, tells_of
from theseed.core.types import Acting, Count, Outing, Phase, RoutineLine, Sign, Stage, Starts, WorldEvent
from theseed.fs.access import lexists_beneath, scan_beneath

from .fields import _flag_ref_list, _is_bool, _is_int, _name_list, _unknown
from .living import NAME_CHARS, SAY_CHARS, is_ours, line_rule, one_line

EVENTS_DIR = "events"
EVENT_SCHEMA = "the-seed/world-event/v1"
#: a file of the directory that does not say this at its beginning is not one of these: it is not read
EVENT_MARK = "the-seed/world-event/"
MAX_EVENTS, MAX_STAGES, MAX_SIGNS, MAX_COUNTS, MAX_TRACES, MAX_KNOWS = 32, 12, 8, 8, 3, 4
MAX_GOAL = 1000
#: the longest an event may last, whichever way it goes: fourteen days of the engine's own clock
MAX_EVENT_MINUTES = 14 * 24 * 60
#: how long after the last event of the world the next one may begin by itself, where it does not say
REST_MINUTES = 14 * 24 * 60
#: the least an event that comes again rests: how many of them a long move of the clock goes through is bounded by it
MIN_REST = 24 * 60
TITLE_CHARS, ANNOUNCE_CHARS = 80, 200
#: where a stage goes that goes nowhere
END = "end"
#: how the play service quotes the title of a quest in what it publishes: no line of an author's may pass for that
QUOTES_A_TITLE = "：「"


class _Reader:
    """Reads one file: `errors` are said with `where` before them; `named` is what an `at` may be, by the name it is written with."""

    def __init__(self, where: str, errors: list[str], named: dict[str, str], zone: dict):
        self.where, self.errors, self.named, self.zone = where, errors, named, zone

    def say(self, message: str) -> None:
        self.errors.append(f"{self.where}: {message}")

    def spot(self, item: dict, at: str) -> str:
        """The place an entry is at, "" when it says none."""
        spot = item.get("at")
        if spot is None:
            return ""
        if not isinstance(spot, str) or spot not in self.named:
            self.say(f"{at}: at: {_show(spot)} is neither a place of this zone's README nor a name of the routine's `places`")
            return ""
        return self.named[spot]

    def line(self, item: dict, key: str, at: str, limit: int = SAY_CHARS) -> str:
        if not one_line(item.get(key), limit):
            self.say(f"{at}: {key} {line_rule(limit)}")
            return ""
        return item[key].strip()

    def signs(self, items, at: str, most: int, least: int = 0) -> tuple[Sign, ...]:
        if not isinstance(items, list) or not least <= len(items) <= most:
            self.say(f"{at} must be a list of {least} to {most} of {{at: a place, say: what is seen there}}")
            return ()
        out = []
        for i, item in enumerate(items):
            w = f"{at}[{i}]"
            if not isinstance(item, dict):
                self.say(f"{w}: must be a mapping")
                continue
            _unknown(item, {"at", "say"}, f"{self.where}: {w}", self.errors)
            out.append(Sign(self.spot(item, w), self.line(item, "say", w)))
        return tuple(out)


def event_files(folder: Path, root, limits) -> tuple[list[Path], list[str]]:
    """(the files of `events/` that say they are the engine's, the warnings). The directory may be somebody else's, and so may any file
    of it: they are looked at by a budget of their own (`limits`), and nothing about them is an error."""
    rel = root.parts(folder)
    if not lexists_beneath(root, rel):
        return [], []
    try:
        entries = scan_beneath(root, rel, Meter(limits) if limits is not None else None)
    except (OSError, BudgetSpent) as failure:
        return [], [f"{EVENTS_DIR}/: nothing of it is read: it is no directory of the pack that can be listed ({_short(failure)})"]
    ours, others = [], []
    for name, _ in entries:
        path = folder / name
        if path.suffix == ".yaml":
            (ours if is_ours(path, root, EVENT_MARK) else others).append(path)
    if not others:
        return ours, []
    some = ", ".join(_show(path.name) for path in others[:3]) + (f" and {len(others) - 3} more" if len(others) > 3 else "")
    return ours, [f'{EVENTS_DIR}/: {some}: not read, for it does not say schema: "{EVENT_SCHEMA}" at its beginning']


def parse_event(path: Path, errors: list[str], root, session, phases: list[Phase], named: dict[str, str], zone: dict) -> WorldEvent | None:
    """The event of one file (`event_files`), None when it has errors. `named` is what an `at` may be; `zone` holds what the event may speak of: `routine`
    (group id -> its name), `npcs`, `bells` and `weathers` (ids)."""
    from .loader import read_text                 # (which reads this module)
    where = f"{EVENTS_DIR}/{path.name}"
    text = read_text(path, where, errors, root=root, meter=session.meter)
    if text is None:
        return None
    reject_format_characters(text, where, errors)
    try:
        data = session.yaml(text, refuse_escaped_format=True)
    except yaml.YAMLError as failure:
        errors.append(f"{where}: does not parse ({_short(failure)})")
        return None
    if not isinstance(data, dict) or data.get("schema") != EVENT_SCHEMA:
        errors.append(f"{where}: must be a mapping whose schema is {EVENT_SCHEMA}")
        return None
    before = len(errors), getattr(errors, "total", 0)
    event = _event(data, path, _Reader(where, errors, named, zone), phases)
    return event if (len(errors), getattr(errors, "total", 0)) == before else None


def _event(data: dict, path: Path, read: _Reader, phases: list[Phase]) -> WorldEvent | None:
    _unknown(data, {"schema", "event_id", "title", "starts", "rest_minutes", "repeatable", "counts", "stages", "traces"},
             read.where, read.errors)
    if not (isinstance(data.get("event_id"), str) and NAME_RE.fullmatch(data["event_id"])):
        read.say("event_id must be a name")
        return None
    title = read.line(data, "title", "the event", TITLE_CHARS)
    rest, again = data.get("rest_minutes", REST_MINUTES), data.get("repeatable", False)
    if not _is_int(rest) or not _is_bool(again):
        read.say("rest_minutes must be a whole number of minutes, and repeatable true or false")
        return None
    starts = _starts(data["starts"], read, {phase.id for phase in phases}) if "starts" in data else None
    counts = _counts(data.get("counts", {}), read)
    items = data.get("stages")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_STAGES:
        read.say(f"stages must be a list of 1 to {MAX_STAGES}")
        return None
    ids = [item.get("id") if isinstance(item, dict) else None for item in items]
    if not _name_list(ids) or len(set(ids)) != len(ids) or END in ids:
        read.say(f"every stage must have an id of its own, a name, and none is called {END}")
        return None
    stages = tuple(_stage(item, i, ids, read, {count.id for count in counts}) for i, item in enumerate(items))
    traces = read.signs(data.get("traces", []), "traces", MAX_TRACES)
    if any(stage is None for stage in stages):
        return None
    if again and (counts or any(stage.done_flags for stage in stages)):
        read.say("an event that is repeatable has no counts and no done_when.flags: a flag holds for good, so the second time would be "
                 "over as it begins")
    if again and rest < MIN_REST:
        read.say(f"an event that is repeatable rests for {MIN_REST} minutes or more")
    for count in counts:
        if not any(count.id in stage.done_counts for stage in stages):
            read.say(f"counts.{count.id}: no stage waits for it (done_when.counts), so nobody would be told of it")
    longest, reached = _ways(stages)
    if longest > MAX_EVENT_MINUTES:
        read.say(f"it may last {longest} minutes; an event is over after {MAX_EVENT_MINUTES} at the latest")
    for stage in stages:
        if stage.id not in reached:
            read.say(f"stages.{stage.id}: no stage before it leads there")
    return WorldEvent(path, data["event_id"], title, starts, rest, again, counts, stages, traces)


def _ways(stages: tuple[Stage, ...]) -> tuple[int, set[str]]:
    """(the most minutes from the first stage to the end, the stages some way leads to). A host's stop is a way too: from any stage to
    the next one that closes (`Stage.closing`)."""
    place = {stage.id: i for i, stage in enumerate(stages)}
    left = [0] * len(stages)
    for i in reversed(range(len(stages))):
        after = [place[to] for to in (stages[i].next, stages[i].done_next, _closing_after(stages, i)) if to is not None]
        left[i] = stages[i].minutes + max((left[j] for j in after), default=0)
    reached, pending = set(), [0]
    while pending:
        i = pending.pop()
        if stages[i].id not in reached:
            reached.add(stages[i].id)
            pending += [place[to] for to in (stages[i].next, stages[i].done_next, _closing_after(stages, i)) if to is not None]
    return left[0], reached


def _closing_after(stages: tuple[Stage, ...], i: int) -> str | None:
    """Where a host's stop leads from the stage `i`: the first after it that closes, None when none does or it does itself."""
    return None if stages[i].closing else next((stage.id for stage in stages[i + 1:] if stage.closing), None)


def _starts(item, read: _Reader, phases: set[str]) -> Starts | None:
    if not isinstance(item, dict) or not item:
        read.say("starts must say when the event begins by itself: from_day, phases, requires_flags, one or more")
        return None
    _unknown(item, {"from_day", "phases", "requires_flags"}, f"{read.where}: starts", read.errors)
    day, during, flags = item.get("from_day", 1), item.get("phases", []), item.get("requires_flags", [])
    if not _is_int(day, 1):
        read.say("starts: from_day must be a day, counted from 1")
        day = 1
    if not _name_list(during) or "phases" in item and not during:
        read.say("starts: phases must be a non-empty list of phases of the main cycle")
        during = []
    for name in during:
        if name not in phases:
            read.say(f"starts: phases: {_show(name)} is not a phase of this zone's main cycle")
    if not _flag_ref_list(flags) or "requires_flags" in item and not flags:
        read.say("starts: requires_flags must be a non-empty list of flag names or <zone_id>/<flag> references")
        flags = []
    return Starts(day, frozenset(during), tuple(flags))


def _counts(items, read: _Reader) -> tuple[Count, ...]:
    if not isinstance(items, dict) or len(items) > MAX_COUNTS:
        read.say(f"counts must map at most {MAX_COUNTS} names to {{name, goal, flags}}")
        return ()
    out = []
    for cid, item in items.items():
        at = f"counts.{cid if isinstance(cid, str) else _show(cid)}"
        if not (isinstance(cid, str) and NAME_RE.fullmatch(cid)) or not isinstance(item, dict):
            read.say(f"counts: {_show(cid)}: must be a name, with {{name, goal, flags}}")
            continue
        _unknown(item, {"name", "goal", "flags"}, f"{read.where}: {at}", read.errors)
        flags = item.get("flags")
        if not _is_int(item.get("goal"), 1) or item["goal"] > MAX_GOAL:
            read.say(f"{at}: goal must be a whole number from 1 to {MAX_GOAL}")
        elif not _name_list(flags) or not flags:
            read.say(f"{at}: flags must be a non-empty list of flags of this zone: each player who sets one counts for one")
        else:
            out.append(Count(cid, read.line(item, "name", at, NAME_CHARS), item["goal"], tuple(dict.fromkeys(flags))))
    return tuple(out)


STAGE_KEYS = {"id", "minutes", "signs", "routine", "npcs", "silences", "weather", "announce", "done_when", "next", "done_next", "closing"}


def _stage(item: dict, i: int, ids: list[str], read: _Reader, counts: set[str]) -> Stage | None:
    at = f"stages.{ids[i]}"
    _unknown(item, STAGE_KEYS, f"{read.where}: {at}", read.errors)
    if not _is_int(item.get("minutes"), 1):
        read.say(f"{at}: minutes must be a whole number of 1 or more: a stage is over after them at the latest")
        return None
    signs = read.signs(item.get("signs"), f"{at}.signs", MAX_SIGNS, 1)
    flags, reached = (), ()
    if "done_when" in item:
        done = item["done_when"]
        if not isinstance(done, dict) or not done or set(done) - {"flags", "counts"} or not all(done.values()):
            read.say(f"{at}: done_when must be {{flags: [flag names or <zone_id>/<flag> references], counts: [names of counts]}}, either or both")
        elif not _flag_ref_list(done.get("flags", [])) or not _name_list(done.get("counts", [])):
            read.say(f"{at}: done_when: flags and counts are lists of names")
        else:
            flags, reached = tuple(done.get("flags", ())), tuple(done.get("counts", ()))
            for name in reached:
                if name not in counts:
                    read.say(f"{at}: done_when: {_show(name)} is not one of the counts")
    elif "done_next" in item:
        read.say(f"{at}: done_next is where the stage leads once done_when holds: there is none")
    after = ids[i + 1] if i + 1 < len(ids) else None
    leads = []
    for key in ("next", "done_next"):
        to = item.get(key, leads[0] if leads else after)
        if key in item and to != END and to not in ids[i + 1:]:
            read.say(f"{at}: {key}: {_show(to)} is neither a stage after this one nor {END}")
            to = END                              # (the rest is judged as if the event ended there)
        leads.append(None if to == END else to)
    weather = item.get("weather")
    if weather is not None and (not isinstance(weather, str) or weather not in read.zone["weathers"]):
        read.say(f"{at}: weather: {_show(weather)} is not a weather of this zone")
    silences = item.get("silences", [])
    if not _name_list(silences):
        read.say(f"{at}: silences must be a list of bells of `chimes`")
        silences = []
    for name in silences:
        if name not in read.zone["bells"]:
            read.say(f"{at}: silences: {_show(name)} is not a bell of this zone's `chimes`")
    announce = read.line(item, "announce", at, ANNOUNCE_CHARS) if "announce" in item else ""
    if QUOTES_A_TITLE in announce:
        read.say(f"{at}: announce may not hold {QUOTES_A_TITLE}: that is how a quest is told of in the announcements")
    if not _is_bool(item.get("closing", False)):
        read.say(f"{at}: closing must be true or false")
    return Stage(ids[i], item["minutes"], signs, _routine(item.get("routine", {}), at, read, silences), _npcs(item.get("npcs", {}), at, read),
                 frozenset(silences), weather, flags, reached, leads[0], leads[1], item.get("closing") is True, announce)


def _routine(items, at: str, read: _Reader, silences) -> tuple[tuple[str, str, RoutineLine | None], ...]:
    """What a stage lays over the zone's routine: (the group's id, its name, its line; None while it is away)."""
    if not isinstance(items, dict):
        read.say(f"{at}: routine must map a group to {{at, say}}, or to {{away: true}}")
        return ()
    out = []
    for gid, item in items.items():
        w = f"{at}.routine.{gid if isinstance(gid, str) else _show(gid)}"
        name = read.zone["routine"].get(gid) if isinstance(gid, str) else None
        if not (isinstance(gid, str) and NAME_RE.fullmatch(gid)) or not isinstance(item, dict):
            read.say(f"{w}: must be the id of a group, with {{at, say}} or {{away: true}}")
        elif name == "":
            read.say(f"{w}: that group is an NPC: what they do meanwhile is said under npcs")
        elif len(item) == 1 and item.get("away") is True and name is not None:
            out.append((gid, name, None))
        elif (name is None) != ("name" in item):
            read.say(f"{w}: a group of routine.json has its name there; one that is only here needs a name")
        else:
            _unknown(item, {"name", "at", "say", "after_bell"}, f"{read.where}: {w}", read.errors)
            out.append((gid, name if name is not None else read.line(item, "name", w, NAME_CHARS),
                        RoutineLine(0, read.spot(item, w), read.line(item, "say", w),
                                    _outing(item["after_bell"], f"{w}.after_bell", read, silences) if "after_bell" in item else None)))
    return tuple(out)


def _outing(item, at: str, read: _Reader, silences) -> Outing | None:
    """When a group goes and comes back while the stage lasts, by a bell of the zone's `chimes` that rings then (`silences`: those that do
    not). It is back before the bell rings again, so where it is follows from the clock alone."""
    every = read.zone["every_min"]
    if not isinstance(item, dict) or not {"bell", "leaves_after", "away_for"} <= set(item) or set(item) - {"bell", "leaves_after", "away_for", "at", "say"} \
            or "at" in item and "say" not in item:
        read.say(f"{at}: must be {{bell, leaves_after, away_for}}, and say, with or without at, for what is seen meanwhile")
    elif not isinstance(item["bell"], str) or item["bell"] not in read.zone["bells"]:
        read.say(f"{at}: bell: {_show(item['bell'])} is not a bell of this zone's `chimes`")
    elif item["bell"] in silences:
        read.say(f"{at}: bell: this stage keeps {_show(item['bell'])} silent, so nobody ever leaves by it")
    elif not _is_int(item["leaves_after"]) or not _is_int(item["away_for"], 1) or item["leaves_after"] + item["away_for"] > every:
        read.say(f"{at}: leaves_after (0 or more) and away_for (1 or more) are whole minutes, together no more than the {every} from one ring to the next")
    else:
        return Outing(item["bell"], item["leaves_after"], item["away_for"], read.spot(item, at), read.line(item, "say", at) if "say" in item else "")
    return None


def _npcs(items, at: str, read: _Reader) -> dict[str, Acting]:
    """What an NPC does during a stage, in place of their routine, and what they know of it besides what their card says."""
    if not isinstance(items, dict):
        read.say(f"{at}: npcs must map the id of an NPC to {{at, doing, knows}}")
        return {}
    out = {}
    for npc_id, item in items.items():
        w = f"{at}.npcs.{npc_id if isinstance(npc_id, str) else _show(npc_id)}"
        if not isinstance(npc_id, str) or npc_id not in read.zone["npcs"]:
            read.say(f"{w}: is not an NPC of this zone")
            continue
        if not isinstance(item, dict) or not item or set(item) - {"at", "doing", "knows"} or "at" in item and "doing" not in item:
            read.say(f"{w}: must be {{at, doing, knows}}: doing, or knows, or both, and at with doing")
            continue
        knows = item.get("knows", [])
        if not isinstance(knows, list) or len(knows) > MAX_KNOWS or not all(one_line(line, SAY_CHARS) for line in knows):
            read.say(f"{w}: knows must be a list of at most {MAX_KNOWS}, each of which {line_rule(SAY_CHARS)}")
            knows = []
        out[npc_id] = Acting(read.spot(item, w), read.line(item, "doing", w) if "doing" in item else "", tuple(line.strip() for line in knows))
    return out


def event_refs(zone):
    """(where, the flag) of every flag the events of a zone name; those of a count are flags of the zone itself."""
    for event in zone.events:
        where = f"{EVENTS_DIR}/{event.path.name}"
        for flag in event.starts.requires_flags if event.starts is not None else ():
            yield f"{where}: starts.requires_flags", flag
        for stage in event.stages:
            for flag in stage.done_flags:
                yield f"{where}: stages.{stage.id}.done_when.flags", flag


def afterwards_problems(zone, add) -> None:
    """A flag has one line of what is still to be seen after it, whatever quests have the flag."""
    said: dict[str, str] = {}
    for quest in zone.quests:
        for flag in quest.afterwards:
            if flag in said:
                add(f"quests/{quest.path.name}: afterwards.{flag}: {said[flag]} says it already")
            said.setdefault(flag, quest.path.name)
            for npc in zone.npcs:
                if flag in npc.until_flags and tells_of(names_of(npc), quest.afterwards[flag]):
                    zone.warnings.append(f"quests/{quest.path.name}: afterwards.{flag} speaks of {_show(npc.name)} (npcs/{npc.path.name}), who has "
                                         "left once the flag holds: it is not told; say it of who stays, or of what is left to be seen")


def event_problems(zone, rules: dict[str, dict], declared, add) -> None:
    """What the events of a zone and its quests say of each other: an id is of one event, a flag that moves an event is of the world,
    a count's flag is one of the zone, and a quest's `during` names events and stages there are."""
    ids: dict[str, WorldEvent] = {}
    for event in zone.events:
        where = f"{EVENTS_DIR}/{event.path.name}"
        if event.id in ids:
            add(f"{where}: event_id {_show(event.id)} is used by {ids[event.id].path.name} too")
        ids.setdefault(event.id, event)
        for count in event.counts:
            for flag in count.flags:
                if flag not in declared:
                    add(f"{where}: counts.{count.id}: flag {_show(flag)} is not declared in this zone")
    for where, flag in event_refs(zone):
        if "/" not in flag and flag in declared and rules.get(flag, {}).get("scope") != "world":
            add(f"{where}: {_show(flag)} is a flag of one player: what moves an event is a flag of scope world (or a count)")
    for quest in zone.quests:
        for ref in quest.during:
            event_id, _, stage = ref.partition("/")
            if event_id not in ids:
                add(f"quests/{quest.path.name}: during: {_show(event_id)} is not an event of this zone")
            elif stage and stage not in {one.id for one in ids[event_id].stages}:
                add(f"quests/{quest.path.name}: during: {_show(stage)} is not a stage of event {_show(event_id)}")


def event_texts(zone) -> list[tuple[str, str, str | None]]:
    """(what it is, the text, the id of the NPC it is about) of every text of the events that models are told, and of what is still to be seen
    after a quest. (What a stage announces everybody reads: `analysis._announced_names`; its title is for the host.)"""
    out = [(f"quests/{quest.path.name}: afterwards.{flag}", line, None) for quest in zone.quests for flag, line in quest.afterwards.items()]
    for event in zone.events:
        where = f"{EVENTS_DIR}/{event.path.name}"
        out.append((where, " ".join((*(f"{sign.at} {sign.say}" for sign in event.traces), *(count.name for count in event.counts))), None))
        for stage in event.stages:
            said = [*(f"{sign.at} {sign.say}" for sign in stage.signs),
                    *(" ".join((name, *(f"{some.at} {some.say}" for some in (line, line and line.outing) if some))) for _, name, line in stage.routine)]
            out.append((f"{where}: stages.{stage.id}", " ".join(said), None))
            out += [(f"{where}: stages.{stage.id}.npcs.{npc_id}", " ".join((acting.at, acting.doing, *acting.knows)), npc_id)
                    for npc_id, acting in stage.npcs.items()]
    return out
