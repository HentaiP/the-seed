#!/usr/bin/env python3
"""What the review of the shared world and the saves found (RFC-0002 §2.6, RFC-0003 §2.1-§2.8, RFC-0004 §2.12): one
writer of a save for as long as it is open, a save that ends in doubt, whose file a player state is written to, an import
that spoils no other save, shared flags as the pack is now, what an older save's events and a refused turn leave of a
player's words, and what a write that stopped leaves on the disk.

    python sdk/python/tests/test_world_review.py
"""

from __future__ import annotations

import contextlib
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

import links  # noqa: E402,F401
from save_files import another, first_write, read_save, save_files  # noqa: E402
from test_known_npcs import card  # noqa: E402
from test_save import EXAMPLE, SCRIPT, TempPack  # noqa: E402
from test_save_v2 import DELIVER_MESSAGE, FIND_RELIC, TwoZoneCase  # noqa: E402
import test_shared_world as shared_tests  # noqa: E402
from test_shared_world import (BELL, BY_HEART, DELIVER, KEEPSAKE, LIT, PLAIN, RELIC, SHOW_KEEPSAKE, SharedCase,  # noqa: E402
                               as_before, plan, scene, script)

from theseed.cli import runtime  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.llm import FakeText  # noqa: E402
from theseed.memory import InMemoryStore, MemoryEvent, SqliteStore, TierPolicy  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session import save as save_mod  # noqa: E402
from theseed.session import shared as shared_mod  # noqa: E402
from theseed.session.engine import SessionHalted  # noqa: E402
from theseed.session.save import SAVE_LOCK, PackChanged, SaveCommitUnknown, SaveError, SaveGame  # noqa: E402
from theseed.session.shared import IMPORT_MARK, SharedSave, SharedWorld, SharedWorldError  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402

TIDE = [plan("看看潮時石", [], []), scene("石面濕亮，刻痕裡積著水。", [])]


# --------------------------------------------------------------------------- one writer of a single-player save


class OneWriterTests(TwoZoneCase):
    """RFC-0002 §2.6: one save has one writer at a time, and whoever writes it knows what it holds."""

    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(save_mod, "LOCK_WAIT", 0.05))

    def begun(self, root, zone="zone-a", script=FIND_RELIC, **kw):
        loaded, lock = self.load(zone)
        return SaveGame(root), self.session(loaded, script, **kw), lock

    def test_a_save_another_session_made_meanwhile_is_never_begun_again(self):
        """Two sessions looked at an empty directory; the first played and ended before the second took the lock."""
        policy = TierPolicy({"npc-harbor-keeper": "COMPANION"})
        memory = InMemoryStore(policy=policy)
        late_root = self.open_save()
        late, session, lock = self.begun(late_root, memory=memory)
        self.assertFalse(late.exists())
        first = self.open_save()
        self.play_relic(first)
        first.close()
        memory.record(MemoryEvent("npc-harbor-keeper", 10, 1, "told", "utterance", "玩家說：「潮水要轉了。」"))
        before = save_files(self.base / "save")
        with self.assertRaises(SaveError) as caught:
            late.start(session)
        self.assertIn("already there", str(caught.exception))
        self.assertEqual(save_files(self.base / "save"), before)
        self.assertEqual(len(memory.events("npc-harbor-keeper")), 1)               # its memory was not brought back to 0
        self.assertEqual(late.resume(session, lock), [])                           # it goes on from what is there
        self.assertEqual((session.turn, session.world.flags), (1, {"relic_found"}))

    def test_a_write_waits_for_nobody_and_goes_nowhere_while_another_session_holds_the_save(self):
        holder = self.open_save()
        self.play_relic(holder)
        before = save_files(self.base / "save")
        memory = InMemoryStore(policy=TierPolicy({"npc-harbor-keeper": "COMPANION"}))
        game, session, lock = self.begun(self.open_save(), memory=memory)
        self.assertEqual(session.act("翻找木箱。").status, "committed")
        memory.record(MemoryEvent("npc-harbor-keeper", 10, 9, "told", "utterance", "玩家說：「潮水要轉了。」"))
        with self.assertRaises(SaveError) as caught:
            game.resume(session, lock)
        self.assertIn("in use", str(caught.exception))
        with self.assertRaisesRegex(SaveError, "has no save"):
            game.write(session, lock)
        self.assertEqual(save_files(self.base / "save"), before)
        self.assertEqual(len(memory.events("npc-harbor-keeper")), 1)               # nor was its memory touched
        holder.close()
        with self.assertRaisesRegex(SaveError, "has no save"):                      # given back: it holds what this one never saw
            game.write(session, lock)
        self.assertEqual(save_files(self.base / "save"), before)
        self.assertEqual(game.resume(session, lock)[1:], [])                        # (the memory of what was not saved goes)
        game.write(session, lock)
        with self.assertRaises(SaveError):
            SaveGame(self.open_save()).hold()

    def test_of_two_games_on_one_root_the_last_that_took_the_save_writes(self):
        root = self.open_save()
        old, first, lock = self.begun(root)
        old.start(first)
        self.assertEqual(first.act("翻找木箱。").status, "committed")
        old.write(first, lock)
        new, second, _ = self.begun(root, script=TIDE)
        new.resume(second, lock)
        self.assertEqual(second.act("看看四周。").status, "committed")
        new.write(second, lock)
        before = save_files(self.base / "save")
        with self.assertRaises(SaveError) as caught:
            old.write(first, lock)                                                 # it would put turn 1 back over turn 2
        self.assertIn("taken this save over", str(caught.exception))
        self.assertEqual(save_files(self.base / "save"), before)
        self.assertEqual(read_save(self.base / "save")["zones"]["zone-a"]["turn"], 2)

    def test_a_save_opened_to_be_read_is_not_written(self):
        root = self.open_save()
        self.play_relic(root)
        root.close()
        before = save_files(self.base / "save")
        for resumed in (True, False):
            with self.subTest(resumed=resumed):
                reader = self.open_save()
                game = SaveGame(reader, lock_save=False)
                _, session, lock = self.begun(reader)
                if resumed:
                    game.resume(session, lock)
                with self.assertRaises(SaveError) as caught:
                    game.write(session, lock)
                self.assertIn("read only", str(caught.exception))
        self.assertEqual(save_files(self.base / "save"), before)


