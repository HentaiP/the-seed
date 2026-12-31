#!/usr/bin/env python3
"""The play API (RFC-0004), in this process on 127.0.0.1 (offline): sign-in through a fake Discord, sessions,
characters, turns queued per zone and streamed once validated, the world summary, announcements, support, the optional
rate limits, retention, and what the API never says. Two players, two zones (the shared-world example pack of the
SDK's tests), and a fake model whose answers and timing each test controls.

    python server/seed-server/tests/test_play.py
"""

from __future__ import annotations

import base64
import hashlib
import http.client
import io
import json
import os
import secrets
import shutil
import socket
import sys
import tempfile
import threading
import time
import unittest
import unittest.mock
import urllib.parse
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted((REPO / "sdk" / "python").glob("*/src"))] + [str(HERE.parent / "src")]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.core.text import fold_name  # noqa: E402
from theseed.llm import parse_model_json  # noqa: E402
from theseed.llm.contracts import Capability  # noqa: E402
from theseed_server.app import start  # noqa: E402
from theseed_server.play import Support, SupportUnavailable, segments  # noqa: E402
from theseed_server.play_discord import (Discord, DiscordRefused, DiscordUnavailable, HttpDiscord, Member,  # noqa: E402
                                         SecretsMissing, load_secrets)
from theseed_server.play_http import client_address  # noqa: E402
from theseed_server.play_names import name_problem, normal_name  # noqa: E402
from theseed_server.settings import PlayAuth, PlaySettings, PlaySupport, RateLimits, Settings, read_config  # noqa: E402

PACK = REPO / "sdk" / "python" / "tests" / "fixtures" / "shared_world"
ORIGIN = "https://play.test"
REDIRECT = "https://play.test/play/v1/auth/callback"
T0 = 1_800_000_000.0            # 2027-01-15T08:00:00Z: the fake wall clock's start
DAY = 86400
#: the waits on a turn or a message (`read_until`): the first pause between reads and the longest it grows to. A slow
#: disk (Windows takes many times 30 ms over a turn) polls many times a turn: the pause doubles, so the minute's reads
#: are not used up (429 rate_limited, RFC-0004 §2.8).
WAIT_FIRST, WAIT_LONGEST = 0.03, 0.5


def plan(beat, on_stage=(), flags=()):
    return {"player_intent": beat, "beat": beat, "progress": "推進劇情", "on_stage": list(on_stage),
            "set_flags": list(flags)}


def scene(narration, present=(), lines=()):
    return {"narration": narration, "present": list(present),
            "dialogue": [{"speaker": w, "line": t} for w, t in lines], "choices": ["往前走", "回頭"]}


SCRIPTS = {
    "#bell": (plan("敲響港邊那座久沒響過的銅鐘", [], ["harbor_bell_rung"]),
              scene("你用力拉動鐘繩，銅鐘低低地響了，聲音越過堤面散開。")),
    "#lit": (plan("點亮帶來的燈籠", [], ["lantern_lit"]), scene("燈籠亮起，暖光落在石階上。")),
    "#look": (plan("四處看看", [], []), scene("海風吹過堤面，遠處傳來水聲。")),
    "#relic": (plan("在舊燈塔工具間找到銅盤", [], ["relic_found"]),
               scene("落灰的木箱裡躺著一只銅盤，邊緣刻著潮時的記號。")),
    "#deliver": (plan("把銅盤對上潮時石", [], ["tide_message_delivered"]),
                 scene("銅盤上的刻痕和石上的記號一條一條對上了。")),
    "#secret": (plan("壓低聲音向船家透露藏東西的地方", ["老船家"], []),
                scene("你壓低聲音說：鑰匙藏在第三塊鬆動的石板下。船家點點頭，沒有多說。", ["老船家"],
                      [("老船家", "潮水會記得，人不會。")])),
    "#bad": (plan("讓不在這裡的人敲響潮鐘", ["潮鐘守"], []), scene("什麼也沒有發生。")),       # nobody of that name: void
    "#long": (plan("沿著堤岸慢慢走一圈", [], []),
              scene("\n".join(f"第{i}段：堤岸的石頭一塊接一塊，海浪拍在上面，碎成白沫，又退回去。" * 2
                              for i in range(1, 7)))),
}


#: an opening sentence per scene, in turn: two scenes in a row are never alike (the engine refuses a repeat)
OPENINGS = ["清晨的霧還沒散，碼頭邊的繩索結著一層細鹽，踩上去有點滑。", "午後的日頭曬得石板發燙，幾隻海鷗停在桅杆上不肯飛走。",
            "傍晚的風從北邊吹來，帶著魚市收攤後的腥味和柴煙。", "夜裡的潮聲比白天沉，遠處燈塔的光一圈一圈掃過水面。",
            "雨點打在帆布上噼啪作響，屋簷下站著兩個賣貝殼的孩子。", "退潮後的灘地露出一片黑石，螃蟹在石縫間橫著走。",
            "市集的鼓聲隔著兩條街傳來，有人在吆喝今天的漁獲。", "一艘補過三次的舊船靠了岸，船頭的漆已經剝落大半。"]


class StoryModel:
    """A text model that answers each turn by the tag in the player's action (`#bell`, `#look`, ...): the plan to the
    planner, the scene to the writer. `hold(tag)` makes the first call of that tag wait until released; `scripts`
    may be changed by a test."""

    def __init__(self):
        self.scripts = dict(SCRIPTS)
        self.holds: dict[str, tuple[threading.Event, threading.Event]] = {}
        self.calls: list[tuple[str, str]] = []
        self.written = 0
        self.lock = threading.Lock()

    def capabilities(self):
        return Capability(configured=True)

    def hold(self, tag: str) -> tuple[threading.Event, threading.Event]:
        gate = (threading.Event(), threading.Event())
        self.holds[tag] = gate
        return gate

    def chat_json(self, messages, schema, name, temperature=None):
        tag = None
        for message in reversed(messages):           # a retry's note comes last: the turn's own message before it
            if message["role"] == "user":
                tag = next((t for t in sorted(self.scripts, key=len, reverse=True) if t in message["content"]), None)
                if tag is not None:
                    break
        with self.lock:
            self.calls.append((tag, name))
            self.written += name != "turn_plan"
            written = self.written
        if tag is None:
            raise TimeoutError("no script for this action")
        gate = self.holds.pop(tag, None)
        if gate is not None:
            gate[0].set()
            if not gate[1].wait(20):
                raise TimeoutError("never released")
        reply = self.scripts[tag][0 if name == "turn_plan" else 1]
        if name != "turn_plan":                       # never the same scene twice: the engine refuses a repeat
            reply = dict(reply, narration=OPENINGS[written % len(OPENINGS)] + reply["narration"])
        return parse_model_json(json.dumps(reply, ensure_ascii=False))

    def count(self, tag: str) -> int:
        with self.lock:
            return sum(1 for t, _ in self.calls if t == tag)


def b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).rstrip(b"=").decode("ascii")


class FakeDiscord(Discord):
    """Discord as the tests want it: who is a member, which code is whose, and whether it answers at all. It checks
    PKCE as Discord does (the verifier must hash to the challenge of the flow)."""

    def __init__(self):
        self.members: dict[str, str | None] = {}
        self.codes: dict[str, str] = {}
        self.challenges: set[str] = set()
        self.tokens: dict[str, str] = {}
        self.unavailable = False
        self.member_checks = 0

    def authorize_url(self, *, state, code_challenge, redirect_uri):
        self.challenges.add(code_challenge)
        query = urllib.parse.urlencode({"response_type": "code", "client_id": "123", "scope": "identify",
                                        "state": state, "redirect_uri": redirect_uri,
                                        "code_challenge": code_challenge, "code_challenge_method": "S256"})
        return f"https://discord.test/oauth2/authorize?{query}"

    def exchange_code(self, code, code_verifier, redirect_uri):
        if self.unavailable:
            raise DiscordUnavailable("down")
        user = self.codes.pop(code, None)
        if user is None or b64(hashlib.sha256(code_verifier.encode()).digest()) not in self.challenges \
                or redirect_uri != REDIRECT:
            raise DiscordRefused("no")
        token = "oauth-" + secrets.token_hex(16)
        self.tokens[token] = user
        return token

    def current_user(self, access_token):
        return self.tokens[access_token]

    def guild_member(self, user_id):
        self.member_checks += 1
        if self.unavailable:
            raise DiscordUnavailable("down")
        name = self.members.get(user_id)
        return None if name is None else Member(name)


class EchoSupport(Support):
    """Support that answers in two segments and records what it was given."""

    def __init__(self):
        self.seen: list[tuple[dict, str, object]] = []
        self.hold: tuple[threading.Event, threading.Event] | None = None
        self.fail = False

    def answer(self, identity, text, context):
        self.seen.append((identity, text, context))
        if self.hold is not None:
            self.hold[0].set()
            self.hold[1].wait(10)
        if self.fail:
            raise SupportUnavailable("down")
        return ["收到：", text[:20]]


def headers_of(response) -> list[tuple[str, str]]:
    return [(k.lower(), v) for k, v in response.getheaders()]


def header(headers, name: str) -> str | None:
    return next((v for k, v in headers if k == name.lower()), None)


def all_headers(headers, name: str) -> list[str]:
    return [v for k, v in headers if k == name.lower()]


class Client:
    """One browser: its session cookie and CSRF token."""

    def __init__(self, case: "PlayCase", user: str, cookie: str, csrf: str):
        self.case, self.user, self.cookie, self.csrf = case, user, cookie, csrf
        self.player_id = None

    def call(self, method, path, body=None, **kw):
        return self.case.call(method, path, body, client=self, **kw)


class PlayCase(unittest.TestCase):
    """A server with the play API enabled, a fake Discord, a fake model, a fake wall clock."""

    play_overrides: dict = {}

    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-play-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.discord = FakeDiscord()
        self.model = StoryModel()
        self.support = None
        self.clock = [T0]
        self.stopper = None

    def now(self) -> float:
        return self.clock[0]

    def settings(self, **play) -> Settings:
        values = {"enabled": True, "turn_timeout_seconds": 20, "queue_timeout_seconds": 20,
                  "auth": PlayAuth("123", "456", REDIRECT, "/"), "trusted_proxies": ("127.0.0.1",)}
        values.update(self.play_overrides)
        values.update(play)
        return Settings(root=PACK, data=self.base / "data", checkout=REPO, port=0, allowed_origins=(ORIGIN,),
                        play=PlaySettings(**values)).check()

    def start(self, **play):
        self.log = io.StringIO()
        settings = self.settings(**play)
        server, app, _ = start(settings, log=self.log,
                               play={"discord": self.discord, "models": self.model, "support": self.support,
                                     "now": self.now, "background": False})
        thread = threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True)
        thread.start()
        stopped = []

        def stop():
            if not stopped:
                stopped.append(1)
                server.shutdown()
                server.server_close()
                app.close()
        self.addCleanup(stop)
        self.stopper = stop
        self.server, self.app, self.service = server, app, app.play
        self.port = server.server_address[1]
        return self.service

    def restart(self, **play):
        self.stopper()
        return self.start(**play)

    # ------------------------------------------------------------------ requests

    def call(self, method, path, body=None, *, client: Client | None = None, headers=None, origin=True, csrf=True,
             raw: bytes | None = None, cookie: str | None = None, timeout=30):
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            sent = {}
            if client is not None:
                sent["Cookie"] = f"__Host-seed_play={client.cookie}"
                if method in ("POST", "DELETE"):
                    if origin:
                        sent["Origin"] = ORIGIN
                    if csrf:
                        sent["X-Seed-CSRF"] = client.csrf
            if cookie is not None:
                sent["Cookie"] = cookie
            data = raw
            if body is not None:
                data = json.dumps(body, ensure_ascii=False).encode("utf-8")
                sent["Content-Type"] = "application/json"
            sent.update(headers or {})
            connection.request(method, path, body=data, headers=sent)
            answer = connection.getresponse()
            got = headers_of(answer)
            payload = answer.read()
            parsed = None
            if (header(got, "content-type") or "").startswith("application/json") and payload:
                parsed = json.loads(payload)
            return answer.status, got, payload, parsed
        finally:
            connection.close()

    def login(self, user: str, nick: str = "旅人") -> Client:
        self.discord.members[user] = nick
        status, got, _, _ = self.call("GET", "/play/v1/auth/login")
        self.assertEqual(status, 302)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(header(got, "location")).query)["state"][0]
        binding = all_headers(got, "set-cookie")[0].split(";", 1)[0].split("=", 1)[1]
        code = "code-" + secrets.token_hex(4)
        self.discord.codes[code] = user
        status, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code={code}&state={state}",
                                      cookie=f"__Host-seed_play_oauth={binding}")
        self.assertEqual((status, header(got, "location")), (302, "/"))
        session = [c for c in all_headers(got, "set-cookie") if c.startswith("__Host-seed_play=")]
        value = session[0].split(";", 1)[0].split("=", 1)[1]
        client = Client(self, user, value, "")
        status, _, _, body = client.call("GET", "/play/v1/session")
        self.assertEqual(status, 200, body)
        client.csrf = body["session"]["csrf"]
        client.player_id = body["session"]["player_id"]
        return client

    def player(self, user: str, name: str, zone: str | None = None) -> Client:
        client = self.login(user)
        status, _, _, body = client.call("POST", "/play/v1/character", {"name": name})
        self.assertEqual(status, 201, body)
        if zone is not None:
            self.service.move_player(client.player_id, zone)
        return client

    def act(self, client: Client, action: str, cid: str | None = None):
        return client.call("POST", "/play/v1/turns", {"client_turn_id": cid or str(uuid.uuid4()), "action": action})

    def read_until(self, client: Client, path: str, done, what: str, timeout: float = 15):
        """(the body of the 200 answer `done` accepted) of a GET `path` read until the turn or message `what` names has
        ended. The pause between reads starts at WAIT_FIRST and doubles up to WAIT_LONGEST; a 429 `rate_limited`
        waits out its Retry-After and is read again no earlier (one whose wait would pass the deadline fails saying
        so)."""
        deadline = time.monotonic() + timeout
        pause = WAIT_FIRST
        while True:
            status, got, _, body = client.call("GET", path)
            if status == 429:
                wait = int(header(got, "retry-after") or (body.get("error") or {}).get("retry_after") or 1)
                if time.monotonic() + wait >= deadline:
                    self.fail(f"{what} never ended: the reads of the minute are used up (429 rate_limited, "
                              f"Retry-After {wait}s)")
                pause = max(pause, wait)
            elif status != 200:
                self.assertEqual(status, 200, body)
            elif done(body):
                return body
            left = deadline - time.monotonic()
            if left <= 0:
                self.fail(f"{what} never ended")
            time.sleep(min(pause, left))
            pause = min(pause * 2, WAIT_LONGEST)

    def wait_turn(self, client: Client, turn_id: str, statuses=("committed", "voided"), timeout=15) -> dict:
        body = self.read_until(client, f"/play/v1/turns/{turn_id}",
                               lambda body: body["turn"]["status"] in statuses, f"turn {turn_id} ({statuses})", timeout)
        return body["turn"]

    def play_turn(self, client: Client, action: str) -> dict:
        status, _, _, body = self.act(client, action)
        self.assertEqual(status, 202, body)
        return self.wait_turn(client, body["turn"]["id"])

    def events(self, client: Client, path: str, *, last: int | None = None, stop_after: int | None = None,
               on_event=None, timeout=20, accept="text/event-stream"):
        """(status, headers, events) of a stream: every event until the server closes it (or `stop_after` events)."""
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=timeout)
        try:
            sent = {"Cookie": f"__Host-seed_play={client.cookie}", "Accept": accept}
            if last is not None:
                sent["Last-Event-ID"] = str(last)
            connection.request("GET", path, headers=sent)
            answer = connection.getresponse()
            got = headers_of(answer)
            if answer.status != 200:
                return answer.status, got, json.loads(answer.read() or b"null")
            out, current = [], {}
            while True:
                line = answer.fp.readline()
                if not line:
                    break
                line = line.decode("utf-8").rstrip("\n")
                if line.startswith(":"):
                    continue
                if line == "":
                    if current:
                        event = {"id": int(current["id"]) if "id" in current else None, "event": current["event"],
                                 "data": json.loads(current["data"])}
                        out.append(event)
                        if on_event is not None:
                            on_event(event)
                        current = {}
                        if stop_after is not None and len(out) >= stop_after:
                            break
                    continue
                key, _, value = line.partition(": ")
                current[key] = value
            return 200, got, out
        finally:
            connection.close()

    def stream_in_background(self, client: Client, path: str, **kw):
        box: dict = {}
        thread = threading.Thread(target=lambda: box.setdefault("result", self.events(client, path, **kw)),
                                  daemon=True)
        thread.start()
        return thread, box

    def wait_message(self, client: Client, message_id: str, timeout=15) -> dict:
        """The message once it is answered or failed (only one message of a player waits for a reply at a time)."""
        body = self.read_until(client, "/play/v1/support/messages?limit=50",
                               lambda body: any(m["id"] == message_id and m["status"] != "pending"
                                                for m in body["items"]),
                               f"message {message_id}", timeout)
        return next(m for m in body["items"] if m["id"] == message_id)

    def assert_error(self, answer, status: int, code: str):
        got_status, got, payload, body = answer
        self.assertEqual(got_status, status, payload)
        self.assertEqual(header(got, "content-type"), "application/json; charset=utf-8")
        self.assertEqual(body["error"]["code"], code, body)
        self.assertEqual(body["error"]["request_id"], header(got, "x-request-id"))
        return body["error"]


