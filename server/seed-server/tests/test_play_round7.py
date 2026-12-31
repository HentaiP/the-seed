#!/usr/bin/env python3
"""The play API (RFC-0004) after its seventh review: names are told apart by one rule, an address is one address however
a dual-stack socket writes it, what waits for the work under way waits for all of it, a write that fails leaves the memory
as the disk is, and nothing that failed once holds up what comes after it.

    python server/seed-server/tests/test_play_round7.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import PlayCase, header  # noqa: E402
from test_play_round6 import wait_for  # noqa: E402
from theseed.core.text import fold_name  # noqa: E402
from theseed.session.shared import SharedWorld, WorldNeedsReopen  # noqa: E402
from theseed_server import play as play_module, play_admin  # noqa: E402
from theseed_server.play import PlayError  # noqa: E402
from theseed_server.play_admin import DONE, INBOX, TAKEN, Inbox  # noqa: E402
from theseed_server.play_http import client_address, trusted_peer  # noqa: E402
from theseed_server.play_store import StoreError  # noqa: E402

DAY = test_play.DAY

# --------------------------------------------------------------------------- one rule for names


class OneNameRuleTests(PlayCase):
    """RFC-0004 §2.4: a name is reserved, taken and looked up by the rule the world tells its players apart by."""

    #: a mark that no letter before it takes: a reader hardly sees it, and the world's rule leaves it out
    MARKED = ("Adminﾞ", "GMﾞ", "Systemﾟ", "ＧＭﾟ", "老船家ﾞ", "老ﾞ船家", "Fenwickﾟ", "Admin-ﾞ", "GM-ﾞ", "System·ﾟ", "老船家-ﾞ", "ﾞ-Admin", "a-ﾞ-b", "GMŀ")

    def create(self, client, name):
        return client.call("POST", "/play/v1/character", {"name": name})

    def before_the_rule(self):
        """Characters are made as a server made them that let a mark stand anywhere."""
        return mock.patch.object(play_module, "name_problem", lambda name: None)

    def test_a_mark_that_belongs_to_no_letter_is_in_no_new_name(self):
        self.start(reserved_names=("Fenwick",))
        a = self.login("1001")
        for name in self.MARKED:
            with self.subTest(name):
                self.service.name_failures.events.clear()
                status, _, _, body = self.create(a, name)
                self.assertEqual((status, body["error"]["code"], body["error"]["details"]), (422, "invalid_name", {"reason": "format"}))
        self.assertEqual(self.service.world.players, {})

    def test_a_character_that_has_such_a_name_keeps_it(self):
        """It is read, plays, and is found as before; the name stays taken."""
        self.start()
        had, clients = ("Aldenﾞ", "Berta-ﾞ", "ﾞ-Celia", "d-ﾞ-e", "Emmaŀ"), []
        with self.before_the_rule():
            for n, name in enumerate(had):
                clients.append(self.player(f"100{n}", name))
        self.restart()
        self.assertEqual(sorted(state.name for state in self.service.world.players.values()), sorted(had))
        for client, name in zip(clients, had):
            with self.subTest(name):
                self.assertEqual(client.call("GET", "/play/v1/me")[3]["me"]["character"]["name"], name)
                self.assertEqual(self.service.find_player(f"name:{name}"), client.player_id)
                self.assertEqual(self.play_turn(client, "#look 看看四周")["status"], "committed")
        status, _, _, body = self.create(self.login("2001"), "Alden")
        self.assertEqual((status, body["error"]["code"]), (409, "name_taken"))

    def test_what_is_reserved_is_read_by_the_same_rule(self):
        """However an operator, or the pack's author, wrote it."""
        self.start(reserved_names=("Ｆｅｎｗｉｃｋ", "ｶﾞｲ", "Warden\u200b", "引路人ﾟ"))
        a = self.login("1001")
        for name in ("fenwick", "ガイ", "warden", "引路人"):
            with self.subTest(name):
                status, _, _, body = self.create(a, name)
                self.assertEqual((status, body.get("error", {}).get("details")), (422, {"reason": "reserved"}))

    def test_a_mark_that_makes_another_letter_makes_another_name(self):
        self.start(reserved_names=("カイ", "ハナ"))
        for user, name in (("1", "ｶﾞｲ"), ("2", "ﾊﾞﾅ"), ("3", "ﾊﾟﾅ")):
            with self.subTest(name):
                self.assertEqual(self.create(self.login(user), name)[0], 201)
        for user, name in (("4", "ガイ"), ("5", "バナ")):
            with self.subTest(name):
                status, _, _, body = self.create(self.login(user), name)
                self.assertEqual((status, body["error"]["code"]), (409, "name_taken"))

    def test_an_operator_finds_a_player_by_what_the_world_takes_for_the_name(self):
        self.start()
        with self.before_the_rule():
            a = self.player("1001", "Aldenﾞ")
        for ref in ("Aldenﾞ", "alden", "ＡＬＤＥＮ"):
            self.assertEqual(self.service.find_player(f"name:{ref}"), a.player_id, ref)
        self.assertEqual({fold_name(state.name) for state in self.service.world.players.values()}, {"alden"})
        with self.assertRaises(KeyError):
            self.service.find_player("name:Aldem")


