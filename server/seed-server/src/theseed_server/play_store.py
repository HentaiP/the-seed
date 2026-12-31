"""What the play API keeps below `<data>/play/` (RFC-0004 §3), and the optional rate limits (§2.8).

    players.json         player id -> Discord user id, display name, membership, character (the id table), and what was
                         begun of them and is not done (`unfinished`); where a player
                         is and has been is the shared world's (world/players/)
    sessions.json        SHA-256 of each session value -> player, created, last used (never the value itself)
    turns/<player>.json  that player's turn records (action, narration once, state once, the commit mark of a turn
                         that reached its commit), kept for the retention period and bounded (`TURN_RECORDS_KEPT`
                         records, `TURN_FILE_BYTES`; the oldest finished ones go first)
    support/<player>.json  that player's messages to support, kept for the support retention period, bounded alike
    announcements.json   world events (without who caused them) and operator notices, in one numbered log (bounded)
    quota.json           the daily counts of the rate limits, when they are on (they survive a restart), and what was
                         counted whose outcome is not settled yet (`Daily`)
    blocks.json          whom a player does not want to see in a 3D scene, by player id (`play.presence`; made with the first)
    usage/<day>.jsonl    what the model calls of each turn and each message to support used: counts, the hour and the
                         zone, no id and no text (`play_usage`)
    state.json           what an operator set that outlives a restart (the pause)
    admin/inbox, admin/done  operator commands (`seed-server play admin`) and their answers
    quarantine/          a player's record that could not be read at start, set aside (the server starts without it)
    generation.json      a number that goes up at every start, stop and deletion, as the one beside `play.erasure_log`
                         does: a lower one here is a backup put back (`PlayService._judge_generation`)
    restore.json         there while a start with --after-restore has not done all of its work (and when the backup began)
    server.lock          held by the one server process that serves this data directory
    world/               the shared world's save (RFC-0003: world.json, players/, memory/)

Each file is written whole through `SaveRoot.write_atomic` (a crash leaves the old file or the new one) and read back
strictly (one JSON object, no repeated key). The server is a single process (RFC-0004 §2.5; `server.lock` holds it to
one): these are its records, held in memory and written through.

The key the CSRF tokens are derived from lives in `<data>/secrets/play_key`, published and read back as privately as
the bearer token (`theseed_server.token`).
"""

from __future__ import annotations

import collections
import errno
import json
import math
import re
import secrets
import threading
import time

from theseed.core.numeric import finite_number
from theseed.core.text import json_nesting_exceeds
from theseed.fs import NotPrivate, PackRoot, SaveRoot, kind_beneath
from theseed.fs.saves import TEMP_PREFIX

PLAY_DIR = "play"
KEY_FILE = "secrets/play_key"
KEY_RE = re.compile(r"\A[A-Za-z0-9_-]{43,256}\Z")
MAX_FILE_BYTES = 32 * 1024 * 1024           # the server-wide records (players, sessions, announcements, quota)
PLAYER_FILE_BYTES = 4 * 1024 * 1024         # what one player's record may be read as: more is set aside at start
FILE_ID_RE = re.compile(r"\Ap_[0-9a-f]{20}\Z")
QUARANTINE = "quarantine"
RESTORE = "restore.json"
RESTORED = "restored.json"                  # the last restore that was done whole (`PlayService._restore_wanted`)
CONFLICTS = "conflicts.json"                # the support files a start is setting aside together (`PlayService._read_messages`)
GENERATION = "generation.json"
BLOCKS_FILE = "blocks.json"
BLOCKS_KEPT = 500                           # players one player may block
#: what an atomic write that stopped leaves (`SaveRoot.write_atomic`), and where the play API writes
TEMP_NAME_RE = re.compile(r"\A" + re.escape(TEMP_PREFIX) + r"[0-9a-f]{12}\.tmp\Z")
TEMP_PLACES = ("", "turns", "support", QUARANTINE)
READ_TRIES = 3                              # how often a start looks at a file the system cannot read, and
READ_PAUSE = 0.2                            # the seconds between two tries
#: a copy set aside below `quarantine/`: `<player>.json.<stamp>.<hex>[.<kind>].bad` (a copy set aside before the kind
#: was written has none)
SET_ASIDE_KIND_RE = re.compile(r"\A(turns|support)\Z")
SET_ASIDE_RE = re.compile(r"\A(?P<player>[^.]+)\.json\.(?P<stamp>[0-9]{1,15})\.[0-9a-f]+(?:\.(?P<kind>turns|support))?\.bad\Z")


