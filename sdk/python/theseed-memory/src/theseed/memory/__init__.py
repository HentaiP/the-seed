"""The Seed SDK NPC memory: what an NPC lived through, kept in the save, recalled into the writer's request.

    store = SqliteStore("saves/one", policy=TierPolicy.from_zone(zone))      # or InMemoryStore()
    store.record(MemoryEvent(npc_id, world_minute, turn, "witnessed", "scene", "玩家點亮了淺灘的燈籠。", importance=8))
    store.recall(npc_id, RecallQuery("燈籠", now_minute=world.minute))      # [Recalled(event, score, lanes), ...]
    store.consolidate(npc_id, now_minute=world.minute)                      # at the end of the NPC's day

The principles: there is no hidden state (memory is files in the save, readable and editable); only the engine writes
events (`theseed.session` decides what is recorded, with what origin and importance; a model never writes memory); an
event's `origin` is a closed set (witnessed, narrated, told, inferred, authored): only what the engine itself confirmed
is witnessed, and what a model *narrated* or someone *told* an NPC never becomes a fact it holds; rules wrap the optional models (candidates are listed by the engine, answers outside them are refused);
consolidation happens when the NPC's day ends; and a memory failure never blocks a turn (the session goes on without
memory and says so in a note).

Modules: `ahead` (the vectors one turn recalls by), `events` (MemoryEvent, RecallQuery, Recalled, ConsolidationReport), `policy` (tiers: who remembers and how
much), `groups` (a shared world's memory: one group per audience), `ranking` (tokens, BM25, decay, cosine, the echo guard), `consolidation` (the rules version; the model version is an
interface that answers "not used"), `stores` (the MemoryStore contract, InMemoryStore, SqliteStore), `leased` (a memory as the writer of one save has it). This package uses
`theseed.core` and `theseed.fs` only: the optional models of the second recall lane (an Embedding, a Decision) come in
with the query and are used through their protocols.
"""

from .ahead import MAX_AHEAD_CALLS, MAX_AHEAD_CELLS, TurnVectors, Wanted
from .consolidation import (FACT_IMPORTANCE, IMPRESSION_IMPORTANCE, NOT_USED, accept_model_core, build_core, cited,
                            confirmed_problem, core_for_request, model_core, plan_consolidation, renumbered)
from .events import (AUDIENCE_RE, LINE_BREAKS, MAX_EMBEDDING_CALLS, MAX_TEXT_CHARS, ORIGIN_LABELS, ORIGINS, SPOKEN,
                     ConsolidationReport, MemoryConflict, MemoryEvent, MemoryRuleError, RecallBudget, RecallBudgetSpent,
                     RecallQuery, Recalled, Recollection, audience_visible)
from .leased import READS, WRITES, LeasedMemory, belongs, is_anothers
from .policy import TIER_RULES, TIERS, TierPolicy, TierRule, zone_id_of
from .ranking import bm25, cosine, decay, is_echo, keyword_scores, query_tokens, tokens, unigrams
from .stores import (InMemoryStore, MemoryStore, PreparedConsolidation, ReturnNotKept, SplitReport, SqliteStore, check_npc_id,
                     parse_ledger)

__all__ = ["AUDIENCE_RE", "ConsolidationReport", "FACT_IMPORTANCE", "IMPRESSION_IMPORTANCE", "InMemoryStore", "LINE_BREAKS", "LeasedMemory",
           "MAX_AHEAD_CALLS", "MAX_AHEAD_CELLS", "MAX_EMBEDDING_CALLS", "MAX_TEXT_CHARS",
           "MemoryConflict", "MemoryEvent", "MemoryRuleError", "MemoryStore", "NOT_USED", "ORIGINS", "ORIGIN_LABELS",
           "PreparedConsolidation", "READS", "RecallBudget", "RecallBudgetSpent", "RecallQuery",
           "Recalled", "Recollection", "ReturnNotKept", "SPOKEN", "SplitReport", "SqliteStore", "TIERS", "TIER_RULES", "TierPolicy", "TierRule", "TurnVectors", "WRITES", "Wanted",
           "accept_model_core", "audience_visible", "belongs", "bm25", "build_core", "check_npc_id", "cited", "confirmed_problem", "core_for_request", "cosine", "decay", "is_anothers", "is_echo",
           "keyword_scores", "model_core", "parse_ledger", "plan_consolidation", "query_tokens", "renumbered", "tokens", "unigrams",
           "zone_id_of"]
