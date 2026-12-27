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
#: what `problems` says; the page has words for each (`UNCONFINED` of strings.js). `unknown`: a system where it cannot be told
SAID = ("data_writable", "secrets_readable", "secrets_missing", "secrets_unknown", "unknown")


def _opens(path: Path) -> bool:
    """Whether a file that is there can be opened for writing. Not made when it is not there, not changed when it is."""
    try:
        fd = os.open(path, os.O_WRONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0))
    except OSError:
        return False
    os.close(fd)
    return True


def _secrets(path: Path) -> str | None:
    """What is wrong with the directory of the secrets: None only when the system keeps it from this process. One that is not
    there is kept from nobody: the server makes it when it starts, beside a console that runs by then."""
    try:
        with os.scandir(path) as entries:
            next(entries, None)
    except PermissionError:                       # (its names are not told; one that is known may be opened all the same)
        return "secrets_readable" if os.access(path, os.X_OK) else None
    except FileNotFoundError:
        return "secrets_missing"
    except OSError:
        return "secrets_unknown"
    return "secrets_readable"


def problems(data: Path) -> list[str]:
    """What this process can do and should not, or what keeps that from being told, of `SAID`."""
    if os.name != "posix":
        return ["unknown"]
    out = []
    if any(os.access(data / place, os.W_OK) for place in PLACES) or any(_opens(data / PLAY_DIR / name) for name in KNOWN):
        out.append("data_writable")
    hidden = _secrets(data / SECRETS)
    return out if hidden is None else [*out, hidden]
