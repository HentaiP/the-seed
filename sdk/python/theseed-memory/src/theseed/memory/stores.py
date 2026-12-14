"""Where NPC memories are kept: the MemoryStore contract and its two reference stores.

`InMemoryStore()` keeps everything in the process (tests, tools). `SqliteStore(save_dir)` keeps one directory per NPC in a
save, `<save>/memory/<npc_id>/`:

    core.md            core impressions (consolidation writes it; a person may edit it)
    events.jsonl       the ledger, one event per line: the source of truth
    intents.jsonl      what the NPC means to do (kept empty until intents get their triggers)
    consolidation.md   what every consolidation, forget and zone reset changed, with a backup of what it removed
    index.sqlite       the search index, rebuilt from events.jsonl whenever the two disagree (`rebuild_index`)

Every directory and file is made and written through `theseed.fs.SaveRoot`: links and special files are refused, core.md,
events.jsonl and consolidation.md are replaced atomically, the ledger is appended to. The index is the one exception:
SQLite opens its file by path. It gets that path only from `SaveRoot.sqlite_path`, after the NPC's directory was walked
from the save's descriptor and its name checked to still be that directory; what is left is the window between that
check and SQLite's open. SQLite keeps no journal file next to it (journal_mode=MEMORY), and since everything in the index
can be rebuilt from events.jsonl, an index that cannot be read is rebuilt, never trusted.

The store API never takes a path from its caller: an NPC is named by its id, checked against the id rule of the Seed
formats; two ids that differ only in case are refused (some file systems would give them one directory); one NPC's
directory is never read for another. Keyword search is FTS5 where SQLite has it, otherwise a LIKE search (with a warning,
once); both rank by the same BM25 (`theseed.memory.ranking`).

`SqliteStore(save_dir, read_only=True)` reads a save and writes nothing at all: the directory is never made, every write
(record, consolidate, forget, a zone reset) is refused, and the index is built from events.jsonl in memory, so a recall
ranks exactly as it does on the save's own index while index.sqlite is never opened. `seed preview --memory` uses it.
"""

from __future__ import annotations

import array
import hashlib
import json
import re
import sqlite3
import warnings
from dataclasses import replace
from typing import Protocol, runtime_checkable

from theseed.core.ids import NAME_RE
from theseed.fs.saves import SaveRoot

from .consolidation import NOT_USED, log_entry, model_core, plan_consolidation, reset_entry
from .events import (ConsolidationReport, MemoryEvent, MemoryRuleError, RecallQuery, Recalled, Recollection,
                     event_id, event_number)
from .policy import TierPolicy, rule_for
from .ranking import bm25, combine, cosine, decay, keyword_scores, query_tokens, split_query, tokens, unigrams, weight

