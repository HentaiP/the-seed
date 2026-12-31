"""One remembered event, and what recall and consolidation hand back.

An event is a line of `events.jsonl`, written by the engine only (a model never writes memory):

    {"id": "e-000123", "npc_id": "npc-mw-ferry-girl", "world_minute": 4210, "turn": 37,
     "origin": "witnessed", "kind": "scene", "text": "...", "actors": ["player", "npc-mw-ferry-girl"],
     "flags": ["mw_shallows_relit"], "importance": 6, "supersedes": null, "recalled": false}

`text` is one line (no character any reader takes for a line break, LINE_BREAKS): an event, made by the engine or read
from a ledger, can never start a line of its own where it is written. `origin` is a closed set: `witnessed` (what the engine itself confirmed while the NPC was in the validated cast: the
flags it established, with their author's trigger text, who was on stage, where; never a model's words), `narrated`
(prose a model wrote about the scene: the planner's beat, the narration, the NPC's own lines; recallable as what was
narrated, labelled so, weighing at most NARRATED_MAX_IMPORTANCE and never a fact the NPC holds), `told` (someone said
it: kept as "X 說：…", never a fact the NPC holds), `inferred` (a conclusion of consolidation; it must cite the events
it rests on in `evidence`) and `authored` (written by the pack's author). `importance` is 1-10, given by engine rules.
`recalled` marks text that came back from a recall (an echo): it is kept for the record and never recalled or
consolidated into anything again.

`audience` (RFC-0003, optional) says who may recall the event in a shared world: `world` (a world memory: what the
engine confirmed happened in public, every player's turns may read it) or `player:<id>` (a personal memory: a dialogue
with that player, their personal flags: only that player's turns may read it). An event written without an audience (a
single-player save) is the memory of its save's player alone: a recall for an audience (`RecallQuery.audience`) never
reads it, and importing a single-player save gives each such event `player:<the imported player>`.
"""

from __future__ import annotations

import json
import re
from dataclasses import dataclass, field

from theseed.core.ids import NAME, NAME_RE
from theseed.core.numeric import MAX_NUMBER           # the largest minute or turn it holds: a ledger line past it is no event
from theseed.core.text import has_unpaired_surrogate, has_visible_text

ORIGINS = ("witnessed", "narrated", "told", "inferred", "authored")
#: the kinds of an event that hold what somebody said: the first of its `actors` is who did, an NPC's id or `player`
SPOKEN = frozenset(("said", "utterance"))
ORIGIN_LABELS = {"witnessed": "親眼所見", "narrated": "敘事", "told": "有人說過", "inferred": "推論", "authored": "作者設定"}
#: Who may recall an event (RFC-0003): `world` (every player) or `player:<player id>` (that player alone).
AUDIENCE_RE = re.compile(r"\A(?:world|player:" + NAME + r")\Z")


def audience_visible(event_audience: str | None, audience: str) -> bool:
    """Whether an event of `event_audience` may be recalled by a turn of `audience` (itself `world` or `player:<id>`):
    a world memory is every player's, a personal memory is its own player's; an event without an audience (a
    single-player save's) is recalled only without an audience (a single-player session)."""
    return event_audience == "world" or event_audience == audience


NARRATED_MAX_IMPORTANCE = 4     # model prose weighs little, whatever flags the turn established
#: An event id as `event_id` writes it, and no other spelling of its number: `e-`, then ASCII digits, a number from 1 to
#: 999,999,999, zero-padded to six digits below a million and never padded above (e-000001, e-1000000), so one number
#: has one id wherever it is written (an event, its evidence, what it supersedes, a line of the core impressions).
EVENT_ID = r"e-(?:(?!0{6}(?![0-9]))[0-9]{6}|[1-9][0-9]{6,8})(?![0-9])"
EVENT_ID_RE = re.compile(r"\A" + EVENT_ID + r"\Z")
KIND_RE = re.compile(r"\A[a-z][a-z_]{0,31}\Z")
ACTOR_RE = re.compile(r"\A[A-Za-z][A-Za-z0-9_\-]{0,63}\Z")
MAX_TEXT_CHARS = 500
#: What any reader may take for the end of a line (str.splitlines does): LF, CR, VT, FF, FS, GS, RS, NEL, LS and PS. An
#: event's text holds none of them, so it can never start a line of its own wherever it is written.
LINE_BREAKS = frozenset("\n\r\x0b\x0c\x1c\x1d\x1e\x85\u2028\u2029")
WORLD_AUDIENCE = "world"         # RFC-0003 §2.3: what every player's turns may read
MAX_ACTORS = 16
MAX_FLAGS = 8
MAX_EVIDENCE = 32
EVENT_KEYS = ("id", "npc_id", "world_minute", "turn", "origin", "kind", "text", "actors", "flags", "importance",
              "supersedes", "recalled")