# --------------------------------------------------------------------------- sign-in, sessions, credentials


class SignInTests(PlayCase):
    def test_login_redirects_to_discord_with_state_and_pkce_and_a_short_lived_oauth_cookie(self):
        self.start()
        status, got, _, _ = self.call("GET", "/play/v1/auth/login")
        self.assertEqual(status, 302)
        url = urllib.parse.urlsplit(header(got, "location"))
        query = urllib.parse.parse_qs(url.query)
        self.assertEqual(url.netloc, "discord.test")
        self.assertEqual((query["scope"], query["code_challenge_method"], query["redirect_uri"]),
                         (["identify"], ["S256"], [REDIRECT]))
        self.assertGreaterEqual(len(query["state"][0]), 32)
        self.assertEqual(len(query["code_challenge"][0]), 43)
        oauth = all_headers(got, "set-cookie")
        self.assertEqual(len(oauth), 1)
        parts = [p.strip() for p in oauth[0].split(";")]
        self.assertTrue(parts[0].startswith("__Host-seed_play_oauth="))
        self.assertEqual(set(parts[1:]), {"Max-Age=300", "Path=/", "Secure", "HttpOnly", "SameSite=Lax"})
        self.assertNotIn("Domain", oauth[0])

    def test_a_short_session_does_not_clear_its_own_cookie(self):
        from theseed_server import play_http
        self.start(session_idle_seconds=0.5, session_max_seconds=0.9)
        with unittest.mock.patch.object(play_http, "cookie", wraps=play_http.cookie) as cookie:
            client = self.login("1001")
        self.assertEqual(cookie.call_args.args[2], 1)
        self.clock[0] += 1
        self.assertEqual(client.call("GET", "/play/v1/session")[0], 401)

    def test_a_signed_in_player_gets_a_strict_host_cookie_and_only_its_hash_is_kept(self):
        """RFC §5: after the Discord sign-in, GET /session is 200 with a csrf; the cookie is HttpOnly, Secure,
        SameSite=Strict and __Host-; the store holds the session's hash alone; the OAuth token is never kept."""
        self.start()
        self.discord.members["1001"] = "阿石"
        status, got, _, _ = self.call("GET", "/play/v1/auth/login")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(header(got, "location")).query)["state"][0]
        binding = all_headers(got, "set-cookie")[0].split(";", 1)[0].split("=", 1)[1]
        self.discord.codes["c1"] = "1001"
        status, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code=c1&state={state}",
                                      cookie=f"__Host-seed_play_oauth={binding}")
        self.assertEqual((status, header(got, "location"), header(got, "referrer-policy")), (302, "/", "no-referrer"))
        cookies = all_headers(got, "set-cookie")
        session = next(c for c in cookies if c.startswith("__Host-seed_play="))
        # the binding cookie is left to run out (it may already be a later sign-in's: RFC-0004 §2.3)
        self.assertEqual([c for c in cookies if c.startswith("__Host-seed_play_oauth=")], [])
        parts = [p.strip() for p in session.split(";")]
        self.assertEqual(set(parts[1:]), {"Max-Age=604800", "Path=/", "Secure", "HttpOnly", "SameSite=Strict"})
        value = parts[0].split("=", 1)[1]
        self.assertGreaterEqual(len(value), 43)
        client = Client(self, "1001", value, "")
        status, _, _, body = client.call("GET", "/play/v1/session")
        self.assertEqual(status, 200)
        self.assertTrue(body["session"]["csrf"])
        self.assertEqual(set(body["session"]), {"player_id", "display_name", "csrf", "view", "character_generation", "has_character", "limits",
                                                 "support", "accepts"})
        self.assertEqual(body["session"]["accepts"], ["turn_zone", "consent_version", "travel_from"])
        self.assertEqual((body["session"]["display_name"], body["session"]["has_character"],
                          body["session"]["limits"]), ("阿石", False, None))
        self.assertEqual(body["session"]["support"], {"available": False, "display_name": "客服"})
        self.assertTrue(body["session"]["player_id"].startswith("p_"))
        stored = json.loads((self.base / "data" / "play" / "sessions.json").read_text(encoding="utf-8"))
        self.assertEqual(list(stored["sessions"]), [hashlib.sha256(value.encode()).hexdigest()])
        everything = b"".join(p.read_bytes() for p in (self.base / "data").rglob("*") if p.is_file()
                              and not p.name.endswith(".lock"))       # (empty; on Windows nobody else reads one that is held)
        self.assertNotIn(value.encode(), everything)
        for token in self.discord.tokens:
            self.assertNotIn(token.encode(), everything)
        players = json.loads((self.base / "data" / "play" / "players.json").read_text(encoding="utf-8"))["players"]
        self.assertEqual(set(next(iter(players.values()))),
                         {"discord_id", "display_name", "member", "membership", "next_check", "character", "actions_deleted_at",
                          "created_at", "recheck_failures", "member_seen", "member_due"})

    def callback(self, query: str, cookie: str | None):
        return self.call("GET", f"/play/v1/auth/callback?{query}", cookie=cookie)

    def begin(self):
        status, got, _, _ = self.call("GET", "/play/v1/auth/login")
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(header(got, "location")).query)["state"][0]
        binding = all_headers(got, "set-cookie")[0].split(";", 1)[0].split("=", 1)[1]
        return state, f"__Host-seed_play_oauth={binding}"

    def assert_login_error(self, answer, code: str):
        status, got, _, _ = answer
        self.assertEqual((status, header(got, "location")), (302, f"/?login_error={code}"))
        self.assertFalse([c for c in all_headers(got, "set-cookie") if c.startswith("__Host-seed_play=")])

    def test_a_wrong_expired_reused_or_unbound_state_is_state_invalid_and_no_session(self):
        self.start()
        self.discord.members["1001"] = "阿石"
        for label in ("wrong state", "no oauth cookie", "another browser's cookie", "expired", "reused"):
            with self.subTest(label):
                state, cookie = self.begin()
                self.discord.codes["c"] = "1001"
                if label == "wrong state":
                    answer = self.callback(f"code=c&state={state}x", cookie)
                elif label == "no oauth cookie":
                    answer = self.callback(f"code=c&state={state}", None)
                elif label == "another browser's cookie":
                    answer = self.callback(f"code=c&state={state}", "__Host-seed_play_oauth=someone-else")
                elif label == "expired":
                    self.clock[0] += 301
                    answer = self.callback(f"code=c&state={state}", cookie)
                else:
                    self.discord.codes["c0"] = "1001"
                    self.assertEqual(self.callback(f"code=c0&state={state}", cookie)[0], 302)
                    answer = self.callback(f"code=c&state={state}", cookie)
                self.assert_login_error(answer, "state_invalid")
        self.assertEqual(len(self.service.sessions), 1)          # the one good sign-in of "reused"

    def test_a_denial_at_discord_is_denied_and_no_session(self):
        self.start()
        state, cookie = self.begin()
        self.assert_login_error(self.callback(f"error=access_denied&state={state}", cookie), "denied")
        self.assertEqual(self.service.sessions, {})

    def test_an_account_that_is_no_member_is_not_member_and_no_session(self):
        self.start()
        self.discord.members["2002"] = None
        state, cookie = self.begin()
        self.discord.codes["c"] = "2002"
        self.assert_login_error(self.callback(f"code=c&state={state}", cookie), "not_member")
        self.assertEqual(self.service.sessions, {})

    def test_discord_that_does_not_answer_is_unavailable(self):
        self.start()
        self.discord.members["1001"] = "阿石"
        state, cookie = self.begin()
        self.discord.codes["c"] = "1001"
        self.discord.unavailable = True
        self.assert_login_error(self.callback(f"code=c&state={state}", cookie), "unavailable")

    def test_every_player_route_needs_a_session(self):
        """RFC §5: without credentials every player endpoint is 401 unauthenticated, details.login the sign-in."""
        self.start()
        for method, path in (("GET", "/play/v1/session"), ("POST", "/play/v1/auth/logout"),
                             ("GET", "/play/v1/character"), ("POST", "/play/v1/character"), ("GET", "/play/v1/me"),
                             ("GET", "/play/v1/turns"), ("POST", "/play/v1/turns"), ("GET", "/play/v1/turns/t_1"),
                             ("GET", "/play/v1/turns/t_1/events"), ("DELETE", "/play/v1/turns/t_1"),
                             ("GET", "/play/v1/world"), ("GET", "/play/v1/announcements"),
                             ("POST", "/play/v1/support/messages"), ("GET", "/play/v1/support/messages"),
                             ("GET", "/play/v1/support/messages/m_1/events"), ("GET", "/play/v1/nearby"),
                             ("GET", "/play"), ("GET", "/play/v2/me")):
            with self.subTest(f"{method} {path}"):
                error = self.assert_error(self.call(method, path, headers={"Origin": ORIGIN}), 401, "unauthenticated")
                self.assertEqual(error["details"], {"login": "/play/v1/auth/login"})

    def test_the_server_token_is_no_credential_for_play_and_a_session_none_for_mcp(self):
        self.start()
        client = self.player("1001", "阿石")
        self.assert_error(self.call("GET", "/play/v1/me", headers={"Authorization": f"Bearer {self.app.token}"}),
                          401, "unauthenticated")
        status, _, payload, _ = self.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "ping"},
                                          cookie=f"__Host-seed_play={client.cookie}",
                                          headers={"Accept": "application/json"})
        self.assertEqual((status, payload), (401, b"401 a bearer token is required\n"))

    def test_logout_ends_the_session_and_its_csrf(self):
        self.start()
        client = self.login("1001")
        status, got, payload, _ = client.call("POST", "/play/v1/auth/logout")
        self.assertEqual((status, payload), (204, b""))
        self.assertIsNone(header(got, "content-length"))
        self.assertIn("Max-Age=0", header(got, "set-cookie"))
        self.assertTrue(header(got, "set-cookie").startswith("__Host-seed_play=;"))
        self.assert_error(client.call("GET", "/play/v1/session"), 401, "unauthenticated")
        self.assert_error(client.call("POST", "/play/v1/character", {"name": "阿石"}), 401, "unauthenticated")

    def test_a_session_ends_when_idle_for_a_day_or_seven_days_after_it_began(self):
        self.start()
        client = self.login("1001")
        self.clock[0] += DAY - 10
        self.assertEqual(client.call("GET", "/play/v1/session")[0], 200)      # used: the idle time starts again
        self.clock[0] += DAY - 10
        self.assertEqual(client.call("GET", "/play/v1/session")[0], 200)
        self.clock[0] += DAY + 1
        self.assert_error(client.call("GET", "/play/v1/session"), 401, "unauthenticated")
        other = self.login("1002")
        for _ in range(7):                                     # used every day, yet seven days is the most
            self.clock[0] += DAY - 1
            self.assertEqual(other.call("GET", "/play/v1/session")[0], 200)
        self.clock[0] += 7                                     # exactly seven days after the second login
        self.assert_error(other.call("GET", "/play/v1/session"), 401, "unauthenticated")

    def test_a_player_removed_from_the_guild_finishes_the_turn_in_progress_and_is_refused_afterwards(self):
        """RFC §5: removed from the Discord guild, then rechecked: the turn in progress completes and commits, its
        open stream is sent whole; afterwards every request is 403 not_member and every session is gone."""
        self.start()
        a = self.player("1001", "阿石")
        second = self.login("1001")
        started, release = self.model.hold("#bell")
        status, _, _, body = self.act(a, "#bell 我敲響銅鐘。")
        turn_id = body["turn"]["id"]
        self.assertTrue(started.wait(60))
        thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn_id}/events")
        time.sleep(0.2)
        self.discord.members["1001"] = None
        self.clock[0] += 21600
        self.service.recheck_members()
        release.set()
        thread.join(20)
        status, _, events = box["result"]
        self.assertEqual(events[-1]["event"], "committed")
        self.assertEqual(self.service.turn_index[turn_id].status, "committed")
        self.assertEqual(self.service.world.layer.world_flags["zone-a"], {"harbor_bell_rung"})
        for client in (a, second):
            for method, path in (("GET", "/play/v1/me"), ("GET", f"/play/v1/turns/{turn_id}"),
                                 ("GET", "/play/v1/auth/logout"), ("DELETE", f"/play/v1/turns/{turn_id}")):
                self.assert_error(client.call(method, path), 403, "not_member")
        mine = [s for s in self.service.sessions.values() if s["player_id"] == a.player_id]
        self.assertEqual([s.get("revoked") for s in mine], ["not_member", "not_member"])     # good for nothing else
        self.assertFalse(self.service.players[a.player_id]["member"])
        checks = self.discord.member_checks
        self.clock[0] += 21600
        self.service.recheck_members()                  # a revoked session is no reason to ask Discord again
        self.assertEqual(self.discord.member_checks, checks)
        # signing in again is refused while not a member
        state, cookie = SignInTests.begin(self)
        self.discord.codes["again"] = "1001"
        status, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code=again&state={state}", cookie=cookie)
        self.assertEqual(header(got, "location"), "/?login_error=not_member")
        # taken back into the guild: a new sign-in works, and the old sessions say what they said, until they would have run
        # out or are signed out (RFC-0004 §2.3: a request with one is always 403 not_member)
        again = self.login("1001")
        self.assertEqual(again.call("GET", "/play/v1/me")[0], 200)
        self.assert_error(a.call("GET", "/play/v1/me"), 403, "not_member")

    def test_a_player_marked_no_member_is_refused_with_not_member(self):
        self.start()
        a = self.login("1001")
        self.service.players[a.player_id]["member"] = False         # e.g. a recheck that raced a request
        self.assert_error(a.call("GET", "/play/v1/me"), 403, "not_member")

    def test_a_recheck_discord_cannot_answer_keeps_the_last_answer(self):
        self.start()
        a = self.login("1001")
        self.discord.unavailable = True
        self.clock[0] += 21600
        self.service.recheck_members()
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        checks = self.discord.member_checks
        self.service.recheck_members()                         # tried again only at the next interval
        self.assertEqual(self.discord.member_checks, checks)
        self.discord.unavailable = False
        self.clock[0] += 21600
        self.service.recheck_members()
        self.assertEqual(self.discord.member_checks, checks + 1)

    def test_the_operator_may_revoke_every_session_of_a_player(self):
        self.start()
        a = self.login("1001")
        self.assertEqual(self.service.revoke_sessions(a.player_id), 1)
        self.assert_error(a.call("GET", "/play/v1/session"), 401, "unauthenticated")


