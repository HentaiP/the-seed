#!/usr/bin/env python3
"""Money and things under whatever may happen to a world: packs, trades and prices made at random, changed under way, turns cancelled, two
at once, foes that are fought and what they leave, writes that fail and processes that end at any write. What holds after each step: what a player has is what they began with and
what the committed turns say changed hands, and nothing else; a shelf never gave more than it had. The account kept here is made of the
engine's own words of each trade (`TurnResult.trade`) and of nothing the engine counts.

    python sdk/python/tests/test_bag_random.py [how many worlds] [the first seed]
"""

from __future__ import annotations

import contextlib
import json
import random
import re
import shutil
import sys
import threading
import unittest
from collections import Counter
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.dont_write_bytecode = True
sys.path.insert(0, str(HERE))

from test_bag import KEEPER, BagCase  # noqa: E402

from theseed.fs import PackRoot, SaveRoot  # noqa: E402
from theseed.llm.contracts import Capability  # noqa: E402
from theseed.pack.loader import load_zone_at  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.save import SaveCommitUnknown, SaveError, SaveGame, pack_lock  # noqa: E402
from theseed.session.shared import CommitUnknown, SharedWorld, WorldNeedsReopen  # noqa: E402
from theseed.world import World, zones_of_pack  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402

WORLDS, FIRST = 14, 1
NAMES = {f"thing_{c}": f"雜物{w}" for c, w in zip("abcdefg", "甲乙丙丁戊己庚")}
FLAGS = ("lantern_lit", "harbor_bell_rung")
#: what a player writes in a fight, and to begin one
MOVES = ("攻擊", "攻擊", "重擊", "重擊", "重擊", "防守", "逃跑", "我用雜物甲攻擊", "攻擊，然後把雜物乙給牠")
WORDS = "潮聲海風石階霧氣燈塔堤岸漁網木箱繩結鐘架窗縫爐火腳印鹽味雨棚船舷貝殼沙洲燈芯"


class Stopped(BaseException):
    """The process ends here."""


class Story:
    """A model that has the turn make one trade, or set one flag, when it is told it may, and writes of neither."""

    def __init__(self, mix: random.Random, trade=None, flag=None, keeper=False, wild=False, gate=None):
        self.mix, self.trade, self.flag, self.keeper, self.wild, self.gate = mix, trade, flag, keeper, wild, gate

    def capabilities(self):
        return Capability(configured=True)

    def chat_json(self, messages, schema, name, temperature=None):
        fields = schema["properties"]
        if "beat" in fields:
            offered = fields.get("trade", {}).get("items", {}).get("enum", [])
            trade = [self.trade] if self.trade and "trade" in fields and (self.wild or self.trade in offered) else []
            flags = [self.flag] if self.flag and (self.wild or self.flag in fields["set_flags"]["items"].get("enum", [])) else []
            self.wild = False                         # (asked again, it says what it may)
            self.stage = [KEEPER] if self.keeper else []
            return {"player_intent": "走走看看", **({"trade": trade} if "trade" in fields else {}), "beat": "四周很安靜", "progress": "推進劇情",
                    "on_stage": self.stage, "set_flags": flags}
        if self.gate is not None:
            self.gate()
        return {"narration": "".join(self.mix.sample(WORDS, 24)) + "。", "dialogue": [], "present": self.stage, "choices": ["往前走", "停下來聽", "回頭看看"]}


def amounts(words: str, currency: str) -> Counter:
    """What the engine's words of one side of a trade say, by the name of the thing."""
    out = Counter()
    for part in filter(None, words.split("、")):
        thing = re.fullmatch(r"(\S+) (\d+) 個", part)
        money = re.fullmatch(rf"(\d+) {currency}", part)
        out[thing[1] if thing else "money"] += int((thing and thing[2]) or money[1])
    return out


