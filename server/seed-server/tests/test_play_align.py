#!/usr/bin/env python3
"""The play API against RFC-0004 as merged: what a start refuses (§2.13), the logout of a session revoked with its
player's membership (§2.3), a cancellation without a character (§2.9), the player state kept with a turn's commit mark
(§2.5), records set aside only once the rollback check passed (§2.5), a turn's end written before it is told (§2.5,
§2.7), a turn let commit voided by the disk alone (§2.5), a support reply given as it is (§2.11), what
a cancellation is told (§2.9), a new turn that cannot be written (§2.5), and a record the system cannot read at a start.

    python server/seed-server/tests/test_play_align.py
"""

from __future__ import annotations

import json
import re
import os
import shutil
import sys
import threading
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import ORIGIN, PlayCase, all_headers, header  # noqa: E402

from theseed_server.play import SESSION_TOUCH_SECONDS  # noqa: E402
from theseed_server.settings import PlaySettings, RateLimits  # noqa: E402


def wait_for(condition, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


class AlignCase(PlayCase):
    def turns_file(self, client) -> Path:
        return self.base / "data" / "play" / "turns" / f"{client.player_id}.json"

    def turn(self, client, turn_id: str) -> dict:
        status, _, _, body = client.call("GET", f"/play/v1/turns/{turn_id}")
        self.assertEqual(status, 200, body)
        return body["turn"]


# --------------------------------------------------------------------------- what a start refuses (§2.13)


class StartChecks(PlayCase):
    def test_play_needs_an_allowed_origin_and_connections_past_its_streams(self):
        good = self.settings()
        for change, named in (({"allowed_origins": ()}, "allowed_origins"),
                              ({"max_connections": 32}, "play.max_streams"),             # as many as the streams
                              ({"max_connections": 31}, "play.max_streams"),
                              ({"play": replace(good.play, zone_queue_max=1000)}, "play.zone_queue_max")):
            with self.subTest(named):
                with self.assertRaises(ValueError) as caught:
                    replace(good, **change).check()
                self.assertIn(named, str(caught.exception))
        self.assertEqual(replace(good, max_connections=33).check().max_connections, 33)

    def test_a_server_without_play_needs_neither(self):
        off = replace(self.settings(), play=PlaySettings(), allowed_origins=(), max_connections=8)
        self.assertIs(off.check(), off)


# --------------------------------------------------------------------------- a revoked session signs out (§2.3)


class LogoutCase(PlayCase):
    LOGOUT = "/play/v1/auth/logout"

    def revoked(self):
        self.start()
        a = self.player("1001", "阿石")
        self.discord.members["1001"] = None
        self.clock[0] += 21600
        self.service.recheck_members()
        self.assert_error(a.call("GET", "/play/v1/session"), 403, "not_member")       # so there is no csrf to send
        return a


class RevokedLogout(LogoutCase):
    def test_the_origin_alone_signs_a_revoked_session_out(self):
        a = self.revoked()
        status, got, payload, _ = a.call("POST", self.LOGOUT, csrf=False)
        self.assertEqual((status, payload), (204, b""))
        cookies = [c for c in all_headers(got, "set-cookie") if c.startswith("__Host-seed_play=")]
        self.assertEqual(len(cookies), 1)
        self.assertTrue(cookies[0].startswith("__Host-seed_play=; Max-Age=0; Path=/; Secure; HttpOnly"), cookies)
        self.assertEqual(self.service.sessions, {})                      # the revoked record went with it
        kept = json.loads((self.base / "data" / "play" / "sessions.json").read_text("utf-8"))
        self.assertEqual(kept, {"sessions": {}})
        for method, path in (("GET", "/play/v1/me"), ("POST", self.LOGOUT)):       # the same cookie again
            self.assert_error(a.call(method, path, csrf=False), 401, "unauthenticated")

    def test_without_an_allowed_origin_it_is_refused_and_kept(self):
        a = self.revoked()
        self.assert_error(a.call("POST", self.LOGOUT, origin=False, csrf=False), 403, "csrf_failed")
        status, _, payload, body = a.call("POST", self.LOGOUT, csrf=False, headers={"Origin": "https://evil.test"})
        self.assertEqual((status, body), (403, None), payload)           # refused before the credentials, as ever
        self.assertEqual(len(self.service.sessions), 1)
        self.assert_error(a.call("GET", "/play/v1/me"), 403, "not_member")

    def test_only_that_path_and_method_pass_the_membership(self):
        a = self.revoked()
        for method, path in (("GET", self.LOGOUT), ("DELETE", self.LOGOUT), ("POST", self.LOGOUT + "/"),
                             ("POST", "/play/v1/turns"), ("GET", "/play/v1/nowhere")):
            with self.subTest(f"{method} {path}"):
                self.assert_error(a.call(method, path), 403, "not_member")

    def test_a_members_logout_still_needs_the_token(self):
        self.start()
        a = self.login("1001")
        self.assert_error(a.call("POST", self.LOGOUT, csrf=False), 403, "csrf_failed")
        self.assertEqual(a.call("POST", self.LOGOUT)[0], 204)
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")


# --------------------------------------------------------------------------- no character (§2.9)


class NoCharacter(PlayCase):
    def test_every_write_that_needs_a_character_is_409_no_character(self):
        self.start()
        a = self.login("1001")
        b = self.player("1002", "小滿")
        theirs = self.play_turn(b, "#look 看看")["id"]
        for method, path, body in (("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看看"}),
                                   ("DELETE", "/play/v1/turns/t_nowhere", None),
                                   ("DELETE", f"/play/v1/turns/{theirs}", None),
                                   ("POST", "/play/v1/travel", {"zone_id": "zone-b"})):
            with self.subTest(f"{method} {path}"):
                self.assert_error(a.call(method, path, body), 409, "no_character")
        self.assert_error(a.call("DELETE", "/play/v1/turns/t_nowhere", csrf=False), 403, "csrf_failed")  # judged first
        self.assert_error(b.call("DELETE", "/play/v1/turns/t_nowhere"), 404, "turn_not_found")



# --------------------------------------------------------------------------- the state kept with the mark (§2.5)


class CommitState(AlignCase):
    def as_let_commit(self) -> list[dict]:
        """The record of each turn as its commit check wrote it (running, the mark in it), the newest last."""
        out = []
        real = self.service.files.write_bytes

        def seen(rel, payload):
            if rel.startswith("turns/"):
                last = json.loads(payload)["turns"][-1]
                if last["status"] == "running" and last["commit_mark"] and not last.get("commit_unknown"):
                    out.append(last)
            return real(rel, payload)
        self.service.files.write_bytes = seen
        return out

    def played_then_moved(self):
        """A's turn in zone-a (a flag of theirs), then a travel to zone-b: (A, the turn, its record at the check)."""
        self.start()
        a = self.player("1001", "阿石")
        kept = self.as_let_commit()
        turn = self.play_turn(a, "#lit 點燈")
        self.assertEqual(len(kept), 1)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.stopper()
        return a, turn, kept[0]

    def put_back(self, client, rec: dict) -> None:
        path = self.turns_file(client)
        data = json.loads(path.read_text("utf-8"))
        data["turns"][-1] = rec
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")

    def test_the_check_keeps_the_state_the_turn_then_says_and_me_agrees(self):
        self.start()
        a = self.player("1001", "阿石")
        kept = self.as_let_commit()
        for action in ("#bell 敲鐘", "#lit 點燈", "#look 看看"):
            turn = self.play_turn(a, action)
            me = a.call("GET", "/play/v1/me")[3]["me"]
            self.assertEqual(turn["state"], kept[-1]["commit_state"])
            self.assertEqual(turn["state"], {k: me[k] for k in ("state_version", "location", "quests", "flags")})
        self.assertEqual([r["commit_state"]["state_version"] for r in kept], [1, 2, 3])
        stored = json.loads(self.turns_file(a).read_text("utf-8"))["turns"]
        self.assertEqual([r["commit_state"] for r in stored], [None] * 3)       # `state` says it from the end on

    def test_a_turn_corrected_after_a_travel_says_the_state_of_its_commit(self):
        """RFC-0004 §5: taken for voided `internal`, then the player travels; the world holds its mark at the start:
        corrected to committed, with the zone and the version of before the travel."""
        a, turn, rec = self.played_then_moved()
        self.put_back(a, dict(rec, status="voided", finished_at=rec["created_at"],
                              error={"code": "internal", "message": "x"}))
        self.start()
        again = self.turn(a, turn["id"])
        self.assertEqual((again["status"], again["corrected"]["code"]), ("committed", "corrected"))
        self.assertEqual(again["state"], turn["state"])
        self.assertEqual((again["state"]["location"]["zone"], again["state"]["state_version"]), ("zone-a", 1))
        self.assertEqual(again["state"]["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual((me["location"]["zone"], me["state_version"]), ("zone-b", 2))

    def test_a_turn_recovered_at_the_start_says_the_state_of_its_commit(self):
        a, turn, rec = self.played_then_moved()
        self.put_back(a, rec)
        self.start()
        again = self.turn(a, turn["id"])
        self.assertEqual((again["status"], again["state"]), ("committed", turn["state"]))

    def test_a_record_of_before_the_state_was_kept_falls_back_to_the_player_layer(self):
        """A record an earlier server wrote has a mark and no state (no key at all): the player layer as it is now."""
        a, turn, rec = self.played_then_moved()
        rec = {k: v for k, v in rec.items() if k != "commit_state"}
        for status in ("running", "voided"):
            with self.subTest(status):
                self.put_back(a, dict(rec, status=status, error=None))
                self.start()
                again = self.turn(a, turn["id"])
                me = a.call("GET", "/play/v1/me")[3]["me"]
                self.assertEqual(again["status"], "committed")
                self.assertEqual(again["state"], {k: me[k] for k in ("state_version", "location", "quests", "flags")})
                self.assertEqual(again["state"]["location"]["zone"], "zone-b")
                self.stopper()



# --------------------------------------------------------------------------- set aside after the rollback check (§2.5)


class SetAsideAfterTheCheck(AlignCase):
    def quarantined(self) -> list[str]:
        place = self.base / "data" / "play" / "quarantine"
        return sorted(p.name for p in place.iterdir()) if place.is_dir() else []

    def test_a_start_refused_for_a_rollback_moves_no_unreadable_record(self):
        """RFC-0004 §5: A's turn record is damaged and B's shows the world save was put back alone: refused, saying B's
        file, A's file where it was. With the right world save the same start sets it aside."""
        from theseed_server.play_store import StoreError
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(a, "#look 看看")
        self.stopper()
        world = self.base / "data" / "play" / "world" / "world.json"
        older = world.read_bytes()
        self.start()
        self.play_turn(b, "#look 看看")
        self.stopper()
        newer = world.read_bytes()
        self.turns_file(a).write_bytes(b"{not json")
        support = self.base / "data" / "play" / "support" / f"{a.player_id}.json"
        support.parent.mkdir(exist_ok=True)
        support.write_bytes(b"[]")
        world.write_bytes(older)
        data = self.base / "data"
        before = {p: p.read_bytes() for p in data.rglob("*") if p.is_file()}
        with self.assertRaises(StoreError) as caught:
            self.start()
        place = sorted(p.name for p in self.turns_file(b).parent.iterdir()).index(f"{b.player_id}.json") + 1
        self.assertIn(f"(file {place} of 2, by name, in <data>/play/turns)", str(caught.exception))
        for client in (a, b):
            self.assertNotIn(client.player_id, str(caught.exception) + self.log.getvalue())
        self.assertEqual({p: p.read_bytes() for p in data.rglob("*") if p.is_file()}, before)
        self.assertEqual(self.quarantined(), [])
        self.assertNotIn("set aside", self.log.getvalue())
        world.write_bytes(newer)
        self.start()
        names = self.quarantined()
        self.assertEqual(sorted(n.split(".")[-2] for n in names), ["support", "turns"])
        self.assertTrue(all(n.startswith(a.player_id + ".json.") for n in names), names)
        self.assertFalse(self.turns_file(a).exists())

    def test_a_player_the_world_holds_a_mark_of_is_logged_and_counted_as_unchecked(self):
        """A committed a turn, B never did, C's support record: three damaged records, one player unchecked."""
        self.start()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        old = self.play_turn(a, "#look 看看")
        self.play_turn(c, "#look 看看")
        self.stopper()
        play = self.base / "data" / "play"
        (play / "support").mkdir(exist_ok=True)
        # whose a copy is comes from its name: A's file says it is B's
        self.turns_file(a).write_text(json.dumps({"seq": 1, "turns": [{"player_id": b.player_id}]}), "utf-8")
        self.turns_file(b).write_bytes(b"{")
        (play / "support" / f"{c.player_id}.json").write_bytes(b"{")
        self.start()
        lines = [line for line in self.log.getvalue().splitlines() if "set aside" in line]
        self.assertEqual(sorted(line.split("record", 1)[0].split()[-1] + line.rsplit(":", 1)[1] for line in lines),
                         ["support set_aside (StoreError)", "turns set_aside (StoreError)",
                          "turns unchecked (StoreError)"])
        self.assertIn("1 player(s) not checked against the world save at this start", self.log.getvalue())
        for client in (a, b, c):
            self.assertNotIn(client.player_id, self.log.getvalue())
        self.assertEqual([sum(n.startswith(x.player_id) for n in self.quarantined()) for x in (a, b, c)], [1, 1, 1])
        self.assert_error(a.call("GET", f"/play/v1/turns/{old['id']}"), 404, "turn_not_found")
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
        self.restart()                                              # read again: nothing is left to set aside
        self.assertNotIn("not checked", self.log.getvalue())
        self.assertEqual(len(self.quarantined()), 3)



# --------------------------------------------------------------------------- an end is written, then told (§2.5, §2.7)


class EndsRefused(AlignCase):
    def refuse_ends(self, *clients):
        """No write of these players' turn files that holds a final record goes through until the returned call."""
        files = self.service.files
        real, refused = files.write_bytes, {f"turns/{c.player_id}.json" for c in clients}

        def full(rel, payload):
            if rel in refused and json.loads(payload)["turns"][-1]["status"] in ("committed", "voided"):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        files.write_bytes = full
        return refused.clear

    def on_disk(self, client) -> dict:
        return json.loads(self.turns_file(client).read_text("utf-8"))["turns"][-1]


class WrittenBeforeTold(EndsRefused):
    def test_a_commit_that_cannot_be_recorded_is_told_by_nobody_until_it_is(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#long 走一圈")[3]["turn"]["id"]
        path = f"/play/v1/turns/{turn_id}/events"
        thread, box = self.stream_in_background(a, path)
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        self.assertIsNotNone(self.service.world.committed_mark(a.player_id))       # the world holds it
        self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")    # the zone's queue goes on
        turn = self.turn(a, turn_id)
        self.assertEqual(turn["status"], "running")
        self.assertFalse({"narration", "state", "suggestions", "finished_at", "commit_unknown"} & set(turn), turn)
        self.assertEqual(self.on_disk(a)["status"], "running")
        self.assertEqual([e["event"] for e in self.events(a, path, stop_after=1)[2]], ["started"])
        self.assertTrue(thread.is_alive())
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["active_turn"], turn_id)
        self.assertEqual(self.assert_error(self.act(a, "#look 看看"), 409, "turn_in_progress")["details"],
                         {"turn_id": turn_id})
        self.assert_error(a.call("DELETE", f"/play/v1/turns/{turn_id}"), 409, "turn_already_committed")
        works()
        done = self.wait_turn(a, turn_id)                          # tried again without a tick or a request
        self.assertEqual(done["status"], "committed")
        thread.join(10)
        events = box["result"][2]
        self.assertEqual((events[0]["event"], events[-1]["event"]), ("started", "committed"))
        self.assertEqual("".join(e["data"]["text"] for e in events[1:-1]), done["narration"])
        self.assertEqual(self.log.getvalue().count("a player's turn record could not be written: OSError"), 1)
        self.assertEqual(self.service.unwritten, set())
        self.restart()
        self.assertEqual(self.turn(a, turn_id), done)               # what was told is what the restart finds

    def test_a_stop_before_it_could_be_recorded_ends_as_the_world_holds_it(self):
        self.start()
        a = self.player("1001", "阿石")
        self.refuse_ends(a)
        turn_id = self.act(a, "#lit 點燈")[3]["turn"]["id"]
        thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn_id}/events")
        turn = self.service.turn_index[turn_id]
        self.assertTrue(wait_for(lambda: turn.ended))
        decided = dict(turn.ending)
        self.restart()
        thread.join(10)
        self.assertEqual([e["event"] for e in box["result"][2]], ["started"])
        done = self.turn(a, turn_id)
        self.assertEqual((done["status"], done["narration"], done["state"]),
                         ("committed", decided["narration"], decided["state"]))
        self.assertNotIn("corrected", done)                         # nobody was told anything else

    def test_a_stop_writes_the_end_when_the_disk_takes_it_again(self):
        self.start()
        a = self.player("1001", "阿石")
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#lit 點燈")[3]["turn"]["id"]
        turn = self.service.turn_index[turn_id]
        self.assertTrue(wait_for(lambda: turn.ended and self.service._end_timer is not None))      # (the timer comes last)
        self.service._end_timer.cancel()
        works()
        self.restart()
        self.assertEqual(self.turn(a, turn_id)["suggestions"], ["往前走", "回頭"])    # the whole of it, not recovered

    def test_a_queued_turn_whose_cancellation_cannot_be_recorded_leaves_the_queue(self):
        from theseed_server.settings import RateLimits
        self.start(rate_limits=RateLimits(enabled=True))
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")
        self.assertTrue(started.wait(10))
        turn_id = self.act(b, "#look 看看")[3]["turn"]["id"]
        c_turn = self.act(c, "#look 看看")[3]["turn"]
        self.assertEqual(c_turn["position"], 2)
        works = self.refuse_ends(b)
        status, _, _, body = b.call("DELETE", f"/play/v1/turns/{turn_id}")
        self.assertEqual((status, body["turn"]["status"]), (202, "running"))
        self.assertEqual(self.turn(c, c_turn["id"])["position"], 1)
        remaining = lambda: b.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]  # noqa: E731
        self.assertEqual(remaining(), 199)                          # given back with the end, not before
        works()
        done = self.wait_turn(b, turn_id)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "cancelled"))
        self.assertEqual(remaining(), 200)
        self.assertEqual([e["event"] for e in self.events(b, f"/play/v1/turns/{turn_id}/events")[2]], ["voided"])
        release.set()
        self.assertEqual(self.wait_turn(c, c_turn["id"])["status"], "committed")

    def test_a_turn_timed_out_whose_end_cannot_be_recorded_never_commits(self):
        """Decided voided and not told yet: the turn's thread, answered by the model at last, is refused."""
        self.start(turn_timeout_seconds=0.6)
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        turn = self.service.turn_index[turn_id]
        self.assertTrue(wait_for(lambda: turn.ended))
        release.set()
        self.assertIsNotNone(self.service._commit_check(turn, "0" * 32, self.service.world.players[a.player_id]))
        works()
        done = self.wait_turn(a, turn_id)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "turn_timeout"))
        self.assertIsNone(self.service.world.committed_mark(a.player_id))

    def test_a_deletion_waiting_for_the_turn_goes_on_once_its_end_is_recorded(self):
        """The periodic work itself may run the deletion, so the next try is not its doing."""
        self.start()
        a = self.player("1001", "阿石")
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        box = {}
        deletion = threading.Thread(target=lambda: box.update(self.service.delete_actions(a.player_id)), daemon=True)
        deletion.start()
        time.sleep(0.2)
        self.assertTrue(deletion.is_alive())
        works()
        deletion.join(10)
        self.assertEqual(box.get("turns"), 1)
        self.assertEqual(json.loads(self.turns_file(a).read_text("utf-8"))["turns"], [])

    def test_a_correction_that_cannot_be_recorded_stays_voided_until_it_is(self):
        """A record voided although the world holds its mark, corrected at a start whose disk refuses the write."""
        self.start()
        a = self.player("1001", "阿石")
        turn_id = self.play_turn(a, "#lit 點燈")["id"]
        self.stopper()
        path = self.turns_file(a)
        data = json.loads(path.read_text("utf-8"))
        data["turns"][-1].update(status="voided", narration=None, state=None, error={"code": "internal", "message": "x"})
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        from theseed_server.play_store import Files
        real, broken = Files.write_bytes, [True]

        def full(files, rel, payload):
            if broken and rel.startswith("turns/"):
                raise OSError(28, "No space left on device")
            return real(files, rel, payload)
        Files.write_bytes = full
        self.addCleanup(setattr, Files, "write_bytes", real)
        self.start()
        self.assertEqual(self.turn(a, turn_id)["status"], "voided")
        broken.clear()
        self.assertTrue(wait_for(lambda: self.turn(a, turn_id)["status"] == "committed"))
        self.assertEqual(self.turn(a, turn_id)["corrected"]["code"], "corrected")

    def test_a_write_that_fails_drops_no_older_record(self):
        from unittest import mock
        from theseed_server import play as play_module
        self.start()
        a = self.player("1001", "阿石")
        first = self.play_turn(a, "#look 看看")["id"]
        self.play_turn(a, "#lit 點燈")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        with mock.patch.object(play_module, "TURN_RECORDS_KEPT", 2):
            real = self.service.files.write_bytes
            self.service.files.write_bytes = None                    # every write fails from here on
            release.set()
            self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
            self.assertEqual(self.turn(a, first)["status"], "committed")
            self.service.files.write_bytes = real
            self.wait_turn(a, turn_id)
            self.assert_error(a.call("GET", f"/play/v1/turns/{first}"), 404, "turn_not_found")



