#!/usr/bin/env python3
"""What the play API does in several steps, each a write of another file, stopped at every one of them: by the process ending
there (a server is started on what the disk held at that moment), by a disk that takes no more, and by a world that must be
opened again. Afterwards each is done whole or was never begun, and somebody knows which.

    python server/seed-server/tests/test_play_unfinished.py
"""

from __future__ import annotations

import contextlib
import io
import json
import os
import shutil
import sys
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import DAY, EchoSupport, header  # noqa: E402
from test_play_release import ReleaseCase  # noqa: E402
from test_play_round6 import wait_for  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.session import shared as shared_module  # noqa: E402
from theseed_server import play as play_module, play_admin  # noqa: E402
from theseed_server.play import PlayError  # noqa: E402
from theseed_server.play_admin import DONE, INBOX, TAKEN  # noqa: E402
from theseed_server.play_outside import Outside  # noqa: E402
from theseed_server.settings import RateLimits  # noqa: E402

SECRET = "祕密甲乙丙"


class StepCase(ReleaseCase):
    def setUp(self):
        super().setUp()
        self.support = EchoSupport()
        self.play_overrides["rate_limits"] = RateLimits(enabled=True)

    # ------------------------------------------------------------------ the process ends at a step

    def every_moment(self, do) -> list[Path]:
        """What the disk held right before each write, removal or renaming of `do`, and after the last: where a process may
        have ended. (`<data>` and the erasure log's directory.)"""
        moments: list[Path] = []

        def keep():
            place = self.base / "moments" / f"{len(moments):03d}"
            shutil.copytree(self.data, place / "data", ignore=shutil.ignore_patterns("*.lock"))
            shutil.copytree(self.log_path.parent, place / "outside")
            moments.append(place)

        def seen(owner, name):
            real = getattr(owner, name)

            def step(*args, **kw):
                keep()
                return real(*args, **kw)
            return mock.patch.object(owner, name, step)
        shutil.rmtree(self.base / "moments", True)
        steps = [seen(SaveRoot, name) for name in ("write_atomic", "append", "remove", "publish")]
        steps += [seen(play_module, "_write_whole"), seen(Outside, "replace")]
        for step in steps:
            step.start()
        try:
            do()
        finally:
            for step in steps:
                step.stop()
        keep()
        return moments

    def as_it_was_at(self, moment: Path) -> None:
        self.stopper()
        for kept, place in ((moment / "data", self.data), (moment / "outside", self.log_path.parent)):
            shutil.rmtree(place)
            shutil.copytree(kept, place)

    def restarts(self, do, look) -> list:
        """`do`, and then a server started on each moment of it and looked at: `look(n, last)`, the number of the moment and of
        the last one, where `do` was done. What each look gave."""
        moments, found = self.every_moment(do), []
        for n, moment in enumerate(moments):
            self.as_it_was_at(moment)
            with self.subTest(stopped_before_write=n, of=len(moments) - 1):
                self.start()
                found.append(look(n, len(moments) - 1))
        self.assertEqual(len(found), len(moments))
        return found

    # ------------------------------------------------------------------ the world must be opened again

    def break_world(self, world=None) -> None:
        """A write of world.json fails and cannot be read back: the SDK's own word is that the world must be opened again."""
        world = world or self.service.world
        save = world.save

        def broken(*args, **kw):
            raise OSError(5, "I/O error")
        save.write_world = save.write_world_bytes = save.read_world = broken
        with self.assertRaises(shared_module.CommitUnknown):
            world.advance_clock(1)
        self.assertIsNotNone(world.needs_reopen)

    def opened_again(self, before) -> None:
        self.service._world_failed(shared_module.WorldNeedsReopen("said by whoever meets it next"))
        self.assertTrue(wait_for(lambda: self.service.world_down is None), self.log.getvalue())
        self.assertIsNot(self.service.world, before)
        self.assertIsNone(self.service.world.needs_reopen)

    def broken_at_each_step(self, prepare, do, look) -> int:
        """`do` with the world broken right before the service's first write of it, then its second...; `look` once the world was
        opened again and nobody did anything about it."""
        for n in range(1, 40):
            if self.stopper is not None:
                self.stopper()
            shutil.rmtree(self.data, True)
            shutil.rmtree(self.log_path.parent)
            self.log_path.parent.mkdir()
            self.start()
            prepare()
            root, count, world = self.service.root, [0], self.service.world
            real = root.write_atomic

            def write(rel, data, n=n, real=real, count=count):
                count[0] += 1
                if count[0] == n:
                    self.break_world()
                real(rel, data)
            root.write_atomic = write
            try:
                found = do()
            except PlayError as failure:
                found = failure
            finally:
                root.write_atomic = real
            if count[0] < n:
                return n - 1
            with self.subTest(world_broken_before_write=n):
                self.opened_again(world)
                look(found)
        self.fail("it never came to an end")

    # ------------------------------------------------------------------ what is there

    def unfinished(self) -> dict:
        self.assertEqual(self.service.players, self.play_file("players.json")["players"])
        return {pid: rec["unfinished"] for pid, rec in self.service.players.items() if rec.get("unfinished")}

    def files(self) -> dict[Path, bytes]:
        """What each file of <data> holds. A lock file (`*.lock`) holds nothing, and its size says so: on Windows nobody else reads
        one that is held. Any other that cannot be read is an error."""
        held = {}
        for path in self.data.rglob("*"):
            if path.is_file():
                if path.name.endswith(".lock"):
                    self.assertEqual(path.stat().st_size, 0, f"{path} is a lock file, and something is written in it")
                    held[path] = b""
                else:
                    held[path] = path.read_bytes()
        return held

    def holding(self, word: str) -> list[str]:
        """The files of <data> that hold a word (written plainly or as JSON escapes it)."""
        words = (word.encode("utf-8"), json.dumps(word)[1:-1].encode("ascii"))
        return sorted(str(p.relative_to(self.data)) for p, held in self.files().items() if any(w in held for w in words))

    def in_the_log(self, pid: str) -> list[str]:
        lines = self.erasures()
        self.assertEqual(len({json.dumps(line, sort_keys=True) for line in lines}), len(lines), "a line is there twice")
        return [line["kind"] for line in lines if line["player_id"] == pid]

    def talked(self) -> None:
        """A player whose words are in a turn, in the world, in an NPC's memory and in a message to support."""
        self.a = a = self.player("1001", "阿石")
        self.model.scripts["#secret"] = (test_play.SCRIPTS["#secret"][0], dict(
            test_play.SCRIPTS["#secret"][1], narration=f"你壓低聲音說：{SECRET}。船家點點頭。"))
        self.assertEqual(self.play_turn(a, f"#secret {SECRET}")["status"], "committed")
        body = self.message(a, f"我的{SECRET}在哪裡？")
        self.read_until(a, f"/play/v1/support/messages/{body['message']['id']}", lambda got: got["message"]["status"] == "answered", "the message")
        self.assertTrue(wait_for(lambda: not self.service.support_running))
        self.assertTrue(any("memory" in name for name in self.holding(SECRET)), self.holding(SECRET))

    def message(self, client, text: str) -> dict:
        status, _, _, body = client.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": text})
        self.assertEqual(status, 202, body)
        return body

    def create(self, client, name: str):
        return client.call("POST", "/play/v1/character", {"name": name})


# --------------------------------------------------------------------------- a deletion


