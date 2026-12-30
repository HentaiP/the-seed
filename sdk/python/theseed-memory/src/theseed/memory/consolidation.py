"""Consolidation: what an NPC's memory becomes when its day ends (the world's main cycle completes a loop).

The rules version (`plan_consolidation`), in order:

1. echoes go: an event marked `recalled` came back from a recall and is not a memory of its own;
2. `supersedes`: an event that a later one of equal or higher trust supersedes goes (TRUST: what the engine confirmed
   and what the pack's author wrote, then an inference, then words someone said and prose a model wrote; so words
   never remove a fact, and an earlier event, or the event itself, supersedes nothing);
3. duplicates go: of the events with the same origin, kind and text (as a reader sees it), and for what the engine
   confirmed the very same flags and people (`light_house` and `lighthouse` are two flags, however alike they read), the
   newest stays, with the highest importance of them; an inference that cited one that went cites the one that stays;
4. the ledger is trimmed to its tier's cap, keeping the highest importance x decay (newer first on a tie);
   an inferred event resting on an event that went with no equivalent (an echo, a superseded event, a trimmed one, or
   an id the ledger never held) goes too, and so does every inference resting on it in turn (`settle`), so every
   inference the ledger keeps cites events it keeps;
5. for a tier that keeps them, the core impressions (core.md) are rebuilt from what is left: a `witnessed` event of
   importance FACT_IMPORTANCE or more (what the engine itself confirmed) becomes a line under 親眼所見（引擎確認）, a
   `told` one of IMPRESSION_IMPORTANCE or more a line under the impressions of people (what they said, never a fact),
   `authored` and `inferred` ones lines of their own sections. A `narrated` event (prose a model wrote) never enters
   the core: it stays recallable as what was narrated. Every such line ends with the ids of the events it rests on (an
   inference's line names the inference first, then its evidence: forgetting either takes the line out); a line
   without them was written by hand and is kept as it is, first: the first such lines that fit MAX_HAND_BYTES, so a
   rebuilt core always fits the size a store reads it back with. The rebuilt core, headings and all, stays
   within the tier's character cap (the hand-written lines it keeps are kept even past it). An event's text is one line (the event
   refuses a line break of any kind), and is written on one line whatever it holds; every line under the
   engine-confirmed heading rests on witnessed events alone (`confirmed_problem`), or the core is not written. No line
   but a heading names a section the rules write, and none outside the engine-confirmed section says what the engine
   says of what it confirmed (`_claims`): such a hand-written line is not kept, and such an event gets no line.

Bringing an NPC back to a world save (`plan_rewind`) uses the same rules: the events of a later turn go, with what rests
on them, and the core is rebuilt from what is left.

The model version has its interface only: `model_core` answers NOT_USED, so the rules' core is the one kept. A model's
core would have to pass `accept_model_core` (the structure above, the cap, at most half of the rules' lines deleted,
every line citing events of the ledger, no told event under the facts) or the rules' core would be kept instead.
"""

from __future__ import annotations

import re
import unicodedata
from dataclasses import dataclass, field, replace

from theseed.core.said import said_form
from theseed.core.text import visible_form

from .events import (EVENT_ID, LINE_BREAKS, MAX_FLAGS, SPOKEN, WORLD_AUDIENCE, ConsolidationReport, MemoryEvent, MemoryRuleError,
                     event_number)
from .policy import TierRule
from .ranking import decay

