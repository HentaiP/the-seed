#!/usr/bin/env python3
"""The findings of the security reviews of 2026-12-22 and 23 (RFC-0004 §2.3 to §2.12): that players are kept apart, what a name does to the turns
of others (nothing), what a void gives back, files a stopped write left, sign-ins of others, a backup put back without
saying so, the withdrawals the erasure log keeps, and what the opening card shows."""

from __future__ import annotations

import ast
import contextlib
import errno
import io
import itertools
import json
import os
import shutil
import subprocess
import sys
import threading
import time
import traceback
import unittest
import urllib.error
import uuid
from dataclasses import replace
from pathlib import Path
from types import SimpleNamespace
from unittest import mock

HERE = Path(__file__).resolve().parent
sys.path.insert(0, str(HERE))

import test_play  # noqa: E402
from test_play import EchoSupport, PlayCase, header, plan, scene  # noqa: E402

from theseed_server import play as play_module, play_http, play_outside  # noqa: E402
from theseed.world import opening_text  # noqa: E402
from theseed_server.play import OPENING_INTRO_CHARS, PlayError, PlayService  # noqa: E402
from theseed_server.settings import PlayConsent, PlaySettings, RateLimits  # noqa: E402

class SecurityCase(PlayCase):

    def create(self, client, name: str):
        return client.call("POST", "/play/v1/character", {"name": name})

    def voided(self, client, action: str) -> str:
        turn = self.play_turn(client, action)
        self.assertEqual(turn["status"], "voided", turn)
        return turn["error"]["code"]

    def left(self, client) -> int:
        return client.call("GET", "/play/v1/session")[3]["session"]["limits"]["turns_remaining_today"]


# --------------------------------------------------------------------------- M1: what a name does to others


class NameOfAnotherTests(SecurityCase):
    """RFC-0003 §2.4, RFC-0004 §2.4: a name is refused for its form, for being reserved or taken, and for nothing else; and
    whatever name somebody took, it does nothing to anybody else's turns."""

    def test_only_a_reserved_name_is_refused(self):
        self.start(reserved_names=("引路人",))
        a = self.login("1001")
        for name in ("老船家", "NPC-Harbor-Keeper", "ｇｍ", "admin", "System", "引路人"):
            with self.subTest(name):
                self.service.name_failures.events.clear()
                error = self.assert_error(self.create(a, name), 422, "invalid_name")
                self.assertEqual(error["details"], {"reason": "reserved"})
        for n, name in enumerate(("老船", "拿起", "看著", "石燈港", "晨星")):       # a piece of an NPC's name, words, a place
            with self.subTest(name):
                self.assertEqual(self.create(self.login(f"20{n:02d}"), name)[0], 201)

    def test_a_players_file_that_cannot_be_read_back_is_no_name_taken(self):
        from theseed.session.shared import PlayerFileUnknown
        self.start()
        a = self.login("1001")
        with mock.patch.object(self.service.world, "add_player", side_effect=PlayerFileUnknown("x")):
            self.assert_error(self.create(a, "阿石"), 503, "server_busy")
        self.assertEqual(sum(map(len, self.service.name_failures.events.values())), 0)
        self.assertEqual(self.create(a, "阿石")[0], 201)

    def test_no_character_is_made_while_the_world_is_paused(self):
        """A backup is taken then: a character made meanwhile could be in one of its two files alone."""
        self.start()
        a, b = self.player("1001", "阿石"), self.login("1002")
        self.service.pause()
        self.assert_error(self.create(b, "小滿"), 503, "world_paused")
        self.assert_error(self.create(a, "晨星"), 409, "character_exists")
        self.assertEqual((set(self.service.world.players), self.service.players[b.player_id]["character"]), ({a.player_id}, None))
        self.service.pause(False)
        self.assertEqual(self.create(b, "小滿")[0], 201)

    def test_a_character_the_world_does_not_hold_is_made_anew(self):
        """As a backup taken while it was made leaves it: in players.json, and no player of the world. The player makes it
        again themselves, by the same name or another; whoever else's name it is stays theirs."""
        for name in ("小滿", "小雨"):
            with self.subTest(name):
                shutil.rmtree(self.base / "data", True)
                self.start()
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                self.stopper()
                (self.base / "data" / "play" / "world" / "players" / f"{b.player_id}.json").unlink()
                self.start()
                self.assert_error(b.call("GET", "/play/v1/me"), 404, "no_character")
                self.assert_error(self.act(b, "#look 看看"), 409, "no_character")
                self.assert_error(self.create(b, "阿石"), 409, "name_taken")
                self.assertEqual(self.create(b, name)[0], 201)
                self.assert_error(self.create(b, name), 409, "character_exists")
                self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
                self.restart()
                self.assertEqual([c.call("GET", "/play/v1/me")[3]["me"]["character"]["name"] for c in (a, b)], ["阿石", name])
                self.stopper()

    def test_a_character_made_anew_begins_with_nothing_of_the_one_before(self):
        """The turn records left of it go first, with the ids they are matched by, and the erasure log says so: written
        before the new character is, so what cannot be written makes none."""
        outside = self.base / "outside"
        outside.mkdir()
        self.play_overrides = {"erasure_log": str(outside / "erasures.jsonl")}
        self.start()
        self.model.scripts["#bad"] = (plan("敲鐘", ["沒有這個人"]), scene("鐘響了。"))
        b, cid = self.player("1002", "小滿"), str(uuid.uuid4())
        old = self.act(b, "#bad 敲鐘", cid)[3]["turn"]["id"]
        self.assertEqual(self.wait_turn(b, old)["status"], "voided")
        self.stopper()
        play = self.base / "data" / "play"
        (play / "world" / "players" / f"{b.player_id}.json").unlink()
        path = play / "turns" / f"{b.player_id}.json"
        left = [{"zone": "zone-a", "created_at": self.clock[0], "planner_added": 2}]
        path.write_text(json.dumps({**json.loads(path.read_text("utf-8")), "earlier": left}), "utf-8")
        self.start()
        self.assertEqual(self.service.earlier, {b.player_id: left})
        with mock.patch.object(self.service, "_append_erasure", side_effect=OSError("disk full")):
            self.assert_error(self.create(b, "小雨"), 503, "server_busy")
        self.assertNotIn(b.player_id, self.service.world.players)
        self.assertEqual(self.create(b, "小雨")[0], 201)
        self.assertEqual((b.call("GET", "/play/v1/turns")[3]["items"], self.service.earlier), ([], {}))
        self.assertNotIn("earlier", json.loads(path.read_text("utf-8")))
        self.assertEqual(self.act(b, "#look 看看", cid)[0], 202)                # the id is of no turn any more
        self.assertIn("reset", (outside / "erasures.jsonl").read_text("ascii"))

    def test_a_name_picked_to_be_in_everybodys_turns_does_nothing_to_them(self):
        """The three reviews' attacks at once: names that are words, pieces of two words and of an NPC's name, held by the
        victim's action, the narration, a speaker's name and the choices. Every turn commits at its first writing,
        nothing is left out, and no cap moves."""
        self.start()
        victim = self.player("1001", "阿石")
        for n, name in enumerate(("老船", "拿起", "手中", "中的", "你發")):
            owner = self.player(f"300{n}", name)
            self.assertEqual(self.play_turn(owner, "#look 看看")["status"], "committed")
        story = scene("老船家拿起手中的燈，你發現霧散了。", ["老船家"], [("老船家", "拿起燈，跟我來。")])
        self.model.scripts["#lamp"] = (plan("拿燈", ["老船家"]), dict(story, choices=["拿起手中的燈", "問老船家", "回頭"]))
        for _ in range(45):
            before = len(self.model.calls)
            turn = self.play_turn(victim, "#lamp 我拿起手中的燈，問老船家：你發現了嗎？")
            self.assertEqual((turn["status"], turn["suggestions"], len(self.model.calls) - before),
                             ("committed", ["拿起手中的燈", "問老船家", "回頭"], 2))
        self.assertEqual(self.service.voids.remaining(victim.player_id, self.clock[0]), 60)
        self.assertNotIn("written again", self.log.getvalue())

    def test_a_record_of_a_turn_the_old_gate_voided_is_still_read(self):
        self.start()
        a = self.player("1001", "阿石")
        self.model.scripts["#bad"] = (plan("敲鐘", [], ["no_such_flag"]), scene("鐘響了。"))
        voided = self.play_turn(a, "#look 看看")
        self.stopper()
        path = self.base / "data" / "play" / "turns" / f"{a.player_id}.json"
        data = json.loads(path.read_text("utf-8"))
        old = dict(data["turns"][0], id="t_" + "0" * 32, seq=2, status="voided", void_reason="other_player", narration=None,
                   suggestions=None, commit_mark=None, client_turn_id=str(uuid.uuid4()),
                   error={"code": "rule_violation", "message": "這個行動不符合世界規則。"})
        data["turns"].append(old)
        data["seq"] = 2
        path.write_text(json.dumps(data, ensure_ascii=False), "utf-8")
        self.start()
        shown = a.call("GET", "/play/v1/turns")[3]["items"]
        self.assertEqual({t["status"] for t in shown}, {"committed", "voided"})
        self.assertNotIn("other_player", json.dumps(shown))
        self.assertEqual(self.play_turn(a, "#look 再看看")["status"], "committed")
        self.assertTrue(voided["id"])

    def test_the_setting_that_does_nothing_any_more_is_said_and_stops_nothing(self):
        self.start(name_guard_window=0)
        self.assertEqual(self.log.getvalue().count("play.name_guard_window has no effect"), 1)
        self.restart()
        self.assertNotIn("name_guard_window", self.log.getvalue())


