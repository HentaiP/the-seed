#!/usr/bin/env python3
"""What the second review of the saves and the shared world found (RFC-0002 §2.4-§2.6, RFC-0003 §2.1, §2.7, §2.8): one world to
a save whatever object it is opened by, no session that writes over what it never saw, a reader that writes no memory, a
save that cannot be seen and is not taken for none, a removal its host still owes a part of, an import given again, each
zone's own last reply, a zone beside the one that is played, who may be publicly known; and what a writer is told of the
quests.

    python sdk/python/tests/test_save_review.py
"""

from __future__ import annotations

import contextlib
import errno
import itertools
import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

from save_files import another, first_write, read_save, save_files  # noqa: E402
import test_shared_world as shared_tests  # noqa: E402
from test_known_npcs import card  # noqa: E402
from test_memory_review import made, talk  # noqa: E402
from test_save_v2 import DELIVER_MESSAGE, FIND_RELIC, TwoZoneCase  # noqa: E402
from test_shared_world import LIT, PLAIN, contents, plan, scene, script  # noqa: E402
from test_world_review import TIDE, QuickLocks, files_of  # noqa: E402

from theseed.cli.runtime import handle_command  # noqa: E402
from theseed.fs import PackRoot, SaveRoot  # noqa: E402
from theseed.fs import saves as saves_mod  # noqa: E402
from theseed.memory import InMemoryStore, MemoryEvent, SqliteStore, TierPolicy  # noqa: E402
from theseed.pack.loader import load_zone_at  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.engine import SessionHalted  # noqa: E402
from theseed.session.save import PackChanged, SaveCommitUnknown, SaveError, SaveGame  # noqa: E402
from theseed.session import shared as shared_mod  # noqa: E402
from theseed.session.shared import (IMPORT_MARK, PlayerBusy, PlayerRemoving, SharedSave, SharedWorld, SharedWorldError,  # noqa: E402
                                    UnknownPlayer, WorldNeedsReopen)
from theseed.world import World, zones_of_pack  # noqa: E402
from theseed.world.state import quest_waits  # noqa: E402

NPC = "npc-harbor-keeper"
DOWN = OSError(errno.EIO, "I/O error")


def unseen(*names: str):
    """The directory entries `names` cannot be looked at (a disk that fails, a permission), nor anything below them."""
    from theseed.fs import access
    real = access.kind_beneath

    def kind(root, parts):
        if parts and parts[0] in names or "/".join(parts) in names:
            raise DOWN
        return real(root, parts)
    return mock.patch.object(access, "kind_beneath", kind)


# --------------------------------------------------------------------------- one world to a save


class OneWorldToASaveTests(QuickLocks):
    def test_two_worlds_never_write_one_save_by_one_object(self):
        """alice lights the lamp in one, bob would ring the bell in the other, and take her turn back."""
        self.make_world(memory=False).close()
        with SaveRoot.open(self.save_dir) as root:
            save = SharedSave(root)

            def world():
                data = save.read_world()
                return SharedWorld(self.zones, memory=None, save=save, world_id=data["world_id"], pack_lock=data["pack"])
            first = world()
            with self.assertRaisesRegex(SaveError, "in use"):
                world()
            first.close()
            second = world()                                                       # closed: another may have it
            before = files_of(self.save_dir)
            first.close()                                                          # closed again: nothing of the other's goes
            with self.assertRaises(SaveError):
                world()
            for change in (lambda: first.act("alice", "我四處看看。", script(*PLAIN)), lambda: first.advance_clock(5),
                           lambda: first.add_player("cora", "柯拉", "zone-a")):
                with self.assertRaises((WorldNeedsReopen, SharedWorldError)):
                    change()
            self.assertEqual(files_of(self.save_dir), before)
            second.advance_clock(5)
            second.close()

    def test_a_turn_under_way_when_its_world_is_closed_writes_nothing(self):
        w = self.make_world(memory=False)
        model = script(*LIT)
        real = model.chat_json

        def closing(*args, **kw):
            if args[2] == "turn":
                w.close()
            return real(*args, **kw)
        model.chat_json = closing
        before = {name: data for name, data in files_of(self.save_dir).items() if name.endswith(".json")}
        self.assertEqual(w.act("alice", "我點亮燈籠。", model).status, "discarded")
        self.assertEqual({name: data for name, data in files_of(self.save_dir).items() if name.endswith(".json")}, before)

    def test_a_world_made_while_the_directory_was_looked_at_is_not_read_before_it_is_held(self):
        real, made = SharedSave.has_world, []

        def looked(save):
            found = real(save)
            if not made:                                      # it says there is none, and another makes one now
                made.append(True)
                self.make_world(memory=False).close()
            return found
        self.save_dir.mkdir(parents=True)
        with mock.patch.object(SharedSave, "has_world", looked), self.assertRaisesRegex(SaveError, "no world to open"):
            SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.assertFalse((self.base / "nothing").exists())
        with SaveRoot.open(self.base / "empty", create=True):
            with self.assertRaises(SaveError):
                SharedWorld.open(self.zones, self.base / "empty", memory=False)
            self.assertEqual(list((self.base / "empty").iterdir()), [])            # not even a lock file is left there


# --------------------------------------------------------------------------- one session to a save


class OneSessionToASaveTests(TwoZoneCase):
    def test_a_session_that_lost_the_save_does_not_take_it_back_unread(self):
        root = self.open_save()
        zone, lock = self.load("zone-a")
        old = SaveGame(root)
        first = self.session(zone, FIND_RELIC + TIDE)
        old.start(first)
        self.assertEqual(first.act("翻找木箱。").status, "committed")
        old.write(first, lock)
        new, second = SaveGame(root), self.session(zone, TIDE)
        new.resume(second, lock)
        self.assertEqual(second.act("看看四周。").status, "committed")
        new.write(second, lock)
        held = save_files(self.base / "save")
        with self.assertRaisesRegex(SessionHalted, "taken this save over"):        # nor does it play on beside the other
            first.act("看看四周。")
        for ask in (old.hold, lambda: old.write(first, lock)):
            with self.assertRaisesRegex(SaveError, "taken this save over"):
                ask()
        with self.assertRaisesRegex(SaveError, "does not go on from"):             # nor by a game of its own
            SaveGame(root).write(first, lock)
        self.assertEqual(save_files(self.base / "save"), held)
        self.assertEqual(old.resume(first, lock), [])                              # read from disk: it goes on from there
        self.assertEqual(first.turn, 2)
        old.write(first, lock)
        with self.assertRaises(SaveError):
            new.hold()

    def test_a_host_that_makes_a_game_for_each_write_goes_on_as_ever(self):
        root = self.open_save()
        zone, lock = self.load("zone-a")
        session = self.session(zone, FIND_RELIC + TIDE)
        SaveGame(root).start(session)
        for turn in (1, 2):
            self.assertEqual(session.act("我行動。").status, "committed")
            SaveGame(root).write(session, lock)
        self.assertEqual(read_save(self.base / "save")["zones"]["zone-a"]["turn"], 2)

    def test_a_session_that_only_reads_takes_no_memory_away(self):
        """The one that plays recorded a turn and has not saved it yet: a preview beside it holds the same store."""
        root = self.open_save()
        zone, lock = self.load("zone-a")
        memory = InMemoryStore(policy=TierPolicy({NPC: "COMPANION"}))
        game, session = SaveGame(root), self.session(zone, FIND_RELIC, memory=memory)
        game.start(session)
        self.assertEqual(session.act("翻找木箱。").status, "committed")
        game.write(session, lock)
        memory.record(MemoryEvent(NPC, 10, 2, "told", "utterance", "玩家說：「潮水要轉了。」"))
        held = memory.events(NPC)
        reader = SaveGame(root, lock_save=False)
        for ask in (reader.resume, lambda s, lock: reader.start(s)):
            with self.assertRaisesRegex(SaveError, "its memory must be too"):
                ask(self.session(zone, [], memory=another(memory)), lock)
        self.assertEqual(memory.events(NPC), held)
        with SqliteStore(root, policy=TierPolicy({NPC: "COMPANION"}), read_only=True) as shown:
            self.assertEqual(reader.resume(self.session(zone, [], memory=shown), lock), [])
        self.assertEqual(reader.resume(self.session(zone, []), lock), [])

    def test_a_session_in_doubt_is_written_by_nobody(self):
        root = self.open_save()
        zone, lock = self.load("zone-a")
        game, session = SaveGame(root), self.session(zone, FIND_RELIC + TIDE)
        game.start(session)
        self.assertEqual(session.act("翻找木箱。").status, "committed")
        game.write(session, lock)
        self.assertEqual(session.act("看看四周。").status, "committed")
        real_read, broken = SaveRoot.read_bytes, []

        def write(self_root, rel, data):
            if rel == "index.json":
                broken.append(1)
                raise OSError(28, "No space left on device")
            return real_write(self_root, rel, data)

        def read(self_root, rel, *args, **kw):
            if rel == "index.json" and broken:
                raise DOWN
            return real_read(self_root, rel, *args, **kw)
        real_write = SaveRoot.write_atomic
        with mock.patch.object(SaveRoot, "write_atomic", write), mock.patch.object(SaveRoot, "read_bytes", read), \
                self.assertRaises(SaveCommitUnknown):
            game.write(session, lock)
        held = read_save(self.base / "save")
        for other in (game, SaveGame(root)):
            with self.assertRaisesRegex(SaveError, "not known"):
                other.write(session, lock)
        self.assertEqual(read_save(self.base / "save"), held)
        other = SaveGame(root)
        other.resume(session, lock)
        other.write(session, lock)


