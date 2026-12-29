"""The world state of a validated zone: what the engine decides, never a model.

The clock and its cycles, the temperature and the (seeded) weather, the world flags and their rules, who may appear
and what they are doing, and the places the zone's README names.
"""

from __future__ import annotations

import contextlib
import contextvars
import copy
import functools
import itertools
import math
import random
import re
import unicodedata

from theseed.core.numeric import MAX_NUMBER
from theseed.core.text import _NameSet, has_unpaired_surrogate, names_of, tells_of
from theseed.core.types import Npc, Persona, Phase, Quest, Zone
from theseed.pack.places import MAP_SECTION_RE, PLACE_RE, extract_places, opening, opening_as_read  # noqa: F401 - the first two are for old imports

WEATHER_SLOT_MIN = 30
#: the world in which the turn that is being played only looks (`World.looking`)
_LOOKING: contextvars.ContextVar = contextvars.ContextVar("the world of a turn that only looks", default=None)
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
        if start_minute > MAX_NUMBER:
            raise ValueError(f"the start minute is at most {MAX_NUMBER}")
        self.zone = zone
        self.seed = seed
        self.minute = start_minute
        self.flags: set[str] = set()
        self.phases: list[Phase] = zone._primary  # type: ignore[attr-defined]
        self.extra_cycles: list[tuple[str, list[Phase]]] = zone._extra  # type: ignore[attr-defined]
        self.cycle_source = "cycles" if "cycles" in zone.env else "default-24h"
        self.npcs = zone.npcs
        manifest = zone.world if isinstance(zone.world, dict) else {}
        block = manifest.get("shared_flags") if isinstance(manifest.get("shared_flags"), dict) else {}
        #: shared flag -> the zone that alone may make it hold (the manifest's optional shared_flags)
        self.shared_owner: dict[str, str] = {}
        #: "<owner>/<flag>" -> owner, every shared flag the pack declares
        self.shared_declared: dict[str, str] = {}
        for name, spec in block.items():
            owner = spec.get("owner") if isinstance(spec, dict) else None
            if isinstance(name, str) and isinstance(owner, str):
                self.shared_owner[name] = owner
                self.shared_declared[f"{owner}/{name}"] = owner
        zid = zone.env.get("zone_id") or zone.readme_meta.get("zone_id")
        self.zone_id: str | None = zid if isinstance(zid, str) else None
        #: the established shared flags, each written "<owner>/<flag>": carried across zones by the save
        self.shared_flags: set[str] = set()
        self.rules: dict[str, dict] = {}
        self.allowed_flags: set[str] = set()
        for q in zone.quests:
            self.rules.update(q.rules)
            self.allowed_flags.update(q.flags)
        # a shared flag is written only by its owner zone: another zone's quest may not make the bare name settable
        self.allowed_flags = {f for f in self.allowed_flags
                              if self.shared_owner.get(f) in (None, self.zone_id)}
        #: a flag of a quest that may end (`Quest.until_flags`) -> every quest that declares it
        self.ending: dict[str, list[Quest]] = {}
        for f in {f for q in zone.quests if q.until_flags for f in q.flags}:
            self.ending[f] = [q for q in zone.quests if f in q.flags]
        self.exclusive = {frozenset((a, b)) for a, r in self.rules.items() for b in r.get("excludes_flags", [])}
        self.identity: dict[str, Npc] = {}
        for n in self.npcs:
            for k in (n.id, n.name, *n.aliases):
                self.identity[k] = n
        self.personas: dict[str, Persona] = {p.npc_id: p for p in zone.personas}
        self.max_cast = max([3] + [len(r.get("npc_present", [])) for r in self.rules.values()])
        self.places = extract_places(zone.readme_body)
        #: what every NPC is called, whether or not they appear to anybody: the zone's, and the pack's once it is known
        self.people = people_of([zone])
        #: what the pack's other zones are called: they exist, though not here (`join_pack`, or the shared world's to give)
        self.elsewhere: tuple[str, ...] = ()
        self.last_reply = ""
        #: every world-layer exclusive pair of the zone's pack, whatever zone declares it (`world_layer_pairs`), as
        #: `{key: {the keys it excludes}}` (`world_key`); empty until `join_pack`, and then this zone's own pairs are
        #: checked as before and the pack's on top
        self.pack_pairs: dict[tuple, set] = {}
        #: the same for the pairs of two player-scope flags of the pack (`player_layer_pairs`): in one save (or one
        #: player's layer of a shared world) they are refused second in either order too (RFC-0002 §2.4)
        self.player_pack_pairs: dict[tuple, set] = {}
        #: whether `join_pack` gave the two above (a pack may have no such pair)
        self.pack_joined = False
        #: the other zones of the pack by zone id, as `join_pack` was given them
        self.pack_worlds: dict[str, World] = {}
        #: the flags the other zones of the save hold (zone id -> the flags of its snapshot), as `SaveGame.resume`
        #: hands them over: what a pair of the pack that names another zone's world flag is checked against
        self.zone_flags: dict[str, set[str]] = {}
        #: the scope of each `<zone_id>/<flag>` reference this zone makes, as the owner zone's rule says it
        #: (`ref_scope`); filled by `join_pack` (a zone alone does not know another zone's rules)
        self.ref_scopes: dict[str, str] = {}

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
        """Move the clock on; at MAX_NUMBER it stands still, for no snapshot holds a later minute."""
        self.minute = max(self.minute, min(MAX_NUMBER, self.minute + max(0, int(minutes))))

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
        """Set the world back to what `snapshot()` returned, checked whole before anything changes (`check_snapshot`)."""
        self.check_snapshot(snapshot)
        self.seed, self.minute = snapshot["seed"], snapshot["minute"]
        self.flags, self.last_reply = set(snapshot["flags"]), snapshot["last_reply"]

    def check_snapshot(self, snapshot: dict) -> None:
        """ValueError, naming the rule, unless this world can be set back to `snapshot`: exactly the snapshot's keys, this version, this world and
        zone, integers for the seed and a minute that is not negative (and at most MAX_NUMBER), flags this zone declares, each once and no two of
        them that exclude each other (a pair that names another zone's shared flag is not the snapshot's to hold: the
        two may have been established in either order, each zone checking only when it establishes its own, so a
        snapshot is never refused for what another zone established after it), and a last reply of at most
        LAST_REPLY_CHARS characters of valid Unicode (an escaped lone surrogate decodes from JSON without complaint, and
        would fail only when the world is saved again)."""
        if not isinstance(snapshot, dict) or set(snapshot) != set(SNAPSHOT_KEYS):
            raise ValueError(f"a world snapshot has exactly the keys {list(SNAPSHOT_KEYS)}")
        if type(snapshot["version"]) is not int or snapshot["version"] != SNAPSHOT_VERSION:
            raise ValueError(f"this engine restores world snapshots of version {SNAPSHOT_VERSION}")
        if (snapshot["world_id"], snapshot["zone_id"]) != self.zone_identity():
            raise ValueError("the snapshot is of another world or zone")
        seed, minute, flags, last = snapshot["seed"], snapshot["minute"], snapshot["flags"], snapshot["last_reply"]
        if isinstance(seed, bool) or not isinstance(seed, int):
            raise ValueError("the seed must be an integer")
        if isinstance(minute, bool) or not isinstance(minute, int) or minute < 0:
            raise ValueError("the minute must be an integer that is not negative")
        if minute > MAX_NUMBER:
            raise ValueError(f"the minute must be at most {MAX_NUMBER}")
        if not isinstance(flags, list) or not all(isinstance(f, str) for f in flags) or len(set(flags)) != len(flags):
            raise ValueError("the flags must be a list of distinct names")
        local = set(flags)
        undeclared = sorted(local - self.allowed_flags)
        if undeclared:
            raise ValueError(f"this zone declares no flag {undeclared[0]!r}")
        held = sorted(sorted(pair) for pair in self.exclusive
                      if not any("/" in ref for ref in pair) and self._pair_holds(pair, local))
        if held:
            raise ValueError(f"the snapshot holds two flags that exclude each other: {' and '.join(held[0])}")
        if not isinstance(last, str) or len(last) > LAST_REPLY_CHARS:
            raise ValueError(f"the last reply must be text of at most {LAST_REPLY_CHARS} characters")
        if has_unpaired_surrogate(last):
            raise ValueError("the last reply is not valid Unicode text")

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
    def ref_is_set(self, ref: str, local: set[str] | None = None) -> bool:
        """Whether a flag reference holds: a bare name is a flag of this zone (its snapshot flags), a qualified
        `<zone_id>/<flag>` is a shared flag (the shared list carried by the save)."""
        if "/" in ref:
            return ref in self.shared_flags
        return ref in (self.flags if local is None else local)

    def _pair_holds(self, pair: frozenset, local: set[str] | None = None) -> bool:
        return all(self.ref_is_set(x, local) for x in pair)

    def rule_scope(self, flag: str) -> str:
        """The layer a flag of this zone belongs to (RFC-0003 §2.1): "world" for a flag whose `flag_rules` rule declares
        `scope: world`; "player" otherwise (the default, and every flag without a rule). Scope and sharing are two
        dimensions (RFC-0002 §2.2): a shared flag's scope is its owner zone's rule, `player` when it says none. A
        `<zone_id>/<flag>` reference is `ref_scope`'s."""
        if "/" in flag:
            return self.ref_scope(flag)
        return "world" if self.rules.get(flag, {}).get("scope") == "world" else "player"

    def ref_scope(self, ref: str) -> str:
        """The scope of a `<zone_id>/<flag>` reference: the owner zone's rule (`ref_scopes`, which `join_pack` fills),
        "player" (the default) when this World does not know the pack. A single-player game reads both scopes alike
        (RFC-0002 §2.2): the scope only says which layer a shared world holds the flag in."""
        return self.ref_scopes.get(ref, "player")

    def excludes_hold(self, flag: str, ref: str) -> bool:
        """Whether `ref`, a flag that excludes `flag` (or that `flag` excludes), holds against establishing `flag`: here
        whenever it holds (`ref_is_set`). A shared world's view of a zone asks only the layer `flag` belongs to."""
        return self.ref_is_set(ref)

    def blocked_by_exclusivity(self, flag: str) -> bool:
        """Whether establishing `flag` is refused by exclusivity: a pair of this zone whose other flag holds against it
        (`excludes_hold`), or, for a world flag, a world-layer pair of the pack (`pack_pairs`, once `join_pack` gave
        them) whose other end holds, whichever zone declares the pair: a world flag of this zone, or the shared flag it
        owns, is refused when a world flag of another zone, or a shared flag, that excludes it holds. So the second of
        two world-layer flags of two zones is refused in either order, as a shared world refuses it, and a
        single-player save never holds what a shared world would refuse to import."""
        if any(flag in pair and all(self.excludes_hold(flag, x) for x in pair - {flag}) for pair in self.exclusive):
            return True
        world = self.rule_scope(flag) == "world"
        pairs = self.pack_pairs if world else self.player_pack_pairs       # the pairs of the pack of the flag's layer
        if not pairs:
            return False
        holds = self.world_key_holds if world else self.player_key_holds
        zid = self.zone_identity()[1] or ""
        keys = [("zone", zid, flag)]
        if zid and self.shared_owner.get(flag) == zid:
            keys.append(("shared", f"{zid}/{flag}"))
        return any(holds(other) for key in keys for other in pairs.get(key, ()))

    def player_key_holds(self, key: tuple) -> bool:
        """Whether a player-layer flag (`world_key`) holds for the player of this World: in a single-player game the one
        save holds every layer, so it is `world_key_holds`."""
        return self.world_key_holds(key)

    def world_key_holds(self, key: tuple) -> bool:
        """Whether a world-layer flag (`world_key`) holds here: a shared flag in the shared list, a world flag of this
        zone in its flags, one of another zone in what the save holds of that zone (`zone_flags`)."""
        if key[0] == "shared":
            return key[1] in self.shared_flags
        if key[1] == (self.zone_identity()[1] or ""):
            return key[2] in self.flags
        return key[2] in self.zone_flags.get(key[1], ())

    def join_pack(self, zones: dict) -> None:
        """Know the world-layer pairs of the whole pack this zone belongs to (`zones`: every zone of it by zone id, as
        `zones_of_pack` gives them; this zone among them), so a commit here also refuses a world flag that a pair
        another zone declares excludes (`blocked_by_exclusivity`). ValueError when this zone is not one of them, or
        one of them is of another world (`world_id`)."""
        zid = self.zone_identity()[1] or ""
        if zid not in zones:
            raise ValueError("this zone is not a zone of that pack")
        worlds = {}
        for key, zone in zones.items():
            other = self if key == zid else World(zone)
            if other.zone_identity()[0] != self.zone_identity()[0]:
                raise ValueError("a zone of that pack is of another world")
            worlds[key] = other
        self.pack_worlds = {key: other for key, other in worlds.items() if other is not self}
        self.pack_pairs = world_layer_pairs(worlds)
        self.player_pack_pairs = player_layer_pairs(worlds)
        self.ref_scopes = ref_scopes_of(worlds)
        self.elsewhere = tuple(zone.name for key, zone in zones.items() if key != zid)
        self.people = people_of(zones.values())
        self.pack_joined = True

    def absent_names(self) -> set[str]:
        """What the NPCs who do not appear yet are called, folded (`names_of`): the id, the name and the aliases of every one
        of this zone and of the pack, as far as this world knows it (`join_pack`), who waits for a flag."""
        zones = [(self.zone.npcs, self.ref_is_set, True)]
        for zid, other in self.pack_worlds.items():
            other = copy.copy(other)              # its flags are this look's; the rest is only read
            other.flags, other.shared_flags = set(self.zone_flags.get(zid, ())), self.shared_flags
            zones.append((other.zone.npcs, other.ref_is_set, False))
        return names_absent(zones)

    def trigger_of(self, flag: str, absent=None) -> str:
        """What a flag's rule says brings it about, as far as this player may be told: "" when it says nothing, and while it names an NPC who
        does not appear yet to them. Every text that says it asks here: the requests of a turn, and what is remembered of it. The flag may be
        set all the same, and is spoken of by its name alone: it may be the very one by which they appear. `absent`: `absent_names`, for who
        asks of many flags."""
        said = self.rules.get(flag, {}).get("trigger") or ""
        return "" if said and tells_of(self.absent_names() if absent is None else absent, said) else said

    def _not_told_of(self, flag: str) -> bool:
        """Whether nobody is told of any quest that declares `flag`: each of them waits yet or has ended (`quest_open`)."""
        quests = [quest for quest in self.zone.quests if flag in quest.flags]
        return bool(quests) and not any(quest_open(self, quest) for quest in quests)

    def rule_ok(self, flag: str, cast: set[str] | None = None) -> bool:
        """`cast` = NPC ids actually on stage. None = eligibility preview (offering the flag)."""
        return self._rule_ok(flag, cast, self._not_told_of)

    def _rule_ok(self, flag, cast, not_told_of) -> bool:
        rule = self.rules.get(flag, {})
        if flag in self.ending and all(map(self.quest_ended, self.ending[flag])):
            return False
        if any(not self.ref_is_set(f) for f in rule.get("requires_flags", [])):
            return False
        if not rule.get("trigger") and not_told_of(flag):
            return False                          # nobody is told of the quest, and nothing says what would bring the flag about
        if any(self.excludes_hold(flag, f) for f in rule.get("excludes_flags", [])):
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

    @property
    def only_looked(self) -> bool:
        """Whether in the turn that is being played here the player only looks, and at nothing in particular: no flag can be
        established then (`theseed.session.looking`). It is that turn's, not the world's: who asks from elsewhere is told no."""
        return _LOOKING.get() is self

    @contextlib.contextmanager
    def looking(self, only: bool):
        """A turn, or the preview of one, on a line that only looks (`only`) or does not; what was before holds after it again."""
        before = _LOOKING.set(self if only else None)
        try:
            yield
        finally:
            _LOOKING.reset(before)

    def quest_ended(self, quest: Quest) -> bool:
        """Whether a flag that ends the quest holds (`Quest.until_flags`): no model is told of it any more, and none of
        its flags can be established."""
        return any(map(self.ref_is_set, quest.until_flags))

    def settable_flags(self) -> set[str]:
        if self.only_looked:
            return set()
        candidates = self.allowed_flags - self.flags
        untold = {f for f in candidates if not self.rules.get(f, {}).get("trigger")}
        if untold:
            for quest in self.zone.quests:
                if not untold.isdisjoint(quest.flags) and quest_open(self, quest):
                    untold.difference_update(quest.flags)
        return {f for f in candidates if not self.blocked_by_exclusivity(f) and self._rule_ok(f, None, untold.__contains__)}

    REASON_TEXT = {"only_looked": "玩家只是看看四周", "established": "已成立", "one_per_turn": "每回合限一個", "undeclared": "未宣告",
                   "conditions": "條件不符", "cast": "需要的人物不在場", "owner_only": "只有 owner 區可以寫入"}

    def check_flags_detail(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[tuple[str, str]]]:
        """(accepted, [(exact proposed value, reason code)])."""
        accepted, rejected = [], []
        for flag in proposals:
            name = flag
            if not isinstance(flag, str):
                rejected.append((flag, "undeclared"))
                continue
            if self.only_looked:
                rejected.append((flag, "only_looked"))
                continue
            if "/" in flag:                          # a qualified reference: only its owner zone may write it
                _, _, base = flag.partition("/")
                if flag in self.shared_declared and self.shared_declared[flag] == self.zone_id:
                    name = base                     # the owner writes its shared flag through its own name
                elif base in self.shared_owner:
                    rejected.append((flag, "owner_only"))
                    continue
                else:
                    rejected.append((flag, "undeclared"))
                    continue
            elif name in self.shared_owner and self.shared_owner[name] != self.zone_id:
                rejected.append((flag, "owner_only"))
                continue
            if name in self.flags:
                rejected.append((flag, "established"))
            elif accepted:
                rejected.append((flag, "one_per_turn"))
            elif name not in self.allowed_flags:
                rejected.append((flag, "undeclared"))
            elif self.blocked_by_exclusivity(name) or not self.rule_ok(name, None):
                rejected.append((flag, "conditions"))
            elif not self.rule_ok(name, cast):
                rejected.append((flag, "cast"))
            else:
                accepted.append(name)
        return accepted, rejected

    def check_flags(self, proposals: list[str], cast: set[str] | None) -> tuple[list[str], list[str]]:
        accepted, rejected = self.check_flags_detail(proposals, cast)
        return accepted, [f"{f}（{self.REASON_TEXT[r]}）" for f, r in rejected]

    def commit_flags(self, proposals: list[str], cast: set[str]) -> tuple[list[str], list[str]]:
        """Commit requires a concrete cast (NPC ids on stage this turn)."""
        accepted, rejected = self.check_flags(proposals, set(cast))
        self.flags.update(accepted)
        for f in accepted:                       # the owner writes the flag into both its snapshot and the shared list
            if self._owns(f):
                self.shared_flags.add(f"{self.zone_id}/{f}")
        return accepted, rejected

    def _owns(self, flag: str) -> bool:
        """Whether this zone is the owner of the shared flag `flag` (a zone that states no zone id owns none: a flag
        that is not shared has no owner, and None is not one)."""
        return self.zone_id is not None and self.shared_owner.get(flag) == self.zone_id


