"""The Seed SDK turn engine.

    session = Session(world, text_model)            # plan=True, attempts=2, history_turns=6, minutes_per_turn=5
    result = session.act("我走到燈守塔下。")          # TurnResult: status, text, flags_set, notes, world_snapshot, cause
    requests = session.preview("我走到燈守塔下。")    # what a turn would send (the dry run)

    session = Session(world, ModelSet(text=..., decision=...), memory=SqliteStore(save_dir))   # with NPC memory

A turn goes planner → gatekeeper → writer → gatekeeper → commit. The engine owns the state and the models only propose:
a flag or cast rejection discards the whole turn, format problems are retried, and a discarded turn changes nothing (its
`cause` says whether the gatekeeper refused it or the model service could not be used, and so does the line it renders).
With a memory store (default: none, and then every request is what it always was) the plan-mode writer is shown what the
NPCs on stage recall, a committed turn records what they witnessed and were told (`theseed.session.memory`), and a
world's day that ended is consolidated at the start of the next turn or wait, after the world save of what ended it; the
planner never sees memory.
"""

from .engine import DISCARDED_TURN, SERVICE_UNAVAILABLE_TURN, Session, TurnResult
from .gate import matches_schema, plan_schema, turn_schema, valid_plan, valid_turn
from .memory import memory_block, recall_text, turn_events
from .prompts import build_turn_message, persona_prompt_block

__all__ = ["DISCARDED_TURN", "SERVICE_UNAVAILABLE_TURN", "Session", "TurnResult", "build_turn_message", "matches_schema",
           "memory_block",
           "persona_prompt_block", "plan_schema", "recall_text", "turn_events", "turn_schema", "valid_plan",
           "valid_turn"]
