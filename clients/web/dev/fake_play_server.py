#!/usr/bin/env python3
"""A fake /play/v1 server (RFC-0004) for trying the web client on your own machine. Python standard library only.

    python3 clients/web/dev/fake_play_server.py            # then open http://127.0.0.1:8780/

It serves the client's static files and a small in-memory imitation of the player API: a pretend Discord login page
(pick a player, or one of the four failure codes), character creation with the server's name rules, turns with a
simulated queue, SSE narration with ids and Last-Event-ID replay, suggested actions, cancel, announcements, world
summary, the support desk, and the /play v1 additions: `/me.opening` (first time in a zone), `/me.travel` and
`POST /play/v1/travel` (travel between zones, over four demo zones of which one is not open). Everything is forgotten when it stops. It is a development aid, not the real server: it does no real
OAuth, the session cookie is not Secure (plain http on localhost), and it binds to 127.0.0.1 by default.

Words in an action steer the outcome so each path can be seen in the client:
  作廢 / void      → voided, rule_violation        逾時 / timeout   → voided, turn_timeout
  重啟 / restart   → voided, server_restarted      忙碌 / busy      → voided, model_unavailable
  斷線 / drop      → the stream is cut once after the first narration segment (the client reconnects)
  打聽 / ask       → gain a personal flag          無建議 / nosuggest → the turn comes with no suggestions
  未知 / unknown   → commit_unknown while the world is "opened again" (new turns, travel and characters get
                     503 server_busy meanwhile), then committed; with 失敗 / fail as well, voided (internal)
  很慢 / slow      → written for 50 seconds instead of 2
  沒確認 / unconfirmed → committed, and told that a step of it does not count yet (`play.check_flags`)
  更正 / correct   → the same commit_unknown, then voided (internal) while the world actually holds the turn;
                      a few seconds later the world is "opened again" and the turn is corrected to committed
A support message with 失敗 / fail in it gets no reply (failed), as when the support model does not answer.

With --consent, the fake asks for consent to data collection as seed-server does with `play.consent` on (RFC-0004
§2.18): `/me.consent` and `PUT /play/v1/me/consent` (`{"collect": bool}`, CSRF); without it there is no `consent` and
the route is a 404. `POST /__dev/world {"consent_version": n}` (with --dev-controls) changes the notice's version, so
the client asks again.

Shapes follow seed-server's /play (feat/play-api): the turn stream's event ids are fixed by what each event is
(queued 1000 − position, where seed-server counts from 1; started 1001, commit_unknown 1002, voided 1003, narration from 1003, committed after the
last segment; a turn voided and then corrected sends corrected 1004 and its narration from 1005) and a first
connection gets the state now; `GET /turns` gives `next` (the `before` of the next page, or null); one support
message waits for its reply at a time (409 message_in_progress).

And what RFC-0004 §2.15 to §2.17 say for scene clients: a turn says its `client_turn_id` and, once committed, its `passages`;
`GET /npcs` lists who spoke to the player in the zone they are in; `/world` says that zone's own hour and weather
(`here`); `/session`, `/me` and the 201 of a character made say the `view`, and a request naming another one
(X-Seed-View) is 409 view_changed, and every answer after that comparison says X-Seed-View-Checked: 1; a sign-in may end on a page given with --return-path (`auth/login?return_to=`).

With --linger SECONDS the model call of a turn that was cancelled goes on for that long, as a real one does until the
model answers: with two of them a new turn of the player is 503 server_busy (`last_turn`) until one is over.

Development controls, only with --dev-controls on the command line (no session, no CSRF; for a developer's local
run of this fake, which binds to a loopback address by default):
  POST /__dev/world {"paused": true|false, "reopening": true|false, "consent_version": n}
    paused    → turns, travel and character creation answer 503 world_paused (as after `seed-server play admin pause`)
    reopening → turns, travel and character creation answer 503 server_busy (the world is being opened again)
    consent_version → the version of the consent notice (with --consent): an earlier answer is asked again
Without the flag the path is a 404 like any other.
"""

from __future__ import annotations

import argparse
import bisect
import hashlib
import json
import math
import re
import secrets
import threading
import time
import unicodedata
from collections import deque
from datetime import datetime, timezone
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from urllib.parse import parse_qs, quote, urlsplit

WEB_ROOT = Path(__file__).resolve().parent.parent
STATIC = {"/": "index.html", "/index.html": "index.html", "/styles.css": "styles.css"}
CONTENT_TYPES = {".html": "text/html; charset=utf-8", ".css": "text/css; charset=utf-8",
                 ".js": "text/javascript; charset=utf-8"}
CSP = ("default-src 'none'; script-src 'self'; style-src 'self'; img-src 'self'; connect-src 'self'; "
       "form-action 'self'; base-uri 'none'; frame-ancestors 'none'")
SESSION_COOKIE = "seed_play_dev"          # the real server uses __Host-seed_play (needs https)
OAUTH_COOKIE = "seed_play_oauth_dev"
MAX_BODY = 8192
BUILTIN_RESERVED = ["GM", "Admin", "System"]
SUPPORT_NAME = "客服"
CONSENT_QUESTION = "可以用你的遊戲資料改善本機測試伺服器嗎？"
CONSENT_NOTICE = ("（本機測試用的假說明，什麼都不會保存。）\n"
                  "保存什麼：你送出的行動、得到的敘事與客服對話。\n"
                  "用途：整理成改善這個世界的資料。\n"
                  "只有你明確同意才蒐集；不同意或沒有回答都不蒐集，也不影響遊玩。\n"
                  "刪除：向客服或營運者提出。")
NPC_NAMES = ["老樂師", "守門人", "Mira"]
# Demo zones in world-pack order. The first is where everyone starts; zone-003 is not open, so travel skips
# it. Everything here is made up for the fake: it stands for no world pack.
ZONES = {
    "zone-001": {"name": "起始廣場", "open": True,
                 "intro": "石板廣場的中央有一座鐘樓，晨霧剛從屋簷間散去。\n\n攤販正在擺開貨架，守門人靠在北門邊打著呵欠。"
                          "廣場北側的告示牌寫著通往各區的路線。",
                 "quests": ["熟悉這個世界", "找到會吹笛子的人"],
                 "suggestions": ["看看四周", "向守門人打聽消息", "到鐘樓下走走"]},
    "zone-002": {"name": "北門外的小徑", "open": True,
                 "intro": "出了北門，小徑沿著溪流往山腳延伸。路邊的草叢裡偶爾有東西竄過。",
                 "quests": ["沿著溪流找到水車小屋"],
                 "suggestions": ["沿著溪流往上走", "蹲下來看看草叢", "回頭望向城牆"]},
    "zone-003": {"name": "崩落的石橋", "open": False, "intro": "", "quests": [], "suggestions": []},
    "zone-004": {"name": "霧中的高塔", "open": True,
                 "intro": "濃霧裡只看得見高塔的輪廓。塔門半掩，門縫裡透出一點火光。",
                 "quests": ["登上高塔的第一層", "查明火光的來源"],
                 "suggestions": ["推開塔門", "繞著高塔走一圈", "喊一聲有沒有人"]},
}
ZONE_ORDER = sorted(ZONES)
START_ZONE = ZONE_ORDER[0]
PERIODS = ["dawn", "morning", "noon", "afternoon", "dusk", "evening", "night"]
WEATHERS = ["clear", "cloudy", "drizzle", "fog", "rain"]
PLAYERS = {"user-a": ("100000000000000001", "Aria"), "user-b": ("100000000000000002", "阿樹")}
LOGIN_FAILURES = {"denied", "state_invalid", "not_member", "unavailable"}
QUEUE_IDS, STARTED_ID, UNKNOWN_ID, END_ID = 1000, 1001, 1002, 1003   # seed-server's turn event ids
CORRECTED_ID = 1004                                # `corrected`: past the voided a stream may have sent
WORLD_REOPENING = "世界正在重新開啟，請稍後再試。"
COMMIT_UNKNOWN = {"code": "commit_unknown", "message": "提交狀態未知：伺服器正在重新讀取世界存檔，確認後會更新這個回合。"}
UNCONFIRMED = {"code": "step_unconfirmed", "message": "這一步還沒算數，請再做一次。"}
CORRECTED = {"code": "corrected", "message": "這個回合先前顯示為作廢，伺服器確認世界已經寫入，現在改為已提交。"}
UNKNOWN_WORDS = ("未知", "unknown")
CORRECT_WORDS = ("更正", "correct")
SLOW_WORDS = ("很慢", "slow")
#: seed-server's words, as they are there: a client tells this refusal from the others by them
LAST_TURN = "你上一個回合的模型呼叫還沒結束，請稍後再送。"
FAIL_WORDS = ("失敗", "fail")
VOID_WORDS = [(("作廢", "void"), "rule_violation", "這個行動的結果不符合世界規則。"),
              (("逾時", "timeout"), "turn_timeout", "處理逾時。"),
              (("重啟", "restart"), "server_restarted", "伺服器重新啟動。"),
              (("忙碌", "busy"), "model_unavailable", "世界暫時無法回應。")]
