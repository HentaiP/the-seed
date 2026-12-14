#!/usr/bin/env python3
"""Offline tests for theseed.memory: every rule of the NPC memory design, on both stores.

    python sdk/python/tests/test_memory.py
"""

from __future__ import annotations

import json
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import unittest
import warnings
from dataclasses import replace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.llm import FakeDecision, FakeEmbedding, UnconfiguredDecision  # noqa: E402
from theseed.memory import (FACT_IMPORTANCE, TIERS, InMemoryStore, MemoryEvent, MemoryRuleError, MemoryStore,  # noqa: E402
                            RecallQuery, SqliteStore, TierPolicy, accept_model_core, bm25, build_core, cited, is_echo,
                            keyword_scores, plan_consolidation, tokens, unigrams)
from theseed.memory import policy as POLICY  # noqa: E402
from theseed.memory import stores as STORES  # noqa: E402
from theseed.pack import load_zone  # noqa: E402
from theseed.pack.fields import PERSONA_TIERS  # noqa: E402

FERRY, WARDEN = "npc-mw-ferry-girl", "npc-mw-lamp-warden"
ZONE = load_zone(REPO / "kernel" / "runtime" / "examples" / "mistweir", "zones/zone-001")
POSIX = os.name == "posix"


def ev(text, origin="witnessed", kind="scene", minute=10, importance=3, npc=FERRY, **kw) -> MemoryEvent:
    return MemoryEvent(npc, minute, 1, origin, kind, text, importance=importance, **kw)


class Stores(unittest.TestCase):
    """Runs a test on an InMemoryStore and on a SqliteStore in a fresh save directory."""

    def stores(self, policy=None):
        base = Path(tempfile.mkdtemp(prefix="theseed-memory-"))
        self.addCleanup(shutil.rmtree, base, True)
        sqlite_store = SqliteStore(base / "save", policy=policy)
        self.addCleanup(sqlite_store.close)
        self.save = base / "save"
        return [("memory", InMemoryStore(policy=policy)), ("sqlite", sqlite_store)]


class EventRuleTests(unittest.TestCase):
    def test_origin_is_a_closed_set(self):
        for origin in ("witnessed", "told", "authored"):
            ev("燈亮了。", origin=origin)
        ev("她信任玩家。", origin="inferred", evidence=("e-000001",))
        for origin in ("rumor", "model", "", None, "WITNESSED"):
            with self.subTest(origin=origin), self.assertRaises(MemoryRuleError):
                ev("燈亮了。", origin=origin)

    def test_an_inferred_event_cites_evidence_and_only_it_does(self):
        with self.assertRaises(MemoryRuleError):
            ev("她信任玩家。", origin="inferred")
        with self.assertRaises(MemoryRuleError):
            ev("燈亮了。", evidence=("e-000001",))
        with self.assertRaises(MemoryRuleError):
            ev("她信任玩家。", origin="inferred", evidence=("not-an-id",))

    def test_every_field_is_checked(self):
        bad = [dict(importance=0), dict(importance=11), dict(importance=True), dict(minute=-1), dict(npc="../x"),
               dict(npc="a/b"), dict(kind="Scene!"), dict(flags=("bad flag",)), dict(actors=("a b",)),
               dict(supersedes="x"), dict(recalled="no"), dict(id="7")]
        for change in bad:
            with self.subTest(change=change), self.assertRaises(MemoryRuleError):
                ev("燈亮了。", **change)
        for text in ("", "   ", "\u200b\u200b", "x" * 501, "a" + chr(0xD800)):
            with self.subTest(text=text[:10]), self.assertRaises(MemoryRuleError):
                ev(text)

    def test_an_event_round_trips_through_its_line(self):
        event = replace(ev("玩家說：「燈呢？」", origin="told", kind="utterance", actors=("player", FERRY),
                           flags=("mw_shallows_relit",), importance=4), id="e-000042")
        data = json.loads(event.line())
        self.assertEqual(list(data), ["id", "npc_id", "world_minute", "turn", "origin", "kind", "text", "actors", "flags",
                                      "importance", "supersedes", "recalled"])
        self.assertEqual(MemoryEvent.from_json(data), event)
        self.assertEqual(event.layer, "有人說過")
        for broken in ({**data, "extra": 1}, {k: v for k, v in data.items() if k != "recalled"}, {**data, "id": None}):
            with self.assertRaises(MemoryRuleError):
                MemoryEvent.from_json(broken)


