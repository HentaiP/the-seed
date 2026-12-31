#!/usr/bin/env python3
"""Turns of one zone beside each other (`SharedWorld(zone_turns=...)`, RFC-0003 §2.6): how many run at a time, who is first when
two are after the same thing, what the other is told then, and the end of a day, which one turn handles alone.

    python sdk/python/tests/test_zone_turns.py
"""

from __future__ import annotations

import json
import random
import re
import shutil
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in reversed([str(p) for p in sorted(HERE.parent.glob("*/src"))]):
    if _src not in sys.path:
        sys.path.insert(0, _src)
sys.path.insert(0, str(HERE))

from test_shared_world import BELL, LIT, RELIC, SharedCase, contents, plan, scene  # noqa: E402

from theseed.core.sections import SEC_ELSEWHERE, SEC_MEANWHILE  # noqa: E402
from theseed.llm import FakeEmbedding, FakeText, ModelSet  # noqa: E402
from theseed.session.prompts import GONE_RULE, MEANWHILE_RULE, TAKEN_RULE  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.gate import FROM_MEMORY, MEMORY_BEAT  # noqa: E402
from theseed.session.shared import SharedWorld, SharedWorldError  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402

DAY = 24 * 60
KEEPER = "npc-harbor-keeper"
TIERS = {KEEPER: "COMPANION"}
SCENES = ("海風吹過堤面，遠處傳來水聲。", "雲影慢慢移過石階。", "有人在屋簷下收起漁網。", "一只水桶滾過你腳邊，停在牆角。", "燈火照著濕亮的石板。", "海鳥落在欄杆上，又飛走了。")


class Meeting:
    """Where the models of several turns wait for each other: `together` of them have to be inside at once (or `patience`
    seconds pass), and how many ever were is `most`."""

    def __init__(self, together: int = 1, patience: float = 5.0):
        self.together, self.patience = together, patience
        self.inside = self.most = 0
        self.cond = threading.Condition()

    def model(self, *replies, at: int = 1) -> "Waiting":
        return Waiting(self, replies, at)


class Waiting:
    """A scripted text model that meets the others at its `at`th call."""

    def __init__(self, meeting: Meeting, replies, at: int):
        self.meeting, self.inner, self.at = meeting, FakeText([{"reply": r} for r in replies]), at

    def capabilities(self):
        return self.inner.capabilities()

    @property
    def requests(self) -> list[str]:
        return [contents(call["messages"]) for call in self.inner.calls]

    def chat_json(self, messages, schema, name, temperature=None):
        m = self.meeting
        with m.cond:
            m.inside += 1
            m.most = max(m.most, m.inside)
            m.cond.notify_all()
            if len(self.inner.calls) + 1 == self.at:
                m.cond.wait_for(lambda: m.most >= m.together, m.patience)
        try:
            return self.inner.chat_json(messages, schema, name, temperature)
        finally:
            with m.cond:
                m.inside -= 1


class ZoneCase(SharedCase):
    def world(self, turns: int, players: int, **kw) -> SharedWorld:
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, npc_tiers=TIERS, zone_turns=turns, **kw)
        self.addCleanup(w.close)
        for i in range(players):
            w.add_player(f"p{i}", f"旅人{i}號", "zone-a")
        return w

    def play(self, w: SharedWorld, turns: dict, again=None) -> dict:
        """{player: (their line, their model)} -> {player: the result}, all sent at once."""
        out: dict = {}

        def one(pid, line, model):
            try:
                out[pid] = w.act(pid, line, model, again=again)
            except BaseException as failure:      # noqa: BLE001 - shown by the assertion that looks for it
                out[pid] = failure
        threads = [threading.Thread(target=one, args=(pid, *turn)) for pid, turn in turns.items()]
        for t in threads:
            t.start()
        for t in threads:
            t.join(60)
        self.assertEqual(set(out), set(turns))
        for pid, result in out.items():
            self.assertFalse(isinstance(result, BaseException), (pid, result))
        return out

    def plain(self, i: int) -> list:
        return [plan(f"第{i}件小事"), scene(SCENES[i % len(SCENES)] + f"這是第{i}次。")]

    def reopened(self) -> SharedWorld:
        return self.on_disk(npc_tiers=TIERS)


