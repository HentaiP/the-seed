#!/usr/bin/env python3
"""Players who see each other walk (`play.presence`, `theseed_server.play_presence`): what they are told, what they are not,
what somebody who lies, floods or listens can do, and that nothing of it reaches a turn, a record or the log.

    python server/seed-server/tests/test_play_presence.py
"""

from __future__ import annotations

import base64
import json
import os
import re
import socket
import struct
import sys
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

sys.path.insert(0, str(Path(__file__).resolve().parent))

from test_play import ORIGIN, REPO, PlayCase, StoryModel  # noqa: E402

from theseed_server import play_presence as presence  # noqa: E402
from theseed_server.play import PlayError  # noqa: E402
from theseed_server.play_store import BLOCKS_KEPT, TEMP_PREFIX, StoreError  # noqa: E402
from theseed_server.settings import PlayConsent, PlayPresence, PlaySettings, PresenceScene, play_from_config  # noqa: E402

PATH = "/play/v1/presence"
SCENES = (("quay7", PresenceScene(("zone-a",), (-100.0, -100.0, 100.0, 100.0))),)
ON = PlayPresence(enabled=True, scenes=SCENES, max_people=8)
TWO = PlayPresence(enabled=True, scenes=(("quay7", PresenceScene(("zone-a", "zone-b"), (-100.0, -100.0, 100.0, 100.0))),), max_people=8)
NAMED = PlayPresence(enabled=True, scenes=SCENES, max_people=8, names=True)


class Socket:
    """The least a WebSocket client is, and as wrong as a test wants it."""

    def __init__(self, port: int, headers: dict, more: bytes = b""):
        self.sock = socket.create_connection(("127.0.0.1", port), timeout=10)
        lines = [f"GET {PATH} HTTP/1.1", f"Host: 127.0.0.1:{port}", *(f"{k}: {v}" for k, v in headers.items() if v is not None)]
        self.sock.sendall(("\r\n".join(lines) + "\r\n\r\n").encode() + more)
        self.data = b""
        while b"\r\n\r\n" not in self.data:
            got = self.sock.recv(4096)
            if not got:
                break
            self.data += got
        head, _, self.data = self.data.partition(b"\r\n\r\n")
        self.head = head.decode("latin-1")
        self.status = int(self.head.split(" ", 2)[1]) if self.head else 0
        self.code = None                         # of the close

    def raw(self, first: int, payload: bytes, masked=True) -> None:
        size = len(payload)
        head = bytes([first]) + (bytes([size | 0x80 * masked]) if size < 126 else bytes([126 | 0x80 * masked]) + struct.pack(">H", size))
        mask = b"\x11\x22\x33\x44"
        self.sock.sendall(head + (mask + bytes(b ^ mask[i % 4] for i, b in enumerate(payload)) if masked else payload))

    def say(self, value) -> None:
        self.raw(0x81, json.dumps(value).encode())

    def frame(self, timeout: float):
        """(opcode, payload), or None when nothing came in time; ConnectionError once it is over."""
        self.sock.settimeout(timeout)
        try:
            while True:
                if len(self.data) >= 2:
                    size, at = self.data[1] & 127, 2
                    if size == 126 and len(self.data) >= 4:
                        size, at = struct.unpack(">H", self.data[2:4])[0], 4
                    if size != 126 or at == 4:
                        if len(self.data) >= at + size:
                            out = self.data[0] & 15, self.data[at:at + size]
                            self.data = self.data[at + size:]
                            return out
                got = self.sock.recv(65536)
                if not got:
                    raise ConnectionError
                self.data += got
        except TimeoutError:
            return None

    def close(self) -> None:
        self.sock.close()


class Player:
    """Somebody in the scene: what they were told, put together as a page does."""

    def __init__(self, case, client, name=False, **hello):
        self.ws = case.socket(client)
        case.assertEqual(self.ws.status, 101, self.ws.head)
        self.seen: dict[str, list] = {}
        self.names: dict[str, str] = {}
        self.frames: list[dict] = []
        self.ws.say({"scene": "quay7", "csrf": client.csrf, "view": client.view, "name": name, **hello})
        self.closed = None

    def hear(self, seconds: float = 0.5) -> "Player":
        """Listen for so long."""
        end = time.monotonic() + seconds
        while self.closed is None and (left := end - time.monotonic()) > 0:
            try:
                got = self.ws.frame(left)
            except OSError:
                self.closed = 0
                break
            if got is None:
                break
            opcode, payload = got
            if opcode == 8:
                self.closed = struct.unpack(">H", payload[:2])[0]
            elif opcode == 1:
                said = json.loads(payload)
                self.frames.append(said)
                if said.get("all"):
                    self.seen.clear()
                for one in said.get("p", ()):
                    self.seen[one[0]] = one
                for code in said.get("g", ()):
                    self.seen.pop(code, None)
                self.names.update(said.get("n", {}))
        return self

    def until(self, what, seconds: float = 5.0) -> "Player":
        end = time.monotonic() + seconds
        while not what(self):
            if time.monotonic() > end or self.closed is not None:
                raise AssertionError(f"it never came: seen {self.seen}, closed {self.closed}, last {self.frames[-3:]}")
            self.hear(0.1)
        return self

    def at(self, x, z, turn=0, act=0, y=0) -> "Player":
        self.ws.say([x, y, z, turn, act])
        return self


class PresenceCase(PlayCase):
    play_overrides = {"presence": ON}

    def setUp(self):
        super().setUp()
        self.persons = {}

    def person(self, n: int):
        if n in self.persons:
            return self.persons[n]
        client = self.persons[n] = self.player(f"user-{n}", f"旅人{'甲乙丙丁戊己庚'[n]}號")
        client.view = client.call("GET", "/play/v1/session")[3]["session"]["view"]
        return client

    def headers(self, client=None, **more) -> dict:
        return {"Connection": "Upgrade", "Upgrade": "websocket", "Sec-WebSocket-Version": "13", "Origin": ORIGIN,
                "Sec-WebSocket-Key": base64.b64encode(os.urandom(16)).decode(), "Sec-WebSocket-Protocol": presence.PROTOCOL,
                **({"Cookie": f"__Host-seed_play={client.cookie}"} if client else {}), **more}

    def socket(self, client=None, more: bytes = b"", **headers) -> Socket:
        ws = Socket(self.port, self.headers(client, **{k.replace("_", "-"): v for k, v in headers.items()}), more)
        self.addCleanup(ws.close)
        return ws

    @property
    def hub(self):
        return self.app.play_routes.presence

    def two(self, names=(False, False)):
        self.a, self.b = self.person(0), self.person(1)
        a, b = Player(self, self.a, names[0]), Player(self, self.b, names[1])
        a.at(0, 0)
        b.at(200, 0)
        return a.until(lambda p: p.seen), b.until(lambda p: p.seen)


