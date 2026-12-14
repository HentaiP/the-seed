"""The Seed SDK Seed Nexus: cross-world avatar conversion.

    packet = convert_avatar(avatar, "winged_fantasy_realm")     # see WORLD_PROFILES for the target profiles

Skill proficiencies are mapped between world profiles, incompatible skills are suspended (never deleted), world-exclusive
assets are vaulted, and every packet carries a deterministic SHA-256 integrity hash (`compute_integrity_hash`).
"""

from .convert import WORLD_PROFILES, compute_integrity_hash, convert_avatar, main, run_self_tests

__all__ = ["WORLD_PROFILES", "compute_integrity_hash", "convert_avatar", "main", "run_self_tests"]