class IsolationTests(SecurityCase):
    """RFC-0003 §2.3, §2.4, the one line that keeps players apart: nothing of another player's is in any request a model
    gets for a player: of the planner, the writer, a narration asked for again, what the NPCs recall (its embeddings and
    the choice of it), a day's end, or support; nor in what everybody reads. Each player leaves a mark of their own wherever
    they can leave one."""

    MARKS = {"1001": "霜十七", "1002": "鯨九三", "1003": "夜六二"}
    #: every place the server's path has that names a method of a model, or one of the steps that hand a model its input
    #: (HANDS_ON): module, function -> what stands there, as `mentions` writes it, how often. The kinds of request they
    #: make are REQUESTS. A new one is written here, with a turn or a message in `test_no_request_holds_anything_of_
    #: another_players` that goes through it: each call has to be met there, one by one
    PLACES = {
        ("theseed.session.engine", "Session.__init__"): {"'chat_json'": 1},          # whether what it is given is a model
        ("theseed.session.engine", "Session._plan"): {"chat_json()": 1},
        ("theseed.session.engine", "Session._act"): {"_plan()": 1, "chat_json()": 1},
        ("theseed.session.engine", "Session._asked_together"): {"ask_ahead()": 1},
        ("theseed.memory.ahead", "TurnVectors._made"): {"embed()": 1},
        ("theseed.session.flagcheck", "did_it"): {"evaluate()": 1},                  # a flag is asked of once more
        ("theseed.session.donecheck", "tells_it"): {"evaluate()": 1},
        ("theseed.session.engine", "Session._fight_text"): {"chat_json()": 1},
        ("theseed.memory.stores", "_StoreLogic.recall"): {"_similarity()": 1, "_decide()": 1},
        ("theseed.memory.stores", "_StoreLogic._decide"): {"evaluate()": 1},
        ("theseed.llm.decision", "TextBackedDecision.evaluate"): {"chat_json()": 1},
        ("theseed_server.play", "DeadlineText.chat_json"): {"chat_json()": 1},
        ("theseed_server.play", "DeadlineDecision.evaluate"): {"evaluate()": 1},
        ("theseed_server.play", "DeadlineEmbedding.embed"): {"embed()": 1},
        ("theseed_server.play_usage", "_Text.chat_json"): {"chat_json()": 1},
        ("theseed_server.play_usage", "_Decision.evaluate"): {"evaluate()": 1},
        ("theseed_server.play_usage", "_Embedding.embed"): {"embed()": 1},
        ("theseed_server.play", "PlayService._reply"): {"support.answer()": 1},
        ("theseed_server.play_support", "ModelSupport.answer"): {"chat_json()": 1}}
    REQUESTS = {"turn_plan", "turn", "decision", "embedding", "support_reply"}
    #: ... and those no server goes through: a store in memory alone (the server's is `SqliteStore`)
    ELSEWHERE = {("theseed.memory.stores", "InMemoryStore._vectors"): {"_embedded_in()": 1},
                 # ... and what a recall asks by itself: a turn's vectors are asked for before its recalls begin (`TurnVectors`),
                 # which find them held and send nothing (`sdk/python/tests/test_memory_ahead.py`)
                 ("theseed.memory.stores", "_StoreLogic._similarity"): {"embed()": 1, "_vectors()": 1},
                 ("theseed.memory.stores", "_StoreLogic.to_compare"): {"_vectors()": 1},
                 ("theseed.memory.stores", "_StoreLogic.keep_vectors"): {"_vectors()": 1},
                 ("theseed.memory.stores", "_embedded"): {"embed()": 1},
                 ("theseed.memory.stores", "_embedded_in"): {"_embedded()": 1},
                 ("theseed.memory.stores", "SqliteStore._vectors"): {"_embedded_in()": 1}}
    #: the one of those called where another is met
    HELD = {("theseed.memory.stores", "_StoreLogic.recall", "_similarity()")}
    #: packages no server imports (`test_what_is_left_out_of_the_scan_is_no_part_of_a_server`): the GM console is a
    #: process of its own, and asks no model anything
    APART = ("theseed.probe", "theseed.cli", "theseed_gm")
    HANDS_ON = {"_plan", "ask_ahead", "_similarity", "_decide", "_vectors", "_embedded", "_embedded_in"}
    #: the modules that speak HTTP at all: a request to a model is made nowhere else
    #: (play_presence.py: the players' WebSockets, which its hub is handed and never opens)
    NETWORK = {"theseed.llm.client", "theseed_server.app", "theseed_server.play_discord", "theseed_server.play_presence"}

    @staticmethod
    def sources():
        """(dotted name, path) of every module below a `src/` of the SDK and the server."""
        for src in sorted([*test_play.REPO.glob("sdk/python/*/src"), *test_play.REPO.glob("server/*/src")]):
            for path in sorted(src.rglob("*.py")):
                yield ".".join(path.relative_to(src).with_suffix("").parts).removesuffix(".__init__"), path

    @classmethod
    def mentions(cls):
        """(module, function, what, node) of each place that names a method of a model (`theseed.llm.contracts`: one a new
        contract adds is looked for too) or a step of HANDS_ON: `x()` where it is called, `x` where it is only taken (kept
        for later, handed on, imported), `'x'` where its name is a text (`getattr`). The place is the outermost function,
        with its class. A name put together from pieces is not seen."""
        contracts = next(path for module, path in cls.sources() if module == "theseed.llm.contracts")
        wanted = cls.HANDS_ON | {step.name for node in ast.parse(contracts.read_text("utf-8")).body
                                 if isinstance(node, ast.ClassDef) and any(getattr(b, "id", "") == "Protocol" for b in node.bases)
                                 for step in node.body if isinstance(step, ast.FunctionDef)} - {"capabilities"}

        def named(node) -> str | None:
            if isinstance(node, ast.Attribute):
                owner = getattr(node.value, "attr", getattr(node.value, "id", None))
                return node.attr if node.attr in wanted else "support.answer" if (owner, node.attr) == ("support", "answer") else None
            return node.id if isinstance(node, ast.Name) and node.id in wanted else None

        def look(node, where, called=None):
            what = named(node)
            if what is not None:
                yield where, what + ("()" if called is not None else ""), called or node
            elif isinstance(node, ast.Constant) and node.value in wanted:
                yield where, repr(node.value), node
            elif isinstance(node, ast.alias) and node.name in wanted:
                yield where, node.name, node
            inside = isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)) and (
                not where or where[1] == "class")
            here = ((f"{where[0]}.{node.name}" if where else node.name), "class" if isinstance(node, ast.ClassDef) else "def") \
                if inside else where
            for child in ast.iter_child_nodes(node):
                yield from look(child, here, node if isinstance(node, ast.Call) and child is node.func else None)
        for module, path in cls.sources():
            if not module.startswith(cls.APART):
                for where, what, node in look(ast.parse(path.read_text("utf-8")), ()):
                    yield module, where[0] if where else "", what, node, path

    def test_every_place_that_asks_a_model_is_met_by_these_tests(self):
        found: dict = {}
        for module, where, what, _, _ in self.mentions():
            held = found.setdefault((module, where), {})
            held[what] = held.get(what, 0) + 1
        self.maxDiff = None
        self.assertEqual(found, {**self.PLACES, **self.ELSEWHERE})
        speaks = {module for module, path in self.sources() if not module.startswith(self.APART)
                  for node in ast.walk(ast.parse(path.read_text("utf-8")))
                  for name in ([a.name for a in node.names] if isinstance(node, ast.Import)
                               else [f"{node.module}.{a.name}" for a in node.names] if isinstance(node, ast.ImportFrom) else [])
                  if name.startswith(("urllib.request", "http.client", "http.server", "socket", "ssl", "requests", "httpx", "aiohttp"))}
        self.assertEqual(speaks, self.NETWORK)

    def test_what_is_left_out_of_the_scan_is_no_part_of_a_server(self):
        found = subprocess.run([sys.executable, "-c", "import sys; import theseed_server.app, theseed_server.play, "
                                "theseed_server.play_support, theseed_server.play_admin; print(*sys.modules)"],
                               env={**os.environ, "PYTHONPATH": os.pathsep.join(p for p in sys.path if p)}, capture_output=True, text=True)
        self.assertEqual(found.returncode, 0, found.stderr)
        self.assertIn("theseed.session.engine", found.stdout.split())
        self.assertEqual([m for m in found.stdout.split() if m.startswith(self.APART)], [])

    @staticmethod
    def stack_of(met: set) -> None:
        """Add where every function now on this thread's stack stands: the file, and the piece of it being carried out."""
        frame = sys._getframe(1)
        while frame is not None:
            spot = next(itertools.islice(frame.f_code.co_positions(), frame.f_lasti // 2, None), None)
            if spot is not None and None not in spot:
                met.add((frame.f_code.co_filename, *spot))
            frame = frame.f_back

    def test_no_request_holds_anything_of_another_players(self):
        from theseed.llm import FakeEmbedding, ModelSet, TextBackedDecision
        from theseed_server.play_support import ModelSupport
        story, asked, failing, undone = self.model, [], [], []
        met: set = set()                          # where the program stood whenever a model was asked

        class Recorder:
            def capabilities(self):
                return story.capabilities()

            def chat_json(self, messages, schema, name, temperature=None):
                asked.append((name, json.dumps([messages, schema], ensure_ascii=False)))
                IsolationTests.stack_of(met)
                if name == "decision":
                    return {key: {"yes": key != "undone" or bool(undone and undone.pop())} for key in schema["properties"]}
                if name == "support_reply":
                    return {"reply": f"收到：{messages[-1]['content']}"}
                reply = story.chat_json(messages, schema, name, temperature)
                return {"narration": 1} if name == "turn" and failing and failing.pop() else reply

        bounded = play_module._DeadlineModel._bounded

        def noted(model, fn, *name, **more):                     # a turn's call goes on in a thread of its own: who asked is seen here
            IsolationTests.stack_of(met)
            if isinstance(model, play_module.DeadlineEmbedding):
                asking.update(frame.name for frame in traceback.extract_stack())
            return bounded(model, fn, *name, **more)

        asking: set = set()                       # the functions an embedding request came from

        class Vectors(FakeEmbedding):
            def embed(self, texts):
                asked.append(("embedding", json.dumps(texts, ensure_ascii=False)))
                IsolationTests.stack_of(met)
                return super().embed(texts)
        recorder = Recorder()
        self.model = ModelSet(text=recorder, decision=TextBackedDecision(recorder), embedding=Vectors())
        self.support = ModelSupport(recorder, "你是測試用的嚮導。")
        self.play_overrides = {**self.play_overrides, "check_flags": True}
        patched = mock.patch.object(play_module._DeadlineModel, "_bounded", noted)
        patched.start()
        self.addCleanup(patched.stop)
        pack, settings = self.base / "pack", self.settings               # (with somebody to fight in it)
        shutil.copytree(test_play.PACK, pack, ignore=shutil.ignore_patterns("__pycache__"))
        (pack / "zones" / "zone-a" / "foes.json").write_text(json.dumps({
            "schema": "the-seed/foes/v1", "hero": {"level": 1, "hp": 9, "attack": 9, "wields": "一把短劍"}, "wakes": "你醒來。", "foes": [
                {"id": "crab", "name": "石蟹", "level": 1, "hp": 1, "won": "石蟹縮回水裡。", "moves": [{"id": "pinch", "tell": "石蟹張開大螯。", "hit": 1}]}]},
            ensure_ascii=False), "utf-8")
        self.settings = lambda **play: replace(settings(**play), root=pack)
        self.start()
        clients = []
        for n, (user, mark) in enumerate(self.MARKS.items()):
            client = self.login(user, nick=f"暱稱{mark}")
            self.assertEqual(client.call("POST", "/play/v1/character", {"name": f"名{mark}", "appearance": f"披著{mark}的斗篷"})[0], 201)
            story.scripts[f"#tell{n}"] = (plan(f"把{mark}的事說給船家聽", ["老船家"]),
                                          scene(f"你說起{mark}，船家慢慢點頭。", ["老船家"], [("老船家", f"{mark}，我記得。")]))
            clients.append(client)
        kinds: dict[str, int] = {}

        def check(client, do):
            asked.clear()
            do()
            self.assertTrue(asked)
            for name, said in asked:
                kinds[name] = kinds.get(name, 0) + 1
                for user, mark in self.MARKS.items():
                    if user != client.user:
                        self.assertNotIn(mark, said, name)
                for other in clients:
                    if other is not client:
                        self.assertNotIn(other.player_id, said, name)

        def read(client):
            """What everybody reads, and what the player reads of themselves: every GET of the API, its streams too. A new
            one is read here (a turn's `passages`, the NPCs met and `here` are in these)."""
            turns, box = (client.call("GET", f"/play/v1/{of}")[3]["items"] for of in ("turns", "support/messages"))
            paths = {"session": "session", "character": "character", "me": "me", "npcs": "npcs", "world": "world",
                     "announcements": "announcements", "turns": "turns", "turn": f"turns/{turns[0]['id']}",
                     "turn_events": f"turns/{turns[0]['id']}/events", "messages": "support/messages",
                     "message": f"support/messages/{box[-1]['id']}",
                     "message_events": f"support/messages/{box[-1]['id']}/events"}
            # (`presence` is a WebSocket, off here: what it says of another player is `test_play_presence.py`'s)
            self.assertEqual({*paths, "presence"}, {kind for _, kind, methods in play_http.ROUTES if "GET" in methods})
            told = {}
            for kind, path in paths.items():
                status, _, told[kind] = self.events(client, f"/play/v1/{path}") if kind.endswith("_events") else \
                    client.call("GET", f"/play/v1/{path}")[:2] + client.call("GET", f"/play/v1/{path}")[3:]
                self.assertEqual(status, 200, path)
                said = json.dumps(told[kind], ensure_ascii=False)
                for user, mark in self.MARKS.items():
                    if user != client.user:
                        self.assertNotIn(mark, said, path)
                for other in clients:
                    if other is not client:
                        self.assertNotIn(other.player_id, said, path)
            own = self.MARKS[client.user]               # (what is looked at does hold what the player's own turns said)
            self.assertIn({"kind": "line", "name": "老船家", "text": f"{own}，我記得。"},
                          [p for turn in told["turns"]["items"] for p in turn.get("passages") or ()])
            self.assertEqual((told["npcs"]["npcs"], told["world"]["here"]["zone"]), ([{"name": "老船家"}], "zone-a"))

        def tell(n, client):
            mark = self.MARKS[client.user]
            self.assertEqual(self.play_turn(client, f"#tell{n} 我告訴船家{mark}埋在石板下")["status"], "committed")
        for rounds in range(3):
            for n, client in enumerate(clients):
                failing[:] = [True]                                # its first narration is refused: a second request
                check(client, lambda: tell(n, client))
                self.assertGreaterEqual(sum(name == "turn" for name, _ in asked), 2)
                own = self.MARKS[client.user]
                if rounds:                                         # (the marks do travel: to their own player alone)
                    self.assertTrue(any(own in said for name, said in asked if name == "decision"), "recalled")
                check(client, lambda: self.play_turn(client, "#bell 敲鐘" if rounds == 0 else "#look 看看"))
                if rounds == 0 and n == 0:                         # (the bell is rung once: its flag was asked of, with what came before)
                    self.assertTrue(any("玩家這一回合寫的" in said and own in said for name, said in asked if name == "decision"), "the flag")
                if rounds == 0:                                    # a step that is found not done, whose text says it is: that is asked of, twice
                    undone[:] = [True]
                    story.scripts["#lamp"] = (plan("點燈", [], ["lantern_lit"]), scene("燈亮了。"))
                    check(client, lambda: self.assertIn("（這件事還沒有完成。）", self.play_turn(client, f"#lamp 我把{own}的燈點亮")["narration"]))
                    self.assertEqual(sum("燈亮了。" in said and own in said for name, said in asked if name == "decision"), 2)
                story.scripts["！！！"] = story.scripts["#look"]
                for blow in ("我攻擊石蟹！！！", "攻擊！！！"):
                    check(client, lambda: self.assertEqual(self.play_turn(client, blow)["status"], "committed"))
                    self.assertEqual([name for name, _ in asked], ["turn"])
                check(client, lambda: self.assertEqual(
                    VoidCapTests.ask(self, client, f"還有誰知道{own}？")["reply"], f"收到：還有誰知道{own}？"))
                read(client)
            self.service.world.advance_clock(24 * 60)              # each NPC's memories are put in order by the next turn
            self.restart()
        self.service.move_player(clients[0].player_id, "zone-b")
        check(clients[0], lambda: self.play_turn(clients[0], "#look 看看"))
        self.assertTrue(clients[0].call("GET", "/play/v1/announcements")[3]["items"])          # (somebody rang the bell)
        self.assertEqual(set(kinds), self.REQUESTS)
        self.assertFalse(any(function == "_similarity" for function in asking), "a recall asked by itself")
        for module, where, what, node, path in self.mentions():        # each call by itself, not its function or its kind
            if what.endswith("()") and (module, where) not in self.ELSEWHERE and (module, where, what) not in self.HELD:
                first, last = (node.lineno, node.col_offset), (node.end_lineno, node.end_col_offset)
                self.assertTrue(any(file == str(path) and first <= (line, column) and (end, end_column) <= last
                                    for file, line, end, column, end_column in met), f"never met: {what} in {module} {where}")


class ResetWaitsTests(SecurityCase):
    def test_a_reset_takes_no_new_turn_and_waits_for_the_one_in_progress(self):
        self.start()
        a = self.player("1001", "阿石")
        started, release = self.model.hold("#look")
        tid = self.act(a, "#look 看看")[3]["turn"]["id"]
        self.assertTrue(started.wait(60))
        box: list = []
        thread = threading.Thread(target=lambda: box.append(self.service.reset_character(a.player_id)), daemon=True)
        thread.start()
        deadline = time.monotonic() + 10
        while a.player_id not in self.service.busy and time.monotonic() < deadline:
            time.sleep(0.01)
        self.assertTrue(thread.is_alive())
        self.assertEqual(self.player("1002", "小滿").user, "1002")                # nobody else waits for it
        release.set()
        thread.join(15)
        self.assertEqual(box, [None])
        self.assertNotIn(tid, self.service.turn_index)
        self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
        self.assertEqual(self.create(a, "阿石")[0], 201)

    def queue(self, n: int, **command) -> str:
        from theseed_server.play_admin import INBOX
        inbox = self.base / "data" / "play" / INBOX
        inbox.mkdir(parents=True, exist_ok=True)
        name = f"{int(time.time() * 1000) + n:013d}-0000abcd.json"
        (inbox / name).write_text(json.dumps(command), "utf-8")
        return name

    def answer(self, name: str, wait: float = 0.0):
        from theseed_server.play_admin import DONE
        path, deadline = self.base / "data" / "play" / DONE / name, time.monotonic() + wait
        while not path.exists() and time.monotonic() < deadline:
            time.sleep(0.02)
        return json.loads(path.read_text("utf-8")) if path.exists() else None

    def waiting_reset(self):
        """A player whose turn does not end yet, and a command to reset them that waits for it."""
        self.start()
        a = self.player("1001", "阿石")
        self.release = self.model.hold("#look")
        self.addCleanup(self.release[1].set)
        self.assertEqual(self.act(a, "#look 看看")[0], 202)
        self.assertTrue(self.release[0].wait(10))
        return a, self.queue(1, command="reset", player=a.player_id)

    def test_the_periodic_work_and_other_commands_do_not_wait_behind_a_reset(self):
        a, reset = self.waiting_reset()
        b = self.player("1002", "小滿")
        began = time.monotonic()
        self.service.tick()
        later = [self.queue(2, command="pause"), self.queue(3, command="notice", text="維護公告"),
                 self.queue(4, command="revoke-sessions", player=b.player_id), self.queue(5, command="resume")]
        his = self.queue(6, command="revoke-sessions", player=a.player_id)
        second = self.queue(7, command="delete-actions", player=b.player_id)
        self.service.tick()
        self.assertLess(time.monotonic() - began, 5)
        for name in later:
            self.assertTrue(self.answer(name)["ok"], name)
        for name in (reset, his, second):                       # the first waits; the others behind it, one by one
            self.assertIsNone(self.answer(name))
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 200)
        self.release[1].set()
        for name in (reset, his, second):
            self.assertTrue(self.answer(name, 15)["ok"], name)
        self.assertEqual(self.answer(his)["result"]["sessions"], 1)
        self.assertEqual(a.call("GET", "/play/v1/session")[0], 401)

    def test_a_stop_lets_go_of_the_waiting_command_and_answers_the_ones_not_begun(self):
        a, reset = self.waiting_reset()
        second = self.queue(2, command="delete-actions", player=a.player_id)
        self.service.tick()
        deadline = time.monotonic() + 10
        while a.player_id not in self.service.busy and time.monotonic() < deadline:
            time.sleep(0.01)
        inbox, real = self.service.inbox, self.service.inbox._answer
        inbox._answer = lambda *args: (time.sleep(0.4), real(*args))
        self.stopper()                                            # (it waits for the answers)
        self.assertRegex(self.answer(reset)["error"], "not started: .*沒有開始")
        self.assertIn("not started", self.answer(second)["error"])
        self.start()                                              # neither is carried out later, nor said to be interrupted
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)
        self.assertIn("not started", self.answer(second)["error"])

    def test_a_stop_that_ends_the_turn_does_not_let_the_waiting_command_begin(self):
        """The stop ends the turn it waited for before it looks again: it has not begun either way, whoever comes first."""
        self.start()
        a, service = self.player("1001", "阿石"), self.service
        for command in ("reset", "delete-actions"):
            with self.subTest(command=command):
                turn = [object()]

                def wait(timeout):                                    # the lock is let go of: the stop comes, the turn ends
                    service.closing = True
                    turn.clear()
                with mock.patch.object(service, "_active", lambda pid: turn[0] if turn else None), \
                        mock.patch.object(service.lock, "wait", wait), self.assertRaises(play_module.NotStarted):
                    service._stop_for(a.player_id, command)
                self.assertNotIn(a.player_id, service.busy | service.deleting)
                service.closing = False

    def test_a_deletion_that_does_not_begin_leaves_the_message_that_waits(self):
        """`not started` is what it says: past its time, or at a stop, the question the player waits for is as it was, and
        is answered; one that begins fails it first."""
        self.support = EchoSupport()
        self.start(queue_timeout_seconds=0.5, turn_timeout_seconds=0.5)
        a = self.player("1001", "阿石")
        self.support.hold = (threading.Event(), threading.Event())
        self.addCleanup(self.support.hold[1].set)
        sent = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "你好"})[3]["message"]
        self.assertTrue(self.support.hold[0].wait(10))
        pending = lambda: a.call("GET", f"/play/v1/support/messages/{sent['id']}")[3]["message"]["status"]      # noqa: E731
        busy = {"on": True}
        real = self.service._active
        with mock.patch.object(self.service, "_active", lambda pid: object() if busy["on"] else real(pid)), \
                mock.patch.object(play_module.time, "monotonic", side_effect=self.leaping(play_module.time.monotonic)):
            with self.assertRaises(play_module.NotStarted) as caught:
                self.service.delete_actions(a.player_id)
        self.assertEqual((caught.exception.code, pending()), ("delete_incomplete", "pending"))
        self.assertEqual((self.service.deleting, self.service.busy), (set(), set()))
        held = self.service.message_index[sent["id"]][1]                  # (what the reply still on its way would write to)
        self.assertEqual(self.service.delete_actions(a.player_id)["messages"], 1)
        self.assertEqual(held["status"], "failed")
        self.assert_error(a.call("GET", f"/play/v1/support/messages/{sent['id']}"), 404, "message_not_found")

    def test_a_stop_that_ends_the_turn_it_waits_for_is_a_stop_all_the_same(self):
        """The stop and the end of the turn are both seen as the wait goes on, in one look: nothing is begun."""
        self.start()
        a = self.player("1001", "阿石")
        for command, call in (("delete-actions", self.service.delete_actions), ("reset", self.service.reset_character)):
            looks = []

            def active(pid):
                looks.append(pid)
                if len(looks) == 1:
                    return object()
                self.service.closing = True
                return None
            with self.subTest(command=command), mock.patch.object(self.service, "_active", active):
                try:
                    with self.assertRaises(play_module.NotStarted) as caught:
                        call(a.player_id)
                    self.assertIn("沒有開始", caught.exception.message)
                finally:
                    self.service.closing = False
            self.assertEqual((self.service.deleting, self.service.busy), (set(), set()))
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    @staticmethod
    def leaping(real):
        """A clock that goes on by a minute each time it is asked."""
        start, asked = real(), itertools.count()
        while True:
            yield start + 60 * next(asked)

    def test_one_that_fails_in_a_way_nobody_thought_of_holds_up_none_behind_it(self):
        a, reset = self.waiting_reset()
        second = self.queue(2, command="delete-actions", player=a.player_id)
        self.service.tick()
        inbox, real = self.service.inbox, self.service.inbox._carry_out

        def carry_out(service, name, command):
            if name == second:
                return real(service, name, command)
            raise MemoryError
        inbox._carry_out = carry_out
        self.release[1].set()
        third = self.queue(3, command="delete-actions", player=a.player_id)
        self.service.tick()
        inbox._carry_out = real                                   # (the reset is under way already: it ends as ever)
        for name in (second, third):
            self.assertTrue(self.answer(name, 15)["ok"], name)
        with mock.patch.object(inbox, "_carry_out", side_effect=MemoryError):
            self.queue(4, command="reset", player=a.player_id)
            self.service.tick()
            deadline = time.monotonic() + 10
            while inbox.working() and time.monotonic() < deadline:
                time.sleep(0.02)
        self.assertFalse(inbox.working())
        self.assertIn("an operator command failed: MemoryError", self.log.getvalue())
        self.assertTrue(self.answer(self.queued("delete-actions", a.player_id), 15)["ok"])

    def queued(self, command: str, player: str) -> str:
        name = self.queue(9, command=command, player=player)
        self.service.tick()
        return name

    def test_a_waiting_command_is_for_whom_it_named_when_it_was_given(self):
        """`name:阿石` twice while his turn runs; the first gives the name up and somebody else takes it: the second is not
        for them."""
        a, reset = self.waiting_reset()
        second = self.queue(2, command="reset", player="name:阿石")
        self.service.tick()
        inbox, real, other = self.service.inbox, self.service.inbox._carry_out, []

        def carry_out(service, name, command):
            if name == second:
                other.append(self.player("1002", "阿石"))
            real(service, name, command)
        inbox._carry_out = carry_out
        self.release[1].set()
        self.assertEqual(self.answer(second, 15), {"ok": True, "result": {"player": a.player_id}})
        self.assertEqual(other[0].call("GET", "/play/v1/me")[0], 200)

    def test_the_command_line_waits_longer_than_the_longest_of_them(self):
        from theseed_server import play_admin
        play = PlaySettings()
        self.assertGreaterEqual(play_admin.LONGEST_WAIT, play.queue_timeout_seconds + play.turn_timeout_seconds + 10)
        self.assertGreater(play_admin.build_parser().parse_args(["--data", "x", "players"]).wait, play_admin.LONGEST_WAIT)

    def test_a_turn_sent_while_a_reset_waits_is_told_to_come_again(self):
        self.start()
        a = self.player("1001", "阿石")
        with self.service.lock:
            self.service.busy.add(a.player_id)
        self.assert_error(self.act(a, "#look 看看"), 503, "server_busy")
        self.service._let_go(a.player_id)