NOT_USED = "not used"
FACT_IMPORTANCE = 6
IMPRESSION_IMPORTANCE = 3
CORE_TITLE = "# 核心印象"
SECTION_HAND = "## 手寫"
SECTION_FACTS = "## 親眼所見（引擎確認）"
SECTION_SAID = "## 對人物的印象（他們說過的話，不是事實）"
SECTION_AUTHORED = "## 作者設定"
SECTION_INFERRED = "## 推論（附證據）"
CORE_HEADINGS = (CORE_TITLE, SECTION_HAND, SECTION_FACTS, SECTION_SAID, SECTION_AUTHORED, SECTION_INFERRED)
#: What no line of a core but a heading of this module may name: the names of the sections the rules write lines under.
#: A hand-written line or a line ending in ids that names one, however it is spelled (`_claims`), is no line of the
#: core: it is dropped from what a store shows and from a rebuilt core, so no spelling of a heading (behind a character
#: a reader skips, at the end of a line of ids, in a quote, as a label) stands in a core but the heading itself. The
#: title and the hand-written section are not among them: what a forged one would head is trusted no more than any
#: hand-written line, and 手寫 is an everyday word.
SECTION_NAMES = (SECTION_FACTS, SECTION_SAID, SECTION_AUTHORED, SECTION_INFERRED)
#: What the engine writes of what it confirmed (引擎確認成立：<flag>): only a line the rules write for a witnessed event,
#: under the engine-confirmed heading, may say it.
ENGINE_MARK = "引擎確認"
#: The ids a generated line ends with: the events it rests on, in full-width parentheses, joined by 、; an inference's
#: line names itself first, then what it rests on after ；依據 (`- 她信任玩家。（e-000010；依據 e-000003、e-000004）`). An id
#: is read only as `event_id` writes it (EVENT_ID): a line that spells a number another way cites nothing.
SOURCE_RE = re.compile(rf"（({EVENT_ID}(?:、{EVENT_ID})*)(?:；依據 ({EVENT_ID}(?:、{EVENT_ID})*))?）\s*$")
EVIDENCE_MARK = "；依據 "
MAX_DELETED_RATIO = 0.5
#: How far an origin is trusted when one event supersedes another: only a later event of equal or higher trust removes
#: the one it names.
TRUST = {"witnessed": 2, "authored": 2, "inferred": 1, "told": 0, "narrated": 0}
#: The hand-written lines a rebuilt core keeps, in bytes of UTF-8 (each with its line feed): the first ones that fit. A
#: rebuilt core is then always far within what a store reads back (256 KiB), whatever a person wrote into it.
MAX_HAND_BYTES = 64 * 1024


@dataclass
class Plan:
    """What a consolidation would write: the ledger after it (chronological), what left it, the new core (None for a
    tier that keeps none), the report, and `merged`: the id of each duplicate that went -> the id that stands for it."""

    events: list[MemoryEvent]
    removed: list[MemoryEvent]
    core: str | None
    report: ConsolidationReport
    merged: dict[str, str] = field(default_factory=dict)


def _sources(line: str) -> list[str] | None:
    """The ids a generated line rests on (an inference's own id and its evidence alike), None for a line without them."""
    match = SOURCE_RE.search(line)
    if not match:
        return None
    return match.group(1).split("、") + (match.group(2).split("、") if match.group(2) else [])


def _lines(core: str) -> list[str]:
    """The lines of a core: split at line feeds only (a carriage return before one goes with it)."""
    return [line[:-1] if line.endswith("\r") else line for line in core.split("\n")]


def renumbered(core: str) -> str:
    """A core as one player's request carries it: the ids its lines end with numbered from one, in the order of their
    numbers. The ids of an NPC come from one counter for everybody: as they are they would tell how much others said
    between two of them."""
    names = {source: f"e-{n:06d}" for n, source in enumerate(sorted(cited(core), key=event_number), 1)}

    def line_of(line: str) -> str:
        found = SOURCE_RE.search(line)
        return line if not found else line[:found.start()] + re.sub(EVENT_ID, lambda m: names[m[0]], line[found.start():])
    return "\n".join(line_of(line) for line in core.split("\n")) if names else core


def cited(core: str) -> set[str]:
    """The ids of the events the lines of `core` rest on."""
    return {source for line in _lines(core) for source in (_sources(line.strip()) or [])}


def _plain(line: str) -> str:
    """A line as a reader sees it: what renders as nothing left out (`visible_form`: format characters such as
    zero-width spaces, joiners and direction marks, fillers, variation selectors, the combining grapheme joiner,
    controls), every line break in it a space, stripped."""
    return visible_form("".join(" " if ch in LINE_BREAKS else ch for ch in line)).strip()


def _letters(text: str) -> str:
    """The letters a reader takes `text` for, to tell whether it names a heading: compatibility forms folded (NFKC: a
    half-width parenthesis is the full-width one), and whatever shows nothing of its own left out: what `visible_form`
    removes, combining and enclosing marks, and every space."""
    folded = unicodedata.normalize("NFKC", visible_form(text))
    return "".join(ch for ch in visible_form(folded)
                   if not ch.isspace() and unicodedata.category(ch) not in ("Mn", "Me"))


_NAME_LETTERS = tuple(_letters(name.lstrip("#")) for name in SECTION_NAMES)
_MARK_LETTERS = _letters(ENGINE_MARK)


def _claims(line: str, section: str | None) -> bool:
    """Whether `line`, a line of the core that is no heading and stands (or would stand) under `section`, claims what no
    such line may: it names a section the rules write (SECTION_NAMES), or, anywhere but under the engine-confirmed
    heading (where every line is checked against the witnessed event it cites), it says what the engine says of what it
    confirmed (ENGINE_MARK); in any spelling a reader would read as it (`_letters`)."""
    letters = _letters(line)
    return (any(name in letters for name in _NAME_LETTERS)
            or (section != SECTION_FACTS and _MARK_LETTERS in letters))


