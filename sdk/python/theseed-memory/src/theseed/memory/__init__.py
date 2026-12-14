"""The Seed SDK NPC memory: reserved, not implemented yet.

The design: each NPC has its own memory in the save directory (never in the world pack): an event log that only the
engine writes, with a closed set of origins (witnessed, told, inferred, authored), recall that fails soft (a turn runs
without memory rather than not at all), and consolidation at the end of a world day. The planner never reads memory.
This package holds the namespace and its dependencies (`theseed.core`, `theseed.fs`) until then.
"""

__all__: list[str] = []
