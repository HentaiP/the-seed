"""The Seed SDK Seed Nexus: cross-world avatar conversion.

    packet = convert_checked(avatar, "winged_fantasy_realm")    # avatar and target checked, then converted, then the packet
    packet = convert_avatar(avatar, "winged_fantasy_realm")     # the conversion alone, for an avatar already checked

Skill proficiencies are mapped between world profiles (`WORLD_PROFILES`), incompatible skills are suspended (never
deleted), world-exclusive assets are vaulted, and every packet carries a deterministic SHA-256 integrity hash
(`compute_integrity_hash`). An avatar from outside is checked by `check_avatar` (nexus/character-conversion.schema.json:
the MCP tool and `seed nexus --convert` apply the same rules), a packet by `check_packet`; both raise `AvatarError`.
"""

from .convert import WORLD_PROFILES, compute_integrity_hash, convert_avatar, main, run_self_tests
from .rules import AvatarError, check_avatar, check_packet, check_target, convert_checked

__all__ = ["AvatarError", "WORLD_PROFILES", "check_avatar", "check_packet", "check_target", "compute_integrity_hash",
           "convert_avatar", "convert_checked", "main", "run_self_tests"]
