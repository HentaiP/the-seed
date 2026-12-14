"""Identifier rules of the Seed formats."""

from __future__ import annotations

import re

NAME = r"[A-Za-z][A-Za-z0-9_\-]{0,63}"
NAME_RE = re.compile(NAME)
FLAG_SET_RE = re.compile(r"(?<![A-Za-z0-9_.])world_flag\.(" + NAME + r")\s*=\s*true\b")
