"""What a zone does by itself, as its author writes it: who is where when (`routine.json`), the bells that ring the time (`chimes`) and the
weather of a day (`special_weather`, `weather_days`).

The engine works the present moment out of these by the world's clock and weather (`theseed.world.living`), and a request holds that
moment alone. All of it is optional: a zone without it is what it always was.
"""

from __future__ import annotations

import json
from pathlib import Path

from theseed.core.ids import NAME_RE
from theseed.core.text import SECTION_HEADS, _show, has_visible_text, json_nesting_exceeds, line_head, reject_format_characters
from theseed.core.types import Bell, Chimes, Phase, RoutineGroup, RoutineLine

from theseed.fs.access import read_limited

from .fields import _is_int, _is_num, _name_list, _unknown

ROUTINE_FILE = "routine.json"
ROUTINE_SCHEMA = "the-seed/routine/v1"
#: a routine.json that does not say this is somebody else's: it is not read
ROUTINE_MARK = "the-seed/routine/"
#: how much of a file is looked at for it
HEAD_BYTES = 4096
MAX_ROUTINE_BYTES = 256 * 1024
MAX_ROUTINE_GROUPS = 48
MAX_PLAN_LINES = 48
#: the most characters of a line that tells what is seen or heard, and of a name or a place
SAY_CHARS, NAME_CHARS = 160, 40
#: the fewest minutes between two rings of the time, and the most bells of a zone
MIN_CHIME_MINUTES, MAX_BELLS = 15, 16
MAX_SPECIAL_WEATHER, MAX_WEATHER_DAYS = 16, 64
#: the minutes of a day in which an entry may give an hour (`from`)
CLOCK_DAY = 24 * 60
#: the hour the first minute of a day is, when the table does not say (the engine's own day begins with its morning)
DAY_STARTS_AT = 6
#: what a client that draws the groups may keep beside them: read past here, and told to nobody
_GROUP_EXTRA = {"kind", "count", "young", "pace"}
_LINE_EXTRA = {"doing"}


def one_line(value, limit: int) -> bool:
    """Whether a value is one line of visible text, of at most `limit` characters, that cannot pass for a section of a request."""
    return isinstance(value, str) and has_visible_text(value) and len(value.strip()) <= limit and value.strip().isprintable() \
        and not line_head(value).startswith(SECTION_HEADS)


def is_ours(path: Path, root, mark: str) -> bool:
    """Whether a file says at its beginning (HEAD_BYTES) that it is one of the engine's. A look alone: a file that does not, or cannot be
    read, is somebody else's, and is no part of the pack: what it holds is in no lock, and nothing about it is an error."""
    try:
        return mark.encode() in read_limited(path, HEAD_BYTES, root, record=False)
    except OSError:
        return False


def line_rule(limit: int) -> str:
    return f"must be one line of 1 to {limit} characters that does not begin with a section marker (【 or =====)"


def _unique(pairs):
    out = dict(pairs)
    if len(out) != len(pairs):
        raise ValueError("a key is there twice")
    return out


def _no_constant(name: str):
    raise ValueError(f"{name} is not JSON")