class SettingsTests(unittest.TestCase):
    def test_what_may_be_said(self):
        self.assertFalse(PlaySettings().check().presence.enabled)
        good = {"enabled": True, "max_people": 100, "names": True, "scenes": {"harbor": {"zones": ["zone-001"], "bounds": [-1, -2, 3, 4.5]}}}
        got = play_from_config({"presence": good}).check().presence
        self.assertEqual((got.max_people, got.names, got.scenes), (100, True, (("harbor", PresenceScene(("zone-001",), (-1.0, -2.0, 3.0, 4.5))),)))
        scene = lambda **more: {"scenes": {"harbor": {"zones": ["z"], "bounds": [0, 0, 1, 1], **more}}}      # noqa: E731
        for bad in ({"enabled": True}, {"max_people": 0}, {"max_people": 501}, {"shown_max": 51}, {"radius_m": 4}, {"radius_m": 501}, {"names": 1},
                    {"else": 1}, {"scenes": {"harbor": 1}}, {"scenes": {"harbor": {"zones": ["z"]}}}, scene(bounds=[0, 0, 1]), scene(bounds=[0, 0, 0, 1]),
                    scene(bounds=[0, 0, "1", 1]), scene(bounds=[0, 0, True, 1]), scene(bounds=[0, 0, 1e6, 1]), scene(bounds=[0, 0, 10**400, 1]),
                    scene(zones=[" "]), scene(zones=[]), scene(zones="z"), scene(zones=[1]), scene(zone="z"), scene(more=1),
                    {"scenes": {"a b": {"zones": ["z"], "bounds": [0, 0, 1, 1]}}}):
            with self.subTest(bad=bad), self.assertRaisesRegex(ValueError, "play.presence"):
                play_from_config({"presence": bad}).check()

    def test_the_people_need_connections(self):
        case = PresenceCase()
        case.base = Path("/nowhere")
        with self.assertRaisesRegex(ValueError, "max_people together must be less than max_connections"):
            case.settings(presence=PlayPresence(enabled=True, scenes=SCENES, max_people=40))


    def test_the_notice_says_it_only_where_it_is_so(self):
        off, on = PlaySettings(consent=PlayConsent(enabled=True)), PlaySettings(consent=PlayConsent(enabled=True), presence=ON)
        self.assertNotIn("看見其他玩家", off.check().consent_notice())
        self.assertTrue(on.check().consent_notice().startswith(off.consent_notice()))
        self.assertIn("位置不會保存", on.consent_notice())
        self.assertEqual(PlaySettings(consent=PlayConsent(enabled=True, notice="自己的"), presence=ON).check().consent_notice(), "自己的")


class FrameTests(unittest.TestCase):
    def test_a_frame_is_taken_whole_or_not_at_all(self):
        whole = bytes([0x81, 0x83, 1, 2, 3, 4, ord("a") ^ 1, ord("b") ^ 2, ord("c") ^ 3])
        for cut in range(len(whole)):
            held = bytearray(whole[:cut])
            self.assertIsNone(presence.take_frame(held))
            self.assertEqual(bytes(held), whole[:cut])
        held = bytearray(whole + b"\x81")
        self.assertEqual(presence.take_frame(held), (1, b"abc"))
        self.assertEqual(bytes(held), b"\x81")
        self.assertEqual(presence.take_frame(bytearray([0x89, 0x80, 1, 2, 3, 4])), (9, b""))

    def test_what_this_protocol_has_no_use_for_is_refused_by_its_head(self):
        for name, head, code in (("not masked", [0x81, 3], 1002), ("an extension's bit", [0xC1, 0x83], 1002), ("a part", [0x01, 0x83], 1002),
                                 ("the rest of one", [0x80, 0x83], 1002), ("no such kind", [0x83, 0x83], 1002), ("a long ping", [0x89, 0xFE], 1002),
                                 ("too long", [0x81, 0xFE, 2, 1], 1009), ("far too long", [0x81, 0xFF], 1009)):
            with self.subTest(name), self.assertRaises(presence.Refused) as caught:
                presence.take_frame(bytearray(head))
            self.assertEqual(caught.exception.code, code)

    def test_a_message_is_a_place_a_word_or_nothing(self):
        self.assertEqual(presence.read_message(b"[1,2,3,4,5]"), (1, 2, 3, 4, 5))
        self.assertEqual(presence.read_message(b"0"), 0)
        for bad in (b"[1,2,3,4]", b"[1,2,3,4,5,6]", b"[1.5,2,3,4,5]", b"[1e3,2,3,4,5]", b"[NaN,2,3,4,5]", b"[true,2,3,4,5]", b'["1",2,3,4,5]', b"2", b"true",
                    b"null", b'"x"', b"", b"\xff", b"[" * 400, b"[[1],2,3,4,5]"):
            with self.subTest(bad), self.assertRaises(presence.Refused):
                presence.read_message(bad)

    def test_the_answer_to_a_key(self):
        self.assertEqual(presence.accept_of("dGhlIHNhbXBsZSBub25jZQ=="), "s3pPLMBiTxaQ9kYGzzhZRbK+xOo=")       # RFC 6455 §1.3
        for bad in ("", "x", "dGhlIHNhbXBsZSBub25j", "dGhlIHNhbXBsZSBub25jZQ==　"):
            self.assertIsNone(presence.accept_of(bad))


class OffTests(PlayCase):
    def test_there_is_no_such_route_no_thread_and_no_word_of_it(self):
        self.start()
        client = self.player("user-1", "旅人甲號")
        other = client.call("GET", "/play/v1/presenc")
        got = client.call("GET", PATH, headers={"Connection": "Upgrade", "Upgrade": "websocket", "Origin": ORIGIN})
        same = lambda a: (a[0], [h for h in a[1] if h[0] not in ("date", "x-request-id")], re.sub(rb"r_[0-9a-f]+", b"", a[2]))      # noqa: E731
        self.assertEqual(same(got), same(other))
        self.assertEqual(got[0], 404)
        self.assertEqual(self.call("GET", PATH)[0], 401)
        self.assertNotIn("presence", client.call("GET", "/play/v1/session")[3]["session"])
        self.assertEqual([t.name for t in threading.enumerate() if "presence" in t.name], [])


class StartTests(PresenceCase):
    def test_failed_presence_start_releases_the_service_and_data_directory(self):
        import io
        from theseed_server import play_http
        from theseed_server.app import start

        with mock.patch.object(play_http, "PlayRoutes", wraps=play_http.PlayRoutes) as routes, \
                mock.patch.object(presence.selectors, "DefaultSelector") as selector, \
                mock.patch.object(socket, "socketpair", side_effect=OSError("no socket pair")):
            with self.assertRaisesRegex(OSError, "no socket pair"):
                start(self.settings(), log=io.StringIO(), play={"discord": self.discord, "models": self.model})
        service = routes.call_args.args[0]
        self.addCleanup(service.close)
        self.assertFalse(service._ticker.is_alive())
        selector.return_value.close.assert_called_once_with()
        self.start()

    def test_a_zone_the_pack_does_not_have_is_no_start(self):
        wrong = PlayPresence(enabled=True, scenes=(("quay7", PresenceScene(("zone-a", "zone-z"), (-1.0, -1.0, 1.0, 1.0))),), max_people=8)
        with self.assertRaisesRegex(StoreError, "play.presence.scenes names 1 zone.*zone-z"):
            self.start(presence=wrong)


