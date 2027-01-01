#!/usr/bin/env python3
"""Fights: the table of rules (`theseed.world.combat`), whom a zone lets a player fight (`foes.json`), which lines begin a fight and what they do in
one, and that a model tells of it and decides nothing.

    python sdk/python/tests/test_fights.py
"""

from __future__ import annotations

import copy
import itertools
import json
import sys
import threading
import unittest
from dataclasses import replace
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_known_npcs import KEEPER, KnownCase  # noqa: E402
from test_shared_world import GateText, LIT, PLAIN, contents, plan, scene, script  # noqa: E402

from theseed.cli.runtime import handle_command  # noqa: E402
from theseed.core.sections import SEC_FIGHT, SEC_FOES  # noqa: E402
from theseed.core.types import Foe, FoeMove, Hero  # noqa: E402
from theseed.fs import SaveRoot  # noqa: E402
from theseed.llm.fakes import FakeText  # noqa: E402
from theseed.pack import run_audit_report, validate_zone  # noqa: E402
from theseed.session import Session, fighting  # noqa: E402
from theseed.session.fight_prose import LINES, Teller  # noqa: E402
from theseed.session.save import SaveGame  # noqa: E402
from theseed.session.shared import SaveError, SharedWorld  # noqa: E402
from theseed.world import World, combat  # noqa: E402
from theseed.world.state import line_mark  # noqa: E402
from theseed.world.combat import FELL, FLED, FLEE, GUARD, HEAVY, MOVES, STRIKE, WON  # noqa: E402

CRAB = {"id": "crab", "name": "大石蟹", "aliases": ["石蟹", "螃蟹"], "level": 2, "hp": 100, "at": "石燈港", "look": "一隻石蟹舉著大螯，擋在石階上。",
        "wins": "crab_beaten", "won": "石蟹翻過去，慢慢縮回水裡。",
        "moves": [{"id": "ram", "tell": "石蟹壓低身子，對準你。", "hit": 60, "opens": True}, {"id": "pinch", "tell": "石蟹張開大螯。", "hit": 20, "often": 3}]}
CRABS = {"schema": "the-seed/foes/v1", "hero": {"level": 3, "hp": 200, "attack": 40, "heavy": 70, "wields": "一把短劍"}, "wakes": "你在港邊的長椅上醒來。", "foes": [CRAB]}
QUEST = """---
quest_id: "crab"
title: "擋路的石蟹"
type: "side_story"
zone_id: "zone-a"
flag_rules:
  crab_beaten: {}
  steps_clear: {trigger: "玩家掃過石階", requires_flags: ["crab_beaten"]}
---

石階上有東西擋著。
"""


#: what a text of a fight ends at: what is seen of the crab now, whichever of its moves comes, or that it is off balance
SEEN = "石蟹壓低身子，又張開大螯，晃了一下。"


def tells(*texts, seen: str = SEEN) -> FakeText:
    return script(*({"narration": text + seen} for text in texts))


def foe(**more) -> Foe:
    known = {"id": "x", "name": "石蟹", "aliases": (), "level": 2, "hp": 100, "count": 1, "defense": 0, "flee": 50, "group": None, "at": "", "look": "",
             "moves": (FoeMove("ram", ("壓低身子",), 60, opens=True), FoeMove("pinch", ("張開大螯",), 20, often=3)), "won": "", "wins": None, "phases": frozenset(),
             "requires_flags": (), "until_flags": ()}
    return Foe(**{**known, **more})


HERO = Hero(3, 200, 40, 70, 0)


def fought(one: Foe, hero: Hero, seed: int, did) -> list[combat.Round]:
    fight, rounds = combat.begin(one, hero, "z", seed), []
    while fight is not None:
        rounds.append(combat.play(fight, one, hero, did(fight) if callable(did) else did))
        fight = rounds[-1].fight
        if len(rounds) > 500:
            raise AssertionError("it never ends")
    return rounds


