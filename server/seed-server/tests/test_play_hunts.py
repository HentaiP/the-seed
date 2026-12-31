#!/usr/bin/env python3
"""A foe beaten in the 3D scene (`play.hunts`): what it leaves is the player's once, no more of it in a day than the pack says, and with the
setting off nothing at all is another than before.

    python server/seed-server/tests/test_play_hunts.py
"""

from __future__ import annotations

import json
import sys
import threading
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play_bag import ITEMS, TRADES, BagCase  # noqa: E402
from test_play_fights import CRABS  # noqa: E402

from theseed.fs.saves import SaveRoot  # noqa: E402
from theseed.world.combat import roll  # noqa: E402

CRAB = CRABS["foes"][0]
GOT = "5 Shell、蟹螯 1 隻"
HUNTS = "/play/v1/hunts"


class HuntCase(BagCase):
    def setUp(self):
        super().setUp()
        self.things_are()
        self.foes_are({**CRAB, "defense": 0})
        self.left_are(3)

    def write(self, rel: str, doc: dict) -> None:
        (self.pack / rel).write_text(json.dumps(doc, ensure_ascii=False), "utf-8")

    def things_are(self, claw: int = 99, **more) -> None:
        self.write("items.yaml", {"schema": "the-seed/items/v1", "items": {**ITEMS, "claw": {"name": "蟹螯", "unit": "隻", "most": claw}, **more}})

    def foes_are(self, *foes) -> None:
        self.write("zones/zone-a/foes.json", {**CRABS, "foes": list(foes)})

    def left_are(self, daily: int | None, **more) -> None:
        self.write("zones/zone-a/trades.yaml", {"schema": "the-seed/trades/v1", "trades": [
            *TRADES, {"id": "crab_left", "name": "石蟹身上的東西", "foe": "crab", "gets": {"money": 5, "claw": 1}, **({} if daily is None else {"daily": daily}), **more}]})

    def file_of(self, client) -> bytes:
        return (self.base / f"data/play/world/players/{client.player_id}.json").read_bytes()

    def begin(self, client, foe: str = "大石蟹") -> str:
        status, _, _, body = client.call("POST", HUNTS, {"foe": foe})
        self.assertEqual((status, body.get("hunt", {}).get("foe")), (201, foe), body)
        return body["hunt"]["id"]

    def won(self, client, hid: str):
        return client.call("POST", f"{HUNTS}/{hid}/won")

    def hunt(self, client) -> dict:
        """One from the first blow to the last."""
        hid = self.begin(client)
        self.clock[0] += 5
        status, _, _, body = self.won(client, hid)
        self.assertEqual(status, 200, body)
        return body


