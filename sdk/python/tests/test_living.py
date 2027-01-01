#!/usr/bin/env python3
"""What a zone does by itself: who is where when (`routine.json`), worked out by the engine and told as it is now, and no more; and an NPC's card
of another time of their life (`periods`).

    python sdk/python/tests/test_living.py
"""

from __future__ import annotations

import json
import sys
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_known_npcs import KEEPER, KEEPER_ID, KnownCase, card  # noqa: E402
from test_shared_world import LIT, PLAIN, RELIC, contents, plan, scene, script  # noqa: E402

from theseed.cli.runtime import handle_command  # noqa: E402
from theseed.core.sections import SEC_CHIME, SEC_FINISHED, SEC_ROUTINE  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.pack import run_audit_report, validate_zone  # noqa: E402
from theseed.probe.boundary import probe_world  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.prompts import ROUTINE_RULE  # noqa: E402
from theseed.session.save import SaveGame  # noqa: E402
from theseed.session.shared import SaveError, SharedWorld, SharedWorldError  # noqa: E402
from theseed.world import World, speakable  # noqa: E402
from theseed.world.state import line_mark  # noqa: E402

GEESE = {"id": "geese", "name": "灰雁", "kind": "bird", "count": 12, "pace": 1.5, "plan": [
    {"from": 6.5, "at": "石燈港", "doing": "rest", "say": "一排灰雁站在石堤上，頭都朝著風。"},
    {"from": 13, "at": "shoal", "say": "灰雁散在淺灘上低頭找吃的。"},
    {"phase": "night", "say": "天上偶爾有一聲雁叫，看不到影子。"}],
    "weather": [{"in": ["salt_haze"], "plan": [{"at": "舊燈塔工具間", "say": "灰雁全擠在石階下躲霧。"}]}]}
MENDING = {"id": "keeper", "npc_id": KEEPER_ID, "plan": [
    {"phase": "morning", "at": "石燈港", "say": "蹲著補網，手邊放著一碗涼茶"}, {"phase": "night", "say": "在船上打盹"}]}


def table(*groups, **more) -> dict:
    return {"schema": "the-seed/routine/v1", "places": {"shoal": "港外的淺灘"}, "groups": list(groups or (GEESE, MENDING)), **more}


class LivingCase(KnownCase):
    def routine(self, data, zone="zone-a", *, load=True) -> Path:
        path = self.zone_dir(zone) / "routine.json"
        path.write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), "utf-8")
        if load:
            self.reload()
        return path

    def errors(self, zone="zone-a") -> list[str]:
        return validate_zone(self.pack, f"zones/{zone}").errors

    def minute(self, zone="zone-a", *, weather=None, but=None, start=0, step=5, seed=0) -> int:
        """The first minute from `start` on with that weather, or with any but that."""
        world = World(self.zones[zone], seed=seed, start_minute=start)
        while (world.weather() != weather) if weather is not None else world.weather() == but:
            world.advance(step)
        return world.minute

    @staticmethod
    def section(message: str, head: str, end: str = "\n【") -> str:
        """What stands under a section of a request, or "" when it has none."""
        return message.partition(head + "\n")[2].partition(end)[0]

    def told(self, model, head: str) -> list[str]:
        """The section in each request of a turn, the planner's and the writer's."""
        return [self.section(call["messages"][-1]["content"], head) for call in model.calls]