class OriginAndCsrfTests(PlayCase):
    def test_a_cookie_post_without_origin_or_csrf_is_refused_and_nothing_is_queued(self):
        """RFC §5: a cookie POST without Origin or without X-Seed-CSRF is 403 csrf_failed (JSON); an Origin not in
        the list is the existing one-line 403, before the credentials; none of them queues a turn."""
        self.start()
        a = self.player("1001", "阿石")
        body = {"client_turn_id": str(uuid.uuid4()), "action": "#look 看看"}
        self.assert_error(a.call("POST", "/play/v1/turns", body, origin=False), 403, "csrf_failed")
        self.assert_error(a.call("POST", "/play/v1/turns", body, csrf=False), 403, "csrf_failed")
        self.assert_error(a.call("POST", "/play/v1/turns", body, headers={"X-Seed-CSRF": "wrong"}), 403,
                          "csrf_failed")
        self.assert_error(a.call("DELETE", "/play/v1/turns/t_x", csrf=False), 403, "csrf_failed")
        status, got, payload, _ = a.call("POST", "/play/v1/turns", body, headers={"Origin": "https://evil.test"})
        self.assertEqual((status, payload), (403, b"403 requests from this origin are not allowed\n"))
        self.assertTrue(header(got, "content-type").startswith("text/plain"))
        self.assertEqual(self.service.turns.get(a.player_id, []), [])
        # a CSRF token is bound to its session
        other = self.login("1002")
        self.assert_error(a.call("POST", "/play/v1/turns", body, headers={"X-Seed-CSRF": other.csrf}), 403,
                          "csrf_failed")

    def test_an_origin_not_allowed_is_refused_on_every_route_before_the_credentials(self):
        self.start()
        for method, path in (("GET", "/play/v1/auth/login"), ("GET", "/play/v1/auth/callback?code=x&state=y"),
                             ("GET", "/play/v1/me"), ("POST", "/play/v1/turns"), ("GET", "/play/v1/nope"),
                             ("GET", "/health"), ("POST", "/mcp")):
            with self.subTest(f"{method} {path}"):
                status, _, payload, _ = self.call(method, path, headers={"Origin": "https://evil.test"})
                self.assertEqual((status, payload), (403, b"403 requests from this origin are not allowed\n"))

    def test_origin_null_is_no_origin_on_the_two_sign_in_gets_alone(self):
        """RFC-0004 §2.3, §5: a cross-site redirect may make a browser send `Origin: null`: GET /play/v1/auth/login and
        GET /play/v1/auth/callback take a single `Origin: null` as no Origin (the sign-in rests on state, its cookie
        binding and PKCE); any other route, method, value, or two Origin headers, is the 403 as before."""
        self.start()
        self.discord.members["1001"] = "旅人"
        null = {"Origin": "null"}
        status, got, _, _ = self.call("GET", "/play/v1/auth/login", headers=null)
        self.assertEqual(status, 302)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(header(got, "location")).query)["state"][0]
        binding = all_headers(got, "set-cookie")[0].split(";", 1)[0].split("=", 1)[1]
        self.discord.codes["code-null"] = "1001"
        status, got, _, _ = self.call("GET", f"/play/v1/auth/callback?code=code-null&state={state}",
                                      cookie=f"__Host-seed_play_oauth={binding}", headers=null)
        self.assertEqual((status, header(got, "location")), (302, "/"))
        self.assertTrue(any(c.startswith("__Host-seed_play=") for c in all_headers(got, "set-cookie")))
        refused = b"403 requests from this origin are not allowed\n"
        for method, path in (("HEAD", "/play/v1/auth/login"), ("POST", "/play/v1/auth/login"), ("GET", "/play/v1/me"),
                             ("GET", "/play/v1/session"), ("POST", "/play/v1/turns"), ("GET", "/health"),
                             ("POST", "/mcp"), ("GET", "/play/v1/auth/login/x")):
            with self.subTest(f"{method} {path}"):
                status, _, payload, _ = self.call(method, path, headers=null)
                self.assertEqual(status, 403)
                if method != "HEAD":
                    self.assertEqual(payload, refused)
        for value in ("Null", "null ", "NULL"):
            with self.subTest(value=value):
                self.assertEqual(self.call("GET", "/play/v1/auth/login", headers={"Origin": value})[0], 403)
        connection = http.client.HTTPConnection("127.0.0.1", self.port, timeout=30)
        try:                                                       # two Origin headers, both null: refused
            connection.putrequest("GET", "/play/v1/auth/login")
            connection.putheader("Origin", "null")
            connection.putheader("Origin", "null")
            connection.endheaders()
            self.assertEqual(connection.getresponse().status, 403)
        finally:
            connection.close()

    def test_the_origin_is_compared_as_the_browser_sent_it(self):
        """RFC §5 (a property of the reverse proxy: it forwards Origin unchanged): the server compares the value as
        sent, so a proxy that rewrote it would be caught here."""
        self.start()
        a = self.player("1001", "阿石")
        for changed in ("https://PLAY.test", "https://play.test/", "http://play.test", "https://play.test:443"):
            with self.subTest(changed):
                status = a.call("POST", "/play/v1/turns", {"client_turn_id": str(uuid.uuid4()), "action": "#look x"},
                                headers={"Origin": changed})[0]
                self.assertEqual(status, 403)
        self.assertEqual(self.service.turns.get(a.player_id, []), [])

    def test_a_get_without_origin_is_allowed(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    def test_x_forwarded_for_is_read_from_trusted_proxies_alone(self):
        """RFC §5: X-Forwarded-For from anywhere but 127.0.0.1 is ignored; from it, the rightmost address that is not
        a trusted proxy is the client."""
        trusted = ("127.0.0.1",)
        self.assertEqual(client_address("10.0.0.9", ["1.2.3.4"], trusted), "10.0.0.9")
        self.assertEqual(client_address("127.0.0.1", ["1.2.3.4"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["9.9.9.9, 1.2.3.4"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["9.9.9.9", "1.2.3.4, 127.0.0.1"], trusted), "1.2.3.4")
        self.assertEqual(client_address("127.0.0.1", ["127.0.0.1"], trusted), "127.0.0.1")
        self.assertEqual(client_address("127.0.0.1", ["nonsense"], trusted), "127.0.0.1")
        self.assertEqual(client_address("127.0.0.1", [], trusted), "127.0.0.1")
        self.assertEqual(client_address("127.0.0.1", ["1.2.3.4"], ()), "127.0.0.1")

    def test_options_and_head_are_405_below_play(self):
        self.start()
        for method, path in (("OPTIONS", "/play/v1/turns"), ("HEAD", "/play/v1/me"), ("OPTIONS", "/play/v1/auth/login"),
                             ("HEAD", "/play/v1/auth/callback")):
            with self.subTest(f"{method} {path}"):
                status, got, _, _ = self.call(method, path)
                self.assertEqual(status, 405)
                self.assertTrue(header(got, "allow"))
                self.assertIsNone(header(got, "access-control-allow-origin"))


# --------------------------------------------------------------------------- characters and state


class CharacterTests(PlayCase):
    def create(self, client, name, appearance=None):
        body = {"name": name} if appearance is None else {"name": name, "appearance": appearance}
        return client.call("POST", "/play/v1/character", body)

    def test_names_are_unique_across_case_and_width_and_one_character_each(self):
        self.start()
        a, b = self.login("1001"), self.login("1002")
        status, got, _, body = self.create(a, "Erin 7", "披著灰色斗篷的旅人")
        self.assertEqual((status, header(got, "location")), (201, "/play/v1/character"))
        self.assertEqual(body["character"]["name"], "Erin 7")
        for taken in ("erin 7", "ERIN 7", "Ｅｒｉｎ ７", "ｅｒｉｎ 7"):
            with self.subTest(taken):
                self.assert_error(self.create(b, taken), 409, "name_taken")
        self.assert_error(self.create(a, "另一個名字"), 409, "character_exists")
        self.assertEqual(self.create(b, "小滿")[0], 201)

    def test_saved_names_that_now_fold_alike_still_play_by_id(self):
        self.start()
        a, b = self.player("1001", "Ivan"), self.player("1002", "Ivax")
        self.stopper()
        # Recreate two names that used to be distinct on disk.
        for path in (self.base / "data" / "play").rglob("*.json"):
            text = path.read_text("utf-8")
            if "Ivax" in text:
                path.write_text(text.replace("Ivax", "İvan"), "utf-8")
        self.start()
        for client, name in ((a, "Ivan"), (b, "İvan")):
            again = self.login(client.user)
            self.assertEqual(again.player_id, client.player_id)
            self.assertEqual(again.call("GET", "/play/v1/character")[3]["character"]["name"], name)
        with self.assertRaises(KeyError):   # ambiguous: an operator must use an id
            self.service.find_player("name:ivan")
        c = self.login("1003")
        self.assert_error(self.create(c, "Admİn"), 422, "invalid_name")
        self.assert_error(self.create(c, "İVAN"), 409, "name_taken")

    def test_a_name_of_the_wrong_form_is_invalid_name_format(self):
        self.start()
        a = self.login("1001")
        for bad in ("艾", "a" * 25, "艾琳😀", "艾\x07琳", "艾琳!", " -艾琳", "艾琳-", "艾  琳", "艾--琳", "艾・・琳", "・艾琳", "艾·・琳",
                    "\uff76\uff9e", "艾\u200b琳", "Ａ" + "b" * 24):
            with self.subTest(bad):
                error = self.assert_error(self.create(a, bad), 422, "invalid_name")
                self.assertEqual(error["details"], {"reason": "format"})

    def test_a_reserved_name_is_invalid_name_reserved_without_the_list(self):
        self.start(reserved_names=("Fenwick",))
        a = self.login("1001")
        for reserved in ("老船家", "船家", "GM", "gm", "ＧＭ", "Admin", "admin", "ＡＤＭＩＮ", "System", "system",
                         "ＳＹＳＴＥＭ", "fenwick", "FENWICK"):
            with self.subTest(reserved):
                error = self.assert_error(self.create(a, reserved), 422, "invalid_name")
                self.assertEqual(error["details"], {"reason": "reserved"})
                self.assertNotIn("Fenwick", error["message"])

    def test_a_configured_reserved_name_refuses_the_same_name_in_any_case(self):
        # The deployment's own reserved name, escaped so the source carries no commercial term: at run time it is
        # the name the setting gives, and it is compared folded like every reserved name.
        configured = "Cardin\u0061l"
        self.start(reserved_names=(configured,))
        a = self.login("1001")
        wide = "".join(chr(ord(c) + 0xFEE0) for c in configured.upper())
        for reserved in (configured, configured.lower(), wide):
            with self.subTest(reserved):
                error = self.assert_error(self.create(a, reserved), 422, "invalid_name")
                self.assertEqual(error["details"], {"reason": "reserved"})
                self.assertNotIn(configured, error["message"])

    def test_names_of_han_kana_latin_and_digits_of_2_and_24_characters_are_taken(self):
        self.start()
        for user, name in (("1", "艾琳"), ("2", "あや"), ("3", "Al"), ("4", "佐々木·ユウキ-3"), ("5", "ネオ 7"),
                           ("6", "艾琳" * 12), ("7", "Ab1" * 8), ("8", "カタカナー"), ("9", "アリス・ネオ")):
            with self.subTest(name):
                self.assertEqual(self.create(self.login(user), name)[0], 201)

    def test_name_rules_unit(self):
        self.assertIsNone(name_problem(normal_name("  艾琳  ")))
        self.assertEqual(fold_name("ＥＲＩＮ"), fold_name("erin"))
        self.assertEqual(name_problem("a"), "length")
        self.assertEqual(name_problem("a😀"), "character")

    def test_players_cannot_rename_delete_or_reset_and_an_operator_reset_lets_them_create_again(self):
        """RFC §5: no endpoint renames, deletes or resets a character (404/405); after an operator's reset the
        player may create one again."""
        self.start()
        a = self.player("1001", "阿石")
        for method in ("PUT", "PATCH", "DELETE"):
            with self.subTest(method):
                self.assert_error(a.call(method, "/play/v1/character", {"name": "新名字"}), 405, "method_not_allowed")
        for path in ("/play/v1/character/reset", "/play/v1/character/rename", "/play/v1/me/reset"):
            with self.subTest(path):
                self.assert_error(a.call("POST", path, {}), 404, "not_found")
        self.assertEqual(self.play_turn(a, "#lit 點燈")["status"], "committed")
        self.service.reset_character(a.player_id)
        self.assert_error(a.call("GET", "/play/v1/character"), 404, "no_character")
        self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
        status, _, _, body = self.create(a, "阿石")
        self.assertEqual(status, 201, body)
        _, _, _, me = a.call("GET", "/play/v1/me")
        self.assertEqual((me["me"]["state_version"], me["me"]["flags"]), (0, []))

    def test_me_says_quest_titles_and_flag_ids_alone(self):
        """RFC §5: GET /me: quests only title, flags only id, nothing else. `quests` are the player layer's own
        (RFC-0004 §2.4), which the shared world does not keep: [] (the zone's quests are the opening's)."""
        self.start()
        a = self.login("1001")
        self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
        self.assertEqual(self.create(a, "阿石")[0], 201)
        self.assertEqual(self.play_turn(a, "#lit 點燈")["status"], "committed")
        status, _, _, body = a.call("GET", "/play/v1/me")
        me = body["me"]
        self.assertEqual(set(me), {"view", "player_id", "character", "location", "quests", "flags", "state_version",
                                   "active_turn", "opening", "travel"})
        self.assertIsNone(me["opening"])                         # the zone's first turn was sent
        self.assertEqual(me["location"], {"zone": "zone-a", "label": "石燈港"})
        self.assertEqual(me["quests"], [])
        self.assertEqual(me["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        self.assertEqual((me["state_version"], me["active_turn"], me["player_id"]), (1, None, a.player_id))


# --------------------------------------------------------------------------- turns


class TurnTests(PlayCase):
    def test_a_turn_is_accepted_with_its_location_and_no_rate_limit_headers(self):
        """RFC §5: A sends a turn (no limits): 202 with Location, without RateLimit-*."""
        self.start()
        a = self.player("1001", "阿石")
        status, got, _, body = self.act(a, "#look 我四處看看。")
        self.assertEqual(status, 202, body)
        turn = body["turn"]
        self.assertTrue(turn["id"].startswith("t_"))
        self.assertEqual((turn["seq"], turn["status"], turn["position"]), (1, "queued", 0))
        self.assertTrue(turn["created_at"].endswith("Z"))
        self.assertEqual(header(got, "location"), f"/play/v1/turns/{turn['id']}")
        self.assertFalse([k for k, _ in got if k.startswith("ratelimit")])
        self.assertTrue(header(got, "x-request-id").startswith("r_"))

    def test_one_turn_at_a_time(self):
        """RFC §5: a second turn while one is in progress is 409 turn_in_progress naming the first."""
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        first = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        error = self.assert_error(self.act(a, "#look 看看"), 409, "turn_in_progress")
        self.assertEqual(error["details"], {"turn_id": first})
        _, _, _, me = a.call("GET", "/play/v1/me")
        self.assertEqual(me["me"]["active_turn"], first)
        release.set()
        self.wait_turn(a, first)

    def test_a_turn_sent_again_is_the_same_turn_and_other_content_is_a_conflict(self):
        """RFC §5: the same client_turn_id with the same content is 200 and the same turn (not queued again); with
        other content, 409 idempotency_conflict."""
        self.start()
        a = self.player("1001", "阿石")
        cid = str(uuid.uuid4())
        status, _, _, first = self.act(a, "#look 我四處看看。", cid)
        self.assertEqual(status, 202)
        status, _, _, again = self.act(a, "#look 我四處看看。", cid.upper())
        self.assertEqual((status, again["turn"]["id"]), (200, first["turn"]["id"]))
        self.wait_turn(a, first["turn"]["id"])
        status, _, _, later = self.act(a, "  #look 我四處看看。 ", cid)
        self.assertEqual((status, later["turn"]["id"], later["turn"]["status"]), (200, first["turn"]["id"],
                                                                                   "committed"))
        self.assert_error(self.act(a, "#look 我往回走。", cid), 409, "idempotency_conflict")
        self.assertEqual(len(self.service.turns[a.player_id]), 1)
        self.assertEqual(self.model.count("#look"), 2)           # planner and writer of one turn

    def test_two_players_in_one_zone_take_their_turns_in_order(self):
        """RFC §5: A and B send at once in one zone: in order; B first gets queued with position 1, and started
        once A is done."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        status, _, _, body = self.act(b, "#lit 點燈")
        self.assertEqual((status, body["turn"]["position"]), (202, 1))
        b_turn = body["turn"]["id"]
        seen = []
        thread, box = self.stream_in_background(
            b, f"/play/v1/turns/{b_turn}/events",
            on_event=lambda e: seen.append((e["event"], self.service.turn_index[a_turn].status)))
        time.sleep(0.3)
        self.assertEqual(self.model.count("#lit"), 0)            # B waits for A
        release.set()
        thread.join(20)
        _, _, events = box["result"]
        self.assertEqual(events[0], {"id": 1, "event": "queued", "data": {"position": 1}})
        self.assertIn(("started", "committed"), seen)              # B started once A had committed
        self.assertEqual([e["event"] for e in events if e["event"] != "narration"],
                         ["queued", "started", "committed"])

    def test_two_players_in_two_zones_play_at_once(self):
        """RFC §5: A and B in different zones: both run, B's position is 0, neither waits."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        a_started, a_release = self.model.hold("#bell")
        b_started, b_release = self.model.hold("#look")
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(a_started.wait(10))
        status, _, _, body = self.act(b, "#look 看看潮時石")
        self.assertEqual((status, body["turn"]["position"]), (202, 0))
        self.assertTrue(b_started.wait(10))                        # B runs while A is held
        b_release.set()
        self.assertEqual(self.wait_turn(b, body["turn"]["id"])["status"], "committed")
        self.assertEqual(self.service.turn_index[a_turn].status, "running")
        a_release.set()
        self.assertEqual(self.wait_turn(a, a_turn)["status"], "committed")

    def test_the_stream_sends_validated_narration_after_the_commit(self):
        """RFC §5: queued → started → narration (segments in order) → committed; the segments joined are
        committed.narration; when the first narration arrives GET /turns/{id} is committed already; the stream's
        headers."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        self.act(b, "#bell 敲鐘")
        self.assertTrue(started.wait(60))                        # A's turn waits behind B's: queued when streamed
        turn_id = self.act(a, "#long 沿著堤岸走")[3]["turn"]["id"]
        at_first = []

        def look(event):
            if event["event"] == "queued":
                release.set()
            if event["event"] == "narration" and not at_first:
                at_first.append(a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]["status"])
        status, got, events = self.events(a, f"/play/v1/turns/{turn_id}/events", on_event=look)
        self.assertEqual(status, 200)
        self.assertEqual(header(got, "content-type"), "text/event-stream; charset=utf-8")
        self.assertEqual((header(got, "cache-control"), header(got, "x-accel-buffering")), ("no-store", "no"))
        self.assertIsNone(header(got, "content-length"))
        names = [e["event"] for e in events]
        self.assertEqual(names[0], "queued")
        self.assertEqual(names[1], "started")
        self.assertEqual(names[-1], "committed")
        narration = [e for e in events if e["event"] == "narration"]
        self.assertGreater(len(narration), 1)
        self.assertEqual([e["data"]["segment"] for e in narration], list(range(len(narration))))
        self.assertEqual("".join(e["data"]["text"] for e in narration), events[-1]["data"]["narration"])
        ids = [e["id"] for e in events]
        self.assertEqual(ids, sorted(set(ids)))                   # ids only grow
        after = ids[ids.index(1001) + 1:]                           # 1001 started, then from 1003 (1002: unknown)
        self.assertEqual(after, list(range(1003, 1003 + len(after))))
        self.assertEqual(events[-1]["data"]["suggestions"], ["往前走", "回頭"])     # the narrator's choices
        self.assertEqual(at_first, ["committed"])
        polled = self.wait_turn(a, turn_id)
        self.assertEqual(polled["narration"], events[-1]["data"]["narration"])      # polling and streaming agree
        self.assertEqual(polled["state"], events[-1]["data"]["state"])

    def test_segments_join_to_the_text(self):
        for text in ("", "短", "a\nb\n", "x" * 1000, "一行\n" * 200, ("長" * 300 + "\n") * 3):
            self.assertEqual("".join(segments(text)), text)
            self.assertTrue(all(0 < len(s) <= 160 for s in segments(text)))

    def test_a_turn_that_fails_validation_streams_no_narration(self):
        """RFC §5: the model's turn fails validation: no narration event, straight to voided (rule_violation)."""
        self.start()
        a = self.player("1001", "阿石")
        turn_id = self.act(a, "#bad 讓潮鐘響")[3]["turn"]["id"]
        _, _, events = self.events(a, f"/play/v1/turns/{turn_id}/events")
        self.assertEqual([e["event"] for e in events][-2:], ["started", "voided"])
        self.assertEqual(events[-1]["data"]["error"]["code"], "rule_violation")
        turn = self.wait_turn(a, turn_id)
        self.assertEqual((turn["status"], turn["error"]["code"]), ("voided", "rule_violation"))
        self.assertNotIn("narration", turn)
        self.assertNotIn("state", turn)

    def test_a_stream_resumed_with_last_event_id_sends_what_followed_once(self):
        """RFC §5: disconnected mid-stream and resumed with Last-Event-ID: the events after it, none twice, none
        missed."""
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#long")
        turn_id = self.act(a, "#long 沿著堤岸走")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        _, _, first = self.events(a, f"/play/v1/turns/{turn_id}/events", stop_after=1)       # then cut
        self.assertEqual([e["event"] for e in first], ["started"])         # a first connection: the state now
        release.set()
        self.wait_turn(a, turn_id)
        _, _, rest = self.events(a, f"/play/v1/turns/{turn_id}/events", last=first[-1]["id"])
        _, _, whole = self.events(a, f"/play/v1/turns/{turn_id}/events")
        self.assertEqual(first + rest, whole)
        self.assertEqual([e["event"] for e in rest][-1], "committed")
        _, _, tail = self.events(a, f"/play/v1/turns/{turn_id}/events", last=whole[-2]["id"])
        self.assertEqual(tail, whole[-1:])

    def test_after_a_commit_me_is_the_committed_state_one_version_on(self):
        """RFC §5: GET /me after a commit: its state is committed.state, state_version one more."""
        self.start()
        a = self.player("1001", "阿石")
        before = a.call("GET", "/play/v1/me")[3]["me"]["state_version"]
        turn = self.play_turn(a, "#lit 點燈")
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual({k: me[k] for k in ("state_version", "location", "quests", "flags")}, turn["state"])
        self.assertEqual(me["state_version"], before + 1)

    def test_without_rate_limits_many_turns_a_minute_are_all_taken(self):
        """RFC §5: limits off: turns sent one after another within a minute are all accepted; /session limits is
        null."""
        self.start()
        a = self.player("1001", "阿石")
        for i in range(10):
            status, got, _, body = self.act(a, f"#look 看看 {i}")
            self.assertEqual(status, 202, body)
            self.assertIsNone(header(got, "ratelimit-remaining"))
            self.wait_turn(a, body["turn"]["id"])
        self.assertIsNone(a.call("GET", "/play/v1/session")[3]["session"]["limits"])

    def test_a_model_that_times_out_voids_the_turn_and_the_next_player_goes_on(self):
        """RFC §5: the fake model times out: turn_timeout, the queue is released, the next player goes on."""
        self.start(turn_timeout_seconds=0.8)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        a_done = self.wait_turn(a, a_turn)
        self.assertEqual((a_done["status"], a_done["error"]["code"]), ("voided", "turn_timeout"))
        self.assertEqual(self.wait_turn(b, b_turn)["status"], "committed")
        self.assertEqual(self.service.world.layer.world_flags["zone-a"], set())       # A wrote nothing
        release.set()
        time.sleep(0.2)
        self.assertEqual(self.service.world.players[a.player_id].turns, 0)

    def test_a_turn_that_waits_too_long_in_the_queue_is_voided(self):
        """RFC §5: queued past queue_timeout_seconds: voided, queue_timeout."""
        self.start(queue_timeout_seconds=0.5)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        done = self.wait_turn(b, b_turn)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "queue_timeout"))
        release.set()
        self.assertEqual(self.wait_turn(a, a_turn)["status"], "committed")

    def test_a_refused_turn_sends_nothing_of_what_was_written(self):
        """RFC §5: a narration refused at each attempt (magic where there is none): rule_violation; neither the stream nor
        the turn holds any of it."""
        self.start()
        a = self.player("1001", "阿石")
        self.model.scripts["#gossip"] = (plan("打聽港口的新面孔"), scene("船家低聲念出咒語，小滿的燈就亮了。"))
        turn_id = self.act(a, "#gossip 打聽")[3]["turn"]["id"]
        _, _, events = self.events(a, f"/play/v1/turns/{turn_id}/events")
        self.assertEqual(events[-1]["data"]["error"]["code"], "rule_violation")
        self.assertNotIn("narration", [e["event"] for e in events])
        for said in (json.dumps(events, ensure_ascii=False), json.dumps(self.wait_turn(a, turn_id), ensure_ascii=False)):
            self.assertNotIn("小滿", said)

    def test_cancelling(self):
        """RFC §5: cancelling a queued turn voids it (cancelled); a committed one is 409 turn_already_committed; a
        voided one 409 turn_finished; a running one is marked and voided before it commits."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        started, release = self.model.hold("#bell")
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        status, _, _, body = b.call("DELETE", f"/play/v1/turns/{b_turn}")
        self.assertEqual((status, body["turn"]["status"], body["turn"]["error"]["code"]), (200, "voided", "cancelled"))
        self.assert_error(b.call("DELETE", f"/play/v1/turns/{b_turn}"), 409, "turn_finished")
        status, _, _, body = a.call("DELETE", f"/play/v1/turns/{a_turn}")       # running: marked
        self.assertEqual((status, body["turn"]["status"]), (202, "running"))
        release.set()
        done = self.wait_turn(a, a_turn)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "cancelled"))
        self.assertEqual(self.service.world.layer.world_flags["zone-a"], set())
        committed = self.play_turn(b, "#look 看看")
        self.assert_error(b.call("DELETE", f"/play/v1/turns/{committed['id']}"), 409, "turn_already_committed")

    def test_a_full_zone_queue_is_zone_busy(self):
        """RFC §5: the zone's queue is full: 503 zone_busy with Retry-After."""
        self.start(zone_queue_max=2)
        a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿"), self.player("1003", "阿木")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")
        self.assertTrue(started.wait(60))
        self.assertEqual(self.act(b, "#look 看看")[0], 202)
        error = self.assert_error(self.act(c, "#look 看看"), 503, "zone_busy")
        self.assertEqual(error["retry_after"], 5)
        self.assertEqual(header(self.act(c, "#look 看看")[1], "retry-after"), "5")

    def test_a_restart_voids_the_turns_in_progress_and_keeps_the_committed_ones(self):
        """RFC §5: the server restarts with a turn in progress: that turn is voided server_restarted; what was
        committed is unchanged."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        committed = self.play_turn(a, "#lit 點燈")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        running = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        queued = self.act(b, "#look 看看")[3]["turn"]["id"]
        self.restart()
        release.set()
        for client, turn_id in ((a, running), (b, queued)):
            status, _, _, body = client.call("GET", f"/play/v1/turns/{turn_id}")
            self.assertEqual((status, body["turn"]["status"], body["turn"]["error"]["code"]),
                             (200, "voided", "server_restarted"))
        again = a.call("GET", f"/play/v1/turns/{committed['id']}")[3]["turn"]
        self.assertEqual(again, committed)
        _, _, events = self.events(a, f"/play/v1/turns/{running}/events")
        self.assertEqual(events[-1]["event"], "voided")
        self.assertEqual(self.service.world.layer.world_flags["zone-a"], set())
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")       # and play goes on

    def test_turn_records_are_listed_newest_first_and_in_pages(self):
        self.start()
        a = self.player("1001", "阿石")
        for i in range(5):
            self.play_turn(a, f"#look 看看 {i}")
        _, _, _, page = a.call("GET", "/play/v1/turns?limit=2")
        self.assertEqual([t["seq"] for t in page["items"]], [5, 4])
        self.assertEqual(page["next"], 4)
        _, _, _, page = a.call("GET", f"/play/v1/turns?limit=2&before={page['next']}")
        self.assertEqual([t["seq"] for t in page["items"]], [3, 2])
        _, _, _, page = a.call("GET", "/play/v1/turns?limit=50&before=2")
        self.assertEqual(([t["seq"] for t in page["items"]], page["next"]), ([1], None))
        for bad in ("limit=0", "limit=51", "limit=x", "before=0", "limit=1&limit=2"):
            with self.subTest(bad):
                self.assert_error(a.call("GET", f"/play/v1/turns?{bad}"), 400, "bad_request")

    def test_turn_records_are_shown_for_seven_days(self):
        self.start()
        a = self.player("1001", "阿石")
        old = self.play_turn(a, "#look 看看")
        self.clock[0] += 7 * DAY + 1
        a = self.login("1001")
        self.assert_error(a.call("GET", f"/play/v1/turns/{old['id']}"), 404, "turn_not_found")
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])

    def test_a_turn_without_a_character_is_no_character(self):
        self.start()
        a = self.login("1001")
        self.assert_error(self.act(a, "#look 看看"), 409, "no_character")

    def test_a_paused_world_is_world_paused(self):
        self.start()
        a = self.player("1001", "阿石")
        self.service.pause()
        self.assert_error(self.act(a, "#look 看看"), 503, "world_paused")
        self.assertEqual(a.call("GET", "/play/v1/world")[0], 200)
        self.service.pause(False)
        self.assertEqual(self.act(a, "#look 看看")[0], 202)

    def test_without_a_model_every_turn_is_model_unavailable(self):
        self.model = None
        self.start()
        a = self.player("1001", "阿石")
        done = self.play_turn(a, "#look 看看")
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "model_unavailable"))


class StreamLimitTests(PlayCase):
    def test_a_third_stream_of_one_player_is_too_many_streams(self):
        """RFC §5: a player's third stream is 429 too_many_streams (limits on or off)."""
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        threads = [self.stream_in_background(a, f"/play/v1/turns/{turn_id}/events") for _ in range(2)]
        deadline = time.monotonic() + 5
        while self.service.streams.get(a.player_id, 0) < 2 and time.monotonic() < deadline:
            time.sleep(0.02)
        status, _, body = self.events(a, f"/play/v1/turns/{turn_id}/events")
        self.assertEqual((status, body["error"]["code"]), (429, "too_many_streams"))
        release.set()
        for thread, box in threads:
            thread.join(20)
            self.assertEqual(box["result"][2][-1]["event"], "committed")
        self.assertEqual(self.service.streams_total, 0)

    def test_the_server_wide_stream_limit_is_server_busy(self):
        self.start(max_streams=1)
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        b_turn = self.play_turn(b, "#look 看看")
        self.assertTrue(started.wait(60))
        thread, box = self.stream_in_background(a, f"/play/v1/turns/{turn_id}/events")
        deadline = time.monotonic() + 5
        while self.service.streams_total < 1 and time.monotonic() < deadline:
            time.sleep(0.02)
        status, got, body = self.events(b, f"/play/v1/turns/{b_turn['id']}/events")
        self.assertEqual((status, body["error"]["code"], header(got, "retry-after")), (503, "server_busy", "5"))
        release.set()
        thread.join(20)

    def test_twenty_five_players_each_with_a_stream_are_served_and_health_still_answers(self):
        """RFC §5: 25 simulated players with one stream each, at once: all served, no server_busy, /health answers
        in time."""
        self.start(zone_queue_max=32)
        players = [self.player(f"{3000 + i}", f"玩家{i:02d}") for i in range(25)]
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        turns = []
        for i, p in enumerate(players):
            status, _, _, body = self.act(p, "#bell 敲鐘" if i == 0 else f"#look 看看 {i}")
            self.assertEqual(status, 202, body)
            turns.append(body["turn"]["id"])
        self.assertTrue(started.wait(60))
        streams = [self.stream_in_background(p, f"/play/v1/turns/{t}/events") for p, t in zip(players, turns)]
        deadline = time.monotonic() + 10
        while self.service.streams_total < 25 and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(self.service.streams_total, 25)
        began = time.monotonic()
        status, _, payload, _ = self.call("GET", "/health")
        self.assertEqual((status, payload), (200, b"ok\n"))
        self.assertLess(time.monotonic() - began, 5)
        release.set()
        for thread, box in streams:
            thread.join(60)
            status, _, events = box["result"]
            self.assertEqual(status, 200)
            self.assertEqual(events[-1]["event"], "committed")


# --------------------------------------------------------------------------- privacy, errors, logs


class PrivacyTests(PlayCase):
    def test_another_players_turns_are_not_found_as_if_they_did_not_exist(self):
        """RFC §5: A with B's turn id: GET, /events and DELETE are 404 turn_not_found, as for an id that is not."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        b_turn = self.play_turn(b, "#look 看看")["id"]
        for method, suffix in (("GET", ""), ("GET", "/events"), ("DELETE", "")):
            with self.subTest(f"{method} {suffix}"):
                theirs = a.call(method, f"/play/v1/turns/{b_turn}{suffix}",
                                headers={"Accept": "text/event-stream"} if suffix else None)
                nothing = a.call(method, f"/play/v1/turns/t_{'0' * 24}{suffix}",
                                 headers={"Accept": "text/event-stream"} if suffix else None)
                self.assert_error(theirs, 404, "turn_not_found")
                strip = (lambda e: {k: v for k, v in e["error"].items() if k != "request_id"})
                self.assertEqual(strip(theirs[3]), strip(nothing[3]))
                self.assertEqual(theirs[0], nothing[0])

    def test_what_a_told_an_npc_never_reaches_b(self):
        """RFC §5: A tells an NPC a secret; B's /me, /world, /announcements and own turns show nothing of it."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(a, "#secret 我告訴船家：鑰匙藏在第三塊石板下")["status"], "committed")
        b_turn = self.play_turn(b, "#look 看看")
        seen = json.dumps([b.call("GET", path)[3] for path in
                           ("/play/v1/me", "/play/v1/world", "/play/v1/announcements", "/play/v1/turns",
                            f"/play/v1/turns/{b_turn['id']}")], ensure_ascii=False)
        for secret in ("第三塊", "鑰匙", "阿石", "藏"):
            self.assertNotIn(secret, seen)
        self.assertNotIn(a.player_id, seen)

    def test_public_world_events_never_say_who_caused_them(self):
        """RFC §5: a public world event on /world and /announcements does not name the player that caused it."""
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#bell 敲鐘")["status"], "committed")
        world = self.login("1002").call("GET", "/play/v1/world")[3]["world"]
        said = "石燈港：「燈塔下的銅盤」有了新的進展"                # the quest the flag belongs to, never its id
        self.assertEqual(world["highlights"][-1]["text"], said)
        items = a.call("GET", "/play/v1/announcements")[3]["items"]
        self.assertEqual([(i["kind"], i["text"]) for i in items], [("world_event", said)])
        everything = json.dumps([world, items], ensure_ascii=False)
        self.assertNotIn("阿石", everything)
        self.assertNotIn("玩家", everything)
        self.assertNotIn("harbor_bell_rung", everything)
        self.assertEqual(set(world), {"world_id", "version", "clock", "weather", "highlights"})
        self.assertEqual(set(world["clock"]), {"day", "period"})

    def test_there_is_no_world_reading_but_world_and_announcements(self):
        """RFC §5: "who is nearby" or any reading of the world outside a turn: 404 not_found."""
        self.start()
        a = self.login("1001")
        for path in ("/play/v1/nearby", "/play/v1/world/players", "/play/v1/players", "/play/v1/online", "/play",
                     "/play/v1", "/play/v2/world", "/play/v1/zones/zone-a"):
            with self.subTest(path):
                self.assert_error(a.call("GET", path), 404, "not_found")

    def test_announcements_page_with_an_opaque_cursor(self):
        self.start()
        a = self.login("1001")
        for i in range(5):
            self.service.post_notice(f"公告 {i}")
        _, _, _, page = a.call("GET", "/play/v1/announcements?limit=2")
        self.assertEqual([i["text"] for i in page["items"]], ["公告 3", "公告 4"])
        cursor = page["next"]
        self.assertEqual(a.call("GET", f"/play/v1/announcements?after={cursor}")[3]["items"], [])
        self.service.post_notice("公告 5")
        _, _, _, page = a.call("GET", f"/play/v1/announcements?after={cursor}")
        self.assertEqual(([i["kind"] for i in page["items"]], [i["text"] for i in page["items"]]),
                         (["notice"], ["公告 5"]))
        _, _, _, page = a.call("GET", "/play/v1/announcements?after=c_0&limit=3")
        self.assertEqual([i["text"] for i in page["items"]], ["公告 0", "公告 1", "公告 2"])
        self.assert_error(a.call("GET", "/play/v1/announcements?after=zzz"), 400, "bad_request")


class ErrorFormatTests(PlayCase):
    def test_body_type_and_action_checks(self):
        """RFC §5: a body over 8 KiB / not JSON / an action empty or with a control character: 413 / 415 /
        422 invalid_action."""
        self.start()
        a = self.player("1001", "阿石")
        big = {"client_turn_id": str(uuid.uuid4()), "action": "看" * 3000}
        self.assert_error(a.call("POST", "/play/v1/turns", big), 413, "payload_too_large")
        self.assert_error(a.call("POST", "/play/v1/turns", raw=b"action=x", headers={"Content-Type": "text/plain"}),
                          415, "unsupported_media_type")
        self.assert_error(a.call("POST", "/play/v1/turns", raw=b"{", headers={"Content-Type": "application/json"}),
                          400, "bad_request")
        self.assert_error(a.call("POST", "/play/v1/turns", raw=b'{"a":1,"a":2}',
                                 headers={"Content-Type": "application/json"}), 400, "bad_request")
        self.assert_error(a.call("POST", "/play/v1/turns", {"client_turn_id": "x", "action": "a"}), 400,
                          "bad_request")
        for action in ("", "   ", "看\x00看", "看\x1b[31m", "看" * 501, "一\n二\n三\n四\n五\n六"):
            with self.subTest(repr(action[:8])):
                self.assert_error(self.act(a, action), 422, "invalid_action")
        self.assertEqual(self.act(a, "一\n二\n三\n四\n#look 五")[0], 202)
        self.assertEqual(self.service.turns[a.player_id][0].rec["action"], "一\n二\n三\n四\n#look 五")
        self.assert_error(a.call("GET", "/play/v1/me", headers={"Accept": "text/html"}), 406, "not_acceptable")

    def test_framing_and_header_problems_stay_one_line_of_text(self):
        """RFC §5: a header block problem or Transfer-Encoding: the existing text/plain 400 / 411 / 431."""
        self.start()
        a = self.player("1001", "阿石")

        def raw(data: bytes) -> bytes:
            with socket.create_connection(("127.0.0.1", self.port), timeout=10) as s:
                s.sendall(data)
                out = b""
                while True:
                    chunk = s.recv(65536)
                    if not chunk:
                        return out
                    out += chunk
        cookie = f"Cookie: __Host-seed_play={a.cookie}\r\n".encode()
        answer = raw(b"POST /play/v1/turns HTTP/1.1\r\nHost: x\r\n" + cookie +
                     b"Transfer-Encoding: chunked\r\nContent-Type: application/json\r\n\r\n0\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 411"))
        self.assertIn(b"Content-Type: text/plain", answer)
        answer = raw(b"GET /play/v1/me HTTP/1.1\r\nHost: x\r\n" + cookie + b"Bad Header\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 400"))
        self.assertIn(b"Content-Type: text/plain", answer)
        answer = raw(b"GET /play/v1/me HTTP/1.1\r\nHost: x\r\n" + b"X-Pad: " + b"a" * 70000 + b"\r\n\r\n")
        self.assertTrue(answer.startswith(b"HTTP/1.1 431"))
        answer = raw(b"POST /play/v1/turns HTTP/1.1\r\nHost: x\r\n" + cookie +
                     b"Content-Length: 1\r\nContent-Length: 2\r\n\r\nab")
        self.assertTrue(answer.startswith(b"HTTP/1.1 400"))
        self.assertIn(b"Content-Type: text/plain", answer)

    def test_every_play_error_is_the_json_object_and_its_request_id_is_in_the_log(self):
        """RFC §5: /play errors are the §2.9 JSON object; their request_id is the one on the access log line."""
        self.start()
        a = self.player("1001", "阿石")
        answers = [a.call("GET", "/play/v1/nowhere"), self.call("GET", "/play/v1/me"),
                   a.call("PUT", "/play/v1/me"), self.act(a, "")]
        for answer in answers:
            error = answer[3]["error"]
            self.assertEqual(header(answer[1], "x-request-id"), error["request_id"])
            self.assertRegex(error["request_id"], r"\Ar_[0-9a-f]{16}\Z")
            self.assertIn(f" /play {answer[0]} {error['request_id']}", self.log.getvalue())
        self.assertEqual(header(answers[2][1], "allow"), "GET")
        ok = a.call("GET", "/play/v1/me")
        self.assertIn(f"GET /play 200 {header(ok[1], 'x-request-id')}", self.log.getvalue())

    def test_an_internal_failure_is_a_json_500_with_nothing_but_its_request_id(self):
        self.start()
        a = self.player("1001", "阿石")
        original = self.service.me_view

        def broken(pid):
            raise RuntimeError("secret detail 我的祕密")
        self.service.me_view = broken
        self.addCleanup(setattr, self.service, "me_view", original)
        status, got, payload, body = a.call("GET", "/play/v1/me")
        self.assertEqual((status, body["error"]["code"]), (500, "internal"))
        self.assertEqual(set(body["error"]), {"code", "message", "request_id"})
        self.assertNotIn("secret detail", payload.decode())
        log = self.log.getvalue()
        self.assertIn(f"failed: RuntimeError {body['error']['request_id']}", log)
        self.assertNotIn("secret detail", log)
        self.assertNotIn("祕密", log)

    def test_the_logs_hold_no_action_narration_cookie_query_or_support_text(self):
        """RFC §5: the access and failure logs hold no action, narration, cookie, query string or support message."""
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#secret 我告訴船家：鑰匙藏在第三塊石板下")
        self.events(a, f"/play/v1/turns/{turn['id']}/events")
        a.call("GET", "/play/v1/turns?limit=3&before=9")
        a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "我的帳號怪怪的XYZ"})
        log = self.log.getvalue()
        for secret in ("鑰匙", "第三塊", "潮水會記得", "XYZ", a.cookie, a.csrf, "limit=", "before=", "code=", "state=",
                       "oauth-", "#secret"):
            self.assertNotIn(secret, log)
        self.assertIn("GET /play 200", log)


