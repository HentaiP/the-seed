"""The vectors one player's turn recalls by: chosen, asked for and counted in one place.

A recall by itself asks the Embedding for its query and then for each memory it has no vector of yet. A turn recalls for every
NPC on stage with the same query, one after another, and each of those calls takes seconds at a provider: three NPCs were six
calls and more. So a session asks each NPC's store what the recall would compare (`_StoreLogic.to_compare`), and `TurnVectors`

* chooses: of all of that, by turns of the NPCs, the first `room`: as many as MAX_AHEAD_CALLS calls bring with none of them held,
  and as MAX_AHEAD_CELLS numbers hold. What a store happens to hold decides how much has to be asked for, never what is compared:
  the same memories, query and models recall the same;
* asks for what is not held, the query with it, in one call or two (three the first time after a start: how long the vectors are is not
  known, and the first call asks for no more than would fit if they were the longest); and once more, for its query alone, when the turn is played
  again: it is then compared with what was chosen the first time;
* answers the recalls, each from what was chosen, and says what it lacks (`lacking`): the memories past the room are found by their
  words alone. A call that fails fails all of it, whichever it was: nothing is compared by half, no NPC asks again, and each
  recall says so.

It is the turn's own (`RecallBudget.vectors`) and goes with it.
"""

from __future__ import annotations

from array import array
from dataclasses import dataclass, field
from itertools import chain, zip_longest

from .events import MemoryEvent, RecallBudget, RecallBudgetSpent
from .ranking import cosine

EMBED_BATCH = 64                 # texts of one embedding call
MAX_AHEAD_CALLS = 2              # calls for what a turn compares, however many NPCs are on stage; one more when it is played again, and
                                 # one more the first time after a start
MAX_AHEAD_CELLS = 1 << 19        # numbers of vectors one turn holds (4 MiB)
LONGEST = 16_384                 # numbers of one vector at most: what is reckoned with while nobody knows how long they are


@dataclass
class Wanted:
    """What one NPC's recall would compare by vector, the most wanted first, and which of it the store holds vectors of."""

    npc_id: str
    places: list[str]
    events: dict[str, MemoryEvent]               # in the order they are wanted
    held: dict[str, array] = field(default_factory=dict)


class TurnVectors:
    """See the module docstring. It stands in a query's `embedding` for the model it asked last, and says of itself what that
    says."""

    def __init__(self):
        self._model = None
        self._query: array | None = None
        self._chosen: dict[str, dict[str, tuple[str, array]]] | None = None     # NPC -> event id -> (its text, its vector)
        self._failure: Exception | None = None
        self._again = False

    def capabilities(self):
        return self._model.capabilities()

    @staticmethod
    def room(dimensions: int) -> int:
        """How many memories a turn compares: a matter of the size of a vector alone (0: not known yet)."""
        return max(0, min(MAX_AHEAD_CALLS * EMBED_BATCH, MAX_AHEAD_CELLS // max(1, dimensions)) - 1)

    def ask_ahead(self, model, query: str, wanted: list[Wanted], budget: RecallBudget, keep) -> None:
        """Choose of `wanted` (the first time) and ask `model` for what is missing, every call asked of `budget` first. `keep(wanted, vectors)` is told what each NPC's store
        may hold of it from now on. Raises what went wrong; `similarity` raises it too."""
        self._model = model
        if self._failure is not None:
            return
        try:
            if self._chosen is not None:
                if self._again:
                    raise RecallBudgetSpent("本回合的嵌入呼叫")
                self._again = True
                assert self._query is not None
                (self._query,) = self._made([query], budget, len(self._query))
                return
            size = getattr(self._model.capabilities(), "dimensions", 0) or 0
            turns = chain.from_iterable(zip_longest(*([(one, key) for key in one.events] for one in wanted)))
            order = [pair for pair in turns if pair is not None][:self.room(size)]
            made: dict[str, array] = {}
            batch = min(EMBED_BATCH, max(1, MAX_AHEAD_CELLS // (size or LONGEST)))
            while True:
                candidates = order if size else order[:self.room(LONGEST)]  # bound positions before skipping cache hits
                missing = [text for text in dict.fromkeys([query] + [one.events[key].text for one, key in candidates if key not in one.held])
                           if text not in made]
                if not missing:
                    break
                made.update(zip(missing, self._made(missing[:batch], budget, size)))
                batch = EMBED_BATCH
                if not size:
                    size = len(made[query])
                    for one in wanted:
                        one.held = {key: vector for key, vector in one.held.items() if len(vector) == size}
                order = order[:self.room(len(made[query]))]             # (the first answer tells the size when nothing else did)
            chosen: dict[str, dict[str, tuple[str, array]]] = {one.npc_id: {} for one in wanted}
            for one, key in order:
                text = one.events[key].text
                chosen[one.npc_id][key] = text, one.held[key] if key in one.held else made[text]
            if any(len(vector) != len(made[query]) for held in chosen.values() for _, vector in held.values()):
                raise ValueError("the embedding changed size between calls")
            self._query, self._chosen = made[query], chosen
        except Exception as failure:
            self._failure = failure
            raise
        for one in wanted:
            keep(one, {key: vector for key, (_, vector) in chosen[one.npc_id].items() if key not in one.held})

    def _made(self, texts: list[str], budget: RecallBudget, size: int) -> list[array]:
        budget.spend()
        made = self._model.embed(texts)
        if len(made) != len(texts):
            raise ValueError("the embedding returned another number of vectors than texts")
        vectors = [array("d", vector) for vector in made]
        size = size or len(vectors[0])
        for vector in vectors:
            if not 1 <= len(vector) <= LONGEST:
                raise RecallBudgetSpent("向量維度")
            if len(vector) != size:
                raise ValueError("the embedding changed size between calls")
        return vectors

    def similarity(self, npc_id: str, events: dict[str, MemoryEvent]) -> dict[str, float]:
        """How close to the query each memory of the NPC is that was chosen and is still there as it was."""
        if self._failure is not None:
            raise self._failure
        if self._query is None:
            raise RecallBudgetSpent("本回合的嵌入呼叫")
        return {key: cosine(self._query, vector) for key, (text, vector) in (self._chosen or {}).get(npc_id, {}).items()
                if key in events and events[key].text == text}

    @staticmethod
    def lacking(compared: int, of: int) -> str | None:
        """The note of a recall that did not compare all there is; None when it did."""
        return None if compared >= of else f"（記憶：{of} 筆中有 {compared} 筆比對了向量，其餘只用關鍵字）"