# --------------------------------------------------------------------------- the world layer of a pack

def world_key(zid: str, ref: str) -> tuple:
    """Where a world-layer flag reference of zone `zid` holds: `("shared", "<owner>/<flag>")` for a shared flag (the
    shared list), `("zone", zid, flag)` for a world flag of the zone (its own flags)."""
    return ("shared", ref) if "/" in ref else ("zone", zid, ref)


def ref_scopes_of(worlds: dict) -> dict[str, str]:
    """The scope of every shared flag of a pack as `<owner>/<flag>` -> "player" or "world": the owner zone's rule
    (`World.rule_scope`), "player" when it says none (RFC-0002 §2.2). `worlds` maps each zone id to its World."""
    out: dict[str, str] = {}
    for zid, world in worlds.items():
        for flag, owner in world.shared_owner.items():
            if owner == zid:
                out[f"{zid}/{flag}"] = world.rule_scope(flag)
    return out


def world_layer_pairs(worlds: dict) -> dict:
    """Every exclusive pair of a pack whose two flags are both of the world layer (a `scope: world` flag of the zone
    that declares the pair, its own shared flag when its rule says `scope: world`, or a `<owner>/<flag>` reference to a
    shared flag whose owner's rule says `scope: world`), whichever zone declares it, as `{key: {the keys it excludes}}`
    (`world_key`); `worlds` maps each zone id to its World. The world layer is one layer across zones: a single-player
    World (`World.join_pack`) and a shared world check it whole on every commit, and a shared world on `open` and
    `import_save`."""
    return _layer_pairs(worlds, "world")


