"""What may change hands, as its author writes it: the kinds of things of a world (`items.yaml`, beside world-pack.yaml), the trades
of each zone (`<zone>/trades.yaml`), and those that are there in many zones or in all (`trades.yaml` beside world-pack.yaml).

There is one kind of rule, the trade: what a player gives and what they get, all at once. A purchase, a sale, something handed over, a
reward and something picked up are each one. The engine keeps the count (`theseed.world.bag`); a model only ever says which trade a
turn made. All of it is optional: a pack without items.yaml is what it always was.
"""

from __future__ import annotations

import re
from pathlib import Path

import yaml

from theseed.core.ids import NAME_RE
from theseed.core.text import IN_TRADITIONAL, _latin_or_digit, _short, _show, as_read, fold_name, reject_format_characters
from theseed.core.types import SHIELD, Item, Trade
from theseed.fs.access import PackRoot, read_limited

from .fields import _flag_ref_list, _is_bool, _is_int, _name_list, _unknown
from .living import line_rule, one_line
from .rounds import MAX_ROUNDS, is_gift, rounds

ITEMS_FILE, TRADES_FILE = "items.yaml", "trades.yaml"
ITEMS_SCHEMA, TRADES_SCHEMA = "the-seed/items/v1", "the-seed/trades/v1"
#: a file of one of these names that does not say this is somebody else's: it is not read
ITEMS_MARK, TRADES_MARK = "the-seed/items/", "the-seed/trades/"
#: what money is called beside the ids of items
MONEY = "money"
#: the most money anybody has, the most of one item where its author says no other number, and the most they may say
MAX_MONEY, MOST, MAX_MOST = 1_000_000_000, 99, 9_999
MAX_ITEMS, MAX_TRADES, MAX_ALIASES, MAX_SIDES = 5_000, 200, 8, 8
#: the most trades of the pack's own file, the most zones one of them names, and the most one player makes of a trade in a day
MAX_PACK_TRADES, MAX_ZONES, MAX_DAILY = 100, 200, 9_999
#: what a message calls that file
PACK_TRADES = f"{TRADES_FILE} (beside world-pack.yaml)"
#: what items.yaml may be, for so many: its bytes, and the nodes of its YAML (any other file: `MAX_FILE_BYTES`, `ValidationLimits.yaml_nodes`)
ITEMS_BYTES, ITEMS_NODES = 4 * 1024 * 1024, 40 * MAX_ITEMS
#: the most a weapon adds to a blow, armour to a defense, and a drink to what one has left
MAX_WEAPON = MAX_ARMOR = MAX_HEALS = 9_999
#: the most rounds between two drinks, and the longest odds of a thing a foe leaves
MAX_WAIT, MAX_ODDS = 20, 10_000
ITEM_CHARS, UNIT_CHARS, ABOUT_CHARS, TRADE_CHARS, TRIGGER_CHARS = 20, 4, 60, 40, 160
#: the moves of a fight as they are written (`theseed.session.fighting.MOVE_NAMES`)
MOVE_WORDS = ("攻擊", "防守", "重擊", "逃跑")
#: how many trades that can never be made the audit of a pack lists
MAX_LISTED = 20
#: what a thing is counted in where its author does not say
UNIT = "個"
#: the fewest minutes after which there may be more of something
MIN_RESTOCK = 60
_ITEM_KEYS = {"name", "unit", "about", "aliases", "most", "weapon", "hands", "armor", "part", "heals", "wait"}
_TRADE_KEYS = {"id", "name", "flag", "npc", "trigger", "gives", "gets", "stock", "once", "daily", "requires_flags", "until_flags", "phases", "foe", "rests"}
#: of a trade of the pack: those, but for what is of one zone alone
_PACK_KEYS = {"id", "name", "trigger", "gives", "gets", "stock", "once", "daily", "requires_flags", "until_flags", "zones"}
_FLAG_KEYS = {"id", "name", "flag", "gives", "gets"}
_FOE_KEYS = {"id", "name", "foe", "gets", "daily"}