# --------------------------------------------------------------------------- /mcp, /health, play disabled


class CoexistenceTests(PlayCase):
    def test_mcp_and_health_are_unchanged_and_health_answers_while_a_turn_is_slow(self):
        """RFC §5: with /play on, /mcp and /health answer as before; a slow turn does not hold /health."""
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")
        self.assertTrue(started.wait(60))
        began = time.monotonic()
        status, got, payload, _ = self.call("GET", "/health")
        self.assertEqual((status, payload), (200, b"ok\n"))
        self.assertLess(time.monotonic() - began, 5)
        self.assertIsNone(header(got, "x-request-id"))
        status, got, payload, _ = self.call("POST", "/mcp", {"jsonrpc": "2.0", "id": 1, "method": "initialize",
                                                             "params": {"protocolVersion": "2025-11-25",
                                                                        "capabilities": {},
                                                                        "clientInfo": {"name": "t", "version": "1"}}},
                                            headers={"Authorization": f"Bearer {self.app.token}",
                                                     "Accept": "application/json"})
        self.assertEqual(status, 200, payload)
        self.assertTrue(header(got, "mcp-session-id"))
        self.assertEqual(self.call("GET", "/mcp", headers={"Authorization": f"Bearer {self.app.token}"})[0], 405)
        self.assertEqual(self.call("GET", "/assets/x", headers={"Authorization": f"Bearer {self.app.token}"})[0], 501)
        release.set()

    def test_with_play_off_play_needs_the_token_and_is_501(self):
        """RFC §5: /play not enabled: /play/v1/* needs the server token and is 501, as before."""
        self.log = io.StringIO()
        settings = Settings(root=PACK, data=self.base / "data", checkout=REPO, port=0).check()
        server, app, _ = start(settings, log=self.log)
        threading.Thread(target=server.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.addCleanup(lambda: (server.shutdown(), server.server_close(), app.close()))
        self.port = server.server_address[1]
        self.assertIsNone(app.play)
        status, _, payload, _ = self.call("GET", "/play/v1/me")
        self.assertEqual((status, payload), (401, b"401 a bearer token is required\n"))
        status, got, payload, _ = self.call("GET", "/play/v1/me", headers={"Authorization": f"Bearer {app.token}"})
        self.assertEqual(status, 501)
        self.assertTrue(payload.startswith(b"501 not implemented"))
        self.assertIsNone(header(got, "x-request-id"))
        self.assertFalse((self.base / "data" / "play").exists())


# --------------------------------------------------------------------------- support


class SupportTests(PlayCase):
    def test_session_says_whether_support_is_available_and_its_display_name(self):
        self.start()
        a = self.login("1001")
        self.assertEqual(a.call("GET", "/play/v1/session")[3]["session"]["support"],
                         {"available": False, "display_name": "客服"})
        self.support = EchoSupport()
        self.restart(support=PlaySupport(display_name="小幫手"))
        b = self.login("1002")
        self.assertEqual(b.call("GET", "/play/v1/session")[3]["session"]["support"],
                         {"available": True, "display_name": "小幫手"})

    def test_support_unconfigured_is_support_unavailable(self):
        self.start()
        a = self.login("1001")
        self.assert_error(a.call("POST", "/play/v1/support/messages",
                                 {"client_message_id": str(uuid.uuid4()), "text": "你好"}), 503, "support_unavailable")
        self.assert_error(self.call("POST", "/play/v1/support/messages", {"text": "x"}), 401, "unauthenticated")

    def test_a_message_goes_to_support_with_the_listed_identity_and_this_players_view_alone(self):
        """RFC §5: support is /play/v1/support/messages; what goes to support is the listed identity; support reads
        nothing of another player; it does not enter the turn queue."""
        self.support = EchoSupport()
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(b, "#secret 我告訴船家：鑰匙藏在第三塊石板下")["status"], "committed")
        started, release = self.model.hold("#bell")
        self.addCleanup(release.set)
        self.act(a, "#bell 敲鐘")                                    # a turn is running in A's zone
        self.assertTrue(started.wait(60))
        status, got, _, body = a.call("POST", "/play/v1/support/messages",
                                      {"client_message_id": str(uuid.uuid4()), "text": "我卡住了"},
                                      headers={"Accept-Language": "zh-TW,zh;q=0.9"})
        self.assertEqual((status, body["message"]["status"]), (202, "pending"))
        message_id = body["message"]["id"]
        _, _, events = self.events(a, f"/play/v1/support/messages/{message_id}/events")
        self.assertEqual([e["event"] for e in events], ["reply", "done"])          # the reply's segments, then done
        self.assertEqual("".join(e["data"]["text"] for e in events[:-1]), "收到：我卡住了")
        self.assertEqual(events[-1]["data"], {"text": "收到：我卡住了"})
        identity, text, context = self.support.seen[0]
        self.assertEqual(identity, {"player_id": a.player_id, "display_name": "旅人", "character_name": "阿石",
                                    "locale": "zh-TW"})
        seen = json.dumps([context.me, context.world, context.announcements, context.turns], ensure_ascii=False)
        for other in ("小滿", "鑰匙", "第三塊", b.player_id):
            self.assertNotIn(other, seen)
        self.assertEqual(self.service.turn_index[next(iter(self.service.turn_index))].status, "committed")
        self.assertEqual(len(self.service.running), 1)                # only A's turn: support is no turn
        _, _, _, listed = a.call("GET", "/play/v1/support/messages")
        self.assertEqual([(m["text"], m["status"], m["reply"], m["error"]) for m in listed["items"]],
                         [("我卡住了", "answered", "收到：我卡住了", None)])
        self.assertEqual(set(listed["items"][0]), {"id", "at", "text", "status", "reply", "error"})
        self.assertTrue(listed["next"].startswith("c_"))
        self.assertEqual(b.call("GET", "/play/v1/support/messages")[3]["items"], [])
        self.assert_error(b.call("GET", f"/play/v1/support/messages/{message_id}/events",
                                 headers={"Accept": "text/event-stream"}), 404, "message_not_found")
        release.set()

    def test_one_message_is_read_by_its_id_and_another_players_or_none_is_message_not_found(self):
        """RFC-0004 §2.11, §5: GET /play/v1/support/messages/{id}: one's own is {"message": …} with its status; someone
        else's and one that is not there are both 404 message_not_found, the same answer; it counts as a read and
        carries the support RateLimit headers when the limits are on."""
        self.support = EchoSupport()
        self.start(rate_limits=RateLimits(enabled=True))
        a, b = self.login("1001"), self.login("1002")
        message_id = a.call("POST", "/play/v1/support/messages",
                            {"client_message_id": str(uuid.uuid4()), "text": "我卡住了"})[3]["message"]["id"]
        self.events(a, f"/play/v1/support/messages/{message_id}/events")              # answered
        status, got, _, body = a.call("GET", f"/play/v1/support/messages/{message_id}")
        self.assertEqual(status, 200, body)
        self.assertEqual(set(body), {"message"})
        self.assertEqual((body["message"]["id"], body["message"]["status"], body["message"]["reply"]),
                         (message_id, "answered", "收到：我卡住了"))
        self.assertEqual(body["message"], a.call("GET", "/play/v1/support/messages")[3]["items"][0])
        self.assertIsNotNone(header(got, "ratelimit-limit"))
        theirs = b.call("GET", f"/play/v1/support/messages/{message_id}")
        missing = b.call("GET", "/play/v1/support/messages/m_nope")
        for answer in (theirs, missing):
            self.assert_error(answer, 404, "message_not_found")
        self.assertEqual(theirs[3]["error"]["message"], missing[3]["error"]["message"])
        self.assert_error(a.call("DELETE", f"/play/v1/support/messages/{message_id}"), 405, "method_not_allowed")

    def test_a_message_sent_again_and_bad_messages(self):
        self.support = EchoSupport()
        self.start()
        a = self.login("1001")
        cid = str(uuid.uuid4())
        first = a.call("POST", "/play/v1/support/messages", {"client_message_id": cid, "text": "你好"})
        again = a.call("POST", "/play/v1/support/messages", {"client_message_id": cid, "text": "你好"})
        self.assertEqual((first[0], again[0], again[3]["message"]["id"]), (202, 200, first[3]["message"]["id"]))
        self.assertEqual(set(again[3]["message"]), {"id", "status"})
        self.assert_error(a.call("POST", "/play/v1/support/messages", {"client_message_id": cid, "text": "別的"}),
                          409, "idempotency_conflict")
        for text in ("", "a" * 1001, "壞\x00"):
            self.assert_error(a.call("POST", "/play/v1/support/messages",
                                     {"client_message_id": str(uuid.uuid4()), "text": text}), 422, "invalid_message")

    def test_support_that_fails_says_failed(self):
        self.support = EchoSupport()
        self.support.fail = True
        self.start()
        a = self.login("1001")
        message_id = a.call("POST", "/play/v1/support/messages",
                            {"client_message_id": str(uuid.uuid4()), "text": "你好"})[3]["message"]["id"]
        _, _, events = self.events(a, f"/play/v1/support/messages/{message_id}/events")
        self.assertEqual([e["event"] for e in events], ["failed"])
        self.assertEqual(events[0]["data"]["error"]["code"], "support_unavailable")
        item = a.call("GET", "/play/v1/support/messages")[3]["items"][0]
        self.assertEqual((item["status"], item["reply"], item["error"]["code"]), ("failed", None, "support_unavailable"))

    def test_support_is_not_limited_by_default_and_never_by_the_turn_count(self):
        """RFC §5: right after a turn and many times over: no turn quota applies; with the limits on, support and
        turns are counted apart."""
        self.support = EchoSupport()
        self.start(rate_limits=RateLimits(enabled=True, turns_per_minute=1, support_per_minute=3))
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.assert_error(self.act(a, "#look 再看看"), 429, "rate_limited_minute")
        for i in range(3):
            status, got, _, body = a.call("POST", "/play/v1/support/messages",
                                          {"client_message_id": str(uuid.uuid4()), "text": f"第 {i} 則"})
            self.assertEqual(status, 202)
            self.assertEqual(header(got, "ratelimit-remaining"), str(2 - i))
            self.wait_message(a, body["message"]["id"])
        self.assert_error(a.call("POST", "/play/v1/support/messages",
                                 {"client_message_id": str(uuid.uuid4()), "text": "再一則"}), 429,
                          "rate_limited_minute")

    def test_support_unlimited_without_rate_limits(self):
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        for i in range(12):
            status, _, _, body = a.call("POST", "/play/v1/support/messages",
                                        {"client_message_id": str(uuid.uuid4()), "text": f"第 {i} 則"})
            self.assertEqual(status, 202)
            self.wait_message(a, body["message"]["id"])


