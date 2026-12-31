"""Who may do what with a save, and when: every line of the tables of INVARIANTS.md ("Who may change a save, and when"), and what
two of them that meet leave behind."""

from __future__ import annotations

import contextlib
import errno
import itertools
import gc
import json
import os
import sys
import threading
import unittest
import weakref
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for source in sorted((HERE.parent).glob("*/src")):
    sys.path.insert(0, str(source))
sys.path.insert(0, str(HERE))

from save_files import another, read_save, save_files  # noqa: E402
from test_memory_review import NPC, SECRET, TIERS, made, talk  # noqa: E402
from test_save_v2 import FIND_RELIC, TwoZoneCase, add_npc, plan, scene  # noqa: E402
from test_shared_world import LIT, PLAIN, script  # noqa: E402
import test_world_review as world_tests  # noqa: E402
from test_world_review import QuickLocks, files_of  # noqa: E402

from theseed.fs import Lease, SaveRoot  # noqa: E402
from theseed.fs import saves as saves_mod  # noqa: E402
from theseed.fs.lease import LeaseEnded  # noqa: E402
from theseed.llm import FakeEmbedding  # noqa: E402
from theseed.memory import READS, WRITES, InMemoryStore, LeasedMemory, is_anothers, MemoryEvent, MemoryRuleError, RecallQuery, SqliteStore, TierPolicy  # noqa: E402
from theseed.memory import stores as stores_mod  # noqa: E402
from theseed.session import save as save_mod  # noqa: E402
from theseed.session.engine import Session, SessionHalted  # noqa: E402
from theseed.session.save import SaveError, SaveGame  # noqa: E402
from theseed.session.shared import SharedSave, SharedWorld, SharedWorldError, WorldNeedsReopen  # noqa: E402
from theseed.world import zones_of_pack  # noqa: E402

FULL = OSError(errno.ENOSPC, "No space left on device")
COMPANION = {NPC: "COMPANION"}


#: what the turns of these tests show, one after another: a scene told twice is refused
SCENES = itertools.cycle(("海風掠過堤面，浪頭在遠處碎成白線。", "石階上積著昨夜的雨水，倒映出灰色的天。", "幾隻水鳥繞著桅杆打轉，叫聲又尖又短。",
                          "漁網晾在木架上，腥味混著桐油的氣味。", "港邊的繩索被拉得吱嘎作響，船身輕輕碰著樁子。", "雲層裂開一道縫，陽光落在潮濕的木板上。",
                          "遠處有人敲著鐵鎚，節奏慢得像在數拍子。"))


def look() -> list:
    """The replies of a turn in which nothing happens."""
    return [plan("四處看看", [], []), scene(next(SCENES), [])]


def say(line: str) -> list:
    """The replies of a turn in which the boatman says `line`."""
    return [plan("和老船家說話", ["老船家"], []), scene(next(SCENES), ["老船家"], [("老船家", line)])]


def in_thread(run):
    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    return thread


class SaveCase(TwoZoneCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(save_mod, "LOCK_WAIT", 0.05))
        add_npc(self.zone_a_dir, NPC, "老船家", [])
        self.save = self.base / "save"

    def opened(self, name: str = "save") -> SaveRoot:
        root = SaveRoot.open(self.base / name, create=True)
        self.addCleanup(root.close)
        return root

    def store(self, kind: str | None, root: SaveRoot):
        if kind is None:
            return None
        store = InMemoryStore(policy=TierPolicy(dict(COMPANION))) if kind == "memory" else \
            SqliteStore(root, policy=TierPolicy(dict(COMPANION)), read_only=kind == "read only")
        if kind != "memory":
            self.addCleanup(store.close)
        return store

    def new(self, *turns, memory=None, zone="zone-a"):
        loaded, lock = self.load(zone)
        return self.session(loaded, [reply for turn in turns for reply in turn], memory=memory), lock

    def committed(self, root: SaveRoot, *turns, kind="sqlite"):
        """A save with one turn in it, that nobody holds: (its session, its lock)."""
        session, lock = self.new(*(turns or (say("潮水不會等人。"),)), memory=self.store(kind, root))
        game = SaveGame(root)
        game.start(session)
        self.assertEqual(session.act("我和老船家說話。").status, "committed")
        game.write(session, lock)
        return session, lock

    def said(self, base=None) -> list[str]:
        """What the boatman's ledger on disk holds of what was said to him."""
        path = (base or self.save) / "memory" / NPC / "events.jsonl"
        lines = path.read_text("utf-8").splitlines() if path.exists() else []
        return [entry["text"] for entry in map(json.loads, lines) if entry.get("origin") == "told"]


# --------------------------------------------------------------------------- the tables


class StandingTests(SaveCase):
    """The first table: where a session stands, by what it came there, and what it may do."""

    #: standing: (its memory, may it play, may its memory change, what a write says or None)
    MAY = {
        ("free", None): (True, None), ("free", "memory"): (True, "has no save"),
        ("unopened", "sqlite"): (False, "has no save"),
        ("playing", None): (True, None), ("playing", "memory"): (True, None), ("playing", "sqlite"): (True, None),
        ("closed", None): (True, None), ("closed", "memory"): (True, None), ("closed", "sqlite"): (False, None),
        ("over", None): (False, "taken this save over"), ("over", "memory"): (False, "taken this save over"),
        ("over", "sqlite"): (False, "taken this save over"),
        ("shown", None): (False, "resumed to be shown"), ("shown", "read only"): (False, "resumed to be shown"),
    }

    def standing(self, standing: str, kind: str | None):
        """(a session that stands so, its lock, a root of its save's directory that is open)"""
        root = self.opened()
        replies = [reply for _ in range(4) for reply in say("潮水不會等人。")]
        if standing in ("free", "unopened"):
            session, lock = self.new(replies, memory=self.store(kind, root))
            return session, lock, root
        if standing == "shown":
            self.committed(root, kind=None if kind is None else "sqlite")
            session, lock = self.new(replies, memory=self.store(kind, root))
            SaveGame(root, lock_save=False).resume(session, lock)
            return session, lock, root
        session, lock = self.committed(root, replies, kind=kind)
        if standing == "over":
            other, _ = self.new(replies, memory=self.store(None if kind is None else kind, root))
            SaveGame(root).resume(other, lock)
        if standing == "closed":
            root.close()
            root = self.opened()
            if kind == "sqlite":                      # the store of a root that is closed is given anew with the next
                session.memory = self.store(kind, root)
        return session, lock, root

    def case(self, standing, kind):
        self.setUp()
        session, lock, root = self.standing(standing, kind)
        self.assertEqual(session.standing(), standing)
        return session, lock, root

    def test_who_plays_and_whose_memory_changes(self):
        for (standing, kind), (plays, _) in self.MAY.items():
            with self.subTest(standing, memory=kind):
                session, _lock, _root = self.case(standing, kind)
                turn, held = session.turn, files_of(self.save)
                event = MemoryEvent(NPC, 10, 9, "told", "utterance", "玩家說：「潮水要轉了。」")
                if plays:
                    self.assertIsNone(session.halted)
                    self.assertEqual((session.act("我和老船家說話。").status, session.turn), ("committed", turn + 1))
                    session.advance(5)
                    if kind:
                        self.assertIsNotNone(session.memory.record(event).id)
                    continue
                self.assertTrue(session.halted)
                for change in (lambda: session.act("我和老船家說話。"), lambda: session.advance(5),
                               *([lambda: session.memory.record(event)] if kind else [])):
                    with self.assertRaises((SessionHalted, MemoryRuleError)):
                        change()
                self.assertEqual((session.turn, files_of(self.save)), (turn, held))
                session.preview("我四處看看。")                                    # (looking is free)

    def test_who_writes(self):
        for (standing, kind), (_, refused) in self.MAY.items():
            with self.subTest(standing, memory=kind):
                session, lock, root = self.case(standing, kind)
                held = save_files(self.save)
                if standing == "free":
                    refused = "has no save"
                if refused is None:
                    SaveGame(root).write(session, lock)
                    self.assertEqual((session.standing(), read_save(self.save)["zones"]["zone-a"]["turn"]), ("playing", session.turn))
                    continue
                with self.assertRaisesRegex(SaveError, refused):
                    SaveGame(root).write(session, lock)
                self.assertEqual((save_files(self.save), session.standing()), (held, standing))

    def test_who_reopens(self):
        for (standing, kind) in self.MAY:
            with self.subTest(standing, memory=kind):
                session, _lock, root = self.case(standing, kind)
                told = list(session.history)
                if standing in ("closed", "playing"):
                    self.assertEqual(SaveGame(root).reopen(session), [])
                    self.assertEqual((session.standing(), session.history), ("playing", told))
                    self.assertEqual(session.act("我和老船家說話。").status, "committed")
                    continue
                with self.assertRaises(SaveError):
                    SaveGame(root).reopen(session)
                self.assertEqual(session.standing(), standing)

    def test_who_begins_a_save_and_with_what(self):
        """In a directory that holds none, a session that never had one, as it is; one that has a save has it for good."""
        for (standing, kind) in self.MAY:
            with self.subTest(standing, memory=kind):
                session, lock, _root = self.case(standing, kind)
                if standing in ("free", "playing", "closed") and kind != "sqlite":
                    session.act("我和老船家說話。")
                turn, elsewhere = session.turn, self.opened("two")
                if standing not in ("free", "unopened"):
                    with self.assertRaisesRegex(SaveError, "only to be shown" if standing == "shown" else "one save as long as it lasts"):
                        SaveGame(elsewhere).start(session)
                    self.assertEqual((session.standing(), save_files(self.base / "two")), (standing, {}))
                    with self.assertRaises(SaveError):                         # nor a second time where it is
                        SaveGame(_root).start(session)
                    self.assertEqual(session.standing(), standing)
                    continue
                game = SaveGame(elsewhere if standing == "free" else _root)
                game.start(session)
                self.assertEqual((session.standing(), session.turn), ("playing", turn))
                self.assertEqual(session.act("我和老船家說話。").status, "committed")
                game.write(session, lock)

    def test_who_resumes_what_is_there(self):
        for (standing, kind) in self.MAY:
            with self.subTest(standing, memory=kind):
                session, lock, root = self.case(standing, kind)
                if standing in ("free", "unopened"):
                    self.committed(root, kind=None)
                if kind == "read only":
                    with self.assertRaisesRegex(SaveError, "read only"):
                        SaveGame(root).resume(session, lock)
                    self.assertEqual(session.standing(), "shown")
                    continue
                SaveGame(root).resume(session, lock)
                self.assertEqual((session.standing(), session.turn, session.history), ("playing", 1, []))
                self.assertEqual(session.act("我和老船家說話。").status, "committed")
                SaveGame(root).write(session, lock)

    def test_a_memory_is_not_changed_for_another_while_a_save_is_played(self):
        session, _lock, _root = self.case("playing", "memory")
        with self.assertRaisesRegex(RuntimeError, "before its save"):
            session.memory = InMemoryStore()

    def test_a_store_that_does_not_say_is_taken_for_one_that_stays(self):
        class Kept(InMemoryStore):
            durable = None

            def __getattribute__(self, name):
                if name == "durable":
                    raise AttributeError(name)
                return super().__getattribute__(name)
        session, _ = self.new(look(), memory=Kept())
        self.assertEqual((session.standing(), session.keeps), ("unopened", True))