def counts(value, where: str, errors: list[str], *, least: int = 1) -> dict[str, int]:
    """`{money: 300, <item id>: 1}` as it is written; what is wrong with it goes to `errors`. (`least`: of money. Of an item one at least.)"""
    if not isinstance(value, dict) or not 1 <= len(value) <= MAX_SIDES:
        errors.append(f"{where}: must map money, or the id of an item, to how many (1 to {MAX_SIDES} of them)")
        return {}
    out = {}
    for key, n in value.items():
        if not (isinstance(key, str) and NAME_RE.fullmatch(key)):
            errors.append(f"{where}: {_show(key)} is not the id of an item")
        elif not _is_int(n, least if key == MONEY else 1) or n > (MAX_MONEY if key == MONEY else MAX_MOST):
            errors.append(f"{where}.{key}: must be a whole number of at least {least if key == MONEY else 1} and at most "
                          f"{MAX_MONEY if key == MONEY else MAX_MOST}" + (" ([fewest, most] is for what a foe leaves)" if isinstance(n, list) else ""))
        else:
            out[key] = n
    return out


def _ranges(gets, where: str, errors: list[str], but=frozenset()) -> tuple[dict, dict[str, int]]:
    """(what a foe leaves with the most of each thing, the fewest of those written as [fewest, most]). `but`: those that are not always there. What is no range stays as it is, and `counts` says so."""
    if not isinstance(gets, dict):
        return gets, {}
    least = {key: n[0] for key, n in gets.items() if isinstance(n, list) and len(n) == 2 and _is_int(n[0]) and _is_int(n[1]) and n[0] < n[1]}
    for key in (key for key, n in gets.items() if isinstance(n, list) and key not in least):
        errors.append(f"{where}.{_show(key)}: must be a whole number, or [fewest, most]: two of them, the first 0 or more and the second greater")
    if least and not any(least.get(key, 1) for key in gets if key not in but or but.issuperset(gets)):
        errors.append(f"{where}: there may be nothing at all: of one of them write 1 or more as the fewest")
    return {key: n[1] if key in least else n for key, n in gets.items() if key in least or not isinstance(n, list)}, least


def _seldom(gets, where: str, errors: list[str]) -> tuple[dict, dict[str, int], tuple[str, ...], tuple[str, ...]]:
    """(what a foe leaves with the number alone of each thing, those that are there one time in so many, those that are there once for a player,
    those the first time has one of), of things written as `{count: 1, one_in: 12, once: true}` or `{count: [0, 2], first: true}`. What is written otherwise stays as it is."""
    if not isinstance(gets, dict):
        return gets, {}, (), ()
    out, odds, single, first = dict(gets), {}, [], []
    for key, some in ((key, some) for key, some in gets.items() if isinstance(some, dict)):
        at = f"{where}.{_show(key)}"
        _unknown(some, {"count", "one_in", "once", "first"}, at, errors)
        out[key] = some.get("count", 1)
        if "one_in" in some and (not _is_int(some["one_in"], 2) or some["one_in"] > MAX_ODDS):
            errors.append(f"{at}: one_in must be a whole number from 2 to {MAX_ODDS}: it is there one time in so many")
        elif "one_in" in some:
            odds[key] = some["one_in"]
        if not _is_bool(some.get("once", False)):
            errors.append(f"{at}: once must be true or false: whether a player gets it a single time")
        elif some.get("once"):
            single.append(key)
        if not _is_bool(some.get("first", False)) or some.get("first") and not (set(some) == {"count", "first"} and isinstance(some["count"], list) and some["count"][:1] == [0]):
            errors.append(f"{at}: first is true beside a count of [0, most] and nothing else: the first time there is one at least")
        elif some.get("first"):
            first.append(key)
    if (odds or single) and all(key in odds or key in single for key in gets):
        errors.append(f"{where}: there may be nothing at all: of one of them write neither one_in nor once")
    return out, odds, tuple(single), tuple(first)


