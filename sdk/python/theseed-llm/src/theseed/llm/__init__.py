"""The Seed SDK model contracts: five capabilities, each with a stand-in for "not configured" and a scripted fake.

    models = ModelSet(text=OpenAICompatible(base_url, model))          # the rest: Unconfigured*
    models = ModelSet.from_config(parse_config(text))                  # or from a configuration file

* `TextGeneration`: one JSON object under a JSON schema per call. `OpenAICompatible` (any OpenAI-compatible
  `/chat/completions` endpoint), `UnconfiguredText`, `FakeText` (a JSONL script).
* `Decision`: typed questions over engine-listed candidates (`theseed.llm.decision`). `TextBackedDecision` (a text model
  under an enum schema), `DecisionHTTP` (`POST <base>/decide`), `UnconfiguredDecision` (answers "not_configured", never
  raises), `FakeDecision`.
* `Embedding`: `OpenAIEmbedding` (`/embeddings`), `UnconfiguredEmbedding`, `FakeEmbedding` (hash-based, deterministic).
* `Speech` / `CloneSpeech`: `OpenAISpeech` (`/audio/speech`, WAV), `UnconfiguredSpeech`, `FakeSpeech`; no cloning
  adapter ships, only its interface.
* `Transcription`: `OpenAITranscription` (`/audio/transcriptions`), `UnconfiguredTranscription`, `FakeTranscription`.

Every network adapter talks through one client, `Endpoint` (`theseed.llm.client`), whose rules its docstring lists. A
model's reply is decoded by `parse_model_json`, whose failures are all handled ones. The engine never branches on a
model's name.
"""

from .adapters import OpenAIEmbedding, OpenAISpeech, OpenAITranscription
from .client import (DECODE_ERRORS, DEFAULT_MAX_TOKENS, KEY_VARIABLE, MAX_AUDIO_BYTES, MAX_RESPONSE_BYTES,
                     RESERVED_BODY_KEYS, TRANSPORT_ERRORS, USER_AGENT, VERSION, Endpoint, OpenAICompatible,
                     check_extra_body, check_user_agent, decode_json_response, encode_multipart, error_category,
                     parse_extra_body, request_parameters, resolve_api_key, sanitize_endpoint)
from .contracts import (Capability, CloneSpeech, Decision, Embedding, EmbeddingCapability, NotConfigured, Speech,
                        TextGeneration, Transcription, UnconfiguredDecision, UnconfiguredEmbedding, UnconfiguredSpeech,
                        UnconfiguredText, UnconfiguredTranscription, is_configured)
from .decision import (MAX_CRITERIA, MAX_DECISION_BYTES, Answer, DecisionHTTP, DecisionInputError, DecisionResult,
                       FakeDecision, Question, TextBackedDecision, check_request, check_result, decision_schema)
from .fakes import FakeEmbedding, FakeSpeech, FakeText, FakeTranscription, ScriptError, parse_script, silent_wav
from .models import CAPABILITIES, ModelSet, parse_config
from .replies import MAX_RESPONSE_DEPTH, check_decoded_json, parse_model_json, unwrap

__all__ = ["Answer", "CAPABILITIES", "Capability", "CloneSpeech", "DECODE_ERRORS", "DEFAULT_MAX_TOKENS", "Decision",
           "DecisionHTTP", "DecisionInputError", "DecisionResult", "Embedding", "EmbeddingCapability", "Endpoint",
           "FakeDecision", "FakeEmbedding", "FakeSpeech", "FakeText", "FakeTranscription", "KEY_VARIABLE",
           "MAX_AUDIO_BYTES", "MAX_CRITERIA", "MAX_DECISION_BYTES", "MAX_RESPONSE_BYTES", "MAX_RESPONSE_DEPTH",
           "ModelSet", "NotConfigured", "OpenAICompatible", "OpenAIEmbedding", "OpenAISpeech", "OpenAITranscription",
           "Question", "RESERVED_BODY_KEYS", "ScriptError", "Speech", "TRANSPORT_ERRORS", "TextBackedDecision",
           "TextGeneration", "Transcription", "USER_AGENT", "UnconfiguredDecision", "UnconfiguredEmbedding",
           "UnconfiguredSpeech", "UnconfiguredText", "UnconfiguredTranscription", "VERSION", "check_decoded_json",
           "check_extra_body", "check_request", "check_result", "check_user_agent", "decision_schema", "decode_json_response", "encode_multipart", "error_category",
           "is_configured", "parse_config", "parse_extra_body", "parse_model_json", "parse_script", "request_parameters",
           "resolve_api_key", "sanitize_endpoint", "silent_wav", "unwrap"]