class DirectoryTests(SaveCase):
    """The second table: what a directory lets be done."""

    def test_an_empty_one_is_begun_and_not_resumed(self):
        root = self.opened()
        session, lock = self.new(look())
        with self.assertRaises(SaveError):
            SaveGame(root).resume(session, lock)
        self.assertEqual(session.standing(), "free")
        SaveGame(root).start(session)

    def test_one_that_holds_a_save_is_entered_by_a_resume_alone_whatever_the_zone(self):
        """A new zone counts too: what the other zones hold, their flags and the minutes played, is this session's from its start."""
        root = self.opened()
        first, lock = self.new(FIND_RELIC, say("留到明天。"), memory=self.store("sqlite", root))
        game = SaveGame(root)
        game.start(first)
        first.act("翻找木箱。")
        game.write(first, lock)
        first.act("我和老船家說話。")                                              # and this is never saved
        root.close()
        root = self.opened()
        held = files_of(self.save)
        other, lock_b = self.new(look(), look(), zone="zone-b")
        self.assertEqual(other.act("看看潮時石。").status, "committed")
        for ask in (lambda: SaveGame(root).write(other, lock_b), lambda: SaveGame(root).start(other), lambda: SaveGame(root).reopen(other)):
            with self.assertRaises(SaveError):
                ask()
            self.assertEqual(files_of(self.save), held)
        SaveGame(root).resume(other, lock_b)
        self.assertEqual((other.turn, other.world.shared_flags, other.elapsed_minutes), (0, {"zone-a/relic_found"}, 10))
        other.act("看看潮時石。")
        SaveGame(root).write(other, lock_b)
        data = read_save(self.save)
        self.assertEqual((data["shared_flags"], data["elapsed_minutes"]), (["zone-a/relic_found"], 20))
        self.assertEqual(self.said(), [])                                       # what was never saved is not remembered now

    def test_one_another_process_has_is_nobody_elses(self):
        holder = self.opened()
        _, lock = self.committed(holder)
        root, held = self.opened(), files_of(self.save)
        session, _ = self.new(look())
        for ask in (SaveGame(root).hold, lambda: SaveGame(root).resume(session, lock), lambda: SaveGame(root).start(session)):
            with self.assertRaisesRegex(SaveError, "in use"):
                ask()
        self.assertEqual((session.standing(), files_of(self.save)), ("free", held))

    def test_whoever_is_refused_puts_nobody_out(self):
        root = self.opened()
        first, lock = self.committed(root, [*say("一"), *say("二"), *say("三")])
        stranger, lock_b = self.new(look(), zone="zone-b")
        changed = {"files": {**lock_b["files"], "world-pack.yaml": "sha256:" + "0" * 64}}
        with self.assertRaises(SaveError):                                       # nor does what was refused keep the save for itself
            SaveGame(root).start(stranger)
        for ask in (SaveGame(root).hold, lambda: SaveGame(root).start(stranger), lambda: SaveGame(root).write(stranger, lock_b),
                    lambda: SaveGame(root).reopen(stranger), lambda: SaveGame(root).resume(stranger, changed)):
            with self.assertRaises(SaveError):
                ask()
            self.assertEqual((first.standing(), stranger.standing()), ("playing", "free"))
        self.assertEqual(first.act("我和老船家說話。").status, "committed")
        SaveGame(root).write(first, lock)
        root.close()
        root = self.opened()
        for ask in (lambda game: game.start(stranger), lambda game: game.resume(stranger, changed)):
            with self.assertRaises(SaveError):                                    # refused, it keeps the save for nobody
                ask(SaveGame(root))
            self.assertFalse(root.holds_lock(".lock"))
        game = SaveGame(root)
        game.hold()
        with self.assertRaises(SaveError):                                        # but what the host holds stays held
            game.resume(stranger, changed)
        self.assertTrue(root.holds_lock(".lock"))

    def test_whoever_is_refused_at_the_last_moment_puts_nobody_out_either(self):
        """What the first one does while the other asks is what the other finds; and what only then turns out to be in the way (a file
        that cannot be read, a memory that cannot be brought back, or is another's) stops the other alone."""
        root = self.opened()
        first, lock = self.new(*(say(str(n)) for n in range(4)), memory=self.store("sqlite", root))
        SaveGame(root).start(first)
        first.act("我說第一句。")
        real, waiting, go = SaveRoot.write_atomic, threading.Event(), threading.Event()

        def slow(root_, rel, data):
            if rel == "index.json":
                waiting.set()
                go.wait(0.3)
            return real(root_, rel, data)
        other, outcome = self.new(look())[0], []

        def starting():
            try:
                SaveGame(root).start(other)
            except SaveError as failure:
                outcome.append(str(failure))
        with mock.patch.object(SaveRoot, "write_atomic", slow):
            writing = in_thread(lambda: SaveGame(root).write(first, lock))
            waiting.wait(10)
            asking = in_thread(starting)
            writing.join(10), asking.join(10)
        self.assertEqual((first.standing(), other.standing(), len(outcome)), ("playing", "free", 1), outcome)
        self.assertIn("already there", outcome[0])
        first.act("我說沒有存的一句。")
        held, history = files_of(self.save), list(first.history)
        read = SaveRoot.read_bytes

        def torn(root_, rel, **kw):
            if rel.startswith("zones/"):
                raise OSError(errno.EIO, "Input/output error")
            return read(root_, rel, **kw)
        elsewhere = self.opened("elsewhere")
        theirs, _ = self.committed(elsewhere)
        for hinder in (lambda: mock.patch.object(SaveRoot, "read_bytes", torn), lambda: mock.patch.object(SaveGame, "_check_kept_memory", side_effect=SaveError("memory"))):
            with hinder(), self.assertRaises(SaveError):
                SaveGame(root).resume(other, lock)
            self.assertEqual((first.standing(), other.standing(), files_of(self.save), first.history), ("playing", "free", held, history))
        (self.save / "memory" / ".return").write_bytes(b"{")
        with self.assertRaisesRegex(SaveError, "cannot be brought back"):
            SaveGame(root).resume(other, lock)
        (self.save / "memory" / ".return").unlink()
        SaveGame(root).write(first, lock)
        self.assertEqual((first.standing(), first.turn, theirs.standing()), ("playing", 2, "playing"))

    def test_a_save_that_became_another_is_not_written_over_by_who_closed_it(self):
        root = self.opened()
        first, lock = self.committed(root, [*say("一"), *say("二")], kind=None)
        root.close()
        other_root = self.opened()
        other, _ = self.new(look())
        SaveGame(other_root).resume(other, lock)
        other.act("看看四周。")
        SaveGame(other_root).write(other, lock)
        other_root.close()
        root, held = self.opened(), save_files(self.save)
        for ask in (lambda: SaveGame(root).write(first, lock), lambda: SaveGame(root).reopen(first)):
            with self.assertRaisesRegex(SaveError, "not the one this session goes on from"):
                ask()
            self.assertEqual((save_files(self.save), root.holds_lock(".lock")), (held, False))
        self.assertEqual(first.standing(), "closed")
        SaveGame(root).resume(first, lock)
        self.assertEqual(first.turn, 2)


