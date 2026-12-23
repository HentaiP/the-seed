"""The Seed SDK core: what every other package shares, and nothing that touches the outside world.

Data types of a validated zone (`Phase`, `Npc`, `Quest`, `Persona`, `Zone`), the error types, the validation budgets
(`ValidationLimits`, `Diagnostics`, `Meter`), the text-safety helpers (`visible_form`, `display_text`, `report_text`,
`safe_line`, `dump_json`), the identifier patterns (`NAME_RE`) and the section markers of the engine's requests. No file,
network or YAML access happens here.
"""

from .errors import BudgetSpent, DuplicateKeyError, MalformedResponse, PackError, UnusableResponse, WrappedTooDeep
from .ids import FLAG_SET_RE, NAME, NAME_RE
from .limits import Diagnostics, Meter, ValidationLimits
from .numeric import INVALID_NUMBER, MAX_INT_DIGITS, finite_number, parse_int
from .said import MARKS, is_mark, said_form, same_said, statements
from .sections import (ENGINE_SECTIONS, MEMORY_SECTIONS, PERSONA_FORBIDDEN_TAGS, SEC_FLAGS, SEC_MEMORY,
                       SEC_MEMORY_RULE, SEC_NOTE, SEC_OPENING, SEC_OUTCOME, SEC_PERSONA, SEC_PERSONA_RULE, SEC_PLACES,
                       SEC_PLAN, SEC_PLAYER, SEC_QUESTS, SEC_RELATED, SEC_ROSTER, SEC_STATE)
from .text import (ALLOWED_FORMAT, MAX_JSON_DEPTH, bounded_repr, decoded_nodes, decoded_strings, display_text, dump_json,
                   format_characters, has_unpaired_surrogate, has_visible_text, json_nesting_exceeds,
                   reject_format_characters, replace_surrogates, report_text, safe_line, strip_format_characters,
                   visible_form)
from .types import Npc, Persona, Phase, Quest, ValidationResult, Zone

__all__ = [
    "ALLOWED_FORMAT", "BudgetSpent", "Diagnostics", "DuplicateKeyError", "ENGINE_SECTIONS", "FLAG_SET_RE", "INVALID_NUMBER",
    "MARKS", "MAX_INT_DIGITS", "MAX_JSON_DEPTH", "MEMORY_SECTIONS", "MalformedResponse", "Meter", "NAME", "NAME_RE", "Npc", "PERSONA_FORBIDDEN_TAGS", "PackError",
    "Persona", "Phase", "Quest", "SEC_FLAGS", "SEC_MEMORY", "SEC_MEMORY_RULE", "SEC_NOTE", "SEC_OPENING", "SEC_OUTCOME", "SEC_PERSONA", "SEC_PERSONA_RULE", "SEC_PLACES",
    "SEC_PLAN", "SEC_PLAYER", "SEC_QUESTS", "SEC_RELATED", "SEC_ROSTER", "SEC_STATE", "UnusableResponse",
    "ValidationLimits", "ValidationResult", "WrappedTooDeep", "Zone", "bounded_repr", "decoded_nodes", "decoded_strings", "display_text", "dump_json",
    "finite_number", "format_characters", "has_unpaired_surrogate", "has_visible_text", "is_mark", "json_nesting_exceeds", "parse_int", "reject_format_characters", "replace_surrogates",
    "report_text", "safe_line", "said_form", "same_said", "statements", "strip_format_characters", "visible_form",
]
