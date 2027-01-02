"""The save format, version 2 (RFC-0002 §2.6): `<save>/index.json` and one file per zone, beside the NPC memory of
`<save>/memory/`.

    index.json               {"schema": "the-seed/save/v2",
                              "pack": {"files": {"world-pack.yaml": "sha256:…"}},
                              "current_zone": "zone-021",
                              "elapsed_minutes": 5100,
                              "shared_flags": ["zone-094/heirloom_flute_received"],
                              "zones": {"zone-021": {"file": "zones/3f9a….json", "sha256": "sha256:…", "turn": 12},
                                        …}}
    zones/<random hex>.json  {"schema": "the-seed/zone-save/v1", "zone_id": "zone-021",
                              "pack": {"files": {"zones/zone-021/…": "sha256:…"}}, "world": {…}, "turn": 12,
                              "consolidated_day": 3}

`index.json` is the one commit point. A write puts each zone that changed in a zone file of a new random name (never
the file the index points to), then replaces index.json atomically, then removes the zone files the index no longer
points to; a write that stops part way leaves the old index and every file it points to, so the save is the last one
committed. A read reads the index and only the files it points to, each checked against its `sha256` (a zone file
that does not match is a SaveError naming the zone); a file the index does not point to is ignored, and removed by the
next write. The index and each zone file are read back up to `max_bytes` each (default MAX_SAVE_BYTES): a save of
many zones is not one large file. In memory (`SaveGame.read`) a save is one object, as it always was:
{"schema", "pack", "current_zone", "elapsed_minutes", "shared_flags", "zones": {zone id: {"pack", "world", "turn",
"consolidated_day"}}}. `elapsed_minutes` is the played minutes the whole save has gone through (RFC-0002 §2.6): a
committed turn adds the minutes its zone's clock moved on in that turn, and it is written with that commit, so it only
grows, never falling back with a zone's own `minute` (a zone reset too). A v1 save migrates with its zone snapshot's
`minute` as its `elapsed_minutes`. A shared NPC memory (a tier that keeps one across zones: COMPANION, WORLD_UNIQUE)
is timed by it; a VENDOR's memory, which belongs to its zone alone, stays on that zone's `minute` (RFC-0002 §2.8).

One save covers the zones of one world pack. The top-level `pack` locks only the manifest, `world-pack.yaml`, as the
last write read it, under the path the load found it at below the pack root (`manifest_of`: `world-pack.yaml` when the
root is the pack, `<dir>/world-pack.yaml` when the root is a directory above it): a zone the save holds no snapshot of
is resumed against it. `zones.<zone_id>` is the content a v1 save had (`pack`,
`world`, `turn`, `consolidated_day`), each zone kept apart: its `pack` is everything that zone's load read, the manifest
included, so a file of one zone changing only affects that zone's resume, and a manifest change accepted in one zone
still stops every other zone that was saved against the old manifest (a save written before the zone lock held the
manifest is compared with the top-level lock for it, and the first write that changes the top-level lock first copies
the manifest it held into every such zone's lock, so that zone keeps the manifest it was confirmed against).
`shared_flags` lists the established
shared flags, each written `<owner zone>/<flag>`: the owner zone's snapshot and this list are written together, in one
atomic replace. `current_zone` is the zone last played, for `seed play --save DIR` without a zone.

A v2 index with a top-level bag cannot be opened by pre-bag 0.2.0 builds. Back up the entire save, including
memory, before upgrading; restore that backup to downgrade. The schema name alone does not imply compatibility.

The SDK reads both v1 and v2: a v1 save (`world.json`) is wrapped in memory as a one-zone v2 (its zone id is the
snapshot's `zone_id`, "" for a zone that states none, its `shared_flags` empty, its `consolidated_day` absent when the
v1 save had none), and is written back as v2 on the first write, the v1 file kept as `world.v1.json`. Every v2 save has a
`world.json` too, which says no more than that the save is in the index (`PLACEHOLDER`) and is read by nobody: version 0.1.0
knows of no index, takes a directory without a `world.json` for a new game, and brings the memory in it back to turn 0;
one that is no save of its own it refuses, and touches nothing. A v2 save of
the earlier single-file layout (`world.json` holding every zone; never released) is read too, and the first write turns
it into the index and zone files, keeping it as `world.v2.json`. A zone key is any text
without NUL (a v1 zone id may hold `/`); a shared flag's owner never does. Every save written is checked as `read`
checks it before it replaces anything. One save is of one world: a snapshot of another world (`world_id`) is never
resumed or written beside it.
Every file is written through `theseed.fs.SaveRoot` only, by an atomic replace. The index and each zone file are at
most MAX_SAVE_BYTES unless the caller sets another limit (`SaveGame(root, max_bytes=…)`); a save one of whose files
would be larger is refused before anything is replaced (SaveError), so the last save stays readable. It is read strictly (no repeated keys, no NaN, the shapes above) and a save that does not fit
is a SaveError, never a partial resume.

`consolidated_day` is the last day of the world's main cycle whose end the session had handled
(`Session.consolidated_day`): a day that ended in the last line before the save is consolidated at the start of the next
turn or wait of the game that resumes it, exactly as it would have been had the game gone on. A save without it (written
before it was kept) counts the day its world is in as handled.

The world save is the commit point of NPC memory. One save has one memory and one commit point for it: the turns it
committed in all its zones, the sum of every zone's `turn` (`committed_turns`; for a one-zone save, and a v1 save, that
zone's turn as before). A turn's memory is recorded while the turn is played, before the world is saved, as that count
plus one (`Session.memory_turn_base`); what a save's memory holds of a later turn was never committed (the world save of
that turn failed, or the process ended before it, or an older world.json was put back) and is discarded under each
NPC's lock (`Session.rewind_memory`, the store's `discard_after`): when a save is resumed (`resume`), when a save without
world.json is begun (`start`: turn 0 is all that is committed) and when a world save fails (`write`). Entering another
zone, or one with fewer turns, never discards what the other zones committed. No event id given before is given
again. A zone's `turn`, and the sum of them, stay below MAX_SAVE_TURN (what memory ranks without losing precision): a
save past it is a SaveError, never a memory that silently stops recording.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import hashlib
import json
import logging
import re
import secrets
import threading
from types import SimpleNamespace
from typing import NamedTuple

from theseed.core.text import json_nesting_exceeds
from theseed.fs import Lease, LeaseEnded, LeaseHeld
from theseed.fs.saves import LOCK_TIMEOUT, TEMP_PREFIX, SaveRoot
from theseed.memory import MemoryRuleError, ReturnNotKept, SqliteStore, TierPolicy
from theseed.memory.events import MAX_NUMBER
from theseed.world.bag import caught_up, check_bag, opening, pending_trades, remember_night
from theseed.world.combat import check_fight
from theseed.world.living import living_that_fits
from theseed.world.pack import PackZonesError, pack_of_zone, zones_of_pack
from theseed.world.state import LIVING


#: what a player is told when a turn was played and could not be saved, in a world that keeps count of what they have
NOT_KEPT = "（這一回合沒有存下來，不算：一切都回到上次存檔的時候。請再試一次。）"
SAVE_SCHEMA = "the-seed/save/v2"
SAVE_SCHEMA_V1 = "the-seed/save/v1"
ZONE_SCHEMA = "the-seed/zone-save/v1"
#: the commit point of a v2 save
INDEX_FILE = "index.json"
#: where a v2 save's zone files are (each `zones/<32 hex digits>.json`, a name the engine draws)
ZONES_DIR = "zones"
#: a save of an earlier layout: v1, or the single-file v2 that came before the index (read, and converted on a write)
WORLD_FILE = "world.json"
#: what is there of a v2 save: for version 0.1.0, which stops at it (see the module docstring)
PLACEHOLDER = (json.dumps({"schema": SAVE_SCHEMA, "index": INDEX_FILE, "note": "This save is in index.json and zones/. Keep this file: an "
                           "earlier version of The Seed would take the directory for a new game without it, and empty its memory."},
                          indent=2) + "\n").encode("ascii")
V1_BACKUP_FILE = "world.v1.json"
V2_BACKUP_FILE = "world.v2.json"
#: The zones of a save read for one of them whose files could not be read, each with what the index says of it
#: (`SaveGame.read_for`): in memory only, no key of any file.
UNREAD = "unread"
#: The key of the last day whose end was handled; a save may lack it (written before it was kept).
DAY_KEY = "consolidated_day"
MAX_SAVE_BYTES = 1024 * 1024
#: the lock file of a save directory (RFC-0002 §2.6): one writer at a time, held by a play session until its root
#: closes and by an import while it reads the save
SAVE_LOCK = ".lock"
#: seconds a save's lock is waited for before the save is refused as in use (`SaveRoot.lock`'s own default)
LOCK_WAIT = LOCK_TIMEOUT
#: the most turns a zone, and a save in all its zones, may count (a memory event's turn is ranked as a float)
MAX_SAVE_TURN = MAX_NUMBER - 1
MANIFEST = "world-pack.yaml"
DIGEST_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
PATH_RE = re.compile(r"\A[^/\x00]+(/[^/\x00]+)*\Z")
ZONE_KEY_RE = re.compile(r"\A[^\x00]*\Z")
SHARED_REF_RE = re.compile(r"\A[^/\x00]+/[A-Za-z][A-Za-z0-9_\-]{0,63}\Z")
V2_KEYS = {"schema", "pack", "current_zone", "elapsed_minutes", "shared_flags", "zones"}
#: ... and one that is there only in a world that keeps count of what the player has (`theseed.world.bag`): the bag goes where they go, so
#: it is of the save and in no zone's file
BAG_KEY = "bag"
V1_KEYS = {"schema", "pack", "world", "turn"}
INDEX_ZONE_KEYS = {"file", "sha256", "turn"}
ZONE_FILE_KEYS = {"schema", "zone_id", "pack", "world", "turn"}
ZONE_TEMP_RE = re.compile(re.escape(TEMP_PREFIX) + r"[0-9a-f]{12}\.tmp\Z")
ZONE_FILE_RE = re.compile(r"\Azones/[0-9a-f]{32}\.json\Z")


#: why a session that is not (any more) the one a save is played by plays no turn, records no memory and is not written
TAKEN_OVER = ("another session has taken this save over since it was opened here, and this one does not go on from what it "
              "holds now: nothing is written (the last one stays) until this one resumes it from disk")
IN_DOUBT = ("whether the last save was written is not known: the save is resumed from disk before play goes on (or, when there is "
            "none there, begun again: SaveGame.start)")
NOT_BEGUN = "the save could not be opened: it is begun, or resumed, again before play goes on"
OWES_A_SAVE = ("this session has no save: SaveGame.start begins one with it as it is, in a directory that holds none, or "
               "SaveGame.resume goes on from the one that is there. It was not written")
IN_USE = ("the save is in use by another session, which plays it here: leave it to that one, or SaveGame.resume it, which ends "
          "that one")
OTHER_ROOT = ("this session has the save by another SaveRoot of this directory, which is open: use a SaveGame of that one, or close "
              "it first")
BEHIND = ("the session was set back past the commit point of the save: it does not go on from there (SaveGame.resume reads it from "
          "disk)")
NO_SAVE = "there is no save here: SaveGame.start begins one"
ONE_SAVE = ("a session is of one save as long as it lasts, and this one is of another: a new Session resumes this one, or begins it")
ROOT_CLOSED = "the save directory was closed: it is opened again (SaveRoot.open), and a SaveGame is made of that"
NOT_THE_SAME = ("the save on disk is not the one this session goes on from: something else wrote it, or took it away, "
                "since. It was not written (the session is resumed from disk)")


class SaveError(ValueError):
    """A save that cannot be read or resumed; the message says why (never quoting the file's contents)."""


class PackChanged(SaveError):
    """The pack changed since the save was written: `changes` lists the files (changed, added, removed)."""

    def __init__(self, changes: list[str]):
        super().__init__(f"the world pack changed since this save ({len(changes)} file(s))")
        self.changes = list(changes)


class SaveCommitUnknown(SaveError):
    """The index could not be replaced cleanly: whether the save on disk is the old one or the new one is unknown
    (RFC-0002 §2.6). The write is never reported as written; a play session re-reads the save from disk and goes on
    with what it holds (a CLI does; `SaveGame.resume`), and memory is held to the last confirmed commit until then."""


def pack_lock(reads: dict[str, str]) -> dict:
    """A save's pack lock from what a zone load read (path -> "sha256:<hex>"), the paths in order."""
    return {"files": dict(sorted(reads.items()))}


def manifest_of(lock) -> str | None:
    """The path, in a zone's `lock`, of the manifest its load read: the file named world-pack.yaml whose directory
    holds every file of the lock. A load takes the nearest world-pack.yaml at or above the zone and reads nothing
    outside that directory, so it is the one the load read wherever the pack root was (`world-pack.yaml` when the root
    is the pack, `<dir>/world-pack.yaml` when it is a directory above it), and a file named so inside the zone is not
    it. None when the lock holds no such file (a lock without the manifest)."""
    files = lock.get("files", {}) if isinstance(lock, dict) else {}
    if not isinstance(files, dict):
        return None
    paths = [p for p in files if isinstance(p, str)]
    for path in paths:
        head, sep, name = path.rpartition("/")
        if name == MANIFEST and all(p.startswith(head + sep) for p in paths):
            return path
    return None


def is_manifest_path(path) -> bool:
    """Whether `path` may be the manifest of a top-level lock: a file named world-pack.yaml, at the pack root or below."""
    return isinstance(path, str) and path.rpartition("/")[2] == MANIFEST


def top_pack_lock(lock: dict) -> dict:
    """The top-level lock of a v2 save: only the manifest the zone was read with (`manifest_of`: `world-pack.yaml`,
    at the path below the pack root where the load found it)."""
    files = lock.get("files", {}) if isinstance(lock, dict) else {}
    manifest = manifest_of(lock)
    return {"files": {manifest: files[manifest]} if manifest is not None else {}}


def zone_pack_lock(lock: dict) -> dict:
    """One zone's lock of a v2 save: every file the zone's load read but the manifest (that one is the top-level lock)."""
    files = lock.get("files", {}) if isinstance(lock, dict) else {}
    manifest = manifest_of(lock)
    return {"files": {k: v for k, v in sorted(files.items()) if k != manifest}}


def lock_changes(saved: dict, current: dict) -> list[str]:
    """What differs between two pack locks, one line per file: "changed: <path>", "added: <path>", "removed: <path>"."""
    old, new = saved.get("files", {}), current.get("files", {})
    lines = [f"changed: {path}" for path in sorted(set(old) & set(new)) if old[path] != new[path]]
    lines += [f"added: {path}" for path in sorted(set(new) - set(old))]
    lines += [f"removed: {path}" for path in sorted(set(old) - set(new))]
    return lines


def zone_id_of(world) -> str:
    """The key a zone has in a v2 save: its `zone_id` (environment.yaml, else the README), or "" when it states none."""
    zid = world.zone_identity()[1]
    return zid if isinstance(zid, str) else ""


def committed_turns(save: dict) -> int:
    """The commit point of a (v2, or wrapped v1) save's memory: the turns it committed in all its zones, those whose file
    was left unread (`SaveGame.read_for`) as the index counts them."""
    return sum(entry["turn"] for held in (save["zones"], save.get(UNREAD, {})) for entry in held.values())


def _clocks(save: dict) -> dict:
    """The clocks of a (v2, or wrapped v1) save as `Session.rewind_memory` takes them (RFC-0002 §2.8): `now_minute`,
    its `elapsed_minutes`, and `zone_minutes`, the minute of each zone's snapshot (a zone without an id, or whose
    snapshot names no minute, left out)."""
    return {"now_minute": save["elapsed_minutes"], "zone_minutes": _zone_minutes(save["zones"])}


def _zone_minutes(zones: dict) -> dict:
    return {zid: minute for zid, entry in zones.items() if zid and isinstance(minute := entry["world"].get("minute"), int)
            and not isinstance(minute, bool) and 0 <= minute <= MAX_NUMBER}


def shared_now(declared: dict, data: dict) -> list[str]:
    """The shared flags a save holds under the current pack (RFC-0002 §2.6): `declared` maps each `<owner>/<flag>`
    the manifest shares to its owner zone; a save's snapshots (each zone's `flags`) say whether the owner zone
    established it. Sorted. Recomputed on every resume and on an import, never taken from the index as written."""
    flags = _zone_flags(data["zones"])
    return [ref for ref in sorted(declared) if ref.partition("/")[2] in flags.get(declared[ref], ())]


def _pair_key_name(key: tuple) -> str:
    if key[0] == "shared":
        return key[1]
    return f"{key[1]}/{key[2]}" if key[1] else key[2]


def _join_the_pack(world) -> list[str]:
    """Let `world` know the pairs of its whole pack (`World.join_pack`) when the pack declares `shared_flags` and the
    host has not done it: without them a turn here establishes a flag that a pair of another zone excludes, and the
    save then holds both ends for good and is resumed by no zone (RFC-0002 §2.4). What the pack's validation warns of.
    SaveError when the pack cannot be loaded whole: a pair of the zone that is missing would be missed."""
    if not world.shared_declared or world.pack_joined:
        return []
    warnings: list[str] = []
    try:
        world.join_pack(pack_of_zone(world.zone, warnings))
    except ValueError as failure:                       # PackZonesError, or a pack this zone is no longer a zone of
        raise SaveError(str(failure)) from None
    return [f"the world pack: {warning}" for warning in warnings]


def _exclusive_pairs(world) -> set:
    """The exclusive pairs a save is held to when the zone of `world` is played (RFC-0002 §2.4, §2.6), each a frozenset
    of two `theseed.world.state.world_key`s.

    A pack that declares `shared_flags` is one whole: the pairs of every zone, of the world layer and of the player
    layer (the ones the world joined, `_join_the_pack`), and this zone's own. In any other pack a pair is between two
    flags of one zone, and only this zone's own are looked at: what another zone's snapshot holds is that zone's to
    refuse."""
    zid = zone_id_of(world)
    pairs = {frozenset(("shared", ref) if "/" in ref else ("zone", zid, ref) for ref in pair)
             for pair in world.exclusive if len(pair) == 2}
    return pairs | {frozenset((key, other)) for table in (world.pack_pairs, world.player_pack_pairs)
                    for key, others in table.items() for other in others}


def _key_held_in_save(key: tuple, flags_by_zone: dict, shared: set) -> bool:
    if key[0] == "shared":
        return key[1] in shared
    return key[2] in flags_by_zone.get(key[1], ())


def _exclusion_conflict(world, zones: dict, shared) -> tuple[str, str] | None:
    """(the two flags) of an exclusive pair (`_exclusive_pairs`) whose two ends the save holds (RFC-0002 §2.6: an existing
    conflict), or None. `zones` is the save's zones (zone key -> its entry), `shared` its shared flag list."""
    flags_by_zone = _zone_flags(zones)
    shared = set(shared)
    held = sorted(sorted(_pair_key_name(key) for key in pair) for pair in _exclusive_pairs(world)
                  if all(_key_held_in_save(key, flags_by_zone, shared) for key in pair))
    return (held[0][0], held[0][1]) if held else None


def _zone_flags(zones: dict) -> dict[str, set[str]]:
    flags_by_zone = {}
    for key, entry in zones.items():
        flags = entry["world"].get("flags")
        flags_by_zone[key] = {f for f in flags if isinstance(f, str)} if isinstance(flags, list) else set()
    return flags_by_zone


def _zone_dir_of_lock(lock: dict, manifest_lock: dict | None = None) -> str | None:
    """The directory of the zone files of a lock, below the directory of its manifest (`world-pack.yaml`), from the
    pack-root-relative paths the load read: e.g. `zones/zone-a`, whether the pack root was the pack or a directory
    above it. None when no file but the manifest is in the lock."""
    files = lock.get("files", {}) if isinstance(lock, dict) else {}
    paths = [p for p in files if isinstance(p, str)]
    manifest = manifest_of(lock) or manifest_of(manifest_lock or {})
    if manifest is None:
        return None
    head = manifest.rpartition("/")[0]
    prefix = head + "/" if head else ""
    if prefix + "environment.yaml" in paths:
        return "."
    dirs = [p[len(prefix):].rpartition("/")[0] for p in paths if p != manifest and p.startswith(prefix)]
    dirs = [d for d in dirs if d]
    if not dirs:
        return None
    common = dirs[0].split("/")
    for d in dirs[1:]:
        parts = d.split("/")
        n = 0
        while n < len(common) and n < len(parts) and common[n] == parts[n]:
            n += 1
        common = common[:n]
    return "/".join(common) or None


def _check_zoneless_zone(saved_lock: dict, saved_manifest: dict, current_lock: dict) -> None:
    """SaveError when the save's zone without a zone_id (the key "") is another zone than the one loaded (RFC-0002
    §2.6): compared by the zone directory their locks' files lie in, below the manifest's directory. A lock that
    names no zone file says nothing."""
    saved = _zone_dir_of_lock(saved_lock, saved_manifest)
    current = _zone_dir_of_lock(current_lock)
    if saved is not None and current is not None and saved != current:
        raise SaveError(f"the save's zone without a zone_id (\"\") is {saved!r}, another zone than {current!r}: it is "
                        "not resumed or written")


def _check_unread(save: dict, lock: dict) -> None:
    """SaveError when the manifest is another than the save's while a zone of it cannot be read (`UNREAD`): such a zone may
    count on the top-level lock for the manifest it was confirmed against, and could then never say that it changed."""
    if save.get(UNREAD) and save["pack"] != top_pack_lock(lock):
        raise SaveError(f"the file of zone {min(save[UNREAD])!r} cannot be read, and until it can be the save is only played with "
                        "the world-pack.yaml it was last written with: another is not accepted, for that zone would never "
                        "be asked")


def _check_same_world(save: dict, world, lock: dict) -> None:
    """SaveError when a snapshot of the save is of another world than `world`'s (its `world_id`): one save never
    holds two worlds, whatever zone is resumed or written. When none of its snapshots can be read (`UNREAD`), only the very
    manifest it was written with says that the world is the same."""
    world_id = world.zone_identity()[0]
    if save.get(UNREAD) and not save["zones"] and not (save["pack"]["files"] and save["pack"] == top_pack_lock(lock)):
        raise SaveError("no zone of the save can be read, and the world-pack.yaml is not the one it was written with: whether it is "
                        "a save of this world is not known")
    for entry in save["zones"].values():
        if entry["world"].get("world_id") != world_id:
            raise SaveError("the save is of another world: it is not resumed or written with this one")


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")


def _valid_lock(value) -> bool:
    files = value.get("files") if isinstance(value, dict) and set(value) == {"files"} else None
    return isinstance(files, dict) and all(isinstance(k, str) and PATH_RE.match(k) and isinstance(v, str)
                                           and DIGEST_RE.match(v) for k, v in files.items())


def _check_turn(turn, where: str = WORLD_FILE) -> None:
    if isinstance(turn, bool) or not isinstance(turn, int) or not 0 <= turn <= MAX_SAVE_TURN:
        raise SaveError(f"{where}: turn must be an integer from 0 to {MAX_SAVE_TURN}")


def _check_day(day, where: str = WORLD_FILE) -> None:
    if isinstance(day, bool) or not isinstance(day, int) or day < 0:
        raise SaveError(f"{where}: {DAY_KEY} must be an integer that is not negative")


def _check_elapsed(value, where: str = WORLD_FILE) -> None:
    if isinstance(value, bool) or not isinstance(value, int) or not 0 <= value <= MAX_NUMBER:
        raise SaveError(f"{where}: elapsed_minutes must be an integer from 0 to {MAX_NUMBER}")


def _from_v1(save: dict) -> dict:
    """A v1 save wrapped as a one-zone v2 save in memory: the snapshot's zone id is the zone key, shared_flags is
    empty, and the v1 pack lock is split into the top-level lock (world-pack.yaml) and the zone's lock."""
    if set(save) - {DAY_KEY} != V1_KEYS:
        raise SaveError(f"{WORLD_FILE} is not a save of this format (one JSON object: schema, pack, world, turn, "
                        f"{DAY_KEY})")
    if save["schema"] != SAVE_SCHEMA_V1:
        raise SaveError(f"{WORLD_FILE} is not a {SAVE_SCHEMA} or {SAVE_SCHEMA_V1} save")
    if not _valid_lock(save["pack"]):
        raise SaveError(f"{WORLD_FILE}: pack must be {{\"files\": {{path: \"sha256:<hex>\"}}}}")
    if not isinstance(save["world"], dict):
        raise SaveError(f"{WORLD_FILE}: world must be a world snapshot")
    _check_turn(save["turn"])
    zid = save["world"].get("zone_id")
    zid = zid if isinstance(zid, str) else ""
    if not ZONE_KEY_RE.match(zid):
        raise SaveError(f"{WORLD_FILE}: the snapshot's zone_id is not a zone id")
    # the v1 lock is the zone's whole lock (the manifest included); a save without a consolidated day keeps none
    entry = {"pack": pack_lock(save["pack"]["files"]), "world": save["world"], "turn": save["turn"]}
    if DAY_KEY in save:
        _check_day(save[DAY_KEY])
        entry[DAY_KEY] = save[DAY_KEY]
    minute = save["world"].get("minute")
    elapsed = minute if isinstance(minute, int) and not isinstance(minute, bool) and minute >= 0 else 0
    if elapsed > MAX_NUMBER:
        raise SaveError(f"{WORLD_FILE}: the snapshot's minute must be at most {MAX_NUMBER}")
    return {"schema": SAVE_SCHEMA, "pack": top_pack_lock(save["pack"]), "current_zone": zid,
            "elapsed_minutes": elapsed, "shared_flags": [], "zones": {zid: entry}}


def _backup_names(data: bytes, name: str) -> list[str]:
    """Where `data`, the world.json of an earlier layout, may be kept, in turn: under `name`, or, where that holds another,
    under a name made of its digest too, and of a number where even that one is taken."""
    own = f"{name.removesuffix('.json')}.{_digest(data).removeprefix('sha256:')[:12]}"
    return [name, f"{own}.json", *(f"{own}.{n}.json" for n in range(2, 10))]


def _holds(root: SaveRoot, name: str, data: bytes, *, checking: bool = False) -> bool:
    try:
        return root.read_bytes(name, limit=len(data)) == data
    except OSError as failure:
        if checking and failure.errno not in (errno.ENOENT, errno.EFBIG):
            raise
        return False


def _keep_backup(root: SaveRoot, data: bytes, name: str) -> None:
    """Keep `data` before anything replaces it. A backup of an earlier migration of the directory is never written over
    (somebody put an earlier save back since, or went on with an earlier version): this one goes beside it."""
    for free in _backup_names(data, name):
        if _there(root, free) is None:
            root.write_atomic(free, data)
            return
        if _holds(root, free, data):
            return
    raise SaveError(f"no name is free for a backup of {WORLD_FILE} (up to {free}, each holds something else): it was not "
                    "written (the last one stays)")


def _is_kept(root: SaveRoot, limit: int) -> bool:
    """Whether there is a world.json and a backup of the very same bytes."""
    if _there(root, WORLD_FILE) != "file":
        return False
    data = root.read_bytes(WORLD_FILE, limit=limit)
    if data == PLACEHOLDER:
        return False
    return any(_there(root, name) == "file" and _holds(root, name, data, checking=True)
               for old in (V1_BACKUP_FILE, V2_BACKUP_FILE) for name in _backup_names(data, old))


def _validate_zone_entry(entry, where: str = WORLD_FILE) -> None:
    if not isinstance(entry, dict) or set(entry) - {DAY_KEY} != {"pack", "world", "turn"}:
        raise SaveError(f"{where}: each zone must be an object with pack, world, turn and {DAY_KEY}")
    if not _valid_lock(entry["pack"]):
        raise SaveError(f"{where}: pack must be {{\"files\": {{path: \"sha256:<hex>\"}}}}")
    if not isinstance(entry["world"], dict):
        raise SaveError(f"{where}: world must be a world snapshot")
    _check_turn(entry["turn"], where)
    _check_day(entry.get(DAY_KEY, 0), where)
    minute = entry["world"].get("minute")         # (the rest of the snapshot is judged with its zone: `World.check_snapshot`)
    if isinstance(minute, int) and minute > MAX_NUMBER:
        raise SaveError(f"{where}: the snapshot's minute must be at most {MAX_NUMBER}")


def _check_top(save: dict, where: str, zone_keys) -> None:
    """What the index and a v2 save of the single-file layout share: the schema, the manifest lock, the zone keys,
    `current_zone` and the shape of `shared_flags`."""
    if save["schema"] != SAVE_SCHEMA:
        raise SaveError(f"{where} is not a {SAVE_SCHEMA} save")
    if not _valid_lock(save["pack"]) or len(save["pack"]["files"]) > 1 \
            or not all(is_manifest_path(path) for path in save["pack"]["files"]):
        raise SaveError(f"{where}: pack must be {{\"files\": {{\"[<dir>/]world-pack.yaml\": \"sha256:<hex>\"}}}}")
    if not zone_keys:
        raise SaveError(f"{where}: zones must be a non-empty mapping of zone id to its save")
    for zid in zone_keys:
        if not (isinstance(zid, str) and ZONE_KEY_RE.match(zid)):
            raise SaveError(f"{where}: a zone key must be a zone id")
    current = save["current_zone"]
    if not isinstance(current, str) or current not in zone_keys:
        raise SaveError(f"{where}: current_zone must name a zone of this save")
    _check_elapsed(save["elapsed_minutes"], where)
    shared = save["shared_flags"]
    if not isinstance(shared, list) or not all(isinstance(f, str) and SHARED_REF_RE.match(f) for f in shared) \
            or len(set(shared)) != len(shared):
        raise SaveError(f"{where}: shared_flags must be a list of distinct <zone_id>/<flag> names")
    if BAG_KEY in save:
        try:
            check_bag(save[BAG_KEY])
        except ValueError as failure:
            raise SaveError(f"{where}: {failure}") from None


def _validate_v2(save: dict, where: str = WORLD_FILE, unread=()) -> None:
    """The v2 save checked whole, as one object (the single-file layout, or what `read` makes of the index and its zone
    files, all but those of the zones `unread`): SaveError naming the rule, never quoting a value of the file."""
    if not isinstance(save, dict) or set(save) - {BAG_KEY} != V2_KEYS:
        raise SaveError(f"{where} is not a save of this format (the-seed/save/v2: schema, pack, current_zone, "
                        "shared_flags, zones)")
    zones = save["zones"]
    if not isinstance(zones, dict):
        raise SaveError(f"{where}: zones must be a non-empty mapping of zone id to its save")
    _check_top(save, where, [*zones, *unread])
    for entry in zones.values():
        _validate_zone_entry(entry, where)
    if committed_turns(save) > MAX_SAVE_TURN:
        raise SaveError(f"{where}: the turns of all the zones must add up to at most {MAX_SAVE_TURN}")
    flags = _zone_flags(zones)
    for ref in save["shared_flags"]:
        zid, _, flag = ref.partition("/")
        if flag not in flags.get(zid, ()):
            raise SaveError(f"{where}: a shared flag is not established in its zone's snapshot")


def _validate_index(index) -> None:
    """index.json checked whole (the zone files are checked as they are read)."""
    if not isinstance(index, dict) or set(index) - {BAG_KEY} != V2_KEYS:
        raise SaveError(f"{INDEX_FILE} is not a save of this format (the-seed/save/v2: schema, pack, current_zone, "
                        "shared_flags, zones)")
    zones = index["zones"]
    if not isinstance(zones, dict):
        raise SaveError(f"{INDEX_FILE}: zones must be a non-empty mapping of zone id to its file")
    _check_top(index, INDEX_FILE, list(zones))
    files = set()
    for entry in zones.values():
        if not isinstance(entry, dict) or set(entry) != INDEX_ZONE_KEYS or not isinstance(entry["file"], str) \
                or not ZONE_FILE_RE.match(entry["file"]) or not isinstance(entry["sha256"], str) \
                or not DIGEST_RE.match(entry["sha256"]):
            raise SaveError(f"{INDEX_FILE}: each zone must be {{\"file\": \"zones/<hex>.json\", \"sha256\": "
                            "\"sha256:<hex>\", \"turn\": <turn>}")
        _check_turn(entry["turn"], INDEX_FILE)
        if entry["file"] in files:
            raise SaveError(f"{INDEX_FILE}: two zones point to one file")
        files.add(entry["file"])
    if sum(entry["turn"] for entry in zones.values()) > MAX_SAVE_TURN:
        raise SaveError(f"{INDEX_FILE}: the turns of all the zones must add up to at most {MAX_SAVE_TURN}")


def _there(root: SaveRoot, rel: str) -> str | None:
    """What is at `rel` (`SaveRoot.look`); SaveError when it cannot be told: a save that cannot be seen is not taken for one
    that is not there, and written over."""
    try:
        return root.look(rel)
    except OSError as failure:
        raise SaveError(f"whether the save holds {rel} cannot be told ({failure.strerror or type(failure).__name__}): nothing "
                        "is read or written") from None


def _has_memory(root: SaveRoot) -> bool:
    kind = _there(root, "memory")
    if kind not in (None, "dir"):
        raise SaveError("memory must be a directory, not a link or a file")
    return kind == "dir"


def _digest(data: bytes) -> str:
    return "sha256:" + hashlib.sha256(data).hexdigest()


def _parse(data: bytes):
    """One strict JSON value of `data` (no repeated key, no NaN, nesting bounded), or None."""
    try:
        text = data.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("nesting is too deep")
        return json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json)
    except (UnicodeDecodeError, ValueError, RecursionError):
        return None


