#!/usr/bin/env python3
"""Drive the fake /play server end to end with the standard library: login (and its failures), CSRF, character
rules, a turn over SSE with Last-Event-ID resume, idempotent resend, turn_in_progress, cancel, voids, support and
logout. Keeps the fake honest about the RFC-0004 shapes the web client relies on.

    python3 clients/web/dev/test_fake_play_server.py
"""

from __future__ import annotations

import http.client
import json
import sys
import threading
import time
import unittest
import uuid
from pathlib import Path
from urllib.parse import parse_qs, urlsplit

sys.path.insert(0, str(Path(__file__).resolve().parent))
from fake_play_server import LAST_TURN, check_name, make_server, name_key  # noqa: E402

NAME_CASES = json.loads((Path(__file__).resolve().parent.parent / "tests" / "name-cases.json").read_text("utf-8"))


class Client:
    def __init__(self, port):
        self.port = port
        self.cookies: dict[str, str] = {}
        self.csrf = None

    @property
    def origin(self):
        return f"http://127.0.0.1:{self.port}"

    def raw(self, method, path, body=None, headers=None, origin=True):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        h = {"Host": f"127.0.0.1:{self.port}", "Accept": "application/json"}
        if origin:
            h["Origin"] = self.origin
        if self.cookies:
            h["Cookie"] = "; ".join(f"{k}={v}" for k, v in self.cookies.items())
        if self.csrf and method in ("POST", "PUT", "DELETE"):
            h["X-Seed-CSRF"] = self.csrf
        data = None
        if body is not None:
            data = json.dumps(body).encode()
            h["Content-Type"] = "application/json"
        elif method == "POST":
            h["Content-Length"] = "0"
        h.update(headers or {})
        conn.request(method, path, body=data, headers=h)
        res = conn.getresponse()
        for value in res.headers.get_all("Set-Cookie") or []:
            name, rest = value.split("=", 1)
            val = rest.split(";", 1)[0]
            if "Max-Age=0" in value:
                self.cookies.pop(name, None)
            else:
                self.cookies[name] = val
        return conn, res

    def call(self, method, path, body=None, headers=None, origin=True):
        conn, res = self.raw(method, path, body, headers, origin)
        payload = res.read()
        conn.close()
        ctype = res.headers.get("Content-Type", "")
        data = json.loads(payload) if ctype.startswith("application/json") and payload else payload.decode()
        return res.status, data, res.headers

    def login(self, code="user-a"):
        status, _, headers = self.call("GET", "/play/v1/auth/login", origin=False)
        assert status == 302, status
        state = parse_qs(urlsplit(headers["Location"]).query)["state"][0]
        status, _, headers = self.call("GET", f"/play/v1/auth/callback?code={code}&state={state}", origin=False)
        assert status == 302, status
        return headers["Location"]

    def start_session(self, code="user-a"):
        assert self.login(code) == "/"
        status, data, _ = self.call("GET", "/play/v1/session")
        assert status == 200, data
        self.csrf = data["session"]["csrf"]
        return data["session"]

    def events(self, path, last_event_id=None):
        """Read an SSE stream to its end; returns [(id, event, data)]."""
        headers = {"Accept": "text/event-stream"}
        if last_event_id is not None:
            headers["Last-Event-ID"] = str(last_event_id)
        conn, res = self.raw("GET", path, headers=headers)
        assert res.status == 200, res.status
        assert res.headers["Content-Type"].startswith("text/event-stream")
        out, block = [], {}
        for line in res.read().decode().split("\n"):
            if line == "":
                if "data" in block:
                    out.append((int(block["id"]), block["event"], json.loads(block["data"])))
                block = {}
            elif not line.startswith(":"):
                k, _, v = line.partition(": ")
                block[k] = v
        conn.close()
        return out