class DeletionStepTests(StepCase):
    def deleted(self) -> None:
        self.assertEqual(self.holding(SECRET), [])
        self.assertEqual((self.unfinished(), self.in_the_log(self.a.player_id)), ({}, ["delete"]))
        self.assertIsNotNone(self.service.players[self.a.player_id]["actions_deleted_at"])
        self.assertEqual(self.a.call("GET", "/play/v1/me")[3]["me"]["character"]["name"], "阿石")          # the character stays
        self.assertEqual(self.play_turn(self.a, "#look 看看")["status"], "committed")

    def test_a_process_that_ends_anywhere_in_it_leaves_all_or_nothing_once_a_server_starts(self):
        self.start()
        self.talked()
        whole, begun = self.holding(SECRET), []

        def look(n, last):
            if n == 0 or not begun and self.holding(SECRET) == whole:
                self.assertEqual((self.holding(SECRET), self.unfinished(), self.in_the_log(self.a.player_id)), (whole, {}, []))
                self.assertLessEqual(n, 1, "something was done before it was noted that it is to be")
            else:
                begun.append(n)
                self.deleted()
            return last
        [last, *_] = self.restarts(lambda: self.service.delete_actions(self.a.player_id), look)
        self.assertEqual(begun[-1], last)
        self.assertGreater(len(begun), 8)

    def test_a_world_that_must_be_opened_again_anywhere_in_it_does_not_leave_a_half(self):
        def look(found):
            if isinstance(found, PlayError):
                self.assertEqual(found.code, "delete_incomplete")
                self.assertRegex(found.message, "（[a-z ]+：")                    # (the step it stopped at)
            self.deleted()
        self.assertGreater(self.broken_at_each_step(self.talked, lambda: self.service.delete_actions(self.a.player_id), look), 5)

    def test_while_it_is_not_done_the_player_adds_nothing_and_the_periodic_work_goes_on_with_it(self):
        """What came after it was asked for would go too, or stay in its place: nothing comes."""
        self.start()
        self.talked()
        pid, service = self.a.player_id, self.service
        with mock.patch.object(service.world, "forget_player_memory", side_effect=OSError(28, "full")):
            with self.assertRaises(PlayError) as caught:
                service.delete_actions(pid)
            self.assertIn("memory", caught.exception.message)
            for _ in range(2):
                service._unfinished_after = 0
                service.tick()
            self.assertEqual(self.log.getvalue().count("a deletion of a player's data stopped at memory: OSError"), 1)
            for status, _, _, body in (self.act(self.a, "#look 看看"), self.a.call("POST", "/play/v1/support/messages", {
                    "client_message_id": str(uuid.uuid4()), "text": "在嗎"})):
                self.assertEqual((status, body["error"]["code"]), (503, "server_busy"))
        self.assertEqual(set(self.unfinished()[pid]), {"delete"})
        service.tick()                                                   # (not every second: the disk is given a moment)
        self.assertEqual(set(self.unfinished()[pid]), {"delete"})
        service._unfinished_after = 0
        service.tick()
        self.deleted()

    def test_a_world_that_breaks_again_as_it_is_opened_is_not_played_on(self):
        self.start()
        self.talked()
        service, real, opened = self.service, self.service._open_world, []

        def breaks_once(*args, **kw):
            opened.append(real(*args, **kw))
            if len(opened) == 1:
                self.break_world(opened[0])
            return opened[-1]
        service._open_world = breaks_once
        with mock.patch.object(service.world, "forget_player_memory", side_effect=OSError(28, "full")), self.assertRaises(PlayError):
            service.delete_actions(self.a.player_id)
        self.break_world()
        service._world_failed(shared_module.WorldNeedsReopen("a test"))
        service._reopen_thread.join(20)
        self.assertEqual((len(opened), service.world_down is None), (1, False))
        self.assertEqual(self.act(self.a, "#look 看看")[0], 503)
        self.assertEqual(set(self.unfinished()[self.a.player_id]), {"delete"})
        service._reopen_after = 0
        service.tick()
        self.assertTrue(wait_for(lambda: service.world_down is None))
        self.assertEqual(len(opened), 2)
        self.deleted()

    def test_a_restore_is_not_done_while_a_deletion_of_the_backup_is_not(self):
        self.start()
        self.talked()
        with mock.patch.object(self.service.world, "forget_player_memory", side_effect=OSError(28, "full")), self.assertRaises(PlayError):
            self.service.delete_actions(self.a.player_id)
        self.stopper()
        since = self.backup("half")
        self.later()
        self.put_back("half")
        with mock.patch.object(shared_module.SharedWorld, "forget_player_memory", side_effect=OSError(28, "full")), \
                self.assertRaisesRegex(play_module.StoreError, "--after-restore again"):
            self.after_restore(since)
        self.assertTrue((self.data / "play" / "restore.json").exists())
        self.after_restore(since)
        self.start()
        self.a = self.login("1001")                       # (a restore ends every session)
        self.deleted()

    def test_a_record_of_what_was_begun_that_says_nothing_known_stops_the_start(self):
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        held = self.play_file("players.json")
        good = {"id": "0" * 16, "at": 1.0}
        for bad in ([], "delete", {"delete": "yes"}, {"delete": 1.0}, {"delete": {"at": 1.0}}, {"delete": {**good, "at": True}}, {"delete": {**good, "id": 5}},
                    {"delete": {**good, "step": 1}}, {"delete": {**good, "error": []}}, {"something": good}):
            with self.subTest(bad):
                held["players"][a.player_id]["unfinished"] = bad
                self.write_play_file("players.json", held)
                with self.assertRaises(play_module.StoreError) as caught:
                    self.start()
                self.assertRegex(str(caught.exception), "players.json is not the play API's record: `unfinished` of record 1 of 1, by player id")
                self.assertNotIn(a.player_id, str(caught.exception))
        held["players"][a.player_id].update(unfinished={"delete": good}, consent="yes")
        self.write_play_file("players.json", held)
        with self.assertRaisesRegex(play_module.StoreError, "`consent` of record 1 of 1"):
            self.start()

    def test_one_that_cannot_be_noted_is_not_begun(self):
        self.start()
        self.talked()
        whole = self.holding(SECRET)
        with mock.patch.object(self.service, "_save_players", side_effect=OSError(28, "full")), self.assertRaises(PlayError) as caught:
            self.service.delete_actions(self.a.player_id)
        self.assertEqual((caught.exception.code, self.holding(SECRET), self.unfinished()), ("delete_incomplete", whole, {}))
        self.assertEqual(self.play_turn(self.a, "#look 看看")["status"], "committed")


# --------------------------------------------------------------------------- a reset


class ResetStepTests(StepCase):
    def reset(self) -> None:
        pid = self.a.player_id
        self.assertEqual((self.unfinished(), self.in_the_log(pid)), ({}, ["reset"]))
        self.assertEqual((self.service.players[pid]["character"], self.service.turns.get(pid)), (None, []))
        self.assertFalse(pid in self.service.world.players or pid in self.service.world.removing)
        self.assertEqual(self.create(self.player_b(), "阿石")[0], 201)                                      # the name is free

    def player_b(self):
        return self.login("1002")

    def test_a_process_that_ends_anywhere_in_it_leaves_all_or_nothing_once_a_server_starts(self):
        self.start()
        self.talked()
        begun = []

        def look(n, last):
            if not begun and self.service.players[self.a.player_id]["character"] is not None:
                self.assertLessEqual(n, 1)
                self.assertEqual((self.unfinished(), self.in_the_log(self.a.player_id)), ({}, []))
                self.assertEqual(self.play_turn(self.a, "#look 看看")["status"], "committed")
            else:
                begun.append(n)
                self.reset()
            return last
        [last, *_] = self.restarts(lambda: self.service.reset_character(self.a.player_id), look)
        self.assertEqual(begun[-1], last)
        self.assertGreater(len(begun), 6)

    def test_a_world_that_must_be_opened_again_anywhere_in_it_does_not_leave_a_half(self):
        def look(found):
            if isinstance(found, PlayError):
                self.assertEqual(found.code, "reset_incomplete")
            self.reset()
        self.assertGreater(self.broken_at_each_step(self.talked, lambda: self.service.reset_character(self.a.player_id), look), 3)

    def test_a_character_made_anew_notes_the_reset_of_the_one_before_wherever_it_stops(self):
        """A character the world does not hold (as a backup leaves it) goes when another is made: that is a reset, and an older
        backup put back later is to have it done again, though the server ended between the two files."""
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        (self.data / "play" / "world" / "players" / f"{a.player_id}.json").unlink()
        self.start()

        def look(n, last):
            held, ended = self.character(a.player_id), self.in_the_log(a.player_id)
            self.assertIn((held, ended), (("阿石", []), (None, ["reset"]), ("新石", ["reset"])))
            if held != "新石":
                self.assertEqual(self.create(a, "新石")[0], 201)
            self.assertEqual((self.in_the_log(a.player_id), self.unfinished()), (["reset"], {}))
            self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
            return held is None
        self.assertGreater(sum(self.restarts(lambda: self.assertEqual(self.create(a, "新石")[0], 201), look)), 3)

    def test_a_log_that_takes_nothing_and_a_restart_between_two_tries_lose_no_line(self):
        """(as the review found it)"""
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        (self.data / "play" / "world" / "players" / f"{a.player_id}.json").unlink()
        self.start()
        with mock.patch.object(self.service, "_append_erasure", side_effect=OSError(28, "full")):
            self.assertEqual(self.create(a, "新石")[0], 503)
        self.assertEqual(set(self.unfinished()[a.player_id]), {"reset"})
        self.later()
        self.restart()
        self.assertEqual([(e["kind"], e["at"]) for e in self.erasures()], [("reset", play_module.rfc3339(self.clock[0]))])   # when it was done
        self.assertEqual(self.create(a, "新石")[0], 201)
        self.assertEqual(len(self.erasures()), 1)


    def test_a_backup_copied_while_a_deletion_was_under_way_has_it_done_again(self):
        """Its copy of the player's words is of before they went, and its copy of players.json of after: nothing in it says that
        anything was begun. The line of the log does, for its time is when it was done."""
        self.start()
        self.talked()
        self.later()
        real, copied, service = self.service._note_erasure, self.base / "copied", self.service

        def copy_the_rest(*args):
            self.later()
            return real(*args)
        since = self.clock[0]                              # the backup begins, and the world is copied first
        shutil.copytree(self.data, copied, ignore=shutil.ignore_patterns("*.lock"))
        with mock.patch.object(service, "_note_erasure", copy_the_rest):
            service.delete_actions(self.a.player_id)
        shutil.copy(self.data / "play" / "players.json", copied / "play" / "players.json")
        self.stopper()
        shutil.rmtree(self.data)
        shutil.copytree(copied, self.data)
        self.assertTrue(self.holding(SECRET))
        self.assertIn("1 deletion(s)", self.after_restore(since))
        self.assertEqual(self.holding(SECRET), [])


# --------------------------------------------------------------------------- a character made