# --------------------------------------------------------------------------- rate limits (only when enabled)


class RateLimitTests(PlayCase):
    play_overrides = {"rate_limits": RateLimits(enabled=True)}

    def test_a_turn_carries_the_rate_limit_headers(self):
        """RFC §5 (limits on): 202 with Location and RateLimit-*; /session has limits."""
        self.start()
        a = self.player("1001", "阿石")
        status, got, _, body = self.act(a, "#look 看看")
        self.assertEqual(status, 202)
        self.assertTrue(header(got, "location"))
        self.assertEqual((header(got, "ratelimit-limit"), header(got, "ratelimit-remaining"),
                          header(got, "ratelimit-reset")), ("6", "5", "60"))
        limits = a.call("GET", "/play/v1/session")[3]["session"]["limits"]
        self.assertEqual((limits["turns_per_day"], limits["turns_remaining_today"]), (200, 199))

    def test_the_seventh_turn_of_a_minute_is_rate_limited_minute_until_the_window_passes(self):
        self.start()
        a = self.player("1001", "阿石")
        for i in range(6):
            self.clock[0] += 1
            self.play_turn(a, f"#look 看看 {i}")
        error = self.assert_error(self.act(a, "#look 第七次"), 429, "rate_limited_minute")
        self.assertEqual(error["retry_after"], 55)               # the first of the six leaves the window in 55 s
        self.clock[0] += 55
        self.assertEqual(self.act(a, "#look 第七次")[0], 202)

    def test_the_daily_count_is_rate_limited_daily_until_the_reset_and_survives_a_restart(self):
        self.start(rate_limits=RateLimits(enabled=True, turns_per_day=3, turns_per_minute=100))
        a = self.player("1001", "阿石")
        for i in range(3):
            self.play_turn(a, f"#look 看看 {i}")
        error = self.assert_error(self.act(a, "#look 第四次"), 429, "rate_limited_daily")
        self.assertEqual(error["retry_after"], 16 * 3600)        # T0 is 08:00 UTC
        self.restart(rate_limits=RateLimits(enabled=True, turns_per_day=3, turns_per_minute=100))
        self.assert_error(self.act(a, "#look 第四次"), 429, "rate_limited_daily")
        self.clock[0] += 16 * 3600
        a = self.login("1001")
        self.assertEqual(self.act(a, "#look 隔天")[0], 202)

    def test_the_daily_reset_follows_the_configured_time_zone(self):
        try:
            from zoneinfo import ZoneInfo
            ZoneInfo("Asia/Taipei")
        except Exception:                         # noqa: BLE001 - no time zone database here (Windows without tzdata)
            self.skipTest("this system has no time zone database")
        self.start(rate_limits=RateLimits(enabled=True, turns_per_day=1, daily_reset_timezone="Asia/Taipei"))
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        error = self.assert_error(self.act(a, "#look 再看"), 429, "rate_limited_daily")
        self.assertEqual(error["retry_after"], 8 * 3600)          # 16:00 in Taipei: 8 hours to midnight

    def test_refused_requests_take_nothing(self):
        """RFC §5 (limits on): a 422, a 409 or a 429 takes no quota."""
        self.start(rate_limits=RateLimits(enabled=True, turns_per_minute=2))
        a = self.player("1001", "阿石")
        self.assert_error(self.act(a, ""), 422, "invalid_action")
        started, release = self.model.hold("#bell")
        cid = str(uuid.uuid4())
        first = self.act(a, "#bell 敲鐘", cid)
        self.assertEqual(header(first[1], "ratelimit-remaining"), "1")
        self.assertTrue(started.wait(60))
        self.assert_error(self.act(a, "#look 看看"), 409, "turn_in_progress")
        self.assertEqual(header(self.act(a, "#bell 敲鐘", cid)[1], "ratelimit-remaining"), "1")      # sent again
        release.set()
        self.wait_turn(a, first[3]["turn"]["id"])
        self.assertEqual(self.act(a, "#look 看看")[0], 202)
        self.assertEqual(self.service.turn_minute.remaining(a.player_id, self.now()), 0)

    def test_voided_turns_give_their_quota_back_but_a_running_cancel_does_not(self):
        """RFC §5 (limits on): a void not of the player's doing (rule_violation, timeouts, revalidation, restart) and
        a cancel while queued give the quota back; a cancel while running does not."""
        self.start(rate_limits=RateLimits(enabled=True, turns_per_minute=6))
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.play_turn(a, "#bad 讓潮鐘響")                          # rule_violation
        self.assertEqual(self.service.turn_minute.remaining(a.player_id, self.now()), 6)
        self.assertEqual(self.service.daily.count(a.player_id, "turns", self.now()), 0)
        started, release = self.model.hold("#bell")
        a_turn = self.act(a, "#bell 敲鐘")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        b_turn = self.act(b, "#look 看看")[3]["turn"]["id"]
        b.call("DELETE", f"/play/v1/turns/{b_turn}")              # queued: given back
        self.assertEqual(self.service.turn_minute.remaining(b.player_id, self.now()), 6)
        a.call("DELETE", f"/play/v1/turns/{a_turn}")              # running: kept
        release.set()
        self.wait_turn(a, a_turn)
        self.assertEqual(self.service.turn_minute.remaining(a.player_id, self.now()), 5)
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        self.act(b, "#look 看看")
        self.assertTrue(started.wait(60))
        self.restart(rate_limits=RateLimits(enabled=True, turns_per_minute=6))   # server_restarted: the day's count
        self.assertEqual(self.service.daily.count(b.player_id, "turns", self.now()), 0)

    def test_reads_and_character_creation_are_limited(self):
        self.start(rate_limits=RateLimits(enabled=True, reads_per_minute=3, characters_per_hour=1))
        a = self.login("1001")                              # its GET /session is one read
        for _ in range(2):
            self.assertEqual(a.call("GET", "/play/v1/world")[0], 200)
        self.assert_error(a.call("GET", "/play/v1/world"), 429, "rate_limited")
        self.assert_error(a.call("GET", "/play/v1/world"), 429, "rate_limited")     # a refused read takes nothing
        self.clock[0] += 61
        self.assertEqual(a.call("POST", "/play/v1/character", {"name": "阿石"})[0], 201)
        self.service.reset_character(a.player_id)
        self.assert_error(a.call("POST", "/play/v1/character", {"name": "阿石"}), 429, "rate_limited")

    def test_a_wait_on_a_slow_turn_does_not_use_the_reads_up(self):
        """A turn held for a second: its wait reads it a few times and backs off, so the minute's reads are nowhere
        near used up (a slow disk on Windows does what the hold does here)."""
        self.start(rate_limits=RateLimits(enabled=True, reads_per_minute=12))
        a = self.player("1001", "阿石")                         # its GET /session is one read
        started, release = self.model.hold("#look")
        self.addCleanup(release.set)
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        box: dict = {}

        def waiting():
            try:
                box["turn"] = self.wait_turn(a, turn_id)
            except BaseException as failure:         # noqa: BLE001 - read again in the test's own thread
                box["error"] = failure
        wait = threading.Thread(target=waiting, daemon=True)
        wait.start()
        time.sleep(1.0)                                     # (what the polling of before used to wait on: 33 reads)
        release.set()
        wait.join(15)
        self.assertFalse(wait.is_alive())
        if "error" in box:
            raise box["error"]
        self.assertEqual(box["turn"]["status"], "committed")
        self.assertGreater(self.service.reads.remaining(a.player_id, self.now()), 0)

    def test_a_wait_told_to_come_later_does_and_then_has_its_answer(self):
        """The reads of the minute are gone: the wait reads no earlier than the server said, and goes on from there. (The time it
        waits is the server's own here, which nothing else moves.)"""
        self.start(rate_limits=RateLimits(enabled=True, reads_per_minute=3))
        a = self.player("1001", "阿石")
        turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(self.wait_for_end(turn_id))
        while a.call("GET", f"/play/v1/turns/{turn_id}")[0] == 200:
            pass
        slept, began = [], self.clock[0]

        def sleep(seconds):
            slept.append(seconds)
            self.clock[0] += seconds
        clock = SimpleNamespace(monotonic=lambda: self.clock[0], sleep=sleep, time=time.time)
        with unittest.mock.patch.object(sys.modules[PlayCase.__module__], "time", clock):
            self.assertEqual(self.wait_turn(a, turn_id, timeout=120)["status"], "committed")
        self.assertEqual(len(slept), 1)
        self.assertGreater(self.clock[0] - began, 1)
        with unittest.mock.patch.object(sys.modules[PlayCase.__module__], "time", clock), \
                self.assertRaisesRegex(AssertionError, "429 rate_limited"):
            while True:
                self.wait_turn(a, turn_id, timeout=0.5)

    def wait_for_end(self, turn_id: str) -> bool:
        """By the server's own record, not a read of the player's."""
        deadline = time.monotonic() + 15
        while time.monotonic() < deadline:
            with self.service.lock:
                if self.service.turn_index[turn_id].status in ("committed", "voided"):
                    return True
            time.sleep(0.02)
        return False

    def test_a_wait_on_a_slow_message_does_not_use_the_reads_up(self):
        """As for a turn: support that takes a second to answer is waited for with a pause that grows, not a read
        for every 30 ms of it."""
        self.support = EchoSupport()
        self.support.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.support.hold[1].set)
        self.start(rate_limits=RateLimits(enabled=True, reads_per_minute=12))
        a = self.login("1001")                             # its GET /session is one read
        message_id = a.call("POST", "/play/v1/support/messages",
                            {"client_message_id": str(uuid.uuid4()), "text": "你好"})[3]["message"]["id"]
        self.assertTrue(self.support.hold[0].wait(10))
        box: dict = {}

        def waiting():
            try:
                box["message"] = self.wait_message(a, message_id)
            except BaseException as failure:         # noqa: BLE001 - read again in the test's own thread
                box["error"] = failure
        wait = threading.Thread(target=waiting, daemon=True)
        wait.start()
        time.sleep(1.0)
        self.support.hold[1].set()
        wait.join(15)
        self.assertFalse(wait.is_alive())
        if "error" in box:
            raise box["error"]
        self.assertEqual(box["message"]["status"], "answered")
        self.assertGreater(self.service.reads.remaining(a.player_id, self.now()), 0)

    def test_failed_credentials_from_one_address_are_rate_limited_auth(self):
        self.start(rate_limits=RateLimits(enabled=True, auth_failures_per_minute=3))
        for _ in range(3):
            self.assert_error(self.call("GET", "/play/v1/me", cookie="__Host-seed_play=nope",
                                        headers={"X-Forwarded-For": "203.0.113.5"}), 401, "unauthenticated")
        error = self.assert_error(self.call("GET", "/play/v1/me", cookie="__Host-seed_play=nope",
                                            headers={"X-Forwarded-For": "203.0.113.5"}), 429, "rate_limited_auth")
        self.assertEqual(error["retry_after"], 60)
        self.assert_error(self.call("GET", "/play/v1/me", cookie="__Host-seed_play=nope",
                                    headers={"X-Forwarded-For": "203.0.113.6"}), 401, "unauthenticated")