def _encode(value) -> bytes:
    """`value` as the UTF-8 JSON a save file holds; SaveError when it cannot be (text that is not valid Unicode)."""
    try:
        return (json.dumps(value, ensure_ascii=False, indent=1, allow_nan=False) + "\n").encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError, RecursionError) as failure:
        why = type(failure).__name__
    raise SaveError(f"the save cannot be written as UTF-8 JSON ({why}): it was not written (the last one stays)")


def _without_bag(snapshot: dict) -> tuple[dict, dict | None]:
    """(a world snapshot without what the player has, that or None)."""
    living = dict(snapshot.get(LIVING, {}))
    bag = living.pop(BAG_KEY, None)
    return (snapshot if bag is None else {**{key: value for key, value in snapshot.items() if key != LIVING}, **({LIVING: living} if living else {})}), bag


def _bag_now(world, bag: dict | None, zones: dict, *, unread: bool = False, manifest: dict | None = None) -> dict | None:
    """The bag of a save (None: it is from before anybody kept count) as the pack is now (`theseed.world.bag.caught_up`), by the flags of the
    zones it holds; None in a world that keeps no count. Load the whole pack for an unsettled trade here or flags elsewhere:
    another zone may have given what several trades still ask for."""
    if world.zone.items is None:
        return bag
    if unread or any(not isinstance(entry["world"].get("flags"), list) for entry in zones.values()):
        return opening(world.zone) if bag is None else bag
    flags = _zone_flags(zones)
    mine = zone_id_of(world)
    known = {mine: world.zone, **{zid: other.zone for zid, other in world.pack_worlds.items()}}
    if any(flags.values()) and len(known) == 1:
        elsewhere = any(held for zid, held in flags.items() if zid != mine)
        if bag is None or elsewhere or pending_trades(known, flags, set(bag["once"])):
            try:
                checked, _ = zones_of_pack(world.zone.root, [], solo=world.zone)
                if "" in checked and "" in zones:
                    saved = _zone_dir_of_lock(zones[""].get("pack", {}), manifest)
                    if saved != checked[""].path.relative_to(checked[""].root).as_posix():
                        return opening(world.zone) if bag is None else bag
                if mine:
                    known.update((zid, zone) for zid, zone in checked.items() if zid != mine)
                elif "" in checked:
                    known = checked
                else:
                    return opening(world.zone) if bag is None else bag
            except (PackZonesError, SystemExit, OSError):
                return opening(world.zone) if bag is None else bag
    if bag and "daily" in bag:
        bag = remember_night(bag, known, _zone_minutes(zones))

    def fights():
        # Only the zone being resumed has had its snapshot checked.
        for zid, entry in zones.items():
            living = entry["world"].get(LIVING)
            if isinstance(living, dict) and "fight" in living:
                with contextlib.suppress(ValueError):
                    check_fight(living["fight"])
                    yield zid, living["fight"]

    def events():
        for zid, entry in zones.items():
            snapshot = entry["world"]
            minute, living = snapshot.get("minute"), snapshot.get(LIVING, {})
            if isinstance(living, dict) and type(minute) is int and 0 <= minute <= MAX_NUMBER:
                yield zid, (minute, {key: living[key] for key in ("event", "past", "counted") if key in living})
            elif "turn" in entry or "minute" in snapshot or LIVING in snapshot:
                # A save entry always has a turn; a flags-only view supplies no snapshot to check.
                yield zid, None

    return caught_up(bag, known, flags, flags, fights=fights(), events=events())