def _read(path: Path, errors: list[str], root, session, mark: str, schema: str, keys: set[str], limit: int | None = None,
          nodes: int | None = None, label: str | None = None) -> tuple[dict | None, list[str]]:
    """(the mapping of a file that says it is the engine's, or None; the warnings)."""
    from .loader import MAX_FILE_BYTES, _decode_text                 # (which reads this module)
    where = label or path.name
    limit = MAX_FILE_BYTES if limit is None else limit
    try:
        raw = read_limited(path, limit, root)
    except OSError as failure:
        errors.append(f"{where}: cannot be read ({failure.strerror or type(failure).__name__})")
        return None, []
    text = _decode_text(raw, where, errors, limit, session.meter)
    if text is None:
        return None, []
    try:
        data = session.yaml(text, refuse_escaped_format=True, nodes=nodes)
    except yaml.YAMLError as failure:
        if mark in text:
            errors.append(f"{where}: does not parse ({_short(failure)})")
            return None, []
        data = None
    declared = data.get("schema") if isinstance(data, dict) else None
    if not isinstance(declared, str) or not declared.startswith(mark):
        if isinstance(root, PackRoot) and root.reads is not None:
            root.reads.pop("/".join(root.parts(path)), None)
        return None, [f'{where}: it does not say "schema": "{schema}" at its beginning, so it is not read']
    reject_format_characters(text, where, errors)
    if declared != schema:
        errors.append(f"{where}: must be a mapping whose schema is {schema}")
        return None, []
    _unknown(data, {"schema", *keys}, where, errors)
    return data, []


def name_words(line: str) -> tuple[str, set[int]]:
    """A line as names are read (as_read), but keep line breaks and remember where a Latin word must not be cut."""
    text = "\n".join(fold_name(row) for row in line.split("\n")).translate(IN_TRADITIONAL)
    joined, at = set(), 0
    for i, ch in enumerate(text):
        if ch != " ":
            if i and _latin_or_digit(ch) and _latin_or_digit(text[i - 1]):
                joined.add(at)
            at += 1
    return text.replace(" ", ""), joined


def mentions(name: str, said: str, joined: set[int]) -> bool:
    return bool(name) and any(m.start() not in joined and m.end() not in joined for m in re.finditer(re.escape(name), said))


def parse_items(path: Path, errors: list[str], root, session) -> tuple[dict[str, Item] | None, list[str]]:
    """(the items by id, or None for a file that is not the engine's; the warnings)."""
    data, notes = _read(path, errors, root, session, ITEMS_MARK, ITEMS_SCHEMA, {"items"}, ITEMS_BYTES, ITEMS_NODES)
    if data is None:
        return None, notes
    items = data.get("items", {})
    if not isinstance(items, dict) or len(items) > MAX_ITEMS:
        errors.append(f"{ITEMS_FILE}: items must map an id to an item, {MAX_ITEMS} of them at most")
        return {}, notes
    out: dict[str, Item] = {}
    called: dict[str, str] = {}
    for key, item in items.items():
        where = f"{ITEMS_FILE}: items.{key if isinstance(key, str) else _show(key)}"
        if not (isinstance(key, str) and NAME_RE.fullmatch(key)) or key == MONEY:
            errors.append(f"{ITEMS_FILE}: items: {_show(key)} is not an id (a name, and not {MONEY})")
            continue
        if not isinstance(item, dict):
            errors.append(f"{where}: must be a mapping")
            continue
        _unknown(item, _ITEM_KEYS, where, errors)
        for name, limit, given in (("name", ITEM_CHARS, None), ("unit", UNIT_CHARS, UNIT), ("about", ABOUT_CHARS, "")):
            if not (name in item or given is not None) or name in item and not one_line(item[name], limit):
                errors.append(f"{where}: {name} {line_rule(limit)}")
        aliases, most = item.get("aliases", []), item.get("most", MOST)
        if not isinstance(aliases, list) or len(aliases) > MAX_ALIASES or not all(one_line(a, ITEM_CHARS) for a in aliases):
            errors.append(f"{where}: aliases must be a list of at most {MAX_ALIASES}, each one line of 1 to {ITEM_CHARS} characters")
            continue
        if not _is_int(most, 1) or most > MAX_MOST:
            errors.append(f"{where}: most must be a whole number from 1 to {MAX_MOST}: how many one player may have")
            continue
        if "weapon" in item and (not _is_int(item["weapon"], 0) or item["weapon"] > MAX_WEAPON):
            errors.append(f"{where}: weapon must be a whole number from 0 to {MAX_WEAPON}: what it adds to a blow")
            continue
        for name, limit, what in (("armor", MAX_ARMOR, "what it adds to the defense of who has it on"), ("heals", MAX_HEALS, "what a drink of it gives back in a fight")):
            if name in item and (not _is_int(item[name], 1) or item[name] > limit):
                errors.append(f"{where}: {name} must be a whole number from 1 to {limit}: {what}")
        if "wait" in item and not ("heals" in item and _is_int(item["wait"], 1) and item["wait"] <= MAX_WAIT):
            errors.append(f"{where}: wait must be a whole number from 1 to {MAX_WAIT}, and stand beside heals: for how many rounds after one nobody drinks another")
        if "hands" in item and not ("weapon" in item and _is_int(item["hands"], 1) and item["hands"] <= 2):
            errors.append(f"{where}: hands must be 1 or 2, and stand beside weapon: with one that takes both, no armor whose part is {SHIELD} counts")
        if "part" in item and not ("armor" in item and isinstance(item["part"], str) and NAME_RE.fullmatch(item["part"])):
            errors.append(f"{where}: part must be a name, and stand beside armor: of two that cover the same part the better one counts")
        if not all(isinstance(item.get(name, ""), str) for name in ("name", "unit", "about")):
            continue
        made = Item(key, item.get("name", "").strip(), item.get("unit", UNIT).strip(), item.get("about", "").strip(), tuple(a.strip() for a in aliases), most,
                    item.get("weapon"), item.get("armor", 0), item.get("part", ""), item.get("heals", 0), item.get("hands", 1), item.get("wait", 0))
        for said in dict.fromkeys(map(as_read, (made.name, *made.aliases))):
            if said in called:
                errors.append(f"{where}: {_show(said)} is what {called[said]} is called too: a player's word has to tell one from the other")
            called.setdefault(said, key)
        out[key] = made
    return out, notes


