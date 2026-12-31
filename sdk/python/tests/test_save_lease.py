"""One writer to a save, whoever holds what: the lease (`theseed.fs.Lease`), the sessions and the worlds that have one, the
memories they change, and what is still to be finished when one of them stops."""

from __future__ import annotations

import asyncio
import contextlib
import errno
import inspect
import json
import re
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

import test_shared_world as shared_tests  # noqa: E402
from save_files import another, first_write, read_save, save_files  # noqa: E402
from test_known_npcs import card  # noqa: E402
from test_memory_review import NPC, TIERS, StoreCase, event, made, talk  # noqa: E402
from test_save_review import DOWN, unseen  # noqa: E402
from test_save_v2 import FIND_RELIC, TwoZoneCase, add_npc, plan, scene  # noqa: E402
from test_shared_world import LIT, PLAIN, script  # noqa: E402
from test_world_review import FlagsThePackNoLongerDeclaresTests, QuickLocks, TIDE, files_of  # noqa: E402

from theseed.fs import SaveRoot  # noqa: E402
from theseed.fs import saves as saves_mod  # noqa: E402
from theseed.fs.lease import Lease, LeaseEnded, LeaseHeld  # noqa: E402
from theseed.llm import FakeDecision  # noqa: E402
from theseed.memory import WRITES, InMemoryStore, MemoryRuleError, RecallQuery, ReturnNotKept, SqliteStore, TierPolicy  # noqa: E402
from theseed.memory import stores as stores_mod  # noqa: E402
from theseed.session.engine import SessionHalted  # noqa: E402
from theseed.session.save import SaveError, SaveGame  # noqa: E402
from theseed.session import shared as shared_mod  # noqa: E402
from theseed.world import zones_of_pack  # noqa: E402
from theseed.session.shared import (PlayerFileUnknown, PlayerRemoving, SharedSave, SharedWorld, SharedWorldError,  # noqa: E402
                                    WorldNeedsReopen)

SECRET = "生鏽的鑰匙埋在燈塔下"
FULL = OSError(errno.ENOSPC, "No space left on device")


def in_thread(run):
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


# --------------------------------------------------------------------------- the lease itself


class HoldTests(QuickLocks):
    def test_of_two_leases_that_ask_for_a_store_at_once_one_holds_it(self):
        """Whether it is held is looked at and changed in one step."""
        with SqliteStore(self.base / "held") as store:
            leases, out, real = (Lease(), Lease()), [], store._base.leased
            both = threading.Barrier(2)

            def leased(lease):
                with contextlib.suppress(threading.BrokenBarrierError):
                    both.wait(0.5)                                   # as late as it can be: each has seen that nobody holds it
                return real(lease)

            def hold(lease):
                try:
                    store.hold_by(lease)
                    out.append(lease)
                except MemoryRuleError:
                    out.append(None)
            with mock.patch.object(store._base, "leased", leased):
                for thread in [in_thread(lambda lease=lease: hold(lease)) for lease in leases]:
                    thread.join(10)
            self.assertEqual(sorted(map(bool, out)), [False, True])
            self.assertIs(store.held_by, next(filter(None, out)))


