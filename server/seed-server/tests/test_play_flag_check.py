#!/usr/bin/env python3
"""`play.check_flags`: a flag is asked of once more, of the decision model, before a turn of the server establishes it.

    python server/seed-server/tests/test_play_flag_check.py
"""

from __future__ import annotations

import http.client
import http.server
import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PlayCase, StoryModel  # noqa: E402

from theseed.llm import FakeDecision, FakeText, ModelSet, OpenAICompatible, TextBackedDecision, TypedQuestionsHTTP, needed  # noqa: E402
from theseed_server.play import (TURN_TEXTS, DeadlineDecision, DeadlineText, DecisionHealth, ModelCalls,  # noqa: E402
                                 ProviderHeld)
from theseed_server.settings import PlaySettings, play_from_config  # noqa: E402

RELIC = "#relic 找銅盤"
MET = {"met": {"choice": None, "yes": True, "probability": None}}                # as a text model says it (`via: text`)


class FlagCheckTests(PlayCase):
    def played(self, answer: bool | None, **play):
        self.decision = FakeDecision({"undone": not answer, "done": False} if answer is not None else lambda state, questions: {"status": "error", "answers": {}})
        self.model = ModelSet(text=StoryModel(), decision=self.decision)
        self.start(**play)
        player = self.player("1001", "阿石")
        turn = self.play_turn(player, RELIC)
        self.assertEqual(turn["status"], "committed")
        return self.service.world.layer, self.service.world.players[next(iter(self.service.world.players))]

    def held(self, layer, player) -> bool:
        return "relic_found" in str(layer.shared_flags) + str(layer.world_flags) + str(player.personal_flags) + str(player.shared_flags)

    def test_only_a_yes_establishes_a_flag_and_the_log_says_why_not(self):
        for answer, flag, said in ((True, True, None), (False, False, "plan_flag_unmet"), (None, False, "plan_flag_unchecked")):
            with self.subTest(answer):
                self.setUp()
                self.assertEqual(self.held(*self.played(answer, check_flags=True)), flag)
                self.assertEqual([name for call in self.decision.calls for name in call["questions"]], ["undone", "done"] if answer is False else ["undone"])
                self.assertEqual("a flag was not established: " + str(said) in self.log.getvalue(), said is not None, self.log.getvalue())

    def test_without_the_setting_nobody_is_asked(self):
        self.assertTrue(self.held(*self.played(False)))
        self.assertEqual(self.decision.calls, [])
        self.assertFalse(PlaySettings().check_flags)

    def test_the_flags_it_cannot_judge_are_named_once_when_the_server_starts(self):
        for check, unjudged, lines in ((True, ["relic_found", "x"], 1), (True, [], 0), (False, ["relic_found"], 0)):
            with self.subTest(check=check, unjudged=unjudged):
                self.setUp()
                self.model = ModelSet(text=StoryModel(), decision=FakeDecision())
                with mock.patch("theseed_server.play.unjudged", lambda world, once=[unjudged]: once.pop() if once else []):
                    self.start(check_flags=check)
                self.assertEqual(self.log.getvalue().count("play.check_flags does not look at"), lines, self.log.getvalue())
                if lines:
                    self.assertIn("2 flags of zone ", self.log.getvalue())

    def test_a_server_that_has_nobody_to_ask_does_not_start(self):
        for models in (StoryModel(), ModelSet(text=StoryModel()), None):
            with self.subTest(type(models).__name__):
                self.model = models
                with self.assertRaisesRegex(ValueError, "play.check_flags"):
                    self.start(check_flags=True)

    def test_it_is_a_yes_or_a_no_in_the_configuration(self):
        self.assertIs(play_from_config({"check_flags": True}).check_flags, True)
        for bad in ("yes", 1, None):
            with self.subTest(bad), self.assertRaisesRegex(ValueError, "check_flags"):
                play_from_config({"check_flags": bad})


class Questions:
    """A typed-questions service on the loopback: `answers` are given one after another, the last for good: how probable a yes is (of the
    check of a flag: that the player did it), or a status with the seconds to wait."""

    def __init__(self, case: unittest.TestCase, *answers):
        self.answers, self.asked = list(answers), []
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                service.asked.append((time.monotonic(), body))
                answer = service.answers.pop(0) if len(service.answers) > 1 else service.answers[0]
                status, wait = answer if isinstance(answer, tuple) else (200, None)
                said = {} if status != 200 else {"answers": {k: {"type": "noul", "noul": 1 - answer if k == "undone" else answer} for k in body["questions"]}} \
                    if "questions" in body else {"choices": [{"finish_reason": "stop", "message": {"content": json.dumps(MET)}}]}
                data = json.dumps(said).encode()
                self.send_response(status)
                if wait is not None:
                    self.send_header("Retry-After", str(wait))
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        case.addCleanup(server.server_close)
        case.addCleanup(server.shutdown)
        self.model = TypedQuestionsHTTP(f"http://127.0.0.1:{server.server_address[1]}/questions", "decision-model", timeout=5)


