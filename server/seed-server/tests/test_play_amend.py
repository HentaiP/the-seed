#!/usr/bin/env python3
"""The play API for scene clients (RFC-0004 §2.15 to §2.17) and the NPCs an author marks as publicly known, offline: the
turn object's `client_turn_id`, the view a request says it is for (`X-Seed-View`), a turn's passages, the zone a player is
in (`here`), where a sign-in ends (`return_to`) and the NPCs a player has met (`/npcs`).

    python server/seed-server/tests/test_play_amend.py
"""

from __future__ import annotations

import ast
import contextlib
import copy
import http.client
import json
import random
import shutil
import sys
import threading
import time
import unittest
import unittest.mock
import urllib.parse
import uuid
from dataclasses import replace
from pathlib import Path

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

from test_play import (OPENINGS, ORIGIN, PACK, REDIRECT, EchoSupport, PlayCase, all_headers, header, headers_of,  # noqa: E402
                       plan, scene)
from test_play_align import AlignCase, CommitState as _CommitState, EndsRefused as _EndsRefused, wait_for  # noqa: E402

from theseed_server import app as server_app  # noqa: E402
from theseed_server import play as play_module  # noqa: E402
from theseed_server import play_http  # noqa: E402
from theseed.pack.auditing import audit  # noqa: E402
from theseed.world import World  # noqa: E402
from theseed_server.settings import PlayAuth, PlayConsent, PlayPresence, PresenceScene, RateLimits, play_from_config  # noqa: E402


# --------------------------------------------------------------------------- a turn says which request it is (§2.1)


class ClientTurnId(AlignCase):
    def test_a_turn_says_the_id_it_was_sent_with_in_every_state(self):
        self.start()
        a = self.player("1001", "阿石")
        old = self.play_turn(a, "#look 看看")
        reached, release = self.model.hold("#look")
        cid = str(uuid.uuid4())
        status, _, _, body = self.act(a, "#look 看看", cid)
        self.assertEqual((status, body["turn"]["client_turn_id"]), (202, cid))
        self.assertTrue(reached.wait(10))
        turn_id = body["turn"]["id"]
        self.assertEqual((self.turn(a, turn_id)["status"], self.turn(a, turn_id)["client_turn_id"]), ("running", cid))
        release.set()
        done = self.wait_turn(a, turn_id)
        self.assertEqual((done["status"], done["client_turn_id"]), ("committed", cid))
        void = self.play_turn(a, "#bad 敲鐘")
        self.assertEqual(void["status"], "voided")
        # the same words were played before: only the id tells which of the two this request's is
        items = a.call("GET", "/play/v1/turns")[3]["items"]
        self.assertEqual([t["id"] for t in items if t["client_turn_id"] == cid], [turn_id])
        self.assertEqual(len({t["client_turn_id"] for t in items}), 3)
        self.assertNotEqual(old["client_turn_id"], cid)
        self.restart()
        self.assertEqual([t["client_turn_id"] for t in a.call("GET", "/play/v1/turns")[3]["items"]],
                         [t["client_turn_id"] for t in items])

    def test_it_is_the_value_as_it_was_sent(self):
        """The id is compared as a UUID, and given back as the client wrote it: it looks for its own words."""
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4()).upper()
        _, _, _, body = self.act(a, "#look 看看", cid)
        self.assertEqual(body["turn"]["client_turn_id"], cid)
        self.assertEqual(self.wait_turn(a, body["turn"]["id"])["client_turn_id"], cid)
        status, _, _, again = self.act(a, "#look 看看", cid.lower())
        self.assertEqual((status, again["turn"]["id"], again["turn"]["client_turn_id"]), (200, body["turn"]["id"], cid))

    def test_a_uuid_written_another_way_is_refused(self):
        """It is kept and told as it was sent, so it is 36 characters: what a lenient reader takes besides would fill the
        player's file of turns."""
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4())
        for bad in (cid.replace("-", ""), "{%s}" % cid, "urn:uuid:" + cid, "-" * 7900 + cid.replace("-", ""), cid + "\n", " " + cid,
                    cid[:-1], cid + "0", cid[:-1] + "g", cid[:-1] + "\uff11", cid.replace("-", "_"), cid[1:9] + cid[0] + cid[9:], ""):
            with self.subTest(bad[:60]):
                self.assertNotEqual(bad, cid)
                self.assert_error(self.act(a, "#look 看看", bad or " "), 400, "bad_request")
        self.assertEqual(self.service.turns.get(a.player_id, []), [])
        self.assert_error(self.act(self.login("1002"), "#look 看看", cid.replace("-", "")), 400, "bad_request")
        mixed = cid[:18].upper() + cid[18:]
        self.assertEqual(self.act(a, "#look 看看", mixed)[3]["turn"]["client_turn_id"], mixed)

    def test_one_taken_before_an_upgrade_is_found_however_it_is_written(self):
        """A server of before took any UUID and kept it as one is written: the client that never had its answer sends the very
        same again, and gets the turn; it makes no new one, nor does another id written so."""
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4())
        turn = self.play_turn(a, "#look 看看")
        self.stopper()
        data = json.loads(self.turns_file(a).read_text("utf-8"))
        for key in ("format", "passages", "narration_sha256", "passages_sha256", "client_turn_id_sent"):
            data["turns"][-1].pop(key, None)
        data["turns"][-1]["client_turn_id"] = cid             # as that server kept `{...}`, no dashes, urn:uuid:
        self.turns_file(a).write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.start()
        for sent in (cid.replace("-", ""), cid.replace("-", "").upper(), "{%s}" % cid, "urn:uuid:" + cid, cid.upper()):
            with self.subTest(sent):
                status, _, _, body = self.act(a, "#look 看看", sent)
                self.assertEqual((status, body["turn"]["id"], body["turn"]["client_turn_id"]), (200, turn["id"], cid))
                self.assert_error(self.act(a, "#look 別的", sent), 409, "idempotency_conflict")
        self.clock[0] += 24 * 3600 + 1                       # no longer compared: not taken as a new one either
        a = self.login("1001")
        self.assert_error(self.act(a, "#look 看看", cid.replace("-", "")), 400, "bad_request")
        self.assertEqual(len(self.service.turns[a.player_id]), 1)


# --------------------------------------------------------------------------- whose page a request comes from (§2.5)


#: one request for every method of every route below /play/v1 that asks for a session: (kind, method) -> (path, body).
#: `{turn}` and `{message}` are ids of the player who is signed in now. A route that is not here fails the first test
ENDPOINTS = {
    ("logout", "POST"): ("/play/v1/auth/logout", None),
    ("session", "GET"): ("/play/v1/session", None),
    ("character", "GET"): ("/play/v1/character", None),
    ("character", "POST"): ("/play/v1/character", {"name": "新來的人"}),
    ("me", "GET"): ("/play/v1/me", None),
    ("consent", "PUT"): ("/play/v1/me/consent", {"collect": True}),
    ("turns", "GET"): ("/play/v1/turns", None),
    ("turns", "POST"): ("/play/v1/turns", {"client_turn_id": "7b0d3c1e-0000-4000-8000-000000000001", "action": "#look 看看"}),
    ("turn", "GET"): ("/play/v1/turns/{turn}", None),
    ("turn", "DELETE"): ("/play/v1/turns/{turn}", None),
    ("turn_events", "GET"): ("/play/v1/turns/{turn}/events", None),
    ("travel", "POST"): ("/play/v1/travel", {"zone_id": "zone-b"}),
    ("hunts", "POST"): ("/play/v1/hunts", {"foe": "大石蟹"}),
    ("hunt_won", "POST"): ("/play/v1/hunts/{hunt}/won", None),
    ("drinks", "POST"): ("/play/v1/drinks", {"id": "7b0d3c1e-0000-4000-8000-000000000003"}),
    ("fell", "POST"): ("/play/v1/fell", {"night": "n"}),
    ("learned", "POST"): ("/play/v1/learned", {"what": "swing"}),
    ("npcs", "GET"): ("/play/v1/npcs", None),
    ("world", "GET"): ("/play/v1/world", None),
    ("announcements", "GET"): ("/play/v1/announcements", None),
    ("messages", "GET"): ("/play/v1/support/messages", None),
    ("messages", "POST"): ("/play/v1/support/messages",
                           {"client_message_id": "7b0d3c1e-0000-4000-8000-000000000002", "text": "你好"}),
    ("message", "GET"): ("/play/v1/support/messages/{message}", None),
    ("message_events", "GET"): ("/play/v1/support/messages/{message}/events", None),
    ("presence", "GET"): ("/play/v1/presence", None),        # a WebSocket: past the entrance, `test_play_presence.py`
}
#: the two that are a browser's own navigation and ask for no session
SIGN_IN = {"/play/v1/auth/login", "/play/v1/auth/callback"}


class ViewCase(AlignCase):
    def view(self, client) -> str:
        status, _, _, body = client.call("GET", "/play/v1/session")
        self.assertEqual(status, 200, body)
        client.csrf = body["session"]["csrf"]
        return body["session"]["view"]

    def ask(self, client, method: str, path: str, body=None, *, views=(), csrf: str | None = None, timeout=10):
        """One request with each of `views` as an X-Seed-View header of its own: (status, headers, bytes)."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            data = None if body is None else json.dumps(body, ensure_ascii=False).encode("utf-8")
            connection.putrequest(method, path)
            connection.putheader("Cookie", f"__Host-seed_play={client.cookie}")
            for view in views:
                connection.putheader("X-Seed-View", view)
            if method != "GET":
                connection.putheader("Origin", ORIGIN)
                connection.putheader("X-Seed-CSRF", client.csrf if csrf is None else csrf)
            if data is not None:
                connection.putheader("Content-Type", "application/json")
                connection.putheader("Content-Length", str(len(data)))
            connection.endheaders(data)
            answer = connection.getresponse()
            return answer.status, headers_of(answer), answer.read()
        finally:
            connection.close()

    def assert_changed(self, answer) -> None:
        """409 view_changed, and nothing else said: no other key, no limit of anyone, no new cookie; it was compared."""
        status, got, payload = answer
        self.assertEqual(self.checked(answer), ["1"])
        self.assertEqual(status, 409, payload)
        error = json.loads(payload)["error"]
        self.assertEqual((error["code"], set(error)), ("view_changed", {"code", "message", "request_id"}))
        self.assertEqual([k for k, _ in got if k.startswith("ratelimit") or k == "set-cookie"], [])

    @staticmethod
    def checked(answer) -> list[str]:
        """Every X-Seed-View-Checked header of an answer (`ask`)."""
        return [value for name, value in answer[1] if name == "x-seed-view-checked"]

    def kept(self) -> dict:
        """Every file of the play API but the sessions' times, and the counts that are only in memory."""
        root = self.base / "data" / "play"
        files = {str(p.relative_to(root)): p.read_bytes() for p in sorted(root.rglob("*"))
                 if p.is_file() and p.name != "sessions.json" and "memory" not in p.parts and not p.name.endswith(".lock")}
        service = self.service
        windows = {name: {k: list(q) for k, q in getattr(service, name).events.items() if q}
                   for name in ("turn_minute", "support_minute", "reads", "characters", "travels", "hunt_minute", "consent_changes",
                                "name_failures", "voids", "refunds", "support_failures", "support_refunds", "auth_failures")}
        return {"files": files, "windows": windows, "sessions": set(service.sessions), "streams": service.streams_total}

    def start_all(self, **play):
        """Every route on, and every limit counted."""
        self.support = EchoSupport()
        presence = PlayPresence(enabled=True, scenes=(("quay", PresenceScene(("zone-a",), (-9.0, -9.0, 9.0, 9.0))),), max_people=8)
        return self.start(consent=PlayConsent(enabled=True), presence=presence, rate_limits=RateLimits(enabled=True), hunts=True, loop=True, **play)


