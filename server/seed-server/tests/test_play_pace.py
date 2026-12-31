#!/usr/bin/env python3
"""A model provider that takes no more (429): all turns wait for it together, for as long as it says, and go on; nobody asks again
meanwhile, and nobody is told of a failure (`theseed_server.play_pace`, `play.ModelCalls`).

    python server/seed-server/tests/test_play_pace.py
"""

from __future__ import annotations

import contextlib
import http.server
import json
import math
import sys
import threading
import time
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import EchoSupport, plan, scene  # noqa: E402
from test_play_crowd import CrowdCase  # noqa: E402

from theseed.llm import Capability, DecisionHTTP, FakeEmbedding, ModelSet, OpenAICompatible, TextBackedDecision, parse_model_json  # noqa: E402
from theseed.session.gate import FROM_MEMORY, MEMORY_BEAT  # noqa: E402
from theseed_server import play as play_module, play_pace  # noqa: E402
from theseed_server.play import DeadlineDecision, DeadlineEmbedding, DeadlineText, ModelCalls, ProviderHeld  # noqa: E402
from theseed_server.play_pace import HOLD_MOST, HOLD_SECONDS, LEARNED_LEAST, LEARNED_SECONDS, Pace  # noqa: E402
from theseed_server.play_support import ModelSupport  # noqa: E402
from theseed_server.play_usage import Tally  # noqa: E402
from theseed_server.settings import RateLimits, play_from_config  # noqa: E402


def refusal(seconds=None, code=429) -> urllib.error.HTTPError:
    error = urllib.error.HTTPError("", code, "HTTP error", None, None)
    error.retry_after = seconds
    return error


class PaceTests(unittest.TestCase):
    def test_a_learned_limit_can_expire_before_the_oldest_call_does(self):
        for limit, spare, opens in [(0, 0, 600), (20, 0, 637), (21, 1, 637), (22, 1, 600), (0, 20, 600)]:
            with self.subTest(limit=limit, spare=spare):
                pace = Pace(limit)
                pace.refused(0, 10)
                for at in range(577, 597):
                    pace.asked(at)
                self.assertEqual(pace.opens(597, spare=spare), opens)
                self.assertEqual(pace.opens(597, spare=spare, sent=list(pace.sent)), opens)

    def test_no_more_in_any_minute_than_the_number_and_a_turn_only_with_room_for_what_is_begun(self):
        pace = Pace(5)
        for at in (100, 101, 102):
            self.assertEqual(pace.opens(at), at)
            pace.asked(at)
        self.assertEqual([pace.opens(103, spare=n) for n in (0, 1, 2, 3)], [103, 103, 160, 161])
        self.assertEqual(pace.opens(103, spare=9), math.inf)
        self.assertEqual(pace.opens(160, spare=2), 160)            # the first is a minute old
        pace.asked(400)
        self.assertEqual(list(pace.sent), [400])                    # nothing older is kept

    def test_without_a_number_nothing_waits_until_the_provider_says_so(self):
        pace = Pace()
        for n in range(500):
            pace.asked(100 + n / 100)
        self.assertEqual(pace.opens(105, spare=99), 105)
        self.assertTrue(pace.refused(105, 49))
        self.assertEqual((pace.opens(110), pace.opens_beside(110, "embedding", False)), (161, 154))      # (400 a minute from then on: the first 101 have to be a minute old)
        self.assertEqual(pace.allowed(105), 400)

    def test_a_refusal_holds_everybody_and_slows_them_down_for_a_while(self):
        pace = Pace()
        for n in range(50):
            pace.asked(100 + n)
        self.assertTrue(pace.refused(150, 49))
        self.assertEqual((pace.opens(151), pace.allowed(151)), (199, 40))
        for n in range(8):                                          # those that were on their way with it
            self.assertFalse(pace.refused(151 + n / 10, 48))
        self.assertEqual((pace.opens(152), pace.allowed(152)), (199.7, 40))
        self.assertTrue(pace.refused(205, 10))                      # hardly any were sent by then: not to a stand
        self.assertEqual(pace.allowed(206), LEARNED_LEAST)
        self.assertEqual(pace.allowed(205 + LEARNED_SECONDS), math.inf)

    def test_how_long_it_waits_is_bounded_whatever_is_said(self):
        for said, waits in ((None, HOLD_SECONDS), (0, 1), (49, 49), (10 ** 6, HOLD_MOST)):
            pace = Pace()
            pace.refused(100, said)
            self.assertEqual(pace.opens(100), 100 + waits)

    def test_one_service_that_takes_nothing_holds_no_other(self):
        """But the text model's refusal holds what a turn can do without, too."""
        for kind, held in (("embedding", (101, 101, 101, 130)), ("decision", (101, 130, 130, 101)), ("text", (130, 101, 130, 130))):
            with self.subTest(kind):
                pace = Pace()
                pace.refused(100, 30, kind)
                self.assertEqual((pace.opens(101), pace.opens_beside(101, "decision", True), pace.opens_beside(101, "decision", False),
                                  pace.opens_beside(101, "embedding", False)), held)
                self.assertEqual(pace.allowed(101) == math.inf, kind != "text")

    def test_the_setting(self):
        self.assertEqual(play_from_config({}).check().model_calls_per_minute, 0)
        self.assertEqual(play_from_config({"model_calls_per_minute": 45}).check().model_calls_per_minute, 45)
        self.assertEqual(play_from_config({"model_calls_per_minute": 20}).check().model_calls_per_minute, 20)
        for bad in (-1, 1, 4, 19):
            with self.assertRaisesRegex(ValueError, "model_calls_per_minute"):
                play_from_config({"model_calls_per_minute": bad}).check()


