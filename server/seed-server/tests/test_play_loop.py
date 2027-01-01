#!/usr/bin/env python3
"""What one does in a 3D scene besides fighting (`play.loop`): a potion that is drunk there is gone from the bag, once, whoever asks and whatever happens
meanwhile; a night at an inn does one good for a day, or until they go down; what is learned stays with the character; and with the setting off nothing at all is another than before.

    python server/seed-server/tests/test_play_loop.py
"""

from __future__ import annotations

import json
import shutil
import sys
import threading
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play_bag import KEEPER, dealt  # noqa: E402
from test_play_hunts import CRAB, HuntCase  # noqa: E402

from theseed.fs.saves import SaveRoot  # noqa: E402
from theseed_server.settings import PlayConsent  # noqa: E402

API = "/play/v1"
KEEPS = {"npc": "npc-harbor-keeper"}
POTION = {"potion": {"name": "回復藥水", "unit": "瓶", "heals": 80, "wait": 2}, "hide": {"name": "野豬皮", "unit": "張"}, "pelt": {"name": "灰狼皮", "unit": "張"},
          "old": {"name": "舊劍", "unit": "把", "weapon": 10}, "bronze": {"name": "青銅劍", "unit": "把", "weapon": 30}}
INN = {"id": "inn", "name": "住一晚", **KEEPS, "trigger": "玩家說定要住一晚", "gives": {"money": 35}, "daily": 9, "rests": True}
BRONZE = {"id": "buy_bronze", "name": "買青銅劍", **KEEPS, "trigger": "玩家說定要買青銅劍", "gives": {"money": 50}, "gets": {"bronze": 1}}
HIDE = {"id": "buy_hide", "name": "買野豬皮", **KEEPS, "trigger": "玩家說定要買野豬皮", "gives": {"money": 1}, "gets": {"hide": 1}}