class ServiceCase(PlayCase):
    held = FlagCheckTests.held

    def begin(self, *answers, **play):
        self.questions = Questions(self, *answers)
        self.model = ModelSet(text=StoryModel(), decision=self.questions.model)
        self.start(check_flags=True, **play)
        return self.player("1001", "阿石")

    def established(self) -> bool:
        layer = self.service.world.layer
        return any(self.held(layer, player) for player in self.service.world.players.values())


class ProviderTakesNoMoreTests(ServiceCase):
    """Where many play at once the provider says to wait: a recall goes on without its decision, a flag does not."""

    def test_a_check_that_is_refused_waits_and_is_made_again(self):
        player = self.begin((429, 3), 0.98)
        turn = self.play_turn(player, RELIC)
        self.assertEqual((turn["status"], self.established(), len(self.questions.asked)), ("committed", True, 2))
        self.assertGreaterEqual(self.questions.asked[1][0] - self.questions.asked[0][0], 2.9)
        self.assertNotIn("unconfirmed", turn)
        self.assertEqual(self.service.services()["decision"]["failed_in_a_row"], 0)
        self.assertNotIn("a flag was not established", self.log.getvalue())

    def test_a_check_waits_while_the_provider_holds_everybody_for_what_another_asked(self):
        player = self.begin(0.98)
        self.service.calls.refused(2, kind="decision")
        turn = self.play_turn(player, RELIC)
        self.assertEqual((turn["status"], self.established(), len(self.questions.asked)), ("committed", True, 1))

    def test_a_recall_whose_embedding_is_refused_leaves_the_check_alone(self):
        """Two services: what the one takes no more of is not said of the other, and the other is not said to fail."""
        player = self.begin(0.98)
        for _ in range(DecisionHealth.FAILING + 1):
            self.service.calls.refused(60, kind="embedding")
            self.assertEqual(self.play_turn(player, RELIC)["status"], "committed")
        self.assertTrue(self.established())
        self.assertEqual(self.service.services()["decision"]["failed_in_a_row"], 0)
        self.assertIn("takes no more calls (embeddings)", self.log.getvalue())

    def test_a_check_that_was_never_sent_is_no_failure_of_the_service(self):
        player = self.begin((429, 60))
        for n in range(DecisionHealth.FAILING + 1):
            self.assertIn("unconfirmed", self.play_turn(player, RELIC))
        self.assertEqual((len(self.questions.asked), self.service.services()["decision"]["failed_in_a_row"]), (1, 1))

    def test_one_that_cannot_come_in_its_time_costs_the_step_at_once_and_not_the_turn(self):
        player = self.begin((429, 60))
        began = time.monotonic()
        turn = self.play_turn(player, RELIC)
        self.assertLess(time.monotonic() - began, 5)                  # (nobody waits for what cannot come)
        self.assertEqual((turn["status"], self.established(), len(self.questions.asked)), ("committed", False, 1))
        self.assertIn("plan_flag_unchecked", self.log.getvalue())

    def test_a_slow_check_leaves_the_only_slot_for_the_narration(self):
        player = self.begin(0.98, max_running_turns=1, model_call_factor=1, turn_timeout_seconds=2)
        endpoint = self.questions.model.endpoint
        stop = threading.Event()

        def slow(*args, **kw):
            stop.wait(kw["timeout"])
            raise TimeoutError

        with mock.patch.object(endpoint.opener, "open", slow):
            try:
                turn = self.play_turn(player, RELIC)
            finally:
                stop.set()
        self.assertEqual(turn["status"], "committed")
        self.assertEqual(turn["unconfirmed"]["code"], "step_unconfirmed")
        self.assertEqual(endpoint.timeout, 5)

    def test_a_check_never_takes_more_than_half_of_the_time_that_is_left(self):
        """So the narration has its own."""
        now, cancelled = time.monotonic(), threading.Event()
        calls = ModelCalls(4)
        calls.refused(8, kind="decision")
        sparing = DeadlineDecision(FakeDecision({"met": True}), now + 10, cancelled, {}, calls, "p")
        with self.assertRaises(ProviderHeld):                         # what a recall asks is not waited for
            sparing.evaluate({}, {"met": {"type": "yes_no", "instructions": "?", "criteria": {}}})
        waiting = needed(sparing)
        self.assertLess(waiting.deadline - now, 5.5)
        with self.assertRaises(TimeoutError) as caught:
            waiting.evaluate({}, {"met": {"type": "yes_no", "instructions": "?", "criteria": {}}})
        self.assertNotIsInstance(caught.exception, ProviderHeld)
        self.assertLess(time.monotonic() - now, 2)                    # known beforehand: it is not waited out
        self.assertEqual((sparing.waits, sparing.deadline), (False, now + 10))


