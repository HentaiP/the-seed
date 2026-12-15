"""The save format, version 1: `<save>/world.json`, beside the NPC memory of `<save>/memory/`.

    {"schema": "the-seed/save/v1",
     "pack": {"files": {"world-pack.yaml": "sha256:…", "zones/zone-001/environment.yaml": "sha256:…", …}},
     "world": {…World.snapshot()…},
     "turn": 12,
     "consolidated_day": 3}

`consolidated_day` is the last day of the world's main cycle whose end the session had handled
(`Session.consolidated_day`): a day that ended in the last line before the save is consolidated at the start of the next
turn or wait of the game that resumes it, exactly as it would have been had the game gone on. A save without it (written
before it was kept) counts the day its world is in as handled.

`pack` locks a save to the pack it was played with: the SHA-256 of every pack file the zone load read
(`theseed.fs.PackRoot.record_reads`), by its path below the pack root. On resume the zone is loaded again and the two
locks compared: any difference is listed file by file and the save is not resumed unless the caller accepts the change
(`accept_pack_change`; `seed play --accept-pack-change`). An accepted change drops the flags the zone no longer declares
(each one named) and restores the rest as usual.

`world.json` is written through `theseed.fs.SaveRoot` only, by an atomic replace: it holds the old state or the new one,
never half of either. A save is at most MAX_SAVE_BYTES, the size it is read back to: one that would be larger is
refused before anything is replaced (SaveError), so the last save stays readable. It is read strictly (no repeated keys,
no NaN, the shapes above) and a save that does not fit is a SaveError, never a partial resume.

The world save is the commit point of NPC memory. A turn's memory is recorded while the turn is played, before the
world is saved; what a save's memory holds of a turn later than its world.json was never committed (the world save of
that turn failed, or the process ended before it, or an older world.json was put back) and is discarded under each
NPC's lock (`Session.rewind_memory`, the store's `discard_after`): when a save is resumed (`resume`), when a save without
world.json is begun (`start`: turn 0 is all that is committed) and when a world save fails (`write`). No event id given
before is given again.
"""

from __future__ import annotations

import json
import re

from theseed.core.text import json_nesting_exceeds
from theseed.fs.saves import SaveRoot

SAVE_SCHEMA = "the-seed/save/v1"
WORLD_FILE = "world.json"
#: The key of the last day whose end was handled; a save may lack it (written before it was kept).
DAY_KEY = "consolidated_day"
MAX_SAVE_BYTES = 1024 * 1024
DIGEST_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
PATH_RE = re.compile(r"\A[^/\x00]+(/[^/\x00]+)*\Z")


class SaveError(ValueError):
    """A save that cannot be read or resumed; the message says why (never quoting the file's contents)."""


class PackChanged(SaveError):
    """The pack changed since the save was written: `changes` lists the files (changed, added, removed)."""

    def __init__(self, changes: list[str]):
        super().__init__(f"the world pack changed since this save ({len(changes)} file(s))")
        self.changes = list(changes)


def pack_lock(reads: dict[str, str]) -> dict:
    """A save's pack lock from what a zone load read (path -> "sha256:<hex>"), the paths in order."""
    return {"files": dict(sorted(reads.items()))}


def lock_changes(saved: dict, current: dict) -> list[str]:
    """What differs between two pack locks, one line per file: "changed: <path>", "added: <path>", "removed: <path>"."""
    old, new = saved.get("files", {}), current.get("files", {})
    lines = [f"changed: {path}" for path in sorted(set(old) & set(new)) if old[path] != new[path]]
    lines += [f"added: {path}" for path in sorted(set(new) - set(old))]
    lines += [f"removed: {path}" for path in sorted(set(old) - set(new))]
    return lines


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")


