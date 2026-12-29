"""For the audit: the line of a quest's text that has a flag whose rule says no `trigger`.

A flag is established on a model's word that what brings it about was done, and without a `trigger` no model has read what
that is, beside the flag's name and the beginning of the quest. Its author has often written it somewhere in the quest, so the audit shows where the flag
stands there, as it is written, for the author to make a `trigger` of. Whether the line says what brings the flag about, what
comes of it or that something else keeps it from coming is for the author to see: no model is given any of it."""

from __future__ import annotations

import re

from theseed.core.text import _NameSet, names_of
from theseed.core.types import Zone

#: how much of a line is shown
LINE_CHARS = 200
#: a run of what an id is made of (`ids.NAME`: a hyphen at the end is a part of it; another zone's flag has the zone before it, and
#: is another one)
_RUN_RE = re.compile(r"[A-Za-z0-9_/-]+")


def _says(line: str) -> int:
    """How many letters a line has beside ids and other words in Latin letters."""
    return sum(ch.isalpha() for ch in _RUN_RE.sub("", line))


def triggers_not_told(zone: Zone) -> list[str]:
    """One line for each flag whose `trigger` names an NPC of the zone who may not appear yet when the flag may be set: no model is told the
    trigger then (`theseed.world.state.World.trigger_of`), so a planner has the flag's name alone to judge by. An NPC who waits for no more
    than the rule itself asks for, or whom it wants on stage, is there."""
    waiting = [(npc, names_of(npc)) for npc in zone.npcs if npc.requires_flags]
    keys = _NameSet(key for npc in zone.npcs for key in names_of(npc)) if waiting else None
    out = []
    for quest in zone.quests if waiting else ():
        for flag, rule in quest.rules.items():
            if not rule.get("trigger"):
                continue
            held = set(rule.get("requires_flags", ()))
            mentions = keys.in_text(rule["trigger"])
            named = next((npc for npc, names in waiting if npc.id not in rule.get("npc_present", ())
                          and not held.issuperset(npc.requires_flags) and any(map(mentions, names))), None)
            if named is not None:
                out.append(f"quests/{quest.path.name}: {flag}: its trigger speaks of {named.name} (npcs/{named.path.name}), who may not appear yet "
                           "(appears_when): it is told to no model until they do, and a planner judges by the flag's name; say it without the name")
    return out


def flags_without_trigger(zone: Zone) -> list[str]:
    """One line for each flag of a zone that has no `trigger` in any quest that declares it, by quest. Every text is gone
    through once, whatever it declares."""
    told = {flag for quest in zone.quests for flag, rule in quest.rules.items() if rule.get("trigger")}
    out: list[str] = []
    for quest in zone.quests:
        at: dict[str, list[int]] = {flag: [] for flag in quest.flags if flag not in told}
        lines = quest.body.split("\n") if at else []
        says: dict[int, bool] = {}                # whether a line says something beside ids, each looked at once
        for n, line in enumerate(lines):
            for run in _RUN_RE.findall(line):
                rows = at.get(run.lstrip("-/"))
                if rows is not None and rows[-1:] != [n]:
                    rows.append(n)
                    says[n] = says[n] if n in says else _says(line) >= 5
        for flag, rows in at.items():
            note = f"quests/{quest.path.name}: {flag} has no trigger: a planner judges by its name and the quest's first 900 characters; write what brings it about (flag_rules)"
            if rows:
                best = next((n for n in rows if says[n]), rows[0])
                said = lines[best].strip()
                note += f". Line {best + 1} of the quest's text has it: {said if len(said) <= LINE_CHARS else said[:LINE_CHARS - 1] + '…'}"
            out.append(note)
    return out