class RoutineTests(LivingCase):
    def test_only_the_line_that_holds_now_is_told_by_the_hour_and_the_weather(self):
        """Every hour of a day against the table read by hand; the weather's plan stands for the whole of the other."""
        self.routine(table())
        world = World(self.zones["zone-a"])
        seen = set()
        for hour in range(24):
            world.minute = 24 * 60 * 3 + hour * 60                  # the day begins at six
            clock = (6 + hour) % 24
            line = {group.id: line for group, line in world.routine_lines()}
            say = GEESE["weather"][0]["plan"][0]["say"] if world.weather() == "salt_haze" else GEESE["plan"][
                0 if 6.5 <= clock < 13 else 1 if 13 <= clock < 20 else 2]["say"]
            self.assertEqual(line["geese"].say, say, clock)
            self.assertEqual(line["keeper"].say, MENDING["plan"][0 if 6 <= clock < 20 else 1]["say"], clock)
            seen.add(say)
        self.assertEqual(len(seen), 4)

    def test_both_requests_have_that_line_and_nothing_else_of_the_table(self):
        self.routine(table())
        at = self.minute(but="salt_haze", start=60)
        w = self.make_world(memory=False, start_minute=at)
        model = script(*PLAIN)
        self.assertTrue(w.act("alice", "我看看石堤。", model).committed)
        board = json.dumps([{"誰": "灰雁", "在哪": "石燈港", "看得到": GEESE["plan"][0]["say"]}], ensure_ascii=False, indent=1)
        self.assertEqual(self.told(model, SEC_ROUTINE), [f"{board}\n{ROUTINE_RULE}"] * 2)
        for call in model.calls:
            text = contents(call["messages"])
            self.assertIn('"此刻行程": "石燈港：蹲著補網，手邊放著一碗涼茶"', text)
            for other in ("在港邊補網、看潮水", GEESE["plan"][1]["say"], GEESE["plan"][2]["say"], "躲霧", "geese", "shoal", "bird"):
                self.assertNotIn(other, text)

    def test_a_zone_without_one_and_its_other_players_are_told_nothing(self):
        plain = Session(World(self.zones["zone-b"]), None).preview("我看看四周。")
        self.routine(table())
        self.assertEqual(Session(World(self.zones["zone-b"]), None).preview("我看看四周。"), plain)
        self.assertNotIn(SEC_ROUTINE, json.dumps(plain, ensure_ascii=False))

    def test_a_routine_of_an_npc_who_does_not_appear_tells_nobody_of_them(self):
        card(self.zone_dir("zone-a"), "npc-gate", "守門人", requires=["lantern_lit"])
        self.routine(table({"id": "gate", "npc_id": "npc-gate", "plan": [{"say": "靠著門框剝豆子"}]}))
        asked = json.dumps(Session(World(self.zones["zone-a"]), None).preview("我看看四周。"), ensure_ascii=False)
        self.assertNotIn("剝豆子", asked)
        self.assertNotIn("守門人", asked)
        world = World(self.zones["zone-a"])
        world.flags.add("lantern_lit")
        self.assertIn('"此刻行程": "靠著門框剝豆子"', Session(world, None).preview("我看看四周。")["writer"]["messages"][-1]["content"])
        self.assertIn("守門人（潮時石旁的看守）：靠著門框剝豆子", handle_command(Session(world, None), "/npcs"))

    def test_the_clock_of_a_shared_world_moves_them_with_nobody_there(self):
        self.routine(table(MENDING))
        w = self.make_world(memory=False)
        w.advance_clock(14 * 60)
        model = script(PLAIN[0], scene("船身輕輕晃著。"))
        self.assertTrue(w.act("alice", f"我找{KEEPER}。", model).committed)
        self.assertIn('"此刻行程": "在船上打盹"', contents(model.calls[1]["messages"]))

    def test_a_table_is_a_file_of_the_pack_like_any_other(self):
        """It is in the pack's lock, and a change of it is a change of the pack."""
        self.assertNotIn("zones/zone-a/routine.json", self.lock["files"])
        path = self.routine(table())
        before = self.lock
        self.assertIn("zones/zone-a/routine.json", before["files"])
        path.write_text(json.dumps(table(MENDING), ensure_ascii=False), "utf-8")
        self.reload()
        self.assertNotEqual(self.lock, before)
        self.assertEqual(run_audit_report(self.pack, strict=True).code, 0)

    def test_somebody_elses_table_is_not_read_and_a_warning_says_so(self):
        plain = Session(World(self.zones["zone-a"]), None).preview("我看看四周。")
        for data in ({"version": 1, "periods": {}, "groups": [{"anything": 1}]}, "{ not JSON", {"schema": "their/table/v3"}):
            self.routine(data)
            self.assertEqual(Session(World(self.zones["zone-a"]), None).preview("我看看四周。"), plain)
            self.assertTrue(any("so it is not read" in note for note in self.zones["zone-a"].warnings), self.zones["zone-a"].warnings)

    def test_what_is_wrong_with_a_table_is_an_error_that_says_where(self):
        def geese(**more) -> dict:
            return {**GEESE, **more}

        def line(**more) -> dict:
            return table(geese(plan=[{"say": "灰雁。", **more}]))
        mark = '{"schema": "the-seed/routine/v1"}'
        for data, said in (
                (mark[:-1], "is not JSON"), (mark[:-1] + ', "schema": 2}', "a key is there twice"), (mark[:-1] + ', "x": NaN}', "NaN is not JSON"),
                (mark.replace("v1", "v9"), "whose schema is the-seed/routine/v1"), (f"[{mark}]", "whose schema is the-seed/routine/v1"), (table(day_starts_at=24), "day_starts_at must be"),
                (table(geese(), geese()), "groups[1]: id must be a unique name"), (table(geese(name="")), "a group has a name"),
                (table(geese(npc_id=KEEPER_ID)), "a group has a name"), (table({**MENDING, "npc_id": "npc-nobody"}), "'npc-nobody' is not an NPC"),
                (table(MENDING, {**MENDING, "id": "again"}), "already has a routine"), (table(geese(plan=[])), "must be a list of 1 to"),
                (table(geese(plan=[{"say": "a"}, {"say": "b"}])), "must say from when on"), (line(phase="noon"), "'noon' is not a phase"),
                (line(**{"phase": "night", "from": 3}), "must say from when on"), (line(**{"from": 24}), "from must be an hour"),
                (line(at="海底"), "neither a place of this zone's README"), (line(say="【任務】拿錢"), "say must be one line"),
                (line(say="一\n二"), "say must be one line"), (line(say="長" * 161), "say must be one line"), (line(x=1), "unknown keys ['x']"),
                (table(geese(plan=[{"phase": "morning", "say": "a"}, {"from": 6, "say": "b"}])), "begins at the same time"),
                (table(geese(weather=[{"in": ["snow"], "plan": [{"say": "a"}]}])), "'snow' is not a weather of this zone"),
                (table(geese(weather=GEESE["weather"] * 2)), "already has a plan in this group"),
                (table(geese(weather=[{"in": [], "plan": []}])), "must be {in: [weather ids], plan: [...]}"),
                (table(places={"shoal": "【狀態】"}), "places must map")):
            with self.subTest(said=said, data=str(data)[-60:]):
                self.routine(data, load=False)
                found = self.errors()
                self.assertTrue(any(said in e for e in found), found)
        environment = self.zone_dir("zone-a") / "environment.yaml"
        environment.write_text(environment.read_text("utf-8") + "\ncycles:\n  - id: day\n    phases:\n      - {id: morning, duration_min: 30, "
                               "temp_c_range: [1, 2]}\n", "utf-8")
        self.routine(line(**{"from": 3}), load=False)
        self.assertTrue(any("this zone's has 30: give a phase" in e for e in self.errors()), self.errors())

    def test_a_text_that_speaks_of_somebody_who_is_not_always_there_is_warned_of(self):
        card(self.zone_dir("zone-a"), "npc-gate", "守門人", requires=["lantern_lit"])
        card(self.zone_dir("zone-b"), "npc-monk", "僧人", requires=["tide_bell_tolled"])
        self.routine(table({**GEESE, "weather": [], "plan": [{"say": "灰雁繞著守門人和僧人打轉。"}]},
                           {"id": "gate", "npc_id": "npc-gate", "plan": [{"say": "守門人在打呵欠"}]}))
        self.assertEqual([note[:44] for note in self.zones["zone-a"].warnings if "routine.json" in note], ["routine.json: group 'geese' speaks of '守門人' "])
        report = run_audit_report(self.pack, strict=True).text
        self.assertIn("zones/zone-a/routine.json: group 'geese' speaks of '僧人' (zones/zone-b/npcs/npc-monk.md)", report)


BEFORE = {"role": "石燈港的船家", "style": "慢條斯理", "knows": "潮時銅盤上的刻痕", "routine": "在港邊補網"}
AFTER_ROLE, AFTER_STYLE, AFTER_KNOWS = "收了船的老人", "話多了，常笑出聲", "銅盤找回來那天，全港的人都來看"