class MemoryRuleError(ValueError):
    """An event, a query or a stored line that breaks a rule of the memory format; the message names the rule."""


MAX_EMBEDDING_CALLS = 16       # what one turn's recalls may ask of the Embedding, every NPC of the turn together


class RecallBudgetSpent(RuntimeError):
    """A budget of the second recall lane would be passed (`what` says which, as a note may say it): the recall goes on
    with the keyword lane alone."""

    def __init__(self, what: str):
        super().__init__(what)
        self.what = what


class RecallBudget:
    """What one turn's recalls may spend on the second lane: at most `embedding_calls` calls of the Embedding, every NPC
    of the turn together (MAX_EMBEDDING_CALLS unless given). A store asks it before every call (`spend`); the session
    gives every turn one of its own, in its RecallQuery."""

    def __init__(self, embedding_calls: int = MAX_EMBEDDING_CALLS):
        self.left = _int(embedding_calls, "embedding_calls", 0)
        #: the vectors the turn recalls by (`theseed.memory.ahead.TurnVectors`), from its first recall on: the turn played again has them
        self.vectors = None

    def spend(self) -> None:
        """Take one embedding call, or raise RecallBudgetSpent when none is left."""
        if self.left <= 0:
            raise RecallBudgetSpent("本回合的嵌入呼叫")
        self.left -= 1


class MemoryConflict(RuntimeError):
    """A memory file changed while a store was changing it (something that takes no lock, such as a person editing
    core.md): nothing was written; the change can be made again."""


def check_minute(value, label: str = "now_minute") -> int:
    """`value` when it is a world minute the memory holds (a whole number from 0 to MAX_NUMBER), MemoryRuleError
    otherwise."""
    return _int(value, label, 0, MAX_NUMBER)


def _int(value, label: str, low: int, high: int | None = None) -> int:
    if isinstance(value, bool) or not isinstance(value, int) or value < low or (high is not None and value > high):
        raise MemoryRuleError(f"{label} must be an integer from {low}" + (f" to {high}" if high is not None else ""))
    return value


def event_id(number: int) -> str:
    """The id of the event numbered `number` (1 to 999,999,999), the one spelling EVENT_ID_RE accepts."""
    return f"e-{number:06d}"


def event_number(identifier: str) -> int:
    """The number of an id that EVENT_ID_RE accepted."""
    return int(identifier[2:])


