"""Nexus files: deployment keys, trust lists, packets, world packs and the import ledger, all through `theseed.fs`.

- A key is written by `write_key(directory, key)` into a private directory (made 0700 when missing; an existing one
  must already be private, or nothing is written and the error says how to fix it) as `<key_id>.key`, mode 0600, created
  exclusively (an existing key is never overwritten); `read_key(path)` reads it only while the file and its directory
  are this user's alone (POSIX: no permission for group or others; Windows: an owner-only DACL, best effort), so a key
  others can read is refused rather than used. The directories above the key's are not looked at: one another user could
  write to lets that user swap the key's directory for another, but not for one of theirs (it would not be this user's).
- `read_packet(path)` and `read_trust(path)` read a file the user named (bounded, a regular file only; a link in the
  path is followed: the user named it); a packet is strict JSON (`canonical.parse_json`), a trust list YAML (the Seed
  loader: safe, no aliases, no repeated keys) or JSON. On POSIX a trust list that another user owns (root excepted) or
  that its group or others may write to is refused: whoever can write it decides which keys are trusted.
- `read_world(pack_dir)` parses the pack's world-pack.yaml as validation does (`theseed.pack.parse_manifest`, from the
  pinned pack root) and loads its conversion profile.
- `FileLedger(directory)` is a deployment's ledger: what it imported and the home snapshots it sealed,
  `nexus-imports.jsonl` (one JSON object per line, 0600) in a private directory, read, indexed and appended under an
  exclusive lock (`nexus-imports.lock`), so two imports (or an import and an export) at once cannot both take the same
  packet or the same snapshot. What `exchange.split_entries` no longer needs is dropped by rewriting the file atomically
  under the same lock; the records of snapshots and departures among it are first appended to `nexus-archive.jsonl`
  (0600, never read by Nexus: evidence for the operator), so the ledger grows with the avatars that ever left, not with
  their trips. A query (`transaction(create=False)`) never makes a ledger: a directory that is not there, or that
  holds no ledger file, is an error, and no lock file is left in it. A query of a ledger file that is there takes the
  lock, and makes the lock file when it is missing; reading never changes the ledger or its archive (a
  `release_avatar` that succeeds then records its release, as every write does). Every line is read as strictly as a
  packet (`canonical.parse_json`: no repeated key, UTF-8 only, bounded nesting, no NaN or Infinity, no control
  character but JSON's white space) and every record ends with a line feed: a last line without one is refused, never
  mended on the next append. The format starts with the first release of v2: a ledger holding a line that is not a
  record this version writes, exactly (`exchange.check_record`: every field of its kind there and of its type, no
  other, an `event` this version knows), is refused whole, the line named (`_ledger_records`). No write makes the
  ledger larger than it may be read (`MAX_LEDGER_BYTES`): one that would is refused before any file is changed
  (`FileLedger.room_for`, `FileLedger.record`).
"""

from __future__ import annotations

import contextlib
import errno
import json
import os
import re
import shlex
from datetime import datetime
from pathlib import Path
from typing import Iterator

import yaml

from theseed.core.limits import ValidationLimits
from theseed.core.text import safe_line
from theseed.fs import NotPrivate, PackRoot, SaveRoot, SharedWrite, read_named
from theseed.pack.loader import ValidationSession, parse_manifest
from theseed.pack.yaml_loader import load_yaml

from .canonical import MAX_PACKET_BYTES, CanonicalError, NotJSON, parse_json
from .exchange import (LedgerIndex, NexusError, World, _checked_for_writing, _split_checked, check_record,
                       world_from_manifest)
from .profiles import ProfileError
from .trust import DeploymentKey, NexusTrustError, TrustList, key_from_file_bytes, parse_trust_list

MAX_KEY_BYTES = 4096
MAX_TRUST_BYTES = 1_048_576
MAX_LEDGER_BYTES = 67_108_864
LEDGER_FILE = "nexus-imports.jsonl"
LEDGER_LOCK = "nexus-imports.lock"
ARCHIVE_FILE = "nexus-archive.jsonl"
# JSON's white space less the line feed, which ends a line: a line of these only is no line. Python's bytes.strip()
# would take a vertical tab or a form feed for white space too; JSON does not.
LINE_BLANKS = b" \t\r"
# The control characters JSON never holds as they are (in text they are escaped; between values only the blanks).
_CONTROL = re.compile(rb"[\x00-\x08\x0b\x0c\x0e-\x1f]")
# What an operator does with a ledger that is too large, read or about to be written.
_MAKE_ROOM = ("move to an archive only lines that carry neither \"event\" nor \"home_snapshot_id\" and whose "
              "expires_at is more than a day past; never move a line that carries either (they decide which snapshot "
              "may still be restored, once), except a \"visitor_departed\" line whose expires_at is more than a day "
              "past (moved, it lets that visitor leave this deployment once more); then try again")


