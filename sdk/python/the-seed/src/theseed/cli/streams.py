"""How the command line writes text: UTF-8, whatever code page the platform would pick.

A stream that Python opens on a file or a pipe takes the locale's encoding, which on Windows is the ANSI code page (cp1252,
cp950, ...): it cannot hold the CJK text, check marks and rules the commands print, and the first such print raises
UnicodeEncodeError, so `seed audit pack > report.txt` would end in a traceback. `utf8_output()` switches stdout and stderr
to UTF-8 at the start of a command, as Python 3.15 does by default. A console already takes Unicode and a stream that is
UTF-8 already is left alone, and so is an encoding the user chose with PYTHONIOENCODING.
"""

from __future__ import annotations

import codecs
import os
import sys


def _is_utf8(encoding: str | None) -> bool:
    try:
        return encoding is not None and codecs.lookup(encoding).name == "utf-8"
    except LookupError:
        return False


def utf8_output() -> list[str]:
    """Make sys.stdout and sys.stderr write UTF-8 when they would not; the names of the streams it changed."""
    if os.environ.get("PYTHONIOENCODING"):
        return []
    changed = []
    for name in ("stdout", "stderr"):
        stream = getattr(sys, name, None)
        if stream is None or not hasattr(stream, "reconfigure") or _is_utf8(getattr(stream, "encoding", None)):
            continue
        try:
            stream.reconfigure(encoding="utf-8")
        except (ValueError, OSError):           # detached, closed, or not a text wrapper after all
            continue
        changed.append(name)
    return changed
