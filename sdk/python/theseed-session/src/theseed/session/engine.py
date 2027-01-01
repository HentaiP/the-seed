"""The turn engine: planner → gatekeeper → writer → gatekeeper → commit.

The engine owns the state and the models only propose. A plan is gatekept before the writer sees anything; a flag the
writer proposes and may not discards the whole turn at once (a rejected outcome never gets a second attempt), one of the
planner's has the plan made again, or go on, and that turn establishes no flag at all. A person who may not be on stage,
format, prose and transport problems are retried within a small budget: nothing of a refused reply is ever used, kept or
sent back. A line that only looks (`looking`) is told by the engine when no reply can be used. A discarded turn changes
nothing, and it says why: the gatekeeper refused it (`DISCARDED_TURN`), or the model service could not be used (`SERVICE_UNAVAILABLE_TURN`).

With a memory store the session also remembers (`theseed.session.memory`): the plan-mode writer gets one block per NPC on
stage with what it recalls, a committed turn records what the validated cast witnessed and was told, and once the
world's main cycle has completed a loop every NPC that keeps memory is consolidated, at the start of the next turn or
wait: after the world save of the turn that completed it (the world save is the commit point), never before. The planner
never sees memory, and a memory failure never blocks a turn: the turn goes on without it and a note says so.
"""

from __future__ import annotations

import copy
import contextlib
import functools
import inspect
import itertools
import json
import re
import secrets
import threading
import unicodedata
from dataclasses import dataclass, replace
from typing import NamedTuple

from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse, WrappedTooDeep
from theseed.core.sections import SEC_NOTE, SEC_PLAN
from theseed.core.text import _NameSet, _distinct_key, called_in, dump_json, fold_name, has_visible_text, json_nesting_exceeds, legacy_name_key, name_in, names_of, tells_of
from theseed.fs import LeaseEnded, SaveRoot
from theseed.llm.client import (DECODE_ERRORS, TRANSPORT_ERRORS, bind_session, error_category, new_session_id,
                                reply_fault)
from theseed.llm.contracts import NoRoom, is_configured, needed, spared
from theseed.llm.replies import _UnsafeReply, unwrap
from theseed.memory import (LeasedMemory, MemoryRuleError, RecallBudget, RecallQuery, ReturnNotKept, SqliteStore, TierPolicy, TurnVectors, belongs, cited, is_anothers,
                            core_for_request, renumbered)
from theseed.memory.leased import _bare
from theseed.memory.events import MAX_NUMBER
from theseed.world import combat
from theseed.world.bag import made_up, settle as settle_trade, told as told_of_trade
from theseed.world.state import LAST_REPLY_CHARS, OPENING_CHARS, World, canonical_speaker, opening_text, speakable

from . import fighting
from . import donecheck
from .flagcheck import condition_of, did_it, flag_state, turns_before
from .gate import (BODY_CHARS, CHOICES_HEAD, FROM_MEMORY, MEMORY_BEAT, OWN_BEAT, OWN_INTENT, ROUND, THERE, THERE_CHARS, THERE_MOST, Passage, _nested, body_passages, clean_choices, is_undone_beat, magic_violations, mended_plan, normalize_names, plan_schema, proposed_names, without_rounds,
                   message_body, render_body, render_turn, reply_body, scene_text, shape_ask, shape_fault, shape_schema, too_similar, turn_schema, undone_beat, valid_plan,
                   valid_turn)
from .looking import look_scene, looks_at_nothing, only_looks
from .memory import CORE_PROMPT_CHARS, core_in_prompt, _memory_block, recall_text, speaker_of, turn_events
from .prompts import (MAGIC_RULES, MEMORY_RULE, PERSONA_RULE, PLANNER_MEMORY_RULE, PLANNER_PROMPT, SHARED_MEMORY_RULE, WRITER_FLAG_RULE,
                      build_turn_message, flags_withheld, history_words, persona_prompt_block, player_words, quest_open, quests_planned, quests_told, system_rules)
from .prompts import OUTPUT_LANGUAGE
from .trading import MADE_UP_SAID, NO_ROOM_SAID, NOTHING_DEALT, UNNAMED_ASK, closing, for_planner, for_writer, is_about_dealing, possible, tells_of_a_trade, told_trades
from .quality import CHOICES_ASK, LINES_ASK, MIN_CHOICES, Context, body_problem, mend_line, strays_put_right, usable_choices

DISCARDED_TURN = "（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）"
#: how every note of a turn the gate voids begins (a flag, the cast, the plan)
GATE_REFUSED = "⛔ 守門拒絕"
#: what a retry asks for when the writer's reply broke its schema
SCHEMA_ASK = "上一段輸出不符合 schema（必填欄位、未知欄位、人物名單或選項數），請重新輸出。"
#: ... and when it had somebody on stage who may not be: the same words whoever it was (an NPC who does not appear yet,
#: one who has left, a name nobody has), for the player may have written that name to learn which
CAST_ASK = "上一段安排了不在本回合登場名單裡的人物。present 與 dialogue 只能用名單裡的人，沒有就給空陣列；一般路人可以寫在 narration 裡，不給台詞。"
PLAN_CAST_ASK = "規劃安排了不在【可登場 NPC】裡的人物。on_stage 只能用那份名單裡的名字，沒有就給空陣列；一般路人留給旁白寫，不列進 on_stage。"
#: ... what either goes on with while somebody has left (`SEC_DEPARTED`)
DEPARTED_ASK = "【已離場】的人已經離開這裡，不要再寫他們出現。"
#: what the planner's history says of a turn the engine told itself (`Session._tell_look`)
LOOK_PLAN = dump_json({"player_intent": "看看四周", "beat": "玩家只是看了看，沒有人登場，也沒有發生別的事", "progress": "日常互動",
                       "on_stage": [], "set_flags": []})
#: ... and when there was no whole reply to judge (`reply_fault`), which whoever plays from the command line sees too
REPLY_ASK = {"cut": "上一段輸出還沒寫完就到了長度上限。請照 schema 重新輸出，把所有欄位寫完。",
             "empty": "上一段沒有任何輸出。請照 schema 重新輸出。"}
PLAN_REPLY_NOTES = {"cut": "（規劃還沒寫完就到了長度上限，要求重寫）", "empty": "（規劃沒有任何輸出，要求重寫）"}
#: what the planner is told once a flag it proposed was refused: no flag's name, nor why
NO_FLAG_ASK = "這回合不能成立任何旗標，set_flags 請給空陣列，並照玩家的行動重新規劃這回合發生的事。"
#: ... and where there are trades: neither a flag nor a trade
NO_TRADE_ASK = "這回合不能成立任何旗標與交易，set_flags 與 trade 請給空陣列，並照玩家的行動重新規劃這回合發生的事：沒有錢或東西換手。"
SERVICE_UNAVAILABLE_TURN = "（引擎：模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變。）"
WORLD_CLOSED_TURN = "（引擎：世界已關閉，本回合沒有進行，世界狀態沒有改變。）"


#: why a turn was discarded (`TurnResult.reason`), as a code for the host's records: what its last attempt failed on,
#: never a name, a flag id or a piece of the text. A `bad_output_` code ends with what `quality` found
#: (`bad_output_empty`, `bad_output_simplified`, ..., `bad_output_lines`, `bad_output_choices`).
#: A format code says more after it (`format_cut`, `plan_format_json`): what became of the reply (`reply_fault`: "cut",
#: "empty", "json" when no object could be read), "wrapped" when the object was not all of it, or the part of the
#: object that is not as the schema asks (`gate.shape_fault`).
REASON_FORMAT, REASON_PLAN_FORMAT = "format", "plan_format"
REASON_FLAG, REASON_PLAN_FLAG = "flag", "plan_flag"
REASON_TRADE, REASON_PLAN_TRADE = "trade", "plan_trade"
REASON_CAST, REASON_PLAN_CAST = "cast", "plan_cast"
#: why a flag the rules allowed was not established (`Session.check_flags`, `TurnResult.flag_doubt`): the player's line does not do it, or
#: nobody could say
REASON_PLAN_UNMET, REASON_PLAN_UNCHECKED = "plan_flag_unmet", "plan_flag_unchecked"
FLAG_DOUBTS = {REASON_PLAN_UNMET: "玩家這一回合沒有做到", REASON_PLAN_UNCHECKED: "沒辦法確認玩家做到了"}
REASON_MAGIC, REASON_REPEAT, REASON_LEFT_OUT = "magic", "repeat", "left_out"
REASON_COMMIT, REASON_SERVICE, REASON_CLOSED = "commit", "service", "closed"
REASON_BAD_OUTPUT = "bad_output_"
#: a text that told as done what did not happen in its turn (`donecheck`)
REASON_TOLD_DONE = "told_done"
#: a line in a fight that is none of its moves (nothing was asked of any model), and a text that says what did not happen in its round
REASON_NO_MOVE, REASON_FIGHT = "fight_move", "fight_told"
#: the problems of `set_flags` that are of the reply's shape, no flag refused: they void the turn too, as `format`
FLAGS_MISSING, FLAGS_MALFORMED = "set_flags（缺少必填欄位）", "set_flags（格式錯誤）"


class SessionHalted(RuntimeError):
    """This session plays no turn and no wait, and changes no memory, as it stands (`Session.standing`); the message says why, and
    what is to be done first."""


#: why a session does not play as it stands (`Session.halted`), and what would make it play
NOT_OPENED = ("this session has a memory that stays on disk, and no save yet: SaveGame.start begins one with it, or SaveGame.resume "
              "goes on from the one that is there, before it plays")
ONLY_SHOWN = ("this session was resumed only to be shown, by a SaveGame that only reads: it plays once a SaveGame that may write "
              "resumes it")
SET_ANEW = "the session was set to another state while this turn was being made: nothing of the turn is kept"
CLOSED_MEANWHILE = "the save was closed, or opened, while this turn was being made: nothing of the turn is kept"
NOT_ITS_MEMORY = "this is not the memory of the session any more: it was given another since (session.memory)"
NOT_NOW = ("the memory of a session is given before its save is begun, resumed or reopened, not while it is played, nor while a turn is "
           "being made")
GROUPED = "this memory is kept by player, as a shared world's: a session of one player has a store of its own"
NOT_BACK = ("a session that has a save is set back by SaveGame.resume alone, never past the save's commit point: what its NPCs remember "
            "up to there is the save's")
NOT_REOPENED = ("the save this session plays was closed: SaveGame.reopen(session) goes on with it, dialogue and all, once its directory is "
                "opened again (SaveRoot.open), and a memory on disk is given anew first (session.memory = SqliteStore(...))")


MAX_PACE_DAYS = 365


@dataclass(frozen=True)
class MemoryPace:
    """How fast the memory of a world goes by, in days of that world (loops of its main cycle): after `half_life_days` a
    memory weighs half in a recall and when a ledger is trimmed, and every `consolidate_days` the NPCs' memories are
    consolidated, at the start of the first turn or wait after the last of those days ended. One of each is what a world
    whose day is about a day of the players' has always had; a host whose world runs faster than they live gives more. No
    save keeps it: it may be another at every start, and what was remembered fades by the pace of now."""

    half_life_days: int = 1
    consolidate_days: int = 1

    def __post_init__(self):
        for name in ("half_life_days", "consolidate_days"):
            value = getattr(self, name)
            if isinstance(value, bool) or not isinstance(value, int) or not 1 <= value <= MAX_PACE_DAYS:
                raise ValueError(f"{name} is a whole number of days from 1 to {MAX_PACE_DAYS}")

    def half_life(self, cycle_minutes: int) -> int:
        """The world minutes after which a memory weighs half, in a world whose day has `cycle_minutes`."""
        return max(1, cycle_minutes) * self.half_life_days

    def due(self, day: int, handled: int) -> bool:
        """Whether, in `day`, a consolidation is owed since the end of the day `handled` was looked at."""
        return day // self.consolidate_days > handled // self.consolidate_days


def offered_choices(choices, *, magic: bool = False) -> list[str]:
    """The writer's `choices` a turn shows (`clean_choices`: a blank one is dropped), with `magic` (a zone without magic)
    less each one that asserts magic (`magic_violations`). An offered action is a hint, not the turn: each is judged on
    its own and one refused is left out, the turn going on, where the same magic in the narration has it written again.
    The choices are never judged together with the narration (`render_body`): the fixed heading and a repeated choice are
    no part of what the turn says. A host showing the choices elsewhere (as suggestions) takes these."""
    kept = clean_choices(choices if isinstance(choices, list) else [])
    return [c for c in kept if not (magic and magic_violations(c))]


NAME_PART_RE = re.compile(r"[・·•‧\s]+")


def world_entity_names(world) -> set[str]:
    """The names of the zone's people a player could not know before the story names them: each NPC's name and the
    parts of a name written with a middle dot (`瑟倫・灰坡` gives `瑟倫` and `灰坡`). Not the aliases, which are often
    what anyone would call such a person (`擺渡人`, `燈守`), and not the places of the map, which a player finds by
    walking about (an action that goes to look at the shallows gives nothing away). A single Latin initial does not name anyone."""
    names: set[str] = set()
    for npc in getattr(world, "npcs", ()):
        name = npc.name if isinstance(npc.name, str) else ""
        for part in [name, *NAME_PART_RE.split(name)]:
            part = part.strip()
            if part and (len(part) >= 2 or not part.isascii()):
                names.add(part)
    return names


def unseen_entities(choice: str, names: set[str], seen: str) -> list[str]:
    """The names in an offered action that nothing the player has been shown says: the turn's own text, the player's
    line, the zone's name and opening, and the turns kept in the history. An action that sends the player to a person
    the story has not named yet gives away who the zone holds (the writer is shown the whole cast, the player is not)."""
    return _unseen_in_choices([choice], names, seen)[0]


def _unseen_in_choices(choices: list[str], names: set[str], seen: str) -> list[list[str]]:
    """Read the visible history once per draft and look up only names the choices mention."""
    if not names or not choices:
        return [[] for _ in choices]
    keys = {n: legacy_name_key(n) for n in names}
    people = _NameSet(keys.values())
    known = functools.cache(people.in_text(seen, calling=True))
    unseen = []
    for choice in choices:
        offered = people.in_text(choice, calling=True)
        unseen.append(sorted(n for n, key in keys.items() if offered(key) and not known(key)))
    return unseen


