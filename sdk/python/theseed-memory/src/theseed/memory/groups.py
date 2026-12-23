"""The groups of a shared world's NPC memory (RFC-0003 §2.3): where each one is kept, how the one ledger an earlier
version kept per NPC becomes them, which of two memories of one turn stands for the other, and when a backup was written.

In a shared world an NPC's memory is kept in one group per audience, each with its own ledger, core impressions,
consolidation log and limits: what the world may know (`world`) and what each player shared with the NPC
(`players/<player>`). A group is a directory of its own below the NPC's:

    memory/<npc_id>/next_id              the ids of every group of the NPC come from this one counter
    memory/<npc_id>/world/               the world's group
    memory/<npc_id>/players/<player>/    one player's group

A place (what `theseed.memory.stores` keeps a memory at) is the NPC's directory below memory/, its base, or one of its
groups. A single-player save has the base alone and no groups: its memory is kept as it always was.
"""

from __future__ import annotations

import datetime
import hashlib
import re

from .consolidation import dependents
from .events import WORLD_AUDIENCE, MemoryEvent, MemoryRuleError, event_number

ZONES_DIR = "zones"              # memory/zones/<zone_id>/<npc_id>/: the memory a zone owns (VENDOR)
WORLD_GROUP = "world"            # <npc>/world/: what every player's turns may read
PLAYERS_DIR = "players"          # <npc>/players/<player>/: what one player's turns alone may read
WINDOWS_DEVICE_STEMS = frozenset({"CON", "PRN", "AUX", "NUL"} | {f"COM{i}" for i in range(1, 10)}
                                 | {f"LPT{i}" for i in range(1, 10)})
#: The directory of a player's group: the player id when it is in lower case, else the id in lower case and a mark of
#: the id as it is written, so two ids that differ only in case never share a directory on any file system.
PLAYER_DIR_RE = re.compile(r"\A[a-z][a-z0-9_\-]{0,63}(?:\.[0-9a-f]{12})?\Z")
#: When an entry of a group's consolidation.md was written (UTC), the line after its heading: what its retention period
#: is counted from.
WRITTEN = "- 寫入時間："
_WRITTEN_RE = re.compile(re.escape(WRITTEN) + r"([0-9]{4}-[0-9]{2}-[0-9]{2}T[0-9]{2}:[0-9]{2}:[0-9]{2})Z\Z")
STAMP_BYTES = len(f"\n{WRITTEN}2000-01-01T00:00:00Z".encode("utf-8")) + 1       # what `stamped` adds to an entry, at most
#: How far ahead of the clock an entry's time may be and still be believed (a clock that was set back a little).
CLOCK_SLACK_SECONDS = 86400


def player_dir(player_id: str) -> str:
    """The name of the directory of a player's group (see PLAYER_DIR_RE). MemoryRuleError for an id that names a device
    on Windows (no player of a shared world has one)."""
    if player_id.upper() in WINDOWS_DEVICE_STEMS:
        raise MemoryRuleError("a player id that names a device on Windows cannot name a memory directory")
    lower = player_id.lower()
    if lower == player_id:
        return player_id
    return f"{lower}.{hashlib.sha256(player_id.encode('utf-8')).hexdigest()[:12]}"


def group_of(audience: str) -> str:
    """The group of the events of `audience` (`world` or `player:<id>`), relative to its NPC's base."""
    if audience == WORLD_AUDIENCE:
        return WORLD_GROUP
    return f"{PLAYERS_DIR}/{player_dir(audience.partition(':')[2])}"


def place_parts(place: str) -> tuple[str, str | None]:
    """(the base, the group or None) of a place: `<npc>` or `zones/<zone>/<npc>`, then `world` or `players/<player>`."""
    parts = place.split("/")
    size = 3 if parts[0] == ZONES_DIR else 1
    return "/".join(parts[:size]), "/".join(parts[size:]) or None


