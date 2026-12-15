"""Where NPC memories are kept: the MemoryStore contract and its two reference stores.

`InMemoryStore()` keeps everything in the process (tests, tools). `SqliteStore(save_dir)` keeps one directory per NPC in a
save, `<save>/memory/<npc_id>/`:

    core.md            core impressions (consolidation writes it; a person may edit it)
    events.jsonl       the ledger, one event per line: the one source of truth
    intents.jsonl      what the NPC means to do (kept empty until intents get their triggers)
    consolidation.md   what every consolidation, forget and zone reset changed, with a backup of what it removed
    next_id            the number of the next event id (written under the lock, replaced atomically)
    .lock              what every change of this NPC's files is made under (never written)

The ledger is the only truth. A save is often downloaded, so nothing else in it is believed: the search index is a cache
private to the store, an SQLite database in memory (never a file, so there is no path for anyone to swap or link), built
from the validated, bounded ledger the first time the NPC is asked about and again whenever the ledger's digest is not
the one it was built from (a ledger that only grew is indexed from where it was; any other change, from nothing). Every
result of a search is resolved against that NPC's own validated, recallable events of the ledger by its id, and what a
search or the vector cache reads is bounded by them. An `index.sqlite` an earlier version left in a save is never opened.
Vectors of the second lane are kept in the same cache, by event id and text, for the life of the store.

Every change of one NPC's files (an id given and the event appended, a consolidation, a forget, a zone reset) is made
under the NPC's lock (`theseed.fs.SaveRoot.lock` on `.lock`): two stores on one save, in one process or in two, never give
the same id or replace the ledger over each other's events. Inside the lock the files are read afresh and hashed, and
hashed again right before they are replaced: a change meanwhile by something that takes no lock (a person editing
core.md) is a conflict, and nothing is written (`consolidate` reports it, `forget` and `reset_zone` raise MemoryConflict).
An id comes from the NPC's own counter (`next_id`), which only grows, so one that was removed is not given again; never
from a text (a player who says "e-999999999" decides nothing). A save without the counter, or with one that is not a
number, takes it from the ids of its validated ledger alone (one past the highest), and the counter never gives an id
below one the ledger holds.

Every directory and file is made and written through `theseed.fs.SaveRoot`: links and special files are refused, a file
with other names (hard links) is never appended to, core.md, events.jsonl and consolidation.md are replaced atomically,
the ledger is appended to.

The store API never takes a path from its caller: an NPC is named by its id, checked against the id rule of the Seed
formats; two ids that differ only in case are refused (some file systems would give them one directory); one NPC's
directory is never read for another. Keyword search is FTS5 where SQLite has it, otherwise a LIKE search (with a warning,
once); both rank by the same BM25 (`theseed.memory.ranking`).

`SqliteStore(save_dir, read_only=True)` reads a save and writes nothing at all: the directory is never made, every write
(record, consolidate, forget, a zone reset) is refused, and no lock is taken. `seed preview --memory` uses it.
"""

from __future__ import annotations

import contextlib
import hashlib
import json
import re
import sqlite3
import threading
import warnings
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from theseed.core.ids import NAME_RE
from theseed.fs.saves import SaveRoot

from .consolidation import NOT_USED, dependents, log_entry, model_core, plan_consolidation, reset_entry, without_events
from .events import (ConsolidationReport, MemoryConflict, MemoryEvent, MemoryRuleError, RecallQuery, Recalled,
                     Recollection, event_id, event_number)
from .policy import TierPolicy, rule_for
from .ranking import bm25, combine, cosine, decay, keyword_scores, query_tokens, split_query, tokens, unigrams, weight

CONFLICT = "a memory file changed while it was being changed here; nothing was written"

