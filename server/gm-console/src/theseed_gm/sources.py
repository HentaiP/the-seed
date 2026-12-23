"""What the console reads outside `<data>`: the server's log, its health, the backup's time, the read-only records.

None of it is trusted to be anything but text, and none of it is written.
"""

from __future__ import annotations

import datetime
import hashlib
import http.client
import json
import os
import re
import stat
import threading
import time
import urllib.parse

from theseed.core.text import display_text, safe_line
from theseed.fs import PackRoot

from .settings import Settings, Source

LOG_FILES = 3
LOG_NAME_RE = re.compile(r"\.log(?:\.1)?\Z")     # (`x.log.1` is what a rotation just made of `x.log`)
LOG_TAIL = 1024 * 1024
ERRORS_SHOWN = 30
ENTRY_BYTES = 256 * 1024
ENTRIES_SHOWN = 200
JSONL_TAIL = 512 * 1024
LINE_CHARS = 400

#: `docker logs --timestamps` puts the time before each line of the server's
LINE_RE = re.compile(r"\A(?:(?P<at>[0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})(?:\.[0-9]+)?Z\s+)?"
                     r"seed-server: (?P<said>.*)\Z")
ACCESS_RE = re.compile(r"\A(?P<address>\S+) (?P<rest>(?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|-) \S+ (?P<status>[0-9]{3})"
                       r"(?: r_[0-9a-f]+)?)\Z")
FAILED_RE = re.compile(r"\A(?P<address>\S+) (?P<rest>(?:GET|HEAD|POST|PUT|PATCH|DELETE|OPTIONS|-) \S+ failed: .*|"
                       r"the connection failed: .*)\Z")
TROUBLE_RE = re.compile(r"cannot|could not|failed|failure|stopped at|stopped part way|damaged|unreadable|set_aside|"
                        r"unchecked|not checked|interrupted|left before this start|was voided: (?:internal|model_unavailable)")


def one_line(text) -> str:
    """Prose as one line: what cannot be seen is written out (`display_text`), and so are line breaks; the ideographic
    space stays a space (`safe_line`, for names and ids, writes that out too)."""
    return display_text(text).replace("\n", "\\n").replace("\t", " ")


def tail(path, limit: int) -> tuple[bytes, bool]:
    """(the last `limit` bytes of a regular file, whether there was more before them). Never waits on a pipe, and never
    follows a link, whichever name it has: one put in the place of a log could show a player's records."""
    if stat.S_ISLNK(os.lstat(path).st_mode):      # (where the open below cannot refuse one itself)
        raise OSError("a link")
    fd = os.open(path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
                 | getattr(os, "O_BINARY", 0) | getattr(os, "O_CLOEXEC", 0))
    with os.fdopen(fd, "rb") as f:
        info = os.fstat(f.fileno())
        if not stat.S_ISREG(info.st_mode) or info.st_nlink != 1:
            raise OSError("not a regular file of one name")
        start = max(0, info.st_size - limit)
        f.seek(start)
        return f.read(limit), start > 0


def is_directory(path) -> bool:
    """Whether a configured place is a directory itself. FileNotFoundError when it is not there; a link is an OSError."""
    mode = os.lstat(path).st_mode
    if stat.S_ISLNK(mode):
        raise OSError("a link")
    return stat.S_ISDIR(mode)


def _stamp(text: str) -> float:
    return datetime.datetime.strptime(text + "+0000", "%Y-%m-%dT%H:%M:%S%z").timestamp()


