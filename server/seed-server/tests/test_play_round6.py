#!/usr/bin/env python3
"""The play API (RFC-0004) after its sixth review: a retention sweep stopped part way (anything raised, an interrupt
too) lets go every player it held; a change sent while a sweep trims the player is `503 server_busy`, never
`409 turn_in_progress`, and a deletion that meets one part way is `delete_incomplete`; a turn recovered by its commit
mark keeps its planner record at the next sweep; and a turn the gate voids is logged as one line of ids and a code.

    python server/seed-server/tests/test_play_round6.py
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
from test_play import DAY, PlayCase, header, plan, scene  # noqa: E402
from theseed_server.play import VOID_MESSAGES  # noqa: E402
from theseed_server.settings import RateLimits  # noqa: E402


def wait_for(condition, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


class Stop(BaseException):
    """What stops a sweep that no `except Exception` takes (an interrupt, MemoryError)."""


# --------------------------------------------------------------------------- a sweep stopped part way


class SweepStoppedTests(PlayCase):
    def two_players_past_the_period(self):
        self.start(action_retention_days=30)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        self.play_turn(a, "#lit 點燈")
        self.play_turn(b, "#look 看看")
        self.clock[0] += 31 * DAY
        return self.login("1001"), self.login("1002")

    def test_a_sweep_stopped_while_counting_lets_go_every_player_it_held(self):
        """The second player's counts raise after the first was held for a trim: the sweep raises, and no player is
        left held; the next sweep trims both, and a turn of the first commits without waiting for anything."""
        a, b = self.two_players_past_the_period()
        service = self.service
        real_counts = service._keep_counts
        calls = []

        def counts(pid, cutoff):
            calls.append(pid)
            if len(calls) == 2:
                raise ValueError("a record the sweep could not count")
            return real_counts(pid, cutoff)
        service._keep_counts = counts
        with self.assertRaises(ValueError):
            service.sweep_retention()
        self.assertEqual(len(calls), 2)
        self.assertEqual(service.trimming, set())
        service._keep_counts = real_counts
        service.sweep_retention()
        world = service.world
        self.assertEqual((world.players[a.player_id].history, world.players[b.player_id].history), ([], []))
        turn = self.play_turn(a, "#look 再看看")
        self.assertEqual(turn["status"], "committed", turn)

    def test_an_interrupt_in_a_trim_lets_go_the_players_not_trimmed_yet(self):
        """The first trim raises what `except Exception` never takes: the sweep raises it, and neither the player it
        was trimming nor the one after is left held."""
        a, b = self.two_players_past_the_period()
        service = self.service
        real_trim = service._trim
        calls = []

        def trim(pid, *args):
            calls.append(pid)
            raise Stop()
        service._trim = trim
        with self.assertRaises(Stop):
            service.sweep_retention()
        self.assertEqual(len(calls), 1)
        self.assertEqual(service.trimming, set())
        service._trim = real_trim
        service.sweep_retention()
        self.assertEqual(service.world.players[b.player_id].history, [])
        self.assertEqual(self.play_turn(b, "#look 再看看")["status"], "committed")
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")


# --------------------------------------------------------------------------- a change while a sweep trims


class HoldWhileTrimmedTests(PlayCase):
    def trimming(self):
        """A sweep in a thread, holding player A in the world (its trim) until `go` is set."""
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#lit 點燈")
        self.clock[0] += 31 * DAY
        a = self.login("1001")
        service, world = self.service, self.service.world
        real_hold = world._hold_player
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)
        sweeper = {}

        def hold(pid):
            lock = real_hold(pid)
            if threading.current_thread() is sweeper.get("thread") and not inside.is_set():
                inside.set()
                go.wait(30)
            return lock
        world._hold_player = hold
        sweeping = threading.Thread(target=service.sweep_retention, daemon=True)
        sweeper["thread"] = sweeping
        sweeping.start()
        self.assertTrue(inside.wait(10))
        return a, go, sweeping

    def test_a_travel_and_an_operators_move_while_trimmed_are_server_busy(self):
        """No turn is in progress: a travel while the sweep trims the player is 503 server_busy (sent again once the
        trim is done, it goes through), never 409 turn_in_progress; an operator's move the same."""
        from theseed_server.play import PlayError
        a, go, sweeping = self.trimming()
        service = self.service
        status, headers, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.assertEqual((status, body["error"]["code"]), (503, "server_busy"), body)
        with self.assertRaises(PlayError) as caught:
            service.move_player(a.player_id, "zone-b")
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "server_busy"))
        self.assertEqual(service.world.players[a.player_id].zone_id, "zone-a")
        go.set()
        sweeping.join(15)
        self.assertFalse(sweeping.is_alive())
        status, _, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.assertEqual(status, 200, body)
        self.assertEqual(service.world.players[a.player_id].zone_id, "zone-b")

    def test_a_deletion_while_trimmed_is_server_busy_and_one_that_meets_the_world_held_is_incomplete(self):
        """A deletion while the sweep trims the player is 503 server_busy and deletes nothing. One whose history step
        finds the player held by the world (PlayerBusy) after its records went says `delete_incomplete` and the step,
        never `turn_in_progress`; given again, it is done."""
        from theseed.session.shared import PlayerBusy
        from theseed_server.play import PlayError
        a, go, sweeping = self.trimming()
        service, world = self.service, self.service.world
        with self.assertRaises(PlayError) as caught:
            service.delete_actions(a.player_id)
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "server_busy"))
        self.assertIsNone(service.players[a.player_id]["actions_deleted_at"])    # nothing went
        go.set()
        sweeping.join(15)
        real_trim = world.trim_history

        def busy(pid, **kw):
            raise PlayerBusy(pid)
        world.trim_history = busy
        with self.assertRaises(PlayError) as caught:
            service.delete_actions(a.player_id)
        self.assertEqual(caught.exception.code, "delete_incomplete")
        self.assertIn("history", caught.exception.message)
        self.assertIsNotNone(service.players[a.player_id]["actions_deleted_at"])  # what came before went
        self.assertEqual(service.busy, set())
        world.trim_history = real_trim
        self.assertEqual(service.delete_actions(a.player_id)["turns"], 0)


