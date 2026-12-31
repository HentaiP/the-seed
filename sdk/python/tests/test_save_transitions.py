"""The moments between two states: a save that is being closed while something is still written, a turn that is still on its way when
the save is somebody else's, a session that is set to another state while it is saved, a directory that cannot be used."""

from __future__ import annotations

import contextlib
import errno
import io
import json
import os
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for source in sorted((HERE.parent).glob("*/src")):
    sys.path.insert(0, str(source))
sys.path.insert(0, str(HERE))

import test_world_review as world_tests  # noqa: E402
from save_files import another, read_save, save_files  # noqa: E402
from test_memory_review import NPC, SECRET, TIERS, talk  # noqa: E402
from test_save_states import COMPANION, FULL, SaveCase, in_thread, look, say  # noqa: E402
from test_shared_world import KEEPSAKE, LIT, script  # noqa: E402
from test_world_review import QuickLocks, files_of  # noqa: E402

from theseed.fs import SaveRoot  # noqa: E402
from theseed.llm import FakeText  # noqa: E402
from theseed.memory import InMemoryStore, MemoryRuleError, RecallQuery, SqliteStore, TierPolicy  # noqa: E402
from theseed.memory.stores import _StoreLogic  # noqa: E402
from theseed.session.engine import SessionHalted  # noqa: E402
from theseed.session.save import SaveCommitUnknown, SaveError, SaveGame  # noqa: E402
from theseed.session import shared as shared_mod  # noqa: E402
from theseed.session.shared import CommitUnknown, SharedSave, SharedWorld, WorldNeedsReopen  # noqa: E402
from theseed.world import World  # noqa: E402

SPOKEN_LATER = "霧裡的鐘只響一次"


class Watched:
    """A text model that keeps every request it is really sent, and lets something happen (`meanwhile`) while it answers one."""

    def __init__(self, replies, meanwhile=None, during: str = "turn_plan"):
        self.model, self.meanwhile, self.during, self.sent = FakeText([{"reply": r} for r in replies]), meanwhile, during, []
        self.configured = True

    def chat_json(self, messages, schema, name, **options):
        self.sent.append((name, "\n".join(m["content"] for m in messages)))
        if name == self.during and self.meanwhile is not None:
            happening, self.meanwhile = self.meanwhile, None
            happening()
        return self.model.chat_json(messages, schema, name, **options)

    def holds(self, words: str) -> list[str]:
        return [name for name, text in self.sent if words in text]


class Lane:
    """The models of the second recall lane, which keep what they are sent."""

    configured = True

    def __init__(self):
        self.sent: list = []

    def embed(self, texts):
        self.sent.append(list(texts))
        return [[1.0, 0.5] for _ in texts]

    def capabilities(self):
        return type("Info", (), {"model_id": "lane", "dimensions": 2, "configured": True})()

    def evaluate(self, state, questions):
        self.sent.append(questions)
        raise RuntimeError("chooses nothing")

    def evaluate(self, state, questions):
        self.sent.append(json.dumps(state, ensure_ascii=False))
        return {"status": "selected", "answers": {key: {"yes": True} for key in questions}}


class ClosingTests(QuickLocks):
    """`close` is asked for while a turn that committed is still remembered: it is remembered whole."""

    def test_a_world_closed_while_a_turn_is_remembered_keeps_all_of_it(self):
        for kind in ("disk", "memory"):
            for before in (0, 1, 3):                      # how many of the turn's memories are written by then
                with self.subTest(kind, before=before):
                    self.setUp()
                    store = None if kind == "disk" else InMemoryStore(policy=TierPolicy(dict(TIERS)))
                    w = SharedWorld.create(self.zones, self.save_dir, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
                    w.add_player("alice", "阿石", "zone-a")
                    record, reached, go, written = _StoreLogic.record, threading.Event(), threading.Event(), []

                    def slow(store_, event):
                        if len(written) == before:
                            reached.set()
                            go.wait(5)
                        written.append(event)
                        return record(store_, event)
                    out = {}
                    with mock.patch.object(_StoreLogic, "record", slow):
                        turn = in_thread(lambda: out.update(r=w.act("alice", f"我對老船家說：{SECRET}。", script(*talk()))))
                        self.assertTrue(reached.wait(10))
                        closing = in_thread(w.close)
                        closing.join(0.2)
                        self.assertTrue(closing.is_alive())
                        go.set()
                        turn.join(10), closing.join(10)
                    self.assertEqual((out["r"].status, [n for n in out["r"].notes if "記憶" in n]), ("committed", []))
                    again = SharedWorld.open(self.zones, self.save_dir, memory=store and another(store), npc_tiers=TIERS)
                    self.addCleanup(again.close)
                    kept = again.memory.events(NPC)
                    self.assertEqual((again.layer.turn, len(kept)), (1, len(written)))
                    self.assertTrue([e for e in kept if SECRET in e.text])

    def test_nor_by_looking_at_one_that_owes_something(self):
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, npc_tiers=TIERS)
        w.add_player("alice", "阿石", "zone-a")
        older = (self.save_dir / "world.json").read_bytes()
        w.act("alice", "我和老船家聊潮水。", script(*talk()))
        w.close()
        (self.save_dir / "world.json").write_bytes(older)
        with mock.patch.object(SqliteStore, "_discard_place", side_effect=FULL):
            w = SharedWorld.open(self.zones, self.save_dir, npc_tiers=TIERS)
        self.addCleanup(w.close)
        with mock.patch.object(SharedSave, "write_world", side_effect=FULL), \
                mock.patch.object(SharedSave, "read_world", side_effect=FULL), self.assertRaises(CommitUnknown):
            w.advance_clock(5)
        held = files_of(self.save_dir)
        self.assertIn("memory/.return", held)
        self.assertEqual(w.memory.events(NPC), [])
        self.assertEqual(files_of(self.save_dir), held)

    def test_a_world_to_be_opened_again_changes_no_memory_by_any_way(self):
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, npc_tiers=TIERS)
        self.addCleanup(w.close)
        w.add_player("alice", "阿石", "zone-a")
        self.assertEqual(w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())).status, "committed")
        with mock.patch.object(SharedSave, "write_world", side_effect=FULL), \
                mock.patch.object(SharedSave, "read_world", side_effect=FULL), self.assertRaises(CommitUnknown):
            w.act("alice", "我和老船家聊潮水。", script(*talk()))
        held = files_of(self.save_dir)
        for change in (lambda: w.memory.forget_audience("player:alice"), lambda: w.memory.forget(NPC, all=True), lambda: w.memory.expire_log(9e9),
                       lambda: w.expire_memory_backups(9e9), lambda: w.forget_player_memory("alice"), lambda: w.memory.reset_zone("zone-a"),
                       lambda: w.trim_history("alice", keep=0), lambda: w.remove_player("alice"), lambda: w.advance_clock(5)):
            with self.assertRaises(WorldNeedsReopen):
                change()
        self.assertEqual(files_of(self.save_dir), held)
        self.assertTrue(w.memory.events(NPC))


