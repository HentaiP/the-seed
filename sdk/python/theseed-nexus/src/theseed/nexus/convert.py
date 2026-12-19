"""
The Seed Nexus — the legacy v1 converter (`the-seed/nexus-avatar/v1`)

Kept as it was for the commands and tools that print v1 packets (`scripts/nexus_convert.py --test` and `--demo`,
`seed nexus --convert`, the MCP `nexus_convert` tool); a v1 packet is unsigned and its `integrity_hash` is a digest that
anyone can recompute, so it proves nothing about where it came from. New exchanges use v2 (`theseed.nexus.exchange`).

The v1 targets are no longer written here: `WORLD_PROFILES` is built from the conversion profiles marked
`legacy_v1: true` (`seed/profiles/*.yaml`, shipped with this package): every canonical domain a profile maps is
`(local skill, ratio)`, every one it suspends is `(None, 0.0)`, every other one keeps its name at the profile's
`default_ratio`, and a profile that suspends the magic category is not `magic_enabled`. It is built the first time it is
used (`world_profiles()`, or the module attribute `WORLD_PROFILES`), not when the package is imported: a damaged profile
then fails the v1 converter that needs it (ProfileError), not every import of `theseed.nexus`, the audit and the MCP
server included.

`main()` is the `nexus_convert.py` command (`--test`, `--demo`); `seed nexus` runs the same.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import threading
from typing import Any

from .profiles import list_profiles, load_domains, load_profile


def _legacy_profiles() -> dict[str, dict[str, Any]]:
    domains = load_domains()
    out: dict[str, dict[str, Any]] = {}
    for profile_id in list_profiles():
        profile = load_profile(profile_id, domains=domains)
        if not profile.legacy_v1:
            continue
        skill_map: dict[str, tuple[str | None, float]] = {}
        for domain in domains.domains:
            if profile.suspends(domain):
                skill_map[domain] = (None, 0.0)
            elif profile.local_for(domain) is not None:
                skill_map[domain] = profile.local_for(domain)
        out[profile_id] = {"display_name": profile.display_name,
                           "magic_enabled": "magic" not in profile.suspend_categories,
                           "skill_map": skill_map}
    return out


_built: dict[str, dict[str, Any]] | None = None
_building = threading.Lock()


def world_profiles() -> dict[str, dict[str, Any]]:
    """The v1 targets, built from the profiles on first use (ProfileError when they cannot be) and kept."""
    global _built
    with _building:
        if _built is None:
            _built = _legacy_profiles()
        return _built


def __getattr__(name: str) -> Any:
    if name == "WORLD_PROFILES":
        return world_profiles()
    raise AttributeError(f"module {__name__!r} has no attribute {name!r}")


def compute_integrity_hash(packet: dict[str, Any]) -> str:
    payload = {k: v for k, v in packet.items() if k != "integrity_hash"}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def convert_avatar(source: dict[str, Any], target_profile_key: str) -> dict[str, Any]:
    profiles = world_profiles()
    if target_profile_key not in profiles:
        raise ValueError(f"Unknown target world profile: {target_profile_key}")

    profile = profiles[target_profile_key]
    skill_map = profile["skill_map"]
    converted_skills: dict[str, int] = {}
    suspended_skills: dict[str, int] = dict(source.get("suspended_skills", {}))

    for skill, val in source.get("skills", {}).items():
        clamped = max(0, min(1000, int(val)))
        if skill in skill_map:
            dst_name, ratio = skill_map[skill]
            if dst_name is None or ratio <= 0:
                suspended_skills[skill] = clamped
            else:
                converted_skills[dst_name] = min(1000, int(round(clamped * ratio)))
        else:
            # Universal fallback: preserve 80% mastery for custom non-combat crafts
            converted_skills[skill] = min(1000, int(round(clamped * 0.80)))

    # If entering a magic-enabled world, wake up any previously suspended arcane skills
    if profile["magic_enabled"]:
        for sk in list(suspended_skills.keys()):
            if "magic" in sk:
                converted_skills[sk] = suspended_skills.pop(sk)

    packet: dict[str, Any] = {
        "schema": "the-seed/nexus-avatar/v1",
        "avatar_id": source["avatar_id"],
        "display_name": source["display_name"],
        "origin_world": source["origin_world"],
        "target_world": target_profile_key,
        "height_m": source.get("height_m", 1.72),
        "combat_level_normalized": source.get("combat_level_normalized", 1),
        "skills": converted_skills,
        "suspended_skills": suspended_skills,
        "titles": list(source.get("titles", [])),
        "vaulted_origin_assets": {
            "currency_vaulted": True,
            "exclusive_items_count": int(source.get("exclusive_items_count", 0)),
        },
    }
    packet["integrity_hash"] = compute_integrity_hash(packet)
    return packet


def run_self_tests() -> int:
    sample = {
        "avatar_id": "wanderer_001",
        "display_name": "Kuroha",
        "origin_world": "floating_tower_melee",
        "height_m": 1.74,
        "combat_level_normalized": 42,
        "skills": {
            "one_handed_sword": 920,
            "parry_deflection": 880,
            "blacksmithing": 450,
            "tracking_scouting": 760,
        },
        "titles": ["First-Floor Pioneer"],
        "exclusive_items_count": 7,
    }

    # 1. Tower -> Winged Fantasy
    fantasy = convert_avatar(sample, "winged_fantasy_realm")
    assert fantasy["skills"]["melee_blade"] == 874
    assert fantasy["vaulted_origin_assets"]["currency_vaulted"] is True
    assert fantasy["integrity_hash"] == compute_integrity_hash(fantasy)

    # 2. Tower -> Ballistic Frontier
    ballistic = convert_avatar(sample, "ballistic_frontier")
    assert ballistic["skills"]["photon_melee_blade"] == 782
    assert ballistic["skills"]["bullet_line_evasion"] == 792

    # 3. Magic world -> Zero-Magic Tower suspends magic cleanly without deleting
    mage = {
        "avatar_id": "sylph_07",
        "display_name": "Aeria",
        "origin_world": "winged_fantasy_realm",
        "skills": {"elemental_magic": 810, "tracking_scouting": 640},
        "exclusive_items_count": 3,
    }
    in_tower = convert_avatar(mage, "floating_tower_melee")
    assert "elemental_magic" not in in_tower["skills"]
    assert in_tower["suspended_skills"]["elemental_magic"] == 810
    back_home = convert_avatar(in_tower, "winged_fantasy_realm")
    assert back_home["skills"]["elemental_magic"] == 810

    print("The Seed Nexus converter self-tests PASSED (3/3 scenarios)!")
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="The Seed Nexus Cross-World Character Converter")
    parser.add_argument("--demo", action="store_true", help="Run a live cross-world conversion demo")
    parser.add_argument("--test", action="store_true", help="Run built-in unit self-tests")
    args = parser.parse_args(argv)

    if args.test:
        return run_self_tests()

    sample = {
        "avatar_id": "pioneer_001",
        "display_name": "Vanguard",
        "origin_world": "floating_tower_melee",
        "height_m": 1.74,
        "combat_level_normalized": 50,
        "skills": {
            "one_handed_sword": 940,
            "parry_deflection": 890,
            "blacksmithing": 520,
            "tracking_scouting": 810,
        },
        "titles": ["Tower Architect", "Last-Attack Striker"],
        "exclusive_items_count": 5,
    }
    for target in ("winged_fantasy_realm", "ballistic_frontier"):
        pkt = convert_avatar(sample, target)
        print(f"\n=== Seed Nexus Conversion -> {target} ===")
        print(json.dumps(pkt, ensure_ascii=False, indent=2))
    return 0

