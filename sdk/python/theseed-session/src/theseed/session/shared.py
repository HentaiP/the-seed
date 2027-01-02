"""A shared world: one world layer and one clock for many players (RFC-0003).

    from theseed.world import zones_of_pack
    from theseed.session.shared import SharedWorld

    zones, lock = zones_of_pack(pack_root)
    world = SharedWorld.create(zones, save_dir=save_dir, pack_lock=lock)     # or SharedWorld.open(zones, save_dir)
    world.add_player("alice", "阿石", "zone-a")
    world.add_player("bob", "小滿", "zone-b")
    result = world.act("alice", "我敲響港邊的鐘。", text_model)               # a TurnResult, as `Session.act` gives
    world.advance_clock(5)                                                    # the server moves the world clock

Two layers (RFC-0003 §2.1): the **world layer** (`WorldLayer`: the world clock, the world-scope flags of every zone,
the shared flags of RFC-0002, the world event log and the version) is every player's; the **player layer**
(`PlayerState`: the zone the player is in, their personal flags, their dialogue histories, the world-event cursor,
their turn count) is that player's alone. `flag_rules.scope` decides a zone flag's layer: `world` flags go to the
world layer, `player` flags (the default) to the player. Scope and sharing are two dimensions (RFC-0003 §2.1): a shared
flag (RFC-0002) has the scope its owner zone's rule gives it, `player` by default. A `world` shared flag is in the world
layer's `shared_flags` (every player reads `<owner>/<flag>`), a `player` one in its player's own `shared_flags` (only
the player who established it reads it, in any zone); `<zone_id>/<flag>` is judged against the layer of its scope.

A turn is a transaction (RFC-0003 §2.3): it reads the world layer and the player layer, plays the existing `Session`
engine on its own copy of them, and commits under the world lock. Zones run in parallel; in one zone turns run one after another, or, where the host says so
(`zone_turns`), so many at a time (`_ZoneGate`): but for the turn that handles the end of a day there, which has the zone
to itself. A turn that waited for the world layer to change (its version differs at commit) is revalidated against the
new state (the flags it would establish and its cast): when it holds it commits on the new state; when that does not hold
it is discarded and the player is asked to retry, or, where the host has the time (`act`'s `again`), played once more on
the world as it is by now, its models told what somebody else had done first. A player has at most one turn in
flight (`PlayerBusy`). A model timeout or service error discards the turn and releases the queue (the zone lock is
always released; the world lock is taken only at commit).

The other players stay out of a turn because nothing of theirs is in what a model is given for it (RFC-0003 §2.3), only an
NPC of the turn's cast may speak in it, and the writer is told that whoever the player names and is not there is not
there, whatever the name (§2.4, `prompts.ABSENT_RULE`). What a turn says is compared with no player's name: that would
void turns for words, let a player choose a name that voids others', and tell whoever asks which names are in use. No
event's text names a player (§2.3): a private event says `玩家在 …` and a public one `一位玩家在 …`. The SDK asks of a
display name its form alone (at least MIN_NAME_CHARS characters once folded, one line, single spaces) and that nobody
else has it; the rest of the name policy (how long a name must be, which are reserved) is the host server's.

Flags and exclusivity are checked within one layer: a turn may not establish a world flag that excludes a world flag
(or world-scope shared flag) that holds, nor a personal flag that excludes one of its player's own personal flags (or
player-scope shared flags), so a world layer or a player layer never holds two flags of its own that exclude each
other. The two ends of a pair are of one scope: a pair of a player flag and a world flag fails `seed audit --strict`
(RFC-0003 §2.5), and `zones_of_pack` refuses such a pack (`_SharedZoneWorld.excludes_hold`, and `open`, check one layer
only).

NPC memory (`theseed.memory`) is shared through the store's `audience`: a turn recalls `world` memories and its own
player's, and records what it did with an audience: the engine-confirmed public scene and a world-scope flag are
`world`; a personal flag, what was narrated and what was said are the player's alone. The store keeps each NPC's memory
in one group per audience (RFC-0003 §2.3, `theseed.memory.groups`): each with its own limits, so no player's memory
takes room from another's, and `forget_player_memory` deletes a player's whole.

Save (RFC-0003 §2.4): `saves/<world>/world.json` (the-seed/world-save/v1), `players/<id>.json`
(the-seed/player-save/v1) and `memory/` (NPC memories, one group per audience). A turn commits by writing the player
layer first and then the world layer, whose `commits` names the turn's commit mark; the world file on disk is the
truth: a write that failed (or was interrupted) is judged by what world.json holds afterwards (when it cannot be read
back, the turn is not reported as committed: `CommitUnknown`, and the world must be opened again, `WorldNeedsReopen`),
and a player save whose `commit` is not the one the world layer names is rolled back to its `previous` state on load. A single-player
`the-seed/save/v2` (or v1) save is imported as a shared world of one player (`SharedWorld.import_save`): its flags are
split by `rule_scope`, its memories (up to its commit point) get `player:<the player>` as their audience, and each
NPC's core impressions are rebuilt from them by the rules.
"""

from __future__ import annotations

import copy
import functools
import hashlib
import json
import os
import re
import secrets
import threading
import weakref
import contextlib
from dataclasses import dataclass, field, replace
from typing import NamedTuple

from theseed.core.errors import BudgetSpent
from theseed.core.ids import NAME_RE
from theseed.core.numeric import finite_number
from theseed.core.text import decoded_strings, fold_name, has_unpaired_surrogate, has_visible_text, json_nesting_exceeds, legacy_name_key, names_of, safe_line
from theseed.fs import Lease, LeaseEnded, LeaseHeld
from theseed.fs.saves import TEMP_PREFIX, SaveRoot
from theseed.memory import AUDIENCE_RE, LeasedMemory, RecallBudget, ReturnNotKept, SqliteStore, TierPolicy, audience_visible, belongs, is_anothers
from theseed.memory.leased import ANOTHERS
from theseed.memory.consolidation import dependents
from theseed.memory.events import LINE_BREAKS, MAX_NUMBER
from theseed.memory.events import MemoryRuleError
from theseed.memory.stores import (MAX_LEDGER_BYTES, MAX_MEMORY_ENTRIES, MAX_RETURN_ENTRIES, WINDOWS_DEVICE_STEMS, ZONES_DIR,
                                   _is_npc_id, _is_zone_id, listed_places)
from theseed.world import combat
from theseed.world.bag import caught_up, check_saved_living, check_stock, daily_taken_over, drink_healing, drunk, has, has_drunk, inns, listed, night, pack_complete, pending_trades, settle as settle_trade, stock_taken_over, told as told_of_trade, wielded, worn_off
from theseed.world.living import (PLAYER_KEYS as PLAYER_KEPT, ZONE_KEYS, Move, begin_event, check_leap, check_living, count_flags, living_that_fits, run_events, settle,
                                   stop_event)
from theseed.world.pack import main_cycle_lengths, public_npc_problems
from theseed.world.state import (LAST_REPLY_CHARS, LIVING, Meanwhile, Reader, WeatherPace, World, names_absent, names_gone, people_of, player_layer_pairs, ref_scopes_of, speakable, world_key,
                                 world_layer_pairs)

from . import fighting, hunting
from .memory import vendor_warnings
from .engine import REASON_CLOSED, REASON_COMMIT, MemoryPace, Session, TurnResult, _takes
from .gate import BODY_CHARS, ROUND, THERE, THERE_CHARS, THERE_MOST, without_rounds
from .save import (INDEX_FILE, LOCK_WAIT, SAVE_LOCK, SHARED_REF_RE, PackChanged, SaveError, SaveGame, _has_memory, _there, _zone_flags, committed_turns,
                   lock_changes)

WORLD_SAVE_SCHEMA = "the-seed/world-save/v1"
PLAYER_SAVE_SCHEMA = "the-seed/player-save/v1"
WORLD_FILE = "world.json"
PLAYERS_DIR = "players"
#: what an import into a directory puts there before anything else and takes away once its world.json is written: with it
#: there, and no world.json, the directory holds an import that stopped part way, which may be written over
IMPORT_MARK = "import.json"
IMPORT_MARK_BYTES = b'{"schema": "the-seed/world-import/v1"}\n'
#: where an accepted pack change keeps each player file it is about to take flags out of, until the world holds the new
#: lock (`SharedSave.keep_before_change`), and the record of it: an acceptance that stopped part way is taken back from there
CHANGE_DIR = "pack-change"
CHANGE_RECORD = ".change"
CHANGE_SCHEMA = "the-seed/pack-change/v2"
#: why a world that was closed changes nothing
CLOSED = "this world was closed: it is opened again before it plays on"
IN_USE = "the save is in use: another world has it open (a world is closed before it is opened again)"
SHA256_RE = re.compile(r"\A[0-9a-f]{64}\Z")
MAX_EVENT_TEXT_CHARS = 400
MAX_WORLD_SAVE_BYTES = 16 * 1024 * 1024
MAX_PLAYER_SAVE_BYTES = 16 * 1024 * 1024
#: `trim_history`'s `expect_commit` when not given: any commit mark
_ANY_COMMIT = object()
#: the longest player input a turn takes (SharedWorldError past it, before anything is played)
MAX_PLAYER_INPUT_CHARS = 2000
#: the world event log keeps its newest MAX_WORLD_EVENTS public events and its newest MAX_WORLD_EVENTS private ones, each
#: kind on its own (RFC-0003 §2.4: a day of private events never pushes out what the world knows); sequence numbers go
#: on across both, older events are dropped
MAX_WORLD_EVENTS = 1000
#: the dialogue histories a player save keeps: the last MAX_HISTORY_TURNS turns (what `history_turns` may ask for)
MAX_HISTORY_TURNS = 32
#: the share of MAX_PLAYER_SAVE_BYTES one player state's two histories may take (its `previous` state as much again):
#: the oldest turns go first past it, so a short turn can always be saved however long the earlier ones were
HISTORY_SHARE = 4
#: the most players a world holds (`add_player` refuses one more; `open` refuses a save that lists more)
MAX_PLAYERS = 4096
#: the fewest characters a display name has once folded (`fold_name`)
MIN_NAME_CHARS = 2
#: the world clock and turn count stay below what memory ranks without losing precision
MAX_WORLD_NUMBER = MAX_NUMBER - 1
#: the largest event number an imported ledger may hold (`e-<number>`): the next id follows the largest one kept, and
#: a store gives ids up to e-999999999, so an imported NPC always has most of them left to give
MAX_IMPORTED_EVENT_NUMBER = 99_999_999
#: how many times a world.json that did not read back is read again before whether a write happened is unknown
READ_BACK_TRIES = 3
TEMP_NAME_RE = re.compile(r"\A" + re.escape(TEMP_PREFIX) + r"[0-9a-f]+\.tmp\Z")
COMMIT_RE = re.compile(r"\A[0-9a-f]{16,64}\Z")
MESSAGE_ROLES = ("user", "assistant")
#: the keys of `last_outcome`, as `Session` records it (the flags established, the NPCs on stage)
OUTCOME_KEYS = ("成立旗標", "實際在場")
OUTCOME_ITEMS, OUTCOME_ITEM_CHARS = 64, 200
#: a zone key: any text without NUL (a zone id may hold `/`, as a save v2 zone key may; a shared flag's owner never does)
ZONE_KEY_RE = re.compile(r"\A[^\x00]*\Z")
PATH_RE = re.compile(r"\A[^/\x00]+(/[^/\x00]+)*\Z")
DIGEST_RE = re.compile(r"\Asha256:[0-9a-f]{64}\Z")
KIND_RE = re.compile(r"\A[a-z][a-z_]{0,31}\Z")
WORLD_KEYS = ("schema", "world_id", "pack", "version", "turn", "minute", "seed", "shared_flags", "zones", "commits",
              "events")
#: ... and one that a world save, or a player's, has only when there is something in it: what the world did by itself, by zone
#: (`WorldLayer.living`), or what of it the player was told (`PlayerState.living`)
LIVING_KEY = "living"
#: of the latter: the minute of the last ring heard, by zone
HEARD_KEY = "heard"
#: ... and what the player has (`theseed.world.bag`), in a world that keeps count of it; of the former, what was sold in the zone
BAG_KEY, STOCK_KEY = "bag", "stock"
EVENT_KEYS = ("seq", "minute", "turn", "audience", "kind", "text")
#: what a turn's refusal at commit says when the world layer changed while it ran and the turn no longer holds there:
#: its cast may not appear any more, or its flags may not be established any more (RFC-0003 §2.3). A caller that must
#: tell a revalidation refusal from another one (the play API's `revalidation_failed`) looks for these in the notes.
CAST_REVALIDATION_REFUSED = "登場條件已不成立（世界狀態已改變），請重試"
FLAGS_REVALIDATION_REFUSED = "世界狀態已改變，本回合重新驗證未通過，請重試"
#: ... of a turn whose world was closed, or came in doubt, meanwhile
NOT_OPEN = "世界需要重新開啟（世界已關閉，或另一筆寫入的提交狀態未知），本回合沒有提交"
#: the internal fields of a private world event (RFC-0003 §2.4): the zone id it happened in and the player id who
#: acted. They are for whoever runs the host to look at, and no program reads them; no view of the events (`visible_events`, `unseen_events`) gives
#: them, and a public event has neither
INTERNAL_EVENT_KEYS = ("zone", "actor")
#: the kind of a world event that is a line an event of the pack publishes (`Stage.announce`), as its author wrote it
EVENT_KIND = "event"
#: the key of a dialogue's reply that holds the commit mark of its turn (no model reads it: `Session.messages_for`)
REPLY_COMMIT = "commit"
PLAYER_KEYS = ("schema", "player_id", "name", "zone", "visited", "opening", "state_version", "met_npcs", "personal_flags", "shared_flags",
               "turns", "cursor", "world_version", "commit", "last_replies", "zones", "removing", "previous")
#: ... and one a player save has only when there is something in it (`PlayerState.direct`)
DIRECT_KEY = "direct"
#: ... and the mark of a player being removed whose host still has its part to do (`SharedWorld.remove_player`'s `records`)
HOST_OWES_KEY = "host_owes"
#: a zone's entry in a player save's `zones`: the dialogue the player's sessions there carry on (RFC-0003 §2.1)
TALK_KEYS = ("history", "planner_history", "planner_recent", "last_outcome")
#: a player save of an earlier version holds one dialogue for every zone (the zone the player is in: a move began a new
#: one), and in `zones` the last day this player's sessions handled in each: the world layer keeps the day now
#: (RFC-0003 §2.3, `_days_of_older_saves`). Where the player had been, the opening still to be shown and the version of
#: their state were the host's to keep (`SharedWorld.adopt_player`)
OLDER_PLAYER_KEYS = ("schema", "player_id", "name", "zone", "personal_flags", "shared_flags", "turns", "cursor",
                     "world_version", "commit", *TALK_KEYS, "last_replies", "zones", "previous")


class SharedWorldError(ValueError):
    """A shared world cannot do what was asked (an unknown player or zone, a player already playing, ...)."""


class EventChanged(SharedWorldError):
    """The event a host's word was for is not the one that is on (`SharedWorld.stop_event`): nothing was changed."""


class PlayerBusy(SharedWorldError):
    """This player already has a turn in progress (RFC-0003 §2.3: at most one turn per player at a time)."""


class WorldNeedsReopen(SharedWorldError):
    """This SharedWorld can no longer tell what its save holds (a world write failed and world.json could not be read
    back): it plays no turn and moves no clock until the world is opened again
    (`SharedWorld.open`), which takes the disk as the truth."""


class CommitUnknown(WorldNeedsReopen):
    """A turn (or a clock move) whose world write failed, and world.json could not be read back
    to tell whether it was replaced: whether it was committed is unknown. It is never reported as committed; the world
    needs to be opened again (`WorldNeedsReopen`), and what the save then holds is what happened."""


class PlayerFileUnknown(SharedWorldError):
    """A write of one player's file that was no turn (a move, a trim) failed, and the file could not be read back:
    whether it was replaced is unknown (RFC-0004 §2.4). The rest of the world plays on; this player neither plays, moves
    nor is changed, never written over from a memory that may be old, until the file is read (`settle_player`, or the
    next change of theirs, tries again), and then it is what holds."""


class PlayerRemoving(SharedWorldError):
    """This player is being taken out of the world (`SharedWorld.remove_player`): a removal that stopped part way is
    finished by calling it again, or by the next `open`; nothing else is done with them meanwhile."""


class UnknownPlayer(SharedWorldError):
    pass


class UnknownZone(SharedWorldError):
    pass


# --------------------------------------------------------------------------- the state of a shared world


@dataclass
class WorldLayer:
    """The world layer: what every player shares (RFC-0003 §2.1). `version` is raised whenever the world layer's content
    changes what another player's turn is judged on (a world flag established, with its `world` event; the clock
    moving on): a turn that read another version revalidates at its commit; a turn that changes only its player's
    layer leaves it (RFC-0003 §2.2).
    `turn` counts the committed turns of the whole world (what NPC memories record as their turn); `minute` is the one
    world clock; `consolidated_days` maps each zone id to the last day whose end was handled there (RFC-0003 §2.3: the
    first turn in the zone after a day ended, whoever plays it, consolidates the memories of the zone's NPCs, once);
    `world_flags` maps each zone id to the `scope: world` flags established in that zone; `shared_flags`
    holds the established shared flags (RFC-0002) as `<owner>/<flag>`; `commits` maps each player to the id of their
    last committed turn (the mark a player save is checked against: a player save whose `commit` is not the world's
    was never committed, whatever the world's version became since); `events` is the world event log, its newest
    MAX_WORLD_EVENTS public events and its newest MAX_WORLD_EVENTS private ones in one order, each `{seq, minute, turn, audience, kind, text}` with an audience (`world` or
    `player:<id>`), numbered on from the first event the world ever had; `living` maps a zone id to what the engine decided of
    what that zone does by itself (`World.zone_living`), and holds no zone with nothing."""

    version: int = 0
    turn: int = 0
    minute: int = 0
    world_flags: dict[str, set[str]] = field(default_factory=dict)
    shared_flags: set[str] = field(default_factory=set)
    events: list[dict] = field(default_factory=list)
    commits: dict[str, str] = field(default_factory=dict)
    consolidated_days: dict[str, int] = field(default_factory=dict)
    living: dict[str, dict] = field(default_factory=dict)

    def copy(self) -> "WorldLayer":
        return WorldLayer(self.version, self.turn, self.minute,
                          {zid: set(flags) for zid, flags in self.world_flags.items()},
                          set(self.shared_flags), [dict(event) for event in self.events], dict(self.commits),
                          dict(self.consolidated_days), copy.deepcopy(self.living))

    def set_living(self, zone_id: str, living: dict) -> None:
        """What `World.zone_living` says of a zone now; one with nothing is not there."""
        self.living.pop(zone_id, None)
        if living:
            self.living[zone_id] = living

    def last_seq(self) -> int:
        """The sequence number of the newest event (0 before the first)."""
        return self.events[-1]["seq"] if self.events else 0

    def add_event(self, audience: str, kind: str, text: str, *, zone: str | None = None,
                  actor: str | None = None, minute: int | None = None) -> None:
        """Append an event of `minute` (the layer's when none is given; its text made one line of at most MAX_EVENT_TEXT_CHARS characters) and drop the oldest of
        its own kind, public or private, past MAX_WORLD_EVENTS. A private event (`player:<id>`) gets its internal fields, `zone` (the zone id) and `actor`
        (the player id); a public one has none (RFC-0003 §2.4). The text names no player (§2.3)."""
        event = {"seq": self.last_seq() + 1, "minute": self.minute if minute is None else minute, "turn": self.turn,
                 "audience": audience, "kind": kind, "text": _one_line(text)}
        if audience != "world":
            event["zone"], event["actor"] = zone, actor
        self.events.append(event)
        public = audience == "world"
        alike = [index for index, e in enumerate(self.events) if (e["audience"] == "world") is public]
        for index in reversed(alike[:-MAX_WORLD_EVENTS]):
            del self.events[index]


@dataclass
class ZoneTalk:
    """The dialogue one player's sessions in one zone carry from turn to turn, as `Session` holds it: the writer's
    `history`, the planner's (`planner_history`, the player's actions among it), and the planner's recap of the last
    turn (`planner_recent`) with what the engine confirmed for it (`last_outcome`). Each history keeps the last
    MAX_HISTORY_TURNS turns."""

    history: list[dict] = field(default_factory=list)
    planner_history: list[dict] = field(default_factory=list)
    planner_recent: str = ""
    last_outcome: dict | None = None

    def copy(self) -> "ZoneTalk":
        return copy.deepcopy(self)

    def to_json(self) -> dict:
        return {key: getattr(self, key) for key in TALK_KEYS}

    def __bool__(self) -> bool:
        return bool(self.history or self.planner_history or self.planner_recent or self.last_outcome)


def _of_this_zone(name: str):
    """A property of PlayerState: `name` of the dialogue in the zone the player is in now."""
    return property(lambda state: getattr(state.talk(), name),
                    lambda state, value: setattr(state.talks.setdefault(state.zone_id, ZoneTalk()), name, value),
                    doc=f"`{name}` of the dialogue in the zone the player is in (`talk`)")


@dataclass
class PlayerState:
    """The player layer: one player's own state (RFC-0003 §2.1). `zone_id` is where the player is, `visited` the zones
    they have been in (in the order they first came), `opening` the zone whose opening is still to be shown (the zone
    they came to last, until their first committed turn there; None when none is), and `state_version` rises by one
    with every committed turn and every move, so a host tells which of two states is the later one: a move changes the
    four in one write of the player file, a turn in the write of its commit; `removing` marks a player being taken out
    of the world (`SharedWorld.remove_player`). `met_npcs` maps a zone id to the NPCs who said something to this player in
    a committed turn there, each id with the display name it was shown under: they know this name, not another it may be
    given later (`SharedWorld.act`; RFC-0004 §2.16). `direct` holds those of `visited` the player was only let
    into past the way there (`SharedWorld.enter`): a host that opens zones by how far a player has come does not count
    them. `living` is what the player was told of what the world does by itself (`theseed.world.living.PLAYER_KEYS`): `heard`, the minute of the
    last ring of the time a turn of theirs heard, by zone (each has bells of its own), and `finished`, the flag their last turn set when a quest has something to tell after it;
    and `bag`, what the player has, from the first write of theirs in a world that keeps count (`SharedWorld.bag_of`). `personal_flags` maps a zone id to the `player` scope
    flags this player established there; `talks` maps a zone id to the dialogue the player's sessions there carry from
    turn to turn (`ZoneTalk`), the zone they played last in at the end: a turn is given the dialogue of its own zone
    alone, so no scene of another zone is carried into it, and a player who comes back goes on where they left off;
    `last_replies` maps a zone id to the last narration there; `cursor` is how far into the
    world event log this player has read (the sequence number of the last event read); `turns` counts their committed
    turns;
    `shared_flags` holds the player-scope shared flags (RFC-0002 `shared_flags` whose owner's rule is `scope: player`,
    the default) this player established, as `<owner>/<flag>` (the flag itself is in `personal_flags[<owner>]`): what
    this player reads as `<owner>/<flag>` in every zone, and no other player does;
    `world_version` is the world layer version the player file was last written at; `commit` is the id of their
    last committed turn (None before the first), which the world layer's `commits` must name for the file to be
    committed; `previous` is the player layer before the last committed turn (the rollback a world save that failed
    needs, kept in the file); `older` says that the file it was read from is of an earlier version (`open` writes it
    anew)."""

    player_id: str
    name: str
    zone_id: str
    personal_flags: dict[str, set[str]] = field(default_factory=dict)
    talks: dict[str, ZoneTalk] = field(default_factory=dict)
    last_replies: dict[str, str] = field(default_factory=dict)
    turns: int = 0
    cursor: int = 0
    world_version: int = 0
    previous: dict | None = None
    commit: str | None = None
    shared_flags: set[str] = field(default_factory=set)
    visited: list[str] = field(default_factory=list)
    opening: str | None = None
    state_version: int = 0
    met_npcs: dict[str, dict[str, str]] = field(default_factory=dict)
    direct: list[str] = field(default_factory=list)
    living: dict = field(default_factory=dict)
    removing: bool = False
    host_owes: bool = False
    older: bool = field(default=False, compare=False, repr=False)

    history = _of_this_zone("history")
    planner_history = _of_this_zone("planner_history")
    planner_recent = _of_this_zone("planner_recent")
    last_outcome = _of_this_zone("last_outcome")

    def talk(self, zone_id: str | None = None) -> ZoneTalk:
        """The dialogue in `zone_id` (the zone the player is in when None); an empty one, not kept, when there is none."""
        return self.talks.get(self.zone_id if zone_id is None else zone_id) or ZoneTalk()

    def living_in(self, zone_id: str) -> dict:
        """`living` as the zone itself has it (`World.living_state`): of the bells what was heard there."""
        heard = self.living.get(HEARD_KEY, {}).get(zone_id)
        return {**{key: value for key, value in self.living.items() if key != HEARD_KEY}, **({} if heard is None else {HEARD_KEY: heard})}

    def copy(self) -> "PlayerState":
        return copy.deepcopy(self)

    def moved_to(self, zone_id: str, *, direct: bool = False) -> None:
        """The player goes to `zone_id`, whose opening is to be shown (again); `direct`: past the way there, which counts
        only for a zone they have not been to. One they come to on their way is `direct` no more."""
        self.zone_id = self.opening = zone_id
        if self.living.pop("fight", None) is not None:       # (a fight stays where it was: whoever is moved is in none, and its last round is no turn that goes on)
            for talk in self.talks.values():
                talk.history, talk.planner_history = without_rounds(talk.history), without_rounds(talk.planner_history)
        if zone_id not in self.visited:
            self.visited.append(zone_id)
            if direct:
                self.direct.append(zone_id)
        elif not direct and zone_id in self.direct:
            self.direct.remove(zone_id)
        self.state_version += 1

    def turn_counted(self, commit: str) -> None:
        """A turn of the player commits in the zone they are in, as `commit`: its opening has been shown."""
        self.turns += 1
        self.state_version += 1
        self.commit = commit
        if self.opening == self.zone_id:
            self.opening = None

    def to_json(self) -> dict:
        return {"schema": PLAYER_SAVE_SCHEMA, "player_id": self.player_id, "name": self.name, "zone": self.zone_id,
                "visited": list(self.visited), "opening": self.opening, "state_version": self.state_version,
                "met_npcs": {zid: dict(sorted(met.items())) for zid, met in sorted(self.met_npcs.items()) if met},
                "personal_flags": {zid: sorted(flags) for zid, flags in sorted(self.personal_flags.items())},
                "shared_flags": sorted(self.shared_flags), "turns": self.turns, "cursor": self.cursor, "world_version": self.world_version,
                "commit": self.commit, "last_replies": dict(self.last_replies),
                "zones": {zid: talk.to_json() for zid, talk in self.talks.items() if talk}, "removing": self.removing,
                "previous": self.previous, **({DIRECT_KEY: list(self.direct)} if self.direct else {}),
                **({HOST_OWES_KEY: True} if self.host_owes else {}), **({LIVING_KEY: dict(self.living)} if self.living else {})}


# --------------------------------------------------------------------------- JSON checks


def _unique(pairs):
    out = {}
    for key, value in pairs:
        if key in out:
            raise ValueError("a key is repeated")
        out[key] = value
    return out


def _not_json(name: str):
    raise ValueError(f"{name} is not JSON")


def _int_ok(value) -> bool:
    return not isinstance(value, bool) and isinstance(value, int) and 0 <= value <= MAX_WORLD_NUMBER


def _one_line(text: str) -> str:
    """An event's text: every line break a space (a zone name may hold one), at most MAX_EVENT_TEXT_CHARS."""
    for brk in LINE_BREAKS:
        text = text.replace(brk, " ")
    return " ".join(text.split())[:MAX_EVENT_TEXT_CHARS]


def _messages_ok(value) -> bool:
    """A dialogue history as a Session carries it: messages of a role (user, assistant) and text, and on a reply of
    the engine, how much of its text is the body (`BODY_CHARS`, a whole number up to the text's length), the commit
    mark of the turn it is of (`REPLY_COMMIT`), that it is a round of a fight the engine told (`ROUND`) and, where the pack has NPCs who leave for good, which of them had a line
    (`THERE`: ids, each with the name it was under; a list of ids alone, as a version before kept it, says nothing); a
    save written before one was kept has none. Nothing else."""
    def extra_ok(m) -> bool:
        extra = {k: v for k, v in m.items() if k not in ("role", "content")}
        chars, mark, there = extra.pop(BODY_CHARS, 0), extra.pop(REPLY_COMMIT, "0" * 32), extra.pop(THERE, {})
        if extra.pop(ROUND, True) is not True:
            return False
        words = [x for pair in there.items() for x in pair] if isinstance(there, dict) else there        # (a list: of a version before)
        return not extra and isinstance(there, (dict, list)) and len(there) <= THERE_MOST \
            and all(isinstance(x, str) and len(x) <= THERE_CHARS for x in words) and isinstance(chars, int) and not isinstance(chars, bool) and 0 <= chars <= len(m["content"]) \
            and isinstance(mark, str) and COMMIT_RE.match(mark) is not None

    return isinstance(value, list) and len(value) <= 2 * MAX_HISTORY_TURNS and all(
        isinstance(m, dict) and m.get("role") in MESSAGE_ROLES and isinstance(m.get("content"), str)
        and (set(m) == {"role", "content"} or m["role"] == "assistant" and extra_ok(m))
        for m in value)


def _message_bytes(message) -> int:
    """About what one history message takes in a player save (its JSON, the indentation around it included)."""
    return len(json.dumps(message, ensure_ascii=False).encode("utf-8")) + 32


def _fit_history(messages: list, room: int) -> list:
    """`messages` without their oldest turns (a user message and the answer after it) until they take at most `room`
    bytes: none at all when the newest turn alone takes more."""
    sizes = [_message_bytes(m) for m in messages]
    total, start = sum(sizes), 0
    while total > room and start < len(messages):
        total -= sizes[start]
        start += 1
        while start < len(messages) and messages[start].get("role") != "user":    # a turn goes whole
            total -= sizes[start]
            start += 1
    return messages[start:]


def _trimmed(state: "PlayerState", keep, planner_keep, replies_kept=None) -> "PlayerState":
    """`state` with all but the last `keep(zone id)` dialogue messages and `planner_keep(zone id)` planner messages of
    each zone's dialogue forgotten (with no planner message kept in a zone, the planner's recap and the engine's outcome
    there as well), and the last reply of every zone but those `replies_kept` holds (it quotes the narration);
    `trim_history` applies it. A last reply may be older than the last message of its zone, for a look the engine told leaves
    it as it was (`engine.Session._commit`): it stays only where a message is seen to be its own, one of those that stay when
    any do. With no message kept, an explicitly requested reply stays only if the original history vouched for it. A fight also forgets
    what the player did in each of its rounds (`log`, `combat.TOLD_KEYS`), once anything of its zone's dialogue goes, or none is
    kept: a writer is told it (`fighting.so_far`), and no round follows from it."""
    fight = state.living.get("fight")
    if fight is not None and (not keep(fight["zone"]) or keep(fight["zone"]) < len(state.talk(fight["zone"]).history)):
        if "drink_at" not in fight and (last := fighting.last_drink(fight)) is not None:
            fight["drink_at"] = {"last": last}
        fight["told"]["log"] = []
    own = {zid for zid, text in state.last_replies.items() if _is_of(text, state.talk(zid).history)}
    for zid, talk in list(state.talks.items()):
        kept, planner_kept = keep(zid), planner_keep(zid)
        talk.history = talk.history[-kept:] if kept else []
        talk.planner_history = talk.planner_history[-planner_kept:] if planner_kept else []
        if not planner_kept:
            talk.planner_recent, talk.last_outcome = "", None
        if not talk:
            del state.talks[zid]
    state.last_replies = {zid: text for zid, text in state.last_replies.items() if zid in replies_kept and zid in own
                          and (not state.talk(zid).history or _is_of(text, state.talk(zid).history))}
    return state


