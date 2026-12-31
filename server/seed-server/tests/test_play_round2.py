#!/usr/bin/env python3
"""The play API (RFC-0004) after its second review: model calls a turn gave up on are bounded server-wide and per
player whatever the rate limits say; a turn the world wrote is never left voided (the world's own word decides, a world
that must be opened again is opened at once, and the reopen corrects a record that said otherwise); the travel gate
skips closed zones; the narration kept in a player layer follows the retention by the time of its turn; a save past
the turn's time leaves the pool; a deletion that could not write says so and reaches the set-aside copies; a stop
between a move's two writes is mended at the start.

    python server/seed-server/tests/test_play_round2.py
"""

from __future__ import annotations

import json
import os
import shutil
import sys
import threading
import time
import unittest
import uuid
from dataclasses import replace
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402 - its SignInTests by the module, so they are not collected again here
from test_play import DAY, PACK, EchoSupport, PlayCase, StoryModel, header, plan, scene  # noqa: E402

from theseed.session.shared import WorldNeedsReopen  # noqa: E402
from theseed.memory import MemoryRuleError  # noqa: E402
from theseed.world.pack import PackZonesError  # noqa: E402
from theseed_server import play as play_module  # noqa: E402
from theseed_server.play_admin import DONE, INBOX, TAKEN, execute  # noqa: E402
from theseed_server.play_store import encode  # noqa: E402
from theseed_server.play_support import PersonaError, load_persona  # noqa: E402
from theseed_server.play_store import StoreError  # noqa: E402
from theseed_server.settings import PlayTravel, RateLimits, play_from_config  # noqa: E402


def model_threads() -> int:
    return sum(1 for t in threading.enumerate() if t.name == "seed-play-model" and t.is_alive())


class SlowUpstream(StoryModel):
    """A model whose every call waits for `release` (an upstream that answers late), counting the calls in progress
    and the most there ever were at once."""

    def __init__(self):
        super().__init__()
        self.release = threading.Event()
        self.in_flight = 0
        self.most = 0
        self.count_lock = threading.Lock()

    def chat_json(self, messages, schema, name, temperature=None):
        with self.count_lock:
            self.in_flight += 1
            self.most = max(self.most, self.in_flight)
        try:
            self.release.wait(30)
            return super().chat_json(messages, schema, name, temperature)
        finally:
            with self.count_lock:
                self.in_flight -= 1


# --------------------------------------------------------------------------- model calls given up on


class ModelCallTests(PlayCase):
    def setUp(self):
        super().setUp()
        self.model = SlowUpstream()
        self.addCleanup(self.model.release.set)

    def started(self, client, turn_id):
        return self.wait_turn(client, turn_id, statuses=("running",))

    def test_a_cancel_loop_never_runs_more_model_calls_than_the_ceiling(self):
        """A player sends a turn, cancels it once it runs, and sends again at once, with the rate limits off: the call
        they gave up runs on upstream, so their next turn is 503 server_busy until it returns; and over many players
        the calls running upstream (and their threads) never pass model_call_factor x max_running_turns, the next turn
        being 503 server_busy once they are all taken."""
        self.start(max_running_turns=1, model_call_factor=2)
        self.assertEqual(self.service.calls.limit, 2)
        players = [self.player(str(1001 + i), name) for i, name in enumerate(("阿石", "小滿", "阿青"))]
        for client in players[:2]:
            turn_id = self.act(client, "#look 看看")[3]["turn"]["id"]
            self.started(client, turn_id)
            self.assertTrue(self.wait_for(lambda: self.model.in_flight >= 1))
            self.assertEqual(client.call("DELETE", f"/play/v1/turns/{turn_id}")[0], 202)
            turn = self.wait_turn(client, turn_id)
            self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "cancelled"))
            again = self.assert_error(self.act(client, "#look 再看看"), 503, "server_busy")
            self.assertIn("上一個回合", again["message"])
        self.assertEqual(self.model.in_flight, 2)
        self.assertLessEqual(model_threads(), 2)
        busy = self.assert_error(self.act(players[2], "#look 看看"), 503, "server_busy")       # the ceiling
        self.assertNotIn("上一個回合", busy["message"])
        self.assertEqual(self.model.most, 2)
        self.model.release.set()                    # the upstream answers: the slots are free again
        self.assertTrue(self.wait_for(lambda: not self.service.calls.live))
        self.assertEqual(self.play_turn(players[0], "#look 再看看")["status"], "committed")
        self.assertEqual(self.play_turn(players[2], "#look 看看")["status"], "committed")
        self.assertLessEqual(self.model.most, 2)

    def test_a_turn_waits_for_a_free_model_call_and_ends_by_its_deadline(self):
        """With every slot held by calls given up on, a turn that was let in (a slot freed meanwhile) waits for one,
        and is voided turn_timeout at its deadline if none frees: it never starts a call past the ceiling."""
        self.start(max_running_turns=1, model_call_factor=1, turn_timeout_seconds=1.2)
        a = self.player("1001", "阿石")
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        turn = self.wait_turn(a, turn_id)
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "turn_timeout"))
        self.assertEqual(self.model.in_flight, 1)                # given up, still running upstream
        calls = self.service.calls
        slot = calls.take("p_other", threading.Event(), time.monotonic() + 1)
        self.assertIsNone(slot)                                  # full: a new call is refused its slot
        self.model.release.set()
        self.assertTrue(self.wait_for(lambda: not calls.live and not calls.left_by()))

    def test_the_ceiling_is_a_setting_of_its_own(self):
        settings = play_from_config({"model_call_factor": 3, "max_running_turns": 2})
        self.assertEqual(settings.max_model_calls, 6)
        for bad in (0, 9):
            with self.subTest(factor=bad), self.assertRaises(ValueError):
                replace(settings, model_call_factor=bad).check()

    def wait_for(self, condition, timeout=10.0) -> bool:
        deadline = time.monotonic() + timeout
        while time.monotonic() < deadline:
            if condition():
                return True
            time.sleep(0.02)
        return False