def player_layer_pairs(worlds: dict) -> dict:
    """Every exclusive pair of a pack whose two flags are both of the player layer (`scope: player`, the default; a
    reference by its owner's scope), whichever zone declares it, keyed as `world_layer_pairs`: one player's layer is one
    layer across zones too (RFC-0003 §2.5), so a single-player World and each player of a shared world refuse the second
    of the two in either order."""
    return _layer_pairs(worlds, "player")


def _layer_pairs(worlds: dict, layer: str) -> dict:
    """The exclusive pairs of a pack whose two ends are both of `layer` ("world" or "player"), keyed by `world_key`."""
    partners: dict[tuple, set] = {}
    scopes = ref_scopes_of(worlds)
    for zid, world in worlds.items():
        for pair in world.exclusive:
            refs = sorted(pair)
            if len(refs) != 2 or not all((scopes.get(ref, "player") if "/" in ref else world.rule_scope(ref)) == layer
                                         for ref in refs):
                continue
            a, b = (world_key(zid, ref) for ref in refs)
            partners.setdefault(a, set()).add(b)
            partners.setdefault(b, set()).add(a)
    return partners


# --------------------------------------------------------------------------- NPC logic

def routine_now(npc: Npc, phases: list[Phase]) -> str | None:
    routine = npc.persona["daily_routine"]
    for p in phases:
        if p.id in routine:
            return routine[p.id]
    return None