class SaveInDoubtTests(TwoZoneCase):
    """RFC-0002 §2.6: a write whose outcome is unknown ends this session's play until the save is read from disk."""

    @contextlib.contextmanager
    def index_that_fails(self):
        """index.json can neither be replaced nor read back."""
        real_write, real_read = SaveRoot.write_atomic, SaveRoot.read_bytes
        broken = []

        def write(root, rel, data):
            if rel == "index.json":
                broken.append(1)
                raise OSError(28, "No space left on device")
            return real_write(root, rel, data)

        def read(root, rel, *args, **kw):
            if rel == "index.json" and broken:
                raise OSError(5, "I/O error")
            return real_read(root, rel, *args, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", write), mock.patch.object(SaveRoot, "read_bytes", read):
            yield

    def in_doubt(self):
        """zone-a saved, then the first turn of zone-b, whose save ends in doubt."""
        root = self.open_save()
        self.play_relic(root)
        zone_b, lock = self.load("zone-b")
        session = self.session(zone_b, DELIVER_MESSAGE + TIDE)
        game = SaveGame(root)
        game.resume(session, lock)
        self.assertEqual(session.act("把銅盤對上潮時石。").status, "committed")
        with self.index_that_fails(), self.assertRaises(SaveCommitUnknown):
            game.write(session, lock)
        return game, session, lock

    def test_a_zone_never_saved_begins_again_as_it_was_before_anything_was_played(self):
        game, session, lock = self.in_doubt()
        fresh = World(session.world.zone, seed=1).snapshot()
        self.assertNotEqual(session.world.snapshot(), fresh)
        self.assertEqual(game.resume(session, lock), [])
        self.assertEqual((session.turn, session.world.snapshot(), session.history), (0, fresh, []))
        self.assertEqual(session.world.shared_flags, {"zone-a/relic_found"})       # what zone-a committed
        self.assertEqual(session.act("把銅盤對上潮時石。").status, "committed")
        game.write(session, lock)
        data = read_save(self.base / "save")["zones"]["zone-b"]
        self.assertEqual((data["turn"], data["world"]["minute"]), (1, 10))         # one turn's minutes, not two

    def test_the_very_first_save_that_never_came_to_be_is_begun_again(self):
        """Nothing is on the disk: there is no save to resume, so `start` puts the session back to before it played."""
        zone_a, lock = self.load("zone-a")
        session = self.session(zone_a, FIND_RELIC + FIND_RELIC)
        fresh = session.world.snapshot()
        game = SaveGame(self.open_save())
        game.start(session)
        self.assertEqual(session.act("我翻找木箱。").status, "committed")
        with self.index_that_fails(), self.assertRaises(SaveCommitUnknown):
            game.write(session, lock)
        self.assertFalse(game.exists())
        with self.assertRaises(SaveError):
            game.resume(session, lock)
        game.start(session)
        self.assertEqual((session.turn, session.world.snapshot(), session.history), (0, fresh, []))
        self.assertEqual(session.act("我翻找木箱。").status, "committed")
        game.write(session, lock)
        self.assertEqual(read_save(self.base / "save")["zones"]["zone-a"]["turn"], 1)

    def test_until_then_neither_a_turn_nor_a_wait_nor_a_write(self):
        game, session, lock = self.in_doubt()
        before, minute = save_files(self.base / "save"), session.world.minute
        for act in (lambda: session.act("看看四周。"), lambda: session.advance(5)):
            with self.assertRaises(SessionHalted):
                act()
        with self.assertRaises(SaveError):
            game.write(session, lock)
        self.assertEqual((save_files(self.base / "save"), session.world.minute), (before, minute))
        game.resume(session, lock)
        self.assertEqual(session.advance(5), [])
        game.write(session, lock)


class PlayRaceTests(TempPack):
    def test_seed_play_asks_whether_there_is_a_save_once_it_holds_it(self):
        """Another play made the save, and ended, after this one opened the directory: it is resumed, not begun again."""
        zone, lock = self.load()
        real, raced = SaveGame.hold, []

        def hold(game):
            if not raced:
                raced.append(1)
                with SaveRoot.open(self.base / "save", create=True) as root:
                    other = SaveGame(root)
                    session = Session(World(zone, seed=5, start_minute=25), FakeText([{"reply": r} for r in SCRIPT[:4]]),
                                      minutes_per_turn=10)
                    other.start(session)
                    session.act("點燈。")
                    session.act("小芮你好。")
                    other.write(session, lock)
            return real(game)
        actions = self.base / "actions.txt"
        actions.write_text("燈桿在哪？\n", encoding="utf-8")
        ap = runtime.build_parser()
        args = ap.parse_args(["--zone", str(self.zone_dir), "--pack-root", str(self.pack), "--base-url", "http://127.0.0.1:9/v1",
                              "--model", "m", "--script", str(actions), "--minutes-per-turn", "10"])
        args.save, args.accept_pack_change = self.base / "save", False         # what `seed play --save` gives
        out, err = io.StringIO(), io.StringIO()
        model = FakeText([{"reply": r} for r in SCRIPT[4:]])
        with mock.patch.object(SaveGame, "hold", hold), mock.patch.object(runtime, "OpenAICompatible", return_value=model), \
                contextlib.redirect_stdout(out), contextlib.redirect_stderr(err):
            self.assertEqual(runtime.run(args, ap), 0, err.getvalue())
        self.assertIn("（讀取存檔：已進行 2 回合", out.getvalue())
        self.assertEqual(read_save(self.base / "save")["zones"]["zone-001"]["turn"], 3)

    def test_seed_play_on_a_save_in_use_says_so(self):
        ap = runtime.build_parser()
        actions = self.base / "actions.txt"
        actions.write_text("", encoding="utf-8")
        args = ap.parse_args(["--zone", str(self.zone_dir), "--pack-root", str(self.pack), "--base-url", "http://127.0.0.1:9/v1",
                              "--model", "m", "--script", str(actions)])
        args.save = self.base / "save"
        with SaveRoot.open(self.base / "save", create=True) as holder:
            SaveGame(holder).hold()
            err = io.StringIO()
            with mock.patch.object(save_mod, "LOCK_WAIT", 0.05), contextlib.redirect_stderr(err):
                self.assertEqual(runtime.run(args, ap), 2)
        self.assertIn("the save cannot be resumed: the save is in use by another session", err.getvalue())


# --------------------------------------------------------------------------- one world of a shared save


def files_of(directory: Path) -> dict[str, bytes]:
    """Every file below a directory but the lock files (they are empty)."""
    return {p.relative_to(directory).as_posix(): p.read_bytes() for p in sorted(directory.rglob("*"))
            if p.is_file() and p.name != SAVE_LOCK}


class QuickLocks(SharedCase):
    def setUp(self):
        super().setUp()
        self.enterContext(mock.patch.object(shared_mod, "LOCK_WAIT", 0.05))


class OneWorldTests(QuickLocks):
    """A world that may write is the only one over its save, for as long as it is open: two would each take back what the
    other committed (RFC-0003 §2.7: what a world holds in memory is what its save holds)."""

    HOLD = ("import sys\nfrom theseed.session.shared import SharedSave\n"
            "SharedSave.open(sys.argv[1]).hold()\nprint('held', flush=True)\nsys.stdin.readline()\n")

    def test_a_second_world_over_the_save_is_refused_until_the_first_is_closed(self):
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        before = files_of(self.save_dir)
        for again in (lambda: SharedWorld.open(self.zones, self.save_dir, memory=False),
                      lambda: SharedWorld(self.zones, save=SharedSave(w.save.root)),
                      lambda: SaveGame(SaveRoot.open(self.save_dir)).hold()):
            with mock.patch.object(save_mod, "LOCK_WAIT", 0.05), self.assertRaises(SaveError) as caught:
                again()
            self.assertIn("in use", str(caught.exception))
            self.assertNotIn("alice", str(caught.exception))
        self.assertEqual(files_of(self.save_dir), before)
        self.assertEqual(w.act("bob", "我四處看看。", script(*PLAIN)).status, "committed")      # the first plays on
        w.close()
        reopened = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(reopened.close)
        self.assertEqual((reopened.layer.turn, reopened.players["alice"].turns, reopened.players["bob"].turns), (2, 1, 1))
        self.assertEqual(reopened.players["alice"].personal_flags, {"zone-a": {"lantern_lit"}})

    def test_a_world_that_is_made_or_imported_holds_its_save_too(self):
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        w = SharedWorld.import_save(self.zones, legacy, self.base / "shared", player_id="alice", memory=False)
        self.addCleanup(w.close)
        with self.assertRaises(SaveError):
            SharedWorld.open(self.zones, self.base / "shared", memory=False)
        holder = SaveRoot.open(self.base / "empty", create=True)                     # a play session that wrote nothing yet
        self.addCleanup(holder.close)
        SaveGame(holder).hold()
        for made in (lambda: SharedWorld.create(self.zones, self.base / "empty"),
                     lambda: SharedWorld.import_save(self.zones, legacy, self.base / "empty", player_id="alice")):
            with self.assertRaises(SaveError):
                made()
            self.assertEqual(files_of(self.base / "empty"), {})

    def test_an_open_that_is_refused_or_a_world_that_ended_in_doubt_lets_go(self):
        w = self.make_world(memory=False)
        w.close()
        with self.assertRaises(RuntimeError):
            SharedWorld.open(self.zones, self.save_dir, memory=False, verify=mock.Mock(side_effect=RuntimeError))
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        with mock.patch.object(SharedSave, "write_world", side_effect=OSError(5, "I/O error")), \
                mock.patch.object(SharedSave, "read_world", side_effect=OSError(5, "I/O error")), \
                self.assertRaises(shared_mod.CommitUnknown):
            w.act("alice", "我點亮燈籠。", script(*LIT))
        w.close()                                                                    # as a server opens its world again
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual(w.players["alice"].turns, 0)

    def test_a_save_is_read_and_a_directory_judged_with_the_lock_held(self):
        """What was looked at before the lock was given may be another world's doing by then."""
        self.make_world(memory=False).close()
        real, held = SharedSave.read_world, []

        def read(save):
            held.append(save.root.holds_lock(SAVE_LOCK))
            return real(save)
        with mock.patch.object(SharedSave, "read_world", read):
            SharedWorld.open(self.zones, self.save_dir, memory=False).close()
        self.assertEqual(held, [True])
        hold = SharedSave.hold
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        for label, make in (("created", lambda place: SharedWorld.create(self.zones, place)),
                            ("imported", lambda place: SharedWorld.import_save(self.zones, legacy, place, player_id="alice"))):
            place, raced = self.base / label, []

            def late(save):                                                          # another world is made there just before
                if not raced:
                    raced.append(1)
                    other = SharedWorld.create(self.zones, place, memory=False)
                    other.add_player("bob", "小滿", "zone-a")
                    other.close()
                    raced.append(files_of(place))
                return hold(save)
            with self.subTest(label), mock.patch.object(SharedSave, "hold", late):
                with self.assertRaises(SharedWorldError):
                    make(place)
                self.assertEqual(files_of(place), raced[1])

    def test_a_process_that_ends_lets_go_however_it_ends(self):
        self.make_world(memory=False).close()
        sources = os.pathsep.join(str(p) for p in sorted(HERE.parent.glob("*/src")))
        child = subprocess.Popen([sys.executable, "-B", "-c", self.HOLD, str(self.save_dir)], stdin=subprocess.PIPE,
                                 stdout=subprocess.PIPE, text=True, env={**os.environ, "PYTHONPATH": sources})
        try:
            self.assertEqual(child.stdout.readline().strip(), "held")
            with self.assertRaises(SaveError):
                SharedWorld.open(self.zones, self.save_dir, memory=False)
        finally:
            child.kill()
            child.wait(10)
            child.stdin.close()
            child.stdout.close()
        SharedWorld.open(self.zones, self.save_dir, memory=False).close()


class ImportPlaceTests(QuickLocks):
    """RFC-0002 §2.6: an import changes no single-player save, and no directory that is not its own."""

    def imported(self, legacy, target):
        return SharedWorld.import_save(self.zones, legacy, target, player_id="alice", name="阿石")

    def test_a_directory_that_holds_a_single_player_save_is_no_place_for_a_world(self):
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        other = self.base / "other"                                                  # another save, of the same NPC
        shutil.copytree(legacy, other, ignore=shutil.ignore_patterns("*.lock"))
        link = self.base / "link"
        link.symlink_to(legacy, target_is_directory=True)
        before = files_of(legacy)
        self.assertTrue(any(name.startswith("memory/") for name in before))
        for label, target in (("the source itself", legacy), ("the source by another path", link), ("another save", other)):
            with self.subTest(label):
                with self.assertRaises(SharedWorldError) as caught:
                    self.imported(legacy, target)
                self.assertIn("index.json" if target == other else "single-player save's own", str(caught.exception))
                self.assertEqual((files_of(legacy), files_of(other)), (before, before))
        shutil.rmtree(other / "memory")
        with self.assertRaises(SharedWorldError) as caught:
            SharedWorld.create(self.zones, other)
        self.assertIn("single-player save", str(caught.exception))
        begun = self.base / "begun"                                                  # an import stopped at its first step
        begun.mkdir()
        (begun / IMPORT_MARK).write_text("{}", encoding="utf-8")
        with self.assertRaises(SharedWorldError) as caught:
            SharedWorld.create(self.zones, begun)
        self.assertIn("import that stopped", str(caught.exception))

    def test_an_import_of_a_save_that_is_refused_leaves_nothing_in_the_directory(self):
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        index = json.loads((legacy / "index.json").read_text(encoding="utf-8"))
        index["zones"]["zone-a"]["sha256"] = "sha256:" + "0" * 64
        (legacy / "index.json").write_text(json.dumps(index), encoding="utf-8")
        with self.assertRaises(SaveError):
            self.imported(legacy, self.base / "shared")
        self.assertEqual(list((self.base / "shared").iterdir()), [])

    def test_what_no_import_left_is_not_written_over(self):
        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        target = self.base / "shared"
        self.imported(legacy, target).close()
        (target / "world.json").unlink()                                             # a world whose world.json was lost
        before = files_of(target)
        with self.assertRaises(SharedWorldError) as caught:
            self.imported(legacy, target)
        self.assertIn("no import that stopped", str(caught.exception))
        self.assertEqual(files_of(target), before)

    def test_an_import_stopped_at_any_write_is_done_by_giving_it_again(self):
        class Stopped(BaseException):
            pass

        legacy = shared_tests.ImportSaveTests.build_legacy_save(self)
        source = files_of(legacy)

        def state(target):
            return {name: data for name, data in files_of(target).items() if data and not name.endswith("/version")}
        self.imported(legacy, self.base / "whole").close()
        whole = state(self.base / "whole")
        self.assertNotIn(IMPORT_MARK, whole)
        stops = begun_empty = begun = 0
        for point in itertools.count():
            target, left = self.base / f"shared-{point}", [point]

            def stopping(name):
                real = getattr(SaveRoot, name)

                def run(root, *args):
                    if root.path == target:
                        left[0] -= 1
                        if left[0] == -1:
                            raise Stopped
                    return real(root, *args)
                return mock.patch.object(SaveRoot, name, run)
            with stopping("write_atomic"), stopping("append"), stopping("mkdir"), stopping("remove"):
                try:
                    self.imported(legacy, target).close()
                except Stopped:
                    stops += 1
            if left[0] >= 0:
                break
            with self.subTest(point=point):
                if (target / "world.json").exists():                                 # only its mark was left to take away
                    SharedWorld.open(self.zones, target).close()
                elif set(files_of(target)) <= {".lock"}:                             # nothing of it is there yet: a place like
                    other = self.base / f"made-{point}"                              # any other, for a world as well
                    shutil.copytree(target, other, ignore=shutil.ignore_patterns("*.lock"))
                    SharedWorld.create(self.zones, other).close()
                    self.assertIn("world.json", files_of(other))
                    self.imported(legacy, target).close()
                    begun_empty += 1
                else:
                    before = files_of(target)
                    with self.assertRaisesRegex(SharedWorldError, "directory of its own"):       # no world is made over it
                        SharedWorld.create(self.zones, target)
                    self.assertEqual(files_of(target), before)
                    self.imported(legacy, target).close()
                    begun += 1
                self.assertEqual(state(target), whole)
        self.assertGreater(stops, 10)
        self.assertTrue(begun_empty and begun > 5, (begun_empty, begun))
        self.assertEqual(files_of(legacy), source)


# --------------------------------------------------------------------------- opening a shared save


class RollbackIdentityTests(QuickLocks):
    def test_a_rollback_never_becomes_another_players_file(self):
        """alice's first turn never reached world.json, and the state she goes back to names bob: nothing is opened, and
        nobody's file is written; her own goes back to her own."""
        w = self.make_world(memory=False)
        self.assertEqual(w.act("bob", "我敲響潮鐘。", script(*shared_tests.TIDE_BELL)).status, "committed")
        world = (self.save_dir / "world.json").read_bytes()
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        w.close()
        (self.save_dir / "world.json").write_bytes(world)
        path = self.save_dir / "players" / "alice.json"
        good = path.read_bytes()
        data = json.loads(good)
        data["previous"]["player_id"] = "bob"
        path.write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        before = files_of(self.save_dir)
        with self.assertRaises(SaveError) as caught:
            SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.assertIn("not a state of the same player", str(caught.exception))
        self.assertNotIn("bob", str(caught.exception))
        self.assertEqual(files_of(self.save_dir), before)
        path.write_bytes(good)
        bob = (self.save_dir / "players" / "bob.json").read_bytes()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual((w.players["alice"].turns, w.players["bob"].turns), (0, 1))
        self.assertEqual(self.ledger("players/alice.json")["player_id"], "alice")
        self.assertEqual((self.save_dir / "players" / "bob.json").read_bytes(), bob)


class AcrossVersionsTests(QuickLocks):
    def test_the_world_of_the_version_before_is_put_back_one_turn_later(self):
        """RFC-0003 §2.7: one turn may be rolled back, also when the world.json put back is older than the days it keeps:
        no player's file says them any more, so each zone's day counts as handled, and is not consolidated twice."""
        for left in ("every player written anew", "bob's file still older"):
            with self.subTest(left):
                self.setUp()
                w = self.make_world(players=[("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")])
                w.advance_clock(24 * 60)
                for player, turn in (("alice", LIT), ("bob", PLAIN)):
                    self.assertEqual(w.act(player, "我動手去做。", script(*turn)).status, "committed")
                w.advance_clock(24 * 60)
                w.close()
                world = self.ledger("world.json")
                for entry in world["zones"].values():
                    del entry["consolidated_day"]
                old_world = json.dumps(world, ensure_ascii=False)
                (self.save_dir / "world.json").write_text(old_world, encoding="utf-8")
                old = {}
                for pid, day in (("alice", 2), ("bob", 1)):
                    path = self.save_dir / "players" / f"{pid}.json"
                    old[pid] = json.dumps(as_before(json.loads(path.read_text(encoding="utf-8")), {"zone-a": day}),
                                          ensure_ascii=False)
                    path.write_text(old[pid], encoding="utf-8")
                w = SharedWorld.open(self.zones, self.save_dir, memory=False)            # as it is kept now
                self.assertEqual(w.layer.consolidated_days["zone-a"], 2)
                self.assertEqual(w.act("alice", "我敲響銅鐘。", script(*BELL)).status, "committed")
                w.close()
                (self.save_dir / "world.json").write_text(old_world, encoding="utf-8")
                if left.startswith("bob"):
                    (self.save_dir / "players" / "bob.json").write_text(old["bob"], encoding="utf-8")
                w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.addCleanup(w.close)
                self.assertEqual((w.layer.turn, w.players["alice"].turns, w.players["bob"].turns), (2, 1, 1))
                self.assertEqual(w.players["alice"].personal_flags, {"zone-a": {"lantern_lit"}})
                self.assertEqual(w.layer.consolidated_days, {"zone-a": 2, "zone-b": 2})
                self.assertEqual(w.act("alice", "我敲響銅鐘。", script(*BELL)).status, "committed")


class SharedFlagsAsThePackIsNowTests(QuickLocks):
    """RFC-0002 §2.6, RFC-0003 §2.1: which flags are shared is worked out at every open, in every layer."""

    def setUp(self):
        super().setUp()
        self.now = self.zones, self.lock
        old = self.base / "old-pack"                   # the version before: nothing shared, no reference between zones
        shutil.copytree(self.pack, old)
        manifest = old / "world-pack.yaml"
        text = manifest.read_text(encoding="utf-8")
        manifest.write_text(text[:text.index("shared_flags:\n")], encoding="utf-8")
        quest = old / "zones" / "zone-b" / "quests" / "quest-tide.md"
        text = quest.read_text(encoding="utf-8")
        for ref in ("zone-a/relic_found", "zone-a/keepsake_received"):
            self.assertIn(ref, text)
            text = text.replace(f'"{ref}"', "")
        quest.write_text(text, encoding="utf-8")
        self.before = zones_of_pack(old)

    def played_before(self, *more) -> None:
        """alice took the keepsake, then found the relic (every player's), as the pack was before."""
        self.zones, self.lock = self.before
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我收下信物。", script(*KEEPSAKE)).status, "committed")
        self.assertEqual(w.act("alice", "我翻找木箱。", script(*RELIC)).status, "committed")
        for player, turn in more:
            w.enter(player, "zone-b")
            self.assertEqual(w.act(player, "我行動。", script(*turn)).status, "committed")
        self.assertEqual((w.layer.shared_flags, w.players["alice"].shared_flags), (set(), set()))
        w.close()
        self.zones, self.lock = self.now

    def opened(self, **kw):
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True, **kw)
        self.addCleanup(w.close)
        return w

    def test_a_flag_established_before_the_pack_shared_it_is_shared_and_excludes(self):
        self.played_before()
        w = self.opened()
        alice = w.players["alice"]
        self.assertEqual((w.layer.shared_flags, alice.shared_flags), ({"zone-a/relic_found"}, {"zone-a/keepsake_received"}))
        self.assertEqual(alice.previous["shared_flags"], ["zone-a/keepsake_received"])
        self.assertEqual(w.players["bob"].shared_flags, set())
        self.assertIn("shared flag zone-a/relic_found is now shared: it is added", w.notes)
        self.assertTrue(any("shared flags of 1 player(s)" in note for note in w.notes), w.notes)
        self.assertFalse(any("alice" in note or "keepsake" in note for note in w.notes), w.notes)
        self.assertEqual(w.act("bob", "我把銅盤對上潮時石。", script(*DELIVER)).status, "committed")
        w.enter("alice", "zone-b")
        self.assertEqual(w.act("alice", "我只憑記憶報潮時。", script(*shared_tests.refused(BY_HEART))).flags_set, ())
        self.assertEqual(w.act("alice", "我拿出潮紋貝殼。", script(*SHOW_KEEPSAKE)).status, "committed")
        self.assertEqual(self.ledger("players/alice.json")["shared_flags"], ["zone-a/keepsake_received"])
        self.assertEqual(self.ledger("world.json")["shared_flags"], ["zone-a/relic_found"])

    def test_a_move_that_failed_reads_the_file_back_the_same_way(self):
        self.played_before()
        w = self.opened()
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "No space left on device")), \
                self.assertRaises(OSError):
            w.enter("alice", "zone-b")
        self.assertEqual((w.players["alice"].zone_id, w.players["alice"].shared_flags),
                         ("zone-a", {"zone-a/keepsake_received"}))

    def test_what_the_pack_makes_exclusive_after_a_player_has_both_is_refused_and_said(self):
        self.played_before(("alice", BY_HEART))
        before = files_of(self.save_dir)
        with self.assertRaises(SaveError) as caught:
            self.opened()
        self.assertIn("zone-a/keepsake_received", str(caught.exception))
        self.assertIn("excludes", str(caught.exception))
        self.assertNotIn("alice", str(caught.exception))
        self.assertEqual(files_of(self.save_dir), before)

    def test_a_flag_the_pack_no_longer_shares_leaves_the_lists_and_the_world_opens(self):
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我收下信物。", script(*KEEPSAKE)).status, "committed")
        self.assertEqual(w.act("alice", "我翻找木箱。", script(*RELIC)).status, "committed")
        w.close()
        self.zones, self.lock = self.before
        w = self.opened()
        self.assertEqual((w.layer.shared_flags, w.players["alice"].shared_flags), (set(), set()))
        self.assertEqual(w.players["alice"].personal_flags, {"zone-a": {"keepsake_received"}})
        self.assertIn("shared flag zone-a/relic_found is no longer shared: it is dropped", w.notes)
        w.enter("alice", "zone-b")
        self.assertEqual(w.act("alice", "我只憑記憶報潮時。", script(*BY_HEART)).status, "committed")