class FakePlayServerTest(unittest.TestCase):
    dev_controls = True                     # the tests exercise POST /__dev/world; the flag itself is tested below

    def setUp(self):
        self.server = make_server("127.0.0.1", 0, speed=0.01, phantoms=2, ping_seconds=0.2,
                                  dev_controls=self.dev_controls)
        self.server.quiet = True
        self.thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self.thread.start()
        self.port = self.server.server_address[1]

    def tearDown(self):
        self.server.shutdown()
        self.server.server_close()

    def player(self, code="user-a", name="艾琳"):
        c = Client(self.port)
        c.start_session(code)
        status, data, _ = c.call("POST", "/play/v1/character", {"name": name})
        self.assertEqual(status, 201, data)
        return c

    def test_it_answers_to_its_own_name_only(self):
        """A name of another site that was pointed at 127.0.0.1 has an Origin that agrees with its Host."""
        evil = f"rebound.test:{self.port}"
        for path in ("/", "/src/app.js", "/play/v1/session", "/play/v1/auth/login"):
            for host in (evil, "127.0.0.1", f"127.0.0.1:{self.port + 1}"):
                res, _ = self.raw_with_host(path, host)
                self.assertEqual(res, 421, f"{path} {host}")
            self.assertNotEqual(self.raw_with_host(path, f"localhost:{self.port}")[0], 421, path)

    def raw_with_host(self, path, host):
        conn = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        try:
            conn.request("GET", path, headers={"Host": host, "Origin": f"http://{host}"})
            res = conn.getresponse()
            return res.status, res.read()
        finally:
            conn.close()

    def test_static_files_and_csp(self):
        c = Client(self.port)
        for path, ctype in (("/", "text/html"), ("/styles.css", "text/css"), ("/src/app.js", "text/javascript")):
            status, _, headers = c.call("GET", path)
            self.assertEqual(status, 200, path)
            self.assertTrue(headers["Content-Type"].startswith(ctype), path)
            self.assertIn("script-src 'self'", headers["Content-Security-Policy"])
        for path in ("/dev/fake_play_server.py", "/tests/api.test.js", "/src/../dev/fake_play_server.py", "/package.json"):
            self.assertEqual(c.call("GET", path)[0], 404, path)

    def test_login_failures_redirect_with_the_four_codes(self):
        c = Client(self.port)
        status, _, headers = c.call("GET", "/play/v1/auth/login", origin=False)
        state = parse_qs(urlsplit(headers["Location"]).query)["state"][0]
        self.assertEqual(c.call("GET", f"/play/v1/auth/callback?error=access_denied&state={state}")[2]["Location"],
                         "/?login_error=denied")
        for query, code in ((f"code=not-member&state={{s}}", "not_member"), ("code=unavailable&state={s}", "unavailable"),
                            ("code=user-a&state=wrong", "state_invalid")):
            c.call("GET", "/play/v1/auth/login", origin=False)
            state = parse_qs(urlsplit(c.call("GET", "/play/v1/auth/login", origin=False)[2]["Location"]).query)["state"][0]
            location = c.call("GET", "/play/v1/auth/callback?" + query.format(s=state))[2]["Location"]
            self.assertEqual(location, f"/?login_error={code}")
        self.assertEqual(c.call("GET", "/play/v1/session")[0], 401)

    def test_unauthenticated_csrf_and_origin(self):
        c = Client(self.port)
        status, data, _ = c.call("GET", "/play/v1/me")
        self.assertEqual((status, data["error"]["code"], data["error"]["details"]["login"]),
                         (401, "unauthenticated", "/play/v1/auth/login"))
        self.assertTrue(data["error"]["request_id"].startswith("r_"))
        c.start_session()
        csrf, c.csrf = c.csrf, None
        self.assertEqual(c.call("POST", "/play/v1/character", {"name": "艾琳"})[1]["error"]["code"], "csrf_failed")
        c.csrf = csrf
        self.assertEqual(c.call("POST", "/play/v1/character", {"name": "艾琳"}, origin=False)[1]["error"]["code"], "csrf_failed")
        status, body, headers = c.call("GET", "/play/v1/me", headers={"Origin": "http://evil.example"})
        self.assertEqual((status, headers["Content-Type"].split(";")[0]), (403, "text/plain"))

    def test_character_rules(self):
        a = Client(self.port)
        a.start_session("user-a")
        self.assertEqual(a.call("GET", "/play/v1/me")[1]["error"]["code"], "no_character")
        for name, reason in (("a", "format"), ("a" * 25, "format"), ("艾琳😀", "format"), ("a\u0007b", "format"),
                             ("ＧＭ", "reserved"), ("gm", "reserved"), ("admin", "reserved"), ("ＡＤＭＩＮ", "reserved"),
                             ("system", "reserved"), ("老樂師", "reserved")):
            status, data, _ = a.call("POST", "/play/v1/character", {"name": name})
            self.assertEqual((status, data["error"]["code"], data["error"]["details"]["reason"]),
                             (422, "invalid_name", reason), name)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "Erin·Lee", "appearance": "灰斗篷"})[0], 201)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "Other"})[1]["error"]["code"], "character_exists")
        b = Client(self.port)
        b.start_session("user-b")
        self.assertEqual(b.call("POST", "/play/v1/character", {"name": "ＥＲＩＮ·lee"})[1]["error"]["code"], "name_taken")
        me = a.call("GET", "/play/v1/me")[1]["me"]
        self.assertEqual(set(me), {"view", "player_id", "character", "location", "quests", "flags", "state_version", "active_turn",
                                   "opening", "travel"})

    def test_the_shared_name_cases(self):
        for case in NAME_CASES["fold"]:
            self.assertEqual(name_key(case["name"]), case["key"])
            self.assertEqual(check_name(case["name"], [case["key"]]), (None, "reserved"))
        for case in NAME_CASES["accept"]:
            self.assertIsNotNone(check_name(case["name"], [])[0], case)
        for case in NAME_CASES["reject"]:
            self.assertEqual(check_name(case["name"], []), (None, "format"), case)
        c = Client(self.port)
        c.start_session("user-a")
        status, data, _ = c.call("POST", "/play/v1/character", {"name": "Aʰ"})
        self.assertEqual((status, data["error"]["details"]["reason"]), (422, "format"))
        self.assertEqual(c.call("POST", "/play/v1/character", {"name": "アリス・ネオ"})[0], 201)

    def test_turn_stream_resume_and_idempotency(self):
        c = self.player()
        world = self.server.world
        gate = threading.Event()                                  # hold the worker in its queue wait until the checks below are done
        real_nap = world.nap
        def held_nap(seconds):
            gate.wait()
            real_nap(seconds)
        world.nap = held_nap
        self.addCleanup(lambda: (gate.set(), setattr(world, "nap", real_nap)))
        cid = str(uuid.uuid4())
        status, data, headers = c.call("POST", "/play/v1/turns", {"client_turn_id": cid, "action": "我向老樂師打聽那支笛子。"})
        self.assertEqual(status, 202, data)
        turn = data["turn"]
        self.assertEqual((turn["status"], turn["position"]), ("queued", 2))
        self.assertEqual(headers["Location"], f"/play/v1/turns/{turn['id']}")
        self.assertNotIn("RateLimit-Limit", headers)
        # Same id and content: 200 and the same turn. Same id, other content: conflict. Another turn: in progress.
        again = c.call("POST", "/play/v1/turns", {"client_turn_id": cid, "action": "我向老樂師打聽那支笛子。"})
        self.assertEqual((again[0], again[1]["turn"]["id"]), (200, turn["id"]))
        self.assertEqual(c.call("POST", "/play/v1/turns", {"client_turn_id": cid, "action": "別的"})[1]["error"]["code"],
                         "idempotency_conflict")
        busy = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "再一個"})[1]["error"]
        self.assertEqual((busy["code"], busy["details"]["turn_id"]), ("turn_in_progress", turn["id"]))
        self.assertEqual(c.call("GET", "/play/v1/me")[1]["me"]["active_turn"], turn["id"])
        gate.set()

        events = c.events(f"/play/v1/turns/{turn['id']}/events")
        names = [e[1] for e in events]
        self.assertIn(names[0], ("queued", "started"))
        self.assertIn("started", names)
        self.assertEqual(names[-1], "committed")
        # seed-server's ids: queued 1000 − position, started 1001, narration from 1003, committed after the last one
        ids = [e[0] for e in events]
        self.assertEqual(ids, sorted(set(ids)), "ids only rise")
        for eid, name, data in events:
            if name == "queued":
                self.assertEqual(eid, 1000 - data["position"])
            elif name == "started":
                self.assertEqual(eid, 1001)
            elif name == "narration":
                self.assertEqual(eid, 1003 + data["segment"])
        self.assertEqual(events[-1][0], 1003 + names.count("narration"))
        narration = [e[2] for e in events if e[1] == "narration"]
        self.assertEqual([n["segment"] for n in narration], list(range(len(narration))))
        committed = events[-1][2]
        self.assertEqual("".join(n["text"] for n in narration), committed["narration"])
        self.assertTrue(2 <= len(committed["suggestions"]) <= 4, committed["suggestions"])
        self.assertTrue(all(isinstance(x, str) and 0 < len(x) <= 40 for x in committed["suggestions"]))
        # Resume after the second event: exactly the rest, nothing repeated.
        self.assertEqual(c.events(f"/play/v1/turns/{turn['id']}/events", last_event_id=events[1][0]), events[2:])
        # A first connection after the end gets the state now: started, the narration and committed, no queue.
        again = c.events(f"/play/v1/turns/{turn['id']}/events")
        self.assertEqual(again, [e for e in events if e[1] != "queued"])
        # Polling gives the same terminal state; /me matches committed.state.
        polled = c.call("GET", f"/play/v1/turns/{turn['id']}")[1]["turn"]
        self.assertEqual((polled["status"], polled["narration"], polled["state"], polled["suggestions"]),
                         ("committed", committed["narration"], committed["state"], committed["suggestions"]))
        me = c.call("GET", "/play/v1/me")[1]["me"]
        self.assertEqual(me["state_version"], committed["state"]["state_version"])
        self.assertIsNone(me["active_turn"])
        self.assertIn({"id": "asked_around", "zone": me["location"]["zone"]}, me["flags"])   # RFC-0004 §2.4
        listed = c.call("GET", "/play/v1/turns?limit=20")[1]["items"]
        self.assertEqual((listed[0]["id"], listed[0]["suggestions"]), (turn["id"], committed["suggestions"]))

    def run_turn(self, c, action):
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": action})[1]["turn"]["id"]
        return c.events(f"/play/v1/turns/{tid}/events")[-1]

    def test_opening_shows_on_entering_a_zone_until_its_first_committed_turn(self):
        c = self.player()
        me = c.call("GET", "/play/v1/me")[1]["me"]
        opening = me["opening"]
        self.assertEqual(opening["zone_name"], "起始廣場")
        self.assertTrue(0 < len(opening["intro"]) <= 600)
        self.assertTrue(1 <= len(opening["quests"]) <= 5 and all(isinstance(q, str) for q in opening["quests"]))
        self.assertTrue(1 <= len(opening["suggestions"]) <= 4)
        self.assertEqual(c.call("GET", "/play/v1/me")[1]["me"]["opening"], opening, "still there before any turn")
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "請作廢"})[1]["turn"]["id"]
        self.assertEqual(c.call("GET", "/play/v1/me")[1]["me"]["opening"], opening,
                         "sending a turn does not end the opening")
        events = c.events(f"/play/v1/turns/{tid}/events")
        self.assertEqual(events[-1][2]["error"]["code"], "rule_violation")
        self.assertEqual(c.call("GET", "/play/v1/me")[1]["me"]["opening"], opening,
                         "a voided turn leaves the opening shown")
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看看"})[1]["turn"]["id"]
        self.assertEqual(c.call("GET", "/play/v1/me")[1]["me"]["opening"], opening,
                         "still shown while the first committed turn runs")
        c.events(f"/play/v1/turns/{tid}/events")
        self.assertIsNone(c.call("GET", "/play/v1/me")[1]["me"]["opening"],
                          "null once the zone's first turn has committed")

    def test_a_step_that_does_not_count_yet_is_said_with_the_commit(self):
        client = self.player()
        for action, said in (("沒確認地把箱子搬上去", True), ("把箱子搬上去", False)):
            tid, name, done = self.run_turn(client, action)
            turn = client.call("GET", "/play/v1/turns")[1]["items"][0]
            self.assertEqual((name, turn["status"]), ("committed", "committed"))
            for told in (done, turn):
                self.assertEqual(told.get("unconfirmed", {}).get("code"), "step_unconfirmed" if said else None)

    def test_a_turn_voided_and_corrected_to_committed(self):
        c = self.player()
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "請更正這回合"})[1]["turn"]["id"]
        first = c.events(f"/play/v1/turns/{tid}/events")
        self.assertEqual([e[1] for e in first][-3:], ["started", "commit_unknown", "voided"])
        self.assertEqual([e[0] for e in first][-2:], [1002, 1003])
        self.assertEqual(first[-1][2]["error"]["code"], "internal")
        self.assertIsNotNone(c.call("GET", "/play/v1/me")[1]["me"]["opening"],
                             "while voided the zone's opening is still shown")
        # the record is corrected a moment later; GET then says committed with `corrected`
        turn = None
        for _ in range(500):
            turn = c.call("GET", f"/play/v1/turns/{tid}")[1]["turn"]
            if turn["status"] == "committed":
                break
            time.sleep(0.01)
        self.assertEqual(turn["status"], "committed")
        self.assertEqual(turn["corrected"]["code"], "corrected")
        self.assertTrue(turn["narration"])
        self.assertIn("state", turn)
        self.assertIsNone(c.call("GET", "/play/v1/me")[1]["me"]["opening"],
                          "the corrected committed turn ended the zone's opening")
        listed = c.call("GET", "/play/v1/turns?limit=20")[1]["items"][0]
        self.assertEqual((listed["id"], listed["corrected"]["code"]), (tid, "corrected"))
        # resuming past the voided it sent: corrected 1004, narration from 1005, committed after it
        resumed = c.events(f"/play/v1/turns/{tid}/events", last_event_id=1003)
        self.assertEqual(resumed[0][:2], (1004, "corrected"))
        self.assertEqual(resumed[0][2]["code"], "corrected")
        self.assertEqual(resumed[1][0], 1005)
        self.assertEqual([e[1] for e in resumed][-1], "committed")
        self.assertEqual("".join(e[2]["text"] for e in resumed if e[1] == "narration"), turn["narration"])
        ids = [e[0] for e in resumed]
        self.assertEqual(ids, sorted(set(ids)), "ids only rise")
        fresh = c.events(f"/play/v1/turns/{tid}/events")
        self.assertNotIn("voided", [e[1] for e in fresh])
        self.assertIn("corrected", [e[1] for e in fresh])
        # an ordinary turn never says corrected
        normal = self.run_turn(c, "看看")
        self.assertEqual(normal[1], "committed")
        self.assertNotIn("corrected", normal[2])
        normal_id = c.call("GET", "/play/v1/turns?limit=1")[1]["items"][0]["id"]
        self.assertNotEqual(normal_id, tid)
        self.assertNotIn("corrected", c.call("GET", f"/play/v1/turns/{normal_id}")[1]["turn"])

    def test_a_flag_names_its_zone_and_a_travel_raises_the_state_version(self):
        """RFC-0004 §2.4: one flag id set in two zones is two items; a travel counts in `state_version`."""
        c = self.player()
        committed = self.run_turn(c, "打聽消息")[2]
        self.assertEqual(committed["state"]["flags"], [{"id": "asked_around", "zone": "zone-001"}])
        status, data, _ = c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})
        self.assertEqual(data["me"]["state_version"], committed["state"]["state_version"] + 1)
        again = self.run_turn(c, "打聽消息")[2]
        self.assertEqual(again["state"]["flags"], [{"id": "asked_around", "zone": "zone-001"},
                                                   {"id": "asked_around", "zone": "zone-002"}])

    def test_a_first_step_that_is_open_to_all_counts_as_a_step(self):
        self.server.world.open_zones = {"zone-002"}
        c = self.player()
        travel = c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[1]["me"]["travel"]
        self.assertIn("zone-004", [d["zone_id"] for d in travel["destinations"]])

    def test_a_shortcut_does_not_advance_the_route(self):
        self.server.world.open_zones = {"zone-004"}
        c = self.player()
        travel = c.call("POST", "/play/v1/travel", {"zone_id": "zone-004"})[1]["me"]["travel"]
        self.assertIn("zone-002", [d["zone_id"] for d in travel["destinations"]])
        travel = c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[1]["me"]["travel"]
        self.assertTrue(next(d for d in travel["destinations"] if d["zone_id"] == "zone-004").get("direct"))

    def test_travel_gate(self):
        c = self.player()
        travel = c.call("GET", "/play/v1/me")[1]["me"]["travel"]
        self.assertEqual(travel, {"current": "zone-001",
                                  "destinations": [{"zone_id": "zone-002", "name": "北門外的小徑", "visited": False}]})
        # Not a destination (an unopened zone, a zone beyond the next one, the current one, nonsense): 422.
        nobody = Client(self.port)
        nobody.start_session("user-b")
        self.assertEqual(nobody.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[:2][0], 409)
        for zone in ("zone-003", "zone-004", "zone-001", "nowhere"):
            status, data, _ = c.call("POST", "/play/v1/travel", {"zone_id": zone})
            self.assertEqual((status, data["error"]["code"]), (422, "invalid_destination"), zone)
        self.assertEqual(c.call("POST", "/play/v1/travel", {"zone": "zone-002"})[0], 400)
        # CSRF is required.
        csrf, c.csrf = c.csrf, None
        self.assertEqual(c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[1]["error"]["code"], "csrf_failed")
        c.csrf = csrf
        # 200 with the updated /me: moved, opening of the new zone, the next open zone (skipping zone-003) offered.
        version = c.call("GET", "/play/v1/me")[1]["me"]["state_version"]
        status, data, _ = c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})
        self.assertEqual(status, 200, data)
        me = data["me"]
        self.assertEqual((me["location"]["zone"], me["opening"]["zone_name"]), ("zone-002", "北門外的小徑"))
        self.assertEqual(me["travel"], {"current": "zone-002", "destinations": [
            {"zone_id": "zone-001", "name": "起始廣場", "visited": True},
            {"zone_id": "zone-004", "name": "霧中的高塔", "visited": False}]})
        self.assertGreater(me["state_version"], version)
        self.assertEqual(c.call("GET", "/play/v1/me")[1]["me"], me, "the answer is the /me that follows")
        # A turn in progress: 409 turn_in_progress with its id; travel is no turn and is not queued.
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "等等"})[1]["turn"]["id"]
        status, data, _ = c.call("POST", "/play/v1/travel", {"zone_id": "zone-001"})
        self.assertEqual((status, data["error"]["code"], data["error"]["details"]["turn_id"]), (409, "turn_in_progress", tid))
        c.events(f"/play/v1/turns/{tid}/events")
        # Back to a visited zone: its opening shows again (換層後第一次讀 /me).
        me = c.call("POST", "/play/v1/travel", {"zone_id": "zone-001"})[1]["me"]
        self.assertEqual((me["location"]["zone"], me["opening"]["zone_name"]), ("zone-001", "起始廣場"))
        self.assertEqual([d["zone_id"] for d in me["travel"]["destinations"]], ["zone-002", "zone-004"])
        # A turn's suggestions come from the zone the player is in.
        committed = self.run_turn(c, "看看")[2]
        self.assertTrue(set(committed["suggestions"]) <= {"看看四周", "向守門人打聽消息", "到鐘樓下走走"}, committed)
        self.assertEqual(self.run_turn(c, "無建議")[2]["suggestions"], [])
        # First arrival by the gate is announced in readable words (〈區域名〉：…), never a flag id.
        texts = [a["text"] for a in c.call("GET", "/play/v1/announcements?limit=50")[1]["items"]]
        self.assertIn("北門外的小徑：有人第一次換區來到這裡。", texts)

    def test_support_answers_what_to_do(self):
        c = self.player()
        data = c.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "我不知道要做什麼"})[1]
        events = c.events(f"/play/v1/support/messages/{data['message']['id']}/events")
        self.assertIn("看看四周", events[-1][2]["text"])

    def test_one_support_message_at_a_time_and_a_failed_reply(self):
        c = self.player()
        first = c.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "怎麼登出？"})[1]
        status, data, _ = c.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "還有"})
        self.assertEqual((status, data["error"]["code"], data["error"]["details"]["message_id"]),
                         (409, "message_in_progress", first["message"]["id"]))
        c.events(f"/play/v1/support/messages/{first['message']['id']}/events")
        status, data, _ = c.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "請失敗"})
        self.assertEqual(status, 202)
        events = c.events(f"/play/v1/support/messages/{data['message']['id']}/events")
        self.assertEqual((events[-1][0], events[-1][1], events[-1][2]["error"]["code"]), (1, "failed", "support_unavailable"))
        listed = c.call("GET", "/play/v1/support/messages?limit=20")[1]["items"]
        self.assertEqual([(m["status"], m["reply"] is None, m["error"] is None) for m in listed],
                         [("answered", False, True), ("failed", True, False)])

    def test_one_support_message_by_its_id_and_message_not_found(self):
        c, d = self.player(), self.player("user-b", "阿禾")
        first = c.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "怎麼登出？"})[1]
        mid = first["message"]["id"]
        c.events(f"/play/v1/support/messages/{mid}/events")
        status, data, _ = c.call("GET", f"/play/v1/support/messages/{mid}")
        self.assertEqual((status, data["message"]["id"], data["message"]["status"]), (200, mid, "answered"))
        for who, path in ((d, f"/play/v1/support/messages/{mid}"), (c, "/play/v1/support/messages/m_nope")):
            status, data, _ = who.call("GET", path)
            self.assertEqual((status, data["error"]["code"]), (404, "message_not_found"))

    def test_dropped_stream_is_resumable(self):
        c = self.player()
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "斷線測試"})[1]["turn"]["id"]
        first = c.events(f"/play/v1/turns/{tid}/events")
        self.assertEqual(first[-1][1], "narration", "the stream was cut after the first segment")
        rest = c.events(f"/play/v1/turns/{tid}/events", last_event_id=first[-1][0])
        self.assertEqual(rest[-1][1], "committed")
        texts = [e[2]["text"] for e in first + rest if e[1] == "narration"]
        self.assertEqual("".join(texts), rest[-1][2]["narration"])

    def test_voids_and_cancel(self):
        c = self.player()
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "請作廢這回合"})[1]["turn"]["id"]
        events = c.events(f"/play/v1/turns/{tid}/events")
        self.assertNotIn("narration", [e[1] for e in events])
        self.assertEqual((events[-1][1], events[-1][2]["error"]["code"]), ("voided", "rule_violation"))
        self.assertEqual(c.call("DELETE", f"/play/v1/turns/{tid}")[1]["error"]["code"], "turn_finished")
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "等一下"})[1]["turn"]["id"]
        status, data, _ = c.call("DELETE", f"/play/v1/turns/{tid}")
        self.assertEqual((status, data["turn"]["status"], data["turn"]["error"]["code"]), (200, "voided", "cancelled"))
        self.assertIsNone(c.call("GET", "/play/v1/me")[1]["me"]["active_turn"])
        events = c.events(f"/play/v1/turns/{tid}/events")
        self.assertEqual((events[-1][0], events[-1][1]), (1003, "voided"))

    def test_cancelling_a_running_turn_is_202_and_ends_voided(self):
        server_world = self.server.world
        server_world.phantoms = 0
        server_world.speed = 100.0                                 # a slow action waits long enough to be seen running
        c = self.player()
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "很慢"})[1]["turn"]["id"]
        deadline = time.monotonic() + 5
        while c.call("GET", f"/play/v1/turns/{tid}")[1]["turn"]["status"] != "running":
            self.assertLess(time.monotonic(), deadline, "the turn never said it was running")
        status, data, _ = c.call("DELETE", f"/play/v1/turns/{tid}")
        self.assertEqual((status, data["turn"]["status"]), (202, "running"))
        events = c.events(f"/play/v1/turns/{tid}/events", last_event_id=1001)
        self.assertEqual((events[-1][1], events[-1][2]["error"]["code"]), ("voided", "cancelled"))

    def test_the_model_call_of_a_cancelled_turn_goes_on_and_no_turn_is_taken_until_it_returns(self):
        world = self.server.world
        world.phantoms, world.linger = 0, 40.0                    # (0.4 s at the speed of these tests)
        c = self.player()
        send = lambda action: c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": action})  # noqa: E731
        for _ in range(2):                                        # the second is taken at once
            tid = send("寫得很慢")[1]["turn"]["id"]
            while c.call("GET", f"/play/v1/turns/{tid}")[1]["turn"]["status"] != "running":
                pass
            self.assertEqual(c.call("DELETE", f"/play/v1/turns/{tid}")[0], 202)
            self.assertEqual(c.events(f"/play/v1/turns/{tid}/events")[-1][2]["error"]["code"], "cancelled")     # it ends at once
        status, data, _ = send("再一句")
        self.assertEqual((status, data["error"]["code"], data["error"]["details"]), (503, "server_busy", {"reason": "last_turn"}))
        time.sleep(0.45)
        self.assertEqual(send("再一句")[0], 202)

    def test_commit_unknown_then_the_world_decides(self):
        c = self.player()
        other = self.player("user-b", "Bram")
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "未知的結果"})[1]["turn"]["id"]
        seen = None
        for _ in range(500):
            turn = c.call("GET", f"/play/v1/turns/{tid}")[1]["turn"]
            if turn.get("commit_unknown"):
                seen = turn
                break
        self.assertIsNotNone(seen, "the turn said commit_unknown while running")
        self.assertEqual((seen["status"], seen["commit_unknown"]["code"]), ("running", "commit_unknown"))
        self.assertNotIn("narration", seen)
        status, data, _ = c.call("DELETE", f"/play/v1/turns/{tid}")
        self.assertEqual((status, data["error"]["code"]), (409, "commit_unknown"))
        # meanwhile the world is being opened again: another player's turn and travel wait (503 server_busy)
        status, data, headers = other.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看"})
        self.assertEqual((status, data["error"]["code"], headers["Retry-After"]), (503, "server_busy", "5"))
        self.assertEqual(other.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[1]["error"]["code"], "server_busy")
        events = c.events(f"/play/v1/turns/{tid}/events")
        self.assertEqual([e[1] for e in events][:2], ["started", "commit_unknown"])
        self.assertEqual(events[1][0], 1002)
        self.assertEqual(events[-1][1], "committed")
        self.assertNotIn("commit_unknown", c.call("GET", f"/play/v1/turns/{tid}")[1]["turn"])
        # with 失敗 too: the reopened world says it was not written → voided (internal)
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "未知失敗"})[1]["turn"]["id"]
        events = c.events(f"/play/v1/turns/{tid}/events")
        self.assertEqual((events[-1][0], events[-1][1], events[-1][2]["error"]["code"]), (1003, "voided", "internal"))
        self.assertIn("commit_unknown", [e[1] for e in events])

    def test_terminal_reconnect(self):
        c = self.player()
        tid = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看"})[1]["turn"]["id"]
        path = f"/play/v1/turns/{tid}/events"
        last = c.events(path)[-1][0]
        conn, res = c.raw("GET", path, headers={"Accept": "text/event-stream", "Last-Event-ID": str(last)})
        self.addCleanup(conn.close)
        self.addCleanup(res.close)
        self.assertEqual(res.status, 200)
        self.assertEqual(res.read(1), b"")

    def test_pause_before_creation(self):
        c = Client(self.port)
        c.start_session()
        c.call("POST", "/__dev/world", {"paused": True})
        status, data, _ = c.call("POST", "/play/v1/character", {"name": "艾琳"})
        self.assertEqual((status, data.get("error", {}).get("code")), (503, "world_paused"))
        self.assertEqual(c.call("GET", "/play/v1/me")[0], 404)

    def test_nonfinite(self):
        for x in (float("nan"), float("inf"), -float("inf")):
            with self.subTest(x=x):
                self.assertEqual(Client(self.port).call("POST", "/__dev/world", {"test": [x]})[0], 400)

    def test_paused_and_reopening_worlds(self):
        c = self.player()
        dev = Client(self.port)
        self.assertEqual(dev.call("POST", "/__dev/world", {"paused": True}, origin=False)[1], {"paused": True, "reopening": False})
        status, data, _ = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看"})
        self.assertEqual((status, data["error"]["code"]), (503, "world_paused"))
        self.assertEqual(c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[1]["error"]["code"], "world_paused")
        self.assertEqual(c.call("GET", "/play/v1/me")[0], 200, "reads go on")
        dev.call("POST", "/__dev/world", {"paused": False, "reopening": True}, origin=False)
        status, data, headers = c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看"})
        self.assertEqual((status, data["error"]["code"], data["error"]["retry_after"]), (503, "server_busy", 5))
        fresh = Client(self.port)
        fresh.start_session("user-b")
        self.assertEqual(fresh.call("POST", "/play/v1/character", {"name": "Bram"})[1]["error"]["code"], "server_busy")
        dev.call("POST", "/__dev/world", {"reopening": False}, origin=False)
        self.assertEqual(fresh.call("POST", "/play/v1/character", {"name": "Bram"})[0], 201)
        self.assertEqual(c.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看"})[0], 202)

    def test_turn_pages_follow_next(self):
        c = self.player()
        for i in range(5):
            self.run_turn(c, f"第 {i} 步")
        page = c.call("GET", "/play/v1/turns?limit=2")[1]
        self.assertEqual([t["seq"] for t in page["items"]], [5, 4])
        self.assertEqual(page["next"], 4)
        page = c.call("GET", f"/play/v1/turns?limit=2&before={page['next']}")[1]
        self.assertEqual(([t["seq"] for t in page["items"]], page["next"]), ([3, 2], 2))
        page = c.call("GET", f"/play/v1/turns?limit=2&before={page['next']}")[1]
        self.assertEqual(([t["seq"] for t in page["items"]], page["next"]), ([1], None))
        self.assertIsNone(c.call("GET", "/play/v1/turns?limit=5")[1]["next"])

    def test_other_players_turns_are_not_found(self):
        a = self.player("user-a", "艾琳")
        b = self.player("user-b", "Bram")
        tid = a.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "看看"})[1]["turn"]["id"]
        self.assertEqual(b.call("GET", f"/play/v1/turns/{tid}")[1]["error"]["code"], "turn_not_found")
        self.assertEqual(b.call("DELETE", f"/play/v1/turns/{tid}")[1]["error"]["code"], "turn_not_found")
        self.assertEqual(b.call("GET", f"/play/v1/turns/{tid}/events", headers={"Accept": "text/event-stream"})[0], 404)

    def test_session_says_whether_support_is_available_and_its_name(self):
        c = Client(self.port)
        self.assertEqual(c.start_session()["support"], {"available": True, "display_name": "客服"})
        off = make_server("127.0.0.1", 0, speed=0.01, phantoms=0, support=False)
        off.quiet = True
        threading.Thread(target=off.serve_forever, daemon=True).start()
        try:
            d = Client(off.server_address[1])
            self.assertEqual(d.start_session()["support"], {"available": False, "display_name": "客服"})
        finally:
            off.shutdown()
            off.server_close()

    def test_world_announcements_and_support(self):
        c = self.player()
        world = c.call("GET", "/play/v1/world")[1]["world"]
        self.assertEqual(set(world), {"world_id", "version", "clock", "weather", "highlights"})
        self.assertTrue(all(set(h) == {"id", "at", "text"} for h in world["highlights"]))
        character = c.call("GET", "/play/v1/character")[1]["character"]
        self.assertEqual(set(character), {"name", "appearance", "created_at"})
        self.assertEqual(set(c.call("GET", "/play/v1/me")[1]["me"]["character"]), {"name", "appearance"})
        ann = c.call("GET", "/play/v1/announcements?limit=20")[1]
        self.assertGreaterEqual(len(ann["items"]), 1)
        self.assertEqual(c.call("GET", f"/play/v1/announcements?after={ann['next']}&limit=20")[1]["items"], [])
        status, data, _ = c.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "怎麼登出？"})
        self.assertEqual(status, 202)
        events = c.events(f"/play/v1/support/messages/{data['message']['id']}/events")
        self.assertEqual(events[-1][1], "done")
        reply = "".join(e[2]["text"] for e in events if e[1] == "reply")
        listed = c.call("GET", "/play/v1/support/messages?limit=20")[1]["items"]
        self.assertEqual((listed[-1]["status"], listed[-1]["reply"]), ("answered", reply))

    def test_the_view_changes_with_the_sign_in_and_the_character(self):
        c = Client(self.port)
        first = c.start_session("user-a")["view"]
        self.assertEqual(c.call("GET", "/play/v1/me", headers={"X-Seed-View": first})[0], 404)
        status, data, _ = c.call("POST", "/play/v1/character", {"name": "艾琳"}, headers={"X-Seed-View": first})
        self.assertEqual((status, set(data)), (201, {"character", "view"}))
        made = data["view"]
        self.assertNotEqual(first, made)
        for method, path in (("GET", "/me"), ("GET", "/npcs"), ("GET", "/world"), ("GET", "/nowhere"), ("POST", "/travel"),
                             ("POST", "/auth/logout")):
            status, data, _ = c.call(method, f"/play/v1{path}", headers={"X-Seed-View": first})
            self.assertEqual((status, data["error"]["code"]), (409, "view_changed"), path)
        self.assertEqual(c.call("GET", "/play/v1/me", headers={"X-Seed-View": made})[1]["me"]["view"], made)
        self.assertEqual(c.call("GET", "/play/v1/session")[1]["session"]["view"], made)
        self.assertNotEqual(c.start_session("user-a")["view"], made)

    def test_passages_the_id_it_was_sent_with_npcs_and_here(self):
        c = Client(self.port)
        c.start_session("user-a")
        self.assertIsNone(c.call("GET", "/play/v1/world")[1]["here"])
        self.assertEqual(c.call("GET", "/play/v1/npcs")[1]["error"]["code"], "no_character")
        self.assertEqual(c.call("POST", "/play/v1/character", {"name": "艾琳"})[0], 201)
        cid = str(uuid.uuid4())
        accepted = c.call("POST", "/play/v1/turns", {"client_turn_id": cid, "action": "看看四周"})[1]["turn"]
        self.assertEqual(accepted["client_turn_id"], cid)
        self.assertNotIn("passages", accepted)
        committed = c.events(f"/play/v1/turns/{accepted['id']}/events")[-1][2]
        self.assertEqual(committed["passages"], [{"kind": "narration", "text": committed["narration"]}])
        turn = c.call("GET", "/play/v1/turns")[1]["items"][0]
        self.assertEqual((turn["client_turn_id"], turn["passages"]), (cid, committed["passages"]))
        self.assertEqual(c.call("GET", "/play/v1/npcs")[1], {"zone": "zone-001", "npcs": []})
        self.assertEqual(c.call("GET", "/play/v1/world")[1]["here"]["zone"], "zone-001")
        self.assertEqual(c.call("POST", "/play/v1/travel", {"zone_id": "zone-002"})[0], 200)
        world = c.call("GET", "/play/v1/world")[1]
        self.assertEqual((world["here"]["zone"], world["here"]["weather"]), ("zone-002", None))
        self.assertNotEqual(world["here"]["period"], world["world"]["clock"]["period"])

    def test_a_sign_in_ends_on_a_page_of_the_list_only(self):
        self.server.world.return_paths = ("/scenes/harbor/?seed=1",)
        for asked, ends in (("?return_to=%2Fscenes%2Fharbor%2F%3Fseed%3D1", "/scenes/harbor/?seed=1"), ("", "/"),
                            ("?return_to=%2Felsewhere", "/"), ("?return_to=https%3A%2F%2Felsewhere.test%2F", "/"),
                            ("?return_to=%2Fscenes%2Fharbor%2F%3Fseed%3D1&return_to=%2F", "/")):
            c = Client(self.port)
            _, _, headers = c.call("GET", f"/play/v1/auth/login{asked}", origin=False)
            state = parse_qs(urlsplit(headers["Location"]).query)["state"][0]
            _, _, headers = c.call("GET", f"/play/v1/auth/callback?code=user-a&state={state}", origin=False)
            self.assertEqual(headers["Location"], ends, asked)
            _, _, headers = c.call("GET", f"/play/v1/auth/login{asked}", origin=False)          # and one that comes to nothing
            state = parse_qs(urlsplit(headers["Location"]).query)["state"][0]
            _, _, headers = c.call("GET", f"/play/v1/auth/callback?error=access_denied&state={state}", origin=False)
            self.assertEqual(headers["Location"], ends + ("&" if "?" in ends else "?") + "login_error=denied", asked)

    def test_logout(self):
        c = self.player()
        status, _, headers = c.call("POST", "/play/v1/auth/logout")
        self.assertEqual(status, 204)
        self.assertIn("Max-Age=0", headers["Set-Cookie"])
        self.assertEqual(c.call("GET", "/play/v1/me")[0], 401)

    def test_dev_controls_are_only_open_with_the_flag(self):
        off = make_server("127.0.0.1", 0, speed=0.01, phantoms=0)
        off.quiet = True
        threading.Thread(target=off.serve_forever, daemon=True).start()
        try:
            port = off.server_address[1]
            d = Client(port)
            status, body, _ = d.call("POST", "/__dev/world", {"paused": True}, origin=False)
            self.assertEqual((status, body), (404, "Not found\n"))
            self.assertFalse(off.world.paused)
            self.assertTrue(off.world.reopening is False)
        finally:
            off.shutdown()
            off.server_close()
        d = Client(self.port)
        self.assertEqual(d.call("POST", "/__dev/world", {"paused": True}, origin=False)[0], 200)

    def test_errors_and_methods(self):
        c = self.player()
        self.assertEqual(c.call("OPTIONS", "/play/v1/me")[0], 405)
        self.assertEqual(c.call("GET", "/play/v1/nearby")[1]["error"]["code"], "not_found")
        status, data, _ = c.call("POST", "/play/v1/turns", {"client_turn_id": "x", "action": "   "})
        self.assertEqual(data["error"]["code"], "invalid_action")
        self.assertEqual(c.call("POST", "/play/v1/turns", {"client_turn_id": "y", "action": "1\n2\n3\n4\n5\n6"})[1]["error"]["code"],
                         "invalid_action")
        self.assertEqual(c.call("POST", "/play/v1/turns", {"client_turn_id": "z", "action": "x" * 9000})[0], 413)