class ViewAtTheEntrance(ViewCase):
    def test_every_route_is_in_the_table(self):
        """A new endpoint has to be written into ENDPOINTS, and so is asked with another player's view below."""
        self.assertEqual({(kind, method) for _, kind, methods in play_http.ROUTES for method in methods}, set(ENDPOINTS))
        for (kind, method), (path, _) in ENDPOINTS.items():
            sample = path.format(turn="t_1", message="m_1", hunt="h_1")
            self.assertEqual([(k, method in m) for r, k, m in play_http.ROUTES if r.match(sample)], [(kind, True)])

    def test_no_path_is_answered_beside_the_table(self):
        """Every path the routes' module and the server's name below /play/v1 is in ROUTES or one of the two sign-in
        navigations: an answer given before the entrance's checks would have to be named here."""
        named = set()
        for module in (play_http, server_app):
            for node in ast.walk(ast.parse(Path(module.__file__).read_text("utf-8"))):
                if isinstance(node, ast.Constant) and isinstance(node.value, str) and node.value.startswith("/play/v1/") \
                        and " " not in node.value:
                    named.add(node.value)
        self.assertEqual({path for path in named if not any(r.match(path) for r, _, _ in play_http.ROUTES)}, SIGN_IN)

    def two_players(self, characters: bool):
        """(A's view, the browser now signed in as B, B's ids, B's words) with or without characters."""
        a, b = self.login("1001"), self.login("1002", "另一位")
        ids = {"turn": "t_1", "message": "m_1", "hunt": "h_1"}
        if characters:
            for client, name in ((a, "阿石"), (b, "小滿")):
                self.assertEqual(client.call("POST", "/play/v1/character", {"name": name})[0], 201)
            ids["turn"] = self.play_turn(b, "#look 小滿四處看看")["id"]
        message = b.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "小滿的問題"})[3]
        ids["message"] = message["message"]["id"]
        self.wait_message(b, ids["message"])
        return self.view(a), b, ids, ["小滿", b.player_id, b.csrf, ids["turn"] if characters else b.player_id, "另一位"]

    def test_another_players_page_gets_nothing_and_does_nothing_at_any_endpoint(self):
        for characters in (True, False):
            self.start_all()
            old, b, ids, words = self.two_players(characters)
            mine = self.view(b)
            before = self.kept()
            for (kind, method), (path, body) in ENDPOINTS.items():
                for name, views in {"the other player's": [old], "none that exists": ["x"], "an empty one": [""],
                                    "their own, twice": [mine, mine], "their own and the other's": [mine, old]}.items():
                    with self.subTest(f"{method} {kind}: {name}", characters=characters):
                        answer = self.ask(b, method, path.format(**ids), body, views=views)
                        self.assert_changed(answer)
                        said = answer[2].decode("utf-8") + repr(answer[1])
                        self.assertEqual([w for w in words if w in said], [])
            self.assertEqual(self.kept(), before)
            self.assertEqual(self.view(b), mine)
            self.stopper()
            shutil.rmtree(self.base / "data")

    def test_no_handler_is_reached(self):
        """Whatever a handler would do, a request of another view never gets to one; nor to a path that is no route."""
        self.start_all()
        old, b, ids, _ = self.two_players(True)
        routes, reached = self.app.play_routes, []
        for kind in {kind for kind, _ in ENDPOINTS}:
            setattr(routes, f"do_{kind}", lambda *a, kind=kind, **kw: reached.append(kind))
        for (_, method), (path, body) in ENDPOINTS.items():
            self.assert_changed(self.ask(b, method, path.format(**ids), body, views=[old]))
        self.assert_changed(self.ask(b, "GET", "/play/v1/nothing", views=[old]))
        self.assert_changed(self.ask(b, "PATCH", "/play/v1/me", {}, views=[old]))
        self.assertEqual(reached, [])
        # the CSRF token of the page's own player does not come first: it is the view that is wrong
        self.assert_changed(self.ask(b, "POST", "/play/v1/turns", {}, views=[old], csrf="x"))

    def test_head_and_options_are_405_whoever_asks_and_say_no_more(self):
        self.start_all()
        old, b, ids, _ = self.two_players(True)
        view = self.view(b)
        paths = {path.format(**ids) for path, _ in ENDPOINTS.values()} | {"/play/v1/nothing"}
        for method in ("HEAD", "OPTIONS"):
            for path in sorted(paths):
                for name, views in {"theirs": [view], "another's": [old], "theirs, twice": [view, view], "none": []}.items():
                    with self.subTest(f"{method} {path}: {name}"):
                        status, got, _ = answer = self.ask(b, method, path, views=views)
                        self.assertEqual((status, self.checked(answer)), (405, []))
                        self.assertTrue(header(got, "allow"))
                        self.assertEqual([k for k, _ in got if k.startswith("ratelimit") or k == "set-cookie"], [])

    def test_the_view_of_now_and_no_view_are_answered_as_before(self):
        self.start_all()
        _, b, ids, _ = self.two_players(True)
        for (kind, method), (path, body) in ENDPOINTS.items():
            if kind in ("logout", "message_events", "turn_events", "presence") or method != "GET":
                continue
            with self.subTest(kind):
                view = self.view(b)
                with_it = self.ask(b, method, path.format(**ids), body, views=[view])
                without = self.ask(b, method, path.format(**ids), body)
                self.assertEqual((with_it[0], with_it[2]), (200, without[2]))
                self.assertEqual((self.checked(with_it), self.checked(without)), (["1"], []))
        view = self.view(b)
        self.assertEqual(self.ask(b, "POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "#look 看"},
                                  views=[view])[0], 202)

    def test_an_answer_says_that_the_view_was_compared(self):
        """X-Seed-View-Checked is on every answer after the comparison, whatever it says, and on no other: a page whose
        header was lost on the way (a proxy that drops it) finds out."""
        self.support = EchoSupport()
        self.start_all()
        _, b, ids, _ = self.two_players(True)
        view = self.view(b)
        turns = {"client_turn_id": str(uuid.uuid4()), "action": "#look 看"}
        for name, wants, (method, path, body), more in (
                ("written", 202, ("POST", "/play/v1/turns", turns), {}),
                ("no content of its own", 404, ("GET", "/play/v1/turns/t_none", None), {}),
                ("no route", 404, ("GET", "/play/v1/nothing", None), {}),
                ("no such method", 405, ("PATCH", "/play/v1/me", {}), {}),
                ("no token", 403, ("POST", "/play/v1/travel", {"zone_id": "zone-b"}), {"csrf": "x"}),
                ("not what is taken", 422, ("POST", "/play/v1/travel", {"zone_id": "zone-x"}), {}),
                ("a turn's stream", 200, ("GET", f"/play/v1/turns/{ids['turn']}/events", None), {}),
                ("a message's stream", 200, ("GET", f"/play/v1/support/messages/{ids['message']}/events", None), {})):
            with self.subTest(name):
                with_it = self.ask(b, method, path, body, views=[view], **more)
                self.assertEqual((with_it[0], self.checked(with_it)), (wants, ["1"]), with_it[2])
                without = self.ask(b, method, path, body, **more)
                self.assertEqual(self.checked(without), [])
                if name == "written":             # the ones after it are not told that it is in progress
                    self.wait_turn(b, json.loads(with_it[2])["turn"]["id"])
        self.service.npcs_view = lambda pid: 1 / 0
        failed = self.ask(b, "GET", "/play/v1/npcs", views=[view])
        self.assertEqual((failed[0], self.checked(failed)), (500, ["1"]))
        # never compared: HEAD and OPTIONS (405 whatever they say), a sign-in, and a request without a session
        for method in ("HEAD", "OPTIONS"):
            self.assertEqual(self.checked(self.ask(b, method, "/play/v1/turns", views=[view])), [])
        self.assertEqual(self.checked(self.ask(b, "GET", "/play/v1/auth/login", views=[view])), [])
        b.cookie = "x"
        refused = self.ask(b, "GET", "/play/v1/me", views=[view])
        self.assertEqual((refused[0], self.checked(refused)), (401, []))

    def test_the_next_request_of_a_connection_says_its_own(self):
        """A proxy may send many requests over one connection."""
        self.start()
        a = self.player("1001", "阿石")
        view = self.view(a)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        got = []
        for path, headers in (("/play/v1/me", {"X-Seed-View": view}), ("/play/v1/me", {}), ("/play/v1/me", {"X-Seed-View": view}),
                              ("/health", {"X-Seed-View": view})):
            connection.request("GET", path, headers={"Cookie": f"__Host-seed_play={a.cookie}", **headers})
            sock = connection.sock
            answer = connection.getresponse()
            answer.read()
            got.append((answer.status, answer.getheader("X-Seed-View-Checked"), connection.sock is sock))
        self.assertEqual(got[:3], [(200, "1", True), (200, None, True), (200, "1", True)])
        self.assertEqual(got[3][1], None)

    def test_a_view_is_no_credential(self):
        self.start()
        a = self.player("1001", "阿石")
        view = self.view(a)
        self.assert_error(self.call("GET", "/play/v1/me", headers={"X-Seed-View": view}), 401, "unauthenticated")
        self.assert_error(a.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "#look"},
                                 csrf=False, headers={"X-Seed-View": view}), 403, "csrf_failed")
        self.discord.members.pop("1001")
        self.clock[0] += 7 * 3600
        self.service.recheck_members()
        self.assert_error(a.call("GET", "/play/v1/me", headers={"X-Seed-View": view}), 403, "not_member")
        self.assert_error(a.call("GET", "/play/v1/me", headers={"X-Seed-View": "x"}), 403, "not_member")
        self.assert_changed(self.ask(a, "POST", "/play/v1/auth/logout", views=["x"]))
        self.assertEqual(self.ask(a, "POST", "/play/v1/auth/logout", views=[view])[0], 204)


class ViewAndTheCaps(ViewCase):
    """The hourly caps (voids, refunds, names met, failed creations) and a page of another view: it fills none of them, and
    what it is told is that the view changed, never that one of them is full."""

    def test_a_page_of_another_view_fills_no_cap(self):
        self.start_all()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.login("1003")
        old, before = self.view(a), self.kept()["windows"]
        for _ in range(45):                       # past every cap, were they counted
            turn = {"client_turn_id": str(uuid.uuid4()), "action": "#look 找阿石"}
            self.assert_changed(self.ask(b, "POST", "/play/v1/turns", turn, views=[old]))
            self.assert_changed(self.ask(c, "POST", "/play/v1/character", {"name": "老船家"}, views=[old]))
        self.assertEqual(self.kept()["windows"], before)
        self.assertEqual(self.ask(b, "POST", "/play/v1/turns", turn, views=[self.view(b)])[0], 202)
        self.assertEqual(self.ask(c, "POST", "/play/v1/character", {"name": "老船家"}, views=[self.view(c)])[0], 422)
        self.assertEqual(self.service.name_failures.remaining(c.player_id, self.clock[0]), 19)

    def test_it_is_told_before_a_cap_that_is_full(self):
        self.start_all()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.login("1003")
        old, now = self.view(a), self.clock[0]
        for window, client in ((self.service.voids, b), (self.service.support_failures, b), (self.service.name_failures, c)):
            while window.retry_after(client.player_id, now) is None:
                window.take(client.player_id, now)
        for client, path, body in ((b, "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "#look 看看"}),
                                   (b, "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "在嗎"}),
                                   (c, "/play/v1/character", {"name": "晨星"})):
            with self.subTest(path):
                self.assert_changed(self.ask(client, "POST", path, body, views=[old]))
                full = self.ask(client, "POST", path, body, views=[self.view(client)])
                self.assertEqual((full[0], json.loads(full[2])["error"]["code"]), (429, "rate_limited"))

    def test_a_page_of_before_a_reset_fills_none_for_the_character_after_it(self):
        self.start_all()
        a = self.player("1001", "阿石")
        old = self.view(a)
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        before = self.kept()["windows"]
        for _ in range(3):
            self.assert_changed(self.ask(a, "POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "#bad 讓潮鐘響"},
                                         views=[old]))
        self.assertEqual(self.kept()["windows"], before)
        self.assertEqual(self.service.turns[a.player_id], [])


class ViewOfACharacter(ViewCase):
    def test_what_changes_it_and_what_does_not(self):
        """The clock stands still: a character made again under the same name has the same time."""
        self.start()
        a = self.login("1001")
        views = [self.view(a)]
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        views.append(self.view(a))
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        views.append(self.view(a))
        again = self.login("1001")
        views.append(self.view(again))
        self.assertEqual(len(set(views)), 4)
        self.assertTrue(all(isinstance(v, str) and len(v) >= 32 for v in views), views)
        for old in views[:2]:
            self.assert_changed(self.ask(a, "GET", "/play/v1/me", views=[old]))
        self.assert_changed(self.ask(again, "GET", "/play/v1/me", views=[views[2]]))
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual(me["view"], views[2])
        self.restart()
        self.assertEqual((self.view(a), self.view(again)), tuple(views[2:]))
        self.service.move_player(a.player_id, "zone-b")
        self.assertEqual(self.view(a), views[2])

    def test_the_answer_of_a_character_made_says_the_new_one(self):
        """Making a character ends the view the request was sent with: the 201 says the one after it, and no other answer
        that holds the character does."""
        self.start()
        a = self.login("1001")
        before = self.view(a)
        status, _, payload = self.ask(a, "POST", "/play/v1/character", {"name": "阿石"}, views=[before])
        made = json.loads(payload)
        self.assertEqual((status, set(made)), (201, {"character", "view", "character_generation"}))
        self.assertNotIn("view", made["character"])
        self.assertNotEqual(made["view"], before)
        self.assertEqual(self.ask(a, "GET", "/play/v1/me", views=[made["view"]])[0], 200)
        self.assertEqual(self.view(a), made["view"])
        self.assertEqual(set(a.call("GET", "/play/v1/character")[3]), {"character"})
        self.assertEqual(set(a.call("GET", "/play/v1/character")[3]["character"]), set(made["character"]))
        for name in ("阿石", "小滿"):                 # refused: nothing changed, and nothing is said
            answer = a.call("POST", "/play/v1/character", {"name": name})
            self.assert_error(answer, 409, "character_exists")
            self.assertNotIn("view", answer[3])
        self.assertEqual(self.view(a), made["view"])

    def test_every_me_says_it(self):
        self.start(consent=PlayConsent(enabled=True))
        a = self.player("1001", "阿石")
        view = self.view(a)
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[3]["me"]["view"], view)
        status, _, payload = self.ask(a, "PUT", "/play/v1/me/consent", {"collect": True}, views=[view])
        self.assertEqual((status, json.loads(payload)["me"]["view"]), (200, view))

    def test_a_character_of_before_has_its_time(self):
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        path = self.base / "data" / "play" / "players.json"
        data = json.loads(path.read_text("utf-8"))
        self.assertIsInstance(data["players"][a.player_id]["character"].pop("view"), str)
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.start()
        older = self.view(a)
        self.restart()
        self.assertEqual(self.view(a), older)
        self.assertEqual(self.ask(a, "GET", "/play/v1/me", views=[older])[0], 200)
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assert_changed(self.ask(a, "GET", "/play/v1/me", views=[older]))

    def test_it_is_in_no_log_and_no_models_request(self):
        seen = []
        real = self.model.chat_json
        self.model.chat_json = lambda messages, *a, **kw: (seen.append(json.dumps(messages, ensure_ascii=False)),
                                                           real(messages, *a, **kw))[1]
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        view, own = self.view(a), self.service.players[a.player_id]["character"]["view"]
        for body, path in (({"client_turn_id": str(uuid.uuid4()), "action": "#look 看看"}, "/play/v1/turns"),
                           ({"client_message_id": str(uuid.uuid4()), "text": "在嗎"}, "/play/v1/support/messages")):
            self.assertEqual(self.ask(a, "POST", path, body, views=[view])[0], 202)
        self.assertTrue(wait_for(lambda: self.support.seen and len(seen) == 2))
        self.ask(a, "GET", "/play/v1/me", views=["x-another-view"])
        self.assertNotIn("view", self.support.seen[0][2].me)
        self.wait_turn(a, a.call("GET", "/play/v1/turns")[3]["items"][0]["id"])
        told = "".join(seen) + repr(self.support.seen) + self.log.getvalue()
        self.assertEqual([v for v in (view, own, "x-another-view") if v in told], [])
        self.assertNotIn(own, "".join(json.dumps(a.call("GET", f"/play/v1/{p}")[3]) for p in ("me", "session", "character")))


class ViewWhenNoCharacterIsKept(ViewCase):
    def test_one_that_could_not_be_recorded_leaves_the_page_as_it_was(self):
        """RFC-0004 §2.4: a character that cannot be written was not made. The player has none, by every path; the view the
        page has stays theirs, and the same request sent again makes the character and gives its own."""
        self.start_all()
        a = self.login("1001")
        view, real = self.view(a), self.service._save_players

        def full():                                  # from when the world has it
            if a.player_id in self.service.world.players:
                raise OSError("full")
            real()
        for taken_out in (True, False):              # the layer made for it is taken out at once; or that fails too
            with self.subTest(taken_out):
                gone = contextlib.nullcontext() if taken_out else unittest.mock.patch.object(
                    self.service.world, "_drop_player", side_effect=OSError("no"))
                with unittest.mock.patch.object(self.service, "_save_players", full), gone:
                    answer = self.ask(a, "POST", "/play/v1/character", {"name": "阿石"}, views=[view])
                self.assertEqual((answer[0], json.loads(answer[2])["error"]["code"]), (503, "server_busy"))
                self.assertEqual(self.view(a), view)
                for path in ("/play/v1/me", "/play/v1/npcs"):
                    answer = self.ask(a, "GET", path, views=[view])
                    self.assertEqual((answer[0], json.loads(answer[2])["error"]["code"]),
                                     (404, "no_character") if taken_out else (503, "server_busy"))
                world = json.loads(self.ask(a, "GET", "/play/v1/world", views=[view])[2])
                self.assertEqual(world.get("here", "left out"), None if taken_out else "left out")
        answer = self.ask(a, "POST", "/play/v1/character", {"name": "阿石"}, views=[view])
        self.assertEqual(answer[0], 201)
        made = json.loads(answer[2])["view"]
        self.assertNotEqual(made, view)
        self.assertEqual((self.view(a), self.ask(a, "GET", "/play/v1/me", views=[made])[0]), (made, 200))
        self.assert_changed(self.ask(a, "GET", "/play/v1/me", views=[view]))


class ViewWhileARequestIsUnderWay(ViewCase):
    """The entrance asked, and then the character is made anew: what the old page began neither writes nor is told."""

    def renew(self, client) -> None:
        self.service.characters.events.clear()
        self.service.reset_character(client.player_id)
        self.service.create_character(client.player_id, {"name": "阿石"})

    def test_a_body_that_comes_after_the_character_was_made_anew(self):
        self.start()
        a = self.player("1001", "阿石")
        view = self.view(a)
        data = json.dumps({"client_turn_id": str(uuid.uuid4()), "action": "#look 看看"}).encode()
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=10)
        self.addCleanup(connection.close)
        connection.putrequest("POST", "/play/v1/turns")
        for name, value in (("Cookie", f"__Host-seed_play={a.cookie}"), ("X-Seed-View", view), ("Origin", ORIGIN),
                            ("X-Seed-CSRF", a.csrf), ("Content-Type", "application/json"), ("Content-Length", str(len(data)))):
            connection.putheader(name, value)
        connection.endheaders()
        time.sleep(0.2)
        self.renew(a)
        connection.send(data)
        answer = connection.getresponse()
        self.assert_changed((answer.status, headers_of(answer), answer.read()))
        self.assertEqual(self.service.turns[a.player_id], [])

    def test_a_write_judges_it_again_where_it_writes(self):
        writes = {"submit_turn": "turns", "travel": "travel", "set_consent": "consent", "submit_message": "messages",
                  "cancel_turn": "turn", "create_character": "character", "hunt": "hunts", "hunt_won": "hunt_won",
                  "drink": "drinks", "fell": "fell", "learned": "learned"}
        self.assertEqual({kind for kind, method in ENDPOINTS if method != "GET"} - {"logout"}, set(writes.values()))
        for name, kind in writes.items():
            with self.subTest(name):
                self.start_all()
                a = self.player("1001", "阿石")
                turn, view = self.play_turn(a, "#look 看看")["id"], self.view(a)
                method, (path, body) = next((m, v) for (k, m), v in ENDPOINTS.items() if k == kind and m != "GET")
                real = getattr(self.service, name)

                def late(*args, real=real, name=name, **kw):
                    setattr(self.service, name, real)
                    self.renew(a)
                    return real(*args, **kw)
                setattr(self.service, name, late)
                self.assert_changed(self.ask(a, method, path.format(turn=turn, hunt="h_1"), body, views=[view]))
                self.assertEqual(self.service.turns[a.player_id], [])
                self.assertEqual(self.service.world.players[a.player_id].state_version, 0)
                self.assertIsNone(self.service.players[a.player_id].get("consent"))
                self.assertEqual(self.service._messages_of(a.player_id)["messages"], [])
                self.stopper()
                shutil.rmtree(self.base / "data")

    def test_a_read_judges_it_again_before_it_answers(self):
        reads = {"session_view": "session", "character_view": "character", "me_view": "me", "turns_view": "turns", "npcs_view": "npcs",
                 "world_answer": "world", "announcements_view": "announcements", "messages_view": "messages"}
        self.start_all()
        a = self.player("1001", "阿石")
        for name, kind in reads.items():
            with self.subTest(name):
                view, real = self.view(a), getattr(self.service, name)

                def early(*args, real=real, name=name, **kw):
                    setattr(self.service, name, real)
                    self.renew(a)
                    return real(*args, **kw)
                setattr(self.service, name, early)
                self.assert_changed(self.ask(a, "GET", ENDPOINTS[(kind, "GET")][0], views=[view]))