def _hand_over_zones(world, data: dict, zid: str) -> None:
    """Give `world` what the save holds of its other zones (each zone's snapshot flags, `World.zone_flags`): a pair of
    the pack that names another zone's world flag (`World.join_pack`) is checked against it, so a commit here never
    makes the save hold two world-layer flags of two zones that exclude each other."""
    if not hasattr(world, "zone_flags"):
        return
    world.zone_flags = {key: {f for f in entry["world"].get("flags", ()) if isinstance(f, str)}
                        for key, entry in data["zones"].items()
                        if key != zid and isinstance(entry["world"].get("flags"), list)}


class SaveLease:
    """One session's hold on one save (`theseed.fs.Lease`), its own from the moment it is made: what the session goes on from is
    the save on disk, and it alone writes there, until another takes the save over, a write is in doubt, or the root is closed
    (`Session.standing`). `mark` is the digest of the save's commit point as the session read or wrote it (None: there was no
    save), `turn` its commit point and `clocks` its clocks; `played` is how many turns the session's zone had by then, and `back` how
    many its memory counted, which it is held to. `where` is the directory.

    What is made under it is made one at a time (`using`): a turn's commit, a write of the save, whole, by whatever SaveGame."""

    def __init__(self, base: SaveRoot, lease: Lease, session):
        self.base, self.lease, self.session = base, lease, session
        self.root = base.leased(lease)                # what this hold writes through
        self.where = base.identity()
        self.mark: str | None = None
        self.turn: int | None = None
        self.clocks: dict = {}
        self.played = self.back = 0
        #: the session as it was then (`Session.kept`), in a world that keeps count of what a player has: what a write that fails goes
        #: back to
        self.kept: dict | None = None
        #: why it is over though its lease may not be yet: the save on disk has to be read again
        self.stopped: str | None = None
        self._busy = threading.RLock()

    def refusal(self) -> str | None:
        """Why the calling thread may change nothing by it now, or None (`theseed.fs.Lease.refusal`)."""
        return self.stopped or self.lease.refusal()

    @property
    def closed(self) -> bool:
        """Whether it is over because its root was closed, or the session let go of it, and not because the save is another's or its
        state is not known."""
        return self.stopped is None and self.lease.closed

    def is_of(self, mark: str | None, where: tuple | None) -> bool:
        """Whether the save with this commit point in this directory is the one it was held of, as it was left: wherever it was moved
        to, but one that was never written is known by its directory alone."""
        return self.mark == mark and (mark is not None or self.where == where)

    @contextlib.contextmanager
    def using(self):
        """One change, made whole, and no other beside it. `theseed.fs.LeaseEnded` once the hold is over."""
        with self.lease.using(), self._busy:
            if self.stopped is not None:
                raise LeaseEnded(self.stopped)
            yield self

    def end(self, why: str, *, closed: bool = False) -> None:
        self.lease.end(why, closed=closed)

    def is_behind(self, turn: int, memory_turn: int) -> bool:
        """Whether a session with so many turns, in its zone and as its memory counts them, is of before the save's commit point."""
        return self.turn is not None and (turn < self.played or memory_turn < self.back)

    def confirmed(self, mark: str | None, turn: int, clocks: dict, session) -> None:
        """The save on disk is this, and the session goes on from it."""
        self.mark, self.turn, self.clocks = mark, turn, clocks
        self.played, self.back = session.turn, session.memory_turn_base + session.turn
        self.kept = session.kept() if session.world.zone.items is not None else None