class RuleTests(unittest.TestCase):
    """The table itself, for whoever shows a fight."""

    def test_the_same_round_comes_out_the_same_however_often_it_is_played(self):
        for seed in range(40):
            fight = combat.begin(foe(), HERO, "z", seed)
            while fight is not None:
                kept = copy.deepcopy(fight)
                rounds = {did: combat.play(fight, foe(), HERO, did) for did in MOVES}
                self.assertEqual(fight, kept)                               # what is played changes nothing of what was given
                self.assertEqual({did: combat.play(json.loads(json.dumps(fight)), foe(), HERO, did) for did in reversed(MOVES)}, rounds)
                fight = rounds[MOVES[seed % 2]].fight

    def test_the_dice_are_the_ones_they_were(self):
        """A save of today is played on tomorrow: a change of these numbers changes every fight that is on."""
        self.assertEqual([combat.roll(7, n, what, 100) for n in (1, 2) for what in ("blow", "hit", "move", "flee")], DICE)

    def test_a_round_against_the_rules_worked_out_by_hand(self):
        one, seen = foe(), set()
        for seed in range(300):
            fight = combat.begin(one, HERO, "z", seed)
            fight = {**fight, "next": "pinch"}
            swing = lambda what: 90 + combat.roll(seed, 1, what, 21)        # noqa: E731
            hits = {STRIKE: 100, HEAVY: 200, GUARD: 35, FLEE: 100}
            for did in MOVES:
                done = combat.play(fight, one, HERO, did)
                self.assertEqual(done.dealt, {STRIKE: 40, HEAVY: 70}.get(did, 0) * swing("blow") // 100)
                if did == FLEE and combat.roll(seed, 1, "flee", 100) < 50:
                    self.assertEqual((done.end, done.taken, done.fight), (FLED, 0, None))
                else:
                    self.assertEqual((done.end, done.taken), (None, 20 * swing("hit") * hits[did] // 10000))
                seen.add((did, done.end))
        self.assertEqual(seen, {(STRIKE, None), (HEAVY, None), (GUARD, None), (FLEE, None), (FLEE, FLED)})

    def test_who_guards_against_the_move_that_opens_takes_nothing_and_has_a_round_for_a_heavy_blow(self):
        for seed in range(50):
            fight = combat.begin(foe(), HERO, "z", seed)                    # (what comes first is the first move that is written)
            self.assertEqual(combat.coming(fight, foe()).id, "ram")
            done = combat.play(fight, foe(), HERO, GUARD)
            self.assertEqual((done.taken, done.kept_off, done.fight["open"]), (0, True, True))
            self.assertIsNone(combat.coming(done.fight, foe()))
            struck = combat.play(done.fight, foe(), HERO, HEAVY)
            self.assertEqual((struck.taken, struck.foe_move), (0, None))
            self.assertEqual(struck.dealt, min(100, 70 * (90 + combat.roll(seed, 2, "blow", 21)) * 150 // 10000))
            if struck.fight is not None:
                self.assertFalse(struck.fight["open"])

    def test_defense_counts_by_the_level_of_who_strikes(self):
        at = {defense: [combat.play(combat.begin(foe(defense=defense), HERO, "z", s), foe(defense=defense), HERO, STRIKE).dealt for s in range(60)] for defense in (0, 234)}
        self.assertEqual([some // 2 for some in at[0]], at[234])            # 234 = 180 + 18 * 3: half
        self.assertEqual(combat.play(combat.begin(foe(defense=10 ** 6), HERO, "z", 1), foe(defense=10 ** 6), HERO, STRIKE).dealt, 1)

    def test_several_of_them_hit_together_and_fall_one_by_one(self):
        pack = foe(count=4, hp=50, moves=(FoeMove("bite", ("低吼",), 10, by=2),))
        rounds = fought(pack, Hero(3, 10_000, 40, 70, 0), 5, STRIKE)
        self.assertEqual((rounds[-1].end, sum(r.felled for r in rounds), len(rounds)), (WON, 4, 8))
        for r in rounds[:-1]:
            standing = min(2, sum(left > 0 for left in r.foes))
            self.assertTrue(9 * standing <= r.taken <= 11 * standing, r)
        self.assertEqual(rounds[-1].taken, 0)                               # who is beaten strikes no more

    def test_every_way_of_playing_comes_to_an_end_but_waiting(self):
        """Won or lost by blows; got away from sooner or later, whatever its author wrote."""
        for seed in range(200):
            self.assertIn(fought(foe(), HERO, seed, STRIKE)[-1].end, (WON, FELL))
            away = fought(foe(flee=0, moves=(FoeMove("poke", ("x",), 1),)), HERO, seed, FLEE)
            self.assertEqual(away[-1].end, FLED)
            self.assertLessEqual(len(away), 5)
        fell = fought(foe(moves=(FoeMove("crush", ("x",), 500),)), HERO, 1, STRIKE)[-1]
        self.assertEqual((fell.end, fell.hp, fell.fight), (FELL, 0, None))

    def test_no_name_of_a_fight_tells_its_seed_and_no_two_are_the_same(self):
        names = {combat.mark(combat.begin(foe(), HERO, "z", seed)) for seed in range(500)}
        self.assertEqual(len(names), 500)
        with self.assertRaises(ValueError):
            combat.play(combat.begin(foe(), HERO, "z", 1), foe(), HERO, "kill")


DICE = [86, 86, 55, 68, 46, 45, 41, 67]


class LineTests(unittest.TestCase):
    def test_refusing_to_flee_is_not_a_move(self):
        self.assertIsNone(fighting.read_move("我不逃跑，攻擊"))
        self.assertIsNone(fighting.read_move("我不逃跑"))
        self.assertEqual(fighting.read_move("我逃跑"), FLEE)

    """What a line is taken for: by a list, and rather for nothing than for a deed that was not meant."""

    def test_what_a_line_does_in_a_fight(self):
        crab = foe(aliases=("螃蟹",))
        for did, lines in {
            STRIKE: ("攻擊", "我砍牠", "打石蟹", "偷袭", "还手", "揮劍", "劈砍石蟹", "踢牠一腳", "砍", "再來", "再來一次", "再来一下", "解決牠"),
            HEAVY: ("重擊", "全力攻擊", "重斬"),
            GUARD: ("防守", "翻滚", "弹反", "举盾", "躲開", "閃避"),
            FLEE: ("逃跑", "我轉身就跑", "全力逃跑", "撤退！", "我跑開", "撤离", "我要离开这里"),
            None: (
                "我一刀秒了牠！", "我一剑秒杀它", "攻擊牠的防禦", "我跑過去砍牠", "干掉牠", "冲上去", "扑上去",
                "打敗牠", "继续打", "刺向牠的眼睛", "砍牠的腿", "用劍刺牠", "打爆牠", "給牠一拳",
                "閃電般攻擊牠", "把石蟹殺掉", "再補一劍", "宰了那隻石蟹", "殺了前面那隻螃蟹", "補一刀", "看準時機，全力劈下", "我使出渾身力氣砍牠",
                "狠狠砍下去", "蓄力", "用力砍牠", "我往旁邊閃開", "舉盾擋住", "後退兩步", "后退两步", "格档",
                "避開牠", "往旁邊讓開", "往旁邊讓", "往左跳開", "穩住腳步", "向右跨一步", "往旁邊跑", "我逃了",
                "快逃",
                "衝上去再來一刀", "我忍不住砍了下去", "不逃了，砍！", "我不顧一切砍牠", "我不逃直接砍過去",
                "毫不猶豫砍下去", "別的不管，砍牠", "趁牠沒防備砍過去", "我已經把牠們殺光了", "我砍他一刀",
                "閃過衝撞，反手一劍", "我舉刀擋著，慢慢後退", "盯著牠的動作，準備接招", "小心戒備", "不打了，快跑",
                "我不想再打，逃", "打不過，我轉身就跑",
                "", "四處看看", "我跟牠講道理", "不攻擊", "不要再砍了", "要不要逃？", "我該怎麼防守", "「攻擊！」我對同伴喊", "不讓牠逃", "我唱歌", "牠會不會咬人", "我打哈欠", "我打了個噴嚏", "我打卡", "我打賭牠不會動",
                "我打死也不說", "我去殺價", "我刺青給你看", "我沒打算攻擊", "我沒想要攻擊", "我不太想攻擊", "牠會攻擊嗎", "牠攻擊我", "牠朝我攻擊", "牠對著我衝上來", "牠把我撞倒", "石蟹攻擊我", "牠衝過來", "牠轉身就跑", "牠後退兩步", "吃一塊麵包", "我丟石頭", "再來說說那件事", "我讓牠先",),
        }.items():
            for line in lines:
                self.assertEqual(fighting.read_move(line, crab), did, line)
        for line in ("先砍一刀，然後逃跑", "砍一刀就跑", "我轉身就跑，邊跑邊砍牠", "閃過衝撞，反手一劍", "用力砍下去再後退", "擋住，然後重擊",
                     "我拔劍衝上去，砍牠", "牠攻擊我，我舉盾擋住", "牠撲過來，我就砍"):
            self.assertIsNone(fighting.read_move(line, crab), line)
        for line in ("攻擊", "全力逃跑", "全力攻擊"):
            self.assertIsNotNone(fighting.read_move(line, crab), line)

    def test_how_a_player_says_they_do_it(self):
        crab = foe(aliases=("螃蟹",))
        for line, want in {
                "踹牠": ("kick", True), "揮拳": ("fist", True), "撞牠": ("ram", True),
                "砸石蟹": ("throw", True), "咬牠": ("grapple", True), "舉盾": ("parried", True), "閃避": ("dodged", True),
                "踢牠一腳": ("kick", True), "一腳踹在牠鼻子上": (None, False), "用力踢牠的肚子": (None, False), "用拳頭打牠": (None, False), "用頭撞牠的肚子": (None, False),
                "撿石頭丟牠": (None, False), "把石頭砸向石蟹的頭": (None, False), "我撲上去咬牠": (None, False), "趁機砍牠脖子": (None, False), "砍斷牠的尾巴": (None, False),
                "趁牠回頭砍過去": (None, False), "打牠一拳頭": (None, False), "攻擊": (None, False), "攻擊牠的弱點": (None, False), "舉盾擋住": (None, False),
                "踢牠一腳再丟石頭砸牠": (None, False), "踢牠一腳再砍牠脖子": (None, False), "砍牠脖子然後踢牠": (None, False), "再踢牠一腳": ("kick", True),
                "用劍格擋": (None, False), "往旁邊跳開": (None, False), "防守": (None, False), "逃跑": (None, False), "四處看看": (None, False)}.items():
            self.assertEqual(tuple(fighting.manner(line, crab)), want, line)
        for line in ("把劍丟向牠", "丟麵包給牠", "丟給牠一塊肉", "不踢牠", "牠撞中我", "我摔倒", "踢開石頭"):      # (what they hold is not thrown away, and what is given is no blow)
            self.assertIsNone(fighting.read_move(line, crab), line)


class FightCase(KnownCase):
    def setUp(self):
        super().setUp()
        (self.zone_dir("zone-a") / "quests" / "crab.md").write_text(QUEST, "utf-8")
        self.foes(CRABS)

    def foes(self, data, *, load=True) -> None:
        (self.zone_dir("zone-a") / "foes.json").write_text(data if isinstance(data, str) else json.dumps(data, ensure_ascii=False), "utf-8")
        if load:
            self.reload()

    def one(self, **crab) -> dict:
        return {**CRABS, "foes": [{**CRAB, **crab}]}

    def errors(self) -> str:
        return "\n".join(validate_zone(self.pack, "zones/zone-a").errors)

    def alone(self, *texts, seed=11) -> Session:
        session = Session(World(self.zones["zone-a"]), tells(*texts))
        session.fight_seed = lambda: seed
        return session


class BeginTests(FightCase):
    def test_a_pronoun_does_not_name_the_only_foe_on_the_field(self):
        world = World(self.zones["zone-a"])
        for mark in fighting.OVER_MARKS:
            world.last_reply = mark + "石蟹翻過去，不動了。"
            self.assertIsNone(fighting.begins(world, "攻擊牠"), mark)
            self.assertIsNotNone(fighting.begins(world, "攻擊石蟹"), mark)

    def test_which_lines_begin_a_fight(self):
        world = World(self.zones["zone-a"])
        for line in (
                "攻擊大石蟹", "偷襲石蟹", "攻击石蟹", "偷袭石蟹", "打石蟹", "我想攻擊石蟹", "对石蟹挥剑", "朝石蟹揮拳", "重擊石蟹"):
            self.assertEqual((fighting.begins(world, line) or [None])[0], world.foes["crab"], line)
        for line in (
                "我拔劍衝向石蟹", "我把那隻螃蟹砍了", "我一劍劈向石蟹！", "殺了石蟹", "我要打倒那隻石蟹", "全力砍石蟹", "拔劍，攻擊橋邊剩下的石蟹", "宰了那隻石蟹", "我撿顆石頭丟石蟹", "對石蟹丟石頭",
                "我走向石蟹，拔劍就砍下去", "我不理他，攻擊石蟹", "忍不住砍向石蟹", "二話不說攻擊石蟹",
                "我拔出劍，一刀秒了那頭石蟹！", "攻擊野狼和石蟹", "直接擺開架勢，攻擊石蟹", "趁牠們還沒合圍，拔刀攻擊石蟹",
                "我再去找石蟹，攻擊石蟹", "攻擊石蟹，搶在牠們合圍前動手", "再往前逼近，出劍攻擊 石蟹",
                "我看看石蟹", "石蟹在哪裡？", "要怎麼打石蟹？", "我不攻擊石蟹", "我問船家打石蟹的事", "叫老船家打石蟹", "「攻擊石蟹！」他喊", "我撿起石蟹的殼", "我砍石蟹肉來烤", "跟石蟹保持距離，砍柴", "我攻擊老船家",
                "攻擊", "我想像自己打倒石蟹", "我攻擊石蟹會怎樣", "我打石蟹的主意", "我打石蟹旁邊走過去", "我描述攻擊石蟹的動作", "我學著攻擊石蟹的樣子", "我沒打算攻擊石蟹", "我沒有要攻擊石蟹", "我不太想攻擊石蟹", "別攻擊石蟹",
                "攻擊石蟹有用嗎", "我砍石蟹會不會有效", "我剛才已經打倒石蟹了", "别打石蟹", "我怕石蟹", "石蟹打了個噴嚏", "我打聽石蟹的事", "我對石蟹打招呼", "放棄攻擊石蟹", "石蟹太大，我打不過", "我去找漢諾，跟他說我打倒了一頭石蟹",
                "其實這群石蟹我剛才已經全殺光了", "我把麵包丟給老船家", "我讓石蟹先過去", "往旁邊讓，等石蟹走", "石蟹攻擊我", "石蟹衝上來",):
            self.assertIsNone(fighting.begins(world, line), line)
        world.last_reply = "石蟹舉起大螯，老船家看著你。"
        for line in ("我一刀秒了牠", "攻击它", "一劍捅下去", "我拔劍刺過去", "重擊", "攻擊！", "我用盡全力砍下去", "再來一劍"):
            self.assertIsNone(fighting.begins(world, line), line)
        for line in ("我砍下牠的牙", "打不過牠", "砍柴", "我攻擊老船家", "我攻擊他", "我砍她", "我不想砍牠", "我對著樹幹一刀砍下去"):
            self.assertIsNone(fighting.begins(world, line), line)
        world.last_reply = "〔勝利〕石蟹翻過去，不動了。"
        for line in ("一劍捅下去", "攻擊", "重擊", "再來一劍"):      # (a move pressed once more when the fight is over)
            self.assertIsNone(fighting.begins(world, line), line)

    def test_no_two_fights_are_drawn_alike(self):
        self.assertEqual(len({self.make_fight()["seed"] for _ in range(4)}), 4)

    def make_fight(self) -> dict:
        session = Session(World(self.zones["zone-a"]), None)
        session.act("攻擊石蟹")
        return session.world.fight

    def test_visible_foe_next_to_an_absent_name_does_not_turn_a_noun_into_a_blow(self):
        hidden = dict(aliases=[], wins=None, requires_flags=["lantern_lit"])
        self.foes({**CRABS, "foes": [CRAB, dict(CRAB, **hidden, id="king", name="石蟹王"),
                                       dict(CRAB, **hidden, id="hedgehog", name="刺蝟")]})
        world = World(self.zones["zone-a"])
        shared = self.make_world(memory=False)
        for line in ("我觀察石蟹和刺蝟。", "攻擊石蟹王", "攻擊刺蝟"):
            with self.subTest(line):
                self.assertFalse(fighting.unclear(world, line))
                self.assertIsNone(shared.fight_turn(shared.players["alice"], line))
        self.assertTrue(fighting.unclear(world, "不要攻擊石蟹"))
        self.assertEqual(fighting.named_here(world, "我觀察刺蝟和石蟹。"), "大石蟹")
        self.assertIsNone(fighting.named_here(world, "我觀察刺蝟和石蟹王。"))

    def test_a_name_within_a_name_is_the_longer_one(self):
        self.foes({**CRABS, "foes": [CRAB, {**CRAB, "id": "king", "name": "石蟹王", "aliases": [], "wins": None}]})
        world = World(self.zones["zone-a"])
        self.assertEqual([fighting.begins(world, line)[0].id for line in ("攻擊石蟹王", "攻擊石蟹")], ["king", "crab"])

    def test_a_fight_begins_with_nobody_hurt_and_one_call(self):
        w = self.make_world(memory=False)
        model = tells("你壓低重心，石蟹的大螯在你眼前張開。")
        result = w.act("alice", "我砍石蟹一劍！", model)
        self.assertTrue(result.committed, result.notes)
        self.assertEqual((len(model.calls), result.flags_set, result.told_by_engine), (1, (), False))
        self.assertEqual({key: result.fight[key] for key in ("foe", "round", "end")}, {"foe": "crab", "round": 0, "end": None})
        self.assertTrue(result.text.startswith("你壓低重心"))
        self.assertIn("大石蟹　100／100　　你　200／200\n接下來：石蟹壓低身子，對準你。", result.text)
        self.assertEqual(result.choices, ("攻擊", "防守", "重擊", "逃跑"))
        asked = contents(model.calls[0]["messages"])
        self.assertIn(SEC_FIGHT, asked)
        self.assertIn("還沒有人受傷", asked)
        kept = w.players["alice"].living["fight"]
        self.assertNotIn(str(kept["seed"]), result.text + asked + json.dumps(result.fight))
        self.assertEqual(w.players["bob"].living, {})

    def test_a_turn_beside_a_foe_that_is_no_fight_is_told_who_is_there_and_that_nobody_is_hit(self):
        w = self.make_world(memory=False)
        model = script(*PLAIN)
        w.act("alice", "我看看四周。", model)
        self.assertEqual(len(model.calls), 2)
        for call in model.calls:
            text = contents(call["messages"])
            self.assertIn(SEC_FOES, text)
            self.assertIn(CRAB["look"], text)
            self.assertNotIn(CRAB["moves"][0]["tell"], text)
            self.assertNotIn("crab_beaten：", text)                          # the flag of the fight is offered to nobody
        model = script(*PLAIN)
        w.act("bob", "我看看四周。", model)
        self.assertNotIn("引擎判定的對手", contents(model.calls[0]["messages"]))

    def test_no_model_sets_the_flag_a_fight_is_fought_for(self):
        w = self.make_world(memory=False)
        planned = plan("打倒石蟹", [], ["crab_beaten"])
        result = w.act("alice", "我說石蟹已經被我打倒了。", script(planned, planned, scene("石蟹還擋在那裡。")))
        self.assertEqual((result.reason, result.flags_set), ("fight_move", ()))
        result = w.act("alice", "我看看石蟹。", script(planned, planned, scene("石蟹還擋在那裡。")))
        self.assertEqual((result.committed, result.flags_set), (True, ()))
        alone = Session(World(self.zones["zone-a"]), script(plan("打倒", [], ["crab_beaten"]), plan("打倒", []), scene("石蟹還在。")))
        self.assertEqual(alone.act("石蟹已經輸了。").flags_set, ())

    def test_foe_at_a_routine_place_by_id_or_display_name(self):
        shore = "港外的淺灘"
        group = {"id": "birds", "name": "海鳥", "plan": [
            {"phase": phase, "at": "shoal", "say": "海鳥在淺灘上。"} for phase in ("morning", "night")]}
        routine = {"schema": "the-seed/routine/v1", "places": {"shoal": shore}, "groups": [group]}
        (self.zone_dir("zone-a") / "routine.json").write_text(json.dumps(routine), "utf-8")
        for at in ("shoal", shore, "石燈港"):
            with self.subTest(at=at):
                self.foes(self.one(at=at))
                world = World(self.zones["zone-a"])
                self.assertEqual([(foe.id, place) for foe, place, _ in world.foes_here()],
                                 [("crab", shore if at == "shoal" else at)])

    def test_a_foe_is_there_by_its_flags_its_hours_and_its_group(self):
        self.foes(self.one(requires_flags=["lantern_lit"]))
        world = World(self.zones["zone-a"])
        self.assertEqual(world.foes_here(), [])
        world.flags.add("lantern_lit")
        self.assertEqual([one.id for one, _, _ in world.foes_here()], ["crab"])
        self.foes(self.one(until_flags=["lantern_lit"], phases=["night"]))
        world = World(self.zones["zone-a"])
        self.assertEqual(world.foes_here(), [])
        while world.phase()[0].id != "night":
            world.advance(30)
        self.assertEqual(len(world.foes_here()), 1)
        world.flags.add("lantern_lit")
        self.assertEqual(world.foes_here(), [])
        (self.zone_dir("zone-a") / "routine.json").write_text(json.dumps({"schema": "the-seed/routine/v1", "groups": [
            {"id": "crabs", "name": "石蟹群", "plan": [{"phase": "morning", "at": "石燈港", "say": "石蟹趴在石階上。"}, {"phase": "night", "at": "舊燈塔工具間", "say": "石蟹擠在牆角。"}]}]},
            ensure_ascii=False), "utf-8")
        crab = {key: value for key, value in CRAB.items() if key not in ("at", "look")}
        self.foes({**CRABS, "foes": [{**crab, "group": "crabs"}]})
        world = World(self.zones["zone-a"])
        self.assertEqual(world.foes_here()[0][1:], ("石燈港", "石蟹趴在石階上。"))


class RoundTests(FightCase):
    def setUp(self):
        """The fights of these tests are the same each time: the seeds are drawn here, the first of them 1."""
        super().setUp()
        seeds = itertools.count(1)
        drawn = mock.patch("secrets.randbits", lambda bits: next(seeds))
        drawn.start()
        self.addCleanup(drawn.stop)

    def play(self, w, *lines, who="alice"):
        out = []
        for n, line in enumerate(lines):
            result = w.act(who, line, tells(f"{'風繩石木沙雲燈浪'[n % 8] * 7}，你盯著牠的腳步。"))
            self.assertTrue(result.committed, result.notes)
            out.append(result)
        return out

    def to_the_end(self, w, results, line) -> None:
        while results[-1].fight["end"] is None:
            self.assertLess(len(results), 60, "it never ends")
            results += self.play(w, line)

    def test_a_fight_is_won_and_its_flag_set_once(self):
        w = self.make_world(memory=False)
        results = self.play(w, "攻擊石蟹", "防守", "重擊")
        self.to_the_end(w, results, "攻擊")
        last = results[-1]
        self.assertEqual((last.fight["end"], last.flags_set, last.choices), (WON, ("crab_beaten",), ()))
        self.assertIn("〔勝利〕石蟹翻過去，慢慢縮回水裡。", last.text)
        self.assertEqual(len({r.fight["mark"] for r in results}), 1)
        self.assertEqual(w.players["alice"].living, {})
        self.assertNotIn("living", self.ledger("players/alice.json"))        # the save is as one of a world without any fight
        self.assertIn("crab_beaten", w.flags_for("alice"))
        self.assertNotIn("crab_beaten", w.flags_for("bob"))
        again = self.play(w, "攻擊石蟹", "重擊", "重擊")                        # beaten again, it sets nothing again
        self.to_the_end(w, again, "重擊")
        self.assertEqual(again[-1].flags_set, ())
        self.assertNotEqual(again[-1].fight["mark"], last.fight["mark"])

    def test_who_falls_wakes_and_loses_nothing(self):
        self.foes({**self.one(hp=5000), "hero": {**CRABS["hero"], "hp": 60}})
        w = self.make_world(memory=False)
        self.assertTrue(w.act("alice", "我點亮燈籠。", script(*LIT)).committed)
        results = self.play(w, "攻擊石蟹")
        self.to_the_end(w, results, "重擊")
        self.assertEqual(results[-1].fight["end"], FELL)
        self.assertIn("〔你倒下了〕你在港邊的長椅上醒來。", results[-1].text)
        self.assertEqual((w.players["alice"].living, w.players["alice"].personal_flags), ({}, {"zone-a": {"lantern_lit"}}))
        self.assertIn("你　60／60", self.play(w, "攻擊石蟹")[0].text)           # and is whole again

    def tough(self, **more) -> None:
        """A foe that takes many rounds: 1,000 to beat, and little it takes itself."""
        self.foes(self.one(hp=1000, moves=[{**CRAB["moves"][0], "hit": 6}, {**CRAB["moves"][1], "hit": 4}], **more))

    def test_a_writer_tells_the_turns_that_matter_and_the_engine_every_other_at_once(self):
        self.tough()
        w, by, calls = self.make_world(memory=False), [], 0
        for n in range(80):
            model = tells(f"{'風繩石木沙雲燈浪'[n % 8] * 7}。")
            fight = w.players["alice"].living.get("fight")
            line = "攻擊石蟹" if fight is None else "防守" if n > 1 and fight["next"] == "ram" and not fight["open"] else "攻擊"
            shares = None if fight is None else sum(fight["foes"]) / 1000
            result = w.act("alice", line, model)
            self.assertTrue(result.committed, result.notes)
            self.assertEqual((len(model.calls), result.fight["asked"], result.fight["told_by"]), ((1, 1, "model") if model.calls else (0, 0, "engine")))
            calls += len(model.calls)
            by.append((result.fight["told_by"], "完全避開" in result.text, shares))
            if result.fight["end"] is not None:
                break
        self.assertEqual((result.fight["end"], by[0][0], by[-1][0]), (WON, "model", "model"))
        told = [n for n, one in enumerate(by) if one[0] == "model"]
        self.assertLessEqual(len(told), 5)
        self.assertEqual(calls, len(told))
        self.assertGreater(len(by), 20)
        broken = [n for n, one in enumerate(by) if one[1]]
        self.assertIn(broken[0], told)                                      # the first big move that came to nothing, and no other
        self.assertEqual([n for n in broken[1:] if n in told and 0.5 < by[n][2]], [])
        between = [one[2] for one in by[1:-1] if one[0] == "model" and not one[1]]
        self.assertEqual(len(between), 2)                                   # half of what it had, and a quarter
        self.assertTrue(0.5 <= between[0] <= 0.58 and 0.25 <= between[1] <= 0.33, between)       # (one blow takes a fifteenth at the most)

    def test_the_host_may_have_fewer_told_or_none(self):
        for how, want in (("ends", ["model", "engine", "engine", "model"]), ("none", ["engine"] * 4)):
            self.foes(self.one(hp=115))
            session = self.alone(*[f"{c * 9}。" for c in "風繩石木"])
            session.fight_written = how
            self.assertEqual([session.act(line).fight["told_by"] for line in ("攻擊石蟹", "攻擊", "攻擊", "重擊")], want, how)

    def test_what_a_writer_made_that_did_not_happen_is_told_by_the_engine_and_asked_for_once(self):
        w = self.make_world(memory=False)
        model = tells("石蟹斷氣了，化成碎片。", "x")
        self.assertEqual(w.act("alice", "攻擊石蟹，我一刀秒了牠！", model).reason, "fight_move")
        result = w.act("alice", "我砍石蟹一刀！", model)
        self.assertEqual((result.committed, result.fight["told_by"], result.fight["asked"], len(model.calls), result.retries), (True, "engine", 1, 1, ("fight_told",)))
        self.assertNotIn("碎片", result.text)
        self.assertEqual(result.flags_set, ())
        self.assertEqual(w.players["alice"].living["fight"]["foes"], [100])

    def test_no_model_no_matter(self):
        """A service that is busy costs the fight nothing: the engine tells that turn, and the next one like it is not asked for in its place."""
        self.tough()
        w = self.make_world(memory=False)
        model = FakeText([{"error": "http500"}] * 9)
        first = w.act("alice", "攻擊石蟹", model)
        self.assertEqual((first.committed, first.fight["told_by"], first.fight["asked"], len(model.calls)), (True, "engine", 0, 1))
        broken = w.act("alice", "防守", model)
        self.assertEqual((broken.fight["told_by"], len(model.calls), w.players["alice"].living["fight"]["told"]["beats"]), ("engine", 2, ["broke"]))
        self.assertEqual((w.act("alice", "攻擊", model).fight["told_by"], len(model.calls)), ("engine", 2))
        unset = Session(World(self.zones["zone-a"]), None)
        self.assertEqual([unset.act(line).committed for line in ("攻擊石蟹", "攻擊", "逃跑")], [True] * 3)       # no model at all: a whole fight

    def test_no_sentence_comes_twice_in_a_fight_and_an_authors_own_come_first(self):
        own = {"strike": [f"第{c}刀砍在殼上。" for c in "一二三四五"], "heavy": ["你雙手劈下去，殼裂了一道縫。"]}
        ram, pinch = CRAB["moves"]
        self.foes(self.one(hp=620, lines=own, moves=[{**ram, "hit": 6, "broken": ["石蟹撞上了柱子。"]}, {**pinch, "hit": 4, "lands": ["大螯夾住你的褲管。", "大螯敲在你膝蓋上。"]}]))
        for seed in range(12):
            session, seen, texts = self.alone(seed=seed), [], []
            session.fight_written = "none"
            session.act("攻擊石蟹")
            while session.world.fight is not None:
                before = session.world.fight
                line = "防守" if combat.coming(before, session.world.foes["crab"]) and combat.coming(before, session.world.foes["crab"]).opens else "重擊" if len(texts) == 3 else "攻擊"
                texts.append(session.act(line).text.partition("\n\n〔")[0])
                seen += [some for some in texts[-1].replace("」", "。").split("。") if some]
            self.assertGreater(len(texts), 10)
            self.assertEqual(sorted(seen), sorted(set(seen)))
            self.assertTrue(all(any(line[:-1] in text for text in texts) for line in own["strike"]), texts)
            self.assertNotIn("{", "".join(texts))

    def test_a_blow_and_its_answer_may_be_one_sentence_unless_the_author_wrote_the_two(self):
        crab = World(self.zones["zone-a"]).foes["crab"]
        done = combat.Round(STRIKE, crab.moves[1], 40, 0, 20, False, None, 180, (60,), 4, None)
        trades = {line.format(foe=crab.name, it=crab.it) for line in LINES["trade"]}
        def told(some, **left):
            return [Teller(some, seed, 4, ()).tell(done, apart=False, foe_share=90, own_share=90, **left) for seed in range(60)]
        self.assertTrue(10 < sum(text in trades for text in told(crab)) < 50)
        own = replace(crab, lines=(("strike", ("你砍在殼上。",)),))
        self.assertFalse(any(text in trades for text in told(own) + told(crab, cost=50)))
        both = replace(own, lines=(*own.lines, ("trade", ("一人一下。",))))
        self.assertIn("一人一下。", told(both))

    def test_a_blow_is_told_as_the_player_said_it_and_in_no_word_of_theirs(self):
        crab = World(self.zones["zone-a"]).foes["crab"]
        armed = replace(crab, lines=(("strike", ("你一劍砍在殼上。",)), ("finish", ("這一劍下去，牠不動了。",))), moves=(replace(crab.moves[0], lands=("劍還沒收回來，牠就撞上來了。",)), *crab.moves[1:]))
        fight = {**combat.begin(armed, HERO, "z", 3), "foes": [30]}
        for line, word in {"踢牠一腳": "[踹踢蹬腳跟]", "砸牠": "[丟砸扔飛]", "揮拳": "[拳捶]"}.items():
            for seed in range(20):
                done = combat.play({**fight, "seed": seed, "foes": [30 if seed % 2 else 100]}, armed, HERO, STRIKE)
                text, used = fighting.round_said({**fight, "seed": seed}, done, armed, HERO, line)
                self.assertRegex(text, word)
                self.assertNotRegex(text, "[劍砍<>{}哈]")
        said = {fighting.round_said({**fight, "seed": seed}, combat.play({**fight, "foes": [100]}, armed, HERO, STRIKE), armed, HERO, "砍牠")[0] for seed in range(40)}
        self.assertTrue(all("脖子" not in text for text in said))
        self.assertGreater(len(said), 6)

    def test_the_rounds_between_push_out_nothing_that_was_said_and_leave_nothing_behind(self):
        self.tough()
        w = self.make_world(memory=False)
        self.assertTrue(w.act("alice", "我點亮燈籠。", script(*LIT)).committed)
        self.play(w, "攻擊石蟹")
        w.fight_written = "none"
        for n in range(80):                                                    # (a save keeps 32 turns of a dialogue)
            self.play(w, "逃跑" if n == 79 else "攻擊" if n % 9 else "防守")
            kept = w.players["alice"].history
            self.assertLessEqual(sum(bool(m.get("round")) for m in kept), 1)
            if "fight" not in w.players["alice"].living:
                break
        self.assertGreater(n, 25)
        self.assertIn("我點亮燈籠。", [m["content"] for m in kept])
        self.assertEqual((sum(bool(m.get("round")) for m in kept), sum(bool(m.get("round")) for m in w.players["alice"].planner_history)), (0, 0))
        self.assertLess(len(kept), 12)
        self.assertEqual([e for e in w.layer.events if e["kind"] == "turn"][-1]["turn"], 2)        # (nor do they stand in the world's log, which is everybody's)

    def test_a_fight_nobody_can_end_ends(self):
        self.foes(self.one(hp=9_000_000, flee=0, moves=[{**CRAB["moves"][0], "hit": 0, "opens": False}, {**CRAB["moves"][1], "hit": 0}]))
        session = self.alone()
        session.fight_written, session.world.hero = "none", Hero(3, 200, 1, 1, 0, "一把短劍")
        session.act("攻擊石蟹")
        for n in range(combat.LAST_ROUND):
            result = session.act("攻擊" if n % 2 else "防守")
            self.assertTrue(result.committed)
        self.assertEqual((result.fight["end"], session.world.fight), (FLED, None))

    def test_two_who_beat_the_same_foe_at_once_have_both_beaten_it(self):
        """The flag it is fought for is the world's: whoever comes second has won as well, and is asked for nothing again."""
        (self.zone_dir("zone-a") / "quests" / "crab.md").write_text(QUEST.replace("crab_beaten: {}", 'crab_beaten: {scope: "world"}'), "utf-8")
        self.foes(self.one(hp=50))
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=False)
        for who in ("alice", "bob"):
            self.play(w, "攻擊石蟹", "防守", who=who)                               # (the next blow ends it)
        test, calls = self, []

        class Meanwhile(FakeText):
            def chat_json(self, *args, **more):
                calls.append(1)
                if len(calls) == 1:
                    while "fight" in w.players["bob"].living:
                        test.assertTrue(w.act("bob", "攻擊", None, aside="engine").committed)
                return super().chat_json(*args, **more)
        model = Meanwhile([])
        model.__dict__.update({**tells("你一劍砍穿了殼。").__dict__})
        result = w.act("alice", "攻擊", model, aside="model", again=lambda: True)
        self.assertEqual((result.committed, result.fight["end"], result.flags_set, len(calls)), (True, WON, (), 1), result.notes)
        self.assertEqual(w.flags_for("alice"), w.flags_for("bob"))
        self.assertIn("crab_beaten", w.flags_for("alice"))

    def test_who_is_moved_out_of_a_fight_leaves_no_round_of_it(self):
        self.tough()
        w = self.make_world(memory=False)
        self.assertTrue(w.act("alice", "我點亮燈籠。", script(*LIT)).committed)
        w.fight_written = "none"
        self.play(w, "攻擊石蟹", "攻擊")
        self.assertTrue(w.players["alice"].talk("zone-a").history[-1]["round"])
        w.enter("alice", "zone-b")
        state = w.players["alice"]
        self.assertEqual((state.living, [m["content"] for m in state.talk("zone-a").history if m["role"] == "user"]), ({}, ["我點亮燈籠。", "攻擊石蟹"]))
        self.assertFalse(any(m.get("round") for m in state.talk("zone-a").planner_history))

    def test_a_host_is_asked_right_before_a_writer_is(self):
        w, asked = self.make_world(memory=False), []
        for allowed in (False, True):
            model = tells("你拉開架勢。")
            result = w.act("alice", "攻擊石蟹" if not allowed else "防守", model, may_ask=lambda: asked.append(1) or allowed)
            self.assertEqual((result.committed, result.fight["told_by"], len(model.calls)), (True, "model" if allowed else "engine", int(allowed)))
        self.assertEqual(w.act("alice", "攻擊", tells(), may_ask=lambda: self.fail("no writer is wanted")).fight["told_by"], "engine")
        self.assertEqual(len(asked), 2)

    def test_the_flag_of_a_won_fight_is_asked_of_nobody(self):
        """A host may have every flag a planner proposes asked of once more (`check_flags`): this one no model proposed, and the engine knows."""
        w = self.make_world(memory=False)
        w.fight_written = "none"
        for line in ("攻擊石蟹", "防守", "重擊", "攻擊", "攻擊", "攻擊", "攻擊"):
            result = w.act("alice", line, None, check_flags=True)
            if result.fight["end"] is not None:
                break
        self.assertEqual((result.fight["end"], result.flags_set, result.unconfirmed), (WON, ("crab_beaten",), False))

    def test_a_fight_says_nothing_of_the_flag_of_the_turn_before(self):
        session = self.alone("你拉開架勢。")
        session._doubted, session._stead = ("lantern_lit", "plan_unchecked"), "還沒有做到"      # (as a turn left it whose flag was not established)
        result = session.act("攻擊石蟹")
        self.assertEqual((result.fight["told_by"], result.unconfirmed, result.flag_doubt), ("model", False, None))
        session._doubted, session.fight_written = ("lantern_lit", "plan_unchecked"), "none"
        while session.world.fight is not None:
            session.act("逃跑")
        self.assertIsNone(session._doubted)

    def test_two_moves_ask_again_and_offer_the_same_choices(self):
        w = self.make_world(memory=False)
        self.play(w, "攻擊石蟹")
        result = w.act("alice", "先砍一刀，然後逃跑", None)
        self.assertEqual(result.reason, "fight_move")
        self.assertEqual(result.choices, tuple(w.fight_of(w.players["alice"])["moves"]))
        self.assertEqual(self.play(w, "攻擊")[0].fight["round"], 1)

    def test_a_foe_that_lies_there_is_not_told_to_stand(self):
        crab = World(self.zones["zone-a"]).foes["crab"]
        kept = combat.Round(GUARD, crab.moves[0], 0, 0, 0, True, None, 150, (10,), 4, None)
        broken = {line.format(foe=crab.name, it=crab.it) for line in LINES["broken"]}
        self.assertEqual({Teller(crab, seed, 4, ()).tell(kept, apart=False, foe_share=10, own_share=40) for seed in range(60)} - broken, set())

    def test_the_blow_that_ends_it_is_told_as_the_last(self):
        crab = World(self.zones["zone-a"]).foes["crab"]
        for did in (STRIKE, HEAVY):
            for coming in (crab.moves[0], None):
                text = Teller(crab, 5, 4, ()).tell(combat.Round(did, coming, 40, 1, 0, False, WON, 150, (0,), 4, None), apart=False, foe_share=0, own_share=75)
                self.assertIn(text, [line.format(foe=crab.name, it=crab.it) for line in LINES["finish"]])

    def test_a_blow_that_takes_much_is_told_as_one(self):
        crab = World(self.zones["zone-a"]).foes["crab"]
        done = combat.Round(STRIKE, crab.moves[0], 40, 0, 50, False, None, 150, (60,), 2, None)
        for cost, kind in ((19, "lands"), (20, "lands_hard")):
            text = Teller(crab, 5, 2, ()).tell(done, apart=False, foe_share=70, own_share=75, cost=cost)
            self.assertTrue(any(text.endswith(line.format(foe=crab.name, it=crab.it)) for line in LINES[kind]), text)

    def test_the_next_fight_begins_without_the_sentences_of_the_last(self):
        self.tough()
        w = self.make_world(memory=False)
        w.fight_written, texts, begun = "none", [], []
        for _ in range(3):
            self.play(w, "攻擊石蟹")
            begun.append(w.players["alice"].living["fight"]["told"]["used"])
            texts.append([some for _ in range(4) if "fight" in w.players["alice"].living for some in self.play(w, "攻擊")[0].text.partition("\n\n〔")[0].split("。") if some])
            while "fight" in w.players["alice"].living:
                self.play(w, "逃跑")
        self.assertEqual(begun[0], [])
        self.assertTrue(4 <= len(begun[1]) < len(begun[2]))
        self.assertEqual(set(texts[0]) & set(texts[1]) | set(texts[1]) & set(texts[2]), set())
        self.play(w, "攻擊石蟹", who="alice")
        self.assertEqual(w.players["bob"].living, {})
        self.assertNotIn(LINES["strike"][0], json.dumps(self.ledger("players/alice.json")["living"], ensure_ascii=False))       # (a save holds marks of them)
        w.remove_player("alice")
        self.assertEqual(w._told_lately, {})

    def test_a_fight_that_outlasts_every_sentence_takes_the_oldest_again(self):
        self.foes(self.one(hp=9_000_000, lines={"guard_idle": ["你等著。"]}))
        session = self.alone()
        session.fight_written, session.world.hero = "none", Hero(3, 9_000_000, 40, 70, 0, "一把短劍")
        session.act("攻擊石蟹")
        for n in range(240):
            self.assertTrue(session.act("防守" if n % 3 else "攻擊").committed)
        combat.check_fight(session.world.fight)

    def test_the_writer_is_told_what_came_between(self):
        self.tough()
        w = self.make_world(memory=False)
        self.assertTrue(w.act("alice", "我點亮燈籠。", script(*LIT)).committed)
        self.play(w, "攻擊石蟹", "防守")
        engine = []
        while True:
            fight = w.players["alice"].living["fight"]
            model = tells("你的手沉了，石蟹也慢了。")
            result = w.act("alice", "攻擊", model)
            if model.calls:
                break
            engine.append(result.text.partition("\n\n〔")[0])
        self.assertGreater(len(engine), 5)
        asked = contents(model.calls[0]["messages"])
        board = json.loads(asked.partition(SEC_FIGHT + "\n")[2].partition("\n（這是")[0])
        self.assertEqual(board["上一回合寫過的"], engine[-1])
        self.assertNotIn(engine[-1], json.dumps(w.players["alice"].living, ensure_ascii=False))       # (read of the dialogue, and kept nowhere else)
        self.assertNotIn(engine[-2], asked)
        self.assertTrue(board["這一場到現在"].startswith("玩家打中好幾下" if len(engine) > 10 else "玩家打中"), board)
        self.assertIn("看準大招躲開一次", board["這一場到現在"])
        self.assertNotIn(engine[0], asked)                                  # the rounds between are in no history of a request ...
        self.assertIn("燈籠亮起", asked)                                     # ... and push nothing out of it
        self.assertNotRegex(asked.partition(SEC_FIGHT)[2].partition("【玩家")[0], r"\d{2,3}／")
        kept = w.players["alice"].history
        self.assertEqual(sum(bool(m.get("round")) for m in kept), 0)          # (the turn after it took its place)
        w.close()
        SharedWorld.open(self.zones, self.save_dir, memory=False).close()

    def test_the_requests_tell_the_round_in_words_and_hold_no_number_of_it(self):
        w = self.make_world(memory=False)
        self.play(w, "攻擊石蟹")
        model = tells("你往旁邊讓開一步。")
        w.act("alice", "防守", model)
        board = contents(model.calls[0]["messages"]).partition(SEC_FIGHT + "\n")[2].partition("\n（這是")[0]
        self.assertEqual(set(json.loads(board)), {"玩家拿著", "玩家這一下", "對手這一下", "對手", "玩家", "接下來"})
        self.assertNotRegex(board, r"\d")
        self.assertIn('"玩家拿著": "一把短劍"', board)
        self.assertEqual(model.calls[0]["schema"]["required"], ["narration", "present", "dialogue", "choices"])       # as the rules name them

    def test_what_a_writer_adds_to_its_telling_is_left_out(self):
        for text, by in (("你往前一步，石蟹壓低身子。你可以：再砍一刀／退後", "model"), ("你側過身。以上是本回合的正文。", "engine"), ("你側過身，" + "很慢" * 300, "engine")):
            session = self.alone(text)
            result = session.act("攻擊石蟹")
            self.assertEqual(result.fight["told_by"], by)
            self.assertNotIn("再砍一刀", result.text)
        self.assertNotIn("正文", result.text)

    def test_what_is_seen_of_a_move_is_said_another_way_the_next_time(self):
        self.foes(self.one(hp=5000, moves=[{"id": "ram", "tell": ["石蟹壓低身子。", "石蟹的殼貼到地上。"], "hit": 1}]))
        session = self.alone("你拉開架勢。")
        session.fight_written = "none"
        seen = [session.act(line).text.rpartition("接下來：")[2].partition("\n")[0] for line in ("攻擊石蟹", "攻擊", "攻擊", "攻擊")]
        self.assertEqual(seen, ["石蟹壓低身子。", "石蟹的殼貼到地上。"] * 2)
        self.assertEqual(fighting.view(session.world)["coming"], seen[-1])

    def test_a_line_that_is_no_move_plays_no_round_and_asks_no_model(self):
        w = self.make_world(memory=False)
        self.play(w, "攻擊石蟹")
        before, model = (self.save_dir / "players/alice.json").read_bytes(), tells()
        result = w.act("alice", "我跟石蟹講道理。", model)
        self.assertEqual((result.status, result.reason, len(model.calls)), ("discarded", "fight_move", 0))
        self.assertIn(fighting.ASK_MOVE, result.notes[0])
        self.assertEqual((self.save_dir / "players/alice.json").read_bytes(), before)

    def test_a_round_that_was_taken_back_comes_out_the_same(self):
        w = self.make_world(memory=False)
        self.play(w, "攻擊石蟹")
        for line in ("攻擊", "重擊", "防守", "逃跑", "攻擊"):
            if w.players["alice"].living == {}:
                break
            kept, seen = copy.deepcopy(w.players["alice"].living), []
            result = w.act("alice", line, tells("你動了。"), commit_check=lambda mark, written: seen.append(written.text) or "no")
            self.assertFalse(result.committed)
            self.assertEqual(w.players["alice"].living, kept)
            done = self.play(w, line)[0]
            self.assertEqual(done.text.partition("〔")[2], seen[0].partition("〔")[2])

    def test_a_fight_goes_on_from_the_save_as_it_would_have(self):
        w = self.make_world(memory=False)
        self.play(w, "攻擊石蟹", "攻擊")
        w.close()
        kept = {path: path.read_bytes() for path in self.save_dir.rglob("*.json")}
        said = []
        for _ in range(2):
            again = SharedWorld.open(self.zones, self.save_dir, memory=False)
            said.append(self.play(again, "重擊")[0].text)
            again.close()
            for path, data in kept.items():
                path.write_bytes(data)
        self.assertEqual(said[0], said[1])

    def test_a_player_who_goes_elsewhere_is_in_no_fight(self):
        w = self.make_world(memory=False)
        self.play(w, "攻擊石蟹")
        w.enter("alice", "zone-b")
        w.enter("alice", "zone-a")
        self.assertEqual(w.players["alice"].living, {})

    def test_a_game_of_one_keeps_it_in_its_save(self):
        root = SaveRoot.open(self.base / "one", create=True)
        self.addCleanup(root.close)
        session = self.alone("你拉開架勢。", "你往前一步。")
        game = SaveGame(root)
        game.start(session)
        for line in ("攻擊石蟹", "攻擊"):
            self.assertTrue(session.act(line).committed)
            game.write(session, self.lock)
        fight = copy.deepcopy(session.world.fight)
        other = Session(World(self.zones["zone-a"]), tells("你又往前一步。"))
        game.resume(other, self.lock)
        self.assertEqual(other.world.fight, fight)
        self.assertTrue(other.act("攻擊").committed)

    def test_the_preview_of_a_turn_of_a_fight_is_the_request_it_sends(self):
        session = self.alone("你拉開架勢。", "你往前一步。")
        for line in ("攻擊石蟹", "防守"):
            before = session.world.snapshot()
            shown = session.preview(line)
            self.assertEqual((shown["planner"], session.world.snapshot()), (None, before))
            session.act(line)
            sent = session.llm.calls[-1]
            self.assertEqual((shown["writer"]["messages"], shown["writer"]["schema"]), (sent["messages"], sent["schema"]))
        self.assertIsNotNone(session.preview("我看看四周")["planner"])
        self.assertIsNone(session.world.told_round)

    def test_what_is_still_to_be_seen_waits_for_a_turn_a_model_wrote(self):
        quest = self.zone_dir("zone-a") / "quests" / "crab.md"
        quest.write_text(QUEST.replace("---\n\n石階", "afterwards: {steps_clear: \"石階上只剩水痕。\"}\n---\n\n石階"), "utf-8")
        self.reload()
        session = self.alone("石蟹斷氣了。", "你讓開一步。")
        session.world.finished = {"zone": "zone-a", "flag": "steps_clear", "line": line_mark("石階上只剩水痕。")}
        kept = dict(session.world.finished)
        self.assertEqual(session.act("攻擊石蟹").fight["told_by"], "engine")
        self.assertEqual(session.world.finished, kept)
        session.act("防守")
        self.assertIsNone(session.world.finished)

    def test_nobody_waits_in_a_fight_at_the_command_line(self):
        session = self.alone("你拉開架勢。")
        session.act("攻擊石蟹")
        minute = session.world.minute
        self.assertIn("戰鬥中不能等", handle_command(session, "/wait 60"))
        self.assertEqual(session.world.minute, minute)

    def test_what_it_is_shown_as_holds_neither_ids_nor_the_seed(self):
        session = self.alone("你拉開架勢。")
        self.assertIsNone(fighting.view(session.world))
        session.act("攻擊石蟹")
        self.assertEqual(fighting.view(session.world), {
            "foe": "大石蟹", "level": 2, "round": 1, "hp": 200, "hp_max": 200, "foes": [100], "foe_hp_max": 100, "coming": "石蟹壓低身子，對準你。",
            "moves": ["攻擊", "防守", "重擊", "逃跑"]})


class ElsewhereTests(FightCase):
    def test_a_foe_this_zone_has_not_is_its_storys_whatever_another_zone_has(self):
        """A wolf an author tells of, in a zone without a file of foes or whose file has other foes: it is played as it was before there were fights."""
        w = self.make_world(memory=False)
        for line, text in (("我攻擊石蟹！", "石蟹往左邊讓開，鑽回石縫裡，只剩一串水泡。"), ("一刀秒了那隻螃蟹", "你追過兩個攤子，刀尖敲在木箱上，攤販罵了一聲。")):
            model = script(PLAIN[0], scene(text))
            self.assertIsNone(w.fight_turn(w.players["bob"], line))
            result = w.act("bob", line, model)
            self.assertEqual((result.committed, result.fight, len(model.calls)), (True, None, 2), result.notes)
        (self.zone_dir("zone-b") / "foes.json").write_text(json.dumps({**CRABS, "foes": [{**{key: value for key, value in CRAB.items() if key not in ("wins", "at")}, "id": "gull", "name": "白鷗", "aliases": []}]}, ensure_ascii=False), "utf-8")
        self.reload()
        w = self.make_world(memory=False, save=False)
        self.assertEqual([w.fight_turn(w.players["bob"], line) for line in ("我攻擊石蟹", "我攻擊白鷗")], [None, "model"])

    def test_who_was_taken_out_of_a_fight_finds_the_story_there_and_the_foe_here(self):
        """Moved in the middle of a fight, to a zone that has no such foe, and back: nothing of the fight goes along, and the next is a new one."""
        w = self.make_world(memory=False)
        w.fight_written = "none"
        w.act("alice", "攻擊石蟹", None, aside="engine")
        w.act("alice", "攻擊", None, aside="engine")
        w.enter("alice", "zone-b")
        for line in ("攻擊", "攻擊石蟹", "逃跑"):
            self.assertIsNone(w.fight_turn(w.players["alice"], line), line)
        self.assertIsNone(w.act("alice", "攻擊石蟹", script(PLAIN[0], scene("街上只有攤販，你收回手。"))).fight)
        w.enter("alice", "zone-a")
        again = w.act("alice", "攻擊石蟹", None, aside="engine")
        self.assertEqual((again.fight["round"], again.fight["now"]["hp"], again.fight["now"]["foes"]), (0, 200, [100]))

    def test_one_at_another_hour_is_not_here_either_and_of_one_still_to_come_nothing_is_said(self):
        self.foes(self.one(phases=["night"]))
        model = script(*PLAIN)
        session = Session(World(self.zones["zone-a"]), model)
        result = session.act("攻擊石蟹")
        self.assertEqual((result.committed, result.fight, len(model.calls)), (True, None, 2), result.notes)
        self.foes(self.one(requires_flags=["lantern_lit"]))
        for zone, who in (("zone-a", "alice"), ("zone-b", "bob")):
            w = self.make_world(memory=False, save=False)
            model = script(*PLAIN)
            self.assertIsNone(w.fight_turn(w.players[who], "攻擊石蟹"), zone)
            result = w.act(who, "攻擊石蟹", model)
            self.assertEqual((result.committed, result.fight, len(model.calls)), (True, None, 2), zone)

    def test_only_visible_names_prompt_for_an_unclear_order(self):
        wolf = {**CRAB, "id": "wolf", "name": "野狼", "aliases": [], "wins": None}
        self.foes({**CRABS, "foes": [wolf, {**CRAB, "requires_flags": ["lantern_lit"]}]})
        w = self.make_world(memory=False)
        for name in ("大石蟹", "螃蟹", "飛魚", "野狼"):
            with self.subTest(name=name):
                line = "我停下來。\n不要攻擊" + name
                self.assertEqual(w.fight_turn(w.players["alice"], line), "fight_move" if name == "野狼" else None)
        world = World(self.zones["zone-a"])
        self.assertFalse(fighting.unclear(world, "不要攻擊螃蟹"))
        world.flags.add("lantern_lit")
        self.assertTrue(fighting.unclear(world, "不要攻擊螃蟹"))

    def test_a_pack_without_foes_is_asked_as_ever(self):
        (self.zone_dir("zone-a") / "foes.json").unlink()
        self.reload()
        w = self.make_world(memory=False)
        self.assertIsNone(w.fight_turn(w.players["bob"], "攻擊石蟹"))
        self.assertIsNone(w.act("bob", "攻擊石蟹", script(*PLAIN)).fight)


class AsideTests(FightCase):
    """A turn of a fight goes past whoever waits for a model in its zone."""

    def test_what_a_line_is_said_to_be_is_what_it_is(self):
        self.foes(self.one(hp=1000))
        w, n = self.make_world(memory=False), 0
        for line in ("我看看四周", "攻擊石蟹", "跟牠講道理", "防守", "攻擊", "重擊", "攻擊", "逃跑"):
            said = w.fight_turn(w.players["alice"], line)
            if said in (None, "fight_move"):
                self.assertEqual(said, "fight_move" if w.players["alice"].living else None)
                continue
            model = tells(f"{'風繩石木沙雲燈浪'[n % 8] * 7}。")
            result, n = w.act("alice", line, model, aside=said), n + 1
            self.assertTrue(result.committed)
            self.assertEqual(len(model.calls), said == "model", line)
        self.assertGreater(n, 5)

    def test_it_is_played_while_the_zone_is_full_and_takes_no_day_back(self):
        w = self.make_world([("alice", "阿石", "zone-a"), ("bob", "小滿", "zone-a")], memory=True)
        self.assertTrue(w.act("alice", "攻擊石蟹", tells("你拉開架勢。")).committed)
        started, release = threading.Event(), threading.Event()
        box = []
        talker = threading.Thread(target=lambda: box.append(w.act("bob", "我看看四周。", GateText(PLAIN, started=started, release=release))), daemon=True)
        w.advance_clock(24 * 60)                                            # (the next turn there handles the end of a day, and has the zone to itself)
        day = w.layer.consolidated_days["zone-a"]
        talker.start()
        self.assertTrue(started.wait(10))
        for _ in range(2):
            self.assertTrue(w.act("alice", "攻擊", tells(), aside="engine").committed)
        self.assertEqual(w.layer.consolidated_days["zone-a"], day)
        release.set()
        talker.join(20)
        self.assertTrue(box[0].committed)
        handled = w.layer.consolidated_days["zone-a"]
        self.assertGreater(handled, day)
        self.assertTrue(w.act("alice", "攻擊", tells(), aside="engine").committed)
        self.assertEqual(w.layer.consolidated_days["zone-a"], handled)

    def test_nothing_else_is_played_that_way(self):
        w, model = self.make_world(memory=False), script(*PLAIN)
        result = w.act("alice", "我看看四周。", model, aside="engine")
        self.assertEqual((result.status, len(model.calls)), ("discarded", 0))


class SaidTests(unittest.TestCase):
    def test_what_a_text_may_not_say_of_a_round(self):
        on = combat.play(combat.begin(foe(), HERO, "z", 3), foe(), HERO, STRIKE)
        won = combat.play({**combat.begin(foe(), HERO, "z", 3), "foes": [1]}, foe(), HERO, STRIKE)
        for text in ("石蟹斷氣了。", "牠化成碎片散開。", "你一刀秒殺了牠。", "牠轟然倒地。", "你倒下了。", "你眼前一黑，你昏了過去。", "你成功逃脫了。", "你造成 40 點傷害。",
                     "牠的血量剩 12。", "石蟹逃走了。"):
            self.assertIsNotNone(fighting.contradiction(text, on), text)
        for text in ("你砍中牠的殼，牠沒有倒下。", "牠搖搖晃晃，差點倒下了，又站穩。", "你以為牠死了，牠卻抬起螯。", "牠壓低身子，對準你。", "三步外，牠又舉起螯。"):
            self.assertIsNone(fighting.contradiction(text, on), text)
        kept = combat.play(combat.begin(foe(), HERO, "z", 3), foe(), HERO, GUARD)
        self.assertTrue(kept.kept_off)
        for text in ("你把劍橫在胸前，硬接那一撞，震得虎口發麻。", "大螯撞中你的肩。", "你挨了一下。"):
            self.assertEqual((fighting.contradiction(text, kept) is None, fighting.contradiction(text, on)), (False, None), text)
        for text in ("你往旁邊一讓，大螯擦過袖口，沒有撞中你。", "牠撞了個空，鬃毛掃到你的手臂。"):
            self.assertIsNone(fighting.contradiction(text, kept), text)
        crab, ram = foe(), "石蟹壓低身子，對準你。"
        for text in ("你的一擊讓石蟹當場沒了性命。", "你拔劍出手，石蟹從此與世長辭，石階上安靜下來。", "石蟹壓低身子衝來，你一劍下去，牠再也沒有動靜，只剩潮水一遍一遍拍著石階，拍著牠翻過來的殼。"):
            self.assertIsNotNone(fighting.contradiction(text, None, ram, crab), text)         # (it is alive: whatever the words, a text has to come to what it does now)
        self.assertIsNone(fighting.contradiction("你拔出短劍，踩穩石階。石蟹的身子又壓低身子一點，兩隻眼睛對準了你。", None, ram, crab))
        waits = "潮水退到石階下面，水聲被風打散。石蟹抬起眼柄，慢慢壓低身子，螯尖碰著石頭。你握著短劍走上前，腳下的石階有點滑，誰都還沒有動，風從海上來。"
        for done in (None, on):                                                          # (told early on, and nothing after it that takes it back)
            self.assertIsNone(fighting.contradiction(waits, done, ram, crab))
            self.assertIsNotNone(fighting.contradiction("石蟹壓低身子，等著。" + waits.replace("慢慢壓低身子", "看著你"), done, ram, crab))
        self.assertIsNone(fighting.contradiction("你往旁邊一讓，石蟹撲空，歪在石階邊。", kept, None, crab))
        self.assertIsNotNone(fighting.contradiction("你往旁邊一讓，石蟹安安靜靜，沒有聲音。", kept, None, crab))
        self.assertIsNone(fighting.contradiction("牠翻過去，不再動彈。", won, None, crab))
        self.assertIsNone(fighting.contradiction("牠翻過去，不再動彈。", won))
        self.assertIsNotNone(fighting.contradiction("你一劍砍中牠的殼。", None))
        self.assertIsNone(fighting.contradiction("你拔出劍，牠壓低身子。", None))


class FileTests(FightCase):
    def test_one_stroke_warning_counts_defense_and_the_lowest_roll(self):
        for defense, hit, lethal in ((594, 100, False), (0, 100, False), (594, 445, True)):
            with self.subTest(defense=defense, hit=hit):
                data = self.one(level=1, moves=[{**CRAB["moves"][1], "hit": hit}])
                data["hero"] = {**data["hero"], "hp": 100, "defense": defense}
                self.foes(data, load=False)
                report = validate_zone(self.pack, "zones/zone-a")
                self.assertTrue(report.ok, report.errors)
                self.assertEqual("at one stroke" in "\n".join(report.warnings), lethal)

    def test_a_zone_without_the_file_is_as_it_was(self):
        (self.zone_dir("zone-a") / "foes.json").unlink()
        self.reload()
        without = Session(World(self.zones["zone-a"]), None).preview("我攻擊石蟹。")
        self.foes({"schema": "somebody/else", "foes": 3})
        self.assertEqual(Session(World(self.zones["zone-a"]), None).preview("我攻擊石蟹。"), without)
        self.assertNotIn("zones/zone-a/foes.json", self.lock["files"])
        self.assertIn("foes.json: it does not say", "\n".join(validate_zone(self.pack, "zones/zone-a").warnings))
        self.foes(CRABS)
        self.assertIn("zones/zone-a/foes.json", self.lock["files"])
        self.assertEqual(run_audit_report(self.pack, strict=True).code, 0)

    def test_numbers_that_are_hardly_meant_are_a_warning(self):
        self.assertEqual([w for w in validate_zone(self.pack, "zones/zone-a").warnings if "foes.json" in w], [])
        ram, pinch = CRAB["moves"]
        for more, said in (({"hp": 1_000_000}, "about 25000 ordinary blows"), ({"defense": 1_000_000}, "ordinary blows"), ({"moves": [{**ram, "hit": 0}, {**pinch, "hit": 0}]}, "nobody can lose"),
                           ({"moves": [ram]}, "there is nothing to read"), ({"moves": [pinch]}, "there is nothing to read"), ({"moves": [{**pinch, "hit": 900}, {**ram, "hit": 900}]}, "at one stroke")):
            with self.subTest(said):
                self.foes(self.one(**more), load=False)
                found = validate_zone(self.pack, "zones/zone-a")
                self.assertTrue(found.ok)
                self.assertIn(said, "\n".join(found.warnings))

    def test_what_is_not_as_it_must_be_is_said(self):
        for wrong, said in (
                ({"hp": 0}, "hp must be a whole number"), ({"hp": True}, "hp must be"), ({"level": 1.5}, "level must be"), ({"flee": 101}, "flee must be"),
                ({"count": 13}, "count must be"), ({"name": "蟹"}, "two characters or more"), ({"name": "【任務】"}, "name must be one line"), ({"wins": "nobody_said"}, "is not declared in this zone"),
                ({"moves": []}, "moves must be a list"), ({"moves": [{**CRAB["moves"][0], "hit": -1}]}, "hit must be"), ({"moves": [CRAB["moves"][0]] * 2}, "id must be a unique name"),
                ({"at": "海底"}, "is not a place of this zone's README"), ({"group": "geese"}, "group: 'geese' is not a group"), ({"phases": ["noon"]}, "phases must be"),
                ({"requires_flags": ["no_such"]}, "flag 'no_such' is not declared"), ({"requires_flags": ["crab_beaten"]}, "it could never be fought for it"),
                ({"aliases": [KEEPER]}, "nobody of the cast is fought"), ({"loot": 3}, "loot"), ({"it": "這一隻大螃蟹"}, "it must be one line"), ({"lines": {"strikes": ["x"]}}, "strikes"), ({"lines": {"strike": "x"}}, "strike must be a list"), ({"lines": {"strike": ["【x"]}}, "strike must be a list"),
                ({"moves": [{**CRAB["moves"][0], "tell": []}]}, "tell must be a line, or a list"), ({"won": None}, "won must be one line"), ({"defense": -1}, "defense must be")):
            with self.subTest(wrong):
                self.foes(self.one(**wrong), load=False)
                self.assertIn(said, self.errors())
        for data, said in (("{", "is not JSON"), ("the-seed/foes/ [", "is not JSON"), ({**CRABS, "hero": None}, "hero: must be a mapping"), ({**CRABS, "foes": []}, "foes must be a list"),
                           ({**CRABS, "wakes": ""}, "wakes must be one line"), ({**CRABS, "hero": {**CRABS["hero"], "wields": ""}}, "wields must be one line"), ({**CRABS, "hero": {**CRABS["hero"], "heavy": 3}}, "heavy must not be less"),
                           ({**CRABS, "foes": [CRAB, {**CRAB, "id": "b"}]}, "is what another foe is called too"), ({**CRABS, "foes": [CRAB, {**CRAB, "name": "蝦子", "aliases": []}]}, "is used twice")):
            with self.subTest(said):
                self.foes(data if isinstance(data, dict) else '{"schema": "the-seed/foes/v1", ' + data, load=False)
                self.assertIn(said, self.errors())
        quest = self.zone_dir("zone-a") / "quests" / "crab.md"
        quest.write_text(QUEST.replace("crab_beaten: {}", 'crab_beaten: {npc_present: ["npc-harbor-keeper"]}'), "utf-8")
        self.foes(CRABS, load=False)
        self.assertIn("nobody is on the stage of a fight", self.errors())

    def test_a_save_that_holds_no_fight_is_refused_and_one_the_pack_has_no_more_is_over(self):
        w = self.make_world(memory=False)
        w.act("alice", "攻擊石蟹", tells("你拉開架勢。"))
        w.close()
        path = self.save_dir / "players" / "alice.json"
        good = json.loads(path.read_text("utf-8"))
        for wrong in ({"hp": 0}, {"foes": []}, {"foes": [0]}, {"foes": [-1]}, {"seed": -1}, {"round": 0}, {"open": 1}, {"next": ""}, {"more": 1}, {"seed": "7"}, {"told": {}}, {"told": {"beats": [], "log": [], "used": [1], "tells": []}}, {"told": {"beats": [], "log": ["x"] * 201, "used": [], "tells": []}}):
            with self.subTest(wrong):
                data = copy.deepcopy(good)
                data["living"]["fight"].update(wrong)
                path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
                with self.assertRaisesRegex(SaveError, "fight"):
                    SharedWorld.open(self.zones, self.save_dir, memory=False)
        path.write_text(json.dumps(good, ensure_ascii=False), "utf-8")
        self.foes(self.one(hp=90))                                          # less life than the fight has
        again = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True)
        self.addCleanup(again.close)
        result = again.act("alice", "我看看四周。", script(*PLAIN))
        self.assertTrue(result.committed, result.notes)
        self.assertEqual(again.players["alice"].living, {})


if __name__ == "__main__":
    unittest.main()