class SeeingTests(PresenceCase):
    def test_two_see_each_other_come_walk_turn_stand_and_go(self):
        self.start()
        a, b = self.two()
        (code, x, y, z, turn, act, age, look), = b.seen.values()
        self.assertEqual((x, y, z, turn, act), (0, 0, 0, 0, 0))
        self.assertTrue(0 <= look < presence.LOOKS and 0 <= age < 1000)
        self.assertEqual(b.frames[1].get("all"), 1)
        time.sleep(0.2)
        a.at(150, -40, 64, 1)
        b.until(lambda p: p.seen[code][1:6] == [150, 0, -40, 64, 1])
        self.assertEqual(len(b.seen[code]), 7)                   # (how they look was said once)
        a.at(150, -40, 64, 0)
        b.until(lambda p: p.seen[code][5] == 0)
        quiet = len(b.frames)
        b.hear(0.7)
        self.assertEqual(len(b.frames), quiet)                   # who stands still costs nothing
        a.ws.raw(0x88, struct.pack(">H", 1001))                  # the page was closed
        start = time.monotonic()
        b.until(lambda p: not p.seen)
        self.assertLess(time.monotonic() - start, 1.0)

    def test_what_is_said_of_somebody_says_nothing_of_their_account(self):
        self.start()
        a, b = self.two()
        told = json.dumps(b.frames, ensure_ascii=False)
        for secret in (self.a.player_id, self.a.csrf, self.a.view, "旅人", "user-0"):
            self.assertNotIn(secret, told)
        code, = b.seen
        a.ws.say(0)                                              # and the next stay has another code
        b.until(lambda p: not p.seen)
        a.at(0, 0)
        b.until(lambda p: p.seen)
        self.assertNotIn(code, b.seen)

    def test_who_is_not_seen_sees_nobody(self):
        self.start()
        a, b = self.two()
        a.ws.say(0)
        b.until(lambda p: not p.seen)
        heard = len(a.frames)
        b.at(300, 0)
        a.hear(1.5)
        self.assertEqual(len(a.frames), heard)
        c = Player(self, self.person(2)).hear(1.5)               # one who never says where they are
        self.assertEqual((c.frames, b.hear(0.1).seen), ([{"tick": 200}], {}))

    def test_who_has_stood_for_an_hour_is_seen_by_who_comes_now(self):
        self.start()
        a, _ = self.two()
        self.app.play_routes.presence.people["quay7"][self.a.player_id].at -= 3600
        c = Player(self, self.person(2)).at(0, 100).until(lambda p: len(p.seen) == 2)
        self.assertEqual(max(one[6] for one in c.seen.values()), presence.OLD_MS)

    def test_far_away_nobody_is_told_of_and_only_the_nearest(self):
        self.start(presence=PlayPresence(enabled=True, scenes=SCENES, max_people=8, radius_m=10, shown_max=1))
        a, b, c = (Player(self, self.person(n)) for n in range(3))
        a.at(0, 0)
        b.at(300, 0)
        c.at(700, 0)
        a.until(lambda p: p.seen)
        a.hear(1.4)
        self.assertEqual([one[1] for one in a.seen.values()], [300])          # the nearest of two
        time.sleep(0.6)
        c.at(1500, 0)
        a.hear(1.4)
        c.hear(3)
        self.assertEqual(([one[1] for one in a.seen.values()], c.seen), ([300], {}))          # and nobody as far as that

    def test_a_name_is_read_beside_them_when_the_server_and_they_agree(self):
        self.start(presence=NAMED)
        a, b = self.two(names=(True, False))
        b.until(lambda p: p.names)
        self.assertEqual(list(b.names.values()), ["旅人甲號"])
        self.assertEqual(a.hear(0.8).names, {})                  # b did not agree
        c = Player(self, self.person(2), True).at(3000, 0)
        c.until(lambda p: len(p.seen) == 2).hear(0.5)
        self.assertEqual(c.names, {})                            # too far to read one

    def test_presence_only_shows_the_layer_told_and_nobody_under_reset(self):
        service = self.start(loop=True)
        pid = self.person(0).player_id
        key = next(iter(service.sessions))
        world = service.world
        state = world.players[pid]
        state.previous = state.to_json()
        state.state_version += 1
        state.living = {"hand": "長槍"}
        with mock.patch.object(service, "_untold", return_value=object()), \
                mock.patch.object(world, "on_the_road", side_effect=lambda player, *_: player.living):
            self.assertIsNone(service.presence_of([(pid, key)])[key][3])
            state.zone_id = "zone-b"                 # no version to show before the correction
            self.assertEqual(service.presence_of([(pid, key)]), {})
        world.removing.add(pid)
        self.assertEqual(service.presence_of([(pid, key)]), {})
        world.removing.clear()
        state.removing = True
        self.assertEqual(service.presence_of([(pid, key)]), {})

    def test_one_bad_bag_or_road_does_not_stop_the_hub(self):
        world = self.start(loop=True).world
        bad = self.person(2)

        def fail():
            raise ValueError("bad bag")

        with mock.patch.object(world, "bag_reader", side_effect=lambda state, *_: fail if state.player_id == bad.player_id else None):
            self.assertEqual(Player(self, bad).until(lambda p: p.closed is not None).closed, presence.NOT_IN)
            a, b = self.two()
        road = world.on_the_road
        with mock.patch.object(world, "on_the_road", side_effect=lambda state, *args: fail() if state.player_id == self.a.player_id
                               else road(state, *args)):
            self.assertEqual(a.until(lambda p: p.closed is not None).closed, presence.NOT_IN)
            b.until(lambda p: not p.seen)
            Player(self, self.person(3)).at(0, 0).until(lambda p: len(p.seen) == 1)
        self.assertTrue(self.hub.thread.is_alive())

    def test_what_somebody_holds_is_told_once_and_again_when_it_is_another(self):
        self.start()                                                          # (without `play.loop`: not a word of it)
        a, b = self.two()
        self.assertEqual([said["h"] for p in (a, b) for said in p.frames if "h" in said], [])
        held = {self.a.player_id: "青銅劍", self.b.player_id: ""}
        real = self.hub.ask
        self.hub.ask = lambda asked: {key: (*found, held[pid]) for pid, key in asked if (found := real([(pid, key)]).get(key))}
        a.until(lambda p: any("h" in said for said in p.frames))
        b.until(lambda p: any("h" in said for said in p.frames))
        of = lambda p: [next(iter(said["h"].values())) for said in p.frames if "h" in said]                  # noqa: E731
        self.assertEqual((of(a), of(b)), ([""], ["青銅劍"]))
        self.assertEqual([list(said["h"]) for said in b.frames if "h" in said], [list(b.seen)])
        b.at(210, 0).hear(1.5)
        self.assertEqual((of(a), of(b)), ([""], ["青銅劍"]))                    # (walking says nothing of it)
        held[self.a.player_id] = "長槍"
        b.until(lambda p: of(p) == ["青銅劍", "長槍"])
        a.at(0, 90000).hear(1.5)
        a.at(0, 0)
        b.until(lambda p: len(of(p)) == 3)                                    # (who comes again is told of anew)

    def test_a_new_page_can_withdraw_a_name_already_seen(self):
        self.start(presence=NAMED)
        a, b = self.two(names=(True, False))
        old, = b.until(lambda p: p.names).names
        again = Player(self, self.a, False).at(50, 0)
        again.until(lambda p: p.seen)
        b.until(lambda p: any(one[1] == 50 for one in p.seen.values()))
        self.assertNotIn(old, b.seen)
        self.assertTrue(b.names.keys().isdisjoint(b.seen))
        self.assertEqual(a.until(lambda p: p.closed).closed, presence.ELSEWHERE)

    def test_without_the_setting_no_name_goes_out_whatever_they_agree_to(self):
        self.start()
        _, b = self.two(names=(True, True))
        self.assertEqual(b.hear(0.8).names, {})

    def test_the_session_says_where_it_is_offered(self):
        self.start(presence=NAMED)
        self.assertEqual(self.person(0).call("GET", "/play/v1/session")[3]["session"]["presence"], {"scenes": ["quay7"], "names": True})