class StoreError(ValueError):
    """A play record cannot be read (the message names the file, never what it holds)."""


def patiently(look):
    """What `look` gives, tried READ_TRIES times while the system fails (OSError: a permission, a failing disk, a
    descriptor short for a moment); the last OSError is raised."""
    for left in reversed(range(READ_TRIES)):
        try:
            return look()
        except OSError:
            if not left:
                raise
            time.sleep(READ_PAUSE)


def system_word(failure: OSError) -> str:
    """What the system said, for an operator: never the path the error may carry."""
    return f"{failure.strerror or type(failure).__name__}, {READ_TRIES} tries"


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


def _finite(text):
    value = float(text)
    if not math.isfinite(value):
        raise ValueError("not a finite number")
    return value


def _not_json(name):
    raise ValueError(f"{name} is not JSON")


def load_key(data: SaveRoot) -> bytes:
    """The play API's secret key (for CSRF tokens): made once and published exclusively, then read back privately."""
    for _ in range(2):
        try:
            raw = data.read_private(KEY_FILE, limit=512)
        except FileNotFoundError:
            key = secrets.token_urlsafe(32)
            try:
                data.publish(KEY_FILE, key.encode("ascii"))
            except FileExistsError:
                continue
            return key.encode("ascii")
        except PermissionError as failure:
            where = "the data directory" if isinstance(failure, NotPrivate) and failure.where == "" else \
                f"<data>/{KEY_FILE}"
            raise StoreError(f"{where} is not private to the server's user: remove <data>/{KEY_FILE} (a new key is "
                             "made without revoking existing sessions) after making the data directory the server's "
                             "alone") from None
        break
    else:
        raise StoreError(f"<data>/{KEY_FILE} could not be published or read: start again")
    try:
        text = raw.decode("ascii")
    except UnicodeDecodeError:
        text = ""
    if not KEY_RE.match(text):
        raise StoreError(f"<data>/{KEY_FILE} holds no usable key: remove it and a new one is made")
    return raw