class CallTests(unittest.TestCase):
    class Refusing:
        """Refuses the first `times` calls, whoever makes them."""

        def __init__(self, times, seconds=1, code=429, together=1):
            self.together = threading.Barrier(together)      # the refused are all on their way before the first is told
            self.times, self.seconds, self.code, self.asked, self.lock = times, seconds, code, [], threading.Lock()

        def chat_json(self, *_, **__):
            with self.lock:
                self.asked.append(time.monotonic())
                refused = len(self.asked) <= self.times
            if refused:
                self.together.wait(10)
                raise refusal(self.seconds, self.code)
            return {"ok": True}

        def embed(self, texts):
            return self.chat_json()

    def text(self, inner, calls, seconds=10.0, cancelled=None):
        return DeadlineText(inner, time.monotonic() + seconds, cancelled or threading.Event(), {}, calls, "p_a")

    def test_it_is_asked_again_once_the_time_is_over_and_not_before(self):
        for code in (429, 503):
            inner, told = self.Refusing(1, 1.2, code), []
            calls = ModelCalls(4, refusal=lambda *said: told.append(said))
            self.assertEqual(self.text(inner, calls).chat_json([], {}, "turn"), {"ok": True})
            self.assertEqual(len(inner.asked), 2)
            self.assertGreaterEqual(inner.asked[1] - inner.asked[0], 1.2)
            self.assertEqual(([(kind, round(seconds, 1)) for kind, seconds, _ in told], calls.live), ([("text", 1.2)], 0))

    def test_a_503_that_says_how_long_is_waited_for_and_one_that_does_not_is_what_it_was(self):
        for seconds, asked in ((1, 2), (None, 1)):
            inner, calls = self.Refusing(1, seconds, 503), ModelCalls(4)
            with contextlib.suppress(urllib.error.HTTPError):
                self.text(inner, calls).chat_json([], {}, "turn")
            self.assertEqual((len(inner.asked), calls.pace.allowed(time.monotonic()) < math.inf), (asked, seconds is not None))

    def test_ten_at_once_ask_again_together_and_not_each_by_itself(self):
        inner, told = self.Refusing(10, 1.5, together=10), []
        calls = ModelCalls(16, refusal=lambda *said: told.append(said))
        done = []
        threads = [threading.Thread(target=lambda: done.append(self.text(inner, calls).chat_json([], {}, "turn"))) for _ in range(10)]
        [t.start() for t in threads], [t.join(15) for t in threads]
        self.assertEqual((len(done), len(inner.asked), len(told)), (10, 20, 1))
        self.assertGreaterEqual(min(inner.asked[10:]) - max(inner.asked[:10]), 1.2)

    def test_a_wait_past_the_turns_time_is_not_waited_for(self):
        inner, calls, began = self.Refusing(1, 60), ModelCalls(4), time.monotonic()
        with self.assertRaises(TimeoutError):
            self.text(inner, calls, 5.0).chat_json([], {}, "turn")
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual((len(inner.asked), calls.live), (1, 0))

    def test_a_cancelled_turn_does_not_wait_on(self):
        inner, calls, cancelled = self.Refusing(1, 5), ModelCalls(4), threading.Event()
        threading.Timer(0.3, cancelled.set).start()
        began = time.monotonic()
        with self.assertRaises(TimeoutError):
            self.text(inner, calls, 30, cancelled).chat_json([], {}, "turn")
        self.assertLess(time.monotonic() - began, 2)

    def test_a_recall_goes_on_without_and_asks_nothing_while_the_provider_said_to_wait(self):
        inner, calls = self.Refusing(9, 30), ModelCalls(4)
        embed = DeadlineEmbedding(inner, time.monotonic() + 60, threading.Event(), {}, calls, "p_a").embed
        with self.assertRaises(urllib.error.HTTPError):
            embed(["一"])
        with self.assertRaises(ProviderHeld):
            embed(["一"])
        self.assertEqual(len(inner.asked), 1)
        self.assertEqual(self.text(self.Refusing(0), calls).chat_json([], {}, "turn"), {"ok": True})      # (who writes is not held by that)

    def test_a_refusal_counts_though_nobody_waits_for_the_call_any_more(self):
        """The turn is cancelled while its call is upstream; the refusal that comes then holds the others all the same."""
        told, out, calls = [], threading.Event(), ModelCalls(4)
        calls.refusal = lambda *said: told.append(said)
        inner, cancelled = self.Refusing(1, 20, together=2), threading.Event()
        real = inner.chat_json
        inner.chat_json = lambda *a: (out.set(), real(*a))[1]
        thread = threading.Thread(target=lambda: self.assertRaises(TimeoutError, self.text(inner, calls, 30, cancelled).chat_json, [], {}, "turn"))
        thread.start()
        self.assertTrue(out.wait(5))
        cancelled.set()
        thread.join(5)
        self.assertEqual((calls.left_by("p_a"), told), (1, []))
        inner.together.wait(5)                                      # the provider answers now
        end = time.monotonic() + 5
        while calls.live and time.monotonic() < end:
            time.sleep(0.01)
        self.assertEqual([(kind, round(seconds)) for kind, seconds, _ in told], [("text", 20)])
        self.assertGreater(calls.turn_opens(), time.monotonic() + 18)
        self.assertFalse(calls.keep("t_other"))

    def test_a_call_cancelled_before_it_goes_out_does_not_and_takes_nothing(self):
        """The player cancels in the very moment the wait is over: the slot was given, the call is not made."""
        for kept in (False, True):
            inner, cancelled, calls = self.Refusing(0), threading.Event(), ModelCalls(4)
            if kept:
                self.assertTrue(calls.keep("t_1"))
            calls.pace.held["text"] = time.monotonic() + 1.3
            told = []

            def waiting():
                told.append(1)
                if len(told) == 2:                                  # `held` is over: the slot is taken, nothing sent yet
                    cancelled.set()
            calls.waiting = waiting
            text = DeadlineText(inner, time.monotonic() + 10, cancelled, {"turn": "t_1"}, calls, "p_a")
            with self.assertRaises(TimeoutError):
                text.chat_json([], {}, "turn")
            end = time.monotonic() + 5
            while calls.live and time.monotonic() < end:
                time.sleep(0.01)
            self.assertEqual((inner.asked, list(calls.pace.sent), calls.live, calls.kept), ([], [], 0, {"t_1": 2} if kept else {}))

    def test_what_is_kept_for_a_turn_is_taken_by_nobody_else(self):
        calls, now = ModelCalls(16, per_minute=5), time.monotonic()
        self.assertEqual([calls.keep(f"t_{n}") for n in range(3)], [True, True, False])
        never = threading.Event()
        extra = lambda: calls.take("p_x", never, time.monotonic() + 0.3, kind="text", waits=True, box={"turn": "t_x"})      # noqa: E731
        self.assertIsNotNone(extra())                               # the fifth is nobody's
        box = {"turn": "t_x"}
        self.assertIsNone(calls.take("p_x", never, time.monotonic() + 0.3, kind="text", waits=True, box=box))
        self.assertTrue(box["busy"])
        with self.assertRaises(ProviderHeld):
            calls.take("p_x", never, now + 9, kind="text", box={"turn": "t_0"})      # nor may a turn's own recall have it
        self.assertIsNone(calls.take("p", never, time.monotonic() + 0.3, kind="text", waits=True, box={"turn": "t_0"}))       # nor what it waits for besides
        for turn in ("t_0", "t_0", "t_1"):
            self.assertIsNotNone(calls.take("p", never, now + 9, kind="text", waits=True, keeps=True, box={"turn": turn}))
        self.assertIsNone(extra())
        calls.release("t_1")
        self.assertIsNotNone(extra())

    def test_a_decision_asked_of_the_text_model_goes_by_its_pace_and_its_refusal_is_heard(self):
        """Its adapter makes a result of the refusal and raises nothing: also a decision service of its own, which is of another kind."""
        questions = {"m1": {"type": "yes_no", "instructions": "x", "criteria": {}}}

        def ask(decision, calls):
            return DeadlineDecision(decision, time.monotonic() + 60, threading.Event(), {}, calls, "p_a").evaluate({}, questions)
        inner, calls = self.Refusing(1, 30), ModelCalls(4, per_minute=4)
        inner.capabilities = lambda: Capability(configured=True)
        self.assertEqual(ask(Tally().metered(ModelSet(decision=TextBackedDecision(inner))).decision, calls)["status"], "error")
        self.assertEqual((len(calls.pace.sent), round(calls.pace.held["text"] - time.monotonic())), (0, 30))
        taken, counted = self.Refusing(0), ModelCalls(4, per_minute=4)
        taken.capabilities = inner.capabilities
        ask(TextBackedDecision(taken), counted)
        self.assertEqual((len(taken.asked), len(counted.pace.sent)), (1, 1))
        with self.assertRaises(ProviderHeld):
            ask(TextBackedDecision(inner), calls)
        self.assertEqual(len(inner.asked), 1)
        calls = ModelCalls(4, per_minute=4)

        class Full(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                self.rfile.read(int(self.headers["Content-Length"]))
                self.send_response(429)
                self.send_header("Retry-After", "30")
                self.end_headers()

            def log_message(self, *_):
                pass
        with http.server.HTTPServer(("127.0.0.1", 0), Full) as service:
            thread = threading.Thread(target=service.handle_request)
            thread.start()
            self.assertEqual(ask(DecisionHTTP(f"http://127.0.0.1:{service.server_port}/x"), calls)["status"], "error")
            thread.join(5)
        self.assertEqual((len(calls.pace.sent), calls.pace.held["text"], round(calls.pace.held["decision"] - time.monotonic())), (0, 0.0, 30))

    def test_support_asks_at_the_same_pace_beside_what_is_kept_for_turns(self):
        calls, stop = ModelCalls(4, per_minute=4), threading.Event()
        inner = self.Refusing(1, 1.2)
        self.assertEqual(calls.ask_apart(lambda: inner.chat_json, stop, 10), {"ok": True})
        self.assertEqual((len(inner.asked), len(calls.pace.sent), calls.live), (2, 1, 0))      # (what was refused was not taken)
        self.assertGreaterEqual(inner.asked[1] - inner.asked[0], 1.2)
        self.assertTrue(calls.keep("t_1"))
        with self.assertRaises(TimeoutError):
            with mock.patch.object(calls.pace, "per_minute", 3):
                calls.ask_apart(lambda: inner.chat_json, stop, 0.3)
        stop.set()
        with self.assertRaises(TimeoutError):
            with mock.patch.object(calls.pace, "per_minute", 3):
                calls.ask_apart(lambda: inner.chat_json, stop, 30)
        self.assertEqual(len(inner.asked), 2)

    def test_support_goes_behind_the_turns_that_wait(self):
        """As many of it as there may be, without a pause: a turn begins as soon as there is room for it all the same, and support goes on
        where there is room for both."""
        with mock.patch.object(play_pace, "MINUTE", 1.5):
            calls, stop, answered = ModelCalls(64, per_minute=20), threading.Event(), []

            def support():
                with contextlib.suppress(TimeoutError):
                    while not stop.is_set():
                        calls.ask_apart(lambda: lambda: answered.append(1), stop, 60)
            threads = [threading.Thread(target=support, daemon=True) for _ in range(8)]
            [t.start() for t in threads]
            time.sleep(1)
            self.assertFalse(calls.keep("t_1"))
            calls.turns_wait, began = True, time.monotonic()
            while not calls.keep("t_1"):
                self.assertLess(time.monotonic() - began, 1.8)
                time.sleep(0.02)
            calls.turns_wait, before = False, len(answered)
            time.sleep(1.7)
            self.assertGreater(len(answered), before + 10)
            stop.set()
            [t.join(5) for t in threads]

    def test_a_call_that_had_its_slot_does_not_go_out_into_a_wait_that_began_since(self):
        """Another's refusal comes between the two: it waits again, and has not lost what was kept for it."""
        inner, calls = self.Refusing(0), ModelCalls(4)
        self.assertTrue(calls.keep("t_1"))
        real, told = calls.begins, []

        def begins(call, deadline, *service):
            if not told:
                told.append((len(calls.pace.sent), calls.kept["t_1"]))
                calls.refused(1.2, kind="text")
            return real(call, deadline, *service)
        calls.begins, began = begins, time.monotonic()
        text = DeadlineText(inner, time.monotonic() + 10, threading.Event(), {"turn": "t_1"}, calls, "p_a")
        self.assertEqual(text.chat_json([], {}, "turn"), {"ok": True})
        self.assertEqual((told, len(inner.asked), len(calls.pace.sent), calls.kept["t_1"], calls.live, calls.blocked), ([(1, 1)], 1, 1, 1, 0, 0))
        self.assertGreaterEqual(inner.asked[0] - began, 1.2)

    def test_a_refused_plan_does_not_cost_the_turn_its_narration(self):
        """Twenty a minute, all of it taken or kept: the plan is asked for again, and the narration has its own place still."""
        calls, now = ModelCalls(16, per_minute=20), time.monotonic()
        with calls.cond:
            for _ in range(16):
                calls.pace.asked(now)
        self.assertEqual([calls.keep("t_1"), calls.keep("t_2"), calls.keep("t_3")], [True, True, False])
        inner = self.Refusing(1, 1)
        one, other = (DeadlineText(m, now + 6, threading.Event(), {"turn": turn}, calls, "p") for m, turn in ((inner, "t_1"), (self.Refusing(0), "t_2")))
        for text in (one, other):
            for name in ("turn_plan", "turn"):
                self.assertEqual(text.chat_json([], {}, name), {"ok": True})
        self.assertEqual((len(inner.asked), len(calls.pace.sent), calls.kept), (3, 20, {"t_1": 0, "t_2": 0}))

    def test_how_long_no_turn_could_begin_is_known_by_what_changed_and_not_by_who_looks(self):
        with mock.patch.object(play_pace, "MINUTE", 2.0):
            calls = ModelCalls(16, per_minute=20)
            for _ in range(19):
                calls.ask_apart(lambda: lambda: None, threading.Event(), 5)      # the nineteenth leaves room for one, and a turn needs two
            time.sleep(2.6)                                          # nobody asks; it opened by itself after two seconds
            self.assertAlmostEqual(calls.shut_for(), 2.0, delta=0.3)
            before = calls.shut_for()
            time.sleep(0.3)
            self.assertEqual(calls.shut_for(), before)
            calls.refused(5, kind="text")
            time.sleep(0.4)
            self.assertAlmostEqual(calls.shut_for() - before, 0.4, delta=0.2)

    def test_any_other_failure_is_what_it_was(self):
        for failure in (refusal(None, 503), refusal(5, 500), ConnectionResetError()):
            inner = mock.Mock(chat_json=mock.Mock(side_effect=failure))
            with self.assertRaises(type(failure)):
                self.text(inner, ModelCalls(4)).chat_json([], {}, "turn")
            self.assertEqual(inner.chat_json.call_count, 1)


class ServiceTests(CrowdCase):
    def slowly(self, a_minute: int, **play):
        """A server that asks for fewer texts a minute than an operator may set: so that few turns tell what many would."""
        self.start(model_calls_per_minute=play_pace.LEAST_A_MINUTE, **play)
        self.service.calls.pace.per_minute = a_minute

    def ticking(self):
        """The periodic work, as a server does it every second."""
        stop = threading.Event()

        def tick():
            while not stop.wait(0.1):
                self.service.tick()
        thread = threading.Thread(target=tick, daemon=True)
        thread.start()
        self.addCleanup(thread.join, 5)
        self.addCleanup(stop.set)

    def refusing(self, name: str, times: int, seconds: float):
        """The model refuses the first `times` calls of this kind."""
        real, left = self.model.chat_json, [times]

        def chat_json(messages, schema, kind, temperature=None):
            if kind == name and left[0] > 0:
                left[0] -= 1
                raise refusal(seconds)
            return real(messages, schema, kind, temperature)
        self.model.chat_json = chat_json

    def test_a_turn_that_is_refused_half_way_waits_says_so_and_commits(self):
        self.start(max_running_turns=4, zone_running_max=4)
        (a,) = self.crowd(1)
        self.refusing("turn", 1, 2.5)
        turn = self.send(a)
        thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn['id']}/events")
        self.until(lambda: self.seen(a, turn).get("held"))
        self.assertEqual(self.seen(a, turn)["status"], "running")
        ended = self.wait_turn(a, turn["id"])
        self.assertEqual((ended["status"], "held" in ended), ("committed", False))
        thread.join(10)
        events = [(e["event"], e["data"].get("held")) for e in box["result"][2] if e["event"] in ("started", "held", "committed")]
        self.assertEqual(events, [("started", None), ("held", True), ("held", False), ("committed", None)])
        self.assertIn("the model provider takes no more calls (texts): none for 2 s, then at most 20 texts a minute", self.log.getvalue())
        self.assertNotIn("voided", self.log.getvalue())

    def test_who_comes_meanwhile_waits_in_the_queue_and_is_told_how_long(self):
        self.start(max_running_turns=4, zone_running_max=4)
        self.ticking()
        crowd = self.crowd(3)
        with self.service.lock:
            self.service.usual.extend([1.0] * play_module.USUAL_LEAST)
        self.refusing("turn_plan", 1, 12)
        first = self.send(crowd[0])
        self.until(lambda: self.seen(crowd[0], first).get("held"))
        late = [self.send(c) for c in crowd[1:]]
        self.assertEqual([(t["status"], t["position"], t["starts_in"]) for t in late], [("queued", 0, 20)] * 2)
        self.assertTrue(self.service.calls.turns_wait)              # (support goes behind them)
        asked = len(self.asked)
        time.sleep(1.5)                                             # (the periodic work looks at the queue meanwhile)
        self.assertEqual((len(self.asked), [self.seen(c, t)["status"] for c, t in zip(crowd[1:], late)]), (asked, ["queued"] * 2))
        with self.service.calls.cond:
            self.service.calls.pace.held["text"] = time.monotonic()
        for c, t in zip(crowd, [first, *late]):
            self.assertEqual(self.wait_turn(c, t["id"], timeout=15)["status"], "committed")
        self.assertFalse(self.service.calls.turns_wait)

    def test_a_crowd_is_played_at_the_number_the_operator_set_and_nobody_is_lost(self):
        """Eight turns, sixteen texts; six a second of a model that would refuse the seventh."""
        with mock.patch.object(play_pace, "MINUTE", 1.0):
            self.slowly(6, max_running_turns=8, zone_running_max=8)
            self.ticking()
            real, sent, refused = self.model.chat_json, [], []

            def chat_json(messages, schema, name, temperature=None):
                now = time.monotonic()
                sent.append(now)
                if sum(at > now - 0.95 for at in sent) > 6:
                    refused.append(now)
                    raise refusal(1)
                return real(messages, schema, name, temperature)
            self.model.chat_json = chat_json
            crowd = self.crowd(8)
            turns = [self.send(c) for c in crowd]
            self.assertEqual([self.wait_turn(c, t["id"], timeout=30)["status"] for c, t in zip(crowd, turns)], ["committed"] * 8)
            self.assertEqual((len(sent), refused), (16, []))

    def test_a_wait_longer_than_the_turns_time_costs_the_player_nothing_and_says_what_to_do(self):
        """Given back though every refund of the hour is used, and no void of theirs."""
        self.start(max_running_turns=4, turn_timeout_seconds=20, refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        (a,) = self.crowd(1)
        with self.service.lock:
            self.assertTrue(self.service._may_refund(a.player_id))
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]      # noqa: E731
        before = left()
        for name in ("turn_plan", "turn"):
            self.refusing(name, 1, 100)
            turn = self.send(a)
            ended = self.wait_turn(a, turn["id"])
            self.assertEqual((ended["status"], ended["error"]["code"], ended["error"]["message"]),
                             ("voided", "provider_busy", "現在人多，這句沒有送出去，請再送一次。"))
            self.assertEqual((left(), len(self.service.voids.events.get(a.player_id, ()))), (before, 0))
            self.assertEqual(self.service.calls.kept, {})
            with self.service.calls.cond:
                self.service.calls.pace = play_pace.Pace()
        self.assertEqual(self.play_turn(a, "#look 四處看看堤岸")["status"], "committed")

    def test_the_time_the_provider_stops_everybody_is_no_part_of_the_queues(self):
        self.start(max_running_turns=1, queue_timeout_seconds=1.5)
        a, b = self.crowd(2)
        with self.service.calls.cond:
            self.service.calls.pace.held["text"] = time.monotonic() + 3
        late = [self.send(c) for c in (a, b)]
        self.door.clear()                                            # and then the first takes its time
        time.sleep(2.5)
        self.assertEqual([self.seen(c, t)["status"] for c, t in zip((a, b), late)], ["queued"] * 2)
        self.ticking()
        self.until(lambda: self.seen(a, late[0])["status"] == "running", timeout=5)
        ended = self.wait_turn(b, late[1]["id"], timeout=10)           # who waits for that one alone waits on the queue's own time
        self.assertEqual(ended["error"]["code"], "queue_timeout")
        self.door.set()
        self.assertEqual(self.wait_turn(a, late[0]["id"])["status"], "committed")

    def test_three_at_once_do_not_take_the_texts_of_each_other(self):
        """Room for four a minute, and three who wait when the provider takes calls again: two begin, both to their end, and the third when
        there is room for all it needs."""
        with mock.patch.object(play_pace, "MINUTE", 3.0):
            self.slowly(4, max_running_turns=4, zone_running_max=4, turn_timeout_seconds=8)
            crowd = self.crowd(3)
            self.door.clear()
            with self.service.calls.cond:
                self.service.calls.pace.held["text"] = time.monotonic() + 1
            turns = [self.send(c) for c in crowd]
            self.assertEqual([self.seen(c, t)["status"] for c, t in zip(crowd, turns)], ["queued"] * 3)
            self.ticking()
            self.until(lambda: len(self.at_door) == 2)
            self.assertEqual([self.seen(c, t)["status"] for c, t in zip(crowd, turns)], ["running", "running", "queued"])
            self.door.set()
            self.assertEqual([self.wait_turn(c, t["id"])["status"] for c, t in zip(crowd, turns)], ["committed"] * 3)

    def test_a_turn_that_has_a_plan_to_go_on_with_does_not_wait_for_another(self):
        """The review's case: room for two in the minute, both kept for the turn; the rules refuse the flag of its first plan, which is good
        without it. Made again it would have to wait for others' texts to be a minute old: the turn goes on with what it has."""
        with mock.patch.object(play_pace, "MINUTE", 6.0):
            for others, asked, again in ((2, ["turn_plan", "turn"], False), (0, ["turn_plan", "turn_plan", "turn"], True)):
                with self.subTest(others=others):
                    self.setUp()
                    self.slowly(4, turn_timeout_seconds=10)
                    self.model.scripts["#early"] = (plan("訊息送到了", [], ["tide_message_delivered"]), scene("石頭上只有水痕。"))
                    a = self.player("1001", "阿石")
                    with self.service.calls.cond:
                        for _ in range(others):
                            self.service.calls.pace.asked(time.monotonic())
                    began = time.monotonic()
                    turn = self.play_turn(a, "#early 我把銅盤對上潮時石")
                    self.assertLess(time.monotonic() - began, 3)
                    self.assertEqual((turn["status"], turn["state"]["flags"], [name for _, name in self.model.calls]), ("committed", [], asked))
                    self.assertEqual("a turn was planned again: plan_flag " in self.log.getvalue(), again)
                    self.assertEqual((self.service.calls.kept, self.service.calls.blocked), ({}, 0))

    def test_a_second_plan_the_provider_refuses_is_left_out_and_the_narration_waits_its_time(self):
        self.start()
        self.model.scripts["#early"] = (plan("訊息送到了", [], ["tide_message_delivered"]), scene("石頭上只有水痕。"))
        real, seen = self.model.chat_json, []

        def chat_json(messages, schema, kind, temperature=None):
            seen.append(kind)
            if seen == ["turn_plan", "turn_plan"]:
                raise refusal(1)
            return real(messages, schema, kind, temperature)
        self.model.chat_json = chat_json
        turn = self.play_turn(self.player("1001", "阿石"), "#early 我把銅盤對上潮時石")
        self.assertEqual((turn["status"], turn["state"]["flags"], seen), ("committed", [], ["turn_plan", "turn_plan", "turn"]))
        self.assertNotIn("planned again", self.log.getvalue())

    def test_a_wait_is_reckoned_with_the_texts_that_were_asked_for_once(self):
        """Four a minute; the turn that runs has asked for both of its own, and is about 20 seconds from its end: so is the next."""
        self.slowly(4, max_running_turns=4)
        a, b = self.crowd(2)
        self.door.clear()
        self.send(a)
        self.until(lambda: self.at_door)
        with self.service.lock:
            self.service.usual.extend([40.0] * play_module.USUAL_LEAST)
            next(iter(self.service.running)).began = time.monotonic() - 21
        self.assertEqual(self.send(b)["starts_in"], 20)
        self.door.set()

    def test_who_comes_back_is_told_that_the_wait_is_over(self):
        self.start(max_running_turns=4)
        (a,) = self.crowd(1)
        self.refusing("turn", 1, 2)
        self.door.clear()                                            # (the narration is asked for again, and takes its time)
        turn = self.send(a)
        path = f"/play/v1/turns/{turn['id']}/events"
        self.door.set()
        first = self.events(a, path, stop_after=2)[2]
        self.assertEqual([(e["event"], e["data"]) for e in first], [("started", {}), ("held", {"held": True})])
        self.door.clear()
        self.until(lambda: self.at_door)
        (told,) = self.events(a, path, last=first[0]["id"], stop_after=1)[2]
        self.assertEqual((told["event"], told["data"]), ("held", {"held": False}))
        self.door.set()
        self.assertEqual(self.wait_turn(a, turn["id"])["status"], "committed")

    def test_support_waits_too(self):
        class Asked(EchoSupport):
            paced = staticmethod(lambda prepare: prepare()())

            def answer(self, identity, text, context):
                return self.paced(lambda: lambda: super(Asked, self).answer(identity, text, context))
        self.support = Asked()
        self.start()
        (a,) = self.crowd(1)
        with self.service.calls.cond:
            self.service.calls.pace.held["text"] = began = time.monotonic() + 1.5
        sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "在嗎"})
        self.assertEqual(sent[0], 202, sent[3])
        ident = sent[3]["message"]["id"]
        self.until(lambda: a.call("GET", f"/play/v1/support/messages/{ident}")[3]["message"]["status"] == "answered")
        self.assertGreaterEqual(time.monotonic(), began)
        self.assertEqual(len(self.service.calls.pace.sent), 1)

    def test_what_a_player_had_deleted_while_support_waited_is_not_sent(self):
        """The message was taken and its history read; it waits for the provider, and the data goes. Nothing of it goes out after that. Another
        player's, who waits beside it, goes out as things are by then."""
        asked = []

        class Model:
            def chat_json(self, messages, schema, name, temperature=None):
                asked.append(str(messages))
                return {"reply": "收到。"}
        self.support = ModelSupport(Model(), "你是測試用的嚮導。")
        self.start()
        a, b = self.crowd(2)
        for client, word in ((a, "霜十七"), (b, "鯨九三")):
            self.play_turn(client, f"#look 我說{word}")
            self.assertEqual(self.ask(client, f"之前問過{word}")["status"], "answered")
        self.assertEqual([("霜十七" in said, "鯨九三" in said) for said in asked], [(True, False), (False, True)])
        asked.clear()
        with self.service.calls._changing():
            self.service.calls.pace.held["text"] = time.monotonic() + 2.5
        waits = [self.ask(client, f"再問一次{word}", wait=False) for client, word in ((a, "霜十七"), (b, "鯨九三"))]
        time.sleep(0.5)
        sent = len(self.service.calls.pace.sent)
        self.service.delete_actions(a.player_id)
        self.until(lambda: self.reply(b, waits[1])["status"] == "answered")
        self.until(lambda: not self.service.support_running)
        self.assertEqual([("霜十七" in said, "鯨九三" in said) for said in asked], [(False, True)])
        self.assertEqual(len(self.service.calls.pace.sent), sent + 1)
        self.assertEqual(self.ask(a, "你好")["status"], "answered")
        self.assertNotIn("霜十七", asked[-1])

    def test_support_that_waited_says_what_is_so_by_then(self):
        asked = []

        class Model:
            def chat_json(self, messages, schema, name, temperature=None):
                asked.append(str(messages))
                return {"reply": "收到。"}
        self.support = ModelSupport(Model(), "你是測試用的嚮導。")
        self.start()
        (a,) = self.crowd(1)
        with self.service.calls._changing():
            self.service.calls.pace.held["text"] = time.monotonic() + 1.5
        waits = self.ask(a, "我在哪", wait=False)
        time.sleep(0.4)
        self.service.move_player(a.player_id, "zone-b")
        self.until(lambda: self.reply(a, waits)["status"] == "answered")
        self.assertIn("zone-b", asked[0])
        self.assertNotIn("zone-a", asked[0].split("最近的回合")[0].split("狀態")[1].split("世界")[0])

    def ask(self, client, text, wait=True):
        status, _, _, body = client.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": text})
        self.assertEqual(status, 202, body)
        if not wait:
            return body["message"]["id"]
        self.until(lambda: self.reply(client, body["message"]["id"])["status"] != "pending")
        return self.reply(client, body["message"]["id"])

    @staticmethod
    def reply(client, ident):
        return client.call("GET", f"/play/v1/support/messages/{ident}")[3].get("message") or {"status": "gone"}

    def test_a_stop_while_waiting_refunds_the_same_at_shutdown_and_startup(self):
        self.support = ModelSupport(self.model, "你是測試用的嚮導。")
        settings = dict(refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        self.start(**settings)
        (a,) = self.crowd(1)
        limits = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]  # noqa: E731
        for count, deferred in enumerate((False, True), 1):
            with self.subTest(deferred=deferred):
                before = limits()
                with self.service.lock:
                    self.assertTrue(self.service._may_refund(a.player_id))
                    self.service.support_refunds.take(a.player_id, self.now())
                self.refusing("turn", 1, 10)
                turn = self.send(a)
                self.until(lambda: self.seen(a, turn).get("held"))
                message = self.ask(a, "在嗎", wait=False)
                self.assertEqual(self.reply(a, message)["status"], "pending")
                if deferred:
                    with mock.patch.object(self.service, "_write_end", return_value=OSError()), \
                         mock.patch.object(self.service, "_write_message_end", return_value=OSError()):
                        self.stopper()
                else:
                    self.stopper()
                for kind in ("support", "turns"):
                    self.assertEqual(self.service.daily.count(a.player_id, kind, self.now()), int(deferred))
                self.start(**settings)
                self.assertEqual(self.seen(a, turn)["error"]["code"], "server_restarted")
                self.assertEqual(self.reply(a, message)["status"], "failed")
                self.assertFalse(self.service.support_refunds.events.get(a.player_id))
                self.assertFalse(self.service.refunds.events.get(a.player_id))
                self.assertEqual(self.service.daily.count(a.player_id, "turn_refunds", self.now()), count)
                after = limits()
                for key in ("support_remaining_today", "turns_remaining_today"):
                    with self.subTest(key=key):
                        self.assertEqual(after[key], before[key])

    def test_daily_turn_refunds_include_early_refusals_and_survive_restart(self):
        limits = RateLimits(enabled=True, turns_per_day=1)
        self.start(rate_limits=limits, turn_timeout_seconds=20)
        (a,) = self.crowd(1)
        for charged in (False, True, False):
            self.refusing("turn_plan", 1, 100)
            ended = self.wait_turn(a, self.send(a)["id"])
            self.assertEqual(ended["error"]["code"], "provider_busy")
            self.assertNotIn("details", ended["error"])
            self.assertFalse(self.service.voids.events.get(a.player_id))
            self.assertFalse(self.service.refunds.events.get(a.player_id))
            self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), int(charged))
            self.assertEqual(self.service.turn_minute.remaining(a.player_id, self.now()), limits.turns_per_minute - charged)
            if charged:
                self.clock[0] += 16 * 3600
                a = self.login("1001")
            self.restart(rate_limits=limits, turn_timeout_seconds=20)

    def test_a_turn_crossing_midnight_uses_the_refund_cap_of_its_charge(self):
        self.clock[0] += 16 * 3600 - 1
        self.start(rate_limits=RateLimits(enabled=True, turns_per_day=1))
        (a,) = self.crowd(1)
        self.assertEqual(self.play_turn(a, "#bad 讓潮鐘響")["status"], "voided")
        self.door.clear()
        self.addCleanup(self.door.set)
        sent = self.send(a)
        self.until(lambda: self.at_door)
        turn = self.service.turn_index[sent["id"]]
        self.clock[0] += 2
        self.service._turn_timeout(turn)
        self.door.set()
        self.assertEqual(self.wait_turn(a, turn.id)["error"]["code"], "turn_timeout")
        self.assertIsNotNone(turn.rec["quota"])
        self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), 0)

    def test_support_after_midnight_cannot_reset_a_running_turns_refund_cap(self):
        self.support = EchoSupport()
        self.clock[0] += 16 * 3600 - 1
        self.start(rate_limits=RateLimits(enabled=True, turns_per_day=1), refunds_per_hour=2)
        (a,) = self.crowd(1)
        self.assertEqual(self.play_turn(a, "#bad 讓潮鐘響")["status"], "voided")
        self.door.clear()
        self.addCleanup(self.door.set)
        sent = self.send(a)
        self.until(lambda: self.at_door)
        turn = self.service.turn_index[sent["id"]]
        remaining = self.service.refunds.remaining(a.player_id, self.now())
        self.clock[0] += 2
        status, _, _, _ = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "我卡住了"})
        self.assertEqual(status, 202)
        self.service._turn_timeout(turn)
        self.door.set()
        self.assertEqual(self.wait_turn(a, turn.id)["error"]["code"], "turn_timeout")
        self.assertEqual(self.service.refunds.remaining(a.player_id, self.now()), remaining)
        self.assertIsNotNone(turn.rec["quota"])
        self.assertEqual(self.service.daily.count(a.player_id, "turn_refunds", self.now()), 0)

    def test_queued_cancellations_and_concurrent_voids_share_only_their_owners_cap(self):
        self.start(rate_limits=RateLimits(enabled=True, turns_per_day=1), zone_running_max=2)
        a, b = self.crowd(2)
        self.service.calls.refused(100, kind="text")
        queued = self.send(a)
        self.assertEqual(queued["status"], "queued")
        self.assertEqual(self.service.cancel_turn(a.player_id, queued["id"])[0], 200)
        with self.service.calls.cond:
            self.service.calls.pace = play_pace.Pace()
        self.door.clear()
        self.addCleanup(self.door.set)
        sent = [self.send(c) for c in (a, b)]
        self.until(lambda: len(self.at_door) == 2)
        with self.service.lock:
            for item in sent:
                turn = self.service.turn_index[item["id"]]
                self.service._turn_timeout(turn)
                self.service._turn_timeout(turn)
        self.door.set()
        for c, item, charged in zip((a, b), sent, (1, 0)):
            self.assertEqual(self.wait_turn(c, item["id"])["error"]["code"], "turn_timeout")
            self.assertEqual(self.service.daily.count(c.player_id, "turns", self.now()), charged)
            self.assertEqual(len(self.service.refunds.events.get(c.player_id, ())), 1 - charged)

    def test_a_refund_recovered_from_the_turn_record_counts_once(self):
        limits = RateLimits(enabled=True, turns_per_day=2)
        self.start(rate_limits=limits)
        (a,) = self.crowd(1)
        daily = self.service.daily
        save = daily.save

        def interrupted(*args, **kw):
            if not daily.open:
                raise OSError("quota write interrupted")
            return save(*args, **kw)

        with mock.patch.object(daily, "save", interrupted):
            self.assertEqual(self.play_turn(a, "#bad 讓潮鐘響")["status"], "voided")
            self.stopper()
        for _ in range(2):
            self.restart(rate_limits=limits)
            self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), 0)
        for charged in (0, 1):
            self.assertEqual(self.play_turn(a, "#bad 讓潮鐘響")["status"], "voided")
            self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), charged)

    def test_running_cancellation_wins_over_the_deadline_while_held(self):
        self.start(rate_limits=RateLimits(enabled=True), turn_timeout_seconds=20)
        (a,) = self.crowd(1)
        self.refusing("turn", 1, 5)
        sent = self.send(a)
        self.until(lambda: self.seen(a, sent).get("held"))
        service = self.service
        with service.lock:
            turn = service.turn_index[sent["id"]]
            self.assertEqual(service.cancel_turn(a.player_id, turn.id)[0], 202)
            service._turn_timeout(turn)
        ended = self.wait_turn(a, turn.id)
        self.assertEqual(ended["error"]["code"], "cancelled")
        self.assertIsNotNone(turn.rec["quota"])
        self.assertFalse(service.refunds.events.get(a.player_id))
        self.assertEqual(len(service.voids.events[a.player_id]), 1)

    def test_a_padded_narration_counts_before_a_refused_rewrite(self):
        self.start(turn_timeout_seconds=20, refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        (a,) = self.crowd(1)
        real = self.model.chat_json
        before = a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]
        for spent in (0, 1):
            calls = []

            def chat_json(*args, **kw):
                name = args[2] if len(args) > 2 else kw["name"]
                calls.append(name)
                if calls.count(name) == 2:
                    error = refusal(100)
                    self.addCleanup(error.close)
                    raise error
                reply = real(*args, **kw)
                return parse_model_json(json.dumps(reply) + "\nOK") if name == "turn" else reply

            with mock.patch.object(self.model, "chat_json", chat_json):
                ended = self.wait_turn(a, self.send(a)["id"])
            self.assertEqual(calls, ["turn_plan", "turn", "turn"])
            self.assertEqual(ended["error"]["code"], "provider_busy")
            self.assertEqual(ended["error"].get("details"), {"unfinished": True})
            self.assertEqual(len(self.service.voids.events[a.player_id]), spent + 1)
            self.assertEqual(len(self.service.refunds.events[a.player_id]), 1)
            limits = a.call("GET", "/play/v1/session")[3]["session"]["limits"]
            self.assertEqual(limits["turns_remaining_today"], before - spent)
            with self.service.calls.cond:
                self.service.calls.pace = play_pace.Pace()

    def test_a_refused_retry_counts_only_an_object_as_a_narration(self):
        self.start(refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        (a,) = self.crowd(1)
        with self.service.lock:
            self.assertTrue(self.service._may_refund(a.player_id))
        real = self.model.chat_json
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]  # noqa: E731
        for raw, candidate in (("null", False), ("[]", False), ("true", False), ("null OK", False), ([{}], True), ("{} OK", True)):
            before, voids = left(), len(self.service.voids.events.get(a.player_id, ()))

            def chat_json(*args, **kw):
                if (args[2] if len(args) > 2 else kw["name"]) != "turn":
                    return real(*args, **kw)
                self.service.calls.refused(100, kind="text")
                return parse_model_json(raw) if isinstance(raw, str) else raw

            with self.subTest(raw=raw), mock.patch.object(self.model, "chat_json", chat_json):
                ended = self.wait_turn(a, self.send(a)["id"])
                self.assertEqual(ended["error"]["code"], "provider_busy")
                self.assertEqual(ended["error"].get("details"), {"unfinished": True} if candidate else None)
                self.assertEqual(left(), before - candidate)
                self.assertEqual(len(self.service.voids.events.get(a.player_id, ())), voids + candidate)
            with self.service.calls.cond:
                self.service.calls.pace = play_pace.Pace()

    def test_a_refused_replan_has_no_narration(self):
        self.start(turn_timeout_seconds=20, refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        (a,) = self.crowd(1)
        with self.service.lock:
            self.assertTrue(self.service._may_refund(a.player_id))
        calls = []
        real = self.model.chat_json

        def chat_json(*args, **kw):
            calls.append(args[2] if len(args) > 2 else kw["name"])
            if len(calls) > 1:
                error = refusal(100)
                self.addCleanup(error.close)
                raise error
            reply = real(*args, **kw)
            del reply["beat"]
            return reply

        with mock.patch.object(self.model, "chat_json", chat_json):
            ended = self.wait_turn(a, self.send(a)["id"])
        self.assertEqual(calls, ["turn_plan", "turn_plan"])
        self.assertEqual(ended["error"]["code"], "provider_busy")
        self.assertNotIn("details", ended["error"])
        self.assertFalse(self.service.voids.events.get(a.player_id))
        self.assertIsNone(self.service.turn_index[ended["id"]].rec["quota"])

    def test_a_refused_retry_without_an_answer_is_not_a_rewrite(self):
        self.start(turn_timeout_seconds=20, refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        (a,) = self.crowd(1)
        real = self.model.chat_json
        before = a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]
        for kind in ("turn_plan", "turn"):
            failures = [urllib.error.URLError("offline"), refusal(100)]
            self.addCleanup(failures[-1].close)

            def chat_json(*args, **kw):
                if (args[2] if len(args) > 2 else kw["name"]) == kind:
                    raise failures.pop(0)
                return real(*args, **kw)

            with self.subTest(kind=kind), mock.patch.object(self.model, "chat_json", chat_json):
                ended = self.wait_turn(a, self.send(a)["id"])
                self.assertEqual(failures, [])
                self.assertEqual(ended["error"]["code"], "provider_busy")
                self.assertNotIn("details", ended["error"])
                for counter in (self.service.voids, self.service.refunds):
                    self.assertFalse(counter.events.get(a.player_id))
                limits = a.call("GET", "/play/v1/session")[3]["session"]["limits"]
                self.assertEqual(limits["turns_remaining_today"], before)
            with self.service.calls.cond:
                self.service.calls.pace = play_pace.Pace()

    def test_a_turn_that_only_lacks_its_rewriting_is_a_void_like_another(self):
        """It had its plan and a narration, which could not be used, and the third has no room: given back while a refund is left, and counted."""
        self.start(max_running_turns=4, turn_timeout_seconds=20, refunds_per_hour=1, rate_limits=RateLimits(enabled=True))
        (a,) = self.crowd(1)
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]      # noqa: E731
        before, real = left(), self.model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            made = real(messages, schema, name, temperature)
            if name == "turn":
                self.service.calls.refused(100, kind="text")        # (somebody else's refusal, while this one is written)
                return dict(made, narration="")
            return made
        self.model.chat_json = chat_json
        for spent in (0, 1):
            ended = self.wait_turn(a, self.send(a)["id"])
            self.assertEqual((ended["status"], ended["error"]["code"], ended["error"]["message"], ended["error"]["details"]),
                             ("voided", "provider_busy", "現在人多，這句沒有寫完，請再送一次。", {"unfinished": True}))        # (it was sent)
            self.assertEqual((left(), len(self.service.voids.events[a.player_id])), (before - spent, spent + 1))
            with self.service.calls.cond:
                self.service.calls.pace = play_pace.Pace()

    def test_a_deletion_waits_for_a_turn_the_provider_keeps_waiting(self):
        """Nothing of a turn goes out after its player's data is gone: the deletion begins when the turn is over."""
        self.start(max_running_turns=4)
        (a,) = self.crowd(1)
        self.refusing("turn", 1, 2)
        turn = self.send(a, "#look 我說霜十七")
        self.until(lambda: self.seen(a, turn).get("held"))
        self.service.delete_actions(a.player_id)
        said = [text for _, text in self.asked]
        self.assertTrue(any("霜十七" in text for text in said))
        time.sleep(1)
        self.assertEqual(len(self.asked), len(said))
        self.assertEqual(self.play_turn(a, "#look 四處看看堤岸")["status"], "committed")
        self.assertFalse(any("霜十七" in text for _, text in self.asked[len(said):]))

    def test_recall_that_is_refused_costs_the_turn_nothing(self):
        class Full(FakeEmbedding):
            def embed(self, texts):
                self.calls.append(texts)
                raise refusal(30)
        text, embedding = self.model, Full()
        self.model = ModelSet(text=text, embedding=embedding)
        self.start(max_running_turns=4, npc_memory_tier="COMPANION")
        (a,) = self.crowd(1)
        began = time.monotonic()
        for _ in range(3):
            self.assertEqual(self.play_turn(a, "#secret 我和船家說悄悄話")["status"], "committed")
        self.assertLess(time.monotonic() - began, 10)
        self.assertEqual(len(embedding.calls), 1)                   # (the second turn is the first with something to recall)
        self.model = text

    def test_what_is_asked_again_is_what_was_asked_with_its_own_fields_and_without_the_planners_guess(self):
        """Over HTTP, as a provider is asked: the plan and the text of one turn are each refused once. What goes again is the same to the
        byte: the fields of its kind of call (`extra_body_by_call`), whom the plan asks to remember (`from_memory`), engine words for the rest."""
        guess, sent, refused, answer = "老船家說他從沒聽過這件事", [], set(), self.model.chat_json

        class Provider(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                raw = self.rfile.read(int(self.headers["Content-Length"]))
                body = json.loads(raw)
                name = body["response_format"]["json_schema"]["name"]
                sent.append((name, raw, time.monotonic()))
                full = "#remember" in body["messages"][-1]["content"] and name not in refused
                if full:
                    refused.add(name)
                said = b"" if full else json.dumps({"choices": [{"message": {"content": json.dumps(answer(
                    body["messages"], body["response_format"]["json_schema"]["schema"], name))}, "finish_reason": "stop"}]}).encode()
                self.send_response(429 if full else 200)
                if full:
                    self.send_header("Retry-After", "1")
                self.send_header("Content-Length", str(len(said)))
                self.end_headers()
                self.wfile.write(said)

            def log_message(self, *_):
                pass
        provider = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Provider)
        threading.Thread(target=provider.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(provider.server_close)
        self.addCleanup(provider.shutdown)
        self.model.scripts["#remember"] = ({**plan(guess, ["老船家"]), FROM_MEMORY: ["老船家"]},
                                           scene("老船家放下手裡的繩子，想了想。", ["老船家"], [("老船家", "你說過，貝殼是撿來的。")]))
        text, self.model = self.model, OpenAICompatible(f"http://127.0.0.1:{provider.server_address[1]}/v1", "m", extra={"top_k": 7},
                                                        extra_by_call={"turn": {"reasoning_effort": "low"}})
        self.start(max_running_turns=4, npc_memory_tier="COMPANION")
        self.ticking()
        (a,) = self.crowd(1)
        self.assertEqual(self.play_turn(a, "#secret 我和船家說悄悄話")["status"], "committed")
        del sent[:]
        self.assertEqual(self.play_turn(a, "#remember 船家，你記得我說過什麼嗎？")["status"], "committed")
        self.assertEqual([name for name, _, _ in sent], ["turn_plan", "turn_plan", "turn", "turn"])
        for (name, first, at), (_, again, then) in (sent[:2], sent[2:]):
            self.assertEqual(first, again)
            self.assertGreaterEqual(then - at, 0.9)
            body = json.loads(again)
            self.assertEqual((body["top_k"], body.get("reasoning_effort")), (7, "low" if name == "turn" else None))
            self.assertEqual(FROM_MEMORY in body["response_format"]["json_schema"]["schema"]["properties"], name == "turn_plan")
            self.assertEqual(MEMORY_BEAT in body["messages"][-1]["content"], name == "turn")
        self.assertEqual(self.play_turn(a, "我再看看。")["status"], "committed")
        self.assertFalse([name for name, raw, _ in sent if guess in json.dumps(json.loads(raw), ensure_ascii=False)])
        self.model = text


if __name__ == "__main__":
    unittest.main()
