#!/usr/bin/env python3
"""What the last review before a release found of the play API's service, each as a player or an operator meets it: a
rollback done again in any order, whose records are whose, what support reads and counts, how long a player who left the
Discord guild keeps their sessions, whose page an answer is for, and what a stop or a full disk leaves behind.

    python server/seed-server/tests/test_play_release.py
"""

from __future__ import annotations

import io
import json
import os
import shutil
import sys
import threading
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import DAY, ORIGIN, T0, PlayCase, all_headers, header, plan, scene  # noqa: E402

from theseed.core.errors import MalformedResponse  # noqa: E402
from theseed_server import app as server_app  # noqa: E402
from theseed_server import play as play_module  # noqa: E402
from theseed_server.play import Support, SupportUnavailable  # noqa: E402
from theseed_server.play_discord import Member  # noqa: E402
from theseed_server.play_store import StoreError, parse_rfc3339, rfc3339  # noqa: E402
from theseed_server.play_support import ModelSupport  # noqa: E402
from theseed_server.settings import PlayTravel, RateLimits  # noqa: E402


class ReleaseCase(PlayCase):
    """`play.erasure_log` outside <data>, backups of <data>, and starts with --after-restore."""

    def setUp(self):
        super().setUp()
        self.log_path = self.base / "outside" / "erasures.jsonl"
        self.log_path.parent.mkdir()
        self.play_overrides = {"erasure_log": str(self.log_path)}
        self.after = None
        self.extra = {}
        plain = self.settings
        self.settings = lambda **play: replace(plain(**play), after_restore=self.after, **self.extra).check()

    @property
    def data(self) -> Path:
        return self.base / "data"

    def play_file(self, rel: str) -> dict:
        return json.loads((self.data / "play" / rel).read_text("utf-8"))

    def write_play_file(self, rel: str, value) -> None:
        (self.data / "play" / rel).write_text(json.dumps(value, ensure_ascii=False), "utf-8")

    def backup(self, name: str) -> float:
        """A copy of <data> while the server is stopped; when it began."""
        shutil.copytree(self.data, self.base / name, ignore=shutil.ignore_patterns("*.lock"))
        return self.clock[0]

    def put_back(self, name: str) -> None:
        shutil.rmtree(self.data)
        shutil.copytree(self.base / name, self.data)

    def after_restore(self, since: float):
        """A start with --after-restore, stopped again; its log. The next start is one without."""
        self.after = since
        try:
            self.start()
            self.stopper()
            return self.log.getvalue()
        finally:
            self.after = None

    def erasures(self) -> list[dict]:
        return [json.loads(line) for line in self.log_path.read_text("utf-8").splitlines()] if self.log_path.exists() else []

    def later(self, seconds: float = 100) -> None:
        self.clock[0] += seconds

    def character(self, pid: str) -> str | None:
        held = self.service.players[pid].get("character")
        return held and held["name"]


# --------------------------------------------------------------------------- 1, 2: a rollback


