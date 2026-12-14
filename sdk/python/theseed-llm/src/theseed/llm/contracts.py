"""What the engine asks of a model, independent of who serves it.

A capability is a Protocol; every adapter says what it can do (`capabilities()`), and every capability has a stand-in
for "not configured". The engine never branches on a model's name, a weights path or a provider's response format.
"""

from __future__ import annotations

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


class NotConfigured(RuntimeError):
    """A capability was used that no model serves; the caller treats it as that feature being off."""


@runtime_checkable
class TextGeneration(Protocol):
    """A text model as the engine uses it: one JSON object under a JSON schema per call. `name` names the schema (it is
    sent with it); `temperature` overrides the adapter's own for that call."""

    def capabilities(self) -> Capability: ...

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict: ...


class UnconfiguredText:
    """The text capability when no model is configured: it says so, and a call raises NotConfigured."""

    def capabilities(self) -> Capability:
        return Capability(configured=False)

    def chat_json(self, messages: list[dict], schema: dict, name: str, temperature: float | None = None) -> dict:
        raise NotConfigured("no text model is configured")


def is_configured(model) -> bool:
    """Whether `model` serves calls: not None and, when it states its capabilities, configured. An object with
    `chat_json` and no `capabilities()` (a scripted stand-in) counts as configured."""
    if model is None:
        return False
    capabilities = getattr(model, "capabilities", None)
    return capabilities is None or bool(capabilities().configured)