class ReservationTests(PresenceCase):
    def test_a_failed_handoff_releases_the_reservation(self):
        self.start()
        h = mock.Mock()
        h.headers.get_all.side_effect = lambda name: [self.headers()[name]]
        h.rfile.taken.side_effect = ValueError("no inbox")
        with self.assertRaises(ValueError):
            self.app.play_routes.do_presence(h, "GET", "pid", "key", None, {}, None)
        self.assertFalse(self.hub.held)

    def test_one_overlap_while_reconnecting(self):
        self.start(presence=PlayPresence(enabled=True, scenes=SCENES, max_people=1))
        first = self.person(0)
        self.assertEqual(self.socket(first).status, 101)
        self.assertEqual(self.socket(first).status, 101)
        self.assertEqual(self.socket(first).status, 429)
        self.assertEqual(self.hub.held[first.player_id], 2)

    def test_capacity_counts_reservations_and_releases_them(self):
        self.start()
        hub = self.hub
        self.assertEqual(hub.connection_limit, self.service.settings.max_connections - self.service.cfg.max_streams - 1)
        with mock.patch.object(hub, "connection_limit", 3):
            self.assertIsNone(hub.begin("a")[1])
            self.assertIsNone(hub.begin("a")[1])
            self.assertIsNotNone(hub.begin("a")[1])
            self.assertIsNone(hub.begin("b")[1])
            self.assertIsNotNone(hub.begin("c")[1])
            hub.drop("a")
            self.assertIsNone(hub.begin("c")[1])
            for player in ("a", "b", "c"):
                hub.drop(player)
            self.assertFalse(hub.held)

    def test_a_closed_line_has_no_more_input_or_output(self):
        self.start()
        sock = mock.Mock()
        line = presence._Line(sock, "a", "k", b"pending", 0, 0)
        hub = self.hub
        with mock.patch.object(hub, "lines", {line}), mock.patch.object(hub.selector, "unregister"):
            hub._over(line)
            self.assertFalse(line.inbox)
            self.assertTrue(line.done.is_set())
            hub._send(line, b"later")
            sock.send.assert_not_called()

    def test_modify_failure_only_closes_the_affected_line(self):
        hub = object.__new__(presence.Hub)
        hub.now = lambda: 1
        hub.selector = mock.Mock()
        hub.selector.modify.side_effect = OSError("closed")
        stuck, other = [presence._Line(mock.Mock(), pid, "key", b"", 0, 0) for pid in "ab"]
        hub.lines = {stuck, other}
        stuck.sock.send.side_effect = BlockingIOError()
        hub._send(stuck, b"data")
        self.assertTrue(stuck.done.is_set())
        self.assertEqual(hub.lines, {other})
        self.assertFalse(other.done.is_set())

    def test_shutdown_only_writes_between_frames_on_registered_connections(self):
        import collections
        hub = object.__new__(presence.Hub)
        fresh, partial, ready = [presence._Line(mock.Mock(), pid, "key", b"", 0, 0) for pid in "abc"]
        partial.outbox.extend(b"unfinished")
        hub.new = collections.deque([fresh])
        hub.lines = {partial, ready}
        hub._end_lines()
        for line in (fresh, partial, ready):
            self.assertTrue(line.done.is_set())
        fresh.sock.send.assert_not_called()
        partial.sock.send.assert_not_called()
        ready.sock.send.assert_called_once_with(presence.frame(8, presence.STOPPING.to_bytes(2, "big")))

    def test_delayed_socket_handoff_does_not_replace_the_newer_page(self):
        self.start()
        client = self.person(0)
        waiting, release = threading.Event(), threading.Event()
        original = self.hub.hold
        def hold(*args, **kwargs):
            if not waiting.is_set():
                waiting.set()
                release.wait(8)
            original(*args, **kwargs)
        with mock.patch.object(self.hub, "hold", hold):
            try:
                first = self.socket(client)
                self.assertTrue(waiting.wait(3))
                second = Player(self, client)
                self.assertEqual(second.ws.frame(3)[0], 1)
            finally:
                release.set()
            first.say({"scene": "quay7", "csrf": client.csrf, "view": client.view, "name": False})
            self.assertEqual(first.frame(3), (8, presence.ELSEWHERE.to_bytes(2, "big")))
            second.ws.raw(0x89, b"here")
            self.assertEqual(second.ws.frame(3), (10, b"here"))

    def test_overlapping_hellos_do_not_cut_off_the_newer_page(self):
        self.start()
        client = self.person(0)
        first, second = self.socket(client), self.socket(client)
        hello = {"scene": "quay7", "csrf": client.csrf, "view": client.view, "name": False}
        first.say(hello)
        self.assertEqual(first.frame(3)[0], 1)
        first.say(1)
        second.say(hello)
        self.assertEqual(second.frame(3)[0], 1)
        self.assertEqual(first.frame(3), (8, presence.ELSEWHERE.to_bytes(2, "big")))

    def test_replacement_view_ends_the_old_stay_before_the_periodic_check(self):
        self.start(presence=NAMED)
        first, observer = self.two(names=(True, True))
        original = self.hub.ask
        def changed(asked):
            keys = {key for pid, key in asked if pid == self.a.player_id}
            return {key: (*who[:2], "replacement", *who[3:]) if key in keys else who
                    for key, who in original(asked).items()}
        old, = observer.seen
        with mock.patch.object(self.hub, "ask", changed):
            new = Player(self, self.a, name=True, view="replacement")
            new.at(100, 0)
            first.until(lambda p: p.closed is not None)
            self.assertEqual(first.closed, presence.VIEW_CHANGED)
            observer.until(lambda p: p.seen and old not in p.seen, 5)

    def test_view_change_ends_a_stay_even_with_the_same_name(self):
        self.start(presence=NAMED)
        a = Player(self, self.person(0), name=True).hear(0.2)
        original = self.hub.ask
        def changed(asked):
            return {key: (*who[:2], "new-view", *who[3:]) for key, who in original(asked).items()}
        with mock.patch.object(self.hub, "ask", changed):
            a.until(lambda p: p.closed is not None)
        self.assertEqual(a.closed, presence.VIEW_CHANGED)