class LeaseTests(QuickLocks):
    def test_it_is_ended_once_whoever_is_inside_has_left_and_lets_nobody_in_again(self):
        lease, inside, leave, log = Lease(), threading.Event(), threading.Event(), []

        def change():
            with lease.using():
                inside.set()
                leave.wait(10)
                with lease.using():                                  # deeper in, though it is being ended by now
                    log.append("changed")
        worker = in_thread(change)
        inside.wait(10)
        ender = in_thread(lambda: (lease.end("over"), log.append("ended")))
        while lease.open:
            pass
        with self.assertRaisesRegex(LeaseEnded, "over"), lease.using():
            self.fail("nobody is let in")
        self.assertEqual(log, [])
        leave.set()
        worker.join(10), ender.join(10)
        self.assertEqual(log, ["changed", "ended"])
        lease.end("another reason")
        self.assertEqual(lease.ended, "over")

    def test_nobody_gets_it_while_somebody_is_inside_though_it_was_ended(self):
        """Ended by one, let go of by another or closed, and asked for by a third, all at once: the third waits as long as the second."""
        for how in ("end", "release", "give back"):
            with self.subTest(how), SaveRoot.open(self.base / "x", create=True) as root:
                lease = root.take_lease(".lock")
                held, inside, leave, log = root.leased(lease), threading.Event(), threading.Event(), []

                def change():
                    with lease.using():
                        held.write_atomic("f", b"1")
                        inside.set()
                        leave.wait(10)
                        held.write_atomic("f", b"2")
                        log.append("old")
                worker = in_thread(change)
                inside.wait(10)
                ender = in_thread({"end": lambda: lease.end("over"), "release": lambda: root.release_lock(".lock"),
                                   "give back": lambda: root.give_back(".lock", lease)}[how])
                while lease.open:
                    pass
                taking = in_thread(lambda: (root.leased(root.take_lease(".lock")).write_atomic("f", b"3"), log.append("new")))
                taking.join(0.2)
                self.assertEqual(log, [])
                with SaveRoot.open(self.base / "x") as other, self.assertRaises(TimeoutError):
                    other.take_lease(".lock", timeout=0.05)
                leave.set()
                for thread in (worker, ender, taking):
                    thread.join(10)
                self.assertEqual((log, root.read_bytes("f", limit=9), root.holds_lock(".lock")), (["old", "new"], b"3", True))

    def test_it_is_closing_until_the_last_change_is_whole(self):
        """Whoever is inside may change what it guards until they have left it, all they still have to write; nobody else may."""
        lease, inside, go, said = Lease(), threading.Event(), threading.Event(), []

        def change():
            with lease.using():
                inside.set()
                go.wait(10)
                with lease.using():
                    said.append((lease.refusal(), lease.ended, lease.open))
        worker = in_thread(change)
        inside.wait(10)
        ender = in_thread(lambda: lease.end("over", closed=True))
        while lease.open:
            pass
        self.assertEqual((lease.refusal(), lease.ended, lease.closed), ("over", None, True))
        go.set()
        worker.join(10), ender.join(10)
        self.assertEqual((said, lease.ended), ([(None, None, False)], "over"))

    def test_a_wait_that_is_interrupted_leaves_it_as_it_was(self):
        """Somebody waits for the holder to leave, to look at what it left, and is stopped (Ctrl-C): the holder goes on, in any thread, and
        the next who asks is answered."""
        with SaveRoot.open(self.base / "x", create=True) as root:
            lease = root.take_lease(".lock")
            inside, go = threading.Event(), threading.Event()

            def change():
                with lease.using():
                    inside.set()
                    go.wait(10)
            worker = in_thread(change)
            inside.wait(10)
            with mock.patch.object(lease._turn, "wait", side_effect=KeyboardInterrupt), self.assertRaises(KeyboardInterrupt):
                root.hand_over(".lock", lambda _before: None, instead="taken")
            go.set()
            worker.join(10)
            wrote = in_thread(lambda: root.leased(lease).write_atomic("f", b"1"))
            wrote.join(5)
            self.assertFalse(wrote.is_alive())
            self.assertTrue(lease.open)
            root.leased(root.take_lease(".lock", instead="taken")).write_atomic("f", b"2")
            self.assertEqual((root.read_bytes("f", limit=9), lease.ended), (b"2", "taken"))

    def test_it_is_not_given_up_from_inside_a_change(self):
        lease = Lease()
        with lease.using():
            with self.assertRaisesRegex(RuntimeError, "from inside"):
                lease.end("over")
            self.assertTrue(lease.open)

    def test_a_handle_whose_lease_is_over_changes_nothing_by_any_method(self):
        with SaveRoot.open(self.base / "x", create=True) as root:
            root.write_atomic("d/f", b"1")
            lease = root.take_lease(".lock")
            held = root.leased(lease)
            held.write_atomic("d/g", b"2")
            with self.assertRaises(LeaseHeld):
                root.take_lease(".lock")
            other = root.leased(root.take_lease(".lock", instead="taken"))
            before = files_of(self.base / "x")
            for name in saves_mod.CHANGES:
                args = ("d/f", b"3") if name in ("write_atomic", "append", "publish") else ("d/f",)
                with self.subTest(name), self.assertRaisesRegex(LeaseEnded, "taken"):
                    getattr(held, name)(*args)
            with self.assertRaises(LeaseEnded), held.lock("d/.lock"):
                pass
            self.assertEqual((files_of(self.base / "x"), held.read_bytes("d/f", limit=9)), (before, b"1"))     # and still reads
            other.remove("d/g")
        self.assertIsNotNone(other.lease.ended)                       # the root is closed: so is what it gave

    def test_a_handle_that_is_closed_while_the_save_is_handed_over_closes_nothing_of_the_next(self):
        """Whose the root is may be told once the one who asks for it has it, or has not: not while they are asking."""
        for refused in (False, True):
            with self.subTest(refused=refused), SaveRoot.open(self.base / "x", create=True) as root:
                lease = root.take_lease(".lock")
                held, asked, answer, out = root.leased(lease), threading.Event(), threading.Event(), []

                def ask(_before):
                    asked.set()
                    answer.wait(10)
                    if refused:
                        raise ValueError("not this one")

                def take():
                    try:
                        out.append(root.hand_over(".lock", ask, instead="taken")[0])
                    except ValueError:
                        out.append(None)
                taking = in_thread(take)
                asked.wait(10)
                closing = in_thread(held.close)
                closing.join(0.3)
                self.assertTrue(closing.is_alive())
                answer.set()
                taking.join(10), closing.join(10)
                self.assertFalse(taking.is_alive() or closing.is_alive())
                if refused:                                          # it is the last who had it
                    self.assertEqual((out, root.closed, lease.closed), ([None], True, True))
                    continue
                self.assertEqual((root.closed, out[0].open, root.holds_lock(".lock")), (False, True, True))
                root.leased(out[0]).write_atomic("f", b"1")
                with SaveRoot.open(self.base / "x") as other, self.assertRaises(TimeoutError):
                    other.take_lease(".lock", timeout=0.05)

    def test_a_handle_that_is_closed_while_other_locks_come_and_go_asks_them_all(self):
        with SaveRoot.open(self.base / "x", create=True) as root:
            held, stop, out = root.leased(root.take_lease(".lock")), threading.Event(), []
            for n in range(100):                                     # (over, and not let go of: each is asked)
                root.take_lease(f".over-{n}").end("over")
            kept = root.take_lease(".kept")
            self.addCleanup(sys.setswitchinterval, sys.getswitchinterval())
            sys.setswitchinterval(1e-6)

            def come_and_go():
                n = 0
                while not stop.is_set():
                    n += 1
                    root.take_lease(f".{n % 50}", instead="taken")
                    root.release_lock(f".{(n + 25) % 50}")
            worker = in_thread(come_and_go)
            try:
                for _ in range(2000):
                    held.close()
            except RuntimeError as failure:                          # (the dictionary changed while it was read)
                out.append(failure)
            finally:
                stop.set()
                worker.join(10)
            self.assertEqual((out, root.closed, kept.open), ([], False, True))

    def test_a_handle_is_not_closed_from_inside_a_change_and_nobody_waits_for_it_for_good(self):
        with SaveRoot.open(self.base / "x", create=True) as root:
            lease = root.take_lease(".lock")
            held, said = root.leased(lease), []
            with lease.using():
                taking = in_thread(lambda: said.append(root.take_lease(".lock", instead="taken")))
                deadline = time.monotonic() + 10
                while lease._paused is None and time.monotonic() < deadline:       # it waits for this one to leave
                    time.sleep(0.01)
                with self.assertRaisesRegex(RuntimeError, "from inside a change"):
                    held.close()
            taking.join(10)
            self.assertEqual((len(said), root.closed), (1, False))

    def test_whatever_changes_a_save_or_a_memory_is_known_to(self):
        """A method added later that writes, and is not named among those that ask the lease, fails here."""
        reads = {"open", "sub", "lock", "hold_lock", "holds_lock", "take_lease", "hand_over", "leased", "give_back", "release_lock", "close", "kind",
                 "exists", "read_private", "read_text", "same_directory", "listdir"}
        methods = {name for name, value in vars(SaveRoot).items() if not name.startswith("_") and (callable(value) or isinstance(value, classmethod))}
        self.assertEqual(methods - reads, set(saves_mod.CHANGES))
        for store in (SqliteStore, InMemoryStore):
            public = {name: value for name, value in inspect.getmembers(store, inspect.isfunction) if not name.startswith("_")}
            asks = {name for name, value in public.items() if "self._writable()" in inspect.getsource(value)}
            asks |= {name for name, value in inspect.getmembers(stores_mod._StoreLogic, inspect.isfunction)
                     if not name.startswith("_") and "self._writable()" in inspect.getsource(value)}
            self.assertLessEqual(asks, WRITES)
            self.assertLessEqual({n for n in WRITES if n not in ("import_memory", "hold_by") or store is SqliteStore}, set(public))


# --------------------------------------------------------------------------- one session to a save


