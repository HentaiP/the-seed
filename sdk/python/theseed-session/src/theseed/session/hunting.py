"""A foe that is fought in a scene, as it happens, and not in the text by rounds: what the scene shows is worked out from (`quarry`), and what
such a foe leaves (`left_by`). The rounds are none of ours there: the scene plays the fight, and what it says of it is believed for as much
as one player may have of a foe in a day of the world and no more, so only what the pack gives a limit of its own (`daily` of the foe's trade)
can be had that way. A foe whose end is a part of the story (`wins`), or who comes in numbers, is fought in the text alone.

One set of numbers for both: those of `foes.json` and of what the player holds and wears (`fighting.fighter`), by the rule of a blow
(`combat.plain`)."""

from __future__ import annotations

from typing import NamedTuple

from theseed.core.types import Foe
from theseed.world import bag, combat
from theseed.world.state import World

from .fighting import fighter


class Quarry(NamedTuple):
    """A foe that may be hunted now. `strike` is what the blows of a scene are counted by: what one of ×1 takes from it, as an
    ordinary one of the text does without a die (how many times that a blow of the scene is, the scene says), `through` how much of a blow of its own
    gets through what they wear, in percent, and `left` how often it may still leave them something today."""

    foe: Foe
    strike: int
    through: int
    left: int


def quarry(world: World) -> dict[str, Quarry]:
    """Whom the player may hunt in this zone now, by name; of two of one name the first."""
    hero, out = fighter(world, ""), {}
    if hero is None or world.zone.items is None:
        return out
    for foe, _, _ in world.foes_here():
        trade = world.foe_trades.get(foe.id)
        if foe.wins is None and foe.count == 1 and trade is not None and trade.daily is not None:
            out.setdefault(foe.name, Quarry(foe, combat.plain(hero.attack, foe.defense, hero.level), combat.plain(100, hero.defense, foe.level),
                                            bag.left_today(world, trade)))
    return out


def shown(world: World) -> list[dict]:
    """The same as a page may show it: names and numbers, and no id."""
    return [{"foe": name, "hp": one.foe.hp, "strike": one.strike, "through": one.through, "left": one.left} for name, one in quarry(world).items()]


def left_by(world: World, foe_id: str, seed: int) -> bag.Dealt | None:
    """What changes hands when this foe is beaten; None for nothing: there is no such foe any more, or the day's are had. `world` is the caller's own:
    who is beaten is written into it. `seed`: of this one fight, as of one in the text."""
    trade = world.foe_trades.get(foe_id)
    if trade is None or trade.daily is None:
        return None
    world.beaten, world.beaten_by = foe_id, seed
    return bag.settle(world, None, (), ())[0]
