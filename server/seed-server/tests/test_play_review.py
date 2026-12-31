#!/usr/bin/env python3
"""The play API (RFC-0004) after its first review: what a stop between the world's commit and the server's record
leaves, announcements read from the committed world alone, bounded records and a start that sets an unreadable one
aside, the rate limits (a good session always passes, reads taken at once, RateLimit-* on every turn and support
answer), background threads that always end a turn, a turn's time covering its commit, streams whose events are the
record's (ids that only grow, across a restart; the current state first; the end of a session ends them), retention
that never leaves a turn without its result, support messages that end, the sign-in's floods, and the HTTP details.

    python server/seed-server/tests/test_play_review.py
"""

from __future__ import annotations

import json
import re
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import (DAY, ORIGIN, REDIRECT, EchoSupport, PlayCase, SignInTests, header)  # noqa: E402

import theseed.session.shared as shared_module  # noqa: E402
from theseed_server import play as play_module  # noqa: E402
from theseed_server.play_http import accepts  # noqa: E402
from theseed_server.settings import PlayAuth, PlaySettings, RateLimits  # noqa: E402


def files_of(base: Path) -> bytes:
    return b"".join(p.read_bytes() for p in (base / "data").rglob("*") if p.is_file())


# --------------------------------------------------------------------------- the world's commit and the server's record


class CommitRecordTests(PlayCase):
    def test_a_turn_the_world_committed_before_a_stop_is_committed_after_the_restart(self):
        """A stop after the world wrote a turn and before the server recorded it: at the next start the turn is
        committed (the world holds its commit mark), its narration read back, its quota kept; never voided."""
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        recorded = threading.Event()
        service = self.service

        def stop_before_the_record(turn, text, suggestions):     # the process ends here: the record stays running
            service._finish(turn)
            turn.rec["finished_at"] = None
            recorded.set()
        service._commit = stop_before_the_record
        turn_id = self.act(a, "#bell 我敲響銅鐘。")[3]["turn"]["id"]
        self.assertTrue(recorded.wait(10))
        mark = self.service.turn_index[turn_id].rec["commit_mark"]
        self.assertEqual(self.service.world.committed_mark(a.player_id), mark)
        on_disk = json.loads((self.base / "data" / "play" / "turns" / f"{a.player_id}.json").read_text("utf-8"))
        self.assertEqual((on_disk["turns"][0]["status"], on_disk["turns"][0]["commit_mark"]), ("running", mark))
        self.restart(rate_limits=RateLimits(enabled=True))
        turn = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
        self.assertEqual(turn["status"], "committed")
        self.assertIn("銅鐘低低地響了", turn["narration"])
        self.assertEqual(turn["state"]["state_version"], 1)
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})
        limits = a.call("GET", "/play/v1/session")[3]["session"]["limits"]
        self.assertEqual(limits["turns_remaining_today"], 199)           # the turn counts: it was played
        _, _, events = self.events(a, f"/play/v1/turns/{turn_id}/events")
        self.assertEqual(events[-1]["event"], "committed")

    def test_a_turn_stopped_before_its_commit_leaves_no_mark_the_world_holds(self):
        """A turn stopped before its commit: the world holds no mark of it, so the restart voids it."""
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        self.restart()
        turn = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "server_restarted"))
        self.assertIsNone(self.service.world.committed_mark(a.player_id))

    def test_a_failure_after_the_world_committed_leaves_the_turn_committed(self):
        """m3: the world wrote the turn, then failed (recording its memory): the turn is committed (its mark is the
        world's), never voided."""
        from theseed.session.engine import Session
        self.start()
        a = self.player("1001", "阿石")
        real = Session.commit_memory

        def broken(session, notes):
            raise RuntimeError("the memory store failed")
        Session.commit_memory = broken
        self.addCleanup(setattr, Session, "commit_memory", real)
        turn = self.play_turn(a, "#bell 敲鐘")
        Session.commit_memory = real
        self.assertEqual(turn["status"], "committed")
        self.assertIn("鐘", turn["narration"])
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})
        self.assertIn("a turn the world committed failed afterwards", self.log.getvalue())

    def test_a_record_that_cannot_be_written_at_the_commit_refuses_the_turn(self):
        """The commit mark is written before the world writes anything: when it cannot be, the turn is refused
        (voided internal) and the world is unchanged."""
        self.start()
        a = self.player("1001", "阿石")
        real = self.service.files.write_bytes

        def full(rel, payload):
            if rel.startswith("turns/") and b'"commit_mark":"' in payload:
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        self.service.files.write_bytes = full
        turn = self.play_turn(a, "#bell 敲鐘")
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "internal"))
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], set())
        self.service.files.write_bytes = real
        self.assertEqual(self.play_turn(a, "#bell 敲鐘")["status"], "committed")


# --------------------------------------------------------------------------- announcements


