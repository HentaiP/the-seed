"""What a turn writes into NPC memory, and what the writer gets back from it: the engine's rules, in one place.

Recording (`turn_events`), for every NPC of the validated cast whose tier keeps memory, when a turn commits:

* `witnessed`, kind "flag" when the turn established a flag (importance IMPORTANCE_FLAG), else "scene" (IMPORTANCE_SPOKE
  when the NPC spoke, IMPORTANCE_SILENT when it did not): only what the engine itself confirmed, `engine_facts`: when
  (the clock's day and phase), where (the zone), who was on stage (the validated cast) and each flag the turn
  established, with the trigger its quest file declares (the pack author's text). Never a planner's beat, a narration
  or a line a model wrote;
* `narrated`, kind "scene": what the model wrote about the scene, the validated plan's beat (without a plan, the
  narration, cut at SCENE_CHARS), at most NARRATED_MAX_IMPORTANCE (IMPORTANCE_NARRATED_FLAG when a flag was established,
  else IMPORTANCE_NARRATED_SPOKE or IMPORTANCE_NARRATED_SILENT); and kind "said": its own lines (IMPORTANCE_SAID). Both
  are prose a model wrote: recalled as 「敘事」, never consolidated into a fact;
* `told`, kind "utterance": "玩家說：「…」" for the player's input (IMPORTANCE_TOLD_NAMED when it names the NPC, else
  IMPORTANCE_TOLD) and "<name>說：「…」" for every line another NPC of the scene spoke (IMPORTANCE_TOLD).

Importance comes from these rules alone, never from a model. A narrated or told candidate that repeats what was recalled
into this turn's request (`theseed.memory.is_echo`) is recorded with `recalled: true`: kept for the record, never recalled
again (what the engine confirmed is no echo of anything).

Recall (`recall_text`, `memory_block`): the query is the player's input, the validated beat and the names on stage; each
NPC on stage that keeps memory gets one block, its core impressions and recalled memories as one-line JSON values, each
labelled with where it came from ("有人說過" for what someone said, "敘事" for what a model narrated). The planner never
sees any of it. In a shared world the core impressions of a block are the player's own and the world's, half of the room
each (`theseed.memory.core_for_request`), and what the player's own memory of a turn says is not said again by the
world's (RFC-0003 §2.3).
"""

from __future__ import annotations

from theseed.core.ids import NAME_RE
from theseed.core.text import dump_json, has_visible_text, name_in, report_text, safe_line
from theseed.memory import MAX_TEXT_CHARS, SPOKEN, MemoryEvent, TierPolicy, is_echo
from theseed.memory.events import MAX_ACTORS, MAX_FLAGS, NARRATED_MAX_IMPORTANCE
from theseed.memory.stores import _is_zone_id
from theseed.world.state import World, canonical_speaker, phase_at

from .gate import engine_beat
from .speech import clean_line

IMPORTANCE_FLAG = 8          # the NPC saw the engine establish a world flag
IMPORTANCE_SPOKE = 4         # on stage, and it spoke
IMPORTANCE_SILENT = 2        # on stage, silent
IMPORTANCE_NARRATED_FLAG = NARRATED_MAX_IMPORTANCE     # what was narrated of a turn that established a flag
IMPORTANCE_NARRATED_SPOKE = 3                          # ... of a turn it spoke in
IMPORTANCE_NARRATED_SILENT = 2                         # ... of a turn it was silent in
IMPORTANCE_SAID = 3          # its own words (narrated: a model wrote them)
IMPORTANCE_TOLD_NAMED = 4    # the player's words, when they name it
IMPORTANCE_TOLD = 3          # words it heard
SCENE_CHARS = 200            # how much of the narration a scene keeps without a plan
CORE_PROMPT_CHARS = 1200     # how much of the core impressions a block carries