LEDGER = "events.jsonl"
CORE = "core.md"
INTENTS = "intents.jsonl"
LOG = "consolidation.md"
INDEX = "index.sqlite"
NPC_FILES = (CORE, LEDGER, INTENTS, LOG)
MAX_LEDGER_BYTES = 16 * 1024 * 1024
MAX_CORE_BYTES = 256 * 1024
MAX_LOG_BYTES = 1024 * 1024
LOG_TRIMMED = "（更早的整理紀錄已截去）\n\n"
EMBED_BATCH = 64
MAX_QUERY_TOKENS = 200
INDEX_SCHEMA = "2"          # 2: the characters of every memory beside its pairs (one-character query tokens)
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
    """(events, lines that are not events of `npc_id`) of an events.jsonl."""
    events, bad = [], []
    seen: set[str] = set()
    for raw in data.decode("utf-8", "replace").splitlines():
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
        state = self._state(npc_id)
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
        if self._fingerprint(npc_id) != fingerprint:
            return replace(report, status="conflict", notes=("a memory file changed while it was consolidated; "
                                                             "nothing was written",))
        entry = log_entry(plan, old_core, now_minute=now_minute)
        if bad:
            entry += _bad_lines_entry(bad)
        self._replace(npc_id, plan.events, plan.core, entry)
        self._mark_consolidated(npc_id, newest)
        return replace(report, status="consolidated")

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int:
        """Remove the events `event_ids` (or, with `all`, every event and the core impressions too); how many events went.
        What is removed is backed up in consolidation.md first."""
        self._writable()
        check_npc_id(npc_id)
        return self._forget(npc_id, event_ids, all, "忘記")

    def _forget(self, npc_id: str, event_ids, everything: bool, title: str) -> int:
        state = self._state(npc_id)
        if state is None:
            return 0
        events, _bad, old_core, _through, _fingerprint = state
        wanted = set(event_ids or [])
        removed = list(events) if everything else [e for e in events if e.id in wanted]
        if not removed and not (everything and old_core):
            return 0
        kept = [] if everything else [e for e in events if e.id not in wanted]
        entry = reset_entry(title, removed=removed, old_core=old_core if everything else "")
        self._replace(npc_id, kept, "" if everything else None, entry, intents="" if everything else None)
        return len(removed)

    def reset_zone(self, zone_id: str) -> None:
        """Clear the memories that live in `zone_id` (the VENDOR tier, from the policy); others are untouched."""
        self._writable()
        if self.policy is None or not isinstance(zone_id, str):
            return
        for npc_id in self.policy.scoped_to(zone_id):
            self._forget(npc_id, None, True, f"區域重置：{zone_id}")

    # ------------------------------------------------------------------ what a store provides

    def _recallable(self, npc_id: str) -> dict[str, MemoryEvent]:
        return {e.id: e for e in self._ledger(npc_id) if e.recallable}


def _bad_lines_entry(bad: list[str]) -> str:
    from .consolidation import _fence
    return f"### 改前備份：無法讀取、已移出事件帳的行（{len(bad)}）\n{_fence(chr(10).join(bad), 'text')}\n\n"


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


