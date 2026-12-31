#!/usr/bin/env python3
"""The play API's additions of 12/19 (PLAY_API_ADDITIONS §1, §2, §3, §5) and its operations: suggested actions (a
turn's `suggestions`, `/me.opening`), the travel gate (`/me.travel`, `POST /travel`), the built-in support (a persona
of the deployment, one player's data alone), readable announcements, `seed-server play admin`, and a
player's request to delete their data reaching the NPCs' memory.

    python server/seed-server/tests/test_play_additions.py
"""

from __future__ import annotations

import io
import json
import os
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import REPO, PlayCase, header, plan, scene  # noqa: E402

from theseed.llm.contracts import Capability  # noqa: E402
from theseed_server import play_admin  # noqa: E402
from theseed_server.app import main as server_main  # noqa: E402
from theseed.world import opening_text  # noqa: E402
from theseed_server.play import OPENING_INTRO_CHARS, SupportContext, SupportUnavailable, clean_suggestions  # noqa: E402
from theseed_server.play_support import ModelSupport, PersonaError, load_persona  # noqa: E402
from theseed_server.settings import PlaySupport  # noqa: E402

NPC = "npc-harbor-keeper"
EXAMPLE_PERSONA = REPO / "server" / "examples" / "support-persona.example.md"


def files_of(base: Path) -> bytes:
    return b"".join(p.read_bytes() for p in (base / "data").rglob("*") if p.is_file()
                    and not p.name.endswith(".lock"))      # (empty; on Windows nobody else reads one that is held)


# --------------------------------------------------------------------------- §1 suggested actions


class SuggestionTests(PlayCase):
    def test_a_committed_turn_carries_the_narrators_choices_as_suggestions(self):
        """§1: the narrator's structured choices of the same generation are the turn's `suggestions`, on the turn,
        the list and the committed event; a voided turn has none."""
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#look 看看")
        self.assertEqual(turn["suggestions"], ["往前走", "回頭"])
        listed = a.call("GET", "/play/v1/turns")[3]["items"][0]
        self.assertEqual(listed["suggestions"], ["往前走", "回頭"])
        _, _, events = self.events(a, f"/play/v1/turns/{turn['id']}/events")
        self.assertEqual(events[-1]["data"]["suggestions"], ["往前走", "回頭"])
        voided = self.play_turn(a, "#bad 讓潮鐘響")
        self.assertNotIn("suggestions", voided)

    def test_suggestions_are_filtered(self):
        """§1: a suggestion too long, with a control character, not text, or repeated is left out; at most 5; none left
        is []. Nobody's name is looked for in one (RFC-0003 §2.4)."""
        self.start()
        a = self.player("1001", "阿石")
        self.player("1002", "小滿")
        choices = [ "Ｘ" * 41, "敲\x07鐘", 7, "看看海", "看看海", "問船家", "回頭", "往北走", "往南走", "坐下"]
        self.assertEqual(clean_suggestions(choices), ["看看海", "問船家", "回頭", "往北走", "往南走"])
        self.assertEqual(clean_suggestions("not a list"), [])
        writer = dict(scene("潮水退了，石階露出一截。"), choices=["去找小滿問問", "沿著石階走"])
        self.model.scripts["#ebb"] = (plan("等潮水退"), writer)
        turn = self.play_turn(a, "#ebb 等潮水退，等小滿")
        self.assertEqual((turn["status"], turn["suggestions"]), ("committed", ["去找小滿問問", "沿著石階走"]))
        writer = dict(scene("潮水退了，你想起小滿說過的話。"), choices=["沿著石階走", "回頭"])
        self.model.scripts["#ebb2"] = (plan("等潮水退"), writer)
        turn = self.play_turn(a, "#ebb2 再等等小滿")
        self.assertEqual(turn["status"], "committed")


class OpeningTests(PlayCase):
    def test_the_opening_shows_until_the_zones_first_turn_and_again_after_a_travel(self):
        """§1: /me.opening (zone name, intro from the zone README, quest titles, suggestions) on a character's first
        zone until its first turn there is committed (a turn still running, or voided, leaves it shown); null after;
        again after a travel to a zone."""
        self.start()
        a = self.player("1001", "阿石")
        opening = a.call("GET", "/play/v1/me")[3]["me"]["opening"]
        self.assertEqual(set(opening), {"zone_name", "intro", "quests", "suggestions"})
        self.assertEqual(opening["zone_name"], "石燈港")
        self.assertEqual(opening["intro"], "港口的舊燈塔旁有一座半埋在石階下的工具間，裡面放著一只記著潮時刻度的銅盤。")
        self.assertEqual(opening["quests"], ["燈塔下的銅盤"])
        self.assertEqual(opening["suggestions"], ["打聽「燈塔下的銅盤」的事", "四處看看", "找附近的人說說話"])
        self.assertTrue(all(len(s) <= 40 for s in opening["suggestions"]) and len(opening["suggestions"]) <= 4)
        self.assertLessEqual(len(opening["intro"]), 600)
        self.assertEqual(self.model.calls, [])                   # the pack's data, no model
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        status, _, _, body = self.act(a, "#look 看看")
        self.assertTrue(started.wait(10))
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["opening"], opening)     # running: still shown
        release.set()
        self.assertEqual(self.wait_turn(a, body["turn"]["id"])["status"], "committed")
        self.assertIsNone(a.call("GET", "/play/v1/me")[3]["me"]["opening"])           # committed: over
        self.model.scripts["#gossip"] = (self.model.scripts["#look"][0], {"narration": "小滿在這裡。",
                                                                          "present": ["沒有這個人"], "dialogue": [],
                                                                          "choices": ["往前走", "回頭"]})
        me = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[3]["me"]
        self.assertEqual((me["opening"]["zone_name"], me["opening"]["quests"]), ("望潮集", ["潮時石的刻痕"]))
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["opening"], me["opening"])
        self.player("1002", "小滿")
        self.assertEqual(self.play_turn(a, "#gossip 打聽")["status"], "voided")        # a voided first turn
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["opening"], me["opening"])
        self.play_turn(a, "#look 看看潮時石")
        self.assertIsNone(a.call("GET", "/play/v1/me")[3]["me"]["opening"])

    def test_a_banner_with_a_link_at_the_top_is_not_the_intro(self):
        """A zone author's quotation with a link to a demo, above the description of the zone, is not what
        the opening card shows: the next quoted paragraph is the intro."""
        body = ("# 北岸：鹽倉與曬網場\n\n"
                "> 🎮 **公開展示（大家看到的版本）：https://example.test/demo/north-shore/**"
                "（這條分支合併後才會更新到公開展示）\n\n"
                "> 走出鹽倉，海風帶著魚腥味。\n\n這一段是作者的說明。\n")
        self.assertEqual(opening_text(body, OPENING_INTRO_CHARS), "走出鹽倉，海風帶著魚腥味。")

    def test_the_main_story_quest_is_offered_first(self):
        """A zone with five quests, the main story filed fourth, and the opening only offers its first
        two quest titles as suggestions. The main story is listed and offered first, the rest keep their order."""
        from types import SimpleNamespace
        from theseed_server.play import PlayService
        quests = [SimpleNamespace(meta={"title": "支線一"}, rules={}, flags=[], until_flags=(), during=()),
                  SimpleNamespace(meta={"title": "主線", "type": "main_story"}, rules={}, flags=[], until_flags=(), during=()),
                  SimpleNamespace(meta={"title": "支線二"}, rules={}, flags=[], until_flags=(), during=())]
        zone = SimpleNamespace(quests=quests, name="測試區", readme_meta={}, readme_body="", world={})
        opening = PlayService._opening_of(SimpleNamespace(zones={"z": zone}, _intros={"z": ""}), "z")
        self.assertEqual(opening["quests"], ["主線", "支線一", "支線二"])
        self.assertEqual(opening["suggestions"][0], "打聽「主線」的事")