# --------------------------------------------------------------------------- the world clock and retention


class ClockAndRetentionTests(PlayCase):
    def test_the_server_moves_the_world_clock(self):
        self.start(world_clock_seconds=60, world_clock_minutes=5)
        minute, version = self.service.world.layer.minute, self.service.world.layer.version
        self.service.tick()
        self.assertEqual(self.service.world.layer.minute, minute)
        self.clock[0] += 125
        self.service.tick()
        self.assertEqual(self.service.world.layer.minute, minute + 10)
        self.assertEqual(self.service.world.layer.version, version + 1)

    def test_the_background_ticker_moves_the_clock_by_itself(self):
        settings = self.settings(world_clock_seconds=0.2, world_clock_minutes=1)
        server, app, _ = start(settings, log=io.StringIO(),
                               play={"discord": self.discord, "models": self.model, "background": True})
        self.addCleanup(lambda: (server.server_close(), app.close()))
        minute = app.play.world.layer.minute
        deadline = time.monotonic() + 5
        while app.play.world.layer.minute == minute and time.monotonic() < deadline:
            time.sleep(0.05)
        self.assertGreater(app.play.world.layer.minute, minute)

    def test_actions_and_support_past_thirty_days_are_forgotten(self):
        """RFC §5: support conversations and actions older than 30 days are gone; the player layer's dialogue keeps
        only the actions within the period; committed state stays."""
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        old = [self.play_turn(a, "#lit 我點亮燈籠，這是很久以前的事"), self.play_turn(a, "#look 很久以前四處看看")]
        self.assertEqual([t["status"] for t in old], ["committed", "committed"])
        a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "很久以前的問題"})
        time.sleep(0.3)
        self.clock[0] += 31 * DAY
        a = self.login("1001")
        recent = self.play_turn(a, "#look 最近看看")
        self.service.sweep_retention()
        files = b"".join(p.read_bytes() for p in (self.base / "data" / "play").rglob("*.json"))
        for gone in ("很久以前", "這是很久以前的事"):
            self.assertNotIn(gone.encode(), files)
        for turn in old:
            self.assertNotIn(turn["id"], self.service.turn_index)
        self.assertEqual(a.call("GET", "/play/v1/support/messages")[3]["items"], [])
        history = self.service.world.players[a.player_id].history
        self.assertEqual([m["content"] for m in history if m["role"] == "user"], ["#look 最近看看"])
        me = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertEqual((me["state_version"], me["flags"]), (3, [{"id": "lantern_lit", "zone": "zone-a"}]))
        self.assertEqual(a.call("GET", f"/play/v1/turns/{recent['id']}")[3]["turn"]["action"], "#look 最近看看")

    def test_an_operator_deletes_a_players_actions_at_their_request(self):
        """RFC §5: deleted at the player's request by the operator: the actions go, the committed state stays."""
        self.start()
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#lit 我點亮燈籠")
        self.service.delete_actions(a.player_id)
        # the record goes whole: a turn the API answers for never lacks its result
        self.assert_error(a.call("GET", f"/play/v1/turns/{turn['id']}"), 404, "turn_not_found")
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])
        self.assertEqual(self.service.world.players[a.player_id].history, [])
        files = b"".join(p.read_bytes() for p in (self.base / "data" / "play").rglob("*.json"))
        self.assertNotIn("我點亮燈籠".encode(), files)
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["flags"], [{"id": "lantern_lit", "zone": "zone-a"}])
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        self.service.sweep_retention()                     # a later sweep keeps what came after the deletion
        self.assertEqual(len(self.service.world.players[a.player_id].history), 2)