class ComingAndGoingTests(PresenceCase):
    def test_a_page_not_looked_at_stands_a_while_is_told_nothing_and_comes_back(self):
        self.start()
        with mock.patch.object(presence, "AWAY_SECONDS", 1.0):
            a, b = self.two()
            a.at(100, 0, act=1)
            code, = b.until(lambda p: next(iter(p.seen.values()))[5] == 1).seen
            a.hear(0.3)
            a.ws.say(1)
            b.until(lambda p: p.seen[code][5] == 0)              # they stand: nobody walks on the spot
            heard = len(a.frames)
            b.at(250, 0)
            b.until(lambda p: not p.seen, 3)
            a.hear(0.3)
            self.assertEqual(len(a.frames), heard)
            a.at(100, 0)
            a.until(lambda p: next(iter(p.seen.values()))[1] == 250)
            self.assertEqual(a.frames[heard].get("all"), 1)
            b.until(lambda p: p.seen)

    def test_a_page_nobody_looks_at_gives_its_place_back_after_a_while(self):
        self.start(presence=PlayPresence(enabled=True, scenes=SCENES, max_people=2))
        with mock.patch.object(presence, "AWAY_KEPT", 1.5), mock.patch.object(presence, "AWAY_SECONDS", 0.3):
            a, b = self.two()
            self.assertEqual(self.socket(self.person(2)).status, 429)
            began = time.monotonic()
            while a.closed is None and time.monotonic() < began + 5:         # (to say it again and again does not make it longer)
                a.ws.say(1)
                a.hear(0.2)
            self.assertEqual(a.closed, presence.AWAY)
            deadline = time.monotonic() + 3
            while (status := self.socket(self.person(2)).status) != 101 and time.monotonic() < deadline:
                time.sleep(0.1)
            self.assertEqual(status, 101)
            self.assertIsNone(b.hear(0.2).closed)

    def test_who_went_on_to_another_zone_while_their_line_was_broken_is_there_and_not_where_they_were(self):
        self.start(presence=TWO)
        a, b = self.two()
        old, = b.seen
        a.ws.close()
        time.sleep(0.3)
        real = self.hub.ask
        elsewhere = lambda asked: {key: (("zone-b" if pid == self.a.player_id else who[0]), *who[1:])        # noqa: E731
                                   for pid, key in asked for who in [real([(pid, key)]).get(key)] if who}
        with mock.patch.object(self.hub, "ask", elsewhere):
            again = Player(self, self.a).at(50, 0)
            b.until(lambda p: old not in p.seen, 2)
            self.assertEqual((again.hear(4).seen, b.hear(0.3).seen), ({}, {}))
            self.assertEqual([p.zone for p in self.hub.people["quay7"].values() if p.pid == self.a.player_id], ["zone-b"])

    def test_a_connection_that_breaks_is_the_same_person_for_a_moment(self):
        self.start()
        with mock.patch.object(presence, "LINGER_SECONDS", 1.5):
            a, b = self.two()
            code, = b.seen
            a.ws.close()                                         # nothing was said: the network went
            time.sleep(0.4)
            self.assertIn(code, b.hear(0.2).seen)
            again = Player(self, self.a).at(50, 0)
            again.until(lambda p: p.seen)
            b.until(lambda p: p.seen.get(code, [0, 0])[1] == 50)
            again.ws.close()
            b.until(lambda p: not p.seen, 4)

    def test_who_sits_sits_on_while_their_page_is_not_looked_at_and_when_their_line_breaks(self):
        self.start()
        a, b = self.two()
        a.at(0, 0, act=presence.SITS)
        code, = b.until(lambda p: next(iter(p.seen.values()))[5] == presence.SITS).seen
        a.ws.say(1)
        self.assertEqual(b.hear(0.7).seen[code][5], presence.SITS)
        a.at(0, 0, act=presence.SITS)
        a.ws.close()
        self.assertEqual(b.hear(0.7).seen[code][5], presence.SITS)

    def test_one_who_opens_a_second_page_is_there_once(self):
        self.start()
        a, b = self.two()
        code, = b.seen
        second = Player(self, self.a).at(60, 0)
        a.until(lambda p: p.closed is not None)
        self.assertEqual(a.closed, presence.ELSEWHERE)
        b.until(lambda p: p.seen.get(code, [0, 0])[1] == 60)
        self.assertEqual(len(b.seen), 1)
        self.assertIsNone(second.hear(0.3).closed)

    def test_who_stands_is_there_again_once_their_player_is_in_a_zone_of_the_scene(self):
        self.start(presence=TWO)
        a, b = self.two()
        self.service.move_player(self.a.player_id, "zone-b")     # the scene shows it too: each sees those of their own zone
        b.until(lambda p: not p.seen)
        a.until(lambda p: not p.seen)
        self.assertEqual((a.hear(1.5).seen, b.hear(0.1).seen, len(self.hub.people["quay7"])), ({}, {}, 2))
        self.service.move_player(self.b.player_id, "zone-b")     # neither says a word more
        a.until(lambda p: p.seen)
        b.until(lambda p: p.seen)
        self.assertEqual([one[1:4] for one in b.seen.values()], [[0, 0, 0]])

    def test_who_is_away_or_nowhere_is_not_put_back_by_the_server(self):
        self.start()
        with mock.patch.object(presence, "AWAY_SECONDS", 0.3), mock.patch.object(presence, "STAY_SECONDS", 0.0):
            a, b = self.two()
            for word in (0, 1):
                a.ws.say(word)
                b.until(lambda p: not p.seen)
                self.assertEqual(b.hear(2.2).seen, {})
                a.at(0, 0)
                b.until(lambda p: p.seen)

    def member_no_more(self, client) -> None:
        with self.service.lock:
            self.service._mark_not_member(client.player_id, self.now())

    def test_the_end_of_a_session_a_membership_or_a_character_is_the_end(self):
        self.start()
        for n, (what, code) in enumerate({
            "a logout": (lambda c: c.call("POST", "/play/v1/auth/logout"), presence.NOT_IN),
            "a revocation": (lambda c: self.service.revoke_sessions(c.player_id), presence.NOT_IN),
            "a member no more": (self.member_no_more, presence.NOT_IN),
            "a character reset": (lambda c: self.service.reset_character(c.player_id), presence.NOT_IN),
        }.values()):
            client = self.person(n)
            with self.subTest(n):
                one = Player(self, client).at(0, 0).hear(0.3)
                what(client)
                self.assertEqual(one.until(lambda p: p.closed is not None).closed, code)

    def test_only_in_the_zone_the_scene_shows(self):
        self.start()
        a, b = self.two()
        zone = next(z for z in self.service.zones if z != "zone-a")
        self.service.move_player(self.a.player_id, zone)
        b.until(lambda p: not p.seen)
        a.at(10, 0).hear(0.5)
        self.assertEqual(b.hear(0.5).seen, {})
        self.service.move_player(self.a.player_id, "zone-a")
        time.sleep(1.2)
        a.at(10, 0)
        b.until(lambda p: p.seen)

    def test_a_silent_connection_is_asked_and_then_let_go(self):
        self.start()
        with mock.patch.object(presence, "QUIET_SECONDS", 0.5), mock.patch.object(presence, "LOST_SECONDS", 2.5):
            ws = self.socket(client := self.person(0))
            ws.say({"scene": "quay7", "csrf": client.csrf, "view": client.view, "name": False})
            self.assertEqual(ws.frame(5)[0], 1)
            self.assertEqual(ws.frame(5), (9, b""))
            with self.assertRaises(ConnectionError):
                while ws.frame(6) is not None:
                    pass

    def test_a_stop_says_so_and_waits_for_nobody(self):
        self.start()
        a, _ = self.two()
        began = time.monotonic()
        self.stopper()
        self.assertLess(time.monotonic() - began, 5)
        self.assertEqual(a.until(lambda p: p.closed is not None).closed, presence.STOPPING)


