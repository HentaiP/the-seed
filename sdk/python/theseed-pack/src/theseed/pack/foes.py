"""Whom a player may fight in a zone, as its author writes it (`foes.json`): what the player fights with there, how much each foe has and
what it does. The engine works a fight out of these numbers (`theseed.world.combat`), and no model has a field for any of them.

All of it is optional: a zone without the file is what it always was, and a file of that name that does not say it is one of these is
somebody else's (`living.is_ours`).
"""

from __future__ import annotations

import json
from pathlib import Path

from theseed.core.ids import NAME_RE
from theseed.core.text import _show, as_read, json_nesting_exceeds, reject_format_characters
from theseed.core.types import Foe, FoeMove, Hero

from .fields import _flag_ref_list, _is_bool, _is_int, _name_list, _unknown
from .living import NAME_CHARS, SAY_CHARS, _no_constant, _unique, is_ours, line_rule, one_line

FOES_FILE = "foes.json"
FOES_SCHEMA = "the-seed/foes/v1"
FOES_MARK = "the-seed/foes/"
MAX_FOES_BYTES = 256 * 1024
MAX_FOES, MAX_MOVES, MAX_TOGETHER, MAX_ALIASES = 32, 8, 12, 8
#: the most of a number an author may write: of life and of what a blow takes, of a level, of a defense
MAX_LIFE, MAX_LEVEL, MAX_DEFENSE, MAX_OFTEN = 10_000_000, 1000, 1_000_000, 100
#: more rounds than this, and the validation asks whether it was meant
MANY_ROUNDS = 60
#: how likely the first try to get away is, in percent, when the author does not say
FLEE = 50

#: the kinds of sentence an author may give (`lines`): those of `theseed.session.fight_prose.LINES`, which a move has none of its own for
LINE_KINDS = ("rush_in", "strike", "trade", "strike_open", "heavy", "heavy_open", "finish", "guard", "guard_idle", "stuck", "lands_heavy", "lands_behind", "weary", "failing",
              "winded", "faltering", "felled", "away")
MAX_LINES = 24

_FOE = {"it", "lines", "id", "name", "aliases", "level", "hp", "count", "defense", "flee", "group", "at", "look", "moves", "won", "wins", "phases", "requires_flags",
        "until_flags"}


class _Fields:
    """A mapping of the file, read field by field: whatever is not as it must be is said once, and stands as its default."""

    def __init__(self, data, where: str, known: set[str], errors: list[str]):
        self.ok = isinstance(data, dict)
        self.data, self.where, self.errors = data if self.ok else {}, where, errors
        if not self.ok:
            errors.append(f"{where}: must be a mapping")
        _unknown(self.data, known, where, errors)

    def say(self, what: str) -> None:
        self.ok = False
        self.errors.append(f"{self.where}: {what}")

    def number(self, key: str, least: int, most: int, default: int | None = None) -> int:
        value = self.data.get(key, default)
        if not _is_int(value, least) or value > most:
            self.say(f"{key} must be a whole number from {least} to {most}")
            return least
        return value

    def line(self, key: str, limit: int, default: str | None = None) -> str:
        if key not in self.data and default is not None:
            return default
        if not one_line(self.data.get(key), limit):
            self.say(f"{key} {line_rule(limit)}")
            return ""
        return self.data[key].strip()

    def lines(self, key: str, *, one: bool = False) -> tuple[str, ...]:
        """Several ways to say one thing: a list of lines, or (`one`) a line alone; () where there is none, which `one` does not allow."""
        value = self.data.get(key, [])
        value = [value] if one and isinstance(value, str) else value
        if not isinstance(value, list) or not int(one) <= len(value) <= MAX_LINES or not all(one_line(line, SAY_CHARS) for line in value):
            self.say(f"{key} must be {'a line, or ' if one else ''}a list of {'1' if one else '0'} to {MAX_LINES} of them; each {line_rule(SAY_CHARS)}")
            return ()
        return tuple(dict.fromkeys(line.strip() for line in value))


