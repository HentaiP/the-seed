#!/usr/bin/env python3
"""What the GM console does, seen from where a player stands: every action is asked of the console and judged at `/play`
of a real seed-server (a fake model, a fake Discord). Each is done once, what is not known is said to be not known, and
what must be recorded is recorded first.

    python server/gm-console/tests/test_console_actions.py
"""

from __future__ import annotations

import errno
import io
import json
import os
import shutil
import sys
import threading
import time
import unittest
import unittest.mock
import uuid
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_case import GM, PACK, STONE_DISCORD, ConsoleCase, new_op  # noqa: E402

from theseed.fs import SaveRoot  # noqa: E402
from theseed_gm.actions import ActionError  # noqa: E402
from theseed_server import play_admin  # noqa: E402

REASON = "玩家來信要求"


class ActionTests(ConsoleCase):
    def setUp(self):
        super().setUp()
        self.start()
        self.stone = self.player(STONE_DISCORD, "阿石")
        self.console()
        self.base_path = f"/api/players/{self.stone.player_id}"

    def me(self, client=None):
        return (client or self.stone).call("GET", "/play/v1/me")

    def notices(self) -> list[str]:
        items = self.stone.call("GET", "/play/v1/announcements")[3]["items"]
        return [i["text"] for i in items if i["kind"] == "notice"]

    # -- each action, from the player's side

    def test_pause_and_resume(self):
        self.do("/api/world/pause")
        self.assert_error(self.act(self.stone, "#look 看看"), 503, "world_paused")
        self.assertIs(self.get("/api/status")["paused"], True)
        self.assertIs(self.get("/api/world")["paused"], True)
        self.do("/api/world/resume")
        self.assertEqual(self.play_turn(self.stone, "#look 看看")["status"], "committed")
        self.assertIs(self.get("/api/overview")["paused"], False)

    def test_a_notice(self):
        self.do("/api/world/notice", text="  今晚十點維護 <b>約十分鐘</b>  ")
        self.assertEqual(self.notices(), ["今晚十點維護 <b>約十分鐘</b>"])
        self.assertEqual(self.get("/api/world")["announcements"][0]["text"], "今晚十點維護 <b>約十分鐘</b>")
        for text in ("", "  ", "兩\n行", "字" * 1001, "藏\u202e字", None, 5):
            answer = self.ask("POST", "/api/world/notice", {"op": self.op(), "text": text})
            self.assertEqual(answer, (422, {"error": "bad_notice"}), text)
        self.assertEqual(len(self.notices()), 1)

    def test_a_move(self):
        self.assertEqual(self.me()[3]["me"]["location"]["zone"], "zone-a")
        self.do(f"{self.base_path}/move", zone="zone-b")
        self.assertEqual(self.me()[3]["me"]["location"]["zone"], "zone-b")
        self.assertEqual(self.get(self.base_path)["player"]["zone"], "zone-b")
        answer = self.ask("POST", f"{self.base_path}/move", {"op": self.op(), "zone": "zone-none"})
        self.assertEqual(answer, (422, {"error": "no_such_zone"}))

    def test_every_session_ends(self):
        self.do(f"{self.base_path}/revoke-sessions")
        self.assert_error(self.me(), 401, "unauthenticated")
        self.assertEqual(self.get(self.base_path)["player"]["sessions"], 0)

    def test_a_reset(self):
        self.play_turn(self.stone, "#look 看看")
        op = self.op()
        body = {"op": op, "confirm": "阿石", "reason": REASON, "character": self.mark(self.base_path)}
        self.do(f"{self.base_path}/reset", **body)
        self.assert_error(self.me(), 404, "no_character")
        player = self.get(self.base_path)["player"]
        self.assertEqual((player["name"], player["zone"], player["records"]), (None, None, 0))
        self.assertEqual(self.stone.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        # the same request again, the name being there again: told what became of the first, and done no second time
        self.assertEqual(self.ask("POST", f"{self.base_path}/reset", body)[1]["state"], "done")
        time.sleep(0.3)
        self.assertEqual(self.me()[0], 200)

    def test_a_deletion_reports_unattributed_copies_without_returning_their_contents(self):
        folder = self.base / "data/play/quarantine"
        folder.mkdir(exist_ok=True)
        (folder / "other.json.1800000000.12345678.support.bad").write_text('{"messages":[{"id":"m_other","text":"private"}]}')
        status, answer = self.ask("POST", f"{self.base_path}/delete-actions", {"op": self.op(), "confirm": "阿石", "reason": REASON})
        self.assertEqual((status, answer["state"], answer.get("code")), (200, "done", "unattributed"))
        self.assertNotIn("private", repr(answer))

    def test_a_deletion(self):
        self.play_turn(self.stone, "#secret 鑰匙藏在石板下")
        self.assertEqual(self.get(self.base_path)["player"]["records"], 1)
        self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON)
        self.assertEqual(self.stone.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assertEqual(self.me()[3]["me"]["character"]["name"], "阿石")
        self.assertEqual(self.get(self.base_path)["player"]["records"], 0)
        self.assertNotIn("石板下", "".join(p.read_text("utf-8", "replace") for p in (self.base / "data").rglob("*")
                                        if p.is_file() and not p.name.endswith(".lock")))      # (Windows lets nobody read one that is held)

    # -- once, and only as meant

    def test_a_reset_or_a_deletion_sent_again_with_another_character_is_a_conflict(self):
        """The id the page made is the request: sent again with the same content it is answered with what became of the
        first (not judged anew: after a reset the character is gone); with another character than the one it was asked
        for (a page showing a character made since) it is `op_conflict`, as for any other action."""
        for what in ("reset", "delete-actions"):
            with self.subTest(action=what):
                if self.get(self.base_path)["player"]["character"] is None:
                    self.assertEqual(self.stone.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
                self.play_turn(self.stone, "#secret 鑰匙藏在石板下")
                body = {"op": self.op(), "confirm": "阿石", "reason": REASON,
                        "character": self.mark(self.base_path)}
                self.do(f"{self.base_path}/{what}", **body)
                if what == "reset":
                    self.assertEqual(self.stone.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
                else:
                    self.service.reset_character(self.stone.player_id)          # (a character made since: another mark)
                    self.assertEqual(self.stone.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
                other = self.mark(self.base_path)
                self.assertNotEqual(other, body["character"])
                self.assertEqual(self.ask("POST", f"{self.base_path}/{what}", {**body, "character": other}),
                                 (409, {"error": "op_conflict"}))
                self.assertEqual(self.ask("POST", f"{self.base_path}/{what}", {**body, "character": "p_" + "0" * 20}),
                                 (409, {"error": "op_conflict"}))
                self.assertEqual(self.ask("POST", f"{self.base_path}/{what}", body)[1]["state"], "done")

    def test_the_name_must_be_typed_and_a_reason_given(self):
        for what in ("reset", "delete-actions"):
            for confirm in ("阿", "阿石 ", "", None, self.stone.player_id):
                answer = self.ask("POST", f"{self.base_path}/{what}",
                                  {"op": self.op(), "confirm": confirm, "reason": REASON})
                self.assertEqual(answer, (422, {"error": "confirm_mismatch"}), confirm)
            for reason, code in ((None, "reason_needed"), ("", "reason_needed"), ("x", "reason_needed"),
                                 ("a\nb", "reason_needed"), ("字" * 201, "reason_needed"),
                                 ("阿石自己要求的", "reason_names_player")):
                answer = self.ask("POST", f"{self.base_path}/{what}",
                                  {"op": self.op(), "confirm": "阿石", "reason": reason})
                self.assertEqual(answer, (422, {"error": code}), reason)
        self.assertEqual(self.me()[0], 200)
        self.assertEqual(self.audit_lines(), [])

    def test_two_clicks_at_once_and_a_repeat_after_a_restart_are_one_action(self):
        body = {"op": self.op(), "text": "只發一次"}
        answers = []
        threads = [threading.Thread(target=lambda: answers.append(self.ask("POST", "/api/world/notice", body)))
                   for _ in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(30)
        self.assertEqual([a[0] for a in answers], [200] * 8, answers)
        self.close_console()
        self.console()
        self.assertEqual(self.ask("POST", "/api/world/notice", body)[1]["state"], "done")
        time.sleep(0.3)
        self.assertEqual(self.notices(), ["只發一次"])
        self.assertEqual(sum(line["event"] == "request" for line in self.audit_lines()), 1)

    def test_one_id_is_one_content(self):
        op = self.op()
        self.do("/api/world/notice", op=op, text="第一則")
        self.assertEqual(self.ask("POST", "/api/world/notice", {"op": op, "text": "第二則"}), (409, {"error": "op_conflict"}))
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": op}), (409, {"error": "op_conflict"}))
        for bad in (None, "", "x", 5, op.upper(), str(uuid.uuid4())):
            self.assertEqual(self.ask("POST", "/api/world/pause", {"op": bad}), (400, {"error": "bad_request"}), bad)
        self.assertEqual(self.notices(), ["第一則"])

    # -- what is not known, and what was refused

    def test_a_cli_command_and_its_answer_need_only_two_months(self):
        from theseed_gm.actions import MONTHS_REMEMBERED
        self._stop_ticking()
        for _ in range(6):
            self.clock[0] += 32 * 86400
            self.gm.audit.write(event="view", login=GM)
        self.assertEqual(play_admin.main(["--data", str(self.base / "data"), "--wait", "0", "pause"],
                                         io.StringIO(), io.StringIO()), 0)
        root = self.gm.audit.root
        for stage in ("inbox", "done"):
            with self.subTest(stage):
                self.assertTrue(list((self.base / "data" / "play" / "admin" / stage).glob("*.json")))
                with unittest.mock.patch.object(root, "opened_alone", wraps=root.opened_alone) as opened:
                    self.assertEqual(len(list(self.gm.actions._history())), MONTHS_REMEMBERED)
                    self.assertEqual(opened.call_count, MONTHS_REMEMBERED)
            self.service.inbox.run(self.service)

    def test_a_cancelled_command_stays_cancelled_after_restart(self):
        self._stop_ticking()
        ident = self.op()
        self.gm.actions.ask(ident, GM, "pause", None, None, wait=0)
        self.gm.actions.cancel(ident, GM)
        self.close_console()
        self.console()
        self.assertEqual(self.gm.actions.ask(ident, GM, "pause", None, None)["state"], "cancelled")
        self.assertEqual(self.gm.actions.pending(), [])
        self.assertEqual([e["event"] for e in self.audit_lines()], ["request", "cancel", "outcome"])

    def test_old_completed_commands_do_not_accumulate_or_return_to_the_queue(self):
        self._stop_ticking()
        actions = self.gm.actions
        pending = self.op()
        actions.ask(pending, GM, "pause", None, None, wait=0)
        old = self.op()
        for month in range(12):
            ident = self.op() if month else old
            actions.ask(ident, GM, "resume", None, None, wait=0)
            actions.cancel(ident, GM)
            self.clock[0] += 32 * 86400
        self.assertLessEqual(len(actions.ops), 4)
        self.assertEqual(actions.cancel(pending, GM)["state"], "cancelled")
        with self.assertRaises(ActionError) as caught:
            actions.ask(old, GM, "resume", None, None, wait=0)
        self.assertEqual(caught.exception.code, "op_expired")

    def test_old_nonfinite_audit_values_do_not_hide_the_record(self):
        path = self.base / "gm" / "audit-2020-01.jsonl"
        path.write_bytes(b'{"event":"view","values":[NaN,Infinity,-Infinity,1e999,1.25]}\n')
        self.assertEqual(self.gm.audit.newest(1), [{"event": "view", "values": [None, None, None, None, 1.25]}])

    def test_a_leftover_answer_does_not_reopen_an_old_command(self):
        ident = self.op()
        self.do("/api/world/pause", op=ident)
        name = self.gm.actions.ops[ident]["file"]
        for _ in range(2):
            self.clock[0] += 32 * 86400
            self.gm.audit.write(event="view", login=GM)
        self.close_console()
        (self.base / "data" / "play" / "admin" / "done" / name).write_bytes(b'{"ok":true}')
        self.console()
        op = self.gm.actions.ops[ident]
        self.assertEqual((op["state"], op["open"]), ("done", False))
        self.assertEqual(sum(e.get("op") == ident and e["event"] == "outcome" for e in self.audit_lines()), 1)

    def test_an_unknown_answer_is_not_a_timeout_to_be_collected_again(self):
        ident = self.op()
        with self.failing_write("state.json"):
            self.do("/api/world/pause", op=ident, until=("unknown",))
        name = self.gm.actions.ops[ident]["file"]
        self.close_console()
        (self.base / "data" / "play" / "admin" / "done" / name).write_bytes(b'{"ok":false,"error":"OSError"}')
        self.console()
        answer = self.gm.actions.get(ident, GM)
        self.assertEqual((answer["state"], answer["code"]), ("unknown", "other"))
        self.assertEqual([e["event"] for e in self.audit_lines()], ["request", "outcome"])

    def test_a_command_waiting_across_three_months_can_still_be_cancelled(self):
        self._stop_ticking()
        ident = self.op()
        self.gm.actions.ask(ident, GM, "pause", None, None, wait=0)
        for _ in range(2):
            self.clock[0] += 32 * 86400
            self.gm.audit.write(event="view", login=GM)
        self.close_console()
        self.console()
        self.assertEqual([op["id"] for op in self.gm.actions.pending()], [ident])
        self.assertEqual(self.gm.actions.cancel(ident, GM)["state"], "cancelled")

    def test_with_the_server_stopped_the_outcome_is_unknown_and_an_answer_that_comes_later_is_taken(self):
        self.close_console()
        self.stop_server()
        self.console(answer_seconds={"pause": 0.3})
        self.health.word = "down"
        op = self.op()
        answer = self.do("/api/world/pause", op=op, until=("unknown",))
        self.assertEqual(answer["stage"], "queued")
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": self.op()}), (409, {"error": "op_in_progress"}))
        for page in ("overview", "world"):
            shown = self.get(f"/api/{page}")
            self.assertEqual((shown["health"], shown["paused"]), ("down", False), page)
        self.start()
        deadline = time.monotonic() + 15
        while self.get(f"/api/actions/{op}")["state"] != "done":
            self.assertLess(time.monotonic(), deadline)
            time.sleep(0.05)
        self.assert_error(self.act(self.stone, "#look 看看"), 503, "world_paused")
        self.assertEqual([line.get("result") for line in self.audit_lines()], [None, "unknown", "done"])

    def test_an_answer_that_came_while_the_console_was_stopped_is_taken(self):
        self._stop_ticking()
        op = self.op()
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": op})[1]["state"], "waiting")
        self.close_console()
        self.tick_on(self.service)
        self.console()
        self.do("/api/world/pause", op=op)
        self.assertEqual([line["event"] for line in self.audit_lines()], ["request", "outcome"])

    def test_a_console_stopped_between_the_record_and_the_command_never_sends_it_by_itself(self):
        op = self.op()
        with unittest.mock.patch.object(self.gm.actions, "_leave", side_effect=KeyboardInterrupt):
            with self.assertRaises(KeyboardInterrupt):
                self.gm.actions.ask(op, GM, "pause", None, None)
        self.close_console()
        self.console()
        answer = self.ask("POST", "/api/world/pause", {"op": op})[1]
        self.assertEqual((answer["state"], answer["stage"]), ("unknown", None))
        time.sleep(0.3)
        self.assertIs(self.get("/api/status")["paused"], False)

    def test_what_the_server_refuses_is_said(self):
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.act(self.stone, "#look 看看")
        self.assertTrue(started.wait(60))
        self.assertEqual(self.get("/api/overview")["turns"]["running"], 1)
        answer = self.do(f"{self.base_path}/move", zone="zone-b", until=("refused",))
        self.assertEqual(answer["code"], "turn_in_progress")
        self.assertEqual(self.me()[0], 200)

    def test_a_removal_that_could_not_be_started_has_to_be_sent_again(self):
        for action in ("delete-actions", "reset"):
            with self.failing_write("players.json"):
                answer = self.do(f"{self.base_path}/{action}", confirm="阿石", reason=REASON, until=("refused", "incomplete"))
                self.assertEqual((answer["state"], answer["code"]), ("refused", "not_started"))

    def test_an_unfinished_deletion_has_no_completion_date(self):
        with unittest.mock.patch.object(self.service.world, "trim_history", side_effect=OSError("full")):
            self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON, until=("incomplete",))
            self.assertIsNone(self.get(self.base_path)["player"]["deleted_at"])

    def test_a_command_done_in_part_is_not_done(self):
        with unittest.mock.patch.object(self.service, "_write_messages", side_effect=OSError("disk full")):
            answer = self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON, until=("incomplete",))
        self.assertEqual(answer["code"], "delete_incomplete")
        self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON)

    def test_a_removal_waits_for_the_turn_and_what_comes_behind_it_waits_with_it(self):
        """The server carries removals out on a thread of their own: the world's other work and other players' commands go
        on, and one about the same player comes after it, however long that takes. A turn's end lets both go on."""
        self.close_console()
        self.console(answer_seconds={"pause": 0.3, "resume": 0.3, "revoke-sessions": 0.3})
        reached, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.act(self.stone, "#look 看看")
        self.assertTrue(reached.wait(10))
        removal, behind = self.op(), self.op()
        self.assertEqual(self.ask("POST", f"{self.base_path}/reset", {"op": removal, "confirm": "阿石", "reason": REASON})[1]["state"], "waiting")
        self.do("/api/world/pause")                                         # (0.3 seconds: answered meanwhile)
        self.do("/api/world/resume")
        self.ask("POST", f"{self.base_path}/revoke-sessions", {"op": behind})
        time.sleep(1)
        for op in (removal, behind):
            got = self.get(f"/api/actions/{op}")
            self.assertEqual((got["state"], got["stage"]), ("waiting", "taken"))         # neither lost nor said to be unknown
            self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}), (409, {"error": "too_late"}))
        release.set()
        deadline = time.monotonic() + 20
        while time.monotonic() < deadline and "waiting" in (states := [self.get(f"/api/actions/{op}")["state"] for op in (removal, behind)]):
            time.sleep(0.05)
        self.assertEqual(states, ["done", "done"])
        self.assertIsNone(self.service.players[self.stone.player_id]["character"])

    def test_one_behind_a_removal_is_not_said_to_be_unknown_once_the_removal_is_answered(self):
        """Past its own time by then, it is only then begun: it goes on being waited for, and one outcome alone is recorded."""
        self.close_console()
        self.console(answer_seconds={"revoke-sessions": 0.2})
        reached, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.act(self.stone, "#look 看看")
        self.assertTrue(reached.wait(10))
        removal, behind = self.op(), self.op()
        self.ask("POST", f"{self.base_path}/reset", {"op": removal, "confirm": "阿石", "reason": REASON})
        self.ask("POST", f"{self.base_path}/revoke-sessions", {"op": behind})
        time.sleep(0.6)                                               # past the 0.2 seconds a revocation is given by itself
        begun, go_on, real = threading.Event(), threading.Event(), self.service.revoke_sessions
        self.addCleanup(go_on.set)
        with unittest.mock.patch.object(self.service, "revoke_sessions", lambda pid: (begun.set(), go_on.wait(20), real(pid))[2]):
            release.set()
            self.assertTrue(begun.wait(20))
            deadline = time.monotonic() + 10
            while self.get(f"/api/actions/{removal}")["state"] != "done" and time.monotonic() < deadline:
                time.sleep(0.02)
            time.sleep(0.5)                                           # the removal is answered, the other is not yet
            self.assertEqual((self.get(f"/api/actions/{removal}")["state"], self.get(f"/api/actions/{behind}")["state"]), ("done", "waiting"))
            go_on.set()
            while self.get(f"/api/actions/{behind}")["state"] == "waiting" and time.monotonic() < deadline + 10:
                time.sleep(0.02)
        self.assertEqual([e["result"] for e in self.audit_lines() if e["event"] == "outcome" and e["op"] == behind], ["done"])

    def test_a_removal_the_stop_came_before_is_said_not_to_have_begun(self):
        """It waited for a turn when the server was stopped: nothing was done, and the page does not say `half`."""
        reached, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.act(self.stone, "#look 看看")
        self.assertTrue(reached.wait(10))
        op = self.op()
        self.ask("POST", f"{self.base_path}/reset", {"op": op, "confirm": "阿石", "reason": REASON})
        deadline = time.monotonic() + 10
        while self.stone.player_id not in self.service.busy and time.monotonic() < deadline:
            time.sleep(0.01)
        self.stop_server()
        got = self.get(f"/api/actions/{op}")
        self.assertEqual((got["state"], got["code"]), ("refused", "not_started"))
        self.start()
        self.assertEqual(self.me()[0], 200)                           # they are who they were

    def test_only_an_answer_known_to_come_before_the_work_is_a_refusal(self):
        """Any other failure may have come half way: a bare exception, a code nobody listed, an answer that is none."""
        judge = self.gm.actions._judge
        say = lambda error: json.dumps({"ok": False, "error": error}).encode("utf-8")      # noqa: E731
        for action in ("pause", "move", "reset", "delete-actions"):
            for error, code in (("turn_in_progress: x", "turn_in_progress"), ("no_character: x", "no_character"),
                                ("invalid_destination: x", "invalid_destination"),
                                ("no such player (give p_<id>)", "no_such_player"),
                                ("not started: the server is stopping; give it again once it runs", "not_started"),
                                ("not started: 伺服器正在停止，重置沒有開始", "not_started"),
                                ("server_restarted: x", "server_restarted"), ("expired: x", "expired"),
                                ("character_changed: x", "character_changed"), ("not_understood: x", "not_understood"),
                                ("left_over: x", "left_over")):
                self.assertEqual(judge(action, say(error)), ("refused", code))
            for code in ("delete_incomplete", "reset_incomplete"):
                self.assertEqual(judge(action, say(f"{code}: x")), ("incomplete", code))
            self.assertEqual(judge(action, say("interrupted: the server stopped")), ("unknown", "interrupted"))
            for raw in (b"", b"{", b"[]", b'{"ok":"yes"}', b"\xff"):
                self.assertEqual(judge(action, raw), ("unknown", "answer_unreadable"))
        for error in ("KeyError", "OSError", "server_busy: x", "something_new: x", "", None):
            self.assertEqual(judge("reset", say(error)), ("unknown", "maybe_half"), error)
            self.assertEqual(judge("delete-actions", say(error)), ("unknown", "maybe_half"), error)
        self.assertEqual((judge("move", say("server_busy: x")), judge("pause", say("OSError"))),
                         (("unknown", "server_busy"), ("unknown", "other")))

    def failing_write(self, name: str):
        """The server cannot write one of its files."""
        real = self.service.files.write

        def write(rel, value):
            if rel == name:
                raise OSError("disk full")
            return real(rel, value)
        return unittest.mock.patch.object(self.service.files, "write", write)

    def test_a_pause_that_could_not_be_written_is_none_and_the_page_agrees_with_the_world(self):
        with self.failing_write("state.json"):
            self.assertEqual(self.do("/api/world/pause", until=("unknown",))["code"], "other")
        self.assertIs(self.get("/api/world")["paused"], False)
        self.assertEqual(self.play_turn(self.stone, "#look 看看")["status"], "committed")
        self.do("/api/world/pause")
        with self.failing_write("state.json"):
            self.do("/api/world/resume", until=("unknown",))
        self.assertIs(self.get("/api/world")["paused"], True)
        self.assert_error(self.act(self.stone, "#look 看看"), 503, "world_paused")

    def test_a_notice_that_could_not_be_written_is_not_said_to_be_there(self):
        with self.failing_write("announcements.json"):
            self.assertEqual(self.do("/api/world/notice", text="寫不進去的", until=("unknown",))["code"], "other")
        self.assertEqual((self.notices(), self.get("/api/world")["announcements"]), ([], []))
        self.do("/api/world/notice", text="寫得進去的")
        self.assertEqual((self.notices(), [a["text"] for a in self.get("/api/world")["announcements"]]), (["寫得進去的"],) * 2)

    def test_sessions_that_could_not_be_ended_are_as_they_were(self):
        with self.failing_write("sessions.json"):
            self.do(f"{self.base_path}/revoke-sessions", until=("unknown",))
        self.assertEqual(self.me()[0], 200)
        self.assertEqual(self.get(self.base_path)["player"]["sessions"], 1)
        self.do(f"{self.base_path}/revoke-sessions")
        self.assert_error(self.me(), 401, "unauthenticated")

    def test_a_deletion_stopped_by_the_world_is_said_to_be_half_done(self):
        self.play_turn(self.stone, "#look 看看")
        from theseed.session.shared import WorldNeedsReopen
        with unittest.mock.patch.object(self.service.world, "trim_history", side_effect=WorldNeedsReopen("x")):
            answer = self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON, until=("incomplete",))
        self.assertEqual(answer["code"], "delete_incomplete")
        self.assertEqual(self.get(self.base_path)["player"]["records"], 0)          # half of it was done indeed

    # -- what cannot be undone: done to the character that was shown, by the server that was there, soon, or not at all

    def removal(self, what="reset", **changed) -> tuple[str, dict]:
        """(a path, the body of a removal confirmed on the player's page as it is now)."""
        return f"{self.base_path}/{what}", {"op": self.op(), "confirm": "阿石", "reason": REASON,
                                            "character": self.mark(self.base_path), **changed}

    def inbox(self) -> list[Path]:
        folder = self.base / "data" / "play" / "admin" / "inbox"
        return sorted(folder.glob("*.json")) if folder.exists() else []

    def ended(self, op: str, *states: str) -> dict:
        deadline = time.monotonic() + 20
        while (got := self.get(f"/api/actions/{op}"))["state"] not in states and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertIn(got["state"], states, got)
        return got

    def test_with_the_play_api_off_no_removal_is_left_for_the_day_it_is_on(self):
        """The server answers on its port and takes no commands (`play` is off): stopped whole, or fallen (its name for the
        commands is still there). Neither is what is left carried out by the next one that takes commands."""
        name = self.base / "data" / "play" / "admin" / "server.json"
        stale = name.read_bytes()
        self.close_console()
        self.stop_server()
        self.console()                                                 # (`/health` is ok all the time)
        path, body = self.removal()
        self.assertEqual(self.ask("POST", path, body), (503, {"error": "server_not_taking"}))
        name.write_bytes(stale)
        answer = self.ask("POST", path, body)[1]
        self.assertEqual((answer["state"], answer["stage"], len(self.inbox())), ("waiting", "queued", 1))
        self.start()
        self.assertEqual(self.ended(body["op"], "refused")["code"], "server_restarted")
        self.assertEqual((self.me()[0], self.inbox()), (200, []))

    def test_a_removal_nobody_takes_in_its_time_is_taken_back_and_said_not_to_have_been_done(self):
        self._stop_ticking()
        path, body = self.removal("delete-actions")
        self.assertEqual(self.ask("POST", path, body)[1]["state"], "waiting")
        until = json.loads(self.inbox()[0].read_text("utf-8"))["only"]["until"]
        self.assertEqual(until, self.now() + 60)
        self.clock[0] += 59
        time.sleep(0.4)
        self.assertEqual(self.get(f"/api/actions/{body['op']}")["state"], "waiting")
        self.clock[0] += 2
        self.assertEqual(self.ended(body["op"], "refused")["code"], "expired")
        self.assertEqual((self.inbox(), self.audit_lines()[-1]["result"]), ([], "refused"))
        self.tick_on(self.service)
        time.sleep(0.3)
        self.assertEqual(self.ask("POST", path, body)[1]["state"], "refused")       # sent again: told, and not done now
        self.assertEqual(self.me()[0], 200)

    def test_the_time_of_a_removal_is_known_to_a_console_started_again(self):
        self._stop_ticking()
        path, body = self.removal()
        self.ask("POST", path, body)
        self.close_console()
        self.clock[0] += 61
        self.console()
        self.assertEqual(self.ended(body["op"], "refused")["code"], "expired")
        self.assertEqual(self.inbox(), [])

    def test_a_server_that_stops_after_it_was_asked_leaves_the_next_one_nothing_to_do(self):
        """Its health was good, and it stops before it takes the command: before the command is left, and right after."""
        path, body = self.removal()
        self.health.look, look = lambda **_: (self.stop_server(), "ok")[1], self.health.look
        self.assertEqual(self.ask("POST", path, body), (503, {"error": "server_not_taking"}))
        self.health.look = look
        for what in ("reset", "delete-actions"):
            self.start()
            path, body = self.removal(what)
            self._stop_ticking()
            self.assertEqual(self.ask("POST", path, body)[1]["stage"], "queued")
            self.stop_server()
            self.start()
            self.assertEqual(self.ended(body["op"], "refused")["code"], "server_restarted")
            self.assertEqual((self.me()[0], self.inbox()), (200, []))
            self.stop_server()

    def test_two_operators_with_one_page_each_do_not_reset_the_character_made_in_between(self):
        """Both have the player's page open. The first resets them, they make a character of the same name, and the second
        confirms what their page still shows."""
        path, second = self.removal()
        self.do(f"{self.base_path}/reset", confirm="阿石", reason=REASON)
        self.assertEqual(self.stone.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        for what, more in (("reset", {}), ("delete-actions", {})):
            self.assertEqual(self.ask("POST", f"{self.base_path}/{what}", {**second, **more, "op": self.op()}),
                             (409, {"error": "character_changed"}))
        self.assertEqual(self.ask("POST", f"{self.base_path}/move", {"op": self.op(), "zone": "zone-b", "character": second["character"]}),
                         (409, {"error": "character_changed"}))
        self.assertEqual(self.me()[0], 200)
        self.assertEqual(sum(line["event"] == "request" for line in self.audit_lines()), 1)
        self.do(f"{self.base_path}/reset", confirm="阿石", reason=REASON)               # the page read again: this one is meant

    def test_a_character_made_while_the_command_waits_is_not_the_one_that_goes(self):
        """Confirmed for the character there was, and for a player who had none: by the time the server takes it there is
        another."""
        for had in (True, False):
            with self.subTest(had=had):
                if not had:
                    self.service.reset_character(self.stone.player_id)
                self._stop_ticking()
                path, body = self.removal(**({} if had else {"confirm": self.stone.player_id}))
                self.assertEqual(self.ask("POST", path, body)[1]["state"], "waiting")
                if had:
                    self.service.reset_character(self.stone.player_id)
                self.assertEqual(self.stone.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
                self.tick_on(self.service)
                self.assertEqual(self.ended(body["op"], "refused")["code"], "character_changed")
                self.assertEqual(self.me()[3]["me"]["character"]["name"], "阿石")

    def test_what_a_server_of_before_did_without_looking_is_not_said_to_have_been_looked_at(self):
        """Its name for the commands is still there and it was put back to a version that passes over `only`: it answers that
        it did it, and not that it looked for whom. The page says so, of a removal and of a move."""
        from theseed_server import play_admin
        real = play_admin.encode
        old = lambda value: real({k: v for k, v in value.items() if k != "bound"})      # noqa: E731
        with unittest.mock.patch.object(play_admin, "encode", old):
            self.assertEqual(self.do(f"{self.base_path}/move", zone="zone-b")["code"], "not_checked")
            self.assertEqual(self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON)["code"], "not_checked")
            self.assertIsNone(self.do("/api/world/pause")["code"])                      # (it was for nobody)
        self.assertIsNone(self.do(f"{self.base_path}/move", zone="zone-a")["code"])
        self.assertEqual([line["code"] for line in self.audit_lines() if line.get("code")], ["not_checked"] * 2)

    def test_whether_it_was_looked_at_is_asked_by_a_console_started_again_too(self):
        self._stop_ticking()
        op = self.op()
        self.ask("POST", f"{self.base_path}/move", {"op": op, "zone": "zone-b"})
        self.close_console()
        name = self.inbox()[0].name
        done = self.base / "data" / "play" / "admin" / "done"
        done.mkdir(parents=True, exist_ok=True)
        (done / name).write_text('{"ok": true, "result": {}}', "utf-8")
        self.inbox()[0].unlink()
        self.console()
        got = self.ended(op, "done")
        self.assertEqual(got["code"], "not_checked")

    def test_a_command_that_cannot_be_taken_back_is_said_to_be_unknown_and_fills_no_journal(self):
        """Its time is over and the inbox cannot be written (it was made read only, the disk fails): it is not said to be
        gone, the page does not wait for ever, and the journal has one line a minute of it."""
        self._stop_ticking()
        self.gm.actions.answer_seconds = {"reset": 3.5}                # (longer than the request itself waits)
        path, body = self.removal()
        with unittest.mock.patch.object(self.gm.actions, "_take_back", side_effect=PermissionError("read only")):
            self.assertEqual(self.ask("POST", path, body)[1]["state"], "waiting")
            self.clock[0] += 61
            got = self.ended(body["op"], "unknown")
            self.assertEqual((got["code"], got["stage"]), (None, "queued"))
            time.sleep(1.5)
        self.assertLessEqual(sum("an answer could not be looked at" in line or "taken back" in line
                                 for line in self.gm_log.getvalue().splitlines()), 1)
        self.assertEqual(self.ended(body["op"], "refused")["code"], "expired")                 # it can again

    def test_answers_nobody_can_look_at_are_one_line_a_minute(self):
        self._stop_ticking()
        self.gm.actions.answer_seconds = {"pause": 0.5}
        op = self.op()
        with unittest.mock.patch.object(SaveRoot, "kind", side_effect=OSError("I/O")):
            self.ask("POST", "/api/world/pause", {"op": op})
            self.assertEqual(self.ended(op, "unknown")["code"], None)
            time.sleep(1)
        lines = [line for line in self.gm_log.getvalue().splitlines() if "an answer could not be looked at: OSError" in line]
        self.assertEqual(len(lines), 1)
        self.tick_on(self.service)
        self.do("/api/world/pause", op=op)

    def test_a_removal_is_answered_before_the_page_gives_up(self):
        from theseed_gm.actions import ANSWER_SECONDS, REMOVAL_SECONDS, REMOVALS
        from theseed_server.play_admin import LONGEST_UNTIL, LONGEST_WAIT
        for what in REMOVALS:
            self.assertGreater(ANSWER_SECONDS[what], REMOVAL_SECONDS + LONGEST_WAIT)
        self.assertLess(REMOVAL_SECONDS, LONGEST_UNTIL)

    def test_which_character_is_a_part_of_what_is_asked(self):
        for what, more in (("reset", {"confirm": "阿石", "reason": REASON}), ("delete-actions", {"confirm": "阿石", "reason": REASON}),
                           ("move", {"zone": "zone-b"})):
            for bad in (None, "", "x", 5, "A" * 32):
                self.assertEqual(self.ask("POST", f"{self.base_path}/{what}", {"op": self.op(), "character": bad, **more}),
                                 (400, {"error": "bad_request"}), (what, bad))
        self.assertEqual(self.audit_lines(), [])

    # -- a command that waits for a server, and taking it back

    def stopped(self) -> None:
        """The server is stopped and the console sees it."""
        self.close_console()
        self.stop_server()
        self.console(answer_seconds={"pause": 0.2, "notice": 0.2})
        self.health.word = "down"

    def test_a_reset_or_a_deletion_is_never_left_for_a_server_that_starts_some_day(self):
        self.stopped()
        for word, code in (("down", "server_down"), ("odd", "server_down"), ("slow", "server_slow"), ("ok", "server_not_taking")):
            self.health.word = word
            for what in ("reset", "delete-actions"):
                answer = self.ask("POST", f"{self.base_path}/{what}", {"op": self.op(), "confirm": "阿石", "reason": REASON})
                self.assertEqual(answer, (503, {"error": code}))
        self.assertEqual((self.audit_lines(), list((self.base / "data" / "play" / "admin" / "inbox").glob("*"))
                          if (self.base / "data" / "play" / "admin" / "inbox").exists() else []), ([], []))

    def test_the_server_is_asked_anew_before_what_cannot_wait_for_an_old_answer(self):
        """A reset, a deletion and a pause: not by what was said up to twenty seconds ago. One that does not answer in time is
        not known to be there, and takes no removal; a pause is left whatever the answer, and says it."""
        self.health.word = "slow"
        for what in ("delete-actions", "reset"):
            self.assertEqual(self.ask("POST", f"{self.base_path}/{what}", {"op": self.op(), "confirm": "阿石", "reason": REASON}),
                             (503, {"error": "server_slow"}))
        self.assertEqual((self.health.asked, self.audit_lines(), self.me()[0]), (2, [], 200))
        self.health.word = "down"
        op = self.op()
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": op})[1]["health"], "down")
        self.assertEqual(self.health.asked, 3)
        self.do("/api/world/pause", op=op)

    def test_what_cannot_be_seen_is_not_said_to_be_gone(self):
        """The directory cannot be read for a moment: a command is not called taken, not let go of for good, and the same
        one is not taken again beside it."""
        self.stopped()
        op = self.op()
        self.do("/api/world/pause", op=op, until=("unknown",))
        self.clock[0] += 2 * 86400
        blind = unittest.mock.patch.object(self.gm.actions, "_where", side_effect=OSError("I/O"))
        with blind:
            self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}), (503, {"error": "cancel_failed"}))
            with self.gm.actions.cond:
                self.gm.actions._collect(self.gm.actions.ops[op])
            self.assertIs(self.gm.actions.ops[op]["open"], True)
            self.assertEqual(self.ask("POST", "/api/world/pause", {"op": self.op()}), (409, {"error": "op_in_progress"}))
        self.assertEqual(self.get("/api/world")["pending"][0]["id"], op)
        name = self.gm.actions.ops[op]["file"]
        (self.base / "data" / "play" / "admin" / "inbox" / name).unlink()
        self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}), (409, {"error": "not_there"}))

    def test_a_journal_that_takes_nothing_stops_no_action(self):
        class Broken:
            def write(self, text):
                raise OSError("no space")

            def flush(self):
                raise OSError("no space")
        self.gm.log_stream = Broken()
        self.do("/api/world/pause")
        self.assertEqual([line["event"] for line in self.audit_lines()], ["request", "outcome"])
        self.assertEqual(self.gm.unsaid, 2)
        self.assertTrue(self.gm.actions.thread.is_alive())
        with unittest.mock.patch.object(self.gm.audit, "echo", side_effect=RuntimeError("no")):
            self.do("/api/world/resume")
        self.assertEqual(self.gm.audit.unsaid, 2)

    def test_a_command_taken_back_is_never_carried_out(self):
        self.stopped()
        op, other = self.op(), self.op()
        self.do("/api/world/pause", op=op, until=("unknown",))
        self.do("/api/world/notice", op=other, text="留著的公告", until=("unknown",))
        listed = self.get("/api/overview")["pending"]
        self.assertEqual([(p["id"], p["action"], p["login"], p["stage"]) for p in listed],
                         [(op, "pause", GM, "queued"), (other, "notice", GM, "queued")])
        status, answer = self.ask("POST", f"/api/actions/{op}/cancel", {})
        self.assertEqual((status, answer["state"]), (200, "cancelled"))
        self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {})[1]["state"], "cancelled")
        self.assertEqual([p["id"] for p in self.get("/api/world")["pending"]], [other])
        self.start()
        self.do("/api/world/notice", op=other, text="留著的公告")
        self.assertEqual((self.get("/api/status")["paused"], self.notices()), (False, ["留著的公告"]))
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": op})[1]["state"], "cancelled")      # sent again: told
        lines = [(line["event"], line.get("result")) for line in self.audit_lines() if line["op"] == op]
        self.assertEqual(lines, [("request", None), ("outcome", "unknown"), ("cancel", None), ("outcome", "cancelled")])
        self.assertEqual(self.ask("POST", f"/api/actions/{other}/cancel", {}), (409, {"error": "too_late"}))
        self.assertEqual(self.ask("POST", f"/api/actions/{self.op()}/cancel", {}), (404, {"error": "not_found"}))

    def test_a_command_cannot_move_while_being_taken_back(self):
        """Model deletion by handle: the remover has selected the file, then the server tries to take it.
        Even if the name changes, deletion of that same file can still succeed."""
        self._stop_ticking()
        actions, op = self.gm.actions, self.op()
        actions.ask(op, GM, "notice", None, None, wait=0, text="撤回")
        name = actions.ops[op]["file"]
        queued, taken = f"admin/inbox/{name}", f"admin/taken/{name}"
        remove = SaveRoot.remove

        def by_handle(root, rel, *args, **kw):
            if rel == taken:
                raise PermissionError("still open")      # keep the selected file until the remover finishes
            if rel == queued:
                selected = (root.path / rel).stat()
                self.service.inbox.run(self.service)
                if (root.path / taken).exists() and os.path.samestat(selected, (root.path / taken).stat()):
                    rel = taken
            return remove(root, rel, *args, **kw)

        with unittest.mock.patch.object(SaveRoot, "remove", by_handle):
            self.assertEqual(actions.cancel(op, GM)["state"], "cancelled")
        self.service.inbox.run(self.service)
        self.assertNotIn("撤回", self.notices())

    def test_a_cancellation_and_the_server_never_both_have_a_command(self):
        """The server takes commands as fast as it can while they are taken back: each is done or cancelled, and what was
        said of it is what happened. The first is taken back before the server looks and the second after, so there is one of
        each whoever wins the others."""
        self._stop_ticking()
        told, times = {"done": set(), "cancelled": set()}, 42
        for at in range(1, times + 1):
            op, text = self.op(), f"第{at}則"
            with unittest.mock.patch.object(self.gm.actions, "poll", 5.0):
                self.gm.actions.ask(op, GM, "notice", None, None, wait=0, text=text)
                if at == 1:
                    self.gm.actions.cancel(op, GM)
                elif at == 2:
                    self.service.inbox.run(self.service)
                gate = threading.Barrier(2)
                server = threading.Thread(target=lambda: (gate.wait(), time.sleep(at % 5 / 2000), self.service.inbox.run(self.service)))
                server.start()
                gate.wait()
                if at > 1:
                    try:
                        self.gm.actions.cancel(op, GM)
                    except ActionError as failure:
                        self.assertEqual(failure.code, "too_late")
                server.join(10)
            self.service.inbox.run(self.service)
            told[self.get(f"/api/actions/{op}")["state"]].add(text)
        self.assertEqual(self.all_notices(), told["done"])
        self.assertTrue("第1則" in told["cancelled"] and "第2則" in told["done"], told)
        self.assertEqual(len(told["done"]) + len(told["cancelled"]), times)

    def test_a_command_taken_in_the_very_moment_is_too_late_and_not_a_failure(self):
        self._stop_ticking()
        op = self.op()
        self.gm.actions.ask(op, GM, "pause", None, None, wait=0)
        with unittest.mock.patch.object(SaveRoot, "remove", side_effect=FileNotFoundError("gone")):
            self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}), (409, {"error": "too_late"}))
        with unittest.mock.patch.object(SaveRoot, "remove", side_effect=PermissionError("no")):
            self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}), (503, {"error": "cancel_failed"}))
        self.tick_on(self.service)
        self.do("/api/world/pause", op=op)

    def all_notices(self) -> set[str]:
        data = json.loads((self.base / "data" / "play" / "announcements.json").read_text("utf-8"))
        return {i["text"] for i in data["items"] if i["kind"] == "notice"}

    def test_taking_back_needs_its_record_and_anyone_let_in_may(self):
        self.close_console()
        self.stop_server()
        self.console(answer_seconds={"pause": 0.2}, allowed_logins=[GM, "second@example.com"])
        op = self.op()
        self.do("/api/world/pause", op=op, until=("unknown",))
        with unittest.mock.patch.object(self.gm.audit.root, "append", side_effect=OSError("disk full")):
            self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}), (503, {"error": "audit_unavailable"}))
        self.assertEqual(self.get("/api/world")["pending"][0]["stage"], "queued")
        second = {"Tailscale_User_Login": "second@example.com", "X_GM_CSRF": self.gm.csrf("second@example.com")}
        self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {}, **second)[1]["state"], "cancelled")
        self.assertEqual([line["login"] for line in self.audit_lines() if line["event"] == "cancel"], ["second@example.com"])

    def test_a_command_that_waited_for_days_still_gets_its_answer(self):
        """Its file is named by when it was left, five days ago by the clock the server goes by too when it clears old answers
        away; the answer is new, and stays until it was read."""
        self.stopped()
        op, real = self.op(), time.time
        with unittest.mock.patch("theseed_gm.actions.time.time", lambda: real() - 5 * 86400):
            self.do("/api/world/pause", op=op, until=("unknown",))
        self.assertLess(int(self.inbox()[0].name[:13]) / 1000, real() - 4 * 86400)
        self.clock[0] += 5 * 86400
        self.close_console()
        self.start()                                                   # (nobody is there to read the answer yet)
        for _ in range(3):
            self.service.inbox.run(self.service)
        self.console()
        self.do("/api/world/pause", op=op)
        self.assertEqual(self.audit_lines()[-1]["result"], "done")

    def test_one_removal_at_a_time(self):
        """The server does them in the thread of its periodic work, and each may wait for a player's turn."""
        fern = self.player("1002", "小滿")
        self._stop_ticking()
        first = self.op()
        self.assertEqual(self.ask("POST", f"{self.base_path}/delete-actions",
                                  {"op": first, "confirm": "阿石", "reason": REASON})[1]["state"], "waiting")
        for what in ("delete-actions", "reset"):
            self.assertEqual(self.ask("POST", f"/api/players/{fern.player_id}/{what}",
                                      {"op": self.op(), "confirm": "小滿", "reason": REASON}),
                             (409, {"error": "removal_in_progress"}))
        self.tick_on(self.service)
        self.do(f"{self.base_path}/delete-actions", op=first, confirm="阿石", reason=REASON)
        self.do(f"/api/players/{fern.player_id}/delete-actions", confirm="小滿", reason=REASON)

    # -- ids

    def test_an_id_too_old_to_be_looked_up_is_not_taken(self):
        now = self.now()
        for at in (now - 86401, now - 90 * 86400, 0, now + 700):
            self.assertEqual(self.ask("POST", "/api/world/pause", {"op": new_op(at)}), (409, {"error": "op_expired"}), at)
        self.assertEqual(self.audit_lines(), [])
        for at in (now - 86399, now + 500):
            self.do("/api/world/pause", op=new_op(at))

    def test_an_id_used_in_time_is_still_known_when_it_is_old(self):
        op = self.op()
        self.do("/api/world/notice", op=op, text="一次")
        self.clock[0] += 20 * 86400
        self.close_console()
        self.console()
        self.assertEqual(self.ask("POST", "/api/world/notice", {"op": op, "text": "一次"})[1]["state"], "done")
        self.assertEqual(self.all_notices(), {"一次"})

    def test_a_command_nobody_can_see_is_not_said_to_be_unsent(self):
        from theseed_gm import actions
        with unittest.mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError("I/O")), \
                unittest.mock.patch.object(actions, "kind_beneath", side_effect=OSError("I/O")):
            answer = self.ask("POST", "/api/world/pause", {"op": self.op()})[1]
        self.assertEqual(answer["state"], "unknown")

    def test_a_command_that_cannot_be_left_was_not_sent(self):
        with unittest.mock.patch.object(SaveRoot, "write_atomic", side_effect=OSError("read only")):
            answer = self.ask("POST", "/api/world/pause", {"op": self.op()})[1]
        self.assertEqual(answer["state"], "not_sent")
        self.assertIs(self.get("/api/status")["paused"], False)

    # -- the audit log

    def test_a_lost_outcome_is_written_again_without_sending_again(self):
        from theseed_gm.audit import AuditError
        actions, audit = self.gm.actions, self.gm.audit
        write = audit.write

        def fail(**entry):
            if entry["event"] == "outcome":
                raise AuditError("full")
            write(**entry)

        with unittest.mock.patch.object(audit, "write", fail):
            answer = actions.ask(self.op(), GM, "pause", None, None)
            with unittest.mock.patch.object(actions, "_leave", return_value=False):
                other = actions.ask(self.op(), GM, "resume", None, None)
            self.assertEqual([answer["state"], other["state"]], ["done", "not_sent"])
            self.assertFalse(answer["recorded"] or other["recorded"])
            path = self.base / "data" / "play" / "admin" / "done" / actions.ops[answer["id"]]["file"]
            self.assertTrue(path.exists())
        with actions.cond:
            actions.cond.notify_all()
            self.assertTrue(actions.cond.wait_for(lambda: all(op["recorded"] for op in actions.ops.values()), 5))
        self.assertFalse(path.exists())
        self.assertCountEqual([e.get("result") for e in self.audit_lines()], [None, None, "done", "not_sent"])

    def test_a_recorded_retry_survives_an_answer_that_cannot_be_removed(self):
        actions = self.gm.actions
        ident = self.op()
        self.do("/api/world/pause", op=ident)
        with actions.cond, unittest.mock.patch.object(SaveRoot, "remove", side_effect=PermissionError("busy")):
            op = actions.ops[ident]
            op["recorded"] = False
            actions._collect(op)
            self.assertTrue(op["recorded"])

    def test_a_large_month_is_read_from_the_end(self):
        from theseed_gm.actions import Actions
        self.do("/api/world/pause")
        op = self.audit_lines()[0]["op"]
        path = next((self.base / "gm").glob("audit-*.jsonl"))
        with path.open("r+b") as f:
            f.seek(0, 2)
            f.seek(65 * 1024 * 1024)
            f.write(b'\n{"event":"view"}\n')
        self.assertEqual(self.get("/api/audit")["entries"][0]["event"], "view")
        again = Actions(self.base / "data", self.gm.audit, self.now)
        self.addCleanup(again.close)
        self.assertEqual(again.get(op, GM)["state"], "done")

    def test_without_a_record_nothing_is_done_and_nothing_is_shown(self):
        self.play_turn(self.stone, "#secret 鑰匙藏在石板下")
        with unittest.mock.patch.object(self.gm.audit.root, "append", side_effect=OSError("disk full")):
            for path, body in (("/api/world/pause", {}), (f"{self.base_path}/move", {"zone": "zone-b"}),
                               (f"{self.base_path}/reset", {"confirm": "阿石", "reason": REASON})):
                self.assertEqual(self.ask("POST", path, {"op": self.op(), **body}),
                                 (503, {"error": "audit_unavailable"}))
            for path, body in (("content", {"reason": REASON}), ("discord", {})):
                status, answer = self.ask("POST", f"{self.base_path}/{path}", body)
                self.assertEqual((status, answer), (503, {"error": "audit_unavailable"}))
        time.sleep(0.3)
        self.assertEqual(self.me()[3]["me"]["location"]["zone"], "zone-a")
        self.assertEqual(self.play_turn(self.stone, "#look 看看")["status"], "committed")

    def test_the_log_says_who_what_whom_why_and_what_came_of_it_and_no_name_or_content(self):
        self.play_turn(self.stone, "#secret 鑰匙藏在石板下")
        self.do("/api/world/notice", text="公告的文字")
        self.do(f"{self.base_path}/move", zone="zone-b")
        self.assertEqual(self.ask("POST", f"{self.base_path}/discord", {}), (200, {"discord_id": STONE_DISCORD}))
        self.assertEqual(self.ask("POST", f"{self.base_path}/content", {"reason": REASON})[0], 200)
        self.do(f"{self.base_path}/delete-actions", confirm="阿石", reason=REASON)
        lines = self.audit_lines()
        self.assertEqual([(line["event"], line["action"]) for line in lines],
                         [("request", "notice"), ("outcome", "notice"), ("request", "move"), ("outcome", "move"),
                          ("view", "view-discord"), ("view", "view-content"),
                          ("request", "delete-actions"), ("outcome", "delete-actions")])
        for line in lines:
            self.assertEqual(line["login"], GM)
            self.assertRegex(line["at"], r"\A\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ\Z")
            self.assertEqual(line.get("target"), None if line["action"] == "notice" else self.stone.player_id)
        self.assertEqual([line["reason"] for line in lines if "reason" in line], [REASON, REASON])
        text = "".join(p.read_text("utf-8") for p in (self.base / "gm").glob("*.jsonl")) + self.gm_log.getvalue()
        for private in ("阿石", "石板下", "公告的文字", STONE_DISCORD):
            self.assertNotIn(private, text)
        shown = self.get("/api/audit")["entries"]
        self.assertEqual((shown[0]["action"], shown[0]["result"], len(shown)), ("delete-actions", "done", 8))

    def test_a_new_months_file_is_on_the_disk_with_its_name_and_each_line_is_in_the_journal(self):
        synced = []
        with unittest.mock.patch.object(self.gm.audit, "_sync_directory", lambda: synced.append(1)):
            self.do("/api/world/pause")
            self.assertEqual(synced, [1])                              # the file was made: once
            self.clock[0] += 31 * 86400
            self.do("/api/world/resume")
            self.assertEqual(synced, [1, 1])
        self.assertEqual(len(list((self.base / "gm").glob("audit-*.jsonl"))), 2)
        journal = [json.loads(line.split("audit ", 1)[1]) for line in self.gm_log.getvalue().splitlines() if ": audit {" in line]
        self.assertEqual(journal, self.audit_lines())
        with unittest.mock.patch.object(self.gm.audit, "_sync_directory", side_effect=OSError("no")):
            self.clock[0] += 31 * 86400
            self.assertEqual(self.ask("POST", "/api/world/pause", {"op": self.op()}), (503, {"error": "audit_unavailable"}))

    def test_a_line_that_was_written_and_not_kept_for_certain_is_made_good_by_the_next(self):
        """The disk fails after the line is in the file, at each step it may: the command is not left, and the page sends the same
        id again. The name of the month's file is brought to the disk before anything is asked then; and a console started
        again knows the command that was left, not the one that never was."""
        from theseed.fs import saves
        real_write, real_fsync = saves._write_all, os.fsync

        def full(fd, data):
            real_write(fd, data[:7])
            raise OSError(28, "No space left on device")

        def lost(fd):
            real_fsync(fd)
            raise OSError(5, "Input/output error")
        steps = {"the directory's sync": (type(self.gm.audit), "_sync_directory", unittest.mock.Mock(side_effect=OSError(5, "no"))),
                 "the file's sync": (saves.os, "fsync", lost), "the line, in part": (saves, "_write_all", full)}
        self._stop_ticking()
        for what, broken in steps.items():
            with self.subTest(what):
                self.clock[0] += 31 * 86400
                audit = self.gm.audit
                op, synced, real_sync = self.op(), [], audit._sync_directory
                with unittest.mock.patch.object(*broken):
                    self.assertEqual(self.ask("POST", "/api/world/pause", {"op": op}), (503, {"error": "audit_unavailable"}))
                self.assertEqual(list((self.base / "data" / "play" / "admin" / "inbox").glob("*.json")), [])
                with unittest.mock.patch.object(audit, "_sync_directory", lambda: (synced.append(1), real_sync())):
                    self.assertEqual(self.ask("POST", "/api/world/pause", {"op": op})[1]["state"], "waiting")
                self.assertEqual(synced, [1])
                left, = (self.base / "data" / "play" / "admin" / "inbox").glob("*.json")
                asked = [e["file"] for e in audit.lines() if e and e.get("op") == op]
                self.assertEqual((asked[0], len(asked)), (left.name, 1 if what == "the line, in part" else 2))
                self.close_console()
                self.console()
                known = self.gm.actions.ops[op]
                self.assertEqual((known["file"], known["state"]), (left.name, "unknown"))
                self.assertEqual([one["id"] for one in self.gm.actions.pending()], [op])
                self.assertEqual(self.ask("POST", f"/api/actions/{op}/cancel", {})[1]["state"], "cancelled")
                self.assertEqual(list(left.parent.glob("*.json")), [])

    def test_the_first_line_of_a_run_brings_the_months_name_to_the_disk(self):
        """Whether the run before did is not known: it may have stopped right after it made the file."""
        self.do("/api/world/pause")
        self.close_console()
        self.console()
        synced = []
        with unittest.mock.patch.object(self.gm.audit, "_sync_directory", lambda: synced.append(1)):
            self.do("/api/world/resume")
        self.assertEqual(synced, [1])

    @unittest.skipIf(sys.platform == "win32", "a directory has no descriptor there")
    def test_the_log_is_looked_at_and_synced_where_it_was_opened(self):
        """The directory is renamed under a console that runs, and something else is put at its name: what is written, looked at and
        synced is the one it opened. A FIFO in the place of the file is refused, and holds nobody up."""
        audit, state, away = self.gm.audit, self.base / "gm", self.base / "renamed"
        self.do("/api/world/pause")
        name = next(state.glob("audit-*.jsonl")).name
        state.rename(away)
        with open(away / name, "ab") as f:
            f.write(b'{"at":"20')
        state.mkdir()
        (state / name).write_text("another's\n", "utf-8")
        synced, real = [], os.fsync
        audit.unsynced = True
        with unittest.mock.patch.object(os, "fsync", lambda fd: (synced.append(os.fstat(fd).st_ino), real(fd))):
            audit.write(event="view", login=GM, action="view-discord")
        self.assertIn(away.stat().st_ino, synced)
        self.assertNotIn(state.stat().st_ino, synced)
        self.assertEqual(json.loads((away / name).read_text("utf-8").splitlines()[-1])["event"], "view")
        self.assertEqual((state / name).read_text("utf-8"), "another's\n")
        (away / name).unlink()
        os.mkfifo(away / name)
        done = []
        thread = threading.Thread(target=lambda: done.append(self.ask("POST", "/api/world/pause", {"op": self.op()})), daemon=True)
        thread.start()
        thread.join(10)
        self.assertEqual(done, [(503, {"error": "audit_unavailable"})])

    def test_a_file_system_that_syncs_no_directory_is_no_failure_of_the_log(self):
        """It says so (EINVAL), every time: the line itself is on the disk. Any other failure is one, as long as it lasts."""
        audit, real = self.gm.audit, os.fsync
        for number, kept in ((errno.EINVAL, True), (errno.EIO, False)):
            def fsync(fd):
                if fd == audit.root.fd:
                    raise OSError(number, "no")
                real(fd)
            audit.unsynced = True
            with self.subTest(number), unittest.mock.patch.object(os, "fsync", fsync):
                if kept or audit.root.fd is None:
                    audit.write(event="view", login=GM, action="view-discord")
                else:
                    for _ in range(2):
                        with self.assertRaises(OSError):
                            audit.write(event="view", login=GM, action="view-discord")

    def test_a_line_cut_short_by_a_stop_spoils_no_other(self):
        self.do("/api/world/pause")
        path = next((self.base / "gm").glob("audit-*.jsonl"))
        with open(path, "ab") as f:
            f.write(b'{"at":"20')
        self.do("/api/world/resume")
        entries = self.get("/api/audit")["entries"]
        self.assertEqual([e and e["action"] for e in entries], ["resume", "resume", None, "pause", "pause"])

    def test_one_console_writes_one_log(self):
        with self.assertRaises(OSError):
            from theseed_gm.audit import Audit
            Audit(self.base / "gm", self.now)

    def test_nothing_of_data_is_written_but_the_command(self):
        """Every page is read and an action is done: below `<data>` the console leaves nothing."""
        self._stop_ticking()
        before = {p: p.stat().st_mtime_ns for p in (self.base / "data").rglob("*") if p.is_file()}
        for page in ("status", "overview", "players", "world", "records", "audit", f"players/{self.stone.player_id}"):
            self.get(f"/api/{page}")
        self.assertEqual({p: p.stat().st_mtime_ns for p in (self.base / "data").rglob("*") if p.is_file()}, before)
        self.assertEqual(self.ask("POST", "/api/world/pause", {"op": self.op()})[1]["state"], "waiting")
        new = {p for p in (self.base / "data").rglob("*") if p.is_file()} - set(before)
        self.assertEqual([p.parent.name for p in new], ["inbox"])
        self.assertEqual(json.loads(next(iter(new)).read_text("utf-8")), {"command": "pause"})


