"""The world state of a validated zone: what the engine decides, never a model.

The clock and its cycles, the temperature and the (seeded) weather, the world flags and their rules, who may appear
and what they are doing, and the places the zone's README names.
"""

from __future__ import annotations

import math
import random
import re

from theseed.core.text import has_unpaired_surrogate
from theseed.core.types import Npc, Persona, Phase, Zone

PLACE_RE = re.compile(r"^(\s*)[-*]\s+\*\*([^*]+)\*\*")
MAP_SECTION_RE = re.compile(r"空間|地圖|地形|拓撲|地標|Map|Layout|Spatial", re.I)
WEATHER_SLOT_MIN = 30
SNAPSHOT_VERSION = 1
SNAPSHOT_KEYS = ("version", "world_id", "zone_id", "seed", "minute", "flags", "last_reply")
LAST_REPLY_CHARS = 600            # what the place lookup keeps of the last reply


def phase_at(phases: list[Phase], minute: int) -> tuple[Phase, int, int]:
    total = sum(p.minutes for p in phases)
    cycle, t = divmod(minute, total)
    for p in phases:
        if t < p.minutes:
            return p, t, cycle
        t -= p.minutes
    return phases[-1], 0, cycle  # pragma: no cover


def weather_for_slot(names: list[str], seed: int, slot: int) -> str:
    return random.Random(f"{seed}:{slot}").choice(names)  # path-independent: same slot -> same weather


