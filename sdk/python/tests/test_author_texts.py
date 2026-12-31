#!/usr/bin/env python3
"""Every text an author may write in a zone, with the name of somebody who is not there yet put into it: in no request, no announcement, no
command line, and named by the audit. The texts are not listed here: they are found in a pack that has every field of the format, and a field
that the pack does not have, or that nothing here ever comes to tell, fails the test by itself.

    python sdk/python/tests/test_author_texts.py
"""

from __future__ import annotations

import copy
import dataclasses
import json
import re
import sys
import unittest
from pathlib import Path
from unittest import mock

import yaml

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_known_npcs import KEEPER_ID, KnownCase, card  # noqa: E402
from test_shared_world import plan, scene, script  # noqa: E402

from theseed.cli.runtime import handle_command  # noqa: E402
from theseed.core import types  # noqa: E402
from theseed.pack import run_audit_report  # noqa: E402
from theseed.session import Session, fighting  # noqa: E402
from theseed.world import World, combat  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402

MONK = "白鷺僧"
ROUTINE = {
    "schema": "the-seed/routine/v1", "note": "給編輯的人", "day_starts_at": 6, # (each used once below: a name for a place is told, and audited, wherever it is used)
    "places": {"shoal": "港外的淺灘", "loft": "倉庫的閣樓", "net": "晾網的木架", "quay": "最外面的石墩", "stair": "長苔的石階", "nest": "石縫裡的窩", "shed": "船塢的棚子",
               "step": "最下面那一級"},
    "groups": [
        {"id": "geese", "name": "灰雁", "kind": "bird", "count": 3, "young": 1, "pace": 1.5,
         "plan": [{"phase": "morning", "at": "shoal", "doing": "rest", "say": "一排灰雁站在水邊。"}, {"phase": "evening", "say": "灰雁擠在一起。"}],
         "weather": [{"in": ["still"], "plan": [{"at": "loft", "say": "灰雁全躲在樑上。"}]}]},
        {"id": "keeper", "npc_id": KEEPER_ID, "plan": [{"at": "net", "say": "蹲著補網"}]}]}
EVENT = {
    "schema": "the-seed/world-event/v1", "event_id": "tide", "title": "水不動的那幾天", "rest_minutes": 7, "repeatable": False,
    "starts": {"from_day": 900, "phases": ["morning"], "requires_flags": ["harbor_bell_rung"]},
    "counts": {"kept": {"name": "攔下來的人", "goal": 3, "flags": ["relic_shown"]}},
    "stages": [
        {"id": "alarm", "minutes": 100, "signs": [{"at": "quay", "say": "水面平得像鏡子。"}], "announce": "請不要靠近石階。",
         "routine": {"otters": {"name": "水獺", "at": "stair", "say": "水獺伏在石階邊。",
                                "after_bell": {"bell": "tower", "leaves_after": 5, "away_for": 20, "at": "nest", "say": "石階邊只剩腳印。"}}},
         "npcs": {KEEPER_ID: {"at": "shed", "doing": "把船拖上岸", "knows": ["昨晚船底有東西撞了三下"]}}, "silences": ["boat"], "weather": "still",
         "done_when": {"flags": ["harbor_bell_rung"], "counts": ["kept"]}, "next": "after", "done_next": "after"},
        {"id": "after", "minutes": 60, "closing": True, "signs": [{"say": "水又開始拍石階了。"}], "announce": "石階可以走了。"}],
    "traces": [{"at": "step", "say": "石階上多了一道水痕。"}]}
ENVIRONMENT = {
    "chimes": {"every_min": 60, "phases": ["morning", "afternoon", "evening", "night"], "bells": [
        {"id": "tower", "name": "塔鐘", "place": "石燈港", "say": "塔鐘響了一段曲子"}, {"id": "boat", "name": "船鐘", "place": "舊燈塔工具間", "say": "船鐘敲了兩下"}]},
    "special_weather": [{"id": "still", "note": "一點風也沒有"}], "weather_days": [{"day": 700, "every_days": 9, "weather": "still"}]}