def parse_routine(path: Path, errors: list[str], root, session, phases: list[Phase], places, weathers) \
        -> tuple[tuple[RoutineGroup, ...], list[str], dict[str, str]]:
    """(the groups, the warnings, the names its `places` give) of a zone's `routine.json`. `phases` is the zone's main cycle, `places` the names of its places and
    `weathers` the ids of its weathers. A file of that name that does not say it is one of these (ROUTINE_MARK) is somebody else's table:
    it is not read, and a warning says so."""
    from .loader import read_text                 # (which reads this module)
    where = ROUTINE_FILE
    if not is_ours(path, root, ROUTINE_MARK):
        return (), [f'{where}: it does not say "schema": "{ROUTINE_SCHEMA}" at its beginning, so it is not read'], {}
    text = read_text(path, where, errors, MAX_ROUTINE_BYTES, root=root, meter=session.meter)
    if text is None:
        return (), [], {}
    try:
        if json_nesting_exceeds(text):
            raise ValueError("it is nested too deep")
        data = json.loads(text, object_pairs_hook=_unique, parse_constant=_no_constant)
    except (ValueError, RecursionError) as failure:
        why = "it is nested too deep" if isinstance(failure, RecursionError) else str(failure)
        errors.append(f"{where}: is not JSON ({_show(why)})")
        return (), [], {}
    reject_format_characters(text, where, errors)
    if not isinstance(data, dict) or data.get("schema") != ROUTINE_SCHEMA:
        errors.append(f"{where}: must be a mapping whose schema is {ROUTINE_SCHEMA}")
        return (), [], {}
    _unknown(data, {"schema", "note", "day_starts_at", "places", "groups"}, where, errors)
    starts = data.get("day_starts_at", DAY_STARTS_AT)
    if not _is_num(starts) or not 0 <= starts < 24:
        errors.append(f"{where}: day_starts_at must be an hour from 0 to less than 24")
        starts = DAY_STARTS_AT
    named = {name: name for name in places}
    spots = data.get("places", {})
    if not isinstance(spots, dict) or not all(one_line(spot, NAME_CHARS) for spot in spots.values()):
        errors.append(f"{where}: places must map the names the plans use to what a place is called ({line_rule(NAME_CHARS)})")
    else:
        named |= {key: spot.strip() for key, spot in spots.items()}
    groups = data.get("groups")
    if not isinstance(groups, list) or not 1 <= len(groups) <= MAX_ROUTINE_GROUPS:
        errors.append(f"{where}: groups must be a list of 1 to {MAX_ROUTINE_GROUPS}")
        return (), [], named
    out, seen = [], set()
    for i, group in enumerate(groups):
        at = f"{where}: groups[{i}]"
        if not isinstance(group, dict):
            errors.append(f"{at}: must be a mapping")
            continue
        _unknown(group, {"id", "name", "npc_id", "plan", "weather"} | _GROUP_EXTRA, at, errors)
        gid, npc_id = group.get("id"), group.get("npc_id")
        if not (isinstance(gid, str) and NAME_RE.fullmatch(gid)) or gid in seen:
            errors.append(f"{at}: id must be a unique name")
            continue
        seen.add(gid)
        if npc_id is not None and not (isinstance(npc_id, str) and NAME_RE.fullmatch(npc_id)):
            errors.append(f"{at}: npc_id must be the id of an NPC of this zone")
            continue
        if (npc_id is None) != ("name" in group) or "name" in group and not one_line(group["name"], NAME_CHARS):
            errors.append(f"{at}: a group has a name ({line_rule(NAME_CHARS)}), or the npc_id of an NPC and no name of its own")
            continue
        plan = _plan_lines(group.get("plan"), f"{at}.plan", errors, phases, named, starts)
        by_weather, taken = [], set()
        blocks = group.get("weather", [])
        if not isinstance(blocks, list):
            errors.append(f"{at}.weather: must be a list of {{in: [weather ids], plan: [...]}}")
            blocks = []
        for j, block in enumerate(blocks):
            w = f"{at}.weather[{j}]"
            ids = block.get("in") if isinstance(block, dict) else None
            if not isinstance(block, dict) or set(block) != {"in", "plan"} or not isinstance(ids, list) or not ids \
                    or not all(isinstance(x, str) for x in ids):
                errors.append(f"{w}: must be {{in: [weather ids], plan: [...]}}")
                continue
            for x in ids:
                if x not in weathers:
                    errors.append(f"{w}: {_show(x)} is not a weather of this zone")
                elif x in taken:
                    errors.append(f"{w}: {_show(x)} already has a plan in this group")
            taken |= set(ids)
            by_weather.append((frozenset(ids), _plan_lines(block["plan"], f"{w}.plan", errors, phases, named, starts)))
        out.append(RoutineGroup(gid, group["name"].strip() if npc_id is None else "", npc_id, plan, tuple(by_weather)))
    return tuple(out), [], named


