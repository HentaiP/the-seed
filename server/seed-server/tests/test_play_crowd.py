#!/usr/bin/env python3
"""Many players in one zone (`play.zone_running_max`): who is played beside whom, how long the others wait, and what becomes of
a turn whose world somebody else changed meanwhile.

    python server/seed-server/tests/test_play_crowd.py
"""

from __future__ import annotations

import gc
import json
import secrets
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PlayCase, plan, scene  # noqa: E402
from test_play_living import LivingCase  # noqa: E402

from theseed.core.sections import SEC_MEANWHILE, SEC_WAITING  # noqa: E402
from theseed.session.waiting import long_text  # noqa: E402
from theseed_server import play as play_module, play_admin  # noqa: E402
from theseed_server.play import PlayService  # noqa: E402
from theseed_server.settings import PlaySettings, RateLimits, play_from_config  # noqa: E402

NAMES = ("阿石", "小滿", "青禾", "北辰", "雨竹", "長風", "白露", "知秋", "雲開", "山月", "汀蘭", "晚舟")


#: a day with a dusk of three minutes, between 660 and 665
CYCLE = """
cycles:
  - id: "tides"
    phases:
      - {id: "day", name: "白晝", duration_min: 361, temp_c_range: [10, 20]}
      - {id: "late", name: "向晚", duration_min: 300, temp_c_range: [20, 20]}
      - {id: "dusk", name: "黃昏", duration_min: 3, temp_c_range: [20, 20]}
      - {id: "night", name: "夜晚", duration_min: 776, temp_c_range: [20, 10]}
"""


class CrowdCase(PlayCase):
    """The planner's calls go through; the writer's wait at `door` until it is opened."""

    def setUp(self):
        super().setUp()
        self.door, self.asked, self.at_door = threading.Event(), [], []
        self.door.set()
        self.addCleanup(self.door.set)
        self.once_more: threading.Event | None = None            # where a turn that is played again waits
        real = self.model.chat_json

        def chat_json(messages, schema, name, temperature=None):
            text = "\n".join(m["content"] for m in messages)
            self.asked.append((name, text))
            if name == "turn" and not self.door.is_set():
                self.at_door.append(text)
                self.door.wait(20)
            if self.once_more is not None and SEC_MEANWHILE in text:
                self.once_more.wait(20)
            return real(messages, schema, name, temperature)
        self.model.chat_json = chat_json

    def crowd(self, n: int, zone: str | None = None, first: int = 0) -> list:
        return [self.player(str(1001 + i), NAMES[i], zone) for i in range(first, first + n)]

    def until(self, what, timeout=10):
        end = time.monotonic() + timeout
        while not what():
            self.assertLess(time.monotonic(), end, "it never came to that")
            time.sleep(0.01)

    def send(self, client, line="#look 四處看看堤岸") -> dict:
        status, _, _, body = self.act(client, line)
        self.assertEqual(status, 202, body)
        return body["turn"]

    def seen(self, client, turn) -> dict:
        return client.call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]


