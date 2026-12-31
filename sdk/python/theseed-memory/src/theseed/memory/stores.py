"""Where NPC memories are kept: the MemoryStore contract and its two reference stores.

`InMemoryStore()` keeps everything in the process (tests, tools). `SqliteStore(save_dir)` keeps one directory per NPC in a
save, `<save>/memory/<npc_id>/`, or for a tier whose memory its zone owns (VENDOR) `<save>/memory/zones/<zone_id>/<npc_id>/`
under the zone id the policy names for it: one vendor id in two zones keeps two memories, whoever opens the save and
with whatever policy, and a zone reset clears its own zone's directory only. A VENDOR whose policy names no valid zone
id for it (its zone states none) keeps no memory at all: every operation on it raises MemoryRuleError, and it never
falls back to `memory/<npc_id>/`. A zone id names a directory by the same rules as an NPC id, and the NPC id `zones`
names none:

    core.md            core impressions (consolidation writes it; a person may edit it)
    events.jsonl       the ledger, one event per line: the one source of truth
    intents.jsonl      what the NPC means to do (kept empty until intents get their triggers)
    consolidation.md   what every consolidation, forget and zone reset changed, with a backup of what it removed
    .change            such a change, whole, only until every file above is written (read before them while it is there)
    next_id            the number of the next event id (written under the lock, replaced atomically)
    .lock              what every change of this NPC's files is made under (never written)

The ledger is the only truth. A save is often downloaded, so nothing else in it is believed: the search index is a cache
private to the store, an SQLite database in memory (never a file, so there is no path for anyone to swap or link), built
from the validated, bounded ledger the first time the NPC is asked about and again whenever the ledger's digest is not
the one it was built from (a ledger that only grew is indexed from where it was; any other change, from nothing). Every
result of a search is resolved against that NPC's own validated, recallable events of the ledger by its id, and what a
search or the vector cache reads is bounded by them. An `index.sqlite` an earlier version left in a save is never opened.
Vectors of the second lane are kept in the same cache, by event id and text, for the life of the store, within
budgets: a recall compares at most MAX_VECTOR_EVENTS events by vector (the best by keyword, then the newest), an NPC
holds at most MAX_VECTOR_CELLS numbers (the vectors of other events go first), a vector has at most
MAX_VECTOR_DIMENSIONS, and the embedding calls of a query are asked of its RecallBudget; past one, the recall is the
keyword lane's, with a note. A directory of memory/ is listed up to MAX_MEMORY_ENTRIES entries, and never made to hold
more: every directory below memory/ is made under memory/.lock (the makers' lock), after the directory it goes in is
listed again and found to have room for it, the lock file counted; past that the record is refused (MemoryRuleError),
so a store opened later lists every directory an earlier one made.

Every change of one NPC's files (an id given and the event appended, a consolidation, a forget, a zone reset) is made
under the NPC's lock (`theseed.fs.SaveRoot.lock` on `.lock`): two stores on one save, in one process or in two, never give
the same id or replace the ledger over each other's events. Inside the lock the files are read afresh and hashed, and
hashed again right before they are replaced: a change meanwhile by something that takes no lock (a person editing
core.md) is a conflict, and nothing is written (`consolidate` reports it, `forget` and `reset_zone` raise MemoryConflict).
An id comes from the NPC's own counter (`next_id`), which only grows, so one that was removed is not given again; never
from a text (a player who says "e-999999999" decides nothing). A save without the counter, or with one that is not a
number, takes it from the ids of its validated ledger alone (one past the highest), and the counter never gives an id
below one the ledger holds. Before any change removes events (a forget, a consolidation, a zone reset, the memory newer
than a save discarded), the counter is made one past every id of the ledger as it is before the change, and written,
under the lock: a save of an earlier version, without one, never gets back an id it removed. A counter that is there
but cannot be read (a link, a directory, a read error) stops the change, and every id given, until it can be: it may
hold a number past every id of the ledger.

In a shared world (`group_by_audience`, RFC-0003 §2.3) an NPC's directory holds no memory itself but one group per
audience, `world/` and `players/<player>/`, each a directory of the files above (all but the counter) and

    version            a random mark made with the group, and how many times it was written since

Every rule of an NPC's files holds for each group on its own: its lock, its tier's limits, its consolidation (one that
cannot be read or written stays as it was, and the report counts it: the others are consolidated all the same). A player's
inference may rest on the world's events as well as on their own: it stands while the world's group holds them. The ids of
all its groups come from the NPC's one `next_id` (under `.ids.lock`, always the last lock taken), so an id names one
event of the NPC whichever group holds it. A recall for a player reads their group and the world's, scored as one ledger
and within one recall's bounds, and never opens another player's. An entry of a group's consolidation.md says when it was
written, and `expire_log(before)` removes the ones past their period. What `prepare_consolidation` computed is written by
`commit_consolidation` only over the version it was read from. A save of an earlier version, whose one ledger holds
every audience, is split when it is first used (`_split`: the groups first, the old ledger last, so a stop at any point
is made good by doing it again; no line of the old core impressions, log or unreadable lines is carried over, since
any player's words may be in them).

The world save is the commit point (`theseed.session.save`): `discard_after(turn)` brings every NPC of the store back to
the world save of `turn`, the events of a later turn and the inferences resting on them discarded under the NPC's lock
(the counter kept past their ids, the core impressions rebuilt from what is left by the rules, a backup in
consolidation.md, `consolidation.plan_rewind`); an NPC that could not be brought back is refused (MemoryRuleError) until
it can be, every operation on it trying again first, in a store opened later too (`memory/.return` says what is owed). A
read-only store writes nothing: it shows every NPC as that would
leave it. A change of several files is one: it is written whole into `.change` first, so a stop at any point leaves the
memory as it was or as it is to be, never a part of each; a return and a forget take a core
that cites an id the ledger does not hold as work to do.

Every directory and file is made and written through `theseed.fs.SaveRoot`: links and special files are refused, a file
with other names (hard links) is never appended to, core.md, events.jsonl and consolidation.md are replaced atomically,
the ledger is appended to.

`forget_audience(audience)` removes one player's audience (`player:<player id>`) from every NPC's memory: its events and
every inference resting on one go, the core impressions are rebuilt without the lines showing them, the intents are
cleared and the consolidation log is replaced by one entry without a backup, so no copy of the removed text stays in a
file of the memory directory (other audiences' events are not changed; `world` and an audience that is none are
refused). In a shared world it deletes that player's group of every NPC, every file in it and (where a lock file that may
be open can go: the posix backend) its directory, which is named after the player. A record that began before the
deletion was done is refused, whenever it gets the lock.

The store API never takes a path from its caller: an NPC is named by its id, checked against the id rule of the Seed
formats; two ids that differ only in case are refused (some file systems would give them one directory); one NPC's
directory is never read for another. Keyword search is FTS5 where SQLite has it, otherwise a LIKE search (with a warning,
once); both rank by the same BM25 (`theseed.memory.ranking`).

`SqliteStore(save_dir, read_only=True)` reads a save and writes nothing at all: the directory is never made, every write
(record, consolidate, forget, a zone reset) is refused, and no lock is taken. `seed preview --memory` uses it.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import json
import re
import secrets
import sqlite3
import threading
import time
import warnings
from array import array
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from theseed.core.errors import BudgetSpent
from theseed.core.ids import NAME_RE
from theseed.core.text import json_nesting_exceeds
from theseed.fs.saves import TEMP_PREFIX, SaveRoot

from .ahead import EMBED_BATCH, LONGEST, TurnVectors, Wanted
from .consolidation import (NOT_USED, Plan, cited, dependents, log_entry, merged_core, model_core, outside,
                            plan_consolidation, plan_rewind, reset_entry, shown_core, without_events)
from .events import (AUDIENCE_RE, ConsolidationReport, MemoryConflict, MemoryEvent, MemoryRuleError, RecallBudgetSpent,
                     RecallQuery, Recalled, Recollection, audience_visible, check_minute, event_id, event_number)
from .groups import (PLAYER_DIR_RE, PLAYERS_DIR, STAMP_BYTES, WINDOWS_DEVICE_STEMS, WORLD_AUDIENCE, WORLD_GROUP, ZONES_DIR, group_of,
                     in_period, place_parts, split_events, stamped, stand_ins, written_at)
from .policy import TierPolicy, rule_for
from .ranking import bm25, combine, cosine, decay, keyword_scores, query_tokens, split_query, tokens, unigrams, weight

CONFLICT = "a memory file changed while it was being changed here; nothing was written"
DELETED = ("the memory of this player is being deleted, or was since this began to be written: nothing begun before the "
           "deletion is done is recorded")

LEDGER = "events.jsonl"
CORE = "core.md"
INTENTS = "intents.jsonl"
LOG = "consolidation.md"
LOCK = ".lock"
VIEW_TRIES = 16                  # how often a memory is read again because what it owed changed while it was read (`_view`)
LOCK_TRIES = 64                  # how often a group taken away while its lock is waited for is looked for again
NPC_FILES = (CORE, LEDGER, INTENTS, LOG)
MAX_LEDGER_BYTES = 16 * 1024 * 1024
MAX_CORE_BYTES = 256 * 1024
MAX_LOG_BYTES = 1024 * 1024
MAX_CHANGE_HEAD = 4096           # the first line of a change: which files it is of, how long each is and what each was
MAX_CHANGE_BYTES = 2 * MAX_LEDGER_BYTES + MAX_CORE_BYTES + MAX_LOG_BYTES + MAX_CHANGE_HEAD       # one change of all the files
LOG_TRIMMED = "（更早的整理紀錄已截去）\n\n"
MAX_ENTRY_BYTES = MAX_LOG_BYTES - len(LOG_TRIMMED.encode("utf-8"))   # one entry: what a trimmed log always has room for
MAX_QUERY_TOKENS = 200
MAX_VECTOR_EVENTS = 256          # events of one recall compared by vector: the best by keyword, then the newest
MAX_VECTOR_CELLS = 1 << 20       # numbers of vectors an NPC holds (8 MiB): fewer events are compared when they are long
MAX_HELD_CELLS = 16 * MAX_VECTOR_CELLS     # ... and all of a store's NPCs together (128 MiB): those not recalled longest go first
MAX_VECTOR_DIMENSIONS = LONGEST    # numbers of one vector
MAX_MEMORY_ENTRIES = 4096        # entries of one directory of memory/ that are listed
MAX_RETURN_ENTRIES = 4 * MAX_MEMORY_ENTRIES     # entries one return to a save lists in all (`_places`)
COUNTER = "next_id"
FORGOTTEN_ENTRY = "忘記：玩家記憶（依玩家要求）"
MAX_EVENT_NUMBER = 999_999_999                             # e- and nine digits
#: The counter as it is written: a number and a line feed, from 1 to one past the last id (every id given).
COUNTER_RE = re.compile(r"\A([1-9][0-9]{0,8}|1000000000)\n?\Z")
LOG_ENTRY_RE = re.compile(r"(?m)^(?=## (?:整理：|忘記|區域重置：|回到存檔：))")
VERSION = "version"              # a group's version: a mark made when the group is, and how often it was written
VERSION_RE = re.compile(r"\A([0-9a-f]{32}) ([1-9][0-9]{0,17})\n?\Z")
IDS_LOCK = ".ids.lock"           # what the id counter the groups of an NPC share is changed under (never written)
DIGEST_RE = re.compile(r"\A[0-9a-f]{64}\Z")
CHANGE = ".change"               # a change of several files of one memory, whole, until each of them is written (`_replace`)
RETURN = "memory/.return"        # what the memory still owes a save it could not be brought back to (`_keep_return`)
MAX_RETURN_BYTES = 8 * 1024 * 1024
OLD_INDEX = "index.sqlite"       # what an earlier version kept in an NPC's directory (its journals named after it)
MAX_GROUP_ENTRIES = 16 * MAX_MEMORY_ENTRIES     # directories of players' groups one listing of a whole memory reads
MAX_INDEXES = 256                # private indexes held at once: the one unused longest goes first
MAKERS = "memory/.lock"          # what every directory of memory/ is made under (never written)
KEPT_BESIDE = 1024               # how many files of a store's own (`_places_among`) are listed beside the places memory/ may hold
_FULL = ("{where} holds as many entries as a store lists ({limit}): no directory is made in it (a store opened later "
         "could not read it)")


class ReturnNotKept(RuntimeError):
    """Some memory could not be brought back to a save, and that it is owed could not be written down either: a store
    opened later would not know, and once the save's turns come to those numbers again it would remember what never
    happened. Nothing may be played on it until the return is tried again and one of the two is done."""


@runtime_checkable
class MemoryStore(Protocol):
    """What the engine asks of a memory store (TDD §6.8). `record` keeps an event (and returns it with the id the store
    gave it, or None when the NPC's tier keeps nothing); `recall` ranks an NPC's memories for a query; `core` is its core
    impressions; `consolidate` runs at the end of its day (`half_life`, the world minutes after which a memory weighs
    half when the ledger is trimmed, is optional: the session passes the world's day length to a store that takes it);
    `forget` removes events (or all of them); `forget_audience` removes every event of one player audience and what
    rests on it from every NPC's memory (`reset_zone` clears the memories that live in one zone (VENDOR)). Not part of
    the contract, but asked for when a store has it: `discard_after(turn, *, half_life, now_minute, zone_minutes)`, which
    brings the memory back to the world save of `turn` (the session calls it when it is set to a saved state, and when a
    world save fails); and, for a shared world, `group_by_audience`, `split_by_audience`, `core_parts` and
    `expire_log` (a store without them is asked by audience alone). A store takes weak references (a class with `__slots__` lists
    `__weakref__`): whose it is is kept beside it (`theseed.memory.leased.belongs`), never by keeping it."""

    def record(self, event: MemoryEvent): ...

    def recall(self, npc_id: str, query: RecallQuery) -> list[Recalled]: ...

    def core(self, npc_id: str) -> str: ...

    def consolidate(self, npc_id: str, *, now_minute: int, models=None, half_life: int = 1440) -> ConsolidationReport: ...

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int: ...

    def reset_zone(self, zone_id: str) -> None: ...

    def forget_audience(self, audience: str) -> int: ...


def check_npc_id(npc_id) -> str:
    """`npc_id` when it can name a memory directory: the Seed id rule, not a name Windows reserves for a device, and not
    `zones` (the directory of the memories zones own)."""
    if not isinstance(npc_id, str) or not NAME_RE.fullmatch(npc_id):
        raise MemoryRuleError("an NPC is named by a valid NPC id")
    if npc_id.split(".")[0].upper() in WINDOWS_DEVICE_STEMS:
        raise MemoryRuleError("an NPC id that names a device on Windows cannot name a memory directory")
    if npc_id.casefold() == ZONES_DIR:
        raise MemoryRuleError(f"the NPC id {ZONES_DIR!r} names the directory of the zones' memories: give the NPC another id")
    return npc_id


def check_zone_id(zone_id) -> str:
    """`zone_id` when it can name the directory of a zone's memories: the Seed id rule (letters, digits, `_` and `-`),
    and not a name Windows reserves for a device."""
    if not isinstance(zone_id, str) or not NAME_RE.fullmatch(zone_id) or zone_id.split(".")[0].upper() in WINDOWS_DEVICE_STEMS:
        raise MemoryRuleError("a zone's memories are kept under its zone id, which must be letters, digits, _ and - "
                              "(and not a name Windows keeps for a device)")
    return zone_id


def _is_npc_id(name: str) -> bool:
    try:
        check_npc_id(name)
    except MemoryRuleError:
        return False
    return True


def _is_zone_id(name: str) -> bool:
    try:
        check_zone_id(name)
    except MemoryRuleError:
        return False
    return True


def _check_return(turn, half_life) -> None:
    """MemoryRuleError unless `turn` (a save's) and `half_life` are what `discard_after` takes."""
    if isinstance(turn, bool) or not isinstance(turn, int) or turn < 0:
        raise MemoryRuleError("a save's turn is an integer that is not negative")
    if isinstance(half_life, bool) or not isinstance(half_life, int) or half_life < 1:
        raise MemoryRuleError("half_life is an integer from 1")


def _npc(place: str) -> str:
    """The NPC whose memory lives at `place` (the last component of its base, `groups.place_parts`)."""
    return place_parts(place)[0].rsplit("/", 1)[-1]


def _entry_limit(place: str) -> int:
    """The bytes of one entry of the consolidation log at `place`: a group's leaves room for when it was written."""
    return MAX_ENTRY_BYTES - (STAMP_BYTES if place_parts(place)[1] is not None else 0)


def _check_clock(now_minute, zone_minutes) -> tuple:
    """(now_minute, zone_minutes) of a save's clocks as `discard_after` takes them, MemoryRuleError otherwise."""
    if now_minute is not None:
        check_minute(now_minute)
    zones = dict(zone_minutes or {})
    for minute in zones.values():
        check_minute(minute, "a zone's minute")
    return now_minute, zones


def _clock_at(clock: tuple | None, place: str) -> int | None:
    """The minute of the save `clock` describes that the memory at `place` is timed by (RFC-0002 §2.8): its zone's for
    a memory its zone owns, the save's own for any other; None when it names none."""
    if clock is None:
        return None
    parts = place.split("/")
    return clock[1].get(parts[1]) if parts[0] == ZONES_DIR else clock[0]


@dataclass(frozen=True)
class SplitReport:
    """What `split_by_audience` did: the NPCs whose one ledger became groups, the events put into them, what belonged
    to no group and went (events no audience may own, lines that are no events), and the NPCs it could not be done for
    (refused until it can be)."""

    npcs: int = 0
    events: int = 0
    dropped: int = 0
    failed: int = 0


@dataclass(frozen=True)
class PreparedGroup:
    """What a consolidation makes of one memory (`_StoreLogic.prepare_consolidation`), computed and not written: `plan`
    (its events and core impressions; None when there is nothing to write), the consolidation log's `entry`, and what
    the memory was when it was read (`version`, `fingerprint`, `before`)."""

    place: str
    version: str | None
    fingerprint: object
    report: ConsolidationReport
    before: tuple[MemoryEvent, ...] = ()
    plan: Plan | None = None
    entry: str = ""
    newest: int | None = None        # the newest event looked at, None when it was skipped
    leans: bool = False              # it follows what the same consolidation makes of the world's group
    rests: frozenset[str] = frozenset()      # the world's events that what it writes rests on


@dataclass(frozen=True)
class PreparedConsolidation:
    """One NPC's consolidation, computed and not written: one PreparedGroup for each of its memories, and why each of
    those that could not be read was left out (`failures`, as in ConsolidationReport)."""

    npc_id: str
    groups: tuple[PreparedGroup, ...] = ()
    failures: tuple[str, ...] = ()


@dataclass(frozen=True)
class _WorldGroup:
    """What a consolidation leaves of the world's group, for the players' inferences that rest on it: the ids it holds,
    and the id that stands for each duplicate that went."""

    ids: frozenset[str] = frozenset()
    moved: dict[str, str] = field(default_factory=dict)


def _combined(npc_id: str, reports: list[ConsolidationReport], failures: list[str] = ()) -> ConsolidationReport:
    """One report of an NPC's memories: what each did, added up; its status the first of these any of them has."""
    if len(reports) == 1 and not failures:
        return reports[0]
    status = next((s for s in ("conflict", "consolidated", "unchanged") if any(r.status == s for r in reports)), "skipped")
    counts = {name: sum(getattr(r, name) for r in reports)
              for name in ("before", "kept", "duplicates", "superseded", "trimmed", "echoes", "unsupported")}
    return ConsolidationReport(npc_id, status, core_changed=any(r.core_changed for r in reports),
                               method=next((r.method for r in reports if r.method != "rules"), "rules"),
                               notes=tuple(dict.fromkeys(note for r in reports for note in r.notes)),
                               failures=tuple(failures), **counts)


def _category(failure: BaseException) -> str:
    """All a note says about a failure: its class (and an HTTP status), never its message."""
    code = getattr(failure, "code", None)
    name = type(failure).__name__
    return f"{name}, HTTP {code}" if isinstance(code, int) and not isinstance(code, bool) and 100 <= code <= 599 else name


def _configured(model) -> bool:
    if model is None:
        return False
    capabilities = getattr(model, "capabilities", None)
    try:
        return capabilities is None or bool(capabilities().configured)
    except Exception:                    # a model that cannot even say what it is serves nothing
        return False


def _most(name: str) -> int:
    """The bytes the file `name` of a memory is written up to (`SqliteStore._replace`), and so all a change of it may hold."""
    return {CORE: MAX_CORE_BYTES, LOG: MAX_LOG_BYTES}.get(name, MAX_LEDGER_BYTES)


def _strict_json(text: str):
    """The one JSON value of `text`, no key repeated, no NaN and nested as deep as a file of a store may be; ValueError otherwise."""
    if json_nesting_exceeds(text):
        raise ValueError("nesting is too deep")
    return json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json)


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")


def _places_among(rel: str, entries: list) -> list:
    """The entries of the directory `rel` of a memory that count against how many it is listed up to. Of memory/ itself not a store's
    own files, whose names begin with a dot as no id does (its lock, what it writes down for the next, `.return`, what a write
    that stopped left): a store that wrote one would shut the next one out. It writes none beside the places of any other."""
    return entries if rel != "memory" else [entry for entry in entries if not entry.name.startswith(".")]


def listed_places(root: SaveRoot, rel: str, limit: int) -> tuple[list, int]:
    """(the entries of the directory `rel` of a memory, how many of them count: `_places_among`): BudgetSpent when more than `limit`
    do, or there are more than KEPT_BESIDE others; nothing more of it is read."""
    entries = root.listdir(rel, limit=limit + (KEPT_BESIDE if rel == "memory" else 0))
    places = len(_places_among(rel, entries))
    if places > limit:
        raise BudgetSpent(f"more than {limit} entries")
    return entries, places


def parse_ledger(npc_id: str, data: bytes) -> tuple[list[MemoryEvent], list[str]]:
    """(events, lines that are not events of `npc_id`) of an events.jsonl. A line ends at a line feed and nowhere else:
    a text may hold U+2028, U+2029 or U+0085, which JSON leaves as they are."""
    events, bad = [], []
    seen: set[str] = set()
    for raw in (line.decode("utf-8", "replace") for line in data.split(b"\n")):
        if not raw.strip():
            continue
        try:
            event = MemoryEvent.from_json(_strict_json(raw))
        except (ValueError, RecursionError):
            bad.append(raw)
            continue
        if event.npc_id != npc_id or event.id in seen:
            bad.append(raw)
            continue
        seen.add(event.id)
        events.append(event)
    events.sort(key=lambda e: event_number(e.id))
    return events, bad


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


@dataclass(frozen=True)
class Owed:
    """What a memory still owes the save it was brought back to (`discard_after`): `behind`, the places a return could not
    bring back, each with the save it waits for; `unlisted`, the returns since the last one that listed every place;
    `reached`, how many of those each place has been brought back for. A save is (turn, half life[, clocks]). It is never
    changed, but replaced (`_StoreLogic._owe`)."""

    behind: dict = field(default_factory=dict)
    unlisted: tuple = ()
    reached: dict = field(default_factory=dict)

    def due(self, place: str) -> tuple | None:
        """The earliest save the place is still to be brought back to, None when it is not behind."""
        waiting = [*self.unlisted[self.reached.get(place, 0):], *([self.behind[place]] if place in self.behind else [])]
        return min(waiting, key=lambda due: due[0]) if waiting else None

    def done(self, place: str) -> "Owed":
        """The place was brought back."""
        return Owed({p: due for p, due in self.behind.items() if p != place}, self.unlisted, self._up_to_date(place))

    def removed(self, place: str) -> "Owed":
        """The group is gone, its name too."""
        return Owed({p: due for p, due in self.behind.items() if p != place}, self.unlisted,
                    {p: n for p, n in self.reached.items() if p != place})

    def without_group(self, group: str) -> "Owed":
        """A return can name a group a read reached before its NPC ever had a directory."""
        return Owed({p: due for p, due in self.behind.items() if place_parts(p)[1] != group}, self.unlisted,
                    {p: n for p, n in self.reached.items() if place_parts(p)[1] != group})

    def waits(self, place: str, due: tuple) -> "Owed":
        """The place could not be brought back to `due`, which is all it owes."""
        return Owed({**self.behind, place: due}, self.unlisted, self._up_to_date(place))

    def _up_to_date(self, place: str) -> dict:
        return {**self.reached, place: len(self.unlisted)} if self.unlisted else self.reached

    def passed_on(self, base: str, groups: list[str]) -> "Owed":
        """What was owed for all of an NPC's memory is owed for each of its groups."""
        behind = self.behind.copy()
        due = behind.pop(base)
        for place in groups:
            if place not in behind or behind[place][0] > due[0]:
                behind[place] = due
        return Owed(behind, self.unlisted, self.reached)

    def unlisted_too(self, due: tuple) -> "Owed":
        """One more return that could not list every place. Of those since which no place at all was brought back between one and the
        next, the earliest says it for all: a memory that can never be listed whole owes no more with every start."""
        unlisted, kept, now = (*self.unlisted, due), [], {}
        cuts = sorted({0, *self.reached.values()})
        for cut, end in zip(cuts, (*cuts[1:], len(unlisted))):
            now[cut] = len(kept)
            if cut < end:
                kept.append(min(unlisted[cut:end], key=lambda due: due[0]))
        return Owed(self.behind, tuple(kept), {place: now[n] for place, n in self.reached.items()})

    def of_these(self, places: set[str]) -> "Owed":
        """Every place there is was listed, and is one of `places`."""
        return Owed({p: due for p, due in self.behind.items() if p in places})

    def no_less_than(self, new: "Owed") -> "Owed":
        """Both this and `new`: nothing either says is owed is left out."""
        behind = {p: min((o.behind[p] for o in (self, new) if p in o.behind), key=lambda due: due[0])
                  for p in {**self.behind, **new.behind}}
        return Owed(behind, max(self.unlisted, new.unlisted, key=len), self.reached)


class _StoreLogic:
    """What both stores share: the rules of recording, recall, consolidation, forgetting, zone resets and the return to
    a save. A store provides the persistence (`_ledger`, `_append_event`, `_replace`, `_keyword`, `_vectors`, `_state`,
    `_fingerprint`, `_places`, `_zone_places`) and what it has not yet brought back to a save (`_owed`, changed by `_owe` alone).

    A place is the base of an NPC (all of its memory, in a single-player save) or one group of it (`groups`). Once
    `grouped` (`group_by_audience`: a shared world's store), every event with an audience is kept in its audience's
    group, and an NPC whose base still holds one ledger of every audience (an earlier version's) is split first
    (`_split`)."""

    policy: TierPolicy | None = None
    grouped = False
    clock = staticmethod(time.time)          # what the entries of a group's consolidation log are dated by

    def _start_groups(self) -> None:
        self._reader = threading.local()     # for whom the calling thread looks at it (`_read_for`)
        self._whole: set[str] = set()        # the bases known to hold no ledger of several audiences
        self._deleting: set[str] = set()     # the groups of a player whose memory is being deleted
        self._deletions: dict[str, int] = {}      # how many deletions of a group this store has finished
        self._gate = threading.Lock()        # held while the two above are read or changed together
        self._sweep_lock = threading.Lock()       # a return or deletion through its final update of Owed

    def group_by_audience(self) -> None:
        """Keep every NPC's memory in one group per audience from now on (a shared world, RFC-0003 §2.3). Nothing is
        read or written here: what an earlier version left in one ledger is split when it is used, or by
        `split_by_audience`."""
        self.grouped = True

    def split_by_audience(self, *, half_life: int = 1440) -> SplitReport:
        """Split what an earlier version kept in one ledger per NPC into its groups, for every NPC of the memory (see
        `_split`). An NPC it cannot be done for is refused until it can be: every operation on it tries again first."""
        self._writable()
        self.grouped = True
        bases, _complete = self._bases()
        total = SplitReport()
        for base, usable in bases:
            try:
                if not usable:
                    raise MemoryRuleError("an unusable directory")
                done = self._split(base, half_life)
            except Exception:
                total = replace(total, failed=total.failed + 1)
                continue
            if done is not None:
                total = replace(total, npcs=total.npcs + 1, events=total.events + done[0], dropped=total.dropped + done[1])
        return total

    def _split(self, base: str, half_life: int = 1440) -> tuple[int, int] | None:
        """Make the groups of the NPC kept at `base` out of the one ledger an earlier version kept for every audience;
        (events moved, events and lines dropped), None when there was nothing to split.

        Every event goes to the group of its audience as it is (`split_events`). The old core impressions summed up
        every audience together: no line of them is carried over, each group's are rebuilt by the rules from its own
        events (left empty when there were none yet). The old consolidation log and the lines of the ledger that are no
        events could hold any player's words, so they go too. Events without an audience (a single-player save's) belong
        to no group and stay where they are; a ledger of nothing else is left untouched.

        It is made under the NPC's own lock, the groups first and the old ledger last, and an event a group already
        holds is not added to it again: stopped at any point, it is done again from the start with the same result. No
        operation uses a group before the split is finished, so nothing removed from one comes back."""
        if base in self._whole:
            return None
        if self._one_ledger(base) is None:               # looked at again under the lock, when there is one
            self._whole.add(base)
            return None
        with self._settling(), self._writing_in(base) as present:
            old = self._one_ledger(base) if present else None
            if old is None:
                self._whole.add(base)
                return None
            events, bad, had_core = old
            audiences, unowned, lost = split_events(events)
            for audience in sorted(audiences, key=lambda a: (a != WORLD_AUDIENCE, a)):    # what the others may rest on first
                self._join_group(f"{base}/{group_of(audience)}", audiences[audience], had_core, half_life)
            self._clear_base(base, events, unowned)
            self._whole.add(base)
            if base in self._owed.behind:                # a return it could not be split for: its groups owe it now
                groups = self._groups(base)
                self._owe(lambda owed: owed.passed_on(base, groups))
            return sum(len(held) for held in audiences.values()), lost + len(bad)

    @contextlib.contextmanager
    def _writing_in(self, place: str):
        """`_changing`, once the store may be written."""
        self._writable()
        with self._changing(place) as present:
            yield present

    def _join_group(self, place: str, events: list[MemoryEvent], had_core: bool, half_life: int) -> None:
        """Add `events` to the group at `place` (those it does not hold yet) and rebuild its core impressions from what
        it holds then, when there were any before."""
        with self._changing(place, create=True):
            state = self._state(place)
            held, core = (state[0], state[2]) if state is not None else ([], "")
            known = {event.id for event in held}
            merged = sorted(held + [event for event in events if event.id not in known], key=lambda e: event_number(e.id))
            if had_core or core:
                core = self._rules_core(place, merged, half_life)
            self._replace(place, merged, core, "", before=merged)

    def _rules_core(self, place: str, events: list[MemoryEvent], half_life: int) -> str:
        """The core impressions the rules make of `events` alone, at the newest minute among them ("" for a tier that
        keeps none, or when they could not be made: the next consolidation makes them)."""
        rule = self._owner_rule(place)
        if rule is None or not rule.core or not events:
            return ""
        try:
            return plan_consolidation(_npc(place), events, "", rule, now_minute=max(e.world_minute for e in events),
                                      half_life=half_life, also=self._of_world(place, outside(events))).core or ""
        except ValueError:
            return ""

    def _of_world(self, place: str, ids: set[str]) -> frozenset[str]:
        """Those of `ids`, which the memory at `place` rests on and does not hold, that are the world's: a player's
        inference may rest on what the world knows (RFC-0003 §2.3), and on nothing else outside their group. The world's
        ledger is read only when there is one to look for."""
        base, group = place_parts(place)
        if not ids or group in (None, WORLD_GROUP):
            return frozenset()
        return frozenset(ids & {event.id for event in self._ledger(f"{base}/{WORLD_GROUP}")})

    def _of_world_at(self, place: str, ids: set[str], turn: int) -> frozenset[str]:
        """`_of_world`, of what the world's group holds once it is brought back to `turn` too, whether it was yet or not."""
        base, group = place_parts(place)
        if not ids or group in (None, WORLD_GROUP):
            return frozenset()
        events = self._ledger(f"{base}/{WORLD_GROUP}")
        gone = dependents(events, {event.id for event in events if event.turn > turn} | outside(events))
        return frozenset(ids & {event.id for event in events if event.id not in gone})

    def _visible(self, npc_id: str, audience: str | None = None) -> list[str]:
        """The places that hold what `audience` may read of the NPC's memory, each ready to be used (`_ready`): the base
        alone in a single-player save; in a shared world the player's own group, then the world's. Without an
        audience, every one of them."""
        base = self._where(npc_id)
        if not self.grouped:
            return [self._ready(base)]
        self._split(base)
        if audience is None:
            places = ([base] if self._holds_ledger(base) else []) + self._groups(base)
        else:
            places = list(dict.fromkeys(f"{base}/{group_of(a)}" for a in (audience, WORLD_AUDIENCE)))
        return [self._ready(place) for place in places]

    def _writable(self) -> None:
        """Raise MemoryRuleError when this store may not be written (a read-only SqliteStore, one that is only looked at)."""
        if self._viewing():
            raise MemoryRuleError("this memory store is only looked at, or no longer held by whom it is asked for: nothing is changed")

    def _viewing(self) -> bool:
        """Whether the store only shows what is there, and changes nothing by any way, as far as the calling thread goes."""
        return getattr(self._reader, "over", False)

    @contextlib.contextmanager
    def _read_for(self, lease, using):
        """The block in which the calling thread looks at the store for the holder of `lease`. What it finds undone it finishes inside
        `using()`, a change of that holder's, or not at all: once that one is over, though it were in the middle of the block,
        nothing is changed by it."""
        reader = self._reader
        before = getattr(reader, "using", None), getattr(reader, "over", False)
        reader.using, reader.over = using, False
        try:
            yield
        finally:
            reader.using, reader.over = before

    @contextlib.contextmanager
    def _settling(self):
        """The block in which a look at the memory finishes what it found undone (a return that is owed, a ledger to be split);
        yields whether it may."""
        using = getattr(self._reader, "using", None)
        if using is None:                         # (whoever changes the memory is inside a change already)
            yield True
            return
        with contextlib.ExitStack() as inside:
            try:
                inside.enter_context(using())
            except Exception:                     # it may change nothing any more, whatever it calls that: it only looks from here on
                self._reader.over = True
            yield not self._viewing()

    def _unsettled(self, place: str) -> str:
        """`place`, which is behind and may not be brought back now, for a store that can show it as that would leave it."""
        raise MemoryRuleError(f"the memory of {_npc(place)} is not brought back to the save yet, and is no longer changed by whoever "
                              "looks at it: it is not shown")

    def _pending(self, place: str) -> tuple | None:
        """The save (turn, half_life and, when the caller named them, its clocks) the place must still be brought back to
        before it is used, None when it is not behind (`Owed.due`)."""
        return self._owed.due(place)

    def _place(self, npc_id: str) -> str:
        """Where all of the NPC's memory lives in a single-player save (`_where`), ready to be used (`_ready`)."""
        return self._ready(self._where(npc_id))

    def _ready(self, place: str) -> str:
        """`place`, once it is known to hold nothing newer than the save the store was last brought back to
        (`discard_after`): every operation of a store on a memory starts here. One that could not be brought back then
        (a failure of its own, or a return that could not list every place of the memory) is brought back now, once, to
        the earliest save it was not brought back for, or MemoryRuleError: it is never read or written while it may
        remember a turn the save does not hold. (Who may not write any more by the time it is looked at: `_unsettled`.)"""
        due = self._pending(place)
        if due is None:
            return place
        with self._settling() as may:
            if not may:
                return self._unsettled(place)
            try:                                      # and struck out before anything new is recorded there: it is not of that
                self._discard_place(place, *due, owed=True)                                                          # return
            except ReturnNotKept:
                raise
            except Exception as failure:
                raise MemoryRuleError(f"the memory of {_npc(place)} may hold turns after the save (turn {due[0]}) and could "
                                      f"not be brought back to it ({_category(failure)}): it is not used until it can be") \
                    from None
        return place

    def _owe(self, change) -> None:
        """What the memory still owes a save is what `change` makes of it (an `Owed` of the one before) from now on, here and for
        a store opened later: the two, and the reading of the one before, are one step, for the groups of an NPC are used side
        by side, and one that is done must not be owed again by what another did meanwhile.
        ReturnNotKept when it cannot be written down (`_keep_return`), and then nothing is struck out here either: what the
        disk may still say is owed is brought back again before the place is used, never forgotten and then done, by a
        store opened later, to what was recorded since."""
        with self._mutex:
            owed = change(self._owed)
            try:
                self._keep_return(owed)
            except ReturnNotKept:
                self._owed = self._owed.no_less_than(owed)
                raise
            self._owed = owed

    def _keep_return(self, owed: Owed) -> None:
        """Write `owed` down for a store opened later; ReturnNotKept when it cannot be. A store in one process alone has
        nobody to tell."""

    def _where(self, npc_id: str) -> str:
        """Where the NPC's memory lives, relative to the memory directory: `zones/<zone_id>/<npc_id>` for a tier whose
        memory its zone owns (VENDOR), `<npc_id>` for every other tier, so two zones' vendors of one id never meet,
        whatever policy a store was opened with. A VENDOR has its memory under the valid zone id its policy names for it
        or nowhere: without one (a zone that states no id, a policy given the tier alone) every operation on it raises
        MemoryRuleError, and it never falls back to `<npc_id>`, where a companion of the same id keeps its own memory."""
        check_npc_id(npc_id)
        policy = self.policy
        if policy is not None and policy.rule(npc_id).zone_scoped:
            zone = policy.zone_of(npc_id)
            if zone is None:
                raise MemoryRuleError("a vendor's memory belongs to its zone, and its zone states no zone id: it keeps no "
                                      "memory (give the zone a zone_id in environment.yaml)")
            return f"{ZONES_DIR}/{check_zone_id(zone)}/{npc_id}"
        return npc_id

    @contextlib.contextmanager
    def _changing(self, place: str, *, create: bool = False):
        """Hold what keeps other writers of this NPC's memory out while the block changes it (a store in one process
        alone needs nothing); yields whether the NPC has memory to change."""
        yield True

    # ------------------------------------------------------------------ recording

    def record(self, event: MemoryEvent):
        """Keep `event` (its id is given here) unless its NPC's tier keeps nothing; the event as stored, or None. In a
        shared world it goes to the group of its audience (`_home`)."""
        self._writable()
        if not isinstance(event, MemoryEvent):
            raise MemoryRuleError("record takes a MemoryEvent")
        check_npc_id(event.npc_id)
        if not rule_for(self.policy, event.npc_id).records:
            return None
        return self._append_event(event)

    def _home(self, event: MemoryEvent) -> str:
        """The place `event` is recorded at: its NPC's base in a single-player save (and for an event without an
        audience), else the group of its audience. MemoryRuleError while that player's memory is being deleted."""
        base = self._where(event.npc_id)
        if not self.grouped or event.audience is None:
            return self._ready(base)
        self._split(base)
        group = group_of(event.audience)
        if group in self._deleting:
            raise MemoryRuleError("the memory of this player is being deleted: nothing is recorded for them until it is")
        return self._ready(f"{base}/{group}")

    def _begun(self, event: MemoryEvent) -> tuple | None:
        """What tells later, under the lock (`_deleted_since`), whether the group `event` goes to was deleted after the
        write of it began: how many deletions of it this store has finished, and the mark its version begins with (one
        made again has another, whoever deleted it). Asked before anything else of the write; None outside a group."""
        if not self.grouped or event.audience is None:
            return None
        place = f"{self._where(event.npc_id)}/{group_of(event.audience)}"
        with self._gate:
            finished = self._deletions.get(place_parts(place)[1], 0)
        return finished, self._mark(place)

    def _mark(self, place: str) -> str | None:
        version = self._version(place)
        return version.split()[0] if version else None

    def _deleted_since(self, place: str, begun: tuple | None) -> bool:
        """Whether the group at `place` (its lock held) is being deleted, or was since `begun`: what was being written
        for the player when their deletion started is then never written after the deletion is reported done."""
        if begun is None:
            return False
        group = place_parts(place)[1]
        with self._gate:
            if group in self._deleting or self._deletions.get(group, 0) != begun[0]:
                return True
        return begun[1] is not None and self._mark(place) != begun[1]

    @staticmethod
    def _check_evidence(place: str, event: MemoryEvent, held) -> None:
        """MemoryRuleError when an inference recorded in a group rests on an event the group (its ids `held`) does not
        hold: what is concluded from one audience's memory stays in that audience's group."""
        if event.origin == "inferred" and place_parts(place)[1] is not None and not set(event.evidence) <= set(held):
            raise MemoryRuleError("an inference is kept in the group of the events it rests on: it cites one of another")

    # ------------------------------------------------------------------ recall

    def recall(self, npc_id: str, query: RecallQuery, *,
               prepared: PreparedConsolidation | None = None) -> Recollection:
        """The NPC's memories that answer `query`, best first (see `theseed.memory.ranking`). The second lane runs only
        when the query carries an Embedding or a Decision that is configured; when one fails, the first lane's answer
        stands and a note says so. Only what the query's audience may read is looked at (in a shared world the groups of
        the world and of that player; without one what is no audience's, and no group), and every bound of the second lane is one recall's, both groups together.
        `prepared` (`prepare_consolidation`, not written yet) is what the NPC remembers of the memories it still fits:
        the recall is the one its commit would give."""
        places, events, relevance = self._by_words(npc_id, query, prepared)
        if not events:
            return Recollection()
        lanes = {key: ["keyword"] for key in relevance}
        notes: list[str] = []
        if _configured(query.embedding):
            try:
                similarity = self._similarity(places, query, events, relevance)
            except RecallBudgetSpent as spent:    # a budget would be passed: the first lane's answer stands
                notes.append(f"（記憶：向量召回超過上限（{spent.what}），只用關鍵字）")
                similarity = None
            except Exception as failure:          # the second lane is optional: the first one's answer stands
                notes.append(f"（記憶：向量召回失敗（{_category(failure)}），只用關鍵字）")
                similarity = None
            if similarity is not None:
                if isinstance(query.embedding, TurnVectors) and (note := query.embedding.lacking(len(similarity), len(events))):
                    notes.append(note)
                closest = sorted(similarity, key=lambda k: similarity[k], reverse=True)[:2 * query.candidates]
                for key in set(relevance) | {k for k in closest if similarity[k] > 0}:
                    kw = relevance.get(key, 0.0)
                    relevance[key] = kw / (1 + kw) + max(0.0, similarity.get(key, 0.0))
                    if similarity.get(key, 0.0) > 0:
                        lanes.setdefault(key, []).append("embedding")
        ranked = sorted((key for key in relevance if relevance[key] > 0),
                        key=lambda k: (relevance[k] * decay(query.now_minute, events[k].world_minute, query.half_life)
                                       * weight(events[k].importance), events[k].world_minute, event_number(k)),
                        reverse=True)
        scores = {k: relevance[k] * decay(query.now_minute, events[k].world_minute, query.half_life)
                  * weight(events[k].importance) for k in ranked}
        if _configured(query.decision) and ranked:
            ranked = self._decide(query, ranked, events, lanes, notes)
        chosen = self._chosen(ranked, events, query)
        return Recollection([Recalled(events[key], scores[key], tuple(lanes.get(key, ["keyword"]))) for key in ranked
                             if key in chosen], notes)

    def _by_words(self, npc_id: str, query: RecallQuery, prepared: PreparedConsolidation | None) \
            -> tuple[list[str], dict[str, MemoryEvent], dict[str, float]]:
        """A recall's first lane: (the places it reads, the events the query's audience may read there, how well each of them
        answers it by its words)."""
        check_npc_id(npc_id)
        if not isinstance(query, RecallQuery):
            raise MemoryRuleError("recall takes a RecallQuery")
        if query.audience is None and self.grouped:
            base = self._where(npc_id)
            self._split(base)
            places = [self._ready(base)] if self._holds_ledger(base) else []
        else:
            places = self._visible(npc_id, query.audience)
        plans = self._plans(places, prepared)
        events = self._readable(places, query.audience, plans)
        if not events:
            return places, events, {}
        wanted = query_tokens(query.text)[:MAX_QUERY_TOKENS]
        if not wanted:
            relevance = {}
        elif plans:                                   # no index knows what a consolidation not written yet keeps
            relevance = keyword_scores(wanted, {key: event.text for key, event in events.items()})
        else:
            score = self._keyword_of_groups if len(places) > 1 else self._keyword
            relevance = dict(score(places if len(places) > 1 else places[0], wanted, events))
        return places, events, relevance

    def to_compare(self, npc_id: str, query: RecallQuery, *,
                   prepared: PreparedConsolidation | None = None) -> Wanted | None:
        """The memories `recall` would compare with the query by vector, those that answer it best first, and the vectors held of
        them; None when there is nothing to compare. A session asks this of each NPC on stage and then for all of it at once
        (`theseed.memory.ahead`)."""
        if not isinstance(query, RecallQuery) or not _configured(query.embedding):
            return None
        places, events, relevance = self._by_words(npc_id, query, prepared)
        if not events:
            return None
        info = query.embedding.capabilities()
        dimensions = getattr(info, "dimensions", 0) or 0
        chosen = {key: events[key] for key in self._compared(events, relevance, dimensions or 1)}
        return Wanted(npc_id, places, chosen, self._vectors(places, (str(getattr(info, "model_id", "")), dimensions), chosen,
                                                            list(chosen), None, None))

    def keep_vectors(self, wanted: Wanted, vectors: dict[str, array], model_id: str) -> None:
        """Hold `vectors` (event id -> its vector, of `wanted`) for the next recalls, within what a store holds."""
        if vectors:
            size = len(next(iter(vectors.values())))
            self._vectors(wanted.places, (model_id, size), wanted.events, list(vectors), _Made(wanted.events, vectors), None)

    @staticmethod
    def _compared(events: dict[str, MemoryEvent], relevance: dict[str, float], dimensions: int) -> list[str]:
        """The events a recall compares by vector: the best by their words, then the newest, as many as an NPC may hold vectors of."""
        return sorted(events, key=lambda k: (relevance.get(k, 0.0), events[k].world_minute, event_number(k)),
                      reverse=True)[:min(MAX_VECTOR_EVENTS, MAX_VECTOR_CELLS // dimensions)]

    def _plans(self, places: list[str], prepared: PreparedConsolidation | None) -> dict[str, Plan]:
        """What `prepared` makes of each of `places`, for the ones it changes and that are still as they were when it
        read them (one written or deleted meanwhile is read as it is: its result will not be written either)."""
        if prepared is None:
            return {}
        return {group.place: group.plan for group in prepared.groups
                if group.plan is not None and group.place in places and not self._is_deleting(group.place)
                and self._version(group.place) == group.version and self._fingerprint(group.place) == group.fingerprint}

    def _readable(self, places: list[str], audience: str | None, plans: dict[str, Plan] = {}) -> dict[str, MemoryEvent]:
        """The recallable events of `places` that `audience` may read (without one, those of no audience), by id; of a place
        `plans` holds, the ones its consolidation keeps."""
        if plans:
            events = {}
            for place in places:
                held = {e.id: e for e in plans[place].events if e.recallable} if place in plans \
                    else self._recallable(place)
                for key, event in held.items():
                    events.setdefault(key, event)
        elif len(places) == 1:
            events = self._recallable(places[0])
        else:
            events = {}
            for place in places:
                for key, event in self._recallable(place).items():
                    events.setdefault(key, event)
        if audience is None:
            return {key: event for key, event in events.items() if event.audience is None}
        return {key: event for key, event in events.items() if audience_visible(event.audience, audience)}

    @staticmethod
    def _chosen(ranked: list[str], events: dict[str, MemoryEvent], query: RecallQuery) -> set[str]:
        """The ids of `ranked` a recall gives: the best first, within the query's limit and characters. For a player
        (RFC-0003 §2.3) their own events are chosen first, then the world's fill what is left: of the two events an NPC
        records of one turn of the player's, the world's says less, so it is passed over when the player's is chosen, and
        stands like any other when that one is not."""
        chosen: set[str] = set()
        used = 0
        order, pairs = _own_first(ranked, events, query)
        for key in order:
            if len(chosen) >= query.limit:
                break
            size = len(events[key].text)
            if chosen.intersection(pairs.get(key, ())) or used + size > query.max_chars:
                continue
            used += size
            chosen.add(key)
        return chosen

    def _similarity(self, places: list[str], query: RecallQuery, events: dict[str, MemoryEvent],
                    relevance: dict[str, float]) -> dict[str, float]:
        """The cosine similarity of the query's vector to the vectors of at most MAX_VECTOR_EVENTS events (the best by
        keyword relevance, then the newest), and no more than an NPC may hold of MAX_VECTOR_CELLS numbers; every
        embedding call asked of the query's budget first. RecallBudgetSpent when a budget would be passed."""
        model, budget = query.embedding, query.budget
        if isinstance(model, TurnVectors):            # (all of the turn's were asked for already)
            return model.similarity(_npc(places[0]), events)
        if budget is not None:
            budget.spend()
        (vector,) = model.embed([query.text])
        dimensions = len(vector)
        if not 1 <= dimensions <= MAX_VECTOR_DIMENSIONS:
            raise RecallBudgetSpent("向量維度")
        chosen = self._compared(events, relevance, dimensions)
        info = model.capabilities()
        version = (str(getattr(info, "model_id", "")), dimensions)
        vectors = self._vectors(places, version, events, chosen, model, budget)
        return {key: cosine(vector, vectors[key]) for key in chosen if key in vectors}

    @staticmethod
    def _decide(query: RecallQuery, ranked: list[str], events: dict[str, MemoryEvent], lanes: dict, notes: list[str]):
        """Let the Decision keep the relevant ones among the best `candidates` (each a yes/no question the engine
        lists); anything but a selection leaves the ranking as it was."""
        # the world's event of a turn whose event of the player's is here is asked of as that one, which says all of it
        order, pairs = _own_first(ranked, events, query)
        listed = list(dict.fromkeys(other for key in order for other in pairs.get(key, (key,))))[:query.candidates]
        # in a shared world the ids tell how much the NPC keeps of others: each candidate has a name of this request's
        names = {key: key if query.audience is None else f"m{n}" for n, key in enumerate(listed, 1)}
        state = {"此刻": query.text, "記憶": {names[key]: events[key].text for key in listed}}
        questions = {names[key]: {"type": "yes_no", "instructions": f"記憶 {names[key]} 和此刻的場面有關嗎？", "criteria": {}}
                     for key in listed}
        try:
            result = query.decision.evaluate(state, questions)
        except Exception as failure:              # a Decision should not raise; if it does, the ranking stands
            notes.append(f"（記憶：決策篩選失敗（{_category(failure)}），沿用排序）")
            return ranked
        status = result.get("status") if isinstance(result, dict) else None
        if status == "not_configured":
            return ranked
        answers = result.get("answers") if status == "selected" else None
        if not isinstance(answers, dict) or set(answers) != set(questions):
            notes.append("（記憶：決策篩選沒有可用的答案，沿用排序）")
            return ranked
        said = {key for key in listed if isinstance(answers[names[key]], dict) and answers[names[key]].get("yes") is True}
        kept = [key for key in ranked if key in said or said.intersection(pairs.get(key, ()))]
        for key in kept:
            lanes.setdefault(key, ["keyword"]).append("decision")
        return kept

    # ------------------------------------------------------------------ consolidation, forgetting, resets

    def consolidate(self, npc_id: str, *, now_minute: int, models=None, half_life: int = 1440) -> ConsolidationReport:
        """Consolidate the NPC's memory at the end of its day (see `theseed.memory.consolidation`), when it has events
        newer than the last consolidation; in a shared world each group on its own, by its own limits, and the report
        adds them up: one that cannot be read or written stays as it was and never stops the others (the report's
        `failures`). The files are hashed when read and compared before anything is written: a
        change in between is a conflict, and nothing is written. `now_minute` is a world minute the memory holds
        (`check_minute`)."""
        self._writable()
        check_npc_id(npc_id)
        check_minute(now_minute)
        if not rule_for(self.policy, npc_id).records:
            return ConsolidationReport(npc_id, "not_kept")
        _groups, reports, failures = self._each_group(npc_id, now_minute, models, half_life, write=True)
        return _combined(npc_id, reports, failures)

    def prepare_consolidation(self, npc_id: str, *, now_minute: int, models=None,
                              half_life: int = 1440) -> PreparedConsolidation:
        """What `consolidate` would make of the NPC's memory, computed and not written: each memory is read under its
        lock, with the version it had, and the lock is let go. `commit_consolidation` writes it later (RFC-0003 §2.3: a
        shared world's turn consolidates when it starts and writes only once it has committed). A group that cannot be
        read is left out, as `consolidate` leaves it."""
        self._writable()
        check_npc_id(npc_id)
        check_minute(now_minute)
        if not rule_for(self.policy, npc_id).records:
            return PreparedConsolidation(npc_id)
        groups, _reports, failures = self._each_group(npc_id, now_minute, models, half_life, write=False)
        return PreparedConsolidation(npc_id, tuple(groups), tuple(failures))

    def _each_group(self, npc_id: str, now_minute: int, models, half_life: int, *, write: bool) \
            -> tuple[list[PreparedGroup], list[ConsolidationReport], list[str]]:
        """(what a consolidation makes of each memory of the NPC, their reports, why each one left out was), each read, and
        with `write` written, under its lock. In a shared world a group that fails (a file that cannot be read, a lock not
        given) is one player's trouble: the others go on, and only the class of the failure is said, never whose it was
        (RFC-0003 §2.3: each group is consolidated on its own). The world's group comes before the players', whose
        inferences may rest on it."""
        base = self._where(npc_id)
        places = [base]
        if self.grouped:
            self._split(base)
            places = ([base] if self._holds_ledger(base) else []) + self._groups(base, usable=False)
            places.sort(key=lambda place: place_parts(place)[1] not in (None, WORLD_GROUP))
        groups, reports, failures = [], [], []
        world: _WorldGroup | None = _WorldGroup()                # None: it could not be read
        for place in places:
            is_world = place_parts(place)[1] == WORLD_GROUP
            try:
                with self._changing(self._ready(place)) as present:
                    state = self._state(place) if present and not self._is_deleting(place) else None
                    if state is None:
                        continue
                    group = self._prepared(place, state, now_minute, models, half_life, world)
                    report = self._write_back(group) if write else group.report
            except Exception as failure:
                if not self.grouped:
                    raise
                failures.append(_category(failure))
                world = None if is_world else world
                continue
            groups.append(group)
            reports.append(report)
            if is_world:
                plan = group.plan if report.status != "conflict" else None
                world = _WorldGroup(frozenset(e.id for e in (state[0] if plan is None else plan.events)),
                                    {} if plan is None else plan.merged)
        return groups, reports, failures

    def commit_consolidation(self, prepared: PreparedConsolidation) -> ConsolidationReport:
        """Write what `prepare_consolidation` computed, each memory under its lock and only as it was when it was read:
        one written meanwhile, or deleted (and perhaps made again since: the version of a group begins with a new mark),
        keeps what it holds and its result is dropped, a conflict; one of a player being deleted is left out. In a
        shared world one that cannot be written never stops the others (`_each_group`)."""
        self._writable()
        reports, failures, as_planned = [], list(prepared.failures), True
        for group in prepared.groups:
            report = None
            try:
                with self._changing(self._ready(group.place)) as present:
                    if self._is_deleting(group.place):
                        continue
                    if not present or self._version(group.place) != group.version or (group.leans and not as_planned):
                        report = replace(group.report, status="conflict", notes=(CONFLICT,))
                    else:
                        report = self._write_back(group)
            except Exception as failure:
                if not self.grouped:
                    raise
                failures.append(_category(failure))
            if report is not None:
                reports.append(report)
            if place_parts(group.place)[1] == WORLD_GROUP and group.plan is not None:
                as_planned = report is not None and report.status != "conflict"
        return _combined(prepared.npc_id, reports, failures)

    def _prepared(self, place: str, state, now_minute: int, models, half_life: int,
                  world: _WorldGroup | None) -> PreparedGroup:
        """The consolidation of the memory at `place`, read as `state` (its lock held). `world` is what the same
        consolidation leaves of the world's group: a player's inference resting on one of its events stands while the
        world holds it, or what stands for it. When the world's group could not be read (None) nothing is known of what
        they rest on, and none goes for it."""
        npc_id, rule = _npc(place), rule_for(self.policy, _npc(place))
        events, bad, old_core, through, fingerprint = state
        version = self._version(place)
        newest = max((event_number(e.id) for e in events), default=0)
        beyond = outside(events) if place_parts(place)[1] not in (None, WORLD_GROUP) else set()
        also, moved = (frozenset(beyond), {}) if world is None else (world.ids if beyond else frozenset(), world.moved)
        leans = bool(beyond - also)                          # what one rests on is not there (any more): looked at again
        if newest <= through and not bad and not leans:
            return PreparedGroup(place, version, fingerprint,
                                 ConsolidationReport(npc_id, "skipped", before=len(events), kept=len(events)))
        method = "rules"
        if model_core(models, old_core, events, rule) != NOT_USED:          # pragma: no cover - no model version yet
            method = "model"
        plan = plan_consolidation(npc_id, events, old_core, rule, now_minute=now_minute, half_life=half_life, also=also,
                                  moved=moved if leans else None)
        report = replace(plan.report, method=method)
        if report.status == "unchanged" and not bad:
            return PreparedGroup(place, version, fingerprint, report, newest=newest)
        entry = log_entry(plan, old_core, now_minute=now_minute, bad=bad, limit=_entry_limit(place))
        rests = outside(plan.events, plan.core or "") if beyond else set()      # (known to be there or not: `_write_back`)
        return PreparedGroup(place, version, fingerprint, replace(report, status="consolidated"), tuple(events), plan, entry,
                             newest, leans, frozenset(rests))

    def _write_back(self, group: PreparedGroup) -> ConsolidationReport:
        """Write a prepared consolidation (the memory's lock held); its report, a conflict when a file changed, or when the
        world's group does not hold any more what a player's inference in it rests on, whether that group had something
        to consolidate or not, and could be read when this was computed or not; one that cannot be read now raises, and
        this group waits with it. The world's lock is not asked for: whatever takes an event out of the world's group sees
        to the players' groups too, each under its lock, so one that comes after this look comes to this group later."""
        if group.plan is not None:
            if (self._fingerprint(group.place) != group.fingerprint    # compared again, inside the lock, right before
                    or group.rests - self._of_world(group.place, set(group.rests))):                       # replacing
                return replace(group.report, status="conflict", notes=(CONFLICT,))
            self._replace(group.place, group.plan.events, group.plan.core, group.entry, before=list(group.before))
        if group.newest is not None:
            self._mark_consolidated(group.place, group.newest)
        return group.report

    def _is_deleting(self, place: str) -> bool:
        return place_parts(place)[1] in self._deleting

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int:
        """Remove the events `event_ids` (or, with `all`, every event and the core impressions too); how many events went.
        What rests on a forgotten event goes with it: an inferred event citing it, and every line of the core
        impressions that cites one of them. What is removed is backed up in consolidation.md first. A file changed
        meanwhile by something that took no lock raises MemoryConflict, and nothing is forgotten."""
        self._writable()
        places = self._visible(npc_id)
        if len(places) > 1 and event_ids:                    # what rests on one goes too, whichever group holds it
            event_ids = sorted(dependents(self.events(npc_id), set(event_ids)))
        return sum(self._forget(place, event_ids, all, "忘記") for place in places)

    def _forget(self, place: str, event_ids, everything: bool, title: str) -> int:
        with self._changing(place) as present:
            state = self._state(place) if present and not self._is_deleting(place) else None
            if state is None:
                return 0
            events, bad, old_core, _through, fingerprint = state
            wanted = {e.id for e in events} if everything else dependents(events, set(event_ids or []))
            removed = [e for e in events if e.id in wanted]
            stray = cited(old_core) - {e.id for e in events}     # lines resting on what the ledger lost: work too
            stray -= self._of_world(place, stray)
            if not removed and not stray and not (everything and old_core):
                return 0
            kept = [e for e in events if e.id not in wanted]
            core = "" if everything else without_events(old_core, wanted | stray)
            changed = core != old_core
            entry = reset_entry(title, removed=removed, old_core=old_core if changed else "", limit=_entry_limit(place),
                                bad=bad)                      # the ledger is written without them: backed up
            if self._fingerprint(place) != fingerprint:      # compared again, inside the lock, right before replacing
                raise MemoryConflict(CONFLICT)
            self._replace(place, kept, core if changed or everything else None, entry,
                          intents="" if everything else None, before=events)
            return len(removed)

    def forget_audience(self, audience: str) -> int:
        """Remove, in every NPC's memory this store keeps (a zone's vendor memory included), every event of `audience`
        (`player:<player id>` only) and everything resting on one: every inferred event citing one, and every line of
        the core impressions resting on one (for a tier that keeps a core it is rebuilt from what is kept by the rules
        of consolidation; any other core only loses the lines resting on what went). The intents are cleared and the
        consolidation log is replaced by one entry without a backup, so no copy of the removed text is left in any
        file of the memory directory (`SqliteStore`); the id counter stays past every id removed. Other audiences'
        events are not changed. Returns how many events were removed. `world`, an audience that is none and any other
        not a player's are refused (MemoryRuleError, a ValueError). A place of the memory that could not be listed or
        used (a directory that is none, cannot be read, or has a case twin; a listing past its bound), or one of whose files
        could not be written, is never passed over in silence: every place that could be is done first, then MemoryRuleError
        says how many events went and that the memory could not all be reached (make it usable and forget again).

        In a shared world the player's group goes whole, in every NPC's memory (`_delete_groups`)."""
        self._writable()
        if not isinstance(audience, str) or not audience.startswith("player:") or not AUDIENCE_RE.match(audience):
            raise MemoryRuleError("forget_audience takes a player's audience, 'player:<player id>': world memories and "
                                  "events without an audience are not forgotten by it")
        if self.grouped or self._holds_groups():
            return self._delete_groups(group_of(audience))
        places, complete = self._places()
        removed = unreached = 0
        for place, usable in places:
            try:                                             # (the others are done whatever becomes of one)
                if not usable:
                    raise MemoryRuleError("an unusable directory")
                removed += self._forget_audience_place(place, audience)
            except Exception:
                unreached += 1
        if unreached or not complete:
            raise MemoryRuleError(f"forget_audience removed {removed} event(s), but the memory could not all be reached "
                                  f"({unreached} place(s) unusable{'' if complete else ', the listing incomplete'}): "
                                  "what is there may still hold the player's words; make it usable and forget again")
        return removed

    def _delete_groups(self, group: str) -> int:
        """Delete the group `group` (one player's) of every NPC, everything in it: its events, core impressions and
        consolidation log, and whatever a write that stopped left there; how many events went. The group is marked as
        being deleted first: from then on nothing is recorded in it, and a consolidation or a return that gets its lock
        leaves it alone; and a record that began before the deletion ended is refused whenever it gets the lock
        (`_deleted_since`). Each group is deleted under its lock, so one that was being written is waited for. An NPC whose
        memory an earlier version kept in one ledger is split before (`_split`: the player's words may be in it). What
        could not be reached is said once everything else is done, as `forget_audience` says."""
        removed = unreached = 0
        with self._sweep_lock:
            with self._gate:
                self._deleting.add(group)
            try:
                bases, complete = self._bases()
                for base, usable in bases:
                    try:
                        if not usable:
                            raise MemoryRuleError("an unusable directory")
                        self._split(base)
                        removed += self._erase(f"{base}/{group}")
                    except Exception:
                        unreached += 1
                if complete and not unreached:
                    self._owe(lambda owed: owed.without_group(group))
            finally:
                with self._gate:                     # both at once: a write begun before now finds one or the other
                    self._deletions[group] = self._deletions.get(group, 0) + 1
                    self._deleting.discard(group)
        if unreached or not complete:
            raise MemoryRuleError(f"forget_audience removed {removed} event(s), but the memory could not all be reached "
                                  f"({unreached} place(s) unusable{'' if complete else ', the listing incomplete'}): "
                                  "make it usable and forget again")
        return removed

    def _place_batches(self):
        yield self._places()

    def expire_log(self, before: float) -> int:
        """Remove every entry of every group's consolidation log written before `before` (a time in seconds, as
        `time.time` gives it): the log is a backup of what consolidations and forgets removed, a player's words among
        it, and is kept for a period only (RFC-0003 §2.3, RFC-0004 §2.12). The ledger and the core impressions are not
        touched. An entry that does not say when it was written goes too. How many entries went; MemoryRuleError, once
        the others are done, when a memory could not be reached. A single-player save's log has no such period. A `before` that
        is no time (NaN, which nothing is later than) is refused, and nothing goes."""
        self._writable()
        if isinstance(before, bool) or not isinstance(before, (int, float)) or before != before:
            raise MemoryRuleError("what is kept of the consolidation logs is said by a time in seconds")
        if not self.grouped:
            return 0
        gone = unreached = 0
        complete = True
        for places, listed in self._place_batches():
            complete &= listed
            for place, usable in places:
                if place_parts(place)[1] is None:
                    continue
                try:
                    if not usable:
                        raise MemoryRuleError("an unusable directory")
                    gone += self._expire_place(place, before)
                except Exception:
                    unreached += 1
        if unreached or not complete:
            raise MemoryRuleError(f"{gone} entries of the consolidation logs were removed, but the memory could not all be "
                                  f"reached ({unreached} place(s) unusable{'' if complete else ', the listing incomplete'})")
        return gone

    def _expire_place(self, place: str, before: float) -> int:
        with self._changing(place) as present:
            if not present or self._is_deleting(place):
                return 0
            self._clean(place)
            entries = [part for part in LOG_ENTRY_RE.split(self._log_text(place)) if part.strip()]
            cut = entries[:1] == [LOG_TRIMMED]            # the line that says older ones were cut goes with the last one
            entries = entries[1:] if cut else entries
            kept = [entry for entry in entries if in_period(entry, before, self.clock())]
            if len(kept) < len(entries):
                self._write_log(place, (LOG_TRIMMED if cut and kept else "") + "".join(kept))
            return len(entries) - len(kept)

    def _forget_audience_place(self, place: str, audience: str) -> int:
        """`forget_audience` for the NPC kept at `place`: how many events went. The consolidation log is written
        again without its backups (`_replace(..., replace_log=True)`), since an earlier consolidation or forget may
        have kept the text there, and the intents are cleared; the same lock and conflict check as a forget."""
        with self._changing(place) as present:
            if not present:
                return 0
            state = self._state(place)
            if state is None:
                return 0
            events, _bad, old_core, _through, fingerprint = state
            mine = {e.id for e in events if e.audience == audience}
            gone = dependents(events, mine) if mine else set()
            removed = [e for e in events if e.id in gone]
            kept = [e for e in events if e.id not in gone]
            stray = cited(old_core) - {e.id for e in events}     # lines resting on what the ledger lost: work too
            rule = self._owner_rule(place)
            if rule is not None and rule.core:
                newest = max((e.world_minute for e in kept), default=0)
                core = plan_consolidation(_npc(place), kept, old_core, rule, now_minute=newest, half_life=1440).core or ""
            else:
                core = without_events(old_core, gone | stray)
            old_log = self._log_text(place)
            if not removed and not stray and core == old_core and not old_log:
                return 0
            entry = f"## {FORGOTTEN_ENTRY}\n\n- 移除事件：{len(removed)} 筆\n- 備份：不留（依玩家要求刪除）\n\n"
            if self._fingerprint(place) != fingerprint:          # compared again, inside the lock, right before replacing
                raise MemoryConflict(CONFLICT)
            self._replace(place, kept, core if core != old_core else None, entry, intents="", before=events,
                          replace_log=True)
            return len(removed)

    def reset_zone(self, zone_id: str) -> None:
        """Clear the memories that live in `zone_id`: every NPC kept under that zone (`zones/<zone_id>/`, the VENDOR
        tier), known to this store's policy or not; others are untouched. A file changed meanwhile raises MemoryConflict
        for that NPC (the NPCs before it are cleared)."""
        self._writable()
        check_zone_id(zone_id)
        for place in self._zone_places(zone_id):             # every group of each NPC, in a shared world
            self._forget(place, None, True, f"區域重置：{zone_id}")
            self._owe(lambda owed, place=place: owed.done(place))      # nothing of it is left to bring back

    # ------------------------------------------------------------------ the world save is the commit point

    def discard_after(self, turn: int, *, half_life: int = 1440, now_minute: int | None = None,
                      zone_minutes: dict[str, int] | None = None) -> int:
        """Bring the memory back to the world save of `turn`: the world save is the commit point, so what a session
        recorded after it (a world save that failed, a process that ended before it, an older save put back) is not
        remembered. For every NPC kept in this store, whatever its policy knows of it, under the NPC's lock: the events of
        a later turn go, and every inference resting on one; the counter is kept past every id they had; the core
        impressions are rebuilt from what is kept by the rules (`plan_rewind`, with `half_life`) and the next
        consolidation of the NPC looks at its whole ledger again; a backup of what went is written to consolidation.md
        first. An NPC with nothing newer is not touched. How many events went. An NPC that could not be brought back is
        refused until it can be (every operation on it tries again first), and MemoryRuleError says how many there are
        once the others are done. A return that cannot list every place of the memory (a directory of it that is a file
        or a link, a listing that fails, one that holds more than a store lists) brings back the places it listed and
        marks the whole store behind: every other place is brought back before it is used again, to the earliest such
        save (`_place`), until a return lists every place; MemoryRuleError says so. A place its listing found unusable (a
        directory a sibling's name differs from only in case, there or above it, which every operation refuses) is put
        behind as one that could not be brought back, without walking to it, so a return costs time linear in what it
        lists. Each place is brought back to the earliest save it was not brought back for. What stays behind is written
        down (`_keep_return`) before this returns, so a store opened later knows it too, however far the save's turns have
        come by then: ReturnNotKept when that cannot be done either, and then no turn may be played. A read-only store writes
        nothing: from then on it shows every NPC as it would be once brought back.

        A known limit, of a store that is closed and is still being read: when whoever holds the save by then records the memory
        of a turn, and that turn's save fails and is brought back here, a read that is under way meanwhile may show that turn's
        memory. It is written nowhere, and the next read is right.

        `now_minute` is the clock of that save (its `elapsed_minutes`) and `zone_minutes` the minute of each of its zones
        (for the memories a zone owns): what the core impressions are rebuilt at (RFC-0002 §2.8). Without them, each
        NPC's are rebuilt at the newest minute it keeps."""
        due_now = self._due(turn, half_life, now_minute, zone_minutes)
        with self._sweep_lock:
            return self._return_to(due_now)

    def _return_to(self, due_now: tuple) -> int:
        turn = due_now[0]
        places, complete = self._places()
        if not complete:                          # readers too must know what the listing missed
            self._owe(lambda owed: owed.unlisted_too(due_now))
        gone, failed, outcome = 0, 0, []
        for place, usable in places:
            due = min([due_now] + [d for d in [self._pending(place)] if d is not None], key=lambda d: d[0])
            try:
                if not usable:                    # refused whenever it is used: it waits, and is never walked to here
                    raise MemoryRuleError("an unusable directory")
                gone += self._discard_place(place, *due)
            except Exception:                     # this NPC waits, refused, until it can be brought back
                outcome.append((place, due))
                failed += 1
            else:
                outcome.append((place, None))

        def settled(owed: Owed) -> Owed:
            if complete:                         # nothing is owed for a place that is not there any more
                return Owed({place: due for place, due in outcome if due is not None})
            behind, reached = owed.behind.copy(), owed.reached.copy()
            for place, due in outcome:
                if due is None:
                    behind.pop(place, None)
                else:
                    behind[place] = due
                reached[place] = len(owed.unlisted)
            return Owed(behind, owed.unlisted, reached)
        self._owe(settled)
        if failed or not complete:
            raise MemoryRuleError((f"the memory kept in {failed} place(s) could not be brought back to the save of turn "
                                   f"{turn}: it is not used until it can be" if failed else
                                   f"some places of the memory could not be listed: each is brought back to the save of "
                                   f"turn {turn} before it is used, or not used until it can be")
                                  + ("; some places could not be listed either" if failed and not complete else ""))
        return gone

    @staticmethod
    def _due(turn, half_life, now_minute, zone_minutes) -> tuple:
        """What `_pending` keeps of a return: (turn, half_life), with the save's clocks when it names any."""
        _check_return(turn, half_life)
        clock = _check_clock(now_minute, zone_minutes)
        return (turn, half_life) if clock == (None, {}) else (turn, half_life, clock)

    def _discard_place(self, place: str, turn: int, half_life: int, clock: tuple | None = None, *, owed: bool = False) -> int:
        """`discard_after` for the NPC (or the group of one) kept at `place`: how many events went. With `owed` it is a return
        that waited: looked at again under the lock, for another thread may have done it by now, and gone on from there; and
        struck out before the lock is let go of."""
        with self._changing(place) as present:
            if owed:
                due = self._pending(place)
                if due is None:
                    return 0
                gone = self._bring_back(place, present, *due)
                self._owe(lambda held: held.done(place))
                return gone
            return self._bring_back(place, present, turn, half_life, clock)

    def _bring_back(self, place: str, present, turn: int, half_life: int, clock: tuple | None = None) -> int:
        """(the lock of `place` held, `present`: whether there is a memory) `_discard_place`."""
        state = self._state(place) if present and not self._is_deleting(place) else None
        if state is None:
            return 0
        events, bad, old_core, _through, fingerprint = state
        plan = plan_rewind(_npc(place), events, old_core, self._owner_rule(place), turn, half_life=half_life,
                           now_minute=_clock_at(clock, place), also=self._of_world_at(place, outside(events, old_core), turn))
        if plan is None:
            return 0
        kept, removed, core = plan
        entry = reset_entry(f"回到存檔：第 {turn} 回合", removed=removed,
                            old_core=old_core if core is not None else "", limit=_entry_limit(place), bad=bad)
        if self._fingerprint(place) != fingerprint:      # compared again, inside the lock, right before replacing
            raise MemoryConflict(CONFLICT)
        self._replace(place, kept, core, entry, before=events)
        self._through.pop(place, None)                   # its next consolidation looks at all of it again
        return len(removed)

    def _owner_rule(self, place: str):
        """The tier rule of the NPC kept at `place` when this store's policy keeps that NPC there (None for a place it
        would not read: another zone's vendor, an NPC its policy does not place there)."""
        npc_id = _npc(place)
        try:
            mine = self._where(npc_id) == place_parts(place)[0]
        except MemoryRuleError:
            return None
        return rule_for(self.policy, npc_id) if mine else None

    # ------------------------------------------------------------------ what a store provides

    def _recallable(self, place: str) -> dict[str, MemoryEvent]:
        return {e.id: e for e in self._ledger(place) if e.recallable}

    def _log_text(self, place: str) -> str:
        raise NotImplementedError

    def events(self, npc_id: str, *, audience: str | None = None) -> list[MemoryEvent]:
        """The NPC's ledger, in the order of the ids (with an audience, the events it may read)."""
        found: dict[str, MemoryEvent] = {}
        for place in self._visible(npc_id, audience):
            for event in self._ledger(place):
                if audience is None or audience_visible(event.audience, audience):
                    found.setdefault(event.id, event)
        return sorted(found.values(), key=lambda e: event_number(e.id))

    def core(self, npc_id: str, *, audience: str | None = None) -> str:
        """The NPC's core impressions as a store hands them out (`consolidation.shown_core`): never believed as kept,
        only as far as the ledger holds them. With `audience` (RFC-0003: "world" or "player:<id>") only the lines resting
        on events that audience may read are shown: a line resting on another player's personal memory is left out, and
        so is every hand-written line (it rests on no event, so no audience may be told it is theirs). In a shared world
        they are the world's group's and that player's, as one."""
        return merged_core([self._shown(place, audience) for place in self._visible(npc_id, audience)])

    def core_parts(self, npc_id: str, audience: str, *, prepared: PreparedConsolidation | None = None) \
            -> tuple[str, str, dict[str, tuple[str, ...]]] | None:
        """(the core impressions of the player's own group, those of the world's, the player's events that stand for a
        world event: `groups.stand_ins`) for one player's request (`consolidation.core_for_request`); None from a store
        that keeps no groups. `prepared` as `recall` takes it."""
        if not self.grouped:
            return None
        if audience == WORLD_AUDIENCE:
            return "", self.core(npc_id, audience=audience), {}
        places = self._visible(npc_id, audience)
        plans = self._plans(places, prepared)
        own, public = [self._planned_core(place, plans, audience) if place in plans else self._shown(place, audience)
                       for place in places]
        return own, public, stand_ins(self._readable(places, audience, plans).values())

    def _planned_core(self, place: str, plans: dict[str, Plan], audience: str) -> str:
        """`_shown` of a memory as its consolidation in `plans` would leave it."""
        plan = plans[place]
        visible = {e.id: e for e in plan.events if audience_visible(e.audience, audience)}
        return shown_core(plan.core or "", {key: e for key, e in visible.items() if e.recallable},
                          set(visible) | self._of_world(place, cited(plan.core or "") - set(visible)), hand=False)

    def log(self, npc_id: str) -> str:
        """The NPC's consolidation log (in a shared world every group's, one after another)."""
        return "".join(self._log_text(place) for place in self._visible(npc_id))


def _own_first(ranked: list[str], events: dict[str, MemoryEvent], query: RecallQuery) \
        -> tuple[list[str], dict[str, tuple[str, ...]]]:
    """(the ids of `ranked` in the order they are considered in, for a request or for a question to the decision model; the
    player's events that stand for a world event: `groups.stand_ins`). A player's own come before the world's (RFC-0003
    §2.3): the world's never take the place of one of theirs."""
    if query.audience in (None, WORLD_AUDIENCE):
        return ranked, {}
    return sorted(ranked, key=lambda key: events[key].audience == WORLD_AUDIENCE), stand_ins(events[key] for key in ranked)


def trim_log(log: str, limit: int | None = None) -> str:
    """consolidation.md within `limit` bytes of UTF-8 (MAX_LOG_BYTES unless given): `log` as it is when it fits, else
    LOG_TRIMMED and the newest whole entries that fit after it (the newest one always). Each entry is measured once and
    the log put together once, so the cost is linear in the size of `log`, however many short entries it holds."""
    limit = MAX_LOG_BYTES if limit is None else limit
    if len(log.encode("utf-8")) <= limit:
        return log
    entries = [part for part in LOG_ENTRY_RE.split(log) if part.startswith("## ")]
    room, start = limit - len(LOG_TRIMMED.encode("utf-8")), len(entries)
    while start > 0:
        size = len(entries[start - 1].encode("utf-8"))
        if start < len(entries) and size > room:
            break
        room -= size
        start -= 1
    return LOG_TRIMMED + "".join(entries[start:])


def _top(events: list[MemoryEvent]) -> int:
    """The highest number among the ids of `events` (0 for none)."""
    return max((event_number(e.id) for e in events), default=0)


class _Made:
    """An Embedding of vectors that were made already: those `keep_vectors` is given."""

    def __init__(self, events: dict[str, MemoryEvent], vectors: dict[str, array]):
        self._of = {events[key].text: vector for key, vector in vectors.items()}

    def embed(self, texts: list[str]) -> list[array]:
        return [self._of[text] for text in texts]


def _cached_vectors(cache, events, keys):
    return {key: vector for key in keys for text, vector in [cache.get(key, ("", None))]
            if vector is not None and events[key].text == text}


def _embedded(cache: dict, events: dict[str, MemoryEvent], keys: list[str], model, dimensions: int,
              budget) -> dict[str, array]:
    """The vectors of the events `keys` (of `events`): from `cache` (id -> (text, vector)) when it holds one made of the
    same text, else made now in batches of EMBED_BATCH, every call asked of `budget` first. The cache holds at most
    MAX_VECTOR_CELLS numbers: the vectors of other events go first, the oldest first (the caller asks for no more than
    fit). Each vector is kept as 8-byte floats. Without a `model`: the ones that are held, and nothing is made."""
    held = _cached_vectors(cache, events, keys)
    missing = [key for key in keys if key not in held]
    if model is None:
        return held
    total = sum(len(vector) for _, vector in cache.values())
    for key in [k for k in cache if k not in held]:
        if total + len(missing) * dimensions <= MAX_VECTOR_CELLS:
            break
        total -= len(cache.pop(key)[1])
    for start in range(0, len(missing), EMBED_BATCH):
        batch = missing[start:start + EMBED_BATCH]
        if budget is not None:
            budget.spend()
        made = model.embed([events[k].text for k in batch])
        if len(made) != len(batch):
            raise ValueError("the embedding returned another number of vectors than texts")
        for key, vector in zip(batch, made):
            if len(vector) != dimensions:
                raise ValueError("the embedding changed size between calls")
            held[key] = vector if isinstance(vector, array) else array("d", vector)
            cache[key] = (events[key].text, held[key])
    return held


def _unsized(caches, model_id, events, keys):
    """Read only: a fresh client may not know the size yet. TurnVectors checks it against the query."""
    pool = {key: entry for stamp, cache in caches if stamp and stamp[0] == model_id for key, entry in cache.items()}
    return _cached_vectors(pool, events, keys)


def _embedded_in(caches: list[tuple[dict, set]], others: list[dict], events: dict[str, MemoryEvent], keys: list[str],
                 model, dimensions: int, budget, mutex) -> dict[str, array]:
    """`_embedded` for a recall that reads several groups of one NPC: `caches` holds each one's cache and the ids of its
    events, `others` the caches of the NPC's groups it does not read. What is missing is made in the same batches,
    whichever group it is of, and kept with its group; the NPC holds MAX_VECTOR_CELLS numbers at most, all its groups
    together (the ones not read here go first). The caches are the store's, shared by every recall under way: they are
    read and changed with `mutex` held, never while the model is asked."""
    wanted = set(keys)
    with mutex:
        pool = {key: held for cache, _ in caches for key, held in cache.items() if key in wanted}
    try:
        return _embedded(pool, events, keys, model, dimensions, budget)
    finally:
        with mutex:
            for cache, ids in caches:
                cache.update({key: held for key, held in pool.items() if key in ids})
            total = sum(len(vector) for cache in [c for c, _ in caches] + others for _, vector in cache.values())
            for cache in others + [c for c, _ in caches]:
                for key in [k for k in cache if k not in wanted]:
                    if total <= MAX_VECTOR_CELLS:
                        break
                    total -= len(cache.pop(key)[1])


def _next_version(version: str | None) -> str:
    """The version after `version`: one write more, or the first of a new mark for a group that has none."""
    found = VERSION_RE.match(version) if version else None
    return f"{found.group(1)} {int(found.group(2)) + 1}" if found else f"{secrets.token_hex(16)} 1"


class InMemoryStore(_StoreLogic):
    """Every NPC's memory in this process only (tests, tools): the same rules as SqliteStore, nothing on disk."""

    durable = False
    _only_shown = False                                  # what `looked_at` gives

    def __init__(self, *, policy: TierPolicy | None = None):
        self.policy = policy
        self._owed = Owed()                              # what is not yet brought back to a save (`discard_after`)
        self._events: dict[str, list[MemoryEvent]] = {}
        self._cores: dict[str, str] = {}
        self._logs: dict[str, str] = {}
        self._next: dict[str, int] = {}                  # by base: the groups of an NPC share its ids
        self._through: dict[str, int] = {}
        self._versions: dict[str, str] = {}
        self._vector_store: dict[str, tuple[tuple, dict[str, list[float]]]] = {}
        self._mutex = threading.RLock()                  # held while a memory is read and changed
        self._start_groups()

    @contextlib.contextmanager
    def looked_at(self):
        """What the store holds now, for somebody who may only look at it (a world that was closed, a preview): another, in which every ledger
        is split and what is owed is settled, and nothing is recorded. This one stays as it is."""
        shown = InMemoryStore(policy=self.policy)
        with self._mutex:
            shown.grouped, shown._owed = self.grouped, self._owed
            shown._events = {place: list(events) for place, events in self._events.items()}
            for name in ("_cores", "_logs", "_next", "_through", "_versions"):
                setattr(shown, name, dict(getattr(self, name)))
        for place, _ in shown._places()[0]:
            with contextlib.suppress(MemoryRuleError):   # (one that cannot be settled is refused when it is looked at)
                shown._ready(place)
        shown._only_shown = True
        yield shown

    def _viewing(self) -> bool:
        return self._only_shown or super()._viewing()

    @contextlib.contextmanager
    def _changing(self, place: str, *, create: bool = False):
        with self._mutex:
            yield True

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        begun = self._begun(event)
        with self._mutex:
            place = self._home(event)
            if self._deleted_since(place, begun):
                raise MemoryRuleError(DELETED)
            base, group = place_parts(place)
            held = self._events.get(place, [])
            self._check_evidence(place, event, {e.id for e in held})
            others = [] if group is None else [self._events.get(p, []) for p in [base, *self._groups(base)]]
            number = max([self._next.get(base, 1), _top(held) + 1] + [_top(events) + 1 for events in others])
            if number > MAX_EVENT_NUMBER:
                raise MemoryRuleError(f"every event id of {event.npc_id} has been given (up to e-{MAX_EVENT_NUMBER}): "
                                      "nothing more is recorded for it")
            stored = replace(event, id=event_id(number))
            self._bump(place)
            self._events.setdefault(place, []).append(stored)
            self._next[base] = number + 1
            return stored

    def _ledger(self, place: str) -> list[MemoryEvent]:
        return list(self._events.get(place, []))

    def _shown(self, place: str, audience: str | None) -> str:
        events = self._events.get(place, [])
        if audience is not None:
            events = [e for e in events if audience_visible(e.audience, audience)]
        core, ids = self._cores.get(place, ""), {e.id for e in events}
        return shown_core(core, {e.id: e for e in events if e.recallable},
                          ids | self._of_world(place, cited(core) - ids), hand=audience is None)

    def _log_text(self, place: str) -> str:
        return self._logs.get(place, "")

    def _write_log(self, place: str, log: str) -> None:
        self._bump(place)
        self._logs[place] = log

    def _clean(self, place: str) -> None:
        """(nothing a write that stopped could leave)"""

    def _held_places(self) -> list[str]:
        return sorted(set(self._events) | set(self._cores))

    def _groups(self, base: str, *, usable: bool = True) -> list[str]:
        return [place for place in self._held_places() if place_parts(place)[0] == base and place != base]

    def _holds_groups(self) -> bool:
        return any(place_parts(place)[1] is not None for place in self._held_places())

    def _holds_ledger(self, base: str) -> bool:
        return base in self._events or base in self._cores

    def _bases(self) -> tuple[list[tuple[str, bool]], bool]:
        return [(base, True) for base in sorted({place_parts(place)[0] for place in self._held_places()})], True

    def _zone_places(self, zone_id: str) -> list[str]:
        prefix = f"{ZONES_DIR}/{zone_id}/"
        if self.grouped:
            for base in {place_parts(p)[0] for p in self._held_places() if p.startswith(prefix)}:
                self._split(base)
        return [p for p in self._held_places() if p.startswith(prefix)]

    def _places(self) -> tuple[list[tuple[str, bool]], bool]:
        if self.grouped:
            for base, _ in self._bases()[0]:
                self._split(base)
        return [(place, True) for place in self._held_places()], True

    def _one_ledger(self, base: str):
        if not self._holds_ledger(base):
            return None
        events, core = self._ledger(base), self._cores.get(base, "")
        if events and all(event.audience is None for event in events):
            return None
        return events, [], bool(core.strip())

    def _clear_base(self, base: str, before: list[MemoryEvent], unowned: list[MemoryEvent]) -> None:
        self._next[base] = max(self._next.get(base, 1), _top(before) + 1)
        for held in (self._events, self._cores, self._logs, self._through, self._vector_store):
            held.pop(base, None)
        if unowned:
            self._events[base] = list(unowned)

    def _erase(self, place: str) -> int:
        with self._mutex:
            count = len(self._events.get(place, []))
            base = place_parts(place)[0]
            self._next[base] = max(self._next.get(base, 1), _top(self._events.get(place, [])) + 1)
            for held in (self._events, self._cores, self._logs, self._through, self._versions, self._vector_store):
                held.pop(place, None)
            self._owed = self._owed.removed(place)
            return count

    def _version(self, place: str) -> str | None:
        return self._versions.get(place)

    def _bump(self, place: str) -> None:
        if place_parts(place)[1] is not None:
            self._versions[place] = _next_version(self._versions.get(place))

    def _keyword(self, place: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        return keyword_scores(wanted, {key: e.text for key, e in events.items()})

    _keyword_of_groups = _keyword                        # the events handed over are the whole corpus either way

    def _vectors(self, places: list[str], version: tuple, events: dict[str, MemoryEvent], keys: list[str], model,
                 budget) -> dict[str, array]:
        caches = []
        with self._mutex:
            if not version[1] and model is None:
                return _unsized((self._vector_store[p] for p in places if p in self._vector_store), version[0], events, keys)
            for place in places:
                held_version, cache = self._vector_store.get(place, (None, {}))
                if held_version != version:              # another model or size: rebuilt, never mixed
                    cache = {}
                self._vector_store[place] = (version, cache)
                caches.append((cache, {e.id for e in self._events.get(place, [])}))
            base = place_parts(places[0])[0]
            others = [cache for place, (_, cache) in self._vector_store.items()
                      if place not in places and place_parts(place)[0] == base]
        return _embedded_in(caches, others, events, keys, model, version[1], budget, self._mutex)

    def _state(self, place: str):
        if place not in self._events and place not in self._cores:
            return None
        events = self._ledger(place)
        fingerprint = self._fingerprint(place)
        return events, [], self._cores.get(place, ""), self._through.get(place, 0), fingerprint

    def _fingerprint(self, place: str):
        return (tuple(e.line() for e in self._events.get(place, [])), self._cores.get(place, ""))

    def _mark_consolidated(self, place: str, newest: int) -> None:
        self._through[place] = max(self._through.get(place, 0), newest)

    def _replace(self, place: str, events: list[MemoryEvent], core: str | None, entry: str, intents=None, *,
                 before: list[MemoryEvent], replace_log: bool = False) -> None:
        base, group = place_parts(place)
        self._next[base] = max(self._next.get(base, 1), _top(before) + 1)        # what goes is never given again
        if group is not None and entry:
            entry = stamped(entry, self.clock())
        self._bump(place)
        self._logs[place] = trim_log(entry if replace_log else self._logs.get(place, "") + entry)
        if core is not None:                             # the core before the ledger, as SqliteStore writes them
            self._cores[place] = core
        self._events[place] = list(events)
        self._vector_store.pop(place, None)


@dataclass
class _Index:
    """What a store knows of one NPC's ledger, built from it: the digest and size of the bytes it was built from, every
    event id the ledger holds and the highest number among them, the recallable events by id (the ones a search may
    return), and the private SQLite database in memory that searches them. `vectors` are the second lane's, by id (with
    the text they were made of), of the model `stamp`."""

    digest: str
    size: int
    ids: set
    top: int
    events: dict
    connection: sqlite3.Connection
    stamp: tuple | None = None
    vectors: dict = field(default_factory=dict)
    terminated: bool = True          # the ledger it was built from is empty or ends with a line feed
    lengths: dict = field(default_factory=lambda: {"tokens": 0, "chars": 0})     # of all its events, per column


class _Known:
    """Whom a store is held by (`root`, with the lease in it) and all it knows as that one. A store that is given to the next holder
    begins another (`SqliteStore._taken_up`), and a look that had begun goes on with the one it began with (`_read_for`): what
    it looks up, or forgets, is never what the next one goes by."""

    def __init__(self, root: SaveRoot, owed: Owed, kept_return: bytes | None):
        self.root = root
        self.owed = owed                          # what is not yet brought back to a save (`discard_after`)
        self.kept_return = kept_return            # what `_keep_return` last wrote, or found; None: that is not known
        self.as_of: tuple | None = None           # read only: the save's turn every NPC is shown as of
        self.dirs: dict[str, str] = {}
        self.whole: set[str] = set()
        self.through: dict[str, int] = {}         # the newest event each consolidation of this store looked at
        self.indexes: dict[str, _Index] = {}
        self.views: dict[str, tuple] = {}


def _of_the_holder(name: str):
    return property(lambda store: getattr(store._known(), name), lambda store, value: setattr(store._known(), name, value),
                    doc=f"`_Known.{name}`, of whom the calling thread looks at the store for, else of whom has it now")


class SqliteStore(_StoreLogic):
    """The memories of a save, one directory per NPC below `<save>/memory/` (see the module docstring). `save_dir` is a
    path (opened, and made when missing) or an open SaveRoot (shared, not closed here). With `read_only` nothing is
    ever written: a path is opened, never made (OSError when it is not there) and every write raises MemoryRuleError.
    A session or a shared world that takes the store up is the one that changes it from then on, for as long as its lease
    lasts (`hold_by`); after that the store only shows what is there. Close the store when done."""

    #: what it is told stays when the process ends: it is changed under a lease (`theseed.session`)
    durable = True
    _fts5: bool | None = None
    _warned = False

    root, _owed, _kept_return, _as_of = map(_of_the_holder, ("root", "owed", "kept_return", "as_of"))
    _dirs, _whole, _through, _indexes, _views = map(_of_the_holder, ("dirs", "whole", "through", "indexes", "views"))

    def __init__(self, save_dir, *, policy: TierPolicy | None = None, read_only: bool = False):
        self.read_only = read_only
        self._owned = not isinstance(save_dir, SaveRoot)
        # as it was given: whoever the store is held by has a handle made of it
        self._base = SaveRoot.open(save_dir, create=not read_only) if self._owned else save_dir
        self.policy = policy
        self._mutex = threading.RLock()           # one thread at a time uses the private indexes
        self._reader = threading.local()
        try:
            self._now = _Known(self._base, *self._read_return(self._base))
        except BaseException:
            if self._owned:
                self._base.close()
            raise
        self._start_groups()

    def _known(self) -> _Known:
        return getattr(self._reader, "known", None) or self._now

    def hold_by(self, lease) -> None:
        """Change the memory under `lease` alone from now on, and take up what became of it meanwhile: what is still owed to a save
        is what the disk says, whoever settled it since, and nothing computed before is believed. MemoryRuleError while another
        still holds it. (Whose the store is is `theseed.memory.leased.belongs`.)"""
        with self._mutex:                         # who holds it is asked and changed in one step: of two at once one is refused
            if self.held_by not in (None, lease):
                raise MemoryRuleError("this memory store is held by another lease: that one is over first")
            self._taken_up(lease)

    def _taken_up(self, lease) -> None:
        root = self._base.leased(lease)
        with lease.using():                       # all of it is known before any of it holds: what cannot be read changes nothing
            before, self._now = self._now, _Known(root, *self._read_return(root))
        self._let_go(before)

    def _let_go(self, known: _Known) -> None:
        """Close the indexes of one whom the store is not held by any more. (A look that is under way makes them again, for itself.)"""
        with self._mutex:
            while known.indexes:
                known.indexes.popitem()[1].connection.close()

    @property
    def held_by(self):
        """The lease the store is held by (`hold_by`), None when it is nobody's, or its holder is over (one that is closing still
        writes what it began)."""
        lease = getattr(self._now.root, "lease", None)
        return lease if lease is not None and lease.ended is None else None

    @property
    def place(self) -> SaveRoot:
        """The save directory, as the store was given it."""
        return self._base

    def _viewing(self) -> bool:
        """Whether the store only shows what is there, and changes nothing by any way: opened so, or no longer its holder's, as far
        as the calling thread goes (`Lease.refusal`)."""
        lease = getattr(self.root, "lease", None)
        return self.read_only or super()._viewing() or lease is not None and lease.refusal() is not None

    @contextlib.contextmanager
    def _read_for(self, lease, using):
        """The block in which the calling thread looks at the store for the holder of `lease`. What it finds undone it finishes inside
        `using()`, a change of that holder's, or not at all: once that one is over, or the store is another's, though it were in
        the middle of the block, nothing is written by it, and it is shown what is there as `looked_at` shows it. It goes on with
        what the store knew as that one's (`_Known`), whoever is given the store meanwhile."""
        before, now = getattr(self._reader, "known", None), self._now
        with super()._read_for(lease, using):
            if getattr(now.root, "lease", None) is not lease:       # another's by now, or nobody's
                now, self._reader.over = _Known(self._base, Owed(), b""), True
            self._reader.known = now
            try:
                yield
            finally:
                self._reader.known = before
                if now is not self._now:
                    self._let_go(now)

    def _unsettled(self, place: str) -> str:
        return place                              # (`_view`)

    @contextlib.contextmanager
    def looked_at(self):
        """The store as somebody who does not hold it may look at it: another, that only reads, so nothing is written by it, not even
        what is owed to a save, whatever becomes of this one and whoever holds it then."""
        if self.read_only:
            yield self
            return
        with SqliteStore(self._base, policy=self.policy, read_only=True) as shown:
            with self._mutex:
                if self._kept_return is None:     # what could not be written down is as this store alone knows it
                    shown._owed, shown._kept_return = self._owed, None
            if self.grouped:
                shown.group_by_audience()
            yield shown

    def _writable(self) -> None:
        if self.read_only:
            raise MemoryRuleError("this memory store is read only: nothing is recorded, consolidated or forgotten")
        if self._viewing():
            lease = getattr(self.root, "lease", None)
            raise MemoryRuleError("this memory store is no longer held by whom it is asked for: "
                                  f"{lease is not None and lease.refusal() or 'another has it'}")

    def _read_return(self, root: SaveRoot) -> tuple[Owed, bytes]:
        """(what a store before this one could not bring back, the bytes that say it), as `root` has them now (`_keep_return`); nothing
        this store knows is changed by it. MemoryRuleError when it is there and cannot be read: some memory may hold turns that
        never happened, and which cannot be told."""
        try:
            if root.look("memory") not in (None, "dir"):
                raise MemoryRuleError("memory must be a directory, not a link or a file")
            data = root.read_bytes(RETURN, limit=MAX_RETURN_BYTES)
        except FileNotFoundError:
            return Owed(), b""
        except OSError as failure:
            raise MemoryRuleError(f"{RETURN} cannot be read ({failure.strerror or type(failure).__name__}): which memories "
                                  "are still to be brought back to a save is not known") from None

        def due_of(value) -> tuple:
            turn, half_life, now_minute, zone_minutes = value
            return self._due(turn, half_life, now_minute, zone_minutes)
        try:
            held = _strict_json(data.decode("utf-8"))
            behind = {place: due_of(due) for place, due in held["behind"].items()}
            unlisted = [due_of(due) for due in held["unlisted"]]
            reached = {place: check_minute(n) for place, n in held["reached"].items()}
        except (ValueError, KeyError, TypeError, AttributeError, RecursionError):
            raise MemoryRuleError(f"{RETURN} is not what a store writes there: which memories are still to be brought back "
                                  "to a save is not known") from None
        return Owed(behind, tuple(unlisted), reached), data

    def _keep_return(self, owed: Owed) -> None:
        def said(due: tuple, place: str | None = None) -> list:
            now_minute, zone_minutes = due[2] if len(due) > 2 and clocks else (None, {})
            if place is not None:                            # the clock it is timed by, not that of every zone of the save, for each
                zone = place.split("/")[1] if place.startswith(f"{ZONES_DIR}/") else None                    # (`_clock_at`)
                zone_minutes = {zone: zone_minutes[zone]} if zone in zone_minutes else {}
            return [due[0], due[1], now_minute, dict(sorted(zone_minutes.items()))]
        if self._viewing():
            return
        with self._mutex:
            data = b""
            for clocks in (True, False):                     # without them, each is rebuilt at the newest minute it keeps: rather
                if not owed.behind and not owed.unlisted or data and len(data) <= MAX_RETURN_BYTES:        # that than not at all
                    break
                data = (json.dumps({"behind": {place: said(due, place) for place, due in sorted(owed.behind.items())},
                                    "unlisted": [said(due) for due in owed.unlisted],
                                    "reached": dict(sorted(owed.reached.items())) if owed.unlisted else {}},
                                   ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")
            if data == self._kept_return:
                return
            self._kept_return = None                         # a write that fails may have been made all the same
            if len(data) > MAX_RETURN_BYTES:                 # it could not be read back, and no store would open here again
                raise ReturnNotKept("which memories are still to be brought back to the save could not be written down "
                                    f"({len(data)} bytes, and it is read back up to {MAX_RETURN_BYTES})")
            try:
                if data:
                    self.root.write_atomic(RETURN, data)
                else:
                    self.root.remove(RETURN)
            except OSError as failure:
                raise ReturnNotKept("which memories are still to be brought back to the save could not be written down "
                                    f"({failure.strerror or type(failure).__name__})") from None
            self._kept_return = data

    # ------------------------------------------------------------------ the directory of one NPC

    def _dir(self, place: str, create: bool) -> str | None:
        """`memory/<place>` once it is known to be that NPC's own directory (made, with its files, when `create`): every
        directory on the way is one (not a link, not a file), and none has a sibling whose name differs only in case
        (some file systems would give the two one directory). What is missing is made under the makers' lock
        (`_walk`), never past what a store lists of a directory."""
        rel = self._dirs.get(place)
        if rel is not None:
            return rel
        rel = self._walk(place, make=False)
        if rel is None and create:
            self._writable()
            self._walk(place, make=False, room=True)             # (where there is none, not even the lock is made)
            with self.root.lock(MAKERS):
                rel = self._walk(place, make=True)
        if rel is not None:
            self._dirs[place] = rel
        return rel

    def _walk(self, place: str, *, make: bool, room: bool = False) -> str | None:
        """`memory/<place>`, each directory on the way listed and checked (`_dir`); a missing one None, or, with `make`
        (the caller holds the makers' lock, memory/.lock, so the listing it is made after stays true), made when the
        directory it goes in holds fewer than MAX_MEMORY_ENTRIES entries, a store's own files not counted (`_places_among`;
        MemoryRuleError otherwise: a store opened later lists every directory of memory/ in full), and not what is left of players
        who were deleted (`_left`). `room`: that is asked, and nothing is made. The NPC's files are made with its directory."""
        parent, made = "memory", False
        base, group = place_parts(place)
        players = f"memory/{base}/{PLAYERS_DIR}" if group not in (None, WORLD_GROUP) else None
        for part in place.split("/"):
            entries = self._groups_listing(parent) if parent == players else self._listing(parent)
            if any(e.name != part and e.name.casefold() == part.casefold() for e in entries):
                raise MemoryRuleError("two ids that differ only in case cannot keep memories apart on every file system")
            found = next((e for e in entries if e.name == part), None)
            if found is None:
                if not make and not room:
                    return None
                places = _places_among(parent, entries)
                if len(places) + 1 > MAX_MEMORY_ENTRIES:
                    limit = MAX_GROUP_ENTRIES if parent == players else MAX_MEMORY_ENTRIES
                    if len(places) + 1 > limit or \
                            sum(not self._left(f"{parent}/{e.name}") for e in places) + 1 > MAX_MEMORY_ENTRIES:
                        raise MemoryRuleError(_FULL.format(where=parent, limit=limit))
                if not make:
                    return None
                try:
                    self.root.mkdir(f"{parent}/{part}")
                    made = True
                except FileExistsError:                  # made meanwhile by something that takes no lock
                    if self.root.kind(f"{parent}/{part}") != "dir":
                        raise MemoryRuleError("an NPC's memory directory is a directory, not a link or a file") from None
            elif found.kind != "dir":
                raise MemoryRuleError("an NPC's memory directory is a directory, not a link or a file")
            parent = f"{parent}/{part}"
        if made:
            for name in NPC_FILES:
                self.root.append(f"{parent}/{name}", b"")       # empty and 0600
        return parent

    def _zone_places(self, zone_id: str) -> list[str]:
        """The places of the NPCs a zone keeps memory for: the directories below `memory/zones/<zone_id>/` named by an
        NPC id (anything else there is no NPC's memory, and is left as it is), and the groups in them."""
        out = []
        for entry in self._listing(f"memory/{ZONES_DIR}/{zone_id}"):
            if entry.kind == "dir" and _is_npc_id(entry.name):
                base = f"{ZONES_DIR}/{zone_id}/{entry.name}"
                if self.grouped:
                    self._split(base)
                out += [base, *self._groups(base)]
        return out

    # ------------------------------------------------------------------ the groups of one NPC (a shared world)

    def import_memory(self, npc_id: str, audience: str, events: list[MemoryEvent], *, log: str = "",
                      half_life: int = 1440) -> None:
        """Make `events` (each with its id, all of `audience`) everything the store remembers of the NPC, in the group of
        that audience: what a single-player save remembers, taken into a shared world (RFC-0003 §2.8). The core
        impressions are rebuilt from them by the rules, the next id follows them, and `log` (the save's consolidation
        log) becomes the group's, its entries dated now when they do not say when they were written. Whatever the NPC's
        directory held before (an import that stopped part way) goes first."""
        self._writable()
        self.grouped = True
        base = self._where(npc_id)
        for place in self._groups(base):
            self._erase(place)
        with self._changing(base) as present:
            if present:
                self._clear_base(base, [], [])
        self._whole.add(base)
        place = f"{base}/{group_of(audience)}"
        with self._changing(place, create=True) as rel:
            self._replace(place, events, self._rules_core(place, events, half_life), "", before=events)
            if log.strip():
                self._finish(rel)             # the log is one of the files of the pending change
                entries = [part if not part.startswith("## ") or written_at(part) is not None
                           else stamped(part, self.clock()) for part in LOG_ENTRY_RE.split(log)]
                self._write_log(place, trim_log("".join(entries)))
        with self.root.lock(f"memory/{base}/{IDS_LOCK}"):      # the next id follows the ledger, whatever was here before
            self.root.remove(f"memory/{base}/{COUNTER}")

    def _groups(self, base: str, *, usable: bool = True, checked: bool = False) -> list[str]:
        """The groups the NPC kept at `base` has on disk: the world's, then the players', without what is left of one that
        was deleted (`_left`). Without `usable`, also what has the name of one and is no directory (every operation on it
        refuses it)."""
        rel = f"memory/{base}"
        world = self.root.kind(f"{rel}/{WORLD_GROUP}")
        out = [f"{base}/{WORLD_GROUP}"] if world == "dir" or (world is not None and not usable) else []
        if self.root.kind(f"{rel}/{PLAYERS_DIR}") == "dir":
            entries = self._groups_listing(f"{rel}/{PLAYERS_DIR}")
            # _bases checked the path to this NPC. Check the last two steps as _walk would.
            if checked:
                parents = [e.name for e in self._listing(rel) if e.name.casefold() == PLAYERS_DIR]
                checked = parents == [PLAYERS_DIR]
            folded = Counter(e.name.casefold() for e in entries) if checked else None
            for entry in entries:
                if not PLAYER_DIR_RE.match(entry.name) or not (entry.kind == "dir" or not usable):
                    continue
                place = f"{base}/{PLAYERS_DIR}/{entry.name}"
                if entry.kind == "dir" and self._left(f"memory/{place}"):
                    continue
                if entry.kind == "dir" and folded is not None and folded[entry.name.casefold()] == 1:
                    self._dirs.setdefault(place, f"memory/{place}")
                out.append(place)
        return out

    def _groups_listing(self, rel: str):
        """The entries of the directory `rel` of an NPC's players: more than of any other, for where the directories of
        deleted ones stay they are among them (on any backend: a save is brought from one system to another)."""
        return self._listing(rel, MAX_GROUP_ENTRIES)

    def _left(self, rel: str) -> bool:
        """Whether the directory `rel` of a player's group is what a deletion left where it takes none away (`_take_away`):
        no memory, and nobody's place."""
        return self.root.kind(rel) == "dir" and self._bare(rel)

    def _sweep_left(self, base: str) -> None:
        """Take away what is left of deleted players of the NPC at `base`, where that can be done: left by an earlier
        version, by a deletion that stopped, or by another system. What stays is passed over as before."""
        rel = f"memory/{base}/{PLAYERS_DIR}"
        if self.root.backend != "posix" or self._viewing() or self.root.kind(rel) != "dir":
            return
        for entry in self._groups_listing(rel):
            if entry.kind == "dir" and PLAYER_DIR_RE.match(entry.name) and self._left(f"{rel}/{entry.name}"):
                with contextlib.suppress(OSError, MemoryRuleError), self._changing(f"{base}/{PLAYERS_DIR}/{entry.name}"):
                    pass                              # (its lock given, a directory that holds nothing else goes)

    def _holds_groups(self) -> bool:
        """Whether any NPC of the save has a group (a shared world's memory, whatever this store was opened as)."""
        return any(self.root.kind(f"memory/{base}/{name}") == "dir" for base, _ in self._bases()[0]
                   for name in (WORLD_GROUP, PLAYERS_DIR))

    def _holds_ledger(self, base: str) -> bool:
        return self.root.kind(f"memory/{base}/{LEDGER}") == "file"

    def _places(self) -> tuple[list[tuple[str, bool]], bool]:
        """The places of the memory (`_bases`): in a shared world the groups of every NPC, each NPC's one ledger of an
        earlier version split first. An NPC that could not be split, or whose groups could not be listed (or past
        MAX_GROUP_ENTRIES of them in all), makes the listing incomplete."""
        if not self.grouped:
            return self._bases()
        out, complete = [], True
        for places, listed in self._place_batches():
            if not listed or len(out) + len(places) > MAX_GROUP_ENTRIES:
                complete = False
            else:
                out.extend(places)
        return out, complete

    def _place_batches(self):
        """One NPC at a time: expiring logs needs no list of the whole world's groups."""
        bases, complete = self._bases()
        for base, usable in bases:
            try:
                if not usable:
                    raise MemoryRuleError("an unusable directory")
                self._split(base)
                self._sweep_left(base)
                if self.root.look(f"memory/{base}/{PLAYERS_DIR}") not in (None, "dir"):
                    complete = False
                groups = ([base] if self._holds_ledger(base) else []) + self._groups(base, usable=False, checked=True)
                batch = [(place, self.root.look(f"memory/{place}") == "dir") for place in groups]
            except Exception:
                complete = False
                continue
            yield batch, True
        if not complete:
            yield [], False

    def _own_files(self, rel: str) -> list[str]:
        """The names in an NPC's own directory that hold, or may hold, memory of every audience: the files of its one
        ledger, an index of an earlier version, and what a write that stopped left."""
        return [entry.name for entry in self._listing(rel) if entry.name in NPC_FILES
                or entry.name.startswith((TEMP_PREFIX, OLD_INDEX))]

    def _one_ledger(self, base: str):
        """(events, lines that are no events, whether it had core impressions) of the one ledger an earlier version kept
        at `base`; None when there is none to split, or it holds events without an audience alone (a single-player
        save's memory)."""
        rel = self._dir(base, create=False)
        if rel is None or not self._own_files(rel):
            return None
        events, bad = parse_ledger(_npc(base), self._read(rel, LEDGER, MAX_LEDGER_BYTES))
        if events and not bad and all(event.audience is None for event in events):
            return None
        return events, bad, bool(self._read(rel, CORE, MAX_CORE_BYTES).strip())

    def _clear_base(self, base: str, before: list[MemoryEvent], unowned: list[MemoryEvent]) -> None:
        """Take the memory of every audience out of the NPC's own directory, once its groups hold it (its lock held):
        the counter kept past every id first, then the files, the ledger last (what is there is split again until it
        goes), or replaced by its events without an audience."""
        rel = self._dir(base, create=False)
        with self.root.lock(f"{rel}/{IDS_LOCK}"):        # a counter being written has a temporary file there too
            top, counter = max(_top(before), self._top_of_all(base)), self._counter(rel)
            if counter is None or counter <= top:
                self.root.write_atomic(f"{rel}/{COUNTER}", f"{top + 1}\n".encode("ascii"))
            for name in self._own_files(rel):
                if name != LEDGER:
                    self.root.remove(f"{rel}/{name}")
            if unowned:
                self.root.write_atomic(f"{rel}/{LEDGER}", "".join(e.line() for e in unowned).encode("utf-8"))
            else:
                self.root.remove(f"{rel}/{LEDGER}")
        with self._mutex:
            self._discard(base)

    def _erase(self, place: str) -> int:
        """Remove every file of the group at `place`, its lock held, then the directory itself, which is named after the
        player (`_take_away`); how many events its ledger held."""
        with self._changing(place, going=True) as rel:
            if rel is None:
                if place in self._owed.reached or place in self._owed.behind:
                    self._owe(lambda owed: owed.removed(place))
                return 0
            try:
                events = parse_ledger(_npc(place), self._read(rel, LEDGER, MAX_LEDGER_BYTES))[0]
            except (OSError, MemoryRuleError):           # a ledger that cannot be read goes all the same
                events = []
            self._hold_ids(rel, events)
            for entry in self._listing(rel):
                if entry.name != LOCK:
                    self.root.remove(f"{rel}/{entry.name}")
            with self._mutex:
                self._discard(place)
                for held in (self._through, self._views):
                    held.pop(place, None)
            self._owe(lambda owed: owed.removed(place))
            self._take_away(place, rel)
            return len(events)

    def _take_away(self, place: str, rel: str) -> None:
        """Remove the directory `rel` of the group at `place`, which holds nothing but its lock file (the lock held): the
        file, then the directory, under the makers' lock like every directory of memory/ that is made. Whoever waits for
        that lock is told its file is gone (`SaveRoot.lock`) and looks for the group again (`_changing`). It stays, empty,
        where a file that is open cannot be taken away for certain (any backend but posix), or when something else was
        put into it meanwhile: it holds nothing of the player's then, is no group (`_left`), and is used again when they
        come back, or goes once the save is opened where it can (`_sweep_left`)."""
        self._dirs.pop(place, None)
        if self.root.backend != "posix":
            return
        with contextlib.suppress(OSError), self.root.lock(MAKERS):
            self.root.remove(f"{rel}/{LOCK}")
            self.root.rmdir(rel)

    def _bare(self, rel: str) -> bool:
        """Whether the directory `rel` of a group holds nothing but its lock file: what a deletion leaves where it cannot
        take the directory away, or what locking a group makes when it was deleted a moment before."""
        return self.root.kind(f"{rel}/{LEDGER}") is None and all(entry.name == LOCK for entry in self._listing(rel))

    def _take_back(self, place: str, rel: str) -> None:
        """Remove the group at `place` (its lock held) when it was made for a write that was then refused: it was never
        written, and its files are empty."""
        if self._version(place) is not None or any(self._read(rel, name, MAX_LEDGER_BYTES) for name in NPC_FILES):
            return
        for name in NPC_FILES:
            self.root.remove(f"{rel}/{name}")
        if self._bare(rel):
            self._take_away(place, rel)

    def _clean(self, place: str) -> None:
        """Remove what a write that stopped left in the group (its lock held: nothing is being written there)."""
        rel = self._dir(place, create=False)
        for entry in self._listing(rel):
            if entry.name.startswith(TEMP_PREFIX):
                self.root.remove(f"{rel}/{entry.name}")

    def _write_log(self, place: str, log: str) -> None:
        rel = self._dir(place, create=False)
        self._bump(rel)
        self.root.write_atomic(f"{rel}/{LOG}", log.encode("utf-8"))

    def _version(self, place: str) -> str | None:
        """The version of the group at `place` (None for a base, and for a group that was never written)."""
        rel = self._dir(place, create=False)
        if rel is None or place_parts(place)[1] is None:
            return None
        try:
            found = VERSION_RE.match(self.root.read_bytes(f"{rel}/{VERSION}", limit=64).decode("ascii", "replace"))
        except FileNotFoundError:
            return None
        return f"{found.group(1)} {found.group(2)}" if found else None

    def _bump(self, rel: str) -> None:
        """Give the group in the directory `rel` its next version, before anything of it is written (its lock held): a
        result computed from what it held before is then never written over it, wherever this write stops."""
        place = rel[len("memory/"):]
        if place_parts(place)[1] is not None:
            self.root.write_atomic(f"{rel}/{VERSION}", f"{_next_version(self._version(place))}\n".encode("ascii"))

    @contextlib.contextmanager
    def _ids(self, rel: str):
        """The directory whose counter gives the ids of the memory in `rel`, held for changing it: its own in a
        single-player save. In a shared world even an event without an audience uses the NPC's shared counter lock,
        always the last lock taken."""
        base, group = place_parts(rel[len("memory/"):])
        if group is None and not self.grouped:
            yield rel
            return
        with self.root.lock(f"memory/{base}/{IDS_LOCK}"):
            yield f"memory/{base}"

    def _top_of_all(self, base: str) -> int:
        """The highest number among the ids every ledger of the NPC holds (its counter is gone, or holds no number)."""
        return max((_top(parse_ledger(_npc(base), self._read(f"memory/{place}", LEDGER, MAX_LEDGER_BYTES))[0])
                    for place in [base, *self._groups(base)]), default=0)

    # ------------------------------------------------------------------ every place of the memory

    def _bases(self) -> tuple[list[tuple[str, bool]], bool]:
        """(place, usable) of every NPC whose memory the save keeps that could be listed (the directories of memory/
        named by an NPC id, and those of every zone below memory/zones/ named by a zone id), and whether every place
        could be: a directory of the memory that is not one (a file, a link), that cannot be listed (any OSError), that
        holds more entries than a store lists (nothing in it is read either, `_listing`), or one past MAX_RETURN_ENTRIES
        entries listed in all makes the listing incomplete, and the return brings back what it holds when it is used
        (`discard_after`). Nothing here raises for a listing. Each directory is listed once, and the listing that found
        a place is the one its directory is checked by (a directory, no sibling whose name differs only in case, the
        same for every directory above it, as `_walk` checks them): a usable place is known from then on (`_dir`), and
        an unusable one is refused when it is used, as `_walk` would refuse it, so a return never walks to it and costs
        time linear in what it lists."""
        room, complete = MAX_RETURN_ENTRIES, True

        def listed(rel: str):
            nonlocal room, complete
            try:
                entries, places = self._listed(rel, min(MAX_MEMORY_ENTRIES, room))
            except (MemoryRuleError, OSError):
                complete = False
                return []
            room -= places
            return entries

        def named(entries, is_id) -> list[tuple[str, bool]]:
            """(name, checked) of the directories of `entries` named by an id: checked when no sibling's name differs
            from it only in case."""
            nonlocal complete
            if any(entry.kind != "dir" and is_id(entry.name) for entry in entries):
                complete = False
            folded = Counter(entry.name.casefold() for entry in entries)
            return [(entry.name, folded[entry.name.casefold()] == 1) for entry in entries
                    if entry.kind == "dir" and is_id(entry.name)]

        places: list[tuple[str, bool]] = []
        top = listed("memory")
        for name, checked in named(top, _is_npc_id):
            places.append((name, checked))
            if checked:
                self._dirs.setdefault(name, f"memory/{name}")
        zones_checked = [checked for name, checked in named(top, lambda n: n == ZONES_DIR)] == [True]
        for zone, zone_checked in named(listed(f"memory/{ZONES_DIR}"), _is_zone_id):
            for name, checked in named(listed(f"memory/{ZONES_DIR}/{zone}"), _is_npc_id):
                place = f"{ZONES_DIR}/{zone}/{name}"
                usable = zones_checked and zone_checked and checked
                places.append((place, usable))
                if usable:
                    self._dirs.setdefault(place, f"memory/{place}")
        return places, complete

    def discard_after(self, turn: int, *, half_life: int = 1440, now_minute: int | None = None,
                      zone_minutes: dict[str, int] | None = None) -> int:
        """See `_StoreLogic.discard_after`. A read-only store writes nothing: from then on it shows every NPC (its
        ledger, its index, its core impressions) as `discard_after` would leave it, computed in memory; 0."""
        if not self.read_only:
            self._writable()
            return super().discard_after(turn, half_life=half_life, now_minute=now_minute, zone_minutes=zone_minutes)
        due = self._due(turn, half_life, now_minute, zone_minutes)
        with self._mutex:
            self._as_of, self._views = due, {}
            for place in list(self._indexes):                # built from what the files say: built again
                self._discard(place)
        return 0

    def _shown_as_of(self, place: str) -> tuple | None:
        """(read only) The save the memory at `place` is shown as of: the one this store was brought back to, or an earlier
        one a store before it could not bring the place back to. Once its holder is over, what is still owed is what the disk
        says now, for whoever has the save since may have settled it, or owe more; only what could not be written there is as this
        store knows it."""
        if not self._viewing():
            return None
        with self._mutex:
            owed = self._owed if self._kept_return is None else self._read_return(self._base)[0]
        return min((due for due in (self._as_of, owed.due(place)) if due is not None), key=lambda due: due[0], default=None)

    def _pending(self, place: str) -> tuple | None:
        return None if self._viewing() else super()._pending(place)         # shown as it would be, and never written

    def _view(self, rel: str) -> tuple[bytes, bytes]:
        """(the ledger, the core) of the NPC directory `rel` as the store shows them: the files as they are, or, once a
        read-only store was brought back to a save (`discard_after`), as `plan_rewind` makes them (kept by the digest of
        what the files say). The files and what is owed are of one moment: what was owed before they were read is owed still once
        they were, else they are read again, for whoever holds the save may settle it in between, and files read before that, by
        what is owed after it, would show what never happened. (Nothing is recorded in a place before what it owes is struck out,
        so while it is owed the files hold nothing newer than that return knows of.) MemoryRuleError when it changed each of
        VIEW_TRIES times: what cannot be told is not shown, and may be asked again."""
        place = rel[len("memory/"):]
        as_of = self._shown_as_of(place)
        for _ in range(VIEW_TRIES):
            ledger, core = self._read(rel, LEDGER, MAX_LEDGER_BYTES), self._read(rel, CORE, MAX_CORE_BYTES)
            before, as_of = as_of, self._shown_as_of(place)
            if as_of == before:
                break
        else:
            raise MemoryRuleError(f"the memory of {_npc(place)} was brought back to a save each time it was read: what it holds is not "
                                  "known just now, ask again")
        if as_of is None:
            return ledger, core
        turn, half_life, clock = (*as_of, None)[:3]
        rule = self._owner_rule(place)
        key = (hashlib.sha256(ledger).hexdigest(), hashlib.sha256(core).hexdigest(), rule, repr(as_of))
        with self._mutex:
            held = self._views.get(place)
            if held is not None and held[0] == key:
                return held[1]
            events, _bad = parse_ledger(_npc(place), ledger)
            old_core = core.decode("utf-8", "replace")
            plan = plan_rewind(_npc(place), events, old_core, rule, turn, half_life=half_life,
                               now_minute=_clock_at(clock, place), also=self._of_world_at(place, outside(events, old_core), turn))
            if plan is not None:
                kept, _removed, new_core = plan
                ledger = "".join(e.line() for e in kept).encode("utf-8")
                core = new_core.encode("utf-8") if new_core is not None else core
            self._views[place] = (key, (ledger, core))
            return ledger, core

    def _listing(self, rel: str, limit: int | None = None):
        """The entries of a directory of memory/, at most `limit` of them beside a store's own files (`listed_places`;
        MAX_MEMORY_ENTRIES unless given; MemoryRuleError past that: the listing stops there, nothing more of it is read)."""
        return self._listed(rel, MAX_MEMORY_ENTRIES if limit is None else limit)[0]

    def _listed(self, rel: str, limit: int) -> tuple[list, int]:
        """`listed_places`, as a rule of the memory."""
        try:
            return listed_places(self.root, rel, limit)
        except BudgetSpent:
            raise MemoryRuleError(f"{rel} holds more than {limit} entries: it is not read") from None

    @contextlib.contextmanager
    def _changing(self, place: str, *, create: bool = False, going: bool = False):
        """The NPC's lock held while the block changes its files; yields its directory (None when it has none and
        `create` is not set: nothing is made, and nothing is locked). A change that stopped before all of its files were
        written is finished first (`_finish`), unless all of the memory is `going` anyway. A group whose directory was taken away (a player's
        deletion) while its lock was waited for, or that holds nothing but the lock file, is none: it is looked for, or
        made, again from the start."""
        group = place_parts(place)[1] is not None
        for _ in range(LOCK_TRIES):
            rel = self._dir(place, create=create)
            if rel is None:
                yield None
                return
            with contextlib.ExitStack() as held:
                try:
                    held.enter_context(self.root.lock(f"{rel}/{LOCK}"))
                except FileNotFoundError:                    # it was taken away while it was opened or waited for
                    self._dirs.pop(place, None)
                    continue
                if group and self._bare(rel):
                    self._take_away(place, rel)
                    if self.root.backend == "posix":
                        continue
                    if not create:
                        yield None
                        return
                if not going:
                    self._finish(rel)
                yield rel
                return
        raise TimeoutError(errno.ETIMEDOUT, "a group of the memory was taken away each time its lock was given")

    def _read(self, rel: str, name: str, limit: int) -> bytes:
        """The file `name` of the memory in `rel` (nothing when there is none), as a change that was made and is not all
        written yet has it (`_changed`)."""
        changed = self._changed(rel)
        if changed is not None and name in changed:
            return changed[name]
        return self._read_file(rel, name, limit)

    def _read_file(self, rel: str, name: str, limit: int) -> bytes:
        try:
            return self.root.read_bytes(f"{rel}/{name}", limit=limit)
        except FileNotFoundError:
            return b""

    def _changed(self, rel: str) -> dict[str, bytes] | None:
        """The files of a change of the memory in `rel` that was made and is not all written yet (`_replace`), by name; None
        when there is none, or something else wrote one of them since: then it is over. MemoryRuleError for one no store wrote:
        a file it holds more of than is read back (`_most`) would stop the memory for good once it was written."""
        try:
            data = self.root.read_bytes(f"{rel}/{CHANGE}", limit=MAX_CHANGE_BYTES)
        except FileNotFoundError:
            return None
        head, _, body = data.partition(b"\n")
        try:
            files, at = {}, 0
            if len(head) > MAX_CHANGE_HEAD:
                raise ValueError
            for name, size, before in _strict_json(head.decode("ascii")):
                if name not in NPC_FILES or name in files or isinstance(size, bool) or not isinstance(size, int) \
                        or not 0 <= size <= _most(name) or not isinstance(before, str) or not DIGEST_RE.match(before):
                    raise ValueError
                files[name] = body[at:at + size], before
                at += size
            if at != len(body):
                raise ValueError
        except (ValueError, TypeError, RecursionError):
            raise MemoryRuleError(f"{CHANGE} of {_npc(rel[len('memory/'):])} is not what a store writes there") from None
        for name, (new, before) in files.items():
            now = hashlib.sha256(self._read_file(rel, name, MAX_LEDGER_BYTES)).hexdigest()
            if now not in (before, hashlib.sha256(new).hexdigest()):
                return None
        return {name: new for name, (new, _) in files.items()}

    def _finish(self, rel: str) -> None:
        """(the lock of the memory in `rel` held) Write each file of a change that was made (`_changed`), then take its
        record away."""
        if self.root.kind(f"{rel}/{CHANGE}") is None:
            return
        for name, data in (self._changed(rel) or {}).items():
            if self._read_file(rel, name, MAX_LEDGER_BYTES) != data:
                self.root.write_atomic(f"{rel}/{name}", data)
        self.root.remove(f"{rel}/{CHANGE}")

    def _as_shown(self, rel: str, name: str) -> bytes:
        """The ledger or the core (`name`) of the memory in `rel`: as it lies there for its holder, who has settled what it owed, and whom
        nobody writes beside; `_view` for anybody else, and for one who was the holder when the file was opened and is not any more."""
        if not self._viewing():
            data = self._read(rel, name, _most(name))
            if not self._viewing():
                return data
        return self._view(rel)[(LEDGER, CORE).index(name)]

    def _ledger_bytes(self, rel: str) -> bytes:
        return self._as_shown(rel, LEDGER)

    # ------------------------------------------------------------------ the index: private, in memory, from the ledger

    @classmethod
    def fts5_available(cls) -> bool:
        if cls._fts5 is None:
            probe = sqlite3.connect(":memory:")
            try:
                probe.execute("create virtual table t using fts5(x)")
                cls._fts5 = True
            except sqlite3.DatabaseError:
                cls._fts5 = False
            finally:
                probe.close()
        return cls._fts5

    def _backend(self) -> str:
        if self.fts5_available():
            return "fts5"
        if not SqliteStore._warned:
            SqliteStore._warned = True
            warnings.warn("this SQLite has no FTS5: NPC memory is searched with LIKE (slower, same ranking)",
                          RuntimeWarning, stacklevel=3)
        return "like"

    def _index(self, place: str, rel: str) -> _Index:
        """The NPC's index, as of its ledger now: the one held when the ledger is what it was built from, that one with
        the new lines added when the ledger only grew, else one built again from nothing."""
        with self._mutex:
            return self._current(place, rel)

    def _current(self, place: str, rel: str) -> _Index:
        data = self._ledger_bytes(rel)
        digest = hashlib.sha256(data).hexdigest()
        held = self._indexes.get(place)
        if held is not None:
            self._indexes[place] = self._indexes.pop(place)          # the one used last, last
            if held.digest == digest:
                return held
        if (held is not None and held.size < len(data) and (held.size == 0 or data[held.size - 1:held.size] == b"\n")
                and hashlib.sha256(data[:held.size]).hexdigest() == held.digest):
            try:
                self._grow(place, held, data[held.size:])
            except BaseException:               # an update that failed: the index is not kept, the next one is built
                self._discard(place)
                raise
            held.digest, held.size, held.terminated = digest, len(data), data.endswith(b"\n")
            return held
        self._discard(place)
        index = self._build(place, rel, data, digest)
        self._indexes[place] = index
        while len(self._indexes) > MAX_INDEXES:
            self._discard(next(iter(self._indexes)))
        return index

    def _discard(self, place: str) -> None:
        """Close and forget the NPC's index (the next search builds it from the ledger)."""
        held = self._indexes.pop(place, None)
        if held is not None:
            held.connection.close()

    def _build(self, place: str, rel: str, data: bytes, digest: str) -> _Index:
        connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        try:
            connection.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, tokens TEXT NOT "
                               "NULL, chars TEXT NOT NULL)")
            if self._backend() == "fts5":
                connection.execute("CREATE VIRTUAL TABLE events_fts USING fts5(tokens, tokenize = 'unicode61 "
                                   "remove_diacritics 0')")
                connection.execute("CREATE VIRTUAL TABLE events_chars USING fts5(chars, tokenize = 'unicode61 "
                                   "remove_diacritics 0')")
            index = _Index(digest, 0, set(), 0, {}, connection)
            self._grow(place, index, data)
        except BaseException:                       # no index, and no connection left open
            connection.close()
            raise
        index.size, index.terminated = len(data), not data or data.endswith(b"\n")
        return index

    def _grow(self, place: str, index: _Index, data: bytes) -> None:
        """Add the events of `data` (lines of the ledger) to `index`: those of this NPC, each id once (a line repeating an
        id the ledger already holds is not an event of it); the recallable ones are searchable. The index takes them only
        once the SQL transaction that adds their rows has committed: an update that fails part way raises and leaves the
        index as it was (its rows rolled back, its events, ids and highest number untouched)."""
        events, _bad = parse_ledger(_npc(place), data)
        backend = self._backend()
        ids, top, searchable, lengths = set(), index.top, {}, Counter()
        for event in events:
            if event.id in index.ids or event.id in ids:
                continue
            ids.add(event.id)
            top = max(top, event_number(event.id))
            if event.recallable:
                searchable[event.id] = event
        connection = index.connection
        connection.execute("BEGIN")
        try:
            for event in searchable.values():
                words, letters = tokens(event.text), unigrams(event.text)
                lengths.update(tokens=len(words), chars=len(letters))
                seq, text, chars = event_number(event.id), " ".join(words), " ".join(letters)
                connection.execute("INSERT INTO events (seq, id, tokens, chars) VALUES (?, ?, ?, ?)",
                                   (seq, event.id, text, chars))
                if backend == "fts5":
                    connection.execute("INSERT INTO events_fts (rowid, tokens) VALUES (?, ?)", (seq, text))
                    connection.execute("INSERT INTO events_chars (rowid, chars) VALUES (?, ?)", (seq, chars))
            connection.execute("COMMIT")
        except BaseException:
            with contextlib.suppress(sqlite3.Error):     # a rollback that fails too: the caller discards the index
                connection.execute("ROLLBACK")
            raise
        # published once the rows are committed, never before, and as new ones: a recall reads the ones it was handed
        # after it let go of the mutex, while another thread's grows the index
        index.ids = index.ids | ids
        index.top = top
        index.events = {**index.events, **searchable}
        for column, length in lengths.items():
            index.lengths[column] += length

    def _counter(self, rel: str) -> int | None:
        """The number the NPC's counter says the next id has; None when there is no counter (a save of an earlier
        version) or it holds no such number (COUNTER_RE: one to 1,000,000,000, the last meaning every id was given):
        then the ledger alone decides. A counter that is there but cannot be read (a link, a directory, a read error)
        raises MemoryRuleError: the number it holds may be past every id of the ledger, so nothing is given or removed
        until it can be read."""
        try:
            data = self.root.read_bytes(f"{rel}/{COUNTER}", limit=32)
        except FileNotFoundError:
            return None
        except OSError as failure:
            if failure.errno == errno.EFBIG:             # longer than any number it may hold: it holds none
                return None
            raise MemoryRuleError(f"the id counter of {_npc(rel[len('memory/'):])} cannot be read "
                                  f"({failure.strerror or type(failure).__name__}): nothing is changed until it can be") \
                from None
        try:
            found = COUNTER_RE.match(data.decode("ascii"))
        except UnicodeDecodeError:
            found = None
        return int(found.group(1)) if found else None

    def _hold_ids(self, rel: str, before: list[MemoryEvent]) -> None:
        """Before a change removes events (the caller holds the lock of the memory in `rel`): the counter made one past
        every id of `before`, the validated ledger as it is before the change, and written, unless it says so already. An
        id that is removed is then never given again, by this store or one opened later, whatever the ledger becomes."""
        top = _top(before)
        with self._ids(rel) as counted:
            counter = self._counter(counted)
            if counter is None and (self.grouped or counted != rel):
                top = max(top, self._top_of_all(counted[len("memory/"):]))
            if counter is None or counter <= top:
                self.root.write_atomic(f"{counted}/{COUNTER}", f"{top + 1}\n".encode("ascii"))

    def _held(self, place: str, events: dict) -> _Index | None:
        """The index whose events `events` are (what `_recallable` just handed out), or the NPC's index as of now."""
        held = self._indexes.get(place)
        if held is not None and held.events is events:
            return held
        rel = self._dir(place, create=False)
        return self._index(place, rel) if rel is not None else None

    def rebuild_index(self, npc_id: str) -> int:
        """Build the NPC's index again from events.jsonl; how many recallable events it holds."""
        place = self._place(npc_id)
        rel = self._dir(place, create=False)
        if rel is None:
            return 0
        with self._mutex:
            self._discard(place)
            return len(self._index(place, rel).events)          # a single-player save's: a group's is never kept by hand

    # ------------------------------------------------------------------ what _StoreLogic asks for

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        self._writable()
        begun = self._begun(event)
        place = self._home(event)
        with self._changing(place, create=True) as rel:
            if self._deleted_since(place, begun):            # while the lock was waited for, or before it was asked for
                self._take_back(place, rel)
                raise MemoryRuleError(DELETED)
            index = self._index(place, rel)                  # the ledger as it is now, read under the lock
            self._check_evidence(place, event, index.ids)
            with self._ids(rel) as counted:
                counter = self._counter(counted)
                if counter is None and (self.grouped or counted != rel):
                    counter = self._top_of_all(counted[len("memory/"):]) + 1
                number = max(counter or 1, index.top + 1)
                if number > MAX_EVENT_NUMBER:
                    raise MemoryRuleError(f"every event id of {event.npc_id} has been given (up to e-{MAX_EVENT_NUMBER}): "
                                          "nothing more is recorded for it")
                stored = replace(event, id=event_id(number))
                line = stored.line().encode("utf-8")
                if not index.terminated:                     # a last line without its line feed: it gets one first
                    line = b"\n" + line
                if index.size + len(line) > MAX_LEDGER_BYTES:    # it is read back up to that: refused before appending
                    raise MemoryRuleError(f"the ledger of {event.npc_id} is full ({MAX_LEDGER_BYTES} bytes): consolidate "
                                          "or forget before more is recorded")
                # the counter first: a failure after it skips a number, and never gives one twice
                self.root.write_atomic(f"{counted}/{COUNTER}", f"{number + 1}\n".encode("ascii"))
            self._bump(rel)
            self.root.append(f"{rel}/{LEDGER}", line)
        return stored

    def _ledger(self, place: str) -> list[MemoryEvent]:
        rel = self._dir(place, create=False)
        return parse_ledger(_npc(place), self._ledger_bytes(rel))[0] if rel is not None else []

    def _recallable(self, place: str) -> dict[str, MemoryEvent]:
        """The NPC's recallable events of the ledger, by id (the index's own: not to be changed)."""
        rel = self._dir(place, create=False)
        if rel is None:
            return {}
        return self._index(place, rel).events

    def _shown(self, place: str, audience: str | None) -> str:
        """The core impressions kept at `place`, as `core` hands them out: with an audience the ledger is read for it, not
        the index."""
        rel = self._dir(place, create=False)
        if rel is None:
            return ""
        core = self._as_shown(rel, CORE)
        if not core:
            return ""
        if audience is not None:
            visible = [e for e in self._ledger(place) if audience_visible(e.audience, audience)]
            events, ids = {e.id: e for e in visible if e.recallable}, {e.id for e in visible}
        else:
            with self._mutex:                                # the two of one moment
                index = self._index(place, rel)
                events, ids = index.events, index.ids
        text = core.decode("utf-8", "replace")
        return shown_core(text, events, ids | self._of_world(place, cited(text) - ids), hand=audience is None)

    def _log_text(self, place: str) -> str:
        rel = self._dir(place, create=False)
        return self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") if rel is not None else ""

    def _keyword(self, place: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        """The keyword scores of `wanted`: the pairs table for most tokens, the characters table for the tokens that are
        one CJK character (`theseed.memory.ranking.keyword_scores`), summed; only for ids of `events`, and at most as
        many rows read as they are."""
        with self._mutex:
            index = self._held(place, events)
            if index is None:
                return {}
            if len(events) != len(index.events):
                return keyword_scores(wanted, {key: e.text for key, e in events.items()})
            words, singles = split_query(wanted)
            fts5 = self._backend() == "fts5"
            bound = len(index.events) + 1
            parts = [self._fts5_scores(index.connection, table, part, bound) if fts5
                     else self._like_scores(index.connection, column, part, bound)
                     for table, column, part in (("events_fts", "tokens", words), ("events_chars", "chars", singles))
                     if part]
        return {key: score for key, score in combine(*parts).items() if key in events}

    def _keyword_of_groups(self, places: list[str], wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        """`_keyword` over the groups of a shared world's recall, scored as one ledger: each group's index gives the
        events that hold a token, and how rare a token is is counted among the events of these groups together, never
        among another player's."""
        words, singles = split_query(wanted)
        fts5 = self._backend() == "fts5"
        parts = []
        for table, column, part in (("events_fts", "tokens", words), ("events_chars", "chars", singles)):
            if not part:
                continue
            documents: dict[str, list[str]] = {}
            count = total = 0
            for place in places:
                rel = self._dir(place, create=False)
                if rel is None:
                    continue
                with self._mutex:
                    index = self._index(place, rel)
                    count, total = count + len(index.events), total + index.lengths[column]
                    if fts5:
                        rows = index.connection.execute(
                            f"SELECT e.id, e.{column} FROM {table} JOIN events e ON e.seq = {table}.rowid "
                            f"WHERE {table} MATCH ? LIMIT ?", (" OR ".join(f'"{t}"' for t in part), count + 1)).fetchall()
                    else:
                        clauses = " OR ".join(f"(' ' || {column} || ' ') LIKE ?" for _ in part)
                        rows = index.connection.execute(f"SELECT id, {column} FROM events WHERE {clauses} LIMIT ?",
                                                        [f"% {t} %" for t in part] + [count + 1]).fetchall()
                for key, text in rows:
                    documents.setdefault(key, text.split())
            parts.append(bm25(part, documents, count=count, total=total))
        return {key: score for key, score in combine(*parts).items() if key in events}

    @staticmethod
    def _fts5_scores(connection: sqlite3.Connection, table: str, wanted: list[str], bound: int) -> dict[str, float]:
        match = " OR ".join(f'"{t}"' for t in wanted)
        rows = connection.execute(f"SELECT e.id, -bm25({table}) FROM {table} JOIN events e ON e.seq = {table}.rowid "
                                  f"WHERE {table} MATCH ? LIMIT ?", (match, bound)).fetchall()
        return {key: score for key, score in rows if score > 0}

    @staticmethod
    def _like_scores(connection: sqlite3.Connection, column: str, wanted: list[str], bound: int) -> dict[str, float]:
        clauses = " OR ".join(f"(' ' || {column} || ' ') LIKE ?" for _ in wanted)
        hits = {key for (key,) in connection.execute(f"SELECT id FROM events WHERE {clauses} LIMIT ?",
                                                     [f"% {t} %" for t in wanted] + [bound]).fetchall()}
        rows = connection.execute(f"SELECT id, {column} FROM events LIMIT ?", (bound,)).fetchall()
        scores = bm25(wanted, {key: text.split() for key, text in rows})
        return {key: score for key, score in scores.items() if key in hits}

    def _vectors(self, places: list[str], version: tuple, events: dict[str, MemoryEvent], keys: list[str], model,
                 budget) -> dict[str, array]:
        """The vectors of the events `keys` (ids of the ledger only): the ones held for the same text and model, the
        others made now, in batches, within the NPC's cells (`_embedded`, `_embedded_in`). Another model or size starts
        the cache afresh, never mixed."""
        with self._mutex:
            if len(places) == 1:
                index = self._held(places[0], events)
                if index is None:
                    return {}
                indexes = [index]
            else:
                indexes = [self._index(place, rel) for place in places
                           for rel in [self._dir(place, create=False)] if rel is not None]
            base = place_parts(places[0])[0]
            others = [index.vectors for place, index in self._indexes.items()
                      if place not in places and place_parts(place)[0] == base]
            if not version[1] and model is None:
                return _unsized(((i.stamp, i.vectors) for i in indexes), version[0], events, keys)
            for index in indexes:
                if index.stamp != version:
                    index.stamp, index.vectors = version, {}
            caches = [(index.vectors, index.ids) for index in indexes]
        try:
            return _embedded_in(caches, others, events, keys, model, version[1], budget, self._mutex)
        finally:
            self._hold_no_more_than(MAX_HELD_CELLS, base)

    def _hold_no_more_than(self, most: int, base: str) -> None:
        """Let go of the vectors of the NPCs not recalled longest, `base`'s never, until the store holds `most` numbers of them. They
        are made again when they are needed: what a store holds does not grow with how many NPCs somebody ever talked to."""
        with self._mutex:
            sizes = {place: sum(len(vector) for _, vector in index.vectors.values()) for place, index in self._indexes.items()}
            total = sum(sizes.values())
            for place, size in sizes.items():               # (the one used last is last)
                if total <= most:
                    return
                if size and place_parts(place)[0] != base:
                    self._indexes[place].vectors, total = {}, total - size

    def _files(self, rel: str) -> tuple[bytes, bytes, bytes]:
        return (self._ledger_bytes(rel), self._read(rel, CORE, MAX_CORE_BYTES), self._read(rel, LOG, MAX_LOG_BYTES * 2))

    def _state(self, place: str):
        rel = self._dir(place, create=False)
        if rel is None:
            return None
        ledger, core, log = self._files(rel)
        events, bad = parse_ledger(_npc(place), ledger)
        fingerprint = tuple(hashlib.sha256(part).hexdigest() for part in (ledger, core, log))
        return events, bad, core.decode("utf-8", "replace"), self._through.get(place, 0), fingerprint

    def _fingerprint(self, place: str):
        rel = self._dir(place, create=False)
        return tuple(hashlib.sha256(part).hexdigest() for part in self._files(rel)) if rel is not None else None

    def _mark_consolidated(self, place: str, newest: int) -> None:
        self._through[place] = max(self._through.get(place, 0), newest)

    def _replace(self, place: str, events: list[MemoryEvent], core: str | None, entry: str, intents=None, *,
                 before: list[MemoryEvent], replace_log: bool = False) -> None:
        """The pre-change backup (consolidation.md), the core and the ledger are replaced as one (under the NPC's lock: the
        caller holds it). All of them are written into one file first (CHANGE, atomically): that is the change. A write
        refused or a process that ends before it leaves the memory as it was, whole; after it the memory is the new one,
        whole, for whoever reads it (`_read`), however many of its files are written yet, and the next change of it
        writes the rest first (`_finish`). Every file is made
        and measured before any is written: one larger than it is read back with (the log past MAX_LOG_BYTES once its
        oldest entries are gone, the ledger past MAX_LEDGER_BYTES, the core past MAX_CORE_BYTES) raises
        MemoryRuleError and nothing is written, so the last readable state stays. Before the first file is written the
        counter is made one past every id of `before`, the ledger as it was before the change (`_hold_ids`): what this
        change removes is never given again. The index follows the ledger the next time it is asked, by its digest: a
        ledger that came out the same keeps its index (and the vectors held for it)."""
        rel = self._dir(place, create=False)
        if place_parts(place)[1] is not None and entry:
            entry = stamped(entry, self.clock())             # a group's backups are kept for a period (`expire_log`)
        held = "" if replace_log else self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace")
        log = trim_log(held + entry)                                                             # oldest out first
        files = [(LOG, log.encode("utf-8"))]
        if core is not None:
            files.append((CORE, core.encode("utf-8")))
        if intents is not None:
            files.append((INTENTS, intents.encode("utf-8")))
        files.append((LEDGER, "".join(e.line() for e in events).encode("utf-8")))                # last
        for name, data in files:
            if len(data) > _most(name):
                raise MemoryRuleError(f"{name} of {_npc(place)} would be {len(data)} bytes, more than it is read back with "
                                      f"({_most(name)}): nothing was written")
        self._hold_ids(rel, before)
        self._bump(rel)
        head = json.dumps([[name, len(data), hashlib.sha256(self._read_file(rel, name, MAX_LEDGER_BYTES)).hexdigest()]
                           for name, data in files], separators=(",", ":"))
        self.root.write_atomic(f"{rel}/{CHANGE}", b"\n".join([head.encode("ascii"), b"".join(data for _, data in files)]))
        if replace_log:
            with self._mutex:
                self._discard(place)
        # the change is made: what is not written now is written later. But where it takes words away for good (`replace_log`) it is
        # not done before no file holds them
        with contextlib.suppress(() if replace_log else OSError):
            self._finish(rel)

    def close(self) -> None:
        self._let_go(self._now)
        if self._owned:
            self._now.root.close()                # (not one that somebody else has a lease of by now)

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