class AttackTests(PresenceCase):
    def test_a_page_of_another_site_gets_no_socket_and_one_without_the_token_no_word(self):
        self.start()
        client = self.person(0)
        for more in ({"Origin": None}, {"Origin": "https://evil.test"}, {"Origin": "null"}, {"Cookie": None}, {"Cookie": "__Host-seed_play=x"}):
            with self.subTest(more):
                self.assertIn(self.socket(client, **more).status, (401, 403))
        for more in ({"Upgrade": None}, {"Upgrade": "h2c"}, {"Connection": "close"}, {"Sec_WebSocket_Version": "8"}, {"Sec_WebSocket_Key": "short"},
                     {"Sec_WebSocket_Protocol": "chat"}):
            with self.subTest(more):
                self.assertEqual(self.socket(client, **more).status, 426)
        other = self.person(1)
        for hello, code in (({"csrf": other.csrf}, presence.NOT_IN), ({"csrf": "é"}, presence.NOT_IN), ({"view": other.view}, presence.VIEW_CHANGED),
                            ({"scene": "castle"}, presence.BAD), ({"player": other.player_id}, presence.BAD), ({"name": 1}, presence.BAD)):
            with self.subTest(hello):
                self.assertEqual(Player(self, client, **hello).until(lambda p: p.closed is not None).closed, code)
        ws = self.socket(client)
        ws.say([0, 0, 0, 0, 0])                                  # a place before the token
        self.assertEqual(ws.frame(5), (8, struct.pack(">H", presence.BAD)))

    def test_nobody_speaks_for_another(self):
        self.start()
        a, b = self.two()
        code, = b.seen
        mallory = Player(self, self.person(2)).at(0, 100)
        mallory.until(lambda p: len(p.seen) == 2)
        for lie in ([code, 9000, 0, 0, 0, 1], {"code": code, "p": [9000, 0, 0, 0, 0]}, {"t": 1, "g": [code]}):
            with self.subTest(lie):
                m = Player(self, self.person(3))
                m.ws.say(lie)
                self.assertEqual(m.until(lambda p: p.closed is not None).closed, presence.BAD)
        b.hear(0.5)
        self.assertEqual(b.seen[code][1:4], [0, 0, 0])

    def test_places_that_are_none_and_jumps(self):
        self.start()
        a, b = self.two()
        code, = b.seen
        for bad in ([0, 0, 0, 256, 0], [0, 0, 0, -1, 0], [0, 0, 0, 0, presence.ACTS]):
            m = Player(self, self.person(2))
            m.ws.say(bad)
            self.assertEqual(m.until(lambda p: p.closed is not None).closed, presence.BAD)
        a.at(9000, 9000)                                         # one jump may be a gate of the scene's
        b.until(lambda p: code not in p.seen)                    # (farther than anybody is shown)
        a.at(0, 0)
        self.assertEqual(b.hear(1.5).seen, {})                   # the way back at once is not taken,
        b.until(lambda p: p.seen, 4)                             # but when it may be, though they stand there and say no more
        self.assertEqual(next(iter(b.seen.values()))[1:4], [0, 0, 0])
        for outside in ([10001, 0, 0, 0, 0], [0, 0, 10 ** 60, 0, 0], [0, presence.HIGH + 1, 0, 0, 0]):
            a.ws.say(outside)
            b.until(lambda p: not p.seen)
            a.at(0, 0)
            b.until(lambda p: p.seen)

    def test_a_flood_is_cut_off_and_its_player_shut_out_and_nobody_else_notices(self):
        self.start()
        a, b = self.two()
        code, = a.seen
        flood = Player(self, client := self.person(2)).at(0, 300)
        one = json.dumps([0, 0, 300, 0, 0]).encode()
        data = bytes([0x81, 0x80 | len(one), 0, 0, 0, 0]) + one
        try:
            for _ in range(40):
                flood.ws.sock.sendall(data * 50)
        except OSError:
            pass
        for n in range(5):                                       # the others go on walking
            b.at(200 + n * 10, 0, act=1)
            a.until(lambda p, x=200 + n * 10: p.seen[code][1] == x, 2)
        self.assertIn(flood.until(lambda p: p.closed is not None).closed, (0, presence.FLOODED))
        again = self.socket(client)
        self.assertEqual(again.status, 429)
        self.assertRegex(again.head, r"(?i)retry-after: (5\d|60)")

    def test_what_is_no_message_of_ours_ends_the_connection_alone(self):
        self.start()
        a, b = self.two()
        for n, (first, payload, masked, code) in enumerate(((0x81, b"x" * 600, True, 1009), (0x81, b"0", False, 1002), (0x01, b"[1,", True, 1002),
                                                             (0x82, b"0", True, 1003), (0xC1, b"0", True, 1002), (0x81, b"[" * 500, True, presence.BAD))):
            with self.subTest(n):
                one = Player(self, self.person(2 + n % 3))
                one.ws.raw(first, payload, masked)
                self.assertEqual(one.until(lambda p: p.closed is not None).closed, code)
        b.at(210, 0)
        a.until(lambda p: next(iter(p.seen.values()))[1] == 210)

    def test_the_minute_limit_survives_closing_the_last_socket(self):
        self.start(presence=PlayPresence(enabled=True, scenes=SCENES, max_people=1))
        client = self.person(0)
        with mock.patch.object(self.hub, "now", return_value=int(time.monotonic())) as clock:
            for _ in range(20):
                ws = self.socket(client)
                self.assertEqual(ws.status, 101)
                ws.close()
                deadline = time.monotonic() + 5
                while True:
                    with self.hub.lock:
                        if client.player_id not in self.hub.held:
                            break
                    self.assertLess(time.monotonic(), deadline, "the last socket was not released")
                    time.sleep(0.01)
            self.assertEqual(self.socket(client).status, 429)
            clock.return_value += 59
            self.assertEqual(self.socket(client).status, 429)
            clock.return_value += 1
            self.assertEqual(self.socket(client).status, 101)

    def test_connecting_again_and_again_is_slowed_down_and_the_house_is_full_once(self):
        self.start(presence=PlayPresence(enabled=True, scenes=SCENES, max_people=1))
        first, second = self.person(0), self.person(1)
        keep = Player(self, first).hear(0.2)
        self.assertEqual(self.socket(second).status, 429)
        # One connection stays up. Release each overlap before testing the
        # next admission, so only the minute limit can reject the last one.
        self.assertEqual(presence.COMES_A_MINUTE, 20)
        for _ in range(presence.COMES_A_MINUTE - 1):
            overlap = self.socket(first)
            self.assertEqual(overlap.status, 101)
            self.assertEqual(self.socket(first).status, 429)
            overlap.close()
            deadline = time.monotonic() + 5
            while True:
                with self.hub.lock:
                    if self.hub.held[first.player_id] == 1:
                        break
                self.assertLess(time.monotonic(), deadline, "the overlap was not released")
                time.sleep(0.01)
        self.assertEqual(self.socket(first).status, 429)
        self.assertIsNone(keep.hear(0.1).closed)

    def test_blocking_goes_both_ways_and_a_guessed_code_says_nothing(self):
        self.start()
        a, b = self.two()
        for guess in ("AAAAAAAA", self.b.player_id):
            a.ws.say({"block": guess})
        self.assertEqual(len(a.hear(1.2).seen), 1)
        said = lambda: [f for f in a.frames if "block" in f]                 # noqa: E731
        self.assertEqual(said(), [{"block": "AAAAAAAA", "ok": 0}, {"block": self.b.player_id, "ok": 0}])      # (whoever that is, or nobody)
        code, = a.seen
        a.ws.say({"block": code})
        a.until(lambda p: not p.seen)
        b.until(lambda p: not p.seen)
        self.assertEqual(said()[2:], [{"block": code, "ok": 1}])
        self.assertEqual([f for f in b.frames if "block" in f], [])          # nobody is told that they were
        again = Player(self, self.b).at(100, 0).hear(1.4)        # another connection is the same person still
        self.assertEqual((again.seen, a.hear(0.2).seen), ({}, {}))
        a.ws.say({"unblock": True})
        a.until(lambda p: p.seen)
        again.until(lambda p: p.seen)

    def test_a_wave_ends_and_the_next_one_waits_whatever_they_say(self):
        self.start()
        with mock.patch.object(presence, "WAVE_SECONDS", 0.6), mock.patch.object(presence, "WAVE_EVERY", 2.0), mock.patch.object(presence, "STAY_SECONDS", 0.0):
            a, b = self.two()
            act = lambda p: next((one[5] for one in p.seen.values()), None)      # noqa: E731
            a.at(0, 0, act=presence.WAVES)
            b.until(lambda p: act(p) == presence.WAVES)
            began = time.monotonic()
            b.until(lambda p: act(p) == 0, 1.5)                  # they never said that it is over
            shown = 0
            while time.monotonic() < began + 1.5:                # again and again, and gone and there again in between
                a.ws.say(0)
                a.at(0, 0, act=presence.WAVES)
                b.hear(0.2)
                shown += act(b) == presence.WAVES
            self.assertEqual(shown, 0)
            time.sleep(0.6)
            a.at(5, 0, act=presence.WAVES)
            b.until(lambda p: act(p) == presence.WAVES, 1.5)

    def test_nobody_blinks_nor_goes_round_by_going_and_coming(self):
        self.start()
        a, b = self.two()
        began, came = time.monotonic(), []
        while time.monotonic() < began + 4:
            for x in (0, 3000):
                a.ws.say(0)
                a.at(x, 0)
                b.hear(0.15)
                came += [code for code in b.seen if code not in came]
        self.assertLessEqual(len(came), 3)

    def test_one_who_does_not_read_holds_up_nobody(self):
        self.start()
        a, b = self.two()
        deaf = self.person(2)
        ws = self.socket(deaf)
        ws.sock.setsockopt(socket.SOL_SOCKET, socket.SO_RCVBUF, 1024)
        ws.say({"scene": "quay7", "csrf": deaf.csrf, "view": deaf.view, "name": False})
        ws.say([0, 0, 100, 0, 0])
        self.assertEqual(ws.frame(5)[0], 1)
        hub, tick, done = self.app.play_routes.presence, None, threading.Event()
        tick = hub._tick

        def much(now):                                           # said by the hub's own thread, as everything it says
            if not done.is_set():
                line = next(x for x in hub.lines if x.pid == deaf.player_id)
                hub._send(line, b"\x8a\x00" * 4_000_000)
                for _ in range(200):                         # and again and again, until there is no room left
                    hub._send(line, b"\x8a\x00")
                done.set()
            tick(now)
        a.until(lambda p: len(p.seen) == 2)
        hub._tick = much
        self.assertTrue(done.wait(3))
        code, = [c for c, one in a.until(lambda p: len(p.seen) == 2).seen.items() if one[3] == 0]
        for n in range(6):
            b.at(200 + n * 10, 0, act=1)
            a.until(lambda p, x=200 + n * 10: p.seen[code][1] == x, 1.5)


