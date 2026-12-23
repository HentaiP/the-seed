#!/usr/bin/env python3
"""The play API (RFC-0004) after its fifth review: the retention sweep keeps the planner history of the turns within
the period (counted by what the world says each turn added, never by the history's length), never makes a turn of the
player it trims void (the sweep leaves a player with a turn queued or in progress, and a turn sent while it trims waits
for the trim), and a stop waits for its writes; offered actions never void a turn whose narration passes (the gate
judges the narration and each choice on its own); and the review's minor points.

    python server/seed-server/tests/test_play_round5.py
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


# --------------------------------------------------------------------------- the planner history and the sweep


class PlannerRetentionTests(PlayCase):
    def test_past_32_turns_the_sweep_keeps_the_planner_history_of_the_turns_within_the_period(self):
        """33 turns in a zone with personas (the planner's record of each is kept) fill the planner history (it keeps
        the last 32 turns); 31 days later one more turn: its history grew by nothing in length. A sweep with a 30-day
        period keeps that turn's narration and its planner record (its recap and outcome too), and only those."""
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        for n in range(33):
            self.assertEqual(self.play_turn(a, f"#look 看看第{n}次")["status"], "committed")
        world = self.service.world
        self.assertEqual(len(world.players[a.player_id].planner_history), 64)
        self.clock[0] += 31 * DAY
        a = self.login("1001")
        new = self.play_turn(a, "#look 最後再看一眼")
        self.assertEqual(new["status"], "committed")
        self.assertEqual(len(world.players[a.player_id].planner_history), 64)
        self.service.sweep_retention()
        state = world.players[a.player_id]
        self.assertEqual([m["content"] for m in state.history], ["#look 最後再看一眼", new["narration"]])
        self.assertEqual(len(state.planner_history), 2)
        self.assertEqual(state.planner_history[0]["content"], "#look 最後再看一眼")
        self.assertNotEqual(state.planner_recent, "")
        self.assertIsNotNone(state.last_outcome)

    def test_a_trim_between_the_turns_start_and_its_play_never_loses_its_planner_record(self):
        """The player's layer is trimmed (all of it past the period) after the turn was started and before the world
        plays it: the turn's planner record is counted as what the world says the turn added (2), not as the
        difference of two lengths read around the trim. The next sweep keeps it."""
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#lit 點燈")
        self.play_turn(a, "#look 看看")
        self.clock[0] += 31 * DAY
        a = self.login("1001")
        world = self.service.world
        real_act = world.act
        trimmed = []

        def act(pid, *args, **kw):
            if pid == a.player_id and not trimmed:
                trimmed.append(1)
                world.trim_history(pid, keep=0)        # what a sweep counted before the turn would trim
            return real_act(pid, *args, **kw)
        world.act = act
        new = self.play_turn(a, "#look 再看看")
        world.act = real_act
        self.assertEqual((new["status"], trimmed), ("committed", [1]))
        self.assertEqual(self.service.turn_index[new["id"]].rec["planner_added"], 2)
        self.service.sweep_retention()
        state = world.players[a.player_id]
        self.assertEqual(len(state.planner_history), 2)
        self.assertEqual(state.planner_history[0]["content"], "#look 再看看")
        self.assertEqual(state.history[-1]["content"], new["narration"])


# --------------------------------------------------------------------------- the sweep and a turn, the sweep and a stop