class _Found(NamedTuple):
    """A save as it was read off the disk, and all that a write of it has to know: `mark` is the digest of the very bytes of its
    commit point, `legacy` the world.json of an earlier layout (v1, or the single-file v2) and the file it is kept as once a write
    has replaced it with the index (None: it was an index already), `files` the zone files the index points to, zone id ->
    (file, sha256). `data` is None when there is no save."""

    data: dict | None
    mark: str | None
    legacy: tuple[bytes, str] | None
    files: dict[str, tuple[str, str]]


def _of_an_open_root(ask):
    """`ask` (a method of a SaveGame), SaveError when the root is closed while it goes on, whatever failed for it first."""
    @functools.wraps(ask)
    def asked(self, *args, **options):
        try:
            return ask(self, *args, **options)
        except SaveError:
            raise
        except (ValueError, TypeError):
            if not self.root.closed:
                raise
        raise SaveError(ROOT_CLOSED)
    return asked


class SaveGame:
    """The save of one directory: `exists()`, `read()`, `start(session)`, `resume(session, lock, ...)`, `write(session, lock)`,
    `reopen(session)`. `root` is the save directory as a SaveRoot (it is not closed here). `max_bytes` overrides the size a save
    is written and read back to (default MAX_SAVE_BYTES).

    A session has a save by `start` (a directory that holds none) or `resume` (one that holds one), and by nothing else; from then
    on it is the only one that writes there, and that changes the memory kept there (`Session.standing` says what each may do and
    when). With `lock_save` (the default) these take the save's exclusive lock (`SAVE_LOCK`, through `SaveRoot.take_lease`), which
    is held until the root closes, so no other process has the save (RFC-0002 §2.6); in this one the session that resumes last has
    it, and the one before is over. A host asks `exists()` once it holds the lock (`hold`), or another session may begin or end
    between the two. A preview that only reads sets `lock_save` False: it takes no lock, writes nothing, and what it resumed is
    only shown."""

    def __init__(self, root: SaveRoot, *, max_bytes: int | None = None, lock_save: bool = True):
        self.root = root.base                         # (a memory store that is held has it as its holder does)
        self.max_bytes = max_bytes
        self.lock_save = lock_save
        #: the hold on the save this game took (for nobody yet: `hold`), or last wrote by, or None
        self._held: SaveLease | None = None
        self._giving = threading.RLock()              # one session at a time is given what `hold` took

    def _limit(self) -> int:
        return MAX_SAVE_BYTES if self.max_bytes is None else self.max_bytes

    @property
    def turn(self) -> int | None:
        """The commit point of the save on disk (`committed_turns`: the turns of all its zones), as this game last resumed,
        began or wrote it."""
        return self._held.turn if self._held is not None else None

    @property
    def unknown(self) -> bool:
        """Whether the last write by this very game ended as SaveCommitUnknown (or left a memory that could not be brought back):
        nothing more is written, nor played, until `resume` read the disk. (A host that makes a game for each write asks the
        session: `Session.standing` is "over".)"""
        return self._held is not None and self._held.stopped is not None

    @_of_an_open_root
    def hold(self) -> None:
        """Take the save directory's exclusive lock (`SAVE_LOCK`) and hold it, for no session yet, until `root` closes; SaveError
        while a session has the save, of this game or another (RFC-0002 §2.6: it is in use). What `exists()` says from then on
        stays true. Whoever begins, resumes or reopens the save on this root, by whatever SaveGame, is given what is held. A game
        whose session lost the save does not get it back this way: what that holds may be older than what the other wrote since.
        It resumes from disk."""
        if not self.lock_save:
            return
        with self._giving:
            held = self._held
            if held is not None and held.session is None and held.lease.open:
                return
            if held is not None and held.session is not None and held.refusal() is not None and not held.closed:
                raise SaveError(held.refusal())
            self._held = SaveLease(self.root, self._lease(None, idle=True)[0], None)

    def _lease(self, instead: str | None, ask=lambda _before: None, **options) -> tuple[Lease, object]:
        """`SaveRoot.hand_over` of the save: a lease of it, and what `ask` said. SaveError when it is not to be had."""
        if self.root.closed:
            raise SaveError(ROOT_CLOSED)
        try:
            return self.root.hand_over(SAVE_LOCK, ask, timeout=LOCK_WAIT, instead=instead, **options)
        except LeaseHeld:
            raise SaveError(IN_USE) from None
        except LeaseEnded as over:
            raise SaveError(str(over)) from None
        except TimeoutError:
            raise SaveError(f"the save is in use by another session (its lock was not given within {LOCK_WAIT:g} "
                            "seconds)") from None
        except OSError as failure:
            raise SaveError(f"the save's lock cannot be taken ({failure.strerror or type(failure).__name__}): this process must be "
                            "able to write in the save directory") from None

    def _taken(self, session, judge, *, put_out: bool = True) -> tuple[SaveLease | None, object]:
        """(the hold `session` has the save by from now on, a new one and its alone, what `judge` said). `judge` refuses by raising,
        and then nothing changes, whoever has the save on this root: it is asked while they wait and write nothing, and they are
        over once it is content. Without `put_out` that is SaveError while any session has the save. None for a game that only
        reads: what it resumes never writes."""
        if not self.lock_save:
            return None, judge()

        def ask(_before):
            self._check_kept_memory()
            try:
                return judge()
            except (TimeoutError, OSError) as failure:
                raise SaveError(f"the save cannot be read ({failure.strerror or type(failure).__name__})") from None
        with self._giving:
            own = session.lease
            lease, judged = self._lease(TAKEN_OVER if put_out else None, ask, mine=own.lease if own is not None else None)
            self._held = held = SaveLease(self.root, lease, session)
            return held, judged

    def _check_kept_memory(self) -> None:
        """SaveError when what is still owed to the memory kept with the save cannot be told: nobody could bring it back."""
        if _has_memory(self.root):
            try:
                SqliteStore(self.root, read_only=True).close()
            except MemoryRuleError as failure:
                raise SaveError(f"the memory kept with the save cannot be brought back to it: {failure}") from None

    @contextlib.contextmanager
    def _opening(self, session, held: SaveLease | None, what: str):
        """The block that sets `session`, and the memory kept with the save, to what the save holds; nobody has the save before it is
        left. What stops it before the session itself was changed (`changed` of what the block is given, set by it) leaves the
        session as it was, without the save, as if it had let go of it: it may be asked again. After that the session is over,
        however far it came, for what it holds, or its NPCs remember, may be of what never happened."""
        was = session.lease, session.memory_turn_base, session.shown_only, session.home
        session.lease, session.shown_only, session.home = held, held is None, self.root.identity()
        state = SimpleNamespace(changed=False)
        try:
            with held.using() if held is not None else contextlib.nullcontext():
                yield state
        except BaseException as failure:
            if held is None:
                held = SaveLease(self.root, Lease(), session)
            held.stopped = held.refusal() or NOT_BEGUN
            held.end(NOT_BEGUN)
            if self._held is held:
                self._held = None                     # (`hold` takes the save again)
            taken = isinstance(failure, LeaseEnded) and was[0] is not None and not held.lease.closed
            if state.changed or taken:            # (of two who asked at once: it is the other's, and this one's no more)
                session.lease, session.shown_only = held, False
            else:
                session.lease, session.memory_turn_base, session.shown_only, session.home = was
            if isinstance(failure, (ReturnNotKept, LeaseEnded)):
                raise SaveError(f"{what}: {failure}") from None
            raise

    def _check_memory(self, session) -> None:
        """SaveError unless the session's memory is one to play this save with, or, for a game that only reads it, to show it with:
        whoever begins, resumes or reopens a save comes by here. One that only reads the save would take away, bringing a memory it
        can write back to it, what the session that plays the save has just recorded; one that plays, with a memory it can only
        read, would bring nothing back and record nothing, and nobody would know; and a memory of another directory knows nothing
        of this save's commit point."""
        memory = session.memory
        if memory is None:
            return
        read_only = getattr(memory, "read_only", False)
        if not self.lock_save and not read_only:
            raise SaveError("this save was opened to be read only: its memory must be too, and say so (`read_only`: "
                            "SqliteStore(..., read_only=True))")
        if self.lock_save and read_only:
            raise SaveError("this save is played: a memory that is read only remembers nothing of it, and is not brought back to "
                            "it (open the store to be written, or play without one)")
        place = getattr(memory, "place", None)
        if isinstance(place, SaveRoot) and place.closed:
            raise SaveError("the session's memory was closed: it is given the one that is open now first (session.memory = "
                            "SqliteStore(...))")
        if isinstance(place, SaveRoot) and not self._is_here(place):
            raise SaveError("the session's memory is kept in another directory than the save: the two are one, and only one of them "
                            "would be brought back to the other")

    def _is_here(self, place: SaveRoot) -> bool:
        try:
            return self.root.same_directory(place)
        except OSError as failure:
            raise SaveError(f"whether the memory is this save's cannot be told ({failure.strerror or type(failure).__name__})") from None

    def _settle_memory(self, session, held: SaveLease | None, turn: int, clocks: dict) -> list[str]:
        """The memory this save itself keeps (`memory/`) holds nothing past `turn`, the save's commit point, before a turn is played
        on it, though the session plays without a memory, or with another: what was recorded and never saved would be remembered
        by whoever plays with it next, once the save had gone that far. The session's own memory, when that is the one, is only
        given to it here (`Session.rewind_memory` brings it back). The notes of it."""
        memory = session.memory
        if held is None:
            return []
        if hasattr(memory, "hold_by"):
            try:
                memory.hold_by(held.lease)
            except MemoryRuleError as failure:
                raise SaveError(f"the session's memory cannot be used: {failure}") from None
        if memory is not None and isinstance(getattr(memory, "place", None), SaveRoot) \
                or not _has_memory(self.root):
            return []
        policy = TierPolicy()
        policy.add_zone(session.world.zone)
        try:
            store = SqliteStore(held.root, policy=policy)
        except MemoryRuleError as failure:
            raise SaveError(f"the memory kept with the save cannot be brought back to it: {failure}") from None
        try:
            gone = store.discard_after(turn, half_life=session.memory_pace.half_life(session.world.cycle_minutes()), **clocks)
        except ReturnNotKept:
            raise
        except Exception as failure:                  # (written down, and done before that memory is used again: `SqliteStore`)
            return [f"（記憶：存檔自己的記憶有一部分還沒有退回存檔（{type(failure).__name__}），下次使用前會再退一次）"]
        finally:
            store.close()
        return [f"（記憶：存檔自己的記憶裡，比存檔新的 {gone} 筆已丟棄：存檔是第 {turn} 回合）"] if gone else []

    @_of_an_open_root
    def exists(self) -> bool:
        """Whether there is a save; SaveError when that cannot be told."""
        return _there(self.root, INDEX_FILE) is not None or _there(self.root, WORLD_FILE) is not None

    @_of_an_open_root
    def saved_turn(self) -> int | None:
        """The commit point of the save on disk (`committed_turns`, the turns of all its zones): as this game last
        resumed, began or wrote it, else as world.json says (0 when there is none, None when it cannot be read)."""
        if self.turn is not None:
            return self.turn
        try:
            return committed_turns(self.read()) if self.exists() else 0
        except SaveError:
            return None

    @_of_an_open_root
    def start(self, session) -> list[str]:
        """Begin a new save with `session`, in a directory that holds none (SaveError otherwise, and nothing changes: a save that is
        there is resumed). It is asked once the lock is held, so nobody made one meanwhile. A session that never had a save begins it
        as it is, whatever was played; one that is over (`Session.standing`: its first write ended in doubt, and the disk now says
        that nothing was saved) begins again from what it was before anything was played. A session is of one save as long as it
        lasts: one that has another begins none, nor does one that is only shown, or that holds a shared flag another zone
        established, which the new save would not hold.

        Nothing is committed yet: whatever the memory kept in the directory holds (of a game whose world was never saved) is
        discarded, whether the session plays with that memory or not; the notes of that. In a pack that declares `shared_flags`
        the session's world is made to know the pairs of every zone, as `resume` does; SaveError when the pack cannot be loaded
        whole."""
        with session.alone:
            return self._start(session)

    def _start(self, session) -> list[str]:
        if session.shown_only and self.lock_save:
            raise SaveError("this session was resumed only to be shown: another begins a save of its own")
        over = session.standing() == "over"
        self._check_own(session)
        if session.lease is not None and not over:
            raise SaveError("this session has begun its save already: it is written, or, once its root was closed, reopened")
        self._check_memory(session)
        zid = zone_id_of(session.world)
        others = [] if over else sorted(ref for ref in session.world.shared_flags if ref.partition("/")[0] != zid)

        def judge() -> list[str]:
            if self.exists():
                raise SaveError("a save is already there: it is resumed, never begun again")
            if others:
                raise SaveError(f"the session holds what another zone established ({others[0]}), and a new save holds this zone "
                                "alone")
            return _join_the_pack(session.world)
        held, warnings = self._taken(session, judge)
        with self._opening(session, held, "the save is not begun") as opening:
            notes = self._settle_memory(session, held, 0, {})
            # (a session whose memory stays does not play before this was done, and then it is done again)
            opening.changed = over or session.memory is not None and not session.keeps
            if over:
                notes += session.resume(session.unplayed, 0, None, shared_flags=())
                session.world.zone_flags = {}
            if session.keeps:                         # a memory that stays counts the turns as the save does, and none is saved
                session.memory_turn_base = 0
            notes += session.rewind_memory(0 if session.keeps else session.memory_turn_base + session.turn)
            session.save_opened()
            if held is not None:
                held.confirmed(None, 0, {}, session)
        return warnings + notes

    @_of_an_open_root
    def reopen(self, session) -> list[str]:
        """Go on with the save of this session once its root was closed (`Session.standing`: "closed"). What it holds stays, its dialogue too; the save must be as it left it, with nobody else on it, or it is
        SaveError and nothing changes (it is resumed instead). A session whose memory stays on disk is given it anew first
        (`session.memory = SqliteStore(...)`, on the root that was opened). The memory kept with the save goes back to what the
        save holds, as whenever a save is taken: what was played since the last write is played, and its NPCs do not remember it
        (save before the root is closed). The notes of that. `write` does this by itself."""
        with session.alone:
            return self._reopen(session)

    def _reopen(self, session) -> list[str]:
        if not self.lock_save:
            raise SaveError("this save was opened to be read only: it is not played")
        lease = session.lease
        if session.shown_only or lease is None or lease.session is not session:
            raise SaveError(session.halted or OWES_A_SAVE)
        self._check_own(session)
        why = lease.refusal()
        if why is None:
            self._held = lease
            return []
        if not lease.closed:
            raise SaveError(why)
        if lease.is_behind(session.turn, session.memory_turn_base + session.turn):
            raise SaveError(BEHIND)
        self._check_memory(session)

        def judge() -> None:
            if not lease.is_of(self._found(session.world).mark, self.root.identity()):
                raise SaveError(NOT_THE_SAME)
        held, _ = self._taken(session, judge, put_out=False)
        with self._opening(session, held, "the save is not reopened"):
            if session.keeps:                         # (a memory that stays counts the turns as the save does: those of its other
                session.memory_turn_base = lease.turn - lease.played if lease.mark is not None else 0              # zones first)
            held.confirmed(lease.mark, lease.turn, lease.clocks, session)
            held.played, held.back = lease.played, lease.turn if session.keeps else lease.back
            held.kept = lease.kept                    # (what was played since the last write is not written yet)
            notes = self._settle_memory(session, held, lease.turn, lease.clocks)
            if session.keeps:
                notes += session.rewind_memory(lease.turn, **lease.clocks)
        return notes

    def _check_own(self, session) -> None:
        """SaveError when the session is of a save in another directory, or has it by another root."""
        lease, home = session.lease, session.home
        if self.root.closed:
            raise SaveError(ROOT_CLOSED)
        if lease is not None and lease.lease.open and lease.base is not self.root and home == self.root.identity():
            raise SaveError(OTHER_ROOT)
        if home is None or (here := self.root.identity()) is None or here == home:
            return
        # the very save, moved or put back from a copy somewhere else, once it is closed here: which of two copies was moved
        # nobody can tell, and the session goes on in the one it is given
        if lease is None or not lease.closed or lease.mark is None or self._mark() != lease.mark:
            raise SaveError(ONE_SAVE)

    def _mark(self) -> str | None:
        """The digest of the commit point that is here, None when there is none, or it cannot be read."""
        for name in (INDEX_FILE, WORLD_FILE):
            try:
                return _digest(self.root.read_bytes(name, limit=self._limit()))
            except OSError:
                continue
        return None

    def _writer(self, session) -> tuple[SaveLease, list[str]]:
        """(the hold `session` is written by, the notes of getting it): the one it has here, or, of a save it let go of, a new one
        (`reopen`). SaveError for any other session, and nothing changes."""
        if not self.lock_save:
            raise SaveError("this save was opened to be read only: it is not written")
        if session.shown_only:
            raise SaveError("this session was resumed to be shown, by a game that only reads the save: it is not written (it is "
                            "resumed again, from disk, by one that may)")
        held, notes = session.lease, []
        if held is None or held.session is not session:
            raise SaveError(OWES_A_SAVE)
        if held.refusal() is not None or held.base is not self.root:
            notes = self.reopen(session)
            held = session.lease
        self._held = held
        return held, notes

    @_of_an_open_root
    def read(self) -> dict:
        """The save, checked (SaveError otherwise), always as one v2 object (see the module docstring): the index and the
        zone files it points to, each zone file checked against the index's `sha256`; without an index, the
        world.json of an earlier layout (a v1 save wrapped as one zone, its shared_flags empty, or a v2 save of the
        single-file layout), whose bytes are kept for the backup the first write makes."""
        return self._load(None).data

    @_of_an_open_root
    def place(self) -> tuple[str, str | None]:
        """(the zone the save was last played in, the path below the pack root of the manifest it was played with, or None when no
        lock names one): off the index alone, and the file of that zone only when the index does not say the manifest, so
        no other zone's file, whatever became of it, is looked at. SaveError when they cannot be read."""
        if _there(self.root, INDEX_FILE) is None:
            data = self.read()
            current, top, entry = data["current_zone"], data["pack"], data["zones"].get(data["current_zone"])
        else:
            index = self._index()[0]
            current, top, entry = index["current_zone"], index["pack"], None
            if manifest_of(top) is None:
                entry = self._read_zone(current, index["zones"][current], self._limit())
        return current, manifest_of(top) or (manifest_of(entry["pack"]) if entry is not None else None)

    @_of_an_open_root
    def read_for(self, world) -> dict:
        """`read`, for playing the zone of `world` alone. In a pack that shares no flags its zones have nothing to do with
        one another (RFC-0002 §2.4): one whose file cannot be read, or is not what the index says, stops neither this
        zone's resume nor its write. It stays where the index has it and is named, with what the index says of it, under
        `UNREAD`, not among the zones. The zone played, and one a shared flag of the index is of, are needed as ever."""
        return self._load(self._alone(world)).data

    @staticmethod
    def _alone(world) -> str | None:
        return zone_id_of(world) if not world.shared_declared else None

    def _load(self, alone: str | None) -> _Found:
        """The save, off the index or the world.json of an earlier layout. What tells it from any other (`_Found.mark`) is part of
        what was read, never asked of the disk again."""
        if _there(self.root, INDEX_FILE) is not None:
            return self._read_index(alone)
        try:
            data = self.root.read_bytes(WORLD_FILE, limit=self._limit())
        except OSError as failure:
            raise SaveError(f"{WORLD_FILE} cannot be read ({failure.strerror or type(failure).__name__})") from None
        save = _parse(data)
        if not isinstance(save, dict):
            raise SaveError(f"{WORLD_FILE} is not a save of this format (one JSON object)")
        if save.get("index") == INDEX_FILE:
            raise SaveError(f"the save is in {INDEX_FILE}, as {WORLD_FILE} says, and it is not there: put the whole save back from a "
                            "backup")
        if save.get("schema") == SAVE_SCHEMA_V1:
            wrapped = _from_v1(save)
            return _Found(wrapped, _digest(data), (data, V1_BACKUP_FILE), {})
        if save.get("schema") != SAVE_SCHEMA:
            raise SaveError(f"{WORLD_FILE} is not a {SAVE_SCHEMA} or {SAVE_SCHEMA_V1} save")
        _validate_v2(save)
        return _Found(save, _digest(data), (data, V2_BACKUP_FILE), {})

    def _index(self) -> tuple[dict, bytes]:
        """index.json, checked, and its bytes."""
        try:
            raw = self.root.read_bytes(INDEX_FILE, limit=self._limit())
        except OSError as failure:
            raise SaveError(f"{INDEX_FILE} cannot be read ({failure.strerror or type(failure).__name__})") from None
        index = _parse(raw)
        if not isinstance(index, dict):
            raise SaveError(f"{INDEX_FILE} is not a save of this format (one JSON object)")
        if index.get("schema") != SAVE_SCHEMA:
            raise SaveError(f"{INDEX_FILE} is not a {SAVE_SCHEMA} save")
        _validate_index(index)
        return index, raw

    def _read_index(self, alone: str | None = None) -> _Found:
        index, raw = self._index()
        try:
            return self._indexed_snapshot(index, raw, alone)
        except SaveError:
            if self.lock_save:
                raise
            # An autosave can retire a zone file between a preview's index and zone reads.
            newer, current = self._index()
            if current == raw:
                raise
        return self._indexed_snapshot(newer, current, alone)

    def _indexed_snapshot(self, index: dict, raw: bytes, alone: str | None) -> _Found:
        limit = self._limit()
        zones, files, unread = {}, {}, {}
        needed = set(index["zones"]) if alone is None else {alone, *(ref.partition("/")[0] for ref in index["shared_flags"])}
        for zid, ref in index["zones"].items():
            files[zid] = (ref["file"], ref["sha256"])
            try:
                zones[zid] = self._read_zone(zid, ref, limit)
            except SaveError:
                if zid in needed:
                    raise
                unread[zid] = ref
        save = {"schema": SAVE_SCHEMA, "pack": index["pack"], "current_zone": index["current_zone"],
                "elapsed_minutes": index["elapsed_minutes"], "shared_flags": index["shared_flags"], "zones": zones,
                **({BAG_KEY: index[BAG_KEY]} if BAG_KEY in index else {})}
        _validate_v2(save, INDEX_FILE, unread=unread)
        return _Found({**save, UNREAD: unread} if unread else save, _digest(raw), None, files)

    def _read_zone(self, zid: str, ref: dict, limit: int) -> dict:
        """The entry of one zone, off the file the index points to, checked; SaveError naming the zone."""
        label = f"zone {zid!r}"
        try:
            data = self.root.read_bytes(ref["file"], limit=limit)
        except OSError as failure:
            raise SaveError(f"{INDEX_FILE}: the file of {label} cannot be read "
                            f"({failure.strerror or type(failure).__name__}): it is not resumed") from None
        if _digest(data) != ref["sha256"]:
            raise SaveError(f"{INDEX_FILE}: the file of {label} does not match its sha256: it is not resumed")
        doc = _parse(data)
        where = f"the file of {label}"
        if not isinstance(doc, dict) or set(doc) - {DAY_KEY} != ZONE_FILE_KEYS or doc["schema"] != ZONE_SCHEMA:
            raise SaveError(f"{where} is not a {ZONE_SCHEMA} save (schema, zone_id, pack, world, turn, {DAY_KEY})")
        if doc["zone_id"] != zid or doc["turn"] != ref["turn"]:
            raise SaveError(f"{where} is not the zone or the turn the index names")
        entry = {"pack": doc["pack"], "world": doc["world"], "turn": doc["turn"]}
        if DAY_KEY in doc:
            entry[DAY_KEY] = doc[DAY_KEY]
        _validate_zone_entry(entry, where)
        return entry

    def _found(self, world) -> _Found:
        """The save on disk as `read_for` gives it for the zone of `world`, or the `_Found` of none."""
        if _there(self.root, INDEX_FILE) is None and _there(self.root, WORLD_FILE) != "file":
            return _Found(None, None, None, {})    # no save, or not a regular file: the write itself refuses it
        return self._load(self._alone(world))

    @_of_an_open_root
    def write(self, session, lock: dict) -> list[str]:
        """Write the session's zone (its world's snapshot, turn count and consolidated day) into the save with `lock`:
        the top-level pack lock is the manifest's, the zone's own lock everything the load read, the manifest included
        (a zone of an older save whose lock lacks the manifest gets the one the top-level lock held, before that lock
        changes); the zone becomes `current_zone` and the shared flag list is the session's world's. Written
        atomically as one JSON object. A save
        that would be larger than `read` reads back (max_bytes), or that cannot be written as UTF-8 JSON (text that is
        not valid Unicode), or that would hold both flags of an exclusive pair (no zone would resume it: `resume`),
        raises SaveError, and the last save stays as it was. The first write over a v1 save writes
        the v1 bytes to world.v1.json first. The world save is the commit point of memory: when it is not written,
        whatever the session's memory holds of a turn later than the save on disk (`saved_turn`) is discarded
        (`Session.rewind_memory`, at that save's clocks), and the failure is raised as it was, the notes of that added to
        it (`add_note`). In a world that keeps count of what a player has (`items.yaml`) the session goes back to that save too
        (`Session.go_back`, the note NOT_KEPT): what was bought in a turn that is in no save is nobody's. In any other it goes on
        as it is, and the next write holds what this one did not.
        An index replacement that raises is a SaveCommitUnknown: whether the save on disk is the old one or the new
        one is unknown; memory is brought back to the last confirmed commit, and neither is this session written nor does
        it play (`Session.standing`: "over") until `resume` read the save from disk (RFC-0002 §2.6).

        It is written by the session that has the save (`start`, `resume`), and by no other: SaveError, and nothing changes, the
        memory included. One whose root was closed takes it again first, as `reopen` does, whose notes are returned. So is one refused whose save on disk is not the one it goes on from: something
        that takes no lock put another there. All of a write is one step (`SaveLease.using`): of two at once, by whatever
        SaveGame, the second finds what the first wrote."""
        with session.alone:                           # no half of a turn is written
            held, notes = self._writer(session)
            try:
                with held.using():                    # whoever takes the save over meanwhile waits for all of it
                    self._write_or_go_back(session, lock, held)
            except LeaseEnded as over:
                raise SaveError(str(over)) from None
            finally:
                if held.stopped is not None:
                    held.end(held.stopped)
            return notes

    def _write_or_go_back(self, session, lock: dict, held: SaveLease) -> None:
        """`write`, the save held: written and confirmed, or the memory brought back to the save that stays."""
        over = IN_DOUBT                               # an interrupt may stop either the write or its rollback
        try:
            written = self._write(session, lock, held)
            held.confirmed(*written, session)
            over = None
        except Exception as failure:
            try:                                      # to the last point that was confirmed, never as the disk says
                for note in session.rewind_memory(held.back, **held.clocks):
                    failure.add_note(note)
                if not isinstance(failure, SaveCommitUnknown):
                    over = None
            except ReturnNotKept as owed:             # a turn played now could make the next start remember what never was
                over = f"{owed}: the save is resumed from disk before play goes on"
                failure.add_note(f"（記憶：{owed}）")
            if over is None and held.kept is not None:       # what was dealt since is in no save: nobody may go on with it
                session.go_back(held.kept)
                failure.add_note(NOT_KEPT)
            raise
        finally:
            held.stopped = over
        session.saved(session.world.minute)

    def _write(self, session, lock: dict, held: SaveLease) -> tuple[str, int, dict]:
        """Write the save; (the digest of its commit point, the turns it holds: `committed_turns`, its clocks), all of them of what
        was written, so that nothing is asked of the disk once it is. The zones that changed (the
        session's, and an older zone whose lock is given the manifest it was confirmed against; every zone of a save
        of an earlier layout) are written to zone files of new names, then index.json is replaced (the commit), then
        the files the index no longer points to are removed (and world.json of an earlier layout, kept as its
        backup, says where the save is now)."""
        index_bytes, payloads, files, legacy, data, unread, first_bag = self._prepared(session, lock, held.mark)
        limit = self._limit()
        if legacy is not None:                    # kept before anything replaces it
            _keep_backup(held.root, *legacy)
        for key in sorted(payloads):
            held.root.write_atomic(*payloads[key])
        had_index = _there(self.root, INDEX_FILE) == "file"
        try:
            held.root.write_atomic(INDEX_FILE, index_bytes)        # the commit
        except Exception as failure:
            verdict = None                    # None: cannot tell; True: the new index is on disk; False: it is not
            try:
                after = self.root.read_bytes(INDEX_FILE, limit=limit)
            except FileNotFoundError:
                after, verdict = None, (False if not had_index else None)
            except Exception:
                after, verdict = None, None
            if after is not None:
                verdict = after == index_bytes
            if verdict is None:
                raise SaveCommitUnknown(f"{INDEX_FILE} could not be replaced ({type(failure).__name__}), and what is "
                                        "on disk cannot be read back: whether this save was written is unknown") from None
            if not verdict:
                raise failure                 # the index on disk is the one before: nothing was committed
            # else: the replace happened before the call failed: the save is the new one
        self._sweep(held.root, {name for name, _ in files.values()}, legacy is not None, limit)
        if first_bag:
            with contextlib.suppress(Exception):     # a logging failure must not roll back a committed save
                logging.getLogger(__name__).warning(
                    "This the-seed/save/v2 index.json now contains bag. Older 0.2.0 builds without bag support "
                    "cannot open it. To downgrade, restore a complete pre-upgrade backup including memory/.")
        return _digest(index_bytes), committed_turns({**data, UNREAD: unread}), _clocks(data)

    def _prepared(self, session, lock: dict, expected: str | None) -> tuple:
        """All that a write of `session` will be, checked whole, and nothing written: (the bytes of the index, the zone files to be
        written, every zone's file as the index names it, the earlier layout to be kept, the save as one object, the zones
        that were not read, whether this is the first index with a bag). SaveError when it may not be, or when the save on disk is another than `expected` says
        (`SaveLease.mark`)."""
        if _there(self.root, INDEX_FILE) not in (None, "file"):
            raise SaveError(f"{INDEX_FILE} is not a regular file: the save was not written")
        current, mark, legacy, files = self._found(session.world)
        if legacy is not None and any(_there(self.root, f"{ZONES_DIR}/{name}") is not None
                                      for name in (WORLD_FILE, INDEX_FILE, SAVE_LOCK)):
            raise SaveError(f"{ZONES_DIR} may hold another save: the save was not written")
        if mark != expected:
            raise SaveError(NOT_THE_SAME)
        zid = zone_id_of(session.world)
        if current is not None and zid == "" and "" in current["zones"]:
            _check_zoneless_zone(current["zones"][""]["pack"], current["pack"], lock)
        shared = sorted(f for f in session.world.shared_flags if isinstance(f, str))
        changed = {zid}
        if current is None:
            data = {"schema": SAVE_SCHEMA, "pack": {"files": {}}, "current_zone": zid, "elapsed_minutes": 0,
                    "shared_flags": [], "zones": {}}
        else:
            data = {key: value for key, value in current.items() if key != UNREAD}
            _check_same_world(current, session.world, lock)
            _check_unread(current, lock)
            manifest = dict(data["pack"]["files"])
            for key, entry in data["zones"].items():    # an older zone lock keeps the manifest it was confirmed against
                if key != zid and manifest and manifest_of(entry["pack"]) is None:
                    entry["pack"] = pack_lock({**entry["pack"]["files"], **manifest})
                    changed.add(key)
        unread = {} if current is None else current.get(UNREAD, {})       # they stay as the index has them
        if legacy is not None:
            changed |= set(data["zones"])                # an earlier layout: every zone gets its file
        data["pack"] = top_pack_lock(lock)
        data["current_zone"] = zid
        data["elapsed_minutes"] = max(data.get("elapsed_minutes", 0), session.elapsed_minutes)
        data["shared_flags"] = shared
        snapshot, bag = _without_bag(session.world.snapshot())
        if bag is not None:
            data[BAG_KEY] = bag
        data["zones"][zid] = {"pack": pack_lock(lock.get("files", {})), "world": snapshot,
                              "turn": session.turn, DAY_KEY: session.consolidated_day}
        if session.went_on:                      # a turn a model wrote was committed here: what was to be told in the next one of
            for key, entry in data["zones"].items():                         # another zone was of the turn before this (`World.finished`)
                living = entry["world"].get(LIVING)
                if key != zid and isinstance(living, dict) and "finished" in living:
                    kept = {name: some for name, some in living.items() if name != "finished"}
                    entry["world"] = {**{name: some for name, some in entry["world"].items() if name != LIVING}, **({LIVING: kept} if kept else {})}
                    changed.add(key)
        flags = _zone_flags(data["zones"])
        for ref in shared:                       # the list and the zone snapshots are written as one consistent whole
            z, _, flag = ref.partition("/")
            if flag not in flags.get(z, ()):
                raise SaveError("the shared flag list and the zone snapshots disagree: it was not written (the last "
                                "one stays)")
        # a session may have begun this save with what was played before: judged with the shared flags a resume would find in
        # the snapshots, whatever list this session carries
        _join_the_pack(session.world)
        conflict = _exclusion_conflict(session.world, data["zones"], shared_now(session.world.shared_declared, data))
        if conflict is not None:
            raise SaveError(f"the save would hold two flags that exclude each other: {conflict[0]} excludes "
                            f"{conflict[1]}: it was not written (the last one stays)")
        try:                                 # what is written is what `read` reads back, never a save it would refuse
            _validate_v2(_parse(_encode(data)), INDEX_FILE, unread=unread)
        except SaveError as failure:
            raise SaveError(f"{failure}: it was not written (the last one stays)") from None
        limit = self._limit()
        payloads: dict[str, tuple[str, bytes]] = {}
        taken = {name for name, _ in files.values()}
        for key in sorted(changed):
            entry = data["zones"][key]
            doc = {"schema": ZONE_SCHEMA, "zone_id": key, "pack": entry["pack"], "world": entry["world"],
                   "turn": entry["turn"]}
            if DAY_KEY in entry:
                doc[DAY_KEY] = entry[DAY_KEY]
            payload = _encode(doc)
            if len(payload) > limit:
                raise SaveError(f"the file of zone {key!r} would be {len(payload)} bytes, and one is read back up to "
                                f"{limit}: it was not written (the last one stays)")
            name = f"{ZONES_DIR}/{secrets.token_hex(16)}.json"
            while name in taken:
                name = f"{ZONES_DIR}/{secrets.token_hex(16)}.json"
            taken.add(name)
            payloads[key] = (name, payload)
            files[key] = (name, _digest(payload))
        index = {"schema": SAVE_SCHEMA, "pack": data["pack"], "current_zone": zid,
                 "elapsed_minutes": data["elapsed_minutes"], "shared_flags": shared, **({BAG_KEY: data[BAG_KEY]} if BAG_KEY in data else {}),
                 "zones": {**{key: {"file": files[key][0], "sha256": files[key][1], "turn": entry["turn"]}
                              for key, entry in data["zones"].items()}, **unread}}
        index_bytes = _encode(index)
        _validate_index(_parse(index_bytes))
        if len(index_bytes) > limit:
            raise SaveError(f"{INDEX_FILE} would be {len(index_bytes)} bytes, and one is read back up to {limit}: it "
                            "was not written (the last one stays)")
        return index_bytes, payloads, files, legacy, data, unread, BAG_KEY in index and (current is None or BAG_KEY not in current)

    @staticmethod
    def _sweep(root: SaveRoot, kept: set[str], legacy: bool, limit: int) -> None:
        """After a write: remove the zone files the index does not point to (those it pointed to before, and any a
        write that stopped part way left), and see that world.json says where the save is (`PLACEHOLDER`): where there is
        none, and in the place of one of an earlier layout once its backup is written, in this
        write or in one before that could not replace it (any other world.json is somebody's: nothing reads it, and it
        stays). What cannot be done now is left for the next write: the save is committed whatever this does, so
        nothing it raises goes further (a write that raises brings the memory back to the save before)."""
        try:
            try:
                if legacy or _there(root, WORLD_FILE) is None or _is_kept(root, limit):
                    root.write_atomic(WORLD_FILE, PLACEHOLDER)
            except Exception as failure:          # the save is committed; the zone files go all the same
                logging.getLogger(__name__).warning(
                    "Save committed, but the downgrade guard in %s could not be checked or written (%s). "
                    "Do not open this save with 0.1.0: it may lose NPC memory or resume an earlier turn.",
                    WORLD_FILE, type(failure).__name__)
            for entry in root.listdir(ZONES_DIR):
                rel = f"{ZONES_DIR}/{entry.name}"
                if rel not in kept and entry.kind in ("file", "link") and (ZONE_FILE_RE.match(rel) or ZONE_TEMP_RE.match(entry.name)):
                    with contextlib.suppress(OSError):
                        root.remove(rel)
        except Exception:                         # noqa: BLE001 - SaveError among them: what is there could not be told
            pass

    @_of_an_open_root
    def resume(self, session, lock: dict, *, accept_pack_change: bool = False) -> list[str]:
        """Set `session` to the saved state of its zone (`Session.resume`: its memory brought back to the save's turn,
        the days after the save's `consolidated_day` owed; the save's shared flag list carried into the world, and
        the flags its other zones hold, `World.zone_flags`, for the pack's world-layer pairs, `World.join_pack`); the
        saved world minute counts as one that succeeded (`Session.saved`). A zone the save holds no snapshot of starts
        from the beginning (turn 0) with the shared list carried over, once the manifest is compared with the save's
        top-level lock. A zone with a snapshot has its own lock compared (the manifest it was saved against included):
        a change raises PackChanged unless `accept_pack_change`, and an accepted change drops the flags the zone no
        longer declares (each one named); a change in another zone's files does not stop this zone's resume. A save
        whose snapshots are of another world (`world_id`) is a SaveError, whatever zone is resumed. The shared flag
        list is recomputed on every resume, whether or not a pack change was accepted (`shared_now`: what the manifest
        shares now and the owner zone's snapshot establishes); each entry dropped or added is named, and the next
        write records the list. The memory is brought back to the save's commit point (`committed_turns`, the turns of
        all its zones), never to this zone's own turn. Returns the warnings of an accepted pack change and of the
        shared list, then the notes of the memory. A snapshot that does not fit the zone raises SaveError (and nothing
        changes, the memory included). A save that holds both ends of an exclusive pair is a SaveError naming the pair,
        whether or not the pack change is accepted: in a pack that declares `shared_flags` a pair of any zone, across
        zones included, whatever zone is resumed (the whole pack must load for it, else a SaveError says which zone
        does not); in any other pack a pair of the zone resumed, and what another zone's snapshot holds does not stop
        this one (`_exclusive_pairs`).

        A session is of one save as long as it lasts: a save in another directory is resumed by a new Session (SaveError). From here
        on the save is this session's: its exclusive lock is held until the root closes (SaveError while another process
        has it), and a session that has the save on this root is over (`Session.standing`), once whatever it is changing is
        changed whole. A resume that is refused puts nobody out. The memory kept with the save is brought back to it even when
        the session plays without one, or with another."""
        with session.alone:
            return self._resume(session, lock, accept_pack_change)

    def _resume(self, session, lock: dict, accept_pack_change: bool) -> list[str]:
        self._check_own(session)
        if not self.lock_save and session.lease is not None:
            raise SaveError("this session plays a save: another is resumed to be shown one")
        self._check_memory(session)
        held, judged = self._taken(session, lambda: self._to_resume(session, lock, accept_pack_change))
        state, shared, data, mark, warnings = judged
        total, clocks = committed_turns(data), _clocks(data)
        with self._opening(session, held, "the save is not resumed") as opening:
            notes = self._settle_memory(session, held, total, clocks)
            opening.changed = True
            notes += session.resume(*state, shared_flags=shared, memory_turn=total, elapsed_minutes=data["elapsed_minutes"],
                                    zone_minutes=clocks["zone_minutes"])
            _hand_over_zones(session.world, data, zone_id_of(session.world))
            session.saved(session.world.minute)
            if held is not None:
                held.confirmed(mark, total, clocks, session)
        return warnings + notes

    def _to_resume(self, session, lock: dict, accept_pack_change: bool) -> tuple:
        """All that `resume` will set the session to, checked whole, and nothing changed: (the snapshot, the turn and the day
        `Session.resume` takes, the shared flags, the save as it was read, its mark, the warnings). SaveError or PackChanged
        when it is not resumed."""
        if _there(self.root, INDEX_FILE) is None and _there(self.root, WORLD_FILE) is None:
            raise SaveError(NO_SAVE)
        data, mark, _, _ = self._load(self._alone(session.world))
        _check_same_world(data, session.world, lock)
        zid = zone_id_of(session.world)
        entry = data["zones"].get(zid)
        if zid == "" and entry is not None:     # the save's zone that states no id may be another zone
            _check_zoneless_zone(entry["pack"], data["pack"], lock)
        if entry is None:                       # no snapshot of the zone: the manifest the save was last written with
            changes = lock_changes(data["pack"], top_pack_lock(lock))
        elif manifest_of(entry["pack"]) is not None:
            changes = lock_changes(entry["pack"], pack_lock(lock.get("files", {})))
        else:                                   # a zone lock without the manifest: the top-level one stands for it
            changes = sorted(lock_changes(data["pack"], top_pack_lock(lock))
                             + lock_changes(entry["pack"], zone_pack_lock(lock)))
        warnings = [f"the file of zone {other!r} cannot be read: it stays as it is, and that zone cannot be played"
                    for other in data.get(UNREAD, {})]
        if changes:
            if not accept_pack_change:
                raise PackChanged(changes)
            warnings += [f"the world pack changed since this save: {change}" for change in changes]
        if self.lock_save or changes:           # what could not be written is not played either
            _check_unread(data, lock)
        snapshot = entry["world"] if entry is not None else None
        if entry is not None and changes:
            flags = snapshot.get("flags")
            if isinstance(flags, list):
                gone = [f for f in flags if isinstance(f, str) and f not in session.world.allowed_flags]
                if gone:
                    snapshot = {**snapshot, "flags": [f for f in flags if not isinstance(f, str) or f in session.world.allowed_flags]}
                    warnings += [f"flag {name} is no longer declared: it is dropped" for name in gone]
            if isinstance(snapshot.get(LIVING), dict):
                living, notes = living_that_fits(session.world, snapshot[LIVING], snapshot.get("minute"))
                snapshot = {**{key: value for key, value in snapshot.items() if key != LIVING}, **({LIVING: living} if living else {})}
                warnings += notes
        # RFC-0002 §2.6: the list is recomputed on every resume, whether or not a pack change was accepted: what the
        # manifest shares now and the owner zone's snapshot holds (the current zone as this resume sees it)
        views = dict(data)
        if entry is not None:
            views["zones"] = {**data["zones"], zid: {**entry, "world": snapshot}}
        computed = shared_now(session.world.shared_declared, views)
        recorded = set(data["shared_flags"])
        current = set(computed)
        warnings += [f"shared flag {ref} is no longer shared: it is dropped" for ref in data["shared_flags"]
                     if ref not in current]
        warnings += [f"shared flag {ref} is now shared: it is added" for ref in computed if ref not in recorded]
        shared = computed
        warnings += _join_the_pack(session.world)
        conflict = _exclusion_conflict(session.world, views["zones"], shared)
        if conflict is not None:                # an existing conflict: refused whatever zone is resumed, accepted or not
            raise SaveError(f"the save holds two flags that exclude each other: {conflict[0]} excludes {conflict[1]}")
        if entry is None:                       # from the beginning, after what the other zones committed: never from what
            state = session.unplayed, 0, None      # a write that failed left
        else:
            state = snapshot, entry["turn"], entry.get(DAY_KEY)
        try:                                    # one that does not fit changes nothing: the session is still what it was
            session.world.check_snapshot(state[0])
        except ValueError as failure:
            raise SaveError(f"the save does not fit this zone: {failure}") from None
        bag = _bag_now(session.world, data.get(BAG_KEY), views["zones"], unread=bool(data.get(UNREAD)), manifest=data["pack"])
        if bag is not None:
            state = {**state[0], LIVING: {**state[0].get(LIVING, {}), BAG_KEY: bag}}, *state[1:]
        return state, shared, data, mark, warnings