# --------------------------------------------------------------------------- a marked turn is voided by the disk (§2.5)


class VoidedByTheDisk(AlignCase):
    """RFC-0004 §2.5: a turn whose record holds a commit mark is voided only once world.json was read and does not hold
    the mark, always as `internal`; while it cannot be read the turn is `commit_unknown`. Each error path past the
    commit check, by where it fails."""

    def started(self, **play):
        self.start(**play)
        self.player_a = self.player("1001", "阿石")
        self.save = self.service.world.save
        self.world_file = self.base / "data" / "play" / "world" / "world.json"
        return self.player_a

    def failing(self, name: str, *, first=False, error=None, wait=None):
        """`save.<name>` fails once, before it writes (or after, with `first`)."""
        real = getattr(self.save, name)

        def fails(data):
            setattr(self.save, name, real)
            if wait is not None:
                wait()
            if first:
                real(data)
            raise error or OSError(5, "I/O error")
        setattr(self.save, name, fails)

    def unreadable(self, times: int):
        """world.json cannot be read the next `times` times (the world reads it back 3 times itself)."""
        real, left = self.save.read_world, [times]

        def read():
            if left[0]:
                left[0] -= 1
                raise OSError(5, "I/O error")
            return real()
        self.save.read_world = read
        return left

    def holds(self, client, turn_id: str) -> bool:
        mark = self.service.turn_index[turn_id].rec["commit_mark"]
        self.assertIsInstance(mark, str)
        return json.loads(self.world_file.read_text("utf-8"))["commits"].get(client.player_id) == mark

    def assert_voided_internal(self, client, turn_id: str):
        done = self.wait_turn(client, turn_id)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "internal"))
        self.assertFalse(self.holds(client, turn_id))
        self.assertEqual(self.play_turn(client, "#look 看看")["status"], "committed")

    def test_the_player_file_or_the_world_file_not_written(self):
        for name in ("write_player", "write_world"):
            with self.subTest(name):
                a = self.started()
                self.failing(name)
                self.assert_voided_internal(a, self.act(a, "#bell 敲鐘")[3]["turn"]["id"])
                self.assertIsNone(self.service.world_down)
                self.stopper()
                shutil.rmtree(self.base / "data")

    def test_the_log_says_what_a_turn_whose_save_failed_was_written_again_for(self):
        a = self.started()
        real, asked = self.model.chat_json, []

        def once_none(messages, schema, name, temperature=None):
            asked.append(name)
            if name != "turn_plan" and asked.count(name) == 1:
                raise ValueError("no JSON")
            return real(messages, schema, name, temperature)
        self.model.chat_json = once_none
        self.failing("write_world")
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, turn_id)["error"]["code"], "internal")
        self.assertRegex(self.log.getvalue(), rf"a turn was voided: internal \(internal, turn {turn_id}, .*, after format\w*\)")
        self.assertEqual(self.service.turn_index[turn_id].rec["void_reason"], "internal")         # (no check refused it)

    def test_the_world_file_written_before_its_write_failed(self):
        a = self.started()
        self.failing("write_world", first=True)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "committed")
        self.assertTrue(self.holds(a, turn_id))

    def test_a_save_that_fails_past_the_check_time_is_internal_not_a_timeout(self):
        a = self.started(turn_timeout_seconds=1.2)
        turns = self.service.turn_index
        self.failing("write_world", wait=lambda: time.sleep(
            max(0.0, next(iter(turns.values())).check_by - time.monotonic()) + 0.05))
        self.assert_voided_internal(a, self.act(a, "#bell 敲鐘")[3]["turn"]["id"])

    def test_a_save_that_fails_past_the_turns_time_is_internal(self):
        a = self.started(turn_timeout_seconds=0.6)
        turns = self.service.turn_index
        self.failing("write_world", wait=lambda: wait_for(lambda: next(iter(turns.values())).overdue))
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.turn(a, turn_id).get("commit_unknown")
                                 or self.turn(a, turn_id)["status"] == "voided"))
        self.assert_voided_internal(a, turn_id)

    def test_a_save_that_fails_while_the_server_stops_is_internal_not_server_restarted(self):
        a = self.started()
        service = self.service
        self.failing("write_world", wait=lambda: wait_for(lambda: service.closing))
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        turn = service.turn_index[turn_id]
        self.assertTrue(wait_for(lambda: turn.committing))
        self.stopper()
        self.assertEqual((turn.status, turn.rec["error"]["code"]), ("voided", "internal"))
        self.start()
        self.assertEqual(self.turn(a, turn_id)["error"]["code"], "internal")

    def test_an_error_between_the_check_and_the_save(self):
        """Nothing of the turn was written: the disk says so."""
        a = self.started()

        def broken(*args):
            raise RuntimeError("before any write")
        self.service.world._player_after = broken                    # after the check, under the world lock
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        del self.service.world._player_after
        self.assert_voided_internal(a, turn_id)
        self.assertIn("a turn failed: RuntimeError", self.log.getvalue())

    def test_an_error_after_the_world_committed_it(self):
        a = self.started()
        world, real = self.service.world, self.service.world.act

        def failing(*args, **kw):
            real(*args, **kw)
            raise RuntimeError("after the commit")
        world.act = failing
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "committed")
        self.assertTrue(self.holds(a, turn_id))

    def test_the_world_not_answering_is_no_reason_to_void(self):
        """The turn is committed, then its play raises and the world cannot be asked for its mark: world.json holds
        it, so the world is opened again and the turn is committed; it was voided `internal`, to be corrected only
        at the next start."""
        a = self.started()
        world, real = self.service.world, self.service.world.act

        def failing(*args, **kw):
            real(*args, **kw)
            world.committed_mark = lambda pid: (_ for _ in ()).throw(RuntimeError("no answer"))
            raise RuntimeError("after the commit")
        world.act = failing
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        done = self.wait_turn(a, turn_id)
        self.assertEqual(done["status"], "committed")
        self.assertNotIn("corrected", done)
        self.assertTrue(self.holds(a, turn_id))
        self.assertIsNot(self.service.world, world)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_failed_save_whose_disk_then_cannot_be_read_stays_unknown_until_the_reopen(self):
        """The world read back that nothing was written; the disk goes before the server reads it: not voided, the
        other zone's turn in progress is refused (`internal`), and the reopened world decides."""
        a = self.started()
        b = self.player("1002", "小滿", zone="zone-b")
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        go, opened = threading.Event(), self.service._open_world
        self.addCleanup(go.set)

        def held(*args, **kw):
            go.wait(10)
            return opened(*args, **kw)
        self.service._open_world = held
        self.failing("write_player")                                # the world itself reads nothing back then
        self.unreadable(1000)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.turn(a, turn_id).get("commit_unknown")))
        self.assertEqual(self.turn(a, turn_id)["status"], "running")
        self.assert_error(a.call("DELETE", f"/play/v1/turns/{turn_id}"), 409, "commit_unknown")
        self.assertEqual(self.wait_turn(b, b_turn)["error"]["code"], "internal")     # ended at once, not at its answer
        release.set()
        self.assert_error(b.call("POST", "/play/v1/travel", {"zone_id": "zone-a"}), 503, "server_busy")
        go.set()
        self.assert_voided_internal(a, turn_id)
        self.assertIsNone(self.service.world_down)

    def test_a_disk_read_that_fails_for_a_moment_is_read_again(self):
        a = self.started()
        self.failing("write_player")
        left = self.unreadable(2)
        self.assert_voided_internal(a, self.act(a, "#bell 敲鐘")[3]["turn"]["id"])
        self.assertEqual(left, [0])
        self.assertIsNone(self.service.world_down)
        self.assertNotIn("must be opened again", self.log.getvalue())

    def test_a_turn_the_world_answers_committed_after_it_was_told_voided_is_corrected(self):
        a = self.started()
        world, real = self.service.world, self.service.world.act

        def act(*args, **kw):
            result = real(*args, **kw)
            with self.service.lock:                                 # whatever voided it (nothing does)
                self.service._void(next(iter(self.service.turn_index.values())), "internal")
            return result
        world.act = act
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.turn(a, turn_id)["status"] == "committed"))
        self.assertEqual(self.turn(a, turn_id)["corrected"]["code"], "corrected")
        self.assertEqual([e["event"] for e in self.events(a, f"/play/v1/turns/{turn_id}/events", last=1003)[2]][0],
                         "corrected")

    def test_a_mark_whose_write_failed_is_no_mark(self):
        """The commit check could not write the record: refused before the world wrote, the mark and state dropped."""
        a = self.started()
        real = self.service.files.write_bytes

        def full(rel, payload):
            if rel.startswith("turns/") and b'"commit_mark":"' in payload:
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        self.service.files.write_bytes = full
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, turn_id)["error"]["code"], "internal")
        rec = self.service.turn_index[turn_id].rec
        self.assertEqual((rec["commit_mark"], rec["commit_state"]), (None, None))