def _plan_lines(items, where: str, errors: list[str], phases: list[Phase], named: dict[str, str], starts: float) -> tuple[RoutineLine, ...]:
    """The lines of one plan in the order of the day. Each says from when on it holds, by a phase of the main cycle or by an hour; one
    alone may say neither, and holds all day. Before the first of the day the last still holds."""
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_PLAN_LINES:
        errors.append(f"{where}: must be a list of 1 to {MAX_PLAN_LINES}")
        return ()
    begins, into = {}, 0
    for phase in phases:
        begins[phase.id], into = into, into + phase.minutes
    out: dict[int, RoutineLine] = {}
    for i, item in enumerate(items):
        at = f"{where}[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{at}: must be a mapping")
            continue
        _unknown(item, {"phase", "from", "at", "say"} | _LINE_EXTRA, at, errors)
        if ("phase" in item) + ("from" in item) != 1 and not (len(items) == 1 and "phase" not in item and "from" not in item):
            errors.append(f"{at}: must say from when on it holds: a phase, or from (an hour), one of the two")
            continue
        start = 0
        if "phase" in item:
            if not isinstance(item["phase"], str) or item["phase"] not in begins:
                errors.append(f"{at}: {_show(item['phase'])} is not a phase of this zone's main cycle")
                continue
            start = begins[item["phase"]]
        elif "from" in item:
            if into != CLOCK_DAY:
                errors.append(f"{at}: from is an hour of a day of {CLOCK_DAY} minutes, and this zone's has {into}: give a phase")
                continue
            if not _is_num(item["from"]) or not 0 <= item["from"] < 24:
                errors.append(f"{at}: from must be an hour from 0 to less than 24")
                continue
            start = round((item["from"] - starts) % 24 * 60) % CLOCK_DAY
        if start in out:
            errors.append(f"{at}: another line of this plan begins at the same time")
            continue
        spot = item.get("at")
        if spot is not None and (not isinstance(spot, str) or spot not in named):
            errors.append(f"{at}: at: {_show(spot)} is neither a place of this zone's README nor a name of `places`")
            continue
        if not one_line(item.get("say"), SAY_CHARS):
            errors.append(f"{at}: say {line_rule(SAY_CHARS)}")
            continue
        out[start] = RoutineLine(start, named[spot] if spot is not None else "", item["say"].strip())
    return tuple(out[start] for start in sorted(out))


def parse_chimes(block, errors: list[str], phases: list[Phase], places) -> Chimes | None:
    """`environment.yaml`'s `chimes`: {every_min, phases, bells: [{id, name, place, say}]}."""
    where = "environment.yaml: chimes"
    if not isinstance(block, dict):
        errors.append(f"{where}: must be {{every_min: minutes, bells: [...]}}")
        return None
    _unknown(block, {"every_min", "phases", "bells"}, where, errors)
    day = sum(phase.minutes for phase in phases)
    every, during = block.get("every_min", 60), block.get("phases")
    if not _is_int(every, MIN_CHIME_MINUTES) or every > max(day, MIN_CHIME_MINUTES):
        errors.append(f"{where}: every_min must be a whole number from {MIN_CHIME_MINUTES} to the minutes of a day ({day})")
        return None
    if during is not None:
        known = {phase.id for phase in phases}
        if not _name_list(during) or not during:
            errors.append(f"{where}: phases must be a non-empty list of phases of the main cycle")
            during = None
        else:
            for name in during:
                if name not in known:
                    errors.append(f"{where}: phases: {_show(name)} is not a phase of this zone's main cycle")
    bells = block.get("bells")
    if not isinstance(bells, list) or not 1 <= len(bells) <= MAX_BELLS:
        errors.append(f"{where}: bells must be a list of 1 to {MAX_BELLS}")
        return None
    out, seen = [], set()
    for i, bell in enumerate(bells):
        at = f"{where}: bells[{i}]"
        if not isinstance(bell, dict):
            errors.append(f"{at}: must be a mapping")
            continue
        _unknown(bell, {"id", "name", "place", "say"}, at, errors)
        if not (isinstance(bell.get("id"), str) and NAME_RE.fullmatch(bell["id"])) or bell["id"] in seen:
            errors.append(f"{at}: id must be a unique name")
            continue
        seen.add(bell["id"])
        if not one_line(bell.get("name"), NAME_CHARS):
            errors.append(f"{at}: name {line_rule(NAME_CHARS)}")
        elif not one_line(bell.get("say"), SAY_CHARS):
            errors.append(f"{at}: say {line_rule(SAY_CHARS)}")
        elif "place" in bell and (not isinstance(bell["place"], str) or bell["place"] not in places):
            errors.append(f"{at}: place: {_show(bell['place'])} is not a place of this zone's README")
        elif "place" not in bell and len(bells) > 1:
            errors.append(f"{at}: place is required in a zone of several bells: which one a player hears goes by it")
        else:
            out.append(Bell(bell["id"], bell["name"].strip(), bell.get("place", ""), bell["say"].strip()))
    return Chimes(every, frozenset(during) if during else None, tuple(out))