class HowManyTests(ZoneCase):
    def test_so_many_at_a_time_and_no_more(self):
        for turns, met in ((1, 1), (3, 3)):
            with self.subTest(turns=turns):
                self.setUp()
                w, meeting = self.world(turns, 6), Meeting(together=turns + 1, patience=0.3)
                done = self.play(w, {f"p{i}": ("我四下走走。", meeting.model(*self.plain(i))) for i in range(6)})
                self.assertEqual({r.status for r in done.values()}, {"committed"})
                self.assertEqual((meeting.most, w.layer.turn), (met, 6))

    def test_each_is_whole_and_the_save_opens(self):
        """A crowd over a save: every turn is counted once, in the world, in its player's file and in the memory of the NPC they
        spoke to."""
        w = self.world(8, 8)
        for round_ in range(4):
            done = self.play(w, {f"p{i}": (f"我和老船家說第{round_}{i}句話。", Meeting().model(
                plan("和老船家聊天", ["老船家"]), scene(SCENES[(i + round_) % 6] + f"第{round_}{i}次。", ["老船家"], [("老船家", f"第{round_}{i}件事，我記下了。")])))
                for i in range(8)})
            self.assertEqual({r.status for r in done.values()}, {"committed"})
        self.assertEqual(w.layer.turn, 32)
        again = self.reopened()
        self.assertEqual((again.layer.turn, again.layer.commits, again.notes), (32, w.layer.commits, []))
        for i in range(8):
            mine = [e for e in again.memory.events(KEEPER, audience=f"player:p{i}")]
            said = "\n".join(e.text for e in mine)
            for round_ in range(4):
                self.assertIn(f"第{round_}{i}句話", said)
            self.assertFalse([x for x in range(8) if x != i and f"第0{x}句話" in said])
            self.assertEqual(len(again.players[f"p{i}"].talk("zone-a").history), 8)
        turns = [e.turn for e in again.memory.events(KEEPER, audience="world")]
        self.assertEqual(sorted(set(turns)), list(range(1, 33)))

    def test_what_it_may_be(self):
        for bad in (0, -1, True, 1.5, "2", None):
            with self.subTest(bad), self.assertRaises(SharedWorldError):
                SharedWorld.create(self.zones, memory=False, zone_turns=bad)


