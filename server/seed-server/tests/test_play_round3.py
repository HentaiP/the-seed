#!/usr/bin/env python3
"""The play API (RFC-0004) after its third review: the world's lock always comes before the service's (a turn that
failed after its commit never waits for the world while holding the service lock); a save that ends unknown never
leaves the world waiting to be opened again; another zone's turn begins its time when it reaches the world; a stop
waits for a save; a move interrupted after the world wrote it keeps its intent; the rollback copy of a player layer
forgets an old zone's narration by the time of its own turns; memory recall's model calls are bounded like the
turn's; and the review's minor points.

    python server/seed-server/tests/test_play_round3.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

import test_play  # noqa: E402,F401 - its SignInTests by the module, so they are not collected again here
from test_play import PlayCase  # noqa: E402

from theseed_server.play import PlayError  # noqa: E402


def wait_for(condition, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.02)
    return False


# --------------------------------------------------------------------------- the order of the locks


class LockOrderTests(PlayCase):
    def test_a_turn_failing_after_its_commit_and_another_zones_commit_never_wait_for_each_other(self):
        """Two threads, the real locks. A's turn (zone-a) commits, then raises: its recovery asks the world whether it
        holds A's mark. Meanwhile B's turn (zone-b) is at its commit, holding the world lock, and its commit check
        takes the service lock. The recovery must not hold the service lock while it waits for the world: both turns
        end committed, and the service answers other requests."""
        self.start(max_running_turns=2)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        service = self.service
        world = service.world
        b_at_check, a_asks = threading.Event(), threading.Event()
        real_act, real_check, real_mark = world.act, service._commit_check, world.committed_mark

        def act(pid, *args, **kw):
            result = real_act(pid, *args, **kw)
            if pid == a.player_id:
                b_at_check.wait(10)               # B now holds the world lock, at its commit check
                raise RuntimeError("after the commit")
            return result

        def check(turn, *args):
            if turn.player == b.player_id:
                b_at_check.set()
                a_asks.wait(2)                    # A's recovery is asking the world now (or would hold the lock)
            return real_check(turn, *args)

        def mark(pid):
            if pid == a.player_id:
                a_asks.set()
            return real_mark(pid)
        world.act, service._commit_check, world.committed_mark = act, check, mark
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: service.turn_index[a_turn].committing))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: service.turn_index[a_turn].status == "committed"
                                 and service.turn_index[b_turn].status == "committed", timeout=15))
        self.assertTrue(a_asks.is_set())
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)                   # the service lock is free
        self.assertIn("a turn the world committed failed afterwards", self.log.getvalue())

    def test_the_world_is_never_asked_while_the_service_lock_is_held(self):
        """The rule itself, over the paths that ask the world whether it holds a turn: a recovery after a failure, a
        turn and the announcements, and a reopen. Each call into the world's `committed_mark` and `committed_layer`
        checks that this thread does not hold the service lock."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        held = []

        def watch(world):
            for name in ("committed_mark", "committed_layer"):
                real = getattr(world, name)

                def checked(*args, _real=real, **kw):
                    if self.service.lock._is_owned():
                        held.append(name)
                    return _real(*args, **kw)
                setattr(world, name, checked)

        watch(self.service.world)
        real_act = self.service.world.act

        def failing(*args, **kw):
            real_act(*args, **kw)
            raise RuntimeError("after the commit")
        self.service.world.act = failing
        self.play_turn(a, "#lit 點燈")                       # _after_failure
        self.service.world.act = real_act
        from theseed.session.shared import WorldNeedsReopen
        self.service._world_failed(WorldNeedsReopen("a test"))      # _reopen
        self.assertTrue(wait_for(lambda: self.service.world_down is None))
        self.assertEqual(held, [])


# --------------------------------------------------------------------------- a save past its time that ends unknown


def slow_save(case, *, fail_after: bool = False, unreadable: bool = False):
    """The world's next world.json write waits for `go` (then writes; with `fail_after` it raises once written);
    with `unreadable`, world.json cannot be read back by this save. (inside, go)."""
    save = case.service.world.save
    real = save.write_world
    inside, go = threading.Event(), threading.Event()
    case.addCleanup(go.set)

    def slow(data):
        save.write_world = real                   # one save is slow; the next ones are not
        inside.set()
        go.wait(30)
        real(data)
        if fail_after:
            raise OSError(5, "I/O error")

    def no_read():
        raise OSError(5, "I/O error")
    save.write_world = slow
    if unreadable:
        save.read_world = no_read
    return inside, go