# --------------------------------------------------------------------------- a save that cannot be seen


class UnseenSaveTests(TwoZoneCase):
    def test_a_save_that_cannot_be_looked_at_is_none_that_is_not_there(self):
        """zone-a and zone-b saved; the index cannot be looked at for a moment: it was written anew with zone-b alone, and
        zone-a's file swept away."""
        root = self.open_save()
        self.play_both(root)
        zone_b, lock_b = self.load("zone-b")
        game, session = SaveGame(root), self.session(zone_b, TIDE)
        game.resume(session, lock_b)
        self.assertEqual(session.act("看看潮時石。").status, "committed")
        held = save_files(self.base / "save")
        with unseen("index.json"):
            for ask in (game.exists, game.read, lambda: game.write(session, lock_b), lambda: game.start(self.session(zone_b, [])),
                        lambda: game.resume(session, lock_b)):
                with self.assertRaisesRegex(SaveError, "cannot be told"):
                    ask()
        self.assertEqual(save_files(self.base / "save"), held)
        game.write(session, lock_b)
        self.assertEqual(sorted(read_save(self.base / "save")["zones"]), ["zone-a", "zone-b"])

    def test_the_command_says_so(self):
        from theseed.cli import runtime
        root = self.open_save()
        self.play_relic(root)
        root.close()
        with unseen("index.json"):
            self.assertIsNone(runtime.saved_place(self.base / "save"))


class UnseenPlayersTests(QuickLocks):
    def test_players_who_cannot_be_listed_are_not_taken_for_none(self):
        """Nobody has played yet, so no commit mark misses them: the world would open without them."""
        self.make_world(memory=False).close()
        held = files_of(self.save_dir)
        with unseen("players"), self.assertRaisesRegex(SaveError, "players/ cannot be listed"):
            SharedWorld.open(self.zones, self.save_dir, memory=False)
        with unseen("world.json"), self.assertRaisesRegex(SaveError, "cannot be told"):
            SharedWorld.open(self.zones, self.save_dir, memory=False)
        with unseen("pack-change"), self.assertRaisesRegex(SaveError, "pack-change/ cannot be listed"):
            SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.assertEqual({n: d for n, d in files_of(self.save_dir).items() if n != ".lock"},
                         {n: d for n, d in held.items() if n != ".lock"})
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual(sorted(w.players), ["alice", "bob"])
        w.save.temps = True
        with unseen("players"), self.assertRaises(SaveError):
            w.save.sweep()                                                         # nor is anything said to be gone
        self.assertTrue(w.save.temps)
        w.save.sweep()

    def test_a_listing_of_what_is_not_there_is_empty_and_of_what_cannot_be_seen_is_an_error(self):
        with SaveRoot.open(self.base / "x", create=True) as root:
            self.assertEqual((root.listdir("a/b"), root.look("a/b"), root.look("a")), ([], None, None))
            root.write_atomic("f", b"")
            self.assertEqual(root.look("f"), "file")
            with unseen("f"):
                for ask in (root.look, root.kind, root.exists, root.listdir):
                    with self.assertRaises(OSError):
                        ask("f")


# --------------------------------------------------------------------------- what a host still owes a removal


class OwedRemovalTests(QuickLocks):
    def test_the_hosts_part_is_owed_over_any_number_of_starts(self):
        """The records of alice's turns could not be removed; the world is opened by something that knows of no such part."""
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        mark, records = w.committed_mark("alice"), {"alice": "her turns"}
        with self.assertRaises(OSError):
            w.remove_player("alice", records=mock.Mock(side_effect=OSError(28, "No space left on device")))
        w.close()
        for _ in range(2):
            w = SharedWorld.open(self.zones, self.save_dir, memory=False)
            self.assertEqual((w.removing, self.ledger("world.json")["commits"]), ({"alice"}, {"alice": mark}))
            self.assertTrue(any("PlayerRemoving" in note for note in w.notes), w.notes)
            for ask in (lambda: w.remove_player("alice"), lambda: w.add_player("alice", "阿石", "zone-a")):
                with self.assertRaises(PlayerRemoving):
                    ask()
            w.close()
        self.assertEqual(records, {"alice": "her turns"})
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, finish_removal=records.pop)
        self.addCleanup(w.close)
        self.assertEqual((records, w.removing, self.ledger("world.json")["commits"]), ({}, set(), {}))
        w.add_player("alice", "阿石", "zone-a")

    def test_one_begun_without_a_host_is_finished_without_one_and_one_begun_by_a_host_later_is_owed(self):
        for host in (False, True):
            with self.subTest(host=host):
                self.setUp()
                w = self.make_world(memory=False)
                with mock.patch.object(SaveRoot, "remove", side_effect=DOWN), self.assertRaises((OSError, SaveError)):
                    w.save.temps = True
                    w.remove_player("alice")
                self.assertNotIn("host_owes", self.ledger("players/alice.json"))
                if host:
                    w.close()
                    failing = mock.Mock(side_effect=OSError(28, "No space left on device"))
                    w = SharedWorld.open(self.zones, self.save_dir, memory=False, finish_removal=failing)
                    self.assertIs(self.ledger("players/alice.json")["host_owes"], True)
                w.close()
                w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(w.close)
                self.assertEqual(w.removing, {"alice"} if host else set())

    def test_a_file_that_says_it_otherwise_is_no_player_save(self):
        self.make_world(memory=False).close()
        path = self.save_dir / "players" / "alice.json"
        data = json.loads(path.read_text("utf-8"))
        for wrong in ({"host_owes": True}, {"host_owes": False, "removing": True}, {"host_owes": 1, "removing": True}):
            path.write_text(json.dumps({**data, **wrong}), "utf-8")
            with self.subTest(wrong), self.assertRaisesRegex(SaveError, "host_owes"):
                SharedWorld.open(self.zones, self.save_dir, memory=False)


# --------------------------------------------------------------------------- beside what a removal left


def one_file_for_two_cases():
    """A save on a file system that tells no two names apart by their case (Windows, macOS): a player's file is found by any
    spelling of its name, and written over by one that takes the name's new spelling with it."""
    real = {name: getattr(SaveRoot, name) for name in ("write_atomic", "read_bytes", "remove")}

    def there(root, rel: str) -> str:
        folder, _, name = rel.rpartition("/")
        names = [entry.name for entry in root.listdir(folder)] if folder == "players" else []
        return next((f"{folder}/{n}" for n in names if n.casefold() == name.casefold()), rel)

    def write(root, rel, data):
        if (old := there(root, rel)) != rel:
            real["remove"](root, old)
        real["write_atomic"](root, rel, data)
    return mock.patch.multiple(SaveRoot, write_atomic=write, read_bytes=lambda root, rel, **kw: real["read_bytes"](root, there(root, rel), **kw),
                               remove=lambda root, rel: real["remove"](root, there(root, rel)))


class Gaps:
    """The world lock of `w`, which does `meanwhile`, in a thread of its own and to its end, before the calling thread takes it for the
    `at`-th time from outside. `reached`: whether it came to that; `failure`: what `meanwhile` raised."""

    def __init__(self, w, at: int, meanwhile):
        self.lock, self.left, self.meanwhile, self.me, self.deep = w._state_lock, at, meanwhile, threading.get_ident(), 0
        self.reached, self.failure = False, None
        w._state_lock = self

    def _do(self) -> None:
        try:
            self.meanwhile()
        except Exception as failure:              # noqa: BLE001 - looked at by the test
            self.failure = failure

    def acquire(self) -> None:
        mine = threading.get_ident() == self.me
        if mine and not self.deep:
            if not self.left:
                self.reached = True
                thread = threading.Thread(target=self._do, daemon=True)
                thread.start(), thread.join(20)
            self.left -= 1
        self.lock.acquire()
        self.deep += mine

    def release(self) -> None:
        self.deep -= threading.get_ident() == self.me
        self.lock.release()

    def __enter__(self) -> None:
        self.acquire()

    def __exit__(self, *exc) -> None:
        self.release()


