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
sees any of it.
"""

from __future__ import annotations

from theseed.core.ids import NAME_RE
from theseed.core.text import dump_json, has_visible_text, report_text
from theseed.memory import MAX_TEXT_CHARS, MemoryEvent, is_echo
from theseed.memory.events import MAX_ACTORS, MAX_FLAGS, NARRATED_MAX_IMPORTANCE
from theseed.world.state import World, canonical_speaker, phase_at

from .gate import clean_line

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


def _text(value: str) -> str | None:
    """`value` as one line a reader sees, cut to fit an event; None when nothing visible is left."""
    text = report_text(value)
    if not has_visible_text(text):
        return None
    return text if len(text) <= MAX_TEXT_CHARS else text[:MAX_TEXT_CHARS - 1] + "…"


def _names(npc) -> tuple[str, ...]:
    return (npc.id, npc.name, *npc.aliases)


def engine_facts(world: World, *, minute: int, cast: set[str], flags: list[str]) -> str:
    """What the engine itself confirmed of a committed turn, as one line: when (the day and phase of `minute`), where (the
    zone), who was on stage (the player and the validated cast, by their card names) and each flag it established, by its
    id with the trigger its quest file declares. Nothing a model wrote is in it."""
    by_id = {n.id: n for n in world.npcs}
    names = "、".join(["玩家"] + [by_id[i].name for i in sorted(cast) if i in by_id])
    text = f"{time_label(world, minute)}，{world.zone.name}：在場的有{names}。"
    for flag in flags:
        trigger = world.rules.get(flag, {}).get("trigger")
        text += f"引擎確認成立：{flag}" + (f"（{trigger}）" if isinstance(trigger, str) and trigger.strip() else "") + "。"
    return text


def turn_events(world: World, *, turn: int, minute: int, cast: set[str], records, player_input: str, plan: dict | None,
                scene: dict, flags: list[str], recalled: list[str]) -> list[MemoryEvent]:
    """The events a committed turn records (see the module docstring). `cast` is the validated cast (NPC ids),
    `records(npc_id)` the tier rule, `scene` the writer's accepted object, `flags` what the turn established and
    `recalled` the texts recalled into this turn's request (the echo guard)."""
    by_id = {n.id: n for n in world.npcs}
    spoken: dict[str, list[str]] = {}
    for entry in scene.get("dialogue") or []:
        npc = canonical_speaker(world, entry.get("speaker")) if isinstance(entry.get("speaker"), str) else None
        line = clean_line(entry.get("line", "")) if isinstance(entry.get("line"), str) else ""
        if npc is not None and has_visible_text(line):
            spoken.setdefault(npc.id, []).append(line)
    narrated = plan.get("beat", "") if plan else report_text(scene.get("narration", ""))[:SCENE_CHARS]
    confirmed = _text(engine_facts(world, minute=minute, cast=cast, flags=flags))
    player = _text(f"玩家說：「{player_input}」")
    out: list[MemoryEvent] = []

    def add(npc_id: str, origin: str, kind: str, text: str | None, importance: int, actors: tuple[str, ...],
            established: tuple[str, ...] = ()) -> None:
        if text is None or not NAME_RE.fullmatch(npc_id):
            return
        echo = origin != "witnessed" and is_echo(text, recalled)      # what the engine confirmed echoes nothing
        out.append(MemoryEvent(npc_id, minute, turn, origin, kind, text, actors=actors[:MAX_ACTORS], flags=established,
                               importance=importance, recalled=echo))

    for npc_id in sorted(cast):
        npc = by_id.get(npc_id)
        if npc is None or not records(npc_id):
            continue
        mine = spoken.get(npc_id, [])
        if flags:
            add(npc_id, "witnessed", "flag", confirmed, IMPORTANCE_FLAG, ("player", *sorted(cast)),
                tuple(flags[:MAX_FLAGS]))
            add(npc_id, "narrated", "scene", _text(narrated), IMPORTANCE_NARRATED_FLAG, ("player", *sorted(cast)))
        else:
            add(npc_id, "witnessed", "scene", confirmed, IMPORTANCE_SPOKE if mine else IMPORTANCE_SILENT,
                ("player", *sorted(cast)))
            add(npc_id, "narrated", "scene", _text(narrated),
                IMPORTANCE_NARRATED_SPOKE if mine else IMPORTANCE_NARRATED_SILENT, ("player", *sorted(cast)))
        if mine:
            add(npc_id, "narrated", "said", _text("我說：" + "".join(f"「{line}」" for line in mine)), IMPORTANCE_SAID,
                (npc_id,))
        named = any(name and name in player_input for name in _names(npc))
        add(npc_id, "told", "utterance", player, IMPORTANCE_TOLD_NAMED if named else IMPORTANCE_TOLD, ("player", npc_id))
        for other, lines in sorted(spoken.items()):
            if other != npc_id and other in by_id:
                add(npc_id, "told", "utterance", _text(f"{by_id[other].name}說：" + "".join(f"「{l}」" for l in lines)),
                    IMPORTANCE_TOLD, (other, npc_id))
    return out


def recall_text(player_input: str, plan: dict | None, names: list[str]) -> str:
    """What a recall looks for: the player's input, the validated beat (with a plan) and the names on stage."""
    parts = [player_input]
    if plan:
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
    if not NAME_RE.fullmatch(npc.id):
        raise ValueError(f"NPC id {npc.id!r} is not a valid name")
    lines = [f"===== memory: {npc.id} =====", dump_json({"npc_id": npc.id, "name": npc.name})]
    core = core_in_prompt(core)
    if core:
        lines.append(dump_json({"核心印象": core}))
    for item in recalled:
        lines.append(dump_json({"來源": item.layer, "時間": time_label(world, item.event.world_minute), "內容": item.text}))
    lines.append(f"===== /memory: {npc.id} =====")
    return "\n".join(lines)
