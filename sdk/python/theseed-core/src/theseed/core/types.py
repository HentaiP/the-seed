"""The data model of a validated zone.

File paths in these records are `pathlib.Path` objects made by `theseed.pack`; this package does no IO and imports
no path library, so `Path` appears in the annotations as a name only."""

from __future__ import annotations

from dataclasses import dataclass, field

from .limits import _nerr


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

    @property
    def knows(self) -> list[str]:
        return list(self.persona["knowledge_scope"]["knows"])

    @property
    def does_not_know(self) -> list[str]:
        return list(self.persona["knowledge_scope"]["does_not_know"])


@dataclass
class Quest:
    path: Path
    meta: dict
    body: str
    flags: list[str]        # declared in this quest (flag_rules keys + body assignments)
    rules: dict[str, dict]
    #: the flags that end it: once any of them holds no model is told of the quest, and none of its flags can be established
    until_flags: tuple[str, ...] = ()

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