def wait_for(condition, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------------- a turn the world wrote is never voided


class WorldWordTests(PlayCase):
    def interrupt_after_the_rename(self, *, read_back_fails: bool):
        """world.json is replaced, then the write is interrupted; reading it back fails or not."""
        save = self.service.world.save
        real_write, real_read = save.write_world, save.read_world

        def write_then_interrupt(data):
            real_write(data)
            raise KeyboardInterrupt

        def unreadable():
            raise OSError(5, "I/O error")
        save.write_world = write_then_interrupt
        if read_back_fails:
            save.read_world = unreadable
        return lambda: (setattr(save, "write_world", real_write), setattr(save, "read_world", real_read))

    def test_an_interrupt_the_world_cannot_judge_is_commit_unknown_and_the_reopen_commits_it(self):
        """The world's file was replaced and then the write interrupted, and world.json could not be read back: the
        world puts its old layer back in memory and says it must be opened again. The turn is never reported voided:
        it says commit_unknown, the world is opened again at once (no other request needed), and the disk's commit
        mark makes it committed, with its narration, its flag in the world and a stream that ends committed."""
        self.start()
        a = self.player("1001", "阿石")
        self.interrupt_after_the_rename(read_back_fails=True)
        reopened = threading.Event()
        real_reopen = self.service._reopen

        def held_reopen():
            reopened.wait(10)                     # the test looks at the turn before the world is open again
            real_reopen()
        self.service._reopen = held_reopen
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn_id].rec.get("commit_unknown")))
        turn = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
        self.assertEqual((turn["status"], turn["commit_unknown"]["code"]), ("running", "commit_unknown"))
        self.assertIsNotNone(self.service.world_down)
        self.assert_error(a.call("DELETE", f"/play/v1/turns/{turn_id}"), 409, "commit_unknown")
        reopened.set()
        turn = self.wait_turn(a, turn_id)
        self.assertEqual(turn["status"], "committed")
        self.assertIn("銅鐘低低地響了", turn["narration"])
        self.assertIsNone(self.service.world_down)
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})
        _, _, events = self.events(a, f"/play/v1/turns/{turn_id}/events")
        self.assertEqual([e["event"] for e in events][-1], "committed")
        self.assertNotIn("voided", [e["event"] for e in events])
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_turn_that_a_world_to_be_opened_again_let_go_broke_no_rule(self):
        """The world finds, while a model answers this turn, that it must be opened again, and the service has not heard of it yet:
        nothing was wrong with what the player did."""
        self.start()
        a = self.player("1001", "阿石")
        real = self.model.chat_json
        for step in ("turn_plan", "turn"):
            with self.subTest(step):
                def meanwhile(messages, schema, name, temperature=None, step=step):
                    reply = real(messages, schema, name, temperature)
                    if name == step:
                        self.service.world.needs_reopen = "a test"
                    return reply
                self.model.chat_json = meanwhile
                turn = self.play_turn(a, "#look 看看")
                self.model.chat_json = real
                self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "internal"))
                self.service._world_failed(WorldNeedsReopen("a test"))
                self.assertTrue(wait_for(lambda: self.service.world_down is None and self.service.world.needs_reopen is None))
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_an_interrupt_the_world_reads_back_as_written_is_committed(self):
        """The same interrupt, world.json read back as written: the world installed the turn, so it is committed at
        once and the world needs no reopen."""
        self.start()
        a = self.player("1001", "阿石")
        self.interrupt_after_the_rename(read_back_fails=False)
        turn = self.play_turn(a, "#bell 敲鐘")
        self.assertEqual(turn["status"], "committed")
        self.assertIsNone(self.service.world_down)

    def test_a_turn_recorded_voided_that_the_world_holds_is_committed_at_the_start_and_by_a_reopen(self):
        """A record that says voided while the world holds the turn's commit mark (what an older server or an
        interrupt left): the next start corrects it to committed, as does a reopen of the world; its stream, resumed
        after the voided event it sent, goes on with the narration."""
        self.start()
        a = self.player("1001", "阿石")
        turn_id = self.play_turn(a, "#bell 敲鐘")["id"]
        narration = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]["narration"]
        path = self.base / "data" / "play" / "turns" / f"{a.player_id}.json"

        def recorded_voided():
            data = json.loads(path.read_text("utf-8"))
            data["turns"][0].update(status="voided", narration=None, state=None,
                                    error={"code": "internal", "message": "x"})
            path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        recorded_voided()
        self.restart()
        turn = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
        self.assertEqual((turn["status"], turn["narration"]), ("committed", narration))
        self.assertEqual(turn["corrected"]["code"], "corrected")                # the record says it was corrected
        _, _, events = self.events(a, f"/play/v1/turns/{turn_id}/events", last=play_module.END_ID)
        self.assertEqual((events[0]["id"], events[0]["event"], events[0]["data"]["code"]),
                         (play_module.END_ID + 1, "corrected", "corrected"))   # right past the voided it sent
        self.assertEqual(events[1]["id"], play_module.END_ID + 2)
        self.assertEqual([e["event"] for e in events][-1], "committed")
        self.assertEqual("".join(e["data"]["text"] for e in events if e["event"] == "narration"), narration)
        ids = [e["id"] for e in events]
        self.assertEqual(ids, sorted(set(ids)))
        _, _, fresh = self.events(a, f"/play/v1/turns/{turn_id}/events")            # a first connection too
        self.assertIn("corrected", [e["event"] for e in fresh])

        # the same by a reopen
        self.stopper()
        recorded_voided()
        self.start()
        record = self.service.turn_index[turn_id].rec
        record.update(status="committed")                       # the start corrected it; make it voided again
        record.update(status="voided", narration=None, error={"code": "internal", "message": "x"})
        self.service._world_failed(WorldNeedsReopen("a test"))
        self.assertTrue(wait_for(lambda: self.service.world_down is None))
        turn = a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]
        self.assertEqual((turn["status"], turn["narration"]), ("committed", narration))
        self.assertEqual(turn["corrected"]["code"], "corrected")
        normal = self.play_turn(a, "#look 看看")                                     # a turn never voided: no notice
        self.assertNotIn("corrected", normal)


# --------------------------------------------------------------------------- the travel gate's open zones


def four_zone_pack(base: Path) -> Path:
    """The shared-world example pack with two more zones after zone-b (zone-c 崩落的石橋, zone-d 霧中的高塔)."""
    pack = base / "pack"
    shutil.copytree(PACK, pack)
    for zid, name in (("zone-c", "崩落的石橋"), ("zone-d", "霧中的高塔")):
        shutil.copytree(pack / "zones" / "zone-b", pack / "zones" / zid)
        for path in (pack / "zones" / zid).rglob("*"):
            if path.is_file():
                text = path.read_text("utf-8")
                path.write_text(text.replace("zone-b", zid).replace("望潮集", name)
                                .replace("q-b-tide", f"q-{zid[-1]}-tide"), "utf-8")
    manifest = pack / "world-pack.yaml"
    manifest.write_text(manifest.read_text("utf-8").replace("total_zones: 2", "total_zones: 4"), "utf-8")
    return pack