def people_of(zones) -> tuple[str, ...]:
    """The names, ids and aliases of every NPC of some zones."""
    return tuple(dict.fromkeys(name for zone in zones for n in zone.npcs for name in (n.name, n.id, *n.aliases)))


def npc_gates(npc: Npc, world: World) -> list[str]:
    """Why an NPC may not appear: the `appears_when` flags that do not hold, each judged by `ref_is_set` (a bare name a
    flag of this zone; `<zone_id>/<flag>` a shared flag, in a shared world in the layer of its scope: RFC-0002 §2.3), and
    those that end it and hold (`Npc.until_flags`)."""
    missing = [f for f in npc.requires_flags or [] if not world.ref_is_set(f)]
    ended = [f for f in npc.until_flags if world.ref_is_set(f)]
    return ([f"appears_when 未滿足（缺 {', '.join(missing)}）"] if missing else []) \
        + ([f"appears_when 已結束（{', '.join(ended)} 已成立）"] if ended else [])


def quest_begun(world: World, quest) -> bool:
    """Whether what a quest waits for holds, as the opening card of the play API judges it: every one of its `prerequisites`
    that is a flag of the zone or a shared one, and, for one of its own flags at least, what that needs of other quests.
    Any other prerequisite is words for the reader."""
    declared = {flag for q in world.zone.quests for flag in q.flags} | set(world.shared_declared)
    return begun_by(quest, world.ref_is_set, declared)