class NameKeyTest(unittest.TestCase):
    """The fake compares names as seed-server does. It runs with nothing installed, so it holds a copy of the rule; here, in the
    checkout, the copy is held to the rule itself."""

    def test_it_is_the_servers_rule_for_every_character(self):
        sources = str(Path(__file__).resolve().parents[3] / "sdk" / "python" / "theseed-core" / "src")
        sys.path.insert(0, sources)
        self.addCleanup(sys.path.remove, sources)
        from theseed.core.text import fold_name
        every = [chr(cp) for cp in range(0x110000) if not 0xD800 <= cp <= 0xDFFF]
        for by in ("x", "カ", " "):                        # (alone, after a letter that takes a mark, and among spaces)
            for start in range(0, len(every), 64):
                text = by.join(every[start:start + 64]) + by
                if name_key(text) != fold_name(text):
                    self.fail([f"U+{ord(ch):04X}" for ch in every[start:start + 64] if name_key(by + ch + by) != fold_name(by + ch + by)])
        for case in (*NAME_CASES["accept"], *NAME_CASES["reject"]):
            self.assertEqual(name_key(case["name"]), fold_name(case["name"]), case)

    def test_a_mark_that_belongs_to_no_letter_is_in_no_name(self):
        for name in ("Adminﾞ", "ＧＭﾟ", "Admin-ﾞ", "ﾞ-Admin", "a-ﾞ-b"):
            self.assertEqual(check_name(name, ["GM", "Admin", "System"]), (None, "format"), name)
        for name in ("Adminﾞ", "ＧＭﾟ", "Systemﾞ"):            # (nor does it make another one of it: a name of before)
            self.assertIn(name_key(name), ("gm", "admin", "system"), name)
        self.assertEqual(name_key("ｶﾞｲ"), name_key("ガイ"))
        self.assertNotEqual(name_key("ｶﾞｲ"), name_key("カイ"))


