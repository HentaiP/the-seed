#!/usr/bin/env python3
"""What the recalls of one turn ask of the Embedding, asked for together (`theseed.memory.ahead`): how many calls, whose texts first,
what is recalled then, and what becomes of it when the calls fail.

    python sdk/python/tests/test_memory_ahead.py
"""

from __future__ import annotations

import contextlib
import sys
import tempfile
import unittest
from array import array
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_session_memory import ASK, FERRY, MEET, RELIGHT, WARDEN, plan, scene, session  # noqa: E402

from theseed.llm import FakeEmbedding, ModelSet  # noqa: E402
from theseed.memory import (MAX_AHEAD_CALLS, MAX_AHEAD_CELLS, MAX_EMBEDDING_CALLS, InMemoryStore, MemoryEvent, RecallBudget, RecallQuery,  # noqa: E402
                            SqliteStore, TierPolicy, TurnVectors)
from theseed.memory import stores as STORES  # noqa: E402
from theseed.memory.ahead import EMBED_BATCH  # noqa: E402

BOTH = TierPolicy({FERRY: "COMPANION", WARDEN: "COMPANION"})
WORDS = ("燈籠", "蘆葦", "水獸", "渡船", "油壺", "篙", "堤", "霧", "石階", "繩結")


def ev(npc, n, text=None, **kw) -> MemoryEvent:
    return MemoryEvent(npc, n, 0, "told", "utterance", text or f"{WORDS[n % 10]}和{WORDS[n // 10 % 10]}的第 {n} 件事", importance=4, **kw)


