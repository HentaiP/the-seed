#!/usr/bin/env python3
"""What a player has, as the play API tells it: `/me.bag`, what changed hands in a turn (`trade`), and that neither is ahead of the turns
the player was told, whatever stops or is sent again.

    python server/seed-server/tests/test_play_bag.py
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import plan, scene  # noqa: E402
from test_play_living import LivingCase  # noqa: E402

from theseed.fs.saves import SaveRoot  # noqa: E402
from theseed_server import play, play_sent  # noqa: E402

KEEPER = "老船家"
ITEMS = {"lamp": {"name": "貝殼燈", "unit": "盞", "most": 1, "about": "燈罩缺了一角"}, "oil": {"name": "燈油", "unit": "瓶"}}
TRADES = [{"id": "buy_lamp", "name": "買貝殼燈", "npc": "npc-harbor-keeper", "trigger": "玩家說定要買這盞燈", "gives": {"money": 300}, "gets": {"lamp": 1}, "stock": 1},
          {"id": "buy_oil", "name": "買燈油", "npc": "npc-harbor-keeper", "trigger": "玩家說定要買一瓶燈油", "gives": {"money": 20}, "gets": {"oil": 1}},
          {"id": "sell_lamp", "name": "賣貝殼燈", "npc": "npc-harbor-keeper", "trigger": "玩家把燈賣給老船家", "gives": {"lamp": 1}, "gets": {"money": 100}}]
NEW = {"money": 400, "currency": "Shell", "items": [{"name": "燈油", "count": 1, "unit": "瓶", "about": ""}]}
PAID = {"gave": "20 Shell", "got": "燈油 1 瓶"}


def dealt(trade: str) -> tuple:
    return {**plan("做買賣", [KEEPER]), "trade": [trade]}, scene("老船家收了錢，把東西遞給你。", [KEEPER])


class BagCase(LivingCase):
    def setUp(self):
        super().setUp()
        (self.pack / "items.yaml").write_text(json.dumps({"schema": "the-seed/items/v1", "items": ITEMS}, ensure_ascii=False), "utf-8")
        (self.pack / "zones/zone-a/trades.yaml").write_text(json.dumps({"schema": "the-seed/trades/v1", "trades": TRADES}, ensure_ascii=False), "utf-8")
        manifest = self.pack / "world-pack.yaml"
        self.plain = manifest.read_text("utf-8")
        manifest.write_text(self.plain + "\nnewcomer: {carries: {money: 400, oil: 1}}\n", "utf-8")
        self.model.scripts.update({"#oil": dealt("buy_oil"), "#lamp": dealt("buy_lamp"),
                                   "#sell": dealt("sell_lamp"), "#look": ({**plan("看看"), "trade": []}, scene("海風吹過堤面，遠處傳來水聲。"))})

    def me(self, client) -> dict:
        status, _, _, body = client.call("GET", "/play/v1/me")
        self.assertEqual(status, 200, body)
        return body["me"]

    def money(self, client) -> int:
        return self.me(client)["bag"]["money"]


class BagTests(BagCase):
    def test_me_does_not_wait_for_the_world_writer(self):
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        views = []
        reader = threading.Thread(target=lambda: views.append(service.me_view(a.player_id)["me"]))
        # The writer may need the service lock next. Release it even on a regression so teardown can finish.
        with service.world._state_lock:
            reader.start()
            reader.join(5)
            waited = reader.is_alive()
        reader.join(5)
        self.assertFalse(waited, "reading /me waited for the world writer")
        self.assertEqual(views[0]["bag"], NEW)
        self.assertEqual(self.play_turn(a, "#oil 我買燈油。")["trade"], PAID)
        self.assertEqual(self.money(a), 380)

    def test_what_a_player_has_and_what_changed_hands(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.me(a)["bag"], NEW)
        turn = self.play_turn(a, "#oil 我買燈油。")
        self.assertEqual((turn["status"], turn["trade"]), ("committed", PAID))
        self.assertNotIn("bag", turn["state"])
        self.assertEqual(self.me(a)["bag"], {**NEW, "money": 380, "items": [{**NEW["items"][0], "count": 2}]})
        self.assertEqual(self.me(b)["bag"], NEW)
        committed = self.events(a, f"/play/v1/turns/{turn['id']}/events")[2][-1]
        self.assertEqual((committed["event"], committed["data"]["trade"]), ("committed", PAID))
        self.assertNotIn("trade", self.play_turn(a, "#look 看看海。"))
        self.assertNotIn("buy_oil", json.dumps(self.me(a), ensure_ascii=False))                # (an id is nobody's to read)
        self.restart()
        self.assertEqual((self.money(a), a.call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]["trade"]), (380, PAID))

    def test_a_world_that_counts_nothing_says_nothing(self):
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.model.scripts["#look"] = (plan("看看"), scene("海風吹過堤面，遠處傳來水聲。"))
        self.start()
        a = self.player("1001", "阿石")
        self.assertNotIn("trade", self.play_turn(a, "#look 看看海。"))
        self.assertNotIn("bag", self.me(a))
        self.assertNotIn("bag", (self.base / f"data/play/world/players/{a.player_id}.json").read_text("utf-8"))
        with mock.patch.object(play, "TURN_RECORDS_KEPT", 1):
            self.play_turn(a, "#look 看看海。")
        self.assertNotIn("sent", self.turn_file(a))                                            # (its files are what they always were)

    def test_the_same_turn_sent_again_is_paid_once(self):
        self.start()
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        first = self.act(a, "#oil 我買燈油。", cid)[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, first)["trade"], PAID)
        for _ in range(3):
            status, _, _, body = self.act(a, "#oil 我買燈油。", cid)
            self.assertEqual((status, body["turn"]["id"], body["turn"]["trade"]), (200, first, PAID))
        self.restart()
        self.assertEqual(self.act(a, "#oil 我買燈油。", cid)[3]["turn"]["id"], first)
        self.assertEqual(self.money(a), 380)

    def turn_file(self, a) -> dict:
        return json.loads((self.base / f"data/play/turns/{a.player_id}.json").read_text("utf-8"))

    def test_one_whose_record_went_for_room_is_not_made_again(self):
        """Whatever became of it: bought, only looked, or void."""
        self.start()
        a, bought, looked, void = self.player("1001", "阿石"), *(str(uuid.uuid4()) for _ in range(3))
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", bought)[3]["turn"]["id"])
        self.wait_turn(a, self.act(a, "#look 看看海。", looked)[3]["turn"]["id"])
        real = SaveRoot.write_atomic

        def full(root, rel, data, *args, **kw):
            if rel == "world.json":
                raise OSError(28, "no space")
            return real(root, rel, data, *args, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", full):
            self.assertEqual(self.wait_turn(a, self.act(a, "#oil 我買燈油。", void)[3]["turn"]["id"])["status"], "voided")
        self.assertNotIn("sent", self.turn_file(a))                                            # (the records say it)
        with mock.patch.object(play, "TURN_RECORDS_KEPT", 1):
            self.play_turn(a, "#look 看看海。")
        kept = self.turn_file(a)["sent"]
        self.assertEqual(sum(map(len, kept.values())), 3 * play_sent.MARK_CHARS)
        for text in (bought, looked, void, bought[:8], "買", "oil", a.player_id):                    # a part of a hash, and the hour: nothing else
            self.assertNotIn(text, json.dumps(kept, ensure_ascii=False))
        for again in (False, True):
            if again:
                self.restart()
            for sent in (bought, bought.upper(), looked, void):
                for line in ("#oil 我買燈油。", "#look 看看海。"):
                    status, _, _, body = self.act(a, line, sent)
                    self.assertEqual((status, body["error"]["code"], body["error"]["message"]), (409, "turn_gone", "這一句已經處理過，紀錄已清掉。"), body)
            self.assertEqual(self.money(a), 380)
        self.assertEqual(self.play_turn(a, "#oil 我買燈油。")["trade"], PAID)

    def test_what_was_sent_is_known_for_a_day_whatever_is_deleted(self):
        self.start()
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", cid)[3]["turn"]["id"])
        self.play_turn(a, "#oil 我買燈油。")
        self.service.delete_actions(a.player_id)
        self.assertEqual(self.turn_file(a)["turns"], [])
        self.restart()
        self.assertEqual((self.act(a, "#oil 我買燈油。", cid)[3]["error"]["code"], self.money(a)), ("turn_gone", 360))
        now = self.service.now()
        self.service.sweep_retention(now)
        self.assertIn("sent", self.turn_file(a))
        with mock.patch.object(self.service, "now", lambda: now + play_sent.SECONDS + 3600):
            self.service.sweep_retention()
        self.assertNotIn("sent", self.turn_file(a))                                            # and gone after it
        self.play_turn(a, "#look 看看海。")
        self.service.delete_actions(a.player_id)
        self.assertIn("sent", self.turn_file(a))
        self.service.reset_character(a.player_id)
        self.assertNotIn("sent", self.turn_file(a))                                            # (another character, another bag)

    def test_what_was_paid_is_paid_once_though_the_pack_counts_nothing_for_a_while(self):
        """The pack without its items for a few turns, and with them again: whether the record went before that or meanwhile."""
        files = {rel: (self.pack / rel).read_text("utf-8") for rel in ("items.yaml", "zones/zone-a/trades.yaml", "world-pack.yaml")}
        self.start()
        a, before, meanwhile = self.player("1001", "阿石"), str(uuid.uuid4()), str(uuid.uuid4())
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", before)[3]["turn"]["id"])
        self.service.delete_actions(a.player_id)
        self.wait_turn(a, self.act(a, "#oil 我買燈油。", meanwhile)[3]["turn"]["id"])
        self.stopper()
        for rel in files:
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        look, self.model.scripts["#look"] = self.model.scripts["#look"], (plan("看看"), scene("海風吹過堤面，遠處傳來水聲。"))
        self.accept = True
        self.start()
        self.assertNotIn("bag", self.me(a))
        self.play_turn(a, "#look 看看海。")
        self.service.delete_actions(a.player_id)
        self.play_turn(a, "#look 看看海。")
        self.stopper()
        for rel, text in files.items():
            (self.pack / rel).write_text(text, "utf-8")
        self.model.scripts["#look"] = look
        self.start()
        for sent in (before, meanwhile):
            self.assertEqual((self.act(a, "#oil 我買燈油。", sent)[3].get("error", {}).get("code"), self.money(a)), ("turn_gone", 360))

    def test_none_is_forgotten_for_another_and_the_file_has_room(self):
        self.start()
        a, now = self.player("1001", "阿石"), self.service.now()
        self.play_turn(a, "#look 看看海。")
        ids = [(str(uuid.uuid4()), now - 80_000 + 4 * i) for i in range(play_sent.KEPT)]
        kept = play_sent.with_turns({}, ids, now)
        self.assertTrue(all(play_sent.holds(kept, cid, now) for cid, _ in ids[::997]))
        self.assertLess(len(json.dumps(kept)), 330 * 1024)
        self.assertLess(len(json.dumps(kept)) + play.TURN_FILE_BYTES // 2, play.TURN_FILE_BYTES)     # (beside the largest record there may be)
        self.service.sent[a.player_id] = kept
        status, _, headers, body = self.act(a, "#oil 我買燈油。")
        self.assertEqual((status, body["error"]["code"]), (429, "rate_limited"), body)
        self.assertEqual(self.act(a, "#oil 我買燈油。", ids[0][0])[3]["error"]["code"], "turn_gone")
        self.assertIsNone(play_sent.wait(kept, now + play_sent.wait(kept, now)))                    # (the oldest hour past, there is room)
        one = play_sent.with_turns({}, [ids[0], ids[0]], now)
        self.assertEqual(sum(map(len, one.values())), play_sent.MARK_CHARS)
        self.assertEqual([play_sent.is_one(bad) for bad in ({}, one, {"x": "a" * 16}, {"5": "a" * 15}, {"5": ""}, [], {"5": "!" * 16})], [True, True] + [False] * 5)

    def test_a_turn_about_dealing_that_made_no_trade_says_so(self):
        self.model.scripts["#none"] = ({**plan("想買燈", [KEEPER]), "trade": []}, scene("老船家收下錢數了數，把燈遞到你手上。", [KEEPER]))
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#none 我買燈。")
        self.assertEqual((turn["status"], turn["no_trade"], "trade" in turn, self.money(a)), ("committed", True, False, 400))
        committed = self.events(a, f"/play/v1/turns/{turn['id']}/events")[2][-1]
        self.assertIs(committed["data"]["no_trade"], True)
        for line in ("#look 看看海。", "#oil 我買燈油。"):
            self.assertNotIn("no_trade", self.play_turn(a, line))
        self.restart()
        self.assertIs(a.call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]["no_trade"], True)

    def test_what_was_made_up_is_said_once_as_the_count_begins(self):
        files = {rel: (self.pack / rel).read_text("utf-8") for rel in ("items.yaml", "zones/zone-a/trades.yaml", "world-pack.yaml")}
        for rel in files:
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.model.scripts["#take"] = (plan("點亮燈籠", [], ["lantern_lit"]), scene("燈籠亮了，暖光落在石階上。"))
        self.model.scripts["#look"] = (plan("看看"), scene("海風吹過堤面，遠處傳來水聲。"))
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#take 我點亮燈籠。")["state"]["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        self.stopper()
        for rel, text in files.items():
            (self.pack / rel).write_text(text, "utf-8")
        trades = [*TRADES, {"id": "lit", "name": "點亮的燈", "flag": "lantern_lit", "gets": {"lamp": 1}}, {"id": "back", "name": "把燈還回去", "npc": "npc-harbor-keeper", "trigger": "玩家把燈還給老船家", "gives": {"lamp": 1}}]
        (self.pack / "zones/zone-a/trades.yaml").write_text(json.dumps({"schema": "the-seed/trades/v1", "trades": trades}, ensure_ascii=False), "utf-8")
        self.model.scripts["#look"] = ({**plan("看看"), "trade": []}, scene("海風吹過堤面，遠處傳來水聲。"))
        self.accept = True
        self.start()
        self.assertEqual([item["name"] for item in self.me(a)["bag"]["items"]], ["貝殼燈", "燈油"])
        turn = self.play_turn(a, "#look 看看海。")
        self.assertEqual((turn["status"], turn["made_up"]), ("committed", "貝殼燈 1 盞"))
        self.assertEqual(self.events(a, f"/play/v1/turns/{turn['id']}/events")[2][-1]["data"]["made_up"], "貝殼燈 1 盞")
        self.assertNotIn("made_up", self.play_turn(a, "#oil 我買燈油。"))
        self.restart()
        self.assertEqual(a.call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]["made_up"], "貝殼燈 1 盞")

    def test_a_cancelled_turn_is_paid_by_nobody_and_can_be_sent_anew(self):
        self.start()
        a = self.player("1001", "阿石")
        asked, let_go = threading.Event(), threading.Event()
        real = self.model.chat_json

        def slow(*args, **kw):
            asked.set()
            let_go.wait(10)
            return real(*args, **kw)
        with mock.patch.object(self.model, "chat_json", slow):
            turn = self.act(a, "#lamp 我買燈。")[3]["turn"]["id"]
            self.assertTrue(asked.wait(10))
            self.assertIn(a.call("DELETE", f"/play/v1/turns/{turn}")[0], (200, 202))
            let_go.set()
            ended = self.wait_turn(a, turn)
        self.assertEqual((ended["status"], ended["error"]["code"], "trade" in ended, self.money(a)), ("voided", "cancelled", False, 400))
        self.assertEqual(self.play_turn(a, "#lamp 我買燈。")["trade"]["got"], "貝殼燈 1 盞")       # (it was still there to be had)
        self.assertEqual(self.money(a), 100)

    def test_nobody_is_shown_a_bag_ahead_of_the_turn_they_were_told(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看海。")
        with mock.patch.object(self.service, "_write_end", return_value=OSError(28, "no space")):
            turn = self.act(a, "#oil 我買燈油。")[3]["turn"]["id"]
            for _ in range(200):
                if self.service.world.players[a.player_id].living["bag"]["money"] == 380:
                    break
                threading.Event().wait(0.03)
            self.assertEqual(self.service.world.players[a.player_id].living["bag"]["money"], 380)
            self.assertEqual((a.call("GET", f"/play/v1/turns/{turn}")[3]["turn"]["status"], self.money(a)), ("running", 400))
        with self.service.lock:
            self.service._write_ends()
        self.assertEqual((self.wait_turn(a, turn)["trade"], self.money(a)), (PAID, 380))

    def test_a_save_that_fails_takes_neither_money_nor_goods(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        real = SaveRoot.write_atomic

        def full(root, rel, data, *args, **kw):
            if rel == "world.json":
                raise OSError(28, "no space")
            return real(root, rel, data, *args, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", full):
            turn = self.play_turn(a, "#lamp 我買燈。")
        self.assertEqual((turn["status"], "trade" in turn, self.money(a)), ("voided", False, 400))
        self.assertEqual(self.play_turn(a, "#sell 我把燈賣掉。").get("trade"), None)                # (the same server goes on: there is none to sell)
        self.assertEqual(self.money(a), 400)
        self.restart()
        self.assertEqual(self.money(a), 400)
        self.assertEqual(self.play_turn(b, "#lamp 我買燈。")["trade"]["got"], "貝殼燈 1 盞")

    def test_what_support_reads_and_what_a_deletion_leaves(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#oil 我買燈油。")
        self.assertEqual(self.service.support_context(a.player_id).me["bag"]["money"], 380)
        self.service.delete_actions(a.player_id)
        self.assertEqual(self.money(a), 380)                                                 # (it is the character's, as their flags are)
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assertEqual(self.me(a)["bag"], NEW)


if __name__ == "__main__":
    unittest.main()