class FlagsThePackNoLongerDeclaresTests(QuickLocks):
    """RFC-0002 §2.6: accepting a pack change drops the flags a zone no longer declares, also in a shared world."""

    RELIC_BLOCK = """  relic_found:
    requires_flags: []
    scope: "world"
    trigger: "玩家在舊燈塔工具間的落灰木箱裡找到那只刻著潮時刻度的銅盤"
"""
    KEEPSAKE_BLOCK = """  keepsake_received:
    requires_flags: []
    trigger: "老船家把一枚刻著潮紋的貝殼信物交給玩家"
"""

    def pack_with(self, *, manifest=(), zone_a=(), zone_b=()):
        """The zones and the lock of the pack with each (old, new) of its files put in."""
        new = Path(tempfile.mkdtemp(prefix="new-", dir=self.base)) / "pack"
        shutil.copytree(self.pack, new)
        for rel, edits in (("world-pack.yaml", manifest), ("zones/zone-a/quests/quest-lighthouse.md", zone_a),
                           ("zones/zone-b/quests/quest-tide.md", zone_b)):
            text = (new / rel).read_text(encoding="utf-8")
            for old, replacement in edits:
                self.assertIn(old, text)
                text = text.replace(old, replacement)
            (new / rel).write_text(text, encoding="utf-8", newline="\n")      # (as it was, but for the edits, on Windows too)
        return zones_of_pack(new)

    def without_bell_and_lantern(self):
        return self.pack_with(zone_a=[
            ("""  harbor_bell_rung:
    scope: "world"
    requires_flags: []
    trigger: "玩家敲響港邊那座很久沒有響過的銅鐘"
  lantern_lit:
    requires_flags: []
    trigger: "玩家點亮自己帶來的燈籠"
""", ""), (" → `world_flag.harbor_bell_rung = true`", ""), (" → `world_flag.lantern_lit = true`", "")])

    def owned_by_zone_b(self):
        return self.pack_with(
            manifest=[('owner: "zone-a"', 'owner: "zone-b"')],
            zone_a=[(self.RELIC_BLOCK, ""), (self.KEEPSAKE_BLOCK, ""), ('["relic_found"]', '["zone-b/relic_found"]'),
                    (" → `world_flag.relic_found = true`", ""), (" → `world_flag.keepsake_received = true`", "")],
            zone_b=[("zone-a/relic_found", "relic_found"), ("zone-a/keepsake_received", "keepsake_received"),
                    ("flag_rules:\n", "flag_rules:\n" + self.RELIC_BLOCK + self.KEEPSAKE_BLOCK),
                    ("4. **出示信物**", "4. **找出銅盤** → `world_flag.relic_found = true`\n"
                                       "5. **收下信物** → `world_flag.keepsake_received = true`\n6. **出示信物**")])

    def played(self, *turns) -> None:
        w = self.make_world(memory=False)
        for player, turn in turns:
            self.assertEqual(w.act(player, "我行動。", script(*turn)).status, "committed")
        w.close()

    def open_with(self, pack, accept=True, **kw) -> SharedWorld:
        zones, lock = pack
        w = SharedWorld.open(zones, self.save_dir, memory=False, pack_lock=lock, accept_pack_change=accept, **kw)
        self.addCleanup(w.close)
        return w

    def flags_on_disk(self) -> tuple:
        world, alice = self.ledger("world.json"), self.ledger("players/alice.json")
        return ({zid: entry["world_flags"] for zid, entry in world["zones"].items()},
                *({zid: held for zid, held in state["personal_flags"].items() if held} for state in (alice, alice["previous"])))

    def test_a_flag_taken_out_of_the_pack_leaves_every_layer_and_the_world_opens(self):
        self.played(("alice", LIT), ("alice", BELL), ("bob", shared_tests.TIDE_BELL))
        self.assertEqual(self.flags_on_disk(), ({"zone-a": ["harbor_bell_rung"], "zone-b": ["tide_bell_tolled"]},
                                                {"zone-a": ["lantern_lit"]}, {"zone-a": ["lantern_lit"]}))
        pack, before = self.without_bell_and_lantern(), files_of(self.save_dir)
        with self.assertRaises(PackChanged):
            self.open_with(pack, accept=False)
        self.assertEqual(files_of(self.save_dir), before)
        w = self.open_with(pack)
        self.assertEqual(w.notes[:3], ["world flag zone-a/harbor_bell_rung is no longer declared: it is dropped",
                                       "1 player(s) held personal flags that are no longer declared in zone-a: they are dropped",
                                       "the world pack changed since this save: changed: zones/zone-a/quests/quest-lighthouse.md"])
        self.assertFalse(any("alice" in note or "lantern" in note for note in w.notes), w.notes)
        self.assertEqual(w.layer.world_flags, {"zone-a": set(), "zone-b": {"tide_bell_tolled"}})
        self.assertEqual(self.flags_on_disk(), ({"zone-a": [], "zone-b": ["tide_bell_tolled"]}, {}, {}))     # written
        self.assertEqual(w.act("alice", "我翻找木箱。", script(*RELIC)).status, "committed")
        w.close()
        w = self.open_with(pack, accept=False)                  # accepted once: every file is of the new pack
        self.assertEqual((w.notes, w.players["alice"].turns), ([], 3))

    def test_a_shared_flag_whose_owner_changed_is_established_anew_in_its_new_zone(self):
        self.played(("alice", KEEPSAKE), ("alice", RELIC))
        w = self.open_with(self.owned_by_zone_b())
        self.assertEqual((w.layer.world_flags, w.layer.shared_flags), ({"zone-a": set(), "zone-b": set()}, set()))
        alice = w.players["alice"]
        self.assertEqual((alice.personal_flags.get("zone-a", set()), alice.shared_flags, alice.previous["shared_flags"]),
                         (set(), set(), []))
        self.assertIn("world flag zone-a/relic_found is no longer declared: it is dropped", w.notes)
        self.assertIn("shared flag zone-a/relic_found is no longer shared: it is dropped", w.notes)
        self.assertEqual(w.act("bob", "我把銅盤對上潮時石。", script(*shared_tests.refused(DELIVER))).flags_set, ())
        self.assertEqual(w.act("bob", "我找到銅盤。", script(*RELIC)).flags_set, ("relic_found",))
        self.assertEqual(w.layer.shared_flags, {"zone-b/relic_found"})
        self.assertEqual(w.act("bob", "我把銅盤對上潮時石。", script(*DELIVER)).status, "committed")

    def test_a_player_rolled_back_to_the_state_before_loses_it_there_too(self):
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        world = (self.save_dir / "world.json").read_bytes()
        self.assertEqual(w.act("alice", "我看看。", script(*PLAIN)).status, "committed")
        w.close()
        (self.save_dir / "world.json").write_bytes(world)                    # her second turn never reached the world
        w = self.open_with(self.without_bell_and_lantern())
        self.assertEqual((w.players["alice"].turns, w.players["alice"].personal_flags.get("zone-a", set())), (1, set()))
        self.assertIn("1 player(s) held personal flags that are no longer declared in zone-a: they are dropped", w.notes)
        self.assertEqual(self.ledger("players/alice.json")["personal_flags"], {"zone-a": []})

    def test_what_was_dropped_is_written_before_the_new_lock_is(self):
        """bob's file cannot be written: the change is not accepted (his flag would be refused under the new lock), and
        the next open that accepts it finishes."""
        self.played(("alice", LIT))
        w = self.open_with((self.zones, self.lock))
        w.enter("bob", "zone-a")
        self.assertEqual(w.act("bob", "我也點燈籠。", script(plan("照著點燈籠", [], ["lantern_lit"]),
                                                       scene("第二盞燈籠也亮了，兩團光挨在一起。"))).status, "committed")
        w.close()
        pack, lock, real = self.without_bell_and_lantern(), self.ledger("world.json")["pack"], SharedSave.write_player

        def full(save, data):
            if data["player_id"] == "bob":
                raise OSError(28, "No space left on device")
            return real(save, data)
        with mock.patch.object(SharedSave, "write_player", full), self.assertRaises(OSError):
            self.open_with(pack)
        self.assertEqual(self.ledger("world.json")["pack"], lock)
        with self.assertRaises(PackChanged):
            self.open_with(pack, accept=False)
        w = self.open_with(pack)
        self.assertEqual([w.players[pid].personal_flags.get("zone-a", set()) for pid in ("alice", "bob")], [set(), set()])
        w.close()
        self.assertEqual(self.open_with(pack, accept=False).notes, [])

    def two_with_lanterns(self) -> dict[str, bytes]:
        """alice and bob each with a flag the next pack drops, now and in the state before; their files as they are."""
        self.played(("alice", LIT), ("alice", PLAIN))
        w = self.open_with((self.zones, self.lock))
        w.enter("bob", "zone-a")
        for turn in (LIT, PLAIN):
            self.assertEqual(w.act("bob", "我也做一樣的事。", script(*turn)).status, "committed")
        w.close()
        return {name: data for name, data in files_of(self.save_dir).items() if name.endswith(".json")}

    def with_a_zone_more(self):
        """`without_bell_and_lantern`, and a zone no save of before knows."""
        zones, _ = self.without_bell_and_lantern()
        pack = zones["zone-a"].root
        shutil.copytree(pack / "zones" / "zone-b", pack / "zones" / "zone-c")
        for path in (pack / "zones" / "zone-c").rglob("*.*"):
            path.write_text(path.read_text("utf-8").replace('"zone-b"', '"zone-c"').replace("q-b-tide", "q-c-tide"), "utf-8")
        return zones_of_pack(pack)

    def as_an_older_save(self) -> None:
        """The save as the version before the world layer kept the days wrote it."""
        world = self.ledger("world.json")
        days = {zid: entry.pop("consolidated_day") for zid, entry in world["zones"].items()}
        (self.save_dir / "world.json").write_text(json.dumps(world, ensure_ascii=False), "utf-8")
        for pid in ("alice", "bob"):
            player = as_before(self.ledger(f"players/{pid}.json"), days)
            (self.save_dir / "players" / f"{pid}.json").write_text(json.dumps(player, ensure_ascii=False), "utf-8")

    def test_a_change_that_stops_at_any_write_takes_nothing_from_anybody(self):
        """RFC-0002 §2.6, RFC-0003 §2.7: until world.json holds the new lock the save is one of the pack before, and every
        player has all they had, and so has the world: with the pack of before, and with the new one given again. The new
        pack drops a flag of each player and one of the world, and has a zone more; the save is of this version or of one
        before. Stopped by a disk that is full, by one that fails from then on, and by a process that ends."""
        for older, how in itertools.product((False, True), ("once", "from then on", "ended")):
            for stop in range(1, 12):
                with self.subTest(older=older, how=how, stop=stop):
                    self.setUp()
                    self.two_with_lanterns()
                    w = self.open_with((self.zones, self.lock))
                    self.assertEqual(w.act("bob", "我敲鐘。", script(*BELL)).status, "committed")
                    w.close()
                    if older:
                        self.as_an_older_save()
                    before = {name: data for name, data in files_of(self.save_dir).items() if name.endswith(".json")}
                    pack, real, calls = self.with_a_zone_more(), SaveRoot.write_atomic, []

                    def write(root, rel, data):
                        calls.append(rel)
                        if len(calls) == stop or len(calls) > stop and how != "once":
                            raise KeyboardInterrupt if how == "ended" else OSError(28, "No space left on device")
                        return real(root, rel, data)
                    with mock.patch.object(SaveRoot, "write_atomic", write):
                        try:
                            self.open_with(pack).close()
                        except (OSError, KeyboardInterrupt):
                            pass
                    if stop > 6 or len(calls) < stop:
                        break
                    self.assertEqual(files_of(self.save_dir)["world.json"], before["world.json"])        # not a byte of it
                    w = self.open_with((self.zones, self.lock), accept=False)           # the pack of before
                    self.assertEqual(w.layer.world_flags, {"zone-a": {"harbor_bell_rung"}, "zone-b": set()})
                    for pid in ("alice", "bob"):
                        self.assertEqual(w.players[pid].personal_flags["zone-a"], {"lantern_lit"})
                        self.assertEqual(w.players[pid].previous["personal_flags"]["zone-a"], ["lantern_lit"])
                    w.close()
                    now = files_of(self.save_dir)
                    if not older:
                        self.assertEqual({name: now[name] for name in before}, before)
                    self.assertFalse([name for name in now if name.startswith(shared_mod.CHANGE_DIR)])
                    w = self.open_with(pack)                                              # and the change, given again
                    self.assertEqual([w.players[p].personal_flags.get("zone-a", set()) for p in ("alice", "bob")], [set(), set()])
                    self.assertEqual(w.layer.world_flags, {"zone-a": set(), "zone-b": set(), "zone-c": set()})
                    w.close()
                    self.assertEqual(self.open_with(pack, accept=False).notes, [])
            self.assertGreaterEqual(stop, 7)               # two kept, the record, two written, the world's: each was stopped at

    def stopped_half_way(self) -> dict[str, bytes]:
        """The change given up with alice's file written over and bob's not, nothing put back; the files of before."""
        before, pack = self.two_with_lanterns(), self.without_bell_and_lantern()
        real, calls = SaveRoot.write_atomic, []

        def write(root, rel, data):
            calls.append(rel)
            if len(calls) > 4:
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", write), self.assertRaises(OSError):
            self.open_with(pack)
        self.assertNotEqual(files_of(self.save_dir)["players/alice.json"], before["players/alice.json"])
        return before

    def test_what_was_kept_and_cannot_be_told_for_certain_stays_and_opens_no_world(self):
        """Alice's flag is nowhere else: a record or a copy that is not as it was written is no reason to go on without it."""
        where = Path(shared_mod.CHANGE_DIR)
        record = where / shared_mod.CHANGE_RECORD

        def change(edit):
            def run(path):
                data = json.loads((path / record).read_text("utf-8"))
                edit(data)
                (path / record).write_text(json.dumps(data), "utf-8")
            return run
        alice = lambda data: data["players"]["alice"]                                                  # noqa: E731
        spoiled = {
            "null": change(lambda d: alice(d).update(written=None)), "gone": change(lambda d: alice(d).pop("written")),
            "another type": change(lambda d: alice(d).update(kept=5)), "another digest": change(lambda d: alice(d).update(written="0" * 64)),
            "another world": change(lambda d: d.update(world="0" * 64)), "a player left out": change(lambda d: d["players"].pop("alice")),
            "no sum": change(lambda d: d.pop("sum")), "another schema": change(lambda d: d.update(schema="x")),
            "no JSON": lambda path: (path / record).write_text("{", "utf-8"), "no record": lambda path: (path / record).unlink(),
            "no copy": lambda path: (path / where / "alice.json").unlink(),
            "another copy": lambda path: (path / where / "alice.json").write_bytes((path / where / "alice.json").read_bytes() + b" ")}
        for label, spoil in spoiled.items():
            with self.subTest(label):
                self.setUp()
                self.stopped_half_way()
                spoil(self.save_dir)
                held = {name: data for name, data in files_of(self.save_dir).items() if name != ".lock"}
                for pack, accept in (((self.zones, self.lock), False), (self.without_bell_and_lantern(), True)):
                    with self.assertRaisesRegex(SaveError, "pack-change/") as refused:
                        self.open_with(pack, accept=accept)
                    self.assertNotIn("alice", str(refused.exception))
                self.assertEqual({name: data for name, data in files_of(self.save_dir).items() if name != ".lock"}, held)

    def test_what_an_earlier_change_kept_never_brings_a_flag_back(self):
        """The pack is changed and what was kept cannot be removed; the pack of before is accepted again: not while that is
        there, and once it is gone the flag is still to be established anew."""
        self.two_with_lanterns()
        pack, real = self.without_bell_and_lantern(), SaveRoot.remove

        def stuck(root, rel):
            if rel.startswith(shared_mod.CHANGE_DIR):
                raise PermissionError(13, "Permission denied")
            return real(root, rel)
        with mock.patch.object(SaveRoot, "remove", stuck):
            self.open_with(pack).close()
            self.open_with(pack, accept=False).close()                                  # played on as it is
            with self.assertRaisesRegex(SaveError, "no other is accepted"):
                self.open_with((self.zones, self.lock))
        for _ in range(2):
            w = self.open_with((self.zones, self.lock))
            self.assertEqual([w.players[p].personal_flags.get("zone-a", set()) for p in ("alice", "bob")], [set(), set()])
            w.close()

    def test_a_failed_change_that_was_put_back_leaves_no_words_beside(self):
        self.two_with_lanterns()
        real, failed = SaveRoot.write_atomic, []

        def write(root, rel, data):
            if rel == "players/bob.json" and not failed:
                failed.append(1)
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", write), self.assertRaises(OSError):
            self.open_with(self.without_bell_and_lantern())
        self.assertEqual([name for name in files_of(self.save_dir) if name.startswith(shared_mod.CHANGE_DIR)], [])

    def test_a_change_given_again_at_once_starts_from_what_they_had(self):
        before, pack = self.two_with_lanterns(), self.without_bell_and_lantern()
        real, calls = SaveRoot.write_atomic, []

        def write(root, rel, data):
            calls.append(rel)
            if len(calls) > 4:                             # alice's file is written, bob's is not, and nothing is any more
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        with mock.patch.object(SaveRoot, "write_atomic", write), self.assertRaises(OSError):
            self.open_with(pack)
        self.assertNotEqual(files_of(self.save_dir)["players/alice.json"], before["players/alice.json"])
        with self.assertRaises(RuntimeError):              # an open that is refused by its host writes nothing
            self.open_with((self.zones, self.lock), accept=False, verify=mock.Mock(side_effect=RuntimeError))
        self.assertNotEqual(files_of(self.save_dir)["players/alice.json"], before["players/alice.json"])
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "No space left on device")), \
                self.assertRaises(OSError):                # one that cannot put them back is no world to play on
            self.open_with((self.zones, self.lock), accept=False)
        w = self.open_with(pack)
        self.assertIn("2 player(s) held personal flags that are no longer declared in zone-a: they are dropped", w.notes)

    def test_a_file_written_since_is_never_put_back(self):
        """What was kept is of the file that was written over: not when the player played on since (with a version that
        knows nothing of it), nor once the change was taken, though what was kept could not be removed."""
        before, pack = self.two_with_lanterns(), self.without_bell_and_lantern()
        real = SaveRoot.remove

        def stuck(root, rel):
            if rel.startswith(shared_mod.CHANGE_DIR):
                raise PermissionError(13, "Permission denied")
            return real(root, rel)
        with mock.patch.object(SaveRoot, "remove", stuck):
            w = self.open_with(pack)
            self.assertTrue(any("temporary files" in note for note in w.notes), w.notes)
            with self.assertRaises(SaveError):             # their words are in it: a deletion is not done
                w.trim_history("alice", keep=0)
            w.close()
            self.assertEqual(len(list((self.save_dir / shared_mod.CHANGE_DIR).iterdir())), 3)
            w = self.open_with(pack, accept=False)
            self.assertEqual(w.players["alice"].personal_flags.get("zone-a", set()), set())
            w.close()
        kept = self.save_dir / shared_mod.CHANGE_DIR / "alice.json"
        (self.save_dir / "world.json").write_bytes(before["world.json"])       # the world of the pack before, alice's file since
        data = self.ledger("players/alice.json")
        (self.save_dir / "players" / "alice.json").write_text(json.dumps({**data, "state_version": 9}), "utf-8")
        w = self.open_with((self.zones, self.lock), accept=False)
        self.assertEqual((w.players["alice"].state_version, w.players["alice"].personal_flags["zone-a"]), (9, set()))
        self.assertEqual(w.players["bob"].personal_flags["zone-a"], {"lantern_lit"})
        self.assertFalse(kept.exists())
        w.close()
        kept.write_text("{", "utf-8")                       # one nothing says anything of: a player's flags may be in it
        with self.assertRaisesRegex(SaveError, r"file 1 of 1, by name, in pack-change/") as refused:
            self.open_with((self.zones, self.lock), accept=False)
        self.assertNotIn("alice", str(refused.exception))

    def test_a_change_is_accepted_once_though_nobody_plays_in_between(self):
        self.played(("alice", LIT))
        pack = self.pack_with(zone_b=[("潮時石上的刻痕和對岸", "潮時石上的舊刻痕和對岸")])
        with mock.patch.object(SharedSave, "write_world", side_effect=OSError(28, "No space left on device")):
            self.open_with(pack).close()                        # nothing to drop: it opens, and the next world write tells
        with self.assertRaises(PackChanged):
            self.open_with(pack, accept=False)
        self.open_with(pack).close()
        self.assertEqual(self.open_with(pack, accept=False).notes, [])

    def test_a_save_that_does_not_fit_the_pack_for_another_reason_is_refused_as_ever(self):
        """Undeclared without a change of the pack, and of the other scope with one."""
        self.played(("alice", BELL))
        world = self.ledger("world.json")
        world["zones"]["zone-a"]["world_flags"] = ["no_such_flag"]
        path = self.save_dir / "world.json"
        good = path.read_bytes()
        path.write_text(json.dumps(world, ensure_ascii=False), encoding="utf-8")
        with self.assertRaisesRegex(SaveError, "not a world-scope flag"):
            self.open_with((self.zones, self.lock))
        path.write_bytes(good)
        private = self.pack_with(zone_a=[('  harbor_bell_rung:\n    scope: "world"\n', "  harbor_bell_rung:\n")])
        with self.assertRaisesRegex(SaveError, "not a world-scope flag"):
            self.open_with(private)
        self.assertEqual(path.read_bytes(), good)