# --------------------------------------------------------------------------- a support reply is given as it is (§2.11)


class ReplyAsItIs(AlignCase):
    """Support is told of no other player, so a name in its reply was asked or is a word: neither hidden nor failed for."""

    def start_with(self, *parts, gate=None):
        from theseed_server.play import Support

        class Says(Support):
            said = list(parts)

            def answer(self, identity, text, context):
                for part in self.said:                     # segments, one at a time
                    if gate is not None:
                        gate[0].set()
                        gate[1].wait(10)
                    yield part
        self.support = Says()
        self.start()
        a = self.player("1001", "阿石")
        for user, name in (("1002", "Ann"), ("1003", "20"), ("1004", "小滿")):
            self.player(user, name)
        return a

    def ask(self, client) -> str:
        status, _, _, body = client.call("POST", "/play/v1/support/messages",
                                         {"client_message_id": str(uuid.uuid4()), "text": "請問"})
        self.assertEqual(status, 202, body)
        return body["message"]["id"]

    def test_a_reply_with_other_players_names_is_given_whole(self):
        said = "Annual 活動還有 20 分鐘，2026 年的 Ann、小滿與阿石都在。"
        a = self.start_with(said)
        item = self.wait_message(a, self.ask(a))
        self.assertEqual((item["status"], item["reply"], item["error"]), ("answered", said, None))
        for name in ("Ann", "小滿", "1002"):
            self.assertNotRegex(self.log.getvalue(), rf"(?<![0-9A-Za-z_]){re.escape(name)}(?![0-9A-Za-z_])")     # (not in a port or a request id)

    def test_the_stream_sends_the_whole_reply_and_it_is_cut_at_its_length(self):
        from theseed_server.play import SEGMENT_CHARS, SUPPORT_REPLY_MAX
        gate = (threading.Event(), threading.Event())
        self.addCleanup(gate[1].set)
        a = self.start_with("昨天 A", "n", "n 和小", "滿聊過。", gate=gate)
        mid = self.ask(a)
        self.assertTrue(gate[0].wait(10))
        got = []
        thread, box = self.stream_in_background(a, f"/play/v1/support/messages/{mid}/events", on_event=got.append)
        time.sleep(0.3)
        self.assertEqual(got, [])                                 # nothing before support is done
        gate[1].set()
        thread.join(10)
        self.assertEqual([e["event"] for e in got], ["reply", "done"])
        self.assertEqual(got[-1]["data"]["text"], "昨天 Ann 和小滿聊過。")
        long = "長" * (SEGMENT_CHARS - 1) + "小滿" + "長" * SUPPORT_REPLY_MAX
        self.support.said[:] = [long]
        mid = self.ask(a)
        self.assertEqual(self.wait_message(a, mid)["reply"], long[:SUPPORT_REPLY_MAX])
        events = self.events(a, f"/play/v1/support/messages/{mid}/events")[2]
        self.assertEqual("".join(e["data"]["text"] for e in events if e["event"] == "reply"), long[:SUPPORT_REPLY_MAX])

    def test_a_reply_that_names_nobody_is_as_support_said_it(self):
        a = self.start_with("往港邊走，", "敲敲看那座鐘。")
        self.assertEqual(self.wait_message(a, self.ask(a))["reply"], "往港邊走，敲敲看那座鐘。")



# --------------------------------------------------------------------------- cancelling, by where the turn is (§2.5)


class CancelByState(EndsRefused):
    """What DELETE says of a turn past its commit check, voided, or decided and not told yet."""

    def cancel(self, client, turn_id: str, status: int, code: str) -> None:
        self.assert_error(client.call("DELETE", f"/play/v1/turns/{turn_id}"), status, code)

    def fail_the_save(self) -> None:
        save, real = self.service.world.save, self.service.world.save.write_world

        def fails(data):
            save.write_world = real
            raise OSError(5, "I/O error")
        save.write_world = fails

    def test_voided_after_its_commit_check_is_turn_finished(self):
        self.start()
        a = self.player("1001", "阿石")
        self.fail_the_save()
        turn = self.play_turn(a, "#bell 敲鐘")
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "internal"))
        self.assertTrue(self.service.turn_index[turn["id"]].committing)
        self.cancel(a, turn["id"], 409, "turn_finished")
        self.restart()
        self.cancel(a, turn["id"], 409, "turn_finished")

    def test_voided_after_its_commit_check_and_not_written_yet_is_not_said_to_be_voided(self):
        self.start()
        a = self.player("1001", "阿石")
        works = self.refuse_ends(a)
        self.fail_the_save()
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        self.assertEqual(self.turn(a, turn_id)["status"], "running")
        self.cancel(a, turn_id, 409, "turn_already_committed")      # past its commit check: what a running one says
        works()
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "voided")
        self.cancel(a, turn_id, 409, "turn_finished")

    def test_voided_before_its_commit_check_and_not_written_yet_is_a_cancellation_asked_for(self):
        self.start(turn_timeout_seconds=0.6)
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        status, _, _, body = a.call("DELETE", f"/play/v1/turns/{turn_id}")
        self.assertEqual((status, body["turn"]["status"]), (202, "running"))
        works()
        self.assertEqual(self.wait_turn(a, turn_id)["error"]["code"], "turn_timeout")       # decided before it
        self.cancel(a, turn_id, 409, "turn_finished")

    def test_committed_is_turn_already_committed_told_or_not(self):
        self.start()
        a = self.player("1001", "阿石")
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        self.cancel(a, turn_id, 409, "turn_already_committed")
        works()
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "committed")
        self.cancel(a, turn_id, 409, "turn_already_committed")
        self.restart()
        self.cancel(a, turn_id, 409, "turn_already_committed")

    def test_commit_unknown_is_commit_unknown_until_it_is_voided(self):
        self.start()
        a = self.player("1001", "阿石")
        self.fail_the_save()
        self.service.world.save.read_world = lambda: (_ for _ in ()).throw(OSError(5, "I/O error"))
        go, opened = threading.Event(), self.service._open_world
        self.addCleanup(go.set)
        self.service._open_world = lambda *args, **kw: (go.wait(10), opened(*args, **kw))[1]
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.turn(a, turn_id).get("commit_unknown")))
        self.cancel(a, turn_id, 409, "commit_unknown")
        go.set()
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "voided")
        self.cancel(a, turn_id, 409, "turn_finished")



# --------------------------------------------------------------------------- a new turn that cannot be written (§2.5)


