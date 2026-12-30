"""What a model call used, as the service says it: tokens, time, and how the answer ended.

    with recording(calls.append):                    # every call the adapters of this package make in this thread
        models.text.chat_json(messages, schema, "turn")
    calls[0].input, calls[0].output, calls[0].finish

A host that wants to know what its models use records it; nobody else pays for it, and nothing about a call changes: the
request is the same bytes with or without a recorder, the answer is the same object, and whatever the service wrote about
its usage (nothing, another shape, text, a negative or an enormous number) is at worst "not known" (None). Reading it
never raises, and neither does a recorder that fails.

Both common spellings of the counts are read (`prompt_tokens` and `completion_tokens`, `input_tokens` and
`output_tokens`). What a service says of money, plans or allowances is not read: what a token costs is the host's to know.
"""

from __future__ import annotations

import contextlib
import contextvars
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace

#: how a call ended: answered with what can be used, cut at the limit of its length, or neither (a failed request, an
#: unusable body, a reply its adapter could make nothing of: what that one used is counted like any other's)
FINISHES = ("ok", "length", "error")
#: each count, and where an answer may hold it: the first of them that does
COUNTS = {
    "input": (("usage", "prompt_tokens"), ("usage", "input_tokens")),
    "output": (("usage", "completion_tokens"), ("usage", "output_tokens")),
    "cached": (("usage", "prompt_tokens_details", "cached_tokens"), ("usage", "input_tokens_details", "cached_tokens")),
    "reasoning": (("usage", "completion_tokens_details", "reasoning_tokens"),
                  ("usage", "output_tokens_details", "reasoning_tokens")),
}
MAX_TOKENS_COUNTED = 1_000_000_000          # of one call: more is no count


@dataclass(frozen=True)
class CallUsage:
    """One call to a model service. A count is None when it was not stated, or not usable as it was stated."""

    capability: str                             # text, decision, embedding
    name: str                                   # what was asked: the name of a text call's schema, else ""
    model: str
    seconds: float
    finish: str                                 # one of FINISHES
    input: int | None = None
    output: int | None = None                   # the reasoning included, as services count it
    cached: int | None = None                   # of the input
    reasoning: int | None = None                # of the output


def _count(answer, path: tuple[str, ...]) -> int | None:
    for name in path:
        if not isinstance(answer, Mapping):
            return None
        answer = answer.get(name)
    good = isinstance(answer, int) and not isinstance(answer, bool) and 0 <= answer <= MAX_TOKENS_COUNTED
    return int(answer) if good else None


def read_usage(answer) -> dict[str, int | None]:
    """The counts of a decoded answer (`COUNTS`' names), None for each that is not known. Never raises."""
    out = {key: next((n for n in (_count(answer, path) for path in paths) if n is not None), None)
           for key, paths in COUNTS.items()}
    for part, whole in (("cached", "input"), ("reasoning", "output")):
        if out[part] is not None and out[whole] is not None and out[part] > out[whole]:
            out[part] = None                      # a part larger than the whole says nothing
    return out


_RECORDER: contextvars.ContextVar[Callable[[CallUsage], None] | None] = \
    contextvars.ContextVar("theseed_llm_usage", default=None)


@contextlib.contextmanager
def recording(recorder: Callable[[CallUsage], None]):
    """Give `recorder` every call an adapter makes while the block runs, in this thread, when the call ends. The
    innermost recorder alone is told."""
    token = _RECORDER.set(recorder)
    try:
        yield
    finally:
        _RECORDER.reset(token)


class _Verdict:
    __slots__ = ("failed",)

    def __init__(self):
        self.failed = False


@contextlib.contextmanager
def judged():
    """(for whoever reads a reply further than its adapter does) Around a call and the judging of what it gave: the
    recorder is told of the calls when the block ends, the last of them as one that failed when `.failed` was set and it had
    ended well by itself. So a call is told once, and as what came of it."""
    verdict, recorder = _Verdict(), _RECORDER.get()
    if recorder is None:
        yield verdict
        return
    held: list[CallUsage] = []
    token = _RECORDER.set(held.append)
    try:
        yield verdict
    finally:
        _RECORDER.reset(token)
        if verdict.failed and held and held[-1].finish == "ok":
            held[-1] = replace(held[-1], finish="error")
        for one in held:
            try:
                recorder(one)
            except Exception:                     # noqa: BLE001 - as in `watched`
                pass


class _Watch:
    """One call on its way: the adapter says what came back, and leaving the block tells the recorder."""

    __slots__ = ("answer", "cut", "failed")

    def __init__(self):
        self.answer, self.cut, self.failed = None, False, False


@contextlib.contextmanager
def watched(capability: str, name: str, model):
    """(for adapters) Around one request and the reading of its answer: put the decoded answer in `.answer`, set `.cut` when
    the service says that it stopped at the limit of its length, and `.failed` when the answer is of no use and nothing is
    raised for it. What the block raises goes on as it is, and the call did not end well."""
    watch, recorder = _Watch(), _RECORDER.get()
    if recorder is None:
        yield watch
        return
    began = time.monotonic()
    try:
        yield watch
    except BaseException:
        watch.failed = True
        raise
    finally:
        took = time.monotonic() - began
        try:
            finish = "length" if watch.cut else "error" if watch.failed or watch.answer is None else "ok"
            recorder(CallUsage(capability, name if isinstance(name, str) else "", model if isinstance(model, str) else "",
                               took, finish, **read_usage(watch.answer)))
        except Exception:                         # noqa: BLE001 - what a call used is never worth the call
            pass
