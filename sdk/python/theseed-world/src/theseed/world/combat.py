"""The rules of a fight: who loses how much, what the foe does next, and when it is over.

One table of rules for whoever shows a fight, a text or a picture. A round is worked out of the fight as it stands and of what the
player does (`play`), and of nothing else: neither a model nor a client has a number to give. A die is a function of the fight's
seed, the round and what it is thrown for (`roll`), so there is no die that was thrown already: a round that did not count, for it was
taken back or its connection was lost, comes out the same when it is played again.

A fight is plain JSON data, kept beside what the player was told of the world (`World.living_state`), and gone once it is over.
"""

from __future__ import annotations

import hashlib
import re
from dataclasses import dataclass

from theseed.core.ids import NAME_RE
from theseed.core.types import Foe, FoeMove, Hero, Item

#: what a player may do in a round
STRIKE, HEAVY, GUARD, FLEE = MOVES = ("strike", "heavy", "guard", "flee")
#: ... and what one may who has something that heals (`Item.heals`)
DRINK = "drink"
#: how a fight ends
WON, FELL, FLED = ENDS = ("won", "fell", "fled")
FIGHT_KEYS = {"zone", "foe", "seed", "round", "hp", "foes", "next", "open", "tries", "told"}
#: ... and of these what was told of it (`theseed.session.fighting.told_after`): which turns of it a writer had, each round in a word, the engine's
#: sentences that were used (by their marks), and which way each move was seen coming (the last: what comes now). Nothing of a round follows from it,
#: and no text is in it: what a player read is in their dialogue alone, and goes with it
TOLD_KEYS = ("beats", "log", "used", "tells")

#: what a blow is worth, in percent: a tenth more or less by chance, to one who is off balance, to one on guard, and to one who has
#: just struck with all their might and can neither step aside nor hold up a weapon
SWING, OPEN, GUARDED, SPENT = 10, 150, 35, 200
#: how much likelier each try to get away is than the one before
FLEE_STEP = 25
#: the round in which both sides have had enough, whatever a pack's numbers are: no fight is one that nobody can end
LAST_ROUND = 300
#: the most of what a save may hold
MAX_SEED, MAX_ROUND, MAX_HP, MAX_COUNT, MAX_TOLD = 2 ** 63 - 1, 1_000_000, 10_000_000, 12, 200


@dataclass(frozen=True)
class Round:
    """What a round came to. `did` is the player's move and `foe_move` the foe's, None while they were off balance and did nothing; `dealt`
    and `taken` are what the two sides lost to each other, `felled` how many of them that brought down; `kept_off` says that the foe's
    move came to nothing before the guard, and left them off balance for the round after. `end` is one of ENDS, or None while the
    fight goes on (in the round LAST_ROUND both let go of each other: FLED), and `fight` what it is after the round (None once it is over); `hp` and `foes` are what the two sides have left either
    way, and `number` which round it was. Of a DRINK `drunk` is what was drunk and `healed` what it gave back."""

    did: str
    foe_move: FoeMove | None
    dealt: int
    felled: int
    taken: int
    kept_off: bool
    end: str | None
    hp: int
    foes: tuple[int, ...]
    number: int
    fight: dict | None
    drunk: Item | None = None
    healed: int = 0


def roll(seed: int, number: int, what: str, sides: int) -> int:
    """The die thrown for `what` in the round `number`: from 0 to `sides` - 1, always the same one."""
    return int.from_bytes(hashlib.sha256(f"{seed}:{number}:{what}".encode()).digest()[:8], "big") % sides