class FirstWrite(AlignCase):
    def refuse(self, *names: str):
        """No write of these files goes through until the returned call."""
        real, refused = self.service.files.write_bytes, list(names)

        def full(rel, payload):
            if any(rel.startswith(n) for n in refused):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        self.service.files.write_bytes = full
        real_write = self.service.files.write
        self.service.files.write = lambda rel, value: (full(rel, b"") if any(rel.startswith(n) for n in refused)
                                                       else real_write(rel, value))
        return refused.clear

    def assert_no_turn(self, client, before: bytes | None) -> None:
        service = self.service
        self.assertEqual(client.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assertIsNone(client.call("GET", "/play/v1/me")[3]["me"]["active_turn"])
        self.assertEqual((service.turn_index, [q for q in service.queues.values() if q], service.running), ({}, [], set()))
        path = self.turns_file(client)
        self.assertEqual(path.read_bytes() if path.exists() else None, before)

    def test_a_turn_that_cannot_be_recorded_is_no_turn(self):
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4())
        works = self.refuse("turns/")
        for _ in range(2):                                          # sent again: the same answer, never a 200
            answer = self.act(a, "#look 看看", cid)
            self.assertEqual(self.assert_error(answer, 503, "server_busy")["retry_after"], 5)
            self.assertEqual(header(answer[1], "retry-after"), "5")
            self.assertIsNone(header(answer[1], "location"))
        self.assert_no_turn(a, None)
        self.assertEqual(self.model.calls, [])
        self.assertIn("a new turn could not be recorded: OSError", self.log.getvalue())
        self.assertNotIn(a.player_id, self.log.getvalue())
        works()
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)     # held by nothing
        status, _, _, body = self.act(a, "#look 看看", cid)           # the id was kept by nobody: a new turn, not 409
        self.assertEqual((status, body["turn"]["seq"]), (202, 1))
        self.assertEqual(self.wait_turn(a, body["turn"]["id"])["status"], "committed")

    def test_the_turns_of_before_stay_as_they_were(self):
        self.start()
        a = self.player("1001", "阿石")
        first = self.play_turn(a, "#look 看看")
        on_disk = self.turns_file(a).read_bytes()
        works = self.refuse("turns/")
        self.assert_error(self.act(a, "#lit 點燈"), 503, "server_busy")
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [first])
        self.assertEqual(self.turns_file(a).read_bytes(), on_disk)
        works()
        self.assertEqual(self.act(a, "#lit 點燈")[3]["turn"]["seq"], 2)

    def test_the_quota_is_given_back_whichever_file_fails(self):
        from theseed_server.settings import RateLimits
        for names in (("turns/",), ("quota.json",), ("turns/", "quota.json")):
            with self.subTest(names):
                self.start(rate_limits=RateLimits(enabled=True, turns_per_minute=2, turns_per_day=2))
                a = self.player("1001", "阿石")
                works = self.refuse(*names)
                for _ in range(3):                                  # past both limits, were any of them counted
                    answer = self.act(a, "#look 看看")
                    self.assert_error(answer, 503, "server_busy")
                    self.assertEqual(header(answer[1], "ratelimit-remaining"), "2")
                self.assertEqual(a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"], 2)
                self.assert_no_turn(a, None)
                works()
                self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
                self.assertEqual(a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"], 1)
                self.restart(rate_limits=RateLimits(enabled=True, turns_per_minute=2, turns_per_day=2))
                self.assertEqual(a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"], 1)
                self.stopper()
                shutil.rmtree(self.base / "data")

    def test_a_support_message_that_cannot_be_recorded_is_no_message(self):
        from theseed_server.settings import RateLimits
        for names in (("support/",), ("quota.json",), ("support/", "quota.json")):
            with self.subTest(names):
                self.support = test_play.EchoSupport()
                self.play_overrides = {"rate_limits": RateLimits(enabled=True, support_per_minute=2, support_per_day=2)}
                self.start()
                a = self.player("1001", "阿石")
                works, cid = self.refuse(*names), str(uuid.uuid4())

                def send(text="你好", cid=cid):
                    return a.call("POST", "/play/v1/support/messages", {"client_message_id": cid, "text": text})
                for _ in range(3):
                    answer = send()
                    self.assertEqual(self.assert_error(answer, 503, "server_busy")["retry_after"], 5)
                    self.assertEqual(header(answer[1], "ratelimit-remaining"), "2")
                self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"], [])
                self.assertEqual((self.support.seen, self.service.support_running, self.service.message_index),
                                 ([], 0, {}))
                self.assertFalse((self.base / "data" / "play" / "support" / f"{a.player_id}.json").exists())
                works()
                status, _, _, body = send("換一句")                     # the id was kept by nobody: not 409
                self.assertEqual(status, 202)
                self.assertEqual(self.wait_message(a, body["message"]["id"])["status"], "answered")
                limits = a.call("GET", "/play/v1/session")[3]["session"]["limits"]
                self.assertEqual(limits["support_remaining_today"], 1)
                self.stopper()
                shutil.rmtree(self.base / "data")

    def test_its_queue_timer_does_nothing_afterwards(self):
        self.start(queue_timeout_seconds=0.3)
        a = self.player("1001", "阿石")
        self.refuse("turns/")
        self.assert_error(self.act(a, "#look 看看"), 503, "server_busy")
        time.sleep(0.6)
        self.assert_no_turn(a, None)
        self.assertEqual(self.service.unwritten, set())



# --------------------------------------------------------------------------- a record the system cannot read (§2.5)


class CannotBeRead(AlignCase):
    """A file the system cannot read is not a damaged one: it is never set aside, and a start that cannot read it
    after a few tries is refused with nothing changed."""

    def setUp(self):
        from unittest import mock
        from theseed_server import play_store
        super().setUp()
        pause = mock.patch.object(play_store, "READ_PAUSE", 0.01)
        pause.start()
        self.addCleanup(pause.stop)
        self.support = test_play.EchoSupport()
        self.start()
        self.a = self.player("1001", "阿石")
        self.old = self.play_turn(self.a, "#look 看看")
        body = self.a.call("POST", "/play/v1/support/messages",
                           {"client_message_id": str(uuid.uuid4()), "text": "你好"})[3]
        self.said = self.wait_message(self.a, body["message"]["id"])
        self.stopper()
        self.play = self.base / "data" / "play"

    def files(self) -> dict:
        return {p: p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()}

    def failing(self, name: str, matches, times: int, error: OSError):
        """`PackRoot.<name>` of what `matches` fails `times` times; how often it was asked."""
        from unittest import mock
        from theseed.fs import PackRoot
        real, asked = getattr(PackRoot, name), []

        def fails(root, rel=".", **kw):
            if matches(str(rel)):
                asked.append(rel)
                if len(asked) <= times:
                    raise error
            return real(root, rel, **kw)
        patch = mock.patch.object(PackRoot, name, fails)
        patch.start()
        self.addCleanup(patch.stop)
        return patch, asked

    def assert_refused(self, *words: str) -> None:
        """No start: the message says each of `words`, never who or a real path, and no file changed."""
        from theseed_server.play_store import StoreError
        before = self.files()
        with self.assertRaises(StoreError) as caught:
            self.start()
        said = str(caught.exception)
        for word in words:
            self.assertIn(word, said)
        for secret in (self.a.player_id, str(self.base), "阿石", "1001"):
            self.assertNotIn(secret, said + self.log.getvalue())
        self.assertEqual(self.files(), before)
        self.assertFalse((self.play / "quarantine").exists())

    def assert_as_it_was(self) -> None:
        self.assertEqual(self.turn(self.a, self.old["id"]), self.old)
        self.assertEqual(self.a.call("GET", "/play/v1/support/messages")[3]["items"], [self.said])
        self.assertFalse((self.play / "quarantine").exists())

    def test_a_record_that_cannot_be_read_refuses_the_start_and_stays(self):
        for kind in ("turns", "support"):
            with self.subTest(kind):
                patch, asked = self.failing("read_bytes", lambda rel, kind=kind: rel.startswith(kind + "/"), 99,
                                            OSError(5, "Input/output error", f"/x/{self.a.player_id}.json"))
                self.assert_refused(f"file 1 of 1, by name, in <data>/play/{kind} (Input/output error, 3 tries)")
                self.assertEqual(len(asked), 3)
                patch.stop()
        self.start()                                                # readable again: nothing was lost, no lock left
        self.assert_as_it_was()

    def test_one_that_can_be_read_after_all_starts(self):
        for kind in ("turns", "support"):
            with self.subTest(kind):
                patch, asked = self.failing("read_bytes", lambda rel, kind=kind: rel.startswith(kind + "/"), 2,
                                            OSError(24, "Too many open files"))
                self.start()
                patch.stop()
                self.assertEqual(len(asked), 3)
                self.assert_as_it_was()
                self.stopper()

    def test_a_directory_that_cannot_be_listed_is_not_an_empty_one(self):
        for kind in ("turns", "support"):
            with self.subTest(kind):
                patch, _ = self.failing("listdir", lambda rel, kind=kind: rel == kind, 99,
                                        PermissionError(13, "Permission denied"))
                self.assert_refused(f"<data>/play/{kind} (Permission denied, 3 tries)")
                patch.stop()

    def test_the_refusal_says_which_file_it_is(self):
        """The operator finds it by its place in the directory, listed by name; the line names nobody."""
        from theseed_server.play_store import StoreError
        turns, mine = self.play / "turns", self.turns_file(self.a)
        for n in range(4):                                              # damaged, but readable: not what is told
            (turns / f"p_{n * 5:020x}.json").write_bytes(b"{")
        (turns / "notes.txt").write_bytes(b"x")
        listed = sorted(p.name for p in turns.iterdir() if p.name.startswith("p_"))
        self.failing("read_bytes", lambda rel: rel == f"turns/{mine.name}", 99, OSError(5, "Input/output error"))
        with self.assertRaises(StoreError) as caught:
            self.start()
        self.assertIn(f"file {listed.index(mine.name) + 1} of 5, by name, in <data>/play/turns", str(caught.exception))
        self.assertEqual(sorted(p.name for p in turns.iterdir() if p.name.startswith("p_")), listed)

    def test_a_record_of_the_whole_server_that_cannot_be_looked_at_or_read_is_not_taken_for_none(self):
        """players.json and the others: an empty one in its place would forget every player and be written over it."""
        from unittest import mock
        from theseed_server import play_store
        from theseed_server.settings import RateLimits
        self.play_overrides = {"rate_limits": RateLimits(enabled=True)}      # (for quota.json)
        self.start()
        self.play_turn(self.a, "#look 看看")
        self.service.pause(False)
        self.service.post_notice("今晚維護")
        self.stopper()
        real = play_store.kind_beneath
        for name in ("players.json", "sessions.json", "quota.json", "state.json", "announcements.json",
                     "world/world.json"):
            self.assertTrue((self.play / name).is_file(), name)
            for times in (99, 2):
                with self.subTest(name, times=times):
                    asked = []

                    def looked(root, rel, name=name, times=times, asked=asked):
                        if rel == name:
                            asked.append(rel)
                            if len(asked) <= times:
                                raise PermissionError(13, "Permission denied", str(self.play / name))
                        return real(root, rel)
                    with mock.patch.object(play_store, "kind_beneath", looked):
                        if times == 99:
                            self.assert_refused(name, "(Permission denied, 3 tries)")
                        else:
                            self.start()                            # looked at after all: as it was
                            self.assertEqual(self.a.call("GET", "/play/v1/me")[3]["me"]["character"]["name"], "阿石")
                            self.stopper()
        patch, asked = self.failing("read_bytes", lambda rel: rel == "players.json", 99, OSError(5, "Input/output error"))
        self.assert_refused("players.json", "(Input/output error, 3 tries)")
        self.assertEqual(len(asked), 3)
        patch.stop()

    def test_a_world_that_is_gone_is_not_made_anew_under_committed_turns(self):
        """RFC-0004 §2.5: refused as a rollback is, saying whose file by its place, before the new world is made."""
        from theseed_server.play_store import StoreError
        kept = self.base / "world-kept"
        shutil.move(self.play / "world", kept)
        for place in (None, self.play / "world"):                      # no directory at all, or an empty one
            if place is not None:
                place.mkdir()
            before = self.files()
            with self.assertRaises(StoreError) as caught:
                self.start()
            self.assertIn("world.json is not there, but a player's record holds committed turns (file 1 of 1, by name, "
                          "in <data>/play/turns)", str(caught.exception))
            self.assertNotIn(self.a.player_id, str(caught.exception) + self.log.getvalue())
            self.assertEqual(self.files(), before)
            self.assertEqual((self.play / "world").exists(), place is not None)
            self.assertEqual(place is None or list(place.iterdir()) == [], True)
        (self.play / "world").rmdir()
        path = self.turns_file(self.a)                                  # a record of before marks were kept has none
        good = path.read_bytes()
        data = json.loads(good)
        first = data["turns"][0]
        for turns in ([dict(first, commit_mark=None)], [{k: v for k, v in first.items() if k != "commit_mark"}],
                      [dict(first, id="t_" + "0" * 24, commit_mark=None), dict(first, seq=first["seq"] + 1)]):
            path.write_text(json.dumps(dict(data, seq=9, turns=turns)), "utf-8")
            before = self.files()
            with self.assertRaises(StoreError) as caught:
                self.start()
            self.assertIn("(file 1 of 1, by name, in <data>/play/turns)", str(caught.exception))
            self.assertNotIn(self.a.player_id, str(caught.exception) + self.log.getvalue())
            self.assertEqual(self.files(), before)
            self.assertFalse((self.play / "world").exists())
        path.write_bytes(good)
        shutil.move(kept, self.play / "world")
        self.start()
        self.assert_as_it_was()

    def test_a_damaged_record_holds_no_committed_turn(self):
        """It is set aside, as ever: what it holds is not known, and one player's file never keeps the others out."""
        shutil.rmtree(self.play / "world")
        self.turns_file(self.a).write_bytes(b'{"turns": [{"status": "committed"')
        self.start()
        self.assertTrue((self.play / "world" / "world.json").is_file())
        self.assertEqual(len(list((self.play / "quarantine").iterdir())), 1)

    def test_a_world_that_is_gone_without_a_committed_turn_is_made(self):
        """Players signed in and nothing was played: there is nothing a new world would contradict."""
        shutil.rmtree(self.play / "world")
        data = json.loads(self.turns_file(self.a).read_text("utf-8"))
        data["turns"][0].update(status="voided", commit_mark=None, error={"code": "internal", "message": "x"})
        self.turns_file(self.a).write_text(json.dumps(data), "utf-8")
        self.start()
        self.assertTrue((self.play / "world" / "world.json").is_file())

    def test_a_world_save_that_does_not_open_says_which_file_and_names_nobody(self):
        path = self.play / "world" / "players" / f"{self.a.player_id}.json"
        kept = path.read_bytes()
        place = "file 1 of 1, by name, in players/"
        for damaged, says in ((b"{", f"{place} is not JSON"),
                              (kept.replace(b'"commit": "', b'"commit": "0', 1), f"{place}: its last turn was not committed"),
                              (None, "world.json: commits: entry 1 of 1, by player id,")):
            with self.subTest(says):
                path.unlink() if damaged is None else path.write_bytes(damaged)
                self.assert_refused("the shared world's save in <data>/play/world cannot be opened: " + says)
        path.write_bytes(kept)
        self.start()
        self.assert_as_it_was()

    def test_a_damaged_record_that_cannot_be_moved_refuses_the_start(self):
        """Left where it was, it would be written over by the player's next turn."""
        from unittest import mock
        from theseed_server.play_store import Files
        damaged = b'{"seq": 1, "turns": [{"action": "...'
        self.turns_file(self.a).write_bytes(damaged)
        with mock.patch.object(Files, "set_aside", side_effect=OSError(28, "No space left on device")) as moving:
            self.assert_refused("a player's turns record is damaged and could not be moved to <data>/play/quarantine",
                                "file 1 of 1, by name, in <data>/play/turns (No space left on device, 3 tries)")
        self.assertEqual(moving.call_count, 3)
        self.start()
        [copy] = (self.play / "quarantine").iterdir()
        self.assertEqual(copy.read_bytes(), damaged)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0, "POSIX, not root")
    def test_the_real_permissions(self):
        turns = self.play / "turns"
        path = self.turns_file(self.a)
        for place, mode in ((path, 0o600), (turns, 0o700)):
            with self.subTest(place.name if place is turns else "file"):
                from theseed_server.play_store import StoreError
                place.chmod(0)
                try:
                    with self.assertRaises(StoreError) as caught:
                        self.start()
                finally:
                    place.chmod(mode)
                self.assertIn("(Permission denied, 3 tries)", str(caught.exception))
        self.start()
        self.assert_as_it_was()

    def test_a_damaged_record_is_still_set_aside(self):
        """Not JSON, too large (an OSError of the reading, but about what is there), or not the shape."""
        for content in (b"{", b"{" + b" " * (5 * 1024 * 1024) + b"}", b'{"seq": 1}', b"\xff"):
            with self.subTest(content[:12]):
                self.turns_file(self.a).write_bytes(content)
                self.start()
                self.assertEqual(self.a.call("GET", "/play/v1/turns")[3]["items"], [])
                self.assertIn("set aside: unchecked (StoreError)", self.log.getvalue())
                self.stopper()
        self.assertEqual(len(list((self.play / "quarantine").iterdir())), 4)



# --------------------------------------------------------------------------- a stop, and what is still going on


class Stopping(EndsRefused):
    def stop_in_background(self):
        thread = threading.Thread(target=self.stopper, daemon=True)
        thread.start()
        self.assertTrue(wait_for(lambda: self.service.closing))
        return thread

    def limited(self):
        from theseed_server.settings import RateLimits
        self.play_overrides = {"rate_limits": RateLimits(enabled=True)}
        self.start()

    def left_today(self, client) -> int:
        return client.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]

    def test_a_deletion_waiting_for_a_turn_lets_go_at_a_stop(self):
        """The turn it waits for may never end now (queued behind another, or its end cannot be written): the stop
        would wait for the deletion, and the deletion for the turn."""
        from theseed_server.play import PlayError
        for kind in ("queued", "unwritten"):
            with self.subTest(kind):
                self.start()
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                if kind == "queued":
                    started, release = self.model.hold("#bell")
                    self.addCleanup(release.set)
                    self.act(a, "#bell 敲鐘")
                    self.assertTrue(started.wait(10))
                    self.act(b, "#look 看看")
                else:
                    self.refuse_ends(b)
                    turn_id = self.act(b, "#look 看看")[3]["turn"]["id"]
                    self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
                box = {}

                def delete(service=self.service, box=box):
                    try:
                        box["done"] = service.delete_actions(b.player_id)
                    except PlayError as failure:
                        box["refused"] = (failure.status, failure.code)
                deletion = threading.Thread(target=delete, daemon=True)
                deletion.start()
                self.assertTrue(wait_for(lambda: b.player_id in self.service.deleting))
                service, began = self.service, time.monotonic()
                stop = self.stop_in_background()
                deletion.join(3)
                self.assertEqual(box, {"refused": (503, "server_busy")})
                self.assertEqual((service.deleting, service.busy), (set(), set()))
                if kind == "queued":
                    release.set()
                stop.join(15)
                self.assertLess(time.monotonic() - began, 8)
                self.start()                                        # the directory was let go, and nothing was deleted
                self.assertEqual(len(b.call("GET", "/play/v1/turns")[3]["items"]), 1)
                self.stopper()
                shutil.rmtree(self.base / "data")

    def test_nothing_is_ended_or_given_back_once_the_last_write_was_made(self):
        """A cancellation and a try again that get the lock while the stop closes the world: the record on the disk
        stays what it was, and the next start judges it and gives the turn back, once."""
        from theseed_server.play import PlayError
        self.limited()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")
        self.assertTrue(started.wait(10))
        queued = self.act(b, "#look 看看")[3]["turn"]["id"]
        service = self.service
        works = self.refuse_ends(c)
        unwritten = self.act(c, "#look 看看")[3]["turn"]["id"]
        self.assertEqual(c.call("DELETE", f"/play/v1/turns/{unwritten}")[0], 202)       # decided, cannot be written
        close, seen = service.world.close, {}

        def closing():
            before = (self.turns_file(b).read_bytes(), self.turns_file(c).read_bytes())
            works()                                                 # the disk is well again: too late
            try:
                service.cancel_turn(b.player_id, queued)
            except PlayError as failure:
                seen["cancel"] = (failure.status, failure.code)
            service._retry_ends()
            with service.lock:
                service._void(service.turn_index[queued], "queue_timeout")
            seen["same"] = (self.turns_file(b).read_bytes(), self.turns_file(c).read_bytes()) == before
            close()
        service.world.close = closing
        stop = self.stop_in_background()
        release.set()                                               # (A's turn is over; no queue goes on any more)
        stop.join(15)
        self.assertEqual(seen, {"cancel": (503, "server_busy"), "same": True})
        self.assertNotIn("could not be given back", self.log.getvalue())
        self.start()
        for client, turn_id in ((b, queued), (c, unwritten)):
            self.assertEqual(self.turn(client, turn_id)["error"]["code"], "server_restarted")
            self.assertEqual(self.left_today(client), 200)

    def test_no_support_message_is_taken_while_the_server_stops(self):
        self.support = test_play.EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        with self.service.lock:
            self.service.closing = True
        try:
            self.assert_error(a.call("POST", "/play/v1/support/messages",
                                     {"client_message_id": str(uuid.uuid4()), "text": "你好"}), 503, "server_busy")
        finally:
            self.service.closing = False
        self.assertEqual(self.support.seen, [])

    def test_a_stop_waits_for_the_world_being_opened_again(self):
        """The opening writes player files back and ends the turn it judges: only then is the directory let go."""
        self.start()
        a = self.player("1001", "阿石")
        service, opened = self.service, self.service._open_world
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def held(*args, **kw):
            inside.set()
            go.wait(20)
            return opened(*args, **kw)
        service._open_world = held
        save, real = service.world.save, service.world.save.write_world

        def write_then_fail(data):
            real(data)
            raise OSError(5, "I/O error")
        save.write_world = write_then_fail
        save.read_world = lambda: (_ for _ in ()).throw(OSError(5, "I/O error"))
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        stop = self.stop_in_background()
        time.sleep(0.5)
        self.assertTrue(stop.is_alive())
        self.assertIsNotNone(service._server_lock)                  # no other server may take the directory yet
        go.set()
        stop.join(10)
        self.assertFalse(stop.is_alive())
        self.assertFalse(service._reopen_thread.is_alive())
        self.assertIsNone(service._server_lock)
        self.assertIn("the stop waits for the shared world to be opened again", self.log.getvalue())
        rec = json.loads(self.turns_file(a).read_text("utf-8"))["turns"][0]
        self.assertEqual(rec["status"], "committed")                # the opened world judged it, before the stop ended

    def test_a_stop_waits_for_that_opening_no_longer_than_for_a_save(self):
        from unittest import mock
        from theseed.session.shared import WorldNeedsReopen
        from theseed_server import play as play_module
        self.start()
        self.player("1001", "阿石")
        service, go, opened = self.service, threading.Event(), self.service._open_world
        self.addCleanup(go.set)
        service._open_world = lambda *args, **kw: (go.wait(20), opened(*args, **kw))[1]
        service._world_failed(WorldNeedsReopen("a test"))
        with mock.patch.object(play_module, "SAVE_WAIT_AT_CLOSE", 0.5):
            began = time.monotonic()
            self.stopper()
        self.assertLess(time.monotonic() - began, 5)
        self.assertIsNotNone(service._server_lock)                  # held until the process ends
        self.assertIn("held until the process ends", self.log.getvalue())
        go.set()
        service._reopen_thread.join(10)
        service.world.close()
        service.root.close()
        service._release_server_lock()


class EndsInterrupted(EndsRefused):
    def test_an_end_whose_write_is_interrupted_is_written_again(self):
        """What stops the write is no `Exception` (SystemExit, say): the end is kept to be tried again all the same."""
        self.start()
        a = self.player("1001", "阿石")
        real, hit = self.service.files.write_bytes, []

        def interrupted(rel, payload):
            if rel.startswith("turns/") and not hit and json.loads(payload)["turns"][-1]["status"] == "committed":
                hit.append(1)
                raise SystemExit("now")
            return real(rel, payload)
        self.service.files.write_bytes = interrupted
        turn = self.play_turn(a, "#look 看看")
        self.assertEqual((hit, turn["status"]), ([1], "committed"))
        self.assertEqual(self.service.unwritten, set())
        self.assertEqual(self.on_disk(a)["status"], "committed")

    def test_a_turn_committed_after_a_void_not_written_yet_gives_no_quota_back(self):
        """Nothing is known to do this; the void it replaces was told to nobody, and its refund goes with it."""
        from theseed_server.settings import RateLimits
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        world, real = self.service.world, self.service.world.act
        works = self.refuse_ends(a)

        def act(*args, **kw):
            result = real(*args, **kw)
            with self.service.lock:
                self.service._void(next(iter(self.service.turn_index.values())), "internal")
            return result
        world.act = act
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        turn = self.service.turn_index[turn_id]
        self.assertTrue(wait_for(lambda: turn.ending is not None and turn.ending["status"] == "committed"))
        self.assertIsNone(turn.refund)
        works()
        done = self.wait_turn(a, turn_id)
        self.assertEqual(done["status"], "committed")
        self.assertNotIn("corrected", done)
        self.assertEqual(a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"], 199)
        self.assertIsNotNone(self.on_disk(a)["quota"])


class SessionsRefused(LogoutCase):
    def refuse_sessions(self):
        real, on = self.service.files.write, [1]

        def write(rel, value):
            if on and rel == "sessions.json":
                raise OSError(28, "No space left on device")
            return real(rel, value)
        self.service.files.write = write
        return on.clear


class LogoutNotRecorded(SessionsRefused):
    """RFC-0004 §2.3: a logout whose write fails is no success; the session is over all the same, and written so as
    soon as it can be."""

    def logged_out(self, client, **kw) -> None:
        answer = client.call("POST", self.LOGOUT, **kw)
        self.assert_error(answer, 503, "logged_out_unsaved")
        [cleared] = [c for c in all_headers(answer[1], "set-cookie") if c.startswith("__Host-seed_play=")]
        self.assertTrue(cleared.startswith("__Host-seed_play=; Max-Age=0;"), cleared)      # the browser forgets it
        self.assert_error(client.call("GET", "/play/v1/session"), 401, "unauthenticated")

    def test_it_is_written_by_the_periodic_work(self):
        self.start()
        a, b = self.login("1001"), self.login("1002")
        works = self.refuse_sessions()
        self.logged_out(a)
        self.service.tick()                                         # still not
        self.assertTrue(self.service.sessions_unsaved)
        works()
        self.service.tick()
        self.assertFalse(self.service.sessions_unsaved)
        self.assertEqual(self.log.getvalue().count("a logout could not be recorded: OSError"), 1)
        self.service.files.write = lambda *args: None               # (so that the stop has nothing left to save it)
        self.restart()
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")
        self.assertEqual(b.call("GET", "/play/v1/session")[0], 200)

    def test_it_is_written_by_the_stop(self):
        self.start()
        a = self.login("1001")
        works = self.refuse_sessions()
        self.logged_out(a)
        works()
        self.restart()
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")

    def test_a_revoked_session_too(self):
        a = self.revoked()
        works = self.refuse_sessions()
        self.logged_out(a, csrf=False)
        works()
        self.service.tick()
        self.assertEqual(json.loads((self.base / "data" / "play" / "sessions.json").read_text("utf-8")),
                         {"sessions": {}})


class UseNotRecorded(SessionsRefused):
    """A request that only shows whose it is waits for no disk: that a session was used, or is over, is written when it can be."""

    def test_a_good_session_is_answered(self):
        self.start()
        a = self.login("1001")
        works = self.refuse_sessions()
        for _ in range(3):
            self.clock[0] += SESSION_TOUCH_SECONDS + 1
            self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.assertTrue(self.service.sessions_unsaved)
        self.assertEqual(self.log.getvalue().count("the sessions could not be written: OSError"), 1)
        works()
        self.service.tick()
        [kept] = json.loads((self.base / "data" / "play" / "sessions.json").read_text("utf-8"))["sessions"].values()
        self.assertEqual(kept["used"], self.clock[0])

    def test_one_past_its_time_is_401_and_counts_as_a_failure(self):
        self.start(rate_limits=RateLimits(enabled=True, auth_failures_per_minute=1), session_idle_seconds=30)
        a, b = self.login("1001"), self.login("1002")
        works = self.refuse_sessions()
        self.clock[0] += 31
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")
        self.assert_error(b.call("GET", "/play/v1/session"), 429, "rate_limited_auth")
        self.assertEqual(self.service.sessions, {})
        works()
        self.service.tick()
        self.assertEqual(json.loads((self.base / "data" / "play" / "sessions.json").read_text("utf-8")), {"sessions": {}})


# --------------------------------------------------------------------------- /me before a turn's end is told (§2.4, §2.5)


class MeBeforeTheEnd(EndsRefused):
    """The world commits a turn before its record says so: until that record is on the disk, `/me` is what it was before
    the turn, and from then on what the turn's `state` says. So no client reads a state of a turn it is told is
    running (or voided), nor one that a stop at that moment takes back."""

    FIELDS = ("state_version", "location", "quests", "flags")

    def me(self, client) -> dict:
        status, _, _, body = client.call("GET", "/play/v1/me")
        self.assertEqual(status, 200, body)
        return body["me"]

    def shown(self, client) -> dict:
        """`/me` without the turn in progress: what a turn changes of it."""
        return {k: v for k, v in self.me(client).items() if k != "active_turn"}

    def assert_told(self, client, turn: dict) -> None:
        me = self.me(client)
        self.assertEqual(turn["status"], "committed")
        self.assertEqual({k: me[k] for k in self.FIELDS}, turn["state"])
        self.assertIsNone(me["opening"])

    def refuse_turn_files(self):
        """No turn record is written, by this service or the next one, until the returned call."""
        from theseed_server.play_store import Files
        real, broken = Files.write_bytes, [True]

        def full(files, rel, payload):
            if broken and rel.startswith("turns/"):
                raise OSError(28, "No space left on device")
            return real(files, rel, payload)
        Files.write_bytes = full
        self.addCleanup(setattr, Files, "write_bytes", real)
        return broken.clear

    def edit_last(self, client, **changes) -> None:
        path = self.turns_file(client)
        data = json.loads(path.read_text("utf-8"))
        data["turns"][-1].update(changes)
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")

    def voided_but_held(self, *, moved: bool = False):
        """(A, their turn as it was told, `/me` before it) after a stop, the turn's record made one voided `internal`
        although the world holds its mark."""
        self.start()
        a = self.player("1001", "阿石")
        before = self.shown(a)
        turn = self.play_turn(a, "#lit 點燈")
        if moved:
            self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.stopper()
        self.edit_last(a, status="voided", narration=None, state=None, commit_state=turn["state"],
                       error={"code": "internal", "message": "x"})
        return a, turn, before

    def test_a_turn_whose_end_is_not_written_yet_changes_nothing(self):
        self.start()
        a = self.player("1001", "阿石")
        for action in ("#lit 點燈", "#look 看看"):                    # the first one of the zone, and one after it
            with self.subTest(action):
                before = self.shown(a)
                works = self.refuse_ends(a)
                turn_id = self.act(a, action)[3]["turn"]["id"]
                self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
                self.assertIsNotNone(self.service.world.committed_mark(a.player_id))
                self.assertEqual(self.turn(a, turn_id)["status"], "running")
                self.assertEqual(self.shown(a), before)
                self.assertEqual(self.me(a)["active_turn"], turn_id)
                works()
                self.assert_told(a, self.wait_turn(a, turn_id))
                self.assertEqual(self.me(a)["state_version"], before["state_version"] + 1)

    def test_nor_does_one_the_world_has_only_just_committed(self):
        """No write fails here: the world holds the turn, and its thread has not come to the record."""
        self.start()
        a = self.player("1001", "阿石")
        before = self.shown(a)
        real, held, go = self.service.world.act, threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def act(*args, **kw):
            result = real(*args, **kw)
            held.set()
            go.wait(10)
            return result
        self.service.world.act = act
        turn_id = self.act(a, "#lit 點燈")[3]["turn"]["id"]
        self.assertTrue(held.wait(10))
        self.assertEqual(self.turn(a, turn_id)["status"], "running")
        self.assertEqual(self.shown(a), before)
        go.set()
        self.assert_told(a, self.wait_turn(a, turn_id))

    def test_a_turn_recovered_at_the_start_or_a_reopen(self):
        for how in ("start", "reopen"):
            with self.subTest(how):
                shutil.rmtree(self.base / "data", True)
                self.start()
                a = self.player("1001", "阿石")
                before = self.shown(a)
                if how == "start":
                    turn = self.play_turn(a, "#lit 點燈")
                    self.stopper()
                    self.edit_last(a, status="running", narration=None, state=None, commit_state=turn["state"])
                    works = self.refuse_turn_files()
                    self.start()
                else:
                    works = self.refuse_ends(a)
                    real = self.service.world.save.write_world

                    def written_then_unreadable(data, save=self.service.world.save):
                        real(data)
                        save.read_world = lambda: (_ for _ in ()).throw(OSError(5, "Input/output error"))
                        raise OSError(5, "Input/output error")
                    self.service.world.save.write_world = written_then_unreadable
                    turn = self.act(a, "#lit 點燈")[3]["turn"]
                    self.assertTrue(wait_for(lambda: self.service.turn_index[turn["id"]].ended))     # reopened
                self.assertIsNotNone(self.service.world.committed_mark(a.player_id))
                self.assertEqual(self.turn(a, turn["id"])["status"], "running")
                self.assertEqual(self.shown(a), before)
                works()
                self.assert_told(a, self.wait_turn(a, turn["id"]))
                self.stopper()

    def test_no_move_comes_between_the_commit_and_its_record(self):
        from theseed_server.play import PlayError
        self.start()
        a = self.player("1001", "阿石")
        before = self.shown(a)
        works = self.refuse_ends(a)
        turn_id = self.act(a, "#lit 點燈")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 409, "turn_in_progress")
        with self.assertRaises(PlayError) as caught:
            self.service.move_player(a.player_id, "zone-b")
        self.assertEqual(caught.exception.code, "turn_in_progress")
        self.assertEqual(self.shown(a), before)
        works()
        turn = self.wait_turn(a, turn_id)
        self.assert_told(a, turn)
        status, _, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.assertEqual((status, body["me"]["location"]["zone"], body["me"]["state_version"]),
                         (200, "zone-b", turn["state"]["state_version"] + 1))

    def test_a_correction_that_is_not_written_yet(self):
        """Told voided, `/me` is without it; and nothing is built on it (a move, a turn) before its record is written."""
        from theseed_server.play import PlayError
        a, turn, before = self.voided_but_held()
        works = self.refuse_turn_files()
        self.start()
        self.assertEqual(self.turn(a, turn["id"])["status"], "voided")
        self.assertEqual(self.shown(a), before)
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 503, "server_busy")
        self.assert_error(self.act(a, "#look 看看"), 503, "server_busy")
        with self.assertRaises(PlayError) as caught:
            self.service.move_player(a.player_id, "zone-b")
        self.assertEqual(caught.exception.code, "server_busy")
        self.assertEqual(self.shown(a), before)
        self.assertEqual(self.service.world.players[a.player_id].zone_id, "zone-a")
        works()
        self.assertTrue(wait_for(lambda: self.turn(a, turn["id"])["status"] == "committed"))
        again = self.turn(a, turn["id"])
        self.assertEqual((again["corrected"]["code"], again["state"]), ("corrected", turn["state"]))
        self.assert_told(a, again)

    def test_a_move_or_a_turn_writes_the_correction_first(self):
        """The disk takes writes again before the next try: the request does not wait for it."""
        for request in ("travel", "turn"):
            with self.subTest(request):
                shutil.rmtree(self.base / "data", True)
                a, turn, _ = self.voided_but_held()
                works = self.refuse_turn_files()
                self.start()
                self.service._end_timer.cancel()
                works()
                if request == "travel":
                    status, _, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
                    self.assertEqual((status, body["me"]["state_version"]), (200, 2))
                    self.assertEqual(body["me"]["flags"], turn["state"]["flags"])
                else:
                    self.assertEqual(self.play_turn(a, "#look 看看")["state"]["state_version"], 2)
                self.assertEqual(self.turn(a, turn["id"])["status"], "committed")
                self.stopper()

    def test_a_correction_of_a_turn_the_player_moved_on_from(self):
        """The move counted on from the turn: no state without the turn has a version of its own, so `/me` says to wait."""
        a, turn, _ = self.voided_but_held(moved=True)
        works = self.refuse_turn_files()
        self.start()
        self.assertEqual(self.turn(a, turn["id"])["status"], "voided")
        self.assert_error(a.call("GET", "/play/v1/me"), 503, "server_busy")
        works()
        self.assertTrue(wait_for(lambda: self.turn(a, turn["id"])["status"] == "committed"))
        me = self.me(a)
        self.assertEqual((me["location"]["zone"], me["state_version"], me["flags"]), ("zone-b", 2, turn["state"]["flags"]))
        self.assertEqual(self.turn(a, turn["id"])["state"], turn["state"])


