#!/usr/bin/env python3
"""What the review of NPC memory found, for a world that plays with it (RFC-0003 §2.3, §2.7, §2.8; RFC-0004 §2.12): what is
owed to a memory nobody plays with, a conclusion whose grounds went with a return, two flags that read alike, what a request
says of other players by its numbers, whose memory a recall takes first, a return that waits over a start, a change that
stops part way, and how fast a world of short days forgets.

    python sdk/python/tests/test_memory_review.py
"""

from __future__ import annotations

import contextlib
import hashlib
import itertools
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

from test_shared_world import LIT, PLAIN, SharedCase, contents, plan, scene, script  # noqa: E402
from test_world_review import QuickLocks  # noqa: E402

from theseed.fs import SaveRoot  # noqa: E402
from theseed.llm import FakeDecision, ModelSet  # noqa: E402
from theseed.memory import (SPOKEN, InMemoryStore, MemoryEvent, MemoryRuleError, RecallQuery, ReturnNotKept, SqliteStore,  # noqa: E402
                            TierPolicy, renumbered)
from theseed.memory import stores as stores_mod  # noqa: E402
from theseed.session import MemoryPace, Session  # noqa: E402
from theseed.session.save import SaveError, SaveGame  # noqa: E402
from theseed.session.shared import SharedWorld  # noqa: E402
from theseed.world import World  # noqa: E402

NPC = "npc-harbor-keeper"
SECRET = "生鏽的鑰匙埋在燈塔下"
SCENES = ("你們聊起潮水，桶裡的水晃了一下。", "老船家指著堤外，說起去年那場大風。", "他把繩子繞過木樁，慢慢打了一個結。", "海鳥落在欄杆上，兩個人都沒有說話。",
          "燈火照著濕亮的石階，遠處有人收網。", "他從懷裡掏出一只舊懷錶，看了看又收回去。", "浪打上來，你們各自往後退了一步。")
TIERS = {"npc-harbor-keeper": "COMPANION"}
_told = itertools.count()


def talk(n: int | None = None) -> list:
    """A turn with the keeper, told in other words each time (one told as the last was is written again)."""
    n = next(_told) if n is None else n
    return [plan("和老船家聊潮水", ["老船家"]), scene(SCENES[n % len(SCENES)], ["老船家"], [("老船家", f"第 {n} 件事，潮水不會等人。")])]


def made(case, *players: str, **options) -> SharedWorld:
    """A world of its own memory in the case's save directory, those players in zone-a."""
    w = SharedWorld.create(case.zones, case.save_dir, pack_lock=case.lock, npc_tiers=TIERS, **options)
    case.addCleanup(w.close)
    for pid, name in (("alice", "阿石"), ("bob", "小滿")):
        if pid in (players or ("alice", "bob")):
            w.add_player(pid, name, "zone-a")
    return w


def event(origin="witnessed", text="玩家點亮燈籠。", *, turn=1, minute=0, audience="world", kind="flag", flags=(), importance=8,
          evidence=(), npc=NPC, **more):
    if kind in SPOKEN:                            # who said it: the engine always tells
        more.setdefault("actors", ("player", npc))
    return MemoryEvent(npc, minute, turn, origin, kind, text, flags=tuple(flags), importance=importance, evidence=tuple(evidence),
                       audience=audience, **more)


class StoreCase(QuickLocks):
    def stores(self):
        """(label, a function opening a store of one shared world's memory) for both stores: again over the same for SQLite."""
        def sqlite():
            store = SqliteStore(self.save_dir, policy=TierPolicy({NPC: "COMPANION"}))
            self.addCleanup(store.close)
            store.group_by_audience()
            return store
        memory = InMemoryStore(policy=TierPolicy({NPC: "COMPANION"}))
        memory.group_by_audience()
        return [("memory", lambda: memory), ("sqlite", sqlite)]


# --------------------------------------------------------------------------- 1: what is owed to a memory nobody plays with