class EventTests(ConsoleCase):
    """The event that is on, on the page of the world, and the one button that stops it."""

    STILL = {"schema": "the-seed/world-event/v1", "event_id": "still-water", "title": "水不動的那幾天",
             "counts": {"kept": {"name": "攔下來的人", "goal": 3, "flags": ["lantern_lit"]}}, "stages": [
                 {"id": "alarm", "minutes": 200, "signs": [{"say": "水面底下有什麼繞著船底轉。"}], "done_when": {"counts": ["kept"]}},
                 {"id": "after", "minutes": 100, "closing": True, "signs": [{"say": "水又開始拍石階了。"}]}]}

    def setUp(self):
        super().setUp()
        self.pack = self.base / "pack"
        shutil.copytree(PACK, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        (self.pack / "zones/zone-a/events").mkdir()
        (self.pack / "zones/zone-a/events/still-water.yaml").write_text(json.dumps(self.STILL, ensure_ascii=False), "utf-8")
        self.start()
        self.console(pack=str(self.pack))

    def settings(self, **play):
        return replace(super().settings(**play), root=self.pack)

    def event(self) -> dict | None:
        return self.get("/api/world")["event"]

    def refused(self, mark: str) -> None:
        self.assertEqual(self.do("/api/world/stop-event", until=("refused",), event=mark)["code"], "event_changed")

    def test_what_is_on_is_shown_and_stopped_and_stopped_again(self):
        self.assertIsNone(self.event())
        self.service.start_event("still-water")
        self.service.world.advance_clock(50)
        shown = self.event()
        self.assertEqual({key: value for key, value in shown.items() if key != "mark"}, {
            "zone": "zone-a", "zone_name": "石燈港", "id": "still-water", "stage": "alarm", "stopped": False,
            "pack": {"title": "水不動的那幾天", "left": 150, "stops_to": "after", "counts": [{"name": "攔下來的人", "have": 0, "goal": 3}]}})
        self.do("/api/world/stop-event", event=shown["mark"])
        after = self.event()
        self.assertEqual((after["stage"], after["stopped"], after["pack"]["stops_to"]), ("after", True, None))
        self.assertNotEqual(after["mark"], shown["mark"])
        self.do("/api/world/stop-event", event=after["mark"])
        self.assertIsNone(self.event())
        self.assertEqual(self.service.world_now()["events"][0]["ended"], "stopped")

    def test_two_operators_with_one_page_each_stop_it_once(self):
        """The second saw it before the first stopped it: what the first left to close goes on."""
        self.service.start_event("still-water")
        mark = self.event()["mark"]
        self.do("/api/world/stop-event", event=mark)
        self.refused(mark)
        self.assertEqual(self.event()["stage"], "after")
        self.service.world.advance_clock(100)
        self.refused(mark)                    # (over)

    def test_a_stage_that_went_on_meanwhile_is_the_same_event(self):
        """It is stopped at any stage, whatever stage the page showed."""
        self.service.start_event("still-water")
        mark = self.event()["mark"]
        self.service.world.advance_clock(200)
        self.do("/api/world/stop-event", event=mark)
        self.assertIsNone(self.event())

    def test_only_what_the_page_showed_is_taken_and_the_log_says_who(self):
        self.service.start_event("still-water")
        for body in ({}, {"event": "still-water"}, {"event": None}, {"event": "0" * 31}, {"event": "0" * 32, "reason": "x"}):
            self.assertEqual(self.ask("POST", "/api/world/stop-event", {"op": self.op(), **body}), (400, {"error": "bad_request"}), body)
        self.refused("0" * 32)
        self.assertEqual(self.event()["stage"], "alarm")
        lines = [entry for entry in self.get("/api/audit")["entries"] if entry["action"] == "event-stop"]
        self.assertEqual([(e["login"], e["event"], e.get("result")) for e in lines], [(GM, "outcome", "refused"), (GM, "request", None)])

    def test_a_world_without_its_pack_still_says_which_and_can_be_stopped(self):
        self.service.start_event("still-water")
        self.close_console()
        self.console(pack=None)
        shown = self.event()
        self.assertEqual((shown["id"], shown["stage"], shown["pack"]), ("still-water", "alarm", None))
        self.do("/api/world/stop-event", event=shown["mark"])
        self.assertEqual(self.event()["stage"], "after")

    def test_a_pack_that_is_not_the_worlds_says_nothing_of_how_it_ends(self):
        """The console still holds another version of the pack, in which the event closes otherwise: it says which event, and guesses nothing."""
        self.service.start_event("still-water")
        self.close_console()
        other = self.base / "other"
        shutil.copytree(self.pack, other)
        path = other / "zones/zone-a/events/still-water.yaml"
        path.write_text(json.dumps({**self.STILL, "stages": self.STILL["stages"][:1]}, ensure_ascii=False), "utf-8")
        self.console(pack=str(other))
        page = self.get("/api/world")
        self.assertEqual((page["pack"], page["event"]["id"], page["event"]["pack"]), ("other", "still-water", None))

    def test_the_word_is_of_a_stop_alone(self):
        for command in ({"command": "pause"}, {"command": "notice", "text": "a"}, {"command": "event-start", "event": "still-water"}):
            with self.assertRaisesRegex(ValueError, "not_understood"):
                play_admin.execute(self.service, {**command, "only": {"event": "0" * 32}})


if __name__ == "__main__":
    unittest.main()