class AnnouncementTests(PlayCase):
    def test_a_turn_whose_save_fails_leaves_no_announcement(self):
        """The world stages a turn's layer before its save; announcements read the committed layer alone, so a
        failed save (the flag rolled back) is never announced, and the next turn's is."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        save = self.service.world.save
        real = save.write_world
        reads = []

        def fail(data):
            # a read meanwhile waits for the turn to end: it never sees the staged layer
            reader = threading.Thread(target=lambda: reads.append(b.call("GET", "/play/v1/announcements")[3]))
            reader.start()
            reader.join(0.3)
            reads.append(reader)
            raise OSError(5, "I/O error")
        save.write_world = fail
        turn = self.play_turn(a, "#bell 敲鐘")
        save.write_world = real
        reads[0].join(10)
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "internal"))
        self.assertEqual(reads[1]["items"], [])
        self.assertEqual(b.call("GET", "/play/v1/announcements")[3]["items"], [])
        self.assertEqual(self.play_turn(a, "#bell 敲鐘")["status"], "committed")
        self.assertEqual(len(b.call("GET", "/play/v1/announcements")[3]["items"]), 1)

    def test_announcements_follow_the_event_numbers_past_a_trimmed_log(self):
        """The world keeps only its newest events: announcements follow their sequence numbers, never list indexes,
        so they go on once the log is trimmed."""
        self.start()
        a = self.player("1001", "阿石")
        old = shared_module.MAX_WORLD_EVENTS
        shared_module.MAX_WORLD_EVENTS = 2
        self.addCleanup(setattr, shared_module, "MAX_WORLD_EVENTS", old)
        self.assertEqual(self.play_turn(a, "#bell 敲鐘")["status"], "committed")
        self.service.tick()                                        # the periodic work publishes
        for action in ("#look 看看", "#lit 點燈"):                    # private events push the log past its size
            self.assertEqual(self.play_turn(a, action)["status"], "committed")
            self.service.tick()
        self.assertEqual(self.play_turn(a, "#relic 找銅盤")["status"], "committed")
        self.service.tick()
        kept = self.service.world.committed_layer().events
        self.assertEqual([e["seq"] for e in kept if e["audience"] != "world"], [5, 6])    # trimmed: the private ones
        self.assertEqual([e["seq"] for e in kept if e["audience"] == "world"], [2, 7])    # and the public ones apart
        items = a.call("GET", "/play/v1/announcements?limit=50")[3]["items"]
        self.assertEqual([i["text"] for i in items], ["石燈港：「燈塔下的銅盤」有了新的進展"] * 2)

    def test_the_announcements_are_bounded(self):
        self.start()
        old = play_module.ANNOUNCEMENTS_KEPT
        play_module.ANNOUNCEMENTS_KEPT = 5
        self.addCleanup(setattr, play_module, "ANNOUNCEMENTS_KEPT", old)
        for i in range(8):
            self.service.post_notice(f"公告 {i}")
        a = self.login("1001")
        items = a.call("GET", "/play/v1/announcements?limit=50")[3]["items"]
        self.assertEqual([i["text"] for i in items], [f"公告 {i}" for i in range(3, 8)])


# --------------------------------------------------------------------------- bounded records


class RecordBoundTests(PlayCase):
    def test_a_players_turn_file_is_bounded_and_holds_each_narration_once(self):
        """A player's turn file keeps TURN_RECORDS_KEPT records and TURN_FILE_BYTES at most, the oldest finished
        going first; a narration is written once (no stored stream events)."""
        self.start()
        old = (play_module.TURN_RECORDS_KEPT, play_module.TURN_FILE_BYTES)
        play_module.TURN_RECORDS_KEPT = 4
        self.addCleanup(lambda: (setattr(play_module, "TURN_RECORDS_KEPT", old[0]),
                                 setattr(play_module, "TURN_FILE_BYTES", old[1])))
        a = self.player("1001", "阿石")
        turns = [self.play_turn(a, f"#look 看第 {i} 次") for i in range(6)]
        path = self.base / "data" / "play" / "turns" / f"{a.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        self.assertEqual([t["id"] for t in data["turns"]], [t["id"] for t in turns[2:]])
        raw = path.read_text("utf-8")
        for turn in turns[2:]:
            self.assertEqual(raw.count(json.dumps(turn["narration"], ensure_ascii=False)[1:-1]), 1)
        self.assertNotIn("events", raw)
        self.assert_error(a.call("GET", f"/play/v1/turns/{turns[0]['id']}"), 404, "turn_not_found")
        # by bytes: a file past the limit drops its oldest finished records
        play_module.TURN_RECORDS_KEPT = 300
        play_module.TURN_FILE_BYTES = len(path.read_bytes()) // 2
        self.play_turn(a, "#look 看看")
        self.assertLessEqual(len(path.read_bytes()), play_module.TURN_FILE_BYTES)
        self.assertEqual(json.loads(path.read_text("utf-8"))["turns"][-1]["action"], "#look 看看")

    def test_an_unreadable_or_oversized_player_record_is_set_aside_and_the_server_starts(self):
        """At start, a player's turn or support record that cannot be read (not JSON, or larger than one may be) is
        moved below quarantine/; the server starts, the player plays on, and the log names neither them nor a path."""
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        status, _, _, body = a.call("POST", "/play/v1/support/messages",
                                    {"client_message_id": str(uuid.uuid4()), "text": "你好"})
        self.wait_message(a, body["message"]["id"])
        self.stopper()
        play = self.base / "data" / "play"
        (play / "turns" / f"{a.player_id}.json").write_bytes(b"{not json")
        (play / "support" / f"{a.player_id}.json").write_bytes(b"{" + b" " * (5 * 1024 * 1024) + b"}")
        self.start()
        aside = sorted(p.name for p in (play / "quarantine").iterdir())
        self.assertEqual(len(aside), 2)
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
        log = self.log.getvalue()
        self.assertIn("record could not be read and was set aside", log)
        self.assertNotIn(a.player_id, log)
        self.assertNotIn(str(self.base), log)

    def test_a_players_support_file_is_bounded(self):
        self.support = EchoSupport()
        self.start()
        old = play_module.SUPPORT_RECORDS_KEPT
        play_module.SUPPORT_RECORDS_KEPT = 3
        self.addCleanup(setattr, play_module, "SUPPORT_RECORDS_KEPT", old)
        a = self.login("1001")
        for i in range(5):
            body = a.call("POST", "/play/v1/support/messages",
                          {"client_message_id": str(uuid.uuid4()), "text": f"問題 {i}"})[3]
            self.wait_message(a, body["message"]["id"])
        data = json.loads((self.base / "data" / "play" / "support" / f"{a.player_id}.json").read_text("utf-8"))
        self.assertEqual([m["text"] for m in data["messages"]], ["問題 2", "問題 3", "問題 4"])


# --------------------------------------------------------------------------- rate limits


class RateLimitReviewTests(PlayCase):
    def test_a_good_session_passes_while_its_address_is_rate_limited_auth(self):
        """With the limits on, failed credentials from one address lock out further failures from it, never a
        request whose session is good (players behind one proxy or one container gateway share an address)."""
        self.start(rate_limits=RateLimits(enabled=True, auth_failures_per_minute=3))
        a = self.login("1001")
        for _ in range(3):
            self.assert_error(self.call("GET", "/play/v1/me", cookie="__Host-seed_play=forged"), 401, "unauthenticated")
        self.assert_error(self.call("GET", "/play/v1/me", cookie="__Host-seed_play=forged"), 429, "rate_limited_auth")
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        # an IPv6 address counts by its /64
        self.assertEqual(play_module.rate_key("2001:db8:1:2:aaaa::1"), play_module.rate_key("2001:db8:1:2:bbbb::9"))
        self.assertNotEqual(play_module.rate_key("2001:db8:1:2::1"), play_module.rate_key("2001:db8:1:3::1"))
        self.assertEqual(play_module.rate_key("::ffff:10.0.0.1"), "10.0.0.1")

    def test_reads_sent_together_never_pass_the_window(self):
        """A read is taken when it arrives, under one lock: of reads sent together past the window, the extra ones
        are 429; a refused read takes nothing."""
        self.start(rate_limits=RateLimits(enabled=True, reads_per_minute=2))
        a = self.player("1001", "阿石")
        self.clock[0] += 61                                      # the sign-in's reads are past
        gate = threading.Barrier(4)
        results = []

        def read():
            gate.wait()
            results.append(a.call("GET", "/play/v1/me")[0])
        threads = [threading.Thread(target=read) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(10)
        self.assertEqual(sorted(results), [200, 200, 429, 429])
        self.clock[0] += 61
        self.assert_error(a.call("GET", "/play/v1/turns/t_nope"), 404, "turn_not_found")    # refused: takes nothing
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    def test_every_answer_of_the_turn_and_support_routes_carries_the_rate_limit_headers(self):
        """RFC §2.8: with the limits on, the turn and support routes' refusals (400, 406, 404, 409, 503) carry
        RateLimit-* too."""
        self.support = EchoSupport()
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        answers = [
            a.call("POST", "/play/v1/turns", {"action": "x"}),
            a.call("GET", "/play/v1/turns", headers={"Accept": "text/html"}),
            a.call("GET", "/play/v1/turns/t_nope"),
            a.call("DELETE", "/play/v1/turns/t_nope"),
            a.call("POST", "/play/v1/support/messages", {"text": "x"}),
            a.call("GET", "/play/v1/support/messages?after=nope"),
        ]
        for status, got, payload, _ in answers:
            with self.subTest(status=status, payload=payload[:60]):
                self.assertGreaterEqual(status, 400)
                self.assertIsNotNone(header(got, "ratelimit-limit"))
                self.assertIsNotNone(header(got, "ratelimit-remaining"))


# --------------------------------------------------------------------------- background threads


class ThreadTests(PlayCase):
    def test_a_turn_whose_thread_fails_ends_voided_and_the_zone_goes_on(self):
        """Whatever a turn's thread meets, the turn ends and leaves the pool, the queue goes on, and the log says the
        error's type alone (no player id, no path)."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        real = self.service._void_cause

        def boom(turn, result):
            raise KeyError(f"turns/{turn.player}.json")
        self.service._void_cause = boom
        turn = self.play_turn(a, "#bad 讓潮鐘響")                 # refused by the world, then the thread fails
        self.service._void_cause = real
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "internal"))
        self.assertEqual(self.service.running, set())
        self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
        log = self.log.getvalue()
        self.assertIn("a turn failed: KeyError", log)
        for secret in (a.player_id, "turns/", str(self.base)):
            self.assertNotIn(secret, log)

    def test_a_disk_that_cannot_take_the_records_never_holds_a_turn_up(self):
        """Every turn record write fails (a full disk): the zone's queue goes on (the next player's turn is played),
        and no end is told that is not on the disk (RFC-0004 §2.5: the turns stay running) until it can be written;
        the log says the type alone."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        real = self.service.files.write_bytes

        def full(rel, payload):
            if rel.startswith("turns/"):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        ids = [self.act(a, "#bell 敲鐘")[3]["turn"]["id"]]
        self.assertTrue(started.wait(10))
        ids.append(self.act(b, "#look 看看")[3]["turn"]["id"])            # queued behind it
        self.service.files.write_bytes = full                            # (a turn sent from here on is 503)
        release.set()
        deadline = time.monotonic() + 10
        while not all(self.service.turn_index[i].ended for i in ids) and time.monotonic() < deadline:
            time.sleep(0.02)
        for client, turn_id in ((a, ids[0]), (b, ids[1])):
            self.assertEqual(client.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]["status"], "running")
        self.service.files.write_bytes = real
        for client, turn_id in ((a, ids[0]), (b, ids[1])):
            done = self.wait_turn(client, turn_id)
            self.assertEqual((done["status"], done["error"]["code"]), ("voided", "internal"))   # no mark was written
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
        self.assertIn("a player's turn record could not be written: OSError", self.log.getvalue())
        self.assertNotIn(a.player_id, self.log.getvalue())


# --------------------------------------------------------------------------- a turn's time


class DeadlineTests(PlayCase):
    def test_a_commit_past_the_turns_check_time_is_refused_turn_timeout(self):
        """A turn's commit check refuses once the turn's check time passed (its last commit_reserve seconds are the
        save's): voided turn_timeout, nothing written."""
        self.start(turn_timeout_seconds=1.2)
        a = self.player("1001", "阿石")
        real = self.service._commit_check

        def late(*args):
            time.sleep(max(0.0, args[0].check_by - time.monotonic()) + 0.05)
            return real(*args)
        self.service._commit_check = late
        turn = self.play_turn(a, "#bell 敲鐘")
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "turn_timeout"))
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], set())

    def test_a_save_that_runs_past_the_deadline_ends_as_the_world_decided(self):
        """A save under way at the deadline is never voided by the timer: the world was let to write it, and the turn
        ends committed once it has."""
        self.start(turn_timeout_seconds=0.8)
        a = self.player("1001", "阿石")
        save = self.service.world.save
        real = save.write_world

        def slow(data):
            time.sleep(1.2)
            return real(data)
        save.write_world = slow
        turn = self.play_turn(a, "#bell 敲鐘")
        save.write_world = real
        self.assertEqual(turn["status"], "committed")
        self.assertIn("a turn's save ran past its time", self.log.getvalue())
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})