# --------------------------------------------------------------------------- a deletion that cannot see the copies (§2.12)


class BelowQuarantine(AlignCase):
    def with_a_copy_set_aside(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        self.turns_file(a).write_bytes('{"turns": [{"action": "藏寶圖在井底"'.encode())
        self.start()
        self.quarantine = self.base / "data" / "play" / "quarantine"
        self.assertEqual(len(list(self.quarantine.iterdir())), 1)
        return a


class DeletionBelowQuarantine(BelowQuarantine):
    def assert_not_done(self, client) -> None:
        from theseed_server.play import PlayError
        noted = []
        with self.patched_note(noted), self.assertRaises(PlayError) as caught:
            self.service.delete_actions(client.player_id)
        self.assertEqual(caught.exception.code, "delete_incomplete")
        self.assertIn("quarantine", caught.exception.message)
        self.assertNotIn(client.player_id, caught.exception.message + self.log.getvalue())
        self.assertEqual(noted, [])                                 # nor does the erasure log say it was done

    def patched_note(self, noted: list):
        from unittest import mock
        return mock.patch.object(self.service, "_note_erasure", lambda pid, kind: noted.append(kind))

    def test_a_directory_that_cannot_be_looked_at_is_not_an_absent_one(self):
        """However the system says no, at the look or at the listing; given again once it can be read, it is done."""
        from unittest import mock
        from theseed.fs import access
        from theseed_server import play_store
        a = self.with_a_copy_set_aside()
        real_kind, real_scan = access.kind_beneath, access.scan_beneath

        def kind(root, parts):
            if "quarantine" in str(parts):
                raise PermissionError(13, "Permission denied", str(self.quarantine))
            return real_kind(root, parts)

        def scan(root, parts, *more):
            if "quarantine" in str(parts):
                raise OSError(5, "Input/output error", str(self.quarantine))
            return real_scan(root, parts, *more)
        for where, patches in (("look", [mock.patch.object(access, "kind_beneath", kind),
                                         mock.patch.object(play_store, "kind_beneath", kind)]),
                               ("listing", [mock.patch.object(access, "scan_beneath", scan)])):
            with self.subTest(where):
                for patch in patches:
                    patch.start()
                try:
                    self.assert_not_done(a)
                finally:
                    for patch in patches:
                        patch.stop()
                self.assertEqual(len(list(self.quarantine.iterdir())), 1)
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertEqual(list(self.quarantine.iterdir()), [])

    def test_a_look_that_fails_once_it_was_found_empties_no_listing(self):
        """`SaveRoot.listdir` looks once more and says there is nothing when that look fails: the copies are gone when
        the deletion says so, whatever it met."""
        from unittest import mock
        from theseed.fs import access
        a = self.with_a_copy_set_aside()
        real = access.kind_beneath

        def kind(root, parts):
            if "quarantine" in str(parts):
                raise OSError(24, "Too many open files")
            return real(root, parts)
        with mock.patch.object(access, "kind_beneath", kind):
            done = self.service.delete_actions(a.player_id)
        self.assertEqual((done["set_aside"], list(self.quarantine.iterdir())), (1, []))

    def test_something_else_in_its_place_is_not_an_absent_one(self):
        """A link an operator put there leads to the copies: they are not removed through it, nor said to be gone."""
        a = self.with_a_copy_set_aside()
        elsewhere = self.base / "elsewhere"
        shutil.move(self.quarantine, elsewhere)
        try:
            os.symlink(elsewhere, self.quarantine, target_is_directory=True)
        except OSError:
            self.skipTest("no symbolic links here")
        self.assert_not_done(a)
        self.assertEqual(len(list(elsewhere.iterdir())), 1)

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0, "POSIX, not root")
    def test_the_real_permissions(self):
        a = self.with_a_copy_set_aside()
        self.quarantine.chmod(0)
        try:
            self.assert_not_done(a)
        finally:
            self.quarantine.chmod(0o700)
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)

    def test_without_the_directory_there_is_no_copy(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 0)