def parse_pack_trades(path: Path, errors: list[str], root, session) -> tuple[tuple[Trade, ...], list[str]]:
    """(the trades of the pack's own file, the warnings)."""
    return parse_trades(path, errors, root, session, everywhere=True)


def parse_trades(path: Path, errors: list[str], root, session, *, everywhere: bool = False) -> tuple[tuple[Trade, ...], list[str]]:
    """(the trades of a zone, the warnings)."""
    label, limit = (PACK_TRADES, MAX_PACK_TRADES) if everywhere else (TRADES_FILE, MAX_TRADES)
    data, notes = _read(path, errors, root, session, TRADES_MARK, TRADES_SCHEMA, {"trades"}, label=label)
    if data is None:
        return (), notes
    items = data.get("trades")
    if not isinstance(items, list) or not 1 <= len(items) <= limit:
        errors.append(f"{label}: trades must be a list of 1 to {limit}")
        return (), notes
    out, ids = [], set()
    for i, item in enumerate(items):
        where = f"{label}: trades[{i}]"
        if not isinstance(item, dict) or not (isinstance(item.get("id"), str) and NAME_RE.fullmatch(item["id"])):
            errors.append(f"{where}: must be a mapping with an id that is a name")
            continue
        where = f"{label}: {item['id']}"
        if item["id"] in ids:
            errors.append(f"{where}: the id is used twice")
        ids.add(item["id"])
        if (trade := _trade(item, where, errors, everywhere)) is not None:
            out.append(trade)
    return tuple(out), notes


