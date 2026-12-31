"""The typed field specs of the Seed formats and the checks that apply them.

A spec value is either a predicate or a nested spec dict (the Seed templates plus the optional runtime fields).
"""

from __future__ import annotations

import math

from theseed.core.ids import NAME_RE
from theseed.core.text import MAX_LISTED_ITEMS, _bounded, _show, _text, has_visible_text


# Typed field specs (Seed templates + the optional runtime fields documented in README).
# A spec value is either a predicate or a nested spec dict.
def _is_num(v) -> bool:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return False
    try:                       # a 310-digit integer is not a float, but it is still a number literal
        return math.isfinite(v)
    except (OverflowError, ValueError):
        return False


def _is_int(v, lo: int = 0) -> bool:
    return not isinstance(v, bool) and isinstance(v, int) and v >= lo


def _is_bool(v) -> bool:
    return isinstance(v, bool)


def _enum(*values):
    return lambda v: isinstance(v, str) and v in values


def _strs(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and has_visible_text(x) for x in v)


def _each_once(v) -> bool:
    return _strs(v) and len(set(v)) == len(v)


def _strs_nonempty(v) -> bool:
    return _strs(v) and bool(v)


def _txt(v) -> bool:
    return isinstance(v, str) and has_visible_text(v)


def _name(v) -> bool:
    """An identifier exactly as written: `fullmatch` runs on the original value, so surrounding whitespace is an error
    and never quietly trimmed into a match."""
    return isinstance(v, str) and bool(NAME_RE.fullmatch(v))


MAGIC_SYSTEMS = ("none", "elemental", "tactical_tech", "custom")
MANIFEST_SPEC = {
    "schema": _txt, "world_id": _txt, "display_name": _txt, "version": _txt, "license_content": _txt,
    "license_code": _txt, "non_commercial": _is_bool,
    "shared_flags": lambda v: True,   # validated separately (flag name -> {owner: zone_id})
    "newcomer": lambda v: True,       # validated separately ({carries: [lines]}, or what is counted: `trades.py`)
    "topology": {"type": _enum("vertical_tower", "open_continent", "archipelago", "orbital_ring"),
                 "total_zones": lambda v: _is_int(v, 1), "scale_unit": _txt},
    "ruleset": {"combat_model": _txt, "magic_system": _enum(*MAGIC_SYSTEMS), "permadeath_mode": _txt,
                "currency_name": _txt, "skill_proficiency_cap": lambda v: _is_int(v, 1)},
    "nexus_compatibility": {"accepts_inbound_avatars": _is_bool, "exports_outbound_avatars": _is_bool,
                            "conversion_profile": _txt, "strip_world_exclusive_items": _is_bool,
                            "preserve_skill_proficiency_ratio": _is_num, "partners": _strs},
}
ZONE_README_SPEC = {
    "zone_id": _txt, "name": _txt, "en_name": _txt, "tier": lambda v: _is_int(v, 1),
    "recommended_level": lambda v: isinstance(v, list) and len(v) == 2 and all(_is_int(x) for x in v) and v[0] <= v[1],
    "climate": _txt, "safe_zone_radius_m": _is_num, "anti_crystal_boss_room": _is_bool, "status": _txt,
    "maintainers": _strs,
    "opening_quests": lambda v: _each_once(v),   # quest ids: what somebody new is shown first, in this order
    "near": lambda v: _each_once(v),             # zone ids: the zones one step away
}
ENV_SPEC = {
    "schema": _txt, "zone_id": _txt, "zone_name": _txt, "diameter_km": _is_num, "gravity_g": _is_num,
    "atmosphere": {"temperature_c": _is_num, "humidity_pct": _is_num, "barometric_hpa": _is_num,
                   "wind_speed_ms": _is_num, "wind_direction": _txt, "weather_cycle": _strs_nonempty},
    "sight": {"sky_preset": _txt, "sun_elevation_deg": _is_num, "fog_density": _is_num,
              "dominant_palette": _strs, "landmark_visibility_km": _is_num},
    "hearing": {"acoustic_profile": _txt, "ambient_db": _is_num, "layers": _strs_nonempty},
    "touch": {"ground_materials": _strs_nonempty, "surface_friction": _is_num, "air_feel": _txt},
    "smell": {"primary_notes": _strs_nonempty, "secondary_notes": _strs},
    "taste_local_specialties": _strs,
    "cycles": lambda v: True,   # validated separately
    "chimes": lambda v: True,   # validated separately, once the places are known (`living.parse_chimes`)
    "special_weather": lambda v: True, "weather_days": lambda v: True,   # validated separately (`living.parse_weather`)
}
ENV_REQUIRED = [("atmosphere", "temperature_c"), ("hearing", "layers"), ("touch", "ground_materials"), ("smell", "primary_notes")]
NPC_SPEC = {"npc_id": _name, "name": _txt, "role": _txt,
            "is_ai_npc": _is_bool, "publicly_known": _is_bool, "height_m": _is_num, "aliases": _strs,
            "appears_when": lambda v: True, "persona": lambda v: True, "periods": lambda v: True}   # last three validated separately
PERSONA_TIERS = ("AMBIENT", "VENDOR", "QUEST_GIVER", "COMPANION", "WORLD_UNIQUE")
PERSONA_SOURCES = ("original", "derived")
PERSONA_FM_SPEC = {"persona_id": _txt, "npc_id": _name, "tier": _enum(*PERSONA_TIERS), "version": _txt,
                   "source": _enum(*PERSONA_SOURCES), "license": _txt}
PERSONA_FM_OPTIONAL = {"period": _name}
PERSONA_SPEC = {"speech_style": _txt, "knowledge_scope": lambda v: True, "values": _strs,
                "daily_routine": lambda v: True, "boundaries": _strs}