# --------------------------------------------------------------------------- a turn recovered by its commit mark


class RecoveredPlannerTests(PlayCase):
    def test_a_turn_recovered_by_its_mark_keeps_its_planner_record_at_the_next_sweep(self):
        """A turn the world committed, then failed (recording its memory): recovered as committed by its mark, it
        says what it added to the planner's history, kept with the mark. The next sweep, its older turn past the period,
        keeps that turn's planner record, its recap and its outcome."""
        from theseed.session.engine import Session
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#lit 點燈")
        self.clock[0] += 31 * DAY
        a = self.login("1001")
        real = Session.commit_memory

        def broken(session, notes):
            raise RuntimeError("the memory store failed")
        Session.commit_memory = broken
        self.addCleanup(setattr, Session, "commit_memory", real)
        turn = self.play_turn(a, "#look 看看")
        Session.commit_memory = real
        self.assertEqual(turn["status"], "committed")
        self.assertIn("a turn the world committed failed afterwards", self.log.getvalue())
        rec = self.service.turn_index[turn["id"]].rec
        self.assertEqual((rec["planner_added"], rec["commit_note"]), (2, None))
        self.service.sweep_retention()
        state = self.service.world.players[a.player_id]
        self.assertEqual(len(state.history), 2)
        self.assertEqual(len(state.planner_history), 2)
        self.assertEqual(state.planner_history[0]["content"], "#look 看看")
        self.assertNotEqual(state.planner_recent, "")
        self.assertIsNotNone(state.last_outcome)

    def test_a_look_the_engine_told_that_stopped_after_its_commit_ends_as_any_other_does(self):
        """Its record says so with its mark, so once the world is found to hold it the quota goes back all the same, and the
        sweep keeps no word of the turn before it, whose time is over."""
        import theseed_server.play as play
        from theseed.session.engine import Session
        limits = {"rate_limits": RateLimits(enabled=True), "refunds_per_hour": 2, "action_retention_days": 30}
        self.start(**limits)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#lit 點燈，祕密甲乙丙")
        self.clock[0] += 31 * DAY
        a = self.login("1001")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]  # noqa: E731
        full, real = left(), Session.commit_memory

        def broken(session, notes):
            raise RuntimeError("the memory store failed")
        Session.commit_memory = broken
        self.addCleanup(setattr, Session, "commit_memory", real)
        self.model.scripts["四處看看"] = (plan("看看", ["沒有這個人"]), scene("x"))
        turn = self.play_turn(a, "四處看看")
        Session.commit_memory = real
        self.assertEqual((turn["status"], left()), ("committed", full), turn)
        self.assertIn("a turn the world committed failed afterwards", self.log.getvalue())
        rec = self.service.turn_index[turn["id"]].rec
        self.assertEqual((rec["quota"], rec["planner_added"], rec["commit_note"]), (None, 2, None))
        self.service.sweep_retention()
        self.assertNotIn("祕密", str(self.service.world.players[a.player_id].to_json()))
        self.assertEqual(self.service.world.players[a.player_id].last_replies, {})
        for bad in (3, {"engine_told": 1, "planner_added": 2}, {"engine_told": True, "planner_added": -1}, {"engine_told": True}):
            self.assertFalse(play._note_ok(bad), bad)
        self.assertTrue(play._note_ok(None) and play._note_ok({"engine_told": True, "planner_added": 0}))
        self.restart(**limits)
        self.assertEqual(left(), full)

    def test_the_count_of_a_turn_is_what_the_world_said_or_the_most_a_turn_adds(self):
        from theseed_server.play import PLANNER_TURN, _planner_count
        self.assertEqual(PLANNER_TURN, 2)
        self.assertEqual([_planner_count({"planner_added": n}) for n in (0, 2)], [0, 2])
        for unknown in (None, True, -1, "2"):
            self.assertEqual(_planner_count({"planner_added": unknown}), 2, unknown)
        self.assertEqual(_planner_count({}), 0)                   # a record of before the count: as it was


# --------------------------------------------------------------------------- the gate's voids in the log


