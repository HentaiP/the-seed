#!/usr/bin/env python3
"""RFC alignment, the shared world's turns and player layer (RFC-0003 §2.1, §2.7, RFC-0004 §2.4, §2.5, §2.12): what a
player's layer keeps per zone and for how long.

    python server/seed-server/tests/test_play_world.py
"""

from __future__ import annotations

import itertools
import json
import os
import shutil
import sys
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PlayCase, header, plan, scene  # noqa: E402

from theseed.fs.saves import SaveRoot  # noqa: E402
from theseed.session import shared as shared_module  # noqa: E402
from theseed_server import play as play_module  # noqa: E402

DAY = 86400
EARLY = Path(__file__).resolve().parent / "fixtures" / "data-f53b1fc.json"
STATE = ("state_version", "location", "quests", "flags")


class ZoneDialogueRetentionTests(PlayCase):
    """RFC-0004 §2.12: each zone's dialogue goes by the time of the turns in that zone, in the rollback copy too, the
    planner's recap and outcome with it."""

    def scripted(self, tag: str, words: str) -> None:
        self.model.scripts[tag] = (plan(f"{words}的打算", ["老船家"] if tag < "#y" else [], []),
                                   scene(f"{words}，風把話吹散了一半。", ["老船家"] if tag < "#y" else [],
                                         [("老船家", f"{words}？")] if tag < "#y" else []))

    def player_file(self, client) -> str:
        return (self.base / "data" / "play" / "world" / "players" / f"{client.player_id}.json").read_text("utf-8")

    def test_a_zone_whose_turns_are_past_the_period_keeps_nothing_while_the_player_plays_on_elsewhere(self):
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.scripted("#x1", "鑰匙藏在石板下"), self.scripted("#z1", "螃蟹躲在石縫裡"), self.scripted("#z2", "浪把沙推平")
        self.assertEqual(self.play_turn(a, "#x1 我說鑰匙的事")["status"], "committed")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.clock[0] += 20 * DAY
        a = self.login("1001")
        self.assertEqual(self.play_turn(a, "#z1 我看石縫")["status"], "committed")
        self.service.sweep_retention()
        self.assertIn("鑰匙", self.player_file(a))                          # 20 days old: still within the period
        self.clock[0] += 11 * DAY
        a = self.login("1001")
        self.service.sweep_retention()
        kept = json.loads(self.player_file(a))
        self.assertNotIn("鑰匙", json.dumps(kept, ensure_ascii=False))       # nowhere: the rollback copy, the planner's
        self.assertEqual((set(kept["zones"]), set(kept["last_replies"])), ({"zone-b"}, {"zone-b"}))
        self.assertEqual(self.play_turn(a, "#z2 我看沙灘")["status"], "committed")
        self.clock[0] += 20 * DAY                                          # of zone-b the first turn is past it now
        self.login("1001")
        self.service.sweep_retention()
        text = self.player_file(a)
        self.assertNotIn("石縫", text)
        self.assertIn("浪把沙推平", text)

    def test_a_deletion_takes_every_zones_dialogue_and_the_next_request_says_nothing_of_it(self):
        self.start()
        a = self.player("1001", "阿石")
        self.scripted("#x1", "鑰匙藏在石板下"), self.scripted("#z1", "螃蟹躲在石縫裡"), self.scripted("#x2", "潮水退了")
        self.assertEqual(self.play_turn(a, "#x1 我說鑰匙的事")["status"], "committed")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.assertEqual(self.play_turn(a, "#z1 我看石縫")["status"], "committed")
        self.service.delete_actions(a.player_id)
        kept = json.loads(self.player_file(a))
        for layer in (kept, kept["previous"]):
            self.assertEqual((layer["zones"], layer["last_replies"]), ({}, {}))
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        sent, real = [], self.model.chat_json
        self.model.chat_json = lambda messages, *rest, **kw: (sent.append(json.dumps(messages, ensure_ascii=False)),
                                                              real(messages, *rest, **kw))[1]
        self.assertEqual(self.play_turn(a, "#x2 我走走")["status"], "committed")
        self.assertEqual(len(sent), 2)
        for request in sent:
            for gone in ("鑰匙", "石板", "螃蟹", "石縫"):
                self.assertNotIn(gone, request)

    def requests(self, client, action: str) -> str:
        sent, real = [], self.model.chat_json
        with mock.patch.object(self.model, "chat_json", lambda messages, *rest, **kw: (
                sent.append(json.dumps(messages, ensure_ascii=False)), real(messages, *rest, **kw))[1]):
            self.assertEqual(self.play_turn(client, action)["status"], "committed")
        return "".join(sent)

    def turn_file(self, client) -> dict:
        return json.loads((self.base / "data" / "play" / "turns" / f"{client.player_id}.json").read_text("utf-8"))

    def moved_on(self, days: int = 0):
        """Two turns in zone-a, then (`days` later) five in zone-b where no more than four records are kept."""
        self.enterContext(mock.patch.object(play_module, "TURN_RECORDS_KEPT", 4))
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        self.scripted("#x1", "鑰匙藏在石板下"), self.scripted("#x2", "潮水退了"), self.scripted("#z1", "螃蟹躲在石縫裡")
        self.assertEqual(self.play_turn(a, "#x1 我說鑰匙的事")["status"], "committed")
        self.assertEqual(self.play_turn(a, "#x2 我走走")["status"], "committed")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        if days:
            self.clock[0] += days * DAY
            a = self.login("1001")
        for _ in range(5):
            self.assertEqual(self.play_turn(a, "#z1 我看石縫")["status"], "committed")
        return a

    def test_turns_whose_record_went_for_room_keep_their_dialogue_for_the_whole_period(self):
        """Of a record dropped for room the zone, the time and a count stay, and the sweep goes by them: the player who comes
        back within the period is remembered; past it the dialogue and what told of it go."""
        a = self.moved_on()
        data = self.turn_file(a)
        self.assertEqual((len(data["turns"]), {t["zone"] for t in data["turns"]}), (4, {"zone-b"}))
        self.assertEqual([(e["zone"], set(e)) for e in data["earlier"]],
                         [(zone, {"zone", "created_at", "planner_added"}) for zone in ("zone-a", "zone-a", "zone-b")])
        self.assertNotIn("鑰匙", json.dumps(data, ensure_ascii=False))
        self.service.sweep_retention()
        self.restart(action_retention_days=30)
        self.service.sweep_retention()
        held = json.loads(self.player_file(a))
        self.assertEqual((len(held["zones"]["zone-a"]["history"]), len(held["zones"]["zone-b"]["history"])), (4, 10))
        self.assertIn("zone-a", held["last_replies"])
        self.assertIn("zone-a", held["previous"]["last_replies"])
        self.clock[0] += 20 * DAY
        a = self.login("1001")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        self.assertIn("鑰匙藏在石板下", self.requests(a, "#x2 我走走"))
        self.clock[0] += 11 * DAY
        a = self.login("1001")
        self.service.sweep_retention()
        self.assertNotIn("鑰匙", self.player_file(a))
        self.assertNotIn("earlier", self.turn_file(a))
        self.assertEqual(self.service.earlier, {})

    def test_what_is_kept_of_them_ends_with_the_period_though_no_record_does(self):
        a = self.moved_on(days=20)
        self.clock[0] += 11 * DAY
        with mock.patch.object(self.service.files, "write_bytes", side_effect=OSError("disk full")):
            self.service.sweep_retention()
        self.assertEqual(len(self.service.earlier[a.player_id]), 3)          # on the disk still: the next sweep tries again
        self.service.sweep_retention()
        self.assertEqual(([e["zone"] for e in self.turn_file(a)["earlier"]], len(self.turn_file(a)["turns"])), (["zone-b"], 4))
        held = json.loads(self.player_file(a))
        self.assertEqual((set(held["zones"]), len(held["zones"]["zone-b"]["history"])), ({"zone-b"}, 10))

    def test_what_is_kept_of_them_goes_with_a_deletion_and_a_reset(self):
        for command in ("delete_actions", "reset_character"):
            with self.subTest(command):
                shutil.rmtree(self.base / "data", True)
                a = self.moved_on()
                getattr(self.service, command)(a.player_id)
                self.assertEqual((self.turn_file(a).get("earlier"), self.service.earlier), (None, {}))
                self.restart()
                self.service.sweep_retention()
                self.assertEqual(self.service.earlier, {})
                self.stopper()

    def test_no_more_of_them_are_kept_than_a_dialogue_holds_and_a_write_that_fails_adds_none(self):
        self.enterContext(mock.patch.object(play_module, "MAX_HISTORY_TURNS", 2))
        a = self.moved_on()
        self.play_turn(a, "#z1 我看石縫"), self.play_turn(a, "#z1 我看石縫")
        self.assertEqual([e["zone"] for e in self.turn_file(a)["earlier"]], ["zone-a", "zone-a", "zone-b", "zone-b"])
        before = list(self.service.earlier[a.player_id])
        with self.service.lock, mock.patch.object(play_module, "TURN_RECORDS_KEPT", 2), \
                mock.patch.object(self.service.files, "write_bytes", side_effect=OSError("disk full")):
            self.service._save_turns(a.player_id)
        self.assertEqual((self.service.earlier[a.player_id], len(self.service.turns[a.player_id])), (before, 4))
        self.stopper()                                            # and one of another shape is a file that cannot be read
        path = self.base / "data" / "play" / "turns" / f"{a.player_id}.json"
        path.write_text(json.dumps(dict(self.turn_file(a), earlier=[{"zone": "zone-a"}])), "utf-8")
        self.start()
        self.assertIn("record could not be read and was set aside", self.log.getvalue())


