"""Which NPCs remember, and how much: the tiers of systems/CORE_MECHANICS_SPEC.md §3.

| tier          | events             | core impressions | reset_zone clears it | ledger cap |
| AMBIENT       | none               | none             | -                    | -          |
| VENDOR        | in its zone only   | none             | yes                  | 120        |
| QUEST_GIVER   | none (flags are its memory)           | -    | -                    | -          |
| COMPANION     | across zones       | yes              | no                   | 400        |
| WORLD_UNIQUE  | permanent          | yes (+ intents)  | no                   | 2000       |

An NPC's tier is its persona's `tier`; an NPC without a persona is AMBIENT and remembers nothing. A policy is built from
the zones a session plays (`TierPolicy.from_zone`); a store without one keeps everything at the COMPANION rule. A zone
that has an NPC and no persona of it states no tier: the persona another zone has gives the NPC its tier in both, in
whichever order they are learned. The personas two zones have of one NPC id must state one tier, and an NPC whose memory a zone owns (VENDOR) one zone: otherwise
one zone's reset would clear, or miss, the other's (ValueError). A zone that states no zone id counts as a zone of its
own there: a vendor learned from it and from a named zone is refused too. What a policy was given explicitly (a tier, a
zone) stays as it was given; a vendor whose tier was given is still learned from one zone only, unless its zone was
given as well.

A store keeps a VENDOR's memory under the zone id the policy names for it (`theseed.memory.stores`), so the zone is part
of where that memory is, not only of the policy that knows it: a VENDOR without a valid zone id keeps no memory
(MemoryRuleError), and a zone reset (`reset_zone(zone_id)`) clears every directory kept under that zone in the save,
whatever policy the store has, or none.
"""

from __future__ import annotations

from dataclasses import dataclass

from theseed.core.ids import NAME_RE, WINDOWS_DEVICE_STEMS

from .events import MemoryRuleError

TIERS = ("AMBIENT", "VENDOR", "QUEST_GIVER", "COMPANION", "WORLD_UNIQUE")


@dataclass(frozen=True)
class TierRule:
    records: bool          # events are recorded at all
    core: bool             # core impressions (core.md) are kept
    zone_scoped: bool      # reset_zone clears it
    intents: bool          # intents.jsonl is kept (its triggers are RFC work)
    max_events: int        # the ledger is trimmed to this many events by consolidation
    max_core_chars: int    # core.md is kept within this many characters


TIER_RULES = {
    "AMBIENT": TierRule(False, False, False, False, 0, 0),
    "VENDOR": TierRule(True, False, True, False, 120, 0),
    "QUEST_GIVER": TierRule(False, False, False, False, 0, 0),
    "COMPANION": TierRule(True, True, False, False, 400, 1200),
    "WORLD_UNIQUE": TierRule(True, True, False, True, 2000, 2400),
}
DEFAULT_TIER = "COMPANION"           # a store without a policy


def check_zone_id(zone_id) -> str:
    """`zone_id` when it can name the directory of a zone's memories: the Seed id rule (letters, digits, `_` and `-`),
    and not a name Windows reserves for a device."""
    if not isinstance(zone_id, str) or not NAME_RE.fullmatch(zone_id) or zone_id.split(".")[0].upper() in WINDOWS_DEVICE_STEMS:
        raise MemoryRuleError("a zone's memories are kept under its zone id, which must be letters, digits, _ and - "
                              "(and not a name Windows keeps for a device)")
    return zone_id


def zone_id_of(zone) -> str | None:
    """The id a zone states (environment.yaml's zone_id, else its README's)."""
    for source in (getattr(zone, "env", None), getattr(zone, "readme_meta", None)):
        value = source.get("zone_id") if isinstance(source, dict) else None
        if isinstance(value, str) and value:
            return value
    return None


