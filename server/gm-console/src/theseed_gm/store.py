"""How the console reads `<data>/play/`: as a guest.

The server writes each record whole and swaps it in (`SaveRoot.write_atomic`), so a reader sees the old file or the new
one; the console opens each file, reads it and lets go. It takes none of the server's locks, not for a moment either (a
server that starts just then would be refused by it: `play_admin.server_running` is for the command line), and it never
writes here. A read that fails or gives half a record is tried again a few times; what still cannot be read is said to be
so (`Read.state`), never shown as empty.

What is kept between two reads (by the file's identity, size and time) is what the pages need: codes, times and counts.
What a player wrote or was told is read for one request and not kept (`turn_texts`).
"""

from __future__ import annotations

import errno
import math
import os
import threading
import time
from dataclasses import dataclass

from theseed.fs import PackRoot
from theseed_server.play_admin import SERVER, character_mark
from theseed_server.play_store import FILE_ID_RE, PLAY_DIR, PLAYER_FILE_BYTES, Files, StoreError
from theseed_server.play_text import told
from theseed_server.play_usage import FILE_RE, USAGE_DIR

TRIES = 4
PAUSE = 0.05
MAX_USAGE_BYTES = 32 * 1024 * 1024         # of one day: some 40,000 turns
OK, MISSING, DAMAGED, UNREADABLE = "ok", "missing", "damaged", "unreadable"
TERMINAL = ("committed", "voided")


@dataclass(frozen=True)
class Read:
    """What a look at one record gave: `state` (ok, missing, damaged, unreadable) and, when ok, `value`."""

    state: str
    value: object = None

    @property
    def ok(self) -> bool:
        return self.state == OK


def number(value) -> float | None:
    """A finite number, else None."""
    if isinstance(value, bool) or not isinstance(value, (int, float)):
        return None
    try:
        return float(value) if math.isfinite(value) else None
    except OverflowError:
        return None


def whole(value) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) else None


def strings(value) -> list[str]:
    if not isinstance(value, list) or not all(isinstance(v, str) for v in value):
        raise ValueError("not a list of strings")
    return list(value)


# --------------------------------------------------------------------------- what is kept of each record


def _players(data: dict) -> dict:
    players = data["players"]
    out = {}
    for pid, rec in players.items():
        if not FILE_ID_RE.match(pid) or not isinstance(rec["discord_id"], str):
            raise ValueError("not a player")
        character = rec.get("character")
        consent = rec.get("consent")
        out[pid] = {"discord_id": rec["discord_id"], "name": character["name"] if character is not None else None,
                    "mark": character_mark(pid, rec),
                    "member": rec.get("member") is True, "created_at": number(rec.get("created_at")),
                    "character_at": number((character or {}).get("created_at")),
                    "deleted_at": None if "delete" in (rec.get("unfinished") or {}) else number(rec.get("actions_deleted_at")),
                    "consent": (consent["collect"] is True, whole(consent["version"]), number(consent["at"]))
                    if isinstance(consent, dict) else None}
        if out[pid]["name"] is not None and not isinstance(out[pid]["name"], str):
            raise ValueError("not a name")
    return out


def _sessions(data: dict) -> dict:
    """player -> (sessions, when the last of them was used). Neither the hashes nor anything else of a session."""
    out: dict[str, tuple[int, float]] = {}
    for one in data["sessions"].values():
        used, pid = number(one["used"]), one["player_id"]
        if used is None or not isinstance(pid, str):
            raise ValueError("not a session")
        if one.get("revoked"):
            continue
        count, last = out.get(pid, (0, 0.0))
        out[pid] = (count + 1, max(last, used))
    return out


def _turns_of(data: dict, pid: str) -> list[dict]:
    """The records of a player's turn file, each of them theirs and of the shape the server keeps. One that is not spoils the
    file (the server sets such a one aside whole): a file put back under another player's name is nobody's to read."""
    if data.get("player_id", pid) != pid:
        raise ValueError("not their turn file")
    for rec in data["turns"]:
        if rec["player_id"] != pid or not all(isinstance(rec[k], str) for k in ("id", "zone", "action")) \
                or number(rec["created_at"]) is None or rec["status"] not in ("queued", "running", *TERMINAL) \
                or not isinstance(rec.get("narration"), (str, type(None))):
            raise ValueError("not a turn of theirs")
    return data["turns"]


def _turns(data: dict, pid: str) -> list[dict]:
    """Each turn of one player, without the action, the narration, the choices or the state."""
    out = []
    for rec in _turns_of(data, pid):
        reason = None
        if rec["status"] == "voided":             # a record of before the reasons were kept has the code alone
            error = rec.get("error")
            reason = rec.get("void_reason") or (error.get("code") if isinstance(error, dict) else None)
            reason = reason if isinstance(reason, str) else "unknown"
        out.append({"id": rec["id"], "seq": whole(rec.get("seq")), "zone": rec["zone"], "status": rec["status"],
                    "created": number(rec["created_at"]), "started": number(rec.get("started_at")),
                    "finished": number(rec.get("finished_at")), "reason": reason,
                    "unknown": rec.get("commit_unknown") is not None and rec["status"] == "running"})
    return out


