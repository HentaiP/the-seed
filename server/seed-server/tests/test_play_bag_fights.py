#!/usr/bin/env python3
"""What a foe leaves, as the players of a server have it: in the bag with the turn that beats them, once whatever is sent again; and the way back
to a server that knows neither fights nor a bag.

    python server/seed-server/tests/test_play_bag_fights.py
"""

from __future__ import annotations

import contextlib
import importlib.util
import json
import os
import shutil
import stat
import subprocess
import sys
import time
import types
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
ROOT = Path(__file__).resolve().parents[3]

from test_play import plan, scene  # noqa: E402
from test_play_bag import ITEMS, TRADES, BagCase, dealt  # noqa: E402
from test_play_fights import CRABS  # noqa: E402

from theseed_server import play  # noqa: E402

LEFT = {"gave": "", "got": "5 Shell、蟹螯 1 隻"}


class FightingBagTests(BagCase):
    def setUp(self):
        super().setUp()
        items = {**ITEMS, "sword": {"name": "短劍", "unit": "把", "weapon": 30}, "claw": {"name": "蟹螯", "unit": "隻"}}
        trades = [*TRADES, {"id": "buy_sword", "name": "買短劍", "npc": "npc-harbor-keeper", "trigger": "玩家說定要買短劍", "gives": {"money": 100}, "gets": {"sword": 1}, "stock": 5},
                  {"id": "sell_claw", "name": "賣蟹螯", "npc": "npc-harbor-keeper", "trigger": "玩家把蟹螯賣掉", "gives": {"claw": 1}, "gets": {"money": 8}},
                  {"id": "crab_left", "name": "石蟹身上的東西", "foe": "crab", "gets": {"money": 5, "claw": 1}}]
        self.write("items.yaml", {"schema": "the-seed/items/v1", "items": items})
        self.write("zones/zone-a/trades.yaml", {"schema": "the-seed/trades/v1", "trades": trades})
        self.write("zones/zone-a/foes.json", CRABS)
        self.model.scripts.update({"#sword": dealt("buy_sword"), "#claw": dealt("sell_claw")})

    def write(self, rel: str, doc: dict) -> None:
        (self.pack / rel).write_text(json.dumps(doc, ensure_ascii=False), "utf-8")

    def things(self, client) -> tuple[int, dict]:
        bag = self.me(client)["bag"]
        return bag["money"], {item["name"]: item["count"] for item in bag["items"]}

    def win(self, client, last=None) -> dict:
        """The turn that beats the crab."""
        self.play_turn(client, "攻擊石蟹")
        for _ in range(30):
            fight = self.me(client)["fight"]
            line = "重擊" if fight["coming"] is None or fight["foes"][0] <= 40 or "壓低" not in fight["coming"] else "防守"
            cid = str(uuid.uuid4())
            turn = self.wait_turn(client, self.act(client, line, cid)[3]["turn"]["id"])
            if turn["state"]["fight"] is None:
                self.assertIn("〔勝利〕", turn["narration"])
                self.sent = cid, line
                return turn
            self.assertNotIn("trade", turn)
            self.assertNotIn("no_trade", turn)
        raise AssertionError("it never ends")

    def test_from_the_sword_to_the_sale_of_what_it_won(self):
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#sword 我買短劍。")
        self.assertEqual(self.things(a), (300, {"燈油": 1, "短劍": 1}))
        turn = self.win(a)
        self.assertEqual((turn["trade"], self.things(a)), (LEFT, (305, {"燈油": 1, "短劍": 1, "蟹螯": 1})))
        committed = self.events(a, f"/play/v1/turns/{turn['id']}/events")[2][-1]
        self.assertEqual((committed["event"], committed["data"]["trade"]), ("committed", LEFT))
        self.assertEqual(self.play_turn(a, "#claw 我把蟹螯賣掉。")["trade"], {"gave": "蟹螯 1 隻", "got": "8 Shell"})
        self.assertEqual(self.things(a), (313, {"燈油": 1, "短劍": 1}))

    def test_what_there_is_no_room_for_is_said_and_the_record_of_it_is_read_again(self):
        items = {**ITEMS, "sword": {"name": "短劍", "unit": "把", "weapon": 30}, "claw": {"name": "蟹螯", "unit": "隻", "most": 1}}
        self.write("items.yaml", {"schema": "the-seed/items/v1", "items": items})
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.assertEqual(self.win(a)["trade"], LEFT)
        turn, told = self.win(a), {"gave": "", "got": "5 Shell", "left": "蟹螯 1 隻"}
        self.assertEqual((turn["trade"], self.things(a)[1]["蟹螯"]), (told, 1))
        self.restart()
        self.assertEqual(a.call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]["trade"], told)

    def test_the_turn_that_won_brings_it_once_however_often_it_is_sent(self):
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        won = self.win(a)
        had, (cid, line) = self.things(a), self.sent
        self.assertEqual(self.act(a, line, cid)[3]["turn"]["id"], won["id"])
        self.play_turn(a, "攻擊石蟹")                                         # (another fight is on: the line would strike in it)
        self.service.delete_actions(a.player_id)
        self.restart()
        fight = self.me(a)["fight"]
        self.assert_error(self.act(a, line, cid), 409, "turn_gone")
        self.assertEqual((self.things(a), self.me(a)["fight"]), (had, fight))

    def test_a_round_is_not_played_twice_in_a_world_that_counts_nothing(self):
        """Its record goes for room after five minutes of a fight: the id is known for a day all the same."""
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.write("zones/zone-a/foes.json", {**CRABS, "foes": [{**CRABS["foes"][0], "hp": 9000, "moves": [{**move, "hit": 0 if move["opens"] else 1} for move in
                                                                                                         [{"opens": False, **m} for m in CRABS["foes"][0]["moves"]]]}]})
        self.start(fight_texts_per_minute=0)
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        self.play_turn(a, "攻擊石蟹")
        self.wait_turn(a, self.act(a, "攻擊", cid)[3]["turn"]["id"])
        with mock.patch.object(play, "TURN_RECORDS_KEPT", 1):
            self.play_turn(a, "攻擊")
        fight = self.me(a)["fight"]
        self.assert_error(self.act(a, "攻擊", cid), 409, "turn_gone")
        self.assertEqual(self.me(a)["fight"], fight)
        self.assertNotIn("bag", self.me(a))
        self.stopper()                                                        # (nor when the pack has no foes for a few turns, and has them again)
        foes, by = self.pack / "zones/zone-a/foes.json", self.base / "foes.json"
        shutil.move(foes, by)
        self.model.scripts["#look"] = (plan("看看"), scene("海風吹過堤面，遠處傳來水聲。"))
        self.accept = True
        self.start()
        for _ in range(2):
            self.play_turn(a, "#look 看看海。")
        self.stopper()
        shutil.move(by, foes)
        self.start(fight_texts_per_minute=0)
        self.assert_error(self.act(a, "攻擊", cid), 409, "turn_gone")

    def geared(self) -> None:
        """Somebody new has a coat and three bottles; the crab is hard to beat and hits lightly."""
        self.write("items.yaml", {"schema": "the-seed/items/v1", "items": {**ITEMS, "claw": {"name": "蟹螯", "unit": "隻"}, "sword": {"name": "短劍", "unit": "把", "weapon": 30},
            "coat": {"name": "皮外套", "unit": "件", "armor": 60}, "potion": {"name": "回復藥水", "unit": "瓶", "heals": 80, "about": "很難喝"}}})
        self.write("zones/zone-a/foes.json", {**CRABS, "foes": [{**CRABS["foes"][0], "hp": 5000}]})
        (self.pack / "world-pack.yaml").write_text(self.plain + "\nnewcomer: {carries: {money: 400, coat: 1, potion: 3}}\n", "utf-8")

    MOVES = ["攻擊", "防守", "重擊", "逃跑"]

    def test_a_bottle_is_drunk_once_however_often_the_line_is_sent(self):
        self.geared()
        self.start(fight_texts_per_minute=0)
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        turn = self.play_turn(a, "喝回復藥水")                                 # (nobody is hurt: the engine says so, and no model is asked)
        self.assertEqual((turn["status"], turn["narration"].split("\n")[0], self.model.calls), ("committed", "你沒有受傷，現在不用喝。回復藥水（剩 3 瓶）還在。", []))
        begun = self.play_turn(a, "攻擊石蟹")
        self.assertIn("護具：皮外套\n", begun["narration"])
        self.assertEqual(begun["suggestions"], self.MOVES)
        for line, code in (("喝回復藥水", "fight_unhurt"), ("唱歌", "fight_move")):
            self.assert_error(self.act(a, line), 422, code)
        self.play_turn(a, "攻擊")
        before = self.me(a)
        sent = self.wait_turn(a, self.act(a, before["fight"]["moves"][-1], cid)[3]["turn"]["id"])
        self.assertIn("你喝了回復藥水，回復 ", sent["narration"])
        self.assertFalse({"trade", "no_trade"} & set(sent))
        after = self.me(a)
        self.assertEqual((after["bag"]["items"][-1], after["fight"]["moves"], sent["suggestions"], sent["state"]["fight"]),
                         ({"name": "回復藥水", "count": 2, "unit": "瓶", "about": "很難喝"}, [*self.MOVES, "喝回復藥水（剩 2 瓶）"], after["fight"]["moves"], after["fight"]))
        for _ in range(2):
            self.assertEqual(self.act(a, before["fight"]["moves"][-1], cid)[3]["turn"]["id"], sent["id"])
        self.service.delete_actions(a.player_id)
        self.assert_error(self.act(a, before["fight"]["moves"][-1], cid), 409, "turn_gone")
        self.restart()
        self.assert_error(self.act(a, before["fight"]["moves"][-1], cid), 409, "turn_gone")
        self.assertEqual(self.me(a), {**after, "active_turn": None})
        for left in (1, 0):
            self.play_turn(a, "喝回復藥水")
            self.assertEqual(self.things(a), (400, {"皮外套": 1, **({"回復藥水": left} if left else {})}))
        self.assertEqual(self.me(a)["fight"]["moves"], self.MOVES)
        self.assert_error(self.act(a, "喝回復藥水"), 422, "fight_no_drink")
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "新人", "appearance": ""})[0], 201)
        self.assertEqual((self.things(a), "fight" in self.me(a)), ((400, {"皮外套": 1, "回復藥水": 3}), False))

    def test_a_round_that_was_cancelled_or_not_written_drank_nothing(self):
        self.geared()
        self.start()
        a = self.player("1001", "阿石")
        self.model.scripts["！！！"] = (None, {"narration": "你喘了口氣。石蟹壓低身子，又張開大螯，晃了一下。"})
        self.play_turn(a, "攻擊石蟹！！！")
        while self.me(a)["fight"]["hp"] > 130:
            self.play_turn(a, "攻擊")
        before = self.me(a)
        with mock.patch.object(self.service.world.save, "write_player", side_effect=OSError(28, "no space")):
            self.assertEqual(self.wait_turn(a, self.act(a, "喝回復藥水")[3]["turn"]["id"])["status"], "voided")
        self.assertEqual({**self.me(a), "active_turn": None}, before)
        self.play_turn(a, "喝回復藥水")
        self.assertEqual(self.things(a)[1]["回復藥水"], 2)

    TOOL = ROOT / "server/keep_bags.py"

    def tool(self, what: str, data: Path, ok: bool = True) -> str:
        ran = subprocess.run([sys.executable, str(self.TOOL), what, str(data)], capture_output=True,
                             env={**os.environ, "PYTHONIOENCODING": "utf-8"}, encoding="utf-8")
        self.assertEqual(ran.returncode == 0, ok, ran.stderr)
        return ran.stdout + ran.stderr

    @staticmethod
    def saved(data: Path) -> dict:
        world = data / "play" / "world"
        return {path.name: json.loads(path.read_text("utf-8")) for path in (*world.glob("players/*.json"), world / "world.json")}

    def test_rolling_back_to_a_server_that_already_has_fights(self):
        self.geared()
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        for line in ("攻擊石蟹", "攻擊", "喝回復藥水", "防守"):
            self.play_turn(a, line)
        self.stopper()
        data = self.base / "data"
        expected = self.saved(data)
        player = expected[f"{a.player_id}.json"]
        for state in (player, player["previous"]):
            state["living"]["fight"].pop("drink_at")
        for _ in range(2):
            self.tool("before-wait", data)
            self.assertEqual(self.saved(data), expected)

    def test_the_way_back_takes_out_what_an_older_server_does_not_know_and_nothing_else(self):
        """What README tells to run, whatever moment the server was stopped in; and `back` puts every bag and shelf where it was."""
        self.start(fight_texts_per_minute=0)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        data, copy = self.base / "data", self.base / "copy"
        self.play_turn(b, "#look 看看海。")
        for line in ("#sword 我買短劍。", "攻擊石蟹", "攻擊", "重擊"):
            self.play_turn(a, line)
            shutil.rmtree(copy, ignore_errors=True)
            shutil.copytree(data / "play", copy / "play", ignore=shutil.ignore_patterns("server.lock", ".lock"))
            new = self.saved(data)
            self.assertIn("收好 2 個人", self.tool("aside", copy))
            old, kept = self.saved(copy), (copy / "play/kept-bags.json").read_text("utf-8")
            if os.name == "posix":
                self.assertEqual((copy / "play/kept-bags.json").stat().st_mode & 0o777, 0o600)
            self.assertIn('"stock"', json.dumps(new["world.json"]))
            for name, doc in old.items():
                for word in ('"bag"', '"stock"', '"fight"', '"round"', '"living": {}'):
                    self.assertNotIn(word, json.dumps(doc), (line, name))
                self.assertEqual({k: v for k, v in doc.items() if k not in ("living", "zones", "previous")},
                                 {k: v for k, v in new[name].items() if k not in ("living", "zones", "previous")})
            self.tool("aside", copy)                                         # (and once more it finds nothing to do, and loses nothing)
            self.assertEqual((self.saved(copy), (copy / "play/kept-bags.json").read_text("utf-8")), (old, kept))
            self.assertIn("還給 2 個人", self.tool("back", copy))
            self.assertFalse((copy / "play/kept-bags.json").exists())
            for name, doc in self.saved(copy).items():
                for mine, was in ((doc, new[name]), (doc.get("previous") or {}, new[name].get("previous") or {})):
                    without = {key: value for key, value in was.get("living", {}).items() if key != "fight"}
                    self.assertEqual(mine.get("living", {}), without, (line, name))
            self.assertIn("沒有收著的帳", self.tool("back", copy))

    def test_only_the_server_may_finish_a_pack_change_before_a_downgrade(self):
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#sword 我買短劍。")
        self.play_turn(a, "攻擊石蟹")
        data, world = self.base / "data", self.service.world
        # The last world write succeeded, but the server never got to change_is_over.
        payload = world.save.keep_before_change([world.players[a.player_id]], world.pack_lock, world._world_json())
        world.save.write_world_bytes(payload)
        self.stopper()
        record = data / "play/world/pack-change/.change"
        self.assertTrue(record.is_file())

        def snapshot():
            return {path: path.read_bytes() for path in data.rglob("*") if path.is_file()}

        before = snapshot()
        for action in ("aside", "aside-79d87bf", "before-wait", "back"):
            with self.subTest(action):
                self.assertRegex(self.tool(action, data, ok=False), "pack-change.*復原")
                self.assertEqual(snapshot(), before)
        tool = self.loaded()
        with self.assertRaisesRegex(SystemExit, "復原"):
            tool.Data(data)
        self.start(fight_texts_per_minute=0)                  # the refusal released the lock
        self.assertFalse(record.exists())
        self.assertEqual(self.things(a)[0], 300)
        self.stopper()
        self.tool("aside-79d87bf", data)
        self.tool("back", data)
        self.start(fight_texts_per_minute=0)
        self.assertEqual(self.things(a)[0], 300)
        self.assertNotIn("fight", self.me(a))

    def test_interrupted_fight_requires_the_world_commit_before_keeping_a_mark(self):
        for rel in self.COUNTED[:2]:
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.clock[0] = time.time()
        self.start(fight_texts_per_minute=0)
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        data = self.base / "data"
        path = data / f"play/turns/{a.player_id}.json"
        snapshots, write = [], self.service._write_turns

        def capture(pid):
            write(pid)
            if pid == a.player_id:
                snapshots.append(path.read_bytes())

        with mock.patch.object(self.service, "_write_turns", capture):
            turn = self.wait_turn(a, self.act(a, "攻擊石蟹", cid)[3]["turn"]["id"])
            self.assertTrue(turn["state"]["fight"])
        self.stopper()
        # Keep the committed world, but lose the final turn write.
        saved = next(raw for raw in snapshots if json.loads(raw)["turns"] and
                     (json.loads(raw)["turns"][-1].get("commit_state") or {}).get("fight"))
        doc = json.loads(saved)
        self.assertNotIn("sent", doc)
        self.assertIsNone(doc["turns"][-1]["state"])
        world = json.loads((data / "play/world/world.json").read_bytes())
        self.assertEqual(doc["turns"][-1]["commit_mark"], world["commits"][a.player_id])
        other = shutil.copytree(data, self.base / "not-committed")
        doc["turns"][-1]["commit_mark"] = "different"
        (other / path.relative_to(data)).write_text(json.dumps(doc), "utf-8")
        self.tool("aside", other)
        self.assertFalse((other / "play/kept-bags.json").exists())

        path.write_bytes(saved)
        self.tool("aside", data)
        self.assertTrue((data / "play/kept-bags.json").exists())
        self.tool("aside", data)
        path.write_text(json.dumps({"player_id": a.player_id, "seq": doc["seq"], "turns": []}), "utf-8")
        self.tool("back", data)
        self.start(fight_texts_per_minute=0)
        self.assert_error(self.act(a, "攻擊石蟹", cid), 409, "turn_gone")

    def test_fight_record_alone_survives_ordinary_aside_before_any_mark_exists(self):
        for rel in self.COUNTED[:2]:
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.clock[0] = time.time()
        self.start(fight_texts_per_minute=0)
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        turn = self.wait_turn(a, self.act(a, "攻擊石蟹", cid)[3]["turn"]["id"])
        self.assertTrue(turn["state"]["fight"])
        self.stopper()
        data = self.base / "data"
        path = data / f"play/turns/{a.player_id}.json"
        doc = json.loads(path.read_text("utf-8"))
        self.assertNotIn("sent", doc)
        self.tool("aside", data)
        kept = data / "play/kept-bags.json"
        self.assertTrue(kept.exists())
        self.tool("aside", data)
        doc["turns"] = []       # The old version no longer has the original turn.
        path.write_text(json.dumps(doc), "utf-8")
        self.tool("back", data)
        self.start(fight_texts_per_minute=0)
        self.assertNotIn("bag", self.me(a))
        self.assertNotIn("fight", self.me(a))
        self.assert_error(self.act(a, "攻擊石蟹", cid), 409, "turn_gone")

    def test_fight_marks_without_a_bag_survive_an_older_turn_file(self):
        for rel in self.COUNTED[:2]:
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.clock[0] = time.time()
        self.start(fight_texts_per_minute=0)
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        self.assertNotIn("bag", self.me(a))
        self.wait_turn(a, self.act(a, "攻擊石蟹", cid)[3]["turn"]["id"])
        self.service.delete_actions(a.player_id)
        self.assert_error(self.act(a, "攻擊石蟹", cid), 409, "turn_gone")
        self.stopper()
        data = self.base / "data"
        path = data / f"play/turns/{a.player_id}.json"
        marks = json.loads(path.read_text("utf-8"))["sent"]
        original = shutil.copytree(data, self.base / "original")
        for action in ("aside", "aside-79d87bf"):
            with self.subTest(action):
                self.tool(action, data)
                kept = data / "play/kept-bags.json"
                saved = kept.read_bytes()
                self.assertEqual(json.loads(saved)["players"][a.player_id]["sent"], marks)
                self.tool(action, data)
                self.assertEqual(kept.read_bytes(), saved)
                doc = json.loads(path.read_text("utf-8"))
                del doc["sent"]                              # the old server drops marks when it writes
                path.write_text(json.dumps(doc), "utf-8")
                newer = self.older(self.COUNTED[2])
                self.assertEqual(self.play_turn(a, "#look 看看海。")["status"], "committed")
                newer()
                old = json.loads(path.read_text("utf-8"))
                self.assertNotIn("sent", old)
                self.tool("back", data)
                self.assertEqual(json.loads(path.read_text("utf-8")), {**old, "sent": marks})
                self.start(fight_texts_per_minute=0)
                self.assertNotIn("bag", self.me(a))
                self.assertNotIn("fight", self.me(a))
                self.assert_error(self.act(a, "攻擊石蟹", cid), 409, "turn_gone")
                self.stopper()
                shutil.rmtree(data)
                shutil.copytree(original, data)

    def test_before_living_keeps_the_whole_layer_even_for_a_player_without_a_bag(self):
        self.start(fight_texts_per_minute=0)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        for player in (a, b):
            self.play_turn(player, "#sword 我買短劍。")
            self.play_turn(player, "攻擊石蟹")
        self.stopper()
        data = self.base / "data"
        world = data / "play/world/world.json"
        layer = json.loads(world.read_text("utf-8"))
        layer["living"]["zone-a"]["weather_days"] = {"1": "clear"}
        world.write_text(json.dumps(layer), "utf-8")
        expected = {}
        for who in (a, b):
            path = world.parent / f"players/{who.player_id}.json"
            doc = json.loads(path.read_text("utf-8"))
            for i, state in enumerate((doc, doc["previous"])):
                living = state.setdefault("living", {})
                if who is b:
                    living.pop("bag", None)
                living["heard"] = {"zone-a": 2 - i}
                expected[who.player_id, i] = {k: v for k, v in living.items() if k != "fight"}
            path.write_text(json.dumps(doc), "utf-8")
        self.tool("aside-79d87bf", data)
        kept = data / "play/kept-bags.json"
        saved = kept.read_bytes()
        self.tool("aside-79d87bf", data)
        self.assertEqual(kept.read_bytes(), saved)
        for doc in self.saved(data).values():
            self.assertNotIn("living", doc)
            self.assertNotIn("living", doc.get("previous") or {})
            self.assertNotIn('"round"', json.dumps(doc))
        # A turn in the old build replaces previous with the formerly current state.
        path = world.parent / f"players/{a.player_id}.json"
        old = json.loads(path.read_text("utf-8"))
        old["previous"] = {**old, "previous": None}
        old["commit"] = "later"
        old["turns"] += 1
        path.write_text(json.dumps(old), "utf-8")
        self.tool("back", data)
        self.assertEqual(json.loads(world.read_text("utf-8")), layer)
        for who in (a, b):
            doc = json.loads((world.parent / f"players/{who.player_id}.json").read_text("utf-8"))
            self.assertEqual(doc["living"], expected[who.player_id, 0])
            self.assertEqual(doc["previous"]["living"], expected[who.player_id, 0 if who is a else 1])
        self.assertEqual(json.loads(path.read_text("utf-8"))["turns"], old["turns"])

    def test_bad_turns_never_cost_the_marks_or_archive_the_only_copy(self):
        self.clock[0] = time.time()
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#oil 我買燈油。")
        self.stopper()
        data = self.base / "data"
        path, kept = data / f"play/turns/{a.player_id}.json", data / "play/kept-bags.json"
        original = json.loads(path.read_text("utf-8"))
        broken = ["{", json.dumps({**original, "sent": {"1": "short"}}),
                  json.dumps({**original, "turns": [{**original["turns"][0], "created_at": None}]})]
        for action in ("aside", "back"):
            before = self.saved(data)
            held = kept.read_bytes() if kept.exists() else None
            for bad in broken:
                path.write_text(bad, "utf-8")
                self.assertIn(path.name, self.tool(action, data, ok=False))
                self.assertEqual(self.saved(data), before)
                self.assertEqual(kept.read_bytes() if kept.exists() else None, held)
                self.assertFalse(list(kept.parent.glob("kept-bags-*.json")))
            path.write_text(json.dumps(original if action == "aside" else {"seq": 1, "turns": []}), "utf-8")
            if action == "back":
                missing = json.loads(held)
                missing["players"][a.player_id]["sent"] = None
                kept.write_text(json.dumps(missing), "utf-8")
                self.assertIn("sent", self.tool(action, data, ok=False))
                self.assertEqual(self.saved(data), before)
                self.assertEqual(json.loads(kept.read_text("utf-8")), missing)
                kept.write_bytes(held)
            self.tool(action, data)
        marks = json.loads(path.read_text("utf-8"))["sent"]
        self.assertTrue(play.play_sent.holds(marks, original["turns"][0]["client_turn_id"], self.clock[0]))
        self.assertFalse(kept.exists())

    def test_a_stop_halfway_a_turn_that_never_committed_and_a_bag_that_is_there(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        for player in (a, b):
            self.play_turn(player, "#oil 我買燈油。")
        self.play_turn(a, "#sword 我買短劍。")
        self.stopper()
        data, world = self.base / "data", self.base / "data/play/world"
        mine, his, layer = world / f"players/{a.player_id}.json", world / f"players/{b.player_id}.json", world / "world.json"
        whole = {path: path.read_text("utf-8") for path in (mine, his, layer)}

        def kept() -> dict:
            return {pid: some["bag"]["money"] for pid, some in json.loads((data / "play/kept-bags.json").read_text("utf-8"))["players"].items()}
        self.tool("aside", data)
        his.write_text(whole[his], "utf-8")                                  # (stopped after the first file: his is still to be cleaned, or hers)
        self.tool("aside", data)
        self.assertEqual(kept(), {a.player_id: 280, b.player_id: 380})
        his.write_text(whole[his].replace('"money": 380', '"money": 7'), "utf-8")
        self.assertIn("還給 1 個人、已經有帳，沒有動 1 個人", self.tool("back", data))
        self.assertEqual([json.loads(path.read_text("utf-8"))["living"]["bag"]["money"] for path in (mine, his)], [280, 7])
        state, all_ = json.loads(whole[mine]), json.loads(whole[layer])      # the world was never written: a server goes back to the turn before
        for path, text in whole.items():
            path.write_text(text, "utf-8")
        all_["commits"][a.player_id] = state["previous"]["commit"]
        layer.write_text(json.dumps(all_, ensure_ascii=False), "utf-8")
        self.tool("aside", data)
        self.assertEqual(kept()[a.player_id], 380)

    def test_what_was_put_by_is_there_again_and_a_start_that_forgot_it_is_refused(self):
        self.start(fight_texts_per_minute=0)
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿海")
        self.play_turn(a, "#sword 我買短劍。")
        self.play_turn(b, "#oil 我買燈油。")
        self.play_turn(c, "#oil 我買燈油。")
        had, data = self.things(a), self.base / "data"
        self.assertIn("伺服器還開著", self.tool("aside", data, ok=False))
        self.stopper()
        self.tool("aside", data)
        for rel in ("items.yaml", "zones/zone-a/trades.yaml", "zones/zone-a/foes.json"):            # (as an older server has it: a pack that counts nothing)
            (self.pack / rel).rename(self.pack / (rel + ".by"))
        kept, manifest = data / "play/kept-bags.json", self.pack / "world-pack.yaml"
        counted = manifest.read_text("utf-8")
        manifest.write_text(self.plain, "utf-8")
        shutil.move(kept, self.base / "by.json")                              # (one that knows nothing of the file does not look for it)
        self.accept = True
        self.start()
        self.assertNotIn("bag", self.me(a))
        self.assertEqual(self.play_turn(a, "我看看海。")["status"], "committed")
        self.clock[0] += 60
        self.admin("reset", player=c.player_id)
        c = self.player("1003", "阿海")
        self.stopper()
        shutil.move(self.base / "by.json", kept)
        manifest.write_text(counted, "utf-8")
        for rel in ("items.yaml", "zones/zone-a/trades.yaml", "zones/zone-a/foes.json"):
            (self.pack / (rel + ".by")).rename(self.pack / rel)
        with self.assertRaisesRegex(Exception, "keep_bags.py back"):
            self.start()
        said = self.tool("back", data)
        self.assertIn("還給 2 個人", said)
        self.assertIn("重置過角色，不給 1 個人", said)
        self.start(fight_texts_per_minute=0)
        self.assertEqual((self.things(a), self.things(b), self.things(c)), (had, (380, {"燈油": 2}), (400, {"燈油": 1})))
        self.assertEqual(self.service.world.layer.living["zone-a"]["stock"]["buy_sword"]["sold"], 1)
        self.assertEqual(self.play_turn(a, "#oil 我買燈油。")["trade"]["got"], "燈油 1 瓶")

    def older(self, *files: str):
        """The pack as an older server has it, without `files`, and a start on it; what is returned puts the pack back."""
        manifest = self.pack / "world-pack.yaml"
        counted, look = manifest.read_text("utf-8"), self.model.scripts["#look"]
        for rel in files:
            (self.pack / rel).rename(self.pack / (rel + ".by"))
        manifest.write_text(self.plain, "utf-8")
        self.model.scripts["#look"] = (plan("看看"), scene("海風吹過堤面，遠處傳來水聲。"))
        kept, by = self.base / "data/play/kept-bags.json", self.base / "by.json"
        shutil.move(kept, by)                                                 # (one that knows nothing of the file does not look for it)
        self.accept = True
        self.start()

        def newer():
            self.stopper()
            shutil.move(by, kept)
            manifest.write_text(counted, "utf-8")
            self.model.scripts["#look"] = look
            for rel in files:
                (self.pack / (rel + ".by")).rename(self.pack / rel)
        return newer

    COUNTED = ("items.yaml", "zones/zone-a/trades.yaml", "zones/zone-a/foes.json")

    def test_what_was_paid_before_the_way_back_is_not_paid_again_after_it(self):
        """Sent again within the day, whether its record was deleted before it or by the older server, which writes no mark of either."""
        self.clock[0] = time.time()              # keep_bags checks the marks against wall time
        self.start(fight_texts_per_minute=0)
        a, b, first, second, his = self.player("1001", "阿石"), self.player("1002", "小滿"), *(str(uuid.uuid4()) for _ in range(3))
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", first)[3]["turn"]["id"])
        self.service.delete_actions(a.player_id)
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", second)[3]["turn"]["id"])
        self.wait_turn(b, self.act(b, "#oil 我買燈油。", his)[3]["turn"]["id"])
        self.stopper()
        data, turns = self.base / "data", {who: self.base / f"data/play/turns/{who.player_id}.json" for who in (a, b)}
        self.tool("aside", data)
        kept = json.loads((data / "play/kept-bags.json").read_text("utf-8"))["players"]
        for who, sent in ((a, (first, second)), (b, (his,))):                 # the very marks the server keeps, and no id
            self.assertEqual(kept[who.player_id]["sent"], play.play_sent.with_turns({}, [(cid, self.clock[0]) for cid in sent], self.clock[0]))
            self.assertNotIn(sent[0], json.dumps(kept))
        for path in turns.values():
            path.write_text(json.dumps({key: value for key, value in json.loads(path.read_text("utf-8")).items() if key != "sent"}), "utf-8")
        newer = self.older(*self.COUNTED)
        self.service.delete_actions(a.player_id)
        for who in (a, b):
            with mock.patch.object(play, "TURN_RECORDS_KEPT", 1):
                self.play_turn(who, "#look 看看海。")
        newer()
        for path in turns.values():
            self.assertNotIn("sent", json.loads(path.read_text("utf-8")))
        kept = (data / "play/kept-bags.json").read_bytes()
        self.tool("back", data)
        away = [path for path in (data / "play").glob("kept-bags-*.json")]
        self.assertEqual([path.read_bytes() for path in away], [kept])
        if os.name == "posix":
            self.assertEqual(away[0].stat().st_mode & 0o777, 0o600)
        self.assertRegex(away[0].name, r"\Akept-bags-\d{8}-\d{6}-[0-9a-f]{8}\.json\Z")
        after = {path: path.read_bytes() for path in turns.values()}
        (data / "play/kept-bags.json").write_bytes(kept)                      # (stopped before the file went: run again)
        self.tool("back", data)
        self.assertEqual({path: path.read_bytes() for path in turns.values()}, after)
        self.assertEqual(len(list((data / "play").glob("kept-bags-*.json"))), 2)                 # (no one takes the place of another)
        self.start(fight_texts_per_minute=0)
        for who, sent, money in ((a, first, 360), (a, second, 360), (b, his, 380)):
            self.assert_error(self.act(who, "#oil 我買燈油。", sent), 409, "turn_gone")
            self.assertEqual(self.things(who)[0], money)
        self.assertEqual(self.play_turn(a, "#oil 我買燈油。")["trade"]["got"], "燈油 1 瓶")

    def test_the_shelves_come_back_though_everybody_was_reset(self):
        """While the older server ran, or before: what was sold stays sold, and the newer one starts."""
        for before in (False, True):
            with self.subTest(before=before):
                self.setUp()
                self.start(fight_texts_per_minute=0)
                a = self.player("1001", "阿石")
                self.assertEqual(self.play_turn(a, "#lamp 我買燈。")["trade"]["got"], "貝殼燈 1 盞")
                if before:
                    self.service.reset_character(a.player_id)
                self.stopper()
                self.assertIn(f"收好 {int(not before)} 個人", self.tool("aside", self.base / "data"))
                newer = self.older(*self.COUNTED)
                if not before:
                    self.service.reset_character(a.player_id)
                self.assertEqual(list((self.base / "data/play/world/players").glob("*.json")), [])
                newer()
                self.assertIn("還給 0 個人" + ("" if before else "、重置過角色，不給 1 個人"), self.tool("back", self.base / "data"))
                self.start(fight_texts_per_minute=0)
                self.assertNotIn("trade", self.play_turn(self.player("1002", "小滿"), "#lamp 我買燈。"))       # (there was one)

    def test_where_nobody_can_list_the_players_nothing_is_changed(self):
        """Not one of them is taken for a player who was reset."""
        self.start(fight_texts_per_minute=0)
        self.play_turn(self.player("1001", "阿石"), "#oil 我買燈油。")
        self.stopper()
        tool, data = self.loaded(), self.base / "data"
        players, real = data / "play/world/players", os.listdir

        def refused(path):
            if Path(path) == players:
                raise PermissionError(13, "Permission denied")
            return real(path)
        for what in ("aside", "back"):
            saved = {path: path.read_bytes() for path in (data / "play").rglob("*") if path.is_file()}
            with mock.patch.object(tool.os, "listdir", refused), self.assertRaisesRegex(SystemExit, "列不出來"):
                getattr(tool, what)(tool.Data(data))
            players.rename(players.with_name("gone"))
            self.assertIn("列不出來", self.tool(what, data, ok=False))
            players.with_name("gone").rename(players)
            self.assertEqual({path: path.read_bytes() for path in (data / "play").rglob("*") if path.is_file()}, saved)
            self.tool(what, data)
        if os.name == "posix" and os.geteuid():                              # (and as the system says it)
            self.tool("aside", data)
            players.chmod(0o300)
            self.addCleanup(players.chmod, 0o700)
            self.assertIn("列不出來", self.tool("back", data, ok=False))
            players.chmod(0o700)
            self.assertIn("還給 1 個人", self.tool("back", data))

    def test_only_what_may_be_sent_again_still_is_put_by(self):
        self.start(fight_texts_per_minute=0)
        a, ids = self.player("1001", "阿石"), [str(uuid.uuid4()) for _ in range(3)]
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", ids[0])[3]["turn"]["id"])
        self.stopper()
        path, now = self.base / f"data/play/turns/{a.player_id}.json", time.time()
        doc = json.loads(path.read_text("utf-8"))
        ages = (0, 86400 + 3600 + 1, 10 * 86400)
        doc["turns"] = [{**doc["turns"][0], "client_turn_id": cid, "created_at": now - age} for cid, age in zip(ids, ages)]
        doc["sent"] = play.play_sent.with_turns({}, [(ids[2], now - ages[2])], now - ages[2])
        path.write_text(json.dumps(doc), "utf-8")
        self.tool("aside", self.base / "data")
        kept = json.loads((self.base / "data/play/kept-bags.json").read_text("utf-8"))["players"][a.player_id]["sent"]
        self.assertEqual(kept, play.play_sent.with_turns({}, [(ids[0], now)], now))

    def loaded(self):
        spec = importlib.util.spec_from_file_location("keep_bags", self.TOOL)
        tool = importlib.util.module_from_spec(spec)
        with mock.patch.object(sys, "dont_write_bytecode", True):
            spec.loader.exec_module(tool)
        return tool

    def test_nothing_is_touched_while_a_server_runs_on_windows_either_or_where_nobody_can_tell(self):
        self.start()
        self.play_turn(self.player("1001", "阿石"), "#oil 我買燈油。")
        self.stopper()
        tool, data, locks = self.loaded(), self.base / "data", []
        saved = {path: path.read_bytes() for path in (data / "play").rglob("*") if path.is_file()}

        def locking(fd, mode, n):
            locks.append((mode, n, os.lseek(fd, 0, os.SEEK_CUR), os.path.samestat(os.fstat(fd), os.stat(data / "play/server.lock"))))
            if held:
                raise PermissionError(13, "Permission denied")
        for msvcrt, held, said in ((types.SimpleNamespace(LK_NBLCK=2, locking=locking), True, "伺服器還開著"), (None, False, "查不出伺服器停了沒有")):
            with self.subTest(said), mock.patch.dict(sys.modules, {"fcntl": None, "msvcrt": msvcrt}), self.assertRaisesRegex(SystemExit, said):
                tool.Data(data)
            self.assertEqual({path: path.read_bytes() for path in (data / "play").rglob("*") if path.is_file()}, saved)
        held = False
        with mock.patch.dict(sys.modules, {"fcntl": None, "msvcrt": types.SimpleNamespace(LK_NBLCK=2, locking=locking)}):
            tool.Data(data).held.close()
        self.assertEqual(locks, [(2, 1, 0, True)] * 2)                        # (the byte a server holds: `hold_server_lock`)

    def test_a_file_is_the_old_one_or_the_new_one_and_nothing_is_written_through_a_link(self):
        tool, path, other = self.loaded(), self.base / "some.json", self.base / "other"
        path.write_text("{}", "utf-8")
        other.write_text("mine", "utf-8")
        synced, real = [], os.fsync
        with mock.patch.object(tool.os, "fsync", lambda fd: (synced.append(stat.S_ISDIR(os.fstat(fd).st_mode)), real(fd))[1]):
            tool._write(path, {"a": 1}, 0o640)
        self.assertEqual((json.loads(path.read_text("utf-8")), synced[0]), ({"a": 1}, False))
        if os.name == "posix":
            self.assertEqual((synced, path.stat().st_mode & 0o777), ([False, True], 0o640))         # the file, and then the name it has
        with mock.patch.object(tool.os, "urandom", lambda n: b"\0" * n), contextlib.suppress(OSError, NotImplementedError):
            (self.base / f".seed-save-{'00' * 6}.tmp").symlink_to(other)
            with self.assertRaises(FileExistsError):
                tool._write(path, {"a": 2}, 0o600)
        self.assertEqual((json.loads(path.read_text("utf-8")), other.read_text("utf-8")), ({"a": 1}, "mine"))
        before = set(self.base.iterdir())
        with mock.patch.object(tool.os, "replace", side_effect=OSError(28, "no space")), self.assertRaises(OSError):
            tool._write(path, {"a": 3}, 0o600)
        self.assertEqual((json.loads(path.read_text("utf-8")), set(self.base.iterdir())), ({"a": 1}, before))


if __name__ == "__main__":
    unittest.main()
