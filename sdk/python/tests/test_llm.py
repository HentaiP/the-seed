#!/usr/bin/env python3
"""Offline tests for the theseed.llm contracts: the five capabilities, their stand-ins and fakes, the decision rules and
ModelSet (the client's network rules: tests/test_llm_http.py, against local stub servers).

    python sdk/python/tests/test_llm.py
"""

from __future__ import annotations

import io
import json
import sys
import unittest
import wave
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.llm import (CAPABILITIES, MAX_DECISION_BYTES, Capability, CloneSpeech, Decision, DecisionHTTP,  # noqa: E402
                         DecisionInputError, Embedding, EmbeddingCapability, FakeDecision, FakeEmbedding, FakeSpeech, FakeText, FakeTranscription, ModelSet, NotConfigured,
                         OpenAICompatible, OpenAIEmbedding, OpenAISpeech, OpenAITranscription, ScriptError, Speech,
                         TextBackedDecision, TextGeneration, Transcription, UnconfiguredDecision, UnconfiguredEmbedding,
                         UnconfiguredSpeech, UnconfiguredText, UnconfiguredTranscription, check_request, check_result,
                         criteria_keys, decision_schema, is_configured, parse_config)
from theseed.core.errors import MalformedResponse, UnusableResponse  # noqa: E402

QUESTIONS = {"who": {"type": "choice", "instructions": "誰先開口？", "criteria": {"warden": "燈守", "ferry": "擺渡人"}},
             "fog": {"type": "yes_no", "instructions": "起霧了嗎？", "criteria": {}},
             "mood": {"type": "score", "instructions": "她的心情？", "criteria": {"calm": "平靜", "tense": "緊張"}}}


class Scripted:
    """A stand-in that only answers: no capabilities() of its own."""

    def __init__(self, answer=None):
        self.answer, self.calls = answer if answer is not None else {"ok": True}, []

    def chat_json(self, messages, schema, name, temperature=None):
        self.calls.append({"messages": messages, "schema": schema, "name": name, "temperature": temperature})
        if isinstance(self.answer, BaseException):
            raise self.answer
        return self.answer


class ContractTests(unittest.TestCase):
    def test_the_unconfigured_text_model_says_so_and_refuses_a_call(self):
        model = UnconfiguredText()
        self.assertIsInstance(model, TextGeneration)
        self.assertEqual(model.capabilities(), Capability(configured=False))
        with self.assertRaises(NotConfigured):
            model.chat_json([], {}, "turn")
        self.assertFalse(is_configured(model))
        self.assertFalse(is_configured(None))

    def test_the_http_client_is_a_text_model_and_states_it_is_configured(self):
        with mock.patch.dict("os.environ", {}, clear=True):
            client = OpenAICompatible("http://127.0.0.1:9/v1", "m")
        self.assertIsInstance(client, TextGeneration)
        self.assertTrue(client.capabilities().configured)
        self.assertTrue(is_configured(client))
        self.assertEqual(client.url, "http://127.0.0.1:9/v1/chat/completions")

    def test_a_scripted_stand_in_without_capabilities_counts_as_configured(self):
        self.assertTrue(is_configured(Scripted()))
        self.assertFalse(isinstance(Scripted(), TextGeneration))       # it does not claim the whole contract

    def test_a_capability_is_plain_immutable_data(self):
        cap = Capability(languages=("zh-Hant", "en"), streaming=True, flags=(("json_schema", True),))
        self.assertEqual((cap.configured, cap.languages, cap.streaming), (True, ("zh-Hant", "en"), True))
        with self.assertRaises(Exception):
            cap.configured = False                                    # frozen
        emb = EmbeddingCapability(dimensions=8, model_id="e")
        self.assertIsInstance(emb, Capability)
        self.assertEqual((emb.configured, emb.dimensions, emb.model_id), (True, 8, "e"))

    def test_every_capability_has_a_protocol_a_stand_in_and_a_fake(self):
        for protocol, stand_in, fake in ((TextGeneration, UnconfiguredText(), FakeText([])),
                                         (Decision, UnconfiguredDecision(), FakeDecision()),
                                         (Embedding, UnconfiguredEmbedding(), FakeEmbedding()),
                                         (Speech, UnconfiguredSpeech(), FakeSpeech()),
                                         (CloneSpeech, UnconfiguredSpeech(), FakeSpeech()),
                                         (Transcription, UnconfiguredTranscription(), FakeTranscription())):
            with self.subTest(protocol.__name__):
                self.assertIsInstance(stand_in, protocol)
                self.assertIsInstance(fake, protocol)
                self.assertFalse(stand_in.capabilities().configured)
                self.assertTrue(fake.capabilities().configured)
                self.assertFalse(is_configured(stand_in))
                self.assertTrue(is_configured(fake))

    def test_the_stand_ins_turn_the_feature_off(self):
        self.assertEqual(UnconfiguredDecision().evaluate({}, QUESTIONS), {"status": "not_configured", "answers": {}})
        for call in (lambda: UnconfiguredEmbedding().embed(["x"]), lambda: UnconfiguredSpeech().synthesize("v", "x"),
                     lambda: UnconfiguredTranscription().transcribe(b"x")):
            with self.assertRaises(NotConfigured):
                call()
        self.assertEqual(UnconfiguredEmbedding().capabilities(), EmbeddingCapability(configured=False))


