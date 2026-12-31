"""The data model of a validated zone.

File paths in these records are `pathlib.Path` objects made by `theseed.pack`; this package does no IO and imports
no path library, so `Path` appears in the annotations as a name only."""

from __future__ import annotations

from dataclasses import dataclass, field

from .limits import _nerr


def asked_holds(every, one_of, holds) -> bool:
    """Whether a condition of a flag rule or of an NPC card holds: all of `every` (`requires_flags`), and one at least of `one_of`
    (`requires_any_flags`), which asks for nothing when it is empty. The one judge of it, for whoever asks: what may be set, who may appear
    and which quest has begun."""
    return all(map(holds, every or ())) and (not one_of or any(map(holds, one_of)))


@dataclass
class Phase:
    id: str
    name: str
    minutes: int
    temp_range: tuple[float, float]
    note: str = ""


@dataclass
class Npc:
    path: Path
    id: str
    name: str
    role: str
    aliases: list[str]
    requires_flags: list[str] | None   # None = no appears_when
    persona: dict
    #: the author's word that whoever comes to this zone knows of this NPC and their name: a client may be told it before
    #: they have met. It decides nothing about who appears, and no model is told
    publicly_known: bool = False
    #: the `appears_when` flags that end it: once any of them holds the NPC does not appear any more
    until_flags: tuple[str, ...] = ()
    #: what anybody here may say of them once they have left (`appears_when.afterwards`), or "": told to no model before
    afterwards: str = ""
    #: the card at other times (`periods`), in the order written: the last whose flags all hold stands for this one
    periods: tuple[Period, ...] = ()
    #: the `appears_when` flags one of which at least has to hold, beside all of `requires_flags`; empty when it asks for none
    requires_any_flags: tuple[str, ...] = ()

    @property
    def waits_for(self) -> tuple[str, ...]:
        """Every flag the card names to say from when on the NPC appears, whichever list it is in."""
        return (*(self.requires_flags or ()), *self.requires_any_flags)

    def begins(self, holds) -> bool:
        """Whether what the card waits for holds, `holds(flag)` saying what does (`asked_holds`). Whether it has ended is another question."""
        return asked_holds(self.requires_flags, self.requires_any_flags, holds)

    @property
    def knows(self) -> list[str]:
        return list(self.persona["knowledge_scope"]["knows"])

    @property
    def does_not_know(self) -> list[str]:
        return list(self.persona["knowledge_scope"]["does_not_know"])


@dataclass(frozen=True)
class Period:
    """A time of an NPC's life that some flags begin: their whole card then (`Npc.periods` of it is empty)."""

    id: str
    when_flags: tuple[str, ...]
    card: Npc


@dataclass
class Quest:
    path: Path
    meta: dict
    body: str
    flags: list[str]        # declared in this quest (flag_rules keys + body assignments)
    rules: dict[str, dict]
    #: the flags that end it: once any of them holds no model is told of the quest, and none of its flags can be established
    until_flags: tuple[str, ...] = ()
    #: the events of the zone, or stages of them (`<event>/<stage>`), while which alone the quest is there; () for always
    during: tuple[str, ...] = ()
    #: a flag of the quest -> what is still to be seen in the turn after the one that set it: told to no model at any other time
    afterwards: dict[str, str] = field(default_factory=dict)

    @property
    def title(self) -> str:
        """What the quest is called wherever it is told of: its title, or, without one, its file."""
        return str(self.meta.get("title") or self.path.stem)


@dataclass
class Persona:
    """An optional narrative-layer persona file (`<zone>/personas/*.md`).
    `body` is the prompt-ready text: HTML comments stripped and the 測試錨點 section removed."""
    path: Path
    id: str
    npc_id: str
    tier: str
    version: str
    source: str
    license: str
    body: str
    anchors: list[tuple[str, str, str]]     # (類型, 試探, 通過的反應)
    period: str = ""                        # the id of the NPC card's period it is of ("": of every other time)


@dataclass(frozen=True)
class Outing:
    """How a group comes and goes while a stage of an event is on: `leaves` minutes after each ring of `bell` it is away, for `away` minutes;
    where it is then and what is seen there or left behind ("" when nothing is told of it)."""

    bell: str
    leaves: int
    away: int
    at: str
    say: str


@dataclass(frozen=True)
class RoutineLine:
    """One line of a routine: from the minute `start` of the day on, where, and what one who is there sees of it."""

    start: int
    at: str
    say: str
    outing: Outing | None = None


