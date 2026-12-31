#!/usr/bin/env python3
"""The play API (RFC-0004) for a page that waits: a refusal says why (§2.9 `details.reason`), and a player who cancelled can
send again at once, once, without taking the room of the others (§2.6). And where the characters of a 3D scene stand (§2.19):
codes from the page, the operator's words to the models.

    python server/seed-server/tests/test_play_waiting.py
"""

from __future__ import annotations

import json
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import PlayCase, header  # noqa: E402

from theseed_server.play import ModelCalls  # noqa: E402
from theseed_server.play_scenes import ScenesError, load_scenes, staging_ok  # noqa: E402
from theseed_server.play_store import StoreError  # noqa: E402
from theseed_server.settings import play_from_config  # noqa: E402


def wait_for(condition, timeout=10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return False


# --------------------------------------------------------------------------- sent again after a cancellation


class AgainTests(PlayCase):
    def setUp(self):
        super().setUp()
        self.gates = []
        self.addCleanup(lambda: [gate[1].set() for gate in self.gates])

    def leave_one(self, client) -> threading.Event:
        """A turn cancelled while its model call runs, which runs on. What lets that call return."""
        gate = self.model.hold("#look")
        self.gates.append(gate)
        status, _, _, body = self.act(client, "#look 看看")
        self.assertEqual(status, 202, body)
        self.assertTrue(gate[0].wait(10), "the model was never asked")
        self.assertEqual(client.call("DELETE", f"/play/v1/turns/{body['turn']['id']}")[0], 202)
        self.assertEqual(self.wait_turn(client, body["turn"]["id"])["error"]["code"], "cancelled")
        return gate[1]

    def refused(self, answer, reason):
        error = self.assert_error(answer, 503, "server_busy")
        self.assertEqual((error.get("details"), error["retry_after"] > 0, header(answer[1], "retry-after") is not None),
                         (None if reason is None else {"reason": reason}, True, True))

    def test_cancelled_once_the_next_words_are_taken_at_once_and_cancelled_twice_they_wait(self):
        self.start()
        a = self.player("1001", "阿石")
        self.leave_one(a)
        self.assertEqual(self.service.calls.left_by(a.player_id), 1)
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")      # with the first call still out
        self.assertEqual(self.service.calls.left_by(a.player_id), 1)
        first = self.leave_one(a)
        self.assertEqual((self.service.calls.left_by(a.player_id), self.service.calls.live), (2, 2))
        sent = str(uuid.uuid4())
        self.refused(self.act(a, "#look 第三次", sent), "last_turn")
        first.set()                                                       # one of the two returns
        self.assertTrue(wait_for(lambda: self.service.calls.left_by(a.player_id) == 1))
        status, _, _, body = self.act(a, "#look 第三次", sent)             # the same id: nothing was taken of it before
        self.assertEqual(status, 202, body)
        self.assertEqual(self.wait_turn(a, body["turn"]["id"])["status"], "committed")

    def test_somebody_who_cancels_all_the_time_never_takes_the_room_of_the_others(self):
        self.start()
        a, others = self.player("1001", "阿石"), [self.player(str(1002 + i), name) for i, name in enumerate(("小滿", "阿青", "阿禾"))]
        self.leave_one(a)
        self.leave_one(a)
        for _ in range(5):
            self.refused(self.act(a, "#look 又一次"), "last_turn")
        self.assertEqual(self.service.calls.live, 2)
        for other in others:
            self.assertEqual(self.play_turn(other, "#look 看看")["status"], "committed")

    def test_the_second_is_taken_only_with_room_for_every_turn_that_runs(self):
        """2 × 2 slots, two of them for the turns that run: two players left a call each, and neither has a second. One who
        left none is taken all the same."""
        self.start(max_running_turns=2, model_call_factor=2)
        a, b, c = (self.player(str(1001 + i), name) for i, name in enumerate(("阿石", "小滿", "阿青")))
        self.leave_one(a)
        back = self.leave_one(b)
        for client in (a, b):
            self.refused(self.act(client, "#look 再看看"), "last_turn")
        self.assertEqual(self.play_turn(c, "#look 看看")["status"], "committed")
        back.set()
        self.assertTrue(wait_for(lambda: self.service.calls.left_by() == 1))
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")

    def test_a_second_that_still_runs_counts_for_the_next_who_wants_one(self):
        self.start(max_running_turns=2, model_call_factor=2)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.leave_one(a)
        gate = self.model.hold("#look")
        self.gates.append(gate)
        self.assertEqual(self.act(a, "#look 再看看")[0], 202)                # it may leave a second one yet
        self.assertTrue(gate[0].wait(10))
        with mock.patch.object(self.service.calls, "left_by", side_effect=lambda player=None: 1):       # (b left one, a's came back)
            self.refused(self.act(b, "#look 看看"), "last_turn")
        self.assertEqual(self.act(b, "#look 看看")[0], 202)

    def test_with_one_call_for_each_turn_there_is_no_second(self):
        self.start(max_running_turns=4, model_call_factor=1)
        a = self.player("1001", "阿石")
        back = self.leave_one(a)
        self.refused(self.act(a, "#look 再看看"), "last_turn")
        back.set()
        self.assertTrue(wait_for(lambda: not self.service.calls.live))
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")


class ModelCallCountTests(unittest.TestCase):
    def test_a_call_is_left_from_when_its_turn_was_cancelled(self):
        """Not from when the turn's thread sees it: who sends again in between left it too. A turn cancelled before it had a
        slot gets none."""
        calls, cancelled = ModelCalls(8, 4), threading.Event()
        call = calls.take("p_a", cancelled, time.monotonic() + 5)
        self.assertEqual((calls.left_by("p_a"), calls.room_for_another("p_a", 0)), (0, True))
        cancelled.set()
        self.assertEqual((calls.left_by("p_a"), calls.left_by("p_b"), calls.left_by()), (1, 0, 1))
        self.assertIsNone(calls.take("p_a", cancelled, time.monotonic() + 5))
        self.assertEqual(calls.live, 1)
        calls.leave(call, True)
        calls.leave(call, True)
        self.assertEqual((calls.live, calls.left_by(), calls.answered), (0, 0, 1))

    def test_room_for_another(self):
        calls = ModelCalls(8, 4)
        for i, (sent, room) in enumerate([(0, True), (2, True), (3, False)]):
            with self.subTest(sent=sent):
                if i == 0:
                    calls.give_up(calls.take("p_a", threading.Event(), time.monotonic() + 5))
                self.assertIs(calls.room_for_another("p_a", sent), room)
        for name in ("p_b", "p_c", "p_d"):
            calls.give_up(calls.take(name, threading.Event(), time.monotonic() + 5))
        self.assertEqual((calls.room_for_another("p_a", 0), calls.room_for_another("p_new", 9)), (False, True))


class ReasonTests(PlayCase):
    refused = AgainTests.refused

    def test_a_refusal_says_why_when_the_player_has_a_use_for_it(self):
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service.calls, "full", return_value=True):
            self.refused(self.act(a, "#look 看看"), "full")
        with mock.patch.object(self.service, "world_down", RuntimeError("down")):
            self.refused(self.act(a, "#look 看看"), "maintenance")
        with mock.patch.object(self.service, "closing", True):
            self.refused(self.act(a, "#look 看看"), "maintenance")
        with mock.patch.object(self.service, "_write_turns", side_effect=StoreError("full disk")):
            self.refused(self.act(a, "#look 看看"), None)                   # nothing a player could make of it
        with mock.patch.object(self.service, "streams_total", self.service.cfg.max_streams):
            turn = self.play_turn(a, "#look 看看")["id"]
            status, _, body = self.events(a, f"/play/v1/turns/{turn}/events")
        self.assertEqual((status, body["error"]["code"], body["error"]["details"]), (503, "server_busy", {"reason": "full"}))

    def test_a_refusal_with_a_reason_comes_after_the_look_for_the_id_and_one_without_may_come_before(self):
        """What a page may conclude from a refusal of words it sent before (RFC-0004 §2.5): sent again under their id they are
        that turn, whatever keeps new ones out; so a refusal of these kinds says that there is none. The other `503` does not."""
        self.start()
        a = self.player("1001", "阿石")
        sent, new = str(uuid.uuid4()), lambda: str(uuid.uuid4())
        turn = self.act(a, "#look 看看", sent)[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")
        service, calls = self.service, self.service.calls
        for what, code, patches in (
                ("full", "server_busy", [mock.patch.object(calls, "full", return_value=True)]),
                ("last_turn", "server_busy", [mock.patch.object(calls, "left_by", return_value=2), mock.patch.object(calls, "room_for_another", return_value=False)]),
                ("maintenance", "server_busy", [mock.patch.object(service, "world_down", RuntimeError("down"))]),
                ("maintenance", "server_busy", [mock.patch.object(service, "closing", True)]),
                (None, "world_paused", [mock.patch.object(service, "paused", True)]),
                (None, "rate_limited", [mock.patch.object(service.voids, "retry_after", return_value=9)])):
            with self.subTest(what or code):
                for patch in patches:
                    patch.start()
                try:
                    known, refused = self.act(a, "#look 看看", sent), self.act(a, "#look 看看", new())
                finally:
                    mock.patch.stopall()
                self.assertEqual((known[0], known[3]["turn"]["id"]), (200, turn))
                error = refused[3]["error"]
                self.assertEqual((error["code"], (error.get("details") or {}).get("reason")), (code, what))
        with mock.patch("theseed_server.play.RECHECK_WAIT_SECONDS", 0), mock.patch.object(service, "_start_rechecks"), mock.patch.object(service, "_recheck_due", return_value=True):
            self.refused(self.act(a, "#look 看看", sent), None)              # (not known whether they may play: nothing was looked at)
        self.assertEqual(self.act(a, "#look 看看", sent)[3]["turn"]["id"], turn)

    def test_a_pause_is_a_code_of_its_own(self):
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service, "paused", True):
            error = self.assert_error(self.act(a, "#look 看看"), 503, "world_paused")
        self.assertNotIn("details", error)