# --------------------------------------------------------------------------- commands put back with a backup (§2.5)


class CommandsPutBack(AlignCase):
    """`--after-restore` drops the operator commands the backup held. A directory of them that cannot be read is not an
    empty one: the server would start, and carry them out once it could be."""

    TEXT = "備份當下的公告"

    def setUp(self):
        super().setUp()
        from theseed_server import play_admin
        self.erasures = self.base / "outside" / "erasures.jsonl"
        self.erasures.parent.mkdir()
        self.play_overrides = {"erasure_log": str(self.erasures)}
        self.start()
        self.a = self.player("1001", "阿石")
        self.stopper()
        self.admin = self.base / "data" / "play" / "admin"
        self.inbox = self.base / "data" / "play" / play_admin.INBOX
        self.inbox.mkdir(parents=True, exist_ok=True)
        self.command = self.inbox / "0000000000001-0badc0de.json"
        self.command.write_text(json.dumps({"command": "notice", "text": self.TEXT}), "utf-8")
        plain = self.settings
        self.after = self.clock[0]
        self.settings = lambda **play: replace(plain(**play), after_restore=self.after).check()

    def notices(self) -> list[str]:
        return [i["text"] for i in self.service.announcements["items"] if i["kind"] == "notice"]

    def assert_refused(self) -> None:
        from theseed_server.play_store import StoreError
        with self.assertRaises(StoreError) as caught:
            self.start()
        for word in ("<data>/play/admin", "--after-restore again"):
            self.assertIn(word, str(caught.exception))
        self.assertNotIn(str(self.base), str(caught.exception))
        self.assertNotIn(self.TEXT, str(caught.exception))

    def test_a_directory_that_cannot_be_looked_at_or_listed_refuses_the_start(self):
        """However often the system says no, and wherever; a failure that passes stops nothing."""
        from unittest import mock
        from theseed.fs import access
        real_kind, real_scan = access.kind_beneath, access.scan_beneath
        from theseed_server import play_store
        for what in ("look", "listing"):
            for times in (99, 2):
                with self.subTest(what, times=times):
                    # (the backup is put back anew each time: what a restore that was done leaves behind is not in it)
                    (self.base / "data" / "play" / "restored.json").unlink(missing_ok=True)
                    kept, asked = self.command.read_bytes(), []

                    def failing(real, asked=asked, times=times):
                        def run(root, parts, *more):
                            where = parts if isinstance(parts, str) else "/".join(parts)
                            if where == "admin/inbox":
                                asked.append(1)
                                if len(asked) <= times:
                                    raise PermissionError(13, "Permission denied", str(self.inbox))
                            return real(root, parts, *more)
                        return run
                    patches = [mock.patch.object(access, "kind_beneath", failing(real_kind)),
                               mock.patch.object(play_store, "kind_beneath", failing(real_kind))] if what == "look" \
                        else [mock.patch.object(access, "scan_beneath", failing(real_scan))]
                    for patch in patches:
                        patch.start()
                    try:
                        if times == 99:
                            self.assert_refused()
                        else:
                            self.start()
                            self.assertEqual(self.notices(), [])
                            self.stopper()
                    finally:
                        for patch in patches:
                            patch.stop()
                    self.assertEqual(self.command.exists(), times == 99)
                    self.command.write_bytes(kept)
        (self.base / "data" / "play" / "restored.json").unlink(missing_ok=True)
        self.start()                                                # read now, with the same option: dropped
        self.assertEqual((self.notices(), self.command.exists()), ([], False))
        self.assertIn("1 operator command(s) put back dropped", self.log.getvalue())

    @unittest.skipUnless(hasattr(os, "geteuid") and os.geteuid() != 0, "POSIX, not root")
    def test_a_directory_made_readable_later_brings_no_old_command_back(self):
        for place in (self.admin, self.inbox):
            with self.subTest(place.name):
                place.chmod(0)
                try:
                    self.assert_refused()
                finally:
                    place.chmod(0o700)
                self.assertTrue(self.command.exists())
        self.start()
        self.service.tick()
        self.assertEqual((self.notices(), self.command.exists()), ([], False))

    def test_after_a_refusal_no_start_without_the_option_goes_on(self):
        """It would carry out the commands of the backup, and leave what players had deleted: refused until a start with
        the option did all of its work, wherever that one stopped."""
        from unittest import mock
        from theseed_server import play_admin
        from theseed_server.play import PlayError, PlayService, rfc3339
        from theseed_server.play_store import Files, StoreError
        with_it, marker = self.settings, self.base / "data" / "play" / "restore.json"
        without = lambda **play: replace(with_it(**play), after_restore=None).check()  # noqa: E731
        self.erasures.write_text(json.dumps({"player_id": self.a.player_id, "kind": "delete", "at": rfc3339(self.after)})
                                 + "\n", "utf-8")
        kept, real = self.command.read_bytes(), Files.remove

        def stuck(files, rel):
            if rel == "restore.json":
                raise PermissionError(13, "Permission denied")
            return real(files, rel)
        for where, patch in (("the commands", mock.patch.object(play_admin, "drop_commands", side_effect=OSError(5, "x"))),
                             ("a deletion", mock.patch.object(PlayService, "delete_actions",
                                                              side_effect=PlayError(500, "delete_incomplete", "x"))),
                             ("a stop", mock.patch.object(PlayService, "_erasures_since", side_effect=KeyboardInterrupt)),
                             ("the marker itself", mock.patch.object(Files, "remove", stuck))):
            with self.subTest(where):
                self.command.write_bytes(kept)
                self.settings = with_it
                with patch, self.assertRaises((StoreError, KeyboardInterrupt)):
                    self.start()
                self.settings = without
                before = {p: p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()}
                with self.assertRaises(StoreError) as caught:
                    self.start()
                self.assertIn(f"start with --after-restore {rfc3339(self.after)} again", str(caught.exception))
                self.assertEqual({p: p.read_bytes() for p in before}, before)
        damaged = marker.read_bytes()
        marker.write_bytes(b"{")                                    # damaged, it still says that one did not finish
        with self.assertRaises(StoreError) as caught:
            self.start()
        self.assertIn("put the whole backup back again", str(caught.exception))
        marker.write_bytes(damaged)
        self.settings = with_it
        self.start()
        self.assertFalse(marker.exists())
        self.stopper()
        self.settings = without
        self.start()                                                # done: as ever
        self.assertEqual((self.notices(), self.command.exists()), ([], False))

    def test_a_start_given_again_takes_the_time_of_the_first_alone(self):
        """A later time would leave out what was deleted between the two, and an earlier one would do again what the
        backup holds the outcome of: refused before anything is read or written, wherever the first one stopped."""
        from unittest import mock
        from theseed_server import play_admin
        from theseed_server.play import PlayError, PlayService, rfc3339
        from theseed_server.play_store import Files, StoreError
        plain, play = self.settings, self.base / "data" / "play"
        first = self.after + 0.75                                   # (kept to the second; the clock gives a fraction)
        between = {"player_id": self.a.player_id, "kind": "delete", "at": rfc3339(first + 30)}
        self.erasures.write_text(json.dumps(between) + "\n", "utf-8")
        shutil.rmtree(self.admin)                                   # (no command to drop: the deletions alone)
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        real = Files.remove

        def stuck(files, rel):
            if rel == "restore.json":
                raise PermissionError(13, "Permission denied")
            return real(files, rel)

        def at(when):
            self.settings = lambda **p: replace(plain(**p), after_restore=when).check()

        def files():
            return {p: p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()}
        for where, patch in (("the sessions", mock.patch.object(PlayService, "_save_sessions", side_effect=OSError(5, "x"))),
                             ("the commands", mock.patch.object(play_admin, "drop_commands", side_effect=OSError(5, "x"))),
                             ("a deletion", mock.patch.object(PlayService, "delete_actions",
                                                              side_effect=PlayError(500, "delete_incomplete", "x"))),
                             ("the marker", mock.patch.object(Files, "remove", stuck))):
            with self.subTest(where):
                shutil.rmtree(self.base / "data")
                shutil.copytree(kept, self.base / "data")
                self.erasures.write_text(json.dumps(between) + "\n", "utf-8")     # (a deletion done again is noted too)
                at(first)
                with patch, self.assertRaises(StoreError):
                    self.start()
                before = files()
                for other in (first + 60, first - 60, first + 1):
                    at(other)
                    with self.assertRaises(StoreError) as caught:
                        self.start()
                    self.assertIn(f"--after-restore {rfc3339(first)}", str(caught.exception))
                    self.assertEqual(files(), before)
                # the same time, as the message says it or as it was given, with its fraction
                at(first if where in ("the commands", "the marker") else float(int(first)))
                with mock.patch.object(PlayService, "delete_actions", autospec=True,
                                       side_effect=PlayService.delete_actions) as deleted:
                    self.start()
                self.assertTrue(deleted.called)                     # what was deleted between the two is done again
                self.assertFalse((play / "restore.json").exists())
                self.stopper()

    def test_a_deletion_in_the_second_the_backup_began_is_done_again(self):
        """The log keeps whole seconds: one at half past is written as the full second before it."""
        from unittest import mock
        from theseed_server.play import PlayService, rfc3339
        self.erasures.write_text(json.dumps({"player_id": self.a.player_id, "kind": "delete",
                                             "at": rfc3339(self.after + 0.9)}) + "\n", "utf-8")
        plain = self.settings
        self.settings = lambda **p: replace(plain(**p), after_restore=self.after + 0.4).check()
        with mock.patch.object(PlayService, "delete_actions") as deleted:
            self.start()
        self.assertEqual(deleted.call_count, 1)

    def test_a_marker_that_cannot_be_read_refuses_the_start_with_the_option_too(self):
        """What time it kept is not known, so none may be taken for it: it is put right, or the backup put back again."""
        from unittest import mock
        from theseed_server import play_store
        from theseed_server.play_store import StoreError
        marker = self.base / "data" / "play" / "restore.json"
        real = play_store.kind_beneath

        def looked(root, rel):
            if rel == "restore.json":
                raise PermissionError(13, "Permission denied", str(marker))
            return real(root, rel)
        for held in (b"{", b"[]", b'{"since": 5}', b'{"since": "yesterday"}', b"{}", None):
            with self.subTest(held):
                if held is not None:
                    marker.write_bytes(held)
                before = {p: p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()}
                patch = mock.patch.object(play_store, "kind_beneath", looked if held is None else real)
                with patch, self.assertRaises(StoreError) as caught:
                    self.start()
                for word in ("<data>/play/restore.json", "put the whole backup back"):
                    self.assertIn(word, str(caught.exception))
                self.assertNotIn(str(self.base), str(caught.exception))
                self.assertEqual({p: p.read_bytes() for p in before}, before)
                marker.unlink(missing_ok=True)
        self.start()

    def test_without_the_directory_there_is_no_command(self):
        shutil.rmtree(self.admin)
        self.start()
        self.assertIn("0 operator command(s) put back dropped", self.log.getvalue())

    def test_a_deletion_that_cannot_be_done_again_is_said_by_its_line_in_the_erasure_log(self):
        from unittest import mock
        from theseed_server.play import PlayError, PlayService, rfc3339
        lines = [{"player_id": "p_" + "0" * 20, "kind": "delete"}, {"player_id": self.a.player_id, "kind": "delete"}]
        self.erasures.write_text("".join(json.dumps(dict(e, at=rfc3339(self.after))) + "\n" for e in lines), "utf-8")
        from theseed_server.play_store import StoreError
        with mock.patch.object(PlayService, "delete_actions", side_effect=PlayError(500, "delete_incomplete", "x")):
            with self.assertRaises(StoreError) as caught:
                self.start()
        self.assertIn("the delete on line 2 of play.erasure_log could not be done again (delete_incomplete)",
                      str(caught.exception))
        self.assertNotIn(self.a.player_id, str(caught.exception) + self.log.getvalue())


# --------------------------------------------------------------------------- the retention of set-aside copies (§2.12)