class SessionLeaseTests(TwoZoneCase):
    def setUp(self):
        super().setUp()
        add_npc(self.zone_a_dir, NPC, "老船家", [])

    def playing(self, *turns, memory=None, zone="zone-a"):
        loaded, lock = self.load(zone)
        return self.session(loaded, [reply for turn in turns for reply in turn], memory=memory), lock

    def test_one_game_does_not_write_the_session_it_let_go_of(self):
        """The same SaveGame resumed another session, which lit the lamp: the first does not take that back."""
        root = self.open_save()
        game = SaveGame(root)
        first, lock = self.playing(TIDE, TIDE)
        game.start(first)
        self.assertEqual(first.act("看看四周。").status, "committed")
        game.write(first, lock)
        second, _ = self.playing(FIND_RELIC)
        game.resume(second, lock)
        self.assertEqual(second.act("翻找木箱。").status, "committed")
        game.write(second, lock)
        held = save_files(self.base / "save")
        for game_ in (game, SaveGame(root)):
            with self.assertRaisesRegex(SaveError, "taken this save over"):
                game_.write(first, lock)
        with self.assertRaises(SessionHalted):
            first.advance(5)
        stranger, _ = self.playing(TIDE)
        for game_ in (game, SaveGame(root)):                                                # nor one that never saw it, and it puts
            with self.assertRaisesRegex(SaveError, "has no save"):                          # nobody out
                game_.write(stranger, lock)
        self.assertEqual(save_files(self.base / "save"), held)
        game.write(second, lock)

    def test_a_preview_reads_the_new_index_when_a_save_retired_the_zone_file(self):
        root = self.open_save()
        game = SaveGame(root)
        player, lock = self.playing(TIDE, FIND_RELIC)
        game.start(player)
        self.assertEqual(player.act("看看四周。").status, "committed")
        game.write(player, lock)
        self.assertEqual(player.act("翻找木箱。").status, "committed")
        shown, _ = self.playing(TIDE)
        reader = SaveGame(root, lock_save=False)
        read = reader._read_zone

        def during_save(*args, **kw):
            if shown_read.call_count == 1:
                game.write(player, lock)
            return read(*args, **kw)

        with mock.patch.object(reader, "_read_zone", side_effect=during_save) as shown_read:
            reader.resume(shown, lock)
        self.assertEqual((shown.turn, shown.world.flags), (2, {"relic_found"}))
        self.assertEqual(player.standing(), "playing")

    def test_what_is_shown_is_what_was_read_and_is_never_written(self):
        """A preview read the first turn while the second was being saved: it is neither, whatever the disk says by then."""
        root = self.open_save()
        game = SaveGame(root)
        player, lock = self.playing(TIDE, FIND_RELIC)
        game.start(player)
        self.assertEqual(player.act("看看四周。").status, "committed")
        game.write(player, lock)
        self.assertEqual(player.act("翻找木箱。").status, "committed")
        shown, _ = self.playing(TIDE)
        reader, real = SaveGame(root, lock_save=False), type(shown).resume

        def resume(session, *args, **kw):
            notes = real(session, *args, **kw)
            game.write(player, lock)
            return notes
        with mock.patch.object(type(shown), "resume", resume):
            reader.resume(shown, lock)
        root.close()
        with SaveRoot.open(self.base / "save") as again:
            held = save_files(self.base / "save")
            for writer in (SaveGame(again), reader):
                with self.assertRaises(SaveError):
                    writer.write(shown, lock)
            self.assertEqual(save_files(self.base / "save"), held)
            game = SaveGame(again)
            game.resume(shown, lock)                                               # read again by one that may write: it goes on
            self.assertEqual((shown.turn, shown.world.flags), (2, {"relic_found"}))
            game.write(shown, lock)

    def test_one_that_is_refused_puts_nobody_out(self):
        root = self.open_save()
        player, lock = self.playing(TIDE, FIND_RELIC)
        game = SaveGame(root)
        game.start(player)
        self.assertEqual(player.act("看看四周。").status, "committed")
        game.write(player, lock)
        with (self.zone_a_dir / "quests" / "quest-lighthouse.md").open("a", encoding="utf-8") as file:
            file.write("\n改過了。\n")
        for ask in (lambda s, changed: SaveGame(root).start(s), lambda s, changed: SaveGame(root).resume(s, changed),
                    lambda s, changed: SaveGame(root).hold()):
            other, changed = self.playing(TIDE)
            with self.assertRaises(SaveError):
                ask(other, changed)
            self.assertIsNone(player.halted)
        self.assertEqual(player.act("翻找木箱。").status, "committed")
        game.write(player, lock)

    def test_cancellation_during_a_write_or_its_rollback_ends_the_lease(self):
        game = SaveGame(self.open_save())
        for stage in ("write", "rollback"):
            with self.subTest(stage=stage):
                player, lock = self.playing(TIDE)
                game.start(player)
                failure = asyncio.CancelledError if stage == "write" else DOWN
                with mock.patch.object(SaveRoot, "write_atomic", side_effect=failure), \
                        mock.patch.object(player, "rewind_memory", side_effect=asyncio.CancelledError), \
                        self.assertRaises(asyncio.CancelledError):
                    game.write(player, lock)
                self.assertTrue(game.unknown)
                with self.assertRaisesRegex(SaveError, "not known"):
                    game.write(player, lock)

    def test_a_write_that_was_interrupted_is_read_back_before_play_goes_on(self):
        root = self.open_save()
        player, lock = self.playing(TIDE, FIND_RELIC)
        game, real = SaveGame(root), SaveRoot.write_atomic
        game.start(player)
        self.assertEqual(player.act("看看四周。").status, "committed")

        def write(root_, rel, data):
            real(root_, rel, data)
            if rel == "index.json":
                raise KeyboardInterrupt
        with mock.patch.object(SaveRoot, "write_atomic", write), self.assertRaises(KeyboardInterrupt):
            game.write(player, lock)
        with self.assertRaises(SessionHalted):
            player.act("翻找木箱。")
        self.assertTrue(game.unknown)
        game.resume(player, lock)
        self.assertEqual((player.turn, player.act("翻找木箱。").status), (1, "committed"))
        game.write(player, lock)

    def test_what_was_remembered_goes_on_in_the_next_sessions_own_memory(self):
        root = self.open_save()
        told = [plan("和老船家聊潮水", ["老船家"]), scene("你們聊起潮水。", ["老船家"], [("老船家", "潮水不會等人。")])]
        other = [plan("聊燈", ["老船家"]), scene("老船家指著堤外的燈。", ["老船家"], [("老船家", "那盞燈又熄了。")])]
        store = InMemoryStore(policy=TierPolicy({NPC: "COMPANION"}))
        first, lock = self.playing(told, memory=store)
        SaveGame(root).start(first)
        self.assertEqual(first.act("我和老船家聊潮水。").status, "committed")
        SaveGame(root).write(first, lock)
        store = another(store)
        second, _ = self.playing(other, memory=store)
        SaveGame(root).resume(second, lock)
        result = second.act("我問老船家那盞燈。")
        self.assertEqual((result.status, {e.turn for e in store.events(NPC)}), ("committed", {1, 2}), result.notes)
        SaveGame(root).write(second, lock)

    def test_a_session_that_lost_the_save_tells_the_npcs_nothing_more(self):
        root = self.open_save()
        memory = InMemoryStore(policy=TierPolicy({NPC: "COMPANION"}))
        told = [plan("和老船家聊潮水", ["老船家"]), scene("你們聊起潮水。", ["老船家"], [("老船家", "潮水不會等人。")])]
        other = [plan("聊燈", ["老船家"]), scene("老船家指著堤外的燈。", ["老船家"], [("老船家", "那盞燈又熄了。")])]
        first, lock = self.playing(told, other, memory=memory)
        SaveGame(root).start(first)
        self.assertEqual(first.act("我和老船家聊潮水。").status, "committed")
        SaveGame(root).write(first, lock)
        first_memory, memory = memory, another(memory)
        second, _ = self.playing(other, memory=memory)
        game = SaveGame(root)
        game.resume(second, lock)
        self.assertEqual(second.act("我問老船家那盞燈。").status, "committed")
        game.write(second, lock)
        held = memory.events(NPC)
        before = first_memory.events(NPC)
        with self.assertRaises(SessionHalted):
            first.act(f"我對老船家說：{SECRET}。")
        with self.assertRaises(SessionHalted):
            first.memory.record(event("told", SECRET, turn=2, audience=None))
        with self.assertRaises(SaveError):
            SaveGame(root).write(first, lock)
        self.assertEqual((memory.events(NPC), first_memory.events(NPC)), (held, before))
        memory = another(memory)
        third, _ = self.playing(memory=memory)
        SaveGame(root).resume(third, lock)
        self.assertEqual(memory.events(NPC), held)

    def test_whoever_takes_the_save_over_waits_for_the_turn_that_is_being_told(self):
        """The first session's turn is in the middle of its memory when the second asks for the save."""
        root = self.open_save()
        memory = SqliteStore(root, policy=TierPolicy({NPC: "COMPANION"}))
        self.addCleanup(memory.close)
        told = [plan("和老船家聊潮水", ["老船家"]), scene("你們聊起潮水。", ["老船家"], [("老船家", "潮水不會等人。")])]
        first, lock = self.playing(TIDE, told, memory=memory)
        game = SaveGame(root)
        game.start(first)
        first.act("看看四周。")
        game.write(first, lock)
        kept = another(memory)
        self.addCleanup(kept.close)
        second, _ = self.playing(memory=kept)
        begun, go, real, order = threading.Event(), threading.Event(), memory.record, []

        def record(what):
            begun.set()
            go.wait(10)
            order.append("told")
            return real(what)
        memory.record = record
        turn = in_thread(lambda: first.act("我和老船家聊潮水。"))
        begun.wait(10)
        taking = in_thread(lambda: (SaveGame(root).resume(second, lock), order.append("taken")))
        taking.join(0.2)
        self.assertTrue(taking.is_alive())
        go.set()
        turn.join(10), taking.join(10)
        self.assertEqual((order[-1], order.count("taken")), ("taken", 1))
        self.assertEqual([e for e in kept.events(NPC) if e.turn > 1], [])       # a turn never saved: brought back by the second

    def test_a_memory_that_is_read_only_is_no_memory_to_play_with(self):
        root = self.open_save()
        with SqliteStore(root, policy=TierPolicy({NPC: "COMPANION"}), read_only=True) as store:
            session, lock = self.playing(TIDE, memory=store)
            with self.assertRaisesRegex(SaveError, "read only"):
                SaveGame(root).start(session)
            self.assertEqual(SaveGame(root, lock_save=False).start(session), [])

    def test_a_save_that_could_not_be_begun_is_not_played(self):
        root = self.open_save()
        memory = InMemoryStore(policy=TierPolicy({NPC: "COMPANION"}))
        session, lock = self.playing(TIDE, TIDE, memory=memory)
        game = SaveGame(root)
        for failure in (ReturnNotKept("it could not be written down"), KeyboardInterrupt()):
            with mock.patch.object(memory, "discard_after", side_effect=failure), self.assertRaises((SaveError, KeyboardInterrupt)):
                game.start(session)
            for ask in (lambda: session.act("看看四周。"), lambda: session.advance(5)):
                with self.assertRaises(SessionHalted):
                    ask()
            with self.assertRaises(SaveError):
                game.write(session, lock)
        game.start(session)
        self.assertEqual(session.act("看看四周。").status, "committed")
        game.write(session, lock)

    def test_what_was_written_is_not_asked_of_the_disk_again(self):
        """The index is replaced, and from then on it cannot be read: the turn is saved, and said to be."""
        root = self.open_save()
        session, lock = self.playing(FIND_RELIC, TIDE)
        game = SaveGame(root)
        game.start(session)
        self.assertEqual(session.act("翻找木箱。").status, "committed")
        write, read, replaced = SaveRoot.write_atomic, SaveRoot.read_bytes, []

        def writing(root_, rel, data):
            write(root_, rel, data)
            if rel == "index.json":
                replaced.append(rel)

        def reading(root_, rel, **kw):
            if replaced and rel == "index.json":
                raise DOWN
            return read(root_, rel, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", writing), mock.patch.object(SaveRoot, "read_bytes", reading):
            game.write(session, lock)
        self.assertEqual((game.unknown, session.halted, read_save(self.base / "save")["zones"]["zone-a"]["turn"]), (False, None, 1))
        self.assertEqual(session.act("看看四周。").status, "committed")
        game.write(session, lock)

    def test_a_save_something_else_put_there_is_not_written_over(self):
        root = self.open_save()
        session, lock = self.playing(FIND_RELIC, TIDE)
        game = SaveGame(root)
        game.start(session)
        session.act("翻找木箱。")
        game.write(session, lock)
        path = self.base / "save" / "index.json"
        for change in (lambda: path.write_text(json.dumps(json.loads(path.read_text("utf-8"))), "utf-8"), path.unlink):
            with self.subTest(change):
                change()
                held = save_files(self.base / "save")
                with self.assertRaisesRegex(SaveError, "not the one this session goes on from" if path.exists() else "it is not there"):
                    game.write(session, lock)
                self.assertEqual(save_files(self.base / "save"), held)


class ZoneNotReadTests(TwoZoneCase):
    """What a zone of the save that cannot be read could have said is not lost, and not taken for granted."""

    def spoiled(self, *, older_lock: bool = False):
        self.share_nothing()
        root = self.open_save()
        zone, lock = self.load("zone-a")
        session = self.session(zone, FIND_RELIC)
        session.act("翻找木箱。")
        first_write(SaveGame(root), session, lock)
        save = self.base / "save"
        index = json.loads((save / "index.json").read_text("utf-8"))
        path = save / index["zones"]["zone-a"]["file"]
        if older_lock:                                                 # as a version before the zones kept the manifest wrote it
            entry = json.loads(path.read_text("utf-8"))
            entry["pack"]["files"].pop("world-pack.yaml")
            path.write_text(json.dumps(entry, ensure_ascii=False), "utf-8")
            index["zones"]["zone-a"]["sha256"] = "sha256:" + shared_mod._sha256(path.read_bytes())
            (save / "index.json").write_text(json.dumps(index), "utf-8")
        return root, path

    def hidden(self, path: Path):
        real = SaveRoot.read_bytes

        def read(root, rel, **kw):
            if rel.endswith(path.name):
                raise DOWN
            return real(root, rel, **kw)
        return mock.patch.object(SaveRoot, "read_bytes", read)

    def test_another_world_is_not_written_beside_it(self):
        root, path = self.spoiled()
        for file in [self.pack / "world-pack.yaml", *self.pack.rglob("environment.yaml"), *self.pack.rglob("README.md")]:
            text = file.read_text("utf-8")
            file.write_text(re.sub(r'(world_id: ")[^"]*', r"\1another-world", text), "utf-8")
        zone, lock = self.load("zone-b")
        held = save_files(self.base / "save")
        with self.hidden(path):
            for ask in (lambda s: SaveGame(root).resume(s, lock, accept_pack_change=True), lambda s: SaveGame(root).write(s, lock),
                        SaveGame(root).start):
                with self.assertRaisesRegex(SaveError, "not known|cannot be read|has no save|already there"):
                    ask(self.session(zone, TIDE))
        self.assertEqual(save_files(self.base / "save"), held)

    def test_another_manifest_is_not_accepted_in_its_place(self):
        root, path = self.spoiled(older_lock=True)
        zone, lock = self.load("zone-b")
        with self.hidden(path):                                        # the manifest it was written with: played as ever
            session, game = self.session(zone, TIDE), SaveGame(root)
            self.assertEqual(len(game.resume(session, lock)), 1)
            session.act("看看潮時石。")
            game.write(session, lock)
        self.edit(self.pack / "world-pack.yaml", ("version:", "# another\nversion:")) if "version:" in \
            (self.pack / "world-pack.yaml").read_text("utf-8") else (self.pack / "world-pack.yaml").open("a").write("\n# another\n")
        zone, lock = self.load("zone-b")
        with self.hidden(path), self.assertRaisesRegex(SaveError, "another is not accepted"):
            SaveGame(root).resume(self.session(zone, TIDE), lock, accept_pack_change=True)
        zone_a, lock_a = self.load("zone-a")                           # and zone-a, read again, is still asked
        with self.assertRaisesRegex(SaveError, "changed since this save"):
            SaveGame(root).resume(self.session(zone_a, TIDE), lock_a)

    def test_the_zone_to_go_on_in_is_found_whatever_became_of_another(self):
        from theseed.cli import runtime
        root, path = self.spoiled()
        zone, lock = self.load("zone-b")
        session, game = self.session(zone, TIDE), SaveGame(root)
        game.resume(session, lock)
        session.act("看看潮時石。")
        game.write(session, lock)
        root.close()
        path = self.base / "save" / json.loads((self.base / "save" / "index.json").read_text("utf-8"))["zones"]["zone-a"]["file"]
        path.write_text("{", "utf-8")
        self.assertEqual(runtime.saved_place(self.base / "save"), ("zone-b", "world-pack.yaml"))


# --------------------------------------------------------------------------- one world to a save


class WorldLeaseTests(QuickLocks):
    def over(self, root, **kw):
        save = SharedSave(root)
        data = save.read_world()
        return save, SharedWorld(self.zones, save=save, world_id=data["world_id"], pack_lock=data["pack"], **kw)

    def test_a_save_that_is_closed_closes_the_world_it_was_open_in(self):
        self.make_world(memory=False).close()
        with SaveRoot.open(self.save_dir) as root:
            save, first = self.over(root)
            save.close()
            before = files_of(self.save_dir)
            data = save.read_world()
            second = SharedWorld(self.zones, save=save, world_id=data["world_id"], pack_lock=data["pack"])
            for change in (lambda: first.advance_clock(5), lambda: first.add_player("cora", "柯拉", "zone-a"), lambda: first.save.write_world(data)):
                with self.assertRaises((WorldNeedsReopen, LeaseEnded)):
                    change()
            self.assertEqual(files_of(self.save_dir), before)
            second.advance_clock(5)
            first.close()
            second.advance_clock(5)                                              # not closed by the one before
            self.assertEqual(self.ledger("world.json")["minute"], 10)

    def test_of_two_worlds_that_ask_at_once_one_gets_it(self):
        self.make_world(memory=False).close()
        with SaveRoot.open(self.save_dir) as root:
            save, got, refused, start = SharedSave(root), [], [], threading.Barrier(8)
            data = save.read_world()

            def ask():
                start.wait(10)
                try:
                    got.append(SharedWorld(self.zones, save=save, world_id=data["world_id"], pack_lock=data["pack"]))
                except SaveError as failure:
                    refused.append(str(failure))
            for thread in [in_thread(ask) for _ in range(8)]:
                thread.join(20)
            self.assertEqual((len(got), len(refused)), (1, 7), refused)

    def test_a_world_that_could_not_be_made_leaves_the_save_free(self):
        made(self).close()
        (self.save_dir / "memory").mkdir(exist_ok=True)
        (self.save_dir / stores_mod.RETURN).write_text("{", "utf-8")
        with SaveRoot.open(self.save_dir) as root:
            save = SharedSave(root)
            data = save.read_world()
            with self.assertRaises(SaveError):
                SharedWorld(self.zones, save=save, world_id=data["world_id"], pack_lock=data["pack"])
            (self.save_dir / stores_mod.RETURN).unlink()
            SharedWorld(self.zones, save=save, world_id=data["world_id"], pack_lock=data["pack"]).advance_clock(5)

    def test_a_world_is_not_closed_before_the_npcs_know_of_its_last_turn(self):
        """What the host's own store of the world held goes on in that of the one opened after it. alice's turn is saved and being told when the world is
        closed: what she said is there when her deletion begins, and gone when it ends."""
        store = InMemoryStore()
        w = made(self, memory=store)
        begun, go, real = threading.Event(), threading.Event(), store.record

        def record(what):
            begun.set()
            go.wait(10)
            return real(what)
        store.record = record
        turn = in_thread(lambda: w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())))
        begun.wait(10)
        opened = []

        def move_on():
            w.close()
            after = another(store)
            again = SharedWorld.open(self.zones, self.save_dir, memory=after, npc_tiers=TIERS)
            self.addCleanup(again.close)
            opened.extend((again.forget_player_memory("alice"), after))
        moving = in_thread(move_on)
        moving.join(0.3)
        self.assertTrue(moving.is_alive())
        go.set()
        turn.join(10), moving.join(10)
        self.assertGreater(opened[0], 0)
        self.assertEqual([e for e in opened[1].events(NPC) if e.audience == "player:alice"], [])

    def test_what_was_remembered_goes_on_in_the_next_worlds_own_memory(self):
        first = made(self, memory=InMemoryStore())
        self.assertEqual(first.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        first.close()
        second = SharedWorld.open(self.zones, self.save_dir, memory=another(object.__getattribute__(first.memory, "_store")), npc_tiers=TIERS)
        self.addCleanup(second.close)
        self.assertEqual(second.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
        self.assertEqual({e.turn for e in second.memory.events(NPC)}, {1, 2})

    def test_a_closed_world_deletes_nothing_and_does_not_say_that_it_did(self):
        w = made(self)
        self.assertEqual(w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())).status, "committed")
        w.close()
        for kind, memory in (("none", False), ("the save's", None), ("the host's", InMemoryStore())):
            with self.subTest(kind):
                old = SharedWorld.open(self.zones, self.save_dir, memory=memory, npc_tiers=TIERS)
                old.close()
                memory = another(memory) if memory else memory
                new = SharedWorld.open(self.zones, self.save_dir, memory=memory, npc_tiers=TIERS)
                self.addCleanup(new.close)
                self.assertEqual(new.act("alice", f"我又對老船家說：{SECRET}。", script(*talk())).status, "committed")
                held = files_of(self.save_dir), memory.events(NPC) if memory else None
                for ask in (lambda: old.forget_player_memory("alice"), lambda: old.forget_player_memory("nobody"), lambda: old.expire_memory_backups(1e12)):
                    with self.assertRaises(WorldNeedsReopen):
                        ask()
                self.assertEqual((files_of(self.save_dir), memory.events(NPC) if memory else None), held)
                new.close()

    def test_a_world_is_not_played_with_a_memory_it_can_only_read(self):
        made(self).close()
        with SaveRoot.open(self.save_dir) as root, SqliteStore(root, read_only=True) as store:
            for make in (lambda: SharedWorld.open(self.zones, self.save_dir, memory=store), lambda: SharedWorld(self.zones, memory=store),
                         lambda: SharedWorld.create(self.zones, self.base / "new", memory=store)):
                with self.assertRaisesRegex(SharedWorldError, "read only"):
                    make()
        self.assertFalse((self.base / "new").exists())


