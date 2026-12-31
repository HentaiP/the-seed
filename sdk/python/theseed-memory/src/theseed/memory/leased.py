"""An NPC memory as the writer of one save has it.

A store is of one session, or one shared world, as long as it lasts (`belongs`): the first it is given to, and nobody after it,
whatever became of that one. What it is given to never holds the store itself, but this. It reads like the store; whatever
changes the memory (`WRITES`) goes through `gate()`, the block in
which its owner may write (`theseed.fs.Lease.using`), and is refused with whatever the gate raises once that owner is not
the writer of the save any more. A change that began is finished before another gets the save. (A store on disk asks the
lease again where it writes, whoever calls it and by whatever method: `SqliteStore.hold_by`.)
"""

from __future__ import annotations

import functools
import threading
import weakref

from .events import MemoryRuleError

#: why a store is refused by the second it is given to
ANOTHERS = ("this memory store is another session's or world's: a store is of one as long as it lasts, though that one is over. Open "
            "another (SqliteStore(...), InMemoryStore())")
#: and why one whose owner could not be told from then on is refused at once
NO_REFERENCE = ("a memory store has to take weak references, or whose it is could be kept only by keeping it for good: a class with "
                "__slots__ lists \"__weakref__\" among them")
#: whose each store is: its id -> (the store, its owner), each asked for by a call; the entry goes with the store
_OWNERS: dict[int, tuple] = {}
_GIVING = threading.Lock()


def is_anothers(store, owner=None) -> bool:
    """Whether the store was given to a session or a world, one that is gone too, that is not `owner`."""
    store = _bare(store)
    _reference(store)
    with _GIVING:
        held = _OWNERS.get(id(store))
        return held is not None and (owner is None or held[1]() is not owner)


def belongs(store, owner) -> None:
    """The store is `owner`'s from now on (MemoryRuleError when it is somebody else's already, or takes no weak reference)."""
    store, key = _bare(store), id(_bare(store))
    with _GIVING:
        held = _OWNERS.get(key)
        if held is None:
            _OWNERS[key] = _reference(store, lambda _gone: _OWNERS.pop(key, None)), weakref.ref(owner)
        elif held[1]() is not owner:
            raise MemoryRuleError(ANOTHERS)


def _reference(store, gone=None):
    try:
        return weakref.ref(store, gone)
    except TypeError:
        raise MemoryRuleError(NO_REFERENCE) from None


def _bare(store):
    while type(store) is LeasedMemory:
        store = object.__getattribute__(store, "_store")
    return store


#: every method of a store that only looks at the memory, or closes it. Any method is one of these or of WRITES
READS = frozenset(("recall", "to_compare", "core", "core_parts", "events", "log", "clock", "rebuild_index", "fts5_available", "looked_at", "keep_vectors", "close"))
#: those of them that look at what an NPC remembers: a store may finish what it owes to a save before it answers
LOOKS = frozenset(("recall", "to_compare", "core", "core_parts", "events", "log", "rebuild_index"))
#: every method that changes the memory, or what a later start will make of it, or who may change it (`hold_by`: whoever is not the
#: writer of the save any more gives the store to nobody). `prepare_consolidation` is one: before it computes anything it takes the
#: locks of the memory, splits what an earlier version left and brings back what is owed to a save
WRITES = frozenset(("record", "consolidate", "prepare_consolidation", "commit_consolidation", "forget", "forget_audience", "expire_log",
                    "reset_zone", "discard_after", "group_by_audience", "split_by_audience", "import_memory", "hold_by"))


class LeasedMemory:
    """`store`, its changes made inside `gate()` (see the module docstring), and looked at (`LOOKS`) as `look(store)` gives it,
    a block too, for an owner who may not be the holder just now. `check` is asked before any other method of it is called, and raises
    once it is not the owner's memory any more. Any other attribute is the store's own: read as it is, and set as the memory is
    changed, inside `gate()`. The store itself is given to nobody."""

    __slots__ = ("_store", "_gate", "_look", "_check")

    def __init__(self, store, gate, look=None, check=None):
        object.__setattr__(self, "_store", store)
        object.__setattr__(self, "_gate", gate)
        object.__setattr__(self, "_look", look)
        object.__setattr__(self, "_check", check)

    @classmethod
    def of(cls, store, gate, look=None, check=None) -> "LeasedMemory":
        """`store` as its owner has it. Of one that is had so already it is that one again, asked as before and by these too: whom it is
        of is not changed by whoever holds it."""
        return cls(store, gate, look, check)

    def __getattr__(self, name):
        if name == "__enter__":                           # (`with` a store gives the store)
            raise AttributeError("the memory of a session or a world is closed by whoever opened it")
        found = getattr(self._store, name)
        if name in LOOKS and self._look is not None:
            @functools.wraps(found)
            def look(*args, **options):
                with self._look(self._store) as shown:
                    return (found if shown is self._store else getattr(shown, name))(*args, **options)
            return look
        if name not in WRITES:
            if self._check is None or not callable(found):
                return found

            @functools.wraps(found)
            def ask(*args, **options):
                self._check()
                return found(*args, **options)
            return ask

        @functools.wraps(found)
        def change(*args, **options):
            with self._gate():
                return found(*args, **options)
        return change

    def __setattr__(self, name, value) -> None:
        with self._gate():
            setattr(self._store, name, value)

    def __delattr__(self, name) -> None:
        with self._gate():
            delattr(self._store, name)

    @property
    def __class__(self):                                  # what it is to whoever asks: a store like the one it holds
        return type(_bare(self))

    def __repr__(self) -> str:
        return f"<{type(_bare(self)).__name__}, of one writer>"