class LongerDaysTests(QuickLocks):
    def pack_of(self, minutes: int):
        new = Path(tempfile.mkdtemp(prefix="day-", dir=self.base)) / "pack"
        shutil.copytree(self.pack, new)
        for zone in ("zone-a", "zone-b"):
            with (new / "zones" / zone / "environment.yaml").open("a", encoding="utf-8") as out:
                out.write("\ncycles:\n  - id: day\n    phases:\n" + "".join(
                    f"      - {{id: {phase}, duration_min: {minutes // 4}, temp_c_range: [10, 20]}}\n"
                    for phase in ("morning", "afternoon", "evening", "night")))
        return zones_of_pack(new)

    def test_a_pack_whose_days_grew_longer_consolidates_at_the_next_days_end(self):
        """Day 100 of 240 minutes is day 16 of 1,440: the days to come are handled, not first those past day 100."""
        self.zones, self.lock = self.pack_of(240)
        w = self.make_world(players=(("alice", "阿石", "zone-a"),))
        w.advance_clock(24_000)
        self.assertEqual(w.act("alice", "我四處看看。", script(*PLAIN)).status, "committed")
        w.close()
        self.assertEqual(self.ledger("world.json")["zones"]["zone-a"]["consolidated_day"], 100)
        zones, lock = self.pack_of(1440)
        w = SharedWorld.open(zones, self.save_dir, memory=self.memory_again(), pack_lock=lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual(w.layer.consolidated_days, {"zone-a": 16, "zone-b": 0})
        w.advance_clock(1440)
        with mock.patch.object(w.memory, "consolidate", wraps=w.memory.consolidate) as whole, \
                mock.patch.object(w.memory, "prepare_consolidation", wraps=w.memory.prepare_consolidation) as prepared:
            talk = script(plan("和老船家聊潮水", ["老船家"], []), scene("你和老船家聊起潮水。", ["老船家"], [("老船家", "潮水不會等人。")]))
            self.assertEqual(w.act("alice", "我和老船家聊潮水。", talk).status, "committed")
        self.assertTrue(whole.called or prepared.called)
        self.assertEqual(self.ledger("world.json")["zones"]["zone-a"]["consolidated_day"], 17)


# --------------------------------------------------------------------------- what is kept of a player's words and name


class OldEventTextTests(QuickLocks):
    """RFC-0003 §2.3, §2.4: no event names a player. An older event says the name in the middle of its text, and names
    overlap and may hold a zone's: nothing is read off that part."""

    def reopened(self, events: list[dict]) -> SharedWorld:
        w = self.make_world(players=[("alice", "小滿", "zone-a"), ("bob", "小滿 在 石燈港 阿明", "zone-a")], memory=False)
        w.close()
        data = self.ledger("world.json")
        data["events"] = [{"seq": n, "minute": 0, "turn": 1, **event} for n, event in enumerate(events, 1)]
        data["turn"] = 1
        (self.save_dir / "world.json").write_text(json.dumps(data, ensure_ascii=False), encoding="utf-8")
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual(self.ledger("world.json")["events"], w.layer.events)                  # written so
        self.assertFalse(any("阿明" in e["text"] or "小滿" in e["text"] for e in w.layer.events), w.layer.events)
        return w

    def test_a_name_is_gone_whole_whatever_it_overlaps(self):
        public = {"audience": "world", "kind": "flag"}
        mine = {"audience": "player:bob", "kind": "flag"}
        for name in ("小滿 在 石燈港 阿明", "阿明 在 望潮集", "阿明 在 石燈港 使世界旗標 tide_bell_tolled 成立", "小滿"):
            with self.subTest(name=name):
                self.setUp()
                w = self.reopened([
                    {**mine, "kind": "turn", "text": f"玩家 {name} 在 石燈港 行動"},
                    {**public, "text": f"玩家 {name} 在 石燈港 使世界旗標 harbor_bell_rung 成立"},
                    {**mine, "text": f"玩家 {name} 在 石燈港 使旗標 lantern_lit 成立"},
                    {**public, "text": f"玩家 {name} 在 望潮集 使世界旗標 tide_bell_tolled 成立"},
                    {**public, "kind": "flag_withdrawn", "text": f"玩家 {name} 在 望潮集 撤回世界旗標 tide_bell_tolled"}])
                self.assertEqual([e["text"] for e in w.layer.events], [
                    "玩家在 石燈港 行動", "一位玩家在 石燈港 使世界旗標 harbor_bell_rung 成立", "玩家在 石燈港 使旗標 lantern_lit 成立",
                    "一位玩家在 望潮集 使世界旗標 tide_bell_tolled 成立", "一位玩家在 望潮集 撤回世界旗標 tide_bell_tolled"])
                self.assertEqual([(e.get("actor"), e.get("zone")) for e in w.layer.events],
                                 [("bob", "zone-a"), (None, None), ("bob", "zone-a"), (None, None), (None, None)])

    def test_a_flag_two_zones_declare_is_told_by_the_zone_said_right_before_it(self):
        worlds = {zid: SimpleNamespace(zone=SimpleNamespace(name=name), allowed_flags={"bell_rung"})
                  for zid, name in (("zone-a", "石燈港"), ("zone-b", "望潮集"))}
        rebuilt = shared_mod._rebuilt_event
        self.assertEqual(rebuilt("玩家 阿明 在 石燈港 在 望潮集 使世界旗標 bell_rung 成立", "一位玩家", worlds),
                         ("zone-b", "一位玩家在 望潮集 使世界旗標 bell_rung 成立"))
        self.assertEqual(rebuilt("玩家 阿明 在 舊碼頭 使世界旗標 bell_rung 成立", "一位玩家", worlds), (None, None))

    def test_what_cannot_be_told_says_nothing_of_who_or_where(self):
        w = self.reopened([
            {"audience": "world", "kind": "flag", "text": "玩家 阿明 在 石燈港 使世界旗標 no_such_flag 成立"},
            {"audience": "world", "kind": "flag", "text": "玩家 阿明 在 石燈港 做了一件事"},
            {"audience": "player:bob", "kind": "turn", "text": "玩家 阿明 在 舊碼頭 行動"}])
        self.assertEqual([e["text"] for e in w.layer.events], ["一則舊的世界事件", "一則舊的世界事件", "玩家的一筆舊紀錄"])
        self.assertIsNone(w.layer.events[2]["zone"])

    def test_a_text_an_earlier_version_cut_inside_a_name_is_put_right(self):
        """The reading before this one ended the name at the first zone's name it met, and wrote the rest back."""
        kept = "一位玩家在 望潮集 使世界旗標 tide_bell_tolled 成立"
        w = self.reopened([
            {"audience": "world", "kind": "flag", "text": "一位玩家在 石燈港 阿明 在 石燈港 使世界旗標 harbor_bell_rung 成立"},
            {"audience": "world", "kind": "flag", "text": kept},
            {"audience": "player:bob", "kind": "turn", "text": "玩家在 望潮集 阿明 在 石燈港 行動", "actor": "bob", "zone": "zone-b"}])
        self.assertEqual([e["text"] for e in w.layer.events],
                         ["一位玩家在 石燈港 使世界旗標 harbor_bell_rung 成立", kept, "玩家在 石燈港 行動"])
        self.assertEqual(w.layer.events[2]["zone"], "zone-a")


    def test_a_text_cut_inside_a_name_whose_end_was_cut_off_too_says_nothing(self):
        """The same reading, of a text already as long as an event may be: nothing says any more where the zone's name
        would stand, so what is there may be a name. The engine's own words cut short are left as they are."""
        long = "潮汐盡頭很長的區名" * 60
        worlds = {zid: SimpleNamespace(zone=SimpleNamespace(name=name), allowed_flags={"harbor_bell_rung"})
                  for zid, name in (("zone-a", "石燈港"), ("zone-b", long))}
        told = shared_mod._legacy_event

        def event(text, audience="world"):
            whole = {"audience": audience, "text": text[:shared_mod.MAX_EVENT_TEXT_CHARS]}
            return whole if audience == "world" else {**whole, "actor": "bob", "zone": "zone-b"}
        for text in (f"一位玩家在 石燈港 阿明 在 {long} 使世界旗標 harbor_bell_rung 成立", f"一位玩家在 石燈港 阿明在 {long}", f"一位玩家在 阿明 {long}"):
            with self.subTest(text[:20]):
                self.assertEqual(told(event(text), worlds)["text"], "一則舊的世界事件")
                private = told(event(text.replace("一位玩家", "玩家"), "player:bob"), worlds)
                self.assertEqual((private["text"], private["zone"], private["actor"]), ("玩家的一筆舊紀錄", None, "bob"))
        flag = "f" * 64
        for text in (f"一位玩家在 {long} 使世界旗標 harbor_bell_rung 成立", "一位玩家在 石燈港 使世界旗標 harbor_bell_rung 成立", "一位玩家在 石燈港 使世",
                     "一位玩家在 石燈港 使世界旗標 harbor_be", f"一位玩家在 石燈港 使世界旗標 {flag} 成", "一位玩家在 石"):
            with self.subTest(text[:20]):
                self.assertEqual(told(event(text), worlds), event(text))


class RefusedNarrationTests(QuickLocks):
    def test_nothing_of_a_refused_narration_stays_with_the_world(self):
        """RFC-0004 §2.12: a turn void for what its narration said (magic, here) leaves nothing of it in the world."""
        w = self.make_world(players=[("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")])
        secret = "鑰匙埋在燈塔下"
        magical = scene(f"你對小滿說{secret}，低聲念出咒語，燈就亮了。")
        result = w.act("alice", f"我找小滿，說{secret}。", script(plan("找小滿"), magical, magical))
        self.assertEqual((result.status, result.reason), ("discarded", "magic"))
        held = repr({name: value for name, value in vars(w).items() if name not in ("players", "zones", "_worlds")})
        for words in (secret, "小滿"):
            self.assertNotIn(words, held)
        self.assertNotIn(secret, repr(w.players))



class OneClockTests(QuickLocks):
    def test_every_npc_remembers_a_turn_at_the_minute_it_was_committed(self):
        """RFC-0003 §2.2, §2.3: the clock moved on a day and more while the model wrote: the companion's and the
        vendor's memories of the turn, and the time their texts say, are the committed layer's."""
        npcs = {n.name: n.id for n in self.zones["zone-a"].npcs}
        vendor = {"npc-harbor-keeper": "VENDOR"}
        for tiers in (None, vendor):
            with self.subTest(tiers=tiers):
                store = InMemoryStore()
                w = SharedWorld.create(self.zones, memory=store, npc_tiers=tiers)
                w.add_player("alice", "阿石", "zone-a")

                class Slow:
                    def __init__(self):
                        self.inner = script(plan("和老船家聊潮水", ["老船家"]), scene("你們聊起潮水。", ["老船家"],
                                                                                  [("老船家", "潮水不會等人。")]))

                    def capabilities(self):
                        return self.inner.capabilities()

                    def chat_json(self, *args, **kw):
                        w.advance_clock(24 * 60 + 7)
                        return self.inner.chat_json(*args, **kw)
                self.assertEqual(w.act("alice", "我和老船家聊潮水。", Slow()).status, "committed")
                events = store.events(npcs["老船家"])
                self.assertGreaterEqual(len(events), 3)
                self.assertEqual({e.world_minute for e in events}, {w.layer.minute})
                self.assertEqual(w.layer.minute, 2 * (24 * 60 + 7))
                self.assertTrue(all("第 3 輪" in e.text for e in events if e.origin == "witnessed"))


class GroupsOfMemoryTests(QuickLocks):
    def test_a_group_that_cannot_be_written_costs_no_other_group_anything(self):
        """RFC-0003 §2.3: what the world remembers of an NPC and what is one player's are written apart, whichever of the two
        is the one that fails; the note says which it was, and never whose."""
        talk = [plan("和老船家聊潮水", ["老船家"]), scene("你們聊起潮水。", ["老船家"], [("老船家", "潮水不會等人。")])]
        kept = {}
        for broken in (None, "world", "player:alice"):
            with self.subTest(broken=broken):
                store = InMemoryStore()
                w = SharedWorld.create(self.zones, memory=store)
                for pid, name in (("alice", "阿石"), ("bob", "小滿")):
                    w.add_player(pid, name, "zone-a")
                real, tried = store.record, []

                def record(event):
                    tried.append(event.audience)
                    if event.audience == broken:
                        raise OSError(28, "No space left on device")
                    return real(event)
                with mock.patch.object(store, "record", record):
                    results = [w.act(pid, "我和老船家聊潮水。", script(*talk)) for pid in ("alice", "bob")]
                self.assertEqual([r.status for r in results], ["committed"] * 2)
                npc = {n.name: n.id for n in self.zones["zone-a"].npcs}["老船家"]
                kept[broken] = [(e.audience, e.kind, e.text) for e in store.events(npc)]
                said = [[note for note in r.notes if "記憶" in note] for r in results]
                self.assertEqual([len(notes) for notes in said], {None: [0, 0], "world": [1, 1], "player:alice": [1, 0]}[broken], said)
                self.assertEqual("公開的" in "".join(sum(said, [])), broken == "world")
                self.assertEqual(tried.count(broken), {None: 0, "world": 2, "player:alice": 1}[broken])      # not tried over
        self.assertGreaterEqual(len([k for k in kept[None] if k[0] == "player:alice"]), 3)
        for broken in ("world", "player:alice"):
            self.assertEqual(kept[broken], [k for k in kept[None] if k[0] != broken])


# --------------------------------------------------------------------------- what a write that stopped leaves


class LeftOnDiskTests(QuickLocks):
    """RFC-0004 §2.12: a deletion is done when nothing of what it covers is on the disk, whatever failed before it."""

    SECRET = "生鏽的鑰匙埋在燈塔下"

    def on_disk_words(self) -> list[str]:
        return [name for name, data in files_of(self.save_dir).items()
                if self.SECRET.encode() in data or json.dumps(self.SECRET).encode()[1:-1] in data]

    def told(self) -> object:
        return script(plan("說祕密"), scene("海風吹過堤面，沒有人聽見。"))

    def lost_rollback(self, w, *, interrupt=False):
        """alice's turn whose player file was written, whose world.json was not, and whose rollback failed too."""
        real, written = SharedSave.write_player, []

        def once(save, data):
            if written and not interrupt:
                raise OSError(5, "I/O error")
            written.append(1)
            return real(save, data)
        failing = KeyboardInterrupt if interrupt else OSError(28, "No space left on device")
        with mock.patch.object(SharedSave, "write_player", once), \
                mock.patch.object(SharedSave, "write_world", side_effect=failing):
            if interrupt:
                with self.assertRaises(KeyboardInterrupt):
                    w.act("alice", f"我說：{self.SECRET}。", self.told())
            else:
                self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", self.told()).status, "discarded")
        self.assertEqual(self.on_disk_words(), ["players/alice.json"])
        self.assertEqual((w.players["alice"].turns, w.players["alice"].history), (0, []))

    def test_a_deletion_writes_over_a_turn_that_never_committed(self):
        for how in ("a failed rollback", "an interrupt", "an open that could not write it back"):
            with self.subTest(how):
                self.setUp()
                w = self.make_world(memory=False)
                self.lost_rollback(w, interrupt=how == "an interrupt")
                if how.startswith("an open"):
                    w.close()
                    with mock.patch.object(SharedSave, "write_player", side_effect=OSError(5, "I/O error")):
                        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                    self.addCleanup(w.close)
                    self.assertEqual(self.on_disk_words(), ["players/alice.json"])
                with mock.patch.object(SharedSave, "write_player", side_effect=OSError(5, "I/O error")), \
                        self.assertRaises(OSError):
                    w.trim_history("alice", keep=0)                                # not done, and it says so
                state = w.trim_history("alice", keep=0)
                self.assertEqual((self.on_disk_words(), state.turns), ([], 0))
                self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
                before = files_of(self.save_dir)
                w.trim_history("alice", keep=10)                                   # nothing to do: nothing written
                self.assertEqual(files_of(self.save_dir), before)

    def test_a_change_that_fails_after_it_leaves_the_player_as_the_world_has_them(self):
        """The file read back holds the turn that never committed: the state before it is the player's, who plays on."""
        w = self.make_world(memory=False)
        self.lost_rollback(w)
        with mock.patch.object(SharedSave, "write_player", side_effect=OSError(5, "I/O error")), \
                self.assertRaises(OSError):
            w.enter("alice", "zone-b")
        self.assertEqual((w.players["alice"].zone_id, w.players["alice"].turns), ("zone-a", 0))
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        self.assertEqual(self.on_disk_words(), [])

    def leave_temps(self) -> list[Path]:
        """The temporary files of two writes the process ended in: alice's whole file, and world.json."""
        player = (self.save_dir / "players" / "alice.json").read_bytes()
        out = [self.save_dir / "players" / ".seed-save-0123456789ab.tmp", self.save_dir / ".seed-save-ba9876543210.tmp"]
        for path in out:
            path.write_bytes(player)
        return out

    def test_the_file_of_a_write_that_stopped_goes_when_the_world_is_opened(self):
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", self.told()).status, "committed")
        w.close()
        temps = self.leave_temps()
        with self.assertRaises(RuntimeError):                                      # refused: nothing is touched
            SharedWorld.open(self.zones, self.save_dir, memory=False, verify=mock.Mock(side_effect=RuntimeError))
        self.assertTrue(all(path.exists() for path in temps))
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual((w.notes, [path for path in temps if path.exists()]), ([], []))
        w.trim_history("alice", keep=0)
        self.assertEqual(self.on_disk_words(), [])

    def test_a_deletion_is_not_done_while_such_a_file_cannot_be_removed(self):
        for how in ("trimmed", "removed"):
            with self.subTest(how):
                self.setUp()
                w = self.make_world(memory=False)
                self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", self.told()).status, "committed")
                w.close()
                temps = self.leave_temps()
                real = SaveRoot.remove

                def stuck(root, rel):
                    if rel.endswith(".tmp"):
                        raise PermissionError(13, "Permission denied")
                    return real(root, rel)

                def delete():
                    return w.trim_history("alice", keep=0) if how == "trimmed" else w.remove_player("alice")
                with mock.patch.object(SaveRoot, "remove", stuck):
                    w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                    self.addCleanup(w.close)
                    self.assertTrue(any("temporary files" in note for note in w.notes), w.notes)
                    self.assertFalse(any("alice" in note for note in w.notes), w.notes)
                    self.assertEqual(w.act("bob", "我四處看看。", script(*PLAIN)).status, "committed")
                    with self.assertRaises(SaveError):
                        delete()
                self.assertTrue(all(path.exists() for path in temps))
                delete()
                self.assertEqual(self.on_disk_words(), [])

    def test_what_a_failed_write_of_a_running_world_left_goes_with_the_next_deletion(self):
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", f"我說：{self.SECRET}。", self.told()).status, "committed")
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(5, "I/O error")), self.assertRaises(OSError):
            w.enter("alice", "zone-b")
        self.leave_temps()                                                         # it could not take its own away
        w.trim_history("alice", keep=0)
        self.assertEqual(self.on_disk_words(), [])