# --------------------------------------------------------------------------- a world that must be opened again


class WorldReopenTests(PlayCase):
    def hold_reopen(self):
        """The world's next opening waits for the returned event (so a test sees the state in between)."""
        service = self.service
        real = service._open_world
        go = threading.Event()
        self.addCleanup(go.set)

        def held(pack_lock, **how):
            go.wait(10)
            return real(pack_lock, **how)
        service._open_world = held
        return go

    def test_a_turn_whose_commit_cannot_be_judged_says_so_and_the_reopened_world_decides(self):
        """CommitUnknown (world.json cannot be read back after its write failed): the turn stays running and says
        commit_unknown, on the turn and in its stream; never committed, never voided meanwhile; new turns are 503
        server_busy; the world is closed and opened again from disk, and the turn's commit mark decides: committed
        when the file was replaced, voided internal when it was not."""
        for replaced in (True, False):
            with self.subTest(replaced=replaced):
                self.start()
                a = self.player("1001", "阿石")
                b = self.player("1002", "小滿")
                go = self.hold_reopen()
                save = self.service.world.save
                real_write = save.write_world

                def failing(data, replaced=replaced, real_write=real_write):
                    if replaced:
                        real_write(data)
                    raise OSError(5, "I/O error")
                save.write_world = failing
                save.read_world = lambda: (_ for _ in ()).throw(OSError(5, "I/O error"))
                turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
                deadline = time.monotonic() + 10
                while not self.service.turn_index[turn_id].rec.get("commit_unknown") and time.monotonic() < deadline:
                    time.sleep(0.02)
                turn = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
                self.assertEqual((turn["status"], turn["commit_unknown"]["code"]), ("running", "commit_unknown"))
                self.assertNotIn("narration", turn)
                _, _, events = self.events(a, f"/play/v1/turns/{turn_id}/events", stop_after=2)
                self.assertEqual([(e["id"], e["event"]) for e in events], [(1001, "started"), (1002, "commit_unknown")])
                self.assert_error(self.act(b, "#look 看看"), 503, "server_busy")
                self.assert_error(a.call("DELETE", f"/play/v1/turns/{turn_id}"), 409, "commit_unknown")
                go.set()
                done = self.wait_turn(a, turn_id)
                if replaced:
                    self.assertEqual(done["status"], "committed")
                    self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})
                else:
                    self.assertEqual((done["status"], done["error"]["code"]), ("voided", "internal"))
                    self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], set())
                self.assertIsNone(self.service.world_down)
                self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
                self.assertIn("the shared world was opened again", self.log.getvalue())
                self.stopper()
                import shutil
                shutil.rmtree(self.base / "data")

    def test_a_world_that_cannot_be_opened_yet_is_tried_again(self):
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        real = service._open_world
        failures = [2]

        def flaky(pack_lock, **how):
            if failures[0]:
                failures[0] -= 1
                raise OSError(5, "I/O error")
            return real(pack_lock, **how)
        service._open_world = flaky
        service._world_failed(shared_module.WorldNeedsReopen("test"))
        deadline = time.monotonic() + 10
        while service.world_down is not None and time.monotonic() < deadline:
            service._reopen_after = 0                    # the periodic work's next try, at once
            service.tick()
            time.sleep(0.05)
        self.assertIsNone(service.world_down)
        self.assertEqual(failures, [0])
        self.assertIn("the shared world could not be opened again: OSError", self.log.getvalue())
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_requests_that_change_the_world_wait_while_it_is_opened_again(self):
        self.start()
        a = self.player("1001", "阿石")
        go = self.hold_reopen()
        self.service._world_failed(shared_module.WorldNeedsReopen("test"))
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 503, "server_busy")
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)                       # reads go on
        go.set()
        deadline = time.monotonic() + 10
        while self.service.world_down is not None and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)