class SaveUnknownTests(PlayCase):
    def test_a_save_past_its_time_that_ends_unknown_lets_the_world_be_opened_again(self):
        """A's save runs past the turn's time (A is `saving`, out of the pool), then its write fails and world.json
        cannot be read back (CommitUnknown). The save is over: A leaves `saving`, so the reopen, which waits for every
        save, goes on; the world's file decides (it was written: committed), and every zone plays on."""
        self.start(turn_timeout_seconds=1.5, max_running_turns=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        inside, go = slow_save(self, fail_after=True, unreadable=True)
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        turn = self.service.turn_index[a_turn]
        self.assertTrue(wait_for(lambda: turn in self.service.saving))
        go.set()
        self.assertTrue(wait_for(lambda: "the shared world was opened again" in self.log.getvalue(), timeout=15),
                        "the reopen never ran")
        self.assertIsNone(self.service.world_down)
        self.assertEqual(self.service.saving, set())
        got = self.wait_turn(a, a_turn)
        self.assertEqual(got["status"], "committed")
        self.assertNotIn("commit_unknown", got)
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})
        self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_timer_that_fires_as_the_save_ends_unknown_never_holds_the_reopen(self):
        """A's save ends unknown just as its time runs out: the turn's timer fired before it was cancelled and gets the
        service lock only once the turn's thread is done. It must not count the turn as a save under way again: nobody
        would take it out, and the reopen, which waits for every save, would never run (every player 503 until a
        restart)."""
        self.start()
        a = self.player("1001", "阿石")
        service = self.service
        inside, go = slow_save(self, fail_after=True, unreadable=True)
        may_reopen, reopen = threading.Event(), service._reopen
        self.addCleanup(may_reopen.set)
        service._reopen = lambda: (may_reopen.wait(10), reopen())
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        turn = service.turn_index[turn_id]
        self.addCleanup(service.saving.clear)                    # (a stop would wait for it, were it left there)
        self.assertTrue(inside.wait(10))
        go.set()
        self.assertTrue(wait_for(lambda: service._reopen_thread is not None and turn not in service.running))
        time.sleep(0.2)                                          # the turn's thread is done
        service._turn_timeout(turn, turn.armed)
        self.assertEqual(service.saving, set())
        may_reopen.set()
        self.assertTrue(wait_for(lambda: service.world_down is None), "the reopen never ran")
        self.assertEqual(self.wait_turn(a, turn_id)["status"], "committed")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_save_past_its_time_that_ends_unknown_and_unwritten_is_voided_by_the_reopen(self):
        """The same, the write failing before world.json was replaced: the reopen voids the turn (`internal`) and
        the world plays on."""
        self.start(turn_timeout_seconds=1.5, max_running_turns=1)
        a = self.player("1001", "阿石")
        save = self.service.world.save
        real = save.write_world
        inside, go = threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def slow_then_fail(data):
            save.write_world = real
            inside.set()
            go.wait(30)
            raise OSError(28, "No space left on device")
        save.write_world = slow_then_fail
        save.read_world = lambda: (_ for _ in ()).throw(OSError(5, "I/O error"))
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        self.assertTrue(wait_for(lambda: self.service.turn_index[a_turn] in self.service.saving))
        go.set()
        got = self.wait_turn(a, a_turn)
        self.assertEqual((got["status"], got["error"]["code"]), ("voided", "internal"))
        self.assertTrue(wait_for(lambda: self.service.world_down is None))
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")


# --------------------------------------------------------------------------- a save that holds the world