def split_events(events: list[MemoryEvent]) -> tuple[dict[str, list[MemoryEvent]], list[MemoryEvent], int]:
    """(the events of each audience, the events without one, how many belong to no group) of one ledger that held every
    audience. An event goes to the group of its own audience, its id and text unchanged. An inference goes with its
    audience only when everything it rests on, through any chain, may be read by that audience (world memories, and for
    a player their own): one that rests on another audience's event, or on nothing the ledger holds, could carry
    another player's words, so it is in no group. Nor is an event of an audience no player can have."""
    audiences: dict[str, list[MemoryEvent]] = {}
    unowned, lost = [], 0
    for event in events:
        if event.audience is None:
            unowned.append(event)
            continue
        try:
            group_of(event.audience)
        except MemoryRuleError:
            lost += 1
            continue
        audiences.setdefault(event.audience, []).append(event)
    grounded = _grounded(audiences.get(WORLD_AUDIENCE, []), set())
    public = {event.id for event in grounded}
    out = {}
    for audience, held in audiences.items():
        kept = grounded if audience == WORLD_AUDIENCE else _grounded(held, public)
        lost += len(held) - len(kept)
        if kept:
            out[audience] = kept
    return out, unowned, lost


def _grounded(events: list[MemoryEvent], also: set[str]) -> list[MemoryEvent]:
    """The events of `events` without every inference resting, through any chain, on an id neither they nor `also`
    hold."""
    held = {event.id for event in events} | also
    baseless = {e.id for e in events if e.origin == "inferred" and not set(e.evidence) <= held}
    gone = dependents(events, baseless) if baseless else set()
    return [event for event in events if event.id not in gone]


def stands_for(private: MemoryEvent, public: MemoryEvent) -> bool:
    """Whether `private` holds everything `public` says: the two `witnessed` events an NPC records of one turn, the
    player's (every fact the engine confirmed) and the world's (the public ones), RFC-0003 §2.3. When the player's is in
    a request, the world's is not sent beside it."""
    return (private.origin == public.origin == "witnessed" and public.audience == WORLD_AUDIENCE
            and private.audience not in (None, WORLD_AUDIENCE) and private.npc_id == public.npc_id
            and private.turn == public.turn and private.kind == public.kind and set(public.flags) <= set(private.flags))


def stand_ins(events) -> dict[str, tuple[str, ...]]:
    """The id of each world event of `events` (what one player may read) that events of the player's stand for
    (`stands_for`) -> the ids of those."""
    private: dict[tuple, list[MemoryEvent]] = {}
    public = []
    for event in events:
        if event.origin != "witnessed":
            continue
        if event.audience == WORLD_AUDIENCE:
            public.append(event)
        else:
            private.setdefault((event.turn, event.kind), []).append(event)
    out = {}
    for event in public:
        found = tuple(sorted((p.id for p in private.get((event.turn, event.kind), ()) if stands_for(p, event)),
                             key=event_number))
        if found:
            out[event.id] = found
    return out


# --------------------------------------------------------------------------- when a backup was written

def stamped(entry: str, when: float) -> str:
    """`entry` (one entry of consolidation.md) with the time it is written, after its heading."""
    heading, _, rest = entry.partition("\n")
    at = datetime.datetime.fromtimestamp(int(when), datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%S")
    return f"{heading}\n\n{WRITTEN}{at}Z\n{rest.lstrip(chr(10))}"


def written_at(entry: str) -> float | None:
    """When an entry of consolidation.md was written, as `stamped` says it: read off the one line it writes (the first
    after the heading), never off a line further down (a backup may hold anything); None for an entry that does not
    say."""
    lines = entry.split("\n", 3)
    found = _WRITTEN_RE.match(lines[2]) if len(lines) > 2 and not lines[1] else None
    if found is None:
        return None
    try:
        at = datetime.datetime.strptime(found.group(1), "%Y-%m-%dT%H:%M:%S")
    except ValueError:
        return None
    return at.replace(tzinfo=datetime.timezone.utc).timestamp()


def in_period(entry: str, before: float, now: float) -> bool:
    """Whether an entry of consolidation.md is kept: written at `before` or later. One that does not say when, or that
    claims a time well after `now`, has no period to wait for and is not kept."""
    at = written_at(entry)
    return at is not None and before <= at <= now + CLOCK_SLACK_SECONDS