class SameThingTests(ZoneCase):
    """Two after one thing, their scenes written before either counts."""

    LATE = [plan("發現木箱已經空了"), scene("木箱的蓋子敞著，灰塵上留著一圈乾淨的圓印，裡頭什麼也沒有。")]

    def race(self, first, second, line, *, again, more=()):
        w, meeting = self.world(2, 2), Meeting(together=2)
        models = {"p0": meeting.model(*first, *more, at=2), "p1": meeting.model(*second, *more, at=2)}
        done = self.play(w, {pid: (line, model) for pid, model in models.items()}, again=again)
        return w, done, models

    def test_two_reach_for_the_same_thing_one_has_it_and_the_other_is_told_it_is_gone(self):
        w, done, models = self.race(RELIC, RELIC, "我打開工具間的木箱找銅盤。", again=lambda: True, more=self.LATE)
        self.assertEqual({r.status for r in done.values()}, {"committed"})
        (had,), (late,) = ([p for p, r in done.items() if r.flags_set == flags] for flags in (("relic_found",), ()))
        self.assertIn("銅盤", done[had].text)
        self.assertIn("什麼也沒有", done[late].text)
        self.assertEqual(sum(e["kind"] == "flag" for e in w.layer.events), 1)
        self.assertEqual((len(models[had].requests), len(models[late].requests)), (2, 4))
        for request in models[late].requests[:2] + models[had].requests:
            self.assertNotIn(SEC_MEANWHILE, request)
        for request in models[late].requests[2:]:            # the planner's and the writer's
            self.assertIn(SEC_MEANWHILE, request)
            told = json.loads(request.split(SEC_MEANWHILE + "\n", 1)[1].split("\n", 1)[0])
            self.assertIn(TAKEN_RULE, request)
            self.assertEqual(told, {"已經有人先做到": [w.zones["zone-a"].quests[0].rules["relic_found"]["trigger"]]})
            self.assertNotIn("旅人", request)                    # never who
            self.assertNotIn(had, request)
        self.assertEqual(self.reopened().players[late].turns, 1)       # what was not to be is nowhere in the save
        self.assertNotIn("落灰的木箱裡躺著", json.dumps(self.ledger(f"players/{late}.json"), ensure_ascii=False))

    def test_a_world_that_changed_without_anybody_being_first_is_not_said_to_be_somebodys_doing(self):
        """The clock moved past the only hour a flag may be established in: the hour is another, and no one took anything."""
        rule = self.zones["zone-a"].quests[0].rules["lantern_lit"]
        rule["phases"] = ["morning"]
        w = self.world(2, 1)
        model = Meeting().model(*LIT, plan("天色已經變了"), scene("日頭已經偏西，燈籠還沒有點上。"))
        real = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn" and len(model.requests) == 1:
                w.advance_clock(400)
            return real(messages, schema, name, temperature)
        model.chat_json = chat_json
        result = w.act("p0", "我點亮燈籠。", model, again=lambda: True)
        self.assertEqual((result.status, result.flags_set, len(model.requests)), ("committed", (), 4))
        for request in model.requests[2:]:
            self.assertIn(SEC_MEANWHILE + "\n" + MEANWHILE_RULE, request)
            for word in ("已經有人先做到", TAKEN_RULE, "有人先了一步"):
                self.assertNotIn(word, request)

    def test_the_same_flag_at_once_without_time_for_another_is_void_as_it_always_was(self):
        for again in (None, lambda: False):
            with self.subTest(again=again):
                self.setUp()
                w, done, models = self.race(BELL, BELL, "我敲響港邊的銅鐘。", again=again)
                self.assertEqual(sorted(r.status for r in done.values()), ["committed", "discarded"])
                self.assertEqual(w.layer.turn, 1)
                self.assertEqual({len(m.requests) for m in models.values()}, {2})
                late = next(p for p, r in done.items() if r.status == "discarded")
                self.assertIn("世界狀態已改變", "".join(done[late].notes))
                self.assertEqual(self.reopened().players[late].turns, 0)

    def test_it_is_played_again_once_and_no_more(self):
        """Overtaken the second time as well (the bell, then the disc): void, and there is no third."""
        w, asked, rivals = self.world(2, 2), [], [BELL, RELIC]
        model = Meeting().model(*BELL, *RELIC)
        real = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn":                     # somebody else is done first, each time
                self.assertEqual(w.act("p1", "我先來。", Meeting().model(*rivals.pop(0))).status, "committed")
            return real(messages, schema, name, temperature)
        model.chat_json = chat_json
        result = w.act("p0", "我敲鐘，再找銅盤。", model, again=lambda: asked.append(1) or True)
        self.assertEqual((result.status, len(asked), len(model.requests), rivals), ("discarded", 1, 4, []))
        self.assertEqual((w.layer.turn, w.players["p0"].turns), (2, 0))

    def test_flags_of_their_own_do_not_meet(self):
        """`scope: player`: each lights a lantern of their own, side by side, and nobody is asked twice."""
        w, done, models = self.race(LIT, LIT, "我點亮燈籠。", again=lambda: self.fail("asked"))
        self.assertEqual([r.flags_set for r in done.values()], [("lantern_lit",)] * 2)

    def test_nothing_of_one_is_in_the_turn_of_the_other(self):
        w, meeting = self.world(2, 2), Meeting(together=2)
        models = {f"p{i}": meeting.model(plan(f"暗號{i}{i}{i}", ["老船家"]), scene(SCENES[i], ["老船家"], [("老船家", f"口令{i}{i}{i}。")])) for i in range(2)}
        self.play(w, {f"p{i}": (f"我對老船家說密語{i}{i}{i}。", models[f"p{i}"]) for i in range(2)})
        after = {f"p{i}": FakeText([{"reply": r} for r in self.plain(i)]) for i in range(2)}
        for pid, model in after.items():
            w.act(pid, "我和老船家再聊聊。", model)
        for i in range(2):
            seen = "\n".join(models[f"p{i}"].requests + [contents(c["messages"]) for c in after[f"p{i}"].calls])
            self.assertIn(f"密語{i}{i}{i}", seen)
            for word in ("密語", "暗號", "口令"):
                self.assertNotIn(f"{word}{1 - i}{1 - i}{1 - i}", seen)