class OneWriteMoveTests(PlayCase):
    """RFC-0004 §2.4: a move is one write of the player's file in the world: where they are, where they have been, the
    opening and `state_version` change together or not at all, and players.json knows nothing of them."""

    def setUp(self):
        super().setUp()
        self.start()
        self.a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(self.a, "#look 看看")["status"], "committed")     # zone-a's opening is over

    def seen(self) -> tuple:
        me = self.a.call("GET", "/play/v1/me")[3]["me"]
        return (me["location"]["zone"], [(d["zone_id"], d["visited"]) for d in me["travel"]["destinations"]],
                (me["opening"] or {}).get("zone_name"), me["state_version"])

    BEFORE = ("zone-a", [("zone-b", False)], None, 1)
    AFTER = ("zone-b", [("zone-a", True)], "望潮集", 2)

    def failing(self, *, written: bool, unreadable: bool = False, failure=None):
        """The world's next write of a player file fails, after the file was replaced or before; with `unreadable` no
        player file can be read back until the returned function is called."""
        save = self.service.world.save
        write, read = save.write_player, save.read_player

        def fails(data):
            save.write_player = write
            if written:
                write(data)
            raise failure or OSError(5, "I/O error")
        save.write_player = fails
        if unreadable:
            save.read_player = lambda pid: (_ for _ in ()).throw(OSError(5, "I/O error"))
        return lambda: setattr(save, "read_player", read)

    def travel(self):
        return self.a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})

    def test_a_stop_before_or_after_the_write_leaves_the_four_of_one_moment(self):
        """RFC §5: the process ends right before the file is replaced, or right after: after a start the four values are
        those of before the move, or those of after it."""
        for written, wanted in ((False, self.BEFORE), (True, self.AFTER)):
            with self.subTest(written=written):
                self.assertEqual(self.seen(), self.BEFORE)
                kept = self.base / f"stopped-{written}"
                write = self.service.world.save.write_player

                def stopping(data):
                    if written:
                        write(data)
                    if not kept.exists():
                        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
                    raise OSError(5, "the process ends here")
                self.service.world.save.write_player = stopping
                self.travel()
                self.stopper()
                shutil.rmtree(self.base / "data")
                shutil.copytree(kept, self.base / "data")
                self.start()
                self.assertEqual(self.seen(), wanted)
                record = json.loads((self.base / "data" / "play" / "players.json").read_text("utf-8"))["players"]
                self.assertFalse({"visited", "opening", "moves", "moving"} & set(record[self.a.player_id]))
        self.assertEqual(self.play_turn(self.a, "#look 看看石頭")["state"]["state_version"], 3)
        self.assertEqual(self.seen(), ("zone-b", [("zone-a", True)], None, 3))

    def test_a_write_that_failed_after_the_file_was_replaced_is_a_move(self):
        self.failing(written=True)
        status, _, _, body = self.travel()
        self.assertEqual((status, body["me"]["location"]["zone"]), (200, "zone-b"))
        self.assertEqual(self.seen(), self.AFTER)

    def test_a_write_that_failed_before_is_no_move_and_sent_again_it_goes_through(self):
        self.failing(written=False)
        self.assertEqual(self.assert_error(self.travel(), 503, "server_busy")["code"], "server_busy")
        self.assertEqual(self.seen(), self.BEFORE)
        self.assertEqual(self.travel()[0], 200)
        self.assertEqual(self.seen(), self.AFTER)

    def test_while_the_file_cannot_be_read_back_the_player_is_held_still(self):
        """D29: whether the move happened is not known: turns, moves and `/me` are 503 `server_busy`, nothing is written of
        the player from memory, another player plays on; once the file is read, it says where they are."""
        # (between the two cases the player, not moved, plays a turn: one version more)
        for written, wanted in ((False, self.BEFORE), (True, (*self.AFTER[:3], 3))):
            with self.subTest(written=written):
                b = self.player(f"200{int(written)}", f"小滿{'甲乙'[written]}")
                readable = self.failing(written=written, unreadable=True)
                path = self.base / "data" / "play" / "world" / "players" / f"{self.a.player_id}.json"
                self.assert_error(self.travel(), 503, "server_busy")
                held = path.read_bytes()
                for call in (self.travel, lambda: self.act(self.a, "#look 看看"), lambda: self.a.call("GET", "/play/v1/me")):
                    self.assert_error(call(), 503, "server_busy")
                self.service.sweep_retention(self.now() + 60 * DAY)          # nor does a sweep write over it
                self.assertEqual(path.read_bytes(), held)
                self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
                self.assertIsNone(self.service.world_down)
                readable()
                self.assertEqual(self.seen(), wanted)
                self.assertEqual(self.play_turn(self.a, "#look 再看看")["state"]["state_version"], wanted[3] + 1)

    def test_a_turn_sent_again_is_answered_while_the_file_cannot_be_read(self):
        cid = str(uuid.uuid4())
        first = self.wait_turn(self.a, self.act(self.a, "#lit 點燈", cid)[3]["turn"]["id"])
        readable = self.failing(written=False, unreadable=True)
        self.assert_error(self.travel(), 503, "server_busy")
        status, _, _, body = self.act(self.a, "#lit 點燈", cid)
        self.assertEqual((status, body["turn"]["id"]), (200, first["id"]))
        readable()

    def test_a_restart_reads_what_the_move_left_unknown(self):
        self.failing(written=True, unreadable=True)
        self.assert_error(self.travel(), 503, "server_busy")
        self.restart()
        self.assertEqual(self.seen(), self.AFTER)

    def test_the_first_turn_of_a_zone_ends_its_opening_in_the_write_that_commits_it(self):
        """RFC §5: the stop comes after the world committed the zone's first turn and before the turn record heard: the
        start finds it committed, its state that of the commit, the opening over."""
        self.assertEqual(self.travel()[0], 200)
        kept, act = self.base / "stopped", self.service.world.act

        def stopping(*args, **kw):
            result = act(*args, **kw)
            shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
            return result
        self.service.world.act = stopping
        turn = self.play_turn(self.a, "#look 看看這裡")
        self.stopper()
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        self.start()
        self.assertEqual(self.seen(), ("zone-b", [("zone-a", True)], None, 3))
        again = self.a.call("GET", f"/play/v1/turns/{turn['id']}")[3]["turn"]
        self.assertEqual((again["status"], again["state"]), ("committed", turn["state"]))
        me = self.a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual({k: me[k] for k in STATE}, again["state"])
        self.assertEqual(again["narration"], turn["narration"])


