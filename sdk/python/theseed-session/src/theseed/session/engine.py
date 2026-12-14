"""The turn engine: planner → gatekeeper → writer → gatekeeper → commit.

The engine owns the state and the models only propose. A plan is gatekept before the writer sees anything; any flag or
cast rejection discards the whole turn at once (a rejected outcome never gets a second attempt), while format, prose and
transport problems are retried within a small budget. A discarded turn changes nothing.
"""

from __future__ import annotations

import json
from dataclasses import dataclass

from theseed.core.errors import DuplicateKeyError, MalformedResponse, UnusableResponse
from theseed.core.sections import SEC_NOTE, SEC_PLAN
from theseed.core.text import _jsonable, dump_json, has_visible_text
from theseed.llm.client import DECODE_ERRORS, TRANSPORT_ERRORS, error_category
from theseed.llm.contracts import is_configured
from theseed.llm.replies import unwrap
from theseed.world.state import World, canonical_speaker, speakable

from .gate import (clean_line, magic_violations, normalize_names, plan_schema, render_turn, shape_schema, too_similar,
                   turn_schema, valid_plan, valid_turn)
from .prompts import (MAGIC_RULES, PERSONA_RULE, PLANNER_PROMPT, SYSTEM_RULES, WRITER_FLAG_RULE, build_turn_message,
                      persona_prompt_block)

DISCARDED_TURN = "（引擎：本回合不符合世界規則，已作廢，世界狀態沒有改變。請換一個行動。）"


@dataclass(frozen=True)
class TurnResult:
    """What one turn did. `status` is "committed" or "discarded" (a discarded turn changed nothing); `text` is what the
    player is shown (empty when discarded); `flags_set` holds the world flag the turn established, if any; `notes` are the
    engine's own lines about the turn (retries, refusals, the flag), in order. `world_snapshot` is `World.snapshot()` after
    the turn (for a discarded turn, the unchanged state): what a save file stores."""

    status: str
    text: str
    flags_set: tuple[str, ...] = ()
    notes: tuple[str, ...] = ()
    world_snapshot: dict | None = None

    @property
    def committed(self) -> bool:
        return self.status == "committed"

    def render(self) -> str:
        """The turn as the command line prints it: the text and then the notes, or the notice of a discarded turn and
        then the notes."""
        if self.status == "discarded":
            return DISCARDED_TURN + ("\n" + "\n".join(self.notes) if self.notes else "")
        return self.text + ("\n\n" + "\n".join(self.notes) if self.notes else "")


