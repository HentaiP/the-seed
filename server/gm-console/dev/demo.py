#!/usr/bin/env python3
"""The GM console on made-up data, as a browser would reach it: a seed-server with a fake model and a fake Discord, a few
invented players, the console, and a stand-in for the proxy in front of it (HTTPS with a certificate made for this run;
it drops what a client says of who they are and says it itself). For looking at the pages; nothing here is deployed.

    python server/gm-console/dev/demo.py [--port 8443] [--public-port 8444] [--login gm@example.com]

The console is at https://gm.test:<port>/ (open the browser with --host-resolver-rules="MAP gm.test 127.0.0.1" and let it
take the certificate). `--public-port` serves an empty page of the same host name on another port, as a public site
beside the console would be. `openssl` makes the certificate. A line on stdin is a command: `stop-server`,
`start-server`, `freeze` (it answers, and takes no command), `thaw`, `later SECONDS` (the clock goes on), `remake NAME` (that
player is reset and makes a character of the same name), `damage-turns NAME`, `no-config`, `lose-answer` (of the next write), `with-config`,
`flat-price` (from today the text model costs the same all day, and was pointed at an id without a price yet), `damage-world`, `mend-world`,
`no-usage`, `unconfined`, `event` (one begins: the page of the world shows it and stops it), `login NAME` (whom the proxy says it is from now on); its end stops everything.
"""

from __future__ import annotations

import argparse
import http.client
import http.server
import json
import random
import shutil
import ssl
import subprocess
import sys
import threading
import time
from dataclasses import replace
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))

from console_case import GM, PACK, ConsoleCase  # noqa: E402
from test_play import EchoSupport  # noqa: E402

from theseed_gm.sources import Health  # noqa: E402
from theseed_server.settings import PlayConsent, RateLimits  # noqa: E402

NAME = "gm.test"
PEOPLE = [("阿石", "zone-a", 9, True), ("小滿", "zone-b", 6, True), ("林深", "zone-a", 4, False), ("Mira", "zone-b", 3, None),
          ("渡鴉", "zone-a", 2, True), ("一二三四五六七八九十一二三四五六", "zone-a", 1, None)]


EVENT = {"schema": "the-seed/world-event/v1", "event_id": "still-water", "title": "水不動的那幾天",
         "counts": {"kept": {"name": "攔下來的人", "goal": 3, "flags": ["lantern_lit"]}}, "stages": [
             {"id": "alarm", "minutes": 2880, "signs": [{"say": "水面底下有什麼繞著船底轉。"}], "announce": "入夜以後請不要靠近石階。",
              "done_when": {"counts": ["kept"]}},
             {"id": "after", "minutes": 1440, "closing": True, "signs": [{"say": "水又開始拍石階了。"}], "announce": "石階可以走了。"}]}


class Proxy(http.server.BaseHTTPRequestHandler):
    """What Tailscale Serve does to a request, as far as the console can tell."""

    protocol_version = "HTTP/1.1"
    target, login = 0, GM
    lose = False                                      # the next write is passed on, and its answer is lost

    def _pass(self) -> None:
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        onward = http.client.HTTPConnection("127.0.0.1", self.target, timeout=30)
        try:
            onward.putrequest(self.command, self.path, skip_host=True, skip_accept_encoding=True)
            for name, value in self.headers.items():
                if not name.lower().startswith("tailscale-") and name.lower() not in ("connection", "content-length"):
                    onward.putheader(name, value)
            if self.login:
                onward.putheader("Tailscale-User-Login", type(self).login)
            if body or self.command == "POST":
                onward.putheader("Content-Length", str(len(body)))
            onward.endheaders(body or None)
            answer = onward.getresponse()
            payload = answer.read()
            if type(self).lose and self.command == "POST":
                type(self).lose = False
                return
            self.send_response_only(answer.status)
            for name, value in answer.getheaders():
                self.send_header(name, value)
            self.end_headers()
            self.wfile.write(payload)
        except OSError:
            self.send_error(502)
        finally:
            self.close_connection = True
            onward.close()

    do_GET = do_POST = do_HEAD = do_OPTIONS = _pass

    def log_message(self, *args) -> None:
        pass