def _trade(item: dict, where: str, errors: list[str], everywhere: bool = False) -> Trade | None:
    before = getattr(errors, "total", len(errors))
    say = lambda what: errors.append(f"{where}: {what}")          # noqa: E731
    with_flag = "flag" in item and not everywhere
    if everywhere and (other := sorted(key for key in _TRADE_KEYS - _PACK_KEYS if key in item)):
        say(f"it is there in many zones, and {', '.join(other)} are of one: write such a trade in that zone's {TRADES_FILE}")
    _unknown(item, _TRADE_KEYS | _PACK_KEYS if everywhere else _TRADE_KEYS, where, errors)
    if with_flag:
        if not (isinstance(item["flag"], str) and NAME_RE.fullmatch(item["flag"])):
            say("flag must be the name of a flag of this zone")
        if other := sorted(key for key in _TRADE_KEYS - _FLAG_KEYS if key in item):
            say(f"with flag it happens as the flag is set, for whom and whenever that is: {', '.join(other)} have no place in it")
    with_foe = "foe" in item and not everywhere
    if with_foe:
        if not (isinstance(item["foe"], str) and NAME_RE.fullmatch(item["foe"])):
            say("foe must be the id of a foe of this zone")
        if other := sorted(key for key in _TRADE_KEYS - _FOE_KEYS if key in item):
            say(f"with foe it is what they leave whenever they are beaten: {', '.join(other)} have no place in it")
    if not one_line(item.get("name"), TRADE_CHARS):
        say(f"name {line_rule(TRADE_CHARS)}")
    if not with_flag and not with_foe and not one_line(item.get("trigger"), TRIGGER_CHARS):
        say(f"trigger {line_rule(TRIGGER_CHARS)}: what a player does that makes this trade (or flag: the flag it comes with, or foe: whom it is taken from)")
    if "npc" in item and not everywhere and not (isinstance(item["npc"], str) and NAME_RE.fullmatch(item["npc"])):
        say("npc must be the id of an NPC of this zone")
    least, odds, single, first = {}, {}, (), ()
    if with_foe and "gets" in item:
        gets, odds, single, first = _seldom(item["gets"], f"{where}: gets", errors)
        gets, least = _ranges(gets, f"{where}: gets", errors, but={*odds, *single})
        item = {**item, "gets": gets}
    sides = {side: counts(item[side], f"{where}: {side}", errors) if side in item else {} for side in ("gives", "gets")}
    if not ("gives" in item or "gets" in item):
        say("gives (what the player hands over), gets (what they are given), or both")
    stock, every = item.get("stock"), None
    if isinstance(stock, dict):
        _unknown(stock, {"count", "every_min"}, f"{where}: stock", errors)
        stock, every = stock.get("count"), stock.get("every_min")
        if every is not None and not _is_int(every, MIN_RESTOCK):
            say(f"stock.every_min must be a whole number of minutes of the world, {MIN_RESTOCK} or more")
    if "stock" in item and not _is_int(stock, 1):
        say("stock must be how many there are for everybody (1 or more), or {count: how many, every_min: after how long there are as many again}")
    if not _is_bool(item.get("once", False)):
        say("once must be true or false")
    if "daily" in item and (not _is_int(item["daily"], 1) or item["daily"] > MAX_DAILY):
        say(f"daily must be a whole number from 1 to {MAX_DAILY}: how often one player makes it in a day of the world")
    if "daily" in item and item.get("once") is True:
        say("once is less than any daily: write one of the two")
    if not _is_bool(item.get("rests", False)):
        say("rests must be true or false")
    elif item.get("rests") and "daily" not in item and not everywhere:
        say("rests is a night at an inn, and the last one is known by its daily: write one beside it")
    for key in ("requires_flags", "until_flags"):
        if not _flag_ref_list(item.get(key, [])):
            say(f"{key} must be a list of flag names or <zone_id>/<flag> references")
        elif everywhere and any("/" not in flag for flag in item.get(key, [])):
            say(f"{key}: a flag of a trade that is there in many zones is written with its zone (<zone_id>/<flag>)")
    zones = item.get("zones", []) if everywhere else []
    if not isinstance(zones, list) or everywhere and "zones" in item and not 1 <= len(zones) <= MAX_ZONES or not all(isinstance(z, str) and z for z in zones) \
            or len(set(zones)) != len(zones):
        say(f"zones must be a list of 1 to {MAX_ZONES} zone ids, each once (without it: every zone)")
    if not _name_list(item.get("phases", [])):
        say("phases must be a list of names")
    if getattr(errors, "total", len(errors)) > before:
        return None
    return Trade(item["id"], item["name"].strip(), item.get("flag"), item.get("npc"), item.get("trigger", "").strip(), sides["gives"], sides["gets"],
                 stock, every, item.get("once", False), tuple(item.get("requires_flags", ())), tuple(item.get("until_flags", ())), tuple(item.get("phases", ())),
                 item.get("daily"), everywhere, tuple(zones), item.get("foe"), least, odds, single, item.get("rests", False), first)


def file_of(trade: Trade) -> str:
    """The file a trade is written in, as a message says it."""
    return PACK_TRADES if trade.everywhere else TRADES_FILE