@dataclass(frozen=True)
class MemoryEvent:
    """One remembered event (see the module docstring). `id` is None until a store records it (and gives it the next id
    of that NPC's ledger). Every rule is checked when an event is made: MemoryRuleError otherwise."""

    npc_id: str
    world_minute: int
    turn: int
    origin: str
    kind: str
    text: str
    actors: tuple[str, ...] = ()
    flags: tuple[str, ...] = ()
    importance: int = 1
    supersedes: str | None = None
    recalled: bool = False
    evidence: tuple[str, ...] = ()
    id: str | None = None
    audience: str | None = None

    def __post_init__(self):
        if self.id is not None and (not isinstance(self.id, str) or not EVENT_ID_RE.match(self.id)):
            raise MemoryRuleError("an event id is e- and the number written as event_id() writes it (six to nine ASCII "
                                  "digits, from e-000001; no other spelling of a number)")
        if not isinstance(self.npc_id, str) or not NAME_RE.fullmatch(self.npc_id):
            raise MemoryRuleError("npc_id must be a valid NPC id")
        _int(self.world_minute, "world_minute", 0, MAX_NUMBER)
        _int(self.turn, "turn", 0, MAX_NUMBER)
        if self.origin not in ORIGINS:
            raise MemoryRuleError(f"origin is one of {', '.join(ORIGINS)}")
        if not isinstance(self.kind, str) or not KIND_RE.match(self.kind):
            raise MemoryRuleError("kind is a short lower-case name")
        if (not isinstance(self.text, str) or len(self.text) > MAX_TEXT_CHARS or not has_visible_text(self.text)
                or has_unpaired_surrogate(self.text)):
            raise MemoryRuleError(f"text is 1-{MAX_TEXT_CHARS} characters of valid, visible text")
        if not LINE_BREAKS.isdisjoint(self.text):
            raise MemoryRuleError("text is one line: no line or paragraph break of any kind")
        for label, values, limit, pattern in (("actors", self.actors, MAX_ACTORS, ACTOR_RE),
                                              ("flags", self.flags, MAX_FLAGS, None),
                                              ("evidence", self.evidence, MAX_EVIDENCE, EVENT_ID_RE)):
            if not isinstance(values, tuple) or len(values) > limit or not all(
                    isinstance(v, str) and (pattern.match(v) if pattern else NAME_RE.fullmatch(v)) for v in values):
                raise MemoryRuleError(f"{label} is a tuple of at most {limit} valid names")
        _int(self.importance, "importance", 1, 10)
        if self.origin == "narrated" and self.importance > NARRATED_MAX_IMPORTANCE:
            raise MemoryRuleError(f"a narrated event weighs at most {NARRATED_MAX_IMPORTANCE}: it is prose a model wrote")
        if self.supersedes is not None and (not isinstance(self.supersedes, str) or not EVENT_ID_RE.match(self.supersedes)):
            raise MemoryRuleError("supersedes is an event id or null")
        if not isinstance(self.recalled, bool):
            raise MemoryRuleError("recalled is true or false")
        if self.origin == "inferred" and not self.evidence:
            raise MemoryRuleError("an inferred event cites the events it rests on in evidence")
        if self.origin != "inferred" and self.evidence:
            raise MemoryRuleError("only an inferred event carries evidence")
        if self.audience is not None and (not isinstance(self.audience, str) or not AUDIENCE_RE.match(self.audience)):
            raise MemoryRuleError("audience is 'world' or 'player:<player id>'")

    @property
    def layer(self) -> str:
        """How a prompt labels where this memory came from (`told` is "有人說過")."""
        return ORIGIN_LABELS[self.origin]

    @property
    def recallable(self) -> bool:
        return not self.recalled

    def to_json(self) -> dict:
        """The event as its `events.jsonl` line holds it, keys in the documented order (`evidence` last, inferred only)."""
        data = {"id": self.id, "npc_id": self.npc_id, "world_minute": self.world_minute, "turn": self.turn,
                "origin": self.origin, "kind": self.kind, "text": self.text, "actors": list(self.actors),
                "flags": list(self.flags), "importance": self.importance, "supersedes": self.supersedes,
                "recalled": self.recalled}
        if self.audience is not None:
            data["audience"] = self.audience
        if self.evidence:
            data["evidence"] = list(self.evidence)
        return data

    def line(self) -> str:
        """The event's `events.jsonl` line, newline included."""
        return json.dumps(self.to_json(), ensure_ascii=False, separators=(",", ":")) + "\n"

    @classmethod
    def from_json(cls, data) -> "MemoryEvent":
        """An event from a stored line's object: exactly its keys (MemoryRuleError otherwise) and a recorded id."""
        if not isinstance(data, dict) or not set(EVENT_KEYS) <= set(data) or set(data) - set(EVENT_KEYS) - {"evidence", "audience"}:
            raise MemoryRuleError(f"a stored event has the keys {list(EVENT_KEYS)} (and evidence when inferred)")
        if data["id"] is None:
            raise MemoryRuleError("a stored event has an id")
        lists = {k: data[k] for k in ("actors", "flags")}
        if not all(isinstance(v, list) for v in lists.values()) or not isinstance(data.get("evidence", []), list):
            raise MemoryRuleError("actors, flags and evidence are lists")
        return cls(npc_id=data["npc_id"], world_minute=data["world_minute"], turn=data["turn"], origin=data["origin"],
                   kind=data["kind"], text=data["text"], actors=tuple(data["actors"]), flags=tuple(data["flags"]),
                   importance=data["importance"], supersedes=data["supersedes"], recalled=data["recalled"],
                   evidence=tuple(data.get("evidence", [])), id=data["id"], audience=data.get("audience"))