def _layer(data: dict, pid: str) -> dict:
    if not isinstance(data["zone"], str) or data.get("player_id", pid) != pid:
        raise ValueError("not where they are")
    return {"zone": data["zone"], "turns": whole(data.get("turns")), "removing": data.get("removing") is True}


def _world(data: dict) -> dict:
    minute, seed = whole(data["minute"]), whole(data["seed"])
    if minute is None or minute < 0 or seed is None:
        raise ValueError("not a clock")
    pack = data.get("pack")
    return {"minute": minute, "seed": seed, "turn": whole(data.get("turn")), "version": whole(data.get("version")),
            "shared_flags": strings(data["shared_flags"]),
            "zones": {zid: strings(entry["world_flags"]) for zid, entry in data["zones"].items()},
            "pack": pack.get("files") if isinstance(pack, dict) else None,
            "living": data["living"] if isinstance(data.get("living"), dict) else {}}


def _server(data: dict) -> str:
    if not isinstance(data["server"], str) or not data["server"]:
        raise ValueError("not a name")
    return data["server"]


def _state(data: dict) -> dict:
    if not isinstance(data.get("paused", False), bool):
        raise ValueError("not a pause")
    return {"paused": data.get("paused", False)}


def _announcements(data: dict) -> list[dict]:
    out = []
    for item in data["items"][-100:]:
        at = number(item["at"])
        if at is None or not all(isinstance(item[k], str) for k in ("id", "kind", "text")):
            raise ValueError("not an announcement")
        out.append({"id": item["id"], "at": at, "kind": item["kind"], "text": item["text"]})
    return out


def _messages(data: dict, pid: str) -> dict:
    """How many messages a file holds, and whether it says that they are theirs: one of a server of before says nothing."""
    if not isinstance(data["messages"], list) or data.get("player_id", pid) != pid:
        raise ValueError("not their conversation")
    return {"count": len(data["messages"]), "theirs": "player_id" in data}


def _quota(data: dict) -> dict:
    """What each player used on the day it says. A count that is left out is none; one that is no number is what the server
    does not start with (`theseed_server.play_store.Daily`), and is not taken for none here either."""
    out = {}
    for pid, entry in data["counts"].items():
        used = {kind: entry.get(kind, 0) for kind in ("turns", "support")}
        if not isinstance(entry["day"], str) or any(whole(n) is None or n < 0 for n in used.values()):
            raise ValueError("not a count")
        out[pid] = {"day": entry["day"], **used}
    return out