class PackChangeTests(PlayCase):
    def setUp(self):
        super().setUp()
        import shutil
        from test_play import PACK
        self.pack = self.base / "pack"
        shutil.copytree(PACK, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        self.accept = False

    def settings(self, **play):
        from dataclasses import replace
        return replace(super().settings(**play), root=self.pack, accept_pack_change=self.accept)

    def test_a_changed_pack_stops_the_start_until_the_operator_accepts_it(self):
        """open() is given the pack lock: a pack changed since the world was saved stops the start with the changes
        listed; started once with --accept-pack-change it opens and logs what the open did (world.notes)."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        readme = self.pack / "zones" / "zone-b" / "README.md"
        readme.write_text(readme.read_text("utf-8") + "\n補一句說明。\n", encoding="utf-8")
        with self.assertRaises(ValueError) as caught:
            self.start()
        message = str(caught.exception)
        self.assertIn("the world pack changed since the shared world was saved", message)
        self.assertIn("zone-b/README.md", message)
        self.assertIn("--accept-pack-change", message)
        self.accept = True
        self.start()
        self.assertIn("the shared world: ", self.log.getvalue())
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
        self.accept = False
        self.restart()                                    # the new lock was written: no change any more
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    def test_an_accepted_pack_without_an_established_flag_starts_and_the_log_says_what_went(self):
        self.start()
        a = self.player("1001", "阿石")
        for action in ("#lit 我點亮燈籠", "#bell 我敲鐘"):
            self.assertEqual(self.play_turn(a, action)["status"], "committed")
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertIn({"id": "lantern_lit", "zone": "zone-a"}, me["flags"])
        self.stopper()
        quest = self.pack / "zones" / "zone-a" / "quests" / "quest-lighthouse.md"
        text = quest.read_text("utf-8")
        for flag in ("harbor_bell_rung", "lantern_lit"):
            text = re.sub(rf"  {flag}:\n(?:    .*\n)+", "", text).replace(f" → `world_flag.{flag} = true`", "")
        quest.write_text(text, encoding="utf-8")
        with self.assertRaises(ValueError):
            self.start()
        self.accept = True
        self.start()
        log = self.log.getvalue()
        self.assertIn("world flag zone-a/harbor_bell_rung is no longer declared: it is dropped", log)
        self.assertIn("1 player(s) held personal flags that are no longer declared in zone-a: they are dropped", log)
        self.assertNotIn("lantern_lit", log)
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertNotIn("lantern_lit", json.dumps(me))
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
        self.accept = False
        self.restart()
        self.assertEqual(self.play_turn(a, "#relic 我翻找木箱")["status"], "committed")

    def test_the_flag_is_an_option_of_the_command_line(self):
        from theseed_server.settings import build_parser, from_args
        args = build_parser().parse_args(["--root", str(self.pack), "--data", str(self.base / "d"),
                                          "--accept-pack-change"])
        self.assertTrue(from_args(args).accept_pack_change)
        args = build_parser().parse_args(["--root", str(self.pack), "--data", str(self.base / "d")])
        self.assertFalse(from_args(args).accept_pack_change)


# --------------------------------------------------------------------------- streams


class StreamReviewTests(PlayCase):
    def test_stream_session_ends_on_logout_but_membership_loss_allows_the_turn_to_finish(self):
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        key, = service.sessions
        turn = self.play_turn(a, "#look 看看")
        def read():
            return service.wait_stream(a.player_id, key, "turn", turn["id"], 0, 0)
        events, done = read()
        self.assertTrue(done)
        self.assertEqual(events[-1]["event"], "committed")
        self.discord.members["1001"] = None
        self.clock[0] += 21600
        service.recheck_members()
        self.assertEqual(service.sessions[key]["revoked"], "not_member")
        self.assertEqual(read(), (events, True))
        service.logout(key)
        self.assertEqual(read(), ([], True))

    def test_expiry_in_credentials_wakes_streams(self):
        self.start()
        a = self.login("1001")
        service = self.service
        key, = service.sessions
        self.clock[0] += service.cfg.session_idle_seconds
        with mock.patch.object(service.lock, "notify_all", wraps=service.lock.notify_all) as wake:
            with self.assertRaises(play_module.PlayError):
                service.authenticate([a.cookie], "127.0.0.1")
            self.assertNotIn(key, service.sessions)
            wake.assert_called_once_with()

    def test_an_unrelated_notification_neither_sends_a_ping_nor_postpones_it(self):
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        key, = service.sessions
        service.message_index["m"] = (a.player_id, {"status": "pending"})
        with mock.patch.object(play_module, "time") as clock, mock.patch.object(service.lock, "wait") as wait:
            clock.monotonic.side_effect = [100, 100, 104, 115]
            wait.side_effect = [True, False]       # another player's change, then the timeout
            self.assertEqual(service.wait_stream(a.player_id, key, "message", "m", 0, 15), ([], False))
            self.assertEqual(wait.call_args_list, [mock.call(15), mock.call(11)])

    def test_a_restart_void_reaches_a_stream_resumed_with_its_last_id(self):
        """A queued turn's stream, cut; the server restarts and voids the turn: the stream resumed with its last id
        gets the voided event (its id is above every id sent before, restart or not)."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")
        self.assertTrue(started.wait(10))
        turn_id = self.act(b, "#look 看看")[3]["turn"]["id"]
        _, _, first = self.events(b, f"/play/v1/turns/{turn_id}/events", stop_after=1)
        self.assertEqual(first, [{"id": 1, "event": "queued", "data": {"position": 1}}])
        self.restart()
        _, _, rest = self.events(b, f"/play/v1/turns/{turn_id}/events", last=first[-1]["id"])
        self.assertEqual([(e["id"], e["event"], e["data"]["error"]["code"]) for e in rest],
                         [(1003, "voided", "server_restarted")])
        polled = b.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
        self.assertEqual(polled["error"], rest[0]["data"]["error"])

    def test_a_first_connection_gets_the_state_now_not_the_positions_it_had(self):
        """RFC §2.7: a stream opened without Last-Event-ID begins with the turn's current state."""
        self.start()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")
        self.assertTrue(started.wait(10))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        c_turn = self.act(c, "#look 看看")[3]["turn"]["id"]
        self.assertEqual(c.call("DELETE", f"/play/v1/turns/{b_turn}")[0], 404)       # not C's
        self.assertEqual(b.call("DELETE", f"/play/v1/turns/{b_turn}")[0], 200)       # C moves up to 1
        _, _, events = self.events(c, f"/play/v1/turns/{c_turn}/events", stop_after=1)
        self.assertEqual(events, [{"id": 1, "event": "queued", "data": {"position": 1}}])

    def test_a_stream_ends_when_its_session_does(self):
        """m2: a logout or an operator's revocation ends a stream that is open (a removal from the guild does not:
        that turn finishes and is told, RFC-0004 §2.3)."""
        self.start()
        for how, user, name in (("logout", "1001", "阿石"), ("revoke", "1002", "小滿")):
            with self.subTest(how=how):
                a = self.player(user, name)
                started, release = self.model.hold("#bell")
                self.addCleanup(release.set)
                turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
                self.assertTrue(started.wait(10))
                thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn_id}/events")
                time.sleep(0.2)
                ended = time.monotonic()
                if how == "logout":
                    self.assertEqual(a.call("POST", "/play/v1/auth/logout")[0], 204)
                else:
                    self.service.revoke_sessions(a.player_id)
                thread.join(5)
                self.assertFalse(thread.is_alive())
                self.assertLess(time.monotonic() - ended, 3)
                self.assertNotIn("committed", [e["event"] for e in box["result"][2]])
                release.set()
                self.wait_turn(self.login(a.user), turn_id)