def vendor_warnings(policy: TierPolicy, zones) -> list[str]:
    """Check the active store's policy, which may override both the pack and the host's tiers."""
    return [f"VENDOR {safe_line(npc_id)} keeps no memory: give it a zone_id that can name a memory directory"
            for npc_id in sorted({npc.id for zone in zones for npc in zone.npcs})
            if policy.rule(npc_id).zone_scoped and not _is_zone_id(policy.zone_of(npc_id))]


def _text(value: str) -> str | None:
    """`value` as one line a reader sees, cut to fit an event; None when nothing visible is left."""
    text = report_text(value)
    if not has_visible_text(text):
        return None
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS - 1] + "…"


def _names(npc) -> tuple[str, ...]:
    return (npc.id, npc.name, *npc.aliases)


def _trigger(world: World, flag: str) -> str | None:
    """The trigger the quest file of `flag` declares, None without one: as it was told when the turn set the flag (`World.brought`)."""
    trigger = world.brought[flag] if flag in world.brought else world.trigger_of(flag)
    return trigger if isinstance(trigger, str) and trigger.strip() else None


def engine_facts(world: World, *, minute: int, cast: set[str], flags: list[str], public: bool = False) -> str:
    """What the engine itself confirmed of a committed turn, as one line: when (the day and phase of `minute`), where (the
    zone), who was on stage (the player and the validated cast, by their card names) and each flag it established, by its
    id with the trigger its quest file declares. A `public` one (RFC-0003 §2.3) is read by players who were not there:
    the player is 一位玩家 in it, and a flag its id alone. Nothing a model wrote is in it."""
    by_id = {n.id: n for n in world.npcs}
    names = "、".join(["一位玩家" if public else "玩家"] + [by_id[i].name for i in sorted(cast) if i in by_id])
    text = f"{time_label(world, minute)}，{world.zone.name}：在場的有{names}。"
    for flag in flags:
        trigger = None if public else _trigger(world, flag)
        text += f"引擎確認成立：{flag}" + (f"（{trigger}）" if trigger else "") + "。"
    return text


def appears_to_some(world: World, npc) -> bool:
    """Whether an NPC appears to some players alone: its `appears_when` names, to begin or to end it, a `player` scope
    flag (a personal flag of its zone, or a `<zone_id>/<flag>` whose owner's rule is `scope: player`, the default). Such an NPC is never named in
    public content (RFC-0003 §2.3): another player could not have met it."""
    return any(world.rule_scope(flag) != "world" for flag in (*npc.waits_for, *npc.until_flags))