class GateLogTests(PlayCase):
    def test_a_turn_the_gate_voids_is_logged_by_its_ids_and_a_code_alone(self):
        """A turn whose narration asserts magic is voided `rule_violation`, and one line says so: the turn's id, its
        request id, its zone and `magic`; nothing of the narration. A person the plan may not bring and a
        repeat say codes of their own, and each code is in the turn's record too, never in what the player is told."""
        self.start()
        a = self.player("1001", "阿石")
        b = self.player("1002", "小滿")
        self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
        self.model.scripts["#gossip"] = (plan("打聽港口的新面孔"), scene("船家低聲念出咒語，小滿的燈就亮了。"))
        turn = self.play_turn(a, "#gossip 打聽小滿")
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "rule_violation"))
        record = self.service.turn_index[turn["id"]].rec
        lines = [line for line in self.log.getvalue().splitlines() if "a turn was voided:" in line]
        self.assertEqual(len(lines), 1, lines)
        self.assertIn(f"voided: magic (rule_violation, turn {turn['id']}, request {record['request_id']}, "
                      "zone zone-a, after magic)", lines[0])       # written again once, for the same
        self.assertEqual(record["void_reason"], "magic")
        self.assertNotIn("void_reason", turn)
        self.assertNotIn("magic", str(turn))
        for private in ("小滿", "船家", "打聽"):
            self.assertNotIn(private, self.log.getvalue())
        bad = self.play_turn(a, "#bad 讓潮鐘響")
        self.assertEqual(bad["error"]["code"], "rule_violation")
        lines = [line for line in self.log.getvalue().splitlines() if "a turn was voided:" in line]
        self.assertEqual(len(lines), 2, lines)
        self.assertRegex(lines[1], r"voided: plan_cast \(rule_violation, turn " + bad["id"])
        plan_, scene_ = self.model.scripts["#look"]
        self.model.scripts["#same"] = (plan_, dict(scene_, narration="海風吹過堤面。"))
        self.assertEqual(self.play_turn(a, "#same 看看")["status"], "committed")
        real_chat = self.model.chat_json

        def same(messages, schema, name, temperature=None):
            if name != "turn_plan":               # the last scene's opening again: a repeat, each attempt
                self.model.written -= 1
            return real_chat(messages, schema, name, temperature)
        self.model.chat_json = same
        repeat = self.play_turn(a, "#same 再看看")
        self.model.chat_json = real_chat
        self.assertEqual(repeat["error"]["code"], "rule_violation")
        lines = [line for line in self.log.getvalue().splitlines() if "a turn was voided:" in line]
        self.assertEqual(len(lines), 3, lines)
        self.assertRegex(lines[2], r"voided: repeat \(rule_violation, turn " + repeat["id"])

    def test_broken_output_and_a_service_failure_say_their_own_codes_and_the_player_the_same_words(self):
        """A narration of nothing but dots, to the last attempt: `rule_violation` with its message, the quota given
        back, `bad_output_empty` for the operator. The model service failing: `model_unavailable` in both."""
        self.start()
        a = self.player("1001", "阿石")
        plan_, scene_ = self.model.scripts["#look"]
        self.model.scripts["#dots"] = (plan_, dict(scene_, narration="...", dialogue=[]))
        real_chat = self.model.chat_json

        def dots(messages, schema, name, temperature=None):
            reply = real_chat(messages, schema, name, temperature)
            return reply if name == "turn_plan" else {**reply, "narration": "..."}
        self.model.chat_json = dots
        turn = self.play_turn(a, "#dots 看看")
        self.model.chat_json = real_chat
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "rule_violation"))
        self.assertEqual(turn["error"]["message"], VOID_MESSAGES["rule_violation"])
        record = self.service.turn_index[turn["id"]].rec
        self.assertEqual((record["void_reason"], record["quota"]), ("bad_output_empty", None))
        self.assertIn("a turn was voided: bad_output_empty (rule_violation, turn " + turn["id"], self.log.getvalue())

        def down(messages, schema, name, temperature=None):
            raise TimeoutError
        self.model.chat_json = down
        failed = self.play_turn(a, "#look 再看看")
        self.model.chat_json = real_chat
        self.assertEqual(failed["error"]["code"], "model_unavailable")
        self.assertEqual(self.service.turn_index[failed["id"]].rec["void_reason"], "model_unavailable")
        self.assertIn("a turn was voided: model_unavailable (model_unavailable, turn " + failed["id"], self.log.getvalue())
        kept = json.loads(self.service.files.root.read_bytes(f"turns/{a.player_id}.json", limit=1 << 20))
        self.assertEqual([t["void_reason"] for t in kept["turns"]], ["bad_output_empty", "model_unavailable"])

    def test_a_good_narration_without_usable_choices_is_committed_and_the_log_counts_it(self):
        """The writer's choices are placeholders to the last attempt: the turn is committed, its text lists no action,
        `suggestions` is [] (or the one that can be used) wherever the API gives it, and one log line says so."""
        self.start()
        a = self.player("1001", "阿石")
        plan_, scene_ = self.model.scripts["#look"]
        for key, choices, kept in (("#none", ["x", "y"], []), ("#one", ["沿著堤走", "..."], ["沿著堤走"])):
            with self.subTest(key=key):
                self.model.scripts[key] = (plan_, dict(scene_, choices=choices))
                turn = self.play_turn(a, key + " 看看")
                self.assertEqual((turn["status"], turn["suggestions"]), ("committed", kept), turn)
                self.assertEqual("你可以：" in turn["narration"], bool(kept))
                self.assertEqual(self.model.count(key), 3)              # the planner, and the writer twice
                shown = a.call("GET", "/play/v1/turns")[3]["items"][0]
                self.assertEqual((shown["id"], shown["suggestions"]), (turn["id"], kept))
                committed = self.service._turn_events(self.service.turn_index[turn["id"]])[-1]
                self.assertEqual((committed["event"], committed["data"]["suggestions"]), ("committed", kept))
                self.assertIn(f"a turn was committed short of choices: bad_output_choices ({len(kept)} offered, "
                              f"turn {turn['id']}, request ", self.log.getvalue())
                said = [line for line in self.log.getvalue().splitlines() if "short of choices" in line]
                self.assertTrue(said[-1].endswith(", after bad_output_choices)"), said)
        self.assertNotIn("a turn was voided", self.log.getvalue())
        self.assertNotIn("沿著堤走", self.log.getvalue())

    def test_the_log_says_what_a_turn_was_written_again_for_and_whether_it_came_right(self):
        """A first attempt of nothing but dots, then a good one: committed, and one line gives the code and the attempt.
        Dots twice: the voided line gives what came before. A turn right at once logs neither."""
        self.start()
        a = self.player("1001", "阿石")
        real_chat, left = self.model.chat_json, [0]

        def dots(messages, schema, name, temperature=None):
            reply = real_chat(messages, schema, name, temperature)
            if name == "turn_plan" or not left[0]:
                return reply
            left[0] -= 1
            return {**reply, "narration": "..."}
        self.model.chat_json = dots
        turns = {}
        for bad in (0, 1, 2):
            left[0] = bad
            turns[bad] = self.play_turn(a, "#look 看看")
        self.model.chat_json = real_chat
        self.assertEqual([turns[n]["status"] for n in (0, 1, 2)], ["committed", "committed", "voided"])
        lines = [line for line in self.log.getvalue().splitlines() if "a turn was" in line]
        self.assertEqual(len(lines), 2, lines)
        self.assertRegex(lines[0], r"a turn was written again: bad_output_empty \(right at attempt 2, turn "
                         + turns[1]["id"] + r", request \S+, zone zone-a\)$")
        self.assertRegex(lines[1], r"a turn was voided: bad_output_empty \(rule_violation, turn " + turns[2]["id"]
                         + r", request \S+, zone zone-a, after bad_output_empty\)$")
        self.assertNotIn("retries", str(turns))

    def test_a_rewrite_that_does_not_come_in_time_costs_no_turn(self):
        """The model calls end a little before the commit check, so the turn commits what it had; its log line says that
        it was no rewrite that put it right. Cancelled meanwhile it is cancelled, and with nothing kept it is out of time."""
        self.start(turn_timeout_seconds=6)
        a = self.player("1001", "阿石")
        real, asked, waiting = self.model.chat_json, [0], threading.Event()
        self.addCleanup(waiting.set)
        doubtful = [True]

        def slow(messages, schema, name, temperature=None):
            reply = real(messages, schema, name, temperature)
            if name == "turn_plan":
                asked[0] = 0
                return reply
            asked[0] += 1
            if asked[0] == 2 or not doubtful[0]:
                waiting.wait(20)
            return {**reply, "choices": ["往前走", "..."]}
        self.model.chat_json = slow
        kept = self.play_turn(a, "#look 看看")
        self.assertEqual((kept["status"], kept["suggestions"]), ("committed", ["往前走"]))
        waiting.set()
        self.assertTrue(wait_for(lambda: not self.service.calls.left_by()))
        self.assertRegex(self.log.getvalue(), r"a turn was committed short of choices: bad_output_choices \(1 offered, turn "
                         + kept["id"] + r", request \S+, zone zone-a, after bad_output_choices, service, as it was\)")
        waiting.clear()
        sent = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: asked[0] == 2))
        a.call("DELETE", f"/play/v1/turns/{sent}")
        self.assertEqual(self.wait_turn(a, sent)["error"]["code"], "cancelled")
        waiting.set()
        self.assertTrue(wait_for(lambda: not self.service.calls.left_by()))
        waiting.clear()
        doubtful[0] = False
        self.assertEqual(self.play_turn(a, "#look 看看")["error"]["code"], "turn_timeout")

    def test_a_look_no_reply_was_fit_for_is_told_by_the_engine_and_says_so_in_the_log(self):
        """And in nothing a player is told; the same words of a player who does something void the turn as ever."""
        self.start()
        a = self.player("1001", "阿石")
        self.model.scripts["四處看看"] = self.model.scripts["#magic"] = (plan("看看", ["沒有這個人"]), scene("船家低聲念出咒語，燈就亮了。"))
        turn = self.play_turn(a, "四處看看")
        self.assertEqual((turn["status"], turn["suggestions"], turn["state"]["flags"]), ("committed", ["往別處走走", "找附近的人說說話"], []))
        self.assertTrue(turn["narration"].startswith("你停下來，看了看四周。"), turn["narration"])
        self.assertEqual([p["kind"] for p in turn["passages"]], ["narration"])
        said = [line for line in self.log.getvalue().splitlines() if "a turn" in line]
        self.assertEqual(len(said), 1, said)
        self.assertRegex(said[0], r"a turn that only looks was told by the engine: plan_cast, plan_cast \(turn " + turn["id"]
                         + r", request \S+, zone zone-a\)$")
        self.assertEqual(self.play_turn(a, "#magic 我走過去")["error"]["code"], "rule_violation")

    def test_a_look_the_engine_told_costs_no_quota_as_often_as_a_void_would_not(self):
        """No model's answer was of use to the player; but it did cost calls, so out of the same few an hour."""
        self.start(rate_limits=RateLimits(enabled=True), refunds_per_hour=2)
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]  # noqa: E731
        full = left()
        good = self.play_turn(a, "#look 我走近那面牆")
        self.assertEqual((good["status"], left()), ("committed", full - 1))
        self.model.scripts["四處看看"] = self.model.scripts["#bad"] = (plan("看看", ["沒有這個人"]), scene("x"))
        told = self.play_turn(a, "四處看看")
        self.assertEqual((told["status"], left()), ("committed", full - 1))
        self.assertIsNone(self.service.turn_index[told["id"]].rec["quota"])
        self.assertEqual((self.play_turn(a, "#bad 我走過去")["status"], left()), ("voided", full - 1))
        self.assertEqual((self.play_turn(a, "四處看看")["status"], left()), ("committed", full - 2))     # the third is charged
        self.restart(rate_limits=RateLimits(enabled=True), refunds_per_hour=2)
        self.assertEqual(left(), full - 2)

    def test_a_turn_committed_as_it_was_says_so_in_the_log(self):
        self.start()
        a = self.player("1001", "阿石")
        real, asked = self.model.chat_json, [0]

        def once(messages, schema, name, temperature=None):
            reply = real(messages, schema, name, temperature)
            if name == "turn_plan":
                return reply
            asked[0] += 1
            return {**reply, "present": ["老船家"], "dialogue": [{"speaker": "老船家", "line": "走吧。」他說。」還沒完。"}]} \
                if asked[0] == 1 else {**reply, "narration": "..."}
        self.model.chat_json = once
        self.model.scripts["#keeper"] = (plan("說話", ["老船家"]), scene("霧散了，燈還亮著。"))
        turn = self.play_turn(a, "#keeper 說話")
        self.assertEqual(turn["status"], "committed", turn)
        self.assertRegex(self.log.getvalue(), r"a turn was committed as it was before it was written again: bad_output_lines, "
                         r"bad_output_empty \(turn " + turn["id"] + r", request \S+, zone zone-a\)")
        self.assertNotIn("right at attempt", self.log.getvalue())

    def test_the_readme_says_what_to_reserve_and_what_a_void_says(self):
        readme = (Path(__file__).resolve().parents[2] / "README.md").read_text("utf-8")
        section = readme[readme.index("### 營運操作"):readme.index("### 部署要給的東西")]
        self.assertIn("reserved_names", section)
        self.assertIn("客服的顯示名", section)
        self.assertIn("void_reason", section)