class KeptTextsTests(ServiceCase):
    """What is kept for a turn that began is for its plan and its narration; the second look at a flag in between takes none of it."""

    ASKED = {"met": {"type": "yes_no", "instructions": "?", "criteria": {}}}

    def turn(self, calls, decision, seconds=10.0, turn_id="t"):
        """(the turn's text model, its check) of a turn that began: its texts are kept, and its plan is made."""
        self.assertTrue(calls.keep(turn_id))
        box, until, stop = {"turn": turn_id}, time.monotonic() + seconds, threading.Event()
        text = DeadlineText(FakeText([{"reply": {"n": n}} for n in range(9)]), until, stop, box, calls, "p")
        text.chat_json([], {}, "turn_plan")
        self.assertEqual(calls.kept, {turn_id: TURN_TEXTS - 1})
        return text, needed(DeadlineDecision(decision, until, stop, box, calls, "p"))

    def via_text(self, *replies):
        return TextBackedDecision(FakeText([{"reply": reply} for reply in replies]))

    def test_a_check_via_text_shortens_only_its_own_transport_timeout(self):
        for timeout in (1, 60):
            model = OpenAICompatible("http://127.0.0.1:31320", "test", timeout=timeout)
            _, check = self.turn(ModelCalls(1), TextBackedDecision(model))
            with mock.patch.object(model.opener, "open", side_effect=TimeoutError) as send:
                check.evaluate({}, self.ASKED)
            self.assertLessEqual(send.call_args.kwargs["timeout"], min(timeout, 5))
            self.assertEqual(model.timeout, timeout)

    def test_the_narration_has_its_text_after_the_check_whichever_service_was_asked(self):
        for decision, texts in ((FakeDecision({"met": True}), 1), (self.via_text(MET), 2)):
            with self.subTest(type(decision).__name__):
                calls = ModelCalls(4, per_minute=20)
                text, check = self.turn(calls, decision)
                self.assertTrue(check.evaluate({}, self.ASKED)["answers"]["met"]["yes"])
                self.assertEqual((calls.kept, len(calls.pace.sent), len(calls.running)), ({"t": TURN_TEXTS - 1}, texts, 0))
                while calls.pace.opens(time.monotonic(), spare=1) <= time.monotonic():       # others take all there is but what is kept
                    calls.pace.asked(time.monotonic())
                began = time.monotonic()
                text.chat_json([], {}, "turn")
                self.assertLess(time.monotonic() - began, 1)
                self.assertEqual(calls.kept, {"t": 0})

    def test_a_check_of_the_text_models_service_finds_its_room_beside_what_is_kept(self):
        calls = ModelCalls(4, per_minute=20)
        text, check = self.turn(calls, self.via_text(MET), seconds=3)
        while calls.pace.opens(time.monotonic(), spare=1) <= time.monotonic():
            calls.pace.asked(time.monotonic())
        self.assertRaises(TimeoutError, check.evaluate, {}, self.ASKED)                      # only the narration's is left
        self.assertEqual((calls.kept, calls.blocked, len(calls.running)), ({"t": TURN_TEXTS - 1}, 0, 0))
        text.chat_json([], {}, "turn")

    def test_a_plan_made_again_does_not_take_what_is_kept_for_the_narration(self):
        """The review's case: room for two when the turn began, both kept; a second plan waits for a place of its own, the first narration has its."""
        calls = ModelCalls(4, per_minute=20)
        text, _ = self.turn(calls, FakeDecision(), seconds=2)
        while calls.pace.opens(time.monotonic(), spare=1) <= time.monotonic():       # others take all there is but what is kept
            calls.pace.asked(time.monotonic())
        self.assertRaises(TimeoutError, text.chat_json, [], {}, "turn_plan")
        self.assertEqual(calls.kept, {"t": TURN_TEXTS - 1})
        text.deadline += 10
        self.assertRaises(TimeoutError, lambda: setattr(text, "deadline", time.monotonic() + 1) or text.chat_json([], {}, "consolidate"))
        self.assertEqual(calls.kept, {"t": TURN_TEXTS - 1})                          # nor does what a day's end asks for
        text.deadline = time.monotonic() + 5
        began = time.monotonic()
        text.chat_json([], {}, "turn")
        self.assertLess(time.monotonic() - began, 1)
        self.assertEqual(calls.kept, {"t": 0})

    def test_a_flag_that_is_not_established_costs_no_text_more(self):
        player = self.begin(0.02, model_calls_per_minute=20)
        turn = self.play_turn(player, RELIC)
        self.assertEqual((turn["status"], self.established(), len(self.service.calls.pace.sent)), ("committed", False, TURN_TEXTS))
        self.assertNotIn("a turn was planned again", self.log.getvalue())

    def test_a_refused_check_is_told_once_and_leaves_nothing_taken(self):
        """Of a service of its own, which makes a result of a refusal, and of the text model's, over HTTP both."""
        for via in (False, True):
            with self.subTest(via_text=via):
                self.questions = Questions(self, (429, 1), 0.98)
                url = self.questions.model.endpoint.url("").rstrip("/")
                decision = TextBackedDecision(OpenAICompatible(url, "m")) if via else self.questions.model
                calls, told, seen = ModelCalls(4, per_minute=20), [], []
                real = calls.refused
                calls.refused = lambda seconds, **kw: (told.append(seconds), real(seconds, **kw),
                                                       seen.append((dict(calls.kept), len(calls.pace.sent))))
                _, check = self.turn(calls, decision)
                self.assertTrue(check.evaluate({}, self.ASKED)["answers"]["met"]["yes"])
                self.assertEqual((told, seen), ([1], [({"t": TURN_TEXTS - 1}, 1)]))          # (the plan's alone is counted)
                self.assertEqual((len(self.questions.asked), len(calls.pace.sent)), (2, 2 if via else 1))
                self.assertEqual((calls.kept, len(calls.running), calls.blocked), ({"t": TURN_TEXTS - 1}, 0, 0))

    def test_a_check_that_waits_for_its_own_service_is_nobody_who_waits_for_a_text(self):
        calls = ModelCalls(4, per_minute=20)
        _, check = self.turn(calls, FakeDecision({"met": True}))
        # Observe each wait directly. A separate polling thread may wake too few times
        # in one second on a busy runner, even when the decision is waiting correctly.
        seen = []
        now = time.monotonic()

        def observe(timeout):
            nonlocal now
            seen.append(calls.blocked)
            now += min(timeout, 0.02)  # simulate a wake-up every 20 ms
            return True

        with mock.patch("theseed_server.play.time", wraps=time) as clock, mock.patch.object(calls.cond, "wait", observe):
            clock.monotonic.side_effect = lambda: now
            calls.refused(1.0, kind="decision")
            check.evaluate({}, self.ASKED)
        self.assertGreater(len(seen), 20)
        self.assertEqual(set(seen), {0})

    def test_in_a_turn_of_the_server_the_narration_is_still_kept_for_when_the_flag_is_asked_of(self):
        kept = []
        self.model = ModelSet(text=StoryModel(), decision=FakeDecision(lambda state, questions: (
            kept.append(list(self.service.calls.kept.values())), {"status": "error", "answers": {}})[1]))
        self.start(check_flags=True, model_calls_per_minute=20)
        self.assertEqual(self.play_turn(self.player("1001", "阿石"), RELIC)["status"], "committed")
        self.assertEqual(kept, [[TURN_TEXTS - 1]])
        self.assertEqual(self.service.calls.kept, {})


