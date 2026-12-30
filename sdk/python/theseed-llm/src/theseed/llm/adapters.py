"""OpenAI-compatible adapters for embeddings, speech and transcription, on the one HTTP client (`Endpoint`).

* `OpenAIEmbedding(base_url, model)`: `POST <base>/embeddings` with `{"model", "input": [texts]}` (and `dimensions` when
  one is asked for), answered by `{"data": [{"index", "embedding"}, ...]}`; with `route=None`, `base_url` is the whole
  endpoint URL (some services serve embeddings under another base than chat) and nothing is appended to it.
* `OpenAISpeech(base_url, model, voice=)`: `POST <base>/audio/speech` with `{"model", "voice", "input",
  "response_format": "wav"}`, answered by the audio bytes.
* `OpenAITranscription(base_url, model)`: `POST <base>/audio/transcriptions`, multipart `file`, `model` and (when given)
  `language`, answered by `{"text"}`.

Every adapter takes the client's options (`api_key`, `timeout`, `user_agent`, `headers`, `session_id`: see `Endpoint`).
Every answer is untrusted: it is read up to a byte limit, its JSON checked for depth and Unicode (`Endpoint`), and its
shape checked here (one finite vector per text, all of one length; WAV bytes; one bounded string). A model name is an
opaque string sent to the endpoint; an embedding's is also its index version key (`capabilities().model_id`).
"""

from __future__ import annotations

import re

from theseed.core.numeric import finite_number

from .client import MAX_AUDIO_BYTES, Endpoint, EndpointAdapter
from .contracts import Capability, EmbeddingCapability
from .usage import watched

MAX_EMBEDDING_TEXTS = 256          # texts in one request
MAX_EMBEDDING_CHARS = 32_768       # characters of one text
MAX_DIMENSIONS = 16_384
MAX_SPEECH_CHARS = 4_096           # characters one synthesis is asked to say
MAX_TRANSCRIPT_CHARS = 100_000
MAX_UPLOAD_BYTES = 25 * 1024 * 1024
LANGUAGE_RE = re.compile(r"\A[A-Za-z]{2,3}(-[A-Za-z0-9]{1,8}){0,3}\Z")
VOICE_RE = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9_.:-]{0,63}\Z")


def _language(lang: str | None) -> str | None:
    if lang is not None and (not isinstance(lang, str) or not LANGUAGE_RE.match(lang)):
        raise ValueError("a language is a tag such as zh-Hant or en")
    return lang


class OpenAIEmbedding(EndpointAdapter):
    """Vectors from an OpenAI-compatible `/embeddings` endpoint: `route` below `base_url`, or `base_url` itself when
    `route` is None (the whole URL, as configured). `dimensions`, when given, is sent and every vector must have it;
    otherwise the first answer fixes it and every later one must agree. `capabilities()` states `model_id` (the model's
    name) and `dimensions` (0 until known): the key an index of these vectors is versioned by."""

    tells_usage = True                          # as `OpenAICompatible`

    def __init__(self, base_url: str, model: str, *, api_key: str | None = None, dimensions: int | None = None,
                 timeout: float = 60, user_agent: str | None = None, headers=None, session_id: str | None = None,
                 route: str | None = "embeddings"):
        if dimensions is not None and (isinstance(dimensions, bool) or not isinstance(dimensions, int)
                                       or not 1 <= dimensions <= MAX_DIMENSIONS):
            raise ValueError(f"dimensions is a number from 1 to {MAX_DIMENSIONS}")
        self.endpoint = Endpoint(base_url, api_key=api_key, timeout=timeout, user_agent=user_agent, headers=headers,
                                 session_id=session_id)
        self.model, self.asked, self.dimensions = model, dimensions, dimensions or 0
        self.route = route

    def capabilities(self) -> EmbeddingCapability:
        return EmbeddingCapability(configured=True, dimensions=self.dimensions, model_id=self.model)

    def __repr__(self) -> str:
        return f"OpenAIEmbedding({self.endpoint.shown()!r}, model={self.model!r})"

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            raise TypeError("texts is a list of strings")
        if not texts:
            return []
        if len(texts) > MAX_EMBEDDING_TEXTS or any(len(t) > MAX_EMBEDDING_CHARS for t in texts):
            raise ValueError(f"at most {MAX_EMBEDDING_TEXTS} texts of at most {MAX_EMBEDDING_CHARS} characters")
        payload = {"model": self.model, "input": texts}
        if self.asked:
            payload["dimensions"] = self.asked
        with watched("embedding", "", self.model) as call:
            answer = call.answer = self.endpoint.post_json(self.route, payload)
            rows = answer.get("data") if isinstance(answer, dict) else None
            if not isinstance(rows, list) or len(rows) != len(texts):
                raise ValueError("malformed embeddings: one vector per text is expected")
            vectors: list[list[float] | None] = [None] * len(texts)
            for row in rows:
                index = row.get("index") if isinstance(row, dict) else None
                vector = row.get("embedding") if isinstance(row, dict) else None
                if (isinstance(index, bool) or not isinstance(index, int) or not 0 <= index < len(texts)
                        or vectors[index] is not None):
                    raise ValueError("malformed embeddings: the indices do not match the texts")
                if (not isinstance(vector, list) or not 1 <= len(vector) <= MAX_DIMENSIONS
                        or not all(finite_number(x) for x in vector)):
                    raise ValueError("malformed embeddings: a vector is a list of finite numbers")
                vectors[index] = [float(x) for x in vector]
            sizes = {len(v) for v in vectors}
            if len(sizes) != 1 or (self.dimensions and sizes != {self.dimensions}):
                raise ValueError("malformed embeddings: the vectors are not all of the stated size")
            self.dimensions = sizes.pop()
            return vectors


