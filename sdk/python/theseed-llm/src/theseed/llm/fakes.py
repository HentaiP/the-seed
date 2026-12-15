"""Scripted stand-ins for every capability: deterministic, offline, for tests, golden runs and trying a world pack out.

* `FakeText(script)` answers from a JSONL script, one line per call, in order (see `FakeText`).
* `FakeDecision` lives with the other decision adapters (`theseed.llm.decision`).
* `FakeEmbedding(dimensions, model_id)` hashes words and character pairs into a vector: the same text gives the same
  vector, texts that share words point the same way.
* `FakeSpeech(script)` returns scripted audio, or a silent WAV whose length follows the text.
* `FakeTranscription(script)` returns scripted text.

Each keeps what it was asked in `calls`.
"""

from __future__ import annotations

import copy
import hashlib
import io
import json
import math
import re
import urllib.error
import wave

from theseed.core.text import json_nesting_exceeds

from .contracts import Capability, EmbeddingCapability
from .replies import MAX_RESPONSE_DEPTH, _pairs_hook, parse_model_json


class ScriptError(RuntimeError):
    """A script that cannot be followed: it ran out, it expected another call, or one of its lines is not an entry. Not a
    model failure: it ends the run, so a script that no longer fits the engine is noticed."""


#: What a scripted `"error"` raises: the failures the engine treats as transport problems.
SCRIPTED_ERRORS = {
    "refused": lambda: urllib.error.URLError(ConnectionRefusedError(111, "Connection refused")),
    "timeout": lambda: TimeoutError("timed out"),
    "http500": lambda: urllib.error.HTTPError("http://scripted.invalid/", 500, "HTTP error", None, io.BytesIO(b"")),
}


def parse_script(text: str) -> list[dict]:
    """The entries of a JSONL script: one JSON object per non-blank line, with exactly one of `reply` (a JSON value, or
    a string that is the raw reply text) or `error` (one of SCRIPTED_ERRORS), and optionally `name`, the schema name the
    call must ask with. Lines starting with `#` are comments. Raises ScriptError naming the line."""
    entries = []
    for number, line in enumerate(text.splitlines(), 1):
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        try:
            if json_nesting_exceeds(line, MAX_RESPONSE_DEPTH):
                raise ValueError("nesting is too deep")
            entry = json.loads(line, object_pairs_hook=_pairs_hook)
        except (ValueError, RecursionError):
            entry = None
        if not isinstance(entry, dict) or set(entry) - {"reply", "error", "name"} or ("reply" in entry) == ("error" in entry):
            raise ScriptError(f"script line {number}: an entry is an object with a reply or an error (and maybe a name)")
        if "error" in entry and entry["error"] not in SCRIPTED_ERRORS:
            raise ScriptError(f"script line {number}: the error is one of {', '.join(SCRIPTED_ERRORS)}")
        if "name" in entry and not isinstance(entry["name"], str):
            raise ScriptError(f"script line {number}: a name is a string")
        entries.append(entry)
    return entries


class FakeText:
    """A text model that answers from a script. `script` is JSONL text (`parse_script`) or a list of entries of the same
    shape. Each call takes the next entry: a `reply` that is a string is the raw reply text and anything else is sent as
    its JSON, and either way the engine's own reply parser decodes it (`parse_model_json`), so a script can hold every
    malformed reply a model can send; an `error` is raised as the call's transport failure. A `name` that differs from
    the call's schema name, or a call after the last entry, raises ScriptError. `remaining()` says how many entries are
    left; every call is kept in `calls` (name, temperature, messages and schema, copied)."""

    def __init__(self, script):
        entries = parse_script(script) if isinstance(script, str) else [dict(e) for e in script]
        for entry in entries:
            if not isinstance(entry, dict) or ("reply" in entry) == ("error" in entry):
                raise ScriptError("an entry is an object with a reply or an error")
        self.entries, self.calls = entries, []

    def capabilities(self) -> Capability:
        return Capability(configured=True)

    def remaining(self) -> int:
        return len(self.entries)

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        self.calls.append({"name": name, "temperature": temperature, "messages": copy.deepcopy(messages),
                           "schema": copy.deepcopy(schema)})
        if not self.entries:
            raise ScriptError(f"the script has no entry left for call {len(self.calls)} ({name})")
        entry = self.entries.pop(0)
        if "name" in entry and entry["name"] != name:
            raise ScriptError(f"call {len(self.calls)} asks with {name!r}, the script expected {entry['name']!r}")
        if "error" in entry:
            raise SCRIPTED_ERRORS[entry["error"]]()
        reply = entry["reply"]
        return parse_model_json(reply if isinstance(reply, str) else json.dumps(reply, ensure_ascii=False))