class Stopped(BaseException):
    """The process ends here."""


def stopped_at(point: int, after: bool):
    """(the writes left before the stop, the patches) that end the process at the `point`-th write of any file below the
    data directory, before it is made or right after it; -1 left: it was stopped. Locks and secrets do not count."""
    left = [point]

    def patched(name):
        real = getattr(SaveRoot, name)

        def run(root, rel, *args):
            if f"{rel}".endswith(".lock") or "secrets" in f"{rel}" or "token" in f"{rel}":
                return real(root, rel, *args)
            left[0] -= 1
            if left[0] == -1 and not after:
                raise Stopped
            out = real(root, rel, *args)
            if left[0] == -1:
                raise Stopped
            return out
        return mock.patch.object(SaveRoot, name, run)
    return left, [patched(name) for name in ("write_atomic", "remove", "append")]


class ResetTests(PlayCase):
    """RFC-0004 §2.4, RFC-0003 §2.7 step 4: a reset marks the player's file, deletes what the service keeps of the
    character, drops the commit mark, removes the file; wherever it stops, a start finishes it."""

    def prepared(self) -> None:
        """alice with two committed turns, the first's client id kept, bob beside her; the data directory copied aside."""
        self.log_path = str(self.base / "erasures.jsonl")
        self.start(erasure_log=self.log_path)
        self.a, self.b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.cid = str(uuid.uuid4())
        self.assertEqual(self.wait_turn(self.a, self.act(self.a, "#lit 點燈", self.cid)[3]["turn"]["id"])["status"], "committed")
        self.assertEqual(self.play_turn(self.a, "#look 看看")["status"], "committed")
        self.assertEqual(self.play_turn(self.b, "#look 看看")["status"], "committed")

    def noted(self) -> list:
        path = Path(self.log_path)
        return [json.loads(line)["kind"] for line in path.read_text("utf-8").splitlines()] if path.exists() else []

    def check_reset(self) -> None:
        self.assert_error(self.a.call("GET", "/play/v1/me"), 404, "no_character")
        self.assertNotIn(self.a.player_id, self.service.world.players)
        self.assertEqual(self.service.world.removing, set())
        self.assertNotIn(self.a.player_id, json.loads((self.base / "data/play/world/world.json").read_text("utf-8"))["commits"])
        self.assertIn("reset", self.noted())
        self.assertEqual(self.a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)      # the name is free
        me = self.a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual((me["state_version"], me["flags"], me["opening"]["zone_name"]), (0, [], "石燈港"))
        status, _, _, body = self.act(self.a, "#lit 點燈", self.cid)                # the old id matches nothing
        self.assertEqual(status, 202, body)
        self.assertEqual(self.wait_turn(self.a, body["turn"]["id"])["status"], "committed")
        self.assertEqual(len(self.b.call("GET", "/play/v1/turns")[3]["items"]), 1)

    def test_a_reset_stopped_at_any_write_is_finished_by_the_next_start(self):
        self.prepared()
        self.stopper()
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        nothing = finished = 0
        for after in (False, True):
            for point in itertools.count():
                shutil.rmtree(self.base / "data")
                shutil.copytree(kept, self.base / "data")
                for outside in (self.log_path, self.log_path + ".generation"):       # (not a backup put back: all begins anew)
                    Path(outside).unlink(missing_ok=True)
                self.start(erasure_log=self.log_path)
                left, patches = stopped_at(point, after)
                with patches[0], patches[1], patches[2]:
                    try:
                        self.service.reset_character(self.a.player_id)
                    except Stopped:
                        pass
                with self.subTest(after=after, point=point):
                    self.restart(erasure_log=self.log_path)               # never refused
                    if self.a.player_id in self.service.world.players:    # stopped before the mark: nothing changed
                        nothing += 1
                        me = self.a.call("GET", "/play/v1/me")[3]["me"]
                        self.assertEqual((me["state_version"], [f["id"] for f in me["flags"]]), (2, ["lantern_lit"]))
                        self.assertEqual(len(self.a.call("GET", "/play/v1/turns")[3]["items"]), 2)
                        self.assertEqual(self.noted(), [])
                    else:
                        finished += 1
                        self.check_reset()
                self.stopper()
                if left[0] >= 0:
                    break
        # the write that says it is begun never came; or it came and said that it had not, and was taken back by the stop
        self.assertEqual(nothing, 2)
        self.assertGreater(finished, 8)

    def test_a_reset_that_could_not_be_done_is_done_by_the_command_given_again(self):
        from theseed_server.play import PlayError
        self.prepared()
        real = self.service._note_erasure
        self.service._note_erasure = lambda *a: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        with self.assertRaises(PlayError) as caught:
            self.service.reset_character(self.a.player_id)
        self.assertEqual((caught.exception.status, caught.exception.code), (500, "reset_incomplete"))
        self.assertNotIn(self.a.player_id, caught.exception.message)
        self.assertIn("a reset stopped part way: OSError", self.log.getvalue())
        self.assertEqual(self.play_turn(self.b, "#lit 點燈")["status"], "committed")         # the world goes on
        self.service.sweep_retention()
        # a character asked for now, whatever its name, is told to come again: the name is not in use, and asking is
        # never counted as a name that failed
        for name in ("阿石", "晨星") * 8:
            status, headers, _, body = self.a.call("POST", "/play/v1/character", {"name": name})
            self.assertEqual((status, body["error"]["code"], header(headers, "retry-after")), (503, "server_busy", "5"), body)
        self.service._note_erasure = real
        self.service.reset_character(self.a.player_id)
        self.assertEqual(self.noted(), ["reset"])
        items = self.b.call("GET", "/play/v1/turns")[3]["items"]
        self.assertEqual(len(items), 2)
        self.assertEqual(self.a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assertEqual(self.a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)

    def test_while_a_reset_is_not_finished_the_player_does_nothing(self):
        """The turn records could not be written: the file is marked, the character is still there: every request of the
        player is 503 until the reset is done."""
        from theseed_server.play import PlayError
        self.prepared()
        real = self.service._write_turns
        self.service._write_turns = lambda pid: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        with self.assertRaises(PlayError):
            self.service.reset_character(self.a.player_id)
        self.service._write_turns = real
        for call in (lambda: self.a.call("GET", "/play/v1/me"), lambda: self.act(self.a, "#look 看看"),
                     lambda: self.a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})):
            self.assert_error(call(), 503, "server_busy")
        self.restart(erasure_log=self.log_path)
        self.assertEqual(len(self.b.call("GET", "/play/v1/turns")[3]["items"]), 1)
        self.check_reset()

    def test_a_half_done_reset_neither_hides_nor_makes_a_rollback(self):
        """The start's rollback check passes over the player being reset, and still finds another player's: refused, the
        reset not gone on with; put right, it is finished. A damaged turn file of the player goes with the reset, never
        to `quarantine/`."""
        from theseed_server.play_store import StoreError
        self.prepared()
        left, patches = stopped_at(1, True)                       # the mark, then one more write: the turn records
        with patches[0], patches[1], patches[2]:
            with self.assertRaises(Stopped):
                self.service.reset_character(self.a.player_id)
        self.stopper()
        mine, other = (self.base / f"data/play/turns/{p.player_id}.json" for p in (self.a, self.b))
        mine.write_text("{ damaged", "utf-8")
        good = other.read_text("utf-8")
        other.write_text(good.replace(json.loads(good)["turns"][-1]["commit_mark"], "0" * 32), "utf-8")
        before = {p: p.read_bytes() for p in sorted((self.base / "data").rglob("*")) if p.is_file() and p.suffix == ".json"}
        with self.assertRaises(StoreError) as caught:
            self.start(erasure_log=self.log_path)
        place = sorted(p.name for p in other.parent.iterdir()).index(other.name) + 1
        self.assertIn(f"(file {place} of 2, by name, in <data>/play/turns)", str(caught.exception))
        for client in (self.a, self.b):
            self.assertNotIn(client.player_id, str(caught.exception) + self.log.getvalue())
        self.assertEqual({p: p.read_bytes() for p in before}, before)
        other.write_text(good, "utf-8")
        self.start(erasure_log=self.log_path)
        self.assertFalse((self.base / "data/play/quarantine").exists())
        self.check_reset()