def _heading(line: str) -> str | None:
    """The heading of this module `line` is as a reader sees it (`_plain`: a heading behind a zero-width space is still
    the heading), else None."""
    plain = _plain(line)
    return plain if plain in CORE_HEADINGS else None


def _hand(line: str) -> str | None:
    """A hand-written line as a core keeps and shows it: one line (every line break in it a space), never one a reader
    takes for a heading (the # marks it starts with go; a line of only = and -, which would make the line above it a
    heading, goes whole; a line that names a section the rules write, or says what the engine says of what it
    confirmed, goes whole: `_claims`); None when nothing visible is left."""
    text = _one_line(line).rstrip()
    plain = _plain(text)
    if not plain or set(plain) <= set("=- \t") or _claims(text, SECTION_HAND):
        return None
    if plain.startswith("#"):
        text = plain.lstrip("#").strip()
    return text or None


def hand_lines(core: str) -> list[str]:
    """The lines of `core` written by hand, as a core keeps them (`_hand`): not a heading of this module (as a reader
    sees it) and not ending in event ids."""
    out = []
    for line in _lines(core):
        if _heading(line) is not None or _sources(line.strip()) is not None:
            continue
        kept = _hand(line)
        if kept is not None:
            out.append(kept)
    return out


#: The sections whose lines the rules write, each resting on events of the ledger, in the order a core holds them.
RULE_SECTIONS = (SECTION_FACTS, SECTION_SAID, SECTION_AUTHORED, SECTION_INFERRED)


def shown_core(core: str, events: dict, ids: set, *, hand: bool = True) -> str:
    """`core` as a store hands it out: never believed as read (a save is often downloaded), and laid out as the rules lay
    out a core (`build_core`): the title, the hand-written lines, then each section the rules write, a blank line before
    each heading, a section left empty left out. Under the engine-confirmed heading only the line the rules write for
    a witnessed event of the ledger (`events`, the recallable events by id: one id, the event's own text, nothing
    else: a line the engine did not write there is not shown at all); under the other sections of the rules only lines
    ending in event ids, every id one of the ledger's (`ids`); every hand-written line, wherever else it stood (a note
    a person appended under the last section included), under the hand-written heading, as `_hand` makes it (one line,
    never a heading), where a rebuild keeps it too (`hand_lines`), with any line ending in ids that stood outside the
    sections of the rules; and no line but a heading that names a section the rules write, nor one outside the
    engine-confirmed section that says what the engine says of what it confirmed (`_claims`). A heading written twice
    is one section. A core the rules wrote comes back as it is. With `hand=False` no hand-written line is shown at all:
    a line resting on no event has no audience, so a core shown to one player of a shared world (RFC-0003) never
    carries one (a save is often downloaded, and its core.md may hold anything)."""
    kept: dict[str, list[str]] = {heading: [] for heading in (SECTION_HAND,) + RULE_SECTIONS}
    section = None
    for line in _lines(core):
        heading = _heading(line)
        if heading is not None:
            section = heading
            continue
        if not _plain(line):
            continue
        sources = _sources(line.strip())
        if sources is None:                           # a person's line: shown as one, under the heading that says so,
            written = None if section == SECTION_FACTS or not hand else _hand(line)   # never as what the engine
            if written is not None:                                                   # confirmed
                kept[SECTION_HAND].append(written)
            continue
        where = section if section in RULE_SECTIONS else SECTION_HAND
        if not set(sources) <= ids or _claims(line, where):
            continue                                  # it rests on what the ledger does not hold, or claims a heading
        if where == SECTION_FACTS:
            event = events.get(sources[0])
            if len(sources) != 1 or event is None or event.origin != "witnessed" or line.strip() != _item(event)[1]:
                continue                              # not what the engine wrote for an event it witnessed
        kept[where].append(_one_line(line).rstrip())
    out = [CORE_TITLE]
    for heading, lines in kept.items():
        if lines:
            out += ["", heading, *lines]
    return "" if len(out) == 1 else "\n".join(out) + "\n"


def core_items(core: str) -> list[tuple[str, str]]:
    """The lines of a core a store hands out (`shown_core`), each with the section it stands under."""
    section, out = SECTION_HAND, []
    for line in _lines(core):
        heading = _heading(line)
        if heading is not None:
            section = heading
        elif _plain(line):
            out.append((section, line))
    return out