class SweepAndTurnTests(PlayCase):
    def start_past_the_period(self):
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#lit 點燈")
        self.clock[0] += 31 * DAY
        return self.login("1001")

    def test_a_turn_sent_while_the_sweep_holds_the_player_waits_and_commits(self):
        """Two threads: the sweep holds the player in the world (its trim) when a turn of theirs is sent and started.
        The turn is never voided `internal` (the world would refuse it, PlayerBusy): it waits for the trim, then
        commits; the trim's write is done before the turn's."""
        a = self.start_past_the_period()
        service, world = self.service, self.service.world
        real_hold = world._hold_player
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        sweeper = {}

        def hold(pid):
            lock = real_hold(pid)
            if threading.current_thread() is sweeper.get("thread") and not inside.is_set():
                inside.set()
                go.wait(30)                          # the trim holds the player in the world
            return lock
        world._hold_player = hold
        sweeping = threading.Thread(target=service.sweep_retention, daemon=True)
        sweeper["thread"] = sweeping
        sweeping.start()
        self.assertTrue(inside.wait(10))
        status, _, _, body = self.act(a, "#look 看看")
        self.assertEqual(status, 202, body)
        tid = body["turn"]["id"]
        self.assertTrue(wait_for(lambda: service.turn_index[tid].status == "running"))
        time.sleep(0.5)
        self.assertEqual(service.turn_index[tid].status, "running")
        self.assertEqual(self.model.count("#look"), 0)            # it waits before the world plays it
        go.set()
        sweeping.join(15)
        self.assertFalse(sweeping.is_alive())
        turn = self.wait_turn(a, tid)
        self.assertEqual(turn["status"], "committed", turn)
        self.assertEqual(world.players[a.player_id].history[-1]["content"], turn["narration"])
        self.assertEqual(len(world.players[a.player_id].history), 2)   # the old turn trimmed, the new one kept

    def test_the_sweep_leaves_a_player_with_a_turn_queued_or_in_progress(self):
        """A turn of the player is in progress (the model holds it): a sweep trims nothing of theirs and holds them
        not at all; once it ends, the next sweep trims what is past the period."""
        a = self.start_past_the_period()
        service, world = self.service, self.service.world
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        trims = []
        real_trim = world.trim_history
        world.trim_history = lambda pid, **kw: trims.append(pid) or real_trim(pid, **kw)
        status, _, _, body = self.act(a, "#look 看看")
        self.assertEqual(status, 202, body)
        self.assertTrue(started.wait(10))
        service.sweep_retention()
        self.assertEqual(trims, [])
        self.assertEqual(getattr(service, "trimming", set()), set())
        release.set()
        turn = self.wait_turn(a, body["turn"]["id"])
        self.assertEqual(turn["status"], "committed")
        service.sweep_retention()
        self.assertEqual(trims, [a.player_id])
        self.assertEqual(len(world.players[a.player_id].history), 2)

    def test_a_stop_waits_for_a_sweeps_write(self):
        """A sweep's write of a player file is under way when the stop begins: the stop waits for it (the world open,
        the data directory held), then closes the world and lets the directory go."""
        from types import SimpleNamespace
        from theseed_server.play_admin import server_running
        a = self.start_past_the_period()
        service, world = self.service, self.service.world
        save = world.save
        real_write, real_close = save.write_player, world.close
        order = []
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        sweeper = {}

        def write_player(data):
            if threading.current_thread() is sweeper.get("thread"):
                inside.set()
                go.wait(30)
                real_write(data)
                order.append("trim written")
                return
            real_write(data)

        def close():
            order.append("world closed")
            return real_close()
        save.write_player, world.close = write_player, close
        sweeping = threading.Thread(target=service.sweep_retention, daemon=True)
        sweeper["thread"] = sweeping
        sweeping.start()
        self.assertTrue(inside.wait(10))
        stopping = threading.Thread(target=service.close, daemon=True)
        stopping.start()
        play_dir = SimpleNamespace(path=self.base / "data" / "play")
        self.assertTrue(wait_for(lambda: "the stop waits for a player's change" in self.log.getvalue()))
        time.sleep(0.3)
        self.assertTrue(stopping.is_alive())
        self.assertTrue(server_running(play_dir))
        self.assertEqual(order, [])
        go.set()
        sweeping.join(15)
        stopping.join(15)
        self.assertFalse(stopping.is_alive())
        self.assertEqual(order, ["trim written", "world closed"])
        self.assertFalse(server_running(play_dir))
        self.assertTrue(a.player_id)


