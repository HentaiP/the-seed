#!/usr/bin/env python3
"""clients/bridge3d/dev/scripted_server.py (a real seed-server, a scripted model, a pretend Discord) for the tests beside
this file, with three things more: the model takes SLOW seconds over an action that has 「#很慢」; it begins one that has
「#停住」 only once a line comes on the standard input, one for each; and a turn whose action has 「#更正」 is told voided first
and turns out to be committed, as when the server could not read back what it had written (RFC-0004 §2.5). Same arguments."""

import sys
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True
sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "bridge3d" / "dev"))
import scripted_server  # noqa: E402

SLOW = 3.0
GO_ON = threading.Semaphore(0)                          # one for every line that came
TOLD_VOIDED = 0.6                                       # seconds between the two, for a client to hear the first


def corrected_later(service) -> None:
    world, real = service.world, service.world.act

    def act(*args, **kw):
        result = real(*args, **kw)                      # the engine committed it
        turn = next((t for t in service.turn_index.values() if t.rec["status"] == "running" and "#更正" in (t.rec.get("action") or "")), None)
        if turn is not None:
            with service.lock:
                service._void(turn, "internal")
            time.sleep(TOLD_VOIDED)
        return result
    world.act = act


class SlowModel(scripted_server.ScriptedModel):
    def chat_json(self, messages, schema, name, temperature=None):
        last = next((m["content"] for m in reversed(messages) if m["role"] == "user"), "")
        found = scripted_server.TALK.findall(last)
        if found and "#很慢" in found[-1][1]:
            time.sleep(SLOW)
        if found and "#停住" in found[-1][1] and name == "turn_plan":
            GO_ON.acquire(timeout=60)
        return super().chat_json(messages, schema, name, temperature)


def go_on() -> None:
    for _ in sys.stdin:
        GO_ON.release()


def main() -> int:
    threading.Thread(target=go_on, daemon=True).start()
    checkout = Path(sys.argv[sys.argv.index("--checkout") + 1]).resolve()
    sys.path[:0] = [str(p) for p in [*sorted((checkout / "sdk" / "python").glob("*/src")), checkout / "server" / "seed-server" / "src"]]
    import theseed_server.app as app_module
    start = app_module.start

    def started(*args, **kw):
        server, app, more = start(*args, **kw)
        corrected_later(app.play)
        return server, app, more
    app_module.start = started
    scripted_server.ScriptedModel = SlowModel
    return scripted_server.main()


if __name__ == "__main__":
    sys.exit(main())
