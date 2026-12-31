#!/usr/bin/env python3
"""
The Seed — Generic Zero-Dependency World-Pack & Core Engine Validator (MIT)

Validates:
1. Core architecture, governance, kernel, nexus, systems, and 10 starter templates exist.
2. JSON schemas and builder registry parse cleanly, and every Architect Passport SVG exists.
3. Templates declare mandatory manifest keys.
4. IP Firewall: ensures core engine specs and templates remain 100% trademark-free.
"""

from __future__ import annotations

import json
import re
import sys
import xml.etree.ElementTree as ET
from pathlib import Path

if __package__:
    from .generate_nexus_card import card_path
else:
    from generate_nexus_card import card_path

ROOT = Path(__file__).resolve().parent.parent

REQUIRED_FILES = [
    # Root & Governance
    "README.md",
    "README.en.md",
    "README.ja.md",
    "ARCHITECTURE.md",
    "ROADMAP.md",
    "GOVERNANCE.md",
    "CONTRIBUTING.md",
    "AI_COLLABORATION.md",
    "ARCHITECTS_OF_THE_SEED.md",
    "ECOSYSTEM.md",
    "LICENSE",
    "rfcs/0000-template.md",
    "docs/REWARDS.md",
    "docs/builders.json",
    # Kernel & Nexus
    "kernel/KERNEL_SPEC.md",
    "kernel/sensory-bus.schema.yaml",
    "kernel/combat-physics.schema.yaml",
    "kernel/world-pack.schema.yaml",
    "nexus/NEXUS_PROTOCOL.md",
    "nexus/character-conversion.schema.json",
    # Universal Systems (9 specs)
    "systems/CORE_MECHANICS_SPEC.md",
    "systems/progression-curve.yaml",
    "systems/kernel/README.md",
    "systems/combat/README.md",
    "systems/skills/README.md",
    "systems/items/README.md",
    "systems/bosses/README.md",
    "systems/characters/README.md",
    "systems/guilds/README.md",
    # 10 Starter Templates
    "templates/world-pack.yaml",
    "templates/zone-README.md",
    "templates/environment.yaml",
    "templates/boss.md",
    "templates/skill.yaml",
    "templates/item.md",
    "templates/quest.md",
    "templates/npc-persona.md",
    "templates/guild.md",
    "templates/audio.md",
]

# Strictly clean core paths that must never contain external third-party trademarks (the SDK, the server, the tests and
# the agent skill included)
IP_CLEAN_DIRS = ("kernel", "nexus", "systems", "engine", "templates", "rfcs", "sdk", "tests", "server")
IP_CLEAN_FILES = (
    "ARCHITECTURE.md",
    "ROADMAP.md",
    "GOVERNANCE.md",
    "CONTRIBUTING.md",
    "AI_COLLABORATION.md",
)
FORBIDDEN_PATTERNS = [
    re.compile(r"\bsword art online\b", re.IGNORECASE),
    re.compile(r"\baincrad\b", re.IGNORECASE),
    re.compile(r"\bkirito\b", re.IGNORECASE),
    re.compile(r"\basuna\b", re.IGNORECASE),
    re.compile(r"\bkayaba\b", re.IGNORECASE),
    re.compile(r"\bnervegear\b", re.IGNORECASE),
    re.compile(r"\balfheim\b", re.IGNORECASE),
]


def check_ip_firewall(errors: list[str]) -> None:
    targets: list[Path] = []
    for d in IP_CLEAN_DIRS:
        folder = ROOT / d
        if folder.exists():
            targets.extend(p for p in folder.rglob("*") if p.is_file())
    for f in IP_CLEAN_FILES:
        path = ROOT / f
        if path.exists():
            targets.append(path)

    for path in targets:
        try:
            content = path.read_text(encoding="utf-8")
        except UnicodeDecodeError:
            continue
        rel = path.relative_to(ROOT).as_posix()
        for pattern in FORBIDDEN_PATTERNS:
            match = pattern.search(content)
            if match:
                errors.append(
                    f"IP Firewall violation in {rel}: found forbidden trademark term '{match.group(0)}'"
                )


def main() -> int:
    errors: list[str] = []

    for rel in REQUIRED_FILES:
        if not (ROOT / rel).exists():
            errors.append(f"Missing required Seed core file: {rel}")

    schema_json = ROOT / "nexus/character-conversion.schema.json"
    if schema_json.exists():
        try:
            data = json.loads(schema_json.read_text(encoding="utf-8"))
            if "properties" not in data or "integrity_hash" not in data["properties"]:
                errors.append("nexus/character-conversion.schema.json missing integrity_hash property")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in character-conversion.schema.json: {exc}")

    builders_json = ROOT / "docs/builders.json"
    if builders_json.exists():
        try:
            builders = json.loads(builders_json.read_text(encoding="utf-8"))
            for entry in builders.get("architects", []):
                try:
                    path = card_path(ROOT / "docs/cards", entry.get("handle"))
                    ET.fromstring(path.read_text(encoding="utf-8"))
                except FileNotFoundError:
                    errors.append(f"Missing generated SVG card: docs/cards/{path.name}")
                except (ValueError, OSError, ET.ParseError) as exc:
                    errors.append(f"Invalid card for {entry.get('handle')!a}: {exc}")
        except json.JSONDecodeError as exc:
            errors.append(f"Invalid JSON in docs/builders.json: {exc}")

    wp_template = ROOT / "templates/world-pack.yaml"
    if wp_template.exists():
        text = wp_template.read_text(encoding="utf-8")
        for key in ("schema:", "world_id:", "topology:", "ruleset:", "nexus_compatibility:"):
            if key not in text:
                errors.append(f"templates/world-pack.yaml missing key: {key}")

    check_ip_firewall(errors)

    if errors:
        print("Seed validation FAILED:")
        for e in errors:
            print(f"  - {e}")
        return 1

    print(
        f"The Seed core validation PASSED! ({len(REQUIRED_FILES)} core files verified, IP firewall CLEAN)"
    )
    return 0


if __name__ == "__main__":
    sys.exit(main())
