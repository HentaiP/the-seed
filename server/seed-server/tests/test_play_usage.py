#!/usr/bin/env python3
"""What the model calls of the play API used (`play_usage`, `theseed.llm.usage`): a line for each turn and each message to
support, through the real adapters and a service on the loopback that states its usage in every way a service may. A turn
is the same turn whatever it says, and the requests are the same bytes.

    python server/seed-server/tests/test_play_usage.py
"""

from __future__ import annotations

import hashlib
import http.server
import json
import sys
import threading
import time
import unittest
import unittest.mock
from pathlib import Path
from types import SimpleNamespace

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import SCRIPTS, T0, OPENINGS, PlayCase, plan, scene  # noqa: E402

from theseed.fs import SaveRoot  # noqa: E402
from theseed.llm import DecisionHTTP, ModelSet, OpenAICompatible, OpenAIEmbedding, TextBackedDecision, TypedQuestionsHTTP, new_session_id, recording  # noqa: E402
from theseed_server import play as play_module  # noqa: E402
from theseed_server.play_support import ModelSupport  # noqa: E402
from theseed_server import play_pace, play_usage  # noqa: E402
from theseed_server.play_usage import Tally, UsageLog  # noqa: E402
from theseed_server.settings import PlaySettings, RateLimits  # noqa: E402

FULL = {"prompt_tokens": 1000, "completion_tokens": 300, "total_tokens": 1300,
        "prompt_tokens_details": {"cached_tokens": 600}, "completion_tokens_details": {"reasoning_tokens": 200},
        "cost": 0, "billing": {"list_cost": 1.6e-05, "allowance": 9.9e-06}}
SECRET = "只有玩家自己知道的句子"


class Service:
    """A model service on the loopback: the scripts of `test_play`, and `usage` as the test says."""

    def __init__(self, case: unittest.TestCase):
        self.usage, self.finish, self.requests, self.fail = [FULL], ["stop"], [], []
        self.hold = None
        self.said = None                         # (what the text model says instead, whatever it is asked)
        self.vectors = True                      # (whether the embeddings are any)
        self.written = 0
        service = self

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_POST(self):
                body = self.rfile.read(int(self.headers["Content-Length"]))
                service.requests.append((self.path, body))
                status, answer = service.answer(self.path, json.loads(body))
                payload = json.dumps(answer, ensure_ascii=False).encode("utf-8")
                try:
                    self.send_response(status)
                    self.send_header("Content-Type", "application/json")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload)
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        case.addCleanup(self.server.server_close)
        case.addCleanup(self.server.shutdown)
        self.url = f"http://127.0.0.1:{self.server.server_address[1]}"

    @staticmethod
    def next(items: list):
        return items.pop(0) if len(items) > 1 else items[0]

    def with_usage(self, answer: dict) -> dict:
        usage = self.next(self.usage)
        return answer if usage is None else {**answer, "usage": usage}

    def answer(self, path: str, asked: dict) -> tuple[int, dict]:
        if self.fail:
            return self.fail.pop(0), {}
        if path == "/embeddings" and not self.vectors:
            return 200, self.with_usage({"data": [{"index": 5, "embedding": "x"}]})
        if path == "/embeddings":
            return 200, self.with_usage({"data": [{"index": i, "embedding": [1.0, float(len(t) % 7), 0.5]}
                                                  for i, t in enumerate(asked["input"])]})
        if path.startswith("/questions"):
            return 200, {"answers": {k: {"value": True, "probability": 0.9} for k in asked["questions"]},
                         "usage": {"input_tokens": 70, "output_tokens": 0}}
        name = asked["response_format"]["json_schema"]["name"]
        if self.said is not None:
            return 200, self.with_usage({"choices": [{"finish_reason": self.next(self.finish), "message": {"content": self.said}}]})
        said = next(m["content"] for m in reversed(asked["messages"]) if m["role"] == "user" and
                    (name == "support_reply" or any(t in m["content"] for t in SCRIPTS)))
        if self.hold is not None:
            self.hold[0].set()
            self.hold[1].wait(20)
        if name == "support_reply":
            reply = {"reply": "去港口問問。"}
        else:
            tag = next(t for t in sorted(SCRIPTS, key=len, reverse=True) if t in said)
            reply = SCRIPTS[tag][0 if name == "turn_plan" else 1]
            if name == "turn":
                self.written += 1
                reply = dict(reply, narration=OPENINGS[self.written % len(OPENINGS)] + reply["narration"])
        finish = self.next(self.finish)
        content = json.dumps(reply, ensure_ascii=False)
        return 200, self.with_usage({"choices": [{"finish_reason": finish, "message": {
            "content": content[:40] if finish == "length" else content}}]})