def in_zone(own: tuple[Trade, ...], of_the_pack: tuple[Trade, ...], zone_id) -> tuple[Trade, ...]:
    """The trades that are there in a zone: its own, and those of the pack that are in this zone and whose id none of its own has. (The one
    that is nearer counts: a zone has its own price for what is sold everywhere.)"""
    ids = {trade.id for trade in own}
    return (*own, *(trade for trade in of_the_pack if trade.id not in ids and (not trade.zones or zone_id in trade.zones)))


# --------------------------------------------------------------------------- what they say of the rest of the pack


def trade_refs(zone):
    """(where, the flag) of every flag the trades of a zone wait for or end by: one of this zone by its name, though a trade of the pack
    has to write it with its zone."""
    home = f"{_home(zone)}/"
    for trade in zone.trades:
        for key in ("requires_flags", "until_flags"):
            for flag in getattr(trade, key):
                yield f"{file_of(trade)}: {trade.id}.{key}", flag.removeprefix(home) if trade.everywhere else flag


def trade_texts(zone) -> list[tuple[str, str, str | None]]:
    """(what it is, the text, the id of the NPC it is with) of every text of the trades that models are told."""
    items = zone.items or {}
    return [(f"{file_of(trade)}: {trade.id}", " ".join((trade.name, trade.trigger, *(items[key].name for key in (*trade.gives, *trade.gets) if key in items))), trade.npc)
            for trade in zone.trades]