class IdleMemoryTests(QuickLocks):
    def told(self):
        """alice tells the keeper a secret, the world closed after it."""
        w = made(self)
        self.assertEqual(w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())).status, "committed")
        self.assertEqual(w.act("bob", "我和老船家聊潮水。", script(*talk())).status, "committed")
        w.close()

    def words(self) -> list[str]:
        return sorted(p.relative_to(self.save_dir).as_posix() for p in self.save_dir.rglob("*") if p.is_file()
                      and p.name != ".lock" and SECRET.encode() in p.read_bytes())       # (empty; on Windows nobody else reads it)

    def test_a_deletion_reaches_the_memory_of_the_save_whatever_the_world_plays_with(self):
        for how in ("none", "another store"):
            with self.subTest(how):
                self.setUp()
                self.told()
                self.assertTrue([p for p in self.words() if p.startswith("memory/")])
                w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS, memory=False if how == "none" else InMemoryStore())
                self.assertEqual(w.act("bob", "我四處看看。", script(*PLAIN)).status, "committed")
                w.trim_history("alice", keep=0)
                self.assertGreaterEqual(w.forget_player_memory("alice"), 3)
                self.assertEqual(self.words(), [])
                w.close()
                w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)                       # played with it again
                self.addCleanup(w.close)
                self.assertFalse([e for e in w.memory.events(NPC) if e.audience == "player:alice"])
                self.assertTrue([e for e in w.memory.events(NPC) if e.audience == "player:bob"])

    def test_one_that_cannot_be_reached_is_never_reported_done(self):
        self.told()
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS, memory=False)
        self.addCleanup(w.close)
        with mock.patch.object(SaveRoot, "remove", side_effect=PermissionError(13, "Permission denied")), \
                self.assertRaises(MemoryRuleError):
            w.forget_player_memory("alice")
        w.forget_player_memory("alice")
        self.assertFalse([p for p in self.words() if p.startswith("memory/")])

    def test_the_period_of_the_backups_ends_and_an_older_world_is_followed_too(self):
        self.told()
        with SqliteStore(self.save_dir, policy=TierPolicy({NPC: "COMPANION"})) as store:
            store.group_by_audience()
            store.clock = lambda: 1_000_000.0
            store.forget(NPC, event_ids=[e.id for e in store.events(NPC) if SECRET in e.text])
            self.assertIn(SECRET, store.log(NPC))
        world = json.loads((self.save_dir / "world.json").read_text("utf-8"))
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS, memory=False)
        self.assertEqual(w.expire_memory_backups(2_000_000.0), 1)
        w.close()
        self.assertNotIn(SECRET, "".join(p.read_text("utf-8") for p in self.save_dir.rglob("consolidation.md")))
        # the world of one turn before is put back, and played on without memory: what came after it is no memory of it
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.assertEqual(w.act("bob", "我四處看看。", script(*talk())).status, "committed")
        last = max(e.turn for e in w.memory.events(NPC))
        w.close()
        (self.save_dir / "world.json").write_text(json.dumps(world), "utf-8")
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS, memory=False)
        self.assertEqual(w.act("alice", "我四處看看。", script(*PLAIN)).status, "committed")
        self.assertEqual(w.layer.turn, last)
        w.close()
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.addCleanup(w.close)
        self.assertLess(max(e.turn for e in w.memory.events(NPC)), last)

    def test_a_single_player_save_taken_in_without_memory_is_deleted_whole_too(self):
        legacy = self.base / "legacy"
        with SaveRoot.open(legacy, create=True) as root:
            store = SqliteStore(root, policy=TierPolicy({NPC: "COMPANION"}))
            session = Session(World(self.zones["zone-a"], seed=3), script(*talk()), memory=store)
            game = SaveGame(root)
            game.start(session)
            self.assertEqual(session.act(f"我對老船家說：{SECRET}。").status, "committed")
            game.write(session, self.lock)
        w = SharedWorld.import_save(self.zones, legacy, self.save_dir, player_id="alice", name="阿石", memory=False)
        self.addCleanup(w.close)
        self.assertTrue([p for p in self.words() if p.startswith("memory/")])
        w.trim_history("alice", keep=0)
        self.assertGreaterEqual(w.forget_player_memory("alice"), 1)
        self.assertEqual(self.words(), [])


# --------------------------------------------------------------------------- 2, 11: a return to an older world