# --------------------------------------------------------------------------- IMPL_GAPS B: caps that are always on


class NameFailureCapTests(PlayCase):
    """RFC-0004 §2.4 (IMPL B7): a player with no character fails to create one (invalid_name, name_taken) at most 20
    times an hour, rate limits on or off; the 21st try is `429 rate_limited`, whatever the name."""

    def test_the_twenty_first_try_after_twenty_failures_is_rate_limited(self):
        self.start()
        self.assertFalse(self.service.limits_on)
        self.player("1002", "小滿")
        a = self.login("1001")
        for n in range(20):
            body = {"name": "小滿"} if n % 2 else {"name": "x"}           # name_taken / invalid_name (format)
            status, _, _, got = a.call("POST", "/play/v1/character", body)
            self.assertIn((status, got["error"]["code"]), ((409, "name_taken"), (422, "invalid_name")), n)
        answer = a.call("POST", "/play/v1/character", {"name": "阿石"})
        self.assert_error(answer, 429, "rate_limited")
        self.assertEqual(header(answer[1], "retry-after"), "3600")
        self.clock[0] += 3600
        status, _, _, got = a.call("POST", "/play/v1/character", {"name": "阿石"})
        self.assertEqual(status, 201, got)

    def test_a_success_does_not_count_and_a_player_with_a_character_is_never_limited_here(self):
        self.start()
        a = self.login("1001")
        for _ in range(19):
            a.call("POST", "/play/v1/character", {"name": "x"})
        status, _, _, got = a.call("POST", "/play/v1/character", {"name": "阿石"})
        self.assertEqual(status, 201, got)
        for _ in range(5):
            self.assert_error(a.call("POST", "/play/v1/character", {"name": "小滿"}), 409, "character_exists")