# The character-name rule of seed-server's play_names.py, copied (this file must not depend on the server package): a
# fixed table of code point ranges, never the runtime's Unicode data, so every Python version decides the same.
NAME_SEPARATORS = {" ", "·", "・", "-"}
NAME_LETTER_RANGES = (
    (0x0030, 0x0039), (0x0041, 0x005A), (0x0061, 0x007A), (0x00C0, 0x00D6), (0x00D8, 0x00F6), (0x00F8, 0x00FF),
    (0x0100, 0x017F), (0x0180, 0x024F), (0x1E00, 0x1EFF), (0x3005, 0x3006), (0x3041, 0x3096), (0x309D, 0x309E),
    (0x309F, 0x309F), (0x30A1, 0x30FA), (0x30FC, 0x30FE), (0x30FF, 0x30FF), (0x31F0, 0x31FF), (0x3400, 0x4DBF),
    (0x4E00, 0x9FFF), (0xF900, 0xFA6D), (0xFA70, 0xFAD9), (0xFF10, 0xFF19), (0xFF21, 0xFF3A), (0xFF41, 0xFF5A),
    (0xFF66, 0xFF9D), (0xFF9E, 0xFF9F), (0x20000, 0x2A6DF), (0x2A700, 0x2B739), (0x2B740, 0x2B81D),
    (0x2B820, 0x2CEA1), (0x2CEB0, 0x2EBE0), (0x2EBF0, 0x2EE5D), (0x2F800, 0x2FA1D), (0x30000, 0x3134A),
    (0x31350, 0x323AF),
)
NAME_STARTS = tuple(low for low, _ in NAME_LETTER_RANGES)
NAME_MARKS = {"ﾞ": frozenset("ｳｶｷｸｹｺｻｼｽｾｿﾀﾁﾂﾃﾄﾊﾋﾌﾍﾎﾜｦ"), "ﾟ": frozenset("ﾊﾋﾌﾍﾎ")}      # each only right after one of these


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


# What renders as nothing and is no format character (category Cf): theseed.core.text's table, copied for the same reason.
INVISIBLE_RANGES = (
    (0x0000, 0x0008), (0x000E, 0x001B), (0x007F, 0x0084), (0x0086, 0x009F), (0x034F, 0x034F), (0x115F, 0x1160),
    (0x17B4, 0x17B5), (0x180B, 0x180D), (0x180F, 0x180F), (0x2065, 0x2065), (0x2800, 0x2800), (0x3164, 0x3164),
    (0xFE00, 0xFE0F), (0xFFA0, 0xFFA0), (0xFFF0, 0xFFF8), (0xE0000, 0xE0FFF),
)


def name_key(name: str) -> str:
    """The form two names are the same name in, as seed-server compares them (theseed.core.text.fold_name, copied: the tests
    hold the two together): NFKC, without what nobody sees and without the marks no letter took, case-folded, each run of
    spaces one and none around."""
    seen = "".join(ch for ch in unicodedata.normalize("NFKC", name) if unicodedata.category(ch) not in ("Cf", "Mn", "Me")
                   and not any(low <= ord(ch) <= high for low, high in INVISIBLE_RANGES))
    bare = "".join(ch for ch in seen.casefold() if unicodedata.category(ch) not in ("Mn", "Me"))
    return " ".join(bare.split())


def name_letter(ch: str) -> bool:
    code_point = ord(ch)
    index = bisect.bisect_right(NAME_STARTS, code_point) - 1
    return index >= 0 and code_point <= NAME_LETTER_RANGES[index][1]


def check_name(raw: str, reserved: list[str]) -> tuple[str | None, str | None]:
    """(name, None) when valid, else (None, 'format' | 'reserved'): the server's rule (NFC, strip, 2..24 letters,
    one separator at a time and only between letters, a voiced sound mark only after a letter that takes it, and one
    character with it; reserved names compared by name_key)."""
    name = unicodedata.normalize("NFC", raw).strip()
    if len(name) > 24 or sum(ch not in NAME_MARKS for ch in name) < 2:
        return None, "format"
    prev, prev_sep = "", True
    for ch in name:
        if ch in NAME_SEPARATORS:
            if prev_sep:
                return None, "format"
            prev_sep = True
        elif ch in NAME_MARKS:
            if prev not in NAME_MARKS[ch]:
                return None, "format"
        elif name_letter(ch):
            prev_sep = ch in "Ŀŀ"                          # (compared as `l·`)
        else:
            return None, "format"
        prev = ch
    if prev_sep:
        return None, "format"
    if name_key(name) in {name_key(r) for r in reserved}:
        return None, "reserved"
    return name, None


def finite_number(raw):
    value = float(raw)
    if not math.isfinite(value):
        raise ValueError("not a finite number")
    return value


class Stream:
    """Something with SSE events: a turn or a support message."""

    def __init__(self):
        self.events: list[tuple[int, str, dict]] = []
        self.drop_once = False


def waits(position: int) -> dict:
    """What a queued turn is told (RFC-0004 §2.5): how many are before it, and about how many seconds that is."""
    return {"position": position, **({"starts_in": 20 * position} if position else {})}


class Turn(Stream):
    def __init__(self, tid, seq, player, client_turn_id, action):
        super().__init__()
        self.id, self.seq, self.player = tid, seq, player
        self.client_turn_id, self.action = client_turn_id, action
        self.status, self.position = "queued", None
        self.created_at, self.finished_at = now(), None
        self.narration, self.state, self.error = None, None, None
        self.suggestions: list[str] = []
        self.cancel_requested = False
        self.commit_unknown = False
        self.corrected = False
        self.world_holds = False                    # the world wrote it although the record first said voided
        self.segments: list[str] = []
        self.phantoms = 0
        self.zone = None
        self.lines: list[tuple[str, str]] = []      # (who, what) of the lines at the end of the story, as written there

    def passages(self) -> list[dict]:
        said = "".join(f"\n\n{name}：「{text}」" for name, text in self.lines)
        story = self.narration[:self.narration.index(said)] if said else self.narration
        return [{"kind": "narration", "text": story}, *({"kind": "line", "name": n, "text": t} for n, t in self.lines)]

    def result(self) -> dict:
        """What the `committed` event says."""
        return {"narration": self.narration, "passages": self.passages(), "state": self.state, "suggestions": self.suggestions,
                **({"unconfirmed": dict(UNCONFIRMED)} if any(w in self.action for w in ("沒確認", "unconfirmed")) else {})}

    def public(self, full=True):
        out = {"id": self.id, "client_turn_id": self.client_turn_id, "seq": self.seq, "status": self.status,
               "created_at": self.created_at}
        if self.status == "queued":
            out.update(waits(self.position or 0))
        if self.status == "running" and self.commit_unknown:
            out["commit_unknown"] = dict(COMMIT_UNKNOWN)
        if full:
            out["action"] = self.action
        if self.status == "committed":
            out.update(self.result(), finished_at=self.finished_at)
            if self.corrected:
                out["corrected"] = dict(CORRECTED)
        if self.status == "voided":
            out.update(error=self.error, finished_at=self.finished_at)
        return out