class LeftByARemovalTests(QuickLocks):
    """Beside what a removal that stopped left: a new player, another removal, a deletion of what the player said."""

    SECRET = "生鏽的鑰匙埋在燈塔下"
    TOLD = [plan("把祕密告訴老船家", ["老船家"], []), scene("你湊近老船家，低聲說了一句話。", ["老船家"], [("老船家", "我記住了。")])]

    def left(self, *, owed: bool, memory=False, line="我點亮燈籠。", told=LIT) -> SharedWorld:
        """A world opened over the save in which alice's removal stopped (`owed`: at the host's part), and could not be finished by the
        open either."""
        w = SharedWorld.create(self.zones, self.save_dir, memory=memory, pack_lock=self.lock)
        self.addCleanup(w.close)
        w.add_player("alice", "阿石", "zone-a"), w.add_player("bob", "小滿", "zone-b")
        self.assertEqual(w.act("alice", line, script(*told)).status, "committed")
        with mock.patch.object(SharedWorld, "_drop_player", side_effect=DOWN), self.assertRaises(OSError):
            w.remove_player("alice", records=mock.Mock(side_effect=DOWN) if owed else None)
        w.close()
        with mock.patch.object(SharedWorld, "_drop_player", side_effect=DOWN):
            w = SharedWorld.open(self.zones, self.save_dir, memory=memory)
        self.addCleanup(w.close)
        self.assertEqual((w.removing, set(w.players)), ({"alice"}, {"bob"}))
        return w

    def names(self) -> list[str]:
        return sorted(p.name for p in (self.save_dir / "players").iterdir())

    def test_an_id_that_differs_only_in_case_takes_nobodys_file(self):
        """On a file system of either kind: what is left of alice goes before Alice comes, or Alice does not come."""
        for blind in (False, True):
            for owed in (False, True):
                with self.subTest(blind=blind, owed=owed), one_file_for_two_cases() if blind else contextlib.nullcontext():
                    self.setUp()
                    w = self.left(owed=owed)
                    before = files_of(self.save_dir)
                    if owed:
                        with self.assertRaises(PlayerRemoving):
                            w.add_player("Alice", "新來的", "zone-a")
                        self.assertEqual(files_of(self.save_dir), before)
                        w.remove_player("alice", records=mock.Mock())
                    w.add_player("Alice", "新來的", "zone-a")
                    self.assertEqual((w.removing, self.names(), self.ledger("world.json")["commits"]), (set(), ["Alice.json", "bob.json"], {}))
                    self.assertEqual(w.act("Alice", "我看看。", script(*PLAIN)).status, "committed")
                    w.close()
                    again = SharedWorld.open(self.zones, self.save_dir, memory=False)
                    self.addCleanup(again.close)
                    self.assertEqual((set(again.players), again.players["Alice"].turns), ({"Alice", "bob"}, 1))

    def two_left(self, *owed: str) -> SharedWorld:
        """`left`, and beside alice another whose id differs from hers only in case, whose removal stopped too: only a file system that
        tells them apart holds both. `owed`: those the host still owes its part."""
        w = self.left(owed=False)
        w.close()
        alice = self.ledger("players/alice.json")
        for pid in ("alice", "alicE"):
            other = {**alice, "player_id": pid, "previous": None, **({"host_owes": True} if pid in owed else {})}
            (self.save_dir / "players" / f"{pid}.json").write_text(json.dumps(other), "utf-8")
        if len(self.names()) < 3:
            self.skipTest("this file system does not keep names that differ only in case apart")
        with mock.patch.object(SharedWorld, "_drop_player", side_effect=DOWN):
            w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual(w.removing, {"alice", "alicE"})
        return w

    def test_a_player_who_may_not_come_in_leaves_what_is_left_of_another_as_it_is(self):
        """Whatever refuses them is asked before anything goes: a name that is taken, a world that is full, a part the host owes one of two."""
        for why in ("name", "full", "first owed", "second owed"):
            for pid in ("alice", "Alice"):
                with self.subTest(why, pid=pid):
                    self.setUp()
                    w = self.two_left(*{"first owed": ["alicE"], "second owed": ["alice"]}.get(why, []))
                    before, layer = files_of(self.save_dir), w.layer
                    with mock.patch.object(shared_mod, "MAX_PLAYERS", 1 if why == "full" else 4096), \
                            self.assertRaises(PlayerRemoving if "owed" in why else SharedWorldError):
                        w.add_player(pid, "小滿" if why == "name" else "新來的", "zone-a")
                    self.assertEqual((files_of(self.save_dir), w.removing, set(w.players)), (before, {"alice", "alicE"}, {"bob"}))
                    self.assertIs(w.layer, layer)

    def test_a_player_who_comes_in_where_another_was_changes_all_of_it_or_nothing(self):
        """Each time the save is written, or read, while they are added, that fails: before it is done, or though it is done; or it is interrupted.
        They are in the world, and what was left is gone, or it is all as it was, to the byte, and they may be added again."""
        real = {name: getattr(SaveRoot, name) for name in ("write_atomic", "remove", "read_bytes")}
        cases = {"her own id": ("alice", False, 1), "another case": ("Alice", False, 1), "another case, one file": ("Alice", True, 1), "two": ("ALICE", False, 2),
                 "nobody's place": ("carol", False, 1)}
        (self.base / "case").mkdir()
        if (self.base / "CASE").exists():             # one file for two cases: nobody can have left two
            del cases["two"]
        for case, (pid, blind, many) in cases.items():
            for older, done, failure in itertools.product((False, True), (False, True), (DOWN, KeyboardInterrupt())):
                came = kept = 0
                for at in range(40):
                    with self.subTest(case, older=older, done=done, failure=failure, at=at), contextlib.ExitStack() as patches:
                        if blind:
                            patches.enter_context(one_file_for_two_cases())
                        self.setUp()
                        w = self.two_left() if many == 2 else self.left(owed=False)
                        w._world_older = older                     # (it writes world.json first then, whoever comes)
                        path = self.save_dir / "world.json"
                        path.write_bytes(path.read_bytes() + b"\n")   # as nobody here would write it
                        before, removing, commits, left = files_of(self.save_dir), set(w.removing), dict(w.layer.commits), [at]

                        def failing(name, ask):
                            def operation(root, *args, **options):
                                left[0] -= 1
                                if left[0] == -1 and not done:
                                    raise failure
                                said = ask(root, *args, **options)
                                if left[0] == -1:
                                    raise failure
                                return said
                            return operation
                        with contextlib.ExitStack() as broken:
                            for name in real:
                                broken.enter_context(mock.patch.object(SaveRoot, name, failing(name, getattr(SaveRoot, name))))
                            try:
                                w.add_player(pid, "新來的", "zone-a")
                                said = None
                            except (OSError, SaveError, KeyboardInterrupt) as caught:
                                said = caught
                        there = pid in w.players
                        self.assertIsNone(w.needs_reopen)
                        if there:
                            came += 1
                            self.assertEqual(w.removing, {"alice"} if pid == "carol" else set())
                            self.assertEqual(w.layer.commits, commits if pid == "carol" else {})
                            self.assertIn(f"{pid}.json", self.names())
                            self.assertEqual(len(self.names()), 3 if pid == "carol" else 2)
                        else:
                            kept += 1
                            self.assertEqual((files_of(self.save_dir), w.removing, w.layer.commits, w._world_older), (before, removing, commits, older))
                            w.add_player(pid, "新來的", "zone-a")
                        self.assertTrue(there or said is not None)
                        self.assertEqual(self.ledger("world.json")["commits"], w.layer.commits)
                        self.assertEqual(w.act(pid, "我看看。", script(*PLAIN)).status, "committed")
                        w.close()
                        again = SharedWorld.open(self.zones, self.save_dir, memory=False)
                        again.close()
                        self.assertEqual((set(again.players), again.players[pid].turns), ({"bob", pid}, 1))
                    if left[0] >= 0:
                        break
                self.assertLess(at, 39)
                self.assertGreater(came, 0)
                self.assertGreater(kept, -1 if case == "nobody's place" and done and not older else 0)     # (one write, and it was done)

    def test_what_cannot_be_put_back_is_a_removal_that_was_done(self):
        """The disk takes no more writes after her mark, or her file, went: this world goes by what the save holds, and so does the next open; and
        when that cannot be read, nobody plays on."""
        write, read = SaveRoot.write_atomic, SaveRoot.read_bytes
        for unreadable in (False, True):
            with self.subTest(unreadable=unreadable):
                self.setUp()
                w = self.left(owed=False)
                writes = []

                def writing(root, rel, data):
                    writes.append(rel)
                    if len(writes) > 1:
                        raise DOWN
                    write(root, rel, data)

                def reading(root, rel, **options):
                    if unreadable and len(writes) > 2:
                        raise DOWN
                    return read(root, rel, **options)
                with mock.patch.object(SaveRoot, "write_atomic", writing), mock.patch.object(SaveRoot, "read_bytes", reading), \
                        self.assertRaises(WorldNeedsReopen if unreadable else OSError):
                    w.add_player("Alice", "新來的", "zone-a")
                self.assertEqual((writes[:2], self.names()), (["world.json", "players/Alice.json"], ["bob.json"]))
                if not unreadable:
                    self.assertEqual((w.removing, w.layer.commits, w.needs_reopen), (set(), {}, None))
                    self.assertEqual(w.add_player("Alice", "新來的", "zone-a").name, "新來的")
                w.close()
                again = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(again.close)
                self.assertEqual((set(again.players), again.removing), ({"bob"} if unreadable else {"bob", "Alice"}, set()))

    def test_what_is_put_back_in_part_is_a_save_that_opens(self):
        """Her file is back, and the disk does not take world.json with her mark: the removal is where it was after its first write. (The other way
        round world.json would name somebody who has no file, and no open would take it.)"""
        w, write, writes = self.left(owed=False), SaveRoot.write_atomic, []

        def writing(root, rel, data):
            writes.append(rel)
            if len(writes) in (2, 4):
                raise DOWN
            write(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", writing), self.assertRaises(OSError):
            w.add_player("Alice", "新來的", "zone-a")
        self.assertEqual(writes, ["world.json", "players/Alice.json", "players/alice.json", "world.json"])
        self.assertEqual((self.names(), w.removing, w.layer.commits, w.needs_reopen), (["alice.json", "bob.json"], {"alice"}, {}, None))
        w.close()
        again = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(again.close)
        self.assertEqual((self.names(), again.removing), (["bob.json"], set()))

    def test_whatever_breaks_for_good_while_a_player_is_added_leaves_a_save_that_opens(self):
        """From each write or removal on, one of them, whichever, or each after it too, fails: of players/, of world.json, of one player's file, or of
        all; before it is done, or though it is done. After every single change the disk holds a save that opens (a process may end there), and
        this world goes by what the disk holds in the end."""
        real = {name: getattr(SaveRoot, name) for name in ("write_atomic", "remove")}
        self.setUp()
        (self.base / "case").mkdir()
        leaving = {"one": lambda: self.left(owed=False)}
        if not (self.base / "CASE").exists():
            leaving["two"] = self.two_marked
        broken = {"players/": lambda rel: rel.startswith("players/"), "world.json": lambda rel: rel == "world.json", "all": lambda rel: True,
                  "one of two": lambda rel: rel == "players/alicE.json", "the other": lambda rel: rel == "players/alice.json"}
        opened, ends = {}, set()

        def opens(files: dict) -> None:
            key = tuple(sorted(files.items()))
            if key in opened:
                return
            copy = self.base / f"copy-{len(opened)}"
            for rel, data in files.items():
                (copy / rel).parent.mkdir(parents=True, exist_ok=True)
                (copy / rel).write_bytes(data)
            world = SharedWorld.open(self.zones, copy, memory=False)
            world.close()
            opened[key] = set(world.players)
            self.assertEqual((world.removing, "bob" in world.players), (set(), True))
        for (many, leave), (what, hit), kinds, once, done, older in itertools.product(
                leaving.items(), broken.items(), (("write_atomic",), ("write_atomic", "remove")), (False, True), (False, True), (False, True)):
            for at in range(20):
                with self.subTest(many, broken=what, kinds=kinds, once=once, done=done, older=older, at=at):
                    self.setUp()
                    opened.clear()
                    w = leave()
                    w._world_older = older
                    before, left, seen = files_of(self.save_dir), [at], []

                    def failing(name, ask):
                        def operation(root, rel, *args):
                            fails = name in kinds and hit(rel)
                            if fails:
                                left[0] -= 1
                                fails = left[0] == -1 or left[0] < 0 and not once
                            if fails and not done:
                                raise DOWN
                            said = ask(root, rel, *args)
                            seen.append(files_of(self.save_dir))
                            if fails:
                                raise DOWN
                            return said
                        return operation
                    with contextlib.ExitStack() as patches:
                        for name, ask in real.items():
                            patches.enter_context(mock.patch.object(SaveRoot, name, failing(name, ask)))
                        try:
                            w.add_player("ALICE", "新來的", "zone-a")
                        except OSError:
                            pass
                    now, world = files_of(self.save_dir), self.ledger("world.json")
                    for files in [*seen, now]:
                        opens(files)
                    self.assertIsNone(w.needs_reopen)
                    self.assertEqual(world["commits"], w.layer.commits)
                    self.assertEqual({n.removesuffix(".json") for n in self.names()}, w.removing | set(w.players))
                    self.assertLessEqual(set(world["commits"]), w.removing | set(w.players))
                    ends.add("came in" if "ALICE" in w.players else "as it was" if now == before else (many, len(w.removing), len(world["commits"])))
                    if "ALICE" not in w.players:
                        w.add_player("ALICE", "新來的", "zone-a")
                    self.assertEqual(w.act("ALICE", "我看看。", script(*PLAIN)).status, "committed")
                    w.close()
                if left[0] >= 0:
                    break
            self.assertLess(at, 19)
        self.assertLessEqual({"came in", "as it was", ("one", 0, 0), ("one", 1, 0)}, ends)
        if "two" in leaving:                                          # one is back, and world.json names that one alone
            self.assertIn(("two", 1, 1), ends)

    def two_marked(self) -> SharedWorld:
        """`two_left`, both with a turn that world.json names."""
        w = self.two_left()
        w.close()
        world, mark = self.ledger("world.json"), "0" * 32
        world["commits"] = {"alice": mark, "alicE": mark}
        (self.save_dir / "world.json").write_text(json.dumps(world), "utf-8")
        with mock.patch.object(SharedWorld, "_drop_player", side_effect=DOWN):
            w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        return w

    def test_an_interrupt_between_the_file_and_the_world_leaves_nobody_the_world_knows_nothing_of(self):
        """The new player's file, or a move, is written, and the interrupt comes before this world has it: it goes by the file all the same."""
        w, came_in, first = self.left(owed=False), SharedWorld._came_in, [KeyboardInterrupt()]

        def interrupted(this, *args):
            if first:
                raise first.pop()
            return came_in(this, *args)
        with mock.patch.object(SharedWorld, "_came_in", interrupted), self.assertRaises(KeyboardInterrupt):
            w.add_player("Alice", "新來的", "zone-a")
        self.assertEqual((self.names(), set(w.players), w.removing, w.layer.commits), (["Alice.json", "bob.json"], {"Alice", "bob"}, set(), {}))
        self.assertEqual(w.act("Alice", "我看看。", script(*PLAIN)).status, "committed")

        class Players(dict):
            def __setitem__(self, pid, state):
                if first:
                    raise first.pop()
                super().__setitem__(pid, state)
        first.append(KeyboardInterrupt())
        w.players = Players(w.players)
        with self.assertRaises(KeyboardInterrupt):
            w.enter("Alice", "zone-b")
        self.assertEqual(self.ledger("players/Alice.json")["zone"], "zone-b")
        self.assertEqual(w.trim_history("Alice", keep=0).zone_id, "zone-b")           # the next change goes on from the file
        w.enter("Alice", "zone-a")
        self.assertEqual(w._unsettled, set())                                          # and one that is whole leaves nothing to be asked

    def test_an_interrupt_while_what_went_is_put_back_leaves_a_save_that_opens(self):
        """The new player's file cannot be written, and an interrupt comes in the middle of settling that, before or after each step of it: the
        world has to be opened again, or it is settled. What the others go on to do never writes a save that does not open."""
        steps = ("_is_there", "_put_back", "_came_in", "_gone")
        for name, after in itertools.product(steps, (False, True)):
            with self.subTest(name, after=after):
                self.setUp()
                w, real, put = self.left(owed=False), getattr(SharedWorld, name), SharedSave.write_player

                def refused(this, data, **kw):
                    if data["player_id"] == "Alice":
                        raise DOWN
                    return put(this, data, **kw)

                def stopped(this, *args):
                    if after:
                        real(this, *args)
                    raise KeyboardInterrupt
                with mock.patch.object(SharedSave, "write_player", refused), mock.patch.object(SharedWorld, name, stopped):
                    with contextlib.suppress(OSError, KeyboardInterrupt):
                        w.add_player("Alice", "新來的", "zone-a")
                with contextlib.suppress(WorldNeedsReopen):
                    self.assertEqual(w.act("bob", "我看看。", script(*PLAIN)).status, "committed")
                w.close()
                again = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(again.close)
                self.assertIn("bob", again.players)

    def test_the_place_of_what_is_left_of_a_player_is_theirs_who_comes_in_for_them(self):
        with mock.patch.object(shared_mod, "MAX_PLAYERS", 2):
            w = self.left(owed=False)
            w.add_player("Alice", "新來的", "zone-a")
            self.assertEqual(self.names(), ["Alice.json", "bob.json"])

    def test_a_save_with_a_player_beside_what_is_left_of_one_of_another_case_is_opened(self):
        """An earlier version could leave it, where the two are two files: the open finishes the removal, or says that it is owed; refused, the
        save would never be opened again, though nothing is wrong with it."""
        for owed in (False, True):
            with self.subTest(owed=owed):
                self.setUp()
                w = self.two_left("alice") if owed else self.two_left()
                w.close()
                live = {**self.ledger("players/alicE.json"), "removing": False, "commit": None}
                live.pop("host_owes", None)
                (self.save_dir / "players" / "alicE.json").write_text(json.dumps(live), "utf-8")
                w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(w.close)
                self.assertEqual((set(w.players), w.removing), ({"bob", "alicE"}, {"alice"} if owed else set()))
                w.remove_player("alice", records=mock.Mock()) if owed else None
                self.assertEqual(self.names(), ["alicE.json", "bob.json"])
                self.assertEqual(w.act("alicE", "我看看。", script(*PLAIN)).status, "committed")

    def test_a_world_that_is_full_is_opened_again_with_what_is_left_of_a_player(self):
        """Their file is one of those a world is opened with: one more player beside them, and no open would take the save."""
        with mock.patch.object(shared_mod, "MAX_PLAYERS", 2):
            w = self.left(owed=True)
            with self.assertRaisesRegex(SharedWorldError, "already holds 2 players"):
                w.add_player("carol", "小花", "zone-a")
            w.close()
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, finish_removal=mock.Mock())
            self.addCleanup(w.close)
            w.add_player("carol", "小花", "zone-a")
            self.assertEqual(self.names(), ["bob.json", "carol.json"])

    def test_a_removal_takes_whom_it_came_for_and_nobody_who_came_since(self):
        """Before each time the call takes the world lock, somebody else takes alice out and adds a new one of her id, or cannot, for she is
        held. What is left of her by a removal that stopped, and one who plays; the late call says that whom it came for is gone."""
        for left in (False, True):
            outcomes = set()
            for at in range(20):
                with self.subTest(left=left, at=at):
                    self.setUp()
                    w = self.left(owed=True) if left else self.make_world(memory=False)
                    late = mock.Mock()

                    def another():
                        w.remove_player("alice", records=mock.Mock())
                        w.add_player("alice", "新來的", "zone-a")
                        self.assertEqual(w.act("alice", "我看看。", script(*PLAIN)).status, "committed")
                    gaps = Gaps(w, at, another)
                    try:
                        w.remove_player("alice", records=late)
                        said = "removed"
                    except UnknownPlayer:
                        said = "unknown"
                    if not gaps.reached:
                        break
                    came = gaps.failure is None
                    self.assertEqual((said, late.called), ("unknown", False) if came else ("removed", True), gaps.failure)
                    self.assertEqual(("alice" in w.players, "alice" in self.ledger("world.json")["commits"], "alice.json" in self.names()), (came,) * 3)
                    outcomes.add(said)
                    w.close()
                    SharedWorld.open(self.zones, self.save_dir, memory=False).close()
            self.assertIn("unknown", outcomes)
            self.assertLess(at, 19)

    def test_what_a_player_said_is_deleted_though_their_removal_is_not_done(self):
        """Their removal stopped at the host's part, in the world that saw it, and in one opened since."""
        for opened in (False, True):
            with self.subTest(opened=opened):
                self.setUp()
                if opened:
                    w = self.left(owed=True, memory=None, line=f"我說：{self.SECRET}。", told=self.TOLD)
                else:
                    w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock)
                    self.addCleanup(w.close)
                    w.add_player("alice", "阿石", "zone-a")
                    self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", script(*self.TOLD)).status, "committed")
                    with self.assertRaises(OSError):
                        w.remove_player("alice", records=mock.Mock(side_effect=DOWN))
                    (self.save_dir / ("players/.seed-save-" + "0" * 16 + ".tmp")).write_text(self.SECRET, "utf-8")
                    w.save.temps = True
                    self.assertTrue(w.trim_history("alice", keep=0).removing)               # as a host does that deletes it all
                self.assertGreater(w.forget_player_memory("alice"), 0)
                self.assertEqual([name for name, data in files_of(self.save_dir).items() if self.SECRET.encode() in data], [])
                self.assertEqual(w.forget_player_memory("alice"), 0)
                with self.assertRaises(PlayerRemoving):                                     # and the removal is where it was
                    w.remove_player("alice")
                w.remove_player("alice", records=mock.Mock())
                self.assertEqual("alice" in self.ledger("world.json")["commits"], False)

    def test_a_deletion_is_not_done_over_the_head_of_a_turn_of_one_who_came_in_meanwhile(self):
        """Nobody has the id when the deletion is asked for. Before each time it takes the world lock, somebody comes in with it and plays, and
        what they said is to be remembered yet: either the deletion says that they are busy, or their turn does."""
        real, outcomes = Session.commit_memory, []
        for at in range(20):
            with self.subTest(at=at):
                self.setUp()
                w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock)
                self.addCleanup(w.close)
                reached, go, said = threading.Event(), threading.Event(), []

                def slow(session, notes):
                    reached.set()
                    go.wait(20)
                    return real(session, notes)

                def play():
                    try:
                        said.append(w.act("alice", f"我說：{self.SECRET}。", script(*self.TOLD)).status)
                    except PlayerBusy:
                        said.append("busy")
                    reached.set()

                def they_come():
                    w.add_player("alice", "阿石", "zone-a")
                    playing.start()
                    self.assertTrue(reached.wait(20))
                playing = threading.Thread(target=play, daemon=True)
                gaps = Gaps(w, at, they_come)
                with mock.patch.object(Session, "commit_memory", slow):
                    try:
                        deletion = w.forget_player_memory("alice")
                    except PlayerBusy:
                        deletion = "busy"
                    go.set()
                    if gaps.reached:
                        playing.join(20)
                self.assertIsNone(gaps.failure)
                if not gaps.reached:
                    self.assertEqual((deletion, w._player_locks), (0, {}))       # an id nobody has leaves nothing behind
                    break
                outcomes.append((deletion, *said))
                self.assertIn(outcomes[-1], (("busy", "committed"), (0, "busy"), (0, "committed")))
                self.assertIn("alice", w._player_locks)
                heard = any(self.SECRET in e.text for e in w.memory.events(NPC))
                self.assertEqual(heard, said == ["committed"])
                self.assertEqual(w.forget_player_memory("alice") > 0, heard)
                self.assertEqual(w.act("alice", "我看看。", script(*PLAIN)).status, "committed")
        self.assertLessEqual({("busy", "committed"), (0, "busy")}, set(outcomes))
        self.assertLess(at, 19)

    def test_a_deletion_that_waits_for_an_npcs_memory_holds_up_nobody_else(self):
        """The lock of what the boatman remembers of alice is somebody else's for a while: bob plays, the clock moves, carol comes in; and
        alice plays once it is done, whether she was in the world when it was asked for or came in since."""
        for there in (True, False):
            with self.subTest(there=there):
                self.setUp()
                w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock)
                self.addCleanup(w.close)
                w.add_player("alice", "阿石", "zone-a"), w.add_player("bob", "小滿", "zone-b")
                self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", script(*self.TOLD)).status, "committed")
                if not there:
                    w.remove_player("alice")
                waiting, removed, try_lock = threading.Event(), [], saves_mod._try_lock

                def tried(fd):
                    given = try_lock(fd)
                    if not given and threading.current_thread() is deleting:
                        waiting.set()
                    return given
                deleting = threading.Thread(target=lambda: removed.append(w.forget_player_memory("alice")), daemon=True)
                with SaveRoot.open(self.save_dir) as other, mock.patch.object(saves_mod, "_try_lock", tried):
                    with other.lock(f"memory/{NPC}/players/alice/.lock"):
                        deleting.start()
                        self.assertTrue(waiting.wait(10))
                        done = []
                        others = threading.Thread(target=lambda: done.extend((w.act("bob", "我看看。", script(*PLAIN)).status, w.advance_clock(5),
                                                                              w.add_player("carol", "小花", "zone-a").name)), daemon=True)
                        others.start(), others.join(5)
                        self.assertEqual(done, ["committed", None, "小花"])
                        if not there:
                            w.add_player("alice", "新來的", "zone-a")
                        for change in (lambda: w.act("alice", "我看看。", script(*PLAIN)), lambda: w.remove_player("alice"),
                                       lambda: w.forget_player_memory("alice")):
                            with self.assertRaises(PlayerBusy):
                                change()
                        self.assertTrue(deleting.is_alive())
                    deleting.join(20)
                self.assertGreater(removed[0], 0)
                self.assertEqual(w.act("alice", "我看看。", script(*PLAIN)).status, "committed")
                self.assertFalse(any(self.SECRET in e.text for e in w.memory.events(NPC)))

    def test_a_world_that_is_closed_waits_for_a_deletion_and_begins_none(self):
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock)
        self.addCleanup(w.close)
        w.add_player("alice", "阿石", "zone-a")
        self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", script(*self.TOLD)).status, "committed")
        real, closing = w._writing, []                            # closed after her file was seen to, before the memory is

        @contextlib.contextmanager
        def closed_before():
            if not closing and not w._state_lock._is_owned():
                closing.append(1)
                w.close()
            with real():
                yield
        w._writing = closed_before
        with self.assertRaises(WorldNeedsReopen):
            w.forget_player_memory("alice")
        self.assertEqual(closing, [1])
        again = SharedWorld.open(self.zones, self.save_dir)
        self.addCleanup(again.close)
        self.assertGreater(again.forget_player_memory("alice"), 0)

    def test_what_is_said_of_a_player_is_of_one_moment(self):
        """Before each time a question takes the world lock, alice is taken out, and in one case a new one of her id has played: the answer
        is that of before or that of after, whole, or that there is nobody; never a KeyError, nor the one's with the other's."""
        for ask in ("unseen_events", "visible_events", "flags_for", "committed_mark", "committed_view", "wait", "settle_player"):
            for anew in (False, True):
                for at in range(20):
                    with self.subTest(ask, anew=anew, at=at):
                        self.setUp()
                        w = self.make_world(memory=False)
                        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
                        question = lambda: getattr(w, ask)("alice", *([5] if ask == "wait" else []))      # noqa: E731
                        before = question()

                        def another():
                            w.remove_player("alice")
                            if anew:
                                w.add_player("alice", "新來的", "zone-b")
                                self.assertEqual(w.act("alice", "我看看。", script(*PLAIN)).status, "committed")
                        gaps = Gaps(w, at, another)
                        try:
                            answer = question()
                        except UnknownPlayer:
                            answer = UnknownPlayer
                        if not gaps.reached:
                            break
                        self.assertIsNone(gaps.failure)
                        try:
                            after = question()
                        except UnknownPlayer:
                            after = UnknownPlayer
                        self.assertIn(answer, (before, after))
                self.assertLessEqual(at, 1)                                    # all of it under one hold: there is no gap within

    def test_a_player_whose_file_was_written_is_in_the_world_whatever_the_write_says(self):
        """The file has its name, and then the write fails, or is interrupted: they are in the world, as the next open would find them, and
        count among its players. It was never written: they are not, and may be added again. It cannot be told: nobody plays on."""
        write, read = SaveRoot.write_atomic, SaveRoot.read_bytes
        for written, unreadable, failure in itertools.product((True, False), (False, True), (DOWN, KeyboardInterrupt())):
            with self.subTest(written=written, unreadable=unreadable, failure=failure), mock.patch.object(shared_mod, "MAX_PLAYERS", 3):
                self.setUp()
                w = self.make_world(memory=False)

                def writing(root, rel, data):
                    if rel != "players/carol.json" or written:
                        write(root, rel, data)
                    if rel == "players/carol.json":
                        raise failure

                def reading(root, rel, **kw):
                    if unreadable and rel == "players/carol.json":
                        raise DOWN
                    return read(root, rel, **kw)
                known = written and not unreadable
                with mock.patch.object(SaveRoot, "write_atomic", writing), mock.patch.object(SaveRoot, "read_bytes", reading):
                    if known and failure is DOWN:
                        self.assertEqual(w.add_player("carol", "小花", "zone-a").name, "小花")
                    else:
                        with self.assertRaises(WorldNeedsReopen if written and unreadable and failure is DOWN else type(failure)):
                            w.add_player("carol", "小花", "zone-a")
                self.assertEqual((("carol" in w.players), w.needs_reopen is not None), (known, written and unreadable))
                if known:
                    with self.assertRaisesRegex(SharedWorldError, "already holds 3 players"):
                        w.add_player("dave", "小戴", "zone-a")
                    self.assertEqual(w.act("carol", "我看看。", script(*PLAIN)).status, "committed")
                elif not written:
                    w.add_player("carol", "小花", "zone-a")
                else:
                    with self.assertRaises(WorldNeedsReopen):
                        w.add_player("dave", "小戴", "zone-a")
                w.close()
                again = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(again.close)
                self.assertEqual(set(again.players), {"alice", "bob", "carol"})