class OwedByTheHostTests(QuickLocks):
    def test_what_the_file_says_is_owed_is_owed_though_nobody_saw_it_written(self):
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        write, read, replaced, records = SaveRoot.write_atomic, SaveRoot.read_bytes, [], mock.Mock()

        def writing(root, rel, data):
            write(root, rel, data)
            if rel == "players/alice.json":
                replaced.append(rel)
                raise DOWN

        def reading(root, rel, **kw):
            if replaced and rel == "players/alice.json":
                raise DOWN
            return read(root, rel, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", writing), mock.patch.object(SaveRoot, "read_bytes", reading), \
                self.assertRaises(PlayerFileUnknown):
            w.remove_player("alice", records=records)
        self.assertIs(self.ledger("players/alice.json")["host_owes"], True)
        with self.assertRaises(PlayerRemoving):
            w.remove_player("alice")
        self.assertIn("alice", self.ledger("world.json")["commits"])
        records.assert_not_called()
        w.remove_player("alice", records=records)
        records.assert_called_once_with("alice")
        self.assertNotIn("alice", self.ledger("world.json")["commits"])


class PackChangeTests(FlagsThePackNoLongerDeclaresTests):
    """(its helpers; its own tests are run where they are)"""

    def test_a_world_of_another_moment_is_no_answer_to_a_change_that_stopped(self):
        """alice's file is written over, bob's is not, and world.json is put back to the turn before bob's: nothing says whether the
        change was taken. Her flag is in one place alone, and stays there."""
        self.played(("alice", LIT), ("alice", PLAIN))
        w = self.open_with((self.zones, self.lock))
        w.enter("bob", "zone-a")
        w.close()
        earlier = (self.save_dir / "world.json").read_bytes()
        w = self.open_with((self.zones, self.lock))
        self.assertEqual(w.act("bob", "我也點一盞。", script(*LIT)).status, "committed")
        w.close()
        now, pack = (self.save_dir / "world.json").read_bytes(), self.without_bell_and_lantern()
        real, calls = SaveRoot.write_atomic, []

        def write(root, rel, data):
            calls.append(rel)
            if len(calls) > 4:
                raise FULL
            return real(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", write), self.assertRaises(OSError):
            self.open_with(pack)
        (self.save_dir / "world.json").write_bytes(earlier)
        held = {name: data for name, data in files_of(self.save_dir).items() if name != ".lock"}
        for asked, accept in (((self.zones, self.lock), False), (pack, True)):
            with self.assertRaisesRegex(SaveError, "neither the one a pack change that stopped began from"):
                self.open_with(asked, accept=accept)
        self.assertEqual({name: data for name, data in files_of(self.save_dir).items() if name != ".lock"}, held)
        (self.save_dir / "world.json").write_bytes(now)                          # the right one: everybody has all they had
        w = self.open_with((self.zones, self.lock), accept=False)
        self.assertEqual([w.players[p].personal_flags["zone-a"] for p in ("alice", "bob")], [{"lantern_lit"}] * 2)

    def stuck(self):
        real = SaveRoot.remove

        def remove(root, rel):
            if rel.startswith(shared_mod.CHANGE_DIR):
                raise PermissionError(13, "Permission denied")
            return real(root, rel)
        return mock.patch.object(SaveRoot, "remove", remove)

    def test_copies_that_could_not_be_removed_stop_no_later_start(self):
        """The change stopped before its record was written, or was taken, and what it kept cannot be removed for a while; the world
        is played on with, and opened again."""
        for stopped in (True, False):
            with self.subTest(stopped=stopped):
                self.setUp()
                self.two_with_lanterns()
                pack, real = self.without_bell_and_lantern(), SaveRoot.write_atomic

                def write(root, rel, data):
                    if stopped and rel.endswith(shared_mod.CHANGE_RECORD):
                        raise FULL
                    return real(root, rel, data)
                with self.stuck():
                    with mock.patch.object(SaveRoot, "write_atomic", write):
                        if stopped:
                            with self.assertRaises(OSError):
                                self.open_with(pack)
                        else:
                            self.open_with(pack).close()
                    mine = (self.zones, self.lock) if stopped else pack
                    for _ in range(2):
                        w = self.open_with(mine, accept=False)
                        self.assertEqual(w.act("alice", f"我走第 {w.layer.turn} 段路。", script(*talk())).status, "committed")
                        w.close()
                w = self.open_with(mine, accept=False)
                self.assertEqual((w.notes, w.players["alice"].turns), ([], 4))
                self.assertFalse(list((self.save_dir / shared_mod.CHANGE_DIR).iterdir()))
                w.close()

    def test_what_can_neither_go_nor_be_said_to_be_over_opens_no_world(self):
        self.two_with_lanterns()
        pack, real = self.without_bell_and_lantern(), SaveRoot.write_atomic

        def write(root, rel, data):
            if rel == "world.json":
                self.fail_record = True
            if rel.endswith(shared_mod.CHANGE_RECORD) and getattr(self, "fail_record", False):
                raise FULL
            return real(root, rel, data)
        with self.stuck(), mock.patch.object(SaveRoot, "write_atomic", write), self.assertRaisesRegex(SaveError, "can neither be removed"):
            self.open_with(pack)
        w = self.open_with(pack, accept=False)                                    # it was taken, and is known to be
        self.assertEqual([w.players[p].personal_flags.get("zone-a", set()) for p in ("alice", "bob")], [set(), set()])


for _name in [name for name in dir(FlagsThePackNoLongerDeclaresTests) if name.startswith("test_")]:
    setattr(PackChangeTests, _name, None)


# --------------------------------------------------------------------------- the memory of a save


class MemoryOwedTests(StoreCase):
    def test_a_deletion_that_could_not_strike_out_a_return_costs_no_later_memory(self):
        """alice's memory waits to be brought back to turn 1; it is deleted, and the note of the return cannot be taken away. What
        she says in turn 3 is not of that return: nothing is recorded before the note is gone."""
        def make():
            return self.stores()[1][1]()
        store = make()
        store.record(event("told", SECRET, audience="player:alice", kind="utterance", turn=2))
        real_write, real_remove = SaveRoot.write_atomic, SaveRoot.remove
        with mock.patch.object(SaveRoot, "write_atomic", lambda root, rel, data: real_write(root, rel, data) if "players/alice/" not in rel
                               else (_ for _ in ()).throw(FULL)), self.assertRaises(MemoryRuleError):
            store.discard_after(1)

        def stuck(root, rel):
            if rel == stores_mod.RETURN:
                raise PermissionError(13, "Permission denied")
            return real_remove(root, rel)
        new = event("told", "玩家說：「我回來了」", audience="player:alice", kind="utterance", turn=3)
        with mock.patch.object(SaveRoot, "remove", stuck):
            with self.assertRaises(MemoryRuleError):
                store.forget_audience("player:alice")
            with self.assertRaises(ReturnNotKept):
                store.record(new)
        store.record(new)
        self.assertEqual([e.text for e in make().events(NPC)], [new.text])

    def test_what_one_group_settled_is_not_owed_again_by_what_another_did_meanwhile(self):
        """alice's and bob's memories wait for a return, and are brought back side by side: the note of what is owed is being written for
        the one while the other is done, and tells something new at once. No later use of either takes that away."""
        players = ("alice", "bob")
        for kind, make in self.stores():
            with self.subTest(kind):
                self.setUp()
                store = dict(self.stores())[kind]()
                for player in players:
                    store.record(event("told", SECRET, audience=f"player:{player}", kind="utterance", turn=2))
                with mock.patch.object(type(store), "_replace", side_effect=FULL), self.assertRaises(MemoryRuleError):
                    store.discard_after(1)
                real, slow = store._keep_return, threading.Barrier(2)

                def keep(owed):
                    try:
                        slow.wait(0.2)                       # both at once, if they can be
                    except threading.BrokenBarrierError:
                        pass
                    return real(owed)
                with mock.patch.object(store, "_keep_return", keep):
                    turns = [in_thread(lambda player=player: store.record(event("told", f"玩家說：「我是{player}」", audience=f"player:{player}",
                                                                                kind="utterance", turn=3))) for player in players]
                    for thread in turns:
                        thread.join(10)
                self.assertEqual((store._owed.behind, sorted(e.turn for e in store.events(NPC))), ({}, [3, 3]))

    def test_what_cannot_be_seen_is_not_taken_for_what_is_not_there(self):
        """The players' groups cannot be looked at when the memory is brought back: it is owed. A change that was made cannot be
        looked at when the next is: the next is not made on top of what was forgotten."""
        store = self.stores()[1][1]()
        old = store.record(event("told", SECRET, audience="player:alice", kind="utterance", turn=2))
        with unseen(f"memory/{NPC}/players"), self.assertRaises(MemoryRuleError):
            store.discard_after(1)
        self.assertTrue((self.save_dir / stores_mod.RETURN).is_file())
        later = self.stores()[1][1]()
        self.assertEqual(later.events(NPC), [])
        kept = later.record(event("told", "玩家說：「早」", audience="player:alice", kind="utterance", turn=1))
        gone = later.record(event("told", SECRET, audience="player:alice", kind="utterance", turn=1))
        real = SaveRoot.write_atomic

        def write(root, rel, data):
            if rel.endswith("alice/events.jsonl"):
                raise FULL
            return real(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", write):
            self.assertEqual(later.forget(NPC, event_ids=[gone.id]), 1)
        self.assertEqual([e.id for e in later.events(NPC)], [kept.id])
        with unseen(f"memory/{NPC}/players/alice/{stores_mod.CHANGE}"), self.assertRaises(OSError):
            later.record(event("told", "玩家說：「晚」", audience="player:alice", kind="utterance", turn=1))
        self.assertEqual([e.id for e in self.stores()[1][1]().events(NPC)], [kept.id])
        self.assertNotEqual(old.id, kept.id)


class ImportedMemoryTests(QuickLocks):
    def test_an_import_takes_what_the_save_remembers_not_what_lies_there(self):
        """Something was forgotten, and the change made though not all written; and a turn was taken back, but for the memory of it,
        which waits: neither is known to the world the save is taken into."""
        for how in ("forgotten", "taken back"):
            with self.subTest(how):
                self.setUp()
                legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
                real = SaveRoot.write_atomic

                def write(root, rel, data):
                    if rel.endswith(f"{NPC}/events.jsonl") or how != "forgotten" and f"memory/{NPC}/" in rel:
                        raise FULL
                    return real(root, rel, data)
                with SqliteStore(legacy, policy=TierPolicy({NPC: "COMPANION"})) as store:
                    said = store.record(event("told", f"玩家說：「{SECRET}」", audience=None, kind="utterance", turn=1 if how == "forgotten" else 2))
                    before = len(store.events(NPC))
                    with mock.patch.object(SaveRoot, "write_atomic", write):
                        if how == "forgotten":
                            store.forget(NPC, event_ids=[said.id])
                        else:
                            with self.assertRaises(MemoryRuleError):
                                store.discard_after(1)
                self.assertIn(SECRET, (legacy / "memory" / NPC / "events.jsonl").read_text("utf-8"))
                source = files_of(legacy)
                w = SharedWorld.import_save(self.zones, legacy, self.base / f"into-{how}", player_id="alice", name="阿石", pack_lock=self.lock)
                self.addCleanup(w.close)
                events = w.memory.events(NPC)
                self.assertEqual((len(events) < before, [e for e in events if SECRET in e.text]), (True, []))
                self.assertEqual(files_of(legacy), source)


class RecalledTests(StoreCase):
    def test_a_decision_is_asked_of_the_players_own_memories_first(self):
        """Nine things the world remembers, and one of alice's that says less of the moment: it is among those asked of, and kept."""
        for kind, make in self.stores():
            with self.subTest(kind):
                store = make()
                own = store.record(event("told", "玩家說：「燈港」" + "，我慢慢講了很多別的事" * 6, audience="player:alice", kind="utterance", turn=1, importance=3))
                for turn in range(2, 11):
                    store.record(event(text=f"燈港 燈港 第 {turn} 夜。", kind="scene", turn=turn, minute=turn))
                asked = []

                class Yes(FakeDecision):
                    def evaluate(self, state, questions):
                        asked.append(state)
                        return {"status": "selected", "answers": {key: {"yes": True} for key in questions}}
                query = dict(now_minute=11, audience="player:alice")
                plain = store.recall(NPC, RecallQuery("燈港", **query))
                decided = store.recall(NPC, RecallQuery("燈港", decision=Yes([]), **query))
                self.assertEqual(len(asked), 1)
                for found in (plain, decided):
                    self.assertIn(own.id, [r.event.id for r in found])

    def test_what_one_of_them_said_is_no_echo_of_the_other(self):
        """Each NPC's own words are kept as `我說`: the second who says the very same thing confesses it too."""
        words = "我才是放火燒了糧倉的人。"
        card(self.pack / "zones" / "zone-a", "npc-mate", "小夥計")
        self.zones, self.lock = zones_of_pack(self.pack)
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, npc_tiers={**TIERS, "npc-mate": "COMPANION"})
        self.addCleanup(w.close)
        w.add_player("alice", "阿石", "zone-a")
        for stage, said, told in ((["老船家"], [("老船家", words)], "老船家低下頭，手裡的繩子停住了。"),
                                  (["老船家", "小夥計"], [("小夥計", words)], "小夥計往前站了一步，燈影在他臉上晃。")):
            result = w.act("alice", "我問是誰燒了糧倉。", script(plan("說出糧倉的事", stage, []), scene(told, stage, said)))
            self.assertEqual(result.status, "committed")
        for npc in (NPC, "npc-mate"):
            w.memory.consolidate(npc, now_minute=2000)
            said = [e.text for e in w.memory.events(npc, audience="player:alice") if e.kind == "said" and not e.recalled]
            self.assertEqual(said, [f"我說：「{words}」"], npc)

    def test_two_who_are_called_the_same_are_two(self):
        """A guard of each zone, both called 守衛, tells the boatman, who goes with alice, the very same thing: he heard it twice."""
        words = "昨晚是我放走了那艘船。"
        for zone, npc in (("zone-a", "npc-guard-a"), ("zone-b", "npc-guard-b")):
            card(self.pack / "zones" / zone, npc, "守衛")
        card(self.pack / "zones" / "zone-b", NPC, "老船家")
        self.zones, self.lock = zones_of_pack(self.pack)
        for recalled in (True, False):                                           # as an echo, and when the day ends
            with self.subTest(recalled=recalled):
                w = SharedWorld.create(self.zones, pack_lock=self.lock, npc_tiers=TIERS, memory=InMemoryStore(policy=TierPolicy(dict(TIERS))))
                self.addCleanup(w.close)
                w.add_player("alice", "阿石", "zone-a")
                asked = "我問守衛昨晚的船是誰放走的。" if recalled else "我點點頭。"
                for zone, told in (("zone-a", "守衛低下頭，手裡的燈籠晃了一下。"), ("zone-b", "另一個守衛往前站了一步，燈影在他臉上晃。")):
                    if zone == "zone-b":
                        w.enter("alice", zone)
                    result = w.act("alice", asked, script(plan("說出船的事", ["老船家", "守衛"], []), scene(told, ["老船家", "守衛"], [("守衛", words)])))
                    self.assertEqual(result.status, "committed")
                w.memory.consolidate(NPC, now_minute=2000)
                heard = [e.actors[0] for e in w.memory.events(NPC, audience="player:alice") if words in e.text and e.kind == "utterance"]
                self.assertEqual(sorted(heard), ["npc-guard-a", "npc-guard-b"])

    def test_who_is_asked_and_who_is_to_be_saved_are_two_orders(self):
        """The pause says which: neither is taken for the other as it is recorded, nor when the day ends."""
        lines = ("天亮前一定要救他，父親！", "天亮前一定要救他父親！")
        w = made(self)
        for line in lines:
            self.assertEqual(w.act("alice", line, script(*talk())).status, "committed")
        w.memory.consolidate(NPC, now_minute=2000)
        told = [e.text for e in w.memory.events(NPC, audience="player:alice") if e.kind == "utterance" and not e.recalled]
        self.assertEqual(told, [f"玩家說：「{line}」" for line in lines])

    def test_a_warning_by_a_sign_is_remembered_beside_the_order(self):
        """The whole way, through the turns that tell it, the recall and the end of the day: the second was taken for an echo of the
        first, and the NPC remembered the order alone."""
        order = "老船家，今晚十二點打開城門！"
        for second in (order + "⛔", order + "這句話千萬別當真。", "千萬別聽人說：" + order, order.replace("！", "？")):
            with self.subTest(second):
                self.setUp()
                w = made(self)
                for said in (order, second):
                    self.assertEqual(w.act("alice", said, script(*talk())).status, "committed")
                w.memory.consolidate(NPC, now_minute=2000)
                told = [e.text for e in w.memory.events(NPC, audience="player:alice") if e.kind == "utterance" and not e.recalled]
                self.assertEqual(told, [f"玩家說：「{said}」" for said in (order, second)])
                w.close()


if __name__ == "__main__":
    unittest.main()