# --------------------------------------------------------------------------- M2: what a void gives back


class VoidCapTests(SecurityCase):
    limited = RateLimits(enabled=True, turns_per_minute=1000, support_per_minute=1000, turns_per_day=200, support_per_day=200)

    def test_replays_have_their_own_window_before_settling_the_player_file(self):
        self.start(rate_limits=self.limited)
        a = self.player("1001", "阿石")
        turn = self.play_turn(a, "#look 看看")
        cid = turn["client_turn_id"]
        reads = self.service.reads.remaining(a.player_id, self.clock[0])
        world = self.service.world
        with mock.patch.object(world, "settle_player", wraps=world.settle_player) as check:
            for _ in range(29):
                self.assertEqual(self.act(a, "#look 看看", cid)[3]["turn"], turn)
            self.assert_error(self.act(a, "不同", cid), 409, "idempotency_conflict")
            response = self.act(a, "#look 看看", cid)
            self.assert_error(response, 503, "server_busy")
            self.assertNotIn("reason", response[3]["error"].get("details", {}))
            self.assertEqual(header(response[1], "retry-after"), "60")
            self.assertEqual(self.service.reads.remaining(a.player_id, self.clock[0]), reads)
            self.clock[0] += 60
            self.assertEqual(self.act(a, "#look 看看", cid)[0], 200)
            check.assert_not_called()
        self.assertEqual(self.left(a), 199)
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_isolated_failure_after_a_response_counts_even_when_playing_alone(self):
        self.start(voided_turns_per_hour=10)
        a = self.player("1001", "阿石")
        for n in range(2):
            self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
            for _ in range(3):
                with mock.patch.object(self.model, "chat_json", side_effect=TimeoutError):
                    self.assertEqual(self.voided(a, "#look 看看"), "model_unavailable")
            self.assertEqual(self.service.voids.remaining(a.player_id, self.clock[0]), 9 - n)

    def test_late_response_after_cancellation_breaks_the_silence(self):
        self.start(voided_turns_per_hour=10, turn_timeout_seconds=20)
        a = self.player("1001", "阿石")
        real = self.model.chat_json
        arrived, release = threading.Event(), threading.Event()
        self.addCleanup(release.set)

        def hang(*args, **kw):
            arrived.set()
            release.wait(10)
            return real(*args, **kw)

        self.model.chat_json = hang
        with mock.patch.object(play_module, "CANCEL_OUTAGE_SECONDS", 0):
            for left in (10, 9):
                tid = self.act(a, "#look 看看")[3]["turn"]["id"]
                self.assertTrue(arrived.wait(5))
                self.assertIn(a.call("DELETE", f"/play/v1/turns/{tid}")[0], (200, 202))
                self.assertEqual(self.wait_turn(a, tid)["error"]["code"], "cancelled")
                self.assertEqual(self.service.voids.remaining(a.player_id, self.clock[0]), left)
                release.set()
                with self.service.calls.cond:
                    self.assertTrue(self.service.calls.cond.wait_for(lambda: not self.service.calls.running, 5))
                release.clear()
                arrived.clear()

    def test_only_support_using_the_turns_model_can_confirm_it_is_answering(self):
        from theseed_server.play_support import ModelSupport

        self.start(voided_turns_per_hour=10)
        a = self.player("1001", "阿石")
        for model, left in [(test_play.StoryModel(), 10), (self.model, 9)]:
            self.service.support = ModelSupport(model, "嚮導")
            with mock.patch.object(model, "chat_json", return_value={"reply": "ok"}):
                body = {"client_message_id": str(uuid.uuid4()), "text": "?"}
                mid = a.call("POST", "/play/v1/support/messages", body)[3]["message"]["id"]
                self.assertEqual(self.wait_message(a, mid)["status"], "answered")
            self.assertEqual(self.voided(a, "沒有劇本的行動"), "model_unavailable")
            self.assertEqual(self.service.voids.remaining(a.player_id, self.clock[0]), left)

    def test_support_replays_do_not_spend_turn_replays_even_with_limits_off(self):
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        cid = self.play_turn(a, "#look 看看")["client_turn_id"]
        body = {"client_message_id": str(uuid.uuid4()), "text": "?"}
        send = lambda: a.call("POST", "/play/v1/support/messages", body)  # noqa: E731
        mid = send()[3]["message"]["id"]
        self.wait_message(a, mid)
        for _ in range(30):
            self.assertEqual(send()[0], 200)
        self.assert_error(send(), 503, "server_busy")
        self.assertEqual(self.act(a, "#look 看看", cid)[0], 200)
        self.assertEqual(len(self.support.seen), 1)

    def test_ten_voids_an_hour_give_the_count_back_and_no_more(self):
        self.start(rate_limits=self.limited)
        a = self.player("1001", "阿石")
        for _ in range(12):
            self.assertEqual(self.voided(a, "#bad 讓潮鐘響"), "rule_violation")
        self.assertEqual(self.left(a), 198)
        self.restart(rate_limits=self.limited)                    # what was charged is settled, not given back at a start
        self.assertEqual(self.left(a), 198)
        for _ in range(10):
            self.voided(a, "#bad 讓潮鐘響")
        self.clock[0] += 3601
        self.voided(a, "#bad 讓潮鐘響")
        self.assertEqual(self.left(a), 198)

    def test_a_void_the_world_says_was_a_commit_counts_no_more(self):
        self.start()
        a = self.player("1001", "阿石")
        left = lambda: self.service.voids.remaining(a.player_id, self.clock[0])  # noqa: E731
        for _ in range(2):                                        # two of one moment: the other's stays counted
            self.voided(a, "#bad 讓潮鐘響")
        turn = self.service.turns[a.player_id][-1]
        self.assertEqual(left(), 58)
        with self.service.lock:                                   # as a world opened again finds it (`_reopen`)
            self.service._correct(turn)
            self.assertEqual((turn.status, left()), ("committed", 59))
            self.service._correct(turn)
        self.assertEqual(left(), 59)

    def test_sixty_voids_an_hour_and_no_turn_is_taken_whether_the_limits_are_on_or_off(self):
        for limits in (RateLimits(), self.limited):
            with self.subTest(limits.enabled):
                shutil.rmtree(self.base / "data", True)
                self.start(rate_limits=limits)
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                first = self.clock[0]
                for _ in range(60):
                    self.voided(a, "#bad 讓潮鐘響")
                    self.clock[0] += 1
                answer = self.act(a, "#look 看看")
                self.assert_error(answer, 429, "rate_limited")
                self.assertEqual(header(answer[1], "retry-after"), str(int(first + 3600 - self.clock[0])))
                self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
                self.clock[0] = first + 3600
                self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
                self.stopper()

    def test_a_model_service_that_answers_nobody_and_a_restart_count_for_nothing(self):
        self.start(voided_turns_per_hour=10)
        a = self.player("1001", "阿石")
        for _ in range(12):
            self.assertEqual(self.voided(a, "沒有劇本的行動"), "model_unavailable")
        self.assertEqual(self.service.voids.remaining(a.player_id, self.clock[0]), 10)
        real = self.model.chat_json                               # the planner is answered, the writer never: it counts

        def half(messages, schema, name, temperature=None):
            if name != "turn_plan":
                raise TimeoutError("refused")
            return real(messages, schema, name, temperature)
        self.model.chat_json = half
        for _ in range(10):
            self.assertEqual(self.voided(a, "#look 看看"), "model_unavailable")
        self.assert_error(self.act(a, "#look 看看"), 429, "rate_limited")

    def test_a_model_service_that_hangs_counts_for_nothing_either(self):
        """It answers nobody and refuses nothing: the turn runs out of its time, or its player gives up on it. One taken back
        at once is the player's doing: it counts, however the service is."""
        self.start(voided_turns_per_hour=10, turn_timeout_seconds=0.5)
        a, hung = self.player("1001", "阿石"), threading.Event()
        self.addCleanup(hung.set)
        real = self.model.chat_json

        def hang(*args, **kw):
            hung.wait(20)
            raise TimeoutError
        self.model.chat_json = hang
        left = lambda: self.service.voids.remaining(a.player_id, self.clock[0])  # noqa: E731

        def let_go():
            """The call the turn left behind ends, as it does at last: until then its player sends no other."""
            hung.set()
            deadline = time.monotonic() + 10
            while self.service.calls.live and time.monotonic() < deadline:
                time.sleep(0.01)
            hung.clear()
        for _ in range(3):
            self.assertEqual(self.voided(a, "#look 看看"), "turn_timeout")
            let_go()
        self.assertEqual(left(), 10)
        self.restart(voided_turns_per_hour=10, turn_timeout_seconds=20)
        for least, counted in ((60.0, 9), (0.0, 9)):
            with mock.patch.object(play_module, "CANCEL_OUTAGE_SECONDS", least):
                turn_id = self.act(a, "#look 看看")[3]["turn"]["id"]
                turn, deadline = self.service.turn_index[turn_id], time.monotonic() + 10
                while turn.began is None and time.monotonic() < deadline:
                    time.sleep(0.01)
                self.assertIn(a.call("DELETE", f"/play/v1/turns/{turn_id}")[0], (200, 202))
                self.assertEqual(self.wait_turn(a, turn_id)["error"]["code"], "cancelled")
                self.assertEqual(left(), counted)
                let_go()
        self.model.chat_json = real
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_turn_found_committed_after_all_is_no_void_any_more(self):
        """Told voided, and corrected once the world was opened again (RFC-0004 §2.5): it takes no place of the sixty."""
        self.start()
        a = self.player("1001", "阿石")
        turn_id = self.play_turn(a, "#bell 敲鐘")["id"]
        turn = self.service.turn_index[turn_id]
        with self.service.lock:                                   # as a void that came before the world's word left it
            turn.rec.update(status="voided", narration=None, error={"code": "internal", "message": "x"})
            turn.void_stamp = self.service.voids.take(a.player_id, self.clock[0])
        self.assertEqual(self.service.voids.remaining(a.player_id, self.clock[0]), 59)
        self.service.world.needs_reopen = "a test"
        from theseed.session.shared import WorldNeedsReopen
        self.service._world_failed(WorldNeedsReopen("a test"))
        deadline = time.monotonic() + 15
        while (self.service.world_down is not None or turn.status != "committed") and time.monotonic() < deadline:
            time.sleep(0.02)
        self.assertEqual(a.call("GET", f"/play/v1/turns/{turn_id}")[3]["turn"]["corrected"]["code"], "corrected")
        self.assertEqual(self.service.voids.remaining(a.player_id, self.clock[0]), 60)

    def test_the_numbers_have_a_least(self):
        for key, least in (("voided_turns_per_hour", 10), ("refunds_per_hour", 1)):
            PlaySettings(**{key: least}).check()
            with self.assertRaisesRegex(ValueError, key):
                PlaySettings(**{key: least - 1}).check()

    def ask(self, client, text="你好") -> dict:
        status, _, _, body = client.call("POST", "/play/v1/support/messages",
                                         {"client_message_id": str(uuid.uuid4()), "text": text})
        self.assertEqual(status, 202, body)
        return self.wait_message(client, body["message"]["id"])

    def test_failed_support_messages_are_capped_the_same_way(self):
        support = self.support = EchoSupport()
        self.start(rate_limits=self.limited, voided_turns_per_hour=12)
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"]  # noqa: E731
        support.fail = True                                       # support answers nobody: given back up to the cap, not counted
        self.assertEqual(self.ask(a)["status"], "failed")
        self.assertEqual((left(), self.service.support_failures.remaining(a.player_id, self.clock[0])), (200, 12))
        support.fail = False
        support.answer = lambda identity, text, context: ["  "]    # an answer that is none: it cost a call
        for _ in range(12):
            self.assertEqual(self.ask(a)["status"], "failed")
        self.assertEqual(left(), 197)
        answer = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "你好"})
        self.assert_error(answer, 429, "rate_limited")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")          # turns have a cap of their own


    def test_the_cap_of_support_holds_without_rate_limits_and_a_message_sent_again_is_answered(self):
        support = self.support = EchoSupport()
        support.answer = lambda identity, text, context: ["  "]
        self.start(voided_turns_per_hour=10)
        self.assertFalse(self.service.limits_on)
        a = self.player("1001", "阿石")
        sent = {"client_message_id": str(uuid.uuid4()), "text": "你好"}
        first = a.call("POST", "/play/v1/support/messages", sent)[3]["message"]["id"]
        self.assertEqual(self.wait_message(a, first)["status"], "failed")
        for _ in range(9):
            self.assertEqual(self.ask(a)["status"], "failed")
        answer = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "你好"})
        self.assert_error(answer, 429, "rate_limited")
        self.assertEqual(header(answer[1], "retry-after"), "3600")
        status, _, _, body = a.call("POST", "/play/v1/support/messages", sent)
        self.assertEqual((status, body["message"]), (200, {"id": first, "status": "failed"}))
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_a_message_a_restart_ended_gives_its_count_back(self):
        support = self.support = EchoSupport()
        support.hold = (threading.Event(), threading.Event())
        self.addCleanup(support.hold[1].set)
        self.start(rate_limits=self.limited)
        a = self.player("1001", "阿石")
        left = lambda: a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"]  # noqa: E731
        status, _, _, body = a.call("POST", "/play/v1/support/messages", {"client_message_id": str(uuid.uuid4()), "text": "在嗎"})
        self.assertEqual(status, 202, body)
        self.assertTrue(support.hold[0].wait(10))
        self.assertEqual(left(), 199)
        play, kept = self.base / "data" / "play", self.base / "kept"
        shutil.copytree(play, kept, ignore=shutil.ignore_patterns("*.lock"))                       # the server was killed now
        self.stopper()
        shutil.rmtree(play)
        shutil.copytree(kept, play)
        support.hold = None
        self.start(rate_limits=self.limited)
        item = a.call("GET", "/play/v1/support/messages")[3]["items"][0]
        self.assertEqual((item["status"], left()), ("failed", 200))
        self.assertEqual(self.service.support_failures.remaining(a.player_id, self.clock[0]), 60)
        self.assertEqual(json.loads((play / "quota.json").read_text("utf-8"))["open"], {})
        self.restart(rate_limits=self.limited)
        self.assertEqual(left(), 200)                             # once

    def test_the_eleventh_failed_message_of_an_hour_is_charged(self):
        support = self.support = EchoSupport()
        support.answer = lambda identity, text, context: ["  "]
        self.start(rate_limits=self.limited)
        a = self.player("1001", "阿石")
        left = []
        for _ in range(12):
            self.assertEqual(self.ask(a)["status"], "failed")
            left.append(a.call("GET", "/play/v1/session")[3]["session"]["limits"]["support_remaining_today"])
        self.assertEqual(left, [200] * 10 + [199, 198])