class HostPartOfRemovalTests(QuickLocks):
    def test_a_removal_goes_no_further_without_the_hosts_part_that_failed(self):
        """RFC-0003 §2.7: the host's turn records go before the commit mark does."""
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        mark, records = w.committed_mark("alice"), {"alice": "her turns"}
        with self.assertRaises(OSError):
            w.remove_player("alice", records=mock.Mock(side_effect=OSError(28, "No space left on device")))
        with self.assertRaises(shared_mod.PlayerRemoving):
            w.remove_player("alice")
        self.assertEqual((w.committed_mark("alice"), records), (mark, {"alice": "her turns"}))
        w.remove_player("alice", records=records.pop)
        self.assertEqual((records, "alice" in w.players, self.ledger("world.json")["commits"]), ({}, False, {}))
        w.add_player("alice", "阿石", "zone-a")
        w.remove_player("alice")                                                   # nothing owed: no part to wait for
        self.assertNotIn("alice", w.players)

    def test_a_player_being_removed_holds_no_words_wherever_it_stopped(self):
        """RFC-0004 §2.12: the reset that does not finish, over any number of starts, leaves nothing a deletion would have
        to reach: not in the state, nor in the state before it."""
        secret = LeftOnDiskTests.SECRET
        failing = mock.Mock(side_effect=OSError(28, "No space left on device"))
        for older in (False, True):                                    # `older`: marked by a version that kept them
            with self.subTest(older=older):
                self.setUp()
                w = self.make_world(memory=False)
                for turn in (script(plan("說祕密"), scene("海風吹過堤面，沒有人聽見。")), script(*PLAIN)):
                    self.assertEqual(w.act("alice", f"我說：{secret}。", turn).status, "committed")
                mark = w.committed_mark("alice")
                kept = self.ledger("players/alice.json")
                with self.assertRaises(OSError):
                    w.remove_player("alice", records=failing)
                words = lambda: [n for n, data in files_of(self.save_dir).items() if secret.encode() in data]  # noqa: E731
                self.assertEqual(words(), [])
                marked = self.ledger("players/alice.json")
                self.assertEqual((marked["removing"], marked["commit"], marked["previous"]["commit"]),
                                 (True, mark, kept["previous"]["commit"]))
                w.close()
                if older:
                    (self.save_dir / "players" / "alice.json").write_text(json.dumps({**kept, "removing": True}, ensure_ascii=False), "utf-8")
                    self.assertEqual(words(), ["players/alice.json"])
                    with mock.patch.object(SharedSave, "write_player", side_effect=OSError(5, "I/O error")):
                        w = SharedWorld.open(self.zones, self.save_dir, memory=False, finish_removal=failing)
                        self.assertEqual((set(w.players), w.removing), ({"bob"}, {"alice"}))
                        with self.assertRaises(OSError):                # not done, and it says so
                            w.forget_player_memory("alice")
                    self.assertEqual(words(), ["players/alice.json"])
                    w.forget_player_memory("alice")
                    self.assertEqual(words(), [])
                    w.close()
                    (self.save_dir / "players" / "alice.json").write_text(json.dumps({**kept, "removing": True}, ensure_ascii=False), "utf-8")
                w = SharedWorld.open(self.zones, self.save_dir, memory=False, finish_removal=failing)
                self.assertEqual((words(), w.removing, self.ledger("world.json")["commits"]["alice"]), ([], {"alice"}, mark))
                w.close()
                w = SharedWorld.open(self.zones, self.save_dir, memory=False, finish_removal=mock.Mock())   # it is finished
                self.addCleanup(w.close)
                self.assertEqual((w.removing, (self.save_dir / "players" / "alice.json").exists()), (set(), False))