# --------------------------------------------------------------------------- retention and support


class RetentionReviewTests(PlayCase):
    def test_a_short_action_retention_removes_the_record_whole(self):
        """An action retention under 7 days: once past it the turn record goes whole (404), never committed with no
        narration, and its stream says nothing."""
        self.start(action_retention_days=3)
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#lit 點燈")
        self.clock[0] += 4 * DAY
        a = self.login("1001")
        self.service.sweep_retention()
        self.assert_error(a.call("GET", f"/play/v1/turns/{turn['id']}"), 404, "turn_not_found")
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])

    def test_a_support_reply_that_never_comes_is_failed_and_says_why_in_the_list(self):
        """A pending message past SUPPORT_REPLY_SECONDS is failed (its reply dropped if it ever comes); a restart
        fails a pending one the same way; the list says the error either way."""
        self.support = EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.support.hold[1].set)
        self.start()
        a = self.login("1001")
        message_id = a.call("POST", "/play/v1/support/messages",
                            {"client_message_id": str(uuid.uuid4()), "text": "你在嗎"})[3]["message"]["id"]
        self.assertTrue(self.support.hold[0].wait(10))
        self.clock[0] += play_module.SUPPORT_REPLY_SECONDS
        self.service.tick()
        item = a.call("GET", "/play/v1/support/messages")[3]["items"][0]
        self.assertEqual((item["id"], item["status"], item["error"]["code"]), (message_id, "failed",
                                                                               "support_unavailable"))
        self.support.hold[1].set()
        time.sleep(0.3)
        item = a.call("GET", "/play/v1/support/messages")[3]["items"][0]
        self.assertEqual((item["status"], item["reply"]), ("failed", None))       # the late reply is dropped
        # a restart with one pending
        self.support.hold = (threading.Event(), threading.Event())
        second = a.call("POST", "/play/v1/support/messages",
                        {"client_message_id": str(uuid.uuid4()), "text": "還在嗎"})[3]["message"]["id"]
        self.assertTrue(self.support.hold[0].wait(10))
        self.stopper()
        self.support.hold[1].set()
        self.start()
        a = self.login("1001")
        item = [m for m in a.call("GET", "/play/v1/support/messages")[3]["items"] if m["id"] == second][0]
        self.assertEqual((item["status"], item["error"]["code"]), ("failed", "support_unavailable"))

    def test_one_message_waits_for_a_reply_at_a_time_and_support_has_a_ceiling(self):
        """m1: a player has one message pending at a time (409 message_in_progress); the server runs at most
        MAX_SUPPORT_RUNNING replies at once (503 server_busy)."""
        self.support = EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.support.hold[1].set)
        self.start()
        a = self.login("1001")
        first = a.call("POST", "/play/v1/support/messages",
                       {"client_message_id": str(uuid.uuid4()), "text": "一"})[3]["message"]["id"]
        error = self.assert_error(a.call("POST", "/play/v1/support/messages",
                                         {"client_message_id": str(uuid.uuid4()), "text": "二"}), 409,
                                  "message_in_progress")
        self.assertEqual(error["details"], {"message_id": first})
        old = play_module.MAX_SUPPORT_RUNNING
        play_module.MAX_SUPPORT_RUNNING = 1
        self.addCleanup(setattr, play_module, "MAX_SUPPORT_RUNNING", old)
        b = self.login("1002")
        self.assert_error(b.call("POST", "/play/v1/support/messages",
                                 {"client_message_id": str(uuid.uuid4()), "text": "三"}), 503, "server_busy")
        self.support.hold[1].set()
        self.wait_message(a, first)


