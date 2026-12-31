#!/usr/bin/env python3
"""
The Seed — Seed Nexus Architect Passport SVG Generator (Zero-Dependency)

Reads docs/builders.json and generates luxury neural-optical SVG passport cards
under docs/cards/<handle>.svg.

License: MIT
"""

from __future__ import annotations

import html
import json
import re
import stat
import xml.etree.ElementTree as ET
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
BUILDERS_FILE = ROOT / "docs" / "builders.json"
CARDS_DIR = ROOT / "docs" / "cards"

TIER_STYLES = {
    "GENESIS": {
        "label": "GENESIS SEED ARCHITECT",
        "accent": "#F5C451",
        "secondary": "#2EE6A6",
        "bg_start": "#08141A",
        "bg_end": "#10232C",
        "badge_bg": "#241D0B",
        "seal": "GEN-000",
    },
    "KERNEL_MASTER": {
        "label": "KERNEL GRAND ARCHITECT",
        "accent": "#2EE6A6",
        "secondary": "#3FE0FF",
        "bg_start": "#07151C",
        "bg_end": "#0E2430",
        "badge_bg": "#0A2422",
        "seal": "KRN-01",
    },
    "WORLD_FOUNDER": {
        "label": "WORLD-PACK FOUNDER",
        "accent": "#FFA94D",
        "secondary": "#FFE082",
        "bg_start": "#16110B",
        "bg_end": "#241B12",
        "badge_bg": "#2B1E0C",
        "seal": "WLD-01",
    },
    "SEED_BUILDER": {
        "label": "SEED CORE BUILDER",
        "accent": "#58D6B5",
        "secondary": "#8FA9B8",
        "bg_start": "#0B1318",
        "bg_end": "#152129",
        "badge_bg": "#112227",
        "seal": "BLD-01",
    },
}


def card_path(directory: Path, handle: str) -> Path:
    if not (
        isinstance(handle, str)
        and 1 <= len(handle) <= 39
        and re.fullmatch(r"[A-Za-z0-9](?:-?[A-Za-z0-9])*", handle)
    ):
        raise ValueError(f"Invalid architect handle: {handle!a}")
    if re.fullmatch(r"CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9]", handle.upper()):
        raise ValueError(f"Reserved card filename: {handle}")

    target = directory / f"{handle}.svg"
    for path in (directory.parent, directory, target):
        try:
            info = path.lstat()
        except FileNotFoundError:
            break
        if getattr(info, "st_file_attributes", 0) & stat.FILE_ATTRIBUTE_REPARSE_POINT:
            raise ValueError(f"Linked card path: {path}")
        if path == target:
            if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
                raise ValueError(f"Unsafe card file: {path}")
        elif not stat.S_ISDIR(info.st_mode):
            raise ValueError(f"Unsafe card directory: {path}")
    return target