def read_log(path) -> dict:
    """What the server's log says of late: its last start and its newest troubles. A client's address is left out. Only the
    end of the newest files is read: `since` is the first time in it, and nothing is said of before. Files may overlap
    (snapshots of `docker logs`): a line that carries its time is taken once, wherever it stands again, and all go by it."""
    if path is None:
        return {"state": "off"}
    try:
        if is_directory(path):
            files = [e for e in os.scandir(path) if LOG_NAME_RE.search(e.name) and e.is_file(follow_symlinks=False)]
            files = [e.path for e in sorted(files, key=lambda e: e.stat(follow_symlinks=False).st_mtime)[-LOG_FILES:]]
        else:
            files = [path]
        if not files:
            return {"state": "missing"}
        lines, seen, newest = [], set(), max(os.lstat(f).st_mtime for f in files)
        for one in files:
            raw, cut = tail(one, LOG_TAIL)
            before = 0.0                          # a line without a time stands with the one before it
            for line in raw.decode("utf-8", "replace").splitlines()[1 if cut else 0:]:
                found = LINE_RE.match(line.strip())
                if not found:
                    continue
                try:
                    at = _stamp(found["at"]) if found["at"] else None
                except ValueError:
                    at = None
                if at is not None:
                    if line in seen:
                        continue
                    seen.add(line)
                    before = at
                lines.append((before, at, found["said"]))
        lines.sort(key=lambda one: one[0])
    except FileNotFoundError:
        return {"state": "missing"}
    except OSError:
        return {"state": "unreadable"}
    troubles, started = [], None
    for _, at, said in lines:
        if said.startswith("serving the play API"):
            started = at
        access = ACCESS_RE.match(said)
        if access:
            if access["status"] not in ("500", "504"):
                continue
            said = access["rest"]
        elif not TROUBLE_RE.search(said):
            continue
        failed = FAILED_RE.match(said)
        if failed:
            said = failed["rest"]
        troubles.append({"at": at, "text": safe_line(said)[:LINE_CHARS]})
    return {"state": "ok", "started": started, "newest": newest,
            "since": next((at for _, at, _ in lines if at is not None), None), "troubles": troubles[-ERRORS_SHOWN:][::-1]}


class Health:
    """The server's own `/health`, asked on this host at most every `ttl` seconds: an answer older than ten seconds has
    the server audit its world pack anew, and it may take five to say so (`theseed_server.settings`)."""

    def __init__(self, url: str, *, ttl: float = 20.0, timeout: float = 8.0):
        parts = urllib.parse.urlsplit(url)
        self.host, self.port = parts.hostname, parts.port or 80
        self.ttl, self.timeout = ttl, timeout
        self.lock = threading.Lock()
        self.kept: tuple[float, str] | None = None

    def look(self, *, fresh: bool = False, timeout: float | None = None) -> str:
        """`ok`, `fail` (it answers, and its world pack does not pass its audit), `slow` (it is there and does not answer
        in time), `down` (nothing is there) or `odd` (something answers, not as the server does). `fresh`: asked now,
        whatever was said before; with a shorter `timeout` of its own, `slow` is not kept as the answer."""
        with self.lock:
            if not fresh and self.kept is not None and time.monotonic() - self.kept[0] < self.ttl:
                return self.kept[1]
            connection = http.client.HTTPConnection(self.host, self.port, timeout=timeout or self.timeout)
            there = False
            try:
                connection.connect()
                there = True
                connection.request("GET", "/health")
                answer = connection.getresponse()
                body = answer.read(64)
                word = {(200, b"ok\n"): "ok", (503, b"fail\n"): "fail"}.get((answer.status, body), "odd")
            except TimeoutError:
                word = "slow" if there else "down"
            except (OSError, http.client.HTTPException):
                word = "down"
            finally:
                connection.close()
            if word != "slow" or timeout is None:
                self.kept = (time.monotonic(), word)
            return word


def read_version(path) -> str | None:
    if path is None:
        return None
    try:
        raw, _ = tail(path, 4096)
    except OSError:
        return None
    text = raw.decode("utf-8", "replace").strip()
    return safe_line(text.splitlines()[0])[:120] if text else None