@dataclass(frozen=True)
class RecallQuery:
    """What one recall asks for. `text` is matched against the ledger (the player's input, the validated beat and the
    names on stage); `now_minute` is the world clock the decay counts from, `half_life` the world minutes after which a
    memory weighs half. At most `limit` memories and `max_chars` characters of them come back. The optional second lane:
    `embedding` (an Embedding) adds the vectors' cosine similarity, `decision` (a Decision) picks among the best
    `candidates` the engine lists; either one failing leaves the first lane's answer. `budget` (a RecallBudget) is what
    the recalls of one turn may spend together on embedding calls; without one, a recall is bounded by its own.
    `audience` (RFC-0003: "world" or "player:<id>") limits the recall to the events that audience may read: world memories
    and its own personal ones; without one every recallable event of the NPC is read (a single-player session)."""

    text: str
    now_minute: int
    limit: int = 5
    max_chars: int = 600
    half_life: int = 1440
    candidates: int = 8
    embedding: object = None
    decision: object = None
    budget: RecallBudget | None = None
    audience: str | None = None

    def __post_init__(self):
        if not isinstance(self.text, str):
            raise MemoryRuleError("a query's text is a string")
        _int(self.now_minute, "now_minute", 0, MAX_NUMBER)
        _int(self.limit, "limit", 1, 50)
        _int(self.max_chars, "max_chars", 1, 20_000)
        _int(self.half_life, "half_life", 1)
        _int(self.candidates, "candidates", 1, 64)
        if self.budget is not None and not isinstance(self.budget, RecallBudget):
            raise MemoryRuleError("a query's budget is a RecallBudget")
        if self.audience is not None and (not isinstance(self.audience, str) or not AUDIENCE_RE.match(self.audience)):
            raise MemoryRuleError("a query's audience is 'world' or 'player:<player id>'")


@dataclass(frozen=True)
class Recalled:
    """One recalled memory: the event, its final score and the lanes that ranked it ("keyword", "embedding",
    "decision"). `origin` and `layer` say where it came from, so a prompt can tell "someone said" from a fact."""

    event: MemoryEvent
    score: float
    lanes: tuple[str, ...] = ("keyword",)

    @property
    def origin(self) -> str:
        return self.event.origin

    @property
    def layer(self) -> str:
        return self.event.layer

    @property
    def text(self) -> str:
        return self.event.text


class Recollection(list):
    """What a recall returns: a list of Recalled, best first, and `notes` on what the optional lane could not do."""

    def __init__(self, items=(), notes=()):
        super().__init__(items)
        self.notes = list(notes)


@dataclass(frozen=True)
class ConsolidationReport:
    """What one consolidation did. `status`: "consolidated" (something changed), "unchanged" (it ran, nothing to change),
    "skipped" (no new events since the last one), "conflict" (a file changed while it ran: nothing was written) or
    "not_kept" (this NPC's tier keeps no memory). `method` is "rules", or the model version's name once it is used
    (phase 2: never; its interface answers "not used"). `unsupported` counts the inferred events that went because
    what they rested on went (an echo, a superseded or trimmed event, an id the ledger never held). `failures` says, for
    each group of a shared world's NPC that could not be read or written and stayed as it was, the class of what went
    wrong, never whose group it was; the other groups were consolidated."""

    npc_id: str
    status: str
    before: int = 0
    kept: int = 0
    duplicates: int = 0
    superseded: int = 0
    trimmed: int = 0
    echoes: int = 0
    core_changed: bool = False
    method: str = "rules"
    notes: tuple[str, ...] = field(default=())
    unsupported: int = 0
    failures: tuple[str, ...] = ()

    def to_json(self) -> dict:
        return {"npc_id": self.npc_id, "status": self.status, "before": self.before, "kept": self.kept,
                "duplicates": self.duplicates, "superseded": self.superseded, "trimmed": self.trimmed,
                "echoes": self.echoes, "unsupported": self.unsupported, "core_changed": self.core_changed,
                "method": self.method, "notes": list(self.notes),
                **({"failures": list(self.failures)} if self.failures else {})}
