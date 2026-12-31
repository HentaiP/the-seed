#!/usr/bin/env python3
"""Offline recovery checks, lock lifetime and limits on live play."""

import http.client
import os
import sys
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PlayCase  # noqa: E402
from theseed.fs import SaveRoot, saves  # noqa: E402
from theseed_server import play, play_admin  # noqa: E402
from theseed_server.play_names import plain_text  # noqa: E402
from theseed_server.play_store import Files, StoreError  # noqa: E402


class PlayChecks(PlayCase):
    def test_split_accept_for_a_player(self):
        self.start()
        client = self.login("123")
        for first, last, expected in (("*/*;q=0", "application/json", 200), ("*/*", "application/json;q=0", 406)):
            with self.subTest(first=first):
                conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
                try:
                    conn.putrequest("GET", "/play/v1/session")
                    conn.putheader("Cookie", f"__Host-seed_play={client.cookie}")
                    conn.putheader("Accept", first)
                    conn.putheader("Accept", last)
                    conn.endheaders()
                    with conn.getresponse() as answer:
                        self.assertEqual(answer.status, expected)
                finally:
                    conn.close()

    @unittest.skipUnless(os.name == "nt", "Windows lock handle")
    def test_deleted_lock_is_not_a_lock(self):
        with SaveRoot.open(self.base) as root:
            with mock.patch.object(saves._windows, "deleted", return_value=True):
                with self.assertRaises(FileNotFoundError), root.lock("server.lock"):
                    self.fail("using a deleted file")
            with root.lock("server.lock", timeout=0):
                pass

    def test_the_server_lock_must_have_one_name(self):
        with SaveRoot.open(self.base) as root:
            other = self.base / "other"
            other.touch()
            os.link(other, self.base / "server.lock")
            with self.assertRaises(OSError):
                play_admin.hold_server_lock(root).release()

    def test_world_recovery_is_unfinished(self):
        with SaveRoot.open(self.base) as root:
            files = Files(root)
            root.write_atomic("players.json", b'{"players":{}}')
            for name in ("world/import.json", "world/memory/.return", "world/pack-change/backup"):
                with self.subTest(name=name):
                    root.write_atomic(name, b"x")
                    with self.assertRaisesRegex(StoreError, "unfinished"):
                        play.unfinished_on_disk(files)
                    root.remove(name)
            self.assertEqual(play.unfinished_on_disk(files), [])

    def test_many_commands_do_not_prevent_a_start(self):
        for place in (play_admin.INBOX, play_admin.DONE):
            with self.subTest(place=place), SaveRoot.open(self.base / place, create=True) as root:
                folder = root.path / place
                folder.mkdir(parents=True)
                for n in range(4097):
                    path = folder / f"1800000000000-{n:08x}.json"
                    path.write_bytes(b'{"command":"pause"}')
                    os.utime(path, (1, 1))
                inbox = play_admin.Inbox(root)
                inbox.run(mock.Mock(closing=False), waiting_apart=False)
                if place == play_admin.INBOX:
                    self.assertEqual(len(inbox.earlier), 4097 - play_admin.MAX_COMMANDS)
                    self.assertIn(path.name, inbox.earlier)
                else:
                    self.assertFalse(list(folder.iterdir()))

    def test_unused_lock_slots_are_released(self):
        with SaveRoot.open(self.base) as root:
            for i in range(20):
                root.hold_lock(str(i))
                root.release_lock(str(i))
            self.assertFalse(root._taking)

    def test_daily_counts_survive_deletion_with_limits_off(self):
        from theseed_server.settings import RateLimits
        limits = RateLimits(enabled=True)
        self.start(rate_limits=limits)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.restart()
        self.service.delete_actions(a.player_id)
        self.restart(rate_limits=limits)
        self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), 1)

    def test_daily_counts_use_the_time_under_the_lock(self):
        import uuid
        from test_play import EchoSupport
        from theseed_server.settings import RateLimits
        self.support = EchoSupport()
        s = self.start(rate_limits=RateLimits(enabled=True))
        pid = self.player("1001", "阿石").player_id

        def midnight():
            self.clock[0] += 86400
        s.submit_turn(pid, {"client_turn_id": str(uuid.uuid4()), "action": "#look 看看"}, "r", still=midnight)
        s.submit_message(pid, {"client_message_id": str(uuid.uuid4()), "text": "問題"}, "r", None, still=midnight)
        self.assertEqual(s.daily.count(pid, "support", self.now()), 1)

    def test_daily_retains_refunds_only_until_the_previous_days_turn_settles(self):
        from theseed_server.play_store import Daily
        with SaveRoot.open(self.base) as root:
            files = Files(root)
            daily = Daily(files, "UTC")
            day = daily.take("p", "turns", 0, "first")
            daily.undo("p", "turns", day, "first", refund=True)
            daily.take("p", "turns", 1, "second")
            daily.take("p", "support", 86400, "message")
            daily = Daily(files, "UTC")
            self.assertEqual(daily.count_on("p", "turn_refunds", day), 1)
            self.assertEqual(daily.count("p", "turn_refunds", 86400), 0)
            daily.settle("second")
            daily.save()
            daily = Daily(files, "UTC")
            self.assertEqual(daily.count_on("p", "turn_refunds", day), 0)
            self.assertEqual(daily.count("p", "support", 86400), 1)

    def test_daily_record_rejects_bad_dates_and_counts(self):
        from theseed_server.play_store import Daily
        with SaveRoot.open(self.base) as root:
            files = Files(root)
            for day, turns in (("2026-02-29", 0), ("2026-02-28", -1)):
                files.write("quota.json", {"counts": {"p": {"day": day, "turns": turns}}})
                with self.subTest(day=day), self.assertRaises(StoreError):
                    Daily(files, "UTC")

    def test_bad_deletion_time_is_caught_before_a_sweep(self):
        self.start()
        pid = self.player("1001", "阿石").player_id
        self.stopper()
        with SaveRoot.open(self.base / "data" / "play") as root:
            files = Files(root)
            data = files.read_there("players.json")
            data["players"][pid]["actions_deleted_at"] = "yesterday"
            files.write("players.json", data)
        with self.assertRaisesRegex(StoreError, "actions_deleted_at"):
            self.start()

    def test_bad_login_path(self):
        from dataclasses import replace
        with self.assertRaisesRegex(ValueError, "post_login_path"):
            self.settings(auth=replace(self.settings().play.auth, post_login_path="/a\u007f"))

    def test_bad_midnight_is_rejected_even_if_python_normalizes_it(self):
        import argparse
        from theseed_server.settings import _backup_time
        with mock.patch("datetime.datetime") as dt, self.assertRaises(argparse.ArgumentTypeError):
            dt.fromisoformat.return_value.timestamp.return_value = 0
            _backup_time("2026-01-31T24:00:00Z")

    def test_replacing_the_play_key_does_not_revoke_sessions(self):
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        (self.base / "data" / "secrets" / "play_key").unlink()
        self.start()
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)

    def test_bad_restore_times(self):
        import argparse
        from theseed_server.settings import _backup_time
        from theseed_server.play_store import parse_rfc3339
        with self.assertRaises(argparse.ArgumentTypeError):
            _backup_time("2026-01-01T00:00:00+08:60")
        with self.assertRaises(ValueError):
            parse_rfc3339("2026-01-01T00:00:61Z")

    def test_overflow_is_not_a_saved_number(self):
        with SaveRoot.open(self.base) as root:
            root.write_atomic("old.json", b'{"created_at":1e999}')
            with self.assertRaises(StoreError):
                Files(root).read_there("old.json")

    def test_usage_sweep_continues_after_a_failed_removal(self):
        from theseed_server.play_usage import UsageLog, USAGE_DIR
        with SaveRoot.open(self.base) as root:
            names = [f"{USAGE_DIR}/2026-02-{day}.jsonl" for day in (10, 11, 30)]
            for name in names:
                root.write_atomic(name, b"")
            remove = root.remove

            def fail(name):
                if name == names[0]:
                    raise PermissionError
                return remove(name)

            with mock.patch.object(root, "remove", fail):
                UsageLog(root, "UTC", 1, mock.Mock()).sweep(self.now())
            self.assertEqual([root.exists(n) for n in names], [True, False, True])

    def test_failed_support_thread_leaves_no_call(self):
        import uuid
        from test_play import EchoSupport
        self.support = EchoSupport()
        service = self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(service, "_thread", side_effect=RuntimeError):
            result = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "你好"})
            self.assert_error(result, 503, "server_busy")
        self.assertFalse(service.support_began)

    def test_only_the_shown_part_of_a_reply_is_segmented(self):
        from theseed_server.play_support import ModelSupport
        model = mock.Mock()
        model.chat_json.return_value = {"reply": "x" * 100000}
        support = ModelSupport(model, "")
        with mock.patch.object(support, "messages", return_value=[]):
            self.assertEqual(len("".join(support.answer({}, "hello", None))), play.SUPPORT_REPLY_MAX)
        text = "a\nb\n" + "x" * 100000 + "\nend"
        self.assertEqual("".join(play.segments(text)), text)

    def test_consent_window_expires(self):
        service = self.start()
        service.consent_changes.take("player", self.now() - 61)
        service._expire_sessions(self.now())
        self.assertFalse(service.consent_changes.events)

    def test_variation_selectors_follow_their_base(self):
        from theseed_server.settings import PlayConsent
        self.start(consent=PlayConsent(question="\u1820\u180b?"))
        for selector in "\u180b\u180c\u180d\u180f":
            text = "\u1820" + selector
            self.assertEqual(plain_text(text, max_chars=10), text)
            self.assertIsNone(plain_text("a" + selector, max_chars=10))
        for text in ("神\ufe00", "∩\ufe00", "☀\ufe0e", "1\ufe0f\u20e3", "揮手 \ufe0f"):
            self.assertEqual(plain_text(text, max_chars=10), text)
        for selector in ("\u180b", "\u180f", "\ufe00", "\ufe0e", "\ufe0f", "\U000e0100"):
            for text in (selector, selector + "a", "a\n" + selector, "☀\ufe0f" + selector):
                self.assertIsNone(plain_text(text, max_chars=10))

    def test_ideographic_variation_in_a_notice_and_a_message_sent_again(self):
        import uuid
        from test_play import EchoSupport
        from theseed_server.settings import PlayConsent
        text = "辻\U000e0100"
        self.support = EchoSupport()
        consent = PlayConsent(notice=text)
        self.start(consent=consent)
        a = self.login("1001")
        body = {"client_message_id": str(uuid.uuid4()), "text": text}
        path = "/play/v1/support/messages"
        first = a.call("POST", path, body)
        self.assertEqual(first[0], 202)
        mid = first[3]["message"]["id"]
        self.wait_message(a, mid)
        self.restart(consent=consent)
        again = a.call("POST", path, body)
        self.assertEqual((again[0], again[3]["message"]["id"]), (200, mid))

    def test_ideographic_variation_requires_a_preceding_han_character(self):
        for text in ("辻\U000e0100", "\U00020000\U000e01ef"):
            self.assertEqual(plain_text(text, max_chars=10), text)
        for text in ("\U000e0100辻", "辻\U000e0100\U000e0101", "辻 \U000e0100", "カ\U000e0100", "🌱\U000e0100"):
            self.assertIsNone(plain_text(text, max_chars=10))

    def test_invisible_text_is_not_an_action(self):
        for text in ("\u3164", "\u2800", "\ufe0f", "a\U000e0100"):
            with self.subTest(text=text):
                self.assertIsNone(plain_text(text, max_chars=10))
        for ch in "\u034f\u115f\u1160\u17b4\u17b5\u2800\u3164\uffa0":
            self.assertIsNone(plain_text("a" + ch, max_chars=10))
        self.assertEqual(plain_text("☀\uFE0F", max_chars=10), "☀\uFE0F")

    def test_waiting_turns_share_one_timer(self):
        service = self.start(queue_timeout_seconds=1)
        a, b, c = [self.player(str(1001 + i), name) for i, name in enumerate(("阿石", "小滿", "小松"))]
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        with mock.patch.object(service, "_timer", wraps=service._timer) as timer:
            self.act(a, "#bell 敲鐘")
            self.assertTrue(started.wait(60))
            waiting = [(p, self.act(p, "#look 看看")[3]["turn"]["id"]) for p in (b, c)]
            self.assertLessEqual(sum(call.args[1] == "queue timer" for call in timer.call_args_list), 1)
            for p, tid in waiting:
                self.assertEqual(self.wait_turn(p, tid)["error"]["code"], "queue_timeout")


if __name__ == "__main__":
    unittest.main()
