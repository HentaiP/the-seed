"""
The Seed Nexus — the legacy v1 converter (`the-seed/nexus-avatar/v1`)

Kept as it was for the commands and tools that print v1 packets (`scripts/nexus_convert.py --test` and `--demo`,
`seed nexus --convert`, the MCP `nexus_convert` tool); a v1 packet is unsigned and its `integrity_hash` is a digest that
anyone can recompute, so it proves nothing about where it came from. New exchanges use v2 (`theseed.nexus.exchange`).

v1 is frozen: what it prints for any avatar and any of its three targets is what main printed, byte for byte
(sdk/python/tests/test_nexus_v1_main.py runs main's converter beside this one). So its table, `WORLD_PROFILES`, is
written here as main wrote it, not built from the conversion profiles: a v2 profile suspends a whole category (every magic
domain), where v1 suspends only the skills its table names and keeps every other one under its own name at 0.80. The v2
profiles of the same three worlds (`seed/profiles/<id>.yaml`, `legacy_v1: true`) are the v2 view of them; a test holds
their names and mapped skills equal to this table. The converter reads no file, so a damaged or missing profile never
stops it (nor the MCP server, whose `nexus_convert` options are this table's keys).

`main()` is the `nexus_convert.py` command (`--test`, `--demo`); `seed nexus` runs the same.
"""

from __future__ import annotations

import argparse
import hashlib
import json
from typing import Any

WORLD_PROFILES: dict[str, dict[str, Any]] = {
    "floating_tower_melee": {
        "display_name": "Zero-Magic Floating Steel Tower",
        "magic_enabled": False,
        "skill_map": {
            "one_handed_sword": ("one_handed_sword", 1.0),
            "parry_deflection": ("parry_deflection", 1.0),
            "blacksmithing": ("blacksmithing", 1.0),
            "tracking_scouting": ("tracking_scouting", 1.0),
            "elemental_magic": (None, 0.0),  # Suspended in zero-magic worlds!
        },
    },
    "winged_fantasy_realm": {
        "display_name": "Winged High-Fantasy Continent",
        "magic_enabled": True,
        "skill_map": {
            "one_handed_sword": ("melee_blade", 0.95),
            "parry_deflection": ("aerial_parry", 0.90),
            "blacksmithing": ("rune_forging", 0.90),
            "tracking_scouting": ("wind_navigation", 1.0),
            "elemental_magic": ("elemental_magic", 1.0),
        },
    },
    "ballistic_frontier": {
        "display_name": "Post-Apocalyptic Ballistic Frontier",
        "magic_enabled": False,
        "skill_map": {
            "one_handed_sword": ("photon_melee_blade", 0.85),
            "parry_deflection": ("bullet_line_evasion", 0.90),
            "blacksmithing": ("weapon_engineering", 0.85),
            "tracking_scouting": ("tactical_recon", 1.0),
            "elemental_magic": (None, 0.0),
        },
    },
}


def world_profiles() -> dict[str, dict[str, Any]]:
    """The v1 targets (`WORLD_PROFILES`)."""
    return WORLD_PROFILES


def compute_integrity_hash(packet: dict[str, Any]) -> str:
    payload = {k: v for k, v in packet.items() if k != "integrity_hash"}
    canonical = json.dumps(payload, sort_keys=True, ensure_ascii=False).encode("utf-8")
    return "sha256:" + hashlib.sha256(canonical).hexdigest()


def convert_avatar(source: dict[str, Any], target_profile_key: str) -> dict[str, Any]:
    if target_profile_key not in WORLD_PROFILES:
        raise ValueError(f"Unknown target world profile: {target_profile_key}")

    profile = WORLD_PROFILES[target_profile_key]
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