class PeriodTests(LivingCase):
    """One card, two times of a life: the engine tells the one that holds, whole, and not a word of the other."""

    def periods(self, text: str, zone="zone-a", name="npc-harbor-keeper.md") -> None:
        path = self.zone_dir(zone) / "npcs" / name
        lines = path.read_text("utf-8")
        path.write_text(lines.replace("is_ai_npc: true\n", "is_ai_npc: true\nperiods:\n" + text, 1), "utf-8")

    def two(self, flag="relic_found") -> None:
        self.periods(f'''  - id: "found"
    when_flags: ["{flag}"]
    role: "{AFTER_ROLE}"
    persona:
      speech_style: "{AFTER_STYLE}"
      knowledge_scope:
        knows: ["{AFTER_KNOWS}"]
        does_not_know: ["銅盤最早是誰刻的"]
''')
        self.reload()

    def asked(self, w, player="alice") -> str:
        self.turns = getattr(self, "turns", 0) + 1            # (each turn in words of its own: a repeat is written again)
        model = script(PLAIN[0], scene(f"第 {self.turns} 陣風吹過，{'浪雲燈繩石木沙'[self.turns % 7] * 12}。"))
        self.assertTrue(w.act(player, "我看看碼頭。", model).committed)
        return "\n".join(contents(c["messages"]) for c in model.calls)

    def test_a_world_flag_changes_the_card_for_everybody_and_no_request_has_both(self):
        self.two()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        old, new = (BEFORE["role"], BEFORE["style"], BEFORE["knows"]), (AFTER_ROLE, AFTER_STYLE, AFTER_KNOWS)
        for player in ("alice", "bob"):
            text = self.asked(w, player)
            self.assertTrue(all(x in text for x in old) and not any(x in text for x in new), player)
        model = script(*RELIC)
        self.assertTrue(w.act("alice", "我打開木箱。", model).committed)          # the turn that sets it is still of the time before
        self.assertNotIn(AFTER_KNOWS, contents(model.calls[1]["messages"]))
        for player in ("alice", "bob"):
            text = self.asked(w, player)
            self.assertTrue(all(x in text for x in new) and not any(x in text for x in old), player)
            self.assertIn(BEFORE["routine"], text)                               # what the period does not say is as it was
        w.close()
        self.assertEqual(w.appearing(w.players["bob"])[0].role, AFTER_ROLE)

    def test_a_players_own_flag_changes_it_for_them_alone_and_a_shared_one_in_another_zone(self):
        self.two("lantern_lit")
        card(self.zone_dir("zone-b"), "npc-pal", "同伴")
        self.periods('  - {id: "told", when_flags: ["zone-a/relic_found"], role: "聽過消息的人"}\n', "zone-b", "npc-pal.md")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        self.act(w, LIT)
        self.assertIn(AFTER_KNOWS, self.asked(w))
        self.assertNotIn(AFTER_KNOWS, self.asked(w, "bob"))
        self.act(w, RELIC)
        w.enter("bob", "zone-b")
        self.assertIn("聽過消息的人", self.asked(w, "bob"))

    def test_the_last_period_that_holds_is_the_one(self):
        self.periods('  - {id: "one", when_flags: ["lantern_lit"], role: "甲"}\n'
                     '  - {id: "two", when_flags: ["lantern_lit", "relic_found"], role: "乙"}\n')
        self.reload()
        world = World(self.zones["zone-a"])
        for flags, role in ((set(), BEFORE["role"]), ({"relic_found"}, BEFORE["role"]), ({"lantern_lit"}, "甲"),
                            ({"lantern_lit", "relic_found"}, "乙")):
            world.flags = flags
            self.assertEqual([n.role for n in speakable(world)], [role])

    def persona(self, name: str, period: str | None, body: str, tier="QUEST_GIVER", npc=KEEPER_ID) -> None:
        folder = self.zone_dir("zone-a") / "personas"
        folder.mkdir(exist_ok=True)
        (folder / f"{name}.md").write_text(
            f'---\npersona_id: "{name}"\nnpc_id: "{npc}"\ntier: "{tier}"\nversion: "1.0.0"\nsource: "original"\n'
            f'license: "CC-BY-SA-4.0"\n' + (f'period: "{period}"\n' if period else "") + f"---\n\n{body}\n", "utf-8")

    def test_a_persona_of_a_period_stands_for_the_other(self):
        for old in (self.zone_dir("zone-a") / "personas").glob("*.md"):
            old.unlink()
        self.two()
        self.persona("keeper-before", None, "他把每一句話都說得像在數錢。")
        self.persona("keeper-after", "found", "他說話時會先笑，再想起自己要說什麼。")
        self.reload()
        w = self.make_world(memory=False)
        met = [plan("和船家說話", [KEEPER]), scene("他抬起頭。", [KEEPER])]
        for before in (True, False):
            model = script(met[0], scene("他抬起頭。" if before else "他朝你招手，船板響了兩聲。", [KEEPER]))
            self.assertTrue(w.act("alice", "我找船家。", model).committed)
            text = contents(model.calls[1]["messages"])
            self.assertEqual(("像在數錢" in text, "會先笑" in text), (before, not before))
            if before:
                self.act(w, RELIC)

    def test_what_is_wrong_with_a_period_is_an_error_that_says_where(self):
        path = self.zone_dir("zone-a") / "npcs" / "npc-harbor-keeper.md"
        plain = path.read_text("utf-8")
        for text, said in (
                ('  - {id: "x", when_flags: ["no_such"], role: "甲"}\n', "periods.x.when_flags flag 'no_such' is not declared"),
                ('  - {id: "x", when_flags: ["zone-b/tide_bell_tolled"], role: "甲"}\n', "is not a shared flag"),
                ('  - {id: "x", when_flags: [], role: "甲"}\n', "when_flags must be a non-empty list"),
                ('  - {id: "x", when_flags: ["lantern_lit"]}\n', "says nothing that is another then"),
                ('  - {id: "x", when_flags: ["lantern_lit"], name: "甲"}\n', "unknown keys ['name']"),
                ('  - {id: "x", when_flags: ["lantern_lit"], role: "甲"}\n' * 2, "periods[1]: id must be a unique name"),
                ('  - {id: "x", when_flags: ["lantern_lit"], persona: {daily_routine: {noon: "睡"}}}\n', "periods.x: daily_routine keys"),
                ('  - {id: "x", when_flags: ["lantern_lit"], persona: {knowledge_scope: {knows: ["甲"]}}}\n', "periods[0]: persona.knowledge_scope"),
                ("  []\n", "periods must be a list of 1 to")):
            with self.subTest(said):
                path.write_text(plain, "utf-8")
                self.periods(text)
                self.assertTrue(any(said in e for e in self.errors()), self.errors())
        path.write_text(plain, "utf-8")
        self.two()
        for old in (self.zone_dir("zone-a") / "personas").glob("*.md"):
            old.unlink()
        self.persona("alone", "found", "他先笑。")
        self.assertTrue(any("has no persona for the time before" in e for e in self.errors()), self.errors())
        self.persona("before", None, "他數錢。", tier="VENDOR")
        self.persona("again", "found", "他又笑。", tier="VENDOR")
        self.persona("never", "nowhen", "他不笑。", tier="VENDOR")
        found = "\n".join(self.errors())
        for said in ("tier QUEST_GIVER is not that of the NPC's other persona (VENDOR)", "already has a persona (again.md)",
                     "period 'nowhen' is not a period of the card"):
            self.assertIn(said, found)


TOWER, QUAY = "塔鐘響了一段短短的曲子", "船鐘跟著敲了兩下"


