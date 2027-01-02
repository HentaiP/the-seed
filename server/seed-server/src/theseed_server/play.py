"""The play API's service (RFC-0004): sign-in, sessions, characters, turns, the world summary, announcements, travel and
support, with no HTTP in it (`theseed_server.play_http` is the routes).

One process serves one shared world (RFC-0003, `theseed.session.shared.SharedWorld`, saved below `<data>/play/world/`;
`<data>/play/server.lock` keeps a second server off the same data directory). A turn is queued per zone (first in,
first out; zones in parallel), runs on a pool of its own (`max_running_turns` at once, never the MCP workers), and its
result is sent only once the engine validated and committed the whole turn: the stream sends validated narration, never
a draft.

The world decides a turn's commit under its lock and asks this service first (`SharedWorld.act(commit_check=...)`): a
turn that was cancelled, ran out of time or meets a stopping server is refused there and writes nothing. A turn let
through has its commit mark written to its record before the world writes anything, so after a stop the record and the
world agree: at start, a turn left `queued` or `running` is `committed` when the world holds its mark (the world wrote
it) and voided `server_restarted` otherwise. The model call is given up at the turn's check time (`DeadlineText`), so
the zone's queue goes on; the check time leaves the turn's last `commit_reserve` seconds to the save.

Stream events are not stored: they are what a turn's record says now (`turn_events`), with ids fixed by what they are
(what a queued turn is told of its wait counts up from 1, `started` is 1001, `commit_unknown` 1002, then the end: `voided` 1003, or
the narration segments from 1003 and `committed` after them; a turn recorded voided and then corrected to committed, the
world holding it, sends `corrected` 1004 past the `voided` it may have sent, then its narration from 1005). The ids only grow along a turn's life, and are the same after a restart, so a
stream resumed with `Last-Event-ID` misses nothing and repeats nothing, and a first connection gets the turn's state as
it is now.

A turn's end is written to its record before anyone is told of it (`_end`): one that cannot be written leaves the turn
`running` and is written again until it is, so what a client was told is what a restart finds.

Every background thread (a turn, a timer, a support reply, the periodic work) catches what it does not expect, logs its
type alone, and leaves its turn or message in a final state: a turn always ends `committed` or `voided`, and its zone's
queue goes on.

When the world cannot tell whether a write of it was committed (`CommitUnknown`: world.json could not be read back) or
says it must be opened again (`WorldNeedsReopen`), the service stops giving it work (new turns and changes are `503
server_busy`), lets the turns in flight end (they are refused by the world and voided `internal`), closes it and opens
it again from disk (`_reopen`, tried again every REOPEN_RETRY_SECONDS while the disk cannot be read). The turn whose
commit was unknown stays `running` and says so (`commit_unknown` on the turn and in its stream: never reported
committed, never voided) until the world is open again; then its commit mark decides, as at a start.

Locks: `self.lock` (a Condition) guards every record of the service; the world's own locks guard the world. The world
calls the commit check holding its lock and the check takes `self.lock`, so nothing here calls into the world while it
holds `self.lock`; a player an operator or a travel is changing is held in `self.busy` meanwhile, so no turn of theirs
is queued.
"""

from __future__ import annotations

import base64
import bisect
import contextlib
import copy
import errno
import hashlib
import heapq
import hmac
import ipaddress
import json
import math
import os
import re
import secrets
import stat
import threading
import time
import urllib.error
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass, field, replace

from theseed.core.errors import BudgetSpent, MalformedResponse, UnusableResponse
from theseed.core.text import fold_name, safe_line
from theseed.fs import PackRoot, open_beneath
from theseed.llm import EndpointAdapter, ModelSet, NoRoom, TextBackedDecision, bind_session, is_configured, telling_refusals, told_of_refusals, too_many, unwrap
from theseed.llm.client import TransportFailure
from theseed.memory import TierPolicy
from theseed.memory.stores import check_npc_id, check_zone_id
from theseed.pack.analysis import near_of, shared_flags_of
from theseed.session.daytime import part_of
from theseed.session.engine import REASON_BAD_OUTPUT, MemoryPace
from theseed.session.fighting import NO_ROUND
from theseed.session.flagcheck import unjudged
from theseed.session.save import PackChanged, SaveError
from theseed.session.shared import (BAG_KEY, CAST_REVALIDATION_REFUSED, FLAGS_REVALIDATION_REFUSED, MAX_HISTORY_TURNS,
                                    MAX_PLAYERS, MIN_NAME_CHARS, READ_BACK_TRIES,
                                    CommitUnknown, PlayerBusy, PlayerFileUnknown, PlayerRemoving, PlayerState,
                                    EVENT_KIND, EventChanged, SharedSave, SharedWorld, SharedWorldError, UnknownPlayer, WorldNeedsReopen, reply_digest)
from theseed.world import WeatherPace, World, opening_text, zones_of_pack
from theseed.world.state import Reader, names_absent

from . import play_sent
from .play_discord import Discord, DiscordOverloaded, DiscordRefused, DiscordUnavailable
from .play_outside import OthersMayChange, Outside, looked_at
from .play_names import (ACTION_LINES, ACTION_MAX, APPEARANCE_MAX, MESSAGE_MAX, name_problem, normal_name,
                         plain_text)
from .play_pace import TURN_TEXTS, Pace
from .play_scenes import Scene, staged, staging_ok
from .play_store import (CONFLICTS, GENERATION, PLAY_DIR, PLAYER_FILE_BYTES, QUARANTINE, RESTORE, RESTORED, SET_ASIDE_RE, Blocks, Daily, Files, StoreError, Window,
                         encode, load_key, parse_rfc3339, patiently, rfc3339, system_word)
from .play_text import FORMAT, KEPT, kept, told, vouched
from .play_usage import Counted, Tally, UsageLog
from .settings import BUILTIN_RESERVED_NAMES, MAX_ZONE_QUEUE, Settings

SESSION_COOKIE = "__Host-seed_play"
OAUTH_COOKIE = "__Host-seed_play_oauth"
LOGIN_PATH = "/play/v1/auth/login"
OAUTH_SECONDS = 300
MAX_PENDING_LOGINS = 1024
MAX_PENDING_PER_ADDRESS = 8             # sign-ins one address may have open: one flood cannot push out everyone else's
CALLBACKS_PER_ADDRESS = 10              # codes Discord refused, per address and per minute, before none is sent
CALLBACKS_PER_MINUTE = 30               # answers of 429 or 5xx in all, before no code is sent for a minute
TURN_RECORDS_SHOWN = 200
TURN_RECORD_DAYS = 7
TURN_RECORDS_KEPT = 300                 # what one player's turn file keeps at most, the oldest finished going first
TURN_FILE_BYTES = 1024 * 1024
SUPPORT_RECORDS_KEPT = 200
SUPPORT_FILE_BYTES = 512 * 1024
ANNOUNCEMENTS_KEPT = 1000
IDEMPOTENCY_SECONDS = 86400
SEGMENT_CHARS = 160
HIGHLIGHTS = 10
KEPT_BAGS = "kept-bags.json"               # `server/keep_bags.py` made it, and takes it away
CHANGED = "發生了變化"                         # said of a zone when no more may be said of what happened there
SESSION_TOUCH_SECONDS = 60
RETENTION_EVERY_SECONDS = 3600
#: how long NPC memory keeps a backup of what a consolidation took out (RFC-0003 §2.3, RFC-0004 §2.12): it may quote a
#: player, so a shorter `action_retention_days` shortens it too, and a longer one never lengthens it
MEMORY_BACKUP_DAYS = 30
SUPPORT_REPLY_SECONDS = 180             # a reply still pending after this is failed (a support call that never returned)
SUPPORT_WAITS_SECONDS = 60.0            # how long a reply waits for its place at the pace of the model calls
MAX_SUPPORT_RUNNING = 8                 # support replies waited for at once, server-wide
MAX_SUPPORT_CALLS = 24                  # ... and with those nobody waits for any more, whose calls run on
SUPPORT_REPLY_MAX = 2000                # characters of one reply
SUPPORT_HISTORY = 20                    # earlier messages (and replies) of the player's conversation support reads
COMMIT_RESERVE_SECONDS = 10.0           # at most this much of a turn's time is kept for its save
MODEL_ENDS_BEFORE = 0.3                 # ... and this share of it more, between the last model call and the commit check
MAX_SESSIONS_PER_PLAYER = 10            # one player's sessions at most (a sign-in past it ends their least used)
#: a foe fought in the 3D scene (`play.hunts`): how many a player may have begun at once and how many of those paid are remembered, how long one is
#: good for (and how long it is remembered once it is paid), the least time between two that are paid, and how many may be begun a minute
HUNTS_OPEN, HUNT_SECONDS, HUNT_EVERY_SECONDS, HUNTS_PER_MINUTE = 3, 600, 3, 30
#: ... and how many ordinary blows' worth the quickest hand deals a second. What is sent sooner than that is only told to come again later, so a guess
#: that is too low costs nobody anything
HUNT_BLOWS_A_SECOND = 4
#: a foe nobody can beat this long before its hunt is over is none
HUNT_SPARE_SECONDS = 60
#: a drink in a 3D scene (`play.loop`): how a page names one, and how long the player's file remembers it: far longer than a page sends one again (loop.js)
DRINK_ID, DRINK_SECONDS = re.compile(r"[A-Za-z0-9-]{8,64}"), 3600
LOOPS_PER_MINUTE = 40                   # ... and how many of its requests one player has a minute, all kinds together
#: what a character has learned who was made before anybody asked, or while `play.loop` was off: all there is to learn, in a word every scene knows, and that they
#: were here before, in one a page may greet them by
LESSONS = ["lessons", "before"]
LEARNED_MOST, LEARNED_RE = 24, re.compile(r"[a-z0-9][a-z0-9_-]{0,23}")
REPLAYS_PER_MINUTE = 30
TRAVELS_PER_MINUTE = 10                 # one player's travels a minute, whatever the rate limits say
CANCEL_OUTAGE_SECONDS = 30.0            # least wait for a cancellation to be evidence of an outage
CONSENT_CHANGES_PER_MINUTE = 20         # one player's consent answers a minute (each writes players.json), always on
NAME_FAILURES_PER_HOUR = 20             # failed character creations (invalid_name, name_taken) an hour, per player
NOTES_LOGGED = 20                       # lines of what an open of the world did (or the pack warns of), logged at most
MAX_RECHECK_FAILURES = 4                # rechecks Discord could not answer in a row before the player signs in again
RECHECKS_AT_ONCE = 4                    # players Discord is asked about at once, by the periodic work
RECHECK_GRACE_SECONDS = 10              # how long past its time a recheck may be, the longest one question takes (RFC-0004
RECHECK_WAIT_SECONDS = 3.0              # §2.3); after that a request waits this long for it, and is told to come again
REVOKED_SESSIONS_KEPT = 50              # one player's sessions that ended with their membership, kept at most
SUGGESTIONS_MAX, SUGGESTION_CHARS = 5, 40      # (five: the four moves of a fight, and a drink of what heals)
FIGHT_TURNS_AT_ONCE = 8                  # ... and of all players together, under way: each writes the world, one after another
FIGHT_TURNS_PER_MINUTE = 60             # one player's turns of a fight: most cost no model call, but each is written to the disk
FIGHT_TEXT_SECONDS = 15.0               # how long one waits for its writer: past it the engine tells it
OPENING_INTRO_CHARS, OPENING_QUESTS = 600, 5
QUEUE_IDS = MAX_ZONE_QUEUE + 1          # the last id of a queued turn's events (`_queued_event`)
STARTED_ID = QUEUE_IDS + 1
UNKNOWN_ID = STARTED_ID + 1             # `commit_unknown`: the world could not tell whether the turn was committed
END_ID = UNKNOWN_ID + 1                 # `voided`, or the first narration segment
CORRECTED_ID = END_ID + 1               # `corrected`: a turn recorded voided that the world had committed
FAIR_AFTER_SECONDS = 20.0                # a turn that waited this long goes before every later one, wherever it is (`_schedule`)
USUAL_TURNS = 50                        # the last committed turns whose time says how long one takes (`_starts`)
USUAL_LEAST = 5                         # ... and how many there have to be before a wait is told
END_RETRY_SECONDS = 1.0                 # how often a turn's end that could not be written is written again
REOPEN_RETRY_SECONDS = 5                # how often a world that could not be opened again is tried again
MAX_ERASURE_LINE = 64 * 1024            # far more than one record
UNFINISHED_RETRY_SECONDS = 5            # how often what is begun of a player and could not be finished is tried again
SAVE_WAIT_AT_CLOSE = 120.0              # how long a stop waits for a save under way (the world is never closed under one)
COMMIT_UNKNOWN = ("commit_unknown", "提交狀態未知：伺服器正在重新讀取世界存檔，確認後會更新這個回合。")
CORRECTED = ("corrected", "這個回合先前顯示為作廢，伺服器確認世界已經寫入，現在改為已提交。")
#: a committed turn a step of which nobody could confirm (`play.check_flags`): it can be done again, and which it was is not said
UNCONFIRMED = ("step_unconfirmed", "這一步還沒算數，請再做一次。")
WORLD_REOPENING = "世界正在重新開啟，請稍後再試。"
TERMINAL = ("committed", "voided")
#: what a request may say that an earlier server refused as unknown (`/session`'s `accepts`): the `zone` of a new turn, and
#: the `version` of a consent answer, the `from_zone` of a move; a client sends any only to a server that lists it. With
#: `play.scenes_file`, STAGING too: where the characters of the page's 3D scene stand
ACCEPTS = ("turn_zone", "consent_version", "travel_from")
STAGING = "turn_staging"
LOGIN_ERRORS = ("denied", "state_invalid", "not_member", "unavailable")
REFUSED_AT_COMMIT = "（伺服器：回合已取消、逾時或伺服器正在停止，本回合不提交）"
RECORD_FAILED_AT_COMMIT = "（伺服器：回合紀錄無法寫入，本回合不提交）"
RECORD_TOO_LARGE_AT_COMMIT = "（伺服器：回合紀錄太大，本回合不提交）"
#: more than the numbers of a record not known at its commit check can add to it (a time, a count)
RECORD_SLACK_BYTES = 128
VOID_MESSAGES = {
    "cancelled": "回合已取消。",
    "queue_timeout": "排隊太久，回合已作廢，請重新送出。",
    "turn_timeout": "回合處理逾時，已作廢，請重新送出。",
    "revalidation_failed": "世界狀態在這個回合進行中改變了，回合已作廢，請重新送出。",
    "rule_violation": "這個回合不符合世界規則，已作廢，請換一個行動。",
    "model_unavailable": "模型服務暫時無法使用，回合已作廢，請稍後再送。",
    "provider_busy": "現在人多，這句沒有送出去，請再送一次。",
    "server_restarted": "伺服器重新啟動，進行中的回合已作廢，請重新送出。",
    "internal": "伺服器內部錯誤，回合已作廢，請重新送出。",
}
#: codes of voided turns an earlier version wrote -> what a client is told
OLD_VOID_CODES = {"other_player": "rule_violation"}
#: `provider_busy` of a turn that had its plan and a narration, and waited to have it written again: it was sent (`details.unfinished`)
UNFINISHED_MESSAGE = "現在人多，這句沒有寫完，請再送一次。"
# A retry stays in the first column until a narration arrives. Both refund paths share turns_per_day.
#                            No narration       Narration received
TURN_REFUNDS = {
    "provider_busy":       ("daily",            "hourly"),
    "turn_timeout":        ("hourly",           "hourly"),
    "model_unavailable":   ("hourly",           "hourly"),
    "queue_timeout":       ("hourly",           "hourly"),
    "revalidation_failed": ("hourly",           "hourly"),
    "rule_violation":      ("hourly",           "hourly"),
    "server_restarted":    ("daily",            "daily"),
    "internal":            ("hourly",           "hourly"),
    "queued_cancel":       ("daily",            "daily"),
    "cancelled":           ("charge",           "charge"),
    "engine_told":         ("hourly",           "hourly"),
    "free":                ("free",             "free"),
    "committed":           ("charge",           "charge"),
}
#: a client_turn_id: a UUID as it is written (RFC 9562), hex digits of either case
UUID_RE = re.compile(r"[0-9A-Fa-f]{8}(?:-[0-9A-Fa-f]{4}){3}-[0-9A-Fa-f]{12}")
#: one entry of a turn file's `withheld`: a commit mark, `<zone id>/<SHA-256>`, or a SHA-256 alone (from before)
WITHHELD_RE = re.compile(r"[0-9a-f]{16,64}|[^\x00]+/[0-9a-f]{64}")
#: a day as an operator names it (`give_weather`)
DAY_RE = re.compile(r"\A(?:today|\+?[0-9]{1,9})\Z")
LOCALE_RE = re.compile(r"\A[A-Za-z]{1,8}(-[A-Za-z0-9]{1,8}){0,4}\Z")
#: the text of a public world-flag event (RFC-0003 §2.3: it names no player)
WORLD_FLAG_EVENT = r"\A一位玩家在 (?P<zone>{zones}) 使世界旗標 (?P<flag>[A-Za-z0-9_-]+) 成立\Z"
SUPPORT_FAILED = ("support_unavailable", "客服暫時沒有回應，請再送一次。")
OPENING_SUGGESTIONS = ("四處看看", "找附近的人說說話")


class PlayError(Exception):
    """An answer of the play API's error format (RFC-0004 §2.9)."""

    def __init__(self, status: int, code: str, message: str, *, details: dict | None = None,
                 retry_after: int | None = None, headers: dict | None = None):
        super().__init__(code)
        self.status, self.code, self.message = status, code, message
        self.details, self.retry_after, self.headers = details, retry_after, headers or {}


def busy(reason: str, message: str, retry_after: int = 5) -> PlayError:
    """`503 server_busy` with why (RFC-0004 §2.9), where the player has a use for it: `last_turn` (a call of their own turn
    before runs on), `full` (no room for anybody) or `maintenance` (the server stops, or opens its world again)."""
    return PlayError(503, "server_busy", message, details={"reason": reason}, retry_after=retry_after)


class NotStarted(PlayError):
    """An operator's command refused before anything of it was done: the answer begins with `not started:`
    (`play_admin._why`), whatever the code, so whoever reads it never takes it for one done by halves."""


class SupportUnavailable(RuntimeError):
    """The support service did not answer; `answered`: what it runs on did (a model whose answers were of no use), so the
    message was no outage's."""

    def __init__(self, *args, answered: bool = False):
        super().__init__(*args)
        self.answered = answered


class Support:
    """What support (客服) is to the play API: given who asks (`identity`: player_id, display_name, character name
    when there is one, the locale the client reported) and what that player may see (`context`), the reply, as text
    segments. Raising fails the message (`failed`). What it answers is cut to a length, as a whole and before any of it is
    sent (`PlayService._reply`); it is not looked through for other players' names, for nothing it is given holds one. `theseed_server.play_support.ModelSupport` is the
    built-in one (RFC-0004 §2.11)."""

    def answer(self, identity: dict, text: str, context: "SupportContext"):
        raise NotImplementedError


@dataclass(frozen=True)
class SupportContext:
    """What support may read for one player (RFC-0004 §2.11): that player's own state and turns, the world's public
    summary and announcements (events without who caused them), and that player's own earlier support conversation
    (`conversation`: their messages and the replies, oldest first, within the support retention). Never another
    player's layer, never a world layer event that is not public."""

    me: dict | None
    world: dict
    announcements: tuple
    turns: tuple
    conversation: tuple = field(default=())
    #: asked right before a request goes out, for it may have waited: (`identity`, this) as things stand by then, None when the
    #: message is over (its player's data was deleted, say) and nothing of it may be sent. None: a context nobody keeps up
    fresh: Callable[[], "tuple[dict, SupportContext] | None"] | None = field(default=None, compare=False, repr=False)


class _NotYet(Exception):
    """A call that had its slot did not go out, for the provider said to wait meanwhile: it waits again (`ModelCalls.begins`)."""


class DecisionHealth:
    """How the turns' decision calls went lately, for whoever runs the server: how many in a row brought no answer, and since when. Numbers
    alone. A call that was never sent for want of room, or whose turn was cancelled, says nothing of the service. `told` is given one line
    when it begins to fail (FAILING in a row), and one when it answers again."""

    FAILING = 5

    def __init__(self, told=None):
        self.told, self.lock = told or (lambda line: None), threading.Lock()
        self.failed, self.last_answer = 0, None

    def went(self, well: bool) -> None:
        with self.lock:
            before, self.failed = self.failed, 0 if well else self.failed + 1
            if well:
                self.last_answer = time.monotonic()
        if well and before >= self.FAILING:
            self.told(f"the decision service answers again, after {before} calls without an answer")
        elif not well and before + 1 == self.FAILING:
            self.told(f"the decision service gave no answer {self.FAILING} times in a row: with play.check_flags no flag is established until it does")

    def says(self) -> dict:
        with self.lock:
            since = None if self.last_answer is None else int(time.monotonic() - self.last_answer)
            return {"failing": self.failed >= self.FAILING, "failed_in_a_row": self.failed, "seconds_since_answer": since}


class ProviderHeld(NoRoom):
    """The provider said to wait, and this call is one a turn can do without."""


class _Call:
    """One model call of a turn, from the slot it took to its return."""

    __slots__ = ("player", "cancelled", "given_up", "asked", "kept_for")

    def __init__(self, player: str, cancelled: threading.Event):
        self.player, self.cancelled, self.given_up = player, cancelled, False
        self.asked: float | None = None           # when it was counted as a text asked for (`Pace.asked`)
        self.kept_for: str | None = None          # the turn whose kept text it is (`ModelCalls.keep`)

    @property
    def left(self) -> bool:
        """Whether its turn waits for it no more. From when the turn was cancelled, not from when its thread sees that: a
        player who sends again in between has left it all the same."""
        return self.given_up or self.cancelled.is_set()


class ModelCalls:
    """The turns' model calls that run upstream now, server-wide: at most `limit` at once, whatever the rate limits
    say. A call a turn gave up on (a cancellation, its deadline) runs on in its thread until the model answers or its
    transport times out, and holds its slot all that while: it is left behind (`left_by`). A player who left one can send
    one more turn, as long as that keeps `reserve` slots for the turns that run (`room_for_another`), and none with two
    left: so one player never holds more than two, a cancel loop included."""

    def __init__(self, limit: int, reserve: int = 0, per_minute: int = 0, waiting=None, refusal=None):
        self.limit, self.reserve = limit, reserve
        self.pace = Pace(per_minute)              # what the provider takes a minute, and until when it takes nothing (under `cond`)
        self.waiting = waiting or (lambda: None)  # told, no lock held, when a turn begins or ends to wait for that
        self.refusal = refusal or (lambda *told: None)       # ... and of the first refusal of each wait: (kind, seconds, texts a minute)
        self.cond = threading.Condition()
        self.running: set[_Call] = set()
        self.answered = 0                         # responses, including support when it uses this text model
        self.kept: dict[str, int] = {}            # turn id -> the texts kept for it and not asked for yet
        self.blocked = 0                          # calls of turns that run and wait for the pace
        self.turns_wait = False                   # whether turns wait to begin (the service says so)
        #: since when the pace lets no turn begin, until when as things stand, and how long that was in all before (`shut_for`)
        self._shut_from: float | None = None
        self._opens_at = 0.0
        self._shut = 0.0

    @property
    def live(self) -> int:
        with self.cond:
            return len(self.running)

    def full(self) -> bool:
        return self.live >= self.limit

    def left_by(self, player: str | None = None) -> int:
        """How many calls the ended turns of this player (None: of everybody) left running."""
        with self.cond:
            return sum(call.left for call in self.running if player in (None, call.player))

    def room_for_another(self, player: str, sent: int) -> bool:
        """Whether this player can send a turn, for all the calls they left. `sent`: the turns under way that were taken
        although their player had left one: each may leave another."""
        mine = self.left_by(player)
        return mine == 0 or (mine == 1 and self.left_by() + sent + 1 <= self.limit - self.reserve)

    @contextlib.contextmanager
    def _changing(self):
        """Around every change of the pace or of what is kept: from when, and until when, no turn can begin is known by the moment it
        changed, whoever changed it, and not by when somebody looks."""
        with self.cond:
            now = time.monotonic()
            self._opened(now)
            try:
                yield now
            finally:
                now = time.monotonic()
                self._opens_at = self._turn_opens(now)
                if self._opens_at <= now:
                    self._opened(now)
                elif self._shut_from is None:
                    self._shut_from = now

    def _opened(self, now: float) -> None:
        """(holding `cond`) End what is over by `now` of the time no turn could begin."""
        if self._shut_from is not None and self._opens_at <= now:
            self._shut += max(0.0, max(self._opens_at, self._shut_from) - self._shut_from)
            self._shut_from = None

    def _turn_opens(self, now: float) -> float:
        return self.pace.opens(now, spare=sum(self.kept.values()) + TURN_TEXTS - 1)

    def shut_for(self) -> float:
        """For how long, in all, the pace has let no turn begin."""
        with self.cond:
            now = time.monotonic()
            self._opened(now)
            return self._shut + (0.0 if self._shut_from is None else now - self._shut_from)

    def keep(self, turn_id: str) -> bool:
        """Keep the texts a turn needs (TURN_TEXTS) for it, beside those kept for others; False when there is no room for them now."""
        with self._changing() as now:
            if self._turn_opens(now) > now:
                return False
            self.kept[turn_id] = TURN_TEXTS
            return True

    def release(self, turn_id: str) -> None:
        """The turn asks for no more."""
        with self._changing():
            if self.kept.pop(turn_id, None):
                self.cond.notify_all()

    def turn_opens(self) -> float:
        """When a turn could begin as things stand (time.monotonic; inf: when others are done)."""
        with self.cond:
            return self._turn_opens(time.monotonic())

    def _behind_turns(self) -> int:
        """(holding `cond`) The room whatever no turn needs has to leave: what is kept, what turns that run wait for, and a whole turn's while
        one waits to begin."""
        return sum(self.kept.values()) + self.blocked + (TURN_TEXTS if self.turns_wait else 0)

    def _never_went(self, call: _Call) -> None:
        """(holding `cond`, in `_changing`) The provider took nothing of this call: its count, and what was kept for it, are as before."""
        if call.asked is not None:
            self.pace.not_asked(call.asked)
            call.asked = None
        if call.kept_for in self.kept:
            self.kept[call.kept_for] += 1
        call.kept_for = None

    def ahead(self) -> tuple[Pace, dict[str, int]]:
        """The pace and what is kept, for whoever reckons with them (copies)."""
        with self.cond:
            return copy.deepcopy(self.pace), dict(self.kept)

    def take(self, player: str, cancelled: threading.Event, deadline: float, *, kind: str = "embedding", waits: bool = False,
             keeps: bool = False, box: dict | None = None) -> _Call | None:
        """A slot for one call, waited for until the turn is cancelled or out of time (None then), or cannot come in its time: the
        provider takes nothing before. Every call waits its pace (`play_pace`), by the kind of service it goes to. One a turn needs (`waits`) is waited for, and
        what is kept for the turn is there for its plan and its narration alone (`keeps`); the turn's `box` says so meanwhile (`held`), and that this was why when it does not come (`busy`);
        one it can do without is not made when it would have to wait, nor when only what is kept for others is left (`ProviderHeld`)."""
        box = {} if box is None else box
        turn_id, busy = box.get("turn"), False
        room = waits and kind == "text"           # (`blocked`: who waits for the room of a text; support leaves it to them)
        try:
            while not cancelled.is_set() and time.monotonic() < deadline:
                with self._changing() as now:
                    own = keeps and self.kept.get(turn_id, 0) > 0
                    opens = self.pace.opens_beside(now, kind, waits) if kind != "text" else self.pace.opens(
                        now, spare=0 if own else sum(self.kept.values()) if waits else self._behind_turns())
                    least = opens if kind != "text" else self.pace.opens(now)      # (what is kept for others may yet be let go)
                    if opens <= now and len(self.running) < self.limit:
                        call = _Call(player, cancelled)
                        self.running.add(call)
                        if kind == "text":
                            call.asked = now
                            self.pace.asked(now)
                        if own:
                            call.kept_for = turn_id
                            self.kept[turn_id] -= 1
                        self.blocked -= busy and room
                        busy = False
                        box.pop("busy", None)
                        return call
                    if room and busy != (opens > now):
                        self.blocked += 1 if opens > now else -1
                    busy = opens > now
                if busy and not waits:
                    raise ProviderHeld("the provider takes no more now")
                if least >= deadline:
                    return None
                if opens > now + 1 and not box.get("held"):
                    box["held"] = True
                    self.waiting()
                with self.cond:
                    self.cond.wait(0.05)
            return None
        finally:
            if busy and waits:
                if room:
                    with self.cond:
                        self.blocked -= 1
                if not cancelled.is_set():
                    box["busy"] = True
            if box.pop("held", None):
                self.waiting()

    def begins(self, call: _Call, deadline: float, kind: str, waits: bool = True) -> bool:
        """(right before a call goes out, in its own thread) False when nobody waits for it any more, or the provider said to wait since it
        had its slot: it is not made, and its slot, its count and what was kept for it are as if it had never been taken."""
        with self._changing() as now:
            if not call.left and now < deadline and not self._held(now, kind, waits):
                return True
            self._never_went(call)
            self.running.discard(call)
            self.cond.notify_all()
            return False

    def _held(self, now: float, kind: str, waits: bool = True) -> bool:
        return now < self.pace.opens_beside(now, kind, waits)

    def refused(self, seconds: float | None, *, kind: str, call: _Call | None = None) -> None:
        """The provider answered `call` that it takes no more for so long: nobody asks until then. Told as the answer comes, in the call's
        own thread, whether or not anybody still waits for the call. What was kept for it is kept again: the turn asks once more for the
        same, and its next text is not to be spent on that."""
        with self._changing() as now:
            first = self.pace.refused(now, seconds, kind)
            told = self.pace.held[kind] - now, self.pace.allowed(now)
            if call is not None:
                self._never_went(call)
        if first:
            self.refusal(kind, *told)

    def ask(self, fn, kind: str, call: _Call | None = None, heard=None):
        """What `fn` gives, one request or more of a service of this `kind`: every refusal for being too many is told to the pace as it
        comes, one an adapter makes a result of too, and then to `heard`, for whoever has to know that there was one."""
        def told(seconds):
            self.refused(seconds, kind=kind, call=call)
            if heard is not None:
                heard(seconds)
        with told_of_refusals(told), telling_refusals():
            return fn()

    def ask_apart(self, prepare, stop: threading.Event, seconds: float):
        """A text no turn asks for (support's), at the same pace, without a slot, behind the turns (`_behind_turns`). It waits for its place, and
        once more after a refusal, `seconds` in all (TimeoutError then, or when `stop` is set). `prepare()` gives the request to make:
        called only once it may go out, so that it says what is so by then, and what it raises (there is nothing to ask any more) goes on,
        nothing asked or counted."""
        deadline = time.monotonic() + seconds
        while True:
            call = None
            with self._changing() as now:
                if self.pace.opens(now, spare=self._behind_turns()) <= now:
                    call = _Call("", stop)
                    call.asked = now
                    self.pace.asked(now)
            if call is not None:
                goes = False
                try:
                    request = prepare()
                    with self.cond:
                        goes = not self._held(time.monotonic(), "text")
                finally:
                    if not goes:
                        with self._changing():
                            self._never_went(call)
                if goes:
                    try:
                        return self.ask(request, "text", call)
                    except urllib.error.HTTPError as refusal:
                        if not too_many(refusal):
                            raise
                        continue
            if now >= deadline or stop.wait(0.1):
                raise TimeoutError("the provider takes no more now")

    def give_up(self, call: _Call) -> None:
        """The turn stopped waiting for this call: until it returns, its player left it."""
        with self.cond:
            call.given_up = True

    def leave(self, call: _Call, answered: bool = False) -> None:
        """The call returned (or never started): its slot is free."""
        with self.cond:
            if call in self.running:
                self.running.remove(call)
                self.answered += answered
                self.cond.notify_all()


def _never_answered(failure: BaseException) -> bool:
    """Whether a call failed in a way that cannot have cost anything: it did not get there, or a status came back and nothing else. One whose answer was
    cut short, or that nobody heard of again, may have been answered and paid for."""
    if isinstance(failure, TransportFailure):
        return failure.category.startswith("URLError")
    return isinstance(failure, (urllib.error.URLError, ConnectionRefusedError))


class _DeadlineModel:
    """A model of a turn whose calls end by the turn's deadline or its cancellation (TimeoutError: the engine takes it
    as a transport failure and discards the turn; memory recall falls back to its first lane): the call is given up so
    the zone's queue goes on. The call itself runs on in a thread of its own until its transport's own timeout; what
    it answers then is dropped. Every call takes a slot of `calls` (`ModelCalls`, server-wide) first and holds it until
    it returns, given up or not, and one given up is its player's (`ModelCalls.left_by`) until then: the threads and upstream
    calls a turn makes, text, decision and embedding alike, are bounded whatever the turns do."""

    def __init__(self, inner, deadline: float, cancelled: threading.Event, box: dict | None = None,
                 calls: ModelCalls | None = None, player: str = "", health: DecisionHealth | None = None):
        self.inner, self.until, self.cancelled = inner, deadline, cancelled
        self.box = box if box is not None else {}
        self.calls, self.player, self.health = calls, player, health

    @property
    def deadline(self) -> float:
        """When its calls end: a turn that turned out to be a fight waits for its writer no longer than any fight (`box["fight_until"]`: `PlayService._may_ask`)."""
        return min(self.until, self.box.get("fight_until", self.until))

    @deadline.setter
    def deadline(self, at: float) -> None:
        self.until = at

    def for_session(self, session_id: str):
        return type(self)(bind_session(self.inner, session_id), self.until, self.cancelled, self.box, self.calls,
                          self.player, self.health)

    waits = False                                 # whether the turn needs it: a recall goes on without
    spare = False                                 # whether there is something else for it already (`DeadlineText.for_spare`)
    keeps = False                                 # whether it is what texts are kept for (`ModelCalls.keep`): the first plan, the first narration
    kind = "text"                                 # the service it asks, as the pace tells them apart (`play_pace.KINDS`)

    def _bounded(self, fn, name: str = "", heard=None):
        """What `fn` gives. A call the turn needs that the provider refuses for being too many (`theseed.llm.too_many`), or that it said to
        wait with before it went out, is made again when all turns' pace lets it, within the turn's time."""
        while True:
            try:
                return self._once(fn, name, heard)
            except _NotYet:
                if not self.waits:
                    raise ProviderHeld("the provider takes no more now") from None
            except urllib.error.HTTPError as refusal:
                if self.calls is not None and self.spare and too_many(refusal):
                    raise ProviderHeld("the provider takes no more now") from None
                if self.calls is None or not self.waits or not too_many(refusal):
                    raise

    def _once(self, fn, name: str, heard):
        box: dict = {}
        done = threading.Event()
        slot = None

        def call():
            try:
                if slot is None:
                    box["value"] = fn()
                elif self.calls.begins(slot, self.deadline, self.kind, self.waits):
                    box["value"] = self.calls.ask(fn, self.kind, slot, heard)
                elif self.cancelled.is_set() or time.monotonic() >= self.deadline:
                    raise TimeoutError("the turn was cancelled or ran out of time")
                else:
                    raise _NotYet
                self.box.setdefault("went", set()).add(name)
            except BaseException as failure:          # noqa: BLE001 - handed to the caller as it is
                box["error"] = failure
                if not isinstance(failure, _NotYet) and not too_many(failure):
                    self.box.setdefault("went", set()).add(name)
            finally:
                if slot is not None:
                    self.calls.leave(slot, "value" in box)
                done.set()
        if self.cancelled.is_set() or time.monotonic() >= self.deadline:
            raise TimeoutError("the turn was cancelled or ran out of time")
        if self.calls is not None:
            slot = self.calls.take(self.player, self.cancelled, self.deadline, kind=self.kind, waits=self.waits, keeps=self.keeps,
                                   box=self.box)
            if slot is None:
                raise TimeoutError("the turn was cancelled or ran out of time waiting for a model call")
        try:
            threading.Thread(target=call, name="seed-play-model", daemon=True).start()
        except BaseException:
            if slot is not None:
                self.calls.give_up(slot)          # (it never goes out: as if it had not been taken)
                self.calls.begins(slot, self.deadline, self.kind)
            raise
        while not done.wait(0.02):
            if self.cancelled.is_set() or time.monotonic() >= self.deadline:
                if slot is not None:
                    self.calls.give_up(slot)
                self.box["left"] = True           # it is under way, and will be paid for (`PlayService._costs_nothing`)
                raise TimeoutError("the turn was cancelled or ran out of time")
        if "error" in box:
            if not isinstance(box["error"], _NotYet) and not _never_answered(box["error"]):      # (one that waits its turn at the pace did not go out)
                self.box["spent"] = True          # (as `left`)
            raise box["error"]
        return box["value"]


class DeadlineText(_DeadlineModel):
    """The turn's text model, bounded (`_DeadlineModel`). The turn's suggestions are the choices its result offers
    (`TurnResult.choices`: judged by the turn's own gate)."""

    @property
    def waits(self) -> bool:
        """The engine can tell a fight itself, even one recognised only after queuing."""
        return not self.spare and "fight_until" not in self.box

    @property
    def keeps(self) -> bool:
        """Not a plan made again, which would take what is kept for the narration; nor what a day's end asks for."""
        return "fight_until" not in self.box and self.box.get("asks") in ("turn_plan", "turn") and self.box["first"]

    def for_spare(self):
        """For a plan there is one for already (`theseed.llm.spared`): sent when there is room at once behind all that turns wait for, else,
        and when the provider refuses it for being too many, left out (`ProviderHeld`)."""
        model = type(self)(self.inner, self.deadline, self.cancelled, self.box, self.calls, self.player, self.health)
        model.spare = True
        return model

    def capabilities(self):
        caps = getattr(self.inner, "capabilities", None)
        if caps is None:
            from theseed.llm import FakeText
            return FakeText([]).capabilities()
        return caps()

    def chat_json(self, messages, schema, name, temperature=None):
        self.box["first"], self.box["asks"] = name not in self.box.get("went", ()), name
        try:
            answer = self._bounded(lambda: self.inner.chat_json(messages, schema, name, temperature), name)
            if name == "turn":
                answer = unwrap(answer)
        except (MalformedResponse, UnusableResponse) as failure:
            if name == "turn" and failure.candidate is not None:
                self.box["narrated"] = True
            raise
        if name == "turn" and isinstance(answer, dict):
            self.box["narrated"] = True
        return answer


class _PassThrough(_DeadlineModel):
    """What the inner model says of itself (`capabilities`, ...) as it says it: one without `capabilities` stays one
    without, as the memory store judges a model by it."""

    def __getattr__(self, name):
        if name in ("inner", "until", "deadline", "cancelled", "box", "calls", "player", "health"):
            raise AttributeError(name)
        return getattr(self.inner, name)


def _for_check(model, seconds: float):
    """Limit this check's transport too: after giving up the wait, the narration still needs its slot."""
    if seconds <= 0:
        raise TimeoutError
    if isinstance(model, Counted):
        return type(model)(_for_check(model.inner, seconds), model.tally)
    if isinstance(model, TextBackedDecision):
        check = copy.copy(model)
        check.text = _for_check(model.text, seconds)
        return check
    if isinstance(model, EndpointAdapter) and model.endpoint.timeout > seconds:
        check = copy.copy(model)
        check.endpoint = copy.copy(model.endpoint)
        check.endpoint.timeout = seconds
        return check
    return model


class DeadlineDecision(_PassThrough):
    """Memory recall's Decision (a model of its own, or the text model through `via: text`), bounded like the turn's
    text model: its call takes a slot of the server-wide ceiling and ends by the turn's time (recall then keeps its
    first lane's ranking). One made `via: text` goes to the text model's service, at its pace.

    A recall does without it. What is to say whether a flag is established does not (`for_need`): that call waits while the provider takes
    nothing, and is made again when it is refused, but for no more than half of the time the turn has left, so that one that is never
    answered costs the flag and not the turn."""

    def for_need(self):
        now = time.monotonic()
        model = type(self)(self.inner, now + max(0.0, self.deadline - now) / 2, self.cancelled, self.box, self.calls, self.player, self.health)
        model.waits = True
        return model

    @property
    def kind(self) -> str:
        return "text" if getattr(self.inner, "via_text", False) is True else "decision"

    def evaluate(self, state, questions):
        sent = threading.Event()                  # (one that never went out for want of room says nothing of the service)
        while True:
            refused: list = []                    # (an adapter makes a result of a refusal, and raises nothing: it is heard of here)

            def asked():
                refused.clear()
                sent.set()
                model = _for_check(self.inner, self.deadline - time.monotonic()) if self.waits else self.inner
                return model.evaluate(state, questions)
            try:
                result = self._bounded(asked, heard=refused.append)
            except BaseException as failure:
                if sent.is_set() and not self.cancelled.is_set():
                    self._went(False)
                raise
            answered = isinstance(result, dict) and result.get("status") == "selected"
            if refused and not answered and self.waits and self.calls is not None:
                continue                          # (it took nothing: its place is waited for as any other's, `ModelCalls.take`)
            if answered or not refused:           # (a refusal is of the pace, not of the service: who does without says nothing of it)
                self._went(answered)
            return result

    def _went(self, well: bool) -> None:
        if self.health is not None:
            self.health.went(well)


class DeadlineEmbedding(_PassThrough):
    """Memory recall's Embedding, bounded like the turn's text model (recall falls back to its keyword lane when the
    call is refused or given up)."""

    kind = "embedding"

    def embed(self, texts):
        return self._bounded(lambda: self.inner.embed(texts))


def _with_deadline(models, deadline: float, cancelled: threading.Event, box: dict, calls: ModelCalls | None = None,
                   player: str = "", health: DecisionHealth | None = None):
    """The turn's models, each that calls upstream for the turn (text; decision and embedding, which memory recall
    asks) bounded by the turn's time and the server-wide ceiling. Speech and transcription are never called by a
    turn."""
    if isinstance(models, ModelSet):
        return ModelSet(text=DeadlineText(models.text, deadline, cancelled, box, calls, player),
                        decision=DeadlineDecision(models.decision, deadline, cancelled, box, calls, player, health),
                        embedding=DeadlineEmbedding(models.embedding, deadline, cancelled, box, calls, player),
                        speech=models.speech, transcription=models.transcription)
    if models is None:
        return None
    return DeadlineText(models, deadline, cancelled, box, calls, player)


def segments(text: str) -> list[str]:
    """The narration cut into segments of at most SEGMENT_CHARS characters, at line ends where it can: joined in order
    they are the text, character for character."""
    out, current = [], ""
    for line in text.splitlines(keepends=True):
        if current and len(current) + len(line) > SEGMENT_CHARS:
            out.append(current)
            current = ""
        start = 0
        while len(line) - start > SEGMENT_CHARS:
            out.append(line[start:start + SEGMENT_CHARS])
            start += SEGMENT_CHARS
        current += line[start:]
    if current:
        out.append(current)
    return out


def _write_whole(fd: int, data: bytes) -> None:
    """Every byte of `data`; OSError when they do not all go (a disk nearly full takes a part and says so by the count)."""
    while data:
        written = os.write(fd, data)
        if written <= 0:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        data = data[written:]


def clean_suggestions(values) -> list[str]:
    """What a narrator offered as the player's next actions (`TurnResult.choices`), as the API gives them: text alone,
    one line of at most SUGGESTION_CHARS characters with no control character, at most SUGGESTIONS_MAX, no repeats.
    Anything else is left out; nothing left is []."""
    out: list[str] = []
    if isinstance(values, tuple):
        values = list(values)
    if not isinstance(values, list):
        return out
    for value in values:
        if not isinstance(value, str):
            continue
        text = plain_text(value, max_chars=SUGGESTION_CHARS, newlines=False)
        if text is None or text in out:
            continue
        out.append(text)
        if len(out) == SUGGESTIONS_MAX:
            break
    return out


def plain_address(value: str):
    """The address `value` writes, None when it is none: the one way an address is read, wherever two are compared. An IPv4
    peer of a socket that takes IPv6 too is written `::ffff:a.b.c.d`, and is that IPv4 address."""
    try:
        ip = ipaddress.ip_address(value.strip())
    except ValueError:
        return None
    return getattr(ip, "ipv4_mapped", None) or ip


def rate_key(address: str) -> str:
    """The key an address's failures count under: an IPv6 address by its /64 (one host holds a whole /64), any other
    address as it is."""
    ip = plain_address(address)
    if ip is None:
        return address
    return str(ipaddress.ip_network(f"{ip}/64", strict=False)) if ip.version == 6 else str(ip)


def _hash(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8", "surrogateescape")).hexdigest()


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


def _declared_flags(zone) -> frozenset:
    """The flags a quest of `zone` may name (RFC-0002 §2.3): the ids its quests declare, and `<owner zone>/<flag>` for each
    flag the pack shares."""
    return frozenset({flag for quest in zone.quests for flag in quest.flags}
                     | {f"{owner}/{flag}" for flag, owner in shared_flags_of(zone).items()})


def _reads(held: frozenset, declared: frozenset, hidden, during) -> Reader:
    """Somebody for whom the flags `held` hold, to whom the NPCs called `hidden` do not appear yet."""
    return Reader(frozenset(hidden), frozenset(), held.__contains__, declared, during)


def _nothing_left(quest, held: frozenset) -> bool:
    """Whether somebody for whom the flags `held` hold has done all there is of a quest: each of its flags holds, or one that
    shuts it out does (`excludes_flags`, said by either of the two), and one of them holds."""
    done = held.intersection(quest.flags)
    if not done:
        return False
    against = {flag: quest.rules.get(flag, {}).get("excludes_flags", ()) for flag in quest.flags}
    shut = {ref for flag in done for ref in against[flag]}
    return all(flag in done or flag in shut or not held.isdisjoint(against[flag]) for flag in quest.flags)


def _number(value) -> bool:
    try:
        return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)
    except OverflowError:                         # a whole number no float holds
        return False


def _moment(value) -> bool:
    """Whether a value is a time a record may hold: seconds since the epoch, that a date can be written of."""
    return _number(value) and 0 <= value < 253402300800      # (the year 10000)


def _text_or_none(value) -> bool:
    return value is None or isinstance(value, str) and _encodes(value)


def _encodes(text: str) -> bool:
    try:
        text.encode("utf-8")
    except UnicodeEncodeError:                    # half of a surrogate pair: no answer could hold it
        return False
    return True


def _storable(value: dict) -> bool:
    """Whether a record can be written again and told as it is, whatever lies in it: no half of a surrogate pair, no
    number that is none."""
    try:
        encode(value)
    except (ValueError, RecursionError):          # (UnicodeEncodeError is a ValueError)
        return False
    return True


def _state_ok(value) -> bool:
    """A committed turn's `state`, as every version wrote it (`PlayService._state_from`, RFC-0004 §2.4), or None."""
    def texts(held, keys) -> bool:
        return isinstance(held, dict) and all(isinstance(held.get(k), str) for k in keys)
    return value is None or isinstance(value, dict) and _whole(value.get("state_version"), 0) \
        and texts(value.get("location"), ("zone", "label")) \
        and isinstance(value.get("quests"), list) and all(texts(q, ("title",)) for q in value["quests"]) \
        and isinstance(value.get("flags"), list) and all(texts(f, ("id", "zone")) for f in value["flags"])


def _message_ids(data) -> set[str]:
    """The ids of the messages in what a support file holds, whatever else of it is damaged: the list that holds them too
    (one message alone in its place, or lists within lists)."""
    found, look = set(), [data.get("messages")] if isinstance(data, dict) else []
    while look:
        held = look.pop()
        if isinstance(held, dict) and isinstance(held.get("id"), str):
            found.add(held["id"])
        elif isinstance(held, (list, dict)):
            look.extend(held.values() if isinstance(held, dict) else held)
    return found


def _quota_ok(value) -> bool:
    """A record's `quota` (`_take_quota`): what a turn or a message counted, or None."""
    return value is None or isinstance(value, dict) and _number(value.get("minute")) and isinstance(value.get("day"), str)


def _note_ok(value) -> bool:
    """A record's `commit_note` (`PlayService._commit_check`), or None."""
    return value is None or isinstance(value, dict) and set(value) == {"engine_told", "planner_added"} \
        and isinstance(value["engine_told"], bool) and _whole(value["planner_added"], 0)


def _trade_ok(value) -> bool:
    """A record's `trade`: what changed hands in a turn, in the engine's words (`TurnResult.trade`), or None."""
    return value is None or isinstance(value, dict) and set(value) - {"left"} == {"gave", "got"} and all(isinstance(v, str) and _encodes(v) for v in value.values())


def _dealt(rec: dict) -> dict:
    """What an answer says of what changed hands in a committed turn (`trade`), or that nothing did in one that was about dealing
    (`no_trade`: true), and of what was made up for the player's quests (`made_up`); {} for any other."""
    return {**({"trade": rec["trade"]} if rec.get("trade") else {"no_trade": True} if rec.get("no_trade") else {}),
            **({"made_up": rec["made_up"]} if rec.get("made_up") else {})}


def _error_ok(value) -> bool:
    return value is None or isinstance(value, dict) and _text_or_none(value.get("code")) \
        and _text_or_none(value.get("message")) and _text_or_none(value.get("request_id"))


def _whole(value, least: int) -> bool:
    return isinstance(value, int) and not isinstance(value, bool) and value >= least


#: What is done to a player in several steps, each a write of another file, and is to be done whole wherever it stops
#: (RFC-0004 §2.5): a character made, a deletion, a reset. Their record in players.json says which was begun and when
#: (`unfinished`) from before the first step until the write of the last (`PlayService._begin_work`, `_end_work`).
UNFINISHED = ("create", "delete", "reset")


def _unfinished_ok(value) -> bool:
    """A player record's `unfinished`: absent (nothing is), or what was begun -> its `id`, when (`at`), and, once it was stopped,
    the `step` and the `error` that did."""
    return value is None or isinstance(value, dict) and all(
        kind in UNFINISHED and isinstance(work, dict) and isinstance(work.get("id"), str) and _moment(work.get("at"))
        and _text_or_none(work.get("step")) and _text_or_none(work.get("error")) for kind, work in value.items())


def unfinished_of(players, removing=()) -> list[dict]:
    """What the records of players.json say was begun and is not done, as an operator is told it (`seed-server play admin
    unfinished`), and the players the world alone says are being taken out of it (`removing`). StoreError when they are no
    such records."""
    if not isinstance(players, dict) or not all(isinstance(rec, dict) and _unfinished_ok(rec.get("unfinished")) for rec in players.values()):
        raise StoreError(f"<data>/{PLAY_DIR}/players.json is not the play API's record")
    out = [{"player_id": pid, "kind": kind, "operation": work["id"], "begun": rfc3339(work["at"]), "step": work.get("step"), "error": work.get("error")}
           for pid, rec in sorted(players.items()) for kind, work in sorted((rec.get("unfinished") or {}).items())]
    return out + [_pending("reset", pid) for pid in sorted(set(removing) - {one["player_id"] for one in out})]

def _pending(kind, pid=None) -> dict:
    return {"player_id": pid, "kind": kind, "operation": None, "begun": None, "step": None, "error": None}

def _world_recovery(files: Files) -> list[dict]:
    out = []
    if patiently(lambda: files.there("world/memory/.return")) is not None:
        out.append(_pending("world/memory/.return"))
    if files.root.listdir("world/pack-change"):
        out.append(_pending("world/pack-change"))
    return out

def _open_quota(files: Files) -> set[tuple[str, str, str]]:
    """Charges a start would judge. A paid outcome can leave its id here until the next write (Daily.settle);
    only a missing record or one that gave the charge back still needs a refund."""
    return {(pid, kind, ident) for ident, (pid, kind, _) in Daily(files, "UTC").open.items()}

def _pending_support(box: dict) -> bool:
    return any(m["status"] == "pending" for m in box["messages"])

def unfinished_on_disk(files: Files, *, report_recovery: bool = False) -> list[dict]:
    """What still needs the current server, with none running. As at a start, world.json decides whether a void
    needs correcting. A save that cannot be read is never taken for a clean one."""
    from .play_admin import INBOX, TAKEN, Inbox
    where = f"<data>/{PLAY_DIR}"
    for marker in (RESTORE, CONFLICTS, "world/import.json"):
        try:
            if patiently(lambda: files.there(marker)) is not None:
                raise StoreError(f"{where}/{marker} is still there: recovery is unfinished")
        except OSError as failure:
            raise StoreError(f"{where}/{marker} could not be checked ({_word_of(failure)})") from None
    try:
        recovery = _world_recovery(files)
        if recovery and not report_recovery:
            raise StoreError(f"{where}/{recovery[0]['kind']}: recovery is unfinished")
        world = files.there("world/world.json") is not None
        if files.there("players.json") is None and not world:
            raise StoreError(f"{where} holds no players record and no world: it is not the data of a server that had the play API")
        removing, ids, commits = set(), {}, {}
        if files.there("world") is not None:
            save = SharedSave.open(files.root.path / "world", create=False)
            try:
                players = save.player_files()
                if world:
                    commits = save.read_world()["commits"]
                elif players:                     # (whose files these are, and as of when, nobody can say)
                    raise StoreError(f"{where}/world is not whole: its players are there, and world.json is not")
                for pid, place in players:
                    state = save.read_player(pid, where=place)
                    ids[pid] = state["commit"]
                    if state.get("removing"):
                        removing.add(pid)
            finally:
                save.close()
    except SaveError as failure:                  # (it names a file by its place, never the player)
        raise StoreError(f"{where}/world: {failure}") from None
    except OSError as failure:
        raise StoreError(f"{where}/world could not be read ({_word_of(failure)})") from None
    if ids and files.there("players.json") is None:
        raise StoreError(f"{where}/players.json is not there, though the world has players")
    records = files.read("players.json", {"players": {}}).get("players")
    out = unfinished_of(records, removing) + recovery
    for pid, mark in ids.items():
        if pid not in records:
            out.append(_pending("orphan", pid))
        elif pid not in removing and mark is None and records[pid].get("character") is None and not records[pid].get("unfinished"):
            out.append(_pending("never made", pid))
        if pid not in removing and mark != commits.get(pid):
            out.append(_pending("world/players", pid))    # the open must roll back the player layer
    if commits.keys() - ids.keys():
        raise StoreError(f"{where}/world has a committed turn without a player file")
    inbox = Inbox(files.root)
    for folder in (INBOX, TAKEN):               # only offline: the live check itself is in taken/
        if inbox._names(folder):
            out.append(_pending(folder))
    charges = _open_quota(files)
    for pid in sorted(files.names("turns")):
        try:
            turns = files.read_there(f"turns/{pid}.json", limit=PLAYER_FILE_BYTES).get("turns")
        except StoreError:
            raise StoreError(f"{where}/turns contains an unreadable record") from None
        if not isinstance(turns, list) or not all(isinstance(t, dict) and t.get("status") in ("queued", "running", *TERMINAL) for t in turns):
            raise StoreError(f"{where}/turns is not the play API's record")
        if any(t.get("commit_unknown") for t in turns):
            raise PlayError(503, "not_known", "回合提交狀態未定，請先用新版重新開啟世界。")
        if any(t["status"] not in TERMINAL or t["status"] == "voided" and pid in commits and t.get("commit_mark") == commits[pid]
               for t in turns):
            out.append(_pending("turns", pid))
        for turn in turns:
            if turn.get("quota") is not None and isinstance(turn.get("id"), str):
                charges.discard((pid, "turns", turn["id"]))
    try:
        for pid in sorted(files.names("support")):
            box = files.read_there(f"support/{pid}.json", limit=PLAYER_FILE_BYTES)
            if not _messages_ok(box, pid):
                raise StoreError("invalid support record")
            if _pending_support(box):
                out.append(_pending("support", pid))
            for message in box["messages"]:
                if message.get("quota") is not None:
                    charges.discard((pid, "support", message["id"]))
    except (OSError, StoreError):
        raise StoreError(f"{where}/support contains an unreadable record") from None
    if charges:
        out.append(_pending("quota"))
    return out


#: how every line of `play.erasure_log` begins (`PlayService._note_erasure`)
ERASURE_BEGINS = b'{"player_id": "'


def _erasure(line: bytes) -> tuple[str, str, float, str | None]:
    """(player id, kind, time, operation) of a whole line of `play.erasure_log`; ValueError for anything else."""
    try:
        entry = json.loads(line.decode("utf-8"))
        pid, kind, at, operation = entry["player_id"], entry["kind"], parse_rfc3339(entry["at"]), entry.get("operation")
    except (KeyError, TypeError, AttributeError, RecursionError):
        raise ValueError("no record") from None
    if not isinstance(pid, str) or kind not in ("delete", "reset", "withdraw") or not _text_or_none(operation):
        raise ValueError("no record")
    return pid, kind, at, operation


def _end_of_erasures(held: bytes) -> tuple[bytes, str]:
    """(what stands after the last line feed of `play.erasure_log`, what it is): nothing (`""`), a `whole` record that lacks its line
    feed alone, one this server's write was stopped in the middle of (`cut`), or something it never wrote (`else`)."""
    end = held[held.rfind(b"\n") + 1:]
    if not end:
        return end, ""
    with contextlib.suppress(ValueError):
        _erasure(end)
        return end, "whole"
    if end.startswith(ERASURE_BEGINS) or ERASURE_BEGINS.startswith(end):
        with contextlib.suppress(ValueError):     # (JSON, and none of ours: nobody was stopped in it)
            json.loads(end.decode("utf-8"))
            return end, "else"
        return end, "cut"
    return end, "else"


def _word_of(failure: BaseException) -> str:
    """What went wrong, for a log and an operator: its type and the system's word for it, never the text it came with, which may
    hold a path, and a path a player."""
    name = type(failure).__name__
    return f"{name} ({os.strerror(failure.errno)})" if isinstance(failure, OSError) and isinstance(failure.errno, int) else name


#: what one committed turn adds to the planner's history at most (an action and its plan)
PLANNER_TURN = 2


def _planner_count(rec: dict) -> int:
    """What a committed turn added to the planner's history, as a retention sweep counts it: what the world said
    (`TurnResult.planner_added`), or, not known (a turn recovered by its commit mark: None), the most a turn adds."""
    added = rec.get("planner_added", 0)
    return added if _whole(added, 0) else PLANNER_TURN


def _consent_ok(value) -> bool:
    """A player record's `consent` (RFC-0004 §2.18): None (never answered; an older record has no key) or the last
    answer, `{"collect": bool, "version": n, "at": seconds}`."""
    return value is None or isinstance(value, dict) and set(value) == {"collect", "version", "at"} \
        and isinstance(value["collect"], bool) and _whole(value["version"], 1) and _number(value["at"])


def _turns_ok(data: dict, pid: str, zones) -> bool:
    """Whether a turn file is the shape `_read_turns` keeps: a whole `seq`, and records of this player each with an
    id, a known status, a whole seq, a time, a zone of the pack and the action's text."""
    records = data.get("turns")
    if not _whole(data.get("seq"), 0) or not isinstance(records, list) or data.get("player_id", pid) != pid:
        return False
    return all(isinstance(r, dict) and isinstance(r.get("id"), str) and _encodes(r["id"]) and r.get("player_id") == pid
               and r.get("status") in ("queued", "running", *TERMINAL) and _whole(r.get("seq"), 0)
               and _moment(r.get("created_at")) and isinstance(r.get("zone"), str) and r["zone"] in zones
               and isinstance(r.get("action"), str) and _encodes(r["action"])
               and all(r.get(k) is None or _moment(r[k]) for k in ("started_at", "finished_at"))
               and all(_text_or_none(r.get(k)) for k in ("client_turn_id", "client_turn_id_sent", "action_hash", "narration",
                                                        "commit_mark", "request_id", "void_reason"))
               and (r.get("suggestions") is None or isinstance(r["suggestions"], list)
                    and all(isinstance(s, str) and _encodes(s) for s in r["suggestions"]))
               and all(_state_ok(r.get(k)) for k in ("state", "commit_state"))
               and _quota_ok(r.get("quota")) and _error_ok(r.get("error")) and _note_ok(r.get("commit_note")) and _trade_ok(r.get("trade")) and r.get("no_trade") in (None, True)
               and _text_or_none(r.get("made_up"))
               for r in records) and _digests_ok(data.get("withheld", [])) and _earlier_ok(data.get("earlier", [])) \
        and play_sent.is_one(data.get("sent", {})) \
        and _storable(data)


def _earlier_ok(value) -> bool:
    """A turn file's `earlier` (absent: none): of each committed turn whose record went for room, the zone, the time and
    what it added to the planner's history, and nothing else."""
    return isinstance(value, list) and all(
        isinstance(e, dict) and set(e) == {"zone", "created_at", "planner_added"} and isinstance(e["zone"], str)
        and _moment(e["created_at"]) and _whole(e["planner_added"], 0) for e in value)


def _digests_ok(value) -> bool:
    """A turn file's `withheld` (absent: none): replies in the player's dialogue no model is given, as `SharedWorld.act`
    takes them (a commit mark, or a SHA-256, of one zone or, from before, of any)."""
    return isinstance(value, list) and all(isinstance(d, str) and WITHHELD_RE.fullmatch(d) for d in value)


def _messages_ok(data: dict, pid: str) -> bool:
    """Whether a support file is the shape `_load_messages` keeps, and this player's: a whole `seq`, and messages each with
    an id, a number, the client's id, the text and its hash, a known status and a time. One of an earlier version does not
    say whose it is (`_nobodys_conversations`)."""
    messages = data.get("messages")
    if not _whole(data.get("seq"), 0) or not isinstance(messages, list) or data.get("player_id", pid) != pid:
        return False
    return all(isinstance(m, dict) and all(isinstance(m.get(k), str) and _encodes(m[k])
                                           for k in ("id", "client_message_id", "text", "text_hash"))
               and _whole(m.get("n"), 0) and m.get("status") in ("pending", "answered", "failed")
               and _moment(m.get("created_at")) and (m.get("finished_at") is None or _moment(m["finished_at"]))
               and _text_or_none(m.get("reply")) and _text_or_none(m.get("request_id")) and _quota_ok(m.get("quota"))
               and _error_ok(m.get("error")) for m in messages) and _storable(data)


@contextlib.contextmanager
def _as_it_was(*places):
    """(holding the lock) A block that changes what some mappings hold (each place: the mapping and a key of it) and writes it:
    when it raises, each holds again what it held, or nothing. So what the memory says is what the disk does. A value is put
    in the place of another, never changed itself."""
    before = [(held, key, key in held, held.get(key)) for held, key in places]
    try:
        yield
    except BaseException:
        for held, key, there, value in before:
            if there:
                held[key] = value
            else:
                held.pop(key, None)
        raise


class Turn:
    """One turn: its record (what is kept: `rec`) and what only a running process has (timers, the cancellation)."""

    def __init__(self, rec: dict):
        self.rec = rec
        self.cancelled = threading.Event()
        self.cancel_requested = False
        self.timed_out = False
        self.committing = False
        self.overdue = False
        self.entered = False                    # the turn's thread reached the world (its time runs from then)
        self.was_running = False
        self.deadline = math.inf
        self.check_by = math.inf
        self.model_by = math.inf                # when its model calls are given up, a little before `check_by`
        #: "model" or "engine" for a turn that goes past the queue, by who tells it (`SharedWorld.fight_turn`); None for any other
        self.aside: str | None = None
        self.asks = False                       # a turn that waited as another, and asks for the text of a fight (`_may_ask`)
        self.timers: list[threading.Timer] = []
        self.alone = False                      # it began as the turn that handles the end of a day in its zone (`_schedule`)
        self.told: tuple[dict, int] | None = None       # what its stream said last of its wait, and the id of that event (`_queued_event`)
        self.promised: float | None = None      # when it was said to begin (time.monotonic): never put off (`_wait`)
        self.armed = 0                          # which arming of its time the turn timer in `timers` is (`_arm`)
        self.order = 0
        self.queued = time.monotonic()          # since when it waits (`_schedule`)
        self.box: dict = {"turn": rec.get("id")}      # what its model calls tell of it (`ModelCalls.take`: held, busy)
        self.stopped = 0.0                      # how long the pace had stopped the queue when it was sent (`ModelCalls.shut_for`)
        #: the turn's final record, decided and not written yet: nobody is told of it before it is (`_end`)
        self.ending: dict | None = None
        self.refund: dict | None = None         # the quota its end gives back, once written
        self.answers = 0                        # the model calls answered, anyone's, when its play began (`ModelCalls`)
        self.began: float | None = None         # when its play began (time.monotonic), None before
        self.void_stamp: float | None = None    # what its void took of the player's hourly cap (`PlayService.voids`)
        self.usage = Tally()                    # its model calls (`play_usage`)
        self.staged: dict[str, str] = {}        # where the characters stood when it was sent, in the operator's words (`play_scenes`)
        self.spare = False                      # taken although a call its player left still ran (`ModelCalls.room_for_another`)

    @property
    def id(self) -> str:
        return self.rec["id"]

    @property
    def player(self) -> str:
        return self.rec["player_id"]

    @property
    def status(self) -> str:
        """The status its record holds, which is what anyone is told."""
        return self.rec["status"]

    @property
    def ended(self) -> bool:
        """Whether how the turn ended is decided: told already (its status is final), or still to be written."""
        return self.ending is not None or self.status in TERMINAL


@dataclass
class _Zone:
    """One zone as `PlayService._starts` reckons with it: the turns that wait there, how many are inside, how many may be, whether
    the next has it to itself (the end of a day), and how many of those inside keep everybody else out."""

    waiting: list[Turn]
    inside: int
    most: int
    owed: bool
    shut: int = 0

    @property
    def room(self) -> bool:
        return not self.shut and self.inside < (1 if self.owed else self.most)


class PlayService:
    """Everything `/play/v1/*` does, over the settings, the data directory (a SaveRoot), Discord (`play_discord.Discord`),
    the text models (a ModelSet, a text model, or None: every turn is then voided `model_unavailable`) and support (a
    `Support`, or None: `503 support_unavailable`). `now` is the wall clock (seconds since the epoch: what records keep);
    `background` runs `tick()` every second on a thread of its own (the world clock, membership rechecks, retention,
    operator commands).

    LOCK ORDER: the world's locks (`SharedWorld`: a player's, a zone's, the world lock), then the service lock
    (`self.lock`), never the other way round. The world calls `_commit_check` holding its lock, and that takes the
    service lock; so nothing here calls into the world while holding the service lock: no `committed_mark`,
    `committed_layer`, `settle_player`, `act`, `enter`, `add_player`, `remove_player`, `trim_history` or `close` under
    `self.lock`.
    Under the service lock read replaced player/world references only. The roster leaf lock protects snapshot
    references and preview lookup, never the preview computation or a wait for another reader.
    `names_lock` comes before all of them (the world never takes it); `erasure_lock` (the erasure log and the generation:
    their writes, whole) comes after all of them; `ModelCalls.cond` is a leaf (nothing is taken while holding it)."""

    def __init__(self, settings: Settings, data, *, discord: Discord, models=None, support: Support | None = None,
                 scenes: dict[str, tuple[Scene, ...]] | None = None, now=time.time, background: bool = True, log=None):
        self.settings, self.cfg = settings, settings.play
        self.discord, self.models, self.support = discord, models, support
        self.scenes = scenes or {}
        self.now = now
        self.log = log or (lambda line: None)
        self.lock = threading.Condition(threading.RLock())
        self._copies_lock = threading.RLock()  # before self.lock: identifying and deleting quarantined copies
        self.erasure_lock = threading.RLock()       # one write of the erasure log or the generation at a time
        self.consenting: set[str] = set()           # players whose withdrawal is being noted, outside the lock
        #: player -> the foes they have begun to fight in the scene, by id (`hunt`); in memory alone: a restart ends them all
        self.hunts: dict[str, dict[str, dict]] = {}
        self.hunt_paid: dict[str, float] = {}       # ... and when each was last given something for one
        self.data = data
        self.key = load_key(data)
        self.root = data.sub(PLAY_DIR, create=True)
        self._server_lock = None
        self.outside: Outside | None = None         # the erasure log's directory, held open (`_need_the_erasure_log`)
        self.closing = False
        self._closed = False
        self._shut = False                          # the last write was made: no end of a turn is decided any more
        self._end_timer: threading.Timer | None = None      # the next try at the ends not written yet (`unwritten`)
        self.world: SharedWorld | None = None
        try:
            from .play_admin import hold_server_lock
            self._server_lock = hold_server_lock(self.root)
            self.files = Files(self.root)
            self._need_no_restore_under_way()
            self._need_the_bags_back()
            self._judge_generation()
            #: when the backup this start is to restore from began, or None: nothing to restore, or it was done already
            self.after_restore: float | None = self._restore_wanted()
            self._redoing: float | None = None          # when what is done again now was done (`_after_restore`)
            self._reset_since: frozenset[str] = frozenset()     # the players whose reset the log has since that backup
            pack_warnings: list[str] = []
            self.zones, pack_lock = zones_of_pack(settings.root, pack_warnings)
            self.zone_order = sorted(self.zones)
            self._log_pack_warnings(pack_warnings)
            self.closed_zones = frozenset(self.cfg.travel.closed_zones)
            #: zones any player may travel to at once (`play.travel.open_zones`), however far they have come
            self.direct_zones = frozenset(self.cfg.travel.open_zones)
            for name, zones, why in (("closed_zones", self.closed_zones - set(self.zones), "the world pack does not have"),
                                     ("open_zones", self.direct_zones - set(self.zones), "the world pack does not have"),
                                     ("open_zones", self.direct_zones & self.closed_zones, "play.travel.closed_zones closes")):
                if zones:
                    raise StoreError(f"play.travel.{name} names {len(zones)} zone(s) {why}: "
                                     + ", ".join(safe_line(z)[:80] for z in sorted(zones)[:5]))
            if self.cfg.presence.enabled and (unknown := {z for _, scene in self.cfg.presence.scenes for z in scene.zones} - set(self.zones)):
                raise StoreError(f"play.presence.scenes names {len(unknown)} zone(s) the world pack does not have: "
                                 + ", ".join(safe_line(z)[:80] for z in sorted(unknown)[:5]))
            not_closed = [z for z in self.zone_order if z not in self.closed_zones]
            if not not_closed:
                raise StoreError("play.travel.closed_zones closes every zone of the world pack")
            self.start_zone = not_closed[0]
            self._log_direct_flags()
            self._log_scenes()
            self.npc_tiers = self._npc_tiers()
            self.reserved = self._reserved_names()
            self._zone_name = {zid: zone.name for zid, zone in self.zones.items()}
            self._zone_names = frozenset(self._zone_name.values())
            #: whether a turn changes what must not change twice for one that is sent again though its record is gone: what somebody
            #: has, and how a fight stands.
            #: (In any other world no `sent` is kept, and the files are what they were, but of who has a bag from before: `_sent_with`.)
            self.keeps_sent = any(zone.items is not None or zone.foes for zone in self.zones.values())
            #: zone -> the zones one step away: those its README says are, and those that say it of this one
            self._near = {zid: {*near_of(zone), *(z for z, other in self.zones.items() if zid in near_of(other))}
                          for zid, zone in self.zones.items()}
            #: the zones that have an NPC card with a condition (`_hidden_names`)
            self._conditional = [zid for zid, zone in self.zones.items() if any(npc.waits_for for npc in zone.npcs)]
            #: what is said of each world flag before any event has come (`_flag_titles_of`), and, where a quest is there only during one, by the
            #: world layer it was looked up for last (`_titles`)
            self._flag_titles = self._flag_titles_of(lambda zid, refs: False)
            self._titles_kept = (None, self._flag_titles)
            #: every sentence with a title in it that may be said by some titles, and those titles (`_sayable`)
            self._sayable_kept: tuple = (None, frozenset())
            self._titles_vary = any(quest.during for zone in self.zones.values() for quest in zone.quests)
            self._intros = {zid: opening_text(zone.readme_body or "", OPENING_INTRO_CHARS) for zid, zone in self.zones.items()}
            alternation = "|".join(re.escape(n) for n in sorted(set(self._zone_name.values()), key=len, reverse=True))
            self._flag_event = re.compile(WORLD_FLAG_EVENT.format(zones=alternation))
            self.pack_lock = pack_lock
            # every record is read before the world is made or opened: one that refuses the start has changed nothing
            self.players: dict[str, dict] = self._read_players()   # a record of the wrong shape: no start
            state, announcements = self._read_service_records()   # so are these (one line, never a traceback)
            #: whom players do not want to see (`play_presence`)
            self.blocks = Blocks(self.files, erased=self._erased_since, now=self.now, load=self.cfg.presence.enabled)
            # Even with limits off, settle earlier charges before their records disappear.
            try:
                self.daily = Daily(self.files, self.cfg.rate_limits.daily_reset_timezone)
            except StoreError:
                if self.cfg.rate_limits.enabled:
                    raise
                self.daily = None
                self.log("the daily counts could not be read while rate limits are off")
            self.players_unsaved = False                # the last write of players.json failed, or it is behind what a start read
            self._steps: dict[str, str] = {}            # player -> the step the taking out of their character is at
            self._said_cut = False                      # that the erasure log ended in a line that was cut
            self.sessions_unsaved = False               # a write failed, or a start dropped sessions that ended
            self.sessions: dict[str, dict] = self._read_sessions()
            self.sessions_written = 0.0                 # when the use of a session was last written (or tried)
            self.sessions_used = False                  # one was used since they were written last
            self.turns: dict[str, list[Turn]] = {}      # player -> turns by seq
            self.turn_seq: dict[str, int] = {}
            self.turn_index: dict[str, Turn] = {}
            self.unreadable: list[tuple[str, str]] = []     # damaged player records (and where) to set aside, once
            self.unchecked_players = 0                  # the start is sure; of them, turn records not checked
            unfinished, messages = self._read_turns(), self._read_messages()
            self._judge_quota(messages)
            self._need_the_world_of_these_turns()
            # RFC-0003 §2.7 step 4, RFC-0004 §2.5: the turn records are judged by the world while it is still in memory
            # (`verify`), the rollback check included, and the damaged ones set aside (the first change of all: when one
            # cannot be, nothing else was changed); only when they pass does the open write back what it rolled back
            # (player files, older event texts) and trim the NPC memory, and the start write its own records
            if self.after_restore is not None:               # before the open: it may finish a reset the backup was in,
                self._reset_since = frozenset(pid for _, pid, kind, _ in self._erasures_since(
                    parse_rfc3339(rfc3339(self.after_restore))) if kind == "reset")
                self._mark_restore(self.after_restore)       # which brings <data>'s generation up to the newest
            judged: list[dict] = []

            def verify(world):
                judged.append(self._judge_turns(world, unfinished))
                self._hand_over_gates(world, judged[0]["recover"] + judged[0]["correct"])
                self._set_unreadable_aside(world)
                self._unmatched = {mid: pid for pid, box in messages.items() for mid in _message_ids(box)}
                self._identify_copies()
            self.world = self._open_world(pack_lock, verify=verify)
            self._begin(judged[0], messages, state, announcements, background)
        except BaseException:
            with self.lock:
                self.closing = self._closed = self._shut = True
                if self._end_timer is not None:
                    self._end_timer.cancel()
                self.lock.notify_all()
                reopening = getattr(self, "_reopen_thread", None)
            if reopening is not None:             # what the start did last may have asked for it: no world is left open
                reopening.join(SAVE_WAIT_AT_CLOSE)
            if self.world is not None:
                self.world.close()
            if self.outside is not None:
                self.outside.close()
            self.root.close()
            self._release_server_lock()
            raise

    def _begin(self, judged: dict, messages: dict, state: dict, announcements: dict, background: bool) -> None:
        """The rest of the start, once nothing that was read refuses it: the service's state, the judged turns written,
        the commands left by an operator, and the periodic work."""
        self.names_lock = threading.Lock()
        self.world_down: str | None = None          # why the world must be opened again, while it is
        self._reopen_thread = None
        self._reopen_after = 0.0
        self.busy: set[str] = set()
        self.deleting: set[str] = set()             # players whose data a deletion is removing: no new turn or message
        self.trimming: set[str] = set()             # players whose layer a retention sweep is writing
        self._unfinished_after = 0.0                # when what could not be finished of a player is tried again, and what was
        self._unfinished_said: dict[tuple[str, str], tuple] = {}      # said of it last, by player and kind (`_stopped`)
        self.expiring = False                       # a retention sweep is removing old backups of the NPC memory
        # records
        self.by_discord, self.discord_twice = self._discord_ids()
        self._drop_gates()
        self.paused = state.get("paused") is True
        self.pending: dict[str, dict] = {}          # OAuth state -> verifier, cookie hash, expiry, address (memory)
        self.messages: dict[str, dict] = {}         # player -> {"seq": n, "messages": [...]}
        self.message_index: dict[str, tuple[str, dict]] = {}
        self.support_running = 0
        self.support_late: set[str] = set()       # messages past their time whose support has not come back
        self.usage = UsageLog(self.root, self.cfg.rate_limits.daily_reset_timezone, self.cfg.usage_retention_days,
                              self.log)
        self.usual: deque[float] = deque(maxlen=USUAL_TURNS)      # how long the last committed turns took to play (`_starts`)
        self._changes, self._reckoned = 0, None                   # how often the queues changed; what `_starts` reckoned, at which of it
        # the turns' model calls running upstream
        self.decisions = DecisionHealth(self.log)
        self.calls = ModelCalls(self.cfg.max_model_calls, self.cfg.max_running_turns, self.cfg.model_calls_per_minute,
                                self._told_to_wait, self._refused_by_the_provider)
        self.announcements = announcements
        self.announcements_unsaved = False          # the last write of them failed
        # the queues
        self.queues: dict[str, list[Turn]] = {zid: [] for zid in self.zones}
        self.fight_minute = Window(FIGHT_TURNS_PER_MINUTE, 60)        # by player; and the texts writers were asked for, of everybody's fights
        self.fight_texts = Window(self.cfg.fight_texts_per_minute, 60)
        self.running: set[Turn] = set()
        #: the turn being saved and the world layer from before it, None when none is (`_committed_world`)
        self.before_save: tuple | None = None
        self.saving: set[Turn] = set()              # turns whose save ran past their time: out of the pool
        self.unwritten: set[Turn] = set()           # turns whose end could not be written yet (`_end`)
        self.order = 0
        self.streams: dict[str, int] = {}
        self.streams_total = 0
        # limits
        limits = self.cfg.rate_limits
        self.limits_on = limits.enabled
        self.silent_at = 0                       # answers at the last turn that heard nothing
        self.replays, self.message_replays = (Window(REPLAYS_PER_MINUTE, 60) for _ in range(2))
        self.turn_minute = Window(limits.turns_per_minute, 60)
        self.support_minute = Window(limits.support_per_minute, 60)
        self.reads = Window(limits.reads_per_minute, 60)
        self.characters = Window(limits.characters_per_hour, 3600)
        self.auth_failures = Window(limits.auth_failures_per_minute, 60)
        self.callbacks = Window(CALLBACKS_PER_ADDRESS, 60)
        self.callbacks_all = Window(CALLBACKS_PER_MINUTE, 60)
        self.travels = Window(TRAVELS_PER_MINUTE, 60)
        self.hunt_minute = Window(HUNTS_PER_MINUTE, 60)
        self.loop_minute = Window(LOOPS_PER_MINUTE, 60)
        self.consent_changes = Window(CONSENT_CHANGES_PER_MINUTE, 60)
        #: RFC-0004 §2.5, §2.4, §2.11: always on, whatever the rate limits say (in memory: a restart empties them)
        self.voids, self.support_failures = (Window(self.cfg.voided_turns_per_hour, 3600) for _ in range(2))
        self.refunds, self.support_refunds = (Window(self.cfg.refunds_per_hour, 3600) for _ in range(2))
        #: the ends of messages decided and not written yet, by the message's id (`_end_message`)
        self.message_ends: dict[str, tuple[str, dict, dict, dict | None]] = {}
        self.support_answers = 0                    # answers support gave, anybody's (as `ModelCalls.answered`), and what
        self.support_began: dict[str, int] = {}     # it was when each message now pending was taken up
        self.name_failures = Window(NAME_FAILURES_PER_HOUR, 3600)
        self._warned_forwarding = False
        self._warned_proxy_client = False
        self._sweep_temps()
        self._apply_turns(judged)
        self._load_messages(messages)
        self._save_quota()
        self._sync_announcements()
        self.next_clock = self.now() + self.cfg.world_clock_seconds
        self.next_retention = self.now()
        self.rechecking: set[str] = set()           # players Discord is being asked about now, and the threads that ask
        self.recheckers = 0
        self.failing: dict[str, str] = {}           # the pieces of the periodic work that failed last time (`_job`)
        self._queue_timer: threading.Timer | None = None
        self._ticker = None
        self._stop = threading.Event()
        if self.cfg.name_guard_window is not None:
            self.log("play.name_guard_window has no effect any more (what a turn says is compared with no "
                     "player's name, RFC-0003 §2.4): take it out of the configuration")
        if not self.cfg.rate_limits.enabled:
            self.log("play.rate_limits is off: every member may send one turn after another, and each of them is asked of the model "
                     "you pay for; set play.rate_limits.enabled and turns_per_day")
        if self.cfg.check_flags:
            for zid in self.zone_order:
                if flags := unjudged(World(self.zones[zid])):
                    self.log(f"play.check_flags does not look at {len(flags)} flags of zone {zid}, whose quests do not say what brings them "
                             f"about: {', '.join(flags)}")
        if self.after_restore is not None:
            self._after_restore(self.after_restore)
        elif self.cfg.erasure_log is None:
            self.log("play.erasure_log is not set: a manual rollback could not do again the deletions and resets made "
                     "after its backup (RFC-0004 §2.5)")
        self._finish_unfinished()                   # what the process that ended was in the middle of, before anybody is back
        self._log_hours_passed_over()
        self._next_generation()
        from .play_admin import Inbox
        self.inbox = Inbox(self.root)
        if self.settings.restore_only:
            return                                # not even a repeat of a completed restore takes commands
        self.inbox.run(self, waiting_apart=False)   # commands left while no server ran are carried out now
        if background:
            self._ticker = threading.Thread(target=self._tick_loop, name="seed-play-tick", daemon=True)
            self._ticker.start()

    # ------------------------------------------------------------------ start and stop

    def _need_no_restore_under_way(self) -> None:
        """(before anything else is read) While a start with --after-restore has not done all of its work
        (`_after_restore`: RESTORE is there), only one with the same time goes on: without the option the operator
        commands of the backup would be carried out and what players had deleted would be back; with a later time what
        was deleted between the two would not be done again. The times are compared as RESTORE keeps them, to the
        second. StoreError otherwise, which says the time to give; one that cannot be read says no time, and none is
        taken for it."""
        given = self.settings.after_restore
        try:
            if patiently(lambda: self.files.there(RESTORE)) is None:
                return
            since = rfc3339(parse_rfc3339(self.files.read(RESTORE, {}).get("since")))
        except (OSError, ValueError):             # (StoreError is a ValueError)
            raise StoreError(f"<data>/{PLAY_DIR}/{RESTORE} says that a start with --after-restore did not finish, and it "
                             "cannot be read, so the time that start was given is not known: make it readable, or put "
                             "the whole backup back again and start with --after-restore; nothing was changed") from None
        if given is None or rfc3339(given) != since:
            raise StoreError(f"a start with --after-restore {since} did not finish (<data>/{PLAY_DIR}/{RESTORE} is "
                             f"there): start with --after-restore {since} again until it does, and with no other time; "
                             "nothing was changed")

    def _restore_wanted(self) -> float | None:
        """The time --after-restore gave, unless <data> says that the restore from that very backup was done whole, and it is
        no older than what was written since (`_older`: the same backup was not put back again): what players did since
        is then not to be erased by the same work done once more. A start may have done it and served, and only its
        health check have failed, or the option have been left in a command."""
        given = self.settings.after_restore
        if given is None or self._older or self._at_start(f"<data>/{PLAY_DIR}/{RESTORE}",
                                                          lambda: self.files.there(RESTORE)) is not None:
            return given
        try:
            done = self.files.read(RESTORED, {})
        except StoreError:
            raise StoreError(f"<data>/{PLAY_DIR}/{RESTORED}, which says whether the restore was done already, cannot be read: "
                             "make it readable, or remove it when it is sure that nobody has played since; nothing was "
                             "changed") from None
        if done.get("since") != rfc3339(given):
            return given
        self.log(f"the restore from the backup of {rfc3339(given)} was done already: this is a start like any other (leave "
                 "--after-restore out)")
        return None

    # The generation (RFC-0004 §2.5): a number kept twice, in <data>/play/ and beside `play.erasure_log` (outside <data> and
    # its backups). It goes up in both, <data>'s first, at a start, a stop, and before anything is noted in the log.
    # So <data>'s is never the lower one but when an older <data> was put back.

    def _outside_generation(self) -> int:
        """The number beside the erasure log, 0 when there is none; StoreError when it is there and cannot be read."""
        def read() -> int:
            try:
                with os.fdopen(self.outside.open(".generation", os.O_RDONLY), "rb") as handle:
                    return self._generation_in(json.loads(handle.read(256).decode("utf-8")))
            except FileNotFoundError:
                return 0
        try:
            return patiently(read)
        except (OSError, ValueError) as failure:
            why = system_word(failure) if isinstance(failure, OSError) else "it is no number of a start"
            raise StoreError(f"the file beside play.erasure_log (its name, and .generation) cannot be read ({why}), so "
                             "whether <data> is an older backup is not known: make it readable, or, when <data> is no "
                             "backup, remove it; nothing was changed") from None

    @staticmethod
    def _generation_in(value) -> int:
        if not isinstance(value, dict) or not _whole(value.get("generation"), 0):
            raise ValueError("no generation")
        return value["generation"]

    def _need_the_bags_back(self) -> None:
        """(before anything else is read) StoreError while what players have is put by for a server that knows no bag
        (`server/keep_bags.py aside`): with everybody's bag opened anew there would be no place to give theirs back to."""
        if self._at_start(f"<data>/{PLAY_DIR}/{KEPT_BAGS}", lambda: self.files.there(KEPT_BAGS)) is not None:
            raise StoreError(f"what players have was put by for an older server and not given back (<data>/{PLAY_DIR}/{KEPT_BAGS}): "
                             "run `python3 server/keep_bags.py back DATA` before this start, or remove the file to have "
                             "everybody begin with what somebody new has; nothing was changed")

    def _judge_generation(self) -> None:
        """(before anything else is read) StoreError when <data> is older than what was written beside the erasure log, and
        this start is not told so by --after-restore: sessions that ended, commands that were done and what players had
        deleted would be back. A <data> without a number is one of before it was kept: the first start with it finds none
        outside either. One without a number outside (the log was set just now, or moved) tells nothing. One that holds no
        player, no world and no turn is no backup but a new one beside a log that was kept: it goes on from the number
        outside."""
        self.generation, self._older = 0, False
        if self.cfg.erasure_log is None:
            return
        self._need_the_erasure_log()
        self._need_it_to_be_ours()
        self._say_who_may_read_the_log()
        outside = self._outside_generation()
        try:
            self.generation = self._generation_in(self.files.read(GENERATION, {"generation": 0}))
        except ValueError:                        # (StoreError is one)
            raise StoreError(f"<data>/{PLAY_DIR}/{GENERATION} is not the play API's record") from None
        if self.generation < outside and self.settings.after_restore is None and self._holds_anything():
            raise StoreError("<data> is older than the last start that wrote beside play.erasure_log: a backup was put back. "
                             "Start with --after-restore and the time that backup began (server/README.md); nothing was "
                             "changed")
        self._older = self.generation < outside
        self.generation = max(self.generation, outside)

    def _need_the_erasure_log(self) -> None:
        """(before anything else is read) The directory of `play.erasure_log`, opened and held until the stop (`Outside`): what
        is looked at now is what is written in then. StoreError when somebody else could put another in its place, or when
        nothing could be written there: every deletion, reset and consent withdrawn would fail on its last step, and a backup
        put back would not be told. A container started without the directory's mount (SEED_ERASURE) is one: its own files are read only. A log that
        is there is opened, and a file made beside it, as the generation's write will; it is gone again after. Its name is
        its own and nothing is there yet: what another process writes there meanwhile is never opened nor removed."""
        log, probe = self.cfg.erasure_log, f".{secrets.token_hex(8)}.probe"
        said = os.environ.get("SEED_ERASURE_CHECKED", "")      # (not judged in a container whose run script looked at the host's
        checked = looked_at(log, said)                         # directory, this very one: compose.erasure.yaml)
        if not checked and said not in ("", "0"):
            self.log("SEED_ERASURE_CHECKED does not name the directory of play.erasure_log, so who else may use that one is looked at "
                     "here: it is the path, in here, of the directory that was looked at on the host (/erasure), and the log is a file "
                     "right in it")
        try:
            self.outside = Outside(log, judged=not checked)
            try:
                os.close(self.outside.open("", os.O_WRONLY | os.O_APPEND))
            except FileNotFoundError:             # none yet, or no directory: the next line tells
                pass
            made = self.outside.open(probe, os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                os.close(made)
            finally:
                self.outside.remove(probe)
        except OthersMayChange as found:
            raise StoreError(f"play.erasure_log: on the way to it, {found.path} {found.why}, and whoever may change that can put "
                             "another directory in the place of the log's. Keep the log in directories only the server's user "
                             f"(uid {os.geteuid()}) or root may change. Nothing was changed") from None
        except OSError as failure:
            why = "is not there" if isinstance(failure, FileNotFoundError) else \
                f"or the log in it cannot be written ({failure.strerror or type(failure).__name__})"
            raise StoreError(f"play.erasure_log is set, and its directory {os.path.dirname(log)} {why}: deletions, resets and "
                             "consents withdrawn could not be noted. In a container it is the directory SEED_ERASURE "
                             "mounts, given at every start (server/README.md). Nothing was changed") from None

    def _need_it_to_be_ours(self) -> None:
        """(the same) StoreError when somebody else may change the log or what is beside it, or when that cannot be told."""
        try:
            found = self._open_to_others(0o022)
        except OSError as failure:
            raise StoreError("play.erasure_log: who may change it, its directory or the number beside it cannot be told "
                             f"({failure.strerror or type(failure).__name__}): make them readable to the server. Nothing was "
                             "changed") from None
        if found:
            raise StoreError(f"play.erasure_log: its {found[0]} {found[1]}, and whoever writes there can have a restore delete what "
                             "players did. See that nobody else wrote there, make it the server's alone (chown to uid "
                             f"{os.geteuid()}, chmod 700 for the directory, 600 for the files) and start again. Nothing was changed")

    def _open_to_others(self, bits: int) -> tuple[str, str] | None:
        """What of `play.erasure_log` others can get to and have one of the permissions `bits` on, or, asked who may change it, is
        another user's (who may give themselves any), and which of the two: the directory (to change what is in it), the log or
        the number beside it. None when nobody else can: neither says anything below a directory they cannot enter, when that
        one is the server's own or root's. Each is looked at itself, in the directory that is held, and a link passed over: the
        opening refuses it as one (`Outside.open`), and what it leads to is no matter. Not asked on Windows, where access lists
        say it, nor in a container whose run script looked at the host's directory (`_need_the_erasure_log`)."""
        outside = self.outside
        if not outside.judged or outside.fd is None or outside.out_of_reach:
            return None
        for what, info in (("directory", outside.itself()), ("log", outside.look()), ("number beside it", outside.look(".generation"))):
            if info is None or stat.S_ISLNK(info.st_mode):
                continue
            mode = stat.S_IMODE(info.st_mode)
            if bits & 0o022 and info.st_uid not in (0, os.geteuid()):
                return what, f"is another user's (uid {info.st_uid})"
            if mode & bits & (0o777 if what != "directory" else 0o022):            # (that they see its names tells nothing)
                return what, f"is one others may change (mode {mode:04o})"
        return None

    def _say_who_may_read_the_log(self) -> None:
        """A log one of these versions made is nobody else's to read; one put there by hand may be."""
        with contextlib.suppress(OSError):
            found = self._open_to_others(0o044)
            if found is not None and found[0] == "log":
                self.log("others may read play.erasure_log, which says who had what deleted and when: make its directory the "
                         "server's alone (chmod 700)")

    def _holds_anything(self) -> bool:
        """(before anything else is read) Whether <data> holds a player, a world or a turn's record. StoreError when it
        cannot be told."""
        place = f"<data>/{PLAY_DIR}"
        return any(self._at_start(place, lambda rel=rel: self.files.there(rel)) is not None
                   for rel in ("players.json", "world/world.json")) or bool(self._player_files("turns"))

    def _next_generation(self) -> None:
        """(at a start and a stop) `_raise_generation`, a failure logged: a backup put back may then not be told."""
        if self.cfg.erasure_log is None:
            return
        try:
            self._raise_generation()
        except OSError as failure:
            self.log("the generation could not be written, so a backup put back without --after-restore may not be "
                     f"noticed: {type(failure).__name__}")

    def _raise_generation(self) -> None:
        """One more, in <data> first and then outside, each on the disk before the next step (a stop between the two leaves
        <data> the newer: no rollback). Raises what a write raises. Under `erasure_lock` alone: the disk may be slow, and
        nobody else's request waits for it."""
        with self.erasure_lock:
            number = self.generation + 1
            self.files.write(GENERATION, {"generation": number})
            self.generation = number
            with contextlib.suppress(FileNotFoundError):       # what a stop left, or somebody put there: it goes, and is not
                self.outside.remove(".generation.new")         # written into
            fd = self.outside.open(".generation.new", os.O_WRONLY | os.O_CREAT | os.O_EXCL)
            try:
                _write_whole(fd, encode({"generation": number}))
                os.fsync(fd)
            finally:
                os.close(fd)
            self.outside.replace(".generation.new", ".generation")

    def _erased_since(self, pid: str, at: float) -> bool:
        """Whether what was kept of a player beside their record `at` is of before a reset or a deletion of theirs, also one done
        by a server that knew nothing of it: they have no character, a newer one, or had their data deleted since."""
        rec = self.players.get(pid)
        character = rec.get("character") if rec is not None else None
        return character is None or character["created_at"] > at or (rec.get("actions_deleted_at") or 0) > at

    def _settle_blocks(self) -> bool:
        """False while the hub is writing whom players blocked (`Blocks.settle`)."""
        try:
            return self.blocks.settle()
        except Exception as failure:              # noqa: BLE001 - the stop goes on
            self.log(f"whom players blocked could not be written at the stop: {type(failure).__name__}")
            return True

    def _sweep_temps_now(self) -> None:
        """(holding the lock) `Files.sweep_temps`, whatever it raises; not while the generation is being written, whose own
        write leaves a file meanwhile: that may be a slow disk, so the service lock is let go of until it is done (the
        caller's player is held, and nothing of theirs is half written here)."""
        held = []
        try:
            for lock in (self._copies_lock, self.erasure_lock, self.blocks.lock):       # (the hub writes its record without the service lock)
                while not lock.acquire(blocking=False):
                    self.lock.wait(0.05)
                held.append(lock)
            self.files.sweep_temps()
        finally:
            for lock in held:
                lock.release()

    def _sweep_temps(self) -> None:
        """What writes that stopped left among the records goes (`Files.sweep_temps`); logged when it cannot all go: the
        next sweep tries again, as it does when the generation or whom players blocked is being written right now."""
        with self.lock:
            if not self.erasure_lock.acquire(blocking=False):
                return
            try:
                if not self.blocks.lock.acquire(blocking=False):
                    return
                try:
                    if not self._copies_lock.acquire(blocking=False):
                        return
                    try:
                        self.files.sweep_temps()
                    finally:
                        self._copies_lock.release()
                finally:
                    self.blocks.lock.release()
            except OSError as failure:
                self.log(f"files left by writes that stopped could not all be removed: {type(failure).__name__}")
            finally:
                self.erasure_lock.release()

    def _npc_tiers(self) -> dict[str, str]:
        """The memory tier given to each NPC (RFC-0004 §2.13). One that any zone has a persona of has its persona's tier
        in every zone it is in, whether `play.npc_memory_tier` is set or not, so a zone without that persona never
        disagrees, and a setting taken away never keeps a world from opening; one without any has the setting's, and is
        not named here without one (AMBIENT: the core's rule). Two personas that differ, or a VENDOR in two zones (its
        memory belongs to one), refuse the start (StoreError)."""
        default = self.cfg.npc_memory_tier
        stated: dict[str, set[str]] = {}
        for zone in self.zones.values():
            for persona in zone.personas:
                stated.setdefault(persona.npc_id, set()).add(persona.tier)
        given = {}
        for npc_id in {npc.id for zone in self.zones.values() for npc in zone.npcs}:
            tiers = stated.get(npc_id) or ({default} if default is not None else set())
            if len(tiers) == 1:                    # (two that differ are left for `add_zone` to refuse)
                given[npc_id] = min(tiers)
        policy = TierPolicy(given)
        try:
            for zid in self.zone_order:
                policy.add_zone(self.zones[zid])
            # A default can create memory directories the pack's personas never needed.
            if default in ("VENDOR", "COMPANION", "WORLD_UNIQUE") and given.keys() - stated.keys():
                names = {}
                for npc_id in sorted(given):
                    if not policy.records(npc_id):
                        continue
                    name = check_npc_id(npc_id)
                    vendor = policy.rule(npc_id).zone_scoped
                    if vendor:
                        name = check_zone_id(policy.zone_of(npc_id))
                    other = names.setdefault((vendor, name.casefold()), name)
                    if name != other:
                        raise ValueError(f"{name} and {other} may share a memory directory")
        except ValueError as failure:             # (NPC and zone ids of the pack)
            setting = f" (play.npc_memory_tier is {default})" if default is not None else ""
            raise StoreError(f"the memory tiers of the world pack's NPCs do not fit{setting}: "
                             f"{safe_line(str(failure))[:400]}") from None
        return given

    def _reserved_names(self) -> set[str]:
        names = set(BUILTIN_RESERVED_NAMES) | set(self.cfg.reserved_names)
        for zone in self.zones.values():
            for npc in zone.npcs:
                names.update(n for n in (npc.name, npc.id, *npc.aliases) if isinstance(n, str) and n)
        return {fold_name(n) for n in names}

    def _titles(self, layer) -> dict[tuple[str, str], str | None]:
        """`_flag_titles_of` by the world layer given: the title of a quest that is there only during an event may be read by everybody once
        that has come (`SharedWorld.everybody`), and before that another quest's that has the flag, or none, is said."""
        if not self._titles_vary:
            return self._flag_titles
        kept, titles = self._titles_kept
        if kept is not layer:
            titles = self._flag_titles_of(lambda zid, refs: self.world.everybody(zid, layer).during(refs))
            self._titles_kept = (layer, titles)
        return titles

    def _sayable(self, layer) -> frozenset[str]:
        """What may be said of the world's flags by the world layer given, every sentence of it: worked out once for the titles there are."""
        titles = self._titles(layer)
        of, sentences = self._sayable_kept
        if of is not titles:
            sentences = frozenset(self._said_of(self._zone_name[zid], flag, titles) for zid, flag in titles)
            self._sayable_kept = (titles, sentences)
        return sentences

    def _flag_titles_of(self, came) -> dict[tuple[str, str], str | None]:
        """(zone id, flag) -> what an announcement says of it: the rule's `description` when a pack ever gives one,
        else the title of the quest whose rules hold the flag (or that declares it); None for a flag a zone's quests
        hold with neither (an untitled quest: its zone's event never takes another zone's title), and for one whose words
        tell too soon (`Reader.quest`) to somebody for whom no flag holds: everybody reads an announcement, those who
        were never in the zone too (RFC-0004 §2.10), so nobody is known by being in the zone it tells of. `came(zone id, events or stages)`:
        whether one of them has come, for a quest that is there only during them."""
        out: dict[tuple[str, str], str | None] = {}
        hidden = self._hidden_names(None)
        for zid, zone in self.zones.items():
            declared = _declared_flags(zone)
            for quest in zone.quests:
                title = quest.meta.get("title")
                for flag in quest.flags:
                    rule = quest.rules.get(flag) if isinstance(quest.rules, dict) else None
                    text = rule.get("description") if isinstance(rule, dict) else None
                    text = text if isinstance(text, str) and text.strip() else title
                    clean = plain_text(text, max_chars=200, newlines=False) \
                        if isinstance(text, str) and text.strip() else None
                    if clean is not None and not _reads(frozenset(), declared, hidden, lambda refs, zid=zid: came(zid, refs)).quest(
                            quest, clean, ended=True):
                        clean = None
                    if clean is not None and (out.get((zid, flag)) is None or isinstance(rule, dict)):
                        out[(zid, flag)] = clean
                    else:
                        out.setdefault((zid, flag), None)
        return out

    def _hidden_names(self, state: PlayerState | None, layer=None) -> set[str]:
        """What the NPCs who do not appear yet are called, folded, as the engine judges it for the zone the player is in
        (`names_absent`), by the world layer given; `state` None: for anybody anywhere, that is for whom no flag holds and who is in
        no zone in which somebody is known."""
        if state is None:
            return names_absent((self.zones[zid].npcs, frozenset().__contains__, False) for zid in self._conditional)
        return names_absent((self.zones[zid].npcs, self._held(state, layer, zid).__contains__, zid == state.zone_id)
                            for zid in dict.fromkeys((*self._conditional, state.zone_id)))

    def _opening_of(self, zid: str, held: frozenset = frozenset(), hidden=frozenset(), layer=None) -> dict:
        """What the opening card of a zone shows a player for whom the flags `held` hold (`_held`), and to whom the NPCs
        called `hidden` do not appear yet (`_hidden_names`). A quest that one of those flags has ended is not listed, nor one that is
        there only while an event is (`Quest.during`) when that is not on by the world layer given, nor one with nothing left to
        do (`_nothing_left`). The zone's README may say which come first (`opening_quests`)."""
        zone = self.zones[zid]
        now = self._hour(zid, layer) if layer is not None and any(q.during for q in zone.quests) else None
        declared = _declared_flags(zone)
        # A zone's main story (its `type: main_story` quest) comes first: the opening hints only the first two
        # quest titles, and a main story filed after four side quests would never be among them.
        reader = _reads(held, declared, hidden, lambda refs: now is not None and now.is_during(refs))
        first = {quest_id: n for n, quest_id in enumerate(zone.readme_meta.get("opening_quests") or ())}
        quests = sorted((q for q in zone.quests if isinstance(q.meta.get("title"), str) and reader.quest(q, q.meta["title"])
                         and not _nothing_left(q, held)),
                        key=lambda q: (first.get(q.meta.get("quest_id"), len(first)), 0 if q.meta.get("type") == "main_story" else 1))
        titles = [q.meta["title"] for q in quests]
        titles = [t for t in (plain_text(t, max_chars=100, newlines=False) for t in titles) if t][:OPENING_QUESTS]
        suggestions: list[str] = []
        for title in titles[:2]:
            short = title if len(title) <= SUGGESTION_CHARS - 6 else title[:SUGGESTION_CHARS - 7] + "…"
            suggestions.append(f"打聽「{short}」的事")
        for generic in OPENING_SUGGESTIONS:
            if len(suggestions) < SUGGESTIONS_MAX:
                suggestions.append(generic)
        return {"zone_name": zone.name, "intro": self._intros[zid], "quests": titles,
                "suggestions": suggestions[:SUGGESTIONS_MAX]}

    def _log_scenes(self) -> None:
        """`play.scenes_file` gives spots to somebody the zone of that scene does not have (another name now, or another zone):
        nothing is told of them."""
        for name, scene in ((name, part) for name, parts in self.scenes.items() for part in parts):
            here = {npc.name for npc in self.zones[scene.zone].npcs} if scene.zone in self.zones else set()
            unknown = sum(called not in here for called, _ in scene.npcs.values())
            if unknown:
                self.log(f"play.scenes_file: {unknown} character(s) of {name} are not in its zone: where they stand is told to nobody")

    def _log_direct_flags(self) -> None:
        """How many world flags of the zones open to all wait for nothing: a player on their first day may establish
        them, for everybody and for good."""
        found = {zid: n for zid in sorted(self.direct_zones)
                 if (n := sum(rule.get("scope") == "world" and not rule.get("requires_flags") and not rule.get("requires_any_flags")
                              for quest in self.zones[zid].quests for rule in quest.rules.values()))}
        if found:
            self.log(f"play.travel.open_zones: {sum(found.values())} world flag(s) without requires_flags in "
                     f"{len(found)} zone(s) open to all ({', '.join(safe_line(z)[:80] for z in list(found)[:5])}): anybody "
                     "may establish them, for everybody")

    def _log_hours_passed_over(self) -> None:
        """A phase of the pack that is shorter than one move of the clock (`world_clock_minutes`): the clock may go from before it
        to after it, and nobody ever meets it. Said once at a start, for each zone."""
        lines = []
        for zone in self.zone_order:
            short = self.world.hour(zone).phases_passed_over()
            if short:
                said = ", ".join(f"{safe_line(phase.id)[:60]} ({phase.minutes} min)" for phase in short[:NOTES_LOGGED])
                lines.append(f"play.world_clock_minutes is {self.cfg.world_clock_minutes}: the clock may pass over these phases of {zone}, "
                             f"which are shorter: {said}")
        for line in lines[:NOTES_LOGGED]:
            self.log(line)
        if len(lines) > NOTES_LOGGED:
            self.log(f"{len(lines) - NOTES_LOGGED} more zone(s) with phases the clock may pass over")

    def _log_pack_warnings(self, warnings: list[str]) -> None:
        """What the load of the pack warned of (`zones_of_pack`: the prerequisite analysis passed its work budget, so a
        flag or an NPC that can never unlock may not have been found), logged at start for the pack's author: a
        warning never stops the start. One that was found is an error, and the pack is not loaded."""
        for warning in warnings[:NOTES_LOGGED]:
            self.log(f"the world pack: warning: {safe_line(warning)[:300]}")
        if len(warnings) > NOTES_LOGGED:
            self.log(f"the world pack: {len(warnings) - NOTES_LOGGED} more warning(s)")

    def _judge_quota(self, messages: dict[str, dict]) -> None:
        """(at a start, in memory: `_begin` writes it) Settle by the records what quota.json counted and could not settle
        (`Daily.open`): the one without a record, for it was never taken in, and the one whose record says that it was
        given back, are given back; the one whose record says its outcome stays counted. A turn or a message that never
        reached an end is left for its end to settle (`_apply_turns`, `_load_messages`). A record that cannot be read tells nothing, and nothing is given
        back for it."""
        if self.daily is None:
            return
        unknown = {rel for rel, _ in self.unreadable}
        said = {m["id"]: m for box in messages.values() for m in box.get("messages") or []}
        for ident, (pid, kind, day) in list(self.daily.open.items()):
            turn = self.turn_index.get(ident) if kind == "turns" else None
            rec = said.get(ident) if kind == "support" else turn.rec if turn is not None else None
            if rec is None and f"{kind}/{pid}.json" not in unknown or rec is not None and rec.get("quota") is None:
                self.daily.undo(pid, kind, day, ident, refund=turn is not None and not turn.rec.get("free"))
            elif turn.status in TERMINAL if turn is not None else rec is None or rec.get("status") != "pending":
                self.daily.settle(ident)

    def _save_quota(self) -> None:
        """(holding the lock) quota.json, when it does not say what is held in memory."""
        if self.daily is not None:
            try:
                self.daily.save()
            except Exception as failure:          # noqa: BLE001 - the next write carries it, or the next start judges anew
                self.log(f"the daily counts could not be written: {type(failure).__name__}")

    def _need_the_world_of_these_turns(self) -> None:
        """(at a start, before a world is made) StoreError when there is no world.json although a player's turn record
        holds a committed turn, with a commit mark or without one (a record of before marks were kept, which the
        rollback check passes over): that world was lost or not put back, and a new, empty one in its place would
        contradict what the API says of the turn."""
        if self._world_file_there():
            return
        for pid, turns in sorted(self.turns.items()):
            if any(t.status == "committed" for t in turns):
                raise StoreError("the shared world's world.json is not there, but a player's record holds committed turns "
                                 f"({self.turn_places[pid]}): put back the world save, the player files and <data> of "
                                 "one time together (RFC-0004 §2.5); nothing was changed")

    def _world_file_there(self) -> bool:
        try:
            return patiently(lambda: self.files.there("world/world.json")) is not None
        except OSError as failure:                # never taken for a world that was never made
            raise StoreError(f"<data>/{PLAY_DIR}/world/world.json could not be looked at ({system_word(failure)}): make "
                             "it readable and start again") from None

    def _open_world(self, pack_lock, *, create: bool = True, verify=None) -> SharedWorld:
        """The shared world below `<data>/play/world/`: made when there is none yet (only at the start: `create`),
        opened with the pack lock (a pack changed since the world was saved stops the start unless the operator gave
        --accept-pack-change), what the open did logged (`SharedWorld.notes`)."""
        directory = self.root.path / "world"
        pace = {"memory_pace": MemoryPace(self.cfg.memory_half_life_days, self.cfg.memory_consolidate_days),
                "weather_pace": WeatherPace(self.cfg.weather_minutes, self.cfg.weather_stay_percent),
                "clock_rate": self.cfg.clock_rate, "clock_step": max(1, self.cfg.world_clock_minutes), "zone_turns": self.cfg.zone_running_max}
        if not self._world_file_there():
            if not create:
                raise StoreError("the shared world's world.json is missing")
            self.root.makedirs("world/memory")
            SharedWorld.create(self.zones, directory, pack_lock=pack_lock,
                               npc_tiers=self.npc_tiers, **pace).close()
        try:
            world = SharedWorld.open(self.zones, directory, pack_lock=pack_lock,
                                     accept_pack_change=self.settings.accept_pack_change,
                                     npc_tiers=self.npc_tiers,
                                     **pace,
                                     verify=verify,
                                     finish_removal=self._forget_character)
        except PackChanged as changed:
            listed = "; ".join(safe_line(c)[:200] for c in changed.changes[:5]) \
                + ("; ..." if len(changed.changes) > 5 else "")     # the paths as they are: one printable line
            raise StoreError(f"the world pack changed since the shared world was saved ({len(changed.changes)} "
                             f"file(s): {listed}): check the changes, then start once with --accept-pack-change") \
                from None
        except SaveError as failure:              # (it names no player: a file by its place in the directory)
            raise StoreError(f"the shared world's save in <data>/{PLAY_DIR}/world cannot be opened: {failure}") from None
        world.fight_written = self.cfg.fight_written
        if hasattr(world.memory, "clock"):
            world.memory.clock = self.now           # its backups are dated by the clock the retention sweep reads
        for note in world.notes[:NOTES_LOGGED]:     # what the open did: a pack change accepted, memory rewound
            self.log(f"the shared world: {safe_line(note)[:300]}")      # (pack paths and counts; never a player)
        if len(world.notes) > NOTES_LOGGED:
            self.log(f"the shared world: {len(world.notes) - NOTES_LOGGED} more note(s)")
        return world

    def _read_players(self) -> dict[str, dict]:
        data = self.files.read("players.json", {"players": {}})
        players = data.get("players")
        # every player's record (and their character) hangs on it: one line, and no start, never a traceback
        if not isinstance(players, dict):
            raise StoreError(f"<data>/{PLAY_DIR}/players.json is not the play API's record")
        fields = {"discord_id": lambda v: isinstance(v, str),
                  "character": lambda v: v is None or isinstance(v, dict) and isinstance(v.get("name"), str),
                  "visited": lambda v: v is None or isinstance(v, list) and all(isinstance(z, str) for z in v),
                  "actions_deleted_at": lambda v: v is None or _moment(v),
                  "consent": _consent_ok, "unfinished": _unfinished_ok}
        for n, (_, rec) in enumerate(sorted(players.items()), 1):
            wrong = next((name for name, good in fields.items() if not good(rec.get(name))), None) if isinstance(rec, dict) else ""
            if wrong is not None:
                raise StoreError(f"<data>/{PLAY_DIR}/players.json is not the play API's record: " + (f"`{wrong}` of " if wrong else "")
                                 + f"record {n} of {len(players)}, by player id, is not what it writes there")
        now, interval = self.now(), self.cfg.member_recheck_seconds
        for rec in players.values():              # a time or a count that is none, or not yet: asked about at once
            if not (_moment(rec.get("next_check", 0)) and rec.get("next_check", 0) <= now + interval):
                rec["next_check"] = 0
            if not _whole(rec.get("recheck_failures", 0), 0):
                rec["recheck_failures"] = 0
            if "member_seen" in rec and not (_moment(rec["member_seen"]) and rec["member_seen"] <= now):
                del rec["member_seen"]
            self._pin_member_seen(rec, now)
        return players

    def _pin_member_seen(self, rec: dict, now: float) -> None:
        """(at the start, once for each record) When Discord last said that the player is a member (`member_seen`), from which
        the end of their sessions is told (`_member_until`). What this version wrote stands, whatever failed since: the
        check that is due is the one it set with it (`member_due`). Another check was set by a version that keeps neither (an
        older one, before the first upgrade or after a step back): it asks one interval after an answer and one more after
        each failure, so its check and its failures tell when it had the last answer, and the later of that and what stood
        is taken. That is as good as what it kept: while a server of that version was off, its failures began late, and the
        time told is too late by as much, once; Discord's next answer puts it right, and failures alone never move it again."""
        if "member_seen" in rec and rec.get("member_due") == rec.get("next_check"):
            return
        told = rec.get("next_check", 0) - (rec.get("recheck_failures", 0) + 1) * self.cfg.member_recheck_seconds
        rec["member_seen"], rec["member_due"] = max(0, min(now, max(told, rec.get("member_seen", 0)))), rec.get("next_check", 0)

    def _member_answer_due(self, rec: dict, when: float) -> None:
        """(holding the lock) Set the next membership check, and say that this version did (`_pin_member_seen`)."""
        rec["next_check"] = rec["member_due"] = when

    def _discord_ids(self) -> tuple[dict[str, str], frozenset[str]]:
        """(Discord id -> player, the ids more than one record holds). Whose such an id is cannot be told from the records,
        so it signs in to none of them, and makes no player of its own (`finish_login`), until an operator puts
        players.json right; their sessions, which name the player, go on."""
        held: dict[str, list[str]] = {}
        for pid, rec in self.players.items():
            held.setdefault(rec["discord_id"], []).append(pid)
        twice = {user: pids for user, pids in held.items() if len(pids) > 1}
        if twice:
            self.log(f"players.json: {sum(map(len, twice.values()))} player records hold the Discord id of another "
                     f"({len(twice)} id(s)): nobody signs in with those until each id is in one record alone; stop the server, "
                     "look for the discord_id that occurs twice, and put it right")
        return {user: pids[0] for user, pids in held.items() if user not in twice}, frozenset(twice)

    def _read_service_records(self) -> tuple[dict, dict]:
        """state.json and announcements.json, each the shape the service reads: one that is not (edited by hand, or
        damaged) stops the start with one line naming the file (StoreError), never a traceback later. (quota.json is
        `Daily`'s, judged the same way.)"""
        state = self.files.read("state.json", {"paused": False})
        if not isinstance(state, dict) or not isinstance(state.get("paused", False), bool):
            raise StoreError(f"<data>/{PLAY_DIR}/state.json is not the play API's record")
        announcements = self.files.read("announcements.json", {"next": 1, "world_seq": 0, "items": []})
        if not (isinstance(announcements, dict) and _whole(announcements.get("next"), 1)
                and _whole(announcements.get("world_seq"), 0) and isinstance(announcements.get("items"), list)
                and all(isinstance(i, dict) and isinstance(i.get("id"), str) and _whole(i.get("n"), 1)
                        and _number(i.get("at")) and isinstance(i.get("kind"), str) and isinstance(i.get("text"), str)
                        for i in announcements["items"])):
            raise StoreError(f"<data>/{PLAY_DIR}/announcements.json is not the play API's record")
        return state, announcements

    def _read_sessions(self) -> dict[str, dict]:
        """sessions.json, each session the shape the service reads (a player it knows, two times); one that is not is
        dropped and logged by its count (its player signs in again), never a traceback at the next request."""
        data = self.files.read("sessions.json", {"sessions": {}})
        sessions = data.get("sessions") if isinstance(data, dict) else None
        if not isinstance(sessions, dict):
            self.log("the sessions record is not the play API's: every player signs in again")
            return {}
        kept = {k: s for k, s in sessions.items()
                if isinstance(k, str) and isinstance(s, dict) and isinstance(s.get("player_id"), str)
                and s["player_id"] in self.players and _moment(s.get("created")) and _moment(s.get("used"))}
        if len(kept) != len(sessions):
            self.log(f"{len(sessions) - len(kept)} session(s) were not the play API's and were dropped")
        # At the failure limit the sessions ended, even when only players.json could say so.
        for key, session in list(kept.items()):
            if not session.get("revoked") and self.players[session["player_id"]].get("recheck_failures", 0) >= MAX_RECHECK_FAILURES:
                del kept[key]
                self.sessions_unsaved = True
        # a stop between the two files of a membership's end: players.json says so, and the sessions are to say it before the
        # player may be a member again (`finish_login`)
        for session in kept.values():
            if not self.players[session["player_id"]].get("member"):
                session.setdefault("revoked", "not_member")
        # ... or the sessions say so, and players.json has not heard of it: of the very membership it still names (`ended`), and
        # nobody signed in since (a version that names none may have let them)
        live = {session["player_id"] for session in kept.values() if not session.get("revoked")}
        for pid in {s["player_id"] for s in kept.values() if "ended" in s and s["ended"] == self.players[s["player_id"]].get("membership")} - live:
            if self.players[pid].get("member"):
                self.players[pid]["member"], self.players_unsaved = False, True
                self.log("the end of a player's membership was in the sessions record alone; the players record is made to say it")
        return kept

    def _read_player_file(self, rel: str, where: str, default: dict, valid=None) -> dict:
        """One player's record, or `default` when it is damaged: too large, not JSON, or not the shape the service
        keeps (`valid`, given the record: a missing or mistyped field would fail a request later). The server then
        starts without it (one player's damaged record never stops the start). It is only noted here, in memory
        (`unreadable`); `_set_unreadable_aside` moves it once nothing refuses the start any more. A record the system
        cannot read is not damaged for all this start knows: it is never set aside (`_at_start`). `where` is the file
        as an operator finds it (`_player_files`)."""
        def read() -> dict | None:
            try:
                data = self.files.read_there(rel, limit=PLAYER_FILE_BYTES)
            except StoreError:
                return None
            return data if valid is None or valid(data) else None

        data = self._at_start(where, read)
        if data is None:
            self.unreadable.append((rel, where))
            return default
        return data

    def _player_files(self, kind: str) -> list[tuple[str, str]]:
        """(player id, where the file is, for an operator) of every player's file of a kind (`turns`, `support`). Where
        is the directory and the file's place in it by name: `ls <data>/play/turns | grep '^p_' | sed -n 3p` finds
        "file 3 of 12", and the line itself names nobody."""
        place = f"<data>/{PLAY_DIR}/{kind}"
        names = sorted(self._at_start(place, lambda: self.files.names(kind)))
        return [(pid, f"file {n} of {len(names)}, by name, in {place}") for n, pid in enumerate(names, 1)]

    def _at_start(self, where: str, read):
        """What `read` gives (`patiently`), or no start (StoreError: `where` and the system's word, never the player):
        starting without a record that is there would forget its turns and write over it."""
        try:
            return patiently(read)
        except OSError as failure:
            raise StoreError(f"the players' records could not all be read: {where} ({system_word(failure)}); nothing "
                             "was changed or moved; make it readable and start again") from None

    def _set_unreadable_aside(self, world) -> None:
        """(at a start, the rollback check passed, before `world` writes anything) Move each record `_read_player_file` could not read below
        `quarantine/` (RFC-0004 §2.5: a start that is refused moves nothing, like it writes nothing). Whose a copy is
        comes from the file's own name, never from what it holds. One log line each: the kind of record, a code and
        the error type, never the player or the path. The code is `unchecked` for the turn record of a player the
        world holds a commit mark of: their committed turns were not compared with the world at this start (counted
        in `unchecked_players`, which the start's summary says); `set_aside` for any other. One that cannot be moved
        refuses the start (StoreError): the player's next turn would write over it. (Those moved before it stay where they
        were moved to.) One of a player whose reset the open is about to finish is left for that (`_forget_character`)."""
        def note(do, what: str) -> None:
            try:
                do()
            except OSError as failure:
                raise StoreError(f"<data>/{PLAY_DIR}/{CONFLICTS}, the note of the support files set aside together, could not "
                                 f"be {what} ({system_word(failure)}): make <data> writable and start again") from None
        if self.conflicts:
            note(lambda: self.files.write(CONFLICTS, {"support": self.conflicts}), "written")
            if self.root.fd is not None:          # write_atomic syncs the directory only best-effort
                note(lambda: os.fsync(self.root.fd), "synced")
        left = []
        for rel, where in self.unreadable:
            kind, _, name = rel.partition("/")
            if kind == "turns" and name.removesuffix(".json") in world.removing:
                left.append((rel, where))
                continue
            try:
                held = kind == "turns" and world.committed_mark(name.removesuffix(".json")) is not None
            except UnknownPlayer:
                held = False
            code = "unchecked" if held else "set_aside"
            try:
                patiently(lambda rel=rel: self.files.set_aside(rel, self.now()))
            except OSError as failure:
                raise StoreError(f"a player's {kind} record is damaged and could not be moved to <data>/{PLAY_DIR}/"
                                 f"{QUARANTINE}: {where} ({system_word(failure)}); it is where it was; make the "
                                 "directory writable, or move the file away, and start again") from None
            self.unchecked_players += held
            self.log(f"a player's {kind} record could not be read and was set aside: {code} (StoreError)")
        self.unreadable = left
        if self.conflicts:                        # all of them are: none is left that could be taken for its file's own
            note(self.files.finish_conflicts, "cleared")

    def _read_turns(self) -> list[Turn]:
        """Every player's turn records, into `turns` and `turn_index` (a record that cannot be read is left out,
        to be set aside: `_read_player_file`); the ones that never reached an end (queued, running) are returned. Where
        each file is, for what a refusal says, goes into `turn_places`."""
        unfinished = []
        #: player -> the replies of their dialogue the service cannot vouch for (`_withhold`), as `SharedWorld.act` takes them
        self.withheld: dict[str, list[str]] = {}
        #: player -> the committed turns whose record went for room, oldest first (`_earlier_ok`): a sweep counts them
        self.earlier: dict[str, list[dict]] = {}
        #: player -> the ids of their turns of the last day whose record is gone (`sent`): none is played again
        self.sent: dict[str, dict[str, str]] = {}
        self.turn_places = dict(self._player_files("turns"))
        for pid, where in self.turn_places.items():
            data = self._read_player_file(f"turns/{pid}.json", where, {"seq": 0, "turns": []},
                                          lambda d, pid=pid: _turns_ok(d, pid, self.zones))
            records = data.get("turns") if isinstance(data.get("turns"), list) else []
            self.turn_seq[pid] = data.get("seq", 0) if isinstance(data.get("seq"), int) else 0
            turns = [Turn(rec) for rec in records]
            for rec in (t.rec for t in turns):
                rec.pop("events", None)                 # an older record's stored events: derived now
            self.turns[pid] = turns
            if data.get("withheld"):
                self.withheld[pid] = list(data["withheld"])
            if data.get("earlier"):
                self.earlier[pid] = list(data["earlier"])
            if data.get("sent"):
                self.sent[pid] = dict(data["sent"])
            for turn in turns:
                self.turn_index[turn.id] = turn
                if turn.status not in TERMINAL:
                    unfinished.append(turn)
        return unfinished

    def _judge_turns(self, world, unfinished: list[Turn]) -> dict:
        """(in memory: nothing is changed or written) What the start makes of the turn records, judged by `world`
        (RFC-0004 §2.5): an unfinished record whose commit mark the world holds is committed, one with a mark the world
        does not hold is voided `internal` (it passed the commit check and never reached the world), one without a mark
        `server_restarted`; a voided record whose mark the world holds is corrected to committed. Then the rollback
        check, on the records as judged: each player's newest committed record must hold the commit mark the world
        holds for them; one that does not means the world save was put back without `<data>`, and the start is refused
        (StoreError saying where that player's record is, `_player_files`) before anything is written. A player with no
        committed record, or whose newest committed record has no mark (written before marks were kept), is not checked;
        nor is a player being taken out of the world (`removing`: a reset that stopped part way, whose records the open
        deletes next): nothing is judged of them. The world is asked without the service lock (LOCK ORDER, see the class)."""
        unfinished = [t for t in unfinished if t.player not in world.removing]
        holds = {t.id for t in unfinished if self._world_holds(t, world)}
        with self.lock:
            voided = [t for t in self._voided_with_marks() if t.player not in world.removing]
        holds |= {t.id for t in voided if self._world_holds(t, world)}
        recover = [t for t in unfinished if t.id in holds]
        void = [(t, "internal" if isinstance(t.rec.get("commit_mark"), str) else "server_restarted")
                for t in unfinished if t.id not in holds]
        correct = [t for t in voided if t.id in holds]
        committed_now = {t.id for t in recover + correct}
        with self.lock:
            players = {pid: list(turns) for pid, turns in self.turns.items()}
        for pid in sorted(set(players) - world.removing):
            done = [t for t in players[pid] if t.status == "committed" or t.id in committed_now]
            if not done:
                continue
            newest = max(done, key=lambda t: t.rec.get("seq", 0))
            mark = newest.rec.get("commit_mark")
            if not isinstance(mark, str):
                continue
            try:
                held = world.committed_mark(pid)
            except UnknownPlayer:
                held = None
            if held != mark:
                raise StoreError("the shared world does not hold the newest committed turn of a player's record "
                                 f"({self.turn_places[pid]}): its save is older than that record; put back the world save, "
                                 "the player files and <data> of one time together (RFC-0004 §2.5); nothing was changed")
        return {"recover": recover, "void": void, "correct": correct}

    def _apply_turns(self, judged: dict) -> None:
        """The judgement of `_judge_turns`, applied and written."""
        with self.lock:
            for turn in judged["recover"]:
                self._recover_commit(turn)
            for turn, code in judged["void"]:
                self._void(turn, code)
            for turn in judged["correct"]:
                self._correct(turn)

    def _world_holds(self, turn: Turn, world=None) -> bool:
        """(never holding the service lock: it takes the world lock) Whether the world (`world`, else the service's)
        holds the turn's commit mark."""
        mark = turn.rec.get("commit_mark")
        if not isinstance(mark, str):
            return False
        try:
            return (self.world if world is None else world).committed_mark(turn.player) == mark
        except UnknownPlayer:
            return False

    def _voided_with_marks(self) -> list[Turn]:
        """(holding the lock) The voided turns that were let commit (their record holds a commit mark): the world may
        hold one of them after all (an interrupt it could not judge, an older server's verdict)."""
        return [t for t in self.turn_index.values() if t.status == "voided" and t.ending is None
                and isinstance(t.rec.get("commit_mark"), str)]

    def _correct(self, turn: Turn) -> None:
        """(holding the lock) A turn recorded voided whose commit mark the world holds: it was committed, and it is
        now. The turn object says `corrected`, and its stream goes on past the `voided` event it may have sent with a
        `corrected` event (CORRECTED_ID) before the narration; the quota it was given back stays given back."""
        self.log("a turn recorded voided was committed by the world; it is committed")
        self._recover_commit(turn, corrected=True)

    def _recover_commit(self, turn: Turn, **also) -> None:
        """A turn the world committed before the server stopped (its mark is the world's): committed, its narration read
        back from the player's dialogue history of the zone it was played in, its state the one kept with its mark
        (`_committed_state`). Its copy there is the reply that has its mark; one from before replies had marks, the last,
        when it answers this very action. The mark says whose it is and the hash whether it is still the text: it is told
        only when it is the one the turn was let commit with (`play_text.vouched`); else the narration is empty, and what
        stands in its place reaches no model either (`_withhold`: written with this end, in one write)."""
        state = self.world.players.get(turn.player)
        history = state.talk(turn.rec.get("zone")).history if state is not None else []      # of the zone it was played in
        copy = next((m for m in reversed(history) if m.get("commit") == turn.rec["commit_mark"]), None)
        if copy is None and len(history) >= 2 and history[-1]["role"] == "assistant" and "commit" not in history[-1] \
                and history[-2].get("content") == turn.rec.get("action"):
            copy = history[-1]
        narration = copy["content"] if copy is not None else ""
        if not vouched(turn.rec, narration):
            narration = ""
            if state is not None:
                self._withhold(turn, state, copy)
        # what it added to the planner's history is what was kept with its mark; of a record without that it is not known
        # (the world never answered): None, which a sweep counts as the most a turn adds (`_planner_count`)
        added = (turn.rec.get("commit_note") or {}).get("planner_added")
        self._end(turn, status="committed", narration=narration, state=self._committed_state(turn), suggestions=[],
                  error=None, planner_added=added, commit_state=None, commit_note=None, void_reason=None, **also)

    def _withhold(self, turn: Turn, state: PlayerState, copy: dict | None) -> None:
        """(holding the lock) Keep the copy of a turn that the player's dialogue holds, and the last reply it left, out of
        every model's input from now on: neither is what the turn was committed with. The turn is the last the player
        committed: with no copy of its own (`copy`), the zone's last reply stands in its place, and stays only when it is
        surely another turn's (`_known_reply`). The turn's own mark goes with them: its plan may have kept it. Kept in the player's turn file, whatever becomes of the record, until no
        copy is left (`_still_withheld`)."""
        zone = turn.rec["zone"]
        place = copy if copy is not None else next(
            (m for m in reversed(state.talk(zone).history) if m["role"] == "assistant"), None)
        out = [turn.rec["commit_mark"]] if isinstance(turn.rec.get("commit_mark"), str) else []
        if place is not None and (copy is not None or not self._known_reply(turn.player, zone, place)):
            out.append(place.get("commit") or f"{zone}/{reply_digest(place['content'])}")
        if state.last_replies.get(zone):          # (it has no mark, and is of the zone's last turn)
            out.append(f"{zone}/{reply_digest(state.last_replies[zone])}")
        mine = self.withheld.setdefault(turn.player, [])
        mine += [d for d in out if d not in mine]

    def _known_reply(self, pid: str, zone: str, reply: dict) -> bool:
        """(holding the lock) Whether a reply in the player's dialogue of `zone` is surely that of a turn on record: its mark
        is that of a turn committed in this zone, and its text that turn's. One without a mark (from before) is nobody's."""
        mark = reply.get("commit")
        return mark is not None and any(
            t.status == "committed" and t.rec["zone"] == zone and t.rec.get("commit_mark") == mark
            and t.rec.get("narration") == reply["content"] for t in self.turns.get(pid, []))

    def _still_withheld(self, pid: str) -> list[str]:
        """(holding the lock) The replies withheld that the player's layer, or its rollback copy, still holds."""
        mine = self.withheld.get(pid)
        if not mine or self.world is None:        # (no world yet: a start that reads)
            return mine or []
        held = self.world.holds_replies(pid, mine)
        return [d for d in mine if d in held]

    def _committed_state(self, turn: Turn) -> dict | None:
        """(holding the lock) The player state a committed turn says: the one its commit check kept, for the player
        may have moved since (a turn taken for voided holds no one back). A record of before that was kept has none:
        then the player layer as it is now, None for a player the world does not have."""
        kept = turn.rec.get("commit_state")
        if isinstance(kept, dict) and set(kept) - {"fight"} == {"state_version", "location", "quests", "flags"}:
            return kept
        try:
            return self._state_of(turn.player)
        except (KeyError, UnknownPlayer):
            return None

    def _read_messages(self) -> dict[str, dict]:
        """(in memory: nothing is changed or written) Every player's support conversation as its file holds it."""
        places, held = dict(self._player_files("support")), {}

        def judged(pid: str, data: dict) -> bool:
            held[pid] = data                      # damaged or not: whose words it holds is asked of every one
            return _messages_ok(data, pid)
        read = {pid: self._read_player_file(f"support/{pid}.json", where, {"seq": 0, "messages": []},
                                            lambda d, pid=pid: judged(pid, d)) for pid, where in places.items()}
        #: whose files are set aside together: noted before the first is moved, for once it is the others look like anybody's
        #: own (`_set_unreadable_aside`); those a start that stopped was setting aside are so still
        begun = self._conflicts_begun()
        self.conflicts: list[str] = sorted(begun | set(self._nobodys_conversations(held)))
        noted = {rel for rel, _ in self.unreadable}
        for pid in self.conflicts:
            if pid in places and f"support/{pid}.json" not in noted:
                self.unreadable.append((f"support/{pid}.json", places[pid]))
                read[pid] = {"seq": 0, "messages": []}
        return read

    def _identify_copies(self) -> None:
        """Keep the originals until their legacy copies are marked. Never write one back across a deletion."""
        if not self._unmatched:
            return
        with self._copies_lock:
            try:
                self._unmatched = self._mark_copies(self._unmatched)
            except (OSError, BudgetSpent) as failure:
                self.log(f"identifying set-aside support records deferred until the next sweep: {type(failure).__name__}")

    def _mark_copies(self, owners: dict[str, str]) -> dict[str, str]:
        pending = {}
        if not owners or self.files.there(QUARANTINE) is None:
            return pending
        for entry in PackRoot.listdir(self.files.root, QUARANTINE, limit=65536):
            found = SET_ASIDE_RE.match(entry.name) if entry.kind == "file" else None
            if not found or found["kind"] == "turns":
                continue
            rel = f"{QUARANTINE}/{entry.name}"
            try:
                data = self.files.read_there(rel, limit=PLAYER_FILE_BYTES)
            except StoreError:
                continue
            if data.get("player_id") is None:
                ids = _message_ids(data)
                known = {owners.get(mid) for mid in ids}
                if len(known) == 1 and None not in known:
                    data["player_id"] = known.pop()
                    # Damaged text can contain an unpaired surrogate: keep it escaped.
                    try:
                        text = json.dumps(data, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
                    except ValueError:  # e.g. 1e400: leave the original bytes and retain just this evidence
                        pending.update((mid, owners[mid]) for mid in ids)
                        continue
                    self.files.write_bytes(rel, (text + "\n").encode("utf-8", "backslashreplace"))
        if pending:
            self.log("identifying set-aside support records deferred until the next sweep: invalid number")
        return pending

    def _conflicts_begun(self) -> set[str]:
        held = self.files.read(CONFLICTS, {"support": []}).get("support")        # (StoreError for one that cannot be read)
        if not isinstance(held, list) or not all(isinstance(pid, str) for pid in held):
            raise StoreError(f"<data>/{PLAY_DIR}/{CONFLICTS}, which says whose support files a start was setting aside, is not "
                             "the play API's record: move the support files it was about to quarantine/ by hand (two that "
                             "hold one message), then remove it; nothing was changed")
        return set(held)

    @staticmethod
    def _nobodys_conversations(held: dict[str, dict]) -> list[str]:
        """The players whose support file (`held`: what each file holds, one that is damaged too) has a message that another's
        has: a message is one player's, so one of the files is a copy under a wrong name (of a restore, a move), and what one
        player told support would be another's to read. Whom they name as its owner (`player_id`) keeps their own, when
        they name one player and no other; of files of before that was written, and of files that say two things, nobody can
        tell, and none is kept. They are set aside as a damaged file is."""
        holders: dict[str, list[str]] = {}
        for pid, data in held.items():
            for ident in _message_ids(data):
                holders.setdefault(ident, []).append(pid)
        out: set[str] = set()
        for pids in holders.values():
            if len(pids) > 1:
                named = {str(held[one]["player_id"]) for one in pids if held[one].get("player_id") is not None}
                out |= set(pids) - (named if len(named) == 1 else set())
        return sorted(out)

    def _load_messages(self, read: dict[str, dict]) -> None:
        with self.lock:
            for pid, data in read.items():
                self.messages[pid] = data
                for message in data["messages"]:
                    message.pop("events", None)
                    self.message_index[message["id"]] = (pid, message)
                waiting = [m for m in data["messages"] if m["status"] == "pending"]
                for message in waiting:                    # a reply in progress is not kept across a restart
                    self._message_failed(pid, message, counted=False)
                if data["messages"] and "player_id" not in data and not waiting:
                    self._save_messages(pid)               # a file of before it said whose it is: it does from now on

    def close(self) -> None:
        """Stop: no turn commits any more (its commit check refuses), the timers and the ticker stop, the world is
        closed. A turn still running is voided by its own thread, or (when it does not end in time) at the next start,
        which asks the world whether it was committed. An answer of support has that long to come too. A save under way (a turn let commit, past its time or not) is
        waited for: the world is never closed, nor the data directory let go (another server could take it), while one
        runs. So is a change holding a player (`busy`: a travel, an operator's move, reset or deletion; `trimming`: a
        retention sweep's trim), which writes the world's player files outside the service lock; from the stop on no
        new one starts (`_hold`: 503 `server_busy`; a sweep trims nothing). One still running after SAVE_WAIT_AT_CLOSE leaves the world open and the directory held until
        the process ends (the operating system lets go of the lock then; the next start asks the world what
        happened)."""
        with self.lock:
            if self._closed:
                return
            self._closed = True
            self.closing = True
            if self._queue_timer is not None:
                self._queue_timer.cancel()
            for turn in self.turn_index.values():
                for timer in turn.timers:
                    timer.cancel()
                turn.cancelled.set()
            if self._end_timer is not None:
                self._end_timer.cancel()
            self.lock.notify_all()
        self._stop.set()
        if self._ticker is not None:
            self._ticker.join(5)
        started = time.monotonic()
        waited = False
        while True:
            with self.lock:
                saves = self._saves_under_way()
                changes = self._changes_under_way() | self.consenting
                if self.inbox.working():          # it lets go of a player it waits for, and answers what it did not begin
                    changes.add("an operator's command")
                # a world being opened again writes player files and ends turns: never under another server
                reopening = self._reopen_thread is not None and self._reopen_thread.is_alive()
                held = saves or changes or reopening
                ready = not held and (not self.running and not self.support_running or time.monotonic() >= started + 5)
                if ready and not self._settle_blocks():
                    ready, held = False, True
                if ready:
                    # a last try at what could not be written, and from here on nothing is decided (`_end`): what is
                    # not on the disk now is judged by the next start, so no turn is ended or given back by halves
                    self._write_ends()
                    self._write_message_ends()
                    self._save_at_stop()
                    self._shut = True
                    break
                if held and time.monotonic() >= started + SAVE_WAIT_AT_CLOSE:
                    self._write_ends()
                    self._write_message_ends()
                    self._save_at_stop()
                    self._settle_blocks()
                    self.log("a turn's save, a player's change, the world's opening or the record of whom players blocked is still under way at the stop: "
                             "the world and the "
                             "data directory are held until the process ends")
                    return
                if saves and not waited:
                    waited = True
                    self.log("the stop waits for a turn's save")
                elif changes and not waited:
                    waited = True
                    self.log("the stop waits for a player's change (a travel or a retention trim, say)")
                elif reopening and not waited:
                    waited = True
                    self.log("the stop waits for the shared world to be opened again")
                elif held and not waited:
                    waited = True
                    self.log("the stop waits for the record of whom players blocked")
            time.sleep(0.02)
        try:
            try:
                self.inbox.close()
            finally:                              # (whatever comes of that, the world and the directory are let go)
                self.world.close()
        finally:
            with self.lock:                       # no write is cut in half; and none comes after the next server may
                self._next_generation()           # (a backup of this run is older than what it leaves)
                for turn in self.unwritten:
                    self.usage.turn_ended(turn, turn.ending)
                self.usage.flush(last=True)
                if self.outside is not None:
                    with self.erasure_lock:
                        self.outside.close()
                self.root.close()                 # hold the directory
            self._release_server_lock()
            self.data.close()

    def _saves_under_way(self) -> set:
        """(holding the lock) The turns whose save may be under way: let commit and not ended, in the pool or past
        their time (`saving`)."""
        return set(self.saving) | {t for t in self.running if t.committing and not t.ended}

    def _changes_under_way(self) -> set[str]:
        """(holding the lock) What writes in the world outside the service lock, but for the turns: a player held for a change
        of theirs (`busy`: a character made, a travel, an operator's move, reset or deletion) or for a sweep's trim
        (`trimming`), and the removal of old backups (`expiring`). Whoever closes the world waits for all of it, the stop and
        the reopen alike, and none of it begins once either has said that it is about to (`closing`, `world_down`)."""
        return self.busy | self.trimming | ({"memory backups"} if self.expiring else set())

    def _release_server_lock(self) -> None:
        if self._server_lock is not None:
            self._server_lock.release()
            self._server_lock = None

    # ------------------------------------------------------------------ helpers

    def _error_object(self, code: str, message: str, request_id: str | None) -> dict:
        out = {"code": code, "message": message}
        if request_id:
            out["request_id"] = request_id
        return out

    def _guarded(self, what: str, fn, *args) -> None:
        """Run `fn` (a background thread's work); what escapes it is logged by its type alone."""
        try:
            fn(*args)
        except BaseException as failure:          # noqa: BLE001 - one line, never the text, a path or a player
            self.log(f"the play API's {what} failed: {type(failure).__name__}")

    def _thread(self, what: str, fn, *args) -> None:
        threading.Thread(target=self._guarded, args=(what, fn, *args), name=f"seed-play-{what}", daemon=True).start()

    def _timer(self, seconds: float, what: str, fn, *args) -> threading.Timer:
        timer = threading.Timer(seconds, self._guarded, args=(what, fn, *args))
        timer.daemon = True
        return timer

    def _save_players(self) -> None:
        """(holding the lock) Raises what the write raises. What is in memory then is so all the same, or was put back by who
        changed it (`_as_it_was`): the periodic work writes it, whichever (`_save_players_again`)."""
        self.players_unsaved = True
        self.files.write("players.json", {"players": self.players})
        self.players_unsaved = False

    def _save_players_again(self) -> None:
        """players.json, when its last write failed: that a player is no member any more, say, is so whatever the disk said."""
        with self.lock:
            if self.players_unsaved:
                self._save_players()
                self.log("the players record was written after all")

    def _save_at_stop(self) -> None:
        """(holding the lock) What a write that failed left in memory alone, tried once more."""
        self._save_quota()
        self._save_sessions_at_stop()
        if self.announcements_unsaved:
            self._save_announcements()
        try:
            self._save_players_again()
        except Exception as failure:              # noqa: BLE001 - the stop goes on
            self.log(f"the players record could not be written at the stop: {type(failure).__name__}")

    # What is begun of a player and not done (UNFINISHED). A step may fail, the world may have to be opened again, the process
    # may end: the record says so from before the first step, and whoever comes next goes on with it (`_finish_unfinished`): the
    # start, the reopen, the periodic work, or the same thing asked for again. Each step does nothing more when done twice.

    def _begun(self, pid: str, kind: str) -> dict | None:
        """(holding the lock) What the record says of this, begun of the player: its `id` (this very one, however often it is
        gone on with), when (`at`), the `step` and `error` that stopped it last. None when it is not under way."""
        return ((self.players.get(pid) or {}).get("unfinished") or {}).get(kind)

    def _begin_work(self, pid: str, kind: str, **changes) -> None:
        """(holding the lock) Say in the player's record, in one write with `changes`, that this is begun; nothing when it says
        so already (it is gone on with, as of when it was begun). Raises what the write raises: then nothing was."""
        if self._begun(pid, kind) is None:
            rec = self.players[pid]
            with _as_it_was((self.players, pid)):
                self.players[pid] = {**rec, **changes, "unfinished": {**(rec.get("unfinished") or {}), kind: {
                    "id": secrets.token_hex(8), "at": self._redoing or self.now()}}}
                self._save_players()

    def _end_work(self, pid: str, *kinds: str, **changes) -> None:
        """(holding the lock) The last step: `changes`, and that these are done, in one write."""
        rec = {**self.players[pid], **changes}
        left = {kind: work for kind, work in (rec.pop("unfinished", None) or {}).items() if kind not in kinds}
        if left:
            rec["unfinished"] = left
        if rec != self.players[pid]:
            with _as_it_was((self.players, pid)):
                self.players[pid] = rec
                self._save_players()
        for kind in kinds:                        # (the next one is said anew)
            self._unfinished_said.pop((pid, kind), None)

    def _stopped(self, pid: str, kind: str, step: str, failure: BaseException) -> None:
        """(holding the lock) Something begun of a player was stopped: where and by what goes into its note, where an operator reads
        it (`unfinished_work`), and into the log, once until it is another step or error, or another one that is begun. The log
        names no player: it says the operation's id, which their record has, and the place of the record."""
        word, work = _word_of(failure), self._begun(pid, kind)
        what = {"delete": f"a deletion of a player's data stopped at {step}: {word}", "reset": f"a reset stopped part way: {word}, at {step}",
                "create": f"what is left of a character that was not made could not be taken out yet: {word}, at {step}"}[kind]
        if work is None:
            self.log(f"{what} (nothing was begun)")
            return
        if self._unfinished_said.get((pid, kind)) != (work["id"], step, word):
            self._unfinished_said[pid, kind] = work["id"], step, word
            self.log(f"{what} (operation {work['id']}, record {sorted(self.players).index(pid) + 1} of {len(self.players)}, by player id, in "
                     f"<data>/{PLAY_DIR}/players.json; it is gone on with by itself, or when the command is given again)")
        if (work.get("step"), work.get("error")) != (step, word):
            rec = self.players[pid]
            self.players[pid] = {**rec, "unfinished": {**rec["unfinished"], kind: {**work, "step": step, "error": word}}}
            with contextlib.suppress(Exception):  # it is so whatever the disk says: the periodic work writes it
                self._save_players()

    def unfinished_work(self) -> dict:
        """Check the on-disk recovery markers without holding up play, then the running server's own work."""
        from .play_admin import INBOX, TAKEN

        def on_disk():
            found = _world_recovery(self.files)
            if self.inbox._names(INBOX):
                found.append(_pending(INBOX))
            return found

        recovery = on_disk()
        with self.lock:
            if self.world_down is not None or self.world.needs_reopen is not None:
                raise PlayError(503, "not_known", "世界正在重新開啟，現在無法確定，請稍後再查。", retry_after=REOPEN_RETRY_SECONDS)
            if self._saves_under_way() or self.world.unsure or self.world._unsettled:
                raise PlayError(503, "not_known", "存檔結果未定，請稍後再查。")
            states = list(self.world.players.items())
            removing = self.world.removing | {pid for pid, state in states if state.removing}
            out = unfinished_of(self.players, removing) + recovery
            out.extend(_pending("never made", pid) for pid, _ in states if self._owed(pid) == ["never made"])
            out.extend(_pending("orphan", pid) for pid, _ in states if pid not in self.players)
            for pid in self.turns:
                turn = self._active(pid)
                if turn is not None:
                    if turn.rec.get("commit_unknown"):
                        raise PlayError(503, "not_known", "回合提交狀態未定，請先用新版重新開啟世界。")
                    out.append(_pending("turns", pid))
            out.extend(_pending("support", pid) for pid, box in self.messages.items() if _pending_support(box))
            # Read the charges and their records under the same lock: a sweep can retire both together.
            for pid, kind, ident in _open_quota(self.files):
                if kind == "turns":
                    turn = self.turn_index.get(ident)
                    record = turn.rec if turn is not None and turn.player == pid else None
                else:
                    owner, record = self.message_index.get(ident, (None, None))
                    if owner != pid:
                        record = None
                if record is None or record.get("quota") is None:
                    out.append(_pending("quota"))
                    break
            for kind, pending in (("unwritten", self.unwritten), ("message_ends", self.message_ends),
                                  ("players_unsaved", self.players_unsaved), ("sessions_unsaved", self.sessions_unsaved),
                                  ("announcements_unsaved", self.announcements_unsaved), ("blocks_unsaved", self.blocks.unsaved),
                                  ("world/change", self._changes_under_way()), ("consenting", self.consenting),
                                  ("world/players", self.world._uncommitted or self.world.unmigrated),
                                  ("world/world.json", self.world._world_older)):
                if pending:
                    out.append(_pending(kind))
            with self.inbox.lock:
                if self.inbox.interrupted is None:
                    raise PlayError(503, "not_known", "管理指令尚未列舉，請稍後再查。")
                if self.inbox.interrupted or self.inbox.unreleased:
                    out.append(_pending(TAKEN))
                if self.inbox.queue:
                    out.append(_pending("admin/queue"))
        # A save could have finished and left a marker between the first look and taking the lock.
        out.extend(item for item in on_disk() if item not in recovery)
        return {"unfinished": out}

    def _owed(self, pid: str) -> list[str]:
        """(holding the lock) What is to be gone on with of the player as things are now, [] when nothing is: what their record
        says was begun; a removal the world alone knows of; or (`never made`) one the world has, who never took a turn, and whose
        record knows no character: a creation an earlier version could not take back. Nobody can play them, and their name
        is nobody's. (With a turn it may be a file put back alone: that is left as it is, until they make a character.)"""
        if pid not in self.players:
            return []
        state = self.world.players.get(pid)
        return [kind for kind in UNFINISHED if self._begun(pid, kind) is not None] \
            or ["reset"] * (pid in self.world.removing) \
            or ["never made"] * (state is not None and state.commit is None and not state.removing
                                 and self.players[pid].get("character") is None)

    def _finish_unfinished(self, reopening: bool = False) -> None:
        """Go on with what was begun of a player and is not done: at a start and once the world was opened again, before anybody
        plays (`reopening`: `world_down` is still set), and by the periodic work, UNFINISHED_RETRY_SECONDS after one that
        failed. What fails stays as it is noted, is said once, and is tried again. A player held for something else is
        left for the next round. What there is to do of one is asked when they are held, never before (`_owed`): while the round
        was at another it may have been done, and they have gone on, with a character that is theirs."""
        with self.lock:
            waiting = sorted(pid for pid in self.players if self._owed(pid))
            if not waiting or time.monotonic() < self._unfinished_after and not reopening:
                return
        for pid in waiting:
            with self.lock:
                if self.closing or self.world_down is not None and not reopening:
                    return
                if pid in self.busy or pid in self.trimming or self._active(pid) is not None:
                    continue
                kinds = self._owed(pid)
                if not kinds:
                    continue
                ids = ", ".join(self._begun(pid, kind)["id"] for kind in UNFINISHED if self._begun(pid, kind) is not None)
                self.busy.add(pid)
            try:
                if "delete" in kinds:
                    self._delete(pid)
                if kinds != ["delete"]:
                    with self.names_lock:
                        self._take_out(pid, never_made=kinds == ["never made"])
            except Exception as failure:          # noqa: BLE001 - said where it stopped (`_stopped`); tried again
                if isinstance(failure, WorldNeedsReopen):
                    self._world_failed(failure)
                self._unfinished_after = time.monotonic() + UNFINISHED_RETRY_SECONDS
            else:
                self.log(f"what was begun of a player and not finished is done: {', '.join(kinds)}" + (f" (operation {ids})" if ids else ""))
            finally:
                self._let_go(pid)

    def _save_sessions(self) -> None:
        """(holding the lock) Raises what the write raises; the sessions as they are in memory are then written by the
        next one, the periodic work's at the latest (`_save_sessions_again`): one that ended does not come back."""
        self.sessions_unsaved = True
        self.files.write("sessions.json", {"sessions": self.sessions})
        self.sessions_unsaved = self.sessions_used = False

    def _note_sessions(self) -> None:
        """(holding the lock) The sessions, where whoever asks has nothing to wait for the disk for: that one was used, or is
        past its time, is so whether it is written or not. A write that fails is said once, and made by the periodic work
        (`_save_sessions_again`), or at the stop. Not for what must not come back after a restart: a logout, a revocation, a
        membership that ended and a sign-in say it when they could not be written."""
        known = self.sessions_unsaved
        try:
            self._save_sessions()
        except Exception as failure:              # noqa: BLE001 - written again
            if not known:
                self.log(f"the sessions could not be written: {type(failure).__name__}")

    def _save_sessions_at_stop(self) -> None:
        """(holding the lock) What the last requests used, which was not worth a write each, is kept: the time a stop takes
        is not idle time of a player who was here."""
        if self.sessions_used and not self.sessions_unsaved:
            try:
                self._save_sessions()
            except Exception as failure:          # noqa: BLE001 - the stop goes on
                self.log(f"the sessions could not be written at the stop: {type(failure).__name__}")
        else:
            self._save_sessions_again()

    def _sessions_due(self, now: float) -> bool:
        """(holding the lock) Whether the use of the sessions was last written long enough ago to be written again."""
        return now - self.sessions_written >= min(SESSION_TOUCH_SECONDS, self.cfg.session_idle_seconds / 4)

    def _save_sessions_again(self) -> None:
        """The sessions, when their last write failed; and what they were used since, once that is worth a write
        (`authenticate` writes with the next request only, and there may be none)."""
        with self.lock:
            if self.sessions_used and not self.sessions_unsaved and self._sessions_due(self.now()):
                self.sessions_written = self.now()
                self._save_sessions()
            elif self.sessions_unsaved:
                try:
                    self._save_sessions()
                except Exception:                     # noqa: BLE001 - said when it failed first; tried again
                    return
                self.log("the sessions were written after all")

    def _save_state(self) -> None:
        self.files.write("state.json", {"paused": self.paused})

    def _bounded(self, items: list, keep: int, limit: int, finished, make) -> bytes:
        """(holding the lock) The payload of one player's file: its newest `keep` items at most and at most `limit`
        bytes, the oldest items that may go (`finished`) dropped first (`items` is changed in place)."""
        def drop_oldest() -> bool:
            for index, item in enumerate(items):
                if finished(item):
                    del items[index]
                    return True
            return False
        while len(items) > keep and drop_oldest():
            pass
        payload = encode(make())
        while len(payload) > limit and drop_oldest():
            payload = encode(make())
        return payload

    def _write_turns(self, pid: str) -> None:
        """(holding the lock) Write one player's turn file, bounded (`_bounded`); raises what the write raises, and
        then nothing changed here either (no record is dropped from what the player may read). Of a committed turn dropped
        for room its zone and time stay (`earlier`): the sweep goes by them (`_keep_counts`); and, in a world
        where a turn may not be played twice (`keeps_sent`), a mark of its `client_turn_id` for a day (`sent`)."""
        turns = self.turns.get(pid, [])
        left = list(turns)
        withheld = self._still_withheld(pid)
        newest = next((t for t in reversed(turns) if t.status in TERMINAL), None)

        earlier: list[dict] = []
        used: dict[str, str] = {}

        def make() -> dict:
            nonlocal earlier, used
            earlier, used = self._earlier_with(pid, turns, left), self._sent_with(pid, turns, left)
            return {"player_id": pid, "seq": self.turn_seq.get(pid, 0), "turns": [t.rec for t in left],
                    **({"withheld": withheld} if withheld else {}), **({"earlier": earlier} if earlier else {}),
                    **({"sent": used} if used else {})}
        # the newest end stays (each record takes half the file at most: `_commit_check`), and so does one whose end is
        # being written; but a newest one of before that was so may be larger, and then it goes too
        payload = self._bounded(left, TURN_RECORDS_KEPT, TURN_FILE_BYTES,
                                lambda t: t.status in TERMINAL and t is not newest and t.ending is None, make)
        if len(payload) > TURN_FILE_BYTES and newest is not None and "format" not in newest.rec:
            payload = self._bounded(left, TURN_RECORDS_KEPT, TURN_FILE_BYTES,
                                    lambda t: t is newest and t.ending is None, make)
        if len(left) < len(turns) and self.daily is not None:
            # Recovery needs the old turn until its settlement is on disk.
            self.daily.save()
        self.files.write_bytes(f"turns/{pid}.json", payload)
        for gone in {t.id for t in turns} - {t.id for t in left}:
            self.turn_index.pop(gone, None)
        turns[:] = left
        if withheld:
            self.withheld[pid] = withheld
        else:
            self.withheld.pop(pid, None)
        if earlier:
            self.earlier[pid] = earlier
        else:
            self.earlier.pop(pid, None)
        if used:
            self.sent[pid] = used
        else:
            self.sent.pop(pid, None)

    def _sent_with(self, pid: str, turns: list, left: list) -> dict:
        """(holding the lock) The player's `sent` with those of `turns` that are not `left`, whatever became of them. In a world that keeps
        none now too, for a player who has a bag from when it did, or marks: the pack may count again within the day."""
        state = self.world.players.get(pid) if self.world is not None else None
        if not self.keeps_sent and pid not in self.sent and (state is None or BAG_KEY not in state.living):
            return {}
        stay = {t.id for t in left}
        gone = [(t.rec["client_turn_id"], t.rec["created_at"]) for t in turns if t.id not in stay and isinstance(t.rec.get("client_turn_id"), str)]
        return play_sent.with_turns(self.sent.get(pid, {}), gone, self.now())

    def _earlier_with(self, pid: str, turns: list, left: list) -> list[dict]:
        """(holding the lock) The player's `earlier` with the committed ones of `turns` that are not `left`: of each zone the
        newest MAX_HISTORY_TURNS, for its dialogue holds no more turns than that."""
        stay = {t.id for t in left}
        every = self.earlier.get(pid, []) + [
            {"zone": t.rec["zone"], "created_at": t.rec["created_at"], "planner_added": _planner_count(t.rec)}
            for t in turns if t.id not in stay and t.status == "committed" and not t.rec.get("passing")]
        out, held = [], {}
        for entry in reversed(every):
            held[entry["zone"]] = held.get(entry["zone"], 0) + 1
            if held[entry["zone"]] <= MAX_HISTORY_TURNS:
                out.append(entry)
        return out[::-1]

    def _save_turns(self, pid: str) -> None:
        """(holding the lock) `_write_turns` for a turn that goes on, a failure logged by its type: the next write
        carries it. (A turn's end is never written this way: `_end`.)"""
        try:
            self._write_turns(pid)
        except Exception as failure:              # noqa: BLE001 - one line, never the text
            self.log(f"a player's turn record could not be written: {type(failure).__name__}")

    def _write_messages(self, pid: str) -> None:
        """(holding the lock) Write one player's support file, bounded (`_bounded`); raises what the write raises, and
        then no message was dropped here either (as `_write_turns`)."""
        box = self.messages[pid]
        kept = list(box["messages"])
        payload = self._bounded(kept, SUPPORT_RECORDS_KEPT, SUPPORT_FILE_BYTES,
                                lambda m: m.get("status") != "pending" and m["id"] not in self._unmatched,
                                lambda: {**box, "player_id": pid, "messages": kept})
        if len(kept) > SUPPORT_RECORDS_KEPT or len(payload) > SUPPORT_FILE_BYTES:
            raise StoreError("support messages cannot be trimmed safely")
        dropped = {m["id"] for m in box["messages"]} - {m["id"] for m in kept}
        if dropped and self.daily is not None:
            self.daily.save()                     # as for turns, before the records of the charges are lost
        self.files.write_bytes(f"support/{pid}.json", payload)
        for gone in dropped:
            self.message_index.pop(gone, None)
        box["messages"][:] = kept

    def _save_messages(self, pid: str) -> None:
        """(holding the lock) `_write_messages`, a failure logged by its type: the message goes on in memory."""
        try:
            self._write_messages(pid)
        except Exception as failure:              # noqa: BLE001 - one line, never the text
            self.log(f"a player's support record could not be written: {type(failure).__name__}")

    def csrf_for(self, session_hash: str) -> str:
        return _b64(hmac.new(self.key, b"csrf:" + session_hash.encode("ascii"), hashlib.sha256).digest())

    # ------------------------------------------------------------------ whose page a request comes from (RFC-0004 §2.17)

    def _view_of(self, pid: str, session_hash: str) -> str:
        """(holding the lock) The view of one session: an opaque value of this sign-in and of the character the player has
        now, the same after a restart, another one after a new sign-in, for a character made and for one reset: each of the two
        puts a new random value in the player's record, so none ever comes back, that of having no character neither. (A
        record of before that was kept is told by its character's value, its time, or by having none, until then.) It goes
        to its own player alone (`/session`, `/me`), and is no credential."""
        rec = self.players[pid]
        character = rec.get("character")
        own = character.get("view") if character is not None else None
        of = f"now:{rec['view']}" if isinstance(rec.get("view"), str) else "none" if character is None \
            else f"id:{own}" if isinstance(own, str) else f"at:{character.get('created_at')}"
        return _b64(hmac.new(self.key, f"view:{session_hash}:{of}".encode("utf-8"), hashlib.sha256).digest())

    def check_view(self, pid: str, session_hash: str, said: list[str]) -> None:
        """409 `view_changed` unless a request that says which view its page shows (`X-Seed-View`: `said`, every value of
        the header) says the one its session has now. The entrance asks it before anything else is done with a request
        (`PlayRoutes._handle`); what a request writes, and what it is told, asks once more (`still`): the character
        may have been made anew meanwhile."""
        with self.lock:
            now = self._view_of(pid, session_hash)
        if len(said) != 1 or not hmac.compare_digest(said[0].encode("utf-8", "surrogateescape"), now.encode("ascii")):
            raise PlayError(409, "view_changed", "登入的帳號或角色已經改變，請重新載入。")

    # ------------------------------------------------------------------ sign-in (RFC-0004 §2.3)

    def begin_login(self, address: str = "-", return_to: str | None = None) -> tuple[str, str]:
        """(the Discord authorization URL, the value of the short-lived OAuth cookie that binds its state). One address
        keeps at most MAX_PENDING_PER_ADDRESS sign-ins open (its oldest goes first), so a flood from one address pushes
        out its own, not a player's who is still at Discord's consent page. `return_to` is where this sign-in is to end
        (RFC-0004 §2.3): taken only when it is, whole, an entry of `play.auth.return_paths`, and kept here with
        the state; anything else is as if it was not given."""
        state = secrets.token_urlsafe(32)
        verifier = secrets.token_urlsafe(64)
        binding = secrets.token_urlsafe(32)
        challenge = _b64(hashlib.sha256(verifier.encode("ascii")).digest())
        now = self.now()
        key = rate_key(address)
        with self.lock:
            for k in [k for k, v in self.pending.items() if v["expires"] <= now]:
                del self.pending[k]
            mine = sorted((k for k, v in self.pending.items() if v.get("address") == key),
                          key=lambda k: self.pending[k]["expires"])
            for k in mine[:max(0, len(mine) - MAX_PENDING_PER_ADDRESS + 1)]:
                del self.pending[k]
            while len(self.pending) >= MAX_PENDING_LOGINS:     # the oldest of the address that has the most open
                held: dict[str, int] = {}
                for v in self.pending.values():
                    held[v["address"]] = held.get(v["address"], 0) + 1
                del self.pending[min(self.pending, key=lambda k: (-held[self.pending[k]["address"]],
                                                                  self.pending[k]["expires"]))]
            self.pending[state] = {"verifier": verifier, "binding": _hash(binding), "expires": now + OAUTH_SECONDS,
                                   "address": key,
                                   "return_to": next((p for p in self.cfg.auth.return_paths if p == return_to), None)}
        url = self.discord.authorize_url(state=state, code_challenge=challenge, redirect_uri=self.cfg.auth.redirect_uri)
        return url, binding

    def finish_login(self, query: dict[str, list[str]], binding: str | None,
                     address: str = "-") -> tuple[str | None, str | None, str]:
        """(the error code, or None; the new session's value, or None; where it ends) of a callback. It ends where the sign-in was
        begun for (`begin_login`: a value of the settings, never one of a request), signed in or not, else on `post_login_path`;
        so does one whose state is none of this browser's, for it is not known what that was begun for. The state is used up
        either way.
        Once CALLBACKS_PER_ADDRESS codes from one address in a minute were not accepted by Discord, no code of that address
        is sent to it for the rest of that minute (`unavailable`). "Not accepted" is anything but a token for the code
        (RFC-0004 §2.3): a refusal, a timeout, a 429, a 5xx or any other failure. A code Discord accepted counts for
        nothing, so players behind one address are never held back. In all, only what Discord itself says of its load
        counts (`DiscordOverloaded`: 429, 5xx): CALLBACKS_PER_MINUTE of those and nobody's code is sent for the rest of the
        minute. Bad codes, however many, hold back nobody but their addresses."""
        home = self.cfg.auth.post_login_path
        states = query.get("state") or []
        state = states[0] if len(states) == 1 else None
        with self.lock:
            pending = self.pending.pop(state, None) if state is not None else None
        if pending is None or pending["expires"] <= self.now() or binding is None \
                or not hmac.compare_digest(pending["binding"], _hash(binding)):
            return "state_invalid", None, home
        back = pending["return_to"] or home
        if query.get("error"):
            return "denied", None, back
        codes = query.get("code") or []
        if len(codes) != 1 or not codes[0]:
            return "denied", None, back
        now = self.now()
        key = rate_key(address)
        with self.lock:                            # a place in the address's window is taken before Discord is asked, so
            if self.callbacks.retry_after(key, now) is not None \
                    or self.callbacks_all.retry_after("all", now) is not None:    # callbacks sent together never
                return "unavailable", None, back                                  # pass it; given back when
            stamp = self.callbacks.take(key, now)                                 # Discord accepted the code
        accepted = False
        try:
            access = self.discord.exchange_code(codes[0], pending["verifier"], self.cfg.auth.redirect_uri)
            accepted = True                        # Discord took the code: the places go back (below)
            try:
                user_id = self.discord.current_user(access)
            finally:
                del access                         # the OAuth token is dropped as soon as the user is known
            member = self.discord.guild_member(user_id)
        except (DiscordUnavailable, DiscordRefused) as failure:
            if isinstance(failure, DiscordOverloaded):
                with self.lock:
                    self.callbacks_all.take("all", now)
            return "unavailable", None, back
        except Exception as failure:              # noqa: BLE001 - a fault of the Discord client is "unavailable"
            self.log(f"the Discord sign-in failed: {type(failure).__name__}")
            return "unavailable", None, back
        finally:
            if accepted:
                with self.lock:
                    self.callbacks.give_back(key, stamp)
        now = self.now()
        with self.lock:
            if user_id in self.discord_twice:
                self.log("a sign-in was refused: its Discord id is in more than one player record (players.json)")
                return "unavailable", None, back
            pid = self.by_discord.get(user_id)
            if member is None:
                if pid is not None:
                    try:
                        self._mark_not_member(pid, now)
                    except Exception as failure:  # noqa: BLE001 - they are none, written or not; the sessions are written again
                        self.sessions_unsaved = True
                        self.lock.notify_all()
                        self.log(f"that a player is no member any more could not be written: {type(failure).__name__}")
                        return "unavailable", None, back
                return "not_member", None, back
            if pid is not None and (not self.players[pid].get("member")
                                    or self.players[pid].get("recheck_failures", 0) >= MAX_RECHECK_FAILURES):
                try:                              # what ended with the membership is on the disk before they are one again
                    self._save_sessions()
                except Exception as failure:      # noqa: BLE001 - sent again, it goes through
                    self.log(f"a sign-in was refused, for the sessions could not be written: {type(failure).__name__}")
                    return "unavailable", None, back
            if pid is None:
                pid = "p_" + secrets.token_hex(10)
                while pid in self.players:
                    pid = "p_" + secrets.token_hex(10)
            before = dict(self.sessions)
            try:
                with _as_it_was((self.players, pid), (self.by_discord, user_id)):
                    # (the sessions that ended with their membership stay what they are, though they are a member again: RFC-0004 §2.3)
                    known = self.players.get(pid, {"discord_id": user_id, "character": None, "actions_deleted_at": None, "created_at": now})
                    # (`membership`: this one, for the sessions that end with it to say which it was: `_read_sessions`)
                    rec = self.players[pid] = {**known, **({} if known.get("member") else {"membership": secrets.token_hex(8)}),
                        "display_name": member.display_name, "member": True, "recheck_failures": 0, "member_seen": now}
                    self._member_answer_due(rec, now + self.cfg.member_recheck_seconds)
                    self.by_discord[user_id] = pid
                    self._save_players()          # (written, it stands, whatever becomes of the session)
                value = secrets.token_urlsafe(32)
                for ended, most in ((False, MAX_SESSIONS_PER_PLAYER - 1), (True, REVOKED_SESSIONS_KEPT)):
                    mine = sorted((k for k, v in self.sessions.items() if v.get("player_id") == pid
                                   and bool(v.get("revoked")) is ended), key=lambda k: self.sessions[k]["used"])
                    for k in mine[:max(0, len(mine) - most)]:
                        del self.sessions[k]             # their least used go: sessions.json never grows with sign-ins
                self.sessions[_hash(value)] = {"player_id": pid, "created": now, "used": now}
                self._save_sessions()
            except Exception as failure:          # noqa: BLE001 - nobody has the session: it goes, and those of before stay
                self.sessions.clear()
                self.sessions.update(before)
                self.log(f"a sign-in could not be written: {type(failure).__name__}")
                return "unavailable", None, back
            self.lock.notify_all()
        return None, value, back

    def note_untrusted_forwarding(self) -> None:
        """A request carried X-Forwarded-For from a peer `trusted_proxies` does not list: logged once, since then
        every client behind that proxy counts as one address (the sign-in and failure limits)."""
        if not self._warned_forwarding:
            self._warned_forwarding = True
            self.log("a request carried X-Forwarded-For from a peer play.trusted_proxies does not list: client "
                     "addresses are the peer's (add the proxy's address, see the server README)")

    def note_client_is_proxy(self) -> None:
        """A trusted proxy's X-Forwarded-For named no client (every hop a trusted proxy, or one that is no address): the
        client address is the proxy's. Logged once, since then every client behind it counts as one address (the
        sign-in and failure limits): the proxy in front of this one rewrote the header with its own address, or is
        listed in `play.trusted_proxies` itself."""
        if not self._warned_proxy_client:
            self._warned_proxy_client = True
            self.log("a trusted proxy's X-Forwarded-For named no client (every hop is a trusted proxy or no address): "
                     "client addresses are the proxy's (check what the proxy in front passes, see the server README)")

    def _mark_not_member(self, pid: str, now: float) -> None:
        """No member any more (RFC-0004 §2.3): every session of the player is invalid from now on. Each is kept as a
        revoked record until it would have expired, so a request that carries it is told `403 not_member` rather than
        `401`; it is good for nothing else. Either of the two files says it to the next start (`_read_sessions`), so each is
        written though the other cannot be; the sessions come first: what cannot be written of them is written again
        (`_save_sessions_again`), and nobody asks about a player again who is marked here already."""
        rec = self.players[pid]
        rec["member"] = False
        self._member_answer_due(rec, now + self.cfg.member_recheck_seconds)
        for session in self.sessions.values():
            if session.get("player_id") == pid:
                session["revoked"], session["ended"] = "not_member", rec.get("membership")
        self.lock.notify_all()                       # a stream of theirs ends, whatever the disk says
        try:
            self._save_sessions()
        finally:
            self._save_players()

    def revoke_sessions(self, pid: str) -> int:
        """An operator's revocation of every session of one player (RFC-0004 §4): each is gone (`401`), and a stream
        of theirs ends. One that cannot be written did not happen: it raises, and the sessions are as they were."""
        with self.lock:
            gone = {k: s for k, s in self.sessions.items() if s.get("player_id") == pid}
            for k in gone:
                del self.sessions[k]
            try:
                self._save_sessions()
            except BaseException:
                self.sessions.update(gone)
                raise
            self.lock.notify_all()
            return len(gone)

    def _session_of(self, key: str, now: float) -> dict | None:
        found = self.sessions.get(key)
        if found is None or now >= found["created"] + self.cfg.session_max_seconds \
                or now >= found["used"] + self.cfg.session_idle_seconds:
            return None
        return found

    def session_live(self, key: str) -> bool:
        """Whether a stream opened with this session goes on: not once the session is gone (a logout, an operator's
        revocation, an expiry). A player removed from the guild keeps a stream they opened until it ends (RFC-0004
        §2.3: the turn in progress finishes and is told), though no other request of theirs is taken."""
        with self.lock:
            return self._session_of(key, self.now()) is not None

    def authenticate(self, values: list[str], address: str) -> tuple[str, str]:
        """(player id, session hash) for the session cookie values a request sent; PlayError otherwise: 401
        (`credentials`), 403 not_member."""
        pid, key, member = self.credentials(values, address)
        if not member:
            raise self.not_member()
        return pid, key

    @staticmethod
    def not_member() -> PlayError:
        return PlayError(403, "not_member", "你目前不是指定 Discord 伺服器的成員。")

    def credentials(self, values: list[str], address: str, *, leaving: bool = False) -> tuple[str, str, bool]:
        """`_credentials`, on what is known of the player's membership (`_need_a_fresh_membership`), which a request that
        signs out (`leaving`) does not need."""
        pid, key, member = self._credentials(values, address)
        with self.lock:
            stale = member and not leaving and self._recheck_due(pid, self.now(), RECHECK_GRACE_SECONDS)
        if stale:
            self._need_a_fresh_membership(pid, key)
            return self._credentials(values, address)
        return pid, key, member

    def _credentials(self, values: list[str], address: str) -> tuple[str, str, bool]:
        """(player id, session hash, whether the session lets its player in) for the session cookie values a request
        sent; 401 for none the server keeps. False is a session revoked with its player's membership (RFC-0004 §2.3):
        good for nothing but the logout that removes it, every other request is `403 not_member`. With the limits on,
        a request whose session is good always passes; only a failure counts against its address (by `rate_key`), and
        an address past its failures is `429 rate_limited_auth`."""
        now = self.now()
        key_of_address = rate_key(address)
        with self.lock:
            failed = len(set(values)) != 1
            found = None
            if not failed:
                key = _hash(values[0])
                found = self._session_of(key, now)
                if found is None and key in self.sessions:
                    del self.sessions[key]
                    self.lock.notify_all()
                    self._note_sessions()
                failed = found is None or self.players.get(found["player_id"]) is None
            if failed:
                if self.limits_on and values:
                    wait = self.auth_failures.retry_after(key_of_address, now)
                    if wait is not None:
                        raise PlayError(429, "rate_limited_auth", "驗證失敗太多次，請稍後再試。", retry_after=wait)
                    self.auth_failures.take(key_of_address, now)
                raise self._unauthenticated()
            pid = found["player_id"]
            player = self.players[pid]
            if found.get("revoked") or not player.get("member"):
                return pid, key, False
            if now > found["used"]:
                found["used"], self.sessions_used = now, True
            # written now and then alone, for all of them: often enough that a restart finds none idle that is not
            if self._sessions_due(now):
                self.sessions_written = now
                self._note_sessions()
            return pid, key, True

    @staticmethod
    def _unauthenticated() -> PlayError:
        return PlayError(401, "unauthenticated", "請先登入。", details={"login": LOGIN_PATH})

    def logout(self, session_hash: str, still=None) -> None:
        """End one session (RFC-0004 §2.3). It is over at once, whatever the disk says. When that cannot be written the
        answer is `503 logged_out_unsaved`, never a success: a restart before the write is made after all (every second:
        `tick`; and at the stop) would find the session again. `still` as `submit_turn` takes it: a page of another
        character ends nothing."""
        with self.lock:
            if still is not None:
                still()
            gone = self.sessions.pop(session_hash, None)
            self.lock.notify_all()                    # a stream of theirs ends
            if gone is None:
                return
            try:
                self._save_sessions()
            except Exception as failure:          # noqa: BLE001 - tried again
                self.log(f"a logout could not be recorded: {type(failure).__name__}")
                raise PlayError(503, "logged_out_unsaved", "你已登出，但伺服器暫時無法記錄，會自動重試。", retry_after=5) from None

    def _page_marks(self, pid: str, session_hash: str) -> dict:
        from .play_admin import character_mark
        return {"view": self._view_of(pid, session_hash), "character_generation": character_mark(pid, self.players[pid])}

    def session_view(self, pid: str, session_hash: str) -> dict:
        now = self.now()
        with self.lock:
            player = self.players[pid]
            return {"session": {"player_id": pid, "display_name": player.get("display_name") or "",
                                "csrf": self.csrf_for(session_hash), **self._page_marks(pid, session_hash),
                                "has_character": player.get("character") is not None,
                                "limits": self._limits_view(pid, now), "accepts": [*ACCEPTS, *([STAGING] if self.scenes else [])],
                                **({"presence": {"scenes": [code for code, _ in self.cfg.presence.scenes],
                                                 "names": self.cfg.presence.names}} if self.cfg.presence.enabled else {}),
                                "support": {"available": self.support is not None,
                                            "display_name": self.cfg.support.display_name}}}

    # ------------------------------------------------------------------ who may be seen in a scene (`play_presence`)

    def presence_of(self, asked: list[tuple[str, str]]) -> dict[str, tuple]:
        """For the presence hub, which this service knows nothing of: session hash -> (the zone their player is in, the
        character's name, the view, and with `play.loop` what they hold), for those of `asked` (player id, session hash) whose session still lets a member with
        a character in; the others are left out. It reads under the lock and changes nothing, not even when a session was
        used last."""
        out, hands = {}, {}
        with self.lock:
            now = self.now()
            world = self.world
            prior = self._prior_player() if self.cfg.loop else None
            layer = self._committed_world() if self.cfg.loop and world is not None else None
            for pid, key in asked:
                session, rec = self._session_of(key, now), self.players.get(pid)
                state = self.world.players.get(pid) if self.world is not None else None
                if session is None or session.get("revoked") or session.get("player_id") != pid or rec is None \
                        or not rec.get("member") or rec.get("character") is None or state is None:
                    continue
                try:
                    if self._under_reset(pid):
                        continue
                    # A staged save may already have installed its new player, which _untold would see.
                    state = prior if prior is not None and prior.player_id == pid else self._told_layer(pid, state)
                    if self.cfg.loop:
                        hands[key] = state, world.bag_reader(state, layer, prior)
                    out[key] = (state.zone_id, rec["character"]["name"], self._view_of(pid, key))
                except PlayError:                       # no layer to show until the correction is written
                    continue
                except Exception as failure:            # noqa: BLE001 - one player must not stop the hub
                    self.log(f"a presence snapshot failed: {type(failure).__name__}")
        for key, (state, read) in hands.items():
            try:
                road = world.on_the_road(state, layer, world.living_with_bag(state, layer, read()) if read else None)
                out[key] += ((road or {}).get("hand"),)
            except Exception as failure:                # noqa: BLE001 - leave out this player alone
                out.pop(key, None)
                self.log(f"a presence read failed: {type(failure).__name__}")
        return out

    # ------------------------------------------------------------------ the periodic work

    def _tick_loop(self) -> None:
        while not self._stop.wait(1.0):
            try:
                self.tick()
            except Exception as failure:          # noqa: BLE001 - one line, never the text
                self.log(f"the play API's periodic work failed: {type(failure).__name__}")

    def tick(self) -> None:
        """The periodic work: membership rechecks that are due (on threads of their own: Discord answering slowly
        never holds the rest), expired sessions and sign-ins, the world clock, announcements, support replies that
        never came, operator commands, and (hourly) the retention periods. Each piece is a job of its own (`_job`): one that
        fails holds up no other."""
        now = self.now()
        self._job("rechecks", self._start_rechecks)
        self._job("sessions", self._expire_sessions, now)
        self._job("support", self._expire_support, now)
        self._job("unsaved sessions", self._save_sessions_again)
        self._job("unsaved players", self._save_players_again)
        self._job("unwritten ends", self._retry_unwritten)
        with self.lock:
            if self.daily is not None:
                self._job("unsaved quota", self.daily.save)
        self._job("unfinished", self._finish_unfinished)
        self._job("queues", self._start_waiting)
        self._job("clock", self.advance_clock, now)
        self._job("announcements", self._sync_announcements, True)
        self._job("commands", lambda: self.inbox.run(self))
        self._job("usage", self.usage.tick, now)
        if now >= self.next_retention:
            self.next_retention = now + RETENTION_EVERY_SECONDS
            self._job("retention", self.sweep_retention, now)

    def _refused_by_the_provider(self, kind: str, seconds: float, a_minute: float) -> None:
        with self.lock:
            self._changes += 1                    # (what was reckoned of the waits holds no more)
            self.lock.notify_all()
        self.log(f"the model provider takes no more calls ({'texts' if kind == 'text' else f'{kind}s'}): none for {seconds:.0f} s"
                 + (f", then at most {a_minute:.0f} texts a minute" if kind == "text" and a_minute is not math.inf else ""))

    def _told_to_wait(self) -> None:
        """A turn that runs begins, or ends, to wait for that pace: its page is told (`turn_object`, `wait_stream`)."""
        with self.lock:
            self.lock.notify_all()

    def _job(self, name: str, fn, *args) -> None:
        """One piece of the periodic work. What it raises is logged by its type, once until it goes well or fails
        otherwise, not every second."""
        try:
            fn(*args)
        except Exception as failure:              # noqa: BLE001 - one line, never the text; the next tick tries again
            word = type(failure).__name__
            if self.failing.get(name) != word:
                self.failing[name] = word
                self.log(f"the play API's periodic work failed: {word} ({name})")
        else:
            self.failing.pop(name, None)

    def _expire_sessions(self, now: float) -> None:
        """Sessions and sign-ins past their time, and what the sliding windows need no more."""
        with self.lock:
            for k in [k for k, v in self.pending.items() if v["expires"] <= now]:
                del self.pending[k]
            for window in (self.replays, self.message_replays, self.turn_minute, self.support_minute, self.reads, self.characters, self.auth_failures,
                           self.callbacks, self.callbacks_all, self.travels, self.hunt_minute, self.loop_minute, self.fight_minute, self.name_failures, self.voids,
                           self.support_failures, self.refunds, self.support_refunds, self.consent_changes):
                window.prune(now)
            for pid in list(self.hunts):
                self._hunts_of(pid, now)
            self.hunt_paid = {pid: at for pid, at in self.hunt_paid.items() if now < at + HUNT_EVERY_SECONDS}
            stale = [k for k, s in self.sessions.items()
                     if now >= s["created"] + self.cfg.session_max_seconds
                     or now >= s["used"] + self.cfg.session_idle_seconds]
            for k in stale:
                del self.sessions[k]
            if stale:
                self.lock.notify_all()
                self._save_sessions()

    def _retry_unwritten(self) -> None:
        """The ends of turns that wait for the disk without a timer, and a world that waits to be opened again."""
        with self.lock:
            retry = self.world_down is not None and not self.closing and time.monotonic() >= self._reopen_after \
                and (self._reopen_thread is None or not self._reopen_thread.is_alive())
            untimed = bool(self.unwritten) and self._end_timer is None       # no thread for its timer at the time
        if untimed:
            self._retry_ends()
        if retry:
            self._start_reopen()

    def recheck_members(self) -> None:
        """Ask Discord again about every player who holds a session and whose recheck is due (RFC-0004 §2.3), and wait for
        it (`_start_rechecks`, which is what the periodic work does): one who is no member any more is marked so and loses
        every session. When Discord cannot be asked, the last answer stands until the next interval and the failure is
        logged (its type); after MAX_RECHECK_FAILURES in a row the player's sessions end (`401`: a new sign-in asks Discord
        again), so a membership gate never lapses silently."""
        with self.lock:
            self._start_rechecks()
            while self.recheckers and (self.rechecking or self._rechecks_waiting()):
                self.lock.wait(0.2)

    def _rechecks_waiting(self) -> list[str]:
        """(holding the lock) The players due whom nobody is asking about, those due the longest first."""
        now, holders = self.now(), {s["player_id"] for s in self.sessions.values() if not s.get("revoked")}
        return sorted((pid for pid in holders if pid not in self.rechecking and self._recheck_due(pid, now)),
                      key=lambda pid: (self.players[pid].get("next_check", 0), pid))

    def _start_rechecks(self) -> None:
        """As many threads as there is to ask, RECHECKS_AT_ONCE at most, whoever wants it asked: the
        periodic work, or a request whose player has waited too long. They alone ask Discord about members (a sign-in
        apart), never a request's own thread."""
        with self.lock:
            while not self.closing and self.recheckers < min(RECHECKS_AT_ONCE, len(self.rechecking) + len(self._rechecks_waiting())):
                self.recheckers += 1
                try:
                    threading.Thread(target=self._guarded, args=("recheck", self._recheck_work), name="seed-play-recheck",
                                     daemon=True).start()
                except RuntimeError as failure:       # no thread now: the next tick tries again
                    self.recheckers -= 1
                    self.log(f"the membership recheck could not start: {type(failure).__name__}")
                    return

    def _recheck_work(self) -> None:
        """One of those threads: a player after another until nobody is due, each once: one whose question failed in a way
        that left them due is for the next tick, never asked about again and again at once."""
        pid, over, asked = None, False, set()
        try:
            while True:
                with self.lock:
                    waiting = [] if self.closing else [one for one in self._rechecks_waiting() if one not in asked]
                    if not waiting:
                        self.recheckers, over = self.recheckers - 1, True
                        self.lock.notify_all()
                        return
                    pid, now = waiting[0], self.now()
                    self.rechecking.add(pid)
                    asked.add(pid)
                    user_id, due = self.players[pid]["discord_id"], self.players[pid].get("next_check", 0)
                self._guarded("recheck", self._ask_membership, pid, user_id, now, due)
                with self.lock:
                    self.rechecking.discard(pid)
                    self.lock.notify_all()
        finally:
            if not over:
                with self.lock:
                    self.recheckers -= 1
                    self.rechecking.discard(pid)
                    self.lock.notify_all()

    def _recheck_due(self, pid: str, now: float, late: float = 0.0) -> bool:
        """(holding the lock) Whether the player's membership is to be asked for again: `late` seconds ago already."""
        rec = self.players.get(pid)
        return rec is not None and bool(rec.get("member")) and now >= min(rec.get("next_check", 0) + late, self._member_until(rec))

    def _need_a_fresh_membership(self, pid: str, key: str) -> None:
        """(before a request of the player goes on; never holding the lock) What is known of their membership is never older
        than its interval and the time one question may take (RECHECK_GRACE_SECONDS), however far behind the periodic work
        is: that is the longest a player who left keeps their sessions (RFC-0004 §2.3), whoever else is due. Past it the
        request waits a moment for the answer, and is `503 server_busy` when none came: it is taken again once Discord
        said something, or could not be asked, which counts as it does for the periodic work (`_ask_membership`)."""
        until = time.monotonic() + RECHECK_WAIT_SECONDS
        with self.lock:
            self._start_rechecks()
            while key in self.sessions and self._recheck_due(pid, self.now(), RECHECK_GRACE_SECONDS):
                left = until - time.monotonic()
                if left <= 0 or self.closing:
                    raise PlayError(503, "server_busy", "正在確認你的成員資格，請稍後再試。", retry_after=2)
                self.lock.wait(min(0.2, left))

    def _member_until(self, rec: dict) -> float:
        """(holding the lock) The end of what Discord last said of a player being a member, which nothing puts off but its
        saying so again (RFC-0004 §2.3): MAX_RECHECK_FAILURES intervals."""
        return rec.get("member_seen", 0) + MAX_RECHECK_FAILURES * self.cfg.member_recheck_seconds

    def _ask_membership(self, pid: str, user_id: str, now: float, due: float) -> None:
        """Ask Discord about one player and keep what it says. `due` is the check that was due when it was asked: when that is
        another by now the player signed in meanwhile, which asked too and later, and this answer is of before."""
        try:
            member, failed = self.discord.guild_member(user_id), None
        except Exception as failure:              # noqa: BLE001 - not answered: the last answer stands, for a while
            member, failed = None, type(failure).__name__
            self.log(f"a membership recheck failed: {failed}")
        with self.lock:
            rec, interval = self.players[pid], self.cfg.member_recheck_seconds
            if rec.get("next_check", 0) != due or self._shut:         # (after the stop the next start asks)
                return
            if failed is not None:
                until = self._member_until(rec)
                rec["recheck_failures"] = rec.get("recheck_failures", 0) + 1
                # from when it was due, so four of these are four intervals; when that is long ago (a server was off), from
                # now, but never past the end of what was last known
                following = (due if now < due + interval else now) + interval
                self._member_answer_due(rec, min(following, until))
                if rec["recheck_failures"] >= MAX_RECHECK_FAILURES or now >= until:
                    rec["recheck_failures"] = MAX_RECHECK_FAILURES
                    for k in [k for k, s in self.sessions.items() if s.get("player_id") == pid and not s.get("revoked")]:
                        del self.sessions[k]
                    self.lock.notify_all()
                    self.log("a player's sessions ended: their membership could not be checked for "
                             f"{MAX_RECHECK_FAILURES} intervals")
                    try:                          # (each file is written though the other cannot be)
                        self._save_sessions()
                        rec["recheck_failures"] = 0
                    finally:
                        self._save_players()
                else:
                    self._save_players()
            elif member is None:
                self._mark_not_member(pid, now)
            else:
                rec["member_seen"], rec["recheck_failures"] = now, 0
                self._member_answer_due(rec, now + interval)
                if member.display_name:
                    rec["display_name"] = member.display_name
                self._save_players()

    def advance_clock(self, now: float | None = None) -> None:
        """Move the world clock by `world_clock_minutes` for every `world_clock_seconds` that passed (RFC-0003: the
        server moves the one world clock)."""
        now = self.now() if now is None else now
        step = self.cfg.world_clock_seconds
        if now < self.next_clock:
            return
        ticks = int((now - self.next_clock) // step) + 1
        self.next_clock += ticks * step
        minutes = ticks * self.cfg.world_clock_minutes
        with self.lock:
            world = self.world if not self.closing and self.world_down is None else None
        if minutes and world is not None:
            try:
                world.advance_clock(minutes)
            except WorldNeedsReopen as failure:
                if world is self.world:           # (another by now: this one was closed meanwhile, and says no more than that)
                    self._world_failed(failure)
            except Exception as failure:          # noqa: BLE001 - not written (the world says so): those minutes
                self.log(f"the world clock could not be moved: {type(failure).__name__}")   # are not tried again
            except BaseException:
                if world is self.world and world.needs_reopen is not None:     # an interrupt the world could not judge its write by
                    self._world_failed(WorldNeedsReopen(world.needs_reopen))
                raise

    # ------------------------------------------------------------------ characters (RFC-0004 §2.4)

    def character_view(self, pid: str) -> dict:
        with self.lock:
            character = self.players[pid].get("character")
        if character is None:
            raise PlayError(404, "no_character", "你還沒有角色。")
        return {"character": self._character_object(character)}

    @staticmethod
    def _character_object(character: dict) -> dict:
        return {"name": character["name"], "appearance": character.get("appearance") or "",
                "created_at": rfc3339(character.get("created_at"))}

    def _hold(self, pid: str) -> None:
        """(holding the lock) Keep a player still for a change of theirs outside the lock: refused while a turn of theirs
        is in progress (409 `turn_in_progress`), or another change or a retention sweep's trim holds them (503
        `server_busy`: sent again, it goes through); `_let_go` ends it."""
        active = self._active(pid)
        if active is not None:
            raise PlayError(409, "turn_in_progress", "你還有進行中的回合。", details={"turn_id": active.id})
        if pid in self.busy or pid in self.trimming:  # another change, or a retention sweep writing their layer
            raise PlayError(503, "server_busy", "正在處理你的另一個請求，請稍後再試。", retry_after=1)
        if self.closing:                          # a stop waits for the changes under way and lets no new one start
            raise busy("maintenance", "伺服器正在停止，請稍後再試。")
        if self.world_down is not None:
            raise busy("maintenance", WORLD_REOPENING, REOPEN_RETRY_SECONDS)
        self.busy.add(pid)

    def _let_go(self, pid: str) -> None:
        with self.lock:
            self.busy.discard(pid)
            self.lock.notify_all()

    def make_character(self, pid: str, body: dict, session_hash: str, still=None) -> dict:
        """`POST /play/v1/character`: `{"character": ..., "view": ..., "character_generation": ...}`. A character made ends the view the request was sent
        with, so its answer says the session's view after it (RFC-0004 §2.17): the one of the character it
        tells, read as that is written, whatever becomes of it later."""
        return self.create_character(pid, body, still, session_hash)

    def create_character(self, pid: str, body: dict, still=None, session_hash: str | None = None) -> dict:
        """`still` (as `submit_turn` takes it): asked where the character is made, under the locks a reset takes too."""
        name, appearance = body.get("name"), body.get("appearance", "")
        if not isinstance(name, str) or not isinstance(appearance, str) or set(body) - {"name", "appearance"}:
            raise PlayError(400, "bad_request", "name 必填且為文字；appearance 為文字。")
        with self.names_lock:
            with self.lock:
                if still is not None:
                    still()
                # (a character the world does not hold, of a backup taken while it was made, is made anew)
                if self.players[pid].get("character") is not None and (pid in self.world.players or pid in self.world.removing):
                    raise PlayError(409, "character_exists", "你已經有角色了。")
                if self.paused:                   # a backup is taken then: the character would be in a part of it alone
                    raise PlayError(503, "world_paused", "世界暫停中（維護），請稍後再試。")
                # RFC-0004 §2.4: what a failure tells (a name used, reserved) is probed at most this fast
                wait = self.name_failures.retry_after(pid, self.now())
                if wait is not None:
                    raise PlayError(429, "rate_limited", "建立角色失敗太多次，請稍後再試。", retry_after=wait)
            try:
                return self._create_character(pid, name, appearance, session_hash)
            except PlayError as failure:
                if failure.code in ("invalid_name", "name_taken"):
                    with self.lock:
                        self.name_failures.take(pid, self.now())
                raise

    def _create_character(self, pid: str, name: str, appearance: str, session_hash: str | None = None) -> dict:
        """(holding `names_lock`) The checks and the creation of `create_character`, past the failure cap."""
        name = normal_name(name)
        folded = fold_name(name)                  # (as the world compares its players': one rule for reserved and taken)
        if name_problem(name) is not None or len(folded) < MIN_NAME_CHARS:      # (two may fold into one)
            raise PlayError(422, "invalid_name", "角色名稱不符合規則。", details={"reason": "format"})
        if folded in self.reserved:
            raise PlayError(422, "invalid_name", "這個名稱不能使用。", details={"reason": "reserved"})
        text = ""
        if appearance.strip():
            text = plain_text(appearance, max_chars=APPEARANCE_MAX, newlines=False)
            if text is None:
                raise PlayError(400, "bad_request", f"appearance 最多 {APPEARANCE_MAX} 字元的純文字。")
        now = self.now()
        with self.lock:
            taken = {fold_name(p["character"]["name"]) for q, p in self.players.items() if q != pid and p.get("character")}
            if folded in taken or any(fold_name(s.name) == folded for p, s in list(self.world.players.items()) if p != pid):
                raise PlayError(409, "name_taken", "這個名稱已經有人使用。")
            if self.limits_on:
                wait = self.characters.retry_after(pid, now)
                if wait is not None:
                    raise PlayError(429, "rate_limited", "建立角色太頻繁，請稍後再試。", retry_after=wait)
            self._hold(pid)
        character = {"name": name, "appearance": text, "created_at": now, "view": secrets.token_urlsafe(24),
                     **({"learned": []} if self.cfg.loop else {})}
        try:
            try:
                with self.lock:                        # what is left of one before goes first: a reset or a creation that
                    left = pid in self.world.players or pid in self.world.removing \
                        or self.players[pid].get("character") is not None \
                        or any(self._begun(pid, kind) is not None for kind in ("create", "reset"))
                if left:                               # stopped, or a character the world does not hold (of a backup)
                    self._take_out(pid)
                if len(self.world.players) + len(self.world.removing) >= MAX_PLAYERS:
                    raise PlayError(503, "world_full", "這個世界的人數已滿，暫時不能建立新角色。", retry_after=60)
                with self.lock:
                    self._begin_work(pid, "create")
                self.world.add_player(pid, name, self.start_zone)
                with self.lock:                        # nobody plays one the next start would not know
                    self._end_work(pid, "create", character=character, view=character["view"])
                    if self.limits_on:
                        self.characters.take(pid, now)
                    return {"character": self._character_object(character),
                            **({} if session_hash is None else self._page_marks(pid, session_hash))}
            except BaseException as failure:
                self._undo_creation(pid)
                if isinstance(failure, PlayError) or not isinstance(failure, Exception):
                    raise
                if isinstance(failure, WorldNeedsReopen):
                    raise self._reopen_error(failure) from None
                if isinstance(failure, PlayerRemoving):
                    raise self._being_reset() from None
                if isinstance(failure, PlayerFileUnknown):
                    raise self._layer_unknown() from None
                if type(failure) is SharedWorldError:       # (what it says of a name; its kinds say other things)
                    raise PlayError(409, "name_taken", "這個名稱已經有人使用。") from None
                raise self._character_not_kept(failure) from None
        finally:
            self._let_go(pid)

    def _undo_creation(self, pid: str) -> None:
        """A creation that failed: what there is of it goes, so the name is anybody's. What cannot be done now is noted
        (`_begun`), and done once the world was opened again, by the periodic work or by the next start."""
        with self.lock:
            if self._begun(pid, "create") is None:
                return
        try:
            self._take_out(pid)
        except WorldNeedsReopen as failure:
            self._world_failed(failure)
        except Exception:                         # noqa: BLE001 - as above; it is said where it stopped
            pass

    def _take_out(self, pid: str, never_made: bool = False) -> None:
        """(holding `names_lock` and the player, `busy`) Whatever the world and the service hold of the player's character goes: a
        reset, or a creation that was not done (`never_made`: one nobody noted, `_owed`), which never was a character and is
        noted in no log. Raises what a step
        raises; noted until all of it is done, so what is left is done by whoever comes next."""
        try:
            self._steps[pid] = "players"
            with self.lock:
                rec = self.players[pid]
                if never_made:
                    self._begin_work(pid, "create")
                elif rec.get("character") is not None or self._begun(pid, "create") is None:
                    self._begin_work(pid, "reset", **({} if rec.get("character") is None else
                                                      {"character": None, "view": secrets.token_urlsafe(24)}))
            self._steps[pid] = "world"
            if pid in self.world.players or pid in self.world.removing:
                self.world.remove_player(pid, records=self._forget_character)
            else:
                self._forget_character(pid)
            self._steps[pid] = "players"
            with self.lock:
                self._end_work(pid, "reset", "create")
        except Exception as failure:
            with self.lock:
                half = self._begun(pid, "reset") is None and (never_made or self._begun(pid, "create") is not None)
                self._stopped(pid, "create" if half else "reset", self._steps[pid], failure)
            raise
        finally:
            self._steps.pop(pid, None)

    def _character_not_kept(self, failure: Exception) -> PlayError:
        self.log(f"a character could not be recorded: {type(failure).__name__}")
        return PlayError(503, "server_busy", "暫時無法記錄你的角色，沒有建立，請稍後再試。", retry_after=5)

    def reset_character(self, pid: str, still=None) -> None:
        """An operator's reset of a player's character (RFC-0004 §2.4: not offered to players): the world marks their
        player file as being removed, then what the service keeps of the character goes (`_forget_character`), then the
        world lets go of their commit mark and their file, and they may create a character again. The mark comes first and
        the records before the world's, so wherever a stop comes the next start passes over the player in its rollback
        check and does the rest (`SharedWorld.open`'s `finish_removal`). Before all of that the player's record says that it
        is begun, and that they have no character (`_take_out`): what is not done is gone on with (`_finish_unfinished`); the
        command given again does it too. As a deletion
        does, it first takes no new turn of theirs and waits for the one in progress to end (`_stop_for`): a player who
        keeps sending turns cannot put it off. PlayError 500 `reset_incomplete` when a step could not be done. `still`: as
        `_stop_for` takes it."""
        self._stop_for(pid, "reset", still)
        with self.names_lock:
            try:
                try:
                    with self.lock:
                        self.blocks.look()
                except Exception as failure:
                    with self.lock:
                        if self._begun(pid, "reset") or self._begun(pid, "create"):
                            raise
                    self.log(f"a reset was not begun: whom players blocked cannot be read ({type(failure).__name__})")
                    raise NotStarted(500, "reset_incomplete", "重置沒有開始，角色沒有變：play/blocks.json 讀不到。請修好或移走它，再執行一次 reset。") from None
                self._take_out(pid)
            except NotStarted:
                raise
            except PlayerBusy:
                raise PlayError(409, "turn_in_progress", "這位玩家還有進行中的回合。") from None
            except Exception as failure:          # noqa: BLE001 - never reported as done
                if isinstance(failure, WorldNeedsReopen):
                    self._world_failed(failure)
                with self.lock:
                    work = self._begun(pid, "reset") or self._begun(pid, "create")
                error = NotStarted if work is None else PlayError
                raise error(500, "reset_incomplete", f"重置沒有完成（players：{_word_of(failure)}），什麼都還沒有改變，請處理後再執行"
                                "一次 reset。" if work is None else f"重置沒有完成（{work.get('step')}：{_word_of(failure)}）。伺服器會自己"
                                "再試，也可以處理後再執行一次 reset；重新啟動伺服器也會把它做完。") from None
            finally:
                self._let_go(pid)

    def _forget_character(self, pid: str) -> None:
        """What the service keeps of a character being reset goes, each step written before the next: their turn records
        (with them the `client_turn_id`s they were matched by, and what the start's rollback check compares with the
        world), a turn record a start could not read included; the character in players.json (gone already, but for a removal
        an earlier version began); and the reset is noted in
        the erasure log, unless it is of a creation that was not done. Called by the world between marking the player's file and dropping their commit mark (it holds
        its lock: the service lock is taken inside it, LOCK ORDER), by the command or by an open that finds the mark;
        done twice it changes nothing more. What their turns counted today stays counted (settled first, for a start would
        give back a count without a record). Raises what a write raises: the removal then waits for the next try, and what is
        on the disk still is in memory too (`_as_it_was`), so that try writes it and does not pass it over."""
        with self.lock:
            self._steps[pid] = "quota"
            if self.daily is not None:
                self.daily.close(pid, ("turns",))
            self._steps[pid] = "turns"
            with _as_it_was((self.withheld, pid)):
                self.withheld.pop(pid, None)
                self._forget_turns(pid, reset=True)
            self._steps[pid] = "temporary files"
            self._sweep_temps_now()
            self._steps[pid] = "blocks"
            self.unreadable = [held for held in self.unreadable if held[0] != f"turns/{pid}.json"]
            self.hunts.pop(pid, None)
            self.hunt_paid.pop(pid, None)
            self.blocks.forget(pid)
            self._steps[pid] = "players"
            rec = self.players.get(pid)
            if rec is not None and rec.get("character") is not None:
                with _as_it_was((rec, "character"), (rec, "view")):
                    rec["character"], rec["view"] = None, secrets.token_urlsafe(24)
                    self._save_players()
            work, never_was = self._begun(pid, "reset"), self._begun(pid, "create") is not None
        if work is not None or not never_was:
            self._steps[pid] = "erasure log"
            self._note_erasure(pid, "reset", work and work["id"])
        self._steps[pid] = "world"

    def _forget_turns(self, pid: str, *, reset: bool = False) -> int:
        """(holding the lock) Every turn record of the player goes; how many. All of them stay when that cannot be written."""
        turns = self.turns.get(pid, [])
        with _as_it_was((self.turns, pid), (self.earlier, pid), (self.sent, pid)):
            if reset:
                self.sent.pop(pid, None)
            else:
                self.sent[pid] = self._sent_with(pid, turns, [])
            self.turns[pid] = []
            self.earlier.pop(pid, None)
            self._write_turns(pid)
        for turn in turns:
            self.turn_index.pop(turn.id, None)
        return len(turns)

    def _note_erasure(self, pid: str, kind: str, operation: str | None = None) -> None:
        """Note a completed deletion (`delete`), character reset (`reset`) or a consent to data collection withdrawn
        (`withdraw`, RFC-0004 §2.18) in `play.erasure_log`, the record kept outside <data> and its backups (RFC-0004
        §2.5, §2.12): one JSON line of the player id, the kind and the time, appended and flushed to the disk (a file
        made here is the server user's alone). Nothing is noted without the setting. OSError when it cannot be
        written: the caller reports the work as not done, to be given again. The generation goes up first, in both
        places: once the line is there, every <data> of before it is told for an older one, wherever a stop comes. One
        line at a time, whoever writes it (`erasure_lock`): what a failed write takes back is its own. The time is
        that of now, when it is done: a backup made while it was under way may hold what went after that file was copied, and is
        to have it done again. `operation`: the id of what is noted (`_begun`), which the line says too; a log that has it says
        that the stop came right after the line, and takes no second one. Two of one player are two, in one second too. Only a whole
        line says anything: one a stop cut goes first (`_mend_erasures`).
        What a rollback does again has its line already, with the time it was asked for (`_redoing`; `_reset_since`, for a
        reset the backup was in the middle of, which the open of the world finishes): one of today would have a newer
        backup, put back later, lose what the player did since."""
        if self._redoing is not None or kind == "reset" and pid in self._reset_since:
            return
        if self.cfg.erasure_log is not None:
            with self.erasure_lock:
                self._raise_generation()
                self._mend_erasures()
                if operation is not None and self._is_noted(operation):
                    return
                self._append_erasure({"player_id": pid, "kind": kind, "at": rfc3339(self.now()),
                                      **({} if operation is None else {"operation": operation})})

    def _erasure_lines(self):
        """Read one bounded record at a time, ignoring only a torn last write."""
        try:
            fd = self.outside.open("", os.O_RDONLY)
        except FileNotFoundError:
            return
        with os.fdopen(fd, "rb") as handle:
            while raw := handle.readline(MAX_ERASURE_LINE + 1):
                if len(raw) > MAX_ERASURE_LINE:
                    raise StoreError("play.erasure_log holds a line larger than 64 KiB")
                if not raw.endswith(b"\n") and _end_of_erasures(raw)[1] == "cut":
                    self._say_cut()
                    return
                yield raw

    def _is_noted(self, operation: str) -> bool:
        """(holding `erasure_lock`, the log mended) Whether a whole line of `play.erasure_log` is this operation's."""
        for line in self._erasure_lines():
            if operation.encode("ascii") in line:
                with contextlib.suppress(ValueError):
                    if _erasure(line)[3] == operation:
                        return True
        return False

    def _mend_erasures(self) -> None:
        """(holding `erasure_lock`) The end of `play.erasure_log` as a write that was stopped left it: a line that is whole gets its
        line feed, and one that was cut goes, for its work is not done and has its line written anew. What this server never
        wrote stays where it is, there and in the middle, and a restore refuses it. All that is there is on the disk then: whoever
        wrote it may have ended before it was."""
        try:
            fd = self.outside.open("", os.O_RDWR | os.O_APPEND)
        except FileNotFoundError:
            return
        try:
            size = os.lseek(fd, 0, os.SEEK_END)
            start = max(0, size - 64 * 1024)      # (far more than a line)
            os.lseek(fd, start, os.SEEK_SET)
            held = b""
            while more := os.read(fd, 64 * 1024 + 1 - len(held)):
                held += more
            end, what = _end_of_erasures(held) if not start or b"\n" in held else (b"", "")
            if what == "whole":
                _write_whole(fd, b"\n")
            elif what == "cut":
                os.ftruncate(fd, size - len(end))
                self._say_cut()
            os.fsync(fd)
            self.outside.sync()
        finally:
            os.close(fd)

    def _say_cut(self) -> None:
        if not self._said_cut:
            self._said_cut = True
            self.log("the last line of play.erasure_log was cut short by a stop: it is no record, and what it was to note was not told "
                     "as done")

    def _append_erasure(self, entry: dict) -> None:
        """(holding `erasure_lock`) One line at the end of `play.erasure_log`, whole and on the disk, or none of it."""
        line = json.dumps(entry, ensure_ascii=True) + "\n"
        fd = self.outside.open("", os.O_RDWR | os.O_APPEND | os.O_CREAT)
        try:
            size = os.lseek(fd, 0, os.SEEK_END)
            if size and (os.lseek(fd, size - 1, os.SEEK_SET), os.read(fd, 1))[1] != b"\n":
                line = "\n" + line                # what somebody else left there: this one is not to be lost with it
            try:
                _write_whole(fd, line.encode("ascii"))
                os.fsync(fd)
                if not size:                      # it may have been made just now: its name too
                    self.outside.sync()
            except BaseException:
                with contextlib.suppress(OSError):
                    os.ftruncate(fd, size)        # no half of a line stays (the next would run into it)
                raise
        finally:
            os.close(fd)

    def _erasures_since(self, since: float) -> list[tuple[int, str, str, float]]:
        """(line of the log, player id, kind, time) of each deletion, reset and consent withdrawn `play.erasure_log` noted at
        `since` or later, in order: what a manual rollback does again. A consent withdrawn has one line a player a day
        (`set_consent`), so the lines of the whole day of `since` count for it: a later withdrawal of that day left no line
        of its own (and a consent given anew before the backup is asked for again, never taken for given). The last line, when a stop
        cut it, is none, and is passed over. StoreError when the log cannot be read or holds a
        line that is not one."""
        out = []
        try:
            for number, raw in enumerate(self._erasure_lines(), 1):
                try:
                    pid, kind, at, _ = _erasure(raw)
                except ValueError:
                    raise StoreError(f"play.erasure_log line {number} is not a deletion, a reset or a consent withdrawn "
                                     "this server noted") from None
                if at >= since or kind == "withdraw" and rfc3339(at)[:10] == rfc3339(since)[:10]:
                    out.append((number, pid, kind, at))
        except OSError as failure:
            raise StoreError(f"play.erasure_log cannot be read ({failure.strerror or type(failure).__name__})") from None
        return out

    @staticmethod
    def _restore_step(what: str, do):
        try:
            return do()
        except OSError as failure:
            raise StoreError(f"after the rollback, {what} ({failure.strerror or type(failure).__name__}): put it "
                             "right and start with --after-restore again") from None

    def _mark_restore(self, since: float) -> None:
        """(at a start with --after-restore, before the world is opened and anything is written) RESTORE: no other start
        goes on until `_after_restore` has done all of its work (`_need_no_restore_under_way`)."""
        self._restore_step(f"<data>/{PLAY_DIR}/{RESTORE} could not be written",
                           lambda: self.files.write(RESTORE, {"since": rfc3339(since)}))

    def _after_restore(self, since: float) -> None:
        """(at a start, before listening: RFC-0004 §2.5) What a manual rollback needs once the backup that began at
        `since` was put back: every session goes (each player signs in again, their membership checked again), the
        operator commands put back are dropped (a command not taken when the backup was made is never carried out),
        and every deletion, character reset and consent withdrawn the erasure log noted at `since` or later is done
        again (a deletion may be done again; a player put back without a record is passed over; a consent put back as
        given is declined again, RFC-0004 §2.18). A step that cannot be done stops the start (StoreError): the operator
        fixes it and starts with the same option again. RESTORE is there from before the world was opened
        (`_mark_restore`) until after the last step, wherever it stops, and no other start goes on meanwhile (`_need_no_restore_under_way`);
        RESTORED, written before it goes, says which restore was done whole (`_restore_wanted`). What is done again keeps the
        time it was done at first (`_redoing`), and adds no line to the log. The time counts to
        the second, as the erasure log and RESTORE keep theirs: a deletion in the second the backup began is done again."""
        begun, since, step = since, parse_rfc3339(rfc3339(since)), self._restore_step
        with self.lock:
            dropped = len(self.sessions)
            self.sessions = {}
            step("the sessions could not be ended", self._save_sessions)
        from .play_admin import drop_commands
        commands = step("the operator commands put back with the backup could not all be dropped; they are below "
                        f"<data>/{PLAY_DIR}/admin, which must be readable and writable", lambda: drop_commands(self.root))
        redone = 0
        for line, pid, kind, at in self._erasures_since(since):
            if pid not in self.players:
                continue
            self._redoing = at
            try:
                if kind == "withdraw":
                    self._withdraw_again(pid)
                elif kind == "delete":
                    self.delete_actions(pid)
                elif self.players[pid].get("character") is not None or pid in self.world.players \
                        or pid in self.world.removing or self.turns.get(pid):
                    self.reset_character(pid)
            except PlayError as failure:
                raise StoreError(f"after the rollback, the {kind} on line {line} of play.erasure_log could not be done "
                                 f"again ({failure.code}): fix it and start with --after-restore again") from None
            finally:
                self._redoing = None
            redone += 1
        for pid in sorted(self.world.removing):   # begun before the backup and noted nowhere: finished now, and noted as any
            with contextlib.suppress(PlayError):
                self.reset_character(pid)
        self._finish_unfinished()                 # (and what the backup's own records say was begun)
        if self.world.removing or any(rec.get("unfinished") for rec in self.players.values()):
            raise StoreError("after the rollback, a reset, a deletion or a character the backup was in the middle of could not be "
                             f"finished (something of a player below <data>/{PLAY_DIR} could not be written or removed; the log says "
                             "what went wrong): put it right and start with --after-restore again")
        self._reset_since = frozenset()
        step(f"<data>/{PLAY_DIR}/{RESTORED} could not be written", lambda: self.files.write(RESTORED, {"since": rfc3339(begun)}))
        step(f"all was done but <data>/{PLAY_DIR}/{RESTORE} could not be removed", lambda: self.files.remove(RESTORE))
        self.log(f"after a rollback: {dropped} session(s) ended, {commands} operator command(s) put back dropped, "
                 f"{redone} deletion(s), reset(s) and consent withdrawal(s) done again")

    def _withdraw_again(self, pid: str) -> None:
        """(after a rollback) A consent the erasure log says was withdrawn after the backup, put back as given: it is
        declined again, at the version the player had answered (`PlayError consent_incomplete` when players.json
        cannot be written)."""
        with self.lock:
            rec = self.players[pid]
            before = rec.get("consent")
            if isinstance(before, dict) and before.get("collect") is True:
                rec["consent"] = dict(before, collect=False, at=self._redoing or self.now())
                try:
                    self._save_players()
                except Exception as failure:      # noqa: BLE001 - the start stops, naming the player
                    rec["consent"] = before
                    raise PlayError(500, "consent_incomplete", f"players.json: {type(failure).__name__}") from None

    # ------------------------------------------------------------------ state (RFC-0004 §2.4)

    def _state_of(self, pid: str) -> dict:
        """A player's state as `/me` and a committed turn give it, from their player layer (RFC-0004 §2.4). `quests`
        are the player's own quests: the shared world's player layer keeps no quest state, so it is [] (the zone's
        quests are the opening's, `/me.opening.quests`, never listed as the player's)."""
        return self._state_from(self.world.players[pid])

    def _state_from(self, state: PlayerState) -> dict:
        """`_state_of` of the player layer given: the world's now, or the one a turn's commit is about to write
        (`_commit_check`)."""
        zone = self.zones[state.zone_id]
        # RFC-0004 §2.4: a flag is its id and the zone that declares it (two zones may hold a private flag of one name)
        flags = [{"id": f, "zone": zid} for zid, names in sorted(state.personal_flags.items()) for f in sorted(names)]
        # `state_version` counts the committed turns and the moves (a travel, an operator's move) alike: a turn's result
        # that arrives after a move is older than the `/me` read after it
        return {"state_version": state.state_version, "location": {"zone": state.zone_id, "label": zone.name},
                "quests": [], "flags": flags}

    def _committed_world(self):
        """(holding the lock) The world layer as committed, whole and of one moment (the world replaces its layer, and never
        changes one). While a turn is being saved the layer the world has in hand is one that may yet be taken back:
        then it is the one from before that save (`before_save`), which the commit check was asked under. The world is not
        asked for it, for that would wait for the save, and nobody waits for somebody else's disk."""
        return self.world.layer if self.before_save is None else self.before_save[1]

    def _prior_player(self):
        return self.before_save[2] if self.before_save is not None else None

    @contextlib.contextmanager
    def _with_bag(self, pid: str, *, hunt=False, still=None):
        """Like 'with self.lock' for actions which need the prospective bag.
        Do the search before taking quota or reserving anything. A changed
        snapshot requires a fresh read; all action checks still run under lock."""
        for _ in range(3):
            with self.lock:
                if hunt:
                    self._may_hunt(pid, still)
                world = self.world
                player = world.players.get(pid)
                layer, prior = self._committed_world(), self._prior_player()
                state = self._shown_layer(pid) if hunt else player
                read = world.bag_reader(state, layer, prior) if state is not None else None
                if read is None:
                    yield state, layer, None
                    return
            bag = read()
            with self.lock:
                if self.world is not world:
                    continue
                layer = self._committed_world()
                if (world.players.get(pid) is player and self._prior_player() is prior
                        and world.current_reader(state, layer, read)
                        and (not hunt or self._shown_layer(pid).state_version == state.state_version)):
                    if hunt:
                        self._may_hunt(pid, still)
                    yield state, layer, world.living_with_bag(state, layer, bag)
                    return
        raise self._layer_unknown()

    def _save_over(self, turn: Turn) -> None:
        """(never holding the service lock) The world has written the turn, or put back what was before it."""
        with self.lock:
            if self.before_save is not None and self.before_save[0] is turn:
                self.before_save = None

    def _held(self, state: PlayerState, layer, zone_id: str | None = None) -> frozenset:
        """The flags that hold for a player, as a quest or an NPC card of a zone names them (`_declared_flags`; the zone they
        are in, unless `zone_id` says another): the ids of that zone's, the world's and their own, and
        `<owner zone>/<flag>` of the shared ones. `layer` is the world's as committed (`_committed_world`), one for the
        whole of an answer."""
        zone_id = zone_id or state.zone_id
        return frozenset(layer.world_flags.get(zone_id, ())) | frozenset(state.personal_flags.get(zone_id, ())) \
            | frozenset(layer.shared_flags) | frozenset(state.shared_flags)

    def _travel_view(self, state: PlayerState) -> dict:
        """`/me.travel`: the zones a player has been to, the first zone after the furthest of them that is not closed (in
        the pack's zone order: zone ids sorted; `play.travel.closed_zones`), and those open to all
        (`play.travel.open_zones`), without the one they are in. One they come to past their own way says `direct`: it
        does not count for how far they have come, before or after they were there (`PlayerState.direct`), until they
        have come that far and go there again; and once it is closed it is not listed, though they were there. Nor is one
        open to all, or one they were let in to while it was, their next while the zones before it are closed: those would be
        passed over for good. One a step away from where they are says `near`, where the pack says which are (`near_of`)."""
        current, visited = state.zone_id, [z for z in state.visited if z in self.zones]
        own = {z for z in visited if z not in state.direct}
        open_ = {z for z in (*visited, *self.direct_zones) if z not in self.closed_zones}
        furthest = max(map(self.zone_order.index, own), default=-1)
        own |= open_.intersection(self.zone_order[:furthest + 1])          # behind them: nothing it could open
        later = self.zone_order[furthest + 1:]
        following = next((z for z in later if z not in self.closed_zones), None)
        if following is not None and (following == later[0] or following not in self.direct_zones
                                      and following not in state.direct):
            own.add(following)
        return {"current": current,
                "destinations": [{"zone_id": z, "name": self._zone_name[z], "visited": z in visited,
                                  **({} if z in own else {"direct": True}), **({"near": True} if z in self._near[current] else {})}
                                 for z in self.zone_order if (z in own or z in open_) and z != current]}

    def _known_layer(self, pid: str) -> None:
        """(never holding the service lock: it takes the world lock) 503 `server_busy` while the player's file could not
        be read back after a write that failed (RFC-0004 §2.4: a move, a retention sweep's trim): it is read again here,
        and until it can be nothing is said of where the player is, and nothing of theirs is written, from memory."""
        if not self.world.settle_player(pid):
            raise self._layer_unknown()

    def _untold(self, pid: str) -> Turn | None:
        """(holding the lock) The player's last committed turn while its record does not say so: the world committed it,
        and its end is not written yet (`_end`: its thread has not come to it, the disk refuses it, a start or a reopen
        found it) or a correction of a turn told voided is not. None when every turn the player layer holds is told."""
        state = self.world.players.get(pid)
        if state is None or state.commit is None:
            return None
        return next((t for t in reversed(self.turns.get(pid, []))
                     if t.rec.get("commit_mark") == state.commit and t.status != "committed"), None)

    def _told_layer(self, pid: str, state: PlayerState) -> PlayerState:
        """(holding the lock) The player layer `state` as the turn records on the disk have it, which is what `/me` says
        (RFC-0004 §2.4, §2.5): the world's, but without a committed turn that is not told yet (`_untold`), so the state
        and the turn that made it are told together, and nothing told is taken back by a stop. What the turn changed is
        put back from the layer before it (the file's rollback copy). A player who moved on from such a turn (it had
        been told voided) has no state without it that a version was ever given to: 503 `server_busy` until the
        correction is written."""
        if self._untold(pid) is None:
            return state
        before = state.previous
        if before is None or before["zone"] != state.zone_id or before["state_version"] + 1 != state.state_version:
            raise self._layer_unknown()
        return replace(state, living=before.get("living", {}), visited=before["visited"], direct=before.get("direct", []), opening=before["opening"],
                       state_version=before["state_version"],
                       personal_flags={zid: set(flags) for zid, flags in before["personal_flags"].items()},
                       shared_flags=set(before["shared_flags"]), met_npcs=before.get("met_npcs", {}))

    def _shown_layer(self, pid: str) -> PlayerState:
        """(holding the lock, `_known_layer` asked first) The one player layer that everything a player is shown of
        themselves is made of (`/me`, `/npcs`, `here`): a reset under way first, whatever of the character is gone already
        (503), then whether there is a character (404), then what is told of it (`_told_layer`). It is looked up once: a
        reset takes it out under the world's lock alone."""
        state = self.world.players.get(pid)
        if self._under_reset(pid):
            raise self._being_reset()
        if self.players[pid].get("character") is None or state is None:
            raise PlayError(404, "no_character", "你還沒有角色。")
        return self._told_layer(pid, state)

    def _all_told(self, pid: str) -> bool:
        """(holding the lock) Whether every committed turn of the player is told, an end that could not be written tried
        once more now: no move and no new turn is built on one that is not (`_told_layer` could not leave it out)."""
        turn = self._untold(pid)
        if turn is not None and turn.ending is not None and not self._shut:
            self._write_end(turn)
        return self._untold(pid) is None

    def _under_reset(self, pid: str) -> bool:
        """(holding the lock) Whether a reset of the player's character is under way, or was begun and is not done."""
        state = self.world.players.get(pid)
        return self._begun(pid, "reset") is not None or pid in self.world.removing or state is not None and state.removing

    @staticmethod
    def _being_reset() -> PlayError:
        """The answer while a reset of the player's character that stopped part way is not finished."""
        return PlayError(503, "server_busy", "你的角色正在重置，請稍後再試。", retry_after=5)

    @staticmethod
    def _layer_unknown() -> PlayError:
        return PlayError(503, "server_busy", "暫時讀不到你的狀態，請稍後再試。", retry_after=5)

    def _character_for_writer(self, pid: str) -> dict | None:
        """The player's character as the writer is told it: the name and the look they gave (validated plain text at
        creation; the writer is told it is data). None when there is none (a reset under way)."""
        with self.lock:
            character = (self.players.get(pid) or {}).get("character")
        if not isinstance(character, dict) or not isinstance(character.get("name"), str):
            return None
        out = {"名字": character["name"]}
        if isinstance(character.get("appearance"), str) and character["appearance"].strip():
            out["外觀"] = character["appearance"]
        return out

    def me_answer(self, pid: str, session_hash: str | None) -> dict:
        """`me_view` with the session's view (`_view_of`), the two of one character: what a request of the player's own is
        told. What support reads of a player (`support_context`) is `me_view` alone."""
        if session_hash is None:
            return self.me_view(pid)
        while True:                               # (again only when the character was made anew in between)
            with self.lock:
                view = self._view_of(pid, session_hash)
            me = self.me_view(pid)["me"]
            with self.lock:
                if self._view_of(pid, session_hash) == view:
                    return {"me": {"view": view, **me}}

    def me_view(self, pid: str) -> dict:
        self._known_layer(pid)
        with self.lock:
            layer = self._committed_world()
            # one player state, read once: a move or a turn puts a new one in its place, so what is shown of it (where
            # they are, where they have been, the opening, the version) is all of one moment
            state = self._shown_layer(pid)
            rec = self.players[pid]
            character = rec["character"]
            active = self._active(pid)
            shown = self._state_from(state)
            opening = self._opening_of(state.zone_id, self._held(state, layer), self._hidden_names(state, layer), layer) \
                if state.opening == state.zone_id else None
            travel = self._travel_view(state)
            world = self.world
            read = world.bag_reader(state, layer, self._prior_player())
            consent = self._consent_view(rec) if self.cfg.consent.enabled else None
            learned = self._learned_of(character) if self.cfg.loop else None
        living = world.living_with_bag(state, layer, read()) if read else None
        bag = world.bag_of(state, layer, living)
        fight = world.fight_of(state, layer, living)
        hunts = world.hunts_of(state, layer, living) if self.cfg.hunts else None
        if hunts is not None:
            hunts = [one for one in hunts if self._in_time(one["hp"], one["strike"])]
        loop = {"potion": None, "hand": None, "rest": None, **(world.on_the_road(state, layer, living) or {}),
                "learned": learned} if self.cfg.loop else None
        me = {"player_id": pid, "character": {"name": character["name"],
                                              "appearance": character.get("appearance") or ""},
              "location": shown["location"], "quests": shown["quests"], "flags": shown["flags"],
              "state_version": shown["state_version"], "active_turn": active.id if active else None,
              "opening": opening, "travel": travel}
        if bag is not None:                       # in a world that keeps no count, `/me` is as it always was
            me["bag"] = bag
        if consent is not None:                   # with `play.consent` off, `/me` is as it always was: no `consent`
            me["consent"] = consent
        if fight is not None:                     # only while they are in one
            me["fight"] = fight
        if hunts is not None:                     # only with `play.hunts` on, in a zone where somebody can be fought
            me["hunts"] = hunts
        if loop is not None:                      # only with `play.loop` on
            me["loop"] = loop
        return {"me": me}

    def npcs_view(self, pid: str) -> dict:
        """`GET /play/v1/npcs` (RFC-0004 §2.16): the NPCs of the zone the player is in whom they have met there (who
        spoke to them), or whom the author marked as known to everyone, and who may appear to them now; by display name
        alone, for an id may say what the name does not. The player's own part is what `/me` is made of (`_shown_layer`);
        the world's flags count as soon as they are committed, whoever set them (`_committed_world`). Nothing is written."""
        self._known_layer(pid)
        with self.lock:
            state, layer = self._shown_layer(pid), self._committed_world()
        names = sorted(npc.name for npc in self.world.appearing(state, layer)     # (given the layer it takes no lock)
                       if npc.publicly_known or self.world.has_met(state, npc))
        return {"zone": state.zone_id, "npcs": [{"name": name} for name in names]}

    # ------------------------------------------------------------------ consent to data collection (RFC-0004 §2.18)

    def _consent_state(self, rec: dict) -> str:
        """`unanswered`, `granted` or `declined`: the player's last answer when it was to the current version of the
        notice, else `unanswered` (they are asked again; an answer to another version counts for nothing)."""
        answer = rec.get("consent")
        if not isinstance(answer, dict) or answer.get("version") != self.cfg.consent.version:
            return "unanswered"
        return "granted" if answer.get("collect") is True else "declined"

    def _consent_view(self, rec: dict) -> dict:
        answer = rec.get("consent")
        return {"state": self._consent_state(rec),
                "version": answer.get("version") if isinstance(answer, dict) else None,
                "current_version": self.cfg.consent.version,
                "question": self.cfg.consent.question, "notice": self.cfg.consent_notice()}

    def set_consent(self, pid: str, body: dict, session_hash: str | None = None, still=None) -> dict:
        """`PUT /play/v1/me/consent` (RFC-0004 §2.18): the player's answer, `{"collect": true|false}`, to the current
        version of the notice; with `version`, the one whose words the player read (`/me.consent.current_version`), and when
        that is another by now the answer is none (`409 consent_changed`: nothing kept, noted or counted). Their last answer and its time are what is kept (a withdrawal is `false` sent again).
        200 with the new `/me`. With `play.consent` off the route is not there: `404 not_found`, the answer of a path
        that is no route, so a client cannot tell a server that never asks from one that does not exist. Like `/me`,
        a consent given needs a character (`404 no_character`); one withdrawn, or refused, does not: it is the player's, not
        their character's, and a reset must not keep them from it. One player's answers are at most CONSENT_CHANGES_PER_MINUTE a
        minute (`429 rate_limited`), whatever the rate limits say: each writes players.json.

        A consent withdrawn (`false` after `true`) is noted in `play.erasure_log` before the record is written, so a
        manual rollback declines it again (`_after_restore`): the first of a player's day alone (UTC; the record's
        `withdrawal_noted` says which day has its line), so answers sent over and over never fill the log. It is written outside the
        service lock, so a slow disk holds up nobody else; another answer of the player meanwhile is `503 server_busy`. A
        note that cannot be written leaves the consent as it was (`500 consent_incomplete`: sent again, it is done). A
        record that cannot be written changes nothing (`503 server_busy`)."""
        if not self.cfg.consent.enabled:
            raise PlayError(404, "not_found", "沒有這個路徑。")
        collect = body.get("collect")
        if not isinstance(collect, bool) or set(body) - {"collect", "version"} \
                or "version" in body and not _whole(body["version"], 1):
            raise PlayError(400, "bad_request", "collect 必填，且是 true 或 false；version 選填，是 1 以上的整數。")
        now = self.now()
        with self.lock:
            rec = self._may_answer(pid, now, still, collect, body.get("version"))
            before, today = rec.get("consent"), rfc3339(now)[:10]
            withdrawn = self.cfg.erasure_log is not None and not collect and isinstance(before, dict) \
                and before.get("collect") is True
            if pid in self.consenting:            # the answers of one player are kept in the order they came
                raise PlayError(503, "server_busy", "正在處理你的另一個請求，請稍後再試。", retry_after=1)
            if not withdrawn:
                self._record_answer(pid, rec, collect, now)
            elif self.closing:                    # a stop waits for the ones under way, and lets no new one start
                raise busy("maintenance", "伺服器正在停止，請稍後再試。")
            else:
                self.consenting.add(pid)
                line_there = rec.get("withdrawal_noted") == today
        if withdrawn:
            try:
                self._note_withdrawal(pid, line_there)
                with self.lock:                   # the line is there, so it holds, whatever became of the character meanwhile
                    rec = self.players[pid]
                    rec["withdrawal_noted"] = today   # (written with the answer; it stays when that fails: the line is there)
                    self._record_answer(pid, rec, collect, now)
            finally:
                with self.lock:
                    self.consenting.discard(pid)
                    self.lock.notify_all()
        told = None if collect else self._answered_without(pid, still)
        if told is not None:
            return told
        try:
            answer = self.me_answer(pid, session_hash)
            if still is not None:
                still()                           # made anew while it was put together: it is not told (no view comes back)
            return answer
        except PlayError:                         # a reset that began just now: what was withdrawn is, and is said to be
            told = None if collect else self._answered_without(pid, still)
            if told is None:
                raise
            return told

    def _answered_without(self, pid: str, still) -> dict | None:
        """The answer to a consent withdrawn when there is no `/me` to give with it: no character, or its reset under way, or
        another character than the page that asked shows. It says what was asked for: `{"me": null, "consent": ...}`.
        (The player layer is looked up once, as in `_shown_layer`.)"""
        with self.lock:
            rec, state = self.players[pid], self.world.players.get(pid)
            if rec.get("character") is not None and state is not None and not state.removing \
                    and pid not in self.world.removing:
                try:
                    if still is not None:
                        still()
                    return None
                except PlayError:
                    pass
            return {"me": None, "consent": self._consent_view(rec)}

    def _may_answer(self, pid: str, now: float, still, collect: bool, version: int | None = None) -> dict:
        """(holding the lock) The player's record, when they may answer the notice now (`set_consent`)."""
        if still is not None:
            still()
        if version is not None and version != self.cfg.consent.version:
            raise PlayError(409, "consent_changed", "說明已經更新，你的選擇沒有記錄，請重新閱讀後再決定。")
        rec = self.players[pid]
        if collect and (rec.get("character") is None or pid not in self.world.players):
            raise PlayError(404, "no_character", "你還沒有角色。")
        wait = self.consent_changes.retry_after(pid, now)
        if wait is not None:
            raise PlayError(429, "rate_limited", "改變選擇太頻繁，請稍後再試。", retry_after=wait)
        return rec

    def _note_withdrawal(self, pid: str, line_there: bool) -> None:
        """(outside the service lock: the disk may be slow, and everybody's requests take that lock) The line of a consent
        withdrawn; when the day has one, the generation alone, so a backup made since that line is still told."""
        try:
            if line_there:
                self._raise_generation()
            else:
                self._note_erasure(pid, "withdraw")
        except OSError as failure:
            self.log(f"a consent withdrawn could not be noted in the erasure log: {type(failure).__name__}")
            raise PlayError(500, "consent_incomplete",
                            "撤回沒有完成（無法記錄），你的選擇沒有改變，請再試一次。") from None

    def _record_answer(self, pid: str, rec: dict, collect: bool, now: float) -> None:
        """(holding the lock) The player's answer, written; as it was when it cannot be."""
        had, before = "consent" in rec, rec.get("consent")
        rec["consent"] = {"collect": collect, "version": self.cfg.consent.version, "at": now}
        try:
            self._save_players()
        except Exception as failure:              # noqa: BLE001 - nothing changed
            if had:
                rec["consent"] = before
            else:
                rec.pop("consent", None)
            self.log(f"a consent answer could not be recorded: {type(failure).__name__}")
            raise PlayError(503, "server_busy", "暫時無法記錄你的選擇，請稍後再試。", retry_after=5) from None
        self.consent_changes.take(pid, now)

    def consenting_players(self) -> dict:
        """The players whose data may be collected now (RFC-0004 §2.18), for whoever builds the next data set to keep
        only theirs: those whose last answer was `true` to the current version of the notice. An answer to an earlier
        version, a refusal, no answer, and every player while `play.consent` is off, are not listed (nothing is
        collected then; the answers are kept, and count again if it is turned back on with the same version). The
        security and model-usage records are no consent (they never put a player here)."""
        consent = self.cfg.consent
        with self.lock:
            players = sorted(pid for pid, rec in self.players.items()
                             if consent.enabled and self._consent_state(rec) == "granted")
        return {"enabled": consent.enabled, "version": consent.version, "players": players}

    def travel(self, pid: str, body: dict, session_hash: str | None = None, still=None) -> dict:
        """`POST /travel` (a zone change: no turn, no queue, no model; the server decides): 200 with the new `/me`,
        409 `turn_in_progress`, 422 `invalid_destination`. `from_zone`, if given, is where the page has the player as it asks: once they
        are anywhere else (another device moved them, and this comes late) nobody is moved, 409 `zone_changed`, and nothing counted.
        `still` as `submit_turn` takes it."""
        zone_id = body.get("zone_id")
        if not isinstance(zone_id, str) or not isinstance(body.get("from_zone", ""), str) or set(body) - {"zone_id", "from_zone"}:
            raise PlayError(400, "bad_request", "zone_id 必填且為文字；from_zone 選填，也是文字。")
        self._known_layer(pid)
        with self.lock:
            if still is not None:
                still()
            rec = self.players[pid]
            if self._under_reset(pid):
                raise self._being_reset()
            if rec.get("character") is None or pid not in self.world.players:
                raise PlayError(409, "no_character", "請先建立角色。")
            if self.paused:
                raise PlayError(503, "world_paused", "世界暫停中（維護），請稍後再試。")
            now = self.now()
            self._begins_there(pid, body)
            wait = self.travels.retry_after(pid, now)
            if wait is not None:
                raise PlayError(429, "rate_limited", "移動太頻繁，請稍後再試。", retry_after=wait)
            self._hold(pid)
        try:                                      # from the hold on, whatever happens lets the player go
            with self.lock:
                allowed = {d["zone_id"]: d.get("direct", False)
                           for d in self._travel_view(self.world.players[pid])["destinations"]}
                self.travels.take(pid, now)
                fights = self.world.in_fight(self.world.players[pid])
            if zone_id not in allowed:
                raise PlayError(422, "invalid_destination", "不能前往這個區域。")
            if fights:                            # (else whoever is about to lose is only gone; an operator may move them all the same)
                raise PlayError(409, "in_fight", "戰鬥中不能換區。先打完，或寫「逃跑」。")
            self._move(pid, zone_id, direct=allowed[zone_id])
            return self.me_answer(pid, session_hash)      # held still: of the character that moved, never one made since
        finally:
            self._let_go(pid)

    def _begins_there(self, pid: str, body: dict) -> None:
        """(holding the lock) Refuse a move that says it begins where the player is not (`from_zone`)."""
        if "from_zone" in body and body["from_zone"] != self.world.players[pid].zone_id:
            raise PlayError(409, "zone_changed", "你已經在另一個區域，這次沒有換區。")

    def _move(self, pid: str, zone_id: str, *, direct: bool = False) -> None:
        """(holding the player in `busy`) Move a player: one write of their file in the world (`SharedWorld.enter`)
        changes where they are, where they have been, the opening and the state's version together, so a stop at any
        point leaves the four of one moment and there is nothing to mend at a start (RFC-0004 §2.4). A write that failed
        was judged by the file: not moved is 503 `server_busy`, sent again it goes through; not known is 503 too, and
        the player is held still until the file is read (`_known_layer`). A committed turn whose record cannot say so yet
        is written first, or there is no move (503). `direct`: past their own way (`_travel_view`); an operator's move
        never is."""
        self._changed(pid, "a move", "暫時無法移動，請稍後再試。", lambda: self.world.enter(pid, zone_id, direct=direct))

    def _changed(self, pid: str, what: str, sorry: str, change):
        """(holding the player in `busy`) What `change()` gives, one write of the player's file in the world that is no turn (`_move`, `hunt_won`): `what` it is called
        in the log, and `sorry` what the player is told when it could not be written."""
        with self.lock:
            told = self._all_told(pid)
        if not told:
            raise PlayError(503, "server_busy", sorry, retry_after=5)
        try:
            return change()
        except PlayerBusy:
            raise PlayError(409, "turn_in_progress", "你還有進行中的回合。") from None
        except PlayerRemoving:
            raise self._being_reset() from None
        except WorldNeedsReopen as failure:
            raise self._reopen_error(failure) from None
        except PlayerFileUnknown:
            self.log(f"{what} was not written, or whether it was is not known: the player's file cannot be read back")
            raise PlayError(503, "server_busy", sorry, retry_after=5) from None
        except (OSError, SaveError) as failure:   # nothing changed: the file is the one before
            self.log(f"{what} could not be written: {type(failure).__name__}")
            raise PlayError(503, "server_busy", sorry, retry_after=5) from None

    # ------------------------------------------------------------------ a foe beaten in the 3D scene

    @staticmethod
    def _in_time(hp: int, strike: int) -> bool:
        """Whether a foe can be beaten well before a hunt of it is over."""
        return hp / strike / HUNT_BLOWS_A_SECOND <= HUNT_SECONDS - HUNT_SPARE_SECONDS

    def _hunts_of(self, pid: str, now: float) -> dict[str, dict]:
        """(holding the lock) A player's hunts that still count. `state` of one: `open`, begun and nothing given yet: the last begun; `paying`, or
        `unsure` whether what was written is there: neither is let go for another; `paid`: those paid last."""
        mine = self.hunts.get(pid, {})
        kept = {hid for hid, one in mine.items() if one["state"] == "paying"
                or one["state"] == "unsure" and now < one["at"] + 2 * HUNT_SECONDS
                or one["state"] == "paid" and now < one["paid"] + HUNT_SECONDS}
        opened = sorted((one["at"], n, hid) for n, (hid, one) in enumerate(mine.items())
                        if one["state"] == "open" and now < one["at"] + HUNT_SECONDS)
        kept.update(hid for _, _, hid in opened[-HUNTS_OPEN:])
        self.hunts[pid] = {hid: one for hid, one in mine.items() if hid in kept}
        if not kept:
            del self.hunts[pid]
        return self.hunts.get(pid, {})

    def _may_hunt(self, pid: str, still) -> None:
        """(holding the lock) Refuse what comes from a page of another character, without one, or while the world stands still."""
        if still is not None:
            still()
        if self._under_reset(pid):
            raise self._being_reset()
        if self.players[pid].get("character") is None or pid not in self.world.players:
            raise PlayError(409, "no_character", "請先建立角色。")
        if self.paused:
            raise PlayError(503, "world_paused", "世界暫停中（維護），請稍後再試。")

    def hunt(self, pid: str, body: dict, still=None) -> dict:
        """`POST /hunts` `{"foe": name}`: the player begins to fight a foe of their zone in the scene. 201 `{"hunt": {"id", "foe"}}`, good for
        HUNT_SECONDS; of more than HUNTS_OPEN the oldest is let go. Nothing is written. 422 `no_such_foe`: not one of `/me.hunts`
        now, 409 `in_fight`: they are in one of the text, 409 `hunt_enough`: it leaves them nothing more today."""
        if not isinstance(body.get("foe"), str) or set(body) != {"foe"}:
            raise PlayError(400, "bad_request", "foe 必填且為文字。")
        with self.lock:
            # Opening a hunt only reads the last confirmed bag. Payout checks the daily limit again.
            paying = any(one["state"] == "paying" for one in self.hunts.get(pid, {}).values())
        if not paying:
            self._known_layer(pid)
        with self._with_bag(pid, hunt=True, still=still) as (state, layer, living):
            return self._begin_hunt(pid, body, state, layer, living)

    def _begin_hunt(self, pid: str, body: dict, state, layer, living) -> dict:
        now = self.now()
        wait = self.hunt_minute.retry_after(pid, now)
        if wait is not None:
            raise PlayError(429, "rate_limited", "太頻繁了，請稍後再試。", retry_after=wait)
        self.hunt_minute.take(pid, now)
        if self.world.in_fight(state):
            raise PlayError(409, "in_fight", "你在文字版還有一場戰鬥。先打完，或寫「逃跑」。")
        found = self.world.quarry(state, body["foe"], layer, living)
        if found is None or not self._in_time(found.foe.hp, found.strike):
            raise PlayError(422, "no_such_foe", "這裡現在沒有這個對手。")
        if not found.left:
            raise PlayError(409, "hunt_enough", "今天拿滿了，明天再來。")
        hid = "h_" + secrets.token_hex(12)
        self.hunts.setdefault(pid, {})[hid] = {"foe": found.foe.id, "name": found.foe.name, "zone": state.zone_id, "at": now, "state": "open", "seed": secrets.randbits(63),
                                               "from": now + found.foe.hp / found.strike / HUNT_BLOWS_A_SECOND}
        self._hunts_of(pid, now)
        return {"hunt": {"id": hid, "foe": found.foe.name}}

    def _left_by(self, pid: str, one: dict) -> None:
        """(holding the player in `busy`, the hunt `paying`) What the foe left, written; from then on it is `paid`, and anything else that comes of it leaves it
        `open`, as if it had not been asked for. Only when the file can be neither written for sure nor read, it is `unsure`: the world says which
        of the two it is as soon as it can read the file, before anything else of the player changes (`SharedWorld.hunted`)."""
        def known(told: dict | None) -> None:
            with self.lock:
                one.update({"state": "open"} if told is None else self._paid(pid, told))
        try:
            told = self.world.hunted(pid, one["zone"], one["foe"], one["seed"], known)
        except PlayerFileUnknown:
            with self.lock:                       # (another request may have read the file by now, and it is known already)
                if one["state"] == "paying" and pid in self.world.unsure:
                    one["state"] = "unsure"
            raise
        with self.lock:
            one.update(self._paid(pid, told or {}))

    def _paid(self, pid: str, told: dict) -> dict:
        """(holding the lock) What a hunt is from now on that is `paid`, with this."""
        now = self.hunt_paid[pid] = self.now()
        return {"state": "paid", "paid": now, "told": {"got": "", **{key: told[key] for key in ("got", "left") if key in told}}}

    def hunt_won(self, pid: str, hid: str, session_hash: str | None = None, still=None) -> dict:
        """`POST /hunts/{id}/won`: that foe is beaten. 200 `{"hunt": {"id", "foe", "got", "left"?}, "me"}`: what it left in words (`got` "" when the day's were had
        meanwhile; `left`: what there was no room for), and the new `/me`. Sent again it is the same answer, and nothing more is given. 409 `hunt_too_soon`
        with `retry_after`: sooner than anybody can have, or sooner than HUNT_EVERY_SECONDS after the last; the same request later
        goes through. 404 `hunt_gone`: not one of theirs, or too long ago. Whether they beat it nobody here can know: what a page that
        lies can have is the day's (`daily` in the pack), and no more."""
        self._known_layer(pid)                    # (one that was `unsure` is not any more, unless the world was opened anew meanwhile)
        with self.lock:
            self._may_hunt(pid, still)
            now = self.now()
            one = self._hunts_of(pid, now).get(hid)
            if one is None or one["state"] == "unsure":
                raise PlayError(404, "hunt_gone", "這一場太久了，不算。")
            if one["state"] == "open":
                begins = max(one["from"], self.hunt_paid.get(pid, 0) + HUNT_EVERY_SECONDS)
                if now < begins:
                    raise PlayError(409, "hunt_too_soon", "請稍後再試。", retry_after=math.ceil(begins - now))
            self._hold(pid)
            if one["state"] == "open":
                one["state"] = "paying"
        try:
            if one["state"] == "paying":
                self._changed(pid, "what a foe left", "暫時拿不到東西，請稍後再試。", lambda: self._left_by(pid, one))
            return {"hunt": {"id": hid, "foe": one["name"], **one["told"]}, **self.me_answer(pid, session_hash)}
        finally:
            with self.lock:                       # (held still until then: nobody asks for it between this and what the world may say of it)
                if one["state"] == "paying":
                    one["state"] = "open"
            self._let_go(pid)

    # ------------------------------------------------------------------ what one does in a 3D scene besides (`play.loop`)

    def _may_loop(self, pid: str, still) -> float:
        """(holding the lock) The time, when a request of these is taken now."""
        self._may_hunt(pid, still)
        now = self.now()
        wait = self.loop_minute.retry_after(pid, now)
        if wait is not None:
            raise PlayError(429, "rate_limited", "太頻繁了，請稍後再試。", retry_after=wait)
        self.loop_minute.take(pid, now)
        return now

    def drink(self, pid: str, body: dict, session_hash: str | None = None, still=None, *, headers: dict | None = None) -> dict:
        """`POST /drinks` `{"id": …}`: the player has drunk something that heals, in the scene: one is gone from their bag. 200 `{"me"}` and X-Seed-Heals when recorded. `id` is the page's own, another for
        each drink; it is written into the player's file with what it took, in one write (`SharedWorld.drank`), so sent again, whatever was lost on the way and whichever
        server is asked, it takes no more. 409 `turn_in_progress`: their file is the turn's until it is over; the same again then goes through. 409 `in_fight`: they are in a
        fight of the text, where one is drunk by a line. 409 `no_drink`: they have none."""
        did = body.get("id")
        if not isinstance(did, str) or not DRINK_ID.fullmatch(did) or set(body) != {"id"}:
            raise PlayError(400, "bad_request", "id 必填，是 8～64 個英文、數字或 -。")

        def drunk() -> None:
            if not self.world.drank(pid, did, int(now), DRINK_SECONDS):
                raise PlayError(409, "no_drink", "你身上沒有這種藥。")
        self._known_layer(pid)                    # (after a write nobody could judge the file is read first: it says whether this one is in it)
        with self.lock:
            now = self._may_loop(pid, still)
            state = self.world.players[pid]
            if held := not self.world.has_drunk(state, did):
                if self.world.in_fight(state):
                    raise PlayError(409, "in_fight", "你在文字版還有一場戰鬥。先打完，或寫「逃跑」。")
                self._hold(pid)
        if held:
            self._change_held(pid, "a drink", drunk)
        if headers is not None:
            with self.lock:
                amount = self.world.drink_healing(self.world.players[pid], did)
            if amount is not None:
                headers["X-Seed-Heals"] = str(amount)
        return self.me_answer(pid, session_hash)

    def _change_held(self, pid: str, what: str, change) -> None:
        """(the player held: `_hold`) One write of their file (`_changed`), and they are let go."""
        try:
            self._changed(pid, what, "暫時記不下來，請稍後再試。", change)
        finally:
            self._let_go(pid)

    def fell(self, pid: str, body: dict, session_hash: str | None = None, still=None) -> dict:
        """`POST /fell` `{"night": …}`: the player went down in the scene: the good of that night at an inn is over (`/me.loop.rest.night`), and of no other: one they had
        since is another night. 200 `{"me"}`, however often it is sent. 409 `turn_in_progress`, as of a drink."""
        night = body.get("night")
        if not isinstance(night, str) or set(body) != {"night"}:
            raise PlayError(400, "bad_request", "night 必填，是 /me.loop.rest 的 night。")
        self._known_layer(pid)
        with self.lock:
            self._may_loop(pid, still)
            rest = self.world.last_rest(self.world.players[pid], self._committed_world())
            if held := bool(rest and rest[1] and rest[2] == night):
                self._hold(pid)
        if held:
            self._change_held(pid, "a fall", lambda: self.world.went_down(pid))
        return self.me_answer(pid, session_hash)

    @staticmethod
    def _learned_of(character: dict) -> list[str]:
        """What a character has learned, in the scenes' own codes. One who was made before anybody asked has nothing to learn (LESSONS)."""
        learned = character.get("learned")
        return list(learned) if isinstance(learned, list) and all(isinstance(what, str) for what in learned) else list(LESSONS)

    def learned(self, pid: str, body: dict, session_hash: str | None = None, still=None) -> dict:
        """`POST /learned` `{"what": code}`: the player's character has learned this, or done it once: kept with the character, for whatever device they come from. 200 `{"me"}`,
        however often it is sent. 422 `too_many`: LEARNED_MOST are kept."""
        what = body.get("what")
        if not isinstance(what, str) or not LEARNED_RE.fullmatch(what) or set(body) != {"what"}:
            raise PlayError(400, "bad_request", "what 必填，是 1～24 個小寫英文、數字、- 或 _。")
        self._known_layer(pid)
        with self.lock:
            self._may_loop(pid, still)
            character = self.players[pid]["character"]
            before = self._learned_of(character)
            if what not in before:
                if len(before) >= LEARNED_MOST:
                    self.log(f"what a character learned is not kept (too_many): {what}, for there are {len(before)} already")      # (a code of the scenes, never a player)
                    raise PlayError(422, "too_many", "記不下更多了。")
                self.players[pid]["character"] = {**character, "learned": [*before, what]}
                try:
                    self._save_players()
                except Exception as failure:      # noqa: BLE001 - nothing changed
                    self.players[pid]["character"] = character
                    self.log(f"what a character learned could not be recorded: {type(failure).__name__}")
                    raise PlayError(503, "server_busy", "暫時記不下來，請稍後再試。", retry_after=5) from None
        return self.me_answer(pid, session_hash)

    # -- what players.json kept before the player layer did (an earlier version's data directory)

    def _hand_over_gates(self, world, recovered: list) -> None:
        """(at an open, before it writes anything) Give each player whose file is of an earlier version what players.json
        kept for them then: the zones `visited`, the `opening` still to be shown, the `moves` made. A move that version
        was in the middle of (`moving`: its intent, with what the three were before it) happened when the world has the
        player there, else what was before it holds. A turn found committed only now (`recovered`) ended its zone's
        opening. The open writes each player's file with these, once; players.json keeps its own until it has
        (`_drop_gates`), so a start stopped anywhere does it again with the same result."""
        for pid, state in list(world.players.items()):
            if not state.older:
                continue
            rec = self.players.get(pid) or {}
            held, moving = rec, rec.get("moving")
            if isinstance(moving, dict) and state.zone_id != moving.get("to"):
                held = {"moves": rec.get("moves"), **moving}
            opening = held.get("opening")
            if any(turn.player == pid and turn.rec.get("zone") == opening for turn in recovered):
                opening = None
            world.adopt_player(pid, visited=[z for z in held.get("visited") or [] if isinstance(z, str)],
                               opening=opening if isinstance(opening, str) else None,
                               moves=held["moves"] if _whole(held.get("moves"), 0) else 0)

    def _drop_gates(self) -> None:
        """(at a start, the world open) Take out of players.json what the player layer keeps now, but for a player whose
        file could not be written yet: the next start hands theirs over again."""
        changed = False
        for pid, rec in self.players.items():
            if pid not in self.world.unmigrated:
                for key in ("visited", "opening", "moves", "moving"):
                    changed |= rec.pop(key, self) is not self
        if changed:
            try:
                self._save_players()
            except Exception as failure:          # noqa: BLE001 - never read again: the next write leaves them out
                self.log(f"the players record could not be written: {type(failure).__name__}")

    # ------------------------------------------------------------------ the world (RFC-0004 §2.10)

    def _public_text(self, event: dict, layer=None) -> str | None:
        """A world event as players may read it: `<zone>：<what happened>`, from the quest the flag belongs to, else
        `<zone>發生了變化`; who caused it is never said, nor a flag id. What a stage of an event of the pack announces is its author's
        line, when it names nobody whom not everybody knows (`SharedWorld.announced`). An event of a kind or shape not known here is not
        published at all. By the world layer given, else the one committed."""
        layer = self._committed_world() if layer is None else layer
        if event.get("kind") == EVENT_KIND:
            return self.world.announced(event.get("text", ""), layer)
        found = self._flag_event.match(event.get("text", ""))              # (flags are monotonic: one kind of event)
        return self._said_of(found["zone"], found["flag"], self._titles(layer)) if event.get("kind") == "flag" and found else None

    def _said_of(self, zone: str, flag: str, known: dict) -> str:
        """What is said of a world flag established in a zone, which its event names by its name alone: of the zones so
        named, those whose quests hold the flag; one title when they all give the same, else none (never another zone's
        quest; an untitled one counts as a title of its own). `known`: `_titles`."""
        titles = {known[(z, flag)] for z, n in self._zone_name.items() if n == zone and (z, flag) in known}
        title = titles.pop() if len(titles) == 1 else None
        return f"{zone}：「{title}」有了新的進展" if title else f"{zone}{CHANGED}"

    def _announced(self, item: dict) -> str:
        """The text of an announcement as it is read now. One of a world event says a title only when this pack's events
        still do (`_said_of`): one kept from before a title was held back, or from a pack that has it no more, says that
        its zone changed. The record stays as it was written; an operator's notice is theirs, and is never touched."""
        text = item["text"]
        if item["kind"] != "world_event" or text.endswith(CHANGED) and text[:-len(CHANGED)] in self._zone_names:
            return text
        layer = self._committed_world()
        if "：「" not in text:
            return self.world.announced(text, layer)
        if text in self._sayable(layer):
            return text
        known = [name for name in self._zone_name.values() if text.startswith(name + "：「")]
        return f"{max(known, key=len) if known else text.partition('：「')[0]}{CHANGED}"

    def _sync_announcements(self, again: bool = False) -> None:
        """Publish the world events past the last one published, read from the committed world layer alone (a turn
        whose save fails never leaves an announcement), by their sequence numbers (the world keeps only its newest
        events: a gap is skipped). `again` (the periodic work): write them too when the last write failed, for the world may
        have dropped the event by the time the next one comes."""
        try:
            events = self.world.committed_layer().events
        except Exception as failure:              # noqa: BLE001 - the next read tries again
            self.log(f"the world events could not be read: {type(failure).__name__}")
            return
        with self.lock:
            data = self.announcements
            last = data["world_seq"]
            changed = False
            for event in events:
                if event["seq"] <= last:
                    continue
                data["world_seq"] = last = event["seq"]
                changed = True
                if event.get("audience") != "world":
                    continue
                text = self._public_text(event)
                if text is None:
                    continue
                self._announce("world_event", text)
            if changed or again and self.announcements_unsaved:
                self._save_announcements()

    def _announce(self, kind: str, text: str) -> dict:
        data = self.announcements
        item = {"id": f"a_{data['next']}", "n": data["next"], "at": self.now(), "kind": kind, "text": text}
        data["items"].append(item)
        data["next"] += 1
        del data["items"][:max(0, len(data["items"]) - ANNOUNCEMENTS_KEPT)]
        return item

    def _save_announcements(self) -> None:
        known, self.announcements_unsaved = self.announcements_unsaved, True
        try:
            self.files.write("announcements.json", self.announcements)
        except Exception as failure:              # noqa: BLE001 - kept in memory; the periodic work writes it
            if not known:
                self.log(f"the announcements could not be written: {type(failure).__name__}")
        else:
            self.announcements_unsaved = False

    def post_notice(self, text: str) -> dict:
        """An operator's notice (`kind: notice`) in the announcements. One that cannot be written did not happen: it raises,
        and nobody reads what a restart would take back."""
        clean = plain_text(text, max_chars=MESSAGE_MAX, newlines=False)
        if clean is None:
            raise ValueError("a notice is one line of 1 to 1000 characters")
        with self.lock:
            data = self.announcements
            before = {**data, "items": list(data["items"])}
            item = self._announce("notice", clean)
            try:
                self.files.write("announcements.json", data)
            except BaseException:
                data.update(before)
                raise
            self.announcements_unsaved = False
            return item

    def _announcement(self, item: dict) -> dict:
        return {"id": item["id"], "at": rfc3339(item["at"]), "kind": item["kind"], "text": self._announced(item)}

    def _hour(self, zone_id: str, layer) -> World:
        """A zone at the world layer's minute, as a turn there has it: its phase and its weather."""
        return self.world.hour(zone_id, layer)

    def _world_change(self, change):
        """An operator's change of the world layer, made by `change`; a world that has to be opened again is said to be (as a turn, or
        the clock, that finds it so does)."""
        if self.world_down is not None:
            raise ValueError(f"the world must be opened again first: {self.world_down}")
        try:
            return change()
        except WorldNeedsReopen as failure:
            self._world_failed(failure)
            raise

    def world_now(self) -> dict:
        """What the operator is told of the world's own doings: the day (counted from 1, as the models are told it), of every zone
        the phase and the weather, the event that is on (None when none is; `left`: the minutes of the world until its stage is
        over at the latest) and every event of the pack with how it ended, when it was here."""
        layer = self.world.committed_layer()
        zones = {zid: self._hour(zid, layer) for zid in sorted(self.zones)}
        on = next(((zid, zone) for zid, zone in zones.items() if zone.event is not None), None)
        event = None if on is None else {
            "zone": on[0], "event": on[1].event["id"], "stage": on[1].event["stage"], "counts": dict(on[1].event["counts"]),
            "left": on[1].event["since"] + on[1].stage().minutes - layer.minute, "stopped": bool(on[1].event.get("stopped"))}
        return {"day": zones[self.start_zone].day() + 1, "event": event,
                "events": [{"zone": zid, "event": one.id, "title": one.title, "ended": zone.past.get(one.id, {}).get("how")}
                           for zid, zone in zones.items() for one in zone.events.values()],
                "zones": {zid: {"period": zone.phase()[0].id, "weather": zone.weather()} for zid, zone in zones.items()}}

    def give_weather(self, zone_id: str, day: str, weather: str | None) -> dict:
        """(an operator's) Give a day a weather of a zone, or take it back (`SharedWorld.set_weather`); `day` is its number, `today`
        or `+N`. ValueError, with nothing done, for a zone, a day or a weather there is not."""
        if zone_id not in self.zones:
            raise ValueError("no such zone in the pack")
        if not DAY_RE.match(day):
            raise ValueError("the day is its number, today, or +N")
        today = self._hour(zone_id, self.world.committed_layer()).day() + 1
        at = today if day == "today" else today + int(day) if day.startswith("+") else int(day)
        self._world_change(lambda: self.world.set_weather(zone_id, at, weather))
        return {"zone": zone_id, "day": at, "weather": weather}

    def start_event(self, name: str) -> dict:
        """(an operator's) Begin an event now: `name` is its id, or `<zone id>/<event id>` where two zones have one of that id."""
        zone_id, _, event_id = name.rpartition("/")
        found = [zid for zid, zone in sorted(self.zones.items()) if zone_id in ("", zid) and any(one.id == event_id for one in zone.events)]
        if len(found) != 1:
            raise ValueError("no such event in the pack" if not found else "several zones have an event of that id: give <zone id>/<event id>")
        self._world_change(lambda: self.world.start_event(found[0], event_id))
        return self.world_now()["event"] or {}

    def stop_event(self, mark: str | None = None) -> dict:
        """(an operator's) Stop the event that is on, or, with `mark` (`play_admin.event_mark`), that one alone; where it stands then
        (`world_now`'s `event`: its closing stage, or None). Not to be called holding the service lock (LOCK ORDER)."""
        from .play_admin import event_mark
        meant = None if mark is None else lambda zone_id, event: event_mark(zone_id, event) == mark
        try:
            self._world_change(lambda: self.world.stop_event(meant))
        except EventChanged as failure:
            raise ValueError(f"event_changed: {failure}; nothing was done") from None
        return {"event": self.world_now()["event"]}

    def world_view(self) -> dict:
        """`{"world": ...}`: the public summary, the same for every player (and what support reads)."""
        self._sync_announcements()
        return self._summary(self.world.committed_layer())

    def _summary(self, layer) -> dict:
        clock = self._hour(self.start_zone, layer)
        phase, _, day = clock.phase()
        with self.lock:
            newest = [i for i in self.announcements["items"] if i["kind"] == "world_event"][-HIGHLIGHTS:]
            highlights = [{"id": i["id"], "at": rfc3339(i["at"]), "text": self._announced(i)} for i in newest]
        return {"world": {"world_id": self.world.world_id, "version": layer.version,
                          "clock": {"day": day, "period": phase.id}, "weather": clock.weather(),
                          "highlights": highlights}}

    def world_answer(self, pid: str) -> dict:
        """`GET /play/v1/world`: the public summary, and beside it `here`, this player's alone (RFC-0004 §2.10):
        the zone they are in with its own phase and weather, of the same moment as the summary. None for a player without
        a character; left out while `/me` could not say where they are (503)."""
        self._sync_announcements()
        try:
            self._known_layer(pid)
            with self.lock:
                zone = self._shown_layer(pid).zone_id
        except PlayError as failure:
            zone = None
            beside = {"here": None} if failure.code == "no_character" else {}
        layer = self.world.committed_layer()
        if zone is not None:
            there = self._hour(zone, layer)
            phase, into, _ = there.phase()
            beside = {"here": {"zone": zone, "period": phase.id, "part": part_of(into, phase.minutes), "weather": there.weather(),
                               "ahead": self._ahead(there)}}
        return {**self._summary(layer), **beside}

    @staticmethod
    def _ahead(there: World) -> list[dict]:
        """The phases that come before this one comes again, each with about how many minutes of the player's until then (as a
        request says it, `theseed.session.waiting`); none where the clock stands still."""
        ahead = [(phase.id, there.real_minutes(minutes)) for phase, minutes in there.phases_ahead()]
        return [{"period": period, "minutes": minutes} for period, minutes in ahead if minutes is not None]

    def announcements_view(self, after: str | None, limit: int) -> dict:
        self._sync_announcements()
        with self.lock:
            items = self.announcements["items"]
            if after is None:
                chosen = items[-limit:]
                cursor = items[-1]["n"] if items else 0
            else:
                found = re.fullmatch(r"c_(0|[1-9][0-9]{0,15})", after)
                if not found:
                    raise PlayError(400, "bad_request", "after 不是有效的游標。")
                start = int(found.group(1))
                chosen = [i for i in items if i["n"] > start][:limit]
                cursor = chosen[-1]["n"] if chosen else start
            return {"items": [self._announcement(i) for i in chosen], "next": f"c_{cursor}"}

    # ------------------------------------------------------------------ a world that must be opened again

    def _reopen_error(self, failure: BaseException) -> PlayError:
        self._world_failed(failure)
        return busy("maintenance", WORLD_REOPENING, REOPEN_RETRY_SECONDS)

    def _world_failed(self, failure: BaseException) -> None:
        """The world said it must be opened again (or a write of it could not be judged): stop giving it work and open
        it again from disk, once (`_reopen`)."""
        with self.lock:
            if self.world_down is not None or self.closing:
                return
            self.world_down = type(failure).__name__
            self.log(f"the shared world must be opened again: {type(failure).__name__}")
            for turn in list(self.running):          # turns in flight end at once: the world refuses them anyway
                turn.cancelled.set()
            self.lock.notify_all()
        self._start_reopen()

    def _start_reopen(self) -> None:
        with self.lock:
            if self._reopen_thread is not None and self._reopen_thread.is_alive():
                return
            self._reopen_thread = threading.Thread(target=self._guarded, args=("reopen", self._reopen),
                                                   name="seed-play-reopen", daemon=True)
            self._reopen_thread.start()

    def _commit_unknown(self, turn: Turn, unknown: BaseException) -> None:
        """A turn whose world write could not be judged: it stays `running`, says `commit_unknown`, leaves its queue
        and the pool, and waits for the world to be opened again (its commit mark decides then). Its save is over
        (the world answered, if only that it cannot tell): it is no longer `saving` either, so the reopen, which waits
        for every save, goes on."""
        with self.lock:
            self.saving.discard(turn)
            if not turn.ended:
                for timer in turn.timers:
                    timer.cancel()
                turn.timers = []
                self.running.discard(turn)
                queue = self.queues.get(turn.rec["zone"], [])
                if turn in queue:
                    queue.remove(turn)
                turn.rec["commit_unknown"] = True
                self._save_turns(turn.player)
                self.lock.notify_all()
        self._world_failed(unknown)

    def _reopen(self) -> None:
        """Close the world and open it again from disk once no turn is running on it and nothing else writes in it
        (`_changes_under_way`); then every turn whose commit was
        unknown is committed when the world holds its mark, voided `internal` otherwise, and what the old world refused to take
        part in is done (`_finish_unfinished`), before anybody plays on. When it cannot be opened (the
        disk cannot be read yet) it is tried again REOPEN_RETRY_SECONDS later (the periodic work). What it waits for never
        waits for it: a command that holds a player and waits for a turn lets go once the world is down (`_stop_for`)."""
        deadline = time.monotonic() + self.cfg.turn_timeout_seconds + 5
        with self.lock:                                 # a save and a change under way are never closed under; a turn that
            while not self.closing and (self._saves_under_way() or self._changes_under_way()      # still decides is, in the end
                                        or self.running and time.monotonic() < deadline):
                self.lock.wait(0.2)
            if self.closing or self.world_down is None:
                return
        try:
            self.world.close()
        except Exception as failure:              # noqa: BLE001 - the instance is dropped either way
            self.log(f"the shared world could not be closed: {type(failure).__name__}")
        try:
            # (a player file of an earlier version that no start could write yet is handed its gate again)
            world = self._open_world(self.pack_lock, create=False, verify=lambda opened: self._hand_over_gates(opened, []))
        except Exception as failure:              # noqa: BLE001 - tried again by the periodic work
            self.log(f"the shared world could not be opened again: {type(failure).__name__}")
            with self.lock:
                self._reopen_after = time.monotonic() + REOPEN_RETRY_SECONDS
            return
        unknown = []
        with self.lock:
            unknown = [t for t in self.turn_index.values() if not t.ended and t.rec.get("commit_unknown")]
            voided = self._voided_with_marks()
        marks = {}
        for turn in unknown + voided:
            try:
                marks[turn.id] = world.committed_mark(turn.player)
            except UnknownPlayer:
                marks[turn.id] = None
        with self.lock:
            self.world = world
            for turn in voided:
                if turn.status == "voided" and marks.get(turn.id) == turn.rec.get("commit_mark"):
                    self._correct(turn)
            for turn in unknown:
                if turn.ended:
                    continue
                mark = turn.rec.get("commit_mark")
                if isinstance(mark, str) and marks.get(turn.id) == mark:
                    self._recover_commit(turn)
                else:
                    self._void(turn, "internal")
        self._finish_unfinished(reopening=True)
        with self.lock:
            if world.needs_reopen is not None:    # this one too, by now: the periodic work begins anew
                self._reopen_after = time.monotonic() + REOPEN_RETRY_SECONDS
                return
            self.world_down = None
            self.log("the shared world was opened again")
            self._schedule()

    # ------------------------------------------------------------------ turns (RFC-0004 §2.5)

    def services(self) -> dict:
        """How the services the turns ask went lately (`GET /health/services`): numbers alone. None for one that is not set up."""
        decision = getattr(self.models, "decision", None)
        return {"decision": self.decisions.says() if decision is not None and is_configured(decision) else None}

    def _active(self, pid: str) -> Turn | None:
        for turn in reversed(self.turns.get(pid, [])):
            if turn.status not in TERMINAL:
                return turn
        return None

    def _visible(self, pid: str, now: float) -> list[Turn]:
        cutoff = now - min(TURN_RECORD_DAYS, self.cfg.action_retention_days) * 86400
        return [t for t in self.turns.get(pid, [])[-TURN_RECORDS_SHOWN:] if t.rec["created_at"] >= cutoff]

    def _own_turn(self, pid: str, turn_id: str) -> Turn:
        turn = self.turn_index.get(turn_id)
        if turn is None or turn.player != pid or turn not in self._visible(pid, self.now()):
            raise PlayError(404, "turn_not_found", "找不到這個回合。")
        return turn

    def turn_object(self, turn: Turn) -> dict:
        rec = turn.rec
        out = {"id": rec["id"], "client_turn_id": self._sent_id(rec), "seq": rec["seq"], "status": rec["status"]}
        if rec["status"] == "queued":
            out.update(self._wait(turn))
        if rec["status"] == "running" and rec.get("commit_unknown"):
            out["commit_unknown"] = {"code": COMMIT_UNKNOWN[0], "message": COMMIT_UNKNOWN[1]}
        elif rec["status"] == "running" and turn.box.get("held"):
            out["held"] = True
        out["action"] = rec.get("action")
        if rec["status"] == "committed":
            if rec.get("corrected"):
                out["corrected"] = {"code": CORRECTED[0], "message": CORRECTED[1]}
            out.update(self._unconfirmed(rec))
            out["narration"], out["passages"] = told(rec)
            out["state"] = rec.get("state")
            out["suggestions"] = list(rec.get("suggestions") or [])
            out.update(_dealt(rec))
        if rec["status"] == "voided":
            out["error"] = self._told_error(rec)
        out["created_at"] = rfc3339(rec["created_at"])
        if rec["status"] in TERMINAL:
            out["finished_at"] = rfc3339(rec.get("finished_at"))
        return out

    @staticmethod
    def _unconfirmed(rec: dict) -> dict:
        """What a committed turn is told of besides when a step of it could not be confirmed (`TurnResult.unconfirmed`): that it does not
        count yet, and nothing of which."""
        return {"unconfirmed": {"code": UNCONFIRMED[0], "message": UNCONFIRMED[1]}} if rec.get("unconfirmed") is True else {}

    @staticmethod
    def _told_error(rec: dict) -> dict | None:
        """The error of a voided turn as a client is told it: a code only earlier versions had, which says why more than a
        player may know, is the one there is for it now (OLD_VOID_CODES). The record stays what it was."""
        error = rec.get("error")
        now = OLD_VOID_CODES.get(error.get("code")) if isinstance(error, dict) else None
        return error if now is None else dict(error, code=now, message=VOID_MESSAGES[now])

    @staticmethod
    def _sent_id(rec: dict) -> str | None:
        """The `client_turn_id` a turn was sent with, as the client wrote it, in capitals or not (it looks for its own
        value; `client_turn_id` in the record is what it is compared by)."""
        return rec.get("client_turn_id_sent") or rec.get("client_turn_id")

    def _position(self, turn: Turn) -> int:
        """How many turns have to end before this one can begin: those ahead of it in its zone, but for the ones it may run
        beside. The one that handles the end of a day (`SharedWorld.day_owed`: it runs, or is the next to begin) waits for
        whoever runs, and everybody after it for that one; and nobody begins beside a save that runs past its time."""
        zone, most = turn.rec["zone"], self.cfg.zone_running_max
        queue = self.queues.get(zone, [])
        if turn not in queue:
            return 0
        index = queue.index(turn)
        if most == 1:
            return index
        inside = [t for t in queue[:index] if t.status != "queued"]
        before, held = index - len(inside), any(t in self.saving for t in inside)       # (how many wait before it)
        if any(t.alone for t in inside):          # (until it is over: the world says the day is handled before that is written)
            return len(inside) + max(0, before + 1 - most)
        if self.world.day_owed(zone):
            return len(inside) + (1 + max(0, before - most) if before else 0)
        return max(int(held), index + 1 - most)

    def _wait(self, turn: Turn) -> dict:
        """(holding the lock) What a queued turn is told of its wait: its `position` in its zone, and, once enough turns were
        committed to know how long one takes, about how many seconds it is until it begins (`starts_in`, whole tens), whatever holds
        it: its zone or the pool that all zones share. What was told is kept to: the time only goes down, and one that is over while the
        turn still waits is `starts_late`, never a new time."""
        out, now = {"position": self._position(turn)}, time.monotonic()
        starts = self._starts(now).get(turn.id)
        if starts is not None and (turn.promised is not None or starts > now + 1):       # (else it begins at once)
            turn.promised = starts if turn.promised is None else min(turn.promised, starts)
        if turn.promised is not None:
            left = turn.promised - now
            out.update({"starts_in": math.ceil(left / 10) * 10} if left > 0 else {"starts_late": True})
        return out

    def _starts(self, now: float | None = None) -> dict[str, float]:
        """(holding the lock) When each queued turn will begin (turn id -> time.monotonic), as this server's last committed turns
        went: the running ones end after the usual time, and each place that comes free goes to whom `_schedule` would give it. An
        estimate: nobody knows who will send, or cancel, meanwhile. Reckoned once for all of them, and again when the queues changed or
        two seconds later; what is kept of it is numbers and ids, nothing of a turn. Empty while too few turns were committed to say."""
        if now is None:
            now = time.monotonic()
        if self._reckoned is not None and self._reckoned[0] == self._changes and now - self._reckoned[1] < 2:
            return self._reckoned[2]
        starts: dict[str, float] = {}
        if len(self.usual) >= USUAL_LEAST:
            running = {t for t in self.running if t.aside is None}      # (a turn of a fight holds no place that comes free)
            usual, ends, pool = sum(self.usual) / len(self.usual), [], len(running)
            zones = {zone: _Zone([t for t in queue if t.status == "queued"], 0, self.cfg.zone_running_max, self.world.day_owed(zone))
                     for zone, queue in self.queues.items() if queue}
            for n, turn in enumerate(running | self.saving):
                zone = zones.setdefault(turn.rec["zone"], _Zone([], 0, self.cfg.zone_running_max, False))
                zone.inside, zone.shut = zone.inside + 1, zone.shut + (turn.alone or turn in self.saving)
                ends.append((now + max(usual - (now - (turn.began or now)), usual / 4), n, zone, turn.alone or turn in self.saving, turn in running))
            heapq.heapify(ends)
            at, n = now, len(ends)
            pace, kept = self.calls.ahead()
            sent = list(pace.sent)                # when each text was, or about when it will be, asked for: a turn's second 0.4 of its way in
            for turn in running:
                for of in range(TURN_TEXTS - kept.get(turn.id, 0), TURN_TEXTS):
                    bisect.insort(sent, max(now, (turn.began or now) + of * 0.4 * usual))
            while True:
                opens = at
                while pool < self.cfg.max_running_turns:
                    opens = pace.opens(at, spare=TURN_TEXTS - 1, sent=sent)
                    if opens > at:
                        break
                    turn = self._next(((zone.inside, zone.waiting[0]) for zone in zones.values() if zone.waiting and zone.room), at)
                    if turn is None:
                        break
                    zone, n, pool = zones[turn.rec["zone"]], n + 1, pool + 1
                    starts[turn.id] = at
                    for of in range(TURN_TEXTS):
                        bisect.insort(sent, at + of * 0.4 * usual)
                    zone.waiting.pop(0)
                    alone, zone.owed = zone.owed, False
                    zone.inside, zone.shut = zone.inside + 1, zone.shut + alone
                    heapq.heappush(ends, (at + usual, n, zone, alone, True))
                if not any(zone.waiting for zone in zones.values()):
                    break
                if at < opens < (ends[0][0] if ends else math.inf):
                    at = opens                    # (room comes with time, before anybody ends)
                    continue
                if not ends:
                    break
                at, _, zone, shut, in_pool = heapq.heappop(ends)
                zone.inside, zone.shut, pool = zone.inside - 1, zone.shut - shut, pool - in_pool
        self._reckoned = self._changes, now, starts
        return starts

    @staticmethod
    def _next(heads, now: float) -> Turn | None:
        """Who begins next, of the first that waits in each zone with room (`heads`: how many run there, the turn), None when there
        is none. One that waited FAIR_AFTER_SECONDS goes before every one that came later, so nobody waits for good
        behind those who come after them, however many are in one zone; until then the zone where the fewest run goes first, so that one alone in theirs
        need not wait for a crowd elsewhere."""
        ready = [((0, 0) if now - turn.queued >= FAIR_AFTER_SECONDS else (1, inside), turn.order, turn) for inside, turn in heads]
        return min(ready, key=lambda head: head[:2])[2] if ready else None

    def _queued_event(self, turn: Turn) -> dict:
        """(holding the lock) What the stream of a queued turn says. Whatever is another than the last (its position, which the end
        of a day may put up again; its wait) has the next id, from 1: they only go up (RFC-0004 §2.7), so a client that comes back
        is told what changed since."""
        data = self._wait(turn)
        if turn.told is None or turn.told[0] != data:
            turn.told = data, min(QUEUE_IDS, (turn.told[1] if turn.told else 0) + 1)
        return {"id": turn.told[1], "event": "queued", "data": data}

    @staticmethod
    def _next_word(turn: Turn, timeout: float) -> float:
        """How long a stream may sleep before what it told of a wait is another: the wait goes down by itself."""
        if turn.status != "queued" or turn.promised is None or (left := turn.promised - time.monotonic()) <= 0:
            return timeout
        return min(timeout, left - math.floor((left - 0.001) / 10) * 10 + 0.01)

    def turn_view(self, pid: str, turn_id: str) -> dict:
        with self.lock:
            return {"turn": self.turn_object(self._own_turn(pid, turn_id))}

    def turns_view(self, pid: str, limit: int, before: int | None) -> dict:
        with self.lock:
            visible = self._visible(pid, self.now())
            turns = [t for t in reversed(visible) if before is None or t.rec["seq"] < before][:limit]
            more = len(turns) == limit and any(t.rec["seq"] < turns[-1].rec["seq"] for t in visible)
            return {"items": [self.turn_object(t) for t in turns], "next": turns[-1].rec["seq"] if more else None}

    @staticmethod
    def _count_replay(window: Window, pid: str, now: float) -> None:
        wait = window.retry_after(pid, now)
        if wait is not None:
            raise PlayError(503, "server_busy", "重送次數太多，請稍後用原編號再試。", retry_after=wait)
        window.take(pid, now)

    def submit_turn(self, pid: str, body: dict, request_id: str, still=None) -> tuple[int, dict, dict]:
        """(status, body, headers) of POST /turns: 202 for a new turn, 200 for one sent again. A new turn is on the
        disk before it is queued and answered (RFC-0004 §2.5: its `client_turn_id` outlives a restart): when it cannot
        be written there is no turn, nothing of it is kept, its quota is given back, and the answer is `503
        server_busy`, as for a travel that cannot be written; the same `client_turn_id` sent again is a new turn. `still`,
        when given, is called under the lock before anything is read or written of the player: it raises when the page
        the request comes from is no longer the player's (`check_view`). `zone`, when the body has one, is where the page
        shows the player: a new turn anywhere else is none (409 `zone_changed`), for another device moved them. `staging`,
        when it has one, is where the characters of its scene stand, in codes (`play_scenes`): no part of what the turn is."""
        client_id, action, shown = body.get("client_turn_id"), body.get("action"), body.get("zone", "")
        if not all(isinstance(value, str) for value in (client_id, action, shown)) \
                or set(body) - {"client_turn_id", "action", "zone", "staging"}:
            raise PlayError(400, "bad_request", "client_turn_id 與 action 必填且為文字；zone 為文字。")
        if "staging" in body and not staging_ok(body["staging"]):
            raise PlayError(400, "bad_request", "staging 只收場景代號與每個人的位置代號。")
        # as a UUID is written, for it is kept and told as it was sent. One written another way (no dashes, urn:uuid:, in
        # braces: taken once) makes no new turn, and still finds the one it was taken for, sent again after an upgrade
        plainly, sent_id = UUID_RE.fullmatch(client_id) is not None, client_id
        refused = PlayError(400, "bad_request", "client_turn_id 必須是 UUID（8-4-4-4-12，共 36 個字元）。")
        try:
            client_id = client_id.lower() if plainly else str(uuid.UUID(client_id))
        except ValueError:
            raise refused from None
        text = plain_text(action, max_chars=ACTION_MAX, max_lines=ACTION_LINES)
        if text is None:
            raise PlayError(422, "invalid_action", f"行動內容必須是 1～{ACTION_MAX} 字元、最多 {ACTION_LINES} 行，"
                                                   "且不能含控制字元。")

        def replay(now):
            if still is not None:
                still()
            same = next((turn for turn in reversed(self.turns.get(pid, [])) if turn.rec.get("client_turn_id") == client_id
                         and now - turn.rec["created_at"] < IDEMPOTENCY_SECONDS), None)
            if same is None and not plainly:
                raise refused
            if self._under_reset(pid):
                raise self._being_reset()
            if self.players[pid].get("character") is None or pid not in self.world.players:
                raise PlayError(409, "no_character", "請先建立角色。")
            if same is None:
                return None
            self._count_replay(self.replays, pid, now)
            if same.rec.get("action_hash") != _hash(text):
                raise PlayError(409, "idempotency_conflict", "同一個 client_turn_id 送了不同的內容。")
            return 200, {"turn": self.turn_object(same)}, self._limit_headers(pid, "turns", now)

        with self.lock:
            if (answer := replay(self.now())) is not None:
                return answer
        known = self.world.settle_player(pid)     # outside the lock: another send may have entered meanwhile
        with self._with_bag(pid) as (state, layer, living):
            now = self.now()
            if (answer := replay(now)) is not None:
                return answer
            if play_sent.holds(self.sent.get(pid, {}), client_id, now):
                raise PlayError(409, "turn_gone", "這一句已經處理過，紀錄已清掉。")
            active = self._active(pid)
            if active is not None:
                raise PlayError(409, "turn_in_progress", "你還有進行中的回合。", details={"turn_id": active.id})
            # RFC-0004 §2.5: voided turns cap the turns taken, until an hour after the oldest of them
            full = play_sent.wait(self.sent.get(pid, {}), now)
            if full is not None:                  # (each one more would push out an id that may be sent again)
                raise PlayError(429, "rate_limited", "今天送出的行動太多了，請晚一點再來。", retry_after=full)
            wait = self.voids.retry_after(pid, now)
            if wait is not None:
                raise PlayError(429, "rate_limited", "最近作廢的回合太多，請稍後再送。", retry_after=wait)
            if pid in self.busy or self._being_deleted(pid):
                raise PlayError(503, "server_busy", "正在處理你的另一個請求，請稍後再試。", retry_after=1)
            if not known:
                raise self._layer_unknown()
            if "zone" in body and shown != self.world.players[pid].zone_id:
                raise PlayError(409, "zone_changed", "你已經在另一個區域，行動沒有送出，請重新整理後再決定。")
            aside = self.world.fight_turn(state, text, layer, living)
            if aside in NO_ROUND:
                raise PlayError(422, aside, NO_ROUND[aside], details={"moves": self.world.fight_choices(state, layer, living)})            # (no turn, and nothing counted of it)
            if self.paused:
                raise PlayError(503, "world_paused", "世界暫停中（維護），請稍後再試。")
            if self.closing:
                raise busy("maintenance", "伺服器正在停止，請稍後再試。")
            if self.world_down is not None:
                raise busy("maintenance", WORLD_REOPENING, REOPEN_RETRY_SECONDS)
            if not self._all_told(pid):           # a correction not written yet: the new turn's record could not be either
                raise self._turn_not_kept()
            spare, tid = aside is None and self.calls.left_by(pid) > 0, "t_" + secrets.token_hex(12)
            if spare and not self.calls.room_for_another(pid, self._spares()):
                raise busy("last_turn", "你上一個回合的模型呼叫還沒結束，請稍後再送。")
            if aside is None and self.calls.full():
                raise busy("full", "伺服器忙碌中，請稍後再送。")
            quota, aside = self._begin_aside(pid, tid, aside, now)
            if aside is None and self.limits_on:
                try:
                    quota = self._take_quota(pid, "turns", now, tid)
                except OSError as failure:        # quota.json: a turn's first write when the limits are on
                    self.log(f"a turn's quota could not be written: {type(failure).__name__}")
                    raise self._turn_not_kept() from None
            zone = self.world.players[pid].zone_id
            if aside is None and len(self.queues[zone]) >= self.cfg.zone_queue_max:
                self._return_quota(pid, quota, tid)
                raise PlayError(503, "zone_busy", "這個區域現在太多人排隊，請稍後再試。", retry_after=5)
            seq = self.turn_seq.get(pid, 0) + 1
            rec = {"id": tid, "player_id": pid, "seq": seq, "client_turn_id": client_id, "action": text,
                   "format": FORMAT, "action_hash": _hash(text), "status": "queued", "zone": zone, "created_at": now,
                   "started_at": None, "finished_at": None, "narration": None, "state": None, "suggestions": None,
                   "error": None, "request_id": request_id, "quota": quota, "planner_added": 0, "commit_mark": None,
                   "commit_state": None}
            if sent_id != client_id:
                rec["client_turn_id_sent"] = sent_id
            turn = Turn(rec)
            turn.spare, turn.aside = spare, aside
            turn.staged = staged(self.scenes, body.get("staging"), zone)
            turn.deadline = time.monotonic() + self.cfg.queue_timeout_seconds
            if aside is None and self._queue_timer is None:
                timer = self._timer(self.cfg.queue_timeout_seconds, "queue timer", self._expire_queues)
                try:
                    timer.start()
                except RuntimeError as failure:
                    self._return_quota(pid, quota, tid)
                    self.log(f"the queue timer could not start: {type(failure).__name__}")
                    raise PlayError(503, "server_busy", "伺服器忙碌中，請稍後再送。", retry_after=5) from None
                self._queue_timer = timer
            self.turn_seq[pid] = seq
            turns = self.turns.setdefault(pid, [])
            turns.append(turn)
            try:
                self._write_turns(pid)
            except Exception as failure:          # noqa: BLE001 - there is no turn: the file is the one before it
                turns.remove(turn)
                self.turn_seq[pid] = seq - 1
                self._return_quota(pid, quota, tid)
                self.log(f"a new turn could not be recorded: {type(failure).__name__}")
                raise self._turn_not_kept() from None
            self.order += 1
            turn.order = self.order
            self.turn_index[tid] = turn
            if aside is None:
                self.queues[zone].append(turn)
                turn.stopped = self.calls.shut_for()
                self._changes += 1
            body_out = {"turn": {"id": tid, "client_turn_id": sent_id, "seq": seq, "status": "queued",
                                 **(self._wait(turn) if aside is None else {"position": 0}), "created_at": rfc3339(now)}}
            if aside is None:
                self._schedule()
            else:
                self._start_or_void(turn)
            return 202, body_out, self._limit_headers(pid, "turns", now)

    def _begin_aside(self, pid: str, tid: str, aside: str | None, now: float) -> tuple[dict | None, str | None]:
        """(holding the lock) (what the rate limits counted, who tells it) of a turn that goes past the queue (`SharedWorld.fight_turn`). One a writer is to
        tell is counted as any turn, and only when a writer is free and the player has turns left: else the engine tells it, and it costs nothing. All of them
        are held to FIGHT_TURNS_PER_MINUTE."""
        if aside is None:
            return None, None
        wait = self.fight_minute.retry_after(pid, now)
        if wait is not None:
            raise PlayError(429, "rate_limited", "太快了，請稍後再試。", retry_after=wait)
        if sum(t.aside is not None for t in self.running) >= FIGHT_TURNS_AT_ONCE:
            raise PlayError(503, "server_busy", "伺服器忙碌中，請稍後再送。", retry_after=1)
        self.fight_minute.take(pid, now)
        if aside == "model" and self._a_writer_is_free(pid):
            try:
                quota = self._take_quota(pid, "turns", now, tid) if self.limits_on else None
            except (PlayError, OSError):          # none left today, or it cannot be written: nobody stops in the middle of a fight for that
                return None, "engine"
            self.fight_texts.take("", time.monotonic())
            return quota, "model"
        return None, "engine"

    def _a_writer_is_free(self, pid: str) -> bool:
        """(holding the lock) Whether a turn of a fight may ask a writer now: the engine can tell it as well, so it takes no place anybody waits for. Not
        while a turn is queued, or would find no place in the pool; not past `fight_texts_per_minute`, for what a provider takes a minute is
        all players' together; and not while the provider said that it takes no more, nor while a call that this player left is under way, or fights have half
        of what may be under way at once: a provider that is slow would else be kept busy by turns that wait for it FIGHT_TEXT_SECONDS alone."""
        now = time.monotonic()
        if self.calls.left_by(pid) or self._fights_have_their_half():
            return False
        return self.calls.turn_opens() <= time.monotonic() and not self.calls.full() and not any(t.status == "queued" for queue in self.queues.values() for t in queue) \
            and sum(t.aside != "engine" for t in self.running) < self.cfg.max_running_turns and self.fight_texts.retry_after("", now) is None

    def _fights_have_their_half(self) -> bool:
        """(holding the lock) Whether the calls that turns left, and those of the fights that are being written, are half of what may be under way at once."""
        return self.calls.left_by() + sum(t.aside == "model" or t.asks for t in self.running) >= max(1, self.calls.limit // 2)

    def _may_ask(self, turn: Turn) -> bool:
        """(never holding the service lock) Whether a turn of a fight may ask its writer now. One that was let past the queue as such has been counted; one
        that waited in it as another, and is one now that somebody brought the foe there, is held to all that any is: so many a minute, half of the calls, none beside one
        its player left, and FIGHT_TEXT_SECONDS."""
        if turn.aside is not None:
            return turn.aside == "model"
        with self.lock:
            now = time.monotonic()
            if self.fight_texts.retry_after("", now) is not None or self.calls.left_by(turn.player) or self._fights_have_their_half():
                return False
            self.fight_texts.take("", now)
            turn.asks, turn.box["fight_until"] = True, now + FIGHT_TEXT_SECONDS
            return True

    @staticmethod
    def _costs_nothing(turn: Turn, fight: dict | None) -> bool:
        """Whether a committed turn is one of a fight that cost no model: none was asked, or the one that was did not get there or was refused. One that is under way
        still comes back later, answered and paid for, though the engine told the turn meanwhile; one whose answer was cut short was paid for as well."""
        return fight is not None and not fight["asked"] and not turn.box.get("left") and not turn.box.get("spent")

    def _spares(self) -> int:
        """(holding the lock) The turns under way that were taken although their player had left a call. A cancelled one's
        own call is counted as left already."""
        return sum(turn.spare and not turn.ended and not turn.cancelled.is_set() for queue in self.queues.values() for turn in queue)

    @staticmethod
    def _turn_not_kept() -> PlayError:
        return PlayError(503, "server_busy", "暫時無法記錄這個回合，沒有送出，請稍後再送。", retry_after=5)

    def _schedule(self) -> None:
        """(holding the lock) Start what may start while the pool has room: of every zone where fewer than `zone_running_max`
        run (and none, while one there handles the end of a day: `SharedWorld.day_owed`; or while a save of one there runs past
        its time: it left the pool, not the zone) the first that waits, whichever of them `_next` says; nobody while the model
        provider takes no more (`play_pace`: they wait in the queue, where their time does not run). Streams wake to see
        the waits that changed."""
        self._changes += 1
        self.lock.notify_all()
        if self.closing or self.world_down is not None:
            return
        failed = set()
        while sum(t.aside is None for t in self.running) < self.cfg.max_running_turns:
            heads = []
            for zone, queue in self.queues.items():
                if zone in failed:
                    continue
                waiting = next((t for t in queue if t.status == "queued"), None)
                inside = [t for t in queue if t.status != "queued"]
                if waiting is not None and not any(t in self.saving or t.alone for t in inside) \
                        and len(inside) < (1 if self.world.day_owed(zone) else self.cfg.zone_running_max):
                    heads.append((len(inside), waiting))
            turn = self._next(heads, time.monotonic())
            if turn is None:
                break
            if turn.deadline - turn.stopped <= time.monotonic() - self.calls.shut_for():
                self._void(turn, "queue_timeout")
                continue
            if not self.calls.keep(turn.id):
                break
            turn.alone = self.world.day_owed(turn.rec["zone"])
            if not self._start_or_void(turn):
                failed.add(turn.rec["zone"])
        self.calls.turns_wait = any(t.status == "queued" for queue in self.queues.values() for t in queue)

    def _start_or_void(self, turn: Turn) -> bool:
        try:
            self._start(turn)
            return True
        except Exception as failure:              # noqa: BLE001 - this turn ends; the others go on
            self.log(f"a turn could not be started: {type(failure).__name__}")
            self.running.discard(turn)
            self.calls.release(turn.id)
            if not turn.ended:
                self._void(turn, "internal")
            return False

    def _start_waiting(self) -> None:
        """(the periodic work) Start a turn that waits at the head of its queue though the pool has room. `_schedule` starts
        the heads there are when something changes; the turn behind one that could not be started was none yet. A round
        tries one of a zone, so while no thread can be had the queues are not emptied at once."""
        with self.lock:
            if not self.closing and self.world_down is None and sum(t.aside is None for t in self.running) < self.cfg.max_running_turns \
                    and any(t.status == "queued" for q in self.queues.values() for t in q):
                self._schedule()

    def _reserve(self) -> float:
        return min(COMMIT_RESERVE_SECONDS, self.cfg.turn_timeout_seconds / 4)

    def _start(self, turn: Turn) -> None:
        self.running.add(turn)
        turn.was_running = True
        turn.rec["status"] = "running"
        turn.rec["started_at"] = self.now()
        self._arm(turn)
        self._save_turns(turn.player)
        self.lock.notify_all()
        self._thread("turn", self._run, turn)

    def _arm(self, turn: Turn) -> None:
        """(holding the lock) The turn's time, `turn_timeout_seconds` from now: its deadline, its check time, the end of its
        model calls (a little before: a turn whose rewrite took too long still commits what it had) and its
        timer (any timer it had is cancelled)."""
        turn.deadline = time.monotonic() + self.cfg.turn_timeout_seconds
        turn.check_by = turn.deadline - self._reserve()
        turn.model_by = turn.check_by - self._reserve() * MODEL_ENDS_BEFORE
        for timer in turn.timers:
            timer.cancel()
        turn.armed += 1                   # a timer of an earlier arming that fires all the same is not this one
        timer = self._timer(self.cfg.turn_timeout_seconds, "turn timer", self._turn_timeout, turn, turn.armed)
        turn.timers = [timer]
        timer.start()

    def _reach_world(self, turn: Turn) -> bool:
        """(the turn's thread, never holding the service lock) Wait until the world can be entered: a save of another
        zone's turn holds the world lock while it writes, and one past its time (`saving`) may hold it long after this
        turn was let into the pool. The turn's time runs from when it reached the world (`_arm` again; it is
        milliseconds after the start unless a save held the world), so it is never spent waiting for another turn's
        save; meanwhile its timer does not void it (`_turn_timeout`). A retention sweep's trim of the player's layer
        (`trimming`: counted before the turn was sent) is waited for too, under the turn's time: the trim holds the
        player in the world, where the turn would be refused (`PlayerBusy`). From the turn on no sweep trims the
        player (`_keep_counts`), so the turn then meets no trim in the world. False when the turn ended meanwhile."""
        try:
            self.world.committed_mark(turn.player)          # the world lock, taken and released
        except Exception:                         # noqa: BLE001 - `act` says what is wrong
            pass
        with self.lock:
            while turn.player in self.trimming and not turn.ended and not self.closing:
                self.lock.wait(1)                 # `_trim` lets go with notify_all; the turn timer bounds it
            if turn.ended:
                return False
            turn.entered = True
            if not self.closing:
                self._arm(turn)
            return True

    def _expire_queues(self) -> None:
        """One timer for all zones; time spent waiting for the provider does not count."""
        with self.lock:
            while not self.closing:
                waiting = [turn for queue in self.queues.values() for turn in queue if turn.status == "queued"]
                if not waiting:
                    self._queue_timer = None
                    return
                now = time.monotonic() - self.calls.shut_for()
                left = min(turn.deadline - turn.stopped for turn in waiting) - now
                if left > 0:
                    self.lock.wait(left)
                    continue
                for turn in waiting:
                    if turn.deadline - turn.stopped <= now:
                        self._void(turn, "queue_timeout")
                self._schedule()

    def _turn_timeout(self, turn: Turn, armed: int | None = None) -> None:
        """The turn's deadline. A turn still deciding is voided. One whose save is under way (the world was let to
        write it) cannot be stopped and is never voided: past its time it says `commit_unknown` (never committed nor
        voided while the save runs, not cancellable) and leaves the pool, so the other zones' turns go on; it ends as
        the world decides when the save returns. Its own zone's next turn starts then: the world plays a zone's turns
        one after another (it holds the zone for the save), so starting it sooner would only move the wait inside the
        world, a thread for each turn sent meanwhile; the queued turns keep their own queue timeouts. Another zone's
        turn let into the pool meanwhile waits for the world the save holds: its time runs from when it reaches the
        world (`_reach_world`), and a timer that fires before then does not void it. `armed` is the arming of the
        turn's time the timer was made for: a timer `_arm` replaced (its `cancel()` too late: it fired, and waited for
        the lock while the time was armed again) does nothing."""
        with self.lock:
            if turn.ended or self.closing:
                return
            if turn.rec.get("commit_unknown"):    # its save is over, or known to be late: a timer that fired as it was
                return                            # cancelled never counts it as `saving` again (no reopen would run)
            if armed is not None and armed != turn.armed:
                return
            if not turn.entered and self.saving:
                # still waiting for the world, which a save past its time holds: its time starts when it gets in
                self.log("a turn waits for the world while another turn's save runs past its time")
                return
            if turn.committing:
                turn.overdue = True
                self.log("a turn's save ran past its time")
                turn.rec["commit_unknown"] = True
                self.running.discard(turn)
                self.saving.add(turn)
                self._save_turns(turn.player)
                self._schedule()
                return
            turn.timed_out = True
            turn.cancelled.set()
            self._void(turn, self._void_cause(turn, None))
            self._schedule()

    def _too_large(self, turn: Turn, written) -> bool:
        """(holding the lock) Whether a record this turn may still get would take more than half its player's file
        (RFC-0004 §2.15), the largest of them counted: let commit and not known yet, committed or corrected with
        its whole text, voided with what it was let commit with. So the newest end and the turn after it always fit
        together, and neither is ever dropped for room."""
        rec = turn.rec
        end = dict(rec, finished_at=self.now(), commit_unknown=True)
        records = [end, dict(end, status="committed", narration=written.text, state=rec["commit_state"], corrected=True,
                             suggestions=clean_suggestions(written.choices)),
                   dict(end, status="voided", void_reason="server_restarted", error=self._error_object(
                       "internal", max(VOID_MESSAGES.values(), key=len), rec.get("request_id")))]
        seq = self.turn_seq.get(turn.player, 0)
        return max(len(encode({"player_id": turn.player, "seq": seq, "turns": [r]})) for r in records) + RECORD_SLACK_BYTES > TURN_FILE_BYTES // 2

    def _commit_check(self, turn: Turn, mark: str, player: PlayerState, written=None):
        """Called by the world under its lock, before anything of the turn is written: the turn commits only while it
        is still running, not cancelled, before its check time and the server is not stopping. The turn's commit mark
        is written to its record first, with the player state the commit is about to write (`player`, as `/me` gives
        it: `commit_state`), whether the engine told it itself and what it adds to the planner's history (`commit_note`), whether
        a step of it could not be confirmed (`unconfirmed`), and what its text is made of (`written`: the structure and the hashes,
        `play_text.kept`, no word of the text), and a record that cannot be written, or would be too large (`_too_large`), refuses the turn.
        So after a stop the record and the
        world agree on whether the turn was committed, and a turn found committed later (a restart, a reopen, a
        correction) says the state of its commit, wherever the player went since (RFC-0004 §2.5)."""
        with self.lock:
            if turn.ended or turn.cancel_requested or turn.timed_out or self.closing \
                    or time.monotonic() >= turn.check_by:
                return REFUSED_AT_COMMIT
            before = dict(turn.rec)
            turn.rec.update(commit_state=self._state_from(player), commit_mark=mark, commit_note=None if written is None else {
                "engine_told": bool(written.told_by_engine), "planner_added": written.planner_added})
            if written is not None and written.unconfirmed:
                turn.rec["unconfirmed"] = True
            fight = getattr(written, "fight", None)
            if fight is not None and "now" in fight:       # a page draws it, and offers its moves, from the turn it changed in on
                turn.rec["commit_state"]["fight"] = fight["now"]
            if self._costs_nothing(turn, fight):  # (kept: a stop before the turn's end is written gives its quota back all the same)
                turn.rec["free"] = True
            if fight is not None and written.passing:
                turn.rec["passing"] = True
            refused = RECORD_FAILED_AT_COMMIT
            try:
                if written is None:               # (a world that does not say: told as a record of before)
                    turn.rec.pop("format", None)
                else:
                    turn.rec.update(kept(written), **({"trade": written.trade} if written.trade else {"no_trade": True} if written.no_trade else {}),
                                    **({"made_up": written.made_up} if written.made_up else {}))
                    if self._too_large(turn, written):
                        refused = RECORD_TOO_LARGE_AT_COMMIT
                        raise StoreError("the record would take more than half of its file")
                self._write_turns(turn.player)
            except Exception as failure:          # noqa: BLE001 - the turn is refused: nothing is written (a text no
                turn.rec.clear()                  # file can hold among them)
                turn.rec.update(before)
                self.log(f"a turn's record could not be written at its commit: {type(failure).__name__}")
                return refused
            turn.committing = True
            self.calls.release(turn.id)               # it asks for no more
            # Pair this layer with its helper even between player installation and _save_over.
            self.before_save = turn, self.world.layer, self.world.players[player.player_id]
            return None

    def _run(self, turn: Turn) -> None:
        """A turn's thread: play it, then record how it ended. Whatever happens, the turn ends `committed` or `voided`
        (or `commit_unknown`, until the reopen decides) and leaves the pool and `saving` (its thread is done: no save of
        it is under way), and the queues go on."""
        try:
            self._play(turn)
        except BaseException as failure:          # noqa: BLE001 - one line, never the text
            self.log(f"a turn failed: {type(failure).__name__}")
            self._after_failure(turn)
        finally:
            with self.lock:
                self.running.discard(turn)
                self.saving.discard(turn)
                self._schedule()

    def _needs_reopen(self) -> str | None:
        return getattr(self.world, "needs_reopen", None)

    def _after_failure(self, turn: Turn) -> None:
        """A turn whose play raised (an interrupt, say). One that was let commit is judged by what the world and its
        file hold (`_settle`); any other wrote nothing and is voided `internal`. A world that must be opened again
        (it could not tell whether a write of it happened) is, at once."""
        if isinstance(turn.rec.get("commit_mark"), str):
            self._settle(turn)
            return
        down = self._needs_reopen()
        if down is not None:
            self._world_failed(WorldNeedsReopen(down))
        with self.lock:
            if not turn.ended:
                self._void(turn, "internal")
                self._schedule()

    def _settle(self, turn: Turn, retries: tuple[str, ...] = ()) -> None:
        """How a turn that was let commit ended, when the world did not answer `committed` (its save failed, its play
        raised). RFC-0004 §2.5: a record with a commit mark is voided only once world.json was read and does not hold
        the mark, and then as `internal`, whatever else ran out meanwhile (its time, the server). The world holding
        the mark makes it committed. Anything else is not known: world.json cannot be read, or holds a mark this world
        does not. Then the turn is `commit_unknown` and the world, which takes no write from here on, is opened again
        from the disk: that decides (`_reopen`), or the next start does.

        The world is asked before the service lock is taken (LOCK ORDER, see the class): another zone's commit holds
        the world lock while its `commit_check` waits for the service lock."""
        world, down, held = self.world, self._needs_reopen(), False
        if down is None:
            held = self._world_holds_quietly(turn)
            if not held and self._disk_holds(world, turn) is not False:
                down = world.needs_reopen = "world.json does not say that a turn let commit was not committed"
                self._world_holds_quietly(turn)       # the world lock once more: a write under way there has ended
        if down is not None:
            self._commit_unknown(turn, WorldNeedsReopen(down))
            return
        with self.lock:
            if turn.ended:
                return
            if held:
                self.log("a turn the world committed failed afterwards; it is committed")
                self._recover_commit(turn)
            else:
                self._void(turn, "internal", retries=retries)
            self._schedule()

    @staticmethod
    def _disk_holds(world: SharedWorld, turn: Turn) -> bool | None:
        """(never holding the service lock) Whether world.json, as it is on the disk now, holds the turn's commit mark;
        None when it cannot be read (READ_BACK_TRIES times, as the world reads its own writes back). No lock is needed:
        the file is replaced whole, and only this player's turns change their mark."""
        for _ in range(READ_BACK_TRIES):
            try:
                return world.save.read_world()["commits"].get(turn.player) == turn.rec.get("commit_mark")
            except Exception:                     # noqa: BLE001 - read again, then not known
                continue
        return None

    def _world_holds_quietly(self, turn: Turn) -> bool:
        """(never holding the service lock) `_world_holds`, a failure taken as no: `_settle` then asks the disk."""
        try:
            return self._world_holds(turn)
        except Exception:                         # noqa: BLE001 - never a reason to void it
            return False

    def _play(self, turn: Turn) -> None:
        pid = turn.player
        if not self._reach_world(turn):
            return
        if turn.aside is not None:
            turn.box["fight_until"] = time.monotonic() + FIGHT_TEXT_SECONDS
        models = _with_deadline(turn.usage.metered(self.models), turn.model_by, turn.cancelled, turn.box, self.calls, pid, self.decisions)
        text_model = models.text if isinstance(models, ModelSet) else models
        result, failure = None, None
        turn.answers, turn.began = self.calls.answered, time.monotonic()
        with self.lock:
            withheld = tuple(self.withheld.get(pid, ()))
        if turn.aside is None and not is_configured(text_model):
            failure = "model_unavailable"           # no model: the engine would not play the turn at all
        else:
            try:
                result = self.world.act(pid, turn.rec["action"], models,
                                        commit_check=lambda mark, player, written: self._commit_check(
                                            turn, mark, player, written),
                                        character=self._character_for_writer(pid), withheld=withheld,
                                        elsewhere=self.zones.keys() - self.closed_zones,
                                        again=lambda: self._time_for_another(turn), staged=turn.staged, check_flags=self.cfg.check_flags,
                                        aside=turn.aside, may_ask=lambda: self._may_ask(turn))
            except CommitUnknown as unknown:
                self._commit_unknown(turn, unknown)
                return
            except Exception as caught:            # noqa: BLE001 - one line, never the text
                if not isinstance(caught, WorldNeedsReopen):
                    self.log(f"a turn failed: {type(caught).__name__} ({turn.rec['request_id']})")
                # judged by the world (a write it could not judge; a failure after it wrote the turn: its memory)
                self._after_failure(turn)
                return
            finally:
                self._save_over(turn)             # however it ended: the world has in hand what it holds, or held before
            if not result.committed and isinstance(turn.rec.get("commit_mark"), str):
                self._settle(turn, result.retries)  # let commit, and its save failed
                return
        if result is not None and (result.memory_left_out or result.memory_failed):
            self._log_memory_left_out(result.memory_left_out, result.memory_failed)
        # the suggestions are the choices the turn's text offers
        suggestions = clean_suggestions(result.choices) if result is not None and result.committed else []
        if result is not None and result.committed:
            self._log_writing(turn, result)
        with self.lock:
            if result is not None and result.committed:
                if turn.ended:                       # the world holds it: it is committed, whatever said otherwise
                    self.log("a turn the world committed had been marked otherwise")
                # what the turn added to the planner's history, as the world says (a length difference is 0 once
                # that history is full, and another change of it between two readings would count too)
                turn.rec["planner_added"] = result.planner_added
                if result.mended_chars:
                    turn.rec["mended_chars"] = result.mended_chars
                self._commit(turn, result.text, suggestions)
                return
            if turn.ended:
                return                              # voided already (a deadline)
            if failure is None:
                failure = "server_restarted" if self.closing else self._void_cause(turn, result)
            reason = None
            retries = result.retries if result is not None else ()
            if failure == "rule_violation" and result is not None:
                reason = result.reason          # what the engine refused it for: a code, never a name or the narration
            self._void(turn, failure, reason=reason, retries=retries)

    def _time_for_another(self, turn: Turn) -> bool:
        """Whether a turn that the world had overtaken by its commit is played once more: only where turns of a zone run beside
        each other, and with as much time left for its models as it has taken."""
        now = time.monotonic()
        if turn.aside is not None or self.cfg.zone_running_max < 2 or turn.cancelled.is_set() or now + (now - turn.began) > turn.model_by:
            return False
        self.log(f"a turn is played again, the world had changed ({self._turn_ids(turn)})")
        return True

    def _log_memory_left_out(self, left, failed=()) -> None:
        """(`TurnResult.memory_left_out`, `memory_failed`) One line for each NPC some of whose groups of memory, or whose
        whole memory, a day's consolidation could not read or write: how many and the classes of what went wrong. Never
        whose groups they are, nor the turn that met them (another player's, as a rule)."""
        lines = [f"{safe_line(npc_id)[:120]}: none of its memory was consolidated ({safe_line(why)[:200]}); it stays as it "
                 "is and the next consolidation tries again" for npc_id, why in failed]
        lines += [f"{safe_line(npc_id)[:120]}: {len(why)} group(s) of memory were left out of a consolidation "
                  f"({', '.join(sorted(set(why)))[:200]}) and stay as they are; the next one tries again"
                  for npc_id, why in left]
        for line in lines[:NOTES_LOGGED]:
            self.log(line)
        if len(lines) > NOTES_LOGGED:
            self.log(f"{len(lines) - NOTES_LOGGED} more NPC(s) with memory left out of a consolidation")

    def _log_writing(self, turn: Turn, result) -> None:
        """One log line for a committed turn whose writing did not go as it should, in codes, counts and ids alone. It
        was committed with fewer usable choices than a turn offers (`short_choices`; `as it was` before a rewrite that came to
        nothing), or it came right when written
        again: what each attempt before was refused for, and at which attempt it did; or nothing better came of that, and
        it was committed as it was before (`rewrite_failed`); or no attempt could be used and the player had only looked
        (`told_by_engine`). Never two of these lines, so the second counts the turns a
        rewrite put right. A plan that was made again is a line of its own, and so is a flag that was looked at once more and not
        established (`flag_doubt`)."""
        planned = [code for code in result.retries if code.startswith("plan_")]
        written = [code for code in result.retries if not code.startswith("plan_")]
        if result.fight is not None and written:                  # (its round counts whoever told it: nothing of it was void)
            how = "told by the engine" if result.fight["told_by"] == "engine" else "written again"
            self.log(f"a turn of a fight was {how}: {', '.join(written)} ({self._turn_ids(turn)})")
            return
        if planned and not result.told_by_engine:
            self.log(f"a turn was planned again: {', '.join(planned)} ({self._turn_ids(turn)})")
        if result.flag_doubt:
            self.log(f"a flag was not established: {result.flag_doubt} ({self._turn_ids(turn)})")
        if result.told_done:
            self.log(f"a turn may tell as done what was not, and says so: {result.told_done} ({self._turn_ids(turn)})")
        if result.told_by_engine:
            self.log(f"a turn that only looks was told by the engine: {', '.join(result.retries)} ({self._turn_ids(turn)})")
        elif result.short_choices:
            self.log(f"a turn was committed short of choices: {REASON_BAD_OUTPUT}choices ({len(result.choices)} offered, "
                     f"{self._turn_ids(turn)}{self._after(written)}{', as it was' if result.rewrite_failed else ''})")
        elif result.rewrite_failed:
            self.log(f"a turn was committed as it was before it was written again: {', '.join(written)} "
                     f"({self._turn_ids(turn)})")
        elif written:
            self.log(f"a turn was written again: {', '.join(written)} (right at attempt {len(written) + 1}, "
                     f"{self._turn_ids(turn)})")

    @staticmethod
    def _after(retries) -> str:
        return f", after {', '.join(retries)}" if retries else ""

    @staticmethod
    def _turn_ids(turn: Turn) -> str:
        return f"turn {turn.id}, request {turn.rec.get('request_id')}, zone {turn.rec['zone']}"

    def _void_cause(self, turn: Turn, result) -> str:
        """Why a turn that was never let commit is voided (one that was is `_settle`'s)."""
        notes = "\n".join(result.notes) if result is not None else ""
        if self.world_down is not None and not turn.cancel_requested:
            return "internal"                       # refused by a world that must be opened again
        if turn.cancel_requested:
            return "cancelled"
        if result is not None and result.cause == "closed":
            return "internal"                       # the same world, before this service has heard of it
        service = result is not None and result.cause == "service"
        if (service and turn.box.get("busy")) or (turn.timed_out and (turn.box.get("held") or turn.box.get("busy"))):
            return "provider_busy"                  # its last call never went out: the provider took no more in its time
        if turn.timed_out or time.monotonic() >= (turn.model_by if service else turn.check_by):
            return "turn_timeout"
        if service:
            return "model_unavailable"
        if CAST_REVALIDATION_REFUSED in notes or FLAGS_REVALIDATION_REFUSED in notes:
            return "revalidation_failed"
        if any(note in notes for note in (REFUSED_AT_COMMIT, RECORD_FAILED_AT_COMMIT, RECORD_TOO_LARGE_AT_COMMIT)):
            return "internal"
        return "rule_violation"

    def _finish(self, turn: Turn) -> None:
        """(holding the lock) The turn runs no more, however it ended: its timers, its place in the pool, its queue."""
        for timer in turn.timers:
            timer.cancel()
        turn.timers = []
        self.running.discard(turn)
        self.saving.discard(turn)
        self.calls.release(turn.id)
        queue = self.queues.get(turn.rec["zone"], [])
        if turn in queue:
            queue.remove(turn)

    def _end(self, turn: Turn, **final) -> None:
        """(holding the lock) A turn's end (RFC-0004 §2.5): its whole final record (`final`: the status and all that
        comes with it, over what the record held) is written first, and only a written one is told, on the turn and in
        its stream. So what was told is what a restart finds. One that cannot be written is nobody's to see: the turn
        stays `running` (a queued one too: it left its queue) and its player's one turn in progress, while it is
        written again every END_RETRY_SECONDS (`_retry_ends`) until it is, or the server stops and the next start
        judges the record it finds. Nothing else waits for it: the turn left the pool and its zone's queue. `refund` is
        the quota this end gives back, once written; an end decided before and not written yet is replaced whole.

        Once the server has stopped (`_shut`) nothing is decided: the turn stays as its record on the disk says, and
        the next start judges it."""
        self._finish(turn)
        if self._shut:
            return
        if final["status"] == "committed" and turn.began is not None and turn.aside is None:
            self.usual.append(time.monotonic() - turn.began)
        if final["status"] == "committed" and turn.void_stamp is not None:     # voided until the world said otherwise
            self.voids.give_back(turn.player, turn.void_stamp)
            turn.void_stamp = None
        refund = self._turn_refund(turn, final)
        if refund:
            final["quota"] = None
        turn.ending = dict(turn.rec, finished_at=self.now(), **final)
        turn.ending.pop("commit_unknown", None)
        turn.refund = refund
        self.unwritten.add(turn)                      # until `_write_end` takes it out, whatever stops it
        try:
            failure = self._write_end(turn)
        finally:
            if turn in self.unwritten:
                if turn.status == "queued":
                    turn.rec["status"] = "running"
                self._time_next_try()
        if failure is not None:
            self.log(f"a player's turn record could not be written: {type(failure).__name__}")

    def _write_end(self, turn: Turn) -> Exception | None:
        """(holding the lock, which every reader of a record takes) Write the turn's end; written, it is the turn's
        record and is told, else the record is what it was. What the write failed with, or None."""
        before, turn.rec = turn.rec, turn.ending
        written = False
        try:
            self._write_turns(turn.player)
            written = True
        except Exception as failure:              # noqa: BLE001 - tried again
            return failure
        finally:
            if not written:
                turn.rec = before
        turn.ending = None
        self.unwritten.discard(turn)
        if not turn.rec.get("free") or turn.usage.asked or turn.usage.open:         # (else it cost no call, and there are as many as a player likes)
            self.usage.turn_ended(turn)
        quota, turn.refund = turn.refund, None
        self._return_quota(turn.player, quota, turn.id, refund=not turn.rec.get("free"))
        self.lock.notify_all()
        return None

    def _time_next_try(self) -> None:
        """(holding the lock) The next try at the ends that could not be written, on a timer of its own: the periodic
        work may be waiting for one of these very turns (a deletion does)."""
        if self._end_timer is not None or self.closing:
            return
        timer = self._timer(END_RETRY_SECONDS, "turn record", self._retry_ends)
        try:
            timer.start()
        except RuntimeError:                      # no thread now: the next tick tries
            return
        self._end_timer = timer

    def _write_ends(self) -> None:
        """Try once more to write every end that could not be (none once the server has stopped)."""
        with self.lock:
            if self._shut:
                return
            for turn in list(self.unwritten):
                self._write_end(turn)

    def _retry_ends(self) -> None:
        with self.lock:
            self._end_timer = None
            self._write_ends()
            if self.unwritten:
                self._time_next_try()

    def _commit(self, turn: Turn, text: str, suggestions: list | None) -> None:
        final = {"corrected": True} if turn.status == "voided" else {}         # told voided: its stream says so first
        self._end(turn, status="committed", narration=text, state=self._committed_state(turn),
                  suggestions=list(suggestions or []), error=None, commit_state=None, commit_note=None, **final)
        self._schedule()

    def _turn_refund(self, turn: Turn, final: dict) -> dict | None:
        """Under the lock, decide once for this end. Only a written end returns the quota and counts the daily refund."""
        code = final["error"]["code"] if final["error"] else "committed"
        if code == "committed":
            if turn.rec.get("free"):
                code = "free"
            elif (turn.rec.get("commit_note") or {}).get("engine_told"):
                code = "engine_told"
        elif code == "cancelled" and not turn.was_running:
            code = "queued_cancel"
        policy = TURN_REFUNDS[code][bool(turn.box.get("narrated"))]
        if code == "provider_busy" and policy == "hourly":
            final["error"].update(message=UNFINISHED_MESSAGE, details={"unfinished": True})
        if final["status"] == "voided" and not (code == "provider_busy" and policy == "daily"):
            self._count_void(turn, code)
        quota = turn.rec.get("quota")
        if not quota or policy == "charge":
            return None
        if policy == "free":
            return quota
        if self.daily is not None and self.daily.count_on(turn.player, "turn_refunds", quota["day"]) >= self.cfg.rate_limits.turns_per_day:
            return None
        if policy == "hourly" and not self._may_refund(turn.player):
            return None
        return quota

    def _void(self, turn: Turn, code: str, *, reason: str | None = None,
              retries: tuple[str, ...] = ()) -> None:
        """(holding the lock) A turn ends voided for `code`, what the player is told. `reason` is what the operator sees
        beside it, finer for a `rule_violation` (`TurnResult.reason`; `code` itself without one): kept in the turn's
        record as `void_reason`, in no answer of the API, and said in one log line of ids and codes alone, with what the
        writer's attempts before the last were written again for (`retries`)."""
        reason = reason or code
        self.log(f"a turn was voided: {reason} ({code}, {self._turn_ids(turn)}{self._after(retries)})")
        self._end(turn, status="voided", void_reason=reason,
                  error=self._error_object(code, VOID_MESSAGES[code], turn.rec.get("request_id")))

    def _count_void(self, turn: Turn, code: str) -> None:
        """The first miss after a response counts; a cold start and sustained silence do not."""
        silent = turn.began is not None and self.calls.answered == turn.answers and (
            code in ("model_unavailable", "turn_timeout")
            or code == "cancelled" and time.monotonic() - turn.began >= CANCEL_OUTAGE_SECONDS)
        outage = silent and self.silent_at == turn.answers
        if silent:
            self.silent_at = turn.answers
        if code != "server_restarted" and not outage and turn.void_stamp is None:
            turn.void_stamp = self.voids.take(turn.player, self.now())

    def _may_refund(self, pid: str) -> bool:
        """(holding the lock) Take one of the player's `refunds_per_hour`; False when there is none left."""
        now = self.now()
        if self.refunds.retry_after(pid, now) is not None:
            return False
        self.refunds.take(pid, now)
        return True

    def cancel_turn(self, pid: str, turn_id: str, still=None) -> tuple[int, dict]:
        with self.lock:
            if still is not None:
                still()
            if self.players[pid].get("character") is None or pid not in self.world.players:
                raise PlayError(409, "no_character", "請先建立角色。")       # before any word about the turn (§2.9)
            turn = self._own_turn(pid, turn_id)
            if turn.status == "voided":               # first: a turn let commit may have been voided after all
                raise PlayError(409, "turn_finished", "這個回合已經結束。")
            if turn.rec.get("commit_unknown") and turn.status == "running":
                raise PlayError(409, "commit_unknown", COMMIT_UNKNOWN[1])
            if turn.status == "committed" or turn.committing:
                raise PlayError(409, "turn_already_committed", "這個回合已經提交，不能取消。")
            if self._shut:
                raise busy("maintenance", "伺服器正在停止，請稍後再試。")
            if turn.status == "queued":
                self._void(turn, "cancelled")
                self._schedule()                      # (not written yet: still `running`, as a cancellation asked for)
                return 200 if turn.status == "voided" else 202, {"turn": self.turn_object(turn)}
            turn.cancel_requested = True
            turn.cancelled.set()
            return 202, {"turn": self.turn_object(turn)}

    # ------------------------------------------------------------------ streams (RFC-0004 §2.7)

    def open_stream(self, pid: str) -> None:
        with self.lock:
            if self.streams.get(pid, 0) >= self.cfg.max_streams_per_player:
                raise PlayError(429, "too_many_streams", "串流連線太多，請關掉其他分頁再試。")
            if self.streams_total >= self.cfg.max_streams:
                raise busy("full", "伺服器忙碌中，請稍後再試。")
            self.streams[pid] = self.streams.get(pid, 0) + 1
            self.streams_total += 1

    def close_stream(self, pid: str) -> None:
        with self.lock:
            self.streams[pid] = max(0, self.streams.get(pid, 0) - 1)
            self.streams_total = max(0, self.streams_total - 1)

    def stream_lifetime(self) -> float:
        return self.cfg.queue_timeout_seconds + self.cfg.turn_timeout_seconds + 30

    def _turn_events(self, turn: Turn) -> list[dict]:
        """(holding the lock) A turn's stream as its record says it now (the module docstring: ids fixed by what each
        event is)."""
        rec = turn.rec
        if rec["status"] == "queued":
            return [self._queued_event(turn)]
        out = []
        if rec.get("started_at") is not None:
            out.append({"id": STARTED_ID, "event": "started", "data": {}})
        if rec.get("commit_unknown"):
            out.append({"id": UNKNOWN_ID, "event": "commit_unknown",
                        "data": {"code": COMMIT_UNKNOWN[0], "message": COMMIT_UNKNOWN[1]}})
        if rec["status"] == "committed":
            text, passages = told(rec)
            text = text or ""
            parts = segments(text)
            first = END_ID
            if rec.get("corrected"):                # past a `voided` it may have sent: the client is told
                out.append({"id": CORRECTED_ID, "event": "corrected",
                            "data": {"code": CORRECTED[0], "message": CORRECTED[1]}})
                first = CORRECTED_ID + 1
            out += [{"id": first + i, "event": "narration", "data": {"segment": i, "text": part}}
                    for i, part in enumerate(parts)]
            out.append({"id": first + len(parts), "event": "committed",
                        "data": {"narration": text, "passages": passages, "state": rec.get("state"),
                                 "suggestions": list(rec.get("suggestions") or []), **self._unconfirmed(rec), **_dealt(rec)}})
        elif rec["status"] == "voided":
            out.append({"id": END_ID, "event": "voided", "data": {"error": self._told_error(rec)}})
        return out

    @staticmethod
    def _message_events(message: dict) -> list[dict]:
        if message.get("status") == "answered":
            parts = segments(message.get("reply") or "")
            return [{"id": i + 1, "event": "reply", "data": {"segment": i, "text": p}} for i, p in enumerate(parts)] \
                + [{"id": len(parts) + 1, "event": "done", "data": {"text": message.get("reply") or ""}}]
        if message.get("status") == "failed":
            return [{"id": 1, "event": "failed", "data": {"error": message.get("error")}}]
        return []

    def check_stream(self, pid: str, kind: str, ident: str) -> None:
        """404 for a turn or a message that is not this player's (as if it did not exist)."""
        with self.lock:
            if kind == "turn":
                self._own_turn(pid, ident)
            else:
                self._own_message(pid, ident)

    def wait_stream(self, pid: str, session_key: str, kind: str, ident: str, sent: int,
                    timeout: float, held: bool | None = False) -> tuple[list, bool]:
        """(the events whose id is past `sent`, and one without an id (`held`) when whether the turn waits for the provider is another
        than the stream said last (None: that is not known here, for it goes on from another); whether the stream is done: it ended, the turn or message is gone, the
        session no longer lets the player in, or the server is stopping), waiting at most `timeout` for one."""
        def look():
            try:
                if kind == "turn":
                    turn = self._own_turn(pid, ident)
                    fresh, now = [e for e in self._turn_events(turn) if e["id"] > sent], bool(turn.box.get("held"))
                    if turn.status == "running" and now != held:
                        fresh.append({"id": None, "event": "held", "data": {"held": now}})
                    return fresh, turn.status in TERMINAL
                found = self.message_index.get(ident)
                if found is not None and found[0] == pid and found[1]["status"] == "pending":
                    created = found[1].get("created_at")
                    return [], created is not None and created < self._support_cutoff(self.now())
                message = self._own_message(pid, ident)
                return [e for e in self._message_events(message) if e["id"] > sent], True
            except PlayError:
                return [], True
        until = time.monotonic() + max(0.0, timeout)
        with self.lock:
            while True:
                if not self.session_live(session_key):
                    return [], True
                fresh, done = look()
                ended = done or self.closing
                if fresh or ended:
                    return fresh, ended
                left = until - time.monotonic()
                if left <= 0:
                    return [], False
                self.lock.wait(self._next_word(self.turn_index[ident], left) if kind == "turn" else left)

    # ------------------------------------------------------------------ support (RFC-0004 §2.11)

    def _messages_of(self, pid: str) -> dict:
        return self.messages.setdefault(pid, {"seq": 0, "messages": []})

    def _support_cutoff(self, now: float) -> float:
        return now - self.cfg.support_retention_days * 86400

    def _own_message(self, pid: str, message_id: str) -> dict:
        found = self.message_index.get(message_id)
        if found is None or found[0] != pid or found[1]["created_at"] < self._support_cutoff(self.now()):
            raise PlayError(404, "message_not_found", "找不到這則訊息。")
        return found[1]

    @staticmethod
    def message_object(message: dict) -> dict:
        """One message and its reply, in one object: `reply` while answered, `error` once failed, else null."""
        return {"id": message["id"], "at": rfc3339(message["created_at"]), "text": message["text"],
                "status": message["status"],
                "reply": message.get("reply") if message["status"] == "answered" else None,
                "error": message.get("error") if message["status"] == "failed" else None}

    def _message_failed(self, pid: str, message: dict, *, counted: bool = True) -> None:
        """(holding the lock) A restart or deletion ends a message outside both hourly limits. Otherwise refund up to
        `refunds_per_hour` and count a failure unless support answered nobody since the message was taken up."""
        now = self.now()
        if self.support_answers != self.support_began.pop(message["id"], None) and counted:
            self.support_failures.take(pid, now)
        back = bool(message.get("quota")) and (not counted or self.support_refunds.retry_after(pid, now) is None)
        if back and counted:
            self.support_refunds.take(pid, now)
        self._end_message(pid, message, self._failed(message), give_back=back)

    def _failed(self, message: dict) -> dict:
        return {"status": "failed", "error": self._error_object(*SUPPORT_FAILED, message.get("request_id")),
                "finished_at": self.now()}

    def _end_message(self, pid: str, message: dict, final: dict, *, give_back: bool = False) -> None:
        """(holding the lock) A message's end, as a turn's (`_end`): written first, and only a written one is told. One that
        cannot be written leaves the message `pending` and is written again by the periodic work, and at the stop
        (`_write_message_ends`), until it is. What it counted is given back (`give_back`) once its record says so
        (`quota` None), so wherever a stop comes between the two files the next start gives it back once
        (`_judge_quota`). Once the server has stopped (`_shut`) nothing is decided here either: the next start ends it."""
        if self._shut:
            return
        self.message_ends[message["id"]] = (pid, message, dict(final, **({"quota": None} if give_back else {})),
                                            message.get("quota") if give_back else None)
        failure = self._write_message_end(message["id"])
        if failure is not None:
            self.log(f"a player's support record could not be written: {type(failure).__name__}")

    def _write_message_end(self, ident: str) -> Exception | None:
        """(holding the lock) Write one such end; what the write failed with, or None."""
        pid, message, final, quota = self.message_ends[ident]
        before = dict(message)
        message.update(final)
        try:
            self._write_messages(pid)
        except Exception as failure:              # noqa: BLE001 - tried again
            message.clear()
            message.update(before)
            return failure
        del self.message_ends[ident]
        if quota is not None:
            self._give_back_message(pid, ident, quota)
        elif self.daily is not None:
            self.daily.settle(ident)
        self.lock.notify_all()
        return None

    def _write_message_ends(self) -> None:
        """(holding the lock) Every end of a message that could not be written, tried once more."""
        for ident in list(self.message_ends):
            if self._write_message_end(ident) is None:
                self.log("a player's support record was written after all")

    def submit_message(self, pid: str, body: dict, request_id: str, locale: str | None,
                       still=None) -> tuple[int, dict, dict]:
        """(status, body, headers) of POST /support/messages: 202 for a new message, 200 for one sent again. As for a
        turn (`submit_turn`), a message that cannot be written is none: nothing of it is kept, its quota is given
        back, and the answer is `503 server_busy`."""
        if self.support is None:
            raise PlayError(503, "support_unavailable", "客服目前沒有開放。")
        client_id, text = body.get("client_message_id"), body.get("text")
        if not isinstance(client_id, str) or not isinstance(text, str) or set(body) - {"client_message_id", "text"}:
            raise PlayError(400, "bad_request", "client_message_id 與 text 必填且為文字。")
        try:
            client_id = str(uuid.UUID(client_id))
        except ValueError:
            raise PlayError(400, "bad_request", "client_message_id 必須是 UUID。") from None
        clean = plain_text(text, max_chars=MESSAGE_MAX)
        if clean is None:
            raise PlayError(422, "invalid_message", f"客服訊息必須是 1～{MESSAGE_MAX} 字元，且不能含控制字元。")
        with self.lock:
            if still is not None:
                still()
            now = self.now()
            box = self._messages_of(pid)
            for message in reversed(box["messages"]):
                if message["client_message_id"] == client_id and now - message["created_at"] < IDEMPOTENCY_SECONDS:
                    self._count_replay(self.message_replays, pid, now)
                    if message["text_hash"] != _hash(clean):
                        raise PlayError(409, "idempotency_conflict", "同一個 client_message_id 送了不同的內容。")
                    return 200, {"message": {"id": message["id"], "status": message["status"]}}, \
                        self._limit_headers(pid, "support", now)
            if self._being_deleted(pid):          # RFC-0004 §2.12: none taken while their data is being deleted
                raise PlayError(503, "server_busy", "正在處理你的另一個請求，請稍後再試。", retry_after=1)
            waiting = next((m for m in box["messages"] if m["status"] == "pending"), None)
            if waiting is not None:
                raise PlayError(409, "message_in_progress", "上一則訊息還在等回覆，請稍候。",
                                details={"message_id": waiting["id"]})
            wait = self.support_failures.retry_after(pid, now)
            if wait is not None:
                raise PlayError(429, "rate_limited", "最近沒有得到回覆的訊息太多，請稍後再送。", retry_after=wait)
            if self.closing:
                raise busy("maintenance", "伺服器正在停止，請稍後再試。")
            if self.support_running >= MAX_SUPPORT_RUNNING \
                    or self.support_running + len(self.support_late) >= MAX_SUPPORT_CALLS:
                raise busy("full", "客服現在很忙，請稍後再送。")
            quota, mid = None, "m_" + secrets.token_hex(12)
            if self.limits_on:
                try:
                    quota = self._take_quota(pid, "support", now, mid)
                except OSError as failure:
                    self.log(f"a message's quota could not be written: {type(failure).__name__}")
                    raise self._message_not_kept() from None
            box["seq"] += 1
            message = {"id": mid, "n": box["seq"], "client_message_id": client_id,
                       "text": clean, "text_hash": _hash(clean), "status": "pending", "created_at": now,
                       "finished_at": None, "reply": None, "error": None, "request_id": request_id,
                       "quota": quota}
            box["messages"].append(message)
            try:
                self._write_messages(pid)
            except Exception as failure:          # noqa: BLE001 - there is no message: the file is the one before it
                box["messages"].remove(message)
                box["seq"] -= 1
                self._give_back_message(pid, message["id"], message["quota"])
                self.log(f"a new support message could not be recorded: {type(failure).__name__}")
                raise self._message_not_kept() from None
            self.message_index[message["id"]] = (pid, message)
            identity = self._support_identity(pid, locale if locale and LOCALE_RE.match(locale) else None)
            self.support_running += 1
            self.support_began[message["id"]] = self.support_answers
            usage = self.usage.begin("support", now, lambda: self._support_end(message))
        try:
            self._thread("support", self._answer, pid, message, identity, usage)
        except BaseException:
            self.usage.forget(usage)
            with self.lock:                        # no thread: the message ends now, its place is free again
                self.support_running = max(0, self.support_running - 1)
                self.support_began.pop(message["id"], None)
                self._end_message(pid, message, self._failed(message), give_back=bool(message["quota"]))
                self.lock.notify_all()
            raise PlayError(503, "server_busy", "客服現在很忙，請稍後再送。", retry_after=5) from None
        return 202, {"message": {"id": message["id"], "status": "pending"}}, self._limit_headers(pid, "support", now)

    @staticmethod
    def _message_not_kept() -> PlayError:
        return PlayError(503, "server_busy", "暫時無法記錄這則訊息，沒有送出，請稍後再送。", retry_after=5)

    def support_context(self, pid: str, exclude: str | None = None) -> SupportContext:
        """What support may read for this player: their own state and turns, the world's public summary and the
        announcements, and their own earlier messages and replies. Built from the same views the player's own
        requests get: no turn they may not read themselves any more (`_visible`), no message past its retention."""
        try:
            me = self.me_view(pid)["me"]
        except PlayError:
            me = None
        with self.lock:
            now = self.now()
            turns = tuple({"seq": t.rec["seq"], "status": t.status, "action": t.rec.get("action"),
                           "narration": told(t.rec)[0] if t.status == "committed" else None}
                          for t in self._visible(pid, now)[-20:])
            since = self._support_cutoff(now)          # (whether a sweep came to it yet or not)
            conversation = tuple({"at": rfc3339(m["created_at"]), "text": m["text"], "reply": m.get("reply")}
                                 for m in self._messages_of(pid)["messages"]
                                 if m["id"] != exclude and m["status"] == "answered" and m["created_at"] >= since)[-SUPPORT_HISTORY:]
        return SupportContext(me, self.world_view()["world"], tuple(self.announcements_view(None, 20)["items"]), turns,
                              conversation)

    def _support_identity(self, pid: str, locale: str | None) -> dict:
        """(holding the lock) Who asks support, as they are now."""
        player = self.players[pid]
        character = player.get("character")
        return {"player_id": pid, "display_name": player.get("display_name") or "",
                "character_name": character["name"] if character else None, "locale": locale}

    def _support_now(self, pid: str, message: dict, locale: str | None):
        """What a request about `message` may hold now (`SupportContext.fresh`): read anew, for what a player had deleted while it waited is
        gone from it, and so is the request itself when the message is over."""
        context = self.support_context(pid, exclude=message["id"])
        with self.lock:                           # (after it was read: a deletion that began since ended the message first)
            if not self._waits(message) or self.closing or self._begun(pid, "delete") is not None:
                return None
            return self._support_identity(pid, locale), context

    def _answer(self, pid: str, message: dict, identity: dict, usage: Tally) -> None:
        try:
            usage.recorded(lambda: self._reply(pid, message, identity))
        finally:
            with self.lock:
                if message["id"] in self.support_late:
                    self.support_late.discard(message["id"])
                else:
                    self.support_running = max(0, self.support_running - 1)
                stopped = self._waits(message) and self.closing
                if self._waits(message) and not self._shut:      # whatever happened, it ends; by a stop, as at a start
                    self._message_failed(pid, message, counted=not stopped)
                self.support_began.pop(message["id"], None)
                self.usage.close(usage, "support", message["created_at"], self._support_end(message) or "failed",
                                 "server_restarted" if stopped else None)
                self.lock.notify_all()

    def _reply(self, pid: str, message: dict, identity: dict) -> None:
        """The reply of support, as the player gets it (RFC-0004 §2.11), cut to SUPPORT_REPLY_MAX characters. It is not
        looked through for other players' names: support is given none (its persona, this player's own state, turns and
        conversation, what everybody may read), and to mask one, or to fail for it, would answer whether a player of that
        name is here."""
        def stopped() -> bool:
            with self.lock:
                # A deletion waiting for a turn can still end without ever beginning.
                return self.closing or not self._waits(message) or self._begun(pid, "delete") is not None

        if stopped():
            return
        reply, tells = None, hasattr(self.support, "heard")
        if tells:                                 # each answer counts as it comes, and only then: the message may be over
            self.support.heard = self._support_heard       # before the last, and another's begun
        if hasattr(self.support, "paced"):        # what it asks is asked of the provider at the turns' pace
            self.support.paced = lambda prepare: self.calls.ask_apart(prepare, self._stop, SUPPORT_WAITS_SECONDS)
        try:
            context = replace(self.support_context(pid, exclude=message["id"]),
                              fresh=lambda: self._support_now(pid, message, identity["locale"]))
            if stopped():
                return
            parts = [p for p in self.support.answer(identity, message["text"], context)
                     if isinstance(p, str) and p]
            text = "".join(parts).strip()
            if not tells:
                self._support_heard()
            if not text:
                raise SupportUnavailable("no usable reply")
            text = text[:SUPPORT_REPLY_MAX]
            reply = text
        except Exception as failure:              # noqa: BLE001 - the message fails; the log says the type alone
            if not isinstance(failure, SupportUnavailable):
                self.log(f"a support reply failed: {type(failure).__name__} ({message['request_id']})")
            elif failure.answered and not tells:  # a model that answered, though nothing of use: no outage
                self._support_heard()
        with self.lock:
            if not self._waits(message) or self._shut or self.closing and reply is None:
                return                                  # failed meanwhile (it took too long) or stopping
            if reply is None:
                self._message_failed(pid, message)
            else:
                self._end_message(pid, message, {"status": "answered", "reply": reply, "finished_at": self.now()})

    def _support_heard(self) -> None:
        with self.lock:
            self.support_answers += 1
            text = getattr(self.models, "text", self.models)
            if text is not None and getattr(self.support, "model", None) is text:
                with self.calls.cond:
                    self.calls.answered += 1

    def _support_end(self, message: dict) -> str | None:
        """(holding the lock) A message's end, `answered` or `failed`, None while it waits: the one written, or the one decided
        that waits for the disk (`message_ends`), which is known all the same."""
        decided = self.message_ends.get(message["id"])
        status = message["status"] if decided is None else decided[2]["status"]
        return None if status == "pending" else status

    def _waits(self, message: dict) -> bool:
        """(holding the lock) Whether a message has no end yet, neither told nor decided (`_end_message`)."""
        return message["status"] == "pending" and message["id"] not in self.message_ends

    def _give_back_message(self, pid: str, ident: str, quota: dict | None) -> None:
        if quota:
            try:
                self._give_back(pid, "support", quota, ident)
            except Exception as failure:          # noqa: BLE001
                self.log(f"a message's quota could not be given back: {type(failure).__name__}")

    def _expire_support(self, now: float) -> None:
        """A message still pending SUPPORT_REPLY_SECONDS after it was sent is failed (its reply is
        dropped if it ever comes), and its place is another's, though its call may run on (MAX_SUPPORT_CALLS); one whose end
        could not be written is written again."""
        with self.lock:
            if self._shut:
                return
            self._write_message_ends()
            for pid, box in self.messages.items():
                for message in [m for m in box["messages"] if self._waits(m) and now - m["created_at"] >= SUPPORT_REPLY_SECONDS]:
                    self._message_failed(pid, message, counted=not self.closing)
                    self.support_late.add(message["id"])
                    self.support_running = max(0, self.support_running - 1)
                    self.lock.notify_all()

    def message_view(self, pid: str, message_id: str) -> dict:
        """`GET /play/v1/support/messages/{message_id}` (RFC-0004 §2.11): `{"message": <the message object>}`; another
        player's message and one that is not there are the same 404 message_not_found."""
        with self.lock:
            return {"message": self.message_object(self._own_message(pid, message_id))}

    def messages_view(self, pid: str, after: str | None, limit: int) -> dict:
        with self.lock:
            since = self._support_cutoff(self.now())
            items = [m for m in self._messages_of(pid)["messages"] if m["created_at"] >= since]
            start = 0
            if after is not None:
                found = re.fullmatch(r"c_(0|[1-9][0-9]{0,15})", after)
                if not found:
                    raise PlayError(400, "bad_request", "after 不是有效的游標。")
                start = int(found.group(1))
                chosen = [m for m in items if m["n"] > start][:limit]
            else:
                chosen = items[-limit:]
            cursor = chosen[-1]["n"] if chosen else (start if after is not None else (items[-1]["n"] if items else 0))
            return {"items": [self.message_object(m) for m in chosen], "next": f"c_{cursor}"}

    # ------------------------------------------------------------------ rate limits (RFC-0004 §2.8)

    def _windows(self, kind: str):
        limits = self.cfg.rate_limits
        if kind == "turns":
            return self.turn_minute, limits.turns_per_day
        return self.support_minute, limits.support_per_day

    def _take_quota(self, pid: str, kind: str, now: float, ident: str) -> dict:
        minute, per_day = self._windows(kind)
        wait = minute.retry_after(pid, now)
        if wait is not None:
            raise PlayError(429, "rate_limited_minute", "每分鐘的次數用完了，請稍後再送。", retry_after=wait,
                            headers=self._limit_headers(pid, kind, now))
        if self.daily.count(pid, kind, now) >= per_day:
            raise PlayError(429, "rate_limited_daily", "今天的次數用完了。", retry_after=self.daily.seconds_to_reset(now),
                            headers=self._limit_headers(pid, kind, now))
        stamp = minute.take(pid, now)
        try:
            day = self.daily.take(pid, kind, now, ident)
        except BaseException:                     # not written: nothing is taken
            minute.give_back(pid, stamp)
            raise
        return {"minute": stamp, "day": day}

    def _return_quota(self, pid: str, quota: dict | None, tid: str, *, refund: bool = False) -> None:
        """Give back what a turn took (None: nothing is given back, and what it took, if anything, is settled). A
        quota.json that cannot be written is logged by its type: the count is right in memory, and the next write carries
        it, or the next start gives it back by the turn's record (`_judge_quota`)."""
        if quota is None:
            if self.daily is not None:
                self.daily.settle(tid)
            return
        try:
            self._give_back(pid, "turns", quota, tid, refund=refund)
        except Exception as failure:              # noqa: BLE001 - the turn ends all the same
            self.log(f"a turn's quota could not be given back: {type(failure).__name__}")

    def _give_back(self, pid: str, kind: str, quota: dict, ident: str, *, refund: bool = False) -> None:
        if self.daily is None:
            return
        if self.limits_on:
            minute, _ = self._windows(kind)
            minute.give_back(pid, quota["minute"])
        self.daily.undo(pid, kind, quota["day"], ident, refund=refund)
        self.daily.save()

    def _limit_headers(self, pid: str, kind: str, now: float) -> dict:
        if not self.limits_on:
            return {}
        minute, _ = self._windows(kind)
        return {"RateLimit-Limit": str(minute.limit), "RateLimit-Remaining": str(minute.remaining(pid, now)),
                "RateLimit-Reset": str(minute.reset(pid, now))}

    def limit_headers(self, pid: str, kind: str) -> dict:
        with self.lock:
            return self._limit_headers(pid, kind, self.now())

    def _limits_view(self, pid: str, now: float) -> dict | None:
        if not self.limits_on:
            return None
        limits = self.cfg.rate_limits
        return {"turns_per_day": limits.turns_per_day,
                "turns_remaining_today": max(0, limits.turns_per_day - self.daily.count(pid, "turns", now)),
                "support_per_day": limits.support_per_day,
                "support_remaining_today": max(0, limits.support_per_day - self.daily.count(pid, "support", now)),
                "resets_in": self.daily.seconds_to_reset(now)}

    def take_read(self, pid: str) -> float | None:
        """Before a GET by this player (when the limits are on): one read is taken at once, under the lock, so reads
        sent together never pass a full window; 429 rate_limited past the minute's reads. Returns the stamp
        `give_back_read` takes back when the read is refused after all (a refused request takes nothing)."""
        if not self.limits_on:
            return None
        with self.lock:
            now = self.now()
            wait = self.reads.retry_after(pid, now)
            if wait is not None:
                raise PlayError(429, "rate_limited", "讀取太頻繁，請稍後再試。", retry_after=wait)
            return self.reads.take(pid, now)

    def give_back_read(self, pid: str, stamp: float | None) -> None:
        if stamp is not None and self.limits_on:
            with self.lock:
                self.reads.give_back(pid, stamp)

    # ------------------------------------------------------------------ retention (RFC-0004 §2.11, §2.12)

    def sweep_retention(self, now: float | None = None) -> None:
        """Forget what is past its retention period: a turn record (its action and result alike) once it is past
        `action_retention_days` (the API shows it 7 days at most), what the player layer keeps of each zone's dialogue
        past that period (the player's actions, the planner's history with its recap and outcome, the last reply; by the
        time of the turns in that zone: a player who plays on in another keeps nothing older of this one), in its
        rollback copy too, support
        conversations past `support_retention_days`, and the backups in NPC memory of what consolidations removed
        (`_expire_memory_backups`). A record goes whole: a turn the API still answers for is never
        left without its result.

        A turn the world committed whose record cannot say so yet (`_untold`) stays, and so does the dialogue it is told
        from. A player with a turn queued or in progress, or held for another change (`busy`), is left to the next sweep. One
        whose layer is trimmed is held meanwhile (`trimming`): a stop waits for the write, and a turn of theirs sent
        meanwhile waits for it before entering the world (`_reach_world`)."""
        now = self.now() if now is None else now
        self._sweep_temps()
        action_cutoff = now - self.cfg.action_retention_days * 86400
        with self._copies_lock:
            self._expire_set_aside(now)
            self._identify_copies()
        trims = []                                # registered in `trimming`, not let go yet
        try:
            self._sweep(now, action_cutoff, trims)
        finally:                                  # whatever stops the sweep (BaseException too) lets every one go
            if trims:
                with self.lock:
                    for pid, _ in trims:
                        self.trimming.discard(pid)
                    self.lock.notify_all()
        self._expire_memory_backups(now)

    def _expire_memory_backups(self, now: float) -> None:
        """Remove the backups NPC memory keeps of what a consolidation or a forget took out once they were written
        longer ago than MEMORY_BACKUP_DAYS, or than `action_retention_days` when that is shorter (RFC-0004 §2.12): they
        quote what players said. What the NPCs still remember is not touched. Outside the service lock (LOCK ORDER); a
        stop waits for it (`expiring`). What fails is logged (its type) and tried again at the next sweep."""
        with self.lock:
            if self.closing or self.world_down is not None:
                return
            world = self.world
            self.expiring = True
        try:
            expire = getattr(world, "expire_memory_backups", None)
            if expire is not None:
                expire(now - min(MEMORY_BACKUP_DAYS, self.cfg.action_retention_days) * 86400)
        except Exception as failure:              # noqa: BLE001 - the next sweep tries again
            self.log(f"old backups of the NPC memory could not all be removed: {type(failure).__name__}")
        finally:
            with self.lock:
                self.expiring = False
                self.lock.notify_all()

    def _expire_set_aside(self, now: float) -> None:
        """Remove each copy a start set aside below `quarantine/` once it was set aside longer ago than its record's
        retention period (RFC-0004 §2.12): a turn record's `action_retention_days`, a support record's
        `support_retention_days`, and the shorter of the two for a copy set aside before its kind was written. A name
        that is not a set-aside copy's is left for the operator. A listing or a removal that fails is logged (its
        type) and tried again at the next sweep."""
        days = {"turns": self.cfg.action_retention_days, "support": self.cfg.support_retention_days,
                None: min(self.cfg.action_retention_days, self.cfg.support_retention_days)}

        def expired(name):
            found = SET_ASIDE_RE.match(name)
            return found and int(found["stamp"]) < now - days[found["kind"]] * 86400

        try:
            if self.files.there(QUARANTINE) is None:
                return
            root = self.files.root
            try:
                entries = PackRoot.listdir(root, QUARANTINE, limit=65536)
                names = [e.name for e in entries if e.kind == "file" and expired(e.name)]
            except BudgetSpent:
                # Expiry alone needs no complete inventory. Never use a partial scan to settle ownership.
                if root.fd is None or os.scandir not in os.supports_fd:
                    raise
                names = []
                fd = open_beneath(root, (QUARANTINE,), directory=True)
                try:
                    with os.scandir(fd) as scan:
                        for entry in scan:
                            if expired(entry.name) and entry.is_file(follow_symlinks=False):
                                names.append(entry.name)
                                if len(names) == 1024:
                                    break
                finally:
                    os.close(fd)
        except Exception as failure:              # noqa: BLE001 - the next sweep tries again
            self.log(f"the set-aside records could not be listed: {type(failure).__name__}")
            return
        for name in names:
            try:
                self.files.remove(f"{QUARANTINE}/{name}")
            except Exception as failure:          # noqa: BLE001 - the next sweep tries again
                self.log(f"a set-aside record could not be removed: {type(failure).__name__}")

    def _sweep(self, now: float, action_cutoff: float, trims: list) -> None:
        """`sweep_retention`'s work; a player in `trims` is in `trimming` until taken out of it here or by the caller."""
        with self.lock:
            # a player whose record was set aside may have none any more, and their dialogue is there still
            talking = [pid for pid, state in list(self.world.players.items())
                       if pid not in self.turns and (state.talks or any(state.last_replies.values()))]
            for pid, turns in [*self.turns.items(), *((pid, []) for pid in talking)]:
                untold = self._untold(pid)
                old = [t for t in turns if t.status in TERMINAL and t.rec["created_at"] < action_cutoff
                       and t is not untold and t.ending is None]
                earlier = self.earlier.get(pid, [])
                recent = [e for e in earlier if e["created_at"] >= action_cutoff]
                kept = self.sent.get(pid, {})
                stale = play_sent.current(kept, now) != kept
                if old or stale or len(recent) < len(earlier):
                    try:
                        if old and self.daily is not None:
                            # A start still needs the record until its settlement is on disk.
                            self.daily.save()
                        self.turns[pid], self.earlier[pid] = [t for t in turns if t not in old], recent
                        self._write_turns(pid)
                    except Exception as failure:  # noqa: BLE001 - they are on the disk still: the next sweep tries again
                        self.turns[pid], self.earlier[pid] = turns, earlier
                        self.log(f"a player's old turn records could not be removed: {type(failure).__name__}")
                    else:
                        for turn in old:
                            self.turn_index.pop(turn.id, None)
                counts = None if self.closing or self.world_down is not None else self._keep_counts(pid, action_cutoff)
                if counts is not None:
                    self.trimming.add(pid)
                    trims.append((pid, counts))
            support_cutoff = self._support_cutoff(now)
            for pid, box in self.messages.items():
                old = [m for m in box["messages"] if m["created_at"] < support_cutoff and m["id"] not in self._unmatched
                       and m["status"] != "pending" and m["id"] not in self.message_ends]
                if old:
                    before = box["messages"]
                    try:
                        if self.daily is not None:
                            self.daily.save()     # as for old turns above
                        box["messages"] = [m for m in before if m not in old]
                        self._write_messages(pid)
                    except Exception as failure:  # noqa: BLE001 - as above
                        box["messages"] = before
                        self.log(f"a player's old support messages could not be removed: {type(failure).__name__}")
                    else:
                        for message in old:
                            self.message_index.pop(message["id"], None)
            self.lock.notify_all()
        while trims:
            pid, (keep, planner_keep, previous_zones, mark) = trims[0]
            try:
                self._trim(pid, keep, planner_keep, previous_zones, mark)
            finally:
                trims.pop(0)
                with self.lock:
                    self.trimming.discard(pid)
                    if self.withheld.get(pid) and not self._still_withheld(pid):
                        self._save_turns(pid)     # the last copy went: so does what told of it
                    self.lock.notify_all()

    def _keep_counts(self, pid: str, cutoff: float) -> tuple[dict, dict, frozenset, str | None] | None:
        """(holding the lock) What a player layer keeps at `cutoff`: for each zone, the dialogue and the planner messages
        of the turns committed there since, those whose record went for room (`earlier`) too (a zone with none keeps nothing of its dialogue, nor its last reply, however
        long the player plays on elsewhere), and the zones whose last reply its rollback copy keeps. That copy is the layer before the last committed turn, so each of its zones' replies
        is from the zone's last turn before that one: the zones of the turns since `cutoff` but the last. When the last
        turn on record is not the one the world's layer holds (its commit mark differs: a record gone), the copy's
        turns are not known and it keeps no reply. Last, the commit mark these counts are for: the trim is applied
        outside the lock (LOCK ORDER), and only while the world still holds that mark (`trim_history`'s
        `expect_commit`), so a turn committed in between is never trimmed by counts that leave it out. None while a
        turn of the player is queued or in progress (one past its commit check may be held by the world already; one
        before it would meet the trim in the world), or the player is held for another change or trim: the next sweep
        counts them."""
        if self._active(pid) is not None or pid in self.busy or pid in self.trimming or self._untold(pid) is not None:
            return None
        deleted = self.players.get(pid, {}).get("actions_deleted_at")
        if deleted is not None:
            cutoff = max(cutoff, deleted)
        committed = [t for t in self.turns.get(pid, []) if t.status == "committed"]
        recent = [t.rec for t in committed if t.rec["created_at"] >= cutoff]
        earlier = [e for e in self.earlier.get(pid, []) if e["created_at"] >= cutoff]
        state = self.world.players.get(pid)
        last = committed[-1] if committed else None
        if last is not None and state is not None and isinstance(last.rec.get("commit_mark"), str) \
                and last.rec["commit_mark"] == state.commit:
            previous = frozenset(r["zone"] for r in earlier + recent if r is not last.rec)
        else:
            previous = frozenset()
        keep: dict[str, int] = {}
        planner_keep: dict[str, int] = {}
        newest = {t.rec["zone"]: t.rec for t in committed}
        for rec in earlier + recent:
            zone = rec["zone"]
            if rec.get("passing") and not (rec is newest[zone] and state is not None and state.talk(zone).history and state.talk(zone).history[-1].get("round")):
                continue                          # (a round of a fight the engine told: the turn after it took its place, or the player was moved out of the fight)
            keep[zone] = keep.get(zone, 0) + 2
            planner_keep[zone] = planner_keep.get(zone, 0) + _planner_count(rec)
        return keep, planner_keep, previous, state.commit if state is not None else None

    def _trim(self, pid: str, keep: dict, planner_keep: dict, previous_zones: frozenset, mark: str | None) -> None:
        if pid not in self.world.players:
            return
        try:                                       # (a layer that holds nothing past the period is not written)
            self.world.trim_history(pid, keep=keep, planner_keep=planner_keep, previous_replies_kept=previous_zones,
                                    expect_commit=mark)
        except (PlayerBusy, PlayerRemoving, UnknownPlayer):
            pass                                   # a turn is running, or they are gone: the next sweep does it
        except WorldNeedsReopen as failure:
            self._world_failed(failure)
        except Exception as failure:              # noqa: BLE001 - the next sweep tries again
            self.log(f"a player's history could not be trimmed: {type(failure).__name__}")

    def delete_actions(self, pid: str, still=None) -> dict:
        """An operator's deletion of a player's data at their request (RFC-0004 §2.12): every turn record of theirs
        (their actions and the results), their support conversation, the copies of either a start set aside below
        `quarantine/`, the player layer's dialogue of every zone (its rollback copy's too), and every NPC memory recorded
        for them
        (`SharedWorld.forget_player_memory`), and whom they blocked in a 3D scene. What was committed to the world stays (their flags, the world's events,
        which never say who caused them). Returns what went. Anything that could not be written or removed is never
        reported as done: `PlayError delete_incomplete` names the step. It is gone on with (`_finish_unfinished`), for the
        player's record says that it was begun; until it is done nothing new of theirs is taken, which would go with it. The
        command may be given again too.

        In-flight work is stopped first (RFC-0004 §2.12): no new turn or support message of the player is taken
        (`deleting`), and the deletion waits for the player's turn in progress (queued or running, its NPC memory
        included: the world writes it before the turn ends) to end, at most as long as a turn may take; only then is
        anything changed: a support message still waiting is failed first (a reply that comes later is dropped: `_reply`
        writes only a pending message), then the rest is removed, and new work is taken again once it is done or reported
        incomplete. One that does not begin (`_stop_for`) changed nothing."""
        self._stop_for(pid, "delete-actions", still)
        try:
            return self._delete(pid)
        finally:
            with self.lock:
                self.deleting.discard(pid)
            self._let_go(pid)

    def _being_deleted(self, pid: str) -> bool:
        """(holding the lock) Whether a deletion of the player's data is under way, or was begun and is not done."""
        return pid in self.deleting or self._begun(pid, "delete") is not None

    def _delete(self, pid: str) -> dict:
        """(holding the player, `busy`; no turn of theirs in progress) The steps of `delete_actions`, from the first whatever was
        done of them before."""
        step = "correction"
        try:
            with self.lock:
                if not self._all_told(pid):       # RFC-0004 §2.16: written first, or nothing is deleted (a try
                    raise StoreError("a correction is not written yet")       # left over would write it back)
                step = "players"
                self._begin_work(pid, "delete")
                work = self._begun(pid, "delete")
                # from here on it is done. A message that waits ends first (a reply that comes later is dropped: `_reply`),
                # with what it counted, before nothing of theirs is counted any more
                step = "support"
                for message in [m for m in self._messages_of(pid)["messages"] if self._waits(m)]:
                    self._message_failed(pid, message, counted=False)
                self._write_message_ends()
                if any(whose == pid for whose, *_ in self.message_ends.values()):
                    raise StoreError("the end of a message is not written yet")
            # (without the lock, for nobody else waits for it; the player's own work is held off: `deleting`, `busy`)
            step = "quarantine"                   # before their conversation goes, which says what of it lies there
            with self._copies_lock:
                set_aside, unknown = self._remove_set_aside(pid)
            with self.lock:
                step = "quota"
                if self.daily is not None:        # first: a count whose record is gone would be given back at a start
                    self.daily.close(pid)
                step = "turns"                    # (each of the three is as the disk has it when it cannot be written)
                gone_turns = self._forget_turns(pid)
                step = "support"
                box = self._messages_of(pid)
                messages = box["messages"]
                with _as_it_was((box, "messages")):
                    box["messages"] = []
                    self._write_messages(pid)
                gone_messages = len(messages)
                for message in messages:
                    self.message_index.pop(message["id"], None)
                step = "blocks"
                self.blocks.forget(pid)
                step, rec = "players", self.players[pid]
                with _as_it_was((rec, "actions_deleted_at")):
                    rec["actions_deleted_at"] = work["at"]
                    self._save_players()
                step = "temporary files"          # a write that stopped may have left their words in one
                self._sweep_temps_now()
                self.lock.notify_all()
            step = "history"
            forgotten = 0
            if pid in self.world.players:
                self.world.trim_history(pid, keep=0)
                with self.lock:
                    if self.withheld.get(pid):    # no copy is left: nor is what told of it
                        self._write_turns(pid)
            step = "memory"
            forget = getattr(self.world, "forget_player_memory", None)
            if forget is not None:
                forgotten = forget(pid)
            step = "erasure log"
            self._note_erasure(pid, "delete", work["id"])
            step = "players"
            with self.lock:
                self._end_work(pid, "delete")
        except Exception as failure:              # noqa: BLE001 - never reported as done
            if isinstance(failure, WorldNeedsReopen):         # (once it was opened again the rest is done)
                self._world_failed(failure)
            why = {PlayerBusy: "這位玩家正被另一項處理佔用", WorldNeedsReopen: "世界正在重新開啟"}.get(type(failure), _word_of(failure))
            with self.lock:
                self._stopped(pid, "delete", step, failure)
                goes_on = self._begun(pid, "delete") is not None
            error = PlayError if goes_on else NotStarted
            raise error(500, "delete_incomplete", f"刪除沒有完成（{step}：{why}）" + (
                "。伺服器會自己再試；一直沒有完成時，請處理後再執行一次 delete-actions。" if goes_on else
                "，什麼都還沒有刪除，請處理後再執行一次 delete-actions。")) from failure
        result = {"turns": gone_turns, "messages": gone_messages, "set_aside": set_aside, "memories": forgotten}
        if unknown:
            result["unattributed"] = unknown
            self.log(f"quarantine: {unknown} records of uncertain ownership left for review")
        return result

    def _stop_for(self, pid: str, command: str, still=None) -> None:
        """The first step of an operator's `command` (`delete-actions`, `reset`): take no new turn of the player and wait for
        the one in progress to end (`delete_incomplete` or `reset_incomplete` past the longest a turn may take); a deletion
        takes no support message either (one that waits already ends with the rest, once the deletion really begins:
        `delete_actions`). Refused like `_hold` while another change or a
        retention sweep holds them, or the server stops or reopens its world: nothing was begun then, and the operator is
        told so (`NotStarted`). Then the player is held (`busy`): from there on no character of theirs is made or goes but
        by this command, so `still` (what the command was given for, `play_admin._still`) is asked right before, and what it
        raises refuses the command with nothing changed."""
        deletes = command == "delete-actions"
        word, code = ("刪除", "delete_incomplete") if deletes else ("重置", "reset_incomplete")
        with self.lock:
            if pid in self.busy or pid in self.trimming or pid in self.deleting:
                raise NotStarted(503, "server_busy", "正在處理這位玩家的另一項變更，請稍後再試。", retry_after=1)
            if self.closing:
                raise NotStarted(503, "server_busy", "伺服器正在停止，請稍後再試。", retry_after=5)
            if self.world_down is not None:
                raise NotStarted(503, "server_busy", WORLD_REOPENING, retry_after=REOPEN_RETRY_SECONDS)
            if still is not None:
                still()
            self.busy.add(pid)
            if deletes:
                self.deleting.add(pid)
            deadline = time.monotonic() + self.cfg.queue_timeout_seconds + self.cfg.turn_timeout_seconds + 10
            stopped = self.calls.shut_for()
            while True:
                waited = self._active(pid) is not None
                if self.closing:                  # the stop waits for this hold; the turn may never end now, or ended by it
                    self.deleting.discard(pid)
                    self.busy.discard(pid)
                    self.lock.notify_all()
                    raise NotStarted(503, "server_busy", f"伺服器正在停止，{word}沒有開始，請在重新啟動後再執行一次 "
                                                        f"{command}。", retry_after=5)
                if self.world_down is not None:   # the reopen waits for this hold, and the turn may wait for the reopen
                    self.deleting.discard(pid)
                    self.busy.discard(pid)
                    self.lock.notify_all()
                    raise NotStarted(503, "server_busy", f"世界正在重新開啟，{word}沒有開始，請稍後再執行一次 {command}。",
                                     retry_after=REOPEN_RETRY_SECONDS)
                if not waited:
                    return
                left = deadline + self.calls.shut_for() - stopped - time.monotonic()
                if left <= 0:
                    self.deleting.discard(pid)
                    self.busy.discard(pid)
                    self.lock.notify_all()
                    raise NotStarted(500, code, f"{word}沒有開始（這位玩家的回合一直沒有結束），請稍後再執行一次 {command}。")
                self.lock.wait(min(0.2, left))

    def _remove_set_aside(self, pid: str) -> tuple[int, int]:
        """(never holding the lock: it may read many files) Remove every record of the player a start set aside below
        `quarantine/` (`Files.set_aside`: their turn or support file, `<player>.json.<stamp>.<hex>.bad`), and every one set
        aside under another's name that is theirs: it says so (`player_id`, of a support file or of a turn), or it holds a
        message their conversation holds, or their own copy there (of files that say no owner nobody can tell whose the
        words are, and both go). Those of their own name go last: when the others cannot all be removed, they still tell the
        next try which those are. Raises what a listing, a reading or a removal raises. Only a directory
        that is not there holds no copy: one that cannot be looked at, or something else in its place, is an OSError
        (`SaveRoot.kind` and `listdir` say nothing is there for both), so the deletion is not reported as done."""
        if self.files.there(QUARANTINE) is None:
            return 0, 0
        listed = [e for e in PackRoot.listdir(self.files.root, QUARANTINE, limit=65536) if e.name.endswith(".bad")]
        entries = [e.name for e in listed if e.kind == "file"]                  # (what is read)
        own = {e.name for e in listed if e.kind in ("file", "link") and e.name.startswith(f"{pid}.json.")}      # (a link goes, itself)
        if odd := sum(e.kind not in ("file", "link") and e.name.startswith(f"{pid}.json.") for e in listed):
            self.log(f"{odd} entr{'y' if odd == 1 else 'ies'} of {QUARANTINE}/ named like a record of a player who was deleted "
                     f"{'is' if odd == 1 else 'are'} no file: the server put none there, and it stays")
        with self.lock:
            mine = _message_ids(self._messages_of(pid))
        others: dict[str, set[str]] = {}
        theirs = set()
        unknown = 0
        for name in entries:
            if SET_ASIDE_RE.match(name) is None:
                unknown += name not in own
                continue
            try:
                held = self.files.read_there(f"{QUARANTINE}/{name}", limit=PLAYER_FILE_BYTES)
            except StoreError:                    # no record any more: whose it was only its name says
                unknown += name not in own
                continue
            turns = held.get("turns")
            if name in own:
                mine |= _message_ids(held)
            elif held.get("player_id") == pid or isinstance(turns, list) and any(
                    isinstance(turn, dict) and turn.get("player_id") == pid for turn in turns):
                theirs.add(name)
            elif held.get("player_id") is None:
                if isinstance(turns, list):
                    unknown += not turns or any(not isinstance(t, dict) or not t.get("player_id") for t in turns)
                else:
                    others[name] = _message_ids(held)
        with self.lock:
            for name, ids in others.items():
                owners = {self.message_index[mid][0] for mid in ids if mid in self.message_index}
                if ids and ids <= mine and not owners - {pid}:
                    theirs.add(name)
                elif len(owners) != 1 or any(mid not in self.message_index for mid in ids):
                    unknown += 1
        for name in (*sorted(theirs), *sorted(own)):
            self.files.remove(f"{QUARANTINE}/{name}")
        if theirs:                                # (one of those may have held another's records too: they went with it)
            self.log(f"a deletion removed {len(theirs)} record(s) set aside under another player's name")
        return len(theirs) + len(own), unknown

    # ------------------------------------------------------------------ operator conveniences

    def pause(self, paused: bool = True) -> None:
        """An operator's pause (new turns, moves and characters are `503 world_paused`; turns in progress finish); kept
        across a restart. One that cannot be written did not happen: it raises, and the world is as paused as state.json
        says."""
        with self.lock:
            before, self.paused = self.paused, paused
            try:
                self._save_state()
            except BaseException:
                self.paused = before
                raise

    def move_player(self, pid: str, zone_id: str, still=None) -> None:
        """An operator's move of a player to any zone (a player's own move is `travel`; both write as `_move`). `still`: as
        `_stop_for` takes it."""
        if zone_id not in self.zones:
            raise PlayError(422, "invalid_destination", "沒有這個區域。")
        with self.lock:
            if still is not None:
                still()
            if pid not in self.world.players:
                raise PlayError(409, "no_character", "這位玩家還沒有角色。")
            self._hold(pid)
        try:
            self._move(pid, zone_id)
        finally:
            self._let_go(pid)

    def find_player(self, ref: str) -> str:
        """A player id from what an operator gives: the id (`p_...`), `discord:<user id>`, or `name:<character name>`
        (compared as names are). KeyError when there is none."""
        with self.lock:
            if ref in self.players:
                return ref
            if ref.startswith("discord:") and ref[8:] in self.by_discord:
                return self.by_discord[ref[8:]]
            if ref.startswith("name:"):
                wanted = fold_name(ref[5:])
                found = [pid for pid, rec in self.players.items()
                         if rec.get("character") and fold_name(rec["character"]["name"]) == wanted]
                if len(found) == 1:  # two legacy names can now fold alike; require an id then
                    return found[0]
        raise KeyError(ref)
