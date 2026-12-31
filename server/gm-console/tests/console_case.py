"""What the console's tests share: a real seed-server (the play API's test harness: a fake model, a fake Discord), a
console on its data directory, and requests as the proxy hands them on."""

from __future__ import annotations

import http.client
import io
import json
import re
import sys
import threading
import time
import uuid
from pathlib import Path

HERE = Path(__file__).resolve().parent
CONSOLE = HERE.parent
REPO = CONSOLE.parents[1]
for _dir in (CONSOLE / "src", REPO / "server" / "seed-server" / "tests"):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))

from test_play import PACK, PlayCase  # noqa: E402

from theseed_gm.settings import from_dict  # noqa: E402
from theseed_gm.web import App, Console  # noqa: E402

GM = "gm@example.com"
#: a Discord id as they are, eighteen digits: four of them turn up in a hash or an id of a log by chance
STONE_DISCORD = "100100100100100100"
#: the writes that are about one character of a player: the page sends which one it showed
ABOUT_A_CHARACTER = re.compile(r"\A(/api/players/p_[0-9a-f]{20})/(?:reset|delete-actions|move|content)\Z")


def new_op(at: float) -> str:
    """A one-time id made at a time, as the page makes one (a UUID of version 7)."""
    time_hex, rest = f"{int(at * 1000):012x}", uuid.uuid4().hex
    return f"{time_hex[:8]}-{time_hex[8:]}-7{rest[13:16]}-{rest[16:20]}-{rest[20:]}"


SITE = "server.example.ts.net:8443"
ORIGIN = f"https://{SITE}"


class FakeHealth:
    word = "ok"

    asked = 0                                    # how often it was asked anew

    def look(self, *, fresh: bool = False, timeout: float | None = None) -> str:
        self.asked += fresh
        return self.word


class ConsoleCase(PlayCase):
    """`self.start()` runs the server (its periodic work once a tenth of a second, when `ticking`), `self.console()` the
    console beside it."""

    ticking = True

    def setUp(self):
        super().setUp()
        self.ticks = None
        self.app = self.gm = None

    # -- the server: its periodic work runs in the test's own thread of ticks, on the test's clock

    def start(self, **play):
        service = super().start(**play)
        if self.ticking:
            self.tick_on(service)
        return service

    def tick_on(self, service) -> None:
        self._stop_ticking()
        stop = threading.Event()

        def run():
            while not stop.wait(0.05):
                service.inbox.run(service)
        thread = threading.Thread(target=run, daemon=True)
        thread.start()
        self.ticks = (stop, thread)
        self.addCleanup(self._stop_ticking)             # (before the server's own stop)

    def _stop_ticking(self) -> None:
        if self.ticks is not None:
            self.ticks[0].set()
            self.ticks[1].join(10)
            self.ticks = None

    def stop_server(self) -> None:
        self._stop_ticking()
        self.stopper()

    # -- the console

    def config(self, **given) -> dict:
        return {"data": str(self.base / "data"), "state": str(self.base / "gm"), "allowed_logins": [GM],
                "allowed_hosts": [SITE], "port": 0, "pack": str(PACK),
                "confinement": "warn", **given}             # (no unit confines a test; the default refuses to start)

    def console(self, answer_seconds: dict | None = None, **given) -> App:
        self.health = FakeHealth()
        self.gm_log = io.StringIO()
        self.gm = App(from_dict(self.config(**given)), now=self.now, log=self.gm_log, health=self.health,
                      answer_seconds=answer_seconds)
        web = Console(self.gm)
        threading.Thread(target=web.serve_forever, kwargs={"poll_interval": 0.05}, daemon=True).start()
        self.gm_port = web.server_address[1]
        self.gm_web = web
        closed = []

        def close():
            if not closed:
                closed.append(1)
                web.shutdown()
                web.server_close()
                self.gm.close()
        self.close_console = close
        self.addCleanup(close)
        if self.gm.pack.thread is not None:
            self.gm.pack.thread.join(30)
        return self.gm

    def raw(self, method: str, path: str, headers: list[tuple[str, str]], body: bytes | None = None):
        """(status, headers, body) of a request with these headers and no others."""
        connection = http.client.HTTPConnection("127.0.0.1", self.gm_port, timeout=30)
        try:
            connection.putrequest(method, path, skip_host=True, skip_accept_encoding=True)
            for name, value in headers:
                connection.putheader(name, value)
            if body is not None:
                connection.putheader("Content-Length", str(len(body)))
            # in one piece: a refusal does not wait for a body, and one still coming would reset the answer
            parts: list[bytes] = []
            connection.send = parts.append
            connection.endheaders(body)
            del connection.send
            connection.send(b"".join(parts))
            answer = connection.getresponse()
            return answer.status, {k.lower(): v for k, v in answer.getheaders()}, answer.read()
        finally:
            connection.close()

    def good_headers(self, method: str = "GET", *, login: str = GM) -> dict[str, str]:
        """What the proxy hands on of a request the console's own page made."""
        out = {"Host": SITE, "Tailscale-User-Login": login, "Sec-Fetch-Site": "same-origin"}
        if method == "POST":
            out.update({"Origin": ORIGIN, "Content-Type": "application/json", "X-GM-CSRF": self.gm.csrf(login)})
        return out

    def op(self) -> str:
        return new_op(self.now())

    def ask(self, method: str, path: str, body=None, **changed):
        """(status, JSON) of a request of the console's own page; `changed` replaces headers (None leaves one out). What is
        asked about a character says which one, as a page opened just now would, unless `body` says it."""
        about = ABOUT_A_CHARACTER.match(path)
        if about and isinstance(body, dict) and "character" not in body:
            body = {**body, "character": self.mark(about[1])}
        headers = self.good_headers(method)
        for name, value in changed.items():
            headers[name.replace("_", "-")] = value
        payload = json.dumps(body, ensure_ascii=False).encode("utf-8") if body is not None else None
        status, _, raw = self.raw(method, path, [(k, v) for k, v in headers.items() if v is not None], payload)
        return status, json.loads(raw) if raw[:1] in (b"{", b"[") else raw

    def mark(self, page: str) -> str | None:
        """Which character the page of a player shows (`/api/players/<id>`)."""
        return (self.ask("GET", page)[1].get("player") or {}).get("character")

    def get(self, path: str):
        status, body = self.ask("GET", path)
        self.assertEqual(status, 200, body)
        return body

    def do(self, path: str, *, op: str | None = None, until=("done",), **body) -> dict:
        """One action, followed until it ends in one of `until`."""
        op = op or self.op()
        status, answer = self.ask("POST", path, {"op": op, **body})
        self.assertEqual(status, 200, answer)
        deadline = time.monotonic() + 20
        while answer["state"] not in until and time.monotonic() < deadline:
            time.sleep(0.05)
            answer = self.get(f"/api/actions/{op}")
        self.assertIn(answer["state"], until, answer)
        return answer

    def audit_lines(self) -> list[dict]:
        out = []
        for path in sorted((self.base / "gm").glob("audit-*.jsonl")):
            out += [json.loads(line) for line in path.read_text("utf-8").splitlines() if line]
        return out
