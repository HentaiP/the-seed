"""The turn engine: planner → gatekeeper → writer → gatekeeper → commit.

The engine owns the state and the models only propose. A plan is gatekept before the writer sees anything; any flag or
cast rejection discards the whole turn at once (a rejected outcome never gets a second attempt), while format, prose and
transport problems are retried within a small budget. A discarded turn changes nothing, and it says why: the gatekeeper
refused it (`DISCARDED_TURN`), or the model service could not be used (`SERVICE_UNAVAILABLE_TURN`).

With a memory store the session also remembers (`theseed.session.memory`): the plan-mode writer gets one block per NPC on
stage with what it recalls, a committed turn records what the validated cast witnessed and was told, and once the
world's main cycle has completed a loop every NPC that keeps memory is consolidated, at the start of the next turn or
wait: after the world save of the turn that completed it (the world save is the commit point), never before. The planner
never sees memory, and a memory failure never blocks a turn: the turn goes on without it and a note says so.
"""

from __future__ import annotations

import inspect
import json
from dataclasses import dataclass

from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse, WrappedTooDeep
from theseed.core.sections import SEC_NOTE, SEC_PLAN
from theseed.core.text import _jsonable, dump_json, has_visible_text
from theseed.llm.client import DECODE_ERRORS, TRANSPORT_ERRORS, bind_session, error_category, new_session_id
from theseed.llm.contracts import is_configured
from theseed.llm.replies import unwrap
from theseed.memory import RecallBudget, RecallQuery, TierPolicy, cited
from theseed.world.state import LAST_REPLY_CHARS, World, canonical_speaker, speakable

from .gate import (clean_line, magic_violations, normalize_names, plan_schema, proposed_names, render_turn, shape_schema,
                   too_similar, turn_schema, valid_plan, valid_turn)
from .memory import core_in_prompt, memory_block, recall_text, turn_events
from .prompts import (MAGIC_RULES, MEMORY_RULE, PERSONA_RULE, PLANNER_PROMPT, SYSTEM_RULES, WRITER_FLAG_RULE,
                      build_turn_message, persona_prompt_block)

DISCARDED_TURN = "（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）"
SERVICE_UNAVAILABLE_TURN = "（引擎：模型服務暫時無法使用，本回合沒有進行，世界狀態沒有改變。）"


@dataclass(frozen=True)
class TurnResult:
    """What one turn did. `status` is "committed" or "discarded" (a discarded turn changed nothing); `text` is what the
    player is shown (empty when discarded); `flags_set` holds the world flag the turn established, if any; `notes` are the
    engine's own lines about the turn (retries, refusals, the flag), in order. `world_snapshot` is `World.snapshot()` after
    the turn (for a discarded turn, the unchanged state): what a save file stores. `cause` says why a turn was discarded:
    "refused" when the gatekeeper refused it (a flag, the cast, a duplicate key, a format or prose that never came right)
    and "service" when its last attempt could not reach the model (an HTTP error status, a timeout, a connection that
    could not be used: the transport errors); None for a committed turn."""

    status: str
    text: str
    flags_set: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    world_snapshot: dict | None = None
    cause: str | None = None

    @property
    def committed(self) -> bool:
        return self.status == "committed"

    def render(self) -> str:
        """The turn as the command line prints it: the text and then the notes, or the notice of a discarded turn (the
        service one when the model service failed it, the rules one otherwise) and then the notes."""
        if self.status == "discarded":
            notice = SERVICE_UNAVAILABLE_TURN if self.cause == "service" else DISCARDED_TURN
            return notice + ("\n" + "\n".join(self.notes) if self.notes else "")
        return self.text + ("\n\n" + "\n".join(self.notes) if self.notes else "")


