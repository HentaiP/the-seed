"""The Seed SDK turn engine.

A turn goes planner → gatekeeper → writer → gatekeeper → commit: the engine owns the state, the models only propose,
and a flag-related rejection discards the whole turn while format problems are retried.
"""

__all__: list[str] = []