class HuntTests(HuntCase):
    def test_what_a_foe_leaves_is_theirs_and_in_the_file(self):
        self.start(hunts=True)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        before = self.me(a)
        self.assertEqual(before["hunts"], [{"foe": "大石蟹", "hp": 100, "strike": 40, "through": 100, "left": 3}])
        body = self.hunt(a)
        self.assertEqual({key: body["hunt"][key] for key in ("foe", "got")}, {"foe": "大石蟹", "got": GOT})
        self.assertNotIn("left", body["hunt"])
        me = self.me(a)
        self.assertEqual(body["me"], me)
        self.assertEqual((me["bag"]["money"], me["bag"]["items"][-1]["count"], me["hunts"][0]["left"]), (405, 1, 2))
        self.assertEqual(me["state_version"], before["state_version"] + 1)
        self.assertEqual({key for key in me if me[key] != before[key]}, {"bag", "hunts", "state_version"})
        self.assertEqual((self.money(b), self.model.calls), (400, []))
        self.restart(hunts=True)
        self.assertEqual(self.me(a), me)

    def test_sent_again_it_is_the_same_answer_and_given_once(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        body, first = self.hunt(a), self.file_of(a)
        for _ in range(3):
            status, _, _, again = self.won(a, body["hunt"]["id"])
            self.assertEqual((status, again["hunt"], self.file_of(a)), (200, body["hunt"], first))

    def test_a_paid_hunt_lasts_ten_minutes_even_after_three_more(self):
        self.left_are(4)
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        first = self.hunt(a)["hunt"]
        paid = self.clock[0]
        for _ in range(3):
            self.hunt(a)
        self.clock[0] = paid + 599
        self.assertEqual(self.won(a, first["id"])[3].get("hunt"), first)
        self.assertEqual(self.money(a), 420)
        self.clock[0] += 1
        self.assert_error(self.won(a, first["id"]), 404, "hunt_gone")

    def test_many_at_once_give_it_once(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid, answers = self.begin(a), []
        self.clock[0] += 5
        many = [threading.Thread(target=lambda: answers.append(self.won(a, hid)[0])) for _ in range(8)]
        for one in many:
            one.start()
        for one in many:
            one.join()
        self.assertLessEqual(set(answers), {200, 503})
        self.assertIn(200, answers)
        self.assertEqual(self.money(a), 405)

    def test_no_more_in_a_day_than_the_pack_says_however_they_are_beaten(self):
        self.start(hunts=True, fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹")                                          # one of them in the text
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 409, "in_fight")
        while (fight := self.me(a).get("fight")) is not None:
            self.play_turn(a, "重擊" if fight["coming"] is None or fight["foes"][0] <= 40 or "壓低" not in fight["coming"] else "防守")
        self.assertEqual((self.money(a), self.me(a)["hunts"][0]["left"]), (405, 2))
        kept = [self.begin(a) for _ in range(3)]
        for hid in kept[:2]:
            self.clock[0] += 5
            self.assertEqual(self.won(a, hid)[3]["hunt"]["got"], GOT)
        full = self.file_of(a)
        self.clock[0] += 5
        self.assertEqual(self.won(a, kept[2])[3]["hunt"]["got"], "")                 # (begun before the day's were had)
        self.assertEqual((self.money(a), self.file_of(a)), (415, full))
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 409, "hunt_enough")
        self.restart(hunts=True)
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 409, "hunt_enough")
        self.service.world.advance_clock(1440)
        self.assertEqual(self.me(a)["hunts"][0]["left"], 3)
        self.assertEqual(self.hunt(a)["hunt"]["got"], GOT)

    def test_how_many_it_leaves_is_thrown_once_for_each_whoever_asks_again(self):
        self.left_are(9, gets={"money": [1, 100_000], "claw": [0, 1]})
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        got = []
        for seed in (123456781, 123456782, 123456783, 123456784, 123456781):
            with mock.patch("theseed_server.play.secrets.randbits", return_value=seed) as draw:
                hid = self.begin(a)
            draw.assert_called_once_with(63)
            self.clock[0] += 5
            had, answers = self.money(a), []
            with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space left")):
                self.assert_error(self.won(a, hid), 503, "server_busy")
            thrown = self.service.hunts[a.player_id][hid]["seed"]
            self.assertEqual(thrown, seed)
            self.assertNotIn(str(thrown), json.dumps(self.me(a)))
            many = [threading.Thread(target=lambda: answers.append(self.won(a, hid))) for _ in range(6)]
            for one in many:
                one.start()
            for one in many:
                one.join()
            told = {json.dumps(body["hunt"], ensure_ascii=False) for status, _, _, body in answers if status == 200}
            self.assertEqual(len(told), 1)                                        # (the others: 503, a moment later)
            hunt = json.loads(*told)
            more, claw = 1 + roll(thrown, 0, "left money", 100_000), roll(thrown, 0, "left claw", 2)
            self.assertEqual((hunt["got"], self.money(a) - had), (f"{more} Shell" + ("、蟹螯 1 隻" if claw else ""), more))
            self.assertEqual(self.won(a, hid)[3]["hunt"], hunt)
            got.append(more)
        self.assertEqual(got[0], got[-1])                                  # separate draws can pay the same amount
        self.assertEqual(len(set(got)), 4)
        kept = self.me(a)
        self.restart(hunts=True)
        self.assertEqual(self.me(a), kept)
        self.assert_error(self.won(a, hid), 404, "hunt_gone")                     # (it is in the bag, and nothing is thrown anew)
        self.assertEqual(self.me(a), kept)

    def test_sooner_than_anybody_can_it_is_told_to_come_again(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        one, two = self.begin(a), self.begin(a)
        error = self.assert_error(self.won(a, one), 409, "hunt_too_soon")
        self.assertEqual((error["retry_after"], self.money(a)), (1, 400))         # (100 at 40 a blow, four blows a second)
        self.clock[0] += error["retry_after"]
        self.assertEqual(self.won(a, one)[0], 200)
        self.clock[0] += 1
        self.assertEqual(self.assert_error(self.won(a, two), 409, "hunt_too_soon")["retry_after"], 2)
        self.clock[0] += 2
        self.assertEqual((self.won(a, two)[0], self.money(a)), (200, 410))

    def test_what_is_no_hunt_of_theirs_gives_nothing(self):
        self.start(hunts=True)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        old, *kept = [self.begin(a) for _ in range(4)]
        self.clock[0] += 5
        for client, hid in ((a, old), (a, "h_nothing"), (b, kept[0])):           # one let go for a newer, none, another's
            self.assert_error(self.won(client, hid), 404, "hunt_gone")
        self.clock[0] += 600
        self.assert_error(self.won(a, kept[0]), 404, "hunt_gone")
        begun = self.begin(a)
        self.restart(hunts=True)
        self.assert_error(self.won(a, begun), 404, "hunt_gone")
        self.assertEqual((self.money(a), self.money(b)), (400, 400))
        for body in ({}, {"foe": 3}, {"foe": "大石蟹", "won": True}):
            self.assert_error(a.call("POST", HUNTS, body), 400, "bad_request")
        self.assert_error(a.call("POST", HUNTS, {"foe": "crab"}), 422, "no_such_foe")

    def test_another_character_has_nothing_of_the_one_before(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid = self.begin(a)
        self.clock[0] += 5
        self.service.reset_character(a.player_id)
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 409, "no_character")
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "新人"})[0], 201)
        self.assert_error(self.won(a, hid), 404, "hunt_gone")
        self.assertEqual(self.money(a), 400)

    def test_whoever_walked_on_meanwhile_has_what_it_left_where_it_fell(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid = self.begin(a)
        self.service.move_player(a.player_id, "zone-b")
        self.clock[0] += 5
        body = self.won(a, hid)[3]
        self.assertEqual((body["hunt"]["got"], body["me"]["bag"]["money"], body["me"]["location"]["zone"]), (GOT, 405, "zone-b"))
        self.assertNotIn("hunts", body["me"])
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 422, "no_such_foe")

    def test_only_whom_the_pack_lets_one_hunt(self):
        """Not one of the story, nor of several, nor one still to come, nor one who leaves things without a number a day."""
        flag = "lantern_lit"
        quest = self.pack / "zones/zone-a/quests/steps.md"
        story = '---\nquest_id: "steps"\ntitle: "石階"\ntype: "side_story"\nzone_id: "zone-a"\nflag_rules:\n  crab_beaten: {}\n  steps_clear: {trigger: "玩家掃過石階", requires_flags: ["crab_beaten"]}\n---\n\n石階上有東西擋著。\n'
        for foe, daily in (({**CRAB, "wins": "crab_beaten"}, 3), ({**CRAB, "count": 2}, 3), ({**CRAB, "requires_flags": [flag]}, 3), ({**CRAB, "phases": ["night"]}, 3), (CRAB, None)):
            with self.subTest(foe=foe, daily=daily):
                quest.unlink(missing_ok=True)
                if "wins" in foe:
                    quest.write_text(story, "utf-8")
                self.foes_are(foe)
                self.left_are(daily)
                self.accept = True
                self.start(hunts=True)
                a = self.player("1001", "阿石") if not self.service.world.players else self.login("1001")
                self.assertEqual(self.me(a)["hunts"], [])
                self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 422, "no_such_foe")
                self.stopper()

    def test_what_they_hold_and_wear_counts(self):
        self.things_are(sword={"name": "短劍", "unit": "把", "weapon": 30}, spear={"name": "長槍", "unit": "支", "weapon": 20},
                        coat={"name": "皮外套", "unit": "件", "armor": 72})
        (self.pack / "world-pack.yaml").write_text(self.plain + "\nnewcomer: {carries: {money: 400, sword: 1, spear: 1, coat: 1}}\n", "utf-8")
        self.foes_are({**CRAB, "defense": 234})
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        # 40 + 30 against 234 at level 3: half; the crab's own against 72 at level 2: three quarters
        self.assertEqual(self.me(a)["hunts"], [{"foe": "大石蟹", "hp": 100, "strike": 35, "through": 75, "left": 3}])

    def test_what_there_is_no_room_for_is_said(self):
        self.things_are(claw=1)
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        self.hunt(a)
        again = self.hunt(a)["hunt"]
        self.assertEqual((again["got"], again["left"], self.money(a)), ("5 Shell", "蟹螯 1 隻", 410))

    def test_a_disk_that_refuses_gives_nothing_and_the_same_again_goes_through(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid, before = self.begin(a), self.file_of(a)
        self.clock[0] += 5
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")):
            self.assert_error(self.won(a, hid), 503, "server_busy")
        self.assertEqual((self.file_of(a), self.money(a)), (before, 400))
        self.assertEqual((self.won(a, hid)[3]["hunt"]["got"], self.money(a)), (GOT, 405))
        late = self.begin(a)
        self.clock[0] += 5
        with mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError(28, "no space")):
            self.assert_error(self.won(a, late), 503, "server_busy")
        self.clock[0] += 600                                                  # (it is as good as before, and no longer)
        self.assert_error(self.won(a, late), 404, "hunt_gone")

    def unknown(self, client, hid: str, written: bool) -> None:
        """The foe is beaten, and nobody can say whether what it left was written: it was (`written`), or not."""
        real = SaveRoot.write_atomic

        def late(root, rel, data, *args, **kw):
            if written:
                real(root, rel, data, *args, **kw)
            raise OSError(5, "input/output error")
        with mock.patch.object(SaveRoot, "write_atomic", late), mock.patch.object(type(self.service.world), "_read_player_back", return_value=None):
            for _ in range(3):                                                  # (asked again while it still cannot be read)
                self.assert_error(self.won(client, hid), 503, "server_busy")

    def test_a_write_nobody_can_read_back_is_given_once_whichever_it_was(self):
        for written in (True, False):
            for between in (None, "#oil 我買燈油。"):                           # (and whatever else of theirs changes before it is asked for again)
                with self.subTest(written=written, between=between):
                    self.setUp()
                    self.start(hunts=True)
                    a = self.player("1001", "阿石")
                    hid = self.begin(a)
                    self.clock[0] += 5
                    self.unknown(a, hid, written)
                    if between:
                        self.play_turn(a, between)
                    paid = 20 if between else 0
                    self.assertEqual(self.money(a), (405 if written else 400) - paid)
                    if written and not between:                                 # (it counts for the next as any other)
                        self.clock[0] += 1
                        self.assert_error(self.won(a, self.begin(a)), 409, "hunt_too_soon")
                    for _ in range(3):
                        status, _, _, body = self.won(a, hid)
                        self.assertEqual((status, body["hunt"]["got"], body["me"]["bag"]["money"]), (200, GOT, 405 - paid))
                    self.assertEqual(self.me(a)["hunts"][0]["left"], 2)

    def test_another_request_may_read_the_file_first(self):
        """Between the write nobody can judge and the answer to it, a request of the same player reads the file: what it finds holds."""
        for written in (True, False):
            with self.subTest(written=written):
                self.setUp()
                self.start(hunts=True)
                a, world = self.player("1001", "阿石"), self.service.world
                hid, write, hunted = self.begin(a), SaveRoot.write_atomic, type(world).hunted
                self.clock[0] += 5

                def late(root, rel, data, *args, **kw):
                    if written:
                        write(root, rel, data, *args, **kw)
                    raise OSError(5, "input/output error")

                def beside(*args):
                    try:
                        with mock.patch.object(SaveRoot, "write_atomic", late), mock.patch.object(type(world), "_read_player_back", return_value=None):
                            return hunted(*args)
                    finally:
                        reader = threading.Thread(target=self.me, args=(a,))
                        reader.start()
                        reader.join(10)
                with mock.patch.object(type(world), "hunted", beside):
                    self.assert_error(self.won(a, hid), 503, "server_busy")
                self.assertEqual(self.service.hunts[a.player_id][hid]["state"], "paid" if written else "open")
                self.assertEqual((self.won(a, hid)[3]["hunt"]["got"], self.money(a), self.won(a, hid)[0]), (GOT, 405, 200))

    def test_what_nobody_can_say_any_more_is_not_given_again(self):
        """The world is opened anew before the file could be read: whether it was given is in the file, and nobody is there to compare."""
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid = self.begin(a)
        self.clock[0] += 5
        self.unknown(a, hid, True)
        self.service.world.unsure.clear()
        self.assertEqual(self.money(a), 405)
        self.assert_error(self.won(a, hid), 404, "hunt_gone")
        self.assertEqual(self.money(a), 405)
        self.clock[0] += 3600
        self.service._expire_sessions(self.now())
        self.assertEqual((self.service.hunts, self.service.hunt_paid), ({}, {}))

    def test_the_first_begun_may_be_beaten_last(self):
        self.left_are(9)
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        first = self.begin(a)
        for _ in range(3):
            self.clock[0] += 5
            self.assertEqual(self.won(a, self.begin(a))[0], 409)               # (just begun)
            self.clock[0] += 5
            self.assertEqual(self.won(a, next(reversed(self.service.hunts[a.player_id])))[0], 200)
        self.clock[0] += 5
        said = self.won(a, first)[3]["hunt"]
        self.assertEqual((said["got"], self.money(a)), (GOT, 420))
        self.assertEqual(self.won(a, first)[3]["hunt"], said)
        self.clock[0] += 1
        second = self.begin(a)
        self.clock[0] += 1
        self.assertEqual(self.assert_error(self.won(a, second), 409, "hunt_too_soon")["retry_after"], 1)
        self.clock[0] += 590                                                  # (remembered from when it was paid, not from when it began)
        self.assertEqual(self.won(a, first)[3]["hunt"], said)

    def test_one_that_is_being_paid_is_not_let_go_for_newer_ones(self):
        self.left_are(9)
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid, real, begun = self.begin(a), SaveRoot.write_atomic, []
        self.clock[0] += 5

        def slow(root, rel, data, *args, **kw):
            if not begun:
                begun.append(0)
                begun.extend(self.begin(a) for _ in range(4))
            return real(root, rel, data, *args, **kw)
        with mock.patch.object(SaveRoot, "write_atomic", slow):
            said = self.won(a, hid)
        self.assertEqual((said[0], len(begun)), (200, 5))
        self.assertEqual(self.won(a, hid)[3]["hunt"], said[3]["hunt"])
        self.clock[0] += 1
        self.assertEqual(self.assert_error(self.won(a, begun[-1]), 409, "hunt_too_soon")["retry_after"], 2)
        self.assertEqual(self.money(a), 405)

    def test_a_foe_nobody_can_beat_in_time_is_none(self):
        self.foes_are({**CRAB, "hp": 96_000})
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        self.assertEqual(self.me(a)["hunts"], [])
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 422, "no_such_foe")
        self.stopper()
        self.foes_are({**CRAB, "hp": 86_400})                                 # (540 seconds of the quickest hand)
        self.accept = True
        self.start(hunts=True)
        a = self.login("1001")
        hid = self.begin(a)
        self.clock[0] += 539
        self.assertEqual(self.assert_error(self.won(a, hid), 409, "hunt_too_soon")["retry_after"], 1)
        self.clock[0] += 1
        self.assertEqual(self.won(a, hid)[0], 200)

    def test_nothing_is_begun_or_given_beside_a_turn_or_while_the_world_stands_still(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        hid = self.begin(a)
        self.clock[0] += 5
        self.service._hold(a.player_id)
        self.assert_error(self.won(a, hid), 503, "server_busy")
        self.service._let_go(a.player_id)
        self.service.paused = True
        self.assert_error(self.won(a, hid), 503, "world_paused")
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 503, "world_paused")
        self.service.paused = False
        self.assertEqual(self.won(a, hid)[0], 200)

    def test_not_more_than_so_many_a_minute(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        for _ in range(30):
            self.begin(a)
        self.assert_error(a.call("POST", HUNTS, {"foe": "大石蟹"}), 429, "rate_limited")
        self.assertLessEqual(len(self.service.hunts[a.player_id]), 3)
        self.clock[0] += 3600
        self.service._expire_sessions(self.now())
        self.assertEqual(self.service.hunts, {})

    def test_a_turn_after_it_knows_of_it_and_one_taken_back_keeps_it(self):
        self.start(hunts=True)
        a = self.player("1001", "阿石")
        self.hunt(a)
        self.assertEqual(self.play_turn(a, "#oil 我買燈油。")["status"], "committed")
        self.assertEqual((self.money(a), self.me(a)["bag"]["items"][-1]["name"]), (385, "蟹螯"))
        self.hunt(a)
        self.restart(hunts=True)
        self.assertEqual(self.money(a), 390)


class OffTests(HuntCase):
    def test_with_the_setting_off_everything_is_as_it_was(self):
        """The same player does the same with the setting left out, off and on: what a model is asked, what the page is told and what is written
        are the same, letter by letter (but for the ids and times), and on there is one field more in `/me`."""
        def told(**play) -> tuple:
            self.accept = True
            self.start(fight_texts_per_minute=0, **play)
            a = self.player("1001", "阿石")
            self.play_turn(a, "#oil 我買燈油。")
            me, asked = self.me(a), json.dumps(self.model.calls, ensure_ascii=False, default=str)
            file = json.loads(self.file_of(a))
            off = a.call("POST", HUNTS, {"foe": "大石蟹"}), a.call("GET", HUNTS), self.won(a, "h_1")
            self.stopper()
            self.model.calls.clear()
            return me, asked, file, off

        def plain(value, ids) -> str:
            text = json.dumps(value, ensure_ascii=False)
            for one in ids:
                text = text.replace(one, "-")
            return text
        outs = []
        for play in ({}, {"hunts": False}, {"hunts": True}):
            self.setUp()
            me, asked, file, off = told(**play)
            ids = [me["player_id"], file["commit"], me["view"]]
            hunts = me.pop("hunts", None)
            outs.append((plain(me, ids), plain(asked, ids), plain(file, ids)))
            if play.get("hunts"):
                self.assertEqual(hunts[0]["foe"], "大石蟹")
            else:
                self.assertIsNone(hunts)
                for answer in off:                                             # (never 405: nothing says that it is there)
                    self.assert_error(answer, 404, "not_found")
        self.assertEqual(outs[0], outs[1])
        self.assertEqual(outs[0], outs[2])

    def test_whoever_is_not_signed_in_is_told_so(self):
        self.start(hunts=True)
        self.assert_error(self.call("POST", HUNTS, {"foe": "大石蟹"}), 401, "unauthenticated")


if __name__ == "__main__":
    unittest.main()