# --------------------------------------------------------------------------- sign-in and membership


class SignInReviewTests(PlayCase):
    def test_a_flood_of_sign_ins_from_one_address_never_pushes_out_another_addresss(self):
        """m6: one address keeps at most MAX_PENDING_PER_ADDRESS sign-ins open; its flood pushes out its own."""
        self.start()
        mine = self.service.begin_login("198.51.100.7")
        for _ in range(play_module.MAX_PENDING_PER_ADDRESS * 5):
            self.service.begin_login("203.0.113.9")
        flooded = sum(1 for p in self.service.pending.values() if p["address"] == "203.0.113.9")
        self.assertEqual(flooded, play_module.MAX_PENDING_PER_ADDRESS)
        self.assertEqual(sum(1 for p in self.service.pending.values() if p["address"] == "198.51.100.7"), 1)
        self.assertTrue(mine[0])

    def test_codes_discord_refuses_stop_reaching_it_for_a_while(self):
        """m7: after CALLBACKS_PER_ADDRESS codes Discord refused from one address in a minute, no code from it is sent
        to Discord until the minute passed (unavailable); a sign-in that works counts for nothing."""
        self.start()
        sent = []
        real = self.discord.exchange_code

        def counted(code, verifier, redirect_uri):
            sent.append(code)
            return real(code, verifier, redirect_uri)
        self.discord.exchange_code = counted
        for i in range(play_module.CALLBACKS_PER_ADDRESS + 3):
            state, cookie = SignInTests.begin(self)
            status, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code=bad{i}&state={state}", cookie=cookie)
            self.assertEqual(header(got, "location"), "/?login_error=unavailable")
        self.assertEqual(len(sent), play_module.CALLBACKS_PER_ADDRESS)
        self.clock[0] += 61
        self.login("1001")                                   # works again; and a working one is never counted
        for i in range(play_module.CALLBACKS_PER_ADDRESS + 2):
            self.login(f"20{i:02d}")

    def test_rechecks_discord_cannot_answer_are_logged_and_end_the_sessions_after_a_while(self):
        """m4: a recheck Discord cannot answer is logged (its type) and the last answer stands, MAX_RECHECK_FAILURES
        times in a row at most; then the player's sessions end (401) and a new sign-in asks Discord again."""
        self.start()
        a = self.login("1001")
        self.discord.unavailable = True
        for i in range(play_module.MAX_RECHECK_FAILURES):
            self.clock[0] += 21600
            self.service.recheck_members()
            if i < play_module.MAX_RECHECK_FAILURES - 1:
                self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")
        self.assertIn("a membership recheck failed: DiscordUnavailable", self.log.getvalue())
        self.discord.unavailable = False
        self.assertEqual(self.login("1001").call("GET", "/play/v1/session")[0], 200)

    def test_membership_rechecks_run_off_the_periodic_thread(self):
        """m9: tick() starts the rechecks on a thread of their own: a Discord that answers slowly does not hold the
        world clock or the retention work."""
        self.start()
        self.login("1001")
        gate = threading.Event()
        self.addCleanup(gate.set)
        real = self.discord.guild_member
        self.discord.guild_member = lambda user_id: (gate.wait(10), real(user_id))[1]
        self.clock[0] += 21600
        began = time.monotonic()
        self.service.tick()
        self.assertLess(time.monotonic() - began, 2)
        gate.set()

    def test_the_access_log_names_the_client_behind_a_trusted_proxy(self):
        """m11: a /play line of the access log says the client's address (X-Forwarded-For from a trusted proxy)."""
        self.start()
        self.call("GET", "/play/v1/me", headers={"X-Forwarded-For": "198.51.100.23"})
        self.assertIn("198.51.100.23 GET /play 401", self.log.getvalue())