class FakeConsentTest(unittest.TestCase):
    """--consent: /me.consent and PUT /play/v1/me/consent as seed-server answers them with play.consent on; off, the
    route is a 404 and /me holds no consent."""

    def serve(self, **options):
        server = make_server("127.0.0.1", 0, speed=0.01, phantoms=0, ping_seconds=0.2, dev_controls=True, **options)
        server.quiet = True
        threading.Thread(target=server.serve_forever, daemon=True).start()
        self.addCleanup(server.server_close)
        self.addCleanup(server.shutdown)
        return server.server_address[1]

    def player(self, port):
        c = Client(port)
        c.start_session("user-a")
        self.assertEqual(c.call("POST", "/play/v1/character", {"name": "艾琳"})[0], 201)
        return c

    def test_version_type(self):
        c = self.player(self.serve(consent=True))
        for version in (True, 1.0, 0, None):
            with self.subTest(version=version):
                self.assertEqual(c.call("PUT", "/play/v1/me/consent", {"collect": True, "version": version})[0], 400)

    def test_decline_without_character(self):
        c = Client(self.serve(consent=True))
        c.start_session()
        self.assertEqual(c.call("PUT", "/play/v1/me/consent", {"collect": True})[0], 404)
        status, data, _ = c.call("PUT", "/play/v1/me/consent", {"collect": False})
        self.assertEqual(status, 200)
        self.assertIsNone(data["me"])
        self.assertEqual(data["consent"]["state"], "declined")

    def test_off_there_is_no_consent_and_no_route(self):
        c = self.player(self.serve())
        self.assertNotIn("consent", c.call("GET", "/play/v1/me")[1]["me"])
        status, data, _ = c.call("PUT", "/play/v1/me/consent", {"collect": True})
        self.assertEqual((status, data["error"]["code"]), (404, "not_found"))

    def test_on_unanswered_then_each_answer_and_asked_again_for_a_new_version(self):
        port = self.serve(consent=True)
        c = self.player(port)
        consent = c.call("GET", "/play/v1/me")[1]["me"]["consent"]
        self.assertEqual((consent["state"], consent["version"], consent["current_version"]), ("unanswered", None, 1))
        self.assertTrue(consent["question"] and consent["notice"])
        status, data, _ = c.call("PUT", "/play/v1/me/consent", {"collect": True})
        self.assertEqual((status, data["me"]["consent"]["state"]), (200, "granted"))
        self.assertEqual(c.call("PUT", "/play/v1/me/consent", {"collect": False})[1]["me"]["consent"]["state"],
                         "declined")
        for body in ({"collect": "yes"}, {}, {"collect": True, "x": 1}):
            self.assertEqual(c.call("PUT", "/play/v1/me/consent", body)[0], 400, body)
        status, data, _ = c.call("PUT", "/play/v1/me/consent", {"collect": True}, headers={"X-Seed-CSRF": "wrong"})
        self.assertEqual((status, data["error"]["code"]), (403, "csrf_failed"))
        self.assertEqual(c.call("POST", "/__dev/world", {"consent_version": 2})[1]["consent_version"], 2)
        consent = c.call("GET", "/play/v1/me")[1]["me"]["consent"]
        self.assertEqual((consent["state"], consent["version"], consent["current_version"]), ("unanswered", 1, 2))


if __name__ == "__main__":
    unittest.main(verbosity=1)