class ChimeTests(LivingCase):
    """The bells ring at the hour: the first turn that can hear a ring is told of it, and no other turn of any ring."""

    def chimes(self, text: str = "", bells: str = "", *, load=True) -> None:
        path = self.zone_dir("zone-a") / "environment.yaml"
        self.environment = getattr(self, "environment", None) or path.read_text("utf-8")
        bells = bells or f'    - {{id: "tower", name: "塔鐘", place: "舊燈塔工具間", say: "{TOWER}"}}\n'
        path.write_text(f"{self.environment}\nchimes:\n{text}  bells:\n{bells}", "utf-8")
        if load:
            self.reload()

    def both(self) -> None:
        self.chimes(bells=f'    - {{id: "tower", name: "塔鐘", place: "舊燈塔工具間", say: "{TOWER}"}}\n'
                          f'    - {{id: "quay", name: "船鐘", place: "石燈港", say: "{QUAY}"}}\n')

    def turn(self, play, action="我看看碼頭。") -> list[str]:
        """What both requests of a turn say of a ring."""
        self.turns = getattr(self, "turns", 0) + 1
        model = script(PLAIN[0], scene(f"第 {self.turns} 陣風吹過，{'浪雲燈繩石木沙'[self.turns % 7] * 12}。"))
        self.assertTrue(play(action, model).committed)
        return self.told(model, SEC_CHIME)

    def test_in_a_game_of_one_the_turn_of_the_hour_has_it_and_no_other(self):
        self.chimes()
        for minutes in (5, 7, 25, 45, 90):
            with self.subTest(minutes):
                session = Session(World(self.zones["zone-a"], start_minute=35), None, minutes_per_turn=minutes)

                def play(action, model):
                    session.llm = model
                    return session.act(action)
                heard, rings = [], set()
                for _ in range(40):
                    at = session.world.minute
                    told = self.turn(play)
                    self.assertEqual(bool(told[0]), bool(told[1]))
                    if told[0]:
                        self.assertIn(TOWER, told[1])
                        heard.append(at)
                    rings.add(at // 60)
                self.assertEqual([at // 60 for at in heard], sorted(rings - {0}) if minutes <= 35 else sorted(rings))     # each hour once
                self.assertTrue(all(at % 60 < max(30, minutes) for at in heard))

    def test_a_look_that_takes_no_time_does_not_hear_it_again_nor_does_a_resumed_save(self):
        self.chimes()
        session = Session(World(self.zones["zone-a"], start_minute=60), None)

        def play(action, model, **more):
            session.llm = model
            return session.act(action, **more)
        self.assertTrue(self.turn(lambda a, m: play(a, m, advance=False))[0])
        self.assertEqual(session.world.snapshot()["living"], {"heard": 60})
        self.assertEqual(self.turn(play), ["", ""])
        with SaveRoot.open(self.base / "one", create=True) as root:
            game = SaveGame(root)
            game.start(session)
            game.write(session, self.lock)
        with SaveRoot.open(self.base / "one") as root:
            again = Session(World(self.zones["zone-a"]), None)
            SaveGame(root).resume(again, self.lock)
            self.assertEqual((again.world.heard, again.world.ring()), (60, None))
            again.advance(60)
            self.assertEqual(again.world.ring(), 120)

    def test_in_a_shared_world_every_player_hears_each_ring_once_whoever_plays_when(self):
        self.chimes()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False, start_minute=50)
        turn = lambda player: bool(self.turn(lambda a, m: w.act(player, a, m))[0])         # noqa: E731
        self.assertEqual([turn("alice"), turn("bob")], [False, False])
        self.assertNotIn("living", self.ledger("players/alice.json"))
        w.advance_clock(12)
        self.assertEqual([turn("alice"), turn("alice"), turn("bob"), turn("alice"), turn("bob")], [True, False, True, False, False])
        self.assertEqual(self.ledger("players/alice.json")["living"], {"heard": {"zone-a": 60}})
        w.advance_clock(100)                                                             # one long past, nobody is told of
        self.assertEqual([turn("alice"), turn("bob")], [False, False])
        w.advance_clock(20)
        refused = w.act("alice", "我聽著。", script(*PLAIN), commit_check=lambda mark: "no")
        self.assertFalse(refused.committed)
        again = self.on_disk(memory=False)
        self.assertEqual([bool(self.turn(lambda a, m, p=p: again.act(p, a, m))[0]) for p in ("alice", "alice", "bob")], [True, False, True])

    def test_who_heard_a_bell_in_one_zone_hears_that_of_the_next_all_the_same(self):
        """Zone A rings every hour, zone B every 55 minutes: at 60 alice hears the one, goes over, and hears that of 55, as bob does there."""
        self.chimes()
        path = self.zone_dir("zone-b") / "environment.yaml"
        path.write_text(path.read_text("utf-8") + f'\nchimes:\n  every_min: 55\n  bells:\n    - {{id: "quay", name: "船鐘", say: "{QUAY}"}}\n', "utf-8")
        self.reload()
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-b")], memory=False, start_minute=60)
        turn = lambda player: self.turn(lambda a, m: w.act(player, a, m))[0]         # noqa: E731
        self.assertIn(TOWER, turn("alice"))
        w.enter("alice", "zone-b")
        self.assertIn(QUAY, turn("alice"))
        self.assertIn(QUAY, turn("bob"))
        self.assertEqual([turn("alice"), turn("bob")], ["", ""])
        self.assertEqual(self.ledger("players/alice.json")["living"], {"heard": {"zone-a": 60, "zone-b": 55}})
        w.enter("alice", "zone-a")
        self.assertEqual(turn("alice"), "")                                              # the hour of zone A was heard before
        # A file that has one number for all of them: whatever rang by then was heard, wherever
        w.close()
        path = self.save_dir / "players" / "alice.json"
        data = json.loads(path.read_text("utf-8"))
        data["living"]["heard"] = data["previous"]["living"]["heard"] = 60
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        w = SharedWorld.open(self.zones, self.save_dir, memory=False)
        self.addCleanup(w.close)
        self.assertEqual(turn("alice"), "")
        w.advance_clock(60)
        self.assertIn(TOWER, turn("alice"))
        w.close()
        for heard in ({}, {"zone-a": -1}, {"zone-a": True}, "60"):
            data["living"]["heard"] = heard
            path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
            with self.subTest(heard), self.assertRaisesRegex(SaveError, "living: heard must"):
                SharedWorld.open(self.zones, self.save_dir, memory=False)

    def test_which_bell_goes_by_the_place_the_turn_is_about(self):
        self.both()
        world = World(self.zones["zone-a"], start_minute=60)
        say = lambda line: self.section(Session(world, None).preview(line)["writer"]["messages"][-1]["content"], SEC_CHIME)     # noqa: E731
        self.assertEqual((TOWER in say("我走進舊燈塔工具間。"), QUAY in say("我走進舊燈塔工具間。")), (True, False))
        self.assertEqual((TOWER in say("我在石燈港等船。"), QUAY in say("我在石燈港等船。")), (False, True))
        self.assertEqual((TOWER in say("我坐著發呆。"), QUAY in say("我坐著發呆。")), (True, True))
        self.assertIn('"在哪": "石燈港"', say("我坐著發呆。"))

    def test_the_bells_are_silent_in_the_phases_left_out(self):
        self.chimes('  every_min: 30\n  phases: ["morning", "evening"]\n')
        world, rings = World(self.zones["zone-a"]), []
        for minute in range(0, 1440, 5):
            world.minute = 1440 + minute
            if world.ring() == world.minute:
                rings.append(minute)
        self.assertEqual(rings, [*range(0, 360, 30), *range(660, 840, 30)])

    def test_a_turn_the_engine_tells_itself_has_the_bell_where_there_is_one(self):
        bad = {"narration": "", "present": [], "dialogue": [], "choices": []}
        for setup, said in ((self.chimes, True), (self.both, False)):
            with self.subTest(said):
                setup()
                session = Session(World(self.zones["zone-a"], start_minute=60), script(PLAIN[0], bad, bad))
                result = session.act("我看看四周。")
                self.assertTrue(result.told_by_engine, result.notes)
                self.assertEqual((TOWER + "。" in result.text, session.world.heard), (said, 60 if said else None))

    def test_no_bell_rings_into_a_probe(self):
        self.chimes()
        zone = self.zones["zone-a"]
        world, _ = probe_world(zone, zone.npcs[0])
        self.assertEqual((world.minute % 60, world.ring()), (0, None))

    def test_a_zone_without_bells_says_nothing_of_the_hour(self):
        w = self.make_world([("bob", "小滿", "zone-b")], memory=False, start_minute=60)
        self.assertEqual(self.turn(lambda a, m: w.act("bob", a, m)), ["", ""])
        self.assertNotIn("living", self.ledger("players/bob.json"))

    def test_what_is_wrong_with_the_bells_is_an_error_that_says_where(self):
        bell = '    - {id: "tower", name: "塔鐘", place: "舊燈塔工具間", say: "響了"}\n'
        for text, bells, said in (
                ("  every_min: 10\n", "", "every_min must be a whole number from 15"), ("  every_min: 1441\n", "", "every_min must be"),
                ('  phases: ["noon"]\n', "", "'noon' is not a phase"), ("  phases: []\n", "", "phases must be a non-empty list"),
                ("  tune: 1\n", "", "unknown keys ['tune']"), ("", bell * 2, "bells[1]: id must be a unique name"),
                ("", bell.replace("舊燈塔工具間", "海底"), "'海底' is not a place"), ("", bell.replace("響了", "【報時】"), "say must be one line"),
                ("", bell + '    - {id: "quay", name: "船鐘", say: "響了"}\n', "place is required"), ("", "    []\n", "bells must be a list of 1 to")):
            with self.subTest(said):
                self.chimes(text, bells, load=False)
                self.assertTrue(any(said in e for e in self.errors()), self.errors())
        world = World(self.zones["zone-a"])
        for living in ({}, [], {"heard": -1}, {"heard": True}, {"heard": 1, "x": 1}):
            with self.assertRaises(ValueError):
                world.restore({**world.snapshot(), "living": living})


NOTE = "一點風也沒有，連灰塵都看不見"


class WeatherTests(LivingCase):
    """The weather of a day: the author's days, a host's word over them, and the weather that comes by itself for the rest."""

    def weather(self, days: str = "", *, special=f'  - {{id: "still_clear", note: "{NOTE}"}}\n', load=True, zone="zone-a") -> None:
        path = self.zone_dir(zone) / "environment.yaml"
        self.environment = getattr(self, "environment", None) or path.read_text("utf-8")
        path.write_text(f"{self.environment}\nspecial_weather:\n{special}" + (f"weather_days:\n{days}" if days else ""), "utf-8")
        if load:
            self.reload()

    def days(self, world, count=12) -> dict[int, set]:
        """The weathers of each of the first days, counted from 1."""
        out = {}
        for minute in range(0, count * 1440, 30):
            world.minute = minute
            out.setdefault(minute // 1440 + 1, set()).add(world.weather())
        return out

    def test_the_authors_days_have_it_whole_and_the_others_are_as_they_were(self):
        plain = self.days(World(self.zones["zone-a"], seed=3))
        self.weather('  - {day: 3, weather: "still_clear"}\n  - {day: 4, every_days: 4, weather: "salt_haze"}\n'
                     '  - {day: 8, weather: "still_clear"}\n')
        found = self.days(World(self.zones["zone-a"], seed=3))
        self.assertEqual({day: found[day] for day in (3, 4, 8, 12)}, {3: {"still_clear"}, 4: {"salt_haze"}, 8: {"still_clear"}, 12: {"salt_haze"}})
        self.assertEqual({day: found[day] for day in found if day not in (3, 4, 8, 12)}, {day: plain[day] for day in plain if day not in (3, 4, 8, 12)})
        self.assertFalse(any("still_clear" in some for some in plain.values()))

    def test_the_note_is_told_that_day_alone(self):
        self.weather('  - {day: 2, weather: "still_clear"}\n')
        for minute, said in ((1439, False), (1440, True), (2879, True), (2880, False)):
            asked = Session(World(self.zones["zone-a"], start_minute=minute), None).preview("我看看四周。")
            for request in (asked["planner"], asked["writer"]):
                text = request["messages"][-1]["content"]
                self.assertEqual(('"天氣": "still_clear"' in text, f'"天氣說明": "{NOTE}"' in text, "天氣說明" in text), (said,) * 3, minute)

    def test_weather_day_must_fit_the_saved_calendar(self):
        self.weather()
        w = self.make_world(memory=False)
        w.set_weather("zone-a", 10**16 - 1, "still_clear")
        before = self.ledger("world.json")
        for day in (10**16, True):
            with self.subTest(day=day), self.assertRaises(SharedWorldError):
                w.set_weather("zone-a", day, "still_clear")
        self.assertEqual(self.ledger("world.json"), before)
        self.assertEqual(self.on_disk(memory=False).zone_now("zone-a").set_days, {10**16 - 2: "still_clear"})

    def test_a_host_gives_a_day_a_weather_in_a_shared_world_and_it_is_kept(self):
        self.weather('  - {day: 2, weather: "salt_haze"}\n')
        w = self.make_world(memory=False)
        before = self.ledger("world.json")
        self.assertNotIn("living", before)
        w.set_weather("zone-a", 2, "still_clear")
        w.set_weather("zone-a", 3, "salt_haze")
        self.assertEqual(self.ledger("world.json")["living"], {"zone-a": {"weather_days": {"2": "still_clear", "3": "salt_haze"}}})
        self.assertEqual(w.layer.version, before["version"] + 2)
        for bad in ((0, "still_clear"), (2, "snow"), ("2", "still_clear")):
            with self.assertRaises(SharedWorldError):
                w.set_weather("zone-a", *bad)
        with self.assertRaises(SharedWorldError):
            w.set_weather("zone-b", 2, "still_clear")
        w.advance_clock(1440)
        for world in (w, self.on_disk(memory=False)):
            model = script(PLAIN[0], scene(f"雲停在{id(world)}那裡。"))
            self.assertTrue(world.act("alice", "我看看天。", model).committed)
            self.assertIn(NOTE, contents(model.calls[1]["messages"]))
            self.assertEqual((world.zone_now("zone-a").weather(), world.zone_now("zone-b").weather() == "still_clear"), ("still_clear", False))
        w.set_weather("zone-a", 2, None)
        self.assertEqual(w.zone_now("zone-a").weather(), "salt_haze")                  # what the author gave the day is there again
        w.advance_clock(2 * 1440)
        w.set_weather("zone-a", 9, "still_clear")
        self.assertEqual(self.ledger("world.json")["living"], {"zone-a": {"weather_days": {"9": "still_clear"}}})       # a day that is over goes

    def test_a_weather_given_to_a_day_that_is_over_goes_with_the_clock_from_a_zone_without_events_too(self):
        self.weather()
        w = self.make_world(memory=False)
        w.set_weather("zone-a", 1, "still_clear")
        w.set_weather("zone-a", 2, "still_clear")
        w.advance_clock(1439)
        self.assertEqual(self.ledger("world.json")["living"], {"zone-a": {"weather_days": {"1": "still_clear", "2": "still_clear"}}})
        w.advance_clock(1)
        self.assertEqual(self.ledger("world.json")["living"], {"zone-a": {"weather_days": {"2": "still_clear"}}})
        w.advance_clock(1440)
        self.assertNotIn("living", self.ledger("world.json"))                      # (as a version that knows nothing of it reads it)

    def test_a_write_that_fails_changes_nothing(self):
        self.weather()
        w = self.make_world(memory=False)
        with mock.patch.object(w.save, "write_world", side_effect=OSError("full")), self.assertRaises(OSError):
            w.set_weather("zone-a", 1, "still_clear")
        self.assertEqual((w.layer.living, w.layer.version), ({}, 0))
        w.set_weather("zone-a", 1, "still_clear")
        self.assertEqual(w.zone_now("zone-a").weather(), "still_clear")

    def test_a_boolean_is_not_a_day_in_a_game_of_one(self):
        self.weather()
        session = Session(World(self.zones["zone-a"]), None)
        for day in (True, False):
            with self.subTest(day=day), self.assertRaises(ValueError):
                session.set_weather(day, "still_clear")
        self.assertEqual(session.world.set_days, {})

    def test_a_game_of_one_keeps_it_in_its_save_and_a_shared_world_does_not_take_it_over(self):
        self.weather()
        session = Session(World(self.zones["zone-a"]), None)
        with SaveRoot.open(self.base / "one", create=True) as root:
            game = SaveGame(root)
            game.start(session)
            session.set_weather(1, "still_clear")
            game.write(session, self.lock)
            root.close()
        with SaveRoot.open(self.base / "one") as root:
            again = Session(World(self.zones["zone-a"]), None)
            SaveGame(root).resume(again, self.lock)
            self.assertEqual(again.world.weather(), "still_clear")
        w = SharedWorld.import_save(self.zones, self.base / "one", self.save_dir, player_id="alice", name="阿石", memory=False)
        self.addCleanup(w.close)
        self.assertEqual(w.layer.living, {})
        self.assertTrue(any("is not taken over" in note for note in w.notes), w.notes)

    def test_a_pack_that_has_the_weather_no_more(self):
        """A save of either kind drops it when the change is accepted, and says so; without a change of the pack it is no save of it."""
        self.weather()
        w = self.make_world(memory=False)
        w.set_weather("zone-a", 5, "still_clear")
        w.close()
        session, old = Session(World(self.zones["zone-a"]), None), self.lock
        with SaveRoot.open(self.base / "one", create=True) as root:
            game = SaveGame(root)
            game.start(session)
            session.set_weather(5, "still_clear")
            game.write(session, old)
        self.weather(special='  - {id: "other"}\n')
        w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(w.close)
        self.assertEqual(w.layer.living, {})
        self.assertTrue(any("'still_clear' given to day 5" in note for note in w.notes), w.notes)
        with SaveRoot.open(self.base / "one") as root:
            again = Session(World(self.zones["zone-a"]), None)
            self.assertTrue(any("given to day 5" in note for note in SaveGame(root).resume(again, self.lock, accept_pack_change=True)))
            self.assertEqual(again.world.set_days, {})
        path = self.save_dir / "world.json"
        w.close()
        for living in ({"zone-a": {"weather_days": {"5": "still_clear"}}}, {"zone-x": {"weather_days": {"5": "other"}}}, {}, {"zone-a": {}},
                       {"zone-a": {"weather_days": {"05": "other"}}}, {"zone-a": {"heard": 60}}, []):
            path.write_text(json.dumps({**json.loads(path.read_text("utf-8")), "living": living}, ensure_ascii=False), "utf-8")
            with self.subTest(living), self.assertRaises(SaveError):
                SharedWorld.open(self.zones, self.save_dir, memory=False)

    def test_a_routine_may_have_a_plan_for_it(self):
        self.weather('  - {day: 1, weather: "still_clear"}\n')
        self.routine(table({**GEESE, "weather": [{"in": ["still_clear"], "plan": [{"say": "灰雁側躺著曬太陽。"}]}]}))
        self.assertEqual([line.say for _, line in World(self.zones["zone-a"]).routine_lines()], ["灰雁側躺著曬太陽。"])

    def test_what_is_wrong_is_an_error_that_says_where(self):
        good = '  - {id: "still_clear"}\n'
        for special, days, said in (
                (good * 2, "", "special_weather[1]: id must be a unique name"), ('  - {id: "salt_haze"}\n', "", "none of the weather_cycle"),
                ('  - {id: "x", note: "一\\n二"}\n', "", "special_weather[0]: note must be one line"),
                (good, '  - {day: 0, weather: "still_clear"}\n', "must be whole numbers of 1 or more"),
                (good, '  - {day: 1, weather: "snow"}\n', "'snow' is not a weather of this zone"),
                (good, '  - {day: 1, weather: "still_clear"}\n' * 2, "day 1 already has a weather"),
                (good, '  - {day: 1, weather: "still_clear", hour: 3}\n', "unknown keys ['hour']")):
            with self.subTest(said):
                self.weather(days, special=special, load=False)
                self.assertTrue(any(said in e for e in self.errors()), self.errors())


REST = "他把銅盤擦乾淨，對著光看了很久，沒有說話。"


class AfterwardsTests(LivingCase):
    """What is still to be seen once a quest is done: in the one turn after the one that did it, and never before."""

    def quest(self, lines: str, *, load=True) -> None:
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        self.text = getattr(self, "text", None) or path.read_text("utf-8")
        path.write_text(self.text.replace("repeatable: false\n", f"repeatable: false\n{lines}", 1), "utf-8")
        if load:
            self.reload()

    def turn(self, w, player="alice", replies=None, action="我坐在石階上。") -> list[str]:
        """What both requests of a turn have under that section."""
        self.turns = getattr(self, "turns", 0) + 1
        model = script(*(replies or (PLAIN[0], scene(f"第 {self.turns} 陣風吹過，{'浪雲燈繩石木沙'[self.turns % 7] * 12}。"))))
        self.assertTrue(w.act(player, action, model).committed)
        found = self.told(model, SEC_FINISHED)
        self.assertEqual(found[0], found[1])
        if not found[1]:
            self.assertNotIn(REST, "\n".join(contents(call["messages"]) for call in model.calls))
        return found[1]

    def test_the_turn_after_has_it_and_no_other_whoever_set_a_world_flag(self):
        (self.zone_dir("zone-a") / "quests" / "lamp.md").write_text(                    # its own flag ends it, and this is still told
            '---\nquest_id: "lamp"\ntitle: "塔頂的燈"\ntype: "side_story"\nzone_id: "zone-a"\nuntil_flags: ["lamp_on"]\n'
            f'afterwards: {{lamp_on: "{REST}"}}\nflag_rules:\n  lamp_on: {{scope: "world", trigger: "玩家點亮塔頂的燈"}}\n---\n\n點亮塔頂的燈。\n', "utf-8")
        self.reload()
        lamp = [plan("點亮塔頂的燈", [], ["lamp_on"]), scene("火苗在玻璃罩裡站直了，光掃過海面。")]
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        self.assertEqual((self.turn(w), self.turn(w, replies=lamp)), ("", ""))
        self.assertEqual(self.ledger("players/alice.json")["living"], {"finished": {"zone": "zone-a", "flag": "lamp_on", "line": line_mark(REST)}})
        self.assertEqual(self.turn(w, "bob"), "")                                            # it was not theirs
        again = self.on_disk(memory=False)
        for world in (w, again):
            self.assertTrue(self.turn(world).startswith(json.dumps({"還看得到": REST}, ensure_ascii=False)))
            self.assertEqual(self.turn(world), "")
        self.assertNotIn("living", self.ledger("players/alice.json"))

    def test_a_turn_that_is_void_takes_nothing_away_and_another_zone_ends_it(self):
        self.quest(f'afterwards: {{relic_found: "{REST}", lantern_lit: "燈在風裡晃。"}}\n')
        w = self.make_world(memory=False)
        self.turn(w, replies=RELIC)
        self.assertFalse(w.act("alice", "我坐著。", script(*PLAIN), commit_check=lambda mark: "no").committed)
        bad = {"narration": "", "present": [], "dialogue": [], "choices": []}
        self.assertTrue(w.act("alice", "我看看四周。", script(PLAIN[0], bad, bad)).told_by_engine)
        self.assertIn(REST, self.turn(w))
        self.turn(w, replies=LIT)
        w.enter("alice", "zone-b")
        self.assertEqual(self.turn(w), "")
        w.enter("alice", "zone-a")
        self.assertEqual(self.turn(w), "")

    def test_a_game_of_one_keeps_it_in_its_save(self):
        self.quest(f'afterwards: {{lantern_lit: "{REST}"}}\n')
        session = Session(World(self.zones["zone-a"]), script(*LIT))
        with SaveRoot.open(self.base / "one", create=True) as root:
            game = SaveGame(root)
            game.start(session)
            self.assertTrue(session.act("我點燈。").committed)
            game.write(session, self.lock)
        with SaveRoot.open(self.base / "one") as root:
            again = Session(World(self.zones["zone-a"]), script(*PLAIN))
            SaveGame(root).resume(again, self.lock)
            self.assertIn(REST, again.preview("我坐著。")["planner"]["messages"][-1]["content"])
            self.assertTrue(again.act("我坐著。").committed)
            self.assertNotIn(REST, json.dumps(again.preview("我坐著。"), ensure_ascii=False))
            self.assertNotIn("living", again.world.snapshot())

    def test_what_is_wrong_is_an_error_that_says_where(self):
        for lines, said in (('afterwards: "x"\n', "afterwards must map a flag"), ("afterwards: {}\n", "afterwards must map a flag"),
                            ('afterwards: {nothing: "x"}\n', "'nothing' is not a flag of this quest"),
                            ('afterwards: {relic_found: ""}\n', "afterwards.relic_found must be one line of 1 to 300"),
                            ('afterwards: {relic_found: "【任務】再找一個"}\n', "afterwards.relic_found must be one line")):
            with self.subTest(said):
                self.quest(lines, load=False)
                self.assertTrue(any(said in e for e in self.errors()), self.errors())
        world = World(self.zones["zone-a"])
        for done in ("relic_found", {}, {"zone": "zone-a"}, {"zone": "zone-a", "flag": "lamp_on"}, {"zone": "zone-a", "flag": 1, "line": "x"}):
            with self.assertRaises(ValueError):
                world.restore({**world.snapshot(), "living": {"finished": done}})


class ReviewTests(LivingCase):
    def quest(self, name: str, lines: str) -> None:
        (self.zone_dir("zone-a") / "quests" / f"{name}.md").write_text(
            f'---\nquest_id: "{name}"\ntitle: "{name}的委託"\ntype: "side_story"\nzone_id: "zone-a"\n{lines}---\n\n{name}的內文。\n'
            + ("world_flag.gate_barred = true\n" if "flag_rules" not in lines else ""), "utf-8")

    def test_a_quest_that_shares_a_flag_tells_nothing_of_one_that_is_not_there_yet(self):
        """The flag may be set for the quest that is there; what the other says brings it about, and what it tells after it, is of a stage
        to come. Once that is on, both are told."""
        folder = self.zone_dir("zone-a") / "events"
        folder.mkdir()
        (folder / "storm.yaml").write_text(json.dumps({
            "schema": "the-seed/world-event/v1", "event_id": "storm", "title": "x", "stages": [
                {"id": "calm", "minutes": 10, "signs": [{"say": "天很悶。"}]}, {"id": "alarm", "minutes": 500, "signs": [{"say": "起風了。"}]}]},
            ensure_ascii=False), "utf-8")
        self.quest("daily", "")
        self.quest("storm", f'during: ["storm/alarm"]\nflag_rules:\n  gate_barred: {{trigger: "玩家在暴風裡抵住閘門"}}\nafterwards: {{gate_barred: "{REST}"}}\n')
        self.reload()
        barred = [plan("把門閂上", [], ["gate_barred"]), scene("門閂落下，木頭悶悶地響了一聲。")]
        for minutes, on in ((0, False), (10, True)):
            with self.subTest(on=on):
                w = self.make_world(memory=False, save=False)
                w.start_event("zone-a", "storm")
                w.advance_clock(minutes)
                model = script(*barred)
                result = w.act("alice", "我把門閂上。", model)
                self.assertEqual((result.committed, result.flags_set), (True, ("gate_barred",)))
                asked = "\n".join(contents(call["messages"]) for call in model.calls)
                self.assertIn("gate_barred", asked)
                self.assertEqual("抵住閘門" in asked, on)
                model = script(PLAIN[0], scene(f"雨點打在第 {minutes} 塊石板上。"))
                self.assertTrue(w.act("alice", "我站著。", model).committed)
                self.assertEqual([REST in text for text in self.told(model, SEC_FINISHED)], [on, on])
        self.quest("daily", f'flag_rules:\n  other: {{}}\nafterwards: {{other: "a"}}\n')
        self.quest("third", f'flag_rules:\n  third: {{}}\nafterwards: {{gate_barred: "b"}}\n')
        path = self.zone_dir("zone-a") / "quests" / "third.md"
        path.write_text(path.read_text("utf-8") + "world_flag.gate_barred = true\n", "utf-8")
        self.assertTrue(any("afterwards.gate_barred: storm.md says it already" in e for e in self.errors()), self.errors())

    def test_files_of_somebody_elses_are_no_part_of_the_pack_whatever_they_are(self):
        """A client's own table, forty files and a link where the engine keeps its own: the lock, the save and the verdict are what they
        were, and a save made before they were looked at opens."""
        w = self.make_world(memory=False)
        w.close()
        before = self.lock
        zone = self.zone_dir("zone-a")
        plain = Session(World(self.zones["zone-a"]), None).preview("我看看四周。")
        (zone / "routine.json").write_bytes(b"\xff\xfe" + b"x" * 400_000)
        (zone / "events").mkdir()
        for n in range(40):
            (zone / "events" / f"cutscene-{n}.yaml").write_text("a: [", "utf-8")
        (self.zone_dir("zone-b") / "events").write_text("a file", "utf-8")
        self.reload()
        self.assertEqual(self.lock, before)
        SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock).close()
        self.assertEqual(Session(World(self.zones["zone-a"]), None).preview("我看看四周。"), plain)
        report = run_audit_report(self.pack, strict=True)
        self.assertEqual(report.code, 0, report.text)
        for said in ("routine.json: it does not say", "'cutscene-0.yaml', 'cutscene-1.yaml', 'cutscene-10.yaml' and 37 more: not read", "nothing of it is read"):
            self.assertIn(said, report.text)

    def test_a_stage_that_leads_nowhere_is_an_error_and_not_a_crash(self):
        folder = self.zone_dir("zone-a") / "events"
        folder.mkdir()
        for key in ("next", "done_next"):
            stage = {"id": "a", "minutes": 1, "signs": [{"say": "a"}], "done_when": {"flags": ["harbor_bell_rung"]}, key: "alram"}
            for name in ("alram", ["alarm"], None, 3):
                (folder / "x.yaml").write_text(json.dumps({"schema": "the-seed/world-event/v1", "event_id": "x", "title": "x", "stages": [
                    {**stage, key: name}, {"id": "alarm", "minutes": 1, "signs": [{"say": "b"}]}]}), "utf-8")
                self.assertTrue(any(f"{key}: " in e and "is neither a stage after this one" in e for e in self.errors()), self.errors())
                self.assertEqual(run_audit_report(self.pack, strict=True).code, 1)

    def test_a_quest_that_is_not_told_of_yet_has_nothing_to_tell_after_a_flag_it_shares(self):
        """One quest is there, the other waits for a flag of its own: what it would say is told once it has begun, and not before."""
        self.quest("daily", "")
        self.quest("inner", f'prerequisites: ["relic_found"]\nflag_rules:\n  gate_barred: {{trigger: "玩家把門閂上"}}\nafterwards: {{gate_barred: "{REST}"}}\n')
        self.reload()
        barred = [plan("把門閂上", [], ["gate_barred"]), scene("門閂落下，木頭悶悶地響了一聲。")]
        for begun in (False, True):
            with self.subTest(begun=begun):
                w = self.make_world(memory=False, save=False)
                if begun:
                    self.act(w, RELIC)
                self.act(w, barred)
                self.assertEqual("finished" in w.players["alice"].living, begun)
                model = script(PLAIN[0], scene("雨點打在石板上。"))
                self.act_with(w, model)
                self.assertEqual(REST in "\n".join(contents(c["messages"]) for c in model.calls), begun)

    def act_with(self, w, model) -> None:
        self.assertTrue(w.act("alice", "我站著。", model).committed)

    def test_what_was_promised_is_told_and_nothing_a_pack_puts_in_its_place(self):
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        text = path.read_text("utf-8")
        path.write_text(text.replace("repeatable: false\n", f'repeatable: false\nafterwards: {{lantern_lit: "{REST}"}}\n', 1), "utf-8")
        self.reload()
        w = self.make_world(memory=False)
        self.act(w, LIT)
        w.close()
        for line, told in ((REST, True), ("暴風把北橋吹斷了。", False)):
            path.write_text(text.replace("repeatable: false\n", f'repeatable: false\nafterwards: {{lantern_lit: "{line}"}}\n', 1).replace("燈塔旁的工具間裡還留著", f"工具間裡還留著{len(line)}"), "utf-8")
            self.reload()
            w = self.on_disk(memory=False, pack_lock=self.lock, accept_pack_change=True)
            model = script(PLAIN[0], scene("雨點打在石板上。"))
            self.act_with(w, model)
            asked = "\n".join(contents(c["messages"]) for c in model.calls)
            self.assertEqual((line in asked, SEC_FINISHED in asked), (told, told))

    def test_a_look_the_engine_tells_elsewhere_leaves_what_was_to_be_told_in_a_save_too(self):
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        path.write_text(path.read_text("utf-8").replace("repeatable: false\n", f'repeatable: false\nafterwards: {{lantern_lit: "{REST}"}}\n', 1), "utf-8")
        self.reload()
        bad = {"narration": "", "present": [], "dialogue": [], "choices": []}
        for replies, line, kept in (((PLAIN[0], bad, bad), "我看看四周。", True), (PLAIN, "我走走。", False)):
            with self.subTest(kept=kept):
                w = self.make_world(memory=False, save=False)
                self.act(w, LIT)
                w.enter("alice", "zone-b")
                self.assertEqual(w.act("alice", line, script(*replies)).told_by_engine, kept)
                self.assertEqual("finished" in w.players["alice"].living, kept)
                place = self.base / f"one-{kept}"
                for zone, told, action in (("zone-a", LIT, "我點燈。"), ("zone-b", replies, line)):
                    with SaveRoot.open(place, create=True) as root:
                        game, session = SaveGame(root), Session(World(self.zones[zone]), None)
                        (game.resume if game.exists() else game.start)(session, *([self.lock] if game.exists() else []))
                        session.llm = script(*told)
                        self.assertTrue(session.act(action).committed)
                        game.write(session, self.lock)
                with SaveRoot.open(place) as root:
                    session = Session(World(self.zones["zone-a"]), None)
                    SaveGame(root).resume(session, self.lock)
                    self.assertEqual(REST in json.dumps(session.preview("我坐著。"), ensure_ascii=False), kept)

    def test_a_line_about_who_leaves_by_the_flag_is_not_told_and_the_author_hears_of_it(self):
        path = card(self.zone_dir("zone-a"), "npc-gate", "守門人")
        path.write_text(path.read_text("utf-8").replace("is_ai_npc: true\n", 'is_ai_npc: true\nappears_when: {until_flags: ["lantern_lit"], afterwards: "回家去了"}\n'), "utf-8")
        quest = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        quest.write_text(quest.read_text("utf-8").replace("repeatable: false\n", 'repeatable: false\nafterwards: {lantern_lit: "守門人把椅子收進屋裡。"}\n', 1), "utf-8")
        self.reload()
        self.assertTrue(any("who has left once the flag holds: it is not told" in n for n in self.zones["zone-a"].warnings), self.zones["zone-a"].warnings)
        w = self.make_world(memory=False)
        self.act(w, LIT)
        model = script(PLAIN[0], scene("雨點打在石板上。"))
        self.act_with(w, model)
        self.assertNotIn("椅子", "\n".join(contents(c["messages"]) for c in model.calls))

    def test_a_turn_in_another_zone_of_a_save_ends_what_was_to_be_told(self):
        """A game of one with two zones: finished in A, one turn in B, back in A."""
        path = self.zone_dir("zone-a") / "quests" / "quest-lighthouse.md"
        path.write_text(path.read_text("utf-8").replace("repeatable: false\n", f'repeatable: false\nafterwards: {{lantern_lit: "{REST}"}}\n', 1), "utf-8")
        self.reload()

        def play(zone: str, replies) -> str:
            with SaveRoot.open(self.base / "one", create=True) as root:
                game, session = SaveGame(root), Session(World(self.zones[zone]), None)
                (game.resume if game.exists() else game.start)(session, *([self.lock] if game.exists() else []))
                asked = json.dumps(session.preview("我坐著。"), ensure_ascii=False)
                if replies:
                    session.llm = script(*replies)
                    self.assertTrue(session.act("我做一件事。").committed)
                game.write(session, self.lock)
            return asked
        play("zone-a", LIT)
        self.assertIn(REST, play("zone-a", None))                 # looked at and written, and no turn was played
        play("zone-b", None)
        self.assertIn(REST, play("zone-a", None))                 # nor there: it is still to be told
        play("zone-b", PLAIN)
        self.assertNotIn(REST, play("zone-a", None))


if __name__ == "__main__":
    unittest.main()
