"""The world state of a validated zone: what the engine decides, never a model.

The clock and its cycles, the temperature and the (seeded) weather, the world flags and their rules, who may appear
and what they are doing, and the places the zone's README names.
"""

from __future__ import annotations

import random
import re

from theseed.core.types import Npc, Persona, Phase, Zone

PLACE_RE = re.compile(r"^(\s*)[-*]\s+\*\*([^*]+)\*\*")
MAP_SECTION_RE = re.compile(r"空間|地圖|地形|拓撲|地標|Map|Layout|Spatial", re.I)
WEATHER_SLOT_MIN = 30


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
        if zone.errors:
            raise ValueError("zone has validation errors; run --audit to see them")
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
        p, t, _ = self.phase()
        a, b = p.temp_range
        return round(a + (b - a) * (t / p.minutes), 1)

    def weather(self) -> str | None:
        names = self.zone.env["atmosphere"].get("weather_cycle")
        return weather_for_slot(names, self.seed, self.minute // WEATHER_SLOT_MIN) if names else None

    def advance(self, minutes: int) -> None:
        self.minute += max(0, int(minutes))

    # save format
    def snapshot(self) -> dict:
        """The world's state as plain JSON data (clock, flags, cycles), for a save file. Not implemented yet."""
        raise NotImplementedError("World.snapshot() is not implemented yet")

    def restore(self, snapshot: dict) -> None:
        """Set the world's state back to what `snapshot()` returned. Not implemented yet."""
        raise NotImplementedError("World.restore() is not implemented yet")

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
