#!/usr/bin/env python3
"""RFC-0003 §2.3: a shared world keeps each NPC's memory in one group per audience (the world's, and one per player):
each with its own limits, core impressions, consolidation log and version; the one ledger an earlier version kept is
split into them; a deletion takes a player's whole group; and what the player's own memory of a turn says is not said
again by the world's.

    python sdk/python/tests/test_memory_groups.py
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import sys
import tempfile
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

import links  # noqa: E402,F401
from test_shared_world import FIXTURE, PLAIN, SharedCase, contents, plan, scene, script  # noqa: E402

from theseed.fs import backend_name  # noqa: E402
from theseed.fs.saves import TEMP_PREFIX, SaveRoot  # noqa: E402
from theseed.llm import FakeEmbedding  # noqa: E402
from theseed.memory import (InMemoryStore, MemoryEvent, MemoryRuleError, RecallBudget, RecallQuery, SqliteStore,  # noqa: E402
                            TierPolicy, cited, core_for_request)
from theseed.memory import consolidation as RULES  # noqa: E402
from theseed.memory import policy as POLICY  # noqa: E402
from theseed.memory import stores as STORES  # noqa: E402
from theseed.memory.groups import (in_period, player_dir, split_events, stamped, stand_ins, written_at)  # noqa: E402
from theseed.session.memory import turn_events  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402

NPC = "npc-harbor-keeper"
TRADER = "npc-trader"
A, B, WORLD = "player:alice", "player:bob", "world"
KEEPS = TierPolicy({NPC: "COMPANION", TRADER: "VENDOR"}, {TRADER: "zone-a"})
SECRET = "生鏽的鑰匙埋在燈塔下"
DAY = 86400


def ev(text, audience, *, turn=1, minute=10, origin="told", kind="utterance", importance=4, npc=NPC, **kw):
    return MemoryEvent(npc, minute, turn, origin, kind, text, importance=importance, audience=audience, **kw)


def saw(text, audience, **kw):
    return ev(text, audience, origin="witnessed", kind=kw.pop("kind", "flag"), importance=kw.pop("importance", 8), **kw)


def files_below(root: Path) -> dict[str, bytes]:
    return {p.relative_to(root).as_posix(): p.read_bytes() for p in sorted(root.rglob("*")) if p.is_file()}


class GroupCase(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-groups-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.save = self.base / "save"
        self.memory_dir = self.save / "memory"

    def sqlite(self, *, grouped=True, policy=KEEPS, save=None) -> SqliteStore:
        store = SqliteStore(save or self.save, policy=policy)
        self.addCleanup(store.close)
        if grouped:
            store.group_by_audience()
        return store

    def stores(self):
        """A grouped store of each kind, each empty."""
        memory = InMemoryStore(policy=KEEPS)
        memory.group_by_audience()
        shutil.rmtree(self.save, ignore_errors=True)
        return [("memory", memory), ("sqlite", self.sqlite())]

    def assertNowhere(self, words: str, root: Path | None = None):
        for name, data in files_below(root or self.save).items():
            self.assertNotIn(words.encode("utf-8"), data, name)

    def assertGone(self, group: Path):
        """The directory of a deleted group, named after its player, is not there (where the platform lets a lock file that
        may be open go; elsewhere it holds that file alone)."""
        if backend_name() == "posix":
            self.assertFalse(group.exists())
        elif group.exists():
            self.assertEqual([p.name for p in group.iterdir()], [".lock"])

    @staticmethod
    def texts(store, audience, query, *, npc=NPC, now=100, **kw) -> list[str]:
        return [item.text for item in store.recall(npc, RecallQuery(query, now_minute=now, audience=audience, **kw))]


# --------------------------------------------------------------------------- each audience's own ledger and limits


class SeparateGroupTests(GroupCase):
    def test_returns_do_not_overtake_each_other(self):
        from concurrent.futures import ThreadPoolExecutor
        store = self.sqlite()
        store.record(ev(SECRET, A, turn=3))
        place = NPC + "/players/alice"
        ready, release, started = threading.Event(), threading.Event(), threading.Event()
        original = store._discard_place

        def pause(*args, **kw):
            count = original(*args, **kw)
            ready.set()
            release.wait(60)
            return count

        def rewind(turn):
            if turn == 1:
                started.set()
            with self.assertRaises(MemoryRuleError):
                store.discard_after(turn)
        with mock.patch.object(store, "_places", side_effect=[([(place, True)], False), ([], False)]), \
                mock.patch.object(store, "_discard_place", pause), ThreadPoolExecutor(2) as pool:
            first = pool.submit(rewind, 5)
            try:
                self.assertTrue(ready.wait(60))
                second = pool.submit(rewind, 1)
                self.assertTrue(started.wait(60))
                from concurrent.futures import wait
                wait([second], timeout=0.2)
            finally:
                release.set()
            first.result()
            second.result()
        self.assertEqual(store.events(NPC, audience=A), [])


    def test_erasure_after_reading_a_missing_npc(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                store._owe(lambda owed: owed.unlisted_too((2, 1440)))
                for audience in (A, B):
                    self.assertEqual(store.events(NPC, audience=audience), [])
                place = NPC + "/players/alice"
                self.assertIn(place, store._owed.reached)
                self.assertEqual(store.forget_audience(A), 0)
                self.assertNotIn(place, store._owed.reached)
                self.assertIn(NPC + "/players/bob", store._owed.reached)
                if kind == "sqlite":
                    self.assertNotIn(place, (self.memory_dir / ".return").read_text(encoding="utf-8"))

    def test_a_group_shaped_file_is_not_a_complete_listing(self):
        for i, name in enumerate((NPC, NPC + "/players", NPC + "/players/alice", NPC + "/world", "zones/zone-a")):
            with self.subTest(name):
                save = self.base / str(i)
                store = self.sqlite(save=save)
                target = save / "memory" / name
                target.parent.mkdir(parents=True, exist_ok=True)
                target.write_bytes(b"not a directory")
                place = NPC + "/players/alice"
                store._owe(lambda o: o.waits(place, (2, 1440)))
                with self.assertRaises(MemoryRuleError):
                    store.discard_after(5)
                with self.assertRaises(MemoryRuleError):
                    store.expire_log(100)
                if name.startswith(NPC) and not name.endswith("/world"):
                    with self.assertRaises(MemoryRuleError):
                        store.forget_audience(A)
                    self.assertEqual(store._owed.due(place)[0], 2)


    def test_erasure_forgets_the_name_even_on_an_incomplete_return(self):
        store = self.sqlite()
        store.record(ev(SECRET, A))
        store._owe(lambda owed: owed.unlisted_too((2, 1440)))
        store.forget_audience(A)
        self.assertNotIn("alice", (self.memory_dir / ".return").read_text(encoding="utf-8"))

    def test_an_index_can_disappear_between_read_and_score(self):
        store = self.sqlite()
        store.record(ev(SECRET, A))
        place = NPC + "/players/alice"
        events = store._recallable(place)
        store.forget_audience(A)
        with mock.patch.object(store, "_dir", return_value=None):  # even where an empty directory otherwise stays
            self.assertIsNone(store._held(place, events))
            self.assertEqual(store._keyword(place, ["key"], events), {})
            self.assertEqual(store._vectors([place], ("model", 2), events, list(events), None, None), {})


    def test_erasure_also_clears_an_old_return_after_the_group_is_gone(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                store.record(ev("旁人", B))
                place = NPC + "/players/alice"
                store._owe(lambda owed: owed.unlisted_too((2, 1440)).done(place))
                store.forget_audience(A)
                self.assertNotIn(place, store._owed.reached)

    def test_memory_must_be_a_directory(self):
        self.save.mkdir()
        (self.save / "memory").write_bytes(b"not a directory")
        for read_only in (True, False):
            with self.subTest(read_only), self.assertRaises(MemoryRuleError):
                SqliteStore(self.save, read_only=read_only).close()


    def test_a_split_keeps_the_earlier_return_of_each_group(self):
        owed = STORES.Owed({"base": (5, 90), "a": (2, 70), "b": (8, 80)})
        self.assertEqual(owed.passed_on("base", ["a", "b", "c"]).behind, {"a": (2, 70), "b": (5, 90), "c": (5, 90)})

    def test_an_unsplit_index_forgets_erased_words(self):
        store = self.sqlite(grouped=False)
        store.record(ev(SECRET, A))
        self.texts(store, A, SECRET)
        self.assertIn(NPC, store._indexes)
        store.forget_audience(A)
        self.assertNotIn(NPC, store._indexes)

    def test_an_unsplit_search_scores_only_readable_words(self):
        store = self.sqlite(grouped=False)
        event = store.record(ev(SECRET, A))
        store.record(ev("另一個人的鑰匙", B))
        terms = STORES.query_tokens("鑰匙")
        self.assertEqual(store._keyword(NPC, terms, {event.id: event}), STORES.keyword_scores(terms, {event.id: SECRET}))

    def test_each_audience_has_its_own_directory_and_the_ids_are_shared(self):
        store = self.sqlite()
        ids = [store.record(ev(f"第{n}句話。", audience)).id for n, audience in enumerate((WORLD, A, B, A, WORLD))]
        store.record(ev("賣出一盞燈。", A, npc=TRADER))
        self.assertEqual(ids, [f"e-{n:06d}" for n in range(1, 6)])
        self.assertEqual([e.id for e in store.events(NPC)], ids)
        root = self.memory_dir / NPC
        self.assertEqual(sorted(p.name for p in root.iterdir() if not p.name.startswith(".")),
                         ["next_id", "players", "world"])
        for group, held in (("world", ["e-000001", "e-000005"]), ("players/alice", ["e-000002", "e-000004"]),
                            ("players/bob", ["e-000003"])):
            lines = (root / group / "events.jsonl").read_text(encoding="utf-8").splitlines()
            self.assertEqual([json.loads(line)["id"] for line in lines], held)
            self.assertRegex((root / group / "version").read_text(), rf"\A[0-9a-f]{{32}} {len(held)}\n\Z")
        self.assertTrue((self.memory_dir / "zones" / "zone-a" / TRADER / "players" / "alice" / "events.jsonl").is_file())

    def test_an_event_without_an_audience_follows_the_ids_imported_for_a_player(self):
        store = self.sqlite()
        first = ev("先來的客人。", A, id="e-000001")
        store.import_memory(NPC, A, [first])
        second = store.record(ev("又來了一位。", None))
        self.assertEqual(second.id, "e-000002")
        self.assertEqual(store.events(NPC), [first, second])

    def test_a_lost_counter_is_made_again_past_the_ids_of_every_group(self):
        store = self.sqlite()
        for audience in (WORLD, B, A):
            store.record(ev("一句話。", audience))
        for damage in (lambda path: path.unlink(), lambda path: path.write_text("not a number\n")):
            damage(self.memory_dir / NPC / "next_id")
            top = max(int(e.id[2:]) for e in store.events(NPC))
            self.assertEqual(int(store.record(ev("又一句話。", WORLD)).id[2:]), top + 1)

    def turns(self, store, player, start, count, *, flag=None):
        """`count` committed turns of `player` with the keeper, six hours apart, as a session records them."""
        world = World(zones_of_pack(FIXTURE)[0]["zone-a"])
        for n in range(start, start + count):
            told = {"narration": f"第{n}陣海風吹過堤面。", "dialogue": [{"speaker": "老船家", "line": f"第{n}回了。"}]}
            for event in turn_events(world, turn=n, minute=n * 360, cast={NPC}, records=lambda npc: True,
                                     player_input=f"第{n}次來看海。", plan=None, scene=told, flags=[flag] if flag else [],
                                     recalled={}, audience=player):
                store.record(event)

    def test_ordinary_turns_never_push_out_a_world_flag_the_world_remembers(self):
        """RFC-0003 §2.3, the acceptance case played as turns are: bob rang the bell; alice's plain turns, over many
        phases of many days, fill the world's group and her own past the limit."""
        rules = dict(POLICY.TIER_RULES, COMPANION=replace(POLICY.TIER_RULES["COMPANION"], max_events=20))
        with mock.patch.object(POLICY, "TIER_RULES", rules):
            for kind, store in self.stores():
                with self.subTest(kind):
                    self.turns(store, B, 0, 1, flag="harbor_bell_rung")
                    bobs = [e.text for e in store.events(NPC) if e.audience == B]
                    self.turns(store, A, 1, 60)
                    self.assertEqual(len([e for e in store.events(NPC) if e.audience == WORLD]), 61)
                    store.consolidate(NPC, now_minute=61 * 360)
                    world = [e for e in store.events(NPC) if e.audience == WORLD]
                    self.assertEqual((len(world), [e.turn for e in world if e.flags]), (20, [0]))
                    self.assertEqual([e.turn for e in world if not e.flags], list(range(42, 61)))      # the newest scenes
                    self.assertEqual([e.text for e in store.events(NPC) if e.audience == B], bobs)
                    own, public, _ = store.core_parts(NPC, "player:carol")
                    self.assertEqual((own, public.count("引擎確認成立：harbor_bell_rung。")), ("", 1))
                    self.assertIn("harbor_bell_rung", core_for_request(own, public, {}, set(), 1200))

    def test_the_worlds_flags_make_room_for_each_other_only_when_they_alone_are_too_many(self):
        rules = dict(POLICY.TIER_RULES, COMPANION=replace(POLICY.TIER_RULES["COMPANION"], max_events=20))
        with mock.patch.object(POLICY, "TIER_RULES", rules):
            for kind, store in self.stores():
                with self.subTest(kind):
                    for n in range(25):
                        store.record(saw(f"引擎確認成立：flag_{n}。", WORLD, minute=n * 360, turn=n, flags=(f"flag_{n}",)))
                    store.record(saw("在場的有一位玩家、老船家。", WORLD, minute=9100, turn=30, kind="scene", importance=4))
                    store.record(saw("她收下了信物。", A, minute=0, turn=0, flags=("keepsake_received",)))
                    for n in range(25):
                        store.record(ev(f"玩家說：「第{n}顆石頭。」", A, minute=9000 + n, turn=31 + n))
                    store.consolidate(NPC, now_minute=9100)
                    self.assertEqual([e.turn for e in store.events(NPC) if e.audience == WORLD], list(range(5, 25)))
                    self.assertFalse([e for e in store.events(NPC) if e.audience == A and e.flags])    # a player's: as ever

    def test_one_players_events_take_no_room_from_another_or_the_world(self):
        """Alice fills her group past its limit and consolidates; bob's events and core impressions and the world's are
        all still there (`test_ordinary_turns_never_push_out_a_world_flag_the_world_remembers` for the world's own)."""
        rules = dict(POLICY.TIER_RULES, COMPANION=replace(POLICY.TIER_RULES["COMPANION"], max_events=20))
        with mock.patch.object(POLICY, "TIER_RULES", rules):
            for kind, store in self.stores():
                with self.subTest(kind):
                    for n in range(3):
                        store.record(ev(f"玩家說：「第{n}盞燈是我點的。」", B, minute=1))
                        store.record(saw(f"引擎確認成立：flag_{n}。", WORLD, minute=1, importance=6))
                    for n in range(60):
                        store.record(ev(f"玩家說：「我把第{n}顆石頭丟進海裡，水花濺得很高很高。」", A, minute=50,
                                        importance=10))
                    report = store.consolidate(NPC, now_minute=100)
                    self.assertEqual((report.status, report.trimmed, report.kept), ("consolidated", 40, 26))
                    self.assertEqual(len(store.events(NPC, audience=B)), 6)             # three of his, three of the world
                    self.assertEqual(len([e for e in store.events(NPC) if e.audience == A]), 20)
                    bobs = store.core(NPC, audience=B)
                    self.assertEqual((bobs.count("盞燈是我點的"), bobs.count("引擎確認成立")), (3, 3))
                    self.assertNotIn("石頭", bobs)
                    own, public, _ = store.core_parts(NPC, A)
                    request = core_for_request(own, public, {}, set(), 1200)
                    self.assertEqual(request.count("引擎確認成立"), 3)           # nor in her own request
                    self.assertLessEqual(len(request), 1200)

    def test_two_player_ids_that_differ_only_in_case_never_share_a_directory(self):
        store = self.sqlite()
        store.record(ev("小寫的話。", "player:alice"))
        store.record(ev("大寫的話。", "player:Alice"))
        self.assertNotEqual(player_dir("alice").casefold(), player_dir("Alice").casefold())
        self.assertEqual(self.texts(store, "player:alice", "小寫 大寫"), ["小寫的話。"])
        self.assertEqual(self.texts(store, "player:Alice", "小寫 大寫"), ["大寫的話。"])
        self.assertEqual(store.forget_audience("player:Alice"), 1)
        self.assertEqual(self.texts(store, "player:alice", "小寫 大寫"), ["小寫的話。"])

    def test_both_stores_and_both_searches_rank_the_two_groups_as_one_ledger(self):
        """The world's group and the player's are scored together, and another player's events never count."""
        said = [("港口起霧了，船都沒出海。", WORLD), ("老船家說霧裡有鐘聲。", A), ("霧散了。", A), ("鐘響了三聲。", WORLD),
                ("燈塔的燈滅了。", B), ("霧霧霧霧。", B)]
        alone = InMemoryStore(policy=KEEPS)                            # what alice may read, in one ledger
        for text, audience in said:
            if audience != B:
                alone.record(ev(text, None))
        made = self.stores()
        for _, store in made:
            for text, audience in said:
                store.record(ev(text, audience))
        for query in ("霧裡的鐘聲", "霧", "鐘 霧 燈塔", "船家出海"):
            wanted = [(r.text, round(r.score, 9)) for r in alone.recall(NPC, RecallQuery(query, now_minute=20))]
            for kind, store in made:
                for backend in (("fts5", "like") if kind == "sqlite" else ("fts5",)):
                    with self.subTest(query, store=kind, backend=backend), \
                            mock.patch.object(SqliteStore, "_backend", lambda self, b=backend: b):
                        got = [(r.text, round(r.score, 9))
                               for r in store.recall(NPC, RecallQuery(query, now_minute=20, audience=A))]
                        self.assertEqual(got, wanted)
                        if kind == "sqlite":
                            for place in list(store._indexes):
                                store._discard(place)

    def test_the_vector_bounds_are_one_recalls_both_groups_together(self):
        for kind, store in self.stores():
            with self.subTest(kind), mock.patch.object(STORES, "MAX_VECTOR_EVENTS", 5):
                for n in range(6):
                    store.record(ev(f"世界的第{n}件事。", WORLD, minute=n))
                    store.record(ev(f"她的第{n}件事。", A, minute=n))
                    store.record(ev(f"他的第{n}件事。", B, minute=n))
                model = FakeEmbedding()
                embedded = []
                real = model.embed
                with mock.patch.object(model, "embed", lambda texts: (embedded.append(list(texts)), real(texts))[1]):
                    store.recall(NPC, RecallQuery("某件事", now_minute=10, audience=A, embedding=model,
                                                  budget=RecallBudget(2)))
                    self.assertEqual([len(texts) for texts in embedded], [1, 5])      # the query, then one batch
                    self.assertFalse(any("他的" in text for text in embedded[1]))
                    store.recall(NPC, RecallQuery("某件事", now_minute=10, audience=A, embedding=model,
                                                  budget=RecallBudget(1)))
                    self.assertEqual(len(embedded), 3)                                  # the vectors were kept

    def test_an_inference_stays_in_the_group_of_what_it_rests_on(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                mine = store.record(ev(f"玩家說：「{SECRET}。」", A))
                with self.assertRaises(MemoryRuleError):
                    store.record(ev("大家都知道鑰匙在哪。", WORLD, origin="inferred", kind="impression", evidence=(mine.id,)))
                store.record(ev("她信任我。", A, origin="inferred", kind="impression", evidence=(mine.id,)))

    def test_a_single_player_memory_is_kept_as_it_always_was(self):
        store = self.sqlite(grouped=False)
        store.record(ev("霜落在渡口。", None))
        store.record(ev("賣出一盞燈。", None, npc=TRADER))
        store.consolidate(NPC, now_minute=50)
        names = [name for name in files_below(self.memory_dir)]
        plain = [".lock", "consolidation.md", "core.md", "events.jsonl", "intents.jsonl", "next_id"]
        self.assertEqual(sorted(names), sorted([".lock"] + [f"{NPC}/{n}" for n in plain]
                                               + [f"zones/zone-a/{TRADER}/{n}" for n in plain]))
        self.assertNotIn("寫入時間", store.log(NPC))


# --------------------------------------------------------------------------- the one ledger of an earlier version


class SplitTests(GroupCase):
    """The save of an earlier version: one ledger, core and log per NPC, every audience in them."""

    QUERIES = ("鑰匙 燈塔", "霧 港口", "銅鐘", "燈", "玩家說 潮水", "老船家", "鐘 霧 鑰匙 燈 潮 船")

    def old_save(self) -> SqliteStore:
        """Written by a store without groups, as every version before them did; the store is still open."""
        store = self.sqlite(grouped=False)
        events = [saw("第 1 輪・清晨，燈港：在場的有玩家、老船家。引擎確認成立：harbor_bell_rung。", WORLD, turn=1, minute=5,
                      flags=("harbor_bell_rung",)),
                  saw("第 1 輪・清晨，燈港：在場的有玩家、老船家。引擎確認成立：harbor_bell_rung（敲響銅鐘）。", A, turn=1, minute=5,
                      flags=("harbor_bell_rung",)),
                  ev(f"玩家說：「{SECRET}。」", A, turn=2, minute=10),
                  saw("第 1 輪・清晨，燈港：在場的有玩家、老船家。", WORLD, turn=2, minute=10, kind="scene", importance=4),
                  ev("玩家說：「今天的霧好大，船出得去嗎？」", B, turn=3, minute=15),
                  ev("老船家湊近燈，看了看潮水。", B, turn=3, minute=15, origin="narrated", kind="scene", importance=3),
                  saw("第 1 輪・清晨，燈港：在場的有玩家、老船家。", WORLD, turn=3, minute=15, kind="scene", importance=4),
                  ev("玩家說：「潮水退了，我去撿燈芯。」", A, turn=4, minute=20)]
        for event in events:
            store.record(event)
        store.record(ev("她把鑰匙的事告訴了我，她信任我。", A, turn=4, minute=20, origin="inferred", kind="impression",
                        evidence=("e-000003",)))
        store.record(ev(f"玩家說：「我買一盞燈，別說{SECRET}。」", A, turn=4, minute=20, npc=TRADER))
        store.record(saw("市集開張了。", WORLD, turn=4, minute=20, npc=TRADER))
        store.consolidate(NPC, now_minute=30)
        store.consolidate(TRADER, now_minute=30)
        return store

    def recalled(self, store, **kw) -> dict:
        return {(audience, query, npc): sorted(self.texts(store, audience, query, npc=npc, **kw))
                for audience in (A, B, "player:carol", WORLD) for query in self.QUERIES for npc in (NPC, TRADER)}

    def state(self) -> dict[str, bytes]:
        """What every file of the memory holds, but the versions (each begins with a mark of its own); an empty file is as
        good as none."""
        return {name: data for name, data in files_below(self.memory_dir).items() if data and not name.endswith("/version")}

    def test_every_player_recalls_after_the_split_what_they_recalled_before_it(self):
        old = self.old_save()
        before = {kw: self.recalled(old, **dict(kw)) for kw in ((), (("limit", 50), ("max_chars", 20_000)))}
        shown = {audience: {line for line in old.core(NPC, audience=audience).splitlines() if line.startswith("- ")}
                 for audience in (A, B)}
        ids = [e.line() for e in old.events(NPC)]
        top = int(old.events(NPC)[-1].id[2:])
        old.close()
        store = self.sqlite()
        report = store.split_by_audience()
        self.assertEqual((report.npcs, report.events, report.dropped, report.failed), (2, len(ids) + 2, 0, 0))
        self.assertEqual([e.line() for e in store.events(NPC)], ids)          # every event as it was, its id too
        for kw, wanted in before.items():
            with self.subTest(kw):
                self.assertEqual(self.recalled(store, **dict(kw)), wanted)
        for audience, lines in shown.items():                                 # and no core line of theirs was lost
            self.assertLessEqual(lines, set(store.core(NPC, audience=audience).splitlines()))
        self.assertTrue(any(SECRET in text for text in self.texts(store, A, "鑰匙")))
        self.assertEqual(store.split_by_audience().npcs, 0)                   # done once
        self.assertEqual(int(store.record(ev("新的一句。", B)).id[2:]), top + 1)

    def test_a_store_in_memory_is_split_the_same_way(self):
        store = InMemoryStore(policy=KEEPS)
        for text, audience in ((f"玩家說：「{SECRET}。」", A), ("港口起霧了。", WORLD), ("玩家說：「有霧。」", B)):
            store.record(ev(text, audience))
        store.consolidate(NPC, now_minute=20)
        before = {a: self.texts(store, a, "鑰匙 霧") for a in (A, B)}
        store.group_by_audience()
        self.assertEqual({a: self.texts(store, a, "鑰匙 霧") for a in (A, B)}, before)
        self.assertEqual(sorted(store._events), [f"{NPC}/players/alice", f"{NPC}/players/bob", f"{NPC}/world"])
        self.assertNotIn(SECRET, store.core(NPC, audience=B))

    def test_a_split_stopped_at_any_point_ends_the_same_when_it_is_opened_again(self):
        """The process ends at each write the split makes, one after another: a store opened later finishes it, with
        the same files, and nobody recalls anything else meanwhile."""
        class Stopped(BaseException):
            pass

        old = self.old_save()
        wanted = self.recalled(old, limit=50, max_chars=20_000)
        old.close()
        kept = self.base / "kept"
        shutil.copytree(self.save, kept, ignore=shutil.ignore_patterns("*.lock"))
        control = self.sqlite()
        control.split_by_audience()
        control.close()
        done = self.state()
        self.assertFalse(any(name.count("/") == 1 and name.endswith((".md", ".jsonl")) for name in done), done)
        stops = 0
        for after in ("before the write", "after the write"):
            for point in itertools.count():
                shutil.rmtree(self.save)
                shutil.copytree(kept, self.save)
                store = self.sqlite()
                left = [point]

                def stopping(name):
                    real = getattr(SaveRoot, name)

                    def run(root, *args):
                        left[0] -= 1
                        if left[0] == -1 and after == "before the write":
                            raise Stopped
                        out = real(root, *args)
                        if left[0] == -1:
                            raise Stopped
                        return out
                    return mock.patch.object(SaveRoot, name, run)

                with stopping("write_atomic"), stopping("remove"), stopping("append"), stopping("mkdir"):
                    try:
                        store.split_by_audience()
                    except Stopped:
                        stops += 1
                store.close()
                if left[0] >= 0:
                    break                                     # past the last write
                with self.subTest(after, point=point):
                    again = self.sqlite()
                    self.assertEqual(self.recalled(again, limit=50, max_chars=20_000), wanted)
                    again.split_by_audience()
                    again.close()
                    self.assertEqual(self.state(), done)
        self.assertGreater(stops, 40)

    def test_what_an_earlier_version_wrote_since_joins_the_groups(self):
        """A world opened again by a version without groups: it finds no memory, writes one ledger beside the groups with
        ids that go on, and the next version with groups puts it into them."""
        self.old_save().close()
        store = self.sqlite()
        store.split_by_audience()
        before = [e.line() for e in store.events(NPC)]
        store.close()
        old = self.sqlite(grouped=False)
        late = old.record(ev("玩家說：「我換了一盞燈。」", A, turn=5))
        old.close()
        again = self.sqlite()
        self.assertEqual([e.line() for e in again.events(NPC)], before + [late.line()])
        self.assertFalse((self.memory_dir / NPC / "events.jsonl").exists())

    def test_a_store_that_only_reads_splits_nothing_and_shows_none_of_it(self):
        self.old_save().close()
        before = files_below(self.save)
        reader = SqliteStore(self.save, policy=KEEPS, read_only=True)
        self.addCleanup(reader.close)
        reader.group_by_audience()
        with self.assertRaises(MemoryRuleError):
            reader.recall(NPC, RecallQuery("鑰匙", now_minute=50, audience=B))
        self.assertEqual(files_below(self.save), before)

    def test_no_line_of_the_old_core_or_log_reaches_another_player(self):
        """The old core summed up every audience: a line written by hand, one that cites a public event but says a
        player's words, and the backups of the log are all gone, and so is a ledger line that is no event."""
        old = self.old_save()
        old.close()
        folder = self.memory_dir / NPC
        core = (folder / "core.md").read_text(encoding="utf-8")
        (folder / "core.md").write_text(core + f"\n## 作者設定\n- 傳說{SECRET}。（e-000001）\n\n## 手寫\n- 記得：{SECRET}。\n",
                                        encoding="utf-8")
        (folder / "consolidation.md").write_text(f"## 忘記\n\n- 備份：玩家說{SECRET}\n\n", encoding="utf-8")
        (folder / "events.jsonl").write_bytes((folder / "events.jsonl").read_bytes() + f"壞掉的一行 {SECRET}\n".encode())
        (folder / "index.sqlite").write_bytes(SECRET.encode())
        (folder / f"{TEMP_PREFIX}0123456789ab.tmp").write_bytes(SECRET.encode())
        store = self.sqlite()
        self.assertEqual(store.split_by_audience().dropped, 1)
        for audience in (B, "player:carol", WORLD):
            self.assertNotIn(SECRET, store.core(NPC, audience=audience))
            self.assertFalse(any(SECRET in t for t in self.texts(store, audience, "鑰匙 燈塔")))
        for name, data in files_below(self.memory_dir).items():
            if "/players/alice/" not in name:
                self.assertNotIn(SECRET.encode(), data, name)
        self.assertIn("harbor_bell_rung", store.core(NPC, audience="player:carol"))      # made again from the ledger
        self.assertGreater(store.forget_audience(A), 0)
        self.assertNowhere(SECRET)

    def test_an_inference_that_rests_on_another_audience_is_in_no_group(self):
        def at(number, event):
            return replace(event, id=f"e-{number:06d}")
        events = [at(1, ev("甲的話。", A)), at(2, ev("公開的事。", WORLD)),
                  at(3, ev("從甲的話推得。", WORLD, origin="inferred", kind="impression", evidence=("e-000001",))),
                  at(4, ev("再往下推。", B, origin="inferred", kind="impression", evidence=("e-000003",))),
                  at(5, ev("從公開的事推得。", B, origin="inferred", kind="impression", evidence=("e-000002",))),
                  at(6, ev("沒有對象的事。", None))]
        audiences, unowned, lost = split_events(events)
        self.assertEqual({a: [e.id for e in held] for a, held in audiences.items()},
                         {A: ["e-000001"], WORLD: ["e-000002"], B: ["e-000005"]})
        self.assertEqual(([e.id for e in unowned], lost), (["e-000006"], 2))

    def test_a_single_player_memory_is_not_touched(self):
        store = self.sqlite(grouped=False)
        store.record(ev("霜落在渡口。", None))
        store.consolidate(NPC, now_minute=50)
        store.close()
        before = files_below(self.save)
        grouped = self.sqlite()
        self.assertEqual(grouped.split_by_audience().npcs, 0)
        self.assertEqual(self.texts(grouped, A, "霜 渡口"), [])
        self.assertEqual({k: v for k, v in files_below(self.save).items() if k in before}, before)

    def test_an_npc_that_cannot_be_split_is_refused_until_it_can_be(self):
        self.old_save().close()
        store = self.sqlite()
        log = self.memory_dir / NPC / "core.md"
        core = log.read_bytes()
        log.unlink()
        log.symlink_to(self.base / "elsewhere")
        self.assertEqual(store.split_by_audience().failed, 1)
        for use in (lambda: store.recall(NPC, RecallQuery("鑰匙", now_minute=50, audience=B)),
                    lambda: store.record(ev("新的話。", B)), lambda: store.core(NPC, audience=B),
                    lambda: store.forget_audience(A)):
            with self.assertRaises((MemoryRuleError, OSError)):
                use()
        with self.assertRaises(MemoryRuleError):
            store.discard_after(2)
        log.unlink()
        log.write_bytes(core)
        self.assertEqual({e.turn for e in store.events(NPC)}, {1, 2})        # split, then brought back to that save
        self.assertGreater(store.forget_audience(A), 0)
        self.assertNowhere(SECRET)


# --------------------------------------------------------------------------- deleting a player


class DeletionTests(GroupCase):
    def test_nothing_of_a_deleted_player_is_left_in_any_file(self):
        """The acceptance case: their words are in the ledger, the core, two backups of the log and the temporary file
        of a write that stopped; after the deletion no file of the memory holds them, and the others are unchanged."""
        store = self.sqlite()
        for npc in (NPC, TRADER):
            for n in range(3):
                store.record(ev(f"玩家說：「{SECRET}。」", A, minute=n, npc=npc))
            store.record(ev("玩家說：「霧好大。」", B, npc=npc))
            store.record(saw("港口起霧了。", WORLD, npc=npc))
            store.consolidate(npc, now_minute=20)
        store.record(ev(f"玩家又說：「{SECRET}！」", A, minute=9))
        store.forget(NPC, event_ids=[store.events(NPC)[-1].id])
        group = self.memory_dir / NPC / "players" / "alice"
        self.assertGreaterEqual((group / "consolidation.md").read_text(encoding="utf-8").count(SECRET), 3)
        (group / f"{TEMP_PREFIX}0123456789ab.tmp").write_bytes(SECRET.encode())
        others = {name: data for name, data in files_below(self.memory_dir).items() if "/players/alice/" not in name}
        self.assertEqual(store.forget_audience(A), 2)
        self.assertNowhere(SECRET)
        self.assertGone(group)
        self.assertEqual({k: v for k, v in files_below(self.memory_dir).items() if "/players/alice/" not in k}, others)
        self.assertEqual(sorted(self.texts(store, B, "霧")), sorted(["玩家說：「霧好大。」", "港口起霧了。"]))
        self.assertEqual(store.forget_audience(A), 0)
        top = max(int(e.id[2:]) for e in store.events(NPC))
        self.assertGreater(int(store.record(ev("回來了。", A)).id[2:]), top)           # an id removed is not given again

    def test_a_store_opened_without_groups_deletes_them_too(self):
        store = self.sqlite()
        store.record(ev(f"玩家說：「{SECRET}。」", A))
        store.close()
        self.assertEqual(self.sqlite(grouped=False).forget_audience(A), 1)
        self.assertNowhere(SECRET)

    def test_a_place_that_cannot_be_reached_is_said_once_the_rest_is_deleted(self):
        store = self.sqlite()
        store.record(ev(f"玩家說：「{SECRET}。」", A))
        store.record(ev(f"玩家說：「{SECRET}。」", A, npc=TRADER))
        (self.memory_dir / NPC / "players" / "alice" / "notes").mkdir()
        with self.assertRaises(MemoryRuleError) as caught:
            store.forget_audience(A)
        self.assertIn("removed 1 event(s)", str(caught.exception))
        self.assertNowhere(SECRET, self.memory_dir / "zones")
        (self.memory_dir / NPC / "players" / "alice" / "notes").rmdir()
        store.forget_audience(A)
        self.assertNowhere(SECRET)

    def test_a_deletion_waits_for_the_consolidation_writing_the_group_and_nothing_comes_back(self):
        """A turn of bob's consolidates the NPC and is writing alice's group when her deletion starts: the deletion
        ends after it, and what the consolidation wrote is gone as well."""
        for kind, store in self.stores():
            with self.subTest(kind):
                for n in range(3):
                    store.record(ev(f"玩家說：「{SECRET}。」", A, minute=n))
                store.record(ev("玩家說：「霧好大。」", B))
                writing, go_on, order = threading.Event(), threading.Event(), []
                real = store._replace

                def slow(place, *args, **kw):
                    if place.endswith("/players/alice"):
                        writing.set()
                        self.assertTrue(go_on.wait(10))
                    out = real(place, *args, **kw)
                    order.append(place)
                    return out

                with mock.patch.object(store, "_replace", slow):
                    consolidating = threading.Thread(target=store.consolidate, args=(NPC,), kwargs={"now_minute": 20})
                    consolidating.start()
                    self.assertTrue(writing.wait(10))
                    deleting = threading.Thread(target=lambda: (store.forget_audience(A), order.append("deleted")))
                    deleting.start()
                    deleting.join(0.2)
                    self.assertTrue(deleting.is_alive())                    # it waits for the group's lock
                    self.assertEqual(store._deleting, {"players/alice"})    # and whoever gets it later leaves it alone
                    go_on.set()
                    consolidating.join(10)
                    deleting.join(10)
                self.assertLess(order.index(f"{NPC}/players/alice"), order.index("deleted"))
                self.assertEqual(store._deleting, set())
                self.assertEqual({e.audience for e in store.events(NPC)}, {B})
                self.assertNotIn(SECRET, store.core(NPC) + store.log(NPC))
                if kind == "sqlite":
                    self.assertNowhere(SECRET)

    def test_while_a_player_is_being_deleted_nothing_is_written_for_them(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                for audience in (A, B):
                    store.record(ev("玩家說：「一句話。」", audience, turn=5))
                    store.record(ev("玩家說：「一句話。」", audience, turn=5))
                store._deleting.add("players/alice")
                with self.assertRaises(MemoryRuleError):
                    store.record(ev("新的話。", A))
                self.assertEqual(store.consolidate(NPC, now_minute=20).duplicates, 1)     # bob's alone
                self.assertEqual(store.discard_after(1), 1)
                self.assertEqual(len([e for e in store.events(NPC) if e.audience == A]), 2)
                store._deleting.clear()
                self.assertEqual(store.forget_audience(A), 2)


class WriteBegunBeforeDeletionTests(GroupCase):
    """RFC-0003 §2.3, RFC-0004 §2.12: once a deletion is reported done, nothing that began before it was done is written,
    for a host that calls the store itself too (a shared world holds the player's lock)."""

    def filled(self, store):
        for audience in (A, B):
            store.record(ev(f"玩家說：「{SECRET}。」" if audience == A else "玩家說：「霧好大。」", audience))

    def record_across(self, store, meanwhile, *, at="_home"):
        """A record of alice's that began, then `meanwhile` (all of it), then the rest of the record: what it raised."""
        real, out = getattr(store, at), []

        def paused(*args, **kw):
            found = real(*args, **kw)
            with mock.patch.object(store, at, real):
                meanwhile()
            return found
        with mock.patch.object(store, at, paused):
            try:
                store.record(ev(f"玩家又說：「{SECRET}！」", A))
            except MemoryRuleError as failure:
                out.append(failure)
        return out

    def test_a_record_that_began_before_the_deletion_is_never_written_after_it(self):
        for held_before in (True, False):                    # the player's first words to the NPC as well
            for kind, store in self.stores():
                with self.subTest(kind, held_before=held_before):
                    if held_before:
                        self.filled(store)
                    refused = self.record_across(store, lambda: store.forget_audience(A))
                    self.assertEqual(len(refused), 1)
                    self.assertNotIn("alice", str(refused[0]))
                    self.assertFalse([e for e in store.events(NPC) if e.audience == A])
                    if kind == "sqlite":
                        self.assertNowhere(SECRET)
                        self.assertGone(self.memory_dir / NPC / "players" / "alice")       # nor made for it
                    store.record(ev("我回來了。", A))                                        # what begins later is kept
                    self.assertEqual(self.texts(store, A, "回來"), ["我回來了。"])
                    self.assertFalse(self.record_across(store, lambda: store.forget_audience(B)))      # another's

    def test_a_record_begun_while_the_deletion_runs_is_refused_too(self):
        """Its first look finds the player not marked yet, or no more; the lock is given while another NPC's memory is
        still being deleted, or after everything is."""
        for kind, store in self.stores():
            with self.subTest(kind):
                self.filled(store)
                store.record(ev(f"玩家說：「{SECRET}。」", A, npc=TRADER))
                real, refused = store._erase, []

                def erase(place):
                    gone = real(place)
                    if place.startswith(NPC):                          # this NPC is done, the vendor is not
                        with self.assertRaises(MemoryRuleError):
                            store.record(ev(f"玩家又說：「{SECRET}！」", A))
                        refused.append(place)
                    return gone
                with mock.patch.object(store, "_erase", erase):
                    self.assertEqual(store.forget_audience(A), 2)
                self.assertEqual(len(refused), 1)
                self.assertFalse([e for npc in (NPC, TRADER) for e in store.events(npc) if e.audience == A])

    def test_a_record_given_the_lock_between_two_npcs_of_the_deletion_is_refused(self):
        """It began before the deletion, and its group was deleted while the vendor's still waits: nothing is done yet, and
        the mark alone says so (the player's first words to this NPC: no group was there to compare)."""
        store = self.sqlite()
        store.record(ev("玩家說：「霧好大。」", B))
        store.record(ev(f"玩家說：「{SECRET}。」", A, npc=TRADER))
        between, go_on = threading.Event(), threading.Event()
        real = store._erase

        def erase(place):
            if TRADER in place:
                between.set()
                self.assertTrue(go_on.wait(10))
            return real(place)
        deleting = threading.Thread(target=store.forget_audience, args=(A,))
        with mock.patch.object(store, "_erase", erase):
            refused = self.record_across(store, lambda: (deleting.start(), between.wait(10)))
            go_on.set()
            deleting.join(10)
        self.assertEqual(len(refused), 1)
        self.assertNowhere(SECRET)
        self.assertGone(self.memory_dir / NPC / "players" / "alice")

    def test_a_deletion_by_another_store_on_the_save_is_seen_by_the_groups_mark(self):
        store, other = self.sqlite(), self.sqlite()
        self.filled(store)
        self.assertEqual(len(self.record_across(store, lambda: other.forget_audience(A))), 1)
        self.assertNowhere(SECRET)
        self.assertGone(self.memory_dir / NPC / "players" / "alice")
        self.filled(store)                                              # deleted, and made again by a new turn
        self.assertEqual(len(self.record_across(
            store, lambda: (other.forget_audience(A), other.record(ev("我回來了。", A))))), 1)
        self.assertNowhere(SECRET)
        self.assertEqual(self.texts(store, A, "回來"), ["我回來了。"])
        self.assertFalse(self.record_across(store, lambda: other.record(ev("又一句。", A))))       # a write is no deletion

    def test_whoever_waits_for_the_lock_of_a_group_that_goes_finds_it_gone(self):
        """The deletion takes the lock file away with the directory while a record and a consolidation wait for it: neither
        goes on with a lock that keeps nobody out, and neither leaves a directory behind."""
        store = self.sqlite()
        self.filled(store)
        group = self.memory_dir / NPC / "players" / "alice"
        erasing, go_on, out = threading.Event(), threading.Event(), {}
        real = store._hold_ids

        def slow(rel, before):
            erasing.set()
            self.assertTrue(go_on.wait(10))
            return real(rel, before)

        def run(name, act):
            try:
                out[name] = act()
            except Exception as failure:
                out[name] = failure
        waiting = {"record": lambda: other.record(ev(f"玩家又說：「{SECRET}！」", A)),
                   "consolidate": lambda: other.consolidate(NPC, now_minute=20)}
        other = self.sqlite()                                            # it knows nothing of the first one's marks
        other.events(NPC)
        with mock.patch.object(store, "_hold_ids", slow):
            deleting = threading.Thread(target=run, args=("delete", lambda: store.forget_audience(A)))
            deleting.start()
            self.assertTrue(erasing.wait(10))
            threads = [threading.Thread(target=run, args=item) for item in waiting.items()]
            for thread in threads:
                thread.start()
            for thread in threads:
                thread.join(0.2)
            self.assertTrue(all(thread.is_alive() for thread in threads))
            go_on.set()
            for thread in [deleting, *threads]:
                thread.join(10)
        self.assertEqual(out["delete"], 1)
        self.assertIsInstance(out["record"], MemoryRuleError)
        self.assertEqual((out["consolidate"].status, out["consolidate"].failures), ("consolidated", ()))
        self.assertNowhere(SECRET)
        self.assertGone(group)
        self.assertEqual({e.audience for e in other.events(NPC)}, {B})

    def test_what_stays_of_a_deleted_player_is_no_group_and_takes_nobodys_place(self):
        """Where the directory of a deleted group cannot be taken away (Windows; elsewhere the store is told that
        its root is one) it is left with its lock file: nothing goes through it again, and it is not counted against how
        many players an NPC may remember."""
        with mock.patch.object(STORES, "MAX_MEMORY_ENTRIES", 6), mock.patch.object(STORES, "MAX_GROUP_ENTRIES", 64):
            store = self.sqlite()
            store.root.backend = "windows"
            store.record(ev("霧好大。", WORLD))
            for n in range(12):
                store.record(ev(f"我是{n}號。", f"player:p{n}"))
                self.assertEqual(store.forget_audience(f"player:p{n}"), 1)
            players = self.memory_dir / NPC / "players"
            self.assertEqual(len(list(players.iterdir())), 12)
            self.assertEqual(store._places(), ([(f"{NPC}/world", True)], True))
            for n in range(6):
                store.record(ev("我來了。", f"player:q{n}"))
            with self.assertRaisesRegex(MemoryRuleError, "as many entries as a store lists"):         # those who are there count
                store.record(ev("我也來了。", "player:q6"))
            store.record(ev("我回來了。", "player:p3"))
            store.close()
            again = self.sqlite()
            again.root.backend = "windows"
            again.discard_after(100)
            self.assertEqual(len(again.events(NPC)), 8)
            self.assertEqual(again.forget_audience("player:q0"), 1)

    def test_a_memory_full_of_what_is_left_of_deleted_players_is_read_whatever_opens_it(self):
        """As many directories as one listing reads: another is not made, so a store opened later still reads those that are
        there; and one that can take such directories away (the save was brought to Linux) does, and goes on."""
        with mock.patch.object(STORES, "MAX_MEMORY_ENTRIES", 6), mock.patch.object(STORES, "MAX_GROUP_ENTRIES", 20):
            store = self.sqlite()
            store.root.backend = "windows"
            store.record(ev("我來了。", "player:q0"))
            players = self.memory_dir / NPC / "players"
            for n in range(19):
                store.record(ev(f"我是{n}號。", f"player:p{n}"))
                store.forget_audience(f"player:p{n}")
            self.assertEqual(len(list(players.iterdir())), 20)
            with self.assertRaisesRegex(MemoryRuleError, "as many entries as a store lists"):
                store.record(ev("沒有地方了。", "player:late"))
            store.record(ev("我又來了。", "player:q0"))
            store.close()
            reader = SqliteStore(self.save, policy=KEEPS, read_only=True)
            self.addCleanup(reader.close)
            reader.group_by_audience()
            self.assertEqual(len(reader.events(NPC, audience="player:q0")), 2)
            for backend in ("windows", None):
                with self.subTest(backend=backend):
                    again = self.sqlite()
                    if backend is not None:
                        again.root.backend = backend
                    again.discard_after(100)
                    self.assertEqual(len(again.events(NPC)), 2)
                    if again.root.backend == "posix":
                        self.assertEqual([p.name for p in players.iterdir()], ["q0"])
                        again.record(ev("這裡有位子了。", "player:late"))
                    again.close()

    @unittest.skipUnless(backend_name() == "posix", "a lock file that may be open stays on this platform")
    def test_what_an_earlier_version_left_of_a_deleted_player_goes_when_the_memory_is_opened(self):
        store = self.sqlite()
        self.filled(store)
        left = self.memory_dir / NPC / "players" / "p_gone"
        left.mkdir(mode=0o700)
        (left / ".lock").touch(0o600)
        store.close()
        self.sqlite().discard_after(100)
        self.assertFalse(left.exists())
        self.assertTrue((self.memory_dir / NPC / "players" / "alice" / "events.jsonl").is_file())


# --------------------------------------------------------------------------- one group that cannot be read


class BrokenGroupTests(GroupCase):
    """RFC-0003 §2.3: each group is consolidated on its own: one that cannot be read or written is left as it is, and the
    NPC's others are consolidated all the same."""

    def filled(self, store):
        for audience in (WORLD, A, B):
            for n in range(2):
                store.record(ev("玩家說：「霧好大。」", audience, minute=n))

    def ledger_a_link(self, group: Path):
        (group / "events.jsonl").rename(group / "kept")
        (group / "events.jsonl").symlink_to("kept")

    def ledger_a_directory(self, group: Path):
        (group / "events.jsonl").rename(group / "kept")
        (group / "events.jsonl").mkdir()

    def group_a_file(self, group: Path):
        group.rename(self.base / "kept")
        group.write_bytes(b"")

    def mend(self, group: Path):
        if group.is_file():
            group.unlink()
            (self.base / "kept").rename(group)
            return
        ledger = group / "events.jsonl"
        ledger.unlink() if ledger.is_symlink() else ledger.rmdir()
        (group / "kept").rename(ledger)

    def test_the_other_groups_are_consolidated_and_the_report_says_one_was_left(self):
        def at_once(store):
            return store.consolidate(NPC, now_minute=20)

        def later(store):
            prepared = store.prepare_consolidation(NPC, now_minute=20)
            self.assertEqual((len(prepared.groups), len(prepared.failures)), (2, 1))
            return store.commit_consolidation(prepared)
        for damage in (self.ledger_a_link, self.ledger_a_directory, self.group_a_file):
            for broken, whole in (("players/alice", B), ("world", A)):
                for run in (at_once, later):
                    with self.subTest(damage.__name__, broken=broken, run=run.__name__):
                        shutil.rmtree(self.save, ignore_errors=True)
                        store = self.sqlite()
                        self.filled(store)
                        if damage == self.group_a_file:                    # a store that has not seen the group whole
                            store.close()
                            store = self.sqlite()
                        group = self.memory_dir / NPC / broken
                        damage(group)
                        report = run(store)
                        self.assertEqual((report.status, report.duplicates, len(report.failures)), ("consolidated", 2, 1))
                        self.assertNotIn("alice", repr(report))
                        name = "players/bob" if whole == B else "players/alice"
                        self.assertIn("霧好大", (self.memory_dir / NPC / name / "core.md").read_text(encoding="utf-8"))
                        self.mend(group)
                        report = store.consolidate(NPC, now_minute=30)             # and that one the next time
                        self.assertEqual((report.duplicates, report.failures), (1, ()))

    def test_a_group_that_cannot_be_written_or_brought_back_stops_no_other(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                self.filled(store)
                prepared = store.prepare_consolidation(NPC, now_minute=20)
                real = store._replace

                def full(place, *args, **kw):
                    if place.endswith("/alice"):
                        raise OSError(28, "No space left on device")
                    return real(place, *args, **kw)
                with mock.patch.object(store, "_replace", full):
                    report = store.commit_consolidation(prepared)
                self.assertEqual((report.duplicates, report.failures), (2, ("OSError",)))
                self.assertEqual(report.to_json()["failures"], ["OSError"])
                store._owed = store._owed.waits(f"{NPC}/players/alice", (0, 1440))             # a return that could not be made
                with mock.patch.object(store, "_discard_place", side_effect=TimeoutError):
                    report = store.consolidate(NPC, now_minute=30)
                self.assertEqual((report.status, report.failures), ("skipped", ("MemoryRuleError",)))
                self.assertNotIn("failures", store.consolidate(NPC, now_minute=30).to_json())


# --------------------------------------------------------------------------- a player's inference about the world


class WorldEvidenceTests(GroupCase):
    """A player's inference may rest on what the world knows (an earlier version recorded such ones, and the split keeps
    them): it stands as long as the world's group holds what it rests on, as it did in the one ledger."""

    RULES = dict(POLICY.TIER_RULES, COMPANION=replace(POLICY.TIER_RULES["COMPANION"], max_events=6))
    THOUGHT = "她相信鐘是為她敲的。"

    def split(self, *public):
        """Each kind of store, split from one ledger: the events `public` of the world, a word of alice's, and her
        inference resting on the world's first and on her own."""
        self.save_no = getattr(self, "save_no", 0) + 1
        self.save = self.base / f"save{self.save_no}"
        self.memory_dir = self.save / "memory"
        for kind, store in (("memory", InMemoryStore(policy=KEEPS)), ("sqlite", self.sqlite(grouped=False))):
            held = [store.record(event) for event in public]
            own = store.record(ev("玩家說：「我聽見鐘聲。」", A))
            thought = store.record(ev(self.THOUGHT, A, origin="inferred", kind="impression",
                                      evidence=(held[0].id, own.id)))
            store.group_by_audience()
            store.split_by_audience()
            yield kind, store, held, own, thought

    def thoughts(self, store) -> list[tuple]:
        return [e.evidence for e in store.events(NPC) if e.text == self.THOUGHT]

    def test_it_stands_through_every_consolidation_and_is_in_her_core_alone(self):
        for run in ("at once", "later"):
            for kind, store, (bell,), own, thought in self.split(saw("引擎確認成立：bell。", WORLD)):
                with self.subTest(kind, run=run):
                    for day in (1, 2, 3):
                        if run == "at once":
                            report = store.consolidate(NPC, now_minute=day * 1440)
                        else:
                            prepared = store.prepare_consolidation(NPC, now_minute=day * 1440)
                            over = store.core_parts(NPC, A, prepared=prepared)
                            report = store.commit_consolidation(prepared)
                            self.assertEqual(store.core_parts(NPC, A), over)
                        self.assertEqual((report.unsupported, self.thoughts(store)), (0, [(bell.id, own.id)]))
                        self.assertIn(self.THOUGHT, store.core(NPC, audience=A))
                        self.assertIn(self.THOUGHT, store.core(NPC))
                        self.assertNotIn(self.THOUGHT, store.core(NPC, audience=B))
                        store.record(ev(f"玩家說：「第{day}天。」", A, minute=day * 1440, turn=day))
                    self.assertTrue(self.texts(store, A, "相信"))

    def test_a_return_that_changes_nothing_leaves_her_group_as_it_is(self):
        for kind, store, _, _, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
            with self.subTest(kind):
                store.consolidate(NPC, now_minute=20)
                place = f"{NPC}/players/alice"
                before = (store._version(place), store.core(NPC, audience=A))
                self.assertIn(self.THOUGHT, before[1])
                self.assertEqual(store.discard_after(100), 0)
                self.assertEqual((store._version(place), store.core(NPC, audience=A)), before)
                if kind == "sqlite":
                    store.close()
                    reader = SqliteStore(self.save, policy=KEEPS, read_only=True)
                    self.addCleanup(reader.close)
                    reader.group_by_audience()
                    reader.discard_after(100)
                    self.assertEqual(reader.core(NPC, audience=A), before[1])

    def test_it_follows_a_duplicate_of_the_worlds_to_the_one_that_stays(self):
        """Also when her own group has nothing new that day; and when the world's group could not be written as it was
        planned, hers waits for the next time with it."""
        bells = (saw("引擎確認成立：bell。", WORLD, minute=1), saw("引擎確認成立：bell。", WORLD, minute=2, turn=2))
        for new_words in (True, False):
            for kind, store, (first, second), own, _ in self.split(*bells):
                with self.subTest(kind, new_words=new_words):
                    if not new_words:
                        store._mark_consolidated(f"{NPC}/players/alice", 99)
                    prepared = store.prepare_consolidation(NPC, now_minute=20)
                    store.record(saw("引擎確認成立：lamp。", WORLD, turn=3, minute=19))       # another zone's turn
                    self.assertEqual(store.commit_consolidation(prepared).status, "conflict")
                    self.assertEqual(self.thoughts(store), [(first.id, own.id)])
                    self.assertEqual(store.consolidate(NPC, now_minute=20).duplicates, 1)
                    self.assertEqual(self.thoughts(store), [(second.id, own.id)])
                    self.assertIn(self.THOUGHT, store.core(NPC, audience=A))

    def test_what_the_world_lost_since_a_consolidation_was_computed_is_not_written_for_her(self):
        """A forget and a return go through an NPC's groups one after the other. A consolidation in which the world's group
        had nothing new, computed before one of them and written when it has done the world's and not hers yet, leaves hers
        alone: what her inference rests on is looked for again when it is written, not only when it was computed."""
        world = f"{NPC}/world"
        changes = {"forget": (lambda s, bell: s._forget(world, [bell.id], False, "忘記"), lambda s, bell: s.forget(NPC, event_ids=[bell.id])),
                   "return": (lambda s, bell: s._discard_place(world, 4, 1440), lambda s, bell: s.discard_after(4))}
        for change, (half, whole) in changes.items():
            for kind, store, (bell, _), own, _ in self.split(saw("引擎確認成立：bell。", WORLD, turn=5), saw("引擎確認成立：lamp。", WORLD)):
                with self.subTest(kind, change=change):
                    store.consolidate(NPC, now_minute=20)
                    for minute in (21, 22):
                        store.record(ev("玩家說：「霧好大。」", A, minute=minute))
                    prepared = store.prepare_consolidation(NPC, now_minute=30)
                    self.assertEqual([group.report.status for group in prepared.groups], ["skipped", "consolidated"])
                    before = store._version(f"{NPC}/players/alice")
                    half(store, bell)
                    self.assertEqual(store.commit_consolidation(prepared).status, "conflict")
                    self.assertEqual(store._version(f"{NPC}/players/alice"), before)
                    whole(store, bell)
                    self.assertEqual(self.thoughts(store), [])
                    self.assertNotIn(self.THOUGHT, store.core(NPC))
                    self.assertEqual(store.consolidate(NPC, now_minute=40).duplicates, 1)          # hers, the next time

    def test_a_world_that_could_not_be_read_when_it_was_computed_is_looked_at_when_it_is_written(self):
        """What it was computed on is not known: it is written when the world's group holds what it rests on, and left for the
        next time when it does not, or cannot be read still."""
        world = f"{NPC}/world"
        for what in ("there", "gone", "unreadable"):
            for kind, store, (bell,), own, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
                with self.subTest(kind, what=what):
                    store.consolidate(NPC, now_minute=20)
                    for minute in (21, 22):
                        store.record(ev("玩家說：「霧好大。」", A, minute=minute))
                    state, ledger = store._state, store._ledger

                    def broken(real):
                        def read(place):
                            if place == world:
                                raise OSError(5, "Input/output error")
                            return real(place)
                        return read
                    with mock.patch.object(store, "_state", broken(state)):
                        prepared = store.prepare_consolidation(NPC, now_minute=30)
                    self.assertEqual((len(prepared.groups), prepared.failures), (1, ("OSError",)))
                    before = store._version(f"{NPC}/players/alice")
                    if what == "gone":
                        store._forget(world, [bell.id], False, "忘記")
                    with mock.patch.object(store, "_ledger", broken(ledger) if what == "unreadable" else ledger):
                        report = store.commit_consolidation(prepared)
                    written = store._version(f"{NPC}/players/alice") != before
                    self.assertEqual((written, report.status, len(report.failures)),
                                     {"there": (True, "consolidated", 1), "gone": (False, "conflict", 1),
                                      "unreadable": (False, "skipped", 2)}[what])
                    if what == "gone":
                        store.forget(NPC, event_ids=[bell.id])
                        self.assertEqual(self.thoughts(store), [])
                    else:
                        self.assertEqual(self.thoughts(store), [(bell.id, own.id)])

    def test_what_else_the_world_learned_meanwhile_does_not_hold_her_group_back(self):
        for kind, store, (bell,), own, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
            with self.subTest(kind):
                store.consolidate(NPC, now_minute=20)
                for minute in (21, 22):
                    store.record(ev("玩家說：「霧好大。」", A, minute=minute))
                prepared = store.prepare_consolidation(NPC, now_minute=30)
                store.record(saw("引擎確認成立：lamp。", WORLD, turn=3, minute=29))                    # another zone's turn
                self.assertEqual(store.commit_consolidation(prepared).duplicates, 1)
                self.assertEqual(len(self.texts(store, A, "霧好大")), 1)
                self.assertEqual(self.thoughts(store), [(bell.id, own.id)])

    def test_it_goes_with_what_it_rests_on(self):
        many = [saw(f"引擎確認成立：lamp_{n}。", WORLD, minute=50 + n) for n in range(6)]
        with mock.patch.object(POLICY, "TIER_RULES", self.RULES):
            for kind, store, (bell, *_), _, _ in self.split(saw("引擎確認成立：bell。", WORLD, minute=0, importance=1), *many):
                with self.subTest(kind, what="trimmed"):
                    report = store.consolidate(NPC, now_minute=100)
                    self.assertEqual((report.trimmed, report.unsupported, self.thoughts(store)), (1, 1, []))
                    self.assertNotIn(self.THOUGHT, store.core(NPC))
        for kind, store, (bell,), _, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
            with self.subTest(kind, what="forgotten"):
                store.consolidate(NPC, now_minute=20)
                self.assertEqual(store.forget(NPC, event_ids=[bell.id]), 2)
                self.assertEqual(self.thoughts(store), [])
                self.assertNotIn(self.THOUGHT, store.core(NPC))

    def test_it_stays_when_something_else_of_hers_goes(self):
        for kind, store, (bell,), own, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
            with self.subTest(kind, what="forgotten"):
                other = store.record(ev("玩家說：「我不喜歡魚。」", A))
                store.consolidate(NPC, now_minute=20)
                self.assertEqual(store.forget(NPC, event_ids=[other.id]), 1)
                self.assertEqual(self.thoughts(store), [(bell.id, own.id)])
                self.assertIn(self.THOUGHT, store.core(NPC, audience=A))
        with mock.patch.object(POLICY, "TIER_RULES", self.RULES):
            for kind, store, (bell,), own, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
                with self.subTest(kind, what="trimmed"):
                    for n in range(8):
                        store.record(ev(f"玩家說：「第{n}條魚。」", A, minute=9, importance=1))
                    self.assertEqual(store.consolidate(NPC, now_minute=20).trimmed, 4)
                    self.assertEqual(self.thoughts(store), [(bell.id, own.id)])

    def test_while_the_worlds_group_cannot_be_read_it_is_not_judged(self):
        for kind, store, _, _, _ in self.split(saw("引擎確認成立：bell。", WORLD)):
            with self.subTest(kind):
                real = store._state

                def state(place):
                    if place.endswith("/world"):
                        raise OSError(5, "Input/output error")
                    return real(place)
                with mock.patch.object(store, "_state", state):
                    report = store.consolidate(NPC, now_minute=20)
                self.assertEqual((report.unsupported, report.failures), (0, ("OSError",)))
                self.assertEqual(len(self.thoughts(store)), 1)


# --------------------------------------------------------------------------- recalls beside a record


class RecallBesideRecordTests(GroupCase):
    def test_a_recall_goes_on_while_another_thread_adds_to_the_group_it_reads(self):
        """The events a recall was handed are not the index's to change: records and another recall made while it walks them
        (the world's group is every player's) neither stop it nor show in it."""
        for grouped, audience in ((True, WORLD), (False, None)):
            with self.subTest(grouped=grouped):
                shutil.rmtree(self.save, ignore_errors=True)
                store = self.sqlite(grouped=grouped)
                for n in range(3):
                    store.record(ev(f"潮水的第{n}件事。", audience))
                real, once = STORES.audience_visible, []

                def meanwhile(*args):
                    if not once:
                        once.append(1)

                        def others():
                            for n in range(3, 6):
                                store.record(ev(f"潮水的第{n}件事。", audience))
                            store.recall(NPC, RecallQuery("潮水", now_minute=20, audience=B))
                        thread = threading.Thread(target=others)
                        thread.start()
                        thread.join(10)
                    return real(*args)
                with mock.patch.object(STORES, "audience_visible", meanwhile):
                    found = store.recall(NPC, RecallQuery("潮水", now_minute=20, audience=A, limit=20))
                self.assertEqual(len(found), 3 if grouped else 0)          # an event without an audience is no player's
                again = store.recall(NPC, RecallQuery("潮水", now_minute=20, audience=A if grouped else None, limit=20))
                self.assertEqual(len(again), 6)

    def test_the_vectors_are_shared_by_recalls_side_by_side(self):
        """While one recall asks the model, another of the same NPC adds and drops vectors: neither stops the other, and the
        store's mutex is not held while the model is asked."""
        for kind, store in self.stores():
            with self.subTest(kind):
                for n in range(4):
                    store.record(ev(f"世界的第{n}件事。", WORLD, minute=n))
                    store.record(ev(f"他的第{n}件事。", B, minute=n))
                model, other = FakeEmbedding(), FakeEmbedding()
                real, asked = model.embed, []

                def embed(texts):
                    asked.append(len(texts))
                    if len(asked) == 2:                                    # her query is made, now the events
                        thread = threading.Thread(target=lambda: asked.append(store.recall(NPC, RecallQuery(
                            "某件事", now_minute=10, audience=B, embedding=other))))
                        thread.start()
                        thread.join(10)
                    return real(texts)
                with mock.patch.object(model, "embed", embed):
                    found = store.recall(NPC, RecallQuery("某件事", now_minute=10, audience=A, embedding=model))
                self.assertEqual(found.notes, [])
                self.assertEqual((len(asked), asked[2].notes), (3, []))


# --------------------------------------------------------------------------- a consolidation written later


class PreparedConsolidationTests(GroupCase):
    def filled(self, store):
        for audience in (A, B, WORLD):
            for n in range(2):
                store.record(ev(f"玩家說：「{SECRET}。」" if audience == A else "玩家說：「霧好大。」", audience, minute=n))

    def test_it_writes_nothing_until_it_is_committed_and_then_what_consolidate_would(self):
        for (kind, store), (_, control) in zip(self.stores(), [("", InMemoryStore(policy=KEEPS))] * 2):
            with self.subTest(kind):
                control = InMemoryStore(policy=KEEPS)
                control.group_by_audience()
                self.filled(store)
                self.filled(control)
                before = (files_below(self.save), store.events(NPC), store.core(NPC))
                prepared = store.prepare_consolidation(NPC, now_minute=20)
                self.assertEqual((files_below(self.save), store.events(NPC), store.core(NPC)), before)
                self.assertEqual(len(prepared.groups), 3)
                report = store.commit_consolidation(prepared)
                self.assertEqual(report, control.consolidate(NPC, now_minute=20))
                self.assertEqual(([e.line() for e in store.events(NPC)], store.core(NPC)),
                                 ([e.line() for e in control.events(NPC)], control.core(NPC)))
                self.assertEqual(store.consolidate(NPC, now_minute=30).status, "skipped")

    def test_a_recall_over_it_is_the_recall_its_commit_gives(self):
        """`recall` and `core_parts` with the prepared consolidation answer as they do once it is committed, scores and
        all; a group written meanwhile is read as it is."""
        rules = dict(POLICY.TIER_RULES, COMPANION=replace(POLICY.TIER_RULES["COMPANION"], max_events=6))
        query = RecallQuery("霧 鑰匙 燈 銅鐘", now_minute=60, audience=A, limit=20, max_chars=5000)
        with mock.patch.object(POLICY, "TIER_RULES", rules):
            for kind, store in self.stores():
                with self.subTest(kind):
                    for n in range(9):
                        store.record(ev(f"玩家說：「霧裡第{n % 7}盞燈。」", A, minute=n, importance=1 + n % 5))
                        store.record(saw(f"引擎確認成立：銅鐘_{n % 7}。", WORLD, minute=n, flags=(f"bell_{n % 7}",)))
                    unread = [(r.event, r.score) for r in store.recall(NPC, query)]
                    prepared = store.prepare_consolidation(NPC, now_minute=50)
                    over = [(r.event, round(r.score, 9)) for r in store.recall(NPC, query, prepared=prepared)]
                    parts = store.core_parts(NPC, A, prepared=prepared)
                    self.assertEqual([(r.event, r.score) for r in store.recall(NPC, query)], unread)       # not written
                    self.assertEqual(store.core_parts(NPC, A)[:2], ("", ""))
                    self.assertEqual(store.commit_consolidation(prepared).status, "consolidated")
                    self.assertEqual([(r.event, round(r.score, 9)) for r in store.recall(NPC, query)], over)
                    self.assertEqual(store.core_parts(NPC, A), parts)
                    self.assertTrue(parts[0] and parts[1])
                    store.record(ev("玩家說：「霧散了。」", A, turn=2, minute=55))
                    late = store.prepare_consolidation(NPC, now_minute=60)
                    store.record(ev("玩家說：「霧又來了。」", A, turn=3, minute=56))
                    texts = [r.text for r in store.recall(NPC, query, prepared=late)]
                    self.assertIn("玩家說：「霧又來了。」", texts)

    def test_one_computed_of_what_never_happened_is_not_written_over_what_did(self):
        """A turn the save does not hold said the same thing again; the consolidation folded the earlier event into its own, and before
        that was written the memory was to be brought back to the save, and could not be yet. It is brought back first: what the
        save holds is there afterwards, whichever of the two comes to it."""
        for grouped in (True, False):
            for kind, store in self.stores() if grouped else (("memory", InMemoryStore(policy=KEEPS)), ("sqlite", self.sqlite(grouped=False, save=self.save / "alone"))):
                with self.subTest(kind, grouped=grouped):
                    kept = store.record(saw("引擎確認成立：銅鐘。", WORLD if grouped else None, turn=1, minute=1, flags=("bell",)))
                    store.record(saw("引擎確認成立：銅鐘。", WORLD if grouped else None, turn=2, minute=2, flags=("bell",)))
                    prepared = store.prepare_consolidation(NPC, now_minute=30)
                    self.assertNotIn(kept.id, [e.id for group in prepared.groups for e in group.plan.events])       # (folded into the later)
                    with mock.patch.object(store, "_discard_place", side_effect=OSError(5, "Input/output error")), \
                            self.assertRaises(MemoryRuleError):
                        store.discard_after(1)
                    with mock.patch.object(store, "_discard_place", side_effect=OSError(5, "Input/output error")):
                        if grouped:                                   # still not: nothing is written there
                            self.assertEqual(len(store.commit_consolidation(prepared).failures), 1)
                        else:
                            with self.assertRaises(MemoryRuleError):
                                store.commit_consolidation(prepared)
                    self.assertEqual(store.commit_consolidation(prepared).status, "conflict")
                    self.assertEqual([e.id for e in store.events(NPC)], [kept.id])

    def test_a_group_written_or_deleted_meanwhile_keeps_what_it_holds(self):
        """The acceptance case: bob's turn read alice's group, she was deleted, a new turn of hers made the group
        again, and only then is the result written: it is dropped, and her old words are nowhere."""
        meanwhile = {
            "deleted": (lambda s: s.forget_audience(A), 0),
            "deleted and made again": (lambda s: (s.forget_audience(A), s.record(ev("我回來了。", A))), 1),
            "deleted and made again with as many writes": (
                lambda s: (s.forget_audience(A), s.record(ev("我回來了。", A)), s.record(ev("又見面了。", A))), 2),
        }
        for label, (change, held) in meanwhile.items():
            for kind, store in self.stores():
                with self.subTest(label, store=kind):
                    self.filled(store)
                    prepared = store.prepare_consolidation(NPC, now_minute=20)
                    change(store)
                    report = store.commit_consolidation(prepared)
                    self.assertEqual(report.status, "conflict")
                    self.assertEqual(len([e for e in store.events(NPC) if e.audience == A]), held)
                    self.assertEqual(len([e for e in store.events(NPC) if e.audience == B]), 1)      # the others are
                    self.assertNotIn(SECRET, store.core(NPC) + store.log(NPC))                       # consolidated
                    if kind == "sqlite":
                        self.assertNowhere(SECRET)

    def test_the_version_alone_refuses_a_result_computed_before(self):
        """Even were the files to read the same as before (their digests are compared too), a group made again or
        written since is another version."""
        for kind, store in self.stores():
            with self.subTest(kind):
                self.filled(store)
                prepared = store.prepare_consolidation(NPC, now_minute=20)
                store.forget_audience(A)
                store.record(ev("我回來了。", A))
                read = {group.place: group.fingerprint for group in prepared.groups}
                with mock.patch.object(store, "_fingerprint", lambda place: read[place]):
                    self.assertEqual(store.commit_consolidation(prepared).status, "conflict")
                self.assertEqual([e.text for e in store.events(NPC) if e.audience == A], ["我回來了。"])

    def test_every_write_of_a_group_changes_its_version(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                self.filled(store)
                place = f"{NPC}/players/alice"
                seen = [store._version(place)]
                for change in (lambda: store.record(ev("又一句。", A, turn=3)), lambda: store.consolidate(NPC, now_minute=9),
                               lambda: store.discard_after(2), lambda: store.forget(NPC, all=True)):
                    change()
                    seen.append(store._version(place))
                self.assertEqual(len(set(seen)), len(seen))
                self.assertEqual(len({v.split()[0] for v in seen}), 1)                 # one mark, the count grows
                self.assertEqual(sorted(seen, key=lambda v: int(v.split()[1])), seen)
                store.forget_audience(A)
                self.assertIsNone(store._version(place))
                store.record(ev("我回來了。", A))
                self.assertNotIn(store._version(place).split()[0], {v.split()[0] for v in seen})


# --------------------------------------------------------------------------- the backups' period


class BackupPeriodTests(GroupCase):
    NOW = 1_800_000_000

    def test_return_checks_the_player_listing_once_and_batches_progress(self):
        store = self.sqlite()
        for i in range(16):
            store.record(ev(SECRET, f"player:p{i}"))
        store.close()
        store = self.sqlite()
        with mock.patch.object(store, "_groups_listing", wraps=store._groups_listing) as listed:
            store.discard_after(1)
            self.assertLessEqual(listed.call_count, 3)
        bases, _ = store._bases()
        with mock.patch.object(store, "_bases", return_value=(bases, False)), \
                mock.patch.object(STORES.Owed, "_up_to_date", autospec=True, side_effect=STORES.Owed._up_to_date) as copies:
            with self.assertRaises(MemoryRuleError):
                store.discard_after(1)
            self.assertEqual(len(store._owed.reached), 16)
            self.assertLessEqual(copies.call_count, 1)

    def test_expiry_visits_every_npc(self):
        store = self.sqlite()
        for npc in (NPC, TRADER):
            for audience in (A, B):
                store.record(ev(SECRET, audience, npc=npc))
                store.record(ev(SECRET, audience, npc=npc))
            store.consolidate(npc, now_minute=10)
        with mock.patch.object(STORES, "MAX_GROUP_ENTRIES", 2):
            self.assertEqual(store.expire_log(store.clock() + DAY), 4)
            self.assertEqual(store.expire_log(store.clock() + DAY), 0)

    def test_backups_past_their_period_go_and_the_ledger_stays(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                for age, word in ((31, "很久以前"), (29, "不久以前")):
                    store.clock = lambda age=age: self.NOW - age * DAY
                    for audience in (A, WORLD):
                        store.record(ev(f"玩家說：「{word}。」", audience, turn=age))
                        store.record(ev(f"玩家說：「{word}。」", audience, turn=age))
                    store.consolidate(NPC, now_minute=age * 10)
                store.clock = lambda: self.NOW
                if kind == "sqlite":
                    for group in ("world", "players/alice"):
                        (self.memory_dir / NPC / group / f"{TEMP_PREFIX}00.tmp").write_bytes("很久以前".encode())
                before = [e.line() for e in store.events(NPC)]
                old, new = "## 整理：世界時間第 310 分", "## 整理：世界時間第 290 分"
                self.assertEqual((store.log(NPC).count(old), store.log(NPC).count(new)), (2, 2))
                self.assertEqual(store.expire_log(self.NOW - 30 * DAY), 2)
                self.assertEqual((store.log(NPC).count(old), store.log(NPC).count(new)), (0, 2))
                self.assertEqual([e.line() for e in store.events(NPC)], before)
                self.assertTrue(any("很久以前" in e.text for e in store.events(NPC)))         # what it still remembers
                self.assertEqual(store.expire_log(self.NOW - 30 * DAY), 0)
                if kind == "sqlite":
                    self.assertFalse([n for n in files_below(self.save) if n.endswith(".tmp")])

    def test_a_time_that_is_none_takes_no_backup(self):
        """Nothing is later than NaN: every backup would have been past its period."""
        for kind, store in self.stores():
            with self.subTest(kind):
                for turn in (1, 2):
                    store.record(ev("玩家說：「不久以前。」", A, turn=turn))
                store.consolidate(NPC, now_minute=10)
                kept = store.log(NPC)
                self.assertIn("## 整理", kept)
                for before in (float("nan"), True, None, "0"):
                    with self.assertRaises(MemoryRuleError):
                        store.expire_log(before)
                self.assertEqual(store.log(NPC), kept)

    def test_when_an_entry_was_written_is_read_off_its_own_line_alone(self):
        entry = stamped("## 忘記\n\n- 移除事件：1 筆\n\n", self.NOW)
        self.assertEqual(written_at(entry), self.NOW)
        self.assertEqual(entry.splitlines()[0], "## 忘記")
        late = f"- 寫入時間：2099-01-01T00:00:00Z"
        for forged in (f"## 忘記\n\n- 移除事件：1 筆\n{late}\n", f"## 忘記\n{late}\n\n", "## 忘記\n\n- 寫入時間：2026-13-40T00:00:00Z\n"):
            self.assertIsNone(written_at(forged))
            self.assertFalse(in_period(forged, 0, self.NOW))
        self.assertFalse(in_period(f"## 忘記\n\n{late}\n", 0, self.NOW))              # a time that has not come

    def test_the_largest_entry_of_a_group_still_fits_its_log(self):
        with mock.patch.object(STORES, "MAX_LOG_BYTES", 4096), \
                mock.patch.object(STORES, "MAX_ENTRY_BYTES", 4096 - len(STORES.LOG_TRIMMED.encode())):
            store = self.sqlite()
            for _ in range(60):
                store.record(ev("玩家說：「同一句話說了一遍又一遍。」", A))
            self.assertEqual(store.consolidate(NPC, now_minute=20).status, "consolidated")
            self.assertLessEqual((self.memory_dir / NPC / "players" / "alice" / "consolidation.md").stat().st_size, 4096)


# --------------------------------------------------------------------------- one thing said once


class SaidOnceTests(GroupCase):
    PUBLIC = "第 1 輪・清晨，燈港：在場的有玩家、老船家。引擎確認成立：bell。"
    PRIVATE = "第 1 輪・清晨，燈港：在場的有玩家、老船家、守燈人。引擎確認成立：bell（敲響銅鐘）。"

    def pair(self, store, turn=1, minute=5):
        public = store.record(saw(self.PUBLIC, WORLD, turn=turn, minute=minute, flags=("bell",)))
        return public, store.record(saw(self.PRIVATE, A, turn=turn, minute=minute, flags=("bell",)))

    def test_a_recall_gives_the_players_own_of_the_two_and_another_player_the_public_one(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                self.pair(store)
                store.record(saw("引擎確認成立：lamp。", A, flags=("lamp",)))       # another thing of the same turn
                self.assertEqual(sorted(self.texts(store, A, "銅鐘 燈港 bell lamp")), sorted([self.PRIVATE, "引擎確認成立：lamp。"]))
                self.assertEqual(self.texts(store, B, "銅鐘 燈港 bell"), [self.PUBLIC])

    def test_the_public_one_stands_when_the_players_own_is_not_chosen(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                self.pair(store)
                room = len(self.PUBLIC)                          # the player's, which says more, does not fit
                self.assertEqual(self.texts(store, A, "銅鐘 燈港 bell", max_chars=room), [self.PUBLIC])

    def test_what_a_dropped_one_leaves_is_filled(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                self.pair(store)
                store.record(ev("燈港的老人說起鐘。", A, importance=1))
                self.assertEqual(len(self.texts(store, A, "銅鐘 燈港 bell", limit=2)), 2)

    def core_request(self, store, audience, recalled=()):
        own, public, pairs = store.core_parts(NPC, audience)
        return core_for_request(own, public, pairs, set(recalled), 1200)

    def test_the_core_says_it_once_and_the_public_line_stands_unless_the_other_is_sent(self):
        for kind, store in self.stores():
            with self.subTest(kind):
                public, private = self.pair(store)
                store.consolidate(NPC, now_minute=20)
                self.assertEqual(cited(self.core_request(store, A)), {private.id})
                self.assertEqual(cited(self.core_request(store, B)), {public.id})
                # the player's own has left their core (no room there): the public line stands, unless it is recalled
                own, world, pairs = store.core_parts(NPC, A)
                self.assertEqual(pairs, {public.id: (private.id,)})
                self.assertEqual(cited(core_for_request("", world, pairs, set(), 1200)), {public.id})
                self.assertEqual(core_for_request("", world, pairs, {private.id}, 1200), "")

    def test_each_half_of_the_room_is_kept_and_what_one_does_not_use_goes_to_the_other(self):
        def core(section, count, start):
            lines = "".join(f"- 第{n}件事，說起來不長也不短，剛剛好。（e-{n:06d}）\n" for n in range(start, start + count))
            return f"# 核心印象\n\n{section}\n{lines}"
        def held(text, low, high):
            return sum(low <= int(i[2:]) < high for i in cited(text))
        long_own, long_world = core(RULES.SECTION_SAID, 40, 1), core(RULES.SECTION_FACTS, 40, 101)
        both = core_for_request(long_own, long_world, {}, set(), 1200)
        self.assertLessEqual(len(both), 1200)
        self.assertLessEqual(abs(held(both, 1, 100) - held(both, 101, 200)), 2)
        for own, world in ((long_own, core(RULES.SECTION_FACTS, 2, 101)), (core(RULES.SECTION_SAID, 2, 1), long_world)):
            shown = core_for_request(own, world, {}, set(), 1200)
            self.assertLessEqual(len(shown), 1200)
            self.assertGreater(len(shown), 1200 - 45)                         # no room for one line more
            self.assertEqual(min(held(shown, 1, 100), held(shown, 101, 200)), 2)
        # a line of the player's that comes in with the room the world left takes the world's of the same thing out
        own = core(RULES.SECTION_SAID, 25, 1)
        shown = core_for_request(own, core(RULES.SECTION_FACTS, 1, 101), {"e-000101": ("e-000025",)}, set(), 1200)
        self.assertEqual(held(shown, 101, 102) + (("e-000025" in cited(shown))), 1)

    def test_two_events_stand_for_each_other_only_when_one_holds_the_other(self):
        def at(number, event):
            return replace(event, id=f"e-{number:06d}")
        public = at(1, saw("公開。", WORLD, flags=("bell",)))
        same = dict(turn=1, flags=("bell",))
        for label, event, pairs in (("the same turn and flag", saw("私人。", A, **same), True),
                                    ("another turn", saw("私人。", A, turn=2, flags=("bell",)), False),
                                    ("another flag", saw("私人。", A, flags=("lamp",)), False),
                                    ("a scene", saw("私人。", A, kind="scene"), False),
                                    ("what was said", ev("私人。", A, **same), False)):
            with self.subTest(label):
                self.assertEqual(stand_ins([public, at(2, event)]), {"e-000001": ("e-000002",)} if pairs else {})


# --------------------------------------------------------------------------- the shared world


class SharedWorldGroupTests(SharedCase):
    TELL = [plan("把祕密低聲告訴老船家", ["老船家"], ["harbor_bell_rung"]),
            scene("你拉響銅鐘，又低聲說了一句話。", ["老船家"], [("老船家", "我記住了。")])]
    ASK = [plan("問老船家銅鐘的事", ["老船家"]), scene("老船家望向那座銅鐘。", ["老船家"], [("老船家", "是有人敲了它。")])]
    LOOK = [plan("和老船家一起看海", ["老船家"]), scene("你和老船家並肩看著海面。", ["老船家"], [("老船家", "明天會起霧。")])]
    PLAYERS = (("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a"))

    def world(self) -> SharedWorld:
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock)
        self.addCleanup(w.close)
        for player in self.PLAYERS:
            w.add_player(*player)
        return w

    def ask(self, w, player) -> str:
        """The memory block of the keeper in what the writer is sent for a turn of `player`."""
        model = script(*self.ASK)
        self.assertEqual(w.act(player, "我問老船家：銅鐘 harbor_bell_rung 是誰敲的？", model).status, "committed")
        writer = contents(model.calls[1]["messages"])
        return writer.split(f"===== memory: {NPC} =====")[1].split(f"===== /memory: {NPC} =====")[0]

    def test_what_the_world_remembers_is_of_a_player_and_never_of_this_one(self):
        """RFC-0003 §2.3: read by bob, the scene alice was in says 一位玩家, and his request says what that means, of older
        memories (玩家) too. Alice's plain turn still writes one event of what was seen: nothing was left out of it."""
        w = self.world()
        self.assertEqual(w.act("alice", "我和老船家看海。", script(*self.LOOK)).status, "committed")
        seen = [e for e in w.memory.events(NPC) if e.origin == "witnessed"]
        self.assertEqual([(e.audience, e.text) for e in seen], [(WORLD, "第 1 輪・上午，石燈港：在場的有一位玩家、老船家。")])
        model = script(*self.ASK)
        self.assertEqual(w.act("bob", "我問老船家銅鐘的事。", model).status, "committed")
        writer = model.calls[1]["messages"]
        self.assertIn("在場的有一位玩家、老船家", contents(writer))
        self.assertIn("「一位玩家」是當時在場的某位玩家，不一定是眼前這位", writer[0]["content"])
        self.assertIn("較早的記憶把這樣的人也寫成「玩家」", writer[0]["content"])
        self.assertEqual(w.act("alice", "我敲鐘。", script(*self.TELL)).status, "committed")
        flagged = [(e.audience, "在場的有一位玩家" in e.text) for e in w.memory.events(NPC) if e.flags]
        self.assertEqual(sorted(flagged), [(A, False), (WORLD, True)])                   # her own: with the trigger

    def test_a_flag_both_groups_remember_is_said_once_in_a_request_before_and_after_the_day_ends(self):
        for end_of_day in (False, True):
            with self.subTest(end_of_day=end_of_day):
                self.setUp()
                w = self.world()
                self.assertEqual(w.act("alice", f"我敲鐘，然後說：{SECRET}。", script(*self.TELL)).status, "committed")
                if end_of_day:
                    w.memory.consolidate(NPC, now_minute=w.layer.minute)
                    self.assertEqual(w.memory.core(NPC).count("引擎確認成立：harbor_bell_rung"), 2)     # one in each group
                bob, alice = self.ask(w, "bob"), self.ask(w, "alice")
                self.assertEqual(alice.count("引擎確認成立：harbor_bell_rung"), 1, alice)
                self.assertIn("引擎確認成立：harbor_bell_rung（", alice)            # her own: with the trigger
                self.assertEqual(bob.count("引擎確認成立：harbor_bell_rung"), 1, bob)
                self.assertNotIn("引擎確認成立：harbor_bell_rung（", bob)
                self.assertNotIn(SECRET, bob)
                self.assertEqual(SECRET in alice, end_of_day)                    # what she told it is in her core

    def test_a_world_saved_by_an_earlier_version_is_split_when_it_is_opened(self):
        with mock.patch.object(InMemoryStore.__mro__[1], "group_by_audience", lambda self: None):
            w = self.world()                                    # its store keeps one ledger, as every version before did
            self.assertEqual(w.act("alice", f"我敲鐘，然後說：{SECRET}。", script(*self.TELL)).status, "committed")
            self.assertEqual(w.act("bob", "我四處看看。", script(*self.LOOK)).status, "committed")
            w.memory.consolidate(NPC, now_minute=w.layer.minute)
            query = RecallQuery("銅鐘 鑰匙 老船家", now_minute=50, limit=50, max_chars=20_000)
            before = {a: {r.event.id for r in w.memory.recall(NPC, replace(query, audience=a))} for a in (A, B)}
            w.close()
        flat = self.save_dir / "memory" / NPC / "events.jsonl"
        self.assertIn(SECRET, flat.read_text(encoding="utf-8"))
        # a host whose own check fails leaves the old layout as it was
        held = files_below(self.save_dir)
        with self.assertRaises(RuntimeError):
            SharedWorld.open(self.zones, self.save_dir, verify=mock.Mock(side_effect=RuntimeError))
        self.assertEqual(files_below(self.save_dir), held)
        again = SharedWorld.open(self.zones, self.save_dir)
        self.addCleanup(again.close)
        self.assertFalse(flat.exists())
        self.assertTrue(any("split by player" in note for note in again.notes), again.notes)
        self.assertFalse(any(name in note for note in again.notes for name in ("alice", "bob", "阿石", SECRET)))
        self.assertEqual({a: {r.event.id for r in again.memory.recall(NPC, replace(query, audience=a))} for a in (A, B)},
                         before)
        self.assertGreater(again.forget_player_memory("alice"), 0)
        for name, data in files_below(self.save_dir / "memory").items():
            self.assertNotIn(SECRET.encode(), data, name)
        self.assertIn("harbor_bell_rung", self.ask(again, "bob"))
        self.assertEqual(again.act("alice", "我又回來了。", script(*PLAIN)).status, "committed")

    def test_a_turn_after_the_day_ended_says_a_group_was_left_and_never_whose(self):
        w = self.world()
        for n, player in enumerate(("alice", "bob")):
            self.assertEqual(w.act(player, "我和老船家看海。", script(*(self.LOOK, self.ASK)[n])).status, "committed")
        w.advance_clock(24 * 60)
        ledger = self.save_dir / "memory" / NPC / "players" / "alice" / "events.jsonl"
        ledger.unlink()
        ledger.mkdir()
        result = w.act("bob", "我敲鐘。", script(*self.TELL))
        self.assertEqual(result.status, "committed")
        notes = [note for note in result.notes if "組記憶" in note]
        self.assertEqual(len(notes), 1, result.notes)
        self.assertIn("老船家有 1 組記憶這次沒有整理", notes[0])
        [(npc_id, failures)] = result.memory_left_out               # the same, for the host's own log
        self.assertEqual((npc_id, len(failures)), (NPC, 1))
        self.assertIn(failures[0], notes[0])
        self.assertEqual(w.act("alice", "我四處看看。", script(*PLAIN)).memory_left_out, ())
        self.assertFalse(any(name in "".join(result.notes) for name in ("alice", "阿石", "bob", "小滿")), result.notes)
        self.assertTrue(w.memory.core(NPC, audience=B))

    def test_only_the_first_turn_after_a_day_reads_the_groups_of_the_others(self):
        """However many players an NPC has met, the end of a day costs one turn of the zone (the day is the world's)."""
        w = self.world()
        for n in range(20):
            w.memory.record(ev("玩家說：「霧好大。」", f"player:p{n}"))
        w.advance_clock(24 * 60)
        read, real = [], w.memory._state
        with mock.patch.object(w.memory, "_state", lambda place: (read.append(place), real(place))[1]):
            for player, turn, groups in (("alice", self.LOOK, 20), ("bob", self.ASK, 0), ("alice", self.TELL, 0)):
                read.clear()
                self.assertEqual(w.act(player, "我和老船家說話。", script(*turn)).status, "committed")
                self.assertEqual(len(read), groups)

    def test_the_backups_of_a_world_expire(self):
        w = self.world()
        self.assertEqual(w.expire_memory_backups(0), 0)
        for _ in range(2):
            w.memory.record(ev("同一句話。", A))
        w.memory.consolidate(NPC, now_minute=5)
        self.assertEqual(w.expire_memory_backups(w.memory.clock() - DAY), 0)
        self.assertEqual(w.expire_memory_backups(w.memory.clock() + 60), 1)
        bare = SharedWorld.create(self.zones, memory=False)
        self.addCleanup(bare.close)
        self.assertEqual(bare.expire_memory_backups(0), 0)


if __name__ == "__main__":
    unittest.main()