class BesideTests(CrowdCase):
    def test_so_many_of_a_zone_run_and_the_others_are_told_how_many_have_to_end(self):
        self.start(zone_running_max=3, max_running_turns=8)
        crowd = self.crowd(6)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.assertEqual([t["position"] for t in turns], [0, 0, 0, 1, 2, 3])
        self.until(lambda: len(self.at_door) == 3)
        self.assertEqual([self.seen(c, t)["status"] for c, t in zip(crowd, turns)], ["running"] * 3 + ["queued"] * 3)
        self.door.set()
        self.assertEqual([self.wait_turn(c, t["id"])["status"] for c, t in zip(crowd, turns)], ["committed"] * 6)
        self.assertEqual(self.service.world.layer.turn, 6)

    def test_left_out_a_zone_plays_one_after_another(self):
        self.start(max_running_turns=8)
        crowd = self.crowd(3)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.assertEqual([t["position"] for t in turns], [0, 1, 2])
        self.until(lambda: len(self.at_door) == 1)
        time.sleep(0.2)
        self.assertEqual(len(self.at_door), 1)
        self.door.set()
        for c, t in zip(crowd, turns):
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_a_crowd_in_one_zone_does_not_keep_the_next_place_from_another(self):
        """The pool is full of zone-a, whose others came first; the place that comes free is zone-b's."""
        self.start(zone_running_max=4, max_running_turns=4)
        crowd, (other,) = self.crowd(7), self.crowd(1, "zone-b", first=7)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.until(lambda: len(self.at_door) == 4)
        late = self.send(other)
        self.assertEqual(self.seen(other, late)["status"], "queued")
        status, _, _, body = crowd[0].call("DELETE", f"/play/v1/turns/{turns[0]['id']}")
        self.assertIn(status, (200, 202), body)
        self.until(lambda: self.seen(other, late)["status"] == "running")
        self.assertEqual([self.seen(c, t)["status"] for c, t in zip(crowd[4:], turns[4:])], ["queued"] * 3)
        self.door.set()
        for c, t in [*zip(crowd[1:], turns[1:]), (other, late)]:
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_whoever_waited_long_goes_before_those_who_came_later_wherever_they_are(self):
        """One after another comes alone in a zone of theirs: were each of them to go first, the crowd never would."""
        self.start(zone_running_max=2, max_running_turns=2)
        crowd, (early,) = self.crowd(4), self.crowd(1, "zone-b", first=4)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.until(lambda: len(self.at_door) == 2)
        with mock.patch.object(play_module, "FAIR_AFTER_SECONDS", 0.5):
            time.sleep(0.6)
            later = self.send(early)
            for ended, begins in ((0, 2), (1, 3)):               # the two of the crowd that waited, in their order
                self.assertIn(crowd[ended].call("DELETE", f"/play/v1/turns/{turns[ended]['id']}")[0], (200, 202))
                self.until(lambda: self.seen(crowd[begins], turns[begins])["status"] == "running")
                self.assertEqual(self.seen(early, later)["status"], "queued")
        self.door.set()
        for c, t in [*zip(crowd[2:], turns[2:]), (early, later)]:
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_who_goes_next(self):
        def turn(order, waited):
            made = play_module.Turn({"id": order})
            made.order, made.queued = order, 100.0 - waited
            return made
        long, just, newest = turn(1, 25), turn(2, 5), turn(3, 1)
        for heads, chosen in (([(3, long), (0, just)], long), ([(3, just), (0, newest)], newest), ([(1, newest), (1, just)], just),
                              ([(2, turn(4, 21)), (0, turn(5, 20))], 4), ([], None)):
            got = PlayService._next(heads, 100.0)
            self.assertEqual(got.order if isinstance(chosen, int) else got, chosen)

    def test_a_queued_turn_is_told_about_how_long_it_is_until_it_begins(self):
        """By the usual time of the last turns: whatever holds it, its zone or the pool, and nothing while too few are known."""
        self.start(zone_running_max=3, max_running_turns=3, max_streams_per_player=6)
        crowd, (other,) = self.crowd(7), self.crowd(1, "zone-b", first=7)
        self.door.clear()
        turns = [self.send(crowd[0])]
        self.assertEqual({k: v for k, v in turns[0].items() if k in ("position", "starts_in")}, {"position": 0})
        turns += [self.send(c) for c in crowd[1:4]]
        self.assertNotIn("starts_in", turns[3])                  # nobody knows yet how long one takes
        self.until(lambda: len(self.at_door) == 3)
        with self.service.lock:
            self.service.usual.extend([25.0] * play_module.USUAL_LEAST)
            self.service._changes += 1
        turns += [self.send(c) for c in crowd[4:]] + [self.send(other)]
        clients = [*crowd, other]
        told = [self.seen(c, t) for c, t in zip(clients, turns)]
        self.assertEqual([t.get("starts_in") for t in told], [None, None, None, 30, 30, 30, 50, 50])
        self.assertEqual(told[-1]["position"], 0)                 # nobody of its zone is before it: the pool is full
        path = f"/play/v1/turns/{turns[-1]['id']}/events"
        (event,) = self.events(other, path, stop_after=1)[2]
        self.assertEqual((event["event"], event["data"]), ("queued", {"position": 0, "starts_in": 50}))
        with self.service.lock:                                   # it turns out to be longer: what was said is not put off
            self.service.usual.extend([65.0] * play_module.USUAL_TURNS)
            self.service._changes += 1
        self.assertEqual(self.seen(other, turns[-1])["starts_in"], 50)
        with self.service.lock:                                   # ... and shorter: said at once, under a new id
            self.service.usual.extend([15.0] * play_module.USUAL_TURNS)
            self.service._changes += 1
        (again,) = self.events(other, path, last=event["id"], stop_after=1)[2]
        self.assertEqual((again["id"], again["data"]), (event["id"] + 1, {"position": 0, "starts_in": 20}))
        self.door.set()
        for c, t in zip(clients, turns):
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")
        self.assertLess(min(self.service.usual), 15)              # (a committed turn's own time is one of them)

    def waiting(self, usual: float, **play):
        """One runs and takes as long as it likes; another of another zone waits for its place, told by turns of `usual` seconds."""
        self.start(max_running_turns=1, max_streams_per_player=6, **play)
        (first,), (other,) = self.crowd(1), self.crowd(1, "zone-b", first=1)
        with self.service.lock:
            self.service.usual.extend([usual] * play_module.USUAL_LEAST)
        self.door.clear()
        running = self.send(first)
        self.until(lambda: self.at_door)
        return first, running, other, self.send(other)

    def test_a_wait_goes_down_and_is_said_to_be_longer_than_thought_and_every_word_of_it_reaches_the_stream(self):
        """Nothing changes in the queues, the zone plays one after another and the position is 0 throughout: the time alone goes by.
        Also for one who comes back with the last id they had."""
        for most in (1, 3):
            with self.subTest(zone_running_max=most):
                first, running, other, turn = self.waiting(11.0, zone_running_max=most)
                self.assertEqual(turn, {**turn, "position": 0, "starts_in": 20})
                path = f"/play/v1/turns/{turn['id']}/events"
                thread, box = self.stream_in_background(other, path)
                told, began = [], time.monotonic()
                while time.monotonic() - began < 13:                       # (as a page that has no stream asks)
                    said = self.seen(other, turn)
                    word = said.get("starts_in", "late" if said.get("starts_late") else None)
                    if not told or told[-1] != word:
                        told.append(word)
                    time.sleep(0.1)
                self.assertEqual(told, [20, 10, "late"])
                (last,) = self.events(other, path, last=2, stop_after=1)[2]
                self.assertEqual((last["id"], last["data"]), (3, {"position": 0, "starts_late": True}))
                self.door.set()
                self.assertEqual(self.wait_turn(other, turn["id"])["status"], "committed")
                thread.join(20)
                self.assertEqual([(e["id"], e["data"]) for e in box["result"][2] if e["event"] == "queued"],
                                 [(1, {"position": 0, "starts_in": 20}), (2, {"position": 0, "starts_in": 10}), (3, {"position": 0, "starts_late": True})])
                self.wait_turn(first, running["id"])
                self.tearDown(), self.doCleanups(), self.setUp()

    def test_a_wait_reckons_with_the_end_of_a_day_as_the_queue_does(self):
        """The next has the zone to itself: it waits for whoever runs there, though there is room, and the others for it."""
        self.start(zone_running_max=3, max_running_turns=4)
        crowd = self.crowd(4)
        with self.service.lock:
            self.service.usual.extend([25.0] * play_module.USUAL_LEAST)
        self.door.clear()
        turns = [self.send(crowd[0])]
        self.until(lambda: self.at_door)
        self.service.world.advance_clock(24 * 60)
        turns += [self.send(c) for c in crowd[1:]]
        self.assertEqual([(t["position"], t.get("starts_in")) for t in turns], [(0, None), (1, 30), (2, 50), (2, 50)])
        self.door.set()
        for c, t in zip(crowd, turns):
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_nothing_a_player_said_is_left_in_the_process_when_it_is_deleted(self):
        """Of a turn that was waiting, reckoned with and cancelled, and of one that was played; nobody asks for a wait afterwards."""
        words = [f"{secrets.token_hex(8)}" for _ in range(2)]
        _, _, other, turn = self.waiting(25.0)
        self.assertEqual(other.call("DELETE", f"/play/v1/turns/{turn['id']}")[0], 200)
        waited = self.send(other, f"#look 我說{words[0]}")
        self.assertEqual(waited["starts_in"], 30)
        self.assertEqual(self.seen(other, waited)["starts_in"], 30)
        self.assertTrue(self.kept(words[0]))                                  # (it is looked for where it would be)
        self.assertEqual(other.call("DELETE", f"/play/v1/turns/{waited['id']}")[0], 200)
        self.door.set()
        self.until(lambda: not self.service.running)
        self.assertEqual(self.play_turn(other, f"#look 我說{words[1]}")["status"], "committed")
        self.service.delete_actions(other.player_id)
        self.asked.clear(), self.at_door.clear()
        self.model.calls.clear()
        for word in words:
            self.assertEqual(self.kept(word), [])

    @staticmethod
    def kept(word: str) -> list[str]:
        """What in this process holds a text with `word` in it, but the test itself. (A dict of plain values is known to nobody but its
        holder: what is held is followed to the end.)"""
        gc.collect()
        frames = {id(sys._getframe()), id(sys._getframe(1))}
        todo, met, found = [o for o in gc.get_objects() if id(o) not in frames], set(), []
        met.update(map(id, todo), frames, (id(todo), id(met), id(found)))
        while todo:
            holder = todo.pop()
            for held in gc.get_referents(holder):
                if type(held) in (str, bytes):
                    if (word if type(held) is str else word.encode()) in held and held != word:
                        found.append(f"{type(holder).__name__}: {str(held)[:80]}")
                elif id(held) not in met:
                    met.add(id(held))
                    todo.append(held)
        return found

    def test_a_wait_at_an_exact_ten_is_not_rounded_up_before_the_first_turn_begins(self):
        self.start(zone_running_max=1, max_running_turns=3)
        crowd = self.crowd(3)
        with self.service.lock:
            self.service.usual.extend([25.0] * play_module.USUAL_LEAST)
        ready, run = threading.Event(), self.service._run

        def delayed(*args, **kw):
            ready.wait(10)
            return run(*args, **kw)

        try:
            with mock.patch.object(self.service, "_run", delayed):
                turns = [self.send(c) for c in crowd]
        finally:
            ready.set()
        self.assertEqual((turns[2]["position"], turns[2]["starts_in"]), (2, 50))
        for c, t in zip(crowd, turns):
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_a_wait_is_told_by_the_zones_own_limit_too(self):
        self.start(zone_running_max=1, max_running_turns=3)
        crowd = self.crowd(3)
        with self.service.lock:
            self.service.usual.extend([25.0] * play_module.USUAL_LEAST)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.assertEqual([(t["position"], t.get("starts_in")) for t in turns], [(0, None), (1, 30), (2, 50)])
        self.door.set()
        for c, t in zip(crowd, turns):
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_the_turn_of_a_days_end_has_the_zone_to_itself_and_the_others_wait_in_the_queue(self):
        self.start(zone_running_max=4, max_running_turns=8, npc_memory_tier="COMPANION")
        crowd = self.crowd(4)
        for c in crowd:
            self.play_turn(c, "#secret 我和船家說悄悄話")
        self.service.world.advance_clock(24 * 60)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.until(lambda: len(self.at_door) == 1)
        time.sleep(0.2)
        self.assertEqual([self.seen(c, t)["status"] for c, t in zip(crowd, turns)], ["running", "queued", "queued", "queued"])
        self.assertEqual([self.seen(c, t)["position"] for c, t in zip(crowd[1:], turns[1:])], [1, 1, 1])     # that one alone has to end
        self.door.set()
        for c, t in zip(crowd, turns):
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")
        self.assertFalse(self.service.world.day_owed("zone-a"))

    def test_nobody_begins_beside_the_turn_of_a_days_end_while_it_is_being_written(self):
        """The world says the day is handled as soon as that turn is let commit; it has the zone to itself until it is over."""
        self.start(zone_running_max=2, max_running_turns=8, npc_memory_tier="COMPANION")
        a, b = self.crowd(2)
        self.play_turn(a, "#secret 我和船家說悄悄話")
        self.service.world.advance_clock(24 * 60)
        self.door.clear()
        first = self.send(a)
        self.until(lambda: len(self.at_door) == 1)
        late = self.send(b)
        self.assertEqual((late["status"], late["position"]), ("queued", 1))
        staged, go_on, real = threading.Event(), threading.Event(), self.service.world._finish_commit
        self.addCleanup(go_on.set)

        def finish(*args):
            staged.set()
            go_on.wait(20)
            return real(*args)
        with unittest.mock.patch.object(self.service.world, "_finish_commit", finish):
            self.door.set()
            self.assertTrue(staged.wait(10))
            self.assertFalse(self.service.world.day_owed("zone-a"))
            with self.service.lock:
                self.service._schedule()
                turn = next(t for t in self.service.queues["zone-a"] if t.id == late["id"])
                self.assertEqual((turn.status, self.service._position(turn)), ("queued", 1))
            go_on.set()
            self.assertEqual([self.wait_turn(c, t["id"])["status"] for c, t in ((a, first), (b, late))], ["committed"] * 2)

    def test_nobody_begins_beside_a_save_that_runs_past_its_time(self):
        """It left the pool, not the zone: the others of the zone wait in the queue, by the queue's own time-out, and another zone goes on."""
        self.start(zone_running_max=2, max_running_turns=1, turn_timeout_seconds=1, queue_timeout_seconds=30)
        (a, b, c), (other,) = self.crowd(3), self.crowd(1, "zone-b", first=3)
        save, real, held = self.service.world.save, self.service.world.save.write_world, threading.Event()
        self.addCleanup(held.set)

        def slow(data):
            save.write_world = real
            held.wait(20)
            return real(data)
        save.write_world = slow
        first, second, third = (self.send(x) for x in (a, b, c))
        self.until(lambda: self.seen(a, first).get("commit_unknown"))
        self.assertEqual(self.service.running, set())                 # the pool has room
        time.sleep(0.3)
        self.assertEqual([(t["status"], t["position"]) for t in (self.seen(b, second), self.seen(c, third))], [("queued", 1), ("queued", 1)])
        elsewhere = self.send(other)
        self.until(lambda: self.seen(other, elsewhere)["status"] == "running")
        held.set()
        for client, turn in ((a, first), (b, second), (c, third), (other, elsewhere)):
            self.assertEqual(self.wait_turn(client, turn["id"])["status"], "committed")

    def test_the_ids_of_a_stream_only_go_up_when_a_day_ends(self):
        """Three run and two wait; the day ends, and there is more to wait for than before: a client that comes back with the last id
        it had is told, and every id is a new one."""
        self.start(zone_running_max=3, max_running_turns=8, max_streams_per_player=6)
        crowd = self.crowd(5)
        self.door.clear()
        turns = [self.send(c) for c in crowd]
        self.until(lambda: len(self.at_door) == 3)
        last, path = crowd[4], f"/play/v1/turns/{turns[4]['id']}/events"
        got = self.events(last, path, stop_after=1)[2]
        self.assertEqual([(e["id"], e["data"]["position"]) for e in got], [(1, 2)])
        thread, box = self.stream_in_background(last, path)
        time.sleep(0.2)
        self.service.world.advance_clock(24 * 60)
        with self.service.lock:
            self.service.lock.notify_all()
        again = self.events(last, path, last=1, stop_after=1)[2]          # (all three, then the one that has the zone to itself)
        self.assertEqual([(e["id"], e["data"]["position"]) for e in again], [(2, 4)])
        self.door.set()
        self.assertEqual(self.wait_turn(last, turns[4]["id"])["status"], "committed")
        thread.join(20)
        ids = [e["id"] for e in box["result"][2]]
        self.assertEqual((ids, len(set(ids))), (sorted(ids), len(ids)))
        queued = [e for e in box["result"][2] if e["event"] == "queued"]
        self.assertEqual([e["data"]["position"] for e in queued[:2]], [2, 4])
        self.assertLess(queued[-1]["id"], 1001)
        for c, t in zip(crowd, turns):
            self.wait_turn(c, t["id"])

    def test_whoever_comes_after_the_turn_of_a_days_end_is_told_to_wait_before_it_began(self):
        """The pool is taken by another zone, a day is owed and nobody runs here: the first waits for no one here, the others for it."""
        self.start(zone_running_max=3, max_running_turns=1)
        (other,), crowd = self.crowd(1, "zone-b"), self.crowd(5, first=1)
        self.door.clear()
        away = self.send(other)
        self.until(lambda: self.at_door)
        self.service.world.advance_clock(24 * 60)
        turns = [self.send(c) for c in crowd]
        self.assertEqual([self.seen(c, t)["position"] for c, t in zip(crowd, turns)], [0, 1, 1, 1, 2])
        self.door.set()
        for c, t in [(other, away), *zip(crowd, turns)]:
            self.assertEqual(self.wait_turn(c, t["id"])["status"], "committed")

    def test_what_may_be_said(self):
        self.assertEqual(PlaySettings().zone_running_max, 1)
        self.assertEqual(play_from_config({"zone_running_max": 12}).check().zone_running_max, 12)
        for bad in (0, -1):
            with self.assertRaisesRegex(ValueError, "zone_running_max"):
                play_from_config({"zone_running_max": bad}).check()
        for bad in ("2", True, 1.5):
            with self.assertRaisesRegex(ValueError, "zone_running_max"):
                play_from_config({"zone_running_max": bad})


