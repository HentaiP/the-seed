"""Whether the player did, in this very turn, what brings a flag about: asked once more, of the Decision model, before one is established.

A planner that sees the right flag for a deed nowhere in its list now and then puts another in its place, and a flag is for good (one of
the world's, for everybody). So where a host wants it (`Session.check_flags`), a flag that passed every rule is asked of by itself: its
condition, what the player wrote, and the two turns before it, by which "I do it" and "that one" are understood. Nothing else: not what the
planner made of the line, for that is what is in question, and nothing the planner was not told itself (its own request is where the
turns before are taken from), so no persona text and no memory decides a flag. But of what brings the flag about it is told what the
author wrote whether or not the player may be told of it yet: it answers yes or no, and says none of it.
"""

from __future__ import annotations

import json
import re

from theseed.world.state import World

from .donecheck import says_so, sure_yes
from .gate import engine_beat, is_undone_beat

BEFORE_TURNS = 2                 # how many turns before go along
BEFORE_CHARS = 400               # of each, at most, and of what its player wrote
QUEST_CHARS = 3600               # of what the quests of a flag without a trigger say, in all
JUDGED_BY = 24                   # letters: a quest that says less, but for its title and the names of its flags, says nothing to judge by
_WORD_RE = re.compile(r"[^\W\d_]")

#: what is asked is whether he has plainly *not* done it: a step held back that was done stops a player for good, where one let through
#: is what every host without the check has
QUESTION = "undone"
#: what is told to have come of a turn whose step was not done, or not found out: "I do it once more" is then no more than was done
NOT_YET = "只做了他寫的這些，那一步還沒有完成。"
INSTRUCTIONS = ("把「玩家這一回合寫的」接在「前面的回合」之後讀，照他寫的當作成功。和寫下這個旗標所要的事（「條件」；沒有條件時看「任務」）比："
                "他這一回合是不是明顯還沒做到？只是打算、問起、看著、準備、還在前面的步驟，或走了別的分支、做了別的事，答是。說不準，答否。")
SURE = 0.7                       # how sure the model has to be that he has not, where it says how sure it is

_COMMENT_RE = re.compile(r"<!--.*?-->", re.S)
_HEADING_RE = re.compile(r"^#{1,6}\s", re.M)
#: a part of a quest that says what is to be done, before one that says what it is about, where not all of it goes along
_DEEDS_RE = re.compile(r"步驟|流程|目標|條件|完成|分支|抉擇|操作|選擇|幕|step|goal|objective|condition|complete", re.I)


def _parts(body: str) -> list[str]:
    """A quest's text, a part for each heading, without what its author put in comments."""
    text = _COMMENT_RE.sub("", body)
    starts = [found.start() for found in _HEADING_RE.finditer(text)]
    cuts = sorted({0, *starts, len(text)})
    return [part for part in (text[a:b].strip() for a, b in zip(cuts, cuts[1:])) if part]


def _around(part: str, named, room: int) -> str:
    """Of a long part that names the flag the lines that do, with what stands around them."""
    lines = part.splitlines()
    kept = sorted({n for at, line in enumerate(lines) if named.search(line) for n in range(max(0, at - 3), min(len(lines), at + 2))} | {0})
    return "\n".join(lines[n] for n in kept)[:room]


def condition_of(world: World, flag: str) -> dict:
    """What brings `flag` about, as the check is told it: its trigger; or, where its author wrote none, of each quest that declares it the
    parts that name the flag and then the others, those that say what is to be done first, QUEST_CHARS in all. {} when nobody wrote
    enough to judge it by (`JUDGED_BY`): then it is not checked. The trigger as it is written, though it names somebody who does not appear
    yet, whom no request names (`World.trigger_of`): it may be the very flag by which they appear. And a quest whether or not it may be
    told of now: all that comes of it here is a yes or a no."""
    trigger = world.written_trigger(flag)
    if trigger:
        return {"旗標": flag, "條件": trigger}
    named = re.compile(rf"(?<![A-Za-z0-9_]){re.escape(flag)}(?![A-Za-z0-9_])")
    quests = [quest for quest in world.zone.quests if flag in quest.flags]
    told, prose = [], ""
    for quest in quests:
        parts, here, others = _parts(quest.body), [], []
        room, kept = QUEST_CHARS // len(quests), {}
        for part in parts:
            if named.search(part):
                room -= 2 if here else 0
                if room <= 0:
                    break
                whole = len(part) <= QUEST_CHARS // 4
                here.append(part[:room] if whole else _around(part, named, min(room, QUEST_CHARS // 4)))
                room -= len(here[-1])
                if whole:
                    continue
            others.append(part)
        for at in sorted(range(len(others)), key=lambda at: (not _DEEDS_RE.search(others[at]), at)):
            room -= 2 if kept else 0
            if room <= 0:
                break
            kept[at] = others[at][:room]
            room -= len(kept[at])
        rest = [kept[at] for at in sorted(kept)]
        told.append({"任務": quest.title, **({"提到這個旗標的地方": "\n\n".join(here)} if here else {}), **({"任務內容": "\n\n".join(rest)} if rest else {})})
        prose += "\n".join(named.sub("", line) for part in (*here, *rest) for line in part.splitlines() if not _HEADING_RE.match(line))
    return {"旗標": flag, "任務": told} if len(_WORD_RE.findall(prose)) >= JUDGED_BY else {}


def unjudged(world: World) -> list[str]:
    """The flags whose author wrote too little to check them by: these go by the rules alone, as where nothing is checked."""
    return sorted(flag for flag in world.allowed_flags if not condition_of(world, flag))


def turns_before(messages: list[dict]) -> list[dict]:
    """The last turns of a planner's request (`Session.planner_messages`), each what the player wrote and what was planned then. Where words
    of the engine's own stood for it, which say how to write a turn and not what happened, or stand under a text that told as done what was not
    (`donecheck.SAID`): that the step was not done (NOT_YET), or nothing."""
    said = [m for m in messages[1:-1] if m["role"] in ("user", "assistant")][-2 * BEFORE_TURNS:]
    out = []
    for asked, answer in zip(said[::2], said[1::2]):
        try:
            plan = json.loads(answer["content"])
        except (ValueError, RecursionError):
            plan = None
        happened = plan.get("beat") if isinstance(plan, dict) else answer["content"]          # (a zone without personas: the text itself)
        out.append({"玩家寫": asked["content"][:BEFORE_CHARS], "接著": NOT_YET if is_undone_beat(happened) or says_so(str(happened))
                    else "" if engine_beat(happened) else str(happened or "")[-BEFORE_CHARS:]})
    return out


def flag_state(world: World, flag: str, player_input: str, before: list[dict]) -> dict:
    return {**condition_of(world, flag), "前面的回合": before, "玩家這一回合寫的": player_input}


def did_it(decision, state: dict) -> bool | None:
    """Whether the player's line does what brings the flag about, which it does unless the model is SURE that it does not; None when that
    could not be found out, whatever the reason."""
    try:
        result = decision.evaluate(state, {QUESTION: {"type": "yes_no", "instructions": INSTRUCTIONS, "criteria": {}}})
    except Exception:                             # noqa: BLE001 - a Decision should not raise; if it does, nothing was found out
        return None
    undone = sure_yes(result, QUESTION, SURE)
    return None if undone is None else not undone