class StateShapeTests(PlayCase):
    """RFC-0004 §2.4 (IMPL B6, B31): a flag is `{id, zone}` (two zones' private flags of one name are two items), and
    `state_version` counts the moves as well as the committed turns."""

    def test_two_zones_private_flags_of_one_name_are_two_items(self):
        import shutil
        from dataclasses import replace
        from test_play import PACK
        pack = self.base / "pack"
        shutil.copytree(PACK, pack)
        quest = pack / "zones" / "zone-b" / "quests" / "quest-tide.md"
        quest.write_text(quest.read_text("utf-8").replace(
            "flag_rules:\n", 'flag_rules:\n  lantern_lit:\n    requires_flags: []\n    trigger: "玩家點亮燈籠"\n', 1), "utf-8")
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack)
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#lit 點燈")["state"]["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        self.service.move_player(a.player_id, "zone-b")
        turn = self.play_turn(a, "#lit 點燈")
        both = [{"id": "lantern_lit", "zone": "zone-a"}, {"id": "lantern_lit", "zone": "zone-b"}]
        self.assertEqual(turn["state"]["flags"], both)
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["flags"], both)

    def test_a_travel_and_an_operators_move_raise_the_state_version(self):
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#look 看看")
        committed = turn["state"]["state_version"]
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["state_version"], committed)
        status, _, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.assertEqual(status, 200, body)
        self.assertEqual(body["me"]["state_version"], committed + 1)
        self.service.move_player(a.player_id, "zone-a")
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["state_version"], committed + 2)
        self.assertEqual(self.play_turn(a, "#look 看看")["state"]["state_version"], committed + 3)
        self.restart()
        self.assertEqual(self.login("1001").call("GET", "/play/v1/me")[3]["me"]["state_version"], committed + 3)


class CallbackPlacesTests(PlayCase):
    """RFC-0004 §2.3 (IMPL B18): a callback's place is given back only when Discord accepted the code; a 429, a
    timeout, a 5xx or another failure keeps it, so a Discord that keeps answering 429 is asked at most
    CALLBACKS_PER_ADDRESS times a minute from one address."""

    def test_a_discord_that_keeps_answering_429_is_not_asked_past_the_cap(self):
        from test_play import SignInTests
        from theseed_server import play as play_module
        from theseed_server.play_discord import DiscordUnavailable
        self.start()
        sent = []

        def busy(code, verifier, redirect_uri):
            sent.append(code)
            raise DiscordUnavailable("discord answered 429")
        self.discord.exchange_code = busy
        for i in range(play_module.CALLBACKS_PER_ADDRESS + 3):
            state, cookie = SignInTests.begin(self)
            status, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code=c{i}&state={state}", cookie=cookie)
            self.assertEqual(header(got, "location"), "/?login_error=unavailable")
        self.assertEqual(len(sent), play_module.CALLBACKS_PER_ADDRESS)