class ReturnTests(StoreCase):
    def test_a_conclusion_goes_with_the_grounds_the_world_lost(self):
        """alice's conclusion rests on a world event a consolidation folded into a later one: that one goes, and so does the
        conclusion, whichever group is brought back first, and what rests on it, from her core impressions too."""
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                bell = store.record(event(text="玩家敲了鐘。", kind="scene", importance=5))
                pact = store.record(event("told", "玩家說：「聽見鐘聲就來找我」", audience="player:alice", kind="utterance", importance=6))
                guess = store._append_event(event("inferred", "下次聽見鐘聲要履約。", audience="player:alice", kind="inference",
                                                  evidence=[pact.id], importance=6))
                store.record(event("inferred", "她很守信。", audience="player:alice", kind="inference", evidence=[guess.id], importance=5))
                again = store.record(event(text="玩家敲了鐘。", kind="scene", turn=2, minute=5, importance=5))
                store.consolidate(NPC, now_minute=10)
                self.assertNotIn(bell.id, [e.id for e in store.events(NPC)])
                place = f"{NPC}/players/alice"                                 # as a consolidation leaves one of both
                state = [e if e.id != guess.id else event("inferred", guess.text, audience="player:alice", kind="inference", importance=6,
                                                          evidence=[again.id, pact.id], id=guess.id) for e in store._ledger(place)]
                with store._changing(place):
                    store._replace(place, state, store._rules_core(place, state, 1440), "", before=state)
                self.assertIn("履約", store.core(NPC, audience="player:alice"))
                self.assertGreaterEqual(store.discard_after(1), 1)
                left = store.events(NPC, audience="player:alice")
                self.assertEqual([e.text for e in left if e.origin == "inferred"], [])
                self.assertIn(pact.id, [e.id for e in left])
                self.assertNotIn("履約", store.core(NPC, audience="player:alice"))
                self.assertFalse([r for r in store.recall(NPC, RecallQuery("鐘聲 履約", 10, audience="player:alice"))
                                  if r.event.origin == "inferred"])

    def test_what_reads_only_shows_the_same(self):
        store = self.stores()[1][1]()
        bell = store.record(event(text="玩家敲了鐘。", kind="scene", turn=2))
        pact = store.record(event("told", "玩家說：「記住」", audience="player:alice", kind="utterance"))
        with store._changing(f"{NPC}/players/alice"):
            held = [pact, event("inferred", "要履約。", audience="player:alice", kind="inference", evidence=[bell.id, pact.id], id="e-000009")]
            store._replace(f"{NPC}/players/alice", held, None, "", before=held)
        with SqliteStore(self.save_dir, policy=TierPolicy({NPC: "COMPANION"}), read_only=True) as reader:
            reader.group_by_audience()
            reader.discard_after(1)
            self.assertEqual([e.id for e in reader.events(NPC)], [pact.id])
        self.assertEqual(len(store.events(NPC)), 3)

    def failing(self, part: str):
        """The change of a group's files refused, that of any other thing as ever."""
        real = SaveRoot.write_atomic

        def write(root, rel, data):
            if part in rel:
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        return mock.patch.object(SaveRoot, "write_atomic", write)

    def test_a_return_that_waits_is_known_to_a_store_opened_later_however_far_the_turns_came(self):
        """alice's memory of turn 2 cannot be taken back, the world plays on to turn 2 and past it, and is started again: it
        never happened, and is remembered at no time; bob's of the new turns is kept."""
        self.assertEqual(self.make_world().act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        self.world_closed()
        first = (self.save_dir / "world.json").read_bytes()
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.assertEqual(w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())).status, "committed")
        w.close()
        (self.save_dir / "world.json").write_bytes(first)
        with self.failing("players/alice/"):
            w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
            self.assertTrue(any("not all discarded" in note for note in w.notes), w.notes)
            for _ in range(2):
                self.assertEqual(w.act("bob", "我和老船家聊潮水。", script(*talk())).status, "committed")
            w.close()
        self.assertTrue((self.save_dir / stores_mod.RETURN).is_file())
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.assertEqual((w.layer.turn, w.notes), (3, ["3 memories past the world's turn 3 were discarded"]))
        events = w.memory.events(NPC)
        self.assertFalse([e for e in events if SECRET in e.text])
        self.assertEqual({e.turn for e in events if e.audience == "player:bob"}, {2, 3})
        self.assertEqual({e.turn for e in events if e.audience == "player:alice"}, {1})
        self.assertFalse((self.save_dir / stores_mod.RETURN).exists())
        self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")   # new, and of no return any more
        w.close()
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.addCleanup(w.close)
        self.assertEqual({e.turn for e in w.memory.events(NPC) if e.audience == "player:alice"}, {1, 4})

    def world_closed(self) -> None:
        self._world.close()

    def make_world(self):
        self._world = made(self)
        return self._world

    def test_one_that_can_neither_be_done_nor_written_down_opens_no_world(self):
        self.assertEqual(self.make_world().act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        self.world_closed()
        world = json.loads((self.save_dir / "world.json").read_text("utf-8"))
        (self.save_dir / "world.json").write_text(json.dumps({**world, "turn": 0, "commits": {}, "events": []}), "utf-8")
        (self.save_dir / "players" / "alice.json").unlink()
        with self.failing("memory/"), self.assertRaisesRegex(SaveError, "is not opened"):
            SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.addCleanup(w.close)
        self.assertEqual(w.memory.events(NPC), [])

    def test_a_group_deleted_while_it_waited_owes_nothing(self):
        for kind, make in self.stores()[1:]:
            with self.subTest(kind):
                store = make()
                store.record(event("told", SECRET, audience="player:alice", kind="utterance", turn=2))
                with self.failing("players/alice/"), self.assertRaises(MemoryRuleError):
                    store.discard_after(1)
                self.assertEqual(make()._owed.behind.keys(), {f"{NPC}/players/alice"})
                store.forget_audience("player:alice")
                store.record(event("told", "玩家說：「你好」", audience="player:alice", kind="utterance", turn=2))
                later = make()
                self.assertEqual([e.turn for e in later.events(NPC)], [2])

    def test_nothing_new_is_recorded_before_the_note_is_struck_out(self):
        """The group is brought back when it is used, and the note of it cannot be taken away: a start would take what was
        recorded since for what never happened."""
        store = self.stores()[1][1]()
        store.record(event("told", SECRET, audience="player:alice", kind="utterance", turn=2))
        with self.failing("players/alice/"), self.assertRaises(MemoryRuleError):
            store.discard_after(1)
        new = event("told", "玩家說：「你好」", audience="player:alice", kind="utterance", turn=2)
        real = SaveRoot.remove

        def stuck(root, rel):
            if rel == stores_mod.RETURN:
                raise PermissionError(13, "Permission denied")
            return real(root, rel)
        for _ in range(2):
            with mock.patch.object(SaveRoot, "remove", stuck), self.assertRaises(ReturnNotKept):
                store.record(new)
        self.assertEqual(self.stores()[1][1]().events(NPC), [])
        store.record(new)
        self.assertEqual([e.text for e in self.stores()[1][1]().events(NPC)], [new.text])

    def test_a_note_nobody_wrote_is_no_note(self):
        w = self.make_world()
        self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        w.close()
        for text in ("{", "{}", '{"behind": {"x": [1]}, "unlisted": [], "reached": {}}', '{"behind": [], "unlisted": [], "reached": {}}'):
            with self.subTest(text):
                (self.save_dir / stores_mod.RETURN).write_text(text, "utf-8")
                with self.assertRaises(MemoryRuleError):
                    self.stores()[1][1]()
                with self.assertRaisesRegex(SaveError, r"memory/\.return"):
                    SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)

    def test_a_single_player_session_plays_no_turn_either(self):
        with SaveRoot.open(self.base / "one", create=True) as root:
            store = SqliteStore(root, policy=TierPolicy({NPC: "COMPANION"}))
            session = Session(World(self.zones["zone-a"], seed=3), script(*talk(), *talk(), *talk()), memory=store)
            game = SaveGame(root)
            game.start(session)
            self.assertEqual(session.act("我和老船家聊潮水。").status, "committed")
            with mock.patch.object(root, "write_atomic", side_effect=OSError(28, "No space left on device")), \
                    self.assertRaises(OSError) as failed:
                game.write(session, self.lock)
            self.assertTrue(any("could not be written down" in note for note in failed.exception.__notes__))
            with self.assertRaisesRegex(RuntimeError, "resumed from disk"):
                session.act("我和老船家聊潮水。")
            self.assertIn("4 筆記憶已丟棄", "".join(game.start(session)))
            self.assertEqual(store.events(NPC), [])
            self.assertEqual(session.act("我和老船家聊潮水。").status, "committed")
            game.write(session, self.lock)