class SameSaveTests(SaveCase):
    """What is good for a session is what it goes on from, whichever root and slot it is in."""

    def test_a_host_that_opens_the_directory_for_each_write_goes_on(self):
        lines = ["我說第一句。", "我說第二句。", "我說第三句。"]
        session, lock = self.new(look(), look(), look())
        with SaveRoot.open(self.save, create=True) as root:
            SaveGame(root).start(session)
        for line in lines:
            self.assertEqual(session.act(line).status, "committed")
            with SaveRoot.open(self.save) as root:
                self.assertEqual(SaveGame(root).write(session, lock), [])
        self.assertEqual([m["content"] for m in session.history if m["role"] == "user"], lines)
        self.assertEqual(read_save(self.save)["zones"]["zone-a"]["turn"], 3)

    def test_with_a_memory_it_is_reopened_before_it_plays_and_the_dialogue_stays(self):
        session, lock = self.new(*(say(str(n)) for n in range(4)))
        for turn in range(1, 4):
            with SqliteStore(self.save, policy=TierPolicy(dict(COMPANION))) as store:
                if turn > 1:
                    with self.assertRaisesRegex(SaveError, "memory was closed"):          # the store of the time before
                        SaveGame(store.root).reopen(session)
                session.memory = store
                game = SaveGame(store.root)                                     # (the root as whoever holds it has it: the same)
                self.assertEqual(game.start(session) if turn == 1 else game.reopen(session), [])
                self.assertEqual(session.act(f"我說第 {turn} 句。").status, "committed")
                SaveGame(store.root).write(session, lock)
            self.assertEqual(session.standing(), "closed")
            with self.assertRaisesRegex(SessionHalted, r"closed: SaveGame\.reopen.*session\.memory = SqliteStore"):
                session.act("我再說一句。")
        self.assertEqual((session.turn, len(session.history), len(self.said())), (3, 6, 3))

    def test_what_was_played_and_not_saved_before_it_closed_is_played_and_not_remembered(self):
        """Nobody could tell it from the turn of somebody who had the save meanwhile, and never saved it."""
        root = self.opened()
        session, lock = self.committed(root, [*say("一"), *say("二"), *say("三")])
        session.act("我說沒有存的一句。")
        root.close()
        root = self.opened()
        session.memory = self.store("sqlite", root)
        notes = SaveGame(root).write(session, lock)
        self.assertIn("筆記憶已丟棄", "".join(notes))
        self.assertEqual((session.turn, read_save(self.save)["zones"]["zone-a"]["turn"], len(session.history)), (2, 2, 4))
        self.assertEqual(self.said(), ["玩家說：「我和老船家說話。」"])

    def test_a_session_is_of_one_save_and_another_is_a_sessions_of_its_own(self):
        """Another slot is another session, resumed or begun there: nothing of the first goes with it, nor is the first put out."""
        one, two = self.opened("one"), self.opened("two")
        first, lock = self.committed(one, [*look(), *look()], kind=None)
        other, _ = self.committed(two, [*look(), *look()], kind=None)
        held = save_files(self.base / "two")
        for ask in (lambda: SaveGame(two).write(first, lock), lambda: SaveGame(two).resume(first, lock), lambda: SaveGame(two).reopen(first),
                    lambda: SaveGame(self.opened("three")).start(first), lambda: SaveGame(self.opened("three")).write(first, lock)):
            with self.assertRaises(SaveError):
                ask()
            self.assertEqual((first.standing(), other.standing()), ("playing", "playing"))
        self.assertEqual((save_files(self.base / "two"), save_files(self.base / "three")), (held, {}))
        for session, root in ((first, one), (other, two)):
            self.assertEqual(session.act("看看四周。").status, "committed")
            SaveGame(root).write(session, lock)
        one.close()
        with self.assertRaisesRegex(SaveError, "one save as long as it lasts"):
            SaveGame(two).resume(first, lock)
        os.rename(self.base / "one", self.base / "moved")                        # the very save, wherever it is by now
        SaveGame(self.opened("moved")).reopen(first)
        self.assertEqual(first.standing(), "playing")

    def test_turns_played_before_there_was_a_memory_are_counted_as_the_save_counts_them(self):
        """Three turns without one, a save begun and closed before its first write: what is remembered then is of the fourth."""
        session, lock = self.new(*(say(str(n)) for n in range(6)))
        for _ in range(3):
            session.act("我說一句。")
        root = self.opened()
        session.memory = self.store("sqlite", root)
        SaveGame(root).start(session)
        root.close()
        root = self.opened()
        session.memory = self.store("sqlite", root)
        SaveGame(root).reopen(session)
        session.act("我說第四句。")
        SaveGame(root).write(session, lock)
        session.act("我說沒有存的一句。")
        self.assertEqual({e.turn for e in session.memory.events(NPC)}, {4, 5})
        root.close()
        root = self.opened()
        again, _ = self.new(look(), memory=self.store("sqlite", root))
        SaveGame(root).resume(again, lock)
        self.assertEqual((again.turn, self.said()), (4, ["玩家說：「我說第四句。」"]))

    def test_a_disk_that_is_full_for_a_while_loses_nothing(self):
        """The save cannot be taken again just now: the session is as it was, dialogue and all, and asks again later."""
        for kind in ("sqlite", None):
            with self.subTest(kind):
                self.setUp()
                root = self.opened()
                session, lock = self.committed(root, [*say("一"), *say("二"), *say("三")])
                session.act("我說沒有存的一句。")
                root.close()
                root = self.opened()
                session.memory = self.store(kind, root)
                told = list(session.history)
                for ask in (lambda: SaveGame(root).write(session, lock), lambda: SaveGame(root).reopen(session)):
                    with mock.patch.object(SaveRoot, "write_atomic", side_effect=FULL), \
                            mock.patch.object(SaveRoot, "remove", side_effect=FULL), self.assertRaises(SaveError):
                        ask()
                    self.assertEqual((session.standing(), session.turn, session.history), ("closed", 2, told))
                SaveGame(root).write(session, lock)
                self.assertEqual((session.standing(), read_save(self.save)["zones"]["zone-a"]["turn"]), ("playing", 2))
                self.assertFalse([text for text in self.said() if "沒有存" in text])

    def test_a_save_that_was_never_written_is_known_by_its_directory(self):
        session, lock = self.new(look(), look())
        root = self.opened("one")
        SaveGame(root).start(session)
        session.act("看看四周。")
        root.close()
        for ask in (lambda game: game.write(session, lock), lambda game: game.reopen(session), lambda game: game.start(session)):
            with self.assertRaises(SaveError):
                ask(SaveGame(self.opened("three")))
        self.assertEqual((save_files(self.base / "three"), session.standing()), ({}, "closed"))
        SaveGame(self.opened("one")).write(session, lock)
        self.assertEqual(read_save(self.base / "one")["zones"]["zone-a"]["turn"], 1)

    def test_the_way_the_documents_show_done_twice_is_refused_and_leaves_nothing(self):
        def once():
            store = SqliteStore(self.save, policy=TierPolicy(dict(COMPANION)))
            self.addCleanup(store.close)
            session, lock = self.new(say("潮水不會等人。"), memory=store)
            SaveGame(store.root).start(session)
            session.act("我和老船家說話。")
            SaveGame(store.root).write(session, lock)
            store.close()
        once()
        held = files_of(self.save)
        with self.assertRaisesRegex(SaveError, "already there"):
            once()
        self.assertEqual(files_of(self.save), held)

    def test_two_that_have_no_save_yet_leave_no_word_in_one_memory(self):
        root = self.opened()
        for line in ("我是甲。", "我是乙。"):
            session, _ = self.new(say("嗯。"), memory=self.store("sqlite", root))
            with self.assertRaisesRegex(SessionHalted, "SaveGame.start"):
                session.act(line)
        self.assertEqual(self.said(), [])


# --------------------------------------------------------------------------- two at once