class SetAsideExpiryTests(PlayCase):
    """RFC-0004 §2.12 (IMPL B19): a copy a start set aside below quarantine/ is removed by the retention sweep once it
    was set aside longer ago than its record's period: a turn record's action_retention_days, a support record's
    support_retention_days (an older copy without its kind: the shorter)."""

    def test_a_copy_set_aside_31_days_ago_is_removed_and_a_newer_one_stays(self):
        self.start(action_retention_days=30, support_retention_days=60)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        play = self.base / "data" / "play"
        (play / "turns" / f"{a.player_id}.json").write_bytes(b"{not json")
        (play / "support").mkdir(exist_ok=True)
        (play / "support" / f"{a.player_id}.json").write_bytes(b"{not json")
        self.start(action_retention_days=30, support_retention_days=60)
        aside = sorted(p.name for p in (play / "quarantine").iterdir())
        self.assertEqual(sorted(n.rsplit(".", 2)[-2] for n in aside), ["support", "turns"])   # (names hold a random part)
        old_shape = f"{a.player_id}.json.{int(self.clock[0])}.abcd1234.bad"           # set aside before the kind
        (play / "quarantine" / old_shape).write_bytes(b"{not json")
        (play / "quarantine" / "kept-by-the-operator.txt").write_bytes(b"x")
        self.clock[0] += 29 * DAY
        self.service.sweep_retention()
        self.assertEqual(len(list((play / "quarantine").iterdir())), 4)
        self.clock[0] += 2 * DAY                       # 31 days: the turn record's copy and the old-shape one go
        self.service.sweep_retention()
        left = sorted(p.name for p in (play / "quarantine").iterdir())
        self.assertEqual(len(left), 2)
        self.assertTrue(any(n.endswith(".support.bad") for n in left), left)
        self.assertIn("kept-by-the-operator.txt", left)
        self.clock[0] += 30 * DAY                      # 61 days: the support copy goes too
        self.service.sweep_retention()
        self.assertEqual([p.name for p in (play / "quarantine").iterdir()], ["kept-by-the-operator.txt"])


class StartCheckTests(PlayCase):
    """RFC-0004 §2.5 (IMPL B17, B32, B22): at a start the turn records are judged by the world in memory, and a world
    save put back without `<data>` refuses the start before anything is written."""

    def turns_file(self, client):
        return self.base / "data" / "play" / "turns" / f"{client.player_id}.json"

    def test_a_world_put_back_without_its_data_refuses_the_start_and_changes_nothing(self):
        import shutil
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.stopper()
        data = self.base / "data"
        shutil.copytree(data, self.base / "snapshot", ignore=shutil.ignore_patterns("*.lock"))
        self.start()
        a = self.login("1001")
        self.assertEqual(self.play_turn(a, "#lit 點燈")["status"], "committed")
        self.stopper()
        world = data / "play" / "world"
        shutil.rmtree(world)
        shutil.copytree(self.base / "snapshot" / "play" / "world", world)       # the world alone is put back
        before = {p.relative_to(data): p.read_bytes() for p in data.rglob("*") if p.is_file()
                  if p.name != ".lock"}                                 # (the refused start leaves its lock)
        with self.assertRaises(StoreError) as caught:
            self.start()
        self.assertIn("(file 1 of 1, by name, in <data>/play/turns)", str(caught.exception))
        self.assertNotIn(a.player_id, str(caught.exception) + self.log.getvalue())
        after = {p.relative_to(data): p.read_bytes() for p in data.rglob("*") if p.is_file()
                 if p.name not in ("server.lock", ".lock")}
        self.assertEqual({k: v for k, v in before.items() if k.name not in ("server.lock", ".lock")}, after)
        shutil.rmtree(data)
        shutil.copytree(self.base / "snapshot", data)                          # with <data> of the same time: fine
        self.start()
        self.assertEqual(self.login("1001").call("GET", "/play/v1/me")[3]["me"]["flags"], [])

    def test_only_world_json_put_back_refuses_the_start_with_player_files_and_memory_unchanged(self):
        """B22 (b): world.json alone one turn older: the open would roll the player back to `previous` and trim the NPC
        memory, but the turn records' check fails first, in memory, and nothing is written."""
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        talk = (plan("和老船家聊天", ["老船家"]), scene("你和老船家聊起潮水。", ["老船家"], [("老船家", "潮要轉了。")]))
        self.model.scripts["#talk"] = talk
        self.assertEqual(self.play_turn(a, "#talk 聊天")["status"], "committed")
        self.stopper()
        world_json = self.base / "data" / "play" / "world" / "world.json"
        older = world_json.read_bytes()
        self.start()
        a = self.login("1001")
        self.assertEqual(self.play_turn(a, "#talk 再聊聊")["status"], "committed")
        self.stopper()
        world_json.write_bytes(older)                          # world.json alone put back
        kept = self.base / "data" / "play" / "world"
        before = {p.relative_to(kept): p.read_bytes() for p in kept.rglob("*") if p.is_file()}
        self.assertTrue(any("memory" in str(k) for k in before))
        with self.assertRaises(StoreError):
            self.start()
        after = {p.relative_to(kept): p.read_bytes() for p in kept.rglob("*") if p.is_file()}
        self.assertEqual(before, after)

    def test_a_crash_after_the_world_wrote_the_turn_starts_and_commits_it(self):
        """The world holds the turn while its record still says running (a stop after the world write): the start
        commits it, and the rollback check is judged on that, so it passes."""
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#lit 點燈")
        self.stopper()
        path = self.turns_file(a)
        record = json.loads(path.read_text("utf-8"))
        rec = record["turns"][-1]
        rec.update(status="running", narration=None, state=None, suggestions=None, finished_at=None)
        path.write_text(json.dumps(record, ensure_ascii=False), "utf-8")
        self.start()
        again = self.login("1001").call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]
        self.assertEqual(again["status"], "committed")

    def test_a_restart_voids_a_turn_with_an_unheld_mark_internal_and_one_without_server_restarted(self):
        """B32: a record holding a commit mark the world does not hold (it passed the commit check and stopped before
        the world write) is voided `internal`; one without a mark `server_restarted`."""
        import uuid
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.stopper()
        path = self.turns_file(a)
        record = json.loads(path.read_text("utf-8"))
        last = record["turns"][-1]
        for n, mark in ((1, "0123456789abcdef0123456789abcdef"), (2, None)):
            rec = dict(last, id=f"t_{n:024x}", seq=last["seq"] + n, client_turn_id=str(uuid.uuid4()), status="running",
                       narration=None, state=None, suggestions=None, finished_at=None, commit_mark=mark)
            record["turns"].append(rec)
        record["seq"] = last["seq"] + 2
        path.write_text(json.dumps(record, ensure_ascii=False), "utf-8")
        self.start()
        a = self.login("1001")
        codes = [a.call("GET", f"/play/v1/turns/t_{n:024x}")[3]["turn"]["error"]["code"] for n in (1, 2)]
        self.assertEqual(codes, ["internal", "server_restarted"])