def read_backup(settings: Settings, now: float) -> dict:
    """When the last backup was made. A file named is one the backup touches when it succeeded; of a directory only the
    newest file's time is known, which is not the same (`estimate`)."""
    path = settings.backup
    if path is None:
        return {"state": "off"}
    try:
        if is_directory(path):
            times = [e.stat(follow_symlinks=False).st_mtime for e in os.scandir(path)
                     if e.is_file(follow_symlinks=False) and not e.name.startswith(".")]
            if not times:
                return {"state": "missing"}
            at, estimate = max(times), True
        else:
            at, estimate = os.lstat(path).st_mtime, False
    except FileNotFoundError:
        return {"state": "missing"}
    except OSError:
        return {"state": "unreadable"}
    return {"state": "ok", "at": at, "estimate": estimate, "late": now - at > settings.backup_max_age_hours * 3600}


# --------------------------------------------------------------------------- the read-only records


def _entry_id(name: str) -> str:
    return hashlib.sha256(name.encode("utf-8", "surrogatepass")).hexdigest()[:20]


def _markdown_files(source: Source) -> list[tuple[str, float, int]]:
    """(name, time, size) of each Markdown file of the source, the newest first."""
    if is_directory(source.path):
        entries = [e for e in os.scandir(source.path)
                   if e.name.endswith(".md") and not e.name.startswith(".") and e.is_file(follow_symlinks=False)]
        found = [(e.name, e.stat(follow_symlinks=False).st_mtime, e.stat(follow_symlinks=False).st_size)
                 for e in entries]
    else:
        info = os.stat(source.path, follow_symlinks=False)
        found = [(source.path.name, info.st_mtime, info.st_size)]
    return sorted(found, key=lambda one: (one[1], one[0]), reverse=True)


def _line_time(entry: dict) -> float | None:
    for key in ("at", "time", "timestamp", "ts"):
        value = entry.get(key)
        if isinstance(value, (int, float)) and not isinstance(value, bool) and 0 < value < 1e11:
            return float(value)
        if isinstance(value, str):
            try:
                moment = datetime.datetime.fromisoformat(value)
            except ValueError:
                continue
            return (moment if moment.tzinfo else moment.replace(tzinfo=datetime.timezone.utc)).timestamp()
    return None


def list_source(source: Source) -> dict:
    """What a source holds: its files (Markdown), or its newest lines (JSON Lines), as plain text."""
    out = {"id": source.id, "title": source.title, "format": source.format, "state": "ok", "entries": [], "more": False}
    try:
        if source.format == "markdown":
            files = _markdown_files(source)
            out["more"] = len(files) > ENTRIES_SHOWN
            out["entries"] = [{"id": _entry_id(name), "title": one_line(name)[:200], "at": at, "size": size}
                              for name, at, size in files[:ENTRIES_SHOWN]]
            return out
        raw, cut = tail(source.path, JSONL_TAIL)
    except FileNotFoundError:
        return dict(out, state="missing")
    except OSError:
        return dict(out, state="unreadable")
    lines = [line for line in raw.split(b"\n")[1 if cut else 0:] if line.strip()]
    out["more"] = cut or len(lines) > ENTRIES_SHOWN
    for line in reversed(lines[-ENTRIES_SHOWN:]):
        text, at = line.decode("utf-8", "replace"), None
        try:
            entry = json.loads(text)
            if isinstance(entry, dict):
                at = _line_time(entry)
                text = "　".join(f"{key}: {value if isinstance(value, str) else json.dumps(value, ensure_ascii=False)}"
                                for key, value in entry.items())
        except (ValueError, RecursionError):
            pass                                  # shown as it is
        out["entries"].append({"at": at, "text": one_line(text)[:4000]})
    return out


def read_entry(source: Source, ident: str) -> dict | None:
    """One Markdown file of a source by the id the list gave it, as plain text; None when it is not there."""
    if source.format != "markdown":
        return None
    try:
        name, at, size = next(one for one in _markdown_files(source) if _entry_id(one[0]) == ident)
        with PackRoot.open(source.path if is_directory(source.path) else source.path.parent) as root:
            raw = root.read_bytes(name, limit=ENTRY_BYTES)
    except (StopIteration, FileNotFoundError):
        return None
    except OSError:
        return {"title": "", "state": "unreadable"}
    return {"title": one_line(name)[:200], "at": at, "size": size, "state": "ok",
            "text": display_text(raw.decode("utf-8", "replace"))}