class AtOnceTests(SaveCase):
    def test_one_lease_is_never_two_sessions(self):
        """Both resume by the one SaveGame that holds the save; whatever the order, one plays and the other is over."""
        root = self.opened()
        self.committed(root, FIND_RELIC, kind=None)
        root.close()
        for _ in range(12):
            root = self.opened()
            game = SaveGame(root)
            game.hold()
            sessions = [self.new(look())[0] for _ in range(2)]
            lock, gate, failed = self.load("zone-a")[1], threading.Barrier(2), []

            def resume(session):
                gate.wait(10)
                try:
                    game.resume(session, lock)
                except SaveError as failure:
                    failed.append(failure)
            for thread in [in_thread(lambda s=s: resume(s)) for s in sessions]:
                thread.join(10)
            standings = sorted(s.standing() for s in sessions)
            # (one that lost it before anything of it was changed is refused, and as it was)
            self.assertIn((standings, len(failed)), ((["over", "playing"], 0), (["over", "playing"], 1), (["free", "playing"], 1)))
            self.assertIsNot(sessions[0].lease, sessions[1].lease)
            winner = next(s for s in sessions if s.standing() == "playing")
            loser = next(s for s in sessions if s is not winner)
            winner.act("看看四周。")
            game.write(winner, lock)
            with self.assertRaises(SaveError):
                game.write(loser, lock)
            root.close()
        self.assertEqual(read_save(self.save)["zones"]["zone-a"]["world"]["flags"], ["relic_found"])

    def test_a_lease_is_its_own_sessions(self):
        root = self.opened()
        first, lock = self.committed(root, kind=None)
        second, _ = self.new(look())
        second.lease = first.lease
        with self.assertRaisesRegex(SaveError, "has no save"):
            SaveGame(root).write(second, lock)

    def test_two_writes_of_one_session_at_once_leave_a_whole_save(self):
        """The second begins while the first has its zone file and not its index: each finds what the other left."""
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        session.act("看看四周。")
        write, waiting, go, order = SaveRoot.write_atomic, threading.Event(), threading.Event(), []

        def slow(root_, rel, data):
            write(root_, rel, data)
            if rel.startswith("zones/") and not order:
                order.append(rel)
                waiting.set()
                go.wait(0.5)
        failures = []

        def writing():
            try:
                SaveGame(root).write(session, lock)
            except BaseException as failure:
                failures.append(failure)
        with mock.patch.object(SaveRoot, "write_atomic", slow):
            first = in_thread(writing)
            waiting.wait(10)
            second = in_thread(writing)
            second.join(0.2)
            self.assertTrue(second.is_alive())                                    # it waits for all of the first
            go.set()
            first.join(10), second.join(10)
        self.assertEqual(failures, [])
        self.assertEqual(read_save(self.save)["zones"]["zone-a"]["turn"], 2)
        self.assertEqual(len(list((self.save / "zones").iterdir())), 1)

    def test_a_write_waits_for_the_end_of_a_turn_and_a_turn_for_a_write(self):
        root = self.opened()
        session, lock = self.committed(root, [*say("一"), *say("二")])
        committing, go = threading.Event(), threading.Event()
        record = SqliteStore.record

        def slow(store, event):
            committing.set()
            go.wait(5)
            return record(store, event)
        with mock.patch.object(SqliteStore, "record", slow):
            turn = in_thread(lambda: session.act("我說一句。"))
            committing.wait(10)
            writing = in_thread(lambda: SaveGame(root).write(session, lock))
            writing.join(0.2)
            self.assertTrue(writing.is_alive())
            go.set()
            turn.join(10), writing.join(10)
        self.assertEqual((read_save(self.save)["zones"]["zone-a"]["turn"], len(self.said())), (2, 2))

    def test_no_half_of_a_turn_is_written_of_a_session_that_has_no_save_just_now(self):
        root, store = self.opened(), self.store("memory", None)
        session, lock = self.new(say("一"), say("二"), memory=store)
        SaveGame(root).start(session)
        session.act("我說一句。")
        SaveGame(root).write(session, lock)
        root.close()
        root = self.opened()
        committing, go, record = threading.Event(), threading.Event(), store.record

        def slow(event):
            committing.set()
            go.wait(5)
            return record(event)
        store.record = slow
        turn = in_thread(lambda: session.act("我又說一句。"))
        committing.wait(10)
        writing = in_thread(lambda: SaveGame(root).write(session, lock))
        writing.join(0.2)
        self.assertTrue(writing.is_alive())
        go.set()
        turn.join(10), writing.join(10)
        entry = read_save(self.save)["zones"]["zone-a"]
        self.assertEqual((entry["turn"], entry["world"]["minute"]), (2, 20))

    def test_a_turn_is_not_committed_into_another_state(self):
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        real = session.llm.chat_json

        def meanwhile(messages, schema, name, **kw):
            if name == "turn":
                SaveGame(root).resume(session, lock)
            return real(messages, schema, name, **kw)
        with mock.patch.object(session.llm, "chat_json", meanwhile), self.assertRaisesRegex(SessionHalted, "another state"):
            session.act("看看四周。")
        self.assertEqual((session.turn, session.history), (1, []))

    @unittest.skipUnless(hasattr(os, "fork"), "needs fork")
    def test_a_process_that_was_forked_writes_nothing(self):
        root = self.opened()
        session, lock = self.committed(root, [*look(), *look()], kind=None)
        session.act("看看四周。")
        held = save_files(self.save)
        pid = os.fork()
        if pid == 0:                                                             # nothing of the test framework runs here
            code = 1
            try:
                SaveGame(root).write(session, lock)
            except SaveError:
                code = 0
            finally:
                os._exit(code)
        self.assertEqual(os.waitstatus_to_exitcode(os.waitpid(pid, 0)[1]), 0)
        self.assertEqual(save_files(self.save), held)
        SaveGame(root).write(session, lock)


# --------------------------------------------------------------------------- the memory kept with the save