class SweepBelowQuarantine(BelowQuarantine):
    def test_a_directory_that_cannot_be_looked_at_is_logged_and_swept_the_next_time(self):
        from unittest import mock
        from theseed.fs import access
        from theseed_server import play_store
        a = self.with_a_copy_set_aside()
        self.clock[0] += 31 * 86400
        real_kind, real_scan = access.kind_beneath, access.scan_beneath

        def failing(real):
            def run(root, parts, *more):
                if "quarantine" in str(parts):
                    raise PermissionError(13, "Permission denied", str(self.quarantine / a.player_id))
                return real(root, parts, *more)
            return run
        for patches in ([mock.patch.object(access, "kind_beneath", failing(real_kind)),
                         mock.patch.object(play_store, "kind_beneath", failing(real_kind))],
                        [mock.patch.object(access, "scan_beneath", failing(real_scan))]):
            self.log.truncate(0)
            for patch in patches:
                patch.start()
            try:
                self.service.sweep_retention()
            finally:
                for patch in patches:
                    patch.stop()
            self.assertEqual(self.log.getvalue().count("the set-aside records could not be listed: PermissionError"), 1)
            self.assertNotIn(a.player_id, self.log.getvalue())
            self.assertEqual(len(list(self.quarantine.iterdir())), 1)
        self.log.truncate(0)
        self.service.sweep_retention()
        self.assertEqual(list(self.quarantine.iterdir()), [])
        shutil.rmtree(self.quarantine)
        self.service.sweep_retention()                              # not there: nothing to say
        self.assertNotIn("set-aside", self.log.getvalue())


# --------------------------------------------------------------------------- what a world event tells before the turn (§2.10)


class AnnouncedBeforeTheEnd(EndsRefused):
    def test_an_announcement_is_the_same_whoever_caused_it_and_says_nothing_of_them(self):
        """The world's public change may be read before the turn that made it is told (accepted: the world is one).
        What is read is the event alone: byte for byte the same for two different players causing it."""
        seen = []
        for user, name, before in (("1001", "阿石", 0), ("1002", "小滿", 2)):
            shutil.rmtree(self.base / "data", True)
            self.start()
            actor, reader = self.player(user, name), self.player("1009", "旁觀者")
            for _ in range(before):                                 # (another number of turns behind them)
                self.play_turn(actor, "#look 看看")
            works = self.refuse_ends(actor)
            turn_id = self.act(actor, "#bell 敲鐘")[3]["turn"]["id"]
            self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].ended))
            self.assertEqual(self.turn(actor, turn_id)["status"], "running")
            world = reader.call("GET", "/play/v1/world")[3]["world"]
            items = reader.call("GET", "/play/v1/announcements")[3]
            self.assertEqual([set(i) for i in items["items"]], [{"id", "at", "kind", "text"}])
            self.assertEqual([set(i) for i in world["highlights"]], [{"id", "at", "text"}])
            said = json.dumps([world, items], ensure_ascii=False)
            rec = self.service.turn_index[turn_id].rec
            for secret in (actor.player_id, name, user, "旅人", turn_id, rec["request_id"], rec["commit_mark"], "敲鐘",
                           "玩家", "harbor_bell_rung"):
                self.assertNotIn(secret, said)
            kept = (self.base / "data" / "play" / "announcements.json").read_text("utf-8")
            self.assertNotIn(actor.player_id, kept)
            seen.append(({k: v for k, v in world.items() if k != "world_id"}, items))
            works()
            self.wait_turn(actor, turn_id)
            self.stopper()
        self.assertEqual(seen[0], seen[1])


# --------------------------------------------------------------------------- memory a consolidation left out (RFC-0003 §2.3)


class MemoryLeftOut(AlignCase):
    NPC = "npc-harbor-keeper"

    def damage(self, client) -> Path:
        """The player's group of the NPC's memory made one that cannot be read; the way back."""
        ledger = self.base / "data" / "play" / "world" / "memory" / self.NPC / "players" / client.player_id / "events.jsonl"
        kept = ledger.with_name("kept")
        ledger.rename(kept)
        ledger.mkdir()
        return kept

    def said(self) -> list[str]:
        return [line for line in self.log.getvalue().splitlines() if "consolidation" in line]

    def test_the_log_says_which_npc_how_many_groups_and_why_and_never_whose(self):
        self.start()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        for client in (a, b, c):
            self.assertEqual(self.play_turn(client, "#secret 說悄悄話")["status"], "committed")
        kept = [self.damage(client) for client in (a, b)]
        self.service.world.advance_clock(24 * 60)
        self.assertEqual(self.play_turn(c, "#look 看看")["status"], "committed")
        [line] = self.said()
        self.assertIn(f"{self.NPC}: 2 group(s) of memory were left out of a consolidation", line)
        self.assertRegex(line, r"\((OSError|IsADirectoryError|MemoryRuleError)\)")
        for client, name in ((a, "阿石"), (b, "小滿"), (c, "阿木")):
            self.assertNotIn(client.player_id, line)
            self.assertNotIn(name, line)
        self.assertNotIn(str(self.base), line)
        self.play_turn(b, "#look 看看")                              # the day is done: no line for every turn
        self.assertEqual(len(self.said()), 1)
        for path in kept:
            (path.parent / "events.jsonl").rmdir()
            path.rename(path.parent / "events.jsonl")
        self.service.world.advance_clock(24 * 60)
        self.assertEqual(self.play_turn(c, "#look 看看")["status"], "committed")
        self.assertEqual(len(self.said()), 1)                       # readable again: nothing left out

    def test_an_npc_whose_whole_memory_cannot_be_consolidated_is_said_too(self):
        """Before the turn (it cannot be computed) or after it (it cannot be written): the class alone, and once."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        memory = self.service.world.memory
        for name in ("prepare_consolidation", "commit_consolidation"):
            with self.subTest(name):
                self.log.truncate(0)
                self.play_turn(a, "#secret 說悄悄話")
                self.service.world.advance_clock(24 * 60)

                def failing(*args, **kw):
                    raise PermissionError(13, "Permission denied", f"/x/players/{a.player_id}")
                setattr(memory, name, failing)
                self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
                delattr(memory, name)
                [line] = self.said()
                self.assertIn(f"{self.NPC}: none of its memory was consolidated (PermissionError)", line)
                for secret in (a.player_id, b.player_id, "阿石", "小滿"):
                    self.assertNotIn(secret, line)

    def test_a_disk_that_refuses_them_all_does_not_flood_the_log(self):
        from theseed_server.play import NOTES_LOGGED
        self.start()
        self.service._log_memory_left_out([(f"npc-{n}\n", ("OSError", "OSError", "TimeoutError")) for n in range(50)])
        self.assertEqual(len(self.said()), NOTES_LOGGED + 1)
        self.assertIn("3 group(s) of memory were left out of a consolidation (OSError, TimeoutError)", self.said()[0])
        self.assertIn("30 more NPC(s)", self.said()[-1])
        self.service._log_memory_left_out([("npc-a", ("OSError",))] * 19, [("npc-b", "OSError")] * 2)     # together
        self.assertEqual(len(self.said()), 2 * (NOTES_LOGGED + 1))


# --------------------------------------------------------------------------- NPCs without a persona file (§2.13)


class NpcMemoryTier(AlignCase):
    """`play.npc_memory_tier`: the tier of the NPCs of the pack that have no persona file. The core's rule stands without
    it (no persona: AMBIENT, nothing remembered)."""

    NPC = "npc-harbor-keeper"

    def setUp(self):
        super().setUp()
        self.pack = self.base / "pack"
        shutil.copytree(test_play.PACK, self.pack)
        self.persona = self.pack / "zones" / "zone-a" / "personas" / f"{self.NPC}.md"
        self.persona_text = self.persona.read_text("utf-8")
        shutil.rmtree(self.persona.parent)
        plain = self.settings
        self.settings = lambda **play: replace(plain(**play), root=self.pack).check()
        self.memory = self.base / "data" / "play" / "world" / "memory"
        self.asked = []
        real = self.model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            self.asked.append(json.dumps(messages, ensure_ascii=False))
            return real(messages, schema, name, temperature)
        self.model.chat_json = chat_json

    def write_persona(self, tier: str) -> None:
        self.persona.parent.mkdir(exist_ok=True)
        self.persona.write_text(self.persona_text.replace('"COMPANION"', f'"{tier}"'), "utf-8")

    def also_in_zone_b(self) -> None:
        there = self.pack / "zones" / "zone-b" / "npcs"
        there.mkdir()
        shutil.copy(self.pack / "zones" / "zone-a" / "npcs" / f"{self.NPC}.md", there)

    def files(self) -> dict[str, bytes]:
        return {p.relative_to(self.memory).as_posix(): p.read_bytes() for p in self.memory.rglob("*") if p.is_file()}

    def left_of(self, client) -> list[str]:
        """What a deletion left that is named after a player: nothing (but, off the posix backend, an empty lock file)."""
        return [name for name, data in self.files().items() if client.player_id in name
                and (os.name == "posix" or data or not name.endswith("/.lock"))]

    def ask(self, client, action: str) -> str:
        """Everything the models were asked for one turn."""
        self.asked.clear()
        self.assertEqual(self.play_turn(client, action)["status"], "committed")
        return "\n".join(self.asked)

    SAID = "#secret 我告訴船家：鑰匙藏在井邊的陶罐裡"

    def test_without_it_an_npc_without_a_persona_remembers_nothing(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, self.SAID)
        self.service.delete_actions(a.player_id)                    # (so the dialogue history says nothing of it)
        self.assertNotIn("陶罐", self.ask(a, "#secret 我又來找船家"))
        self.assertEqual(self.files(), {})

    def test_with_it_the_npc_remembers_each_player_alone(self):
        for tier, place in (("COMPANION", self.NPC), ("VENDOR", f"zones/zone-a/{self.NPC}")):
            with self.subTest(tier):
                shutil.rmtree(self.base / "data", True)
                self.start(npc_memory_tier=tier)
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                self.play_turn(a, self.SAID)
                self.assertIn("陶罐", self.files()[f"{place}/players/{a.player_id}/events.jsonl"].decode())
                self.service.world.trim_history(a.player_id, keep=0)          # the dialogue gone, the memory not
                self.assertNotIn("陶罐", self.ask(b, "#secret 我問船家鑰匙在哪"))
                self.assertIn("陶罐", self.ask(a, "#secret 我問船家鑰匙在哪"))
                self.service.world.advance_clock(24 * 60)
                self.assertNotIn("陶罐", self.ask(b, "#secret 我再問船家鑰匙在哪"))
                self.assertGreater(self.service.delete_actions(a.player_id)["memories"], 0)
                self.assertNotIn("陶罐".encode(), b"".join(self.files().values()))
                self.assertFalse(self.left_of(a))
                self.assertTrue(any(b.player_id in name for name in self.files()))
                self.stopper()

    def test_turned_on_off_and_on_over_one_save(self):
        """Off, what was remembered stays where it is and nobody reads it; a deletion still takes it, and on again the
        NPC remembers it."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(a, "#look 看看")
        self.restart(npc_memory_tier="COMPANION")
        for client in (a, b):
            self.play_turn(client, self.SAID)
            self.service.world.trim_history(client.player_id, keep=0)
        kept = self.files()
        self.assertTrue(kept)
        self.restart()
        self.assertNotIn("陶罐", self.ask(a, "#secret 我問船家鑰匙在哪"))
        self.service.world.advance_clock(24 * 60)
        self.play_turn(b, "#look 看看")
        self.service.sweep_retention()
        self.assertEqual(self.files(), kept)
        self.assertGreater(self.service.delete_actions(b.player_id)["memories"], 0)
        self.assertFalse(self.left_of(b))
        self.service.world.trim_history(a.player_id, keep=0)
        self.restart(npc_memory_tier="COMPANION")
        self.assertIn("陶罐", self.ask(a, "#secret 我問船家鑰匙在哪"))
        self.service.world.trim_history(a.player_id, keep=0)
        self.restart(npc_memory_tier="VENDOR")                      # another place: what is in the first is not read
        self.assertNotIn("陶罐", self.ask(a, "#secret 我問船家鑰匙在哪"))
        self.assertIn(f"zones/zone-a/{self.NPC}/players/{a.player_id}/events.jsonl", self.files())
        self.service.delete_actions(a.player_id)                    # ... and a deletion reaches both
        self.assertNotIn("陶罐".encode(), b"".join(self.files().values()))
        self.assertFalse(self.left_of(a))

    def test_a_persona_says_the_tier_of_its_npc_in_every_zone(self):
        self.also_in_zone_b()
        for persona, default in (("COMPANION", "VENDOR"), ("COMPANION", "COMPANION"), ("AMBIENT", "COMPANION"),
                                 ("WORLD_UNIQUE", "VENDOR")):
            with self.subTest(persona=persona, default=default):
                shutil.rmtree(self.base / "data", True)
                self.write_persona(persona)
                self.start(npc_memory_tier=default)
                a = self.player("1001", "阿石", "zone-b")
                self.play_turn(a, self.SAID)
                self.assertEqual(self.service.world.memory.policy.tier(self.NPC), persona)
                self.assertEqual(any(n.startswith(f"{self.NPC}/players/") for n in self.files()), persona != "AMBIENT")
                self.assertFalse(any(n.startswith("zones/") for n in self.files()))
                self.stopper()

    def test_a_setting_taken_away_never_keeps_the_world_from_opening(self):
        """An NPC of two zones with a persona in one: its persona's tier is its tier in both, whatever the setting says
        and without it, over one save, and what it remembers is there each time."""
        self.write_persona("COMPANION")
        self.also_in_zone_b()
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, self.SAID)
        self.service.world.trim_history(a.player_id, keep=0)
        for tier in (None, "COMPANION", "VENDOR", None):
            with self.subTest(tier):
                self.restart(**({"npc_memory_tier": tier} if tier else {}))
                self.assertEqual(self.service.world.memory.policy.tier(self.NPC), "COMPANION")
                for zone in ("zone-b", "zone-a"):
                    self.service.move_player(a.player_id, zone)
                    self.assertIn("陶罐", self.ask(a, "#secret 我問船家鑰匙在哪"))
                    self.service.world.trim_history(a.player_id, keep=0)
                self.assertFalse(any(n.startswith("zones/") for n in self.files()))

    def test_what_is_refused_is_refused_with_the_setting_or_without_it(self):
        """Two personas of one NPC that differ, and a VENDOR of two zones: the NPC is named, and the setting only when it
        is there."""
        from theseed_server.play_store import StoreError
        self.also_in_zone_b()
        for here, there, said in (("COMPANION", "WORLD_UNIQUE", "the tier COMPANION in one zone and WORLD_UNIQUE in another"),
                                  ("VENDOR", None, "zone-a and zone-b")):
            self.write_persona(here)
            other = self.pack / "zones" / "zone-b" / "personas" / f"{self.NPC}.md"
            shutil.rmtree(other.parent, True)
            if there is not None:
                other.parent.mkdir()
                other.write_text(self.persona_text.replace('"COMPANION"', f'"{there}"'), "utf-8")
            for tier in (None, "COMPANION", "VENDOR"):
                with self.subTest(here=here, there=there, tier=tier), self.assertRaises(StoreError) as caught:
                    self.start(**({"npc_memory_tier": tier} if tier else {}))
                self.assertIn(self.NPC, str(caught.exception))
                self.assertIn(said, str(caught.exception))
                self.assertEqual("npc_memory_tier" in str(caught.exception), tier is not None)
                self.assertNotIn("None", str(caught.exception))

    def test_default_tiers_need_distinct_memory_directories(self):
        from types import SimpleNamespace
        from theseed_server.play import PlayService
        from theseed_server.play_store import StoreError

        for tier, names in (("VENDOR", (("CON", "one"),)), ("VENDOR", ((None, "one"),)),
                            ("VENDOR", (("zone-a", "one"), ("Zone-A", "two"))),
                            ("COMPANION", (("a", "Keeper"), ("b", "keeper"))),
                            ("WORLD_UNIQUE", (("a", "keeper"), ("b", "Keeper")))):
            zones = {zid or "fallback": SimpleNamespace(env={"zone_id": zid}, personas=[], npcs=[SimpleNamespace(id=npc)])
                     for zid, npc in names}
            service = SimpleNamespace(cfg=SimpleNamespace(npc_memory_tier=None), zones=zones, zone_order=sorted(zones))
            with self.subTest(tier=tier, names=names):
                self.assertEqual(PlayService._npc_tiers(service), {})
                service.cfg.npc_memory_tier = tier
                with self.assertRaisesRegex(StoreError, "play.npc_memory_tier"):
                    PlayService._npc_tiers(service)

    def test_a_vendor_in_two_zones_refuses_the_start_and_says_which(self):
        from theseed_server.play_store import StoreError
        self.also_in_zone_b()
        self.start(npc_memory_tier="COMPANION")                     # shared by its zones: fine
        self.stopper()
        before = {p: p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()}
        with self.assertRaises(StoreError) as caught:
            self.start(npc_memory_tier="VENDOR")
        for word in ("play.npc_memory_tier is VENDOR", self.NPC, "zone-a and zone-b"):
            self.assertIn(word, str(caught.exception))
        self.assertEqual({p: p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()}, before)

    def test_the_reopened_world_keeps_it(self):
        from theseed.session.shared import WorldNeedsReopen
        self.start(npc_memory_tier="COMPANION")
        a = self.player("1001", "阿石")
        first = self.service.world
        self.service._world_failed(WorldNeedsReopen("x"))
        self.assertTrue(wait_for(lambda: self.service.world is not first and self.service.world_down is None))
        self.play_turn(a, self.SAID)
        self.assertTrue(self.files())

    def test_the_setting_takes_two_tiers_alone(self):
        from theseed_server.settings import play_from_config
        self.assertIsNone(PlaySettings().npc_memory_tier)
        for good in ("COMPANION", "VENDOR"):
            self.assertEqual(play_from_config({"npc_memory_tier": good}).check().npc_memory_tier, good)
        for bad in ("AMBIENT", "WORLD_UNIQUE", "QUEST_GIVER", "companion", ""):
            with self.subTest(bad), self.assertRaises(ValueError) as caught:
                play_from_config({"npc_memory_tier": bad}).check()
            self.assertIn("COMPANION or VENDOR", str(caught.exception))
        with self.assertRaises(ValueError):
            play_from_config({"npc_memory_tier": None})