class FakeTests(unittest.TestCase):
    def test_fake_text_reads_a_jsonl_script_in_order(self):
        script = "\n".join([
            '# a planner answer, then a raw reply the engine cannot use, then a refused connection',
            json.dumps({"name": "turn_plan", "reply": {"beat": "燈亮了"}}, ensure_ascii=False),
            json.dumps({"reply": "[{\"a\": 1}]"}),
            "",
            json.dumps({"error": "refused"}),
        ])
        model = FakeText(script)
        self.assertEqual(model.remaining(), 3)
        self.assertEqual(model.chat_json([{"role": "user", "content": "x"}], {"type": "object"}, "turn_plan", 0.3),
                         {"beat": "燈亮了"})
        with self.assertRaises(MalformedResponse):                    # decoded by the engine's own parser
            model.chat_json([], {}, "turn")
        with self.assertRaises(OSError):
            model.chat_json([], {}, "turn")
        with self.assertRaises(ScriptError):                          # the script ran out: loud, not a model failure
            model.chat_json([], {}, "turn")
        self.assertEqual([c["name"] for c in model.calls], ["turn_plan", "turn", "turn", "turn"])
        self.assertEqual(model.calls[0]["temperature"], 0.3)

    def test_a_number_too_large_for_a_float_is_a_validation_failure_not_a_crash(self):
        """JSON integers have no size: one of 401 digits is a number that float() cannot hold. Wherever the contracts
        check a number it is refused the way any wrong number is, never an OverflowError out of the check."""
        from theseed.llm.decision import check_result
        from theseed.llm.models import ModelSet as Models
        huge = 10 ** 401
        result = check_result({"q": {"type": "yes_no", "instructions": "x", "criteria": {}}},
                              {"status": "selected", "answers": {"q": {"yes": True, "probability": huge}}})
        self.assertEqual(result["status"], "error")
        for section in ({"timeout": huge}, {"temperature": huge}, {"max_tokens": huge}, {"temperature": -huge}):
            with self.subTest(section), self.assertRaises(ValueError):
                Models.from_config({"text": {"model": "m", "base_url": "http://127.0.0.1:9/v1", **section}}, environ={})

    def test_a_wrapped_object_with_trailing_text_is_found_and_judged(self):
        """Two defects at once (a one-object array, then other text) still give the object, for the gatekeeper."""
        from theseed.llm.replies import parse_model_json
        for text in ('[{"set_flags": ["mw_beast_slain"]}] 以上', '[{"set_flags": ["mw_beast_slain"]}]\n\n補充說明',
                     '{"set_flags": ["mw_beast_slain"]} 以上', '[{"set_flags": ["mw_beast_slain"]}]'):
            with self.subTest(text), self.assertRaises(MalformedResponse) as caught:
                parse_model_json(text)
            self.assertEqual(caught.exception.candidate, {"set_flags": ["mw_beast_slain"]})
        deep = '[{"set_flags": ["mw_beast_slain"], "x": ' + "[" * 40 + "]" * 40 + "}] 以上"
        with self.assertRaises(UnusableResponse) as caught:                 # too deep, wrapped and followed by text
            parse_model_json(deep)
        self.assertEqual(caught.exception.candidate["set_flags"], ["mw_beast_slain"])
        for text in ("[1, 2] 以上", "[[1]] x", "[] x", '"text" x', "[[[]]] x"):   # no object to find: a plain decode failure
            with self.subTest(text), self.assertRaises(ValueError) as caught:
                parse_model_json(text)
            self.assertNotIsInstance(caught.exception, MalformedResponse)

    def test_up_to_eight_arrays_are_unwrapped_and_deeper_is_refused_whatever_follows(self):
        """One shared helper finds the object of a reply inside one to MAX_WRAPPING one-element arrays, in the reply text
        and in a value a model hands back already decoded: it is judged, the reply refused as malformed. An object wrapped
        deeper is WrappedTooDeep: not a decoding failure that a retry would answer."""
        from theseed.core.errors import WrappedTooDeep
        from theseed.llm.replies import MAX_WRAPPING, parse_model_json, unwrap
        found = {"set_flags": ["mw_beast_slain"]}
        self.assertEqual(MAX_WRAPPING, 8)
        for layers in range(1, MAX_WRAPPING + 1):
            for tail in ("", " 以上"):
                text = "[" * layers + json.dumps(found) + "]" * layers + tail
                with self.subTest(layers=layers, tail=tail), self.assertRaises(MalformedResponse) as caught:
                    parse_model_json(text)
                self.assertEqual(caught.exception.candidate, found)
            with self.assertRaises(MalformedResponse) as caught:
                unwrap(json.loads("[" * layers + json.dumps(found) + "]" * layers))
            self.assertEqual(caught.exception.candidate, found)
        deeper = "[" * (MAX_WRAPPING + 1) + json.dumps(found) + "]" * (MAX_WRAPPING + 1)
        for text in (deeper, deeper + " 以上", "[" * 40 + json.dumps(found) + "]" * 40):
            with self.subTest(text=text[:12]), self.assertRaises(WrappedTooDeep):
                parse_model_json(text)
        with self.assertRaises(WrappedTooDeep):
            unwrap(json.loads(deeper))
        self.assertEqual(unwrap(found), found)
        self.assertEqual(unwrap([found, found]), [found, found])                 # two objects: nothing to unwrap

    def test_an_integer_too_long_to_read_spoils_its_field_and_never_the_reply(self):
        """An integer of more than MAX_INT_DIGITS digits is read as INVALID_NUMBER, a value no field takes: a reply that
        holds one still decodes, so whatever else it proposes is judged. One past the interpreter's own conversion limit
        (4300 digits) is no exception either, in a reply or in a response envelope."""
        from theseed.core.numeric import INVALID_NUMBER, MAX_INT_DIGITS, finite_number, parse_int
        from theseed.llm.client import decode_json_response
        from theseed.llm.replies import parse_model_json
        self.assertEqual(MAX_INT_DIGITS, 64)
        self.assertEqual(parse_int("9" * 64), int("9" * 64))
        self.assertEqual(parse_int("-" + "9" * 64), -int("9" * 64))
        self.assertEqual(parse_int("0"), 0)
        for text in ("9" * 65, "-" + "9" * 65, "1" * 5000):
            self.assertIs(parse_int(text), INVALID_NUMBER)
        self.assertFalse(finite_number(INVALID_NUMBER))
        huge = "9" * 4400
        reply = parse_model_json('{"set_flags": ["mw_beast_slain"], "x": ' + huge + ', "y": -12, "z": 1.5}')
        self.assertEqual((reply["set_flags"], reply["y"], reply["z"]), (["mw_beast_slain"], -12, 1.5))
        self.assertIs(reply["x"], INVALID_NUMBER)
        with self.assertRaises(MalformedResponse) as caught:
            parse_model_json('[{"set_flags": ["mw_beast_slain"], "x": ' + huge + "}] 以上")
        self.assertEqual(caught.exception.candidate["set_flags"], ["mw_beast_slain"])
        envelope = decode_json_response(('{"usage": {"total_tokens": ' + huge + '}, "choices": []}').encode())
        self.assertIs(envelope["usage"]["total_tokens"], INVALID_NUMBER)
        self.assertEqual(json.loads(json.dumps("%s" % INVALID_NUMBER)), str(INVALID_NUMBER))   # it prints as text

    def test_fake_text_refuses_a_script_that_does_not_fit(self):
        with self.assertRaises(ScriptError):
            FakeText('{"name": "turn_plan", "reply": {}}').chat_json([], {}, "turn")
        for bad in ('{"reply": 1, "error": "refused"}', '{"nothing": 1}', "[1]", '{"error": "boom"}', "{",
                    '{"reply": 1, "reply": 2}'):
            with self.subTest(bad), self.assertRaises(ScriptError):
                FakeText(bad)
        with self.assertRaises(UnusableResponse):
            FakeText([{"reply": "[" * 50 + "]" * 50}]).chat_json([], {}, "turn")

    def test_fake_embedding_is_deterministic_and_hash_based(self):
        model = FakeEmbedding(64, "fake-64")
        first = model.embed(["小芮說燈籠線熄了三天", "淺灘的燈籠線熄了", "the warden trims wicks"])
        again = FakeEmbedding(64, "fake-64").embed(["小芮說燈籠線熄了三天", "淺灘的燈籠線熄了", "the warden trims wicks"])
        self.assertEqual(first, again)
        self.assertEqual({len(v) for v in first}, {64})
        cosine = lambda a, b: sum(x * y for x, y in zip(a, b))
        self.assertAlmostEqual(cosine(first[0], first[0]), 1.0)
        self.assertGreater(cosine(first[0], first[1]), cosine(first[0], first[2]))     # shared words point the same way
        self.assertEqual(FakeEmbedding(8).embed([""]), [[0.0] * 8])
        self.assertEqual(model.capabilities(), EmbeddingCapability(configured=True, dimensions=64, model_id="fake-64"))
        with self.assertRaises(ValueError):
            FakeEmbedding(0)

    def test_fake_speech_and_transcription(self):
        audio, meta = FakeSpeech().synthesize("alto", "燈亮了", "zh-Hant")
        with wave.open(io.BytesIO(audio)) as clip:
            self.assertEqual((clip.getnchannels(), clip.getframerate()), (1, 16000))
            self.assertEqual(clip.getnframes(), int(0.15 * 16000))
        self.assertEqual(meta["format"], "wav")
        self.assertEqual(FakeSpeech({"x": b"RIFF"}).synthesize(b"reference audio", "x")[0], b"RIFF")
        self.assertEqual(FakeSpeech(lambda v, t, l: (b"a", {"voice": "v"})).synthesize("v", "t")[1]["voice"], "v")
        self.assertEqual(FakeTranscription("燈亮了").transcribe(audio), "燈亮了")
        self.assertEqual(FakeTranscription({b"a": "A"}).transcribe(b"a"), "A")
        self.assertEqual(FakeTranscription(lambda a, l: l).transcribe(b"a", "en"), "en")