_WORD_RE = re.compile(r"[A-Za-z0-9]+|[^\W\d_A-Za-z]+")


def hashed_tokens(text: str) -> list[str]:
    """The tokens `FakeEmbedding` hashes: ASCII words (lower case), and each pair of neighbouring characters of every
    other run of letters (single characters for a run of one), so text without spaces between words still shares
    tokens."""
    tokens = []
    for run in _WORD_RE.findall(text):
        if run.isascii():
            tokens.append(run.lower())
        elif len(run) == 1:
            tokens.append(run)
        else:
            tokens.extend(run[i:i + 2] for i in range(len(run) - 1))
    return tokens


class FakeEmbedding:
    """Deterministic vectors: every token (`hashed_tokens`) adds +1 or -1 at a position chosen by its SHA-256, and the
    vector is scaled to length 1 (a text without tokens is all zeros). `capabilities()` states `dimensions` and
    `model_id`, the index version key."""

    def __init__(self, dimensions: int = 64, model_id: str = "fake-embedding"):
        if not isinstance(dimensions, int) or isinstance(dimensions, bool) or not 1 <= dimensions <= 4096:
            raise ValueError("dimensions is a number from 1 to 4096")
        self.dimensions, self.model_id, self.calls = dimensions, model_id, []

    def capabilities(self) -> EmbeddingCapability:
        return EmbeddingCapability(configured=True, dimensions=self.dimensions, model_id=self.model_id)

    def embed(self, texts: list[str]) -> list[list[float]]:
        if not isinstance(texts, list) or not all(isinstance(t, str) for t in texts):
            raise TypeError("texts is a list of strings")
        self.calls.append(list(texts))
        out = []
        for text in texts:
            vector = [0.0] * self.dimensions
            for token in hashed_tokens(text):
                digest = hashlib.sha256(token.encode("utf-8")).digest()
                vector[int.from_bytes(digest[:4], "big") % self.dimensions] += 1.0 if digest[4] & 1 else -1.0
            norm = math.sqrt(sum(v * v for v in vector))
            out.append([v / norm for v in vector] if norm else vector)
        return out


def silent_wav(seconds: float, sample_rate: int = 16_000) -> bytes:
    """A mono 16-bit WAV of silence."""
    buffer = io.BytesIO()
    with wave.open(buffer, "wb") as clip:
        clip.setnchannels(1)
        clip.setsampwidth(2)
        clip.setframerate(sample_rate)
        clip.writeframes(b"\x00\x00" * int(seconds * sample_rate))
    return buffer.getvalue()


class FakeSpeech:
    """Scripted speech, for a named voice or reference audio alike (it serves `Speech` and `CloneSpeech`). `script` is
    None (a silent WAV of 50 ms per character, at most 10 s), a mapping from text to audio bytes, or a callable
    `(voice_ref, text, lang)` returning (bytes, meta) or bytes."""

    def __init__(self, script=None):
        self.script, self.calls = script, []

    def capabilities(self) -> Capability:
        return Capability(configured=True, flags=(("format", "wav"),))

    def synthesize(self, voice_ref, text: str, lang: str | None = None) -> tuple[bytes, dict]:
        self.calls.append({"voice": voice_ref if isinstance(voice_ref, str) else "<reference audio>", "text": text,
                           "lang": lang})
        if callable(self.script):
            made = self.script(voice_ref, text, lang)
            audio, meta = made if isinstance(made, tuple) else (made, {})
        elif isinstance(self.script, dict):
            audio, meta = self.script[text], {}
        else:
            audio, meta = silent_wav(min(10.0, 0.05 * len(text))), {}
        return audio, {"format": "wav", "bytes": len(audio), **meta}


class FakeTranscription:
    """Scripted transcription: `script` is a string (every clip says it), a mapping from audio bytes to text, or a
    callable `(audio, lang)` returning the text."""

    def __init__(self, script: object = ""):
        self.script, self.calls = script, []

    def capabilities(self) -> Capability:
        return Capability(configured=True)

    def transcribe(self, audio: bytes, lang: str | None = None) -> str:
        self.calls.append({"bytes": len(audio), "lang": lang})
        if callable(self.script):
            return self.script(audio, lang)
        if isinstance(self.script, dict):
            return self.script[audio]
        return str(self.script)