# --------------------------------------------------------------------------- a flag the planner may not propose


class PlannedAgain(AlignCase):
    def test_the_turn_goes_on_without_a_flag_and_the_log_says_the_plan_was_made_again(self):
        """The model's mistake, not the player's: no void, no flag, one line of codes and ids."""
        self.start()
        a = self.player("1001", "阿石")
        self.model.scripts["#early"] = (test_play.plan("訊息送到了", [], ["tide_message_delivered"]),
                                        test_play.scene("石頭上只有水痕。"))
        turn = self.play_turn(a, "#early 我把銅盤對上潮時石")
        self.assertEqual((turn["status"], turn["state"]["flags"]), ("committed", []))
        self.assertEqual(self.model.count("#early"), 3)
        said = [line for line in self.log.getvalue().splitlines() if "planned again" in line]
        self.assertEqual(len(said), 1)
        self.assertRegex(said[0], rf"a turn was planned again: plan_flag \(turn {turn['id']}, request r_\w+, zone zone-a\)$")
        self.assertNotIn("written again", self.log.getvalue())
        for secret in (a.player_id, "阿石", "tide_message", "銅盤"):
            self.assertNotIn(secret, said[0])


# --------------------------------------------------------------------------- a quota taken and not settled (§2.5, §2.8)


class QuotaOverARestart(AlignCase):
    """quota.json is written before the record of what took the quota, and once more to give it back: whichever of the two
    writes is missing, the next start puts the count right by the records, once."""

    KINDS = ("turns", "support")

    def begin(self, kind: str):
        from theseed_server.settings import RateLimits
        shutil.rmtree(self.base / "data", True)
        self.kind, self.support = kind, test_play.EchoSupport()
        self.play_overrides = {"rate_limits": RateLimits(enabled=True)}
        self.start()
        return self.player("1001", "阿石")

    def left(self, client) -> int:
        limits = client.call("GET", "/play/v1/session")[3]["session"]["limits"]
        return limits["turns_per_day"] - limits["turns_remaining_today"] if self.kind == "turns" \
            else limits["support_per_day"] - limits["support_remaining_today"]

    def send(self, client):
        if self.kind == "turns":
            return self.act(client, "#look 看看")
        return client.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "你好"})

    def done(self, client) -> None:
        """One more, to its end."""
        status, _, _, body = self.send(client)
        self.assertEqual(status, 202, body)
        if self.kind == "turns":
            self.assertEqual(self.wait_turn(client, body["turn"]["id"])["status"], "committed")
        else:
            self.assertEqual(self.wait_message(client, body["message"]["id"])["status"], "answered")

    def failing(self, *rules):
        """`Files.write`/`write_bytes` of a path fail where one of `rules` ((prefix, the write's number from 1)) says so."""
        files, counts = self.service.files, {}
        write, write_bytes = files.write, files.write_bytes

        def judged(real):
            def run(rel, *more):
                for prefix, first in rules:
                    if rel.startswith(prefix):
                        counts[prefix] = counts.get(prefix, 0) + 1
                        if counts[prefix] >= first:
                            raise OSError(28, "No space left on device")
                return real(rel, *more)
            return run
        files.write, files.write_bytes = judged(write), judged(write_bytes)

    def quota(self) -> dict:
        return json.loads((self.base / "data" / "play" / "quota.json").read_text("utf-8"))

    def test_the_record_and_the_giving_back_both_fail(self):
        for kind in self.KINDS:
            with self.subTest(kind):
                a = self.begin(kind)
                self.done(a)
                self.failing((f"{kind}/", 1), ("quota.json", 2))
                self.assert_error(self.send(a), 503, "server_busy")
                self.assertEqual(self.left(a), 1)                    # right in memory ...
                self.assertEqual(self.quota()["counts"][a.player_id][kind], 2)     # ... and not on the disk
                for _ in range(3):                                  # given back once, however often it starts
                    self.restart()
                    self.assertEqual(self.left(a), 1)
                self.assertEqual(self.quota()["counts"][a.player_id][kind], 1)
                self.done(a)
                self.assertEqual(self.left(a), 2)
                self.stopper()

    def test_a_stop_between_the_two_writes(self):
        for kind in self.KINDS:
            with self.subTest(kind):
                a = self.begin(kind)
                self.done(a)
                self.stopper()
                [path] = (self.base / "data" / "play" / kind).iterdir()
                newest = json.loads(path.read_bytes())[{"turns": "turns", "support": "messages"}[kind]][-1]
                data = self.quota()                                 # one more counted, and the process gone before its record
                data["counts"][a.player_id][kind] += 1
                data["open"] = {("t_" if kind == "turns" else "m_") + "f" * 24:
                                [a.player_id, kind, data["counts"][a.player_id]["day"]],
                                newest["id"]: [a.player_id, kind, data["counts"][a.player_id]["day"]]}
                (self.base / "data" / "play" / "quota.json").write_text(json.dumps(data), "utf-8")
                for _ in range(2):
                    self.start()
                    self.assertEqual(self.left(a), 1)                # the one without a record, and not the one with one
                    self.stopper()
                self.assertEqual(self.quota().get("open", {}), {})

    def test_what_is_written_when_it_is_taken_is_what_the_next_start_needs(self):
        """(no made-up file) The write of quota.json, then nothing more: the process is gone."""
        for kind in self.KINDS:
            with self.subTest(kind):
                a = self.begin(kind)
                self.done(a)
                self.failing((f"{kind}/", 1), ("quota.json", 2))
                self.assert_error(self.send(a), 503, "server_busy")
                gone = (self.base / "data" / "play" / "quota.json").read_bytes()
                self.stopper()
                (self.base / "data" / "play" / "quota.json").write_bytes(gone)
                self.assertEqual(len(json.loads(gone)["open"]), 1)
                self.start()
                self.assertEqual(self.left(a), 1)
                self.stopper()

    def test_a_voided_turn_whose_giving_back_was_not_written(self):
        a = self.begin("turns")
        self.model.scripts["#bad"] = (test_play.plan("x", ["沒有這個人"]), test_play.scene("x"))
        self.failing(("quota.json", 2))
        turn = self.wait_turn(a, self.act(a, "#bad 走走")[3]["turn"]["id"])
        self.assertEqual(turn["error"]["code"], "rule_violation")
        self.assertIsNone(json.loads(self.turns_file(a).read_text("utf-8"))["turns"][-1]["quota"])
        self.assertEqual(self.quota()["counts"][a.player_id]["turns"], 1)
        for _ in range(2):
            self.restart()
            self.assertEqual(self.left(a), 0)
        self.assertEqual(self.quota()["counts"][a.player_id]["turns"], 0)

    def test_a_failed_message_whose_giving_back_was_not_written(self):
        a = self.begin("support")
        self.support.answer = lambda *args: (_ for _ in ()).throw(RuntimeError("x"))
        self.failing(("quota.json", 2))
        body = self.send(a)[3]
        self.assertEqual(self.wait_message(a, body["message"]["id"])["status"], "failed")
        for _ in range(2):
            self.restart()
            self.assertEqual(self.left(a), 0)

    def test_nothing_is_given_back_to_another_day(self):
        for kind in self.KINDS:
            with self.subTest(kind):
                a = self.begin(kind)
                self.failing((f"{kind}/", 1), ("quota.json", 2))
                self.assert_error(self.send(a), 503, "server_busy")
                self.stopper()
                self.clock[0] += 86400
                self.start()
                a = self.login("1001")
                self.done(a)
                self.assertEqual(self.left(a), 1)
                self.restart()
                self.assertEqual(self.left(a), 1)
                self.stopper()
                data = self.quota()                                 # yesterday's, met beside today's count
                data["open"] = {"t_" + "e" * 24: [a.player_id, kind, "2020-01-01"]}
                (self.base / "data" / "play" / "quota.json").write_text(json.dumps(data), "utf-8")
                self.start()
                self.assertEqual((self.left(a), self.quota()["open"]), (1, {}))
                self.stopper()

    def test_records_deleted_give_nothing_back(self):
        """A deletion, a reset and a retention sweep take the records away: what they counted stays counted."""
        for kind in self.KINDS:
            for how in ("delete", "reset"):
                if (kind, how) == ("support", "reset"):
                    continue                                        # (a reset keeps the conversation)
                with self.subTest(kind, how=how):
                    a = self.begin(kind)
                    self.done(a)
                    self.done(a)
                    if how == "delete":
                        self.service.delete_actions(a.player_id)
                    else:
                        self.service.reset_character(a.player_id)
                    for _ in range(2):
                        self.restart()
                        self.assertEqual(self.left(a), 2)
                    self.stopper()

    def test_a_deletion_settles_the_quota_first_or_is_not_done(self):
        from theseed_server.play import PlayError
        for kind in self.KINDS:
            with self.subTest(kind):
                a = self.begin(kind)
                self.done(a)
                self.failing(("quota.json", 1))
                with self.assertRaises(PlayError) as caught:
                    self.service.delete_actions(a.player_id)
                self.assertEqual(caught.exception.code, "delete_incomplete")
                self.assertIn("quota", caught.exception.message)
                self.restart()
                self.assertEqual(self.left(a), 1)
                self.service.delete_actions(a.player_id)
                self.restart()
                self.assertEqual(self.left(a), 1)
                self.stopper()

    def test_a_reset_a_start_finishes_gives_nothing_back(self):
        """The records go while the world opens, before the start came to the quota."""
        a = self.begin("turns")
        self.done(a)
        real = self.service.files.write_bytes

        def stuck(rel, payload):
            if rel.startswith("turns/"):
                raise OSError(5, "Input/output error")
            return real(rel, payload)
        self.service.files.write_bytes = stuck
        with self.assertRaises(Exception):
            self.service.reset_character(a.player_id)
        for _ in range(2):
            self.restart()
            self.assertEqual(json.loads(self.turns_file(a).read_text("utf-8"))["turns"], [])
            self.assertEqual(self.left(a), 1)

    def test_a_damaged_record_gives_nothing_back(self):
        """What it held is not known: it is set aside, and nobody gains a turn by it."""
        for kind in self.KINDS:
            with self.subTest(kind):
                a = self.begin(kind)
                self.done(a)
                self.stopper()
                (self.base / "data" / "play" / kind / f"{a.player_id}.json").write_bytes(b"{")
                self.start()
                self.assertEqual(self.left(a), 1)
                self.stopper()

    def test_a_turn_interrupted_by_a_stop_is_given_back_once(self):
        a = self.begin("turns")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        data = {p: p.read_bytes() for p in (self.base / "data" / "play").glob("*") if p.is_file() and p.name != "server.lock"}
        record = self.turns_file(a).read_bytes()
        release.set()
        self.stopper()
        for path, held in data.items():                             # the process gone while the turn ran
            path.write_bytes(held)
        self.turns_file(a).write_bytes(record)
        shutil.rmtree(self.base / "data" / "play" / "world")        # (its turn was committed at the stop, or was not)
        for _ in range(2):
            self.start()
            self.assertEqual(self.left(a), 0)
            self.stopper()
        self.start()
        self.assertEqual(self.service.turn_index[turn_id].rec["error"]["code"], "server_restarted")

    def test_a_file_of_before_the_list_was_kept_and_one_out_of_shape(self):
        from theseed_server.play_store import StoreError
        a = self.begin("turns")
        self.done(a)
        self.stopper()
        path = self.base / "data" / "play" / "quota.json"
        counts = self.quota()["counts"]
        path.write_text(json.dumps({"counts": counts}), "utf-8")
        self.start()
        self.assertEqual(self.left(a), 1)
        self.stopper()
        for wrong in ([], {"t_x": 1}, {"t_x": [a.player_id, "turns"]}, {"t_x": [a.player_id, "votes", "2027-01-15"]}):
            path.write_text(json.dumps({"counts": counts, "open": wrong}), "utf-8")
            with self.subTest(wrong), self.assertRaises(StoreError) as caught:
                self.start()
            self.assertIn("quota.json is not the play API's record", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