def _why(exc: OSError) -> str:
    if exc.errno == errno.EFBIG:
        return "too large"
    return exc.strerror or type(exc).__name__


def write_key(directory, key: DeploymentKey) -> Path:
    """Write `key` as `<directory>/<key_id>.key` (0600, the directory 0700 when it is made); FileExistsError when a
    key of that id is there already."""
    name = f"{key.key_id}.key"
    with SaveRoot.open(directory, create=True) as root:
        try:
            root.read_private(name, limit=MAX_KEY_BYTES)    # the directory itself is looked at first
        except FileNotFoundError:
            pass
        except NotPrivate as exc:
            if exc.where:                                    # the key file: there already
                raise FileExistsError(errno.EEXIST, "a key of that id is there already", str(root.given / name)) \
                    from None
            shown = safe_line(directory)
            hint = f" (chmod 700 {shlex.quote(shown)})" if os.name == "posix" and shown == str(directory) and not shown.startswith("-") else ""
            raise NexusError(f"{shown} is not private ({exc.strerror}), so no key is written there: "
                             f"make it this user's alone{hint} or name a new directory") from None
        else:
            raise FileExistsError(errno.EEXIST, "a key of that id is there already", str(root.given / name))
        root.publish(name, key.to_file_bytes())
        return root.given / name


def read_key(path) -> DeploymentKey:
    """The deployment key in the file `path`, read only while it and its directory are private (NexusError)."""
    path = Path(path)
    try:
        with SaveRoot.open(path.parent if str(path.parent) else ".") as root:
            data = root.read_private(path.name, limit=MAX_KEY_BYTES)
    except NotPrivate as exc:
        raise NexusError(f"the key file is not private, so it is not used ({exc.strerror}); keep it 0600 in a 0700 "
                         "directory, and make a new key if others could read it") from None
    except OSError as exc:
        raise NexusError(f"{safe_line(path)}: cannot be read ({_why(exc)})") from None
    try:
        return key_from_file_bytes(data)
    except NexusTrustError as exc:
        raise NexusError(f"{safe_line(path)}: {exc}") from None


def read_packet(path):
    """The JSON document in the file `path`, read strictly (NexusError)."""
    try:
        data = read_named(path, limit=MAX_PACKET_BYTES)
    except OSError as exc:
        raise NexusError(f"{safe_line(path)}: cannot be read ({_why(exc)})") from None
    try:
        return parse_json(data)
    except CanonicalError as exc:
        raise NexusError(f"{safe_line(path)}: not a packet ({exc})") from None


def read_json_object(path, what: str) -> dict:
    """A JSON object in a file the user named (a character), read strictly (NexusError)."""
    value = read_packet(path)
    if not isinstance(value, dict):
        raise NexusError(f"{safe_line(path)}: {what} must be a JSON object")
    return value


def read_trust(path) -> TrustList:
    """The trust list in the file `path` (YAML or JSON), checked (NexusError)."""
    try:
        raw = read_named(path, limit=MAX_TRUST_BYTES, unshared_write=True)
    except SharedWrite as exc:
        raise NexusError(f"{safe_line(path)}: the trust list is not used: {exc.strerror}, and whoever may write it "
                         "chooses the keys trusted (chmod go-w it)") from None
    except OSError as exc:
        raise NexusError(f"{safe_line(path)}: cannot be read ({_why(exc)})") from None
    try:
        data = load_yaml(raw.decode("utf-8-sig"), ValidationLimits())
    except (UnicodeDecodeError, yaml.YAMLError):
        raise NexusError(f"{safe_line(path)}: the trust list does not parse (UTF-8 YAML or JSON)") from None
    try:
        return parse_trust_list(data)
    except NexusTrustError as exc:
        raise NexusError(f"{safe_line(path)}: {exc}") from None