class UsageCase(PlayCase):
    def setUp(self):
        super().setUp()
        self.service_up = Service(self)
        self.model = ModelSet(text=OpenAICompatible(self.service_up.url, "text-model", timeout=20),
                              decision=TypedQuestionsHTTP(self.service_up.url + "/questions", "decision-model"),
                              embedding=OpenAIEmbedding(self.service_up.url, "embedding-model"))

    def lines(self) -> list[dict]:
        self.service.usage.flush()
        out = []
        for path in sorted((self.base / "data" / "play" / "usage").glob("*.jsonl")):
            out += [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]
        return out

    @staticmethod
    def of(line: dict, use: str, again: bool = False) -> dict:
        found = [c for c in line["calls"] if (c["use"], c["again"]) == (use, again)]
        assert len(found) == 1, line
        return found[0]


class RecordTests(UsageCase):
    def test_stop_with_an_unwritten_end(self):
        self.start()
        a = self.player("1001", "阿石")
        write = self.service._write_turns
        waiting = threading.Event()

        def fail(pid):
            if self.service.turns[pid][-1].status == "committed":
                waiting.set()
                raise OSError()
            write(pid)
        with unittest.mock.patch.object(self.service, "_write_turns", fail):
            self.act(a, "#look 看看")
            self.assertTrue(waiting.wait(60))
            self.stopper()
        self.start()
        self.assertEqual(self.service.turns[a.player_id][-1].status, "committed")
        self.assertEqual([(r["outcome"], len(r["calls"])) for r in self.lines()], [("committed", 2)])

    def test_a_turn_is_one_line_of_counts_and_nothing_of_the_player(self):
        self.start()
        a = self.player("1001", "阿石")
        self.clock[0] = T0 + 3725
        turn = self.play_turn(a, f"#look {SECRET}")
        self.assertEqual(turn["status"], "committed")
        (line,) = self.lines()
        self.assertEqual({k: line[k] for k in ("at", "kind", "zone", "outcome", "reason", "unfinished")},
                         {"at": "2027-01-15T09:00:00Z", "kind": "turn", "zone": "zone-a", "outcome": "committed",
                          "reason": None, "unfinished": 0})
        for use in ("plan", "narration"):
            call = self.of(line, use)
            self.assertGreaterEqual(call.pop("seconds"), 0)
            self.assertEqual(call, {"use": use, "again": False, "model": "text-model", "n": 1, "length": 0, "error": 0,
                                    "unknown": 0, "written": 1, "input": 1000, "cached": 600, "output": 300, "reasoning": 200,
                                    "cached_input": 1000, "no_cached": 0, "reasoning_output": 300, "no_reasoning": 0})
        text = json.dumps(line, ensure_ascii=False)
        for private in (SECRET, "阿石", a.player_id, turn["id"], "1001", "cost", "allowance"):
            self.assertNotIn(private, text)
        self.assertEqual([p.name for p in (self.base / "data" / "play" / "usage").iterdir()], ["2027-01-15.jsonl"])

    def test_a_plan_made_again_a_narration_written_again_and_one_cut_at_its_length(self):
        self.start()
        a = self.player("1001", "阿石")
        self.service_up.finish = ["stop", "length", "stop"]             # the plan, the first writing, the second
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        (line,) = self.lines()
        first, second = self.of(line, "narration"), self.of(line, "narration", again=True)
        self.assertEqual((first["n"], first["length"], first["output"]), (1, 1, 300))
        self.assertEqual((second["n"], second["length"]), (1, 0))

    def test_a_voided_turn_says_why_and_what_it_cost(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#bad 敲鐘")["status"], "voided")
        self.service_up.fail = [500] * 6
        self.assertEqual(self.play_turn(a, "#look 看看")["error"]["code"], "model_unavailable")
        bad, down = self.lines()
        self.assertEqual((bad["outcome"], bad["reason"]), ("voided", "plan_cast"))
        self.assertGreater(sum(c["input"] for c in bad["calls"]), 0)
        self.assertEqual((down["reason"], sum(c["error"] for c in down["calls"]), sum(c["unknown"] for c in down["calls"])),
                         ("model_unavailable",) + (sum(c["n"] for c in down["calls"]),) * 2)
        self.assertEqual({c["input"] for c in down["calls"]}, {None})

    def test_decisions_and_embeddings_are_counted_by_their_own_names(self):
        """A service that says `input_tokens` is read like one that says `prompt_tokens`."""
        self.start()
        a = self.player("1001", "阿石")
        for _ in range(3):
            self.play_turn(a, "#secret 鑰匙藏在石板下")
        calls = [c for line in self.lines() for c in line["calls"]]
        decisions = [c for c in calls if c["use"] == "decision"]
        self.assertTrue(decisions)
        self.assertEqual({(c["model"], c["input"] // c["n"], c["output"], c["again"], c["unknown"]) for c in decisions},
                         {("decision-model", 70, 0, False, 0)})
        embedded = [c for c in calls if c["use"] == "embedding"]
        self.assertTrue(embedded)
        self.assertEqual({(c["model"], c["again"], c["unknown"]) for c in embedded}, {("embedding-model", False, 0)})

    def test_long_model_names_are_recorded_in_full(self):
        from theseed.llm import CallUsage
        name = "m" * 120
        tally = Tally()
        tally.calls = [(CallUsage("text", "turn", name + end, 1, "stop", 1000, 100), False) for end in ("", "B")]
        self.assertEqual([g["model"] for g in tally.line()[0]], [name, name + "B"])

    def tally(self, *calls) -> list[dict]:
        """The groups of one tally that `calls` were made through."""
        tally = Tally()
        models = tally.metered(self.model)
        for call in calls:
            call(models)
        return tally.line()[0]

    @staticmethod
    def write(models) -> None:
        models.text.chat_json([{"role": "user", "content": "#look"}], {"type": "object"}, "turn")

    def test_a_part_that_was_not_stated_is_not_nought(self):
        """Of two calls one says how much of its input was cached and how much of its output was reasoning, the other does
        not: how much input and output the statements are of is kept beside them, and how many made none."""
        some = {"prompt_tokens": 1000, "completion_tokens": 100}
        self.service_up.usage = [FULL, {**some, "prompt_tokens_details": {"cached_tokens": 800},
                                        "completion_tokens_details": {"reasoning_tokens": 60}}, some]
        first, again = self.tally(self.write, self.write, self.write)
        self.assertEqual((first["again"], first["cached_input"], first["no_cached"]), (False, 1000, 0))
        self.assertEqual({k: again[k] for k in ("n", "unknown", "input", "cached", "cached_input", "no_cached", "output",
                                                "reasoning", "reasoning_output", "no_reasoning")},
                         {"n": 2, "unknown": 0, "input": 2000, "cached": 800, "cached_input": 1000, "no_cached": 1,
                          "output": 200, "reasoning": 60, "reasoning_output": 100, "no_reasoning": 1})
        # a part without its whole is no part of anything
        self.service_up.usage = [{"completion_tokens": 100, "prompt_tokens_details": {"cached_tokens": 800}}]
        (only,) = self.tally(self.write)
        self.assertEqual((only["cached"], only["cached_input"], only["no_cached"], only["unknown"]), (None, None, 0, 1))

    def test_a_decision_a_text_model_writes_is_a_call_that_writes(self):
        self.model = ModelSet(text=self.model.text, decision=TextBackedDecision(self.model.text))
        self.service_up.said, self.service_up.finish = '{"q": {"yes": true}}', ["length", "stop"]
        ask = lambda models: models.decision.evaluate({}, {"q": {"type": "yes_no", "instructions": "?"}})      # noqa: E731
        (group,) = self.tally(ask, ask)
        self.assertEqual((group["use"], group["n"], group["length"], group["written"], group["error"]), ("decision", 2, 1, 2, 0))
        self.model = ModelSet(text=self.model.text, decision=TypedQuestionsHTTP(self.service_up.url + "/questions", "decision-model"),
                              embedding=OpenAIEmbedding(self.service_up.url, "embedding-model"))
        groups = self.tally(ask, lambda models: models.embedding.embed(["x"]))
        self.assertEqual([(g["use"], g["written"]) for g in groups], [("decision", 0), ("embedding", 0)])

    def test_a_reply_that_cannot_be_used_is_no_success(self):
        """The service answered, and said what it used: the tokens are counted, and the call failed all the same. One cut at
        the limit of its length is said to be that, which tells the operator more."""
        def fails(call):
            def do(models):
                with self.assertRaises(ValueError):
                    call(models)
            return do
        for said in ("not json at all", "", "一段話，沒有物件"):
            self.service_up.said, self.service_up.finish = said, ["stop", "length"]
            first, second = self.tally(fails(self.write), fails(self.write))
            self.assertEqual((first["error"], first["length"], first["unknown"], first["input"]), (1, 0, 0, 1000), said)
            self.assertEqual((second["error"], second["length"]), (0, 1), said)
        self.service_up.vectors = False
        (group,) = self.tally(fails(lambda models: models.embedding.embed(["x"])))
        self.assertEqual((group["error"], group["unknown"], group["input"]), (1, 0, 1000))
        ask = lambda models: self.assertEqual(models.decision.evaluate({}, {"q": {"type": "yes_no", "instructions": "?"}})["status"], "error")      # noqa: E731
        text = OpenAICompatible(self.service_up.url, "text-model", timeout=20)
        self.service_up.finish = ["stop"]
        for said in ("not json", '{"another": 1}'):
            self.service_up.said = said
            for decision in (TextBackedDecision(text), TypedQuestionsHTTP(self.service_up.url + "/questions", "d"),
                             DecisionHTTP(self.service_up.url + "/questions", "d")):
                self.model = ModelSet(text=text, decision=decision)
                (group,) = self.tally(ask)
                self.assertEqual((group["n"], group["error"], group["unknown"]), (1, 1, 0), (said, decision))
        self.service_up.said, self.model = "{}", ModelSet(text=text)
        (group,) = self.tally(self.write)
        self.assertEqual((group["error"], group["n"]), (0, 1))

    def test_an_adapter_says_itself_that_nothing_came_of_an_answer(self):
        """(without the tally of a turn: what any host that records its calls is told)"""
        self.service_up.said, self.service_up.vectors = "no object", False
        question = {"q": {"type": "yes_no", "instructions": "?"}}
        for call in (lambda: self.model.text.chat_json([{"role": "user", "content": "#look"}], {"type": "object"}, "turn"),
                     lambda: self.model.embedding.embed(["x"]), lambda: self.model.decision.evaluate({}, question),
                     lambda: DecisionHTTP(self.service_up.url + "/questions", "d").evaluate({}, question)):
            said = []
            with recording(said.append):
                try:
                    self.assertEqual(call()["status"], "error")
                except ValueError:
                    pass
            self.assertEqual([(one.finish, one.input is None) for one in said], [("error", False)])

    def test_a_text_that_is_no_decision_is_no_success_to_any_host(self):
        """The text model answered one JSON object, and it answers none of the questions."""
        self.service_up.said = '{"another": 1}'
        said = []
        with recording(said.append):
            got = TextBackedDecision(self.model.text).evaluate({}, {"q": {"type": "yes_no", "instructions": "?"}})
            self.assertEqual([one.finish for one in said], ["error"])         # told as soon as it is known, and once
        self.assertEqual((got["status"], [(one.finish, one.input) for one in said]), ("error", [("error", 1000)]))
        self.service_up.said = '{"q": {"yes": true}}'
        said.clear()
        with recording(said.append):
            TextBackedDecision(self.model.text).evaluate({}, {"q": {"type": "yes_no", "instructions": "?"}})
        self.assertEqual([one.finish for one in said], ["ok"])

    def test_a_question_that_was_never_sent_is_no_call(self):
        """Refused before anything went out: too much of it. Nobody can have charged for it, and nothing failed upstream. A
        model that says nothing of itself is still taken at its word: one call, of which nothing is known."""
        large = {"q": {"type": "yes_no", "instructions": "x" * 30000}}
        text = self.model.text
        for decision in (TextBackedDecision(text), TypedQuestionsHTTP(self.service_up.url + "/questions", "d"),
                         DecisionHTTP(self.service_up.url + "/questions", "d")):
            self.model = ModelSet(text=text, decision=decision, embedding=OpenAIEmbedding(self.service_up.url, "e"))
            self.assertEqual(self.tally(lambda m: self.assertEqual(m.decision.evaluate({}, large)["status"], "error"),
                                        lambda m: m.decision.for_session(new_session_id()).evaluate({}, large),
                                        lambda m: m.embedding.embed([])), [], decision)
        self.assertEqual(self.service_up.requests, [])

        class Own:
            def capabilities(self):
                return text.capabilities()

            def evaluate(self, state, questions):
                return {"status": "error", "answers": {}}
        self.model = ModelSet(text=text, decision=Own())
        (group,) = self.tally(lambda m: m.decision.evaluate({}, large))
        self.assertEqual((group["n"], group["error"], group["unknown"]), (1, 1, 1))

    def test_a_reply_support_cannot_use_is_a_call_that_failed(self):
        """JSON, and no reply in it: asked again, and then the message fails. Both were paid for, and neither ended well."""
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        for n, (said, ok) in enumerate((("{}", False), ('{"reply": "  "}', False), ('{"reply": 5}', False), ('{"reply": "好"}', True))):
            self.service_up.said = said
            sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": f"7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1d{n:02d}", "text": "?"})
            self.assertEqual(self.wait_message(a, sent[3]["message"]["id"])["status"], "answered" if ok else "failed")
            deadline = time.monotonic() + 10
            while len(self.lines()) <= n and time.monotonic() < deadline:
                time.sleep(0.02)
            line = self.lines()[n]
            self.assertEqual((sum(c["n"] for c in line["calls"]), sum(c["error"] for c in line["calls"]),
                              sum(c["input"] for c in line["calls"])), (1, 0, 1000) if ok else (2, 2, 2000), said)

    def stopped_line(self) -> dict:
        self.stopper()
        path = self.base / "data" / "play" / "usage" / "2027-01-15.jsonl"
        (line,) = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x]
        return line

    def test_what_support_was_already_told_is_in_the_line_of_the_stop(self):
        """The first reply was no use and used its tokens; the second is on its way when the server stops."""
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        self.service_up.said = "{}"
        gate, real, asked = (threading.Event(), threading.Event()), self.service_up.answer, []
        self.addCleanup(gate[1].set)

        def answer(path, body):
            asked.append(path)
            if len(asked) == 2:
                gate[0].set()
                gate[1].wait(20)
            return real(path, body)
        self.service_up.answer = answer
        a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c13", "text": SECRET})
        self.assertTrue(gate[0].wait(10))
        line = self.stopped_line()
        self.assertEqual((line["outcome"], line["reason"], line["unfinished"]), ("failed", "server_restarted", 1))
        (group,) = line["calls"]
        self.assertEqual((group["n"], group["error"], group["input"], group["output"]), (1, 1, 1000, 300))

    def test_a_stop_right_after_the_answer_says_that_it_was_answered(self):
        """The reply is written and its thread has not come to say so yet."""
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        written, go_on, real = threading.Event(), threading.Event(), self.service._reply
        self.addCleanup(go_on.set)

        def reply(*args):
            real(*args)
            written.set()
            go_on.wait(20)
        self.service._reply = reply
        a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c14", "text": SECRET})
        self.assertTrue(written.wait(10))
        line = self.stopped_line()
        self.assertEqual((line["outcome"], line["reason"], line["unfinished"], self.of(line, "support")["input"]), ("answered", None, 0, 1000))

    def test_a_stop_while_the_answer_waits_for_the_disk_says_that_it_was_answered(self):
        """Answered, and its record cannot be written: the player is told `pending`, and the server is stopped before the reply's
        thread has said anything of its use, with the disk still full or good again by then. What was asked and answered is
        in the line, once."""
        for good_again in (True, False):
            with self.subTest(good_again=good_again):
                self.support = ModelSupport(self.model.text, "你是客服。")
                self.start()
                a = self.player("1001", "阿石")
                files, real, full = self.service.files, self.service.files.write_bytes, threading.Event()

                def write(rel, payload):
                    if rel.startswith("support/") and full.is_set():
                        raise OSError(28, "No space left on device")
                    return real(rel, payload)
                files.write_bytes = write
                decided, go_on, reply = threading.Event(), threading.Event(), self.service._reply
                self.addCleanup(go_on.set)
                ask = self.service.support.answer
                self.service.support.answer = lambda *args: (full.set(), ask(*args))[1]

                def slow(*args):
                    reply(*args)
                    decided.set()
                    go_on.wait(20)
                self.service._reply = slow
                sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c15", "text": SECRET})
                ident = sent[3]["message"]["id"]
                self.assertTrue(decided.wait(10))
                self.assertEqual(a.call("GET", f"/play/v1/support/messages/{ident}")[3]["message"]["status"], "pending")
                if good_again:
                    full.clear()
                line = self.stopped_line()
                go_on.set()
                self.assertEqual((line["outcome"], line["reason"], line["unfinished"], self.of(line, "support")["input"]), ("answered", None, 0, 1000))
                self.start()                                             # what the player is told is what could be written
                told = a.call("GET", f"/play/v1/support/messages/{ident}")[3]["message"]["status"]
                self.assertEqual(told, "answered" if good_again else "failed")
                self.assertEqual(len(self.lines()), 1)
                self.stopper()
                self.setUp()

    def test_an_answer_that_came_is_counted_though_the_stop_holds_the_lock(self):
        """The model has answered, of use or not, and support's thread is to say so to the service, whose lock the stop holds
        as it writes the last lines: what the call used is known by then."""
        for said, error in (('{"reply": "好"}', 0), ("{}", 1), ("no object", 1)):
            with self.subTest(said):
                self.support = ModelSupport(self.model.text, "你是客服。")
                self.start()
                a = self.player("1001", "阿石")
                self.service_up.said = said
                told, go_on, real = threading.Event(), threading.Event(), self.service._support_heard
                self.addCleanup(go_on.set)

                def heard():
                    told.set()
                    go_on.wait(20)
                    real()
                self.service._support_heard = heard
                a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c16", "text": SECRET})
                self.assertTrue(told.wait(10))
                line = self.stopped_line()
                (group,) = line["calls"]
                self.assertEqual((group["n"], group["error"], group["input"], group["output"]), (1, error, 1000, 300))
                self.assertEqual((line["outcome"], line["reason"]), ("failed", "server_restarted"))
                go_on.set()
                self.setUp()

    def test_why_a_message_failed_is_what_ended_it(self):
        """One whose answer came while the server was stopping failed for that, and counts against nobody; one that had failed
        before (it took too long) failed for that, though its thread is still out when the server stops."""
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        came, go_on, real = threading.Event(), threading.Event(), self.service._reply
        self.addCleanup(go_on.set)

        def reply(*args):
            came.set()
            go_on.wait(20)
            real(*args)
        self.service._reply = reply
        send = lambda n: a.call("POST", "/play/v1/support/messages", {"client_message_id": f"7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1e{n:02d}", "text": SECRET})      # noqa: E731
        send(1)
        self.assertTrue(came.wait(10))
        flush, taken = self.service.usage.flush, []

        def last(**more):                              # (the thread comes to its end between the stop's beginning and its last line)
            if more.get("last"):
                go_on.set()
                deadline = time.monotonic() + 10
                self.service.lock.release()
                while self.service.support_running and time.monotonic() < deadline:
                    time.sleep(0.02)
                self.service.lock.acquire()
            return flush(**more)
        self.service.usage.flush = last
        self.service.support_failures.take = lambda *args: taken.append(args)
        line = self.stopped_line()
        self.assertEqual((line["outcome"], line["reason"], taken), ("failed", "server_restarted", []))
        self.setUp()
        self.support = ModelSupport(self.model.text, "你是客服。")
        a = None
        self.start()
        a = self.player("1001", "阿石")
        self.service_up.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.service_up.hold[1].set)
        send(2)
        self.assertTrue(self.service_up.hold[0].wait(10))
        self.clock[0] += play_module.SUPPORT_REPLY_SECONDS + 1
        self.service.tick()
        line = self.stopped_line()
        self.assertEqual((line["outcome"], line["reason"], line["unfinished"]), ("failed", None, 1))

    def test_the_last_flush_reads_what_was_begun_under_its_lock(self):
        self.start()
        usage, held = self.service.usage, []

        class Watched(dict):
            def items(self):
                held.append(usage.lock.locked())
                return super().items()
        usage.begun = Watched()
        usage.begin("support", self.clock[0], lambda: None)
        usage.flush(last=True)
        self.assertEqual((held, usage.begun), ([True], {}))

    def support_under_way(self):
        """A message to support whose model has not answered yet."""
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        self.service_up.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.service_up.hold[1].set)
        sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c12", "text": SECRET})
        self.assertEqual(sent[0], 202, sent)
        self.assertTrue(self.service_up.hold[0].wait(10))
        return a

    def test_support_keeps_the_refusal_when_stopped_during_the_retry(self):
        self.service_up.fail = [429]
        with unittest.mock.patch.object(play_pace, "HOLD_SECONDS", 0.1):
            self.support_under_way()
        self.assertEqual(len(self.service_up.requests), 2)
        line = self.stopped_line()
        self.assertEqual((line["reason"], line["unfinished"]), ("server_restarted", 1))
        (call,) = line["calls"]
        self.assertEqual((call["use"], call["again"], call["n"], call["error"]), ("support", False, 1, 1))

    def test_support_still_asking_at_the_stop_is_a_line_and_only_one(self):
        self.support_under_way()
        self.assertEqual(self.lines(), [])                              # it may answer yet
        self.stopper()
        path = self.base / "data" / "play" / "usage" / "2027-01-15.jsonl"
        read = lambda: [json.loads(x) for x in path.read_text("utf-8").splitlines() if x]      # noqa: E731
        (line,) = read()
        self.assertEqual({k: line[k] for k in ("at", "kind", "zone", "outcome", "reason", "calls", "unfinished")},
                         {"at": "2027-01-15T08:00:00Z", "kind": "support", "zone": None, "outcome": "failed",
                          "reason": "server_restarted", "calls": [], "unfinished": 1})
        old = self.service.usage
        self.service_up.hold[1].set()                                   # the answer comes, to nobody
        deadline = time.monotonic() + 10
        while any(t.name == "seed-play-support" for t in threading.enumerate()) and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(old.waiting, [])
        self.start()
        self.assertEqual(self.lines(), [line])

    def test_support_answered_before_the_stop_is_the_line_it_ever_was(self):
        a = self.support_under_way()
        self.service_up.hold[1].set()
        deadline = time.monotonic() + 10
        while not self.lines() and time.monotonic() < deadline:
            time.sleep(0.02)
        self.stopper()
        self.start()
        (line,) = self.lines()
        self.assertEqual((line["outcome"], line["unfinished"], self.of(line, "support")["n"]), ("answered", 0, 1))
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"][-1]["status"], "answered")

    def test_a_message_to_support_is_a_line_of_its_own(self):
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c11",
                                                           "text": SECRET})
        self.assertEqual(sent[0], 202, sent)
        self.assertEqual(self.wait_message(a, sent[3]["message"]["id"])["status"], "answered")
        deadline = time.monotonic() + 10
        while not self.lines() and time.monotonic() < deadline:
            time.sleep(0.02)
        (line,) = self.lines()
        self.assertEqual((line["kind"], line["zone"], line["outcome"], self.of(line, "support")["input"]),
                         ("support", None, "answered", 1000))
        self.assertNotIn(SECRET, json.dumps(line, ensure_ascii=False))

    def test_a_message_whose_end_waits_for_the_disk_is_counted_by_that_end(self):
        """The player is told `pending` until it is written; what became of it is known all the same, and said once."""
        self.support = ModelSupport(self.model.text, "你是客服。")
        self.start()
        a = self.player("1001", "阿石")
        real, asked = self.service.files.write_bytes, []

        def full(rel, payload):
            if rel.startswith("support/") and asked:
                raise OSError(28, "No space left on device")
            asked.append(rel) if rel.startswith("support/") else None
            return real(rel, payload)
        self.service.files.write_bytes = full
        sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c12",
                                                           "text": SECRET})[3]["message"]["id"]
        deadline = time.monotonic() + 10
        while self.service.support_running and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(a.call("GET", f"/play/v1/support/messages/{sent}")[3]["message"]["status"], "pending")
        self.service.files.write_bytes = real
        self.service.tick()
        self.assertEqual(a.call("GET", f"/play/v1/support/messages/{sent}")[3]["message"]["status"], "answered")
        self.service.usage.flush()
        self.assertEqual([(line["kind"], line["outcome"]) for line in self.lines()], [("support", "answered")])

    def test_a_call_a_cancelled_turn_gave_up_on_is_counted_when_it_comes_back(self):
        self.start()
        a = self.player("1001", "阿石")
        self.service_up.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.service_up.hold[1].set)
        turn = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(self.service_up.hold[0].wait(10))
        a.call("DELETE", f"/play/v1/turns/{turn}")
        self.assertEqual(self.wait_turn(a, turn)["status"], "voided")
        self.assertEqual(self.lines(), [])                              # it is still running upstream
        self.service_up.hold[1].set()
        deadline = time.monotonic() + 10
        while not self.lines() and time.monotonic() < deadline:
            time.sleep(0.02)
        (line,) = self.lines()
        self.assertEqual((line["reason"], line["unfinished"], self.of(line, "plan")["input"]), ("cancelled", 0, 1000))

    def test_the_time_is_when_the_turn_began(self):
        """A price by the hour goes by it: a turn that began at 00:59 and ended at 01:10 is one of 00:59."""
        self.start()
        a = self.player("1001", "阿石")
        self.clock[0] = T0 + 16 * 3600 + 59 * 60 + 40                   # 00:59:40 the next day
        hold = self.service_up.hold = (threading.Event(), threading.Event())
        self.addCleanup(hold[1].set)
        turn = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(hold[0].wait(10))
        self.clock[0] += 630
        hold[1].set()
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")
        self.assertEqual([line["at"] for line in self.lines()], ["2027-01-16T00:00:00Z"])

    def test_what_is_still_running_at_the_stop_is_said_to_be_unfinished(self):
        self.start()
        a = self.player("1001", "阿石")
        self.service_up.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.service_up.hold[1].set)
        turn = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(self.service_up.hold[0].wait(10))
        a.call("DELETE", f"/play/v1/turns/{turn}")
        self.wait_turn(a, turn)
        self.stopper()
        path = self.base / "data" / "play" / "usage" / "2027-01-15.jsonl"
        (line,) = [json.loads(x) for x in path.read_text("utf-8").splitlines() if x]
        self.assertEqual((line["unfinished"], line["calls"]), (1, []))