def turn_events(world: World, *, turn: int, minute: int, cast: set[str], records, player_input: str, plan: dict | None,
                scene: dict, flags: list[str], recalled: dict[str, list[tuple[str, str | None]]], audience: str | None = None,
                minute_of=None) -> list[MemoryEvent]:
    """The events a committed turn records (see the module docstring). `cast` is the validated cast (NPC ids),
    `records(npc_id)` the tier rule, `scene` the writer's accepted object, `flags` what the turn established and
    `recalled` what each NPC (by id) recalled into this turn's request, each text with who said it (`speaker_of`; the echo guard). `audience` (RFC-0003) is the turn's
    player (`player:<id>`): with it every event gets its audience: the engine-confirmed public scene and a world-scope
    flag (a shared flag or a rule that says scope: world) are `world` memories (every player's turns recall them),
    everything else (a personal flag, what was narrated, what the player or another NPC said) is the player's alone.
    A turn that established flags of both scopes writes two `witnessed` events, split by content (RFC-0003 §2.3): one
    whose engine facts list the world flags alone (`world`), one whose facts list the personal flags alone (the
    player's); no event ever holds content of two audiences. A `world` event holds the public facts alone (the
    whitelist of §2.3): the NPCs on stage that appear to every player (`appears_to_some` is false) and each world
    flag's id without its trigger. An NPC that appears to some players alone records its own witnessed event as the
    player's, and the engine facts the public event leaves out (that NPC on stage, a trigger) go into a witnessed event
    of the player's beside it, for every NPC that recorded the public one.
    Without it (a single-player session) events are written without an audience, as they always were: one `witnessed`
    event lists every flag. `minute_of(npc_id)` is the clock a memory of that NPC is timed by (RFC-0002 §2.8: a
    VENDOR's by its zone's `minute`, a shared memory's by the save's `elapsed_minutes`); without it every event is
    timed by `minute` (the zone's clock)."""
    by_id = {n.id: n for n in world.npcs}
    spoken: dict[str, list[str]] = {}
    for entry in scene.get("dialogue") or []:
        npc = canonical_speaker(world, entry.get("speaker")) if isinstance(entry.get("speaker"), str) else None
        line = clean_line(entry.get("line", "")) if isinstance(entry.get("line"), str) else ""
        if npc is not None and has_visible_text(line):
            spoken.setdefault(npc.id, []).append(line)
    narrated = plan.get("beat", "") if plan and not engine_beat(plan.get("beat")) else report_text(scene.get("narration", ""))[:SCENE_CHARS]
    public_cast = {i for i in cast if i in by_id and not appears_to_some(world, by_id[i])}
    player = _text(f"玩家說：「{player_input}」")
    out: list[MemoryEvent] = []
    if audience is None:                           # a single-player session: one event lists every flag
        witnessed_flags = [(None, flags)] if flags else []
    else:                                          # by content: the world flags' event, then the personal flags' event
        world_flags = [f for f in flags if world.rule_scope(f) == "world"]
        personal = [f for f in flags if world.rule_scope(f) != "world"]
        witnessed_flags = [(visible, part) for visible, part in (("world", world_flags), (None, personal)) if part]

    def add(npc_id: str, origin: str, kind: str, text: str | None, importance: int, actors: tuple[str, ...],
            established: tuple[str, ...] = (), visible_to: str | None = None) -> None:
        if text is None or not NAME_RE.fullmatch(npc_id):
            return
        # what the engine confirmed echoes nothing; and what one NPC recalled is no memory of another's, whose `我`
        # is another, nor is what one said an echo of what another did, whatever they are called
        heard = [said for said, who in recalled.get(npc_id, ()) if kind not in SPOKEN or who is not None and who == actors[0]]
        echo = origin != "witnessed" and is_echo(text, heard)
        shown = None if audience is None else ("world" if visible_to == "world" else audience)
        when = minute if minute_of is None else minute_of(npc_id)
        out.append(MemoryEvent(npc_id, when, turn, origin, kind, text, actors=actors[:MAX_ACTORS], flags=established,
                               importance=importance, recalled=echo, audience=shown))

    for npc_id in sorted(cast):
        npc = by_id.get(npc_id)
        if npc is None or not records(npc_id):
            continue
        confirmed = _text(engine_facts(world, minute=minute, cast=cast, flags=flags))

        def facts(part: list[str], public: bool) -> str | None:
            if not public:
                return confirmed if part is flags else _text(engine_facts(world, minute=minute, cast=cast, flags=part))
            return _text(engine_facts(world, minute=minute, cast=public_cast, flags=part, public=True))

        mine = spoken.get(npc_id, [])
        # RFC-0003 §2.3: an NPC some players alone meet keeps what it witnessed as the player's; another's public event
        # holds the public facts, and what they leave out goes into an event of the player's beside it
        public = audience is not None and npc_id in public_cast

        def witnessed(kind: str, part: list[str], importance: int, visible: str | None) -> None:
            if visible != "world" or audience is None:
                add(npc_id, "witnessed", kind, facts(part, False), importance, ("player", *sorted(cast)),
                    tuple(part[:MAX_FLAGS]))
                return
            if public:
                add(npc_id, "witnessed", kind, facts(part, True), importance, ("player", *sorted(public_cast)),
                    tuple(part[:MAX_FLAGS]), visible_to="world")
                if public_cast >= cast & by_id.keys() and not any(_trigger(world, flag) for flag in part):
                    return                        # it left nothing out
            add(npc_id, "witnessed", kind, facts(part, False), importance, ("player", *sorted(cast)),
                tuple(part[:MAX_FLAGS]))

        if flags:
            for visible, part in witnessed_flags:
                witnessed("flag", part, IMPORTANCE_FLAG, visible)
            add(npc_id, "narrated", "scene", _text(narrated), IMPORTANCE_NARRATED_FLAG, ("player", *sorted(cast)))
        else:
            witnessed("scene", [], IMPORTANCE_SPOKE if mine else IMPORTANCE_SILENT, "world")
            add(npc_id, "narrated", "scene", _text(narrated),
                IMPORTANCE_NARRATED_SPOKE if mine else IMPORTANCE_NARRATED_SILENT, ("player", *sorted(cast)))
        if mine:
            add(npc_id, "narrated", "said", _text("我說：" + "".join(f"「{line}」" for line in mine)), IMPORTANCE_SAID,
                (npc_id,))
        named = any(name_in(name, player_input) for name in _names(npc))
        add(npc_id, "told", "utterance", player, IMPORTANCE_TOLD_NAMED if named else IMPORTANCE_TOLD, ("player", npc_id))
        for other, lines in sorted(spoken.items()):
            if other != npc_id and other in by_id:
                add(npc_id, "told", "utterance", _text(f"{by_id[other].name}說：" + "".join(f"「{l}」" for l in lines)),
                    IMPORTANCE_TOLD, (other, npc_id))
    return out