# --------------------------------------------------------------------------- 3: two flags that read alike


class ReturnWrittenDownTests(StoreCase):
    """What `.return` says is read back by the next store, or the return is not said to be kept."""

    def owing(self, store, places, **clocks):
        with mock.patch.object(SqliteStore, "_places", lambda _: ([(place, True) for place in places], True)), \
                mock.patch.object(SqliteStore, "_discard_place", side_effect=OSError(28, "full")):
            store.discard_after(3, half_life=60, **clocks)

    def test_each_place_has_its_own_clock_and_not_that_of_every_zone(self):
        zones = {f"zone-{n:03d}": n for n in range(400)}
        places = [f"npc-{n:03d}/players/alice" for n in range(300)] + [f"zones/zone-{n:03d}/npc-guard/world" for n in range(300)]
        store = SqliteStore(self.save_dir)
        with self.assertRaises(MemoryRuleError):
            self.owing(store, places, now_minute=77, zone_minutes=zones)
        store.close()
        self.assertLess((self.save_dir / "memory" / ".return").stat().st_size, 200 * len(places))
        again = SqliteStore(self.save_dir)
        self.addCleanup(again.close)
        for n, place in enumerate(places):
            due = again._owed.due(place)
            self.assertEqual((due[:2], stores_mod._clock_at(due[2], place)), ((3, 60), 77 if n < 300 else n - 300), place)

    def test_what_would_not_be_read_back_is_not_kept(self):
        for before in (False, True):
            with self.subTest(before=before):
                self.setUp()
                store = SqliteStore(self.save_dir)
                self.addCleanup(store.close)
                if before:
                    with self.assertRaises(MemoryRuleError):
                        self.owing(store, ["npc-a"])
                kept = (self.save_dir / "memory" / ".return").read_bytes() if before else None
                with mock.patch.object(stores_mod, "MAX_RETURN_BYTES", 500):
                    with self.assertRaisesRegex(ReturnNotKept, "read back up to 500"):
                        self.owing(store, [f"npc-{n}" for n in range(50)])
                    self.assertEqual((self.save_dir / "memory" / ".return").read_bytes() if before else None, kept)
                    self.assertEqual(store._owed.due("npc-7")[0], 3)                       # this one knows it all the same
                    with store.looked_at() as shown:
                        self.assertEqual(shown._owed.due("npc-7")[0], 3)                   # and so does who is shown it
                    SqliteStore(self.save_dir).close()
                self.owing_no_more(store)

    def test_what_could_not_be_written_down_is_shown_by_nobody_who_looks(self):
        store = self.stores()[1][1]()
        for turn in (1, 2):
            store.record(event("told", f"第{turn}句。", audience="player:alice", kind="utterance", turn=turn, minute=turn))
        with mock.patch.object(SqliteStore, "_discard_place", side_effect=OSError(28, "full")), \
                mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "full")), self.assertRaises(ReturnNotKept):
            store.discard_after(1)
        self.assertFalse((self.save_dir / "memory" / ".return").exists())
        with store.looked_at() as shown:
            self.assertEqual([e.text for e in shown.events(NPC)], ["第1句。"])

    def owing_no_more(self, store):
        with mock.patch.object(SqliteStore, "_places", lambda _: ([], True)):
            store.discard_after(3, half_life=60)
        self.assertFalse((self.save_dir / "memory" / ".return").exists())