class CreationStepTests(StepCase):
    def none_or_whole(self, a, b) -> str | None:
        """The character is there and plays, or there is none and its name is anybody's."""
        name = self.character(a.player_id)
        self.assertEqual((self.unfinished(), self.in_the_log(a.player_id)), ({}, []))
        self.assertEqual(a.player_id in self.service.world.players, name is not None)
        if name is None:
            self.assertEqual(self.create(b, "阿石")[0], 201)
        else:
            self.assertEqual(self.create(b, "阿石")[3]["error"]["code"], "name_taken")
            self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        return name

    def test_a_process_that_ends_anywhere_in_it_leaves_a_character_or_none(self):
        self.start()
        a, b = self.login("1001"), self.login("1002")
        found = self.restarts(lambda: self.assertEqual(self.create(a, "阿石")[0], 201), lambda n, last: self.none_or_whole(a, b))
        self.assertEqual((found[0], found[-1], found.count("阿石")), (None, "阿石", 1))
        self.assertGreaterEqual(len(found), 4)

    def test_a_world_that_must_be_opened_again_anywhere_in_it_leaves_a_character_or_none(self):
        def prepare():
            self.a, self.b = self.login("1001"), self.login("1002")

        def do():
            status, _, _, body = self.create(self.a, "阿石")
            self.assertIn(status, (201, 503), body)
            return status

        def look(status):
            self.assertEqual(self.none_or_whole(self.a, self.b) is not None, status == 201)
        self.assertGreaterEqual(self.broken_at_each_step(prepare, do, look), 2)

    def test_a_full_disk_and_a_world_that_must_be_opened_again_leave_nobodys_name_taken(self):
        """(as the review found it) It is in the world, the record of it cannot be written, and by then the world takes nothing
        any more: it cannot be taken out again either."""
        self.start()
        a, b = self.login("1001"), self.login("1002")
        real, world = self.service._save_players, self.service.world

        def full():
            if a.player_id in world.players:
                self.break_world()
                raise OSError(28, "No space left on device")
            real()
        with mock.patch.object(self.service, "_save_players", full):
            self.assertEqual(self.create(a, "阿石")[0], 503)
        self.assertIn(a.player_id, world.players)
        self.assertTrue(wait_for(lambda: self.service.world_down is None and self.service.world is not world), "nobody opened it again")
        self.assertIsNone(self.none_or_whole(a, b))

    def test_a_player_the_world_is_busy_with_is_no_name_that_is_taken(self):
        self.start()
        a = self.login("1001")
        with self.service.lock:
            self.service._begin_work(a.player_id, "create")
        self.service.world.add_player(a.player_id, "阿石", "zone-a")
        with mock.patch.object(self.service.world, "remove_player", side_effect=shared_module.PlayerBusy("a turn")):
            status, _, _, body = self.create(a, "阿石")
        self.assertEqual((status, body["error"]["code"]), (503, "server_busy"))
        self.assertEqual(self.create(a, "阿石")[0], 201)

    def test_reset_of_an_unfinished_creation_has_already_begun(self):
        self.start()
        pid = self.login("1001").player_id
        with self.service.lock:
            self.service._begin_work(pid, "create")
        self.service.world.add_player(pid, "阿石", "zone-a")
        with mock.patch.object(self.service, "_end_work", side_effect=OSError("full")), self.assertRaises(PlayError) as caught:
            self.service.reset_character(pid)
        self.assertNotIn(pid, self.service.world.players)
        self.assertNotIsInstance(caught.exception, play_module.NotStarted)
        self.assertEqual(caught.exception.code, "reset_incomplete")
        self.service.reset_character(pid)
        self.assertIsNone(self.service._begun(pid, "create"))

    def test_a_disk_that_stays_full_is_made_good_by_the_periodic_work(self):
        self.start()
        a, b = self.login("1001"), self.login("1002")
        real, world = self.service._save_players, self.service.world

        def full():
            if a.player_id in world.players:
                self.service.players_unsaved = True
                raise OSError(28, "No space left on device")
            real()
        with mock.patch.object(self.service, "_save_players", full), \
                mock.patch.object(world, "remove_player", side_effect=OSError(28, "No space left on device")):
            self.assertEqual(self.create(a, "阿石")[0], 503)
        self.assertEqual((set(self.service.players[a.player_id]["unfinished"]), a.player_id in world.players), ({"create"}, True))
        self.service._save_players_again()                 # (where it stopped the memory alone knew: that is written too)
        self.assertEqual(self.unfinished()[a.player_id]["create"]["step"], "world")
        self.service._unfinished_after = 0
        self.service.tick()
        self.assertIsNone(self.none_or_whole(a, b))

    def test_one_an_earlier_version_left_in_the_world_goes_with_the_next_start_and_one_that_played_stays(self):
        """That version noted nothing. Who took a turn is no creation that failed: a file may have been put back alone."""
        self.start()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.login("1003")
        self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
        self.stopper()
        held = self.play_file("players.json")
        for client in (a, b):
            held["players"][client.player_id]["character"] = None
        self.write_play_file("players.json", held)
        self.start()
        self.assertEqual((set(self.service.world.players), self.unfinished(), self.erasures()), ({b.player_id}, {}, []))
        self.assertEqual(self.create(c, "小滿")[3]["error"]["code"], "name_taken")
        self.assertEqual(self.create(c, "阿石")[0], 201)

    def test_a_world_that_is_full_is_no_name_that_is_taken(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.login("1002")
        with mock.patch.object(play_module, "MAX_PLAYERS", 1), mock.patch.object(shared_module, "MAX_PLAYERS", 1):
            for _ in range(play_module.NAME_FAILURES_PER_HOUR + 1):
                status, got, _, body = self.create(b, "小滿")
                self.assertEqual((status, body["error"]["code"]), (503, "world_full"))
            self.assertIsNotNone(header(got, "retry-after"))
            self.assertEqual(self.create(b, "阿石")[3]["error"]["code"], "name_taken")
            self.service.reset_character(a.player_id)
            self.assertEqual(self.create(b, "小滿")[0], 201)


# --------------------------------------------------------------------------- whose turn it is by then


class TwoWaitTests(StepCase):
    """The periodic work comes to one player after another. What it saw of the second when it began is not what is so when it
    comes to them: they, or an operator, may have done it meanwhile, and gone on."""

    def second_goes_on_while_the_first_is_done(self, prepare, meanwhile):
        """Two players with `prepare(client)` left of them; while the round is at the first, `meanwhile(second)`. The second."""
        self.start()
        for user in ("1001", "1002"):
            prepare(self.login(user))
        clients = {client.player_id: client for client in (self.login("1001"), self.login("1002"))}
        first, second = (clients[pid] for pid in sorted(clients))
        service, seen = self.service, []
        real = service._let_go

        def let_go(pid):
            real(pid)
            if pid == first.player_id and not seen:
                seen.append(pid)
                meanwhile(second)
        with mock.patch.object(service, "_let_go", let_go):
            service._unfinished_after = 0
            service._finish_unfinished()
        self.assertEqual((seen, self.unfinished()), ([first.player_id], {}))
        return second

    def begun(self, kind: str, in_the_world: bool):
        def prepare(client):
            with self.service.lock:
                self.service._begin_work(client.player_id, kind)
            if in_the_world:
                self.service.world.add_player(client.player_id, f"半個{client.user}", "zone-a")
        return prepare

    def test_a_character_made_since_stays(self):
        def unnoted(client):                                  # (as an earlier version left it)
            self.service.world.add_player(client.player_id, f"半個{client.user}", "zone-a")
        for what, prepare in (("a creation", self.begun("create", True)), ("a reset", self.begun("reset", True)),
                              ("a reset of one the world has not", self.begun("reset", False)), ("one nobody noted", unnoted)):
            with self.subTest(what):
                second = self.second_goes_on_while_the_first_is_done(prepare, lambda client: self.assertEqual(self.create(client, "晨星")[0], 201))
                pid, noted = second.player_id, self.in_the_log(second.player_id)
                self.assertEqual((self.character(pid), pid in self.service.world.players), ("晨星", True))
                self.assertEqual(self.play_turn(second, "#look 看看")["status"], "committed")
                self.service._unfinished_after = 0
                self.service.tick()
                self.assertEqual((self.character(pid), self.in_the_log(pid)), ("晨星", noted))
                self.stopper()
                shutil.rmtree(self.data)
                shutil.rmtree(self.log_path.parent)
                self.log_path.parent.mkdir()

    def test_what_a_player_did_after_a_deletion_that_was_given_again_stays(self):
        def prepare(client):
            self.assertEqual(self.create(client, f"玩家{client.user}")[0], 201)
            with self.service.lock:
                self.service._begin_work(client.player_id, "delete")

        def meanwhile(client):
            self.service.delete_actions(client.player_id)
            self.assertEqual(self.play_turn(client, "#look 刪除之後")["status"], "committed")
        second = self.second_goes_on_while_the_first_is_done(prepare, meanwhile)
        self.assertEqual([t["action"] for t in second.call("GET", "/play/v1/turns")[3]["items"]], ["#look 刪除之後"])
        self.assertEqual(self.in_the_log(second.player_id), ["delete"])


# --------------------------------------------------------------------------- a line of the log that was cut


class CutLineTests(StepCase):
    """The process ends, or the power, in the middle of the log's last line. What is there of it is no record, whatever it names."""

    def cut(self, kind: str):
        """(<data> and the log's directory as they were when a `kind` had its line written and was not struck off, the log before
        that line, the line)."""
        self.start()
        self.talked()
        do = {"delete": self.service.delete_actions, "reset": self.service.reset_character}[kind]
        self.service.delete_actions(self.a.player_id)      # (one that is done, before it)
        before, kept, real = self.log_path.read_bytes(), self.base / "cut", self.service._note_erasure
        shutil.rmtree(kept, True)

        def note(*args):
            real(*args)
            shutil.copytree(self.data, kept / "data", ignore=shutil.ignore_patterns("*.lock"))
            shutil.copytree(self.log_path.parent, kept / "outside")
        with mock.patch.object(self.service, "_note_erasure", note):
            do(self.a.player_id)
        line = (kept / "outside" / self.log_path.name).read_bytes()[len(before):]
        self.assertTrue(line.endswith(b"}\n") and line.count(b"\n") == 1)
        return kept, before, line

    def test_whichever_byte_it_stopped_at_the_line_is_written_once_and_whole(self):
        for kind in ("delete", "reset"):
            kept, before, line = self.cut(kind)
            operation = json.loads(line)["operation"]
            for n in range(len(line) + 1):
                with self.subTest(kind=kind, bytes_of_the_line=n):
                    self.as_it_was_at(kept)
                    self.log_path.write_bytes(before + line[:n])
                    self.start()
                    lines = self.log_path.read_bytes()
                    self.assertTrue(lines.startswith(before) and lines.endswith(b"\n"))
                    entries = [json.loads(one) for one in lines.splitlines()]
                    self.assertEqual([e["kind"] for e in entries], ["delete", kind])
                    self.assertEqual([e["operation"] for e in entries].count(operation), 1)
                    self.assertEqual(self.unfinished(), {})
                    self.assertEqual(self.log.getvalue().count("the last line of play.erasure_log was cut short"), int(0 < n < len(line) - 1))
                    self.assertEqual(len(self.service._erasures_since(0)), 2)
            self.stopper()
            shutil.rmtree(self.data)
            self.log_path.unlink()
            (self.log_path.parent / f"{self.log_path.name}.generation").unlink()

    def test_a_restore_reads_past_a_line_that_was_cut_and_does_the_whole_ones_again(self):
        self.start()
        self.talked()
        self.stopper()
        since = self.backup("old")
        self.later()
        self.start()
        self.service.delete_actions(self.a.player_id)
        self.stopper()
        whole = self.log_path.read_bytes()
        for tail in (b"{", whole[:40], whole[:-2], whole[:-1]):
            with self.subTest(tail):
                self.put_back("old")
                self.log_path.write_bytes(whole + tail)
                self.assertIn(f"{2 if tail == whole[:-1] else 1} deletion(s)", self.after_restore(since))
                self.assertEqual(self.holding(SECRET), [])
        self.start()                                       # (and what is noted next stands on a line of its own)
        self.service.delete_actions(self.a.player_id)
        self.assertEqual([json.loads(one)["kind"] for one in self.log_path.read_bytes().splitlines()], ["delete"] * 3)

    def test_what_somebody_else_wrote_there_is_left_and_refused_as_ever(self):
        """A line that is broken and not the last, or the last and none this server begins that way."""
        self.start()
        self.talked()
        self.service.delete_actions(self.a.player_id)
        whole = self.log_path.read_bytes()
        for held in (whole[:40] + b"\n" + whole, b"\n" + whole, whole + b"note: ask Lin", whole + b'{"player": "p_x"', whole + b"[]", whole + whole[:40] + b"\n"):
            with self.subTest(held[-60:]):
                self.log_path.write_bytes(held)
                with self.assertRaisesRegex(play_module.StoreError, "is not a deletion, a reset or a consent withdrawn"):
                    self.service._erasures_since(0)
                self.service.delete_actions(self.a.player_id)       # it is done all the same, and takes none of it away
                after = self.log_path.read_bytes()
                self.assertTrue(after.startswith(held))
                self.assertEqual(json.loads(after.splitlines()[-1])["kind"], "delete")

    def test_an_operation_named_in_a_broken_line_is_not_noted(self):
        kept, before, line = self.cut("delete")
        self.as_it_was_at(kept)
        broken = before + line[:-2] + b"\n" + before
        self.log_path.write_bytes(broken)
        self.start()
        after = self.log_path.read_bytes()
        self.assertTrue(after.startswith(broken))
        self.assertEqual((json.loads(after[len(broken):])["operation"], self.unfinished()), (json.loads(line)["operation"], {}))

    def test_a_consent_withdrawn_mends_it_too(self):
        from theseed_server.settings import PlayConsent
        self.play_overrides["consent"] = PlayConsent(enabled=True)
        self.start()
        a = self.player("1001", "阿石")
        self.service.set_consent(a.player_id, {"collect": True})
        self.log_path.write_bytes(b'{"player_id": "p_0", "kind": "withd')
        self.service.set_consent(a.player_id, {"collect": False})
        self.assertEqual([e["kind"] for e in self.erasures()], ["withdraw"])

    def test_a_line_found_there_is_on_the_disk_before_the_work_is_struck_off(self):
        """(the process that wrote it may have ended before it synced it)"""
        kept, _, _ = self.cut("delete")
        self.as_it_was_at(kept)
        synced, real = [], os.fsync
        log = os.stat(self.log_path)

        def fsync(fd):
            info = os.fstat(fd)
            if (info.st_dev, info.st_ino) == (log.st_dev, log.st_ino):
                synced.append(json.loads((self.data / "play" / "players.json").read_text("utf-8"))["players"][self.a.player_id].get("unfinished") is not None)
            return real(fd)
        with mock.patch.object(play_module.os, "fsync", fsync):
            self.start()
        self.assertEqual((synced[:1], self.unfinished()), ([True], {}))


# --------------------------------------------------------------------------- what an operator is told of it


class ToldTests(StepCase):
    def admin(self, *args) -> tuple[int, str, str]:
        out, err = io.StringIO(), io.StringIO()
        code = play_admin.main(["--data", str(self.data), *args], out, err)
        return code, out.getvalue(), err.getvalue()

    def stuck(self, times: int = 1):
        """A deletion that cannot take what the NPCs remember."""
        with mock.patch.object(self.service.world, "forget_player_memory", side_effect=OSError(28, f"no room for {self.a.player_id}")):
            for _ in range(times):
                with self.assertRaises(PlayError) as caught:
                    self.service.delete_actions(self.a.player_id)
                self.service._unfinished_after = 0
                self.service.tick()
        return caught.exception

    def live_check(self):
        self.done = False
        thread = threading.Thread(target=lambda: wait_for(lambda: self.service.inbox.run(self.service) or self.answered()), daemon=True)
        thread.start()
        try:
            return self.admin("--wait", "20", "unfinished")[0]
        finally:
            self.done = True
            thread.join(10)

    def test_a_clean_server_and_its_files_agree(self):
        self.start()
        self.talked()
        self.assertEqual(self.live_check(), 0)       # this command is itself in taken/
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_work_only_the_running_server_knows_about(self):
        service = self.start()
        for owner, field, value, code in (
                (service, "unwritten", {object()}, 4), (service, "saving", {object()}, 3),
                (service.world, "_unsettled", {"pid"}, 3), (service.world, "_uncommitted", {"pid"}, 4),
                (service.world, "unmigrated", {"pid"}, 4), (service.world, "_world_older", True, 4),
                (service.world, "unsure", {"pid": ()}, 3), (service, "message_ends", {"id": ()}, 4),
                (service, "sessions_unsaved", True, 4), (service, "announcements_unsaved", True, 4),
                (service.blocks, "unsaved", True, 4), (service, "consenting", {"pid"}, 4),
                (service, "busy", {"pid"}, 4), (service, "trimming", {"pid"}, 4), (service, "expiring", True, 4),
                (service, "players_unsaved", True, 4), (service.inbox, "queue", [("name", {}, "pid")], 4)):
            with self.subTest(field), mock.patch.object(owner, field, value):
                self.assertEqual(self.live_check(), code)

    def test_support_in_progress_and_the_file_a_stop_would_leave(self):
        service = self.start()
        player = self.player("1001", "阿石")
        path = self.data / "play/support" / f"{player.player_id}.json"
        started, release = self.support.hold = threading.Event(), threading.Event()
        try:
            self.message(player, SECRET)
            self.assertTrue(started.wait(5))
            pending = path.read_bytes()
            with self.subTest(live=True):
                self.assertEqual(self.live_check(), 4)
                [one] = service.unfinished_work()["unfinished"]
                self.assertEqual((one["kind"], one["player_id"]), ("support", player.player_id))
        finally:
            release.set()
        self.assertTrue(wait_for(lambda: not service.support_running))
        self.assertEqual(self.live_check(), 0)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)
        path.write_bytes(pending)
        code, out, err = self.admin("unfinished")
        self.assertEqual(code, 4, err)
        [one] = json.loads(out)["unfinished"]
        self.assertEqual((one["kind"], one["player_id"]), ("support", player.player_id))
        self.assertNotIn(SECRET, out)
        self.assertEqual(path.read_bytes(), pending)
        self.start()                              # the interrupted answer is failed, not asked for again
        self.assertEqual(self.live_check(), 0)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_support_that_cannot_be_read_is_not_empty(self):
        self.start()
        pid = self.player("1001", "阿石").player_id
        self.stopper()
        path = self.data / "play/support" / f"{pid}.json"
        path.parent.mkdir(exist_ok=True)
        for bad in ("{", '{"seq":0,"messages":[{}]}'):
            with self.subTest(bad):
                path.write_text(bad, "utf-8")
                code, out, err = self.admin("unfinished")
                self.assertEqual((code, out), (1, ""))
                self.assertIn("support", err)
                self.assertNotIn(pid, err)

    def test_a_save_before_its_timeout_is_also_unknown(self):
        service = self.start()
        turn = play_module.Turn({"status": "running"})
        turn.committing = True
        with mock.patch.object(service, "running", {turn}):
            self.assertEqual(self.live_check(), 3)

    def test_turns_still_waiting_or_playing(self):
        service = self.start()
        self.talked()
        [turn] = service.turns[self.a.player_id]
        with mock.patch.dict(turn.rec, status="running", commit_unknown=True):
            self.assertEqual(self.live_check(), 3)
        for status in ("queued", "running"):
            with self.subTest(status), mock.patch.dict(turn.rec, status=status):
                self.assertEqual(self.live_check(), 4)

    def test_only_operator_commands_hold_up_a_rollback(self):
        service = self.start()
        self.login("1001")
        for folder in (INBOX, TAKEN):
            directory = self.data / "play" / folder
            directory.mkdir(parents=True, exist_ok=True)
            (directory / ".DS_Store").write_bytes(b"")
            (directory / "1234567890123-12345678.json").mkdir()
        self.assertEqual(self.live_check(), 0)
        waiting = self.data / "play" / INBOX / "1234567890123-abcdef12.json"
        waiting.write_text('{"command":"pause"}', "utf-8")
        with self.subTest(live=True):
            self.assertIn(INBOX, [one["kind"] for one in service.unfinished_work()["unfinished"]])
        self.stopper()
        with self.subTest(live=False):
            self.assertEqual(self.admin("unfinished")[0], 4)
        waiting.unlink()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def check_paid_retention(self, kind):
        service = self.start(action_retention_days=30, support_retention_days=30)
        player = self.player("1001", "阿石")
        pid = player.player_id
        if kind == "turns":
            self.assertEqual(self.play_turn(player, "#look 看看")["status"], "committed")
            field, index = "turns", service.turn_index
        else:
            self.message(player, SECRET)
            self.assertTrue(wait_for(lambda: not service.support_running))
            field, index = "messages", service.message_index
        rel = f"{kind}/{pid}.json"
        [record] = self.play_file(rel)[field]
        if kind == "support":
            self.assertEqual(record["status"], "answered")
        ident = record["id"]
        quota = self.play_file("quota.json")
        self.assertIn(ident, quota["open"])       # no extra write at the end of each turn or reply
        self.assertNotIn(ident, service.daily.open)
        self.clock[0] += 31 * DAY

        write = service.files.write

        def full(name, value):
            if name == "quota.json":
                raise OSError("no room")
            write(name, value)

        with mock.patch.object(service.files, "write", full):
            service.sweep_retention()
        self.assertEqual(self.play_file(rel)[field], [record])
        self.assertIn(ident, index)
        self.assertEqual(self.play_file("quota.json"), quota)
        self.assertEqual(self.live_check(), 0)

        service.sweep_retention()
        self.assertEqual(self.play_file(rel)[field], [])
        self.assertNotIn(ident, index)
        self.assertEqual(self.play_file("quota.json"), {**quota, "open": {}})
        self.assertEqual(self.live_check(), 0)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_retention_of_a_paid_turn(self):
        self.check_paid_retention("turns")

    def test_retention_keeps_unsettled_messages(self):
        service = self.start(support_retention_days=1)
        pid = self.player("1001", "阿石").player_id
        pending = {"id": "m_waiting", "status": "pending", "created_at": self.now()}
        ending = dict(pending, id="m_ending", status="answered")
        service.messages[pid] = {"seq": 2, "messages": [pending, ending]}
        service.message_ends[ending["id"]] = (pid, ending, dict(ending), None)
        service.sweep_retention(self.now() + 2 * DAY)
        self.assertEqual(service.messages[pid]["messages"], [pending, ending])
        self.assertIn(ending["id"], service.message_ends)

    def test_retention_of_a_paid_message(self):
        self.check_paid_retention("support")

    def test_save_quota_before_trimming_support(self):
        self.play_overrides["rate_limits"] = RateLimits(enabled=False)
        service = self.start()
        pid = self.player("1001", "阿石").player_id
        service.daily.take(pid, "support", self.now(), "m_old")
        service.daily.settle("m_old")
        old = {"id": "m_old", "status": "answered"}
        service.messages[pid] = {"seq": 2, "messages": [old, dict(old, id="m_new")]}
        service.message_index["m_old"] = (pid, old)
        with service.lock, mock.patch.object(play_module, "SUPPORT_RECORDS_KEPT", 1):
            with mock.patch.object(service.files, "write", side_effect=OSError("full")), self.assertRaises(OSError):
                service._write_messages(pid)
            self.assertIn("m_old", service.message_index)
            self.assertIn(old, service.messages[pid]["messages"])
            service._write_messages(pid)
        self.assertNotIn("m_old", service.message_index)
        self.assertEqual(self.play_file("quota.json")["open"], {})

    def check_retry_quota(self, stop):
        service = self.start()
        pid = self.player("1001", "阿石").player_id
        with service.lock:
            day = service.daily.take(pid, "support", self.now(), "m_refund")
            with mock.patch.object(service.files, "write", side_effect=OSError("full")):
                service._give_back_message(pid, "m_refund", {"day": day, "minute": self.now()})
        self.assertIn("m_refund", self.play_file("quota.json")["open"])
        self.assertNotIn("m_refund", service.daily.open)
        if stop:
            self.stopper()
        else:
            service.tick()
        self.assertEqual(self.play_file("quota.json")["open"], {})

    def test_retry_quota_on_tick(self):
        self.check_retry_quota(False)

    def test_retry_quota_at_stop(self):
        self.check_retry_quota(True)

    def test_retention_keeps_a_charge_without_a_record_open(self):
        service = self.start(action_retention_days=30)
        player = self.player("1001", "阿石")
        service.daily.take(player.player_id, "turns", self.now(), "t_missing")
        self.assertEqual(self.play_turn(player, "#look 看看")["status"], "committed")
        self.clock[0] += 31 * DAY
        service.sweep_retention()
        self.assertEqual(set(self.play_file("quota.json")["open"]), {"t_missing"})
        self.assertEqual(self.live_check(), 4)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 4)

    def test_quota_taken_without_a_record_needs_a_start(self):
        service = self.start()
        pid = self.player("1001", "阿石").player_id
        service.daily.take(pid, "support", self.now(), "m_missing")
        self.assertEqual(self.live_check(), 4)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 4)
        self.start()
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_a_refund_missing_from_quota_is_not_a_paid_outcome(self):
        service = self.start()
        player = self.player("1001", "阿石")
        self.support.fail = True
        with mock.patch.object(service, "_give_back_message"):
            self.message(player, SECRET)
            self.assertTrue(wait_for(lambda: not service.support_running))
        self.assertEqual(self.live_check(), 4)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 4)
        self.start()
        self.assertEqual(self.live_check(), 0)
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_a_player_file_ahead_of_the_world_needs_a_start(self):
        self.start()
        self.talked()
        self.stopper()
        path = self.data / "play/world/world.json"
        data = json.loads(path.read_bytes())
        player = path.parent / "players" / f"{self.a.player_id}.json"
        held = player.read_bytes()
        player.unlink()
        with self.subTest(missing=True):
            self.assertEqual(self.admin("unfinished")[0], 1)
        player.write_bytes(held)
        del data["commits"][self.a.player_id]
        path.write_text(json.dumps(data), "utf-8")
        self.assertEqual(self.admin("unfinished")[0], 4)

    def test_recovery_appearing_during_the_live_check(self):
        service = self.start()
        marker = self.data / "play/world/memory/.return"
        command = self.data / "play" / INBOX / "1234567890123-abcdef12.json"

        def finished():
            for path in (marker, command):
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text("{}", "utf-8")
            return set()

        with mock.patch.object(service, "_saves_under_way", finished):
            kinds = [item["kind"] for item in service.unfinished_work()["unfinished"]]
        self.assertCountEqual(kinds, ["world/memory/.return", INBOX])

    def test_recovery_left_on_disk_is_seen_both_times(self):
        self.start()
        self.login("1001")
        paths = [self.data / "play/world" / name for name in ("memory/.return", "pack-change/pending")]
        for live in (True, False):
            if not live:
                self.stopper()
            for path in paths:
                with self.subTest(live=live, marker=path.name):
                    path.parent.mkdir(parents=True, exist_ok=True)
                    path.write_text("{}", "utf-8")
                    try:
                        self.assertEqual(self.live_check() if live else self.admin("unfinished")[0], 4)
                    finally:
                        path.unlink()

    def test_timeout_taking_back_the_check_is_unknown(self):
        self.start()
        with mock.patch.object(play_admin, "_inbox_lock", side_effect=TimeoutError("busy")):
            code, _, err = self.admin("--wait", "0.001", "unfinished")
        self.assertEqual(code, 3, err)
        self.assertIn("not known", err)

    def test_a_command_interrupted_by_a_stop(self):
        self.start()
        self.login("1001")
        self.stopper()
        path = self.data / "play" / TAKEN / "1234567890123-12345678.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{}", "utf-8")
        self.assertEqual(self.admin("unfinished")[0], 4)

    def test_a_world_player_never_made_or_missing_from_the_record(self):
        service = self.start()
        pid = self.player("1001", "阿石").player_id
        with mock.patch.dict(service.players, clear=True):
            self.assertEqual(self.live_check(), 4)
        service.players[pid]["character"] = None
        self.assertEqual(self.live_check(), 4)
        self.stopper()
        path = self.data / "play/players.json"
        data = json.loads(path.read_text("utf-8"))
        data["players"][pid]["character"] = None
        for orphan in (False, True):
            with self.subTest(orphan=orphan):
                if orphan:
                    del data["players"][pid]
                path.write_text(json.dumps(data), "utf-8")
                self.assertEqual(self.admin("unfinished")[0], 4)

    def test_turns_awaiting_an_end_or_a_correction(self):
        self.start()
        self.talked()
        self.stopper()
        path = self.data / "play/turns" / f"{self.a.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        [turn] = data["turns"]
        for changes, code in (({"status": "queued"}, 4), ({"status": "running"}, 4),
                              ({"status": "running", "commit_unknown": True}, 3),
                              ({"status": "voided"}, 4), ({"status": "voided", "commit_mark": None}, 0)):
            with self.subTest(changes):
                path.write_text(json.dumps(dict(data, turns=[dict(turn, **changes)])), "utf-8")
                self.assertEqual(self.admin("unfinished")[0], code)

    def test_offline_unfinished_refuses_restore_and_conflict_markers(self):
        self.start()
        self.login("1001")
        self.stopper()
        for name in ("restore.json", "conflicts.json"):
            path = self.data / "play" / name
            for content in ("{}", "{"):
                with self.subTest(name=name, content=content):
                    path.write_text(content, "utf-8")
                    code, out, err = self.admin("unfinished")
                    self.assertEqual((code, out), (1, ""))
                    self.assertIn(name, err)
            path.unlink()
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_two_of_one_player_in_one_second_are_two(self):
        self.start()
        self.talked()
        pid, start = self.a.player_id, self.clock[0]
        self.clock[0] = start + 0.1
        self.service.delete_actions(pid)
        self.clock[0] = start + 0.8
        real = self.service.world.forget_player_memory

        def slowly(who):
            self.clock[0] = start + 1.2
            return real(who)
        with mock.patch.object(self.service.world, "forget_player_memory", slowly):
            self.service.delete_actions(pid)
        lines = self.erasures()
        self.assertEqual([(e["kind"], e["at"]) for e in lines], [("delete", play_module.rfc3339(start)), ("delete", play_module.rfc3339(start + 1))])
        self.assertEqual(len({e["operation"] for e in lines}), 2)

    def test_the_log_says_which_record_which_step_and_what_went_wrong_and_no_player(self):
        self.start()
        self.talked()
        self.player("1002", "小滿")
        place = sorted(self.service.players).index(self.a.player_id) + 1
        for n in (1, 2):                                   # (and again for another one, once that is done)
            self.assertIn("memory", self.stuck(3).message)
            operation = self.unfinished()[self.a.player_id]["delete"]["id"]
            [line] = [line for line in self.log.getvalue().splitlines() if operation in line]
            self.assertIn(f"a deletion of a player's data stopped at memory: OSError ({os.strerror(28)})", line)
            self.assertIn(f"record {place} of 2, by player id, in <data>/play/players.json", line)
            self.service.delete_actions(self.a.player_id)
            self.assertEqual((self.unfinished(), self.service._unfinished_said), ({}, {}))
        self.assertEqual(self.log.getvalue().count("a player's data stopped at memory"), 2)
        for private in (self.a.player_id, "阿石", "no room"):
            self.assertNotIn(private, self.log.getvalue())

    def test_a_reset_says_its_step_too(self):
        self.start()
        self.talked()
        for owner, name, step in ((self.service, "_write_turns", "turns"), (self.service, "_append_erasure", "erasure log"),
                                  (self.service.world, "_drop_player", "world")):
            with self.subTest(step), mock.patch.object(owner, name, side_effect=OSError(5, "I/O error")):
                with self.assertRaises(PlayError) as caught:
                    self.service.reset_character(self.a.player_id)
                self.assertIn(step, caught.exception.message)
                self.assertEqual(self.unfinished()[self.a.player_id]["reset"]["step"], step)
                self.assertIn(f"a reset stopped part way: OSError ({os.strerror(5)}), at {step} (operation ", self.log.getvalue())
        self.service.reset_character(self.a.player_id)
        self.assertEqual(self.unfinished(), {})

    def test_what_is_not_done_can_be_asked_for_with_a_server_and_without(self):
        self.start()
        self.assertEqual(self.service.unfinished_work(), {"unfinished": []})
        self.stopper()
        code, out, _ = self.admin("unfinished")
        self.assertEqual((code, json.loads(out)), (0, {"unfinished": []}))
        self.start()
        self.talked()
        self.stuck()
        [one] = play_admin.execute(self.service, {"command": "unfinished"})["unfinished"]
        self.assertEqual({k: one[k] for k in ("player_id", "kind", "step", "error")}, {
            "player_id": self.a.player_id, "kind": "delete", "step": "memory", "error": f"OSError ({os.strerror(28)})"})
        self.assertEqual((one["operation"], one["begun"]), (self.unfinished()[self.a.player_id]["delete"]["id"], play_module.rfc3339(self.clock[0])))
        with mock.patch.object(self.service.world, "forget_player_memory", side_effect=OSError(28, "full")):
            self.stopper()
        before = self.files()
        code, out, err = self.admin("unfinished")          # nobody serves the data: it is read, and nothing of it is changed
        self.assertEqual((code, json.loads(out)["unfinished"]), (4, [one]), err)
        self.assertEqual(self.files(), before)
        (self.data / "play" / "players.json").write_text("{", "utf-8")
        code, out, err = self.admin("unfinished")
        self.assertEqual((code, out), (1, ""))
        self.assertIn("players.json", err)

    def test_a_removal_the_world_alone_knows_of_is_told_too(self):
        self.start()
        self.service.world.removing.add("p_" + "0" * 20)
        self.addCleanup(self.service.world.removing.clear)
        self.assertEqual([(one["player_id"], one["kind"], one["operation"]) for one in self.service.unfinished_work()["unfinished"]],
                         [("p_" + "0" * 20, "reset", None)])

    def test_only_what_is_known_to_be_nothing_is_told_as_nothing(self):
        """A step back to an earlier version goes by exit status 0."""
        self.start()
        self.talked()
        world = self.data / "play" / "world" / "players" / f"{self.a.player_id}.json"
        code, out, err = self.admin("--wait", "0", "unfinished")
        self.assertEqual((code, out), (2, ""))                               # (with an answer nobody waits for there is none)
        self.assertIn("--wait 0", err)
        code, out, err = self.admin("--wait", "0.3", "unfinished")            # (nobody carries commands out in this test)
        self.assertEqual((code, out), (3, ""))
        self.assertIn("did not answer in that time: whether anything is unfinished is not known", err)
        self.assertEqual(list((self.data / "play" / INBOX).glob("*.json")), [])
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)
        self.assertEqual(self.admin("--wait", "0", "unfinished")[0], 2)
        held = json.loads(world.read_text("utf-8"))
        world.write_text(json.dumps({**held, "removing": True}), "utf-8")
        code, out, _ = self.admin("unfinished")
        self.assertEqual((code, [(one["player_id"], one["kind"]) for one in json.loads(out)["unfinished"]]), (4, [(self.a.player_id, "reset")]))
        for spoil in (lambda: world.write_text("{", "utf-8"), lambda: world.write_text(json.dumps({**held, "removing": "no"}), "utf-8"),
                      lambda: (world.unlink(), world.mkdir()), lambda: shutil.rmtree(world.parent) or world.parent.write_text("", "utf-8")):
            spoil()
            code, out, err = self.admin("unfinished")
            self.assertEqual((code, out), (1, ""), err)
            self.assertNotIn(self.a.player_id, err)

    def test_a_world_that_cannot_be_read_or_is_not_whole_is_not_one_with_nothing_unfinished(self):
        self.start()
        self.player("1001", "阿石")
        self.stopper()
        world = self.data / "play" / "world"
        whole = (world / "world.json").read_bytes()
        self.assertEqual(self.admin("unfinished")[0], 0)
        for what, spoil in (("cut", lambda: (world / "world.json").write_bytes(whole[:-9])), ("no world", lambda: (world / "world.json").write_text("{}", "utf-8")),
                            ("no text", lambda: (world / "world.json").write_bytes(b"\xff")), ("a directory", lambda: ((world / "world.json").unlink(), (world / "world.json").mkdir())),
                            ("gone, and the players are there", lambda: (world / "world.json").rmdir())):
            with self.subTest(what):
                spoil()
                code, out, err = self.admin("unfinished")
                self.assertEqual((code, out), (1, ""), err)
                self.assertIn("<data>/play/world", err)
        self.assertIn("not whole", err)
        with mock.patch.object(shared_module.SharedSave, "read_world", side_effect=OSError(13, "Permission denied")):
            (world / "world.json").write_bytes(whole)
            self.assertEqual(self.admin("unfinished")[:2], (1, ""))
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_data_without_a_shared_world_is_told_by_its_players_record_alone(self):
        self.start()
        self.player("1001", "阿石")
        self.stopper()
        world = self.data / "play" / "world"
        shutil.rmtree(world)
        self.assertEqual(self.admin("unfinished")[0], 0)
        (world / "memory").mkdir(parents=True)             # (one whose making stopped before its first file)
        self.assertEqual(self.admin("unfinished")[0], 0)

    def test_a_world_that_waits_to_be_opened_again_tells_nothing(self):
        """What the server holds of it then is of before; what is there is seen once it is open."""
        self.start()
        self.talked()
        service = self.service
        with mock.patch.object(service, "_open_world", side_effect=OSError(5, "I/O error")):
            self.break_world()
            for down in (False, True):                     # (the world knows it first, and then the service)
                with self.subTest(the_service_knows=down):
                    if down:
                        service._world_failed(shared_module.WorldNeedsReopen("a test"))
                        service._reopen_thread.join(20)
                        self.assertIsNotNone(service.world_down)
                    self.done = False
                    thread = threading.Thread(target=lambda: wait_for(lambda: service.inbox.run(service) or self.answered()), daemon=True)
                    thread.start()
                    code, out, err = self.admin("--wait", "20", "unfinished")
                    self.done = True
                    thread.join(10)
                    self.assertEqual((code, out), (3, ""), err)
                    self.assertIn("現在無法確定，請稍後再查", err)
        service._reopen_after = 0
        service.tick()
        self.assertTrue(wait_for(lambda: service.world_down is None))
        self.assertEqual(service.unfinished_work(), {"unfinished": []})
        with mock.patch.object(service, "world_down", "a test"), self.assertRaises(PlayError) as caught:      # (its word alone is enough)
            service.unfinished_work()
        self.assertEqual(caught.exception.code, "not_known")

    def test_its_help_says_what_each_exit_status_means(self):
        for args in (["--help"], ["--data", "x", "unfinished", "--help"]):
            said = io.StringIO()
            with contextlib.redirect_stdout(said):
                self.assertEqual(play_admin.main(args), 0)
            words = " ".join(said.getvalue().split())
            self.assertRegex(words, "0 only when it is known that there are none, 4 when there are, 1 when it cannot be read or is not whole, "
                                    r"3 when it cannot be told now \(no answer came, or the world is being opened again\), 2 with")

    def test_a_directory_that_is_none_of_a_servers_is_not_one_with_nothing_unfinished(self):
        self.data.mkdir(mode=0o700)
        code, out, err = self.admin("unfinished")
        self.assertEqual((code, out, list(self.data.iterdir())), (1, "", []), err)
        self.assertIn("play API", err)
        (self.data / "play").mkdir(mode=0o700)
        self.assertEqual(self.admin("unfinished")[:2], (1, ""))
        self.start()
        self.stopper()
        self.assertEqual(self.admin("unfinished")[0], 0)                      # (a server's, with nobody in it yet)
        self.start()
        self.player("1001", "阿石")
        self.stopper()
        (self.data / "play" / "players.json").unlink()
        self.assertEqual(self.admin("unfinished")[0], 1)                      # the world has players and nobody says whose they are

    def test_a_server_that_starts_or_stops_meanwhile_is_not_taken_for_an_answer(self):
        self.start()
        self.stopper()
        with mock.patch.object(play_admin, "_server_holds", side_effect=[False, True]):
            self.assertEqual(self.admin("unfinished")[0], 3)                  # it began while the files were read
        with mock.patch.object(play_admin, "_server_holds", side_effect=OSError(13, "Permission denied")):
            code, out, err = self.admin("unfinished")
        self.assertEqual((code, out), (1, ""), err)
        with mock.patch.object(play_admin, "_server_holds", side_effect=[True, False, False]):
            self.assertEqual(self.admin("--wait", "0.3", "unfinished")[0], 0)  # it stopped before it answered: the files are read
        self.assertEqual(list((self.data / "play" / INBOX).glob("*.json")), [])

    def test_a_removal_half_done_in_this_very_world_is_told(self):
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service.world, "_records_go", side_effect=OSError(5, "I/O error")), self.assertRaises(OSError):
            self.service.world.remove_player(a.player_id, records=lambda pid: None)
        self.assertEqual([(one["player_id"], one["kind"]) for one in self.service.unfinished_work()["unfinished"]], [(a.player_id, "reset")])

    def test_players_on_a_redirected_code_page(self):
        self.start()
        self.player("1001", "阿石")
        for encoding in ("cp1252", "utf-8"):
            with self.subTest(encoding=encoding), io.TextIOWrapper(io.BytesIO(), encoding=encoding) as out:
                self.done = False
                thread = threading.Thread(target=lambda: wait_for(lambda: self.service.inbox.run(self.service) or self.answered()), daemon=True)
                thread.start()
                err = io.StringIO()
                try:
                    code = play_admin.main(["--data", str(self.data), "--wait", "20", "players"], out, err)
                finally:
                    self.done = True
                    thread.join(10)
                self.assertEqual(code, 0, err.getvalue())
                out.seek(0)
                text = out.read()
                self.assertEqual(json.loads(text)["players"][0]["character"], "阿石")
                if encoding == "utf-8":
                    self.assertIn("阿石", text)

    def test_the_command_line_asks_the_server_that_runs(self):
        self.start()
        self.talked()
        self.stuck()
        thread = threading.Thread(target=lambda: wait_for(lambda: self.service.inbox.run(self.service) or self.answered()), daemon=True)
        thread.start()
        code, out, err = self.admin("--wait", "20", "unfinished")
        self.done = True
        thread.join(10)
        self.assertEqual((code, [one["step"] for one in json.loads(out)["unfinished"]]), (4, ["memory"]), err)

    done = False

    def answered(self) -> bool:
        return self.done