class Session:
    """One play session over one world: planner → gatekeeper → writer → gatekeeper → commit, a turn at a time.

    `models` is the text model (a `TextGeneration`, or any object with its `chat_json`), or an object that carries one as
    `.text`; None or an unconfigured model can preview a turn but not play one. `plan=False` skips the planner (the
    writer then proposes flags itself and never sees persona text). `memory` is reserved for NPC memory and is accepted
    and ignored for now. `act()` plays a turn and returns a TurnResult; `preview()` returns the requests a turn would
    send, without sending anything.
    """

    def __init__(self, world: World, models, *, memory=None, plan: bool = True, attempts: int = 2,
                 history_turns: int = 6, minutes_per_turn: int = 5):
        llm = models if models is None or hasattr(models, "chat_json") else getattr(models, "text", None)
        self.models, self.memory = models, memory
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

    def messages_for(self, player_input: str, persona_block: str = "") -> list[dict]:
        hist = self.history[-2 * self.history_turns:] if self.history_turns else []
        return ([{"role": "system", "content": self.system_prompt()}] + hist
                + [{"role": "user",
                    "content": build_turn_message(self.world, player_input, self.turn == 0, persona_block)}])

    def writer_messages(self, player_input: str, cast_names: list[str]) -> list[dict]:
        """The plan-mode writer's messages. Persona bodies are characterization data for the cast members
        that have one; the block sits before 【玩家行動】 (the player's line and the validated plan stay
        last), and no guard reads this text. In a zone that has personas every such request carries the rule that keeps
        the NPC card on top, block or not: the writer's earlier prose is in its history and can echo persona text
        after the persona has left the cast. With --no-plan the writer also proposes flags, so `act` calls
        `messages_for` instead."""
        msgs = self.messages_for(player_input, persona_block=persona_prompt_block(self.world, cast_names))
        if self.world.personas:
            msgs[0] = {"role": "system", "content": msgs[0]["content"] + "\n" + PERSONA_RULE}
        return msgs

    def planner_messages(self, player_input: str) -> list[dict]:
        """The planner's whole request. Without personas it is what it always was: the engine state, the writer's history
        and the player's line. With personas it is built from the engine state, the author's data, the player's actions,
        the plans the engine validated and what the engine confirmed: never from the writer's history or reply (the
        writer may echo persona text, and persona text is for the writer only), and never with a persona block."""
        head = [{"role": "system", "content": PLANNER_PROMPT + "\n世界規則：" + self.magic_rule()}]
        if not self.world.personas:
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

    def _plan(self, pmsgs: list[dict], notes: list[str]) -> tuple[dict, set[str]] | None:
        """Plan and gatekeep BEFORE the writer sees anything. `pmsgs` is the planner's request. Format problems
        are retried; any flag or cast rejection discards the turn."""
        for _ in range(self.attempts):
            schema = plan_schema(self.world)
            malformed = False
            try:
                plan = normalize_names(self.world, unwrap(self.llm.chat_json(pmsgs, schema, "turn_plan", temperature=0.3)),
                                       ("on_stage",))
            except DuplicateKeyError:
                notes.append("（規劃輸出損壞：JSON 物件含重複的鍵）")
                return None
            except (MalformedResponse, UnusableResponse) as e:  # judge the object that was found, then reject the response
                plan, malformed = normalize_names(self.world, e.candidate, ("on_stage",)), True
            except DECODE_ERRORS:
                plan = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                continue
            if isinstance(plan, dict):
                stage, dropped = self._ids(plan.get("on_stage", []))
                problems = self._flag_problem(plan, stage, None) + (["安排了不得登場的人物"] if dropped else [])
                if problems:
                    notes.append("⛔ 守門拒絕規劃（" + "、".join(problems) + "），本回合作廢")
                    return None
                if not malformed and valid_plan(plan, shape_schema(schema)):
                    names = {n.id: n.name for n in self.world.npcs}
                    return {**plan, "on_stage": [names[i] for i in sorted(stage)]}, stage
            notes.append("（規劃格式不符 schema，要求重寫）")
            pmsgs = pmsgs + [{"role": "user", "content": SEC_NOTE + "規劃格式不正確，請照 schema 重新輸出。"}]
        return None

    def _scene(self, obj: dict) -> tuple[dict, set[str]]:
        """Drop quote-only lines; map names to canonical ids. Returns (turn, ids present)."""
        present = {canonical_speaker(self.world, x).id for x in obj.get("present", [])}
        lines = [{"speaker": d["speaker"], "line": d["line"]} for d in obj.get("dialogue", [])
                 if has_visible_text(clean_line(d["line"]))]
        return {**obj, "dialogue": lines}, present

    def _discard(self, notes: list[str]) -> "TurnResult":
        return TurnResult("discarded", "", (), tuple(notes), self.world.snapshot())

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
        msgs = self.writer_messages(player_input, shown) if self.plan else self.messages_for(player_input)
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
        plan, stage = None, None    # stage: the cast the planner was validated for; with a plan it alone decides who is present
        if self.plan:
            planned = self._plan(self.planner_messages(player_input), notes)
            if planned is None:
                return self._discard(notes)
            plan, stage = planned
            cast_names = list(plan.get("on_stage") or [])
            msgs = self.writer_messages(player_input, cast_names)
            msgs[-1] = {"role": "user", "content": msgs[-1]["content"] + "\n" + SEC_PLAN + "\n" + dump_json(plan)}
        else:
            cast_names = [n.name for n in speakable(self.world)]
            # The flag proposer must not read persona text: in this mode the writer decides whether a
            # trigger was met, so it gets exactly the request it would get in a zone without personas.
            msgs = self.messages_for(player_input)
        schema = turn_schema(self.world, cast_names, with_flags=not self.plan)
        prev = self.history[-1]["content"] if self.history else ""
        plan_flags = list(plan.get("set_flags") or []) if plan else None
        obj, text, cast, accepted_preview = None, "", set(), []
        for attempt in range(self.attempts):  # retries only for format, prose and transport problems
            raw, malformed, echo = None, False, True        # echo: whether `raw` may be sent back with a retry note
            try:
                raw = normalize_names(self.world, unwrap(self.llm.chat_json(msgs, schema, "turn")), ("present", "dialogue"))
            except DuplicateKeyError:
                notes.append("（敘事輸出損壞：JSON 物件含重複的鍵）")
                return self._discard(notes)
            except MalformedResponse as e:  # judge the inner object, then reject the wrapper
                raw, malformed = normalize_names(self.world, e.candidate, ("present", "dialogue")), True
            except UnusableResponse as e:   # judge what could be decoded, then reject it; it is never repeated to the model
                raw, malformed, echo = normalize_names(self.world, e.candidate, ("present", "dialogue")), True, False
            except DECODE_ERRORS:
                raw = None
            except TRANSPORT_ERRORS as e:
                notes.append(f"（模型服務錯誤：{error_category(e)}）")
                continue
            problem = "上一段輸出格式不正確，請照 schema 重新輸出。"
            if isinstance(raw, dict):
                # With a plan the validated stage is the cast; the writer's `present` can only narrow who speaks (a flag
                # that needs someone on stage still needs him in it: `_left_out`). Without a plan the writer's `present`
                # is the only cast there is.
                flag_problems = self._flag_problem(raw, stage if stage is not None else self._ids(raw.get("present", []))[0],
                                                   plan_flags)
                if flag_problems:  # never retried: the rejected outcome gets no second attempt this turn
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
        if obj is None:
            return self._discard(notes)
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
        self.world.last_reply = text[-600:]
        self.history += [{"role": "user", "content": player_input}, {"role": "assistant", "content": text}]
        if plan is not None and self.world.personas:
            self._record_planner(player_input, plan, accepted, cast)
        self.turn += 1
        if advance:
            self.world.advance(self.minutes_per_turn)
        return TurnResult("committed", text, tuple(accepted), tuple(notes), self.world.snapshot())
