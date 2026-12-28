"""Identifier rules of the Seed formats."""

from __future__ import annotations

import re

NAME = r"[A-Za-z][A-Za-z0-9_\-]{0,63}"
NAME_RE = re.compile(NAME)
FLAG_SET_RE = re.compile(r"(?<![A-Za-z0-9_.])world_flag\.(" + NAME + r")\s*=\s*true\b")

ZONES_DIR = "zones"              # memory/zones/<zone_id>/<npc_id>/: the memory a zone owns (VENDOR)
WINDOWS_DEVICE_STEMS = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)}
                                 | {f"LPT{i}" for i in range(1, 10)})