class BlockedForGoodTests(PresenceCase):
    @property
    def file(self) -> Path:
        return self.base / "data" / "play" / "blocks.json"

    def kept(self) -> dict:
        return json.loads(self.file.read_text(encoding="utf-8"))["blocks"]

    def blocked(self):
        """The first has blocked the second, and it is on the disk."""
        self.start()
        a, b = self.two()
        self.assertFalse(self.file.exists())
        a.ws.say({"block": next(iter(a.seen))})
        b.until(lambda p: not p.seen)
        deadline = time.monotonic() + 5
        while not self.file.exists() and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})

    def test_it_outlives_the_server_the_switch_and_a_new_character_of_the_other(self):
        self.blocked()
        self.restart(presence=PlayPresence())                    # off, and on again
        self.restart()
        self.service.reset_character(self.b.player_id)
        self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})
        self.assertEqual(self.b.call("POST", "/play/v1/character", {"name": "另一個旅人"})[0], 201)
        for client in (self.a, self.b):
            client.view = client.call("GET", "/play/v1/session")[3]["session"]["view"]
        a, b = Player(self, self.a).at(0, 0), Player(self, self.b).at(100, 0)
        self.assertEqual((a.hear(1.5).seen, b.hear(0.2).seen), ({}, {}))
        self.assertEqual((a.frames[0], b.frames[0]), ({"tick": 200, "blocked": 1}, {"tick": 200}))      # who is blocked is not told
        a.ws.say({"unblock": True})
        a.until(lambda p: p.seen)
        b.until(lambda p: p.seen)
        self.stopper()
        self.assertEqual(self.kept(), {})

    def test_who_is_blocked_a_moment_before_the_stop_is_kept_too(self):
        with mock.patch.object(presence, "CHECK_SECONDS", 60.0):          # (nothing is written now and then)
            self.start()
            a, b = self.two()
            a.ws.say({"block": next(iter(a.seen))})
            b.until(lambda p: not p.seen)
            self.assertFalse(self.file.exists())
            self.stopper()
        self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})

    def test_a_reset_and_a_deletion_take_what_they_blocked_and_leave_who_blocked_them(self):
        for what in ("reset_character", "delete_actions"):
            with self.subTest(what):
                self.setUp()
                self.blocked()
                write = type(self.service.files).write

                def full(files, rel, value):
                    if rel == "blocks.json":                     # (that alone: every other file is written)
                        raise OSError(28, "full")
                    return write(files, rel, value)

                with mock.patch.object(type(self.service.files), "write", full), self.assertRaises(PlayError) as caught:
                    getattr(self.service, what)(self.a.player_id)
                self.assertIn("incomplete", caught.exception.code)              # never said to be done while it is there
                self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})
                getattr(self.service, what)(self.b.player_id)
                self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})
                getattr(self.service, what)(self.a.player_id)
                self.assertEqual(self.kept(), {})
                self.stopper()

    def test_what_a_server_of_before_this_record_erased_is_gone_when_it_is_read_again(self):
        """It says that a reset or a deletion is done, and knows of no blocks.json (tools: `old_and_new.py` with the real one)."""
        for what in ("reset_character", "delete_actions"):
            with self.subTest(what):
                self.setUp()
                self.blocked()
                self.restart(presence=PlayPresence())
                self.clock[0] += 60
                with mock.patch.object(type(self.service.blocks), "forget"):
                    getattr(self.service, what)(self.a.player_id)
                if what == "reset_character":
                    self.assertEqual(self.a.call("POST", "/play/v1/character", {"name": "又是新的旅人"})[0], 201)
                self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})
                self.restart()
                self.assertEqual(self.service.blocks.of(self.a.player_id), frozenset())
                deadline = time.monotonic() + 5
                while self.kept() and time.monotonic() < deadline:
                    time.sleep(0.05)
                self.assertEqual(self.kept(), {})
                self.clock[0] += 60
                self.service.blocks.add(self.a.player_id, self.b.player_id)          # what they block from now on stays
                self.restart()
                self.assertEqual(self.service.blocks.of(self.a.player_id), {self.b.player_id})
                self.stopper()

    def test_a_damaged_record_keeps_no_server_without_the_setting_from_starting_and_lets_no_deletion_pass(self):
        for what in ("delete_actions", "reset_character"):
            with self.subTest(what):
                self.setUp()
                self.blocked()
                good = self.file.read_bytes()
                self.stopper()
                self.file.write_bytes(b"{")
                self.start(presence=PlayPresence())
                with self.assertRaises(PlayError) as caught:
                    getattr(self.service, what)(self.a.player_id)
                self.assertIn("incomplete", caught.exception.code)
                self.assertEqual(self.file.read_bytes(), b"{")
                if what == "reset_character":                    # nothing of it was begun: they play on
                    self.assertFalse(self.service.world.players[self.a.player_id].removing)
                    self.assertEqual(self.a.call("GET", "/play/v1/me")[3]["me"]["character"]["name"], "旅人甲號")
                    self.play_turn(self.a, "我四處看看。")
                self.file.write_bytes(good)
                getattr(self.service, what)(self.a.player_id)
                self.assertEqual(self.kept(), {})
                self.stopper()

    def test_what_is_swept_away_is_never_a_record_being_written(self):
        self.start()
        left = self.file.parent / f"{TEMP_PREFIX}{'0' * 12}.tmp"
        left.write_bytes(b"half of it")
        with self.service.blocks.lock:                           # the hub is in the middle of its write
            self.service._sweep_temps()
            self.assertTrue(left.exists())
            done = threading.Event()
            threading.Thread(target=lambda: (self.service.lock.acquire(), self.service._sweep_temps_now(), self.service.lock.release(), done.set()), daemon=True).start()
            self.assertFalse(done.wait(0.4))
            self.assertTrue(left.exists())
            self.assertTrue(self.service.lock.acquire(timeout=1))         # and the players go on meanwhile
            self.service.lock.release()
        self.assertTrue(done.wait(3))
        self.assertFalse(left.exists())

    def test_the_stop_waits_for_a_record_that_a_slow_disk_is_writing(self):
        self.start()
        a, b = self.two()
        write, begun, go_on = type(self.service.files).write, threading.Event(), threading.Event()

        def slow(files, rel, value):
            if rel == "blocks.json" and not begun.is_set():
                begun.set()
                go_on.wait(10)
            return write(files, rel, value)

        with mock.patch.object(type(self.service.files), "write", slow), mock.patch.object(presence, "STOP_SECONDS", 0.2):
            a.ws.say({"block": next(iter(a.seen))})
            self.assertTrue(begun.wait(5))
            stop = threading.Thread(target=self.stopper)
            stop.start()
            stop.join(1.5)
            self.assertTrue(stop.is_alive())
            self.assertIsNotNone(self.service._server_lock)               # no other server may have the directory yet
            go_on.set()
            stop.join(10)
            self.assertFalse(stop.is_alive())
        self.assertEqual(self.kept(), {self.a.player_id: [self.b.player_id]})
        self.assertIn("the stop waits for the record of whom players blocked", self.log.getvalue())

    def test_one_who_went_a_moment_ago_can_be_blocked_still(self):
        self.start()
        a, b = self.two()
        code, = a.seen
        b.ws.say(0)
        a.until(lambda p: not p.seen)
        a.ws.say({"block": code})
        time.sleep(3)
        b.at(200, 0)
        self.assertEqual((a.hear(1.5).seen, b.hear(0.2).seen), ({}, {}))

    def test_a_list_has_an_end_is_written_once_a_second_and_a_disk_that_is_full_ends_nothing(self):
        self.start()
        a, b = self.two()
        mine, writes = self.service.blocks, []
        for n in range(1000):
            mine.add(self.a.player_id, f"p_{n:020x}")
        self.assertEqual(len(mine.of(self.a.player_id)), BLOCKS_KEPT)
        code, = a.seen                                           # one more is not taken, and they are told so
        a.ws.say({"block": code})
        a.until(lambda p: {"block": code, "ok": 0} in p.frames)
        self.assertIn(code, a.hear(0.6).seen)
        with mock.patch.object(mine, "_write", side_effect=lambda: writes.append(1) or (_ for _ in ()).throw(OSError(28, "full"))):
            for _ in range(20):
                a.ws.say({"unblock": True})
                a.ws.say({"block": next(iter(b.seen))})
                a.hear(0.1)
            b.at(210, 0)
            a.until(lambda p: p.seen and next(iter(p.seen.values()))[1] == 210)
        self.assertTrue(1 <= len(writes) <= 4, writes)
        self.assertEqual(self.log.getvalue().count("whom players blocked could not be written: OSError"), 1)

    def test_a_record_that_is_none_is_no_start(self):
        self.start()
        self.stopper()
        for bad in ('{"blocks": [], "at": 1}', '{"blocks": {"x": []}, "at": 1}', '{"blocks": {"p_%s": ["x"]}, "at": 1}' % ("0" * 20), '{"blocks": {}}',
                    '{"blocks": {}, "at": true}', json.dumps({"blocks": {}, "at": 10**400}), '{}{'):
            self.file.write_text(bad, encoding="utf-8")
            with self.subTest(bad), self.assertRaisesRegex(StoreError, "blocks.json"):
                self.start()


