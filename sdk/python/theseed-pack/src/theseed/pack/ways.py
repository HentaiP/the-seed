"""The ways a flag may come about, where one of several flags will do (`requires_any_flags`), and what holds by then in each.

A graph in which every flag needs all of something is followed once (`theseed.pack.analysis._Prerequisites`). Where one of several will
do, whether a flag can ever hold is a question about each way to it: every one may be shut, by a different flag each. A flag never goes
once it holds and an exclusive pair is for good, so a way is told by what holds at its end alone, in whatever order it came about; and of
two ways the one that brings less is as good a way as the other, so only the least are kept."""

from __future__ import annotations

from collections import deque

#: how many ways to one flag are told apart. Of one that has more, only what all of them share is known: nothing is said of it then that
#: is not so, and an end that is dead in each of them for a reason of its own is not found
MAX_WAYS = 64
#: how many times one way is held against another for a step of the budget: that is one operation on two integers
LOOKS_A_STEP = 16
#: how many of those are done at the most before they are charged for: a budget that is spent stops the work, not what comes of it
LOOKS_AT_ONCE = 4096


class Ways:
    """What holds whenever a flag does, way by way.

    `asks` maps a node (a flag, or whatever else waits for flags) to what it needs: groups, all of which it needs, each a list of sets of
    nodes one of which will do. A node that is not in it comes about by itself. `pairs` are the exclusive pairs (flag, flag, layer), of one
    layer each; `over` what ends a flag before it was set: lists of sets of flags, one flag of every set of one of those lists being enough;
    (`over` may name a node that is no flag too.) `marks` more flags to tell of; `world` the flags of the world: one of those may be another player's doing, so of what it
    needs only what is the world's is known to hold for this player too (RFC-0003 §2.5). A way is a set of the marked flags, those
    of `over` and the ends of pairs, as bits. Work is counted by `charge`."""

    def __init__(self, asks: dict[object, list[list[frozenset]]], pairs, over: dict[str, list[list[set[str]]]], marks,
                 world: set[str], charge):
        self.asks, self.over, self.charge = asks, over, charge
        names = sorted({end for a, b, _ in pairs for end in (a, b)}.union(marks, *(some for ends in over.values() for end in ends for some in end)))
        self.bit = {name: 1 << i for i, name in enumerate(names)}
        self.worlds = sum(bit for name, bit in self.bit.items() if name in world)
        self.world = world
        self.barred: dict[int, int] = {}
        for a, b, _ in pairs:
            for one, other in ((a, b), (b, a)):
                self.barred[self.bit[one]] = self.barred.get(self.bit[one], 0) | self.bit[other]
        self.ends = sum(self.barred)
        self.found: dict[object, list[int]] = {}
        self._rough: set = set()                  # the nodes with more than MAX_WAYS
        #: the nodes of whose ways, or of those of something they need, no more than what is shared is known
        self._vague: set = set()
        self._cut = False                         # whether the last `together` had more than MAX_WAYS somewhere
        self._looks = 0                           # of LOOKS_A_STEP, not charged yet
        needed_by: dict[object, list] = {}
        for node, groups in asks.items():
            for need in dict.fromkeys(n for group in groups for way in group for n in self._in_order(way)):
                charge(1)
                needed_by.setdefault(need, []).append(node)
        left, waiting = deque(asks), set(asks)
        while left:
            node = left.popleft()
            waiting.discard(node)
            own = self.bit.get(node, 0)
            ways = [way | own for way in self.before(node)]
            if self._cut or node in self._rough:  # (once it is known by what is shared it stays so: what is found only ever grows, and the search ends)
                self._rough.add(node)
                ways = [self._shared((*ways, *self.found.get(node, ())))] if ways or node in self.found else []
            vague = node not in self._vague and (node in self._rough or any(n in self._vague for group in asks[node] for way in group for n in way))
            if vague:
                self._vague.add(node)
            if ways == self.found.get(node, []) and not vague:
                continue
            self.found[node] = ways
            for other in needed_by.get(node, ()):
                if other not in waiting:
                    waiting.add(other)
                    left.append(other)

    @staticmethod
    def _in_order(way) -> list:
        return sorted(way) if len(way) > 1 else list(way)

    @staticmethod
    def _shared(ways) -> int:
        """What all of `ways` hold."""
        out = -1
        for way in ways:
            out &= way
        return out

    def _to(self, need) -> list[int]:
        """The ways to a flag, as whoever needs it knows them."""
        if need not in self.asks:
            return [self.bit.get(need, 0)]
        ways = self.found.get(need, [])
        return self._least(way & self.worlds for way in ways) if need in self.world else ways

    def _look(self, looks: int) -> None:
        """Charge for so many looks before they are taken."""
        self._looks += looks
        if self._looks >= LOOKS_AT_ONCE:
            self.charge(self._looks // LOOKS_A_STEP)
            self._looks = 0

    def _least(self, ways) -> list[int]:
        """Those of `ways` that hold no other of them, and no pair whole, in order."""
        out: list[int] = []
        ways = set(ways)
        self._look(len(ways))
        for way in sorted(ways, key=lambda way: (way.bit_count(), way)):
            self._look(len(out))
            if not self._shut(way) and not any(less & way == less for less in out):
                out.append(way)
        return out

    def _shut(self, way: int) -> bool:
        ends = way & self.ends
        self._look(1 + ends.bit_count())
        while ends:
            low = ends & -ends
            ends ^= low
            if self.barred[low] & way:
                return True
        return False

    def before(self, node) -> list[int]:
        """What holds, in each way to a flag, when it is about to: nothing it excludes, and nothing that ends it."""
        own, ends = self.bit.get(node, 0), self.over.get(node, ())
        return [way for way in self.together(self.asks[node]) if not self._shut(way | own)
                and not any(all(self.holds(way, some) for some in end) for end in ends)]

    def together(self, groups) -> list[int]:
        """The ways to have one of each of `groups`; none, when that can never be."""
        self._cut = False
        ways = [0]
        for group in groups:
            some: set[int] = set()
            for alternative in group:
                of_this = [0]
                for need in self._in_order(alternative):
                    of_this = self._both(of_this, self._to(need))
                some.update(of_this)
            ways = self._both(ways, self._few(self._least(some)))
        return ways

    def _both(self, some: list[int], others: list[int]) -> list[int]:
        self.charge(1)
        self._look(len(some) * len(others))
        return self._few(self._least(a | b for a in some for b in others))

    def _few(self, ways: list[int]) -> list[int]:
        if len(ways) <= MAX_WAYS:
            return ways
        self._cut = True
        return [self._shared(ways)]

    def holds(self, way: int, flags) -> bool:
        """Whether one of `flags` (marked, or an end of a pair) surely holds by such a way."""
        self._look(len(flags))
        return any(self.bit.get(flag, 0) & way for flag in flags)

    def tells_apart(self, groups) -> bool:
        """Whether every way to have one of each of `groups` is known by itself (MAX_WAYS): where it is not, that something does not hold in
        what they share is no word that some way is without it."""
        self.together(groups)
        return not self._cut and not any(n in self._vague for group in groups for way in group for n in way)

    def _alone(self, need) -> bool:
        """Whether a flag can come about; of what is no flag (a quest that has to be told of), whether all it waits for can, each by itself:
        it is named nowhere, so whoever needs it answers for it."""
        return bool(self._to(need)) or not isinstance(need, str) and self.each_can_be(self.asks[need])

    def each_can_be(self, groups) -> bool:
        """Whether each of `groups` has a way of which every flag alone can come about."""
        return all(any(all(map(self._alone, way)) for way in group) for group in groups)

    def dead_ends(self) -> list[str]:
        """The flags that can never hold and that are the reason of it: all they need can be, but not together or not before they are over,
        or some of it needs them first. Whoever only waits for one of those is not named."""
        dead = {node for node in self.asks if not self.found.get(node)}
        return sorted(node for node in dead if isinstance(node, str) and (self.each_can_be(self.asks[node]) or self._leads_back(node, dead)))

    def _leads_back(self, start, dead: set) -> bool:
        seen, left = set(), [start]
        while left:
            for group in self.asks[left.pop()]:
                for need in (n for way in group for n in way if n in dead):
                    self.charge(1)
                    if need == start:
                        return True
                    if need not in seen:
                        seen.add(need)
                        left.append(need)
        return False