class TierPolicy:
    """The tier and zone of every NPC a session knows. `tier(npc_id)` (AMBIENT for an NPC it does not know),
    `rule(npc_id)`, `records(npc_id)`, `zone_of(npc_id)` and `scoped_to(zone_id)` (the NPCs reset_zone clears)."""

    def __init__(self, tiers: dict[str, str] | None = None, zones: dict[str, str] | None = None):
        self._tiers: dict[str, str] = {}
        self._zones: dict[str, str] = {}
        for npc_id, tier in (tiers or {}).items():
            if tier not in TIERS:
                raise ValueError(f"a tier is one of {', '.join(TIERS)}")
            self._tiers[npc_id] = tier
        self._zones.update(zones or {})
        self._given_tiers = set(self._tiers)          # explicit: never changed nor questioned by a zone
        self._given_zones = set(self._zones)
        self._first: dict[str, str | None] = {}      # the zone each NPC was first learned from (None: it states no id)
        self._stated: set[str] = set()                # the NPCs a persona gave their tier; the others are AMBIENT until one does

    @classmethod
    def from_zone(cls, zone) -> "TierPolicy":
        policy = cls()
        policy.add_zone(zone)
        return policy

    def add_zone(self, zone) -> None:
        """Learn the NPCs of `zone`: their persona's tier (without one, the tier a persona of another zone gives them,
        AMBIENT while none does) and this zone as theirs. Two personas of one NPC must state the same tier (unless its
        tier was given), and, when its tier's
        memory belongs to a zone (VENDOR), the same zone (unless its zone was given): a zone that states no id is a zone
        of its own here, never the same as a named one. ValueError otherwise, and nothing of this zone is learned. A tier
        or zone the policy was given stays as it was given."""
        tiers = {persona.npc_id: persona.tier for persona in getattr(zone, "personas", [])}
        where = zone_id_of(zone)
        learned: list[tuple[str, str]] = []
        for npc in getattr(zone, "npcs", []):
            tier = tiers.get(npc.id) if npc.id in tiers else self._tiers.get(npc.id, "AMBIENT")
            tier = tier if tier in TIERS else "AMBIENT"
            if npc.id not in self._given_tiers and npc.id in self._stated and self._tiers[npc.id] != tier:
                raise ValueError(f"NPC {npc.id} has the tier {self._tiers[npc.id]} in one zone and {tier} in another")
            effective = self._tiers[npc.id] if npc.id in self._given_tiers else tier
            if (TIER_RULES[effective].zone_scoped and npc.id not in self._given_zones and npc.id in self._first
                    and self._first[npc.id] != where):
                raise ValueError(f"the memory of {npc.id} ({effective}) belongs to one zone, and it is in "
                                 f"{_named(self._first[npc.id])} and {_named(where)}: give it an id of its own in each")
            if TIER_RULES[effective].zone_scoped and npc.id in self._given_tiers:
                owner = self._zones.get(npc.id, where)
                try:
                    check_zone_id(owner)
                except MemoryRuleError as exc:
                    raise ValueError(f"VENDOR {npc.id} cannot keep memory in zone {owner!r}: {exc}") from exc
            learned.append((npc.id, tier))
        for npc_id, tier in learned:
            if npc_id not in self._given_tiers:
                self._tiers[npc_id] = tier
            if npc_id in tiers:
                self._stated.add(npc_id)
            self._first.setdefault(npc_id, where)
            if where is not None:
                self._zones.setdefault(npc_id, where)

    def tier(self, npc_id: str) -> str:
        return self._tiers.get(npc_id, "AMBIENT")

    def rule(self, npc_id: str) -> TierRule:
        return TIER_RULES[self.tier(npc_id)]

    def records(self, npc_id: str) -> bool:
        return self.rule(npc_id).records

    def zone_of(self, npc_id: str) -> str | None:
        return self._zones.get(npc_id)

    def scoped_to(self, zone_id: str) -> list[str]:
        """The NPCs of `zone_id` whose memory a zone reset clears (VENDOR), sorted."""
        return sorted(n for n, t in self._tiers.items() if TIER_RULES[t].zone_scoped and self._zones.get(n) == zone_id)

    def known(self) -> list[str]:
        return sorted(self._tiers)


def _named(zone_id: str | None) -> str:
    return zone_id if zone_id is not None else "a zone that states no zone id"


def rule_for(policy: TierPolicy | None, npc_id: str) -> TierRule:
    """The rule a store applies to `npc_id`: its policy's, or COMPANION's when it has none."""
    return policy.rule(npc_id) if policy is not None else TIER_RULES[DEFAULT_TIER]