class LoopCase(HuntCase):
    def setUp(self):
        super().setUp()
        self.things_are(**POTION)
        self.write("zones/zone-a/trades.yaml", {"schema": "the-seed/trades/v1", "trades": [
            INN, BRONZE, HIDE, {"id": "crab_left", "name": "石蟹身上的東西", "foe": "crab", "gets": {"money": 5, "claw": 1}, "daily": 3}]})
        self.carries("money: 400, potion: 2, old: 1")
        self.model.scripts.update({"#inn": dealt("inn"), "#bronze": dealt("buy_bronze"), "#hide": dealt("buy_hide")})

    def carries(self, what: str) -> None:
        (self.pack / "world-pack.yaml").write_text(self.plain + f"\nnewcomer: {{carries: {{{what}}}}}\n", "utf-8")

    def loop(self, client) -> dict:
        return self.me(client)["loop"]

    def left(self, client) -> int:
        """How many potions they have, by the two places of `/me` that say it."""
        me = self.me(client)
        self.assertEqual(sum(item["count"] for item in me["bag"]["items"] if item["name"] == "回復藥水"), me["loop"]["potion"]["left"])
        return me["loop"]["potion"]["left"]

    def kept(self, client) -> int:
        """... and by their file."""
        return json.loads(self.file_of(client))["living"].get("bag", {"items": {}})["items"].get("potion", 0)

    def drink(self, client, did: str | None = None):
        """(the answer) One drink; said again with the id it had."""
        return client.call("POST", f"{API}/drinks", {"id": did or str(uuid.uuid4())})

    def fell(self, client, night: str | None = None):
        return client.call("POST", f"{API}/fell", {"night": night or (self.loop(client)["rest"] or {"night": "none"})["night"]})

    def writing(self, client, line: str):
        """(what lets it go on, how to wait for its end) A turn of theirs that is being written."""
        started, release = self.model.hold(line.split()[0])
        turn = self.act(client, line)[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        return release.set, lambda: self.wait_turn(client, turn)

    def learn(self, client, what) -> tuple:
        return client.call("POST", f"{API}/learned", {"what": what})


class DrinkTests(LoopCase):
    def test_one_is_gone_and_the_same_one_said_again_takes_no_other(self):
        self.start(loop=True)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.loop(a), {"potion": {"name": "回復藥水", "left": 2, "heals": 80}, "hand": "舊劍", "rest": None, "learned": []})
        status, _, _, body = self.drink(a, "drink-0001")
        self.assertEqual((status, body), (200, {"me": self.me(a)}))
        file = self.file_of(a)
        for _ in range(3):
            self.assertEqual((self.drink(a, "drink-0001")[0], self.file_of(a)), (200, file))
        self.assertEqual((self.left(a), self.kept(a), self.left(b), self.model.calls), (1, 1, 2, []))
        self.assertEqual((self.drink(b, "drink-0001")[0], self.left(b), self.left(a)), (200, 1, 1))              # (an id is of one player)
        self.restart(loop=True)
        self.assertEqual((self.drink(a, "drink-0001")[0], self.left(a), self.file_of(a)), (200, 1, file))
        for did in (None, 3, "short", "x" * 65, "a/b/c/d/e", "中" * 9):
            self.assert_error(a.call("POST", f"{API}/drinks", {} if did is None else {"id": did}), 400, "bad_request")

    def test_last_drink_reports_its_healing_even_after_restart(self):
        self.carries("money: 400, potion: 1")
        self.start(loop=True)
        a = self.player("1001", "阿石")
        amount = self.loop(a)["potion"]["heals"]
        self.assertEqual(dict(self.drink(a, "drink-0001")[1]).get("x-seed-heals"), str(amount))
        self.restart(loop=True)
        self.assertEqual(dict(self.drink(a, "drink-0001")[1]).get("x-seed-heals"), str(amount))
        self.assertEqual(self.left(a), 0)

    def test_two_pages_that_drink_the_last_one(self):
        self.carries("money: 400, potion: 1")
        self.start(loop=True)
        a = self.player("1001", "阿石")
        ids, answers = [str(uuid.uuid4()) for _ in range(2)], []
        many = [threading.Thread(target=lambda did=did: answers.append((did, *self.drink(a, did)[::3]))) for did in ids * 3]
        for one in many:
            one.start()
        for one in many:
            one.join()
        for did in ids:                                                         # (who was told to come again does)
            answers.append((did, *self.drink(a, did)[::3]))
        self.assertEqual(len({did for did, status, _ in answers if status == 200}), 1)
        self.assertLessEqual({status for _, status, _ in answers}, {200, 409, 503})
        self.assertEqual({body["error"]["code"] for _, status, body in answers if status == 409}, {"no_drink"})
        self.assertEqual((self.left(a), self.kept(a)), (0, 0))

    def test_while_a_turn_is_written_it_waits_and_what_the_turn_sold_is_not_drunk_as_well(self):
        self.carries("money: 400, potion: 1")
        trades = json.loads((self.pack / "zones/zone-a/trades.yaml").read_text("utf-8"))
        trades["trades"].append({"id": "sell_potion", "name": "賣回復藥水", **KEEPS, "trigger": "玩家說定要賣回復藥水", "gives": {"potion": 1}, "gets": {"money": 5}})
        self.write("zones/zone-a/trades.yaml", trades)
        self.model.scripts["#sell"] = dealt("sell_potion")
        self.start(loop=True)
        for user, line, left, money in (("1001", "#sell 我把回復藥水賣給你。", 0, 405), ("1002", "#hide 我買野豬皮。", 1, 399)):
            with self.subTest(line):
                a = self.player(user, f"旅人{user}")
                go_on, over = self.writing(a, line)
                file = self.file_of(a)
                self.assert_error(self.drink(a, "drink-0001"), 409, "turn_in_progress")
                self.assertEqual((self.left(a), self.file_of(a)), (1, file))
                go_on()
                self.assertEqual(over()["status"], "committed")
                self.assertEqual((self.left(a), self.money(a)), (left, money))
                if left:
                    self.assertEqual(self.drink(a, "drink-0001")[0], 200)
                else:
                    self.assert_error(self.drink(a, "drink-0001"), 409, "no_drink")
                self.assertEqual((self.left(a), self.kept(a), self.money(a)), (0, 0, money))

    def test_the_server_dies_between_the_write_and_the_answer(self):
        """What is on the disk then is all the next one has: the same drink said again is known by it, whether the write came to be or not."""
        self.start(loop=True)
        a = self.player("1001", "阿石")
        before = shutil.copytree(self.base / "data", self.base / "before", ignore=shutil.ignore_patterns("server.lock", ".lock"))
        self.assertEqual(self.drink(a, "drink-0001")[0], 200)                     # (nobody hears of it)
        died = shutil.copytree(self.base / "data", self.base / "died", ignore=shutil.ignore_patterns("server.lock", ".lock"))
        for disk, again in ((died, 1), (before, 1)):
            with self.subTest(disk.name):
                self.stopper()
                shutil.rmtree(self.base / "data")
                shutil.copytree(disk, self.base / "data")
                self.start(loop=True)
                client = self.login("1001")
                self.assertEqual(self.left(client), 1 if disk is died else 2)
                for _ in range(2):
                    self.assertEqual((self.drink(client, "drink-0001")[0], self.left(client), self.kept(client)), (200, again, again))

    def test_a_write_that_fails_or_nobody_can_judge_and_the_same_again(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")):
            self.assert_error(self.drink(a, "drink-0001"), 503, "server_busy")
        self.assertEqual(self.left(a), 2)
        self.assertEqual((self.drink(a, "drink-0001")[0], self.left(a)), (200, 1))
        for written in (True, False):
            with self.subTest(written=written):
                self.setUp()
                self.start(loop=True)
                a, real = self.player("1001", "阿石"), SaveRoot.write_atomic

                def late(root, rel, data, *args, **kw):
                    if written:
                        real(root, rel, data, *args, **kw)
                    raise OSError(5, "input/output error")
                with mock.patch.object(SaveRoot, "write_atomic", late), mock.patch.object(type(self.service.world), "_read_player_back", return_value=None):
                    for _ in range(3):
                        self.assert_error(self.drink(a, "drink-0001"), 503, "server_busy")
                self.assertEqual(self.left(a), 1 if written else 2)
                for _ in range(2):
                    self.assertEqual((self.drink(a, "drink-0001")[0], self.left(a), self.kept(a)), (200, 1, 1))

    def test_what_a_foe_left_and_a_drink_at_once(self):
        self.start(loop=True, hunts=True)
        a = self.player("1001", "阿石")
        hid = self.begin(a)
        self.clock[0] += 5

        def until(ask) -> None:
            while ask()[0] == 503:
                pass
        many = [threading.Thread(target=until, args=(ask,)) for ask in (lambda: self.won(a, hid), lambda: self.drink(a, "drink-0001")) * 4]
        for one in many:
            one.start()
        for one in many:
            one.join()
        self.assertEqual((self.money(a), self.left(a)), (405, 1))

    def test_a_drink_is_remembered_for_an_hour_however_many_come_after_it(self):
        self.carries("money: 400, potion: 20")
        self.start(loop=True)
        a = self.player("1001", "阿石")
        for n in range(15):
            self.clock[0] += 60
            self.assertEqual(self.drink(a, f"drink-{n:04d}")[0], 200)
        self.assertEqual((self.drink(a, "drink-0000")[0], self.left(a)), (200, 5))
        once = lambda: [ref for ref in json.loads(self.file_of(a))["living"]["bag"]["once"] if ref.startswith("*/drunk:")]          # noqa: E731
        self.assertEqual(len(once()), 15)
        self.clock[0] += 3600
        self.drink(a)
        self.assertEqual(len(once()), 1)                                        # (and no longer: a file does not grow by it)

    def test_another_character_has_nothing_of_the_one_before(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        self.drink(a)
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", f"{API}/character", {"name": "新人"})[0], 201)
        self.assertEqual(self.left(a), 2)

    def test_in_a_fight_of_the_text_one_drinks_by_a_line_and_rests_two_rounds(self):
        self.foes_are({**CRAB, "hp": 900, "defense": 0, "moves": [{"id": "pinch", "tell": "石蟹張開大螯。", "hit": 30}]})
        self.start(loop=True, fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹")
        self.assert_error(self.drink(a), 409, "in_fight")
        self.play_turn(a, "攻擊")
        turn = self.play_turn(a, "喝回復藥水")
        self.assertIn("你喝了回復藥水", turn["narration"])
        for _ in range(2):
            self.assertNotIn("喝", "".join(self.me(a)["fight"]["moves"]))
            self.assert_error(self.act(a, "喝回復藥水"), 422, "fight_drink_wait")
            self.assertEqual(self.left(a), 1)
            turn = self.play_turn(a, "攻擊")
        self.assertEqual((turn["suggestions"][-1], self.me(a)["fight"]["moves"][-1]), ("喝回復藥水（剩 1 瓶）",) * 2)
        self.play_turn(a, "喝回復藥水")
        self.assertEqual(self.left(a), 0)

    def test_nobody_asks_without_end(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        answers = [self.drink(a, "drink-0001")[0] for _ in range(41)]
        self.assertEqual((set(answers[:40]), answers[40]), ({200}, 429))


class RestTests(LoopCase):
    def rest(self, client):
        return self.loop(client)["rest"]

    def test_a_night_is_good_for_a_day_of_the_world(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        self.service.world.advance_clock(3000)
        self.assertEqual(self.play_turn(a, "#inn 我住一晚。")["trade"]["gave"], "35 Shell")
        rest = self.rest(a)
        self.assertEqual((rest["npc"], rest["zone"]), (KEEPER, "zone-a"))
        day = self.service.world.hour("zone-a").cycle_minutes()
        self.assertEqual(rest["left"], round(day / self.service.world.clock_rate))
        self.restart(loop=True)
        self.assertEqual(self.rest(a), rest)
        self.service.move_player(a.player_id, "zone-b")
        self.assertEqual(self.rest(a), rest)
        self.service.world.advance_clock(day - 1)
        self.assertEqual(self.rest(a)["left"], 1)
        self.service.world.advance_clock(1)
        self.assertEqual(self.rest(a), {**rest, "left": 0})                     # (they wake there all the same)

    def test_another_night_on_the_same_day_begins_the_time_anew(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#inn 我住一晚。")
        whole = self.rest(a)["left"]
        self.service.world.advance_clock(600)
        self.assertLess(self.rest(a)["left"], whole)
        self.play_turn(a, "#inn 我再住一晚。")
        self.assertEqual((self.rest(a)["left"], self.money(a)), (whole, 330))

    def test_who_goes_down_has_slept_for_nothing_and_may_sleep_again(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        before = self.file_of(a)
        self.assertEqual((self.fell(a)[0], self.file_of(a)), (200, before))       # (nothing to end: nothing is written)
        self.play_turn(a, "#inn 我住一晚。")
        first = self.rest(a)
        self.assertGreater(first["left"], 0)
        body = self.fell(a)[3]
        self.assertEqual(body["me"]["loop"]["rest"], {**first, "left": 0})        # (they wake there all the same)
        file = self.file_of(a)
        self.assertEqual((self.fell(a)[0], self.file_of(a), self.money(a)), (200, file, 365))
        self.restart(loop=True)
        self.assertEqual(self.rest(a), {**first, "left": 0})
        self.assertEqual(self.play_turn(a, "#inn 我再住一晚。")["trade"]["gave"], "35 Shell")
        again = self.rest(a)
        self.assertEqual((again["left"], again["night"] == first["night"]), (first["left"], False))        # (in the very same minute of the world)
        for _ in range(2):                                                      # (what is sent again of the first fall ends no other night)
            self.assertEqual((self.fell(a, first["night"])[0], self.rest(a)), (200, again))
        self.fell(a)
        self.assertEqual((self.rest(a)["left"], len([ref for ref in json.loads(self.file_of(a))["living"]["bag"]["once"] if ref.startswith("*/worn:")])), (0, 1))

    def test_two_inns_in_one_minute_of_the_world(self):
        attic = {**INN, "id": "attic", "name": "住閣樓一晚", "trigger": "玩家說定要住閣樓", "gives": {"money": 80}}
        self.write("zones/zone-a/trades.yaml", {"schema": "the-seed/trades/v1", "trades": [INN, attic]})
        self.model.scripts["#attic"] = dealt("attic")
        self.start(loop=True)
        a = self.player("1001", "阿石")
        nights = []
        for line in ("#inn 我住一晚。", "#attic 我住閣樓。", "#inn 我再住一晚。", "#attic 我再住閣樓。"):       # (whichever has the later name)
            self.play_turn(a, line)
            rest = self.rest(a)
            self.assertGreater(rest["left"], 0, line)
            self.assertNotIn(rest["night"], nights)
            nights.append(rest["night"])
            self.restart(loop=True)
            self.assertEqual(self.rest(a), rest)
            self.assertEqual(self.fell(a)[3]["me"]["loop"]["rest"], {**rest, "left": 0})
        self.assertEqual(self.money(a), 400 - 2 * (35 + 80))
        self.assertEqual([ref for ref in json.loads(self.file_of(a))["living"]["bag"]["once"] if ref.startswith("*/slept:")], ["*/slept:zone-a/attic"])

    def test_who_went_down_while_the_next_night_was_being_paid_for(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        self.play_turn(a, "#inn 我住一晚。")
        first = self.rest(a)["night"]
        go_on, over = self.writing(a, "#inn 我再住一晚。")
        self.assert_error(self.fell(a, first), 409, "turn_in_progress")
        go_on()
        over()
        self.assertEqual((self.fell(a, first)[0], self.rest(a)["left"] > 0, self.money(a)), (200, True, 330))
        for night in (None, 3):
            self.assert_error(a.call("POST", f"{API}/fell", {} if night is None else {"night": night}), 400, "bad_request")

    def test_nor_does_it_outlast_a_fight_of_the_text_that_is_lost(self):
        self.foes_are({**CRAB, "hp": 900, "moves": [{"id": "ram", "tell": "石蟹對準你。", "hit": 500}]})
        self.start(loop=True, fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.service.world.advance_clock(3000)
        self.play_turn(a, "#inn 我住一晚。")
        self.play_turn(a, "攻擊石蟹")
        self.assertGreater(self.rest(a)["left"], 0)
        self.assertIn("你倒下了", self.play_turn(a, "攻擊")["narration"])
        self.assertEqual((self.rest(a)["left"], self.left(a), self.money(a)), (0, 2, 365))


class LearnedTests(LoopCase):
    def test_it_stays_with_the_character(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        for what, after in (("swing", ["swing"]), ("cart", ["swing", "cart"]), ("swing", ["swing", "cart"])):
            status, _, _, body = self.learn(a, what)
            self.assertEqual((status, body["me"]["loop"]["learned"]), (200, after))
        self.restart(loop=True)
        self.assertEqual(self.loop(self.login("1001"))["learned"], ["swing", "cart"])
        for what in (3, "", "Swing", "a b", "x" * 25, None):
            self.assert_error(self.learn(a, what), 400, "bad_request")
        for n in range(22):
            self.clock[0] += 2
            self.assertEqual(self.learn(a, f"n{n}")[0], 200)
        self.clock[0] += 60
        self.assert_error(self.learn(a, "more"), 422, "too_many")
        (line,) = [line for line in self.log.getvalue().splitlines() if "too_many" in line]
        self.assertIn("more", line)
        self.assertNotIn("阿石", line)
        self.assertNotIn(a.player_id, line)
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", f"{API}/character", {"name": "新人"})[0], 201)
        self.assertEqual(self.loop(a)["learned"], [])

    def test_who_was_here_before_has_nothing_to_learn(self):
        self.start()
        a = self.player("1001", "阿石")
        self.restart(loop=True)
        self.assertEqual(self.loop(a)["learned"], ["lessons", "before"])
        self.assertEqual(self.learn(a, "cart")[3]["me"]["loop"]["learned"], ["lessons", "before", "cart"])
        with mock.patch.object(self.service, "_save_players", side_effect=OSError(28, "no space")):
            self.assert_error(self.learn(a, "sweep"), 503, "server_busy")
        self.assertEqual(self.loop(a)["learned"], ["lessons", "before", "cart"])


class HandTests(LoopCase):
    def pending_weapon(self):
        from test_play import plan, scene

        self.model.scripts["#take"] = ({**plan("點亮燈籠", [], ["lantern_lit"]), "trade": []}, scene("燈籠亮了，暖光落在石階上。"))
        self.start(loop=True, hunts=True)
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#take 我點亮燈籠。")["state"]["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        self.stopper()
        rel = "zones/zone-a/trades.yaml"
        trades = json.loads((self.pack / rel).read_text("utf-8"))
        trades["trades"].extend([{"id": "lit", "name": "點亮的燈", "flag": "lantern_lit", "gets": {"bronze": 1}},
                                 {"id": "back", "name": "把劍還回去", **KEEPS, "trigger": "玩家把劍還給老船家", "gives": {"bronze": 1}}])
        self.write(rel, trades)
        self.accept = True
        self.start(loop=True, hunts=True)
        return a

    def test_pending_weapon_is_read_once_outside_the_service_lock(self):
        from theseed.world import bag

        a = self.pending_weapon()
        service, pid = self.service, a.player_id
        key = next(k for k, v in service.sessions.items() if v["player_id"] == pid)
        saved = self.file_of(a)
        entered, resume = threading.Event(), threading.Event()
        deliveries = bag._deliveries

        def paused(*args, **kw):
            entered.set()
            self.assertTrue(resume.wait(5))
            return deliveries(*args, **kw)

        def unlocked(get):
            entered.clear()
            resume.clear()
            views = []
            reader = threading.Thread(target=lambda: views.append(get()))
            reader.start()
            try:
                self.assertTrue(entered.wait(5))
                self.assertTrue(service.lock.acquire(timeout=2))
                service.lock.release()
            finally:
                resume.set()
                reader.join(5)
            self.assertFalse(reader.is_alive())
            return views[0]

        with mock.patch.object(bag, "_deliveries", side_effect=paused) as search:
            me = unlocked(lambda: service.me_view(pid)["me"])
            self.assertEqual(me["loop"]["hand"], "青銅劍")
            self.assertIn("青銅劍", [item["name"] for item in me["bag"]["items"]])
            for _ in range(2):
                self.assertEqual(service.presence_of([(pid, key)])[key][-1], "青銅劍")
                self.assertEqual(service.me_view(pid)["me"], me)
            self.assertEqual(search.call_count, 1)
            self.assertEqual(self.file_of(a), saved)
            self.player("1002", "小滿")
            self.assertEqual(unlocked(lambda: service.presence_of([(pid, key)])[key][-1]), "青銅劍")
            self.assertEqual(search.call_count, 2)

    def test_clock_ticks_during_preview_do_not_starve_a_turn(self):
        a = self.pending_weapon()
        w = self.service.world
        search, judge = w._bag_now, w.fight_turn
        judged = []

        def tick(*args, **kw):
            if not judged:
                w.advance_clock(1)
            return search(*args, **kw)

        def check(state, line, layer, living):
            judged.append((layer.minute, living["bag"]["items"].get("bronze")))
            return judge(state, line, layer, living)

        minute = w.layer.minute
        with mock.patch.object(w, "_bag_now", side_effect=tick), mock.patch.object(w, "fight_turn", side_effect=check):
            turn = self.play_turn(a, "#hide 我買野豬皮。")
        self.assertEqual(turn["status"], "committed")
        self.assertEqual(judged, [(minute + 1, 1)])

    def test_preview_joins_current_events_but_rechecks_world_flags(self):
        a = self.pending_weapon()
        service, pid = self.service, a.player_id
        w = service.world
        first = w.layer
        later = first.copy()
        later.minute += 3000
        later.set_living("zone-a", {"event": {"id": "tide"}})
        changed = later.copy()
        changed.world_flags.setdefault("zone-a", set()).add("relic_found")
        changed.set_living("zone-a", {})
        with mock.patch.object(service, "_committed_world", side_effect=[first, later, later, changed, changed, changed]), \
                mock.patch.object(w, "_bag_now", wraps=w._bag_now) as search:
            with service._with_bag(pid, hunt=True) as (_, layer, living):
                self.assertIs(layer, later)
                self.assertEqual(living["event"], {"id": "tide"})
                self.assertEqual(living["bag"]["items"]["bronze"], 1)
            self.assertEqual(search.call_count, 1)
            with service._with_bag(pid) as (_, layer, living):
                self.assertIs(layer, changed)
                self.assertNotIn("event", living)
            self.assertEqual(search.call_count, 2)
            self.assertIn("relic_found", search.call_args.args[3]["zone-a"])

    def test_preview_cache_does_not_pin_old_layers(self):
        import gc
        import weakref

        a = self.pending_weapon()
        w = self.service.world
        layers = []
        for i in range(8):
            player = w.players[a.player_id].copy()
            player.player_id = f"reader{i}"
            layer = w.layer.copy()
            layer.minute += i
            layers.append(weakref.ref(layer))
            self.assertEqual(w.bag_reader(player, layer)()["items"]["bronze"], 1)
        del layer
        gc.collect()
        self.assertTrue(all(ref() is None for ref in layers))

    def test_pre_save_world_keeps_its_pre_save_helper(self):
        a = self.pending_weapon()
        b = self.player("1002", "小滿")
        service = self.service
        installed, release = threading.Event(), threading.Event()
        saved = service._save_over
        original = service.world._bag_now
        histories = []

        def finish(turn):
            installed.set()
            release.wait(5)
            saved(turn)

        def observe(*args, helpers=(), **kw):
            helpers = tuple(helpers)
            histories.append([flags for flags, _, _ in helpers])
            return original(*args, helpers=helpers, **kw)

        with mock.patch.object(service, "_save_over", side_effect=finish):
            tid = self.act(b, "#take 我點亮燈籠。")[3]["turn"]["id"]
            try:
                self.assertTrue(installed.wait(5))
                self.assertIn("lantern_lit", service.world.players[b.player_id].personal_flags["zone-a"])
                with mock.patch.object(service.world, "_bag_now", side_effect=observe):
                    self.assertEqual(service.me_view(a.player_id)["me"]["loop"]["hand"], "青銅劍")
                self.assertEqual(histories, [[{}]])
            finally:
                release.set()
            self.assertEqual(self.wait_turn(b, tid)["status"], "committed")
        with mock.patch.object(service.world, "_bag_now", side_effect=observe):
            self.assertEqual(service.me_view(a.player_id)["me"]["loop"]["hand"], "青銅劍")
        self.assertEqual(histories[-1], [{"zone-a": {"lantern_lit"}}])

    def test_what_they_bought_is_in_their_hand(self):
        self.start(loop=True)
        a = self.player("1001", "阿石")
        self.assertEqual(self.loop(a)["hand"], "舊劍")
        self.play_turn(a, "#bronze 我買青銅劍。")
        self.service.move_player(a.player_id, "zone-b")
        self.assertEqual(self.loop(a)["hand"], "青銅劍")


class OffTests(LoopCase):
    def test_off_there_is_none_of_it(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertNotIn("loop", self.me(a))
        for path, body in (("drinks", {"id": "drink-0001"}), ("fell", {"night": "n"}), ("learned", {"what": "swing"})):
            self.assert_error(a.call("POST", f"{API}/{path}", body), 404, "not_found")
        self.assertNotIn("learned", (self.base / "data/play/players.json").read_text("utf-8"))
        session = self.service.sessions
        key = next(iter(session))
        self.assertEqual(len(self.service.presence_of([(a.player_id, key)])[key]), 3)

    def test_a_world_that_counts_nothing_says_that_it_does_not(self):
        for rel in ("items.yaml", "zones/zone-a/trades.yaml"):
            (self.pack / rel).unlink()
        (self.pack / "world-pack.yaml").write_text(self.plain, "utf-8")
        self.start(loop=True, consent=PlayConsent())
        a = self.player("1001", "阿石")
        self.assertEqual(self.loop(a), {"potion": None, "hand": None, "rest": None, "learned": []})
        self.assert_error(self.drink(a), 409, "no_drink")
        self.assertEqual(self.fell(a)[0], 200)


if __name__ == "__main__":
    unittest.main()