class SameThingTests(CrowdCase):
    LINE = "#relic 我打開工具間的木箱找銅盤"

    def race(self, **play):
        self.start(zone_running_max=2, max_running_turns=4, **{"rate_limits": RateLimits(enabled=True), **play})
        two = self.crowd(2)
        self.door.clear()
        turns = [self.send(c, self.LINE) for c in two]
        self.until(lambda: len(self.at_door) == 2)       # both have their plan: each is to find it
        return two, turns

    def test_one_has_it_and_the_other_is_told_a_story_in_which_it_is_gone(self):
        two, turns = self.race()
        real = self.model.scripts["#relic"]
        self.model.scripts[SEC_MEANWHILE] = (dict(real[0], set_flags=[], beat="木箱已經空了"), scene("木箱的蓋子敞著，裡頭什麼也沒有。"))
        self.door.set()
        ended = [self.wait_turn(c, t["id"]) for c, t in zip(two, turns)]
        self.assertEqual([t["status"] for t in ended], ["committed"] * 2)
        gone = [("什麼也沒有" in t["narration"], "躺著一只銅盤" in t["narration"]) for t in ended]
        self.assertEqual(sorted(gone), [(False, True), (True, False)])
        self.assertEqual(self.service.world.layer.turn, 2)
        self.assertIn("a turn is played again, the world had changed", self.log.getvalue())
        for client in two:                               # a turn is one turn of the day's, however often it was played
            self.assertEqual(client.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"], 199)
        late = two[gone.index((True, False))]
        again = [text for name, text in self.asked if SEC_MEANWHILE in text]
        self.assertEqual(len(again), 2)
        first = two[gone.index((False, True))]
        for text in again:
            for word in (first.player_id, NAMES[two.index(first)], late.player_id):
                self.assertNotIn(word, text)
        self.assertNotIn("躺著一只銅盤", json.dumps(late.call("GET", "/play/v1/turns?limit=50")[3], ensure_ascii=False))

    def test_without_the_time_for_another_it_is_void_and_says_why(self):
        """Its models took more than half of what it had."""
        two, turns = self.race(turn_timeout_seconds=6)
        time.sleep(2.6)
        self.door.set()
        ended = sorted((self.wait_turn(c, t["id"]) for c, t in zip(two, turns)), key=lambda t: t["status"])
        self.assertEqual([t["status"] for t in ended], ["committed", "voided"])
        self.assertEqual(ended[1]["error"]["code"], "revalidation_failed")
        self.assertNotIn("played again", self.log.getvalue())

    def test_cancelled_while_it_is_played_again(self):
        """Nothing of either time is left, and the quota is as for any cancelled turn."""
        two, turns = self.race()
        self.once_more = threading.Event()
        self.addCleanup(self.once_more.set)
        self.door.set()
        self.until(lambda: any(SEC_MEANWHILE in text for _, text in self.asked))
        late = next(i for i in range(2) if self.seen(two[i], turns[i])["status"] == "running")
        self.assertEqual(self.wait_turn(two[1 - late], turns[1 - late]["id"])["status"], "committed")
        self.assertIn(two[late].call("DELETE", f"/play/v1/turns/{turns[late]['id']}")[0], (200, 202))
        ended = self.wait_turn(two[late], turns[late]["id"])
        self.assertEqual((ended["status"], ended["error"]["code"]), ("voided", "cancelled"))
        self.assertEqual((self.service.world.layer.turn, self.service.world.players[two[late].player_id].turns), (1, 0))

    def test_the_time_of_a_crowd_is_the_time_of_a_few(self):
        """Twelve in one zone, a model that takes a while: about three rounds of it, not twelve."""
        self.start(zone_running_max=4, max_running_turns=4)
        crowd = self.crowd(12)
        real = self.model.chat_json
        self.model.chat_json = lambda *a, **kw: (time.sleep(0.15), real(*a, **kw))[1]
        began = time.monotonic()
        turns = [self.send(c) for c in crowd]
        for c, t in zip(crowd, turns):
            self.assertEqual(self.wait_turn(c, t["id"], timeout=30)["status"], "committed")
        self.assertLess(time.monotonic() - began, 12 * 0.3 * 0.7)


class EventTests(LivingCase, CrowdCase):
    """An event of the zone everybody is in: it goes on, or is stopped, while their scenes are being written."""

    CALL, SAFE = "入夜以後請不要靠近石階。", "石階可以走了。"

    def setUp(self):
        super().setUp()
        folder = self.pack / "zones" / "zone-a" / "events"
        folder.mkdir()
        (folder / "tide.yaml").write_text(json.dumps({
            "schema": "the-seed/world-event/v1", "event_id": "tide", "title": "水不動的那幾天",
            "counts": {"lit": {"name": "點燈的人", "goal": 2, "flags": ["lantern_lit"]}}, "stages": [
                {"id": "calm", "minutes": 500, "signs": [{"say": "水面平得像鏡子。"}], "done_when": {"counts": ["lit"]}},
                {"id": "alarm", "minutes": 500, "signs": [{"say": "水面底下有什麼繞著船底轉。"}], "announce": self.CALL},
                {"id": "after", "minutes": 500, "closing": True, "signs": [{"say": "水又開始拍石階了。"}], "announce": self.SAFE}]}, ensure_ascii=False), "utf-8")
        (folder.parent / "quests" / "watch.md").write_text(
            '---\nquest_id: "watch"\ntitle: "守住石階"\ntype: "side_story"\nzone_id: "zone-a"\nduring: ["tide/calm"]\n'
            'flag_rules:\n  steps_kept: {trigger: "玩家攔住要下水的人"}\n---\n\n攔住人就好。\n', "utf-8")
        self.model.scripts["#keep"] = (plan("攔住要下水的人", [], ["steps_kept"]), scene("你伸手攔住了他。"))
        self.model.scripts[SEC_MEANWHILE] = (plan("石階上已經沒有人了"), scene("石階上空蕩蕩的，水聲低低的。"))

    def said(self, client) -> list[str]:
        return [item["text"] for item in client.call("GET", "/play/v1/announcements")[3]["items"]]

    def written(self, *lines) -> tuple[list, list]:
        """So many players, each with a line of their own, their scenes all being written."""
        self.start(zone_running_max=4, max_running_turns=8)
        self.admin("event-start", event="tide")
        crowd = self.crowd(len(lines))
        self.door.clear()
        turns = [self.send(c, line) for c, line in zip(crowd, lines)]
        self.until(lambda: len(self.at_door) == len(lines))
        return crowd, turns

    def test_the_last_two_who_count_and_one_whose_stage_they_end_all_at_once(self):
        crowd, turns = self.written("#lit 我點燈", "#lit 我也點燈", "#keep 我攔住他")
        self.assertEqual(sum("水面平得像鏡子" in text for text in self.at_door), 3)
        self.door.set()
        ended = [self.wait_turn(c, t["id"]) for c, t in zip(crowd, turns)]
        self.assertEqual([t["status"] for t in ended], ["committed"] * 3)
        event = self.admin("world")["event"]
        self.assertEqual((event["stage"], event["counts"], self.said(crowd[0])), ("alarm", {"lit": 2}, [self.CALL]))
        kept = "你伸手攔住了他" in ended[2]["narration"]              # who keeps the steps may have been first of the three, or was asked again
        again = [text for _, text in self.asked if SEC_MEANWHILE in text]
        self.assertEqual(len(again), 0 if kept else 2)
        for text in again:
            now = text.rsplit(SEC_MEANWHILE, 1)[0].rsplit("【引擎狀態】", 1)[1]
            self.assertIn("水面底下有什麼繞著船底轉", now)
            self.assertNotIn("水面平得像鏡子", now)
            self.assertNotIn("守住石階", now)
        self.restart(zone_running_max=4)
        self.assertEqual(self.admin("world")["event"], event)

    def test_a_stop_while_they_write_is_done_at_once_and_what_they_commit_does_not_undo_it(self):
        crowd, turns = self.written("#lit 我點燈", "#lit 我也點燈", "#look 我四處看看")
        mark = next(play_admin.event_mark(zid, living["event"]) for zid, living in self.service.world.committed_layer().living.items() if "event" in living)
        self.assertEqual(self.admin("event-stop", only={"event": mark})["event"]["stage"], "after")          # (nobody has to end first)
        self.assertEqual([self.seen(c, t)["status"] for c, t in zip(crowd, turns)], ["running"] * 3)
        self.door.set()
        self.assertEqual([self.wait_turn(c, t["id"])["status"] for c, t in zip(crowd, turns)], ["committed"] * 3)
        event = self.admin("world")["event"]
        self.assertEqual((event["stage"], event["stopped"], self.said(crowd[0])), ("after", True, [self.SAFE]))
        with self.assertRaisesRegex(ValueError, "^event_changed: "):
            self.admin("event-stop", only={"event": mark})
        self.assertNotIn("a turn is played again", self.log.getvalue())            # what they do holds in the stage that closes too

    def test_a_page_shows_the_weather_the_event_brings_whatever_the_pace(self):
        path = self.pack / "zones" / "zone-a" / "events" / "tide.yaml"
        data = json.loads(path.read_text("utf-8"))
        data["stages"][0]["weather"] = "salt_haze"
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        env = path.parent.parent / "environment.yaml"             # and a dusk that the clock passes over
        env.write_text(env.read_text("utf-8") + CYCLE, "utf-8")
        for card in (path.parent.parent / "npcs").glob("*.md"):
            text = card.read_text("utf-8")
            for old, new in (("morning:", "day:"), ("afternoon:", "late:"), ("evening:", "dusk:")):
                text = text.replace(f"    {old}", f"    {new}")
            card.write_text(text, "utf-8")
        (path.parent.parent / "routine.json").write_text(json.dumps({"schema": "the-seed/routine/v1", "groups": [
            {"id": "geese", "name": "灰雁", "plan": [{"phase": phase, "say": f"灰雁在{phase}。"} for phase in ("day", "late", "dusk", "night")]}]}, ensure_ascii=False), "utf-8")
        self.start(world_clock_seconds=55, world_clock_minutes=5, weather_minutes=180, weather_stay_percent=30)
        self.assertIn("the clock may pass over these phases of zone-a", self.log.getvalue())
        (a,) = self.crowd(1)
        self.service.world.advance_clock(655)
        self.admin("event-start", event="tide")
        for period in ("late", "late", "night", "night"):         # 655, 660, 665, 670
            page = a.call("GET", "/play/v1/world")[3]
            here, hour = page["here"], self.service.world.hour("zone-a")
            self.assertEqual((here["weather"], here["period"], page["world"]["weather"], page["world"]["clock"]["period"]), ("salt_haze", period) * 2)
            self.assertEqual([one["period"] for one in here["ahead"]], [phase.id for phase, _ in hour.phases_ahead()])
            self.assertNotIn("dusk", [one["period"] for one in here["ahead"]])
            self.asked.clear()
            self.assertEqual(self.play_turn(a, "#look 我坐著等到夜晚")["status"], "committed")
            for _, request in self.asked:
                told = json.loads(request.split(SEC_WAITING + "\n", 1)[1].split("\n", 1)[0])
                self.assertEqual(told["還要多久"], {phase.name: long_text(next(one["minutes"] for one in here["ahead"] if one["period"] == phase.id))
                                                for phase in hour.phases if phase.id in [one["period"] for one in here["ahead"]]})
                self.assertIn('"天氣": "salt_haze"', request)
                self.assertIn(f"灰雁在{period}。", request)
                for never in ("黃昏", "灰雁在dusk"):
                    self.assertNotIn(never, request)
            self.service.world.advance_clock(5)


if __name__ == "__main__":
    unittest.main()