class Parrot:
    """A text model that brings a flag about when it may, meets the others before its first scene, and in all it writes says
    again every one of `words` it was sent: whatever it is told stays in what is kept of the turn."""

    def __init__(self, meeting: Meeting, flag: str, words, cast=(), scene_no=0):
        self.meeting, self.flag, self.words, self.cast, self.no = meeting, flag, words, cast, scene_no
        self.requests: list[tuple[str, str]] = []

    def capabilities(self):
        return FakeText([]).capabilities()

    def chat_json(self, messages, schema, name, temperature=None):
        text = contents(messages)
        self.requests.append((name, text))
        heard = "、".join(word for word in self.words if word in text)
        if name == "turn_plan":
            may = self.flag in json.dumps(schema, ensure_ascii=False)
            there = [who for who in self.cast if who in json.dumps(schema["properties"]["on_stage"], ensure_ascii=False)]
            return plan(f"想著{heard}", there, [self.flag] if may else [])
        with self.meeting.cond:
            self.meeting.inside += 1
            self.meeting.most = max(self.meeting.most, self.meeting.inside)
            self.meeting.cond.notify_all()
            self.meeting.cond.wait_for(lambda: self.meeting.most >= self.meeting.together, self.meeting.patience)
        self.no += 1
        return scene(SCENES[self.no % len(SCENES)] + f"聽說{heard}。", [who for who in self.cast if f'"{who}"' in json.dumps(schema, ensure_ascii=False)])