# --------------------------------------------------------------------------- an import


class ImportReviewTests(QuickLocks):
    def test_a_file_an_import_ended_in_goes_when_it_is_given_again(self):
        """A process that ended between writing a player's whole file and naming it."""
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        target = self.base / "shared"
        SharedWorld.import_save(self.zones, legacy, target, player_id="alice", name="阿石").close()
        whole = (target / "players" / "alice.json").read_bytes()
        (target / "world.json").unlink()
        (target / IMPORT_MARK).write_text("{}", "utf-8")
        temps = [target / "players" / ".seed-save-0123456789ab.tmp", target / ".seed-save-ba9876543210.tmp"]
        for path in temps:
            path.write_bytes(whole)
        with mock.patch.object(SaveRoot, "remove", side_effect=PermissionError(13, "Permission denied")), self.assertRaises(SaveError):
            SharedWorld.import_save(self.zones, legacy, target, player_id="alice", name="阿石")
        self.assertFalse((target / "world.json").exists())
        w = SharedWorld.import_save(self.zones, legacy, target, player_id="alice", name="阿石")
        self.addCleanup(w.close)
        self.assertEqual([path for path in temps if path.exists()], [])

    def test_each_zone_keeps_its_own_last_reply(self):
        """zone-b was played last; back in zone-a the story goes on from what was last said there."""
        legacy = self.base / "legacy"
        case = TwoZoneCase()
        case.pack, case.zone_a_dir, case.zone_b_dir, case.base = self.pack, self.pack / "zones/zone-a", self.pack / "zones/zone-b", self.base
        case.addCleanup = self.addCleanup
        with SaveRoot.open(self.base / "save", create=True) as root:
            case.play_both(root)
        (self.base / "save").rename(legacy)
        said = {zid: entry["world"]["last_reply"] for zid, entry in read_save(legacy)["zones"].items()}
        self.assertEqual((sorted(said), len(set(said.values()))), (["zone-a", "zone-b"], 2))
        w = SharedWorld.import_save(self.zones, legacy, self.save_dir, player_id="alice", name="阿石", memory=False, pack_lock=self.lock)
        self.assertEqual(w.players["alice"].last_replies, said)
        w.close()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock)
        self.addCleanup(w.close)
        w.enter("alice", "zone-a")
        self.assertEqual(w.players["alice"].last_replies["zone-a"], said["zone-a"])


