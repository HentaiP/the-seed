"""The budgets of one validation run, the meter that charges them and the bounded error list they produce."""

from __future__ import annotations

import contextlib
from dataclasses import dataclass

from .errors import BudgetSpent


@dataclass(frozen=True)
class ValidationLimits:
    """Budgets for one validation run.

    The command line and the MCP server both pass `ValidationLimits()`, so one crafted world pack cannot turn
    a bounded run into unbounded work; a caller of the library that passes none gets no budgets.
    `yaml_nodes` and `yaml_depth` bound a single document; `yaml_total_*` bound all the YAML one validation
    (or one whole audit) parses, so many small documents cannot add up to unbounded work either. `yaml_number_chars` bounds one number literal: what a number costs to
    construct is not covered by the node count (a sexagesimal `1:1:1:...` is one node, built by
    quadratic big-integer arithmetic). The files are bounded the same way: `max_entries` is how many
    directory entries one validation looks at (an audit: all its zones together; the walk that finds the
    zones has a budget of its own), `max_read_bytes` how many bytes of pack files it reads, and `max_depth`
    how many directory levels the search for zones goes down. The cross-file analysis has its own budgets: `max_flags` and `max_edges`
    (flag rules plus NPC `appears_when` entries) are checked before anything is built,
    `max_dependency_edges` counts the same graph after `npc_present` has been expanded into the
    NPCs' own requirements, `max_graph_steps` is the work the closure and the exclusion check may
    spend, and `max_diagnostics` is how many problems the analysis lists before it stops.

    Diagnostics are bounded while they are produced, not afterwards: a mapping lists `max_unknown_keys`
    unknown keys one by one and summarises the rest, one file keeps `max_file_errors` messages, one zone
    keeps `max_zone_errors`. Everything beyond that is still *counted* (see Diagnostics), so the verdict
    and the totals never depend on how many messages were kept. `max_report_bytes` caps the text of an
    audit report, which is built incrementally. Spending a budget is a bounded validation error, never
    an exception.
    """

    yaml_nodes: int = 50_000
    yaml_depth: int = 64
    yaml_number_chars: int = 64
    yaml_total_nodes: int = 1_000_000
    yaml_total_bytes: int = 33_554_432
    yaml_total_docs: int = 20_000
    max_flags: int = 2_000
    max_edges: int = 20_000
    max_dependency_edges: int = 20_000
    max_graph_steps: int = 1_000_000
    max_diagnostics: int = 200
    max_unknown_keys: int = 10
    max_file_errors: int = 50
    max_zone_errors: int = 500
    max_report_bytes: int = 262_144
    max_entries: int = 20_000
    max_read_bytes: int = 67_108_864
    max_depth: int = 32

    @classmethod
    def default(cls) -> "ValidationLimits":
        """The budgets the command line and the MCP server validate under."""
        return cls()


class Diagnostics(list):
    """The error list of one bounded validation.

    A validation without limits uses a plain list and nothing here applies to it. With limits this is still a list of
    messages in order, but it stops *storing* them at `max_zone_errors` (and one file at
    `max_file_errors`) while `total` keeps counting every error that was found. `total` is therefore what
    to compare when asking "did this file add an error?" or "how many errors are there?"; `len()` is only
    how many messages were kept. A line that stands in for errors that were counted but not listed
    ("37 more unknown keys are not listed") is stored with `note()` and is not counted again.
    """

    def __init__(self, limits: ValidationLimits):
        super().__init__()
        self.total = 0
        self.unknown_cap = limits.max_unknown_keys
        self._room = limits.max_zone_errors
        self._file_room = limits.max_file_errors
        self._scope: list | None = None            # [label, errors reported in the file being read]

    def append(self, message: str) -> None:
        self.total += 1
        scope = self._scope
        if scope is not None:
            scope[1] += 1
            if scope[1] > self._file_room:
                return
        self._keep(message)

    def skip(self, count: int = 1) -> None:
        """Count errors that are deliberately not stored."""
        self.total += count

    def note(self, message: str) -> None:
        """Store a line that stands in for errors already counted (or counted by `skip`)."""
        self._keep(message)

    def replay(self, messages: list[str], total: int) -> None:
        """Add what an earlier, identical file reported (a manifest shared by many zones)."""
        for message in messages:
            self._keep(message)
        self.total += total

    def _keep(self, message: str) -> None:
        if len(self) < self._room:
            list.append(self, message)

    @contextlib.contextmanager
    def file(self, label: str):
        """Errors reported inside the block belong to one file, which keeps at most `max_file_errors`."""
        outer, scope = self._scope, [label, 0]
        self._scope = scope
        try:
            yield
        finally:
            self._scope = outer
            if scope[1] > self._file_room:
                self.note(f"{label}: {scope[1] - self._file_room} more errors are not listed "
                          f"(one file lists its first {self._file_room})")


def _nerr(errors) -> int:
    """How many errors have been reported so far (not how many were kept)."""
    return errors.total if isinstance(errors, Diagnostics) else len(errors)


def _file_scope(errors, label: str):
    """`errors.file(label)` for bounded diagnostics; nothing for a plain list."""
    return errors.file(label) if isinstance(errors, Diagnostics) else contextlib.nullcontext()


class Meter:
    """What one validation (or one audit) has used so far: YAML documents, bytes and nodes, directory entries
    looked at and bytes of files read.

    One meter is shared by every file of the run, so a pack of thousands of small documents (or of
    thousands of entries) is bounded by what it costs in all, not only by what each file costs.
    """

    def __init__(self, limits: ValidationLimits):
        self.limits = limits
        self.docs = self.bytes = self.nodes = self.entries = self.read_bytes = 0

    def begin(self, text: str) -> None:
        """One more document is about to be parsed."""
        self.docs += 1
        self.bytes += len(text.encode("utf-8", "replace"))
        if self.docs > self.limits.yaml_total_docs:
            raise BudgetSpent(f"the YAML work of this validation passed its budget: more than "
                              f"{self.limits.yaml_total_docs} documents are being parsed")
        if self.bytes > self.limits.yaml_total_bytes:
            raise BudgetSpent(f"the YAML work of this validation passed its budget: more than "
                              f"{self.limits.yaml_total_bytes} bytes of YAML are being parsed")

    def node(self) -> None:
        self.nodes += 1
        if self.nodes > self.limits.yaml_total_nodes:
            raise BudgetSpent(f"the YAML work of this validation passed its budget: more than "
                              f"{self.limits.yaml_total_nodes} nodes are being parsed")

    def entry(self) -> None:
        """One more directory entry is about to be looked at (charged before it is classified or filtered)."""
        self.entries += 1
        if self.entries > self.limits.max_entries:
            raise BudgetSpent(f"the directories of this validation passed their budget: more than "
                              f"{self.limits.max_entries} entries are being listed")

    def read(self, size: int) -> None:
        """`size` more bytes of a pack file have been read."""
        self.read_bytes += size
        if self.read_bytes > self.limits.max_read_bytes:
            raise BudgetSpent(f"the files of this validation passed their budget: more than "
                              f"{self.limits.max_read_bytes} bytes are being read")