class RollbackOrderTests(ReleaseCase):
    def two_backups(self, erase) -> tuple:
        """One backup from before something was erased, one from after, with what the player did since in it."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 從前")
        self.stopper()
        old = self.backup("old")
        self.later()
        self.start()
        erase(a)
        at = self.erasures()[-1]["at"]
        self.later()
        return a, old, at

    def test_a_reset_done_again_after_an_older_backup_takes_nothing_from_a_newer_one(self):
        a, old, at = self.two_backups(lambda a: self.service.reset_character(a.player_id))
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "新石"})[0], 201)
        self.assertEqual(self.play_turn(a, "#look 新的開始")["status"], "committed")
        self.stopper()
        new = self.backup("new")
        self.later(1000)
        self.put_back("old")
        self.assertIn("1 deletion(s), reset(s)", self.after_restore(old))
        self.assertEqual([(e["kind"], e["at"]) for e in self.erasures()], [("reset", at)])     # the one that was asked for
        self.later(1000)
        self.put_back("new")
        self.after_restore(new)
        self.start()
        self.assertEqual(self.character(a.player_id), "新石")
        self.assertEqual(len(self.service.turns[a.player_id]), 1)
        self.assertEqual(len(self.erasures()), 1)

    def test_a_deletion_done_again_after_an_older_backup_takes_nothing_from_a_newer_one(self):
        a, old, at = self.two_backups(lambda a: self.service.delete_actions(a.player_id))
        self.play_turn(a, "#lit 刪除之後")
        self.stopper()
        new = self.backup("new")
        self.later(1000)
        self.put_back("old")
        self.after_restore(old)
        self.assertEqual([(e["kind"], e["at"]) for e in self.erasures()], [("delete", at)])
        self.start()
        self.assertEqual(self.service.turns[a.player_id], [])                        # it was done again
        self.assertEqual(self.service.players[a.player_id]["actions_deleted_at"], parse_rfc3339(at))      # as of then
        self.stopper()
        self.later(1000)
        self.put_back("new")
        self.after_restore(new)
        self.start()
        self.assertEqual([t.rec["action"] for t in self.service.turns[a.player_id]], ["#lit 刪除之後"])

    def test_a_reset_the_backup_was_in_the_middle_of_is_no_new_one_either(self):
        """The open of the world finishes it: the log has its line already."""
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service, "_note_erasure", side_effect=OSError(28, "full")), \
                self.assertRaises(play_module.PlayError):
            self.service.reset_character(a.player_id)
        self.stopper()
        old = self.backup("old")
        self.later()
        self.start()                                        # (this start finishes it)
        self.assertEqual([e["kind"] for e in self.erasures()], ["reset"])
        self.later()
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "新石"})[0], 201)
        self.stopper()
        new = self.backup("new")
        self.later(1000)
        self.put_back("old")
        self.after_restore(old)
        self.assertEqual(len(self.erasures()), 1)
        self.put_back("new")
        self.after_restore(new)
        self.start()
        self.assertEqual(self.character(a.player_id), "新石")

    def test_a_restore_is_not_done_while_a_reset_of_the_backup_is_not(self):
        """The backup is in the middle of a reset the log has; the player's file cannot be removed. The world opens all the
        same, but nothing says that the restore was done, and no reset of today comes of it later."""
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service, "_note_erasure", side_effect=OSError(28, "full")), \
                self.assertRaises(play_module.PlayError):
            self.service.reset_character(a.player_id)
        self.stopper()
        old = self.backup("old")
        self.later()
        self.start()
        self.later()
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "新石"})[0], 201)
        self.stopper()
        new = self.backup("new")
        self.later(1000)
        self.put_back("old")
        from theseed.fs import SaveRoot
        real = SaveRoot.remove

        tries = []

        def stuck(root, rel, times=99):
            if rel == f"players/{a.player_id}.json":
                tries.append(1)
                if len(tries) <= times:
                    raise OSError(5, "I/O error")
            return real(root, rel)
        with mock.patch.object(SaveRoot, "remove", stuck), \
                self.assertRaises(StoreError) as caught:
            self.after_restore(old)
        self.assertIn("--after-restore again", str(caught.exception))
        self.assertTrue((self.data / "play" / "restore.json").exists())
        self.assertFalse((self.data / "play" / "restored.json").exists())
        with self.assertRaises(StoreError):
            self.start()                                               # (nor does any other start go on)
        tries.clear()
        with mock.patch.object(SaveRoot, "remove", lambda root, rel: stuck(root, rel, 1)):
            self.after_restore(old)                                    # the open cannot, and then it can: it is finished now
        self.assertEqual((len(tries), len(self.erasures())), (2, 1))
        self.start()
        self.stopper()
        self.assertEqual(len(self.erasures()), 1)
        self.put_back("new")
        self.after_restore(new)
        self.start()
        self.assertEqual(self.character(a.player_id), "新石")

    def test_a_restore_is_not_done_while_a_reset_nobody_noted_is_not(self):
        """The reset was never finished before the backup nor after it: the log has no line of it."""
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service, "_note_erasure", side_effect=OSError(28, "full")), \
                self.assertRaises(play_module.PlayError):
            self.service.reset_character(a.player_id)
        self.stopper()
        old = self.backup("old")
        # what the service keeps of the character cannot be written, so nothing of the reset is noted either
        with mock.patch.object(play_module.PlayService, "_forget_character", side_effect=OSError(28, "full")), \
                self.assertRaises(StoreError):
            self.after_restore(old)
        self.assertTrue((self.data / "play" / "restore.json").exists())
        self.assertFalse((self.data / "play" / "restored.json").exists())
        self.after_restore(old)
        self.assertEqual([(e["kind"], e["player_id"]) for e in self.erasures()], [("reset", a.player_id)])
        self.start()
        self.assertFalse(self.service.world.removing)

    def test_a_reset_that_was_never_finished_is_noted_when_the_rollback_finishes_it(self):
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service, "_note_erasure", side_effect=OSError(28, "full")), \
                self.assertRaises(play_module.PlayError):
            self.service.reset_character(a.player_id)
        self.stopper()
        self.after_restore(self.clock[0])
        self.assertEqual([(e["kind"], e["player_id"]) for e in self.erasures()], [("reset", a.player_id)])

    def test_given_again_once_it_was_done_it_takes_nothing_of_what_players_did_since(self):
        """A start may have done all of it and served, and only its health check failed: the same command again is then a
        start like any other. The same backup put back a second time is another matter."""
        a, old, _ = self.two_backups(lambda a: self.service.reset_character(a.player_id))
        self.stopper()
        self.put_back("old")
        self.after_restore(old)
        self.start()
        a = self.login("1001")
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "回來了"})[0], 201)
        self.stopper()
        self.assertIn("was done already", self.after_restore(old))
        self.start()
        self.assertEqual(self.character(a.player_id), "回來了")
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.stopper()
        shutil.copytree(self.base / "old", self.data, dirs_exist_ok=True)      # (over what is there: what says it was done stays)
        self.assertTrue((self.data / "play" / "restored.json").exists())
        self.assertIn("1 deletion(s), reset(s)", self.after_restore(old))
        self.start()
        self.assertIsNone(self.character(a.player_id))

    def test_restore_only_never_takes_commands_or_announces_a_server(self):
        from theseed_server.play_admin import Inbox
        self.start()
        self.stopper()
        self.after, self.extra = self.now(), {"restore_only": True}
        given = {"discord": self.discord, "models": self.model, "support": None, "now": self.now}
        command = self.data / "play/admin/inbox/1800000000000-12345678.json"
        with mock.patch.object(Inbox, "_say_name") as announce:
            server_app.restore_only(self.settings(), log=io.StringIO(), play=given)
            command.parent.mkdir(exist_ok=True)
            command.write_text('{"command":"pause"}', "utf-8")
            server_app.restore_only(self.settings(), log=io.StringIO(), play=given)
            self.assertTrue(command.is_file())
            announce.assert_not_called()
        self.after, self.extra = None, {}
        self.start()
        self.assertTrue(self.service.paused)

    def test_the_restore_can_be_done_without_serving_anybody(self):
        a, old, _ = self.two_backups(lambda a: self.service.reset_character(a.player_id))
        self.stopper()
        self.put_back("old")
        self.after, self.extra = old, {"restore_only": True}
        out = io.StringIO()
        with mock.patch.object(server_app, "Server", side_effect=AssertionError("it listened")):
            server_app.restore_only(self.settings(), log=out, play={
                "discord": self.discord, "models": self.model, "support": None, "now": self.now, "background": False})
        self.assertIn("1 deletion(s), reset(s)", out.getvalue())
        self.assertIn("nothing was served", out.getvalue())
        self.assertFalse((self.data / "play" / "restore.json").exists())
        self.after, self.extra = None, {}
        self.start()
        self.assertIsNone(self.character(a.player_id))

    def test_the_command_line_ends_after_the_restore_and_says_whether_it_was_done(self):
        config = self.base / "server.json"
        config.write_text(json.dumps({"allowed_origins": [ORIGIN], "play": {
            "enabled": True, "erasure_log": str(self.log_path), "auth": {
                "discord_client_id": "123", "discord_guild_id": "456", "redirect_uri": test_play.REDIRECT,
                "post_login_path": "/"}}}), "utf-8")
        args = ["--root", str(test_play.PACK), "--data", str(self.data), "--config", str(config), "--port", "0", "--restore-only"]
        err = io.StringIO()
        secret = {"SEED_DISCORD_CLIENT_SECRET": "s" * 32, "SEED_DISCORD_BOT_TOKEN": "b" * 32}
        with mock.patch("sys.stderr", err), mock.patch.dict("os.environ", secret):
            self.assertEqual(server_app.main(args), 2)
            self.assertIn("--restore-only", err.getvalue())                  # (it needs --after-restore)
            self.assertEqual(server_app.main([*args, "--after-restore", "2026-12-20T03:00:00Z"]), 0)
            (self.data / "play" / "restore.json").write_text("{", "utf-8")
            self.assertEqual(server_app.main([*args, "--after-restore", "2026-12-20T03:00:00Z"]), 2)


# --------------------------------------------------------------------------- 3, 4, 17, 18: whose records are whose, and damaged ones


class WhoseRecordTests(ReleaseCase):
    def with_a_conversation(self):
        self.support = test_play.EchoSupport()
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "鑰匙在石板下"})
        self.wait_message(a, sent[3]["message"]["id"])
        self.stopper()
        return a, b, self.data / "play" / "support"

    def assert_only_its_owner_reads_it(self, a, b, *, kept: bool):
        mine = a.call("GET", "/play/v1/support/messages")[3]["items"]
        self.assertEqual([m["text"] for m in mine], ["鑰匙在石板下"] if kept else [])
        self.assertEqual(b.call("GET", "/play/v1/support/messages")[3]["items"], [])
        sent = b.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "你好"})
        self.wait_message(b, sent[3]["message"]["id"])
        self.assertEqual(self.support.seen[-1][2].conversation, ())
        self.assertIn("a player's support record could not be read and was set aside", self.log.getvalue())

    def test_a_conversation_under_another_players_name_is_nobodys(self):
        a, b, place = self.with_a_conversation()
        self.assertEqual(self.play_file(f"support/{a.player_id}.json")["player_id"], a.player_id)
        shutil.copy(place / f"{a.player_id}.json", place / f"{b.player_id}.json")
        self.start()
        self.assert_only_its_owner_reads_it(a, b, kept=True)

    def test_a_record_of_an_earlier_version_says_no_owner_and_two_alike_are_nobodys(self):
        a, b, place = self.with_a_conversation()
        box = self.play_file(f"support/{a.player_id}.json")
        del box["player_id"]
        for player in (a, b):
            self.write_play_file(f"support/{player.player_id}.json", box)
        self.start()
        self.assert_only_its_owner_reads_it(a, b, kept=False)
        self.assertEqual(len(list((self.data / "play" / "quarantine").iterdir())), 2)
        self.stopper()

    @unittest.skipUnless(os.name == "posix", "directory descriptors")
    def test_conflicts_wait_for_both_directories_even_after_a_restart(self):
        a, b, _ = self.with_a_conversation()
        self.play_overrides = {}
        box = self.play_file(f"support/{a.player_id}.json")
        del box["player_id"]
        for player in (a, b):
            self.write_play_file(f"support/{player.player_id}.json", box)
        play = self.data / "play"
        marker = play / "conflicts.json"
        move, sync = os.replace, os.fsync
        events = []

        def replace(src, dst, **kw):
            if str(dst).endswith(".bad"):
                events.append(("move", kw.get("src_dir_fd") is not None, kw.get("dst_dir_fd") is not None))
            return move(src, dst, **kw)

        def fsync(fd):
            for name in ("quarantine", "support"):
                directory = play / name
                if directory.exists() and os.path.samestat(directory.stat(), os.fstat(fd)):
                    self.assertTrue(marker.is_file())
                    events.append(name)
                    if name == "support":
                        raise OSError(5, "I/O error")
            return sync(fd)

        with mock.patch.object(os, "replace", replace), mock.patch.object(os, "fsync", fsync):
            for attempt in range(2):
                events.clear()
                with self.assertRaises(StoreError):
                    self.start()
                self.assertTrue(marker.is_file())
                self.assertEqual(events, [("move", True, True)] * (2 if not attempt else 0) + ["quarantine", "support"])
        self.start()
        self.assertFalse(marker.exists())
        for client in (a, b):
            self.assertEqual(client.call("GET", "/play/v1/support/messages")[3]["items"], [])

    def test_two_alike_are_nobodys_wherever_setting_them_aside_stops(self):
        """Once the first is moved the other looks like anybody's own: what is under way is noted before, and done first."""
        a, b, place = self.with_a_conversation()
        box = self.play_file(f"support/{a.player_id}.json")
        del box["player_id"]
        self.backup("before")
        from theseed_server.play_store import Files
        real_aside, real_remove = Files.set_aside, Files.remove
        for stops_at in (0, 1, 2):                                     # before either move, between the two, before the note goes
            for how in (OSError(5, "I/O error"), KeyboardInterrupt()):
                with self.subTest(stops_at=stops_at, how=type(how).__name__):
                    self.put_back("before")
                    for player in (a, b):
                        self.write_play_file(f"support/{player.player_id}.json", box)
                    moved = []

                    def aside(files, rel, now, moved=moved, how=how, stops_at=stops_at):
                        if len(moved) == stops_at:
                            raise how
                        moved.append(rel)
                        return real_aside(files, rel, now)

                    def remove(files, rel, how=how, stops_at=stops_at):
                        if stops_at == 2 and rel == "conflicts.json":
                            raise how
                        return real_remove(files, rel)
                    self.play_overrides = {}
                    with mock.patch.object(Files, "set_aside", aside), mock.patch.object(Files, "remove", remove), \
                            self.assertRaises((StoreError, KeyboardInterrupt)):
                        self.start()
                    self.start()
                    self.assert_only_its_owner_reads_it(a, b, kept=False) if stops_at < 2 else None
                    for client in (a, b):
                        for path in ("/support/messages",):
                            self.assertNotIn("鑰匙", json.dumps(client.call("GET", "/play/v1" + path)[3]["items"], ensure_ascii=False))
                        self.assertNotIn("鑰匙", json.dumps(self.service.support_context(client.player_id).conversation, ensure_ascii=False))
                    self.assertFalse((self.data / "play" / "conflicts.json").exists())
                    self.stopper()

    def test_two_alike_are_nobodys_though_one_of_them_is_damaged(self):
        """What is damaged of the one is no reason to take the other for its file's own."""
        a, b, place = self.with_a_conversation()
        self.play_overrides = {}
        box = self.play_file(f"support/{a.player_id}.json")
        silent = {k: v for k, v in box.items() if k != "player_id"}
        broken = (dict(silent, seq="1"), dict(silent, messages=[*silent["messages"], 3]),
                  dict(silent, messages=[dict(silent["messages"][0], status="?")]), dict(silent, messages=[{"id": silent["messages"][0]["id"]}]),
                  dict(silent, messages=silent["messages"][0]), dict(silent, messages={"0": silent["messages"][0]}),
                  dict(silent, messages=[silent["messages"]]))
        self.backup("before")
        for n, damaged in enumerate(broken):
            for whose, other in ((a, b), (b, a)):
                with self.subTest(n, damaged_is_theirs=whose is a):
                    self.put_back("before")
                    self.write_play_file(f"support/{whose.player_id}.json", damaged)
                    self.write_play_file(f"support/{other.player_id}.json", silent)
                    self.start()
                    for client in (a, b):
                        self.assertEqual(client.call("GET", "/play/v1/support/messages")[3]["items"], [])
                        self.assertEqual(self.service.support_context(client.player_id).conversation, ())
                    self.assertEqual(len(list((self.data / "play" / "quarantine").iterdir())), 2)
                    self.stopper()
        # each says that it is its own player's, of the same words: neither is taken at its word
        self.put_back("before")
        for player in (a, b):
            self.write_play_file(f"support/{player.player_id}.json", dict(silent, player_id=player.player_id))
        self.start()
        for client in (a, b):
            self.assertEqual(client.call("GET", "/play/v1/support/messages")[3]["items"], [])
            self.assertEqual(self.service.support_context(client.player_id).conversation, ())
        self.stopper()
        # one that says whose it is under a wrong name leaves the owner's own, which says nothing yet, where it is
        self.put_back("before")
        self.write_play_file(f"support/{b.player_id}.json", box)
        self.write_play_file(f"support/{a.player_id}.json", silent)
        self.start()
        self.assertEqual([m["text"] for m in a.call("GET", "/play/v1/support/messages")[3]["items"]], ["鑰匙在石板下"])
        self.assertEqual(b.call("GET", "/play/v1/support/messages")[3]["items"], [])

    def test_a_deletion_stopped_between_two_copies_finds_the_other_when_it_is_given_again(self):
        """Both were set aside, so the player's own copy alone says which words are theirs: it goes last."""
        a, b, place = self.with_a_conversation()
        self.play_overrides = {}
        silent = {k: v for k, v in self.play_file(f"support/{a.player_id}.json").items() if k != "player_id"}
        for player in (a, b):
            self.write_play_file(f"support/{player.player_id}.json", silent)
        self.start()
        self.stopper()
        self.backup("both")
        for asks in (a, b):                                                    # (whichever id comes first)
            with self.subTest(first=asks is a):
                self.put_back("both")
                self.start()
                real, gone = self.service.files.remove, []

                def once(rel, real=real, gone=gone):
                    if gone:
                        raise OSError(5, "I/O error")
                    gone.append(rel)
                    return real(rel)
                with mock.patch.object(self.service.files, "remove", once), self.assertRaises(play_module.PlayError):
                    self.service.delete_actions(asks.player_id)
                self.assertEqual(self.service.delete_actions(asks.player_id)["set_aside"], 1)
                self.assertEqual(list((self.data / "play" / "quarantine").iterdir()), [])
                self.stopper()

    def test_cross_generation_copies(self):
        a, b, _ = self.with_a_conversation()
        self.start()
        self.play_turn(a, "#look 看看")
        self.stopper()
        folder = self.data / "play" / "quarantine"
        folder.mkdir(exist_ok=True)
        copy = self.play_file(f"turns/{a.player_id}.json")
        del copy["turns"][0]["player_id"]  # damaged record; only the envelope can still identify it
        name = f"quarantine/{b.player_id}.json.{int(self.now())}"
        self.write_play_file(name + ".1.turns.bad", copy)
        self.write_play_file(name + ".2.support.bad", self.play_file(f"support/{a.player_id}.json"))
        copy.pop("player_id", None)
        unknown = name + ".3.turns.bad"
        self.write_play_file(unknown, copy)
        self.start()
        self.service.reset_character(a.player_id)
        self.service.create_character(a.player_id, {"name": "阿石"})
        self.restart()
        result = self.service.delete_actions(a.player_id)
        self.assertEqual((result["set_aside"], result.get("unattributed")), (2, 1))
        self.assertEqual(list(folder.iterdir()), [self.data / "play" / unknown])

    def test_a_deletion_takes_the_players_turns_set_aside_under_anothers_name(self):
        self.play_overrides = {}
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(a, "#secret 告訴船家")
        self.stopper()
        shutil.copy(self.data / "play" / "turns" / f"{a.player_id}.json", self.data / "play" / "turns" / f"{b.player_id}.json")
        self.start()
        quarantine = self.data / "play" / "quarantine"
        self.assertEqual([f.name.split(".")[0] for f in quarantine.iterdir()], [b.player_id])
        old = quarantine / f"{b.player_id}.json.1800000000.00000001.bad"        # (of before the kind was in the name)
        next(quarantine.iterdir()).replace(old)
        self.assertEqual(self.service.delete_actions(b.player_id)["set_aside"], 1)
        old.write_text(json.dumps({"seq": 1, "turns": [{"player_id": a.player_id, "action": "告訴船家"}]}), "utf-8")
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertEqual(list(quarantine.iterdir()), [])

    def test_a_directory_named_like_a_record_set_aside_stops_no_deletion(self):
        """The server makes none: it holds nothing of the player's that the server put there, and it is no file to remove."""
        self.start()
        a = self.player("1001", "阿石")
        quarantine = self.data / "play" / "quarantine"
        for name in (f"{a.player_id}.json.1800000000.00000001.support.bad", "p_other.json.1800000000.00000002.turns.bad"):
            (quarantine / name).mkdir(parents=True)
        (quarantine / f"{a.player_id}.json.1800000000.00000003.bad").write_text("{", "utf-8")
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertEqual(len(list(quarantine.iterdir())), 2)
        self.assertIn("1 entry of quarantine/ named like a record of a player who was deleted is no file", self.log.getvalue())

    def test_nobody_waits_while_what_was_set_aside_is_read(self):
        a, b, place = self.with_a_conversation()
        self.play_overrides = {}
        self.start()
        quarantine = self.data / "play" / "quarantine"
        quarantine.mkdir(exist_ok=True)
        (quarantine / f"{b.player_id}.json.1800000000.00000001.support.bad").write_text("{}", "utf-8")
        real, inside, go = self.service.files.read_there, threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def slow(rel, **kw):
            if rel.startswith("quarantine/"):
                inside.set()
                go.wait(20)
            return real(rel, **kw)
        done = []
        with mock.patch.object(self.service.files, "read_there", slow):
            deleting = threading.Thread(target=lambda: done.append(self.service.delete_actions(a.player_id)), daemon=True)
            deleting.start()
            self.assertTrue(inside.wait(10))
            self.assertEqual(b.call("GET", "/play/v1/me", timeout=5)[0], 200)
            self.assert_error(a.call("POST", "/play/v1/support/messages", {
                "client_message_id": str(uuid.uuid4()), "text": "再問"}, timeout=5), 503, "server_busy")
            go.set()
            deleting.join(20)
        self.assertEqual(done[0]["messages"], 1)

    def test_unattributed_quarantine_is_reported_without_guessing_or_logging_words(self):
        a, b, _ = self.with_a_conversation()
        self.start()
        sent = b.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "小滿的信"})
        self.wait_message(b, sent[3]["message"]["id"])
        self.stopper()
        folder = self.data / "play" / "quarantine"
        folder.mkdir(exist_ok=True)
        both = [self.play_file(f"support/{p.player_id}.json")["messages"][0] for p in (a, b)]
        for suffix, messages in (("a", both), ("b", [{"id": "unknown", "text": "陌生信件"}])):
            self.write_play_file(f"quarantine/other.json.{int(self.now())}.{suffix}.support.bad", {"messages": messages})
        self.start()
        result = self.service.delete_actions(a.player_id)
        self.assertEqual(result.get("unattributed"), 2)
        self.assertEqual(len(list(folder.glob("*.bad"))), 2)
        self.assertNotIn("陌生信件", self.log.getvalue())
        self.assertNotIn("小滿的信", repr(result))
        self.restart()
        self.assertEqual(self.service.delete_actions(b.player_id).get("unattributed"), 2)
        self.assertEqual(len(list(folder.glob("*.bad"))), 2)

    def test_erasures_can_be_read_past_the_old_size_limit(self):
        self.start()
        entry = {"player_id": "p_test", "kind": "delete", "at": "2026-12-20T03:00:00Z"}
        with mock.patch.object(play_module, "MAX_ERASURE_LOG", 100, create=True):
            self.service._append_erasure(entry)
            self.service._append_erasure(dict(entry, operation="last"))
            self.assertTrue(self.service._is_noted("last"))
            self.assertEqual(len(self.service._erasures_since(0)), 2)

    def test_unreadable_legacy_copy_defers_trimming_not_startup(self):
        a, b, _ = self.with_a_conversation()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        self.clock[0] += DAY
        name = f"quarantine/{b.player_id}.json.{int(self.now())}.12345678.support.bad"
        (self.data / "play" / "quarantine").mkdir(exist_ok=True)
        self.write_play_file(name, old)
        read = play_module.Files.read_there

        def denied(files, rel, *args, **kw):
            if rel == name:
                raise PermissionError
            return read(files, rel, *args, **kw)

        with mock.patch.object(play_module.Files, "read_there", denied):
            self.start()
            self.assertIn("PermissionError", self.log.getvalue())
            path = "/play/v1/support/messages"
            with mock.patch.object(play_module, "SUPPORT_RECORDS_KEPT", 1):
                for user, status in (("1001", 503), ("1002", 202)):
                    client = self.login(user)
                    sent = client.call("POST", path, {"client_message_id": str(uuid.uuid4()), "text": "你好"})
                    self.assertEqual(sent[0], status)
                self.wait_message(client, sent[3]["message"]["id"])
            self.clock[0] += self.service.cfg.support_retention_days * DAY - 1
            self.service.sweep_retention()
            self.assertEqual(self.login("1001").call("GET", "/play/v1/support/messages")[3]["items"], [])
            self.assertTrue(self.play_file(f"support/{a.player_id}.json")["messages"])
            self.restart()
            with self.assertRaises(play_module.PlayError) as caught:
                self.service.delete_actions(a.player_id)
            self.assertIn("quarantine", caught.exception.message)
        self.service.sweep_retention()
        self.assertFalse(self.service.messages[a.player_id]["messages"])
        self.assertEqual(self.play_file(name)["player_id"], a.player_id)
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)

    def test_previously_quarantined_support(self):
        a, b, place = self.with_a_conversation()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        self.clock[0] += 86400
        name = f"quarantine/{b.player_id}.json.{int(self.clock[0])}.12345678.support.bad"
        (self.data / "play" / "quarantine").mkdir(exist_ok=True)
        self.write_play_file(name, old)
        self.start()
        self.clock[0] += self.service.cfg.support_retention_days * 86400 - 1
        self.service.sweep_retention()
        self.assertFalse(self.service.messages[a.player_id]["messages"])
        self.restart()
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertFalse((self.data / "play" / name).exists())

    def test_unrepresentable_number_preserves_the_legacy_copy_and_its_evidence(self):
        a, b, _ = self.with_a_conversation()
        self.start()
        sent = b.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "小滿的信"})
        self.wait_message(b, sent[3]["message"]["id"])
        self.stopper()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        name = f"quarantine/{b.player_id}.json.{int(self.now())}.12345678.support.bad"
        path = self.data / "play" / name
        path.parent.mkdir(exist_ok=True)
        raw = (json.dumps(old)[:-1] + ',"extra":1e400}').encode()
        path.write_bytes(raw)
        self.start()
        self.assertEqual(path.read_bytes(), raw)
        self.service.sweep_retention()
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.service._unmatched, {old["messages"][0]["id"]: a.player_id})
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertFalse(path.exists())

    def test_full_inbox_skips_the_oldest_if_it_identifies_a_copy(self):
        a, b, _ = self.with_a_conversation()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        name = f"quarantine/{b.player_id}.json.{int(self.now())}.12345678.support.bad"
        path = self.data / "play" / name
        path.parent.mkdir(exist_ok=True)
        raw = (json.dumps(old)[:-1] + ',"extra":1e400}').encode()
        path.write_bytes(raw)
        self.start()
        client = self.login("1001")
        with mock.patch.object(play_module, "SUPPORT_RECORDS_KEPT", 2):
            for text in ("第二封", "第三封"):
                self.clock[0] += 60
                sent = client.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": text})
                self.assertEqual(sent[0], 202)
                self.wait_message(client, sent[3]["message"]["id"])
        kept = self.play_file(f"support/{a.player_id}.json")["messages"]
        self.assertEqual([m["id"] for m in kept], [old["messages"][0]["id"], sent[3]["message"]["id"]])
        self.assertEqual(path.read_bytes(), raw)
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertFalse(path.exists())

    @unittest.skipUnless(os.scandir in os.supports_fd, "requires descriptor directory scans")
    def test_large_quarantine_can_shrink_without_guessing_ownership(self):
        a, b, _ = self.with_a_conversation()
        self.start()
        folder = self.data / "play" / "quarantine"
        folder.mkdir(exist_ok=True)
        old = folder / f"{a.player_id}.json.1.aaaa.support.bad"
        fresh = folder / f"{b.player_id}.json.{int(self.now())}.bbbb.turns.bad"
        link = folder / f"{a.player_id}.json.1.cccc.bad"
        old.touch()
        fresh.touch()
        link.symlink_to(fresh.name)
        other = folder / "operator"
        other.touch()
        listing = play_module.PackRoot.listdir

        def small(root, rel, *args, **kw):
            if rel == "quarantine" and kw.get("limit") == 65536:
                kw["limit"] = 3
            return listing(root, rel, *args, **kw)

        with mock.patch.object(play_module.PackRoot, "listdir", small):
            with self.assertRaises(play_module.PlayError) as caught:
                self.service.delete_actions(a.player_id)
            self.assertEqual(caught.exception.code, "delete_incomplete")
            self.service.sweep_retention()
            self.assertFalse(old.exists())
            self.assertTrue(fresh.exists() and link.is_symlink() and other.exists())
            link.unlink()
            self.assertEqual(self.service.delete_actions(b.player_id)["set_aside"], 1)

    def test_large_quarantine_defers_identification_until_the_next_sweep(self):
        a, b, _ = self.with_a_conversation()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        name = f"quarantine/{b.player_id}.json.{int(self.now())}.12345678.support.bad"
        folder = self.data / "play" / "quarantine"
        folder.mkdir(exist_ok=True)
        self.write_play_file(name, old)
        (folder / "another").touch()
        listing = play_module.PackRoot.listdir

        def small(root, rel, *args, **kw):
            if rel == "quarantine" and kw.get("limit") == 65536:
                kw["limit"] = 1
            return listing(root, rel, *args, **kw)

        with mock.patch.object(play_module.PackRoot, "listdir", small):
            self.start()
            self.assertIn("BudgetSpent", self.log.getvalue())
            self.assertNotIn("player_id", self.play_file(name))
        self.service.sweep_retention()
        self.assertEqual(self.play_file(name)["player_id"], a.player_id)

    def test_damaged_text_in_a_legacy_copy(self):
        a, b, place = self.with_a_conversation()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        old["extra"] = "\ud800"
        (place / f"{b.player_id}.json").write_text(json.dumps(old), "utf-8")
        self.start()
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)

    def test_retention_before_a_sweep(self):
        self.support = test_play.EchoSupport()
        self.start(action_retention_days=1, support_retention_days=1)
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#look 看看")
        path = "/play/v1/support/messages"
        mid = a.call("POST", path, {"client_message_id": str(uuid.uuid4()), "text": "問題"})[3]["message"]["id"]
        self.wait_message(a, mid)
        for kind, ident in (("turn", turn["id"]), ("message", mid)):
            self.service.check_stream(a.player_id, kind, ident)
        self.clock[0] += 86401
        a = self.login("1001")
        for kind, ident in (("turn", turn["id"]), ("message", mid)):
            with self.subTest(stream=kind):
                self.assertEqual(self.service.wait_stream(a.player_id, "unused", kind, ident, 0, 0), ([], True))
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        for url in (path + "/" + mid, "/play/v1/turns/" + turn["id"]):
            with self.subTest(url=url):
                self.assertEqual(a.call("GET", url)[0], 404)
                self.assertEqual(self.events(a, url + "/events")[0], 404)
        self.assertEqual(a.call("GET", path)[3]["items"], [])
        self.assertEqual(self.service.support_context(a.player_id).turns, ())
        self.assertEqual(self.service.support_context(a.player_id).conversation, ())
        self.assertIn(mid, self.service.message_index)
        # Even a stream still waiting for a reply must end at expiry, independently of sign-in.
        with mock.patch.object(self.service, "session_live", return_value=True), \
                mock.patch.dict(self.service.message_index[mid][1], status="pending"):
            self.assertEqual(self.service.wait_stream(a.player_id, "unused", "message", mid, 0, 0), ([], True))

    def test_delete_after_the_original_message_expired_also_takes_a_legacy_copy(self):
        a, b, place = self.with_a_conversation()
        old = self.play_file(f"support/{a.player_id}.json")
        del old["player_id"]
        self.write_play_file(f"support/{b.player_id}.json", old)
        self.clock[0] += 86400
        self.start()
        self.clock[0] += self.service.cfg.support_retention_days * 86400 - 1
        self.service.sweep_retention()
        self.assertFalse(self.service.messages[a.player_id]["messages"])
        self.restart()
        self.service.delete_actions(a.player_id)
        self.assertFalse(any("鑰匙" in f.read_text("utf-8") for f in (self.data / "play" / "quarantine").iterdir()))

    def test_a_deletion_takes_the_players_words_set_aside_under_anothers_name(self):
        """Whether the copy says whose it is, or holds messages of theirs; what is another's own stays."""
        a, b, place = self.with_a_conversation()
        quarantine = self.data / "play" / "quarantine"
        self.backup("before")
        told = self.play_file(f"support/{a.player_id}.json")
        silent = {k: v for k, v in told.items() if k != "player_id"}
        for how in ("it says whose it is", "it holds a message of theirs", "both were set aside"):
            with self.subTest(how):
                self.put_back("before")
                self.play_overrides = {}
                self.write_play_file(f"support/{b.player_id}.json", told if how.startswith("it says") else silent)
                if how.startswith("both"):
                    self.write_play_file(f"support/{a.player_id}.json", silent)
                self.start()
                others = quarantine / f"{b.player_id}.json.1800000000.00000001.support.bad"
                others.write_text(json.dumps(dict(silent, player_id=b.player_id, messages=[
                    dict(silent["messages"][0], id="m_" + "0" * 24, text="小滿自己的", reply="收到")]), ensure_ascii=False), "utf-8")
                (quarantine / f"{b.player_id}.json.1800000000.00000002.support.bad").write_text("{", "utf-8")
                self.assertTrue(any("鑰匙" in f.read_text("utf-8") for f in quarantine.iterdir()))
                self.service.delete_actions(a.player_id)
                left = {f.name: f.read_text("utf-8") for f in quarantine.iterdir()}
                self.assertFalse([name for name, text in left.items() if "鑰匙" in text])
                self.assertEqual(len(left), 2)
                self.stopper()

    def test_a_deletion_that_cannot_clear_what_was_set_aside_forgets_nothing_of_whose_it_is(self):
        """Given again, it finds the copy still."""
        a, b, place = self.with_a_conversation()
        self.play_overrides = {}
        box = self.play_file(f"support/{a.player_id}.json")
        self.write_play_file(f"support/{b.player_id}.json", {k: v for k, v in box.items() if k != "player_id"})
        self.start()
        with mock.patch.object(self.service.files, "remove", side_effect=OSError(5, "I/O error")), \
                self.assertRaises(play_module.PlayError) as caught:
            self.service.delete_actions(a.player_id)
        self.assertIn("quarantine", caught.exception.message)
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertEqual(list((self.data / "play" / "quarantine").iterdir()), [])

    def test_a_note_of_what_is_set_aside_that_cannot_be_read_stops_the_start(self):
        a, b, place = self.with_a_conversation()
        for text in ("{", '{"support": "x"}', '{"support": [3]}', "[]"):
            with self.subTest(text):
                self.write_text("conflicts.json", text)
                with self.assertRaises(StoreError) as caught:
                    self.start()
                self.assertIn("conflicts.json", str(caught.exception))

    def test_a_record_of_an_earlier_version_alone_is_its_file_names_and_says_so_from_then_on(self):
        a, b, place = self.with_a_conversation()
        box = self.play_file(f"support/{a.player_id}.json")
        del box["player_id"]
        self.write_play_file(f"support/{a.player_id}.json", box)
        self.start()
        self.assertEqual([m["text"] for m in a.call("GET", "/play/v1/support/messages")[3]["items"]], ["鑰匙在石板下"])
        self.assertEqual(self.play_file(f"support/{a.player_id}.json")["player_id"], a.player_id)

    def test_one_discord_account_of_two_players_signs_in_to_neither(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        c = self.player("1003", "阿潮")
        self.stopper()
        held = self.play_file("players.json")
        held["players"][b.player_id]["discord_id"] = "1001"
        self.write_play_file("players.json", held)
        self.start()
        self.assertRegex(self.log.getvalue(), "2 player records hold the Discord id of another")
        for client in (a, b):
            self.assertNotIn(client.player_id, self.log.getvalue())
        self.discord.members["1001"] = "阿石"
        before = json.dumps(self.service.players, sort_keys=True)
        with self.assertRaises(KeyError):
            self.service.find_player("discord:1001")
        self.assertEqual(self.signed_in_as("1001"), "/?login_error=unavailable")
        self.assertEqual(json.dumps(self.service.players, sort_keys=True), before)             # nor is a third made
        self.assertEqual(self.login("1003").player_id, c.player_id)                            # the others go on
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["character"]["name"], "阿石")      # sessions are of a player

    def signed_in_as(self, user: str) -> str:
        """Where a sign-in of this Discord user ends."""
        import secrets
        import urllib.parse
        _, got, _, _ = self.call("GET", "/play/v1/auth/login")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(header(got, "location")).query)["state"][0]
        binding = all_headers(got, "set-cookie")[0].split(";", 1)[0].split("=", 1)[1]
        code = "code-" + secrets.token_hex(4)
        self.discord.codes[code] = user
        _, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code={code}&state={state}",
                                 cookie=f"__Host-seed_play_oauth={binding}")
        return header(got, "location")

    def test_no_value_in_one_players_file_stops_the_server(self):
        """Whatever JSON may hold in any field of a turn or a message, the start goes on: the record is taken, or it is set
        aside, and the player and everybody else plays on."""
        self.play_overrides = {}                          # (without the erasure log: a copy put back asks for nothing then)
        a, b, place = self.with_a_conversation()
        self.start()
        self.play_turn(a, "#look 看看")
        self.stopper()
        good = {kind: (self.data / "play" / kind / f"{a.player_id}.json").read_text("utf-8") for kind in ("turns", "support")}
        whole = self.backup("whole")
        odd = (None, True, -1, 1.5, "x", [], ["x"], {}, {"a": 1}, 10 ** 400, 1e300, 10 ** 15, "\ud800")
        wrong = []
        for kind, items in (("turns", "turns"), ("support", "messages")):
            fields = json.loads(good[kind])
            for field in (*[(None, f) for f in fields], *[(items, f) for f in fields[items][0]]):
                for value in odd:
                    held = json.loads(good[kind])
                    (held if field[0] is None else held[items][0])[field[1]] = value
                    self.put_back("whole")
                    self.write_text(f"{kind}/{a.player_id}.json", json.dumps(held))
                    try:
                        self.start()
                        for path in ("/me", "/turns", "/support/messages", "/session"):
                            answer = a.call("GET", "/play/v1" + path)
                            if answer[0] != 200:
                                raise AssertionError(f"{path}: {answer[0]}")
                        self.service.tick()
                        if "failed" in self.log.getvalue():
                            raise AssertionError(self.log.getvalue()[-300:])
                    except StoreError as refused:
                        # the one thing that may stop a start: a mark that says the world is older than the record
                        if "does not hold the newest committed turn" not in str(refused):
                            wrong.append((kind, field, repr(value)[:20], "refused: " + str(refused)[:200]))
                    except Exception as failure:              # noqa: BLE001 - what is looked for
                        wrong.append((kind, field, repr(value)[:20], f"{type(failure).__name__}: {str(failure)[:200]}"))
                    finally:
                        self.stopper()
        self.assertEqual(wrong, [], len(wrong))
        self.assertIsNotNone(whole)

    def test_no_value_deeper_in_a_file_does_either(self):
        """Every value of a turn's and a message's record, wherever it lies: the start goes on, the turn is told and streamed,
        and the player's next turn is committed and kept."""
        self.play_overrides = {}
        a, b, place = self.with_a_conversation()
        self.start()
        self.play_turn(a, "#lit 點燈")
        self.stopper()
        good = {kind: (self.data / "play" / kind / f"{a.player_id}.json").read_text("utf-8") for kind in ("turns", "support")}
        self.backup("whole")

        def places(value, path=()):
            for key in value if isinstance(value, dict) else range(len(value)) if isinstance(value, list) else ():
                yield (*path, key)
                yield from places(value[key], (*path, key))
        wrong, tried = [], 0
        for kind in good:
            for path in [p for p in places(json.loads(good[kind])) if len(p) > 3]:
                for text in ('"\\ud800"', "1e999", "[]", "{}"):
                    held = json.loads(good[kind])
                    at = held
                    for key in path[:-1]:
                        at = at[key]
                    at[path[-1]] = "@@"
                    self.put_back("whole")
                    self.write_text(f"{kind}/{a.player_id}.json", json.dumps(held).replace('"@@"', text))
                    tried += 1
                    try:
                        self.start()
                        turns = a.call("GET", "/play/v1/turns")
                        answers = [turns, a.call("GET", "/play/v1/support/messages"), a.call("GET", "/play/v1/me")]
                        for turn in turns[3]["items"]:
                            answers.append(self.events(a, f"/play/v1/turns/{turn['id']}/events", timeout=5))
                        self.assertEqual([x[0] for x in answers], [200] * len(answers))
                        told = [t["state"] for t in turns[3]["items"] if t["status"] == "committed"]
                        for _, _, events in answers[3:]:
                            told += [e["data"]["state"] for e in events if e["event"] == "committed"]
                        for state in told:                    # what a client is told is what RFC-0004 §2.4 says it is
                            self.assertEqual(set(state), {"state_version", "location", "quests", "flags"})
                            self.assertIsInstance(state["state_version"], int)
                            self.assertTrue(all(isinstance(state["location"][k], str) for k in ("zone", "label")))
                            self.assertTrue(all(isinstance(f[k], str) for f in state["flags"] for k in ("id", "zone")))
                            self.assertTrue(all(isinstance(q["title"], str) for q in state["quests"]), state["quests"])
                        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
                        self.assertNotIn("could not be written", self.log.getvalue())
                    except Exception as failure:              # noqa: BLE001 - what is looked for
                        if "does not hold the newest committed turn" not in str(failure):
                            wrong.append((kind, path, text, f"{type(failure).__name__}: {str(failure)[:160]}"))
                    finally:
                        self.stopper()
        self.assertEqual(wrong, [], (len(wrong), tried))
        self.assertGreater(tried, 40)

    def test_a_state_is_judged_by_what_it_is_made_of(self):
        good = {"state_version": 3, "location": {"zone": "zone-a", "label": "x"}, "quests": [], "flags": [{"id": "a", "zone": "b"}]}
        self.assertTrue(play_module._state_ok(None) and play_module._state_ok(good))
        self.assertTrue(play_module._state_ok(dict(good, quests=[{"title": "找潮鐘守"}])))
        place = good["location"]
        for bad in ("x", [], 3, {}, dict(good, state_version="3"), dict(good, state_version=-1), dict(good, location=[]),
                    dict(good, quests=[{}]), dict(good, quests=[{"title": []}]), dict(good, quests=[{"title": "x"}, {"title": None}]),
                    dict(good, quests={}), dict(good, flags=None), dict(good, location={"zone": [], "label": False}),
                    dict(good, location={"zone": "zone-a"}), dict(good, location=dict(place, label=3)), dict(good, quests=[1]),
                    dict(good, flags=[{}]), dict(good, flags=["a"]), dict(good, flags=[{"id": "a", "zone": 3}]),
                    *({k: v for k, v in good.items() if k != gone} for gone in good)):
            self.assertFalse(play_module._state_ok(bad), bad)

    def write_text(self, rel: str, text: str) -> None:
        (self.data / "play" / rel).write_text(text, "utf-8")

    def test_a_dialogue_whose_records_were_set_aside_is_forgotten_after_a_second_start_too(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#secret 告訴船家")
        self.stopper()
        self.write_text(f"turns/{a.player_id}.json", "{")
        self.start()                                                 # set aside; stopped before any sweep
        self.stopper()
        self.start()
        self.assertTrue(self.service.world.players[a.player_id].talk("zone-a").history)
        self.later((self.service.cfg.action_retention_days + 1) * DAY)
        self.service.sweep_retention()
        state = self.service.world.players[a.player_id]
        self.assertEqual((state.talk("zone-a").history, state.last_replies.get("zone-a", "")), ([], ""))
        self.assertNotIn("鑰匙", (self.data / "play" / "world" / "players" / f"{a.player_id}.json").read_text("utf-8"))


# --------------------------------------------------------------------------- 5, 6, 16, 19: support


class SupportModel:
    """A text model for support: each call takes the next of `answers` (an exception is raised), the last for ever."""

    configured = True

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []

    def capabilities(self):
        return test_play.Capability(configured=True)

    def chat_json(self, messages, schema, name, temperature=None):
        self.asked.append(messages)
        answer = self.answers.pop(0) if len(self.answers) > 1 else self.answers[0]
        if isinstance(answer, BaseException):
            raise answer
        return answer


class SupportTests(ReleaseCase):
    def ask(self, client, text="我在哪裡？"):
        return client.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": text})

    def asked_and_ended(self, client, text="我在哪裡？") -> dict:
        status, _, _, body = self.ask(client, text)
        self.assertEqual(status, 202, body)
        return self.wait_message(client, body["message"]["id"])

    def test_a_deletion_that_never_begins_does_not_fail_an_accepted_question(self):
        self.support = test_play.EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        with mock.patch.object(service, "_thread") as queued:
            status, _, _, body = self.ask(a)
            self.assertEqual(status, 202, body)
        _, answer, *args = queued.call_args.args
        delete = service._delete

        def before_begin(pid):
            self.assertIn(pid, service.deleting)
            self.assertIsNone(service._begun(pid, "delete"))
            answer(*args)
            return delete(pid)

        with mock.patch.object(service, "_delete", side_effect=before_begin), \
                mock.patch.object(service, "_begin_work", side_effect=StoreError("write failed")), \
                self.assertRaises(play_module.PlayError) as failure:
            service.delete_actions(a.player_id)
        self.assertEqual(failure.exception.code, "delete_incomplete")
        self.assertEqual(self.wait_message(a, body["message"]["id"])["status"], "answered")
        self.assertEqual(len(self.support.seen), 1)

    def test_a_deletion_before_or_during_context_keeps_the_question_from_support(self):
        self.support = test_play.EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        service = self.service

        def deleting(*args, **kwargs):
            service.delete_actions(a.player_id)

        for before in (True, False):
            with self.subTest(before=before):
                with mock.patch.object(service, "_thread") as queued:
                    self.assertEqual(self.ask(a)[0], 202)
                _, answer, *args = queued.call_args.args
                if before:
                    deleting()
                with mock.patch.object(service, "support_context", side_effect=None if before else deleting) as context:
                    answer(*args)
                self.assertEqual(context.call_count, 0 if before else 1)
                self.assertEqual(self.support.seen, [])
                self.assertEqual(service.support_running, 0)

    def test_support_reads_no_turn_and_no_message_the_player_can_not(self):
        self.support = test_play.EchoSupport()
        self.start(support_retention_days=5)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#secret 十天前")
        self.asked_and_ended(a, "十天前的問題")
        self.later(10 * DAY)
        a = self.login("1001")                                                       # (no sweep ran meanwhile)
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.play_turn(a, "#look 今天")
        self.asked_and_ended(a, "今天的問題")
        context = self.support.seen[-1][2]
        self.assertEqual([t["action"] for t in context.turns], ["#look 今天"])
        self.assertEqual(context.conversation, ())

    def test_answers_of_no_use_count_towards_the_hourly_cap_and_an_outage_does_not(self):
        """Through the built-in support itself: it asks again and then gives up, but the model did answer."""
        useless = (({"reply": "  "},), ({"text": "x"},), (MalformedResponse("x", None),), (ValueError("not JSON"),),
                   ({"reply": ""}, TimeoutError()))
        for answers in useless:
            with self.subTest(str(answers)[:60]):
                self.support = ModelSupport(SupportModel(*answers), "嚮導")
                self.start(voided_turns_per_hour=10)
                a = self.player(str(uuid.uuid4().int)[:12], "旅" + uuid.uuid4().hex[:6])
                for _ in range(10):
                    self.assertEqual(self.asked_and_ended(a)["status"], "failed")
                    self.support.model.answers = list(answers)
                self.assert_error(self.ask(a), 429, "rate_limited")
                self.stopper()
        self.support = ModelSupport(SupportModel(TimeoutError()), "嚮導")
        self.start(voided_turns_per_hour=10)
        a = self.player("1002", "小滿")
        for _ in range(11):
            self.assertEqual(self.asked_and_ended(a)["status"], "failed")

    def test_a_useless_answer_counts_though_the_next_call_outlasts_the_message(self):
        slow = threading.Event()

        class Late(SupportModel):
            def chat_json(self, messages, schema, name, temperature=None):
                if len(self.asked) % 2:
                    slow.wait(20)
                    self.asked.append(messages)
                    raise TimeoutError()
                self.asked.append(messages)
                return {"reply": " "}
        self.addCleanup(slow.set)
        self.support = ModelSupport(Late({}), "嚮導")
        self.start()
        a = self.player("1001", "阿石")
        message = self.ask(a)[3]["message"]["id"]
        self.wait_until(lambda: self.support.model.asked)
        time.sleep(0.1)
        self.later(play_module.SUPPORT_REPLY_SECONDS + 1)
        self.service.tick()
        self.assertEqual(a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"]["status"], "failed")
        self.assertEqual(self.service.support_failures.limit - self.service.support_failures.remaining(a.player_id, self.now()), 1)
        slow.set()
        self.wait_until(lambda: not self.service.support_running)
        self.assertEqual(self.service.support_failures.limit - self.service.support_failures.remaining(a.player_id, self.now()), 1)

    def test_an_answer_to_one_is_not_counted_against_another(self):
        """A's first call was answered, with nothing of use, before B asked; from then on nobody was."""
        gates = {"阿石": threading.Event(), "小滿": threading.Event()}
        asked = {"阿石": 0, "小滿": 0}

        class Two(SupportModel):
            def chat_json(self, messages, schema, name, temperature=None):
                who = "阿石" if "阿石" in messages[1]["content"] else "小滿"
                asked[who] += 1
                if (who, asked[who]) == ("阿石", 1):
                    return {"reply": " "}
                gates[who].wait(20)
                raise TimeoutError()
        for gate in gates.values():
            self.addCleanup(gate.set)
        self.support = ModelSupport(Two({}), "嚮導")
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        failures = self.service.support_failures
        counted = lambda c: failures.limit - failures.remaining(c.player_id, self.now())  # noqa: E731
        first = self.ask(a)[3]["message"]["id"]
        self.wait_until(lambda: asked["阿石"] == 2)
        second = self.ask(b)[3]["message"]["id"]
        self.wait_until(lambda: asked["小滿"] == 1)
        gates["阿石"].set()
        self.assertEqual(self.wait_message(a, first)["status"], "failed")
        gates["小滿"].set()
        self.assertEqual(self.wait_message(b, second)["status"], "failed")
        self.assertEqual((counted(a), counted(b)), (1, 0))

    def unwritten_answer(self):
        """A message whose answer support gave and the disk does not take; what keeps refusing it."""
        self.support = test_play.EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        real, refused = self.service.files.write_bytes, [False]

        def full(rel, payload):
            if refused[0] and rel.startswith("support/"):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        patch = mock.patch.object(self.service.files, "write_bytes", full)
        patch.start()
        self.addCleanup(patch.stop)
        self.support.hold = (threading.Event(), threading.Event())
        message = self.ask(a)[3]["message"]["id"]
        self.assertTrue(self.support.hold[0].wait(10))
        refused[0] = True
        self.support.hold[1].set()
        self.wait_until(lambda: not self.service.support_running)
        return a, message, refused

    def test_a_sweep_that_cannot_write_leaves_the_answer_that_waits_for_the_disk(self):
        a, message, refused = self.unwritten_answer()
        shown = lambda: a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"]  # noqa: E731
        with mock.patch.object(self.service, "_write_message_ends"):
            self.service.sweep_retention(self.now() + (self.service.cfg.support_retention_days + 1) * DAY)
        self.assertEqual(shown()["status"], "pending")
        refused[0] = False
        self.service.tick()
        self.assertEqual((shown()["status"], shown()["reply"]), ("answered", "收到：我在哪裡？"))
        self.service.sweep_retention(self.now() + (self.service.cfg.support_retention_days + 1) * DAY)
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"], [])

    def test_a_stop_that_gives_up_on_a_save_writes_the_answer_that_waits_too(self):
        a, message, refused = self.unwritten_answer()
        refused[0] = False
        with mock.patch.object(play_module, "SAVE_WAIT_AT_CLOSE", 0.0), \
                mock.patch.object(self.service, "_saves_under_way", return_value={1}):
            self.service.close()
        held = self.play_file(f"support/{a.player_id}.json")["messages"]
        self.assertEqual([m["status"] for m in held], ["answered"])
        self.service._closed = False                                      # (the test's own stop is a whole one)

    def test_an_answer_is_told_once_it_is_on_the_disk_and_not_before(self):
        self.support = test_play.EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.start()
        a = self.player("1001", "阿石")
        message = self.ask(a)[3]["message"]["id"]
        self.assertTrue(self.support.hold[0].wait(10))
        real, refused = self.service.files.write_bytes, [True]

        def full(rel, payload):
            if refused[0] and rel.startswith("support/"):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        with mock.patch.object(self.service.files, "write_bytes", full):
            self.support.hold[1].set()
            self.wait_until(lambda: not self.service.support_running)
            shown = a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"]
            self.assertEqual((shown["status"], shown["reply"]), ("pending", None))
            self.later(1000)
            self.service.tick()                                   # it has its answer: it is not failed for being late
            self.assertEqual(a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"]["status"], "pending")
            refused[0] = False
            self.service.tick()
            shown = a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"]
        self.assertEqual((shown["status"], shown["reply"]), ("answered", "收到：我在哪裡？"))
        self.restart()
        self.assertEqual(a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"], shown)

    def wait_until(self, holds, timeout=10) -> None:
        deadline = time.monotonic() + timeout
        while not holds():
            self.assertLess(time.monotonic(), deadline, "it never came")
            time.sleep(0.02)

    def test_what_a_failed_message_counted_is_given_back_once_wherever_a_stop_comes(self):
        """A stop between the two files: quota.json says it was given back, the message says it waits still."""
        limits = {"rate_limits": RateLimits(enabled=True)}
        self.support = test_play.EchoSupport()
        self.start(**limits)
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"]  # noqa: E731
        full = left()
        self.asked_and_ended(a)
        self.assertEqual(left(), full - 1)                                       # one that was answered stays counted
        self.support.fail = True
        self.support.hold = (threading.Event(), threading.Event())
        self.ask(a)
        self.assertTrue(self.support.hold[0].wait(10))
        waiting = (self.data / "play" / "support" / f"{a.player_id}.json").read_text("utf-8")
        self.assertIn('"pending"', waiting)
        self.support.hold[1].set()
        self.wait_until(lambda: not self.service.support_running)
        self.assertEqual(left(), full - 1)
        self.stopper()
        (self.data / "play" / "support" / f"{a.player_id}.json").write_text(waiting, "utf-8")
        self.start(**limits)
        self.assertEqual(left(), full - 1)

    def test_a_message_past_its_time_keeps_nobody_else_out(self):
        """Its call may run on until the endpoint gives up: the next player is not told that support is busy meanwhile, though
        there is an end to how many such calls there may be."""
        self.support = test_play.EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.support.hold[1].set)
        with mock.patch.object(play_module, "MAX_SUPPORT_RUNNING", 1), mock.patch.object(play_module, "MAX_SUPPORT_CALLS", 2):
            self.start()
            a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "老周")
            first = self.ask(a)[3]["message"]["id"]
            self.assert_error(self.ask(b), 503, "server_busy")
            self.later(play_module.SUPPORT_REPLY_SECONDS)
            self.service.tick()
            self.assertEqual(a.call("GET", f"/play/v1/support/messages/{first}")[3]["message"]["status"], "failed")
            second = self.ask(b)
            self.assertEqual(second[0], 202, second[3])
            self.later(play_module.SUPPORT_REPLY_SECONDS)
            self.service.tick()
            self.assert_error(self.ask(c), 503, "server_busy")                      # two calls run on
            self.support.hold[1].set()
            self.wait_until(lambda: not self.service.support_late)
            self.assertEqual(self.service.support_running, 0)
            self.assertEqual(self.asked_and_ended(c)["status"], "answered")

    def test_a_stop_waits_a_moment_for_an_answer_that_is_on_its_way(self):
        self.support = test_play.EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.start()
        a = self.player("1001", "阿石")
        self.ask(a)
        self.assertTrue(self.support.hold[0].wait(10))
        stopping = threading.Thread(target=self.service.close)
        stopping.start()
        self.wait_until(lambda: self.service.closing)
        time.sleep(0.3)
        self.support.hold[1].set()
        stopping.join(20)
        [message] = self.play_file(f"support/{a.player_id}.json")["messages"]
        self.assertEqual((message["status"], message["reply"]), ("answered", "收到：我在哪裡？"))

    def test_a_deletion_that_does_not_begin_leaves_the_message_that_waits(self):
        self.support = test_play.EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"]  # noqa: E731
        full = left()
        message = self.ask(a)[3]["message"]["id"]
        self.assertTrue(self.support.hold[0].wait(10))
        with mock.patch.object(self.service, "_all_told", return_value=False), \
                self.assertRaises(play_module.PlayError) as caught:
            self.service.delete_actions(a.player_id)
        self.assertIn("correction", caught.exception.message)
        self.assertEqual(a.call("GET", f"/play/v1/support/messages/{message}")[3]["message"]["status"], "pending")
        self.support.hold[1].set()
        self.assertEqual(self.wait_message(a, message)["status"], "answered")
        self.support.hold = (threading.Event(), threading.Event())
        self.ask(a, "再問一次")
        self.assertTrue(self.support.hold[0].wait(10))
        self.assertEqual(left(), full - 2)
        self.service.delete_actions(a.player_id)                                # one that does ends it, and what it counted
        self.assertEqual(left(), full - 1)
        self.support.hold[1].set()
        self.wait_until(lambda: not self.service.support_running)
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"], [])
        self.assertNotIn("再問一次", (self.data / "play" / "support" / f"{a.player_id}.json").read_text("utf-8"))


# --------------------------------------------------------------------------- 7, 11, 12: how long a session is good


class SessionTests(ReleaseCase):
    def test_nobody_waits_behind_another_players_slow_recheck(self):
        self.start()
        players = [self.player(str(1000 + n), f"旅人{n}") for n in range(6)]
        self.discord.members["1005"] = None                                     # the last of them left the guild
        slow, asked, real = threading.Event(), [], self.discord.guild_member

        def member(user_id):
            asked.append(user_id)
            if user_id in ("1000", "1001"):
                slow.wait(20)
            return real(user_id)
        self.later(self.service.cfg.member_recheck_seconds + 1)
        with mock.patch.object(self.discord, "guild_member", member):
            checking = threading.Thread(target=self.service.recheck_members, daemon=True)
            checking.start()
            try:
                deadline = time.monotonic() + 5
                while time.monotonic() < deadline and self.service.players[players[5].player_id]["member"]:
                    time.sleep(0.02)
                self.assert_error(players[5].call("GET", "/play/v1/me"), 403, "not_member")
            finally:
                slow.set()
                checking.join(20)
        self.assertEqual(sorted(asked), sorted(str(1000 + n) for n in range(6)))      # each once
        self.assertEqual(players[0].call("GET", "/play/v1/me")[0], 200)

    def test_rechecks_ask_discord_a_few_at_a_time(self):
        self.start()
        for n in range(12):
            self.player(str(1000 + n), f"旅人{n}")
        now, most, lock = [0], [0], threading.Lock()

        def member(user_id):
            with lock:
                now[0] += 1
                most[0] = max(most[0], now[0])
            time.sleep(0.05)
            with lock:
                now[0] -= 1
            return Member("旅人")
        self.later(self.service.cfg.member_recheck_seconds + 1)
        with mock.patch.object(self.discord, "guild_member", member):
            self.service.recheck_members()
        self.assertGreater(most[0], 1)
        self.assertLessEqual(most[0], play_module.RECHECKS_AT_ONCE)

    def test_a_membership_nobody_came_to_check_is_checked_before_the_session_is_good(self):
        """However far behind the periodic work is: past the interval and what one question may take (RFC-0004 §2.3), a
        request is not answered on the word of a check that is too old."""
        self.start()
        a = self.player("1001", "阿石")
        self.discord.members["1001"] = None
        interval = self.service.cfg.member_recheck_seconds
        self.assertEqual(play_module.RECHECK_GRACE_SECONDS, 10)
        self.later(interval + 1)
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)                      # the question has its 10 seconds
        self.later(9)
        self.assert_error(a.call("GET", "/play/v1/me"), 403, "not_member")
        # and Discord down is asked no more often for it than the periodic work would
        self.discord.members["1002"] = "小滿"
        b = self.player("1002", "小滿")
        self.discord.unavailable = True
        for n in range(1, play_module.MAX_RECHECK_FAILURES + 1):
            self.later(interval + play_module.RECHECK_GRACE_SECONDS + 1)
            asked = self.discord.member_checks
            answers = [b.call("GET", "/play/v1/me")[0] for _ in range(3)]
            self.assertEqual(answers, [200 if n < play_module.MAX_RECHECK_FAILURES else 401] * 3, n)
            self.assertEqual(self.discord.member_checks, asked + 1)

    def test_no_request_asks_discord_and_never_are_more_asked_about_at_once(self):
        """All that may ask are asking and get no answer: the next player's request is told to come again, and signs out."""
        self.start()
        players = [self.player(str(1000 + n), f"旅人{n}") for n in range(play_module.RECHECKS_AT_ONCE + 2)]
        slow, asked = threading.Event(), []
        self.addCleanup(slow.set)

        def member(user_id):
            asked.append((user_id, threading.current_thread().name))
            slow.wait(30)
            return Member("旅人")
        interval = self.service.cfg.member_recheck_seconds
        with mock.patch.object(self.discord, "guild_member", member), mock.patch.object(play_module, "RECHECK_WAIT_SECONDS", 0.3):
            self.later(interval + 1)
            self.service.tick()
            deadline = time.monotonic() + 5
            while len(asked) < play_module.RECHECKS_AT_ONCE and time.monotonic() < deadline:
                time.sleep(0.01)
            self.assertEqual([p.call("GET", "/play/v1/me")[0] for p in players], [200] * len(players))
            self.later(9)
            began = time.monotonic()
            for client in players:
                error = self.assert_error(client.call("GET", "/play/v1/me"), 503, "server_busy")
                self.assertIn("retry_after", error)
            self.assertLess(time.monotonic() - began, 10)
            self.service.tick()
            self.assertEqual(len(asked), play_module.RECHECKS_AT_ONCE)
            self.assertEqual({name for _, name in asked}, {"seed-play-recheck"})
            gone = next(p for p in players if p.user not in {user for user, _ in asked})
            self.assertEqual(gone.call("POST", "/play/v1/auth/logout")[0], 204)            # leaving asks for no membership
            slow.set()
            self.service.recheck_members()
        self.assertEqual([p.call("GET", "/play/v1/me")[0] for p in players if p is not gone], [200] * (len(players) - 1))
        self.assertEqual(len(asked), len(players) - 1)                                   # each once, and not who signed out

    def test_questions_discord_does_not_answer_do_not_put_the_end_off(self):
        """Four intervals and the time of the fourth question, however late in its 10 seconds each was asked."""
        self.start()
        a = self.player("1001", "阿石")
        began, interval = self.now(), self.service.cfg.member_recheck_seconds
        self.discord.unavailable = True
        for n, late in enumerate((9, 5, 2, 0), 1):
            self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)
            self.clock[0] = began + n * interval + late
            self.service.recheck_members()
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 401)

    def test_a_server_that_was_off_puts_the_end_off_for_nobody(self):
        """Four intervals and 10 seconds from when the membership was last seen, whatever was asked, or not, in between."""
        interval = 21600
        for came_back in (1.5, 3.9, 4.2, 9):                                    # intervals after the sign-in
            with self.subTest(came_back):
                shutil.rmtree(self.data, True)
                self.discord.unavailable = False
                self.start(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
                a = self.player("1001", "阿石")
                seen = self.now()
                self.stopper()
                self.discord.unavailable = True
                self.clock[0] = seen + came_back * interval
                self.start(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
                last = None
                for _ in range(200):
                    self.service.tick()
                    self.service.recheck_members()
                    if a.call("GET", "/play/v1/me")[0] != 200:
                        break
                    last = self.now()
                    self.later(interval / 10)
                self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")
                self.assertLessEqual((last or seen) - seen, 4 * interval + 10)
                self.discord.unavailable = False
                again = self.login("1001")
                self.assertEqual(again.call("GET", "/play/v1/me")[0], 200)
                self.stopper()

    def test_a_record_of_before_the_time_was_kept_has_the_same_end(self):
        """What it says of the next check and the failures tells when the membership was last seen."""
        self.start(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
        a = self.player("1001", "阿石")
        seen, interval = self.now(), self.service.cfg.member_recheck_seconds
        self.discord.unavailable = True
        self.later(interval + 1)
        self.service.recheck_members()
        self.stopper()
        held = self.play_file("players.json")
        del held["players"][a.player_id]["member_seen"]
        self.write_play_file("players.json", held)
        self.clock[0] = seen + 4.1 * interval
        self.start(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
        self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")

    def as_the_version_before(self, pid: str, **changed) -> None:
        """players.json as 5ad29b2 leaves it (`changed`: what it set by itself): it keeps what it does not know as it is."""
        held = self.play_file("players.json")
        held["players"][pid].update(changed)
        for key in [k for k, v in changed.items() if v is None]:
            del held["players"][pid][key]
        self.write_play_file("players.json", held)

    def ends_at(self, a, seen: float, interval: float) -> float:
        """How many intervals after `seen` the sessions of a player end while Discord says nothing."""
        for _ in range(400):
            self.service.tick()
            self.service.recheck_members()
            if a.call("GET", "/play/v1/me")[0] != 200:
                return (self.now() - seen) / interval
            self.later(interval / 20)
        self.fail("they never end")

    def test_an_old_record_and_a_server_that_was_off_and_one_failure_after_another(self):
        """A record of the version before, which says no more than the check that is due: the first failure tells when it was
        last seen, and the second tells the same (it said six hours later each time)."""
        interval, long = 21600, dict(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
        for came_back in (1.0, 2.9, 3.83):
            with self.subTest(came_back):
                shutil.rmtree(self.data, True)
                self.discord.unavailable = False
                self.start(**long)
                a, seen = self.player("1001", "阿石"), self.now()
                self.stopper()
                self.as_the_version_before(a.player_id, member_seen=None, member_due=None)
                self.discord.unavailable = True
                self.clock[0] = seen + came_back * interval
                self.start(**long)
                self.assertLessEqual(self.ends_at(a, seen, interval), 4.06)
                self.stopper()

    def test_back_to_the_version_before_and_up_again(self):
        """It went on asking for days and wrote the next check alone. One failure after the second upgrade is one failure; and
        what it had confirmed is where the four intervals begin, not a moment later."""
        interval, long = 21600, dict(session_idle_seconds=20 * DAY, session_max_seconds=40 * DAY)
        for failures, before in ((0, 0.9), (2, 2.9)):              # its failures since, and how long ago it had an answer
            with self.subTest(failures):
                shutil.rmtree(self.data, True)
                self.discord.unavailable = False
                self.start(**long)
                a, first = self.player("1001", "阿石"), self.now()
                self.stopper()
                seen = first + 5 * DAY                             # the last time that version was told `a member`
                self.as_the_version_before(a.player_id, next_check=seen + (failures + 1) * interval, recheck_failures=failures)
                held = self.play_file("sessions.json")
                for one in held["sessions"].values():
                    one["used"] = seen
                self.write_play_file("sessions.json", held)
                self.discord.unavailable = True
                self.clock[0] = seen + before * interval
                self.start(**long)
                self.later(interval * (failures + 1) - before * interval + 5)
                self.service.recheck_members()
                self.assertEqual(a.call("GET", "/play/v1/me")[0], 200 if failures < 3 else 401)
                self.restart(**long)                               # (said once: a start later it is the same)
                end = self.ends_at(a, seen, interval)
                self.assertTrue(3.9 <= end <= 4.06, end)
                self.stopper()

    def test_a_check_this_version_put_off_itself_is_no_later_sight_of_them(self):
        """Discord said nothing, late for the server was off, or three times in a row, and the server is started again each time:
        the time they were last seen is what it was."""
        long = dict(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
        self.start(**long)
        a, seen, interval = self.player("1001", "阿石"), self.now(), self.service.cfg.member_recheck_seconds
        self.discord.unavailable = True
        for _ in range(3):
            self.later(interval + 2)
            self.service.recheck_members()
            self.restart(**long)
            self.assertEqual(self.service.players[a.player_id]["member_seen"], seen)
        self.assertLessEqual(self.ends_at(a, seen, interval), 4.06)
        self.discord.unavailable = False
        a, seen = self.login("1001"), self.now()
        self.discord.unavailable = True
        self.later(2.9 * interval)
        self.service.recheck_members()
        self.restart(**long)
        self.assertEqual(self.service.players[a.player_id]["member_seen"], seen)
        self.assertLessEqual(self.ends_at(a, seen, interval), 4.06)

    def test_an_answer_older_than_a_new_sign_in_changes_nothing(self):
        """The question was asked before the player signed in anew; what Discord says to it, or not, is of before."""
        for says in ("nothing", "no member"):
            with self.subTest(says):
                shutil.rmtree(self.data, True)
                self.start()
                a = self.player("1001", "阿石")
                interval = self.service.cfg.member_recheck_seconds
                self.later(interval + 1)
                real, inside, go = self.discord.guild_member, threading.Event(), threading.Event()

                def member(user_id, says=says, inside=inside, go=go, real=real):
                    if threading.current_thread().name != "seed-play-recheck":
                        return real(user_id)
                    inside.set()
                    go.wait(20)
                    if says == "nothing":
                        raise TimeoutError()
                    return None
                with mock.patch.object(self.discord, "guild_member", member):
                    self.service.tick()
                    self.assertTrue(inside.wait(10))
                    new = self.login("1001")
                    rec = self.service.players[a.player_id]
                    before = dict(rec)
                    go.set()
                    deadline = time.monotonic() + 10
                    while self.service.rechecking and time.monotonic() < deadline:
                        time.sleep(0.01)
                self.assertEqual({k: rec.get(k) for k in before}, before)
                self.assertEqual(new.call("GET", "/play/v1/me")[0], 200)
                self.stopper()

    def test_a_question_that_fails_whatever_the_way_is_not_asked_over_and_over(self):
        self.start()
        a = self.player("1001", "阿石")
        self.later(self.service.cfg.member_recheck_seconds + 1)
        asked = []

        def broken(*args):
            asked.append(args)
            if len(asked) > 20:
                time.sleep(1)                                         # (so a failing test ends)
            raise TypeError("x")
        with mock.patch.object(self.service, "_ask_membership", broken):
            for _ in range(3):
                with self.service.lock:
                    self.service._start_rechecks()
                deadline = time.monotonic() + 5
                while self.service.recheckers and time.monotonic() < deadline:
                    time.sleep(0.01)
            self.assertEqual((len(asked), self.service.recheckers), (3, 0))
            self.later(10)
            with mock.patch.object(play_module, "RECHECK_WAIT_SECONDS", 0.2):                # and nobody is let in on it
                self.assert_error(a.call("GET", "/play/v1/me"), 503, "server_busy")
            self.assertEqual(len(asked), 4)                                                   # once more, for the request
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    def test_a_recheck_time_that_is_none_is_one_that_is_due(self):
        for field, value in (("next_check", "past"), ("next_check", None), ("next_check", [1]), ("next_check", 10 ** 400),
                             ("next_check", T0 + 400 * DAY), ("recheck_failures", "x"), ("recheck_failures", -3), ("member_seen", {}),
                             ("member_seen", T0 + 400 * DAY)):
            with self.subTest(field=field, value=str(value)[:20]):
                shutil.rmtree(self.data, True)
                self.start()
                a = self.player("1001", "阿石")
                self.stopper()
                held = self.play_file("players.json")
                held["players"][a.player_id][field] = value
                self.write_play_file("players.json", held)
                self.start()
                asked = self.discord.member_checks
                self.service.tick()
                self.service.recheck_members()
                self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)
                if field == "next_check":
                    self.assertEqual(self.discord.member_checks, asked + 1)
                self.discord.members["1001"] = None
                self.later(self.service.cfg.member_recheck_seconds + 1)
                self.service.recheck_members()
                self.assert_error(a.call("GET", "/play/v1/me"), 403, "not_member")
                self.assertNotIn("periodic work failed", self.log.getvalue())
                self.discord.members["1001"] = "阿石"
                self.stopper()
                held["players"][a.player_id].update({"next_check": self.now() + 1, field: value})      # and Discord down:
                self.write_play_file("players.json", held)                                          # it ends as ever
                self.write_play_file("sessions.json", {"sessions": {play_module._hash(a.cookie): {
                    "player_id": a.player_id, "created": self.now(), "used": self.now()}}})
                self.discord.unavailable = True
                self.start(session_idle_seconds=9 * DAY, session_max_seconds=20 * DAY)
                for _ in range(play_module.MAX_RECHECK_FAILURES + 1):
                    self.later(self.service.cfg.member_recheck_seconds + 1)
                    self.service.recheck_members()
                self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")
                self.assertNotIn("recheck failed: TypeError", self.log.getvalue())
                self.discord.unavailable = False
                self.stopper()

    def test_one_piece_of_the_periodic_work_that_fails_holds_up_no_other(self):
        """Each of them, one at a time; and it is said once, not every second."""
        jobs = {"_start_rechecks": None, "_expire_sessions": None, "_expire_support": None, "_retry_unwritten": None,
                "advance_clock": None, "_sync_announcements": None, "sweep_retention": None}
        self.start()
        for broken in jobs:
            with self.subTest(broken):
                self.later(self.service.cfg.world_clock_seconds + play_module.RETENTION_EVERY_SECONDS)
                ran, patches = [], []
                for name in jobs:
                    def job(*args, name=name, **kw):
                        ran.append(name)
                        if name == broken:
                            raise TypeError("x")
                    patches.append(mock.patch.object(self.service, name, job))
                patches.append(mock.patch.object(self.service.inbox, "run", lambda *a, **k: ran.append("inbox")))
                for patch in patches:
                    patch.start()
                before = self.log.getvalue().count("periodic work failed")
                try:
                    self.service.tick()
                    self.service.tick()
                finally:
                    for patch in patches:
                        patch.stop()
                self.assertEqual(set(ran), {*jobs, "inbox"})
                self.assertEqual(self.log.getvalue().count("periodic work failed") - before, 1)
        self.service.tick()

    def test_a_session_ended_with_the_membership_stays_ended_wherever_a_stop_comes(self):
        """The player's record says no member; the sessions' own file was never written."""
        self.start()
        a = self.player("1001", "阿石")
        self.discord.members["1001"] = None
        self.later(self.service.cfg.member_recheck_seconds + 1)
        real = self.service.files.write

        def full(rel, value):
            if rel == "sessions.json":
                raise OSError(28, "No space left on device")
            return real(rel, value)
        with mock.patch.object(self.service.files, "write", full):
            self.service.recheck_members()
            self.stopper()
        self.assertFalse(self.play_file("players.json")["players"][a.player_id]["member"])
        self.assertFalse(any(s.get("revoked") for s in self.play_file("sessions.json")["sessions"].values()))
        self.start()
        new = self.login("1001")                                                      # a member again
        for _ in range(2):
            self.assert_error(a.call("GET", "/play/v1/me"), 403, "not_member")
            self.assertEqual(new.call("GET", "/play/v1/me")[0], 200)
            self.restart()

    def test_a_membership_that_ended_is_on_the_disk_whichever_write_fails_or_is_the_last(self):
        """The recheck finds that the player left; one of the two files cannot be written, or the process ends between them. The
        player is let into the guild again meanwhile: the session of before stays over, whatever the disk was left with."""
        self.start()
        real = self.service.files.write
        for user, what in (("1001", "players.json"), ("1002", "sessions.json"), ("1003", "a stop between the two")):
            with self.subTest(what):
                old = self.player(user, f"阿石{user}")
                self.discord.members[user] = None
                self.later(self.service.cfg.member_recheck_seconds + 1)
                written, kept = [], self.base / f"kept-{user}"

                def write(rel, value):
                    if rel == what:
                        raise OSError(28, "No space left on device")
                    real(rel, value)
                    ended = value["players"][old.player_id]["member"] is False if rel == "players.json" else rel == "sessions.json" and \
                        any(one["player_id"] == old.player_id and one.get("revoked") for one in value["sessions"].values())
                    if ended and not written:                 # (the periodic work may write either before)
                        for name in ("data", "outside"):
                            shutil.copytree(self.base / name, kept / name, ignore=shutil.ignore_patterns("*.lock"))
                        written.append(rel)
                with mock.patch.object(self.service.files, "write", write), mock.patch.object(self.service.lock, "notify_all") as told:
                    self.service.recheck_members()
                self.assertTrue(told.called)                                      # (a stream of theirs ends all the same)
                self.assertEqual(self.service.sessions_unsaved, what == "sessions.json")
                self.service.tick()                                               # the disk works again, and nobody else comes
                self.assertFalse(self.service.sessions_unsaved)
                self.stopper()
                if what == "a stop between the two":
                    for name in ("data", "outside"):
                        shutil.rmtree(self.base / name)
                        (kept / name).rename(self.base / name)
                del self.discord.members[user]
                self.start()
                real = self.service.files.write
                self.assert_error(old.call("GET", "/play/v1/me"), 403, "not_member")
                new = self.login(user)
                self.restart()
                real = self.service.files.write
                self.assert_error(old.call("GET", "/play/v1/me"), 403, "not_member")
                self.assertEqual(new.call("GET", "/play/v1/me")[0], 200)

    def test_unchecked_sessions_stay_ended_when_only_players_was_written(self):
        self.play_overrides = {}                 # replay the data as at a crash, without an external generation
        long = dict(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
        self.start(**long)
        a = self.player("1001", "阿石")
        interval = self.service.cfg.member_recheck_seconds
        self.discord.unavailable = True
        for _ in range(play_module.MAX_RECHECK_FAILURES - 1):
            self.later(interval)
            self.service.recheck_members()
        self.later(interval)
        with mock.patch.object(self.service, "_save_sessions", side_effect=OSError(28, "full")):
            self.service.recheck_members()
            self.backup("stopped")
        self.stopper()
        self.put_back("stopped")
        self.assertTrue(self.play_file("sessions.json")["sessions"])
        self.start(**long)
        self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")
        self.stopper()
        self.assertFalse(self.play_file("sessions.json")["sessions"])
        self.put_back("stopped")
        self.discord.unavailable = False
        self.start(**long)
        self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")
        self.assertEqual(self.login("1001").call("GET", "/play/v1/me")[0], 200)

    def test_a_future_check_cannot_extend_the_last_membership_answer(self):
        long = dict(session_idle_seconds=10 * DAY, session_max_seconds=20 * DAY)
        self.start(**long)
        a = self.player("1001", "阿石")
        interval = self.service.cfg.member_recheck_seconds
        self.stopper()
        self.later(play_module.MAX_RECHECK_FAILURES * interval)
        self.as_the_version_before(a.player_id, next_check=self.now() + interval, member_due=self.now() + interval)
        self.discord.unavailable = True
        self.start(**long)
        self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")

    def test_sessions_that_end_unchecked_tell_their_streams_whatever_the_disk_says(self):
        self.start()
        a = self.player("1001", "阿石")
        self.discord.unavailable = True
        self.later(play_module.MAX_RECHECK_FAILURES * self.service.cfg.member_recheck_seconds + 1)
        real = self.service.files.write

        def full(rel, value):
            if rel == "sessions.json":
                raise OSError(28, "No space left on device")
            return real(rel, value)
        with mock.patch.object(self.service.files, "write", full), mock.patch.object(self.service.lock, "notify_all") as told:
            due = self.service.players[a.player_id]["next_check"]
            self.assertRaises(OSError, self.service._ask_membership, a.player_id, "1001", self.service.now(), due)
        self.assertTrue(told.called)
        self.assertIn("a player's sessions ended", self.log.getvalue())
        self.assertTrue(self.service.sessions_unsaved)

    def test_a_member_again_is_not_said_before_the_sessions_that_ended_are(self):
        self.start()
        a = self.player("1001", "阿石")
        self.discord.members["1001"] = None
        self.later(self.service.cfg.member_recheck_seconds + 1)
        self.service.recheck_members()
        order, real = [], self.service.files.write
        with mock.patch.object(self.service.files, "write", lambda rel, value: (order.append(rel), real(rel, value))[1]):
            self.login("1001")
        self.assertEqual(order[:2], ["sessions.json", "players.json"])
        self.assertIsNotNone(a)

    def test_a_player_back_in_the_guild_leaves_the_sessions_that_ended_as_they_are(self):
        """RFC-0004 §2.3: kept until they would have run out, or are signed out."""
        self.start()
        old = self.player("1001", "阿石")
        self.discord.members["1001"] = None
        self.later(self.service.cfg.member_recheck_seconds + 1)
        self.service.recheck_members()
        self.assert_error(old.call("GET", "/play/v1/me"), 403, "not_member")
        new = self.login("1001")
        self.assertEqual(new.call("GET", "/play/v1/me")[0], 200)
        self.assert_error(old.call("GET", "/play/v1/me"), 403, "not_member")
        for _ in range(play_module.MAX_SESSIONS_PER_PLAYER - 1):                       # they take no place of a good one
            self.login("1001")
        self.assertEqual(new.call("GET", "/play/v1/me")[0], 200)
        self.assertEqual(old.call("POST", "/play/v1/auth/logout", csrf=False)[0], 204)
        self.assertEqual(old.call("GET", "/play/v1/me")[0], 401)
        self.assertEqual(new.call("GET", "/play/v1/me")[0], 200)

    def test_sessions_that_ended_do_not_pile_up(self):
        self.start()
        for _ in range(play_module.REVOKED_SESSIONS_KEPT + 5):
            self.login("1001")
            self.discord.members["1001"] = None
            self.later(self.service.cfg.member_recheck_seconds + 1)
            self.service.recheck_members()
        self.login("1001")
        held = list(self.service.sessions.values())
        self.assertEqual(sum(bool(s.get("revoked")) for s in held), min(len(held) - 1, play_module.REVOKED_SESSIONS_KEPT))

    def test_a_session_in_use_lives_however_short_its_idle_time_is(self):
        self.start(session_idle_seconds=30)
        a = self.player("1001", "阿石")
        for _ in range(11):
            self.later(10)
            self.service.tick()
            self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.restart(session_idle_seconds=30)                                    # and what is on the disk is not far behind
        self.later(10)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.later(31)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 401)

    def test_the_last_use_of_a_session_is_kept_by_a_stop(self):
        self.start(session_idle_seconds=30)
        a = self.player("1001", "阿石")
        self.later(8)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)                 # written
        self.later(6)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)                 # too soon to be written again
        self.restart(session_idle_seconds=30)
        self.later(25)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)

    def test_a_request_does_not_write_the_sessions_each_time(self):
        self.start()
        a = self.player("1001", "阿石")
        writes, real = [], self.service.files.write
        self.later(play_module.SESSION_TOUCH_SECONDS + 1)
        with mock.patch.object(self.service.files, "write", lambda rel, value: (writes.append(rel), real(rel, value))[1]):
            for _ in range(20):
                self.later(1)
                self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.assertEqual(writes.count("sessions.json"), 1)

    def test_the_use_of_a_session_is_written_though_nobody_comes_after(self):
        """Two players a few seconds apart: the second's use is too soon for a write of its own, and no request follows. The
        periodic work writes it when its time has come, once, and nothing when there is nothing."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.later(3600)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.later(5)
        self.assertEqual(b.call("GET", "/play/v1/session")[0], 200)
        seen = self.now()
        used = lambda: max(s["used"] for s in self.play_file("sessions.json")["sessions"].values() if s["player_id"] == b.player_id)      # noqa: E731
        self.service.tick()
        self.assertLess(used(), seen)
        writes, real = [], self.service.files.write
        with mock.patch.object(self.service.files, "write", lambda rel, value: (writes.append(rel), real(rel, value))[1]):
            for _ in range(20):
                self.later(10)
                self.service.tick()
        self.assertEqual((used(), writes.count("sessions.json")), (seen, 1))


# --------------------------------------------------------------------------- 8, 9, 10, 14: whose page it is, and a reset


class ViewTests(ReleaseCase):
    def view(self, client) -> str:
        return client.call("GET", "/play/v1/session")[3]["session"]["view"]

    def test_a_move_is_answered_for_the_character_that_moved(self):
        """The page is of the old character; it is made anew the moment the move is written."""
        self.start()
        a = self.player("1001", "阿石")
        page = self.view(a)
        real, made = self.service._let_go, []

        def made_anew(pid):
            real(pid)
            if pid == a.player_id and not made:
                made.append(1)
                self.service.reset_character(pid)
                self.service.create_character(pid, {"name": "新石"})
        with mock.patch.object(self.service, "_let_go", made_anew):
            status, _, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}, headers={"X-Seed-View": page})
        self.assertEqual(made, [1])
        now = self.view(a)
        self.assertNotEqual(now, page)
        self.assertNotIn("新石", json.dumps(body, ensure_ascii=False))
        self.assertNotIn(now, json.dumps(body))
        self.assertEqual((status, body["me"]["character"]["name"], body["me"]["view"]), (200, "阿石", page))

    def test_a_character_made_is_told_with_its_own_view(self):
        """It is reset and made anew, alike to the second, before the answer is put together."""
        self.start()
        a = self.login("1001")
        real, made = self.service.create_character, []

        def made_anew(pid, *args, **kw):
            answer = real(pid, *args, **kw)
            made.append(self.service._view_of(pid, next(iter(self.service.sessions))))
            self.service.reset_character(pid)
            real(pid, {"name": "阿石"})
            return answer
        with mock.patch.object(self.service, "create_character", made_anew):
            status, _, _, body = a.call("POST", "/play/v1/character", {"name": "阿石"})
        self.assertEqual((status, body["view"]), (201, made[0]))
        self.assertNotEqual(self.view(a), made[0])
        self.assert_error(a.call("GET", "/play/v1/me", headers={"X-Seed-View": made[0]}), 409, "view_changed")

    def test_a_consent_answer_is_told_to_the_page_that_asked_alone(self):
        self.start(consent=test_play_consent_settings())
        a = self.player("1001", "阿石")
        page = self.view(a)
        real, made = self.service.me_answer, []

        def made_anew(pid, session_hash):
            if not made:
                made.append(1)
                self.service.reset_character(pid)
                self.service.create_character(pid, {"name": "新石"})
            return real(pid, session_hash)
        with mock.patch.object(self.service, "me_answer", made_anew):
            status, _, _, body = a.call("PUT", "/play/v1/me/consent", {"collect": True}, headers={
                "X-Seed-View": page, "Origin": ORIGIN, "X-Seed-CSRF": a.csrf})
        self.assertEqual((status, body["error"]["code"]), (409, "view_changed"))
        self.assertNotIn("新石", json.dumps(body, ensure_ascii=False))

    def test_a_sign_out_of_an_old_page_ends_nothing(self):
        self.start()
        a = self.player("1001", "阿石")
        page = self.view(a)
        real, made = self.service.logout, []

        def made_anew(*args, **kw):
            made.append(1)
            self.service.reset_character(a.player_id)
            self.service.create_character(a.player_id, {"name": "新石"})
            return real(*args, **kw)
        with mock.patch.object(self.service, "logout", made_anew):
            answer = a.call("POST", "/play/v1/auth/logout", headers={"X-Seed-View": page})
        self.assertEqual(made, [1])
        self.assert_error(answer, 409, "view_changed")
        self.assertEqual(all_headers(answer[1], "set-cookie"), [])                    # the browser keeps its session too
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.assertEqual(a.call("POST", "/play/v1/auth/logout", headers={"X-Seed-View": self.view(a)})[0], 204)

    def test_character_generation(self):
        self.start()
        a = self.login("1001")
        session = lambda client: client.call("GET", "/play/v1/session")[3]["session"]  # noqa: E731
        empty = session(a)
        made = a.call("POST", "/play/v1/character", {"name": "阿石"})[3]
        first = session(a)
        mark = first["character_generation"]
        self.assertRegex(mark, r"^[0-9a-f]{32}$")
        self.assertNotIn(mark, (empty["character_generation"], first["view"], first["csrf"], self.service.players[a.player_id]["view"]))
        self.assertEqual(made["character_generation"], mark)
        other = session(self.login("1001"))
        self.assertNotEqual(other["view"], first["view"])
        self.assertEqual(other["character_generation"], mark)
        self.restart()
        self.assertEqual(session(a)["character_generation"], mark)
        self.service.reset_character(a.player_id)
        self.assertNotIn(session(a)["character_generation"], (mark, empty["character_generation"]))
        self.service.create_character(a.player_id, {"name": "阿石"})
        self.assertNotEqual(session(a)["character_generation"], mark)
        self.stopper()
        data = self.play_file("players.json")
        rec = data["players"][a.player_id]
        del rec["view"], rec["character"]["view"]
        self.write_play_file("players.json", data)
        self.start()
        legacy = session(a)["character_generation"]
        self.assertEqual(session(self.login("1001"))["character_generation"], legacy)
        self.service.reset_character(a.player_id)
        self.service.create_character(a.player_id, {"name": "阿石"})
        self.assertNotEqual(session(a)["character_generation"], legacy)

    def test_no_view_comes_back(self):
        self.start()
        a = self.login("1001")
        seen = [self.view(a)]
        for n in range(3):
            self.assertEqual(a.call("POST", "/play/v1/character", {"name": f"旅人{n}"})[0], 201)
            seen.append(self.view(a))
            self.service.reset_character(a.player_id)
            seen.append(self.view(a))
        self.assertEqual(len(set(seen)), len(seen))
        self.assert_error(a.call("POST", "/play/v1/character", {"name": "舊分頁"}, headers={"X-Seed-View": seen[0]}),
                          409, "view_changed")
        self.restart()
        self.assertEqual(self.view(a), seen[-1])                                      # the same after a restart

    def test_a_view_from_before_is_the_same_after_the_upgrade(self):
        """A record without the new value: the page a player had open goes on."""
        self.start()
        a, b = self.player("1001", "阿石"), self.login("1002")
        self.stopper()
        held = self.play_file("players.json")
        for rec in held["players"].values():
            rec.pop("view", None)
        self.write_play_file("players.json", held)
        self.start()
        import hashlib
        import hmac
        own = held["players"][a.player_id]["character"]["view"]
        for client, of in ((a, f"id:{own}"), (b, "none")):
            key = next(k for k, s in self.service.sessions.items() if s["player_id"] == client.player_id)
            self.assertEqual(self.view(client), play_module._b64(hmac.new(
                self.service.key, f"view:{key}:{of}".encode(), hashlib.sha256).digest()))

    def test_a_reset_done_again_after_a_write_that_failed_is_really_done(self):
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service, "_save_players", side_effect=OSError(28, "full")), \
                self.assertRaises(play_module.PlayError):
            self.service.reset_character(a.player_id)
        self.service.reset_character(a.player_id)
        self.assertIsNone(self.play_file("players.json")["players"][a.player_id]["character"])
        self.restart()
        self.assert_error(a.call("GET", "/play/v1/character"), 404, "no_character")


def test_play_consent_settings():
    from theseed_server.settings import PlayConsent
    return PlayConsent(enabled=True)


test_play_consent_settings.__test__ = False


# --------------------------------------------------------------------------- 15: what is not committed yet


class CommittedAloneTests(ReleaseCase):
    """The world puts a turn's new layer in place before its files are written, and takes it back when they cannot be."""

    def held(self, client) -> set:
        """The flags the opening in this player's `/me` is judged by."""
        seen, real = [], self.service._held

        def held(*args, **kw):
            seen.append(real(*args, **kw))
            return seen[-1]
        began = time.monotonic()
        with mock.patch.object(self.service, "_held", held):
            status, _, _, body = client.call("GET", "/play/v1/me", timeout=10)
            npcs = client.call("GET", "/play/v1/npcs", timeout=10)
        self.assertLess(time.monotonic() - began, 5)                    # nobody waits for another player's save
        self.assertEqual((status, npcs[0]), (200, 200))
        self.assertIsNotNone(body["me"]["opening"])
        self.assertTrue(seen)
        return set().union(*seen)

    def test_nobody_is_shown_a_world_flag_whose_save_may_yet_fail(self):
        for ends in ("fails", "is written"):
            with self.subTest(ends):
                shutil.rmtree(self.data, True)
                self.start()
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                save = self.service.world.save
                real, inside, go = save.write_world, threading.Event(), threading.Event()

                def slow(data, save=save, real=real, inside=inside, go=go, ends=ends):
                    save.write_world = real
                    inside.set()
                    go.wait(20)
                    if ends == "fails":
                        raise OSError(28, "No space left on device")
                    real(data)
                save.write_world = slow
                turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
                self.assertTrue(inside.wait(10))
                self.assertIn("harbor_bell_rung", self.service.world.layer.world_flags["zone-a"])       # in hand already
                try:
                    self.assertNotIn("harbor_bell_rung", self.held(b))
                finally:
                    go.set()
                status = self.wait_turn(a, turn)["status"]
                self.assertEqual(status, "voided" if ends == "fails" else "committed")
                self.assertEqual("harbor_bell_rung" in self.held(b), ends == "is written")
                self.assertIsNone(self.service.before_save)
                self.stopper()

    def test_a_save_that_ends_unknown_shows_nothing_of_it_until_the_world_was_opened_again(self):
        from test_play_round3 import slow_save, wait_for
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        reopen, self.service._reopen = self.service._reopen, lambda: None
        inside, go = slow_save(self, fail_after=True, unreadable=True)
        turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        go.set()
        self.assertTrue(wait_for(lambda: self.service.world_down is not None))
        self.assertNotIn("harbor_bell_rung", self.held(b))
        reopen()
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")                      # it was written after all
        self.assertIn("harbor_bell_rung", self.held(b))


# --------------------------------------------------------------------------- the two additions


class AdditionTests(ReleaseCase):
    PACK_ZONES = ("zone-a", "zone-b")

    def test_a_zone_a_player_was_let_in_to_stays_past_their_way_when_the_setting_goes(self):
        """Judged by the zones as `_travel_view` sees them: three in order, the middle one closed, the last visited by the
        direct way while it was open to all."""
        self.start()
        a = self.player("1001", "阿石")
        service, state = self.service, self.service.world.players[a.player_id]
        zones = ["zone-a", "zone-b", "zone-c", "zone-d"]
        with mock.patch.multiple(service, zone_order=zones, zones={z: service.zones["zone-a"] for z in zones},
                                 _zone_name={z: z for z in zones}, closed_zones=frozenset({"zone-b"}), direct_zones=frozenset()):
            let_in = replace(state, zone_id="zone-a", visited=["zone-a", "zone-c"], direct=["zone-c"])
            offered = service._travel_view(let_in)["destinations"]
            self.assertEqual(offered, [{"zone_id": "zone-c", "name": "zone-c", "visited": True, "direct": True}])
            walked = replace(state, zone_id="zone-a", visited=["zone-a"], direct=[])
            self.assertEqual([d["zone_id"] for d in service._travel_view(walked)["destinations"]], ["zone-c"])
        with mock.patch.multiple(service, zone_order=zones, zones={z: service.zones["zone-a"] for z in zones},
                                 _zone_name={z: z for z in zones}, closed_zones=frozenset(), direct_zones=frozenset()):
            behind = replace(state, zone_id="zone-b", visited=["zone-a", "zone-b", "zone-c"], direct=["zone-c"])
            offered = {d["zone_id"]: "direct" in d for d in service._travel_view(behind)["destinations"]}
            self.assertEqual(offered, {"zone-a": False, "zone-c": False})                       # come to on their own way

    def test_a_code_of_an_earlier_version_is_told_as_the_one_there_is_now(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        rel = f"turns/{a.player_id}.json"
        data, sent = self.play_file(rel), str(uuid.uuid4())
        data["turns"].append(dict(data["turns"][0], id="t_" + "0" * 24, seq=2, status="voided", void_reason="other_player",
                                  narration=None, suggestions=None, commit_mark=None, client_turn_id=sent, action="#look 舊的",
                                  client_turn_id_sent=None, action_hash=play_module._hash("#look 舊的"),
                                  error={"code": "other_player", "message": "提到了別人。", "request_id": "r"}))
        data["seq"] = 2
        self.write_play_file(rel, data)
        self.start()
        one = a.call("GET", "/play/v1/turns/t_" + "0" * 24)
        again = self.act(a, "#look 舊的", sent)
        _, _, events = self.events(a, "/play/v1/turns/t_" + "0" * 24 + "/events")
        for shown in (one[3], a.call("GET", "/play/v1/turns")[3], again[3], events):
            self.assertNotIn("other_player", json.dumps(shown))
        self.assertEqual((one[3]["turn"]["error"]["code"], events[-1]["data"]["error"]["code"]), ("rule_violation",) * 2)
        self.assertEqual(again[0], 200)
        self.assertEqual(self.play_file(rel)["turns"][1]["error"]["code"], "other_player")     # the record stays what it was


assert PlayTravel and plan and scene and Support and SupportUnavailable and rfc3339        # (names the tests above lean on)


if __name__ == "__main__":
    unittest.main()