class FlagsApartTests(StoreCase):
    def test_what_the_engine_confirmed_is_one_only_when_its_facts_are(self):
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                pairs = [("light_house", "lighthouse"), ("gate-a", "gate_a"), ("Bell", "bell")]
                for turn, flag in enumerate((f for pair in pairs for f in pair), 1):
                    store.record(event(text=f"第 1 輪，石燈港：引擎確認成立：{flag}。", flags=[flag], turn=turn, minute=turn))
                store.record(event(text="第 1 輪，石燈港：引擎確認成立：lighthouse。", flags=["lighthouse"], turn=9, minute=9))    # said again: one
                store.consolidate(NPC, now_minute=20)
                kept = store.events(NPC)
                self.assertEqual(sorted(e.flags for e in kept), sorted((f,) for pair in pairs for f in pair))
                core = store.core(NPC, audience="player:bob")
                for flag in (f for pair in pairs for f in pair):
                    self.assertIn(f"成立：{flag}。", core)
                self.assertIn(("light_house",), [r.event.flags for r in store.recall(
                    NPC, RecallQuery("light_house", 20, audience="player:bob"))])


    def test_two_things_said_are_one_only_when_no_sign_tells_them_apart(self):
        """A warning given by a sign is no copy of the order it warns of, nor is a question one of its answer."""
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                apart = ["老船家說：「開門！」", "老船家說：「「開門！」⛔」", "老船家說：「「開門！」✗」", "老船家說：「開門？」"]
                for turn, text in enumerate([*apart, "老船家說：「開門。」", "老船家說：「開 門！？」"], 1):
                    store.record(event("told", text, turn=turn, minute=turn, kind="utterance", importance=4))
                store.consolidate(NPC, now_minute=20)
                self.assertEqual([e.text for e in store.events(NPC)], [*apart[1:], "老船家說：「開門。」", "老船家說：「開 門！？」"])


# --------------------------------------------------------------------------- 6: what the numbers of a request say


class NumbersTests(SharedCase):
    def requests(self, before: int):
        """Everything bob's turn asks of any model, once alice had `before` turns alone with the keeper."""
        store = InMemoryStore(policy=TierPolicy({NPC: "COMPANION"}))
        w = SharedWorld.create(self.zones, npc_tiers=TIERS, memory=store)
        for pid, name in (("alice", "阿石"), ("bob", "小滿")):
            w.add_player(pid, name, "zone-a")
        self.assertEqual(w.act("bob", "老船家，記住我的約定：潮水轉了就點燈。", script(*talk(0))).status, "committed")
        for n in range(before):
            for _ in range(3):
                store.record(event("told", f"玩家說：「私事 {n}」", audience="player:alice", kind="utterance", turn=2 + n))
        self.assertEqual(w.act("bob", "老船家，也記住這一件：鐘聲響了就收網。", script(*talk(1))).status, "committed")
        store.consolidate(NPC, now_minute=0)
        text = script(*talk(2))
        chooser = FakeDecision(lambda state, questions: {key: {"yes": True} for key in questions})
        self.assertEqual(w.act("bob", "老船家，你記得我的約定嗎？鐘聲和燈。", ModelSet(text=text, decision=chooser)).status, "committed")
        return json.dumps([[call["messages"] for call in text.calls], chooser.calls], ensure_ascii=False, default=str)

    def test_what_others_told_an_npc_shows_in_no_number(self):
        alone, busy = self.requests(0), self.requests(7)
        self.assertIn("（e-000001", alone)                                    # the core does cite, by numbers of this request's
        self.assertIn("記憶 m1 和此刻", alone)
        self.assertEqual(alone, busy)

    def test_the_numbers_keep_who_rests_on_whom(self):
        core = "# 核心印象\n\n## 推論（附證據）\n- 她守信。（e-000040；依據 e-000007、e-1000000）\n- 句子裡的 e-000007 不是。\n- 又一件。（e-000007）"
        self.assertEqual(renumbered(core), "# 核心印象\n\n## 推論（附證據）\n- 她守信。（e-000002；依據 e-000001、e-000003）\n"
                                           "- 句子裡的 e-000007 不是。\n- 又一件。（e-000001）")
        self.assertEqual(renumbered("- 手寫。\n"), "- 手寫。\n")