# --------------------------------------------------------------------------- HTTP and settings


class HttpReviewTests(PlayCase):
    def test_accept_matches_the_charset_of_the_stream(self):
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#look 看看")
        path = f"/play/v1/turns/{turn['id']}/events"
        status, _, events = self.events(a, path, accept="text/event-stream;charset=iso-8859-1;q=0, */*;q=1")
        self.assertEqual(status, 200)
        self.assertTrue(events)
        self.assertFalse(accepts('text/event-stream; charset="UTF-8"; q=0, text/event-stream', "text/event-stream"))
        self.assertFalse(accepts("application/json;charset=iso-8859-1", "application/json"))

    def test_an_accept_of_q_zero_refuses_that_type(self):
        self.assertFalse(accepts("application/json;q=0", "application/json"))
        self.assertFalse(accepts("text/event-stream; q=0, */*;q=0", "text/event-stream"))
        self.assertTrue(accepts("application/json;q=0.1", "application/json"))
        self.assertFalse(accepts("*/*, application/json;q=0", "application/json"))      # the more specific decides
        self.assertTrue(accepts("application/*;q=0.5, text/html", "application/json"))
        self.start()
        a = self.login("1001")
        self.assert_error(a.call("GET", "/play/v1/session", headers={"Accept": "application/json;q=0"}), 406,
                          "not_acceptable")

    def test_100_continue_is_sent_only_for_a_play_body_that_will_be_read(self):
        """INVARIANTS (100 Continue): a /play request refused before its body (session, CSRF, route, Accept, type,
        length) gets its answer and no 100; one whose body is wanted gets 100, then its answer."""
        import socket
        self.start()
        a = self.player("1001", "阿石")
        body = json.dumps({"client_turn_id": str(uuid.uuid4()), "action": "#look 看看"}).encode("utf-8")

        def send(extra: dict, path="/play/v1/turns", cookie=True) -> bytes:
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as sock:
                lines = [f"POST {path} HTTP/1.1", f"Host: 127.0.0.1:{self.port}", "Expect: 100-continue",
                         f"Content-Length: {len(body)}", "Content-Type: application/json"]
                if cookie:
                    lines.append(f"Cookie: __Host-seed_play={a.cookie}")
                lines += [f"{k}: {v}" for k, v in extra.items()]
                sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode("utf-8"))
                first = sock.recv(65536)
                if not first.startswith(b"HTTP/1.1 100"):
                    return first
                sock.sendall(body)
                answer = first
                deadline = time.monotonic() + 10
                while answer.count(b"HTTP/1.1 ") < 2 or not answer.endswith(b"}") and time.monotonic() < deadline:
                    chunk = sock.recv(65536)
                    if not chunk:
                        break
                    answer += chunk
                return answer
        good = {"Origin": ORIGIN, "X-Seed-CSRF": a.csrf}
        for name, extra, kw in (("no session", good, {"cookie": False}), ("no csrf", {"Origin": ORIGIN}, {}),
                                ("no route", good, {"path": "/play/v1/nowhere"}),
                                ("accept", dict(good, Accept="text/html"), {})):
            with self.subTest(name):
                answer = send(extra, **kw)
                self.assertFalse(answer.startswith(b"HTTP/1.1 100"), answer[:40])
                self.assertRegex(answer[:12].decode(), r"HTTP/1.1 4\d\d")
        answer = send(good)
        self.assertTrue(answer.startswith(b"HTTP/1.1 100"))
        self.assertIn(b"HTTP/1.1 202", answer)

    def test_head_is_405_without_a_body(self):
        self.start()
        a = self.login("1001")
        status, got, payload, _ = a.call("HEAD", "/play/v1/me")
        self.assertEqual((status, payload), (405, b""))
        self.assertEqual(header(got, "allow"), "GET, POST, PUT, DELETE")         # the same for whatever path

    def test_a_redirect_uri_without_a_host_is_refused(self):
        for uri in ("https://", "https:///callback", "https://:443/x", "https://host:notaport/x"):
            with self.subTest(uri=uri), self.assertRaises(ValueError):
                PlaySettings(enabled=True, auth=PlayAuth("1", "2", uri, "/")).check()
        PlaySettings(enabled=True, auth=PlayAuth("1", "2", REDIRECT, "/")).check()

    def test_a_second_server_on_one_data_directory_is_refused(self):
        self.start()
        with self.assertRaises(ValueError) as caught:
            self.start()
        self.assertIn("another server already serves this data directory", str(caught.exception))

    def test_the_compose_file_passes_the_secrets_from_the_host(self):
        """The review's MAJOR: compose hands the model key and the Discord secrets from the host's environment to the
        container (names alone, no value); a secrets file below <data>/secrets/ works as well."""
        compose = (Path(__file__).resolve().parents[2] / "compose.yaml").read_text("utf-8")
        for name in ("SEED_LLM_API_KEY", "SEED_DISCORD_CLIENT_SECRET", "SEED_DISCORD_BOT_TOKEN"):
            self.assertIn(f"      - {name}\n", compose)
        self.assertNotIn("SEED_LLM_API_KEY=", compose)


if __name__ == "__main__":
    unittest.main()
