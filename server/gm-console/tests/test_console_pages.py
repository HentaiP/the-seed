#!/usr/bin/env python3
"""What the GM console's pages say: the numbers of a real seed-server's records, nothing of what players wrote, and the
truth about a record that is being replaced, damaged, missing or of an earlier version.

    python server/gm-console/tests/test_console_pages.py
"""

from __future__ import annotations

import http.server
import json
import os
import re
import shutil
import subprocess
import sys
import threading
import time
import unittest
import unittest.mock
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))

from console_case import CONSOLE, STONE_DISCORD, ConsoleCase  # noqa: E402
from test_play import PACK, T0, EchoSupport  # noqa: E402

from theseed.world import WeatherPace  # noqa: E402
from theseed_server.settings import PlayConsent, RateLimits  # noqa: E402

SERVER_JSON = {"play": {"enabled": True, "rate_limits": {"enabled": True, "turns_per_day": 50},
                        "consent": {"enabled": True, "version": 2}}}
READS = ("status", "overview", "players", "world", "usage", "records", "audit")


class PageTests(ConsoleCase):
    play_overrides = {"rate_limits": RateLimits(enabled=True, turns_per_day=50),
                      "consent": PlayConsent(enabled=True, version=2)}

    def setUp(self):
        super().setUp()
        self.support = EchoSupport()
        self.start()
        self.stone = self.player(STONE_DISCORD, "阿石")
        self.play = self.base / "data" / "play"
        self.server_json = self.base / "server.json"
        self.server_json.write_text(json.dumps(SERVER_JSON), "utf-8")

    def console(self, **given):
        given.setdefault("server", {"config": str(self.server_json)})
        return super().console(**given)

    # -- the numbers

    def test_lists_do_not_keep_every_turn(self):
        self.play_turn(self.stone, "#look 看看")
        self.console()
        for page in ("overview", "players", "world"):
            self.get("/api/" + page)
            self.assertFalse(any(k.startswith("turns/") and isinstance(value.value, list)
                                 for k, (_, value) in self.gm.store.kept.items()))

    def test_the_overview_counts_what_the_records_hold(self):
        self.clock[0] = T0 - 5 * 86400                       # five days ago
        self.play_turn(self.stone, "#look 看看")
        self.clock[0] = T0
        fern = self.player("1002", "小滿", zone="zone-b")
        self.play_turn(self.stone, "#look 看看")
        self.play_turn(fern, "#look 看看")
        self.assertEqual(self.play_turn(self.stone, "#bad 敲鐘")["status"], "voided")
        self.clock[0] = T0 + 600
        self.console()
        got = self.get("/api/overview")
        turns = got["turns"]
        self.assertEqual((turns["total"], turns["committed"], turns["voided"], turns["unread"]), (3, 2, 1, 0))
        self.assertEqual(turns["reasons"], {"plan_cast": 1})
        self.assertEqual((sum(h["committed"] for h in turns["hours"]), sum(h["voided"] for h in turns["hours"])), (2, 1))
        self.assertEqual((turns["hours"][23]["committed"], len(turns["hours"])), (2, 24))
        self.assertEqual((got["players"], got["online"], got["health"], got["paused"]), (2, [0, 2], "ok", False))
        self.assertEqual((turns["running"], turns["queued"], turns["median"]), (0, 0, 0.0))
        self.assertEqual({k: got["world"][k] for k in ("day", "time", "period")},
                         {"day": 0, "time": "06:00", "period": "上午"})
        self.assertEqual((got["log"]["state"], got["backup"]["state"], got["version"]), ("off", "off", None))
        self.assertGreater(got["disk"]["free"], 0)

    def test_the_players(self):
        self.play_turn(self.stone, "#look 看看")
        self.login("1003")                                    # an account without a character
        self.clock[0] = T0 + 1000
        self.console()
        got = self.get("/api/players")
        rows = {p["name"]: p for p in got["players"]}
        self.assertEqual(set(rows), {"阿石", None})
        stone = rows["阿石"]
        self.assertEqual((stone["zone"], stone["turns"], stone["last"], stone["online"], stone["member"]),
                         ("zone-a", 1, T0, False, True))
        self.assertEqual(stone["quota"], {"turns": 1, "support": 0, "turns_limit": 50, "support_limit": 100})
        self.assertEqual((rows[None]["zone"], rows[None]["turns"], rows[None]["layer_state"]), (None, None, "missing"))
        self.clock[0] = T0 + 86400                            # another day: nothing of the quota is used yet
        self.assertEqual(self.get(f"/api/players/{self.stone.player_id}")["player"]["quota"]["turns"], 0)

    def test_without_the_servers_configuration_what_is_not_known_is_not_nought(self):
        """The server counts its days in UTC and the console was not told: at 02:00 in Taipei the day it wrote is not the
        console's. The quota is unknown then, never 0, and the page says why."""
        self.play_turn(self.stone, "#look 看看")
        page = f"/api/players/{self.stone.player_id}"
        self.clock[0] = T0 + 10 * 3600                                 # 18:00 UTC, 02:00 the next day in Taipei
        self.console(timezone="Asia/Taipei")
        self.assertEqual((self.get("/api/overview")["server_config"], self.get(page)["player"]["quota"]["turns"]), ("ok", 1))
        self.server_json.write_text(json.dumps({"play": {**SERVER_JSON["play"], "a_key_of_a_newer_server": 1}}), "utf-8")
        self.assertEqual((self.get("/api/overview")["server_config"], self.get(page)["player"]["quota"]), ("unreadable", None))
        self.server_json.unlink()
        self.assertEqual(self.get("/api/overview")["server_config"], "missing")
        self.close_console()
        self.console(timezone="UTC", server={})
        self.assertEqual((self.get("/api/overview")["server_config"], self.get(page)["player"]["quota"]["turns"]), ("off", 1))

    def test_the_hours_are_the_clocks(self):
        """At 14:37 a turn of 15:20 the day before is in the hour of 15:00, by when it ended, also where the clock is off
        by a half."""
        for zone, offset in (("UTC", 0), ("Asia/Taipei", 8 * 3600), ("Asia/Kolkata", 19800)):
            with self.subTest(zone=zone):
                self.stop_server()
                self.setUp()
                noon = T0 - T0 % 86400 - offset                        # a midnight there
                self.clock[0] = noon + 15 * 3600 + 20 * 60
                self.play_turn(self.stone, "#look 看看")
                self.clock[0] = noon + 86400 + 14 * 3600 + 5 * 60
                self.play_turn(self.stone, "#bell 敲鐘")
                self.clock[0] = noon + 86400 + 14 * 3600 + 37 * 60
                self.console(timezone=zone)
                hours = self.get("/api/overview")["turns"]["hours"]
                self.assertEqual({(h["at"] + offset) % 3600 for h in hours}, {0.0})
                self.assertEqual([((h["at"] + offset) % 86400 / 3600, h["committed"]) for h in hours if h["committed"]],
                                 [(15.0, 1), (14.0, 1)])
                self.close_console()

    def test_an_hour_begins_on_its_second_whatever_the_moment(self):
        """A moment has a fraction, and what is left of it after the subtraction may be a hair before the hour: 11:59."""
        from theseed_gm.views import hour_began
        for n in range(2000):
            at = T0 + n * 7.123457 + 0.1 / (n + 1)
            for zone, offset in (("UTC", 0), ("Asia/Kolkata", 19800)):
                began = hour_began(at, zone)
                self.assertEqual((began + offset) % 3600, 0, at)
                self.assertTrue(began <= at < began + 3600, at)

    def slow_turn(self, began: float, ended: float) -> dict:
        """A turn sent at one time and committed at another."""
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.clock[0] = began
        turn = self.act(self.stone, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        self.clock[0] = ended
        release.set()
        return self.wait_turn(self.stone, turn)

    def test_a_turn_is_in_the_hour_it_ended_in(self):
        """Sent at 14:59 and done at 15:01: one of 15 o'clock, and of no other hour."""
        day = T0 - T0 % 86400
        self.assertEqual(self.slow_turn(day + 14 * 3600 + 59 * 60, day + 15 * 3600 + 60)["status"], "committed")
        self.clock[0] = day + 15 * 3600 + 1800
        self.console()
        hours = self.get("/api/overview")["turns"]["hours"]
        self.assertEqual([(h["at"] % 86400 / 3600, h["committed"]) for h in hours if h["committed"]], [(15.0, 1)])

    def last_seen(self) -> tuple:
        """(when the player last did something, the players online) as each page says it."""
        row = next(p for p in self.get("/api/players")["players"] if p["id"] == self.stone.player_id)
        there = [p for z in self.get("/api/world")["zones"] for p in z["players"] if p["id"] == self.stone.player_id]
        page = self.get(f"/api/players/{self.stone.player_id}")["player"]
        self.assertEqual({(p["last"], p["online"]) for p in (row, page, *there)}, {(row["last"], row["online"])})
        return row["last"], row["online"], self.get("/api/overview")["online"]

    def idle(self, since: float) -> None:
        """No session was used after `since` (the harness asks for the turn until it is done)."""
        with self.service.lock:
            for one in self.service.sessions.values():
                one["used"] = min(one["used"], since)
            self.service._save_sessions()

    def test_a_player_was_last_there_when_they_sent_the_turn_not_when_it_was_done(self):
        self.slow_turn(T0 + 60, T0 + 60 + 1500)
        self.idle(T0 + 60)
        self.clock[0] = T0 + 60 + 1500
        self.console()
        self.assertEqual(self.last_seen(), (T0 + 60, False, [0, 0]))

    def test_a_restart_that_ends_a_turn_brings_nobody_back(self):
        """What a server that fell had running is voided at the next start, hours after the player left."""
        self.play_turn(self.stone, "#look 看看")
        self.idle(T0)
        self.stop_server()
        path = self.play / "turns" / f"{self.stone.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        data["turns"].append({**data["turns"][-1], "id": "t_" + "0" * 24, "seq": data["seq"] + 1, "client_turn_id": "x", "status": "queued",
                              "created_at": T0 + 30, "started_at": None, "finished_at": None, "commit_mark": None, "narration": None})
        data["seq"] += 1
        path.write_text(json.dumps(data), "utf-8")
        self.clock[0] = T0 + 5 * 3600
        self.start()
        turn = self.service.turns[self.stone.player_id][-1].rec
        self.assertEqual((turn["status"], turn["finished_at"]), ("voided", T0 + 5 * 3600))
        self.console()
        self.assertEqual(self.last_seen(), (T0 + 30, False, [0, 0]))
        self.assertEqual(self.get("/api/overview")["turns"]["hours"][23]["voided"], 1)        # (it ended just now, and says so)

    def test_the_consent_is_the_answer_to_the_current_notice(self):
        self.console()
        page = f"/api/players/{self.stone.player_id}"
        self.assertEqual(self.get(page)["player"]["consent"], "unanswered")
        for collect, said in ((True, "granted"), (False, "declined")):
            self.assertEqual(self.stone.call("PUT", "/play/v1/me/consent", {"collect": collect}, headers={
                "Origin": "https://play.test", "X-Seed-CSRF": self.stone.csrf})[0], 200)
            self.assertEqual(self.get(page)["player"]["consent"], said)
        for changed, said in (({"enabled": True, "version": 3}, "unanswered"), ({"enabled": False}, "off")):
            self.server_json.write_text(json.dumps({"play": {**SERVER_JSON["play"], "consent": changed}}), "utf-8")
            self.assertEqual(self.get(page)["player"]["consent"], said)
        self.server_json.unlink()
        self.assertEqual(self.get(page)["player"]["consent"], "declined_before")

    def test_the_world_says_what_the_server_says(self):
        self.player("1002", "小滿", zone="zone-b")
        self.play_turn(self.stone, "#bell 敲鐘")
        self.service.world.advance_clock(700)
        now = self.service.world.zone_now("zone-a")
        given = next(weather for weather in sorted(now.weathers) if weather != now.weather())
        self.service.world.set_weather("zone-a", 1, given)          # an operator's word goes over the weather that comes by itself
        self.console()
        got = self.get("/api/world")
        self.assertEqual(got["zones"][0]["clock"]["weather"], given)
        shown = self.stone.call("GET", "/play/v1/world")[3]["world"]
        zones = {z["id"]: z for z in got["zones"]}
        self.assertEqual((got["clock"]["day"], zones["zone-a"]["clock"]["weather"]), (shown["clock"]["day"], shown["weather"]))
        self.assertEqual(got["pack"], "ok")
        self.assertEqual([p["name"] for p in zones["zone-a"]["players"]], ["阿石"])
        self.assertEqual([p["name"] for p in zones["zone-b"]["players"]], ["小滿"])
        layer = self.service.world.committed_layer()
        self.assertEqual((got["shared_flags"], zones["zone-a"]["flags"]),
                         (sorted(layer.shared_flags), sorted(layer.world_flags.get("zone-a", ()))))

    def test_the_weather_is_that_of_the_servers_pace(self):
        """`play.weather_minutes` and `play.weather_stay_percent` of its server.json: the console says the weather players have."""
        self.server_json.write_text(json.dumps({"play": {**SERVER_JSON["play"], "weather_minutes": 420, "weather_stay_percent": 60}}), "utf-8")
        world, told = self.service.world, set()
        world.weather_pace = WeatherPace(420, 60)
        self.console()
        for _ in range(12):
            world.advance_clock(215)
            self.clock[0] += 60
            zone = next(z for z in self.get("/api/world")["zones"] if z["id"] == "zone-a")
            here = world.hour("zone-a")
            self.assertEqual(zone["clock"]["weather"], here.weather())
            here.weather_pace = WeatherPace()
            told.add(zone["clock"]["weather"] == here.weather())
        self.assertIn(False, told)                                   # (the default pace would have said another)

    def test_what_the_packs_checks_warn_of_is_shown(self):
        """A name that gives away an NPC who is not there yet: the server serves the pack and is well, and says it once in
        its log; the console names both cards on the page of the world, and says on the first that there is something."""
        pack = self.base / "pack"
        shutil.copytree(PACK, pack)
        self.console(pack=str(pack))
        self.assertEqual((self.get("/api/world")["pack_warnings"], self.get("/api/overview")["pack_warnings"]),
                         ({"count": 0, "shown": []}, 0))
        self.close_console()
        keeper = pack / "zones/zone-a/npcs/npc-harbor-keeper.md"
        for npc, name, extra in (("npc-pupil", "白狼的徒弟", ""), ("npc-wolf", "白狼", "\nappears_when:\n  requires_flags: [\"lantern_lit\"]")):
            text = keeper.read_text("utf-8").replace('"npc-harbor-keeper"', f'"{npc}"').replace('"老船家"', f'"{name}"')
            (keeper.parent / f"{npc}.md").write_text(text.replace('aliases: ["船家"]', "aliases: []" + extra), "utf-8")
        self.console(pack=str(pack))
        got = self.get("/api/world")["pack_warnings"]
        self.assertEqual((got["count"], len(got["shown"]), self.get("/api/overview")["pack_warnings"]), (1, 1, 1))
        for part in ("npc-pupil.md", "npc-wolf.md", "a player would read that name before it holds"):
            self.assertIn(part, got["shown"][0])

    def test_a_narration_that_was_changed_is_shown_to_nobody(self):
        """As the player is told it: a text that is not the one the turn was committed with is empty; so are the pages of
        a turn of before the format, whose text is told as it is."""
        self.play_turn(self.stone, "#look 看看")
        self.play_turn(self.stone, "#lit 點燈")
        self.stop_server()
        path = self.base / "data" / "play" / "turns" / f"{self.stone.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        first, last = data["turns"][0], data["turns"][-1]
        self.assertNotEqual(first["id"], last["id"])
        first["narration"] = "以前的敘事。"
        for key in ("format", "passages", "narration_sha256", "passages_sha256"):
            first.pop(key, None)
        last["narration"] += "多出來的一句"
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.start()
        self.console()
        status, got = self.ask("POST", f"/api/players/{self.stone.player_id}/content", {"reason": "玩家回報敘事重複"})
        self.assertEqual(status, 200)
        told = {turn["id"]: turn["narration"] for turn in got["turns"]}
        self.assertEqual((told[first["id"]], told[last["id"]]), ("以前的敘事。", ""))
        self.assertEqual(self.stone.call("GET", f"/play/v1/turns/{last['id']}")[3]["turn"]["narration"], "")

    def test_without_a_pack_there_is_no_weather_and_no_guess(self):
        self.console(pack=None)
        got = self.get("/api/world")
        self.assertEqual((got["pack"], got["clock"], got["zones"][0]["clock"], got["zones"][0]["name"]),
                         ("off", None, None, "zone-a"))

    # -- what is private

    def test_content_requires_the_shown_character(self):
        self.console()
        pid = self.stone.player_id
        page = f"/api/players/{pid}"
        path = page + "/content"
        reason = {"reason": "玩家回報敘事重複"}
        body = {**reason, "character": self.mark(page)}
        headers = list(self.good_headers("POST").items())
        self.assertEqual(self.raw("POST", path, headers, json.dumps(reason).encode())[0], 400)
        read = self.gm.store.turn_texts

        def remade(*args, **kw):
            self.service.reset_character(pid)
            self.service.create_character(pid, {"name": "阿石"})
            self.play_turn(self.stone, "#secret 重建後的話")
            return read(*args, **kw)

        with unittest.mock.patch.object(self.gm.store, "turn_texts", side_effect=remade) as texts:
            refused = (409, {"error": "character_changed"})
            self.assertEqual(self.ask("POST", path, body), refused)
            self.assertEqual(self.ask("POST", path, body), refused)
            texts.assert_called_once()
        self.assertEqual(len(self.audit_lines()), 1)
        fresh = self.ask("POST", path, {**reason, "character": self.mark(page)})
        self.assertEqual(fresh[1]["turns"][0]["action"], "#secret 重建後的話")

    def test_no_page_holds_what_a_player_wrote_or_was_told(self):
        """The action, the narration, the appearance, the talk with support, an NPC's memory, the Discord id and the
        session: on no page, and in no log. The content view gives the newest turns of one player, with the reason
        recorded."""
        fern = self.login("7777001")
        self.assertEqual(fern.call("POST", "/play/v1/character", {"name": "小滿", "appearance": "左眉有一道舊疤"})[0], 201)
        for n in range(4):
            self.play_turn(fern, f"#secret 第{n}句悄悄話")
        sent = fern.call("POST", "/play/v1/support/messages", {"client_message_id": "7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c11",
                                                              "text": "我的電話號碼忘了"})
        self.assertEqual(sent[0], 202, sent)
        self.wait_message(fern, sent[3]["message"]["id"])
        self.console(content_turns=2)
        private = ("悄悄話", "石板", "潮水會記得", "左眉", "電話號碼", "7777001", fern.cookie, "旅人")
        page = f"/api/players/{fern.player_id}"
        for path in [f"/api/{r}" for r in READS] + [page]:
            text = json.dumps(self.get(path), ensure_ascii=False)
            for word in private:
                self.assertNotIn(word, text, path)
        self.assertEqual(self.get(page)["player"]["messages"], 1)
        self.assertEqual(self.ask("POST", f"{page}/content", {}), (422, {"error": "reason_needed"}))
        self.assertEqual(self.ask("POST", f"{page}/content", {"reason": "查作廢", "count": 50})[0], 400)
        status, got = self.ask("POST", f"{page}/content", {"reason": "玩家回報敘事重複"})
        self.assertEqual((status, [t["action"] for t in got["turns"]]), (200, ["#secret 第3句悄悄話", "#secret 第2句悄悄話"]))
        self.assertIn("石板", got["turns"][0]["narration"])
        text = json.dumps(got, ensure_ascii=False)
        for word in ("左眉", "電話號碼", "7777001"):
            self.assertNotIn(word, text)
        self.assertEqual(len(self.audit_lines()), 1)
        self.assertNotIn("悄悄話", repr(self.gm.store.kept))        # nor kept in memory after the answer

    def test_text_that_would_deceive_is_shown_as_what_it_is(self):
        """Control and bidi characters in what comes from a file are written out; markup stays text."""
        records = self.base / "reports"
        records.mkdir()
        (records / "a\u202egnp.md").write_text("<img src=x onerror=alert(1)>\x1b[31m\u202e反向\n第二行", "utf-8", newline="\n")
        events = self.base / "events.jsonl"
        events.write_text('{"at":"2026-12-22T10:00:00Z","status":"down","note":"a\\u202eb"}\nnot json\n[1]\n', "utf-8", newline="\n")
        data = json.loads((self.play / "announcements.json").read_text("utf-8")) \
            if (self.play / "announcements.json").exists() else {"next": 1, "world_seq": 0, "items": []}
        data["items"].append({"id": "a_9", "n": 9, "at": T0, "kind": "notice", "text": "藏\u202e<b>字"})
        (self.play / "announcements.json").write_text(json.dumps(data), "utf-8")
        self.console(records=[{"id": "reports", "title": "玩家回報", "path": str(records), "format": "markdown"},
                              {"id": "health", "title": "健康事件", "path": str(events), "format": "jsonl"},
                              {"id": "gone", "title": "不在", "path": str(self.base / "gone"), "format": "markdown"}])
        reports, health, gone = self.get("/api/records")["sources"]
        self.assertEqual(reports["entries"][0]["title"], "a\\u202egnp.md")
        entry = self.get(f"/api/records/reports/{reports['entries'][0]['id']}")
        self.assertEqual(entry["text"], "<img src=x onerror=alert(1)>\\x1b[31m\\u202e反向\n第二行")
        self.assertEqual([e["text"] for e in health["entries"]],
                         ["[1]", "not json", "at: 2026-12-22T10:00:00Z　status: down　note: a\\u202eb"])
        self.assertEqual((gone["state"], gone["entries"]), ("missing", []))
        self.assertEqual(self.get("/api/world")["announcements"][0]["text"], "藏\\u202e<b>字")
        self.assertEqual(self.ask("GET", "/api/records/reports/" + "0" * 20)[0], 404)
        self.assertEqual(self.ask("GET", f"/api/records/none/{reports['entries'][0]['id']}")[0], 404)

    def test_a_file_of_another_player_is_nobodys(self):
        """A backup put back by hand: the turns of one player under the name of another. Whoever asks for the one, with a
        reason that says so, does not read the other; neither page counts them, and both say that the file is damaged."""
        fern = self.player("1002", "小滿")
        self.play_turn(self.stone, "#look 看看")
        self.play_turn(fern, "#secret 悄悄話")
        self.stop_server()
        his, hers = (self.play / "turns" / f"{p.player_id}.json" for p in (self.stone, fern))
        his.write_bytes(hers.read_bytes())
        self.console()
        page = f"/api/players/{self.stone.player_id}"
        self.assertEqual(self.ask("POST", f"{page}/content", {"reason": "玩家回報敘事重複"}), (200, {"state": "damaged", "turns": []}))
        player = self.get(page)["player"]
        self.assertEqual((player["records"], player["recent"]), (None, []))
        turns = self.get("/api/overview")["turns"]
        self.assertEqual((turns["total"], turns["unread"]), (1, 1))
        # one line of another's among his own, and what is no text where one belongs: no part of the file is given
        whole = json.loads(hers.read_text("utf-8"))["turns"][0]
        for wrong in ({"player_id": self.stone.player_id}, {"action": ["悄悄話"]}, {"narration": {"a": "悄悄話"}}, {"action": None}, {"zone": 5}):
            data = {"seq": 2, "turns": [whole, {**whole, "id": "t_" + "1" * 24, "seq": 2, **wrong}]}
            hers.write_text(json.dumps(data), "utf-8")
            page = f"/api/players/{fern.player_id}"
            self.assertEqual(self.ask("POST", f"{page}/content", {"reason": "玩家回報敘事重複"})[1], {"state": "damaged", "turns": []}, wrong)
            self.assertIsNone(self.get(page)["player"]["records"], wrong)
        # where they are, and their talk with support, likewise
        for rel, field in (("world/players", "layer_state"), ("support", "messages")):
            (self.play / rel).mkdir(exist_ok=True)
            path = self.play / rel / f"{self.stone.player_id}.json"
            data = json.loads(path.read_text("utf-8")) if path.exists() else {"seq": 0, "messages": []}
            path.write_text(json.dumps({**data, "player_id": fern.player_id}), "utf-8")
            self.assertIn(self.get(f"/api/players/{self.stone.player_id}")["player"][field], ("damaged", None))

    def test_two_conversations_put_back_under_each_others_names(self):
        """As the server writes them: a file that does not say whose it is, is not said to be theirs; one that does is
        damaged under another's name."""
        fern = self.player("1002", "小滿")
        for client, count in ((self.stone, 1), (fern, 2)):
            for n in range(count):
                sent = client.call("POST", "/play/v1/support/messages", {"client_message_id": f"7d0ce0f5-6a92-4c2e-9d43-0a9a5b0f1c{n:02d}", "text": "?"})
                self.wait_message(client, sent[3]["message"]["id"])
        self.stop_server()
        his, hers = (self.play / "support" / f"{p.player_id}.json" for p in (self.stone, fern))
        his_raw, hers_raw = his.read_bytes(), hers.read_bytes()
        his.write_bytes(hers_raw)
        hers.write_bytes(his_raw)
        self.console()
        page = lambda: self.get(f"/api/players/{self.stone.player_id}")["player"]      # noqa: E731
        got = page()
        self.assertTrue(got["messages"] is None or got["messages_theirs"] is False, got["messages"])
        his.write_text(json.dumps({**json.loads(his_raw), "player_id": self.stone.player_id}), "utf-8")
        self.assertEqual((page()["messages"], page()["messages_theirs"]), (1, True))
        his.write_text(json.dumps({**json.loads(his_raw), "player_id": fern.player_id}), "utf-8")
        self.assertIsNone(page()["messages"])
        his.unlink()
        self.assertEqual((page()["messages"], page()["messages_theirs"]), (0, True))

    def test_a_directory_of_turns_nobody_can_list_is_not_one_without_turns(self):
        self.play_turn(self.stone, "#look 看看")
        self.console()
        whole = self.get("/api/overview")
        self.assertEqual((whole["turns"]["partial"], len(whole["turns"]["hours"])), (False, 24))
        real = type(self.gm.store).names
        with unittest.mock.patch.object(type(self.gm.store), "names", lambda store, rel: type(real(store, rel))("unreadable") if rel == "turns" else real(store, rel)):
            got = self.get("/api/overview")
        self.assertEqual((got["turns"]["state"], got["turns"]["partial"], got["turns"]["hours"]), ("unreadable", True, None))
        (self.play / "turns" / f"{self.stone.player_id}.json").write_text("{", "utf-8")
        got = self.get("/api/overview")["turns"]
        self.assertEqual((got["unread"], got["partial"], len(got["hours"])), (1, True, 24))

    @unittest.skipIf(sys.platform == "win32", "a link needs a privilege there")
    def test_a_link_in_the_place_of_a_file_shows_nothing(self):
        """Whoever may write a log's directory puts a link to a player's turns there: no page follows it."""
        self.play_turn(self.stone, "#secret 悄悄話")
        turns = self.play / "turns" / f"{self.stone.player_id}.json"
        folder = self.base / "elsewhere"
        logs, reports = folder / "logs", folder / "reports"
        logs.mkdir(parents=True)
        reports.mkdir()
        source = lambda n, path, kind: {"id": n, "title": n, "path": str(path), "format": kind}      # noqa: E731
        kinds = [("events.jsonl", "jsonl"), ("hard.jsonl", "jsonl"), ("one.md", "markdown"), ("all", "markdown")]
        self.console(records=[source(f"s{i}", folder / name, kind) for i, (name, kind) in enumerate(kinds)]
                     + [source("dir", reports, "markdown")],
                     server={"logs": str(folder / "one.log"), "version_file": str(folder / "VERSION")},
                     prices=str(folder / "prices.json"), backup={"path": str(folder / "backup")})
        for path in (folder / "events.jsonl", folder / "VERSION", folder / "one.log", folder / "one.md", logs / "a.log",
                     reports / "a.md", folder / "prices.json", folder / "backup"):       # (one there at the start is refused)
            path.symlink_to(turns)
        (folder / "all").symlink_to(self.play / "turns")
        copy = self.play / "turns" / f"p_{'0' * 20}.json"              # (a file of its own: a second name of `turns`
        copy.write_bytes(turns.read_bytes())                          # would have the links refused for that)
        os.link(copy, folder / "hard.jsonl")
        self.assertEqual(turns.stat().st_nlink, 1)
        sources = self.get("/api/records")["sources"]
        self.assertEqual([s["state"] for s in sources[:4]], ["unreadable"] * 4)
        self.assertEqual([s["entries"] for s in sources], [[]] * 5)
        got = self.get("/api/overview")
        self.assertEqual((got["log"]["state"], got["version"], got["usage"]["prices_state"], got["backup"]["state"]),
                         ("unreadable", None, "unreadable", "unreadable"))
        for path in ("/api/records", "/api/overview"):
            self.assertNotIn("悄悄話", json.dumps(self.get(path), ensure_ascii=False))
        self.close_console()
        self.console(server={"logs": str(logs)})
        self.assertEqual(self.get("/api/overview")["log"]["state"], "missing")

    def test_a_file_of_two_names_or_no_file_is_no_markdown_record(self):
        """The other name may be a player's turns, which are shown with a reason that is recorded, and by no other way: neither
        its name nor its text is told, of a file of a directory or one named itself. What is left out is said."""
        self.play_turn(self.stone, "#secret 悄悄話")
        reports, one = self.base / "reports", self.base / "one.md"
        reports.mkdir()
        (reports / "good.md").write_text("好的", "utf-8")
        for name in ("turns", "support"):
            private = self.play / name / f"p_{'0' * 20}.json"
            private.parent.mkdir(exist_ok=True)
            private.write_text('{"text": "悄悄話"}', "utf-8")
            os.link(private, reports / f"{name}.md")
        os.link(private, one)
        self.console(records=[{"id": "dir", "title": "回報", "path": str(reports), "format": "markdown"},
                              {"id": "one", "title": "單檔", "path": str(one), "format": "markdown"}])
        from theseed_gm import sources as module
        for kind in ("a hard link", "a directory", *(["a FIFO"] if hasattr(os, "mkfifo") else [])):
            with self.subTest(kind):
                if kind != "a hard link":
                    one.unlink()
                    os.mkfifo(one) if kind == "a FIFO" else one.mkdir()
                folder, single = self.get("/api/records")["sources"]
                self.assertEqual(([e["title"] for e in folder["entries"]], folder["left_out"], folder["state"]), (["good.md"], 2, "ok"))
                self.assertEqual((single["entries"], single["state"]), ([], "ok" if kind == "a directory" else "unreadable"))
                for source, name in (("dir", "turns.md"), ("dir", "support.md"), ("one", "one.md")):
                    status, got = self.ask("GET", f"/api/records/{source}/{module._entry_id(name)}")
                    self.assertTrue(status == 404 or got["state"] == "unreadable" and "text" not in got, (status, got))
                if kind == "a directory":
                    one.rmdir()
                    one.touch()
        # linked between the list and the read: what is opened is asked, not what was listed
        real = module._markdown_files
        good, ident = reports / "good.md", module._entry_id("good.md")

        def then_linked(*given):
            found = real(*given)
            good.unlink()
            os.link(private, good)
            return found
        with unittest.mock.patch.object(module, "_markdown_files", then_linked):
            self.assertEqual(self.get(f"/api/records/dir/{ident}"), {"title": "", "state": "unreadable"})

    @unittest.skipIf(sys.platform == "win32", "a link needs a privilege there")
    def test_a_directory_replaced_while_it_is_opened_shows_nothing(self):
        """It was a directory when it was looked at, and is a link to a private one, or another directory, when it is opened."""
        from theseed_gm import sources as module
        private, folder, away = self.base / "private", self.base / "reports", self.base / "away"
        private.mkdir()
        folder.mkdir()
        (private / "x.md").write_text("悄悄話", "utf-8")
        (private / "x.log").write_text("seed-server: 悄悄話 failed\n", "utf-8")
        for name in ("x.md", "x.log"):
            (folder / name).write_text("seed-server: 好的 failed\n", "utf-8")
        source = module.Source("dir", "回報", folder, "markdown")
        real, swaps = os.lstat, []

        def lstat(path, **kw):
            info = real(path, **kw)
            if os.fspath(path) == str(folder) and not swaps:
                swaps.append(1)
                folder.rename(away)
                put()
            return info
        for put in (lambda: folder.symlink_to(private), lambda: folder.mkdir()):
            for ask in (lambda: module.list_source(source), lambda: module.read_entry(source, module._entry_id("x.md")), lambda: module.read_log(folder)):
                with self.subTest(put=put, ask=ask):
                    swaps.clear()
                    with unittest.mock.patch.object(module.os, "lstat", lstat):
                        got = ask()
                    self.assertEqual((len(swaps), got["state"]), (1, "unreadable"))
                    self.assertNotIn("悄悄話", json.dumps(got, ensure_ascii=False))
                    folder.unlink() if folder.is_symlink() else folder.rmdir()
                    away.rename(folder)
        self.assertEqual(module.read_entry(source, module._entry_id("x.md"))["text"], "seed-server: 好的 failed\n")
        self.assertEqual(module.read_log(folder)["troubles"][0]["text"], "好的 failed")

    def test_what_was_kept_of_a_player_goes_with_them(self):
        self.play_turn(self.stone, "#look 看看")
        self.console()
        self.get(f"/api/players/{self.stone.player_id}")
        self.assertTrue([rel for rel in self.gm.store.kept if self.stone.player_id in rel])
        self.stop_server()
        (self.play / "players.json").write_text('{"players": {}}', "utf-8")
        self.get("/api/players")
        self.assertEqual([rel for rel in self.gm.store.kept if self.stone.player_id in rel], [])

    def test_a_record_that_cannot_be_read_holds_up_no_other(self):
        """While one is looked at again and again, or a day of usage is read, every other read goes on, one of the same file too."""
        import threading

        from theseed_gm import store as module
        self.console()
        store = self.gm.store
        waiting, go = threading.Barrier(3), threading.Event()
        reads = {"a record": lambda: store.read("state.json", take), "a day of usage": lambda: store.usage("2026-12-20", take, 1)}
        (self.play / "state.json").write_text('{"paused": false}', "utf-8")
        (self.play / "usage").mkdir(exist_ok=True)
        (self.play / "usage" / "2026-12-20.jsonl").write_text("{}\n", "utf-8")

        def take(value):
            if threading.current_thread() is not threading.main_thread():
                waiting.wait(60)
                go.wait(10)
            return "taken"
        for what, ask in reads.items():
            with self.subTest(what):
                go.clear()
                got = []
                threads = [threading.Thread(target=lambda: got.append(ask()), daemon=True) for _ in range(2)]
                for thread in threads:
                    thread.start()
                waiting.wait(60)                                   # both are inside, and hold nothing
                self.assertTrue(store.lock.acquire(timeout=5))
                store.lock.release()
                self.assertTrue(store.players().ok)
                go.set()
                for thread in threads:
                    thread.join(10)
                self.assertEqual([one.value for one in got], ["taken"] * 2)
                with unittest.mock.patch.object(module.PackRoot, "open", side_effect=AssertionError("read again")):
                    self.assertEqual(ask().value, "taken")               # (kept, all the same)

    def test_a_read_that_took_long_never_keeps_the_older_for_the_newer(self):
        """Two reads of one file, the first of them begun before it was replaced and done last: what is told next is the file's."""
        import threading
        self.console()
        store, path, between = self.gm.store, self.play / "state.json", []
        path.write_text('{"paused": false}', "utf-8")

        def slow(value):
            beside = path.with_name("state.json.new")                   # (as the server does: another file in its place. One written over
            beside.write_text('{"paused": true }', "utf-8")            # within a tick of a coarse clock, as long as before, looks the same)
            os.replace(beside, path)
            other = threading.Thread(target=lambda: between.append(store.read("state.json", lambda data: data["paused"]).value), daemon=True)
            other.start()
            other.join(5)
            return value["paused"]
        self.assertEqual((store.read("state.json", slow).value, between), (False, [True]))
        self.assertEqual(store.read("state.json", lambda data: data["paused"]).value, True)
        store.kept.clear()                                             # and of a file that is gone by then nothing is kept
        self.assertEqual(store.read("state.json", lambda data: (path.unlink(), data["paused"])[1]).value, True)
        self.assertNotIn("state.json", store.kept)

    def test_a_pack_that_does_not_match_is_read_again_less_and_less_often(self):
        from theseed_gm import world as module
        self.console()
        pack, now, started = self.gm.pack, [1000.0], []
        with unittest.mock.patch.object(module.time, "monotonic", lambda: now[0]), \
                unittest.mock.patch.object(pack, "_start", lambda: (started.append(now[0]), setattr(pack, "tried", now[0]))):
            pack.tried = now[0]
            for _ in range(24 * 60):
                now[0] += 60
                self.assertEqual(pack.matches({"other": "x"}), "other")
            gaps = [b - a for a, b in zip(started, started[1:])]
            self.assertEqual(gaps[:6], [120, 240, 480, 960, 1920, 3600])
            self.assertEqual(set(gaps[6:]), {3600})
            count = len(started)
            pack.matches({"another": "y"})                             # the save names other files: from a minute again
            now[0] += 60
            pack.matches({"another": "y"})
            self.assertEqual(len(started), count + 1)

    # -- a record that is replaced, damaged, missing, of an earlier version

    def test_a_record_being_replaced_is_the_old_one_or_the_new_one(self):
        """While the server writes as fast as it can, no page ever takes a record for damaged or missing."""
        self.console()
        stop, wrote = threading.Event(), [0]

        def write():
            while not stop.is_set():
                with self.service.lock:
                    self.service._save_players()
                    self.service._save_sessions()
                    self.service._save_state()
                    self.service._write_turns(self.stone.player_id)
                wrote[0] += 1
        thread = threading.Thread(target=write, daemon=True)
        thread.start()
        try:
            looks, until = 0, time.monotonic() + 30
            while (looks < 40 or wrote[0] < 12) and time.monotonic() < until:
                looks += 1
                got = self.get("/api/overview")
                self.assertEqual((got["players_state"], got["sessions_state"], got["turns"]["unread"], got["paused"]),
                                 ("ok", "ok", 0, False))
                self.assertEqual([p["name"] for p in self.get("/api/players")["players"]], ["阿石"])
        finally:
            stop.set()
            thread.join(10)
        self.assertGreater(wrote[0], 10)
        self.assertNotIn("could not be written", self.log.getvalue())      # the readers never stood in its way

    def test_damaged_records_are_said_to_be_damaged(self):
        self.play_turn(self.stone, "#look 看看")
        self.stop_server()
        page = f"/api/players/{self.stone.player_id}"
        self.console()
        whole = {}
        for rel, spoiled in (("players.json", b'{"players": {"p_0'), ("sessions.json", b"[]"), ("state.json", b'{"paused": 1}'),
                             ("world/world.json", b"\xff\xfe"), ("announcements.json", b'{"items": [1]}'),
                             ("quota.json", b'{"counts": {"x": 1}}'), (f"turns/{self.stone.player_id}.json", b'{"turns": [{}]}'),
                             (f"world/players/{self.stone.player_id}.json", b"{}")):
            path = self.play / rel
            whole[path] = path.read_bytes() if path.exists() else None
            path.write_bytes(spoiled)
        got = self.get("/api/overview")
        self.assertEqual((got["players"], got["players_state"], got["online"], got["paused"], got["paused_state"],
                          got["world"], got["world_state"], got["turns"]["unread"]),
                         (None, "damaged", None, None, "damaged", None, "damaged", 1))
        self.assertEqual((self.get("/api/players")["state"], self.get(page)["state"]), ("damaged", "damaged"))
        world = self.get("/api/world")
        self.assertEqual((world["state"], world["paused"], world["announcements_state"]), ("damaged", None, "damaged"))
        # nothing is done to a player that cannot be looked up
        self.assertEqual(self.ask("POST", f"{page}/revoke-sessions", {"op": self.op()}),
                         (503, {"error": "players_unreadable"}))
        (self.play / "players.json").write_bytes(whole[self.play / "players.json"])
        player = self.get(page)["player"]
        self.assertEqual((player["name"], player["records"], player["layer_state"], player["turns"], player["quota"]),
                         ("阿石", None, "damaged", None, None))
        for path, raw in whole.items():
            path.unlink() if raw is None else path.write_bytes(raw)
        self.assertEqual(self.get("/api/overview")["turns"]["total"], 1)

    def test_a_quota_that_is_no_number_is_not_nought(self):
        """What the server would not start with is not read as nothing used; what it leaves out is."""
        self.play_turn(self.stone, "#look 看看")
        self.stop_server()
        self.console()
        page, path = f"/api/players/{self.stone.player_id}", self.play / "quota.json"
        data = json.loads(path.read_text("utf-8"))
        entry = data["counts"][self.stone.player_id]
        for wrong in ({"turns": "3"}, {"turns": True}, {"support": 1.5}, {"turns": -5}, {"support": -1}, {"turns": None}, {"day": 5}):
            path.write_text(json.dumps({**data, "counts": {self.stone.player_id: {**entry, **wrong}}}), "utf-8")
            got = self.get(page)
            self.assertEqual((got["player"]["quota"], got["quota_state"], self.get("/api/players")["quota_state"]), (None, "damaged", "damaged"), wrong)
        path.write_text(json.dumps({"counts": {self.stone.player_id: {"day": entry["day"]}}}), "utf-8")
        got = self.get(page)
        self.assertEqual((got["player"]["quota"]["turns"], got["player"]["quota"]["support"], got["quota_state"]), (0, 0, "ok"))

    def test_no_data_yet(self):
        self.stop_server()
        import shutil
        shutil.rmtree(self.play)
        self.console()
        got = self.get("/api/overview")
        self.assertEqual((got["players_state"], got["paused"], got["world_state"]), ("missing", None, "missing"))
        for page in READS:
            self.get(f"/api/{page}")

    def test_the_save_of_an_earlier_version(self):
        """Before the first start of the version that moved them, a player's record holds `visited` and the like, a
        voided turn no reason, and world.json no day it was tidied to."""
        self.play_turn(self.stone, "#bad 敲鐘")
        self.stop_server()
        players = json.loads((self.play / "players.json").read_text("utf-8"))
        players["players"][self.stone.player_id].update(visited=["zone-a"], opening=None, moves=0)
        (self.play / "players.json").write_text(json.dumps(players), "utf-8")
        path = self.play / "turns" / f"{self.stone.player_id}.json"
        turns = json.loads(path.read_text("utf-8"))
        del turns["turns"][0]["void_reason"]
        path.write_text(json.dumps(turns), "utf-8")
        world = json.loads((self.play / "world" / "world.json").read_text("utf-8"))
        for zone in world["zones"].values():
            zone.pop("consolidated_day", None)
        (self.play / "world" / "world.json").write_text(json.dumps(world), "utf-8")
        self.console()
        self.assertEqual(self.get("/api/overview")["turns"]["reasons"], {"rule_violation": 1})
        self.assertEqual(len(self.get("/api/world")["zones"]), 2)

    # -- the log, the backup, the server's own health

    def test_the_log_gives_the_troubles_without_an_address(self):
        logs = self.base / "logs"
        logs.mkdir()
        (logs / "seed-server.log").write_text("\n".join((
            "2026-12-21T17:35:20.889987706Z seed-server: serving the play API at http://0.0.0.0:8765/play/v1 (30 zones)",
            "2026-12-21T17:35:56.292347241Z seed-server: 203.0.113.9 GET /play 200 r_2bd983e3a7b3dc53",
            "2026-12-21T17:36:00Z seed-server: 203.0.113.9 POST /play 500 r_2bd983e3a7b3dc54",
            "2026-12-21T17:36:01Z seed-server: 203.0.113.9 GET /play failed: OSError r_2bd983e3a7b3dc55",
            "2026-12-21T17:36:02Z seed-server: a player's turn record could not be written: OSError",
            "2026-12-21T17:36:03Z seed-server: a turn was voided: cancelled (cancelled, turn t_1, request r_1, zone zone-a)",
            "2026-12-21T17:36:04Z seed-server: a turn was voided: internal (internal, turn t_2, request r_2, zone zone-a)",
            "something else entirely failed 203.0.113.9")), "utf-8")
        stamp = self.base / "backup-ok"
        stamp.write_text("", "utf-8")
        os.utime(stamp, (T0 - 3600, T0 - 3600))
        version = self.base / "VERSION"
        version.write_text("41a5478\n", "utf-8")
        self.console(server={"logs": str(logs), "version_file": str(version)}, backup={"path": str(stamp)})
        got = self.get("/api/overview")
        self.assertEqual([t["text"].split(" (")[0] for t in got["log"]["troubles"]],
                         ["a turn was voided: internal", "a player's turn record could not be written: OSError",
                          "GET /play failed: OSError r_2bd983e3a7b3dc55", "POST /play 500 r_2bd983e3a7b3dc54"])
        self.assertNotIn("203.0.113.9", json.dumps(got))
        self.assertEqual((got["started"], got["version"]), (1797874520.0, "41a5478"))
        self.assertEqual(got["backup"], {"state": "ok", "at": T0 - 3600, "estimate": False, "late": False})
        os.utime(stamp, (T0 - 86400 * 3, T0 - 86400 * 3))
        self.assertIs(self.get("/api/overview")["backup"]["late"], True)

    def test_a_command_a_start_refused_is_among_the_troubles(self):
        logs = self.base / "logs"
        logs.mkdir()
        (logs / "server.log").write_text("2026-12-21T17:36:00Z seed-server: an operator command was refused: delete-actions (1797874520000-0000abcd.json) "
                                         "was left before this start and is not said to be meant for one; nothing was done: give it again\n", "utf-8")
        self.console(server={"logs": str(logs)})
        self.assertIn("delete-actions (1797874520000-0000abcd.json)", self.get("/api/overview")["log"]["troubles"][0]["text"])

    @unittest.skipUnless(os.name == "posix" and os.geteuid() != 0, "POSIX search permissions")
    def test_a_known_log_needs_search_but_not_listing_permission(self):
        from theseed_gm import sources
        folder = self.base / "logs"
        folder.mkdir()
        log = folder / "server.log"
        log.write_text("seed-server: a write failed\n", "utf-8")
        link = folder / "link.log"
        link.symlink_to(log)
        folder.chmod(0o100)
        try:
            self.assertEqual(sources.read_log(log)["state"], "ok")
            self.assertEqual(sources.read_log(folder)["state"], "unreadable")
            with self.assertRaises(OSError):
                sources.tail(link, 100)
            os.link(log, self.base / "other")
            self.assertEqual(sources.read_log(log)["state"], "unreadable")
        finally:
            folder.chmod(0o700)

    def test_a_log_rotated_between_listing_and_open_is_found_again(self):
        from theseed_gm import sources
        folder = self.base / "logs"
        folder.mkdir()
        log = folder / "server.log"
        log.write_text("seed-server: a write failed\n", "utf-8")
        look = sources.look

        def rotate(root, name):
            result = look(root, name)
            if log.exists():
                log.rename(folder / "server.log.1")
            return result

        with unittest.mock.patch.object(sources, "look", rotate):
            self.assertEqual(sources.read_log(folder)["state"], "ok")

    def test_a_single_source_is_opened_beneath_its_parent_and_deep_lines_are_plain_text(self):
        from theseed_gm import sources
        path = self.base / "one.jsonl"
        path.write_text(json.dumps({"data": "["}) + "\n" + '{"a":' + "[" * 30 + "]" * 30 + "}\n", "utf-8")
        with unittest.mock.patch.object(sources.PackRoot, "open", wraps=sources.PackRoot.open) as opened:
            rows = sources.list_source(sources.Source("one", "One", path, "jsonl"))["entries"]
            opened.assert_called_once_with(path.parent)
        self.assertTrue(rows[0]["text"].startswith('{"a":'))
        self.assertEqual(rows[1]["text"], "data: [")

    def test_logs_that_overlap_and_one_just_rotated(self):
        """Snapshots of `docker logs` begin alike; a rotation has just renamed the only log there was."""
        logs = self.base / "logs"
        logs.mkdir()
        line = lambda clock, said: f"2026-12-21T{clock}Z seed-server: {said}\n"      # noqa: E731
        early = line("17:35:20.1", "serving the play API at x") + line("17:36:00.5", "a thing could not be written: OSError") \
            + line("17:36:00.6", "a thing could not be written: OSError")
        (logs / "b.log").write_text(early + line("19:00:00", "the last one failed: OSError"), "utf-8")
        (logs / "a.log").write_text(early, "utf-8")
        os.utime(logs / "a.log", (T0, T0))                             # the older content is the newer file
        self.console(server={"logs": str(logs)})
        got = self.get("/api/overview")
        self.assertEqual([t["text"].split(":")[0] for t in got["log"]["troubles"]],
                         ["the last one failed", "a thing could not be written", "a thing could not be written"])
        self.assertEqual((got["log"]["since"], got["started"]), (1797874520.0, 1797874520.0))
        for path in logs.iterdir():
            path.unlink()
        (logs / "server.log.1").write_text(early, "utf-8")
        (logs / "server.log").write_text("", "utf-8")
        (logs / "server.log.2.gz").write_bytes(b"\x1f\x8b")
        self.assertEqual(len(self.get("/api/overview")["log"]["troubles"]), 2)

    def test_a_server_that_is_slow_is_not_one_that_is_gone(self):
        from theseed_gm.sources import Health
        wait, asked = [0.0], []

        class Handler(http.server.BaseHTTPRequestHandler):
            def do_GET(self):
                asked.append(1)
                time.sleep(wait[0])
                try:
                    self.send_response(200)
                    self.end_headers()
                    self.wfile.write(b"ok\n")
                except OSError:
                    pass

            def log_message(self, *args):
                pass
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        server.daemon_threads = True
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.02}, daemon=True).start()
        health = Health(f"http://127.0.0.1:{server.server_address[1]}/health", timeout=0.4)
        self.assertEqual((Health("http://127.0.0.1:1/health").timeout, health.ttl), (8.0, 20.0))
        self.assertEqual([health.look(), health.look(), len(asked)], ["ok", "ok", 1])
        self.assertEqual((health.look(fresh=True), len(asked)), ("ok", 2))
        wait[0] = 1.0
        self.assertEqual((health.look(fresh=True, timeout=0.1), health.look()), ("slow", "ok"))     # a short look decides nothing
        self.assertEqual((health.look(fresh=True), health.look()), ("slow", "slow"))
        server.shutdown()
        server.server_close()
        self.assertEqual(health.look(fresh=True), "down")

    def test_health_only_defaults_an_omitted_port(self):
        from theseed_gm.sources import Health
        self.assertEqual(Health("http://127.0.0.1/health").port, 80)
        for host in ("127.0.0.1:0", "127.0.0.1\\other"):
            with self.subTest(host), self.assertRaises(ValueError):
                Health(f"http://{host}/health")

    def test_the_servers_health_is_asked_on_this_host(self):
        from theseed_gm.sources import Health
        health = Health(f"http://127.0.0.1:{self.port}/health", ttl=0)
        self.assertIn(health.look(), ("ok", "fail"))
        self.stop_server()
        self.assertEqual(health.look(), "down")