# --------------------------------------------------------------------------- §2 travel


class TravelTests(PlayCase):
    def test_the_gate_lists_where_one_has_been_and_the_next_zone(self):
        """§2: destinations = the zones visited ∪ the first zone after the furthest visited (zone order), without the
        one the player is in; a move is no turn and goes through no model."""
        self.start()
        a = self.player("1001", "阿石")
        travel = a.call("GET", "/play/v1/me")[3]["me"]["travel"]
        self.assertEqual(travel, {"current": "zone-a",
                                  "destinations": [{"zone_id": "zone-b", "name": "望潮集", "visited": False}]})
        status, got, _, body = a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.assertEqual(status, 200)
        me = body["me"]
        self.assertEqual((me["location"]["zone"], me["travel"]),
                         ("zone-b", {"current": "zone-b",
                                     "destinations": [{"zone_id": "zone-a", "name": "石燈港", "visited": True}]}))
        self.assertEqual(self.service.world.players[a.player_id].zone_id, "zone-b")
        self.assertEqual(self.model.calls, [])
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])        # no turn
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)

    def test_travel_refusals(self):
        """§2: 422 invalid_destination outside the list (and the current zone, and an unknown zone); 409
        turn_in_progress during a turn; CSRF like every POST; 400 for a body that is not {zone_id}."""
        self.start()
        a = self.player("1001", "阿石")
        for zone in ("zone-a", "zone-z", "../zone-b"):
            with self.subTest(zone=zone):
                self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": zone}), 422, "invalid_destination")
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone": "zone-b"}), 400, "bad_request")
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}, csrf=False), 403, "csrf_failed")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        error = self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 409, "turn_in_progress")
        self.assertEqual(error["details"], {"turn_id": turn_id})
        release.set()
        self.wait_turn(a, turn_id)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.assertEqual(self.login("1002").call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 409)

    def test_a_turn_cannot_slip_in_while_a_travel_holds_the_player(self):
        """A travel holds the player while the world moves them: a turn sent meanwhile is 503 server_busy, never
        queued in the zone they are leaving."""
        self.start()
        a = self.player("1001", "阿石")
        world = self.service.world
        real = world.enter
        inside = threading.Event()
        go = threading.Event()

        def slow_enter(pid, zone, **how):
            inside.set()
            go.wait(5)
            return real(pid, zone, **how)
        world.enter = slow_enter
        thread = threading.Thread(target=lambda: a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}))
        thread.start()
        self.assertTrue(inside.wait(5))
        self.assert_error(self.act(a, "#look 看看"), 503, "server_busy")
        go.set()
        thread.join(5)
        world.enter = real
        self.assertEqual(self.play_turn(a, "#look 看看潮時石")["status"], "committed")


# --------------------------------------------------------------------------- §3 support


class SupportModel:
    """A text model for support: answers with what `reply` says (a function of the messages), records the calls."""

    def __init__(self, reply):
        self.reply = reply
        self.calls = []

    def capabilities(self):
        return Capability(configured=True)

    def chat_json(self, messages, schema, name, temperature=None):
        self.calls.append((messages, schema, name))
        return self.reply(messages)