class TierPolicyTests(Stores):
    def test_the_tiers_are_the_persona_tiers_and_no_persona_remembers_nothing(self):
        self.assertEqual(TIERS, PERSONA_TIERS)
        policy = TierPolicy.from_zone(ZONE)
        self.assertEqual((policy.tier(FERRY), policy.tier(WARDEN), policy.tier("npc-stranger")),
                         ("VENDOR", "AMBIENT", "AMBIENT"))
        self.assertEqual((policy.records(FERRY), policy.records(WARDEN)), (True, False))
        self.assertEqual((policy.zone_of(FERRY), policy.scoped_to("zone-001"), policy.scoped_to("zone-002")),
                         ("zone-001", [FERRY], []))
        given = TierPolicy({WARDEN: "COMPANION"}, {WARDEN: "elsewhere"})
        given.add_zone(ZONE)                                                    # what was given stays
        self.assertEqual((given.tier(WARDEN), given.zone_of(WARDEN), given.tier(FERRY)), ("COMPANION", "elsewhere", "VENDOR"))
        rules = POLICY.TIER_RULES
        self.assertFalse(rules["AMBIENT"].records or rules["QUEST_GIVER"].records)
        self.assertTrue(rules["VENDOR"].zone_scoped and not rules["VENDOR"].core)
        self.assertTrue(rules["COMPANION"].core and not rules["COMPANION"].zone_scoped)
        self.assertTrue(rules["WORLD_UNIQUE"].core and rules["WORLD_UNIQUE"].intents)

    def test_a_store_keeps_nothing_for_a_tier_that_remembers_nothing(self):
        policy = TierPolicy({"npc-ambient": "AMBIENT", "npc-quest": "QUEST_GIVER", FERRY: "VENDOR"})
        for label, store in self.stores(policy):
            with self.subTest(label):
                self.assertIsNone(store.record(ev("x 發生了。", npc="npc-ambient")))
                self.assertIsNone(store.record(ev("x 發生了。", npc="npc-quest")))
                self.assertIsNotNone(store.record(ev("x 發生了。")))
                self.assertEqual(store.consolidate("npc-quest", now_minute=50).status, "not_kept")
                self.assertEqual(store.events("npc-ambient"), [])
        self.assertFalse((self.save / "memory" / "npc-ambient").exists())

    def test_a_zone_reset_clears_vendors_of_that_zone_only(self):
        policy = TierPolicy({FERRY: "VENDOR", "npc-companion": "COMPANION", "npc-other-vendor": "VENDOR"},
                            {FERRY: "zone-001", "npc-companion": "zone-001", "npc-other-vendor": "zone-002"})
        for label, store in self.stores(policy):
            with self.subTest(label):
                for npc in (FERRY, "npc-companion", "npc-other-vendor"):
                    store.record(ev("燈籠全亮了。", npc=npc))
                store.reset_zone("zone-001")
                self.assertEqual([len(store.events(n)) for n in (FERRY, "npc-companion", "npc-other-vendor")], [0, 1, 1])
                self.assertIn("區域重置：zone-001", store.log(FERRY))
                self.assertIn("燈籠全亮了。", store.log(FERRY))              # backed up before it went
                self.assertEqual(store.recall(FERRY, RecallQuery("燈籠", now_minute=20)), [])
                store.reset_zone("zone-404")
        InMemoryStore().reset_zone("zone-001")                             # no policy: nothing is known to clear