class SaveGame:
    """The save of one directory: `exists()`, `read()`, `write(session, lock)`, `resume(session, lock, ...)`. `root` is the
    save directory as a SaveRoot (it is not closed here)."""

    def __init__(self, root: SaveRoot):
        self.root = root
        self.turn: int | None = None        # the turn of the save on disk, as this game last resumed, began or wrote it

    def exists(self) -> bool:
        return self.root.kind(WORLD_FILE) is not None

    def saved_turn(self) -> int | None:
        """The turn of the save on disk: as this game last resumed, began or wrote it, else as world.json says (0 when
        there is none, None when it cannot be read)."""
        if self.turn is not None:
            return self.turn
        if not self.exists():
            return 0
        try:
            return self.read()["turn"]
        except SaveError:
            return None

    def start(self, session) -> list[str]:
        """Begin a new save with `session` (there is no world.json yet): turn 0 is all that is committed, so whatever the
        save's memory holds of a later turn (a game whose world was never saved) is discarded (`Session.rewind_memory`);
        the notes of that."""
        self.turn = 0
        opened = getattr(session, "save_opened", None)
        if opened is not None:
            opened()
        return session.rewind_memory(0)

    def read(self) -> dict:
        """The save, checked (SaveError otherwise): exactly its four keys and, when it keeps one, `consolidated_day`, this
        schema, a lock of paths and digests, a world snapshot object, a turn count and a day that is not negative."""
        try:
            data = self.root.read_bytes(WORLD_FILE, limit=MAX_SAVE_BYTES)
        except OSError as failure:
            raise SaveError(f"{WORLD_FILE} cannot be read ({failure.strerror or type(failure).__name__})") from None
        try:
            text = data.decode("utf-8")
            if json_nesting_exceeds(text):
                raise ValueError("nesting is too deep")
            save = json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json)
        except (UnicodeDecodeError, ValueError, RecursionError):
            save = None
        if not isinstance(save, dict) or set(save) - {DAY_KEY} != {"schema", "pack", "world", "turn"}:
            raise SaveError(f"{WORLD_FILE} is not a save of this format (one JSON object: schema, pack, world, turn, "
                            f"{DAY_KEY})")
        if save["schema"] != SAVE_SCHEMA:
            raise SaveError(f"{WORLD_FILE} is not a {SAVE_SCHEMA} save")
        files = save["pack"].get("files") if isinstance(save["pack"], dict) and set(save["pack"]) == {"files"} else None
        if not isinstance(files, dict) or not all(isinstance(k, str) and PATH_RE.match(k) and isinstance(v, str)
                                                  and DIGEST_RE.match(v) for k, v in files.items()):
            raise SaveError(f"{WORLD_FILE}: pack must be {{\"files\": {{path: \"sha256:<hex>\"}}}}")
        if not isinstance(save["world"], dict):
            raise SaveError(f"{WORLD_FILE}: world must be a world snapshot")
        turn = save["turn"]
        if isinstance(turn, bool) or not isinstance(turn, int) or turn < 0:
            raise SaveError(f"{WORLD_FILE}: turn must be an integer that is not negative")
        day = save.get(DAY_KEY, 0)
        if isinstance(day, bool) or not isinstance(day, int) or day < 0:
            raise SaveError(f"{WORLD_FILE}: {DAY_KEY} must be an integer that is not negative")
        return save

    def write(self, session, lock: dict) -> None:
        """Write the session's state (its world's snapshot and its turn count) with `lock`, atomically. A save that would
        be larger than `read` reads back (MAX_SAVE_BYTES), or that cannot be written as UTF-8 JSON (text that is not
        valid Unicode), raises SaveError, and the last save stays as it was. The world save is the commit point of
        memory: when it is not written, whatever the session's memory holds of a turn later than the save on disk
        (`saved_turn`) is discarded (`Session.rewind_memory`), and the failure is raised as it was, the notes of that
        added to it (`add_note`)."""
        try:
            self._write(session, lock)
        except Exception as failure:
            try:
                saved = self.saved_turn()
            except Exception:                   # what is on disk cannot be told: the memory waits for the next resume
                saved = None
            rewind = getattr(session, "rewind_memory", None)
            if saved is not None and rewind is not None:
                for note in rewind(saved):
                    failure.add_note(note)
            raise
        self.turn = session.turn
        saved = getattr(session, "saved", None)
        if saved is not None:
            saved(session.world.minute)

    def _write(self, session, lock: dict) -> None:
        save = {"schema": SAVE_SCHEMA, "pack": lock, "world": session.world.snapshot(), "turn": session.turn,
                DAY_KEY: session.consolidated_day}
        try:
            data = (json.dumps(save, ensure_ascii=False, indent=1, allow_nan=False) + "\n").encode("utf-8")
        except (UnicodeEncodeError, ValueError, TypeError, RecursionError) as failure:
            data, why = None, type(failure).__name__
        if data is None:                  # raised here, outside the handler: what failed to encode is not carried along
            raise SaveError(f"the save cannot be written as UTF-8 JSON ({why}): it was not written (the last one stays)")
        if len(data) > MAX_SAVE_BYTES:
            raise SaveError(f"the save would be {len(data)} bytes, and one is read back up to {MAX_SAVE_BYTES}: it was "
                            "not written (the last one stays)")
        self.root.write_atomic(WORLD_FILE, data)

    def resume(self, session, lock: dict, *, accept_pack_change: bool = False) -> list[str]:
        """Set `session` to the saved state (`Session.resume`: its memory brought back to the save's turn, the days after
        the save's `consolidated_day` owed); the saved world minute counts as one that succeeded (`Session.saved`). The
        warnings of an accepted pack change, then the notes of the memory. A changed pack raises PackChanged unless
        `accept_pack_change`; a snapshot that does not fit the zone raises SaveError (and nothing changes, the memory
        included)."""
        save = self.read()
        changes = lock_changes(save["pack"], lock)
        snapshot = save["world"]
        warnings = []
        if changes:
            if not accept_pack_change:
                raise PackChanged(changes)
            warnings += [f"the world pack changed since this save: {change}" for change in changes]
            flags = snapshot.get("flags")
            if isinstance(flags, list):
                gone = [f for f in flags if isinstance(f, str) and f not in session.world.allowed_flags]
                if gone:
                    snapshot = {**snapshot, "flags": [f for f in flags if f not in gone]}
                    warnings += [f"flag {name} is no longer declared: it is dropped" for name in gone]
        try:
            notes = session.resume(snapshot, save["turn"], save.get(DAY_KEY))
        except ValueError as failure:
            raise SaveError(f"the save does not fit this zone: {failure}") from None
        saved = getattr(session, "saved", None)
        if saved is not None:
            saved(session.world.minute)
        self.turn = save["turn"]
        return warnings + list(notes or [])
