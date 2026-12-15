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

The world save is the commit point (`theseed.session.save`): `discard_after(turn)` brings every NPC of the store back to
the world save of `turn`, the events of a later turn and the inferences resting on them discarded under the NPC's lock
(the counter kept past their ids, the core impressions rebuilt from what is left by the rules, a backup in
consolidation.md, `consolidation.plan_rewind`); an NPC that could not be brought back is refused (MemoryRuleError) until
it can be, every operation on it trying again first. A read-only store writes nothing: it shows every NPC as that would
leave it. Every change writes core.md before events.jsonl, the new core resting only on events the new ledger keeps,
so a change that stops part way never leaves a core resting on what the ledger lost; a return and a forget take a core
that cites an id the ledger does not hold as work to do.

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
import errno
import hashlib
import json
import re
import sqlite3
import threading
import warnings
from array import array
from collections import Counter
from dataclasses import dataclass, field, replace
from typing import Protocol, runtime_checkable

from theseed.core.errors import BudgetSpent
from theseed.core.ids import NAME_RE
from theseed.core.text import json_nesting_exceeds
from theseed.fs.saves import SaveRoot

from .consolidation import (NOT_USED, cited, dependents, log_entry, model_core, plan_consolidation, plan_rewind,
                            reset_entry, shown_core, without_events)
from .events import (ConsolidationReport, MemoryConflict, MemoryEvent, MemoryRuleError, RecallBudgetSpent, RecallQuery,
                     Recalled, Recollection, check_minute, event_id, event_number)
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
MAX_VECTOR_EVENTS = 256          # events of one recall compared by vector: the best by keyword, then the newest
MAX_VECTOR_CELLS = 1 << 20       # numbers of vectors an NPC holds (8 MiB): fewer events are compared when they are long
MAX_VECTOR_DIMENSIONS = 16_384   # numbers of one vector
MAX_MEMORY_ENTRIES = 4096        # entries of one directory of memory/ that are listed
MAX_RETURN_ENTRIES = 4 * MAX_MEMORY_ENTRIES     # entries one return to a save lists in all (`_places`)
COUNTER = "next_id"
MAX_EVENT_NUMBER = 999_999_999                             # e- and nine digits
#: The counter as it is written: a number and a line feed, from 1 to one past the last id (every id given).
COUNTER_RE = re.compile(r"\A([1-9][0-9]{0,8}|1000000000)\n?\Z")
LOG_ENTRY_RE = re.compile(r"(?m)^(?=## (?:整理：|忘記|區域重置：|回到存檔：))")
WINDOWS_DEVICE_STEMS = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)}
                                 | {f"LPT{i}" for i in range(1, 10)})
ZONES_DIR = "zones"              # memory/zones/<zone_id>/<npc_id>/: the memory a zone owns (VENDOR)
MAKERS = "memory/.lock"          # what every directory of memory/ is made under (never written)
_FULL = ("{where} holds as many entries as a store lists ({limit}): no directory is made in it (a store opened later "
         "could not read it)")


