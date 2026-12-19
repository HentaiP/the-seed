"""Nexus files: deployment keys, trust lists, packets, world packs and the import ledger, all through `theseed.fs`.

- A key is written by `write_key(directory, key)` into a private directory (made 0700 when missing) as
  `<key_id>.key`, mode 0600, created exclusively (an existing key is never overwritten); `read_key(path)` reads it only
  while the file and its directory are this user's alone (POSIX: no permission for group or others; Windows: an
  owner-only DACL, best effort), so a key others can read is refused rather than used.
- `read_packet(path)` and `read_trust(path)` read a file the user named (bounded, a regular file only); a packet is
  strict JSON (`canonical.parse_json`), a trust list YAML (the Seed loader: safe, no aliases, no repeated keys) or JSON.
- `read_world(pack_dir)` parses the pack's world-pack.yaml as validation does (`theseed.pack.parse_manifest`, from the
  pinned pack root) and loads its conversion profile.
- `FileLedger(directory)` is a deployment's ledger: what it imported and the home snapshots it sealed,
  `nexus-imports.jsonl` (one JSON object per line, 0600) in a private directory, read, indexed and appended under an
  exclusive lock (`nexus-imports.lock`), so two imports (or an import and an export) at once cannot both take the same
  packet or the same snapshot. What `exchange.prune_entries` drops is dropped by rewriting the file atomically under the
  same lock, so it does not grow until the size limit stops every import.

"""

from __future__ import annotations

import contextlib
import errno
import json
from datetime import datetime
from pathlib import Path
from typing import Iterator

import yaml

from theseed.core.limits import ValidationLimits
from theseed.core.text import safe_line
from theseed.fs import NotPrivate, PackRoot, SaveRoot, read_named
from theseed.pack.loader import ValidationSession, parse_manifest
from theseed.pack.yaml_loader import load_yaml

from .canonical import MAX_PACKET_BYTES, CanonicalError, parse_json
from .exchange import LedgerIndex, NexusError, World, prune_entries, world_from_manifest
from .profiles import ProfileError
from .trust import DeploymentKey, NexusTrustError, TrustList, key_from_file_bytes, parse_trust_list

MAX_KEY_BYTES = 4096
MAX_TRUST_BYTES = 1_048_576
MAX_LEDGER_BYTES = 67_108_864
LEDGER_FILE = "nexus-imports.jsonl"
LEDGER_LOCK = "nexus-imports.lock"


def _why(exc: OSError) -> str:
    if exc.errno == errno.EFBIG:
        return "too large"
    return exc.strerror or type(exc).__name__


def write_key(directory, key: DeploymentKey) -> Path:
    """Write `key` as `<directory>/<key_id>.key` (0600, the directory 0700 when it is made); FileExistsError when a
    key of that id is there already."""
    name = f"{key.key_id}.key"
    with SaveRoot.open(directory, create=True) as root:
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
        raw = read_named(path, limit=MAX_TRUST_BYTES)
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


class FileLedger:
    """A deployment's ledger in a private directory (see the module docstring). Use `seen`, `latest_home`, `prune` and
    `record` inside `transaction()`, which holds the lock and reads and indexes the entries once."""

    def __init__(self, directory):
        self.directory = directory
        self._root: SaveRoot | None = None
        self._index: LedgerIndex | None = None
        self._rewrite = False

    def _load(self, root: SaveRoot) -> list[dict]:
        try:
            raw = root.read_private(LEDGER_FILE, limit=MAX_LEDGER_BYTES)
        except FileNotFoundError:
            return []
        except NotPrivate as exc:
            raise NexusError(f"the import ledger is not private ({exc.strerror})") from None
        except OSError as exc:
            raise NexusError(f"the import ledger cannot be read ({_why(exc)})") from None
        entries = []
        for number, line in enumerate(raw.decode("utf-8", "replace").splitlines(), 1):
            if not line.strip():
                continue
            try:
                entry = json.loads(line)
            except ValueError:
                raise NexusError(f"the import ledger is damaged at line {number}") from None
            if isinstance(entry, dict):
                entries.append(entry)
        return entries

    @contextlib.contextmanager
    def transaction(self) -> Iterator["FileLedger"]:
        try:
            root = SaveRoot.open(self.directory, create=True)
        except OSError as exc:
            raise NexusError(f"{safe_line(self.directory)}: the ledger directory cannot be opened ({_why(exc)})") \
                from None
        with root:
            with root.lock(LEDGER_LOCK):
                self._root, self._index, self._rewrite = root, LedgerIndex(self._load(root)), False
                try:
                    yield self
                finally:
                    self._root, self._index, self._rewrite = None, None, False

    def _live(self) -> LedgerIndex:
        if self._root is None or self._index is None:
            raise RuntimeError("FileLedger used outside a transaction")
        return self._index

    def seen(self, kind: str, value: str) -> bool:
        return self._live().seen(kind, value)

    def latest_home(self, avatar_id: str) -> dict | None:
        return self._live().latest_home(avatar_id)

    def prune(self, moment: datetime) -> None:
        """Drop what `exchange.prune_entries` drops; the file is rewritten (atomically) by the next `record`."""
        index = self._live()
        kept = prune_entries(index.entries, moment)
        if len(kept) != len(index.entries):
            self._index, self._rewrite = LedgerIndex(kept), True

    @staticmethod
    def _line(entry: dict) -> bytes:
        return (json.dumps(entry, sort_keys=True, ensure_ascii=False, separators=(",", ":")) + "\n").encode("utf-8")

    def record(self, entry: dict) -> None:
        index, root = self._live(), self._root
        entry = dict(entry)
        if self._rewrite:
            root.write_atomic(LEDGER_FILE, b"".join(self._line(e) for e in [*index.entries, entry]))  # type: ignore[union-attr]
            self._rewrite = False
        else:
            root.append(LEDGER_FILE, self._line(entry))  # type: ignore[union-attr]
        index.add(entry)

    def entries(self) -> list[dict]:
        with self.transaction():
            return list(self._live().entries)