class TravelGateTests(PlayCase):
    def setUp(self):
        super().setUp()
        self.pack = four_zone_pack(self.base)

    def settings(self, **play):
        return replace(super().settings(**play), root=self.pack)

    def gate(self, client) -> list[str]:
        return [d["zone_id"] for d in client.call("GET", "/play/v1/me")[3]["me"]["travel"]["destinations"]]

    def test_the_next_destination_is_the_next_open_zone(self):
        """play.travel.closed_zones closes zone-c: from zone-b the gate offers zone-d (the next open zone after the
        furthest visited), never zone-c, and a travel to zone-c is 422 invalid_destination. An operator may still move
        a player there; a zone they have been to stays on their gate, as the web client's fake server does."""
        self.start(travel=PlayTravel(closed_zones=("zone-c",)))
        a = self.player("1001", "阿石")
        self.assertEqual(self.gate(a), ["zone-b"])
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.assertEqual(self.gate(a), ["zone-a", "zone-d"])
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-c"}), 422, "invalid_destination")
        me = a.call("POST", "/play/v1/travel", {"zone_id": "zone-d"})[3]["me"]
        self.assertEqual(me["location"]["zone"], "zone-d")
        self.assertEqual(self.gate(a), ["zone-a", "zone-b"])                   # nothing after zone-d
        b = self.player("1002", "小滿")
        self.service.move_player(b.player_id, "zone-c")                       # an operator's move
        self.assertEqual(self.gate(b), ["zone-a", "zone-d"])
        self.assertEqual(b.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        self.assertEqual(self.gate(b), ["zone-c", "zone-d"])

    def test_a_closed_zone_is_named_to_no_model(self):
        """A request says of a zone the player names that it is there and can be gone to; of a closed one it says what it says
        of a name nobody has."""
        self.start(travel=PlayTravel(closed_zones=("zone-c",)))
        a = self.player("1001", "阿石")
        real, asked = self.model.chat_json, []

        def kept(messages, schema, name, temperature=None):
            asked.append(messages[-1]["content"])
            return real(messages, schema, name, temperature)
        self.model.chat_json = kept
        for zid, told in (("zone-b", True), ("zone-c", False), ("zone-d", True)):
            asked.clear()
            name = self.service.zones[zid].name
            self.assertEqual(self.play_turn(a, f"#look 我想去{name}")["status"], "committed")
            self.assertEqual([("【別的區域" in text) for text in asked], [told] * 2, zid)

    def test_without_closed_zones_every_zone_is_open(self):
        self.start()
        a = self.player("1001", "阿石")
        a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.assertEqual(self.gate(a), ["zone-a", "zone-c"])

    def marked(self, client) -> dict[str, tuple[bool, bool]]:
        """Each destination of theirs -> (whether they have been there, whether it is marked as past their own way)."""
        found = client.call("GET", "/play/v1/me")[3]["me"]["travel"]["destinations"]
        for d in found:
            self.assertEqual(set(d) - {"direct"}, {"zone_id", "name", "visited"})
            self.assertIs(d.get("direct", True), True)                    # said only where it holds
        return {d["zone_id"]: (d["visited"], "direct" in d) for d in found}

    def go(self, client, zone: str) -> None:
        self.clock[0] += 61
        self.assertEqual(client.call("POST", "/play/v1/travel", {"zone_id": zone})[0], 200)

    def test_a_zone_open_to_all_is_reached_at_once_and_opens_nothing_after_it(self):
        """play.travel.open_zones: zone-c, from the first zone on. Having been there is no progress, whatever they do there,
        across a restart and with the setting gone; the way back is always there. Come to on their own way it counts."""
        open_c = {"travel": PlayTravel(open_zones=("zone-c",))}
        self.start(**open_c)
        a = self.player("1001", "阿石")
        self.assertEqual(self.marked(a), {"zone-b": (False, False), "zone-c": (False, True)})
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-d"}), 422, "invalid_destination")
        self.go(a, "zone-c")
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["opening"]["zone_name"], "崩落的石橋")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (False, False)})          # and no zone-d
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-d"}), 422, "invalid_destination")
        self.go(a, "zone-a")
        for setting in (open_c, {}, open_c):
            self.restart(**setting)
            self.assertEqual(self.marked(a), {"zone-b": (False, False), "zone-c": (True, True)})
        self.go(a, "zone-c")                                                # again, and still no progress
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (False, False)})
        self.go(a, "zone-b")                                                # their own next zone: zone-c is the next of it
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-c": (True, False)})
        self.go(a, "zone-c")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (True, False), "zone-d": (False, False)})
        self.assertNotIn("direct", self.service.world.players[a.player_id].to_json())

    def test_a_zone_open_to_all_that_is_ones_next_or_was_reached_before_is_as_any_other(self):
        self.start()
        a = self.player("1001", "阿石")
        self.go(a, "zone-b")
        self.go(a, "zone-a")
        b = self.player("1002", "小滿")
        self.restart(travel=PlayTravel(open_zones=("zone-a", "zone-b", "zone-d")))
        self.assertEqual(self.marked(a), {"zone-b": (True, False), "zone-c": (False, False), "zone-d": (False, True)})
        self.assertEqual(self.marked(b), {"zone-b": (False, False), "zone-d": (False, True)})
        self.go(b, "zone-b")                                                # their next one anyway: it counts
        self.assertEqual(self.marked(b), {"zone-a": (True, False), "zone-c": (False, False), "zone-d": (False, True)})
        self.go(a, "zone-d")
        self.service.move_player(a.player_id, "zone-b")                     # an operator's move is as it was
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-c": (False, False), "zone-d": (True, True)})
        self.service.move_player(a.player_id, "zone-d")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (True, False)})
        self.assertEqual(self.service.world.players[a.player_id].direct, [])

    def test_a_zone_that_was_open_to_all_and_is_closed_is_closed_to_whoever_was_only_let_in(self):
        """Whoever is in it may leave and not come back; whoever came there on their own way goes back as ever."""
        self.start(travel=PlayTravel(open_zones=("zone-c",)))
        a, b, inside = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "晨星")
        self.go(a, "zone-c"), self.go(a, "zone-a"), self.go(inside, "zone-c")
        for zone in ("zone-b", "zone-c", "zone-a"):
            self.go(b, zone)
        self.restart(travel=PlayTravel(closed_zones=("zone-c",)))
        self.assertEqual(self.marked(a), {"zone-b": (False, False)})
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-c"}), 422, "invalid_destination")
        self.assertEqual(self.marked(b), {"zone-b": (True, False), "zone-c": (True, False), "zone-d": (False, False)})
        self.assertEqual(self.marked(inside), {"zone-a": (True, False), "zone-b": (False, False)})
        self.assertEqual(self.play_turn(inside, "#look 看看")["status"], "committed")
        self.go(inside, "zone-a")
        self.assertNotIn("zone-c", self.marked(inside))
        self.go(a, "zone-b"), self.go(a, "zone-d")                         # past it, as past any closed zone
        self.assertNotIn("zone-c", self.marked(a))
        self.restart()                                                    # open again, it lies behind them: one like any other
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (True, False), "zone-c": (True, False)})
        self.go(a, "zone-c")
        self.assertNotIn("direct", self.service.world.players[a.player_id].to_json())

    def test_a_zone_open_to_all_is_nobodys_next_past_a_closed_one(self):
        """zone-c is not ready and zone-d is open to all: it opens nothing for whoever stands at zone-b either, and once
        zone-c opens it is still to come."""
        closed = {"travel": PlayTravel(closed_zones=("zone-c",), open_zones=("zone-d",))}
        self.start(**closed)
        a = self.player("1001", "阿石")
        self.go(a, "zone-b")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-d": (False, True)})
        self.go(a, "zone-d"), self.go(a, "zone-b")
        self.restart(travel=PlayTravel(open_zones=("zone-d",)))
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-c": (False, False), "zone-d": (True, True)})
        self.go(a, "zone-c")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (True, False), "zone-d": (True, False)})

    def test_a_zone_behind_ones_furthest_is_marked_no_more(self):
        """Moved on by an operator past a zone they were let into, or never were in: nothing is after it that they have not
        come to, so it is as any other, and going there takes the mark out of the file."""
        self.start(travel=PlayTravel(open_zones=("zone-c",)))
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.go(a, "zone-c"), self.go(a, "zone-a")
        for client in (a, b):
            self.service.move_player(client.player_id, "zone-d")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-c": (True, False)})
        self.assertEqual(self.marked(b), {"zone-a": (True, False), "zone-c": (False, False)})
        self.assertEqual(self.service.world.players[a.player_id].direct, ["zone-c"])
        for client in (a, b):
            self.go(client, "zone-c")
            self.assertEqual(self.service.world.players[client.player_id].direct, [])

    def test_the_start_says_what_anybody_may_establish_in_a_zone_open_to_all(self):
        self.start()
        self.assertNotIn("open_zones", self.log.getvalue())
        self.restart(travel=PlayTravel(open_zones=("zone-c",)))
        self.assertIn("play.travel.open_zones: 1 world flag(s) without requires_flags in 1 zone(s) open to all (zone-c)", self.log.getvalue())

    def test_somebody_there_ahead_of_their_way_sees_what_they_have_come_to_see(self):
        """Flags, titles and who appears are judged as for anybody in the zone, by the flags the player holds; and nobody
        else's gate changes."""
        quest = self.pack / "zones" / "zone-c" / "quests" / "quest-tide.md"
        text = quest.read_text("utf-8")
        self.assertIn("prerequisites:\n", text)
        quest.write_text(text.replace("prerequisites:\n", 'prerequisites:\n  - "zone-a/keepsake_received"\n', 1), "utf-8")
        self.model.scripts["#gift"] = (plan("收下信物", ["老船家"], ["keepsake_received"]),
                                       scene("老船家把貝殼放進你手裡。", ["老船家"], [("老船家", "收好。")]))
        self.start(travel=PlayTravel(open_zones=("zone-c",)))
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(b, "#gift 收下信物")["state"]["flags"], [{"id": "keepsake_received", "zone": "zone-a"}])
        for client, quests in ((a, 0), (b, 1)):
            self.go(client, "zone-c")
            me = client.call("GET", "/play/v1/me")[3]["me"]
            self.assertEqual(len(me["opening"]["quests"]), quests)
        self.go(b, "zone-b")
        self.assertEqual(self.marked(a), {"zone-a": (True, False), "zone-b": (False, False)})

    def test_zones_open_to_all_must_be_the_packs_and_not_closed(self):
        for travel, said in ((PlayTravel(open_zones=("zone-x",)), r"open_zones names 1 zone\(s\) the world pack does not have: zone-x"),
                             (PlayTravel(closed_zones=("zone-c",), open_zones=("zone-b", "zone-c")),
                              r"open_zones names 1 zone\(s\) play.travel.closed_zones closes: zone-c")):
            with self.subTest(said), self.assertRaisesRegex(StoreError, said):
                self.start(travel=travel)

    def test_a_closed_starting_zone_moves_the_start_and_closed_zones_must_be_the_packs(self):
        """The first open zone is where characters start; a closed zone the pack has not, or every zone closed, stops
        the start (a typo never opens a zone silently)."""
        self.start(travel=PlayTravel(closed_zones=("zone-a",)))
        a = self.player("1001", "阿石")
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["location"]["zone"], "zone-b")
        self.stopper()
        for closed in (("zone-x",), ("zone-a", "zone-b", "zone-c", "zone-d")):
            with self.subTest(closed=closed), self.assertRaises(StoreError):
                self.start(travel=PlayTravel(closed_zones=closed))

    def test_the_setting(self):
        self.assertEqual(play_from_config({"travel": {"closed_zones": ["zone-c"]}}).travel.closed_zones, ("zone-c",))
        both = play_from_config({"travel": {"closed_zones": [], "open_zones": ["zone-b", "zone-c"]}}).travel
        self.assertEqual((both, play_from_config({}).travel.open_zones), (PlayTravel((), ("zone-b", "zone-c")), ()))
        for bad in ({"open_zones": "zone-c"}, {"open_zones": [3]}, {"open_zones": [""]}, {"closed_zones": "zone-c"}, {"closed_zones": [3]}, {"closed": []}, {"closed_zones": [" "]}):
            with self.subTest(bad=bad), self.assertRaises(ValueError):
                play_from_config({"travel": bad}).check()