def _is_of(reply: str, history: list[dict]) -> bool:
    """Whether a last reply is that of a turn in a history."""
    return any(m["role"] == "assistant" and m["content"].endswith(reply) for m in history)


def _without_words(state: "PlayerState") -> "PlayerState":
    """`state`, and the state before its last turn, without any dialogue or last reply: what is left of a player who is
    being taken out of the world."""
    if isinstance(state.previous, dict):
        state.previous = _without_words(_player_from_json(state.previous)).to_json()
    return _trimmed(state, lambda zid: 0, lambda zid: 0, ())


def _cursor_within(state: "PlayerState", layer: "WorldLayer") -> bool:
    """Set a player's cursor, and that of the state before, back to the end of the world's event log when it is past it (an
    older world.json was put back: the numbers past its end are given again); True when it was."""
    last = layer.last_seq()
    past = state.cursor > last
    state.cursor = min(state.cursor, last)
    if isinstance(state.previous, dict) and state.previous["cursor"] > last:
        state.previous, past = {**state.previous, "cursor": last}, True
    return past


def _kept_per_zone(keep):
    """How many messages `trim_history` keeps in a zone, by zone id, of `keep`: one number for every zone, or a mapping
    (none for a zone it leaves out). SharedWorldError when it is neither."""
    counts = keep.values() if isinstance(keep, dict) else (keep,)
    if any(isinstance(n, bool) or not isinstance(n, int) or n < 0 for n in counts):
        raise SharedWorldError("what is kept is a whole number of messages that is not negative (one for every zone, or a "
                               "mapping of zone ids to numbers)")
    return (lambda zone_id: keep.get(zone_id, 0)) if isinstance(keep, dict) else (lambda zone_id: keep)


def _fit_talks(talks: dict[str, ZoneTalk], zone_id: str) -> dict[str, ZoneTalk]:
    """The dialogues of one player state within their share of a player save (MAX_PLAYER_SAVE_BYTES // HISTORY_SHARE,
    half for each kind of history, every zone together), their oldest turns dropped first: those of the other zones
    before those of `zone_id`, the zone played in longest ago first (RFC-0003 §2.1). Another zone's dialogue with no turn
    left goes whole, its recap with it. `talks` is changed in place and returned."""
    room = MAX_PLAYER_SAVE_BYTES // HISTORY_SHARE // 2
    order = [zid for zid in talks if zid != zone_id] + [zid for zid in talks if zid == zone_id]
    for name in ("history", "planner_history"):
        sizes = {zid: sum(_message_bytes(m) for m in getattr(talks[zid], name)) for zid in order}
        total = sum(sizes.values())
        for zid in order:
            if total <= room:
                break
            kept = _fit_history(getattr(talks[zid], name), max(0, room - (total - sizes[zid])))
            setattr(talks[zid], name, kept)
            total -= sizes[zid] - sum(_message_bytes(m) for m in kept)
    for zid in order:
        if zid != zone_id and not talks[zid].history and not talks[zid].planner_history:
            del talks[zid]
    return talks


def _kept_outcome(outcome):
    """`last_outcome` as a player save keeps it: at most OUTCOME_ITEMS entries of each list, each at most
    OUTCOME_ITEM_CHARS characters (a planner that put more on stage no longer voids the turn at the save)."""
    if not isinstance(outcome, dict):
        return copy.deepcopy(outcome)
    return {key: [x[:OUTCOME_ITEM_CHARS] if isinstance(x, str) else x for x in value[:OUTCOME_ITEMS]]
            if isinstance(value, list) else copy.deepcopy(value) for key, value in outcome.items()}


def _read_json(root: SaveRoot, rel: str, limit: int, where: str | None = None):
    """The JSON of `rel`; SaveError saying `where` it is (`rel` itself when None)."""
    where = rel if where is None else where
    try:
        data = root.read_bytes(rel, limit=limit)
    except OSError as failure:
        raise SaveError(f"{where} cannot be read ({failure.strerror or type(failure).__name__})") from None
    return _json_of(data, where)


def _json_of(data: bytes, where: str):
    try:
        text = data.decode("utf-8")
        if json_nesting_exceeds(text):
            raise ValueError("nesting is too deep")
        value = json.loads(text, object_pairs_hook=_unique, parse_constant=_not_json)
    except (UnicodeDecodeError, ValueError, RecursionError):
        raise SaveError(f"{where} is not JSON") from None
    if r"\u" in text and any(map(has_unpaired_surrogate, decoded_strings(value))):
        raise SaveError(f"{where} is not valid Unicode text")
    return value