# --------------------------------------------------------------------------- 7: whose memory a recall takes first


class OwnFirstTests(StoreCase):
    def pairs(self, store, count: int, *, private: str = "，因為玩家照老船家說的，把燈一盞一盞點起來"):
        out = []
        for turn in range(1, count + 1):
            flag = f"lamp_{turn}"
            public = store.record(event(text=f"老船家 燈港 {flag}。", flags=[flag], turn=turn, minute=turn))
            own = store.record(event(text=f"老船家 燈港 {flag}{private}。", flags=[flag], turn=turn, minute=turn, audience="player:alice"))
            out.append((public, own))
        return out

    def test_a_players_own_account_is_chosen_before_the_worlds_shorter_one(self):
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                pairs = self.pairs(store, 5)
                other = store.record(event(text="老船家 燈港 lamp_9。", flags=["lamp_9"], turn=9, minute=9))
                query = RecallQuery("老船家 燈港", 10, audience="player:alice")
                self.assertEqual({r.event.id for r in store.recall(NPC, query)}, {own.id for _, own in pairs})
                self.assertEqual({r.event.audience for r in store.recall(NPC, RecallQuery("老船家 燈港", 10, audience="player:bob"))}, {"world"})
                room = RecallQuery("老船家 燈港", 10, limit=6, audience="player:alice")        # what is left is the world's
                self.assertEqual({r.event.id for r in store.recall(NPC, room)}, {own.id for _, own in pairs} | {other.id})

    def test_where_it_does_not_fit_the_worlds_stands_and_nothing_is_lost_from_both(self):
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                pairs = self.pairs(store, 3, private="，" + "玩家照老船家說的做" * 30)
                found = store.recall(NPC, RecallQuery("老船家 燈港", 10, max_chars=330, audience="player:alice"))
                self.assertEqual(sorted(r.event.turn for r in found), [1, 2, 3])                       # each turn once
                self.assertEqual(sum(r.event.audience == "world" for r in found), 2)
                self.assertEqual(len(pairs), 3)

    def test_a_decision_is_asked_of_one_account_of_each_turn(self):
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                pairs = self.pairs(store, 9)
                asked = FakeDecision(lambda state, questions: {key: {"yes": True} for key in questions})
                found = store.recall(NPC, RecallQuery("老船家 燈港", 10, limit=8, max_chars=2000, decision=asked, audience="player:alice"))
                texts = list(asked.calls[0]["state"]["記憶"].values())
                self.assertEqual((len(texts), sum("把燈一盞一盞" in t for t in texts)), (8, 8))
                self.assertEqual({r.event.audience for r in found}, {"player:alice"})
                self.assertEqual(len(pairs), 9)


# --------------------------------------------------------------------------- 12: a change that stops part way