class TurnZoneTests(PlayCase):
    """`POST /turns` may say the zone its page shows: an action for another zone than the player is in is not taken."""

    def send(self, client, zone, cid=None, action="#look 看看"):
        return client.call("POST", "/play/v1/turns", {"client_turn_id": cid or str(uuid.uuid4()), "action": action, "zone": zone})

    def test_an_action_for_a_zone_the_player_has_left_is_no_turn(self):
        """Nothing of it is kept or counted; the same id is a new turn once the page knows where the player is."""
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        self.assertEqual(self.send(a, "zone-a")[0], 202)
        self.wait_turn(a, a.call("GET", "/play/v1/turns")[3]["items"][0]["id"])
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)      # (from another device)
        path = self.base / "data" / "play" / "turns" / f"{a.player_id}.json"
        before = path.read_bytes(), self.service.daily.count(a.player_id, "turns", self.now()), len(self.model.calls), \
            header(a.call("GET", "/play/v1/turns")[1], "ratelimit-remaining")
        cid = str(uuid.uuid4())
        for zone in ("zone-a", "zone-x", ""):
            with self.subTest(zone=zone):
                self.assert_error(self.send(a, zone, cid), 409, "zone_changed")
        self.assertEqual((path.read_bytes(), self.service.daily.count(a.player_id, "turns", self.now()), len(self.model.calls),
                          header(a.call("GET", "/play/v1/turns")[1], "ratelimit-remaining")), before)
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["opening"]["zone_name"], "望潮集")
        status, _, _, body = self.send(a, "zone-b", cid)
        self.assertEqual((status, body["turn"]["client_turn_id"]), (202, cid))
        self.assertEqual(self.wait_turn(a, body["turn"]["id"])["state"]["location"]["zone"], "zone-b")

    def test_a_move_that_begins_elsewhere_is_none(self):
        """`POST /travel` may say where it begins: one that comes late, after another device moved them, moves nobody and counts nothing."""
        self.start()
        a = self.player("1001", "阿石")
        self.assertIn("travel_from", a.call("GET", "/play/v1/session")[3]["session"]["accepts"])
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b", "from_zone": "zone-a"})[0], 200)
        path = self.base / "data" / "play" / "world" / "players" / f"{a.player_id}.json"
        before = path.read_bytes()
        for zone_id, start in (("zone-a", "zone-a"), ("zone-a", "zone-x"), ("zone-a", ""), ("zone-b", "zone-a")):
            with self.subTest(zone_id=zone_id, start=start):
                for _ in range(play_module.TRAVELS_PER_MINUTE):
                    self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": zone_id, "from_zone": start}), 409, "zone_changed")
        for bad in (None, 3, ["zone-b"]):
            with self.subTest(bad=bad):
                self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a", "from_zone": bad}), 400, "bad_request")
        self.assertEqual(path.read_bytes(), before)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a", "from_zone": "zone-b"})[0], 200)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)      # (a client of before says nothing of it)

    def test_what_was_taken_is_answered_wherever_the_player_is_now_and_without_a_zone_nothing_changes(self):
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4())
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        first = self.send(a, "zone-a", cid)[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        self.assert_error(self.send(a, "zone-b"), 409, "turn_in_progress")        # (said first: they are not going anywhere)
        release.set()
        self.wait_turn(a, first)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        for zone in ("zone-a", "zone-b"):                                  # sent again after a lost answer: it is that turn
            status, _, _, body = self.send(a, zone, cid)
            self.assertEqual((status, body["turn"]["id"]), (200, first))
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        for bad in (None, 3, ["zone-b"]):
            with self.subTest(bad=bad):
                self.assert_error(self.send(a, bad), 400, "bad_request")
        self.assert_error(a.call("POST", "/play/v1/turns", {"client_turn_id": cid, "action": "x", "zone_id": "zone-b"}), 400, "bad_request")


# --------------------------------------------------------------------------- the narration a player layer keeps


class LastReplyRetentionTests(PlayCase):
    def test_an_old_zones_narration_goes_by_the_time_of_its_turn_while_the_player_plays_on_elsewhere(self):
        """The player layer keeps each zone's last reply (it quotes the narration). A player plays in zone-a, goes to
        zone-b and plays on there: once the zone-a turn is past action_retention_days, the retention takes zone-a's
        reply (and its dialogue), from the state, its rollback copy and the file, though they are active elsewhere;
        zone-b's, still within the period, stays."""
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        old = self.play_turn(a, "#lit 點燈")["narration"]
        self.clock[0] += 20 * DAY
        a = self.login("1001")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        new = self.play_turn(a, "#look 看看")["narration"]
        state = self.service.world.players[a.player_id]
        self.assertEqual(set(state.last_replies), {"zone-a", "zone-b"})
        self.clock[0] += 15 * DAY                    # zone-a's turn is 35 days old, zone-b's 15
        self.service.sweep_retention()
        state = self.service.world.players[a.player_id]
        self.assertEqual(set(state.last_replies), {"zone-b"})
        self.assertEqual(len(state.history), 2)
        path = self.base / "data" / "play" / "world" / "players" / f"{a.player_id}.json"
        raw = path.read_text("utf-8")
        self.assertNotIn(old.splitlines()[0][:30], raw)        # the zone-a narration's own opening sentence
        self.assertNotIn("點燈", raw)
        self.assertIn(new.splitlines()[0][:30], raw)
        self.clock[0] += 20 * DAY                    # and zone-b's goes in its turn
        self.service.sweep_retention()
        state = self.service.world.players[a.player_id]
        self.assertEqual((state.last_replies, state.history), ({}, []))


# --------------------------------------------------------------------------- a save past the turn's time


class SaveOverdueTests(PlayCase):
    def test_a_save_past_the_turns_time_is_commit_unknown_and_leaves_the_pool(self):
        """A turn let commit whose save runs past turn_timeout_seconds: it is never voided (the save cannot be
        stopped) but says commit_unknown and cannot be cancelled; it leaves the pool, so another zone's turn starts at
        once (one turn at a time here); its own zone's next turn waits, queued, for the world to give the zone back.
        When the save returns, the turn ends as the world says (committed) and the zone goes on."""
        self.start(turn_timeout_seconds=1.5, max_running_turns=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        c = self.player("1003", "阿青")
        save = self.service.world.save
        real = save.write_world
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def slow(data):
            save.write_world = real                       # one save is slow; the next ones are not
            inside.set()
            go.wait(20)
            return real(data)
        save.write_world = slow
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        c_turn = self.act(c, "#look 看看")[3]["turn"]["id"]                 # zone-a, behind A
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]                 # zone-b
        self.assertEqual(a.call("GET", f"/play/v1/turns/{b_turn}")[0], 404)
        turn = self.wait_turn(a, a_turn, statuses=("running",))
        self.assertTrue(wait_for(lambda: self.service.turn_index[a_turn].rec.get("commit_unknown")))
        turn = a.call("GET", f"/play/v1/turns/{a_turn}")[3]["turn"]
        self.assertEqual((turn["status"], turn["commit_unknown"]["code"]), ("running", "commit_unknown"))
        self.assert_error(a.call("DELETE", f"/play/v1/turns/{a_turn}"), 409, "commit_unknown")
        self.wait_turn(b, b_turn, statuses=("running", "committed"))           # the pool went on
        self.assertEqual(c.call("GET", f"/play/v1/turns/{c_turn}")[3]["turn"]["status"], "queued")
        go.set()
        turn = self.wait_turn(a, a_turn)
        self.assertEqual(turn["status"], "committed")
        self.assertNotIn("commit_unknown", turn)
        self.assertEqual(self.wait_turn(b, b_turn)["status"], "committed")
        self.assertEqual(self.wait_turn(c, c_turn)["status"], "committed")
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})