# --------------------------------------------------------------------------- one address, however it is written


class MappedAddressTests(PlayCase):
    """A socket that takes IPv4 and IPv6 alike says an IPv4 peer as `::ffff:a.b.c.d`: the same address."""

    def test_a_proxy_is_known_however_the_socket_writes_its_address(self):
        for peer in ("127.0.0.1", "::ffff:127.0.0.1", "::ffff:7f00:1", " ::FFFF:127.0.0.1 "):
            for listed in ("127.0.0.1", "::ffff:127.0.0.1"):
                with self.subTest(peer=peer, listed=listed):
                    self.assertTrue(trusted_peer(peer, (listed,)))
                    self.assertEqual(client_address(peer, ["9.9.9.9, 1.2.3.4"], (listed,)), "1.2.3.4")
        for peer in ("::ffff:127.0.0.2", "::1", "::7f00:1", "nonsense", ""):
            with self.subTest(peer=peer):
                self.assertFalse(trusted_peer(peer, ("127.0.0.1",)))
                self.assertEqual(client_address(peer, ["1.2.3.4"], ("127.0.0.1",)), peer)

    def test_a_hop_is_read_the_same_way(self):
        trusted = ("127.0.0.1", "10.0.0.7")
        self.assertEqual(client_address("127.0.0.1", ["1.2.3.4, ::ffff:10.0.0.7"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["::ffff:1.2.3.4"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["2001:db8::1"], trusted), "2001:db8::1")

    def test_players_behind_one_proxy_do_not_share_one_address(self):
        self.start()
        real = self.app.play_routes.address_of
        seen = []

        def mapped(h):
            h.client_address = ("::ffff:127.0.0.1", *h.client_address[1:])      # as a socket of both kinds has it
            seen.append(real(h))
            return seen[-1]
        self.app.play_routes.address_of = mapped
        for client in ("1.2.3.4", "5.6.7.8"):
            status, got, _, _ = self.call("GET", "/play/v1/auth/login", headers={"X-Forwarded-For": client})
            self.assertEqual((status, header(got, "location") is not None), (302, True))
        self.assertEqual(set(seen), {"1.2.3.4", "5.6.7.8"})
        self.assertEqual({held["address"] for held in self.service.pending.values()}, {"1.2.3.4", "5.6.7.8"})
        self.assertNotIn("X-Forwarded-For", self.log.getvalue())
        self.assertEqual(play_module.rate_key("::ffff:1.2.3.4"), play_module.rate_key("1.2.3.4"))


# --------------------------------------------------------------------------- a reopen waits for all that uses the world


class ReopenWaitsTests(PlayCase):
    """The world is closed under nobody: not under a turn's save, and as little under what a player is held for (`busy`), a
    sweep's trim (`trimming`) or the removal of old backups (`expiring`)."""

    def held_in(self, owner, name: str):
        """The next call of `owner.name` waits for the second event, having set the first."""
        inside, go, real = threading.Event(), threading.Event(), getattr(owner, name)
        self.addCleanup(go.set)

        def held(*args, **kw):
            if not inside.is_set():
                inside.set()
                go.wait(20)
            return real(*args, **kw)
        setattr(owner, name, held)
        return inside, go

    def in_background(self, fn, *args):
        box = {}

        def run():
            try:
                box["result"] = fn(*args)
            except BaseException as failure:      # noqa: BLE001 - looked at by the test
                box["error"] = failure
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        return box, thread

    def reopen_meets(self, inside, go, box, thread, held) -> SharedWorld:
        """The world fails while `thread` is `inside` what `held()` says of the service: it is closed only after."""
        service, world = self.service, self.service.world
        closed, real, waits = [], world.close, threading.Event()
        world.close = lambda: (closed.append(set(held())), real())
        self.assertTrue(inside.wait(10), box)
        self.assertTrue(held())
        wait = service.lock.wait

        def waiting(timeout=None):
            if threading.current_thread() is service._reopen_thread:
                waits.set()
            return wait(timeout)
        with mock.patch.object(service.lock, "wait", waiting):
            service._world_failed(WorldNeedsReopen("a test"))
            self.assertTrue(waits.wait(10) or closed, "the reopen neither waits nor goes on")
            self.assertEqual(closed, [], "the world was closed under a change")
            go.set()
            thread.join(20)
        self.assertTrue(wait_for(lambda: service.world_down is None))
        self.assertEqual(closed, [set()])
        self.assertIsNot(service.world, world)
        return service.world

    def test_a_deletion_under_way_is_done_before_the_world_is_closed(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#secret 告訴船家")
        inside, go = self.held_in(self.service, "_remove_set_aside")          # their message is failed, nothing else is gone yet
        box, thread = self.in_background(self.service.delete_actions, a.player_id)
        world = self.reopen_meets(inside, go, box, thread, lambda: self.service.busy)
        self.assertEqual(box["result"]["turns"], 1)
        self.assertEqual(world.players[a.player_id].history, [])
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_character_that_cannot_be_recorded_leaves_none_in_the_world_that_is_opened(self):
        self.start()
        a = self.login("1001")
        inside, go = self.held_in(self.service.world, "remove_player")        # it is in the world, and is to be taken out again
        real, world = self.service._save_players, self.service.world

        def full():
            if a.player_id in world.players:
                raise OSError(28, "No space left on device")
            real()
        with mock.patch.object(self.service, "_save_players", full):
            box, thread = self.in_background(self.service.create_character, a.player_id, {"name": "阿石"})
            world = self.reopen_meets(inside, go, box, thread, lambda: self.service.busy)
        self.assertEqual(box["error"].code, "server_busy")
        self.assertEqual((world.players, self.service.players[a.player_id]["character"]), ({}, None))
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)

    def test_a_sweep_and_the_removal_of_backups_are_done_before_it_is_closed_and_none_begins_meanwhile(self):
        for owner, name, held in ((lambda: self.service, "_trim", "trimming"), (lambda: self.service.world, "expire_memory_backups", "expiring")):
            with self.subTest(held):
                self.start(action_retention_days=30)
                a = self.player("1001", "阿石")
                self.play_turn(a, "#look 看看")
                self.clock[0] += 31 * DAY
                inside, go = self.held_in(owner(), name)
                box, thread = self.in_background(self.service.sweep_retention)
                world = self.reopen_meets(inside, go, box, thread, lambda: {held} if getattr(self.service, held) else set())
                self.assertEqual(box, {"result": None})
                self.assertEqual(world.players[a.player_id].history, [])
                self.play_turn(self.login("1001"), "#look 再看看")
                self.clock[0] += 31 * DAY
                self.service.world_down = "a test"
                with mock.patch.object(self.service, "_trim", side_effect=AssertionError("trimmed while the world is down")):
                    self.service.sweep_retention()
                self.service.world_down = None
                self.assertEqual(self.service.trimming, set())
                self.stopper()
                test_play.shutil.rmtree(self.base / "data")

    def test_a_command_that_waits_for_a_turn_does_not_wait_for_the_reopen_that_waits_for_it(self):
        """The turn is one whose commit is not known: it ends once the world was opened again, and the world is opened
        again once nobody holds a player."""
        self.start()
        a = self.player("1001", "阿石")
        for command in ("reset_character", "delete_actions"):
            with self.subTest(command):
                entered, let = self.model.hold("#look")
                turn = self.act(a, "#look 看看")[3]["turn"]["id"]
                self.assertTrue(entered.wait(10))
                box, thread = self.in_background(getattr(self.service, command), a.player_id)
                self.assertTrue(wait_for(lambda: a.player_id in self.service.busy))
                world = self.service.world
                self.service._commit_unknown(self.service.turn_index[turn], WorldNeedsReopen("a test"))
                thread.join(10)
                self.assertFalse(thread.is_alive(), "the command waits for the turn, the turn for the reopen, and the reopen for the command")
                self.assertIsInstance(box["error"], play_module.NotStarted)
                self.assertEqual(box["error"].code, "server_busy")
                self.assertTrue(wait_for(lambda: self.service.world_down is None and self.service.world is not world))
                let.set()
                self.assertEqual(self.wait_turn(a, turn)["status"], "voided")
                self.assertEqual((self.service.busy, self.service.deleting), (set(), set()))
        self.assertEqual(self.service.delete_actions(a.player_id)["turns"], 2)

    def test_what_a_world_that_was_closed_says_is_not_said_of_the_one_opened_since(self):
        self.start()
        service, now = self.service, self.service.world

        class Closed:
            needs_reopen = None

            def advance_clock(self, minutes):
                service.world = now
                raise WorldNeedsReopen("it was closed")
        service.world = Closed()
        service.advance_clock(self.clock[0] + 120)
        self.assertIsNone(service.world_down)
        self.assertIs(service.world, now)

    def test_a_start_that_fails_waits_for_the_world_being_opened_again(self):
        """Nothing of it stays open: the same data directory is served by the next start."""
        self.start()
        self.stopper()
        real, worlds, failed, reopening = play_module.PlayService._open_world, [], [], threading.Event()

        def slow(service, *args, **kw):
            reopen = service.world is not None
            worlds.append(real(service, *args, **kw))
            if reopen:                            # it goes on once the start has given up
                reopening.set()
                self.assertTrue(wait_for(lambda: service.closing))
            return worlds[-1]

        def fails(service, *args):
            failed.append(service)
            service._world_failed(WorldNeedsReopen("a test"))
            self.assertTrue(reopening.wait(10))
            raise StoreError("the start fails")
        with mock.patch.object(play_module.PlayService, "_open_world", slow), \
                mock.patch.object(play_module.PlayService, "_next_generation", fails), self.assertRaisesRegex(StoreError, "the start fails"):
            self.start()
        failed[0]._reopen_thread.join(10)
        self.assertEqual([world._life.refusal() is not None for world in worlds], [True, True])
        self.start()


# --------------------------------------------------------------------------- what fails once holds up nothing after it


class QueueGoesOnTests(PlayCase):
    def test_the_turn_behind_one_that_could_not_be_started_is_started(self):
        """It was no head of its queue when the starts were made, and nothing else would come: the periodic work looks."""
        self.start()
        a, *others = (self.player(str(1001 + n), name) for n, name in enumerate(("阿石", "小滿", "晨星", "拿起", "看著")))
        entered, go = self.model.hold("#look")
        first = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(entered.wait(10))
        queued = [self.act(client, "#lit 點燈")[3]["turn"]["id"] for client in others]
        real, failures = self.service._thread, [3]                            # (the end of a turn starts what may twice)

        def no_thread(what, fn, *args):
            if what == "turn" and failures[0]:
                failures[0] -= 1
                raise RuntimeError("can't start new thread")
            return real(what, fn, *args)
        self.service._thread = no_thread
        go.set()
        self.assertEqual(self.wait_turn(a, first)["status"], "committed")
        self.assertTrue(wait_for(lambda: failures == [1]))
        for client, turn in zip(others[:2], queued):
            self.assertEqual(self.wait_turn(client, turn)["error"]["code"], "internal")
        with self.service.lock:
            self.assertEqual([t.id for t in self.service.queues["zone-a"]], queued[2:])
        self.service.tick()                       # one a round: when no thread can be had, the queue is not emptied at once
        self.assertEqual(self.wait_turn(others[2], queued[2])["error"]["code"], "internal")
        self.assertEqual(self.service.turn_index[queued[3]].status, "queued")
        self.service.tick()
        self.assertEqual(self.wait_turn(others[3], queued[3])["status"], "committed")

    def test_the_periodic_work_starts_nothing_that_is_not_to_be_started(self):
        self.start(max_running_turns=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        entered, go = self.model.hold("#look")
        first = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(entered.wait(10))
        second = self.act(b, "#look 看看")[3]["turn"]["id"]
        with mock.patch.object(self.service, "_schedule", side_effect=AssertionError("nothing may start")):
            self.service._start_waiting()                                     # the pool is full
            self.service.world_down, down = "a test", self.service.world_down
            self.service.running, running = set(), self.service.running
            self.service._start_waiting()                                     # the world is down
            self.service.world_down, self.service.running = down, running
        go.set()
        self.assertEqual([self.wait_turn(x, t)["status"] for x, t in ((a, first), (b, second))], ["committed"] * 2)
        with mock.patch.object(self.service, "_schedule", side_effect=AssertionError("nothing waits")):
            self.service._start_waiting()


class SetAsideLinkTests(PlayCase):
    @unittest.skipUnless(test_play.os.name == "posix", "links are POSIX here")
    def test_a_link_among_what_was_set_aside_stops_no_deletion(self):
        """It is not followed: what it leads to is no record a start set aside. One named like the player's goes, itself."""
        self.start()
        a = self.player("1001", "阿石")
        quarantine, elsewhere = self.service.root.path / "quarantine", self.base / "elsewhere.json"
        quarantine.mkdir()
        elsewhere.write_text('{"player_id": "%s"}' % a.player_id, "utf-8")
        others, own = quarantine / "p_other.json.1800000000.00000001.support.bad", quarantine / f"{a.player_id}.json.1800000000.00000002.turns.bad"
        for link, target in ((others, elsewhere), (own, elsewhere), (quarantine / "p_none.json.1800000000.00000003.bad", self.base / "nowhere")):
            link.symlink_to(target)
        self.assertEqual(self.service.delete_actions(a.player_id)["set_aside"], 1)
        self.assertEqual((others.is_symlink(), own.is_symlink(), elsewhere.exists()), (True, False, True))


class StoppedTests(PlayCase):
    """Once the last write of a stop was made, nothing is decided: the next start judges what the disk says."""

    def shut(self) -> list:
        """The service as `close` leaves it once it gave up on the answer; what is written from here on."""
        written, real = [], self.service.files.write_bytes
        self.service.files.write_bytes = lambda rel, payload: (written.append(rel), real(rel, payload))
        with self.service.lock:
            self.service.closing = self.service._shut = True
        return written

    def test_an_answer_that_comes_after_the_stop_writes_nothing(self):
        for fails in (True, False):
            with self.subTest(fails=fails):
                self.support = test_play.EchoSupport()
                self.support.hold, self.support.fail = (threading.Event(), threading.Event()), fails
                self.start(rate_limits=test_play.RateLimits(enabled=True))
                a = self.player("1001", "阿石")
                left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"]  # noqa: E731,B023
                full = left()
                status, _, _, body = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(test_play.uuid.uuid4()), "text": "我在哪裡？"})
                self.assertEqual(status, 202, body)
                self.assertTrue(self.support.hold[0].wait(10))
                written, quota = self.shut(), (self.service.root.path / "quota.json").read_bytes()
                self.clock[0] += play_module.SUPPORT_REPLY_SECONDS
                self.service._expire_support(self.clock[0])
                self.assertEqual((self.service.support_running, self.service.support_late), (1, set()))
                self.support.hold[1].set()
                self.assertTrue(wait_for(lambda: not self.service.support_running))
                self.assertEqual((written, (self.service.root.path / "quota.json").read_bytes()), ([], quota))
                counted = [q for window in (self.service.support_failures, self.service.support_refunds) for q in window.events.values() if q]
                self.assertEqual((self.service.message_ends, counted), ({}, []))
                self.service.closing = self.service._shut = False             # (so that the stop below is one)
                self.stopper()
                self.start(rate_limits=test_play.RateLimits(enabled=True))
                message = a.call("GET", f"/play/v1/support/messages/{body['message']['id']}")[3]["message"]
                self.assertEqual((message["status"], left()), ("failed", full))
                self.stopper()
                test_play.shutil.rmtree(self.base / "data")

    def test_an_answer_of_discord_that_comes_after_the_stop_changes_nothing(self):
        self.start()
        a = self.login("1001")
        rec = self.service.players[a.player_id]
        before, written = dict(rec), self.shut()
        self.discord.members.clear()
        self.service._ask_membership(a.player_id, rec["discord_id"], self.clock[0], rec["next_check"])
        self.assertEqual((rec, written), (before, []))
        self.service.closing = self.service._shut = False


class InterruptedCommandTests(PlayCase):
    """A command a stop left claimed is answered at the next start, whatever fails for a moment then."""

    NAME = "1800000000000-0000abcd.json"

    def claimed(self) -> None:
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        taken = self.base / "data" / "play" / "admin" / "taken"
        taken.mkdir(parents=True, exist_ok=True)
        (taken / self.NAME).write_text('{"command": "delete-actions", "player": "%s"}' % a.player_id, "utf-8")

    def place(self, rel: str):
        return self.base / "data" / "play" / rel / self.NAME

    def test_one_that_cannot_be_listed_at_the_start_is_answered_later_and_nothing_is_carried_out_before(self):
        self.claimed()
        real, failures = Inbox._names, [2]

        def flaky(inbox, rel):
            if rel == TAKEN and failures[0]:
                failures[0] -= 1
                raise OSError(5, "I/O error")
            return real(inbox, rel)
        waiting = self.base / "data" / "play" / INBOX / "1800000000001-0000abcd.json"
        waiting.parent.mkdir(parents=True, exist_ok=True)
        waiting.write_text('{"command": "notice", "text": "維護公告"}', "utf-8")
        with mock.patch.object(Inbox, "_names", flaky):
            self.start()
            self.assertFalse(self.place(DONE).exists())
            self.assertTrue(waiting.exists())     # (what is claimed now would be taken for what the stop left)
            self.service.tick()
            self.assertTrue(waiting.exists())
            self.assertEqual(self.log.getvalue().count("could not be listed at the start: OSError"), 1)
            self.service.tick()
        self.assertIn("interrupted", self.place(DONE).read_text("utf-8"))
        self.assertEqual((self.place(TAKEN).exists(), waiting.exists()), (False, False))
        self.assertEqual([i["text"] for i in self.service.announcements["items"] if i["kind"] == "notice"], ["維護公告"])

    def test_one_whose_answer_cannot_be_written_stays_claimed_until_it_is(self):
        self.claimed()
        real, failures = play_admin.SaveRoot.write_atomic, [2]

        def full(root, rel, data):
            if str(rel).startswith(DONE) and failures[0]:
                failures[0] -= 1
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        with mock.patch.object(play_admin.SaveRoot, "write_atomic", full):
            self.start()
            self.assertEqual((self.place(DONE).exists(), self.place(TAKEN).exists()), (False, True))
            self.service.tick()
            self.assertEqual((self.place(DONE).exists(), self.place(TAKEN).exists()), (False, True))
            self.assertEqual(self.log.getvalue().count("answer could not be written"), 1)
            self.service.tick()
        self.assertIn("interrupted", self.place(DONE).read_text("utf-8"))
        self.assertFalse(self.place(TAKEN).exists())

    def test_a_command_whose_answer_was_lost_is_answered_by_the_next_start_and_not_carried_out_again(self):
        self.start()
        self.service.root.makedirs(INBOX)
        self.service.root.write_atomic(f"{INBOX}/{self.NAME}", '{"command": "notice", "text": "公告"}'.encode("utf-8"))
        real = play_admin.SaveRoot.write_atomic

        def full(root, rel, data):
            if str(rel).startswith(DONE):
                raise OSError(28, "No space left on device")
            return real(root, rel, data)
        with mock.patch.object(play_admin.SaveRoot, "write_atomic", full):
            self.service.tick()
        self.service.tick()                       # (what this start claimed itself is not what a stop left)
        self.assertEqual((self.place(DONE).exists(), self.place(TAKEN).exists()), (False, True))
        self.restart()
        self.assertIn("interrupted", self.place(DONE).read_text("utf-8"))
        self.assertEqual(sum(i["kind"] == "notice" for i in self.service.announcements["items"]), 1)


# --------------------------------------------------------------------------- a write that fails


class FailedWriteTests(PlayCase):
    """What a write that fails was to say is not so in memory either: the memory is what the disk holds, and the same thing
    asked for again is done whole."""

    def on_disk(self, rel: str) -> dict:
        return json.loads((self.service.root.path / rel).read_text("utf-8"))

    def as_the_disk_says(self) -> None:
        service = self.service
        self.assertEqual(service.players, self.on_disk("players.json")["players"])
        self.assertEqual(service.by_discord, {rec["discord_id"]: pid for pid, rec in service.players.items()})
        for pid in service.players:
            for kind, held in (("turns", [t.rec for t in service.turns.get(pid, [])]), ("support", service.messages.get(pid, {}).get("messages", []))):
                there = (service.root.path / kind / f"{pid}.json").exists()
                self.assertEqual(held, self.on_disk(f"{kind}/{pid}.json")["turns" if kind == "turns" else "messages"] if there else [], kind)
            if (service.root.path / "turns" / f"{pid}.json").exists():        # ... and what the file says beside the turns
                beside = self.on_disk(f"turns/{pid}.json")
                self.assertEqual((service.earlier.get(pid) or [], service.withheld.get(pid) or []),
                                 (beside.get("earlier", []), beside.get("withheld", [])))
            for turn in service.turns.get(pid, []):
                self.assertIs(service.turn_index.get(turn.id), turn)
            for message in service.messages.get(pid, {}).get("messages", []):
                self.assertIs(service.message_index[message["id"]][1], message)

    def at_each_write(self, prepare, do, failed, done) -> int:
        """`do` with its first write failing, then its second, until none does; `failed` and `done` look at what it gave (or
        raised) and at what is there."""
        for n in range(1, 30):
            prepare()
            root, count = self.service.root, [0]
            real = root.write_atomic

            def write(rel, data, n=n, real=real, count=count):
                count[0] += 1
                if count[0] == n:
                    raise OSError(28, "No space left on device")
                real(rel, data)
            root.write_atomic = write
            try:
                with self.subTest(fails=n):
                    try:
                        found = do()
                    except PlayError as failure:
                        found = failure
                    if count[0] < n:
                        done(found)
                        return n - 1
                    failed(found)
                    self.as_the_disk_says()
            finally:
                root.write_atomic = real
            with self.subTest(again=n):
                done(do())
                self.as_the_disk_says()
        self.fail("it never came to an end")

    def signed_in(self, user: str, nick: str):
        """What a callback of `user` gives: (error, session value)."""
        self.discord.members[user] = nick
        url, binding = self.service.begin_login()
        state = test_play.urllib.parse.parse_qs(test_play.urllib.parse.urlsplit(url).query)["state"][0]
        self.discord.codes["code"] = user
        return self.service.finish_login({"state": [state], "code": ["code"]}, binding)[:2]

    def test_a_sign_in_that_cannot_be_written_leaves_no_player_and_no_membership_behind(self):
        self.start()
        self.player("1001", "阿石")
        pid, users = self.service.by_discord["1001"], iter(range(2000, 2100))
        user, known = [""], [()]

        def new():
            user[0], known[0] = str(next(users)), set(self.service.players)

        def refused(found):
            self.assertEqual(found, ("unavailable", None))

        def let_in(found):
            self.assertIsNone(found[0])
            self.assertEqual(self.service.players[self.service.by_discord[user[0]]]["display_name"], "新人")
            self.assertEqual(len(set(self.service.players) - known[0]), 1)
        self.assertEqual(self.at_each_write(new, lambda: self.signed_in(user[0], "新人"), refused, let_in), 2)

        def away():
            with self.service.lock:
                self.service._mark_not_member(pid, self.clock[0])
            user[0], known[0] = "1001", set(self.service.players)

        def back(found):
            self.assertIsNone(found[0])
            self.assertEqual((self.service.players[pid]["member"], self.service.players[pid]["display_name"]), (True, "回來的人"))
        self.assertEqual(self.at_each_write(away, lambda: self.signed_in("1001", "回來的人"), refused, back), 3)

    def conversation(self):
        """A server with a player who took a turn and wrote to support."""
        if self.stopper is not None:
            self.stopper()
            test_play.shutil.rmtree(self.base / "data", True)
        self.support = test_play.EchoSupport()
        self.start(rate_limits=test_play.RateLimits(enabled=True))
        self.a = a = self.player("1001", "阿石")
        self.play_turn(a, "#secret 告訴船家")
        status, _, _, body = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(test_play.uuid.uuid4()), "text": "我在哪裡？"})
        self.assertEqual(status, 202, body)
        self.read_until(a, f"/play/v1/support/messages/{body['message']['id']}", lambda got: got["message"]["status"] == "answered", "the message")
        self.assertTrue(wait_for(lambda: not self.service.support_running))
        with self.service.lock:
            self.service._save_players()          # (what a session's use changes in memory alone is none of this)
            [turn] = self.service.turns[a.player_id]
            self.service.withheld[a.player_id] = [turn.rec["commit_mark"]]
            self.service.earlier[a.player_id] = [{"zone": "zone-a", "created_at": self.clock[0], "planner_added": 2}]
            self.service._write_turns(a.player_id)
        self.assertEqual(set(self.on_disk(f"turns/{a.player_id}.json")), {"player_id", "seq", "turns", "withheld", "earlier"})

    def test_a_deletion_that_cannot_be_written_deleted_nothing_that_the_disk_still_holds(self):
        def failed(found):
            self.assertIsInstance(found, PlayError)
            self.assertEqual(found.code, "delete_incomplete")

        def done(found):
            self.assertNotIsInstance(found, PlayError)
            pid = self.a.player_id
            self.assertEqual((self.service.turns[pid], self.service.messages[pid]["messages"]), ([], []))
            self.assertIsNotNone(self.service.players[pid]["actions_deleted_at"])
            self.assertEqual(self.service.world.players[pid].history, [])
        self.assertGreaterEqual(self.at_each_write(self.conversation, lambda: self.service.delete_actions(self.a.player_id), failed, done), 3)

    def test_a_reset_that_cannot_be_written_took_nothing_that_the_disk_still_holds(self):
        def failed(found):
            self.assertEqual(found.code, "reset_incomplete")

        def done(found):
            self.assertIsNone(found)
            pid = self.a.player_id
            self.assertEqual((self.service.turns[pid], self.service.players[pid]["character"]), ([], None))
            self.assertNotIn(pid, self.service.world.players)
        self.assertGreaterEqual(self.at_each_write(self.conversation, lambda: self.service.reset_character(self.a.player_id), failed, done), 2)

    def test_an_announcement_that_could_not_be_written_is_written_by_the_periodic_work(self):
        """Not at the next event alone: the world keeps its newest events, and one it dropped by then would never be told."""
        self.start()
        a = self.player("1001", "阿石")
        real, failures = self.service.files.write, [2]

        def full(rel, value):
            if rel == "announcements.json" and failures[0]:
                failures[0] -= 1
                raise OSError(28, "No space left on device")
            return real(rel, value)
        self.service.files.write = full
        self.play_turn(a, "#bell 敲鐘")
        for _ in range(3):
            self.assertEqual(len(a.call("GET", "/play/v1/announcements")[3]["items"]), 1)
        self.assertEqual(failures, [1])           # (whoever reads waits for no disk that just failed)
        self.service.tick()
        self.service.tick()
        self.assertEqual(self.on_disk("announcements.json"), self.service.announcements)
        self.assertEqual(self.log.getvalue().count("the announcements could not be written"), 1)
        self.service.files.write = lambda rel, value: self.fail(f"{rel} is written again though it is there")
        self.service.tick()


if __name__ == "__main__":
    unittest.main()