class WholeChangeTests(StoreCase):
    def played(self) -> SqliteStore:
        store = self.stores()[1][1]()
        for turn in range(1, 5):
            store.record(event(text="玩家敲了鐘。", kind="scene", turn=turn, minute=turn))
            store.record(event("told", f"玩家說：「{SECRET}」", audience="player:alice", kind="utterance", turn=turn, minute=turn, importance=6))
        return store

    @staticmethod
    def seen(store) -> tuple:
        return ([e.line() for e in store.events(NPC)], store.core(NPC), re.sub(r"- 寫入時間：\S+", "", store.log(NPC)))

    def test_whoever_reads_sees_all_of_a_change_or_nothing_of_it(self):
        """Stopped at each write and each removal, once by a disk that fails and once by a process that ends: the store that
        did it, one opened later and one that only reads agree, on the memory of before or on that of after."""
        before = self.seen(self.played())
        self.setUp()
        whole = self.played()
        whole.consolidate(NPC, now_minute=10)
        after = self.seen(whole)
        self.assertNotEqual(before[0], after[0])
        for ended in (False, True):
            outcomes = set()
            for stop in range(1, 40):
                self.setUp()
                store, calls = self.played(), []

                def stopping(name):
                    real = getattr(SaveRoot, name)

                    def run(root, rel, *data):
                        calls.append(rel)
                        if len(calls) == stop:
                            raise KeyboardInterrupt if ended else OSError(28, "No space left on device")
                        return real(root, rel, *data)
                    return mock.patch.object(SaveRoot, name, run)
                with stopping("write_atomic"), stopping("remove"):
                    try:
                        store.consolidate(NPC, now_minute=10)
                    except KeyboardInterrupt:
                        pass
                if len(calls) < stop:
                    break
                with self.subTest(ended=ended, stop=stop, at=calls[stop - 1]):
                    with SqliteStore(self.save_dir, policy=TierPolicy({NPC: "COMPANION"}), read_only=True) as reader:
                        reader.group_by_audience()
                        now = self.seen(reader)
                    for group in ("world", "players/alice"):             # each group is a change of its own
                        name = {"world": '"world"', "players/alice": "player:alice"}[group]
                        mine = [line for line in now[0] if name in line]
                        self.assertIn(mine, [[line for line in state[0] if name in line] for state in (before, after)])
                        outcomes.add((group, mine == [line for line in after[0] if name in line]))
                    cited = set(re.findall(r"e-\d{6}", now[1]))
                    self.assertLessEqual(cited, {json.loads(line)["id"] for line in now[0]})
                    self.assertEqual(self.seen(store), now)
                    later = self.stores()[1][1]()
                    self.assertEqual(self.seen(later), now)
                    later.consolidate(NPC, now_minute=10)                 # and it goes on from there to the same
                    self.assertEqual(self.seen(later)[:2], after[:2])
                    self.assertEqual(list(self.save_dir.rglob(stores_mod.CHANGE)), [])
            self.assertGreater(stop, 10)
            self.assertEqual(outcomes, {(group, new) for group in ("world", "players/alice") for new in (False, True)})

    def left_open(self) -> SqliteStore:
        """A forgetting that was made and is not written out: every file but the change itself is still of before."""
        store = self.played()
        real = SaveRoot.write_atomic

        def write(root, rel, data):
            if rel.endswith(("events.jsonl", "core.md", "consolidation.md")):
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", write):
            store.forget(NPC, event_ids=[e.id for e in store.events(NPC) if e.turn > 1])
        self.assertTrue(list(self.save_dir.rglob(stores_mod.CHANGE)))
        return store

    def test_a_change_no_store_wrote_is_refused_and_never_written_out(self):
        """One that holds more of a file than is read back would stop the memory for good once it was written out; and what is not said
        as a store says it (a length that is `true`, a file twice, nesting without end) is no change either."""
        self.played().close()
        place = self.save_dir / "memory" / NPC / "players" / "alice"
        before = {name: (place / name).read_bytes() for name in stores_mod.NPC_FILES}
        held = {name: hashlib.sha256(data).hexdigest() for name, data in before.items()}

        def change(*files) -> bytes:
            return json.dumps([[name, size, held[name] if was is None else was] for name, size, was, _ in files]).encode() \
                + b"\n" + b"".join(body for *_, body in files)
        most = {"core.md": stores_mod.MAX_CORE_BYTES, "consolidation.md": stores_mod.MAX_LOG_BYTES, "events.jsonl": stores_mod.MAX_LEDGER_BYTES,
                "intents.jsonl": stores_mod.MAX_LEDGER_BYTES}
        wrong = [change((name, size + 1, None, b"x" * (size + 1))) for name, size in most.items()]
        wrong += [change(("core.md", True, None, b"x")), change(("core.md", 1, None, b"x"), ("core.md", 1, None, b"y")),
                  change(("core.md", 1, 5, b"x")), change(("core.md", 1.0, None, b"x")), change(("core.md", -1, None, b"")),
                  b"[" * 100_000, b"[" * 100_000 + b"\n", b"[[NaN, 1, 1]]\nx", b" " * 5000 + b"[]\n", b"\xff\n", b"", b"5\n"]
        for data in wrong:
            with self.subTest(data[:60]):
                (place / stores_mod.CHANGE).write_bytes(data)
                store = self.stores()[1][1]()
                for use in (lambda: store.core(NPC, audience="player:alice"), lambda: store.events(NPC), lambda: store.consolidate(NPC, now_minute=10),
                            lambda: store.forget(NPC, all=True)):
                    with contextlib.suppress(MemoryRuleError):              # (a consolidation says which group it left out)
                        self.assertTrue(use().failures)
                self.assertEqual({name: (place / name).read_bytes() for name in before}, before)
                store.close()
        (place / stores_mod.CHANGE).write_bytes(change(("core.md", most["core.md"], None, b"x" * most["core.md"])))     # as much as is read
        store = self.stores()[1][1]()
        store.consolidate(NPC, now_minute=10)
        self.assertFalse((place / stores_mod.CHANGE).exists())
        store.forget_audience("player:alice")
        self.assertFalse((place / "core.md").exists())

    def test_a_change_no_store_wrote_does_not_keep_a_players_words(self):
        self.played().close()
        place = self.save_dir / "memory" / NPC / "players" / "alice"
        (place / stores_mod.CHANGE).write_bytes(b"[[\n")
        self.stores()[1][1]().forget_audience("player:alice")
        self.assertFalse((place / stores_mod.LEDGER).exists())

    def test_what_comes_after_goes_on_from_the_change(self):
        store = self.left_open()
        self.assertEqual({e.turn for e in store.events(NPC)}, {1})
        new = store.record(event(text="玩家又敲了鐘。", kind="scene", turn=5, minute=9))
        self.assertEqual({e.turn for e in self.stores()[1][1]().events(NPC)}, {1, 5})
        self.assertGreater(new.id, "e-000008")

    def test_a_deletion_leaves_nothing_of_it(self):
        store = self.left_open()
        store.forget_audience("player:alice")
        self.assertFalse([p for p in self.save_dir.rglob("*") if p.is_file() and SECRET.encode() in p.read_bytes()])

    def test_a_file_somebody_wrote_since_is_the_later_word(self):
        store = self.left_open()
        ledger = next(p for p in self.save_dir.rglob("events.jsonl") if p.parent.name == "world")
        with ledger.open("a", encoding="utf-8") as out:                      # by a version that knows nothing of the change
            out.write(event(text="玩家第九次敲鐘。", turn=9, id="e-000099").line())
        self.assertEqual({e.turn for e in store.events(NPC, audience="world")}, {1, 2, 3, 4, 9})
        self.assertEqual({e.turn for e in store.events(NPC) if e.audience == "player:alice"}, {1})
        store.record(event(text="玩家又敲了鐘。", kind="scene", turn=10))
        self.assertEqual({e.turn for e in self.stores()[1][1]().events(NPC, audience="world")}, {1, 2, 3, 4, 9, 10})


