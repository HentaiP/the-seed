"""Whether the limits the service manager was to put on this process are there.

The unit (`deploy/gm-console.service.example`) makes everything below `<data>` but two directories read only, and hides
`<data>/secrets`. A service manager that cannot do that may say nothing and start the program all the same (a systemd
*user* unit on a host whose kernel keeps user namespaces from ordinary users does exactly that), so the console looks for
itself when it starts. Nothing is changed by looking: a file is opened for writing and closed again without a byte, a
directory is asked about, and none is made.
"""

from __future__ import annotations

import os
from pathlib import Path

from theseed_server.play_admin import DONE, INBOX
from theseed_server.play_store import PLAY_DIR

#: what the console writes below `<data>`: a command, and the answer it took
WRITTEN = (INBOX, DONE)
SECRETS = "secrets"
#: files that are there in any `<data>` the server has served
KNOWN = ("players.json", "sessions.json", "state.json", "world/world.json", "announcements.json")
#: directories a stray write could land in
PLACES = ("", PLAY_DIR, f"{PLAY_DIR}/world", f"{PLAY_DIR}/world/players", f"{PLAY_DIR}/turns", f"{PLAY_DIR}/support",
          f"{PLAY_DIR}/usage", f"{PLAY_DIR}/admin", f"{PLAY_DIR}/admin/taken")


def _opens(path: Path) -> bool:
    """Whether a file that is there can be opened for writing. Not made when it is not there, not changed when it is."""
    try:
        fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return False
    os.close(fd)
    return True


def _lists(path: Path) -> bool:
    try:
        with os.scandir(path) as entries:
            next(entries, None)
        return True
    except OSError:
        return False


def problems(data: Path) -> list[str]:
    """What this process can do and should not: `data_writable`, `secrets_readable`; `unknown` on a system where that
    cannot be told."""
    if os.name != "posix":
        return ["unknown"]
    out = []
    if any(os.access(data / place, os.W_OK) for place in PLACES) or any(_opens(data / PLAY_DIR / name) for name in KNOWN):
        out.append("data_writable")
    if _lists(data / SECRETS):
        out.append("secrets_readable")
    return out