FOES = {
    "schema": "the-seed/foes/v1", "note": "數字是試的", "hero": {"level": 2, "hp": 40, "attack": 30, "heavy": 50, "defense": 5, "wields": "一根木槳"}, "wakes": "你在港邊的長椅上醒來。",
    "foes": [
        {"id": "crab", "name": "石蟹", "aliases": ["大螃蟹"], "it": "他", "lines": {"strike": ["木槳敲在殼上。"]}, "level": 1, "hp": 70, "count": 2, "defense": 3, "flee": 40, "at": "石燈港", "look": "石蟹舉著一隻大螯。", "wins": "crab_beaten",
         "won": "石蟹翻過去，不動了。", "phases": ["morning"], "requires_flags": ["harbor_bell_rung"], "until_flags": ["lantern_lit"],
         "moves": [{"id": "pinch", "tell": ["石蟹張開大螯。", "石蟹的大螯喀喀響。"], "hit": 1, "by": 2, "opens": True, "often": 2, "broken": ["大螯夾到了石頭。"]},
                   {"id": "poke", "tell": "石蟹伸出一隻腳。", "hit": 1, "lands": ["尖腳劃過你的手背。"], "blocked": ["尖腳刮在木槳上。"]}]},
        {"id": "goose", "name": "領頭的雁", "aliases": ["大雁"], "level": 1, "hp": 60, "group": "geese", "won": "領頭的雁飛走了。",
         "moves": [{"id": "peck", "tell": "領頭的雁壓低脖子。", "hit": 900, "opens": True}]}]}
QUEST = """---
quest_id: "watch"
title: "守住石階"
type: "side_story"
zone_id: "zone-a"
prerequisites: ["石階上站著人"]
during: ["tide/alarm"]
until_flags: ["steps_left"]
flag_rules:
  steps_kept: {trigger: "玩家攔住要下水的人"}
  steps_left: {trigger: "玩家把石階讓開"}
  crab_beaten: {}
afterwards: {steps_kept: "那個人在石階上坐下來，把鞋裡的水倒掉。"}
---

攔住人就好。
"""
ITEMS = {"schema": "the-seed/items/v1", "items": {"net": {"name": "漁網", "unit": "張", "about": "有一角是新的", "aliases": ["網子"], "most": 3, "weapon": 1, "hands": 2, "armor": 1, "part": "arm", "heals": 1, "wait": 1}}}
TRADES = {"schema": "the-seed/trades/v1", "trades": [
    {"id": "sell_net", "name": "賣漁網", "npc": KEEPER_ID, "trigger": "玩家把漁網賣掉", "gives": {"net": 1}, "gets": {"money": 5}, "daily": 3, "rests": True},
    {"id": "take_net", "name": "拿走晾著的網", "trigger": "玩家把晾著的網收走", "gets": {"net": 1}, "once": True, "stock": {"count": 2, "every_min": 600},
     "requires_flags": ["steps_kept"], "until_flags": ["lantern_lit"], "phases": ["morning"]},
    {"id": "thanks", "name": "看燈的謝禮", "flag": "lantern_lit", "gets": {"money": 9}},
    {"id": "goose_net", "name": "雁腳上纏的網", "foe": "goose", "gets": {"net": [1, 2], "money": {"count": 1, "one_in": 3, "once": True}}, "daily": 1},
    {"id": "crab_net", "name": "石蟹拖著的網", "foe": "crab", "gets": {"money": 1, "net": {"count": [0, 1], "first": True}}, "daily": 1}]}
#: of the pack itself, for its zones
PACK_TRADES = {"schema": "the-seed/trades/v1", "trades": [
    {"id": "dry_net", "name": "晾乾一張網", "trigger": "玩家把自己的網攤開晾著", "gives": {"net": 1}, "gets": {"net": 1}, "daily": 2, "zones": ["zone-a"]}]}
PERIOD = [{"id": "later", "when_flags": ["lantern_lit"], "role": "收了船的老人", "persona": {
    "speech_style": "話多了，常笑", "knowledge_scope": {"knows": ["船已經賣了"], "does_not_know": ["買主是誰"]}, "values": ["睡得飽"],
    "daily_routine": {"morning": "在石堤上釣魚"}, "boundaries": ["不再出船"]}}]