# --------------------------------------------------------------------------- the zone beside the one that is played


class ZoneBesideTests(TwoZoneCase):
    def both(self) -> SaveRoot:
        """zone-a, then zone-b, saved in a pack that shares nothing."""
        self.share_nothing()
        root = self.open_save()
        self.play_both(root)
        return root

    def spoil(self, zone: str, how: str) -> Path:
        index = json.loads((self.base / "save" / "index.json").read_text("utf-8"))
        path = self.base / "save" / index["zones"][zone]["file"]
        if how == "gone":
            path.unlink()
        else:
            path.write_text("{" if how == "broken" else path.read_text("utf-8") + " ", "utf-8")
        return path

    def test_what_is_wrong_with_another_zones_file_stops_neither_a_resume_nor_a_write(self):
        for how in ("gone", "broken", "changed"):
            with self.subTest(how):
                self.setUp()
                root = self.both()
                path = self.spoil("zone-a", how)
                left = path.read_bytes() if path.exists() else None
                zone_b, lock_b = self.load("zone-b")
                game, session = SaveGame(root), self.session(zone_b, TIDE)
                notes = game.resume(session, lock_b)
                self.assertEqual(notes, ["the file of zone 'zone-a' cannot be read: it stays as it is, and that zone cannot be played"])
                self.assertEqual((session.turn, session.memory_turn_base), (1, 1))      # zone-a's turn counts
                self.assertEqual(session.act("看看潮時石。").status, "committed")
                before = json.loads((self.base / "save" / "index.json").read_text("utf-8"))["zones"]["zone-a"]
                game.write(session, lock_b)
                index = json.loads((self.base / "save" / "index.json").read_text("utf-8"))
                self.assertEqual((index["zones"]["zone-a"], index["zones"]["zone-b"]["turn"]), (before, 2))
                self.assertEqual(path.read_bytes() if path.exists() else None, left)
                self.assertEqual(game.turn, 3)
                zone_a, lock_a = self.load("zone-a")
                with self.assertRaisesRegex(SaveError, "zone-a"):                       # the zone itself is not played
                    SaveGame(root).resume(self.session(zone_a, []), lock_a)
                with self.assertRaises(SaveError):                                      # nor is the save read whole
                    game.read()

    def test_in_a_pack_that_shares_flags_every_zone_is_needed(self):
        root = self.open_save()
        self.play_both(root)
        self.spoil("zone-a", "broken")
        zone_b, lock_b = self.load("zone-b")
        with self.assertRaisesRegex(SaveError, "zone-a"):
            SaveGame(root).resume(self.session(zone_b, []), lock_b)
        self.share_nothing()                                                            # and one a shared flag of the index is of
        zone_b, lock_b = self.load("zone-b")
        with self.assertRaisesRegex(SaveError, "zone-a"):
            SaveGame(root).resume(self.session(zone_b, []), lock_b, accept_pack_change=True)

    def test_a_zone_that_can_be_read_is_held_to_what_it_was(self):
        root = self.both()
        zone_b, lock_b = self.load("zone-b")
        self.edit(self.zone_b_dir / "quests" / "quest-tide.md", ("潮時石上的刻痕", "潮時石上的舊刻痕"))
        with self.assertRaises(PackChanged):
            SaveGame(root).resume(self.session(self.load("zone-b")[0], []), self.load("zone-b")[1])
        self.assertEqual(SaveGame(root).resume(self.session(zone_b, []), lock_b), [])