class DeletionStopsInFlightWorkTests(PlayCase):
    """RFC-0004 §2.12 (IMPL B33): a deletion first takes no new turn or support message of the player, fails a waiting
    support message (its late reply is dropped), waits for the turn in progress (its NPC memory included) to end, and
    only then deletes: nothing of theirs is written back after it reports done."""

    def test_a_turn_deciding_and_a_message_pending_leave_nothing_behind_the_deletion(self):
        import uuid
        from test_play import EchoSupport
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.support.hold = (threading.Event(), threading.Event())
        status, _, _, body = a.call("POST", "/play/v1/support/messages",
                                    {"client_message_id": str(uuid.uuid4()), "text": "我的祕密是井底的藏寶圖"})
        self.assertEqual(status, 202, body)
        self.assertTrue(self.support.hold[0].wait(10))
        started, release = self.model.hold("#look")
        turn_id = self.act(a, "#look 我在井邊低聲說藏寶圖")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        box = {}
        deleting = threading.Thread(target=lambda: box.setdefault("done", self.service.delete_actions(a.player_id)),
                                    daemon=True)
        deleting.start()
        self.assertTrue(wait_for(lambda: a.player_id in self.service.deleting))
        self.assert_error(self.act(a, "#look 再看看"), 409, "turn_in_progress")     # (a turn is still in progress)
        self.assert_error(a.call("POST", "/play/v1/support/messages",
                                 {"client_message_id": str(uuid.uuid4()), "text": "再問一次"}), 503, "server_busy")
        time.sleep(0.3)
        self.assertTrue(deleting.is_alive())                     # waits for the turn in progress
        release.set()
        deleting.join(15)
        self.assertFalse(deleting.is_alive())
        self.assertEqual(box["done"]["turns"], 1)
        self.support.hold[1].set()                               # the reply comes after the deletion: dropped
        time.sleep(0.3)
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"], [])
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assert_error(a.call("GET", f"/play/v1/turns/{turn_id}"), 404, "turn_not_found")
        self.assertEqual(self.service.world.players[a.player_id].history, [])
        files = b"".join(p.read_bytes() for p in (self.base / "data" / "play").rglob("*") if p.is_file()
                         and not p.name.endswith(".lock"))
        self.assertNotIn("藏寶圖".encode(), files)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")    # taken again afterwards