class OnItsWayTests(QuickLocks):
    """A turn whose model still answers when the world is closed, and the memory is another world's."""

    def lost(self, kind: str, during: str, **models):
        """alice's turn in a world that is closed while its model answers: her memory deleted, and a new alice told the boatman
        something in the next world, over what it remembered. (the turn's result, its model)"""
        store = InMemoryStore(policy=TierPolicy(dict(TIERS))) if kind == "memory" else SqliteStore(self.base / "npc", policy=TierPolicy(dict(TIERS)))
        w = SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
        w.add_player("alice", "阿石", "zone-a")
        self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        later = []

        def meanwhile():
            w.close()
            again = SharedWorld.create(self.zones, memory=another(store), pack_lock=self.lock, npc_tiers=TIERS)
            self.addCleanup(again.close)
            again.add_player("alice", "另一位", "zone-a")
            again.forget_player_memory("alice")
            self.assertEqual(again.act("alice", f"我對老船家說：{SECRET}。", script(*talk())).status, "committed")
            later.append(again)
        model = Watched([*talk(), *talk()], meanwhile, during)
        held = type("Models", (), {"text": model, "embedding": None, "decision": None, **models})()
        result = w.act("alice", "我又和老船家聊鑰匙和潮水。", held)
        self.assertTrue(later)
        return result, model, later[0]

    def test_it_sends_nothing_more_and_nothing_of_the_others(self):
        for kind in ("memory", "disk"):
            for during, asked in (("turn_plan", ["turn_plan"]), ("turn", ["turn_plan", "turn"])):
                with self.subTest(kind, during=during):
                    self.setUp()
                    result, model, later = self.lost(kind, during)
                    self.assertEqual((result.status, [name for name, _ in model.sent], model.holds(SECRET)), ("discarded", asked, []))
                    self.assertIn("重新開啟", "".join(result.notes))
                    self.assertFalse([e for e in later.memory.events(NPC) if "聊鑰匙" in e.text])

    def test_nor_does_the_second_lane_of_a_recall(self):
        """Closed between the two halves of one recall: neither the vector model nor the one that chooses is asked after it."""
        for closed in (False, True):
            with self.subTest(closed=closed):
                self.setUp()
                lane, late = Lane(), Lane()
                w = SharedWorld.create(self.zones, memory=InMemoryStore(policy=TierPolicy(dict(TIERS))), pack_lock=self.lock, npc_tiers=TIERS)
                w.add_player("alice", "阿石", "zone-a")
                self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
                model = Watched(talk(), w.close if closed else None)
                result = w.act("alice", "我又和老船家聊潮水。", type("Models", (), {"text": model, "embedding": lane, "decision": late})())
                if closed:
                    self.assertEqual((result.status, lane.sent, late.sent, [n for n, _ in model.sent]), ("discarded", [], [], ["turn_plan"]))
                else:                                                   # (they are asked when nothing happens)
                    self.assertEqual((result.status, bool(lane.sent), bool(late.sent)), ("committed", True, True))
                # closed while the first of them answers: the second is not asked
                self.setUp()
                w = SharedWorld.create(self.zones, memory=InMemoryStore(policy=TierPolicy(dict(TIERS))), pack_lock=self.lock, npc_tiers=TIERS)
                w.add_player("alice", "阿石", "zone-a")
                w.act("alice", "我和老船家聊潮水。", script(*talk()))
                lane, late, embed = Lane(), Lane(), Lane.embed

                def closing(texts):
                    w.close()
                    return embed(lane, texts)
                lane.embed = closing
                model = Watched(talk())
                result = w.act("alice", "我又和老船家聊潮水。", type("Models", (), {"text": model, "embedding": lane, "decision": late})())
                self.assertEqual((result.status, len(lane.sent), late.sent, [n for n, _ in model.sent]), ("discarded", 1, [], ["turn_plan"]))

    def test_the_turn_says_that_the_world_was_closed_and_not_that_the_player_did_wrong(self):
        w = SharedWorld.create(self.zones, pack_lock=self.lock, memory=False)
        w.add_player("alice", "阿石", "zone-a")
        result = w.act("alice", "我四處看看。", Watched(look(), w.close))
        self.assertEqual((result.status, result.cause, result.reason), ("discarded", "closed", "closed"))
        self.assertIn("世界已關閉，本回合沒有進行", result.render())
        self.assertNotIn("請換一個行動", result.render())

    def test_so_does_one_that_waits_to_be_committed(self):
        """Its model has answered, and another turn is being written when the world is closed."""
        for save_dir in (None, self.save_dir):
            with self.subTest(saved=save_dir is not None):
                w = SharedWorld.create(self.zones, save_dir, pack_lock=self.lock, memory=False)
                w.add_player("alice", "阿石", "zone-a")
                w.add_player("bob", "小滿", "zone-b")
                finish, writing, go, out = SharedWorld._finish_commit, threading.Event(), threading.Event(), {}

                def slow(world, *args):
                    writing.set()
                    go.wait(10)
                    return finish(world, *args)

                def meanwhile():                                      # bob holds the world
                    out["bob"] = in_thread(lambda: out.update(b=w.act("bob", "我四處看看。", script(*look()))))
                    writing.wait(10)
                acquire = shared_mod._TurnTxn.acquire

                def waiting(txn):
                    if txn.player_id == "alice":                      # and is asked to close while she waits for it
                        out["closing"] = in_thread(w.close)
                        while w._life.open:
                            time.sleep(0.01)
                        threading.Timer(0.2, go.set).start()
                    return acquire(txn)
                with mock.patch.object(SharedWorld, "_finish_commit", slow), mock.patch.object(shared_mod._TurnTxn, "acquire", waiting):
                    result = w.act("alice", "我四處看看。", Watched(look(), meanwhile, "turn"))
                    out["bob"].join(10), out["closing"].join(10)
                self.assertEqual((out["b"].status, result.status, result.cause, result.reason), ("committed", "discarded", "closed", "closed"))
                self.assertIn("世界已關閉", result.render())

    def test_a_closed_world_is_not_a_busy_one(self):
        """While the turn of before still waits for its model: whoever asks is not to come back later."""
        for save_dir in (None, self.save_dir):
            with self.subTest(saved=save_dir is not None):
                w = SharedWorld.create(self.zones, save_dir, pack_lock=self.lock, memory=False)
                w.add_player("alice", "阿石", "zone-a")
                asks = (lambda: w.act("alice", "我四處看看。", script(*look())), lambda: w.enter("alice", "zone-b"), lambda: w.remove_player("alice"),
                        lambda: w.trim_history("alice", keep=0))
                got = []

                def meanwhile():
                    for closed in (False, True):
                        for ask in asks:
                            try:
                                in_thread(lambda: got.append(self.failure(ask))).join(10)
                            finally:
                                pass
                        w.close()
                w.act("alice", "我四處看看。", Watched(look(), meanwhile))
                self.assertEqual(got, ["PlayerBusy"] * 4 + ["WorldNeedsReopen"] * 4)

    @staticmethod
    def failure(ask) -> str:
        try:
            ask()
        except Exception as failure:
            return type(failure).__name__
        return "done"

    def test_what_the_npcs_of_a_closed_world_knew_is_said_to_be_closed(self):
        """The store the world opened is closed with it; one of the host's is read for as long as the host has it open."""
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, npc_tiers=TIERS)
        w.add_player("alice", "阿石", "zone-a")
        w.act("alice", "我和老船家聊潮水。", script(*talk()))
        w.close()
        for ask in (lambda: w.memory.events(NPC), lambda: w.memory.core(NPC), lambda: w.memory.forget(NPC, all=True)):
            with self.assertRaisesRegex(WorldNeedsReopen, "closed"):
                ask()
        self.assertEqual(set(w.players), {"alice"})
        for store in (InMemoryStore(policy=TierPolicy(dict(TIERS))), SqliteStore(self.base / "npc", policy=TierPolicy(dict(TIERS)))):
            w = SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
            w.add_player("alice", "阿石", "zone-a")
            w.act("alice", "我和老船家聊潮水。", script(*talk()))
            w.close()
            self.assertTrue(w.memory.events(NPC))

    def test_a_retry_is_not_sent_either(self):
        w = SharedWorld.create(self.zones, pack_lock=self.lock, memory=False)
        w.add_player("alice", "阿石", "zone-a")
        torn = {"player_intent": "", "beat": 1, "progress": "?", "on_stage": [], "set_flags": []}
        model = Watched([torn, torn, torn], w.close)
        self.assertEqual((w.act("alice", "我四處看看。", model).status, len(model.sent)), ("discarded", 1))