class Public(http.server.BaseHTTPRequestHandler):
    def do_GET(self) -> None:
        payload = b"<!doctype html><title>public</title><p>public site"
        self.send_response_only(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Set-Cookie", "public=1; Path=/; Secure; SameSite=None")
        self.send_header("Content-Length", str(len(payload)))
        self.end_headers()
        self.wfile.write(payload)

    def log_message(self, *args) -> None:
        pass


def serve(handler, port: int, context: ssl.SSLContext) -> None:
    server = http.server.ThreadingHTTPServer(("127.0.0.1", port), handler)
    server.daemon_threads = True
    server.socket = context.wrap_socket(server.socket, server_side=True)
    threading.Thread(target=server.serve_forever, daemon=True).start()


class Demo(ConsoleCase):
    play_overrides = {"rate_limits": RateLimits(enabled=True, turns_per_day=50),
                      "consent": PlayConsent(enabled=True, version=1)}

    def runTest(self) -> None:
        pass

    def now(self) -> float:
        return time.time() + self.clock[0]

    def settings(self, **play):
        """The pack of the tests, with an event."""
        self.pack = self.base / "pack"
        if not self.pack.exists():
            shutil.copytree(PACK, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
            (self.pack / "zones/zone-a/events").mkdir()
            (self.pack / "zones/zone-a/events/still-water.yaml").write_text(json.dumps(EVENT, ensure_ascii=False), "utf-8")
        return replace(super().settings(**play), root=self.pack)

    def fill(self) -> None:
        """Players and their turns, spread over the last day."""
        self.clock = [-86400.0]
        self.support = EchoSupport()
        self.start()
        made = []
        for n, (name, zone, turns, consent) in enumerate(PEOPLE):
            client = self.player(str(100000000000000000 + n), name, zone=zone)
            if consent is not None:
                client.call("PUT", "/play/v1/me/consent", {"collect": consent},
                            headers={"Origin": "https://play.test", "X-Seed-CSRF": client.csrf})
            made.append((client, turns))
        self.people = {name: client for (name, *_), (client, _) in zip(PEOPLE, made)}
        self.login("100000000000000099")
        steps = [(client, k) for k in range(max(t for _, t in made)) for client, t in made if k < t]
        for i, (client, k) in enumerate(steps):
            self.clock[0] = -80000.0 * (1 - (i + 1) / len(steps)) ** 1.5
            self.play_turn(client, "#bell 敲響銅鐘" if i == 1 else "#bad 找潮鐘守" if i % 7 == 6 else "#look 看看四周")
        self.clock[0] = 0.0
        self.service.world.advance_clock(1530)
        self.service.post_notice("今晚十點維護，約十分鐘。")
        for client, _ in made[:3]:
            client.call("GET", "/play/v1/me")

    def usage(self) -> None:
        """Thirty days of invented model usage, and the example's prices as if they had held all along."""
        prices = json.loads((Path(__file__).resolve().parents[1] / "deploy" / "prices.example.json").read_text("utf-8"))
        for entry in prices["prices"]:
            entry["from"] = "2026-01-01"
        (self.base / "prices.json").write_text(json.dumps(prices), "utf-8")
        folder, dice = self.base / "data" / "play" / "usage", random.Random(7)
        folder.mkdir(exist_ok=True)
        text, now = "text-model-a", time.time()
        for old in folder.iterdir():
            old.unlink()

        def call(use, model=text, again=False, sent=0, back=0, **more):
            writes = model == text
            out = {"use": use, "again": again, "model": model, "n": 1, "length": 0, "error": 0, "unknown": 0,
                   "written": int(writes), "seconds": 5.0, "input": sent,
                   "cached": int(sent * dice.uniform(0.3, 0.8)) if writes else None, "output": back,
                   "reasoning": int(back * dice.uniform(0.4, 0.8)) if writes else None, **more}
            for part, whole, of, missing in (("cached", "input", "cached_input", "no_cached"),
                                             ("reasoning", "output", "reasoning_output", "no_reasoning")):
                out[of], out[missing] = (out[whole], 0) if out[part] is not None else (None, int(bool(out[whole])))
            return out
        for _ in range(1400):
            at = now - 30 * 86400 * dice.random() ** 1.3
            calls = [call("plan", sent=dice.randint(5000, 9000), back=dice.randint(200, 900)),
                     call("narration", sent=dice.randint(9000, 16000), back=dice.randint(700, 2200)),
                     call("embedding", "embedding-model-a", sent=dice.randint(40, 300), output=0),
                     call("decision", "decision-model-a", sent=dice.randint(200, 700), output=0)]
            luck = dice.random()
            if luck < 0.09:
                if luck < 0.03:
                    calls[1].update(length=1, output=4000, reasoning_output=4000)
                calls.append(call("narration", again=True, sent=dice.randint(9000, 16000), back=dice.randint(700, 2200)))
            if 0.5 < luck < 0.51:                     # the service was down for a moment
                calls.append(call("narration", again=True, error=1, unknown=1, input=None, cached=None, output=None, reasoning=None))
            if now - at > 27 * 86400:                 # the first days: a text model nobody had mapped yet
                for one in calls:
                    one["model"] = one["model"].replace(text, "an-older-model")
            voided = luck > 0.96
            if 25 * 86400 < now - at < 27 * 86400:    # nobody was there
                continue
            line = {"at": time.strftime("%Y-%m-%dT%H:00:00Z", time.gmtime(at)), "kind": "turn",
                    "zone": dice.choice(["zone-a", "zone-a", "zone-b"]), "outcome": "voided" if voided else "committed",
                    "reason": "repeat" if voided else None, "calls": calls, "unfinished": 0}
            if dice.random() < 0.05:
                line.update(kind="support", zone=None, outcome="answered", reason=None,
                            calls=[call("support", sent=dice.randint(3000, 8000), back=dice.randint(200, 600))])
            with open(folder / f"{line['at'][:10]}.jsonl", "a", encoding="utf-8") as f:
                f.write(json.dumps(line) + "\n")

    def files(self) -> dict:
        reports, events, logs = self.base / "reports", self.base / "events.jsonl", self.base / "logs"
        reports.mkdir()
        logs.mkdir()
        for day in ("2026-12-20", "2026-12-21"):
            (reports / f"{day}.md").write_text(f"# {day} 回報整理\n\n- 選項按鈕按了沒反應（示範資料）\n- <b>標籤</b> 會照原樣顯示\n",
                                               "utf-8")
        stamp = lambda ago: time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - ago))  # noqa: E731
        events.write_text("".join(json.dumps(e, ensure_ascii=False) + "\n" for e in (
            {"at": stamp(9000), "status": "down", "failing": "health"}, {"at": stamp(8700), "status": "ok", "action": "restart"})),
            "utf-8")
        (logs / "server.log").write_text(
            f"{stamp(8700)} seed-server: serving the play API at http://127.0.0.1:8765/play/v1 (2 zones)\n"
            f"{stamp(5200)} seed-server: a player's turn record could not be written: OSError\n"
            f"{stamp(1200)} seed-server: 203.0.113.9 POST /play 500 r_00000000000000aa\n", "utf-8")
        self.usage()
        (self.base / "VERSION").write_text("示範 0.2.0\n", "utf-8")
        (self.base / "backup-ok").write_text("", "utf-8")
        (self.base / "server.json").write_text(json.dumps({"play": {
            "enabled": True, "rate_limits": {"enabled": True, "turns_per_day": 50}, "consent": {"enabled": True, "version": 1}}}),
            "utf-8")
        return {"timezone": "Asia/Taipei", "confinement": "warn", "prices": str(self.base / "prices.json"), "backup": {"path": str(self.base / "backup-ok")},
                "server": {"config": str(self.base / "server.json"), "logs": str(logs),
                           "version_file": str(self.base / "VERSION")},
                "records": [{"id": "reports", "title": "玩家回報", "path": str(reports), "format": "markdown"},
                            {"id": "health", "title": "健康事件", "path": str(events), "format": "jsonl"}]}


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--port", type=int, default=8443)
    parser.add_argument("--public-port", type=int, default=8444)
    parser.add_argument("--login", default=GM)
    args = parser.parse_args()
    demo = Demo()
    demo.setUp()
    try:
        demo.fill()
        demo.console(allowed_hosts=[f"{NAME}:{args.port}"], pack=str(demo.pack), answer_seconds={"pause": 5.0, "resume": 5.0}, **demo.files())
        demo.gm.views.health = Health(f"http://127.0.0.1:{demo.port}/health", ttl=1)
        unconfined, demo.gm.views.unconfined = demo.gm.views.unconfined, []      # (a demo has no unit to be limited by)
        key, certificate = demo.base / "key.pem", demo.base / "cert.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", str(key), "-out",
                        str(certificate), "-days", "2", "-subj", f"/CN={NAME}", "-addext", f"subjectAltName=DNS:{NAME}"],
                       check=True, capture_output=True)
        context = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        context.load_cert_chain(certificate, key)
        Proxy.target, Proxy.login = demo.gm_port, args.login
        serve(Proxy, args.port, context)
        serve(Public, args.public_port, context)
        print(f"the console: https://{NAME}:{args.port}/", flush=True)
        world, whole = demo.base / "data" / "play" / "world" / "world.json", b""
        for line in sys.stdin:
            word, _, rest = line.strip().partition(" ")
            if word == "stop-server":
                demo.stop_server()
            elif word == "start-server":
                demo.start()
                demo.gm.views.health = Health(f"http://127.0.0.1:{demo.port}/health", ttl=1)
            elif word == "freeze":
                demo._stop_ticking()
            elif word == "thaw":
                demo.tick_on(demo.service)
            elif word == "later":
                demo.clock[0] += float(rest)
            elif word == "remake":
                client, paused = demo.people[rest], demo.service.paused
                demo.service.pause(False)                  # (no character is made while it is)
                demo.service.reset_character(client.player_id)
                client.call("POST", "/play/v1/character", {"name": rest})
                demo.service.pause(paused)
            elif word == "damage-turns":
                path = demo.base / "data" / "play" / "turns" / f"{demo.people[rest].player_id}.json"
                path.write_bytes(path.read_bytes()[:100])
            elif word == "lose-answer":
                Proxy.lose = True
            elif word == "no-config":
                (demo.base / "server.json").rename(demo.base / "server-away.json")
            elif word == "with-config":
                (demo.base / "server-away.json").rename(demo.base / "server.json")
            elif word == "flat-price":
                path = demo.base / "prices.json"
                prices = json.loads(path.read_text("utf-8"))
                first = {k: v for k, v in prices["prices"][0].items() if k != "overrides"}
                prices["prices"].append({**first, "from": time.strftime("%Y-%m-%d", time.gmtime())})
                prices["models"] = {first["model"]: "vendor/another"}
                path.write_text(json.dumps(prices), "utf-8")
            elif word == "damage-world":
                whole = world.read_bytes()
                world.write_bytes(whole[:200])
            elif word == "mend-world":
                world.write_bytes(whole)
            elif word == "event":
                demo.service.start_event("still-water")
                demo.service.world.advance_clock(90)
            elif word == "unconfined":
                demo.gm.views.unconfined = unconfined
            elif word == "no-usage":
                (demo.base / "data" / "play" / "usage").rename(demo.base / "usage-away")
            elif word == "login":
                Proxy.login = rest
            else:
                continue
            print(f"done: {word}", flush=True)
    except KeyboardInterrupt:
        pass
    finally:
        demo.doCleanups()
    return 0


if __name__ == "__main__":
    sys.exit(main())