def render_card(entry: dict) -> str:
    handle = html.escape(str(entry["handle"]))
    display_name = html.escape(str(entry.get("display_name", handle)))
    tier_key = str(entry.get("tier", "SEED_BUILDER")).upper()
    style = TIER_STYLES.get(tier_key, TIER_STYLES["SEED_BUILDER"])

    role = html.escape(str(entry.get("role", "Open-Source World Builder")))
    since = html.escape(str(entry.get("since", "2026")))
    worlds = int(entry.get("worlds_planted", 0))
    prs = int(entry.get("merged_prs", 1))
    specialties = [html.escape(str(s)) for s in entry.get("specialties", [])[:4]]

    chips_svg = []
    x_cursor = 40
    for chip in specialties:
        chip_w = max(78, len(chip) * 7 + 24)
        if x_cursor + chip_w > 540:
            break
        chips_svg.append(
            f'<g transform="translate({x_cursor}, 182)">'
            f'<rect width="{chip_w}" height="26" rx="6" fill="rgba(255,255,255,0.05)" '
            f'stroke="{style["secondary"]}" stroke-opacity="0.38" stroke-width="1"/>'
            f'<text x="{chip_w // 2}" y="17" text-anchor="middle" fill="#D9EEF2" '
            f'font-family="Segoe UI, Inter, Arial, sans-serif" font-size="11.5" font-weight="600">{chip}</text>'
            f"</g>"
        )
        x_cursor += chip_w + 10

    chips_block = "\n  ".join(chips_svg)

    return f'''<svg xmlns="http://www.w3.org/2000/svg" width="720" height="250" viewBox="0 0 720 250" role="img" aria-label="The Seed Nexus Passport for @{handle}">
  <defs>
    <linearGradient id="bgGrad" x1="0%" y1="0%" x2="100%" y2="100%">
      <stop offset="0%" stop-color="{style['bg_start']}"/>
      <stop offset="100%" stop-color="{style['bg_end']}"/>
    </linearGradient>
    <linearGradient id="borderGrad" x1="0%" y1="0%" x2="100%" y2="0%">
      <stop offset="0%" stop-color="{style['accent']}"/>
      <stop offset="50%" stop-color="{style['secondary']}"/>
      <stop offset="100%" stop-color="{style['accent']}"/>
    </linearGradient>
    <radialGradient id="orbGlow" cx="50%" cy="50%" r="50%">
      <stop offset="0%" stop-color="{style['secondary']}" stop-opacity="0.32"/>
      <stop offset="100%" stop-color="{style['secondary']}" stop-opacity="0"/>
    </radialGradient>
    <pattern id="hexGrid" width="28" height="28" patternUnits="userSpaceOnUse">
      <path d="M28 0 L0 0 0 28" fill="none" stroke="rgba(255,255,255,0.035)" stroke-width="1"/>
    </pattern>
  </defs>

  <!-- Base Frame with Chamfered Optical Cut -->
  <path d="M18 4 H702 L716 18 V232 L702 246 H18 L4 232 V18 Z" fill="url(#bgGrad)" stroke="url(#borderGrad)" stroke-width="1.8"/>
  <path d="M18 4 H702 L716 18 V232 L702 246 H18 L4 232 V18 Z" fill="url(#hexGrid)"/>
  <circle cx="605" cy="116" r="108" fill="url(#orbGlow)"/>

  <!-- Top Telemetry Bar -->
  <rect x="40" y="24" width="10" height="10" transform="rotate(45 45 29)" fill="{style['secondary']}"/>
  <text x="62" y="33" fill="{style['secondary']}" font-family="Consolas, Menlo, monospace" font-size="11.5" letter-spacing="2.2" font-weight="700">THE SEED // NEXUS ARCHITECT PASSPORT</text>
  <rect x="478" y="18" width="202" height="24" rx="4" fill="{style['badge_bg']}" stroke="{style['accent']}" stroke-opacity="0.7" stroke-width="1"/>
  <text x="579" y="34" text-anchor="middle" fill="{style['accent']}" font-family="Consolas, Menlo, monospace" font-size="10.5" letter-spacing="1.2" font-weight="700">{style['label']}</text>

  <!-- Divider -->
  <line x1="40" y1="54" x2="680" y2="54" stroke="rgba(255,255,255,0.12)" stroke-width="1"/>

  <!-- Identity Block -->
  <text x="40" y="96" fill="#F5FBFC" font-family="Segoe UI, Inter, Arial, sans-serif" font-size="30" font-weight="800" letter-spacing="0.4">@{display_name}</text>
  <text x="40" y="122" fill="#9AC2CC" font-family="Segoe UI, Inter, Arial, sans-serif" font-size="14.5" font-weight="500">{role}</text>

  <!-- Stats Strip -->
  <g transform="translate(40, 140)">
    <text x="0" y="14" fill="#6F94A0" font-family="Consolas, Menlo, monospace" font-size="10.5" letter-spacing="1">WORLDS PLANTED</text>
    <text x="0" y="31" fill="{style['accent']}" font-family="Consolas, Menlo, monospace" font-size="16" font-weight="700">{worlds:02d}</text>

    <text x="148" y="14" fill="#6F94A0" font-family="Consolas, Menlo, monospace" font-size="10.5" letter-spacing="1">CORE MERGES</text>
    <text x="148" y="31" fill="{style['secondary']}" font-family="Consolas, Menlo, monospace" font-size="16" font-weight="700">{prs:02d}</text>

    <text x="278" y="14" fill="#6F94A0" font-family="Consolas, Menlo, monospace" font-size="10.5" letter-spacing="1">ACTIVE SINCE</text>
    <text x="278" y="31" fill="#E3F2F5" font-family="Consolas, Menlo, monospace" font-size="16" font-weight="700">{since}</text>
  </g>

  <!-- Specialty Chips -->
  {chips_block}

  <!-- Right Emblem: Sacred Geometric Seed Core -->
  <g transform="translate(608, 132)">
    <circle cx="0" cy="0" r="56" fill="none" stroke="{style['accent']}" stroke-opacity="0.28" stroke-width="1.2" stroke-dasharray="6 4"/>
    <circle cx="0" cy="0" r="44" fill="none" stroke="{style['secondary']}" stroke-opacity="0.55" stroke-width="1.4"/>
    <polygon points="0,-34 29,-17 29,17 0,34 -29,17 -29,-17" fill="rgba(46,230,166,0.08)" stroke="{style['accent']}" stroke-width="1.5"/>
    <polygon points="0,-20 17,0 0,20 -17,0" fill="{style['secondary']}" fill-opacity="0.22" stroke="{style['secondary']}" stroke-width="1.4"/>
    <circle cx="0" cy="0" r="5.5" fill="{style['accent']}"/>
    <text x="0" y="74" text-anchor="middle" fill="#8AB2BD" font-family="Consolas, Menlo, monospace" font-size="10" letter-spacing="1.8">ID // {style['seal']}</text>
  </g>

  <!-- Bottom Protocol Signature -->
  <text x="40" y="232" fill="#5D808C" font-family="Consolas, Menlo, monospace" font-size="10" letter-spacing="1.2">SEED NEXUS PROTOCOL v1.0  •  OPEN-SOURCE VIRTUAL WORLD KERNEL (MIT)</text>
</svg>
'''


def main() -> int:
    if not BUILDERS_FILE.exists():
        raise FileNotFoundError(f"Missing builders registry: {BUILDERS_FILE}")

    data = json.loads(BUILDERS_FILE.read_text(encoding="utf-8"))
    architects = data.get("architects", [])

    generated = 0
    for entry in architects:
        out_path = card_path(CARDS_DIR, entry.get("handle"))
        svg = render_card(entry)
        try:
            ET.fromstring(svg)
        except (ET.ParseError, UnicodeError) as exc:
            raise ValueError(f"Invalid XML for {out_path.name}: {exc}") from exc
        CARDS_DIR.mkdir(exist_ok=True)
        out_path.write_text(svg, encoding="utf-8")
        generated += 1

    print(f"[OK] Generated {generated} Seed Nexus Passport SVG card(s) in {CARDS_DIR}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
