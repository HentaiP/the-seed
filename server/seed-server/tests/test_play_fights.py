#!/usr/bin/env python3
"""A fight as the players of a server have it (`foes.json`, `theseed.session.fighting`): over the play API, from the first blow to the last.

    python server/seed-server/tests/test_play_fights.py
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import time
import unittest
import urllib.error
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))
ROOT = Path(__file__).resolve().parents[3]

from test_play_living import LivingCase  # noqa: E402

from theseed.llm.client import TransportFailure  # noqa: E402
from theseed.world import combat  # noqa: E402
from theseed_server import play_sent
from theseed_server.settings import PlayTravel, RateLimits  # noqa: E402

CRABS = {"schema": "the-seed/foes/v1", "hero": {"level": 3, "hp": 200, "attack": 40, "heavy": 70, "wields": "一把短劍"}, "wakes": "你在港邊的長椅上醒來。", "foes": [
    {"id": "crab", "name": "大石蟹", "aliases": ["石蟹"], "level": 2, "hp": 100, "at": "石燈港", "look": "一隻石蟹擋在石階上。", "won": "石蟹縮回水裡。",
     "moves": [{"id": "ram", "tell": "石蟹壓低身子，對準你。", "hit": 60, "opens": True}, {"id": "pinch", "tell": "石蟹張開大螯。", "hit": 20, "often": 3}]}]}


class FightTests(LivingCase):
    def setUp(self):
        super().setUp()
        self.foes(CRABS)
        self.model.scripts["！！！"] = (None, {"narration": "你盯著牠的腳步，踩穩了石階。石蟹壓低身子，又張開大螯，晃了一下。"})

    def foes(self, data) -> None:
        (self.pack / "zones" / "zone-a" / "foes.json").write_text(json.dumps(data, ensure_ascii=False), "utf-8")

    def me(self, client) -> dict:
        return client.call("GET", "/play/v1/me")[3]["me"]

    def test_a_fight_from_the_first_blow_to_the_last(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertNotIn("fight", self.me(a))
        turn = self.play_turn(a, "我砍石蟹！！！")
        self.assertEqual((turn["status"], turn["suggestions"]), ("committed", ["攻擊", "防守", "重擊", "逃跑"]))
        self.assertEqual(self.me(a)["fight"], {"foe": "大石蟹", "level": 2, "round": 1, "hp": 200, "hp_max": 200, "foes": [100], "foe_hp_max": 100,
                                               "coming": "石蟹壓低身子，對準你。", "moves": ["攻擊", "防守", "重擊", "逃跑"]})
        self.assertNotIn("fight", self.me(b))
        self.assertEqual(self.model.calls, [("！！！", "turn")])               # one, of the writer alone
        turn = self.play_turn(a, "防守！！！")
        self.assertIn("你看準了，完全避開。", turn["narration"])
        self.assertIsNone(self.me(a)["fight"]["coming"])
        for _ in range(30):
            if "fight" not in self.me(a):
                break
            turn = self.play_turn(a, "重擊！！！")
            self.assertEqual(turn["status"], "committed")
        self.assertIn("〔勝利〕石蟹縮回水裡。", turn["narration"])
        self.assertEqual(turn["suggestions"], [])
        told = "".join(event["data"].get("text", "") for event in self.events(a, f"/play/v1/turns/{turn['id']}/events")[2] if event["event"] == "narration")
        self.assertEqual(told, turn["narration"])
        self.assertEqual(self.play_turn(b, "我看看海面 #look")["status"], "committed")

    def left(self, client) -> int:
        """How many turns the player has left today."""
        return self.service.cfg.rate_limits.turns_per_day - self.service.daily.count(client.player_id, "turns", self.now())

    def test_a_turn_says_the_fight_as_it_is_after_it_and_no_other_turn_says_anything_of_one(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(set(self.play_turn(a, "我看看海面 #look")["state"]), {"state_version", "location", "quests", "flags"})
        for line in ("攻擊石蟹！！！", "攻擊", "攻擊", "攻擊", "攻擊", "攻擊", "攻擊"):
            state = self.play_turn(a, line)["state"]
            self.assertEqual(state["fight"], self.me(a).get("fight"))
            if state["fight"] is None:
                break
            self.assertEqual(state["fight"]["moves"], ["攻擊", "防守", "重擊", "逃跑"])
        self.assertIsNone(state["fight"])
        self.assertEqual(set(self.play_turn(a, "我看看海面 #look")["state"]), {"state_version", "location", "quests", "flags"})

    def test_nobody_is_shown_a_fight_ahead_of_the_turn_they_were_told(self):
        """Begun, gone on with and over: until the end of the turn is written `/me` is as it was before it, the fight as the version."""
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        self.play_turn(a, "我看看海面 #look")
        for line in ("攻擊石蟹", *["攻擊"] * 20):
            before = self.me(a)
            with mock.patch.object(self.service, "_write_end", return_value=OSError(28, "no space")):
                turn = self.act(a, line)[3]["turn"]["id"]
                for _ in range(200):
                    if self.service.world.players[a.player_id].state_version > before["state_version"]:
                        break
                    time.sleep(0.02)
                self.assertEqual(self.service.world.players[a.player_id].state_version, before["state_version"] + 1)
                self.assertEqual({**self.me(a), "active_turn": None}, before)
            with self.service.lock:
                self.service._write_ends()
            self.assertEqual(self.wait_turn(a, turn)["state"]["fight"], self.me(a).get("fight"))
            if "fight" not in self.me(a):
                break
        self.assertNotIn("fight", self.me(a))

    def test_a_line_that_is_no_move_is_no_turn(self):
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹！！！")
        calls, left = len(self.model.calls), self.left(a)
        for _ in range(3):
            error = self.assert_error(self.act(a, "我跟石蟹講道理"), 422, "fight_move")
            self.assertEqual(error["details"]["moves"], self.me(a)["fight"]["moves"])
        self.assertEqual((len(self.model.calls), self.left(a)), (calls, left))
        self.assertEqual(len(a.call("GET", "/play/v1/turns")[3]["items"]), 1)
        self.assertEqual(self.play_turn(a, "攻擊！！！")["status"], "committed")

    def test_only_a_turn_a_model_answered_is_one_of_the_days(self):
        self.foes({**CRABS, "foes": [{**CRABS["foes"][0], "hp": 1000, "moves": [{**move, "hit": 2} for move in CRABS["foes"][0]["moves"]]}]})
        self.model.scripts["～～～"] = (None, {"narration": "石蟹斷氣了。"})
        self.start(rate_limits=RateLimits(enabled=True, turns_per_minute=3, turns_per_day=3))
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        had = self.left(a)
        self.play_turn(a, "攻擊石蟹！！！")
        self.assertEqual(self.left(a), had - 1)
        for _ in range(8):                                                  # (more than a minute's, and more than the day's)
            self.assertEqual(self.play_turn(a, "攻擊")["status"], "committed")
        self.assertEqual((self.left(a), len(self.model.calls)), (had - 1, 1))
        self.play_turn(b, "攻擊石蟹～～～")                                    # it was asked, and what it wrote was no good: the call was made
        self.assertEqual(self.left(b), had - 1)
        self.assertIn("a turn of a fight was told by the engine: fight_told", self.log.getvalue())
        self.assertNotIn("only looks", self.log.getvalue())
        c = self.player("1003", "阿海")
        with self.unreachable():
            turn = self.play_turn(c, "攻擊石蟹")                              # nobody answers: given back
        self.assertIn("戰鬥開始", turn["narration"])
        self.assertEqual(self.left(c), had)

    def test_nothing_of_the_rounds_before_a_deletion_is_told_after_it(self):
        """What a fight keeps of its rounds goes with the turns (at a player's request, or for their age), and the fight goes on."""
        crab = CRABS["foes"][0]                                             # (so that nobody has half of what they had after two rounds: a writer tells that one)
        self.foes({**CRABS, "foes": [{**crab, "hp": 260, "moves": [{**move, "hit": 20} for move in crab["moves"]]}]})
        self.start(action_retention_days=1)
        a, where = self.player("1001", "阿石"), self.base / "data/play/world/players"
        real, asked = self.model.chat_json, []
        self.model.chat_json = lambda messages, *args, **kw: (asked.append(json.dumps(messages, ensure_ascii=False)), real(messages, *args, **kw))[1]

        def fights() -> list[dict]:
            state = json.loads((where / f"{a.player_id}.json").read_text("utf-8"))
            return [layer["living"]["fight"]["told"] for layer in (state, state["previous"])]

        def held() -> str:
            return (where / f"{a.player_id}.json").read_text("utf-8")

        def aged():
            with mock.patch.object(self.service, "now", lambda now=self.service.now(): now + 86400 + 60):
                self.service.sweep_retention()
        for forget in (lambda: self.service.delete_actions(a.player_id), aged):
            with self.subTest(forget):
                while "fight" in self.me(a):
                    self.play_turn(a, "逃跑")
                self.play_turn(a, "攻擊石蟹！！！")
                told = [self.play_turn(a, line)["narration"].split("\n\n")[0] for line in ("攻擊", "攻擊")]
                self.service.sweep_retention()                               # (nothing of it is old: it stays)
                self.assertEqual(len(fights()[0]["log"]), 2)
                self.assertIn(told[-1], held())
                before = self.me(a)["fight"]
                forget()
                self.assertEqual(self.me(a)["fight"], before)
                self.assertEqual([some["log"] for some in fights()], [[], []])       # (in the layer before the last turn too)
                for text in told:
                    self.assertNotIn(text, held())
                asked.clear()
                while not asked and "fight" in self.me(a):                   # until a writer is asked of it again
                    self.play_turn(a, "攻擊！！！")
                self.assertTrue(asked)
                for text in told:
                    self.assertNotIn(text, "".join(asked))

    def test_a_round_that_is_past_its_time_is_told_to_nobody_though_the_one_after_it_is_not(self):
        """The player's data deleted in a fight, a round a while after it, and one much later: the first is old and the second is not."""
        crab = CRABS["foes"][0]
        self.foes({**CRABS, "foes": [{**crab, "hp": 260, "moves": [{**move, "hit": 20} for move in crab["moves"]]}]})
        self.start(action_retention_days=1)
        a = self.player("1001", "阿石")
        path, real, asked = self.base / f"data/play/world/players/{a.player_id}.json", self.model.chat_json, []
        self.model.chat_json = lambda messages, *args, **kw: (asked.append(json.dumps(messages, ensure_ascii=False)), real(messages, *args, **kw))[1]
        self.play_turn(a, "攻擊石蟹！！！")
        self.service.delete_actions(a.player_id)
        first = self.play_turn(a, "攻擊")["narration"].split("\n\n")[0]
        self.clock[0] += 80_000
        a = self.login("1001")
        second = self.play_turn(a, "攻擊")["narration"].split("\n\n")[0]
        self.clock[0] += 10_000                                                # (the first is older than a day now)
        a = self.login("1001")
        self.service.sweep_retention()
        self.assertNotIn(first, path.read_text("utf-8"))
        self.assertIn(second, path.read_text("utf-8"))
        asked.clear()
        while not asked and "fight" in self.me(a):
            last, second = second, self.play_turn(a, "攻擊！！！")["narration"].split("\n\n")[0]
        self.assertNotIn(first, asked[0])
        self.assertIn(last, asked[0])                                          # (the round before is there, read of what is kept)

    def test_history_stays_bounded_with_limits_off_and_an_unreadable_old_quota(self):
        from theseed_server import play
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "我看看海面 #look")
        self.play_turn(a, "攻擊石蟹")
        self.stopper()
        quota = self.base / "data" / "play" / "quota.json"
        quota.write_bytes(b'{"counts":[]}')
        self.start(rate_limits=RateLimits(enabled=False))
        self.assertIsNone(self.service.daily)
        with self.service.lock, mock.patch.object(play, "TURN_RECORDS_KEPT", 1):
            self.service._write_turns(a.player_id)
            self.assertEqual(len(self.service.turns[a.player_id]), 1)
        self.assertEqual(quota.read_bytes(), b'{"counts":[]}')

    def test_free_rounds_cannot_erase_a_charge_on_restart(self):
        from theseed_server import play
        self.start(fight_texts_per_minute=0, rate_limits=RateLimits(enabled=True, turns_per_day=1))
        a = self.player("1001", "阿石")
        initial = self.left(a)
        paid = self.play_turn(a, "我看看海面 #look")["id"]
        self.play_turn(a, "攻擊石蟹")
        self.assertEqual(self.left(a), initial - 1)
        with self.service.lock, mock.patch.object(play, "TURN_RECORDS_KEPT", 1):
            with mock.patch.object(self.service.daily, "save", side_effect=OSError("full")), self.assertRaises(OSError):
                self.service._write_turns(a.player_id)
            self.assertIn(paid, self.service.turn_index)
            self.service._write_turns(a.player_id)
            self.assertNotIn(paid, self.service.turn_index)
        self.restart(fight_texts_per_minute=0, rate_limits=RateLimits(enabled=True, turns_per_day=1))
        self.assertEqual(self.left(a), initial - 1)

    def test_who_has_no_turn_left_today_fights_on(self):
        self.start(rate_limits=RateLimits(enabled=True, turns_per_day=1))
        a = self.player("1001", "阿石")
        self.play_turn(a, "我看看海面 #look")
        self.assert_error(self.act(a, "我看看海面 #look"), 429, "rate_limited_daily")
        calls = len(self.model.calls)
        for line in ("攻擊石蟹！！！", "防守！！！", "攻擊！！！"):
            self.assertEqual(self.play_turn(a, line)["status"], "committed")
        self.assertEqual(len(self.model.calls), calls)

    def test_a_round_waits_for_nobody(self):
        """The pool is full and somebody waits: a round is told at once, and no writer is asked in their place."""
        self.start(max_running_turns=1)
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿海", "zone-b")
        self.play_turn(a, "攻擊石蟹！！！")
        started, release = self.model.hold("#look")
        held = self.act(b, "我看看海面 #look")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        queued = self.act(c, "我看看攤子 #look")[3]["turn"]["id"]
        calls = len(self.model.calls)
        for line in ("防守！！！", "攻擊！！！"):                              # (the first is where the fight takes a turn)
            self.assertEqual(self.play_turn(a, line)["status"], "committed")
        self.assertEqual(len(self.model.calls), calls)
        self.assertEqual([self.service.turn_index[tid].status for tid in (held, queued)], ["running", "queued"])
        release.set()
        self.assertEqual([self.wait_turn(who, tid)["status"] for who, tid in ((b, held), (c, queued))], ["committed"] * 2)

    def test_nobody_is_kept_waiting_by_a_writer_of_a_fight(self):
        """A round that a writer tells holds no place of its zone; and while somebody waits in the queue, though the pool has room, none is asked."""
        self.start(max_running_turns=4, zone_running_max=1)
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿海")
        self.model.scripts["。。。"] = self.model.scripts["！！！"]
        started, release = self.model.hold("。。。")
        fight = self.act(a, "攻擊石蟹。。。")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        self.assertEqual(self.play_turn(b, "我看看海面 #look")["status"], "committed")
        self.assertEqual(self.service.turn_index[fight].status, "running")         # (nor waited until it was given up)
        release.set()
        self.assertEqual(self.wait_turn(a, fight)["status"], "committed")
        started, release = self.model.hold("#look")
        held = self.act(b, "我看看海面 #look")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        queued, calls = self.act(c, "我看看海面 #look")[3]["turn"]["id"], len(self.model.calls)
        self.assertEqual(self.play_turn(a, "防守！！！")["status"], "committed")          # (where the fight takes a turn)
        self.assertEqual((len(self.model.calls), self.service.turn_index[queued].status), (calls, "queued"))
        release.set()
        self.assertEqual([self.wait_turn(who, tid)["status"] for who, tid in ((b, held), (c, queued))], ["committed"] * 2)

    def test_a_player_plays_so_many_rounds_a_minute(self):
        with mock.patch("theseed_server.play.FIGHT_TURNS_PER_MINUTE", 3):
            self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        for line in ("攻擊石蟹！！！", "防守！！！", "攻擊！！！"):
            self.assertEqual(self.play_turn(a, line)["status"], "committed")
        status, _, _, body = self.act(a, "攻擊！！！")
        self.assertEqual((status, body["error"]["code"]), (429, "rate_limited"))
        self.assertEqual(self.play_turn(b, "攻擊石蟹！！！")["status"], "committed")

    def unreachable(self):
        """Nobody is there to answer: no call gets anywhere."""
        return mock.patch.object(self.model, "chat_json", side_effect=TransportFailure("URLError (ConnectionRefusedError)"))

    def slow(self):
        """The model answers, and only when it is released: long after the engine told the turn."""
        return self.model.hold("！！！")

    def test_a_call_that_comes_back_too_late_is_paid_for_and_no_other_is_made_meanwhile(self):
        """Told by the engine after FIGHT_TEXT_SECONDS, the turn is one of the day's: its call is under way all the same. Nor does a player begin
        fight after fight, to leave a call behind in each."""
        with mock.patch("theseed_server.play.FIGHT_TEXT_SECONDS", 0.3):
            self.start(rate_limits=RateLimits(enabled=True))
            a = self.player("1001", "阿石")
            had = self.left(a)
            started, release = self.slow()
            self.addCleanup(release.set)
            turn = self.play_turn(a, "攻擊石蟹！！！")
            self.assertEqual((turn["status"], self.left(a), self.service.calls.left_by(a.player_id)), ("committed", had - 1, 1))
            for _ in range(4):
                while "fight" in self.me(a):
                    self.assertEqual(self.play_turn(a, "逃跑！！！")["status"], "committed")
                self.assertEqual(self.play_turn(a, "攻擊石蟹！！！")["status"], "committed")
            self.assertEqual((len(self.model.calls), self.left(a), self.service.calls.live), (1, had - 1, 1))
            release.set()

    def test_an_answer_that_was_cut_short_was_paid_for(self):
        self.start(rate_limits=RateLimits(enabled=True))
        for n, (failure, costs) in enumerate(((TransportFailure("IncompleteRead"), 1), (TransportFailure("TimeoutError"), 1), (ConnectionResetError(), 1),
                                              (TransportFailure("URLError (gaierror)"), 0), (urllib.error.HTTPError("http://x.invalid", 503, "", None, None), 0))):
            a = self.player(f"10{n}1", f"旅人{'甲乙丙丁戊'[n]}")
            had = self.left(a)
            with mock.patch.object(self.model, "chat_json", side_effect=failure):
                self.assertIn("〔戰鬥開始〕", self.play_turn(a, "攻擊石蟹")["narration"])
            self.assertEqual(had - self.left(a), costs, repr(failure))

    def test_who_was_moved_out_of_a_fight_loses_nothing_said_before_it(self):
        """The record of the last round may be gone when a sweep counts: it is no turn the dialogue holds."""
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        for line in ("我看看海面 #look", "攻擊石蟹", "攻擊"):
            self.play_turn(a, line)
        self.service.move_player(a.player_id, "zone-b")
        state = self.service.world.players[a.player_id]
        with self.service.lock:
            keep = self.service._keep_counts(a.player_id, 0)[0]
        self.assertEqual((keep["zone-a"], len(state.talk("zone-a").history)), (4, 4))

    def test_fights_have_no_more_than_half_of_the_calls(self):
        with mock.patch("theseed_server.play.FIGHT_TEXT_SECONDS", 0.3):
            self.start(max_running_turns=2, model_call_factor=1)
            a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
            started, release = self.slow()
            self.addCleanup(release.set)
            for who in (a, b):
                self.assertEqual(self.play_turn(who, "攻擊石蟹！！！")["status"], "committed")
            self.assertEqual((len(self.model.calls), self.service.calls.full()), (1, False))
            c = self.player("1003", "阿海")
            with mock.patch.object(type(self.service.world), "fight_turn", lambda *args: None):          # (one that waited in the queue as another turn)
                self.assertEqual(self.play_turn(c, "攻擊石蟹！！！")["status"], "committed")
            self.assertEqual((len(self.model.calls), self.service.calls.full()), (1, False))
            self.assertEqual(self.play_turn(self.player("1004", "小舟"), "我看看海面 #look")["status"], "committed")
            release.set()

    def test_a_turn_that_became_a_fight_is_one_of_those_that_have_half_of_the_calls(self):
        self.start(max_running_turns=2, model_call_factor=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.slow()
        self.addCleanup(release.set)
        with mock.patch.object(type(self.service.world), "fight_turn", lambda *args: None):
            turn = self.act(a, "攻擊石蟹！！！")[3]["turn"]["id"]
            self.assertTrue(started.wait(10))
        self.assertEqual(self.play_turn(b, "攻擊石蟹！！！")["status"], "committed")      # (while the other is written)
        self.assertEqual((len(self.model.calls), self.service.turn_index[turn].status), (1, "running"))
        release.set()
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")

    def test_a_turn_that_became_a_fight_waits_no_longer_for_its_writer_than_any(self):
        with mock.patch("theseed_server.play.FIGHT_TEXT_SECONDS", 0.3):
            self.start()
            a = self.player("1001", "阿石")
            started, release = self.slow()
            self.addCleanup(release.set)
            with mock.patch.object(type(self.service.world), "fight_turn", lambda *args: None):
                began = time.monotonic()
                turn = self.play_turn(a, "攻擊石蟹！！！")
            self.assertEqual((turn["status"], started.is_set(), self.service.calls.left_by(a.player_id)), ("committed", True, 1))
            self.assertLess(time.monotonic() - began, 5)
            release.set()

    def hold_the_provider(self, seconds: float = 60) -> None:
        """The provider said a moment ago that it takes no text for so long."""
        with self.service.calls.cond:
            self.service.calls.pace.held["text"] = time.monotonic() + seconds

    def test_a_fight_waits_for_no_provider(self):
        """While it takes nothing no text is asked for; and one that is held back between the look and the call is not waited for, nor paid for."""
        self.start(rate_limits=RateLimits(enabled=True))
        a, b, c = (self.player(f"100{n}", name) for n, name in enumerate(("阿石", "小滿", "阿海"), 1))
        had, began = self.left(a), time.monotonic()
        self.hold_the_provider()
        self.assertIn("〔戰鬥開始〕", self.play_turn(a, "攻擊石蟹！！！")["narration"])
        self.assertEqual(self.service.fight_texts.remaining("", time.monotonic()), self.service.cfg.fight_texts_per_minute)
        self.hold_the_provider(10)                                                              # (within what a writer is waited for)
        with mock.patch.object(type(self.service.calls), "turn_opens", lambda calls: 0.0):       # (it was free when it was looked at)
            self.assertIn("〔戰鬥開始〕", self.play_turn(b, "攻擊石蟹！！！")["narration"])
        self.hold_the_provider(0)
        take = type(self.service.calls).take

        def held_after(calls, *args, **more):
            call = take(calls, *args, **more)
            self.hold_the_provider()
            return call
        with mock.patch.object(type(self.service.calls), "take", held_after):                   # (it had its place, and did not go out)
            self.assertIn("〔戰鬥開始〕", self.play_turn(c, "攻擊石蟹！！！")["narration"])
        self.assertLess(time.monotonic() - began, 8)
        self.assertEqual((len(self.model.calls), [self.left(who) for who in (a, b, c)], self.service.calls.live), (0, [had] * 3, 0))

    def test_a_fight_tells_nothing_of_how_long_a_turn_takes_and_holds_no_place(self):
        self.start(max_running_turns=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.slow()
        self.addCleanup(release.set)
        turn = self.act(a, "攻擊石蟹！！！")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        with mock.patch.object(type(self.service), "_schedule", lambda service: None):
            waits = self.act(b, "我看看海面 #look")[3]["turn"]["id"]
            with self.service.lock:
                self.service.usual.extend([30.0] * 20)
                self.service._reckoned = None
                self.assertLess(self.service._starts()[waits] - time.monotonic(), 5)             # (the one place is free)
                self.service.usual.clear()
        with self.service.lock:
            self.service._schedule()
        self.assertEqual(self.wait_turn(b, waits)["status"], "committed")
        self.assertEqual(len(self.service.usual), 1)
        release.set()
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")
        self.play_turn(a, "攻擊")
        self.assertEqual(len(self.service.usual), 1)

    def test_so_many_rounds_are_written_at_once(self):
        with mock.patch("theseed_server.play.FIGHT_TURNS_AT_ONCE", 1):
            self.start()
            a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
            started, release = self.slow()
            turn = self.act(a, "攻擊石蟹！！！")[3]["turn"]["id"]
            self.assertTrue(started.wait(10))
            self.assert_error(self.act(b, "攻擊石蟹！！！"), 503, "server_busy")
            release.set()
            self.assertEqual(self.wait_turn(a, turn)["status"], "committed")
            self.assertEqual(self.play_turn(b, "攻擊石蟹！！！")["status"], "committed")

    def test_a_turn_that_waited_as_another_and_is_a_fight_now_asks_as_a_fight(self):
        """The crab comes with a flag somebody else sets while the line waits in the queue."""
        self.foes({**CRABS, "foes": [{**CRABS["foes"][0], "requires_flags": ["harbor_bell_rung"]}]})
        for many, told in ((0, 0), (5, 1)):
            self.start(max_running_turns=1, fight_texts_per_minute=many) if not many else self.restart(max_running_turns=1, fight_texts_per_minute=many)
            a, b = self.player("1001" if not many else "1003", "阿石" if not many else "阿海"), self.player("1002" if not many else "1004", "小滿" if not many else "小舟")
            started, release = self.model.hold("#bell" if not many else "#look")
            held = self.act(b, "我敲鐘 #bell" if not many else "我看看海面 #look")[3]["turn"]["id"]
            self.assertTrue(started.wait(10))
            # Simulate a turn already queued before combat was recognised.
            with mock.patch.object(type(self.service.world), "fight_turn", lambda *args, **kw: None):
                waits = self.act(a, "攻擊石蟹！！！")[3]["turn"]["id"]
            self.assertEqual(self.service.turn_index[waits].status, "queued")
            release.set()
            self.assertEqual(self.wait_turn(b, held)["status"], "committed")
            turn = self.wait_turn(a, waits)
            self.assertEqual(turn["status"], "committed")
            self.assertIn("〔戰鬥開始〕", turn["narration"])
            self.assertEqual(self.model.count("！！！"), told)

    def test_a_fight_unlocked_in_the_queue_does_not_retry_or_charge_after_refusal(self):
        self.foes({**CRABS, "foes": [{**CRABS["foes"][0], "requires_flags": ["harbor_bell_rung"]}]})
        self.start(max_running_turns=1, rate_limits=RateLimits(enabled=True))
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        held = self.act(b, "我敲鐘 #bell")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        had = self.left(a)
        # The crab is not visible yet. Admit an ordinary turn and let the
        # queued action encounter the newly unlocked foe when it actually runs.
        response = self.act(a, "攻擊石蟹！！！")
        self.assertEqual(response[0], 202, response)
        waits = response[3]["turn"]["id"]
        self.assertEqual(self.service.turn_index[waits].status, "queued")
        inner, attempts = self.model.chat_json, 0

        def refuse_once(messages, schema, name, *args, **kw):
            nonlocal attempts
            if name == "turn" and "！！！" in str(messages):
                attempts += 1
                if attempts == 1:
                    error = urllib.error.HTTPError("", 429, "too many", None, None)
                    error.retry_after = 1
                    raise error
            return inner(messages, schema, name, *args, **kw)

        self.model.chat_json = refuse_once
        release.set()
        self.assertEqual(self.wait_turn(b, held)["status"], "committed")
        turn = self.wait_turn(a, waits)
        self.assertEqual(turn["status"], "committed")
        self.assertTrue(turn["state"].get("fight"))
        self.assertEqual((attempts, had - self.left(a)), (1, 0))

    def test_a_foe_of_a_closed_zone_is_no_turn_of_a_fight(self):
        self.start(travel=PlayTravel(closed_zones=("zone-a",)))
        b = self.player("1002", "小滿", "zone-b")
        self.assertEqual(self.play_turn(b, "攻擊石蟹 #look")["status"], "committed")
        self.assertEqual(self.model.count("#look"), 2)                       # (planned and written, as any line)

    def test_a_round_that_cost_nothing_is_in_no_file_of_what_models_cost(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹！！！")
        self.play_turn(a, "攻擊！！！")
        self.play_turn(a, "攻擊！！！")
        self.service.usage.flush()
        lines = [json.loads(line) for path in (self.base / "data" / "play" / "usage").glob("*.jsonl") for line in path.read_text("utf-8").split("\n") if line]
        self.assertEqual([sum(call["n"] for call in line["calls"]) for line in lines], [1] * self.model.count("！！！"))
        self.assertLess(len(lines), 3)

    def test_a_sweep_counts_what_the_dialogue_holds_of_a_fight(self):
        """The rounds the engine told are in it no more, but the last: counted as turns that are, they would keep words of long ago past their time."""
        self.start(fight_texts_per_minute=0)
        a = self.player("1001", "阿石")
        for line in ("我看看海面 #look", "攻擊石蟹", "防守", "逃跑", "逃跑", "逃跑", "逃跑", "逃跑"):
            if "fight" not in self.me(a) and line.startswith("逃跑"):
                break
            self.play_turn(a, line)
            state = self.service.world.players[a.player_id]
            with self.service.lock:
                keep, plans, _, _ = self.service._keep_counts(a.player_id, 0)
            self.assertEqual((keep["zone-a"], plans["zone-a"]), (len(state.history), len(state.planner_history)), line)
        self.assertEqual(len([m for m in state.history if m["role"] == "user"]), 3)      # the look, the first line of the fight and the last

    def test_what_a_free_turn_was_counted_is_given_back_though_the_server_stopped_before_its_end_was_written(self):
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        had = self.left(a)
        with mock.patch.object(type(self.service), "_commit", lambda *args: None):          # (the world has it, and nobody was told)
            nobody = self.unreachable()
            nobody.start()
            self.addCleanup(nobody.stop)
            tid = self.act(a, "攻擊石蟹")[3]["turn"]["id"]
            for _ in range(200):
                if self.service.world.committed_mark(a.player_id) is not None and self.service.turn_index[tid].rec.get("commit_mark"):
                    break
                time.sleep(0.02)
            self.assertEqual(self.left(a), had - 1)
            kept = {path: path.read_bytes() for path in (self.base / "data" / "play").rglob("*") if path.is_file() and path.suffix == ".json"}
            self.service._shut = True
        self.stopper()
        for path, held in kept.items():                                     # as they were when it was killed
            path.write_bytes(held)
        self.start(rate_limits=RateLimits(enabled=True))
        turn = a.call("GET", f"/play/v1/turns/{tid}")[3]["turn"]
        self.assertEqual((turn["status"], self.left(a)), ("committed", had))
        self.assertIn("〔戰鬥開始〕", turn["narration"])

    def test_the_way_back_to_a_server_without_fights(self):
        """What README tells to run takes out all that such a one does not know, whatever moment the server was stopped in, and nothing else."""
        env = {**os.environ, "PYTHONIOENCODING": "utf-8"}
        aside = [sys.executable, str(ROOT / "server/keep_bags.py"), "aside"]
        self.clock[0] = time.time()  # use the same retention window as the offline tool
        self.start(fight_texts_per_minute=0)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(b, "我看看海面 #look")
        self.play_turn(a, "我看看海面 #look")
        where = self.base / "data" / "play" / "world" / "players"
        fight_ids = []
        for line in ("攻擊石蟹", "攻擊", "攻擊", "逃跑", "逃跑", "逃跑", "逃跑"):
            if line != "攻擊石蟹" and "fight" not in self.me(a):
                break
            fight_ids.append(self.play_turn(a, line)["client_turn_id"])
            shutil.rmtree(self.base / "copy", ignore_errors=True)
            copy = shutil.copytree(where.parents[1], self.base / "copy/play", ignore=shutil.ignore_patterns("server.lock", ".lock")) / "world" / where.name       # (world.json lies beside them)
            turn_file = self.base / "copy/play/turns" / f"{a.player_id}.json"
            turns = json.loads(turn_file.read_text("utf-8"))
            expired, recent = self.clock[0] - 48 * 3600, self.clock[0] - 3600
            # The two compacted turns no longer occur in the readable history.
            old_id, recent_id = str(uuid.uuid4()), str(uuid.uuid4())
            turns["sent"] = play_sent.with_turns({}, [(old_id, expired)], expired)
            turns["sent"].update(play_sent.with_turns({}, [(recent_id, recent)], self.clock[0]))
            self.assertEqual(len(turns["sent"]), 2)
            turn_file.write_text(json.dumps(turns), "utf-8")
            readable = [(t["client_turn_id"], t["created_at"]) for t in turns["turns"]]
            expected = play_sent.with_turns({}, [(recent_id, recent), *readable], self.clock[0])
            subprocess.run([*aside, str(self.base / "copy")], env=env, encoding="utf-8", check=True, capture_output=True)
            kept = json.loads((self.base / "copy/play/kept-bags.json").read_text("utf-8"))
            self.assertEqual(set(kept["players"]), {a.player_id})  # not the player who only spoke
            ledger = kept["players"][a.player_id]
            self.assertTrue(ledger["sent_only"])
            self.assertNotIn("bag", ledger)
            self.assertEqual(ledger["sent"], expected)
            for cid in fight_ids:
                self.assertTrue(play_sent.holds(ledger["sent"], cid, self.clock[0]))
            states = {path.name: json.loads(path.read_text("utf-8")) for path in copy.glob("*.json")}
            self.assertEqual((copy / f"{b.player_id}.json").read_bytes(), (where / f"{b.player_id}.json").read_bytes())
            mine = json.dumps(states[f"{a.player_id}.json"], ensure_ascii=False)
            self.assertNotIn('"round"', mine)
            self.assertNotIn('"fight"', mine)
            self.assertNotIn('"living": {}', mine)                           # (such a one takes no empty one either)
            self.assertIn("我看看海面", mine)
        self.assertNotIn("fight", self.me(a))
        none = subprocess.run([*aside, str(self.base / "nowhere")], env=env, encoding="utf-8", capture_output=True)
        self.assertNotEqual(none.returncode, 0)                              # (a wrong folder is no clean save)
        self.assertIn("沒有世界檔", none.stderr)

    def test_all_fights_together_ask_for_so_many_texts_a_minute_and_for_none_after_a_refusal(self):
        self.start(fight_texts_per_minute=2)
        players = [self.player(f"10{n}", name) for n, name in enumerate(("阿石", "小滿", "阿海", "小舟"), 10)]
        for player in players:
            self.assertEqual(self.play_turn(player, "攻擊石蟹！！！")["status"], "committed")
        self.assertEqual(len(self.model.calls), 2)
        self.restart(fight_texts_per_minute=50)
        inner, calls = self.model.chat_json, []

        def busy(*args, **options):
            calls.append(1)
            raise urllib.error.HTTPError("http://x.invalid", 429, "too many", None, None)
        self.model.chat_json = busy
        for player in players:
            self.assertEqual(self.play_turn(player, "防守！！！")["status"], "committed")
        self.assertEqual(len(calls), 1)                                     # one is refused, and nobody asks again for a while
        self.model.chat_json = inner
        self.service.calls.pace.held['text'] = self.service.calls.pace.learned_until = 0.0
        for _ in range(9):
            if "fight" not in self.me(players[0]):
                break
            self.play_turn(players[0], "重擊！！！")
        self.assertGreater(len(self.model.calls), 2)

    def test_a_foe_another_zone_has_is_the_storys_here(self):
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石", "zone-b")
        turn = self.play_turn(a, "攻擊石蟹 #look")
        self.assertEqual((turn["status"], len(self.model.calls), "附近沒有" in turn["narration"], "fight" in turn["state"]), ("committed", 2, False, False))

    def test_a_foe_of_the_zone_that_is_there_at_another_hour_is_not_here(self):
        self.foes({**CRABS, "foes": [{**CRABS["foes"][0], "phases": ["night"]}]})
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        # Match the current action, never a name from a previous turn in the history.
        answer, replies = self.model.chat_json, self.model.scripts["#look"]
        seen = []

        def current_action(messages, schema, name, *args, **kwargs):
            prompt = next(m["content"] for m in reversed(messages) if m["role"] == "user")
            current = prompt.rpartition("【玩家行動】\n")[2].splitlines()
            word = current[0] if current else ""
            seen.append((word, name))
            return answer([{"role": "user", "content": word}], schema, name, *args, **kwargs)

        self.model.chat_json = current_action
        # A night-only foe in daytime and an unknown name are ordinary turns.
        for name in ("石蟹", "飛魚"):
            with self.subTest(name):
                left, calls = self.left(a), len(self.model.calls)
                action = "攻擊" + name
                self.model.scripts = {action: replies}
                response = self.act(a, action)
                self.assertEqual(response[0], 202, response)
                turn = self.wait_turn(a, response[3]["turn"]["id"])
                self.assertEqual(turn["status"], "committed")
                self.assertNotIn("fight", turn["state"])
                self.assertNotIn("fight", self.me(a))
                self.assertEqual((left - self.left(a), len(self.model.calls) - calls), (1, 2))
                expected = [(action, "turn_plan"), (action, "turn")]
                self.assertEqual(seen[calls:], expected)
                self.assertEqual(self.model.calls[calls:], expected)
        self.assertEqual(len(a.call("GET", "/play/v1/turns")[3]["items"]), 2)

    def test_nobody_walks_out_of_a_fight_but_by_the_operator(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹！！！")
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 409, "in_fight")
        self.assertEqual(self.me(a)["location"]["zone"], "zone-a")
        self.service.move_player(a.player_id, "zone-b")
        self.assertNotIn("fight", self.me(a))
        self.assertEqual(self.play_turn(a, "我看看攤子 #look")["status"], "committed")

    def test_sent_again_or_taken_back_no_round_is_played_twice(self):
        self.start()
        a, cid = self.player("1001", "阿石"), str(uuid.uuid4())
        self.play_turn(a, "攻擊石蟹！！！")
        first = self.act(a, "攻擊！！！", cid)
        self.wait_turn(a, first[3]["turn"]["id"])
        after = self.me(a)["fight"]
        self.assertEqual(self.act(a, "攻擊！！！", cid)[3]["turn"]["id"], first[3]["turn"]["id"])
        self.assertEqual(self.me(a)["fight"], after)
        started, release = self.model.hold("！！！")
        held = self.act(a, "我再砍一下！！！")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        a.call("DELETE", f"/play/v1/turns/{held}")
        release.set()
        self.assertEqual(self.wait_turn(a, held)["status"], "voided")
        self.assertEqual(self.me(a)["fight"], after)
        kept = json.loads((self.base / "data/play/world/players" / f"{a.player_id}.json").read_text("utf-8"))
        self.assertEqual(kept["living"]["fight"]["round"], 2)
        copy = kept["living"]["fight"]
        self.assertEqual(self.play_turn(a, "我又砍一下！！！")["status"], "committed")
        world = self.service.world._zone_as_seen("zone-a", self.service.world.players[a.player_id], self.service.world.layer)
        done = combat.play(copy, world.foes["crab"], world.hero, combat.STRIKE)
        self.assertEqual((self.me(a)["fight"]["hp"], self.me(a)["fight"]["foes"]), (done.hp, list(done.foes)))

    def test_a_restart_goes_on_with_it_and_a_new_character_is_in_none(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹！！！")
        self.play_turn(a, "攻擊！！！")
        before = self.me(a)["fight"]
        self.restart()
        self.assertEqual(self.me(a)["fight"], before)
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "新人", "appearance": ""})[0], 201)
        self.assertNotIn("fight", self.me(a))

    def test_the_host_says_which_rounds_a_model_tells(self):
        with self.assertRaisesRegex(ValueError, "fight_written"):
            self.settings(fight_written="rounds")
        self.foes({**CRABS, "foes": [{**CRABS["foes"][0], "hp": 1000}]})
        self.start(fight_written="ends")
        a = self.player("1001", "阿石")
        self.play_turn(a, "攻擊石蟹！！！")
        calls = len(self.model.calls)
        turn = self.play_turn(a, "防守！！！")                                 # (the first big move kept off: a turning, which a writer would tell)
        self.assertEqual((turn["status"], len(self.model.calls)), ("committed", calls))
        self.assertIn("〔第 1 回合〕你看準了，完全避開。", turn["narration"])


if __name__ == "__main__":
    unittest.main()