def read_world(pack_dir, profiles_dir=None) -> World:
    """The World of the pack at `pack_dir` (its world-pack.yaml, validated), or NexusError / ProfileError."""
    try:
        root = PackRoot.open(pack_dir)
    except OSError as exc:
        raise NexusError(f"{safe_line(pack_dir)}: the world pack cannot be opened ({_why(exc)})") from None
    with root:
        errors: list[str] = []
        manifest = parse_manifest(root.path / "world-pack.yaml", errors, root, ValidationSession(ValidationLimits()))
    if errors:
        shown = "; ".join(safe_line(e) for e in errors[:3])
        raise NexusError(f"{safe_line(pack_dir)}: world-pack.yaml is not valid ({shown})")
    try:
        return world_from_manifest(manifest, profiles_dir)
    except ProfileError as exc:
        raise NexusError(f"{safe_line(pack_dir)}: {exc}") from None


def _ledger_line(line: bytes) -> object:
    """One line of a ledger file, read as `canonical.parse_json` reads a packet: UTF-8 (strict), one JSON document,
    no repeated key, no NaN or Infinity, nested no deeper than `MAX_DEPTH`; CanonicalError otherwise. A control
    character JSON never holds as it is (a vertical tab, a form feed...) is named: no byte of a UTF-8 sequence of more
    than one byte is below 0x80, so the bytes are looked at as they are."""
    control = _CONTROL.search(line)
    if control is not None:
        raise CanonicalError(f"a control character, 0x{control.group()[0]:02X}, that JSON does not allow there")
    return parse_json(line, limit=MAX_LEDGER_BYTES)


def _ledger_records(raw: bytes) -> list[dict]:
    """The records of a ledger file's bytes `raw`, every one checked; NexusError (one line, naming the line) when any
    line is not one: the whole ledger is refused, never read in part.

    - Lines end at a line feed (LF) only: the other breaks `str.splitlines` knows (U+2028, U+0085...) may stand in a
      record's text. A line holding only JSON's white space (`LINE_BLANKS`: space, tab, carriage return) is passed
      over; one holding any other control character (a vertical tab, a form feed...) is a damaged line, wherever it
      is: the next record appended after it would not read.
    - Every record a ledger file holds ends with a line feed (`FileLedger._line`). A last line without one is refused,
      whole or not: whole, the next record appended would be written onto it (two records on one line, a damaged
      ledger after a write that was said to succeed); not whole, a write was cut off. It is never mended quietly. A
      last line that is not JSON (`canonical.NotJSON`) is called unfinished; one that is, but is refused (a repeated
      key, bytes that are not UTF-8, nesting too deep...), is called damaged, with the reason: a line feed would not
      mend it.
    - Each line is read strictly (`_ledger_line`): a repeated key, bytes that are not UTF-8, nesting deeper than
      `canonical.MAX_DEPTH`, NaN or Infinity, or anything else that is not one JSON document is a damaged line.
    - Then each must be a record this version writes, exactly (`exchange.check_record`)."""
    entries = []
    lines = raw.split(b"\n")
    last = len(lines)                     # what follows the last line feed: nothing, in a ledger this version wrote
    for number, line in enumerate(lines, 1):
        if not line.strip(LINE_BLANKS):
            continue
        try:
            entry = _ledger_line(line)
        except CanonicalError as exc:
            if number == last and isinstance(exc, NotJSON):
                raise NexusError(f"the import ledger's last line ({number}) is unfinished: a write was cut off "
                                 "(a crash, a full disk) after what it records went out. Nothing is taken until it "
                                 "is looked at: complete the line (ending it with a line feed), or remove it knowing "
                                 "that its packet could then be taken once more before it expires") from None
            unended = ", and it does not end with a line feed" if number == last else ""
            raise NexusError(f"the import ledger is damaged at line {number} ({safe_line(str(exc))[:160]}{unended}): "
                             "put that line back as it was (do not delete it: a packet it took could then be taken "
                             "once more, and an avatar away would no longer be). Nothing is taken from this ledger "
                             "until then") from None
        if number == last:
            raise NexusError(f"the import ledger's last line ({number}) does not end with a line feed, so nothing is "
                             "taken from it (the next record would be written onto that line): if the line is "
                             "whole (an editor saved the file without a final line feed, or a write was cut off just "
                             "before it), end the file with a line feed; if not, complete it")
        check_record(entry, f"line {number}")             # not one this version writes, exactly: none is read
        entries.append(entry)
    return entries