# --------------------------------------------------------------------------- offered actions and the gate


class ChoiceGateTests(PlayCase):
    def test_a_blank_choice_voids_nothing(self):
        """A blank choice is dropped; the turn commits with the other two as its suggestions, at the first attempt."""
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#look 看看")
        self.assertEqual(turn["status"], "committed", turn)
        self.assertEqual(turn["suggestions"], ["往前走", "回頭"])
        self.assertTrue(turn["narration"].endswith("你可以：往前走／回頭"), turn["narration"])
        plan_, scene_ = self.model.scripts["#look"]
        self.model.scripts["#ask"] = (plan_, dict(scene_, choices=["沿著堤走", "  ", "回頭"]))
        turn = self.play_turn(a, "#ask 問問")
        self.assertEqual((turn["status"], turn["suggestions"]), ("committed", ["沿著堤走", "回頭"]), turn)
        self.assertEqual(self.model.count("#ask"), 2)              # planner and writer, no retry

    def test_choices_repeated_from_the_last_turn_do_not_make_a_new_scene_a_repeat(self):
        """Two turns whose short scenes differ offer the same long choices: the second is not judged a repeat of
        the first (the choices are no part of the comparison), and commits at the first attempt."""
        self.start()
        a = self.player("1001", "阿石")
        long = ["沿著長長的石堤一路往北走到燈塔底下再回頭看看港口", "回到港口邊的魚市看看今天的漁獲和收攤的攤販們",
                "去碼頭邊找那個補船的老人問問昨晚的潮聲是怎麼回事"]
        plan_, scene_ = self.model.scripts["#look"]
        self.model.scripts["#one"] = (plan_, dict(scene_, narration="", choices=long))
        self.model.scripts["#two"] = (plan_, dict(scene_, narration="", choices=long))
        first = self.play_turn(a, "#one 看看")
        second = self.play_turn(a, "#two 再看看")
        self.assertEqual((first["status"], second["status"]), ("committed", "committed"), second)
        self.assertEqual(second["suggestions"], long)
        self.assertEqual(self.model.count("#two"), 2)


# --------------------------------------------------------------------------- the review's minor points