def parse_weather(env: dict, errors: list[str], cycle) -> tuple[dict[str, str], tuple[tuple[int, int, str], ...]]:
    """(`special_weather`, `weather_days`) of `environment.yaml`: the weathers that never come by themselves, and the days the author
    gives a weather of their own, one of those or of the `cycle`."""
    where = "environment.yaml"
    special: dict[str, str] = {}
    items = env.get("special_weather", [])
    if not isinstance(items, list) or len(items) > MAX_SPECIAL_WEATHER:
        errors.append(f"{where}: special_weather must be a list of at most {MAX_SPECIAL_WEATHER}")
        items = []
    for i, item in enumerate(items):
        at = f"{where}: special_weather[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{at}: must be a mapping")
            continue
        _unknown(item, {"id", "note"}, at, errors)
        wid = item.get("id")
        if not (isinstance(wid, str) and NAME_RE.fullmatch(wid)) or wid in special or wid in cycle:
            errors.append(f"{at}: id must be a unique name, and none of the weather_cycle")
        elif "note" in item and not one_line(item["note"], SAY_CHARS):
            errors.append(f"{at}: note {line_rule(SAY_CHARS)}")
        else:
            special[wid] = item.get("note", "").strip()
    days: list[tuple[int, int, str]] = []
    items = env.get("weather_days", [])
    if not isinstance(items, list) or len(items) > MAX_WEATHER_DAYS:
        errors.append(f"{where}: weather_days must be a list of at most {MAX_WEATHER_DAYS}")
        items = []
    for i, item in enumerate(items):
        at = f"{where}: weather_days[{i}]"
        if not isinstance(item, dict):
            errors.append(f"{at}: must be a mapping")
            continue
        _unknown(item, {"day", "every_days", "weather"}, at, errors)
        if not _is_int(item.get("day"), 1) or not _is_int(item.get("every_days", 1), 1):
            errors.append(f"{at}: day (counted from 1) and every_days must be whole numbers of 1 or more")
        elif not isinstance(item.get("weather"), str) or item["weather"] not in special and item["weather"] not in cycle:
            errors.append(f"{at}: weather: {_show(item.get('weather'))} is not a weather of this zone")
        elif any(day == item["day"] for day, _, _ in days):
            errors.append(f"{at}: day {item['day']} already has a weather")
        else:
            days.append((item["day"], item.get("every_days", 0), item["weather"]))
    return special, tuple(days)


def living_problems(zone, add) -> None:
    """What the files of a zone say of each other here: a routine's NPC is one of the zone, and has one routine."""
    npc_ids, has = {n.id for n in zone.npcs}, set()
    for group in zone.routine:
        if group.npc_id is None:
            continue
        if group.npc_id not in npc_ids:
            add(f"{ROUTINE_FILE}: group {_show(group.id)}: npc_id {_show(group.npc_id)} is not an NPC of this zone")
        elif group.npc_id in has:
            add(f"{ROUTINE_FILE}: group {_show(group.id)}: npc_id {_show(group.npc_id)} already has a routine")
        has.add(group.npc_id)


def _words_not_in(npc, card) -> list[str]:
    """Every text of the card of a period that the NPC's card itself does not have."""
    def words(value):
        if isinstance(value, str):
            yield value
        elif isinstance(value, (list, dict)):
            for some in value.values() if isinstance(value, dict) else value:
                yield from words(some)
    was = {npc.role, *words(npc.persona)}
    return [text for text in (card.role, *words(card.persona)) if text not in was]


def told_texts(zone) -> list[tuple[str, str, str | None]]:
    """(what it is, the text, the id of the NPC it is about) of every text here, and of the cards and personas of another time (`periods`), that
    is told to the models of this moment."""
    out = []
    for npc in zone.npcs:
        out += [(f"npcs/{npc.path.name}: periods.{period.id}", " ".join(_words_not_in(npc, period.card)), npc.id) for period in npc.periods]
    out += [(f"personas/{persona.path.name}", persona.body, persona.npc_id) for persona in zone.period_personas]
    for group in zone.routine:
        out.append((f"{ROUTINE_FILE}: group {_show(group.id)}", " ".join(
            [group.name, *(f"{line.at} {line.say}" for plan in (group.plan, *(p for _, p in group.by_weather)) for line in plan)]),
            group.npc_id))
    for bell in zone.chimes.bells if zone.chimes is not None else ():
        out.append((f"environment.yaml: chimes: bell {_show(bell.id)}", f"{bell.name} {bell.place} {bell.say}", None))
    out += [(f"environment.yaml: special_weather {_show(wid)}", note, None) for wid, note in zone.special_weather.items()]
    return out