# --------------------------------------------------------------------------- how fast a world of short days forgets


class PaceTests(QuickLocks):
    CYCLE = 24 * 60

    def remembered(self, pace, days: int):
        """(how much alice's old talk weighs in a recall, the days consolidations were made at) of a world played on for
        `days` of its days, a turn on each."""
        store = InMemoryStore()
        w = SharedWorld.create(self.zones, npc_tiers=TIERS, memory=store, **({} if pace is None else {"memory_pace": pace}))
        w.add_player("alice", "阿石", "zone-a")
        asked, made = [], []
        real, prepare = store.recall, store.prepare_consolidation
        with mock.patch.object(store, "recall", lambda npc, query, **kw: asked.append(query) or real(npc, query, **kw)), \
                mock.patch.object(store, "prepare_consolidation",
                                  lambda npc, **kw: made.append((kw["now_minute"] // self.CYCLE, kw["half_life"])) or prepare(npc, **kw)):
            for _ in range(days):
                self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
                w.advance_clock(self.CYCLE)
        return {q.half_life for q in asked}, made

    def test_a_world_forgets_and_consolidates_by_its_own_day_unless_it_is_told_otherwise(self):
        for pace in (None, MemoryPace(), MemoryPace(1, 1)):
            self.assertEqual(self.remembered(pace, 4), ({self.CYCLE}, [(d, self.CYCLE) for d in (1, 2, 3)]))
        self.assertEqual(self.remembered(MemoryPace(half_life_days=6, consolidate_days=5), 12),
                         ({6 * self.CYCLE}, [(d, 6 * self.CYCLE) for d in (5, 10)]))

    def test_days_that_passed_without_a_turn_are_consolidated_once(self):
        store = InMemoryStore()
        w = made(self, memory=store, memory_pace=MemoryPace(consolidate_days=5))
        self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        for days, handled in ((3, 0), (4, 7), (2, 7), (1, 10), (20, 30)):
            w.advance_clock(days * self.CYCLE)
            self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
            self.assertEqual(self.ledger("world.json")["zones"]["zone-a"]["consolidated_day"], handled)

    def test_it_may_be_another_at_every_open(self):
        w = made(self)
        self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        w.advance_clock(2 * self.CYCLE)
        self.assertEqual(w.act("alice", "我四處看看。", script(*PLAIN)).status, "committed")
        w.close()
        w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS, memory_pace=MemoryPace(6, 5))
        self.addCleanup(w.close)
        self.assertEqual((w.notes, w.memory_pace.half_life(self.CYCLE)), ([], 8640))
        w.advance_clock(2 * self.CYCLE)
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        self.assertEqual(self.ledger("world.json")["zones"]["zone-a"]["consolidated_day"], 2)       # day 5 is not over
        for bad in (0, -1, 1.5, True, 366, "5"):
            with self.assertRaises(ValueError):
                MemoryPace(bad)
            with self.assertRaises(ValueError):
                MemoryPace(1, bad)


if __name__ == "__main__":
    unittest.main()
