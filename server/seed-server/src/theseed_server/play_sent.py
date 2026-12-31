"""The `client_turn_id`s a player used, for a day, once the record of the turn is gone: so that none is played twice.

A turn sent again under its id is answered by its record (RFC-0004 §2.5). A record goes for room, or because the player asked for it, and in a
world where a turn changes what somebody has, or what became of a fight, the same id must not be a new turn then. What is kept is as little
as says so: of each id a part of its SHA-256, under the hour the turn was made. No word of the player, no name, nothing of what happened.

    {"495038": "k3Jv…k3Jv…", …}        hour since 1970 -> the marks of that hour, MARK_CHARS each, one after another

Plain functions on that mapping, which nothing here changes: whoever keeps it (the player's turn file) puts the new one in its place, in the
write that drops the record.
"""

from __future__ import annotations

import base64
import hashlib
import re

#: how long an id may be sent again (the hour it was made in is kept to its end, so up to an hour more)
SECONDS = 86400
#: characters of a mark: 96 bits of the hash
MARK_CHARS = 16
#: the most marks of one player. None is dropped for another: at so many no new turn is taken until the oldest hour is past. All of them are
#: KEPT * MARK_CHARS bytes and a few more, 320 KB: less than what a turn file has beside its largest record
KEPT = 20_000
_MARKS = re.compile(rf"(?:[A-Za-z0-9_-]{{{MARK_CHARS}}})+")
_HOUR = re.compile(r"[1-9][0-9]{0,9}")


def mark(client_id: str) -> str:
    return base64.urlsafe_b64encode(hashlib.sha256(client_id.encode()).digest())[:MARK_CHARS].decode()


def is_one(value) -> bool:
    """Whether `value` may be such a mapping (of a file)."""
    return isinstance(value, dict) and all(isinstance(hour, str) and _HOUR.fullmatch(hour) and isinstance(marks, str) and _MARKS.fullmatch(marks)
                                           for hour, marks in value.items())


def _ends(hour: str) -> int:
    return (int(hour) + 1) * 3600 + SECONDS


def current(sent: dict, now: float) -> dict:
    """What of it may still be sent again."""
    return {hour: marks for hour, marks in sent.items() if _ends(hour) > now}


def with_turns(sent: dict, turns, now: float) -> dict:
    """`sent` as it is now, with `turns` ((client id, when it was made) of each)."""
    out = current(sent, now)
    for client_id, made in sorted(turns, key=lambda turn: turn[1]):
        hour, one = str(int(made // 3600)), mark(client_id)
        there = out.get(hour, "")
        if _ends(hour) > now and not (one in there and one in _split(there)):
            out[hour] = there + one
    return dict(sorted(out.items(), key=lambda some: int(some[0])))


def _split(marks: str) -> list[str]:
    return [marks[i:i + MARK_CHARS] for i in range(0, len(marks), MARK_CHARS)]


def holds(sent: dict, client_id: str, now: float) -> bool:
    wanted = mark(client_id)
    return any(wanted in marks and wanted in _split(marks) for marks in current(sent, now).values())


def wait(sent: dict, now: float) -> int | None:
    """Seconds until there is room for one more, or None when there is."""
    now_there = current(sent, now)
    if sum(map(len, now_there.values())) < KEPT * MARK_CHARS:
        return None
    return max(1, int(min(map(_ends, now_there)) - now) + 1)