@runtime_checkable
class MemoryStore(Protocol):
    """What the engine asks of a memory store (TDD §6.8). `record` keeps an event (and returns it with the id the store
    gave it, or None when the NPC's tier keeps nothing); `recall` ranks an NPC's memories for a query; `core` is its core
    impressions; `consolidate` runs at the end of its day (`half_life`, the world minutes after which a memory weighs
    half when the ledger is trimmed, is optional: the session passes the world's day length to a store that takes it);
    `forget` removes events (or all of them); `reset_zone` clears the memories that live in one zone (VENDOR). Not part
    of the contract, but asked for when a store has it: `discard_after(turn, *, half_life)`, which brings the memory back
    to the world save of `turn` (the session calls it when it is set to a saved state, and when a world save fails)."""

    def record(self, event: MemoryEvent): ...

    def recall(self, npc_id: str, query: RecallQuery) -> list[Recalled]: ...

    def core(self, npc_id: str) -> str: ...

    def consolidate(self, npc_id: str, *, now_minute: int, models=None, half_life: int = 1440) -> ConsolidationReport: ...

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int: ...

    def reset_zone(self, zone_id: str) -> None: ...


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
    """The NPC whose memory lives at `place` (its last component)."""
    return place.rsplit("/", 1)[-1]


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
            if json_nesting_exceeds(raw):
                raise ValueError("nesting is too deep")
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
    """What both stores share: the rules of recording, recall, consolidation, forgetting, zone resets and the return to
    a save. A store provides the persistence (`_ledger`, `_append_event`, `_replace`, `_keyword`, `_vectors`, `_state`,
    `_fingerprint`, `_places`, `_zone_places`) and what it has not yet brought back to a save: `_behind`, the places a
    return could not bring back, `_unlisted`, the returns since the last one that listed every place that could not,
    and `_reached`, how many of those each place has been brought back for."""

    policy: TierPolicy | None = None

    def _writable(self) -> None:
        """Raise MemoryRuleError when this store may not be written (a read-only SqliteStore)."""

    def _pending(self, place: str) -> tuple[int, int] | None:
        """The save (turn, half_life) the place must still be brought back to before it is used, None when it is not
        behind: the earliest of the one a return could not bring it back to (`_behind`) and of the returns that could not
        list every place since it was last brought back (`_unlisted` past `_reached`)."""
        owed = list(self._unlisted[self._reached.get(place, 0):])
        if place in self._behind:
            owed.append(self._behind[place])
        return min(owed, key=lambda due: due[0]) if owed else None

    def _place(self, npc_id: str) -> str:
        """Where the NPC's memory lives (`_where`), once it is known to hold nothing newer than the save the store was
        last brought back to (`discard_after`): every operation of a store on an NPC starts here. An NPC whose memory
        could not be brought back then (a failure of its own, or a return that could not list every place of the
        memory) is brought back now, once, to the earliest save it was not brought back for, or MemoryRuleError: it is
        never read or written while it may remember a turn the save does not hold."""
        place = self._where(npc_id)
        due = self._pending(place)
        if due is not None:
            turn, half_life = due
            try:
                self._discard_place(place, turn, half_life)
            except Exception as failure:
                self._behind[place] = due
                self._reached[place] = len(self._unlisted)
                raise MemoryRuleError(f"the memory of {npc_id} may hold turns after the save (turn {turn}) and could not "
                                      f"be brought back to it ({_category(failure)}): it is not used until it can be") \
                    from None
            self._behind.pop(place, None)
            self._reached[place] = len(self._unlisted)
        return place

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
        place = self._place(npc_id)
        events = self._recallable(place)
        if not events:
            return Recollection()
        wanted = query_tokens(query.text)[:MAX_QUERY_TOKENS]
        relevance = dict(self._keyword(place, wanted, events)) if wanted else {}
        lanes = {key: ["keyword"] for key in relevance}
        notes: list[str] = []
        if _configured(query.embedding):
            try:
                similarity = self._similarity(place, query, events, relevance)
            except RecallBudgetSpent as spent:    # a budget would be passed: the first lane's answer stands
                notes.append(f"（記憶：向量召回超過上限（{spent.what}），只用關鍵字）")
                similarity = None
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

    def _similarity(self, place: str, query: RecallQuery, events: dict[str, MemoryEvent],
                    relevance: dict[str, float]) -> dict[str, float]:
        """The cosine similarity of the query's vector to the vectors of at most MAX_VECTOR_EVENTS events (the best by
        keyword relevance, then the newest), and no more than an NPC may hold of MAX_VECTOR_CELLS numbers; every
        embedding call asked of the query's budget first. RecallBudgetSpent when a budget would be passed."""
        model, budget = query.embedding, query.budget
        if budget is not None:
            budget.spend()
        (vector,) = model.embed([query.text])
        dimensions = len(vector)
        if not 1 <= dimensions <= MAX_VECTOR_DIMENSIONS:
            raise RecallBudgetSpent("向量維度")
        room = min(MAX_VECTOR_EVENTS, MAX_VECTOR_CELLS // dimensions)
        chosen = sorted(events, key=lambda k: (relevance.get(k, 0.0), events[k].world_minute, event_number(k)),
                        reverse=True)[:room]
        info = model.capabilities()
        version = (str(getattr(info, "model_id", "")), dimensions)
        vectors = self._vectors(place, version, events, chosen, model, budget)
        return {key: cosine(vector, vectors[key]) for key in chosen if key in vectors}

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
        change in between is a conflict, and nothing is written. `now_minute` is a world minute the memory holds
        (`check_minute`)."""
        self._writable()
        check_npc_id(npc_id)
        check_minute(now_minute)
        rule = rule_for(self.policy, npc_id)
        if not rule.records:
            return ConsolidationReport(npc_id, "not_kept")
        place = self._place(npc_id)
        with self._changing(place) as present:
            state = self._state(place) if present else None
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
                self._mark_consolidated(place, newest)
                return report
            entry = log_entry(plan, old_core, now_minute=now_minute, bad=bad, limit=MAX_ENTRY_BYTES)
            if self._fingerprint(place) != fingerprint:      # compared again, inside the lock, right before replacing
                return replace(report, status="conflict", notes=(CONFLICT,))
            self._replace(place, plan.events, plan.core, entry, before=events)
            self._mark_consolidated(place, newest)
            return replace(report, status="consolidated")

    def forget(self, npc_id: str, *, event_ids: list[str] | None = None, all: bool = False) -> int:
        """Remove the events `event_ids` (or, with `all`, every event and the core impressions too); how many events went.
        What rests on a forgotten event goes with it: an inferred event citing it, and every line of the core
        impressions that cites one of them. What is removed is backed up in consolidation.md first. A file changed
        meanwhile by something that took no lock raises MemoryConflict, and nothing is forgotten."""
        self._writable()
        return self._forget(self._place(npc_id), event_ids, all, "忘記")

    def _forget(self, place: str, event_ids, everything: bool, title: str) -> int:
        with self._changing(place) as present:
            state = self._state(place) if present else None
            if state is None:
                return 0
            events, bad, old_core, _through, fingerprint = state
            wanted = {e.id for e in events} if everything else dependents(events, set(event_ids or []))
            removed = [e for e in events if e.id in wanted]
            stray = cited(old_core) - {e.id for e in events}     # lines resting on what the ledger lost: work too
            if not removed and not stray and not (everything and old_core):
                return 0
            kept = [e for e in events if e.id not in wanted]
            core = "" if everything else without_events(old_core, wanted | stray)
            changed = core != old_core
            entry = reset_entry(title, removed=removed, old_core=old_core if changed else "", limit=MAX_ENTRY_BYTES,
                                bad=bad)                      # the ledger is written without them: backed up
            if self._fingerprint(place) != fingerprint:      # compared again, inside the lock, right before replacing
                raise MemoryConflict(CONFLICT)
            self._replace(place, kept, core if changed or everything else None, entry,
                          intents="" if everything else None, before=events)
            return len(removed)

    def reset_zone(self, zone_id: str) -> None:
        """Clear the memories that live in `zone_id`: every NPC kept under that zone (`zones/<zone_id>/`, the VENDOR
        tier), known to this store's policy or not; others are untouched. A file changed meanwhile raises MemoryConflict
        for that NPC (the NPCs before it are cleared)."""
        self._writable()
        check_zone_id(zone_id)
        for place in self._zone_places(zone_id):
            self._forget(place, None, True, f"區域重置：{zone_id}")
            self._behind.pop(place, None)                    # nothing of it is left to bring back
            self._reached[place] = len(self._unlisted)

    # ------------------------------------------------------------------ the world save is the commit point

    def discard_after(self, turn: int, *, half_life: int = 1440) -> int:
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
        lists. Each place is brought back to the earliest save it was not brought back for. A read-only store writes
        nothing: from then on it shows every NPC as it would be once brought back."""
        _check_return(turn, half_life)
        places, complete = self._places()
        if not complete:                          # what was not listed is brought back when it is used
            self._unlisted.append((turn, half_life))
        gone, failed = 0, 0
        for place, usable in places:
            due = min([(turn, half_life)] + [d for d in [self._pending(place)] if d is not None], key=lambda d: d[0])
            if not usable:                        # refused whenever it is used: it waits, and is never walked to here
                self._behind[place] = due
                self._reached[place] = len(self._unlisted)
                failed += 1
                continue
            try:
                gone += self._discard_place(place, *due)
            except Exception:                     # this NPC waits, refused, until it can be brought back
                self._behind[place] = due
                failed += 1
            else:
                self._behind.pop(place, None)
            self._reached[place] = len(self._unlisted)
        if complete:                              # every place was listed: nothing is owed for an unlisted one
            self._unlisted.clear()
            self._reached.clear()
        if failed or not complete:
            raise MemoryRuleError((f"the memory kept in {failed} place(s) could not be brought back to the save of turn "
                                   f"{turn}: it is not used until it can be" if failed else
                                   f"some places of the memory could not be listed: each is brought back to the save of "
                                   f"turn {turn} before it is used, or not used until it can be")
                                  + ("; some places could not be listed either" if failed and not complete else ""))
        return gone

    def _discard_place(self, place: str, turn: int, half_life: int) -> int:
        """`discard_after` for the NPC kept at `place`: how many events went."""
        with self._changing(place) as present:
            state = self._state(place) if present else None
            if state is None:
                return 0
            events, bad, old_core, _through, fingerprint = state
            plan = plan_rewind(_npc(place), events, old_core, self._owner_rule(place), turn, half_life=half_life)
            if plan is None:
                return 0
            kept, removed, core = plan
            entry = reset_entry(f"回到存檔：第 {turn} 回合", removed=removed,
                                old_core=old_core if core is not None else "", limit=MAX_ENTRY_BYTES, bad=bad)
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
            mine = self._where(npc_id) == place
        except MemoryRuleError:
            return None
        return rule_for(self.policy, npc_id) if mine else None

    # ------------------------------------------------------------------ what a store provides

    def _recallable(self, place: str) -> dict[str, MemoryEvent]:
        return {e.id: e for e in self._ledger(place) if e.recallable}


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


def _embedded(cache: dict, events: dict[str, MemoryEvent], keys: list[str], model, dimensions: int,
              budget) -> dict[str, array]:
    """The vectors of the events `keys` (of `events`): from `cache` (id -> (text, vector)) when it holds one made of the
    same text, else made now in batches of EMBED_BATCH, every call asked of `budget` first. The cache holds at most
    MAX_VECTOR_CELLS numbers: the vectors of other events go first, the oldest first (the caller asks for no more than
    fit). Each vector is kept as 8-byte floats."""
    held = {key: vector for key in keys for text, vector in [cache.get(key, ("", None))]
            if vector is not None and events[key].text == text}
    missing = [key for key in keys if key not in held]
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
            held[key] = array("d", vector)
            cache[key] = (events[key].text, held[key])
    return held


class InMemoryStore(_StoreLogic):
    """Every NPC's memory in this process only (tests, tools): the same rules as SqliteStore, nothing on disk."""

    def __init__(self, *, policy: TierPolicy | None = None):
        self.policy = policy
        self._behind: dict[str, tuple[int, int]] = {}    # NPCs not yet brought back to a save (`discard_after`)
        self._unlisted: list[tuple[int, int]] = []
        self._reached: dict[str, int] = {}
        self._events: dict[str, list[MemoryEvent]] = {}
        self._cores: dict[str, str] = {}
        self._logs: dict[str, str] = {}
        self._next: dict[str, int] = {}
        self._through: dict[str, int] = {}
        self._vector_store: dict[str, tuple[tuple, dict[str, list[float]]]] = {}

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        place = self._place(event.npc_id)
        number = max(self._next.get(place, 1), _top(self._events.get(place, [])) + 1)
        if number > MAX_EVENT_NUMBER:
            raise MemoryRuleError(f"every event id of {event.npc_id} has been given (up to e-{MAX_EVENT_NUMBER}): "
                                  "nothing more is recorded for it")
        stored = replace(event, id=event_id(number))
        self._events.setdefault(place, []).append(stored)
        self._next[place] = number + 1
        return stored

    def _ledger(self, place: str) -> list[MemoryEvent]:
        return list(self._events.get(place, []))

    def events(self, npc_id: str) -> list[MemoryEvent]:
        return self._ledger(self._place(npc_id))

    def core(self, npc_id: str) -> str:
        """The NPC's core impressions as a store hands them out (`consolidation.shown_core`: never believed as kept)."""
        place = self._place(npc_id)
        events = [e for e in self._events.get(place, []) if e.recallable]
        return shown_core(self._cores.get(place, ""), {e.id: e for e in events},
                          {e.id for e in self._events.get(place, [])})

    def log(self, npc_id: str) -> str:
        return self._logs.get(self._place(npc_id), "")

    def _zone_places(self, zone_id: str) -> list[str]:
        prefix = f"{ZONES_DIR}/{zone_id}/"
        return sorted(p for p in set(self._events) | set(self._cores) if p.startswith(prefix))

    def _places(self) -> tuple[list[tuple[str, bool]], bool]:
        return [(place, True) for place in sorted(set(self._events) | set(self._cores))], True

    def _keyword(self, place: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        return keyword_scores(wanted, {key: e.text for key, e in events.items()})

    def _vectors(self, place: str, version: tuple, events: dict[str, MemoryEvent], keys: list[str], model,
                 budget) -> dict[str, array]:
        held_version, cache = self._vector_store.get(place, (None, {}))
        if held_version != version:                      # another model or size: rebuilt, never mixed
            cache = {}
        self._vector_store[place] = (version, cache)
        return _embedded(cache, events, keys, model, version[1], budget)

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
                 before: list[MemoryEvent]) -> None:
        self._next[place] = max(self._next.get(place, 1), _top(before) + 1)      # what goes is never given again
        self._logs[place] = trim_log(self._logs.get(place, "") + entry)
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
        self._behind: dict[str, tuple[int, int]] = {}    # NPCs not yet brought back to a save (`discard_after`)
        self._unlisted: list[tuple[int, int]] = []       # returns that could not list every place (`_pending`)
        self._reached: dict[str, int] = {}
        self._shown: tuple[int, int] | None = None       # read only: the save's turn every NPC is shown as of
        self._views: dict[str, tuple] = {}

    def _writable(self) -> None:
        if self.read_only:
            raise MemoryRuleError("this memory store is read only: nothing is recorded, consolidated or forgotten")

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
            if self.root.kind(MAKERS) is None and len(self._listing("memory")) + 1 > MAX_MEMORY_ENTRIES:
                raise MemoryRuleError(_FULL.format(where="memory", limit=MAX_MEMORY_ENTRIES))   # no room for the lock
            with self.root.lock(MAKERS):
                rel = self._walk(place, make=True)
        if rel is not None:
            self._dirs[place] = rel
        return rel

    def _walk(self, place: str, *, make: bool) -> str | None:
        """`memory/<place>`, each directory on the way listed and checked (`_dir`); a missing one None, or, with `make`
        (the caller holds the makers' lock, memory/.lock, so the listing it is made after stays true), made when the
        directory it goes in holds fewer than MAX_MEMORY_ENTRIES entries, the lock file counted (MemoryRuleError
        otherwise: a store opened later lists every directory of memory/ in full). The NPC's files are made with its
        directory."""
        parent, made = "memory", False
        for part in place.split("/"):
            entries = self._listing(parent)
            if any(e.name != part and e.name.casefold() == part.casefold() for e in entries):
                raise MemoryRuleError("two ids that differ only in case cannot keep memories apart on every file system")
            found = next((e for e in entries if e.name == part), None)
            if found is None:
                if not make:
                    return None
                if len(entries) + 1 > MAX_MEMORY_ENTRIES:
                    raise MemoryRuleError(_FULL.format(where=parent, limit=MAX_MEMORY_ENTRIES))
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
        NPC id (anything else there is no NPC's memory, and is left as it is)."""
        return [f"{ZONES_DIR}/{zone_id}/{entry.name}" for entry in self._listing(f"memory/{ZONES_DIR}/{zone_id}")
                if entry.kind == "dir" and _is_npc_id(entry.name)]

    def _places(self) -> tuple[list[tuple[str, bool]], bool]:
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
                entries = self._listing(rel, min(MAX_MEMORY_ENTRIES, room))
            except (MemoryRuleError, OSError):
                complete = False
                return []
            room -= len(entries)
            return entries

        def named(entries, is_id) -> list[tuple[str, bool]]:
            """(name, checked) of the directories of `entries` named by an id: checked when no sibling's name differs
            from it only in case."""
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

    def discard_after(self, turn: int, *, half_life: int = 1440) -> int:
        """See `_StoreLogic.discard_after`. A read-only store writes nothing: from then on it shows every NPC (its
        ledger, its index, its core impressions) as `discard_after` would leave it, computed in memory; 0."""
        if not self.read_only:
            return super().discard_after(turn, half_life=half_life)
        _check_return(turn, half_life)
        with self._mutex:
            self._shown, self._views = (turn, half_life), {}
            for place in list(self._indexes):                # built from what the files say: built again
                self._discard(place)
        return 0

    def _view(self, rel: str) -> tuple[bytes, bytes]:
        """(the ledger, the core) of the NPC directory `rel` as the store shows them: the files as they are, or, once a
        read-only store was brought back to a save (`discard_after`), as `plan_rewind` makes them (kept by the digest of
        what the files say)."""
        ledger, core = self._read(rel, LEDGER, MAX_LEDGER_BYTES), self._read(rel, CORE, MAX_CORE_BYTES)
        if self._shown is None:
            return ledger, core
        place = rel[len("memory/"):]
        turn, half_life = self._shown
        rule = self._owner_rule(place)
        key = (hashlib.sha256(ledger).hexdigest(), hashlib.sha256(core).hexdigest(), rule)
        with self._mutex:
            held = self._views.get(place)
            if held is not None and held[0] == key:
                return held[1]
            events, _bad = parse_ledger(_npc(place), ledger)
            plan = plan_rewind(_npc(place), events, core.decode("utf-8", "replace"), rule, turn, half_life=half_life)
            if plan is not None:
                kept, _removed, new_core = plan
                ledger = "".join(e.line() for e in kept).encode("utf-8")
                core = new_core.encode("utf-8") if new_core is not None else core
            self._views[place] = (key, (ledger, core))
            return ledger, core

    def _listing(self, rel: str, limit: int | None = None):
        """The entries of a directory of memory/, at most `limit` of them (MAX_MEMORY_ENTRIES unless given;
        MemoryRuleError past that: the listing stops there, nothing more of it is read)."""
        limit = MAX_MEMORY_ENTRIES if limit is None else limit
        try:
            return self.root.listdir(rel, limit=limit)
        except BudgetSpent:
            raise MemoryRuleError(f"{rel} holds more than {limit} entries: it is not read") from None

    @contextlib.contextmanager
    def _changing(self, place: str, *, create: bool = False):
        """The NPC's lock held while the block changes its files; yields its directory (None when it has none and
        `create` is not set: nothing is made, and nothing is locked)."""
        rel = self._dir(place, create=create)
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
        return self._view(rel)[0] if self._shown is not None else self._read(rel, LEDGER, MAX_LEDGER_BYTES)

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
        if held is not None and held.digest == digest:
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
        ids, top, searchable = set(), index.top, {}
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
                seq, text, chars = event_number(event.id), " ".join(tokens(event.text)), " ".join(unigrams(event.text))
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
        index.ids |= ids                                 # published once the rows are committed, never before
        index.top = top
        index.events.update(searchable)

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
            raise MemoryRuleError(f"the id counter of {_npc(rel)} cannot be read "
                                  f"({failure.strerror or type(failure).__name__}): nothing is changed until it can be") \
                from None
        try:
            found = COUNTER_RE.match(data.decode("ascii"))
        except UnicodeDecodeError:
            found = None
        return int(found.group(1)) if found else None

    def _hold_ids(self, rel: str, before: list[MemoryEvent]) -> None:
        """Before a change removes events (the caller holds the NPC's lock): the counter made one past every id of
        `before`, the validated ledger as it is before the change, and written, unless it says so already. An id that is
        removed is then never given again, by this store or one opened later, whatever the ledger becomes."""
        top = _top(before)
        counter = self._counter(rel)
        if counter is None or counter <= top:
            self.root.write_atomic(f"{rel}/{COUNTER}", f"{top + 1}\n".encode("ascii"))

    def _held(self, place: str, events: dict) -> _Index:
        """The index whose events `events` are (what `_recallable` just handed out), or the NPC's index as of now."""
        held = self._indexes.get(place)
        if held is not None and held.events is events:
            return held
        return self._index(place, self._dir(place, create=False))

    def rebuild_index(self, npc_id: str) -> int:
        """Build the NPC's index again from events.jsonl; how many recallable events it holds."""
        place = self._place(npc_id)
        rel = self._dir(place, create=False)
        if rel is None:
            return 0
        with self._mutex:
            self._discard(place)
            return len(self._index(place, rel).events)

    # ------------------------------------------------------------------ what _StoreLogic asks for

    def _append_event(self, event: MemoryEvent) -> MemoryEvent:
        self._writable()
        place = self._place(event.npc_id)
        with self._changing(place, create=True) as rel:
            index = self._index(place, rel)                  # the ledger as it is now, read under the lock
            number = max(self._counter(rel) or 1, index.top + 1)
            if number > MAX_EVENT_NUMBER:
                raise MemoryRuleError(f"every event id of {event.npc_id} has been given (up to e-{MAX_EVENT_NUMBER}): "
                                      "nothing more is recorded for it")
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

    def _ledger(self, place: str) -> list[MemoryEvent]:
        rel = self._dir(place, create=False)
        return parse_ledger(_npc(place), self._ledger_bytes(rel))[0] if rel is not None else []

    def events(self, npc_id: str) -> list[MemoryEvent]:
        """The NPC's ledger as it is on disk (the lines that are events of this NPC)."""
        return self._ledger(self._place(npc_id))

    def _recallable(self, place: str) -> dict[str, MemoryEvent]:
        """The NPC's recallable events of the ledger, by id (the index's own: not to be changed)."""
        rel = self._dir(place, create=False)
        if rel is None:
            return {}
        return self._index(place, rel).events

    def core(self, npc_id: str) -> str:
        """The NPC's core impressions as a store hands them out (`consolidation.shown_core`): core.md is never
        believed as read, only as far as the ledger holds it."""
        place = self._place(npc_id)
        rel = self._dir(place, create=False)
        if rel is None:
            return ""
        core = self._view(rel)[1] if self._shown is not None else self._read(rel, CORE, MAX_CORE_BYTES)
        if not core:
            return ""
        with self._mutex:
            index = self._index(place, rel)
            return shown_core(core.decode("utf-8", "replace"), index.events, set(index.ids))

    def log(self, npc_id: str) -> str:
        rel = self._dir(self._place(npc_id), create=False)
        return self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") if rel is not None else ""

    def _keyword(self, place: str, wanted: list[str], events: dict[str, MemoryEvent]) -> dict[str, float]:
        """The keyword scores of `wanted`: the pairs table for most tokens, the characters table for the tokens that are
        one CJK character (`theseed.memory.ranking.keyword_scores`), summed; only for ids of `events`, and at most as
        many rows read as they are."""
        with self._mutex:
            index = self._held(place, events)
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

    def _vectors(self, place: str, version: tuple, events: dict[str, MemoryEvent], keys: list[str], model,
                 budget) -> dict[str, array]:
        """The vectors of the events `keys` (ids of the ledger only): the ones held for the same text and model, the
        others made now, in batches, within the NPC's cells (`_embedded`). Another model or size starts the cache
        afresh, never mixed."""
        with self._mutex:
            index = self._held(place, events)
        if index.stamp != version:
            index.stamp, index.vectors = version, {}
        return _embedded(index.vectors, events, keys, model, version[1], budget)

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
                 before: list[MemoryEvent]) -> None:
        """The pre-change backup goes to consolidation.md first, then the core and the ledger are replaced atomically,
        the core before the ledger (under the NPC's lock: the caller holds it). A change only takes events out of the
        ledger and lines out of the core, and the new core rests on events the new ledger keeps: a change that stops
        part way (a write refused, the process ended) leaves a core that rests on events the ledger on disk holds,
        never one that cites what the ledger lost, and the change is made again when it is tried again (a core that
        cites an id the ledger lacks is work for a return and a forget: `plan_rewind`, `_forget`). Every file is made
        and measured before any is written: one larger than it is read back with (the log past MAX_LOG_BYTES once its
        oldest entries are gone, the ledger past MAX_LEDGER_BYTES, the core past MAX_CORE_BYTES) raises
        MemoryRuleError and nothing is written, so the last readable state stays. Before the first file is written the
        counter is made one past every id of `before`, the ledger as it was before the change (`_hold_ids`): what this
        change removes is never given again. The index follows the ledger the next time it is asked, by its digest: a
        ledger that came out the same keeps its index (and the vectors held for it)."""
        rel = self._dir(place, create=False)
        log = trim_log(self._read(rel, LOG, MAX_LOG_BYTES * 2).decode("utf-8", "replace") + entry)   # oldest out first
        files = [(LOG, log.encode("utf-8"), MAX_LOG_BYTES)]
        if core is not None:
            files.append((CORE, core.encode("utf-8"), MAX_CORE_BYTES))
        if intents is not None:
            files.append((INTENTS, intents.encode("utf-8"), MAX_LEDGER_BYTES))
        files.append((LEDGER, "".join(e.line() for e in events).encode("utf-8"), MAX_LEDGER_BYTES))   # last
        for name, data, limit in files:
            if len(data) > limit:
                raise MemoryRuleError(f"{name} of {_npc(place)} would be {len(data)} bytes, more than it is read back with "
                                      f"({limit}): nothing was written")
        self._hold_ids(rel, before)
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