class FileLedger:
    """A deployment's ledger in a private directory (see the module docstring). Use `seen`, `latest_home`,
    `presence`, `prune` and `record` inside `transaction()`, which holds the lock and reads and indexes the
    entries once."""

    def __init__(self, directory):
        self.directory = directory
        self._root: SaveRoot | None = None
        self._index: LedgerIndex | None = None
        self._rewrite = False
        self._archive: list[dict] = []
        self._size = 0                    # the ledger file's size, as read or last written in this transaction

    def _load(self, root: SaveRoot) -> tuple[list[dict] | None, int]:
        try:
            raw = root.read_private(LEDGER_FILE, limit=MAX_LEDGER_BYTES)
        except FileNotFoundError:
            return None, 0
        except NotPrivate as exc:
            raise NexusError(f"the import ledger is not private ({exc.strerror})") from None
        except OSError as exc:
            if exc.errno == errno.EFBIG:
                raise NexusError(f"the import ledger is larger than {MAX_LEDGER_BYTES >> 20} MiB, so no import or "
                                 f"export is taken (it is not read in part): {_MAKE_ROOM}") from None
            raise NexusError(f"the import ledger cannot be read ({_why(exc)})") from None
        return _ledger_records(raw), len(raw)

    @contextlib.contextmanager
    def transaction(self, *, create: bool = True) -> Iterator["FileLedger"]:
        """The ledger locked, read and indexed. `create=False` (a query) never makes the directory: NexusError when it
        is not there, or holds no ledger file, so a mistyped path is never read as an empty ledger."""
        try:
            root = SaveRoot.open(self.directory, create=create)
        except FileNotFoundError:
            raise NexusError(f"{safe_line(self.directory)}: there is no ledger directory there (a query never makes "
                             "one): name the directory this deployment's imports and exports use") from None
        except OSError as exc:
            raise NexusError(f"{safe_line(self.directory)}: the ledger directory cannot be opened ({_why(exc)})") \
                from None
        with root:
            if not create and not root.exists(LEDGER_FILE):     # looked at before the lock: no lock file is made
                raise NexusError(f"{safe_line(self.directory)}: there is no ledger in that directory "
                                 f"({LEDGER_FILE}: nothing was ever recorded there): name the directory this "
                                 "deployment's imports and exports use")
            with root.lock(LEDGER_LOCK):
                entries, size = self._load(root)
                if entries is None and not create:
                    raise NexusError(f"{safe_line(self.directory)}: there is no ledger in that directory "
                                     f"({LEDGER_FILE}: nothing was ever recorded there): name the directory this "
                                     "deployment's imports and exports use")
                # every entry was checked as it was read (`_ledger_records`, naming its line): not again
                self._root, self._index, self._rewrite = root, LedgerIndex._of_checked(entries or []), False
                self._archive, self._size = [], size
                try:
                    yield self
                finally:
                    self._root, self._index, self._rewrite, self._archive, self._size = None, None, False, [], 0

    def _live(self) -> LedgerIndex:
        if self._root is None or self._index is None:
            raise RuntimeError("FileLedger used outside a transaction")
        return self._index

    def seen(self, kind: str, value: str) -> bool:
        return self._live().seen(kind, value)

    def seen_from(self, kind: str, origin_world: str, origin_deployment: str, value: str) -> bool:
        return self._live().seen_from(kind, origin_world, origin_deployment, value)

    def latest_home(self, avatar_id: str) -> dict | None:
        return self._live().latest_home(avatar_id)

    def presence(self, avatar_id: str) -> dict[str, dict]:
        return self._live().presence(avatar_id)

    def prune(self, moment: datetime) -> None:
        """Drop what `exchange.split_entries` no longer needs; the next `record` appends what it archives to
        `nexus-archive.jsonl` and then rewrites the ledger (atomically)."""
        index = self._live()
        kept, archived = _split_checked(index.entries, moment)          # the index holds checked entries only
        if len(kept) != len(index.entries):
            self._index, self._rewrite = LedgerIndex._of_checked(kept), True
            self._archive.extend(archived)

    @staticmethod
    def _line(entry: dict) -> bytes:
        return (json.dumps(entry, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    def _written(self, entry: dict) -> bytes:
        """What `record(entry)` writes to the ledger file: the whole file when it rewrites it, else the line it
        appends. NexusError, before anything is written, when the file would then be larger than it may be read
        (`MAX_LEDGER_BYTES`): a write that succeeded would leave a ledger no operation reads, the cleaning included."""
        index = self._live()
        if self._rewrite:
            data = b"".join(self._line(e) for e in [*index.entries, entry])
            size = len(data)
        else:
            data = self._line(entry)
            size = self._size + len(data)
        if size > MAX_LEDGER_BYTES:
            raise NexusError(f"the import ledger would be larger than {MAX_LEDGER_BYTES >> 20} MiB with this record "
                             f"({size} bytes), and a ledger that large is not read: nothing is written, the ledger "
                             f"and its archive are as they were. To make room, {_MAKE_ROOM}")
        return data

    def room_for(self, entry: dict) -> None:
        """NexusError when `record(entry)` would be refused (see `record`); nothing is written either way. An import
        asks before it delivers the character (`exchange.import_avatar`)."""
        self._written(dict(_checked_for_writing(entry)))

    def record(self, entry: dict) -> None:
        """Write `entry` (checked first: `_checked_for_writing`): appended, or, after `prune` dropped something, the
        archive appended to and the ledger rewritten. Refused (NexusError), every file as it was, when the ledger
        would then be larger than it may be read."""
        index, root = self._live(), self._root
        entry = dict(_checked_for_writing(entry))
        data = self._written(entry)               # the size checked before any file is changed, the archive included
        if self._rewrite:
            if self._archive:          # archived first: a crash in between leaves a record in both, never in neither
                # each batch starts on a line of its own: a batch a crash or a full disk cut off midway leaves one
                # unfinished line behind, which the next batch must not continue
                batch = b"\n" + b"".join(self._line(e) for e in self._archive)
                root.append(ARCHIVE_FILE, batch)  # type: ignore[union-attr]
                self._archive = []
            root.write_atomic(LEDGER_FILE, data)  # type: ignore[union-attr]
            self._size = len(data)
            self._rewrite = False
        else:
            root.append(LEDGER_FILE, data)  # type: ignore[union-attr]
            self._size += len(data)
        index.add(entry)

    def entries(self) -> list[dict]:
        with self.transaction():
            return list(self._live().entries)

    def archived(self) -> list[dict]:
        """The records the ledger archived (`nexus-archive.jsonl`), for an operator or a test; Nexus never reads
        them, so the operator may move the file away (rotate it) at any time. Lines end at a line feed only, as the
        ledger's do, a line of JSON's white space only (`LINE_BLANKS`) is passed over as there, and each other line is
        read as strictly (`_ledger_line`); one that does not read (a cut-off write left it unfinished; a repeated key,
        bytes that are not UTF-8, a vertical tab...), or that is not a JSON object, is given as
        `{"unreadable_line": <its number>}`, and the lines after it read as usual. Its records are not checked
        (`check_record`): Nexus never acts on them. A batch that was retried (the archive written, then the ledger
        not: a full disk, a crash) is in the
        file twice, in part or whole: every record is given once (the first time it is there; each holds its own
        times and ids, so two equal lines are one record written twice). NexusError when the archive cannot be read
        (not private, larger than the ledger's limit: rotate it, or unreadable). The archive is not held to that limit
        as it is written (Nexus never reads it, and refusing a write for it would stop imports for a file of evidence):
        past it, `archived()` says to rotate it."""
        with self.transaction(create=False):
            try:
                raw = self._root.read_private(ARCHIVE_FILE, limit=MAX_LEDGER_BYTES)  # type: ignore[union-attr]
            except FileNotFoundError:
                return []
            except NotPrivate as exc:
                raise NexusError(f"the ledger's archive is not private ({exc.strerror})") from None
            except OSError as exc:
                if exc.errno == errno.EFBIG:
                    raise NexusError(f"the ledger's archive is larger than {MAX_LEDGER_BYTES >> 20} MiB: Nexus never "
                                     f"reads it, so move {ARCHIVE_FILE} away (a new one is started) and read it "
                                     "there") from None
                raise NexusError(f"the ledger's archive cannot be read ({_why(exc)})") from None
        records: list[dict] = []
        given: set[str] = set()
        for number, line in enumerate(raw.split(b"\n"), 1):
            if not line.strip(LINE_BLANKS):
                continue
            try:
                record = _ledger_line(line)
            except CanonicalError:
                records.append({"unreadable_line": number})
                continue
            if not isinstance(record, dict):                  # a JSON value, but no record
                records.append({"unreadable_line": number})
                continue
            same = json.dumps(record, sort_keys=True, ensure_ascii=False, separators=(",", ":"))
            if same not in given:                     # a retried batch: the record was given already
                given.add(same)
                records.append(record)
        return records