def begun_by(quest, holds, declared) -> bool:
    """`quest_begun`, for a player for whom `holds(flag)` says what holds; `declared` are the flags a quest of the zone may name."""
    written = quest.meta.get("prerequisites")
    if any(isinstance(p, str) and p in declared and not holds(p) for p in (written if isinstance(written, list) else [])):
        return False
    needs = [rule.get("requires_flags") or [] if isinstance(rule, dict) else [] for rule in quest.rules.values()]
    return not needs or any(all(ref in quest.flags or holds(ref) for ref in need) for need in needs)


def quest_waits(world: World, quest) -> bool:
    """Whether a quest is not to be told of yet: it is not begun (`quest_begun`), or its title names an NPC, of any zone of the
    pack, who does not appear yet to this player (`World.absent_names`; a Latin name as a word: `name_in`)."""
    return not quest_begun(world, quest) or tells_of(world.absent_names(), quest.title)


def quest_open(world: World, quest) -> bool:
    """Whether a quest is told of now: it does not wait (`quest_waits`) and no flag that ends it holds (`World.quest_ended`). What
    a model is told of quests, what may be set of a flag without a trigger, and that again at the commit, all go by this."""
    return not world.quest_ended(quest) and not quest_waits(world, quest)


def names_absent(zones) -> set[str]:
    """What the NPCs who do not appear yet are called (`names_of`): of `zones`, each (its NPC cards, whether a flag as they name it
    holds, whether it is the zone it is asked for), every one whose `requires_flags` do not all hold; but no name of somebody who is
    in the zone it is asked for, for there they are known, whatever a card of theirs in another zone waits for. The one judge of it:
    for a game of one, a shared world and the play API. (Who has left was there: a quest of theirs goes on until it ends itself.)"""
    absent, there = set(), set()
    for npcs, holds, here in zones:
        for npc in npcs:
            if not all(map(holds, npc.requires_flags or ())):
                absent.update(names_of(npc))
            elif here:
                there.update(names_of(npc))
    return _NameSet(absent - there, among=there)


def speakable(world: World) -> list[Npc]:
    return [n for n in world.npcs if not npc_gates(n, world)]


def canonical_speaker(world: World, name: str) -> Npc | None:
    return world.identity.get(name)


# --------------------------------------------------------------------------- places

def opening_paragraph(body: str) -> str:
    """The opening of a zone as its README gives it (`theseed.pack.places.opening`), "" when there is none. The one rule of
    what players are shown (`/me.opening`: `opening_text`), of what a model is told of it and of the names it makes known
    (`offered_choices`)."""
    return opening(body)[0]


#: the most of a zone's opening a player is shown, in characters
OPENING_CHARS = 600


def opening_text(body: str, limit: int) -> str:
    """The opening of a zone as players read it: the text of `opening_paragraph` without what marks it up, at most `limit` characters;
    "" when a README has none, for any other paragraph may be the author's to the author."""
    text = "".join(ch for ch in opening_as_read(body).strip() if ch.isprintable())
    return text if len(text) <= limit else text[:limit - 1] + "…"


#: words for a place that is there only when an author wrote of it: what is hidden, below or locked away. Not a cave or a
#: harbour, which an author may have called by another word: those are for the rules alone (23)
_PLACE_WORDS = re.compile("[暗密]門|[暗密]道|密室|地[窖窟]|[酒油冰]窖|窖口|地下(?:室|道|通道)|藏寶[室庫]|寶庫|祕密(?:房間|通道)")
_SIMPLIFIED = str.maketrans("门宝库秘", "門寶庫祕")


def unwritten_places(said: str, written: str, turns=()) -> list[str]:
    """The words for a place in a player's line that nothing `written` for the turn holds (what the request says, the texts
    of the zone's places), nor the `turns` before, each (the player's line, what was told): there only where the text spoke
    of it before the player did, for 「你沒有看到地窖」 is no cellar. At most MAX_RELATED_PLACES. By a list of words
    (_PLACE_WORDS), so a place that is not in it is left to the rules; one that is in it and was meant otherwise costs
    nothing: it is only not to be there."""
    line, known = _plain(said).translate(_SIMPLIFIED), _plain(written).translate(_SIMPLIFIED)
    words = [word for word in dict.fromkeys(m[0] for m in _PLACE_WORDS.finditer(line)) if word not in known]
    by_player: set[str] = set()
    for asked, told in turns if words else ():
        asked, told = _plain(asked).translate(_SIMPLIFIED), _plain(told).translate(_SIMPLIFIED)
        by_player |= {word for word in words if word in asked}
        words = [word for word in words if word in by_player or word not in told]
    return words[:MAX_RELATED_PLACES]


