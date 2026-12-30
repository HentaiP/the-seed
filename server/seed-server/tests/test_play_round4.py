#!/usr/bin/env python3
"""The play API (RFC-0004) after its fourth review: the retention sweep
never trims a turn committed between its count and its trim; a stop waits for a travel's writes and starts no new
one; and the review's minor points (a move's intent mended before the travel gate is judged, an earlier turn timer
that fires all the same, the forwarded-address warning, the client of an Origin refusal, service records of the
wrong shape).

    python server/seed-server/tests/test_play_round4.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import DAY, PlayCase  # noqa: E402


def wait_for(condition, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------------- an offered action is a hint


# --------------------------------------------------------------------------- the retention sweep and a new turn


class RetentionRaceTests(PlayCase):
    def start_past_the_period(self):
        """A player whose one turn (zone-a, day 0) is past a 30-day period: what a sweep then counts keeps nothing."""
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        old = self.play_turn(a, "#lit 點燈")["narration"]
        self.clock[0] += 31 * DAY
        return self.login("1001"), old

    def assert_new_turn_kept(self, a, new: str, old: str):
        state = self.service.world.players[a.player_id]
        self.assertEqual(len(state.history), 2)
        self.assertEqual(state.history[-1]["content"], new)
        self.assertEqual(state.last_replies.get("zone-a"), new[-len(state.last_replies.get("zone-a", "")):])
        raw = (self.base / "data" / "play" / "world" / "players" / f"{a.player_id}.json").read_text("utf-8")
        self.assertIn(new.splitlines()[0][:30], raw)
        self.assertNotIn(old.splitlines()[0][:30], raw)

    def test_a_turn_committed_between_the_count_and_the_trim_is_never_trimmed(self):
        """Two threads: the sweep counts (keep nothing: the only turn is past the period), and before it trims, a new
        turn of the player is sent and started on its own thread. The turn waits for the trim (the sweep holds the
        player meanwhile, round 5) and then commits; nothing of it is trimmed by counts that leave it out; the next
        sweep forgets the old turn and keeps the new one."""
        a, old = self.start_past_the_period()
        service = self.service
        real_trim = service._trim
        played = {}

        def trim(pid, *args):
            if pid == a.player_id and "turn" not in played:
                status, _, _, body = self.act(a, "#look 看看")         # between the sweep's two steps
                self.assertEqual(status, 202, body)
                played["turn"] = body["turn"]["id"]
                self.wait_turn(a, played["turn"], statuses=("running", "committed", "voided"))
            return real_trim(pid, *args)
        service._trim = trim
        sweeping = threading.Thread(target=service.sweep_retention)
        sweeping.start()
        sweeping.join(30)
        self.assertFalse(sweeping.is_alive())
        new = self.wait_turn(a, played["turn"])
        self.assertEqual(new["status"], "committed")
        self.assertEqual(self.service.world.players[a.player_id].history[-1]["content"], new["narration"])
        service._trim = real_trim
        service.sweep_retention()
        self.assert_new_turn_kept(a, new["narration"], old)
        self.assertEqual(a.call("GET", f"/play/v1/turns/{new['id']}")[3]["turn"]["narration"], new["narration"])

    def test_a_sweep_while_a_turn_is_written_but_not_yet_recorded_leaves_that_player(self):
        """The world has written the player's new turn (its `act` returned) but the service has not recorded it as
        committed yet: a sweep then leaves the player alone (the counts would leave the turn out, and the world already
        holds its mark); once recorded, a sweep keeps it."""
        a, old = self.start_past_the_period()
        service = self.service
        world = service.world
        real_act = world.act
        swept = []

        def act(pid, *args, **kw):
            result = real_act(pid, *args, **kw)
            if pid == a.player_id and not swept:
                swept.append(1)
                service.sweep_retention()             # the turn's own thread, holding no lock of the service
            return result
        world.act = act
        new = self.play_turn(a, "#look 看看")
        self.assertEqual((new["status"], swept), ("committed", [1]))
        self.assertEqual(world.players[a.player_id].history[-1]["content"], new["narration"])
        world.act = real_act
        service.sweep_retention()
        self.assert_new_turn_kept(a, new["narration"], old)


# --------------------------------------------------------------------------- a stop and a travel


class StopAndTravelTests(PlayCase):
    def test_a_stop_waits_for_a_travels_writes_and_refuses_a_new_one(self):
        """A travel whose world write is under way when the stop begins: the stop waits for it (the world open, the
        data directory held), a new travel is refused 503 server_busy meanwhile, and the world is closed and the
        directory let go only once the write is done. The next start finds the player where the travel took them."""
        from types import SimpleNamespace
        from theseed_server.play import PlayError
        from theseed_server.play_admin import server_running
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        service = self.service
        world = service.world
        order = []
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        real_enter, real_close = world.enter, world.close

        def enter(pid, zone_id, **how):
            if pid == a.player_id:
                inside.set()
                go.wait(30)
            result = real_enter(pid, zone_id, **how)
            order.append(f"moved {pid}")
            return result

        def close():
            order.append("world closed")
            return real_close()
        world.enter, world.close = enter, close

        def travel():
            try:
                service.travel(a.player_id, {"zone_id": "zone-b"})
            except Exception:                     # noqa: BLE001 - what it answers after the stop is not the point
                pass
        moving = threading.Thread(target=travel, daemon=True)
        moving.start()
        self.assertTrue(inside.wait(10))
        stopping = threading.Thread(target=service.close, daemon=True)
        stopping.start()
        play_dir = SimpleNamespace(path=self.base / "data" / "play")
        self.assertTrue(wait_for(lambda: "the stop waits for a player's change" in self.log.getvalue()))
        time.sleep(0.5)
        self.assertTrue(stopping.is_alive())
        self.assertTrue(server_running(play_dir))               # the lock is still held
        self.assertEqual(order, [])
        with self.assertRaises(PlayError) as refused:
            service.travel(b.player_id, {"zone_id": "zone-b"})
        self.assertEqual((refused.exception.status, refused.exception.code), (503, "server_busy"))
        go.set()
        moving.join(15)
        stopping.join(15)
        self.assertFalse(stopping.is_alive())
        self.assertEqual(order, [f"moved {a.player_id}", "world closed"])
        self.assertFalse(server_running(play_dir))
        self.start()
        self.assertEqual(self.service.world.players[a.player_id].zone_id, "zone-b")
        self.assertEqual(self.service.world.players[b.player_id].zone_id, "zone-a")


# --------------------------------------------------------------------------- the review's minor points


class MinorRound4Tests(PlayCase):
    def four_zones(self):
        from dataclasses import replace
        from test_play_round2 import four_zone_pack
        pack = four_zone_pack(self.base)
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack)

    def failed_move(self, a, zone_id: str):
        """A move of `a` to `zone_id` whose write of the player layer fails: the player is where they were."""
        from theseed_server.play import PlayError
        save = self.service.world.save
        real = save.write_player

        def fails(data):
            save.write_player = real
            raise OSError(28, "No space left on device")
        save.write_player = fails
        with self.assertRaises(PlayError) as caught:
            self.service.move_player(a.player_id, zone_id)
        self.assertEqual(caught.exception.code, "server_busy")
        self.assertEqual(self.service.world.players[a.player_id].zone_id, "zone-a")

    def test_a_failed_move_opens_no_way_past_a_zone(self):
        """zone-a → zone-b failed. A travel to zone-c, the zone after zone-b, is refused 422: zone-b is not visited."""
        self.four_zones()
        self.start()
        a = self.player("1001", "阿石")
        self.failed_move(a, "zone-b")
        answer = a.call("POST", "/play/v1/travel", {"zone_id": "zone-c"})
        self.assert_error(answer, 422, "invalid_destination")
        self.assertEqual(self.service.world.players[a.player_id].visited, ["zone-a"])

    def test_me_after_a_failed_move_shows_the_gate_and_the_opening_as_they_were(self):
        """zone-a → zone-b failed: `/me` shows zone-b as the next zone, not visited; zone-c not offered; and zone-a's
        opening."""
        self.four_zones()
        self.start()
        a = self.player("1001", "阿石")
        self.failed_move(a, "zone-b")
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual(me["location"]["zone"], "zone-a")
        self.assertEqual(me["travel"]["destinations"], [{"zone_id": "zone-b", "name": "望潮集", "visited": False}])
        self.assertEqual((me["opening"]["zone_name"], me["state_version"]), ("石燈港", 0))

    def test_an_earlier_turn_timer_that_fires_all_the_same_does_not_void_the_turn(self):
        """A turn's time armed again (as when it reaches the world): a timer of the earlier arming that fired and
        waited for the lock meanwhile (its cancel came too late) does nothing; the current one voids it."""
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        service = self.service
        turn = service.turn_index[turn_id]
        with service.lock:
            earlier = turn.armed
            service._arm(turn)
        service._turn_timeout(turn, earlier)
        self.assertEqual(turn.status, "running")
        release.set()
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "committed")

        started, release = self.model.hold("#look")
        turn_id = self.act(a, "#look 再看看")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        turn = service.turn_index[turn_id]
        service._turn_timeout(turn, turn.armed)
        release.set()
        voided = self.wait_turn(a, turn_id)
        self.assertEqual((voided["status"], voided["error"]["code"]), ("voided", "turn_timeout"))

    def test_forwarding_through_trusted_proxies_alone_is_not_warned_of(self):
        """Every hop of X-Forwarded-For a trusted proxy: no warning that the peer is not trusted (it is); from a peer
        that is not trusted, the warning says so."""
        self.start()
        a = self.login("1001")
        a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "127.0.0.1"})
        a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "127.0.0.1, 127.0.0.1"})
        self.assertNotIn("X-Forwarded-For from a peer", self.log.getvalue())
        self.restart(trusted_proxies=())
        a = self.login("1001")
        a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertIn("X-Forwarded-For from a peer play.trusted_proxies does not list", self.log.getvalue())

    def test_an_origin_refusal_logs_the_client_behind_the_proxy(self):
        """A /play request from an origin not allowed, through a trusted proxy: 403, and its log line names the client
        X-Forwarded-For gives, not the proxy."""
        self.start()
        status = self.call("POST", "/play/v1/turns", {"action": "x"},
                           headers={"Origin": "https://elsewhere.test", "X-Forwarded-For": "203.0.113.7"})[0]
        self.assertEqual(status, 403)
        lines = [line for line in self.log.getvalue().splitlines() if " 403" in line]
        self.assertTrue(lines and "203.0.113.7 POST /play 403" in lines[-1], lines)

    def test_service_records_of_the_wrong_shape_stop_the_start_with_one_line(self):
        """state.json, announcements.json and (with the limits on) quota.json of a shape the service does not keep:
        the start stops with StoreError naming the file (the command line's one `cannot start` line), the world is
        closed and the data directory let go; put right, the server starts."""
        from types import SimpleNamespace
        from test_play import RateLimits
        from theseed_server.play_admin import server_running
        from theseed_server.play_store import StoreError
        limits = RateLimits(enabled=True)
        self.start(rate_limits=limits)
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")       # quota.json now holds a day
        self.stopper()
        play = self.base / "data" / "play"
        play_dir = SimpleNamespace(path=play)
        for name, bad in (("state.json", {"paused": "yes"}), ("state.json", []),
                          ("announcements.json", {"next": 1, "world_seq": 0}),
                          ("announcements.json", {"next": 1, "world_seq": 0, "items": [{"id": "a_1"}]}),
                          ("quota.json", {"counts": {a.player_id: {"day": "2027-01-15", "turns": "1"}}}),
                          ("quota.json", {"counts": []})):
            with self.subTest(name=name, bad=bad):
                path = play / name
                good = path.read_text("utf-8") if path.exists() else None
                path.write_text(json.dumps(bad), "utf-8")
                with self.assertRaises(StoreError) as caught:
                    self.start(rate_limits=limits)
                self.assertIn(name, str(caught.exception))
                self.assertFalse(server_running(play_dir))
                if good is None:
                    path.unlink()
                else:
                    path.write_text(good, "utf-8")
        self.start(rate_limits=limits)
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)


if __name__ == "__main__":
    unittest.main()