class MinorRound5Tests(PlayCase):
    def test_a_failure_right_after_a_travels_hold_lets_the_player_go(self):
        """Something raises between a travel's hold of the player and its move (judging the gate): the player is let
        go all the same, so the next travel is judged (not 503 server_busy for good) and moves them."""
        from theseed_server.play import PlayError
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        real_view = service._travel_view
        calls = []

        def view(state):
            if not calls:
                calls.append(1)
                raise RuntimeError("the gate could not be judged")
            return real_view(state)
        service._travel_view = view
        with self.assertRaises(RuntimeError):
            service.travel(a.player_id, {"zone_id": "zone-b"})
        self.assertEqual(service.busy, set())
        try:
            service.travel(a.player_id, {"zone_id": "zone-b"})
        except PlayError as refused:
            self.fail(f"the player was never let go: {refused.code}")
        self.assertEqual(service.world.players[a.player_id].zone_id, "zone-b")

    def test_a_players_record_whose_visited_zones_are_not_text_stops_the_start(self):
        """players.json whose `visited` is not a list of zone ids (text): the start stops with one line naming the
        file, the directory let go."""
        from types import SimpleNamespace
        from theseed_server.play_admin import server_running
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        path = self.base / "data" / "play" / "players.json"
        good = path.read_text("utf-8")
        for bad in ([1], "zone-a", [None, "zone-a"]):
            with self.subTest(bad=bad):
                data = json.loads(good)
                data["players"][a.player_id]["visited"] = bad
                path.write_text(json.dumps(data), "utf-8")
                with self.assertRaises(StoreError) as caught:
                    self.start()
                self.assertIn("players.json", str(caught.exception))
                self.assertFalse(server_running(SimpleNamespace(path=self.base / "data" / "play")))
        path.write_text(good, "utf-8")
        self.start()
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    def test_forwarding_that_names_no_client_through_a_trusted_proxy_is_warned_of_once(self):
        """X-Forwarded-For from a trusted proxy whose every hop is a trusted proxy: the client address is the proxy's,
        and one warning says so (not that the peer is untrusted); a header that names a client warns of nothing."""
        self.start()
        a = self.login("1001")
        a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertNotIn("named no client", self.log.getvalue())
        a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "127.0.0.1"})
        a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "127.0.0.1, 127.0.0.1"})
        log = self.log.getvalue()
        self.assertEqual(log.count("a trusted proxy's X-Forwarded-For named no client"), 1, log)
        self.assertNotIn("X-Forwarded-For from a peer", log)

    def test_a_play_request_that_fails_logs_the_client_behind_the_proxy(self):
        """A /play request whose handling raises: its log line names the client X-Forwarded-For gives, not the
        proxy."""
        self.start()
        a = self.player("1001", "阿石")

        def broken(pid):
            raise RuntimeError("broken")
        self.service.me_view = broken
        status = a.call("GET", "/play/v1/me", headers={"X-Forwarded-For": "203.0.113.7"})[0]
        self.assertEqual(status, 500)
        lines = [line for line in self.log.getvalue().splitlines() if "failed: RuntimeError" in line]
        self.assertTrue(lines and "203.0.113.7 GET /play failed" in lines[-1], lines)

    def test_compose_gives_a_stop_more_time_than_the_server_waits(self):
        """compose.yaml's stop_grace_period is longer than the server's wait at a stop (SAVE_WAIT_AT_CLOSE, 120 s),
        and no run script's down gives a shorter timeout of its own."""
        import re
        import yaml
        from theseed_server.play import SAVE_WAIT_AT_CLOSE
        server = Path(__file__).resolve().parents[2]
        service = yaml.safe_load((server / "compose.yaml").read_text("utf-8"))["services"]["seed-server"]
        grace = re.fullmatch(r"(\d+)s", str(service.get("stop_grace_period", "")))
        self.assertIsNotNone(grace, service.get("stop_grace_period"))
        self.assertGreaterEqual(int(grace.group(1)), SAVE_WAIT_AT_CLOSE + 10)
        for script in ("run_linux.sh", "run_mac.sh", "run_windows.ps1"):
            text = (server / script).read_text("utf-8")
            for line in text.splitlines():
                if "down" in line and "compose" in line:
                    timeout = re.search(r"(?:--timeout|-t)[ =]+\"?(\d+)", line)
                    self.assertTrue(timeout is None or int(timeout.group(1)) >= 130, (script, line))

    def test_me_during_a_travel_shows_where_the_player_still_is(self):
        """A travel whose world write is under way: `/me` shows the player where they still are, consistently (the
        zone they travel to not yet visited, their opening still there); once moved, the new zone and its opening."""
        self.start()
        a = self.player("1001", "阿石")
        service, world = self.service, self.service.world
        before = a.call("GET", "/play/v1/me")[3]["me"]
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        real_enter = world.enter

        def enter(pid, zone_id, **how):
            inside.set()
            go.wait(30)
            return real_enter(pid, zone_id, **how)
        world.enter = enter
        moving = threading.Thread(target=service.travel, args=(a.player_id, {"zone_id": "zone-b"}), daemon=True)
        moving.start()
        self.assertTrue(inside.wait(10))
        during = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual(during["location"], before["location"])
        self.assertEqual(during["travel"], before["travel"])
        self.assertEqual(during["opening"], before["opening"])
        self.assertIsNotNone(during["opening"])
        go.set()
        moving.join(15)
        after = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual(after["location"]["zone"], "zone-b")
        self.assertEqual(after["travel"]["destinations"], [{"zone_id": "zone-a", "name": before["location"]["label"],
                                                           "visited": True}])
        self.assertIsNotNone(after["opening"])


if __name__ == "__main__":
    unittest.main()