# --------------------------------------------------------------------------- what others see of a turn being written


class CommittedViewTests(QuickLocks):
    def test_what_is_being_written_is_seen_by_nobody_until_it_is(self):
        """alice's turn rings the bell every zone hears; another thread asks while her files are written: it is answered
        once they are, or once they could not be, and then of one moment."""
        for fails in (True, False):
            for write in ("write_player", "write_world"):
                with self.subTest(fails=fails, write=write):
                    self.setUp()
                    w = self.make_world(memory=False)
                    before, real = w.committed_view("alice"), getattr(SharedSave, write)
                    asked, seen = threading.Event(), []

                    def look():
                        asked.set()
                        seen.append(w.committed_view("alice"))
                    thread = threading.Thread(target=look)

                    def writing(save, data):
                        if not thread.is_alive() and not asked.is_set():
                            thread.start()
                            asked.wait(5)
                            thread.join(0.2)
                            self.assertEqual((seen, w.layer.world_flags["zone-a"]), ([], {"harbor_bell_rung"}))   # staged
                            if fails:
                                raise OSError(28, "No space left on device")
                        return real(save, data)
                    with mock.patch.object(SharedSave, write, writing):
                        result = w.act("alice", "我敲鐘。", script(*BELL))
                    thread.join(5)
                    self.assertEqual(result.status, "discarded" if fails else "committed")
                    if fails:
                        self.assertEqual((seen[0].layer, seen[0].player), (before.layer, before.player))
                    else:
                        self.assertEqual((seen[0].layer.world_flags["zone-a"], seen[0].player.turns), ({"harbor_bell_rung"}, 1))
                    self.assertEqual(seen[0].layer.commits.get("alice"), seen[0].player.commit)
                    self.assertEqual(before.layer.world_flags["zone-a"], set())       # a view stays what it was
        self.assertEqual((w.committed_view().player, w.committed_view("nobody").player), (None, None))

    def test_who_may_appear_is_judged_by_the_view_that_is_given(self):
        card(self.pack / "zones" / "zone-a", "npc-gate", "守門人", requires=["harbor_bell_rung"])
        self.zones, self.lock = zones_of_pack(self.pack)
        w = self.make_world(memory=False)
        view = w.committed_view("alice")
        self.assertEqual(w.act("bob", "我四處看看。", script(*PLAIN)).status, "committed")
        w.enter("bob", "zone-a")
        self.assertEqual(w.act("bob", "我敲鐘。", script(*BELL)).status, "committed")
        now = w.committed_view("alice")
        self.assertEqual([[n.id for n in w.appearing(v.player, v.layer) if n.id == "npc-gate"] for v in (view, now)], [[], ["npc-gate"]])
        self.assertIn("npc-gate", [n.id for n in w.appearing(view.player)])            # without one: the world as it is
        view = now
        with mock.patch.object(w, "_state_lock", mock.MagicMock(__enter__=mock.Mock(side_effect=AssertionError))):
            names = [n.id for n in w.appearing(view.player, view.layer)]         # and needs no lock for it
        self.assertEqual(names, [n.id for n in w.appearing(view.player)])


