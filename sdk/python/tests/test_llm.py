#!/usr/bin/env python3
"""Offline tests for the theseed.llm contracts: the five capabilities, their stand-ins and fakes, the decision rules and
ModelSet (the client's network rules: tests/test_llm_http.py, against local stub servers).

    python sdk/python/tests/test_llm.py
"""

from __future__ import annotations

import email.message
import io
import json
import os
import re
import sys
import unittest
import urllib.error
import urllib.request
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
from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse  # noqa: E402
from theseed.core.numeric import INVALID_NUMBER  # noqa: E402
from theseed.llm.client import _NoRedirect, _QuietErrors, decode_json_response, new_session_id  # noqa: E402
from theseed.llm.models import TEXT_CALLS  # noqa: E402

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


class Answer(io.BytesIO):
    """One HTTP 200 JSON response, in memory."""

    def __init__(self, body: bytes):
        super().__init__(body)
        self.headers = email.message.Message()
        self.headers["Content-Type"] = "application/json"
        self.length = None


class InMemory:
    """The opener of a real adapter's endpoint, in memory: every request is answered with `body`."""

    def __init__(self, body: str):
        self.body = body.encode("utf-8", "surrogatepass")

    def open(self, req, timeout=None):
        return Answer(self.body)


def over_the_wire(adapter, body: str):
    adapter.endpoint.opener = InMemory(body)
    if hasattr(adapter, "opener"):
        adapter.opener = adapter.endpoint.opener
    return adapter


def everything_shown(e: BaseException) -> str:
    """What a caller that logs or serialises an exception could write: its text, its repr, its arguments and every
    attribute (but `candidate`, the object kept for the gatekeeper alone)."""
    parts = [str(e), repr(e), repr(e.args)]
    parts += [f"{name}={value!r}" for name, value in vars(e).items() if name not in ("candidate", "fp", "file")]
    parts += [repr(getattr(e, name, None)) for name in ("doc", "msg", "url", "filename", "reason", "name")]
    return " ".join(parts)


