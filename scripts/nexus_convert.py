#!/usr/bin/env python3
"""
The Seed Nexus — Cross-World Character Conversion CLI (Zero Dependencies)

The converter is `theseed.nexus` (sdk/python/theseed-nexus). This file is its command, kept where it always was so that
`python scripts/nexus_convert.py --test` and `--demo` work from a checkout as they are, with nothing installed; once the
SDK is installed, `seed nexus` is the same command.
"""

from __future__ import annotations

import sys
from pathlib import Path

# The SDK packages live in sdk/python/*/src: they are put on the path so this file runs from a checkout as it is.
_SDK = Path(__file__).resolve().parents[1] / "sdk" / "python"
for _src in sorted(_SDK.glob("*/src"), reverse=True):
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.nexus.convert import WORLD_PROFILES, compute_integrity_hash, convert_avatar, main, run_self_tests  # noqa: E402,F401

if __name__ == "__main__":
    from theseed.cli.streams import utf8_output      # what it prints is UTF-8, whatever the code page
    utf8_output()
    sys.exit(main())