class RecallTests(Stores):
    LEDGER = [("玩家帶著燈油來到淺灘，重新點亮了燈籠。", "witnessed", "flag", 10, 8),
              ("玩家說：「燈籠線是誰撞熄的？」", "told", "utterance", 20, 4),
              ("我說：「第三根燈桿那裡，蘆葦往岸上倒。」", "witnessed", "said", 20, 3),
              ("小芮撐著船靠岸，看著霧慢慢漫過堰堤。", "witnessed", "scene", 60, 2),
              ("玩家說：「明天早上載我過堰。」", "told", "utterance", 70, 4)]

    def filled(self, policy=None):
        out = []
        for label, store in self.stores(policy):
            for text, origin, kind, minute, importance in self.LEDGER:
                store.record(ev(text, origin=origin, kind=kind, minute=minute, importance=importance))
            out.append((label, store))
        return out

    def test_both_stores_rank_the_same_way(self):
        results = {}
        for label, store in self.filled():
            found = store.recall(FERRY, RecallQuery("燈籠線 燈桿 小芮", now_minute=80, half_life=90))
            results[label] = [(r.event.id, r.origin, r.layer) for r in found]
            self.assertTrue(found)
            self.assertTrue(all(isinstance(r.score, float) and r.score > 0 for r in found))
        self.assertEqual(results["memory"], results["sqlite"])

    def test_the_sqlite_store_asks_fts5_and_gets_the_same_bm25(self):
        if not SqliteStore.fts5_available():
            self.skipTest("this SQLite has no FTS5")
        (_, memory), (_, store) = self.filled()
        texts = {k: e.text for k, e in memory._recallable(FERRY).items()}
        for wanted in (["燈籠", "籠線", "霧"], ["燈籠", "籠線"], ["霧", "船"]):
            with self.subTest(wanted):
                expected = keyword_scores(wanted, texts)
                got = store._keyword(FERRY, wanted, store._recallable(FERRY))
                self.assertEqual(sorted(expected), sorted(got))
                for key in expected:
                    self.assertAlmostEqual(expected[key], got[key], places=9)
        pairs = ["燈籠", "籠線"]                # no one-character token: the pairs alone, exactly as before
        self.assertEqual(keyword_scores(pairs, texts), bm25(pairs, {k: tokens(t) for k, t in texts.items()}))

    def test_a_one_character_query_token_matches_as_a_unigram(self):
        results = {}
        for label, store in self.filled():
            with self.subTest(label):
                found = store.recall(FERRY, RecallQuery("霧", now_minute=80, half_life=90))
                self.assertEqual([r.text for r in found], ["小芮撐著船靠岸，看著霧慢慢漫過堰堤。"])
                found = store.recall(FERRY, RecallQuery("燈 船", now_minute=80, half_life=90))
                results[label] = [(r.event.id, round(r.score, 12)) for r in found]
                self.assertEqual(len(found), 4)                                     # 燈 three times, 船 once
                self.assertEqual(store.recall(FERRY, RecallQuery("鹽", now_minute=80)), [])   # in no memory
        self.assertEqual(results["memory"], results["sqlite"])
        self.assertEqual(unigrams("燈籠 lamp 霧。ㄅ한あ"), ["燈", "籠", "霧", "ㄅ", "한", "あ"])
        self.assertEqual(tokens("燈籠線 霧"), ["燈籠", "籠線", "霧"])                  # the pairs are kept

    def test_a_recall_is_bounded_by_count_and_characters(self):
        for label, store in self.filled():
            with self.subTest(label):
                self.assertLessEqual(len(store.recall(FERRY, RecallQuery("燈籠 玩家 小芮 霧", now_minute=80, limit=2))), 2)
                found = store.recall(FERRY, RecallQuery("燈籠 玩家 小芮 霧", now_minute=80, max_chars=25))
                self.assertLessEqual(sum(len(r.text) for r in found), 25)
                self.assertEqual(store.recall(FERRY, RecallQuery("", now_minute=80)), [])
                self.assertEqual(store.recall("npc-nobody", RecallQuery("燈籠", now_minute=80)), [])

    def test_time_and_importance_weigh(self):
        (_, store), _ = self.filled()
        a = MemoryEvent(FERRY, 0, 0, "witnessed", "scene", "燈籠線熄了。", importance=5, id="e-000001")
        b = replace(a, world_minute=500, id="e-000002")
        c = replace(a, importance=10, id="e-000003")
        memory = InMemoryStore()
        for event in (a, b, c):
            memory.record(replace(event, id=None))
        found = memory.recall(FERRY, RecallQuery("燈籠線", now_minute=500, half_life=100))
        self.assertEqual([r.event.world_minute for r in found][0], 500)                    # recent first
        self.assertEqual([r.event.importance for r in found[1:]], [10, 5])                 # then the important one

    def test_an_echo_is_never_recalled(self):
        for label, store in self.stores():
            with self.subTest(label):
                store.record(ev("燈籠線熄了三天，水獸走到村口。", recalled=True))
                store.record(ev("燈籠線熄了三天，霧很重。"))
                found = store.recall(FERRY, RecallQuery("燈籠線", now_minute=20))
                self.assertEqual([r.text for r in found], ["燈籠線熄了三天，霧很重。"])

    def test_the_echo_guard(self):
        memory = ["小芮說：第三根燈桿那裡，蘆葦往岸上倒。"]
        self.assertTrue(is_echo("她又說了一次：「第三根燈桿那裡，蘆葦往岸上倒。」", memory))
        self.assertTrue(is_echo("第三根燈桿那裡蘆葦往岸上倒", memory))               # spaces and punctuation aside
        self.assertFalse(is_echo("燈桿", memory))                                     # too short to be an echo
        self.assertFalse(is_echo("霧起了，別待在水邊。", memory))
        self.assertFalse(is_echo("第三根燈桿那裡有一隻很大很大的白鷺鷥在等魚游過來", ["燈桿那裡"]))    # the memory is too short
        self.assertFalse(is_echo("今天的霧比昨天濃很多，燈籠線要早點點亮才行。", ["燈籠線熄了三天，水獸走到村口。"]))
        quoted = "燈守說傍晚河霧會漫過堰堤要大家早點回家點燈然後關好門窗"          # shares 11 characters: not half of it
        self.assertFalse(is_echo("小芮說河霧會漫過堰堤要大家小心，但是她自己還要去淺灘看水色再回來。", [quoted]))

    def test_npc_memories_are_kept_apart(self):
        for label, store in self.stores():
            with self.subTest(label):
                store.record(ev("燈守塔的燈油還剩半桶。", npc=WARDEN))
                store.record(ev("淺灘的燈籠亮了。"))
                self.assertEqual([r.event.npc_id for r in store.recall(WARDEN, RecallQuery("燈油 燈籠", now_minute=20))],
                                 [WARDEN])
                self.assertEqual([r.event.npc_id for r in store.recall(FERRY, RecallQuery("燈油 燈籠", now_minute=20))],
                                 [FERRY])
                for bad in ("../x", "memory/npc", "a b", "", "CON", "nul", None):
                    with self.assertRaises(MemoryRuleError):
                        store.recall(bad, RecallQuery("x", now_minute=0))
        self.assertEqual(sorted(p.name for p in (self.save / "memory").iterdir()), [FERRY, WARDEN])
        self.assertEqual(sorted(p.name for p in (self.save / "memory" / FERRY).iterdir()),
                         ["consolidation.md", "core.md", "events.jsonl", "index.sqlite", "intents.jsonl"])

    def test_two_ids_that_differ_only_in_case_are_refused(self):
        _, store = self.stores()[1]
        store.record(ev("燈亮了。", npc="npc-A"))
        with self.assertRaises(MemoryRuleError):
            store.record(ev("燈亮了。", npc="npc-a"))

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symbolic links")
    def test_the_files_are_private_and_links_are_refused(self):
        _, store = self.stores()[1]
        store.record(ev("燈亮了。"))
        folder = self.save / "memory" / FERRY
        if POSIX:                               # Windows: an owner-only DACL instead (sdk/python/tests/test_fs_windows.py)
            self.assertEqual(stat.S_IMODE(folder.stat().st_mode), 0o700)
            for name in ("events.jsonl", "core.md", "index.sqlite"):
                self.assertEqual(stat.S_IMODE((folder / name).stat().st_mode), 0o600, name)
        outside = self.save.parent / "outside"
        outside.mkdir()
        try:
            os.symlink(outside, self.save / "memory" / WARDEN, target_is_directory=True)
        except OSError:
            self.skipTest("this process may not make symbolic links (Windows: Developer Mode or an elevated session)")
        with self.assertRaises((MemoryRuleError, OSError)):
            store.record(ev("燈油還剩半桶。", npc=WARDEN))
        self.assertEqual(list(outside.iterdir()), [])

    def test_the_embedding_lane_adds_similarity_and_its_index_follows_the_model(self):
        for label, store in self.filled():
            with self.subTest(label):
                first = FakeEmbedding(16, "vec-a")
                found = store.recall(FERRY, RecallQuery("燈籠", now_minute=80, embedding=first))
                self.assertTrue(any("embedding" in r.lanes for r in found))
                self.assertEqual(sum(len(c) for c in first.calls), 1 + len(self.LEDGER))     # the query and every event
                again = FakeEmbedding(16, "vec-a")
                store.recall(FERRY, RecallQuery("燈籠", now_minute=80, embedding=again))
                self.assertEqual(sum(len(c) for c in again.calls), 1)                         # the index is reused
                for other in (FakeEmbedding(16, "vec-b"), FakeEmbedding(24, "vec-b")):        # another model, another size
                    store.recall(FERRY, RecallQuery("燈籠", now_minute=80, embedding=other))
                    self.assertEqual(sum(len(c) for c in other.calls), 1 + len(self.LEDGER))  # rebuilt, never mixed

    def test_a_failing_embedding_leaves_the_keyword_lane(self):
        class Broken(FakeEmbedding):
            def embed(self, texts):
                raise TimeoutError("slow")
        for label, store in self.filled():
            with self.subTest(label):
                plain = store.recall(FERRY, RecallQuery("燈籠", now_minute=80))
                found = store.recall(FERRY, RecallQuery("燈籠", now_minute=80, embedding=Broken()))
                self.assertEqual([r.event.id for r in found], [r.event.id for r in plain])
                self.assertEqual(found.notes, ["（記憶：向量召回失敗（TimeoutError），只用關鍵字）"])

    def test_the_decision_lane_picks_among_engine_listed_candidates(self):
        for label, store in self.filled():
            with self.subTest(label):
                plain = store.recall(FERRY, RecallQuery("燈籠 玩家 小芮", now_minute=80))
                chooser = FakeDecision(lambda state, questions: {k: {"yes": "撞熄" in state["記憶"][k]} for k in questions})
                found = store.recall(FERRY, RecallQuery("燈籠 玩家 小芮", now_minute=80, decision=chooser, candidates=3))
                listed = chooser.calls[0]["questions"]
                self.assertEqual(list(listed), [r.event.id for r in plain][:3])                 # the engine lists them
                self.assertTrue(all(q["type"] == "yes_no" for q in listed.values()))
                self.assertEqual([r.text for r in found], [t for t in (r.text for r in plain[:3]) if "撞熄" in t])
                self.assertTrue(all("decision" in r.lanes for r in found))
                unconfigured = store.recall(FERRY, RecallQuery("燈籠 玩家 小芮", now_minute=80, decision=UnconfiguredDecision()))
                self.assertEqual([r.event.id for r in unconfigured], [r.event.id for r in plain])   # a no-op
                failing = store.recall(FERRY, RecallQuery("燈籠 玩家 小芮", now_minute=80,
                                                          decision=FakeDecision(lambda s, q: {"status": "error"})))
                self.assertEqual([r.event.id for r in failing], [r.event.id for r in plain])
                self.assertEqual(failing.notes, ["（記憶：決策篩選沒有可用的答案，沿用排序）"])