class Session:
    """One play session over one world: planner → gatekeeper → writer → gatekeeper → commit, a turn at a time.

    `models` is the text model (a `TextGeneration`, or any object with its `chat_json`), or an object that carries one as
    `.text` (a `ModelSet`, whose `embedding` and `decision` then serve the optional second lane of memory recall); None
    or an unconfigured model can preview a turn but not play one. `plan=False` skips the planner (the writer then
    proposes flags itself and never sees persona text or memory). `memory` is a MemoryStore (None: no memory, and every
    request is what it was without one); a store without a tier policy takes this zone's. `act()` plays a turn and
    returns a TurnResult; `preview()` returns the requests a turn would send, without sending anything; `advance()`
    moves the clock outside a turn; `resume()` sets the session to a saved state. A day that ended (in a turn or a wait)
    is consolidated at the start of the next `act()` or `advance()`, after the world save of what ended it; a save keeps
    the last day whose end was handled (`consolidated_day`), so a session resumed from it owes what this one owed.
    `session_id` is a random id made for this session alone: a model whose extra headers hold `{session}` sends it in
    every request of this session (`theseed.llm.bind_session`; the session uses that model's copy for it).
    """

    def __init__(self, world: World, models, *, memory=None, plan: bool = True, attempts: int = 2,
                 history_turns: int = 6, minutes_per_turn: int = 5):
        self.session_id = new_session_id()
        models = bind_session(models, self.session_id)
        llm = models if models is None or hasattr(models, "chat_json") else getattr(models, "text", None)
        self.models, self.memory = models, memory
        self.memory_policy: TierPolicy | None = None
        self.memory_reports: list = []            # every consolidation report, in order
        self._day = world.phase()[2]              # the main cycle the last end-of-day check saw
        self._saved = False                       # a save is this session's commit point (`saved`, `save_opened`)
        self._saved_minute: int | None = None     # the world minute of the last save that succeeded (or was resumed)
        self._recalled: list[str] = []            # what was recalled into this turn's request: the echo guard
        if memory is not None:
            held = getattr(memory, "policy", None)
            self.memory_policy = held if held is not None else TierPolicy()
            self.memory_policy.add_zone(world.zone)
            if held is None and hasattr(memory, "policy"):
                memory.policy = self.memory_policy
        self.world, self.llm, self.plan = world, llm, plan
        self.minutes_per_turn, self.history_turns = minutes_per_turn, max(0, history_turns)
        self.attempts = max(1, attempts)
        # The writer's history holds the player's actions and the prose it wrote. In a zone that has personas that prose
        # can echo persona text, so the planner keeps a history of its own (see `planner_messages`): the player's actions and
        # the plans the engine validated and committed, nothing the writer produced. A zone without personas has no such
        # text to echo: its planner reads the writer's history, as it always did, and these three stay empty.
        self.history: list[dict] = []
        self.planner_history: list[dict] = []
        self.planner_recent = ""                  # the planner's own last plan text: what its place lookup matches
        self.last_outcome: dict | None = None     # what the engine confirmed for the last committed turn
        self.turn = 0
        self.last_plan: dict | None = None

    def magic_rule(self) -> str:
        ms = self.world.zone.magic_system
        return MAGIC_RULES["none"] if ms == "none" else MAGIC_RULES["other"].format(system=ms)

    def system_prompt(self) -> str:
        base = SYSTEM_RULES.format(world=dump_json(self.world.zone.world_name), magic_rule=self.magic_rule())
        return base if self.plan else base + WRITER_FLAG_RULE

    def remembers(self) -> bool:
        """Whether this session keeps memory for any NPC of its zone."""
        return self.memory is not None and any(self.memory_policy.records(n.id) for n in self.world.npcs)

    def messages_for(self, player_input: str, persona_block: str = "", memory_block: str = "") -> list[dict]:
        hist = self.history[-2 * self.history_turns:] if self.history_turns else []
        return ([{"role": "system", "content": self.system_prompt()}] + hist
                + [{"role": "user", "content": build_turn_message(self.world, player_input, self.turn == 0, persona_block,
                                                                   memory_block=memory_block)}])

    def writer_messages(self, player_input: str, cast_names: list[str], memory_block: str = "") -> list[dict]:
        """The plan-mode writer's messages. Persona bodies are characterization data for the cast members
        that have one; the block sits before 【玩家行動】 (the player's line and the validated plan stay
        last), and no guard reads this text. In a zone that has personas every such request carries the rule that keeps
        the NPC card on top, block or not: the writer's earlier prose is in its history and can echo persona text
        after the persona has left the cast. With --no-plan the writer also proposes flags, so `act` calls
        `messages_for` instead. `memory_block` is what the NPCs on stage recall (`_recall`); a session that keeps memory
        adds its rule to every writer request, block or not, for the same reason as the persona rule."""
        msgs = self.messages_for(player_input, persona_block=persona_prompt_block(self.world, cast_names),
                                 memory_block=memory_block)
        if self.world.personas:
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n" + PERSONA_RULE}
        if self.remembers():
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n" + MEMORY_RULE}
        return msgs

    def planner_messages(self, player_input: str) -> list[dict]:
        """The planner's whole request. Without personas it is what it always was: the engine state, the writer's history
        and the player's line. With personas it is built from the engine state, the author's data, the player's actions,
        the plans the engine validated and what the engine confirmed: never from the writer's history or reply (the
        writer may echo persona text, and persona text is for the writer only), and never with a persona block. A session
        that keeps memory builds it the same way in any zone: the writer's history can echo memory, which the planner
        never sees."""
        head = [{"role": "system", "content": PLANNER_PROMPT + "\n世界規則：" + self.magic_rule()}]
        if not self.world.personas and not self.remembers():
            return head + self.messages_for(player_input)[1:]
        hist = self.planner_history[-2 * self.history_turns:] if self.history_turns else []
        outcome = dump_json(self.last_outcome) if self.last_outcome and self.history_turns else ""
        user = build_turn_message(self.world, player_input, self.turn == 0, recent=self.planner_recent, outcome=outcome)
        return head + hist + [{"role": "user", "content": user}]

    def _record_planner(self, player_input: str, plan: dict, accepted: list[str], cast: set[str]) -> None:
        """Planner-side record of a committed turn (a zone with personas only): the player's action, the plan the engine
        validated, and the outcome it confirmed (flags it established, NPCs that were actually on stage)."""
        names = {n.id: n.name for n in self.world.npcs}
        self.planner_history += [{"role": "user", "content": player_input},
                                 {"role": "assistant", "content": dump_json(plan)}]
        self.planner_recent = " ".join(str(plan.get(k, "")) for k in ("player_intent", "beat"))
        self.last_outcome = {"成立旗標": list(accepted), "實際在場": [names[i] for i in sorted(cast) if i in names]}

    def _ids(self, names) -> tuple[set[str], bool]:
        """(canonical ids that may appear now, whether any string entry named someone who may not).
        Non-string entries are ignored here (the shape check rejects them); every string is judged."""
        eligible = {n.id for n in speakable(self.world)}
        ids, dropped = set(), False
        for x in names if isinstance(names, list) else []:
            if not isinstance(x, str):
                continue
            npc = canonical_speaker(self.world, x)
            if npc and npc.id in eligible:
                ids.add(npc.id)
            else:
                dropped = True
        return ids, dropped

    def _writer_cast_problem(self, obj, stage: set[str] | None) -> list[str]:
        """The writer's cast, judged like the planner's and before any format check: a name in `present` or a speaker of
        `dialogue` that is no NPC who may appear now (unknown, or gated), or, with a plan, one outside the validated stage,
        discards the whole turn, whatever container a malformed reply brings it in (`proposed_names`). An NPC of the cast
        missing from `present` is not judged here: the shape check retries it (and a flag's NPC left out is
        `_left_out`'s retry), as it retries an allowed name in a malformed container. Entries that are not strings are
        the shape check's too."""
        if not isinstance(obj, dict):
            return []
        ids, dropped = self._ids(proposed_names(obj, ("present", "dialogue")))
        if dropped or (stage is not None and ids - stage):
            return ["敘事者安排了不得登場的人物"]
        return []

    def _flag_problem(self, obj, cast: set[str], plan_flags: list[str] | None) -> list[str]:
        """Flag-related problems of a parsed response. Any problem here discards the whole turn:
        a rejected outcome never gets a second attempt within the same turn."""
        if not isinstance(obj, dict):
            return []
        if plan_flags is not None:                       # writer in plan mode
            if "set_flags" in obj:
                return ["set_flags（計畫模式下敘事者不得提案旗標）"]
            proposals = plan_flags
        else:                                            # planner, or writer with --no-plan: set_flags is required
            if "set_flags" not in obj:
                return ["set_flags（缺少必填欄位）"]
            proposals = obj["set_flags"]
            if not isinstance(proposals, list) or not all(isinstance(x, str) for x in proposals):
                return ["set_flags（格式錯誤）"]
        if len(proposals) > 1:
            return ["set_flags（每回合最多一個）"]
        return self.world.check_flags(proposals, cast=cast)[1]

    def _plan(self, pmsgs: list[dict], notes: list[str]) -> tuple[dict, set[str]] | str:
        """Plan and gatekeep BEFORE the writer sees anything. `pmsgs` is the planner's request. Format and transport
        problems are retried; any flag or cast rejection discards the turn. (plan, validated stage), or the cause of the
        discard (`TurnResult.cause`): "service" when the last attempt could not reach the model, else "refused"."""
        failed = "refused"
        for _ in range(self.attempts):
            failed = "refused"
            schema = plan_schema(self.world)
            malformed = False
            try:
                plan = normalize_names(self.world, unwrap(self.llm.chat_json(pmsgs, schema, "turn_plan", temperature=0.3)),
                                       ("on_stage",))
            except DuplicateKeyError:
                notes.append("（規劃輸出損壞：JSON 物件含重複的鍵）")
                return "refused"
            except WrappedTooDeep:                       # what it holds cannot be judged: refused as it is
                notes.append("（規劃輸出損壞：JSON 物件包在太多層陣列裡，無法判讀）")
                return "refused"
            except (MalformedResponse, UnusableResponse) as e:  # judge the object that was found, then reject the response
                plan, malformed = normalize_names(self.world, e.candidate, ("on_stage",)), True
            except DECODE_ERRORS:
                plan = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                failed = "service"
                continue
            if isinstance(plan, dict):
                stage, dropped = self._ids(proposed_names(plan, ("on_stage",)))   # whatever container holds them
                problems = self._flag_problem(plan, stage, None) + (["安排了不得登場的人物"] if dropped else [])
                if problems:
                    notes.append("⛔ 守門拒絕規劃（" + "、".join(problems) + "），本回合作廢")
                    return "refused"
                if not malformed and valid_plan(plan, shape_schema(schema)):
                    names = {n.id: n.name for n in self.world.npcs}
                    return {**plan, "on_stage": [names[i] for i in sorted(stage)]}, stage
            notes.append("（規劃格式不符 schema，要求重寫）")
            pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + "規劃格式不正確，請照 schema 重新輸出。"}]
        return failed

    def _scene(self, obj: dict) -> tuple[dict, set[str]]:
        """Drop quote-only lines; map names to canonical ids. Returns (turn, ids present)."""
        present = {canonical_speaker(self.world, x).id for x in obj.get("present", [])}
        lines = [{"speaker": d["speaker"], "line": d["line"]} for d in obj.get("dialogue", [])
                 if has_visible_text(clean_line(d["line"]))]
        return {**obj, "dialogue": lines}, present

    def _discard(self, notes: list[str], cause: str = "refused") -> "TurnResult":
        return TurnResult("discarded", "", (), tuple(notes), self.world.snapshot(), cause)

    # ------------------------------------------------------------------ memory

    def _recall_query(self, text: str, lanes: bool) -> RecallQuery:
        """The query of one turn's recalls, every NPC of the turn asked with it: with the second lane, one RecallBudget
        for all of them (the embedding calls of the whole turn)."""
        return RecallQuery(text, now_minute=self.world.minute, half_life=max(1, self.world.cycle_minutes()),
                           embedding=getattr(self.models, "embedding", None) if lanes else None,
                           decision=getattr(self.models, "decision", None) if lanes else None,
                           budget=RecallBudget() if lanes else None)

    def _recall(self, ids: list[str], text: str, lanes: bool, notes: list[str] | None) -> str:
        """The memory block of the NPCs `ids` (those that keep memory) for one writer request, recalled for `text`, and
        the texts it holds kept for the echo guard. A failure of the query itself: no memory this turn, and a note; a
        failure of one NPC's memory (a vendor whose zone states no id, a broken file): no memory of that NPC this turn,
        and a note naming it, the others recalled as usual (notes only when `notes` is given)."""
        self._recalled = []
        by_id = {n.id: n for n in self.world.npcs}
        wanted = [by_id[i] for i in ids if i in by_id and self.memory_policy.records(i)]
        if self.memory is None or not wanted:
            return ""
        try:
            query = self._recall_query(text, lanes)
        except Exception as failure:              # memory is an aid: the turn goes on without it
            if notes is not None:
                notes.append(f"（記憶：本回合不帶記憶（{error_category(failure)}））")
            return ""
        blocks, recalled = [], []
        for npc in wanted:
            try:
                # a tier without core impressions (VENDOR) never shows one, whatever a core.md of it holds
                core = self.memory.core(npc.id) if self.memory_policy.rule(npc.id).core else ""
                found = self.memory.recall(npc.id, query)
                shown = core_in_prompt(core)              # what the request carries of the core, and no more
                in_core = cited(shown)
                kept = [item for item in found if item.event.id not in in_core]     # the request's core says it
                block = memory_block(self.world, npc, core, kept) if shown or kept else ""
            except Exception as failure:          # that NPC's memory is left out this turn; the others are not
                if notes is not None:
                    notes.append(f"（記憶：{npc.name}本回合不帶記憶（{error_category(failure)}））")
                continue
            if notes is not None:
                notes.extend(getattr(found, "notes", []))
            if block:
                blocks.append(block)
                recalled += [item.text for item in kept] + [line for line in shown.split("\n") if line.strip()]
        self._recalled = recalled
        return "\n\n".join(blocks)

    def _remember(self, player_input: str, plan: dict | None, scene: dict, cast: set[str], flags: list[str],
                  notes: list[str]) -> None:
        """Record what a committed turn's cast witnessed and was told (`turn_events`). A failure to make the events: no
        memory of the turn, and a note; a failure of one NPC's memory: the rest of that NPC's events of the turn are
        not recorded, and a note naming it, the others recorded as usual."""
        if not self.remembers():
            return
        try:                                      # the turn is committed: whatever fails here only costs the memory
            events = turn_events(self.world, turn=self.turn, minute=self.world.minute, cast=cast,
                                 records=self.memory_policy.records, player_input=player_input, plan=plan, scene=scene,
                                 flags=flags, recalled=self._recalled)
        except Exception as failure:              # the turn is committed whatever the memory does
            notes.append(f"（記憶：本回合沒有寫入記憶（{error_category(failure)}））")
            return
        names = {n.id: n.name for n in self.world.npcs}
        failed: set[str] = set()
        for event in events:
            if event.npc_id in failed:
                continue
            try:
                self.memory.record(event)
            except Exception as failure:          # that NPC's memory of the turn is lost; the others' is not
                failed.add(event.npc_id)
                notes.append(f"（記憶：{names.get(event.npc_id, event.npc_id)}本回合沒有寫入記憶"
                             f"（{error_category(failure)}））")

    @property
    def consolidated_day(self) -> int:
        """The last day (loop of the world's main cycle) whose end was handled: a day after it that has ended is
        consolidated at the start of the next `act()` or `advance()`. What a save keeps, so that a session resumed from
        it (`resume`) owes exactly what this one owed."""
        return self._day

    def save_opened(self) -> None:
        """A save is this session's commit point and has no world yet (a new save): a day is consolidated only once a
        world save that succeeded covers its end (`saved`)."""
        self._saved = True
        self._saved_minute = None

    def saved(self, minute: int) -> None:
        """A world save of this session succeeded (or a save was resumed) and holds the world at `minute`: a day
        whose end that minute covers may be consolidated."""
        self._saved = True
        self._saved_minute = minute

    def _covers(self, day: int) -> bool:
        """Whether the last world save that succeeded holds the world in `day` or a later one: a day whose end it
        covers may be consolidated. A session without a save consolidates as it always did; a save with nothing
        written yet covers no day."""
        if not self._saved:
            return True
        return (self._saved_minute is not None
                and self._saved_minute // self.world.cycle_minutes() >= day)

    def _end_of_day(self, notes: list[str]) -> None:
        """When the world's main cycle has completed a loop since the last look, consolidate every NPC that keeps memory
        (a store skips one with nothing new). Called at the start of `act` and `advance` only: what a turn or a wait
        recorded is consolidated after the world save that commits it, so a consolidation never folds a committed
        event into one of a turn whose world save may still fail; in a session with a save, a day is consolidated
        only once the last world save that succeeded covers its end, so a failed save leaves no change behind. The
        last look is `consolidated_day`: this session's own, or the one of the save it resumed."""
        day = self.world.phase()[2]
        if day <= self._day:
            self._day = day
            return
        if self.remembers() and not self._covers(day):
            return                         # the day is owed again at the next look once a save covers its end
        self._day = day
        if not self.remembers():
            return
        for npc in sorted(self.world.npcs, key=lambda n: n.id):
            if not self.memory_policy.records(npc.id):
                continue
            extra = {"half_life": max(1, self.world.cycle_minutes())} if self._takes_half_life() else {}
            try:
                report = self.memory.consolidate(npc.id, now_minute=self.world.minute, models=self.models, **extra)
            except Exception as failure:
                notes.append(f"（記憶：{npc.name}的記憶整理失敗（{error_category(failure)}））")
                continue
            self.memory_reports.append(report)
            if getattr(report, "status", None) == "conflict":
                notes.append(f"（記憶：{npc.name}的記憶檔在整理時被改動，留待下一次整理）")

    def _takes_half_life(self) -> bool:
        """Whether the store's consolidate() takes `half_life` (the contract's minimum does not)."""
        return _takes(self.memory.consolidate, "half_life")

    def rewind_memory(self, turn: int) -> list[str]:
        """Bring the session's memory back to the world save of `turn`. The world save is the commit point: whatever the
        store holds of a later turn (recorded before a world save that failed, or by a process that ended before its
        world save, or after an older save that was put back) is discarded, by the store's `discard_after` (with the
        world's day length as the half life its core impressions are rebuilt with). The notes for the player: how many
        memories went, or what could not be done (an NPC whose memory could not be brought back is left out of every
        turn until it can be: a memory failure never blocks a turn). A store without `discard_after` is left as it is."""
        discard = getattr(self.memory, "discard_after", None) if self.memory is not None else None
        if discard is None:
            return []
        extra = {"half_life": max(1, self.world.cycle_minutes())} if _takes(discard, "half_life") else {}
        try:
            gone = discard(turn, **extra)
        except Exception as failure:              # those NPCs are refused until they can be brought back
            return [f"（記憶：比存檔新的記憶沒有全部丟棄（{error_category(failure)}），沒丟掉的 NPC 先不帶記憶）"]
        if isinstance(gone, int) and not isinstance(gone, bool) and gone > 0:
            return [f"（記憶：比存檔新的 {gone} 筆記憶已丟棄：存檔是第 {turn} 回合）"]
        return []

    def advance(self, minutes: int) -> list[str]:
        """Move the clock on outside a turn (a wait); first the notes of the end of a day that ended before it (a day this
        wait ends is consolidated at the start of the next turn or wait, after the world save of this one)."""
        notes: list[str] = []
        self._end_of_day(notes)
        self.world.advance(minutes)
        return notes

    def resume(self, snapshot: dict, turn: int, consolidated_day: int | None = None) -> list[str]:
        """Set the session to a saved state: the world restored from `snapshot` (ValueError when it does not fit, and
        nothing changes) and `turn` turns played. What the session held of the turns it played before (both histories,
        the planner's last text, the last plan and outcome, what was recalled) belongs to a timeline that is gone and is
        dropped. `consolidated_day` is the save's last day whose end was handled (`consolidated_day`): a day after it
        that has ended (the last line before the save ended it) is consolidated at the start of the next `act()` or
        `advance()`, as it would have been had the session that wrote the save gone on; without one (a save that holds
        none), or past the day the world is in (a pack whose days grew longer), the day the world is in counts as
        handled. And the memory is brought back to that save, what it holds of a later turn discarded
        (`rewind_memory`). The notes of the memory (none when nothing went)."""
        if isinstance(turn, bool) or not isinstance(turn, int) or turn < 0:
            raise ValueError("turn must be an integer that is not negative")
        if consolidated_day is not None and (isinstance(consolidated_day, bool) or not isinstance(consolidated_day, int)
                                             or consolidated_day < 0):
            raise ValueError("consolidated_day must be an integer that is not negative")
        self.world.restore(snapshot)
        self.turn = turn
        self.history, self.planner_history, self.planner_recent = [], [], ""
        self.last_outcome, self.last_plan, self._recalled = None, None, []
        day = self.world.phase()[2]
        self._day = day if consolidated_day is None else min(consolidated_day, day)
        self.saved(self.world.minute)       # this session rests on a save: its world minute is one that succeeded
        return self.rewind_memory(turn)

    def _violation(self, text: str, prev: str) -> str | None:
        if self.world.zone.magic_system == "none":
            hits = magic_violations(text)
            if hits:
                return "上一段出現了魔法描寫（" + "；".join(hits[:3]) + "），本世界沒有魔法。請用武器、技藝、道具或物理機關重寫。"
        if too_similar(text, prev):
            return "這段和上一回合幾乎相同。請根據玩家這次的行動寫出新的進展。"
        return None

    def _left_out(self, flags: list[str], shown: set[str]) -> str | None:
        """Plan mode: the validated stage decides whether a flag holds, but the scene the writer wrote must still show the
        NPCs that flag needs (`npc_present`), as it must on a run without a plan. A `present` that leaves one out
        contradicts the plan: it is prose, rewritten like the magic check's, and the turn is discarded when the attempts
        run out. The writer can already void a turn that way, so persona text gains no say over which flag holds."""
        names = {n.id: n.name for n in self.world.npcs}
        needed = sorted({i for f in flags for i in self.world.rules.get(f, {}).get("npc_present", [])} - shown)
        if not needed:
            return None
        return ("上一段沒有把本回合旗標需要在場的人物寫進場景。請讓他們出現在場景中，並列入 present："
                + dump_json([names.get(i, i) for i in needed]) + "。")

    def preview(self, player_input: str) -> dict:
        """The requests a turn on `player_input` would send, and nothing is sent: `planner` (its messages and schema, None
        without a planner) and `writer` (its messages and schema). The planner's answer is not known, so the writer's
        request ends with a placeholder plan; its schema lists every NPC who may appear (in play it is the validated cast).
        In a zone with personas the preview shows the persona block of every NPC that has one, where play attaches only
        those on stage, and `note` says so (None otherwise)."""
        world = self.world
        cast = [n.name for n in speakable(world)]
        shown = cast + [n.name for n in world.npcs if n.id in world.personas and n.name not in cast]
        recalled = ""
        if self.plan and self.memory is not None:     # the first lane only: a dry run calls no model
            ids = [canonical_speaker(world, name).id for name in shown]
            recalled = self._recall(ids, recall_text(player_input, None, shown), False, None)
        msgs = self.writer_messages(player_input, shown, recalled) if self.plan else self.messages_for(player_input)
        planner = None
        if self.plan:
            planner = {"messages": self.planner_messages(player_input), "schema": plan_schema(world)}
            placeholder = {"player_intent": "<planner output>", "beat": "<planner output>", "progress": "推進劇情",
                           "on_stage": [], "set_flags": []}
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n"
                        + dump_json(placeholder) + "\n（以上為預覽用的佔位規劃）"}
        note = ("（預覽：人格檔案區塊對所有有人格檔案的 NPC 都印出；實際遊玩時只附本回合登場的 NPC。）"
                if self.plan and shown != cast else None)
        return {"planner": planner, "writer": {"messages": msgs, "schema": turn_schema(world, cast, with_flags=not self.plan)},
                "note": note}

    def act(self, player_input: str, *, advance: bool = True) -> "TurnResult":
        """Play one turn on `player_input`. A turn the gatekeeper refuses is discarded and changes nothing; a committed
        one sets at most one flag, records the history and (with `advance`) moves the clock on."""
        if not is_configured(self.llm):
            raise RuntimeError("--base-url and --model are required to play; use --dry-run to inspect prompts")
        notes: list[str] = []
        self._recalled = []
        self._end_of_day(notes)     # a day that ended in the last turn or wait, after its world save
        plan, stage = None, None    # stage: the cast the planner was validated for; with a plan it alone decides who is present
        if self.plan:
            planned = self._plan(self.planner_messages(player_input), notes)
            if isinstance(planned, str):
                return self._discard(notes, planned)
            plan, stage = planned
            cast_names = list(plan.get("on_stage") or [])
            recalled = ""
            if self.memory is not None:
                ids = [canonical_speaker(self.world, name).id for name in cast_names]
                recalled = self._recall(ids, recall_text(player_input, plan, cast_names), True, notes)
            msgs = self.writer_messages(player_input, cast_names, recalled)
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n" + dump_json(plan)}
        else:
            cast_names = [n.name for n in speakable(self.world)]
            # The flag proposer must not read persona text: in this mode the writer decides whether a
            # trigger was met, so it gets exactly the request it would get in a zone without personas.
            msgs = self.messages_for(player_input)
        schema = turn_schema(self.world, cast_names, with_flags=not self.plan)
        prev = self.history[-1]["content"] if self.history else ""
        plan_flags = list(plan.get("set_flags") or []) if plan else None
        obj, text, cast, accepted_preview, failed = None, "", set(), [], "refused"
        for attempt in range(self.attempts):  # retries only for format, prose and transport problems
            raw, malformed, echo, failed = None, False, True, "refused"     # echo: whether `raw` may be sent back with a retry note
            try:
                raw = normalize_names(self.world, unwrap(self.llm.chat_json(msgs, schema, "turn")), ("present", "dialogue"))
            except DuplicateKeyError:
                notes.append("（敘事輸出損壞：JSON 物件含重複的鍵）")
                return self._discard(notes)
            except WrappedTooDeep:          # what it holds cannot be judged: refused as it is, never retried
                notes.append("（敘事輸出損壞：JSON 物件包在太多層陣列裡，無法判讀）")
                return self._discard(notes)
            except MalformedResponse as e:  # judge the inner object, then reject the wrapper
                raw, malformed = normalize_names(self.world, e.candidate, ("present", "dialogue")), True
            except UnusableResponse as e:   # judge what could be decoded, then reject it; it is never repeated to the model
                raw, malformed, echo = normalize_names(self.world, e.candidate, ("present", "dialogue")), True, False
            except DECODE_ERRORS:
                raw = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                failed = "service"
                continue
            problem = "上一段輸出格式不正確，請照 schema 重新輸出。"
            if isinstance(raw, dict):
                # With a plan the validated stage is the cast; the writer's `present` can only narrow who speaks (a flag
                # that needs someone on stage still needs him in it: `_left_out`). Without a plan the writer's `present`
                # is the only cast there is.
                cast_now = stage if stage is not None else self._ids(proposed_names(raw, ("present",)))[0]
                flag_problems = self._flag_problem(raw, cast_now, plan_flags) + self._writer_cast_problem(raw, stage)
                if flag_problems:  # never retried: the rejected outcome (a flag, the cast) gets no second attempt this turn
                    notes.append("⛔ 守門拒絕（" + "、".join(flag_problems) + "），本回合作廢")
                    return self._discard(notes)
                if not malformed and valid_turn(raw, shape_schema(schema)):
                    cand, shown = self._scene(raw)
                    cast = shown if stage is None else stage
                    text = render_turn(cand)
                    problem = self._violation(text, prev)
                    if problem is None:
                        proposals = plan_flags if plan_flags is not None else list(cand.get("set_flags") or [])
                        accepted_preview, _ = self.world.check_flags(proposals, cast=cast)
                        problem = self._left_out(accepted_preview, shown) if stage is not None else None
                    if problem is None:
                        obj = cand
                        break
                else:
                    problem = "上一段輸出不符合 schema（必填欄位、未知欄位、人物名單或選項數），請重新輸出。"
            notes.append("（引擎退回：" + problem.split("。")[0][:60] + "）")
            if attempt + 1 < self.attempts:
                if raw is not None and echo:
                    msgs = msgs + [{"role": "assistant", "content": json.dumps(_jsonable(raw), ensure_ascii=False)}]
                msgs = msgs + [{"role": "user", "content": SEC_NOTE + problem}]
        if obj is None:             # the attempts ran out: on a model that could not be reached, or on a bad answer
            return self._discard(notes, failed)
        final_ok, final_rej = self.world.check_flags(accepted_preview, cast=cast)  # revalidate before committing
        if final_rej:
            return self._discard(notes + ["（最終檢查拒絕：" + ", ".join(final_rej) + "）"])
        accepted, rejected = self.world.commit_flags(final_ok, cast=cast)
        if rejected:  # the commit itself is the final decision
            self.world.flags -= set(accepted)
            return self._discard(notes + ["（提交時被拒絕：" + ", ".join(rejected) + "）"])
        if accepted:
            notes.append("✅ 旗標成立：" + ", ".join(accepted))
        self.last_plan = plan
        self.world.last_reply = text[-LAST_REPLY_CHARS:]
        self.history += [{"role": "user", "content": player_input}, {"role": "assistant", "content": text}]
        if plan is not None and (self.world.personas or self.remembers()):
            self._record_planner(player_input, plan, accepted, cast)
        self.turn += 1
        if self.memory is not None:
            self._remember(player_input, plan, obj, cast, accepted, notes)
        if advance:                 # a day this ends is consolidated at the start of the next turn or wait
            self.world.advance(self.minutes_per_turn)
        return TurnResult("committed", text, tuple(accepted), tuple(notes), self.world.snapshot())


def _takes(method, name: str) -> bool:
    """Whether `method` takes the keyword argument `name` (a store's own method may not)."""
    try:
        parameters = inspect.signature(method).parameters.values()
    except (TypeError, ValueError):
        return False
    return any(p.name == name or p.kind is inspect.Parameter.VAR_KEYWORD for p in parameters)