class OwnedTurnTests(SaveCase):
    def test_a_turn_whose_save_was_taken_over_reads_and_sends_nothing_of_who_has_it(self):
        for kind in ("sqlite", "memory"):
            for during in ("turn_plan", "turn"):
                with self.subTest(kind, during=during):
                    self.setUp()
                    root = self.opened()
                    first, lock = self.committed(root, [*say("一"), *say("二")], kind=kind)
                    store = object.__getattribute__(first.memory, "_store")

                    def meanwhile():
                        other, _ = self.new(say("嗯。"), memory=another(store))
                        SaveGame(root).resume(other, lock)
                        self.assertEqual(other.act(f"我對老船家說：{SPOKEN_LATER}。").status, "committed")
                        SaveGame(root).write(other, lock)
                    model = first.llm = Watched([*say("三"), *say("四")], meanwhile, during)
                    with self.assertRaisesRegex(SessionHalted, "taken this save over"):
                        first.act("我和老船家聊霧裡的鐘。")
                    self.assertEqual(([name for name, _ in model.sent][-1], model.holds(SPOKEN_LATER)), (during, []))

    def test_nor_one_whose_save_was_closed_and_opened_again_meanwhile(self):
        """Whatever the turn began with: the save, one that was closed by then, or none."""
        for began in ("playing", "closed", "free"):
            for again_closed in (False, True):
                with self.subTest(began, again_closed=again_closed):
                    self.setUp()
                    root = self.opened()
                    first, lock = self.new(*[say(str(n)) for n in range(2)], memory=InMemoryStore(policy=TierPolicy(dict(COMPANION))))
                    if began != "free":
                        SaveGame(root).start(first)
                        first.act("我說一句。")
                        SaveGame(root).write(first, lock)
                    if began == "closed":
                        root.close()
                    turns = first.turn

                    def meanwhile():
                        if began != "free":
                            root.close()
                        opened = self.opened()
                        (SaveGame(opened).reopen if began != "free" else SaveGame(opened).start)(first)
                        if again_closed:
                            opened.close()
                    first.llm = Watched([*say("三"), *say("四")], meanwhile)
                    with self.assertRaisesRegex(SessionHalted, "closed, or opened, while this turn"):
                        first.act("我說一句。")
                    self.assertEqual(([name for name, _ in first.llm.sent], first.turn, first.standing()),
                                     (["turn_plan"], turns, "closed" if again_closed else "playing"))
                    first.llm = Watched(look())
                    self.assertEqual(first.act("看看四周。").status, "committed")

    def test_the_memory_stays_the_one_the_turn_began_with(self):
        """Of a session whose save was closed, or that has none, too; and what was held of the memory before is over with it."""
        for standing in ("free", "closed"):
            for during in ("turn_plan", "turn"):
                with self.subTest(standing, during=during):
                    self.setUp()
                    first, lock = self.new(memory=InMemoryStore(policy=TierPolicy(dict(COMPANION))))
                    if standing == "closed":
                        root = self.opened()
                        SaveGame(root).start(first)
                        SaveGame(root).write(first, lock)
                        root.close()
                    self.assertEqual(first.standing(), standing)
                    held, spare, refused = first.memory, InMemoryStore(policy=TierPolicy(dict(COMPANION))), []

                    def meanwhile():
                        for store in (spare, None):
                            with self.assertRaisesRegex(RuntimeError, "while a turn is being made"):
                                first.memory = store
                            refused.append(store)
                        in_thread(lambda: refused.append(self.swapped(first, spare))).join(10)
                    first.llm = Watched([*say("一"), *say("二")], meanwhile, during)
                    self.assertEqual(first.act("我說一句。").status, "committed")
                    self.assertEqual((len(refused), refused[2]), (3, "RuntimeError"))
                    self.assertTrue(held.events(NPC))
                    first.memory = spare
                    for use in (lambda: held.events(NPC), lambda: held.core(NPC), lambda: held.forget(NPC, all=True), lambda: held.reset_zone("zone-a"),
                                lambda: held.recall(NPC, RecallQuery("一", now_minute=5)), lambda: held.group_by_audience()):
                        with self.assertRaisesRegex(MemoryRuleError, "not the memory of the session any more"):
                            use()
                    self.assertEqual(first.memory.events(NPC), [])

    def test_nor_is_the_memory_before_closed_or_looked_into_by_what_was_held_of_it(self):
        root = self.opened()
        session, lock = self.committed(root)
        store, held = object.__getattribute__(session.memory, "_store"), session.memory
        root.close()
        root = self.opened()
        session.memory = self.store("sqlite", root)
        for use in (held.close, held.looked_at):
            with self.assertRaisesRegex(MemoryRuleError, "not the memory of the session any more"):
                use()
        store.close()                                                          # by whoever opened it
        with session.memory.looked_at() as shown:
            self.assertTrue(shown.events(NPC))

    @staticmethod
    def swapped(session, store) -> str:
        try:
            session.memory = store
        except Exception as failure:
            return type(failure).__name__
        return "given"

    def test_a_turn_begun_while_the_session_is_being_set_has_the_whole_of_the_state_it_is_set_to(self):
        """The second turn was never saved; the save is resumed, and in the middle of that another turn begins."""
        for where in (World, type(self.new()[0])):
            for kind in (None, "sqlite"):
                with self.subTest(where.__name__, memory=kind):
                    self.setUp()
                    root = self.opened()
                    session, lock = self.committed(root, [*look(), *look()], kind=kind)
                    session.llm = Watched(say("好。"))
                    session.act(f"我對老船家說：{SPOKEN_LATER}。")
                    name = "restore" if where is World else "rewind_memory"
                    real, inside, go, out = getattr(where, name), threading.Event(), threading.Event(), {}

                    def slow(of, *args, **options):
                        inside.set()
                        go.wait(10)
                        return real(of, *args, **options)
                    model = session.llm = Watched(look())
                    with mock.patch.object(where, name, slow):
                        setting = in_thread(lambda: SaveGame(root).resume(session, lock))
                        self.assertTrue(inside.wait(10))
                        turn = in_thread(lambda: out.update(r=session.act("看看四周。")))
                        turn.join(0.2)
                        self.assertEqual(model.sent, [])
                        go.set()
                        setting.join(10), turn.join(10)
                    self.assertEqual((out["r"].status, session.turn, model.holds(SPOKEN_LATER), len(model.sent)), ("committed", 2, [], 2))

    def test_of_two_that_resume_at_once_the_one_that_lost_the_save_is_over(self):
        """The one that plays asks for the save again while another is being given it: by its turn it is the other's."""
        root = self.opened()
        first, lock = self.committed(root, [*look(), *look()], kind=None)
        second, _ = self.new(look())
        read, reading, go = SaveGame._to_resume, threading.Event(), threading.Event()

        def slow(game, session, *args):
            if session is second:
                reading.set()
                go.wait(10)
            return read(game, session, *args)
        with mock.patch.object(SaveGame, "_to_resume", slow):
            refused = []

            def take():
                try:
                    SaveGame(root).resume(second, lock)
                except SaveError as failure:
                    refused.append(failure)
            other = in_thread(take)
            self.assertTrue(reading.wait(10))
            again = in_thread(lambda: SaveGame(root).resume(first, lock))
            again.join(0.2)
            go.set()
            other.join(10), again.join(10)
        # (it is over; or, when it lost the save before anything of it was set, refused, and as it was)
        lost = "free" if refused else "over"
        self.assertEqual((first.standing(), second.standing()), ("playing", lost))
        if not refused:
            with self.assertRaisesRegex(SessionHalted, "taken this save over"):
                second.act("看看四周。")
        root.close()
        self.assertEqual((first.standing(), second.standing()), ("closed", lost))
        with self.assertRaises(SaveError):
            SaveGame(self.opened()).write(second, lock)

    def test_one_that_asks_again_for_its_own_and_loses_it_meanwhile_is_over(self):
        """It had let go of its hold for the new one, and another took that before anything was set."""
        root = self.opened()
        first, lock = self.committed(root, [*look(), *look()], kind=None)
        second, _ = self.new(look())
        taken, given = SaveGame._taken, []

        def then_another(game, session, *args, **options):
            got = taken(game, session, *args, **options)
            if session is first and not given:
                given.append(1)
                in_thread(lambda: SaveGame(root).resume(second, lock)).join(10)
            return got
        with mock.patch.object(SaveGame, "_taken", then_another), self.assertRaises(SaveError):
            SaveGame(root).resume(first, lock)
        self.assertEqual((first.standing(), second.standing()), ("over", "playing"))
        with self.assertRaisesRegex(SessionHalted, "taken this save over"):
            first.act("看看四周。")
        SaveGame(root).resume(first, lock)
        self.assertEqual((first.standing(), second.standing()), ("playing", "over"))

    def test_a_turn_that_is_over_consolidates_nothing(self):
        """The save is resumed by another thread while a day that ended is consolidated: that waits for all of it, or comes before all."""
        root = self.opened()
        first, lock = self.committed(root, [*say("一"), *say("二")])
        first.world.advance(1440 * 2)
        first.elapsed_minutes += 1440 * 2
        SaveGame(root).write(first, lock)
        inside, order, real = threading.Event(), [], SqliteStore.consolidate

        def slow(store, npc_id, **options):
            order.append("begun")
            inside.set()
            resuming.append(in_thread(lambda: (SaveGame(root).resume(first, lock), order.append("resumed"))))
            resuming[-1].join(0.2)
            report = real(store, npc_id, **options)
            order.append("done")
            return report
        resuming = []
        with mock.patch.object(SqliteStore, "consolidate", slow), self.assertRaisesRegex(SessionHalted, "another state|opened"):
            first.act("我和老船家說話。")
        resuming[0].join(10)
        self.assertEqual(order, ["begun", "done", "resumed"])

    def test_a_turn_waits_to_be_told_whether_another_gets_the_save(self):
        for refused in (False, True):
            with self.subTest(refused=refused):
                self.setUp()
                root = self.opened()
                first, lock = self.committed(root, [*look(), *look()], kind=None)
                second, _ = self.new(look())
                read, reading, go, out = SaveGame._to_resume, threading.Event(), threading.Event(), {}

                def slow(game, *args):
                    reading.set()
                    go.wait(10)
                    if refused:
                        raise SaveError("not this one")
                    return read(game, *args)

                def take():
                    with contextlib.suppress(SaveError):
                        SaveGame(root).resume(second, lock)

                def play():
                    try:
                        out["r"] = first.act("看看四周。").status
                    except SessionHalted:
                        out["r"] = "halted"
                model = first.llm = Watched(look())
                with mock.patch.object(SaveGame, "_to_resume", slow):
                    taking = in_thread(take)
                    self.assertTrue(reading.wait(10))
                    turn = in_thread(play)
                    turn.join(0.2)
                    self.assertEqual(model.sent, [])
                    go.set()
                    taking.join(10), turn.join(10)
                self.assertEqual((out["r"], len(model.sent)), ("committed", 2) if refused else ("halted", 0))

    def test_a_turn_takes_nothing_of_a_state_the_session_is_being_set_to(self):
        session, _ = self.new()
        restore, set_, go = World.restore, threading.Event(), threading.Event()
        later = {**session.world.snapshot(), "minute": 5000}

        def slow(world, snapshot):
            restore(world, snapshot)
            set_.set()
            go.wait(2)

        def meanwhile():
            in_thread(lambda: session.resume(later, 3))
            set_.wait(10)
        session.llm = Watched([*look(), *look()], meanwhile)
        with mock.patch.object(World, "restore", slow), self.assertRaisesRegex(SessionHalted, "another state"):
            session.act("看看四周。")
        go.set()
        self.assertEqual([name for name, _ in session.llm.sent], ["turn_plan"])

    def test_a_session_that_has_a_save_is_not_set_back_past_it_by_hand(self):
        """With a memory, with none, and once it was closed: what its NPCs remember up to there is the save's, whoever plays it next."""
        for kind in ("sqlite", "memory", None):
            for closed in (False, True):
                with self.subTest(kind, closed=closed):
                    self.setUp()
                    root = self.opened()
                    session, lock = self.committed(root, [*say("一"), *say("二")], kind=kind)
                    first = session.world.snapshot()
                    session.act("我說第二句。")
                    SaveGame(root).write(session, lock)
                    if closed:
                        root.close()
                    held = files_of(self.save)
                    for state in ((first, 1), (first, 0)):
                        with self.assertRaises((ValueError, SessionHalted)) as caught:
                            session.resume(*state)
                        with self.assertRaises((ValueError, SessionHalted)):
                            session.resume(*state, memory_turn=2)       # (nor its zone alone)
                    if not (closed and kind == "sqlite"):               # (which is not set at all before it is opened again)
                        self.assertIn("SaveGame.resume alone", str(caught.exception))
                        session.resume(session.world.snapshot(), 2)
                    self.assertEqual((session.turn, files_of(self.save)), (2, held))
                    if closed:
                        root = self.opened()
                        if kind == "sqlite":
                            session.memory = self.store("sqlite", root)
                        session.turn = 1                                # whatever a host did to it
                        with self.assertRaisesRegex(SaveError, "set back past the commit point"):
                            SaveGame(root).reopen(session)
                        session.turn = 2
                        SaveGame(root).reopen(session)

    def test_the_root_that_closes_meanwhile_is_a_save_error(self):
        for ask in ("reopen", "resume", "hold", "start"):
            with self.subTest(ask):
                self.setUp()
                root = self.opened()
                session, lock = self.committed(root, [*look(), *look()], kind=None)
                other, _ = self.new(look())
                lease, inside, go, out = root._leases[".lock"], threading.Event(), threading.Event(), []

                def change():
                    with lease.using():
                        inside.set()
                        go.wait(10)

                def asking():
                    game = SaveGame(root)
                    try:
                        {"reopen": lambda: game.reopen(session), "resume": lambda: game.resume(other, lock), "hold": game.hold, "start": lambda: game.start(other)}[ask]()
                    except Exception as failure:
                        out.append(failure)
                working = in_thread(change)
                inside.wait(10)
                closing = in_thread(root.close)
                while lease.open:
                    time.sleep(0.01)
                asked = in_thread(asking)
                asked.join(0.2)
                go.set()
                for thread in (working, closing, asked):
                    thread.join(10)
                self.assertEqual(([type(failure) for failure in out], "directory was closed" in str(out[0])), ([SaveError], True), out)

    def test_a_session_is_not_written_while_it_is_being_set(self):
        """Set back to the first turn, and saved from another thread in the middle of it: one state or the other, never of both."""
        root = self.opened()
        session, lock = self.committed(root, look(), kind=None)
        first = session.world.snapshot()
        session.llm = Watched(look())
        session.act("看看四周。")
        restore, set_, go = World.restore, threading.Event(), threading.Event()

        def slow(world, snapshot):
            restore(world, snapshot)
            set_.set()
            go.wait(1)
        with mock.patch.object(World, "restore", slow):
            setting = in_thread(lambda: session.resume(first, 1))
            set_.wait(10)
            writing = in_thread(lambda: SaveGame(root).write(session, lock))
            writing.join(0.2)
            self.assertTrue(writing.is_alive())
            go.set()
            setting.join(10), writing.join(10)
        entry = read_save(self.save)["zones"]["zone-a"]
        self.assertEqual((entry["turn"], entry["world"]), (1, first))

    def test_a_day_is_put_in_order_whole_before_the_save_is_closed_and_one_that_was_interrupted_is_still_owed(self):
        """The root is closed while the memories of a day are put in order: it is closed once that is done, and the turn stops there."""
        root = self.opened()
        session, lock = self.committed(root, [*say("一"), *say("二"), *say("三")])
        session.advance(3 * session.world.cycle_minutes())
        SaveGame(root).write(session, lock)
        owed = session.consolidated_day
        consolidate = SqliteStore.consolidate

        def closing(store, *args, **options):
            in_thread(root.close)
            while store.held_by is None or store.held_by.open:
                pass
            return consolidate(store, *args, **options)
        with mock.patch.object(SqliteStore, "consolidate", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
            session.act("我說一句。")
        self.assertEqual((session.consolidated_day, session.memory_reports), (owed, []))
        with mock.patch.object(SqliteStore, "consolidate", closing), self.assertRaises(SessionHalted):
            session.act("我說一句。")
        self.assertEqual((session.standing(), [report.npc_id for report in session.memory_reports]), ("closed", [NPC]))
        self.assertGreater(session.consolidated_day, owed)
        again = self.opened()
        session.memory = self.store("sqlite", again)
        SaveGame(again).reopen(session)
        self.assertEqual(session.act("我說一句。").status, "committed")
        self.assertEqual(len(session.memory_reports), 1)


class UnheldMemoryTests(SaveCase):
    """A store that is nobody's yet, or not any more, writes nothing by being looked at, though it owes something to a save."""

    def owing(self):
        root = self.opened()
        old, lock = self.committed(root, [*say("一"), *say("二")])
        old.act("我說沒有存的一句。")
        write = SaveRoot.write_atomic

        def full(root_, rel, data):
            if not rel.startswith("memory/"):
                raise FULL
            return write(root_, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", full), \
                mock.patch.object(SqliteStore, "_discard_place", side_effect=FULL), self.assertRaises(OSError):
            SaveGame(root).write(old, lock)
        self.assertTrue((self.save / "memory" / ".return").exists())
        return root, lock

    def test_whatever_the_session_stands_like(self):
        with self.subTest("playing"):                                               # a preview of its own changes nothing either
            root, lock = self.owing()
            session, _ = self.new(say("三"), memory=self.store("sqlite", root))
            with mock.patch.object(SqliteStore, "_discard_place", side_effect=FULL):
                SaveGame(root).resume(session, lock)
            held = files_of(self.save)
            self.assertIn("沒有存", "".join(self.said()))
            asked = session.preview("我和老船家說話。")
            self.assertEqual((session.standing(), files_of(self.save)), ("playing", held))
            self.assertNotIn("沒有存", json.dumps(asked, ensure_ascii=False))
            session.act("我和老船家說話。")
            self.assertNotIn("沒有存", "".join(self.said()))
        for standing in ("unopened", "closed", "over", "shown"):
            with self.subTest(standing):
                self.setUp()
                root, lock = self.owing()
                session, _ = self.new(look(), look())
                if standing in ("closed", "over"):
                    SaveGame(root).resume(session, lock)
                    (self.save / "memory" / ".return").write_bytes(b'{"behind":{"' + NPC.encode() + b'":[1,1440,10,{}]},"unlisted":[],"reached":{}}\n')
                    if standing == "over":
                        other, _ = self.new(look())
                        kept = self.save / "memory" / ".return"
                        debt = kept.read_bytes()
                        SaveGame(root).resume(other, lock)
                        kept.write_bytes(debt)
                    else:
                        root.close()
                        root = self.opened()
                elif standing == "shown":
                    SaveGame(root, lock_save=False).resume(session, lock)
                session.memory = self.store("sqlite", self.opened())                # it has read what is owed
                self.assertEqual(session.standing(), standing)
                new, _ = self.new(say("三"), memory=self.store("sqlite", root))     # and somebody else settles it, and plays on
                SaveGame(root).resume(new, lock)
                new.act("我說新的一句。")
                SaveGame(root).write(new, lock)
                held = files_of(self.save)
                self.assertIn("我說新的一句", "".join(self.said()))
                session.preview("我和老船家說話。")
                for look_ in (lambda: session.memory.rebuild_index(NPC), lambda: session.memory.events(NPC), lambda: session.memory.core(NPC), lambda: session.memory.log(NPC)):
                    look_()
                self.assertEqual(files_of(self.save), held)
                self.assertTrue([e for e in session.memory.events(NPC) if "新的一句" in e.text])


class UsableTests(SaveCase):
    """What somebody who writes a host, or plays from a shell, reads first."""

    def test_a_save_that_is_not_there_is_said_to_be_none(self):
        session, lock = self.new(look())
        with self.assertRaisesRegex(SaveError, "^there is no save here: SaveGame.start begins one$"):
            SaveGame(self.opened()).resume(session, lock)
        first, lock = self.new(look())
        root = self.opened("doubt")
        SaveGame(root).start(first)
        read, write = SaveRoot.read_bytes, SaveRoot.write_atomic

        def no_index(root_, rel, *args, **options):
            if rel == "index.json":
                raise OSError(errno.EIO, "Input/output error")
            return (write if args else read)(root_, rel, *args, **options)
        with mock.patch.object(SaveRoot, "write_atomic", no_index), mock.patch.object(SaveRoot, "read_bytes", no_index), \
                self.assertRaises(SaveCommitUnknown):
            SaveGame(root).write(first, lock)
        self.assertEqual(first.standing(), "over")
        self.assertIn("SaveGame.start", first.halted)                           # its first write, and none there: begun again
        with self.assertRaisesRegex(SaveError, "SaveGame.start"):
            SaveGame(root).resume(first, lock)
        SaveGame(root).start(first)
        SaveGame(root).write(first, lock)

    def test_a_directory_that_cannot_be_locked_is_a_save_error_and_no_traceback(self):
        from theseed.cli import main
        root = self.opened()
        session, lock = self.new(look())
        with mock.patch.object(SaveRoot, "hold_lock", side_effect=PermissionError(errno.EACCES, "Permission denied")):
            for ask in (SaveGame(root).hold, lambda: SaveGame(root).start(session)):
                with self.assertRaisesRegex(SaveError, "Permission denied.*must be able to write"):
                    ask()
            with contextlib.redirect_stderr(io.StringIO()) as said:
                code = main(["play", str(self.zone_a_dir), "--pack-root", str(self.pack), "--save", str(self.base / "cli"), "--base-url",
                             "http://127.0.0.1:9/v1", "--model", "none", "--script", str(self.pack / "world-pack.yaml")])
        self.assertEqual(code, 2)
        self.assertIn("Permission denied", said.getvalue())

    def test_a_root_that_was_closed_is_said_to_be(self):
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        game = SaveGame(root)
        root.close()
        fresh, _ = self.new(look())
        for ask in (lambda: game.write(session, lock), lambda: game.reopen(session), lambda: game.start(fresh), lambda: game.resume(fresh, lock),
                    SaveGame(root).hold):
            with self.assertRaisesRegex(SaveError, "directory was closed"):
                ask()
        self.assertEqual((session.standing(), fresh.standing()), ("closed", "free"))

    def test_a_root_that_closes_in_the_middle_is_said_to_be_closed_wherever_it_was(self):
        """Another thread closes it while a method goes on, at one or another of the times it looks at the directory: SaveError, and
        never what the closed root raises."""
        live, me, closed = SaveRoot._live, threading.get_ident(), {}
        for ask in ("reopen", "resume", "start", "write", "hold", "exists", "read", "saved_turn", "place"):
            for at in range(1, 60, 3):
                self.setUp()
                root = self.opened()
                if ask == "start":
                    session, lock = self.new(look())
                else:
                    session, lock = self.committed(root, [*look(), *look()], kind=None)
                    if ask in ("reopen", "write"):
                        root.close()
                        root = self.opened()
                other, _ = self.new(look())
                game, seen = SaveGame(root), []

                def looked(of):
                    if of is root and threading.get_ident() == me and not closed:
                        seen.append(1)
                        if len(seen) == at:
                            closed[at] = in_thread(root.close)
                            closed[at].join(0.01)                  # (it waits, where something is being changed)
                    return live(of)
                calls = {"reopen": lambda: game.reopen(session), "resume": lambda: game.resume(other, lock), "start": lambda: game.start(session),
                         "write": lambda: game.write(session, lock)}
                with self.subTest(ask, at=at), mock.patch.object(SaveRoot, "_live", looked), contextlib.suppress(SaveError):
                    calls.get(ask, getattr(game, ask))()
                if not closed:
                    break
                closed.pop(at).join(10)

    def test_a_session_that_has_the_save_by_another_root_is_told_so(self):
        """The directory opened twice in one process: it is the session itself that has it, nobody else, and nobody waits for that."""
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        again = SaveGame(self.opened())
        for ask in (lambda: again.write(session, lock), lambda: again.reopen(session), lambda: again.resume(session, lock), lambda: again.start(session)):
            with self.assertRaisesRegex(SaveError, "by another SaveRoot of this directory"):
                ask()
        self.assertEqual((session.standing(), session.act("看看四周。").status), ("playing", "committed"))
        root.close()
        again.write(session, lock)
        other, _ = self.new(look())
        with self.assertRaisesRegex(SaveError, "in use by another session"):
            SaveGame(self.opened()).resume(other, lock)

    def test_a_memory_that_does_not_say_it_only_reads_is_not_shown_a_save_with(self):
        class Own:
            """What the contract asks for, and nothing else."""

            def __init__(self, **says):
                self.__dict__.update(says)
        for name in ("record", "recall", "core", "consolidate", "forget", "reset_zone", "forget_audience"):
            setattr(Own, name, lambda *args, **options: None)
        root = self.opened()
        _, lock = self.committed(root, kind=None)
        with self.assertRaisesRegex(SaveError, "read_only"):
            SaveGame(root, lock_save=False).resume(self.new(memory=Own())[0], lock)
        shown, _ = self.new(memory=Own(read_only=True))
        SaveGame(root, lock_save=False).resume(shown, lock)
        self.assertEqual(shown.standing(), "shown")

    def test_what_the_host_holds_is_for_whoever_asks_by_whatever_game(self):
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        for ask in (lambda: SaveGame(root).reopen(session), lambda: SaveGame(root).write(session, lock)):
            root.close()
            root = self.opened()
            SaveGame(root).hold()
            SaveGame(root).hold()                                              # twice held, held once
            ask()
            self.assertEqual(session.standing(), "playing")
        game = SaveGame(root)
        game.write(session, lock)
        for holder in (game, SaveGame(root)):                                   # somebody plays: by this game or another
            with self.assertRaisesRegex(SaveError, "in use"):
                holder.hold()
        self.assertEqual(session.act("看看四周。").status, "committed")

    def test_a_copy_is_no_other_slot_of_a_save_that_is_open(self):
        root = self.opened("one")
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        shutil.copytree(self.base / "one", self.base / "copy", ignore=shutil.ignore_patterns(".lock"))     # (held: Windows does not let it be read)
        for ask in (lambda game: game.resume(session, lock), lambda game: game.write(session, lock), lambda game: game.reopen(session)):
            with self.assertRaises(SaveError):
                ask(SaveGame(self.opened("copy")))
        self.assertEqual(session.standing(), "playing")
        shown, _ = self.new(look())
        SaveGame(root, lock_save=False).resume(shown, lock)
        with self.assertRaisesRegex(SaveError, "one save as long as it lasts"):
            SaveGame(self.opened("copy")).resume(shown, lock)
        root.close()                                                            # closed here, it may have been put there
        SaveGame(self.opened("copy")).reopen(session)
        self.assertEqual(session.standing(), "playing")

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_forked_process_can_close_while_the_parent_hands_over_the_save(self):
        root = self.opened()
        inside, go = threading.Event(), threading.Event()

        def ask(_before):
            inside.set()
            go.wait(20)

        worker = in_thread(lambda: root.hand_over(".lock", ask))
        try:
            self.assertTrue(inside.wait(10))
            pid = os.fork()
            if pid == 0:
                try:
                    root.close()
                except BaseException:
                    os._exit(1)
                os._exit(0)
            for _ in range(100):
                done, status = os.waitpid(pid, os.WNOHANG)
                if done:
                    self.assertEqual(status, 0)
                    break
                time.sleep(0.05)
            else:
                os.kill(pid, 9)
                os.waitpid(pid, 0)
                self.fail("the child waited for the parent's handover")
        finally:
            go.set()
            worker.join(10)
        self.assertTrue(root.holds_lock(".lock"))

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_process_that_was_forked_waits_for_nobody_it_does_not_have(self):
        root = self.opened()
        lease, inside, go = root.take_lease(".lock"), threading.Event(), threading.Event()

        def change():
            with lease.using():
                inside.set()
                go.wait(20)
        worker = in_thread(change)
        inside.wait(10)
        pid = os.fork()
        if pid == 0:
            try:
                root.close()
            finally:
                os._exit(0)
        for _ in range(100):
            done, _status = os.waitpid(pid, os.WNOHANG)
            if done:
                break
            time.sleep(0.05)
        else:
            os.kill(pid, 9), os.waitpid(pid, 0)
            self.fail("the forked process hangs")
        go.set()
        worker.join(10)
        self.assertTrue(lease.open)

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_process_that_was_forked_has_no_save_by_the_root_it_inherited(self):
        """Two would write by one lock. By a root of its own, once the parent closed, it has it."""
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        held = files_of(self.save)
        heard, told = os.pipe()

        def ask(what) -> str:
            pid = os.fork()
            if pid == 0:
                said = "?"
                try:
                    said = what()
                except BaseException as failure:
                    said = f"{type(failure).__name__}: {failure}"
                finally:
                    os.write(told, said.encode())
                    os._exit(0)
            os.waitpid(pid, 0)
            return os.read(heard, 4096).decode()
        fresh, _ = self.new([*look(), *look()])

        def play(by) -> str:
            game = SaveGame(by())
            game.resume(fresh, lock)
            fresh.act("看看四周。")
            game.write(fresh, lock)
            return "written"
        self.assertRegex(ask(lambda: play(lambda: root)), "^SaveError: this process was forked")
        self.assertRegex(ask(lambda: str(SaveGame(root).hold())), "^SaveError: this process was forked")
        self.assertRegex(ask(lambda: str(SharedSave(root).hold())), "^SaveError: this process was forked")
        self.assertEqual(files_of(self.save), held)
        self.assertEqual(session.act("看看四周。").status, "committed")
        root.close()
        self.assertEqual(ask(lambda: play(self.opened)), "written")
        os.close(heard), os.close(told)

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_process_that_was_forked_does_not_let_go_of_the_lock(self):
        root = self.opened()
        SaveGame(root).hold()
        pid = os.fork()
        if pid == 0:
            try:
                root.close()
            finally:
                os._exit(0)
        os.waitpid(pid, 0)
        with self.assertRaisesRegex(SaveError, "in use"):
            SaveGame(self.opened()).hold()


class TakenChangeTests(world_tests.FlagsThePackNoLongerDeclaresTests):
    """(the cases of the class it is made from are run there)"""

    def test_a_players_file_spoiled_once_the_change_was_taken_is_kept_too(self):
        """world.json holds the change, and nothing was cleaned up yet: nobody played since, so the file is what was written or damaged."""
        w = self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")), memory=False)
        for turn in (LIT, KEEPSAKE):
            self.assertEqual(w.act("alice", "我行動。", script(*turn)).status, "committed")
        w.close()
        pack = self.without_bell_and_lantern()
        over, asked = SharedSave.change_is_over, []

        def stopping(save):                                                     # (the first is of a change before this one)
            asked.append(1)
            if len(asked) > 1:
                raise KeyboardInterrupt
            return over(save)
        with mock.patch.object(SharedSave, "change_is_over", stopping), self.assertRaises(KeyboardInterrupt):
            self.open_with(pack)
        self.assertTrue((self.save_dir / "pack-change" / ".change").exists())
        path = self.save_dir / "players" / "alice.json"
        was = path.read_bytes()
        state = json.loads(was)
        state["personal_flags"]["zone-a"] = []
        path.write_text(json.dumps(state, ensure_ascii=False), "utf-8")
        held = files_of(self.save_dir)
        with self.assertRaisesRegex(SaveError, "neither what it was before the change nor what the change wrote"):
            self.open_with(pack)
        self.assertEqual(files_of(self.save_dir), held)
        path.write_bytes(was)
        w = self.open_with(pack)
        self.assertEqual(w.players["alice"].personal_flags["zone-a"], {"keepsake_received"})


for _name in dir(world_tests.FlagsThePackNoLongerDeclaresTests):
    if _name.startswith("test_"):
        setattr(TakenChangeTests, _name, None)


if __name__ == "__main__":
    unittest.main()