class ResponseTests(unittest.TestCase):
    """A response is read whole by one strict decoder, its envelope as much as the reply inside it: a repeated key
    anywhere is DuplicateKeyError (never a format failure that a retry would answer), an integer too long to read is
    INVALID_NUMBER in its own field; and what is raised carries nothing of the response or of the endpoint."""

    def test_unicode_endpoint_sends_an_idna_host_header(self):
        from http.client import HTTPConnection
        from unittest.mock import patch
        from theseed.llm.client import Endpoint

        endpoint = Endpoint("http://模型.example:31011/v1?api=2")
        reply = Answer(b"{}")
        reply.status = reply.code = 200
        reply.reason = "OK"
        reply.info = lambda *args, **kw: reply.headers
        with patch.object(HTTPConnection, "connect"), patch.object(HTTPConnection, "send") as send, \
                patch.object(HTTPConnection, "getresponse", return_value=reply):
            self.assertEqual(endpoint.post_json("chat", {}), {})
        head = send.call_args_list[0].args[0]
        self.assertIn(b"POST /v1/chat?api=2 HTTP/1.1", head)
        self.assertIn(b"Host: " + "模型.example".encode("idna") + b":31011", head)

    def test_non_json_constants_and_excessive_nesting_in_reply_text(self):
        from unittest.mock import patch
        from theseed.llm.replies import decode_strict, parse_model_json
        for constant in ("NaN", "Infinity", "-Infinity"):
            with self.assertRaises(UnusableResponse):
                decode_strict(constant)
            with self.assertRaises(UnusableResponse) as caught:
                parse_model_json('{"set_flags": ["f"], "extra": ' + constant + '}')
            self.assertEqual(caught.exception.candidate["set_flags"], ["f"])
        deep = "[" * 100000 + "]" * 100000
        with patch.object(json.JSONDecoder, "decode", side_effect=AssertionError), self.assertRaises(UnusableResponse):
            parse_model_json(deep)
        with self.assertRaises(MalformedResponse) as caught:
            parse_model_json('{"set_flags": ["f"]} ' + deep)
        self.assertEqual(caught.exception.candidate, {"set_flags": ["f"]})

    def test_endpoint_authority_and_origin_agree_before_any_request(self):
        from theseed.llm.client import Endpoint, endpoint_origin
        for port, expected in (("", 443), (":443", 443), (":8443", 8443)):
            url = f"https://example.invalid{port}/v1"
            Endpoint(url)
            self.assertEqual(endpoint_origin(url), ("https", "example.invalid", expected))
        for authority in ("example.invalid:0", "example.invalid:", "example.invalid\\other"):
            url = f"https://{authority}/v1"
            with self.subTest(authority):
                self.assertIsNone(endpoint_origin(url))
                with self.assertRaises(ValueError):
                    Endpoint(url)

    def test_endpoint_requires_a_usable_deadline(self):
        from theseed.llm.client import Endpoint
        for timeout in (None, True, False, float("nan"), float("inf"), 10 ** 400, -1):
            with self.subTest(timeout), self.assertRaises(ValueError):
                Endpoint("http://localhost", timeout=timeout)

    SENTINEL = "SENTINEL-7f3a"
    REPLY = json.dumps('{"a": 1}')

    def chat(self, body: str, url: str = "http://127.0.0.1:9/v1"):
        model = over_the_wire(OpenAICompatible(url, "m"), body)
        return model.chat_json([{"role": "user", "content": "x"}], {"type": "object"}, "t")

    def test_one_strict_decoder_reads_the_envelope_and_the_reply(self):
        reply, long = self.REPLY, "9" * 5000
        cases = [("content twice", '{"choices": [{"message": {"content": %s, "content": %s}}]}' % (reply, reply),
                  DuplicateKeyError),
                 ("message twice", '{"choices": [{"message": {"content": %s}, "message": {"content": %s}}]}'
                  % (reply, reply), DuplicateKeyError),
                 ("choices twice", '{"choices": [], "choices": [{"message": {"content": %s}}]}' % reply, DuplicateKeyError),
                 ("another key twice", '{"id": "x", "id": "x", "choices": [{"message": {"content": %s}}]}' % reply,
                  DuplicateKeyError),
                 ("a key twice deep in the envelope", '{"usage": {"n": 1, "n": 1}, "choices": [{"message": {"content": '
                  '%s}}]}' % reply, DuplicateKeyError),
                 ("a key twice in the reply", '{"choices": [{"message": {"content": %s}}]}' % json.dumps('{"a": 1, "a": 2}'),
                  DuplicateKeyError),
                 ("a long integer in the envelope", '{"usage": {"n": %s}, "choices": [{"message": {"content": %s}}]}'
                  % (long, reply), {"a": 1}),
                 ("a long integer in the reply", '{"choices": [{"message": {"content": %s}}]}'
                  % json.dumps('{"a": %s}' % long), {"a": INVALID_NUMBER}),
                 ("nothing repeated", '{"choices": [{"message": {"content": %s}}]}' % reply, {"a": 1})]
        for label, body, expected in cases:
            with self.subTest(label):
                if isinstance(expected, dict):
                    self.assertEqual(self.chat(body), expected)
                else:
                    with self.assertRaises(expected):
                        self.chat(body)
        with self.assertRaises(DuplicateKeyError):                     # the decoder itself, as every adapter uses it
            decode_json_response(b'{"data": [], "data": []}')
        with self.assertRaises(DuplicateKeyError):
            over_the_wire(OpenAIEmbedding("http://127.0.0.1:9/v1", "e"),
                          '{"data": [], "data": [{"index": 0, "embedding": [0.5]}]}').embed(["x"])
        decision = over_the_wire(DecisionHTTP("http://127.0.0.1:9/v1", "d"),
                                 '{"answers": {}, "answers": {"fog": {"yes": true}}}')
        self.assertEqual(decision.evaluate({"s": 1}, {"fog": QUESTIONS["fog"]})["status"], "error")

    def test_the_decoder_enforces_the_nesting_limit_before_the_parser_runs(self):
        """Nesting past MAX_RESPONSE_DEPTH is the decoder's own refusal (a bracket pre-scan outside strings), not the
        parser's recursion limit: a parser without one (3.15) decodes a 100,000-deep array and the envelope would reach
        a shape check as a list. `decode_strict`, and so an envelope read with `check=False`, refuses it as
        UnusableResponse all the same; a value just past the bound is refused too, and the bound itself is allowed."""
        from theseed.llm.replies import MAX_RESPONSE_DEPTH, decode_strict
        deep = "[" * 100000 + "]" * 100000
        for data in (deep, deep.encode()):
            with self.subTest(kind=type(data).__name__):
                with self.assertRaises(UnusableResponse) as caught:
                    decode_strict(data)
                self.assertEqual(str(caught.exception), "nesting is too deep")
        with self.assertRaises(UnusableResponse):
            decode_json_response(deep.encode(), check=False)
        over = '{"a": ' + "[" * (MAX_RESPONSE_DEPTH + 1) + "]" * (MAX_RESPONSE_DEPTH + 1) + "}"
        with self.assertRaises(UnusableResponse):
            decode_strict(over)
        with self.assertRaises(UnusableResponse):
            decode_json_response(over.encode(), check=False)
        within = "[" * MAX_RESPONSE_DEPTH + "]" * MAX_RESPONSE_DEPTH
        self.assertEqual(decode_strict(within), json.loads(within))
        self.assertEqual(decode_strict('{"a": "[{["}'), {"a": "[{["})                 # brackets inside text are text
        self.assertEqual(decode_strict('{"a": "\\"[["}'), {"a": '"[['})             # ... and an escaped quote ends none

    def test_a_public_exception_carries_nothing_of_the_response_or_the_endpoint(self):
        s = self.SENTINEL
        cases = [("a key repeated in the envelope", '{"%s": 1, "%s": 2, "choices": []}' % (s, s), DuplicateKeyError),
                 ("a key repeated in the reply", '{"choices": [{"message": {"content": %s}}]}'
                  % json.dumps('{"%s": 1, "%s": 2}' % (s, s)), DuplicateKeyError),
                 ("a key repeated after a complete value", '{"choices": [{"message": {"content": %s}}]}'
                  % json.dumps('{"a": 1} {"%s": 1, "%s": 2}' % (s, s)), MalformedResponse),
                 ("a reply that is not JSON", '{"choices": [{"message": {"content": "%s and more"}}]}' % s,
                  json.JSONDecodeError),
                 ("a reply cut short", '{"choices": [{"message": {"content": %s}}]}' % json.dumps('{"%s": ' % s),
                  json.JSONDecodeError),
                 ("an envelope that is not JSON", "%s {" % s, ValueError),
                 ("an object, then other text", '{"choices": [{"message": {"content": %s}}]}'
                  % json.dumps('{"a": 1} %s' % s), MalformedResponse),
                 ("text that is not valid Unicode, then other text", '{"choices": [{"message": {"content": %s}}]}'
                  % json.dumps('{"a": "\\ud800"} %s' % s), UnusableResponse)]
        for label, body, kind in cases:
            with self.subTest(label):
                with self.assertRaises(kind) as caught:
                    self.chat(body, url=f"http://127.0.0.1:9/v1/{s}")
                e = caught.exception
                self.assertNotIn(s, everything_shown(e))
                self.assertEqual((e.__context__, e.__cause__), (None, None))         # nothing chained to it either
                if isinstance(e, json.JSONDecodeError):
                    self.assertEqual(e.doc, "")

    def test_an_error_status_holds_its_status_alone(self):
        s = self.SENTINEL
        request = urllib.request.Request(f"https://u:{s}@h.invalid/v1/{s}/chat/completions?key={s}")
        headers = email.message.Message()
        headers["X-Echo"] = s
        raises = [("an error status", 500, lambda: _QuietErrors().http_error_default(request, io.BytesIO(s.encode()), 500,
                                                                                    s, headers)),
                  ("a redirect", 302, lambda: _NoRedirect().redirect_request(request, io.BytesIO(s.encode()), 302, s,
                                                                             headers, f"http://evil.invalid/{s}"))]
        for label, code, raise_it in raises:
            with self.subTest(label):
                with self.assertRaises(urllib.error.HTTPError) as caught:
                    raise_it()
                e = caught.exception
                self.assertEqual((e.code, e.url), (code, ""))
                for leak in (s, "h.invalid", "evil.invalid"):
                    self.assertNotIn(leak, everything_shown(e))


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
        # Only the SEED_ variables go: Windows needs the system ones (SystemRoot) to make an HTTPS context, which
        # newer Pythons build when the client is made.
        without_seed = {k: v for k, v in os.environ.items() if not k.upper().startswith("SEED_")}
        with mock.patch.dict(os.environ, without_seed, clear=True):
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

    def test_an_object_after_text_is_found_from_the_first_brace_and_judged(self):
        """A reply whose start decodes to no object (prose, a code fence, a list number before it) is read once more from
        its first brace, for the gatekeeper only: the object found there is the candidate and the reply is still
        malformed. Without an object at the first brace it is the plain decoding failure, quoting nothing."""
        from theseed.llm.replies import parse_model_json
        found = {"set_flags": ["mw_beast_slain"]}
        body = '{"set_flags": ["mw_beast_slain"]}'
        for label, text in {"prose": "\u4ee5\u4e0b\u662f\u5b89\u6392\uff1a" + body,
                            "an English lead-in": "Here is the plan: " + body,
                            "a code fence": "```json\n" + body + "\n```",
                            "a list number": "1. " + body,
                            "prose on both sides": "\u5b89\u6392\uff1a" + body + " \u4ee5\u4e0a\u3002",
                            "prose, then the object in an array": "\u5b89\u6392\uff1a[" + body + "]",
                            "a heading": "## plan\n" + body}.items():
            with self.subTest(label), self.assertRaises(MalformedResponse) as caught:
                parse_model_json(text)
            self.assertEqual(caught.exception.candidate, found)
        for text in ("Use {curly} braces.", "no object at all", "1. {", "text {\"a\": [1, }"):
            with self.subTest(text), self.assertRaises(ValueError) as caught:
                parse_model_json(text)
            self.assertNotIsInstance(caught.exception, MalformedResponse)
            self.assertEqual(getattr(caught.exception, "doc", ""), "")
        deep = "Plan: " + '{"set_flags": ["mw_beast_slain"], "x": ' + "[" * 40 + "]" * 40 + "}"
        with self.assertRaises(UnusableResponse) as caught:                 # found after text, and too deep
            parse_model_json(deep)
        self.assertEqual(caught.exception.candidate["set_flags"], ["mw_beast_slain"])

    def test_an_object_after_text_is_looked_for_from_each_brace_in_turn_up_to_its_bound(self):
        """Text before the object may hold braces of its own (a placeholder, a template, an empty object, a structure too
        deep to decode): the reply is read from each brace in turn, for the gatekeeper only, until an object that holds
        something decodes there; at most MAX_BRACES_TRIED of them are tried, and past that it is the plain decoding
        failure, quoting nothing."""
        from theseed.llm.replies import MAX_BRACES_TRIED, parse_model_json
        self.assertEqual(MAX_BRACES_TRIED, 16)
        found = {"set_flags": ["mw_beast_slain"]}
        body = '{"set_flags": ["mw_beast_slain"]}'
        before = lambda count: "".join("{%d} " % n for n in range(count))      # braces no object decodes from
        for label, text in {"a placeholder before it": "Note {draft}: " + body,
                            "a reply that starts with a brace no object decodes from": "{draft} " + body,
                            "two placeholders before it": "a {b} c {d} e " + body,
                            "an empty object before it": "Use {} or " + body,
                            "empty objects before it": "{} {} " + body,
                            "a structure too deep to decode before it": 'x {"a": ' + "[" * 100000 + " " + body,
                            "the last brace that is tried": "x " + before(MAX_BRACES_TRIED - 1) + body,
                            "the last, the reply starting with one": before(MAX_BRACES_TRIED) + body}.items():
            with self.subTest(label), self.assertRaises(MalformedResponse) as caught:
                parse_model_json(text)
            self.assertEqual(caught.exception.candidate, found)
        for label, text in {"one brace too many before it": "x " + before(MAX_BRACES_TRIED) + body,
                            "only braces no object decodes from": "a {b} c {d}",
                            "only an empty object": "Use {} braces."}.items():
            with self.subTest(label), self.assertRaises(ValueError) as caught:
                parse_model_json(text)
            self.assertNotIsInstance(caught.exception, MalformedResponse)
            self.assertEqual(getattr(caught.exception, "doc", ""), "")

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
    def test_script_can_answer_a_question_named_status(self):
        questions = {"status": {"type": "yes_no", "instructions": "Is the ferry running?"}}
        model = FakeDecision(lambda *args, **kw: {"status": {"yes": True}})
        result = model.evaluate({}, questions)
        self.assertEqual(result["status"], "selected")
        self.assertIs(result["answers"]["status"]["yes"], True)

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

    def test_one_kind_of_call_may_carry_fields_of_its_own(self):
        """`extra_body_by_call`: what is sent, by the name a call is asked with. Without it the bytes are those of before."""
        schema, messages = {"type": "object"}, [{"role": "user", "content": "嗨"}]

        def sent(text, name, session=None):
            models = ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "text": {"model": "t", **text}}, environ={})
            model, bodies = models.for_session(session).text if session else models.text, []

            def post(route, body, content_type, **options):
                bodies.append(body)
                return b'{"choices": [{"message": {"content": "{}"}}]}', "application/json"
            model.endpoint.post = post
            model.chat_json(messages, schema, name, temperature=0.3)
            return bodies[0]
        off, low = {"thinking": {"type": "disabled"}}, {"reasoning_effort": "low"}
        both = {"extra_body": {"top_p": 0.9, "max_tokens": 9}, "extra_body_by_call": {"turn_plan": low, "turn": {**off, "top_p": 0.5}}}
        plain = json.dumps({"max_tokens": 1200, "model": "t", "messages": messages, "temperature": 0.3, "response_format": {
            "type": "json_schema", "json_schema": {"name": "turn", "strict": True, "schema": schema}}}).encode()
        for text in ({}, {"extra_body": {}}, {"extra_body_by_call": {}}, {"extra_body_by_call": {"turn_plan": low}}, {"extra_body_by_call": {"turn": {}}}):
            with self.subTest(text):
                self.assertEqual(sent(text, "turn"), plain)
        for name, more in (("turn_plan", {"top_p": 0.9, "max_tokens": 9, **low}), ("turn", {"top_p": 0.5, "max_tokens": 9, **off}),
                           ("support_reply", {"top_p": 0.9, "max_tokens": 9}), ("decision", {"top_p": 0.9, "max_tokens": 9})):
            for session in (None, new_session_id()):
                with self.subTest(name, session=bool(session)):
                    body = json.loads(sent({**both, "headers": {"X-Session": "{session}"}}, name, session))
                    self.assertEqual({k: v for k, v in body.items() if k not in ("model", "messages", "temperature", "response_format")}, more)
                    self.assertEqual((body["model"], body["messages"], body["temperature"]), ("t", messages, 0.3))
        self.assertEqual(both["extra_body"], {"top_p": 0.9, "max_tokens": 9})            # nothing given is changed
        with self.assertRaisesRegex(ValueError, "may not set model"):                      # made without a configuration, too
            OpenAICompatible("http://127.0.0.1:9/v1", "t", extra_by_call={"turn": {"model": "x"}})

    def test_an_endpoint_may_take_no_temperature_and_no_limits_in_a_schema(self):
        """`"temperature": null` and `"schema_limits": false`: the one is not sent, the others are told in words."""
        schema = {"type": "object", "additionalProperties": False, "required": ["on_stage", "maximum"], "properties": {
            "on_stage": {"type": "array", "maxItems": 3, "items": {"type": "string", "enum": ["甲", "乙"]}},
            "maximum": {"type": ["integer", "null"], "minimum": 0, "maximum": 9, "description": "幾個"},        # a name, not a limit
            "nobody": {"type": "array", "maxItems": 0, "items": {"type": "string"}}, "type": {"type": "string", "minLength": 1}}}
        before = json.dumps(schema)

        def sent(text):
            model = ModelSet.from_config({"base_url": "http://127.0.0.1:9/v1", "text": {"model": "t", **text}}, environ={}).text
            bodies = []
            model.endpoint.post = lambda route, body, content_type, **options: (bodies.append(json.loads(body)), (b'{"choices": [{"message": {"content": "{}"}}]}', "application/json"))[1]
            model.chat_json([], schema, "turn_plan", temperature=0.3)
            model.chat_json([], schema, "turn")
            return [(body.get("temperature", "none"), body["response_format"]["json_schema"]["schema"]) for body in bodies]
        self.assertEqual(sent({}), [(0.3, schema), (0.8, schema)])
        self.assertEqual(sent({"temperature": 0.5, "schema_limits": True}), [(0.3, schema), (0.5, schema)])
        self.assertEqual(sent({"temperature": None}), [("none", schema)] * 2)
        told = {"type": "object", "additionalProperties": False, "required": ["on_stage", "maximum"], "properties": {
            "on_stage": {"type": "array", "items": {"type": "string", "enum": ["甲", "乙"]}, "description": "at most 3 items"},
            "maximum": {"type": ["integer", "null"], "description": "幾個; at least 0; at most 9"},
            "nobody": {"type": "array", "items": {"type": "null"}, "description": "always empty: []"},
            "type": {"type": "string", "description": "at least 1 characters"}}}
        self.assertEqual(sent({"schema_limits": False}), [(0.3, told), (0.8, told)])
        self.assertEqual(json.dumps(schema), before)                                     # the engine's own is not changed

    def test_the_names_of_the_calls_are_those_the_engine_and_the_server_ask_with(self):
        repo, asked = Path(__file__).resolve().parents[3], set()
        for path in [*repo.glob("sdk/python/theseed-*/src/**/*.py"), *repo.glob("server/seed-server/src/**/*.py")]:
            asked |= set(re.findall(r'chat_json\([^"\n]*"([a-z_]+)"', path.read_text("utf-8")))
        self.assertEqual(asked, set(TEXT_CALLS))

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
               {"base_url": "http://h/v1", "text": {"model": "t", "schema_limits": secret}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body": {"model": "x"}}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body_by_call": {"turn": {"model": "x"}}}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body_by_call": {"turn": {"top_p": float("nan")}}}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body_by_call": {"turn": secret}}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body_by_call": [secret]}},
               {"base_url": "http://h/v1", "text": {"model": "t", "extra_body_by_call": {secret: {}}}},       # a name misspelt
               {"base_url": "http://h/v1", "extra_body_by_call": {"turn": {}}},                                 # not of the top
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