def _sha256(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def _is_sha256(value) -> bool:
    return isinstance(value, str) and SHA256_RE.match(value) is not None


def _digest(data) -> str:
    """The SHA-256 of a JSON value, however its keys are ordered."""
    return _sha256(json.dumps(data, ensure_ascii=False, sort_keys=True).encode("utf-8", "surrogatepass"))


def _payload(data: dict, where: str, limit: int) -> bytes:
    try:
        payload = (json.dumps(data, ensure_ascii=False, indent=1, allow_nan=False) + "\n").encode("utf-8")
    except (UnicodeEncodeError, ValueError, TypeError, RecursionError) as failure:
        raise SaveError(f"{where} cannot be written as UTF-8 JSON ({type(failure).__name__})") from None
    if len(payload) > limit:
        raise SaveError(f"{where} would be {len(payload)} bytes, more than a save is read back with ({limit})")
    return payload


def _check_lock(value, where: str) -> None:
    files = value.get("files") if isinstance(value, dict) and set(value) == {"files"} else None
    if not (isinstance(files, dict) and all(isinstance(k, str) and PATH_RE.match(k) and isinstance(v, str)
                                            and DIGEST_RE.match(v) for k, v in files.items())):
        raise SaveError(f"{where}: pack must be {{\"files\": {{path: \"sha256:<hex>\"}}}}")


def _check_flag_list(value, where: str) -> None:
    if not isinstance(value, list) or not all(isinstance(f, str) and NAME_RE.fullmatch(f) for f in value) \
            or len(set(value)) != len(value):
        raise SaveError(f"{where}: must be a list of distinct flag names")


def _validate_world(data) -> None:
    if not isinstance(data, dict) or set(data) - {LIVING_KEY} != set(WORLD_KEYS):
        raise SaveError("world.json is not a save of this format (the-seed/world-save/v1: schema, world_id, pack, "
                        "version, turn, minute, seed, shared_flags, zones, commits, events)")
    if data["schema"] != WORLD_SAVE_SCHEMA:
        raise SaveError(f"world.json is not a {WORLD_SAVE_SCHEMA} save")
    if data["world_id"] is not None and not isinstance(data["world_id"], str):
        raise SaveError("world.json: world_id must be text or null")
    _check_lock(data["pack"], "world.json")
    for key in ("version", "turn", "minute"):
        if not _int_ok(data[key]):
            raise SaveError(f"world.json: {key} must be an integer that is not negative")
    if isinstance(data["seed"], bool) or not isinstance(data["seed"], int):
        raise SaveError("world.json: seed must be an integer")
    shared = data["shared_flags"]
    if not isinstance(shared, list) or not all(isinstance(f, str) and SHARED_REF_RE.match(f) for f in shared) \
            or len(set(shared)) != len(shared):
        raise SaveError("world.json: shared_flags must be a list of distinct <zone_id>/<flag> names")
    commits = data["commits"]
    if not isinstance(commits, dict) or not all(isinstance(k, str) and NAME_RE.fullmatch(k) and isinstance(v, str)
                                                and COMMIT_RE.match(v) for k, v in commits.items()):
        raise SaveError("world.json: commits must map a player id to the id of their last committed turn")
    zones = data["zones"]
    if not isinstance(zones, dict):
        raise SaveError("world.json: zones must map each zone id to its world-layer state")
    for zid, entry in zones.items():
        if not isinstance(zid, str) or not ZONE_KEY_RE.match(zid):
            raise SaveError("world.json: a zone key must be a zone id")
        # a world written before the day was the world layer's holds the flags alone (`_days_of_older_saves`)
        if not isinstance(entry, dict) or set(entry) not in ({"world_flags"}, {"world_flags", "consolidated_day"}):
            raise SaveError("world.json: each zone holds its world_flags (the scope: world flags established there) and "
                            "its consolidated_day")
        _check_flag_list(entry["world_flags"], f"world.json: zones[{zid!r}].world_flags")
        if not _int_ok(entry.get("consolidated_day", 0)):
            raise SaveError(f"world.json: zones[{zid!r}].consolidated_day must be an integer that is not negative")
    living = data.get(LIVING_KEY, {"": {}})       # (what is in it is judged by the zones: `_check_living`)
    if not isinstance(living, dict) or not living or not all(ZONE_KEY_RE.match(zid) and isinstance(some, dict) for zid, some in living.items()):
        raise SaveError(f"world.json: {LIVING_KEY} must map a zone id to what the zone does by itself, or not be there")
    events = data["events"]
    if not isinstance(events, list) or len(events) > 2 * MAX_WORLD_EVENTS:
        raise SaveError(f"world.json: events must be a list of at most {MAX_WORLD_EVENTS} public and {MAX_WORLD_EVENTS} "
                        "private events")
    last, public = 0, 0
    for event in events:
        # a private event holds its internal fields (zone, actor); one written before them, and a public one, does not
        if not isinstance(event, dict) or set(event) not in (set(EVENT_KEYS), set(EVENT_KEYS + INTERNAL_EVENT_KEYS)):
            raise SaveError("world.json: each event is an object with seq, minute, turn, audience, kind and text (and, "
                            "a private one, zone and actor)")
        # the numbers rise and may leave gaps: the two kinds are kept apart, and the older ones of each are dropped
        if not _int_ok(event["seq"]) or event["seq"] <= last or not _int_ok(event["minute"]) \
                or not _int_ok(event["turn"]):
            raise SaveError("world.json: events are numbered in rising order from 1 or later, with minutes and turns that "
                            "are not negative")
        last = event["seq"]
        if not isinstance(event["audience"], str) or not AUDIENCE_RE.match(event["audience"]):
            raise SaveError("world.json: an event's audience is world or player:<id>")
        if "actor" in event and (event["audience"] != f"player:{event['actor']}" or not (
                event["zone"] is None or isinstance(event["zone"], str) and ZONE_KEY_RE.match(event["zone"]))):
            raise SaveError("world.json: a private event's actor is the player of its audience, and its zone a zone id "
                            "or null")
        if not isinstance(event["kind"], str) or not KIND_RE.match(event["kind"]):
            raise SaveError("world.json: an event's kind is a short lower-case name")
        text = event["text"]
        if not isinstance(text, str) or not text or len(text) > MAX_EVENT_TEXT_CHARS or has_unpaired_surrogate(text) \
                or not has_visible_text(text) or not LINE_BREAKS.isdisjoint(text):
            raise SaveError("world.json: an event's text is one line of visible text")
        public += event["audience"] == "world"
    if max(public, len(events) - public) > MAX_WORLD_EVENTS:
        raise SaveError(f"world.json: events hold at most {MAX_WORLD_EVENTS} public and {MAX_WORLD_EVENTS} private ones")


def _check_player_id(player_id) -> str:
    """`player_id` when it can name a player save: the Seed id rule (a letter, then letters, digits, `_` or `-`, up to
    64) and not a name Windows keeps for a device (`players/<id>.json` is a file name)."""
    if not isinstance(player_id, str) or not NAME_RE.fullmatch(player_id) \
            or player_id.split(".")[0].upper() in WINDOWS_DEVICE_STEMS:
        raise SharedWorldError("a player id is a letter followed by letters, digits, '_' or '-' (up to 64), and not a "
                               "name Windows keeps for a device")
    return player_id


def _check_player_name(name, *, key=fold_name) -> str:
    """`name` when it may be a display name: 1 to 64 characters of visible text on one line, no space around it and
    single spaces inside it (an event's text keeps one space wherever a name had more), and at least MIN_NAME_CHARS
    characters once folded (`fold_name`). What else a name may be is the host's policy."""
    if (not isinstance(name, str) or not 1 <= len(name) <= 64 or has_unpaired_surrogate(name) or not has_visible_text(name)
            or not LINE_BREAKS.isdisjoint(name) or name != " ".join(name.split())
            or len(key(name)) < MIN_NAME_CHARS):
        raise SharedWorldError(f"a player name is up to 64 characters of visible text on one line, single spaces "
                               f"between its words and none around them, and at least {MIN_NAME_CHARS} characters "
                               "once folded")
    return name


class _Names:
    """The ids (case folded) and display names (`fold_name`) of the players of a world, each folded once, to tell
    whether another may join (`clash`) in one lookup each, however many players there are."""

    def __init__(self, players=(), *, key=fold_name):
        self.key = key
        self.ids: dict[str, str] = {}
        self.names: dict[str, str] = {}
        for state in players:
            self.add(state.player_id, state.name)

    def add(self, player_id: str, name: str) -> None:
        self.ids.setdefault(player_id.casefold(), player_id)
        self.names.setdefault(self.key(name), player_id)

    def same(self, player_id: str, name: str) -> tuple[str, str] | None:
        """What of `player_id` / `name` a player here has too ("id" or "name"), and that player's id; None when they may
        join: two ids that differ only in case are one file on some file systems, and two names that fold
        alike (`fold_name`: compatibility forms, invisible characters and case) cannot be told apart by a reader."""
        for what, other in (("id", self.ids.get(player_id.casefold())), ("name", self.names.get(self.key(name)))):
            if other is not None and other != player_id:
                return what, other
        return None

    def clash(self, player_id: str, name: str) -> str | None:
        """Why `player_id` / `name` may not join (`same`), for the caller that gave them; or None."""
        what, other = self.same(player_id, name) or (None, None)
        if what == "id":
            return f"player id {player_id!r} differs from {other!r} only in case"
        if what == "name":
            return (f"another player is already named {name!r} (the same once folded: width, case and invisible "
                    "characters aside), and two players cannot share one")
        return None


def _clash(players, player_id: str, name: str) -> str | None:
    """Why `player_id` / `name` may not join `players` (PlayerState values), or None (`_Names.clash`)."""
    return _Names(players).clash(player_id, name)


def reply_digest(text: str) -> str:
    """The SHA-256 of a reply: of the text as UTF-8."""
    return hashlib.sha256(text.encode("utf-8", "surrogatepass")).hexdigest()


def _text_names(zone_id: str, text: str) -> set[str]:
    """What a host may call a reply without a mark by (`SharedWorld.act`'s `withheld`, `holds_replies`): its zone and
    digest, `<zone id>/<SHA-256>`, or the digest alone, for such a reply of any zone."""
    digest = reply_digest(text)
    return {digest, f"{zone_id}/{digest}"}


def _reply_names(zone_id: str, message: dict) -> set[str]:
    """What a host may call a reply of the engine in the dialogue of `zone_id` by: the commit mark of its turn, and that
    alone; one from before replies had marks, as `_text_names` says. So a text two turns share is never taken for both."""
    mark = message.get(REPLY_COMMIT)
    return {mark} if mark is not None else _text_names(zone_id, message["content"])


def _may_be_of(zone_id: str, withheld) -> set[str]:
    """Those of `withheld` that a turn of `zone_id` may be named by: all but what names another zone (`_text_names`). A plan without a
    mark may be of any of them: replies had marks before plans did."""
    return {name for name in withheld if "/" not in name or name.startswith(zone_id + "/")}


def _withheld_messages(zone_id: str, history: list, withheld: frozenset[str]) -> frozenset[int]:
    """Where in the dialogue of `zone_id` the replies `withheld` names are, each with the player's words it answered."""
    out = set()
    for index, message in enumerate(history):
        if message["role"] == "assistant" and _reply_names(zone_id, message) & withheld:
            out.add(index)
            if index and history[index - 1]["role"] == "user":
                out.add(index - 1)
    return frozenset(out)


def _withheld_plans(history: list, withheld: frozenset[str], any_reply: bool) -> tuple[frozenset[int], bool]:
    """(where in the planner's history of a zone the plans of the turns `withheld` names are, each with the player's words it was
    made for; whether the last turn's is among them). A plan is told by its turn's commit mark. One from before plans had marks
    cannot be told from any other: they are all held back when a reply is that may be of the zone (`any_reply`), in the dialogue
    still or not."""
    out = set()
    for index, message in enumerate(history):
        if message["role"] == "assistant" and (message[REPLY_COMMIT] in withheld if REPLY_COMMIT in message else any_reply):
            out.add(index)
            if index and history[index - 1]["role"] == "user":
                out.add(index - 1)
    return frozenset(out), bool(history) and len(history) - 1 in out


def _is_older(data) -> bool:
    """Whether a player save (or the `previous` state in one) is of the version before each zone had its dialogue."""
    return isinstance(data, dict) and "history" in data


def _validate_talk(data: dict, where: str) -> None:
    for key in ("history", "planner_history"):
        if not _messages_ok(data[key]):
            raise SaveError(f"{where}: {key} must be a list of at most {2 * MAX_HISTORY_TURNS} messages (a role, user "
                            "or assistant, and text)")
    if not isinstance(data["planner_recent"], str) or len(data["planner_recent"]) > 4 * MAX_PLAYER_INPUT_CHARS:
        raise SaveError(f"{where}: planner_recent must be text of at most {4 * MAX_PLAYER_INPUT_CHARS} characters")
    outcome = data["last_outcome"]
    if outcome is not None and not (isinstance(outcome, dict) and set(outcome) == set(OUTCOME_KEYS) and all(
            isinstance(v, list) and len(v) <= OUTCOME_ITEMS
            and all(isinstance(x, str) and len(x) <= OUTCOME_ITEM_CHARS for x in v)
            for v in outcome.values())):
        raise SaveError(f"{where}: last_outcome must be null or the outcome a turn records (its flags and cast)")


def _validate_player(data, where: str, *, allow_previous: bool) -> None:
    # a save of before `met_npcs` has none: nobody met. An earlier version's save holds one dialogue for every zone (OLDER_PLAYER_KEYS), and one written before
    # player-scope shared flags (RFC-0003 §2.1) no `shared_flags`: none established
    older = _is_older(data)
    if not isinstance(data, dict) or not ((set(data) - {DIRECT_KEY, HOST_OWES_KEY, LIVING_KEY}) | {"met_npcs"} == set(PLAYER_KEYS)
                                          or older and set(data) | {"shared_flags"} == set(OLDER_PLAYER_KEYS)):
        raise SaveError(f"{where} is not a save of this format (the-seed/player-save/v1)")
    if data["schema"] != PLAYER_SAVE_SCHEMA:
        raise SaveError(f"{where} is not a {PLAYER_SAVE_SCHEMA} save")
    try:
        _check_player_id(data["player_id"])
    except SharedWorldError:
        raise SaveError(f"{where}: player_id must be a player id") from None
    try:
        _check_player_name(data["name"], key=legacy_name_key)
    except SharedWorldError as failure:
        raise SaveError(f"{where}: name: {failure}") from None
    if not isinstance(data["zone"], str):
        raise SaveError(f"{where}: zone must be a zone id")
    if not older:
        visited = data["visited"]
        if not isinstance(visited, list) or not all(isinstance(z, str) and ZONE_KEY_RE.match(z) for z in visited) \
                or len(set(visited)) != len(visited) or data["zone"] not in visited:
            raise SaveError(f"{where}: visited must be a list of distinct zone ids, the player's zone among them")
        if data["opening"] is not None and data["opening"] not in visited:
            raise SaveError(f"{where}: opening must be one of the zones visited, or null")
        visited = set(visited)
        direct = data.get(DIRECT_KEY, [])
        if not isinstance(direct, list) or not all(isinstance(z, str) and z in visited for z in direct) \
                or len(set(direct)) != len(direct):
            raise SaveError(f"{where}: direct must be a list of distinct zone ids among those visited")
        if not _int_ok(data["state_version"]):
            raise SaveError(f"{where}: state_version must be an integer that is not negative")
        met = data.get("met_npcs", {})
        if not isinstance(met, dict) or not all(
                ZONE_KEY_RE.match(zid) and isinstance(npcs, dict)
                and all(NAME_RE.fullmatch(npc_id) and isinstance(name, str) and name for npc_id, name in npcs.items())
                for zid, npcs in met.items()):
            raise SaveError(f"{where}: met_npcs must map a zone id to the NPCs met there, each id with the name shown")
        if not isinstance(data["removing"], bool):
            raise SaveError(f"{where}: removing must be true or false")
        try:
            living = data.get(LIVING_KEY, {HEARD_KEY: 0})
            heard = living.get(HEARD_KEY) if isinstance(living, dict) else None
            if isinstance(heard, dict):           # (one number for all of them, as a version before wrote it, is judged as it is)
                if not heard or not all(isinstance(zid, str) and ZONE_KEY_RE.match(zid) and _int_ok(minute) for zid, minute in heard.items()):
                    raise ValueError("living: heard must map a zone to the minute of a ring")
                living = {**living, HEARD_KEY: 0}
            check_living(None, living, of=("player",))
        except ValueError as failure:
            raise SaveError(f"{where}: {failure}") from None
        if data.get(HOST_OWES_KEY, True) is not True or HOST_OWES_KEY in data and not data["removing"]:
            raise SaveError(f"{where}: {HOST_OWES_KEY} is true, of a player being removed, or not there")
    flags = data["personal_flags"]
    if not isinstance(flags, dict):
        raise SaveError(f"{where}: personal_flags must map a zone id to its flags")
    for zid, names in flags.items():
        if not isinstance(zid, str) or not ZONE_KEY_RE.match(zid):
            raise SaveError(f"{where}: personal_flags: a zone key must be a zone id")
        _check_flag_list(names, f"{where}: personal_flags[{zid!r}]")
    shared = data.get("shared_flags", [])
    if not isinstance(shared, list) or not all(isinstance(ref, str) and SHARED_REF_RE.match(ref) for ref in shared) \
            or len(set(shared)) != len(shared):
        raise SaveError(f"{where}: shared_flags must be a list of distinct <zone_id>/<flag> names")
    for key in ("turns", "cursor", "world_version"):
        if not _int_ok(data[key]):
            raise SaveError(f"{where}: {key} must be an integer that is not negative")
    zones, entry_keys = data["zones"], {"consolidated_day"} if older else set(TALK_KEYS)
    if not isinstance(zones, dict) or not all(isinstance(zid, str) and ZONE_KEY_RE.match(zid) and isinstance(entry, dict)
                                              and set(entry) == entry_keys for zid, entry in zones.items()):
        raise SaveError(f"{where}: zones must map a zone id to an object of {', '.join(sorted(entry_keys))}")
    if older:
        if not all(_int_ok(entry["consolidated_day"]) for entry in zones.values()):
            raise SaveError(f"{where}: zones: a consolidated_day must be an integer that is not negative")
        _validate_talk(data, where)
    else:
        for zid, entry in zones.items():
            _validate_talk(entry, f"{where}: zones[{zid!r}]")
    if data["commit"] is not None and not (isinstance(data["commit"], str) and COMMIT_RE.match(data["commit"])):
        raise SaveError(f"{where}: commit must be the id of a committed turn, or null")
    replies = data["last_replies"]
    if not isinstance(replies, dict) or not all(isinstance(k, str) and ZONE_KEY_RE.match(k) and isinstance(v, str)
                                                and len(v) <= LAST_REPLY_CHARS for k, v in replies.items()):
        raise SaveError(f"{where}: last_replies must map a zone id to text of at most {LAST_REPLY_CHARS} characters")
    previous = data["previous"]
    if previous is not None:
        if not allow_previous:
            raise SaveError(f"{where}: previous: a previous state holds no previous state of its own")
        _validate_player(previous, f"{where}: previous", allow_previous=False)
        if previous["player_id"] != data["player_id"]:    # it becomes this player's state, and names the file written
            raise SaveError(f"{where}: previous: it is not a state of the same player")


def _player_from_json(data: dict) -> PlayerState:
    """The player state of a checked player save. One of an earlier version is read as it is kept now (`older`): its one
    dialogue is that of the zone the player is in; the zones visited are those it holds anything of; the opening of the
    player's zone is to be shown when they never had a reply there, and the version of the state is its turns (a host
    that kept these itself says better: `SharedWorld.adopt_player`); its `previous` state likewise."""
    older, previous = _is_older(data), data["previous"]
    if older:
        talk = ZoneTalk(**{key: copy.deepcopy(data[key]) for key in TALK_KEYS})
        talks = {data["zone"]: talk} if talk else {}
        visited = sorted({*data["personal_flags"], *data["last_replies"], *data["zones"]} - {data["zone"]}) + [data["zone"]]
        opening, version = None if data["zone"] in data["last_replies"] else data["zone"], data["turns"]
    else:
        talks = {zid: ZoneTalk(**copy.deepcopy(entry)) for zid, entry in data["zones"].items()}
        visited, opening, version = list(data["visited"]), data["opening"], data["state_version"]
    if previous is not None:
        older = older or _is_older(previous)
        previous = _player_from_json(previous).to_json()
    living = copy.deepcopy(data.get(LIVING_KEY, {}))
    if HEARD_KEY in living and not isinstance(living[HEARD_KEY], dict):      # a version before did not keep where: whatever rang by then was heard
        living[HEARD_KEY] = dict.fromkeys(visited, living[HEARD_KEY])
    return PlayerState(data["player_id"], data["name"], data["zone"],
                       {zid: set(names) for zid, names in data["personal_flags"].items()}, talks,
                       dict(data["last_replies"]), turns=data["turns"], cursor=data["cursor"],
                       world_version=data["world_version"], previous=previous, commit=data["commit"],
                       shared_flags=set(data.get("shared_flags", [])), visited=visited, opening=opening,
                       state_version=version, met_npcs=copy.deepcopy(data.get("met_npcs", {})),
                       direct=list(data.get(DIRECT_KEY, [])), removing=data.get("removing", False),
                       host_owes=data.get(HOST_OWES_KEY, False), living=living, older=older)


# --------------------------------------------------------------------------- the save directory


class SharedSave:
    """`saves/<world>/`: `world.json` (the-seed/world-save/v1), `players/<id>.json` (the-seed/player-save/v1) and
    `memory/`. `root` is the save directory as a SaveRoot (it is not closed here unless opened by `SharedSave.open`).
    Each file is written atomically through `SaveRoot.write_atomic`; the world file and a player file are separate
    files, never one half-written. A world that may write has the save as `hold` gives it: with a lease of its own
    (`theseed.fs.Lease`), through which everything it writes goes, for as long as it is open. What it holds in memory is what
    is on the disk, because nobody else writes there; and once it is closed, by whatever way, it writes nothing."""

    def __init__(self, root: SaveRoot, *, owned: bool = False):
        self.root = root
        self._owned = owned
        #: the lease this is held by (`hold`), None for the save as nobody holds it
        self.lease: Lease | None = None
        #: (of the save as nobody holds it) what `hold` last gave
        self._held: SharedSave | None = None
        #: the one world that may write here (`claim`)
        self._world = None
        self._claiming = threading.RLock()
        #: whether a temporary file may be there: a whole player file, or world.json, a write that stopped never renamed
        #: (`sweep`). A write that fails takes its own away when it can; a process that ends takes nothing away
        self.temps = False

    @classmethod
    def open(cls, path, *, create: bool = False) -> "SharedSave":
        return cls(SaveRoot.open(path, create=create), owned=True)

    def hold(self) -> "SharedSave":
        """The save as the one that may write it has it: the directory's exclusive lock (`SAVE_LOCK`, the one a single-player save
        has too) is held, with a lease of its own, until that is closed. SaveError when another world, or another session,
        holds it: two that wrote one save would each take back what the other committed. A process that ends lets go of it,
        however it ends."""
        if self.lease is not None:
            if self.lease.refusal() is not None:
                raise SaveError(self.lease.refusal())
            return self
        with self._claiming:
            held = self._held
            if held is not None and held.lease.open:
                if held._world is not None:
                    raise SaveError(IN_USE)
                return held
            try:
                lease = self.root.take_lease(SAVE_LOCK, timeout=LOCK_WAIT)
            except (LeaseHeld, TimeoutError):
                raise SaveError("the save directory is in use: another world or play session holds its lock (a world is "
                                "closed before it is opened again)") from None
            except LeaseEnded as over:            # (a process that was forked)
                raise SaveError(str(over)) from None
            except OSError as failure:
                raise SaveError(f"the save directory cannot be locked ({failure.strerror or type(failure).__name__})") from None
            held = SharedSave(self.root.leased(lease), owned=self._owned)
            held.lease, held.temps = lease, self.temps
            self._held = held
            return held

    def claim(self, world) -> "SharedSave":
        """The save, held (`hold`) for `world` alone until it is closed: two worlds over one save would each go on from a state
        of their own, and write over the other's. SaveError while another has it."""
        held = self.hold()
        with held._claiming:
            if held._world is not None and held._world is not world:
                raise SaveError(IN_USE)
            held._world = world
        return held

    def give_up(self, why: str) -> None:
        """(held) Nothing is written by this any more, for `why`: the lease is ended, once whatever is being changed is changed
        whole (`Lease.end`), and the lock let go of. The root stays open."""
        self.lease.end(why)
        if not self.root.closed:
            self.root.give_back(SAVE_LOCK, self.lease)

    def close(self) -> None:
        """Let go of the save, by whoever has it (`give_up`: a world that has it open is closed with it), and of the root when it
        was opened here."""
        for held in (self, self._held):
            if held is not None and held.lease is not None:
                held.give_up(CLOSED)
        if self._owned:
            self.root.close()

    @contextlib.contextmanager
    def _to_write(self):
        """The save to write by: this, held; or, of one nobody holds, held for the block alone. What its host holds (`hold`) stays
        held."""
        if self.lease is not None:
            yield self
            return
        with self._claiming:
            theirs = self._held is not None and self._held.lease.open
            held = self.hold()
            try:
                yield held
            finally:
                self.temps = held.temps
                if not theirs:
                    held.give_up("the save was held for one write")

    def has_world(self) -> bool:
        """Whether there is a world; SaveError when that cannot be told."""
        return _there(self.root, WORLD_FILE) is not None

    def read_world(self) -> dict:
        data = _read_json(self.root, WORLD_FILE, MAX_WORLD_SAVE_BYTES)
        _validate_world(data)
        return data

    def write_world(self, data: dict) -> None:
        self._put(*self._world_file(data))

    def _put(self, rel: str, payload: bytes) -> None:
        with self._to_write() as held:
            try:
                held.root.write_atomic(rel, payload)
            except BaseException:
                held.temps = True
                raise

    def sweep(self) -> None:
        """(held, and no write under way) Remove every temporary file of an atomic write from the save and
        its players/ (`.seed-save-<hex>.tmp`: nobody else writes there, so each was left by a write that stopped), and
        every file an accepted pack change kept (CHANGE_DIR: the world has the change by now, or was opened without it):
        each may hold a player's whole file, their words with it. SaveError, naming nobody, when one could not be removed or looked
        for: the others are gone, and `temps` stays set. (NPC memory's go with a group, and with `expire_log`.)"""
        if self.lease is None:
            with self._to_write() as held:
                held.sweep()
            return
        left = 0
        for directory in ("", f"{PLAYERS_DIR}/", f"{CHANGE_DIR}/"):
            try:
                entries = self.root.listdir(directory.rstrip("/") or ".", limit=4 * MAX_PLAYERS)
            except (OSError, BudgetSpent):
                left += 1
                continue
            stuck = left
            for entry in sorted(entries, key=lambda e: e.name == CHANGE_RECORD):       # what says of the others goes last
                if entry.name == CHANGE_RECORD and left > stuck:
                    left += 1
                elif entry.kind == "file" and (TEMP_NAME_RE.match(entry.name) or directory.startswith(CHANGE_DIR)):
                    try:
                        self.root.remove(directory + entry.name)
                    except OSError:
                        left += 1
        if left:
            raise SaveError("temporary files a write that stopped left in the save could not all be removed: they may hold "
                            "what a player did")
        self.temps = False

    def keep_before_change(self, players: list[PlayerState], before: dict, after: dict) -> bytes:
        """(an accepted pack change, before any player file changes) Keep each of `players`' files as it is now, byte for byte,
        in CHANGE_DIR, then the record of the change (CHANGE_RECORD): what world.json is before it (`before`, its lock) and
        what it is once the change is taken (`after`, what it will hold), and for each player what was kept and what is about
        to be written over it. Without the record no file has changed yet; it is the first thing written after the copies and
        the last that goes. The bytes world.json is to be written with."""
        payload = self._world_file(after)[1]
        record: dict = {"before": {"world": _sha256(self._world_bytes()), "pack": _digest(before)},
                        "after": {"world": _sha256(payload), "pack": _digest(after["pack"])}, "players": {}}
        for state in players:
            rel = f"{PLAYERS_DIR}/{state.player_id}.json"
            kept = self.root.read_bytes(rel, limit=MAX_PLAYER_SAVE_BYTES)
            self._put(f"{CHANGE_DIR}/{state.player_id}.json", kept)
            record["players"][state.player_id] = {"kept": _sha256(kept), "written": _sha256(self._player_file(state.to_json())[1])}
        self._put_record(record)
        return payload

    def write_world_bytes(self, payload: bytes) -> None:
        self._put(WORLD_FILE, payload)

    def _put_record(self, record: dict) -> None:
        record = {"schema": CHANGE_SCHEMA, **record}
        self._put(f"{CHANGE_DIR}/{CHANGE_RECORD}", _payload({**record, "sum": _digest(record)}, "the record of the pack change",
                                                            MAX_WORLD_SAVE_BYTES))

    def change_is_over(self) -> str | None:
        """What an accepted pack change kept is of no use any more (it was taken, or given up and put back): it goes (`sweep`), or,
        where it cannot, the record says that it is over, so that a world.json written since is no riddle to a later open
        (`before_change`). SaveError when neither can be: then no world may go on, for the next open could not tell. What could
        not be removed, or None."""
        try:
            self.sweep()
            return None
        except SaveError as failure:
            if self.change_files():
                try:
                    self._put_record({**self._change_record(), "over": True})
                except (OSError, SaveError):
                    raise SaveError(f"what a pack change kept in {CHANGE_DIR}/ can neither be removed nor be said to be over: the "
                                    "world is not opened until one of them can be") from None
            return str(failure)

    def _world_bytes(self) -> bytes:
        try:
            return self.root.read_bytes(WORLD_FILE, limit=MAX_WORLD_SAVE_BYTES)
        except OSError as failure:
            raise SaveError(f"{WORLD_FILE} cannot be read ({failure.strerror or type(failure).__name__})") from None

    def change_files(self) -> list[str]:
        """What an accepted pack change keeps in CHANGE_DIR, but for temporary files; SaveError when it cannot be told."""
        try:
            return sorted(e.name for e in self.root.listdir(CHANGE_DIR, limit=2 * MAX_PLAYERS) if not TEMP_NAME_RE.match(e.name))
        except (OSError, BudgetSpent) as failure:
            raise SaveError(f"{CHANGE_DIR}/ cannot be listed ({type(failure).__name__})") from None

    def _change_record(self) -> dict:
        """The record of a pack change as it was written ({} when there is none); SaveError when it is not."""
        where = f"{CHANGE_DIR}/{CHANGE_RECORD}"
        if _there(self.root, where) is None:
            return {}
        record = _read_json(self.root, where, MAX_WORLD_SAVE_BYTES)
        body = {key: value for key, value in record.items() if key != "sum"} if isinstance(record, dict) else {}
        if body.get("schema") != CHANGE_SCHEMA or record.get("sum") != _digest(body):
            raise SaveError(f"{where} is not the record of a pack change as it was written: whether it was finished is not known, "
                            f"and what it kept stays in {CHANGE_DIR}/")
        return body

    def before_change(self) -> dict[str, bytes]:
        """The player files an accepted pack change wrote and never finished, by player id, each as it was before
        (`keep_before_change`): world.json, which the change writes once, at its end, is still the one it began from. (Once it is
        over, a player's file written since is the later word and is left out.) Nothing is given of a change that was taken
        (world.json is the one it wrote, and each player's file too: nobody played since) or is over (`change_is_over`).
        SaveError, and all of it stays where it is, when what is there does not tell for certain, world.json or a player's file
        neither of its two too: a player's flags may be nowhere else."""
        names = self.change_files()
        if not names:
            return {}
        if CHANGE_RECORD not in names:                    # the copies alone: every file is still what its copy is
            for n, name in enumerate(names, 1):
                if self._bytes_of(f"{PLAYERS_DIR}/{name}", MAX_PLAYER_SAVE_BYTES) != self._bytes_of(f"{CHANGE_DIR}/{name}",
                                                                                              MAX_PLAYER_SAVE_BYTES):
                    raise SaveError(f"file {n} of {len(names)}, by name, in {CHANGE_DIR}/ is not the player's file as it is now, "
                                    f"and no {CHANGE_RECORD} says why: a pack change may have stopped there")
            return {}
        body, world = self._change_record(), _sha256(self._world_bytes())
        over = "over" in body
        if "players" not in body or over and world != body["before"]["world"]:
            return {}                                     # nobody's file was written over, or it is over
        taken = world == body["after"]["world"]
        if not taken and world != body["before"]["world"]:
            raise SaveError(f"{WORLD_FILE} is neither the one a pack change that stopped began from nor the one it was to write, so "
                            f"what it kept in {CHANGE_DIR}/ cannot be told to be older or newer than it: put the {WORLD_FILE} "
                            "of that moment back, or a whole backup of the save")
        where, players = f"{CHANGE_DIR}/{CHANGE_RECORD}", body["players"]
        out = {}
        for n, (pid, entry) in enumerate(sorted(players.items()), 1):
            now = self._bytes_of(f"{PLAYERS_DIR}/{pid}.json", MAX_PLAYER_SAVE_BYTES)
            if now is not None and _sha256(now) == entry["written"] and taken:
                continue                                  # the change was taken, and this is what it made of them
            if now is None or _sha256(now) != entry["written"]:
                if over or not taken and now is not None and _sha256(now) == entry["kept"]:
                    continue
                raise SaveError(f"{where}: player {n} of {len(players)}, by player id: their file is neither what it was before the "
                                f"change nor what the change wrote, and nobody plays before a change is finished: it was damaged. "
                                f"What it was before is in {CHANGE_DIR}/, and stays there")
            kept = self._bytes_of(f"{CHANGE_DIR}/{pid}.json", MAX_PLAYER_SAVE_BYTES)
            if over and kept is None:                     # it went when the change was over
                continue
            if kept is None or _sha256(kept) != entry["kept"]:
                raise SaveError(f"{where}: player {n} of {len(players)}, by player id: their file as it was before the change is not "
                                "there any more, or is not what was kept")
            out[pid] = kept
        return out

    def _bytes_of(self, rel: str, limit: int) -> bytes | None:
        """The bytes of a file, None when it is not there; SaveError when it cannot be read."""
        try:
            return self.root.read_bytes(rel, limit=limit)
        except FileNotFoundError:
            return None
        except OSError as failure:
            raise SaveError(f"a player's file cannot be read ({failure.strerror or type(failure).__name__})") from None

    def put_back(self, kept: dict[str, bytes]) -> None:
        for pid, data in kept.items():
            self._put(f"{PLAYERS_DIR}/{pid}.json", data)

    def list_players(self) -> list[str]:
        """The player ids of `players/` (`player_files`)."""
        return sorted(pid for pid, _ in self.player_files())

    def player_files(self) -> list[tuple[str, str]]:
        """(player id, where the file is) of every player save in `players/`, by file name. Where is the file's place
        in the directory by name (`file 3 of 12, by name, in players/`, the third of `LC_ALL=C ls players`): what an
        open that is refused says of a file, so whoever runs the world finds it, and the message, which ends in a log,
        names no player (the file's name is their id). A temporary file of an atomic write a process left behind when
        it ended (`.seed-save-<hex>.tmp`) is no player save and is passed over (not counted either); anything else that
        is not `<player id>.json` is a SaveError, as is a `players` that is not a directory or holds more than
        MAX_PLAYERS entries."""
        out = []
        try:
            entries = self.root.listdir(PLAYERS_DIR, limit=MAX_PLAYERS + 64)
        except BudgetSpent:
            raise SaveError(f"{PLAYERS_DIR}/ holds more entries than a world has players ({MAX_PLAYERS})") from None
        except OSError as failure:
            raise SaveError(f"{PLAYERS_DIR}/ cannot be listed ({failure.strerror or type(failure).__name__})") from None
        entries = sorted((e for e in entries if not (e.kind == "file" and TEMP_NAME_RE.match(e.name))),
                         key=lambda e: e.name)
        for n, entry in enumerate(entries, 1):
            where = f"file {n} of {len(entries)}, by name, in {PLAYERS_DIR}/"
            if entry.kind != "file" or not entry.name.endswith(".json"):
                raise SaveError(f"{where}: a player save is a file named <player id>.json")
            pid = entry.name[:-len(".json")]
            try:
                _check_player_id(pid)
            except SharedWorldError:
                raise SaveError(f"{where}: a player save is named by a player id") from None
            out.append((pid, where))
        if len(out) > MAX_PLAYERS:
            raise SaveError(f"{PLAYERS_DIR}/ holds more player saves than a world has players ({MAX_PLAYERS})")
        return out

    def read_player(self, player_id: str, *, where: str | None = None, data: bytes | None = None) -> dict:
        """A player's save (or `data`, the bytes of one), checked; SaveError saying `where` it is (its path in the save, which
        names the player, when None)."""
        rel = f"{PLAYERS_DIR}/{player_id}.json"
        where = rel if where is None else where
        data = _read_json(self.root, rel, MAX_PLAYER_SAVE_BYTES, where) if data is None else _json_of(data, where)
        _validate_player(data, where, allow_previous=True)
        if data["player_id"] != player_id:         # (and so its previous state's: `_validate_player`)
            raise SaveError(f"{where}: player_id does not match its file name")
        return data

    def write_player(self, data: dict) -> None:
        self._put(*self._player_file(data))

    @staticmethod
    def _player_file(data: dict) -> tuple[str, bytes]:
        """(the file, its bytes) a player state is written as; SaveError when it would not be read back."""
        rel = f"{PLAYERS_DIR}/{data['player_id']}.json"
        _validate_player(data, rel, allow_previous=True)
        return rel, _payload(data, rel, MAX_PLAYER_SAVE_BYTES)

    @staticmethod
    def _world_file(data: dict) -> tuple[str, bytes]:
        """(the file, its bytes) a world layer is written as; SaveError when it would not be read back."""
        _validate_world(data)
        return WORLD_FILE, _payload(data, WORLD_FILE, MAX_WORLD_SAVE_BYTES)

    def check_player(self, player: dict) -> None:
        """SaveError when a player state could not be written as a file that is read back; nothing is written."""
        self._player_file(player)

    def check_commit(self, player: dict, world: dict) -> None:
        """SaveError when either file of a turn's commit could not be written as one that is read back (its size, its
        shape): both are judged before the first of them is written (RFC-0003 §2.7), so a world.json too large never
        leaves a player file whose one rollback state was spent on a turn that did not happen. Nothing is written."""
        self._player_file(player)
        self._world_file(world)


# --------------------------------------------------------------------------- the world lock and one turn's transaction


class _TurnTxn:
    """One turn's hold on the world lock, from the commit check to the save. `commit_flags` takes the lock (`acquire`)
    and leaves it held once the new world layer is staged; the shared world writes the player file and the world file,
    installs the player state and releases the lock, or rolls the staged layer back and releases it. `base_layer` is
    the layer the turn read; `prior_layer` the one it was committed on (the newest, under the lock: other turns and
    the clock may have changed it since the read), the only one a failed save may put back; `commit_id` marks this
    turn in the player save and the world layer's `commits` alike."""

    def __init__(self, owner: "SharedWorld", player_id: str, base_player: PlayerState, base_layer: WorldLayer,
                 commit_check=None):
        self.owner = owner
        self.commit_check = commit_check
        self.lock = owner._state_lock
        self.player_id = player_id
        self.base_player = base_player
        self.base_layer = base_layer
        self.helpers = owner._bag_helpers(base_player)
        self.prior_layer: WorldLayer | None = None
        self.commit_id = secrets.token_hex(16)
        self.holding = False
        self.new_layer: WorldLayer | None = None
        self.accepted: tuple[str, ...] = ()
        self.world_accepted: tuple[str, ...] = ()
        self.personal_accepted: tuple[str, ...] = ()
        self.revalidated = False
        self.cast: frozenset[str] = frozenset()
        #: what of the turn did not hold any more, for the world had changed by its commit; None when it holds
        self.overtaken: Meanwhile | None = None
        #: the session that plays the turn: what it wrote (`Session.writing`) is told to the commit check
        self.session: Session | None = None
        #: the change of the world this turn is from its commit on, its memory included: until it is left (`_act_in_zone`) the
        #: save is given to nobody else (`SharedWorld._writing`)
        self.inside = contextlib.ExitStack()

    def acquire(self) -> None:
        self.lock.acquire()
        self.holding = True

    def release(self) -> None:
        if self.holding:
            self.holding = False
            self.lock.release()


class _ZoneGate:
    """Who plays in a zone now: at most `most` turns at a time, or one that has the zone to itself (`alone`: the turn that
    consolidates a day, RFC-0003 §2.3, which reads what the NPCs remember and writes it back after its save, so nothing may
    be remembered beside it). One that waits for the zone to itself goes before those that come after it."""

    def __init__(self, most: int):
        self.most, self.inside, self.taken, self.wanted = most, 0, False, 0
        self.cond = threading.Condition()

    @contextlib.contextmanager
    def enter(self, alone: bool):
        with self.cond:
            if alone:
                self.wanted += 1
                try:
                    while self.inside:
                        self.cond.wait()
                finally:
                    self.wanted -= 1
                    self.cond.notify_all()
                self.taken = True
            else:
                while self.taken or self.wanted or self.inside >= self.most:
                    self.cond.wait()
            self.inside += 1
        try:
            yield
        finally:
            with self.cond:
                self.inside -= 1
                self.taken = False
                self.cond.notify_all()


class _SharedZoneWorld(World):
    """One player's view of their zone for one turn: the zone's World (rules, NPCs, places) over the flags the player
    sees: the zone's world-scope flags (the world layer) and the player's own personal flags. `commit_flags` is the
    commit of the turn's transaction (RFC-0003 §2.3): under the world lock, if the world layer changed since the turn
    read it (`read_version`), the view is refreshed and the cast and the proposed flags are revalidated against the new
    state; a refusal returns the reasons (the Session discards the turn) and a pass writes the new layer (its version
    raised, its turn counted, the turn's and flags' events appended) as staged for the save."""

    def __init__(self, zone, *, seed: int, layer: WorldLayer, player: PlayerState, txn: _TurnTxn | None, living: dict,
                 world_pairs: dict | None = None, ref_scopes: dict | None = None, player_pairs: dict | None = None,
                 away=lambda layer: (frozenset(), frozenset())):
        super().__init__(zone, seed=seed, start_minute=layer.minute)
        #: what the NPCs of the whole pack who do not appear to this player yet are called, and those who have left, by the very layers
        #: this turn reads, and by those it is judged by at its commit (`SharedWorld._away`)
        self._away_by, self._away = away, away(layer)
        #: every player-layer exclusive pair of the pack (`player_layer_pairs`): judged in this player's layer
        self.player_pack_pairs = player_pairs if player_pairs is not None else {}
        #: this player's personal flags of every zone (zone id -> flags): what a player-layer pair is checked against
        self._player_zones = {zid: set(flags) for zid, flags in player.personal_flags.items()}
        #: the scope of every shared flag of the pack (`ref_scopes_of`): which layer `<owner>/<flag>` is read in
        self.ref_scopes = dict(ref_scopes or {})
        zid = self.zone_identity()[1] or ""
        self.zone_key = zid
        self.txn = txn
        #: every world-layer exclusive pair of the pack, whatever zone declares it (`world_layer_pairs`)
        self.pack_pairs = world_pairs if world_pairs is not None else {}
        self._layer = layer
        self.audience = f"player:{player.player_id}"
        self.player_name = player.name
        self.read_version = layer.version
        self._personal_flags = set(player.personal_flags.get(zid, ()))
        #: the player-scope shared flags this player established (`PlayerState.shared_flags`)
        self._personal_shared = set(player.shared_flags)
        self._world_flags: set[str] = set()
        self.flags = self._view_flags(layer)
        self.shared_flags = self._view_shared(layer)
        self.last_reply = player.last_replies.get(zid, "")
        self.hold_living(living)

    def absent_names(self) -> set[str]:
        return copy.copy(self._away[0])

    def gone_names(self) -> set[str]:
        return copy.copy(self._away[1])

    def _view_flags(self, layer: WorldLayer) -> set[str]:
        self._world_flags = set(layer.world_flags.get(self.zone_key, ()))
        return self._world_flags | set(self._personal_flags)

    def _view_shared(self, layer: WorldLayer) -> set[str]:
        """The shared flags this player reads as `<owner>/<flag>` (RFC-0003 §2.1): the world layer's (`scope: world`
        shared flags, every player's) and their own (`scope: player`, this player's alone)."""
        return set(layer.shared_flags) | set(self._personal_shared)

    def excludes_hold(self, flag: str, ref: str) -> bool:
        """Exclusivity within one layer only: `ref` holds against `flag` when it belongs to the layer `flag` would be
        established in (a shared flag `<owner>/<flag>` has its owner's scope) and holds there: the zone's world flags
        and the world layer's shared flags for a world flag, this player's personal flags and own shared flags for a
        personal one. A pair of a player flag and a world flag is a strict-audit error (RFC-0003 §2.5), so a loaded
        pack holds none; one that is met here is not checked."""
        scope = self.rule_scope(ref)
        if scope != self.rule_scope(flag):
            return False
        if "/" in ref:
            return ref in (self._layer.shared_flags if scope == "world" else self._personal_shared)
        return ref in (self._world_flags if scope == "world" else self._personal_flags)

    def world_key_holds(self, key: tuple) -> bool:
        """A world-layer flag holds in the world layer this turn sees (`World.blocked_by_exclusivity` reads it for the
        zone's own pairs (`excludes_hold`: within one layer), then for a world flag every world-layer pair of the pack
        that names it, whichever zone declares the pair: both orders are refused alike, the zone that establishes the
        second flag checks it, wherever the pair is written)."""
        return _key_holds(key, self._layer)

    def player_key_holds(self, key: tuple) -> bool:
        """A player-layer flag holds in this player's layer (RFC-0003 §2.5): a player-scope shared flag among their own
        shared flags, a personal flag of a zone among their personal flags of that zone (this zone's as this turn sees
        them). Another player's layer is never read."""
        if key[0] == "shared":
            return key[1] in self._personal_shared
        if key[1] == self.zone_key:
            return key[2] in self._personal_flags
        return key[2] in self._player_zones.get(key[1], ())

    def _refresh(self, layer: WorldLayer) -> None:
        self._layer = layer
        self.minute = layer.minute
        self._hold_layer(layer)
        self.flags = self._view_flags(layer)
        self.shared_flags = self._view_shared(layer)
        self._away = self._away_by(layer)

    def _hold_layer(self, layer: WorldLayer) -> None:
        """What the zone does by itself as `layer` has it; what the player was told of it stays."""
        own = {key: value for key, value in self.living_state().items() if key not in ZONE_KEYS}
        self.hold_living({**own, **layer.living.get(self.zone_key, {})})

    def commit_flags(self, proposals: list[str], cast: set[str], trade: str | None = None) -> tuple[list[str], list[str]]:
        txn = self.txn
        txn.acquire()
        layer = txn.owner.layer
        try:
            txn.owner._require_open()
            txn.inside.enter_context(txn.owner._writing())
        except WorldNeedsReopen:                   # closed meanwhile, or another write of the world could not be judged: so says
            txn.release()                         # the turn (`SharedWorld._act_in_zone`)
            raise
        if self.winning is not None and self.winning in proposals and layer.version != self.read_version:
            # another player's fight, or their turn, came first: this one is won all the same, and its flag is set where it still may be
            self._refresh(layer)
            proposals = self.check_flags(proposals, set(cast))[0]
        if layer.version != self.read_version:
            words = {flag: self.trigger_of(flag) or flag for flag in proposals if isinstance(flag, str)}     # (as this turn was told them)
            self._refresh(layer)
            txn.revalidated = True
            gone = set(cast) - {n.id for n in speakable(self)}
            accepted, rejected = self.check_flags(proposals, set(cast))
            if gone or rejected:                   # all of what does not hold any more, whichever is said first
                txn.overtaken = Meanwhile(tuple((flag, words[flag]) for flag in proposals if flag in self.flags), tuple(sorted(gone)))
                txn.release()
                return [], [CAST_REVALIDATION_REFUSED] if gone else rejected + [FLAGS_REVALIDATION_REFUSED]
        else:
            accepted, rejected = self.check_flags(proposals, set(cast))
            if rejected:
                txn.release()
                return [], rejected
        # what is sold raises no version (it changes what one trade does, and nothing else a turn is judged on), so what is left of it is
        # read here, whatever the version says: of two who want the last one, the second is told so
        self.stock = copy.deepcopy(layer.living.get(self.zone_key, {}).get(STOCK_KEY, {}))
        self.dealt, why = settle_trade(self, trade, accepted, set(cast))
        if why is not None:
            txn.overtaken = Meanwhile(trade=self.trades[trade].name if trade in self.trades else "")
            txn.release()
            return [], [why, FLAGS_REVALIDATION_REFUSED]
        if self.beaten is not None and txn.session.writing is not None:     # (won after somebody else set its flag: what that brings is not theirs)
            txn.session.writing = replace(txn.session.writing, trade=told_of_trade(self.dealt, self.zone))
        if layer.version >= MAX_WORLD_NUMBER or layer.turn >= MAX_WORLD_NUMBER:
            txn.release()
            return [], ["世界的回合數已達上限，不能再提交"]
        before = self._bag, self.stock
        self._keep_bag()
        if txn.commit_check is not None:          # the caller's last word, under the world lock: nothing is written yet
            told = {"player": self.player_to_commit(accepted)} if _takes(txn.commit_check, "player") else {}
            if _takes(txn.commit_check, "written"):
                told["written"] = txn.session.writing
            refusal = txn.commit_check(txn.commit_id, **told)
            if refusal is not None:
                self._bag, self.stock = before
                txn.release()
                return [], [str(refusal)]
        self.finishes, self.brought = self.finished_now(accepted), {flag: self.trigger_of(flag) for flag in accepted}
        new_layer = layer.copy()
        new_layer.turn = layer.turn + 1
        new_layer.commits[txn.player_id] = txn.commit_id
        zid = self.zone_key
        # the day whose end this turn handled is saved with it (no change of what another turn is judged on: the
        # version stays); the consolidations it computed are written after the save (`commit_memory`)
        # (that turn had the zone to itself, so none beside it handled a day: every other leaves it as it is)
        if not txn.session.aside:                  # (one beside them looked at no day, and somebody may have handled one since)
            new_layer.consolidated_days[txn.base_player.zone_id] = txn.session.consolidated_day
        world_accepted = tuple(f for f in accepted if self.rule_scope(f) == "world")
        personal_accepted = tuple(f for f in accepted if self.rule_scope(f) == "player")
        # RFC-0003 §2.2: the version counts what changes another player's judgement: a world flag (and the world event
        # it writes). A turn that changes the player layer alone is counted (`turn`, `commits`) but leaves the version,
        # so no turn in flight elsewhere revalidates for it.
        new_layer.version = layer.version + (1 if world_accepted else 0)
        if self.stock:
            new_layer.set_living(zid, {**new_layer.living.get(zid, {}), STOCK_KEY: self.stock})
        for flag in world_accepted:
            new_layer.world_flags.setdefault(zid, set()).add(flag)
            if self.shared_owner.get(flag) == zid:
                new_layer.shared_flags.add(f"{zid}/{flag}")
        counted = self.counted
        if accepted:
            moved, counted = txn.owner._run_events(new_layer, layer.minute, zid, accepted, counted)
            if moved:                              # (another stage: what other turns are judged on, as a world flag is)
                new_layer.version = layer.version + 1
        # RFC-0003 §2.3, §2.4: no event's text names a player; a private event keeps who acted and where in its
        # internal fields (for whoever runs the host), a public one says "a player"
        zone_name = self.zone.name
        mine = {"zone": zid, "actor": txn.player_id}
        if not self.unlogged:
            new_layer.add_event(self.audience, "turn", f"{PLAYER_WORD}在 {zone_name} 行動", **mine)
        for flag in accepted:
            if self.rule_scope(flag) == "world":
                new_layer.add_event("world", "flag", f"{SOME_PLAYER_WORD}在 {zone_name} 使世界旗標 {flag} 成立")
            else:
                new_layer.add_event(self.audience, "flag", f"{PLAYER_WORD}在 {zone_name} 使旗標 {flag} 成立", **mine)
        txn.prior_layer = layer
        txn.new_layer = new_layer
        txn.accepted = tuple(accepted)
        txn.world_accepted = world_accepted
        txn.personal_accepted = personal_accepted
        txn.cast = frozenset(cast)
        txn.owner.layer = new_layer            # staged: rolled back if the save fails
        self.flags.update(accepted)
        self._layer = new_layer
        self._hold_layer(new_layer)
        self.counted = counted
        self._personal_shared |= {f"{zid}/{f}" for f in personal_accepted if self.shared_owner.get(f) == zid}
        self.shared_flags = self._view_shared(new_layer)
        return accepted, []

    def player_to_commit(self, accepted) -> PlayerState:
        """(under the world lock, the turn past its last check) The player state this commit is about to write, for the
        `commit_check` that takes it: where the player is, their flags with those `accepted` (the zone's own, and the
        shared ones only they read), their turn counted (`PlayerState.turn_counted`: the state's version, the opening)
        and the turn's commit mark, as `SharedWorld._player_after`
        writes them. What is written of the turn's text (the histories, the last reply, the planner's words) is not
        there yet: those are as before the turn. A copy: the check may keep it."""
        txn, zid = self.txn, self.zone_key
        new = txn.base_player.copy()
        for flag in accepted:
            if self.rule_scope(flag) == "player":
                new.personal_flags.setdefault(zid, set()).add(flag)
                if self.shared_owner.get(flag) == zid:
                    new.shared_flags.add(f"{zid}/{flag}")
        if self.zone.items is not None:
            new.living = {**new.living, BAG_KEY: self.bag}
        new.turn_counted(txn.commit_id)
        return new


#: how an event's text speaks of the player who acted: in their own private event, and in a public one (RFC-0003 §2.3:
#: never a name or a player id)
PLAYER_WORD = "玩家"
SOME_PLAYER_WORD = "一位玩家"
#: how an event written before the internal fields began: `玩家 <name> 在 <zone name> …`
_LEGACY_HEAD, _LEGACY_AT = "玩家 ", " 在 "
#: what an event's text ends with: what happened, in the engine's own words. A name stands before it, never in it
_EVENT_END_RE = re.compile(r" (?P<what>行動|(?:使世界旗標|使旗標) (?P<flag>[A-Za-z][A-Za-z0-9_\-]{0,63}) 成立"
                           r"|撤回世界旗標 (?P<gone>[A-Za-z][A-Za-z0-9_\-]{0,63}))\Z")


def _rebuilt_event(text: str, word: str, worlds: dict) -> tuple[str | None, str | None]:
    """(the zone, the text) of an event whose text may hold a player's name, said again without it: what happened is
    read off the end of the text, and where from the pack: the one zone that declares the flag, or whose name the text
    gives right before what happened. Nothing is read off the part that holds the name: names overlap, and may hold a
    zone's name, so where one ends cannot be told. (None, None) when it is not one zone."""
    end = _EVENT_END_RE.search(text)
    if end is None:
        return None, None
    names = {zid: _one_line(world.zone.name) for zid, world in worlds.items() if isinstance(world.zone.name, str)}
    said = [zid for zid, name in names.items() if text[:end.start()].endswith(f"{_LEGACY_AT}{name}")
            or text[:end.start()] == f"{word}在 {name}"]
    flag = end["flag"] or end["gone"]
    found = [zid for zid in names if flag in worlds[zid].allowed_flags] if flag else said
    if len(found) > 1:
        found = [zid for zid in found if zid in said]
    if len(found) != 1:
        return None, None
    return found[0], _one_line(f"{word}在 {names[found[0]]} {end['what']}")


def _cut_whole(text: str, word: str, worlds: dict) -> bool:
    """Whether an event text that does not say what happened to its end (the length an event may have ended it) is sure to
    hold no more than the engine's words: `<word>在 <the name of a zone of the pack> …`, or as much of that as there is.
    Anything else may be what an earlier reading left of a player's name."""
    for world in worlds.values():
        start = f"{word}在 {_one_line(str(world.zone.name))} "
        if start.startswith(text):
            return True
        if text.startswith(start) and any(
                end.startswith(rest) or rest.startswith(f"{end} ") and re.fullmatch(r"[A-Za-z0-9_\-]*(?: 成?)?", rest[len(end) + 1:])
                for rest in [text[len(start):]] for end in ("行動", "使世界旗標", "使旗標", "撤回世界旗標")):
            return True
    return False


def _legacy_event(event: dict, worlds: dict) -> dict:
    """An event of a world.json written before the internal fields (RFC-0003 §2.4), in the new shape: a private one gets
    `actor` (the player of its audience) and `zone` (null when it cannot be told), and a text that began by naming the
    player is said again without the name (`_rebuilt_event`): `玩家在 …` for a private event, `一位玩家在 …` for a public
    one (§2.3); one that cannot be is replaced by a text that says nothing of who or where. So is a text an earlier
    version of this reading cut in the middle of a name (what is left of the name stands before the zone's), though the
    length an event may have cut off its end since (`_cut_whole`). An event already in the new shape is returned as it is."""
    out = dict(event)
    if out.get("kind") == EVENT_KIND:                      # (an author's line: no older version wrote one)
        return out
    audience, text = out.get("audience", ""), out.get("text", "")
    private = audience != "world"
    word = PLAYER_WORD if private else SOME_PLAYER_WORD
    if private and "actor" not in out:
        out["actor"], out["zone"] = audience[len("player:"):], None
    if not isinstance(text, str):
        return out
    end = _EVENT_END_RE.search(text)
    place = text[len(word) + 2:end.start()] if end is not None and text.startswith(f"{word}在 ") else ""
    cut_short = _LEGACY_AT in place and place not in {_one_line(str(world.zone.name)) for world in worlds.values()} \
        or end is None and text.startswith(f"{word}在 ") and not _cut_whole(text, word, worlds)
    if not text.startswith(_LEGACY_HEAD) and not cut_short:
        return out
    zone, said = _rebuilt_event(text, word, worlds)
    out["text"] = said if said is not None else "玩家的一筆舊紀錄" if private else "一則舊的世界事件"
    if private:
        out["zone"] = zone
    return out


def _legacy_events(layer: "WorldLayer", worlds: dict) -> bool:
    """Bring every event of `layer` written before the internal fields to the new shape (`_legacy_event`); True when
    any changed (the next world write writes them so)."""
    changed = False
    for index, event in enumerate(layer.events):
        new = _legacy_event(event, worlds)
        if new != event:
            layer.events[index] = new
            changed = True
    return changed


def _public_event(event: dict) -> dict:
    """What a view of the world events gives of one: its fields less the internal ones (RFC-0003 §2.4)."""
    return {key: event[key] for key in EVENT_KEYS}


def _shared_owners(zone) -> dict[str, str]:
    """The zone's manifest `shared_flags`: flag name -> owner zone id."""
    manifest = zone.world if isinstance(zone.world, dict) else {}
    block = manifest.get("shared_flags") if isinstance(manifest.get("shared_flags"), dict) else {}
    owners = {}
    for name, spec in block.items():
        owner = spec.get("owner") if isinstance(spec, dict) else None
        if isinstance(name, str) and isinstance(owner, str):
            owners[name] = owner
    return owners


def _zone_cycle_minutes(zone) -> int:
    return sum(p.minutes for p in zone._primary)      # type: ignore[attr-defined]


def _policy_for(zones: dict, npc_tiers: dict[str, str] | None = None) -> TierPolicy:
    """The memory policy of the zones; a tier `npc_tiers` gives an NPC (`SharedWorld.create`) is the one it has."""
    policy = TierPolicy(npc_tiers)
    for zid in sorted(zones):
        policy.add_zone(zones[zid])
    return policy


def _attach_memory(memory, zones: dict, npc_tiers: dict[str, str] | None = None):
    """Give a memory store the rule of every zone of the pack (a store without a policy gets one built from them and
    `npc_tiers`; one that brings its policy keeps the tiers it was given), and
    have it keep one group per audience (a store that has no groups keeps its own way, asked by audience)."""
    if memory is None:
        return None
    held = getattr(memory, "policy", None)
    if held is None:
        memory.policy = _policy_for(zones, npc_tiers)
    else:
        for zid in sorted(zones):
            held.add_zone(zones[zid])
    group = getattr(memory, "group_by_audience", None)
    if group is not None:                 # RFC-0003 §2.3: one group per audience (nothing is read or written yet)
        group()
    return memory


def _source_listing(src: SaveRoot, rel: str, room: list[int]) -> list:
    """The entries of `rel` in a single-player save's memory, at most MAX_MEMORY_ENTRIES of them and MAX_RETURN_ENTRIES
    in all (`room`): SaveError past either, or when it cannot be listed."""
    try:
        entries, places = listed_places(src, rel, MAX_MEMORY_ENTRIES)
    except BudgetSpent:
        raise SaveError(f"{rel} holds more than {MAX_MEMORY_ENTRIES} entries: the save is not imported") from None
    except OSError as failure:
        raise SaveError(f"{rel} cannot be read ({failure.strerror or type(failure).__name__})") from None
    room[0] -= places
    if room[0] < 0:
        raise SaveError(f"the memory holds more than {MAX_RETURN_ENTRIES} entries in all: the save is not imported")
    return entries


def _memory_places(src: SaveRoot) -> list[str]:
    """The NPC directories of a single-player save's `memory/`, as a store keeps them: `<npc_id>` and
    `zones/<zone_id>/<npc_id>` (a fixed depth: nothing deeper is walked, and anything else there is left behind)."""
    room = [MAX_RETURN_ENTRIES]
    places = []
    for entry in _source_listing(src, "memory", room):
        if entry.kind != "dir":
            continue
        if entry.name == ZONES_DIR:
            for zone in _source_listing(src, f"memory/{ZONES_DIR}", room):
                if zone.kind == "dir" and _is_zone_id(zone.name):
                    places += [f"{ZONES_DIR}/{zone.name}/{npc.name}"
                               for npc in _source_listing(src, f"memory/{ZONES_DIR}/{zone.name}", room)
                               if npc.kind == "dir" and _is_npc_id(npc.name)]
        elif _is_npc_id(entry.name):
            places.append(entry.name)
    return places


def _event_number(event_id: str) -> int:
    return int(event_id.partition("-")[2])


def _imported_minute(world_minute: int, rule, clock: int, elapsed: int) -> int:
    """The world minute an imported memory event gets (RFC-0003 §2.8): a VENDOR's memory belongs to its zone and is
    held to the shared world's clock (a minute past it would never decay); a memory shared across zones (COMPANION,
    WORLD_UNIQUE) keeps its spacing in the save's `elapsed_minutes` and is aligned to the clock: the event at the
    save's `elapsed_minutes` would be at the clock, `clock - (elapsed - world_minute)`, not before 0 and not past
    the clock."""
    if rule.zone_scoped:
        return min(world_minute, clock)
    return max(0, min(clock, clock - (elapsed - world_minute)))


def _copy_memory(src: SaveRoot, places: list[str], store: SqliteStore, audience: str, turn: int, half_life: int,
                 last_minute: int, elapsed: int) -> int:
    """Copy the NPC memory of a single-player save (`src`'s `memory/`) into the shared save `store` is over (a
    SqliteStore with the pack's policy), every event given the audience `audience`, the player who owned the
    save (RFC-0003 §2.2: whatever audience a line of the file claims, a single-player save's memory is its player's
    alone) and kept in that player's group of the NPC (`SqliteStore.import_memory`). Only what the
    save committed is copied: an event of a turn past `turn` (the save's commit point), and every inference resting on
    one, is left behind, as resuming the save would discard it. The memory is read as a store reads it (a read-only
    SqliteStore over the save): a change of it that was made and not all written yet is made, and a return that is still
    owed is done; the file as it lies there may hold what was forgotten. Of each NPC the events (a line that is not one of
    that NPC's is none) and the consolidation log are taken. The
    core impressions are rebuilt from the events copied (with `half_life`), never copied (a line of the save's could
    cite an event id the ledger lacks, which the next event recorded for the world would then be given); the id counter
    and the intents are not copied either (the next id follows the ledger). What an earlier import that stopped part
    way left in an NPC directory of the target goes first. Only an NPC the pack's policy keeps at that
    place is imported (an NPC of the pack, `_owner_rule` at that place: a directory of an NPC the pack has none of would
    be read by nobody, and would take a place among the entries `memory/` may hold). Each event's minute is
    `_imported_minute`: a VENDOR's is held to `last_minute` (the clock of the imported world, its current zone's),
    a shared memory's keeps its spacing in the save's `elapsed` minutes (aligned to that clock). A ledger whose event
    ids pass MAX_IMPORTED_EVENT_NUMBER is refused (the ids are kept, and the next id follows the largest: a forged
    one would leave the NPC no id to give). SaveError when something cannot be read or written, or a ledger with its
    audiences would be larger than a store reads back. Returns how many events were copied."""
    copied = 0
    try:                                          # as the save's own session would find it, and nothing of it is changed
        source = SqliteStore(src, policy=store.policy, read_only=True)
        source.discard_after(turn, half_life=half_life)
    except (MemoryRuleError, OSError) as failure:
        raise SaveError(f"the memory of the save cannot be read ({failure})") from None
    for place in places:
        npc_id = place.rsplit("/", 1)[-1]
        try:
            events, log = source.events(npc_id), source.log(npc_id)
        except OSError as failure:
            raise SaveError(f"the memory of {npc_id} cannot be read ({failure.strerror or type(failure).__name__})") from None
        except MemoryRuleError as failure:
            raise SaveError(f"the memory of {npc_id} cannot be read ({failure})") from None
        if any(_event_number(e.id) > MAX_IMPORTED_EVENT_NUMBER for e in events):
            raise SaveError(f"the memory of {npc_id} holds an event id past {MAX_IMPORTED_EVENT_NUMBER}: the save is not "
                            "imported")
        gone = dependents(events, {e.id for e in events if e.turn > turn})
        rule = store._owner_rule(place)
        events = [replace(e, audience=audience, world_minute=_imported_minute(e.world_minute, rule, last_minute,
                                                                             elapsed))
                  for e in events if e.id not in gone]
        ledger = "".join(e.line() for e in events).encode("utf-8")
        if len(ledger) > MAX_LEDGER_BYTES:
            raise SaveError(f"the memory of {npc_id} would be {len(ledger)} bytes once each event names its player, more "
                            f"than a store reads back ({MAX_LEDGER_BYTES}): the save is not imported")
        try:
            store.import_memory(npc_id, audience, events, log=log, half_life=half_life)
        except MemoryRuleError as failure:
            raise SaveError(f"the memory of {npc_id} cannot be imported ({failure})") from None
        except OSError as failure:
            raise SaveError(f"the memory of {npc_id} cannot be written "
                            f"({failure.strerror or type(failure).__name__})") from None
        copied += len(events)
    return copied


# --------------------------------------------------------------------------- the shared world


class CommittedView(NamedTuple):
    """The world as it was committed at one moment (`SharedWorld.committed_view`), to be read and never changed."""

    layer: WorldLayer
    player: PlayerState | None


def _checked_count(name: str, value, what: str) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < 1:
        raise SharedWorldError(f"{name} is {what}: a whole number from 1")
    return value


def _checked_rate(rate) -> float | None:
    if rate is not None and (not finite_number(rate) or rate < 0):
        raise SharedWorldError("clock_rate is how many minutes of the world go by in one of the players', or None")
    return rate


class SharedWorld:
    """A shared world over one world pack (`zones`: zone id -> validated Zone, as `theseed.world.zones_of_pack`
    gives). With `save` (a SharedSave) every commit and clock move is written to the save; without one the
    world lives in memory. `memory` is a MemoryStore (its policy gets every zone of the pack), or None.

    `act(player_id, player_input, models)` plays one turn for a player and returns its `TurnResult`. `advance_clock`
    is the server's move of the one world clock; a player's `wait` does not move it. Flags are monotonic (RFC-0002
    §2.7): once established a flag holds for good; there is no withdrawal.
    `visible_events` / `unseen_events` read the world event log as one player may see it."""

    def __init__(self, zones: dict, *, seed: int = 0, layer: WorldLayer | None = None,
                 players: dict[str, PlayerState] | None = None, memory=None, save: SharedSave | None = None,
                 world_id: str | None = None, pack_lock: dict | None = None,
                 npc_tiers: dict[str, str] | None = None, memory_pace: MemoryPace = MemoryPace(),
                 weather_pace: WeatherPace = WeatherPace(), clock_rate: float | None = None, clock_step: int = 1, zone_turns: int = 1):
        if not isinstance(zones, dict) or not zones:
            raise SharedWorldError("a shared world needs at least one zone")
        for zid in zones:
            if not isinstance(zid, str) or not ZONE_KEY_RE.match(zid) or not zid:
                raise SharedWorldError("a zone of a shared world is named by a non-empty zone id")
        _check_zones(zones)
        self.zones = dict(zones)
        #: every night at an inn there is in the pack (`theseed.world.bag.inns`)
        self._inns = inns(self.zones)
        self.seed, self.world_id = seed, world_id
        #: how many of the world's days a memory takes to fade by half, and lie between two consolidations (`MemoryPace`)
        self.memory_pace = memory_pace
        #: how often the weather may change (`WeatherPace`), and how many minutes of the world go by in one of the players'
        #: (`World.clock_rate`; None: not said). Both are the host's, who moves the clock
        self.weather_pace, self.clock_rate = weather_pace, _checked_rate(clock_rate)
        #: how many of its minutes the clock moves at a time (`World.clock_step`)
        self.clock_step = _checked_count("clock_step", clock_step, "how many of its minutes the clock moves at a time")
        #: how many turns may be played in one zone at a time (`_ZoneGate`): the host's too
        self.zone_turns = _checked_count("zone_turns", zone_turns, "how many turns may be played in one zone at a time")
        self.pack_lock = pack_lock if pack_lock is not None else {"files": {}}
        self.layer = layer.copy() if layer is not None else WorldLayer()
        for zid, zone in self.zones.items():
            self.layer.world_flags.setdefault(zid, set())
            # a zone no day is known of (a new world, a zone the pack added): the day it is in counts as handled
            self.layer.consolidated_days.setdefault(zid, self.layer.minute // max(1, _zone_cycle_minutes(zone)))
        self.players: dict[str, PlayerState] = dict(players or {})
        _check_store(memory)
        #: every world-layer exclusive pair of the pack (`_world_pairs`), for each turn's commit
        self._worlds = worlds = {zid: self._world_of(zone) for zid, zone in self.zones.items()}
        self._world_pairs = _world_pairs(worlds)
        #: the scope of every shared flag of the pack (`ref_scopes_of`), for each turn's view
        self._ref_scopes = ref_scopes_of(worlds)
        self._people = people_of(self.zones.values())
        #: what the NPCs are called who wait for a flag somewhere, and those whom a flag of one player ends: nothing that everybody reads
        #: holds a name of theirs (`everybody`)
        self._waiting = frozenset(names_absent((zone.npcs, lambda flag: False, False) for zone in self.zones.values()))
        self._one_by_one = frozenset(name for world in worlds.values() for npc in world.npcs
                                     if any(self._scope_in(world, flag) == "player" for flag in npc.until_flags) for name in names_of(npc))
        #: every player-layer exclusive pair of the pack (`player_layer_pairs`), judged in each player's own layer
        self._player_pairs = player_layer_pairs(worlds)
        self._state_lock = threading.RLock()
        # Views may hold a host lock that commit_check needs under _state_lock. Only copy or replace
        # player references under this leaf lock; never wait for the world, a callback or I/O here.
        self._roster_lock = threading.Lock()
        self._read_roster = None
        self._read_flags = None
        self._bag_reads = {}
        #: zone id -> a World of the zone with no flags, for `_zone_as_seen` alone; as old as this object, as its zones are
        self._bare_zones: dict[str, World] = {}
        #: the zones with an NPC who waits for a flag
        leavers = {name for zone in self.zones.values() for npc in zone.npcs if npc.until_flags for name in names_of(npc)}
        self._gated = tuple(zid for zid, zone in self.zones.items()        # (and where somebody who leaves one zone has a card of another)
                            if any(npc.waits_for or npc.until_flags or leavers.intersection(names_of(npc)) for npc in zone.npcs))
        self._zone_gates = {zid: _ZoneGate(self.zone_turns) for zid in self.zones}
        #: which turns of a fight a writer is asked to tell (`Session.fight_written`): the host's to say
        self.fight_written = "turns"
        #: whether anything of the pack heals: a line that drinks it is the engine's to answer in every zone (`fighting.unhurt`)
        self._heals = any(item.heals for zone in self.zones.values() for item in (zone.items or {}).values())
        self._player_locks = {pid: threading.Lock() for pid in self.players}
        self._removed_locks = weakref.WeakValueDictionary()
        #: who each id is, one who is being removed too: a new object for each `add_player`, so somebody who has the id of one who
        #: is gone is told from them (`remove_player`)
        self._whose: dict[str, object] = {pid: object() for pid in self.players}
        self._closes_memory = False                     # a store this world opened itself (`create` / `open` / import)
        #: why this world must be opened again before it changes anything (`WorldNeedsReopen`), or None
        self.needs_reopen: str | None = None
        #: what `open` has to tell the host: an accepted pack change, memory that could not be brought back
        self.notes: list[str] = []
        #: the players whose file may not hold what this world says (`PlayerFileUnknown`)
        self._unsettled: set[str] = set()
        #: ... and of a write that asked to be told: what it meant to write, and whom to tell (`_write_player`)
        self.unsure: dict[str, tuple] = {}
        #: the players whose file may still hold a turn that was never committed: it could not be written back. An open
        #: passes over that turn, but its words are there until the file is written again (`trim_history`)
        self._uncommitted: set[str] = set()
        #: of each player, the engine's sentences that their last fights used (`Session.told_lately`): in no save, and gone with the player
        self._told_lately: dict[str, list[str]] = {}
        #: the players being removed whose host part (`remove_player`'s `records`) was begun and did not finish: until it
        #: is done their id is nobody's. As this world saw it begin, or an open found it: a file read back may say it too
        #: (`_host_part_owed`)
        self._owed: set[str] = set()
        #: ... and those whose host part was done by this world, though their file still says it is owed until it goes
        self._host_done: set[str] = set()
        #: the players whose file is still of an earlier version: `open` could not write it anew (their next change does)
        self.unmigrated: set[str] = set()
        #: whether world.json is still of an earlier version: `open` could not write it anew, and what it lacks (the days
        #: handled) is read off the players' older files, so no player file changes before it is written
        #: (`_write_world_first`)
        self._world_older = False
        #: the players `open` found being taken out of the world and not out yet: in no list of players, their marks
        #: checked by nobody (`remove_player`)
        self.removing: set[str] = set()
        # last, for nothing after it may fail: a save that is taken is given back by `close` alone
        store = _attach_memory(memory if memory is not False else None, self.zones, npc_tiers)
        if store is not None:
            self.notes.extend(vendor_warnings(store.policy, self.zones.values()))
        #: the save as this world has it (`SharedSave.claim`): one writable world of a save, for as long as it is open
        self.save = save.claim(self) if save is not None else None
        #: what this world changes anything under, until `close` ends it: its hold on the save, or, without one, a lease of its own
        self._life = self.save.lease if self.save is not None else Lease()
        idle = None
        try:
            idle = _idle_store(store, self.save, self.zones, npc_tiers)
            if store is not None:
                belongs(store, self)
            if hasattr(store, "hold_by"):
                store.hold_by(self._life)
        except BaseException as failure:
            if idle is not None:
                idle.close()
            self._life.end("the world could not be made")
            if self.save is not None:
                self.save.give_up("the world could not be made")
            if isinstance(failure, MemoryRuleError):
                raise SaveError(str(failure)) from None
            raise
        #: the memory the world plays with, or None; and the save's own when that is another one: nothing of it is recalled or
        #: recorded, and what is owed to it is done all the same (a deletion, a period that ends, a return to an older
        #: world). Both are changed only while this world is open (`_writing`), whoever has the store by then
        self._gone_kept: tuple = (None, frozenset())                  # (`_gone_for_all`)
        #: whether what the layer was made with, or read with, had events that were due: they are where they are due now, and the next write has it
        self.caught_up = False
        self.memory, self._idle_memory = [LeasedMemory.of(kept, self._writing, self._looked_at) if kept is not None else None
                                          for kept in (store, idle)]
        worlds = self._worlds_with_events(self.layer)
        moves = settle(list(worlds.values()), self.layer.minute)     # a world just made, or read (a flag of an older pack, a stage that is
        if moves:                                                     # shorter now): before anybody is told of it, or sets a flag
            self._note_events(self.layer, worlds, moves)
            self.layer.version += 1
            self.caught_up = True

    # -- construction ------------------------------------------------------------------

    @classmethod
    def create(cls, zones: dict, save_dir=None, *, seed: int = 0, start_minute: int = 0, memory=None,
               pack_lock: dict | None = None, world_id: str | None = None,
               npc_tiers: dict[str, str] | None = None, memory_pace: MemoryPace = MemoryPace(),
               weather_pace: WeatherPace = WeatherPace(), clock_rate: float | None = None, clock_step: int = 1, zone_turns: int = 1) -> "SharedWorld":
        """A new shared world over the zones of the pack. With `save_dir` the save is made there (it must hold no
        world.json yet, no single-player save, and no player save or memory either: `open` would take them for this
        world's) and its `world.json` written at once. The directory's exclusive lock is held from here to `close`
        (`SharedSave.hold`), as `open` and `import_save` hold it: a second world over it is a SaveError. `world_id` is the manifest's (every zone's); another one is a SharedWorldError. `memory`: a MemoryStore; None, the save's own memory (a
        SqliteStore over `save_dir`, opened and closed by this world; no memory without a save); False, no memory.
        `npc_tiers` (`open` takes it too): the memory tier of NPCs by id
        for a host that decides it, over what the pack says (`TierPolicy`: given explicitly); an NPC it does not name has
        its persona's, AMBIENT without one. It is no part of the save: a memory kept under a tier an NPC no longer has
        stays where it is, unread, and a deletion or a return to an older save still reaches it.
        `weather_pace` (how often the weather may change) and `clock_rate` (how many minutes of the world go by in one of the
        players': what a request says of how long it is until an hour of the day is in theirs) and `clock_step` (how many of
        its minutes the host moves the clock at a time: an hour it passes over is not promised), which `open` and `import_save`
        take too, are the host's: no part of the save, and they may be others at every open.
        `memory_pace` (`open` and `import_save` take it too) is the host's as well: no part of the save, and it may be
        another at every open."""
        if isinstance(start_minute, bool) or not isinstance(start_minute, int) or not 0 <= start_minute \
                <= MAX_WORLD_NUMBER:
            raise SharedWorldError("the start minute is a whole number that is not negative")
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise SharedWorldError("the seed must be an integer")
        _check_zones(zones)
        world_id = world_id if world_id is not None else _world_id_of(zones)
        try:
            _check_world_id(zones, world_id)
        except SaveError:
            raise SharedWorldError("the world id is not the one the pack's manifest states (every zone's): `open` "
                                   "would refuse the save") from None
        _check_store(memory)
        save = place = None
        if save_dir is not None:
            place = SharedSave.open(save_dir, create=True)
        store, owned = None, False
        try:
            if place is not None:
                _check_new_place(place)               # before a lock file is made there, and again once it is held
                save = place.hold()
                _check_new_place(save)
            store, owned = _own_store(memory, save, zones, npc_tiers)
            layer = WorldLayer(minute=start_minute)
            world = cls(zones, seed=seed, layer=layer, memory=store, save=save, world_id=world_id, pack_lock=pack_lock,
                        npc_tiers=npc_tiers, memory_pace=memory_pace, weather_pace=weather_pace, clock_rate=clock_rate, clock_step=clock_step, zone_turns=zone_turns)
            world._closes_memory = owned
            if save is not None:
                save.write_world(world._world_json())
        except BaseException:
            if owned:
                store.close()
            if place is not None:
                place.close()
            raise
        return world

    @classmethod
    def open(cls, zones: dict, save_dir, *, memory=None, pack_lock: dict | None = None,
             accept_pack_change: bool = False,
             npc_tiers: dict[str, str] | None = None, verify=None, finish_removal=None,
             memory_pace: MemoryPace = MemoryPace(), weather_pace: WeatherPace = WeatherPace(),
             clock_rate: float | None = None, clock_step: int = 1, zone_turns: int = 1) -> "SharedWorld":
        """Load an existing shared world save (`world.json` and every `players/<id>.json`), its lock held from before it is
        read until the world is closed (`SharedSave.hold`: SaveError while another world has it open, in this process or
        another; the one it replaces is closed first), each checked against the pack: world flags are world-scope flags their zone declares, a shared flag one the manifest shares and its owner
        zone established, personal flags player-scope flags their zone declares, no two flags of one layer in a zone
        excluding each other (a player's personal flag and a world flag may: either order is legal, `_same_layer_pairs`),
        the lists of shared flags made again from what the manifest shares now and the owner zone's flags hold (RFC-0002
        §2.6: a flag established before the pack shared it is shared, one no longer shared is not, named in `notes`),
        names as `add_player` takes them, no two players whose ids differ only in case or whose names the gate folds
        alike. A player
        save whose `commit` is not the one the world layer's `commits` names for that player (a turn whose world write
        never happened) is rolled back to its `previous` state, which must be the one the world layer names, and the
        rollback written back (when it cannot be, the mark still holds it back at every open): the world layer is the
        truth (RFC-0003 §2.4), whatever its version became since. `memory` as `create` takes it (None: the save's own
        SqliteStore).

        The save is of one world: a pack whose manifest states another `world_id` than world.json (any zone of it) is a
        SaveError, whatever its zones and flags. With `pack_lock` (the lock `zones_of_pack` gives) the pack is compared
        with the lock the save holds: a change raises PackChanged (its `changes`, as a single-player save lists them)
        unless `accept_pack_change`, and then the world opens when its layers still fit the pack, writes the new lock (the
        next open needs no accepting; when it cannot be written, the next world write does) and names the change in `notes`. A flag its zone no longer declares then
        leaves the world layer (named in `notes`, first), every player's layer and the copy each keeps for a rollback
        (`notes` says of how many players and in which zones, never which flag or whose), RFC-0002 §2.6: a shared flag
        whose `owner` changed is such a flag in the zone that owned it, and is established anew in its new one. What was
        dropped is written by this open, the players before the world's file with the new lock: when one of them cannot
        be, the failure is raised and the change is not accepted yet. A flag of the wrong scope is refused as ever. Without `pack_lock` the files are not
        compared (the save's lock is kept). Zones of more than one pack (`_check_one_pack`) are a SharedWorldError, before
        the save is read. `verify(world)`, when given, is called once the world and every player are built in memory
        and before any write this open makes (a rolled-back player save written back, an older world.json written
        again without player names, a player file of an earlier version written as it is kept now, memory past the
        world's turn discarded): when it raises, nothing is written, the
        save and any store this open made are closed, and the exception is raised as it is. A host whose own check
        (RFC-0003 §2.7 step 4: the turn records) must pass before the world is written makes it there, and one that kept
        for its players what the player layer keeps now gives it there (`adopt_player`).

        A player whose file says they are being taken out of the world (`remove_player`, stopped part way) is no player of
        this world any more: their commit mark is not checked, `verify` finds them in `removing` (a host skips them in its
        own check), and once everything passed and was written the removal is finished: `finish_removal(player_id)`, when
        given, is the host's part of it (`remove_player`'s `records`), then their mark leaves world.json and their file
        goes. What cannot be done now is said in `notes`, and the next open does it.

        What a refusal says ends in a host's log, so it names no player: a player file is said by its place in
        `players/` (`SharedSave.player_files`), a commit mark by its place in world.json's `commits`, by player id."""
        _check_zones(zones)
        _check_store(memory)
        place = SharedSave.open(save_dir, create=False)
        store, owned = None, False
        try:
            if not place.has_world():
                raise SaveError(f"{WORLD_FILE} is not there: there is no world to open")
            save = place.hold()                   # before anything is read, until the world is closed
            data = save.read_world()
            _check_world_id(zones, data["world_id"])
            notes: list[str] = []
            changes: list[str] = []
            if pack_lock is not None:
                _check_lock(pack_lock, "the pack lock given")
                changes = lock_changes(data["pack"], pack_lock)
                if changes and not accept_pack_change:
                    raise PackChanged(changes)
                notes += [f"the world pack changed since this save: {safe_line(change)}" for change in changes]
            layer = _layer_from_json(data)
            unknown = sorted(set(layer.world_flags) - set(zones))
            if unknown:
                raise SaveError(f"world.json: zone {unknown[0]!r} is not a zone of this pack")
            for zid in zones:
                layer.world_flags.setdefault(zid, set())
            worlds = {zid: World(zone) for zid, zone in zones.items()}
            _check_listed(layer.shared_flags, layer.world_flags, "world.json")
            gone: list[str] = []
            if changes:                           # RFC-0002 §2.6: accepted, so what no zone declares any more goes
                layer.world_flags, gone = _still_declared(worlds, layer.world_flags)
                notes[:0] = [f"world flag {ref} is no longer declared: it is dropped" for ref in gone]
                notes += _living_as_declared(worlds, layer)
            notes += _share_as_declared(worlds, layer)
            _check_layer(worlds, layer)
            _check_living(worlds, layer)
            players: dict[str, PlayerState] = {}
            index = _Names(key=legacy_name_key)
            rolled, saves, removing, reshared, undone, owed = [], [], set(), 0, set(), set()
            ahead: list[PlayerState] = []         # whose cursor was past the end of the event log
            lighter: list[PlayerState] = []       # the players who lost a flag the pack no longer declares, and where
            emptier: set[str] = set()
            taken_back = save.before_change()     # an acceptance before this open that never finished
            files = save.player_files()
            places = dict(files)
            for pid, where in files:
                data_of = save.read_player(pid, where=where, data=taken_back.get(pid))
                if data_of.get("removing"):
                    removing.add(pid)
                    if data_of.get(HOST_OWES_KEY):
                        owed.add(pid)
                    continue
                state = _player_from_json(data_of)
                expected = layer.commits.get(pid)
                if state.commit != expected:
                    data_of = data_of["previous"]
                    back = _player_from_json(data_of) if data_of is not None else None
                    if back is None or back.commit != expected:
                        raise SaveError(f"{where}: its last turn was not committed by the world layer, and it holds no "
                                        "earlier state the world layer committed")
                    state = back
                    rolled.append(state)
                    undone.add(pid)
                elif state.older:
                    rolled.append(state)          # written anew, as it is kept now
                if _cursor_within(state, layer):
                    ahead.append(state)
                saves.append(data_of)
                _check_listed(state.shared_flags, state.personal_flags, where)
                if changes and (lost := _drop_undeclared(worlds, state)):
                    lighter.append(state)
                    emptier |= lost
                reshared += _share_players_as_declared(worlds, state)
                _check_player(worlds, layer, state, where)
                what, other = index.same(pid, state.name) or (None, None)
                if what is not None:
                    raise SaveError(f"{where}: its player's id differs only in case from that of {places[other]}"
                                    if what == "id" else f"{where}: its player's name, once folded, is that of "
                                                         f"{places[other]}")
                index.add(pid, state.name)
                players[pid] = state
            if lighter:
                notes.insert(len(gone), f"{len(lighter)} player(s) held personal flags that are no longer declared in "
                                        f"{', '.join(sorted(emptier))}: they are dropped")
            if reshared:
                notes.append(f"the shared flags of {reshared} player(s) were read as the pack shares them now")
            missing = sorted(set(layer.commits) - set(players) - removing)
            if missing:
                raise SaveError(f"world.json: commits: entry {sorted(layer.commits).index(missing[0]) + 1} of "
                                f"{len(layer.commits)}, by player id, is a committed turn of a player who has no file in "
                                f"{PLAYERS_DIR}/")
            older = _legacy_events(layer, worlds)         # RFC-0003 §2.4: events of an older save
            older |= _days_of_older_saves(layer, zones, saves)
            _days_as_the_clock_is(layer, zones)
            store, owned = _own_store(memory, save, zones, npc_tiers)
            world = cls(zones, seed=data["seed"], layer=layer, players=players, memory=store, save=save,
                        npc_tiers=npc_tiers, memory_pace=memory_pace, weather_pace=weather_pace, clock_rate=clock_rate, clock_step=clock_step, zone_turns=zone_turns,
                        world_id=data["world_id"], pack_lock=pack_lock if pack_lock is not None else data["pack"])
            world.notes[:0] = notes
            older |= world.caught_up
            world.removing, world._owed = removing, owed
            world._whose.update((pid, object()) for pid in removing)
            if verify is not None:                # RFC-0003 §2.7: everything checked in memory before any write
                verify(world)
            with contextlib.suppress(OSError):    # an import that finished and could not take its mark away
                save.root.remove(IMPORT_MARK)
            save.put_back(taken_back)             # before what was kept of them goes: when it cannot be, no world is opened
            save.temps = True                     # what a process that ended in a write left
            left = save.change_is_over()
            if left is not None:
                world.notes.append(f"{left}; a player's deletion is not done until they are")
            if changes:
                if save.change_files():           # what an earlier change kept would be taken for this one's
                    raise SaveError(f"what an earlier pack change kept in {CHANGE_DIR}/ cannot be removed: no other is accepted "
                                    "until it is")
                try:
                    world._write_accepted(lighter, data["pack"])
                    older, rolled = False, [state for state in rolled if all(state is not done for done in lighter)]
                except (OSError, SaveError):
                    if gone or lighter:
                        raise
            if older:                             # an older world.json: written as it is kept now, before any player file:
                try:                              # what it lacks (the days) is read off the players' older files
                    save.write_world(world._world_json())
                except (OSError, SaveError):
                    world._world_older = True
            for state in rolled:                  # written back when it can be; the commit mark holds it back anyway,
                try:                              # and an older file is read as one at the next open
                    if state.older and world._world_older:
                        raise SaveError("world.json comes first")
                    save.write_player(state.to_json())
                    world._install_written_player(state)
                except (OSError, SaveError):
                    if state.older:
                        world.unmigrated.add(state.player_id)
                    if state.player_id in undone:
                        world._uncommitted.add(state.player_id)
            for state in ahead:                   # not put off: the world is about to give those numbers again, and then
                if state.older and world._world_older:      # nothing would tell that this player never read them
                    raise SaveError(f"{WORLD_FILE} of an earlier version could not be written anew: the world is not opened")
                save.write_player(state.to_json())
                world._install_written_player(state)
            world._rewind_memory()
            for pid in sorted(removing):
                try:
                    world._records_go(pid, finish_removal)
                    world._drop_player(pid)
                except CommitUnknown:
                    raise                         # world.json cannot be read any more: no world to play on
                except Exception as failure:
                    with contextlib.suppress(Exception):      # whatever stopped it, what they said and read goes now
                        world._forget_words(pid)              # (else with their deletion: `forget_player_memory`)
                    world.notes.append(f"a player's removal could not be finished ({type(failure).__name__}): the next "
                                       "open does it")
        except BaseException:
            if owned:
                store.close()
            place.close()
            raise
        world._closes_memory = owned
        return world

    @classmethod
    def import_save(cls, zones: dict, legacy_dir, save_dir, *, player_id: str, name: str | None = None,
                    memory=None, seed: int | None = None, pack_lock: dict | None = None,
                    memory_pace: MemoryPace = MemoryPace(), weather_pace: WeatherPace = WeatherPace(),
                    clock_rate: float | None = None, clock_step: int = 1, zone_turns: int = 1) -> "SharedWorld":
        """Import a single-player save (`the-seed/save/v2`, or v1 wrapped as v2 by `SaveGame.read`) as a shared world
        of one player (RFC-0003 §2.4). The player's zone is the save's `current_zone`; the world clock is that zone's
        snapshot minute and the world's seed is its seed (or `seed` when given); the world's turn count is the save's
        commit point (the turns of all its zones). Every snapshot's flags are split by `rule_scope`: world-scope
        flags into the world layer, player-scope flags into the player layer, a shared flag by its owner's scope like
        any other; the shared list is recomputed from the pack as it is now (RFC-0002 §2.6: what the manifest shares
        and the owner zone's snapshot establishes), not taken from the save's list. A save holding a zone without a
        `zone_id` (the key `""`) is refused before any file is written, naming it; every zone of a shared world states
        one. The source save is locked (`SaveRoot.lock`, the same lock a play session holds) while its index, zone
        files and memory are read: a save in use by another session is refused (`SaveError`). The memory of the save (`memory/`) is copied with
        every event given `player:<player_id>` (`_copy_memory`), whatever audience its lines claim. The target must
        be a directory of its own: one that is the source itself (by whatever path), or holds a world.json, a
        single-player save (`index.json`), a player save or NPC memory, is refused and nothing in it changes. A mark
        (IMPORT_MARK) is written there first and world.json last, so an import that stopped part way (a full disk, a
        process that ended) leaves a target that holds the mark and no world, and may be imported into again: what it
        left of this player's save and memory is written over. With the mark, too, a target holding the player save of
        another player, or the memory of an NPC the save has none of, is refused. Only the memory the save committed is copied (its commit point,
        the turns of all its zones), and each NPC's core impressions are rebuilt from it by the rules. A zone id may
        hold `/` (a v1 save of such a zone migrates to v2, and imports). `memory` as `create` takes it. Zones of more
        than one pack (`_check_one_pack`) are a SharedWorldError, before anything is read or written: the import checks
        only the zones the save played, and would write a world `open` refuses; so are zones whose main cycles are not
        of one length (`_check_main_cycles`)."""
        _check_zones(zones)
        _check_player_id(player_id)
        name = _check_player_name(player_id if name is None else name)
        try:
            legacy = SaveRoot.open(legacy_dir)
        except OSError as failure:
            raise SaveError(f"the single-player save cannot be read ({failure.strerror or type(failure).__name__})") \
                from None
        _check_store(memory)
        place, store, owned = None, None, False

        def prepare_target(*, create):
            nonlocal place
            try:
                place = SharedSave.open(save_dir, create=create)
            except FileNotFoundError:
                if create:
                    raise
                return
            if place.root.same_directory(legacy):
                raise SharedWorldError("the target directory is the single-player save's own: a save is imported into a "
                                       "directory of its own, and stays as it is")
            _check_import_place(place, player_id)

        try:
            # Pin an existing destination as usual. When a reward search may
            # defer, do not even create a missing directory before it finishes.
            prepare_target(create=not any(t.flag is not None for zone in zones.values() for t in zone.trades))
            stack = contextlib.ExitStack()
            stack.callback(legacy.close)
            try:
                # RFC-0002 §2.6: the source save is locked while its index, zone files and memory are read
                try:
                    stack.enter_context(legacy.lock(SAVE_LOCK, timeout=LOCK_WAIT))
                except TimeoutError:
                    raise SaveError("the single-player save is in use by another session (its lock was not given): it "
                                    "is not imported") from None
                except OSError as failure:
                    raise SaveError(f"the single-player save cannot be locked "
                                    f"({failure.strerror or type(failure).__name__}): it is not imported") from None
                data = SaveGame(legacy).read()
                layer, personal, current, world_seed, turns, last_replies, minute, personal_shared, notes, \
                    elapsed, imported = _import_v2(zones, data, seed)
                # Only at import do we know who set a world flag.
                if any(layer.world_flags.get(zid) and not zone.trades_known for zid, zone in zones.items()):
                    raise SaveError("the pack is incomplete: restore trades in zones with world flags before importing")
                pending = pending_trades(zones, layer.world_flags, set(imported["once"]) if imported else set())
                if pending and not pack_complete(zones):
                    raise SaveError("the pack is incomplete: restore all zones before importing a pending world reward")
                bag = cls._bag_now(imported, zones, *cls._flags_of(personal, layer.world_flags, all_theirs=True))
                # A completed search accounts for every pending trade, even if
                # nothing is owed. Only personal flags can be retried after import.
                if pending and (bag is None or not set(bag["once"]).issuperset(ref for ref, _ in pending)):
                    raise SaveError("world reward search deferred: cannot import until pending world rewards are resolved")
                layer.version = 1
                # what `open` refuses is never written: a single-player save holds two flags of one layer (its zones'
                # own pairs, the world layer or this player's layer across zones) that exclude each other when each
                # zone checked only its own pairs
                packed = {zid: World(zone) for zid, zone in zones.items()}
                _check_layer(packed, layer)
                player = PlayerState(player_id, name, current, personal, world_version=layer.version, turns=turns,
                                     cursor=0, shared_flags=personal_shared,
                                     visited=sorted(set(data["zones"]) - {current}) + [current],
                                     opening=None if data["zones"][current]["turn"] else current,
                                     last_replies=last_replies, living={} if bag is None else {BAG_KEY: bag})
                _check_player(packed, layer, player, "the imported player")
                sources = _memory_places(legacy) if _has_memory(legacy) else []
                if place is None:
                    prepare_target(create=True)
                target = place.hold()                    # only now: a save that is refused leaves nothing there, not even
                _check_import_place(target, player_id)   # a lock file; and the place judged again, held
                if sources:
                    policy = _policy_for(zones)
                    copier = SqliteStore(target.root, policy=policy)
                    stack.callback(copier.close)
                    known = set(policy.known())
                    sources = [base for base in sources if base.rsplit("/", 1)[-1] in known and copier._owner_rule(base) is not None]
                stale = sorted(set(_memory_places(target.root)) - set(sources))
                if stale:
                    raise SharedWorldError(f"the target directory holds the memory of {stale[0]!r}, which the save has "
                                           "none of: a save is imported into a directory of its own")
                target.temps = True                      # an import that ended in a write may have left a player's whole file
                target.sweep()
                target.root.write_atomic(IMPORT_MARK, IMPORT_MARK_BYTES)      # before anything else is written there
                if sources:
                    _copy_memory(legacy, sources, copier, f"player:{player_id}", turns,
                                 memory_pace.half_life(_zone_cycle_minutes(zones[current])), minute, elapsed)
            finally:
                stack.close()
            store, owned = _own_store(memory, target, zones)
            world = cls(zones, seed=world_seed, layer=layer, players={player_id: player}, memory=store, save=target,
                        world_id=_world_id_of(zones), pack_lock=pack_lock if pack_lock is not None else {"files": {}},
                        memory_pace=memory_pace, weather_pace=weather_pace, clock_rate=clock_rate, clock_step=clock_step, zone_turns=zone_turns)
            world._closes_memory = owned
            world.notes[:0] = notes
            target.write_player(player.to_json())
            target.write_world(world._world_json())      # last: a world.json is an import that finished
            with contextlib.suppress(OSError):           # (the next open takes away a mark that stayed)
                target.root.remove(IMPORT_MARK)
        except BaseException:
            try:
                legacy.close()
            except Exception:
                pass
            if owned:
                store.close()
            if place is not None:
                place.close()
            raise
        return world

    def adopt_player(self, player_id: str, *, visited, opening: str | None, moves: int) -> bool:
        """For a host that kept, before the player layer did, where its players had been, the opening still to be shown
        and how many moves they had made: give them to the layer of a player whose file is of an earlier version (True;
        any other player already holds their own, and nothing changes: False). To be called in `open`'s `verify`: the open
        writes the file then, once, so a start that stops part way takes them up again from the host. The state's version
        goes on from what the host counted (the turns and the moves together). The rollback copy, the state before the
        last turn, takes the same zones and moves."""
        state = self.players[player_id]
        if not state.older:
            return False
        known = [zid for zid in visited if zid in self.zones]
        state.visited = list(dict.fromkeys([*known, state.zone_id]))
        state.opening = opening if opening in state.visited else None
        state.state_version = state.turns + moves
        if state.previous is not None:
            back = _player_from_json(state.previous)
            back.visited = list(dict.fromkeys([*known, back.zone_id]))
            back.state_version = back.turns + moves
            state.previous = back.to_json()
        return True

    def _rewind_memory(self) -> None:
        """The world save is the commit point of memory: what the store holds of a turn past the world's committed
        turns (an older world.json put back) is discarded (the store's `discard_after`, its cores rebuilt with the day
        of the first zone in id order as the half life, when the store's `discard_after` takes one). A memory failure
        never stops the world opening: an NPC that could not be brought back is refused by the store until it can be,
        and `notes` says so (as it says how many memories went), for the host. What an earlier version kept in one ledger
        per NPC is split into the groups of its audiences first (the store's `split_by_audience`, RFC-0003 §2.3): done
        once, and done again from the start when a stop cut it short."""
        for store in self._stores():
            self._rewind_store(store)

    def _rewind_store(self, store) -> None:
        half_life = self.memory_pace.half_life(_zone_cycle_minutes(self.zones[min(self.zones)]))
        split = getattr(store, "split_by_audience", None)
        if split is not None:
            try:
                done = split(half_life=half_life)
            except Exception as failure:
                self.notes.append(f"the memory of an earlier version was not split by player ({type(failure).__name__}): "
                                  "each NPC's is split before it is used")
            else:
                if done.npcs:
                    self.notes.append(f"the memory of {done.npcs} NPCs was split by player ({done.events} events kept, "
                                      f"{done.dropped} that no player could be shown left out; the consolidation logs, "
                                      "which mixed every player's words, removed)")
                if done.failed:
                    self.notes.append(f"the memory of {done.failed} NPCs could not be split by player: they are left out "
                                      "until it can be")
        discard = getattr(store, "discard_after", None)
        if discard is None:
            return
        extra = {"half_life": half_life} if _takes(discard, "half_life") else {}
        try:
            gone = discard(self.layer.turn, **extra)
        except ReturnNotKept as owed:             # the turns to come would make it remember what never happened
            raise SaveError(f"the world is not opened: {owed}") from None
        except Exception as failure:
            self.notes.append(f"memory past the world's turn {self.layer.turn} was not all discarded "
                              f"({type(failure).__name__}): the NPCs not brought back are left out until they can be")
            return
        if isinstance(gone, int) and not isinstance(gone, bool) and gone > 0:
            self.notes.append(f"{gone} memories past the world's turn {self.layer.turn} were discarded")

    # -- a world that cannot tell what its save holds ------------------------------------

    def _require_open(self) -> None:
        """WorldNeedsReopen when a world write of this world could not be judged (`CommitUnknown`), or it was closed:
        nothing changes until the world is opened again."""
        over = self._life.refusal()               # (a change that is being made is finished, though the world is being closed)
        if over is not None:
            raise WorldNeedsReopen(over)
        if self.needs_reopen is not None:
            raise WorldNeedsReopen(f"this world must be opened again before it plays on ({self.needs_reopen})")

    @contextlib.contextmanager
    def _writing(self):
        """The block in which this world writes its save, and changes what the NPCs remember: WorldNeedsReopen once it was closed,
        or has to be opened again (but for what is inside already: a turn that committed is remembered), and it is not closed, nor
        the save given to another, before the block is left."""
        with contextlib.ExitStack() as inside:
            if self.needs_reopen is not None and not self._life.inside:
                self._require_open()
            try:
                inside.enter_context(self._life.using())
            except LeaseEnded as over:
                raise WorldNeedsReopen(str(over)) from None
            yield

    @contextlib.contextmanager
    def _looked_at(self, store):
        """`store` as this world may look at it: its own, but one that writes nothing, not even what is owed to a save, once the world
        was closed, whoever holds the store since, or has to be opened again (`SqliteStore.looked_at`). WorldNeedsReopen once the
        directory it is kept in was closed."""
        if isinstance(place := getattr(store, "place", None), SaveRoot) and place.closed:
            raise WorldNeedsReopen(CLOSED)
        if not hasattr(store, "looked_at"):
            yield store
        elif self._life.inside or self.needs_reopen is None and self._life.refusal() is None:
            with store._read_for(self._life, self._writing) if hasattr(store, "_read_for") else contextlib.nullcontext():
                yield store                           # (as long as it is so: the world may be closed in the middle of it)
        else:
            with store.looked_at() as shown:
                yield shown

    @contextlib.contextmanager
    def _changing(self):
        """The block of one change of the world: the world lock held, the world open (`_require_open`) and not closed before the
        change is whole (`_writing`)."""
        with self._state_lock:
            self._require_open()
            with self._writing():
                yield

    def _commit_unknown(self, what: str) -> CommitUnknown:
        """Mark this world as one that must be opened again, and the error that says why."""
        self.needs_reopen = f"whether {what} was committed is unknown: world.json could not be read back"
        return CommitUnknown(f"{self.needs_reopen}; open the world again, and what its save holds is what happened")

    # -- players -----------------------------------------------------------------------

    def _require_player(self, player_id: str) -> PlayerState:
        with self._state_lock:
            if not isinstance(player_id, str) or player_id not in self.players:
                raise UnknownPlayer(f"no player {player_id!r} in this world")
            return self.players[player_id]

    def _hold_player(self, player_id: str) -> threading.Lock:
        """Take the player's lock without waiting (PlayerBusy when a turn or another change of theirs holds it) and
        return it, held. They are looked up and their lock is taken under one hold of the world lock, and nobody whose lock is
        held is taken out of the world: whom it was taken for is whom it is held of. One id keeps one lock object across a
        removal and a new `add_player`, so two holders of one id never hold two different locks. (One who is being removed is held like
        any other: `_hold_to_play` holds none.)"""
        with self._state_lock:
            self._require_player(player_id)
            lock = self._hold_id(player_id)
        try:
            if not self.settle_player(player_id):
                raise PlayerFileUnknown(f"the file of player {player_id!r} could not be read back after a write that "
                                        "failed: nothing of theirs is changed until it can be")
        except BaseException:
            lock.release()
            raise
        return lock

    def _hold_id(self, player_id: str) -> threading.Lock:
        """(the world lock held) The lock of a player id, taken without waiting, whether anybody here has the id or not: whoever comes in
        with it finds it held (`_came_in` keeps the one there is)."""
        lock = self._player_locks.get(player_id) or self._removed_locks.get(player_id) or threading.Lock()
        if not lock.acquire(blocking=False):
            self._require_open()                  # (a closed world is not a busy one: whoever has the lock leaves nothing to wait for)
            raise PlayerBusy(f"player {player_id!r} already has a turn in progress, or is being changed")
        self._player_locks[player_id] = lock
        return lock

    def _hold_to_play(self, player_id: str) -> threading.Lock:
        """`_hold_player`, for a turn or a move: PlayerRemoving for one who is being taken out of the world, who does neither any
        more. (What is taken out of the world with them, or what they said, is not held up by that.)"""
        lock = self._hold_player(player_id)
        try:
            if self.needs_reopen is None and self._require_player(player_id).removing:
                raise PlayerRemoving(f"player {player_id!r} is being taken out of this world")
        except BaseException:
            lock.release()
            raise
        return lock

    def settle_player(self, player_id: str) -> bool:
        """Whether what this world says of the player is what their file holds: False while a write of it that failed
        (`PlayerFileUnknown`) cannot be read back; read now, the file is what holds."""
        if player_id not in self._unsettled:
            return True
        with self._state_lock:
            if player_id not in self._unsettled:
                return True
            state = self._read_player_back(player_id)
            if state is None:
                return False
            meant, known = self.unsure.pop(player_id, (None, None))
            if known is not None:
                known(state.to_json() == meant)
            # a file still of an earlier version was not written: what `open` made of it holds, with what the host gave
            # (`adopt_player`), which that file does not have
            if player_id in self.players and not (state.older and self.players[player_id].older):
                with self._roster_lock:
                    self.players[player_id] = state
                    self._invalidate_reads()
            if not state.older:
                self.unmigrated.discard(player_id)
            self._unsettled.discard(player_id)
            return True

    def _read_player_back(self, player_id: str) -> PlayerState | None:
        """The player's state as their file holds it now, READ_BACK_TRIES times over a failure that passes; None when
        it cannot be read, or neither it nor its rollback copy is of the turn the world layer holds (then it is no state
        to go on from)."""
        for _ in range(READ_BACK_TRIES):
            try:
                state = _player_from_json(self.save.read_player(player_id))
                _share_players_as_declared(self._worlds, state)
            except Exception:
                continue
            expected = self.layer.commits.get(player_id)
            if state.commit == expected:
                return state
            if state.previous is None or state.previous["commit"] != expected:
                return None
            self._uncommitted.add(player_id)      # a turn that never committed: the state before it, as `open` takes it
            back = _player_from_json(state.previous)
            back.older = state.older             # previous was converted in memory; the file has not changed
            return back
        return None

    def _write_world_first(self, layer: WorldLayer) -> None:
        """(the world lock held) Before a player file changes: write world.json (`layer`, as it is) when it is still of
        an earlier version. What it lacks is read off the players' older files at an open, and a file written anew does
        not say it any more. The failure is raised, and nothing changed."""
        if self._world_older:
            self.save.write_world(self._world_json(layer))
            self._world_older = False

    def _forget_unmet(self, state: PlayerState) -> None:
        """Drop from a player layer that a turn or a move is about to write the NPCs met that the pack has no more, or by
        another name: no reader counts them (`has_met`). Nothing else drops them (a deletion of the player's words keeps
        whom they met), and the rollback copy stays as it is (RFC-0003 §2.7)."""
        state.met_npcs = {zid: left for zid, met in state.met_npcs.items() if zid in self.zones
                          and (left := {n.id: n.name for n in self.zones[zid].npcs if met.get(n.id) == n.name})}

    @staticmethod
    def has_met(state: PlayerState, npc) -> bool:
        """Whether a player has met an NPC of the zone they are in: one who spoke to them there, under the name the card
        still gives (a new name is not told before the NPC speaks again)."""
        return state.met_npcs.get(state.zone_id, {}).get(npc.id) == npc.name

    def appearing(self, state: PlayerState, layer: WorldLayer | None = None) -> list:
        """The NPCs of the zone `state` is in who may appear to that player now, as a turn of theirs would judge it
        (`speakable`): by the world layer as committed, and the flags of the player layer given (which a host may hold
        back, where a turn is not told yet). Takes the world lock, for the flags alone, unless it is given the `layer` to
        judge by (`committed_view`): what a zone's cards ask for is read once (`_bare_zones`), for a client asks this again
        and again."""
        if layer is None:
            layer = self.committed_view().layer
        return speakable(self._zone_as_seen(state.zone_id, state, layer, self._living_of(state, layer, state.zone_id, None)))

    def _world_of(self, zone, minute: int = 0) -> World:
        """A zone at a minute of this world's clock."""
        return self._paced(World(zone, seed=self.seed, start_minute=minute))

    def _paced(self, world: World) -> World:
        """`world` with what this one was given of the host's: every zone that is asked or played goes through here, so what a
        turn is told and what a host shows are of one pace."""
        world.weather_pace, world.clock_rate, world.clock_step = self.weather_pace, self.clock_rate, self.clock_step
        world.inns = self._inns
        return world

    def hour(self, zone_id: str, layer: WorldLayer | None = None) -> World:
        """A zone at the world layer's minute, as a turn there has it: its phase, its weather, and how long until the next
        phases. For a host that shows them: what it shows is then what a request says. (`zone_now`: a weather that was given to the
        day, or that an event brings, goes over the one drawn.)"""
        return self.zone_now(zone_id, layer)

    def _zone_as_seen(self, zone_id: str, state: PlayerState, layer: WorldLayer, living=None) -> World:
        """A zone with the flags that hold in it for one player: to be asked, never played."""
        bare = self._bare_zones.get(zone_id)
        if bare is None:                          # (two at once make it twice, alike)
            bare = self._bare_zones[zone_id] = self._world_of(self.zones[zone_id])
        zone = copy.copy(bare)                    # its flags are this call's; the rest is only read
        zone.flags = set(layer.world_flags.get(zone_id, ())) | set(state.personal_flags.get(zone_id, ()))
        zone.shared_flags = set(layer.shared_flags) | set(state.shared_flags)
        zone.minute = layer.minute
        zone.hold_living(self._living_of(state, layer, zone_id) if living is None else living)
        return zone

    def in_fight(self, state: PlayerState) -> bool:
        """Only the saved fight and the pack decide this, not a prospective reward."""
        if "fight" not in state.living:
            return False
        zone = copy.copy(self._worlds[state.zone_id])
        zone.fight = state.living["fight"]
        return zone.fighting() is not None

    def fight_of(self, state: PlayerState, layer: WorldLayer | None = None, living=None) -> dict | None:
        """The fight a player is in, as a page may show it (`theseed.session.fighting.view`), or None; `state` and `layer` as the caller read them."""
        if "fight" not in state.living:
            return None
        return fighting.view(self._zone_as_seen(state.zone_id, state, layer or self.layer, living))

    def hunts_of(self, state: PlayerState, layer: WorldLayer | None = None, living=None) -> list[dict] | None:
        """Whom a player may fight in a scene now, as a page may show it (`theseed.session.hunting.shown`); None in a zone where nobody can be fought."""
        return hunting.shown(self._zone_for(state, layer or self.layer, None, living)) if self.zones[state.zone_id].foes else None

    def quarry(self, state: PlayerState, name: str, layer: WorldLayer | None = None, living=None) -> "hunting.Quarry | None":
        """The one of them who is called `name`, for a host that is to say later that they were beaten (`hunted`)."""
        return hunting.quarry(self._zone_for(state, layer or self.layer, None, living)).get(name)

    def hunted(self, player_id: str, zone_id: str, foe_id: str, seed: int, known=None) -> dict | None:
        """The player has beaten a foe of that zone in a scene: they are given what it leaves (`hunting.left_by`), and what that was is told as of a
        turn (`gave`, `got`, `left`); None, and nothing written, when it leaves them nothing today. Whether they did is the host's to
        judge, and so is `seed`: one drawn for this fight, told to nobody, and the same when it is asked again (how many a foe leaves goes by it). One write of their file, as of a move (`enter`): no turn, no event, no flag, and the commit mark and the rollback copy stay as they are.
        PlayerFileUnknown with the player in `unsure`: whether they were given it is not known yet; `known(told)` is called once it is, with what
        this would have given back, or None when nothing was written."""
        self._require_zone(zone_id)

        def left(world: World) -> tuple[dict, dict] | None:
            dealt = hunting.left_by(world, foe_id, seed)
            return None if dealt is None else (dealt.bag, told_of_trade(dealt, world.zone))
        return self._bag_changed(player_id, left, known, zone_id)

    def _bag_changed(self, player_id: str, change, known=None, zone_id: str | None = None) -> dict | None:
        """One write of a player's file, as of a move (`enter`), for what changes in their bag outside of any turn: `change(world)` gives the bag after it and what is
        told of it, or None, and nothing is written. What `hunted` says of a write that fails holds of every one."""
        lock = self._hold_to_play(player_id)
        try:
            with self._changing():
                new = self.players[player_id].copy()
                changed = change(self._zone_as_seen(zone_id or new.zone_id, new, self.layer))
                if changed is None:
                    return None
                new.living = {**new.living, BAG_KEY: changed[0]}
                new.state_version += 1
                self._write_player(new, known and (lambda written: known(changed[1] if written else None)))
                return changed[1]
        finally:
            lock.release()

    def drank(self, player_id: str, drink: str, at: int, kept: int) -> bool:
        """The player has drunk something that heals in a scene: one is gone from their bag, the first of the pack that they have, and in the same write it is kept that `drink` took it
        (`theseed.world.bag.drunk`; `at`: the host's seconds). False, and nothing written, when they have none. Whoever is to ask again asks `has_drunk` first. (Whether it did them good is the scene's: nobody
        is hurt in the world but in a fight of the text.)"""
        def gone(world: World) -> tuple[dict, dict] | None:
            key = next((key for key, item in (world.zone.items or {}).items() if item.heals and has(world.bag, key)), None)
            return None if key is None else (drunk(world.bag, key, drink, at, kept, heals=world.zone.items[key].heals), {})
        return self._bag_changed(player_id, gone) is not None

    @staticmethod
    def has_drunk(state: PlayerState, drink: str) -> bool:
        """Whether this drink is in the player's file already."""
        return BAG_KEY in state.living and has_drunk(state.living[BAG_KEY], drink)

    @staticmethod
    def drink_healing(state: PlayerState, drink: str) -> int | None:
        return drink_healing(state.living[BAG_KEY], drink) if BAG_KEY in state.living else None

    def went_down(self, player_id: str) -> bool:
        """The player went down in a scene: the good of a night at an inn is over (`theseed.world.bag.worn_off`). False: there was none, and nothing is written."""
        def over(world: World) -> tuple[dict, dict] | None:
            had = world.bag
            bag = worn_off(self._inns, had, world.minute)
            return None if bag is had else (bag, {})
        return self._bag_changed(player_id, over) is not None

    def last_rest(self, state: PlayerState, layer: WorldLayer):
        # A catch-up only changes items, never which night a player spent.
        return night(self._inns, state.living[BAG_KEY], layer.minute) if BAG_KEY in state.living else None

    def on_the_road(self, state: PlayerState, layer: WorldLayer | None = None, living=None) -> dict | None:
        """What a scene may know of what a player has with them, by names and numbers: `potion`, the first thing of the pack that heals of those they have (else the first
        there is, with none `left`; None: nothing heals); `hand`, what they hold ("": nothing; None: the pack has no weapons); `rest`, with whom they slept last ("": the pack names nobody) and
        for how many minutes of theirs more it does them good (0: no more; None: nowhere yet), and a mark of that `night`. None in a world that keeps no count."""
        world = self._zone_as_seen(state.zone_id, state, layer or self.layer, living)
        items, bag = world.zone.items, world.bag
        if items is None:
            return None
        heals = sorted((item for item in items.values() if item.heals), key=lambda item: not has(bag, item.id))
        held, rest = wielded(world), night(self._inns, bag, world.minute)
        if rest is not None:
            zone_id, npc, _ = self._inns[rest[0]]
            rest = {"npc": next((one.name for one in self.zones[zone_id].npcs if one.id == npc), ""), "zone": zone_id,
                    "left": (world.real_minutes(rest[1]) or rest[1]) if rest[1] else 0, "night": rest[2]}
        return {"potion": {"name": heals[0].name, "left": has(bag, heals[0].id), "heals": heals[0].heals} if heals else None,
                "hand": held.name if held is not None else "" if any(item.weapon is not None for item in items.values()) else None, "rest": rest}

    def fight_choices(self, state: PlayerState, layer=None, living=None) -> list[str]:
        return fighting.alternatives(self._zone_for(state, layer or self.layer, None, living))

    def fight_turn(self, state: PlayerState, line: str, layer=None, living=None) -> str | None:
        """Whether a line of a player is a turn that needs no place among those who wait for a model: a turn of a fight ("model" when a writer is to tell
        it, "engine" when the engine does), or a drink nobody needs ("engine"). For an unclear combat order, why not (`fighting.NO_ROUND`); None for any other. Nothing is played."""
        if not self._heals and not self.zones[state.zone_id].foes:
            return None
        world = self._zone_for(state, layer or self.layer, None, living)
        on = world.fighting()
        if on is None:
            if world.foes and fighting.begins(world, line) is not None:
                return "model" if self.fight_written != "none" else "engine"
            if fighting.unclear(world, line):
                return "fight_move"
            return "engine" if fighting.unhurt(world, line) is not None else None
        did, drunk, why = fighting.in_fight(world, line)
        if did is None:
            return why
        hero = fighting.fighter(world, line)
        done = combat.play(*on, hero, did, drunk)
        wants = self.fight_written != "none" and (done.end is not None or self.fight_written == "turns" and fighting.turning(on[0], done, on[1], hero))
        return "model" if wants else "engine"

    def _zone_for(self, state: PlayerState, layer: WorldLayer, txn: "_TurnTxn | None", living=None) -> "_SharedZoneWorld":
        """A player's zone as a turn of theirs has it, by these two layers."""
        world = _SharedZoneWorld(self.zones[state.zone_id], seed=self.seed, layer=layer, player=state, txn=txn,
                                 world_pairs=self._world_pairs, ref_scopes=self._ref_scopes,
                                 player_pairs=self._player_pairs, away=functools.partial(self._away, state),
                                 living=living if living is not None else self._living_of(state, layer, state.zone_id, txn.helpers if txn else ...))
        self._paced(world)
        return world

    def _away(self, state: PlayerState, layer: WorldLayer) -> tuple[set[str], set[str]]:
        """What the NPCs of any zone are called who do not appear to the player yet, by these two layers (RFC-0004 §2.4: whom the
        opening card keeps back too), and those who have left."""
        zones = [(zone.zone.npcs, zone.ref_is_set, zid == state.zone_id) for zid in dict.fromkeys((*self._gated, state.zone_id))
                 for zone in [self._zone_as_seen(zid, state, layer, {})]]
        return names_absent(zones), names_gone(zones)

    def _write_accepted(self, players: list[PlayerState], before: dict) -> None:
        """(an open that accepted a pack change) Write the players who lost a flag the pack no longer declares, then
        world.json with the new lock and all else the change makes of the world layer. That one write is the change: until it
        is made the save is one of the pack before, world.json untouched (its zones, its flags, its version of the
        format), and every player has all they had: each file is kept as it was (`SharedSave.keep_before_change`), and is
        put back, now when it can be, else by the next open, whichever pack that is of. A write that fails is raised.
        `before` is the lock world.json holds until then. (An
        older world.json, whose days are read off the players' older files, is written after them here: they are put back
        too when it is not.)"""
        if not players:
            self.save.write_world(self._world_json())
            return
        self.save.temps = True                    # until what is kept of them is gone
        try:
            payload = self.save.keep_before_change(players, before, self._world_json())
            for state in players:
                self.save.write_player(state.to_json())
            self.save.write_world_bytes(payload)  # the very bytes the record says the change writes
        except BaseException:
            with contextlib.suppress(Exception):  # by what world.json is now: it may have been written all the same
                self.save.put_back(self.save.before_change())
                self.save.change_is_over()
            raise
        for state in players:
            state.older = False
        left = self.save.change_is_over()         # what stays is of a change that was taken: it is never put back
        if left is not None:
            self.notes.append(f"{left}; a player's deletion is not done until they are")

    def _write_player(self, new: PlayerState, known=None) -> None:
        """(the player's lock and the world lock held) Write and install a player state that is no turn's (RFC-0003 §2.7:
        one file, neither the commit mark nor `previous` touched by it). A write that fails is judged by the file, read
        back: it holds the new state (replaced before the error came), and the change is done; it holds the one before,
        and the failure is raised; it cannot be read, and the player is held still (PlayerFileUnknown). An interrupt is
        raised as it was, the world's state set by the file all the same. `known(written)` is called once, when it was not known
        and the file can be read again: before anything else of the player's is changed (`settle_player`), under the world lock."""
        if self.save is not None:
            self.save.check_player(new.to_json())        # one that could never be written fails before the file is touched
            self._write_world_first(self.layer)
            self._unsettled.add(new.player_id)           # until this world has what was written, or the file is read: also when
            try:                                         # something stops it in between, or stops the reading
                self.save.write_player(new.to_json())
            except BaseException as failure:
                self._uncommitted.discard(new.player_id)     # the reading, now or before their next change, says it anew
                settled = self.settle_player(new.player_id)
                if not isinstance(failure, Exception):
                    raise
                if not settled:
                    if known is not None:
                        self.unsure[new.player_id] = new.to_json(), known
                    raise PlayerFileUnknown(f"whether the file of player {new.player_id!r} was written is not known "
                                            f"({type(failure).__name__}, and it could not be read back)") from None
                if new.player_id in self._uncommitted or self.players[new.player_id].to_json() != new.to_json():
                    raise                                # (what was read may equal `new` and yet not be what the file is)
                return
        self._install_written_player(new)

    def _install_written_player(self, new: PlayerState) -> None:
        """Install a confirmed current-format state, including a rollback or migration that succeeded on retry."""
        new.older = False
        with self._roster_lock:
            self.players[new.player_id] = new
            self._invalidate_reads()
        self._unsettled.discard(new.player_id)
        self.unmigrated.discard(new.player_id)
        self._uncommitted.discard(new.player_id)

    def _sweep_temps(self) -> None:
        """(the world lock held: no write of the save is under way) Take away what a write that stopped may have left
        (`SharedSave.sweep`); SaveError when it cannot be: a deletion is not done then."""
        if self.save is not None and self.save.temps:
            self.save.sweep()

    def _require_zone(self, zone_id: str) -> None:
        if not isinstance(zone_id, str) or zone_id not in self.zones:
            raise UnknownZone(f"no zone {zone_id!r} in this world")

    def add_player(self, player_id: str, name: str, zone_id: str) -> PlayerState:
        """Add a player to the world (`player_id` is their stable identifier, `name` their display name: readers tell
        players apart by it, so two may not share one, nor two names that fold alike (`fold_name`), nor two ids that differ
        only in case; a name is at least MIN_NAME_CHARS characters once folded, and what else it may be is the host's
        policy). A player whose removal the host could not finish its part of is still being removed
        (PlayerRemoving): what it keeps of their committed turns would be taken for the new one's. Their turn count starts at 0, their cursor at the end of the world event log. A world holds at
        most MAX_PLAYERS players, one still being removed among them (their file is there until they are out). What is left of
        such a one with this id, or with one that differs from it only in case, which is one file on some file systems, goes
        first: their file is never written over. Whatever may refuse the new player is asked before anything of it goes, and what
        went is put back when the new player's file cannot be written: the save is then what it was, to the byte. A write that
        fails is judged by the file: it holds them, and they are in the world; it is not there, and the failure is raised; it
        cannot be told, and the world has to be opened again (WorldNeedsReopen), for a file nobody here knows of would be a
        player at the next open."""
        _check_player_id(player_id)
        self._require_zone(zone_id)
        _check_player_name(name)
        with self._changing():
            if player_id in self.players:
                raise SharedWorldError(f"player {player_id!r} is already in this world")
            left = sorted(pid for pid in self.removing if pid.casefold() == player_id.casefold())
            for pid in left:                          # their mark, and what the host keeps of them, are never the new one's:
                self._records_go(pid, None)           # refused until the host's part is done (nothing is changed by asking)
            if len(self.players) + len(self.removing) - len(left) >= MAX_PLAYERS:      # (as `player_files` counts them at the
                raise SharedWorldError(f"this world already holds {MAX_PLAYERS} players")                       # next open)
            clash = _clash(self.players.values(), player_id, name)
            if clash is not None:
                raise SharedWorldError(clash)
            bag = self._bag_now(None, self.zones, {}, {})
            state = PlayerState(player_id, name, zone_id, world_version=self.layer.version,
                                cursor=self.layer.last_seq(), visited=[zone_id], opening=zone_id, living={} if bag is None else {BAG_KEY: bag})
            if self.save is None:
                self._came_in(state, left)
                return state
            self.save.check_player(state.to_json())
            instead = self._before_replacing(left)    # (what cannot be read could not be put back: raised, and nothing changed)
            try:
                self._write_instead(state, left)
                self._came_in(state, left)            # (inside: an interrupt between the two is judged by the file as well)
            except BaseException as failure:
                self.needs_reopen = "what became of a new player's file is not settled yet"      # until all of this is done: another
                there = self._is_there(state, instead)                                           # interrupt may stop it anywhere
                if there:
                    self._came_in(state, left)
                    self.needs_reopen = None
                elif there is False:
                    self._put_back(instead, left)
                if self.needs_reopen is not None and isinstance(failure, Exception):
                    raise WorldNeedsReopen(f"this world must be opened again before it plays on ({self.needs_reopen})") from None
                if not there or not isinstance(failure, Exception):      # (an interrupt is raised as it was)
                    raise
            return state

    def _before_replacing(self, left: list[str]) -> dict[str, bytes]:
        """(the world lock held) The bytes of each file that adding a player changes beside their own, by its path: those of the players
        `left` over, and world.json when it names one of them, or is still of an earlier version (`_write_world_first`)."""
        rels = {f"{PLAYERS_DIR}/{pid}.json": MAX_PLAYER_SAVE_BYTES for pid in left}
        if self._world_older or any(pid in self.layer.commits for pid in left):
            rels[WORLD_FILE] = MAX_WORLD_SAVE_BYTES
        return {rel: data for rel, limit in rels.items() if (data := self.save._bytes_of(rel, limit)) is not None}

    def _without_marks(self, left: list[str]) -> WorldLayer:
        layer = self.layer.copy()
        for pid in left:
            layer.commits.pop(pid, None)
        return layer

    def _write_instead(self, state: PlayerState, left: list[str]) -> None:
        """(the world lock held) Write a new player where the players `left` over were: their marks leave world.json, their files go, the new
        file is written, in that order, so a stop at any point leaves a save that opens, with the removal gone on or done."""
        if self._world_older or any(pid in self.layer.commits for pid in left):
            self.save.write_world(self._world_json(self._without_marks(left)))
        for pid in left:
            self.save.root.remove(f"{PLAYERS_DIR}/{pid}.json")
        self.save.write_player(state.to_json())

    def _put_back(self, before: dict[str, bytes], left: list[str]) -> None:
        """(the world lock held, the new player's file not there) The save as it was before `_write_instead`: the files, and once each is there
        again, read back and the same to the byte, world.json. The removal of whoever's file cannot be put back went on, and world.json
        does not name them: it would name a player who has no file, and no open would take the save. This world goes by what the save
        holds in the end, and when that cannot be told it has to be opened again. (Only an interrupt is raised.)"""
        self.needs_reopen = "whether what was left of a player is there still could not be told"
        lost = []
        for pid in left:
            rel = f"{PLAYERS_DIR}/{pid}.json"
            with contextlib.suppress(OSError, SaveError):
                if self.save._bytes_of(rel, MAX_PLAYER_SAVE_BYTES) != before.get(rel):
                    self.save._put(rel, before[rel])
            if not self._holds(rel, before.get(rel)):
                lost.append(pid)
        if WORLD_FILE in before:
            with contextlib.suppress(OSError, SaveError):
                if lost:                              # (it names none of them now: their marks went before any file did)
                    self.save.write_world(self._world_json(self._without_marks(lost)))
                elif not self._holds(WORLD_FILE, before[WORLD_FILE]):
                    self.save.write_world_bytes(before[WORLD_FILE])
        for _ in range(READ_BACK_TRIES):
            try:
                gone = [pid for pid in left if self.save._bytes_of(f"{PLAYERS_DIR}/{pid}.json", MAX_PLAYER_SAVE_BYTES) is None]
                if WORLD_FILE in before:
                    named = self.save.read_world()["commits"]
                    if self.save._bytes_of(WORLD_FILE, MAX_WORLD_SAVE_BYTES) != before[WORLD_FILE]:
                        self._world_older = False
                    layer = self._without_marks([pid for pid in left if pid not in named])
                    if named != layer.commits:
                        return                        # (not what this world wrote, nor what it was)
                    if named != self.layer.commits:
                        self.layer = layer
            except (OSError, SaveError):
                continue
            for pid in gone:
                self._gone(pid)
            self.needs_reopen = None
            return

    def _holds(self, rel: str, data: bytes | None) -> bool:
        """Whether the save's file `rel` is `data`, as read now; False when it cannot be read."""
        try:
            return self.save._bytes_of(rel, MAX_WORLD_SAVE_BYTES) == data
        except SaveError:
            return False

    def _came_in(self, state: PlayerState, left: list[str]) -> None:
        """(the world lock held, their file written) A new player is in the world, and those `left` over are not any more. What a write
        that stopped left of them goes too, now or with whatever sweeps next (`SharedSave.temps`)."""
        if any(pid in self.layer.commits for pid in left):
            self.layer = self._without_marks(left)
        self._world_older = False                 # (it was written first)
        for pid in left:
            self._gone(pid)
        self._unsettled.discard(state.player_id)
        with self._roster_lock:
            self.players[state.player_id] = state
            self._invalidate_reads()
        self._whose[state.player_id] = object()
        self._player_locks.setdefault(state.player_id, self._removed_locks.get(state.player_id) or threading.Lock())
        if left:
            with contextlib.suppress(OSError, SaveError):
                self._sweep_temps()

    def _is_there(self, state: PlayerState, instead: dict[str, bytes]) -> bool | None:
        """(the world lock held) Whether the file of a new player holds them, after a write of it that did not return (`instead`: what was
        in its place may be there still, under this very name or one that differs in case alone). None when it cannot be told, and then the world has to be opened again (an interrupt of the reading is raised as it was, the world marked
        all the same)."""
        was = self.needs_reopen
        self.needs_reopen = "whether a new player's file was written is unknown: it could not be read back"
        for _ in range(READ_BACK_TRIES):
            try:
                rel = f"{PLAYERS_DIR}/{state.player_id}.json"
                data = self.save._bytes_of(rel, MAX_PLAYER_SAVE_BYTES) if _there(self.save.root, rel) is not None else None
                there = data is not None and data not in instead.values()
                if there and _player_from_json(self.save.read_player(state.player_id, data=data)).to_json() != state.to_json():
                    break                             # neither nothing nor what was written: nobody wrote it that this world knows
            except Exception:
                continue
            self.needs_reopen = was
            return there
        return None

    @staticmethod
    def _bag_now(bag: dict | None, zones: dict, theirs: dict, held: dict, *, fights=(), helpers=()) -> dict | None:
        """The bag of a player (None: nobody kept count of it yet) as the pack is now (`theseed.world.bag.caught_up`, by the flags they set and
        those that hold); as it was in a world that keeps no count. (The items, and what somebody new has, are the pack's: the same in every
        zone.)"""
        return bag if next(iter(zones.values())).items is None else caught_up(bag, zones, theirs, held, multiplayer=True, fights=fights, helpers=helpers)

    @staticmethod
    def _flags_of(personal: dict, world_flags: dict, *, all_theirs: bool = False) -> tuple[dict, dict]:
        """(the flags a player set, every flag that holds for them), by zone. Who set a flag of the world nobody wrote down, so it is not
        theirs; in a game of one it was nobody else (`all_theirs`)."""
        held = {zid: set(personal.get(zid, ())) | set(world_flags.get(zid, ())) for zid in {*personal, *world_flags}}
        return held if all_theirs else personal, held

    def _invalidate_reads(self):
        # Under _roster_lock. Player writes (including moves and resets)
        # can change who can help without changing the world version.
        self._read_roster = None
        self._read_flags = None
        self._bag_reads.clear()

    def bag_reader(self, state: PlayerState, layer: WorldLayer, prior: PlayerState | None = None):
        """Capture a read-only preview under the host lock; call it after releasing that lock.
        Use the pre-save helper with a pre-save layer even if the writer has just installed its player.
        Cache only the bag: multiplayer reachability uses flags and fights, not the current
        clock or events. Keep just one generation of immutable world flags and helper roster,
        never the layers themselves. Join the bag to the requested layer with living_with_bag."""
        if not self._pending_bag(state):
            return None
        with self._roster_lock:
            if self._read_flags != layer.world_flags:
                self._bag_reads.clear()
                self._read_flags = layer.world_flags
            flags = self._read_flags
            old = self._bag_reads.get(state.player_id)
            if old and old[0] is state and old[1] is prior:
                return old[2]
            if self._read_roster is None:
                self._read_roster = tuple(self.players.values())
            roster = self._read_roster
            lock = threading.Lock()
            result = None

            def helpers():
                for player in roster:
                    if player.player_id != state.player_id:
                        p = prior if prior and player.player_id == prior.player_id else player
                        yield p.personal_flags, p.zone_id, p.living.get("fight")

            def read():
                nonlocal result
                # Only readers of this exact preview wait on each other.
                with lock:
                    if result is None:
                        result = self._bag_now(state.living.get(BAG_KEY), self.zones, *self._flags_of(state.personal_flags, flags),
                                               fights={state.zone_id: state.living.get("fight")}, helpers=helpers())
                    return result

            self._bag_reads[state.player_id] = state, prior, read
            return read

    def current_reader(self, state: PlayerState, layer: WorldLayer, read) -> bool:
        with self._roster_lock:
            entry = self._bag_reads.get(state.player_id)
            return entry is not None and entry[2] is read and self._read_flags == layer.world_flags

    @staticmethod
    def living_with_bag(state: PlayerState, layer: WorldLayer, bag: dict) -> dict:
        """Combine a preview with this snapshot's event, weather and stock, even across a clock tick."""
        return {**layer.living.get(state.zone_id, {}), **state.living_in(state.zone_id), BAG_KEY: bag}

    def _pending_bag(self, state: PlayerState):
        bag = state.living.get(BAG_KEY)
        return bool(state.personal_flags and pending_trades(self.zones, state.personal_flags, set(bag["once"]) if bag else set()))

    def _bag_helpers(self, state: PlayerState):
        """Capture immutable player references with the layer, only for pending rewards."""
        if not self._pending_bag(state):
            return None
        with self._roster_lock:
            players = tuple(self.players.values())
        return tuple((p.personal_flags, p.zone_id, p.living.get("fight"))
                     for p in players if p.player_id != state.player_id)

    def _living_of(self, state: PlayerState, layer: WorldLayer, zone_id: str, helpers=...) -> dict:
        """What a zone does by itself and what the player keeps of it, as their turn there begins: with their bag as the pack is now."""
        living = {**layer.living.get(zone_id, {}), **state.living_in(zone_id)}
        if helpers is ...:
            helpers = self._bag_helpers(state)
        if helpers is None and BAG_KEY in living:
            return living
        if (bag := self._bag_now(living.get(BAG_KEY), self.zones, *self._flags_of(state.personal_flags, layer.world_flags),
                                 fights={state.zone_id: living.get("fight")}, helpers=helpers or ())) is not None:
            living[BAG_KEY] = bag
        return living

    def bag_of(self, state: PlayerState, layer: WorldLayer | None = None, living=None) -> dict | None:
        """What a player has, as they are shown it (`theseed.world.bag.listed`); None in a world that keeps no count. One whose file was
        written before anybody counted, or before the pack had a trade for a quest they are in, has what is made up for them
        (`_bag_now`): their next turn writes it."""
        zone = self.zones[state.zone_id]
        if zone.items is None:
            return None
        if living is not None:
            return listed(zone, living[BAG_KEY])
        if layer is None:
            with self._state_lock:
                layer, helpers = self.layer, self._bag_helpers(state)
        else:                                    # the host already supplied its committed view
            helpers = self._bag_helpers(state)
        return listed(zone, self._living_of(state, layer, state.zone_id, helpers)[BAG_KEY])

    def enter(self, player_id: str, zone_id: str, *, direct: bool = False) -> PlayerState:
        """Move a player to another zone of the world. One write of their file (RFC-0004 §2.4) changes where they are, the
        zones they have visited, the opening to be shown (the new zone's) and the version of their state, so a stop
        leaves all four as they were or all four changed; it is no turn: the commit mark and the whole rollback copy stay
        as they are. A write that fails is judged by the file (`_write_player`): the move is done, or it did not happen
        (the failure is raised), or that is not known (PlayerFileUnknown). Everything kept per zone
        stays with its zone: flags, the last reply, and the dialogue the player's sessions carry from turn to turn
        (`PlayerState.talks`), so the next turn is not written as the street the player stood in one zone ago, and a
        player who comes back goes on where they left off. `direct` says that the host lets the player there past the way
        (`PlayerState.direct`): whether they are is the host's to judge, and it is kept in the same write."""
        self._require_zone(zone_id)
        lock = self._hold_to_play(player_id)
        try:
            with self._changing():
                new = self.players[player_id].copy()
                new.moved_to(zone_id, direct=direct)
                self._forget_unmet(new)
                self._write_player(new)
                return self.players[player_id]
        finally:
            lock.release()

    def remove_player(self, player_id: str, *, records=None) -> None:
        """Take a player out of the world: their player layer and its file go, and so does the world layer's commit
        mark for them (an operator's reset of a character; the same id may be added again, with a fresh player layer,
        and the world opens again either way). World events stay; NPC memories stay too (those with the player's
        audience are read by no one else; `forget_player_memory` takes them out). PlayerBusy while they have a turn in
        progress; WorldNeedsReopen while the world must be opened again (and CommitUnknown when this very removal's
        world write cannot be read back).

        The order is RFC-0003 §2.7's, and a stop anywhere in it is made good: (a) the player's file is marked `removing`
        (no turn: the commit mark stays), and holds nothing any more of what they said and read; (b) `records(player_id)`, when given, does the host's part, under the world
        lock: whatever it keeps that names the player's committed turns goes, so its own check never finds a turn the
        world no longer holds; (c) their mark leaves world.json; (d) the file goes. Stopped before (a) was written,
        nothing changed. After it the player does nothing any more (PlayerRemoving), and this call given again, or the
        next `open` (`finish_removal`), does the rest from (b) on, so `records` must bear being done twice. What it
        raises stops the removal there, and until it was done once the removal goes no further without it: a call that
        leaves `records` out is PlayerRemoving, and so is `add_player` of the id. UnknownPlayer when whom the call came for was
        taken out by another meanwhile, whoever has the id by then: `records` was not called."""
        whose = self._whose.get(player_id)        # asked before anything is waited for, and again once the world is held
        with self._state_lock:
            if self._whose.get(player_id) is not whose:
                raise UnknownPlayer(f"player {player_id!r} was taken out of this world meanwhile")
            if player_id in self.removing:        # left by the open, which could not finish it: in no list of players
                with self._changing():
                    self._records_go(player_id, records)
                    self._drop_player(player_id)
                return
            lock = self._hold_player(player_id)
        try:
            with self._changing():
                state = self.players[player_id]
                if not state.removing:
                    marked = _without_words(state.copy())
                    marked.removing, marked.host_owes = True, records is not None
                    self._write_player(marked)
                self._records_go(player_id, records)
                self._drop_player(player_id)
        finally:
            lock.release()

    def _forget_words(self, player_id: str) -> None:
        """(the world lock held) Take the dialogues and last replies out of the file of a player who is being removed and is
        no player of this world any more (`removing`: an open found them so). The file keeps its marks, so the removal goes
        on from where it stopped; the failure is raised."""
        if self.save is None or player_id not in self.save.list_players():
            return
        was = self.save.read_player(player_id)
        now = _without_words(_player_from_json(was)).to_json()
        if now != was:
            self._write_world_first(self.layer)
            self.save.write_player(now)

    def _records_go(self, player_id: str, records) -> None:
        """(the world lock held, the player's file marked `removing`) The host's part of a removal, `records(player_id)`.
        One that failed, or was stopped, is owed, and the file says so before it begins: PlayerRemoving when the removal is to
        go on without it, by this world or one opened later."""
        if records is None:
            if self._host_part_owed(player_id):
                raise PlayerRemoving(f"player {player_id!r} is being taken out of this world, and what the host keeps of "
                                     "them is not gone yet: the removal is given again with its part")
            return
        self._owed.add(player_id)
        self._host_owes(player_id)
        records(player_id)
        self._owed.discard(player_id)
        self._host_done.add(player_id)

    def _host_part_owed(self, player_id: str) -> bool:
        """Whether the host's part of a removal is still to be done: this world saw it begin, or an open found it so, or the
        player's file says it, as it was read back after a write nobody could judge (`settle_player`)."""
        state = self.players.get(player_id)
        return player_id not in self._host_done and (player_id in self._owed or state is not None and state.host_owes)

    def _host_owes(self, player_id: str) -> None:
        """(the world lock held) See that the file of a player being removed says the host's part is still to be done."""
        if self.save is None or player_id not in self.save.list_players():
            return
        state = _player_from_json(self.save.read_player(player_id))
        if state.removing and not state.host_owes:
            state = _without_words(state)
            state.host_owes = True
            self._write_world_first(self.layer)
            self.save.write_player(state.to_json())

    def _drop_player(self, player_id: str) -> None:
        """(the world lock held, the player's file marked `removing`) Their commit mark leaves world.json, then the file
        goes, and with it what a write of it that stopped left: in that order, so world.json never names the turn of a
        player who has no file."""
        layer = self.layer
        if player_id in layer.commits:
            new = layer.copy()
            del new.commits[player_id]
            self.layer = new
            if self.save is not None:
                try:
                    self.save.write_world(self._world_json(new))
                except BaseException as failure:      # judged by world.json: kept, put back, or must be reopened
                    if not (self._settle_world_write(failure, new, layer, "a player's removal")
                            and isinstance(failure, Exception)):
                        raise                         # (world.json holds the removal: it goes on as done)
        self._sweep_temps()
        if self.save is not None:
            self.save.root.remove(f"{PLAYERS_DIR}/{player_id}.json")
        self._gone(player_id)

    def _gone(self, player_id: str) -> None:
        """(the world lock held, their file gone) Nothing in this world is of the player any more, but the lock of their id."""
        if lock := self._player_locks.pop(player_id, None):
            self._removed_locks[player_id] = lock       # reused only while somebody still holds it
        self._uncommitted.discard(player_id)
        with self._roster_lock:
            self.players.pop(player_id, None)
            self._invalidate_reads()
        self._told_lately.pop(player_id, None)
        self._whose.pop(player_id, None)
        self.removing.discard(player_id)
        self._unsettled.discard(player_id)
        self.unsure.pop(player_id, None)
        self.unmigrated.discard(player_id)
        self._owed.discard(player_id)
        self._host_done.discard(player_id)

    def forget_player_memory(self, player_id: str) -> int:
        """Delete, at the player's request, everything NPC memory holds that came from `player_id`: in every NPC's
        memory (a zone's vendor memory included), the whole group of `player:<player_id>` (RFC-0003 §2.3: its events, its
        core impressions, the backups of its consolidation log and whatever a write that stopped left there), so nothing
        of it can be recalled or shown by any audience afterwards, also after the world is opened again (the store's
        `forget_audience`). Returns how many events were removed (0 when the world has no memory). The lock of the id is held
        all the while, whether they are in the world, being removed, or were taken out, so the erase never races a turn of theirs
        recording memory: PlayerBusy while one is in progress, and for one who comes in with the id meanwhile and would play before
        it is done. The world lock is not held while it waits for the memory (each NPC's at most as long as a lock is waited
        for, `theseed.fs.saves.LOCK_TIMEOUT`): the other players play on, and the closing of the world waits for it. A player id that cannot be one is refused (`_check_player_id`). The world layer and the player's file
        are not changed (`trim_history` / `remove_player` take those out), but for one who is being removed and is in no
        list of players since an open (`removing`): `trim_history` does not reach that file, so what it holds of their words
        goes here, first, and when it cannot be taken out that is raised."""
        _check_player_id(player_id)
        with self._state_lock:                    # in the world or not, and their lock, are one question
            known = player_id in self._player_locks
            lock = self._hold_player(player_id) if player_id in self.players else self._hold_id(player_id)
        try:
            with self._changing():
                if player_id in self.removing:
                    self._forget_words(player_id)
                    self._sweep_temps()
            with self._writing():                 # (a closed world has let go of its stores: 0 would be no answer)
                return self._across_stores(lambda store: store.forget_audience(f"player:{player_id}"))
        finally:
            with self._state_lock:
                if not known and player_id not in self.players:
                    self._player_locks.pop(player_id, None)
                lock.release()

    def expire_memory_backups(self, before: float) -> int:
        """Remove the backups NPC memory keeps of what consolidations and forgets took out (every group's
        consolidation.md, a player's words among them) that were written before `before` (a time in seconds): they are
        kept for a period only (RFC-0003 §2.3, RFC-0004 §2.12; the store's `expire_log`). What the NPCs remember is not
        touched, and no turn waits for it but one writing the very same group. How many went (0 when the world has no
        memory, or a store that keeps no such backups); a store that could not reach all of it raises, once the others
        are done."""
        with self._writing():
            return self._across_stores(lambda store: store.expire_log(before) if hasattr(store, "expire_log") else 0)

    def _across_stores(self, remove) -> int:
        """Try every store before reporting the first failure."""
        total, first = 0, None
        for store in self._stores():
            try:
                total += remove(store)
            except Exception as failure:
                if first is None or isinstance(failure, ReturnNotKept) and not isinstance(first, ReturnNotKept):
                    first = failure
        if first is not None:
            raise first
        return total

    def _stores(self) -> list:
        """Every memory this world answers for: the one it plays with, and its save's own when that is another
        (`_idle_store`)."""
        return [store for store in (self.memory, self._idle_memory) if store is not None]

    def trim_history(self, player_id: str, *, keep, planner_keep=None, replies_kept=None, previous_replies_kept=None,
                     expect_commit=_ANY_COMMIT) -> PlayerState:
        """Forget all but the last messages of a player's dialogues (their actions and what was written for them), in
        every zone and in the rollback copy alike: a retention period, or a player's request to have their actions
        deleted (RFC-0004 §2.12). `keep` is how many messages of each zone's dialogue history stay, `planner_keep` (as
        `keep` when None) how many of the planner's: one number for every zone, or a mapping of zone ids to numbers (a
        zone it does not name keeps none), for a host that counts by the time of each turn. Where no planner message is
        kept, the planner's recap of the last turn and what the engine confirmed for it go as well.

        The last reply of a zone (it quotes the narration) stays when any of the zone's messages do; with `replies_kept`,
        an iterable of zone ids, those zones' alone. `previous_replies_kept` is the same for the rollback copy, whose last
        reply of a zone may come from an earlier turn than the state's (the state before the last turn: a player back in
        a zone after a long time holds that zone's new reply, the copy its old one); None takes `replies_kept`. The
        rollback copy (`previous`) keeps no more than the trimmed state still holds, less what the last turn added, and
        is kept with its commit mark (an open may still need it: `_on_disk` can take a world.json it could not read back
        as written). The world layer, the flags, the turn count and the commit marks are not changed, and a player file
        that would stay as it is is not written. One that may still hold a turn that never committed is (its rollback
        could not be written then), and what a write that stopped left in the save goes too: when either cannot be done
        that is raised, for the words may still be on the disk. PlayerBusy while the player has a turn in progress. One who is
        being removed is no exception: their file holds no words any more, and what a write that stopped left goes all the same,
        so a deletion of what they said is not stopped by a removal that could not be finished.

        `expect_commit`, when given, is the commit mark (None: before the first turn) the caller judged what is kept
        by: when the player's last committed turn is another by the time the trim holds the world lock (a turn
        committed in between, which those counts do not cover), nothing is trimmed and the state is returned as it is
        (the caller judges again). A host that counts outside the world lock decides here, atomically with the trim."""
        kept = _kept_per_zone(keep)
        planner_kept = kept if planner_keep is None else _kept_per_zone(planner_keep)
        for name, zones in (("replies_kept", replies_kept), ("previous_replies_kept", previous_replies_kept)):
            if isinstance(zones, str):
                raise SharedWorldError(f"{name} is a collection of zone ids, not one text")
        if replies_kept is None:
            replies_kept = {zid for zid in self.zones if kept(zid)}
        replies_kept = frozenset(replies_kept)
        previous_replies_kept = replies_kept if previous_replies_kept is None else frozenset(previous_replies_kept)
        lock = self._hold_player(player_id)
        try:
            with self._changing():
                state = self.players[player_id]
                if expect_commit is not _ANY_COMMIT and state.commit != expect_commit:
                    return state                    # a turn committed since the caller counted: judged again later
                new = _trimmed(state.copy(), kept, planner_kept, replies_kept)
                if isinstance(new.previous, dict):
                    # the rollback copy holds the dialogues before the last turn: it keeps no more of them than the
                    # trimmed state still holds; what the last turn added, to the zone it was played in, counts too
                    back = _player_from_json(new.previous)
                    played, was, now = back.zone_id, back.talk(back.zone_id), state.talk(back.zone_id)
                    added = max(2, len(now.history) - len(was.history))
                    added_plan = max(2, len(now.planner_history) - len(was.planner_history))
                    new.previous = _trimmed(
                        back, lambda zid: max(0, kept(zid) - (added if zid == played else 0)),
                        lambda zid: max(0, planner_kept(zid) - (added_plan if zid == played else 0)),
                        previous_replies_kept).to_json()
                if new != state or player_id in self._uncommitted:
                    self._write_player(new)
                self._sweep_temps()
                return self.players[player_id]
        finally:
            lock.release()

    def holds_replies(self, player_id: str, withheld) -> set[str]:
        """Which of the replies `withheld` names (as `act` takes them) the player's layer still holds, in a zone's dialogue,
        as its last reply, or the plan of its turn in the planner's history (one without a mark may be of any), the rollback copy included: until none is, a caller goes on withholding them (`act`). All of
        them while their file could not be read back (`PlayerFileUnknown`), none for a player who is not here. It takes
        no lock: a state is replaced whole."""
        state = self.players.get(player_id)
        if state is None:
            return set()
        if player_id in self._unsettled:
            return set(withheld)
        layers = [state.to_json()] + ([state.previous] if state.previous is not None else [])
        held: set[str] = set()
        for layer in layers:
            for zid, talk in layer["zones"].items():
                held = held.union(*(_reply_names(zid, m) for m in talk["history"] if m["role"] == "assistant"))
                plans = [m for m in talk["planner_history"] if m["role"] == "assistant"]
                held |= {m[REPLY_COMMIT] for m in plans if REPLY_COMMIT in m}
                if any(REPLY_COMMIT not in m for m in plans):
                    held |= _may_be_of(zid, withheld)
            held = held.union(*(_text_names(zid, text) for zid, text in layer["last_replies"].items()))
        return held & set(withheld)

    def committed_mark(self, player_id: str) -> str | None:
        """The commit mark of the player's last committed turn (the one the world layer's `commits` names), or None
        before their first: a host that noted the mark `commit_check` was given tells by it whether a turn it did not
        see finish reached the world (after a stop, once the world is opened again)."""
        with self._state_lock:
            self._require_player(player_id)
            return self.layer.commits.get(player_id)

    def committed_layer(self) -> WorldLayer:
        """A copy of the world layer as committed: read under the world lock, which a turn holds from staging its new
        layer to installing or rolling it back, so a layer a failed save puts back is never seen. What a host
        publishes (world events, the clock) is read from here."""
        with self._state_lock:
            return self.layer.copy()

    def committed_view(self, player_id: str | None = None) -> "CommittedView":
        """The world layer as committed and, with `player_id`, that player's layer of the same moment (None when they are no
        player of this world): both read under the world lock, which a turn holds from staging its new layer until both of
        its files are written and installed, or rolled back. What a host shows of the two together is judged by this, not by
        `layer`, which a turn in the middle of its writes has already set to what may yet be taken back. Neither is
        copied: they are replaced whole and never changed, and whoever holds a view must not change them either. Do not call
        it holding a lock a `commit_check` takes (the world calls that one with its own lock held)."""
        with self._state_lock:
            return CommittedView(self.layer, None if player_id is None else self.players.get(player_id))

    # -- the world clock ---------------------------------------------------------------

    def advance_clock(self, minutes: int) -> None:
        """The server moves the one world clock on (RFC-0003 §2.1): every player in every zone sees the same minute.
        The world layer changes (its version is raised), so a turn in flight revalidates against the new clock at its
        commit. A failed save rolls the clock back and raises the failure, unless world.json holds the new clock all the
        same (`_on_disk`: the file was replaced before the write failed or was interrupted): then the move is done and
        returns as one (an interrupt is still raised), so a caller never moves the clock twice for one move; when
        world.json cannot be read back to tell, the world needs to be opened again (`CommitUnknown`; an interrupt of
        the write or of the reading back is raised as it was, the clock put back in memory and the world marked). The
        clock stays below MAX_WORLD_NUMBER (SharedWorldError)."""
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise SharedWorldError("minutes must be an integer that is not negative")
        if minutes == 0:
            return
        with self._changing():
            old = self.layer
            if old.minute + minutes > MAX_WORLD_NUMBER or old.version >= MAX_WORLD_NUMBER:
                raise SharedWorldError("the world clock cannot move that far")
            new = old.copy()
            new.minute = old.minute + minutes
            try:
                self._run_events(new, old.minute)
            except ValueError as failure:
                raise SharedWorldError(str(failure)) from None
            self._install(new, "the clock move")

    # -- events ------------------------------------------------------------------------

    def _worlds_with_events(self, layer: WorldLayer) -> dict[str, World]:
        """The zones that have events, and those of which something is kept: one event is on at a time in all of them, and the next one rests
        after the last, whether or not the pack still has that; and what is kept of a day that is over goes (`World.living_state`)."""
        return {zid: self.zone_now(zid, layer) for zid, zone in self.zones.items() if zone.events or layer.living.get(zid)}

    def _run_events(self, layer: WorldLayer, before: int, zone_id: str = "", flags=(), counted: dict | None = None) -> tuple[bool, dict | None]:
        """(of a layer that is about to be written) Bring the events of the world from the minute `before` to the layer's
        (`theseed.world.living.run_events`), with the flags the layer holds; `flags` are those a player set in the zone `zone_id` in the
        commit it is of, and `counted` the counts that player is in (`World.counted`). What a stage announces goes into the world's log,
        for everybody. (Whether an event took a step, `counted` as it is then.)"""
        worlds = self._worlds_with_events(layer)
        if not worlds:
            return False, counted
        check_leap(worlds.values(), layer.minute - before)
        if zone_id in worlds:
            counted = count_flags(worlds[zone_id], flags, counted)
        moves = run_events(list(worlds.values()), before, layer.minute)
        self._note_events(layer, worlds, moves)
        return bool(moves), counted

    def _note_events(self, layer: WorldLayer, worlds: dict[str, World], moves) -> None:
        for zid, world in worlds.items():
            layer.set_living(zid, world.zone_living())
        for move in moves:                        # each at its own minute, and naming nobody who does not appear to everybody yet
            if move.stage is not None and move.stage.announce:
                line = move.stage.announce
                if not self.everybody(move.world.zone_id, layer).line(line):
                    line = f"{move.world.zone.name}發生了變化"
                layer.add_event("world", EVENT_KIND, line, minute=move.at)

    def _scope_in(self, world: World, flag: str) -> str:
        return self._ref_scopes.get(flag, "player") if "/" in flag else world.rule_scope(flag)

    def everybody(self, zone_id: str, layer: WorldLayer) -> Reader:
        """Who reads what is published (an announcement, the world's log, a summary), by the world layer given: everybody, those too who
        were never in the zone it is of. No flag counts for them as set, so nobody is told of a quest that waits for one; they know nobody who
        waits for a flag anywhere, nor whom a flag of one player ends, for to some they are there and to some not, nor who has left for
        everybody and is nowhere else. Of an event they know what it came to already."""
        gone = self._gone_for_all(layer)
        living = layer.living.get(zone_id, {})

        def came(refs) -> bool:
            on, past = living.get("event"), living.get("past", {})
            through = {event_id: some["through"] for event_id, some in past.items()}
            if on is not None:
                through[on["id"]] = [*through.get(on["id"], ()), *on["through"]]
            return any(ref.partition("/")[0] in through and ref.partition("/")[2] in ("", *through[ref.partition("/")[0]]) for ref in refs)
        world = self._worlds[zone_id]
        declared = {flag for quest in world.zone.quests for flag in quest.flags} | set(world.shared_declared)
        return Reader(self._waiting, gone, lambda flag: False, declared, came)

    def _gone_for_all(self, layer: WorldLayer) -> frozenset[str]:
        """What those are called of whom nothing is published for they have left, or may have (`everybody`); looked up once for a layer, which
        is replaced whole and never changed once anybody may ask."""
        kept, gone = self._gone_kept
        if kept is not layer:
            gone, there = set(), set()
            for zid, world in self._worlds.items():
                held = layer.world_flags.get(zid, ())
                for npc in world.npcs:
                    left = any(flag in (layer.shared_flags if "/" in flag else held) for flag in npc.until_flags)
                    (gone if left else there).update(names_of(npc))
            gone = frozenset(self._one_by_one | (gone - there))
            self._gone_kept = (layer, gone)
        return gone

    def _change_event(self, change) -> None:
        """(a host's) Write what `change(the worlds of the zones with events, by id)` makes of the event of the world: it gives the move."""
        with self._changing():
            new = self.layer.copy()
            worlds = self._worlds_with_events(new)
            try:
                move = change(worlds)
            except SharedWorldError:
                raise
            except ValueError as failure:
                raise SharedWorldError(str(failure)) from None
            moves = [move, *run_events(list(worlds.values()), new.minute, new.minute, begin=False)]
            self._note_events(new, worlds, moves)
            self._install(new, "the event")

    def start_event(self, zone_id: str, event_id: str) -> None:
        """The host begins an event of a zone now, whatever it waits for by itself (`starts`, `rest_minutes`), for everybody.
        SharedWorldError when an event is on in any zone, the zone has none of that id, or it was here and does not come again."""
        self._require_zone(zone_id)

        def begin(worlds: dict[str, World]) -> Move:
            if any(world.event is not None for world in worlds.values()):
                raise ValueError("an event is on already: one at a time")
            world = worlds.get(zone_id)
            event = world.events.get(event_id) if world is not None else None
            if event is None:
                raise ValueError("this zone has no such event")
            if event_id in world.past and not event.repeatable:
                raise ValueError("that event was here already, and it is not one that comes again")
            return begin_event(world, event, world.minute)
        self._change_event(begin)

    def stop_event(self, meant=None) -> None:
        """The host stops the event that is on, wherever and at whatever stage it is (`theseed.world.living.stop_event`): it goes to
        its next stage that closes, or is over. SharedWorldError when none is on. `meant(zone id, the event as the world keeps it)`, when
        given, says whether the one that is on is the one the host saw: it is asked in the very change that stops it, the world lock held
        (so it takes no lock and only compares), and any other, or none, is EventChanged and is left as it is."""
        def stop(worlds: dict[str, World]) -> Move:
            on = next((world for world in worlds.values() if world.event is not None), None)
            if meant is not None and (on is None or not meant(on.zone_id or "", dict(on.event))):
                raise EventChanged("the event the command was given for is not on any more, or was stopped already")
            if on is None:
                raise ValueError("no event is on")
            return stop_event(on, on.minute)
        self._change_event(stop)

    def _install(self, new: WorldLayer, what: str) -> None:
        """(the world lock held) The host's change of the world layer: `new`, its version raised, is written and is the layer from
        then on, or the one before stays (`advance_clock` says how a write that fails is judged)."""
        old = self.layer
        if old.version >= MAX_WORLD_NUMBER:
            raise SharedWorldError("the world has counted as many changes as it can")
        new.version = old.version + 1
        try:
            if self.save is not None:             # (whoever reads `layer` meanwhile, without the lock, reads what is on the disk)
                self.save.write_world(self._world_json(new))
            self.layer = new
        except BaseException as failure:
            if not self._settle_world_write(failure, new, old, what):
                raise
            self.layer = new                      # world.json holds the new layer: the change is done
            if not isinstance(failure, Exception):
                raise

    def zone_now(self, zone_id: str, layer: WorldLayer | None = None) -> World:
        """A zone as the world layer has it (the one given, else the one committed), with no player's part: to be asked for its
        clock, its weather and what it does by itself, never played."""
        self._require_zone(zone_id)
        layer = self.committed_view().layer if layer is None else layer
        world = self._world_of(self.zones[zone_id], layer.minute)
        world.flags, world.shared_flags = set(layer.world_flags.get(zone_id, ())), set(layer.shared_flags)
        world.hold_living(layer.living.get(zone_id, {}))
        return world

    def set_weather(self, zone_id: str, day: int, weather: str | None) -> None:
        """The host gives a day, counted from 1 as a request counts them, a weather of a zone, or takes it back with None: this day
        or one to come. It goes over what the pack gives that day, for everybody, and is written as a move of the clock is
        (`advance_clock`). SharedWorldError when the zone has no such weather or the day is over."""
        with self._changing():
            world = self.zone_now(zone_id, self.layer)
            try:
                world.set_weather(day - 1 if isinstance(day, int) and not isinstance(day, bool) else day, weather)
            except ValueError as failure:
                raise SharedWorldError(str(failure)) from None
            new = self.layer.copy()
            new.set_living(zone_id, world.zone_living())
            self._install(new, "the weather")

    def wait(self, player_id: str, minutes: int) -> list[str]:
        """A player's wait: the world clock is the server's, an individual player's wait does not fast-forward it
        (RFC-0003 §2.1). Returns the note a caller may show; nothing in the shared world changes."""
        self._require_player(player_id)
        if isinstance(minutes, bool) or not isinstance(minutes, int) or minutes < 0:
            raise SharedWorldError("minutes must be an integer that is not negative")
        return [f"（等待 {minutes} 分鐘：共用世界的時間沒有推進；世界時鐘由伺服器推進）"]

    # -- the world event log -----------------------------------------------------------

    def visible_events(self, player_id: str) -> list[dict]:
        """The world events one player may see: audience `world` or their own (`player:<id>`), in order (RFC-0003
        §2.2); the newest MAX_WORLD_EVENTS public and private ones of the world's are kept."""
        audience = f"player:{player_id}"
        with self._state_lock:
            self._require_player(player_id)
            return self._read_now(e for e in self.layer.events if audience_visible(e["audience"], audience))

    def unseen_events(self, player_id: str) -> list[dict]:
        """The world events the player has not read yet: the visible events past their cursor."""
        audience = f"player:{player_id}"
        with self._state_lock:
            cursor = self._require_player(player_id).cursor
            return self._read_now(e for e in self.layer.events if e["seq"] > cursor and audience_visible(e["audience"], audience))

    def _read_now(self, events) -> list[dict]:
        """World events as a view gives them (`_public_event`), a line an event announced as everybody may read it now (`announced`)."""
        return [{**_public_event(e), "text": self.announced(e["text"], self.layer)} if e["kind"] == EVENT_KIND else _public_event(e)
                for e in events]

    def announced(self, line: str, layer: WorldLayer) -> str:
        """A line an event of the pack announced some time (`Stage.announce`), as everybody may read it by the world layer given: the pack,
        or the world, may have changed since, and then one that names somebody not everybody knows says no more than that something did."""
        return line if self.everybody(next(iter(self.zones)), layer).line(line) else "世界發生了變化"

    def flags_for(self, player_id: str) -> set[str]:
        """The flags one player currently sees in their zone: its world-scope flags and their own personal flags."""
        with self._state_lock:
            state = self._require_player(player_id)
            zid = state.zone_id
            return set(self.layer.world_flags.get(zid, ())) | set(state.personal_flags.get(zid, ()))

    # -- the clock one player sees -----------------------------------------------------

    def _snapshot_after(self, player: PlayerState, layer: WorldLayer) -> dict:
        zone = self.zones[player.zone_id]
        world = self._world_of(zone, layer.minute)
        zid = world.zone_identity()[1] or ""
        world.flags = set(layer.world_flags.get(zid, ())) | set(player.personal_flags.get(zid, ()))
        world.shared_flags = set(layer.shared_flags) | set(player.shared_flags)
        world.last_reply = player.last_replies.get(zid, "")
        world.hold_living(self._living_of(player, layer, zid))
        return world.snapshot()

    # -- a turn ------------------------------------------------------------------------

    def act(self, player_id: str, player_input: str, models=None, *, plan: bool = True, attempts: int = 2,
            history_turns: int = 6, minutes_per_turn: int = 5, commit_check=None,
            character: dict | None = None, withheld=(), elsewhere=None, again=None, staged=None, check_flags: bool = False,
            aside: str | None = None, may_ask=None) -> TurnResult:
        """Play one turn for `player_id` on `player_input` with the text `models` (as `Session` takes them). At most one
        turn per player at a time (`PlayerBusy`); in one zone `zone_turns` run at a time (1: one after another), zones in
        parallel. Returns the `TurnResult` (`Session.act`'s, its notes carrying the revalidation and the rollback when
        they happened). The world clock does not move: `advance` is never passed. An input longer than
        MAX_PLAYER_INPUT_CHARS, or `history_turns` past MAX_HISTORY_TURNS (what a player save keeps), is refused
        (SharedWorldError) before anything is played. A turn whose world write failed when world.json could not be read
        back raises CommitUnknown (whether it was committed is unknown); from then on every turn, clock move,
        `enter` and `add_player` of this world raises WorldNeedsReopen until it is opened again.

        `commit_check`, when given, is called once the turn has passed every check and is about to commit, under the
        world lock and before anything is written, with the turn's commit mark (the id the player save's `commit` and
        the world layer's `commits` will hold once the turn is committed): it returns None to let the turn commit, or a
        reason (text) to refuse it, and the turn is then discarded like any refusal at commit, the reason in its notes.
        A caller that may give up on a turn (a cancellation, a deadline) decides there, atomically with the commit; a
        caller that keeps its own record of the turn may note the mark there, and after a stop tell whether the turn
        reached the world by `committed_mark(player_id)` once the world is opened again. A check that takes the keyword
        `player` is given the player state the commit is about to write too (`_SharedZoneWorld.player_to_commit`: a
        `PlayerState`, the turn counted and its flags in it), so that record can hold what the turn's end will say
        whatever happens to the player afterwards; one that takes the keyword `written` is given what the turn wrote
        (`engine.Writing`: its text, passages and choices, as the `TurnResult` will say them). The check runs under the
        world lock: it must not call back into the world.

        `withheld` are replies of earlier turns the caller cannot vouch for, each by the commit mark of its turn, or, for
        one that has no mark (from before they were kept, and the last reply of a zone), by its zone and `reply_digest`,
        `<zone id>/<SHA-256>`: where the player's dialogue in this zone, or the last reply there, is one of them, no model
        of this turn is given it, nor the action it answered. The player layer keeps them as they are
        (`holds_replies` says until when).

        `elsewhere` are the ids of the zones a request may say are there, though not here, when the player names one
        (None: every zone of the world): a host that keeps a zone closed leaves it out, and its name is then as any other
        that is written nowhere.

        `again` is asked when the turn did not hold any more at its commit, for the world had changed meanwhile (another
        turn established the flag it was to establish, say): True, and it is played once more on the world as it is by
        now, its models told so (`SEC_MEANWHILE`), and that ends it. The host says whether there is time. None: it is
        discarded, as it always was.

        `aside` is what `fight_turn` said of the line ("model" or "engine", which asks no model whatever the round): the turn is then played beside those of the
        zone, however many are, for it asks at most one model once and touches nothing of theirs: no NPC, no memory, not the end of a day. A line that
        is no such turn is not played.

        `may_ask` is asked right before a writer is, for a turn of a fight: False, and the engine tells it. The host counts by it what all fights ask for,
        whatever a line had been taken for when it was sent (somebody else may have brought the foe there since).

        `staged` says where NPCs of the zone stand in a picture the host shows, and what they do there: their name -> one line
        of the host's own words (never a player's), told to the models as background (`Session.staged`).

        `check_flags`: whether a flag is asked of once more before it is established (`Session.check_flags`), of the Decision model
        of `models`."""
        if not isinstance(player_input, str):
            raise SharedWorldError("player_input must be text")
        if len(player_input) > MAX_PLAYER_INPUT_CHARS:
            raise SharedWorldError(f"player_input is {len(player_input)} characters; a turn takes at most "
                                   f"{MAX_PLAYER_INPUT_CHARS}")
        if isinstance(history_turns, bool) or not isinstance(history_turns, int) \
                or not 0 <= history_turns <= MAX_HISTORY_TURNS:
            raise SharedWorldError(f"history_turns is a whole number from 0 to {MAX_HISTORY_TURNS} (what a player save "
                                   "keeps)")
        withheld, elsewhere = frozenset(withheld), None if elsewhere is None else frozenset(elsewhere)    # (read once: the turn may be played twice)
        lock = self._hold_to_play(player_id)
        try:
            with self._state_lock:
                self._require_open()
                zone_id = self.players[player_id].zone_id
            meanwhile, staged, budget, undone = None, dict(staged or {}), RecallBudget(), set()       # (of the turn, however often it is played)
            while True:
                alone = aside is None and self.day_owed(zone_id)
                with self._zone_gates[zone_id].enter(alone) if aside is None else contextlib.nullcontext():
                    played = self._act_in_zone(
                        player_id, player_input, models, plan, attempts, history_turns, minutes_per_turn, commit_check, character,
                        withheld, elsewhere, alone, meanwhile, staged, budget, check_flags, undone, aside, may_ask)
                if played is None:                # a day ended there, or was handled, while the turn waited for its place
                    continue
                result, overtaken = played
                if overtaken is None or meanwhile is not None or again is None or not again():
                    return result
                meanwhile = overtaken
        finally:
            lock.release()

    def day_owed(self, zone_id: str, layer: WorldLayer | None = None) -> bool:
        """Whether the next turn in a zone handles the end of a day there, for which it has the zone to itself. (Read without
        a lock: a layer is replaced whole, never changed.)"""
        layer = layer or self.layer
        today = layer.minute // max(1, _zone_cycle_minutes(self.zones[zone_id]))
        return self.memory_pace.due(today, min(layer.consolidated_days[zone_id], today))

    def _act_in_zone(self, player_id: str, player_input: str, models, plan: bool, attempts: int, history_turns: int,
                     minutes_per_turn: int, commit_check=None, character: dict | None = None,
                     withheld: frozenset[str] = frozenset(), elsewhere: frozenset[str] | None = None,
                     alone: bool = True, meanwhile: Meanwhile | None = None,
                     staged: dict[str, str] | None = None, budget: RecallBudget | None = None,
                     check_flags: bool = False, undone: set[str] | None = None,
                     aside: str | None = None, may_ask=None) -> tuple[TurnResult, Meanwhile | None] | None:
        """(the turn, None or, for one the world had overtaken by its commit, what of it did not hold any more); None for a
        turn that has the zone to itself (`alone`) without need, or needs it and has not: nothing was done. `meanwhile`:
        that of the turn before, when this is it played again, and `undone` the flags it was found not to do (`Session.undone`)."""
        with self._state_lock:
            self._require_open()
            layer = self.layer
            base = self.players[player_id].copy()
            txn = _TurnTxn(self, player_id, base, layer, commit_check)
        if aside is None and self.zone_turns > 1 and alone != self.day_owed(base.zone_id, layer):
            return None
        world = self._zone_for(base, layer, txn)
        world.elsewhere = tuple(zone.name for zid, zone in self.zones.items()
                                if zid != world.zone_key and (elsewhere is None or zid in elsewhere))
        world.people = self._people
        world.meanwhile = meanwhile
        session = self._session_for(world, base, layer, models, plan, attempts, history_turns, minutes_per_turn)
        session.opening_due = base.opening == base.zone_id
        session.character = character      # the host's account of the player's character (the writer is told it)
        session.staged = staged or {}
        session.recall_budget = budget
        session.check_flags, session.undone = check_flags, undone
        session.fight_written, session.aside = "none" if aside == "engine" else self.fight_written, aside is not None
        session.told_lately, session.may_ask = list(self._told_lately.get(player_id, ())), may_ask
        session.met = dict(base.met_npcs.get(base.zone_id, {}))
        txn.session = session
        if withheld:
            session.withheld = _withheld_messages(base.zone_id, session.history, withheld)
            session.withheld_plans, session.withheld_last = _withheld_plans(
                session.planner_history, withheld, bool(_may_be_of(base.zone_id, withheld)))
            if _text_names(base.zone_id, world.last_reply) & withheld:
                world.last_reply = ""             # (what places a request describes is matched by it)
        with txn.inside:                          # from its commit to the last memory of it: one change
            try:
                result = session.act(player_input, advance=False)
            except WorldNeedsReopen:              # closed, or in doubt, while its model was answering: nothing more was sent
                txn.release()
                return TurnResult("discarded", "", (), (f"（{NOT_OPEN}）",), world.snapshot(), "closed", reason=REASON_CLOSED), None
            except BaseException:
                if txn.new_layer is not None and self.layer is txn.new_layer:
                    self.layer = txn.prior_layer
                txn.release()
                raise
            if result.committed:
                result = self._finish_commit(txn, session, result)
                if result.fight is not None and result.fight["mark"] is not None:
                    self._told_lately[player_id] = session.told_lately
                return result, None
            txn.release()
            return result, txn.overtaken

    def _session_for(self, world: "World", base: PlayerState, layer: WorldLayer, models, plan: bool, attempts: int,
                     history_turns: int, minutes_per_turn: int) -> Session:
        session = Session(world, models, plan=plan, attempts=attempts,
                          history_turns=history_turns, minutes_per_turn=minutes_per_turn,
                          audience=f"player:{base.player_id}",
                          defer_memory=True, memory_pace=self.memory_pace)
        session._after_save = []
        session._lend_memory(self.memory, self._require_open)
        session.turn = layer.turn
        talk = base.talk().copy()                 # of this zone alone (RFC-0003 §2.1)
        session.history, session.planner_history = talk.history, talk.planner_history
        session.planner_recent, session.last_outcome = talk.planner_recent, talk.last_outcome
        today = world.phase()[2]
        # the last day whose end was handled in this zone, by anyone's turn (RFC-0003 §2.3)
        session._day = min(layer.consolidated_days[base.zone_id], today)
        return session

    def _player_after(self, txn: _TurnTxn, session: Session, speakers=()) -> PlayerState:
        """The player state the turn commits: the session's dialogue as this zone's (its last MAX_HISTORY_TURNS turns, the
        planner's text and the outcome cut to what a save keeps), the oldest turns of every zone dropped until they fit
        their share of a player save (`_fit_talks`), and `previous` the state before the turn (its dialogues fitted the
        same way: a save from before the share was kept may hold more). So a player save holds at most twice the share in
        histories, and a short turn always fits whatever the earlier turns were. `speakers` are the ids of the NPCs who
        said something in it: the player has met them here."""
        base = txn.base_player
        new = base.copy()
        zid = base.zone_id
        owners = _shared_owners(self.zones[zid])
        for flag in txn.personal_accepted:
            new.personal_flags.setdefault(zid, set()).add(flag)
            if owners.get(flag) == zid:                  # a player-scope shared flag: this player's to read anywhere
                new.shared_flags.add(f"{zid}/{flag}")
        kept = 2 * MAX_HISTORY_TURNS                     # what a player save keeps of each history
        new.talks.pop(zid, None)                         # the zone played in last goes last
        new.talks[zid] = ZoneTalk(copy.deepcopy(session.history[-kept:]), copy.deepcopy(session.planner_history[-kept:]),
                                  session.planner_recent[-4 * MAX_PLAYER_INPUT_CHARS:],
                                  _kept_outcome(session.last_outcome))
        if new.talks[zid].history:                       # whose the reply just written is, for as long as it is kept
            new.talks[zid].history[-1][REPLY_COMMIT] = txn.commit_id
        if session.writing is not None and session.writing.planner_added and new.talks[zid].planner_history:
            new.talks[zid].planner_history[-1][REPLY_COMMIT] = txn.commit_id
        new.last_replies[zid] = session.world.last_reply
        new.living = {key: value for key, value in session.world.living_state().items() if key in PLAYER_KEPT}
        heard = {**base.living.get(HEARD_KEY, {}), **({zid: new.living[HEARD_KEY]} if HEARD_KEY in new.living else {})}
        if heard:                                        # (what was heard elsewhere stays)
            new.living[HEARD_KEY] = heard
        older = [z for z, text in new.last_replies.items() if new.talk(z).history and not _is_of(text, new.talk(z).history[-1:])]
        _fit_talks(new.talks, zid)
        for z in older:                                  # of a turn before the zone's last one: nothing tells its age once
            if not _is_of(new.last_replies[z], new.talk(z).history):      # that turn is gone, so it goes with it
                del new.last_replies[z]
        new.turn_counted(txn.commit_id)
        if speakers:
            names = {n.id: n.name for n in self.zones[zid].npcs}
            new.met_npcs.setdefault(zid, {}).update({npc_id: names[npc_id] for npc_id in speakers})
        self._forget_unmet(new)
        # RFC-0003 §2.4: the log as the turn read it when it began; what came since, this turn's own events too, is unread
        new.cursor = txn.base_layer.last_seq()
        new.world_version = txn.new_layer.version
        back = base.copy()
        _fit_talks(back.talks, zid)
        back.previous = None
        new.previous = back.to_json()
        return new

    def _on_disk(self, layer: WorldLayer) -> tuple[bool | None, BaseException | None]:
        """(whether world.json holds `layer` (its version and commit marks), the interrupt that stopped the reading),
        read back after a world write that did not return: a write fails or is interrupted before the file is replaced
        (the old layer stays) or after it (the new one is there). The verdict is None when world.json cannot be read
        back (or what is read is no world save): then nothing tells which of the two happened, and the caller neither
        reports the write as done nor puts the old layer back as the truth (`CommitUnknown`, the world opened again).
        A read that fails is tried READ_BACK_TRIES times (a passing failure, a descriptor short for a moment, does not
        stop the world). The reading never raises: an interrupt (KeyboardInterrupt, SystemExit) while reading is a
        verdict of None and is handed back, for the caller to raise once its state is settled."""
        for _ in range(READ_BACK_TRIES):
            try:
                data = self.save.read_world()
            except Exception:
                continue
            except BaseException as interrupt:
                return None, interrupt
            return data["version"] == layer.version and data["commits"] == layer.commits, None
        return None, None

    def _settle_world_write(self, failure: BaseException, new: WorldLayer, old: WorldLayer, what: str) -> bool:
        """After a world write of the clock that did not return (the state lock held, `self.layer` the
        new layer, or not yet): the new layer stays when world.json holds it and return True (the write is done: the caller reports
        it done, never the failure, which a retry would act on again); put `old` back when it does not and return
        False (the caller raises the failure). When world.json cannot be read back, put `old` back for the reads this
        world still answers, mark the world as one that must be opened again and raise CommitUnknown; an interrupt,
        of the write or of the reading back, is raised as it was, the world marked all the same."""
        verdict, interrupt, unknown = None, None, None
        try:
            verdict, interrupt = self._on_disk(new)
        finally:                                  # settled even when something stops the reading half-way
            if verdict is not True:
                self.layer = old
                if verdict is None:
                    unknown = self._commit_unknown(what)
        if verdict is True:
            return True
        if interrupt is not None:
            raise interrupt
        if unknown is not None and isinstance(failure, Exception):
            raise unknown from None
        return False

    def _finish_commit(self, txn: _TurnTxn, session: Session, result: TurnResult) -> TurnResult:
        """Still holding the world lock (taken by `commit_flags`): check that both files can be written whole
        (`SharedSave.check_commit`: one that cannot leaves both as they were), write the player layer, then the world
        layer whose version was raised and whose `commits` names this turn; install the player state; or, when a write fails, put
        the world layer back to the one the turn was committed on (`prior_layer`: the newest, never the older one the
        turn read, so nothing another turn or the clock committed meanwhile is lost), write the player file back, and
        return the turn discarded (the world layer is the truth, RFC-0003 §2.4). A player file that could not be
        written back names a commit the world layer does not, and `open` puts it back. Once the world write has begun,
        a failure or an interrupt (KeyboardInterrupt, SystemExit) is judged by world.json itself (`_on_disk`): the
        file may have been replaced before the write call failed (a failure after the rename), and then the turn is
        committed and installed, never put back (the next commit would write over it). When world.json cannot be read
        back, whether the turn was committed is unknown: it is never reported as committed (nor is the player file
        written back: if the world file was replaced, the new player file is the one it names), the world is marked as
        one that must be opened again and CommitUnknown is raised (an interrupt is raised as it was, the world marked
        all the same). The turn's memories, and before them the consolidations of a day that ended (`_end_of_day`), are
        written only after the save succeeded, the memories as the world's committed turn."""
        installed = started = touched = False            # touched: the player file may no longer be the one before
        new_player = None
        try:
            new_player = self._player_after(txn, session, result.speakers)
            failure = None
            try:
                if self.save is not None:
                    player_json, world_json = new_player.to_json(), self._world_json(txn.new_layer)
                    self.save.check_commit(player_json, world_json)
                    self._write_world_first(txn.prior_layer)
                    touched = True
                    self.save.write_player(player_json)
                    started = True                       # from here the disk says whether the turn was committed
                    self.save.write_world(world_json)
            except Exception as caught:
                failure = caught
            verdict, interrupt = self._on_disk(txn.new_layer) if failure is not None and started else (None, None)
            if failure is not None and started and verdict is None:
                self.layer = txn.prior_layer
                unknown = self._commit_unknown("this turn")
                txn.release()
                if interrupt is not None:
                    raise interrupt
                raise unknown from None
            if failure is not None and not verdict:
                self.layer = txn.prior_layer
                if touched:
                    try:
                        self.save.write_player(txn.base_player.to_json())
                        self._install_written_player(self.players[txn.player_id])
                    except Exception:                     # the file names a commit the world layer does not: a later open
                        self._uncommitted.add(txn.player_id)      # rolls it back to its previous state
                txn.release()
                why = str(failure) if isinstance(failure, SaveError) else type(failure).__name__
                notes = tuple(result.notes) + (f"（存檔：本回合沒有寫入（{why}），已依世界層版本回滾）",)
                return TurnResult("discarded", "", (), notes, self._snapshot_after(txn.base_player, txn.prior_layer),
                                  "refused", reason=REASON_COMMIT, retries=result.retries)
            self.layer = txn.new_layer
            self._install_written_player(new_player)
            installed = True
            txn.release()
            notes = [*result.notes, *session._after_save]
            if failure is not None:
                notes.append(f"（存檔：寫入時出錯（{type(failure).__name__}），但世界檔已寫入：本回合已提交）")
            if txn.revalidated:
                notes.append("（世界狀態在本回合期間已改變，本回合已依最新的世界狀態重新驗證）")
            memory_notes: list[str] = []
            session.turn = txn.new_layer.turn                # the memory's turn: the world's committed turns
            # and its time: the one clock of the world the turn was committed on (RFC-0003 §2.2), for every NPC alike;
            # it may have moved on since the turn began
            session.elapsed_minutes = session.world.minute = txn.new_layer.minute
            session.commit_memory(memory_notes)              # the world save is the commit point of memory
            notes += memory_notes
            return TurnResult("committed", result.text, result.flags_set, tuple(notes), result.world_snapshot,
                              choices=result.choices, planner_added=result.planner_added,
                              memory_left_out=tuple((report.npc_id, tuple(report.failures))
                                                    for report in session.memory_reports
                                                    if getattr(report, "failures", ())),
                              memory_failed=tuple(session.memory_failed),
                              short_choices=result.short_choices, retries=result.retries,
                              passages=result.passages, body_chars=result.body_chars, speakers=result.speakers,
                              rewrite_failed=result.rewrite_failed, told_by_engine=result.told_by_engine,
                              mended_chars=result.mended_chars, unconfirmed=result.unconfirmed,
                              flag_doubt=result.flag_doubt, told_done=result.told_done, fight=result.fight, trade=result.trade, no_trade=result.no_trade, made_up=result.made_up)
        except CommitUnknown:
            raise
        except BaseException:
            try:
                if not installed and txn.holding:
                    verdict = None
                    try:
                        verdict = self._on_disk(txn.new_layer)[0] if new_player is not None and started else False
                    finally:
                        if verdict:
                            self.layer = txn.new_layer
                            self._install_written_player(new_player)
                        else:
                            self.layer = txn.prior_layer
                            if touched:                   # nobody wrote it back
                                self._uncommitted.add(txn.player_id)
                            if verdict is None:
                                self._commit_unknown("this turn")
            finally:
                txn.release()                 # whatever comes meanwhile, the world lock is never left held
            raise

    # -- the save ----------------------------------------------------------------------

    def _world_json(self, layer: WorldLayer | None = None) -> dict:
        layer = self.layer if layer is None else layer
        return {"schema": WORLD_SAVE_SCHEMA, "world_id": self.world_id, "pack": self.pack_lock,
                "version": layer.version, "turn": layer.turn, "minute": layer.minute, "seed": self.seed,
                "shared_flags": sorted(layer.shared_flags),
                "zones": {zid: {"world_flags": sorted(layer.world_flags.get(zid, ())),
                                "consolidated_day": layer.consolidated_days[zid]} for zid in sorted(self.zones)},
                "commits": dict(sorted(layer.commits.items())),
                "events": [dict(event) for event in layer.events],
                **({LIVING_KEY: {zid: layer.living[zid] for zid in sorted(layer.living)}} if layer.living else {})}

    def close(self) -> None:
        """End this world, whether it has a save or not, and close the save it opened (`SharedWorld.create` / `open` /
        `import_save`), if any, and a memory store it opened itself for it. Whatever is being changed is changed whole first, a
        committed turn's memory included, and nothing is begun any more (`WorldNeedsReopen`; the world and the players it held may
        still be read, and so may a memory store of the host's, for as long as that is open);
        then the save's lock is let go of: only then may the save be opened again. Closing it again does nothing."""
        self._life.end(CLOSED)
        try:
            idle, self._idle_memory = self._idle_memory, None
            if idle is not None:
                idle.close()
            if self._closes_memory and self.memory is not None and hasattr(self.memory, "close"):
                self.memory.close()
                self._closes_memory = False
        finally:
            if self.save is not None:
                self.save.close()


# --------------------------------------------------------------------------- reading, checking and importing the layer


def _check_place(save: SharedSave) -> None:
    """SharedWorldError when the directory of a world to be made holds a save already: a shared world's, or a
    single-player one, whose memory and files the world would write among."""
    if _there(save.root, INDEX_FILE) is not None:         # (first: a single-player save has a world.json too, `save.PLACEHOLDER`)
        raise SharedWorldError("the directory already holds a single-player save (index.json): a shared world is made in a "
                               "directory of its own")
    if save.has_world():
        raise SharedWorldError("a shared world save already exists in that directory")
    if _there(save.root, CHANGE_DIR) is not None:
        try:
            if not save.root.listdir(CHANGE_DIR, limit=1):
                return
        except (OSError, BudgetSpent):
            pass
        raise SharedWorldError(f"the directory already holds {CHANGE_DIR}: a shared world needs a directory of its own")


def _check_new_place(save: SharedSave) -> None:
    """SharedWorldError unless a new world may be made in the directory (`SharedWorld.create`)."""
    _check_place(save)
    leftover = "an import that stopped part way" if _there(save.root, IMPORT_MARK) is not None else _leftover(save)
    if leftover is not None:
        raise SharedWorldError(f"the directory already holds {leftover}: a new world is made in a directory of its own")


def _check_import_place(save: SharedSave, player_id: str) -> None:
    """SharedWorldError unless a save may be imported into the directory as `player_id`'s: it holds nothing of a world, or
    what an import that stopped part way left there (IMPORT_MARK)."""
    _check_place(save)
    if any(pid != player_id for pid in save.list_players()):
        raise SharedWorldError("the target directory holds the saves of other players: a save is imported into a "
                               "directory of its own")
    leftover = _leftover(save) if _there(save.root, IMPORT_MARK) is None else None
    if leftover is not None:
        raise SharedWorldError(f"the target directory already holds {leftover}, which no import that stopped part way left "
                               "there: a save is imported into a directory of its own")


def _leftover(save: SharedSave) -> str | None:
    """What a directory a new world is made in already holds that `open` would take for the world's (a player save, an
    NPC memory), said for the error; None when it holds neither."""
    for rel, what in ((PLAYERS_DIR, "player saves"), ("memory", "NPC memory")):
        kind = _there(save.root, rel)
        if kind is None:
            continue
        if kind != "dir":
            return f"a {rel} that is not a directory"
        try:
            if save.root.listdir(rel, limit=1):
                return what
        except BudgetSpent:
            return what
        except OSError as failure:
            return f"a {rel} that cannot be listed ({failure.strerror or type(failure).__name__})"
    return None


def _check_store(memory) -> None:
    """SharedWorldError for a memory that can only be read: a world that plays turns has to record them, and to bring back what
    was recorded of turns that never happened; one that only seemed to would remember them at the next start."""
    if memory not in (None, False) and getattr(memory, "read_only", False):
        raise SharedWorldError("a world is played with a memory it can write: this store is read only (memory=False for none)")
    if memory in (None, False):
        return
    try:
        if is_anothers(memory):
            raise SharedWorldError(ANOTHERS)
    except MemoryRuleError as failure:
        raise SharedWorldError(str(failure)) from None


def _idle_store(memory, save: SharedSave | None, zones: dict, npc_tiers: dict[str, str] | None = None):
    """The memory the save itself keeps (`memory/`), for a world that plays without one or with a store of another place:
    None when that is the one it plays with, or the save keeps none. It is for what must reach every memory of a player
    (`SharedWorld._stores`), never for a turn. SaveError when it cannot be told, or opened."""
    root = getattr(memory, "root", None)
    if save is None or isinstance(root, SaveRoot) and root.same_directory(save.root) or not _has_memory(save.root):
        return None
    try:
        store = SqliteStore(save.root, policy=_policy_for(zones, npc_tiers))
    except MemoryRuleError as failure:
        raise SaveError(str(failure)) from None
    store.group_by_audience()
    return store


def _own_store(memory, save: SharedSave | None, zones: dict, npc_tiers: dict[str, str] | None = None):
    """(the store a shared world uses, whether it opened it): `memory` when it is a store, none when it is False, and
    when it is None the save's own SqliteStore (none without a save)."""
    if memory is False or (memory is None and save is None):
        return None, False
    if memory is not None:
        return memory, False
    try:
        return SqliteStore(save.root, policy=_policy_for(zones, npc_tiers)), True
    except MemoryRuleError as failure:
        raise SaveError(str(failure)) from None


#: where a world-layer flag reference of a zone holds (`theseed.world.state.world_key`): the world layer's
#: `shared_flags` for a shared flag, the zone's `world_flags` for a world flag of the zone
_world_key = world_key


def _player_key_holds(key: tuple, state: PlayerState) -> bool:
    if key[0] == "shared":
        return key[1] in state.shared_flags
    return key[2] in state.personal_flags.get(key[1], ())


def _key_holds(key: tuple, layer: WorldLayer) -> bool:
    if key[0] == "shared":
        return key[1] in layer.shared_flags
    return key[2] in layer.world_flags.get(key[1], ())


def _key_name(key: tuple) -> str:
    return key[1] if key[0] == "shared" else f"{key[1]}/{key[2]}"


#: every world-layer exclusive pair of the pack (`theseed.world.state.world_layer_pairs`): one layer of one world,
#: checked whole by every commit and by `open`
_world_pairs = world_layer_pairs


def _same_layer_pairs(world, scope: str):
    """The exclusive pairs of a zone whose two flags are both of `scope` ("world" or "player") and of the zone itself:
    the pairs one player's layer checks on its own (the world layer's pairs, across zones too, are `_world_pairs`). A
    pair of a player flag and a world flag is an audit error (RFC-0003 §2.5): a pack that holds one is never loaded."""
    return [pair for pair in world.exclusive
            if not any("/" in ref for ref in pair) and all(world.rule_scope(ref) == scope for ref in pair)]


def _check_listed(refs: set[str], flags: dict, where: str) -> None:
    """SaveError when a list of shared flags names one its own save does not hold in the owner's zone (`flags`: the flags
    of the layer by zone): what the save says of itself, whatever the pack shares now (RFC-0002 §2.6)."""
    for ref in sorted(refs):
        owner, _, flag = ref.partition("/")
        if flag not in flags.get(owner, ()):
            raise SaveError(f"{where}: shared_flags: {ref!r} is not established in its owner zone")


def _shared_as_declared(worlds: dict, flags: dict, scope: str) -> set[str]:
    """The shared flags of one layer under the pack as it is now (RFC-0002 §2.6, RFC-0003 §2.1): each the manifest
    shares, of `scope` by its owner zone's rule, that the layer holds in the owner's zone (`flags`)."""
    declared = next(iter(worlds.values())).shared_declared
    out = set()
    for ref, owner in declared.items():
        flag = ref.partition("/")[2]
        world = worlds.get(owner)
        if world is not None and flag in world.allowed_flags and world.rule_scope(flag) == scope \
                and flag in flags.get(owner, ()):
            out.add(ref)
    return out


def _still_declared(worlds: dict, flags: dict) -> tuple[dict[str, set[str]], list[str]]:
    """`flags` (by zone) without those their zone no longer declares, and these (`<zone>/<flag>`). A zone the pack does
    not hold keeps what it had: it is refused, never emptied."""
    gone = [f"{zid}/{flag}" for zid, held in sorted(flags.items()) if zid in worlds
            for flag in sorted(held) if flag not in worlds[zid].allowed_flags]
    dropped = set(gone)
    kept = {zid: {flag for flag in held if f"{zid}/{flag}" not in dropped} for zid, held in flags.items()}
    return kept, gone


def _drop_undeclared(worlds: dict, state: PlayerState) -> set[str]:
    """Take the flags their zone no longer declares out of a player's layer and the rollback copy it keeps; the zones
    they were of."""
    state.personal_flags, gone = _still_declared(worlds, state.personal_flags)
    if state.previous is not None:
        kept, before = _still_declared(worlds, state.previous["personal_flags"])
        if before:
            state.previous = {**state.previous, "personal_flags": {zid: sorted(held) for zid, held in kept.items()}}
        gone = gone + before
    return {ref.partition("/")[0] for ref in gone}


def _share_as_declared(worlds: dict, layer: WorldLayer) -> list[str]:
    """Make the world layer's shared flags again under the pack as it is now; a note for each that changed (they are
    written with the next world write)."""
    now = _shared_as_declared(worlds, layer.world_flags, "world")
    notes = [f"shared flag {ref} is no longer shared: it is dropped" for ref in sorted(layer.shared_flags - now)]
    notes += [f"shared flag {ref} is now shared: it is added" for ref in sorted(now - layer.shared_flags)]
    layer.shared_flags = now
    return notes


def _share_players_as_declared(worlds: dict, state: PlayerState) -> bool:
    """`_share_as_declared` for a player's layer and the rollback copy it keeps; whether anything changed."""
    now = _shared_as_declared(worlds, state.personal_flags, "player")
    changed, state.shared_flags = state.shared_flags != now, now
    if state.previous is not None:
        back = sorted(_shared_as_declared(worlds, state.previous["personal_flags"], "player"))
        changed |= state.previous["shared_flags"] != back
        state.previous = {**state.previous, "shared_flags": back}
    return changed


def _check_layer(worlds: dict, layer: WorldLayer) -> None:
    """SaveError when the world layer holds what the pack does not allow: a zone's world flag that is not a world-scope
    flag it declares, a shared flag the manifest does not share or its owner zone has not established, two flags of
    the world layer that exclude each other (`_world_pairs`: a pair one zone declares between its world flag and a
    shared flag, or a world flag of the zone that owns the shared flag, is checked as a pair of one zone is; a commit
    refuses the second of the two in either order)."""
    for zid, flags in layer.world_flags.items():
        world = worlds[zid]
        bad = sorted(f for f in flags if f not in world.allowed_flags or world.rule_scope(f) != "world")
        if bad:
            raise SaveError(f"world.json: zones[{zid!r}].world_flags: {bad[0]!r} is not a world-scope flag the zone "
                            "declares")
    for key, others in sorted(_world_pairs(worlds).items()):
        hit = sorted(other for other in others if _key_holds(other, layer)) if _key_holds(key, layer) else []
        if hit:
            where = f"shared_flags: {key[1]!r}" if key[0] == "shared" else f"zones[{key[1]!r}].world_flags: {key[2]!r}"
            raise SaveError(f"world.json: {where} and a flag of the world layer it excludes both hold: "
                            f"{_key_name(key)} excludes {_key_name(hit[0])}")
    for ref in sorted(layer.shared_flags):
        owner, _, flag = ref.partition("/")
        world = worlds.get(owner)
        if world is None or world.shared_declared.get(ref) != owner or flag not in layer.world_flags.get(owner, ()) \
                or world.rule_scope(flag) != "world":
            raise SaveError(f"world.json: shared_flags: {ref!r} is not a world-scope shared flag of the pack "
                            "established in its owner zone")


def _check_player(worlds: dict, layer: WorldLayer, state: PlayerState, where: str) -> None:
    """SaveError when a player layer does not fit the pack and the world layer: its zone, its personal flags
    (player-scope flags their zone declares), two of its personal flags in a zone that exclude each other. A personal
    flag and a world flag of the zone that exclude each other may both hold (`_same_layer_pairs`): `open` never refuses
    a world for what two players legally established in turn."""
    if state.zone_id not in worlds:
        raise SaveError(f"{where}: zone {state.zone_id!r} is not a zone of this pack")
    for zid, flags in sorted(state.personal_flags.items()):
        world = worlds.get(zid)
        if world is None:
            raise SaveError(f"{where}: personal_flags: zone {zid!r} is not a zone of this pack")
        bad = sorted(f for f in flags if f not in world.allowed_flags or world.rule_scope(f) != "player")
        if bad:
            raise SaveError(f"{where}: personal_flags[{zid!r}]: {bad[0]!r} is not a player-scope flag the zone declares")
        hit = next((pair for pair in _same_layer_pairs(world, "player") if pair <= flags), None)
        if hit is not None:
            names = sorted(hit)
            raise SaveError(f"{where}: personal_flags[{zid!r}]: two of them exclude each other: "
                            f"{names[0]} and {names[1]}")
    for key, others in sorted(player_layer_pairs(worlds).items()):      # one player's layer is one layer across zones
        hit = sorted(other for other in others if _player_key_holds(other, state)) \
            if _player_key_holds(key, state) else []
        if hit:
            raise SaveError(f"{where}: two flags of this player's layer that exclude each other both hold: "
                            f"{_key_name(key)} excludes {_key_name(hit[0])}")
    for ref in sorted(state.shared_flags):
        owner, _, flag = ref.partition("/")
        world = worlds.get(owner)
        if world is None or world.shared_declared.get(ref) != owner or world.rule_scope(flag) != "player" \
                or flag not in state.personal_flags.get(owner, ()):
            raise SaveError(f"{where}: shared_flags: {ref!r} is not a player-scope shared flag of the pack this player "
                            "established in its owner zone")
    for key, held in (("last_replies", state.last_replies), ("zones", state.talks)):
        for zid in held:
            if zid not in worlds:
                raise SaveError(f"{where}: {key}: zone {zid!r} is not a zone of this pack")


def _check_world_id(zones: dict, world_id) -> None:
    """SaveError when a zone of the pack is of another world than the save's `world_id` (its manifest's `world_id`;
    None for a manifest that states none): a save is never played on with the zones of another world."""
    for zid in sorted(zones):
        manifest = zones[zid].world if isinstance(zones[zid].world, dict) else {}
        stated = manifest.get("world_id")
        if (stated if isinstance(stated, str) else None) != world_id:
            raise SaveError("world.json is a save of another world (its world_id is not the pack's): it is not opened "
                            "with this pack")


def _check_one_pack(zones: dict) -> None:
    """SharedWorldError when the zones are not of one world pack: their manifests state more than one `world_id` (one
    that states none counts as None), or they were read with more than one manifest (each zone's `root`, the directory
    of the world-pack.yaml its load read). A shared world is one pack of one world: `zones_of_pack` gives such zones,
    and a host that loads its zones itself is held to the same."""
    stated = set()
    for zone in zones.values():
        manifest = zone.world if isinstance(getattr(zone, "world", None), dict) else {}
        wid = manifest.get("world_id")
        stated.add(wid if isinstance(wid, str) else None)
    if len(stated) > 1:
        raise SharedWorldError("the zones are of more than one world (their manifests state more than one world_id): "
                               "a shared world is one pack of one world")
    roots = {os.path.abspath(zone.root) for zone in zones.values() if getattr(zone, "root", None) is not None}
    if len(roots) > 1:
        raise SharedWorldError("the zones were read with more than one world-pack.yaml: a shared world is one pack of "
                               "one world (zones_of_pack gives the zones of one pack)")


def _check_zones(zones: dict) -> None:
    """SharedWorldError unless the zones may be one shared world: of one pack (`_check_one_pack`), their days of one length
    (`_check_main_cycles`), and none of their NPCs marked `publicly_known` who may not be: the list of the people of a
    zone names those to every player (`public_npc_problems`, which `zones_of_pack` checks with the rest; a host that
    loads its zones itself is held to it too)."""
    _check_one_pack(zones)
    _check_main_cycles(zones)
    problems = public_npc_problems(list(zones.values()))
    if problems:
        raise SharedWorldError(f"the zones cannot be a shared world: {safe_line(problems[0])}")


def _check_main_cycles(zones: dict) -> None:
    """SharedWorldError when the zones' main cycles are not of one length (RFC-0003 §2.2), whether or not the pack
    declares shared flags: a shared world has one clock, so one answer to which day it is, and the memory of an NPC of
    several zones fades at one speed in all of them."""
    lengths = main_cycle_lengths(list(zones.values()))
    if lengths:
        raise SharedWorldError(f"the zones' main cycles are not of one length ({safe_line(lengths)}): a shared world has "
                               "one clock, and its day is as long in every zone")


def _world_id_of(zones: dict) -> str | None:
    for zid in sorted(zones):
        manifest = zones[zid].world if isinstance(zones[zid].world, dict) else {}
        wid = manifest.get("world_id")
        if isinstance(wid, str):
            return wid
    return None


def _layer_from_json(data: dict) -> WorldLayer:
    layer = WorldLayer(version=data["version"], turn=data["turn"], minute=data["minute"])
    for zid, entry in data["zones"].items():
        layer.world_flags[zid] = set(entry["world_flags"])
        if "consolidated_day" in entry:
            layer.consolidated_days[zid] = entry["consolidated_day"]
    layer.shared_flags = set(data["shared_flags"])
    layer.events = [dict(event) for event in data["events"]]
    layer.commits = dict(data["commits"])
    layer.living = copy.deepcopy(data.get(LIVING_KEY, {}))
    return layer


def _check_living(worlds: dict, layer: WorldLayer) -> None:
    """SaveError unless what the world layer keeps of what each zone does by itself may be that zone's, at the layer's clock."""
    for zid, living in layer.living.items():
        if zid not in worlds:
            raise SaveError(f"world.json: {LIVING_KEY}: zone {zid!r} is not a zone of this pack")
        try:
            check_living(worlds[zid], living, of=("zone",), minute=layer.minute)
        except ValueError as failure:
            raise SaveError(f"world.json: zone {zid!r}: {failure}") from None
    if sum("event" in living for living in layer.living.values()) > 1:
        raise SaveError("world.json: an event is on in two zones, and one is at a time")


def _living_as_declared(worlds: dict, layer: WorldLayer) -> list[str]:
    """(a pack change that was accepted) Drop from the world layer what the zones do not have any more; a note of each thing."""
    notes = []
    for zid in [zid for zid in layer.living if zid in worlds]:
        living, gone = living_that_fits(worlds[zid], layer.living[zid], layer.minute)
        layer.set_living(zid, living)
        notes += [f"zone {zid!r}: {note}" for note in gone]
    return notes


def _days_of_older_saves(layer: WorldLayer, zones: dict, saves: list[dict]) -> bool:
    """Give the world layer the day handled in each zone (`consolidated_days`) when its world.json was written before it
    kept them; True when any was missing (the open then writes it). Each player save of that version (`saves`) says the
    last day its player's turns handled in a zone: the latest of them is the day the zone's NPCs were consolidated for.
    A zone none of them says takes the day the clock is in (`SharedWorld.__init__`): what happened since is consolidated
    with the next day's end, never a day twice. So does every zone when a player's state is of this version (an older
    world.json put back, RFC-0003 §2.7: a player rolls back to the state a newer file keeps): the days that player's
    turns handled are no longer said anywhere, and the others' may be earlier."""
    missing = [zid for zid in zones if zid not in layer.consolidated_days]
    told = saves if all(_is_older(data) for data in saves) else []
    for zid in missing:
        days = [data["zones"][zid]["consolidated_day"] for data in told if zid in data["zones"]]
        if days:
            today = layer.minute // max(1, _zone_cycle_minutes(zones[zid]))
            layer.consolidated_days[zid] = min(max(days), today)
    return bool(missing)


def _days_as_the_clock_is(layer: WorldLayer, zones: dict) -> None:
    """A day handled that is past the one the clock is in (a pack whose days grew longer) counts as today: the end of
    the days to come is handled, as a single-player session does (`Session.resume`)."""
    for zid, day in layer.consolidated_days.items():
        if zid in zones:
            layer.consolidated_days[zid] = min(day, layer.minute // max(1, _zone_cycle_minutes(zones[zid])))


def _import_v2(zones: dict, data: dict, seed: int | None):
    """(layer, personal flags by zone, current zone, seed, turns, last replies by zone, minute) of a v2 save
    wrapped from the single-player save (`SaveGame.read`: a v1 save arrives wrapped as v2). A flag the save's
    snapshots establish is shared when the manifest shares it now (`shared_now`, RFC-0002 §2.6, RFC-0003 §2.8), in
    the layer of its scope: a `world` one in the world layer's `shared_flags` (and its owner zone's world flags), a
    `player` one in the player's `shared_flags` (and their personal flags of the owner zone). The save's own
    `shared_flags` list is not trusted: a flag it lists the pack does not share, or its owner zone does not hold, is
    dropped, and one the list leaves out but the pack shares and its owner holds is added. The player's shared flags
    and the notes (a zone's snapshot flag the zone no longer declares is dropped, one note each) come before the
    save's elapsed minutes and the bag on the shared clock. The turn count is the save's commit point (the turns of all its zones, `committed_turns`).
    The day handled in every zone is the one the shared clock is in (RFC-0003 §2.8: the save's own were counted by each
    zone's own minute): the world the layer is given to says it."""
    if "" in data["zones"]:                      # a zone that states no zone_id (RFC-0002 §2.6): refused before any file
        raise SaveError("the save holds a zone without a zone_id (the key \"\"): every zone of a shared world states "
                        "one, so the save is not imported")
    current = data["current_zone"]
    if current not in zones:
        raise SaveError(f"the save's current_zone {current!r} is not a zone of this pack")
    entry = data["zones"][current]
    if not isinstance(entry.get("world"), dict):
        raise SaveError("the save holds no snapshot for its current zone")
    minute = entry["world"].get("minute")
    if not _int_ok(minute):
        raise SaveError(f"the save's snapshot has no minute for zone {current!r}")
    world_seed = seed if seed is not None else entry["world"].get("seed")
    if isinstance(world_seed, bool) or not isinstance(world_seed, int):
        raise SaveError("the save's snapshot has no integer seed")
    layer = WorldLayer(minute=minute)
    personal: dict[str, set[str]] = {}
    worlds = {}
    notes: list[str] = []
    # All flags were this player's. Check their pending trades before discarding the zones' separate histories.
    pending = pending_trades(zones, _zone_flags(data["zones"]), set(data[BAG_KEY]["once"]) if BAG_KEY in data else set())
    for zid, zone_entry in data["zones"].items():
        if zid not in zones:
            raise SaveError(f"the save holds zone {zid!r}, which is not a zone of this pack")
        snapshot = zone_entry.get("world")
        if not isinstance(snapshot, dict):
            raise SaveError(f"the save holds no snapshot for zone {zid!r}")
        world, sold = World(zones[zid], seed=world_seed, start_minute=0), {}
        if pending:
            try:
                check_saved_living(world, snapshot.get("minute"), snapshot.get(LIVING, {}))
            except ValueError as failure:
                raise SaveError(f"the save does not fit zone {zid!r}: {failure}") from None
        if LIVING in snapshot:                      # each zone's own clock counted it, and here there is one clock
            living = snapshot[LIVING]
            snapshot = {key: value for key, value in snapshot.items() if key != LIVING}
            sold = living.get(STOCK_KEY, {}) if isinstance(living, dict) else {}
            if sold != {}:                          # (what the player bought comes along: so does that it is sold)
                try:
                    check_stock(sold)
                except ValueError as failure:
                    raise SaveError(f"the save does not fit zone {zid!r}: {failure}") from None
            if sold == {} or set(living) != {STOCK_KEY}:
                notes.append(f"zone {zid!r}: what the world was doing by itself is not taken over")
        held = snapshot.get("flags")
        if isinstance(held, list):                  # RFC-0002 §2.6: a flag the zone no longer declares is dropped
            gone = [f for f in held if isinstance(f, str) and f not in world.allowed_flags]
            if gone:
                snapshot = {**snapshot, "flags": [f for f in held if not isinstance(f, str) or f in world.allowed_flags]}
                notes += [f"zone {zid!r}: flag {name} is no longer declared: it is dropped" for name in gone]
        try:
            world.restore(snapshot)
        except ValueError as failure:
            raise SaveError(f"the save does not fit zone {zid!r}: {failure}") from None
        worlds[zid] = world
        world.stock = sold
        if taken := stock_taken_over(world, minute):
            layer.set_living(zid, {STOCK_KEY: taken})
        layer.world_flags[zid] = set()
        for flag in snapshot["flags"]:
            if world.rule_scope(flag) == "world":
                layer.world_flags[zid].add(flag)
            else:
                personal.setdefault(zid, set()).add(flag)
    # RFC-0003 §2.8, RFC-0002 §2.6: the shared flags are those the manifest shares now whose owner zone's snapshot
    # holds them; the single-player save's own list is not trusted (it may come from before the flag was shared)
    personal_shared: set[str] = set()
    declared: dict[str, str] = {}
    for world in worlds.values():
        declared.update(world.shared_declared)
    for ref in sorted(declared):
        owner = declared[ref]
        world = worlds.get(owner)
        if world is None:
            continue
        flag = ref.partition("/")[2]
        if flag not in world.flags:
            continue
        if world.rule_scope(flag) == "world":
            layer.shared_flags.add(ref)                  # every player's: the world layer
        else:
            personal_shared.add(ref)                     # the importing player's alone (RFC-0003 §2.8)
    turns = committed_turns(data)
    if not _int_ok(turns):
        raise SaveError("the save holds more turns than a shared world counts")
    layer.turn = turns
    last_replies = {zid: reply for zid, zone_entry in data["zones"].items()       # RFC-0003 §2.1: each zone's own
                    if isinstance(reply := zone_entry["world"].get("last_reply"), str) and reply}
    elapsed = data["elapsed_minutes"]
    bag = daily_taken_over(data[BAG_KEY], minute, worlds) if BAG_KEY in data else None
    return layer, personal, current, world_seed, turns, last_replies, minute, personal_shared, notes, elapsed, bag