# --------------------------------------------------------------------------- deleting a player's data


class DeletionReviewTests(PlayCase):
    def test_a_deletion_that_cannot_write_is_refused_and_may_be_given_again(self):
        """delete-actions never says done when a file could not be written: the support file failing, the command is
        refused (delete_incomplete, naming the step); given again once the disk is back, it is done, and a restart
        brings nothing back."""
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        body = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()),
                                                              "text": "我的秘密暗號是青鳥"})[3]
        self.wait_message(a, body["message"]["id"])
        real = self.service.files.write_bytes

        def full(rel, payload):
            if rel.startswith("support/"):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        self.service.files.write_bytes = full
        with self.assertRaises(play_module.PlayError) as caught:
            execute(self.service, {"command": "delete-actions", "player": a.player_id})
        self.assertEqual(caught.exception.code, "delete_incomplete")
        self.assertIn("support", caught.exception.message)
        self.service.files.write_bytes = real
        result = execute(self.service, {"command": "delete-actions", "player": a.player_id})
        self.assertEqual(result["player"], a.player_id)
        self.restart()
        a = self.login("1001")
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"], [])
        self.assertNotIn("青鳥".encode(), b"".join(p.read_bytes() for p in (self.base / "data").rglob("*")
                                                   if p.is_file() and not p.name.endswith(".lock")))

    def test_a_deletion_takes_the_set_aside_copies_of_that_player_alone(self):
        """A start set a player's unreadable records aside below quarantine/: delete-actions removes them (and says how
        many), and another player's set-aside record stays."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(a, "#look 看看")
        self.play_turn(b, "#look 看看")
        self.stopper()
        play = self.base / "data" / "play"
        for client in (a, b):
            (play / "turns" / f"{client.player_id}.json").write_bytes(b'{"turns": [{"action": "' +
                                                                       "藏寶圖在井底".encode() + b'"')
        self.start()
        self.assertEqual(len(list((play / "quarantine").iterdir())), 2)
        result = self.service.delete_actions(a.player_id)
        self.assertEqual(result["set_aside"], 1)
        left = [p.name for p in (play / "quarantine").iterdir()]
        self.assertEqual(len(left), 1)
        self.assertTrue(left[0].startswith(b.player_id))

    def test_a_memory_that_cannot_all_be_reached_is_no_deletion_done(self):
        self.start()
        a = self.player("1001", "阿石")

        def unreachable(pid):
            raise MemoryRuleError("forget_audience removed 0 event(s), but the memory could not all be reached")
        self.service.world.forget_player_memory = unreachable
        with self.assertRaises(play_module.PlayError) as caught:
            self.service.delete_actions(a.player_id)
        self.assertEqual(caught.exception.code, "delete_incomplete")
        self.assertIn("memory", caught.exception.message)


# --------------------------------------------------------------------------- a move's two writes


class MoveRecordTests(PlayCase):
    """What an earlier version's players.json said of a player's moves (the zones visited, the opening, the intent of a
    move it was in the middle of) is given to the player layer at the start (RFC-0004 §2.4), judged by where the world has
    the player. (A whole data directory of that version: `test_play_world.py` `EarlyDataTests`.)"""

    def players_file(self) -> Path:
        return self.base / "data" / "play" / "players.json"

    def as_before(self, a, record: dict) -> None:
        """(stopped) The player's file and record as the earlier version left them: `record` holds the gate."""
        path = self.base / "data" / "play" / "world" / "players" / f"{a.player_id}.json"
        player = json.loads(path.read_text("utf-8"))
        for state in (player, player["previous"] or {}):
            if state:
                talk = state["zones"].get(state["zone"], {"history": [], "planner_history": [], "planner_recent": "",
                                                          "last_outcome": None})
                for key in ("visited", "opening", "state_version", "met_npcs", "removing"):
                    del state[key]
                state.update(talk, zones={})
        path.write_text(json.dumps(player, ensure_ascii=False), "utf-8")
        data = json.loads(self.players_file().read_text("utf-8"))
        data["players"][a.player_id].update(record)
        self.players_file().write_text(json.dumps(data, ensure_ascii=False), "utf-8")

    def test_a_move_the_world_had_made_keeps_the_gate_and_the_opening(self):
        """The earlier version stopped after the world moved the player and before it cleared the intent."""
        self.start()
        a = self.player("1001", "阿石", zone="zone-b")
        self.stopper()
        self.as_before(a, {"visited": ["zone-a", "zone-b"], "opening": "zone-b", "moves": 1,
                           "moving": {"to": "zone-b", "visited": ["zone-a"], "opening": "zone-a", "moves": 0}})
        self.start()
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual((me["location"]["zone"], me["opening"]["zone_name"], me["state_version"]), ("zone-b", "望潮集", 1))
        self.assertEqual(me["travel"]["destinations"], [{"zone_id": "zone-a", "name": "石燈港", "visited": True}])
        self.assertNotIn("moving", json.loads(self.players_file().read_text("utf-8"))["players"][a.player_id])

    def test_a_move_the_world_never_made_puts_the_gate_back(self):
        """The intent was written and the world never moved the player: neither the gate nor the opening claims a zone
        the player is not in, and the move is not counted."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")                    # the opening of zone-a is over
        self.stopper()
        self.as_before(a, {"visited": ["zone-a", "zone-b"], "opening": "zone-b", "moves": 1,
                           "moving": {"to": "zone-b", "visited": ["zone-a"], "opening": None, "moves": 0}})
        self.start()
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual((me["location"]["zone"], me["opening"], me["state_version"]), ("zone-a", None, 1))
        self.assertEqual(me["travel"]["destinations"], [{"zone_id": "zone-b", "name": "望潮集", "visited": False}])

    def test_a_zone_the_gate_never_heard_of_is_added_at_the_start(self):
        """A record a still older server left (the world moved the player, the gate's write never came): the zone the
        player is in is one they have visited."""
        self.start()
        a = self.player("1001", "阿石", zone="zone-b")
        self.stopper()
        self.as_before(a, {"visited": ["zone-a"], "opening": None})
        self.start()
        self.assertEqual(self.service.world.players[a.player_id].visited, ["zone-a", "zone-b"])


# --------------------------------------------------------------------------- operator commands


class InboxTests(PlayCase):
    def queue(self, name: str, command: dict) -> None:
        self.service.root.makedirs(INBOX)
        self.service.root.write_atomic(f"{INBOX}/{name}", encode(command))

    def answer(self, name: str) -> dict:
        return json.loads(self.service.root.read_bytes(f"{DONE}/{name}", limit=65536).decode("utf-8"))

    def test_a_command_is_carried_out_once_even_when_it_cannot_be_removed(self):
        """A notice whose file cannot be removed afterwards: it is carried out once (claimed before), never again on
        the next runs; at the next start its answer is still the one it had, only the claim goes, and it is not posted
        again."""
        self.start()
        name = f"{int(time.time() * 1000):013d}-0000abcd.json"
        self.queue(name, {"command": "notice", "text": "維護公告"})
        root = self.service.root
        real = root.remove
        root.remove = lambda rel: (_ for _ in ()).throw(OSError(13, "denied")) if rel.startswith(TAKEN) else real(rel)
        for _ in range(3):
            self.service.inbox.run(self.service)
        root.remove = real
        self.assertTrue(self.answer(name)["ok"])
        notices = [i for i in self.service.announcements["items"] if i["kind"] == "notice"]
        self.assertEqual(len(notices), 1)
        self.restart()
        self.assertTrue(self.answer(name)["ok"])
        notices = [i for i in self.service.announcements["items"] if i["kind"] == "notice"]
        self.assertEqual(len(notices), 1)
        self.assertIsNone(self.service.root.kind(f"{TAKEN}/{name}"))


# --------------------------------------------------------------------------- the review's minor points


class MinorReviewTests(PlayCase):
    def test_one_players_sessions_are_bounded(self):
        """Signing in again and again keeps the player's MAX_SESSIONS_PER_PLAYER most recently used sessions: the
        oldest ends (401), sessions.json never grows with sign-ins."""
        self.start()
        first = self.login("1001")
        clients = [first]
        for _ in range(play_module.MAX_SESSIONS_PER_PLAYER):
            self.clock[0] += 1
            clients.append(self.login("1001"))
        mine = [s for s in self.service.sessions.values() if s["player_id"] == first.player_id]
        self.assertEqual(len(mine), play_module.MAX_SESSIONS_PER_PLAYER)
        self.assert_error(first.call("GET", "/play/v1/session"), 401, "unauthenticated")
        self.assertEqual(clients[-1].call("GET", "/play/v1/session")[0], 200)

    def test_travels_are_bounded_whatever_the_rate_limits_say(self):
        self.start()
        a = self.player("1001", "阿石")
        for i in range(play_module.TRAVELS_PER_MINUTE):
            self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": ("zone-b", "zone-a")[i % 2]})[0], 200)
        error = self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"}), 429, "rate_limited")
        self.assertGreater(error["retry_after"], 0)
        self.clock[0] += 61
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)

    def test_a_code_takes_its_place_in_the_window_before_discord_is_asked(self):
        """Callbacks sent together never pass the window: each takes its place before its code goes to Discord, and
        gives it back unless Discord refused the code."""
        self.start()
        seen = []
        real = self.discord.exchange_code

        def watched(code, verifier, redirect_uri):
            seen.append(self.service.callbacks.remaining("127.0.0.1", self.now()))
            return real(code, verifier, redirect_uri)
        self.discord.exchange_code = watched
        state, cookie = test_play.SignInTests.begin(self)
        self.call("GET", f"/play/v1/auth/callback?code=bad&state={state}", cookie=cookie)
        self.assertEqual(seen, [play_module.CALLBACKS_PER_ADDRESS - 1])         # taken while Discord was asked
        self.assertEqual(self.service.callbacks.remaining("127.0.0.1", self.now()), play_module.CALLBACKS_PER_ADDRESS - 1)
        self.login("1001")                                                      # a good one is given back
        self.assertEqual(self.service.callbacks.remaining("127.0.0.1", self.now()), play_module.CALLBACKS_PER_ADDRESS - 1)

    def test_a_record_missing_its_fields_is_set_aside_at_the_start(self):
        """A turn file that parses but lacks what the service reads (here a record's created_at) is set aside like an
        unreadable one; the server starts and the player plays on."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        path = self.base / "data" / "play" / "turns" / f"{a.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        del data["turns"][0]["created_at"]
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.start()
        self.assertEqual(len(list((self.base / "data" / "play" / "quarantine").iterdir())), 1)
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")

    def test_no_thread_for_a_support_reply_or_a_recheck_ends_cleanly(self):
        """A support reply whose thread cannot start is 503 server_busy, the message failed and its place free again
        (support never fills up); a membership recheck whose thread cannot start leaves the rest of the periodic work
        running."""
        import unittest.mock
        self.support = EchoSupport()
        self.start()
        a = self.login("1001")
        real = self.service._thread

        def no_thread(what, fn, *args):
            if what == "support":
                raise RuntimeError("can't start new thread")
            return real(what, fn, *args)
        self.service._thread = no_thread
        self.assert_error(a.call("POST", "/play/v1/support/messages",
                                 {"client_message_id": str(uuid.uuid4()), "text": "你好"}), 503, "server_busy")
        self.assertEqual(self.service.support_running, 0)
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"][0]["status"], "failed")
        self.service._thread = real
        real_start = threading.Thread.start

        def start(thread):
            if thread.name == "seed-play-recheck":
                raise RuntimeError("can't start new thread")
            return real_start(thread)
        self.service.post_notice("維護")
        self.service.players[a.player_id]["next_check"] = self.clock[0]       # (there is one only when somebody is due)
        before = self.service.next_clock
        self.clock[0] += 120
        with unittest.mock.patch.object(threading.Thread, "start", start):
            self.service.tick()
        self.assertGreater(self.service.next_clock, before)                    # the clock moved all the same
        self.assertIn("the membership recheck could not start", self.log.getvalue())

    def test_a_forwarded_address_from_a_peer_not_trusted_is_warned_of_once(self):
        self.start(trusted_proxies=())
        a = self.login("1001")
        for _ in range(3):
            a.call("GET", "/play/v1/session", headers={"X-Forwarded-For": "203.0.113.9"})
        self.assertEqual(self.log.getvalue().count("X-Forwarded-For from a peer"), 1)

    def test_a_method_refused_on_a_limited_route_carries_the_players_limits(self):
        """With the limits on, a 405 of a turn or support route for a signed-in player carries RateLimit-*; a HEAD or an
        OPTIONS never does (RFC-0004 §2.17: nothing is judged for those, so nothing is said of a player)."""
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.login("1001")
        for method, told in (("PUT", True), ("HEAD", False), ("OPTIONS", False)):
            with self.subTest(method=method):
                status, got, _, _ = a.call(method, "/play/v1/turns")
                self.assertEqual((status, header(got, "allow")), (405, "GET, POST" if told else "GET, POST, PUT, DELETE"))
                for name in ("ratelimit-limit", "ratelimit-remaining", "ratelimit-reset"):
                    self.assertEqual(header(got, name) is not None, told, name)

    def test_an_announcement_of_zones_that_share_a_name_takes_no_other_zones_quest(self):
        """Two zones named alike whose quests for one flag have different titles: the announcement says the zone
        changed, never one zone's quest for the other's event; when they agree, the title is used."""
        pack = four_zone_pack(self.base)
        quest = pack / "zones" / "zone-c" / "quests" / "quest-tide.md"
        readme, env = pack / "zones" / "zone-c" / "README.md", pack / "zones" / "zone-c" / "environment.yaml"
        for path in (readme, env, quest):
            path.write_text(path.read_text("utf-8").replace("崩落的石橋", "望潮集"), "utf-8")
        quest.write_text(quest.read_text("utf-8").replace('title: "潮時石的刻痕"', 'title: "石橋下的潮鐘"'), "utf-8")
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack)
        self.start()
        event = {"kind": "flag", "audience": "world", "text": "一位玩家在 望潮集 使世界旗標 tide_bell_tolled 成立"}
        self.assertEqual(self.service._public_text(event), "望潮集發生了變化")
        quest.write_text(quest.read_text("utf-8").replace("石橋下的潮鐘", "潮時石的刻痕"), "utf-8")
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack, accept_pack_change=True)
        self.restart()                                  # the pack changed: the operator accepts it
        self.assertEqual(self.service._public_text(event), "望潮集：「潮時石的刻痕」有了新的進展")


# --------------------------------------------------------------------------- the pack's warnings


class PackWarningTests(PlayCase):
    def test_a_prerequisite_that_can_never_unlock_stops_the_start(self):
        """zone-a's relic_shown needs relic_found and zone-b's shared tide_bell_tolled, which zone-b lets exclude the
        relic: the flag can never unlock, so the pack is refused as `seed audit --strict` refuses it (RFC-0002 §2.5),
        and the start says which flag and which pair."""
        pack = self.base / "pack"
        shutil.copytree(PACK, pack)

        def edit(path, old, new):
            text = path.read_text("utf-8")
            self.assertIn(old, text)
            path.write_text(text.replace(old, new), "utf-8")
        edit(pack / "world-pack.yaml", '  relic_found:\n    owner: "zone-a"\n',
             '  relic_found:\n    owner: "zone-a"\n  tide_bell_tolled:\n    owner: "zone-b"\n')
        edit(pack / "zones" / "zone-b" / "quests" / "quest-tide.md",
             '  tide_bell_tolled:\n    scope: "world"\n    requires_flags: []\n',
             '  tide_bell_tolled:\n    scope: "world"\n    requires_flags: []\n'
             '    excludes_flags: ["zone-a/relic_found"]\n')
        edit(pack / "zones" / "zone-a" / "quests" / "quest-lighthouse.md",
             '  relic_shown:\n    requires_flags: ["relic_found"]\n',
             '  relic_shown:\n    requires_flags: ["relic_found", "zone-b/tide_bell_tolled"]\n')
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack)
        with self.assertRaises(PackZonesError) as caught:
            self.start()
        self.assertIn("zones/zone-a: flag_rules.relic_shown: prerequisites include mutually exclusive flags "
                      "'relic_found' and 'zone-b/tide_bell_tolled'", str(caught.exception))

    def test_an_analysis_that_passed_its_budget_is_logged_and_the_server_starts(self):
        spent = "the flag-prerequisite analysis needs more than 1 steps"

        def analysis(zones, limits=None, warnings=None, **_kw):
            if warnings is not None:
                warnings.append(spent)
            return []
        with mock.patch("theseed.pack.analysis.cross_zone_prerequisites", analysis):
            self.start()
        self.assertIn(f"the world pack: warning: {spent}", self.log.getvalue())
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")