# --------------------------------------------------------------------------- the others that write more than one file


class OtherStepTests(StepCase):
    """Nothing notes that these are under way: what each step leaves is judged by the files themselves."""

    def test_a_turn(self):
        self.start()
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]  # noqa: E731
        full, seen = left(), set()

        def look(n, last):
            turns = a.call("GET", "/play/v1/turns")[3]["items"]
            status = turns[0]["status"] if turns else None
            rung = "harbor_bell_rung" in self.service.world.committed_layer().world_flags["zone-a"]
            self.assertEqual((rung, full - left()), (status == "committed", int(status == "committed")), status)
            self.assertEqual(len(a.call("GET", "/play/v1/announcements")[3]["items"]), int(rung))
            seen.add(status)
            self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.restarts(lambda: self.play_turn(a, f"#bell {SECRET}"), look)
        self.assertEqual(seen, {None, "voided", "committed"})

    def test_a_message_to_support(self):
        self.start()
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"]  # noqa: E731
        full, seen = left(), set()

        def ask():
            self.message(a, "我在哪裡？")
            self.assertTrue(wait_for(lambda: not self.service.support_running))

        def look(n, last):
            items = a.call("GET", "/play/v1/support/messages")[3]["items"]
            status = items[0]["status"] if items else None
            self.assertEqual(full - left(), int(status == "answered"), status)
            seen.add(status)
        self.restarts(ask, look)
        self.assertEqual(seen, {None, "failed", "answered"})

    def test_a_sign_in_and_the_end_of_a_membership(self):
        self.start()
        a = self.player("1001", "阿石")

        def sign_in():
            self.new = self.login("1002", "新人")

        def look(n, last):
            known = "1002" in self.service.by_discord
            status = self.new.call("GET", "/play/v1/session")[0]
            self.assertIn((known, status), ((False, 401), (True, 401), (True, 200)))
            self.assertEqual(self.login("1002").call("GET", "/play/v1/session")[0], 200)
        self.restarts(sign_in, look)

        def ended():
            with self.service.lock:
                self.service._mark_not_member(a.player_id, self.clock[0])

        def look(n, last):
            self.assertEqual(a.call("GET", "/play/v1/me")[0], 200 if n == 0 else 403)
        self.assertGreaterEqual(len(self.restarts(ended, look)), 3)

    def test_a_membership_that_ended_is_so_in_both_files_after_a_start_and_one_begun_anew_is_not_ended_by_the_old(self):
        self.start()
        a = self.player("1001", "阿石")

        def ended():
            with self.service.lock:
                self.service._mark_not_member(a.player_id, self.clock[0])

        def look(n, last):
            self.service.tick()
            self.assertEqual((self.service.players[a.player_id]["member"], self.play_file("players.json")["players"][a.player_id]["member"]), (n == 0,) * 2)
        self.restarts(ended, look)
        for _ in range(2):                                 # they come back (in the very same moment, by this clock), twice
            self.assertEqual(a.call("GET", "/play/v1/me")[0], 403)
            again = self.login("1001")
            self.restart()
            self.assertTrue(self.service.players[a.player_id]["member"])
            self.assertEqual((again.call("GET", "/play/v1/me")[0], a.call("GET", "/play/v1/me")[0]), (200, 403))       # the old one stays ended
            ended()
            self.restart()
            self.assertFalse(self.service.players[a.player_id]["member"])

    def test_who_signed_in_since_with_a_version_that_tells_no_memberships_apart_stays_a_member(self):
        """(a step back and up again) That version let them in and left the name of the membership as it was."""
        self.start()
        old, new = self.player("1001", "阿石"), self.login("1001")
        self.stopper()
        held = self.play_file("sessions.json")
        first = held["sessions"][play_module._hash(old.cookie)]
        first.update(revoked="not_member", ended=self.play_file("players.json")["players"][old.player_id]["membership"])
        self.write_play_file("sessions.json", held)
        self.start()
        self.assertEqual((new.call("GET", "/play/v1/me")[0], old.call("GET", "/play/v1/me")[0]), (200, 403))

    def test_a_record_of_before_memberships_were_told_apart_is_read_the_same_way(self):
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        held = self.play_file("players.json")
        del held["players"][a.player_id]["membership"]
        self.write_play_file("players.json", held)
        self.start()
        with mock.patch.object(self.service, "_save_players", side_effect=OSError(28, "full")), self.service.lock, self.assertRaises(OSError):
            self.service._mark_not_member(a.player_id, self.clock[0])
        with mock.patch.object(self.service.files, "write", side_effect=OSError(28, "full")):      # (killed: the stop writes nothing either)
            self.stopper()
        self.assertTrue(self.play_file("players.json")["players"][a.player_id]["member"])
        self.start()
        self.assertFalse(self.service.players[a.player_id]["member"])
        self.assertEqual(self.login("1001").call("GET", "/play/v1/me")[0], 200)

    def test_a_membership_whose_record_could_not_be_written_is_written_by_the_periodic_work(self):
        for by in ("the periodic work", "the stop"):
            with self.subTest(by):
                shutil.rmtree(self.data, True)
                self.start()
                a = self.player("1001", "阿石")
                real = self.service.files.write

                def full(rel, value, real=real):
                    if rel == "players.json":
                        raise OSError(28, "No space left on device")
                    return real(rel, value)
                with mock.patch.object(self.service.files, "write", full), self.service.lock, self.assertRaises(OSError):
                    self.service._mark_not_member(a.player_id, self.clock[0])
                self.assertTrue(self.play_file("players.json")["players"][a.player_id]["member"])
                if by == "the periodic work":
                    self.service.tick()
                    self.assertFalse(self.play_file("players.json")["players"][a.player_id]["member"])
                    with mock.patch.object(self.service.files, "write", side_effect=AssertionError("written again though it is there")):
                        self.service._save_players_again()
                self.stopper()
                self.assertFalse(self.play_file("players.json")["players"][a.player_id]["member"])

    def test_a_membership_nobody_could_ask_about_is_written_though_the_sessions_cannot_be(self):
        self.start()
        a = self.login("1001")
        rec = self.service.players[a.player_id]
        rec["recheck_failures"] = play_module.MAX_RECHECK_FAILURES - 1
        self.discord.unavailable, due = True, rec["next_check"]
        with mock.patch.object(self.service, "_save_sessions", side_effect=OSError(28, "full")), self.assertRaises(OSError):
            self.service._ask_membership(a.player_id, "1001", due, due)
        self.assertNotEqual(rec["next_check"], due)
        self.assertEqual(self.play_file("players.json")["players"], self.service.players)

    def test_an_announcement_only_the_memory_has_is_written_by_the_stop(self):
        self.start()
        a = self.player("1001", "阿石")
        real = self.service.files.write

        def full(rel, value):
            if rel == "announcements.json":
                raise OSError(28, "No space left on device")
            return real(rel, value)
        with mock.patch.object(self.service.files, "write", full):
            self.play_turn(a, "#bell 敲鐘")
            self.assertEqual(len(a.call("GET", "/play/v1/announcements")[3]["items"]), 1)
        self.stopper()
        self.assertEqual(len(self.play_file("announcements.json")["items"]), 1)

    def test_a_consent_withdrawn(self):
        """The log comes first, so a rollback never brings back one that was withdrawn; until the record says so too the player
        was told of nothing, and sends it again."""
        from theseed_server.settings import PlayConsent
        self.play_overrides["consent"] = PlayConsent(enabled=True)
        self.start()
        a = self.player("1001", "阿石")
        self.service.set_consent(a.player_id, {"collect": True})

        def look(n, last):
            state = a.call("GET", "/play/v1/me")[3]["me"]["consent"]["state"]
            self.assertIn((state, "withdraw" in self.in_the_log(a.player_id)), (("granted", False), ("granted", True), ("declined", True)))
            self.assertEqual(state == "declined", n == last)
            self.service.set_consent(a.player_id, {"collect": False})
            self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["consent"]["state"], "declined")
        self.restarts(lambda: self.service.set_consent(a.player_id, {"collect": False}), look)

    def test_a_retention_sweep(self):
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.play_turn(a, f"#look {SECRET}")
        self.clock[0] += 31 * DAY
        self.play_overrides["action_retention_days"] = 30

        def look(n, last):
            self.service.sweep_retention()                # (every start makes one, with its first round)
            self.assertEqual([name for name in self.holding(SECRET) if "memory" not in name], [])
            self.assertEqual(self.play_turn(self.login("1001"), "#look 看看")["status"], "committed")
        self.restarts(self.service.sweep_retention, look)