def parse_foes(path: Path, errors: list[str], root, session, phases, places, groups) -> tuple[tuple[Foe, ...], Hero | None, str, list[str]]:
    """(the foes, what the player fights with, what is told to one who fell, the warnings) of a zone's `foes.json`. `phases` is the main
    cycle, `places` what an `at` may be, and `groups` the ids of the groups of `routine.json` that are no NPC."""
    from .loader import read_text                 # (which reads this module)
    where, nothing = FOES_FILE, ((), None, "")
    if not is_ours(path, root, FOES_MARK):
        return *nothing, [f'{where}: it does not say "schema": "{FOES_SCHEMA}" at its beginning, so it is not read']
    text = read_text(path, where, errors, MAX_FOES_BYTES, root=root, meter=session.meter)
    if text is None:
        return *nothing, []
    try:
        if json_nesting_exceeds(text):
            raise ValueError("it is nested too deep")
        data = json.loads(text, object_pairs_hook=_unique, parse_constant=_no_constant)
    except (ValueError, RecursionError) as failure:
        why = "it is nested too deep" if isinstance(failure, RecursionError) else str(failure)
        errors.append(f"{where}: is not JSON ({_show(why)})")
        return *nothing, []
    reject_format_characters(text, where, errors)
    if not isinstance(data, dict) or data.get("schema") != FOES_SCHEMA:
        errors.append(f"{where}: must be a mapping whose schema is {FOES_SCHEMA}")
        return *nothing, []
    read = _Fields(data, where, {"schema", "note", "hero", "wakes", "foes"}, errors)
    wakes = read.line("wakes", SAY_CHARS)
    one = _Fields(data.get("hero"), f"{where}: hero", {"level", "hp", "attack", "heavy", "defense", "wields"}, errors)
    attack = one.number("attack", 1, MAX_LIFE)
    hero = Hero(one.number("level", 1, MAX_LEVEL), one.number("hp", 1, MAX_LIFE), attack,
                one.number("heavy", 1, MAX_LIFE, min(MAX_LIFE, attack * 8 // 5)), one.number("defense", 0, MAX_DEFENSE, 0), one.line("wields", NAME_CHARS))
    if hero.heavy < hero.attack:
        one.say("heavy must not be less than attack")
    items = data.get("foes")
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_FOES:
        errors.append(f"{where}: foes must be a list of 1 to {MAX_FOES}")
        return *nothing, []
    out, seen, called = [], set(), {}
    for i, item in enumerate(items):
        foe = _foe(item, f"{where}: foes[{i}]", errors, {phase.id for phase in phases}, places, groups)
        if foe is None:
            continue
        if foe.id in seen:
            errors.append(f"{where}: foes[{i}]: id {_show(foe.id)} is used twice")
        seen.add(foe.id)
        for name in (foe.name, *foe.aliases):
            if called.setdefault(as_read(name), foe.id) != foe.id:
                errors.append(f"{where}: foes[{i}]: {_show(name)} is what another foe is called too: a player who names it means one")
        out.append(foe)
    return tuple(out), hero, wakes, [f"{where}: foe {_show(foe.id)}: {note}" for foe in out for note in _odd(foe, hero)]


def _odd(foe: Foe, hero: Hero):
    """What an author hardly meant, of numbers that are no error: `theseed.world.combat` has the rules they are worked out by."""
    stands = 180 + 18 * hero.level
    rounds = foe.count * -(-foe.hp * (foe.defense + stands) // (hero.attack * stands))
    if rounds > MANY_ROUNDS:
        yield f"it takes about {rounds} ordinary blows to beat, one a round: is a number too large?"
    if not any(move.hit for move in foe.moves):
        yield "none of its moves takes anything from a player: nobody can lose"
    power = min(move.hit * min(move.by, foe.count) for move in foe.moves)
    stands = 180 + 18 * foe.level
    least = max(1, power * 90 * stands // (100 * (hero.defense + stands))) if power else 0
    if least >= hero.hp and not foe.moves[0].opens:
        yield "whatever it does fells a player at one stroke"
    if len({move.opens for move in foe.moves}) == 1:
        yield "all of its moves open, or none does: there is nothing to read from what is seen before them (opens)"


def _foe(item, where: str, errors: list[str], phases, places, groups) -> Foe | None:
    read = _Fields(item, where, _FOE, errors)
    if not read.ok:
        return None
    data = read.data
    if not (isinstance(data.get("id"), str) and NAME_RE.fullmatch(data["id"])):
        read.say("id must be a name")
    name, aliases = read.line("name", NAME_CHARS), data.get("aliases", [])
    if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES or not all(one_line(alias, NAME_CHARS) for alias in aliases):
        read.say(f"aliases must be a list of at most {MAX_ALIASES}, each one line of 1 to {NAME_CHARS} characters")
        aliases = []
    aliases = [alias.strip() for alias in aliases]
    if any(len(called) < 2 for called in (name, *aliases) if called):
        read.say("a name has two characters or more: one alone is in many a word")
    group, at = data.get("group"), data.get("at", "")
    if group is not None and (not isinstance(group, str) or group not in groups):
        read.say(f"group: {_show(group)} is not a group of {'routine.json'} with a name of its own")
    if not isinstance(at, str) or (at and at not in places):
        read.say(f"at: {_show(at)} is not a place of this zone's README")
    elif at:
        at = places[at]
    if group is not None and ("at" in data or "look" in data):
        read.say("give group, or at and look: a group is where the routine has it, and seen as it says")
    during, requires, until = (data.get(key, []) for key in ("phases", "requires_flags", "until_flags"))
    if not _name_list(during) or set(during) - phases:
        read.say("phases must be a list of phases of this zone's main cycle")
        during = []
    if not _flag_ref_list(requires) or not _flag_ref_list(until):
        read.say("requires_flags and until_flags must be lists of flag names or <zone_id>/<flag> references")
        requires = until = []
    wins = data.get("wins")
    if wins is not None and not (isinstance(wins, str) and NAME_RE.fullmatch(wins)):
        read.say("wins must be the name of a flag of this zone")
    elif wins is not None and wins in requires:
        read.say(f"wins: {_show(wins)} is among its requires_flags: it could never be fought for it")
    moves = _moves(data.get("moves"), read)
    foe = dict(level=read.number("level", 1, MAX_LEVEL), hp=read.number("hp", 1, MAX_LIFE), count=read.number("count", 1, MAX_TOGETHER, 1),
               defense=read.number("defense", 0, MAX_DEFENSE, 0), flee=read.number("flee", 0, 100, FLEE), look=read.line("look", SAY_CHARS, ""),
               won=read.line("won", SAY_CHARS), it=read.line("it", 4, "牠"))
    said = _Fields(data.get("lines", {}), f"{where}: lines", set(LINE_KINDS), errors)
    lines = tuple((kind, said.lines(kind)) for kind in LINE_KINDS if kind in said.data)
    read.ok = read.ok and said.ok
    return Foe(data["id"], name, tuple(aliases), group=group, at=at, moves=moves, wins=wins, phases=frozenset(during), requires_flags=tuple(requires),
               until_flags=tuple(until), lines=lines, **foe) if read.ok else None


def _moves(items, foe: _Fields) -> tuple[FoeMove, ...]:
    if not isinstance(items, list) or not 1 <= len(items) <= MAX_MOVES:
        foe.say(f"moves must be a list of 1 to {MAX_MOVES}")
        return ()
    out: list[FoeMove] = []
    for i, item in enumerate(items):
        read = _Fields(item, f"{foe.where}: moves[{i}]", {"id", "tell", "hit", "by", "opens", "often", "lands", "blocked", "broken"}, foe.errors)
        name = read.data.get("id")
        if read.ok and (not (isinstance(name, str) and NAME_RE.fullmatch(name)) or any(move.id == name for move in out)):
            read.say("id must be a unique name")
        if read.ok:
            opens = read.data.get("opens", False)
            if not _is_bool(opens):
                read.say("opens must be true or false")
            move = FoeMove(name, read.lines("tell", one=True), read.number("hit", 0, MAX_LIFE), read.number("by", 1, MAX_TOGETHER, 1), opens,
                           read.number("often", 1, MAX_OFTEN, 1), *(read.lines(key) for key in ("lands", "blocked", "broken")))
            if read.ok:
                out.append(move)
        foe.ok = foe.ok and read.ok
    return tuple(out)


def foe_refs(zone):
    """(where it stands, the flag) of every flag a foe waits for or goes with."""
    for foe in zone.foes:
        for key, flags in (("requires_flags", foe.requires_flags), ("until_flags", foe.until_flags)):
            for flag in flags:
                yield f"{FOES_FILE}: foe {_show(foe.id)}: {key}", flag


def foe_problems(zone, rules: dict[str, dict], declared, add) -> None:
    """What the foes of a zone and its other files say of each other: the flag a foe sets is one of the zone, and one that is set without
    anybody on the stage; nobody is called like an NPC, whom a line that speaks of a fight would mean."""
    people = {as_read(name): npc for npc in zone.npcs for name in (npc.name, *npc.aliases)}
    for foe in zone.foes:
        where = f"{FOES_FILE}: foe {_show(foe.id)}"
        for name in (foe.name, *foe.aliases):
            if as_read(name) in people:
                add(f"{where}: {_show(name)} is what an NPC is called (npcs/{people[as_read(name)].path.name}): nobody of the cast is fought")
        if foe.wins is None:
            continue
        if foe.wins not in declared:
            add(f"{where}: wins: flag {_show(foe.wins)} is not declared in this zone")
        elif rules.get(foe.wins, {}).get("npc_present"):
            add(f"{where}: wins: flag {_show(foe.wins)} needs an NPC present (npc_present), and nobody is on the stage of a fight: it could never be set")


def foe_lines(foe: Foe) -> list[str]:
    """Every sentence an author gave a foe and its moves."""
    return [line for move in foe.moves for lines in (move.tell, move.lands, move.blocked, move.broken) for line in lines] \
        + [foe.it, *(line for _, lines in foe.lines for line in lines)]


def foe_texts(zone) -> list[tuple[str, str, str | None]]:
    """(what it is, the text, None) of every text of the foes, as `living.told_texts` has those of its own."""
    out = [(f"{FOES_FILE}: foe {_show(foe.id)}", " ".join((foe.name, *foe.aliases, foe.at, foe.look, foe.won, *foe_lines(foe))), None)
           for foe in zone.foes]
    return [*out, (f"{FOES_FILE}: wakes", zone.wakes, None), (f"{FOES_FILE}: hero", zone.hero.wields, None)] if zone.hero is not None else out