@dataclass(frozen=True)
class TurnResult:
    """What one turn did. `status` is "committed" or "discarded" (a discarded turn changed nothing); `text` is what the
    player is shown (empty when discarded); `flags_set` holds the world flag the turn established, if any; `notes` are the
    engine's own lines about the turn (retries, refusals, the flag), in order. `world_snapshot` is `World.snapshot()` after
    the turn (for a discarded turn, the unchanged state): what a save file stores. `cause` says why a turn was discarded:
    "refused" when the gatekeeper refused it (a flag, the cast, a duplicate key, a format or prose that never came right)
    and "service" when its last attempt could not reach the model (an HTTP error status, a timeout, a connection that
    could not be used: the transport errors); None for a committed turn. `choices` are the actions the committed turn
    offers the player, as its text shows them (`offered_choices`: one that asserts magic where there is none is left out); also offered when a fight order needs clarification. `planner_added` is how many messages the committed turn added to the planner's history (2 when the
    planner's record of it was kept, else 0): a host that forgets that history by the time of each turn counts by it,
    never by the history's length, which stops growing once it holds what a save keeps. `memory_left_out` is, for a
    committed turn of a shared world that ended a day, what its `notes` say to the player for the host's own log: (NPC
    id, the class of each failure) of every NPC some of whose groups of memory could not be consolidated and stayed as
    they were (`ConsolidationReport.failures`: one per group, never whose); `memory_failed` is the same for an NPC whose
    memory could not be consolidated at all: (NPC id, the class of the failure).
    `reason` says what a discarded turn failed on, finer than `cause` (the `REASON_` codes; None for a committed turn):
    for the host's records, never shown to the player. `short_choices` says that a committed turn's last attempt still
    held fewer than MIN_CHOICES usable actions, and the turn went on with those it had (one or none): for the host's
    records too. `retries` are the reasons (the `REASON_` codes) of the attempts that were made again, in order, whatever
    then became of the turn: the planner's, which begin with `plan_`, then the writer's. `rewrite_failed` says that a
    turn written again for its lines or its choices alone was committed as an attempt before had it, because nothing after
    it could be used: the last of `retries` is then what the last attempt failed on. `told_by_engine` says that no attempt
    could be used and the player had only looked, so the engine told the turn (`looking`): `retries` are then all of them.
    `fight` is there for a turn of a fight alone (`told_by_engine` is of a look, never of one): `mark`, the name of this one fight, the same in each of its turns (what is given once for a fight goes by
    it), `foe` (its id), `round` (0 for the turn it began in), `end` (`theseed.world.combat.ENDS`, or None while it goes on) and `told_by` ("model", or
    "engine" where its text is the engine's own) and `asked` (how many answers of a model it took: a host that counts turns by what they cost counts none
    without), and `now` (what a page may show of it after the turn: `fighting.shown`, None once it is over). A drink outside a fight has "unhurt" and no mark.
    `passages` are the pieces of the committed turn's `text`, in order (`gate.Passage`: the narration, then each line with
    its speaker's display name, by where it stands in `text`); they make up its first `body_chars` characters, and what
    is after those is the offered actions. `speakers` are the ids of the NPCs who said one of its lines. `mended_chars` is how
    many simplified characters of the committed turn were written the Traditional way (`hanzi`): for the host's records. `unconfirmed`:
    a flag was proposed that every rule allowed, and nobody could say whether the player had done it (`Session.check_flags`), so it was
    not established: the player may be told that the step does not count yet. Never for one of a quest they are not to be told of.
    `flag_doubt`: why a flag that every rule allowed was not established (a key of FLAG_DOUBTS), of a quest they are told of or not, or
    None: for the host's records. `trade` is what changed hands in the committed turn, in the engine's words (`bag.told`:
    `{"gave": …, "got": …}`), or None: it holds whatever the text says."""

    status: str
    text: str
    flags_set: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    world_snapshot: dict | None = None
    cause: str | None = None
    choices: tuple[str, ...] = ()
    planner_added: int = 0
    memory_left_out: tuple[tuple[str, tuple[str, ...]], ...] = ()
    memory_failed: tuple[tuple[str, str], ...] = ()
    reason: str | None = None
    short_choices: bool = False
    retries: tuple[str, ...] = ()
    passages: tuple[Passage, ...] = ()
    body_chars: int = 0
    speakers: tuple[str, ...] = ()
    rewrite_failed: bool = False
    told_by_engine: bool = False
    mended_chars: int = 0
    unconfirmed: bool = False
    flag_doubt: str | None = None
    #: what the text of the turn may still tell as done though it did not happen, after it was written again (a kind of `donecheck`), and the
    #: player is told so; None: nothing of the kind
    told_done: str | None = None
    fight: dict | None = None
    trade: dict | None = None
    #: a committed turn that was about dealing (`trading.is_about_dealing`) and in which nothing changed hands: the player is told so, for
    #: the text may say otherwise
    no_trade: bool = False
    #: what was made up for the player since the turn before (`bag.caught_up`), in the engine's words ("" for nothing)
    made_up: str = ""

    @property
    def committed(self) -> bool:
        return self.status == "committed"

    def render(self) -> str:
        """The turn as the command line prints it: the text and then the notes, or the notice of a discarded turn (the
        service one when the model service failed it, that of a closed world, the rules one otherwise) and then the notes."""
        if self.status == "discarded":
            notice = {"service": SERVICE_UNAVAILABLE_TURN, "closed": WORLD_CLOSED_TURN}.get(self.cause, DISCARDED_TURN)
            return notice + ("\n" + "\n".join(self.notes) if self.notes else "")
        return self.text + ("\n\n" + "\n".join(self.notes) if self.notes else "")


@dataclass(frozen=True)
class Writing:
    """What a turn about to commit wrote, as its `TurnResult` will say it: a host that is asked before the commit
    (`SharedWorld.act`'s `commit_check`, the keyword `written`) can keep what the text must be."""

    text: str
    passages: tuple[Passage, ...]
    body_chars: int
    choices: tuple[str, ...]
    told_by_engine: bool = False        # (`TurnResult.told_by_engine`)
    planner_added: int = 0              # the messages it adds to the planner's history
    unconfirmed: bool = False           # (`TurnResult.unconfirmed`)
    trade: dict | None = None           # (`TurnResult.trade`)
    no_trade: bool = False              # (`TurnResult.no_trade`)
    made_up: str = ""                   # (`TurnResult.made_up`)
    fight: dict | None = None           # (`TurnResult.fight`)

    @property
    def passing(self) -> bool:
        """Whether it is a round of a fight that the engine told: what the histories hold of it goes with the next turn."""
        return self.fight is not None and self.fight["told_by"] == "engine" and self.fight["end"] is None and self.fight["round"] > 0


class _Turn:
    """What a turn, or a wait, was begun with: the hold on the save and the state of the session. Whatever it reads of the memory,
    and whatever it sends to a model, is this session's alone while both are what they were: it is asked right before each request
    goes out, after everything that is in it was read (`Session._still_ours`), and a turn that is not any more sends nothing."""

    def __init__(self, session: "Session"):
        self.session, self.timeline = session, session._timeline
        self.started_at = session.turn
        self.round_world: World | None = None
        #: the hold it was begun with, or None; and whether that was closed then already
        self.lease = session.lease
        self.open = session.lease is not None and session.lease.refusal() is None

    def check(self) -> None:
        """SessionHalted (or what a shared world says of itself) when it is not."""
        session = self.session
        if session._owner_check is not None:
            session._owner_check()
        if session._timeline != self.timeline:
            raise SessionHalted(SET_ANEW)
        if session.halted is not None:
            raise SessionHalted(session.halted)
        if session.lease is not self.lease or self.open and self.lease.refusal() is not None:
            raise SessionHalted(CLOSED_MEANWHILE)         # (what was read since may be of somebody else)

    def guard(self, model):
        return None if model is None else _Guarded(model, self.check)


def _bound(play):
    """`play` (a method of a Session that plays a turn), the turn bound to what it begins with (`_Turn`) for the calling thread."""
    @functools.wraps(play)
    def bound(self, *args, **options):
        before = getattr(self._begun, "turn", None)
        with self.alone:                          # (not while it is being set: a turn begins with the whole of a state)
            if self.lease is not None:            # (nor while it is asked whether another gets the save)
                with contextlib.suppress(LeaseEnded), self.lease.using():
                    pass
            self._begun.turn = _Turn(self)
            self._turns += 1
        try:
            return play(self, *args, **options)
        finally:
            with self.alone:
                self._turns -= 1
            self._begun.turn = before
    return bound


class _Guarded:
    """A model of the second recall lane, asked only while the turn is still this session's (`_Turn`)."""

    def __init__(self, model, check):
        self._model, self._check = model, check

    def __getattr__(self, name):
        found = getattr(self._model, name)
        if not callable(found):
            return found

        def ask(*args, **options):
            self._check()
            return found(*args, **options)
        return ask


class _Bout(NamedTuple):
    """A turn of a fight as the rules worked it out (`Session._worked_out`): with whom, the fight before it, the round (None: it begins), how it ended (None: it
    goes on), the flags it sets, the engine's lines, its own telling and the sentences used by then, where the fight takes a turn (`fighting.turning`), the
    name of the fight, what the player did in a word, and what is seen of the foe now (None: they are off balance, or it is over)."""

    foe: object
    fight: dict
    done: object
    end: str | None
    flags: list[str]
    lines: str
    told: str
    used: list[str]
    beats: list[str]
    mark: str
    intent: str
    coming: str | None

    def told_after(self, *, written: bool) -> dict | None:
        """The fight after the turn, as it is kept."""
        return self.fight if self.done is None else fighting.told_after(self.done, self.foe, beats=self.beats, written=written,
                                                                         used=self.fight["told"]["used"] if written else self.used)


@dataclass(frozen=True)
class _Refused:
    """A plan that never came right: the turn's `cause` and `reason`."""

    cause: str
    reason: str


#: what a session holds that a turn, or a wait, changes, beside its world (`Session.kept`)
_OF_A_TURN = ("turn", "memory_turn_base", "elapsed_minutes", "went_on", "_day", "history", "withheld", "planner_history", "withheld_plans",
              "withheld_last", "_memory_in_history", "planner_recent", "last_outcome", "last_plan", "opening_due", "told_lately")