def trade_problems(zone, phases, declared, add, steps: int | None = None) -> str | None:
    """What the trades of a zone name is there, nobody gets something for nothing again and again, and what somebody new has is one account.
    What could not be looked through in `steps` is given back in words, else None."""
    from .analysis import shared_flags_of

    starts = zone.starts_with
    if zone.items is None:
        if zone.trades or zone.pack_trades:
            add(f"{TRADES_FILE if any(not trade.everywhere for trade in zone.trades) else PACK_TRADES}: the pack has no {ITEMS_FILE} beside world-pack.yaml: nobody would keep count of what changes hands")
        if starts:
            add(f"world-pack.yaml newcomer.carries: it counts things, and the pack has no {ITEMS_FILE} beside it; write lines alone")
        return
    offers = {}
    for trade in zone.trades:
        if offers.setdefault(as_read(trade.name), trade.id) != trade.id:
            add(f"{file_of(trade)}: {trade.id}: {_show(trade.name)} is the name of another trade in this zone")
    for line in zone.carries:                     # (one account: what is counted is not told of in a line too, which no sale changes)
        said, joined = name_words(line)
        for key, name in [(MONEY, zone.currency), *((item.id, name) for item in zone.items.values() for name in (item.name, *item.aliases))]:
            # (a name of one character is in many a word: it is one where the word ends)
            word = as_read(name)
            if mentions(word, said, joined) if len(word) > 1 else word and re.search(rf"{re.escape(word)}(?=$|[^\w]|[和與跟及或的])", said):
                add(f"world-pack.yaml newcomer.carries: {_show(line)} speaks of {_show(name)}, which is counted: write {{{key}: how many}} among the "
                    "lines, and leave it out of them")
                break
    sides = [("world-pack.yaml newcomer.carries", starts), *((f"{file_of(trade)}: {trade.id}.{side}", getattr(trade, side)) for trade in zone.trades
                                                             for side in ("gives", "gets"))]
    for where, side in sides:
        for key, n in side.items():
            if key == MONEY:
                if not zone.currency:
                    add(f"{where}: there is money in it, and world-pack.yaml does not say what it is called (ruleset.currency_name)")
            elif key not in zone.items:
                add(f"{where}: {_show(key)} is not an item of {ITEMS_FILE}")
            elif n > zone.items[key].most:
                add(f"{where}: {n} of {_show(key)}, and nobody has more than {zone.items[key].most} (most)")
    calls = {as_read(name): f"what {foe.id!r} is called (foes.json)" for foe in zone.foes for name in (foe.name, *foe.aliases)} | dict.fromkeys(MOVE_WORDS, "a move of a fight")
    for item, name in ((item, name) for item in zone.items.values() if item.heals for name in (item.name, *item.aliases)):
        if (other := next((word for word in calls if word in as_read(name) or as_read(name) in word), None)) is not None:
            add(f"{ITEMS_FILE}: items.{item.id}: {_show(name)} heals, and is drunk by its name: {_show(other)} is {calls[other]}, and one may not be in the other")
    for trade in zone.trades:
        if not (trade.brought or trade.npc or trade.gets) and (heals := next((key for key in trade.gives if key in zone.items and zone.items[key].heals), None)) is not None:
            add(f"{file_of(trade)}: {trade.id}: {_show(heals)} heals, and is drunk in a fight and nowhere else: a trade that takes it and gives nothing would take it for nothing; leave it out")
    home, shared = _home(zone), shared_flags_of(zone)
    npcs, with_flag = {npc.id for npc in zone.npcs}, {}
    for trade in zone.trades:
        where = f"{file_of(trade)}: {trade.id}"
        if trade.everywhere:                    # trade_refs removes this zone's prefix for the local declaration check
            for key in ("requires_flags", "until_flags"):
                for ref in getattr(trade, key):
                    owner, _, flag = ref.partition("/")
                    if owner == home and shared.get(flag) != owner:
                        add(f"{where}.{key}: {_show(ref)} is not listed in shared_flags with owner {_show(owner)}")
        if trade.npc is not None and trade.npc not in npcs:
            meant = next((npc.id for npc in zone.npcs if npc.path.stem == trade.npc), None)          # (a card's file is not its npc_id)
            add(f"{where}: npc: {_show(trade.npc)} is not an NPC of this zone" + (f" (npcs/{trade.npc}.md is {_show(meant)})" if meant else ""))
        for phase in trade.phases:
            if phase not in phases:
                add(f"{where}: phases: {_show(phase)} is not a phase of this zone")
        if trade.flag is not None:
            if trade.flag not in declared:
                add(f"{where}: flag: {_show(trade.flag)} is not declared in this zone")
            if trade.flag in with_flag:
                add(f"{where}: flag: {_show(trade.flag)} brings {with_flag[trade.flag]} already; one flag, one trade")
            with_flag.setdefault(trade.flag, trade.id)
    foes, left = {foe.id: foe for foe in zone.foes}, {}
    for trade in zone.trades:
        if trade.foe is not None:
            if trade.foe not in foes:
                add(f"{TRADES_FILE}: {trade.id}: foe: {_show(trade.foe)} is not a foe of this zone (foes.json)")
            if trade.foe in left:
                add(f"{TRADES_FILE}: {trade.id}: foe: {_show(trade.foe)} leaves {left[trade.foe]} already; one foe, one trade")
            left.setdefault(trade.foe, trade.id)
        if trade.gives and trade.flag is not None and (foe := next((foe for foe in foes.values() if foe.wins == trade.flag), None)) is not None:
            add(f"{TRADES_FILE}: {trade.id}: flag: {_show(trade.flag)} is set by beating {_show(foe.id)} (foes.json, wins), and a fight that is won takes "
                "nothing: whoever has none of it could never win; write what is given in a trade of its own")
    for trade in zone.trades:
        if _again(trade) and trade.stock is None and trade.daily is None and is_gift(trade):
            add(f"{file_of(trade)}: {trade.id}: a player could take it again and again for nothing: say what they give for it, or once, daily or "
                "stock (or flag, for what a quest brings, or foe, for what somebody leaves who is beaten)")
    again = [trade for trade in zone.trades if _again(trade)]
    found, whole = rounds(again, _times(zone, again), steps)
    for places in found:
        made = [again[at] for at in places]
        add(f"{TRADES_FILE}: {_listed([trade.id for trade in made])}: whoever makes {'the two of ' if len(made) == 2 else ''}them in turn "
            f"({_show(_even(made))}) has more each time; a thing is sold for no more than it is bought for")
    if len(found) == MAX_ROUNDS:
        add(f"{TRADES_FILE}: there may be more ways round that pay; {MAX_ROUNDS} are listed")
    return None if whole else f"{TRADES_FILE}: {_not_known(steps)}"