class Files:
    """JSON files below `<data>/play/`."""

    def __init__(self, root: SaveRoot):
        self.root = root

    def there(self, rel: str) -> str | None:
        """What is at `rel` ("file", "dir", ...), None when there is nothing. An OSError when it cannot be looked at:
        that is not "nothing" (`SaveRoot.kind` says None for both)."""
        try:
            return kind_beneath(self.root, rel)
        except FileNotFoundError:                 # a directory on the way is not there
            return None

    def read(self, rel: str, default, *, limit: int = MAX_FILE_BYTES):
        """The record at `rel`, `default` when there is none. StoreError for a damaged one, and for one the system
        cannot look at or read (`patiently`): it is never taken for none, for it would then be written over."""
        try:
            return patiently(lambda: default if self.there(rel) is None else self.read_there(rel, limit=limit))
        except OSError as failure:
            raise StoreError(f"<data>/{PLAY_DIR}/{rel} could not be read ({system_word(failure)}): it was not "
                             "changed; make it readable and start again") from None

    def read_there(self, rel: str, *, limit: int = MAX_FILE_BYTES) -> dict:
        """The record of a file that is there. StoreError when what it holds is no record (larger than `limit`, not
        one JSON object); the OSError itself when it could not be read, which says nothing of what it holds."""
        try:
            data = self.root.read_bytes(rel, limit=limit)
            text = data.decode("utf-8")
            if json_nesting_exceeds(text):
                raise ValueError("too deep")
            # Quarantine is read for ownership only. An overflow must not hide the message ids.
            number = float if rel.startswith(QUARANTINE + "/") else _finite
            value = json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json, parse_float=number)
        except OSError as failure:
            if failure.errno != errno.EFBIG:          # (EFBIG is `read_bytes`' word for larger than `limit`)
                raise
            raise StoreError(f"<data>/{PLAY_DIR}/{rel} is too large to be the play API's record") from None
        except (UnicodeDecodeError, ValueError, RecursionError):
            raise StoreError(f"<data>/{PLAY_DIR}/{rel} cannot be read as the play API's record") from None
        if not isinstance(value, dict):
            raise StoreError(f"<data>/{PLAY_DIR}/{rel} is not one JSON object")
        return value

    def write(self, rel: str, value: dict) -> None:
        self.root.write_atomic(rel, encode(value))

    def write_bytes(self, rel: str, payload: bytes) -> None:
        self.root.write_atomic(rel, payload)

    def set_aside(self, rel: str, stamp: float) -> None:
        """Move a record that cannot be read out of the way, below `quarantine/` (kept for an operator to look at,
        never read again, until its retention period ends: `PlayService.sweep_retention`):
        `<name>.<stamp>.<hex>.<kind>.bad`, `kind` the directory it came from (`turns`, `support`)."""
        import os
        kind, _, name = rel.rpartition("/")
        suffix = f".{kind}" if SET_ASIDE_KIND_RE.match(kind) else ""
        target = f"{name}.{int(stamp)}.{secrets.token_hex(4)}{suffix}.bad"
        with self.root.sub(kind) as source, self.root.sub(QUARANTINE, create=True) as destination:
            if source.fd is None:                # no dir_fd on Windows
                os.replace(source.path / name, destination.path / target)
            else:
                os.replace(name, target, src_dir_fd=source.fd, dst_dir_fd=destination.fd)

    def finish_conflicts(self) -> None:
        """Even after a restart with no more files to move, persist both sides before dropping the note."""
        import os
        if self.root.fd is not None:
            for place in (QUARANTINE, "support"):
                if self.there(place) is not None:
                    with self.root.sub(place) as directory:
                        os.fsync(directory.fd)
            os.fsync(self.root.fd)               # quarantine itself may be new
        self.remove(CONFLICTS)

    def remove(self, rel: str) -> None:
        self.root.remove(rel)

    def sweep_temps(self) -> None:
        """(no write of the records under way: the service lock is held, and `erasure_lock`, for the generation's) Remove every file a write that stopped left among
        the records (TEMP_NAME_RE, in TEMP_PLACES alone): it may hold a player's whole record, their words with it.
        OSError when one could not be removed or looked for; the others are gone."""
        failed = None
        for place in TEMP_PLACES:
            try:
                entries = PackRoot.listdir(self.root, place or ".") if not place or self.there(place) else ()
            except OSError as failure:
                failed = failure
                continue
            for entry in entries:
                if entry.kind == "file" and TEMP_NAME_RE.match(entry.name):
                    try:
                        self.root.remove(f"{place}/{entry.name}" if place else entry.name)
                    except OSError as failure:
                        failed = failure
        if failed is not None:
            raise failed

    def names(self, rel: str) -> list[str]:
        """The players with a file in the directory `rel`; none when it is not there. One that cannot be looked at is
        an OSError, never an empty list (`SaveRoot.listdir` tells the two apart no more than `kind` does)."""
        out = []
        try:
            entries = PackRoot.listdir(self.root, rel)
        except FileNotFoundError:
            return out
        for entry in entries:
            if entry.kind == "file" and entry.name.endswith(".json") and FILE_ID_RE.match(entry.name[:-5]):
                out.append(entry.name[:-5])
        return out


# --------------------------------------------------------------------------- rate limits (RFC-0004 §2.8)