class Remembering(StoryModel):
    def __init__(self):
        super().__init__()
        self.told = []

    def chat_json(self, messages, schema, name, temperature=None):
        self.told.append(json.dumps([messages, schema, name], ensure_ascii=False, sort_keys=True))
        return super().chat_json(messages, schema, name, temperature)


class NothingOfItTests(PresenceCase):
    def test_a_turn_is_the_same_whoever_walks_around_and_nothing_is_written_down(self):
        told, ends = [], []
        for walk in (False, True):
            self.setUp()
            self.model = Remembering()
            self.start(presence=ON if walk else PlayPresence())
            clients = [self.person(0), self.person(1)]
            stop, far, codes = threading.Event(), threading.Event(), []
            if walk:
                people = [Player(self, c).at(0, 0) for c in clients]
                people[0].until(lambda p: p.seen)
                people[1].until(lambda p: p.seen)
                codes += [*people[0].seen, *people[1].seen]

                def go():
                    n = 0
                    while not stop.wait(0.1):
                        n += 1
                        for p in people:
                            p.at(7654 - n, 0, n % 256, 1)
                        if n > 8:
                            far.set()
                walking = threading.Thread(target=go)
                walking.start()
            out = [clients[n % 2].case.play_turn(clients[n % 2], tag) for n, tag in enumerate(("#look 看看四周", "#bell 敲鐘", "#lit 點燈"))]
            if walk:
                self.assertTrue(far.wait(10))
            stop.set()
            if walk:
                walking.join()
            told.append(self.model.told)
            ends.append([(t["status"], t["narration"], t["passages"], t["suggestions"]) for t in out])
            self.stopper()
            if walk:
                kept = b"".join(f.read_bytes() for f in (self.base / "data").rglob("*") if f.is_file()) + self.log.getvalue().encode()
                self.assertEqual(len(codes), 2)
                for trace in (*map(re.escape, codes), r"\b76[45]\d, ?0, ?0\b", r"\bquay7\b", r"presence stopped|\"presence"):
                    self.assertFalse(re.search(trace.encode(), kept), trace)      # (not what was found: it is a whole save)
        self.assertTrue(told[0])
        self.assertEqual(told[0], told[1])
        self.assertEqual(ends[0], ends[1])

    def test_no_engine_and_no_turn_knows_of_it(self):
        sources = [*(REPO / "sdk" / "python").glob("*/src/**/*.py"), *(REPO / "server" / "seed-server" / "src").glob("**/*.py")]
        self.assertGreater(len(sources), 50)
        knows = {p.name for p in sources if re.search(r"^\s*(?:from|import)\b.*\bplay_presence\b", p.read_text(encoding="utf-8"), re.M)}
        self.assertEqual(knows, {"play_http.py"})
        hub = (REPO / "server" / "seed-server" / "src" / "theseed_server" / "play_presence.py").read_text(encoding="utf-8")
        self.assertEqual(re.findall(r"^from (\S+) import", hub, re.M), ["__future__", ".play_store"])

    def test_the_access_log_has_one_line_for_a_connection_and_none_for_what_is_said(self):
        self.start()
        a, _ = self.two()
        for n in range(8):
            a.at(n, 0)
        a.hear(0.5)
        lines = [line for line in self.log.getvalue().splitlines() if " 101 " in f"{line} "]
        self.assertEqual(len(lines), 2)
        self.assertTrue(all(re.search(r"127\.0\.0\.1 GET /play 101 r_[0-9a-f]{16}$", line) for line in lines), lines)


if __name__ == "__main__":
    unittest.main(verbosity=1)