class Session:
    """One play session over one world: planner → gatekeeper → writer → gatekeeper → commit, a turn at a time.

    `models` is the text model (a `TextGeneration`, or any object with its `chat_json`), or an object that carries one as
    `.text` (a `ModelSet`, whose `embedding` and `decision` then serve the optional second lane of memory recall); None
    or an unconfigured model can preview a turn but not play one. `plan=False` skips the planner (the writer then
    proposes flags itself and never sees persona text or memory). `memory` is a MemoryStore (None: no memory, and every
    request is what it was without one); a store without a tier policy takes this zone's, and one that stays on disk is
    changed, and the session played, only once it has a save (`standing`). `act()` plays a turn and
    returns a TurnResult; `preview()` returns the requests a turn would send, without sending anything; `advance()`
    moves the clock outside a turn; `resume()` sets the session to a saved state. A day that ended (in a turn or a wait)
    is consolidated at the start of the next `act()` or `advance()`, after the world save of what ended it; a save keeps
    the last day whose end was handled (`consolidated_day`), so a session resumed from it owes what this one owed.
    `session_id` is a random id made for this session alone: a model whose extra headers hold `{session}` sends it in
    every request of this session (`theseed.llm.bind_session`; the session uses that model's copy for it).
    """

    @property
    def world(self) -> World:
        """Only the turn awaiting its writer sees the uncommitted round."""
        turn = getattr(self._begun, "turn", None)
        if turn is not None and turn.session is self and turn.round_world is not None and turn.timeline == self._timeline:
            return turn.round_world
        return self._world

    @world.setter
    def world(self, world: World) -> None:
        self._world = world

    def __init__(self, world: World, models, *, memory=None, plan: bool = True, attempts: int = 2,
                 history_turns: int = 6, minutes_per_turn: int = 5, audience: str | None = None,
                 memory_pace: MemoryPace = MemoryPace(),
                 defer_memory: bool = False):
        self.session_id = new_session_id()
        models = bind_session(models, self.session_id)
        llm = models if models is None or hasattr(models, "chat_json") else getattr(models, "text", None)
        self.models = models
        #: the hold of the save this session plays (`SaveGame`'s `SaveLease`), the last it had, or None (`standing`). It is of one
        #: save as long as it lasts
        self.lease = None
        #: the directory of that save (`SaveRoot.identity`), or of the one it is shown, or None
        self.home: tuple | None = None
        #: whether it was resumed only to be shown (a SaveGame that only reads)
        self.shown_only = False
        self._lent = False                        # its memory is a shared world's, which says itself who may change it
        self._owner_check = None                  # and whether it is still open (`_lend_memory`)
        self._begun = threading.local()           # the turn the calling thread plays (`_Turn`)
        self._timeline = 0                        # how often it was set to another state (`resume`)
        self._turns = 0                           # how many turns are being made of it now, by whatever thread
        #: held for every change of what the session holds, and while it is written: what is written is no half of a turn
        #: (always the first lock that is taken: before the save's, never inside it)
        self.alone = threading.RLock()
        self.memory_policy: TierPolicy | None = None
        self.world = world
        #: the player a shared world's turn belongs to (`player:<id>`, RFC-0003): what it recalls, what its memories are
        #: recorded as, and the rules a world of many players adds to a request. None in a single-player session.
        self.audience = audience
        self.memory = memory
        #: write memory only when `commit_memory` is called (a shared world: after the world save, the commit point):
        #: the turn's memories, and before them the consolidations of a day that ended (`_end_of_day`), computed when
        #: the turn starts; False writes both as a single-player session always did.
        self.defer_memory = defer_memory
        self._after_save: list[str] | None = None
        self._pending_memory: tuple | None = None
        self._consolidations: list[tuple] = []    # (npc, the prepared consolidation or None, its arguments)
        self.memory_reports: list = []            # every consolidation report, in order
        self.memory_failed: list[tuple[str, str]] = []       # (NPC id, error class) of each consolidation that gave none
        self._day = world.phase()[2]              # the main cycle the last end-of-day check saw
        self._saved = False                       # a save is this session's commit point (`saved`, `save_opened`)
        self._saved_minute: int | None = None     # the world minute of the last save that succeeded (or was resumed)
        self.llm, self.plan = llm, plan
        self.minutes_per_turn, self.history_turns = minutes_per_turn, max(0, history_turns)
        world.turn_minutes = minutes_per_turn
        #: whether a turn a model wrote was committed since the session was made or set (`SaveGame`: what was to be told in another zone)
        self.went_on = False
        self._ring: int | None = None             # the ring of the time the turn that is played is told of (`World.ring`)
        self.memory_pace = memory_pace
        self.attempts = max(1, attempts)
        # The writer's history holds the player's actions and the prose it wrote. In a zone that has personas that prose
        # can echo persona text, so the planner keeps a history of its own (see `planner_messages`): the player's actions and
        # the plans the engine validated and committed, nothing the writer produced. A zone without personas has no such
        # text to echo: its planner reads the writer's history, as it always did, and these three stay empty.
        self.history: list[dict] = []
        #: positions in `history` of messages no model is given (a host cannot vouch for them): `told_history` leaves
        #: them out; they stay in `history`, which a save keeps as it is
        self.withheld: frozenset[int] = frozenset()
        #: the same in the planner's history, and whether what is kept of the last turn beside it (`planner_recent`, `last_outcome`) is
        self.withheld_plans: frozenset[int] = frozenset()
        self.withheld_last = False
        #: whether the opening of the zone goes with the next request; None: with the first turn of this session's world. (A shared
        #: world's turns are everybody's: it says what holds for the player, `PlayerState.opening`.)
        self.opening_due: bool | None = None
        #: what the turn that is committing wrote (`Writing`), from its last check on
        self.writing: Writing | None = None
        self.planner_history: list[dict] = []
        self._memory_in_history = False
        self.planner_recent = ""                  # the planner's own last plan text: what its place lookup matches
        self.last_outcome: dict | None = None     # what the engine confirmed for the last committed turn
        self.turn = 0
        #: the played minutes of the save this session is part of (RFC-0002 §2.6): the save's `elapsed_minutes` at
        #: the last resume, plus the minutes the clock moved on since. A shared NPC memory (COMPANION, WORLD_UNIQUE)
        #: is recorded and recalled by it; a VENDOR's memory stays on its zone's `minute` (`_memory_minute`). A
        #: session of no save starts at its world's clock, so its events are timed as they always were.
        self.elapsed_minutes = world.minute
        #: what the memory counts as turn 0 of this session: the turns a multi-zone save committed in its other
        #: zones (`resume`'s `memory_turn`). A memory event of this session's turn N is recorded as turn
        #: `memory_turn_base + N`, so one save's memory has one commit point whatever zone a turn was played in.
        self.memory_turn_base = 0
        #: the world as this session was given it, nothing played: what a zone the save holds nothing of begins from
        #: (`SaveGame.resume`), whatever was played here since
        self.unplayed = world.snapshot()
        self.last_plan: dict | None = None
        #: the player's character as the writer is told it (`{"名字": …, "外觀": …}`), or None: a host that knows it sets it
        self.character: dict | None = None
        #: where the people of the zone stand, and what they do, in a picture the host shows the player (a 3D scene): the name
        #: -> one line of the host's own, never anything a player or a scene wrote. Background for both requests (`staging`)
        self.staged: dict[str, str] = {}
        #: what the recalls of this turn may spend, given by a host that may play it a second time: both times together. None: every
        #: turn has a budget of its own
        self.recall_budget: RecallBudget | None = None
        #: whom of the zone's NPCs this player has met, id -> the name they were met by, where the host keeps that (a shared
        #: world); None: whom the history has (`_there`)
        self.met: dict[str, str] | None = None
        self._line = ""                           # the player's line of the turn that is played
        #: whether a flag the planner proposes, and every rule allows, is asked of once more before it is established (`flagcheck`),
        #: of the Decision model of `models`: a host's choice. Without an answer no flag is established, and of none that is not, whoever
        #: refused it, the turn is told as if it were (`_stead`)
        self.check_flags = False
        #: the flags this very line was already found not to do, where a host plays one turn more than once (`SharedWorld.act`): none of
        #: them is asked of again, for an answer that may fall otherwise. None: a turn is played once
        self.undone: set[str] | None = None
        self._doubted: tuple[str, str] | None = None       # (of the turn that is played: the flag not established, and why)
        self._stead: str | None = None                     # (... and the beat that is told in place of the plan's, where that had it done)
        self._denied: str | None = None                    # (... and the flag that was proposed and is not established, whoever refused it)
        self._told_done: str | None = None                 # (`TurnResult.told_done`)
        #: where the seed of a fight comes from: it is kept with the fight from the commit it begins in, and no die is thrown before that
        self.fight_seed = lambda: secrets.randbits(63)
        #: which turns of a fight a writer is asked to tell: the first, the last and where it takes a turn ("turns": three to five of a fight), the first and
        #: the last ("ends"), or none ("none"); the engine tells the others
        self.fight_written = "turns"
        #: the engine's sentences that this player's fights used, the oldest first (`fight_prose`): the next does without them while there are others. It is
        #: in no save: a host that has a session for each turn keeps it (`SharedWorld`), and who starts anew may read one twice
        self.told_lately: list[str] = []
        #: asked right before a writer is, by a host that lets only so many be asked; None: always
        self.may_ask = None
        #: whether this session plays turns of a fight alone, past whoever waits for a model (`SharedWorld.act`'s `aside`)
        self.aside = False

    @property
    def memory(self):
        """The MemoryStore the session remembers in, or None: changed only while the session may (`changing`,
        `theseed.memory.LeasedMemory`). A store is of one session as long as it lasts, from when it is given to it
        (MemoryRuleError for one that is another's: open another store). Another is given before the save is begun, resumed or
        reopened, never while it is played, nor while a turn is being made (RuntimeError); what was held of the one before
        reads and changes nothing from then on."""
        return self._memory

    @memory.setter
    def memory(self, store) -> None:
        with self.alone:
            if self._turns or self.standing() == "playing":
                raise RuntimeError(NOT_NOW)
            if store is None:
                self._memory = None
                return
            if self.audience is None and getattr(store, "grouped", False) and not is_anothers(store, self):
                raise MemoryRuleError(GROUPED)
            belongs(store, self)
            self._remember_by(store)

            def its() -> None:
                if self._memory is not handle:
                    raise MemoryRuleError(NOT_ITS_MEMORY)

            @contextlib.contextmanager
            def change():
                with self.changing():
                    its()
                    yield

            @contextlib.contextmanager
            def look(held):
                its()
                with self._looked_at(held) as shown:
                    yield shown
            self._memory = handle = LeasedMemory.of(_bare(store), change, look, its)

    def _remember_by(self, store) -> None:
        """The tiers of this session are the store's, and its zone's NPCs are among them."""
        held = getattr(store, "policy", None)
        policy = held if held is not None else TierPolicy()
        policy.add_zone(self.world.zone)
        if held is None and hasattr(store, "policy"):
            store.policy = policy
        self.memory_policy = policy

    def _lend_memory(self, memory, check) -> None:
        """(a shared world's) Remember in what the world remembers in, as it does: it says who may change it, and `check` raises once
        the world is not open any more, not this session of one turn."""
        if memory is not None:
            self._remember_by(memory)
        self._memory, self._lent, self._owner_check = memory, True, check

    @contextlib.contextmanager
    def _looked_at(self, store):
        """`store` as this session may look at it: its own while it plays (`halted`); before and after, and for a preview, one that writes
        nothing, not even what it owes to a save (`SqliteStore.looked_at`)."""
        lease = self.lease
        standing = self._stands_by(lease)
        if not hasattr(store, "looked_at"):
            yield store
        elif standing == "playing" and not getattr(self._begun, "preview", False):
            with store._read_for(lease.lease, lease.using) if hasattr(store, "_read_for") else contextlib.nullcontext():
                yield store                       # (as long as it does: the save may go to another in the middle of it)
        elif (standing == "free" or standing == "closed" and not self.keeps) and not getattr(self._begun, "preview", False):
            yield store                           # it plays, with a memory that is nobody else's and of no save
        else:
            with store.looked_at() as shown:
                yield shown

    @property
    def keeps(self) -> bool:
        """Whether what this session's NPCs are told stays when the process ends: a memory that does not say so of itself
        (`durable = False`, an InMemoryStore) is taken for one that does."""
        return self._memory is not None and not self._lent and bool(getattr(self._memory, "durable", True))

    def standing(self) -> str:
        """Where the session stands, which says what it may do:

        - "free": it was never given a save, and nothing of it stays: it plays, and SaveGame.start begins a save with it as it is.
        - "unopened": as "free", but with a memory that stays on disk (`keeps`): it plays once it has a save.
        - "playing": it has the save (`lease`), and nobody else does.
        - "closed": the root it had the save by was closed. What it holds is as good as ever: SaveGame.reopen, or the next write,
          takes the save again if nobody changed it. Until then it plays only without a memory that stays.
        - "over": another took the save, or what is on disk is not known: SaveGame.resume reads it.
        - "shown": it was resumed only to be shown.
        """
        return self._stands_by(self.lease)

    def _stands_by(self, lease) -> str:
        """`standing`, by the hold it had when it was asked: whoever goes on by the answer goes on with that very hold."""
        if self.shown_only:
            return "shown"
        if lease is None:
            return "unopened" if getattr(self, "_memory", None) is not None and self.keeps else "free"
        if lease.refusal() is None:               # (as far as the calling thread goes: a change it began it finishes)
            return "playing"
        return "closed" if lease.closed else "over"

    @property
    def halted(self) -> str | None:
        """Why no turn and no wait is taken as it stands (`standing`, `SessionHalted`), or None."""
        lease = self.lease
        standing = self._stands_by(lease)
        if standing == "unopened":
            return NOT_OPENED
        if standing == "shown":
            return ONLY_SHOWN
        if standing == "over":
            return lease.refusal()
        return NOT_REOPENED if standing == "closed" and self.keeps else None

    @contextlib.contextmanager
    def changing(self):
        """The block in which this session changes what it is, and what the NPCs remember of it: SessionHalted when it may not
        (`halted`), and nobody takes its save over before the block is left."""
        with self.alone, contextlib.ExitStack() as inside:
            held = False
            if self.lease is not None and not self.shown_only:
                try:                              # (a change that began goes on to its end, though the hold was ended meanwhile)
                    inside.enter_context(self.lease.using())
                    held = True
                except LeaseEnded:
                    pass
            if not held and self.halted is not None:
                raise SessionHalted(self.halted)
            yield

    def magic_rule(self) -> str:
        ms = self.world.zone.magic_system
        return MAGIC_RULES["none"] if ms == "none" else MAGIC_RULES["other"].format(system=ms)

    def system_prompt(self) -> str:
        base = system_rules(self.audience is not None).format(world=dump_json(self.world.zone.world_name), magic_rule=self.magic_rule())
        return base if self.plan else base + WRITER_FLAG_RULE

    def remembers(self) -> bool:
        """Whether this session keeps memory for any NPC of its zone."""
        return self.memory is not None and any(self.memory_policy.records(n.id) for n in self.world.npcs)

    def _opens(self) -> bool:
        return self.turn == 0 if self.opening_due is None else self.opening_due

    def told_history(self) -> list[dict]:
        """The writer's history without what is `withheld`: all of it that reaches a request."""
        return [m for i, m in enumerate(self.history) if i not in self.withheld] if self.withheld else self.history

    def staging(self) -> list[dict]:
        """`staged` as the requests say it: of those alone who may appear now (the roster), for that somebody else is there is
        nothing to be told of; nor is a line that speaks of somebody else who may not, not yet or no more."""
        if not self.staged:
            return []
        here = speakable(self.world)
        present = {name for n in here for name in names_of(n)}
        gone = {name for n in self.world.npcs if n not in here for name in names_of(n)} - present
        others = _NameSet(gone | self.world.absent_names(), among=present)
        return [{"名字": n.name, "此刻": self.staged[n.name]} for n in here if n.name in self.staged and not tells_of(others, self.staged[n.name])]

    def departed(self, player_input: str = "") -> list[dict]:
        """The NPCs of the zone who have left for good (`Npc.until_flags`) and whom this player has met, each as the request
        says it: the name, and what is said of them now (`Npc.afterwards`) where the author wrote it. Those who had a line in
        a turn that goes with the request, for nothing else in it says that they are gone, and those the player's line names
        in full, whenever that was: else they would be somebody nobody has heard of. Nobody else, for that there was such a
        person would be news to a player who never met them."""
        met, lately = self._ever_met(), self._recorded(self._sent(self.told_history()))
        return [{"名字": n.name, **({"離開之後": n.afterwards} if n.afterwards else {})} for n in self._gone()
                if lately.get(n.id) == n.name or met.get(n.id) == n.name and called_in(n.name, player_input)]

    def _gone(self) -> list:
        return [n for n in self.world.npcs if any(map(self.world.ref_is_set, n.until_flags))]

    def _ever_met(self) -> dict[str, str]:
        """Whom this player has met here. Not one whose lines are all in turns no model is given: of those it is not known that
        the player ever read them."""
        told = self._recorded(self.told_history())
        met = told if self.met is None else self.met
        unsure = self._recorded([m for i, m in enumerate(self.history) if i in self.withheld]).keys() - told.keys()
        return {npc_id: name for npc_id, name in met.items() if npc_id not in unsure} if unsure else met

    @staticmethod
    def _recorded(history: list[dict]) -> dict[str, str]:
        """Who had a line in the turns of a history, of those who may leave for good, by the name they had it under. (A list of
        ids, as a version before kept it, does not say the name: it is no record.)"""
        return {npc_id: name for m in history if isinstance(m.get(THERE), dict) for npc_id, name in m[THERE].items()}

    def _there(self, obj: dict) -> dict[str, str]:
        """Who had a line in a turn about to commit, of those who may leave for good: a line is under the speaker's name, so
        the player was told it, as nothing else of a text can be known to do. By that name, for another one is news; one longer
        than a save keeps is not cut, for it might be somebody else's then, but left out."""
        speakers = {d["speaker"] for d in obj.get("dialogue") or ()}
        return dict(itertools.islice(((n.id, n.name) for n in self.world.npcs if n.until_flags and n.name in speakers
                                      and len(n.name) <= THERE_CHARS), THERE_MOST))

    def _planner_sent(self) -> tuple[list[dict], dict | None]:
        """The planner's history and the last outcome as its request has them: without those who have left and whom the player
        never met, who are in no other part of it either, nor any name in a list of people that is nobody's now (the pack gave
        them another, and whose it was is not known). By what each field is: people are taken out of the lists of people and
        their names out of what is told; the names of flags are the engine's and stay. What is kept stays as it is."""
        history = [m for i, m in enumerate(self.planner_history) if i not in self.withheld_plans] if self.withheld_plans else self.planner_history
        history, outcome = self._sent(history), self.last_outcome if self.history_turns and not self.withheld_last else None
        known = {**self._recorded(self.told_history()), **self._ever_met()}
        gone = {n.name: (n.name, n.id, *n.aliases) for n in self._gone() if known.get(n.id) != n.name}
        names = {n.name for n in self.world.npcs}
        exact = _NameSet(key for npc in self.world.npcs for key in names_of(npc)).exact

        def people(value) -> tuple[list, dict]:
            """(a list of people without them, whom it was without: each name -> what they are called)"""
            value = value if isinstance(value, list) else []
            out = {name: gone.get(name, (name,)) for name in value if isinstance(name, str) and (name in gone or name not in names)}
            return [name for name in value if not isinstance(name, str) or name not in out], out

        def plan(text: str) -> str:
            try:
                kept = None if json_nesting_exceeds(text) else json.loads(text)
            except (ValueError, RecursionError):
                kept = None
            if not isinstance(kept, dict):
                return text if not gone else dump_json({})            # (no plan of the engine's: nothing says what is in it)
            stage, out = people(kept.get("on_stage"))
            out = {**gone, **out}
            told = {key: _without_names(kept[key], out.values(), exact) for key in ("player_intent", "beat") if isinstance(kept.get(key), str)}
            if "on_stage" in kept and stage != kept["on_stage"]:
                told["on_stage"] = stage
            if FROM_MEMORY in kept and (there := people(kept[FROM_MEMORY])[0]) != kept[FROM_MEMORY]:
                told[FROM_MEMORY] = there
            return text if all(kept[key] == value for key, value in told.items()) else dump_json({**kept, **told})
        if outcome is not None:
            there, out = people(outcome.get("實際在場"))
            outcome = {**outcome, "實際在場": there} if out else outcome
        return [{**m, "content": plan(m["content"])} if m["role"] == "assistant" else m for m in history], outcome

    def _sent(self, history: list[dict]) -> list[dict]:
        """The part of a history that goes with a request: its last `history_turns` turns. A round of a fight that the engine told is none of them: what a
        writer needs of those it is told with the round (`fighting.round_board`)."""
        history = without_rounds(history)
        return history[-2 * self.history_turns:] if self.history_turns else []

    def told_trades(self, player_input: str) -> list:
        """The trades the models of a turn on this line are told of (`trading.told_trades`): the same ones for every request of the turn."""
        if not self.world.trades:
            return []
        apart = self.plan and bool(self.world.personas or self.remembers())       # (then the writer's text orders nothing of the planner's)
        return told_trades(self.world, player_input, self._planned_last() if apart else reply_body(self.world.last_reply, self.told_history()))

    def _trade_ids(self, player_input: str) -> list[str] | None:
        """The ids a model may say the turn made, or None where it is told of no trade and there is no such field."""
        trades = self.told_trades(player_input)
        return possible(self.world, trades) if trades else None

    def messages_for(self, player_input: str, persona_block: str = "", memory_block: str = "",
                     quests: tuple | None = None, ledger: list[str] | None = None) -> list[dict]:
        """(`ledger`: what is told of money and things; None: what a writer is told that says itself which trade the turn made)"""
        if ledger is None:
            ledger = for_planner(self.world, player_input, self.told_trades(player_input), writes=True)
        hist = [_as_sent(m) for m in self._sent(self.told_history())]
        return ([{"role": "system", "content": self.system_prompt()}] + hist
                + [{"role": "user", "content": build_turn_message(self.world, player_input, self._opens(), persona_block,
                                                                   memory_block=memory_block, character=self.character, quests=quests,
                                                                   departed=self.departed(player_input), staged=self.staging(),
                                                                   before=_turns(self._sent(self.told_history())), ledger=ledger)}])

    def writer_messages(self, player_input: str, cast_names: list[str], memory_block: str = "",
                        flags: tuple[str, ...] = (), trade: str | None = None) -> list[dict]:
        """The plan-mode writer's messages. Persona bodies are characterization data for the cast members
        that have one; the block sits before 【玩家行動】 (the player's line and the validated plan stay
        last), and no guard reads this text. In a zone that has personas every such request carries the rule that keeps
        the NPC card on top, block or not: the writer's earlier prose is in its history and can echo persona text
        after the persona has left the cast. With --no-plan the writer also proposes flags, so `act` calls
        `messages_for` instead. `memory_block` is what the NPCs on stage recall (`_recall`); a session that keeps memory
        adds its rule to every writer request, block or not, for the same reason as the persona rule. Of the quests the
        writer is told those the player may know of now (`quests_told`), and of the ones it is not, what the `flags` this
        turn establishes need: what the writer reads it may say. `trade` is the id of the one the plan has: what it does is worked out
        here, so the writer reads what changes hands and what is left (`trading.for_writer`)."""
        cast = {npc.id for name in cast_names if (npc := canonical_speaker(self.world, name)) is not None}
        # (a round of a fight is no dealing: what it brings is on the board of the round)
        ledger = [] if self.world.told_round is not None else \
            for_writer(self.world, player_input, self.told_trades(player_input), cast, settle_trade(self.world, trade, flags, cast)[0])
        msgs = self.messages_for(player_input, persona_block=persona_prompt_block(self.world, cast_names),
                                 memory_block=memory_block, quests=quests_told(self.world, flags),
                                 ledger=ledger)
        if self.world.personas:
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n" + PERSONA_RULE}
        if self.remembers() or self._memory_in_history or (self.planner_history and not self.world.personas):
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n" + MEMORY_RULE
                       + ("" if self.audience is None else "\n" + SHARED_MEMORY_RULE)}
        return msgs

    def planner_messages(self, player_input: str) -> list[dict]:
        """The planner's whole request. Without personas it is what it always was: the engine state, the writer's history
        and the player's line. With personas it is built from the engine state, the author's data, the player's actions,
        the plans the engine validated and what the engine confirmed: never from the writer's history or reply (the
        writer may echo persona text, and persona text is for the writer only), and never with a persona block. A session
        that keeps memory builds it the same way in any zone: the writer's history can echo memory, which the planner
        never sees. One thing is judged by that history: which places the player's line speaks of that it never told of
        (`unwritten_places`), so that both requests say the same; what is said is the player's words alone."""
        head = [{"role": "system", "content": PLANNER_PROMPT + (PLANNER_MEMORY_RULE if self.remembers() else "") + "\n世界規則：" + self.magic_rule()}]
        quests = quests_planned(self.world)[0]
        ledger = for_planner(self.world, player_input, self.told_trades(player_input))
        if not self.world.personas and not self.remembers() and not self.planner_history:
            return head + self.messages_for(player_input, quests=quests, ledger=ledger)[1:]
        history, last = self._planner_sent()
        hist = [_as_sent(m) for m in history]
        outcome = dump_json(last) if last else ""
        user = build_turn_message(self.world, player_input, self._opens(), recent=self._planned_last(), outcome=outcome, quests=quests,
                                  departed=self.departed(player_input), staged=self.staging(),
                                  before=_turns(self._sent(self.told_history())), ledger=ledger)
        return head + hist + [{"role": "user", "content": user}]

    def _planned_last(self) -> str:
        """The text a planner's request finds its places by: of the last plan, over the turns the engine told itself
        (`_tell_look`), in which the player went nowhere."""
        if self.planner_recent and not self.withheld_last:
            return self.planner_recent
        plans = [m["content"] for i, m in enumerate(self.planner_history) if m["role"] == "assistant" and i not in self.withheld_plans]
        return next((text for text in reversed(plans) if text != LOOK_PLAN), "")

    def _record_planner(self, player_input: str, plan: dict | None, accepted: list[str], cast: set[str]) -> None:
        """Planner-side record of a committed turn (a zone with personas only): the player's action, the plan the engine
        validated, and the outcome it confirmed (flags it established, NPCs that were actually on stage). Without a plan (the
        engine told the turn itself) the engine's own account of it: nobody there and no flag, and nothing of a plan it
        refused."""
        if plan is None:
            self.planner_history += [{"role": "user", "content": player_input}, {"role": "assistant", "content": LOOK_PLAN}]
            self.planner_recent, self.last_outcome = "", {"成立旗標": [], "實際在場": []}
            return
        names = {n.id: n.name for n in self.world.npcs}
        self.planner_history += [{"role": "user", "content": player_input},
                                 {"role": "assistant", "content": dump_json(plan)}]
        self.planner_recent = " ".join(str(plan.get(k, "")) for k in ("player_intent", "beat"))
        self.last_outcome = {"成立旗標": list(accepted), "實際在場": [names[i] for i in sorted(cast) if i in names]}

    def _told_plan(self, plan: dict) -> dict:
        """The plan as anybody but its planner may read it: the writer, a later turn, the memory. Who is on stage, how the story
        moves and which flag is established are of the engine's own lists. The rest is the planner's own words, and it may have
        been told what no player may know yet (`quests_planned`): then, unless this very turn establishes it, engine words
        stand for them. So nothing hidden is in a plan, whatever the planner was asked or wrote.

        Nor are its words told of a turn somebody on stage is to remember in (FROM_MEMORY): it knows of no memory, and what it
        makes of one, "you never told me", say, the writer would write though the memory in its own request says otherwise.

        Nor of one whose flag was not established after all, refused by the rules or by a second look (`_stead`): it planned the thing
        done. What is told is that it is not yet, and which it is as far as the player may be told: a player who reads the turn is to
        see that something is missing."""
        undone = self._stead if is_undone_beat(self._stead) else ""
        if undone:
            plan = {**plan, "progress": "日常互動"}
        if plan.get(FROM_MEMORY):
            return {**plan, "player_intent": OWN_INTENT, "beat": MEMORY_BEAT + undone}
        if self._stead is not None:
            return {**plan, "player_intent": OWN_INTENT, "beat": self._stead}
        if quests_planned(self.world)[1] <= set(plan.get("set_flags") or ()):
            return plan
        return {**plan, "player_intent": OWN_INTENT, "beat": OWN_BEAT}

    def _refused_stead(self, proposed, stage: set[str]) -> str:
        """The beat in place of that of a plan the rules allow no flag of: that what the player is after is not done, and not which it
        is, for the writer is told of no flag that may not be set. Of one that is established already that would be wrong: then only
        that the turn is what the player does."""
        why = self.world.check_flags_detail(proposed, stage)[1] if isinstance(proposed, list) else []
        return OWN_BEAT if why and all(reason == "established" for _, reason in why) else undone_beat()

    def _refused_flag(self, proposed, stage: set[str]) -> str | None:
        """The flag of this zone that the rules did not let a plan set, of those not set already; None for none."""
        why = self.world.check_flags_detail(proposed, stage)[1] if isinstance(proposed, list) and all(isinstance(f, str) for f in proposed) else []
        return next((flag for flag, reason in why if reason != "established" and flag in self.world.allowed_flags), None)

    def _did_not_happen(self, player_input: str, plan: dict | None, narration: str) -> donecheck.Undone | None:
        """What this turn did not do and its text may tell as done: the step whose flag was proposed and is not established; the foe the line
        speaks of, whom nobody fought; the trade the line is about, which was not made. None for any other turn, of which nothing is asked; and
        for one whose step nobody could look at, which the player is told as it is (`_unconfirmed`), and there may be nobody to ask."""
        if not self.check_flags or plan is None or plan.get("set_flags") or self.world.only_looked \
                or self._doubted is not None and self._doubted[1] == REASON_PLAN_UNCHECKED:
            return None
        if self._denied is not None and (condition := condition_of(self.world, self._denied)):
            said, title = self._step(self._denied)
            return donecheck.Undone(donecheck.FLAG, {**condition, "玩家這一回合寫的": player_input},
                                    f"「{said}」" if said else f"《{title}》要他做的那一步" if title else "玩家想做成的那件事")
        foe = fighting.named_here(self.world, player_input)
        if foe is not None and fighting.tells_of_blows(narration):
            return donecheck.Undone(donecheck.FOE, {"對手": foe, "玩家這一回合寫的": player_input}, foe)
        if self.world.trades and not plan.get("trade") and is_about_dealing(self.world, player_input, "") and is_about_dealing(self.world, "", narration):
            return donecheck.Undone(donecheck.TRADE, {"玩家這一回合寫的": player_input})
        return None

    def _tells_it_done(self, undone: donecheck.Undone, body: str) -> bool | None:
        """`donecheck.tells_it`, of the Decision model of this turn. It is no call the turn cannot do without: where there is no room for it now
        nobody knows, and the player is told so."""
        turn, decision = getattr(self._begun, "turn", None), getattr(self.models, "decision", None)
        return None if decision is None else donecheck.tells_it(decision if turn is None else turn.guard(decision), undone, body)

    def _step(self, flag: str) -> tuple[str, str]:
        """(the trigger of a flag, the title of its quest), as far as every request of the turn has them; "" for none. So of a flag that may not be
        set now, which the rules refused, no trigger: what it waits for is nobody's to know yet."""
        if flag in flags_withheld(self.world):
            return "", ""
        return (self.world.trigger_of(flag) if flag in self.world.settable_flags() else ""), next((quest.title for quest in self.world.zone.quests if flag in quest.flags and quest_open(self.world, quest)), "") or ""

    def _undone_stead(self, flag: str) -> str:
        """The beat in place of that of a plan whose flag a second look did not establish, with what the flag is about, as a writer may be
        told: its trigger, or the quest it is of; no word of one that is withheld."""
        said, title = self._step(flag)
        return undone_beat(f"「{said}」" if said else f"《{title}》要他做的那一步") if said or title else undone_beat()

    def _ids(self, names) -> tuple[set[str], bool]:
        """(canonical ids that may appear now, whether any string entry named someone who may not).
        Non-string entries are ignored here (the shape check rejects them); every string is judged."""
        eligible = {n.id for n in speakable(self.world)}
        ids, dropped = set(), False
        for x in names if isinstance(names, list) else []:
            if not isinstance(x, str):
                continue
            npc = canonical_speaker(self.world, x)
            if npc and npc.id in eligible:
                ids.add(npc.id)
            else:
                dropped = True
        return ids, dropped

    def _writer_cast_problem(self, obj, stage: set[str] | None) -> list[str]:
        """The writer's cast, judged like the planner's and before any format check: a name in `present` or a speaker of
        `dialogue` that is no NPC who may appear now (unknown, or gated), or, with a plan, one outside the validated stage,
        refuses the reply, whatever container a malformed one brings it in (`proposed_names`). An NPC of the cast
        missing from `present` is not judged here: the shape check retries it (and a flag's NPC left out is
        `_left_out`'s retry), as it retries an allowed name in a malformed container. Entries that are not strings are
        the shape check's too."""
        if not isinstance(obj, dict):
            return []
        ids, dropped = self._ids(proposed_names(obj, ("present", "dialogue")))
        if dropped or (stage is not None and ids - stage):
            return ["敘事者安排了不得登場的人物"]
        return []

    def _flag_problem(self, obj, cast: set[str], plan_flags: list[str] | None) -> list[str]:
        """Flag-related problems of a parsed response. Any problem here discards the whole turn:
        a rejected outcome never gets a second attempt within the same turn."""
        if not isinstance(obj, dict):
            return []
        if plan_flags is not None:                       # writer in plan mode
            if "set_flags" in obj:
                return ["set_flags（計畫模式下敘事者不得提案旗標）"]
            proposals = plan_flags
        else:                                            # planner, or writer with --no-plan: set_flags is required
            if "set_flags" not in obj:
                return [FLAGS_MISSING]
            proposals = obj["set_flags"]
            if not isinstance(proposals, list) or not all(isinstance(x, str) for x in proposals):
                return [FLAGS_MALFORMED]
        if len(proposals) > 1:
            return ["set_flags（每回合最多一個）"]
        return self._refused(self.world.check_flags(proposals, cast=cast)[1])

    def _flag_doubt(self, flag: str, request: list[dict]) -> str | None:
        """Why a flag the rules allow is not to be established all the same (a key of FLAG_DOUBTS), or None: asked of the Decision model
        where the host wants it (`check_flags`), which is told what brings it about, the player's line and the turns before it, the last two
        from what the planner itself was told (`request`). One whose author wrote too little to judge it by goes by the rules alone
        (`flagcheck.unjudged`): refused here it could never be established. One this line was already found not to do is not asked of
        again (`undone`); one nobody could say of is."""
        if not self.check_flags or not condition_of(self.world, flag):
            return None
        if self.undone is not None and flag in self.undone:
            return REASON_PLAN_UNMET
        turn = getattr(self._begun, "turn", None)
        decision = needed(getattr(self.models, "decision", None))
        if decision is None:
            return REASON_PLAN_UNCHECKED
        met = did_it(decision if turn is None else turn.guard(decision), flag_state(self.world, flag, self._line, turns_before(request)))
        if met is False and self.undone is not None:
            self.undone.add(flag)
        return None if met else REASON_PLAN_UNCHECKED if met is None else REASON_PLAN_UNMET

    def _trade_problem(self, obj, offered: list[str] | None, flags, cast: set[str]) -> list[str]:
        """Why the trade a reply says the turn made cannot be, in whatever container it says it; [] when it can, or it says none."""
        named = _nested(obj.get("trade"), str) if isinstance(obj, dict) and offered is not None else []
        if not named:
            return []
        if len(named) > 1:
            return ["trade（每回合最多一筆）"]
        why = "不在這一回合可以成立的交易裡" if named[0] not in offered else settle_trade(self.world, named[0], flags, cast)[1]
        return [f"trade（{why}）"] if why else []

    def _refused(self, refused: list[str]) -> list[str]:
        """Player notes must not distinguish a withheld or foreign flag from one nobody declared."""
        held, said = flags_withheld(self.world), []
        for line in refused:
            flag, _, why = line.removesuffix("）").rpartition("（")
            of_a_flag = why in World.REASON_TEXT.values()
            hidden = flag in held or flag not in self.world.allowed_flags
            said.append(World.REASON_TEXT["undeclared"] if of_a_flag and hidden else line)
        return said

    def _plan(self, pmsgs: list[dict], notes: list[str], retries: list[str] | None = None, trades: list[str] | None = None) \
            -> "tuple[dict, set[str]] | _Refused":
        """Plan and gatekeep BEFORE the writer sees anything. `pmsgs` is the planner's request. Format and transport
        problems are retried, and so is a plan that puts on stage a person who may not appear: whoever it was, it is asked for
        again in the same words, and nothing of the refused plan is used, kept or sent back.

        A flag the rules refuse (someone it needs is not on stage, a prerequisite does not hold, more than one, one that
        is no flag) is the planner's mistake, not the player's: from then on this turn establishes no flag at all,
        whatever is proposed, so a refused proposal never gets a second try. The plan is made again while attempts are
        left, told only that no flag can be established, and at the last attempt, or when what is made then cannot be
        used, whatever is wrong with it, the plan goes on without its flag. A trade that cannot be made (`trades` are the ids of those that
        can) is refused the same way, and takes the flag along: one proposal, one try. So it does at once where a second one could not be had at once
        (`spared`): nobody waits for what there is something else for. Where the host has flags looked at (`check_flags`) it goes on
        without its words too (`_refused_stead`), for they have the thing done, and so does one made again that proposes a flag all the same. One the rules allow and a second look does not (`_flag_doubt`,
        taken only at a sound plan that proposes a flag: any other turn makes no call more) is no reason to plan again: the plan goes on
        at once without its flag, without a trade and without its words (`_told_plan`), so that a turn never waits, for a plan, on what its narration needs.
        (plan, validated stage), or the cause and the reason of the discard (`TurnResult.cause`, "service" when the last
        attempt could not reach the model, else "refused"; `TurnResult.reason`). `retries` is given the code of every
        attempt that was made again (`TurnResult.retries`)."""
        again = [] if retries is None else retries
        failed = _Refused("refused", REASON_PLAN_FORMAT)
        flagless, spare = False, None           # a flag was refused; the last sound plan whose flag it was, without it
        schema = plan_schema(self.world, self.remembers(), trades)
        shape = shape_schema(plan_schema(self.world, trades=trades))
        nothing, ask = {"set_flags": [], **({} if trades is None else {"trade": []})}, NO_FLAG_ASK if trades is None else NO_TRADE_ASK
        names = {n.id: n.name for n in self.world.npcs}
        request = pmsgs
        for attempt in range(self.attempts):
            if attempt:
                again.append(failed.reason if failed.reason.startswith("plan_") else "plan_" + failed.reason)
            failed = _Refused("refused", REASON_PLAN_FORMAT)
            malformed, fault = False, ""
            self._still_ours()                    # right before the request, and after all of it was read
            try:
                llm = self.llm if spare is None else spared(self.llm)
                plan = normalize_names(self.world, unwrap(llm.chat_json(pmsgs, schema, "turn_plan", temperature=0.3)),
                                       ("on_stage",))
            except DuplicateKeyError:
                notes.append("（規劃輸出損壞：JSON 物件含重複的鍵）")
                return spare if spare is not None else failed
            except WrappedTooDeep:                       # what it holds cannot be judged: refused as it is
                notes.append("（規劃輸出損壞：JSON 物件包在太多層陣列裡，無法判讀）")
                return spare if spare is not None else failed
            except _UnsafeReply:
                notes.append("（規劃輸出損壞：JSON 巢狀過深或含非有限數值，無法判讀）")
                return spare if spare is not None else failed
            except (MalformedResponse, UnusableResponse) as e:  # judge the object that was found, then reject the response
                plan, malformed = normalize_names(self.world, e.candidate, ("on_stage",)), True
                fault = reply_fault(e, "wrapped")
            except DECODE_ERRORS as e:
                plan, fault = None, reply_fault(e)
            except NoRoom:
                if spare is not None:
                    again.pop()                   # (it was not made again)
                    return spare
                failed = _Refused("service", REASON_SERVICE)
                continue
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                failed = _Refused("service", REASON_SERVICE)
                continue
            if isinstance(plan, dict):
                proposals = plan.get("set_flags")
                stage, dropped = self._ids(proposed_names(plan, ("on_stage",)))   # whatever container holds them
                asked = self._ids(proposed_names(plan, (FROM_MEMORY,)))[0] & stage if FROM_MEMORY in schema["properties"] else set()
                if FROM_MEMORY in schema["properties"]:      # (never what a plan is refused for: whoever is not on stage is not asked)
                    plan = {key: value for key, value in plan.items() if key != FROM_MEMORY}
                named = _nested(plan.get("trade"), str) if trades is not None else []
                plan = mended_plan(plan, player_words(self._line), shape)
                if flagless:
                    plan = {**plan, **nothing}
                flagged = self._flag_problem(plan, stage, None)
                unread = bool(flagged) and flagged[0] in (FLAGS_MISSING, FLAGS_MALFORMED)
                if not flagged and plan["set_flags"]:
                    plan = {**plan, "set_flags": self.world.check_flags(plan["set_flags"], cast=stage)[0]}
                dealing = [] if flagged else self._trade_problem(plan, trades, plan["set_flags"], stage)
                flagged += dealing
                if dropped or unread:
                    again_ = dropped and not unread and spare is None and attempt + 1 < self.attempts
                    notes.append(GATE_REFUSED + "規劃（" + "、".join(flagged + (["安排了不得登場的人物"] if dropped else []))
                                 + ("），要求重做" if again_ else "），本回合作廢" if spare is None else "），採用前一份規劃"))
                    failed = _Refused("refused", REASON_PLAN_FORMAT if unread else REASON_PLAN_CAST if dropped
                                      else REASON_PLAN_TRADE if dealing else REASON_PLAN_FLAG)
                    if not again_:
                        return spare if spare is not None else failed
                    flagless = flagless or bool(flagged)              # a refused flag gets no second try here either
                    pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + PLAN_CAST_ASK
                                      + (DEPARTED_ASK if self.departed(self._line) else "") + (ask if flagless else "")}]
                    continue
                if flagged:
                    self._denied = self._denied or self._refused_flag(proposals, stage)
                    flagless, plan = True, {**plan, **nothing}
                    notes.append("（規劃提出的交易不能成立（" + "、".join(dealing) + "），本回合沒有東西換手）" if dealing else
                                 "（規劃提出的旗標不能成立（" + "、".join(flagged) + "），本回合不成立任何旗標）")
                if not malformed and valid_plan(plan, shape):
                    sound = {**plan, "on_stage": [names[i] for i in sorted(stage)],
                             **({FROM_MEMORY: [names[i] for i in sorted(asked)]} if self.remembers() else {})}, stage
                    proposed = plan["set_flags"]
                    doubt = self._flag_doubt(proposed[0], request) if proposed else None
                    if doubt is not None:
                        self._denied = proposed[0]
                        self._doubted, self._stead = (proposed[0], doubt), self._undone_stead(proposed[0])
                        notes.append(f"（規劃提出的旗標不能成立（{FLAG_DOUBTS[doubt]}），本回合不成立任何旗標）")
                        return {**sound[0], **nothing}, stage     # (nor does what was dealt with it: it is told as not done)
                    # (a plan made again that proposes one all the same has it done, too, whatever became of the flag; and so has one its trade)
                    undone = self.check_flags and (flagged or flagless and (proposals or named))
                    self._stead = self._refused_stead(proposals, stage) if undone else None
                    if trades is not None and self._stead is None and not plan["trade"] and not plan["set_flags"] \
                            and (flagless and named or tells_of_a_trade(self.world, self.told_trades(self._line), plan["beat"])):
                        sound = {**sound[0], "player_intent": OWN_INTENT, "beat": OWN_BEAT}, stage     # (what the writer would tell of did not happen)
                        if not flagged and not flagless and spare is None and attempt + 1 < self.attempts:
                            notes.append("（規劃寫了成交卻沒有填交易，要求重做）")
                            spare, failed = sound, _Refused("refused", REASON_PLAN_TRADE)
                            pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + UNNAMED_ASK}]
                            continue
                    if not flagged:
                        return sound
                    spare, failed = sound, _Refused("refused", REASON_PLAN_TRADE if dealing else REASON_PLAN_FLAG)
                    pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + ask}]
                    continue
            fault = fault or (shape_fault(plan, shape) if isinstance(plan, dict) else "json")
            failed = _Refused("refused", f"{REASON_PLAN_FORMAT}_{fault}")
            notes.append(PLAN_REPLY_NOTES.get(fault, "（規劃格式不符 schema，要求重寫）"))
            pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + "規劃格式不正確，請照 schema 重新輸出。" + (shape_ask(plan, fault, shape) if isinstance(plan, dict) else "")
                              + (ask if flagless else "")}]
        return spare if spare is not None else failed

    def _scene(self, obj: dict) -> tuple[dict, set[str], bool]:
        """Drop quote-only lines, mend the others (`quality.mend_line`); map names to canonical ids. Returns (turn, ids
        present, whether every line is what its speaker says beyond a doubt)."""
        present = {canonical_speaker(self.world, x).id for x in obj.get("present", [])}
        lines, sound = [], True
        for d in obj.get("dialogue", []):
            npc = canonical_speaker(self.world, d["speaker"])
            line, clear = mend_line(d["line"], (d["speaker"], *((npc.name, npc.id, *npc.aliases) if npc else ())))
            sound = sound and clear
            if has_visible_text(line):
                lines.append({"speaker": d["speaker"], "line": line})
        return {**obj, "dialogue": lines}, present, sound

    @staticmethod
    def _put_right(scene: dict, context: Context, asked: list[dict]) -> tuple[dict, int]:
        """The scene with its stray simplified characters written the Traditional way (`strays_put_right`), and how many. The one
        object goes in if there are none."""
        lines, choices = scene["dialogue"], scene["choices"]
        texts = [scene["narration"], *(d["line"] for d in lines), *choices]
        told = "\n".join(m["content"] for m in asked if m["role"] != "assistant" and isinstance(m["content"], str))
        right, count = strays_put_right(texts, context, told)
        if not count:
            return scene, 0
        return {**scene, "narration": right[0], "choices": right[1 + len(lines):],
                "dialogue": [{**d, "line": line} for d, line in zip(lines, right[1:])]}, count

    def _discard(self, notes: list[str], reason: str, cause: str = "refused", retries=()) -> "TurnResult":
        return TurnResult("discarded", "", (), tuple(notes), self.world.snapshot(), cause, reason=reason,
                          retries=tuple(retries))

    # ------------------------------------------------------------------ memory

    def _memory_minute(self, npc_id: str) -> int:
        """The clock a memory of `npc_id` is recorded and recalled (and consolidated) by (RFC-0002 §2.8): a VENDOR's
        memory belongs to its zone alone and uses that zone's `minute`; a memory shared across zones (COMPANION,
        WORLD_UNIQUE) is timed by the save's `elapsed_minutes` (which only grows, across zones)."""
        rule = self.memory_policy.rule(npc_id) if self.memory_policy is not None else None
        if rule is not None and rule.zone_scoped:
            return self.world.minute
        return self.elapsed_minutes

    def _still_ours(self) -> None:
        """Raise when the turn the calling thread plays is not this session's any more (`_Turn.check`)."""
        turn = getattr(self._begun, "turn", None)
        if turn is not None:
            turn.check()

    def _recall_query(self, text: str, lanes: bool, npc_id: str | None = None,
                      budget: RecallBudget | None = None) -> RecallQuery:
        """The query of one turn's recalls, one NPC asked with it: with the second lane, one RecallBudget for all of
        them (the embedding calls of the whole turn; `budget` is the turn's when the caller made one). A shared
        world's session asks for its player's audience (`audience`), so only world memories and that player's own
        are recalled (RFC-0003 §2.2). `npc_id` picks the clock the memory is ranked at (`_memory_minute`: a VENDOR's
        zone clock, a shared memory's elapsed minutes); without it the zone's clock."""
        now = self.world.minute if npc_id is None else self._memory_minute(npc_id)
        turn = getattr(self._begun, "turn", None)
        guard = turn.guard if turn is not None else lambda model: model
        return RecallQuery(text, now_minute=now, half_life=self.memory_pace.half_life(self.world.cycle_minutes()),
                           embedding=guard(getattr(self.models, "embedding", None)) if lanes else None,
                           decision=guard(getattr(self.models, "decision", None)) if lanes else None,
                           budget=(budget if budget is not None else RecallBudget()) if lanes else None,
                           audience=self.audience)

    def _recall(self, ids: list[str], text: str, lanes: bool, notes: list[str] | None) -> tuple[str, dict]:
        """(the memory block of the NPCs `ids` (those that keep memory) for one writer request, recalled for `text`; what each of
        them recalled into it, by id, each text with the id of who said it (`speaker_of`): the echo guard of the turn it is of).
        It is the caller's, and nothing of it is kept here: a preview may recall while a turn is being made. A failure of
        the query itself: no memory this turn, and a note; a failure of one NPC's memory (a vendor whose zone states no id,
        a broken file): no memory of that NPC this turn, and a note naming it, the others recalled as usual (notes only when
        `notes` is given).

        In a shared world whose store keeps groups (`core_parts`) the core impressions are the player's own and the
        world's, half of the room each (`core_for_request`), and what the player's own memory of a turn says is not said
        again by the world's, neither recalled nor in a line of the core (RFC-0003 §2.3)."""
        memory = self.memory
        by_id = {n.id: n for n in self.world.npcs}
        wanted = [by_id[i] for i in ids if i in by_id and self.memory_policy.records(i)]
        if memory is None or not wanted:
            return "", {}
        # a consolidation this turn owes and has not written yet: the turn reads the memory as it leaves it
        owed = {npc.id: {"prepared": prepared} for npc, prepared, _ in self._consolidations if prepared is not None}
        budget = (self.recall_budget or RecallBudget()) if lanes else None
        try:
            queries = {npc.id: self._recall_query(text, lanes, npc.id, budget) for npc in wanted}
        except Exception as failure:              # memory is an aid: the turn goes on without it
            if notes is not None:
                notes.append(f"（記憶：本回合不帶記憶（{error_category(failure)}））")
            return "", {}
        if lanes:
            queries = self._asked_together(memory, queries, owed, budget)
        blocks, recalled = [], {}
        for npc in wanted:
            self._still_ours()
            try:
                # a tier without core impressions (VENDOR) never shows one, whatever a core.md of it holds
                core, parts = "", None
                if self.memory_policy.rule(npc.id).core:
                    if self.audience is not None and hasattr(memory, "core_parts"):
                        parts = memory.core_parts(npc.id, self.audience, **owed.get(npc.id, {}))     # put together below
                    if self.audience is None:
                        core = memory.core(npc.id)
                    elif parts is None and _takes(memory.core, "audience"):   # only what this player may read
                        core = memory.core(npc.id, audience=self.audience)
                found = memory.recall(npc.id, queries[npc.id], **owed.get(npc.id, {}))
                stand_ins = {}
                if parts is not None:
                    own, public, stand_ins = parts
                    core = core_for_request(own, public, stand_ins, {item.event.id for item in found}, CORE_PROMPT_CHARS)
                shown = core_in_prompt(core)              # what the request carries of the core, and no more
                in_core = cited(shown)
                if self.audience is not None:             # the ids say how much others told the NPC: none is sent
                    core = shown = core_in_prompt(renumbered(core))
                kept = [item for item in found if item.event.id not in in_core      # the request's core says it
                        and not in_core.intersection(stand_ins.get(item.event.id, ()))]
                elapsed = not self.memory_policy.rule(npc.id).zone_scoped and self.elapsed_minutes != self.world.minute
                block = _memory_block(self.world, npc, core, kept, elapsed) if shown or kept else ""
            except Exception as failure:          # that NPC's memory is left out this turn; the others are not
                if notes is not None:
                    notes.append(f"（記憶：{npc.name}本回合不帶記憶（{error_category(failure)}））")
                continue
            if notes is not None:
                notes.extend(getattr(found, "notes", []))
            if block:
                blocks.append(block)
                recalled[npc.id] = [(item.text, speaker_of(item.event)) for item in kept] \
                    + [(line, None) for line in shown.split("\n") if line.strip()]
        return "\n\n".join(blocks), recalled

    @staticmethod
    def _asked_together(memory, queries: dict[str, RecallQuery], owed: dict, budget: RecallBudget) -> dict[str, RecallQuery]:
        """The queries of one turn's recalls, the vectors all of them compare asked for at once (`theseed.memory.ahead`): the wait
        is one embedding call's, or two, and not two and more for each NPC on stage. As they were for a store that does not say what
        it would compare, and when there is nothing to. What fails here each recall says of itself, as it always did."""
        find, wanted = getattr(memory, "to_compare", None), []
        if find is None or not queries:
            return queries
        for npc_id, query in queries.items():
            with contextlib.suppress(Exception):  # (that NPC's recall meets the same, and leaves its memory out)
                wanted.append(find(npc_id, query, **owed.get(npc_id, {})))
        wanted = [one for one in wanted if one is not None]
        if not wanted:
            return queries
        query = next(iter(queries.values()))
        if budget.vectors is None:
            budget.vectors = TurnVectors()
        name = str(getattr(query.embedding.capabilities(), "model_id", ""))
        with contextlib.suppress(Exception):      # (kept, and said by each recall: they go on with their words alone)
            budget.vectors.ask_ahead(query.embedding, query.text, wanted, budget,
                                     lambda one, vectors: memory.keep_vectors(one, vectors, name))
        return {npc_id: replace(query, embedding=budget.vectors) for npc_id, query in queries.items()}

    def _remember(self, player_input: str, plan: dict | None, scene: dict, cast: set[str], flags: list[str],
                  recalled: dict, notes: list[str]) -> None:
        """Record what a committed turn's cast witnessed and was told (`turn_events`; `recalled` as `_recall`
        gave it). A failure to make the events: no memory of the turn, and a note; a failure of one NPC's memory: the rest of that NPC's events of the turn are
        not recorded, and a note naming it, the others recorded as usual. In a shared world each group of an NPC's memory
        is one of its own (what the world remembers, what is this player's): one that cannot be written costs the other
        nothing."""
        if not self.remembers():
            return
        try:                                      # the turn is committed: whatever fails here only costs the memory
            events = turn_events(self.world, turn=self.memory_turn_base + self.turn, minute=self.world.minute,
                                 cast=cast, minute_of=self._memory_minute,
                                 records=self.memory_policy.records, player_input=player_input, plan=plan, scene=scene,
                                 flags=flags, recalled=recalled, audience=self.audience)
        except Exception as failure:              # the turn is committed whatever the memory does
            notes.append(f"（記憶：本回合沒有寫入記憶（{error_category(failure)}））")
            return
        names = {n.id: n.name for n in self.world.npcs}
        failed: set[tuple[str, str | None]] = set()
        for event in events:
            group = event.npc_id, event.audience
            if group in failed:
                continue
            try:
                self.memory.record(event)
            except Exception as failure:          # that memory of the turn is lost; the others are not
                failed.add(group)
                notes.append(f"（記憶：{names.get(event.npc_id, event.npc_id)}本回合沒有寫入"
                             f"{'公開的' if event.audience == 'world' else ''}記憶（{error_category(failure)}））")

    def commit_memory(self, notes: list[str]) -> None:
        """Write the memory of the last committed turn when it was deferred (`defer_memory`): a shared world calls
        it once the turn is saved (the world save is the commit point). First the consolidations the turn computed when
        it started, each over the version it read (RFC-0003 §2.3), then the turn's own memories, which would change
        that version. Does nothing when there is nothing pending; what a turn that did not commit computed is never
        written (its session is dropped)."""
        owed, self._consolidations = self._consolidations, []
        for npc, prepared, arguments in owed:
            if prepared is None:
                self._consolidate(npc, notes, lambda: self.memory.consolidate(npc.id, **arguments))
            else:
                self._consolidate(npc, notes, lambda: self.memory.commit_consolidation(prepared))
        pending, self._pending_memory = self._pending_memory, None
        if pending is not None and self.memory is not None:
            self._remember(*pending, notes)

    @property
    def consolidated_day(self) -> int:
        """The last day (loop of the world's main cycle) whose end was handled: a day after it that has ended is
        consolidated at the start of the next `act()` or `advance()`. What a save keeps, so that a session resumed from
        it (`resume`) owes exactly what this one owed."""
        return self._day

    def save_opened(self) -> None:
        """A save is this session's commit point and has no world yet (a new save): a day is consolidated only once a
        world save that succeeded covers its end (`saved`)."""
        self._saved = True
        self._saved_minute = None

    def saved(self, minute: int) -> None:
        """A world save of this session succeeded (or a save was resumed) and holds the world at `minute`: a day
        whose end that minute covers may be consolidated."""
        self._saved = True
        self._saved_minute = minute

    def _covers(self, day: int) -> bool:
        """Whether the last world save that succeeded holds the world in `day` or a later one: a day whose end it
        covers may be consolidated. A session without a save consolidates as it always did; a save with nothing
        written yet covers no day."""
        if not self._saved:
            return True
        return (self._saved_minute is not None
                and self._saved_minute // self.world.cycle_minutes() >= day)

    def _end_of_day(self, notes: list[str]) -> None:
        """When the world's main cycle has completed a loop since the last look, consolidate every NPC that keeps memory
        (a store skips one with nothing new). Called at the start of `act` and `advance` only: what a turn or a wait
        recorded is consolidated after the world save that commits it, so a consolidation never folds a committed
        event into one of a turn whose world save may still fail; in a session with a save, a day is consolidated
        only once the last world save that succeeded covers its end, so a failed save leaves no change behind. The
        last look is `consolidated_day`: this session's own, or the one of the save it resumed.

        With `defer_memory` (a shared world) nothing is written here: each consolidation is computed for this turn to
        read (`_recall`) and written by `commit_memory` once the turn is saved, with the day; a turn that does not
        commit leaves both as they were, and the next one computes it again. A store that cannot compute one apart
        (`prepare_consolidation`) consolidates then. A session that may not play (`halted`) stops here, nothing done;
        and all of it is one change (`changing`, whoever calls this): the save is not closed or given to another in the middle."""
        if self.halted is not None:
            raise SessionHalted(self.halted)
        day = self.world.phase()[2]
        if not self.memory_pace.due(day, self._day):
            self._day = min(day, self._day)        # the day last looked at stays: the ones since are owed together
            return
        if self.remembers() and not self._covers(day):
            return                         # the day is owed again at the next look once a save covers its end
        for npc in sorted(self.world.npcs, key=lambda n: n.id):
            if not self.remembers() or not self.memory_policy.records(npc.id):
                continue
            arguments = {"now_minute": self._memory_minute(npc.id), "models": self.models}
            if self._takes_half_life():
                arguments["half_life"] = self.memory_pace.half_life(self.world.cycle_minutes())
            if not self.defer_memory:
                self._consolidate(npc, notes, lambda: self.memory.consolidate(npc.id, **arguments))
                continue
            prepare, prepared = getattr(self.memory, "prepare_consolidation", None), None
            if prepare is not None:
                try:
                    prepared = prepare(npc.id, **arguments)
                except Exception as failure:
                    self._not_consolidated(npc, notes, failure)
                    continue
            self._consolidations.append((npc, prepared, arguments))
        self._day = day                           # (one that was interrupted is still owed)

    def _consolidate(self, npc, notes: list[str], run) -> None:
        """One NPC's consolidation written by `run`: its report kept, a failure or a conflict said in `notes` (that
        memory stays as it was, its events for the next consolidation)."""
        try:
            report = run()
        except Exception as failure:
            self._not_consolidated(npc, notes, failure)
            return
        self.memory_reports.append(report)
        if getattr(report, "status", None) == "conflict":
            notes.append(f"（記憶：{npc.name}的記憶檔在整理時被改動，留待下一次整理）")
        failures = getattr(report, "failures", ())
        if failures:                              # how many groups and what went wrong, never whose they are
            notes.append(f"（記憶：{npc.name}有 {len(failures)} 組記憶這次沒有整理（{'、'.join(sorted(set(failures)))}），其他組照常）")

    def _not_consolidated(self, npc, notes: list[str], failure: Exception) -> None:
        self.memory_failed.append((npc.id, error_category(failure)))
        notes.append(f"（記憶：{npc.name}的記憶整理失敗（{error_category(failure)}））")

    def _takes_half_life(self) -> bool:
        """Whether the store's consolidate() takes `half_life` (the contract's minimum does not)."""
        return _takes(self.memory.consolidate, "half_life")

    def rewind_memory(self, turn: int, *, now_minute: int | None = None,
                      zone_minutes: dict[str, int] | None = None) -> list[str]:
        """Bring the session's memory back to the world save of `turn`. The world save is the commit point: whatever the
        store holds of a later turn (recorded before a world save that failed, or by a process that ended before its
        world save, or after an older save that was put back) is discarded, by the store's `discard_after` (with the
        world's day length as the half life its core impressions are rebuilt with). The notes for the player: how many
        memories went, or what could not be done (an NPC whose memory could not be brought back is left out of every
        turn until it can be: a memory failure never blocks a turn). A store without `discard_after` is left as it is.
        `now_minute` is that save's `elapsed_minutes` and `zone_minutes` the minute of each of its zones: the clocks the
        core impressions are rebuilt at (RFC-0002 §2.8), handed to a store that takes them."""
        memory = self.memory
        if self.shown_only and getattr(memory, "read_only", False):      # what is only shown is set, and nothing is written
            memory = LeasedMemory.of(_bare(memory), contextlib.nullcontext)
        discard = getattr(memory, "discard_after", None) if memory is not None else None
        if discard is None:
            return []
        extra = {"half_life": self.memory_pace.half_life(self.world.cycle_minutes())} if _takes(discard, "half_life") else {}
        if now_minute is not None and _takes(discard, "now_minute"):
            extra["now_minute"] = now_minute
        if zone_minutes and _takes(discard, "zone_minutes"):
            extra["zone_minutes"] = zone_minutes
        try:
            gone = discard(turn, **extra)
        except (ReturnNotKept, SessionHalted):    # nor would a later start know: nothing may be played on it
            raise
        except Exception as failure:              # those NPCs are refused until they can be brought back
            return [f"（記憶：比存檔新的記憶沒有全部丟棄（{error_category(failure)}），沒丟掉的 NPC 先不帶記憶）"]
        if isinstance(gone, int) and not isinstance(gone, bool) and gone > 0:
            return [f"（記憶：比存檔新的 {gone} 筆記憶已丟棄：存檔是第 {turn} 回合）"]
        return []

    def advance(self, minutes: int) -> list[str]:
        """Move the clock on outside a turn (a wait); first the notes of the end of a day that ended before it (a day this
        wait ends is consolidated at the start of the next turn or wait, after the world save of this one)."""
        notes: list[str] = []
        with self.changing():
            self._end_of_day(notes)
            self.world.advance(minutes)
            self.elapsed_minutes = min(MAX_NUMBER, self.elapsed_minutes + max(0, int(minutes)))
            notes += self._announcements()
        return notes

    def _announcements(self) -> list[str]:
        """What the events of a game of one published since this was asked last, as notes."""
        said, self.world.announced = self.world.announced, []
        return [f"（公告：{line}）" for line in said]

    def start_event(self, event_id: str) -> list[str]:
        """Begin an event of this zone now (`World.start_event`): the host's to say, no player's. The notes of what it announced."""
        with self.changing():
            self.world.start_event(event_id)
            return self._announcements()

    def stop_event(self) -> list[str]:
        """Stop the event that is on (`World.stop_event`): once is enough, whatever stage it is at. The notes of what it announced."""
        with self.changing():
            self.world.stop_event()
            return self._announcements()

    def set_weather(self, day: int, weather: str | None) -> None:
        """Give a day of this world, counted from 1 as a request counts them, a weather of the zone, or take it back with None
        (`World.set_weather`): the host's to say, no player's. The next write of the save has it."""
        with self.changing():
            self.world.set_weather(day - 1 if isinstance(day, int) and not isinstance(day, bool) else day, weather)

    def resume(self, snapshot: dict, turn: int, consolidated_day: int | None = None,
               shared_flags=None, *, memory_turn: int | None = None,
               elapsed_minutes: int | None = None, zone_minutes: dict[str, int] | None = None) -> list[str]:
        """Set the session to a saved state: the world restored from `snapshot` (ValueError when it does not fit, and
        nothing changes) and `turn` turns played. What the session held of the turns it played before (both histories,
        the planner's last text, the last plan and outcome, what was recalled) belongs to a timeline that is gone and is
        dropped. `consolidated_day` is the save's last day whose end was handled (`consolidated_day`): a day after it
        that has ended (the last line before the save ended it) is consolidated at the start of the next `act()` or
        `advance()`, as it would have been had the session that wrote the save gone on; without one (a save that holds
        none), or past the day the world is in (a pack whose days grew longer), the day the world is in counts as
        handled. And the memory is brought back to that save, what it holds of a later turn discarded
        (`rewind_memory`). `shared_flags` is the save's shared flag list (`<owner>/<flag>` names), carried across
        zones; without it this zone's own shared flags follow the snapshot and the others stay. `memory_turn` is the commit point of
        the memory when it is not `turn`: a save of several zones counts the turns it committed in all of them
        (`SaveGame`), so the memory is brought back to that count, never to this zone's own turn (which would discard
        what the other zones committed), and this session's turns are recorded after it (`memory_turn_base`).
        `elapsed_minutes` and `zone_minutes` (the minute of each zone's snapshot; inferred from the last save when held) are the
        save's clocks, which the memory is brought back at. The notes of the memory (none when nothing went).

        This sets what the session holds, and gives it no save: SaveGame.resume does both. SessionHalted when it may not change as
        it stands (`standing`)."""
        with self.alone:                          # nothing is written, and no turn ends, of a session that is half set
            return self._resume(snapshot, turn, consolidated_day, shared_flags, memory_turn, elapsed_minutes, zone_minutes)

    def _resume(self, snapshot: dict, turn: int, consolidated_day: int | None, shared_flags, memory_turn: int | None,
                elapsed_minutes: int | None, zone_minutes: dict[str, int] | None) -> list[str]:
        if isinstance(turn, bool) or not isinstance(turn, int) or turn < 0:
            raise ValueError("turn must be an integer that is not negative")
        lease = self.lease
        base = lease.back - lease.played if lease is not None and lease.turn is not None else None
        if memory_turn is None:
            memory_turn = turn + (base or 0)
        if isinstance(memory_turn, bool) or not isinstance(memory_turn, int) or memory_turn < turn:
            raise ValueError("memory_turn must be an integer that is not less than turn")
        if base is not None and memory_turn != base + turn:
            raise ValueError(NOT_BACK)
        if consolidated_day is not None and (isinstance(consolidated_day, bool) or not isinstance(consolidated_day, int)
                                             or consolidated_day < 0):
            raise ValueError("consolidated_day must be an integer that is not negative")
        if elapsed_minutes is not None and (isinstance(elapsed_minutes, bool) or not isinstance(elapsed_minutes, int)
                                            or not 0 <= elapsed_minutes <= MAX_NUMBER):
            raise ValueError(f"elapsed_minutes must be an integer from 0 to {MAX_NUMBER}")
        if lease is not None and lease.clocks:
            saved = lease.clocks["now_minute"]
            minutes = lease.clocks["zone_minutes"]
            zid = self.world.zone_identity()[1]
            local = minutes.get(zid, self._saved_minute)
            minute = snapshot.get("minute") if isinstance(snapshot, dict) else None
            if isinstance(minute, int) and not isinstance(minute, bool) and local is not None:
                if minute < local:
                    raise ValueError(NOT_BACK)
                if elapsed_minutes is None:
                    elapsed_minutes = min(MAX_NUMBER, saved + minute - local)
                if zone_minutes is None:
                    zone_minutes = {**minutes, **({zid: minute} if zid else {})}
            if elapsed_minutes is None or elapsed_minutes < saved:
                raise ValueError(NOT_BACK)
        if self.shown_only:                       # (it is only set, and writes nothing)
            return self._set(snapshot, turn, consolidated_day, shared_flags, memory_turn, elapsed_minutes, zone_minutes)
        with self.changing():                     # SessionHalted without a save it needs: SaveGame gives it one first
            return self._set(snapshot, turn, consolidated_day, shared_flags, memory_turn, elapsed_minutes, zone_minutes)

    def _set(self, snapshot: dict, turn: int, consolidated_day: int | None, shared_flags, memory_turn: int,
             elapsed_minutes: int | None, zone_minutes: dict[str, int] | None) -> list[str]:
        if self.lease is not None and self.lease.is_behind(turn, memory_turn):
            raise ValueError(NOT_BACK)
        self._timeline += 1                       # before anything of it is another: no turn that is under way takes any of it
        held = self.world.shared_flags
        if shared_flags is not None:
            self.world.shared_flags = {f for f in shared_flags if isinstance(f, str)}
        changed = True
        try:
            try:
                self.world.restore(snapshot)
            except ValueError:                    # checked before the world changes
                self.world.shared_flags = held
                changed = False
                raise
            if shared_flags is None:
                zid = self.world.zone_id
                self.world.shared_flags = {ref for ref in held if ref.partition("/")[0] != zid}
                self.world.shared_flags.update(f"{zid}/{f}" for f in self.world.flags if zid and self.world.shared_owner.get(f) == zid)
            self.turn, self.went_on = turn, False
            self.memory_turn_base = memory_turn - turn
            self.elapsed_minutes = self.world.minute if elapsed_minutes is None else elapsed_minutes
            self.history, self.planner_history, self.planner_recent = [], [], ""
            self._memory_in_history = False
            self.last_outcome = self.last_plan = None
            self.withheld = self.withheld_plans = frozenset()
            self.withheld_last = False
            self.met = None
            self._pending_memory = None
            self._consolidations = []
            day = self.world.phase()[2]
            self._day = day if consolidated_day is None else min(consolidated_day, day)
            zone_id = self.world.zone_identity()[1]
            here = {zone_id: self.world.minute} if zone_id else {}
            return self.rewind_memory(memory_turn, now_minute=self.elapsed_minutes, zone_minutes=zone_minutes or here)
        except BaseException:
            if changed and self.lease is not None:
                self.lease.stopped = "memory return interrupted: resume the save from disk before playing"
            raise

    def kept(self) -> dict:
        """All that a turn changes of what this session holds, for `go_back`: as plain values, which no later turn changes."""
        return {"snapshot": self.world.snapshot(), "shared_flags": set(self.world.shared_flags),
                "held": {name: copy.copy(getattr(self, name)) for name in _OF_A_TURN}}

    def go_back(self, kept: dict) -> None:
        """Be again as `kept` says the session was: what was played since is no part of it, its dialogue neither. (Its memory is brought
        back by itself: `rewind_memory`.)"""
        with self.alone:
            self._timeline += 1
            self.world.shared_flags = set(kept["shared_flags"])
            self.world.restore(kept["snapshot"])
            for name, value in kept["held"].items():
                setattr(self, name, copy.copy(value))
            self.writing, self.world.dealt = None, None

    def _violation(self, text: str, prev: str) -> tuple[str, str] | None:
        """(reason, what the retry asks for) of a prose problem, or None. What it asks for quotes nothing of the text
        (`act`: a request never holds a piece of what was refused)."""
        if self.world.zone.magic_system == "none" and magic_violations(text):
            return REASON_MAGIC, "上一段出現了魔法描寫，本世界沒有魔法。請用武器、技藝、道具或物理機關重寫。"
        if too_similar(text, prev):
            return REASON_REPEAT, "這段和上一回合幾乎相同。請根據玩家這次的行動寫出新的進展。"
        return None

    def _output_context(self, player_input: str) -> Context:
        """What this turn's reply is judged against (`quality`): the language the rules ask for, the world's own text (a
        world written in another script is no broken output) and what the player and the story already said in one."""
        def world_text() -> str:
            zone = self.world.zone
            everybody = [card for n in self.world.npcs for card in (n, *(p.card for p in n.periods))]
            cards = [text for n in everybody for text in (n.name, n.role, *n.knows, *n.does_not_know)]
            return "\n".join(str(t) for t in [zone.name, zone.readme_body, *cards, *(q.body for q in zone.quests)] if t)

        def known_text() -> str:
            said = [m["content"] for m in self.told_history() if m.get("role") == "user" and isinstance(m.get("content"), str)]
            return "\n".join([player_input, *(str(v) for v in (self.character or {}).values()), *said])
        return Context(OUTPUT_LANGUAGE, world_text, known_text)

    def _left_out(self, flags: list[str], shown: set[str], trade: str | None = None) -> str | None:
        """Plan mode: the validated stage decides whether a flag holds, but the scene the writer wrote must still show the
        NPCs that flag needs (`npc_present`), as it must on a run without a plan. A `present` that leaves one out
        contradicts the plan: it is prose, rewritten like the magic check's, and the turn is discarded when the attempts
        run out. The writer can already void a turn that way, so persona text gains no say over which flag holds. Whom a
        `trade` is made with is needed the same way."""
        names = {n.id: n.name for n in self.world.npcs}
        needed = {i for f in flags for i in self.world.rules.get(f, {}).get("npc_present", [])} - shown
        if trade is not None and (whom := self.world.trades[trade].npc) is not None and whom not in shown:
            return "上一段沒有把這回合成交的對象寫進場景。請讓他出現在場景中，並列入 present：" + dump_json([names[i] for i in sorted({*needed, whom})]) + "。"
        needed = sorted(needed)
        if not needed:
            return None
        return ("上一段沒有把本回合旗標需要在場的人物寫進場景。請讓他們出現在場景中，並列入 present："
                + dump_json([names.get(i, i) for i in needed]) + "。")

    def preview(self, player_input: str) -> dict:
        """The requests a turn on `player_input` would send, and nothing is sent, nor written: `planner` (its messages and schema, None
        without a planner) and `writer` (its messages and schema). The planner's answer is not known, so the writer's
        request ends with a placeholder plan; its schema lists every NPC who may appear (in play it is the validated cast).
        In a zone with personas the preview shows the persona block of every NPC that has one, where play attaches only
        those on stage, and `note` says so (None otherwise). Of a turn of a fight it is the one request of that turn, the writer's, and `note` says so, and whether it is asked at all; of a line
        in a fight that is no move, which asks no model, what the line would send were there no fight."""
        before, self._begun.preview = getattr(self._begun, "preview", False), True
        try:
            # A preview may run inside a writer call, or beside one on another thread.
            view = copy.copy(self)
            view.world = world = copy.copy(self.world)
            world.announced = []
            world.told_round = world.winning = world.beaten = world.drunk = None
            world.beaten_by, world.fell = 0, False
            with world.looking(looks_at_nothing(player_input)):
                return view._preview(player_input)
        finally:
            self._begun.preview = before

    def _preview(self, player_input: str) -> dict:
        world = self.world
        on = world.fighting() if world.foes else None
        begun, (did, drunk, _) = (fighting.begins(world, player_input) if world.foes else None, (None, None, "")) if on is None else (None, fighting.in_fight(world, player_input))
        if begun is not None or did is not None:
            with self._worked_out(world, begun, did, player_input, drunk) as at:
                return {"planner": None, "writer": {"messages": self.writer_messages(player_input, [], "", tuple(at.flags)), "schema": turn_schema(world, [])},
                        "note": "（預覽：這是戰鬥的一回合，結果由引擎算好，" + ("只問寫手一次。）" if self._wants_a_writer(at) else "文字也由引擎寫，不問模型。下面是要問的話會送出的請求。）")}
        cast = [n.name for n in speakable(world)]
        shown = cast + [n.name for n in world.npcs if n.id in world.personas and n.name not in cast]
        recalled = ""
        if self.plan and self.memory is not None:     # the first lane only: a dry run calls no model
            ids = [canonical_speaker(world, name).id for name in shown]
            recalled, _ = self._recall(ids, recall_text(player_input, None, shown), False, None)
        msgs = self.writer_messages(player_input, shown, recalled) if self.plan \
            else self.messages_for(player_input, quests=quests_told(world, None))
        planner = None
        if self.plan:
            planner = {"messages": self.planner_messages(player_input), "schema": plan_schema(world, self.remembers(), self._trade_ids(player_input))}
            placeholder = {"player_intent": "<planner output>", "beat": "<planner output>", "progress": "推進劇情",
                           "on_stage": [], "set_flags": []}
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n"
                        + dump_json(placeholder) + "\n（以上為預覽用的佔位規劃）" + closing(world, None)}
        note = ("（預覽：人格檔案區塊對所有有人格檔案的 NPC 都印出；實際遊玩時只附本回合登場的 NPC。）"
                if self.plan and shown != cast else None)
        return {"planner": planner, "writer": {"messages": msgs, "schema": turn_schema(world, cast, with_flags=not self.plan,
                                                                                       trades=self._trade_ids(player_input))},
                "note": note}

    @_bound
    def act(self, player_input: str, *, advance: bool = True) -> "TurnResult":
        """Play one turn on `player_input`. A turn the gatekeeper refuses is discarded and changes nothing; a committed
        one sets at most one flag, records the history and (with `advance`) moves the clock on."""
        self._line = player_input
        world = self.world
        if world.foes:
            on = world.fighting()
            begun, (did, drunk, why) = (fighting.begins(world, player_input), (None, None, "fight_move")) if on is None else (None, fighting.in_fight(world, player_input))
            if begun is not None or did is not None:
                return self._fight(player_input, advance, begun=begun, did=did, drunk=drunk)
            if on is not None or fighting.unclear(world, player_input):
                result = self._discard([f"（{fighting.NO_ROUND[why]}）"], why)
                return replace(result, choices=tuple(fighting.alternatives(world)))
        whole = fighting.unhurt(world, player_input)
        if whole is not None:
            return self._no_fight(player_input, "unhurt", *whole, advance)
        if self.aside:                            # (it was let past those who wait for being one of these)
            return self._discard([], REASON_NO_MOVE)
        if not is_configured(self.llm):
            raise RuntimeError("--base-url and --model are required to play; use --dry-run to inspect prompts")
        with self.world.looking(looks_at_nothing(player_input)):
            return self._act(player_input, advance)

    def _act(self, player_input: str, advance: bool) -> "TurnResult":
        notes: list[str] = []
        heard: dict = {}            # what each NPC recalled into the writer's request (`_recall`): this turn's alone
        self._doubted, self._stead, self._denied, self._told_done = None, None, None, None
        self._ring = self.world.ring()      # (what every request of the turn says: its commit may find a later clock)
        with self.changing():       # a day that ended in the last turn or wait, after its world save
            self._still_ours()
            self._end_of_day(notes)
        retries: list[str] = []     # why each attempt before the last was made again, the planner's and then the writer's
        plan, stage = None, None    # stage: the cast the planner was validated for; with a plan it alone decides who is present
        trades = self._trade_ids(player_input)
        if self.plan:
            with self.alone:
                asked = self.planner_messages(player_input)
            planned = self._plan(asked, notes, retries, trades)
            if isinstance(planned, _Refused):
                if planned.cause == "service" or not only_looks(player_input):
                    if planned.cause != "service":
                        self._still_ours()        # (a turn whose world was closed meanwhile was let go, whatever came of it)
                    return self._discard(notes, planned.reason, planned.cause, retries)
                return self._tell_look(player_input, notes, planned.reason, retries, advance)
            plan, stage = planned
            plan = self._told_plan(plan)
            cast_names = list(plan.get("on_stage") or [])
            recalled = ""
            if self.memory is not None:
                ids = [canonical_speaker(self.world, name).id for name in cast_names]
                recalled, heard = self._recall(ids, recall_text(player_input, plan, cast_names), True, notes)
            msgs = self.writer_messages(player_input, cast_names, recalled, tuple(plan.get("set_flags") or ()), _one(plan.get("trade")))
            told_plan = {key: value for key, value in plan.items() if key != "trade"}        # (what it does is told, not its id)
            dealt = settle_trade(self.world, _one(plan.get("trade")), plan.get("set_flags") or (), stage)[0]
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n" + dump_json(told_plan) + closing(self.world, dealt)}
        else:
            cast_names = [n.name for n in speakable(self.world)]
            # The flag proposer must not read persona text: in this mode the writer decides whether a
            # trigger was met, so it gets exactly the request it would get in a zone without personas.
            with self.alone:
                msgs = self.messages_for(player_input, quests=quests_told(self.world, None))
        schema = turn_schema(self.world, cast_names, with_flags=not self.plan, trades=trades)
        told = self.told_history()
        prev = message_body(told[-1]) if told else ""      # a repeat is judged body to body
        plan_flags = list(plan.get("set_flags") or []) if plan else None
        obj, text, cast, accepted_preview, failed, reason = None, "", set(), [], "refused", REASON_FORMAT
        short = False                         # whether the accepted attempt has fewer than MIN_CHOICES usable choices
        mended = 0                            # how many simplified characters of it were written the Traditional way
        left_out: list[str] = []              # what the gate took from its choices, for the notes
        spare = None                          # the last attempt that was good but for its lines or its choices, whole: what
        #                                       the turn goes on with when the attempts after it give nothing
        undone, asked_of = None, {}           # what did not happen in this turn (`_did_not_happen`), and which text was found to tell it
        most = self.attempts                  # (fewer once a text is written again for telling what did not happen: that is done once)
        for attempt in range(self.attempts):  # retries only for format, prose and transport problems
            if attempt == most:
                break
            raw, malformed, failed, fault = None, False, "refused", ""
            if attempt:
                retries.append(reason)
            reason = REASON_FORMAT          # why this attempt is no turn, until something else is found
            self._still_ours()
            try:
                optional = spare is not None and retries[-1:] == [REASON_TOLD_DONE]
                llm = spared(self.llm) if optional else self.llm      # (nobody waits for another where there is one)
                raw = normalize_names(self.world, unwrap(llm.chat_json(msgs, schema, "turn")), ("present", "dialogue"))
            except DuplicateKeyError:
                notes.append("（敘事輸出損壞：JSON 物件含重複的鍵）")
                break
            except WrappedTooDeep:          # what it holds cannot be judged: refused as it is, never retried
                notes.append("（敘事輸出損壞：JSON 物件包在太多層陣列裡，無法判讀）")
                break
            except _UnsafeReply:
                notes.append("（敘事輸出損壞：JSON 巢狀過深或含非有限數值，無法判讀）")
                break
            except (MalformedResponse, UnusableResponse) as e:  # judge the object that was found, then reject the response
                raw, malformed = normalize_names(self.world, e.candidate, ("present", "dialogue")), True
                fault = reply_fault(e, "wrapped")
            except DECODE_ERRORS as e:
                raw, fault = None, reply_fault(e)
            except NoRoom as e:
                if optional:
                    reason = retries.pop()      # no new attempt: the spare's reason is still the last one
                    break
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                failed, reason = "service", REASON_SERVICE
                continue
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                failed, reason = "service", REASON_SERVICE
                continue
            problem = REPLY_ASK.get(fault, "上一段輸出格式不正確，請照 schema 重新輸出。")
            if not isinstance(raw, dict):
                reason = f"{REASON_FORMAT}_{fault or 'json'}"
            else:
                # With a plan the validated stage is the cast; the writer's `present` can only narrow who speaks (a flag
                # that needs someone on stage still needs him in it: `_left_out`). Without a plan the writer's `present`
                # is the only cast there is.
                cast_now = stage if stage is not None else self._ids(proposed_names(raw, ("present",)))[0]
                flagged = self._flag_problem(raw, cast_now, plan_flags)
                dealing = [] if flagged or plan is not None else self._trade_problem(raw, trades, raw["set_flags"], cast_now)
                flagged += dealing
                flag_problems = flagged + self._writer_cast_problem(raw, stage)
                if flag_problems:
                    again_ = not flagged and attempt + 1 < most
                    notes.append(GATE_REFUSED + "（" + "、".join(flag_problems)
                                 + ("），要求重寫" if again_ else "），本回合作廢" if spare is None else "）"))
                    reason = REASON_CAST if not flagged else REASON_FORMAT \
                        if flagged[0] in (FLAGS_MISSING, FLAGS_MALFORMED) else REASON_TRADE if dealing else REASON_FLAG
                    if not again_:              # a flag is never retried: a rejected outcome gets no second attempt this turn
                        break
                    msgs = msgs + [{"role": "user", "content": SEC_NOTE + CAST_ASK + (DEPARTED_ASK if self.departed(self._line) else "")}]
                    continue
                if not malformed and valid_turn(raw, shape_schema(schema), min_choices=0):
                    cand, shown, sound = self._scene(raw)
                    cast = shown if stage is None else stage
                    # an offered action is judged on its own and one the gate refuses is left out, never the turn's
                    # undoing; the gate below judges the body alone (the narration, the lines), never with the heading
                    # and the choices, and voids or retries the turn for what it says. One that is no action at all (a
                    # blank, a placeholder: `quality`) is left out too, and only when fewer than MIN_CHOICES are
                    # left of what the writer offered is the turn written again for it: never for one refused by magic
                    # or for a person not met yet. At the last attempt a good body is worth more than its
                    # choices: the turn is committed with the ones it has
                    no_magic = self.world.zone.magic_system == "none"
                    context = self._output_context(player_input)
                    body = render_body(cand)        # the narration and the lines: what this turn shows, choices aside
                    if self.check_flags and donecheck.says_so(body):
                        cand = donecheck.without_the_word(cand)
                        body = render_body(cand)
                    written = clean_choices(cand.get("choices") or [])
                    shown_choices = usable_choices(written, body, context)
                    broken = len(cand.get("choices") or []) - len(shown_choices)
                    bad = body_problem(cand["narration"], body, context)
                    cand = {**cand, "choices": shown_choices}
                    mended = 0
                    if bad is None:             # (a passage in the other writing was found: what is left are strays)
                        cand, mended = self._put_right(cand, context, msgs)
                        body, shown_choices = render_body(cand), cand["choices"]
                    offered = offered_choices(shown_choices, magic=no_magic)
                    magical = len(shown_choices) - len(offered)
                    known = offered
                    if offered and (entities := world_entity_names(self.world)):
                        seen = "\n".join([body, player_input, self.world.zone.name or "",
                                           opening_text(self.world.zone.readme_body or "", OPENING_CHARS)]
                                          + [scene_text(m) for m in told if isinstance(m.get("content"), str)])
                        missing = _unseen_in_choices(offered, entities, seen)
                        known = [c for c, names in zip(offered, missing) if not names]
                    unseen = len(offered) - len(known)
                    offered = known
                    cand = {**cand, "choices": offered}
                    text = render_turn(cand)
                    found = (REASON_BAD_OUTPUT + bad[0], bad[1]) if bad else self._violation(body, prev)
                    reason, problem = found if found else (reason, None)
                    if problem is None:
                        proposals = plan_flags if plan_flags is not None else list(cand.get("set_flags") or [])
                        accepted_preview, refused = self.world.check_flags(proposals, cast=cast)
                        if refused:
                            return self._discard(notes + [GATE_REFUSED + "（" + "、".join(self._refused(refused)) + "）"],
                                                 REASON_COMMIT, retries=retries)
                        problem = self._left_out(accepted_preview, shown, _one(plan.get("trade"))) if stage is not None else None
                        reason = REASON_LEFT_OUT if problem else reason
                    short = len(shown_choices) < MIN_CHOICES
                    left_out = [f"（守門拿掉了 {n} 個{what}的選項）" for n, what in (
                        (broken + unseen, "不能用"), (magical, "含魔法描寫")) if n]
                    if problem is None and (not sound or short) and attempt + 1 < most:
                        spare = cand, text, cast, accepted_preview, short, left_out, mended
                        listed = len(raw["choices"]) >= MIN_CHOICES      # else the reply itself breaks the schema
                        reason, problem = (REASON_BAD_OUTPUT + "lines", LINES_ASK) if not sound else \
                            (REASON_BAD_OUTPUT + "choices", CHOICES_ASK if listed else SCHEMA_ASK)
                    if problem is None and (undone := self._did_not_happen(player_input, plan, cand["narration"])) is not None:
                        asked_of[body] = self._tells_it_done(undone, body)
                        if asked_of[body] and attempt + 1 < most:
                            most = attempt + 2
                            spare = cand, text, cast, accepted_preview, short, left_out, mended
                            reason, problem = REASON_TOLD_DONE, donecheck.ASKS[undone.kind].format(what=undone.what)
                    if problem is None:                                  # (at the last attempt: the lines as mended)
                        obj = cand
                        break
                else:
                    problem = REPLY_ASK.get(fault, SCHEMA_ASK)
                    reason = f"{REASON_FORMAT}_{fault or shape_fault(raw, shape_schema(schema))}"
            notes.append("（引擎退回：" + problem.split("。")[0][:60] + "）")
            if attempt + 1 < most:
                # nothing of what was refused goes back to the model, not even in the word of correction
                msgs = msgs + [{"role": "user", "content": SEC_NOTE + problem}]
        rewrite_failed = obj is None and spare is not None
        if rewrite_failed:          # written again only for its lines or choices, and nothing better came: as it was
            obj, text, cast, accepted_preview, short, left_out, mended = spare
            retries.append(reason)
            notes.append("（重寫沒有得到可用的敘事，採用前一份）")
        if obj is None:             # the attempts ran out: on a model that could not be reached, or on a bad answer
            if failed != "service" and only_looks(player_input):
                return self._tell_look(player_input, notes, reason, retries, advance)
            if failed != "service":
                self._still_ours()
            return self._discard(notes, reason, failed, retries)
        notes += left_out
        body = render_body(obj)
        if (undone := self._did_not_happen(player_input, plan, obj["narration"])) is not None and \
                (asked_of[body] if body in asked_of else self._tells_it_done(undone, body)) is not False:
            self._told_done = undone.kind
            notes.append("（敘事可能把沒有做到的事寫成做到了）")
            if undone.kind in donecheck.SAID and not (undone.kind == donecheck.FLAG and self._denied in flags_withheld(self.world)):
                obj = {**obj, "narration": f"{obj['narration']}\n\n{donecheck.SAID[undone.kind].format(what=undone.what)}"}
                text = render_turn(obj)
        with self.changing():       # the save is still this session's, and stays so until the turn is whole
            self._still_ours()
            return self._commit(player_input, plan, obj, text, cast, accepted_preview, notes, retries, advance, recalled=heard,
                                short=short, rewrite_failed=rewrite_failed, mended_chars=mended)

    def _fight(self, player_input: str, advance: bool, *, begun: tuple | None = None, did: str | None = None, drunk=None) -> "TurnResult":
        """A turn of a fight: the one it begins in (`begun`: `fighting.begins`), or a round of it, in which the player does `did` (and drinks `drunk`: `fighting.in_fight`). What happens is
        worked out first (`theseed.world.combat`), of the fight as it is kept and of nothing else. The engine tells most rounds itself, at once; a
        writer is asked once, and no planner, for the first turn, the last and where the fight takes a turn (`_wants_a_writer`). When its text says otherwise
        than what happened, or it does not answer, the engine tells that one too: such a turn is never void for a model, and nobody waits for a second try. The engine's own lines, with the numbers, stand under the text either way. A won fight
        sets the flag its foe is fought for, where that may be set now."""
        world, notes, retries = self.world, [], []
        self._ring, self._doubted, self._stead, self._denied, self._told_done = world.ring(), None, None, None, None
        with self.changing():
            self._still_ours()
            if self.turn != self._begun.turn.started_at:
                raise SessionHalted(SET_ANEW)
            if not self.aside:
                self._end_of_day(notes)
            self._begun.turn.round_world = world = copy.copy(world)
        with self._worked_out(world, begun, did, player_input, drunk) as at:
            written, asked = None, 0
            if self._wants_a_writer(at) and is_configured(self.llm) and (self.may_ask is None or self.may_ask()):
                written, asked = self._fight_text(player_input, at, notes, retries)
            fight = at.told_after(written=written is not None)
            lately = at.used if written is None and at.done is not None else at.fight["told"]["used"]
            plan = {"player_intent": f"戰鬥：{at.intent}", "beat": at.lines.replace("\n", " "), "progress": "日常互動", "on_stage": [], "set_flags": at.flags}
            obj = {"narration": f"{written or at.told}\n\n{at.lines}", "present": [], "dialogue": [],
                   "choices": fighting.choices(world, fight) if at.end is None else []}
            text = render_body(obj) + ("\n\n" + CHOICES_HEAD + "／".join(obj["choices"]) if obj["choices"] else "")
            with self._settling_round(world):
                if written is None:
                    self._ring = None             # (it tells of no bell: the next turn does)
                result = self._commit(player_input, plan, obj, text, set(), at.flags, notes, retries, advance, fight=(fight, {
                    "mark": at.mark, "foe": at.foe.id, "round": at.done.number if at.done is not None else 0, "end": at.end,
                    "told_by": "engine" if written is None else "model", "asked": asked,
                    "now": None if fight is None else fighting.shown(fight, at.foe, world.hero, obj["choices"])}))
                if result.committed:
                    self.told_lately = list(lately)
                return result

    def _wants_a_writer(self, at: "_Bout") -> bool:
        """Whether a turn of a fight is one a writer tells (`fight_written`)."""
        return self.fight_written != "none" and (at.done is None or at.end is not None or self.fight_written == "turns" and bool(at.beats))

    def _no_fight(self, player_input: str, end: str, told: str, offers: list[str], advance: bool) -> "TurnResult":
        """A drink outside a fight: nobody is hurt, so no bottle is spent and no model is asked."""
        self._ring, self._doubted, self._stead, self._denied, self._told_done = None, None, None, None, None
        obj = {"narration": told, "present": [], "dialogue": [], "choices": offers}
        notes: list[str] = []
        with self.changing():
            self._still_ours()
            if not self.aside:
                self._end_of_day(notes)
            return self._commit(player_input, None, obj, render_turn(obj), set(), [], notes, [], advance, fight=(None, {
                "mark": None, "foe": None, "round": 0, "end": end, "told_by": "engine", "asked": 0}))

    @contextlib.contextmanager
    def _settling_round(self, played: World):
        with self.changing():
            self._still_ours()
            self._begun.turn.round_world = None
            world = self.world
            # Each committed round replaces the fight, even when it leaves the same foe standing.
            if self.turn != self._begun.turn.started_at or world.fight is not played.fight:
                raise SessionHalted(SET_ANEW)
            world.winning, world.beaten, world.beaten_by = played.winning, played.beaten, played.beaten_by
            world.drunk, world.fell = played.drunk, played.fell
            try:
                yield
            finally:
                world.winning = world.beaten = world.drunk = None
                world.beaten_by, world.fell = 0, False

    @contextlib.contextmanager
    def _worked_out(self, world: World, begun: tuple | None, did: str | None, line: str, drunk=None):
        """What a turn of a fight comes to (`_Bout`), and while the block lasts the world tells it to whoever asks for a request (`World.told_round`), and
        lets the flag of a won fight be set (`World.winning`), what the foe leaves be had (`World.beaten`) and what is drunk be gone (`World.drunk`; `World.fell`: they go down). Nothing is changed by it: the turn's commit does that."""
        hero = fighting.fighter(world, line)
        if begun is not None:
            foe, at, look = begun
            fight, done = combat.begin(foe, hero, world.zone_id or "", self.fight_seed()), None
            fight = fighting.begun(fight, self.told_lately)
            board, lines, told = fighting.begin_board(foe, hero, at, look), fighting.begin_lines(fight, foe, hero), fighting.begin_told(foe, look)
            beats, used = [], []
        else:
            fight, foe = world.fighting()
            done = combat.play(fight, foe, hero, did, drunk)
            objects = fighting.objects(world)
            (told, used), beats = fighting.round_said(fight, done, foe, hero, line, objects), fighting.turning(fight, done, foe, hero)
            after = fighting.told_after(done, foe, beats=beats, used=used, written=False)        # (what is seen coming is the same whoever tells it)
            board = fighting.round_board(fight, done, after, foe, hero, world.zone.wakes, fighting.last_told(self.told_history()))
            lines = fighting.round_lines(done, after, foe, hero, world.zone.wakes, line, objects)
        end = done.end if done is not None else None
        try:
            world.told_round, world.winning, world.beaten = board, foe.wins if end == combat.WON else None, foe.id if end == combat.WON else None
            world.beaten_by, world.drunk, world.fell = fight["seed"], None if drunk is None else drunk.id, end == combat.FELL
            flags = world.check_flags([world.winning], cast=set())[0] if world.winning is not None else []
            brought = told_of_trade(settle_trade(world, None, flags, set())[0], world.zone)
            if brought is not None:
                world.told_round = {**board[0], **({"玩家得到": f"{brought['got']}（已經在他的背包裡）"} if brought["got"] else {}),
                                    **({"背包滿了沒有拿": f"{brought['left']}（留在原處，不要寫他拿走）"} if "left" in brought else {})}, board[1]
            yield _Bout(foe, fight, done, end, flags, lines, told, used, beats, combat.mark(fight), "開打" if done is None else fighting.NAMES[did],
                        fighting.tell(seen, foe) if (seen := fight if done is None else after) is not None else None)
        finally:
            world.told_round = world.winning = world.beaten = world.drunk = None
            world.fell = False

    def _fight_text(self, player_input: str, at: "_Bout", notes: list[str], retries: list[str]) -> tuple[str | None, int]:
        """(what a writer made of a round (None: of a fight that begins), or None when it cannot be shown; how many answers came of it). It is asked as in
        every other turn, for the rules it was given name every field; its narration alone is read, and whatever else a reply holds is nobody's proposal."""
        with self.alone:
            msgs = self.writer_messages(player_input, [], "", tuple(at.flags))
        context, told = self._output_context(player_input), self.told_history()
        self._still_ours()
        try:
            raw = unwrap(self.llm.chat_json(msgs, turn_schema(self.world, []), "turn"))
            text = raw.get("narration") if isinstance(raw, dict) else None
            found = None if isinstance(text, str) else (f"{REASON_FORMAT}_json", "")
        except TRANSPORT_ERRORS as e:             # nobody waits for a service that is not there: the fight goes on
            notes.append(f"（模型服務錯誤：{error_category(e)}）")
            retries.append(REASON_SERVICE)
            return None, 0
        except DECODE_ERRORS as e:                # (every reply that cannot be read is one of them)
            text, found = None, (f"{REASON_FORMAT}_{reply_fault(e)}", "")
        if found is None:
            text = fighting.told_part(text)
            bad, wrong = body_problem(text, text, context), fighting.contradiction(text, at.done, at.coming, at.foe)
            found = (REASON_BAD_OUTPUT + bad[0], bad[1]) if bad else (REASON_FIGHT, wrong) if wrong else \
                self._violation(text, message_body(told[-1]) if told else "")
        if found is None:
            return text, 1
        retries.append(found[0])
        notes.append("（戰鬥：模型寫的不能用，由引擎來寫）")
        return None, 1

    def _tell_look(self, player_input: str, notes: list[str], reason: str, retries: list[str], advance: bool) -> "TurnResult":
        """The turn of a player who only looked, when nothing a model made of it could be used (`looking.look_scene`):
        nobody is on stage and no flag is set, whatever the refused plan or reply said, and nothing of either goes into it."""
        told = self.told_history()
        replies = [message_body(m) for m in told if m["role"] == "assistant"]
        obj = look_scene(self.world, first=not told and not self.world.last_reply, before=replies[-2:])
        bells = self.world.bells() if self._ring is not None else []
        if len(bells) == 1 and not self.world.silenced(bells[0], self._ring):
            # (which of several is heard where the player is the engine does not know: the next turn tells it)
            obj["narration"] += bells[0].say if bells[0].say[-1] in "。！？…」" else bells[0].say + "。"
        else:
            self._ring = None
        notes[:] = [note.replace("，本回合作廢", "") for note in notes]
        notes.append("（玩家只是看看四周：模型寫的都不能用，由引擎來寫）")
        with self.changing():       # (as in `act`: the save is still this session's, and stays so until the turn is whole)
            self._still_ours()
            return self._commit(player_input, None, obj, render_turn(obj), set(), [], notes, [*retries, reason], advance,
                                told_by_engine=True)

    def _commit(self, player_input: str, plan: dict | None, obj: dict, text: str, cast: set[str], accepted_preview: list[str],
                notes: list[str], retries: list[str], advance: bool, *, recalled: dict | None = None, short: bool = False, rewrite_failed: bool = False,
                told_by_engine: bool = False, mended_chars: int = 0, fight: tuple[dict | None, dict] | None = None) -> "TurnResult":
        """The end of a turn, of all that `act` accepted of one attempt: the last check, the turn's flag, its record, its memory and the
        clock, all of them or none."""
        if cast and not cast.issubset(n.id for n in speakable(self.world)):
            return self._discard(notes + ["（最終檢查拒絕：登場條件已不成立）"], REASON_COMMIT, retries=retries)
        final_ok, final_rej = self.world.check_flags(accepted_preview, cast=cast)  # revalidate before committing
        if final_rej:
            return self._discard(notes + ["（最終檢查拒絕：" + ", ".join(self._refused(final_rej)) + "）"], REASON_COMMIT, retries=retries)
        trade = _one((plan or obj).get("trade"))
        dealt, why = settle_trade(self.world, trade, final_ok, cast)
        if why is not None:
            return self._discard(notes + [f"（最終檢查拒絕：{why}）"], REASON_COMMIT, retries=retries)
        trade_told = told_of_trade(dealt, self.world.zone)
        body, passages = body_passages(obj)
        planned = (plan is not None or told_by_engine and self.plan) and bool(self.world.personas or self.remembers() or self.planner_history)
        # (a line that strikes is no dealing: what a fight is told in, 「換」「給」, is said of blows)
        no_trade = fight is None and dealt is None and is_about_dealing(self.world, player_input, obj["narration"])
        given = made_up(self.world.zone, self.world.bag) if self.world.zone.items is not None else ""
        self.writing = Writing(text, passages, len(body), tuple(obj.get("choices") or ()), told_by_engine, 2 * planned,
                               unconfirmed=self._unconfirmed(), fight=None if fight is None else fight[1], trade=trade_told, no_trade=no_trade, made_up=given)
        # (the turns of a fight that cost no model are as many as a player likes: they push nobody's turn out of the world's log)
        self.world.unlogged = fight is not None and fight[1]["told_by"] == "engine"
        accepted, rejected = self.world.commit_flags(final_ok, cast=cast, **({} if trade is None else {"trade": trade}))
        if rejected:  # the commit itself is the final decision
            self.world.flags -= set(accepted)
            return self._discard(notes + ["（提交時被拒絕：" + ", ".join(self._refused(rejected)) + "）"], REASON_COMMIT, retries=retries)
        trade_told = self.writing.trade           # (the commit has the last word: `_SharedZoneWorld.commit_flags`)
        confirmed = notes if self._after_save is None else self._after_save
        if accepted:
            confirmed.append("✅ 旗標成立：" + ", ".join(accepted))
        if trade_told is not None and (trade_told["gave"] or trade_told["got"]):
            confirmed.append("✅ 成交：" + "，".join(f"{what} {trade_told[key]}" for what, key in (("交出", "gave"), ("拿到", "got")) if trade_told[key]))
        if trade_told is not None and "left" in trade_told:
            confirmed.append("（" + NO_ROOM_SAID.format(what=trade_told["left"]) + "）")
        if no_trade:
            confirmed.append(f"（{NOTHING_DEALT}）")
        if given:
            confirmed.append("（" + MADE_UP_SAID.format(what=given) + "）")
        if self._ring is not None:
            self.world.heard = self._ring
        if fight is not None:       # (the fight as it is now, and what is said of it: `TurnResult.fight`)
            self.world.fight = fight[0]
        after, unwritten = self.world.finishes, told_by_engine or fight is not None and fight[1]["told_by"] == "engine"
        if after is not None or not unwritten:                   # (what was to be told is, but by a turn no model wrote)
            self.world.finished = after
        self.went_on = self.went_on or not unwritten
        self.last_plan = plan
        if not told_by_engine or not self.world.last_reply:      # a look later on says nothing of where the player is: that is as it was
            self.world.last_reply = text[-LAST_REPLY_CHARS:]
        # where the body ends is kept with the text: the next turn's repeat is judged by it, never by cutting the text
        there = self._there(obj)
        between = self.writing.passing
        # of the rounds the engine told, the last alone stays, until the next turn is there: a host reads a turn back from here that it lost the end of.
        # So they push nothing out that was said before the fight, and once it is over none is left
        self.history = without_rounds(self.history)
        self.history += [{"role": "user", "content": player_input},
                         {"role": "assistant", "content": text, BODY_CHARS: len(body), **({THERE: there} if there else {}), **({ROUND: True} if between else {})}]
        self.planner_history = without_rounds(self.planner_history)
        if planned:
            self._memory_in_history |= self.remembers()
            self._record_planner(player_input, plan, accepted, cast)
            if between:
                self.planner_history[-1][ROUND] = True
        self.turn += 1
        if self.memory is not None:
            # (of a turn that tells as done what was not: that the player was there and what they wrote, and nothing of what was made of it)
            of = (player_input, plan, obj) if self._told_done is None else (player_input, None, {**obj, "narration": "", "dialogue": []})
            if self.defer_memory:       # a shared world: recorded by `commit_memory` once the world save succeeded
                self._pending_memory = (*of, cast, accepted, recalled or {})
            else:
                self._remember(*of, cast, accepted, recalled or {}, notes)
        if advance:                 # a day this ends is consolidated at the start of the next turn or wait
            self.world.advance(self.minutes_per_turn)
            self.elapsed_minutes = min(MAX_NUMBER, self.elapsed_minutes + max(0, int(self.minutes_per_turn)))
        notes += self._announcements()
        return TurnResult("committed", text, tuple(accepted), tuple(notes), self.world.snapshot(),
                          choices=self.writing.choices,
                          planner_added=self.writing.planner_added, short_choices=short,
                          retries=tuple(retries), passages=passages, body_chars=len(body),
                          speakers=tuple(dict.fromkeys(canonical_speaker(self.world, d["speaker"]).id
                                                       for d in obj.get("dialogue") or ())),
                          rewrite_failed=rewrite_failed, told_by_engine=told_by_engine, mended_chars=mended_chars,
                          unconfirmed=self.writing.unconfirmed, flag_doubt=self._doubted[1] if self._doubted else None, told_done=self._told_done, fight=None if fight is None else fight[1],
                          trade=trade_told, no_trade=no_trade, made_up=given)

    def _unconfirmed(self) -> bool:
        """`TurnResult.unconfirmed`, of the turn that is played."""
        return self._doubted is not None and self._doubted[1] == REASON_PLAN_UNCHECKED and self._doubted[0] not in flags_withheld(self.world)