def _blow(power: int, defense: int, level: int, share: int, swing: int) -> int:
    """What a blow of `power` takes from one with `defense`, by one of `level`: `share` percent of it, and what was thrown."""
    if power <= 0 or share <= 0:
        return 0
    stands = 180 + 18 * level
    return max(1, power * (100 - SWING + swing) * share * stands // (100 * 100 * (defense + stands)))


def plain(power: int, defense: int, level: int) -> int:
    """What an ordinary blow takes when nothing is thrown for it: for whoever shows a fight that is not played by rounds."""
    return _blow(power, defense, level, 100, SWING)


def _next(foe: Foe, seed: int, number: int) -> str:
    at = roll(seed, number, "move", sum(move.often for move in foe.moves))
    for move in foe.moves:
        if at < move.often:
            return move.id
        at -= move.often
    raise AssertionError("a move is always drawn")  # pragma: no cover


def begin(foe: Foe, hero: Hero, zone_id: str, seed: int) -> dict:
    """A fight that begins: no die is thrown for it, and what the foe does first is the first its author wrote."""
    return {"zone": zone_id, "foe": foe.id, "seed": seed, "round": 1, "hp": hero.hp, "foes": [foe.hp] * foe.count, "next": foe.moves[0].id,
            "open": False, "tries": 0, "told": {**{key: [] for key in TOLD_KEYS}, "tells": [f"{foe.moves[0].id}:0"]}}


def coming(fight: dict, foe: Foe) -> FoeMove | None:
    """What the foe is about to do; None while they are off balance (`open`), and do nothing."""
    return None if fight["open"] else next(move for move in foe.moves if move.id == fight["next"])


def play(fight: dict, foe: Foe, hero: Hero, did: str, drunk: Item | None = None) -> Round:
    """The round of `fight` in which the player does `did`: the player first, then whoever of the foe still stands. `fight` is not changed.
    With DRINK `drunk` is what they drink: it gives back what it `heals`, and no more than they began with."""
    if did not in MOVES and (did != DRINK or drunk is None):
        raise ValueError(f"a move is one of {', '.join(MOVES)}, or {DRINK} with something to drink")
    seed, number, foes, hp = fight["seed"], fight["round"], list(fight["foes"]), fight["hp"]
    move, dealt, felled, healed = coming(fight, foe), 0, 0, 0 if did != DRINK else min(drunk.heals, hero.hp - hp)
    hp += healed

    def over(end: str | None, taken: int = 0, kept_off: bool = False) -> Round:
        end = FLED if end is None and number >= LAST_ROUND else end
        after = None if end is not None else {**fight, "round": number + 1, "hp": hp, "foes": foes, "next": _next(foe, seed, number + 1),
                                              "open": kept_off, "tries": fight["tries"] + (did == FLEE)}
        if after is not None and did == DRINK:
            after["drink_at"] = number + 1 + drunk.wait
        return Round(did, move, dealt, felled, taken, kept_off, end, hp, tuple(foes), number, after, drunk, healed)

    if did in (STRIKE, HEAVY):
        at = next(i for i, left in enumerate(foes) if left > 0)
        dealt = min(foes[at], _blow(hero.heavy if did == HEAVY else hero.attack, foe.defense, hero.level, 100 if move else OPEN,
                                    roll(seed, number, "blow", 2 * SWING + 1)))
        foes[at] -= dealt
        felled = int(foes[at] == 0)
        if not any(foes):
            return over(WON)
    elif did == FLEE and (move is None or roll(seed, number, "flee", 100) < foe.flee + FLEE_STEP * fight["tries"]):
        return over(FLED)
    if move is None:
        return over(None)
    if did == GUARD and move.opens:
        return over(None, kept_off=True)
    standing = min(move.by, sum(left > 0 for left in foes))
    taken = min(hp, _blow(move.hit * standing, hero.defense, foe.level, {GUARD: GUARDED, HEAVY: SPENT}.get(did, 100),
                          roll(seed, number, "hit", 2 * SWING + 1)))
    hp -= taken
    return over(FELL if hp == 0 else None, taken)


def mark(fight: dict) -> str:
    """The name of this one fight, for whoever gives something for it once: it tells nothing of the seed."""
    return hashlib.sha256(f"fight:{fight['zone']}:{fight['foe']}:{fight['seed']}".encode()).hexdigest()[:24]


def _whole(value, least: int, most: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and least <= value <= most


def check_fight(fight) -> None:
    """ValueError unless `fight` may be one that goes on, whatever the pack has."""
    if not isinstance(fight, dict) or set(fight) - {"drink_at"} != FIGHT_KEYS:
        raise ValueError(f"living: fight holds {', '.join(sorted(FIGHT_KEYS))}")
    foes, told = fight["foes"], fight["told"]
    if not isinstance(told, dict) or set(told) != set(TOLD_KEYS) or not all(
            isinstance(some, list) and len(some) <= MAX_TOLD and all(isinstance(word, str) and len(word) <= 80 for word in some) for some in told.values()):
        raise ValueError(f"living: fight: told holds {', '.join(TOLD_KEYS)}, each a list of words")
    if not all(re.fullmatch(rf"[shgfc][*x-]d{{0,{MAX_COUNT}}}w?", word) for word in told["log"]):
        raise ValueError("living: fight: invalid round in log")
    if not isinstance(fight["zone"], str) or not all(isinstance(fight[key], str) and NAME_RE.fullmatch(fight[key]) for key in ("foe", "next")) \
            or not isinstance(fight["open"], bool) or not _whole(fight["seed"], 0, MAX_SEED) or not _whole(fight["round"], 1, MAX_ROUND) \
            or not _whole(fight["tries"], 0, MAX_ROUND) or not _whole(fight["hp"], 1, MAX_HP) \
            or not isinstance(foes, list) or not 1 <= len(foes) <= MAX_COUNT or not all(_whole(left, 0, MAX_HP) for left in foes) or not any(foes):
        raise ValueError("living: fight must be a fight that goes on: both sides have something left")
    if "drink_at" in fight:
        wait = fight["drink_at"]
        if not (_whole(wait, 1, MAX_ROUND) or isinstance(wait, dict) and set(wait) == {"last"} and _whole(wait["last"], 1, fight["round"] - 1)):
            raise ValueError("living: fight: drink_at must be a deadline or the last legacy drink round")

def fits(fight: dict, foe: Foe | None, hero: Hero | None) -> bool:
    """Whether a fight is one that the pack has as it is now: another foe, another number of them or more life than they have makes it none."""
    return foe is not None and hero is not None and len(fight["foes"]) == foe.count and max(fight["foes"]) <= foe.hp and fight["hp"] <= hero.hp \
        and any(move.id == fight["next"] for move in foe.moves)