class RandomBags(BagCase):
    def author(self, mix: random.Random, quest: bool = False) -> None:
        """Write a pack: things, prices and trades at random, until it is one that may be played. `quest`: one in which a flag gives a thing."""
        while True:
            keys = mix.sample(sorted(NAMES), mix.randint(2, len(NAMES)))
            worth = {key: mix.randint(2, 60) for key in keys}
            items = {key: {"name": NAMES[key], "most": mix.choice((1, 2, 3, 9, 99)), **({"weapon": mix.randint(0, 40)} if mix.random() < 0.2 else {})} for key in keys}

            def trades(zone: str) -> list[dict]:
                out = []
                for n in range(mix.randint(2, 7)):
                    key, count = mix.choice(keys), mix.randint(1, 3)
                    price, one = worth[key] * count, {"trigger": "玩家要做這一筆"}
                    kind = mix.choice(("buy", "buy", "sell", "swap", "find", "flag", "same"))
                    if kind == "buy":
                        one |= {"gives": {"money": price + mix.randint(0, 9)}, "gets": {key: count}}
                    elif kind == "sell":
                        one |= {"gives": {key: count}, "gets": {"money": max(1, price - mix.randint(0, 9))}}
                    elif kind == "swap":
                        other = mix.choice(keys)
                        one |= {"gives": {key: count, "money": 60}, "gets": {other: 1}}
                    elif kind == "same":              # (some of a thing back, as change)
                        one |= {"gives": {key: count + 1}, "gets": {key: count, "money": 1}}
                    else:
                        one |= {"gets": mix.choice(({key: count}, {"money": price}, {key: count, "money": price}))}
                        one |= mix.choice(({"once": True}, {"stock": mix.randint(1, 3)}, {"stock": {"count": 1, "every_min": 60}}))
                    if kind == "flag":
                        left = [flag for flag in FLAGS if flag not in [t.get("flag") for t in out]]
                        if zone != "zone-a" or not left:
                            continue
                        one = {"flag": mix.choice(left), **{side: one[side] for side in ("gives", "gets") if side in one}}
                        if mix.random() < 0.5:
                            one["gives"] = {mix.choice(keys): 1}
                    elif mix.random() < 0.3:
                        one["stock"] = mix.choice((1, 2, {"count": 2, "every_min": 120}))
                    if kind != "flag" and "once" not in one and mix.random() < 0.3:
                        one["daily"] = mix.randint(1, 2)
                    if zone == "zone-a" and kind != "flag" and mix.random() < 0.5:
                        one["npc"] = "npc-harbor-keeper"
                    out.append({"id": f"{zone[-1]}{n}", "name": f"第{n}筆", **one})
                if quest and zone == "zone-a":
                    out = [t for t in out if t.get("flag") != "lantern_lit"] + [{"id": "a7", "name": "第7筆", "flag": "lantern_lit", "gets": {mix.choice(keys): mix.randint(1, 3)}}]
                given = next((t for t in out if t.get("flag") == "lantern_lit" and set(t.get("gets", {})) - {"money"}), None)
                if given is not None and mix.random() < 0.7:                  # what a quest gave, and somebody asks for later
                    key, many = next((k, n) for k, n in given["gets"].items() if k != "money")
                    ask = {"gives": {key: mix.randint(1, many)}}
                    out = [t for t in out if t.get("flag") != "harbor_bell_rung"]
                    out.append({"id": "a8", "name": "第8筆", **mix.choice(({"flag": "harbor_bell_rung"}, {"npc": "npc-harbor-keeper", "trigger": "玩家要做這一筆"})), **ask})
                self.foe(mix, zone, out, keys)
                return out or [{"id": f"{zone[-1]}9", "name": "撿錢", "trigger": "玩家撿錢", "gets": {"money": 1}, "once": True}]
            # what the pack has: in every zone or in one, and now and then of an id that a zone has too
            self.wide = []
            for n in range(mix.randint(0, 3)):
                key = mix.choice(keys)
                one = mix.choice(({"gives": {key: 1}}, {"gives": {"money": worth[key] + 5}, "gets": {key: 1}}, {"gets": {"money": 2}, "daily": mix.randint(1, 2)}))
                self.wide.append({"id": mix.choice((f"w{n}", f"a{n}")), "name": f"隨處第{n}筆", "trigger": "玩家要做這一筆", **one,
                                  **({"zones": [mix.choice(("zone-a", "zone-b"))]} if mix.random() < 0.3 else {}), **({"daily": 1} if mix.random() < 0.2 else {})})
            if len({t["id"] for t in self.wide}) < len(self.wide):
                continue
            self.everywhere(*self.wide)
            carries = {"money": mix.randint(0, 400), **{key: mix.randint(1, items[key]["most"]) for key in mix.sample(keys, mix.randint(0, 2))}}
            own = {"zone-a": trades("zone-a"), "zone-b": trades("zone-b")}
            self.stock_up(own["zone-a"], items, carries, own["zone-b"])
            self.offers = {zone: [*mine, *({**t, "wide": True} for t in self.wide if t["id"] not in {o["id"] for o in mine} and zone in t.get("zones", [zone]))]
                           for zone, mine in own.items()}
            alike = [[t.get(side) for side in ("gives", "gets")] for t in own["zone-a"] if "flag" in t]
            if any([t.get(side) for side in ("gives", "gets")] in alike for t in self.offers["zone-a"] if "flag" not in t):
                continue                              # (the account goes by the words of a trade: they have to tell which it was)
            try:
                self.zones, self.lock = zones_of_pack(self.pack)
            except PackZonesError:
                continue
            self.items, self.carries = items, carries
            return

    def foe(self, mix: random.Random, zone: str, trades: list[dict], keys: list[str]) -> None:
        """Somebody to be fought in a zone, or nobody: who may leave something, and set a flag as well."""
        path = self.pack / "zones" / zone / "foes.json"
        path.unlink(missing_ok=True)
        if mix.random() < 0.3:
            return
        wins = mix.choice(FLAGS) if zone == "zone-a" and mix.random() < 0.4 else None
        moves = [{"id": "ram", "tell": "野豬刨著地。", "hit": mix.randint(0, 30), "opens": True}, {"id": "toss", "tell": "野豬歪著頭。", "hit": mix.randint(1, 20)}]
        path.write_text(json.dumps({"schema": "the-seed/foes/v1", "hero": {"level": 1, "hp": 60, "attack": 20, "wields": "一根木棍"}, "wakes": "你醒來了。", "foes": [
            {"id": "boar", "name": "野豬", "level": 1, "hp": mix.randint(1, 50), "count": mix.choice((1, 1, 2)), "moves": moves, "won": "野豬倒下了。", **({"wins": wins} if wins else {})}]},
            ensure_ascii=False), "utf-8")
        if mix.random() < 0.8:
            trades.append({"id": f"{zone[-1]}8f", "name": "野豬身上的", "foe": "boar", "gets": mix.choice(({mix.choice(keys): mix.randint(1, 3)}, {"money": mix.randint(1, 9)}, {mix.choice(keys): 1, "money": 2})),
                           **({"daily": mix.randint(1, 2)} if mix.random() < 0.3 else {})})

    def loot(self, zone: str, had: Counter, told: dict | None, fight: dict | None, news: set, gone_by: set, full: bool) -> tuple[Counter, Counter]:
        """(the account after a turn of a fight; what of it the foe left), by the words of it: a fight that is won brings what the foe leaves, unless
        the day is `full` of it, and what the flags bring that it set (`news`) and the player had nothing of yet, as far as there is room; no
        other turn of one brings anything."""
        won = fight is not None and fight["end"] == "won"
        brings = [t for t in self.offers[zone] if won and ("foe" in t and not full or t.get("flag") in news and f"{zone}/{t['id']}" not in gone_by)]
        named = sum((Counter({NAMES.get(key, key): n for key, n in t.get("gets", {}).items()}) for t in brings), Counter())
        got = Counter() if told is None else amounts(told["got"], "Shell")
        self.assertEqual("" if told is None else told["gave"], "")
        self.assertTrue(got <= named, (got, named))
        after = had + got
        for key in named:
            if got[key] < named[key]:                 # (and what is not given there was no room for)
                self.assertGreaterEqual(after[key], next(item["most"] for item in self.items.values() if item["name"] == key))
        gone_by.update(f"{zone}/{t['id']}" for t in brings if "flag" in t)
        return after, sum((Counter(t["gets"]) for t in brings if "foe" in t), Counter())

    def opened(self) -> Counter:
        return Counter({"money": self.carries.get("money", 0), **{NAMES[key]: n for key, n in self.carries.items() if key != "money"}})

    def owed(self, theirs: set, held: set, gone_by: set, account: Counter) -> Counter:
        """What is to be made up for a player, by the pack as its author wrote it: of the flags they set, but for the trades they are done with
        (`gone_by`), what is asked for yet and they have not."""
        had, wanted = Counter(), Counter()
        for zone in self.offers:
            for t in self.offers[zone]:
                if t.get("flag") in theirs and f"{zone}/{t['id']}" in gone_by:
                    continue
                if t.get("flag") in theirs:
                    had.update(t.get("gets", {}))
                    had.subtract(t.get("gives", {}))
                elif "flag" in t and t["flag"] not in held or "npc" in t and "gets" not in t:
                    wanted.update(t.get("gives", {}))
        return Counter({NAMES[key]: n for key in self.items if (n := min(had[key], min(wanted[key], self.items[key]["most"]) - account[NAMES[key]])) > 0})

    def counted(self, bag: dict) -> Counter:
        self.assertGreaterEqual(bag["money"], 0)
        self.assertTrue(all(isinstance(n, int) and n > 0 for n in bag["items"].values()), bag)
        return Counter({"money": bag["money"], **{NAMES[key]: n for key, n in bag["items"].items()}})

    def dealt(self, had: Counter, told: dict, proposed: dict | None) -> Counter:
        """The account after a trade by the words of it, and that the words are those of the trade its author wrote."""
        gave, got = amounts(told["gave"], "Shell"), amounts(told["got"], "Shell")
        named = lambda side: Counter({NAMES.get(key, key): n for key, n in (proposed or {}).get(side, {}).items()})      # noqa: E731
        self.assertEqual(gave, named("gives"))
        self.assertTrue(got <= named("gets") if "flag" in proposed else got == named("gets"), (got, proposed))
        after = Counter(had)
        after.subtract(gave)
        self.assertTrue(all(n >= 0 for n in after.values()), (had, told))
        after.update(got)
        for key, item in self.items.items():
            self.assertLessEqual(after[item["name"]], max(item["most"], had[item["name"]]))                         # more than the most only if they had it
        return after

    def failing(self, mix: random.Random):
        """(the patch of one write that goes wrong, how): not at all, refused, or the process ends before or after it."""
        how, at, count = mix.choice((None, None, None, "full", "stop", "late", "unknown")), mix.randint(1, 4), [0]
        write, read = SaveRoot.write_atomic, SaveRoot.read_bytes

        def writing(root, rel, data, *args, **kw):
            count[0] += 1
            if count[0] != at or how is None:
                return write(root, rel, data, *args, **kw)
            if how in ("late", "unknown"):
                write(root, rel, data, *args, **kw)
            raise Stopped if how in ("stop", "late") else OSError(28, "no space")

        def reading(root, rel, *args, **kw):
            if how == "unknown" and count[0] >= at:
                raise OSError(5, "cannot be read")
            return read(root, rel, *args, **kw)
        return mock.patch.multiple(SaveRoot, write_atomic=writing, read_bytes=reading), how

    def shared(self, seed: int, steps: int = 30) -> Counter:
        mix, seen = random.Random(seed), Counter()
        early = mix.random() < 0.5                    # the world was there before anybody kept count
        if early:
            files = ("items.yaml", "trades.yaml", *(f"zones/zone-{z}/{name}" for z in "ab" for name in ("trades.yaml", "foes.json")))
            for rel in files:
                (self.pack / rel).unlink(missing_ok=True)
            self.manifest.write_text(self.plain, "utf-8")
            self.zones, self.lock = zones_of_pack(self.pack)
            self.items, self.carries, self.offers = {}, {}, {}
        else:
            self.author(mix)
        w = SharedWorld.create(self.zones, self.save_dir, pack_lock=self.lock, memory=False, zone_turns=2)
        w.fight_written = "none"
        accounts, sold, unopened, lives, gone_by = {}, Counter(), set(), Counter(), {}

        def add(pid: str, zone: str) -> None:
            w.add_player(pid, {"alice": "阿石", "bob": "小滿"}[pid], zone)
            accounts[pid], gone_by[pid] = self.opened(), set()
        add("alice", "zone-a")
        add("bob", "zone-a")

        def again() -> None:
            nonlocal w
            try:
                w.close()
            except Exception:                         # noqa: BLE001 - it is over whatever it says
                pass
            w = SharedWorld.open(self.zones, self.save_dir, memory=False, pack_lock=self.lock, accept_pack_change=True, zone_turns=2)
            w.fight_written = "none"

        def turn(pid: str, gate=None, cancel=False) -> tuple:
            zone = w.players[pid].zone_id
            offers = [t for t in self.offers[zone] if "foe" not in t] or [{"id": "none"}]
            one = mix.choice(offers)
            flag = one.get("flag") or (mix.choice(FLAGS) if zone == "zone-a" and mix.random() < 0.1 else None)
            other = next((t for t in offers if flag is not None and t.get("flag") == flag), None)              # (what the flag brings beside it)
            story = Story(random.Random(mix.random()), None if "flag" in one else one["id"], flag, "npc" in one, mix.random() < 0.2, gate)
            noted = {}

            def check(mark, player, written):
                noted.update(mark=mark, trade=written.trade, made_up=written.made_up, minute=w.layer.minute, fight=written.fight, no_trade=written.no_trade)
                return "取消" if cancel else None
            return zone, one, other, story, check, noted

        def owes(pid: str) -> Counter:
            """What is to be made up for a player as the world and the pack are now: what somebody else did for everybody meanwhile is asked
            for no more."""
            theirs = {f for flags in w.players[pid].personal_flags.values() for f in flags}
            return self.owed(theirs, theirs | {f for flags in w.layer.world_flags.values() for f in flags}, gone_by[pid], self.opened() if pid in unopened else accounts[pid])

        def told(pid: str, made_up: str, before: dict) -> None:
            """A turn that is committed says what was made up since the one before, and then it is the player's."""
            made = amounts(made_up, "Shell")
            self.assertIn(made, (before[pid], owes_by(pid, flags_before[pid])), (seed, pid))              # (of two turns at once either may have been first)
            accounts[pid] = (self.opened() if pid in unopened else accounts[pid]) + made
            seen["opened late"] += pid in unopened
            seen["made up" if pid in unopened else "made up later"] += bool(made)
            unopened.discard(pid)
            mine = {f for flags in w.players[pid].personal_flags.values() for f in flags}
            gone_by[pid] |= {f"{zone}/{t['id']}" for zone in self.offers for t in self.offers[zone] if t.get("flag") in mine}

        def owes_by(pid: str, theirs: set) -> Counter:
            """The same by the flags they had as the turn began, and those of the world as it is after it."""
            return self.owed(theirs, theirs | {f for flags in w.layer.world_flags.values() for f in flags}, gone_by[pid], self.opened() if pid in unopened else accounts[pid])
        if early:
            for pid, flag in mix.sample([("alice", "lantern_lit"), ("bob", "lantern_lit"), ("alice", "harbor_bell_rung")], mix.randint(1, 3)):
                self.assertTrue(w.act(pid, "我四處走走。", Story(random.Random(mix.random()), flag=flag)).committed)
            self.author(mix, quest=True)
            again()
            unopened |= set(accounts)

        def settle(pid: str, zone: str, one: dict, other, noted: dict) -> None:
            """Take the turn into the account when the world says it is one of its own."""
            if noted and w.committed_mark(pid) == noted["mark"] and noted["trade"] is not None:
                told, own = noted["trade"], one
                sides = [Counter({NAMES.get(k, k): n for k, n in one.get(side, {}).items()}) for side in ("gives", "gets")]
                if "flag" not in one and other is not None and [amounts(told[side], "Shell") for side in ("gave", "got")] != sides:
                    own = other                       # (both of its sides, or it was the one that came with the flag of the turn)
                accounts[pid] = self.dealt(accounts[pid], told, own)
                if "flag" in own:
                    gone_by[pid].add(f"{zone}/{own['id']}")
                if own.get("once"):                   # (one of that id was had: the author may make it a quest's later, and it stays had)
                    gone_by[pid].add(f"{'*' if own.get('wide') else zone}/{own['id']}")
                seen["trades"] += 1
                if "daily" in own:
                    key = self.version, pid, lives[pid], "*" if own.get("wide") else zone, own["id"], noted["minute"] // 1440
                    sold[key] += 1
                    seen["daily"] += 1
                    self.assertLessEqual(sold[key], own["daily"], own)
                if (stock := own.get("stock")) is not None:
                    every = stock.get("every_min") if isinstance(stock, dict) else None
                    window = noted["minute"] // every if every else 0
                    key = self.version, zone, own["id"], window              # (one of the pack has a shelf in each zone)
                    sold[key] += 1
                    self.assertLessEqual(sold[key], stock["count"] if isinstance(stock, dict) else stock, own)
        def fight(pid: str, theirs: set, had: set) -> None:
            """A turn of a fight, or the one it begins in; now and then it is taken back, or its save goes wrong."""
            zone, mine = w.players[pid].zone_id, w.players[pid].living.get("fight")
            begun = mine is not None
            if not begun and not self.zones[zone].foes:
                return
            cancel, noted = mix.random() < 0.15, {}
            patch, how = self.failing(mix) if mix.random() < 0.4 else (contextlib.nullcontext(), None)

            def check(mark, player, written):
                noted.update(mark=mark, trade=written.trade, made_up=written.made_up, minute=w.layer.minute, fight=written.fight, no_trade=written.no_trade)
                return "取消" if cancel else None
            stopped = False
            try:
                with patch:
                    result = w.act(pid, mix.choice(MOVES) if begun else "攻擊野豬", None, aside="engine", commit_check=check, again=lambda: True)
                if not result.committed:
                    noted.clear()
                else:
                    self.assertEqual((result.trade, result.fight["end"]), (noted["trade"], noted["fight"]["end"]))
            except (Stopped, CommitUnknown, WorldNeedsReopen):
                seen[f"stopped in a fight: {how}"] += 1
                stopped = True
                again()
            if not (noted and w.committed_mark(pid) == noted["mark"]):
                self.assertEqual(w.players[pid].living.get("fight"), mine) if not stopped else None
                return
            gone = set(gone_by[pid])                  # (before what `told` takes for theirs)
            told(pid, noted["made_up"], before)
            left = next((t for t in self.offers[zone] if "foe" in t), {})
            day = "left", pid, lives[pid], zone, noted["minute"] // 1440          # (a pack that is changed begins no new day)
            news = {f for flags in (*w.players[pid].personal_flags.values(), *w.layer.world_flags.values()) for f in flags} - had - theirs
            accounts[pid], foes = self.loot(zone, accounts[pid], noted["trade"], noted["fight"], news, gone, "daily" in left and sold[day] >= left["daily"])
            gone_by[pid] |= gone
            sold[day] += bool(foes) and "daily" in left
            seen["fought"] += 1
            seen[f"fight {noted['fight']['end']}"] += noted["fight"]["end"] is not None
            seen["left by a foe"] += noted["trade"] is not None
            self.assertFalse(noted["no_trade"])
        self.version = 0
        for _ in range(steps):
            step = mix.choice(["turn"] * 8 + ["fight"] * 9 + ["cancel", "two", "two", "clock", "move", "open", "pack", "anew"])
            seen[step] += 1
            pid, before = mix.choice(sorted(accounts)), {p: owes(p) for p in accounts}
            flags_before = {p: {f for flags in w.players[p].personal_flags.values() for f in flags} for p in accounts}
            if step in ("turn", "cancel"):
                zone, one, other, story, check, noted = turn(pid, cancel=step == "cancel")
                patch, how = self.failing(mix)
                try:
                    with patch:
                        result = w.act(pid, "我四處走走。", story, commit_check=check, again=lambda: True)
                    if result.committed:
                        told(pid, result.made_up, before)
                    if not result.committed:
                        noted.clear()
                    elif result.trade is not None:
                        self.assertEqual(result.trade, noted["trade"])
                except (Stopped, CommitUnknown, WorldNeedsReopen):
                    seen[f"stopped: {how}"] += 1
                    again()
                    if noted and w.committed_mark(pid) == noted["mark"]:
                        told(pid, noted["made_up"], before)                      # (as the turn's record has it: `written.made_up`)
                settle(pid, zone, one, other, noted)
            elif step == "two":
                both = threading.Barrier(2)

                def meet():
                    try:
                        both.wait(2)
                    except threading.BrokenBarrierError:
                        pass
                asked = {p: turn(p, meet if w.players["alice"].zone_id == w.players["bob"].zone_id else None) for p in accounts}
                results = {}
                threads = [threading.Thread(target=lambda p=p, a=a: results.update({p: w.act(p, "我四處走走。", a[3], commit_check=a[4], again=lambda: True)}))
                           for p, a in asked.items()]
                for thread in threads:
                    thread.start()
                for thread in threads:
                    thread.join(60)
                self.assertEqual(len(results), 2)
                for p, result in results.items():
                    if result.committed:
                        told(p, result.made_up, before)
                for p, (zone, one, other, _, _, noted) in sorted(asked.items(), key=lambda some: some[0]):
                    settle(p, zone, one, other, noted if results[p].committed else {})
            elif step == "fight":
                for _ in range(mix.randint(1, 5)):
                    before = {p: owes(p) for p in accounts}
                    flags_before = {p: {f for flags in w.players[p].personal_flags.values() for f in flags} for p in accounts}
                    fight(pid, flags_before[pid], {f for flags in w.layer.world_flags.values() for f in flags})
            elif step == "clock":
                w.advance_clock(mix.choice((1, 59, 60, 121)))
            elif step == "move":
                w.enter(pid, mix.choice(("zone-a", "zone-b")))
            elif step == "open":
                again()
            elif step == "pack":                      # the author changes everything under way; what players have stays theirs
                self.author(mix, quest=mix.random() < 0.5)
                self.version += 1
                again()
            elif step == "anew":
                w.remove_player(pid)
                unopened.discard(pid)
                lives[pid] += 1
                add(pid, "zone-a")
            for player, account in accounts.items():
                bag = w.players[player].living.get("bag")
                if bag is None:                       # (they did not play since the count began: shown, and not written yet)
                    self.assertIn(player, unopened)
                shown, known = w.bag_of(w.players[player]), {item["name"] for item in self.items.values()}        # (with what will be made up)
                self.assertEqual(Counter({"money": shown["money"], **{item["name"]: item["count"] for item in shown["items"]}}),
                                 Counter({name: n for name, n in ((self.opened() if bag is None else account) + owes(player)).items() if name == "money" or name in known}), (seed, step, player))
                if bag is None:
                    continue
                self.assertEqual(self.counted(bag), +account, (seed, step, player))
                on_disk = json.loads((self.save_dir / f"players/{player}.json").read_text("utf-8"))
                self.assertEqual(on_disk["living"]["bag"], bag, (seed, step, player))
        w.close()
        return seen

    def alone(self, seed: int, steps: int = 24) -> Counter:
        """A game of one over two zones, its writes failing now and then, and taken into a shared world at the end."""
        mix, seen = random.Random(seed), Counter()
        self.author(mix)
        self.version = 0
        single = self.base / "single"
        single.mkdir()
        account, where, root = self.opened(), "zone-a", None
        days = Counter()                              # how often a foe left something that is counted by the day, by the zone and its day
        gone_by, pending = set(), Counter()           # (the trades of flags the player is done with; what was made up and not told yet)

        def begin(zone: str):
            nonlocal root, account, pending
            if root is not None:
                root.close()
            with PackRoot.open(self.pack) as pack:
                pack.record_reads()
                loaded = load_zone_at(self.pack / "zones" / zone, pack)
                session, lock = Session(World(loaded), None), pack_lock(pack.reads)
            root = SaveRoot.open(single)
            game = SaveGame(root)
            game.resume(session, lock, accept_pack_change=True) if game.exists() else game.start(session)
            held = {flag for flags in (session.world.flags, *session.world.zone_flags.values()) for flag in flags}
            made = self.owed(held, held, gone_by, account)
            account, pending = account + made, pending + made
            seen["made up later"] += bool(made)
            gone_by.update(f"{z}/{t['id']}" for z in self.offers for t in self.offers[z] if t.get("flag") in held)
            return session, lock, game
        session, lock, game = begin(where)
        for _ in range(steps):
            step = mix.choice(["turn"] * 8 + ["move", "wait", "pack"])
            seen[step] += 1
            if step == "turn":
                one = mix.choice([t for t in self.offers[where] if "foe" not in t] or [{"id": "none"}])
                session.llm = Story(random.Random(mix.random()), None if "flag" in one else one["id"], one.get("flag"), "npc" in one, mix.random() < 0.2)
                session.fight_written, had = "none", {flag for flags in (session.world.flags, *session.world.zone_flags.values()) for flag in flags}
                minute, took = session.world.minute, Counter()
                fights = session.world.fighting() is not None or session.world.foes and mix.random() < 0.4
                result = session.act(mix.choice(MOVES) if session.world.fighting() else "攻擊野豬" if fights else "我四處走走。")
                if result.committed:
                    names = {item["name"] for item in self.items.values()}     # (of what the pack has no more nothing is said)
                    self.assertEqual(amounts(result.made_up, "Shell"), Counter({name: n for name, n in pending.items() if name in names}), seed)
                if fights:
                    one, left = {"id": "none"}, next((t for t in self.offers[where] if "foe" in t and "daily" in t), None)
                    day = where, minute // 1440
                    after, foes = self.loot(where, account, result.trade, result.fight, set(result.flags_set) - had, set(gone_by), left is not None and days[day] >= left["daily"])
                    took = Counter({day: int(bool(foes) and left is not None)})
                    seen["fought"] += 1
                    seen["left by a foe"] += result.trade is not None
                else:
                    after = self.dealt(account, result.trade, one) if result.trade is not None else account
                patch, how = self.failing(mix)
                try:
                    with patch:
                        game.write(session, lock)
                    account = after
                    days += took
                    seen["trades"] += result.trade is not None
                    pending = Counter() if result.committed else pending
                    if result.trade is not None and one.get("once"):
                        gone_by.add(f"{'*' if one.get('wide') else where}/{one['id']}")
                    gone_by.update(f"{where}/{t['id']}" for t in self.offers[where] if t.get("flag") in result.flags_set)
                except (Stopped, SaveCommitUnknown):      # what is on disk is what happened
                    seen[f"stopped: {how}"] += 1
                    told, given, turn = pending, set(gone_by), session.turn
                    gone_by.update(f"{where}/{t['id']}" for t in self.offers[where] if t.get("flag") in result.flags_set)
                    if result.trade is not None and one.get("once"):
                        gone_by.add(f"{'*' if one.get('wide') else where}/{one['id']}")
                    session, lock, game = begin(where)
                    pending = told if session.world.bag.get("made_up") else Counter()
                    if session.turn < turn:              # (it is not in the save)
                        gone_by.clear()
                        gone_by.update(given)
                    else:
                        days += took
                    found = self.counted(session.world.bag)
                    self.assertIn(found, (+account, +after), seed)
                    if how == "late" and found == +after or found != +account:
                        account = after
                except (OSError, SaveError):
                    seen["not saved"] += 1                # and play goes on from before it
            elif step == "wait":
                session.advance(mix.choice((5, 60, 400)))
                game.write(session, lock)
            else:
                game.write(session, lock)
                if step == "pack":
                    self.author(mix, quest=mix.random() < 0.5)
                else:
                    where = mix.choice(("zone-a", "zone-b"))
                session, lock, game = begin(where)
            self.assertEqual(self.counted(session.world.bag), +account, (seed, step))
        game.write(session, lock)
        shelves = {zid: doc["world"].get("living", {}).get("stock", {}) for zid, doc in game.read()["zones"].items()}
        root.close()
        w = SharedWorld.import_save(self.zones, single, self.save_dir, player_id="alice", name="阿石", memory=False, pack_lock=self.lock)
        self.assertEqual(self.counted(w.players["alice"].living["bag"]), +account, seed)
        for zid, stock in shelves.items():                # what never comes again was sold there too
            for trade in self.zones[zid].trades:
                if trade.id in stock and trade.stock is not None and trade.every_min is None:
                    self.assertEqual(w.layer.living[zid]["stock"][trade.id]["sold"], stock[trade.id]["sold"], seed)
        w.close()
        return seen

    def test_what_a_player_has_is_what_the_turns_say(self):
        for kind in (self.shared, self.alone):
            total = Counter()
            for seed in range(FIRST, FIRST + WORLDS):
                with self.subTest(kind=kind.__name__, seed=seed):
                    self.doCleanups()
                    self.setUp()
                    total += kind(seed)
                    shutil.rmtree(self.base, ignore_errors=True)
            self.assertGreater(total["trades"], WORLDS)
            self.assertGreater(total["left by a foe"], WORLDS // 4)
            self.assertTrue(any(name.startswith("stopped") for name in total) or WORLDS < 5, total)
            if len(sys.argv) > 1:
                print(kind.__name__, dict(total))


if __name__ == "__main__":
    if len(sys.argv) > 1:
        WORLDS, FIRST = int(sys.argv[1]), int(sys.argv[2]) if len(sys.argv) > 2 else FIRST
    unittest.main(argv=sys.argv[:1])