class ViewAndStreams(ViewCase):
    def test_an_open_stream_goes_on_for_its_player_alone(self):
        self.support = EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        reached, release = self.model.hold("#look")
        turn = self.act(a, "#look 看看")[3]["turn"]["id"]
        message = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "阿石的問題"})
        paths = [f"/play/v1/turns/{turn}/events", f"/play/v1/support/messages/{message[3]['message']['id']}/events"]
        streams = [self.stream_in_background(a, path) for path in paths]
        self.assertTrue(reached.wait(10) and wait_for(lambda: self.service.streams_total == 2))
        for path in paths:                    # the browser is B's now; the page still is A's
            self.assert_changed(self.ask(b, "GET", path, views=[self.view(a)]))
        b.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})
        self.play_turn(b, "#deliver 小滿比對")
        release.set()
        self.support.hold[1].set()
        for thread, box in streams:
            thread.join(10)
            status, _, events = box["result"]
            self.assertEqual(status, 200)
            self.assertIn(events[-1]["event"], ("committed", "done"))
            self.assertNotIn("小滿", json.dumps(events, ensure_ascii=False))

    def test_a_reset_ends_the_stream_of_a_turn_it_takes(self):
        self.start()
        a = self.player("1001", "阿石")
        works = _EndsRefused.refuse_ends(self, a)
        turn = self.act(a, "#look 看看")[3]["turn"]["id"]
        thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn}/events")
        self.assertTrue(wait_for(lambda: self.service.streams_total == 1 and self.service.turn_index[turn].ended))
        with self.service.lock:               # the turn ends and is gone before its stream looks again
            works()
            self.service._write_end(self.service.turn_index[turn])
            self.service._forget_character(a.player_id)
        thread.join(10)
        self.assertFalse(thread.is_alive())
        self.assertNotIn("committed", [e["event"] for e in box["result"][2]])


# --------------------------------------------------------------------------- what a turn's text is made of (§2.1)

KEEPER = "老船家"
TALK = {"#talk": (plan("和船家說話", ["船家"]),
                  scene("船家放下纜繩，看著你。", ["船家"], [("npc-harbor-keeper", "「潮水會記得。」"), ("船家", "「」"),
                                                  (KEEPER, "你先坐下。")])),
        "#quote": (plan("回想"), scene(f"你想起他說過的話。\n\n{KEEPER}：「潮水會記得。」\n\n風停了。"))}


def joined(passages) -> str:
    return "\n\n".join(p["text"] if p["kind"] == "narration" else f"{p['name']}：「{p['text']}」" for p in passages)


def body_of(turn) -> str:
    return joined(turn["passages"])


class PassageCase(AlignCase):
    def setUp(self):
        super().setUp()
        self.model.scripts.update(TALK)
        self.asked: list[str] = []
        real = self.model.chat_json

        def asking(messages, *args, **kw):
            self.asked.append(json.dumps(messages, ensure_ascii=False))
            return real(messages, *args, **kw)
        self.model.chat_json = asking

    as_let_commit = _CommitState.as_let_commit
    put_back = _CommitState.put_back

    def record(self, client) -> dict:
        return json.loads(self.turns_file(client).read_text("utf-8"))["turns"][-1]

    def edit_player(self, client, edit) -> None:
        """The player's file in the world, changed by `edit(state)`: the state it holds and its rollback copy each."""
        path = self.base / "data/play/world/players" / f"{client.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        edit(data)
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")

    def told_everywhere(self, client, turn_id: str, cid: str, action: str) -> list[dict]:
        """The turn as each place gives it: GET, the list, the same id sent again, and the stream's last event."""
        one = self.turn(client, turn_id)
        listed = next(t for t in client.call("GET", "/play/v1/turns")[3]["items"] if t["id"] == turn_id)
        status, _, _, again = self.act(client, action, cid)
        self.assertEqual(status, 200)
        events = self.events(client, f"/play/v1/turns/{turn_id}/events")[2]
        self.assertEqual("".join(e["data"]["text"] for e in events if e["event"] == "narration"), one["narration"])
        self.assertEqual(events[-1]["event"], "committed")
        return [one, listed, again["turn"], events[-1]["data"]]


class Passages(PassageCase):
    def test_a_turn_says_its_passages_and_no_id(self):
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#talk 說話")
        [first, *lines] = turn["passages"]
        self.assertEqual((first["kind"], set(first)), ("narration", {"kind", "text"}))
        self.assertTrue(first["text"].endswith("船家放下纜繩，看著你。"))
        self.assertEqual(lines, [{"kind": "line", "name": KEEPER, "text": "潮水會記得。"},
                                 {"kind": "line", "name": KEEPER, "text": "你先坐下。"}])
        self.assertEqual(turn["narration"], body_of(turn) + "\n\n你可以：往前走／回頭")
        self.assertNotIn("npc-harbor-keeper", json.dumps(turn))
        plain = self.play_turn(a, "#look 看看")
        self.assertEqual([p["kind"] for p in plain["passages"]], ["narration"])
        quoted = self.play_turn(a, "#quote 回想")
        self.assertEqual([p["kind"] for p in quoted["passages"]], ["narration"])
        self.assertIn(f"{KEEPER}：「潮水會記得。」", quoted["passages"][0]["text"])

    def test_only_a_committed_turn_has_them(self):
        self.start()
        a = self.player("1001", "阿石")
        reached, release = self.model.hold("#look")
        turn = self.act(a, "#look 看看")[3]["turn"]
        self.assertTrue(reached.wait(10))
        self.assertNotIn("passages", self.turn(a, turn["id"]))
        release.set()
        self.wait_turn(a, turn["id"])
        self.assertNotIn("passages", self.play_turn(a, "#bad 敲鐘"))

    def test_the_offered_actions_are_never_narration(self):
        """All of them left out by the API, all left out by the engine, and [] after a restart: the body ends where the
        engine ended it."""
        long = "沿著" + "很長的" * 14 + "堤岸走到底"
        self.model.scripts["#long"] = (plan("走"), dict(scene("海風很大。"), choices=[long, long + "再回來"]))
        self.model.scripts["#none"] = (plan("走"), dict(scene("雨停了。"), choices=["", " "]))
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#long 走走")
        self.assertEqual(turn["suggestions"], [])
        self.assertIn("你可以：沿著", turn["narration"])
        self.assertNotIn("你可以：", body_of(turn))
        self.assertTrue(body_of(turn).endswith("海風很大。"))
        kept = self.as_let_commit()
        turn = self.play_turn(a, "#look 看看")
        none = self.play_turn(a, "#none 等等")
        self.assertEqual((none["narration"], none["suggestions"]), (body_of(none), []))
        self.stopper()
        self.put_back(a, kept[-1])
        self.start()
        again = self.turn(a, none["id"])
        self.assertEqual((again["passages"], again["suggestions"]), (none["passages"], []))
        self.assertNotIn("你可以：", body_of(self.turn(a, turn["id"])))

    def test_every_place_says_the_same_however_the_turn_came_to_be_committed(self):
        for how in ("committed", "recovered", "corrected", "reopened"):
            with self.subTest(how):
                shutil.rmtree(self.base / "data", True)
                self.start()
                a = self.player("1001", "阿石")
                kept, cid, action = self.as_let_commit(), str(uuid.uuid4()), "#talk 說話"
                if how == "reopened":
                    self.unreadable_after_a_write()
                turn = self.act(a, action, cid)[3]["turn"]
                was = self.wait_turn(a, turn["id"])
                if how in ("recovered", "corrected"):
                    self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
                    self.stopper()
                    self.put_back(a, kept[-1] if how == "recovered" else
                                  dict(kept[-1], status="voided", error={"code": "internal", "message": "x"}))
                    self.start()
                told = self.told_everywhere(a, turn["id"], cid, action)
                self.assertEqual([t["passages"] for t in told], [was["passages"]] * 4)
                self.assertEqual([t["narration"] for t in told], [was["narration"]] * 4)
                self.assertEqual(len(was["passages"]), 3)
                self.assertEqual(told[0]["state"]["location"]["zone"], "zone-a")
                ids = [e["id"] for e in self.events(a, f"/play/v1/turns/{turn['id']}/events")[2]]
                self.assertEqual(ids, [1001, 1003, 1004] if how != "corrected" else [1001, 1004, 1005, 1006])
                self.stopper()

    def unreadable_after_a_write(self) -> None:
        """The next write of world.json is made and cannot be read back: the world is opened again from the disk."""
        save = self.service.world.save
        real = save.write_world

        def written_then_unreadable(data):
            real(data)
            save.read_world = lambda: (_ for _ in ()).throw(OSError(5, "Input/output error"))
            raise OSError(5, "Input/output error")
        save.write_world = written_then_unreadable

    def test_what_is_on_the_disk(self):
        self.start()
        a = self.player("1001", "阿石")
        kept = self.as_let_commit()
        turn = self.play_turn(a, "#talk 說話")
        raw = self.turns_file(a).read_text("utf-8")
        for passage in turn["passages"]:
            self.assertEqual(raw.count(passage["text"]), 1)
        let = json.dumps(kept[-1], ensure_ascii=False)          # let commit: the structure alone, no word of the text
        for passage in turn["passages"]:
            self.assertNotIn(passage["text"], let)
        self.assertIn(KEEPER, let)
        # stopped between the check and the world's write: voided, and still no word of it
        self.service.world.save.write_player = lambda data: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        void = self.act(a, "#quote 回想")[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(a, void)["error"]["code"], "internal")
        self.assertNotIn("風停了", self.turns_file(a).read_text("utf-8"))
        rec = self.record(a)
        self.assertIsNotNone(rec["passages_sha256"])
        self.assertNotIn("passages", self.turn(a, void))
        self.play_turn(a, "#bad 敲鐘")
        self.assertEqual([k for k in self.record(a) if "sha256" in k or k == "passages"], [])


class QuotedWords(PassageCase):
    def test_a_line_that_ends_with_a_quoted_word_keeps_every_mark(self):
        """A client shows a line between 「 and 」: what it shows is what the narration says."""
        self.model.scripts["#quote"] = (plan("說話", [KEEPER]), scene("他指著堤上。", [KEEPER], [
            (KEEPER, "別碰「鐘」"), (KEEPER, "「別碰「鐘」」"), (KEEPER, "「鐘」和「燈」"), (KEEPER, "「鐘」是老規矩。")]))
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#quote 說話")
        lines = [p["text"] for p in turn["passages"] if p["kind"] == "line"]
        self.assertEqual(lines, ["別碰「鐘」", "別碰「鐘」", "「鐘」和「燈」", "「鐘」是老規矩。"])
        self.assertEqual("\n\n".join([turn["passages"][0]["text"], *(f"{KEEPER}：「{line}」" for line in lines)]), body_of(turn))
        self.restart()
        self.assertEqual(self.turn(a, turn["id"])["passages"], turn["passages"])