class World:
    def __init__(self, zone: Zone, seed: int = 0, start_minute: int = 0):
        if not zone.valid:          # errors were found, whether or not a message of them was kept
            raise ValueError("zone has validation errors; run --audit to see them")
        if isinstance(start_minute, bool) or not isinstance(start_minute, int) or start_minute < 0:
            raise ValueError("the start minute is a whole number that is not negative")    # as a snapshot's minute is
        self.zone = zone
        self.seed = seed
        self.minute = start_minute
        self.flags: set[str] = set()
        self.phases: list[Phase] = zone._primary  # type: ignore[attr-defined]
        self.extra_cycles: list[tuple[str, list[Phase]]] = zone._extra  # type: ignore[attr-defined]
        self.cycle_source = "cycles" if "cycles" in zone.env else "default-24h"
        self.npcs = zone.npcs
        self.rules: dict[str, dict] = {}
        self.allowed_flags: set[str] = set()
        for q in zone.quests:
            self.rules.update(q.rules)
            self.allowed_flags.update(q.flags)
        self.exclusive = {frozenset((a, b)) for a, r in self.rules.items() for b in r.get("excludes_flags", [])}
        self.identity: dict[str, Npc] = {}
        for n in self.npcs:
            for k in (n.id, n.name, *n.aliases):
                self.identity[k] = n
        self.personas: dict[str, Persona] = {p.npc_id: p for p in zone.personas}
        self.max_cast = max([3] + [len(r.get("npc_present", [])) for r in self.rules.values()])
        self.places = extract_places(zone.readme_body)
        self.last_reply = ""

    # clock
    def phase(self) -> tuple[Phase, int, int]:
        return phase_at(self.phases, self.minute)

    def active_phases(self) -> list[Phase]:
        return [self.phase()[0]] + [phase_at(ph, self.minute)[0] for _, ph in self.extra_cycles]

    def temperature(self) -> float:
        """The phase's range interpolated over the phase, held between the range's two ends, then rounded to a tenth:
        always a finite number, whatever finite ends the pack gives, within the range when its ends are tenths and at
        most 0.05 outside an end that is not ([0.01, 0.02] gives 0.0). The difference of the ends can overflow a float
        (two ends of opposite signs near the largest one); then each end is weighted on its own, which cannot overflow,
        so the state a request carries never holds NaN or Infinity."""
        p, t, _ = self.phase()
        a, b = p.temp_range
        share = t / p.minutes
        span = b - a
        value = a + span * share if math.isfinite(span) else a * (1 - share) + b * share
        return round(min(max(value, min(a, b)), max(a, b)), 1)

    def weather(self) -> str | None:
        names = self.zone.env["atmosphere"].get("weather_cycle")
        return weather_for_slot(names, self.seed, self.minute // WEATHER_SLOT_MIN) if names else None

    def advance(self, minutes: int) -> None:
        self.minute += max(0, int(minutes))

    def cycle_minutes(self) -> int:
        """How long one loop of the main cycle (one day of this world) lasts."""
        return sum(p.minutes for p in self.phases)

    # save format
    def zone_identity(self) -> tuple[str | None, str | None]:
        """(world id, zone id) as the pack states them: what a snapshot is checked against when it is restored."""
        world_id = self.zone.world.get("world_id")
        zone_id = self.zone.env.get("zone_id") or self.zone.readme_meta.get("zone_id")
        return (world_id if isinstance(world_id, str) else None, zone_id if isinstance(zone_id, str) else None)

    def snapshot(self) -> dict:
        """The world's state as plain JSON data, its keys always in the order of SNAPSHOT_KEYS: what a save file holds and
        what golden tests compare. It is what the engine decided and nothing derived: the clock (`minute`), the seed of the
        weather, the established flags (sorted) and the tail of the last reply the place lookup matches against. The phase,
        the other cycles, the weather, the temperature and who may appear all follow from these and the zone."""
        world_id, zone_id = self.zone_identity()
        return {"version": SNAPSHOT_VERSION, "world_id": world_id, "zone_id": zone_id, "seed": self.seed,
                "minute": self.minute, "flags": sorted(self.flags), "last_reply": self.last_reply}

    def restore(self, snapshot: dict) -> None:
        """Set the world back to what `snapshot()` returned. The snapshot is checked whole before anything changes
        (ValueError naming the rule, and the world untouched): exactly the snapshot's keys, this version, this world and
        zone, integers for the seed and a minute that is not negative, flags this zone declares, each once and no two that
        exclude each other, and a last reply of at most LAST_REPLY_CHARS characters of valid Unicode (an escaped lone
        surrogate decodes from JSON without complaint, and would fail only when the world is saved again)."""
        if not isinstance(snapshot, dict) or set(snapshot) != set(SNAPSHOT_KEYS):
            raise ValueError(f"a world snapshot has exactly the keys {list(SNAPSHOT_KEYS)}")
        if snapshot["version"] != SNAPSHOT_VERSION:
            raise ValueError(f"this engine restores world snapshots of version {SNAPSHOT_VERSION}")
        if (snapshot["world_id"], snapshot["zone_id"]) != self.zone_identity():
            raise ValueError("the snapshot is of another world or zone")
        seed, minute, flags, last = snapshot["seed"], snapshot["minute"], snapshot["flags"], snapshot["last_reply"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("the seed must be an integer")
        if isinstance(minute, bool) or not isinstance(minute, int) or minute < 0:
            raise ValueError("the minute must be an integer that is not negative")
        if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags) or len(set(flags)) != len(flags):
            raise ValueError("the flags must be a list of distinct names")
        undeclared = sorted(set(flags) - self.allowed_flags)
        if undeclared:
            raise ValueError(f"this zone declares no flag {undeclared[0]!r}")
        if any(pair <= set(flags) for pair in self.exclusive):
            raise ValueError("the snapshot holds two flags that exclude each other")
        if not isinstance(last, str) or len(last) > LAST_REPLY_CHARS:
            raise ValueError(f"the last reply must be text of at most {LAST_REPLY_CHARS} characters")
        if has_unpaired_surrogate(last):
            raise ValueError("the last reply is not valid Unicode text")
        self.seed, self.minute, self.flags, self.last_reply = seed, minute, set(flags), last

    def clock_text(self) -> str:
        p, t, cycle = self.phase()
        return f"第 {cycle + 1} 輪・{p.name}（{p.id}）第 {t} 分／共 {p.minutes} 分"

    def extra_cycle_state(self) -> dict:
        out = {}
        for cid, ph in self.extra_cycles:
            p, t, _ = phase_at(ph, self.minute)
            out[cid] = {"階段": p.id, "已進行_分": t, "時長_分": p.minutes, "說明": p.note or None}
        return out

    # gatekeeper
    def blocked_by_exclusivity(self, flag: str) -> bool:
        return any(flag in pair and (pair - {flag}) <= self.flags for pair in self.exclusive)

    def rule_ok(self, flag: str, cast: set[str] | None = None) -> bool:
        """`cast` = NPC ids actually on stage. None = eligibility preview (offering the flag)."""
        rule = self.rules.get(flag, {})
        if any(f not in self.flags for f in rule.get("requires_flags", [])):
            return False
        if any(f in self.flags for f in rule.get("excludes_flags", [])):
            return False
        phases = rule.get("phases", [])
        if phases and not ({p.id for p in self.active_phases()} & set(phases)):
            return False
        present = set(rule.get("npc_present", []))
        if present:
            if not present <= {n.id for n in speakable(self)}:
                return False
            if cast is not None and not present <= cast:
                return False
        return True

    def settable_flags(self) -> set[str]:
        return {f for f in self.allowed_flags - self.flags if not self.blocked_by_exclusivity(f) and self.rule_ok(f)}

    REASON_TEXT = {"established": "已成立", "one_per_turn": "每回合限一個", "undeclared": "未宣告",
                   "conditions": "條件不符", "cast": "需要的人物不在場"}

    def check_flags_detail(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[tuple[str, str]]]:
        """(accepted, [(exact proposed value, reason code)])."""
        accepted, rejected = [], []
        for flag in proposals:
            if flag in self.flags:
                rejected.append((flag, "established"))
            elif accepted:
                rejected.append((flag, "one_per_turn"))
            elif flag not in self.allowed_flags:
                rejected.append((flag, "undeclared"))
            elif self.blocked_by_exclusivity(flag) or not self.rule_ok(flag, None):
                rejected.append((flag, "conditions"))
            elif not self.rule_ok(flag, cast):
                rejected.append((flag, "cast"))
            else:
                accepted.append(flag)
        return accepted, rejected

    def check_flags(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[str]]:
        accepted, rejected = self.check_flags_detail(proposals, cast)
        return accepted, [f"{f}（{self.REASON_TEXT[r]}）" for f, r in rejected]

    def commit_flags(self, proposals: list[str], cast: set[str]) -> tuple[list[str], list[str]]:
        """Commit requires a concrete cast (NPC ids on stage this turn)."""
        accepted, rejected = self.check_flags(proposals, set(cast))
        self.flags.update(accepted)
        return accepted, rejected


# --------------------------------------------------------------------------- NPC logic

def routine_now(npc: Npc, phases: list[Phase]) -> str | None:
    routine = npc.persona["daily_routine"]
    for p in phases:
        if p.id in routine:
            return routine[p.id]
    return None


def npc_gates(npc: Npc, world: World) -> list[str]:
    missing = [f for f in npc.requires_flags or [] if f not in world.flags]
    return [f"appears_when 未滿足（缺 {', '.join(missing)}）"] if missing else []


def speakable(world: World) -> list[Npc]:
    return [n for n in world.npcs if not npc_gates(n, world)]


def canonical_speaker(world: World, name: str) -> Npc | None:
    return world.identity.get(name)


# --------------------------------------------------------------------------- places

def extract_places(body: str) -> dict[str, str]:
    places: dict[str, str] = {}
    lines = body.splitlines()
    in_map = False
    for i, line in enumerate(lines):
        if line.startswith("## "):
            in_map = bool(MAP_SECTION_RE.search(line))
            continue
        m = PLACE_RE.match(line)
        if not m or not in_map:
            continue
        indent = len(m.group(1))
        block = [line.strip()]
        for j in range(i + 1, len(lines)):       # by index: slicing the rest of the file per bullet is quadratic
            nxt = lines[j]
            if not nxt.strip() or len(nxt) - len(nxt.lstrip()) <= indent:
                break
            block.append(nxt.strip())
        name = re.split(r"[（(／/]", m.group(2).split("：")[-1].strip())[0].strip(" ）)")
        if len(name) >= 2:
            places.setdefault(name, "\n".join(block)[:900])
    return places