@dataclass(frozen=True)
class RoutineGroup:
    """Who is where when (`<zone>/routine.json`): some animals under a name of their own, or, with `npc_id`, an NPC of the zone.
    `plan` is by the time of day, in the order of the day; `by_weather` holds the plans that stand for it in some weathers, each
    with their ids."""

    id: str
    name: str
    npc_id: str | None
    plan: tuple[RoutineLine, ...]
    by_weather: tuple[tuple[frozenset[str], tuple[RoutineLine, ...]], ...] = ()


@dataclass(frozen=True)
class Bell:
    """One bell of a zone: what it is called, where it is ("" where the author does not say) and what is heard of it."""

    id: str
    name: str
    place: str
    say: str


@dataclass(frozen=True)
class Chimes:
    """When the bells of a zone ring (`environment.yaml`'s `chimes`): every so many minutes of the day, in `phases` (all when None)."""

    every_min: int
    phases: frozenset[str] | None
    bells: tuple[Bell, ...]


@dataclass(frozen=True)
class Sign:
    """Something that can be seen or heard: where ("" where the author does not say), and what."""

    at: str
    say: str


@dataclass(frozen=True)
class Acting:
    """What an NPC does while a stage of an event lasts, in place of their routine ("" for that), and what they know of it."""

    at: str
    doing: str
    knows: tuple[str, ...]


@dataclass(frozen=True)
class Count:
    """How many players an event waits for: each who sets one of `flags` while it lasts counts for one."""

    id: str
    name: str
    goal: int
    flags: tuple[str, ...]


@dataclass(frozen=True)
class Starts:
    """When an event begins by itself: from a day on (counted from 1), in some phases (any when empty), once some flags hold."""

    from_day: int
    phases: frozenset[str]
    requires_flags: tuple[str, ...]


@dataclass(frozen=True)
class Stage:
    """One stage of an event: how long it lasts at the most, what can be seen of it, and what it lays over the zone. It is over sooner
    once `done_flags` all hold and `done_counts` are all reached (never when it has neither); it leads to `next`, or then to
    `done_next`, each a stage after it or None, the end. `closing` is where a host's stop leads. `announce` is published as it begins."""

    id: str
    minutes: int
    signs: tuple[Sign, ...]
    routine: tuple[tuple[str, str, RoutineLine | None], ...]
    npcs: dict[str, Acting]
    silences: frozenset[str]
    weather: str | None
    done_flags: tuple[str, ...]
    done_counts: tuple[str, ...]
    next: str | None
    done_next: str | None
    closing: bool
    announce: str


@dataclass(frozen=True)
class WorldEvent:
    """An event of a zone (`<zone>/events/*.yaml`). `starts` None: only a host begins it. `title` is for whoever runs the world, and
    told to no model; `traces` can be seen once it is over."""

    path: Path
    id: str
    title: str
    starts: Starts | None
    rest_minutes: int
    repeatable: bool
    counts: tuple[Count, ...]
    stages: tuple[Stage, ...]
    traces: tuple[Sign, ...]


@dataclass(frozen=True)
class FoeMove:
    """One thing a foe does in a round of a fight: `tell` is what is seen of it in the round before (several ways to say one thing), `hit` what each of those who do it
    takes from the player, `by` how many of them do it at the most. One that `opens` leaves the foe open when the player was on
    guard, and then takes nothing; `often` is how often it comes beside the others. `lands`, `blocked` and `broken` are the author's own words for it: it
    hit, it hit one on guard, it came to nothing."""

    id: str
    tell: tuple[str, ...]
    hit: int
    by: int = 1
    opens: bool = False
    often: int = 1
    lands: tuple[str, ...] = ()
    blocked: tuple[str, ...] = ()
    broken: tuple[str, ...] = ()


@dataclass(frozen=True)
class Foe:
    """Somebody or something a player may fight here (`<zone>/foes.json`), `count` of them together. `group` is one of the zone's
    routine, which then says where they are; `at` and `look` are where and what is seen of them. `won` is what is told once they are
    beaten and `wins` the flag that sets, which nothing else sets. `it` is how they are spoken of, and `lines` the author's own sentences for the
    rounds the engine tells, by kind (`theseed.session.fight_prose.LINES`). There only while `requires_flags` hold, none of `until_flags` does and it is one of `phases` (any when empty)."""

    id: str
    name: str
    aliases: tuple[str, ...]
    level: int
    hp: int
    count: int
    defense: int
    flee: int
    group: str | None
    at: str
    look: str
    moves: tuple[FoeMove, ...]
    won: str
    wins: str | None
    phases: frozenset[str]
    requires_flags: tuple[str, ...]
    until_flags: tuple[str, ...]
    it: str = "牠"
    lines: tuple[tuple[str, tuple[str, ...]], ...] = ()