class DecisionTests(unittest.TestCase):
    def test_a_request_is_checked_before_anything_is_asked(self):
        def q(**kw):
            return {"q": {"type": "choice", "instructions": "x", "criteria": {"a": "A"}, **kw}}
        bad = [({}, {}), ([], q()), ({}, {"q": {"type": "pick", "instructions": "x", "criteria": {"a": "A"}}}),
               ({}, q(criteria={})), ({}, q(criteria={f"c{i}": "x" for i in range(65)})),
               ({}, {"q": {"type": "yes_no", "instructions": "x", "criteria": {"a": "A"}}}),
               ({}, q(instructions=" ")), ({}, {"bad name!": q()["q"]}), ({}, q(criteria={"a b": "x"})),
               ({}, {f"q{i}": q()["q"] for i in range(65)}), ({"n": float("nan")}, q()),
               ({"x": "y" * MAX_DECISION_BYTES}, q()), ({}, q(extra="x"))]
        model = FakeDecision()
        for state, questions in bad:
            with self.subTest(questions=str(questions)[:60]):
                result = model.evaluate(state, questions)
                self.assertEqual(result["status"], "error")
                self.assertEqual(result["answers"], {})
        self.assertEqual(model.calls, [])                              # nothing was asked
        self.assertGreater(check_request({}, QUESTIONS), 0)

    def test_the_24_kb_cap_is_on_state_and_questions_together(self):
        questions = {"q": {"type": "yes_no", "instructions": "x", "criteria": {}}}
        base = check_request({"x": ""}, questions)
        fits = {"x": "y" * (MAX_DECISION_BYTES - base)}
        self.assertEqual(check_request(fits, questions), MAX_DECISION_BYTES)
        self.assertEqual(FakeDecision().evaluate({"x": fits["x"] + "y"}, questions)["status"], "error")
        self.assertEqual(FakeDecision().evaluate({"x": "燈" * (MAX_DECISION_BYTES // 3)}, questions)["status"], "error")

    def test_an_answer_outside_the_candidates_makes_the_whole_result_an_error(self):
        good = {"who": {"choice": "warden"}, "fog": {"yes": False}, "mood": {"choice": "calm", "probability": 0.25}}
        result = check_result(QUESTIONS, {"status": "selected", "answers": good})
        self.assertEqual(result, {"status": "selected", "answers": {
            "who": {"choice": "warden", "yes": None, "probability": None},
            "fog": {"choice": None, "yes": False, "probability": None},
            "mood": {"choice": "calm", "yes": None, "probability": 0.25}}})
        for label, answers in (("not listed", {**good, "who": {"choice": "dragon"}}),
                               ("missing", {"who": good["who"], "fog": good["fog"]}),
                               ("extra", {**good, "more": {"yes": True}}),
                               ("yes_no as text", {**good, "fog": {"yes": "no"}}),
                               ("score without probability", {**good, "mood": {"choice": "calm"}}),
                               ("probability out of range", {**good, "mood": {"choice": "calm", "probability": 1.5}}),
                               ("probability as bool", {**good, "who": {"choice": "warden", "probability": True}}),
                               ("unknown field", {**good, "who": {"choice": "warden", "why": "x"}}),
                               ("yes on a choice", {**good, "who": {"choice": "warden", "yes": True}})):
            with self.subTest(label):
                result = check_result(QUESTIONS, {"status": "selected", "answers": answers})
                self.assertEqual((result["status"], result["answers"]), ("error", {}))
        for raw in (None, [], {"status": "maybe"}, {"status": "selected"}):
            self.assertEqual(check_result(QUESTIONS, raw)["status"], "error")
        self.assertEqual(check_result(QUESTIONS, {"status": "not_configured"})["status"], "not_configured")

    def test_a_score_lists_its_levels_in_order_as_pairs_or_an_object(self):
        levels = [["thin", "薄霧"], ["thick", "濃霧"], ["blind", "伸手不見五指"]]
        for criteria in (levels, [tuple(pair) for pair in levels], dict(levels)):
            with self.subTest(criteria=type(criteria).__name__):
                questions = {"fog": {"type": "score", "instructions": "霧有多濃？", "criteria": criteria}}
                self.assertGreater(check_request({}, questions), 0)
                self.assertEqual(criteria_keys(questions["fog"]), ["thin", "thick", "blind"])
                self.assertEqual(decision_schema(questions)["properties"]["fog"]["properties"]["choice"]["enum"],
                                 ["thin", "thick", "blind"])
                self.assertEqual(FakeDecision().evaluate({}, questions)["answers"]["fog"],
                                 {"choice": "thin", "yes": None, "probability": 1.0})        # the first level is the lowest
                self.assertEqual(check_result(questions, {"status": "selected", "answers": {
                    "fog": {"choice": "blind", "probability": 0.6}}})["answers"]["fog"]["choice"], "blind")
                self.assertEqual(check_result(questions, {"status": "selected", "answers": {
                    "fog": {"choice": "濃霧", "probability": 0.6}}})["status"], "error")     # a level's text is not its key
                text = Scripted({"fog": {"choice": "thick", "probability": 0.7}})
                self.assertEqual(TextBackedDecision(text).evaluate({}, questions)["answers"]["fog"]["choice"], "thick")
                sent = json.loads(text.calls[0]["messages"][1]["content"])["questions"]["fog"]["criteria"]
                self.assertEqual(list(sent.items()), [tuple(pair) for pair in levels])     # one object, in order
        for criteria in ([["thin"]], [["thin", "a", "b"]], [["thin", 1]], [[1, "a"]], [["bad key", "a"]],
                         [["thin", "a"], ["thin", "b"]], [], "thin", [{"thin": "a"}], [["k%d" % i, "x"] for i in range(65)]):
            with self.subTest(criteria=str(criteria)[:40]):
                with self.assertRaises(DecisionInputError):
                    check_request({}, {"fog": {"type": "score", "instructions": "x", "criteria": criteria}})
        with self.assertRaises(DecisionInputError):                                         # a choice's are an object
            check_request({}, {"who": {"type": "choice", "instructions": "x", "criteria": [["a", "A"]]}})

    def test_fake_decision_follows_its_script(self):
        self.assertEqual(FakeDecision().evaluate({}, QUESTIONS)["answers"]["who"]["choice"], "warden")   # the first listed
        scripted = FakeDecision({"who": "ferry", "fog": False, "mood": ("tense", 0.9)}).evaluate({}, QUESTIONS)
        self.assertEqual([scripted["answers"][k][f] for k, f in (("who", "choice"), ("fog", "yes"), ("mood", "probability"))],
                         ["ferry", False, 0.9])
        self.assertEqual(FakeDecision({"who": "dragon"}).evaluate({}, QUESTIONS)["status"], "error")
        self.assertEqual(FakeDecision(lambda s, q: {"status": "not_configured"}).evaluate({}, QUESTIONS)["status"],
                         "not_configured")

    def test_a_text_model_answers_under_an_enum_schema_and_is_checked_again(self):
        schema = decision_schema(QUESTIONS)
        self.assertEqual(schema["required"], ["who", "fog", "mood"])
        self.assertEqual(schema["properties"]["who"]["properties"]["choice"]["enum"], ["warden", "ferry"])
        self.assertEqual(schema["properties"]["fog"]["required"], ["yes"])
        self.assertEqual(schema["properties"]["mood"]["required"], ["choice", "probability"])
        self.assertFalse(schema["properties"]["who"]["additionalProperties"])
        text = Scripted({"who": {"choice": "ferry"}, "fog": {"yes": True}, "mood": {"choice": "calm", "probability": 0.5}})
        result = TextBackedDecision(text).evaluate({"scene": "霧"}, QUESTIONS)
        self.assertEqual(result["status"], "selected")
        self.assertEqual((text.calls[0]["name"], text.calls[0]["temperature"], text.calls[0]["schema"]),
                         ("decision", 0.0, schema))
        self.assertIn('"scene": "霧"', text.calls[0]["messages"][1]["content"])
        off_list = Scripted({"who": {"choice": "dragon"}, "fog": {"yes": True}, "mood": {"choice": "calm", "probability": 0.5}})
        self.assertEqual(TextBackedDecision(off_list).evaluate({}, QUESTIONS)["status"], "error")    # endpoints may not enforce enums

    def test_a_text_model_that_fails_or_is_not_configured_never_raises(self):
        import urllib.error
        failing = TextBackedDecision(Scripted(urllib.error.URLError(ConnectionRefusedError(111, "x"))))
        self.assertEqual(failing.evaluate({}, QUESTIONS), {"status": "error", "answers": {},
                                                           "error": "URLError (ConnectionRefusedError)"})
        self.assertEqual(TextBackedDecision(Scripted(ValueError("x"))).evaluate({}, QUESTIONS)["status"], "error")
        unconfigured = TextBackedDecision(UnconfiguredText())
        self.assertFalse(unconfigured.capabilities().configured)
        self.assertEqual(unconfigured.evaluate({}, QUESTIONS), {"status": "not_configured", "answers": {}})


class ModelSetTests(unittest.TestCase):
    def test_what_is_not_given_is_unconfigured(self):
        models = ModelSet(text=Scripted())
        self.assertEqual(models.configured(), {"text": True, "decision": False, "embedding": False, "speech": False,
                                               "transcription": False})
        self.assertIsInstance(models.decision, UnconfiguredDecision)
        self.assertEqual(tuple(models.configured()), CAPABILITIES)
        self.assertEqual(ModelSet.from_config(None).configured(), dict.fromkeys(CAPABILITIES, False))

    def test_a_configuration_builds_every_capability(self):
        config = {"base_url": "http://127.0.0.1:9/v1", "api_key_env": "SEED_LLM_API_KEY",
                  "text": {"model": "t", "temperature": 0.5, "extra_body": {"top_p": 0.9}},
                  "decision": {"model": "d", "base_url": "http://127.0.0.1:10/x"},
                  "embedding": {"model": "e", "dimensions": 32, "api_key_env": "SEED_EMBEDDING_KEY"},
                  "speech": {"model": "s", "voice": "alto"}, "transcription": {"model": "r", "timeout": 30}}
        models = ModelSet.from_config(config, environ={"SEED_LLM_API_KEY": "k1", "SEED_EMBEDDING_KEY": "k2",
                                                       "OPENAI_API_KEY": "never"})
        self.assertEqual(models.configured(), dict.fromkeys(CAPABILITIES, True))
        self.assertIsInstance(models.text, OpenAICompatible)
        self.assertEqual((models.text.temperature, models.text.extra, models.text.api_key), (0.5, {"top_p": 0.9}, "k1"))
        self.assertIsInstance(models.decision, DecisionHTTP)
        self.assertEqual(models.decision.endpoint.url("decide"), "http://127.0.0.1:10/x/decide")
        self.assertIsInstance(models.embedding, OpenAIEmbedding)
        self.assertEqual(models.embedding.endpoint.api_key, "k2")
        self.assertEqual(models.embedding.capabilities(), EmbeddingCapability(dimensions=32, model_id="e"))
        self.assertIsInstance(models.speech, OpenAISpeech)
        self.assertIsInstance(models.transcription, OpenAITranscription)
        self.assertEqual(models.transcription.endpoint.timeout, 30)
        via_text = ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "text": {"model": "t"}, "decision": {"via": "text"}})
        self.assertIsInstance(via_text.decision, TextBackedDecision)
        self.assertIs(via_text.decision.text, via_text.text)

    def test_a_configuration_breaking_a_rule_is_refused_without_quoting_values(self):
        secret = "s3cret-value"
        bad = [{"text": {"model": "t", "base_url": f"http://u:{secret}@h/v1"}},
               {"text": {"model": "t", "base_url": f"http://h/v1#{secret}"}},
               {"text": {"model": "t"}},                                                   # no base_url anywhere
               {"base_url": "http://h/v1", "api_key": secret},
               {"base_url": "http://h/v1", "text": {"model": "t", "api_key": secret}},
               {"base_url": "http://h/v1", "text": {"model": "t", "api_key_env": "OPENAI_API_KEY"}},
               {"base_url": "http://h/v1", "text": {"model": "t", "colour": secret}},
               {"base_url": "http://h/v1", "decision": {"via": "text"}},                   # no text model to ask
               {"base_url": "http://h/v1", "decision": {"via": "telepathy"}},
               {"base_url": "http://h/v1", "text": {"model": "t", "temperature": float("inf")}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body": {"model": "x"}}},
               {"base_url": "http://h/v1", "embedding": {"model": "e", "dimensions": 0}},
               {"base_url": "http://h/v1", "speech": {"model": "s", "voice": "a b"}},
               {"base_url": "http://h/v1", "text": {"model": "line\nbreak"}},
               {"surprise": 1}, {"text": [1]}]
        for config in bad:
            with self.subTest(str(config)[:70]):
                with self.assertRaises(ValueError) as caught:
                    ModelSet.from_config(config, environ={})
                self.assertNotIn(secret, str(caught.exception))
        self.assertEqual(ModelSet.from_config({"base_url": "http://h/v1", "text": {"temperature": 0.1}}).configured()["text"],
                         False)                                                     # no model: not configured
        for config in ({"api_key": secret}, {"base_url": "http://h/v1", "speech": {"model": "s", "api_key": secret}}):
            with self.assertRaises(ValueError) as caught:
                ModelSet.from_config(config, environ={})
            self.assertIn("name the variable", str(caught.exception))       # where a key belongs, not just "unknown"

    def test_a_configuration_file_is_strict_json(self):
        self.assertEqual(parse_config('{"text": {"model": "m"}}'), {"text": {"model": "m"}})
        for bad in ('{"text": 1, "text": 2}', '{"t": NaN}', "[1]", "{", "{" * 40 + "}" * 40, " " * 70_000):
            with self.subTest(bad[:20]), self.assertRaises(ValueError):
                parse_config(bad)

    def test_the_engine_never_branches_on_a_model_name(self):
        """Two configurations that differ only in model names build the same adapters with the same settings."""
        def built(names):
            config = {"base_url": "http://127.0.0.1:9/v1", "text": {"model": names[0]}, "decision": {"model": names[1]},
                      "embedding": {"model": names[2]}, "speech": {"model": names[3], "voice": "v"},
                      "transcription": {"model": names[4]}}
            models = ModelSet.from_config(config, environ={})
            return [(type(getattr(models, c)).__name__, getattr(models, c).capabilities().configured) for c in CAPABILITIES]
        self.assertEqual(built(["a", "b", "c", "d", "e"]), built(["large-model-v9", "judge", "vec", "voice", "ears"]))


if __name__ == "__main__":
    unittest.main()