def laid_out(items: list[tuple[str, str]]) -> str:
    """One core made of (section, line) pairs, laid out as the rules lay one out: the hand-written lines first, then
    each section's lines by the first event they rest on (the ids of one NPC's groups come from one counter, so that is
    their order in time); "" for none."""
    out = [CORE_TITLE]
    for heading in (SECTION_HAND,) + RULE_SECTIONS:
        lines = [line for section, line in items if section == heading]
        if heading != SECTION_HAND:
            lines.sort(key=lambda line: event_number((_sources(line.strip()) or ["e-000000"])[0]))
        if lines:
            out += ["", heading, *lines]
    return "" if len(out) == 1 else "\n".join(out) + "\n"


def merged_core(cores: list[str]) -> str:
    """The cores of several groups of one NPC (each as `shown_core` gives it) as one; a single one as it is."""
    cores = [core for core in cores if core]
    return cores[0] if len(cores) == 1 else laid_out([item for core in cores for item in core_items(core)])


def core_for_request(own: str, public: str, stand_ins: dict[str, tuple[str, ...]], recalled: set[str],
                     limit: int) -> str:
    """What one player's request carries of an NPC's core impressions in a shared world (RFC-0003 §2.3), at most `limit`
    characters: whole lines of the player's own group (`own`) and of the world's (`public`), half of the room for each,
    what one does not use left to the other. `stand_ins` maps a world event to the player's events that say everything it
    says (`groups.stand_ins`) and `recalled` holds the ids recalled into the same request. The player's group is chosen
    first: a world line resting on an event one of the player's stands for is left out only when that one, or a line
    resting on it, is really sent, so one thing is said at most once and never lost from both."""
    mine, world = core_items(own), core_items(public)

    def fits(items, room: int) -> bool:
        return len(laid_out(items).strip()) <= room

    def said(items) -> set[str]:
        return recalled | {source for _, line in items for source in (_sources(line.strip()) or ())}

    def doubled(item, sent: set[str]) -> bool:
        return any(sent.intersection(stand_ins.get(source, ())) for source in (_sources(item[1].strip()) or ()))

    chosen: list[tuple[str, str]] = []
    for item in mine:                             # the player's half
        if fits(chosen + [item], limit // 2):
            chosen.append(item)
    sent = said(chosen)
    beside: list[tuple[str, str]] = []
    for item in world:                            # the world's half, and what the player's left
        if not doubled(item, sent) and fits(chosen + beside + [item], limit):
            beside.append(item)
    if len(chosen) < len(mine):                   # what the world's left goes back to the player's
        for item in mine:
            if item not in chosen and fits(chosen + beside + [item], limit):
                chosen.append(item)
        sent = said(chosen)
        beside = [item for item in beside if not doubled(item, sent)]
    return laid_out(chosen + beside).strip()


def _assembled(lines: list[str]) -> str:
    """The core made of `lines`: without a section of this module that is left empty (the title stays), without blank
    lines at either end; "" when nothing but the title is left."""
    kept: list[str] = []
    for index, line in enumerate(lines):
        stripped = line.strip()
        if stripped in CORE_HEADINGS and stripped != CORE_TITLE:
            following = next((later.strip() for later in lines[index + 1:] if later.strip()), None)
            if following is None or following in CORE_HEADINGS:
                continue                                     # a section of this module, left empty
        kept.append(line)
    text = "\n".join(kept).strip("\n")
    return "" if not text or text.strip() == CORE_TITLE else text + "\n"


def _one_line(text: str) -> str:
    """`text` as one line of the core: every character a reader may take for a line break becomes a space (an event
    holds none; this holds even for one that was forged past its own checks)."""
    return "".join(" " if ch in LINE_BREAKS else ch for ch in text)


def _item(event: MemoryEvent) -> tuple[str, str]:
    """(section, line) of one event in the core."""
    text = _one_line(event.text)
    if event.origin == "witnessed":
        return SECTION_FACTS, f"- {text}（{event.id}）"
    if event.origin == "told":
        return SECTION_SAID, f"- {text}（{event.id}）"
    if event.origin == "authored":
        return SECTION_AUTHORED, f"- {text}（{event.id}）"
    return SECTION_INFERRED, f"- {text}（{event.id}{EVIDENCE_MARK}{'、'.join(event.evidence)}）"


def confirmed_problem(core: str, events: list[MemoryEvent]) -> str | None:
    """Why the engine-confirmed section of `core` holds something the engine did not confirm (None when it does not):
    the heading more than once, or a line under it that is not a "- " line resting on events of `events`, every one of
    them witnessed. What a rules' core or a model's core must pass before it is written."""
    known = {e.id: e for e in events}
    section, seen = None, 0
    for line in _lines(core):
        stripped = line.strip()
        if not _plain(line):
            continue
        heading = _heading(line)                     # a heading behind a zero-width space is the heading too
        if heading is not None:
            section = heading
            seen += heading == SECTION_FACTS
            if seen > 1:
                return "the engine-confirmed heading appears twice"
            continue
        if section != SECTION_FACTS:
            continue
        sources = _sources(stripped)
        if not stripped.startswith("- ") or not sources:
            return "a line under the engine-confirmed heading rests on no event"
        if any(s not in known or known[s].origin != "witnessed" for s in sources):
            return "a line under the engine-confirmed heading rests on something the engine did not witness"
    return None


def _qualifies(event: MemoryEvent) -> bool:
    if event.origin == "witnessed":
        return event.importance >= FACT_IMPORTANCE
    if event.origin == "told":
        return event.importance >= IMPRESSION_IMPORTANCE
    if event.origin == "narrated":
        return False                              # a model's prose is never promoted: not a fact, not an impression
    return True                                   # authored and inferred events are kept in the core whatever they weigh


def without_events(core: str, gone: set[str]) -> str:
    """`core` without the lines that rest on an event of `gone` (their ids end the line), and without a section of this
    module that is left empty; "" when nothing but the title is left. Hand-written lines stay. A core none of whose
    lines rests on `gone` comes back as it is: what only clears lines never grows."""
    if not cited(core) & gone:
        return core
    return _assembled([line for line in _lines(core) if not set(_sources(line.strip()) or ()) & gone])


def dependents(events: list[MemoryEvent], gone: set[str]) -> set[str]:
    """`gone` and every inferred event resting, directly or through another inference, on one of them: found in one
    pass over `events` and one over what rests on what (a long chain of inferences costs no more than its length)."""
    citing: dict[str, list[str]] = {}
    for event in events:
        if event.origin == "inferred":
            for source in event.evidence:
                citing.setdefault(source, []).append(event.id)
    out, waiting = set(gone), list(gone)
    while waiting:
        for dependent in citing.get(waiting.pop(), ()):
            if dependent not in out:
                out.add(dependent)
                waiting.append(dependent)
    return out


def superseded_ids(events: list[MemoryEvent]) -> set[str]:
    """The ids of the events of `events` that a later event of equal or higher trust (TRUST) names in `supersedes`."""
    by_id = {e.id: e for e in events}
    out = set()
    for event in events:
        target = by_id.get(event.supersedes) if event.supersedes else None
        if (target is not None and event_number(target.id) < event_number(event.id)
                and TRUST[event.origin] >= TRUST[target.origin]):
            out.add(target.id)
    return out


def outside(events: list[MemoryEvent], core: str = "") -> set[str]:
    """The ids the inferences of `events` and the lines of `core` rest on that `events` does not hold."""
    return ({s for e in events if e.origin == "inferred" for s in e.evidence} | cited(core)) - {e.id for e in events}


def settle(events: list[MemoryEvent], merged: dict[str, str] | None = None,
           also: frozenset[str] = frozenset()) -> tuple[list[MemoryEvent], set[str]]:
    """The events of `events` that stand on what `events` holds, and the ids of those that do not. Every inferred
    event's evidence is first read through `merged` (the id of a duplicate that went -> the id of the event that stands
    for it), each id once and never its own; then an inference citing an id that is not among `events` (an echo, a
    superseded or trimmed event, one forgotten or discarded, one the ledger never held), or nothing at all, goes, and
    so does every inference resting on it, through any chain (`dependents`). What stands cites only what stands. `also`
    holds ids kept elsewhere that count as held (a player's group: the world's events, RFC-0003 §2.3)."""
    merged = merged or {}
    present = {e.id for e in events} | also
    remapped, unsupported = [], set()
    for event in events:
        if event.origin == "inferred":
            evidence = tuple(dict.fromkeys(merged.get(s, s) for s in event.evidence if merged.get(s, s) != event.id))
            if not evidence or any(s not in present for s in evidence):
                unsupported.add(event.id)
            elif evidence != event.evidence:
                event = replace(event, evidence=evidence)
        remapped.append(event)
    gone = dependents(remapped, unsupported)
    return [e for e in remapped if e.id not in gone], gone


def _first_that_fit(lines: list[str], limit: int) -> list[str]:
    """The first of `lines` that fit in `limit` bytes of UTF-8 together, each counted with its line feed."""
    out, used = [], 0
    for line in lines:
        size = len(line.encode("utf-8")) + 1
        if used + size > limit:
            break
        out.append(line)
        used += size
    return out


def _of_the_world(event: MemoryEvent) -> bool:
    """Whether an event is one the world's group keeps before any other (RFC-0003 §2.3): a world flag the engine
    confirmed. The scenes of any player's plain turns are in that group too, and never push it out."""
    return event.audience == WORLD_AUDIENCE and event.origin == "witnessed" and bool(event.flags)


def build_core(events: list[MemoryEvent], old_core: str, cap: int) -> str:
    """The rules' core impressions (see the module docstring); "" when there is nothing to keep. What is counted against
    `cap` is the text as written: the title, the headings and the blank lines between sections included. The
    hand-written lines kept are the first that fit MAX_HAND_BYTES. An event whose line would claim what no line of its
    section may (`_claims`) gets no line: it stays a memory to recall, and the core the rules write is shown as it is."""
    kept_hand = _first_that_fit(hand_lines(old_core), MAX_HAND_BYTES)
    size = len(CORE_TITLE) + 1                                        # every line counts with its line feed
    if kept_hand:
        size += 1 + len(SECTION_HAND) + 1 + sum(len(line) + 1 for line in kept_hand)
    opened: set[str] = set()
    chosen: list[MemoryEvent] = []
    for event in sorted((e for e in events if _qualifies(e)),
                        key=lambda e: (_of_the_world(e), e.importance, e.world_minute, event_number(e.id)), reverse=True):
        section, line = _item(event)
        if _claims(line, section):
            continue
        extra = len(line) + 1 + (0 if section in opened else 1 + len(section) + 1)    # a new section: blank, heading
        if size + extra <= cap:
            chosen.append(event)
            opened.add(section)
            size += extra
    sections: dict[str, list[str]] = {}
    for event in sorted(chosen, key=lambda e: event_number(e.id)):
        section, line = _item(event)
        sections.setdefault(section, []).append(line)
    if not kept_hand and not sections:
        return ""
    out = [CORE_TITLE]
    if kept_hand:
        out += ["", SECTION_HAND, *kept_hand]
    for section in (SECTION_FACTS, SECTION_SAID, SECTION_AUTHORED, SECTION_INFERRED):
        if section in sections:
            out += ["", section, *sections[section]]
    core = "\n".join(out) + "\n"
    problem = confirmed_problem(core, events)
    if problem is not None:                       # by construction never: a fact the engine did not confirm stops here
        raise MemoryRuleError(f"the core impressions were not written: {problem}")
    return core


def plan_consolidation(npc_id: str, events: list[MemoryEvent], old_core: str, rule: TierRule, *, now_minute: int,
                       half_life: int, also: frozenset[str] = frozenset(), moved: dict[str, str] | None = None) -> Plan:
    """The rules version (see the module docstring) over `events` (the whole ledger, chronological). For a player's
    group, `also` holds the ids of the world's events its inferences may rest on, and `moved` what a consolidation of
    the world's group made of its duplicates (`Plan.merged`): an inference that cited one cites the one that stays."""
    also = also - {e.id for e in events}
    echoes = [e for e in events if e.recalled]
    live = [e for e in events if not e.recalled]
    replaced = superseded_ids(live)
    superseded = [e for e in live if e.id in replaced]
    live = [e for e in live if e.id not in replaced]
    groups: dict[tuple, list[MemoryEvent]] = {}
    for event in live:                            # one audience's memory never stands for another's (RFC-0003)
        # nor what one of them said for what another did, whatever they are called
        who = event.actors[:1] if event.kind in SPOKEN else ()
        facts = (frozenset(event.flags), frozenset(event.actors)) if event.origin == "witnessed" else who
        groups.setdefault((event.audience, event.origin, event.kind, facts, said_form(event.text) or event.text), []).append(event)
    kept, duplicates, merged = [], [], {}
    for group in groups.values():
        newest = max(group, key=lambda e: (e.world_minute, event_number(e.id)))
        flags = tuple(dict.fromkeys(f for e in group for f in e.flags))[:MAX_FLAGS]
        kept.append(replace(newest, importance=max(e.importance for e in group), flags=flags))
        for event in group:
            if event is not newest:
                duplicates.append(event)
                merged[event.id] = newest.id
    kept, unsupported = settle(kept, {**(moved or {}), **merged}, also)      # what cited a duplicate cites the one that stays; what rested on
    trimmed: list[MemoryEvent] = []                # an echo or a superseded event goes
    if len(kept) > rule.max_events:
        ranked = sorted(kept, key=lambda e: (_of_the_world(e), e.importance * decay(now_minute, e.world_minute, half_life),
                                             e.world_minute, event_number(e.id)), reverse=True)
        keep = {e.id for e in ranked[:rule.max_events]}
        trimmed = [e for e in kept if e.id not in keep]
        kept, more = settle([e for e in kept if e.id in keep], also=also)     # and what rested on a trimmed one
        unsupported |= more
    kept.sort(key=lambda e: event_number(e.id))
    core = build_core(kept, old_core, rule.max_core_chars) if rule.core else None
    core_changed = core is not None and core != old_core
    ledger_changed = [e.line() for e in kept] != [e.line() for e in events]
    report = ConsolidationReport(npc_id, "consolidated" if (ledger_changed or core_changed) else "unchanged",
                                 before=len(events), kept=len(kept), duplicates=len(duplicates),
                                 superseded=len(superseded), trimmed=len(trimmed), echoes=len(echoes),
                                 unsupported=len(unsupported), core_changed=core_changed)
    removed = sorted(echoes + superseded + duplicates + trimmed + [e for e in events if e.id in unsupported],
                     key=lambda e: event_number(e.id))
    return Plan(kept, removed, core, report, merged)


def plan_rewind(npc_id: str, events: list[MemoryEvent], old_core: str, rule: TierRule | None, turn: int, *,
                half_life: int, now_minute: int | None = None,
                also: frozenset[str] = frozenset()) -> tuple[list[MemoryEvent], list[MemoryEvent], str | None] | None:
    """What bringing one NPC's memory back to the world save of `turn` makes of it (the world save is the commit
    point): None when its ledger holds nothing of a later turn and neither an inference of it nor its core rests on an id
    it lacks; else (the events kept, the events that go, the new core impressions or None when they stay as they are). The
    events of a later turn go, and every inference resting on one, or on an id that is not there (a player's, on a world's
    event of a later turn: `dependents`); the ledger keeps the others as they are. For a
    tier that keeps core impressions (`rule`, of the NPC the policy keeps there) the core is rebuilt from what is kept
    by the rules version (`plan_consolidation`: the hand-written lines stay) at `now_minute`, the clock of the save it is
    brought back to (RFC-0002 §2.8: a wait after the last event counts as time gone by, as it does in a consolidation),
    or at the newest minute kept when the caller names no clock (a shared world's return); any other core
    only loses the lines resting on what went or on an id the ledger does not hold (what a change that stopped part
    way, in an earlier version, left behind). `also` is the ids of the world's events a player's group may rest on, of
    those the world's group holds once it is brought back too. A function of the kept ledger, the old core, `also` and the save's clock alone, so a store
    that only reads gets the same as one that writes."""
    later = {e.id for e in events if e.turn > turn}
    stray = cited(old_core) - {e.id for e in events} - also
    lost = outside(events) - also
    if not later and not stray and not lost:
        return None
    gone = dependents(events, later | lost)
    kept = [e for e in events if e.id not in gone]
    removed = [e for e in events if e.id in gone]
    if rule is not None and rule.core:
        now = max((e.world_minute for e in kept), default=0) if now_minute is None else now_minute
        core = plan_consolidation(npc_id, kept, old_core, rule, now_minute=now, half_life=half_life,
                                  also=also).core or ""
    else:
        core = without_events(old_core, gone | stray)
    return kept, removed, (core if core != old_core else None)


# --------------------------------------------------------------------------- the model version: its interface

def model_core(models, core: str, events: list[MemoryEvent], rule: TierRule) -> str:
    """The model version of consolidation: the current core and the ledger in, a new core out. Not used in this
    version of the engine: it answers NOT_USED and the rules' core is kept. A version that uses a model hands its core to
    `accept_model_core` and keeps the rules' core when it is refused."""
    return NOT_USED


def accept_model_core(proposed: str, rules_core: str, events: list[MemoryEvent], rule: TierRule) -> bool:
    """Whether a model's core may replace the rules' one: within the tier's cap, only the headings of this module and
    "- " lines, every line citing events of the ledger (no told event under the facts), and at most MAX_DELETED_RATIO of
    the rules' lines gone."""
    if not isinstance(proposed, str) or len(proposed) > rule.max_core_chars:
        return False
    if confirmed_problem(proposed, events) is not None:
        return False
    known = {e.id: e for e in events}
    for line in _lines(proposed):
        stripped = line.strip()
        if not stripped or stripped in CORE_HEADINGS:
            continue
        sources = _sources(stripped)
        if not stripped.startswith("- ") or not sources or any(s not in known for s in sources):
            return False
    wanted = [line for line in _lines(rules_core) if line.startswith("- ")]
    gone = [line for line in wanted if line not in _lines(proposed)]
    return not wanted or len(gone) / len(wanted) <= MAX_DELETED_RATIO


# --------------------------------------------------------------------------- the record for people

def _fence(text: str, info: str = "") -> str:
    """`text` in a code fence longer than any run of backticks inside it."""
    longest = max((len(run) for run in re.findall(r"`+", text)), default=0)
    marks = "`" * max(3, longest + 1)
    return f"{marks}{info}\n{text}{'' if text.endswith(chr(10)) else chr(10)}{marks}"


BACKUP_LEFT_OUT = "（另有 {count} 筆沒有備份：整理紀錄有大小上限）"
_NOTE_ROOM = 256                  # bytes kept free for the note of a backup that was cut


def _marks(lines: list[str]) -> str:
    """A code fence longer than any run of backticks in `lines`."""
    longest = max((len(run) for line in lines for run in re.findall(r"`+", line)), default=0)
    return "`" * max(3, longest + 1)


def _backup(title: str, lines: list[str], info: str, room: int | None) -> tuple[list[str], int]:
    """The parts of one backup section (a blank line, its heading, its fence) holding `lines` whole and in order, as
    many as fit in `room` bytes (all of them when `room` is None), and how many were left out. Without room for its frame
    the section is left out, all of its lines counted."""
    marks = _marks(lines)
    head = f"### {title}"
    used = len(f"\n{head}\n{marks}{info}\n{marks}".encode("utf-8")) + 1
    kept: list[str] = []
    for line in lines:
        size = len(line.encode("utf-8"))
        if room is not None and used + size > room:
            break
        kept.append(line)
        used += size
    if not kept:
        return [], len(lines)
    text = "".join(kept)
    return ["", head, f"{marks}{info}\n{text}{'' if text.endswith(chr(10)) else chr(10)}{marks}"], len(lines) - len(kept)


def _entry(lines: list[str], backups: list[tuple[str, list[str], str]], limit: int | None) -> str:
    """An entry of consolidation.md: `lines` (what was done), then each backup (title, lines, fence info) in order, as
    much of each as still fits in `limit` bytes with the whole entry (all of it when `limit` is None); a backup that was
    cut is followed by a note of how many of its lines it left out."""
    out = list(lines)
    for title, backup, info in backups:
        if not backup:
            continue
        room = None if limit is None else limit - len(("\n".join(out) + "\n\n").encode("utf-8")) - _NOTE_ROOM
        parts, left = _backup(title, backup, info, room if room is None or room > 0 else 0)
        out += parts
        if left:
            out.append(BACKUP_LEFT_OUT.format(count=left))
    return "\n".join(out) + "\n\n"


def log_entry(plan: Plan, old_core: str, *, now_minute: int, bad: list[str] = (), limit: int | None = None) -> str:
    """The consolidation.md entry of a consolidation that changed something: what it did, and a backup of what it
    changed (the core before it, the events it removed, the lines of the ledger that were no events), within `limit`
    bytes when one is given: what does not fit is left out of the backup and counted."""
    r = plan.report
    lines = [f"## 整理：世界時間第 {now_minute} 分", "",
             f"- 事件：{r.before} 筆 → {r.kept} 筆（重複 {r.duplicates}、被取代 {r.superseded}、截去 {r.trimmed}、回音 {r.echoes}"
             + (f"、失去依據 {r.unsupported}" if r.unsupported else "") + "）",
             f"- 核心印象：{'已更新' if r.core_changed else '未變'}",
             f"- 方式：規則（模型版：{NOT_USED}）"]
    backups = []
    if r.core_changed and old_core.strip():
        backups.append(("改前備份：core.md", [old_core], "markdown"))
    backups.append(("改前備份：移除的事件", [e.line() for e in plan.removed], "jsonl"))
    if bad:
        backups.append((f"改前備份：無法讀取、已移出事件帳的行（{len(bad)}）", [line + "\n" for line in bad], "text"))
    return _entry(lines, backups, limit)


def reset_entry(what: str, *, removed: list[MemoryEvent], old_core: str, limit: int | None = None,
                bad: list[str] = ()) -> str:
    """The consolidation.md entry of a reset, a forget or a return to a save: what was cleared, and a backup of it
    (the lines of the ledger that were no events included: the ledger is written without them), within `limit` bytes
    when one is given (as `log_entry`)."""
    lines = [f"## {what}", "", f"- 移除事件：{len(removed)} 筆"]
    backups = [("改前備份：core.md", [old_core], "markdown")] if old_core else []
    backups.append(("改前備份：移除的事件", [e.line() for e in removed], "jsonl"))
    if bad:
        backups.append((f"改前備份：無法讀取、已移出事件帳的行（{len(bad)}）", [line + "\n" for line in bad], "text"))
    return _entry(lines, backups, limit)