#: how many places a request describes
MAX_RELATED_PLACES = 3
#: what the end of a place's name says of no place in particular: `野外區域` is not what 「這個區域」 means
GENERAL_ENDS = frozenset(("區域 地區 地方 地點 地帶 一帶 附近 周圍 範圍 外圍 內部 中心 門口 入口 出口 裡面 外面 前面 後面 上面 下面 旁邊 對面 "
                          "深處 盡頭 角落 樓層 樓上 樓下 一樓 二樓 三樓").split())
#: two characters that are a word of their own, and mean no place by the second: 「在場的人」, 「回家」, 「令牌」
SET_PHRASES = frozenset(("在場 上場 下場 到場 進場 出場 現場 當場 到底 回家 在家 上樓 下樓 上台 下台 上山 下山 上課 下課 上船 下船 "
                         "森林 醫院 學院 法院 戲院 令牌 盾牌 打牌 洗牌 出牌 紙牌 身子 日子 樣子 孩子 妻子 房子").split())
#: characters at the end of a place's name that end too many other words (「在地上」, 「進門」, 「路上」) to mean the place alone
_COMMON_CORES = "區點處所地邊口門路道面頭上下裡外"
#: the same character written another way
_VARIANTS = str.maketrans("臺檯裏峯牀羣巖舘滙綫麪", "台台裡峰床群岩館匯線麵")
#: what a noun's own character may be followed by where the word ends with it: 「木牌看看」 names a 牌, 「牌價」 does not
_WORD_ENDS = r"(?=$|[^\w]|[_的上下裡里內外前後旁邊那這是有在和跟與還或了嗎呢吧啊看瞧去走說寫問])"
#: a word that points at one thing, before it (up to four characters of what kind it is between them)
_ONE_THING = r"[這那哪一某每][座塊間家條棵口面片個處道扇棟張根堵尊匹艘輛](?:[^\W\d_]){0,4}?"
_THERE = r"[去到回往進在向看過下上](?:[那這])?"          # ... or that the player goes there, or is, or looks at it
_AT_FIRST = r"(?:(?<![\w])(?=.[裡里上邊旁]))"            # ... or the line, or a part of it, begins with it: 「井裡有什麼」
#: where the text of a place is taken apart into the things it speaks of
_APART = re.compile(r"[^\w]+|[的了是在有和與及或到從由被把都也就]")


def _plain(text: str) -> str:
    return unicodedata.normalize("NFKC", text).casefold().translate(_VARIANTS)


def _common_run(name: str, said: str) -> str:
    """The longest run of characters of `name` that `said` holds too, the first of the longest."""
    best, i = "", 0
    while i + len(best) < len(name):              # only a longer one than the best so far is looked for
        while i + len(best) < len(name) and name[i:i + len(best) + 1] in said:
            best = name[i:i + len(best) + 1]
        i += 1
    return best


@functools.lru_cache(maxsize=512)
def _one_character(core: str, bare: bool) -> re.Pattern:
    """How a line means a place by the one character that says what it is (`_parts`); `bare`: of a name that is that
    character and a 子 or 兒."""
    core = re.escape(core)
    return re.compile(rf"[^\W\d_]?{core}{_WORD_ENDS}" if bare else
                      rf"{core}[子兒]|(?:{_ONE_THING}|{_THERE}|{_AT_FIRST}){core}{_WORD_ENDS}")


def _found(part: str, said: str, most: int = 3):
    """Where `said` holds `part`, the first `most` times (a line may say one thing a thousand times)."""
    at = said.find(part)
    while at >= 0 and most > 0:
        yield at, at + len(part)
        at, most = said.find(part, at + 1), most - 1


def _parts(name: str, said: str, *, one: bool = True):
    """Where a line means a place without its whole name, as (start, end), the surest first. By the letters alone, so an
    author can tell beforehand. Of a name in Latin letters, its last word. Of any other: three characters in a row, or the
    last two (what kind of place it is: `草原` of `蘆花草原`), neither across a 的 nor said of any place (GENERAL_ENDS); and,
    with `one`, the one character that says what it is, its last without a 子 or 兒, where a word ends with it: said with
    子 or 兒 (`牌子` for `木牌`), of a name that has one (「木牌」 for `牌子`), pointed at (「那座橋」 for `舊石橋`), gone to
    (「去田裡」 for `菜田`) or first in the line (「井裡」), but in no word of its own (SET_PHRASES). It is the letters that
    agree, not the sense, which is why a request says which they were."""
    if re.search("[a-z]", name):
        last = re.findall(r"[a-z0-9']+", name)[-1]
        if len(last) >= 3:
            yield from (m.span() for m in itertools.islice(re.finditer(rf"\b{re.escape(last)}\b", said), 3))
        return
    pieces = [piece for piece in name.split("的") if piece] or [name]
    for run in {_common_run(piece, said): None for piece in pieces}:
        if len(run) >= 3 and run[1:] not in GENERAL_ENDS:
            yield from _found(run, said)
    end = pieces[-1][-2:]
    if len(name) > 2 and len(end) == 2 and end not in GENERAL_ENDS and end not in SET_PHRASES:
        yield from _found(end, said)
    bare = len(name) == 2 and name[-1] in "子兒"
    core = name[0] if bare else name[-1]
    if not one or core not in said or not core.isalpha() or core.isascii() or core in _COMMON_CORES \
            or len(end) == 2 and end in GENERAL_ENDS:
        return
    for m in itertools.islice(_one_character(core, bare).finditer(said), 3):
        if m[0][-2:] not in SET_PHRASES:
            at = m.start() + m[0].rindex(core)
            yield max(m.start(), at - bare), min(m.end(), at + 1 + (m[0][-1] in "子兒" and not bare))