class KeptMemoryTests(SaveCase):
    def test_a_save_played_without_its_memory_takes_it_back_all_the_same(self):
        """A turn was recorded and never saved; the save goes on past it without that memory; then it is played with it again."""
        for how in ("none", "another store"):
            with self.subTest(how):
                self.setUp()
                root = self.opened()
                first, lock = self.committed(root, [*say("一"), *say("二")])
                self.assertEqual(first.act(f"我對老船家說：{SECRET}。").status, "committed")      # and never saved
                root.close()
                root = self.opened()
                second, _ = self.new(look(), memory=None if how == "none" else self.store("memory", None))
                notes = SaveGame(root).resume(second, lock)
                self.assertIn("存檔自己的記憶裡", "".join(notes))
                second.act("看看四周。")
                SaveGame(root).write(second, lock)
                root.close()
                root = self.opened()
                third, _ = self.new(look(), memory=self.store("sqlite", root))
                self.assertEqual(SaveGame(root).resume(third, lock), [])
                self.assertEqual(third.turn, 2)
                self.assertFalse([text for text in self.said() if SECRET in text])

    def test_a_memory_that_cannot_be_taken_back_stops_the_save_that_plays_without_it(self):
        root = self.opened()
        first, lock = self.committed(root, [*say("一"), *say("二")])
        first.act("我說一句。")
        root.close()
        root = self.opened()
        (self.save / "memory" / ".return").write_bytes(b"{")
        session, _ = self.new(look())
        with self.assertRaisesRegex(SaveError, "memory"):
            SaveGame(root).resume(session, lock)
        self.assertEqual(session.standing(), "free")
        (self.save / "memory" / ".return").unlink()
        SaveGame(root).resume(session, lock)

    def test_a_memory_that_only_reads_or_of_elsewhere_is_no_memory_to_play_with(self):
        root = self.opened()
        for memory, why in ((self.store("read only", root), "read only"), (self.store("sqlite", self.opened("elsewhere")), "another directory")):
            session, lock = self.new(look(), memory=memory)
            with self.subTest(why), self.assertRaisesRegex(SaveError, why):
                SaveGame(root).start(session)
            with self.assertRaises(SaveError):
                SaveGame(root).write(session, lock)
        self.assertEqual(save_files(self.save), {})

    def owing(self):
        """The save of turn 1, a turn after it recorded, and a store that could not be taken back to turn 1 for it, but wrote down
        that it is to be."""
        root = self.opened()
        old, lock = self.committed(root, [*say("一"), *say("二"), *say("三")])
        old.act("我說沒有存的一句。")
        write = SaveRoot.write_atomic

        def full(root_, rel, data):
            if not rel.startswith("memory/"):
                raise FULL
            return write(root_, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", full), \
                mock.patch.object(SqliteStore, "_discard_place", side_effect=FULL), self.assertRaises(OSError):
            SaveGame(root).write(old, lock)
        return root, old, lock

    def test_who_is_only_shown_a_save_changes_no_memory(self):
        root = self.opened()
        first, lock = self.committed(root)
        shown, _ = self.new(look())
        SaveGame(self.opened(), lock_save=False).resume(shown, lock)
        shown.memory = SqliteStore(self.opened(), policy=TierPolicy(dict(COMPANION)))
        held = files_of(self.save)
        for change in (lambda: shown.rewind_memory(0), lambda: shown.memory.discard_after(0), lambda: shown.memory.forget(NPC, all=True)):
            with self.assertRaises(SessionHalted):
                change()
        self.assertEqual((files_of(self.save), first.standing()), (held, "playing"))

    def test_a_preview_writes_nothing_of_what_is_owed(self):
        root, old, lock = self.owing()
        (self.save / "memory" / ".return").exists() or self.fail("nothing is owed")
        looking, _ = self.new(look(), memory=self.store("sqlite", self.opened()))
        held = files_of(self.save)
        self.assertNotIn("沒有存的一句", json.dumps(looking.preview("我和老船家說話。"), ensure_ascii=False))
        self.assertEqual((files_of(self.save), looking.standing()), (held, "unopened"))

    def test_who_lost_the_save_sees_what_is_there(self):
        root, old, lock = self.owing()
        store = object.__getattribute__(old.memory, "_store")
        new, _ = self.new(say("四"), memory=self.store("sqlite", root))
        SaveGame(root).resume(new, lock)
        new.act("我說新的一句。")
        SaveGame(root).write(new, lock)
        self.assertEqual([e.id for e in store.events(NPC)], [e.id for e in new.memory.events(NPC)])

    def test_who_lost_the_save_changes_nothing_of_the_memory_by_looking_at_it(self):
        for method in sorted(READS - {"close", "keep_vectors", "hold_by", "clock", "fts5_available", "group_by_audience", "rebuild_index", "looked_at"}):
            with self.subTest(method):
                self.setUp()
                root, old, lock = self.owing()
                store = object.__getattribute__(old.memory, "_store")
                new, _ = self.new(say("四"), memory=self.store("sqlite", root))
                SaveGame(root).resume(new, lock)
                new.act("我說新的一句。")
                SaveGame(root).write(new, lock)
                held = files_of(self.save)
                arguments = {"recall": (RecallQuery("一句", now_minute=30),), "to_compare": (RecallQuery("一句", now_minute=30, embedding=FakeEmbedding()),), "core_parts": ("world",)}.get(method, ())
                try:
                    getattr(store, method)(NPC, *arguments, **({"now_minute": 30} if method == "prepare_consolidation" else {}))
                except MemoryRuleError:
                    pass
                self.assertEqual(files_of(self.save), held)
                self.assertIn("我說新的一句。", "".join(self.said()))

    def test_who_gets_the_save_back_does_not_settle_again_what_another_settled(self):
        root, old, lock = self.owing()
        new, _ = self.new(say("四"), memory=self.store("sqlite", root))
        SaveGame(root).resume(new, lock)
        new.act("我說新的一句。")
        SaveGame(root).write(new, lock)
        self.assertEqual(SaveGame(root).resume(old, lock), [])
        self.assertEqual((old.turn, len(old.memory.events(NPC)) > 0), (2, True))
        self.assertIn("我說新的一句。", "".join(self.said()))

    def test_a_return_said_to_have_failed_that_was_written_is_not_done_twice(self):
        for when in ("before", "after"):
            with self.subTest(when):
                self.setUp()
                root = self.opened()
                session, lock = self.committed(root, [*say("一"), *say("二"), *say("三")])
                session.act("我說沒有存的一句。")
                write = SaveRoot.write_atomic

                def failing(root_, rel, data):
                    if rel == stores_mod.RETURN and when == "after":
                        write(root_, rel, data)
                    raise FULL
                with mock.patch.object(SaveRoot, "write_atomic", failing), \
                        mock.patch.object(SqliteStore, "_discard_place", side_effect=FULL), self.assertRaises(OSError):
                    SaveGame(root).write(session, lock)
                SaveGame(root).resume(session, lock)
                session.act("我說新的一句。")
                SaveGame(root).write(session, lock)
                root.close()
                root = self.opened()
                again, _ = self.new(look(), memory=self.store("sqlite", root))
                SaveGame(root).resume(again, lock)
                self.assertIn("我說新的一句。", "".join(self.said()))
                self.assertFalse((self.save / "memory" / ".return").exists())

    def test_a_world_that_is_over_gives_its_memory_to_nobody_and_changes_nothing_by_looking(self):
        """Its host's store goes on: whoever holds it next, the world that was closed is not the one that writes, by no method."""
        for owner in ("nobody", "another"):
            for method in sorted((READS | WRITES) - {"close", "clock", "fts5_available", "looked_at"}):
                with self.subTest(method, owner=owner):
                    self.setUp()
                    base = self.base / "shared"
                    store = SqliteStore(self.base / "host", policy=TierPolicy(dict(COMPANION)))
                    self.addCleanup(store.close)
                    zones, lock = zones_of_pack(self.pack)
                    w = SharedWorld.create(zones, base, memory=store, pack_lock=lock)
                    for turn, text in ((1, "說過的一句。"), (2, "沒有發生的一句。")):
                        store.record(MemoryEvent(NPC, 5, turn, "told", "utterance", text, actors=("player",), audience="player:alice"))
                    with mock.patch.object(SqliteStore, "_discard_place", side_effect=OSError(28, "full")), self.assertRaises(MemoryRuleError):
                        store.discard_after(1)                             # owed: whoever holds the store does it when it is used
                    memory = w.memory
                    w.close()
                    if owner == "another":
                        store.hold_by(Lease())
                    held = files_of(self.base / "host")
                    arguments = {"recall": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice"),
                                 "to_compare": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice", embedding=FakeEmbedding())),
                                 "keep_vectors": (stores_mod.Wanted(NPC, [], {}), {}, "fake"),
                                 "hold_by": (Lease(),), "record": (MemoryEvent(NPC, 5, 1, "told", "utterance", "新的一句。", audience="player:alice"),),
                                 "commit_consolidation": (stores_mod.PreparedConsolidation(NPC),), "forget_audience": ("player:alice",),
                                 "expire_log": (0,), "reset_zone": ("zone-a",), "discard_after": (0,), "split_by_audience": (), "group_by_audience": (),
                                 "import_memory": (NPC, "player:alice", [])}.get(method, (NPC,))
                    options = {"now_minute": 30} if method in ("consolidate", "prepare_consolidation") else {}
                    if method in WRITES:
                        with self.assertRaises(WorldNeedsReopen):
                            getattr(memory, method)(*arguments, **options)
                    else:
                        self.assertNotIn("沒有發生的一句", repr(getattr(memory, method)(*arguments, **options)))
                    self.assertEqual(files_of(self.base / "host"), held)

    def shared_and_owing(self):
        """(a world that is open, its host's store: what alice said in a turn that never happened is still to be taken back)"""
        store = SqliteStore(self.base / "host", policy=TierPolicy(dict(COMPANION)))
        self.addCleanup(store.close)
        zones, lock = zones_of_pack(self.pack)
        w = SharedWorld.create(zones, self.base / "shared", memory=store, pack_lock=lock)
        self.addCleanup(w.close)
        for turn, text in ((1, "說過的一句。"), (2, "沒有發生的一句。")):
            store.record(MemoryEvent(NPC, 5, turn, "told", "utterance", text, actors=("player",), audience="player:alice"))
        with mock.patch.object(SqliteStore, "_discard_place", side_effect=OSError(28, "full")), self.assertRaises(MemoryRuleError):
            store.discard_after(1)
        return w, store

    def test_the_memory_of_a_world_gives_the_store_to_nobody(self):
        """Not to be looked at, nor by `with`; and what is set of it is set by whom it is."""
        for over in (False, True):
            with self.subTest(over=over):
                self.setUp()
                w, store = self.shared_and_owing()
                memory, policy = w.memory, store.policy
                if over:
                    w.close()
                held = files_of(self.base / "host")
                with memory.looked_at() as shown:
                    self.assertIsNot(shown, store)
                    shown.hold_by(Lease())
                    for change in (lambda: shown.record(MemoryEvent(NPC, 5, 1, "told", "utterance", "新的一句。", audience="player:alice")),
                                   lambda: shown.forget(NPC, all=True)):
                        with self.assertRaisesRegex(MemoryRuleError, "read only"):
                            change()
                    self.assertEqual([e.text for e in shown.events(NPC)], ["說過的一句。"])
                self.assertEqual(files_of(self.base / "host"), held)
                with self.assertRaises((AttributeError, TypeError)):
                    with memory:
                        pass
                with self.assertRaises(AttributeError):
                    memory.__enter__
                if over:
                    with self.assertRaises(WorldNeedsReopen):
                        memory.policy = None
                    self.assertIs(store.policy, policy)

    def test_a_look_that_goes_on_changes_nothing_of_what_the_next_holder_knows(self):
        """The look began for a world that was closed since. Each time it reads the disk, the one who holds the store now looks too, and
        is told what is so: also when what the first reads cannot be read."""
        real = SaveRoot.read_bytes
        for broken in (False, True):
            for method in ("events", "core", "log", "recall", "core_parts"):
                with self.subTest(method, broken=broken):
                    self.setUp()
                    w, store = self.shared_and_owing()
                    arguments = {"recall": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice")}
                    me, life, answers, state = threading.get_ident(), w._life, [], {}

                    def others_look():
                        try:
                            answers.append("".join(e.text for e in store.events(NPC)))
                        except MemoryRuleError:                  # it is still owed, and cannot be settled: never shown as it lies there
                            answers.append(None)

                    def reading(root, rel, **options):
                        if threading.get_ident() == me and state:
                            looking = in_thread(others_look)
                            looking.join(0.05 if store._mutex._is_owned() else 20)       # (it may have to wait for this one)
                            if broken and rel == stores_mod.RETURN:
                                raise OSError(5, "I/O error")
                        return real(root, rel, **options)
                    full = mock.patch.object(SqliteStore, "_discard_place", side_effect=OSError(28, "full"))
                    with full, mock.patch.object(SaveRoot, "read_bytes", reading), store._read_for(life, w._writing):
                        w.close()
                        store.hold_by(Lease())
                        now = store._now
                        state["known"] = now.owed, now.kept_return, now.root
                        with contextlib.suppress(MemoryRuleError):
                            said = getattr(store, method)(*arguments.get(method, (NPC,)))
                            if method != "log":
                                self.assertNotIn("沒有發生的一句", repr(said))
                        state.clear()
                    self.assertEqual({None}, set(answers))
                    self.assertIs(store._now, now)
                    self.assertEqual((now.owed.behind.keys(), now.root), ({f"{NPC}/players/alice"}, store.root))
                    self.assertEqual([e.text for e in store.events(NPC)], ["說過的一句。"])           # and it can be, now

    def test_a_look_shows_nothing_that_never_happened_while_the_next_holder_settles_it(self):
        """Before and after each time the look reads the disk, the one who has the store now settles what is owed, and records a turn that did
        happen: the look shows the memory of before that or of after, by what was owed at that very moment. By the look that began
        before the store was handed over, by the memory of the world that is over, and by a store that only reads."""
        real, never = SaveRoot.read_bytes, "沒有發生的一句"
        arguments = {"recall": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice")}
        for who in ("a look that began", "a world that is over", "another store"):
            for method in ("events", "core", "recall", "core_parts"):
                answers = set()
                for after in (False, True) if method == "events" else (False,):
                    for at in range(60):
                        with self.subTest(who, method=method, after=after, at=at), contextlib.ExitStack() as looking:
                            self.setUp()
                            w, store = self.shared_and_owing()
                            me, left, settled, memory = threading.get_ident(), [at], [], w.memory
                            if who == "a look that began":
                                looking.enter_context(store._read_for(w._life, w._writing))
                                memory = store
                            w.close()
                            store.hold_by(Lease())
                            if who == "another store":
                                memory = looking.enter_context(SqliteStore(self.base / "host", policy=store.policy, read_only=True))
                                memory.group_by_audience()

                            def settle():
                                store.record(MemoryEvent(NPC, 6, 2, "told", "utterance", "後來發生的一句。", actors=("player",), audience="player:alice"))
                                settled.append(True)

                            def reading(root, rel, **options):
                                mine = threading.get_ident() == me and not settled
                                if mine:
                                    left[0] -= 1
                                said = failure = None
                                if mine and left[0] == -1 and after:
                                    try:
                                        said = real(root, rel, **options)
                                    except OSError as caught:
                                        failure = caught
                                if mine and left[0] == -1:
                                    settling = in_thread(settle)
                                    settling.join(0.2 if store._mutex._is_owned() else 20)      # (it may have to wait for this one)
                                    if after:
                                        if failure is not None:
                                            raise failure
                                        return said
                                return real(root, rel, **options)
                            with mock.patch.object(SaveRoot, "read_bytes", reading):
                                said = repr(getattr(memory, method)(*arguments.get(method, (NPC,))))
                            self.assertNotIn(never, said)
                            answers.add("後來" in said)
                        if left[0] >= 0:
                            break
                    self.assertLess(at, 59)
                if method == "events":
                    self.assertEqual(answers, {False, True}, who)

    def test_a_look_of_the_holder_that_is_closed_in_the_middle_goes_by_what_is_owed_since(self):
        """The world is open and has settled what it owed when its look begins to read. Before each time it reads, the world is closed, and
        the next holder records a turn that never happens and cannot take it back: the look does not show it."""
        real, discard = SaveRoot.read_bytes, SqliteStore._discard_place
        arguments = {"recall": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice")}
        for method in ("events", "core", "recall", "core_parts"):
            for at in range(60):
                with self.subTest(method, at=at):
                    self.setUp()
                    w, store = self.shared_and_owing()
                    store.events(NPC)                                          # settled
                    me, left, memory, handed, failing = threading.get_ident(), [at], w.memory, [], []

                    def next_holder():
                        w.close()
                        store.hold_by(Lease())
                        store.record(MemoryEvent(NPC, 6, 2, "told", "utterance", "又沒有發生的一句。", actors=("player",), audience="player:alice"))
                        failing.append(True)
                        try:
                            store.discard_after(1)
                        except MemoryRuleError:
                            handed.append(True)

                    def discarding(this, place, *args, **options):
                        if failing:
                            raise OSError(28, "full")
                        return discard(this, place, *args, **options)

                    def reading(root, rel, **options):
                        if threading.get_ident() == me:
                            left[0] -= 1
                            if left[0] == -1:
                                handing = in_thread(next_holder)
                                handing.join(0.2 if store._mutex._is_owned() else 20)            # (it may have to wait for this one)
                        return real(root, rel, **options)
                    with mock.patch.object(SaveRoot, "read_bytes", reading), mock.patch.object(SqliteStore, "_discard_place", discarding):
                        self.assertNotIn("又沒有", repr(getattr(memory, method)(*arguments.get(method, (NPC,)))))
                if left[0] >= 0:
                    break
            self.assertLess(at, 59)

    def test_a_memory_that_owes_something_else_each_time_it_is_read_is_not_shown(self):
        w, store = self.shared_and_owing()
        w.close()
        real, reads = SqliteStore._read_return, []

        def another_each_time(this, root):
            owed, data = real(this, root)
            reads.append(1)
            return owed.waits(f"{NPC}/players/alice", (len(reads), 1440)), data
        with store.looked_at() as shown, mock.patch.object(SqliteStore, "_read_return", another_each_time):
            with self.assertRaisesRegex(MemoryRuleError, "ask again"):
                shown.events(NPC)
        self.assertEqual(len(reads), stores_mod.VIEW_TRIES + 1)
        with store.looked_at() as shown:
            self.assertEqual([e.text for e in shown.events(NPC)], ["說過的一句。"])

    def test_what_an_old_look_finds_out_is_not_what_the_next_holder_goes_by(self):
        """Where the memories are, which ledgers are split, the indexes: of a look that began before the store was handed over, or, for the
        world that is over, just after."""
        arguments = {"recall": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice")}
        for before in (True, False):
            for method in ("events", "core", "log", "recall", "core_parts"):
                with self.subTest(method, before=before), contextlib.ExitStack() as looking:
                    self.setUp()
                    w, store = self.shared_and_owing()
                    if before:
                        looking.enter_context(store._read_for(w._life, w._writing))
                    w.close()
                    store.hold_by(Lease())
                    if not before:
                        looking.enter_context(store._read_for(w._life, w._writing))
                    now = store._now
                    self.assertNotIn("沒有發生的一句", repr(getattr(store, method)(*arguments.get(method, (NPC,)))))
                    self.assertEqual((now.dirs, now.whole, now.through, now.indexes, now.views), ({}, set(), {}, {}, {}))

    def test_who_cannot_read_what_is_owed_does_not_take_the_store_up(self):
        w, store = self.shared_and_owing()
        w.close()
        before = store._now
        with mock.patch.object(SaveRoot, "read_bytes", side_effect=OSError(5, "I/O error")), self.assertRaises(MemoryRuleError):
            store.hold_by(Lease())
        self.assertIs(store._now, before)
        store.hold_by(Lease())
        self.assertEqual([e.text for e in store.events(NPC)], ["說過的一句。"])

    def test_a_memory_in_the_process_is_not_changed_by_a_look_either(self):
        """A store that held one ledger for everybody is given to a world, which is closed before it was used: a look at it splits no
        ledger, and takes no backup away."""
        for method in ("events", "core", "log", "recall", "core_parts"):
            for owed in (False, True):
                with self.subTest(method, owed=owed):
                    self.setUp()
                    store = InMemoryStore(policy=TierPolicy(dict(COMPANION)))
                    for turn in (1, 2):
                        store.record(MemoryEvent(NPC, 5, turn, "told", "utterance", f"第{turn}句。", actors=("player",), audience="player:alice"))
                    store.forget(NPC, event_ids=["e-000009"]), store._logs.update({NPC: "## 忘記\n\n- 備份\n"})
                    if owed:
                        store._owed = store._owed.waits(NPC, (1, 1440))
                    zones, lock = zones_of_pack(self.pack)
                    w = SharedWorld.create(zones, self.base / "shared", memory=store, pack_lock=lock)
                    memory = w.memory
                    if owed:
                        store._owed = store._owed.waits(NPC, (1, 1440))
                    w.close()
                    names = ("_events", "_cores", "_logs", "_next", "_through", "_versions", "_owed", "_whole")
                    held = {name: repr(getattr(store, name)) for name in names}
                    arguments = {"recall": (NPC, RecallQuery("第1句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice")}
                    said = getattr(memory, method)(*arguments.get(method, (NPC,)))
                    self.assertEqual({name: repr(getattr(store, name)) for name in names}, held)
                    if method == "events":
                        self.assertEqual([e.text for e in said], ["第1句。"] if owed else ["第1句。", "第2句。"])
                    with memory.looked_at() as shown, self.assertRaisesRegex(MemoryRuleError, "only looked at"):
                        shown.record(MemoryEvent(NPC, 5, 1, "told", "utterance", "新的一句。", audience="player:alice"))

    def test_what_is_shown_of_a_memory_in_the_process_owes_nothing(self):
        store = InMemoryStore(policy=TierPolicy(dict(COMPANION)))
        for turn in (1, 2):
            store.record(MemoryEvent(NPC, 5, turn, "told", "utterance", f"第{turn}句。", actors=("player",)))
        store._owed = store._owed.waits(NPC, (1, 1440))
        with store.looked_at() as shown:
            self.assertEqual((shown._owed.behind, [e.text for e in shown._ledger(NPC)]), ({}, ["第1句。"]))
        self.assertEqual((store._owed.behind, len(store._ledger(NPC))), ({NPC: (1, 1440)}, 2))

    def test_a_memory_is_given_again_with_the_bounds_it_had(self):
        w, store = self.shared_and_owing()
        memory = w.memory
        w.close()
        again = LeasedMemory.of(LeasedMemory.of(memory, contextlib.nullcontext), contextlib.nullcontext)
        self.assertIsInstance(again, SqliteStore)
        for change in (lambda: again.hold_by(Lease()), lambda: again.forget(NPC, all=True), lambda: setattr(again, "policy", None)):
            with self.assertRaises(WorldNeedsReopen):
                change()
        self.assertEqual([e.text for e in again.events(NPC)], ["說過的一句。"])

    def test_a_session_that_gets_its_save_while_its_memory_is_looked_at_is_asked_once(self):
        """Between any two questions of where it stands, it begins its save: the look goes by one answer, whichever."""
        real, asked = Session._stands_by, Session.standing
        for at in range(5):
            self.setUp()
            root = self.opened()
            session, _ = self.new(say("一"), memory=self.store("sqlite", root))
            left, me = [at], threading.get_ident()

            def then(ask):
                def standing(this, *lease):
                    if threading.get_ident() == me:
                        left[0] -= 1
                        if left[0] == -1:
                            beginning = in_thread(lambda: SaveGame(root).start(session))
                            beginning.join(20)
                    return ask(this, *lease)
                return standing
            with self.subTest(at=at), mock.patch.object(Session, "_stands_by", then(real)), mock.patch.object(Session, "standing", then(asked)):
                self.assertEqual(session.memory.events(NPC), [])
            if left[0] >= 0:
                break
        self.assertEqual(at, 1)

    def test_a_look_that_is_under_way_when_the_store_is_handed_over_writes_nothing_for_the_next(self):
        """Before each time it looks at the disk, or asks for a lock or what is owed, the world is closed and its host gives the store to somebody else: what is owed is
        settled as a change of the world that was open, which the closing waits for, or not at all; and the look shows neither way what
        never happened."""
        real = {(of, name): getattr(of, name) for of, name in ((SaveRoot, "read_bytes"), (SaveRoot, "look"), (SaveRoot, "listdir"),
                                                                (saves_mod._LeasedRoot, "lock"), (SqliteStore, "_pending"), (SqliteStore, "_settling"),
                                                                (SqliteStore, "_read_for"))}
        settled = set()
        for method in ("events", "core", "log", "recall", "core_parts"):
            for at in range(200):
                self.setUp()
                w, store = self.shared_and_owing()
                me, life, left, thread, late = threading.get_ident(), w._life, [at], [], []

                def hand_over():
                    w.close()
                    store.hold_by(Lease())

                def looking(ask):
                    def look(root, *args, **options):
                        if threading.get_ident() == me and not thread:
                            if not left[0]:
                                thread.append(in_thread(hand_over))
                                # the closing waits for this very look, or the giving does: for as long as it holds the store
                                if life.inside or store._mutex._is_owned():
                                    while (life.open if life.inside else life.ended is None) and thread[0].is_alive():
                                        thread[0].join(0.001)
                                else:
                                    thread[0].join(20)
                            left[0] -= 1
                        return ask(root, *args, **options)
                    return look

                def writing(name, change):
                    def write(root, *args, **options):
                        if threading.get_ident() == me and thread and not life.inside:
                            late.append((name, args[0]))
                        return change(root, *args, **options)
                    return write
                arguments = {"recall": (NPC, RecallQuery("一句", now_minute=30, audience="player:alice")), "core_parts": (NPC, "player:alice")}
                memory = w.memory
                with contextlib.ExitStack() as patches, self.subTest(method, at=at):
                    for (of, name), ask in real.items():
                        patches.enter_context(mock.patch.object(of, name, looking(ask)))
                    for name in ("write_atomic", "append", "remove", "mkdir", "lock"):
                        patches.enter_context(mock.patch.object(SaveRoot, name, writing(name, getattr(SaveRoot, name))))
                    said = getattr(memory, method)(*arguments.get(method, (NPC,)))
                    if thread:
                        thread[0].join(20)
                    self.assertEqual(late, [])
                    if method != "log":              # (where the backup of what was taken back is)
                        self.assertNotIn("沒有發生的一句", repr(said))
                if not thread:
                    break
                settled.add((self.base / "host" / "memory" / ".return").exists())
            self.assertLess(at, 199)
        self.assertEqual(settled, {False, True})

    def test_every_method_of_a_store_says_whether_it_reads_or_changes(self):
        for store in (SqliteStore, InMemoryStore):
            public = {name for name in dir(store) if not name.startswith("_") and callable(getattr(store, name))}
            self.assertEqual(public - READS - WRITES, set(), store)
        self.assertFalse(READS & WRITES)

    def test_a_store_is_of_one_as_long_as_it_lasts(self):
        """Whatever became of whom it was given to first: one that never had a save, that plays, whose root was closed, that lost the
        save, or that is gone; a store of the host's own too."""
        class Slotted:
            __slots__ = ("_store", "policy")
            durable = False

            def __init__(self):
                self._store, self.policy = InMemoryStore(), None

            def __getattr__(self, name):
                return getattr(self._store, name)

        class Own(Slotted):
            __slots__ = ("__weakref__",)
        for made in (InMemoryStore, Own):
            with self.subTest(made.__name__):
                self.setUp()
                root = self.opened()
                stores = {}

                def refused(what):
                    for name, store in stores.items():
                        with self.subTest(name, when=what):
                            with self.assertRaisesRegex(MemoryRuleError, "another session's or world's.*Open another"):
                                self.new(memory=store)
                            other, _ = self.new()
                            with self.assertRaisesRegex(MemoryRuleError, "Open another"):
                                other.memory = store
                            self.assertIsNone(other.memory)
                            with self.assertRaisesRegex(MemoryRuleError, "Open another"):
                                world_with(self, store)
                stores["free"] = made()
                free, lock = self.new(memory=stores["free"])
                self.assertEqual(free.standing(), "free")
                stores["played"] = made()
                played, _ = self.new(look(), memory=stores["played"])
                SaveGame(root).start(played)
                played.act("看看四周。")
                SaveGame(root).write(played, lock)
                refused("playing")
                played.memory.events(NPC)
                root.close()
                self.assertEqual(played.standing(), "closed")
                refused("closed")
                root = self.opened()
                taking, _ = self.new()
                SaveGame(root).reopen(played)
                SaveGame(root).resume(taking, lock)
                self.assertEqual(played.standing(), "over")
                refused("over")
                stores = {"free": stores["free"]}
                del free
                gc.collect()
                refused("gone")
                self.assertTrue(is_anothers(stores["free"]))
                with self.assertRaises(SharedWorldError):                      # before anything is made
                    SharedWorld.create(world_zones(self), self.base / "never", memory=stores["free"])
                self.assertFalse((self.base / "never").exists())
                stores = {"a world's": made()}
                world = world_with(self, stores["a world's"])
                refused("open")
                world.close()
                refused("closed")

    def test_a_store_is_not_kept_for_having_been_somebodys(self):
        """Nor is one that could be told from others only by keeping it: that is refused, and said how to mend."""
        class Slotted:
            __slots__ = ("events", "policy")
            durable = False
        for ask in (lambda: self.new(memory=Slotted()), lambda: SharedWorld.create(world_zones(self), self.base / "never", memory=Slotted())):
            with self.assertRaisesRegex((MemoryRuleError, SharedWorldError), "__weakref__"):
                ask()
        self.assertFalse((self.base / "never").exists())

        class Own(Slotted):
            __slots__ = ("__weakref__",)
        kept = []
        for made in (Own, InMemoryStore):
            store = made()
            kept.append(weakref.ref(store))
            session, _ = self.new(memory=store)
            del session, store
        world = world_with(self, InMemoryStore())
        kept.append(weakref.ref(object.__getattribute__(world.memory, "_store")))
        world.close()
        del world
        gc.collect()
        self.assertEqual([one() for one in kept], [None] * 3)

    def test_a_memory_on_disk_is_of_one_too(self):
        root = self.opened()
        session, lock = self.committed(root)
        store = object.__getattribute__(session.memory, "_store")
        for _ in range(2):
            with self.assertRaisesRegex(MemoryRuleError, "Open another"):
                world_with(self, store)
            with self.assertRaisesRegex(MemoryRuleError, "Open another"):
                self.new(memory=session.memory)                      # nor as the session has it
            root.close()
        root = self.opened()
        store = self.store("sqlite", root)
        session.memory = store
        session.memory = store                                       # (its own it may be given again)
        SaveGame(root).write(session, lock)

    def test_a_session_of_one_player_has_no_memory_kept_by_player(self):
        store = InMemoryStore()
        store.group_by_audience()
        with self.assertRaisesRegex(MemoryRuleError, "kept by player"):
            self.new(memory=store)


def world_zones(case) -> dict:
    from theseed.world import zones_of_pack
    return zones_of_pack(case.pack)[0]


def world_with(case, store):
    try:
        return SharedWorld.create(world_zones(case), memory=store)
    except (SaveError, SharedWorldError) as failure:
        raise MemoryRuleError(str(failure)) from None


class ManifestTests(SaveCase):
    def test_what_could_not_be_written_is_not_played(self):
        """zone-a was confirmed against the first manifest, zone-b wrote the second and cannot be read; the first is put back."""
        self.share_nothing()
        root = self.opened()
        _, lock_a = self.committed(root, kind=None)
        manifest = self.pack / "world-pack.yaml"
        before = manifest.read_text("utf-8")
        manifest.write_text(before + "\n# another\n", "utf-8")
        other, lock_b = self.new(look(), zone="zone-b")
        SaveGame(root).resume(other, lock_b, accept_pack_change=True)
        SaveGame(root).write(other, lock_b)
        manifest.write_text(before, "utf-8")
        index = json.loads((self.save / "index.json").read_text("utf-8"))
        (self.save / index["zones"]["zone-b"]["file"]).write_text("{", "utf-8")
        session, _ = self.new(look())
        with self.assertRaisesRegex(SaveError, "another is not accepted"):
            SaveGame(root).resume(session, lock_a)
        self.assertEqual((session.standing(), other.standing()), ("free", "playing"))
        SaveGame(root, lock_save=False).resume(session, lock_a)                    # (it may be looked at)


class HandleTests(SaveCase):
    def test_what_is_made_of_a_handle_is_of_its_lease(self):
        root = self.opened()
        root.makedirs("players/deep")
        lease = root.take_lease(".lock")
        held = root.leased(lease)
        below = held.sub("players").sub("deep")
        below.write_atomic("f", b"1")
        root.take_lease(".lock", instead="taken")
        for change in (lambda: below.write_atomic("f", b"2"), lambda: below.remove("f"), lambda: held.sub("zones", create=True),
                       lambda: held.sub("players").write_atomic("g", b"1"), lambda: held.hold_lock("x.lock")):
            with self.assertRaisesRegex(LeaseEnded, "taken"):
                change()
        with self.assertRaises(AttributeError):
            held.write_atomic = lambda rel, data: None
        held.release_lock(".lock"), held.close()                                  # nothing of another's
        self.assertTrue(root.holds_lock(".lock") and not root.closed)
        self.assertEqual(files_of(self.save), {"players/deep/f": b"1"})


# --------------------------------------------------------------------------- shared worlds


class WorldLifeTests(QuickLocks):
    def test_a_world_without_a_save_is_over_once_it_is_closed(self):
        store = InMemoryStore(policy=TierPolicy(dict(TIERS)))
        w = SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
        w.add_player("alice", "阿石", "zone-a")
        self.assertEqual(w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())).status, "committed")
        held = store.events(NPC)
        w.close()
        for change in (lambda: w.act("alice", "我四處看看。", script(*PLAIN)), lambda: w.advance_clock(5), lambda: w.forget_player_memory("alice"),
                       lambda: w.add_player("bob", "小滿", "zone-a"), lambda: w.trim_history("alice", keep=0),
                       lambda: w.remove_player("alice"), lambda: w.memory.forget(NPC, all=True)):
            with self.assertRaises(WorldNeedsReopen):
                change()
        self.assertEqual((store.events(NPC), w.layer.turn, list(w.players)), (held, 1, ["alice"]))
        w.close()

    def test_a_close_waits_for_what_is_being_remembered_and_then_nothing_comes(self):
        """The host closes the world, deletes what alice said, and no turn under way brings any of it back."""
        store = InMemoryStore(policy=TierPolicy(dict(TIERS)))
        w = SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
        w.add_player("alice", "阿石", "zone-a")
        committing, go, record = threading.Event(), threading.Event(), store.record

        def slow(event):
            committing.set()
            go.wait(5)
            return record(event)
        store.record = slow
        turn = in_thread(lambda: w.act("alice", f"我對老船家說：{SECRET}。", script(*talk())))
        committing.wait(10)
        closing = in_thread(w.close)
        closing.join(0.2)
        self.assertTrue(closing.is_alive())
        go.set()
        turn.join(10), closing.join(10)
        self.assertGreater(store.forget_audience("player:alice"), 0)
        self.assertFalse([e for e in store.events(NPC) if SECRET in e.text])
        self.assertNotIn(SECRET, "".join(e.text for e in store.events(NPC)))

    def test_a_memory_on_disk_is_the_worlds_until_it_is_closed(self):
        with SqliteStore(self.base / "memory", policy=TierPolicy(dict(TIERS))) as store:
            w = SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
            with self.assertRaisesRegex(SharedWorldError, "Open another"):
                SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
            w.add_player("alice", "阿石", "zone-a")
            self.assertEqual(w.act("alice", "我和老船家聊潮水。", script(*talk())).status, "committed")
            w.close()
            self.assertTrue(store.events(NPC))
            with self.assertRaisesRegex(MemoryRuleError, "no longer held"):
                store.forget(NPC, all=True)
            with self.assertRaisesRegex(SharedWorldError, "Open another"):
                SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS)
        with SqliteStore(self.base / "memory", policy=TierPolicy(dict(TIERS))) as store:
            SharedWorld.create(self.zones, memory=store, pack_lock=self.lock, npc_tiers=TIERS).close()

    def test_a_world_that_could_not_be_made_gives_the_save_back_wherever_it_stopped(self):
        w = made(self)
        w.close()
        from theseed.session import shared as shared_mod
        for what in ("World", "_world_pairs", "ref_scopes_of", "player_layer_pairs", "_idle_store", "_attach_memory"):
            with self.subTest(what), SaveRoot.open(self.save_dir) as root:
                save = SharedSave(root)
                data = save.read_world()

                def make(**kw):
                    return SharedWorld(self.zones, save=save, world_id=data["world_id"], pack_lock=data["pack"], **kw)
                with mock.patch.object(shared_mod, what, side_effect=ValueError("no")), self.assertRaisesRegex(ValueError, "no"):
                    make()
                make().close()

    def test_what_a_host_holds_stays_held_past_a_write(self):
        self.make_world(memory=False).close()
        with SaveRoot.open(self.save_dir) as root:
            save = SharedSave(root)
            held, data = save.hold(), save.read_world()
            for _ in range(2):
                save.write_world(data)
                self.assertTrue(held.lease.open)
                with SaveRoot.open(self.save_dir) as other, self.assertRaisesRegex(SaveError, "in use"):
                    SharedSave(other).hold()
            held.write_world(data)
            save.close()
            save.write_world(data)                                               # held for the one write, and let go of after it
            with SaveRoot.open(self.save_dir) as other:
                SharedSave(other).hold()


class StoppedChangeTests(world_tests.FlagsThePackNoLongerDeclaresTests):
    """(the cases of the class it is made from are run there)"""

    def test_a_players_file_that_is_neither_what_it_was_nor_what_it_was_to_be_is_kept(self):
        w = self.make_world((("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")), memory=False)
        for player in ("alice", "bob"):
            self.assertEqual(w.act(player, "我點亮燈籠。", script(*LIT)).flags_set, ("lantern_lit",))
        w.close()
        pack = self.without_bell_and_lantern()
        write, remove, written = SaveRoot.write_atomic, SaveRoot.remove, []

        def stopping(root, rel, data):                                           # one player's file, and then the process is gone
            if written:
                raise KeyboardInterrupt
            write(root, rel, data)
            if rel.startswith("players/"):
                written.append(rel)

        def taking(root, rel):
            if written:
                raise KeyboardInterrupt
            return remove(root, rel)
        with mock.patch.object(SaveRoot, "write_atomic", stopping), \
                mock.patch.object(SaveRoot, "remove", taking), self.assertRaises(KeyboardInterrupt):
            self.open_with(pack)
        path = self.save_dir / written[0]
        was = path.read_bytes()
        path.write_bytes(was + b" ")                                             # JSON still, and nobody's
        held = files_of(self.save_dir)
        for zones, lock in ((self.zones, self.lock), pack):
            with self.assertRaisesRegex(SaveError, "neither what it was before the change nor what the change wrote"):
                self.open_with((zones, lock))
            self.assertEqual(files_of(self.save_dir), held)
        path.write_bytes(was)
        w = self.open_with((self.zones, self.lock))
        self.assertEqual([w.players[p].personal_flags["zone-a"] for p in ("alice", "bob")], [{"lantern_lit"}] * 2)


for _name in dir(world_tests.FlagsThePackNoLongerDeclaresTests):
    if _name.startswith("test_"):
        setattr(StoppedChangeTests, _name, None)


if __name__ == "__main__":
    unittest.main()