class BuiltInSupportTests(PlayCase):
    def persona(self, text="你是測試用的嚮導。"):
        secrets_dir = self.base / "data" / "secrets"
        secrets_dir.mkdir(parents=True, exist_ok=True)
        os.chmod(secrets_dir, 0o700)
        path = secrets_dir / "support-persona.md"
        path.write_text(text, encoding="utf-8")
        os.chmod(path, 0o600)
        return "support-persona.md"

    def test_support_answers_from_the_persona_and_this_players_data_alone(self):
        """§3: the built-in support: the model's input is the persona, this player's SupportContext and their own
        earlier conversation; one call per message."""
        self.start()                                              # makes <data>
        self.stopper()
        name = self.persona()
        model = SupportModel(lambda messages: {"reply": "試試看「四處看看」。"})
        data = _data(self.base)
        self.support = ModelSupport(model, load_persona(data, name))
        data.close()
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(b, "#secret 我告訴船家：鑰匙藏在第三塊石板下")
        first = a.call("POST", "/play/v1/support/messages",
                       {"client_message_id": str(uuid.uuid4()), "text": "我不知道要做什麼"})[3]["message"]["id"]
        self.assertEqual(self.wait_message(a, first)["reply"], "試試看「四處看看」。")
        second = a.call("POST", "/play/v1/support/messages",
                        {"client_message_id": str(uuid.uuid4()), "text": "還有呢"})[3]["message"]["id"]
        self.wait_message(a, second)
        messages, schema, call_name = model.calls[-1]
        self.assertEqual(call_name, "support_reply")
        self.assertEqual(schema["required"], ["reply"])
        self.assertTrue(messages[0]["content"].startswith("你是測試用的嚮導。"))
        sent = json.dumps(messages, ensure_ascii=False)
        self.assertIn("我不知道要做什麼", sent)                     # their own earlier message
        self.assertIn("阿石", sent)
        for other in ("小滿", "鑰匙", "第三塊", b.player_id):
            self.assertNotIn(other, sent)
        # a reply naming another player is given as it is: masked, it would tell that there is one (RFC-0004 §2.11)
        model.reply = lambda messages: {"reply": "小滿剛剛也問過。"}
        third = a.call("POST", "/play/v1/support/messages",
                       {"client_message_id": str(uuid.uuid4()), "text": "有人來過嗎"})[3]["message"]["id"]
        item = self.wait_message(a, third)
        self.assertEqual((item["status"], item["reply"], item["error"]), ("answered", "小滿剛剛也問過。", None))

    def test_model_support_budget_includes_escaping_and_retry(self):
        replies = iter([{}, {"reply": "ok"}])
        model = SupportModel(lambda messages: next(replies))
        support = ModelSupport(model, "x" * 65536)
        pairs = tuple({"text": str(n), "reply": str(n) + "海" * 1998} for n in range(20))
        turns = tuple({"narration": "海" * 16000} for _ in range(20))
        context = SupportContext({"hp": 5}, {}, ('"' * 6000,), turns, pairs)
        self.assertEqual(support.answer({}, "現在呢？", context), ["ok"])
        self.assertEqual(len(model.calls), 2)
        for messages, _, _ in model.calls:
            self.assertLessEqual(len(json.dumps(messages, ensure_ascii=False).encode()), 128 * 1024)
            self.assertEqual(messages[-1]["content"], "現在呢？")
            facts = json.loads(messages[1]["content"].split("\n", 1)[1])
            self.assertEqual(facts["狀態"], context.me)
            self.assertEqual(facts["最近的回合"], [])
            history = messages[2:-1]
            self.assertTrue(history)
            self.assertEqual(len(history) % 2, 0)
            expected = pairs[-(len(history) // 2):]
            self.assertEqual([m["content"] for m in history[::2]], [q["text"] for q in expected])
            self.assertEqual([json.loads(m["content"])["reply"] for m in history[1::2]],
                             [q["reply"] for q in expected])

    def test_model_support_budget_keeps_short_facts_or_refuses_before_calling(self):
        model = SupportModel(lambda messages: {"reply": "ok"})
        support = ModelSupport(model, "guide")
        ctx = SupportContext(None, {}, ("a", "b"), ({"seq": 1}, {"seq": 2}))
        facts = json.loads(support.messages({}, "?", ctx)[1]["content"].split("\n", 1)[1])
        self.assertEqual((facts["公告"], facts["最近的回合"]), (list(ctx.announcements), list(ctx.turns)))
        with self.assertRaises(SupportUnavailable):
            support.answer({}, "?", SupportContext({"x": "海" * 50000}, {}, (), ()))
        self.assertEqual(model.calls, [])

    def test_model_support_retries_a_bad_answer_once_and_cuts_a_long_reply(self):
        context = SupportContext(None, {}, (), (), ())
        model = SupportModel(lambda messages: {"nope": 1})
        support = ModelSupport(model, "嚮導")
        with self.assertRaises(Exception):
            support.answer({}, "嗨", context)
        self.assertEqual(len(model.calls), 2)
        self.start()
        self.service.support = ModelSupport(SupportModel(lambda m: {"reply": "長" * 5000}), "嚮導")
        a = self.login("1001")
        mid = a.call("POST", "/play/v1/support/messages",
                     {"client_message_id": str(uuid.uuid4()), "text": "說長一點"})[3]["message"]["id"]
        self.assertEqual(len(self.wait_message(a, mid)["reply"]), 2000)

    def test_the_persona_is_the_deployments_and_must_be_private(self):
        """§3: persona_file below <data>/secrets/ (private) or an absolute private path; not private, missing, empty,
        or a path out of secrets/ is refused at start; no persona or no model: 503 support_unavailable. The repository
        holds a neutral example only."""
        self.start()
        self.stopper()
        data = _data(self.base)
        name = self.persona()
        self.assertEqual(load_persona(data, name), "你是測試用的嚮導。")
        for bad in ("../token", "missing.md", "", "a\\b"):
            with self.subTest(bad=bad), self.assertRaises(PersonaError):
                load_persona(data, bad)
        absolute = self.base / "persona.md"
        absolute.write_text("外部人格", encoding="utf-8")
        os.chmod(absolute, 0o644)
        if os.name == "posix":
            with self.assertRaises(PersonaError):
                load_persona(data, str(absolute))
        os.chmod(absolute, 0o600)
        if os.name == "posix":
            self.assertEqual(load_persona(data, str(absolute)), "外部人格")
        else:                                                   # whose an absolute path is cannot be told here: refused
            with self.assertRaises(PersonaError):
                load_persona(data, str(absolute))
        (self.base / "data" / "secrets" / name).write_text("   ", encoding="utf-8")
        with self.assertRaises(PersonaError):
            load_persona(data, name)
        data.close()
        example = EXAMPLE_PERSONA.read_text("utf-8")
        self.assertIn("neutral example", example)

    def test_open_play_builds_support_from_the_settings(self):
        from theseed_server.app import App, open_play          # noqa: F401 - what a deployment runs
        self.start()
        self.stopper()
        name = self.persona()
        settings = self.settings(support=PlaySupport(persona_file=name))
        from theseed_server.app import start as server_start
        for models, offered in ((self.model, True), (None, False)):
            with self.subTest(models=models is not None):
                server, app, _ = server_start(settings, log=io.StringIO(),
                                              play={"discord": self.discord, "models": models, "now": self.now,
                                                    "background": False})
                try:
                    self.assertEqual(app.play.support is not None, offered)
                finally:
                    server.server_close()
                    app.close()


def _data(base: Path):
    from theseed.fs import SaveRoot
    return SaveRoot.open(base / "data", create=False)


# --------------------------------------------------------------------------- operations


class AdminTests(PlayCase):
    def run_cli(self, *argv, wait="10"):
        out, err = io.StringIO(), io.StringIO()
        result = {}

        def run():
            result["code"] = play_admin.main(["--data", str(self.base / "data"), "--wait", wait, *argv], out, err)
        thread = threading.Thread(target=run)
        thread.start()
        deadline = time.monotonic() + 15
        while thread.is_alive() and time.monotonic() < deadline:
            self.service.inbox.run(self.service)                  # what the server's tick does every second
            time.sleep(0.05)
        thread.join(5)
        return result.get("code"), out.getvalue(), err.getvalue()

    def test_many_commands_do_not_prevent_a_start(self):
        from theseed.fs import SaveRoot
        for place in (play_admin.INBOX, play_admin.DONE):
            with self.subTest(place=place), SaveRoot.open(self.base / place, create=True) as root:
                folder = root.path / place
                folder.mkdir(parents=True)
                for n in range(4097):
                    path = folder / f"1800000000000-{n:08x}.json"
                    path.write_bytes(b'{"command":"pause"}')
                    os.utime(path, (1, 1))
                inbox = play_admin.Inbox(root)
                inbox.run(mock.Mock(closing=False), waiting_apart=False)
                if place == play_admin.INBOX:
                    self.assertEqual(len(inbox.earlier), 4097 - play_admin.MAX_COMMANDS)
                    self.assertIn(path.name, inbox.earlier)
                else:
                    self.assertFalse(list(folder.iterdir()))

    def test_every_command_through_the_cli(self):
        """`seed-server play admin`: each command is carried out by the running server and answered; a refusal says
        why (exit 1); a player is named by id, discord:<id> or name:<character name>."""
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#lit 點燈")
        code, out, _ = self.run_cli("players")
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["players"][0]["character"], "阿石")
        code, out, _ = self.run_cli("notice", "今晚十點維護")
        self.assertEqual(code, 0)
        items = a.call("GET", "/play/v1/announcements")[3]["items"]
        self.assertEqual((items[-1]["kind"], items[-1]["text"]), ("notice", "今晚十點維護"))
        self.assertEqual(self.run_cli("pause")[0], 0)
        self.assert_error(self.act(a, "#look 看看"), 503, "world_paused")
        self.restart()                                            # the pause outlives a restart
        self.assert_error(self.act(a, "#look 看看"), 503, "world_paused")
        self.assertEqual(self.run_cli("resume")[0], 0)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.assertEqual(self.run_cli("move", "name:阿石", "zone-b")[0], 0)
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["location"]["zone"], "zone-b")
        code, _, err = self.run_cli("move", "discord:1001", "zone-q")
        self.assertEqual((code, "invalid_destination" in err), (1, True))
        code, _, err = self.run_cli("reset", "name:無此人")
        self.assertEqual((code, "no such player" in err), (1, True))
        code, out, _ = self.run_cli("revoke-sessions", "discord:1001")
        self.assertEqual((code, json.loads(out)["sessions"]), (0, 1))
        self.assert_error(a.call("GET", "/play/v1/me"), 401, "unauthenticated")
        a = self.login("1001")
        code, out, _ = self.run_cli("delete-actions", a.player_id)
        self.assertEqual(code, 0)
        self.assertEqual(json.loads(out)["turns"], 2)
        self.assertEqual(self.run_cli("reset", a.player_id)[0], 0)
        self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)

    def test_a_command_left_while_no_server_runs_is_carried_out_at_its_start(self):
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        out, err = io.StringIO(), io.StringIO()
        code = play_admin.main(["--data", str(self.base / "data"), "notice", "伺服器回來了"], out, err)
        self.assertEqual(code, 3)
        self.assertIn("no server is running", out.getvalue())
        self.start()
        items = a.call("GET", "/play/v1/announcements")[3]["items"]
        self.assertEqual(items[-1]["text"], "伺服器回來了")
        self.assertEqual(list((self.base / "data" / "play" / "admin" / "inbox").iterdir()), [])

    def test_the_wait_is_a_finite_number_of_seconds(self):
        """`--wait` is a number of seconds, 0 or more: an infinity (which never stops waiting), nan and a negative
        number are usage errors (exit 2) before the data directory is looked at, and nothing is left in the inbox."""
        data = self.base / "data"
        (data / "play").mkdir(parents=True)
        for wait in ("inf", "nan", "-inf", "-1"):
            with self.subTest(wait=wait):
                out, err = io.StringIO(), io.StringIO()
                code = play_admin.main(["--data", str(data), f"--wait={wait}", "players"], out, err)
                self.assertEqual(code, 2)
                self.assertIn("--wait", err.getvalue())
                self.assertEqual(list((data / "play").iterdir()), [])

    def cli(self, *argv) -> tuple[int, str, str]:
        """The command line with nobody there to answer it."""
        out, err = io.StringIO(), io.StringIO()
        return play_admin.main(["--data", str(self.base / "data"), "--wait", "0", *argv], out, err), out.getvalue(), err.getvalue()

    def test_a_removal_is_not_left_for_a_start_unless_it_is_said(self):
        """With no server running a reset or a deletion would be done whenever one starts next, to whoever plays there then:
        it is refused, and nothing is left; `--when-started` is how to mean it."""
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        inbox = self.base / "data" / "play" / "admin" / "inbox"
        for command in ("reset", "delete-actions"):
            code, out, err = self.cli(command, a.player_id)
            self.assertEqual((code, out), (1, ""))
            self.assertIn("no server is running", err)
            self.assertIn("--when-started", err)
        self.assertEqual(list(inbox.glob("*")) if inbox.exists() else [], [])
        self.assertEqual(self.cli("notice", "其他指令照舊留著")[0], 0)
        self.start()
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)
        self.stopper()
        code, out, _ = self.cli("reset", "--when-started", a.player_id)
        self.assertEqual(code, 0)
        self.assertIn("carried out when the server starts", out)
        self.start()
        self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
        self.assertEqual(self.run_cli("delete-actions", a.player_id)[0], 0)        # with one running it is as ever

    def test_a_removal_given_to_a_server_that_is_stopping_is_taken_back(self):
        """It holds the directory still and takes no command any more. Whether it lets go before the command line looks
        again or only after its wait, the operator is told what is so: nothing was done, and nothing is left."""
        self.start()
        a = self.player("1001", "阿石")
        inbox = self.base / "data" / "play" / "admin" / "inbox"
        for running, wait in (([True, False], "60"), ([True, True], "0.3")):      # as the lock is looked at before the command is left, and after
            began = time.monotonic()
            with self.subTest(running), mock.patch.object(play_admin, "server_running", side_effect=lambda root, seen=list(running): seen.pop(0)):
                out, err = io.StringIO(), io.StringIO()
                code = play_admin.main(["--data", str(self.base / "data"), "--wait", wait, "reset", a.player_id], out, err)
                self.assertEqual((code, out.getvalue()), (1, ""))
                self.assertLess(time.monotonic() - began, 10)                    # (at once, when the server is seen to be gone)
                self.assertIn("nothing was done", err.getvalue())
                self.assertEqual(list(inbox.glob("*")), [])
        # one it had taken by then: nobody can say yet
        real = play_admin.SaveRoot.remove
        gone = lambda root, rel: False if str(rel).startswith(play_admin.INBOX) else real(root, rel)      # noqa: E731
        with mock.patch.object(play_admin.SaveRoot, "remove", gone):
            out, err = io.StringIO(), io.StringIO()
            self.assertEqual(play_admin.main(["--data", str(self.base / "data"), "--wait", "0.3", "reset", a.player_id], out, err), 3)
            self.assertIn("not known", err.getvalue())
            self.assertNotIn("is carried out when", err.getvalue())
        for path in inbox.glob("*"):
            path.unlink()
        code, out, _ = self.cli("reset", a.player_id)                 # (--wait 0: it promises no more than it knows)
        self.assertEqual(code, 0)
        self.assertIn("should it stop before that, nothing is done", out)

    def test_the_help_of_a_reset_says_what_it_leaves(self):
        import contextlib
        out = io.StringIO()
        with contextlib.redirect_stdout(out):
            play_admin.main(["--data", "x", "reset", "--help"])
        self.assertRegex(" ".join(out.getvalue().split()), "support conversation stays.*delete-actions first")
        self.assertRegex(" ".join(play_admin.__doc__.split()), "not their support conversation: delete-actions first")

    def test_the_help_says_every_command(self):
        out = io.StringIO()
        parser = play_admin.build_parser()
        parser.print_help(out)
        for name in play_admin.COMMANDS:
            self.assertIn(name, out.getvalue())
        for name in ("reset", "delete-actions"):
            sub = io.StringIO()
            try:
                import contextlib
                with contextlib.redirect_stdout(sub):
                    play_admin.main(["--data", "x", name, "--help"])
            except SystemExit:
                pass
            self.assertIn("p_<id>, discord:<user id> or name:<character name>", sub.getvalue())
        self.assertEqual(server_main(["play", "admin", "--data", str(self.base / "nope"), "pause"]), 2)

    def test_unknown_or_bad_commands_are_refused_in_their_answer(self):
        self.start()
        with self.assertRaises(ValueError):
            play_admin.execute(self.service, {"command": "explode"})
        with self.assertRaises(ValueError):
            play_admin.execute(self.service, {"command": "notice"})
        inbox = self.base / "data" / "play" / "admin" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000):013d}-0000abcd.json"
        (inbox / name).write_text("not json", encoding="utf-8")
        self.service.inbox.run(self.service)
        done = json.loads((self.base / "data" / "play" / "admin" / "done" / name).read_text())
        self.assertFalse(done["ok"])

    def test_an_unmovable_head_blocks_the_queue_and_names_the_file_once(self):
        self.start()
        inbox = self.base / "data" / "play" / "admin" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        names = ["1800000000000-0000000a.json", "1800000000000-0000000b.json"]
        for name in names:
            (inbox / name).write_text('{"command":"pause"}', encoding="utf-8")
        real = play_admin.os.replace

        def busy(*args, **kw):
            if Path(args[0]).name == names[0]:
                raise PermissionError("busy")
            return real(*args, **kw)

        with mock.patch.object(play_admin.os, "replace", busy):
            for _ in range(2):
                self.service.inbox.run(self.service)
        self.assertFalse(self.service.paused)
        self.assertEqual(sorted(p.name for p in inbox.iterdir()), names)
        self.assertEqual(self.log.getvalue().count(names[0]), 1)
        self.assertIn("queue blocked", self.log.getvalue())
        self.service.inbox.run(self.service)
        self.assertTrue(self.service.paused)
        self.assertFalse(list(inbox.glob("*.json")))

    def test_a_command_taken_back_in_the_very_moment_is_passed_over_without_a_word(self):
        self.start()
        inbox = self.base / "data" / "play" / "admin" / "inbox"
        inbox.mkdir(parents=True, exist_ok=True)
        now = int(time.time() * 1000)
        names = [f"{now:013d}-0000000a.json", f"{now:013d}-0000000b.json"]
        for name in names:
            (inbox / name).write_text('{"command": "pause"}', encoding="utf-8")
        real = play_admin.os.replace

        def replace(source, target, **more):
            if str(source).endswith(names[0]):
                os.unlink(source)
            return real(source, target, **more)
        with mock.patch.object(play_admin.os, "replace", replace):
            self.service.inbox.run(self.service)
        self.assertTrue(self.service.paused)                             # the one after it in the same round
        self.assertNotIn("could not be taken", self.log.getvalue())

    def test_an_answer_is_kept_a_day_from_when_it_was_written(self):
        """A command that waited for days in the inbox of a stopped server is answered, and its answer stays to be read."""
        self.start()
        admin = self.base / "data" / "play" / "admin"
        (admin / "inbox").mkdir(parents=True, exist_ok=True)
        name = f"{int((time.time() - 9 * 86400) * 1000):013d}-0000abcd.json"
        (admin / "inbox" / name).write_text('{"command": "pause"}', encoding="utf-8")
        self.service.inbox.run(self.service)
        self.service.inbox.run(self.service)
        self.assertEqual(json.loads((admin / "done" / name).read_text("utf-8")), {"ok": True, "result": {"paused": True}})
        old = time.time() - play_admin.DONE_SECONDS - 5
        os.utime(admin / "done" / name, (old, old))
        self.service.inbox.run(self.service)
        self.assertEqual(list((admin / "done").iterdir()), [])

    def test_a_pause_or_a_revocation_that_cannot_be_written_did_not_happen(self):
        self.start()
        a = self.player("1001", "阿石")
        with mock.patch.object(self.service.files, "write", side_effect=OSError("disk full")):
            with self.assertRaises(OSError):
                self.service.pause()
            with self.assertRaises(OSError):
                self.service.revoke_sessions(a.player_id)
        self.assertIs(self.service.paused, False)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.service.pause()
        with mock.patch.object(self.service.files, "write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.service.pause(False)
        self.assert_error(self.act(a, "#look 看看"), 503, "world_paused")


class BoundCommandTests(PlayCase):
    """A command that says for which start of a server, until when and for which character it was given (`only`): when any
    of them is another by the time it would be begun, nothing is done and the answer says which."""

    def setUp(self):
        super().setUp()
        self.start()
        self.a = self.player("1001", "阿石")
        self.admin = self.base / "data" / "play" / "admin"

    def start_name(self) -> str:
        return json.loads((self.admin / "server.json").read_text("utf-8"))["server"]

    def mark(self) -> str:
        return play_admin.character_mark(self.a.player_id, self.service.players[self.a.player_id])

    def bound(self, **changed) -> dict:
        only = {"server": self.start_name(), "until": self.now() + 60, "character": self.mark(), **changed}
        return {k: v for k, v in only.items() if v is not None}

    def leave(self, **command) -> str:
        (self.admin / "inbox").mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000):013d}-{uuid.uuid4().hex[:8]}.json"
        (self.admin / "inbox" / name).write_text(json.dumps(command), "utf-8")
        return name

    def answer(self, name: str, wait: float = 15.0) -> dict:
        path, deadline = self.admin / "done" / name, time.monotonic() + wait
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return json.loads(path.read_text("utf-8"))

    def test_each_start_has_a_name_of_its_own_and_a_stopped_server_has_none(self):
        first = self.start_name()
        self.assertRegex(first, r"\A[0-9a-f]{32}\Z")
        self.service.inbox.run(self.service)
        self.assertEqual(self.start_name(), first)
        self.stopper()
        self.assertFalse((self.admin / "server.json").exists())
        self.start()
        self.assertNotEqual(self.start_name(), first)

    def test_a_removal_for_another_start_another_time_or_another_character_is_none(self):
        self.play_turn(self.a, "#look 看看")
        whose = {"player": self.a.player_id}
        for changed, code in (({"server": "0" * 32}, "server_restarted"), ({"until": self.now() - 1}, "expired"),
                              ({"until": self.now() + 7 * 86400}, "expired"), ({"character": "0" * 32}, "character_changed"),
                              ({"moon": "full"}, "not_understood"), ({"until": "soon"}, "not_understood"),
                              ({"server": 5}, "not_understood"), ({"character": ["x"]}, "not_understood")):
            for command in ("reset", "delete-actions"):
                name = self.leave(command=command, **whose, only=self.bound(**changed))
                self.service.inbox.run(self.service)
                got = self.answer(name)
                self.assertEqual((got["ok"], got["error"].split(":")[0]), (False, code), (command, changed))
        self.assertNotIn("bound", got)                 # (a refusal says why itself)
        for only in ([], {}, "x", None):
            name = self.leave(command="reset", **whose, only=only)
            self.service.inbox.run(self.service)
            self.assertEqual(self.answer(name)["error"].split(":")[0], "not_understood", only)
        self.assertEqual(self.a.call("GET", "/play/v1/me")[0], 200)
        self.assertEqual(len(self.a.call("GET", "/play/v1/turns")[3]["items"]), 1)
        self.assertEqual((self.service.busy, self.service.deleting), (set(), set()))
        name = self.leave(command="reset", **whose, only=self.bound())
        self.service.inbox.run(self.service)
        self.assertEqual((self.answer(name)["ok"], self.answer(name)["bound"]), (True, True))    # what it was given for was looked at
        self.assert_error(self.a.call("GET", "/play/v1/me"), 404, "no_character")

    def test_one_left_for_the_server_before_is_not_carried_out_at_the_next_start(self):
        only = self.bound()
        self.stopper()
        names = [self.leave(command=c, player=self.a.player_id, only=only) for c in ("reset", "delete-actions")]
        self.start()
        self.assertEqual([self.answer(n)["error"].split(":")[0] for n in names], ["server_restarted"] * 2)
        self.assertEqual(self.a.call("GET", "/play/v1/me")[0], 200)

    def test_a_removal_that_says_nothing_is_not_carried_out_by_a_start(self):
        """Left by a program of before, or by a command line whose server stopped before it took it: nobody knows for whom it
        was meant by now. Refused, and the answer says how to mean it."""
        self.stopper()
        whose = {"player": self.a.player_id}
        left = [self.leave(command=c, **whose, **more) for c in ("reset", "delete-actions")
                for more in ({}, {"only": {"character": self.mark()}}, {"when_started": "yes"})]
        notice = self.leave(command="notice", text="照舊執行")
        self.start()
        for name in left:
            got = self.answer(name)
            self.assertEqual((got["ok"], got["error"].split(":")[0]), (False, "left_over"))
            self.assertIn("--when-started", got["error"])
        self.assertTrue(self.answer(notice)["ok"])
        self.assertEqual(self.a.call("GET", "/play/v1/me")[0], 200)
        self.stopper()
        name = self.leave(command="reset", **whose, when_started=True)
        self.start()
        self.assertTrue(self.answer(name)["ok"])

    def test_what_was_there_before_the_start_stays_that_however_late_it_is_reached(self):
        """More of them than one round takes, or a directory that cannot be listed, or a file that cannot be taken, at the
        moment of the start: a removal among them is refused in the round that comes to it, and the log says which it was."""
        whose = {"player": self.a.player_id}
        from theseed.fs import SaveRoot
        real_list, real_move = SaveRoot.listdir, play_admin.os.replace
        for trouble in ("many", "no list", "not taken"):
            with self.subTest(trouble):
                self.stopper()
                for n in range(play_admin.MAX_COMMANDS if trouble == "many" else 1):
                    self.leave(command="players")
                time.sleep(0.002)                      # (their names go by the time: these come last)
                left = [self.leave(command=c, **whose) for c in ("reset", "delete-actions")]
                broken = {"on": trouble != "many"}

                def listdir(root, rel=".", **more):
                    if broken["on"] and trouble == "no list" and str(rel) == play_admin.INBOX:
                        raise OSError(5, "I/O")
                    return real_list(root, rel, **more)

                def move(source, target, **more):
                    if broken["on"] and trouble == "not taken" and "inbox" in str(source):
                        raise OSError(5, "I/O")
                    return real_move(source, target, **more)
                with mock.patch.object(SaveRoot, "listdir", listdir), mock.patch.object(play_admin.os, "replace", move):
                    self.start()
                    self.assertEqual([n for n in left if (self.admin / "done" / n).exists()], [])
                    broken["on"] = False
                    later = self.leave(command="revoke-sessions", **whose)      # (given to this start: as ever)
                    for _ in range(3):
                        self.service.inbox.run(self.service)
                for name, command in zip(left, ("reset", "delete-actions")):
                    self.assertEqual(self.answer(name)["error"].split(":")[0], "left_over")
                    self.assertRegex(self.log.getvalue(), f"refused: {command} \\({name}\\) was left before this start")
                self.assertTrue(self.answer(later)["ok"])
                self.assertNotIn(self.a.player_id, self.log.getvalue())
                self.a = self.login("1001")
                self.assertEqual(self.a.call("GET", "/play/v1/me")[0], 200)

    def test_a_character_made_anew_with_the_same_name_is_another(self):
        was = self.bound()
        self.service.reset_character(self.a.player_id)
        none = self.bound()
        self.assertEqual(self.a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assertEqual(len({was["character"], none["character"], self.mark()}), 3)
        for only in (was, none):                       # one confirmed for the first, one while there was none
            for command, more in (("reset", {}), ("delete-actions", {}), ("move", {"zone": "zone-b"})):
                name = self.leave(command=command, player=self.a.player_id, **more, only=only)
                self.service.inbox.run(self.service)
                self.assertEqual(self.answer(name)["error"].split(":")[0], "character_changed", command)
        me = self.a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual((me["character"]["name"], me["location"]["zone"]), ("阿石", "zone-a"))

    def test_one_that_waited_behind_another_is_judged_when_it_is_begun(self):
        """Taken in time, it waits for a turn's end behind another reset; by then its time is over and the character is gone."""
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.act(self.a, "#look 看看")
        self.assertTrue(started.wait(10))
        first = self.leave(command="reset", player=self.a.player_id, only=self.bound())
        self.service.inbox.run(self.service)
        deadline = time.monotonic() + 10               # (a thread of its own begins it: the clock may not go on before that)
        while self.a.player_id not in self.service.busy and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertIn(self.a.player_id, self.service.busy)
        second = self.leave(command="delete-actions", player=self.a.player_id, only=self.bound())
        third = self.leave(command="delete-actions", player=self.a.player_id, only=self.bound(character=None))
        self.service.inbox.run(self.service)
        self.clock[0] += 61                            # (the first was begun in time: it waits for the turn alone)
        release.set()
        self.assertTrue(self.answer(first)["ok"])
        self.assertEqual([self.answer(n)["error"].split(":")[0] for n in (second, third)], ["expired"] * 2)

    def test_one_without_it_is_carried_out_as_ever(self):
        name = self.leave(command="reset", player=self.a.player_id)
        self.service.inbox.run(self.service)
        self.assertEqual((self.answer(name)["ok"], "bound" in self.answer(name)), (True, False))

    def test_a_server_that_cannot_say_its_name_serves_and_says_it_later(self):
        self.stopper()
        real = play_admin.SaveRoot.write_atomic

        def write(root, rel, data):
            if str(rel).endswith("server.json"):
                raise OSError("disk full")
            return real(root, rel, data)
        with mock.patch.object(play_admin.SaveRoot, "write_atomic", write):
            self.start()
            self.assertFalse((self.admin / "server.json").exists())
            self.assertIn("could not be written: OSError", self.log.getvalue())
        self.service.inbox.run(self.service)
        self.assertEqual(self.start_name(), self.service.inbox.server)


class NoticeTests(PlayCase):
    def test_a_notice_that_cannot_be_written_did_not_happen(self):
        """The players do not read what a restart would take back, and the operator is not told that it was done."""
        self.start()
        a = self.player("1001", "阿石")
        self.service.post_notice("寫得進去的")
        read = lambda: [i["text"] for i in a.call("GET", "/play/v1/announcements")[3]["items"]]      # noqa: E731
        with mock.patch.object(self.service.files, "write", side_effect=OSError("disk full")), self.assertRaises(OSError):
            self.service.post_notice("寫不進去的")
        self.assertEqual(read(), ["寫得進去的"])
        self.service.post_notice("後來的")
        self.assertEqual(read(), ["寫得進去的", "後來的"])
        self.restart()
        self.assertEqual(read(), ["寫得進去的", "後來的"])
        self.assertEqual(len({i["id"] for i in self.service.announcements["items"]}), 2)


class DataDeletionTests(PlayCase):
    def test_deleting_a_players_data_takes_their_npc_memories_too(self):
        """A player's request to delete their data: their turn records, support conversation, dialogue history, and
        every NPC memory recorded for them go; nothing of what they said is left in any file of the data directory,
        also after a restart; another player's memories stay; their flags stay."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(a, "#secret 我告訴船家：鑰匙藏在第三塊石板下")["status"], "committed")
        self.model.scripts["#tell"] = (plan("向船家說起燈塔", ["老船家"], []),
                                       scene("你跟船家說燈塔的燈芯是銀杏木做的，他眯起眼睛笑了。", ["老船家"],
                                             [("老船家", "銀杏木燒起來有股苦味。")]))
        self.assertEqual(self.play_turn(b, "#tell 我說燈芯是銀杏木")["status"], "committed")
        self.assertEqual(self.play_turn(a, "#lit 點燈")["status"], "committed")
        self.assertIn("第三塊".encode(), files_of(self.base))
        result = self.service.delete_actions(a.player_id)
        self.assertEqual(result["turns"], 2)
        self.assertGreater(result["memories"], 0)
        self.restart()
        everything = files_of(self.base)
        self.assertNotIn("第三塊".encode(), everything)
        self.assertNotIn("鑰匙".encode(), everything)
        self.assertIn("銀杏木".encode(), everything)               # B's memories stay
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_deleting_takes_the_backups_and_leftovers_of_consolidations_too(self):
        """RFC-0004 §5: after a consolidation (whose backup quotes A) and a write that stopped, the deletion leaves
        nothing A said in any file, whatever its name; B's group is not changed."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(a, "#secret 我告訴船家：鑰匙藏在第三塊石板下")["status"], "committed")
        self.assertEqual(self.play_turn(a, "#secret 我告訴船家：鑰匙藏在第三塊石板下")["status"], "committed")
        self.assertEqual(self.play_turn(b, "#secret 我問船家潮水的事")["status"], "committed")
        self.service.world.memory.consolidate(NPC, now_minute=self.service.world.layer.minute)
        groups = self.base / "data" / "play" / "world" / "memory" / NPC / "players"
        mine, other = groups / a.player_id.lower(), groups / b.player_id.lower()
        self.assertIn("第三塊", (mine / "consolidation.md").read_text(encoding="utf-8"))
        (mine / ".seed-save-0123456789ab.tmp").write_text("鑰匙藏在第三塊石板下", encoding="utf-8")
        kept = {p.name: p.read_bytes() for p in other.iterdir()}
        self.assertGreater(self.service.delete_actions(a.player_id)["memories"], 0)
        memory = self.base / "data" / "play" / "world" / "memory"
        for path in memory.rglob("*"):
            if path.is_file() and other not in path.parents:                 # B's turn has the same scene
                self.assertNotIn("第三塊".encode(), path.read_bytes(), path)
                self.assertNotIn("我告訴船家".encode(), path.read_bytes(), path)
        self.assertEqual({p.name: p.read_bytes() for p in other.iterdir()}, kept)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")


class MemoryBackupRetentionTests(PlayCase):
    """RFC-0004 §2.12: a backup in NPC memory (it may quote a player) is removed 30 days after it was written, or after
    `action_retention_days` when that is shorter; what the NPC still remembers stays."""

    def played(self, **play):
        self.start(**play)
        a = self.player("1001", "阿石")
        for _ in range(2):
            self.assertEqual(self.play_turn(a, "#secret 我告訴船家：鑰匙藏在第三塊石板下")["status"], "committed")
        memory = self.service.world.memory
        self.assertEqual(memory.consolidate(NPC, now_minute=self.service.world.layer.minute).status, "consolidated")
        return a, memory

    def test_a_backup_past_its_period_goes_and_the_ledger_stays(self):
        for days, play in ((30, {}), (30, {"action_retention_days": 90}), (7, {"action_retention_days": 7})):
            with self.subTest(play):
                self.setUp()
                a, memory = self.played(**play)
                events = [e.line() for e in memory.events(NPC)]
                self.clock[0] += days * 86400 - 60
                self.service.sweep_retention()
                self.assertIn("第三塊", memory.log(NPC))
                self.clock[0] += 120
                self.service.sweep_retention()
                self.assertEqual(memory.log(NPC), "")
                self.assertEqual([e.line() for e in memory.events(NPC)], events)
                self.assertTrue(any("第三塊" in e.text and e.origin == "told" for e in memory.events(NPC)))
                self.assertFalse(self.service.expiring)

    def test_a_backup_that_cannot_be_removed_is_logged_without_a_name_and_tried_again(self):
        a, memory = self.played()
        self.clock[0] += 31 * 86400
        real = memory.expire_log
        memory.expire_log = lambda before: (_ for _ in ()).throw(OSError(5, "io error", a.player_id))
        self.service.sweep_retention()
        self.assertIn("old backups of the NPC memory could not all be removed: OSError", self.log.getvalue())
        self.assertNotIn(a.player_id, self.log.getvalue().split("old backups")[1])
        memory.expire_log = real
        self.service.sweep_retention()
        self.assertEqual(memory.log(NPC), "")


if __name__ == "__main__":
    unittest.main()