class SaveHoldsTheWorldTests(PlayCase):
    def test_another_zones_turn_begins_its_time_when_it_reaches_the_world(self):
        """A's save runs past its time and holds the world lock; B (another zone) is let into the pool at once but
        cannot enter the world until the save returns. B's time is not spent meanwhile: the save is held well past
        B's own turn_timeout_seconds, and B still plays (its model asked) and commits once the world is free."""
        self.start(turn_timeout_seconds=1.5, max_running_turns=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        inside, go = slow_save(self)
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        self.wait_turn(b, b_turn, statuses=("running",))
        time.sleep(3.0)                                         # twice B's time, the world held all along
        self.assertEqual(b.call("GET", f"/play/v1/turns/{b_turn}")[3]["turn"]["status"], "running")
        self.assertEqual(self.model.count("#look"), 0)          # B never reached its model yet
        go.set()
        self.assertEqual(self.wait_turn(a, a_turn)["status"], "committed")
        self.assertEqual(self.wait_turn(b, b_turn)["status"], "committed")
        self.assertGreater(self.model.count("#look"), 0)
        self.assertIn("a turn waits for the world while another turn's save runs past its time", self.log.getvalue())

    def test_a_stop_waits_for_a_save_before_it_lets_the_data_directory_go(self):
        """A stop while a turn's save is under way (past its time) waits for it: past the 5 seconds a running turn is
        waited for, the world is still open and the data directory still held (no other server can take it); once
        the save returns, the stop ends and lets the directory go, and the next start finds the turn committed."""
        from types import SimpleNamespace
        from theseed_server.play_admin import server_running
        self.start(turn_timeout_seconds=1.5)
        a = self.player("1001", "阿石")
        inside, go = slow_save(self)
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(inside.wait(10))
        self.assertTrue(wait_for(lambda: self.service.turn_index[a_turn] in self.service.saving))
        stopping = threading.Thread(target=self.stopper, daemon=True)
        stopping.start()
        play_dir = SimpleNamespace(path=self.base / "data" / "play")
        time.sleep(6.0)
        self.assertTrue(stopping.is_alive())
        self.assertTrue(server_running(play_dir))               # the lock is still held
        self.assertIn("the stop waits for a turn's save", self.log.getvalue())
        go.set()
        stopping.join(15)
        self.assertFalse(stopping.is_alive())
        self.assertFalse(server_running(play_dir))
        self.start()
        turn = a.call("GET", f"/play/v1/turns/{a_turn}")[3]["turn"]
        self.assertEqual(turn["status"], "committed")
        self.assertEqual(self.service.world.committed_layer().world_flags["zone-a"], {"harbor_bell_rung"})


# --------------------------------------------------------------------------- a move interrupted after the world wrote it


class MoveInterruptTests(PlayCase):
    def test_an_interrupt_after_the_player_file_was_written_is_a_move(self):
        """The world's player file is replaced (the player is in zone-b on disk), then an interrupt stops `enter` before it
        returns: the interrupt is raised, and the player is in zone-b, visited, its opening shown, now and after a
        start."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")                    # zone-a's opening is over
        save = self.service.world.save
        real = save.write_player

        def written_then_interrupted(data):
            save.write_player = real
            real(data)
            raise KeyboardInterrupt
        save.write_player = written_then_interrupted
        with self.assertRaises(KeyboardInterrupt):
            self.service.move_player(a.player_id, "zone-b")
        for again in (False, True):
            if again:
                self.restart()
            me = a.call("GET", "/play/v1/me")[3]["me"]
            self.assertEqual((me["location"]["zone"], me["opening"]["zone_name"]), ("zone-b", "望潮集"))
            self.assertEqual(me["travel"]["destinations"], [{"zone_id": "zone-a", "name": "石燈港", "visited": True}])

    def test_a_failed_write_moves_nothing_and_the_next_move_goes_through(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        save = self.service.world.save
        real = save.write_player

        def fails(data):
            save.write_player = real
            raise OSError(28, "No space left on device")
        save.write_player = fails
        with self.assertRaises(PlayError) as caught:
            self.service.move_player(a.player_id, "zone-b")
        self.assertEqual((caught.exception.status, caught.exception.code), (503, "server_busy"))
        state = self.service.world.players[a.player_id]
        self.assertEqual((state.zone_id, state.visited, state.opening, state.state_version), ("zone-a", ["zone-a"], None, 1))
        self.service.move_player(a.player_id, "zone-b")
        state = self.service.world.players[a.player_id]
        self.assertEqual((state.zone_id, state.visited, state.opening, state.state_version),
                         ("zone-b", ["zone-a", "zone-b"], "zone-b", 2))

    def test_a_move_the_world_refuses_changes_nothing(self):
        """A refusal before anything is written (the player busy)."""
        self.start()
        a = self.player("1001", "阿石")
        before = self.service.world.players[a.player_id].to_json()
        lock = self.service.world._hold_player(a.player_id)
        try:
            with self.assertRaises(PlayError) as caught:
                self.service.move_player(a.player_id, "zone-b")
        finally:
            lock.release()
        self.assertEqual(caught.exception.code, "turn_in_progress")
        self.assertEqual(self.service.world.players[a.player_id].to_json(), before)


# --------------------------------------------------------------------------- the rollback copy's old narration


class RollbackCopyRetentionTests(PlayCase):
    def test_the_rollback_copy_forgets_an_old_zones_narration_by_the_time_of_its_own_turns(self):
        """Day 0 in zone-a, day 20 in zone-b, day 31 back in zone-a (a 30-day period). The state's zone-a reply is
        day 31's; its rollback copy (the layer before that turn) holds day 0's, past the period. The sweep keeps the
        state's and the copy's zone-b reply and the state's new zone-a reply, and takes day 0's from the copy and the
        file."""
        from test_play import DAY
        self.start(action_retention_days=30)
        a = self.player("1001", "阿石")
        old = self.play_turn(a, "#lit 點燈")["narration"]
        self.clock[0] += 20 * DAY
        a = self.login("1001")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        middle = self.play_turn(a, "#look 看看")["narration"]
        self.clock[0] += 11 * DAY
        a = self.login("1001")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        new = self.play_turn(a, "#bell 敲鐘")["narration"]
        state = self.service.world.players[a.player_id]
        self.assertEqual(state.previous["last_replies"]["zone-a"].splitlines()[0][:30], old.splitlines()[0][:30])
        self.service.sweep_retention()
        state = self.service.world.players[a.player_id]
        self.assertEqual(set(state.last_replies), {"zone-a", "zone-b"})
        self.assertEqual(set(state.previous["last_replies"]), {"zone-b"})
        raw = (self.base / "data" / "play" / "world" / "players" / f"{a.player_id}.json").read_text("utf-8")
        self.assertNotIn(old.splitlines()[0][:30], raw)
        self.assertIn(middle.splitlines()[0][:30], raw)
        self.assertIn(new.splitlines()[0][:30], raw)


# --------------------------------------------------------------------------- memory recall's model calls


class HeldEmbedding:
    """An embedding upstream whose calls wait for `release`, counting the calls that started."""

    def __init__(self):
        self.release, self.started = threading.Event(), threading.Event()
        self.calls = 0

    def capabilities(self):
        from theseed.llm import EmbeddingCapability
        return EmbeddingCapability(configured=True, dimensions=3, model_id="held")

    def embed(self, texts):
        self.calls += 1
        self.started.set()
        self.release.wait(30)
        return [[1.0, 0.0, 0.0] for _ in texts]


class HeldDecision:
    def __init__(self):
        self.release, self.started = threading.Event(), threading.Event()
        self.calls = 0

    def evaluate(self, state, questions):          # no capabilities(): a scripted stand-in, served as configured
        self.calls += 1
        self.started.set()
        self.release.wait(30)
        return {"status": "selected", "answers": {k: {"yes": True} for k in questions}}


class RecallCallTests(unittest.TestCase):
    def bounded(self, inner, calls, cancelled, seconds=5.0):
        from theseed.llm import ModelSet
        from theseed_server.play import _with_deadline
        models = _with_deadline(ModelSet(text=test_play.StoryModel(), embedding=inner if hasattr(inner, "embed")
                                         else None, decision=inner if hasattr(inner, "evaluate") else None),
                                time.monotonic() + seconds, cancelled, {}, calls, "p_me")
        return models.embedding if hasattr(inner, "embed") else models.decision

    def ask(self, model):
        return model.embed(["潮水"]) if hasattr(model, "embed") else model.evaluate({}, {"m1": {}})

    def test_a_recall_call_takes_a_slot_of_the_ceiling_and_never_starts_past_it(self):
        """Every slot taken (a call given up on elsewhere): an embedding or decision call of a turn waits for one
        until the turn's time is out, then fails (TimeoutError: recall keeps its first lane) without ever reaching its
        upstream."""
        from theseed_server.play import ModelCalls
        for inner in (HeldEmbedding(), HeldDecision()):
            with self.subTest(model=type(inner).__name__):
                calls = ModelCalls(1)
                taken = calls.take("p_other", threading.Event(), time.monotonic() + 1)
                model = self.bounded(inner, calls, threading.Event(), seconds=0.3)
                with self.assertRaises(TimeoutError):
                    self.ask(model)
                self.assertEqual(inner.calls, 0)
                calls.leave(taken)

    def test_a_recall_call_given_up_holds_its_slot_and_its_player_until_it_returns(self):
        """A turn cancelled while its embedding or decision call runs: the call is given up (TimeoutError at once),
        keeps its slot and makes its player `abandoned_by` until the upstream answers."""
        from theseed_server.play import ModelCalls
        for inner in (HeldEmbedding(), HeldDecision()):
            with self.subTest(model=type(inner).__name__):
                calls, cancelled = ModelCalls(2), threading.Event()
                model = self.bounded(inner, calls, cancelled)
                threading.Thread(target=lambda: (inner.started.wait(10), cancelled.set()), daemon=True).start()
                with self.assertRaises(TimeoutError):
                    self.ask(model)
                self.assertEqual((calls.live, calls.abandoned_by("p_me")), (1, True))
                inner.release.set()
                self.assertTrue(wait_for(lambda: calls.live == 0 and not calls.abandoned_by("p_me")))

    def test_a_recall_model_says_of_itself_what_it_says_and_binds_to_a_session_bounded(self):
        from theseed_server.play import DeadlineDecision, DeadlineEmbedding, ModelCalls
        calls = ModelCalls(1)
        embedding = self.bounded(HeldEmbedding(), calls, threading.Event())
        self.assertIsInstance(embedding, DeadlineEmbedding)
        self.assertEqual(embedding.capabilities().model_id, "held")
        bound = embedding.for_session("s-1")
        self.assertIsInstance(bound, DeadlineEmbedding)
        self.assertIs(bound.calls, calls)
        decision = self.bounded(HeldDecision(), calls, threading.Event())
        self.assertIsInstance(decision, DeadlineDecision)
        self.assertIsNone(getattr(decision, "capabilities", None))     # judged as the stand-in is: configured


class RecallServiceTests(PlayCase):
    def test_a_turn_cancelled_while_recall_asks_its_embedding_leaves_that_call_counted(self):
        """With an embedding model configured, a turn whose NPC has a memory asks it during recall. Cancelled while
        that call runs, the turn is voided at once, the call keeps its slot of the ceiling, and the player's next turn
        is 503 server_busy until it returns."""
        from theseed.llm import ModelSet
        story = test_play.StoryModel()
        embedding = HeldEmbedding()
        self.addCleanup(embedding.release.set)
        self.model = ModelSet(text=story, embedding=embedding)
        self.start(max_running_turns=1, model_call_factor=2)
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#secret 說說")["status"], "committed")      # 老船家 remembers
        embedding.started.clear()
        turn_id = self.act(a, "#secret 再說說")[3]["turn"]["id"]
        self.assertTrue(embedding.started.wait(10), "recall never asked the embedding")
        self.assertEqual(self.service.calls.live, 1)
        self.assertEqual(a.call("DELETE", f"/play/v1/turns/{turn_id}")[0], 202)
        turn = self.wait_turn(a, turn_id)
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "cancelled"))
        self.assertTrue(self.service.calls.abandoned_by(a.player_id))
        busy = self.assert_error(self.act(a, "#look 看看"), 503, "server_busy")
        self.assertIn("上一個回合", busy["message"])
        embedding.release.set()
        self.assertTrue(wait_for(lambda: self.service.calls.live == 0))
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")


# --------------------------------------------------------------------------- the review's minor points


class MinorRound3Tests(PlayCase):

    def test_me_quests_are_the_player_layers_which_keeps_none(self):
        """`/me.quests` and a committed turn's `state.quests` are the player's own (the player layer keeps no quest
        state: []), never the zone's quests, which the opening lists."""
        self.start()
        a = self.player("1001", "阿石")
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual(me["quests"], [])
        self.assertEqual(me["opening"]["quests"], ["燈塔下的銅盤"])
        self.assertEqual(self.play_turn(a, "#look 看看")["state"]["quests"], [])

    def test_an_untitled_quest_never_takes_another_same_named_zones_title(self):
        """Two zones named alike hold one flag; one's quest has no title: an event of that name says the zone
        changed, never the other zone's quest title."""
        from dataclasses import replace
        from test_play_round2 import four_zone_pack
        pack = four_zone_pack(self.base)
        quest = pack / "zones" / "zone-c" / "quests" / "quest-tide.md"
        for path in (pack / "zones" / "zone-c" / "README.md", pack / "zones" / "zone-c" / "environment.yaml", quest):
            path.write_text(path.read_text("utf-8").replace("崩落的石橋", "望潮集"), "utf-8")
        text = quest.read_text("utf-8")
        self.assertIn('title: "潮時石的刻痕"\n', text)
        quest.write_text(text.replace('title: "潮時石的刻痕"\n', ""), "utf-8")
        self.settings = lambda **play: replace(PlayCase.settings(self, **play), root=pack)
        self.start()
        self.assertIsNone(self.service._flag_titles[("zone-c", "tide_bell_tolled")])
        event = {"kind": "flag", "audience": "world", "text": "一位玩家在 望潮集 使世界旗標 tide_bell_tolled 成立"}
        self.assertEqual(self.service._public_text(event), "望潮集發生了變化")

    def test_the_access_log_never_takes_the_last_requests_client_on_a_shared_connection(self):
        """One connection (a proxy's, shared by clients): a /play request whose X-Forwarded-For names a client, then a
        request refused before its route reads the address (its framing: two Content-Length headers). The refusal's
        log line names the peer, never the client before it."""
        import socket
        self.start()
        sock = socket.create_connection(("127.0.0.1", self.port), timeout=10)
        self.addCleanup(sock.close)
        sock.sendall(b"GET /play/v1/auth/login HTTP/1.1\r\nHost: x\r\nX-Forwarded-For: 203.0.113.9\r\n\r\n")
        first = b""
        while b"\r\n\r\n" not in first:
            first += sock.recv(65536)
        head, _, body = first.partition(b"\r\n\r\n")
        length = int(next(line.split(b":")[1] for line in head.split(b"\r\n")
                          if line.lower().startswith(b"content-length:")))
        while len(body) < length:
            body += sock.recv(65536)
        self.assertIn(b" 302 ", head.split(b"\r\n")[0])                  # kept open (an error would close it)
        sock.sendall(b"POST /play/v1/turns HTTP/1.1\r\nHost: x\r\nContent-Length: 2\r\nContent-Length: 2\r\n\r\n{}")
        second = b""
        while True:
            got = sock.recv(65536)
            if not got:
                break
            second += got
        self.assertIn(b" 400 ", second.split(b"\r\n")[0])
        lines = [line for line in self.log.getvalue().splitlines() if " POST " in line or " GET /play " in line]
        self.assertIn("203.0.113.9 GET /play 302", lines[-2])
        self.assertIn("127.0.0.1 POST /play 400", lines[-1])

    def test_a_players_or_sessions_record_of_the_wrong_shape_is_one_line_never_a_traceback(self):
        """players.json with a record lacking discord_id stops the start with one line (StoreError); a session that is
        not the play API's is dropped (its player signs in again) and the server starts."""
        import json
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        play = self.base / "data" / "play"
        sessions = json.loads((play / "sessions.json").read_text("utf-8"))
        key = next(iter(sessions["sessions"]))
        sessions["sessions"]["x" * 64] = {"player_id": a.player_id}                 # no times
        (play / "sessions.json").write_text(json.dumps(sessions), "utf-8")
        self.start()
        self.assertEqual(set(self.service.sessions), {key})
        self.assertIn("1 session(s) were not the play API's and were dropped", self.log.getvalue())
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.stopper()
        players = json.loads((play / "players.json").read_text("utf-8"))
        del players["players"][a.player_id]["discord_id"]
        (play / "players.json").write_text(json.dumps(players), "utf-8")
        with self.assertRaises(StoreError):
            self.start()

    def test_a_queue_timer_that_cannot_start_refuses_the_turn_and_keeps_nothing(self):
        """No thread for a turn's queue timer: 503 server_busy, nothing of the turn kept (no record, no queue, its
        quota given back), and the player plays once threads are back."""
        import unittest.mock
        from test_play import RateLimits
        self.start(rate_limits=RateLimits(enabled=True))
        a = self.player("1001", "阿石")
        real_start = threading.Thread.start

        def start(thread):
            if "queue timer" in repr(getattr(thread, "args", ())):
                raise RuntimeError("can't start new thread")
            return real_start(thread)
        remaining = self.service._limit_headers(a.player_id, "turns", self.now())
        with unittest.mock.patch.object(threading.Timer, "start", start):
            self.assert_error(self.act(a, "#look 看看"), 503, "server_busy")
        self.assertEqual(self.service.turns.get(a.player_id, []), [])
        self.assertEqual(self.service.queues["zone-a"], [])
        self.assertEqual(self.service._limit_headers(a.player_id, "turns", self.now()), remaining)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")


if __name__ == "__main__":
    unittest.main()