# --------------------------------------------------------------------------- an operator's command


class CommandStepTests(StepCase):
    NAME = "1800000000000-0000abcd.json"

    def leave(self, command: dict) -> None:
        self.service.root.makedirs(INBOX)
        self.service.root.write_atomic(f"{INBOX}/{self.NAME}", json.dumps(command).encode("utf-8"))

    def answer(self) -> dict | None:
        path = self.data / "play" / DONE / self.NAME
        return json.loads(path.read_text("utf-8")) if path.exists() else None

    def check_claim(self, operation):
        service = self.start()
        self.leave({"command": "pause"})
        with mock.patch.object(SaveRoot, operation, side_effect=OSError("full")):
            service.inbox.run(service)
        self.assertTrue((self.data / "play" / TAKEN / self.NAME).exists())
        self.assertIn(TAKEN, [item["kind"] for item in service.unfinished_work()["unfinished"]])

    def test_failed_answer_leaves_a_claim(self):
        self.check_claim("write_atomic")

    def test_failed_removal_leaves_a_claim(self):
        self.check_claim("remove")

    def test_unknown_claims(self):
        service = self.start()
        with mock.patch.object(service.inbox, "interrupted", None), self.assertRaises(PlayError) as caught:
            service.unfinished_work()
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "not_known"))

    def test_an_answer_that_was_written_is_the_answer_wherever_the_process_ended(self):
        self.start()
        self.leave({"command": "notice", "text": "維護公告"})
        said = []

        def look(n, last):
            answer, notices = self.answer(), sum(i["kind"] == "notice" for i in self.service.announcements["items"])
            self.assertFalse((self.data / "play" / TAKEN / self.NAME).exists())
            if answer["ok"]:
                self.assertEqual(notices, 1)
            else:
                self.assertIn("interrupted", answer["error"])
                self.assertLessEqual(notices, 1)
            said.append(answer["ok"])
        self.restarts(self.service.tick, look)
        self.assertEqual(said[-2:], [True, True])                          # (answered; and let go of)
        self.assertIn(False, said)

    def test_only_what_is_an_answer_is_kept_and_one_that_cannot_be_read_is_not_written_over(self):
        for held, kept in (({"ok": True, "result": 1}, True), ({"ok": False, "error": "no"}, True), ({"ok": "yes"}, False), ([], False)):
            with self.subTest(held=held):
                shutil.rmtree(self.data, True)
                self.start()
                self.stopper()
                for place, value in ((TAKEN, {"command": "pause"}), (DONE, held)):
                    (self.data / "play" / place).mkdir(parents=True, exist_ok=True)
                    (self.data / "play" / place / self.NAME).write_text(json.dumps(value), "utf-8")
                real, failures = play_admin.SaveRoot.read_bytes, [1]

                def flaky(root, rel, real=real, failures=failures, **kw):
                    if str(rel).startswith(DONE) and failures[0]:
                        failures[0] -= 1
                        raise OSError(5, "I/O error")
                    return real(root, rel, **kw)
                with mock.patch.object(play_admin.SaveRoot, "read_bytes", flaky):
                    self.start()
                    self.assertEqual(self.answer(), held)
                    self.assertTrue((self.data / "play" / TAKEN / self.NAME).exists())
                    self.service.tick()
                self.assertEqual(self.answer() == held, kept)
                self.assertFalse((self.data / "play" / TAKEN / self.NAME).exists())
                self.stopper()

    def test_a_removal_that_was_interrupted_is_finished_and_not_only_said_to_be(self):
        self.start()
        self.talked()
        self.leave({"command": "delete-actions", "player": self.a.player_id, "when_started": True})

        def carried_out():
            self.service.inbox.run(self.service, waiting_apart=False)        # (in this thread: each moment is of one write)
            self.assertTrue(self.answer()["ok"])

        def look(n, last):
            answer = self.answer()
            gone = self.holding(SECRET) == []
            self.assertTrue(gone or not answer["ok"] and self.unfinished() == {})
            if answer["ok"] or self.in_the_log(self.a.player_id):
                self.assertTrue(gone)
        self.restarts(carried_out, look)


assert DAY and header


if __name__ == "__main__":
    unittest.main()
