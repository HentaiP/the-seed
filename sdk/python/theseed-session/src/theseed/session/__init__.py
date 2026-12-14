"""The Seed SDK turn engine.

    session = Session(world, text_model)            # plan=True, attempts=2, history_turns=6, minutes_per_turn=5
    result = session.act("我走到燈守塔下。")          # TurnResult: status, text, flags_set, notes
    requests = session.preview("我走到燈守塔下。")    # what a turn would send (the dry run)

A turn goes planner → gatekeeper → writer → gatekeeper → commit. The engine owns the state and the models only propose:
a flag or cast rejection discards the whole turn, format problems are retried, and a discarded turn changes nothing.
"""

from .engine import DISCARDED_TURN, Session, TurnResult
from .gate import matches_schema, plan_schema, turn_schema, valid_plan, valid_turn
from .prompts import build_turn_message, persona_prompt_block

__all__ = ["DISCARDED_TURN", "Session", "TurnResult", "build_turn_message", "matches_schema", "persona_prompt_block",
           "plan_schema", "turn_schema", "valid_plan", "valid_turn"]
