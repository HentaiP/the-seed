"""`seed fights`: what an author of a `foes.json` sees of it without a model or a server. How often a player beats each foe, by three ways to play, and fights as
the engine tells them, with the author's own sentences."""

from __future__ import annotations

import random
import sys

from theseed.core.text import safe_line
from theseed.session import fighting
from theseed.world.combat import FLEE, GUARD, HEAVY, STRIKE, WON, begin, coming, play

from .runtime import ValidationLimits, load_zone_at, print_zone_errors

TRIED = 1000                            # the fights of each way that are counted
MOST_SHOWN = 100
#: what the player of a fight that is shown writes, by the move
SAYS = {STRIKE: ("攻擊", "攻擊", "攻擊", "踢牠一腳", "砍牠", "丟牠"), HEAVY: ("重擊", "重擊", "重擊牠"), GUARD: ("防守", "防守", "閃避", "防守"), FLEE: ("逃跑",)}


def _reads(move) -> str:
    """The move of a player who minds what is seen coming."""
    return HEAVY if move is None else GUARD if move.opens else STRIKE


WAYS = {"看預兆打": _reads, "只攻擊": lambda move: STRIKE, "只重擊": lambda move: HEAVY}


def _counted(foe, hero, way) -> str:
    won = rounds = left = 0
    for seed in range(TRIED):
        fight = begin(foe, hero, "", seed)
        while fight is not None:
            done = play(fight, foe, hero, way(coming(fight, foe)))
            fight = done.fight
        won, rounds, left = won + (done.end == WON), rounds + done.number, left + done.hp
    return f"贏 {100 * won / TRIED:.0f}%，平均 {rounds / TRIED:.1f} 回合，剩 {100 * left / TRIED / hero.hp:.0f}% 血"


def _look(zone, foe) -> str:
    """What is seen of a foe as a fight begins: for a group of the zone's routine, the first line of its day."""
    group = next((group for group in zone.routine if group.id == foe.group), None)
    return foe.look if group is None or not group.plan else group.plan[0].say


def _shown(foe, look: str, hero, wakes: str, seed: int, lately: list[str]) -> tuple[str, list[str]]:
    """(a fight as a player reads it, where the engine tells all of it; the sentences used by then)"""
    dice = random.Random(seed)
    fight = fighting.begun(begin(foe, hero, "", seed), lately)
    out, used = [f"> 攻擊{foe.name}", fighting.begin_told(foe, look), fighting.begin_lines(fight, foe, hero)], lately
    while fight is not None:
        move = coming(fight, foe)
        did = _reads(move) if dice.random() < .7 else dice.choice((STRIKE, STRIKE, HEAVY, FLEE))
        line = dice.choice(SAYS[did])
        done = play(fight, foe, hero, did)
        text, used = fighting.round_said(fight, done, foe, hero, line)
        after = fighting.told_after(done, foe, beats=[], used=used, written=False)
        out += [f"> {line}", text, fighting.round_lines(done, after, foe, hero, wakes, line)]
        fight = after
    return "\n\n".join(out), used


def run(args, parser) -> int:
    if not 0 <= args.times <= MOST_SHOWN:
        parser.error(f"--times is a whole number from 0 to {MOST_SHOWN}")
    zone = load_zone_at(args.zone, args.pack_root, limits=ValidationLimits())
    if not zone.valid:
        print_zone_errors(zone, None)
        return 2
    for warning in zone.warnings:
        print(f"warning: {safe_line(warning)}", file=sys.stderr)
    foes, hero = [foe for foe in zone.foes if args.foe in (None, foe.id)], zone.hero
    weapons = {key: item for key, item in (zone.items or {}).items() if item.weapon is not None}
    if args.weapon is not None and args.weapon not in weapons:
        print(f"seed fights: no weapon of that id in items.yaml ({safe_line(', '.join(weapons)) or 'it has none'})", file=sys.stderr)
        return 2
    armor = {key: item for key, item in (zone.items or {}).items() if item.armor}
    if not armor.keys() >= {*args.wears}:
        print(f"seed fights: no armour of that id in items.yaml ({safe_line(', '.join(armor)) or 'it has none'})", file=sys.stderr)
        return 2
    if not foes:
        print(f"seed fights: {'no foe of that id in' if zone.foes else 'no foes.json that is read in'} {safe_line(args.zone)}", file=sys.stderr)
        return 2
    if weapons:                               # (then the numbers of foes.json are of empty hands)
        item = weapons.get(args.weapon)
        hero = fighting.armed(hero, *(("", 0) if item is None else (f"一{item.unit}{item.name}", item.weapon)))
        print(f"手上：{hero.wields or '什麼也沒有'}（攻擊 {hero.attack}，重擊 {hero.heavy}）\n")
    if args.wears:
        hero = fighting.dressed(hero, [armor[key] for key in args.wears], args.weapon is not None and weapons[args.weapon].hands == 2)
        print(f"護具：{hero.wears}（防禦 {hero.defense}）\n")
    for foe in foes:
        print(f"# {foe.name}（{foe.id}）\n")
        for name, way in WAYS.items():
            print(f"- {name}：{_counted(foe, hero, way)}")
        lately: list[str] = []
        for n in range(args.times):
            told, lately = _shown(foe, _look(zone, foe), hero, zone.wakes, args.seed * 1000 + n, lately)
            print(f"\n## 第 {n + 1} 場\n\n{told}")
        print()
    return 0