class Store:
    """`<data>`, read only. Every read opens the directory anew, so one put back from a backup is seen."""

    def __init__(self, data, *, tries: int = TRIES, pause: float = PAUSE):
        self.path = data
        self.tries, self.pause = tries, pause
        self.lock = threading.Lock()              # of `kept` alone: nothing is read, nor waited for, while it is held
        self.kept: dict[str, tuple[tuple, Read]] = {}

    def _stamp(self, rel: str) -> tuple | None:
        try:
            info = os.stat(os.path.join(self.path, PLAY_DIR, *rel.split("/")), follow_symlinks=False)
        except OSError:
            return None
        return info.st_dev, info.st_ino, info.st_size, info.st_mtime_ns

    def _kept(self, rel: str, stamp: tuple) -> Read | None:
        with self.lock:
            kept = self.kept.get(rel)
        return kept[1] if kept is not None and kept[0] == stamp and stamp[0] is not None else None

    def _keep(self, rel: str, stamp: tuple, found: Read) -> Read:
        """`found`, kept when it is whole and the file is still the one it was read of: what was read of one that is gone, or was
        replaced meanwhile, is told this once."""
        same = found.ok and stamp[0] is not None and self._stamp(rel) == stamp[0]
        with self.lock:
            if same:
                self.kept[rel] = (stamp, found)
            else:
                self.kept.pop(rel, None)
        return found

    def _look(self, rel: str, take, limit: int | None) -> Read:
        """One record, `take` applied to it; tried again while it cannot be read or is no whole record."""
        found = Read(UNREADABLE)
        for left in reversed(range(self.tries)):
            try:
                with PackRoot.open(self.path) as data, data.sub(PLAY_DIR) as root:
                    files = Files(root)
                    value = files.read_there(rel, limit=limit) if limit else files.read_there(rel)
                return Read(OK, take(value))
            except FileNotFoundError:
                found = Read(MISSING)
            except OSError as failure:
                found = Read(MISSING if failure.errno == errno.ENOENT else UNREADABLE)
            except (StoreError, KeyError, TypeError, ValueError, AttributeError):
                found = Read(DAMAGED)
            if left and found.state != MISSING:
                time.sleep(self.pause)
            elif found.state == MISSING:
                break
        return found

    def read(self, rel: str, take, *, limit: int | None = None) -> Read:
        """`_look`, or what it gave the last time when the file is still the same one."""
        stamp = (self._stamp(rel), None)
        return self._kept(rel, stamp) or self._keep(rel, stamp, self._look(rel, take, limit))

    def usage_days(self) -> Read:
        """The days there is model usage of (`theseed_server.play_usage`), the oldest first."""
        for left in reversed(range(self.tries)):
            try:
                with PackRoot.open(self.path) as data, data.sub(PLAY_DIR) as root:
                    names = [FILE_RE.match(e.name) for e in PackRoot.listdir(root, USAGE_DIR) if e.kind == "file"]
                    return Read(OK, sorted(m.group(1) for m in names if m))
            except FileNotFoundError:
                return Read(MISSING)
            except OSError:
                if left:
                    time.sleep(self.pause)
        return Read(UNREADABLE)

    def usage(self, day: str, take, version) -> Read:
        """What `take` makes of the bytes of one day's usage; kept while the file and `version` (of what `take` goes by)
        are the same. The server appends to it: a last line without its end is not there yet."""
        rel = f"{USAGE_DIR}/{day}.jsonl"
        stamp = (self._stamp(rel), version)
        kept = self._kept(rel, stamp)
        if kept is not None:
            return kept
        try:
            with PackRoot.open(self.path) as data, data.sub(PLAY_DIR) as root:
                raw = root.read_bytes(rel, limit=MAX_USAGE_BYTES)
        except OSError as failure:
            return self._keep(rel, stamp, Read(MISSING if isinstance(failure, FileNotFoundError) else UNREADABLE))
        return self._keep(rel, stamp, Read(OK, take(raw)))

    def names(self, rel: str) -> Read:
        """The players with a file in the directory `rel`."""
        for left in reversed(range(self.tries)):
            try:
                with PackRoot.open(self.path) as data, data.sub(PLAY_DIR) as root:
                    return Read(OK, Files(root).names(rel))
            except FileNotFoundError:
                return Read(MISSING)
            except OSError:
                if left:
                    time.sleep(self.pause)
        return Read(UNREADABLE)

    # -- the records

    def players(self) -> Read:
        found = self.read("players.json", _players)
        if found.ok:                              # what was kept of a player who is there no more goes with them
            with self.lock:
                for rel in [rel for rel in self.kept if FILE_ID_RE.match(rel.rpartition("/")[2].removesuffix(".json"))
                            and rel.rpartition("/")[2].removesuffix(".json") not in found.value]:
                    del self.kept[rel]
        return found

    def sessions(self) -> Read:
        return self.read("sessions.json", _sessions)

    def state(self) -> Read:
        found = self.read("state.json", _state)          # the server writes it at the first pause
        return Read(OK, {"paused": False}) if found.state == MISSING and self.players().ok else found

    def server(self) -> Read:
        """The name of the start of the server that takes commands (`play_admin.SERVER`). It is gone after a stop; one a
        server that fell left there is of no use to anybody: no other start takes a command given for it."""
        return self.read(SERVER, _server)

    def announcements(self) -> Read:
        return self.read("announcements.json", _announcements)

    def quota(self) -> Read:
        return self.read("quota.json", _quota)

    def world(self) -> Read:
        return self.read("world/world.json", _world)

    def turns(self, pid: str) -> Read:
        return self._look(f"turns/{pid}.json", lambda data: _turns(data, pid), PLAYER_FILE_BYTES)

    def layer(self, pid: str) -> Read:
        return self.read(f"world/players/{pid}.json", lambda data: _layer(data, pid))

    def message_count(self, pid: str) -> Read:
        """How many messages to support a player's record holds (`_messages`); none of what they say."""
        return self.read(f"support/{pid}.json", lambda data: _messages(data, pid), limit=PLAYER_FILE_BYTES)

    def turn_texts(self, pid: str, count: int) -> Read:
        """The newest `count` turns of one player with what was written: for the one request that recorded why. A text
        that is no longer the one the turn was committed with is told to nobody, here as in the server (`play_text`)."""
        def take(data: dict) -> list[dict]:
            return [{"id": rec["id"], "created": number(rec["created_at"]), "zone": rec["zone"], "status": rec["status"],
                     "action": rec["action"], "narration": told(rec)[0] if isinstance(rec.get("narration"), str) else None}
                    for rec in _turns_of(data, pid)[-count:]]
        return self._look(f"turns/{pid}.json", take, PLAYER_FILE_BYTES)