class SqliteStore(_StoreLogic):
    """The memories of a save, one directory per NPC below `<save>/memory/` (see the module docstring). `save_dir` is a
    path (opened, and made when missing) or an open SaveRoot (shared, not closed here). With `read_only` nothing is
    ever written: a path is opened, never made (OSError when it is not there), every write raises MemoryRuleError, and
    each NPC's index is built in memory from its events.jsonl. Close the store when done."""

    _fts5: bool | None = None
    _warned = False

    def __init__(self, save_dir, *, policy: TierPolicy | None = None, read_only: bool = False):
        self.read_only = read_only
        if isinstance(save_dir, SaveRoot):
            self.root, self._owned = save_dir, False
        else:
            self.root, self._owned = SaveRoot.open(save_dir, create=not read_only), True
        self.policy = policy
        self._connections: dict[str, sqlite3.Connection] = {}
        self._dirs: dict[str, str] = {}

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

    def _read(self, rel: str, name: str, limit: int) -> bytes:
        try:
            return self.root.read_bytes(f"{rel}/{name}", limit=limit)
        except FileNotFoundError:
            return b""

    def _ledger_bytes(self, rel: str) -> bytes:
        return self._read(rel, LEDGER, MAX_LEDGER_BYTES)

    # ------------------------------------------------------------------ the index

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

    def _connect(self, npc_id: str, rel: str) -> sqlite3.Connection:
        connection = self._connections.get(npc_id)
        if connection is None:
            where = ":memory:" if self.read_only else self.root.sqlite_path(f"{rel}/{INDEX}")    # read only: a private index
            connection = sqlite3.connect(where, timeout=2.0, isolation_level=None)
            try:
                connection.execute("PRAGMA journal_mode=MEMORY")       # no journal file next to the index
                connection.execute("PRAGMA temp_store=MEMORY")
                try:
                    connection.execute("PRAGMA trusted_schema=OFF")
                except sqlite3.DatabaseError:
                    pass
            except BaseException:
                connection.close()
                raise
            self._connections[npc_id] = connection
        return connection

    def _meta(self, connection: sqlite3.Connection) -> dict[str, str]:
        try:
            return dict(connection.execute("SELECT key, value FROM meta").fetchall())
        except sqlite3.DatabaseError:
            return {}

    def _index(self, npc_id: str, rel: str) -> sqlite3.Connection:
        """The NPC's index, rebuilt first when it does not match events.jsonl (or cannot be read at all)."""
        data = self._ledger_bytes(rel)
        digest = hashlib.sha256(data).hexdigest()
        try:
            connection = self._connect(npc_id, rel)
            meta = self._meta(connection)
            current = (meta.get("schema") == INDEX_SCHEMA and meta.get("source") == digest
                       and meta.get("backend") == self._backend())
        except sqlite3.DatabaseError:
            connection, current = None, False
        if not current:
            connection = self._rebuild(npc_id, rel, data, digest)
        return connection

    def rebuild_index(self, npc_id: str) -> int:
        """Build the NPC's index again from events.jsonl; how many events it holds."""
        rel = self._dir(npc_id, create=False)
        if rel is None:
            return 0
        data = self._ledger_bytes(rel)
        connection = self._rebuild(npc_id, rel, data, hashlib.sha256(data).hexdigest())
        return connection.execute("SELECT count(*) FROM events").fetchone()[0]

    def _rebuild(self, npc_id: str, rel: str, data: bytes, digest: str) -> sqlite3.Connection:
        previous: dict[str, str] = {}
        try:
            connection = self._connect(npc_id, rel)
            previous = self._meta(connection)
            self._create(connection, drop=True)
        except sqlite3.DatabaseError:                 # not a database we can use: made again from nothing
            stale = self._connections.pop(npc_id, None)
            if stale is not None:
                stale.close()
            self._writable()                          # an index in memory is never unusable
            self.root.remove(f"{rel}/{INDEX}")
            connection = self._connect(npc_id, rel)
            self._create(connection, drop=True)
        events, _bad = parse_ledger(npc_id, data)
        backend = self._backend()
        connection.execute("BEGIN")
        try:
            for event in events:
                self._insert(connection, event, backend)
            numbers = [event_number(e.id) for e in events]
            following = max([int(previous.get("next", "1") or 1)] + [n + 1 for n in numbers])
            through = int(previous.get("consolidated", "0") or 0)
            connection.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                                   [("schema", INDEX_SCHEMA), ("source", digest), ("backend", backend),
                                    ("next", str(following)), ("consolidated", str(through)), ("vectors", "")])
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        return connection

    def _create(self, connection: sqlite3.Connection, drop: bool) -> None:
        if drop:
            for table in ("meta", "events", "events_fts", "events_chars", "vectors"):
                connection.execute(f"DROP TABLE IF EXISTS {table}")
        connection.execute("CREATE TABLE meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)")
        connection.execute("CREATE TABLE events (seq INTEGER PRIMARY KEY, id TEXT NOT NULL UNIQUE, world_minute INTEGER "
                           "NOT NULL, tokens TEXT NOT NULL, chars TEXT NOT NULL, line TEXT NOT NULL)")
        connection.execute("CREATE TABLE vectors (seq INTEGER PRIMARY KEY, vector BLOB NOT NULL)")
        if self.fts5_available():
            connection.execute("CREATE VIRTUAL TABLE events_fts USING fts5(tokens, tokenize = 'unicode61 remove_diacritics 0')")
            connection.execute("CREATE VIRTUAL TABLE events_chars USING fts5(chars, tokenize = 'unicode61 remove_diacritics 0')")

    @staticmethod
    def _insert(connection: sqlite3.Connection, event: MemoryEvent, backend: str) -> None:
        if not event.recallable:
            return
        seq, text, chars = event_number(event.id), " ".join(tokens(event.text)), " ".join(unigrams(event.text))
        connection.execute("INSERT INTO events (seq, id, world_minute, tokens, chars, line) VALUES (?, ?, ?, ?, ?, ?)",
                           (seq, event.id, event.world_minute, text, chars, event.line()))
        if backend == "fts5":
            connection.execute("INSERT INTO events_fts (rowid, tokens) VALUES (?, ?)", (seq, text))
            connection.execute("INSERT INTO events_chars (rowid, chars) VALUES (?, ?)", (seq, chars))

    # ------------------------------------------------------------------ what _StoreLogic asks for

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        self._writable()
        rel = self._dir(event.npc_id, create=True)
        connection = self._index(event.npc_id, rel)
        number = int(self._meta(connection).get("next", "1"))
        stored = replace(event, id=event_id(number))
        self.root.append(f"{rel}/{LEDGER}", stored.line().encode("utf-8"))
        digest = hashlib.sha256(self._ledger_bytes(rel)).hexdigest()
        connection.execute("BEGIN")
        try:
            self._insert(connection, stored, self._backend())
            connection.executemany("INSERT OR REPLACE INTO meta (key, value) VALUES (?, ?)",
                                   [("next", str(number + 1)), ("source", digest)])
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        return stored

    def _ledger(self, npc_id: str) -> list[MemoryEvent]:
        rel = self._dir(npc_id, create=False)
        return parse_ledger(npc_id, self._ledger_bytes(rel))[0] if rel is not None else []

    def events(self, npc_id: str) -> list[MemoryEvent]:
        """The NPC's ledger as it is on disk (the lines that are events of this NPC)."""
        return self._ledger(npc_id)

    def _recallable(self, npc_id: str) -> dict[str, MemoryEvent]:
        rel = self._dir(npc_id, create=False)
        if rel is None:
            return {}
        connection = self._index(npc_id, rel)
        rows = connection.execute("SELECT line FROM events ORDER BY seq").fetchall()
        return {e.id: e for e in (MemoryEvent.from_json(json.loads(line)) for (line,) in rows)}

    def core(self, npc_id: str) -> str:
        rel = self._dir(npc_id, create=False)
        return self._read(rel, CORE, MAX_CORE_BYTES).decode("utf-8", "replace") if rel is not None else ""

    def log(self, npc_id: str) -> str:
        rel = self._dir(npc_id, create=False)
        return self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") if rel is not None else ""

    def _keyword(self, npc_id: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        """The keyword scores of `wanted`: the pairs table for most tokens, the characters table for the tokens that are
        one CJK character (`theseed.memory.ranking.keyword_scores`), summed."""
        rel = self._dir(npc_id, create=False)
        connection = self._index(npc_id, rel)
        words, singles = split_query(wanted)
        fts5 = self._backend() == "fts5"
        parts = [self._fts5_scores(connection, table, column, part) if fts5
                 else self._like_scores(connection, column, part)
                 for table, column, part in (("events_fts", "tokens", words), ("events_chars", "chars", singles)) if part]
        return combine(*parts)

    @staticmethod
    def _fts5_scores(connection: sqlite3.Connection, table: str, column: str, wanted: list[str]) -> dict[str, float]:
        match = " OR ".join(f'"{t}"' for t in wanted)
        rows = connection.execute(f"SELECT e.id, -bm25({table}) FROM {table} JOIN events e ON e.seq = {table}.rowid "
                                  f"WHERE {table} MATCH ?", (match,)).fetchall()
        return {key: score for key, score in rows if score > 0}

    @staticmethod
    def _like_scores(connection: sqlite3.Connection, column: str, wanted: list[str]) -> dict[str, float]:
        clauses = " OR ".join(f"(' ' || {column} || ' ') LIKE ?" for _ in wanted)
        hits = {key for (key,) in connection.execute(f"SELECT id FROM events WHERE {clauses}",
                                                     [f"% {t} %" for t in wanted]).fetchall()}
        rows = connection.execute(f"SELECT id, {column} FROM events").fetchall()
        scores = bm25(wanted, {key: text.split() for key, text in rows})
        return {key: score for key, score in scores.items() if key in hits}

    def _vectors(self, npc_id: str, version: tuple, events: dict[str, MemoryEvent], model) -> dict[str, list[float]]:
        rel = self._dir(npc_id, create=False)
        connection = self._index(npc_id, rel)
        stamp = f"{version[0]}\n{version[1]}"
        if self._meta(connection).get("vectors") != stamp:             # another model or size: rebuilt, never mixed
            connection.execute("BEGIN")
            connection.execute("DELETE FROM vectors")
            connection.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('vectors', ?)", (stamp,))
            connection.execute("COMMIT")
        held = {}
        for seq, blob in connection.execute("SELECT seq, vector FROM vectors").fetchall():
            held[event_id(seq)] = array.array("d", blob).tolist()
        missing = [key for key in events if key not in held]
        for start in range(0, len(missing), EMBED_BATCH):
            batch = missing[start:start + EMBED_BATCH]
            made = model.embed([events[k].text for k in batch])
            connection.execute("BEGIN")
            for key, vector in zip(batch, made):
                if len(vector) != version[1]:
                    connection.execute("ROLLBACK")
                    raise ValueError("the embedding changed size between calls")
                held[key] = list(vector)
                connection.execute("INSERT OR REPLACE INTO vectors (seq, vector) VALUES (?, ?)",
                                   (event_number(key), array.array("d", vector).tobytes()))
            connection.execute("COMMIT")
        return held

    def _files(self, rel: str) -> tuple[bytes, bytes, bytes]:
        return (self._ledger_bytes(rel), self._read(rel, CORE, MAX_CORE_BYTES), self._read(rel, LOG, MAX_LOG_BYTES * 2))

    def _state(self, npc_id: str):
        rel = self._dir(npc_id, create=False)
        if rel is None:
            return None
        ledger, core, log = self._files(rel)
        events, bad = parse_ledger(npc_id, ledger)
        connection = self._index(npc_id, rel)
        through = int(self._meta(connection).get("consolidated", "0") or 0)
        fingerprint = tuple(hashlib.sha256(part).hexdigest() for part in (ledger, core, log))
        return events, bad, core.decode("utf-8", "replace"), through, fingerprint

    def _fingerprint(self, npc_id: str):
        rel = self._dir(npc_id, create=False)
        return tuple(hashlib.sha256(part).hexdigest() for part in self._files(rel)) if rel is not None else None

    def _mark_consolidated(self, npc_id: str, newest: int) -> None:
        rel = self._dir(npc_id, create=False)
        connection = self._index(npc_id, rel)
        through = max(int(self._meta(connection).get("consolidated", "0") or 0), newest)
        connection.execute("INSERT OR REPLACE INTO meta (key, value) VALUES ('consolidated', ?)", (str(through),))

    def _replace(self, npc_id: str, events: list[MemoryEvent], core: str | None, entry: str, intents=None) -> None:
        """The pre-change backup goes to consolidation.md first, then the ledger and the core are replaced atomically and
        the index is rebuilt from the new ledger."""
        rel = self._dir(npc_id, create=False)
        log = self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") + entry
        if len(log.encode("utf-8")) > MAX_LOG_BYTES:            # the oldest entries go first, whole
            entries = [part for part in LOG_ENTRY_RE.split(log) if part.startswith("## ")]
            while len(entries) > 1 and len((LOG_TRIMMED + "".join(entries)).encode("utf-8")) > MAX_LOG_BYTES:
                entries.pop(0)
            log = LOG_TRIMMED + "".join(entries)
        self.root.write_atomic(f"{rel}/{LOG}", log.encode("utf-8"))
        self.root.write_atomic(f"{rel}/{LEDGER}", "".join(e.line() for e in events).encode("utf-8"))
        if core is not None:
            self.root.write_atomic(f"{rel}/{CORE}", core.encode("utf-8"))
        if intents is not None:
            self.root.write_atomic(f"{rel}/{INTENTS}", intents.encode("utf-8"))
        self._index(npc_id, rel)

    def close(self) -> None:
        for connection in self._connections.values():
            connection.close()
        self._connections.clear()
        if self._owned:
            self.root.close()

    def __enter__(self) -> "SqliteStore":
        return self

    def __exit__(self, *exc) -> None:
        self.close()