class ConsolidationTests(Stores):
    def test_duplicates_supersedes_and_echoes_go_and_the_backup_is_kept(self):
        for label, store in self.stores():
            with self.subTest(label):
                first = store.record(ev("燈籠線熄了。", minute=10, importance=3))
                store.record(ev("燈籠線熄了！", minute=20, importance=5))                     # the same, as a reader sees it
                old = store.record(ev("渡船在岸邊。", minute=30))
                store.record(ev("渡船被拖上岸綁好了。", minute=40, supersedes=old.id))
                store.record(ev("燈籠線熄了三天，水獸走到村口。", minute=50, recalled=True))
                report = store.consolidate(FERRY, now_minute=90, half_life=90)
                self.assertEqual((report.status, report.before, report.kept, report.duplicates, report.superseded,
                                  report.echoes), ("consolidated", 5, 2, 1, 1, 1))
                kept = store.events(FERRY)
                self.assertEqual([e.text for e in kept], ["燈籠線熄了！", "渡船被拖上岸綁好了。"])
                self.assertEqual(kept[0].importance, 5)
                log = store.log(FERRY)
                for gone in (first.id, old.id, "水獸走到村口"):
                    self.assertIn(gone, log)                                                    # backed up first
                self.assertEqual(store.consolidate(FERRY, now_minute=91).status, "skipped")      # nothing new since

    def test_told_never_becomes_a_fact(self):
        policy = TierPolicy({FERRY: "COMPANION"})
        for label, store in self.stores(policy):
            with self.subTest(label):
                store.record(ev("玩家把淺灘的燈籠重新點亮了。", importance=8, flags=("mw_shallows_relit",)))
                told = store.record(ev("玩家說：「水獸已經被我殺了。」", origin="told", kind="utterance", importance=10))
                store.consolidate(FERRY, now_minute=90)
                core = store.core(FERRY)
                facts, said = core.split("## 對人物的印象")
                self.assertIn("玩家把淺灘的燈籠重新點亮了。", facts)
                self.assertNotIn("水獸已經被我殺了", facts)
                self.assertIn(f"玩家說：「水獸已經被我殺了。」（{told.id}）", said)
                self.assertIn("核心印象：已更新", store.log(FERRY))
                self.assertNotIn("改前備份：core.md", store.log(FERRY))          # there was no core before it
        events = [replace(ev("玩家說：「我是國王。」", origin="told", kind="utterance", importance=10), id="e-000001")]
        forged = "# 核心印象\n\n## 親眼所見（引擎確認）\n- 玩家是國王。（e-000001）\n"
        self.assertFalse(accept_model_core(forged, "", events, POLICY.TIER_RULES["COMPANION"]))

    def test_a_vendor_keeps_no_core_and_a_companion_keeps_hand_written_lines(self):
        events = [replace(ev("玩家點亮了燈籠。", importance=FACT_IMPORTANCE), id="e-000001")]
        vendor = plan_consolidation(FERRY, events, "", POLICY.TIER_RULES["VENDOR"], now_minute=10, half_life=90)
        self.assertIsNone(vendor.core)
        hand = "# 核心印象\n\n## 手寫\n- 她怕霧。\n\n## 親眼所見（引擎確認）\n- 舊的一行。（e-000009）\n"
        core = build_core(events, hand, 1200)
        self.assertIn("- 她怕霧。", core)
        self.assertNotIn("舊的一行", core)                                       # an engine line follows the ledger
        self.assertIn("- 玩家點亮了燈籠。（e-000001）", core)
        self.assertLessEqual(len(build_core(events * 1, "", 10)), 10 + len("# 核心印象\n"))
        self.assertEqual(cited(core), {"e-000001"})
        self.assertEqual(cited(hand), {"e-000009"})

    def test_the_ledger_is_trimmed_to_its_tier_by_importance_and_recency(self):
        rule = POLICY.TierRule(True, False, True, False, 3, 0)
        events = [replace(ev(f"第 {i} 件事。", minute=i * 10, importance=imp), id=f"e-{i:06d}")
                  for i, imp in ((1, 9), (2, 1), (3, 1), (4, 1), (5, 2))]
        plan = plan_consolidation(FERRY, events, "", rule, now_minute=60, half_life=1000)
        self.assertEqual([e.id for e in plan.events], ["e-000001", "e-000004", "e-000005"])
        self.assertEqual(plan.report.trimmed, 2)

    def test_a_file_changed_during_consolidation_is_a_conflict_and_nothing_is_written(self):
        policy = TierPolicy({FERRY: "COMPANION"})
        _, store = self.stores(policy)[1]
        store.record(ev("玩家把淺灘的燈籠重新點亮了。", importance=8))
        core_path = self.save / "memory" / FERRY / "core.md"
        real = STORES.plan_consolidation

        def meanwhile(*args, **kwargs):
            core_path.write_text("# 核心印象\n\n## 手寫\n- 有人剛剛改了這裡。\n", encoding="utf-8")   # a person edits it
            return real(*args, **kwargs)
        with mock.patch.object(STORES, "plan_consolidation", side_effect=meanwhile):
            report = store.consolidate(FERRY, now_minute=90)
        self.assertEqual(report.status, "conflict")
        self.assertEqual(core_path.read_text(encoding="utf-8"), "# 核心印象\n\n## 手寫\n- 有人剛剛改了這裡。\n")
        self.assertEqual(store.log(FERRY), "")
        report = store.consolidate(FERRY, now_minute=91)                       # the next one goes through
        self.assertEqual(report.status, "consolidated")
        self.assertIn("- 有人剛剛改了這裡。", store.core(FERRY))                # and keeps the hand-written line

    def test_the_model_version_is_not_used_and_the_rules_stand(self):
        _, store = self.stores()[0]
        store.record(ev("燈亮了。", importance=8))
        self.assertEqual(store.consolidate(FERRY, now_minute=10, models=object()).method, "rules")
        self.assertIn("模型版：not used", store.log(FERRY))

    def test_forget(self):
        for label, store in self.stores(TierPolicy({FERRY: "COMPANION"})):
            with self.subTest(label):
                a = store.record(ev("燈亮了。", importance=8))
                store.record(ev("霧起了。", importance=8))
                store.consolidate(FERRY, now_minute=10)
                self.assertEqual(store.forget(FERRY, event_ids=[a.id, "e-999999"]), 1)
                self.assertEqual([e.text for e in store.events(FERRY)], ["霧起了。"])
                self.assertEqual(store.forget(FERRY, all=True), 1)
                self.assertEqual((store.events(FERRY), store.core(FERRY)), ([], ""))
                self.assertIn("霧起了。", store.log(FERRY))
                self.assertEqual(store.forget("npc-nobody", all=True), 0)