# --------------------------------------------------------------------------- the start: set aside before anything is written


class SetAsideFirstTests(SecurityCase):
    def test_a_record_that_cannot_be_set_aside_refuses_the_start_before_the_world_writes(self):
        """RFC-0004 §2.5: B's player file is one turn ahead of the world (a stop between the two writes) and waits to be
        written back; A's damaged record cannot be moved. The start is refused, and B's file is as it was."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        for client in (a, b):
            self.assertEqual(self.play_turn(client, "#look 看看")["status"], "committed")
        play = self.base / "data" / "play"
        before = {path: path.read_bytes() for path in (play / "world" / "world.json", play / "turns" / f"{b.player_id}.json")}
        self.assertEqual(self.play_turn(b, "#lit 點燈")["status"], "committed")
        self.stopper()
        for path, held in before.items():
            path.write_bytes(held)
        damaged = play / "turns" / f"{a.player_id}.json"
        damaged.write_text("{", "utf-8")
        files = lambda: {str(p): p.read_bytes() for p in sorted(play.rglob("*"))                      # noqa: E731
                         if p.is_file() and p.name not in ("server.lock", "generation.json", ".lock")}
        was = files()
        from theseed_server.play_store import Files, StoreError
        with mock.patch.object(Files, "set_aside", lambda *args: (_ for _ in ()).throw(PermissionError(13, "Permission denied"))), \
                self.assertRaises(StoreError) as caught:
            self.start()
        self.assertIn("could not be moved", str(caught.exception))
        self.assertEqual(files(), was)
        self.start()
        self.assertEqual([turn.status for turn in self.service.turns[b.player_id]], ["committed"])
        self.assertEqual(self.service.world.players[b.player_id].turns, 1)
        self.assertNotEqual(files()[str(play / "world" / "players" / f"{b.player_id}.json")],
                            was[str(play / "world" / "players" / f"{b.player_id}.json")])
        self.assertEqual(len(list((play / "quarantine").iterdir())), 1)


# --------------------------------------------------------------------------- m1: what a stopped write left


class LeftoverTests(SecurityCase):
    NAMES = (".seed-save-0123456789ab.tmp", "turns/.seed-save-00ff00ff00ff.tmp", "support/.seed-save-abcdefabcdef.tmp")
    OTHERS = ("turns/.seed-save-xyz.tmp", "turns/.seed-save-0123456789ab.tmp.bak", "notes.tmp", "support/seed-save-01.tmp")

    def plant(self):
        play = self.base / "data" / "play"
        for kind in ("turns", "support"):
            (play / kind).mkdir(exist_ok=True)
        for name in self.NAMES + self.OTHERS:
            (play / name).write_text("玩家說過的話", "utf-8")
        return play

    def assert_swept(self, play):
        self.assertEqual([n for n in self.NAMES if (play / n).exists()], [])
        self.assertEqual([n for n in self.OTHERS if not (play / n).exists()], [])

    def test_a_start_a_deletion_a_reset_and_the_retention_sweep_take_them_away(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        for what, do in (("a start", self.restart), ("a deletion", lambda: self.service.delete_actions(a.player_id)),
                         ("the retention sweep", lambda: self.service.sweep_retention()),
                         ("a reset", lambda: self.service.reset_character(a.player_id))):
            with self.subTest(what):
                play = self.plant()
                do()
                self.assert_swept(play)

    def test_interrupted_quarantine_writes_do_not_keep_a_players_words(self):
        self.start()
        a = self.player("1001", "阿石")
        folder = self.base / "data" / "play" / "quarantine"
        folder.mkdir(exist_ok=True)
        left = folder / ".seed-save-0123456789ab.tmp"
        for step in (self.restart, lambda: self.service.delete_actions(a.player_id), lambda: self.service.sweep_retention()):
            with self.subTest(step=step):
                left.write_text("玩家說過的話", "utf-8")
                step()
                self.assertFalse(left.exists())

    def test_one_that_cannot_be_removed_leaves_the_deletion_undone(self):
        self.start()
        a = self.player("1001", "阿石")
        play = self.plant()
        real = self.service.files.root.remove

        def stuck(rel):
            if rel.endswith(".tmp"):
                raise PermissionError(13, "Permission denied")
            return real(rel)
        with mock.patch.object(type(self.service.files.root), "remove", lambda root, rel: stuck(rel)):
            for do, code in ((self.service.delete_actions, "delete_incomplete"), (self.service.reset_character, "reset_incomplete")):
                with self.assertRaises(PlayError) as caught:
                    do(a.player_id)
                self.assertEqual(caught.exception.code, code)
            self.service.sweep_retention()                       # logged, and tried again
        self.assertIn("could not all be removed", self.log.getvalue())
        self.service.reset_character(a.player_id)
        self.assert_swept(play)


# --------------------------------------------------------------------------- m2: what a support reply tells of names


class UnwrittenTests(SecurityCase):
    def test_a_character_that_could_not_be_recorded_is_none_and_the_next_one_stands_a_restart(self):
        self.start()
        a = self.player("1001", "阿石")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")
        with self.service.lock:                                   # an old creation or reset that was not recorded: the world
            self.service.players[a.player_id]["character"] = None      # has the player still, and so have the turn records
            self.service._save_players()
        with mock.patch.object(self.service, "_save_players", side_effect=OSError(28, "No space left on device")):
            for _ in range(2):
                self.assert_error(self.create(a, "晨星"), 503, "server_busy")
                self.assertIsNone(self.service.players[a.player_id]["character"])
                self.assertEqual(self.service.world.players[a.player_id].name, "阿石")       # nothing is begun that is not noted
        self.assert_error(a.call("GET", "/play/v1/me"), 404, "no_character")
        self.assertEqual(self.create(a, "晨星")[0], 201)
        self.assertEqual(a.call("GET", "/play/v1/turns")[3]["items"], [])       # none of the one before
        self.restart()                                            # the rollback check finds nothing of the old turns
        self.assertEqual(a.call("GET", "/play/v1/me")[3]["me"]["character"]["name"], "晨星")
        self.assertEqual(self.play_turn(a, "#look 看看")["status"], "committed")

    def test_what_a_sweep_could_not_remove_goes_with_the_next(self):
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看那盞藍燈")
        VoidCapTests.ask(self, a, "藍燈是誰的？")
        play = self.base / "data" / "play"
        files = [play / "turns" / f"{a.player_id}.json", play / "support" / f"{a.player_id}.json"]
        self.clock[0] += 31 * 86400
        real = self.service.files.write_bytes

        def full(rel, payload):
            if rel.startswith(("turns/", "support/")):
                raise OSError(28, "No space left on device")
            return real(rel, payload)
        with mock.patch.object(self.service.files, "write_bytes", full):
            self.service.sweep_retention()
        for path in files:
            self.assertIn("藍燈", path.read_text("utf-8"))
        self.assertIn("could not be removed: OSError", self.log.getvalue())
        self.service.sweep_retention()
        for path in files:
            self.assertNotIn("藍燈", path.read_text("utf-8"))
        self.assertEqual((self.service.turn_index, self.service.message_index), ({}, {}))


class SupportNamesTests(SecurityCase):
    def test_a_list_of_names_read_back_says_nothing_of_who_plays_here(self):
        self.support = EchoSupport()
        self.start()
        a = self.player("1001", "阿石")
        self.player("1002", "小滿"), self.player("1003", "你可")
        self.support.answer = lambda identity, text, context: [text]
        said = "、".join(["小滿", "鯨落", "夜鶯", "你可以", "小滿", "Ann"] * 8)
        for _ in range(22):
            self.assertEqual(VoidCapTests.ask(self, a, said)["reply"], said)
        self.assertNotIn("name", self.log.getvalue().lower().replace("play.", ""))


# --------------------------------------------------------------------------- m3: the sign-ins of others


class SignInOfOthersTests(SecurityCase):
    def callback(self, address: str, code: str):
        import urllib.parse
        url, binding = self.service.begin_login(address)
        state = urllib.parse.parse_qs(urllib.parse.urlsplit(url).query)["state"][0]
        error, session, page = self.service.finish_login({"code": [code], "state": [state]}, binding, address)
        self.assertEqual(page, "/")                               # it was begun for no other page
        return error, session

    def test_codes_discord_refuses_hold_back_nobody_but_their_address(self):
        self.start()
        for n in range(40):
            self.assertEqual(self.callback(f"203.0.113.{n % 4 + 1}", f"bad{n}"), ("unavailable", None))
        self.discord.members["1001"], self.discord.codes["good"] = "旅人", "1001"
        self.assertIsNone(self.callback("198.51.100.7", "good")[0])

    def test_a_discord_that_says_it_is_overloaded_is_left_alone_for_a_minute(self):
        from theseed_server.play_discord import DiscordOverloaded, DiscordUnavailable
        self.start()
        asked = []
        for failure, held in ((DiscordUnavailable, False), (DiscordOverloaded, True)):
            with self.subTest(failure.__name__):
                def down(code, verifier, redirect_uri):
                    asked.append(code)
                    raise failure("down")
                self.discord.exchange_code = down
                asked.clear()
                for n in range(play_module.CALLBACKS_PER_MINUTE + 5):
                    self.callback(f"198.51.100.{n + 1}", "code")
                self.assertEqual(len(asked), play_module.CALLBACKS_PER_MINUTE + (0 if held else 5))
                self.clock[0] += 61

    def test_the_answers_that_say_so(self):
        from theseed_server.play_discord import DiscordOverloaded, DiscordRefused, DiscordUnavailable, HttpDiscord
        discord = HttpDiscord("1", "2", "secret-secret", "token-token")
        for status, kind in ((400, DiscordRefused), (401, DiscordRefused), (403, DiscordUnavailable), (429, DiscordOverloaded),
                             (500, DiscordOverloaded), (503, DiscordOverloaded)):
            def answer(request, timeout, status=status):
                raise urllib.error.HTTPError(request.full_url, status, "", {}, io.BytesIO(b"{}"))
            with mock.patch.object(discord._opener, "open", answer):
                asked = [lambda: discord.exchange_code("c", "v", "https://x/")]
                if kind is DiscordOverloaded:
                    asked += [lambda: discord.current_user("t"), lambda: discord.guild_member("1")]
                for ask in asked:
                    with self.assertRaises((DiscordRefused, DiscordUnavailable)) as caught:
                        ask()
                    self.assertIs(type(caught.exception), kind, status)

    def test_sign_ins_of_many_addresses_push_out_the_most_of_one_address_first(self):
        self.start()
        with mock.patch.object(play_module, "MAX_PENDING_LOGINS", 40):
            self.service.begin_login("198.51.100.7")
            for n in range(60):
                self.service.begin_login(f"2001:db8:{n // 8}::1")
            held = [p["address"] for p in self.service.pending.values()]
        self.assertEqual(len(held), 40)
        self.assertIn("198.51.100.7", held)


# --------------------------------------------------------------------------- m4: a backup put back without a word


class StandIn:
    """`os`, as one module has it, but for what is given."""

    def __init__(self, **given):
        self.__dict__.update(given)

    def __getattr__(self, name):
        return getattr(os, name)


class GenerationTests(SecurityCase):
    def setUp(self):
        super().setUp()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.play_overrides = {"erasure_log": str(self.outside / "erasures.jsonl")}

    def test_windows_erasure_log_has_one_name_for_the_log_and_its_sidecars(self):
        import ntpath
        with mock.patch.object(play_outside, "os", StandIn(name="nt", path=ntpath)):
            name = r"C:\erasure\erasure.log"
            self.assertTrue(play_outside.has_file_name(name))
            self.assertFalse(play_outside.has_file_name(r"C:\erasure\NUL.log"))
            for end in (".", " ", ":stream"):
                with self.subTest(end=end):
                    self.assertFalse(play_outside.has_file_name(name + end))

    def test_the_erasure_log_needs_a_file_name(self):
        PlaySettings(erasure_log=str(self.outside / "erasure.log")).check()
        for log in (self.outside.anchor, *(str(self.outside) + end for end in ("/", "\\", "/.", "/..", "\\.", "\\.."))):
            with self.subTest(log=log, check="settings"), self.assertRaisesRegex(ValueError, "erasure_log"):
                PlaySettings(erasure_log=log).check()
            with self.subTest(log=log, check="open"):
                with self.assertRaises(OSError) as caught:
                    play_outside.Outside(log, judged=False).close()
                self.assertEqual(caught.exception.errno, errno.EINVAL)

    def try_the_log(self):
        """What a start does first with the log, alone."""
        tried = SimpleNamespace(cfg=SimpleNamespace(erasure_log=str(self.outside / "erasures.jsonl")), outside=None)
        try:
            PlayService._need_the_erasure_log(tried)
        finally:
            if tried.outside is not None:
                tried.outside.close()

    def whose(self) -> dict:
        """(POSIX) From now on whose a file is said to be, by its path as it is now: {path: uid}, to be filled. What lies above the
        test's own directory is root's, and open to be gone through: it may be anything where the test runs."""
        given: dict = {}
        above = {(i.st_dev, i.st_ino) for i in map(os.stat, Path(os.path.realpath(self.base)).parents)}

        def seen(info):
            if (info.st_dev, info.st_ino) in above:
                return os.stat_result((0o40755, *info[1:4], 0, *info[5:10]))
            for path, uid in given.items():
                with contextlib.suppress(OSError):
                    it = os.stat(path, follow_symlinks=False)
                    if (it.st_dev, it.st_ino) == (info.st_dev, info.st_ino):
                        return os.stat_result((*info[:4], uid, *info[5:10]))
            return info
        patch = mock.patch.object(play_outside, "os", StandIn(stat=lambda *a, **kw: seen(os.stat(*a, **kw)), fstat=lambda fd: seen(os.fstat(fd))))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.base.chmod, 0o700)
        return given

    def assert_refused(self):
        from theseed_server.play_store import StoreError
        with self.assertRaises(StoreError) as caught:
            self.start()
        self.assertIn("--after-restore", str(caught.exception))
        self.assertNotIn(str(self.base), str(caught.exception))

    def restored(self, **kw):
        plain = self.settings
        self.settings = lambda **play: replace(plain(**play), after_restore=self.clock[0]).check()
        try:
            return self.start(**kw)
        finally:
            self.settings = plain

    def test_a_log_nothing_can_be_written_to_refuses_the_start(self):
        """Its directory is not there (a container started without SEED_ERASURE), is no directory, or takes no file; or the
        log itself cannot be written. The start says which directory, and changes nothing; put right, it goes on."""
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        self.stopper()
        kept = {p.relative_to(self.base): p.read_bytes() for p in sorted((self.base / "data").rglob("*")) if p.is_file()}
        away, log = self.base / "away", self.outside / "erasures.jsonl"
        real = os.open

        def read_only(path, flags, *args, **kw):
            if flags & (os.O_WRONLY | os.O_RDWR):
                raise OSError(30, "Read-only file system")
            return real(path, flags, *args, **kw)

        def refused(said):
            with self.assertRaises(StoreError) as caught:
                self.start()
            for part in (str(self.outside), said, "SEED_ERASURE"):
                self.assertIn(part, str(caught.exception))
            self.assertEqual({p.relative_to(self.base): p.read_bytes() for p in sorted((self.base / "data").rglob("*")) if p.is_file()}, kept)
        self.outside.rename(away)
        refused("is not there")
        self.outside.write_text("", "utf-8")
        refused("cannot be written" if os.name == "posix" else "is not there")        # (Windows finds nothing below a file)
        self.outside.unlink()
        away.rename(self.outside)
        with mock.patch.object(play_module.os, "open", read_only), self.assertRaisesRegex(StoreError, "Read-only file system"):
            self.try_the_log()
        if os.name == "posix" and os.getuid() != 0:
            self.outside.chmod(0o500)
            refused("Permission denied")
            self.outside.chmod(0o700)
        log.mkdir()
        refused("cannot be written")
        log.rmdir()
        before = sorted(p.name for p in self.outside.iterdir())
        self.try_the_log()
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), before)
        self.start()
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), before)          # (what it tried with is gone)
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 200)

    def test_a_log_that_is_no_file_of_its_own_is_never_written_nor_read(self):
        """A link, a file with another name, a FIFO, for the log or the number beside it: the start says so, and what they lead
        to stays as it is. Put in place while the server runs, a deletion is not noted there either."""
        from theseed_server.play_store import StoreError
        self.start()
        self.player("1001", "阿石")
        self.stopper()
        elsewhere = self.base / "elsewhere"
        elsewhere.write_text("", "utf-8")
        log = self.outside / "erasures.jsonl"

        def link(path):
            os.symlink(elsewhere, path)

        def dangling(path):
            os.symlink(self.base / "nowhere", path)
        kinds = {"another name": lambda path: os.link(elsewhere, path)}
        if os.name == "posix":                                             # (elsewhere a link takes a privilege to make)
            kinds.update({"a link": link, "a link to nothing": dangling})
            kinds["a FIFO"] = os.mkfifo
        for name in ("erasures.jsonl", "erasures.jsonl.generation"):
            for kind, make in kinds.items():
                with self.subTest(name, kind=kind):
                    path, kept = self.outside / name, self.outside / "kept"
                    there = path.exists()
                    if there:
                        path.rename(kept)
                    make(path)
                    with self.assertRaises(StoreError) as caught:
                        self.start()
                    self.assertIn("play.erasure_log", str(caught.exception))
                    path.unlink()
                    if there:
                        kept.rename(path)
                    self.assertEqual(elsewhere.read_text("utf-8"), "")
                    self.assertFalse((self.base / "nowhere").exists())
        self.start()
        self.assertFalse(log.exists())
        os.link(elsewhere, log)
        with self.assertRaises(OSError):
            self.service._note_erasure("p_x", "delete")
        self.assertEqual(elsewhere.read_text("utf-8"), "")
        log.unlink()
        new = self.outside / "erasures.jsonl.generation.new"               # what is in the way of the new number goes, unread
        os.link(elsewhere, new)
        self.service._note_erasure("p_x", "delete")
        self.assertEqual((elsewhere.read_text("utf-8"), new.exists()), ("", False))
        self.assertIn('"p_x"', log.read_text("ascii"))

    @unittest.skipUnless(os.name == "posix", "modes are POSIX")
    def test_a_log_others_may_write_stops_the_start_and_one_they_may_read_is_said(self):
        """Whoever writes there could have a restore delete what players did. What nobody else can reach is not asked of: a mode
        says nothing below a directory they cannot enter, nor where the run script judged the host's directory (a mount of
        Docker Desktop may show every mode as 0777)."""
        from theseed_server.play_store import StoreError
        self.start()
        self.service._note_erasure("p_x", "delete")
        self.stopper()
        log, number = self.outside / "erasures.jsonl", self.outside / "erasures.jsonl.generation"

        def modes(base, outside, held, beside):
            for path, mode in ((self.base, base), (self.outside, outside), (log, held), (number, beside)):
                path.chmod(mode)
        self.whose()
        refused = (("directory", 0o755, 0o770, 0o600, 0o600), ("directory", 0o755, 0o1777, 0o600, 0o600), ("log", 0o755, 0o755, 0o620, 0o600),
                   ("log", 0o755, 0o711, 0o602, 0o600), ("number beside it", 0o755, 0o755, 0o600, 0o666))
        for what, *given in refused:
            with self.subTest(what, modes=[oct(m) for m in given]):
                modes(*given)
                with self.assertRaisesRegex(StoreError, f"its {what} is one others may change.*Nothing was changed"):
                    self.start()
                with mock.patch.dict(os.environ, {"SEED_ERASURE_CHECKED": str(self.outside)}):
                    self.start()
                self.stopper()
        for said, *given in ((0, 0o755, 0o700, 0o660, 0o660), (0, 0o700, 0o777, 0o666, 0o666), (0, 0o755, 0o755, 0o600, 0o644), (0, 0o755, 0o700, 0o644, 0o600),
                             (1, 0o755, 0o755, 0o644, 0o600)):
            with self.subTest(said=said, modes=[oct(m) for m in given]):
                modes(*given)
                self.start()
                self.assertEqual(self.log.getvalue().count("others may read play.erasure_log"), said)
                self.stopper()

    @unittest.skipUnless(os.name == "posix", "modes and links are POSIX")
    def test_what_was_looked_at_on_the_host_is_said_of_one_directory_alone(self):
        """`SEED_ERASURE_CHECKED` is the path of the mount the run script looked at. A log anywhere else (a tmpfs everybody may
        write in, a directory below the mount, a link to it), and a word that names no directory, is looked at as ever."""
        from theseed_server.play_store import StoreError
        self.whose()
        self.base.chmod(0o755), self.outside.chmod(0o755)
        shared, below = self.base / "tmp", self.outside / "sub"
        for place in (shared, below):
            place.mkdir()
            place.chmod(0o777)
        (self.base / "link").symlink_to(self.outside)
        given = str(self.outside)
        said = "SEED_ERASURE_CHECKED does not name the directory of play.erasure_log"
        for checked, place, open_, starts in (
                (given, self.outside, 0o777, True), (given + "/", self.outside, 0o777, True), (given, f"{given}/.", 0o777, True),
                ("1", self.outside, 0o777, False), ("0", self.outside, 0o777, False), ("", self.outside, 0o777, False),
                ("erasure", self.outside, 0o777, False), (str(self.base), self.outside, 0o777, False),
                (given, shared, 0o755, False), (given, below, 0o755, False), (given, self.base / "link", 0o777, False),
                (given, f"{given}/../tmp", 0o755, False), (str(self.base / "link"), self.base / "link", 0o777, False),
                (given, shared, 0o700, None), ("1", self.outside, 0o755, None)):
            with self.subTest(checked=checked.replace(str(self.base), ""), log=str(place).replace(str(self.base), ""), starts=starts):
                self.outside.chmod(open_ if starts is not None or place != shared else 0o755)
                shared.chmod(0o700 if starts is None else 0o777)
                self.play_overrides = {"erasure_log": f"{place}/erasures.jsonl"}
                with mock.patch.dict(os.environ, {"SEED_ERASURE_CHECKED": checked}):
                    if starts is False:
                        with self.assertRaisesRegex(StoreError, "others may change"):
                            self.start()
                    else:                         # (None: looked at, and nobody else may change it)
                        self.start()
                        self.stopper()
                self.assertEqual(self.log.getvalue().count(said), int(not starts and checked not in ("", "0")))

    @unittest.skipUnless(os.name == "posix", "owners are POSIX")
    def test_a_log_that_is_somebody_elses_stops_the_start(self):
        """An owner may change what is theirs, whatever its mode says now. Root's is nobody's who could not do as they like; and what
        its owner cannot get to is no matter."""
        from theseed_server.play_store import StoreError
        self.start()
        self.service._note_erasure("p_x", "delete")
        self.stopper()
        outside = str(self.outside)
        log, number = f"{self.outside}/erasures.jsonl", f"{self.outside}/erasures.jsonl.generation"
        whose = self.whose()
        other = os.geteuid() + 1
        for what, path, modes in (("directory", outside, (0o755, 0o755)), ("directory", outside, (0o755, 0o700)), ("log", log, (0o755, 0o755)), ("number beside it", number, (0o755, 0o755)),
                                  ("directory", outside, (0o711, 0o700))):
            with self.subTest(what, modes=modes):
                self.base.chmod(modes[0]), self.outside.chmod(modes[1])
                whose.clear()
                whose[path] = other
                with self.assertRaisesRegex(StoreError, f"its {what} is another user's \\(uid {other}\\).*uid {os.geteuid()}.*Nothing was changed"):
                    self.start()
                with mock.patch.dict(os.environ, {"SEED_ERASURE_CHECKED": str(self.outside)}):
                    self.start()
                self.stopper()
        for given, modes in (({outside: 0, log: 0, number: 0}, (0o755, 0o755)), ({log: other, number: other}, (0o755, 0o700)), ({outside: other, log: other}, (0o700, 0o755))):
            with self.subTest(given={os.path.basename(k): v for k, v in given.items()}, modes=modes):
                self.base.chmod(modes[0]), self.outside.chmod(modes[1])
                whose.clear()
                whose.update(given)
                self.start()
                self.stopper()
        whose.clear()                                                     # a way another user may open again is no closed one
        whose.update({str(self.base): other, number: other})
        self.base.chmod(0o700), self.outside.chmod(0o755)
        with self.assertRaisesRegex(StoreError, f"on the way to it, {self.base} is another user's .uid {other}"):
            self.start()

    @unittest.skipUnless(os.name == "posix", "links and modes are POSIX")
    def test_what_is_beside_the_log_is_looked_at_itself_and_a_failure_is_said(self):
        """A link is refused as one, never judged by what it leads to (chmod would change that); and what the system says of a path
        that cannot be looked at is a start's refusal, not an error out of it."""
        from theseed_server.play_store import StoreError
        self.start()
        self.service._note_erasure("p_x", "delete")
        self.stopper()
        self.whose()
        self.base.chmod(0o755), self.outside.chmod(0o755)
        number, kept = self.outside / "erasures.jsonl.generation", self.outside / "kept"
        number.rename(kept)
        open_to_all = self.base / "open"
        open_to_all.write_text("{}", "utf-8")
        open_to_all.chmod(0o666)
        for where in (open_to_all, Path("/dev/null"), number, self.base / "nowhere"):
            with self.subTest(str(where.name)):
                number.symlink_to(where)
                with self.assertRaises(StoreError) as caught:
                    self.start()
                self.assertIn("it is a link", str(caught.exception))
                self.assertNotIn("chmod", str(caught.exception))
                number.unlink()
        kept.rename(number)
        known = play_outside.os

        def refused(path, **kw):
            if path == number.name:
                raise OSError(13, "Permission denied", str(path))
            return known.stat(path, **kw)
        with mock.patch.object(play_outside, "os", StandIn(stat=refused, fstat=known.fstat)), self.assertRaisesRegex(StoreError, "play.erasure_log.*Permission denied.*Nothing was changed") as caught:
            self.start()
        self.assertNotIn(str(self.base), str(caught.exception))
        self.start()

    @unittest.skipUnless(os.name == "posix", "modes, owners and links are POSIX")
    def test_nobody_else_can_put_another_directory_in_the_place_of_the_logs(self):
        """Its own mode says nothing of that: a directory is moved away by whoever may change the one above it, and a link by whoever
        may change the one it is in. Each directory gone through is asked, on the way a link leads too."""
        from theseed_server.play_store import StoreError
        whose, other = self.whose(), os.geteuid() + 1
        self.base.chmod(0o755)
        shared, away, sticky = self.base / "shared", self.base / "away", self.base / "sticky"
        for path, mode in ((shared, 0o755), (shared / "deep", 0o755), (shared / "deep" / "log", 0o700), (away, 0o755), (away / "log", 0o700),
                           (sticky, 0o1777), (sticky / "log", 0o700)):
            path.mkdir()
            path.chmod(mode)
        (self.base / "link").symlink_to(away / "log")
        (shared / "round").symlink_to("../away/./log/../log")
        (shared / "far").symlink_to(away / "log")
        (sticky / "link").symlink_to(away)
        (self.base / "loop").symlink_to(self.base / "loop")
        with self.assertRaises(OSError) as caught:
            play_outside.way_in(str(self.base / "loop"))
        self.assertEqual(caught.exception.errno, errno.ELOOP)
        plain, by_link, around, in_sticky = shared / "deep" / "log", self.base / "link", shared / "round", sticky / "link" / "log"
        for log, modes, owners, said in (
                (plain, {}, {}, None), (by_link, {}, {}, None), (around, {}, {}, None), (in_sticky, {}, {}, None), (sticky / "log", {}, {}, None),
                (plain, {shared: 0o775}, {}, shared), (plain, {shared: 0o757}, {}, shared), (plain, {shared / "deep": 0o777}, {}, shared / "deep"),
                (plain, {}, {shared: other}, shared), (plain, {}, {shared: 0}, None), (plain, {shared: 0o1777}, {}, None),
                (plain, {shared: 0o1777}, {shared: other}, shared),               # (whoever owns a sticky one moves what they like)
                (plain, {shared: 0o1777}, {shared / "deep": other}, shared / "deep"),
                (by_link, {away: 0o777}, {}, away), (around, {away: 0o775}, {}, away), (around, {shared: 0o777}, {}, shared), (by_link, {}, {away: other}, away),
                (in_sticky, {}, {sticky / "link": other}, sticky / "link"), (by_link, {}, {by_link: other}, by_link),
                (plain, {shared: 0o700, shared / "deep": 0o777}, {shared / "deep": other}, None),       # nobody else gets that far in
                (plain, {shared: 0o700}, {shared: other}, shared),                # (whose it is may open it again)
                (around, {shared: 0o700, away: 0o777}, {}, away), (shared / "far", {shared: 0o700, away: 0o777}, {}, away)):     # (the link leads out of there again)
            with self.subTest(str(log.relative_to(self.base)), modes={p.name: oct(m) for p, m in modes.items()}, owners={p.name: u for p, u in owners.items()}):
                before = {path: path.stat().st_mode for path in modes}
                for path, mode in modes.items():
                    path.chmod(mode)
                whose.clear()
                whose.update({str(path): uid for path, uid in owners.items()})
                self.play_overrides = {"erasure_log": str(log / "erasures.jsonl")}
                if said is None:
                    self.start()
                    self.service._note_erasure("p_x", "delete")
                    self.assertEqual(sorted(p.name for p in Path(os.path.realpath(log)).iterdir()), ["erasures.jsonl", "erasures.jsonl.generation"])
                    self.stopper()
                    for path in log.iterdir():
                        path.unlink()
                else:
                    with self.assertRaises(StoreError) as caught:
                        self.start()
                    self.assertIn(f"on the way to it, {said} ", str(caught.exception))
                    self.assertIn("Nothing was changed", str(caught.exception))
                    with mock.patch.dict(os.environ, {"SEED_ERASURE_CHECKED": str(log)}):
                        if os.path.realpath(log) != str(log):      # (a way that leads elsewhere is not what was looked at)
                            self.assertRaises(StoreError, self.start)
                        else:
                            self.start()
                            self.stopper()
                            for path in log.iterdir():
                                path.unlink()
                for path, mode in before.items():
                    path.chmod(mode)

    @unittest.skipUnless(os.name == "posix", "Windows renames no directory somebody has open below")
    def test_what_was_looked_at_is_what_is_written_in_whatever_comes_in_its_place(self):
        """Another directory, a link to one or nothing at the log's path, while the server runs or right after its start looked: the
        work is not done rather than noted where no restore reads it, and nothing is written into what was put there."""
        from theseed_server.play_store import StoreError
        away, theirs = self.base / "away", self.base / "theirs"
        theirs.mkdir()
        puts = {"a link": lambda: self.outside.symlink_to(theirs), "another directory": lambda: self.outside.mkdir(), "nothing": lambda: None}

        def put_back():
            if self.outside.is_symlink():
                self.outside.unlink()
            elif self.outside.exists():
                self.assertEqual(list(self.outside.iterdir()), [])
                self.outside.rmdir()
            away.rename(self.outside)
        self.start()
        a = self.player("1001", "阿石")
        kept = {p.name: p.read_bytes() for p in self.outside.iterdir()}
        for what, put in puts.items():
            with self.subTest(what):
                self.outside.rename(away)
                put()
                with self.assertRaises(PlayError) as caught:
                    self.service.delete_actions(a.player_id)
                self.assertEqual(caught.exception.code, "delete_incomplete")
                with self.assertRaisesRegex(StoreError, "another directory is in its place"):
                    self.service._erasures_since(0)               # (never as if nothing had been noted)
                self.assertEqual((list(theirs.iterdir()), {p.name: p.read_bytes() for p in away.iterdir()}), ([], kept))
                put_back()
        self.service.delete_actions(a.player_id)
        self.assertEqual(len((self.outside / "erasures.jsonl").read_text("ascii").splitlines()), 1)
        self.stopper()
        real = play_outside.way_in

        def swapped(place, **kw):
            found = real(place, **kw)
            self.outside.rename(away)
            put()
            return found
        for what, put in puts.items():
            with self.subTest(what, when="at the start"):
                with mock.patch.object(play_outside, "way_in", swapped), self.assertRaisesRegex(StoreError, "another directory is in its place"):
                    self.start()
                self.assertEqual(list(theirs.iterdir()), [])
                put_back()
        self.start()

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "it counts the open descriptors")
    def test_the_directory_is_let_go_of(self):
        def held():
            return [p for p in (os.readlink(f"/proc/self/fd/{fd}") for fd in os.listdir("/proc/self/fd") if os.path.lexists(f"/proc/self/fd/{fd}"))
                    if p in (str(self.outside), str(self.base), "/")]
        from theseed_server.play_store import StoreError
        before = held()
        self.start()
        self.assertIn(str(self.outside), held())
        service = self.service
        self.stopper()
        self.assertEqual(held(), before)
        with self.assertRaises(OSError):                          # (nor is it the working directory then)
            service._append_erasure({})
        self.outside.joinpath("erasures.jsonl.generation").write_text("{", "utf-8")
        with self.assertRaises(StoreError):
            self.start()
        self.assertEqual(held(), before)

    @unittest.skipUnless(sys.platform == "linux" and os.geteuid() != 0, "a directory is gone through without a leave to read it (O_PATH)")
    def test_a_directory_on_the_way_need_not_be_one_the_server_may_read(self):
        between = self.base / "between"
        (between / "log").mkdir(parents=True, mode=0o700)
        between.chmod(0o311)
        self.addCleanup(between.chmod, 0o700)
        self.play_overrides = {"erasure_log": str(between / "log" / "erasures.jsonl")}
        self.start()
        self.service._note_erasure("p_x", "delete")

    @unittest.skipUnless(os.name == "posix", "a directory is synced on POSIX")
    def test_the_first_line_is_on_the_disk_with_the_logs_name(self):
        self.start()
        synced, real, outside = [], os.fsync, self.service.outside
        with mock.patch.object(play_outside, "os", StandIn(fsync=lambda fd: (synced.append(fd), real(fd)))):
            self.service._append_erasure({"player_id": "p_x"})
            self.assertEqual(synced, [outside.fd])
            self.service._append_erasure({"player_id": "p_y"})
            self.assertEqual(synced, [outside.fd])
            (self.outside / "erasures.jsonl").unlink()
        with mock.patch.object(outside, "sync", side_effect=OSError(5, "Input/output error")), self.assertRaises(OSError):
            self.service._append_erasure({"player_id": "p_z"})
        self.assertEqual((self.outside / "erasures.jsonl").read_bytes(), b"")         # not noted: the work is given again

    def test_what_the_start_tries_the_log_with_is_nobody_elses_file(self):
        """Another process on the same log (a server that stops while this one starts) may be writing the number: the file
        it writes stays as it is. What is tried with is new, and gone after a failure too."""
        theirs = [self.outside / "erasures.jsonl.generation.new", self.outside / "erasures.jsonl.generation"]
        for path in theirs:
            path.write_text("7", "ascii")
        tried, real, close = [], os.open, os.close

        def noted(path, flags, *args, **kw):
            fd = real(path, flags, *args, **kw)
            if flags & (os.O_WRONLY | os.O_RDWR):
                tried.append((os.path.basename(path), flags, fd))
            return fd

        def failing(fd):
            close(fd)
            if len(tried) > 2 and fd == tried[-1][2]:
                raise OSError(5, "Input/output error")
        try_it = self.try_the_log
        from theseed_server.play_store import StoreError
        with mock.patch.object(play_module.os, "open", noted):
            try_it(), try_it()
            with mock.patch.object(play_module.os, "close", failing), self.assertRaisesRegex(StoreError, "Input/output error"):
                try_it()
        self.assertEqual(len({path for path, _, _ in tried}), 3)
        for path, flags, _ in tried:
            self.assertEqual(flags & (os.O_CREAT | os.O_EXCL), os.O_CREAT | os.O_EXCL)
            self.assertNotIn(path, [p.name for p in theirs])
        self.assertEqual(sorted(self.outside.iterdir()), sorted(theirs))
        self.assertEqual([p.read_text("ascii") for p in theirs], ["7", "7"])

    def test_nobody_waits_for_a_removal_that_waits_for_a_slow_disk(self):
        """What clears the temporary files may not run while the generation is being written, whose write leaves one. A
        reset or a deletion that comes then waits, and lets everybody else's requests go on."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        for command in (self.service.delete_actions, self.service.reset_character):
            with self.subTest(command.__name__):
                self.service.erasure_lock.acquire()                      # (as a withdrawal on a slow disk holds it)
                try:
                    thread = threading.Thread(target=lambda: (command(a.player_id)), daemon=True)
                    thread.start()
                    thread.join(0.5)
                    self.assertTrue(thread.is_alive())
                    since = time.monotonic()
                    for _ in range(5):
                        self.assertEqual(b.call("GET", "/play/v1/me")[0], 200)
                    self.assertLess(time.monotonic() - since, 2)
                finally:
                    self.service.erasure_lock.release()
                thread.join(20)
                self.assertFalse(thread.is_alive())
        self.assertEqual([json.loads(line)["kind"] for line in (self.outside / "erasures.jsonl").read_text("ascii").splitlines()],
                         ["delete", "reset"])

    def test_an_older_data_directory_asks_for_after_restore(self):
        self.start()
        a = self.player("1001", "阿石")
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))       # while it runs
        self.service.delete_actions(a.player_id)
        self.stopper()
        for _ in range(2):                                        # refused as often as it is asked, and nothing changed
            shutil.rmtree(self.base / "data")
            shutil.copytree(kept, self.base / "data")
            self.assert_refused()
            self.assert_refused()
        self.clock[0] += 5
        self.restored()
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 401)
        self.restart()                                            # and from then on as ever
        self.restart()

    def test_a_backup_of_the_run_that_just_stopped_is_told_though_nothing_was_deleted(self):
        self.start()
        self.player("1001", "阿石")                                # (their session would be good again)
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        self.stopper()
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        self.assert_refused()

    def test_a_backup_of_the_run_that_was_killed_after_a_deletion_is_told_too(self):
        self.start()
        a = self.player("1001", "阿石")
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        self.service.delete_actions(a.player_id)
        outside = {p.name: p.read_bytes() for p in self.outside.iterdir()}
        self.stopper()
        for name, held in outside.items():                        # as they were when the process was killed
            (self.outside / name).write_bytes(held)
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        self.assert_refused()

    def test_the_first_start_with_it_a_new_log_and_no_log_are_never_taken_for_a_rollback(self):
        self.play_overrides = {}
        self.start()
        self.player("1001", "阿石")
        self.assertEqual([p.name for p in self.outside.iterdir()], [])
        self.play_overrides = {"erasure_log": str(self.outside / "erasures.jsonl")}
        self.restart()                                            # the log set for the first time
        self.restart()
        self.stopper()
        for path in self.outside.iterdir():                       # the directory outside lost, or another one
            path.unlink()
        self.start()
        self.restart()

    def test_once_a_deletion_is_noted_every_backup_of_before_it_is_told_wherever_a_stop_comes(self):
        """The numbers go up before the line is written: stopped before the line, the command was not done and is given
        again; from the line on, no earlier <data> starts without --after-restore."""
        class Killed(BaseException):
            pass

        def stop(*args):
            raise Killed
        log = self.outside / "erasures.jsonl"
        for where in ("before the numbers", "between the two", "before the line", "after the line"):
            with self.subTest(where):
                for place in (self.base / "data", self.base / "kept"):
                    shutil.rmtree(place, True)
                for path in self.outside.iterdir():
                    path.unlink()
                self.start()
                a = self.player("1001", "阿石")
                kept = self.base / "kept"
                shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
                real_note, real_open = self.service._note_erasure, os.open
                if where == "before the numbers":
                    patched = mock.patch.object(self.service, "_raise_generation", stop)
                elif where == "after the line":
                    patched = mock.patch.object(self.service, "_note_erasure", lambda *args: (real_note(*args), stop()))
                else:
                    ends = ".generation.new" if where == "between the two" else "erasures.jsonl"
                    patched = mock.patch.object(play_module.os, "open", lambda path, *args, **kw: stop() if str(path).endswith(ends)
                                                else real_open(path, *args, **kw))
                with patched, self.assertRaises(Killed):
                    self.service.delete_actions(a.player_id)
                self.assertEqual(log.exists(), where == "after the line")
                outside = {path.name: path.read_bytes() for path in self.outside.iterdir()}
                self.stopper()
                for path in self.outside.iterdir():
                    path.unlink()
                for name, held in outside.items():                # as they were when the process was killed
                    (self.outside / name).write_bytes(held)
                shutil.rmtree(self.base / "data")
                shutil.copytree(kept, self.base / "data")
                if where in ("before the line", "after the line"):
                    self.assert_refused()
                else:                                             # nothing was noted, so nothing noted is lost
                    self.start()
                    self.stopper()

    def test_a_new_data_directory_beside_a_log_that_was_kept_is_no_backup(self):
        self.start()
        self.player("1001", "阿石")
        self.restart()
        outside = json.loads((self.outside / "erasures.jsonl.generation").read_text("utf-8"))["generation"]
        self.stopper()
        for made in (False, True):                                # no directory at all, or one with the token alone
            with self.subTest(made):
                shutil.rmtree(self.base / "data")
                if made:
                    (self.base / "data").mkdir(mode=0o700)
                self.start()
                held = json.loads((self.base / "data" / "play" / "generation.json").read_text("utf-8"))["generation"]
                self.assertGreater(held, outside)
                self.stopper()
        shutil.rmtree(self.base / "data")
        self.outside.joinpath("erasures.jsonl.generation").rename(self.base / "later")
        self.start()
        a = self.player("1001", "阿石")
        self.play_turn(a, "#look 看看")
        self.stopper()
        (self.base / "later").replace(self.outside / "erasures.jsonl.generation")
        (self.base / "data" / "play" / "players.json").rename(self.base / "players.json")          # part of a backup is one
        self.assert_refused()

    def test_a_restore_is_marked_before_the_world_is_opened(self):
        """The backup holds a reset half done: the open does the rest and notes it, which brings <data>'s number up to the
        newest. A stop right after leaves RESTORE, so a start that forgets the option is refused all the same."""
        self.start()
        a = self.player("1001", "阿石")
        kept = self.base / "kept"
        with mock.patch.object(self.service, "_forget_character", side_effect=OSError(28, "No space left on device")), \
                self.assertRaises(PlayError):
            self.service.reset_character(a.player_id)
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        self.service.reset_character(a.player_id)
        self.stopper()
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        with mock.patch.object(PlayService, "_begin", side_effect=RuntimeError("stopped")), self.assertRaises(RuntimeError):
            self.restored()
        self.assertTrue((self.base / "data" / "play" / "restore.json").is_file())
        self.assert_refused()
        self.restored()
        self.restart()
        self.assertEqual(a.call("GET", "/play/v1/me")[0], 401)

    def test_a_line_that_fails_takes_back_no_line_but_its_own(self):
        """A consent withdrawn and an operator's reset write to one log. While the first is being written the second waits;
        so what the first takes back when it fails is never the second's line, noted and reported done."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        path, real = self.outside / "erasures.jsonl", os.write
        writing, go_on = threading.Event(), threading.Event()

        def half(fd, data):
            if a.player_id.encode() in data:
                real(fd, data[:20])
                writing.set()
                go_on.wait(20)
                raise OSError(28, "No space left on device")
            return real(fd, data)
        failed: list = []

        def first():
            try:
                self.service._note_erasure(a.player_id, "withdraw")
            except OSError as failure:
                failed.append(failure.errno)
        with mock.patch.object(play_module.os, "write", half):
            threads = [threading.Thread(target=first, daemon=True),
                       threading.Thread(target=self.service.reset_character, args=(b.player_id,), daemon=True)]
            threads[0].start()
            self.assertTrue(writing.wait(10))
            threads[1].start()
            threads[1].join(0.3)
            self.assertTrue(threads[1].is_alive())                    # it waits: its line is not written among the other's
            go_on.set()
            for thread in threads:
                thread.join(20)
        self.assertEqual(failed, [28])
        self.assertEqual([(e["player_id"], e["kind"]) for e in map(json.loads, path.read_text("ascii").splitlines())],
                         [(b.player_id, "reset")])

    def test_a_disk_that_takes_a_part_of_a_line_leaves_none_of_it(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        self.service.reset_character(b.player_id)
        path = self.outside / "erasures.jsonl"
        before, real = path.read_bytes(), os.write

        rest: list[int] = []

        def short(fd, data):
            """20 bytes of a line go, then nothing more."""
            if b"player_id" in data and not rest:
                rest.append(1)
                return real(fd, data[:20])
            if rest:
                raise OSError(28, "No space left on device")
            return real(fd, data)
        with mock.patch.object(play_module.os, "write", short), self.assertRaises(PlayError) as caught:
            self.service.reset_character(a.player_id)
        self.assertEqual(caught.exception.code, "reset_incomplete")
        self.assertEqual(path.read_bytes(), before)
        path.write_bytes(before + b'{"player_id": "p_')           # a line an older server left cut
        self.service.reset_character(a.player_id)
        lines = path.read_bytes().splitlines()
        self.assertEqual([json.loads(line)["player_id"] for line in lines], [b.player_id, a.player_id])       # (the cut one went)

    @unittest.skipUnless(os.path.isdir("/proc/self/fd"), "it asks which file is written by its descriptor")
    def test_a_number_the_disk_takes_a_part_of_is_not_the_new_one(self):
        self.start()
        a = self.player("1001", "阿石")
        outside = self.outside / "erasures.jsonl.generation"
        before, real = outside.read_bytes(), os.write
        seen: list[bytes] = []

        def short(fd, data):
            if str(self.outside) not in os.readlink(f"/proc/self/fd/{fd}"):
                return real(fd, data)
            if seen:
                return 0                                          # no more goes to that disk
            if b"generation" in data:
                seen.append(data)
                return real(fd, data[:4])
            return real(fd, data)
        with mock.patch.object(play_module.os, "write", short), self.assertRaises(PlayError):
            self.service.reset_character(a.player_id)
        self.assertEqual(len(seen), 1)
        self.assertEqual(outside.read_bytes(), before)

    def test_a_deletion_is_not_done_while_the_numbers_cannot_be_written(self):
        self.start()
        a = self.player("1001", "阿石")
        real = self.service.files.write
        self.service.files.write = lambda rel, value: (_ for _ in ()).throw(OSError(28, "No space left on device")) \
            if rel == "generation.json" else real(rel, value)
        with self.assertRaises(PlayError) as caught:
            self.service.delete_actions(a.player_id)
        self.assertEqual(caught.exception.code, "delete_incomplete")
        self.assertFalse((self.outside / "erasures.jsonl").exists())
        self.service.files.write = real
        self.service.delete_actions(a.player_id)
        self.assertEqual(len((self.outside / "erasures.jsonl").read_text("utf-8").splitlines()), 1)

    def test_a_number_outside_that_cannot_be_read_refuses_the_start(self):
        self.start()
        self.stopper()
        (self.outside / "erasures.jsonl.generation").write_text("{", "utf-8")
        from theseed_server.play_store import StoreError
        with self.assertRaises(StoreError):
            self.start()


# --------------------------------------------------------------------------- m5: the withdrawals the log keeps


class WithdrawalLogTests(SecurityCase):
    def setUp(self):
        super().setUp()
        self.erasures = self.base / "outside" / "erasures.jsonl"
        self.erasures.parent.mkdir()
        self.play_overrides = {"erasure_log": str(self.erasures), "consent": PlayConsent(enabled=True)}

    def put(self, client, collect: bool):
        status, _, _, body = client.call("PUT", "/play/v1/me/consent", {"collect": collect},
                                         headers={"Origin": test_play.ORIGIN, "X-Seed-CSRF": client.csrf})
        self.assertEqual(status, 200, body)
        self.clock[0] += 61

    def lines(self) -> int:
        return len(self.erasures.read_text("utf-8").splitlines()) if self.erasures.exists() else 0

    def test_one_line_a_player_a_day_and_a_restart_forgets_nothing(self):
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        for _ in range(5):
            self.put(a, True), self.put(a, False)
        self.assertEqual(self.lines(), 1)
        self.restart()
        self.put(a, True), self.put(a, False)
        self.assertEqual(self.lines(), 1)
        self.put(b, True), self.put(b, False)
        self.assertEqual(self.lines(), 2)
        self.clock[0] += 86400
        a = self.login("1001")
        self.put(a, True), self.put(a, False)
        self.assertEqual(self.lines(), 3)

    def test_a_withdrawal_being_noted_holds_up_nobody_else(self):
        """The log and the number may be on a slow disk: the first of a day and a later one are both written outside the
        lock everybody's requests take. The player's own next answer waits its turn, and so does a stop."""
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
        real = self.service._raise_generation
        for again in (False, True):
            with self.subTest(again=again):
                self.put(a, True)
                began, go_on, answers = threading.Event(), threading.Event(), []

                def slow():
                    began.set()
                    go_on.wait(20)
                    real()
                with mock.patch.object(self.service, "_raise_generation", slow):
                    ask = lambda collect: a.call("PUT", "/play/v1/me/consent", {"collect": collect},      # noqa: E731
                                                 headers={"Origin": test_play.ORIGIN, "X-Seed-CSRF": a.csrf})
                    thread = threading.Thread(target=lambda: answers.append(ask(False)), daemon=True)
                    thread.start()
                    self.assertTrue(began.wait(10))
                    since = time.monotonic()
                    self.assertEqual(b.call("GET", "/play/v1/me")[0], 200)
                    self.assertEqual(self.play_turn(b, "#look 看看")["status"], "committed")
                    self.service.tick()
                    self.assertLess(time.monotonic() - since, 5)
                    self.assert_error(ask(True), 503, "server_busy")          # it would be written over by the one before
                    self.assertEqual(self.service.consenting_players()["players"], [a.player_id])
                    if again:
                        stop = threading.Thread(target=self.stopper, daemon=True)
                        stop.start()
                        stop.join(0.5)
                        self.assertTrue(stop.is_alive())
                    go_on.set()
                    thread.join(20)
                    if again:
                        stop.join(20)
                        self.assertFalse(stop.is_alive())
                self.assertEqual(self.lines(), 1)
                if not again:
                    self.assertEqual(answers[0][0], 200)
                    self.assertEqual(self.service.consenting_players()["players"], [])
        self.start()                                                  # (the last thing before the stop was kept)
        self.assertEqual(self.service.consenting_players()["players"], [])

    def test_a_withdrawal_holds_though_the_character_is_reset_while_it_is_noted(self):
        """The log says it was withdrawn, so the record does, whatever became of the character: gone, or already another,
        of which the page that asked is told nothing."""
        for anew in (False, True):
            with self.subTest(anew=anew):
                shutil.rmtree(self.base / "data", True)
                self.erasures.unlink(missing_ok=True)
                self.start()
                a = self.player("1001", "阿石")
                self.put(a, True)
                view = a.call("GET", "/play/v1/session")[3]["session"]["view"]
                real = self.service._note_erasure

                def meanwhile(pid, kind, *begun):
                    real(pid, kind, *begun)
                    if kind == "withdraw":
                        self.service.reset_character(pid)
                        if anew:
                            self.assertEqual(a.call("POST", "/play/v1/character", {"name": "晨星"})[0], 201)
                with mock.patch.object(self.service, "_note_erasure", meanwhile):
                    status, _, _, body = a.call("PUT", "/play/v1/me/consent", {"collect": False},
                                                headers={"Origin": test_play.ORIGIN, "X-Seed-CSRF": a.csrf, "X-Seed-View": view})
                self.assertEqual((status, body["me"], body["consent"]["state"]), (200, None, "declined"))
                self.assertNotIn("晨星", json.dumps(body, ensure_ascii=False))
                self.assertEqual([json.loads(line)["kind"] for line in self.erasures.read_text("utf-8").splitlines()], ["withdraw", "reset"])
                self.assertEqual((self.service.consenting_players()["players"], self.service.consenting), ([], set()))
                self.restart()
                self.assertEqual(self.service.consenting_players()["players"], [])
                self.stopper()

    def test_a_reset_that_ends_while_the_answer_is_made_is_no_failure(self):
        """The world lets the player go under its own lock: whoever looks them up twice may find them only once. A
        withdrawal is answered with `me: null` then, and `/me` with what it had read."""
        class Going(dict):
            """A table that a player leaves as soon as they were looked up."""
            def __contains__(self, key):
                there = super().__contains__(key)
                self.pop(key, None)
                return there

            def get(self, key, default=None):
                return self.pop(key, default)
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True)
        ask = lambda method, path, body=None: a.call(method, path, body, headers={      # noqa: E731
            "Origin": test_play.ORIGIN, "X-Seed-CSRF": a.csrf})
        world = self.service.world
        layer = world.players[a.player_id]
        with mock.patch.object(world, "players", Going(world.players)):
            status, _, _, body = ask("PUT", "/play/v1/me/consent", {"collect": False})
        self.assertEqual((status, body["me"], body["consent"]["state"]), (200, None, "declined"))
        for path in ("/play/v1/me", "/play/v1/npcs"):
            with self.subTest(path), mock.patch.object(world, "players", Going(world.players)):
                self.assertEqual(ask("GET", path)[0], 200)
                with self.service.lock:
                    world.players[a.player_id] = layer
                    self.assertIs(self.service._shown_layer(a.player_id), layer)

    def test_a_reset_that_begins_after_the_withdrawal_was_kept_does_not_hide_it(self):
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True)
        real = self.service.me_answer

        def reset_first(pid, session_hash):
            self.service.reset_character(pid)
            return real(pid, session_hash)
        with mock.patch.object(self.service, "me_answer", reset_first):
            status, _, _, body = a.call("PUT", "/play/v1/me/consent", {"collect": False},
                                        headers={"Origin": test_play.ORIGIN, "X-Seed-CSRF": a.csrf})
        self.assertEqual((status, body["me"], body["consent"]["state"]), (200, None, "declined"))
        self.assertEqual(self.service.consenting_players()["players"], [])
        # a file that cannot be read is another matter: the character is there, and nobody is told that it is not
        b = self.player("1002", "小滿")
        self.put(b, True)
        with mock.patch.object(self.service.world, "settle_player", return_value=False):
            self.assert_error(b.call("PUT", "/play/v1/me/consent", {"collect": False},
                                     headers={"Origin": test_play.ORIGIN, "X-Seed-CSRF": b.csrf}), 503, "server_busy")

    def test_a_second_withdrawal_of_a_day_raises_the_number_too(self):
        """It writes no line, and a backup of between the two is told for one all the same: a start that forgets
        --after-restore would take the consent for given."""
        from theseed_server.play_store import StoreError
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True), self.put(a, False), self.put(a, True)
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        with mock.patch.object(self.service, "_raise_generation", side_effect=OSError(28, "No space left on device")):
            answer = a.call("PUT", "/play/v1/me/consent", {"collect": False},
                            headers={"Origin": test_play.ORIGIN, "X-Seed-CSRF": a.csrf})
        self.assert_error(answer, 500, "consent_incomplete")
        self.assertEqual(self.service.consenting_players()["players"], [a.player_id])
        self.put(a, False)
        self.assertEqual(self.lines(), 1)
        with mock.patch.object(PlayService, "_next_generation"):            # killed: nothing is written at the stop
            self.stopper()
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        with self.assertRaisesRegex(StoreError, "--after-restore"):
            self.start()

    def test_a_withdrawal_after_the_backup_holds_whenever_the_line_of_its_day_was_written(self):
        self.start()
        a = self.player("1001", "阿石")
        self.put(a, True), self.put(a, False), self.put(a, True)   # the day's line is before the backup
        since = self.clock[0]
        kept = self.base / "kept"
        shutil.copytree(self.base / "data", kept, ignore=shutil.ignore_patterns("*.lock"))
        self.put(a, False)
        self.assertEqual(self.lines(), 1)
        self.stopper()
        shutil.rmtree(self.base / "data")
        shutil.copytree(kept, self.base / "data")
        plain = self.settings
        self.settings = lambda **play: replace(plain(**play), after_restore=since).check()
        self.start()
        self.assertEqual(self.service.consenting_players()["players"], [])


