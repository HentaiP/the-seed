#!/usr/bin/env python3
"""A real seed-server with a scripted model and a pretend Discord, for trying a 3D scene on your own machine.

    python3 clients/bridge3d/dev/scripted_server.py --checkout CHECKOUT --pack PACK --data DIR \\
        --origin http://127.0.0.1:8790 [--port 8791] [--open ZONE_ID ...] [--return-path PATH ...] [--scenes-file SCENES.json] [--delay 1.5]

CHECKOUT is a checkout of this repository that has the play API (server/seed-server, sdk/python); it and PACK are only
read. DIR is the one writable directory. The engine is the real one: it validates and commits every turn, keeps the
players' state and streams the result. Only two things are pretended: the text model (`ScriptedModel`: fixed sentences,
no network, no key) and Discord (`PretendDiscord`: the page `serve.py` shows). So a time measured here is the engine's and
the transport's, never a model's: `--delay` is how long each of the two model calls of a turn waits.

With --open, only those zones are open to travel (the first one is where players start). With --return-path, a sign-in may
end on that page (`play.auth.return_paths`; the checkout has to know it). With --scenes-file, the story is told where the scene
says that its characters are (`play.scenes_file`). Listens on 127.0.0.1 only.
"""

from __future__ import annotations

import argparse
import json
import re
import signal
import sys
import threading
import time
from pathlib import Path

sys.dont_write_bytecode = True                  # the checkout is only read

PLAYERS = {"user-a": ("100000000000000001", "Aria"), "user-b": ("100000000000000002", "阿樹")}
TALK = re.compile(r"我對(.{1,40}?)說：「(.*)」")
#: scenes in turn, never two alike in a row: the engine refuses a scene that repeats the last one
SCENES = ["風從屋簷下穿過，帶著一點煙和濕木頭的味道，遠處有人把門閂推上。", "鐵器敲擊的聲音停了一拍，又接著響起來，石牆把回音送得很遠。",
          "雲影慢慢移過地面，一隻鳥停在旗桿上，歪著頭往這邊看。", "爐火劈啪一聲，火星落在石板上，很快就暗了下去。",
          "一輛空車從路口經過，輪子壓過碎石，趕車的人打了個呵欠。", "水滴從簷角落進木桶，一下一下，數得出來。",
          "幾個孩子追著跑過，笑聲轉過街角就聽不見了。", "午後的光斜斜照進來，灰塵在光裡慢慢地飄。"]
LINES = ["你說的我聽見了。先把腳下的路看清楚，再問遠的事。", "這件事說來話長，你先坐下，我慢慢講。", "嗯。上一個這樣問我的人，後來自己找到答案了。",
         "別急。天黑以前，這裡沒有人趕你走。"]


class ScriptedModel:
    """Answers the engine's two calls of a turn (the plan, then the scene) with fixed text of the right shape. The
    character the action speaks to appears and says one line, when the engine offers that character."""

    def __init__(self, capability, parse, delay: float):
        self._capability, self._parse, self.delay = capability, parse, delay
        self.lock, self.count = threading.Lock(), 0

    def capabilities(self):
        return self._capability(configured=True)

    def chat_json(self, messages, schema, name, temperature=None):
        time.sleep(self.delay)
        asked = None
        for message in reversed(messages):
            if message["role"] == "user" and (found := TALK.findall(message["content"])):
                asked = found[-1][0]                  # the last one written: this turn's action
                break
        props = schema["properties"]
        if name == "turn_plan":
            cast = props["on_stage"]["items"].get("enum", [])
            answer = {"player_intent": "與人交談" if asked else "四處看看", "beat": "回應玩家的行動", "progress": "日常互動",
                      "on_stage": [asked] if asked in cast else [], "set_flags": []}
        else:
            with self.lock:
                self.count += 1
                n = self.count
            cast = props["present"]["items"].get("enum", []) if props["present"].get("maxItems") else []
            on = [asked] if asked in cast else []
            answer = {"narration": SCENES[n % len(SCENES)], "present": on,
                      "dialogue": [{"speaker": asked, "line": LINES[n % len(LINES)]}] if on else [],
                      "choices": ["追問剛才那句話", "道謝後離開", "看看四周"][:3]}
            if "set_flags" in props:
                answer["set_flags"] = []
        return self._parse(json.dumps(answer, ensure_ascii=False))


