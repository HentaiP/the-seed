"""Whether trades made one after another, however many of them and however often each, leave whoever makes them with more and with less
of nothing (`rounds`).

Every trade is what it changes: so many of this less, so many of that more. A way round that pays is a sum of such changes, each taken
some number of times, with nothing below zero and something above. There is none when every thing can be given a worth by which no trade
gives more than it takes, and such worths are looked for first (`_worths`), which is soon done however many trades there are. Where none
are found the ways round are: one kind of thing after another is taken out of the account, whatever brings it put together with whatever
takes it in the numbers that come out even, until nothing is left to take out (`_combined`). What is left then with nothing to pay is a way
round, and when there is none, no sum of these trades is one. Both are exact. (With enough in hand: that somebody has too little to begin,
or no room for so many, is not looked at.)
"""

from __future__ import annotations

import contextlib
from fractions import Fraction
from math import gcd
from typing import NamedTuple

#: how many ways round are told of at the most: an author mends these first
MAX_ROUNDS = 20
#: how many trades the worths may stop at for the ways round to be looked for among them alone
_FEW = 40
#: how long a worth may get (bits) beside what the number of things makes it
_DIGITS = 2048


class StepsSpent(Exception):
    """The steps allowed ran out."""


class _Steps:
    def __init__(self, most: int | None):
        self.left = most

    def __call__(self, amount: int) -> None:
        if self.left is not None:
            self.left -= amount
            if self.left < 0:
                raise StepsSpent


class _Way(NamedTuple):
    net: dict[str, int]                 # what it changes, nothing that comes out even
    over: bool                          # something is left over by it that was taken out of the account
    made: frozenset[int]                # the trades it is made of
    needs: frozenset[str]               # the flags they wait for, and those they end by, of those that divide any two of them
    ends: frozenset[str]


def rounds(trades, conditions=None, steps: int | None = None) -> tuple[list[tuple[int, ...]], bool]:
    """(the ways round that pay, whether all was looked through). Each is the places in `trades` of those it is made of, MAX_ROUNDS at the
    most and at least one when there is any; of ways that differ in the price alone, the best. A trade that gives something for nothing is
    no part of one: what is picked up is there to be sold. `conditions`: of each trade the flags it waits for and those it ends by (a flag
    that holds holds for good, so one that ends by what another waits for is not made after it again). Not all is when it takes more than
    some `steps`: then what is told of was found on the way, and says nothing of the rest."""
    conditions = conditions or [((), ())] * len(trades)
    nets = {}
    for at, trade in enumerate(trades):
        net = {key: n for key in (*trade.gives, *trade.gets) if (n := trade.gets.get(key, 0) - trade.gives.get(key, 0))}
        if any(n < 0 for n in net.values()):
            nets[at] = net
    divide = frozenset(flag for at in nets for flag in conditions[at][0]) & frozenset(flag for at in nets for flag in conditions[at][1])
    times = {at: tuple(divide.intersection(side) for side in conditions[at]) for at in nets}
    few: frozenset[int] = frozenset()
    try:
        few = _that_stop(nets, times, _Steps(steps))
        if not few:
            return [], True
    except StepsSpent:
        pass
    found: dict[tuple[int, ...], None] = {}
    try:
        _combined(nets, times, _Steps(steps), found)
        return list(found), True
    except StepsSpent:
        if not found and 0 < len(few) <= _FEW:
            with contextlib.suppress(StepsSpent):
                _combined({at: nets[at] for at in sorted(few)}, times, _Steps(steps), found)
        return list(found), False


def _that_stop(nets: dict, times: dict, charge) -> frozenset[int]:
    """The trades worths first stopped at (`_worths`), or none when they show that no way round pays. Where two of those they stopped at are
    parted by a flag, those that are there before it and those that are there after are looked at by themselves."""
    first: frozenset[int] = frozenset()
    look = [nets]
    while look:
        some = look.pop()
        charge(len(some))
        stopped = _worths(some, charge)
        if stopped is None:
            continue
        first = first or stopped
        needs, ends = (frozenset(flag for at in stopped for flag in times[at][side]) for side in (0, 1))
        if not (parting := needs & ends):
            return first
        flag = min(parting)
        look += [{at: net for at, net in some.items() if flag not in times[at][side]} for side in (0, 1)]
    return frozenset()