class AheadCase(unittest.TestCase):
    def stores(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        sqlite = SqliteStore(tmp.name, policy=BOTH)
        self.addCleanup(sqlite.close)
        return ("memory", InMemoryStore(policy=BOTH)), ("sqlite", sqlite)

    @staticmethod
    def together(store, query, npcs, budget=None):
        """The query as the session hands it to the recalls of `npcs`."""
        budget = budget or RecallBudget()
        budget.vectors = budget.vectors or TurnVectors()
        with contextlib.suppress(Exception):
            budget.vectors.ask_ahead(query.embedding, query.text, [w for npc in npcs if (w := store.to_compare(npc, query))], budget,
                                     lambda one, vectors: store.keep_vectors(one, vectors, query.embedding.model_id))
        return RecallQuery(query.text, now_minute=query.now_minute, embedding=budget.vectors, budget=budget)


class Meaning(FakeEmbedding):
    """The memory SAME means what QUERY asks, and no other does; they share no word."""

    QUERY, SAME = "鯨在哪", "深水裡有很大的影子。"

    def __init__(self, dimensions=16, fails_at=None):
        super().__init__(dimensions)
        self.fails_at = fails_at

    def embed(self, texts):
        self.calls.append(list(texts))
        if len(self.calls) == self.fails_at:
            raise TimeoutError("no answer")
        one = lambda n: [1.0 if i == n else 0.0 for i in range(self.dimensions)]      # noqa: E731
        return [one(0) if text in (self.QUERY, self.SAME) else one(1) for text in texts]


class StoreTests(AheadCase):
    def test_two_npcs_are_one_call_and_each_recalls_what_it_would_have(self):
        for (label, store), (_, alone) in zip(self.stores(), self.stores()):
            with self.subTest(label):
                for n in range(20):
                    for npc in (FERRY, WARDEN):
                        for one in (store, alone):
                            one.record(ev(npc, n))
                for text in ("燈籠被水獸撞了", "霧裡的渡船", "油壺還夠不夠"):
                    model, other = FakeEmbedding(16), FakeEmbedding(16)
                    query = RecallQuery(text, now_minute=30, embedding=model)
                    with_it = self.together(store, query, (FERRY, WARDEN))
                    got = {npc: store.recall(npc, with_it) for npc in (FERRY, WARDEN)}
                    self.assertEqual((len(model.calls), model.calls[0][0]), (1, text))
                    for npc in got:
                        want = alone.recall(npc, RecallQuery(text, now_minute=30, embedding=other))
                        self.assertEqual([(r.text, r.score, r.lanes) for r in got[npc]], [(r.text, r.score, r.lanes) for r in want])
                        self.assertEqual(got[npc].notes, [])
                self.assertEqual(model.calls, [[text]])           # everything is held by now: the query alone

    def filled(self, store, count, same_at=0):
        for n in range(count):
            store.record(ev(FERRY, n, Meaning.SAME if n == same_at else None))

    def test_what_a_store_holds_changes_what_is_asked_for_and_never_what_is_recalled(self):
        """The one memory that means what is asked shares no word with it, and is the oldest of as many as are compared, or one too old:
        found, or not, whether every vector is held, or none, or some of them."""
        room = TurnVectors.room(16)
        self.assertEqual(room, MAX_AHEAD_CALLS * EMBED_BATCH - 1)
        for count, found in ((room, True), (room + 1, False)):
            for label, store in self.stores():
                with self.subTest(label, count=count):
                    self.filled(store, count)
                    seen = []
                    for held in ("none", "all", "all but some", "none again"):
                        cache = [index.vectors for index in store._indexes.values()] if label == "sqlite" else [c for _, c in store._vector_store.values()]
                        for vectors in cache:
                            for key in list(vectors)[::{"all": 10 ** 6, "all but some": 3}.get(held, 1)]:
                                del vectors[key]
                        model = Meaning()
                        query = self.together(store, RecallQuery(Meaning.QUERY, now_minute=500, embedding=model), (FERRY,))
                        got = store.recall(FERRY, query)
                        seen.append(([(r.text, r.score) for r in got], got.notes))
                        self.assertLessEqual(len(model.calls), MAX_AHEAD_CALLS)
                    self.assertEqual(seen, [seen[0]] * 4)
                    self.assertEqual([text for text, _ in seen[0][0]], [Meaning.SAME] if found else [])
                    self.assertEqual(seen[0][1], [] if found else [f"（記憶：{count} 筆中有 {room} 筆比對了向量，其餘只用關鍵字）"])

    def test_the_room_is_shared_by_turns_and_the_rest_is_found_by_its_words(self):
        for label, store in self.stores():
            with self.subTest(label):
                self.filled(store, 400)
                store.record(ev(FERRY, 0, "他說過夏天有蟬聲。"))
                for n in range(5):
                    store.record(ev(WARDEN, n))
                model, budget = FakeEmbedding(16), RecallBudget()
                query = self.together(store, RecallQuery("蟬聲在哪裡", now_minute=500, embedding=model), (FERRY, WARDEN), budget)
                found = store.recall(FERRY, query)
                self.assertIn("他說過夏天有蟬聲。", [r.text for r in found])
                self.assertEqual(found.notes, [f"（記憶：401 筆中有 {TurnVectors.room(16) - 5} 筆比對了向量，其餘只用關鍵字）"])
                self.assertEqual(store.recall(WARDEN, query).notes, [])            # nobody's few make room for another's many
                self.assertEqual(([len(call) for call in model.calls], budget.left), ([EMBED_BATCH] * MAX_AHEAD_CALLS, MAX_EMBEDDING_CALLS - MAX_AHEAD_CALLS))

    def test_long_vectors_are_fewer_and_a_turn_holds_no_more_numbers_than_it_may(self):
        """Also on the first call of all, when nobody knows yet how long they are."""
        for told in (True, False):
            _, store = self.stores()[0]
            self.filled(store, 300)

            class Wide(FakeEmbedding):
                def capabilities(self):
                    return super().capabilities() if told else SimpleNamespace(configured=True, dimensions=0, model_id="wide")

                def embed(self, texts):
                    self.calls.append(texts)
                    return [array("d", bytes(8 * 16384)) for _ in texts]
            model = Wide()
            model.dimensions = 16384
            query = self.together(store, RecallQuery("燈籠", now_minute=500, embedding=model), (FERRY,))
            turn = query.embedding
            held = [turn._query, *(vector for of in turn._chosen.values() for _, vector in of.values())]
            self.assertEqual(sum(map(len, held)), MAX_AHEAD_CELLS)
            self.assertEqual([len(call) for call in model.calls], [32])
            self.assertIn("300 筆中有 31 筆", store.recall(FERRY, query).notes[0])

    def test_the_first_call_of_all_asks_for_no_more_than_the_longest_vectors_would_let_it(self):
        """Then it is known how long they are: 127 are compared as ever, in one call more than when it was known."""
        for label, store in self.stores():
            with self.subTest(label):
                self.filled(store, 300)
                model = FakeEmbedding(16)
                model.capabilities = lambda: SimpleNamespace(configured=True, dimensions=0, model_id="fake-embedding")
                query = self.together(store, RecallQuery("燈籠", now_minute=500, embedding=model), (FERRY,))
                self.assertEqual([len(call) for call in model.calls], [32, 64, 32])
                self.assertIn("300 筆中有 127 筆", store.recall(FERRY, query).notes[0])

    def test_unknown_size_does_not_fill_the_first_batch_from_beyond_the_cutoff(self):
        class Wide(FakeEmbedding):
            def capabilities(self):
                return SimpleNamespace(configured=True, dimensions=0, model_id=self.model_id)

            def embed(self, texts):
                self.calls.append(texts)
                return [array("d", bytes(8 * 8192)) for _ in texts]

        for label, store in self.stores():
            with self.subTest(label):
                self.filled(store, 100)
                for turn in range(3):
                    model = Wide()
                    query = self.together(store, RecallQuery("燈籠", now_minute=500, embedding=model), (FERRY,))
                    chosen = query.embedding._chosen[FERRY]
                    self.assertEqual(len(chosen), 63)
                    sent = [text for call in model.calls for text in call]
                    self.assertEqual(sent, ["燈籠"] + ([] if turn else [text for text, _ in chosen.values()]))

    def test_a_new_embedding_with_unknown_size_reuses_only_matching_vectors(self):
        class Fresh(FakeEmbedding):
            def capabilities(self):
                return SimpleNamespace(configured=True, dimensions=0, model_id=self.model_id)

        for label, store in self.stores():
            with self.subTest(label):
                memory = ev(FERRY, 1)
                store.record(memory)
                for size, name, cached in ((16, "first", False), (16, "first", True), (32, "first", False),
                                           (32, "first", True), (32, "second", False)):
                    model = Fresh(size, name)
                    query = self.together(store, RecallQuery("燈籠", now_minute=500, embedding=model), (FERRY,))
                    self.assertEqual(store.recall(FERRY, query).notes, [])
                    self.assertEqual([text for call in model.calls for text in call], ["燈籠"] if cached else ["燈籠", memory.text])

    def test_bad_vectors_never_enter_the_cache(self):
        for sizes in ((0, 0), (16, 0), (16, 8), (8, 8)):
            for label, store in self.stores():
                with self.subTest(label, sizes=sizes):
                    self.filled(store, 1)
                    model = Meaning()
                    model.embed = mock.Mock(return_value=[[1.] * size for size in sizes])
                    query = self.together(store, RecallQuery(Meaning.QUERY, now_minute=500, embedding=model), (FERRY,))
                    found = store.recall(FERRY, query)
                    self.assertEqual(list(found), [])
                    self.assertIn("只用關鍵字", found.notes[0])
                    model = Meaning()
                    valid = self.together(store, RecallQuery(Meaning.QUERY, now_minute=500, embedding=model), (FERRY,))
                    self.assertEqual(model.calls, [[Meaning.QUERY, Meaning.SAME]])
                    self.assertEqual([r.text for r in store.recall(FERRY, valid)], [Meaning.SAME])

    def test_retry_must_match_the_vectors_held_by_the_turn(self):
        for size in (0, 8, 16385):
            for label, store in self.stores():
                with self.subTest(label, size=size):
                    self.filled(store, 1)
                    budget = RecallBudget()
                    first = self.together(store, RecallQuery(Meaning.QUERY, now_minute=500, embedding=Meaning()), (FERRY,), budget)
                    self.assertEqual([r.text for r in store.recall(FERRY, first)], [Meaning.SAME])
                    model = Meaning()
                    model.embed = mock.Mock(return_value=[[1.] * size])
                    again = self.together(store, RecallQuery("鯨往哪去", now_minute=500, embedding=model), (FERRY,), budget)
                    model.embed.assert_called_once_with(["鯨往哪去"])
                    found = store.recall(FERRY, again)
                    self.assertEqual(list(found), [])
                    expected = "向量維度" if size != 8 else "ValueError"
                    self.assertIn(expected, found.notes[0])

    def test_a_turn_played_again_asks_for_its_query_alone_and_compares_what_it_chose(self):
        for label, store in self.stores():
            with self.subTest(label):
                self.filled(store, 256)
                budget, first, again, third = RecallBudget(), Meaning(), Meaning(), Meaning()
                self.together(store, RecallQuery("燈籠和霧", now_minute=500, embedding=first), (FERRY,), budget)
                for index in getattr(store, "_indexes", {}).values():
                    index.vectors.clear()                          # (another NPC's took their room meanwhile)
                query = self.together(store, RecallQuery("蘆葦和篙", now_minute=500, embedding=again), (FERRY, WARDEN), budget)
                self.assertEqual((len(first.calls), again.calls), (MAX_AHEAD_CALLS, [["蘆葦和篙"]]))
                self.assertEqual(store.recall(FERRY, query).notes, ["（記憶：256 筆中有 127 筆比對了向量，其餘只用關鍵字）"])
                self.together(store, RecallQuery("再一次", now_minute=500, embedding=third), (FERRY,), budget)
                self.assertEqual(third.calls, [])

    def test_a_turn_played_again_whose_query_gets_no_answer_compares_nothing_by_the_one_before(self):
        for label, store in self.stores():
            with self.subTest(label):
                self.filled(store, 5)
                budget = RecallBudget()
                query = self.together(store, RecallQuery(Meaning.QUERY, now_minute=500, embedding=Meaning()), (FERRY,), budget)
                self.assertEqual([r.text for r in store.recall(FERRY, query)], [Meaning.SAME])
                query = self.together(store, RecallQuery("鯨往哪去", now_minute=500, embedding=Meaning(fails_at=1)), (FERRY,), budget)
                found = store.recall(FERRY, query)
                self.assertEqual((list(found), found.notes), ([], ["（記憶：向量召回失敗（TimeoutError），只用關鍵字）"]))

    def test_a_call_that_fails_fails_all_of_it_whichever_it_was_and_each_recall_says_so(self):
        for fails_at in (1, 2):
            for label, store in self.stores():
                with self.subTest(label, fails_at=fails_at):
                    self.filled(store, 200)
                    store.record(ev(WARDEN, 1, "有人問過鯨在哪裡。"))
                    model = Meaning(fails_at=fails_at)
                    query = self.together(store, RecallQuery(Meaning.QUERY, now_minute=500, embedding=model), (FERRY, WARDEN))
                    for npc, texts in ((FERRY, []), (WARDEN, ["有人問過鯨在哪裡。"])):
                        found = store.recall(npc, query)
                        self.assertEqual(([r.text for r in found], found.notes), (texts, ["（記憶：向量召回失敗（TimeoutError），只用關鍵字）"]))
                    self.assertEqual(len(model.calls), fails_at)

    def test_what_a_store_holds_does_not_grow_with_how_many_npcs_are_talked_to(self):
        """Those not recalled longest go first; who comes back to one is answered the same, its vectors made again."""
        _, store = self.stores()[1]
        npcs = [f"npc-{n}" for n in range(6)]
        store.policy = TierPolicy({npc: "COMPANION" for npc in npcs})
        for npc in npcs:
            for n in range(10):
                store.record(ev(npc, n))
        query = RecallQuery("燈籠", now_minute=30, embedding=FakeEmbedding(16))
        held = lambda: {npc for npc in npcs for index in [store._indexes.get(store._place(npc))] if index and index.vectors}      # noqa: E731
        with mock.patch.object(STORES, "MAX_HELD_CELLS", 3 * 10 * 16):
            first = {npc: [r.text for r in store.recall(npc, self.together(store, query, (npc,)))] for npc in npcs}
            self.assertEqual(held(), set(npcs[3:]))
            again = self.together(store, query, (npcs[0],))
            self.assertEqual(([r.text for r in store.recall(npcs[0], again)], held()), (first[npcs[0]], {npcs[0], *npcs[4:]}))

    def test_nothing_to_compare_asks_nothing(self):
        for label, store in self.stores():
            with self.subTest(label):
                self.assertIsNone(store.to_compare(FERRY, RecallQuery("燈", now_minute=1, embedding=FakeEmbedding())))
                store.record(ev(FERRY, 1))
                self.assertIsNone(store.to_compare(FERRY, RecallQuery("燈", now_minute=1)))
                wanted = store.to_compare(FERRY, RecallQuery("燈", now_minute=1, embedding=FakeEmbedding()))
                self.assertEqual(([e.text for e in wanted.events.values()], wanted.held), ([ev(FERRY, 1).text], {}))

    def test_a_spent_budget_is_said_by_each_and_costs_no_call(self):
        _, store = self.stores()[0]
        store.record(ev(FERRY, 1))
        model = FakeEmbedding()
        found = store.recall(FERRY, self.together(store, RecallQuery("蘆葦", now_minute=2, embedding=model), (FERRY,), RecallBudget(0)))
        self.assertEqual((found.notes, [r.text for r in found], model.calls), (["（記憶：向量召回超過上限（本回合的嵌入呼叫），只用關鍵字）"], [ev(FERRY, 1).text], []))


class SessionTests(AheadCase):
    def played(self, embedding):
        store = InMemoryStore(policy=BOTH)
        again = [plan("兩人都看著玩家", ["小芮", "艾德溫"]), scene("兩個人都停下手。", ["小芮", "艾德溫"], [("小芮", "你說。")])]
        s, model = session(RELIGHT + MEET + again + ASK, memory=store, models=lambda m: ModelSet(text=m, embedding=embedding))
        s.act("我帶燈油去淺灘把燈點亮。")
        s.act("小芮，你今天要撐船嗎？")
        self.assertEqual(embedding.calls, [])                     # nobody remembered anything yet
        return s, model, s.act("燈籠線是誰撞熄的？")

    def test_a_turn_with_two_npcs_asks_once(self):
        embedding = FakeEmbedding(16)
        s, model, result = self.played(embedding)
        self.assertEqual((result.status, len(embedding.calls)), ("committed", 1))
        writer = model.calls[-1]["messages"][-1]["content"]
        for npc in (FERRY, WARDEN):
            self.assertIn(f"===== memory: {npc} =====", writer)

    def test_a_service_that_fails_is_asked_once_and_the_turn_goes_on_by_words(self):
        class Down(FakeEmbedding):
            def embed(self, texts):
                self.calls.append(texts)
                raise TimeoutError("no answer")
        embedding = Down(16)
        s, model, result = self.played(embedding)
        self.assertEqual((result.status, len(embedding.calls)), ("committed", 1))
        self.assertEqual(sum("向量召回失敗（TimeoutError）" in note for note in result.notes), 2)
        self.assertIn(f"===== memory: {WARDEN} =====", model.calls[-1]["messages"][-1]["content"])


if __name__ == "__main__":
    unittest.main()