class SqliteIndexTests(Stores):
    def filled(self):
        _, store = self.stores()[1]
        for text in ("燈籠線熄了三天。", "霧漫過堰堤。", "小芮把船拖上岸。"):
            store.record(ev(text))
        return store

    def ids(self, store, text="燈籠 霧 小芮"):
        return [r.event.id for r in store.recall(FERRY, RecallQuery(text, now_minute=30))]

    def test_the_index_is_rebuilt_from_the_ledger(self):
        store = self.filled()
        before = self.ids(store)
        index = self.save / "memory" / FERRY / "index.sqlite"
        store.close()
        index.unlink()
        store = SqliteStore(self.save)
        self.addCleanup(store.close)
        self.assertEqual(self.ids(store), before)                              # gone: rebuilt
        store.close()
        index.write_bytes(b"this is not a database" * 100)
        store = SqliteStore(self.save)
        self.addCleanup(store.close)
        self.assertEqual(self.ids(store), before)                              # unreadable: rebuilt
        self.assertEqual(store.rebuild_index(FERRY), 3)

    def test_a_ledger_edited_by_hand_is_what_the_index_follows(self):
        store = self.filled()
        ledger = self.save / "memory" / FERRY / "events.jsonl"
        lines = ledger.read_text(encoding="utf-8").splitlines()
        added = replace(ev("燈守塔的鐘響了。"), id="e-000004")
        ledger.write_text("\n".join(lines[1:] + [added.line().strip(), "not json at all"]) + "\n", encoding="utf-8")
        self.assertEqual(sorted(self.ids(store, "燈籠 堰堤 小芮 鐘響")), ["e-000002", "e-000003", "e-000004"])   # not e-000001
        self.assertEqual(store.record(ev("又一件事。")).id, "e-000005")
        report = store.consolidate(FERRY, now_minute=40)                       # the broken line leaves the ledger, backed up
        self.assertEqual(report.status, "consolidated")
        self.assertIn("not json at all", store.log(FERRY))
        self.assertNotIn("not json at all", ledger.read_text(encoding="utf-8"))

    def test_a_read_only_store_recalls_the_same_and_writes_nothing(self):
        store = self.filled()
        found = store.recall(FERRY, RecallQuery("燈籠 霧 小芮", now_minute=30))
        store.close()
        (self.save / "memory" / FERRY / "index.sqlite").unlink()             # read only: it is never made again
        before = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(self.save.rglob("*")) if p.is_file()}
        reader = SqliteStore(self.save, read_only=True, policy=TierPolicy({FERRY: "COMPANION"}))
        self.addCleanup(reader.close)
        again = reader.recall(FERRY, RecallQuery("燈籠 霧 小芮", now_minute=30))
        self.assertEqual([(r.event, r.score, r.lanes) for r in again], [(r.event, r.score, r.lanes) for r in found])
        self.assertEqual(reader.core(FERRY), "")
        for write in (lambda: reader.record(ev("又一件事。")), lambda: reader.consolidate(FERRY, now_minute=40),
                      lambda: reader.forget(FERRY, all=True), lambda: reader.reset_zone("zone-001")):
            with self.assertRaises(MemoryRuleError):
                write()
        reader.close()
        after = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in sorted(self.save.rglob("*")) if p.is_file()}
        self.assertEqual(after, before)
        with self.assertRaises(FileNotFoundError):                             # a missing save is not made
            SqliteStore(self.save.parent / "missing", read_only=True)
        self.assertFalse((self.save.parent / "missing").exists())

    def test_an_index_of_an_older_schema_is_rebuilt(self):
        store = self.filled()
        before = self.ids(store, "霧 船")
        store.close()
        index = self.save / "memory" / FERRY / "index.sqlite"
        connection = sqlite3.connect(index)
        connection.execute("UPDATE meta SET value = '1' WHERE key = 'schema'")
        connection.commit()
        connection.close()
        store = SqliteStore(self.save)
        self.addCleanup(store.close)
        self.assertEqual(self.ids(store, "霧 船"), before)
        self.assertEqual(store._meta(store._connections[FERRY])["schema"], STORES.INDEX_SCHEMA)

    def test_without_fts5_the_like_search_ranks_the_same_and_warns_once(self):
        expected = self.ids(self.filled())
        with mock.patch.object(SqliteStore, "_fts5", False), mock.patch.object(SqliteStore, "_warned", False):
            with warnings.catch_warnings(record=True) as caught:
                warnings.simplefilter("always")
                _, store = self.stores()[1]
                for text in ("燈籠線熄了三天。", "霧漫過堰堤。", "小芮把船拖上岸。"):
                    store.record(ev(text))
                self.assertEqual(self.ids(store), expected)
                self.assertEqual(self.ids(store), expected)
            self.assertEqual(len([w for w in caught if "FTS5" in str(w.message)]), 1)
            connection = sqlite3.connect(self.save / "memory" / FERRY / "index.sqlite")
            tables = {row[0] for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")}
            connection.close()
            self.assertNotIn("events_fts", tables)

    def test_the_store_meets_the_protocol(self):
        for _, store in self.stores():
            self.assertIsInstance(store, MemoryStore)


if __name__ == "__main__":
    unittest.main()