# --------------------------------------------------------------------------- who may be publicly known


class PublicNpcEntranceTests(QuickLocks):
    def loaded(self) -> dict:
        """The zones of the pack, each loaded by itself, as a host may."""
        with PackRoot.open(self.pack) as root:
            return {zid: load_zone_at(self.pack / "zones" / zid, root) for zid in ("zone-a", "zone-b")}

    def test_a_host_that_loads_its_zones_itself_is_held_to_it_at_every_entrance(self):
        self.make_world(memory=False).close()
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        zones = self.loaded()
        SharedWorld.open(zones, self.save_dir, memory=False).close()
        card(self.pack / "zones" / "zone-a", "npc-gate", "守門人", requires=["lantern_lit"], public="true")
        zones = self.loaded()
        self.assertTrue(all(zone.valid for zone in zones.values()), [zone.errors for zone in zones.values()])
        held = files_of(self.save_dir)
        for ask in (lambda: SharedWorld(zones), lambda: SharedWorld.create(zones, self.base / "new"),
                    lambda: SharedWorld.open(zones, self.save_dir, memory=False),
                    lambda: SharedWorld.import_save(zones, legacy, self.base / "taken", player_id="alice", name="阿石")):
            with self.assertRaisesRegex(SharedWorldError, "publicly_known"):
                ask()
        self.assertEqual(files_of(self.save_dir), held)
        self.assertFalse((self.base / "new").exists() or (self.base / "taken").exists())
        with self.assertRaisesRegex(ValueError, "publicly_known"):
            zones_of_pack(self.pack)


# --------------------------------------------------------------------------- what a writer is told of the quests