class ResetAndRollbackTests(PlayCase):
    """RFC-0004 §2.4, §2.5, §2.12 (IMPL B30, B24, B34): a reset takes the turn records first; each completed deletion
    and reset is noted in play.erasure_log, outside <data>; `--after-restore TIME` ends every session, drops the
    operator commands put back and does again what the log noted since TIME, before the server listens."""

    def erasure_settings(self, after_restore=None):
        from dataclasses import replace
        log = str(self.base / "outside" / "erasures.jsonl")
        (self.base / "outside").mkdir(exist_ok=True)
        base_settings = PlayCase.settings
        self.settings = lambda **play: replace(base_settings(self, **dict({"erasure_log": log}, **play)),
                                               after_restore=after_restore).check()
        return log

    def test_a_reset_player_with_committed_turns_restarts_and_an_old_client_turn_id_is_a_new_turn(self):
        import uuid
        log = self.erasure_settings()
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4())
        status, _, _, body = self.act(a, "#look 看看", cid)
        self.assertEqual(self.wait_turn(a, body["turn"]["id"])["status"], "committed")
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.restart()                                         # the start's rollback check finds no record of his
        a = self.login("1001")
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        status, _, _, body = self.act(a, "#look 看看", cid)
        self.assertEqual(status, 202, body)                    # the old id matches nothing: a new turn
        noted = [json.loads(line) for line in Path(log).read_text("utf-8").splitlines()]
        self.assertEqual([(e["player_id"], e["kind"]) for e in noted], [(a.player_id, "reset")])

    def test_after_a_rollback_sessions_end_erasures_are_done_again_and_commands_put_back_are_dropped(self):
        import shutil
        from theseed_server import play_admin
        self.erasure_settings()
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(a, "#look 我把藏寶圖埋在井底")
        self.play_turn(b, "#look 看看")
        self.stopper()
        data = self.base / "data"
        inbox = data / "play" / play_admin.INBOX
        inbox.mkdir(parents=True, exist_ok=True)
        (inbox / "0000000000001-0badc0de.json").write_text(json.dumps({"command": "notice", "text": "備份當下的公告"}),
                                                           "utf-8")
        shutil.copytree(data, self.base / "backup", ignore=shutil.ignore_patterns("*.lock"))          # the backup begins here
        backup_began = self.clock[0]
        self.clock[0] += 60
        self.start()                                           # (the notice is carried out at this start)
        self.service.delete_actions(a.player_id)
        self.service.reset_character(b.player_id)
        self.stopper()
        shutil.rmtree(data)
        shutil.copytree(self.base / "backup", data)            # the manual rollback: <data> of the backup
        self.erasure_settings(after_restore=backup_began)
        self.start()
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")   # a session put back: gone
        self.assert_error(b.call("GET", "/play/v1/session"), 401, "unauthenticated")
        files = b"".join(p.read_bytes() for p in (data / "play").rglob("*") if p.is_file() and not p.name.endswith(".lock"))
        self.assertNotIn("藏寶圖".encode(), files)              # the deletion, done again
        b = self.login("1002")
        self.assert_error(b.call("GET", "/play/v1/character"), 404, "no_character")      # the reset, done again
        items = self.login("1001").call("GET", "/play/v1/announcements")[3]["items"]
        self.assertNotIn("備份當下的公告", json.dumps(items, ensure_ascii=False))   # the command put back: dropped
        self.assertIn("done again", self.log.getvalue())

    def test_the_erasure_log_must_be_outside_data_and_after_restore_needs_it(self):
        from dataclasses import replace
        with self.assertRaises(ValueError):
            replace(self.settings(erasure_log=str(self.base / "data" / "erasures.jsonl"))).check()
        with self.assertRaises(ValueError):
            replace(self.settings(erasure_log="relative/erasures.jsonl")).check()
        with self.assertRaises(ValueError):
            replace(self.settings(), after_restore=1.0).check()


class ClockRevalidationTests(PlayCase):
    """RFC-0004 §2.5, RFC-0003 §2.2: a turn is revalidated when the world version changed since it began, a clock move
    included: a flag only the night allows, whose turn is in progress while the clock moves on to the morning, is
    `revalidation_failed`."""

    def test_a_night_only_flag_is_revalidation_failed_once_the_clock_reached_the_day(self):
        import shutil
        from dataclasses import replace
        from test_play import PACK
        pack = self.base / "pack"
        shutil.copytree(PACK, pack)
        quest = pack / "zones" / "zone-a" / "quests" / "quest-lighthouse.md"
        quest.write_text(quest.read_text("utf-8").replace(
            "flag_rules:\n", 'flag_rules:\n  night_watch:\n    phases: ["night"]\n    trigger: "玩家在夜裡守著燈塔"\n', 1),
            "utf-8")
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack)
        self.start()
        a = self.player("1001", "阿石")
        self.service.world.advance_clock(900)                          # minute 900: night
        self.model.scripts["#watch"] = (plan("在夜裡守著燈塔", [], ["night_watch"]), scene("你守著燈塔，一夜無事。"))
        started, release = self.model.hold("#watch")
        turn_id = self.act(a, "#watch 守夜")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        self.service.world.advance_clock(600)                          # minute 1500: the next morning
        release.set()
        done = self.wait_turn(a, turn_id)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "revalidation_failed"))
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["flags"], [])


class HalfOpenStreamTests(PlayCase):
    """RFC-0004 §2.7, §5 (the half-open stream): a client that never reads gives its places back, both when the
    buffer fills (the write times out) and when it never fills (the stream reaches its longest life)."""

    def open_and_never_read(self, client, path):
        import socket
        sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 4096)
        sock.connect(("127.0.0.1", self.port))
        self.addCleanup(sock.close)
        sock.sendall((f"GET {path} HTTP/1.1\r\nHost: 127.0.0.1\r\nAccept: text/event-stream\r\n"
                      f"Cookie: __Host-seed_play={client.cookie}\r\n\r\n").encode("ascii"))
        return sock

    def held_turn(self):
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        return a, turn_id

    def test_a_stream_whose_buffer_fills_times_out_and_gives_its_places_back(self):
        from dataclasses import replace
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), read_timeout_seconds=1.0)
        self.start()
        a, turn_id = self.held_turn()
        service = self.service
        sent = [0]

        def flood(pid, key, kind, ident, after, wait, held):
            sent[0] += 1
            return [{"id": after + 1, "event": "segment", "data": {"text": "潮" * 60000}}], False
        service.wait_stream = flood
        self.open_and_never_read(a, f"/play/v1/turns/{turn_id}/events")
        self.assertTrue(wait_for(lambda: service.streams_total == 1, 5))
        self.assertTrue(wait_for(lambda: service.streams_total == 0 and not service.streams.get(a.player_id), 20))
        self.assertGreater(sent[0], 1)

    def test_a_stream_whose_buffer_never_fills_ends_at_its_longest_life_and_gives_its_places_back(self):
        self.start()
        a, turn_id = self.held_turn()
        service = self.service
        service.stream_lifetime = lambda: 0.5
        self.open_and_never_read(a, f"/play/v1/turns/{turn_id}/events")
        self.assertTrue(wait_for(lambda: service.streams_total == 1, 5))
        self.assertTrue(wait_for(lambda: service.streams_total == 0 and not service.streams.get(a.player_id), 10))


if __name__ == "__main__":
    unittest.main()
