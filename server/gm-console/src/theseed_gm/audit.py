"""Who did what, when and why: JSON Lines the console only ever appends to, in its own directory.

    audit-YYYY-MM.jsonl     one file a month (UTC); nothing here rotates or removes one
    console.lock            held by the one console process that writes them

A line holds the time, the login, the action, whom it was about (a player id), the reason given and what came of it. It
holds no character name and nothing a player wrote. A line is on the disk before what it records is done: when it cannot
be written, the console does not do it (`AuditError`). Each is also said to `echo` (the console's stderr, which a service manager
keeps in a journal of its own): whoever may write this directory may change the files, not that.
"""

from __future__ import annotations

import datetime
import errno
import itertools
import json
import math
import os
import re
import threading

from theseed.core.text import safe_line
from theseed.fs import PackRoot, SaveRoot

FILE_RE = re.compile(r"\Aaudit-[0-9]{4}-[0-9]{2}\.jsonl\Z")
LOCK = "console.lock"
BLOCK = 256 * 1024                  # also more than the longest line the console writes


def _finite(text: str) -> float | None:
    value = float(text)
    return value if math.isfinite(value) else None


def _backwards(f):
    """Read from the end, carrying at most one block of a split line. A longer line is one bad record."""
    end = f.seek(0, 2)
    rest = b""
    while end:
        size = min(end, BLOCK)
        end -= size
        f.seek(end)
        raw = f.read(size)
        if len(raw) != size:
            raise OSError("audit file shortened")
        parts = raw.split(b"\n")
        last = parts.pop()
        rest = last + rest if rest is not None and len(last) + len(rest) <= BLOCK else None
        if parts:
            yield rest
            rest = parts[0]
            yield from reversed(parts[1:])
    yield rest


class AuditError(OSError):
    """The audit log cannot be written: nothing that needs a record is done."""


class Audit:
    def __init__(self, path, now, echo=None):
        self.now, self.echo = now, echo or (lambda line: None)
        self.unsaid = 0                           # lines the journal did not get
        self.unsynced = True                      # a month's file may be there whose name is not on the disk: one made here,
                                                  # until a sync went through, or by a run that stopped before its own
        self.lock = threading.Lock()
        self.root = SaveRoot.open(path, create=True)
        try:
            self.root.hold_lock(LOCK, timeout=0.2)
        except BaseException:
            self.root.close()
            raise

    def close(self) -> None:
        self.root.close()

    def write(self, **entry) -> None:
        """Append one line and flush it to the disk; AuditError when that did not happen."""
        moment = datetime.datetime.fromtimestamp(self.now(), datetime.timezone.utc)
        line = {"at": moment.strftime("%Y-%m-%dT%H:%M:%SZ"), **{k: v for k, v in entry.items() if v is not None}}
        payload = (json.dumps(line, ensure_ascii=False, separators=(",", ":"), allow_nan=False) + "\n").encode("utf-8")
        name = f"audit-{moment:%Y-%m}.jsonl"
        said = safe_line(payload.decode("utf-8").rstrip("\n"))
        with self.lock:
            try:
                self.unsynced = self.unsynced or not self.root.exists(name)
                if self._torn(name):               # a stop in the middle of a line: the next one starts its own
                    payload = b"\n" + payload
                self.root.append(name, payload)
                if self.unsynced:
                    self._sync_directory()        # (else a power cut may leave the command and not the month's file)
                    self.unsynced = False
            except (OSError, ValueError) as failure:
                raise AuditError(f"the audit log cannot be written: {type(failure).__name__}") from None
        try:
            self.echo(f"audit {said}")
        except Exception:                         # noqa: BLE001 - the line is on the disk: its copy is not worth the action
            self.unsaid += 1

    def _sync_directory(self) -> None:
        if self.root.fd is None:                  # (Windows: a directory cannot be opened to be synced)
            return
        try:
            os.fsync(self.root.fd)
        except OSError as failure:
            if failure.errno not in (errno.EINVAL, errno.ENOTSUP):         # (a file system that syncs no directory)
                raise

    def _torn(self, name: str) -> bool:
        try:
            with self.root.opened_alone(name) as f:
                if f.seek(0, 2) == 0:
                    return False
                f.seek(-1, 2)
                return f.read(1) != b"\n"
        except FileNotFoundError:
            return False

    def _files(self) -> list[str]:
        """The months there are, the newest first."""
        return sorted((e.name for e in PackRoot.listdir(self.root) if e.kind == "file" and FILE_RE.match(e.name)),
                      reverse=True)

    def lines(self, months: int | None = None, *, skip: int = 0):
        """Every line, the newest first (None for one that cannot be read), of the newest `months` files."""
        for name in self._files()[skip:][:months]:
            with self.root.opened_alone(name) as f:
                for one in _backwards(f):
                    if one is None:
                        yield None
                        continue
                    if not one.strip():
                        continue
                    try:
                        entry = json.loads(one.decode("utf-8"), parse_float=_finite, parse_constant=_finite)
                        yield entry if isinstance(entry, dict) else None
                    except (UnicodeDecodeError, ValueError, RecursionError):
                        yield None

    def newest(self, count: int) -> list[dict | None]:
        return list(itertools.islice(self.lines(), count))