class OpenAISpeech(EndpointAdapter):
    """Speech from an OpenAI-compatible `/audio/speech` endpoint, as WAV. `voice_ref` is the name of one of the
    endpoint's voices (the adapter's `voice` when None)."""

    def __init__(self, base_url: str, model: str, *, voice: str | None = None, api_key: str | None = None,
                 timeout: float = 120, user_agent: str | None = None, headers=None, session_id: str | None = None):
        if voice is not None and (not isinstance(voice, str) or not VOICE_RE.match(voice)):
            raise ValueError("a voice is a name of 1-64 letters, digits or _.:-")
        self.endpoint = Endpoint(base_url, api_key=api_key, timeout=timeout, user_agent=user_agent, headers=headers,
                                 session_id=session_id)
        self.model, self.voice = model, voice

    def capabilities(self) -> Capability:
        return Capability(configured=True, flags=(("format", "wav"),))

    def __repr__(self) -> str:
        return f"OpenAISpeech({self.endpoint.shown()!r}, model={self.model!r})"

    def synthesize(self, voice_ref: str | None, text: str, lang: str | None = None) -> tuple[bytes, dict]:
        voice = voice_ref if voice_ref is not None else self.voice
        if not isinstance(voice, str) or not VOICE_RE.match(voice):
            raise ValueError("a voice is a name of 1-64 letters, digits or _.:-")
        if not isinstance(text, str) or not text.strip() or len(text) > MAX_SPEECH_CHARS:
            raise ValueError(f"the text is 1-{MAX_SPEECH_CHARS} characters")
        _language(lang)
        payload = {"model": self.model, "voice": voice, "input": text, "response_format": "wav"}
        audio, content_type = self.endpoint.post_for_bytes("audio/speech", payload, limit=MAX_AUDIO_BYTES)
        if len(audio) < 12 or audio[:4] != b"RIFF" or audio[8:12] != b"WAVE":
            raise ValueError("the answer is not WAV audio")
        return audio, {"format": "wav", "bytes": len(audio), "voice": voice}


class OpenAITranscription(EndpointAdapter):
    """Text from an OpenAI-compatible `/audio/transcriptions` endpoint: the clip goes out as the multipart `file`
    (`audio.wav`, audio/wav) with `model`, `response_format=json` and, when given, `language`."""

    def __init__(self, base_url: str, model: str, *, api_key: str | None = None, timeout: float = 120,
                 user_agent: str | None = None, headers=None, session_id: str | None = None):
        self.endpoint = Endpoint(base_url, api_key=api_key, timeout=timeout, user_agent=user_agent, headers=headers,
                                 session_id=session_id)
        self.model = model

    def capabilities(self) -> Capability:
        return Capability(configured=True)

    def __repr__(self) -> str:
        return f"OpenAITranscription({self.endpoint.shown()!r}, model={self.model!r})"

    def transcribe(self, audio: bytes, lang: str | None = None) -> str:
        if not isinstance(audio, (bytes, bytearray)) or not audio or len(audio) > MAX_UPLOAD_BYTES:
            raise ValueError(f"the audio is 1 byte to {MAX_UPLOAD_BYTES // (1024 * 1024)} MiB")
        fields = {"model": self.model, "response_format": "json"}
        if _language(lang) is not None:
            fields["language"] = lang
        answer = self.endpoint.post_multipart("audio/transcriptions", fields, {"file": ("audio.wav", "audio/wav", bytes(audio))})
        text = answer.get("text") if isinstance(answer, dict) else None
        if not isinstance(text, str) or len(text) > MAX_TRANSCRIPT_CHARS:
            raise ValueError("malformed transcription: one bounded text is expected")
        return text