def trades_across(zones, steps: int | None = None, unfinished: list[str] | None = None) -> list[str]:
    """The warnings only the zones together show: what has to be given and is to be had nowhere, what pays when it is carried from one zone to
    another, and what pays for as long as `once` and `stock` let it (either of which an author may want). Each is listed up to a number,
    however many there are. What could not be looked through in `steps` goes to `unfinished`, or is a warning too without it."""
    zones = [zone for zone in zones if zone.items is not None]
    # (one of the pack is one trade, in however many zones it is; that of one zone alone is of its own)
    homes: dict[int, set[int]] = {}
    every_one: list[tuple] = []
    for at, zone in enumerate(zones):
        for trade in zone.trades:
            if id(trade) not in homes:
                every_one.append((zone, trade))
            homes.setdefault(id(trade), set()).add(at)
    had = {key for zone in zones for key in (*zone.starts_with, *(key for trade in zone.trades for key in trade.gets))}
    never = [(zone, trade, key) for zone, trade in every_one for key in trade.gives if key not in had]
    out = [f"{_where(zone, trade)}: {_show(key)} has to be given, and nothing in this world pack gives it to a player: "
           "it can never be made" for zone, trade, key in never[:MAX_LISTED]]
    if len(never) > MAX_LISTED:
        out.append(f"{TRADES_FILE}: {len(never) - MAX_LISTED} more trades take what nothing gives, and are not listed")
    every = [(zone, trade) for zone, trade in every_one if not trade.brought]
    again = [(zone, trade) for zone, trade in every if _again(trade)]
    known = True
    for some, for_ever in ((again, True), (every, False)):
        if not for_ever and len(again) == len(every):
            break
        found, whole = rounds([trade for _, trade in some], [time for zone, trade in some for time in _times(zone, (trade,))], steps)
        known = known and whole
        for places in found:
            made = [some[at] for at in places]
            if set.intersection(*(homes[id(trade)] for _, trade in made)) if for_ever else all(_again(trade) for _, trade in made):
                continue                              # (said by a zone where all of them are; or of those that pay for ever)
            who, key = _listed([_where(zone, trade) for zone, trade in made]), _show(_even([trade for _, trade in made]))
            out.append(f"{who}: whoever goes {'back and forth' if len(made) == 2 else 'round'} between them ({key}) has more each time; as it is, "
                       "unless you mean it" if for_ever else
                       f"{who}: whoever makes them has more ({key}), for as long as once and stock let them; as it is, unless you mean it")
        if len(found) == MAX_ROUNDS:
            out.append(f"{TRADES_FILE}: there may be more ways round that pay; {MAX_ROUNDS} were looked at")
    if not known:                                     # (whatever was found on the way)
        (out if unfinished is None else unfinished).append(f"{TRADES_FILE} of all zones: {_not_known(steps)}")
    return out


def _where(zone, trade: Trade) -> str:
    return f"{PACK_TRADES if trade.everywhere else f'{_label(zone)}/{TRADES_FILE}'}: {trade.id}"


def _not_known(steps: int | None) -> str:
    return (f"to go through the ways round of these trades takes more than {steps} steps: whether any way round them pays is not known "
            "(fewer trades of many things at once are looked through sooner)")


def _listed(names: list[str]) -> str:
    """`a, b and c`, of very many the first ones."""
    if len(names) > MAX_SIDES:
        names = [*names[:MAX_SIDES], f"{len(names) - MAX_SIDES} more"]
    return " and ".join((", ".join(names[:-1]), names[-1])) if len(names) > 1 else names[0]


def _even(trades) -> str:
    """The thing a way round is told by: one that is given and got again, before money."""
    both = {key for trade in trades for key in trade.gives} & {key for trade in trades for key in trade.gets}
    return min(both, key=lambda key: (key == MONEY, key), default=MONEY)


def _home(zone) -> str:
    return (zone.env or {}).get("zone_id") or (zone.readme_meta or {}).get("zone_id") or _label(zone)


def _times(zone, trades) -> list[tuple]:
    """Of each trade the flags it waits for and those it ends by, by a name that is the same in every zone."""
    home = _home(zone)
    return [tuple({flag if "/" in flag else f"{home}/{flag}" for flag in side} for side in (trade.requires_flags, trade.until_flags)) for trade in trades]


def _label(zone) -> str:
    try:
        return zone.path.relative_to(zone.root).as_posix()
    except (ValueError, AttributeError, TypeError):
        return getattr(zone.path, "name", str(zone.path))


def _again(trade: Trade) -> bool:
    """Whether one player may make it as often as they like, if after a while."""
    return not trade.brought and not trade.once and (trade.stock is None or trade.every_min is not None)