class CorrectionTests(UsageCase):
    def ended(self, tally, **changed) -> None:
        turn = SimpleNamespace(order=1, usage=tally, rec={"created_at": T0, "started_at": T0 + 5, "status": "voided",
                                                          "void_reason": "internal", "zone": "zone-a", **changed})
        self.service.usage.turn_ended(turn)

    def tally(self) -> Tally:
        tally = Tally()
        tally.recorded(lambda: self.model.text.chat_json([{"role": "user", "content": "#look"}], {}, "turn"))
        return tally

    def test_a_turn_corrected_after_its_line_is_a_line_that_takes_the_first_back(self):
        self.start()
        tally = self.tally()
        self.ended(tally)
        self.ended(tally)                                                # said again: nothing more
        self.assertEqual(len(self.lines()), 1)
        self.ended(tally, status="committed")
        first, second = self.lines()
        self.assertNotIn("corrects", first)
        self.assertEqual((first["outcome"], second["outcome"], second["reason"], second["corrects"], second["calls"]),
                         ("voided", "committed", None, {"outcome": "voided", "reason": "internal"}, first["calls"]))
        self.assertEqual(second["at"], first["at"])
        self.ended(tally, status="committed")
        self.assertEqual(len(self.lines()), 2)

    def test_an_unconfirmed_append_is_not_corrected(self):
        self.start()
        tally = self.tally()
        self.ended(tally)
        with unittest.mock.patch.object(SaveRoot, "append", side_effect=OSError("disk full")):
            self.service.usage.flush()
        self.ended(tally, status="committed")
        self.assertEqual(self.lines(), [])

    def test_one_corrected_before_its_line_was_written_is_one_line(self):
        self.start()
        tally = self.tally()
        self.ended(tally)
        self.ended(tally, status="committed")
        (line,) = self.lines()
        self.assertEqual((line["outcome"], line["reason"], "corrects" in line), ("committed", None, False))

    def test_what_goes_wrong_here_stops_neither_a_turns_end_nor_the_servers(self):
        """An error of this module's own, at each place it is called from: the turn ends and gives its quota back, those
        who wait are told, the periodic work goes on, and the server stops whole and lets its directory go."""
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        with unittest.mock.patch.object(UsageLog, "close", side_effect=RuntimeError("no")):
            self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
            self.assertEqual(self.play_turn(a, "#bad 敲鐘")["status"], "voided")
        self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), 1)      # the voided one's came back
        self.assertEqual(self.log.getvalue().count("some model usage was not recorded: RuntimeError"), 2)
        with unittest.mock.patch.object(Tally, "line", side_effect=RuntimeError("no")):
            self.play_turn(a, "#bell 敲鐘")
            self.service.tick()
            self.play_turn(a, "#look 再看")
            self.stopper()
        self.start()                                                     # (its lock was let go)
        self.assertEqual(self.play_turn(a, "#look 又看")["status"], "committed")