@dataclass(frozen=True)
class Hero:
    """What a player fights with in a zone, everybody alike: what an ordinary blow and a heavy one take from a foe without defense, and
    what they hold (`wields`) and have on (`wears`), as the text of a fight has it."""

    level: int
    hp: int
    attack: int
    heavy: int
    defense: int
    wields: str = ""
    wears: str = ""


#: the `part` (`Item`) of what is held in the other hand
SHIELD = "shield"


@dataclass(frozen=True)
class Item:
    """One kind of thing of the world (`items.yaml`), the same in every zone: what it is called, what it is counted in, one line of
    what it is ("" when the author wrote none), what else a player may call it, how many one player has at the most, of a weapon, what
    it adds to a blow of whoever holds it (None: it is none) and how many `hands` it takes, of armour, what it adds to the defense of whoever has it on (0: it is none) and
    which `part` of them it covers, and of a drink that heals, how much (0: none) and
    for how many rounds after one nobody drinks another (`wait`)."""

    id: str
    name: str
    unit: str
    about: str
    aliases: tuple[str, ...]
    most: int
    weapon: int | None = None
    armor: int = 0
    part: str = ""
    heals: int = 0
    hands: int = 1
    wait: int = 0


@dataclass(frozen=True)
class Trade:
    """What a player gives and what they get for it, all at once (`<zone>/trades.yaml`): a purchase, a sale, something handed over,
    a reward, something picked up. `gives` and `gets` map an item's id, or `money`, to how many. With `flag` it happens as that
    flag is set, and by nothing else; with `foe` as that foe of the zone is beaten, each time; every other one when a turn makes it, which `trigger` says and `npc` (or nobody) is there
    for. `stock`: how many there are for everybody, again after every `every_min` minutes of the world (None: never again). `daily`: how
    often one player makes it in a day of the world (None: as often as they like). `least`: of what a foe leaves, the fewest of those things there may
    be more or fewer of; `gets` has the most of them, and how many it is that time is thrown (`theseed.world.bag.settle`). `odds`: of those things, those that
    are there one time in so many; `single`: those a player gets once and never again; `first`: those of which a player's first
    time has one at least, whichever foe that thing comes from. `rests`: it is a night at an inn (`theseed.world.bag.night`). `everywhere`: it is the pack's, of the file beside its
    manifest, and there in every zone, or in those of `zones` (their ids)."""

    id: str
    name: str
    flag: str | None
    npc: str | None
    trigger: str
    gives: dict[str, int]
    gets: dict[str, int]
    stock: int | None
    every_min: int | None
    once: bool
    requires_flags: tuple[str, ...]
    until_flags: tuple[str, ...]
    phases: tuple[str, ...]
    daily: int | None = None
    everywhere: bool = False
    zones: tuple[str, ...] = ()
    foe: str | None = None
    least: dict[str, int] = field(default_factory=dict)
    odds: dict[str, int] = field(default_factory=dict)
    single: tuple[str, ...] = ()
    rests: bool = False
    first: tuple[str, ...] = ()

    @property
    def brought(self) -> bool:
        """Whether it comes with something else that happens, a flag that is set or a foe that is beaten, and no turn makes it by itself."""
        return self.flag is not None or self.foe is not None