class UnvouchedText(PassageCase):
    """The text a turn is recovered with comes from the player's dialogue: it is told only when it is the one the turn was
    let commit with, and one that is not reaches no one, a model neither."""

    SECRET = "這一句是別人改過的"

    def broken(self, client, how: str, moved: bool, status: str) -> dict:
        """A turn after another one, its record as its commit check left it (`status`), and its copy in the dialogue lost or
        changed (`how`); the server is stopped. The turn as it was told."""
        self.play_turn(client, "#look 看看")
        kept = self.as_let_commit()
        turn = self.play_turn(client, "#talk 說話")
        if moved:
            self.assertEqual(client.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.stopper()
        self.put_back(client, kept[-1] if status == "running" else
                      dict(kept[-1], status="voided", error={"code": "internal", "message": "x"}))

        def edit(state):
            talk = state["zones"]["zone-a"]
            if how == "changed":
                talk["history"][-1]["content"] = self.SECRET + talk["history"][-1]["content"]
                talk["history"][-1].pop("body_chars", None)
            elif how == "lost":
                del talk["history"][-2:]
            elif how == "another action":
                talk["history"][-2]["content"] = "別的行動"
                talk["history"][-1]["content"] = self.SECRET
                talk["history"][-1].pop("body_chars", None)
            state["last_replies"]["zone-a"] = self.SECRET + "工具間"
        self.edit_player(client, edit)
        return turn

    def assert_nowhere(self, client, turn, first: str) -> None:
        again = self.turn(client, turn["id"])
        self.assertEqual((again["status"], again["narration"], again["passages"], again["state"]),
                         ("committed", "", None, turn["state"]))
        listed = next(t for t in client.call("GET", "/play/v1/turns")[3]["items"] if t["id"] == turn["id"])
        self.assertEqual((listed["narration"], listed["passages"]), ("", None))
        events = self.events(client, f"/play/v1/turns/{turn['id']}/events")[2]
        self.assertEqual([e["event"] for e in events if e["event"] != "corrected"], ["started", "committed"])
        self.assertEqual((events[-1]["data"]["narration"], events[-1]["data"]["passages"]), ("", None))
        context = self.service.support_context(client.player_id)
        self.assertNotIn(self.SECRET, repr(context))
        if client.call("GET", "/play/v1/me")[3]["me"]["location"]["zone"] != "zone-a":
            self.assertEqual(client.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        for n, action in enumerate(("#look 再看看", "#lit 點燈", "#look 又看看")):
            self.asked.clear()
            self.assertEqual(self.play_turn(client, action)["status"], "committed")
            asked = "\n".join(self.asked)
            self.assertNotIn(self.SECRET, asked)
            self.assertNotIn("裡面只剩落灰的木箱", asked)       # the place its last reply would have brought
            if not n:
                self.assertIn(first, asked)               # the turn before it is still there

    def test_a_copy_that_does_not_match_is_told_to_no_one(self):
        for status in ("running", "voided"):
            for how, moved in (("changed", False), ("changed", True), ("lost", False), ("another action", False)):
                with self.subTest(how, status=status, moved=moved):
                    shutil.rmtree(self.base / "data", True)
                    self.start()
                    a = self.player("1001", "阿石")
                    turn = self.broken(a, how, moved, status)
                    first = json.loads(self.turns_file(a).read_text("utf-8"))["turns"][0]["narration"]
                    self.start()
                    self.assert_nowhere(a, turn, first.split("\n")[0])
                    self.stopper()

    def test_the_plan_of_it_reaches_no_model_either_when_its_reply_lost_its_mark(self):
        """The planner's history is another copy, with the mark still on it: the turn's record says that mark."""
        self.start(npc_memory_tier="COMPANION")
        a = self.player("1001", "阿石")
        self.broken(a, "changed", False, "running")

        def edit(state):
            talk = state["zones"]["zone-a"]
            del talk["history"][-1]["commit"]
            self.assertIn("#talk 說話", json.dumps(talk["planner_history"], ensure_ascii=False))
            self.assertIn("commit", talk["planner_history"][-1])
        self.edit_player(a, edit)
        self.start(npc_memory_tier="COMPANION")
        self.asked.clear()
        self.assertEqual(self.play_turn(a, "#lit 點燈")["status"], "committed")
        asked = "\n".join(self.asked)
        self.assertNotIn("#talk 說話", asked)
        self.assertNotIn(self.SECRET, asked)
        self.assertIn("#look 看看", asked)

    def test_a_copy_that_reads_as_another_turn_is_still_not_that_turns(self):
        """Its text is, letter for letter, another turn's: of this zone or of another. Whose a copy is, its commit mark says;
        and the other turn's own copy stays where it is."""
        for whose, tag in (("this zone", "#look"), ("another zone", "#deliver")):
            with self.subTest(whose):
                shutil.rmtree(self.base / "data", True)
                self.start()
                a = self.player("1001", "阿石")
                if whose == "another zone":
                    self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
                other = self.play_turn(a, f"{tag} 做事")
                if whose == "another zone":
                    self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
                kept = self.as_let_commit()
                turn = self.play_turn(a, "#talk 說話")
                self.stopper()
                self.put_back(a, kept[-1])

                def edit(state):
                    copy = state["zones"]["zone-a"]["history"][-1]
                    copy["content"] = other["narration"]
                    copy.pop("body_chars", None)
                self.edit_player(a, edit)
                self.start()
                self.assertEqual(self.turn(a, turn["id"])["narration"], "")
                self.asked.clear()
                self.play_turn(a, "#lit 點燈")
                line = other["narration"].split("\n")[0]
                writer = self.asked[-1]
                self.assertEqual(writer.count(json.dumps(line, ensure_ascii=False)[1:-1]), 1 if whose == "this zone" else 0)
                self.assertNotIn("#talk 說話", writer)
                if whose == "another zone":                  # and there its own copy is told as ever
                    self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
                    self.asked.clear()
                    self.play_turn(a, "#look 看看")
                    self.assertIn(json.dumps(line, ensure_ascii=False)[1:-1], self.asked[-1])
                self.stopper()

    def test_the_last_reply_is_kept_only_when_it_is_surely_another_turns(self):
        """The turn's own copy is gone. The reply before it has a mark: it stays, unless no record tells of that mark or its
        text is not the record's. One from before replies had marks is nobody's: it is kept out."""
        for how, stays in (("as it was", True), ("no mark", False), ("no record", False), ("another text", False),
                           ("of another zone", False)):
            with self.subTest(how):
                shutil.rmtree(self.base / "data", True)
                self.start()
                a = self.player("1001", "阿石")
                first = self.play_turn(a, "#look 看看")["narration"].split("\n")[0]
                self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
                there = self.play_turn(a, "#deliver 做事")["narration"].split("\n")[0]
                self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
                kept = self.as_let_commit()
                turn = self.play_turn(a, "#talk 說話")
                self.stopper()
                self.put_back(a, kept[-1])

                def edit(state):
                    history = state["zones"]["zone-a"]["history"]
                    del history[-2:]
                    if how == "no mark":
                        del history[-1]["commit"]
                    elif how == "another text":
                        history[-1]["content"] += "（多了一句）"
                    elif how == "of another zone":       # a reply that was said there, with its own mark
                        history[-1] = dict(state["zones"]["zone-b"]["history"][-1])
                self.edit_player(a, edit)
                if how in ("no record", "no mark"):
                    data = json.loads(self.turns_file(a).read_text("utf-8"))
                    if how == "no record":
                        del data["turns"][0]
                    else:                                    # nor has its record: that makes them no pair
                        data["turns"][0]["commit_mark"] = None
                    self.turns_file(a).write_text(json.dumps(data, ensure_ascii=False), "utf-8")
                self.start()
                self.assertEqual(self.turn(a, turn["id"])["narration"], "")
                self.asked.clear()
                self.play_turn(a, "#lit 點燈")
                shown = there if how == "of another zone" else first
                self.assertEqual(json.dumps(shown, ensure_ascii=False)[1:-1] in self.asked[-1], stays)
                self.stopper()

    def test_one_that_matches_after_a_move_is_told_as_it_was(self):
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#talk 說話")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.play_turn(a, "#look 看看")
        self.stopper()
        data = json.loads(self.turns_file(a).read_text("utf-8"))
        self.assertNotIn("withheld", data)
        self.start()
        self.assertEqual(self.turn(a, turn["id"])["passages"], turn["passages"])

    def test_it_stays_out_wherever_the_server_stops(self):
        """Before the end is written, after it, and once the record is gone: each time the next start keeps it out."""
        from theseed_server.play_store import Files
        self.start()
        a = self.player("1001", "阿石")
        turn = self.broken(a, "changed", False, "running")
        real, broken = Files.write_bytes, [True]

        def full(files, rel, payload):
            if broken and rel.startswith("turns/"):
                raise OSError(28, "No space left on device")
            return real(files, rel, payload)
        Files.write_bytes = full
        self.addCleanup(setattr, Files, "write_bytes", real)
        self.start()                                             # the end cannot be written
        self.assertEqual(self.turn(a, turn["id"])["status"], "running")
        self.stopper()
        broken.clear()
        self.start()                                             # written now, and stopped
        self.assertEqual(self.turn(a, turn["id"])["narration"], "")
        self.stopper()
        path = self.turns_file(a)
        data = json.loads(path.read_text("utf-8"))
        self.assertTrue(data["withheld"])
        self.assertNotIn(self.SECRET, json.dumps(data, ensure_ascii=False))
        del data["turns"][-1]                                    # trimmed: what is kept out does not hang on the record
        self.edit_world_mark(a, data["turns"][-1])
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.start()
        self.asked.clear()
        self.play_turn(a, "#look 再看看")
        self.assertNotIn(self.SECRET, "\n".join(self.asked))

    def edit_world_mark(self, client, newest: dict) -> None:
        """Make the newest record left say the mark the world holds (a trimmed record is an older one, as a rule)."""
        world = json.loads((self.base / "data/play/world/world.json").read_text("utf-8"))
        newest["commit_mark"] = world["commits"][client.player_id]

    def test_the_mark_goes_with_the_last_copy(self):
        self.start()
        a = self.player("1001", "阿石")
        self.broken(a, "changed", False, "running")
        self.start()
        file = lambda: json.loads(self.turns_file(a).read_text("utf-8"))          # noqa: E731
        self.assertTrue(file()["withheld"])
        self.play_turn(a, "#look 看看")
        self.assertTrue(file()["withheld"])                      # its copy is still in the dialogue
        self.assertEqual(self.service.delete_actions(a.player_id)["turns"], 3)
        self.assertNotIn("withheld", file())
        # and with a retention sweep
        self.stopper()
        shutil.rmtree(self.base / "data")
        self.start()
        a = self.player("1001", "阿石")
        self.broken(a, "changed", False, "running")
        self.start()
        self.clock[0] += 31 * 86400
        self.service.sweep_retention()
        self.assertEqual((file()["turns"], file().get("withheld")), ([], None))


class KeptText(PassageCase):
    """What a record says is told only as far as it is what was written."""

    def edited(self, edit) -> dict:
        """The one committed turn of a player after `edit(record)` on the disk, as the next start tells it."""
        shutil.rmtree(self.base / "data", True)
        self.start()
        a = self.player("1001", "阿石")
        self.was = self.play_turn(a, "#talk 說話")
        self.stopper()
        rec = self.record(a)
        edit(rec)
        self.put_back(a, rec)
        self.start()
        turn = self.turn(a, self.was["id"])
        self.shown = json.dumps([self.events(a, f"/play/v1/turns/{turn['id']}/events")[2],
                                 [str(t) for t in self.service.support_context(a.player_id).turns]], ensure_ascii=False)
        self.stopper()
        return turn

    def test_a_structure_that_is_not_the_one_written(self):
        def quoted(rec):                       # the last line made narration again: the text stays, letter for letter
            parts = rec["passages"]["parts"]
            parts[0]["end"] = parts[-1]["end"] + 1
            del parts[1:]

        def spoken(rec):
            rec["passages"]["parts"][1]["name"] = "別人"

        def moved(rec):
            rec["passages"]["parts"][1]["start"] += 1
        edits = {"quoted": quoted, "spoken": spoken, "moved": moved, "far": lambda r: r["passages"].update(body=10 ** 9),
                 "no hash": lambda r: r.pop("passages_sha256"), "none": lambda r: r.pop("passages"),
                 "not one": lambda r: r.update(passages=["x"])}
        for name, edit in edits.items():
            with self.subTest(name):
                turn = self.edited(edit)
                self.assertIsNone(turn["passages"])
                self.assertEqual({k: v for k, v in turn.items() if k != "passages"},
                                 {k: v for k, v in self.was.items() if k != "passages"})

    def test_a_text_that_is_not_the_one_written(self):
        edits = {"a letter": lambda r: r.update(narration=r["narration"].replace("潮", "汐", 1)),
                 "no hash": lambda r: r.pop("narration_sha256"), "no text": lambda r: r.update(narration=None)}
        for name, edit in edits.items():
            with self.subTest(name):
                turn = self.edited(edit)
                self.assertEqual((turn["narration"], turn["passages"], turn["state"]), ("", None, self.was["state"]))
                self.assertNotIn("會記得", self.shown)

    def test_a_stream_taken_up_after_the_text_was_spoilt_ends_and_a_get_says_the_rest(self):
        """The client had the text's first piece (1003), and there is no text any more: the turn's end would be 1003 now, which
        it says it has. The stream is closed at once, never left open; the turn itself says how it ended."""
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#talk 說話")
        path = f"/play/v1/turns/{turn['id']}/events"
        last = self.events(a, path)[2][-1]["id"]
        self.stopper()
        rec = self.record(a)
        rec["narration"] += "。"
        self.put_back(a, rec)
        self.start()
        for had in (1003, last):
            began = time.monotonic()
            status, _, events = self.events(a, path, last=had)
            self.assertEqual((status, events), (200, []))
            self.assertLess(time.monotonic() - began, 5)     # (a ping is 15 seconds away)
        said = self.turn(a, turn["id"])
        self.assertEqual((said["status"], said["narration"], said["passages"], said["state"]), ("committed", "", None, turn["state"]))
        self.assertEqual([e["event"] for e in self.events(a, path)[2]], ["started", "committed"])

    def test_a_record_of_before(self):
        """No mark of the format: its text as it is, `passages` null; one recovered or corrected now takes its text from
        the dialogue as it always did."""
        def older(rec):
            for key in ("format", "passages", "passages_sha256", "narration_sha256"):
                rec.pop(key, None)
        turn = self.edited(older)
        self.assertEqual((turn["narration"], turn["passages"]), (self.was["narration"], None))
        for status in ("running", "voided"):
            with self.subTest(status):
                def unfinished(rec, status=status):
                    older(rec)
                    rec.update(status=status, narration=None, commit_state=rec["state"], state=None,
                               error={"code": "internal", "message": "x"} if status == "voided" else None)
                turn = self.edited(unfinished)
                self.assertEqual((turn["status"], turn["narration"], turn["passages"]),
                                 ("committed", self.was["narration"], None))


class StreamsWithoutText(PassageCase):
    def recovered(self, status: str, **also):
        self.start()
        a = self.player("1001", "阿石")
        kept = self.as_let_commit()
        turn = self.play_turn(a, "#look 看看")
        self.stopper()
        self.put_back(a, dict(kept[-1], status=status, **also))
        self.edit_player(a, lambda state: state["zones"]["zone-a"]["history"].clear())
        self.start()
        path = f"/play/v1/turns/{turn['id']}/events"
        return lambda last=None: [(e["id"], e["event"]) for e in self.events(a, path, last=last)[2]]

    def test_the_ids_of_a_turn_without_text(self):
        events = self.recovered("running")
        self.assertEqual(events(), [(1001, "started"), (1003, "committed")])
        self.assertEqual(events(1002), [(1003, "committed")])
        self.stopper()
        shutil.rmtree(self.base / "data")
        events = self.recovered("running", commit_unknown=True)
        self.assertEqual(events(1002), [(1003, "committed")])
        self.stopper()
        shutil.rmtree(self.base / "data")
        events = self.recovered("voided", error={"code": "internal", "message": "x"})
        self.assertEqual(events(), [(1001, "started"), (1004, "corrected"), (1005, "committed")])
        self.assertEqual(events(1003), [(1004, "corrected"), (1005, "committed")])


class RecordRoom(PassageCase):
    """One turn's record takes half its player's file at most, so the newest end and the turn in progress are both there."""

    LIMIT = 16 * 1024

    def setUp(self):
        super().setUp()
        self.enterContext(unittest.mock.patch.object(play_module, "TURN_FILE_BYTES", self.LIMIT))
        self.made = 0

    def long(self, size: int, lines: int = 0) -> None:
        self.size, self.lines = size, lines

    def act(self, client, action, cid=None):
        """The scene of `#wide` is `size` bytes of characters in no order: never two alike (the engine refuses those)."""
        if "#wide" in action:
            self.made += 1
            drawn = random.Random(self.made)
            letters = sorted(set("".join(OPENINGS)) - set("，。"))
            self.model.scripts["#wide"] = (plan("說很久", [KEEPER]), scene(
                "".join(drawn.choice(letters) for _ in range(self.size // 3)), [KEEPER], [(KEEPER, "嗯。")] * self.lines))
        return super().act(client, action, cid)

    def widest(self, client, lines: int = 0) -> int:
        """The most bytes of narration a turn commits with: found by halving."""
        low, high = 0, self.LIMIT
        while high - low > 6:
            middle = (low + high) // 2
            self.long(middle, lines)
            low, high = (middle, high) if self.play_turn(client, "#wide 說")["status"] == "committed" else (low, middle)
        return low

    def test_the_newest_end_and_the_turn_after_it_are_both_kept(self):
        self.start()
        a = self.player("1001", "阿石")
        widest = self.widest(a)
        self.assertGreater(widest, self.LIMIT // 3)
        self.long(widest)
        cid = str(uuid.uuid4())
        first = self.act(a, "#wide 說", cid)[3]["turn"]["id"]
        was = self.wait_turn(a, first)
        self.assertEqual(was["status"], "committed")
        path = self.turns_file(a)

        def still_there(status) -> None:
            self.assertLessEqual(path.stat().st_size, self.LIMIT)
            code, _, _, body = self.act(a, "#wide 說", cid)
            self.assertEqual((code, body["turn"]), (200, was), status)
        still_there("alone")
        # queued, and cancelled; then let commit, stopped before the world writes, and found at the next start
        reached, release = self.model.hold("#wide")
        self.act(a, "#wide 再說")
        self.assertTrue(reached.wait(10))
        still_there("in progress")
        turn = self.service.turns[a.player_id][-1]
        a.call("DELETE", f"/play/v1/turns/{turn.id}")
        release.set()
        self.wait_turn(a, turn.id)
        still_there("after a cancelled one")
        self.service.world.save.write_player = lambda data: (_ for _ in ()).throw(OSError(28, "No space left on device"))
        self.assertEqual(self.wait_turn(a, self.act(a, "#wide 又說")[3]["turn"]["id"])["status"], "voided")
        still_there("after one that passed its check")
        self.restart()
        still_there("after a start")

    def test_a_record_too_large_is_no_turn(self):
        for lines in (0, 2):                                      # by its text; by what its structure adds
            with self.subTest(lines=lines):
                shutil.rmtree(self.base / "data", True)
                self.start()
                a = self.player("1001", "阿石")
                widest = self.widest(a, lines)
                before = (self.base / "data/play/world/world.json").read_bytes()
                me = a.call("GET", "/play/v1/me")[3]
                self.long(widest + 60, lines)
                turn = self.play_turn(a, "#wide 說")
                self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "internal"))
                self.assertEqual((self.base / "data/play/world/world.json").read_bytes(), before)
                self.assertEqual(a.call("GET", "/play/v1/me")[3], me)
                self.assertIsNone(self.record(a)["commit_mark"])
                self.widths = getattr(self, "widths", []) + [widest]
                self.stopper()
        self.assertLess(self.widths[1], self.widths[0] - 60)

    def test_the_older_ends_go_first(self):
        self.start()
        a = self.player("1001", "阿石")
        self.long(self.LIMIT // 4)
        turns = [self.play_turn(a, "#wide 說") for _ in range(6)]
        self.assertEqual({t["status"] for t in turns}, {"committed"})
        kept = [t["id"] for t in json.loads(self.turns_file(a).read_text("utf-8"))["turns"]]
        self.assertLess(len(kept), 6)
        self.assertEqual(kept, [t["id"] for t in turns[-len(kept):]])
        self.assertLessEqual(self.turns_file(a).stat().st_size, self.LIMIT)
        self.assert_error(a.call("GET", f"/play/v1/turns/{turns[0]['id']}"), 404, "turn_not_found")

    def test_a_record_of_before_that_is_larger_gives_way(self):
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        rec = self.record(a)
        for key in ("format", "passages", "passages_sha256", "narration_sha256"):
            rec.pop(key)
        rec["narration"] = "字" * (self.LIMIT // 3)
        self.put_back(a, rec)
        self.start()
        self.assertEqual(self.play_turn(a, "#look 再看")["status"], "committed")
        self.assertLessEqual(self.turns_file(a).stat().st_size, self.LIMIT)


class CorrectionsFirst(PassageCase):
    """The world holds a turn that is still told voided: until its correction is written nothing it needs goes, and
    nothing of the player is changed (§2.2)."""

    def waiting(self):
        """(A, the turn, what lets the turn files be written again): the only turn of the zone, taken for voided."""
        from theseed_server.play_store import Files
        self.start()
        a = self.player("1001", "阿石")
        kept = self.as_let_commit()
        turn = self.play_turn(a, "#talk 說話")
        self.stopper()
        self.put_back(a, dict(kept[-1], status="voided", error={"code": "internal", "message": "x"}))
        real, broken = Files.write_bytes, [True]

        def full(files, rel, payload):
            if broken and rel.startswith("turns/"):
                raise OSError(28, "No space left on device")
            return real(files, rel, payload)
        Files.write_bytes = full
        self.addCleanup(setattr, Files, "write_bytes", real)
        self.start()
        return a, turn, broken.clear

    def player_file(self, client) -> bytes:
        return (self.base / "data/play/world/players" / f"{client.player_id}.json").read_bytes()

    def test_a_retention_sweep_leaves_it_and_what_it_needs(self):
        a, turn, works = self.waiting()
        before = self.player_file(a)
        self.clock[0] += 40 * 86400
        self.service.sweep_retention()
        self.assertEqual(self.player_file(a), before)
        self.assertEqual(self.service.turns[a.player_id][0].rec["status"], "voided")
        self.clock[0] -= 40 * 86400
        self.restart()
        works()
        self.service._write_ends()
        again = self.turn(a, turn["id"])
        self.assertEqual((again["status"], again["passages"]), ("committed", turn["passages"]))

    def test_a_deletion_writes_it_first_or_deletes_nothing(self):
        from theseed_server.play import PlayError
        a, turn, works = self.waiting()
        before, record = self.player_file(a), self.turns_file(a).read_bytes()
        with self.assertRaises(PlayError) as caught:
            self.service.delete_actions(a.player_id)
        self.assertEqual(caught.exception.code, "delete_incomplete")
        self.assertEqual((self.player_file(a), self.turns_file(a).read_bytes()), (before, record))
        for request in (self.act(a, "#look 看看"), a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})):
            self.assert_error(request, 503, "server_busy")
        self.assertEqual(self.player_file(a), before)
        works()
        self.assertEqual(self.service.delete_actions(a.player_id)["turns"], 1)
        time.sleep(play_module.END_RETRY_SECONDS * 1.5)            # no try left over writes it back
        self.assertEqual(json.loads(self.turns_file(a).read_text("utf-8"))["turns"], [])
        self.assertNotIn("潮水會記得", self.player_file(a).decode("utf-8"))
        self.restart()
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])


# --------------------------------------------------------------------------- a sign-in ends where it was asked to (§2.3)

SCENE = "/scenes/harbor/?seed=1"


class ReturnTo(PlayCase):
    play_overrides = {"auth": PlayAuth("123", "456", REDIRECT, "/", ("/scenes/harbor/", SCENE, "/other/a.b~c_d-e/"))}

    def begin(self, query: str = "") -> tuple[str, str, list]:
        """(the state, the binding cookie, the answer's headers) of a sign-in that is begun."""
        status, got, payload, _ = self.call("GET", "/play/v1/auth/login" + query)
        self.assertEqual((status, payload), (302, b""))
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(header(got, "location")).query)["state"][0]
        return state, all_headers(got, "set-cookie")[0].split(";", 1)[0], got

    def finish(self, state: str, cookie: str, user: str = "1001", extra: str = "", code: str | None = None):
        """(where the callback leads, its headers)."""
        self.discord.members.setdefault(user, "旅人")
        code = code or "code-" + uuid.uuid4().hex
        self.discord.codes.setdefault(code, user)
        status, got, payload, _ = self.call("GET", f"/play/v1/auth/callback?code={code}&state={state}{extra}", cookie=cookie)
        self.assertEqual((status, payload), (302, b""))
        return header(got, "location"), got

    def signed_in(self, got) -> bool:
        return any(c.startswith("__Host-seed_play=") for c in all_headers(got, "set-cookie"))

    def test_it_ends_on_the_page_it_was_asked_for(self):
        self.start()
        for written in ("%2Fscenes%2Fharbor%2F%3Fseed%3D1", "%2f%73cenes/harbor/?seed=1", "/scenes/harbor/?seed=1"):
            with self.subTest(written):
                state, cookie, got = self.begin("?return_to=" + written)
                self.assertNotIn("scenes", repr(got))
                where, got = self.finish(state, cookie)
                self.assertEqual((where, self.signed_in(got)), (SCENE, True))
                self.assertEqual(header(got, "referrer-policy"), "no-referrer")
                self.assertEqual([c for c in all_headers(got, "set-cookie") if "oauth" in c], [])
        self.assertEqual(self.finish(state, cookie)[0], "/?login_error=state_invalid")      # the callback once more

    def test_anything_else_is_as_if_it_was_not_there(self):
        self.start()
        plain = {k: v for k, v in self.begin()[2] if k not in ("location", "set-cookie", "x-request-id", "date")}
        for value in ("https://evil.example/", "//evil.example", "/\\evil.example", SCENE + "x", SCENE[:-1], SCENE.upper(),
                      "/scenes/harbor", "", " " + SCENE, SCENE + "\n", SCENE + "\0", "%2Fscenes%2Fharbor%2F",
                      "/scenes/harbor/?seed=1#x", "/scenes/../scenes/harbor/", "https://play.test" + SCENE):
            with self.subTest(value):
                state, cookie, got = self.begin("?return_to=" + urllib.parse.quote(value, safe=""))
                self.assertEqual({k: v for k, v in got if k not in ("location", "set-cookie", "x-request-id", "date")}, plain)
                self.assertNotIn("evil", repr(got))
                where, got = self.finish(state, cookie)
                self.assertEqual((where, self.signed_in(got)), ("/", True))
                self.assertNotIn("evil", repr(got))
        for query in (f"?return_to={SCENE}&return_to={SCENE}", f"?return_to=/other/a.b~c_d-e/&return%5Fto={SCENE}",
                      f"?Return_to={SCENE}", "?return_to", "?" + "&".join("x=1" for _ in range(40)) + f"&return_to={SCENE}",
                      "?return_to=%ff", f"?return_to={SCENE}&x=1&x=2;y"):
            with self.subTest(query):
                state, cookie, _ = self.begin(query)
                self.assertEqual(self.finish(state, cookie)[0], SCENE if query.endswith(";y") else "/")

    def test_the_callback_does_not_choose(self):
        self.start()
        state, cookie, _ = self.begin(f"?return_to={SCENE}")
        self.assertEqual(self.finish(state, cookie, extra="&return_to=/scenes/harbor/")[0], SCENE)
        state, cookie, _ = self.begin()
        self.assertEqual(self.finish(state, cookie, extra=f"&return_to={SCENE}")[0], "/")

    def test_a_sign_in_that_fails_ends_on_the_page_it_was_begun_for(self):
        """That page says why, beside what its address says already; one whose state is not this browser's, on the client's own."""
        self.start()
        for page, said in (("/scenes/harbor/", "/scenes/harbor/?login_error="), (SCENE, SCENE + "&login_error="), ("", "/?login_error=")):
            q = f"?return_to={page}"
            with self.subTest(page):
                state, cookie, _ = self.begin(q)
                got = self.call("GET", f"/play/v1/auth/callback?error=access_denied&state={state}", cookie=cookie)[1]
                self.assertEqual((header(got, "location"), all_headers(got, "set-cookie")), (said + "denied", []))
                self.discord.members["1009"] = None
                state, cookie, _ = self.begin(q)
                where, got = self.finish(state, cookie, user="1009")
                self.assertEqual((where, self.signed_in(got)), (said + "not_member", False))
                state, cookie, _ = self.begin(q)
                self.discord.unavailable = True
                self.assertEqual(self.finish(state, cookie)[0], said + "unavailable")
                self.discord.unavailable = False
                state, _, _ = self.begin(q)
                self.assertEqual(self.finish(state, "__Secure-none=x")[0], "/?login_error=state_invalid")
        q = f"?return_to={SCENE}"
        state, cookie, _ = self.begin(q)
        self.clock[0] += 301
        self.assertEqual(self.finish(state, cookie)[0], "/?login_error=state_invalid")

    def test_one_that_cannot_be_written_ends_there_as_well_and_leaves_no_session(self):
        self.start()
        real = self.service.files.write

        def full(name, rel, *args, **kwargs):
            if str(rel).endswith(name):
                raise OSError(28, "No space left on device")
            return real(rel, *args, **kwargs)
        for name in ("players.json", "sessions.json"):
            with self.subTest(name):
                before = dict(self.service.sessions)
                state, cookie, _ = self.begin(f"?return_to={SCENE}")
                with unittest.mock.patch.object(self.service.files, "write", side_effect=lambda rel, *a, **kw: full(name, rel, *a, **kw)):
                    where, got = self.finish(state, cookie)
                self.assertEqual((where, self.signed_in(got)), (SCENE + "&login_error=unavailable", False))
                self.assertEqual(self.service.sessions, before)
        state, cookie, _ = self.begin(f"?return_to={SCENE}")
        where, got = self.finish(state, cookie)
        self.assertEqual((where, self.signed_in(got), len(self.service.sessions)), (SCENE, True, len(before) + 1))
        self.discord.members["1001"] = None                    # nor when it is found that they are no member any more: which holds
        for name in ("players.json", "sessions.json"):
            with self.subTest(name, member=False):
                state, cookie, _ = self.begin(f"?return_to={SCENE}")
                with unittest.mock.patch.object(self.service.files, "write", side_effect=lambda rel, *a, **kw: full(name, rel, *a, **kw)):
                    where, got = self.finish(state, cookie)
                self.assertEqual((where, self.signed_in(got)), (SCENE + "&login_error=unavailable", False))
                self.assertEqual({s.get("revoked") for s in self.service.sessions.values()}, {"not_member"})
                self.assertTrue(self.service.sessions_unsaved)

    def test_two_sign_ins_of_one_browser(self):
        self.start()
        one, first, _ = self.begin(f"?return_to={SCENE}")
        two, second, _ = self.begin("?return_to=/scenes/harbor/")
        where, got = self.finish(one, second)              # the browser's cookie is the later one's
        self.assertEqual((where, all_headers(got, "set-cookie")), ("/?login_error=state_invalid", []))
        self.assertEqual(self.finish(two, second)[0], "/scenes/harbor/")
        # the second begins while the first waits for the provider, its binding already judged
        one, first, _ = self.begin(f"?return_to={SCENE}")
        asked, go, real = threading.Event(), threading.Event(), self.discord.exchange_code

        def slow(*args):
            self.discord.exchange_code = real
            asked.set()
            go.wait(10)
            return real(*args)
        self.discord.exchange_code = slow
        box = {}
        thread = threading.Thread(target=lambda: box.update(done=self.finish(one, first)), daemon=True)
        thread.start()
        self.assertTrue(asked.wait(10))
        two, second, _ = self.begin("?return_to=/scenes/harbor/")
        go.set()
        thread.join(10)
        where, got = box["done"]
        self.assertEqual((where, self.signed_in(got)), (SCENE, True))
        self.assertEqual([c for c in all_headers(got, "set-cookie") if "oauth" in c], [])      # the second's stays
        where, got = self.finish(two, second, user="1002")
        self.assertEqual((where, self.signed_in(got)), ("/scenes/harbor/", True))


class ReturnPaths(unittest.TestCase):
    """What `play.auth.return_paths` may hold: what the browser makes of an entry is what is written there."""

    def auth(self, paths) -> dict:
        return {"enabled": True, "auth": {"discord_client_id": "1", "discord_guild_id": "2", "redirect_uri": REDIRECT,
                                          "post_login_path": "/", "return_paths": paths}}

    def check(self, paths):
        return play_from_config(self.auth(paths)).check()

    def test_an_entry_that_is_not_plain_refuses_the_start_and_is_named(self):
        bad = ["//evil.example", "/a//b", "/x/../y", "/x/./y", "/..", "/x/%2e%2e/y", "/x#y", "/x\\y", "/x?=1", "/x?code=1",
               "/x?state=1", "/x?login_error=1", "/x?%73tate=1", "/x?a=1&a=2", "/x?a=1;state=2", "/x?", "/x?a", "/x?a=1&",
               "/x?a=1?b=2", "/x?a=b=c", "/play", "/play/", "/play/v1/auth/login", "/play/v1/me?a=1", "/mcp", "/mcp/x", "/health",
               "/health?a=1", "/x y", "/x+y", "/x\n", "/x\t", "/x\0", "/海", "/x?a=海", "x", "", "https://play.test/",
               "/" + "a" * 256]
        for path in bad:
            with self.subTest(path):
                with self.assertRaisesRegex(ValueError, r"return_paths\D*2\b") as caught:
                    self.check(["/fine/", path])
                if "evil" in path:
                    self.assertNotIn("evil", str(caught.exception))
        with self.assertRaisesRegex(ValueError, "return_paths"):
            self.check([f"/{n}/" for n in range(17)])
        for value in ("/x/", [1], [None], [["/x/"]]):
            with self.assertRaisesRegex(ValueError, "return_paths"):
                self.check(value)

    def test_the_most_there_may_be(self):
        paths = [f"/{n:02d}/".ljust(250, "a") + "?a=1&b"[:4] + "bb" for n in range(16)]
        self.assertEqual({len(p) for p in paths}, {256})
        self.assertEqual(self.check(paths).auth.return_paths, tuple(paths))
        self.assertEqual(self.check(["/", "/x", "/x/.hidden/..a/", "/x?a=&b=~"]).auth.return_paths[3], "/x?a=&b=~")
        near = ("/player/", "/play-guide/", "/scenes/play/", "/mcp.html", "/healthy/?a=1")     # none of the server's own
        self.assertEqual(self.check(list(near)).auth.return_paths, near)
        self.assertEqual(play_from_config({}).auth.return_paths, ())


# --------------------------------------------------------------------------- the hour and the weather where the player is (§2.4)


class Resets:
    """A reset that stops part way, for the cases that ask what a player is told meanwhile."""

    def stop_a_reset(self, client, step: str) -> None:
        """A reset that stops at a step after the player's file was marked, again at every start until `let_resets`."""
        from theseed.session.shared import SharedWorld
        from theseed_server.play import PlayError, PlayService
        self.undo = [(PlayService, "_forget_character", PlayService._forget_character),
                     (SharedWorld, "_drop_player", SharedWorld._drop_player)]
        target, name, _ = self.undo[0 if step == "the records" else 1]

        def fail(*args, **kw):
            raise OSError(28, "No space left on device")
        setattr(target, name, fail)
        self.addCleanup(self.let_resets)
        with self.assertRaises(PlayError):
            self.service.reset_character(client.player_id)

    def keep_failing(self, step: str) -> None:
        self.restart()

    def let_resets(self) -> None:
        for target, name, real in self.undo:
            setattr(target, name, real)


class Here(Resets, AlignCase):
    """zone-b has a day of its own (three phases, as long as zone-a's) and other weather; zone-c has none."""

    def setUp(self):
        super().setUp()
        self.pack = self.base / "pack"
        shutil.copytree(PACK, self.pack)
        b = self.pack / "zones/zone-b"
        env = (b / "environment.yaml").read_text("utf-8")
        cycles = """
cycles:
  - id: "tides"
    phases:
      - {id: "low_tide", name: "退潮", duration_min: 500, temp_c_range: [10, 20]}
      - {id: "slack", name: "平潮", duration_min: 440, temp_c_range: [20, 20]}
      - {id: "high_tide", name: "漲潮", duration_min: 500, temp_c_range: [20, 10]}
"""
        (b / "environment.yaml").write_text(env.replace('["bright_tide", "salt_haze", "evening_cloud"]',
                                                        '["b_rain", "b_wind", "b_sun"]') + cycles, "utf-8")
        c = self.pack / "zones/zone-c"
        c.mkdir()
        (c / "README.md").write_text((self.pack / "zones/zone-b/README.md").read_text("utf-8").replace("zone-b", "zone-c")
                                     .replace("望潮集", "霧礁"), "utf-8")
        (c / "environment.yaml").write_text("\n".join(line for line in env.replace("zone-b", "zone-c").replace("望潮集", "霧礁")
                                                      .splitlines() if "weather_cycle" not in line), "utf-8")
        self.model.scripts["#hour"] = (plan("看天色"), scene("你抬頭看了看天。"))
        self.asked = []
        real = self.model.chat_json
        self.model.chat_json = lambda messages, *a, **kw: (self.asked.append("\n".join(m["content"] for m in messages)),
                                                           real(messages, *a, **kw))[1]

    def settings(self, **play):
        return replace(super().settings(**{"world_clock_minutes": 0, **play}), root=self.pack)

    def world(self, client, query: str = "") -> dict:
        status, _, _, body = client.call("GET", "/play/v1/world" + query)
        self.assertEqual(status, 200, body)
        return body

    def test_each_player_reads_the_hour_of_their_own_zone(self):
        self.start()
        a, b = self.player("1001", "阿石", "zone-b"), self.player("1002", "小滿")
        for minutes in (0, 450, 60, 400, 200):
            self.service.world.advance_clock(minutes)
            minute = self.service.world.committed_layer().minute
            one, two = self.world(a), self.world(b)
            self.assertEqual(one["world"], two["world"])
            self.assertEqual(set(one), {"world", "here"})
            self.assertNotIn("here", one["world"])
            self.assertEqual(two["here"], {"zone": "zone-a", "period": two["world"]["clock"]["period"], "part": two["here"]["part"],
                                           "weather": two["world"]["weather"], "ahead": []})     # (the clock stands still)
            view = World(self.service.zones["zone-b"], seed=self.service.world.seed, start_minute=minute)
            phase, into, _ = view.phase()
            self.assertEqual(one["here"]["part"], min(2, 3 * into // phase.minutes))
            self.assertEqual(one["here"], {"zone": "zone-b", "period": phase.id, "part": one["here"]["part"], "weather": view.weather(), "ahead": []})
            self.assertIn(one["here"]["period"], ("low_tide", "slack", "high_tide"))
            self.assertIn(one["here"]["weather"], ("b_rain", "b_wind", "b_sun"))

    def test_it_is_what_the_writer_is_told(self):
        self.start()
        a = self.player("1001", "阿石", "zone-b")
        self.service.world.advance_clock(700)
        here = self.world(a)["here"]
        self.play_turn(a, "#hour 看天")
        for asked in self.asked:
            self.assertIn(here["period"], asked)
            self.assertIn(here["weather"], asked)
        self.assertNotIn("here", "\n".join(self.asked))
        self.service.move_player(a.player_id, "zone-c")
        self.asked.clear()
        here = self.world(a)["here"]
        self.assertEqual((here["zone"], here["weather"]), ("zone-c", None))
        self.play_turn(a, "#hour 看天")
        self.assertFalse(any(w in "\n".join(self.asked) for w in ("b_rain", "b_wind", "b_sun", "salt_haze")))

    def test_both_are_of_one_moment(self):
        """The clock moves over a boundary of either zone while the answers are put together."""
        self.start()
        a = self.player("1001", "阿石", "zone-b")
        moments = {}
        for minute in range(0, 1441, 20):
            views = [World(self.service.zones[z], seed=self.service.world.seed, start_minute=minute) for z in ("zone-a", "zone-b")]
            moments.setdefault(tuple(x for v in views for x in (v.phase()[0].id, v.weather())), minute)
        stop = threading.Event()

        def run():
            for _ in range(72):
                self.service.world.advance_clock(20)
                time.sleep(0.003)
            stop.set()
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        seen = 0
        while not stop.is_set():
            told = self.world(a)
            self.assertIn((told["world"]["clock"]["period"], told["world"]["weather"], told["here"]["period"],
                           told["here"]["weather"]), moments)
            seen += 1
        thread.join(10)
        self.assertGreater(seen, 5)

    def test_after_a_move_without_a_character_and_with_a_parameter(self):
        self.start()
        a = self.login("1001")
        self.assertEqual(self.world(a)["here"], None)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assertEqual(self.world(a)["here"]["zone"], "zone-a")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        for query in ("", "?zone=zone-c", "?zone_id=zone-a&here=zone-a"):
            self.assertEqual(self.world(a, query)["here"]["zone"], "zone-b")
        self.assertEqual(header(a.call("GET", "/play/v1/world")[1], "cache-control"), "no-store")

    def test_what_me_cannot_say_is_left_out(self):
        """A player file that cannot be read back; a reset that stopped part way, the character still there or gone."""
        self.start()
        a = self.player("1001", "阿石")
        save = self.service.world.save
        real_write, real_read = save.write_player, save.read_player

        def fail(*args, **kw):
            raise OSError(5, "Input/output error")
        save.write_player = save.read_player = fail
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 503, "server_busy")
        self.assert_error(a.call("GET", "/play/v1/me"), 503, "server_busy")
        told = self.world(a)
        self.assertEqual((set(told), told["world"]["world_id"]), ({"world"}, "shared-harbors-example"))
        save.write_player, save.read_player = real_write, real_read
        self.assertEqual(self.world(a)["here"]["zone"], "zone-a")
        for step in ("the records", "the world's mark"):
            with self.subTest(step):
                self.stop_a_reset(a, step)
                for _ in range(2):
                    self.assert_error(a.call("GET", "/play/v1/me"), 503, "server_busy")
                    self.assertEqual(set(self.world(a)), {"world"})
                    self.keep_failing(step)
                self.let_resets()
                self.service.reset_character(a.player_id)
                self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
                self.assertIsNone(self.world(a)["here"])
                self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)

# --------------------------------------------------------------------------- whom a player has met (§2.2), and whom everyone knows


def card(zone: Path, npc_id: str, name: str, *, requires=None, public=None, aliases=()) -> Path:
    """An NPC card of `zone`; `requires` None leaves `appears_when` out, `public` None leaves `publicly_known` out."""
    path = zone / "npcs" / f"{npc_id}.md"
    path.parent.mkdir(exist_ok=True)
    text = (PACK / "zones/zone-a/npcs/npc-harbor-keeper.md").read_text("utf-8")
    text = text.replace('"npc-harbor-keeper"', json.dumps(npc_id)).replace('"老船家"', json.dumps(name, ensure_ascii=False))
    text = text.replace('aliases: ["船家"]', "aliases: " + json.dumps(list(aliases), ensure_ascii=False)
                        + ("" if requires is None else f"\nappears_when:\n  requires_flags: {json.dumps(requires)}")
                        + ("" if public is None else f"\npublicly_known: {public}"))
    path.write_text(text, "utf-8")
    return path


GATE, MUSICIAN, FERRY = "守門人", "老樂師", "老船家"


class NpcCase(PassageCase):
    """zone-a has the ferryman, a gate warden and an old musician, all there from the start."""

    accept = False

    def setUp(self):
        super().setUp()
        self.pack = self.base / "pack"
        shutil.copytree(PACK, self.pack)
        self.a, self.b = self.pack / "zones/zone-a", self.pack / "zones/zone-b"
        card(self.a, "npc-gate", GATE)
        card(self.a, "npc-musician", MUSICIAN)
        for tag, name in (("#gate", GATE), ("#music", MUSICIAN), ("#ferry", FERRY), ("#masked", "蒙面客")):
            self.model.scripts[tag] = (plan("說話", [name]), scene("他轉過頭來。", [name], [(name, "是你啊。")]))
        self.model.scripts["#keepsake"] = (plan("收下貝殼", [], ["keepsake_received"]), scene("一枚貝殼落進你手心。"))

    def settings(self, **play):
        return replace(super().settings(**{"world_clock_minutes": 0, **play}), root=self.pack,
                       accept_pack_change=self.accept)

    def restart_changed(self, **play):
        """A start with the pack as it is now, its change accepted."""
        self.stopper()
        self.accept = True
        self.start(**play)
        self.accept = False

    def told(self, client, query: str = "") -> dict:
        status, _, _, body = client.call("GET", "/play/v1/npcs" + query)
        self.assertEqual(status, 200, body)
        return body

    def names(self, client) -> list[str]:
        body = self.told(client)
        self.assertEqual(set(body), {"zone", "npcs"})
        self.assertTrue(all(set(npc) == {"name"} for npc in body["npcs"]), body)
        return [npc["name"] for npc in body["npcs"]]

    def say(self, client, *tags) -> None:
        for tag in tags:
            self.assertEqual(self.play_turn(client, f"{tag} 說話")["status"], "committed")

    def player_path(self, client) -> Path:
        return self.base / "data/play/world/players" / f"{client.player_id}.json"


class Npcs(NpcCase):
    def test_who_may_ask(self):
        self.start()
        self.assert_error(self.call("GET", "/play/v1/npcs"), 401, "unauthenticated")
        a = self.login("1001")
        self.assert_error(a.call("GET", "/play/v1/npcs"), 404, "no_character")
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assertEqual(self.told(a), {"zone": "zone-a", "npcs": []})

    def test_those_who_spoke_to_the_player_and_to_no_one_else(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.say(a, "#music", "#gate")
        self.assertEqual(self.names(a), sorted([GATE, MUSICIAN]))
        self.assertEqual(self.names(b), [])
        self.say(a, "#look")
        self.assertEqual(self.names(a), sorted([GATE, MUSICIAN]))
        self.assertNotIn("npc-", json.dumps(self.told(a)))

    def test_no_one_is_met_by_being_named(self):
        card(self.a, "npc-moon", "月光")
        card(self.a, "npc-late", "晚到的人", requires=["lantern_lit"])
        self.model.scripts.update({
            "#shout": (plan("喊人", [FERRY]), scene("你高喊「老船家在嗎？」，四下無人回應。", [FERRY])),
            "#moon": (plan("看海", ["月光"]), scene("月光落在海面。", ["月光"])),
            "#there": (plan("走近", [GATE]), scene("守門人站在門邊，看了你一眼。", [GATE])),
            "#others": (plan("問路", [MUSICIAN]), dict(scene("他想了想。", [MUSICIAN], [(MUSICIAN, "去問守門人，或者老船家。")]),
                                                   choices=["去找守門人", "去找老船家"]))})
        self.start()
        a = self.player("1001", "阿石")
        for tag, met in (("#shout", []), ("#moon", []), ("#there", []), ("#lit", []), ("#others", [MUSICIAN]),
                         ("#gate", [GATE, MUSICIAN])):
            with self.subTest(tag):
                self.assertEqual(self.play_turn(a, f"{tag} 老船家在嗎？")["status"], "committed")
                self.assertEqual(self.names(a), sorted(met))

    def test_one_who_may_not_appear_any_more(self):
        """Both met him; the pack then gives him a condition only one of them meets: a flag of the zone, or a shared one."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.say(a, "#gate", "#lit", "#keepsake")
        self.say(b, "#gate")
        for flag, tag in (("lantern_lit", "#lit"), ("keepsake_received", "#keepsake")):
            with self.subTest(flag):
                card(self.a, "npc-gate", GATE, requires=[flag])
                self.restart_changed()
                self.assertEqual((self.names(a), self.names(b)), ([GATE], []))
                self.say(b, tag)
                self.assertEqual(self.names(b), [GATE])
        shared = self.b
        card(shared, "npc-far", "對岸的人")
        self.model.scripts["#far"] = (plan("說話", ["對岸的人"]), scene("他抬起頭。", ["對岸的人"], [("對岸的人", "嗯。")]))
        self.restart_changed()
        c = self.player("1003", "阿木", "zone-b")
        self.service.move_player(a.player_id, "zone-b")
        self.say(a, "#far")
        self.say(c, "#far")
        card(shared, "npc-far", "對岸的人", requires=["zone-a/keepsake_received"])
        self.restart_changed()
        self.assertEqual((self.names(a), self.names(c)), (["對岸的人"], []))

    def test_a_new_name_is_not_told_before_he_speaks_again(self):
        card(self.a, "npc-masked", "蒙面客")
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#masked", "#look")
        self.assertEqual(self.names(a), ["蒙面客"])
        path = card(self.a, "npc-masked", "北境的公爵")
        self.restart_changed()
        self.assertEqual(self.told(a)["npcs"], [])
        before = json.loads(self.player_path(a).read_text("utf-8"))
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        after = json.loads(self.player_path(a).read_text("utf-8"))
        self.assertEqual((after["met_npcs"], after["previous"]), ({}, before["previous"]))
        self.assertTrue(before["previous"]["met_npcs"])
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        self.model.scripts["#masked"] = (plan("說話", ["北境的公爵"]), scene("那人又來了。", ["北境的公爵"], [("北境的公爵", "是我。")]))
        self.say(a, "#masked")
        self.assertEqual(self.names(a), ["北境的公爵"])
        path.unlink()
        self.restart_changed()
        self.assertEqual(self.names(a), [])

    def test_each_zone_has_its_own(self):
        card(self.b, "npc-gate", GATE)
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#gate")
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.assertEqual(self.told(a), {"zone": "zone-b", "npcs": []})
        for query in ("?zone=zone-a", "?zone_id=zone-a&npc=npc-gate", f"?player_id={a.player_id}"):
            self.assertEqual(self.told(a, query), {"zone": "zone-b", "npcs": []})
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"})[0], 200)
        self.assertEqual(self.names(a), [GATE])

    def test_what_is_not_committed_and_what_is_rolled_back(self):
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#music")
        reached, release = self.model.hold("#gate")
        turn = self.act(a, "#gate 說話")[3]["turn"]["id"]
        self.assertTrue(reached.wait(10))
        a.call("DELETE", f"/play/v1/turns/{turn}")
        release.set()
        self.assertEqual(self.wait_turn(a, turn)["status"], "voided")
        self.assertEqual(self.names(a), [MUSICIAN])
        # the player's file written, the server stopped before world.json
        world = (self.base / "data/play/world/world.json").read_bytes()
        kept = self.as_let_commit()
        self.say(a, "#gate")
        self.stopper()
        (self.base / "data/play/world/world.json").write_bytes(world)
        self.put_back(a, kept[-1])
        self.start()
        self.assertEqual(self.turn(a, kept[-1]["id"])["status"], "voided")
        self.assertEqual(self.names(a), [MUSICIAN])

    def test_what_deletions_leave_and_a_reset_takes(self):
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#gate")
        self.clock[0] += 31 * 86400
        self.service.sweep_retention()
        a = self.login("1001")
        self.assertEqual(self.names(a), [GATE])
        self.say(a, "#music")
        self.service.delete_actions(a.player_id)
        self.assertEqual(self.names(a), sorted([GATE, MUSICIAN]))
        self.assertNotIn("是你啊", self.player_path(a).read_text("utf-8"))
        self.service.reset_character(a.player_id)
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assertEqual(self.names(a), [])

    def test_a_player_file_of_before(self):
        """The dialogue and the NPC's memory hold his words; he is met when he speaks again."""
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#ferry", "#look")
        self.stopper()

        def before(state):
            for layer in (state, state["previous"]):
                layer.pop("met_npcs")
        self.edit_player(a, before)
        raw = self.player_path(a).read_text("utf-8")
        self.start()
        self.assertEqual(self.names(a), [])
        self.assertEqual(self.player_path(a).read_text("utf-8"), raw)
        self.say(a, "#ferry")
        self.assertEqual(self.names(a), [FERRY])

    def test_reading_it_writes_nothing_and_no_model_or_log_hears_of_it(self):
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#gate", "#look")
        root = self.base / "data/play"
        files = {p: p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.name.endswith(".lock")}
        self.log.seek(0), self.log.truncate()
        for _ in range(3):
            self.told(a)
        self.assertEqual({p: p.read_bytes() for p in root.rglob("*") if p.is_file() and not p.name.endswith(".lock")}, files)
        self.assertNotIn(GATE, self.log.getvalue())
        self.assertNotIn("npcs", repr(self.service.support_context(a.player_id)))
        self.assertNotIn("met", repr(self.service.support_context(a.player_id).me))
        self.assertNotIn("met_npcs", "\n".join(self.asked))


class NotToldYet(Resets, NpcCase):
    """RFC-0004 §2.16: `/me` and `/npcs` say of the player what the turns that were told made of them."""

    refuse_ends = _EndsRefused.refuse_ends

    def both(self, client) -> tuple:
        """What a player is told of themselves in the two answers (the turn in progress aside)."""
        me = client.call("GET", "/play/v1/me")[3]["me"]
        me.pop("active_turn")
        return me, self.told(client)

    def test_a_turn_whose_end_is_not_written_yet(self):
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#music")
        before = self.both(a)
        works = self.refuse_ends(a)
        self.model.scripts["#gate"][0]["set_flags"] = ["lantern_lit"]
        turn = self.act(a, "#gate 說話")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn].ended))
        self.assertEqual(self.both(a), before)
        me = self.service.support_context(a.player_id).me
        self.assertEqual((me["state_version"], me["flags"]), (1, []))
        works()
        self.assertEqual(self.wait_turn(a, turn)["status"], "committed")
        self.assertEqual(self.names(a), sorted([GATE, MUSICIAN]))
        self.assertEqual(len(self.both(a)[0]["flags"]), 1)

    def test_a_shared_flag_of_a_turn_not_told_yet(self):
        card(self.a, "npc-friend", "知情的人")
        self.model.scripts["#friend"] = (plan("說話", ["知情的人"]), scene("他點點頭。", ["知情的人"], [("知情的人", "嗯。")]))
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#friend")
        card(self.a, "npc-friend", "知情的人", requires=["keepsake_received"])
        self.restart_changed()
        works = self.refuse_ends(a)
        turn = self.act(a, "#keepsake 收下")[3]["turn"]["id"]
        self.assertTrue(wait_for(lambda: self.service.turn_index[turn].ended))
        self.assertEqual(self.names(a), [])
        works()
        self.wait_turn(a, turn)
        self.assertEqual(self.names(a), ["知情的人"])

    def corrected_later(self, moved: bool):
        """(A, what both said before the turn, what lets the correction be written): a turn told voided, held by the world."""
        from theseed_server.play_store import Files
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        before = self.both(a)
        kept = self.as_let_commit()
        self.say(a, "#gate")
        if moved:
            self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.stopper()
        self.put_back(a, dict(kept[-1], status="voided", error={"code": "internal", "message": "x"}))
        real, broken = Files.write_bytes, [True]

        def full(files, rel, payload):
            if broken and rel.startswith("turns/"):
                raise OSError(28, "No space left on device")
            return real(files, rel, payload)
        Files.write_bytes = full
        self.addCleanup(setattr, Files, "write_bytes", real)
        self.start()
        return a, before, broken.clear

    def test_a_correction_not_written_yet(self):
        a, before, works = self.corrected_later(False)
        self.assertEqual(self.both(a), before)
        self.restart()
        self.assertEqual(self.both(a), before)
        works()
        self.assertTrue(wait_for(lambda: self.names(a) == [GATE]))

    def test_one_the_player_moved_on_from(self):
        a, _, works = self.corrected_later(True)
        for path in ("me", "npcs"):
            self.assert_error(a.call("GET", f"/play/v1/{path}"), 503, "server_busy")
        self.assertEqual(set(a.call("GET", "/play/v1/world")[3]), {"world"})
        self.assertIsNone(self.service.support_context(a.player_id).me)
        works()
        self.assertTrue(wait_for(lambda: a.call("GET", "/play/v1/npcs")[0] == 200))
        self.assertEqual(self.told(a), {"zone": "zone-b", "npcs": []})

    def test_the_opening_tells_a_title_no_sooner_than_the_turn_that_unlocks_it(self):
        """The titles of the opening wait for flags: a player's own, no sooner than the turn that set it is told; the
        world's, at once."""
        quest = self.a / "quests" / "quest-lighthouse.md"
        plain = quest.read_text("utf-8")
        for flag, tag, whose in (("lantern_lit", "#lit", "own"), ("harbor_bell_rung", "#bell", "world")):
            with self.subTest(whose):
                shutil.rmtree(self.base / "data", True)
                quest.write_text(plain.replace("prerequisites:\n", f'prerequisites:\n  - "{flag}"\n', 1), "utf-8")
                self.start()
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                titles = lambda c: c.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"]     # noqa: E731
                self.assertEqual((titles(a), titles(b)), ([], []))
                works = self.refuse_ends(a)
                turn = self.act(a, f"{tag} 做事")[3]["turn"]["id"]
                self.assertTrue(wait_for(lambda: self.service.turn_index[turn].ended))
                there = ["燈塔下的銅盤"]
                self.assertEqual((titles(a), titles(b)), ([], []) if whose == "own" else (there, there))
                works()
                self.assertEqual(self.wait_turn(a, turn)["status"], "committed")
                for zone in ("zone-b", "zone-a"):          # there and back: the opening again
                    self.service.move_player(a.player_id, zone)
                self.assertEqual((titles(a), titles(b)), (there, [] if whose == "own" else there))
                self.stopper()

    def test_a_world_flag_is_everyones_at_once(self):
        """The gate warden needs a world flag now; it is set by a turn of A's not told yet, and then by B's."""
        for who in ("A", "B"):
            with self.subTest(who):
                shutil.rmtree(self.base / "data", True)
                card(self.a, "npc-gate", GATE)
                self.start()
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                self.say(a, "#gate")
                card(self.a, "npc-gate", GATE, requires=["harbor_bell_rung"])
                self.restart_changed()
                self.assertEqual(self.names(a), [])
                version = a.call("GET", "/play/v1/me")[3]["me"]["state_version"]
                works = self.refuse_ends(a)
                turn = self.act(a, "#bell 敲鐘" if who == "A" else "#look 看看")[3]["turn"]["id"]
                self.assertTrue(wait_for(lambda: self.service.turn_index[turn].ended))
                if who == "B":
                    self.assertEqual(self.names(a), [])
                    self.say(b, "#bell")
                self.assertEqual(self.names(a), [GATE])
                self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["state_version"], version)
                works()
                self.wait_turn(a, turn)
                self.stopper()

    def test_a_move_whose_write_fails(self):
        card(self.b, "npc-gate", GATE)
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#gate")
        save = self.service.world.save
        write, read = save.write_player, save.read_player

        def fail(*args, **kw):
            raise OSError(5, "Input/output error")

        def written(data):
            write(data)
            fail()
        where = lambda: (a.call("GET", "/play/v1/me")[3]["me"]["location"]["zone"], self.told(a)["zone"])      # noqa: E731
        save.write_player = fail
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"}), 503, "server_busy")
        self.assertEqual((where(), self.names(a)), (("zone-a", "zone-a"), [GATE]))
        save.write_player = written
        self.assertEqual(a.call("POST", "/play/v1/travel", {"zone_id": "zone-b"})[0], 200)
        self.assertEqual((where(), self.names(a)), (("zone-b", "zone-b"), []))
        save.read_player = fail
        self.assert_error(a.call("POST", "/play/v1/travel", {"zone_id": "zone-a"}), 503, "server_busy")
        for path in ("me", "npcs"):
            self.assert_error(a.call("GET", f"/play/v1/{path}"), 503, "server_busy")
        save.write_player, save.read_player = write, read
        self.assertEqual((where(), self.names(a)), (("zone-a", "zone-a"), [GATE]))

    def test_a_reset_that_stopped_part_way(self):
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#gate")
        for step in ("the records", "the world's mark"):
            with self.subTest(step):
                self.stop_a_reset(a, step)
                for _ in range(2):
                    for path in ("me", "npcs"):
                        self.assert_error(a.call("GET", f"/play/v1/{path}"), 503, "server_busy")
                    self.restart()
                self.let_resets()
                self.service.reset_character(a.player_id)
                for path in ("me", "npcs"):
                    self.assert_error(a.call("GET", f"/play/v1/{path}"), 404, "no_character")
                self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
                self.say(a, "#gate")