#: words that are in the text of many a place and in many a line, and mean no place in either
_COMMON_WORDS = re.compile("玩家|你|我|他|她|它|自己|大家|有人|別人|左[邊側右]|右[邊側]|兩[邊側]|[前後裡外上下]面|[東西南北]邊|旁邊|中間|這[裡邊個些]|那[裡邊個些]|哪[裡邊個些]|"
                           "今[天晚]|明天|昨[天晚]|現在|早上|晚上|白天|夜裡|時候|有時|平常|東西|事情|地方|什麼|怎麼|可以|不能|沒有|所有|其他|附近|四周|走[進出上下過來去到]|[進出回過上下起][來去]|[看聽找遇]得?[見到]|坐[下在]|一起|一樣|一[些點個]|不同")
#: where a line says it goes, or asks where something is: the words of a place's text are looked for there alone when they
#: are but two characters, for two characters agree by chance
_GOING = re.compile(r"[去到回往進找逛看](?:[那這][座塊間家條棵口面片個處道扇棟張尊艘]?)?(?=(?P<there>[^\W_]{2,12}))")
_WHERE = re.compile(r"(?P<there>[^\W_]{2,12}?)(?:在哪|怎麼走|怎麼去)")


#: an amount or a price in words: `一百元`, `三十萬`, `五百枚銀幣`
_AMOUNT = re.compile("[零〇一二兩三四五六七八九十百千萬億半幾數]+[多餘]?[枚元塊文兩錢個張瓶份次天夜人名位隻條把步里尺斤]?(?:[金銀銅]?[幣錢]|[金銀銅])?")
#: ... with what is counted out: `十枚銅板`, `十個麵包` (not `七夜橋`, `百步石階`; and `五文宮廣場` has too much after it for one)
_COUNTED = re.compile("(?<![零〇一二兩三四五六七八九十百千萬億半幾數])[零〇一二兩三四五六七八九十百千萬億半幾數]+[多餘]?(?:[枚元塊文個張瓶份隻條把]|[金銀銅]?[幣錢])")


def _mean_something(words: str) -> bool:
    return not (re.search("[0-9a-z]", words) or words in GENERAL_ENDS or words in SET_PHRASES or _COMMON_WORDS.search(words)
                or _AMOUNT.fullmatch(words) or (m := _COUNTED.search(words)) and len(words) - len(m[0]) < 3)


def _things(text: str) -> list[str]:
    """What the text of a place speaks of, as runs of two characters and more without a mark or a small word between them:
    `傳送門廣場、工匠工坊` are two."""
    return [thing[:40] for thing in dict.fromkeys(_APART.split(text)) if len(thing) > 1]


def _spoken_of(thing: str, line: str, going: list[tuple[str, int]], asked: list[tuple[str, int]]):
    """Where a line speaks of a thing in the text of a place, as (start, end), once: three characters in a row that both have,
    anywhere; two where the line says it goes or asks where (_GOING, _WHERE), when they are all of the thing or its last two
    (`酒館` of `冒險者酒館`). Never words that mean nothing in particular (_COMMON_WORDS), nor a price, a number or a word in
    Latin letters (`100 Gold`)."""
    run = _common_run(thing, line)
    if len(run) > 2:
        at = line.find(run)
        if any(m.start() < at <= m.end() for m in _COUNTED.finditer(line)):
            return                                # what is left of an amount, or of a name that begins like one, is no name
        if _mean_something(run):
            yield at, at + len(run)
            return
    end = thing[-2:]
    if len(thing) > 12 or not _mean_something(end) or not _mean_something(thing):
        return
    for there, at in going:
        if there.startswith(end):
            yield at, at + 2
            return
    for there, at in asked:
        if there.endswith(end):
            yield at + len(there) - 2, at + len(there)
            return


def places_named(places: dict[str, str], said: str, recent: str = "", people=()) -> list[tuple[str, str]]:
    """The places a turn is about, at most MAX_RELATED_PLACES, in the order the author wrote them, each as (its name, the
    player's words that agreed with a part of it, "" when it is named whole): those the player's line `said` names whole,
    longest first, then those it means by a part (`_parts`), then those the text `recent` names whole, one of which has
    its place kept from the parts. What the line says beside those names is looked for in the text of the other places
    (`_spoken_of`): what an author wrote of is there, though it is no place of the list. The names of `people` count for
    nothing in a text, whoever they are, so a request says no more of one who does not appear yet than of a name nobody
    has. Of two places that the same words may mean
    the one of whose name more is said is taken (`鐵匠鋪後院`, not `鐵匠鋪`, where the line holds both; `西邊草原` for 「西邊的
    草原」); two that are meant equally are both given, for their texts tell them apart. Full and half width, case and the
    other way to write a character (臺, 台) are one."""
    line, late = _plain(said), _plain(recent)
    folded = {name: _plain(name) for name in places}

    def best(entries) -> dict[str, str]:
        """The places of the entries (what they rank by, name, start, end), each once, by the words it is meant by best."""
        out: dict[str, str] = {}
        taken: list[tuple] = []
        for rank, _, name, start, end in sorted(entries):
            if name in out or any(start < e and s < end and other != rank for other, s, e in taken):
                continue                          # these words said another place better: by other words it may be meant yet
            taken.append((rank, start, end))
            out[name] = "" if rank[0] == 0 else line[start:end]
            if len(out) == MAX_RELATED_PLACES:
                break
        return out
    entries = []
    for order, (name, own) in enumerate(folded.items()):
        latin = re.search("[a-z]", own)
        whole = [m.span() for m in re.finditer(rf"\b{re.escape(own)}\b", line)] if latin else list(_found(own, line, 8))
        entries += [((0, -len(own), 0), order, name, *span) for span in whole]
        if not whole:
            entries += [((1, start - end, -len(set(own) & set(line))), order, name, start, end)
                        for start, end in _parts(own, line)]
    out = best(entries)
    now = [name for name, own in folded.items() if own in late and name not in out]
    if now and len(out) == MAX_RELATED_PLACES and list(out.values())[-1]:
        del out[list(out)[-1]]
    room = MAX_RELATED_PLACES - len(out) - bool(now)
    if room > 0 and line.strip():
        rest = line                               # what the names have said already, set aside
        for word in {called or folded[name] for name, called in out.items()}:
            rest = rest.replace(word, "\n" * len(word))
        going = [(m["there"], m.start("there")) for m in itertools.islice(_GOING.finditer(rest), 8)]
        asked = [(m["there"], m.start("there")) for m in itertools.islice(_WHERE.finditer(rest), 8)]
        nobody = re.compile("|".join(re.escape(_plain(name)) for name in sorted(people, key=len, reverse=True) if name) or r"(?!)")
        spoken = best(((2, start - end, 0), order, name, start, end) for order, (name, text) in enumerate(places.items())
                      if name not in out for thing in _things(nobody.sub("，", _plain(text)))
                      for start, end in _spoken_of(thing, rest, going, asked))
        out.update(list(spoken.items())[:room])
        now = [name for name in now if name not in out]
    out.update((name, "") for name in now[:MAX_RELATED_PLACES - len(out)])
    return [(name, out[name]) for name in places if name in out]


