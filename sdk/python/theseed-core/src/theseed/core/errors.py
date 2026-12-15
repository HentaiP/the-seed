"""Error types shared by the SDK packages."""

from __future__ import annotations


class BudgetSpent(Exception):
    """One validation (or one whole audit) passed an aggregate budget: YAML, directory entries or bytes read.

    Deliberately not a ValueError or a YAMLError: those are one file's problem, this one ends the
    validation. `load_zone` turns it into one bounded error and `run_audit_report` stops there.
    """


class PackError(Exception):
    """A zone does not match the Seed formats (raised by `theseed.pack.load_zone`). `errors` holds the messages that
    were kept and `total` how many errors were found in all (bounded diagnostics keep fewer than they count)."""

    def __init__(self, errors, total: int | None = None):
        self.errors = list(errors)
        self.total = len(self.errors) if total is None else total
        first = self.errors[0] if self.errors else "the zone does not match the Seed formats"
        super().__init__(first if self.total <= 1 else f"{first} (and {self.total - 1} more errors)")


class DuplicateKeyError(ValueError):
    """A JSON object repeated a key: the response is ambiguous and treated as corrupt."""


class WrappedTooDeep(ValueError):
    """A response whose object sits inside more one-element arrays than a decoder unwraps (`MAX_WRAPPING` of
    `theseed.llm.replies`). It is not judged, and it is no format failure either: like a repeated key it is refused as it
    is, so a proposal hidden that deep can never earn a second attempt."""


class MalformedResponse(ValueError):
    """The response is not a bare JSON object, but a complete object can be identified inside it
    (wrapped in one-element arrays, or followed by trailing text). The gatekeeper still judges
    `candidate` so a wrapper cannot hide a rejected flag; the response itself is rejected."""

    def __init__(self, why: str, candidate: dict):
        super().__init__(why)
        self.candidate = candidate


class UnusableResponse(ValueError):
    """The response is JSON, but nothing can be done with it safely: it nests deeper than the parser (or any code that
    walks the result) can follow, or it holds text that is not valid Unicode. It is a format failure like any other
    (`DECODE_ERRORS`): the call is retried or ends as an error, the run goes on. The class is the whole message; nothing
    of the response is quoted. When an object was decoded, `candidate` is that object (the inner one of one-element
    arrays): the gatekeeper judges its flag and cast proposals first, as for `MalformedResponse`, so being unusable can
    never hide a proposal it would have rejected. It is for judging only: it is never echoed or stored."""

    def __init__(self, why: str, candidate: dict | None = None):
        super().__init__(why)
        self.candidate = candidate