class Message(Stream):
    def __init__(self, mid, player, client_message_id, text):
        super().__init__()
        self.id, self.player, self.client_message_id, self.text = mid, player, client_message_id, text
        self.status, self.reply, self.error, self.at = "pending", None, None, now()

    def public(self):
        return {"id": self.id, "at": self.at, "text": self.text, "status": self.status,
                "reply": self.reply if self.status == "answered" else None,
                "error": self.error if self.status == "failed" else None}


class World:
    def __init__(self, speed=1.0, phantoms=2, support=True, rate_limits=False, ping_seconds=15.0, consent=False,
                 return_paths=(), open_zones=(), linger=0.0):
        self.lock = threading.RLock()
        self.cond = threading.Condition(self.lock)
        self.speed, self.phantoms, self.support, self.rate_limits = speed, phantoms, support, rate_limits
        self.ping_seconds = ping_seconds
        self.linger = linger                          # how long the model call of a cancelled turn goes on
        self.lingers: dict[str, list[float]] = {}     # player_id → until when, each of them
        self.paused = False                           # POST /__dev/world: as `seed-server play admin pause`
        self.reopening = False                        # the world is being opened again (after commit_unknown)
        self.consent = consent                        # asks for consent to data collection (play.consent on)
        self.consent_version = 1
        self.players: dict[str, dict] = {}            # player_id → player
        self.by_discord: dict[str, str] = {}
        self.sessions: dict[str, dict] = {}           # sha256(cookie) → {player_id, csrf}
        self.oauth: dict[str, tuple[float, str]] = {}   # state → (expiry, where the sign-in ends)
        self.return_paths = tuple(return_paths)
        self.open_zones = set(open_zones)             # play.travel.open_zones: everyone can come there, ahead of their own way
        self.turns: dict[str, Turn] = {}
        self.queues: dict[str, list[Turn]] = {z: [] for z in ZONE_ORDER}
        self.messages: dict[str, Message] = {}
        self.streams: dict[str, int] = {}
        self.clock = {"day": 1, "period": PERIODS[1]}
        self.weather = WEATHERS[0]
        self.version = 1
        self.committed = 0
        self.announcements = [
            {"id": "a_1", "at": now(), "kind": "notice", "text": "歡迎來到本機測試伺服器。這裡的一切在關閉後都會消失。"},
            {"id": "a_2", "at": now(), "kind": "world_event", "text": "晨霧從廣場散去，鐘樓敲了七下。"},
        ]

    # time ------------------------------------------------------------------------------------------------
    def nap(self, seconds):
        time.sleep(seconds * self.speed)

    def think(self, turn: Turn, seconds):
        """"The model" writes; the turn stops waiting for it when it is cancelled."""
        with self.cond:
            self.cond.wait_for(lambda: turn.cancel_requested, timeout=seconds * self.speed)

    def emit(self, stream: Stream, event: str, data: dict, eid: int | None = None):
        """Add an event; a turn's ids are fixed by what the event is (seed-server's scheme), a message's count up."""
        with self.cond:
            stream.events.append((len(stream.events) + 1 if eid is None else eid, event, data))
            self.cond.notify_all()

    # turns -----------------------------------------------------------------------------------------------
    def position_of(self, turn: Turn) -> int:
        queue = self.queues[turn.zone]
        return turn.phantoms + (queue.index(turn) if turn in queue else 0)

    def run_turn(self, turn: Turn):
        try:
            while True:
                with self.cond:
                    if turn.status == "voided":
                        return
                    ahead = self.position_of(turn)
                    if ahead != turn.position:
                        turn.position = ahead
                        self.emit(turn, "queued", waits(ahead), QUEUE_IDS - ahead)
                    if ahead == 0:
                        turn.status = "running"
                        self.emit(turn, "started", {}, STARTED_ID)
                        break
                self.nap(1.2)
                with self.cond:
                    if turn.phantoms:
                        turn.phantoms -= 1
            lowered = turn.action.lower()
            slow = any(w in lowered for w in SLOW_WORDS)
            self.think(turn, 50.0 if slow else 2.0)
            with self.cond:
                if turn.cancel_requested and self.linger:
                    self.lingers.setdefault(turn.player, []).append(time.monotonic() + self.linger * self.speed)
            if any(w in lowered for w in CORRECT_WORDS) and not turn.cancel_requested:
                with self.cond:                        # the save could not be judged: open the world again
                    turn.commit_unknown = True
                    self.reopening = True
                    self.emit(turn, "commit_unknown", dict(COMMIT_UNKNOWN), UNKNOWN_ID)
                self.nap(4.0)
                with self.cond:                        # the record is written voided, though the world did write it
                    player = self.players[turn.player]
                    turn.segments = self.narrate(turn, player)
                    turn.narration = "".join(turn.segments)
                    turn.state = self.commit_state(turn, player)
                    turn.suggestions = self.suggest(turn, player)
                    turn.world_holds = True
                    self.void(turn, "internal", "伺服器內部錯誤，回合已作廢，請重新送出。")
                self.nap(3.0)                          # the world is opened again and corrects the record
                with self.cond:
                    if turn.world_holds and turn.status == "voided":
                        player = self.players[turn.player]
                        if player["opening"] == turn.zone:   # the committed turn ends the zone's opening
                            player["opening"] = None
                        turn.status = "committed"
                        turn.corrected = True
                        turn.error = None
                        turn.finished_at = now()
                        turn.events = self.corrected_events(turn)
                    self.reopening = False
                    self.cond.notify_all()
                return
            if any(w in lowered for w in UNKNOWN_WORDS) and not turn.cancel_requested:
                with self.cond:                        # the save could not be judged: open the world again
                    turn.commit_unknown = True
                    self.reopening = True
                    self.emit(turn, "commit_unknown", dict(COMMIT_UNKNOWN), UNKNOWN_ID)
                self.nap(4.0)
                with self.cond:
                    self.reopening = False
                    if any(w in lowered for w in FAIL_WORDS):
                        self.void(turn, "internal", "伺服器內部錯誤，回合已作廢，請重新送出。")
                        return
            with self.cond:
                player = self.players[turn.player]
                if turn.cancel_requested:
                    self.void(turn, "cancelled", "已取消。")
                    return
                for words, code, message in VOID_WORDS:
                    if any(w in lowered for w in words):
                        self.void(turn, code, message)
                        return
                segments = self.narrate(turn, player)
                turn.narration = "".join(segments)
                turn.state = self.commit_state(turn, player)
                turn.suggestions = self.suggest(turn, player)
                turn.status = "committed"
                turn.finished_at = now()
                player["active_turn"] = None
                if player["opening"] == turn.zone:     # the zone's first committed turn ends its opening
                    player["opening"] = None
                turn.drop_once = any(w in lowered for w in ("斷線", "drop"))
            for i, text in enumerate(segments):
                self.nap(0.35)
                self.emit(turn, "narration", {"segment": i, "text": text}, END_ID + i)
            self.emit(turn, "committed", turn.result(), END_ID + len(segments))
        finally:
            with self.cond:
                queue = self.queues[turn.zone]
                if turn in queue:
                    queue.remove(turn)
                player = self.players.get(turn.player)
                if player and player.get("active_turn") == turn.id:
                    player["active_turn"] = None
                self.cond.notify_all()

    def void(self, turn: Turn, code: str, message: str):
        turn.status = "voided"
        turn.finished_at = now()
        turn.error = {"code": code, "message": message, "request_id": f"r_{secrets.token_hex(6)}"}
        player = self.players.get(turn.player)
        if player and player.get("active_turn") == turn.id:
            player["active_turn"] = None
        self.emit(turn, "voided", {"error": turn.error}, END_ID)

    def corrected_events(self, turn: Turn) -> list[tuple[int, str, dict]]:
        """The stream of a turn recorded voided whose commit the world holds: started 1001, corrected 1004, the
        narration from 1005, committed after it (seed-server's turn_events)."""
        out = [(STARTED_ID, "started", {}), (CORRECTED_ID, "corrected", dict(CORRECTED))]
        first = CORRECTED_ID + 1
        out += [(first + i, "narration", {"segment": i, "text": text}) for i, text in enumerate(turn.segments)]
        out.append((first + len(turn.segments), "committed", turn.result()))
        return out

    def narrate(self, turn: Turn, player: dict) -> list[str]:
        place = ZONES[player["zone"]]["name"]
        variants = [
            ["四周的空氣微微一動，彷彿世界正在聆聽。", f"{place}的景物在你眼前清晰起來：石板路、遠處的人聲、風裡的一點涼意。",
             "\n\n你的行動有了回應，但下一步仍由你決定。"],
            ["一陣風吹過，", f"{place}的旗幟輕輕翻動。", "有人朝你的方向看了一眼，又低頭忙自己的事。",
             "\n\n你感覺到，這個世界記住了你剛才做的事。"],
            [f"你在{place}站定。", "時間像是慢了一拍，", "細小的聲音一個接一個浮現：腳步、低語、遠方的鈴聲。",
             "\n\n事情正在發生變化。"],
        ]
        body = variants[turn.seq % len(variants)]
        return [f"你決定：「{turn.action}」。\n\n", *body, "\n\n（本機假伺服器產生的示範敘事，不代表任何世界包的內容。）"]

    def suggest(self, turn: Turn, player: dict) -> list[str]:
        """2 to 4 suggested next actions (at most 40 characters each), as a narrator would give with the turn."""
        if any(w in turn.action.lower() for w in ("無建議", "nosuggest")):
            return []
        pool = ZONES[player["zone"]]["suggestions"]
        picks = [pool[(turn.seq + i) % len(pool)] for i in range(2)]
        if any(f["id"] == "asked_around" for f in player["flags"]) and "把打聽到的消息再想一遍" not in picks:
            picks.append("把打聽到的消息再想一遍")
        if any(w in turn.action for w in ("標記", "markup")):
            picks.append("<b>這不是粗體</b>")
        return [p for p in picks if len(p) <= 40][:4]

    def commit_state(self, turn: Turn, player: dict) -> dict:
        lowered = turn.action.lower()
        here = {"id": "asked_around", "zone": player["zone"]}       # a private flag of the zone it was set in
        if any(w in lowered for w in ("打聽", "ask")) and here not in player["flags"]:
            player["flags"].append(here)
        if not player["quests"]:
            player["quests"].append("熟悉這個世界")
        player["met"].setdefault(player["zone"], set()).update(name for name, _ in turn.lines)
        player["state_version"] += 1
        self.committed += 1
        self.version += 1
        if self.committed % 3 == 0:
            i = PERIODS.index(self.clock["period"]) + 1
            if i == len(PERIODS):
                self.clock["day"] += 1
            self.clock["period"] = PERIODS[i % len(PERIODS)]
            self.weather = WEATHERS[self.committed // 3 % len(WEATHERS)]
            self.announcements.append({"id": f"a_{len(self.announcements) + 1}", "at": now(), "kind": "world_event",
                                       "text": "遠方傳來一陣鐘聲，時辰變了。"})
        return self.state_of(player)

    def state_of(self, player: dict) -> dict:
        return {"state_version": player["state_version"],
                "location": {"zone": player["zone"], "label": ZONES[player["zone"]]["name"]},
                "quests": [{"title": q} for q in player["quests"]],
                "flags": sorted((dict(f) for f in player["flags"]), key=lambda f: (f["zone"], f["id"]))}

    def here(self, player: dict) -> dict:
        """The hour and the weather of the player's zone: one clock, but each zone is some hours on; one zone has no weather."""
        n = ZONE_ORDER.index(player["zone"])
        now = (PERIODS.index(self.clock["period"]) + n) % len(PERIODS)
        return {"zone": player["zone"], "period": PERIODS[now], "weather": None if n == 1 else self.weather,
                "ahead": [{"period": PERIODS[(now + i) % len(PERIODS)], "minutes": 25 * i} for i in range(1, len(PERIODS))]}

    @staticmethod
    def view_of(player: dict, digest: str) -> str:
        """Of this sign-in and of the character it has now: another sign-in or another character is another view."""
        return hashlib.sha256(f"view:{digest}:{player['made']}".encode()).hexdigest()[:32]

    # travel between zones (/play v1 additions §1, §2) ------------------------------------------------------------
    def destinations(self, player: dict) -> list[dict]:
        """Zones visited, and the next open zone after the furthest one visited (world-pack order); not the current."""
        own = set(player["visited"]) - player["direct"]
        furthest = max(map(ZONE_ORDER.index, own), default=-1)
        available = {z for z in (*player["visited"], *self.open_zones) if ZONES[z]["open"]}
        own.update(available.intersection(ZONE_ORDER[:furthest + 1]))
        later = ZONE_ORDER[furthest + 1:]
        following = next((z for z in later if ZONES[z]["open"]), None)
        if following and (following == later[0] or following not in self.open_zones and following not in player["direct"]):
            own.add(following)
        return [{"zone_id": z, "name": ZONES[z]["name"], "visited": z in player["visited"], **({} if z in own else {"direct": True})}
                for z in ZONE_ORDER if (z in own or z in available) and z != player["zone"]]

    def opening_of(self, player: dict) -> dict | None:
        """Shown from entering a zone (the first one, or by the gate) until its first committed turn."""
        zone = ZONES.get(player.get("opening") or "")
        if not zone:
            return None
        return {"zone_name": zone["name"], "intro": zone["intro"][:600], "quests": zone["quests"][:5],
                "suggestions": zone["suggestions"][:4]}

    def enter(self, player: dict, zone_id: str):
        first = zone_id not in player["visited"]
        player["zone"] = zone_id
        if first:
            player["visited"].append(zone_id)
        player["opening"] = zone_id
        if first and zone_id != START_ZONE:
            self.announcements.append({"id": f"a_{len(self.announcements) + 1}", "at": now(), "kind": "world_event",
                                       "text": f"{ZONES[zone_id]['name']}：有人第一次換區來到這裡。"})

    # support ---------------------------------------------------------------------------------------------
    def run_support(self, msg: Message):
        text = msg.text
        player = self.players.get(msg.player) or {}
        zone = ZONES.get(player.get("zone") or START_ZONE, ZONES[START_ZONE])
        if any(w in text.lower() for w in FAIL_WORDS):
            self.nap(1.0)
            with self.cond:
                msg.status = "failed"
                msg.error = {"code": "support_unavailable", "message": "客服暫時沒有回應，請再送一次。",
                             "request_id": f"r_{secrets.token_hex(6)}"}
            self.emit(msg, "failed", {"error": msg.error})
            return
        if any(w in text for w in ("做什麼", "不知道", "怎麼玩")) or "what" in text.lower():
            ideas = "、".join(f"「{s}」" for s in zone["suggestions"][:3])
            reply = [f"你現在在{zone['name']}。", f"可以試試{ideas}，", "或點輸入框上方的建議按鈕。",
                     "想換個地方的話，狀態面板裡有換區。"]
        elif "登出" in text or "logout" in text.lower():
            reply = ["要登出的話，", "按畫面右上角的「登出」就可以了。", "登出後這個瀏覽器的登入狀態會立即失效。"]
        elif "名" in text or "name" in text.lower():
            reply = ["角色名稱是 2 到 24 個字，", "可以用漢字、假名、拉丁字母和數字，", "中間可以有單一空格、「·」或「-」。"]
        else:
            reply = ["收到了。", "這裡是本機測試用的客服，", "只會回覆固定的示範內容。有其他問題也可以再問。"]
        self.nap(1.0)
        for i, part in enumerate(reply):
            self.nap(0.3)
            self.emit(msg, "reply", {"segment": i, "text": part})
        with self.cond:
            msg.reply = "".join(reply)
            msg.status = "answered"
        self.emit(msg, "done", {"text": msg.reply})


class Handler(BaseHTTPRequestHandler):
    server_version = "FakePlay/1"
    protocol_version = "HTTP/1.0"     # every response closes; SSE bodies end with the connection

    world: World  # set on the class by make_server()
    view_checked = False   # the request named a view, and it was compared
    dev_controls = False   # POST /__dev/world only with --dev-controls on the command line

    # plumbing --------------------------------------------------------------------------------------------
    def log_message(self, fmt, *args):  # no query strings, no bodies: just method, route class and status
        if getattr(self.server, "quiet", False):
            return
        super().log_message(fmt, *args)

    def log_request(self, code="-", size="-"):
        if getattr(self.server, "quiet", False):
            return
        route = "/play" if self.path.startswith("/play") else "static"
        self.log_message('%s %s %s', self.command, route, str(code))

    def start(self, status, content_type=None, extra=None):
        self.send_response(status)
        self.send_header("X-Request-Id", self.request_id)
        if self.view_checked:
            self.send_header("X-Seed-View-Checked", "1")
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        if content_type:
            self.send_header("Content-Type", content_type)
        for k, v in (extra or {}).items():
            if isinstance(v, list):
                for item in v:
                    self.send_header(k, item)
            else:
                self.send_header(k, str(v))

    def send_body(self, status, body: bytes, content_type, extra=None):
        self.start(status, content_type, extra)
        self.send_header("Content-Length", str(len(body)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def json(self, status, obj, extra=None):
        self.send_body(status, json.dumps(obj, ensure_ascii=False).encode(), "application/json; charset=utf-8", extra)

    def fail(self, status, code, message, details=None, retry_after=None, extra=None):
        err = {"code": code, "message": message, "request_id": self.request_id}
        if details:
            err["details"] = details
        headers = dict(extra or {})
        if retry_after is not None:
            err["retry_after"] = retry_after
            headers["Retry-After"] = str(retry_after)
        self.json(status, {"error": err}, headers)

    def plain(self, status, text):
        self.send_body(status, (text + "\n").encode(), "text/plain; charset=utf-8")

    def redirect(self, location, cookies=()):
        self.start(HTTPStatus.FOUND, extra={"Location": location, "Set-Cookie": list(cookies)})
        self.send_header("Content-Length", "0")
        self.end_headers()

    def cookies(self) -> dict:
        out = {}
        for part in (self.headers.get("Cookie") or "").split(";"):
            if "=" in part:
                k, v = part.strip().split("=", 1)
                out[k] = v
        return out

    def origin_ok(self) -> bool:
        origin = self.headers.get("Origin")
        return origin is None or origin == f"http://{self.headers.get('Host')}"

    def read_body(self):
        """The JSON body, or None after an error was sent. Absent body → {}."""
        if self.headers.get("Transfer-Encoding"):
            self.plain(400, "Transfer-Encoding is not accepted")
            return None
        length = self.headers.get("Content-Length")
        if length is None or int(length) == 0:
            return {}
        n = int(length)
        if n > MAX_BODY:
            self.fail(413, "payload_too_large", "內容太長。")
            return None
        raw = self.rfile.read(n)
        if not (self.headers.get("Content-Type") or "").startswith("application/json"):
            self.fail(415, "unsupported_media_type", "本文必須是 application/json。")
            return None
        try:
            body = json.loads(raw, parse_constant=finite_number, parse_float=finite_number)
        except ValueError:
            self.fail(400, "bad_request", "本文不是合法的 JSON。")
            return None
        if not isinstance(body, dict):
            self.fail(400, "bad_request", "本文必須是 JSON 物件。")
            return None
        return body

    # dispatch --------------------------------------------------------------------------------------------
    def do_GET(self):
        self.dispatch("GET")

    def do_POST(self):
        self.dispatch("POST")

    def do_DELETE(self):
        self.dispatch("DELETE")

    def do_PUT(self):
        self.dispatch("PUT")

    def do_HEAD(self):
        self.dispatch("HEAD")

    def do_OPTIONS(self):
        self.dispatch("OPTIONS")

    def dispatch(self, method):
        self.request_id = f"r_{secrets.token_hex(6)}"
        url = urlsplit(self.path)
        # A page of another site whose name was pointed here has an Origin that agrees with its Host: the name is checked too
        if [h.lower() for h in self.headers.get_all("Host") or []] not in [[name] for name in self.server.hosts]:
            self.plain(421, "Not this server's name")
            return
        if not self.origin_ok():
            self.plain(403, "Forbidden origin")
            return
        try:
            if url.path.startswith("/play/") or url.path == "/play":
                self.play(method, url.path, parse_qs(url.query))
            elif url.path == "/__fake_discord" and method == "GET":
                self.fake_discord(parse_qs(url.query))
            elif url.path == "/__dev/world" and method == "POST" and self.dev_controls:
                self.dev_world()
            elif method in ("GET", "HEAD") and (url.path in STATIC or re.fullmatch(r"/src/[a-z][a-z0-9-]*\.js", url.path)):
                self.static(STATIC.get(url.path, url.path.lstrip("/")))
            else:
                self.plain(404, "Not found")
        except (BrokenPipeError, ConnectionResetError):
            pass

    def dev_world(self):
        """POST /__dev/world {"paused": bool, "reopening": bool, "consent_version": n}: what an operator pause or a world being opened again
        looks like to players. A development control of this fake only (see the module docstring)."""
        body = self.read_body()
        if body is None:
            return
        w = self.world
        with w.lock:
            for key in ("paused", "reopening"):
                if isinstance(body.get(key), bool):
                    setattr(w, key, body[key])
            version = body.get("consent_version")
            if isinstance(version, int) and not isinstance(version, bool) and version >= 1:
                w.consent_version = version
            answer = {"paused": w.paused, "reopening": w.reopening}
            if w.consent:
                answer["consent_version"] = w.consent_version
            self.json(200, answer)

    def static(self, rel):
        path = (WEB_ROOT / rel).resolve()
        if WEB_ROOT not in path.parents or not path.is_file():
            self.plain(404, "Not found")
            return
        self.send_body(200, path.read_bytes(), CONTENT_TYPES.get(path.suffix, "application/octet-stream"),
                       {"Content-Security-Policy": CSP, "Referrer-Policy": "no-referrer"})

    # login -----------------------------------------------------------------------------------------------
    def fake_discord(self, q):
        state = (q.get("state") or [""])[0]
        s = quote(state)
        links = [(f"/play/v1/auth/callback?code=user-a&state={s}", "以「Aria」（玩家 A，成員）授權"),
                 (f"/play/v1/auth/callback?code=user-b&state={s}", "以「阿樹」（玩家 B，成員）授權"),
                 (f"/play/v1/auth/callback?error=access_denied&state={s}", "拒絕授權（denied）"),
                 (f"/play/v1/auth/callback?code=not-member&state={s}", "不是伺服器成員（not_member）"),
                 ("/play/v1/auth/callback?code=user-a&state=wrong", "state 不符（state_invalid）"),
                 (f"/play/v1/auth/callback?code=unavailable&state={s}", "Discord 沒有回應（unavailable）")]
        items = "".join(f'<li><a class="btn btn-block" href="{href}">{label}</a></li>' for href, label in links)
        page = ('<!doctype html><html lang="zh-Hant" data-theme="dark"><head><meta charset="utf-8">'
                '<meta name="viewport" content="width=device-width, initial-scale=1">'
                '<title>假的 Discord 授權頁</title><link rel="stylesheet" href="/styles.css"></head>'
                '<body><main class="view view-center"><div class="card card-narrow"><h1>假的 Discord 授權頁</h1>'
                '<p class="hint">本機測試伺服器用來代替 Discord。選一個結果：</p>'
                f'<ul class="plain-list">{items}</ul></div></main></body></html>')
        self.send_body(200, page.encode(), "text/html; charset=utf-8", {"Content-Security-Policy": CSP})

    def login(self, q):
        state = secrets.token_urlsafe(16)
        w = self.world
        asked = q.get("return_to") or []                 # one of the pages given, letter by letter, else as if not asked
        with w.lock:
            w.oauth[state] = (time.time() + 300, asked[0] if len(asked) == 1 and asked[0] in w.return_paths else "/")
        self.redirect(f"/__fake_discord?state={quote(state)}",
                      [f"{OAUTH_COOKIE}={state}; HttpOnly; SameSite=Lax; Path=/; Max-Age=300"])

    def callback(self, q):
        w = self.world
        state = (q.get("state") or [""])[0]
        with w.lock:
            expiry, page = w.oauth.pop(state, (0.0, "/"))
        cookie_state = self.cookies().get(OAUTH_COOKIE)
        failure = None
        if expiry < time.time() or cookie_state != state:
            failure = "state_invalid"
        elif (q.get("error") or [""])[0]:
            failure = "denied"
        else:
            code = (q.get("code") or [""])[0]
            if code == "not-member":
                failure = "not_member"
            elif code not in PLAYERS:
                failure = "unavailable"
        if failure:
            page = "/" if failure == "state_invalid" else page       # (as the server: what that one was begun for is not known)
            self.redirect(f"{page}{'&' if '?' in page else '?'}login_error={failure}")     # (the cookie runs out by itself: it may be a newer sign-in's)
            return
        discord_id, display = PLAYERS[code]
        token = secrets.token_urlsafe(32)
        with w.lock:
            pid = w.by_discord.get(discord_id)
            if pid is None:
                pid = f"p_{secrets.token_hex(6)}"
                w.by_discord[discord_id] = pid
                w.players[pid] = {"id": pid, "display_name": display, "character": None, "made": None, "met": {}, "zone": START_ZONE,
                                  "visited": [START_ZONE], "direct": set(), "opening": None,
                                  "quests": [], "flags": [], "state_version": 0, "active_turn": None,
                                  "turn_ids": {}, "seq": 0, "rate": deque(), "consent": None}
            w.sessions[hashlib.sha256(token.encode()).hexdigest()] = {"player_id": pid, "csrf": secrets.token_urlsafe(24)}
        self.redirect(page, [f"{SESSION_COOKIE}={token}; HttpOnly; SameSite=Strict; Path=/"])

    # /play -----------------------------------------------------------------------------------------------
    def play(self, method, path, q):
        w = self.world
        if path == "/play/v1/auth/login" and method == "GET":
            self.login(q)
            return
        if path == "/play/v1/auth/callback" and method == "GET":
            self.callback(q)
            return
        if not path.startswith("/play/v1/"):
            self.fail(404, "not_found", "找不到這個路徑。")
            return
        if method in ("OPTIONS", "HEAD"):
            self.fail(405, "method_not_allowed", "不支援這個方法。", extra={"Allow": "GET, POST, DELETE"})
            return
        token = self.cookies().get(SESSION_COOKIE)
        digest = hashlib.sha256(token.encode()).hexdigest() if token else None
        with w.lock:
            sess = w.sessions.get(digest) if digest else None
        if not sess:
            self.fail(401, "unauthenticated", "請先登入。", {"login": "/play/v1/auth/login"})
            return
        player = w.players[sess["player_id"]]
        said = self.headers.get_all("X-Seed-View")
        self.view_checked = said is not None      # (whatever is answered from here on says that it was compared)
        if said is not None and said != [w.view_of(player, digest)]:      # before anything else is done with the request
            self.fail(409, "view_changed", "登入的帳號或角色已經改變，請重新載入。")
            return
        if method in ("POST", "PUT", "DELETE"):
            if self.headers.get("Origin") is None or self.headers.get("X-Seed-CSRF") != sess["csrf"]:
                self.fail(403, "csrf_failed", "安全檢查沒有通過。")
                return
        self.view = w.view_of(player, digest)
        route = path[len("/play/v1"):]
        m = re.fullmatch(r"/turns/([A-Za-z0-9_]+)(/events)?", route)
        sm = re.fullmatch(r"/support/messages/([A-Za-z0-9_]+)(/events)?", route)
        table = {
            ("POST", "/auth/logout"): lambda: self.logout(digest),
            ("GET", "/session"): lambda: self.session(player, sess),
            ("GET", "/character"): lambda: self.get_character(player),
            ("POST", "/character"): lambda: self.create_character(player, digest),
            ("GET", "/me"): lambda: self.me(player),
            ("POST", "/turns"): lambda: self.post_turn(player),
            ("GET", "/turns"): lambda: self.list_turns(player, q),
            ("GET", "/world"): lambda: self.world_summary(player),
            ("GET", "/npcs"): lambda: self.npcs(player),
            ("GET", "/announcements"): lambda: self.list_announcements(q),
            ("POST", "/support/messages"): lambda: self.post_support(player),
            ("POST", "/travel"): lambda: self.travel(player),
            ("PUT", "/me/consent"): lambda: self.set_consent(player),
            ("GET", "/support/messages"): lambda: self.list_support(player, q),
        }
        if route == "/me/consent" and not w.consent:
            self.fail(404, "not_found", "找不到這個路徑。")       # off: no route, as seed-server
        elif (method, route) in table:
            table[(method, route)]()
        elif m and method == "GET" and not m.group(2):
            self.get_turn(player, m.group(1))
        elif m and method == "GET" and m.group(2):
            self.stream(player, w.turns.get(m.group(1)), {"committed", "voided"})
        elif m and method == "DELETE" and not m.group(2):
            self.cancel_turn(player, m.group(1))
        elif sm and method == "GET":
            msg = w.messages.get(sm.group(1))
            if not w.support:
                self.fail(503, "support_unavailable", "客服目前沒有開放。")
            elif msg is None or msg.player != player["id"]:
                self.fail(404, "message_not_found", "找不到這則訊息。")
            elif sm.group(2):
                self.stream(player, msg, {"done", "failed"})
            else:
                self.json(200, {"message": msg.public()})
        elif any(r == route for (_, r) in table) or m or sm:
            self.fail(405, "method_not_allowed", "不支援這個方法。")
        else:
            self.fail(404, "not_found", "找不到這個路徑。")

    def logout(self, digest):
        with self.world.lock:
            self.world.sessions.pop(digest, None)
        self.start(204, extra={"Set-Cookie": f"{SESSION_COOKIE}=; HttpOnly; SameSite=Strict; Path=/; Max-Age=0"})
        self.end_headers()

    def session(self, player, sess):
        self.json(200, {"session": {"view": self.view, "accepts": ["turn_zone", "consent_version", "travel_from"], "player_id": player["id"], "display_name": player["display_name"],
                                    "csrf": sess["csrf"], "has_character": player["character"] is not None,
                                    "limits": None,
                                    "support": {"available": self.world.support, "display_name": SUPPORT_NAME}}})

    def get_character(self, player):
        if player["character"] is None:
            self.fail(404, "no_character", "還沒有角色。")
        else:
            self.json(200, {"character": player["character"]})

    def create_character(self, player, digest):
        body = self.read_body()
        if body is None:
            return
        name, appearance = body.get("name"), body.get("appearance", "")
        if not isinstance(name, str) or not isinstance(appearance, str):
            self.fail(400, "bad_request", "欄位缺漏或型別不對。")
            return
        w = self.world
        with w.lock:
            if player["character"] is not None:
                self.fail(409, "character_exists", "已經有角色。")
                return
            valid, reason = check_name(name, BUILTIN_RESERVED + NPC_NAMES)
            if reason:
                self.fail(422, "invalid_name", "角色名稱不合規則。", {"reason": reason})
                return
            taken = {name_key(p["character"]["name"]) for p in w.players.values() if p["character"]}
            if name_key(valid) in taken:
                self.fail(409, "name_taken", "這個名稱已經有人使用。")
                return
            appearance = unicodedata.normalize("NFC", appearance).strip()
            if len(appearance) > 200:
                self.fail(400, "bad_request", "外觀最多 200 字。")
                return
            if w.paused:
                self.fail(503, "world_paused", "世界暫停中（維護），請稍後再試。")
                return
            if w.reopening:
                self.fail(503, "server_busy", WORLD_REOPENING, {"reason": "maintenance"}, retry_after=5)
                return
            player["character"] = {"name": valid, "appearance": appearance, "created_at": now()}
            player["made"] = secrets.token_hex(8)
            w.enter(player, START_ZONE)                 # the opening of the starting zone shows on the first /me
        self.json(201, {"character": player["character"], "view": w.view_of(player, digest)}, {"Location": "/play/v1/character"})

    def me(self, player):
        if player["character"] is None:
            self.fail(404, "no_character", "還沒有角色。")
            return
        with self.world.lock:
            character = {"name": player["character"]["name"], "appearance": player["character"]["appearance"]}
            body = {"view": self.view, "player_id": player["id"], "character": character, **self.world.state_of(player),
                    "active_turn": player["active_turn"], "opening": self.world.opening_of(player),
                    "travel": {"current": player["zone"], "destinations": self.world.destinations(player)}}
            if self.world.consent:
                body["consent"] = self.consent_of(player)
        self.json(200, {"me": body})

    def consent_of(self, player):
        """`/me.consent` (RFC-0004 §2.18): an answer to another version of the notice is asked again."""
        answer, current = player.get("consent"), self.world.consent_version
        state = "unanswered" if not answer or answer["version"] != current else \
            "granted" if answer["collect"] else "declined"
        return {"state": state, "version": answer["version"] if answer else None, "current_version": current,
                "question": CONSENT_QUESTION, "notice": CONSENT_NOTICE}

    def set_consent(self, player):
        """PUT /play/v1/me/consent {"collect": bool}: the last answer and its time; answers with the new /me."""
        body = self.read_body()
        if body is None:
            return
        collect = body.get("collect")
        version = body.get("version", 1)
        if not isinstance(collect, bool) or set(body) - {"collect", "version"} or type(version) is not int or version < 1:
            self.fail(400, "bad_request", "collect 必填，且是 true 或 false；version 選填，是 1 以上的整數。")
            return
        if collect and player["character"] is None:
            self.fail(404, "no_character", "還沒有角色。")
            return
        with self.world.lock:
            if body.get("version", self.world.consent_version) != self.world.consent_version:
                self.fail(409, "consent_changed", "說明已經更新，請再看一次。")
                return
            player["consent"] = {"collect": collect, "version": self.world.consent_version, "at": time.time()}
            if player["character"] is None:
                self.json(200, {"me": None, "consent": self.consent_of(player)})
                return
        self.me(player)

    def rate_headers(self, player):
        if not self.world.rate_limits:
            return {}
        window = player["rate"]
        while window and window[0] < time.time() - 60:
            window.popleft()
        reset = int(60 - (time.time() - window[0])) + 1 if window else 60
        return {"RateLimit-Limit": "6", "RateLimit-Remaining": str(max(0, 6 - len(window))), "RateLimit-Reset": str(reset)}

    def post_turn(self, player):
        body = self.read_body()
        if body is None:
            return
        cid, action = body.get("client_turn_id"), body.get("action")
        if not isinstance(cid, str) or not cid or not isinstance(action, str):
            self.fail(400, "bad_request", "欄位缺漏或型別不對。")
            return
        action = unicodedata.normalize("NFC", action).strip()
        w = self.world
        with w.lock:
            if player["character"] is None:
                self.fail(409, "no_character", "還沒有角色。")
                return
            existing = player["turn_ids"].get(cid)
            if existing:
                turn = w.turns[existing]
                if turn.action != action:
                    self.fail(409, "idempotency_conflict", "同一個 client_turn_id 的內容不同。")
                else:
                    self.json(200, {"turn": turn.public(full=False)}, {"Location": f"/play/v1/turns/{turn.id}",
                                                                       **self.rate_headers(player)})
                return
            if not action or len(action) > 500 or action.count("\n") >= 5 or any(
                    unicodedata.category(c) == "Cc" and c != "\n" for c in action):
                self.fail(422, "invalid_action", "行動內容不符合規則。")
                return
            if player["active_turn"]:
                self.fail(409, "turn_in_progress", "已有進行中的回合。", {"turn_id": player["active_turn"]})
                return
            if body.get("zone", player["zone"]) != player["zone"]:
                self.fail(409, "zone_changed", "你已經在另一個區域，行動沒有送出。")
                return
            if w.paused:
                self.fail(503, "world_paused", "世界暫停中（維護），請稍後再試。")
                return
            if w.reopening:
                self.fail(503, "server_busy", WORLD_REOPENING, {"reason": "maintenance"}, retry_after=5)
                return
            if sum(time.monotonic() < until for until in w.lingers.get(player["id"], [])) > 1:
                self.fail(503, "server_busy", LAST_TURN, {"reason": "last_turn"}, retry_after=5)
                return
            if w.rate_limits:
                headers = self.rate_headers(player)
                if int(headers["RateLimit-Remaining"]) == 0:
                    self.fail(429, "rate_limited_minute", "每分鐘額度用完。", retry_after=int(headers["RateLimit-Reset"]),
                              extra=headers)
                    return
                player["rate"].append(time.time())
            player["seq"] += 1
            turn = Turn(f"t_{secrets.token_hex(6)}", player["seq"], player["id"], cid, action)
            turn.zone = player["zone"]
            turn.phantoms = 0 if w.queues[turn.zone] else w.phantoms
            turn.position = w.position_of(turn) + len(w.queues[turn.zone])
            w.queues[turn.zone].append(turn)
            w.turns[turn.id] = turn
            player["turn_ids"][cid] = turn.id
            player["active_turn"] = turn.id
            w.emit(turn, "queued", waits(turn.position), QUEUE_IDS - turn.position)
            out = turn.public(full=False)
        threading.Thread(target=w.run_turn, args=(turn,), daemon=True).start()
        self.json(202, {"turn": out}, {"Location": f"/play/v1/turns/{turn.id}", **self.rate_headers(player)})

    def travel(self, player):
        """POST /play/v1/travel {"zone_id", "from_zone"?}: move by the gate. Not a turn: decided here at once, never queued."""
        body = self.read_body()
        if body is None:
            return
        zone_id = body.get("zone_id")
        if not isinstance(zone_id, str) or not zone_id or not isinstance(body.get("from_zone", ""), str):
            self.fail(400, "bad_request", "欄位缺漏或型別不對。")
            return
        w = self.world
        with w.lock:
            if player["character"] is None:
                self.fail(409, "no_character", "請先建立角色。")
                return
            if w.paused:
                self.fail(503, "world_paused", "世界暫停中（維護），請稍後再試。")
                return
            if body.get("from_zone", player["zone"]) != player["zone"]:
                self.fail(409, "zone_changed", "你已經在另一個區域，這次沒有換區。")
                return
            if player["active_turn"]:
                self.fail(409, "turn_in_progress", "回合進行中不能移動。", {"turn_id": player["active_turn"]})
                return
            if w.reopening:
                self.fail(503, "server_busy", WORLD_REOPENING, {"reason": "maintenance"}, retry_after=5)
                return
            dest = next((d for d in w.destinations(player) if d["zone_id"] == zone_id), None)
            if not dest:
                self.fail(422, "invalid_destination", "不能前往那裡。")
                return
            if dest.get("direct"):
                player["direct"].add(zone_id)
            else:
                player["direct"].discard(zone_id)
            w.enter(player, zone_id)
            player["state_version"] += 1
            w.version += 1
        self.me(player)

    def own_turn(self, player, tid):
        turn = self.world.turns.get(tid)
        return turn if turn and turn.player == player["id"] else None

    def get_turn(self, player, tid):
        turn = self.own_turn(player, tid)
        if not turn:
            self.fail(404, "turn_not_found", "找不到這個回合。")
        else:
            with self.world.lock:
                self.json(200, {"turn": turn.public()})

    def list_turns(self, player, q):
        try:
            limit = max(1, min(50, int((q.get("limit") or ["20"])[0])))
            before = int(q["before"][0]) if q.get("before") else None
        except ValueError:
            self.fail(400, "bad_request", "參數不對。")
            return
        with self.world.lock:
            mine = sorted((t for t in self.world.turns.values() if t.player == player["id"]), key=lambda t: -t.seq)
            if before is not None:
                mine = [t for t in mine if t.seq < before]
            page = mine[:limit]
            items = [t.public() for t in page]
            more = len(page) == limit and len(mine) > limit
        self.json(200, {"items": items, "next": page[-1].seq if more else None})

    def cancel_turn(self, player, tid):
        w = self.world
        turn = self.own_turn(player, tid)
        if not turn:
            self.fail(404, "turn_not_found", "找不到這個回合。")
            return
        with w.lock:
            if turn.status == "running" and turn.commit_unknown:
                self.fail(409, "commit_unknown", COMMIT_UNKNOWN["message"])
                return
            if turn.status == "committed":
                self.fail(409, "turn_already_committed", "回合已提交。")
                return
            if turn.status == "voided":
                self.fail(409, "turn_finished", "回合已結束。")
                return
            if turn.status == "queued":
                w.void(turn, "cancelled", "已取消。")
                if turn in w.queues[turn.zone]:
                    w.queues[turn.zone].remove(turn)
                player["active_turn"] = None
                w.cond.notify_all()
                status = 200
            else:
                turn.cancel_requested = True
                w.cond.notify_all()
                status = 202                             # asked: the running turn ends as voided (cancelled) soon
            out = turn.public()
        self.json(status, {"turn": out})

    def stream(self, player, item, terminal):
        w = self.world
        if item is None or getattr(item, "player", None) != player["id"]:
            self.fail(404, "turn_not_found", "找不到。")
            return
        if "text/event-stream" not in (self.headers.get("Accept") or ""):
            self.fail(406, "not_acceptable", "需要 text/event-stream。")
            return
        with w.lock:
            if w.streams.get(player["id"], 0) >= 2:
                self.fail(429, "too_many_streams", "串流太多。")
                return
            w.streams[player["id"]] = w.streams.get(player["id"], 0) + 1
        try:
            last = int(self.headers.get("Last-Event-ID") or 0)
        except ValueError:
            last = 0
        try:
            self.start(200, "text/event-stream; charset=utf-8", {"X-Accel-Buffering": "no"})
            self.end_headers()
            self.wfile.flush()
            sent_ping = time.time()
            first = last == 0 and isinstance(item, Turn)
            while True:
                with w.cond:
                    pending = [e for e in item.events if e[0] > last]
                    if not pending:
                        if item.events and item.events[-1][1] in terminal:
                            return
                        w.cond.wait(timeout=0.5)
                        pending = [e for e in item.events if e[0] > last]
                if first and pending:                    # the state now, not the queue positions it had
                    pending = [e for i, e in enumerate(pending) if e[1] != "queued" or i == len(pending) - 1]
                    first = False
                for eid, name, data in pending:
                    self.wfile.write(f"event: {name}\nid: {eid}\ndata: {json.dumps(data, ensure_ascii=False)}\n\n".encode())
                    self.wfile.flush()
                    last = eid
                    if name in terminal:
                        return
                    if name == "narration" and item.drop_once:
                        item.drop_once = False
                        return                           # cut the connection mid-turn (the client reconnects)
                if time.time() - sent_ping >= w.ping_seconds:
                    self.wfile.write(b": ping\n\n")
                    self.wfile.flush()
                    sent_ping = time.time()
        except (BrokenPipeError, ConnectionResetError):
            pass
        finally:
            with w.lock:
                w.streams[player["id"]] -= 1

    def npcs(self, player):
        """Who spoke to this player in the zone they are in (RFC-0004 §2.16)."""
        if player["character"] is None:
            self.fail(404, "no_character", "還沒有角色。")
            return
        with self.world.lock:
            names = sorted(player["met"].get(player["zone"], ()))
            self.json(200, {"zone": player["zone"], "npcs": [{"name": n} for n in names]})

    def world_summary(self, player):
        w = self.world
        with w.lock:
            highlights = [{"id": a["id"], "at": a["at"], "text": a["text"]}
                          for a in w.announcements if a["kind"] == "world_event"][-10:]
            self.json(200, {"world": {"world_id": "demo-world", "version": w.version, "clock": dict(w.clock),
                                      "weather": w.weather, "highlights": highlights},
                            "here": w.here(player) if player["character"] else None})

    def list_announcements(self, q):
        w = self.world
        try:
            limit = max(1, min(50, int((q.get("limit") or ["20"])[0])))
        except ValueError:
            limit = 20
        after = (q.get("after") or [""])[0]
        with w.lock:
            items = w.announcements
            if after:
                n = int(after[2:]) if re.fullmatch(r"c_\d+", after) else 0
                items = items[n:n + limit]
                start = n
            else:
                start = max(0, len(items) - limit)
                items = items[start:]
            nxt = f"c_{start + len(items)}"
            self.json(200, {"items": items, "next": nxt})

    def post_support(self, player):
        w = self.world
        if not w.support:
            self.fail(503, "support_unavailable", "客服目前沒有開放。")
            return
        body = self.read_body()
        if body is None:
            return
        cid, text = body.get("client_message_id"), body.get("text")
        if not isinstance(cid, str) or not cid or not isinstance(text, str):
            self.fail(400, "bad_request", "欄位缺漏或型別不對。")
            return
        text = unicodedata.normalize("NFC", text).strip()
        with w.lock:
            for msg in w.messages.values():
                if msg.player == player["id"] and msg.client_message_id == cid:
                    if msg.text != text:
                        self.fail(409, "idempotency_conflict", "同一個 client_message_id 的內容不同。")
                    else:
                        self.json(200, {"message": {"id": msg.id, "status": msg.status}})
                    return
            if not 1 <= len(text) <= 1000:
                self.fail(422, "invalid_message", "訊息為空或太長。")
                return
            waiting = next((m for m in w.messages.values() if m.player == player["id"] and m.status == "pending"), None)
            if waiting is not None:
                self.fail(409, "message_in_progress", "上一則訊息還在等回覆，請稍候。", {"message_id": waiting.id})
                return
            msg = Message(f"m_{secrets.token_hex(6)}", player["id"], cid, text)
            w.messages[msg.id] = msg
        threading.Thread(target=w.run_support, args=(msg,), daemon=True).start()
        self.json(202, {"message": {"id": msg.id, "status": "pending"}})

    def list_support(self, player, q):
        w = self.world
        if not w.support:
            self.fail(503, "support_unavailable", "客服目前沒有開放。")
            return
        try:
            limit = max(1, min(50, int((q.get("limit") or ["20"])[0])))
        except ValueError:
            limit = 20
        with w.lock:
            mine = [m.public() for m in w.messages.values() if m.player == player["id"]]
        self.json(200, {"items": mine[-limit:], "next": f"c_{len(mine)}"})


def make_server(host="127.0.0.1", port=8780, dev_controls=False, **world_options) -> ThreadingHTTPServer:
    world = World(**world_options)
    handler = type("BoundHandler", (Handler,), {"world": world, "dev_controls": dev_controls})
    server = ThreadingHTTPServer((host, port), handler)
    server.daemon_threads = True
    server.world = world
    port = server.server_address[1]
    server.hosts = {f"{name}:{port}" for name in ("127.0.0.1", "localhost", host.lower())}     # what it may be called
    return server


def main(argv=None):
    ap = argparse.ArgumentParser(description="A fake /play/v1 server for trying the web client locally.")
    ap.add_argument("--host", default="127.0.0.1", help="address to bind (default 127.0.0.1)")
    ap.add_argument("--port", type=int, default=8780, help="port (default 8780)")
    ap.add_argument("--speed", type=float, default=1.0, help="multiply every simulated delay (0.2 = faster)")
    ap.add_argument("--queue", type=int, default=2, help="pretend turns ahead of each new turn (default 2)")
    ap.add_argument("--no-support", action="store_true", help="answer 503 support_unavailable for the support desk")
    ap.add_argument("--rate-limits", action="store_true", help="send RateLimit-* headers and allow 6 turns a minute")
    ap.add_argument("--dev-controls", action="store_true", help="open POST /__dev/world (pause and reopen toggles)")
    ap.add_argument("--consent", action="store_true",
                    help="ask for consent to data collection (/me.consent, PUT /play/v1/me/consent), as play.consent")
    ap.add_argument("--return-path", action="append", default=[], metavar="PATH",
                    help="a page a sign-in may end on (auth/login?return_to=PATH), as play.auth.return_paths")
    ap.add_argument("--linger", type=float, default=0.0, metavar="SECONDS",
                    help="the model call of a cancelled turn goes on this long: until then no new turn of the player")
    ap.add_argument("--quiet", action="store_true", help="no access log")
    args = ap.parse_args(argv)
    server = make_server(args.host, args.port, speed=args.speed, phantoms=args.queue, support=not args.no_support,
                         rate_limits=args.rate_limits, dev_controls=args.dev_controls, consent=args.consent,
                         return_paths=args.return_path, linger=args.linger)
    server.quiet = args.quiet
    host, port = server.server_address[:2]
    print(f"fake /play server: open http://{host}:{port}/  (Ctrl+C to stop)", flush=True)
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        pass
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