QUEST_SPEC = {"quest_id": _txt, "title": _txt, "type": _enum("main_story", "side_story", "dynamic_ecology", "hidden_chain"),
              "zone_id": _txt, "recommended_level": _is_int, "repeatable": _is_bool, "prerequisites": _strs,
              "until_flags": lambda v: _flag_ref_list(v), "during": lambda v: _during(v),
              "afterwards": lambda v: True,   # validated separately
              "flag_rules": lambda v: True}
#: `scope` (optional, RFC-0003): "player" (the default, a flag of the player who established it) or "world" (the
#: world layer: every player of a shared world sees it). A shared flag (RFC-0002) takes the scope its owner zone's rule
#: says, "player" by default: scope and sharing are two dimensions (RFC-0002 §2.2).
RULE_KEYS = {"requires_flags", "requires_any_flags", "excludes_flags", "phases", "npc_present", "trigger", "scope"}
RULE_SCOPES = ("player", "world")
#: an NPC card's `appears_when`: from when on they may appear, until when, and what is said of them after that
APPEARS_KEYS = {"requires_flags", "requires_any_flags", "until_flags", "afterwards"}
PERIOD_KEYS = {"id", "when_flags", "role", "persona"}
#: how many periods a card may have
MAX_PERIODS = 8
#: the most characters of `appears_when.afterwards`, and of a line of a quest's `afterwards`
AFTERWARDS_CHARS, FINISHED_CHARS = 120, 300
#: `newcomer.carries` of the manifest: the most lines, and the most characters of one
MAX_CARRIES, CARRIES_CHARS = 5, 40


def check_fields(d: dict, spec: dict, where: str, errors: list[str]) -> None:
    """Unknown keys and wrong value types are errors; nested specs recurse. A value is only ever quoted through
    `_show`, so an error message stays short whatever the offending value is.

    With bounded diagnostics (`errors` is a Diagnostics) only the first few unknown keys of one mapping
    get a message each: the rest are counted and summarised, so a mapping with thousands of unknown keys
    never turns into thousands of strings.
    """
    cap = getattr(errors, "unknown_cap", None)
    listed = hidden = 0
    for k, v in d.items():
        if k not in spec:
            if cap is None or listed < cap:
                errors.append(f"{where}: unknown key {_show(k)}")
                listed += 1
            else:
                hidden += 1
        elif isinstance(spec[k], dict):
            if not isinstance(v, dict):
                errors.append(f"{where}.{k}: must be a mapping")
            else:
                check_fields(v, spec[k], f"{where}.{k}", errors)
        elif not spec[k](v):
            if spec is ZONE_README_SPEC and k in ("near", "opening_quests"):
                errors.append(f"{where}: {k}: must be a list of distinct zone or quest ids")
            else:
                errors.append(f"{where}.{k}: invalid value {_show(v)}")
    if hidden:
        errors.skip(hidden)
        errors.note(f"{where}: {hidden} more unknown keys are not listed")


# --------------------------------------------------------------------------- strict type helpers

def _num(v) -> float | None:
    if isinstance(v, bool) or not isinstance(v, (int, float)):
        return None
    try:
        return float(v) if math.isfinite(v) else None
    except (OverflowError, ValueError):     # an integer too large for a float is not a number
        return None


def _text_list(v, allow_empty: bool = False) -> bool:
    return isinstance(v, list) and (allow_empty or bool(v)) and all(_text(x) for x in v)


def _name_list(v) -> bool:
    return isinstance(v, list) and all(isinstance(x, str) and NAME_RE.fullmatch(x) for x in v)


def _flag_ref(v) -> bool:
    """A flag reference: a flag of this zone (`<flag>`), or a shared flag of another zone (`<zone_id>/<flag>`).
    A zone id is any text without `/` or NUL; the flag part follows the flag-name rule."""
    if not isinstance(v, str):
        return False
    if "/" in v:
        zone, _, flag = v.partition("/")
        return bool(zone) and "\x00" not in zone and "/" not in flag and bool(NAME_RE.fullmatch(flag))
    return bool(NAME_RE.fullmatch(v))


def _flag_ref_list(v) -> bool:
    return isinstance(v, list) and all(_flag_ref(x) for x in v)


def one_of_flags(v) -> bool:
    """`requires_any_flags`: two flags or more, each once. (Of one flag nothing is left to choose: that is `requires_flags`; an empty list
    would say that nothing will do, or that anything does.)"""
    return _flag_ref_list(v) and len(v) > 1 and len(set(v)) == len(v)


ONE_OF_RULE = "must be a list of two or more flag names or <zone_id>/<flag> references, each once (for one flag write requires_flags)"


def _during(v) -> bool:
    """The events, or stages of them (`<event>/<stage>`), while which a quest is there."""
    return isinstance(v, list) and bool(v) and all(isinstance(x, str) and x.count("/") < 2 and _name_list(x.split("/")) for x in v)


def _unknown(d: dict, allowed: set[str], where: str, errors: list[str]) -> None:
    """One error naming the unknown keys of a mapping (at most MAX_LISTED_ITEMS of them, then a count).

    The keys are YAML data: they are rendered with `_show` and only up to the cap, never with
    `str()` over all of them (an integer key with thousands of digits does not survive `str()`).
    """
    shown, more = [], 0
    for k in d:
        if k in allowed:
            continue
        if len(shown) < MAX_LISTED_ITEMS:
            shown.append(_show(k))
        else:
            more += 1
    if shown:
        shown.sort()
        tail = f", … and {more} more" if more else ""
        errors.append(_bounded(f"{where}: unknown keys [{', '.join(shown)}{tail}]"))