class UnconfirmedTests(ServiceCase):
    def test_the_player_is_told_that_the_step_does_not_count_yet_and_not_which(self):
        player = self.begin((500, None))
        turn = self.play_turn(player, RELIC)
        said = {"code": "step_unconfirmed", "message": "這一步還沒算數，請再做一次。"}
        self.assertEqual((turn["status"], turn["unconfirmed"]), ("committed", said))
        listed = player.call("GET", "/play/v1/turns")[3]["items"][0]
        self.assertEqual(listed["unconfirmed"], said)
        _, _, events = self.events(player, f"/play/v1/turns/{turn['id']}/events")
        self.assertEqual(next(e["data"] for e in events if e["event"] == "committed")["unconfirmed"], said)
        for told in (turn, listed, events):
            self.assertNotIn("relic_found", json.dumps(told, ensure_ascii=False))
        self.assertNotIn(said["message"], turn["narration"])          # it is no part of the story, nor of what a model reads later
        self.restart(check_flags=True)
        self.assertEqual(player.call("GET", "/play/v1/turns")[3]["items"][0]["unconfirmed"], said)

    def test_a_server_that_stops_right_after_the_commit_still_says_it(self):
        """The world has the turn, its record does not say so yet: what it is told of besides is of the commit check."""
        player = self.begin((500, None))
        with mock.patch.object(type(self.service), "_commit", lambda *a, **k: (_ for _ in ()).throw(KeyboardInterrupt())), \
                mock.patch.object(type(self.service), "_after_failure", lambda *a: None):
            status, _, _, sent = self.act(player, RELIC)
            self.assertEqual(status, 202, sent)
            until = time.monotonic() + 10
            while self.service.running and time.monotonic() < until:
                time.sleep(0.02)
        self.restart(check_flags=True)
        turn = self.wait_turn(player, sent["turn"]["id"])
        self.assertEqual((turn["status"], turn.get("unconfirmed", {}).get("code")), ("committed", "step_unconfirmed"))

    def test_nothing_is_said_when_the_player_did_not_do_it_nor_when_they_did(self):
        for answer in (0.02, 0.98):
            with self.subTest(answer):
                self.setUp()
                self.assertNotIn("unconfirmed", self.play_turn(self.begin(answer), RELIC))