class EarlyNames(NpcCase):
    def test_a_name_that_gives_someone_away_is_warned_of_and_the_world_opens(self):
        """The strict audit fails for it; a server that runs the pack says so in its log, naming both cards, and is well."""
        card(self.a, "npc-pupil", "白狼的徒弟")
        card(self.b, "npc-wolf", "白狼", requires=["tide_bell_tolled"])
        self.start()
        [line] = [line for line in self.log.getvalue().splitlines() if "would read that name" in line]
        for name in ("zones/zone-a/npcs/npc-pupil.md", "zones/zone-b/npcs/npc-wolf.md"):
            self.assertIn(name, line)
        self.assertEqual(self.call("GET", "/health")[0], 200)
        self.assertEqual(self.names(self.player("1001", "阿石")), [])

    def test_without_the_play_api_health_is_the_strict_audit(self):
        """The same pack, played by nobody there: /health says what `seed audit --strict` says."""
        card(self.a, "npc-pupil", "白狼的徒弟")
        card(self.b, "npc-wolf", "白狼", requires=["tide_bell_tolled"])
        self.start(enabled=False)
        self.assertEqual(self.call("GET", "/health")[:3:2], (503, b"fail\n"))
        self.restart()
        self.assertEqual(self.call("GET", "/health")[:3:2], (200, b"ok\n"))

    def test_a_server_whose_turns_are_not_limited_says_so_once(self):
        from theseed_server.settings import RateLimits
        for limited in (False, True):
            (self.restart if limited else self.start)(rate_limits=RateLimits(enabled=limited))
            self.assertEqual(self.log.getvalue().count("play.rate_limits is off"), 0 if limited else 1)
        self.restart(enabled=False)
        self.assertNotIn("play.rate_limits is off", self.log.getvalue())

    def test_the_opening_card_names_who_is_known_in_that_zone(self):
        """The warden of zone-a has a card in zone-b that waits: their quest is on the card of zone-a, and not yet on zone-b's."""
        card(self.b, "npc-gate", GATE, requires=["tide_bell_tolled"])
        for path, letter in ((self.a, "a"), (self.b, "b")):
            (path / "quests" / "quest-warden.md").write_text(
                f'---\nquest_id: "quest-warden-{letter}"\ntitle: "{GATE}的託付{letter}"\ntype: "side_story"\nzone_id: "zone-{letter}"\nrecommended_level: 1\n'
                f"repeatable: false\n---\n\n# x\n\n完成 → `world_flag.warden_{letter} = true`\n", "utf-8")
        self.start()
        titles = lambda c: c.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"]     # noqa: E731
        self.assertIn(f"{GATE}的託付a", titles(self.player("1001", "阿石")))
        self.assertNotIn(f"{GATE}的託付b", titles(self.player("1002", "小滿", "zone-b")))

    def test_an_announcement_names_nobody_who_waits_anywhere(self):
        """Everybody reads it, those of zone-b too, who do not know the warden yet: the card of zone-a names the quest, the news does not."""
        card(self.b, "npc-gate", GATE, requires=["tide_bell_tolled"])
        quest = next(p for p in (self.a / "quests").glob("*.md") if "harbor_bell_rung" in p.read_text("utf-8"))
        text = quest.read_text("utf-8")
        title = next(line for line in text.splitlines() if line.startswith("title:"))
        for waits, said in ((True, "石燈港發生了變化"), (False, f"石燈港：「{GATE}的託付」有了新的進展")):
            with self.subTest(waits=waits):
                quest.write_text(text.replace(title, f'title: "{GATE}的託付"'), "utf-8")
                if not waits:
                    (self.b / "npcs" / "npc-gate.md").unlink()
                self.start()
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿", "zone-b")
                self.assertIn(f"{GATE}的託付", a.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"])
                self.play_turn(a, "#bell 敲鐘")
                self.assertEqual([i["text"] for i in b.call("GET", "/play/v1/announcements")[3]["items"]], [said])
                self.assertEqual([i["text"] for i in b.call("GET", "/play/v1/world")[3]["world"]["highlights"]], [said])
                self.stopper()
                shutil.rmtree(self.base / "data")

    def test_a_safe_title_tells_no_one_of_the_other(self):
        """Why the strict audit asks: what the NPC is called is in a turn's passages, in the list, and in what another
        player's turn may be given of a public event. Called by a title that gives nothing away, all three are silent."""
        for name, given_away in (("白狼的徒弟", True), ("獵人學徒", False)):
            with self.subTest(name):
                card(self.a, "npc-pupil", name)
                card(self.b, "npc-wolf", "白狼", requires=["tide_bell_tolled"])
                self.assertEqual(audit(self.pack, strict=True).code, int(given_away))
                self.model.scripts["#pupil"] = (plan("敲響港邊的銅鐘", [name], ["harbor_bell_rung"]),
                                                scene("銅鐘低低地響了。", [name], [(name, "聽見了嗎？")]))
                self.model.scripts["#ask"] = (plan("打聽鐘聲", [name]), scene("他想了想。", [name], [(name, "我記得。")]))
                asked, chat = [], self.model.chat_json
                self.model.chat_json = lambda messages, *a, **kw: (asked.append(json.dumps(messages, ensure_ascii=False)),
                                                                   chat(messages, *a, **kw))[1]
                self.start(npc_memory_tier="COMPANION")
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                turn = self.play_turn(a, "#pupil 敲鐘")
                asked.clear()
                self.assertEqual(self.play_turn(b, "#ask 剛才是什麼聲音")["status"], "committed")
                recalled = [line for text in asked for line in text.split("\\n") if "在場的有" in line]
                self.assertTrue(recalled)                # what the pupil saw of A's turn, given to B's
                self.assertEqual([line["name"] for line in turn["passages"][1:]], [name])
                self.assertEqual(self.names(a), [name])
                for told in (json.dumps(turn, ensure_ascii=False), "".join(self.names(a)), "".join(recalled)):
                    self.assertEqual("白狼" in told, given_away)
                self.stopper()
                self.model.chat_json = chat
                shutil.rmtree(self.base / "data")


class WrittenAgain(NpcCase):
    """A narration that repeats the turn before, or is no answer of the form asked for, is written again: what the turn is
    made of, and whom it makes a player meet, is of the one that was taken, and nothing of the other is anywhere."""

    BEFORE = "他壓低聲音，把帳本往燈下推了推，指著昨夜漲潮那一行，又搖搖頭，好一會兒沒有作聲。"
    REPEATED = scene(BEFORE, [GATE], [(GATE, "剛才來過。")])
    REFUSED = {"repeat": REPEATED, "format": {**REPEATED, "narration": 1}}
    TAKEN = scene("他想了想。", [MUSICIAN], [(MUSICIAN, "沒有人來過。")])

    def gossip(self, *answers):
        """The writer answers A's `#gossip` with BEFORE, spoken by nobody, and then with `answers`, one after another."""
        self.start()
        a = self.player("1001", "阿石")
        left, planned, real = [scene(self.BEFORE, [GATE]), *answers], plan("打聽", [GATE, MUSICIAN]), self.model.chat_json

        def chat(messages, schema, name, temperature=None):
            if name != "turn_plan" and "#gossip" in json.dumps(messages, ensure_ascii=False):
                return copy.deepcopy(left.pop(0))
            return real(messages, schema, name, temperature)
        self.model.scripts["#gossip"], self.model.chat_json = (planned, answers[0]), chat
        self.assertEqual(self.play_turn(a, "#gossip 探頭")["status"], "committed")
        self.assertEqual(self.names(a), [])
        return a

    def fresh(self) -> None:
        """Another server with no data yet, its model as it was."""
        self.stopper()
        self.model.chat_json = self.model.__class__.chat_json.__get__(self.model)
        shutil.rmtree(self.base / "data")

    def assert_nowhere(self, client, *words) -> None:
        for path in (self.turns_file(client), self.player_path(client)):
            text = path.read_text("utf-8")
            self.assertEqual([w for w in words if w in text], [], path.name)
        self.assertEqual([w for w in words if w in self.log.getvalue()], [])

    def test_what_is_told_and_who_is_met_are_of_the_narration_taken(self):
        for why, refused in self.REFUSED.items():
            with self.subTest(why):
                a = self.gossip(refused, self.TAKEN)
                cid = str(uuid.uuid4())
                turn = self.wait_turn(a, self.act(a, "#gossip 打聽", cid)[3]["turn"]["id"])
                self.assertEqual(turn["passages"], [{"kind": "narration", "text": "他想了想。"},
                                                    {"kind": "line", "name": MUSICIAN, "text": "沒有人來過。"}])
                self.assertEqual(self.names(a), [MUSICIAN])
                for told in self.told_everywhere(a, turn["id"], cid, "#gossip 打聽"):
                    self.assertEqual((told["narration"], told["passages"]), (turn["narration"], turn["passages"]))
                self.assert_nowhere(a, "剛才來過")
                self.restart()
                self.assertEqual(self.turn(a, turn["id"])["passages"], turn["passages"])
                self.assertEqual(self.names(a), [MUSICIAN])
                self.fresh()

    def test_a_turn_refused_to_the_end_leaves_nothing(self):
        for why, refused in self.REFUSED.items():
            with self.subTest(why):
                a = self.gossip(refused, refused)
                turn = self.play_turn(a, "#gossip 打聽")
                self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "rule_violation"))
                self.assertFalse({"passages", "narration"} & set(turn))
                self.assertEqual(self.names(a), [])
                self.assertFalse({"passages_sha256", "narration_sha256"} & set(self.record(a)))
                self.assert_nowhere(a, "剛才來過")
                self.fresh()