def _one(named) -> str | None:
    """The one id a checked list holds, or None."""
    return named[0] if named else None


def _without_names(text: str, people, exact=()) -> str:
    """A text in which somebody stands for each of `people` (what each is called). Not for a name of one character, which is in
    many a word; a name in Latin letters is a word of its own."""
    keys = (legacy_name_key(name) for called in people for name in called)
    names = {key for key in keys if len(_distinct_key(key)) > 1}
    if exact:
        text = _mask_names(text, {_distinct_key(n) for n in names.intersection(exact)}, lambda s: _distinct_key(legacy_name_key(s)))
    return _mask_names(text, {fold_name(n) for n in names.difference(exact)}, fold_name)


def _mask_names(text, names, fold):
    names.discard("")
    if not names:
        return text
    folded = fold(text)
    hits = []
    for name in names:
        start = folded.find(name)
        while start >= 0:
            end = start + len(name)
            if name_in(name, folded[max(0, start - 1):end + 1]):
                hits.append((start, end))
            start = folded.find(name, start + 1)
    if not hits:
        return text
    # Source spans of folded letters. NFKC may compose several letters or expand one.
    source = [i for i, ch in enumerate(text) for _ in unicodedata.normalize("NFKD", ch)]
    # The final NFC pass can join letters separated by a now invisible character.
    units, offset, space = [], 0, None
    for ch in unicodedata.normalize("NFKC", text):
        after = offset + len(unicodedata.normalize("NFKD", ch))
        span = source[offset], source[after - 1] + 1
        offset = after
        if ch.isspace():
            space = span
        elif part := fold(ch):
            if units and space is not None:
                units.append(space)
            units.extend([span] * len(unicodedata.normalize("NFD", part)))
            space = None
    spans, offset = [], 0
    for ch in folded:
        after = offset + len(unicodedata.normalize("NFD", ch))
        spans.append((units[offset][0], units[after - 1][1]))
        offset = after
    kept, at = [], 0
    for start, end in sorted(hits):
        if spans[start][0] >= at:
            kept.extend((text[at:spans[start][0]], "那個人"))
        at = max(at, spans[end - 1][1])
    return "".join([*kept, text[at:]])


def _turns(history: list[dict]) -> list[tuple[str, str]]:
    """The turns of a history, each (the player's line, the body of the reply)."""
    return [(a["content"], message_body(b)) for a, b in zip(history, history[1:]) if a["role"] == "user" and b["role"] == "assistant"]


def _as_sent(message: dict) -> dict:
    """A history message as a model reads it: its text alone, with no line that passes for the engine's."""
    text = message["content"]
    return {"role": message["role"], "content": player_words(text) if message["role"] == "user" else history_words(text, "敘事者寫：")}


def _takes(method, name: str) -> bool:
    """Whether `method` takes the keyword argument `name` (a store's own method may not)."""
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