#: the types of the parts of a zone whose every field the pack has to have (`test_the_pack_has_every_field`): all of `theseed.core.types`, but
#: for these, which hold no text of an author's or are what a zone is loaded into
NO_PART = {"Zone", "Phase", "Persona", "ValidationResult"}
#: what was told whatever flags hold before anything here was judged by the moment, and is told so still: a request of a pack that has nothing
#: of `living-world.md` stays as it was, to the byte. The audit names a place, and a title (of a quest), that speaks of somebody; the rest of a
#: card, a quest or an environment is an author's to keep free of it (RFC-0002 §2.3)
AS_BEFORE = re.compile("^(README.md|world-pack.yaml|environment.yaml: (?!chimes|special_weather)|npcs/[^:]*: (?!periods)|personas/[^:]*: (?!body of later)|quests/[^:]*: (?!afterwards|title))")
#: what no player and no model is ever told: for whoever edits the pack, or for a client that draws it (`values`, a card's, since ever)
UNTOLD = {"items.yaml: items.net.aliases.0", "trades.yaml: trades.3.name", "trades.yaml: trades.4.name", "routine.json: note", "routine.json: groups.0.kind", "routine.json: groups.0.plan.0.doing", "npcs/npc-porter.md: periods.0.persona.values.0",
          "foes.json: note", "foes.json: foes.0.aliases.0", "foes.json: foes.1.aliases.0",     # (by which a player may call one)
          "foes.json: hero.wields"}                                      # (the pack has a weapon: what is held is of the bag, `in_hand`)
#: what is hidden and of which the audit says nothing: the title of an event is read by its host alone (`/event`), and a quest is kept back whole
#: while its title names somebody who is not there
UNWARNED = {"events/tide.yaml: title", "quests/watch.md: title", "quests/quest-lighthouse.md: title"}


def leaves(value, path=()):
    """Every string in a document that is a value, each with the way to it."""
    if isinstance(value, str):
        yield path
    elif isinstance(value, dict):
        for key, some in value.items():
            yield from leaves(some, (*path, key))
    elif isinstance(value, list):
        for i, some in enumerate(value):
            yield from leaves(some, (*path, i))


def with_name(value, path):
    """A document with the name put at the end of the string at `path`."""
    if not path:
        return value + MONK
    out = copy.copy(value)
    out[path[0]] = with_name(value[path[0]], path[1:])
    return out


class Files:
    """The files of a zone as documents that can be written again: YAML and JSON whole, a Markdown file as its frontmatter (or the block of a
    card) and the lines of its text."""

    def __init__(self, zone: Path, pack: Path):
        self.docs = {}
        for path in [*sorted(p for p in zone.rglob("*") if p.is_file()), pack / "world-pack.yaml", pack / "items.yaml", pack / "trades.yaml"]:
            text, name = path.read_text("utf-8"), path.relative_to(zone if path.is_relative_to(zone) else pack).as_posix()
            name = f"the pack's {name}" if path == pack / "trades.yaml" else name
            if path.suffix == ".md":
                fence = re.search(r"```yaml\n(.*?)```", text, re.S) if name.startswith("npcs/") else re.match(r"---\n(.*?)\n---\n", text, re.S)
                doc = {"head": yaml.safe_load(fence[1]), "before": text[:fence.start()], "body": text[fence.end():].split("\n")}
            else:
                doc = yaml.safe_load(text)
            self.docs[name] = (path, doc)

    @staticmethod
    def write(path: Path, doc) -> None:
        if path.suffix == ".md":
            head = json.dumps(doc["head"], ensure_ascii=False)
            fence = ("```yaml\n", "\n```") if path.parent.name == "npcs" else ("---\n", "\n---\n")
            path.write_text(doc["before"] + fence[0] + head + fence[1] + "\n".join(doc["body"]), "utf-8")
        else:
            path.write_text(json.dumps(doc, ensure_ascii=False), "utf-8")