class ResetTakesAll(NpcCase):
    """A reset waits for the turn in progress (RFC-0004 §2.4): until it is over the player is told what they always are, and
    then everything §2.15 to §2.17 keep of the character is gone with it."""

    def test_a_reset_during_a_turn(self):
        self.start()
        a = self.player("1001", "阿石")
        self.say(a, "#gate")
        view = a.call("GET", "/play/v1/session")[3]["session"]["view"]
        play = self.base / "data" / "play"
        started, release = self.model.hold("#music")
        turn = self.act(a, "#music 說話")[3]["turn"]["id"]
        self.assertTrue(started.wait(10))
        thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn}/events")
        done: list = []
        reset = threading.Thread(target=lambda: done.append(self.service.reset_character(a.player_id)), daemon=True)
        reset.start()
        self.assertTrue(wait_for(lambda: a.player_id in self.service.busy))
        for left in (play / "turns" / ".seed-save-0123456789ab.tmp", play / "world" / "players" / ".seed-save-0123456789ab.tmp"):
            left.write_text(self.turns_file(a).read_text("utf-8"), "utf-8")        # what a write that stopped leaves
        self.service.world.save.temps = True                # (as the world notes when a write of its own failed)
        self.assertEqual(self.names(a), [GATE])
        me = a.call("GET", "/play/v1/me", headers={"X-Seed-View": view})
        self.assertEqual((me[0], me[3]["me"]["active_turn"]), (200, turn))
        self.assertFalse(done)
        release.set()
        reset.join(20)
        thread.join(20)
        self.assertEqual((done, reset.is_alive(), thread.is_alive()), ([None], False, False))
        self.assert_error(a.call("GET", "/play/v1/npcs", headers={"X-Seed-View": view}), 409, "view_changed")
        self.assert_error(a.call("GET", "/play/v1/npcs"), 404, "no_character")
        self.assertFalse(self.player_path(a).exists())
        self.assertEqual(sorted(p.name for p in play.rglob(".seed-save-*")), [])
        said = [p.name for p in play.rglob("*") if p.is_file() and not p.name.endswith(".lock") and "他轉過頭來" in p.read_bytes().decode("utf-8", "replace")]
        self.assertEqual(said, [])
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.assertEqual((self.names(a), a.call("GET", "/play/v1/turns")[3]["items"]), ([], []))
        self.say(a, "#music")
        self.assertEqual(self.names(a), [MUSICIAN])