class ServicesTests(ServiceCase):
    def ask(self, path="/health/services", method="GET", token=True):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            token = (self.base / "data" / "secrets" / "token").read_text("utf-8").strip() if token else None
            connection.request(method, path, headers={"Authorization": f"Bearer {token}"} if token else {})
            answer = connection.getresponse()
            return answer.status, answer.read().decode("utf-8")
        finally:
            connection.close()

    def test_a_service_that_fails_again_and_again_is_seen_from_outside_and_the_server_stays_well(self):
        player = self.begin((500, None))
        self.assertEqual(self.ask(), (200, '{"decision": {"failing": false, "failed_in_a_row": 0, "seconds_since_answer": null}}\n'))
        for n in range(1, DecisionHealth.FAILING + 2):
            self.assertEqual(self.play_turn(player, RELIC)["status"], "committed")
            status, said = self.ask()
            self.assertEqual((status, json.loads(said)["decision"]["failed_in_a_row"]), (503 if n >= DecisionHealth.FAILING else 200, n))
        self.assertEqual(self.ask("/health")[0], 200)                 # (whoever restarts a server for its /health does not for this)
        self.assertEqual(self.log.getvalue().count("the decision service gave no answer"), 1)
        self.questions.answers = [0.98]
        self.play_turn(player, RELIC)
        status, said = self.ask()
        self.assertEqual((status, json.loads(said)["decision"]["failed_in_a_row"]), (200, 0))
        self.assertEqual(self.log.getvalue().count("the decision service answers again"), 1)

    def test_it_is_for_whoever_has_the_token_and_holds_numbers_alone(self):
        self.begin(0.98)
        self.assertEqual((self.ask(token=False)[0], self.ask(method="POST")[0]), (401, 405))
        self.assertEqual({type(v) for v in json.loads(self.ask()[1])["decision"].values()}, {bool, int, type(None)})
        self.assertIn("GET /health/services", self.log.getvalue())

    def test_a_turn_that_is_cancelled_or_a_recall_left_out_says_nothing_of_the_service(self):
        health, cancelled, asked = DecisionHealth(), threading.Event(), {"met": {"type": "yes_no", "instructions": "?", "criteria": {}}}
        calls = ModelCalls(4)
        calls.refused(5, kind="decision")
        model = DeadlineDecision(FakeDecision(), time.monotonic() + 10, cancelled, {}, calls, "p", health)
        self.assertRaises(ProviderHeld, model.evaluate, {}, asked)
        cancelled.set()
        self.assertRaises(TimeoutError, needed(model).evaluate, {}, asked)
        busy = DeadlineDecision(Questions(self, (429, 1)).model, time.monotonic() + 10, threading.Event(), {}, ModelCalls(4), "p", health)
        self.assertEqual(busy.evaluate({}, asked)["status"], "error")     # a recall the provider had no room for
        self.assertEqual(health.says()["failed_in_a_row"], 0)
        broken = DeadlineDecision(Questions(self, (500, None)).model, time.monotonic() + 10, threading.Event(), {}, ModelCalls(4), "p", health)
        broken.evaluate({}, asked)
        self.assertEqual(health.says()["failed_in_a_row"], 1)         # (one that is broken is, whoever asked)


if __name__ == "__main__":
    unittest.main()
