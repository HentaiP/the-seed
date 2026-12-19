"""What a conversion accepts and what it may hand back: nexus/character-conversion.schema.json as code.

`check_avatar(avatar)` is the input rule every caller that takes an avatar from outside applies before converting it (the
MCP `nexus_convert` tool and `seed nexus --convert` both do): only the schema's keys, an id of `[a-z0-9_-]{3,40}`, bounded
names and titles, integer proficiencies in 0-1000, a height and a combat level in their ranges. `check_packet(packet)`
refuses a packet the schema would reject. `convert_checked(avatar, target)` is the three steps in order. Every refusal is
an `AvatarError` (a ValueError) whose message quotes at most a bounded piece of the input.
"""

from __future__ import annotations

import re
from typing import Any

from theseed.core.text import NAME_ECHO_CHARS, bounded_repr, describe_names

from .convert import convert_avatar, world_profiles

AVATAR_ID_RE = re.compile(r"\A[a-z0-9_-]{3,40}\Z")
DISPLAY_NAME_MAX = 48
HEIGHT_RANGE = (0.8, 2.6)
COMBAT_LEVEL_RANGE = (1, 200)
SKILL_RANGE = (0, 1000)
PACKET_SCHEMA_ID = "the-seed/nexus-avatar/v1"
INTEGRITY_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")

AVATAR_KEYS = {"avatar_id", "display_name", "origin_world", "skills", "suspended_skills",
               "height_m", "combat_level_normalized", "titles", "exclusive_items_count"}
AVATAR_REQUIRED = ("avatar_id", "display_name", "origin_world")
TEXT_FIELD_MAX = 200
MAX_SKILLS = 256
MAX_SKILL_NAME = 64
MAX_TITLES = 64                    # keeps a packet bounded
MAX_TITLE_CHARS = 200


class AvatarError(ValueError):
    """An avatar (or a packet) outside nexus/character-conversion.schema.json; the message says which rule."""


def _skill_map(value: Any, field: str) -> dict:
    if not isinstance(value, dict):
        raise AvatarError(f"{field} must be an object mapping skill name to an integer (0-1000)")
    if len(value) > MAX_SKILLS:
        raise AvatarError(f"{field} must have at most {MAX_SKILLS} entries")
    out = {}
    low, high = SKILL_RANGE
    for key, val in value.items():
        if not isinstance(key, str) or not key.strip():
            raise AvatarError(f"{field} keys must be non-empty strings")
        if len(key) > MAX_SKILL_NAME:
            raise AvatarError(f"{field} keys must be at most {MAX_SKILL_NAME} characters")
        if isinstance(val, bool) or not isinstance(val, int):
            raise AvatarError(f"{field}[{bounded_repr(key, NAME_ECHO_CHARS)}] must be an integer (0-1000)")
        if not low <= val <= high:
            raise AvatarError(f"{field}[{bounded_repr(key, NAME_ECHO_CHARS)}] must be between 0 and 1000")
        out[key] = val
    return out