class HarmlessTests(UsageCase):
    ODD = [None, {}, [], "text", 7, {"prompt_tokens": None}, {"prompt_tokens": "31", "completion_tokens": True},
           {"prompt_tokens": -1, "completion_tokens": 1.5}, {"prompt_tokens": 10 ** 40, "completion_tokens": 10 ** 12},
           {"prompt_tokens": 5, "completion_tokens": 5, "prompt_tokens_details": {"cached_tokens": 50},
            "completion_tokens_details": "x"}]

    def play(self) -> tuple[list, list]:
        """(what a player was told, the requests' bytes) of one same game."""
        self.start()
        a = self.player("1001", "阿石")
        told = []
        for action in ("#bell 敲鐘", "#look 看看", "#bad 敲鐘", "#secret 說"):
            turn = self.play_turn(a, action)
            told.append({k: turn.get(k) for k in ("status", "narration", "suggestions", "state")}
                        | {"error": (turn.get("error") or {}).get("code")})
        return told, [(p, hashlib.sha256(b).hexdigest()) for p, b in self.service_up.requests]

    def test_the_turns_and_the_requests_are_the_same_whatever_the_service_says_of_its_usage(self):
        reference = self.play()
        self.assertGreaterEqual(len(reference[1]), 7)
        for usage in self.ODD:
            with self.subTest(usage=str(usage)[:40]):
                self.stopper()
                self.setUp()
                self.service_up.usage = [usage]
                self.assertEqual(self.play(), reference)
                calls = [c for line in self.lines() for c in line["calls"] if c["use"] in ("plan", "narration")]
                stated = isinstance(usage, dict) and usage.get("prompt_tokens") == 5
                self.assertEqual({c["input"] for c in calls}, {5 * c["n"] for c in calls} if stated else {None})
                self.assertTrue(all(c["cached"] is None and c["reasoning"] is None for c in calls))
                self.assertTrue(all(c["unknown"] == (0 if stated else c["n"]) for c in calls))

    def test_without_the_count_the_game_is_the_same(self):
        reference = self.play()
        self.stopper()
        self.setUp()
        with unittest.mock.patch("theseed_server.play_usage.Tally.metered", lambda tally, models: models):
            self.assertEqual(self.play(), reference)

    def test_a_line_that_cannot_be_written_is_a_line_in_the_log(self):
        self.start()
        a = self.player("1001", "阿石")
        with unittest.mock.patch.object(SaveRoot, "append", side_effect=OSError("disk full")):
            self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
            self.service.tick()
        self.assertIn("the model usage of 1 turn(s) or message(s) could not be written: OSError", self.log.getvalue())
        self.assertEqual(self.play_turn(a, "#bell 敲鐘")["status"], "committed")
        self.assertEqual(len(self.lines()), 1)

    def test_a_recorder_that_fails_costs_nothing(self):
        def bad(_):
            raise RuntimeError("no")
        with recording(bad):
            got = self.model.text.chat_json([{"role": "user", "content": "#look"}], {"type": "object"}, "turn")
        self.assertIn("narration", got)

    def test_a_deletion_leaves_the_counts_and_they_name_nobody(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        before = self.lines()
        self.service.delete_actions(a.player_id)
        self.assertEqual(self.lines(), before)


class DayTests(UsageCase):
    play_overrides = {"rate_limits": RateLimits(enabled=True), "usage_retention_days": 3}

    def test_the_day_is_the_daily_limits_and_old_days_go(self):
        from zoneinfo import ZoneInfo, ZoneInfoNotFoundError
        try:
            ZoneInfo("Asia/Taipei")
            zone, hours = "Asia/Taipei", 8
        except ZoneInfoNotFoundError:                          # Windows without tzdata
            zone, hours = "UTC", 16
        self.start(rate_limits=RateLimits(enabled=True, daily_reset_timezone=zone))
        a = self.player("1001", "阿石")
        self.clock[0] = T0 + hours * 3600 - 60                 # one minute before local midnight
        self.play_turn(a, "#look 看看")
        self.clock[0] += 120
        self.play_turn(a, "#bell 敲鐘")
        self.service.tick()
        folder = self.base / "data" / "play" / "usage"
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["2027-01-15.jsonl", "2027-01-16.jsonl"])
        (folder / "notes.txt").write_text("x", "utf-8")
        self.clock[0] += 3 * 86400
        self.service.usage.tick(self.clock[0])
        self.assertEqual(sorted(p.name for p in folder.iterdir()), ["2027-01-16.jsonl", "notes.txt"])

    def test_a_retention_period_before_the_first_possible_day(self):
        self.start()
        usage = self.service.usage
        messages = []
        usage.log = messages.append
        for days in (1000000, 10 ** 400):
            usage.days = PlaySettings(usage_retention_days=days).check().usage_retention_days
            usage.sweep(self.clock[0])
        self.assertEqual(messages, [])

    def test_the_period_is_a_day_at_least(self):
        with self.assertRaises(ValueError):
            PlaySettings(usage_retention_days=0).check()


class EveryRequestHasAUse(unittest.TestCase):
    def test_what_the_server_asks_models_for_is_what_the_records_know(self):
        """The requests a server makes are listed in one place, each met by a turn or a message (`IsolationTests`): none
        of them is written down as `other`."""
        from test_play_security import IsolationTests
        self.assertEqual(IsolationTests.REQUESTS, {*play_usage.USES, "embedding"})


if __name__ == "__main__":
    unittest.main()