# --------------------------------------------------------------------------- m6: what the opening card shows


class OpeningCardTests(unittest.TestCase):
    def test_the_intro_is_a_quotation_or_nothing(self):
        cases = {"> 海風吹過堤面。": "海風吹過堤面。",
                 "# 標題\n\n這一段是寫給作者的說明。\n": "",
                 "<!--\n> 結局的祕密\n作者筆記\n-->\n\n> 海風吹過堤面。\n": "海風吹過堤面。",
                 "<!-- 一行 --> \n<!-- 沒有結尾\n> 祕密\n": "",
                 "```\n> 程式碼\n```\n": "",
                 "> 📖 [示範](https://example.org/)\n\n內文": "",
                 "> 📖 [示範](https://example.org/)\n\n> 海風吹過堤面。": "海風吹過堤面。"}
        for body, intro in cases.items():
            with self.subTest(body):
                self.assertEqual(opening_text(body, OPENING_INTRO_CHARS), intro)

    def test_a_quest_is_told_unless_a_flag_it_waits_for_is_missing(self):
        def quest(title, rules=None, **meta):
            rules = rules or {}
            return SimpleNamespace(meta={"title": title, **meta}, rules=rules, flags=list(rules), until_flags=(), during=())
        other = quest("別的任務", {"met": {}, "flag-seen": {}})
        shared = {"shared_flags": {"gate": {"owner": "zone-a"}, "flag_a": {"owner": "zone-a"}}}
        cases = [("開場", quest("開場", {"first": {"requires_flags": []}, "done": {"requires_flags": ["first"]}}), None),
                 ("文字的條件", quest("文字的條件", prerequisites=["抵達第二層", "建議等級 Lv.13", "完成報到（met）", "not_declared",
                                                                  "zone-b/gate", "zone-a/met"]), None),
                 ("別的任務的旗標", quest("別的任務的旗標", {"late": {"requires_flags": ["met"]}}), "met"),
                 ("別區的旗標", quest("別區的旗標", {"late": {"requires_flags": ["zone-a/gate"]}}), "zone-a/gate"),
                 ("寫明的旗標", quest("寫明的旗標", prerequisites=["抵達第二層", "met"]), "met"),
                 ("寫明的旗標二", quest("寫明的旗標二", prerequisites=["flag-seen"]), "flag-seen"),
                 ("寫明別區的旗標", quest("寫明別區的旗標", prerequisites=["zone-a/gate"]), "zone-a/gate"),
                 ("寫明別區的旗標二", quest("寫明別區的旗標二", prerequisites=["zone-a/flag_a"]), "zone-a/flag_a"),
                 ("空的條件", quest("空的條件", prerequisites=[]), None)]
        for title, one, needs in cases:
            zone = SimpleNamespace(name="區", quests=[one, other], readme_meta={}, world=shared)
            told = lambda *held: PlayService._opening_of(SimpleNamespace(zones={"z": zone}, _intros={"z": ""}),    # noqa: E731
                                                         "z", frozenset(held))
            with self.subTest(title):
                self.assertEqual(title in told("other", "gate", "zone-b/met")["quests"], needs is None)
                self.assertEqual(title in json.dumps(told(), ensure_ascii=False), needs is None)
                self.assertIn(title, told(needs or "x")["quests"])