@dataclass
class Zone:
    path: Path
    root: Path
    world: dict
    readme_meta: dict
    readme_body: str
    env: dict
    npcs: list[Npc]
    quests: list[Quest]
    errors: list[str] = field(default_factory=list)
    personas: list[Persona] = field(default_factory=list)
    #: validation ended early because an aggregate budget was spent (see BudgetSpent)
    stopped: bool = False
    #: what the validation has to say that does not stop the zone from running: the prerequisite analysis passed its work
    #: budget, so a flag or an NPC that can never unlock may not have been found. `valid` does not look at them
    warnings: list[str] = field(default_factory=list)
    unfinished: list[str] = field(default_factory=list)     # those of `warnings` that say a check was not made to its end
    #: who is where when, by the zone's `routine.json` (none without one)
    routine: tuple[RoutineGroup, ...] = ()
    #: the bells that ring the time, or None
    chimes: Chimes | None = None
    #: the weathers that never come by themselves, each id with what a narrator is told of it ("" for nothing)
    special_weather: dict[str, str] = field(default_factory=dict)
    #: the weather the author gives some days: (the day, counted from 1, every how many days again or 0, the weather's id)
    weather_days: tuple[tuple[int, int, str], ...] = ()
    #: the events that may come over the zone
    events: tuple[WorldEvent, ...] = ()
    #: the persona files that are of one period of an NPC's card (`Persona.period`); `personas` holds the others
    period_personas: list[Persona] = field(default_factory=list)
    #: whom a player may fight here (none without a `foes.json`), what they fight with, and what is told to one who fell and wakes
    foes: tuple[Foe, ...] = ()
    hero: Hero | None = None
    wakes: str = ""
    #: every kind of thing of the world, by id (`items.yaml`), or None: then nobody keeps count of what a player has
    items: dict[str, Item] | None = None
    #: what may change hands in the zone: its own (`trades.yaml`), then those of the pack that are there too
    trades: tuple[Trade, ...] = ()
    #: every trade of the pack's own file, in whatever zones they are
    pack_trades: tuple[Trade, ...] = ()
    #: False when a trades file could not be identified; do not settle old rewards yet.
    trades_known: bool = True
    #: IDs verified together by zones_of_pack, even if a caller keeps only a subset.
    pack_zone_ids: frozenset[str] | None = field(default=None, repr=False, compare=False)

    @property
    def error_total(self) -> int:
        """How many errors were found; `errors` holds at most that many (bounded diagnostics keep fewer)."""
        return _nerr(self.errors)

    @property
    def valid(self) -> bool:
        """Whether the zone matches the Seed formats: no error was found at all. The one verdict every consumer asks
        (the validation result, load_zone, World, the command line, the probe, the MCP tools): never whether `errors`
        holds a message, since a bounded validation can count errors it keeps no message of."""
        return self.error_total == 0

    @property
    def name(self) -> str:
        return str(self.readme_meta.get("name") or self.env.get("zone_name") or self.path.name)

    @property
    def world_name(self) -> str:
        return str(self.world.get("display_name") or self.world.get("world_id") or "Seed World")

    @property
    def magic_system(self) -> str:
        return self.world["ruleset"]["magic_system"] if self.valid else "none"

    @property
    def carries(self) -> tuple[str, ...]:
        """What everybody has with them when they come to this world, as the manifest's optional `newcomer.carries` says it in words:
        all of it, or in a pack that counts (`starts_with`) what nobody counts, the clothes they wear."""
        lines = self._newcomer_carries
        return tuple(line.strip() for line in lines if isinstance(line, str)) if isinstance(lines, list) else ()

    @property
    def starts_with(self) -> dict[str, int]:
        """What of it is counted, where the pack has `items.yaml`: how much money and how many of which item."""
        counts = self._newcomer_carries
        return {key: n for some in (counts if isinstance(counts, list) else [counts]) if isinstance(some, dict) for key, n in some.items()}

    @property
    def _newcomer_carries(self):
        newcomer = self.world.get("newcomer") if isinstance(self.world, dict) else None
        return newcomer.get("carries") if isinstance(newcomer, dict) else None

    @property
    def currency(self) -> str:
        """What the money of this world is called, by the manifest's `ruleset.currency_name` ("" when it does not say)."""
        ruleset = self.world.get("ruleset") if isinstance(self.world, dict) else None
        name = ruleset.get("currency_name") if isinstance(ruleset, dict) else None
        return name.strip() if isinstance(name, str) else ""


@dataclass(frozen=True)
class ValidationResult:
    """What validating a zone found, without raising: the zone as far as it could be read and whether it validates
    (`theseed.pack.validate_zone`)."""

    zone: Zone

    @property
    def ok(self) -> bool:
        return self.zone.valid

    @property
    def errors(self) -> list[str]:
        return self.zone.errors

    @property
    def error_total(self) -> int:
        return self.zone.error_total

    @property
    def stopped(self) -> bool:
        return self.zone.stopped

    @property
    def warnings(self) -> list[str]:
        """What does not stop the zone from running (`Zone.warnings`)."""
        return self.zone.warnings