# --------------------------------------------------------------------------- the persona file


@unittest.skipUnless(os.name == "posix", "file modes and links are POSIX's")
class PersonaFileTests(unittest.TestCase):
    def setUp(self):
        import tempfile
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-persona-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.dir = self.base / "private"
        self.dir.mkdir(mode=0o700)
        self.path = self.dir / "persona.md"
        self.path.write_text("外部人格", encoding="utf-8")
        os.chmod(self.path, 0o600)

    def test_a_private_absolute_persona_is_read(self):
        self.assertEqual(load_persona(None, str(self.path)), "外部人格")

    def test_a_second_link_a_fifo_and_a_directory_others_may_change_are_refused(self):
        """A hard link (another name someone could reach it by), a FIFO (opened without waiting: the start is never
        held) and a directory above it that its group may write are each refused."""
        os.link(self.path, self.dir / "again.md")
        with self.assertRaises(PersonaError):
            load_persona(None, str(self.path))
        os.remove(self.dir / "again.md")
        fifo = self.dir / "fifo.md"
        os.mkfifo(fifo, 0o600)
        started = time.monotonic()
        with self.assertRaises(PersonaError):
            load_persona(None, str(fifo))
        self.assertLess(time.monotonic() - started, 5)
        os.chmod(self.dir, 0o770)
        with self.assertRaises(PersonaError):
            load_persona(None, str(self.path))
        os.chmod(self.dir, 0o1777)                      # a sticky directory: no one else may swap the file
        self.assertEqual(load_persona(None, str(self.path)), "外部人格")
        os.chmod(self.dir, 0o700)

    def test_a_link_on_the_way_is_followed_where_nobody_else_may_put_another(self):
        """Neither at the link nor on the way it leads: a directory is swapped by whoever may change the one it is in."""
        ways = self.base / "ways"
        ways.mkdir(mode=0o755)
        (ways / "link").symlink_to(self.dir)
        by_link = str(ways / "link" / "persona.md")
        self.assertEqual(load_persona(None, by_link), "外部人格")
        for path in (ways, self.base):                        # (what the link is in; what it leads through)
            path.chmod(0o777)
            with self.subTest(path.name), self.assertRaises(PersonaError) as caught:
                load_persona(None, by_link)
            self.assertIn(f"{path} is one others may change (mode 0777)", str(caught.exception))
            path.chmod(0o755)
        away = self.base / "away"
        away.mkdir()
        away.chmod(0o777)
        (away / "inner").mkdir(mode=0o700)
        self.path.rename(away / "inner" / "persona.md")
        (ways / "link").unlink()
        (ways / "link").symlink_to(away / "inner")            # each directory of the path as it is written is fine
        with self.assertRaisesRegex(PersonaError, "away is one others may change"):
            load_persona(None, by_link)
        away.chmod(0o755)
        self.assertEqual(load_persona(None, by_link), "外部人格")


if __name__ == "__main__":
    unittest.main()