class QuestsToldTests(QuickLocks):
    """What a writer reads it may say (RFC-0004 §2.4, §2.10): of a quest that waits for a flag it is told nothing, until the
    flag holds; and neither is the planner, whose words the writer reads, but what brings a flag about that may be set now:
    then what it writes of its own accord goes no further."""

    BODY = "白狼會在第三次鐘響時現身"

    def setUp(self):
        super().setUp()
        quests = self.pack / "zones" / "zone-a" / "quests"
        (quests / "quest-wolf.md").write_text(f"""---
quest_id: "q-wolf"
title: "霧裡的白狼"
type: "side_story"
zone_id: "zone-a"
recommended_level: 2
repeatable: false
prerequisites: ["lantern_lit"]
flag_rules:
  wolf_met:
    requires_flags: []
    trigger: "玩家照著燈影走進霧裡，見到白狼"
  wolf_named:
    requires_flags: ["wolf_met"]
    trigger: "玩家說出白狼的名字"
---

# 霧裡的白狼

{self.BODY}。

1. **見到它** → `world_flag.wolf_met = true`
2. **說出名字** → `world_flag.wolf_named = true`
""", "utf-8")
        self.zones, self.lock = zones_of_pack(self.pack)

    def asked(self, w, replies, action="我提著燈籠往前走。") -> tuple[str, str]:
        """(what the planner was sent, what the writer was sent) for one turn of alice's."""
        model = script(*replies)
        self.assertEqual(w.act("alice", action, model).status, "committed")
        first, last = model.calls[0], model.calls[-1]
        return contents(first["messages"]), contents(last["messages"])

    def test_a_quest_that_waits_is_told_to_nobody(self):
        w = self.make_world(memory=False)
        secrets = (self.BODY, "霧裡的白狼", "見到白狼", "說出白狼的名字", "q-wolf", "quest-wolf")
        planner, writer = self.asked(w, PLAIN)
        self.assertIn("玩家照著燈影走進霧裡，見到白狼", planner)            # the flag may be set now: what brings it about
        for words in (secrets[0], secrets[1], *secrets[3:]):
            self.assertNotIn(words, planner)
        for words in secrets:
            self.assertNotIn(words, writer)
        self.assertIn("harbor_bell_rung", writer)                                  # what does not wait is told as ever
        planner, writer = self.asked(w, LIT, "我點亮燈籠。")
        self.assertNotIn(self.BODY, writer)                                        # the flag holds from the next turn on
        planner, writer = self.asked(w, [plan("看看", [], []), scene("霧從堤外慢慢漫進來。")])
        for words in secrets[:3]:
            self.assertIn(words, writer)

    LEAK = "暗示白狼是兇手"

    def leaking(self, flags=(), on_stage=("老船家",)):
        planned = {**plan(self.LEAK, list(on_stage), list(flags)), "player_intent": "想知道" + self.LEAK}
        return [planned, scene("老船家望著霧，把繩子繞過木樁。", list(on_stage), [("老船家", "霧要散了。")] if on_stage else [])]

    def test_what_the_planner_says_of_it_reaches_nobody_then_or_later(self):
        """The planner was told what brings wolf_met about, and lets it out in the plan of a turn that does not: not the writer
        of it, no NPC who remembers it, and no planner or writer of a later turn reads that."""
        for memory in (False, None):
            with self.subTest(memory=memory):
                self.setUp()
                w = made(self, memory=memory)
                planner, writer = self.asked(w, self.leaking())
                self.assertNotIn(self.LEAK, writer)
                self.assertIn("老船家", writer)                                    # who is on stage, and how it moves, it is told
                for turn in range(2):
                    planner, writer = self.asked(w, talk(turn), f"我第 {turn} 次問老船家霧裡有什麼。")
                    self.assertNotIn(self.LEAK, planner + writer)
                self.assertFalse([name for name, data in files_of(self.save_dir).items() if self.LEAK.encode() in data])
                self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
                _, writer = self.asked(w, [{**p, **({"beat": "他想起那頭狼"} if "beat" in p else {})} for p in talk(3)], "我又問起霧。")
                self.assertIn("他想起那頭狼", writer)                              # nothing is held back: its words go on as ever

    def rules(self, *pairs) -> None:
        quest = self.pack / "zones" / "zone-a" / "quests" / "quest-wolf.md"
        text = quest.read_text("utf-8")
        for old, new in pairs:
            self.assertIn(old, text)
            text = text.replace(old, new)
        quest.write_text(text, "utf-8")
        self.zones, self.lock = zones_of_pack(self.pack)

    def test_a_flag_whose_rule_says_nothing_waits_with_its_quest(self):
        """`wolf_met: {}`: nobody is told what brings it about, so nobody may guess it from its name; and with nothing told that is
        to be kept back, what the planner writes goes on as ever."""
        self.rules(("""  wolf_met:
    requires_flags: []
    trigger: "玩家照著燈影走進霧裡，見到白狼"
  wolf_named:
    requires_flags: ["wolf_met"]
    trigger: "玩家說出白狼的名字"
""", "  wolf_met: {}\n  wolf_named: {}\n"))
        w = self.make_world(memory=False)
        planner, writer = self.asked(w, self.leaking(on_stage=()))
        self.assertNotIn("wolf_met", planner + writer)
        self.assertIn(self.LEAK, writer)
        meeting = [plan("走進霧裡", [], ["wolf_met"]), scene("霧裡有一雙眼睛看著你。")]
        result = w.act("alice", "我走進霧裡。", script(meeting[0], *meeting))
        self.assertEqual((result.status, result.flags_set, [n for n in result.notes if "wolf" in n]), ("committed", (), []))
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).flags_set, ("lantern_lit",))
        planner, _ = self.asked(w, [plan("看看", [], []), scene("霧從堤外慢慢漫進來。")])
        self.assertIn("wolf_met", planner)
        met = w.act("alice", "我走進霧裡。", script(plan("走進霧裡", [], ["wolf_met"]), scene("你撥開霧氣，腳下的砂石沙沙響。")))
        self.assertEqual(met.flags_set, ("wolf_met",))

    def test_a_flag_whose_rule_says_nothing_waits_for_who_its_quest_names(self):
        """Nothing is asked before the quest, but its title names somebody who is not there yet: it is told to nobody, and so its flag
        is offered to nobody, taken from nobody and set by nobody, until they are."""
        self.rules(('prerequisites: ["lantern_lit"]', "prerequisites: []"), ("""  wolf_met:
    requires_flags: []
    trigger: "玩家照著燈影走進霧裡，見到白狼"
  wolf_named:
    requires_flags: ["wolf_met"]
    trigger: "玩家說出白狼的名字"
""", "  wolf_met: {}\n"), ("2. **說出名字** → `world_flag.wolf_named = true`\n", ""))
        for zone, needs in (("zone-a", "lantern_lit"), ("zone-b", "zone-a/keepsake_received")):
            with self.subTest(zone):
                path = card(self.pack / "zones" / zone, "npc-wolf", "白狼", requires=[needs])
                self.zones, self.lock = zones_of_pack(self.pack)
                w = SharedWorld.create(self.zones, pack_lock=self.lock, memory=False)
                self.addCleanup(w.close)
                w.add_player("alice", "阿石", "zone-a")
                planner, writer = self.asked(w, PLAIN)
                self.assertNotIn("wolf_met", planner + writer)
                meeting = [plan("走進霧裡", [], ["wolf_met"]), scene("霧裡有一雙眼睛看著你。")]
                model = script(meeting[0], *meeting)
                result = w.act("alice", "我走進霧裡。", model)
                self.assertEqual((result.status, result.flags_set), ("committed", ()))
                self.assertNotIn("白狼", contents([m for call in model.calls for m in call["messages"]]) + result.render())
                turn = LIT if zone == "zone-a" else shared_tests.KEEPSAKE
                self.assertEqual(w.act("alice", "我行動。", script(*turn)).status, "committed")
                met = w.act("alice", "我走進霧裡。", script(plan("走進霧裡", [], ["wolf_met"]), scene("你撥開霧氣，腳下的砂石沙沙響。")))
                self.assertEqual(met.flags_set, ("wolf_met",))
                path.unlink()

    def test_a_flag_two_quests_declare_tells_of_neither_what_the_other_keeps(self):
        """One of them is told of, and brings it about; the title of the other names somebody who is not there: whoever writes of the
        flag is told of the first alone. With a trigger the other gives it, that is its words, and all there is of it."""
        for rule, told in (("  wolf_met: {}\n", None), ('  wolf_met:\n    trigger: "玩家見到牠"\n', "玩家見到牠")):
            with self.subTest(rule):
                self.setUp()
                self.rules(('prerequisites: ["lantern_lit"]', "prerequisites: []"), ("""  wolf_met:
    requires_flags: []
    trigger: "玩家照著燈影走進霧裡，見到白狼"
  wolf_named:
    requires_flags: ["wolf_met"]
    trigger: "玩家說出白狼的名字"
""", rule), ("2. **說出名字** → `world_flag.wolf_named = true`\n", ""))
                card(self.pack / "zones" / "zone-a", "npc-wolf", "白狼", requires=["lantern_lit"])
                quest = self.pack / "zones" / "zone-a" / "quests" / "quest-tracks.md"
                quest.write_text((quest.parent / "quest-wolf.md").read_text("utf-8").replace("霧裡的白狼", "沙上的腳印").replace("q-wolf", "q-tracks")
                                 .replace("flag_rules:\n" + rule, "").replace(self.BODY, "沙上有一串大腳印。"), "utf-8", newline="\n")
                self.zones, self.lock = zones_of_pack(self.pack)
                w = self.make_world(memory=False)
                model = script(plan(self.LEAK, [], ["wolf_met"]), scene("你撥開霧氣，腳下的砂石沙沙響。"))
                result = w.act("alice", "我沿著腳印走。", model)
                self.assertEqual(result.flags_set, ("wolf_met",))
                planner, writer = (contents(call["messages"]) for call in model.calls)
                self.assertIn("沙上的腳印", planner)
                self.assertIn("沙上的腳印", writer)
                self.assertNotIn("白狼", planner + writer.replace(self.LEAK, ""))
                self.assertNotIn(self.BODY, planner + writer)
                self.assertEqual("玩家見到牠" in writer, told is not None)

    def test_a_quest_without_a_title_is_called_by_its_file_and_judged_by_it(self):
        self.rules(('title: "霧裡的白狼"\n', ""), ('prerequisites: ["lantern_lit"]', "prerequisites: []"))
        for name, waits in (("quest-npc-ghost.md", True), ("quest-ghosts.md", False)):
            with self.subTest(name):
                quests = self.pack / "zones" / "zone-a" / "quests"
                next(path for path in quests.iterdir() if self.BODY in path.read_text("utf-8")).rename(quests / name)
                card(self.pack / "zones" / "zone-b", "npc-ghost", "幽靈", requires=["tide_bell_tolled"])
                self.zones, self.lock = zones_of_pack(self.pack)
                w = SharedWorld.create(self.zones, pack_lock=self.lock, memory=False)
                self.addCleanup(w.close)
                w.add_player("alice", "阿石", "zone-a")
                planner, writer = self.asked(w, PLAIN)
                self.assertEqual([self.BODY in planner, self.BODY in writer, "npc-ghost" in planner + writer], [not waits] * 2 + [False])

    def test_a_name_of_one_latin_letter_is_a_name_and_such_an_alias_is_none(self):
        for names, waits in ((("X", ()), True), (("間諜", ("X",)), False)):
            with self.subTest(names):
                self.setUp()
                card(self.pack / "zones" / "zone-b", "npc-one", names[0], requires=["tide_bell_tolled"], aliases=names[1])
                self.rules(('title: "霧裡的白狼"', 'title: "霧裡 X 的真相"'), ('prerequisites: ["lantern_lit"]', "prerequisites: []"))
                planner, writer = self.asked(self.make_world(memory=False), PLAIN)
                self.assertEqual(["X 的真相" in planner, "X 的真相" in writer], [not waits] * 2)

    def test_a_name_of_one_han_character_is_a_name(self):
        for names in ({"name": "零"}, {"name": "某人", "aliases": ["嵐"]}):
            with self.subTest(names):
                self.setUp()
                card(self.pack / "zones" / "zone-b", "npc-one", names["name"], requires=["tide_bell_tolled"], aliases=names.get("aliases", ()))
                said = (names.get("aliases") or [names["name"]])[0]
                self.rules(('title: "霧裡的白狼"', f'title: "霧裡的{said}"'), ('prerequisites: ["lantern_lit"]', "prerequisites: []"))
                w = self.make_world(memory=False)
                planner, writer = self.asked(w, PLAIN)
                self.assertNotIn(f"霧裡的{said}", planner + writer)
                w.layer.world_flags["zone-b"].add("tide_bell_tolled")
                planner, _ = self.asked(w, [plan("看看", [], []), scene("霧從堤外慢慢漫進來。")])
                self.assertIn(f"霧裡的{said}", planner)

    def test_a_refused_flag_is_said_by_what_refused_it(self):
        """A player reads the notes of a turn: not what a model wrote where a flag's name should be, nor the flag of a quest that waits."""
        w = self.make_world(memory=False)
        for proposed, noted, told in (("白狼是兇手", "未宣告", "海風吹過堤面，遠處傳來水聲。"), ("wolf_named", "條件不符", "一隻水鳥落在木樁上，抖了抖翅膀。"),
                                      ("harbor_bell_rung", "harbor_bell_rung（已成立）", "雲層裂開一道縫，石階慢慢亮起來。")):
            with self.subTest(proposed):
                w.layer.world_flags["zone-a"].add("harbor_bell_rung")
                turn = [plan("四處看看", [], [proposed]), scene(told)]
                result = w.act("alice", "我提著燈籠往前走。", script(turn[0], *turn))
                self.assertEqual((result.status, result.notes), ("committed", (f"（規劃提出的旗標不能成立（{noted}），本回合不成立任何旗標）",)))
                void = w.act("alice", "我提著燈籠往前走。", script({**turn[1], "set_flags": [proposed]}), plan=False)
                self.assertEqual((void.status, void.notes), ("discarded", (f"⛔ 守門拒絕（{noted}），本回合作廢",)))
                if noted != f"{proposed}（已成立）":
                    self.assertNotIn(proposed, result.render() + void.render())

    def test_the_commands_of_a_game_tell_no_more_than_its_turns(self):
        card(self.pack / "zones" / "zone-a", "npc-wolf", "灰毛", requires=["lantern_lit"])
        self.zones, self.lock = zones_of_pack(self.pack)
        session = Session(World(self.zones["zone-a"]), None)
        said = {command: handle_command(session, command) for command in ("/quests", "/npcs", "/flags")}
        self.assertNotIn("白狼", said["/quests"])
        self.assertNotIn("灰毛", said["/npcs"])
        self.assertNotIn("wolf", said["/flags"])
        for shown, command in ((self.zones["zone-a"].quests[0].meta["title"], "/quests"), ("老船家", "/npcs"), ("lantern_lit", "/flags")):
            self.assertIn(shown, said[command])
        session.world.flags.add("lantern_lit")
        for shown, command in (("霧裡的白狼", "/quests"), ("灰毛", "/npcs"), ("wolf_met", "/flags")):
            self.assertIn(shown, handle_command(session, command))

    def test_a_name_inside_a_word_is_no_name(self):
        card(self.pack / "zones" / "zone-b", "npc-ferry", "渡女", requires=["tide_bell_tolled"], aliases=["Rui", "A"])
        for title, waits in (("Ruins under the pier", False), ("A walk to the pier", False), ("What Rui saw", True)):
            with self.subTest(title):
                self.rules((next(line for line in (self.pack / "zones/zone-a/quests/quest-wolf.md").read_text("utf-8").splitlines()
                                 if line.startswith("title:")), f'title: "{title}"'))
                quest = next(q for q in self.zones["zone-a"].quests if q.path.name == "quest-wolf.md")
                worlds = {zid: World(zone) for zid, zone in self.zones.items()}
                worlds["zone-a"].join_pack(self.zones)
                worlds["zone-a"].flags.add("lantern_lit")
                self.assertEqual(quest_waits(worlds["zone-a"], quest), waits)

    def test_the_flag_a_turn_establishes_brings_what_it_needs_and_no_more(self):
        w = self.make_world(memory=False)
        _, writer = self.asked(w, [plan("走進霧裡", [], ["wolf_met"]), scene("霧裡有一雙眼睛看著你。")], "我走進霧裡。")
        self.assertIn("玩家照著燈影走進霧裡，見到白狼", writer)
        for words in (self.BODY, "說出白狼的名字"):
            self.assertNotIn(words, writer)

    def test_a_writer_that_proposes_the_flags_itself_is_told_which_there_are_and_of_no_quest_that_waits(self):
        w = self.make_world(memory=False)
        model = script({**PLAIN[1], "set_flags": []})
        self.assertEqual(w.act("alice", "我提著燈籠往前走。", model, plan=False).status, "committed")
        sent = contents(model.calls[0]["messages"])
        self.assertIn("wolf_met", sent)
        self.assertNotIn(self.BODY, sent)

    def test_somebody_of_any_zone_who_is_not_there_yet_is_named_to_nobody(self):
        """The wolf's card is zone-b's, the quest that names it zone-a's, where alice plays: told once the wolf may appear to
        her, by a flag of the world, by one of hers alone, or by a shared one, and by the very layers the turn began from."""
        for needs, brings, by in (("tide_bell_tolled", ("zone-b", "tide_bell_tolled"), "world"), ("tide_message_delivered", ("zone-b", "tide_message_delivered"), "alice"),
                                  ("zone-a/relic_found", ("zone-a", "relic_found"), "shared")):
            with self.subTest(needs=needs):
                self.setUp()
                card(self.pack / "zones" / "zone-b", "npc-wolf", "灰毛", requires=[needs], aliases=["白狼"])
                quest = self.pack / "zones" / "zone-a" / "quests" / "quest-wolf.md"
                quest.write_text(quest.read_text("utf-8").replace('prerequisites: ["lantern_lit"]', "prerequisites: []"), "utf-8")
                self.zones, self.lock = zones_of_pack(self.pack)
                w = self.make_world(memory=False)
                planner, writer = self.asked(w, PLAIN)
                self.assertNotIn(self.BODY, planner + writer)
                zone, flag = brings
                scope = World(self.zones[zone]).rule_scope(flag)
                for pid in ("bob", "alice"):                                       # bob first: a flag of his alone is not hers
                    if scope == "world":
                        w.layer.world_flags[zone].add(flag)
                    else:
                        w.players[pid].personal_flags.setdefault(zone, set()).add(flag)
                    if "/" in needs:
                        (w.layer.shared_flags if scope == "world" else w.players[pid].shared_flags).add(needs)
                    planner, writer = self.asked(w, [plan("看看", [], []), scene(f"霧從堤外慢慢漫進來，{pid}。")])
                    told = scope == "world" or pid == "alice"
                    self.assertEqual((self.BODY in planner, self.BODY in writer), (told, told))

    def test_a_title_that_names_somebody_who_is_not_there_yet_waits_too(self):
        card(self.pack / "zones" / "zone-a", "npc-wolf", "白狼", requires=["harbor_bell_rung"])
        quest = self.pack / "zones" / "zone-a" / "quests" / "quest-wolf.md"
        quest.write_text(quest.read_text("utf-8").replace('prerequisites: ["lantern_lit"]', "prerequisites: []"), "utf-8")
        self.zones, self.lock = zones_of_pack(self.pack)
        w = self.make_world(memory=False)
        _, writer = self.asked(w, PLAIN)
        self.assertNotIn(self.BODY, writer)
        self.assertEqual(w.act("alice", "我敲鐘。", script(*shared_tests.BELL)).status, "committed")
        _, writer = self.asked(w, [plan("看看", [], []), scene("霧從堤外慢慢漫進來。")])
        self.assertIn(self.BODY, writer)


if __name__ == "__main__":
    unittest.main()