def encode(value: dict) -> bytes:
    """A record as it is written: compact JSON, one line."""
    return (json.dumps(value, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")


class Blocks:
    """Whom players do not want to see in a 3D scene, and are not seen by: BLOCKS_FILE, player id -> player ids, and when it was
    written. It is of the account: a new character does not end it, and what somebody blocked goes with a reset or a deletion
    of theirs (`forget`; that others blocked them is the others' and stays). Kept whether players are shown now or not, and no
    file is made before the first.

    A server of before this record knows nothing of it, and may have reset or deleted somebody meanwhile. So when it is read,
    whatever is of somebody `erased(player id, when it was written)` says that of, goes. With `load` False (nobody is shown to
    anybody) it is read by the first `forget` and not before: a damaged one then keeps no server from starting, and still no
    deletion is reported done over it.

    `lock` is held over the write: the hub's thread, an operator's command and the stop all come here. Nothing is taken while
    holding it."""

    def __init__(self, files: Files, *, erased, now, load: bool = True):
        self.files, self.erased, self.now, self.lock = files, erased, now, threading.Lock()
        self.held: dict[str, frozenset[str]] = {}
        self.written, self.unsaved, self.loaded, self.over = 0.0, False, False, False
        if load:
            self._load()

    def _load(self) -> None:
        record = self.files.read(BLOCKS_FILE, {"blocks": {}, "at": 0})
        held, at = record.get("blocks"), record.get("at")
        if not isinstance(held, dict) or not finite_number(at) or not all(
                FILE_ID_RE.match(pid) and isinstance(whom, list) and all(isinstance(x, str) and FILE_ID_RE.match(x) for x in whom)
                for pid, whom in held.items()):
            raise StoreError(f"<data>/{PLAY_DIR}/{BLOCKS_FILE} is not the play API's record")
        self.held = {pid: frozenset(whom) for pid, whom in held.items() if not self.erased(pid, at)}
        self.written, self.unsaved, self.loaded = at, len(self.held) < len(held), True

    def of(self, pid: str) -> frozenset[str]:
        return self.held.get(pid, frozenset())

    def add(self, pid: str, other: str) -> bool:
        """Whether it holds now; `save` writes it. Nobody has more than BLOCKS_KEPT: one more is not taken."""
        with self.lock:
            mine = self.of(pid)
            if other in mine:
                return True
            if self.over or len(mine) >= BLOCKS_KEPT:
                return False
            self.held[pid], self.unsaved = mine | {other}, True
            return True

    def clear(self, pid: str) -> None:
        with self.lock:
            if self.held.pop(pid, None) is not None:
                self.unsaved = True

    def save(self) -> None:
        with self.lock:
            if self.unsaved and not self.over:
                self._write()

    def settle(self) -> bool:
        """The stop: False while a write is under way (ask again); else what is not on the disk is written, and nothing after it,
        whoever is still running. Raises what the write raises: it was tried."""
        if not self.lock.acquire(blocking=False):
            return False
        try:
            if self.unsaved and not self.over:
                self.over = True
                self._write()
            self.over = True
            return True
        finally:
            self.lock.release()

    def look(self) -> None:
        """Raises unless the record can be read (or is read already), so that nothing is begun that would stop at it."""
        with self.lock:
            if not self.loaded:
                self._load()

    def forget(self, pid: str) -> None:
        """Whom they blocked goes, and is off the disk when this returns; raises what the write raises, with nothing changed."""
        with self.lock:
            if not self.loaded:
                self._load()
            gone = self.held.pop(pid, None)
            if gone is None and not self.unsaved:
                return                            # (one taken back a moment ago may be on the disk still: written then)
            try:
                self._write()
            except BaseException:
                if gone is not None:
                    self.held[pid] = gone
                raise

    def _write(self) -> None:
        at = max(self.written, self.now())
        self.files.write(BLOCKS_FILE, {"blocks": {pid: sorted(whom) for pid, whom in self.held.items()}, "at": at})
        self.written, self.unsaved = at, False


class Window:
    """A sliding window of `limit` events per `seconds`, in memory (a restart empties it)."""

    def __init__(self, limit: int, seconds: float):
        self.limit, self.seconds = limit, seconds
        self.events: dict[str, collections.deque] = {}

    def _trim(self, key: str, now: float) -> collections.deque:
        q = self.events.setdefault(key, collections.deque())
        while q and q[0] <= now - self.seconds:
            q.popleft()
        return q

    def retry_after(self, key: str, now: float) -> int | None:
        """Seconds until one more is allowed (whole, rounded up), or None when one is allowed now."""
        q = self._trim(key, now)
        if len(q) < self.limit:
            return None
        return max(1, math.ceil((q[0] if q else now) + self.seconds - now))      # (a limit of 0: never one)

    def take(self, key: str, now: float) -> float:
        self._trim(key, now).append(now)
        return now

    def give_back(self, key: str, stamp: float) -> None:
        q = self.events.get(key)
        if q is not None:
            try:
                q.remove(stamp)
            except ValueError:
                pass

    def remaining(self, key: str, now: float) -> int:
        return max(0, self.limit - len(self._trim(key, now)))

    def reset(self, key: str, now: float) -> int:
        q = self._trim(key, now)
        return max(0, math.ceil(q[0] + self.seconds - now)) if q else 0

    def prune(self, now: float) -> None:
        """Forget every key whose window is empty (so the keys never grow past who acted in the last window)."""
        for key in list(self.events):
            q = self._trim(key, now)
            if not q:
                del self.events[key]


class Daily:
    """Per-player counts of one day, the day starting at 00:00 in a time zone; kept in `quota.json` (a restart keeps
    them). Beside the counts it keeps `open`: what was counted and is not settled yet, by the id of the turn or message
    that took it ([player, kind, day]). An id is written with the count, before the record that holds the turn or the
    message, and leaves with the giving back, or with the next write once its record says the outcome (`settle`). So when
    either of the two later writes is missing, the next start finds the id and the record tells it what to do
    (`PlayService._judge_quota`); a count is never worked out anew from the records, which a deletion takes away. A file
    of before the list was kept has none."""

    KINDS = ("turns", "support")

    def __init__(self, files: Files, timezone: str):
        self.files = files
        self.tz = None
        if timezone != "UTC":
            from zoneinfo import ZoneInfo
            self.tz = ZoneInfo(timezone)
        def day(value):
            import datetime
            try:
                return datetime.date.fromisoformat(value).isoformat() == value
            except (TypeError, ValueError):
                return False

        data = files.read("quota.json", {"counts": {}})
        counts, held = data.get("counts"), data.get("open", {})
        if not isinstance(counts, dict) or not all(
                isinstance(player, str) and isinstance(entry, dict) and day(entry.get("day"))
                and all(k == "day" or type(v) is int and v >= 0 for k, v in entry.items())
                for player, entry in counts.items()) or not isinstance(held, dict) or not all(
                isinstance(one, list) and len(one) == 3 and all(isinstance(v, str) for v in one) and one[1] in self.KINDS and day(one[2])
                for one in held.values()):
            # edited by hand or damaged: one line and no start (`StoreError`), never a traceback at a turn
            raise StoreError(f"<data>/{PLAY_DIR}/quota.json is not the play API's record")
        self.counts: dict[str, dict] = counts
        self.open: dict[str, list[str]] = held
        self.keeps_open = "open" in data or not counts      # (a file of before the list was kept says nothing of what is open)
        self.unsaved = False                      # what is held here is not what the file says

    def day(self, now: float) -> str:
        import datetime
        moment = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        if self.tz is not None:
            moment = moment.astimezone(self.tz)
        return moment.strftime("%Y-%m-%d")

    def seconds_to_reset(self, now: float) -> int:
        import datetime
        moment = datetime.datetime.fromtimestamp(now, datetime.timezone.utc)
        if self.tz is not None:
            moment = moment.astimezone(self.tz)
        midnight = (moment + datetime.timedelta(days=1)).replace(hour=0, minute=0, second=0, microsecond=0)
        return max(1, math.ceil(midnight.timestamp() - now))

    def count(self, player: str, kind: str, now: float) -> int:
        return self.count_on(player, kind, self.day(now))

    def count_on(self, player: str, kind: str, day: str) -> int:
        entry = self.counts.get(player)
        if not isinstance(entry, dict):
            return 0
        if entry.get("day") != day:
            return entry.get(f"turn_refunds:{day}", 0) if kind == "turn_refunds" else 0
        value = entry.get(kind)
        return value if isinstance(value, int) else 0

    def save(self) -> None:
        """Write what is held here, when the file says something else."""
        if self.unsaved:
            self.files.write("quota.json", {"counts": self.counts, "open": self.open})
            self.unsaved = False

    def take(self, player: str, kind: str, now: float, ident: str) -> str:
        """Count one more today for `ident` and write it; when it cannot be written nothing was taken."""
        day = self.day(now)
        before, unsaved = self.counts.get(player), self.unsaved
        entry = dict(before) if isinstance(before, dict) else None
        if entry is None or entry.get("day") != day:
            entry = {"day": day}
            # Support can start a new day while a turn still needs its original refund cap.
            if before is not None:
                for owner, what, charged in self.open.values():
                    if owner == player and what == "turns":
                        entry[f"turn_refunds:{charged}"] = self.count_on(player, "turn_refunds", charged)
        entry[kind] = entry.get(kind, 0) + 1
        self.counts[player], self.open[ident], self.unsaved = entry, [player, kind, day], True
        try:
            self.save()
        except BaseException:
            del self.open[ident]
            self.unsaved = unsaved
            if before is None:
                del self.counts[player]
            else:
                self.counts[player] = before
            raise
        return day

    def undo(self, player: str, kind: str, day: str, ident: str, *, refund: bool = False) -> None:
        """What `ident` took is given back (nothing on another day), here alone until the next write; once: an `ident` that
        is not open any more took nothing that is still to be given back."""
        if self.keeps_open and ident not in self.open:
            return                                # settled already: given back before a stop, or its outcome recorded
        entry = self.counts.get(player)
        if isinstance(entry, dict) and entry.get("day") == day and entry.get(kind, 0) > 0:
            entry[kind] -= 1
            if refund:                            # an accepted turn, not a failed submission or a free fight
                entry["turn_refunds"] = entry.get("turn_refunds", 0) + 1
            self.unsaved = True
        self.settle(ident)

    def settle(self, ident: str) -> None:
        """The outcome of `ident` is recorded: what it took stays taken, or was given back. Here alone until the next
        write: its record says the same to a start that comes before it."""
        held = self.open.pop(ident, None)
        if held is not None:
            player, kind, day = held
            if kind == "turns":
                self.counts.get(player, {}).pop(f"turn_refunds:{day}", None)
            self.unsaved = True

    def close(self, player: str, kinds=KINDS) -> None:
        """Before the player's records of `kinds` are deleted: nothing of them is to be judged by a record any more, and
        the file says so. Raises what the write raises: the records then stay."""
        for ident in [i for i, (whose, kind, _) in self.open.items() if whose == player and kind in kinds]:
            self.settle(ident)
        self.save()


def rfc3339(stamp: float | None) -> str | None:
    if stamp is None:
        return None
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(stamp))


def parse_rfc3339(text) -> float:
    """The seconds since the epoch of a time `rfc3339` wrote (`YYYY-MM-DDTHH:MM:SSZ`); ValueError for anything else."""
    import calendar
    if not isinstance(text, str):
        raise ValueError("not a time")
    stamp = float(calendar.timegm(time.strptime(text, "%Y-%m-%dT%H:%M:%SZ")))
    if rfc3339(stamp) != text:
        raise ValueError("not a server time")
    return stamp