# --------------------------------------------------------------------------- where the characters of a scene stand

WORDS = "站在告示牌前，看著上面的紙"
SCENES = {"scenes": {
    "harbor": {"zone": "zone-a", "url": "https://scenes.example/", "npcs": {
        "keeper": {"name": "老船家", "role": "船家", "spots": {"board": WORDS, "steps": "坐在石階上補網"}},
        "guard": {"name": "守門人"}}},
    "market": {"zone": "zone-b", "npcs": {"keeper": {"name": "老船家", "spots": {"board": "在市集裡"}}}},
    "empty": {"npcs": {"guard": {"name": "守門人"}}}}}


class Told:
    """A model that keeps what it was asked."""

    def __init__(self, inner):
        self.inner, self.asked = inner, []

    def __getattr__(self, name):
        return getattr(self.inner, name)

    def chat_json(self, messages, schema, name, temperature=None):
        self.asked.append(json.dumps(messages, ensure_ascii=False))
        return self.inner.chat_json(messages, schema, name, temperature)


class StagingTests(PlayCase):
    def setUp(self):
        super().setUp()
        self.model = Told(self.model)

    def scenes(self, value=None) -> str:
        path = self.base / "scenes.json"
        path.write_text(value if isinstance(value, str) else json.dumps(value or SCENES, ensure_ascii=False), encoding="utf-8")
        return str(path)

    def said(self, client, staging, status=202, **more):
        """What the models were asked in a turn sent with this `staging`."""
        self.model.asked.clear()
        got, _, _, body = client.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "#look 走過去", "staging": staging, **more})
        self.assertEqual(got, status, body)
        if status != 202:
            return body["error"]
        self.assertEqual(self.wait_turn(client, body["turn"]["id"])["status"], "committed")
        return self.model.asked[:]

    def test_the_page_says_a_code_and_the_models_are_told_the_words_of_the_operator(self):
        self.start(scenes_file=self.scenes())
        a = self.player("1001", "阿石")
        self.assertIn("turn_staging", a.call("GET", "/play/v1/session")[3]["session"]["accepts"])
        asked = self.said(a, {"scene": "harbor", "npcs": {"keeper": "board", "guard": "board", "nobody": "board"}})
        self.assertEqual([WORDS in text for text in asked], [True] * len(asked))
        self.assertFalse(any("守門人" in text or "nobody" in text or "keeper\"" in text for text in asked))
        self.assertIn("坐在石階上補網", self.said(a, {"scene": "harbor", "npcs": {"keeper": "steps"}})[0])
        # Shutdown removes the live server descriptor. Read it now, but let go of the two
        # locks before reading them: on Windows their first byte belongs to the writer.
        paths = [p for p in (self.base / "data").rglob("*") if p.is_file()]
        locks = {p for p in paths if p.name in {".lock", "server.lock"}}
        contents = {p: p.read_text(encoding="utf-8", errors="replace") for p in paths if p not in locks}
        self.stopper()
        for p in locks:
            contents[p] = p.read_text(encoding="utf-8", errors="replace")
        self.assertNotIn(WORDS, "".join(contents[p] for p in paths))

    def test_what_the_list_does_not_have_says_nothing(self):
        """A code of nobody's, a scene that is not there, or one of another zone: the turn is taken, and asked as without it."""
        self.start(scenes_file=self.scenes())
        a = self.player("1001", "阿石")
        for staging in ({"scene": "harbor", "npcs": {"keeper": "roof"}}, {"scene": "nowhere", "npcs": {"keeper": "board"}}, {"scene": "market", "npcs": {"keeper": "board"}},
                        {"scene": "harbor", "npcs": {}}):
            with self.subTest(staging):
                self.assertFalse(any("引擎轉述" in text for text in self.said(a, staging)))

    def test_a_scene_of_several_zones_says_it_of_the_zone_the_player_is_in(self):
        areas = {"quay": {"zone": "zone-a", "npcs": {"keeper": {"name": "老船家", "spots": {"board": WORDS}}}},
                 "mill": {"zone": "zone-b", "npcs": {"other": {"name": "老船家", "spots": {"board": "在市集裡"}}}}, "road": {"zone": "zone-c"}}
        self.start(scenes_file=self.scenes({"scenes": {"harbor": {"areas": areas}}}))
        a, both = self.player("1001", "阿石"), {"scene": "harbor", "npcs": {"keeper": "board", "other": "board"}}
        asked = self.said(a, both)
        self.assertTrue(all(WORDS in text for text in asked) and not any("在市集裡" in text for text in asked))
        self.assertNotIn(WORDS, "".join(self.said(self.player("1002", "小滿", "zone-b"), both)))

    def test_no_word_of_a_page_reaches_a_model(self):
        self.start(scenes_file=self.scenes())
        a = self.player("1001", "阿石")
        for staging in ({"scene": "harbor", "npcs": {"keeper": "他說出了密語"}}, {"scene": "harbor", "npcs": {"keeper": "board\n"}}, {"scene": "harbor", "npcs": {"老船家": "board"}},
                        {"scene": "harbor", "npcs": {"keeper": {"text": "x"}}}, {"scene": "harbor", "npcs": {"keeper": "board"}, "text": "x"}, {"scene": "harbor"}, "board", None, [],
                        {"scene": "harbor", "npcs": {f"n{i}": "board" for i in range(65)}}, {"scene": "harbor", "npcs": {"keeper": "x" * 41}}):
            with self.subTest(str(staging)[:60]):
                self.assertEqual(self.said(a, staging, 400)["code"], "bad_request")
                self.assertEqual(self.model.asked, [])

    def test_a_server_without_the_list_does_not_ask_for_it_and_takes_no_notice(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(a.call("GET", "/play/v1/session")[3]["session"]["accepts"], ["turn_zone", "consent_version", "travel_from"])
        self.assertFalse(any("引擎轉述" in text for text in self.said(a, {"scene": "harbor", "npcs": {"keeper": "board"}})))

    def test_sent_again_with_the_characters_elsewhere_it_is_the_same_turn(self):
        self.start(scenes_file=self.scenes())
        a, sent = self.player("1001", "阿石"), str(uuid.uuid4())
        got = [a.call("POST", "/play/v1/turns", {"client_turn_id": sent, "action": "#look 看看", "staging": {"scene": "harbor", "npcs": {"keeper": spot}}}) for spot in ("board", "steps")]
        self.assertEqual(([g[0] for g in got], got[0][3]["turn"]["id"]), ([202, 200], got[1][3]["turn"]["id"]))

    def test_scene_numbers_must_be_json_even_in_fields_only_the_page_reads(self):
        self.assertIn("harbor", load_scenes(self.scenes(dict(SCENES, scale=1.5))))
        for value in ("NaN", "Infinity", "-Infinity"):
            raw = '{"scale": ' + value + ', "scenes": {}}'
            with self.subTest(value=value), self.assertRaisesRegex(ScenesError, "scenes in JSON"):
                load_scenes(self.scenes(raw))

    def test_the_start_says_what_is_wrong_with_the_list_and_of_whom_nothing_can_be_told(self):
        npc = lambda **more: {"scenes": {"harbor": {"zone": "zone-a", "npcs": {"keeper": {"name": "老船家", **more}}}}}  # noqa: E731
        for value, part in (("[]", "scenes in JSON"), ("{", "scenes in JSON"), ({"scenes": {"harbor": []}}, "harbor"), (npc(spots=["board"]), "harbor.npcs.keeper.spots"),
                            (npc(spots={"board": "兩行\n字"}), "keeper.spots.board"), (npc(spots={"board": "字" * 61}), "keeper.spots.board"), (npc(spots={"Board!": "字"}), "keeper.spots.Board!"),
                            (npc(spots={"board": 1}), "keeper.spots.board"), (npc(name=None, spots={"board": "字"}), "needs a code and a name"),
                            ({"scenes": {"harbor": {"npcs": {"keeper": {"name": "老船家", "spots": {"board": "字"}}}}}}, "needs a code and a zone"),
                            (npc(spots={f"s{i}": "字" for i in range(33)}), "more than 32")):
            with self.subTest(part), self.assertRaisesRegex(ScenesError, part.replace(".", r"\.")):
                load_scenes(self.scenes(value))
        with self.assertRaises(ScenesError):
            load_scenes(str(self.base / "none.json"))
        with self.assertRaises(ScenesError):
            load_scenes(str(self.base))
        with self.assertRaises(ValueError):
            play_from_config({"scenes_file": "scenes.json"}).check()
        self.start(scenes_file=self.scenes())
        self.assertIn("play.scenes_file: 1 character(s) of market are not in its zone", self.log.getvalue())
        self.assertNotIn("of harbor are", self.log.getvalue())

    def test_the_tool_that_packs_the_page_refuses_what_the_server_could_not_read(self):
        """One list for both: what is packed can be started with."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients" / "shell" / "tools"))
        from deploy_files import Refused, checked_spots
        good = {"zone": "zone-a", "npcs": {"keeper": {"name": "老船家", "spots": {"board": "字"}}}}
        with_npc = lambda **more: {**good, "npcs": {"keeper": {**good["npcs"]["keeper"], **more}}}  # noqa: E731
        cases = [("harbor", good), ("harbor", {"npcs": good["npcs"]}), ("harbor", {**good, "zone": " "}), ("harbor", {**good, "zone": 1}), ("北港", good), ("harbor", {**good, "npcs": []}), ("harbor", {**good, "npcs": {"老船家": good["npcs"]["keeper"]}}),
                 ("harbor", {**good, "npcs": {"keeper": []}}), ("harbor", {"npcs": {"keeper": {"name": "老船家"}}}), ("harbor", {}), ("harbor", with_npc(name=None)), ("harbor", with_npc(name="")), ("harbor", with_npc(name="字" * 41)), ("harbor", with_npc(spots=[])),
                 ("harbor", with_npc(spots={f"s{i}": "字" for i in range(32)})), ("harbor", with_npc(spots={f"s{i}": "字" for i in range(33)})), ("harbor", with_npc(spots={"x" * 41: "字"})), ("harbor", with_npc(spots={"": "字"})),
                 *(("harbor", {"areas": areas}) for areas in ({"quay": good}, {}, [], "quay", {"quay": []}, {"quay": good, "mill": good}, {"quay": good, "mill": {**good, "zone": "zone-b"}}, {"quay": good, "mill": {"zone": "zone-b"}},
                                                              {"碼頭": good}, {"quay": {"npcs": good["npcs"]}}, {"quay": {**good, "npcs": {"keeper": {"name": "老船家", "spots": {"board": ""}}}}})),
                 *(("harbor", with_npc(spots={"board": words})) for words in ("", " ", "字" * 60, "字" * 61, "e\u0301" * 60, "兩\n行", "a\u200bb", "a\u2028b", "全　形", 1, None, ["字"]))]
        for name, scene in cases:
            with self.subTest(name=name, scene=str(scene)[:90]):
                verdicts = []
                for refused, judge in ((ScenesError, lambda: load_scenes(self.scenes({"scenes": {name: scene}}))), (Refused, lambda: checked_spots(name, scene))):
                    try:
                        judge()
                        verdicts.append("taken")
                    except refused:
                        verdicts.append("refused")
                self.assertEqual(verdicts[0], verdicts[1])
        # Two areas of one zone, with spots or not: the page would not open. The server, which only looks at the spots, starts with it all the same
        for second in ({"zone": "zone-a"}, {"zone": " zone-a ", "npcs": {"smith": {"name": "鐵匠"}}}):
            twice = {"areas": {"quay": good, "mill": second}}
            load_scenes(self.scenes({"scenes": {"harbor": twice}}))
            with self.subTest(second), self.assertRaisesRegex(Refused, "the same zone"):
                checked_spots("harbor", twice)
        with self.assertRaisesRegex(Refused, "the same zone"):
            checked_spots("harbor", {"areas": {"quay": {"zone": "zone-a"}, "mill": {"zone": "zone-a"}}})

    def test_the_tool_and_the_server_read_the_same_bytes(self):
        """However the file was saved: both take it, or neither does, and the tool says what to do about it."""
        sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "clients" / "shell" / "tools"))
        from deploy_files import Refused, shell_files
        version = "0123456789abcdef"
        text = json.dumps({"scenes": {"harbor": {**SCENES["scenes"]["harbor"], "url": f"https://scenes.example/{version}/index.html", "reviewed": version}}}, ensure_ascii=False)
        path = self.base / "scenes.json"
        for name, raw, taken in (("as it is", text.encode(), True), ("lines of Windows", text.replace(", ", ",\r\n").encode(), True), ("a mark before it (BOM)", text.encode("utf-8-sig"), False), ("UTF-16", text.encode("utf-16"), False),
                                 ("Big5", text.encode("big5", "replace"), False), ("too large", text.encode() + b" " * 1024 * 1024, False), ("a list", b"[]", False), ("no scenes", b"{}", False), ("cut off", text.encode()[:-1], False)):
            path.write_bytes(raw)
            with self.subTest(name):
                verdicts = []
                for refused, judge in ((ScenesError, lambda: load_scenes(str(path))), (Refused, lambda: shell_files(path, "https://play.example.net"))):
                    try:
                        judge()
                        verdicts.append(True)
                    except refused:
                        verdicts.append(False)
                self.assertEqual(verdicts, [taken, taken])

    def test_the_example_of_the_page_can_be_read(self):
        example = Path(__file__).resolve().parents[3] / "clients" / "shell" / "scenes.example.json"
        scenes = load_scenes(str(example))
        self.assertTrue(all(staging_ok({"scene": name, "npcs": {code: spot for spot in spots}}) for name, parts in scenes.items() for scene in parts for code, (_, spots) in scene.npcs.items()))
        self.assertEqual({name: [scene.zone for scene in parts] for name, parts in scenes.items()}, {"harbor": ["zone-001"], "river": ["zone-002", "zone-003"]})


if __name__ == "__main__":
    unittest.main()