LEDGER = "events.jsonl"
CORE = "core.md"
INTENTS = "intents.jsonl"
LOG = "consolidation.md"
LOCK = ".lock"
NPC_FILES = (CORE, LEDGER, INTENTS, LOG)
MAX_LEDGER_BYTES = 16 * 1024 * 1024
MAX_CORE_BYTES = 256 * 1024
MAX_LOG_BYTES = 1024 * 1024
LOG_TRIMMED = "（更早的整理紀錄已截去）\n\n"
MAX_ENTRY_BYTES = MAX_LOG_BYTES - len(LOG_TRIMMED.encode("utf-8"))   # one entry: what a trimmed log always has room for
EMBED_BATCH = 64
MAX_QUERY_TOKENS = 200
COUNTER = "next_id"
COUNTER_RE = re.compile(r"\A([1-9][0-9]{0,8})\n?\Z")     # the counter as it is written: a number, a line feed
MAX_EVENT_NUMBER = 999_999_999                             # e- and nine digits
LOG_ENTRY_RE = re.compile(r"(?m)^(?=## (?:整理：|忘記|區域重置：))")
WINDOWS_DEVICE_STEMS = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)}
                                 | {f"LPT{i}" for i in range(1, 10)})


@runtime_checkable
class MemoryStore(Protocol):
    """What the engine asks of a memory store (TDD §6.8). `record` keeps an event (and returns it with the id the store
    gave it, or None when the NPC's tier keeps nothing); `recall` ranks an NPC's memories for a query; `core` is its core
    impressions; `consolidate` runs at the end of its day (`half_life`, the world minutes after which a memory weighs
    half when the ledger is trimmed, is optional: the session passes the world's day length to a store that takes it);
    `forget` removes events (or all of them); `reset_zone` clears the memories that live in one zone (VENDOR)."""

    def record(self, event: MemoryEvent): ...

    def recall(self, npc_id: str, query: RecallQuery) -> list[Recalled]: ...

    def core(self, npc_id: str) -> str: ...

    def consolidate(self, npc_id: str, *, now_minute: int, models=None, half_life: int = 1440) -> ConsolidationReport: ...

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int: ...

    def reset_zone(self, zone_id: str) -> None: ...


def check_npc_id(npc_id) -> str:
    """`npc_id` when it can name a memory directory: the Seed id rule, and not a name Windows reserves for a device."""
    if not isinstance(npc_id, str) or not NAME_RE.fullmatch(npc_id):
        raise MemoryRuleError("an NPC is named by a valid NPC id")
    if npc_id.split(".")[0].upper() in WINDOWS_DEVICE_STEMS:
        raise MemoryRuleError("an NPC id that names a device on Windows cannot name a memory directory")
    return npc_id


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


def parse_ledger(npc_id: str, data: bytes) -> tuple[list[MemoryEvent], list[str]]:
    """(events, lines that are not events of `npc_id`) of an events.jsonl. A line ends at a line feed and nowhere else:
    a text may hold U+2028, U+2029 or U+0085, which JSON leaves as they are."""
    events, bad = [], []
    seen: set[str] = set()
    for raw in (line.decode("utf-8", "replace") for line in data.split(b"\n")):
        if not raw.strip():
            continue
        try:
            event = MemoryEvent.from_json(json.loads(raw, object_pairs_hook=_unique))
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