def _worths(nets: dict[int, dict[str, int]], charge) -> frozenset[int] | None:
    """None when every thing can be given a worth above zero by which no trade gives more than it takes (they are tried on every trade before
    this is said), else the trades by which it was seen that these worths will not do.

    A thing is worth what the cheapest way to come by it takes. It begins with one thing whose worth is set; when nothing more can be had
    for what has a worth, another thing nobody can come by so is set, at more than all before it together."""
    worth: dict[str, Fraction] = {}
    by: dict[str, int] = {}                        # the trade that says what a thing is worth; none says it of one that was set
    asks: dict[str, list[int]] = {}
    for at, net in nets.items():
        for key, n in net.items():
            if n < 0:
                asks.setdefault(key, []).append(at)
    wanted = sorted({key for net in nets.values() for key in net}, key=lambda key: (-len(asks.get(key, ())), key))
    changes = 0

    def behind(at: int) -> frozenset[int]:
        seen, look = {at}, [at]
        while look:
            for key in nets[look.pop()]:
                if key in by and by[key] not in seen:
                    seen.add(by[key])
                    look.append(by[key])
        return frozenset(seen)

    for key in wanted:
        if key in worth:
            continue
        # An integer upper bound suffices here; unrelated prices need no common denominator.
        upper = sum(w.numerator // w.denominator + 1 for w in worth.values())
        worth[key] = Fraction(1 + upper * 10 ** 12)
        look = dict.fromkeys(asks.get(key, ()))
        while look:
            at = next(iter(look))
            del look[at]
            net = nets[at]
            charge(len(net))
            if any(n < 0 and k not in worth for k, n in net.items()):
                continue
            takes = -sum(worth[k] * n for k, n in net.items() if n < 0)
            gets = {k: n for k, n in net.items() if n > 0}
            left = takes - sum(worth[k] * n for k, n in gets.items() if k in worth)
            new = [k for k in gets if k not in worth]
            if left >= 0 and not new:
                continue
            if left > 0:
                lower = {k: left / (len(new) * gets[k]) for k in new}
            else:                                  # those whose worth may be less are to be: all of them alike
                free = [k for k in gets if k in by]
                left = takes - sum(worth[k] * gets[k] for k in gets if k in worth and k not in by)
                if left <= 0 or not (free or new):
                    return behind(at)
                now = sum(worth[k] * gets[k] for k in free)
                lower = {k: worth[k] * left / (now * (2 if new else 1)) for k in free} | {k: left / (2 * len(new) * gets[k]) for k in new}
            changes += len(lower)
            for k, value in lower.items():
                size = value.numerator.bit_length() + value.denominator.bit_length()
                charge(1 + size // 64)
                if size > _DIGITS + 64 * len(worth) or changes > 20 * (len(wanted) + 1):   # (round and round: these will not do)
                    return behind(at)
                worth[k], by[k] = value, at
                look.update(dict.fromkeys(asks.get(k, ())))
    for at, net in nets.items():
        charge(len(net))
        if sum(worth[k] * n for k, n in net.items()) > 0:
            return behind(at)
    return None


def _combined(nets: dict[int, dict[str, int]], times: dict, charge, found: dict[tuple[int, ...], None]) -> None:
    """Put the ways round themselves, as `rounds` gives them, in `found`, each as it is found."""
    ways: dict[int, _Way] = {}
    places: dict[tuple, int] = {}                  # what two ways have in common that differ in price alone -> the better one
    brings: dict[str, set[int]] = {}
    takes: dict[str, set[int]] = {}
    number = 0

    def leave(at: int) -> None:
        for key, n in ways.pop(at).net.items():
            (brings if n > 0 else takes)[key].discard(at)

    def enter(net: dict[str, int], over: bool, made, needs, ends) -> None:
        nonlocal number
        if needs & ends:
            return
        less = [key for key, n in net.items() if n < 0]
        if not less:
            if net or over:
                found.setdefault(tuple(sorted(made)))
            return
        if len(less) == len(net):                  # (it only costs: whatever it is a part of pays without it)
            return
        by = gcd(*net.values())
        if by > 1:
            net = {key: n // by for key, n in net.items()}
        charge(sum(1 + n.bit_length() // 256 for n in net.values()))
        if len(net) == 2:                          # one thing for another: of several, only the best price
            (give,), (get,) = less, [key for key in net if net[key] > 0]
            place = give, get, over, needs, ends
            if (other := places.get(place)) in ways:
                was = ways[other].net
                if net[get] * was[give] >= was[get] * net[give]:           # (both of `give` are below zero)
                    return
                leave(other)
        else:
            place = tuple(sorted(net.items())), over, needs, ends
            if places.get(place) in ways:
                return
        number += 1
        places[place], ways[number] = number, _Way(net, over, made, needs, ends)
        for key, n in net.items():
            (brings if n > 0 else takes).setdefault(key, set()).add(number)
            (takes if n > 0 else brings).setdefault(key, set())

    for at, net in nets.items():
        enter(net, False, frozenset((at,)), *times[at])
    while brings and len(found) < MAX_ROUNDS:
        charge(len(brings))
        key = min(brings, key=lambda k: (len(brings[k]) * len(takes[k]), k))
        gain, cost = ([ways[at] for at in sorted(side[key])] for side in (brings, takes))
        for at in [*brings[key], *takes[key]]:
            leave(at)
        del brings[key], takes[key]
        for one in gain:
            enter({k: n for k, n in one.net.items() if k != key}, True, one.made, one.needs, one.ends)          # what is over stays over
            for other in cost:
                charge(2 + len(one.net) + len(other.net) + len(one.needs) + len(one.ends) + len(other.needs) + len(other.ends))
                by = gcd(one.net[key], other.net[key])
                a, b = -other.net[key] // by, one.net[key] // by
                net = {k: n for k in {**one.net, **other.net} if (n := a * one.net.get(k, 0) + b * other.net.get(k, 0))}
                enter(net, one.over or other.over, one.made | other.made, one.needs | other.needs, one.ends | other.ends)
                if len(found) >= MAX_ROUNDS:
                    return


def is_gift(trade) -> bool:
    """Whether a trade gives something and takes nothing for it."""
    net = [trade.gets.get(key, 0) - trade.gives.get(key, 0) for key in {**trade.gives, **trade.gets}]
    return any(net) and min(net) >= 0