class OpeningFlagTests(SecurityCase):
    def test_a_title_that_waits_for_a_flag_is_told_once_it_holds_for_the_player(self):
        """The world's flag holds for everybody, a player's own for them alone; one of another zone counts too."""
        pack = self.base / "pack"
        shutil.copytree(test_play.PACK, pack)
        quest = pack / "zones" / "zone-b" / "quests" / "quest-tide.md"
        texts = {"world": "relic_found", "own": "keepsake_received"}
        plain, original = self.settings, quest.read_text("utf-8")
        self.settings = lambda **play: replace(plain(**play), root=pack).check()
        for whose, flag in texts.items():
            with self.subTest(whose):
                shutil.rmtree(self.base / "data", True)
                quest.write_text(original.replace('prerequisites:\n', f'prerequisites:\n  - "zone-a/{flag}"\n', 1), "utf-8")
                self.assertNotEqual(quest.read_text("utf-8"), original)
                self.start()
                self.model.scripts["#keepsake"] = (plan("收下信物", ["老船家"], ["keepsake_received"]),
                                                   scene("老船家把貝殼放進你手裡。", ["老船家"], [("老船家", "收好。")]))
                a, b, c = self.player("1001", "阿石"), self.player("1002", "小滿", "zone-b"), self.player("1003", "晨星")
                told = lambda who: who.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"]     # noqa: E731
                self.assertEqual(told(b), [])
                self.assertEqual(self.play_turn(a, "#relic 翻找木箱" if whose == "world" else "#keepsake 收下信物")["status"], "committed")
                self.assertEqual(self.play_turn(c, "#look 看看")["status"], "committed")
                self.service.move_player(a.player_id, "zone-b")
                self.assertEqual((told(a), told(b)), (["潮時石的刻痕"], ["潮時石的刻痕"] if whose == "world" else []))
                self.stopper()

    def test_one_of_several_flags_opens_a_quest_and_a_name(self):
        """`requires_any_flags` (RFC-0009): the world's flag opens it for everybody, a player's own for them alone. The NPC card waits for
        nothing else, so their zone counts as one with somebody who waits: a title of another zone that names them is kept back with them."""
        pack = self.base / "pack"
        shutil.copytree(test_play.PACK, pack)
        some = 'requires_any_flags: ["zone-a/relic_found", "zone-a/keepsake_received"]'
        npcs = pack / "zones" / "zone-b" / "npcs"
        for zone, name, title, rule in (("zone-b", "any", "霧裡的鐘", f"{{{some}, trigger: 玩家在霧裡敲鐘}}"),
                                        ("zone-a", "named", "沈青的木筏", "{trigger: 玩家紮好木筏}")):
            (pack / "zones" / zone / "quests" / f"quest-{name}.md").write_text(
                                                     f'---\nquest_id: "q-{name}"\ntitle: "{title}"\ntype: "side_story"\nzone_id: "{zone}"\n'
                                                     f'flag_rules:\n  {name}_done: {rule}\n---\n\n# {title}\n', "utf-8")
        npcs.mkdir(exist_ok=True)
        text = (pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md").read_text("utf-8")
        (npcs / "npc-shen.md").write_text(f'# 沈青\n\n```yaml\nnpc_id: "npc-shen"\nname: "沈青"\nrole: "船工"\nis_ai_npc: true\nappears_when: {{{some}}}\n'
                                          'persona:\n  speech_style: "短"\n  knowledge_scope: {knows: ["木筏"], does_not_know: ["外海"]}\n'
                                          f'  daily_routine: {{morning: "紮木筏"}}\n```\n', "utf-8")
        plain = self.settings
        self.settings = lambda **play: replace(plain(**play), root=pack).check()
        for whose in ("world", "own"):
            with self.subTest(whose):
                shutil.rmtree(self.base / "data", True)
                self.start()
                self.model.scripts["#keepsake"] = (plan("收下信物", ["老船家"], ["keepsake_received"]),
                                                   scene("老船家把貝殼放進你手裡。", ["老船家"], [("老船家", "收好。")]))
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿", "zone-b")
                told = lambda who: set(who.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"]) & {"霧裡的鐘", "沈青的木筏"}     # noqa: E731
                self.assertEqual((told(a), told(b)), (set(), set()))
                self.assertEqual(self.play_turn(a, "#relic 翻找木箱" if whose == "world" else "#keepsake 收下信物")["status"], "committed")
                self.assertEqual(told(b), {"霧裡的鐘"} if whose == "world" else set())
                self.service.move_player(a.player_id, "zone-b"), self.service.move_player(b.player_id, "zone-a")
                self.assertEqual((told(a), told(b)), ({"霧裡的鐘"}, {"沈青的木筏"} if whose == "world" else set()))
                self.stopper()

    def test_what_a_flag_ended_is_on_no_card_and_no_list_of_whom_it_ended_for(self):
        """A quest and an NPC with `until_flags` (RFC-0005): each by the layer of the flag, whoever set it. An announcement
        of what the quest was still names it: that is what happened."""
        pack = self.base / "pack"
        shutil.copytree(test_play.PACK, pack)
        quest = pack / "zones" / "zone-b" / "quests" / "quest-fog.md"
        card = pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md"
        plain, text = self.settings, card.read_text("utf-8")
        self.settings = lambda **play: replace(plain(**play), root=pack).check()
        for whose, flag, bare, action in (("world", "zone-a/relic_found", "relic_found", "#relic 翻找木箱"),
                                          ("own", "zone-a/keepsake_received", "keepsake_received", "#keepsake 收下信物")):
            with self.subTest(whose):
                shutil.rmtree(self.base / "data", True)
                quest.write_text(f'---\nquest_id: "q-b-fog"\ntitle: "霧裡的鐘"\ntype: "side_story"\nzone_id: "zone-b"\n'
                                 f'until_flags: ["{flag}"]\nflag_rules:\n  fog_bell_rung:\n    scope: "world"\n'
                                 '    trigger: "玩家在霧裡敲鐘"\n---\n\n# 霧裡的鐘\n', "utf-8")
                card.write_text(text.replace("is_ai_npc: true\n", f'is_ai_npc: true\nappears_when:\n  until_flags: ["{bare}"]\n', 1), "utf-8")
                self.start()
                self.model.scripts["#keepsake"] = (plan("收下信物", ["老船家"], ["keepsake_received"]),
                                                   scene("老船家把貝殼放進你手裡。", ["老船家"], [("老船家", "收好。")]))
                self.model.scripts["#hello"] = (plan("說話", ["老船家"]), scene("老船家抬起頭。", ["老船家"], [("老船家", "潮水會記得。")]))
                a, b = self.player("1001", "阿石"), self.player("1002", "小滿")
                card_of = lambda who: who.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"]     # noqa: E731
                known = lambda who: [n["name"] for n in who.call("GET", "/play/v1/npcs")[3]["npcs"]]     # noqa: E731
                for who in (a, b):
                    self.assertEqual(self.play_turn(who, "#hello 打招呼")["status"], "committed")
                    self.assertEqual(known(who), ["老船家"])
                self.assertEqual(self.play_turn(a, action)["status"], "committed")
                self.assertEqual((known(a), known(b)), ([], [] if whose == "world" else ["老船家"]))
                self.assertIn("npc-harbor-keeper", self.service.world.players[a.player_id].met_npcs["zone-a"])
                self.service.move_player(a.player_id, "zone-b"), self.service.move_player(b.player_id, "zone-b")
                self.assertEqual(["霧裡的鐘" in card_of(who) for who in (a, b)], [False, whose == "own"])
                self.model.scripts["#fogbell"] = (plan("在霧裡敲鐘", [], ["fog_bell_rung"]), scene("霧裡的鐘低低地響了一聲。"))
                if whose == "own":                                       # b's goes on, and what comes of it is everybody's to read
                    self.assertEqual(self.play_turn(b, "#fogbell 敲鐘")["status"], "committed")
                    self.assertIn("霧裡的鐘", json.dumps(a.call("GET", "/play/v1/announcements")[3], ensure_ascii=False))
                else:                                                    # over for everybody: its flag cannot be set any more
                    self.assertEqual(self.play_turn(a, "#fogbell 敲鐘")["status"], "committed")
                    self.assertNotIn("fog_bell_rung", str(self.service.world.layer.world_flags))
                self.stopper()


# --------------------------------------------------------------------------- what an announcement gives away


class AnnouncedTitleTests(SecurityCase):
    """RFC-0004 §2.10: everybody reads the announcements and `/world`'s highlights, those who were never in the zone too. A
    quest's title that tells what comes later is not in them: they say that the zone changed."""

    TITLE, SAID, CHANGED = "潮時石的刻痕", "望潮集：「潮時石的刻痕」有了新的進展", "望潮集發生了變化"

    def setUp(self):
        super().setUp()
        self.pack = self.base / "pack"
        shutil.copytree(test_play.PACK, self.pack)
        self.quest = self.pack / "zones" / "zone-b" / "quests" / "quest-tide.md"
        self.plain = self.settings
        self.settings = lambda **play: replace(self.plain(**play), root=self.pack, accept_pack_change=True).check()
        self.model.scripts["#tidebell"] = (plan("敲響潮鐘", [], ["tide_bell_tolled"]), scene("潮鐘低低地響了一聲。"))

    def write(self, *edits, path=None):
        path = path or self.quest
        text = path.read_text("utf-8")
        for old, new in edits:
            self.assertIn(old, text)
            text = text.replace(old, new, 1)
        path.write_text(text, "utf-8")

    def tolled(self):
        """Somebody in zone-b tolls the world's bell; another, who never was there, reads."""
        self.start()
        there, other = self.player("1001", "阿石", "zone-b"), self.player("1002", "小滿")
        self.assertEqual(self.play_turn(there, "#tidebell 敲鐘")["status"], "committed")
        return other

    def read(self, client) -> list[str]:
        """The text of both, the same; what support is told of them too."""
        items = client.call("GET", "/play/v1/announcements")[3]["items"]
        texts = [i["text"] for i in items if i["kind"] == "world_event"]
        self.assertEqual([h["text"] for h in client.call("GET", "/play/v1/world")[3]["world"]["highlights"]], texts)
        context = self.service.support_context(client.player_id)
        self.assertEqual([i["text"] for i in context.announcements], [i["text"] for i in items])
        self.assertEqual([h["text"] for h in context.world["highlights"]], texts)
        return texts

    def test_a_quest_that_waits_for_nothing_is_named(self):
        self.assertEqual(self.read(self.tolled()), [self.SAID])

    def test_a_quest_that_waits_for_a_flag_is_not(self):
        """As the opening card judges it: a flag among its prerequisites, or one that each of its own flags needs. Whether
        it holds by now changes nothing: whoever reads may be new here."""
        needs = "    requires_flags: []\n    trigger: \"玩家在潮時石旁"
        original = self.quest.read_text("utf-8")
        for name, edits in (("prerequisite", [("prerequisites:\n", 'prerequisites:\n  - "zone-a/relic_found"\n')]),
                            ("each of its flags", [(needs, needs.replace("[]", '["zone-a/relic_found"]')),
                                                   ('    excludes_flags: ["zone-a/keepsake_received"]\n',
                                                    '    excludes_flags: ["zone-a/keepsake_received"]\n'
                                                    '    requires_flags: ["zone-a/relic_found"]\n')])):
            with self.subTest(name):
                shutil.rmtree(self.base / "data", True)
                self.quest.write_text(original, "utf-8")
                self.write(*edits)
                self.start()
                a, there, other = self.player("1001", "阿石"), self.player("1002", "小滿", "zone-b"), self.player("1003", "晨星")
                self.assertEqual(self.play_turn(a, "#relic 翻找木箱")["status"], "committed")
                self.assertEqual(self.play_turn(there, "#tidebell 敲鐘")["status"], "committed")
                self.assertEqual(self.read(other), ["石燈港：「燈塔下的銅盤」有了新的進展", self.CHANGED])
                self.assertNotIn(self.TITLE, json.dumps(other.call("GET", "/play/v1/announcements")[3], ensure_ascii=False))
                self.stopper()

    def test_a_title_that_holds_a_name_of_somebody_who_waits_for_a_flag_is_not(self):
        """An NPC of any zone, by id, name or alias, however it is written; one who waits for nothing gives nothing away."""
        card = self.pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md"
        quest, keeper = self.quest.read_text("utf-8"), card.read_text("utf-8")
        for title, waits, said in (("老船家的刻痕", True, None), ("船家與石", True, None), ("ＮＰＣ-Harbor-Keeper", True, None),
                                   ("老船家的刻痕", False, "望潮集：「老船家的刻痕」有了新的進展")):
            with self.subTest(title=title, waits=waits):
                shutil.rmtree(self.base / "data", True)
                self.quest.write_text(quest, "utf-8")
                card.write_text(keeper, "utf-8")
                self.write((f'title: "{self.TITLE}"', f'title: "{title}"'))
                if waits:
                    self.write(("is_ai_npc: true\n", 'is_ai_npc: true\nappears_when:\n  requires_flags: ["lantern_lit"]\n'), path=card)
                self.assertEqual(self.read(self.tolled()), [said or self.CHANGED])
                self.stopper()

    def named_after_the_keeper(self, *, waits_for: str | None):
        """The quest of zone-b holds the name of an NPC of zone-a, who waits for that flag of zone-a (None: for nothing)."""
        self.write((f'title: "{self.TITLE}"', 'title: "老船家的刻痕"'))
        if waits_for is not None:
            self.write(("is_ai_npc: true\n", f'is_ai_npc: true\nappears_when:\n  requires_flags: ["{waits_for}"]\n'),
                       path=self.pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md")

    def test_the_opening_card_of_somebody_new_and_an_announcement_judge_a_title_alike(self):
        """Whoever holds no flag is told by neither or by both (`Reader.quest`, the one judgement)."""
        card = self.pack / "zones" / "zone-a" / "npcs" / "npc-harbor-keeper.md"
        quest, keeper = self.quest.read_text("utf-8"), card.read_text("utf-8")
        for name, edit, told in (("as it is", lambda: None, True),
                                 ("it waits", lambda: self.write(("prerequisites:\n", 'prerequisites:\n  - "zone-a/relic_found"\n')), False),
                                 ("somebody hidden", lambda: self.named_after_the_keeper(waits_for="lantern_lit"), False),
                                 ("somebody who is there", lambda: self.named_after_the_keeper(waits_for=None), True)):
            with self.subTest(name):
                shutil.rmtree(self.base / "data", True)
                self.quest.write_text(quest, "utf-8")
                card.write_text(keeper, "utf-8")
                edit()
                other = self.tolled()
                title = "老船家的刻痕" if "somebody" in name else self.TITLE
                new = self.player("1003", "晨星", "zone-b").call("GET", "/play/v1/me")[3]["me"]["opening"]
                self.assertEqual([title in new["quests"], title in json.dumps(new, ensure_ascii=False), title in self.read(other)[0]], [told] * 3)
                self.stopper()

    def test_the_opening_card_tells_it_once_that_somebody_appears_to_the_player(self):
        """By the flags of the zone the NPC is of, wherever the player is now; an announcement never does: it is everybody's."""
        self.named_after_the_keeper(waits_for="lantern_lit")
        self.start()
        a, b = self.player("1001", "阿石"), self.player("1002", "小滿", "zone-b")
        self.assertEqual(self.play_turn(a, "#lit 點燈")["status"], "committed")
        self.service.move_player(a.player_id, "zone-b")
        told = lambda who: who.call("GET", "/play/v1/me")[3]["me"]["opening"]["quests"]     # noqa: E731
        self.assertEqual((told(a), told(b)), (["老船家的刻痕"], []))
        self.assertEqual(self.play_turn(a, "#tidebell 敲鐘")["status"], "committed")
        self.assertEqual(self.read(b), [self.CHANGED])

    def test_one_kept_from_before_is_read_the_same_way_and_stays_as_it_was_written(self):
        other = self.tolled()
        self.assertEqual(self.read(other), [self.SAID])
        notice = "維護通知：「潮時石的刻痕」有了新的進展"
        self.service.post_notice(notice)
        self.play_turn(self.player("1003", "晨星"), "#relic 翻找木箱")
        self.read(other)
        path = self.base / "data" / "play" / "announcements.json"
        self.stopper()
        kept = json.loads(path.read_text("utf-8"))
        kept["items"].insert(0, dict(kept["items"][0], id="a_0", n=1, text="望潮集：「以前的標題」的進展有了變化"))      # an older form
        path.write_text(json.dumps(kept, ensure_ascii=False), "utf-8")
        self.write(("prerequisites:\n", 'prerequisites:\n  - "zone-a/relic_found"\n'))
        self.start()
        self.assertEqual(self.read(other), [self.CHANGED, self.CHANGED, "石燈港：「燈塔下的銅盤」有了新的進展"])
        items = other.call("GET", "/play/v1/announcements")[3]["items"]
        self.assertEqual([i["text"] for i in items if i["kind"] == "notice"], [notice])
        self.assertEqual([i["text"] for i in json.loads(path.read_text("utf-8"))["items"]], [i["text"] for i in kept["items"]])


if __name__ == "__main__":
    unittest.main()