class WhatMayBeSaidTests(ZoneCase):
    """Of what somebody else had done first, no more than the player may know (RFC-0004 §2.4): every kind of world flag the
    pack has is raced for, one after another, and whatever a request holds the models say again."""

    #: a quest of one world flag -> (its front matter, its rule, whether the one who came late may be told what was done: "flag" for no
    #: more than which flag it is, for another quest that everybody knows has it as well, or for its trigger was kept from them all along)
    KINDS = {
        "plain": ("prerequisites: []", "", True),
        "needs a flag that holds": ("prerequisites: []", 'requires_flags: ["harbor_bell_rung"]', True),
        "needs somebody there": ("prerequisites: []", 'npc_present: ["npc-harbor-keeper"]', True),
        "of a quest that waits": ('prerequisites: ["lantern_lit"]', "", False),
        "of a quest whose title names somebody not there yet": ("prerequisites: []", "", False),
        "brought about with somebody not there yet": ("prerequisites: []", "", "flag"),
        "of a quest it ends": ('prerequisites: []\nuntil_flags: ["raced"]', "", False),
        "of a stage it ends": ('prerequisites: []\nduring: ["tide/calm"]', "", False),
        "of a stage it ends, shared with a quest that stays": ('prerequisites: []\nduring: ["tide/calm"]', "", "flag"),
        "of a stage still to come, shared with a quest that is there": ('prerequisites: []\nduring: ["tide/alarm"]', "", "flag"),
        "of the stage that is on, which waits, shared with a quest that is there": ('prerequisites: ["lantern_lit"]\nduring: ["tide/calm"]', "", "flag"),
    }
    TITLE, BODY, HOW, WOLF = "霧堤舊事", "第三次鐘響時現身", "照著燈影走進霧裡", "白狼"

    def quest(self, kind: str) -> tuple[str, ...]:
        """The quest of that kind written into the pack; its words, that no player who may not know of it is to meet."""
        front, rule, _ = self.KINDS[kind]
        title = self.TITLE + (f"與{self.WOLF}" if "title names" in kind else "")
        how = self.HOW + (f"見到{self.WOLF}" if "not there yet" in kind and "title" not in kind else "")
        zone = self.pack / "zones" / "zone-a"
        (zone / "quests" / "quest-raced.md").write_text(f"""---
quest_id: "q-raced"
title: "{title}"
type: "side_story"
zone_id: "zone-a"
recommended_level: 2
repeatable: false
{front}
flag_rules:
  raced:
    scope: "world"
    {rule or "requires_flags: []"}
    trigger: "{how}"
---

# {title}

{self.BODY}。

1. **做到它** → `world_flag.raced = true`
""", "utf-8")
        keeper = (zone / "npcs" / "npc-harbor-keeper.md").read_text("utf-8")
        wolf = re.sub(r"(?m)^name:.*$", f'name: "{self.WOLF}"\nappears_when:\n  requires_flags: ["relic_found"]', keeper.replace(KEEPER, "npc-wolf"), count=1)
        (zone / "npcs" / "npc-wolf.md").write_text(re.sub(r"(?m)^aliases:.*$", "aliases: []", wolf), "utf-8")
        if "stage" in kind:                       # an event whose first stage is over once the flag holds
            (zone / "events").mkdir(exist_ok=True)
            (zone / "events" / "tide.yaml").write_text(json.dumps({
                "schema": "the-seed/world-event/v1", "event_id": "tide", "title": "水不動的那幾天", "stages": [
                    {"id": "calm", "minutes": 500, "signs": [{"say": "水面平得像鏡子。"}], **({"done_when": {"flags": ["raced"]}} if "it ends" in kind else {})},
                    {"id": "alarm", "minutes": 500, "signs": [{"say": "水面底下有什麼繞著船底轉。"}]}]}, ensure_ascii=False), "utf-8")
        if "shared" in kind:
            (zone / "quests" / "quest-daily.md").write_text(
                '---\nquest_id: "q-daily"\ntitle: "看門"\ntype: "side_story"\nzone_id: "zone-a"\n---\n\n把門看好 → `world_flag.raced = true`\n', "utf-8")
        self.zones, self.lock = zones_of_pack(self.pack)
        # (where the quest is open and only how its flag comes about names somebody too soon, the quest itself is told of)
        return (self.HOW, self.WOLF) if kind.startswith("brought about") else (self.TITLE, self.BODY, self.HOW, self.WOLF)

    def raced(self, flag: str, words):
        """(the world, the late player, their model, the first's) after both reached for `flag` at once."""
        w, meeting = self.world(2, 2), Meeting(together=2)
        if flag != "harbor_bell_rung":
            self.assertEqual(w.act("p0", "我敲鐘。", Meeting().model(*BELL)).status, "committed")
        if self.zones["zone-a"].events:
            w.start_event("zone-a", "tide")
        models = {f"p{i}": Parrot(meeting, flag, words, ["老船家"], scene_no=3 * i) for i in range(2)}
        done = self.play(w, {pid: ("我往前走，伸出手。", model) for pid, model in models.items()}, again=lambda: True)
        self.assertEqual({r.status for r in done.values()}, {"committed"}, done)
        self.assertEqual(sorted(r.flags_set for r in done.values()), [(), (flag,)])
        late = next(pid for pid, r in done.items() if not r.flags_set)
        return w, late, models[late]

    def test_every_kind_of_world_flag(self):
        for kind, (_, _, told) in self.KINDS.items():
            self.setUp()
            words = self.quest(kind)
            here = World(self.zones["zone-a"])
            raced = {flag for flag, rule in here.rules.items() if rule.get("scope") == "world"}
            self.assertEqual(raced, {"raced", "relic_found", "harbor_bell_rung"})       # another one: say here whether it is told of
            for flag in sorted(raced if kind == "plain" else {"raced"}):
                with self.subTest(kind=kind, flag=flag):
                    shutil.rmtree(self.save_dir, True)
                    w, late, model = self.raced(flag, words)
                    self.assertEqual([name for name, _ in model.requests], ["turn_plan", "turn"] * 2)
                    trigger = here.rules[flag]["trigger"]
                    kept = json.dumps(self.ledger(f"players/{late}.json")["zones"], ensure_ascii=False)
                    for _, request in model.requests[2:]:
                        section = request.split(SEC_MEANWHILE + "\n", 1)[1].split("【玩家角色", 1)[0]
                        self.assertIn(MEANWHILE_RULE, section)
                        self.assertEqual((trigger in section, TAKEN_RULE in section), (told is True, bool(told)))
                        if told == "flag":
                            self.assertIn('{"已經有人先做到": ["raced"]}', section)
                        if told is not True:
                            for word in words:
                                self.assertNotIn(word, request)
                        if not told:
                            self.assertNotIn("有人先", section)
                    if any(some in kind for some in ("still to come", "which waits", "brought about with")):             # (nor before: that quest was kept from them all along)
                        self.assertFalse([word for _, request in model.requests for word in words if word in request])
                    if told is not True:              # nor in what is kept: the histories, the last reply, the planner's words
                        for word in words:
                            self.assertNotIn(word, kept)
                    w.close()

    def test_a_turn_played_again_brings_back_no_guess_of_its_first_plan(self):
        """Two reach for a flag that one of several others opens, each by a plan that asks the keeper to remember (`from_memory`): who came
        late plays again, and neither what the first plan guessed of a memory nor a trigger that names somebody too soon comes with it."""
        kind = "brought about with somebody not there yet"
        with mock.patch.dict(self.KINDS, {kind: ("prerequisites: []", 'requires_any_flags: ["harbor_bell_rung", "relic_found"]', "flag")}):
            words = (*self.quest(kind), "他從沒聽過")

        class Guessing(Parrot):
            def chat_json(self, messages, schema, name, temperature=None):
                said = super().chat_json(messages, schema, name, temperature)
                if name == "turn_plan":
                    said = {**said, "beat": said["beat"] + "，他從沒聽過", FROM_MEMORY: [self.WHO]}
                return said
        Guessing.WHO = "老船家"
        with mock.patch.dict(globals(), Parrot=Guessing):
            w, late, model = self.raced("raced", words)
        self.assertEqual([name for name, _ in model.requests], ["turn_plan", "turn"] * 2)
        for name, request in model.requests:
            self.assertEqual(MEMORY_BEAT in request, name == "turn")
            self.assertFalse([word for word in words if word in request])
        self.assertIn('{"已經有人先做到": ["raced"]}', model.requests[-1][1])
        kept = "".join(path.read_text("utf-8") for path in self.save_dir.rglob("*.json*"))
        self.assertFalse([word for word in words if word in kept])

    def test_the_one_who_may_know_of_it_is_told(self):
        """The same waiting quest, for a player who has begun it: it is theirs to know."""
        words = self.quest("of a quest that waits")
        w, meeting = self.world(2, 2), Meeting(together=2)
        for i in range(2):
            w.act(f"p{i}", "我點亮燈籠。", Meeting().model(*LIT))
        models = {f"p{i}": Parrot(meeting, "raced", words, scene_no=3 * i) for i in range(2)}
        done = self.play(w, {pid: ("我往前走。", model) for pid, model in models.items()}, again=lambda: True)
        late = next(pid for pid, r in done.items() if not r.flags_set)
        for _, request in models[late].requests[2:]:
            self.assertIn(self.HOW, request.split(SEC_MEANWHILE, 1)[1])

    def test_who_has_left_and_what_is_gone_are_both_said(self):
        """The keeper leaves once the disc is found: who reached for it beside him is told that he left, and that it is taken."""
        card = self.pack / "zones/zone-a/npcs/npc-harbor-keeper.md"
        text = card.read_text("utf-8")
        card.write_text(re.sub(r"(?m)^role:", 'appears_when:\n  until_flags: ["relic_found"]\nrole:', text, count=1), "utf-8")
        self.zones, self.lock = zones_of_pack(self.pack)
        meeting = Meeting(together=2)
        w = self.world(2, 2)
        find = [plan("和老船家一起找銅盤", ["老船家"], ["relic_found"]), scene("箱底躺著一只銅盤。", ["老船家"], [("老船家", "就是它。")])]
        models = {f"p{i}": meeting.model(*find, plan("箱子空了"), scene(SCENES[i] + "箱子裡什麼也沒有。"), at=2) for i in range(2)}
        done = self.play(w, {pid: ("我和老船家打開木箱。", model) for pid, model in models.items()}, again=lambda: True)
        self.assertEqual({r.status for r in done.values()}, {"committed"})
        late = next(pid for pid, r in done.items() if not r.flags_set)
        for request in models[late].requests[2:]:
            section = request.split(SEC_MEANWHILE + "\n", 1)[1]
            for words in (w.zones["zone-a"].quests[0].rules["relic_found"]["trigger"], TAKEN_RULE, '{"已經不在這裡": ["老船家"]}', GONE_RULE):
                self.assertIn(words, section)
        self.assertNotIn("就是它", json.dumps(self.ledger(f"players/{late}.json"), ensure_ascii=False))

    def test_a_turn_that_is_played_again_asks_its_recalls_with_the_budget_it_had(self):
        """Its embedding calls are those of one turn, both times together; the next turn has a budget of its own."""
        w = self.world(2, 2)
        said = lambda i: [plan("和老船家聊天", ["老船家"]), scene(SCENES[i], ["老船家"], [("老船家", f"第{i}件事。")])]    # noqa: E731
        w.act("p0", "我和老船家說話。", Meeting().model(*said(0)))
        budgets, real = [], Session._recall_query

        def query(session, text, lanes, *more):
            made = real(session, text, lanes, *more)
            budgets.extend([made.budget] if lanes else [])
            return made
        rivals = [BELL]
        model = Meeting().model(plan("敲鐘", ["老船家"], ["harbor_bell_rung"]), BELL[1], *said(1))
        chat = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn" and rivals:
                w.act("p1", "我先敲。", Meeting().model(*rivals.pop()))
            return chat(messages, schema, name, temperature)
        model.chat_json = chat_json
        with mock.patch.object(Session, "_recall_query", query):
            self.assertTrue(w.act("p0", "我和老船家去敲鐘。", model, again=lambda: True).committed)
            self.assertEqual(len(model.requests), 4)
            w.act("p0", "我再和老船家說話。", Meeting().model(*said(2)))
        self.assertEqual([budget is budgets[0] for budget in budgets], [True, True, False])

    def test_a_turn_that_is_played_again_asks_the_embedding_for_its_query_alone(self):
        w = self.world(2, 2)
        said = lambda i: [plan("和老船家聊天", ["老船家"]), scene(SCENES[i], ["老船家"], [("老船家", f"第{i}件事。")])]    # noqa: E731
        w.act("p0", "我和老船家說話。", Meeting().model(*said(0)))
        rivals, embedding = [BELL], FakeEmbedding(16)
        model = Meeting().model(plan("敲鐘", ["老船家"], ["harbor_bell_rung"]), BELL[1], *said(1))
        chat = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn" and rivals:
                w.act("p1", "我先敲。", Meeting().model(*rivals.pop()))
            return chat(messages, schema, name, temperature)
        model.chat_json = chat_json
        self.assertTrue(w.act("p0", "我和老船家去敲鐘。", ModelSet(text=model, embedding=embedding), again=lambda: True).committed)
        self.assertEqual(len(model.requests), 4)
        self.assertEqual([len(call) for call in embedding.calls[1:]], [1])
        self.assertGreater(len(embedding.calls[0]), 1)

    def test_what_is_withheld_stays_withheld_the_second_time(self):
        """Given as something that can be read once: all four requests go by it, and so do the zones that are closed."""
        w = self.world(2, 2)
        w.act("p0", "我說了不能再提的事：密語七七。", Meeting().model(*self.plain(0)))
        mark = w.layer.commits["p0"]
        rivals = [BELL]
        model = Meeting().model(*BELL, *self.plain(3))
        real = model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            if name == "turn" and rivals:
                w.act("p1", "我先敲。", Meeting().model(*rivals.pop()))
            return real(messages, schema, name, temperature)
        model.chat_json = chat_json
        self.assertEqual(w.act("p0", "我敲鐘，再去望潮集。", model, again=lambda: True, withheld=iter([mark]), elsewhere=iter(["zone-a", "zone-b"])).status, "committed")
        self.assertEqual([("密語七七" in r, SEC_ELSEWHERE in r) for r in model.requests], [(False, True)] * 4)