class PutBack(NpcCase):
    """A manual rollback (RFC-0004 §2.5) and what §2.15 to §2.17 keep: a backup says of whom was met and of the turns what it
    held, and what was deleted or reset after it is done again."""

    def setUp(self):
        super().setUp()
        outside = self.base / "outside"
        outside.mkdir()
        self.play_overrides = {"erasure_log": str(outside / "erasures.jsonl")}

    def test_a_backup_and_what_was_erased_after_it(self):
        from theseed_server.play_store import StoreError
        self.start()
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "晨星")
        for client in (a, b, c):
            self.say(client, "#gate")
        turns = a.call("GET", "/play/v1/turns")[3]["items"]
        self.assertTrue(turns[0]["passages"] and turns[0]["client_turn_id"])
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        self.say(a, "#music")
        self.service.reset_character(b.player_id)
        self.service.delete_actions(c.player_id)
        self.assertEqual((self.names(a), self.names(c)), (sorted([GATE, MUSICIAN]), [GATE]))
        self.stopper()
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        with self.assertRaisesRegex(StoreError, "--after-restore"):
            self.start()
        plain, began = self.settings, self.clock[0]
        self.clock[0] += 5
        self.settings = lambda **play: replace(plain(**play), after_restore=began).check()
        self.start()
        self.settings = plain
        for restarted in (False, True):
            with self.subTest(restarted=restarted):
                again = {user: self.login(user) for user in ("1001", "1002", "1003")}
                self.assertEqual(again["1001"].call("GET", "/play/v1/turns")[3]["items"], turns)
                self.assertEqual(self.names(again["1001"]), [GATE])
                self.assert_error(again["1002"].call("GET", "/play/v1/npcs"), 404, "no_character")
                self.assertEqual((self.names(again["1003"]), again["1003"].call("GET", "/play/v1/turns")[3]["items"]), ([GATE], []))
                self.restart()
        b = self.login("1002")
        self.assertEqual(b.call("POST", "/play/v1/character", {"name": "小滿"})[0], 201)
        self.assertEqual(self.names(b), [])