def check_avatar(avatar: Any) -> dict:
    """The avatar as the converter may take it (only the keys it had), or AvatarError."""
    if not isinstance(avatar, dict):
        raise AvatarError("avatar must be an object")
    unknown = set(avatar) - AVATAR_KEYS
    if unknown:
        raise AvatarError(f"avatar has unknown keys {describe_names(unknown)}; allowed: {sorted(AVATAR_KEYS)}")
    avatar_id = avatar.get("avatar_id")
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        raise AvatarError("avatar.avatar_id must match [a-z0-9_-]{3,40}")
    name = avatar.get("display_name")
    if not isinstance(name, str) or not name.strip():
        raise AvatarError("avatar.display_name must be a non-empty string")
    if len(name) > DISPLAY_NAME_MAX:
        raise AvatarError(f"avatar.display_name must be at most {DISPLAY_NAME_MAX} characters")
    origin = avatar.get("origin_world")
    if not isinstance(origin, str) or not origin.strip():
        raise AvatarError("avatar.origin_world must be a non-empty string")
    if len(origin) > TEXT_FIELD_MAX:
        raise AvatarError(f"avatar.origin_world must be at most {TEXT_FIELD_MAX} characters")
    checked = {"avatar_id": avatar_id, "display_name": name, "origin_world": origin}
    checked["skills"] = _skill_map(avatar.get("skills", {}), "avatar.skills")
    if "suspended_skills" in avatar:
        checked["suspended_skills"] = _skill_map(avatar["suspended_skills"], "avatar.suspended_skills")
    if "height_m" in avatar:
        height = avatar["height_m"]
        low, high = HEIGHT_RANGE
        if isinstance(height, bool) or not isinstance(height, (int, float)) or not low <= height <= high:
            raise AvatarError(f"avatar.height_m must be a number in [{low}, {high}]")
        checked["height_m"] = height
    if "combat_level_normalized" in avatar:
        level = avatar["combat_level_normalized"]
        low, high = COMBAT_LEVEL_RANGE
        if isinstance(level, bool) or not isinstance(level, int) or not low <= level <= high:
            raise AvatarError(f"avatar.combat_level_normalized must be an integer between {low} and {high}")
        checked["combat_level_normalized"] = level
    if "titles" in avatar:
        titles = avatar["titles"]
        if (not isinstance(titles, list) or len(titles) > MAX_TITLES
                or not all(isinstance(t, str) and t.strip() and len(t) <= MAX_TITLE_CHARS for t in titles)):
            raise AvatarError(f"avatar.titles must be a list of at most {MAX_TITLES} non-empty strings "
                              f"of at most {MAX_TITLE_CHARS} characters")
        checked["titles"] = list(titles)
    if "exclusive_items_count" in avatar:
        count = avatar["exclusive_items_count"]
        if isinstance(count, bool) or not isinstance(count, int) or count < 0:
            raise AvatarError("avatar.exclusive_items_count must be a non-negative integer")
        checked["exclusive_items_count"] = count
    return checked


def check_packet(packet: Any) -> None:
    """Refuse a packet that nexus/character-conversion.schema.json would reject."""
    if not isinstance(packet, dict):
        raise AvatarError("the conversion did not produce an object")
    problems: list[str] = []
    if packet.get("schema") != PACKET_SCHEMA_ID:
        problems.append("schema")
    avatar_id = packet.get("avatar_id")
    if not isinstance(avatar_id, str) or not AVATAR_ID_RE.match(avatar_id):
        problems.append("avatar_id")
    name = packet.get("display_name")
    if not isinstance(name, str) or not 1 <= len(name) <= DISPLAY_NAME_MAX:
        problems.append("display_name")
    height = packet.get("height_m")
    low, high = HEIGHT_RANGE
    if isinstance(height, bool) or not isinstance(height, (int, float)) or not low <= height <= high:
        problems.append("height_m")
    level = packet.get("combat_level_normalized")
    low, high = COMBAT_LEVEL_RANGE
    if isinstance(level, bool) or not isinstance(level, int) or not low <= level <= high:
        problems.append("combat_level_normalized")
    for field in ("skills", "suspended_skills"):
        skills = packet.get(field, {})
        if not isinstance(skills, dict) or any(
                isinstance(v, bool) or not isinstance(v, int) or not 0 <= v <= 1000
                for v in skills.values()):
            problems.append(field)
    if not isinstance(packet.get("titles"), list):
        problems.append("titles")
    vaulted = packet.get("vaulted_origin_assets")
    if not (isinstance(vaulted, dict) and isinstance(vaulted.get("currency_vaulted"), bool)
            and isinstance(vaulted.get("exclusive_items_count"), int)
            and not isinstance(vaulted.get("exclusive_items_count"), bool)
            and vaulted["exclusive_items_count"] >= 0):
        problems.append("vaulted_origin_assets")
    if not isinstance(packet.get("integrity_hash"), str) or not INTEGRITY_RE.match(packet["integrity_hash"]):
        problems.append("integrity_hash")
    if problems:
        raise AvatarError("the conversion produced a packet outside nexus/character-conversion.schema.json: "
                          + ", ".join(problems))


def check_target(target: Any) -> str:
    """The target profile name, or AvatarError naming the valid ones."""
    profiles = sorted(world_profiles())
    if not isinstance(target, str) or target not in profiles:
        raise AvatarError(f"unknown target_profile {bounded_repr(target)}; valid profiles: " + ", ".join(profiles))
    return target


def convert_checked(avatar: Any, target: Any) -> dict:
    """`convert_avatar` for an avatar from outside: the avatar and the target are checked first, the packet after."""
    checked = check_avatar(avatar)
    profile = check_target(target)
    packet = convert_avatar(checked, profile)
    check_packet(packet)
    return packet