class AuthorTextTests(KnownCase):
    def setUp(self):
        super().setUp()
        zone = self.zone_dir("zone-a")
        (zone / "routine.json").write_text(json.dumps(ROUTINE, ensure_ascii=False), "utf-8")
        (zone / "foes.json").write_text(json.dumps(FOES, ensure_ascii=False), "utf-8")
        (zone / "trades.yaml").write_text(json.dumps(TRADES, ensure_ascii=False), "utf-8")
        (self.pack / "items.yaml").write_text(json.dumps(ITEMS, ensure_ascii=False), "utf-8")
        (self.pack / "trades.yaml").write_text(json.dumps(PACK_TRADES, ensure_ascii=False), "utf-8")
        with (self.pack / "world-pack.yaml").open("a", encoding="utf-8") as manifest:
            manifest.write("\nnewcomer: {carries: {money: 3, net: 1}}\n")
        (zone / "events").mkdir()
        (zone / "events" / "tide.yaml").write_text(json.dumps(EVENT, ensure_ascii=False), "utf-8")
        env = zone / "environment.yaml"
        env.write_text(json.dumps({**yaml.safe_load(env.read_text("utf-8")), **ENVIRONMENT}, ensure_ascii=False), "utf-8")
        (zone / "quests" / "watch.md").write_text(QUEST, "utf-8")
        porter = card(zone, "npc-porter", "挑夫")
        porter.write_text(porter.read_text("utf-8").replace("is_ai_npc: true\n", "is_ai_npc: true\nperiods: " + json.dumps(PERIOD, ensure_ascii=False) + "\n"), "utf-8")
        persona = (zone / "personas" / f"{KEEPER_ID}.md").read_text("utf-8").replace(KEEPER_ID, "npc-porter").replace("老船家", "挑夫")
        (zone / "personas" / "porter.md").write_text(persona, "utf-8")
        (zone / "personas" / "later.md").write_text(persona.replace('persona_id: "persona', 'period: "later"\npersona_id: "later').replace(
            "挑夫記得每一位", "他不挑擔子了，仍記得每一位"), "utf-8")
        self.monk(waits=True)
        self.files = Files(zone, self.pack)

    def monk(self, *, waits: bool) -> None:
        card(self.zone_dir("zone-b"), "npc-monk", MONK, requires=["zone-a/keepsake_received"] if waits else None)

    def test_the_pack_has_every_field(self):
        """A field of a part of a zone that this pack does not use is a text nobody looks at below: put it in."""
        self.reload()
        used: dict[type, set[str]] = {}

        def walk(value) -> None:
            if dataclasses.is_dataclass(value) and not isinstance(value, type):
                for field in dataclasses.fields(value):
                    some = getattr(value, field.name)
                    if some not in (None, "", 0, False, (), [], {}, frozenset()):
                        used.setdefault(type(value), set()).add(field.name)
                    walk(some)
            elif isinstance(value, dict):
                [walk(some) for some in value.values()]
            elif isinstance(value, (list, tuple)):
                [walk(some) for some in value]
        for zone in self.zones.values():
            walk(zone)
        parts = [t for t in vars(types).values() if isinstance(t, type) and dataclasses.is_dataclass(t) and t.__name__ not in NO_PART]
        self.assertGreater(len(parts), 10)
        for part in parts:
            missing = {field.name for field in dataclasses.fields(part)} - used.get(part, set())
            self.assertEqual((part.__name__, missing - {"start", "repeatable", "afterwards", "until_flags", "publicly_known", "requires_flags", "wears",
                                                               "requires_any_flags"}), (part.__name__, set()))

    @mock.patch("secrets.randbits", lambda bits: 0)                      # (the same fight in both, and each time)
    def told(self) -> str:
        """All that a player and the models that play with them are told, from before the event to after it: every request with its schema, what
        is announced, and what the command line says."""
        out, turn = [], iter(range(1, 99))
        w = self.make_world([("alice", "阿石", "zone-a")], memory=False, save=False)
        one = Session(World(self.zones["zone-a"], seed=w.seed), None)
        one.world.join_pack(self.zones)
        beats = "風繩石木沙雲燈浪霧潮礁帆"
        keeper, porter = (next(npc.name for npc in self.zones["zone-a"].npcs if npc.id == who) for who in (KEEPER_ID, "npc-porter"))

        def act(flags=(), stage=(), line="我看看石燈港和漁網。") -> None:
            n = next(turn)
            flags = [flag for flag in flags if flag in one.world.settable_flags()]       # (a quest that is kept back sets none)
            sold = {} if one._trade_ids(line) is None else {"trade": []}                 # (where a trade is told of, a plan says whether it is made)
            replies = [{**plan("看看四周", list(stage), list(flags)), **sold}, scene(f"{beats[n % 12] * 9}，第 {n} 次。", list(stage))]
            for shared in (True, False):
                one.llm = model = script(*copy.deepcopy(replies))
                result = w.act("alice", line, model) if shared else one.act(line, advance=False)
                self.assertTrue(result.committed, result.notes)
                out.extend(result.notes)
                out.extend(json.dumps([m["content"] for m in call["messages"] if m["role"] != "assistant"], ensure_ascii=False)
                           + json.dumps(call["schema"], ensure_ascii=False) for call in model.calls)
            out.extend(json.dumps(view("alice"), ensure_ascii=False) for view in (w.visible_events, w.unseen_events))
            out.extend(str(handle_command(one, line)) for line in ("/npcs", "/quests", "/flags", "/time", "/event", "/bag"))

        def fight(line: str) -> None:
            """Include the offered moves when a hidden foe or changed name prevents combat."""
            if one.world.fighting() is None and fighting.begins(one.world, line) is None:
                if not fighting.unclear(one.world, line):
                    return act(line=line)
                for shared in (True, False):
                    one.llm = model = script()
                    result = w.act("alice", line, model) if shared else one.act(line, advance=False)
                    self.assertEqual((result.reason, result.committed, len(model.calls)), ("fight_move", False, 0), line)
                    out.extend((*result.notes, *result.choices))
                return act()  # still inspect an ordinary turn and the author's text outside combat
            n = next(turn)
            for shared in (True, False):
                one.llm = model = script(scene(f"{beats[n % 12] * 9}，第 {'一二三四五六七八九'[n % 9]} 次。"))
                result = w.act("alice", line, model) if shared else one.act(line, advance=False)
                self.assertTrue(result.committed and result.fight, result.notes)
                out.extend([result.text, *result.notes, *(json.dumps([m["content"] for m in call["messages"] if m["role"] != "assistant"], ensure_ascii=False)
                                                          for call in model.calls)])

        def go(minute: int) -> None:
            w.advance_clock(minute - w.layer.minute)
            out.extend(one.advance(minute - one.world.minute))
        go(1)
        act(stage=[keeper])
        def attack(name, alias):
            return "我攻擊" + (name if any(f.name == name for f in one.world.foes.values()) else alias)

        goose = attack("領頭的雁", "大雁")
        for line in (goose, "攻擊", goose, "防守", "重擊"):       # (it knocks them down, and is beaten then)
            fight(line)
        act(["harbor_bell_rung"], line="我敲響港邊的銅鐘。")
        fight(attack("石蟹", "大螃蟹"))
        w.fight_written = one.fight_written = "none"                # (told by the engine: every one of its author's sentences)
        pokes = 0
        for _ in range(20):
            on = one.world.fighting()
            if on is not None:
                move = combat.coming(*on)
                pokes += move is not None and not move.opens
                fight("防守" if move is not None and (move.opens or pokes % 2 == 0) else "攻擊")
            elif fighting.begins(one.world, attack("石蟹", "大螃蟹")):
                fight(attack("石蟹", "大螃蟹"))
        while one.world.fighting() is not None:
            fight("重擊")
        w.fight_written = one.fight_written = "turns"
        w.start_event("zone-a", "tide")
        out.extend(one.start_event("tide"))
        act()
        go(62)                                    # the bells rang
        act(stage=[keeper])
        go(70)                                    # the otters are away
        act(["steps_kept"])
        act()                                     # what is still to be seen of it
        go(110)                                   # it closes
        act()
        go(170)                                   # and is over
        act()
        go(900)                                   # evening
        act(["lantern_lit"], line="我走到舊燈塔工具間。")          # (where the other bell is)
        go(1445)
        act(stage=[porter])                       # the card of another time, in the morning
        return "\n".join(out)

    def test_a_name_that_is_not_known_yet_is_told_from_no_text_of_an_author(self):
        """Each text by itself. Where somebody who knows the monk is told it, whoever does not is told nothing of him, and the strict audit says
        where he is named. One that nobody is ever told is one of those that say so, or the play above does not come to it."""
        never, leaks, unnamed, seen = set(), set(), set(), 0
        for name, (path, doc) in self.files.docs.items():
            for way in leaves(doc):
                if way[0] == "before" or way[0] == "body" and not doc["body"][way[1]].strip():
                    continue
                where = f"{name}: " + (f"body of {doc['head'].get('period') or 'it'}" if way[0] == "body" else ".".join(map(str, way[1:] if way[0] == "head" else way)))
                self.files.write(path, with_name(doc, way))
                self.monk(waits=False)
                try:
                    self.reload()
                except PackZonesError:            # an id, a reference or a word of a list: no text, for the format says what it may be
                    self.files.write(path, doc)
                    continue
                known = MONK in self.told()
                self.monk(waits=True)
                try:
                    self.reload()
                    told = MONK in self.told()
                except PackZonesError:            # a text that is told at any time may not name him at all: nobody plays such a pack
                    told = False
                named = MONK in run_audit_report(self.pack, strict=True).text
                self.files.write(path, doc)
                seen += 1
                if AS_BEFORE.match(where):
                    continue
                (leaks if told else set()).add(where)
                if not known:
                    never.add(where)
                elif not named:
                    unnamed.add(where)
        self.assertGreater(seen, 100)
        self.maxDiff = None
        self.assertEqual({"told": leaks, "not in the audit": unnamed - UNWARNED, "never told": never}, {"told": set(), "not in the audit": set(), "never told": UNTOLD})


if __name__ == "__main__":
    unittest.main()