class PubliclyKnown(NpcCase):
    def test_who_is_known_before_they_are_met(self):
        card(self.a, "npc-gate", GATE, public="true")
        card(self.a, "npc-harbor-keeper", FERRY, public="false")
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.names(a), [GATE])
        self.say(a, "#music")
        self.assertEqual(self.names(a), sorted([GATE, MUSICIAN]))

    def test_the_mark_is_one_cards(self):
        card(self.a, "npc-gate", GATE, public="true")
        card(self.b, "npc-gate", GATE)
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", "zone-b")
        self.assertEqual((self.names(a), self.names(b)), ([GATE], []))

    def test_one_who_waits_for_a_world_flag(self):
        for zone, tag, flag, there in (("zone-a", "#bell", "harbor_bell_rung", self.a),
                                       ("zone-b", "#relic", "zone-a/relic_found", self.b)):
            with self.subTest(flag):
                shutil.rmtree(self.base / "data", True)
                path = card(there, "npc-herald", "報信的人", requires=[flag], public="true")
                self.start()
                a, b = self.player("1001", "阿石", zone), self.player("1002", "小滿")
                self.assertEqual(self.names(a), [])
                self.say(b, tag)
                self.assertEqual(self.names(a), ["報信的人"])
                self.stopper()
                path.unlink()

    def test_no_character_takes_their_name_whole(self):
        """An NPC's id, name and aliases are nobody else's, marked or not (RFC-0004 §2.4); a part of one is anybody's, and
        says nothing of who is listed."""
        names = ("報信的阿嵐", "掌燈嵐姐", "ＡＮＮ", "Npc-Herald")
        for zone in (self.a, self.b):                       # whichever zone the card is of
            for public in ("true", None):
                with self.subTest(zone.name, public=public):
                    shutil.rmtree(self.base / "data", True)
                    path = card(zone, "npc-herald", "報信的阿嵐", public=public, aliases=["掌燈嵐姐", "Ann"])
                    self.start()
                    a = self.login("1001")
                    for name in names:
                        answer = a.call("POST", "/play/v1/character", {"name": name})
                        self.assertEqual(self.assert_error(answer, 422, "invalid_name")["details"], {"reason": "reserved"})
                    self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿嵐"})[0], 201)
                    self.assertEqual(self.names(a), ["報信的阿嵐"] if public and zone == self.a else [])
                    self.stopper()
                    path.unlink()

    def test_it_is_kept_nowhere_and_goes_with_the_mark(self):
        card(self.a, "npc-gate", GATE, public="true")
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.say(b, "#gate")
        self.say(a, "#look", "#look")
        before = self.player_path(a).read_bytes()
        version = a.call("GET", "/play/v1/me")[3]["me"]["state_version"]
        for _ in range(3):
            self.assertEqual(self.names(a), [GATE])
        self.assertEqual(self.player_path(a).read_bytes(), before)
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["state_version"], version)
        state = json.loads(before)
        self.assertEqual((state["met_npcs"], state["previous"]["met_npcs"]), ({}, {}))
        card(self.a, "npc-gate", GATE)
        self.restart_changed()
        self.assertEqual((self.names(a), self.names(b)), ([], [GATE]))

    def test_a_world_whose_cards_are_marked_later(self):
        """The change is accepted like any other of the pack, and kept by the start that accepts it."""
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        card(self.a, "npc-gate", GATE, public="true")
        with self.assertRaisesRegex(StoreError, "world pack changed"):
            self.start()
        self.accept = True
        self.start()
        self.assertEqual(self.names(a), [GATE])
        self.stopper()
        self.accept = False
        self.start()
        self.assertEqual(self.names(a), [GATE])


if __name__ == "__main__":
    unittest.main()