class _StoreLogic:
    """What both stores share: the rules of recording, recall, consolidation, forgetting and zone resets. A store
    provides the persistence (`_ledger`, `_append_event`, `_core_text`, `_replace`, `_keyword`, `_vectors`, `_state`)."""

    policy: TierPolicy | None = None

    def _writable(self) -> None:
        """Raise MemoryRuleError when this store may not be written (a read-only SqliteStore)."""

    @contextlib.contextmanager
    def _changing(self, npc_id: str, *, create: bool = False):
        """Hold what keeps other writers of this NPC's memory out while the block changes it (a store in one process
        alone needs nothing); yields whether the NPC has memory to change."""
        yield True

    # ------------------------------------------------------------------ recording

    def record(self, event: MemoryEvent):
        """Keep `event` (its id is given here) unless its NPC's tier keeps nothing; the event as stored, or None."""
        self._writable()
        if not isinstance(event, MemoryEvent):
            raise MemoryRuleError("record takes a MemoryEvent")
        check_npc_id(event.npc_id)
        if not rule_for(self.policy, event.npc_id).records:
            return None
        return self._append_event(event)

    # ------------------------------------------------------------------ recall

    def recall(self, npc_id: str, query: RecallQuery) -> Recollection:
        """The NPC's memories that answer `query`, best first (see `theseed.memory.ranking`). The second lane runs only
        when the query carries an Embedding or a Decision that is configured; when one fails, the first lane's answer
        stands and a note says so."""
        check_npc_id(npc_id)
        if not isinstance(query, RecallQuery):
            raise MemoryRuleError("recall takes a RecallQuery")
        events = self._recallable(npc_id)
        if not events:
            return Recollection()
        wanted = query_tokens(query.text)[:MAX_QUERY_TOKENS]
        relevance = dict(self._keyword(npc_id, wanted, events)) if wanted else {}
        lanes = {key: ["keyword"] for key in relevance}
        notes: list[str] = []
        if _configured(query.embedding):
            try:
                similarity = self._similarity(npc_id, query, events)
            except Exception as failure:          # the second lane is optional: the first one's answer stands
                notes.append(f"（記憶：向量召回失敗（{_category(failure)}），只用關鍵字）")
                similarity = None
            if similarity is not None:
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
        out, used = [], 0
        for key in ranked:
            if len(out) >= query.limit:
                break
            size = len(events[key].text)
            if used + size > query.max_chars:
                continue
            used += size
            out.append(Recalled(events[key], scores[key], tuple(lanes.get(key, ["keyword"]))))
        return Recollection(out, notes)

    def _similarity(self, npc_id: str, query: RecallQuery, events: dict[str, MemoryEvent]) -> dict[str, float]:
        model = query.embedding
        (vector,) = model.embed([query.text])
        info = model.capabilities()
        version = (str(getattr(info, "model_id", "")), len(vector))
        vectors = self._vectors(npc_id, version, events, model)
        return {key: cosine(vector, vectors[key]) for key in events if key in vectors}

    @staticmethod
    def _decide(query: RecallQuery, ranked: list[str], events: dict[str, MemoryEvent], lanes: dict, notes: list[str]):
        """Let the Decision keep the relevant ones among the best `candidates` (each a yes/no question the engine
        lists); anything but a selection leaves the ranking as it was."""
        listed = ranked[:query.candidates]
        state = {"此刻": query.text, "記憶": {key: events[key].text for key in listed}}
        questions = {key: {"type": "yes_no", "instructions": f"記憶 {key} 和此刻的場面有關嗎？", "criteria": {}}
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
        if not isinstance(answers, dict) or set(answers) != set(listed):
            notes.append("（記憶：決策篩選沒有可用的答案，沿用排序）")
            return ranked
        kept = [key for key in listed if isinstance(answers[key], dict) and answers[key].get("yes") is True]
        for key in kept:
            lanes.setdefault(key, ["keyword"]).append("decision")
        return kept

    # ------------------------------------------------------------------ consolidation, forgetting, resets

    def consolidate(self, npc_id: str, *, now_minute: int, models=None, half_life: int = 1440) -> ConsolidationReport:
        """Consolidate the NPC's memory at the end of its day (see `theseed.memory.consolidation`), when it has events
        newer than the last consolidation. The files are hashed when read and compared before anything is written: a
        change in between is a conflict, and nothing is written."""
        self._writable()
        check_npc_id(npc_id)
        rule = rule_for(self.policy, npc_id)
        if not rule.records:
            return ConsolidationReport(npc_id, "not_kept")
        with self._changing(npc_id) as present:
            state = self._state(npc_id) if present else None
            if state is None:
                return ConsolidationReport(npc_id, "skipped")
            events, bad, old_core, through, fingerprint = state
            newest = max((event_number(e.id) for e in events), default=0)
            if newest <= through and not bad:
                return ConsolidationReport(npc_id, "skipped", before=len(events), kept=len(events))
            method = "rules"
            if model_core(models, old_core, events, rule) != NOT_USED:      # pragma: no cover - no model version yet
                method = "model"
            plan = plan_consolidation(npc_id, events, old_core, rule, now_minute=now_minute, half_life=half_life)
            report = replace(plan.report, method=method)
            if report.status == "unchanged" and not bad:
                self._mark_consolidated(npc_id, newest)
                return report
            entry = log_entry(plan, old_core, now_minute=now_minute, bad=bad, limit=MAX_ENTRY_BYTES)
            if self._fingerprint(npc_id) != fingerprint:      # compared again, inside the lock, right before replacing
                return replace(report, status="conflict", notes=(CONFLICT,))
            self._replace(npc_id, plan.events, plan.core, entry)
            self._mark_consolidated(npc_id, newest)
            return replace(report, status="consolidated")

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int:
        """Remove the events `event_ids` (or, with `all`, every event and the core impressions too); how many events went.
        What rests on a forgotten event goes with it: an inferred event citing it, and every line of the core
        impressions that cites one of them. What is removed is backed up in consolidation.md first. A file changed
        meanwhile by something that took no lock raises MemoryConflict, and nothing is forgotten."""
        self._writable()
        check_npc_id(npc_id)
        return self._forget(npc_id, event_ids, all, "忘記")

    def _forget(self, npc_id: str, event_ids, everything: bool, title: str) -> int:
        with self._changing(npc_id) as present:
            state = self._state(npc_id) if present else None
            if state is None:
                return 0
            events, _bad, old_core, _through, fingerprint = state
            wanted = {e.id for e in events} if everything else dependents(events, set(event_ids or []))
            removed = [e for e in events if e.id in wanted]
            if not removed and not (everything and old_core):
                return 0
            kept = [e for e in events if e.id not in wanted]
            core = "" if everything else without_events(old_core, wanted)
            changed = core != old_core
            entry = reset_entry(title, removed=removed, old_core=old_core if changed else "", limit=MAX_ENTRY_BYTES)
            if self._fingerprint(npc_id) != fingerprint:      # compared again, inside the lock, right before replacing
                raise MemoryConflict(CONFLICT)
            self._replace(npc_id, kept, core if changed or everything else None, entry,
                          intents="" if everything else None)
            return len(removed)

    def reset_zone(self, zone_id: str) -> None:
        """Clear the memories that live in `zone_id` (the VENDOR tier, from the policy); others are untouched. A file
        changed meanwhile raises MemoryConflict for that NPC (the NPCs before it are cleared)."""
        self._writable()
        if self.policy is None or not isinstance(zone_id, str):
            return
        for npc_id in self.policy.scoped_to(zone_id):
            self._forget(npc_id, None, True, f"區域重置：{zone_id}")

    # ------------------------------------------------------------------ what a store provides

    def _recallable(self, npc_id: str) -> dict[str, MemoryEvent]:
        return {e.id: e for e in self._ledger(npc_id) if e.recallable}


class InMemoryStore(_StoreLogic):
    """Every NPC's memory in this process only (tests, tools): the same rules as SqliteStore, nothing on disk."""

    def __init__(self, *, policy: TierPolicy | None = None):
        self.policy = policy
        self._events: dict[str, list[MemoryEvent]] = {}
        self._cores: dict[str, str] = {}
        self._logs: dict[str, str] = {}
        self._next: dict[str, int] = {}
        self._through: dict[str, int] = {}
        self._vector_store: dict[str, tuple[tuple, dict[str, list[float]]]] = {}

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        number = self._next.get(event.npc_id, 1)
        stored = replace(event, id=event_id(number))
        self._events.setdefault(event.npc_id, []).append(stored)
        self._next[event.npc_id] = number + 1
        return stored

    def _ledger(self, npc_id: str) -> list[MemoryEvent]:
        return list(self._events.get(npc_id, []))

    def events(self, npc_id: str) -> list[MemoryEvent]:
        check_npc_id(npc_id)
        return self._ledger(npc_id)

    def core(self, npc_id: str) -> str:
        check_npc_id(npc_id)
        return self._cores.get(npc_id, "")

    def log(self, npc_id: str) -> str:
        return self._logs.get(npc_id, "")

    def _keyword(self, npc_id: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        return keyword_scores(wanted, {key: e.text for key, e in events.items()})

    def _vectors(self, npc_id: str, version: tuple, events: dict[str, MemoryEvent], model) -> dict[str, list[float]]:
        held_version, held = self._vector_store.get(npc_id, (None, {}))
        if held_version != version:                      # another model or size: rebuilt, never mixed
            held = {}
        missing = [key for key in events if key not in held]
        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start:start + EMBED_BATCH]
            for key, vector in zip(batch, model.embed([events[k].text for k in batch])):
                if len(vector) != version[1]:
                    raise ValueError("the embedding changed size between calls")
                held[key] = list(vector)
        self._vector_store[npc_id] = (version, held)
        return held

    def _state(self, npc_id: str):
        if npc_id not in self._events and npc_id not in self._cores:
            return None
        events = self._ledger(npc_id)
        fingerprint = self._fingerprint(npc_id)
        return events, [], self._cores.get(npc_id, ""), self._through.get(npc_id, 0), fingerprint

    def _fingerprint(self, npc_id: str):
        return (tuple(e.line() for e in self._events.get(npc_id, [])), self._cores.get(npc_id, ""))

    def _mark_consolidated(self, npc_id: str, newest: int) -> None:
        self._through[npc_id] = max(self._through.get(npc_id, 0), newest)

    def _replace(self, npc_id: str, events: list[MemoryEvent], core: str | None, entry: str, intents=None) -> None:
        self._logs[npc_id] = self._logs.get(npc_id, "") + entry
        self._events[npc_id] = list(events)
        if core is not None:
            self._cores[npc_id] = core
        self._vector_store.pop(npc_id, None)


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


class SqliteStore(_StoreLogic):
    """The memories of a save, one directory per NPC below `<save>/memory/` (see the module docstring). `save_dir` is a
    path (opened, and made when missing) or an open SaveRoot (shared, not closed here). With `read_only` nothing is
    ever written: a path is opened, never made (OSError when it is not there) and every write raises MemoryRuleError.
    Close the store when done."""

    _fts5: bool | None = None
    _warned = False

    def __init__(self, save_dir, *, policy: TierPolicy | None = None, read_only: bool = False):
        self.read_only = read_only
        if isinstance(save_dir, SaveRoot):
            self.root, self._owned = save_dir, False
        else:
            self.root, self._owned = SaveRoot.open(save_dir, create=not read_only), True
        self.policy = policy
        self._indexes: dict[str, _Index] = {}
        self._through: dict[str, int] = {}        # the newest event each consolidation of this store looked at
        self._dirs: dict[str, str] = {}
        self._mutex = threading.RLock()           # one thread at a time uses the private indexes

    def _writable(self) -> None:
        if self.read_only:
            raise MemoryRuleError("this memory store is read only: nothing is recorded, consolidated or forgotten")

    # ------------------------------------------------------------------ the directory of one NPC

    def _dir(self, npc_id: str, create: bool) -> str | None:
        """`memory/<npc_id>` once it is known to be that NPC's own directory (made, with its files, when `create`)."""
        check_npc_id(npc_id)
        rel = self._dirs.get(npc_id)
        if rel is not None:
            return rel
        entries = self.root.listdir("memory")
        if any(e.name != npc_id and e.name.casefold() == npc_id.casefold() for e in entries):
            raise MemoryRuleError("two NPC ids that differ only in case cannot keep memories apart on every file system")
        found = next((e for e in entries if e.name == npc_id), None)
        rel = f"memory/{npc_id}"
        if found is None:
            if not create:
                return None
            self._writable()
            self.root.makedirs(rel)
            for name in NPC_FILES:
                self.root.append(f"{rel}/{name}", b"")       # empty and 0600
        elif found.kind != "dir":
            raise MemoryRuleError("an NPC's memory directory is a directory, not a link or a file")
        self._dirs[npc_id] = rel
        return rel

    @contextlib.contextmanager
    def _changing(self, npc_id: str, *, create: bool = False):
        """The NPC's lock held while the block changes its files; yields its directory (None when it has none and
        `create` is not set: nothing is made, and nothing is locked)."""
        rel = self._dir(npc_id, create=create)
        if rel is None:
            yield None
            return
        with self.root.lock(f"{rel}/{LOCK}"):
            yield rel

    def _read(self, rel: str, name: str, limit: int) -> bytes:
        try:
            return self.root.read_bytes(f"{rel}/{name}", limit=limit)
        except FileNotFoundError:
            return b""

    def _ledger_bytes(self, rel: str) -> bytes:
        return self._read(rel, LEDGER, MAX_LEDGER_BYTES)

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

    def _index(self, npc_id: str, rel: str) -> _Index:
        """The NPC's index, as of its ledger now: the one held when the ledger is what it was built from, that one with
        the new lines added when the ledger only grew, else one built again from nothing."""
        with self._mutex:
            return self._current(npc_id, rel)

    def _current(self, npc_id: str, rel: str) -> _Index:
        data = self._ledger_bytes(rel)
        digest = hashlib.sha256(data).hexdigest()
        held = self._indexes.get(npc_id)
        if held is not None and held.digest == digest:
            return held
        if (held is not None and held.size < len(data) and (held.size == 0 or data[held.size - 1:held.size] == b"\n")
                and hashlib.sha256(data[:held.size]).hexdigest() == held.digest):
            self._grow(npc_id, held, data[held.size:])
            held.digest, held.size, held.terminated = digest, len(data), data.endswith(b"\n")
            return held
        if held is not None:
            held.connection.close()
        index = self._build(npc_id, rel, data, digest)
        self._indexes[npc_id] = index
        return index

    def _build(self, npc_id: str, rel: str, data: bytes, digest: str) -> _Index:
        connection = sqlite3.connect(":memory:", isolation_level=None, check_same_thread=False)
        try:
            connection.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, tokens TEXT NOT "
                               "NULL, chars TEXT NOT NULL)")
            if self._backend() == "fts5":
                connection.execute("CREATE VIRTUAL TABLE events_fts USING fts5(tokens, tokenize = 'unicode61 "
                                   "remove_diacritics 0')")
                connection.execute("CREATE VIRTUAL TABLE events_chars USING fts5(chars, tokenize = 'unicode61 "
                                   "remove_diacritics 0')")
        except BaseException:
            connection.close()
            raise
        index = _Index(digest, 0, set(), 0, {}, connection)
        self._grow(npc_id, index, data)
        index.size, index.terminated = len(data), not data or data.endswith(b"\n")
        return index

    def _grow(self, npc_id: str, index: _Index, data: bytes) -> None:
        """Add the events of `data` (lines of the ledger) to `index`: those of this NPC, each id once (a line repeating an
        id the ledger already holds is not an event of it); the recallable ones are searchable."""
        events, _bad = parse_ledger(npc_id, data)
        backend = self._backend()
        index.connection.execute("BEGIN")
        try:
            for event in events:
                if event.id in index.ids:
                    continue
                index.ids.add(event.id)
                index.top = max(index.top, event_number(event.id))
                if not event.recallable:
                    continue
                index.events[event.id] = event
                seq, text, chars = event_number(event.id), " ".join(tokens(event.text)), " ".join(unigrams(event.text))
                index.connection.execute("INSERT INTO events (seq, id, tokens, chars) VALUES (?, ?, ?, ?)",
                                         (seq, event.id, text, chars))
                if backend == "fts5":
                    index.connection.execute("INSERT INTO events_fts (rowid, tokens) VALUES (?, ?)", (seq, text))
                    index.connection.execute("INSERT INTO events_chars (rowid, chars) VALUES (?, ?)", (seq, chars))
            index.connection.execute("COMMIT")
        except BaseException:
            index.connection.execute("ROLLBACK")
            raise

    def _counter(self, rel: str) -> int | None:
        """The number the NPC's counter says the next id has, or None when there is no counter or it is not one (a
        number of one to nine digits, not 0): then the ledger alone decides."""
        try:
            found = COUNTER_RE.match(self._read(rel, COUNTER, 32).decode("ascii"))
        except (OSError, UnicodeDecodeError):
            found = None
        return int(found.group(1)) if found else None

    def _held(self, npc_id: str, events: dict) -> _Index:
        """The index whose events `events` are (what `_recallable` just handed out), or the NPC's index as of now."""
        held = self._indexes.get(npc_id)
        if held is not None and held.events is events:
            return held
        return self._index(npc_id, self._dir(npc_id, create=False))

    def rebuild_index(self, npc_id: str) -> int:
        """Build the NPC's index again from events.jsonl; how many recallable events it holds."""
        rel = self._dir(npc_id, create=False)
        if rel is None:
            return 0
        with self._mutex:
            held = self._indexes.pop(npc_id, None)
            if held is not None:
                held.connection.close()
            return len(self._index(npc_id, rel).events)

    # ------------------------------------------------------------------ what _StoreLogic asks for

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        self._writable()
        with self._changing(event.npc_id, create=True) as rel:
            index = self._index(event.npc_id, rel)           # the ledger as it is now, read under the lock
            number = max(self._counter(rel) or 1, index.top + 1)
            if number > MAX_EVENT_NUMBER:
                raise MemoryRuleError(f"every event id of {event.npc_id} has been given: forget everything or reset "
                                      "before more is recorded")
            stored = replace(event, id=event_id(number))
            line = stored.line().encode("utf-8")
            if not index.terminated:                         # a last line without its line feed: it gets one first
                line = b"\n" + line
            if index.size + len(line) > MAX_LEDGER_BYTES:    # it is read back up to that: refused before appending
                raise MemoryRuleError(f"the ledger of {event.npc_id} is full ({MAX_LEDGER_BYTES} bytes): consolidate or "
                                      "forget before more is recorded")
            # the counter first: a failure after it skips a number, and never gives one twice
            self.root.write_atomic(f"{rel}/{COUNTER}", f"{number + 1}\n".encode("ascii"))
            self.root.append(f"{rel}/{LEDGER}", line)
        return stored

    def _ledger(self, npc_id: str) -> list[MemoryEvent]:
        rel = self._dir(npc_id, create=False)
        return parse_ledger(npc_id, self._ledger_bytes(rel))[0] if rel is not None else []

    def events(self, npc_id: str) -> list[MemoryEvent]:
        """The NPC's ledger as it is on disk (the lines that are events of this NPC)."""
        return self._ledger(npc_id)

    def _recallable(self, npc_id: str) -> dict[str, MemoryEvent]:
        """The NPC's recallable events of the ledger, by id (the index's own: not to be changed)."""
        rel = self._dir(npc_id, create=False)
        if rel is None:
            return {}
        return self._index(npc_id, rel).events

    def core(self, npc_id: str) -> str:
        rel = self._dir(npc_id, create=False)
        return self._read(rel, CORE, MAX_CORE_BYTES).decode("utf-8", "replace") if rel is not None else ""

    def log(self, npc_id: str) -> str:
        rel = self._dir(npc_id, create=False)
        return self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") if rel is not None else ""

    def _keyword(self, npc_id: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        """The keyword scores of `wanted`: the pairs table for most tokens, the characters table for the tokens that are
        one CJK character (`theseed.memory.ranking.keyword_scores`), summed; only for ids of `events`, and at most as
        many rows read as they are."""
        with self._mutex:
            index = self._held(npc_id, events)
            words, singles = split_query(wanted)
            fts5 = self._backend() == "fts5"
            bound = len(index.events) + 1
            parts = [self._fts5_scores(index.connection, table, part, bound) if fts5
                     else self._like_scores(index.connection, column, part, bound)
                     for table, column, part in (("events_fts", "tokens", words), ("events_chars", "chars", singles))
                     if part]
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

    def _vectors(self, npc_id: str, version: tuple, events: dict[str, MemoryEvent], model) -> dict[str, list[float]]:
        """The vectors of `events` (ids of the ledger only): the ones held for the same text and model, the others made
        now, in batches. Another model or size starts the cache afresh, never mixed."""
        with self._mutex:
            index = self._held(npc_id, events)
        if index.stamp != version:
            index.stamp, index.vectors = version, {}
        held = {key: vector for key, (text, vector) in index.vectors.items()
                if key in events and events[key].text == text}
        missing = [key for key in events if key not in held]
        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start:start + EMBED_BATCH]
            made = model.embed([events[k].text for k in batch])
            if len(made) != len(batch):
                raise ValueError("the embedding returned another number of vectors than texts")
            for key, vector in zip(batch, made):
                if len(vector) != version[1]:
                    raise ValueError("the embedding changed size between calls")
                held[key] = list(vector)
                index.vectors[key] = (events[key].text, held[key])
        return held

    def _files(self, rel: str) -> tuple[bytes, bytes, bytes]:
        return (self._ledger_bytes(rel), self._read(rel, CORE, MAX_CORE_BYTES), self._read(rel, LOG, MAX_LOG_BYTES * 2))

    def _state(self, npc_id: str):
        rel = self._dir(npc_id, create=False)
        if rel is None:
            return None
        ledger, core, log = self._files(rel)
        events, bad = parse_ledger(npc_id, ledger)
        fingerprint = tuple(hashlib.sha256(part).hexdigest() for part in (ledger, core, log))
        return events, bad, core.decode("utf-8", "replace"), self._through.get(npc_id, 0), fingerprint

    def _fingerprint(self, npc_id: str):
        rel = self._dir(npc_id, create=False)
        return tuple(hashlib.sha256(part).hexdigest() for part in self._files(rel)) if rel is not None else None

    def _mark_consolidated(self, npc_id: str, newest: int) -> None:
        self._through[npc_id] = max(self._through.get(npc_id, 0), newest)

    def _replace(self, npc_id: str, events: list[MemoryEvent], core: str | None, entry: str, intents=None) -> None:
        """The pre-change backup goes to consolidation.md first, then the ledger and the core are replaced atomically
        (under the NPC's lock: the caller holds it). Every file is made and measured before any is written: one larger
        than it is read back with (the log past MAX_LOG_BYTES once its oldest entries are gone, the ledger past
        MAX_LEDGER_BYTES, the core past MAX_CORE_BYTES) raises MemoryRuleError and nothing is written, so the last
        readable state stays. The index follows the ledger the next time it is asked, by its digest: a ledger that came
        out the same keeps its index (and the vectors held for it)."""
        rel = self._dir(npc_id, create=False)
        log = self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") + entry
        if len(log.encode("utf-8")) > MAX_LOG_BYTES:            # the oldest entries go first, whole
            entries = [part for part in LOG_ENTRY_RE.split(log) if part.startswith("## ")]
            while len(entries) > 1 and len((LOG_TRIMMED + "".join(entries)).encode("utf-8")) > MAX_LOG_BYTES:
                entries.pop(0)
            log = LOG_TRIMMED + "".join(entries)
        files = [(LOG, log.encode("utf-8"), MAX_LOG_BYTES),
                 (LEDGER, "".join(e.line() for e in events).encode("utf-8"), MAX_LEDGER_BYTES)]
        if core is not None:
            files.append((CORE, core.encode("utf-8"), MAX_CORE_BYTES))
        if intents is not None:
            files.append((INTENTS, intents.encode("utf-8"), MAX_LEDGER_BYTES))
        for name, data, limit in files:
            if len(data) > limit:
                raise MemoryRuleError(f"{name} of {npc_id} would be {len(data)} bytes, more than it is read back with "
                                      f"({limit}): nothing was written")
        for name, data, _ in files:
            self.root.write_atomic(f"{rel}/{name}", data)

    def close(self) -> None:
        with self._mutex:
            for index in self._indexes.values():
                index.connection.close()
            self._indexes.clear()
        if self._owned:
            self.root.close()

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