class EndOfDayTests(ZoneCase):
    def test_one_turn_handles_it_with_the_zone_to_itself_and_no_memory_is_lost(self):
        w = self.world(6, 6)
        talk = lambda i, n: [plan("和老船家聊天", ["老船家"]), scene(SCENES[(i + n) % 6] + f"第{n}回。", ["老船家"], [("老船家", f"第{n}{i}件事。")])]   # noqa: E731
        self.play(w, {f"p{i}": (f"我說第一天的話{i}。", Meeting().model(*talk(i, 1))) for i in range(6)})
        w.advance_clock(DAY)
        self.assertTrue(w.day_owed("zone-a"))
        beside, made, inside = [], [], [0]
        real, act = w.memory.prepare_consolidation, SharedWorld._act_in_zone
        lock = threading.Lock()

        def prepare(npc, **kw):
            made.append(npc)
            for _ in range(20):                    # long enough for another to come in, were it let in
                beside.append(inside[0])
                time.sleep(0.005)
            return real(npc, **kw)

        def counted(world, *a, **kw):
            with lock:
                inside[0] += 1
            try:
                return act(world, *a, **kw)
            finally:
                with lock:
                    inside[0] -= 1
        with mock.patch.object(w.memory, "prepare_consolidation", prepare), mock.patch.object(SharedWorld, "_act_in_zone", counted):
            meeting = Meeting(together=5, patience=0.5)
            done = self.play(w, {f"p{i}": (f"我說第二天的話{i}。", meeting.model(*talk(i, 2))) for i in range(6)})
        self.assertEqual({r.status for r in done.values()}, {"committed"})
        self.assertEqual((made.count(KEEPER), set(beside)), (1, {1}))
        self.assertEqual(meeting.most, 5)                              # and then all the others at once
        self.assertFalse(w.day_owed("zone-a"))
        self.assertEqual([r.memory_left_out for r in done.values()], [()] * 6)
        again = self.reopened()
        self.assertEqual(again.layer.consolidated_days["zone-a"], 1)
        for i in range(6):
            said = "\n".join(e.text for e in again.memory.events(KEEPER, audience=f"player:p{i}"))
            for word in (f"第一天的話{i}", f"第二天的話{i}"):
                self.assertIn(word, said)

    def test_a_layer_that_was_let_out_is_never_changed(self):
        """`day_owed` is read without a lock: whoever holds a layer sees the day it had, whatever is committed since."""
        w = self.world(3, 1)
        w.advance_clock(DAY)
        seen, real = [], SharedWorld._finish_commit

        def finish(world, txn, session, result):
            seen.append((world.layer, dict(world.layer.consolidated_days)))      # as staged: anybody may read it by now
            return real(world, txn, session, result)
        with mock.patch.object(SharedWorld, "_finish_commit", finish):
            self.assertEqual(w.act("p0", "我四下走走。", Meeting().model(*self.plain(0))).status, "committed")
        (layer, days), = seen
        self.assertEqual((layer.consolidated_days, days["zone-a"]), (days, 1))

    def test_the_day_stays_owed_when_that_turn_comes_to_nothing(self):
        w = self.world(4, 2)
        w.act("p0", "我四下走走。", Meeting().model(*self.plain(0)))
        w.advance_clock(DAY)
        self.assertEqual(w.act("p0", "我再走走。", FakeText([{"reply": plan("x")}, {"reply": {"narration": "x"}}, {"reply": {"narration": "x"}}])).status, "discarded")
        self.assertTrue(w.day_owed("zone-a"))
        self.assertEqual(w.act("p1", "我也走走。", Meeting().model(*self.plain(1))).status, "committed")
        self.assertFalse(w.day_owed("zone-a"))

    def test_the_clock_moves_while_a_crowd_plays(self):
        """Days end in the middle of it: whatever comes between, each is handled by one turn alone, and nothing is lost."""
        w, rng = self.world(5, 10), random.Random(7)
        alone, real = [], w.memory.prepare_consolidation
        stop = threading.Event()

        def clock():
            while not stop.wait(0.01):
                w.advance_clock(rng.choice((90, 240, 700)))
        ticking = threading.Thread(target=clock)
        ticking.start()
        try:
            with mock.patch.object(w.memory, "prepare_consolidation", lambda npc, **kw: alone.append(w._zone_gates["zone-a"].inside) or real(npc, **kw)):
                for round_ in range(6):
                    done = self.play(w, {f"p{i}": (f"我說{round_}{i}。", Meeting(together=3, patience=0.05).model(
                        plan("和老船家聊天", ["老船家"]), scene(SCENES[(i + round_) % 6] + f"{round_}{i}", ["老船家"], [("老船家", f"第{round_}{i}件。")])))
                        for i in range(10)})
                    self.assertEqual({r.status for r in done.values()}, {"committed"})
        finally:
            stop.set()
            ticking.join()
        self.assertTrue(alone)
        self.assertEqual(set(alone), {1})
        self.assertEqual((w.layer.turn, self.reopened().layer.turn), (60, 60))


if __name__ == "__main__":
    unittest.main()