class CursorTests(QuickLocks):
    def test_a_cursor_that_cannot_be_set_back_opens_no_world(self):
        """The world would give the numbers again, and at the next start cora's would be one of them, and never questioned."""
        w = self.make_world(memory=False)
        self.assertEqual(w.act("alice", "我四處看看。", script(*PLAIN)).status, "committed")
        world = (self.save_dir / "world.json").read_bytes()
        self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
        w.add_player("cora", "柯拉", "zone-a")
        w.close()
        (self.save_dir / "world.json").write_bytes(world)
        real = SharedSave.write_player

        def failing(save, data):
            if data["player_id"] == "cora":
                raise OSError(28, "No space left on device")
            return real(save, data)
        with mock.patch.object(SharedSave, "write_player", failing), self.assertRaises(OSError):
            SharedWorld.open(self.zones, self.save_dir, memory=False)
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.assertEqual(w.act("alice", "我敲鐘。", script(*BELL)).status, "committed")
        w.close()
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertTrue(any("harbor_bell_rung" in e["text"] for e in w.unseen_events("cora")))

    def test_an_older_world_put_back_leaves_no_event_to_come_unread(self):
        """RFC-0003 §2.4, §2.7: cora came when the log was at 3; the world of before is put back, and its next events are
        numbered 2 and 3 again. She reads them, whoever plays first, and however often it is opened in between."""
        for first in ("cora", "alice"):
            with self.subTest(first=first):
                self.setUp()
                w = self.make_world(memory=False)
                self.assertEqual(w.act("alice", "我四處看看。", script(*PLAIN)).status, "committed")
                world = (self.save_dir / "world.json").read_bytes()
                self.assertEqual(w.act("alice", "我點亮燈籠。", script(*LIT)).status, "committed")
                last = w.layer.last_seq()
                self.assertEqual((last, w.add_player("cora", "柯拉", "zone-a").cursor), (3, 3))
                w.close()
                (self.save_dir / "world.json").write_bytes(world)
                w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                self.assertEqual((w.players["cora"].cursor, self.ledger("players/cora.json")["cursor"]), (1, 1))
                if first == "alice":
                    self.assertEqual(w.act("alice", "我敲鐘。", script(*BELL)).status, "committed")
                    w.close()
                    w = SharedWorld.open(self.zones, self.save_dir, memory=False)
                else:
                    self.assertEqual(w.act("cora", "我敲鐘。", script(*BELL)).status, "committed")
                self.addCleanup(w.close)
                self.assertEqual(w.layer.last_seq(), 3)
                self.assertTrue(any("harbor_bell_rung" in e["text"] for e in w.unseen_events("cora")), w.unseen_events("cora"))


if __name__ == "__main__":
    unittest.main()