def pretend_discord(base, refused, member):
    """Discord as `serve.py`'s sign-in page plays it: the code is the player picked there."""

    class PretendDiscord(base):
        def authorize_url(self, *, state, code_challenge, redirect_uri):
            return f"/__sign_in?state={state}"

        def exchange_code(self, code, code_verifier, redirect_uri):
            if code not in PLAYERS:
                raise refused("no such player")
            return code

        def current_user(self, access_token):
            return PLAYERS[access_token][0]

        def guild_member(self, user_id):
            return next((member(name) for uid, name in PLAYERS.values() if uid == user_id), None)

    return PretendDiscord()


def main(argv=None) -> int:
    ap = argparse.ArgumentParser(description="A real seed-server with a scripted model, on 127.0.0.1.")
    ap.add_argument("--checkout", type=Path, required=True, help="a checkout with the play API (only read)")
    ap.add_argument("--pack", type=Path, required=True, help="the world pack root (only read)")
    ap.add_argument("--data", type=Path, required=True, help="the one writable directory")
    ap.add_argument("--origin", required=True, help="the origin of the page (serve.py's address)")
    ap.add_argument("--port", type=int, default=8791)
    ap.add_argument("--open", action="append", default=[], metavar="ZONE_ID", help="only these zones are open to travel")
    ap.add_argument("--return-path", action="append", default=[], metavar="PATH", help="a page a sign-in may end on")
    ap.add_argument("--scenes-file", type=Path, help="the scenes.json of the shell page, for where its characters are")
    ap.add_argument("--presence", action="append", default=[], metavar="SCENE=ZONE_ID,…", help="players see each other in this scene (play.presence)")
    ap.add_argument("--names", action="store_true", help="with --presence: who lets it be read is named to whoever stands beside them")
    ap.add_argument("--delay", type=float, default=1.5, help="seconds each pretended model call takes (two per turn)")
    args = ap.parse_args(argv)
    checkout = args.checkout.resolve()
    sources = sorted((checkout / "sdk" / "python").glob("*/src")) + [checkout / "server" / "seed-server" / "src"]
    sys.path[:0] = [str(p) for p in sources]
    from theseed.llm import parse_model_json
    from theseed.llm.contracts import Capability
    from theseed.world import zones_of_pack
    from theseed_server.app import start
    from theseed_server.play_discord import Discord, DiscordRefused, Member
    from theseed_server.settings import PlayAuth, PlaySettings, PlayTravel, Settings

    pack = args.pack.resolve()
    closed: tuple[str, ...] = ()
    if args.open:
        zones = set(zones_of_pack(pack)[0])
        if unknown := sorted(set(args.open) - zones):
            ap.error(f"the pack has no zone {', '.join(unknown)}")
        closed = tuple(sorted(zones - set(args.open)))
    if args.presence:
        from theseed_server.settings import PlayPresence, PresenceScene
        scenes = tuple((code, PresenceScene(tuple(zone.split(",")), (-5000.0, -5000.0, 5000.0, 5000.0))) for code, _, zone in (x.partition("=") for x in args.presence))
        seen = {"presence": PlayPresence(True, scenes, max_people=20, names=args.names)}
    else:
        seen = {}                                               # (an older checkout has no such key)
    pages = {"return_paths": tuple(args.return_path)} if args.return_path else {}      # (an older checkout has no such key)
    more = {"scenes_file": str(args.scenes_file.resolve())} if args.scenes_file else {}
    settings = Settings(root=pack, data=args.data.resolve(), checkout=checkout, port=args.port,
                        allowed_origins=(args.origin,), play=PlaySettings(
                            enabled=True, trusted_proxies=("127.0.0.1",), travel=PlayTravel(closed), **more, **seen,
                            auth=PlayAuth("1", "1", f"{args.origin}/play/v1/auth/callback", "/", **pages))).check()
    model = ScriptedModel(Capability, parse_model_json, args.delay)
    server, app, _ = start(settings, log=sys.stderr, play={
        "discord": pretend_discord(Discord, DiscordRefused, Member), "models": model, "support": None})
    for name in (signal.SIGTERM, signal.SIGINT):
        signal.signal(name, lambda *_: threading.Thread(target=server.shutdown, daemon=True).start())
    print(f"scripted seed-server: http://127.0.0.1:{server.server_address[1]}/play/v1 for {args.origin}", flush=True)
    try:
        server.serve_forever(poll_interval=0.2)
    finally:
        server.server_close()
        app.close()
    return 0


if __name__ == "__main__":
    sys.exit(main())