# --------------------------------------------------------------------------- settings and secrets


class SettingsAndSecretTests(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-play-settings-")))
        self.addCleanup(shutil.rmtree, self.base, True)

    def test_the_play_object_is_read_strictly_and_never_holds_a_secret(self):
        config = self.base / "server.json"
        config.write_text(json.dumps({"play": {"enabled": True, "max_body_bytes": 4096,
                                               "rate_limits": {"enabled": True, "turns_per_minute": 3},
                                               "auth": {"discord_client_id": "1", "discord_guild_id": "2",
                                                        "redirect_uri": REDIRECT, "post_login_path": "/play/"},
                                               "support": {"display_name": "小幫手"},
                                               "reserved_names": ["Fenwick"], "trusted_proxies": ["127.0.0.1"],
                                               "name_guard_window": 50}}),
                          encoding="utf-8")
        play = read_config(config)["play"]
        self.assertEqual((play.name_guard_window, PlaySettings().name_guard_window), (50, None))      # read, and without effect
        self.assertEqual((play.enabled, play.max_body_bytes, play.rate_limits.turns_per_minute,
                          play.rate_limits.turns_per_day, play.auth.post_login_path, play.reserved_names),
                         (True, 4096, 3, 200, "/play/", ("Fenwick",)))
        self.assertEqual(play.support.display_name, "小幫手")
        self.assertEqual(PlaySupport().display_name, "客服")
        for bad, why in (({"play": {"client_secret": "x"}}, "is a secret"),
                         ({"play": {"auth": {"discord_bot_token": "x"}}}, "is a secret"),
                         ({"play": {"nope": 1}}, "unknown configuration key"),
                         ({"play": {"enabled": "yes"}}, "wrong type"),
                         ({"play": {"max_streams": True}}, "wrong type"),
                         ({"play": {"rate_limits": {"turns": 1}}}, "unknown configuration key")):
            with self.subTest(bad):
                config.write_text(json.dumps(bad), encoding="utf-8")
                with self.assertRaises(ValueError) as caught:
                    read_config(config)
                self.assertIn(why, str(caught.exception))
                self.assertNotIn('"x"', str(caught.exception))

    def test_play_settings_are_checked(self):
        good = PlaySettings(enabled=True, auth=PlayAuth("1", "2", REDIRECT, "/"))
        self.assertIs(good.check(), good)
        self.assertEqual(PlaySettings(enabled=True, auth=PlayAuth("1", "2", "http://127.0.0.1:8080/cb", "/")).check()
                         .auth.redirect_uri, "http://127.0.0.1:8080/cb")
        for change, why in (({"auth": PlayAuth(None, "2", REDIRECT, "/")}, "discord_client_id"),
                            ({"auth": PlayAuth("1", "2", "http://play.test/cb", "/")}, "redirect_uri"),
                            ({"auth": PlayAuth("1", "2", REDIRECT, "//evil.test")}, "post_login_path"),
                            ({"auth": PlayAuth("1", "2", REDIRECT, "/?x=1")}, "post_login_path"),
                            ({"max_streams": 0}, "max_streams"), ({"turn_timeout_seconds": 0}, "turn_timeout"),
                            ({"trusted_proxies": ("proxy",)}, "trusted_proxies"),
                            ({"session_idle_seconds": 10 ** 7}, "session_idle"),
                            ({"support": PlaySupport(display_name="")}, "display_name"),
                            ({"support": PlaySupport(display_name="   ")}, "display_name"),
                            ({"support": PlaySupport(display_name="字" * 25)}, "display_name"),
                            ({"rate_limits": RateLimits(daily_reset_timezone="Nowhere/City")}, "time zone")):
            with self.subTest(change):
                with self.assertRaises(ValueError) as caught:
                    replace(good, **change).check()
                self.assertIn(why, str(caught.exception))

    def test_redirects_and_origins_need_a_plain_authority(self):
        for authority in ("@site", ":pw@site", "site:0", "site:65536", "site\\name", "si\u0001te", "site:"):
            with self.subTest(authority), self.assertRaises(ValueError):
                PlaySettings(enabled=True, auth=PlayAuth("1", "2", f"https://{authority}/cb", "/")).check()
            with self.subTest(origin=authority), self.assertRaises(ValueError):
                Settings(root=Path("."), data=Path("data"), allowed_origins=(f"https://{authority}",)).check()
        for extra in ("/cb", "?q", "#", "?"):
            with self.subTest(extra), self.assertRaises(ValueError):
                Settings(root=Path("."), data=Path("data"), allowed_origins=("https://site" + extra,)).check()
        Settings(root=Path("."), data=Path("data"), allowed_origins=("https://[::1]:443", "http://localhost")).check()
        PlaySettings(enabled=True, auth=PlayAuth("1", "2", "https://site:443/cb?from=web", "/")).check()

    def test_a_loopback_http_redirect_uri_is_on_the_loopback_alone(self):
        """http:// is allowed for a redirect_uri on the loopback alone: 127.0.0.1, localhost or [::1], whatever the
        case, with a port and a path. Who is before the host is not it: http://localhost:pass@evil.example is
        evil.example (urlsplit, not the start of the string, says so); a dot after localhost, a backslash, another
        address of the loopback range and a host with the loopback name in it are no."""
        for uri in ("http://127.0.0.1/cb", "http://127.0.0.1:8080/cb", "http://LOCALHOST:8080/cb",
                    "http://localhost/cb", "http://[::1]:8080/cb", "http://[::1]/cb"):
            with self.subTest(uri=uri):
                self.assertEqual(PlaySettings(enabled=True, auth=PlayAuth("1", "2", uri, "/")).check().auth.redirect_uri,
                                 uri)
        for uri in ("http://localhost:pass@evil.example/cb", "http://localhost@evil.example/cb",
                    "http://127.0.0.1@evil.example/cb", "http://user@127.0.0.1/cb", "http://evil.example/cb",
                    "http://127.0.0.1.evil.example/cb", "http://localhost./cb", "http://localhost\\@evil.example/cb",
                    "http://localhost\\evil/cb", "http://127.0.0.1\\evil/cb", "http://[::1]@evil.example/cb",
                    "http://127.0.0.2/cb", "http://127.0.0.1:8080\\evil/cb"):
            with self.subTest(uri=uri):
                with self.assertRaises(ValueError):
                    PlaySettings(enabled=True, auth=PlayAuth("1", "2", uri, "/")).check()

    def test_the_discord_secrets_come_from_the_environment_or_private_files(self):
        from theseed.fs import SaveRoot
        with SaveRoot.open(self.base / "data", create=True) as data:
            with self.assertRaises(SecretsMissing) as caught:
                load_secrets(data, environ={})
            self.assertIn("SEED_DISCORD_CLIENT_SECRET", str(caught.exception))
            self.assertIn("SEED_DISCORD_BOT_TOKEN", str(caught.exception))
            self.assertEqual(load_secrets(data, environ={"SEED_DISCORD_CLIENT_SECRET": "client-secret-1",
                                                         "SEED_DISCORD_BOT_TOKEN": "bot-token-123"}),
                             ("client-secret-1", "bot-token-123"))
            data.publish("secrets/discord_client_secret", b"file-secret-1")
            data.publish("secrets/discord_bot_token", b"file-token-12")
            self.assertEqual(load_secrets(data, environ={}), ("file-secret-1", "file-token-12"))
        discord = HttpDiscord("1", "2", "client-secret-1", "bot-token-123")
        self.assertNotIn("secret", repr(discord))
        self.assertNotIn("bot-token", repr(discord))
        url = discord.authorize_url(state="s", code_challenge="c", redirect_uri=REDIRECT)
        self.assertNotIn("client-secret", url)
        self.assertIn("scope=identify", url)
        self.assertIn("code_challenge_method=S256", url)
        self.assertNotIn("prompt=", url)                   # Discord's own default: the consent screen when needed

    def test_every_request_to_discord_carries_the_user_agent_discord_asks_for(self):
        """Discord refuses an API request without a User-Agent of the form `DiscordBot (url, version)` (Python's
        default is answered with 403 in front of the API), which ended every real sign-in as `unavailable`."""
        discord = HttpDiscord("1", "2", "client-secret-1", "bot-token-123")
        sent = []

        class Answer:
            status = 200
            def __init__(self, body): self.body = body
            def read(self, n): return self.body
            def __enter__(self): return self
            def __exit__(self, *a): return False

        def fake_open(request, timeout=None):
            sent.append(request)
            if request.full_url.endswith("/oauth2/token"):
                return Answer(b'{"access_token": "abcdefghijklmnop"}')
            if request.full_url.endswith("/users/@me"):
                return Answer(b'{"id": "123456789012345678"}')
            return Answer(b'{"nick": "x", "user": {"username": "x"}}')

        discord._opener.open = fake_open
        discord.exchange_code("code", "verifier", REDIRECT)
        discord.current_user("abcdefghijklmnop")
        discord.guild_member("123456789012345678")
        self.assertEqual(len(sent), 3)
        for request in sent:
            agent = request.get_header("User-agent")
            self.assertIsNotNone(agent)
            self.assertRegex(agent, r"^DiscordBot \(https://[^,]+, [0-9.]+\)$")

    def test_a_server_with_play_on_and_no_secrets_does_not_start_and_says_where_to_put_them(self):
        settings = Settings(root=PACK, data=self.base / "data", checkout=REPO, port=0, allowed_origins=(ORIGIN,),
                            play=PlaySettings(enabled=True, auth=PlayAuth("1", "2", REDIRECT, "/"))).check()
        with unittest.mock.patch.dict(os.environ):
            for name in [k for k in os.environ if k.startswith("SEED_DISCORD_")]:
                del os.environ[name]
            with self.assertRaises(SecretsMissing) as caught:
                start(settings, log=io.StringIO())
        self.assertIn("SEED_DISCORD_BOT_TOKEN", str(caught.exception))




class ExclusiveRevalidationTests(PlayCase):
    """RFC-0004 §5, RFC-0003 §5: while A's turn runs, B establishes a world flag that excludes the one A's turn would
    establish: revalidation_failed, A's state unchanged (flags are monotonic: there is no withdrawal to make a flag
    fail)."""

    def setUp(self):
        super().setUp()
        self.pack = self.base / "pack"
        shutil.copytree(PACK, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        quest = self.pack / "zones" / "zone-b" / "quests" / "quest-tide.md"
        old = '  tide_bell_tolled:\n    scope: "world"\n    requires_flags: []\n'
        text = quest.read_text(encoding="utf-8")
        self.assertIn(old, text)
        quest.write_text(text.replace(old, old + '    excludes_flags: ["zone-a/relic_found"]\n'), encoding="utf-8")

    def settings(self, **play):
        return replace(super().settings(**play), root=self.pack)

    def test_a_turn_whose_flag_another_player_excluded_meanwhile_is_revalidation_failed(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", zone="zone-b")
        self.model.scripts["#tidebell"] = (plan("敲響潮時石旁的潮鐘", [], ["tide_bell_tolled"]),
                                           scene("潮鐘響了一聲，海面像被誰撫平了一瞬。"))
        before = a.call("GET", "/play/v1/me")[3]["me"]
        started, release = self.model.hold("#relic")
        self.addCleanup(release.set)
        a_turn = self.act(a, "#relic 找銅盤")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        self.assertEqual(self.play_turn(b, "#tidebell 敲潮鐘")["status"], "committed")
        release.set()
        done = self.wait_turn(a, a_turn)
        self.assertEqual((done["status"], done["error"]["code"]), ("voided", "revalidation_failed"))
        after = a.call("GET", "/play/v1/me")[3]["me"]
        self.assertIsNotNone(after["opening"])                    # a voided first turn leaves the zone's opening
        self.assertEqual(after, before)
        self.assertEqual(self.service.world.layer.shared_flags, set())

if __name__ == "__main__":
    unittest.main()