def speaker_of(event: MemoryEvent) -> str | None:
    """The id of who says what an event holds: an NPC's, or `player`; None when the event is of nobody's words, or does not tell."""
    return event.actors[0] if event.kind in SPOKEN and event.actors else None


def recall_text(player_input: str, plan: dict | None, names: list[str]) -> str:
    """What a recall looks for: the player's input, the validated beat (with a plan) and the names on stage."""
    parts = [player_input]
    if plan and not engine_beat(plan.get("beat")):
        parts.append(str(plan.get("beat", "")))
    parts += names
    return " ".join(p for p in parts if p)


def time_label(world: World, minute: int) -> str:
    """When a memory happened, as the clock text says it: the day and the phase."""
    phase, _, cycle = phase_at(world.phases, minute)
    return f"第 {cycle + 1} 輪・{phase.name}"


def core_in_prompt(core: str) -> str:
    """What a writer request carries of an NPC's core impressions: its first CORE_PROMPT_CHARS characters. What the
    recall leaves out because the core already says it is judged on this, never on the whole file."""
    return core.strip()[:CORE_PROMPT_CHARS]


def memory_block(world: World, npc, core: str, recalled: list) -> str:
    """One NPC's memory for the writer: delimiters with its validated ASCII id, then one-line JSON values only (its
    name, its core impressions, every recalled memory with where it came from and when), so no remembered text can start
    a line, close the block or open a section."""
    return _memory_block(world, npc, core, recalled, False)


def _memory_block(world: World, npc, core: str, recalled: list, elapsed: bool) -> str:
    if not NAME_RE.fullmatch(npc.id):
        raise ValueError(f"NPC id {npc.id!r} is not a valid name")
    lines = [f"===== memory: {npc.id} =====", dump_json({"npc_id": npc.id, "name": npc.name})]
    core = core_in_prompt(core)
    if core:
        lines.append(dump_json({"核心印象": core}))
    for item in recalled:
        minute = item.event.world_minute
        when = f"存檔累計第 {minute} 分鐘" if elapsed else time_label(world, minute)
        lines.append(dump_json({"來源": item.layer, "時間": when, "內容": item.text}))
    lines.append(f"===== /memory: {npc.id} =====")
    return "\n".join(lines)