_DIGITS = {ch: n for n, ch in enumerate("零一二三四五六七八九")} | {"〇": 0, "兩": 2, "两": 2}
_ORDINAL = r"第([0-9]{1,4}|[零〇一二兩两三四五六七八九十百]{1,7})([層层區区])"
#: a zone by its number, where a line says it goes there or asks of it (`我要去第 2 層`, `第二層怎麼走`): not the second
#: shelf (`書架第二層`, `第二層的抽屜`), nor a floor of a house (`旅館的第二層`, `第二層樓`, `爬上第二層`)
_ORDINAL_SAID = re.compile(rf"(?:(?<![^\W_])|(?<=[去到回往向從在問於是和跟])|(?<=(?<![爬放搬擺踏跳掛疊蓋走])[上下])){_ORDINAL}(?![樓楼]|的?(?:抽屜|抽屉|架|櫃|柜|格|書|书|房|箱|床|窗|台階|台阶|階|阶))")


def _number(text: str) -> int:
    """A number as a zone's name or a player writes it: `045`, `四十五`, `一百零二`, `二一`."""
    if text.isdecimal():
        return int(text)
    if not set(text) & set("十百"):
        return int("".join(str(_DIGITS[ch]) for ch in text))
    total, digit = 0, None
    for ch in text:
        if ch in "十百":
            total += (1 if digit is None else digit) * (10 if ch == "十" else 100)
            digit = 0
        else:
            digit = _DIGITS[ch]
    return total + (digit or 0)


def _ordinals(text: str, pattern=re.compile(_ORDINAL)) -> dict[tuple[str, int], str]:
    """(層 or 區, the number) -> the words, of every `第 N 層` / `第 N 區` of a text without its spaces."""
    return {("層" if m[2] in "層层" else "區", _number(m[1])): m[0] for m in pattern.finditer(text)}


#: where a line goes, at its end or before a mark: what may be half of a zone's name (`我要回渡口鎮`)
_GOING_THERE = re.compile(r"(?:回到|回去|去到|前往|[去回到往])(?P<there>[^\W_]{2,20})(?=$|[^\w])")


def zones_meant(names, here: str, said: str, places=(), text: str = "") -> list[str]:
    """Which other zones a player's line names, as the player wrote them: `names` are what those are called, `here` what
    this one is, `places` the names of its places and `text` its README. A zone is named by its whole name, by its whole name
    after its number (`松林與石橋` of `第 33 層：松林與石橋`), with or without what it has in brackets at its end, or by its
    number (`第33層`, `第三十三層`: spaces and leading zeros count for nothing). By one of the names it is made of (`石橋`) only
    where the line goes there and says no more, never by a piece anywhere, which may be anything (`70`, `竹林`). None that
    is a name of this zone or in one of a place here, nor a name that is written of here: what is here is not elsewhere."""
    line, own, local = (re.sub(r"\s+", "", _plain(some)) for some in (said, "\n".join((here, *places)), text))
    asked, mine, found = _ordinals(line, _ORDINAL_SAID), _ordinals(own), []
    bound = {m["there"] for m in itertools.islice(_GOING_THERE.finditer(line), 4)}

    def elsewhere(part: str) -> bool:
        return len(part) > 1 and part not in GENERAL_ENDS and part not in own and part not in local \
            and not part.isdecimal() and not re.fullmatch(_ORDINAL, part)
    for name in names:
        plain = _plain(name)
        whole = re.sub(r"\s+", "", plain)
        found += [asked[number] for number in _ordinals(whole) if number in asked and number not in mine]
        titled = re.sub(rf"^{_ORDINAL}[^\w]*", "", whole)
        bare = re.sub(r"\([^()]*\)$", "", titled)
        for part in filter(elsewhere, dict.fromkeys((whole, titled, bare))):
            if part.isascii():
                part = plain.strip()              # (letters have spaces between their words)
                if re.search(rf"\b{re.escape(part)}\b", _plain(said)):
                    found.append(part)
            elif part in line:
                found.append(part)
        found += [half for half in re.split(r"[^\w]+|[與及]", bare) if half in bound and not half.isascii() and elsewhere(half)]
    found = list(dict.fromkeys(found))
    return [part for part in found if not any(part != other and part in other for other in found)][:MAX_RELATED_PLACES]
