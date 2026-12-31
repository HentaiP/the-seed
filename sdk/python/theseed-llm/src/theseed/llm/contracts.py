"""What the engine asks of a model, independent of who serves it.

A capability is a Protocol; every adapter says what it can do (`capabilities()`), and every capability has a stand-in
for "not configured". The engine never branches on a model's name, a weights path or a provider's response format: a
model name is an opaque string handed to the endpoint (and, for embeddings, an index version key compared for equality).

Five capabilities:

* `TextGeneration`: one JSON object under a JSON schema per call (`chat_json`).
* `Decision`: typed questions over engine-listed candidates (`evaluate`, see `theseed.llm.decision`).
* `Embedding`: vectors for texts (`embed`); its capability states `dimensions` and `model_id`.
* `Speech`: audio for a text in a named voice (`synthesize`); `CloneSpeech` is the variant whose voice is reference audio.
* `Transcription`: the text of an audio clip (`transcribe`).

The stand-ins: `UnconfiguredDecision` answers `{"status": "not_configured", "answers": {}}` and never raises; the other
four raise `NotConfigured`, which a caller treats as that feature being off.
"""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from typing import Protocol, runtime_checkable


@dataclass(frozen=True)
class Capability:
    """What one adapter can do: whether it serves anything at all (`configured`), the languages it states (empty: not
    stated), whether it streams, and any further flags as name/value pairs."""

    configured: bool = True
    languages: tuple[str, ...] = ()
    streaming: bool = False
    flags: tuple[tuple[str, object], ...] = field(default=())


@dataclass(frozen=True)
class EmbeddingCapability(Capability):
    """An embedding adapter's capability: also the vector size (`dimensions`, 0 while unknown) and `model_id`, the key an
    index of its vectors is versioned by (compared for equality only: vectors of two models are never mixed)."""

    dimensions: int = 0
    model_id: str = ""


class NotConfigured(RuntimeError):
    """A capability was used that no model serves; the caller treats it as that feature being off."""


@runtime_checkable
class TextGeneration(Protocol):
    """A text model as the engine uses it: one JSON object under a JSON schema per call. `name` names the schema (it is
    sent with it); `temperature` overrides the adapter's own for that call."""

    def capabilities(self) -> Capability: ...

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict: ...


@runtime_checkable
class Decision(Protocol):
    """Typed questions answered over engine-listed candidates (`theseed.llm.decision`): the result's `status` is
    "selected", "not_configured" or "error", and an answer outside a question's `criteria` is an error."""

    def capabilities(self) -> Capability: ...

    def evaluate(self, state: dict, questions: dict) -> dict: ...


@runtime_checkable
class Embedding(Protocol):
    """Vectors for texts, one per text, all of `capabilities().dimensions` numbers."""

    def capabilities(self) -> EmbeddingCapability: ...

    def embed(self, texts: list[str]) -> list[list[float]]: ...


@runtime_checkable
class Speech(Protocol):
    """Audio for `text` in a named voice (`voice_ref` is the voice's name): (audio bytes, meta), meta saying at least the
    `format`."""

    def capabilities(self) -> Capability: ...

    def synthesize(self, voice_ref: str, text: str, lang: str | None = None) -> tuple[bytes, dict]: ...


@runtime_checkable
class CloneSpeech(Protocol):
    """The speech variant that clones a reference voice: `voice_ref` is reference audio (its bytes, or a path the adapter
    reads). No adapter of the SDK serves it; it is the interface a cloning service plugs into."""

    def capabilities(self) -> Capability: ...

    def synthesize(self, voice_ref: bytes | str | os.PathLike, text: str, lang: str | None = None) -> tuple[bytes, dict]: ...


@runtime_checkable
class Transcription(Protocol):
    """The text spoken in an audio clip."""

    def capabilities(self) -> Capability: ...

    def transcribe(self, audio: bytes, lang: str | None = None) -> str: ...


class UnconfiguredText:
    """The text capability when no model is configured: it says so, and a call raises NotConfigured."""

    def capabilities(self) -> Capability:
        return Capability(configured=False)

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        raise NotConfigured("no text model is configured")


class UnconfiguredDecision:
    """The decision capability when no model is configured: every evaluation answers "not configured", never raises."""

    def capabilities(self) -> Capability:
        return Capability(configured=False)

    def evaluate(self, state: dict, questions: dict) -> dict:
        return {"status": "not_configured", "answers": {}}


class UnconfiguredEmbedding:
    """The embedding capability when no model is configured: no dimensions, no model, and a call raises NotConfigured."""

    def capabilities(self) -> EmbeddingCapability:
        return EmbeddingCapability(configured=False)

    def embed(self, texts: list[str]) -> list[list[float]]:
        raise NotConfigured("no embedding model is configured")


class UnconfiguredSpeech:
    """The speech capability when no model is configured: a call raises NotConfigured."""

    def capabilities(self) -> Capability:
        return Capability(configured=False)

    def synthesize(self, voice_ref, text: str, lang: str | None = None) -> tuple[bytes, dict]:
        raise NotConfigured("no speech model is configured")


class UnconfiguredTranscription:
    """The transcription capability when no model is configured: a call raises NotConfigured."""

    def capabilities(self) -> Capability:
        return Capability(configured=False)

    def transcribe(self, audio: bytes, lang: str | None = None) -> str:
        raise NotConfigured("no transcription model is configured")


def needed(model):
    """`model` for a call that what is being made cannot do without. A host that leaves a call out where there is no room for it now (a
    turn's recall goes on without its second lane) gives another here, that waits (`for_need` of its class); any other model is itself."""
    make = getattr(type(model), "for_need", None)
    return make(model) if callable(make) else model


class NoRoom(TimeoutError):
    """A host left this call out: there was no room for it now, and what is being made can do without it."""


def spared(model):
    """`model` for a call there is something else for already, which is not worth a wait: a host whose calls wait for their room gives
    another here (`for_spare` of its class), whose call is NoRoom where it would have to; any other model is itself."""
    make = getattr(type(model), "for_spare", None)
    return make(model) if callable(make) else model


def is_configured(model) -> bool:
    """Whether `model` serves calls: not None and, when it states its capabilities, configured. An object with
    `chat_json` and no `capabilities()` (a scripted stand-in) counts as configured."""
    if model is None:
        return False
    capabilities = getattr(model, "capabilities", None)
    return capabilities is None or bool(capabilities().configured)
