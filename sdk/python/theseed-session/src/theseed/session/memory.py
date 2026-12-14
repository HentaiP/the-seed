"""What a turn writes into NPC memory, and what the writer gets back from it: the engine's rules, in one place.

Recording (`turn_events`), for every NPC of the validated cast whose tier keeps memory, when a turn commits:

* `witnessed`, kind "flag" when the turn established a flag (importance IMPORTANCE_FLAG), else "scene" (IMPORTANCE_SPOKE
  when the NPC spoke, IMPORTANCE_SILENT when it did not): what happened, as the validated plan's beat (without a plan,
  the narration, cut at SCENE_CHARS);
* `witnessed`, kind "said": its own lines (IMPORTANCE_SAID);
* `told`, kind "utterance": "玩家說：「…」" for the player's input (IMPORTANCE_TOLD_NAMED when it names the NPC, else
  IMPORTANCE_TOLD) and "<name>說：「…」" for every line another NPC of the scene spoke (IMPORTANCE_TOLD).

Importance comes from these rules alone, never from a model. A candidate that repeats what was recalled into this turn's
request (`theseed.memory.is_echo`) is recorded with `recalled: true`: kept for the record, never recalled again.

Recall (`recall_text`, `memory_block`): the query is the player's input, the validated beat and the names on stage; each
NPC on stage that keeps memory gets one block, its core impressions and recalled memories as one-line JSON values, each
labelled with where it came from ("有人說過" for what someone said). The planner never sees any of it.
"""

from __future__ import annotations

from theseed.core.ids import NAME_RE
from theseed.core.text import dump_json, has_visible_text, report_text
from theseed.memory import MAX_TEXT_CHARS, MemoryEvent, is_echo
from theseed.memory.events import MAX_ACTORS
from theseed.world.state import World, canonical_speaker, phase_at

from .gate import clean_line

IMPORTANCE_FLAG = 8          # the NPC saw a world flag established
IMPORTANCE_SPOKE = 4         # on stage, and it spoke
IMPORTANCE_SILENT = 2        # on stage, silent
IMPORTANCE_SAID = 3          # its own words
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
    happened = plan.get("beat", "") if plan else report_text(scene.get("narration", ""))[:SCENE_CHARS]
    player = _text(f"玩家說：「{player_input}」")
    out: list[MemoryEvent] = []

    def add(npc_id: str, origin: str, kind: str, text: str | None, importance: int, actors: tuple[str, ...],
            established: tuple[str, ...] = ()) -> None:
        if text is None or not NAME_RE.fullmatch(npc_id):
            return
        out.append(MemoryEvent(npc_id, minute, turn, origin, kind, text, actors=actors[:MAX_ACTORS], flags=established,
                               importance=importance, recalled=is_echo(text, recalled)))

    for npc_id in sorted(cast):
        npc = by_id.get(npc_id)
        if npc is None or not records(npc_id):
            continue
        mine = spoken.get(npc_id, [])
        if flags:
            add(npc_id, "witnessed", "flag", _text(happened), IMPORTANCE_FLAG, ("player", *sorted(cast)),
                tuple(flags[:8]))
        else:
            add(npc_id, "witnessed", "scene", _text(happened), IMPORTANCE_SPOKE if mine else IMPORTANCE_SILENT,
                ("player", *sorted(cast)))
        if mine:
            add(npc_id, "witnessed", "said", _text("我說：" + "".join(f"「{line}」" for line in mine)), IMPORTANCE_SAID,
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


def memory_block(world: World, npc, core: str, recalled: list) -> str:
    """One NPC's memory for the writer: delimiters with its validated ASCII id, then one-line JSON values only (its
    name, its core impressions, every recalled memory with where it came from and when), so no remembered text can start
    a line, close the block or open a section."""
    if not NAME_RE.fullmatch(npc.id):
        raise ValueError(f"NPC id {npc.id!r} is not a valid name")
    lines = [f"===== memory: {npc.id} =====", dump_json({"npc_id": npc.id, "name": npc.name})]
    core = core.strip()
    if core:
        lines.append(dump_json({"核心印象": core[:CORE_PROMPT_CHARS]}))
    for item in recalled:
        lines.append(dump_json({"來源": item.layer, "時間": time_label(world, item.event.world_minute), "內容": item.text}))
    lines.append(f"===== /memory: {npc.id} =====")
    return "\n".join(lines)