class EarlyDataTests(PlayCase):
    """The data directory of an early version (`fixtures/data-f53b1fc.json`, made by that version's own server): several
    players in two zones, moves back and forth, two moves stopped in the middle, a turn the world had committed and the
    records had not, one whose player file was written and world.json was not. Every player goes on where they were."""

    @classmethod
    def setUpClass(cls):
        cls.early = json.loads(EARLY.read_text("utf-8"))

    def put(self) -> None:
        shutil.rmtree(self.base / "data", ignore_errors=True)
        for rel, text in self.early["files"].items():
            path = self.base / "data" / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, "utf-8")
        for top, _, names in os.walk(self.base / "data"):
            os.chmod(top, 0o700)
            for name in names:
                os.chmod(os.path.join(top, name), 0o600)

    def settings(self, **play):
        from dataclasses import replace
        return replace(super().settings(**play), accept_pack_change=True)     # the example pack may be edited since

    def files(self) -> dict[str, object]:
        """What the data directory holds of the players and the world (JSON as values), but what a start always writes
        afresh: the times it judged a turn at, the marks of the memory's groups, the keys and locks."""
        out = {}
        root = self.base / "data" / "play"
        for path in sorted(root.rglob("*")):
            rel = path.relative_to(root).as_posix()
            if not path.is_file() or rel.endswith((".lock", "/version")) or rel.startswith(("sessions", "admin", "quarantine")):
                continue
            if rel.endswith(".json"):
                data = json.loads(path.read_text("utf-8"))
                for turn in data.get("turns", []) if rel.startswith("turns/") else []:
                    turn["finished_at"] = None
                out[rel] = data
            elif path.stat().st_size:
                out[rel] = path.read_bytes()
        return out

    def check(self) -> None:
        """Every player is where the old server would have shown them, with everything they had."""
        for user, pid in self.early["players"].items():
            with self.subTest(user):
                was = self.early["seen"][user]
                a = self.login(user)
                self.assertEqual(a.player_id, pid)
                me = a.call("GET", "/play/v1/me")[3]["me"]
                self.assertEqual({k: v for k, v in me.items() if k not in ("active_turn", "view")},
                                 {k: v for k, v in was["me"].items() if k != "active_turn"})
                turns = a.call("GET", "/play/v1/turns?limit=50")[3]["items"]
                self.assertEqual([{k: t.get(k) for k in ("seq", "status", "action", "narration", "state")} for t in turns],
                                 [{k: t.get(k) for k in ("seq", "status", "action", "narration", "state")}
                                  for t in was["turns"]])

    def test_every_player_goes_on_where_the_old_server_had_them(self):
        self.put()
        old_world = json.loads(self.early["files"]["play/world/world.json"])
        self.start()
        self.check()
        world = json.loads((self.base / "data/play/world/world.json").read_text("utf-8"))
        for key in ("version", "turn", "minute", "seed", "shared_flags", "commits", "events"):
            self.assertEqual(world[key], old_world[key], key)
        self.assertEqual({z: e["world_flags"] for z, e in world["zones"].items()},
                         {z: e["world_flags"] for z, e in old_world["zones"].items()})
        players = json.loads((self.base / "data/play/players.json").read_text("utf-8"))["players"]
        old_players = json.loads(self.early["files"]["play/players.json"])["players"]
        for pid, rec in players.items():
            gone = {"visited", "opening", "moves", "moving"}
            self.assertEqual({k: v for k, v in rec.items() if k not in ("session_checked", "last_check", "member_checked_at")
                              and k in old_players[pid]} | {k: None for k in gone & set(rec)},
                             {k: v for k, v in old_players[pid].items() if k not in gone and k in rec
                              and k not in ("session_checked", "last_check", "member_checked_at")})
        kept = {pid: json.loads((self.base / f"data/play/world/players/{pid}.json").read_text("utf-8"))
                for pid in self.early["players"].values()}
        for pid, state in kept.items():
            self.assertEqual(list(state), list(shared_module.PLAYER_KEYS))
            old = json.loads(self.early["files"][f"play/world/players/{pid}.json"])
            old = old if old["commit"] == old_world["commits"].get(pid) else old["previous"]
            for key in ("personal_flags", "shared_flags", "turns", "commit", "cursor", "last_replies", "name"):
                self.assertEqual(state[key], old[key], key)
            self.assertEqual(state["zones"].get(old["zone"], {}).get("history", []), old["history"])
        # the next turn's requests hold the history the old server's did, and the player plays on
        for n, (user, pid) in enumerate(self.early["players"].items()):
            a = self.login(user)
            sent, real = {}, self.model.chat_json
            self.model.scripts[f"#n{n}"] = (plan(f"第{n}次散步"), scene(f"第{n}個人沿著堤岸慢慢走，看了一會海。"))
            self.model.chat_json = lambda messages, schema, name, *r, **k: (
                sent.setdefault(name, json.loads(json.dumps(messages[1:-1], ensure_ascii=False))),
                real(messages, schema, name, *r, **k))[1]
            turn = self.play_turn(a, f"#n{n} 我四處走走")
            self.model.chat_json = real
            self.assertEqual(turn["status"], "committed")
            self.assertEqual(turn["state"]["state_version"], self.early["seen"][user]["me"]["state_version"] + 1)
            self.assertEqual(sent, self.early["seen"][user]["next"], user)
            self.assertIsNone(a.call("GET", "/play/v1/me")[3]["me"]["opening"])

    def test_a_first_start_stopped_at_any_write_ends_the_same(self):
        """The process ends at each write the first start makes, before it and after it; the next start finishes: the same
        files, and every player as the old server had them. (A second start of a finished one changes nothing.)"""
        self.put()
        self.start()
        self.stopper()
        done = self.files()
        self.start()
        self.stopper()
        self.assertEqual(self.files(), done)
        stops = 0
        for after in (False, True):
            for point in itertools.count():
                self.put()
                left, patches = stopped_at(point, after)
                with patches[0], patches[1], patches[2]:
                    try:
                        self.start()
                        self.stopper()
                    except Stopped:
                        stops += 1
                if left[0] >= 0:
                    break
                with self.subTest(after=after, point=point):
                    self.start()
                    self.stopper()
                    self.assertEqual(self.files(), done)
        self.assertGreater(stops, 40)
        self.start()
        self.check()

    def test_a_player_file_that_cannot_be_written_yet_is_moved_over_by_a_later_start(self):
        """The disk refuses the files of three players at the first start: they play on all the same (nothing of theirs is
        lost), players.json keeps what it held of them, and the next start writes them."""
        self.put()
        refused = {self.early["players"][u] for u in ("1001", "1005", "1008")}
        real = shared_module.SharedSave.write_player

        def write(save, data):
            if data["player_id"] in refused:
                raise OSError(28, "No space left on device")
            return real(save, data)
        with mock.patch.object(shared_module.SharedSave, "write_player", write):
            self.start()
            self.assertEqual(self.service.world.unmigrated, refused)
            self.check()
            players = json.loads((self.base / "data/play/players.json").read_text("utf-8"))["players"]
            self.assertEqual({pid for pid, rec in players.items() if "visited" in rec}, refused)
        self.restart()
        self.assertEqual(self.service.world.unmigrated, set())
        self.check()
        players = json.loads((self.base / "data/play/players.json").read_text("utf-8"))["players"]
        self.assertFalse(any("visited" in rec for rec in players.values()))

    def test_a_start_that_is_refused_moves_nothing_over(self):
        """The world put back alone (a player's newest turn is not in it): refused, every file as it was."""
        self.put()
        path = self.base / "data" / "play" / "turns" / f"{self.early['players']['1002']}.json"
        data = json.loads(path.read_text("utf-8"))
        data["turns"][-1]["commit_mark"] = "0" * 32
        path.write_text(json.dumps(data), "utf-8")
        before = self.files()
        from theseed_server.play_store import StoreError
        with self.assertRaises(StoreError):
            self.start()
        self.assertEqual({k: v for k, v in self.files().items() if k in before}, before)


if __name__ == "__main__":
    unittest.main()