class BoundaryTests(unittest.TestCase):
    """What the console's code never touches."""

    def test_the_servers_lock_is_never_taken_and_data_is_written_by_the_commands_alone(self):
        for path in (CONSOLE / "src" / "theseed_gm").glob("*.py"):
            tree = re.sub(r'"""[\s\S]*?"""', "", path.read_text("utf-8"))
            self.assertNotRegex(tree, r"server_running|hold_server_lock|LOCK_NAME|ServerLock", path.name)
            if path.name not in ("actions.py", "audit.py", "update_prices.py"):
                self.assertNotRegex(tree, r"SaveRoot|write_atomic|\.append\(name|\.write_text|\.write_bytes|os\.replace|"
                                          r"os\.remove|unlink|open\([^)]*[\"'][wax]", path.name)

    def test_the_console_never_loads_what_reaches_out(self):
        """The look-up of prices is another program: serving the page imports neither it nor a client for the web."""
        code = ("import sys; sys.path[:0] = %r; import theseed_gm.web, theseed_gm.costs; "
                "print('theseed_gm.update_prices' in sys.modules)" % (sys.path,))
        said = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, timeout=60)
        self.assertEqual(said.stdout.strip(), "False", said.stderr)
        for path in (CONSOLE / "src" / "theseed_gm").glob("*.py"):
            if path.name != "update_prices.py":
                self.assertNotRegex(path.read_text("utf-8"), r"urllib\.request|https://(?!\{)|update_prices import", path.name)

    def test_the_package_declares_what_it_imports(self):
        declared = set(re.findall(r'"(theseed-[a-z]+|seed-server)==', (CONSOLE / "pyproject.toml").read_text("utf-8")))
        used = set()
        for path in (CONSOLE / "src" / "theseed_gm").glob("*.py"):
            text = path.read_text("utf-8")
            used |= {f"theseed-{m}" for m in re.findall(r"from theseed\.([a-z]+)", text)}
            used |= {"seed-server"} if "from theseed_server" in text else set()
        self.assertEqual(declared, used)


if __name__ == "__main__":
    unittest.main()
