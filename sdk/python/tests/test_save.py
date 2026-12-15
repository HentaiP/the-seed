#!/usr/bin/env python3
"""The save format v1 (world.json and its pack lock) and `seed play --save / --memory`, end to end against a local stub
chat endpoint (127.0.0.1 only).

    python sdk/python/tests/test_save.py
"""

from __future__ import annotations

import hashlib
import http.server
import json
import os
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed.fs import PackRoot, SaveRoot  # noqa: E402
from theseed.llm import FakeText  # noqa: E402
from theseed.pack import load_zone  # noqa: E402
from theseed.pack.loader import load_zone_at  # noqa: E402
from theseed.session import Session  # noqa: E402
from theseed.session.save import SAVE_SCHEMA, PackChanged, SaveError, SaveGame, lock_changes, pack_lock  # noqa: E402
from theseed.world import World  # noqa: E402

EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
SEED = "import sys; from theseed.cli import main; sys.exit(main(sys.argv[1:]))"
POSIX = os.name == "posix"


def plan(beat, on_stage, flags=()):
    return {"player_intent": beat, "beat": beat, "progress": "推進劇情", "on_stage": on_stage, "set_flags": list(flags)}


def scene(narration, present, lines=()):
    return {"narration": narration, "present": present, "dialogue": [{"speaker": w, "line": l} for w, l in lines],
            "choices": ["往前走", "回頭"]}


SCRIPT = [plan("點亮淺灘的燈籠", [], ["mw_shallows_relit"]), scene("燈籠一盞一盞亮起來。", []),
          plan("小芮撐船靠岸", ["小芮"]), scene("小芮撐著船靠岸。", ["小芮"], [("小芮", "燈是你點的？")]),
          plan("小芮指著下游", ["小芮"]), scene("小芮指著下游的燈桿。", ["小芮"], [("小芮", "第三根燈桿那裡。")])]


class TempPack(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-save-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.pack = self.base / "pack"
        shutil.copytree(EXAMPLE, self.pack, ignore=shutil.ignore_patterns("__pycache__"))
        self.zone_dir = self.pack / "zones" / "zone-001"

    def load(self):
        with PackRoot.open(self.pack) as root:
            root.record_reads()
            zone = load_zone_at(self.zone_dir, root)
            return zone, pack_lock(root.reads)


class PackLockTests(TempPack):
    def test_the_lock_is_every_file_the_zone_load_read(self):
        zone, lock = self.load()
        self.assertEqual(sorted(lock["files"]), ["world-pack.yaml", "zones/zone-001/README.md",
                                                 "zones/zone-001/environment.yaml",
                                                 "zones/zone-001/npcs/npc-ferry-girl.md",
                                                 "zones/zone-001/npcs/npc-lamp-warden.md",
                                                 "zones/zone-001/personas/npc-mw-ferry-girl.md",
                                                 "zones/zone-001/quests/quest-shallows-lanterns.md"])
        for path, digest in lock["files"].items():
            self.assertEqual(digest, "sha256:" + hashlib.sha256((self.pack / path).read_bytes()).hexdigest())
        self.assertEqual(list(lock["files"]), sorted(lock["files"]))
        with PackRoot.open(self.pack) as root:                       # a root that records nothing keeps nothing
            load_zone_at(self.zone_dir, root)
            self.assertIsNone(root.reads)

    def test_changes_are_listed_file_by_file(self):
        _, before = self.load()
        (self.zone_dir / "npcs" / "npc-lamp-warden.md").write_text(
            (self.zone_dir / "npcs" / "npc-lamp-warden.md").read_text(encoding="utf-8").replace("燈不能熄", "燈絕不能熄"),
            encoding="utf-8")
        (self.zone_dir / "README.md").unlink()
        _, after = self.load()
        self.assertEqual(lock_changes(before, after), ["changed: zones/zone-001/npcs/npc-lamp-warden.md",
                                                       "removed: zones/zone-001/README.md"])
        self.assertEqual(lock_changes(after, before), ["changed: zones/zone-001/npcs/npc-lamp-warden.md",
                                                       "added: zones/zone-001/README.md"])


class SaveGameTests(TempPack):
    def played(self) -> tuple[Session, dict]:
        zone, lock = self.load()
        session = Session(World(zone, seed=5, start_minute=25), FakeText([{"reply": r} for r in SCRIPT[:4]]),
                          minutes_per_turn=10)
        session.act("點燈。")
        session.act("小芮你好。")
        return session, lock

    def open_save(self) -> SaveRoot:
        root = SaveRoot.open(self.base / "save", create=True)
        self.addCleanup(root.close)
        return root

    def test_a_save_round_trips(self):
        session, lock = self.played()
        game = SaveGame(self.open_save())
        self.assertFalse(game.exists())
        game.write(session, lock)
        self.assertTrue(game.exists())
        data = json.loads((self.base / "save" / "world.json").read_text(encoding="utf-8"))
        self.assertEqual(list(data), ["schema", "pack", "world", "turn", "consolidated_day"])
        self.assertEqual((data["schema"], data["turn"], data["world"], data["consolidated_day"]),
                         (SAVE_SCHEMA, 2, session.world.snapshot(), 0))
        self.assertEqual(data["pack"], lock)
        if POSIX:
            self.assertEqual(stat.S_IMODE((self.base / "save" / "world.json").stat().st_mode), 0o600)
        zone, now = self.load()
        fresh = Session(World(zone), None)
        self.assertEqual(game.resume(fresh, now), [])
        self.assertEqual((fresh.world.snapshot(), fresh.turn), (session.world.snapshot(), 2))

    def test_a_save_that_could_not_be_read_back_is_never_written(self):
        """A save is at most MAX_SAVE_BYTES: one exactly that big is written and read back; one byte more is refused
        before anything is replaced, and the last save stays."""
        from unittest import mock
        from theseed.session import save as SAVE
        session, lock = self.played()
        game = SaveGame(self.open_save())
        game.write(session, lock)
        size = (self.base / "save" / "world.json").stat().st_size
        with mock.patch.object(SAVE, "MAX_SAVE_BYTES", size):
            game.write(session, lock)                                        # exactly at the limit: written
            self.assertEqual(game.read()["turn"], 2)                         # and read back
        before = (self.base / "save" / "world.json").read_bytes()
        session.turn = 1000                                                 # one byte longer ("1000" for "2": three)
        with mock.patch.object(SAVE, "MAX_SAVE_BYTES", size + 2):
            with self.assertRaises(SaveError) as caught:
                game.write(session, lock)
        self.assertIn(str(size + 3), str(caught.exception))
        self.assertEqual((self.base / "save" / "world.json").read_bytes(), before)   # the last save stays whole
        self.assertEqual([p.name for p in (self.base / "save").iterdir()], ["world.json"])   # no temporary left

    def test_text_that_is_not_valid_unicode_is_refused_when_restored_and_never_ends_a_save(self):
        """An escaped lone surrogate decodes from JSON without complaint: a save whose last reply holds one is refused
        when it is resumed (it would fail later, when written), and a world that holds one anyway is a SaveError when
        it is saved (the last save stays), which play reports and goes on from."""
        import contextlib
        import io
        from theseed.cli import runtime
        session, lock = self.played()
        game = SaveGame(self.open_save())
        game.write(session, lock)
        path = self.base / "save" / "world.json"
        data = json.loads(path.read_text(encoding="utf-8"))
        data["world"]["last_reply"] = "燈亮了" + chr(0xD800)
        path.write_text(json.dumps(data), encoding="utf-8")             # written as the escape \ud800
        zone, now = self.load()
        fresh = Session(World(zone), None)
        with self.assertRaises(SaveError) as caught:
            game.resume(fresh, now)
        self.assertIn("not valid Unicode", str(caught.exception))
        self.assertEqual(fresh.turn, 0)                                    # nothing was restored
        with self.assertRaises(ValueError):
            World(zone).restore(data["world"])
        before = path.read_bytes()
        session.world.last_reply = "燈亮了" + chr(0xDC00)                      # past every check: set by hand
        with self.assertRaises(SaveError):
            game.write(session, lock)
        self.assertEqual(path.read_bytes(), before)                       # the last save stays whole
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            runtime.save_now(game, session, lock)                          # play says so and goes on
        self.assertIn("（存檔失敗：", err.getvalue())

    def test_play_says_a_save_that_cannot_be_written_and_goes_on(self):
        import contextlib
        import io
        from theseed.cli import runtime

        class Refusing:
            def write(self, session, lock):
                raise SaveError("the save would be 1048577 bytes")
        err = io.StringIO()
        with contextlib.redirect_stderr(err):
            runtime.save_now(Refusing(), None, None)
        self.assertIn("（存檔失敗：the save would be 1048577 bytes）", err.getvalue())

    def test_a_changed_pack_is_refused_unless_the_change_is_accepted(self):
        session, lock = self.played()
        game = SaveGame(self.open_save())
        game.write(session, lock)
        quest = self.zone_dir / "quests" / "quest-shallows-lanterns.md"
        text = quest.read_text(encoding="utf-8")
        quest.write_text(text.replace("mw_shallows_relit", "mw_shallows_lit"), encoding="utf-8")
        (self.zone_dir / "npcs" / "npc-ferry-girl.md").write_text(
            (self.zone_dir / "npcs" / "npc-ferry-girl.md").read_text(encoding="utf-8").replace("mw_shallows_relit",
                                                                                               "mw_shallows_lit"),
            encoding="utf-8")
        zone, now = self.load()
        fresh = Session(World(zone), None)
        with self.assertRaises(PackChanged) as caught:
            game.resume(fresh, now)
        self.assertEqual(caught.exception.changes, ["changed: zones/zone-001/npcs/npc-ferry-girl.md",
                                                    "changed: zones/zone-001/quests/quest-shallows-lanterns.md"])
        self.assertEqual(fresh.turn, 0)                                  # nothing was restored
        warnings = game.resume(fresh, now, accept_pack_change=True)
        self.assertIn("flag mw_shallows_relit is no longer declared: it is dropped", warnings)
        self.assertEqual((fresh.turn, fresh.world.flags, fresh.world.minute), (2, set(), session.world.minute))

    def test_a_save_that_is_not_one_is_refused(self):
        session, lock = self.played()
        root = self.open_save()
        game = SaveGame(root)
        game.write(session, lock)
        good = json.loads((self.base / "save" / "world.json").read_text(encoding="utf-8"))
        zone, now = self.load()
        bad = ['{"schema": 1, "schema": 2}', '{"turn": NaN}', "[]", "not json", json.dumps({**good, "schema": "v0"}),
               json.dumps({**good, "turn": -1}), json.dumps({**good, "turn": True}), json.dumps({**good, "extra": 1}),
               json.dumps({**good, "pack": {"files": {"world-pack.yaml": "md5:x"}}}),
               json.dumps({**good, "pack": {"files": {"../x": "sha256:" + "0" * 64}}}),
               json.dumps({**good, "world": {**good["world"], "zone_id": "zone-999"}}),
               json.dumps({**good, "world": []}),
               *(json.dumps({**good, "consolidated_day": day}) for day in (-1, True, 1.0, "0", None, [0]))]
        for text in bad:
            with self.subTest(text[:40]):
                root.write_atomic("world.json", text.encode())
                with self.assertRaises(SaveError):
                    game.resume(Session(World(zone), None), now)

    @unittest.skipUnless(hasattr(os, "symlink"), "needs symbolic links")
    def test_world_json_is_never_written_through_a_link(self):
        session, lock = self.played()
        outside = self.base / "outside.json"
        outside.write_text("untouched", encoding="utf-8")
        root = self.open_save()
        try:
            os.symlink(outside, self.base / "save" / "world.json")
        except OSError:
            self.skipTest("this process may not make symbolic links (Windows: Developer Mode or an elevated session)")
        with self.assertRaises(OSError):
            SaveGame(root).write(session, lock)
        self.assertEqual(outside.read_text(encoding="utf-8"), "untouched")


class StubChat:
    """A local chat-completions endpoint answering from a script, in order."""

    def __init__(self, case: unittest.TestCase, replies: list):
        self.replies, self.requests = [json.dumps(r, ensure_ascii=False) for r in replies], []
        stub = self

        class Handler(http.server.BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def do_POST(self):
                body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
                request = json.loads(body)
                stub.requests.append(request)
                schema = request.get("response_format", {}).get("json_schema", {})
                if schema.get("name") == "decision":             # every memory is relevant
                    content = json.dumps({name: {"yes": True} for name in schema["schema"]["properties"]})
                else:
                    content = stub.replies.pop(0) if stub.replies else "{}"
                data = json.dumps({"choices": [{"message": {"content": content}}]}).encode()
                self.send_response(200)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

        self.server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.server.daemon_threads = True
        threading.Thread(target=self.server.serve_forever, daemon=True).start()
        case.addCleanup(self.close)

    @property
    def url(self) -> str:
        return f"http://127.0.0.1:{self.server.server_address[1]}/v1"

    def close(self):
        self.server.shutdown()
        self.server.server_close()


class CommandHarness(TempPack):
    """Runs `seed` from the checkout's sources in a child process."""

    def seed(self, *args: str) -> tuple[int, str, str]:
        env = {k: v for k, v in os.environ.items() if not k.startswith("SEED_LLM_")}
        env.update({"PYTHONPATH": os.pathsep.join(SOURCES), "PYTHONDONTWRITEBYTECODE": "1"})
        done = subprocess.run([sys.executable, "-B", "-c", SEED, *args], capture_output=True, encoding="utf-8",
                              timeout=120, cwd=str(self.base), env=env)
        return done.returncode, done.stdout, done.stderr

    def play(self, stub, script_lines, *extra):
        script = self.base / "actions.txt"
        script.write_text("\n".join(script_lines) + "\n", encoding="utf-8")
        return self.seed("play", str(self.zone_dir), "--pack-root", str(self.pack), "--base-url", stub.url, "--model", "m",
                         "--script", str(script), "--start-minute", "25", "--minutes-per-turn", "10", *extra)


class PlayCommandTests(CommandHarness):
    def test_play_saves_remembers_and_resumes(self):
        stub = StubChat(self, SCRIPT[:4])
        save = self.base / "save"
        code, out, err = self.play(stub, ["小芮你好。"], "--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        world = json.loads((save / "world.json").read_text(encoding="utf-8"))
        self.assertEqual((world["turn"], world["world"]["flags"]), (2, ["mw_shallows_relit"]))
        vendor = save / "memory" / "zones" / "zone-001" / "npc-mw-ferry-girl"     # a VENDOR: under her zone
        ledger = (vendor / "events.jsonl").read_text(encoding="utf-8").splitlines()
        self.assertEqual([(json.loads(l)["origin"], json.loads(l)["kind"]) for l in ledger],
                         [("witnessed", "scene"), ("narrated", "scene"), ("narrated", "said"), ("told", "utterance")])
        self.assertFalse((save / "memory" / "npc-mw-lamp-warden").exists())
        self.assertFalse((save / "memory" / "npc-mw-ferry-girl").exists())
        stub2 = StubChat(self, SCRIPT[4:])
        code, out, err = self.play(stub2, ["燈桿在哪？"], "--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("（讀取存檔：已進行 2 回合", out)
        self.assertEqual(len(stub2.requests), 2)                         # no opening turn on a resumed save
        writer = stub2.requests[1]["messages"][-1]["content"]
        self.assertIn("===== memory: npc-mw-ferry-girl =====", writer)
        self.assertIn('{"來源": "敘事", "時間": "第 1 輪・白晝", "內容": "小芮撐船靠岸"}', writer)
        self.assertIn('{"來源": "親眼所見", "時間": "第 1 輪・白晝", "內容": "第 1 輪・白晝，霧堰村與燈守塔：在場的有玩家、小芮。"}',
                      writer)
        self.assertIn('{"來源": "有人說過", "時間": "第 1 輪・白晝", "內容": "玩家說：「小芮你好。」"}', writer)
        self.assertEqual(json.loads((save / "world.json").read_text(encoding="utf-8"))["turn"], 3)

    def test_a_changed_pack_stops_the_resume_until_it_is_accepted(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:2]), [], "--save", str(save))[0], 0)
        self.assertFalse((save / "memory").exists())                      # --save alone keeps no memory
        readme = self.zone_dir / "README.md"
        readme.write_text(readme.read_text(encoding="utf-8") + "\n", encoding="utf-8")
        code, out, err = self.play(StubChat(self, []), [], "--save", str(save))
        self.assertEqual(code, 2)
        self.assertIn("changed: zones/zone-001/README.md", err)
        self.assertIn("--accept-pack-change", err)
        code, out, err = self.play(StubChat(self, []), [], "--save", str(save), "--accept-pack-change")
        self.assertEqual(code, 0)
        self.assertIn("warning: the world pack changed since this save: changed: zones/zone-001/README.md", err)

    def test_the_capability_options_reach_the_engine(self):
        models = self.base / "models.json"
        models.write_text(json.dumps({"decision": {"via": "text"}}), encoding="utf-8")
        stub = StubChat(self, SCRIPT)
        named = ("--api-key-env", "SEED_LLM_API_KEY")     # the file gives no host: the one --base-url gives needs it
        code, out, err = self.play(stub, ["小芮你好。", "燈桿在哪？小芮。"], "--memory", str(self.base / "save"),
                                   "--models", str(models), *named)
        self.assertEqual((code, err), (0, ""))
        names = [r["response_format"]["json_schema"]["name"] for r in stub.requests]
        self.assertEqual(names, ["turn_plan", "turn", "turn_plan", "turn", "turn_plan", "decision", "turn"])
        decision = stub.requests[5]
        questions = json.loads(decision["messages"][1]["content"])["questions"]
        self.assertTrue(questions and all(q["type"] == "yes_no" for q in questions.values()))
        self.assertNotIn("（記憶：", out)
        for bad, why in (('{"decision": {"via": "telepathy"}}', "via is text or http"), ("[1]", "one JSON object"),
                         ('{"text": {"model": "m", "api_key": "x"}}', "never written")):
            models.write_text(bad, encoding="utf-8")
            code, out, err = self.play(StubChat(self, []), [], "--models", str(models), *named)
            self.assertEqual(code, 2)
            self.assertIn(why, err)

    def test_memory_and_save_name_one_directory(self):
        code, out, err = self.play(StubChat(self, []), [], "--memory", str(self.base / "a"), "--save", str(self.base / "b"))
        self.assertEqual(code, 2)
        self.assertIn("--memory", err)


class RefusedPlayTests(CommandHarness):
    """`seed play` checks its text model and reads --script before it opens a save for writing: a command it refuses (no
    text model, a --script that cannot be read) makes no save directory, writes nothing into one and never brings a
    save's memory back to its world save, with --memory or --save alike."""

    def test_a_refused_play_makes_writes_and_rewinds_nothing(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:4]), ["\u5c0f\u82ae\u4f60\u597d\u3002"], "--memory", str(save))[0], 0)
        older = (save / "world.json").read_bytes()
        self.assertEqual(self.play(StubChat(self, SCRIPT[4:]), ["\u71c8\u687f\u5728\u54ea\uff1f"], "--memory", str(save))[0], 0)
        (save / "world.json").write_bytes(older)              # its memory now holds a turn the save does not
        before = PreviewCommandTests.snapshot(save)
        actions = self.base / "actions.txt"
        actions.write_text("\u5c0f\u82ae\u4f60\u597d\u3002\n", encoding="utf-8")
        binary = self.base / "binary.txt"
        binary.write_bytes(b"\xff\xfe\x00 not text")
        large = self.base / "large.txt"
        large.write_bytes(b"a\n" * (1 << 20))
        stub = StubChat(self, [])
        model = ("--base-url", stub.url, "--model", "m")
        cases = {"no text model": ((), actions, "--base-url and --model are required to play"),
                 "a script that is not there": (model, self.base / "missing.txt", "--script cannot be read"),
                 "a script that is not UTF-8": (model, binary, "--script cannot be read (it is not UTF-8 text)"),
                 "a script larger than it is read with": (model, large, "--script cannot be read (it is larger than")}
        for option in ("--memory", "--save"):
            for label, (given, script, said) in cases.items():
                for target in (save, self.base / f"new{option}"):
                    with self.subTest(label, option=option, target=target.name):
                        code, out, err = self.seed("play", str(self.zone_dir), "--pack-root", str(self.pack), *given,
                                                   "--script", str(script), "--start-minute", "25",
                                                   "--minutes-per-turn", "10", option, str(target))
                        self.assertEqual(code, 2, err)
                        self.assertIn(said, err)
                        self.assertFalse((self.base / f"new{option}").exists())
                        self.assertEqual(PreviewCommandTests.snapshot(save), before)
        self.assertEqual(stub.requests, [])

class CommitPointCommandTests(CommandHarness):
    """`seed play --memory` and `seed preview --memory` with the world save as the commit point of memory: a save
    resumed from an older world.json (a crash after the memory was written, a copy put back), one without world.json,
    and a world save that fails during play: no NPC remembers a turn the save does not hold, `seed preview` shows the
    memory as the resumed play holds it and writes nothing, and no event id is given twice."""

    def ledger(self, save: Path) -> list[dict]:
        path = save / "memory" / "zones" / "zone-001" / "npc-mw-ferry-girl" / "events.jsonl"
        return [json.loads(line) for line in path.read_text(encoding="utf-8").splitlines() if line.strip()]

    def test_an_older_save_resumed_remembers_nothing_after_it(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:4]), ["小芮你好。"], "--memory", str(save))[0], 0)
        older = (save / "world.json").read_bytes()                              # the save of turn 2
        self.assertEqual(self.play(StubChat(self, SCRIPT[4:]), ["燈桿在哪？"], "--memory", str(save))[0], 0)
        given = [e["id"] for e in self.ledger(save)]
        self.assertEqual(sorted({e["turn"] for e in self.ledger(save)}), [2, 3])
        (save / "world.json").write_bytes(older)                               # turn 3's world save never came
        before = PreviewCommandTests.snapshot(save)
        code, shown, err = self.seed("preview", str(self.zone_dir), "--pack-root", str(self.pack), "--start-minute", "25",
                                     "--minutes-per-turn", "10", "--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(PreviewCommandTests.snapshot(save), before)            # read only
        self.assertIn("玩家說：「小芮你好。」", shown)                              # turn 2 is remembered
        for later in ("燈桿在哪", "第三根燈桿那裡", "小芮指著下游"):
            self.assertNotIn(later, shown)                                       # turn 3 is not
        code, out, err = self.play(StubChat(self, []), [], "--memory", str(save))     # resumed, nothing played
        self.assertEqual(code, 0)
        self.assertIn("warning: （記憶：比存檔新的 ", err)                       # and said so
        self.assertEqual(sorted({e["turn"] for e in self.ledger(save)}), [2])
        log = (save / "memory" / "zones" / "zone-001" / "npc-mw-ferry-girl" / "consolidation.md").read_text(
            encoding="utf-8")
        self.assertIn("## 回到存檔：第 2 回合", log)
        self.assertIn("燈桿在哪", log)                                           # backed up first
        code, again, err = self.seed("preview", str(self.zone_dir), "--pack-root", str(self.pack), "--start-minute",
                                     "25", "--minutes-per-turn", "10", "--memory", str(save))
        self.assertEqual(again, shown)                                         # recalled as the resumed play holds it
        stub = StubChat(self, SCRIPT[4:])
        self.assertEqual(self.play(stub, ["燈桿在哪？"], "--memory", str(save))[0], 0)
        writer = stub.requests[1]["messages"][-1]["content"]
        self.assertIn("玩家說：「小芮你好。」", writer)
        self.assertNotIn("第三根燈桿那裡", writer)
        new = [e["id"] for e in self.ledger(save) if e["turn"] == 3]
        self.assertTrue(new and not set(new) & set(given))                      # no id given twice

    def test_a_save_without_world_json_remembers_nothing_of_its_turns(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:4]), ["小芮你好。"], "--memory", str(save))[0], 0)
        given = [e["id"] for e in self.ledger(save)]
        (save / "world.json").unlink()                                          # its world was never saved
        before = PreviewCommandTests.snapshot(save)
        code, shown, err = self.seed("preview", str(self.zone_dir), "--pack-root", str(self.pack), "--start-minute", "25",
                                     "--minutes-per-turn", "10", "--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(PreviewCommandTests.snapshot(save), before)
        self.assertNotIn("===== memory: npc-mw-ferry-girl =====", shown)
        stub = StubChat(self, SCRIPT[:4])
        self.assertEqual(self.play(stub, ["小芮你好。"], "--memory", str(save))[0], 0)    # a new game on it
        self.assertNotIn("===== memory: npc-mw-ferry-girl =====", stub.requests[3]["messages"][-1]["content"])
        self.assertEqual(sorted({e["turn"] for e in self.ledger(save)}), [2])
        self.assertFalse(set(given) & {e["id"] for e in self.ledger(save)})

    @unittest.skipUnless(POSIX and hasattr(os, "geteuid") and os.geteuid() != 0,
                         "needs a save directory its owner cannot write to (POSIX, not root)")
    def test_a_world_save_that_fails_during_play_drops_the_memory_of_its_turn(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:4]), ["小芮你好。"], "--memory", str(save))[0], 0)
        given = [e["id"] for e in self.ledger(save)]
        os.chmod(save, 0o500)                                                   # world.json cannot be replaced now
        try:
            code, out, err = self.play(StubChat(self, SCRIPT[4:]), ["燈桿在哪？"], "--memory", str(save))
        finally:
            os.chmod(save, 0o700)
        self.assertEqual(code, 0)
        self.assertIn("（存檔失敗：PermissionError）", err)
        self.assertIn("（記憶：比存檔新的", err)                                      # said, and dropped
        self.assertEqual(sorted({e["turn"] for e in self.ledger(save)}), [2])
        counter = save / "memory" / "zones" / "zone-001" / "npc-mw-ferry-girl" / "next_id"
        past = int(counter.read_text(encoding="utf-8"))                       # past every id the failed turn got
        self.assertGreater(past, max(int(i[2:]) for i in given) + 1)
        stub = StubChat(self, SCRIPT[4:])
        self.assertEqual(self.play(stub, ["燈桿在哪？"], "--memory", str(save))[0], 0)
        new = [int(e["id"][2:]) for e in self.ledger(save) if e["turn"] == 3]
        self.assertTrue(new and min(new) >= past)


class OwedDayCommandTests(CommandHarness):
    """`seed play --memory` stopped right after the line that ended a day (a turn, or a /wait) and run again on the same
    save: the day is consolidated at the start of the next line, and the save ends up byte for byte as one `seed play`
    that played every line without stopping leaves it."""

    NEXT = [plan("小芮帶玩家去看撞痕", ["小芮"]),
            scene("小芮撐船帶玩家到第三根燈桿下。", ["小芮"], [("小芮", "就是這裡，蘆葦還倒著。")])]
    #: how a day ends: (--start-minute, the lines after the opening turn); the main cycle is 90 minutes and a turn 10
    ENDINGS = {"a turn": ("65", ["小芮你好。", "燈桿在哪？"]),        # 65, 75, 85: the third turn ends day 0
               "a wait": ("25", ["小芮你好。", "/wait 60"])}         # 25, 35, then 45 + 60

    def setUp(self):
        super().setUp()
        persona = self.zone_dir / "personas" / "npc-mw-ferry-girl.md"        # a companion: her core is rebuilt
        text = persona.read_bytes()
        self.assertIn(b'tier: "VENDOR"', text)
        persona.write_bytes(text.replace(b'tier: "VENDOR"', b'tier: "COMPANION"', 1))

    def run_lines(self, save: Path, start: str, lines: list[str], replies: list):
        script = self.base / "lines.txt"
        script.write_text("\n".join(lines) + "\n", encoding="utf-8")
        code, out, err = self.seed("play", str(self.zone_dir), "--pack-root", str(self.pack), "--base-url",
                                   StubChat(self, replies).url, "--model", "m", "--script", str(script),
                                   "--start-minute", start, "--minutes-per-turn", "10", "--memory", str(save))
        self.assertEqual((code, err), (0, ""), out)

    @staticmethod
    def files(save: Path) -> dict:
        return {p.relative_to(save).as_posix(): p.read_bytes() for p in sorted(save.rglob("*")) if p.is_file()}

    def test_a_day_ended_by_the_last_line_before_a_stop_is_consolidated_when_play_goes_on(self):
        for ending, (start, lines) in self.ENDINGS.items():
            with self.subTest(ending):
                replies = SCRIPT[:2 + 2 * sum(not line.startswith("/") for line in lines)]   # the opening, then each turn
                went_on, stopped = self.base / f"on-{start}", self.base / f"stopped-{start}"
                self.run_lines(went_on, start, lines + ["帶我去看。"], replies + self.NEXT)
                core = went_on / "memory" / "npc-mw-ferry-girl" / "core.md"
                self.assertIn("對人物的印象", core.read_text(encoding="utf-8"))       # the day was consolidated
                self.run_lines(stopped, start, lines, replies)                     # stopped right after the day ended
                saved = json.loads((stopped / "world.json").read_text(encoding="utf-8"))
                self.run_lines(stopped, start, ["帶我去看。"], self.NEXT)          # and run again
                self.assertEqual(self.files(stopped), self.files(went_on))
                self.assertEqual(saved.get("consolidated_day"), 0)                 # the end of day 0 was owed


class FailedDayEndSaveCommandTests(CommandHarness):
    """A world save that fails after the clock has ended a day leaves the memory as the save left it: the day is
    consolidated only once the world save that succeeded covers its end, so the save resumed after the failure holds
    the ledger, core.md and consolidation.md it held at the minute it was written."""

    #: a second turn with 小芮 ending on the same told line, so the day's consolidation merges two events
    AGAIN = [plan("小芮把篙橫在膝上", ["小芮"]),
             scene("霧從水面漫上來，小芮把篙橫在膝上。", ["小芮"], [("小芮", "又是你。")])]
    FIRST = ["小芮你好。", "小芮你好。", "/wait 30"]        # 25 → 85: the save before the day ends at 90

    def setUp(self):
        super().setUp()
        persona = self.zone_dir / "personas" / "npc-mw-ferry-girl.md"        # a companion: her core is rebuilt
        text = persona.read_bytes()
        self.assertIn(b'tier: "VENDOR"', text)
        persona.write_bytes(text.replace(b'tier: "VENDOR"', b'tier: "COMPANION"', 1))

    @staticmethod
    def memory(save: Path) -> dict[str, bytes]:
        npc = save / "memory" / "npc-mw-ferry-girl"
        return {name: (npc / name).read_bytes() for name in ("events.jsonl", "core.md", "consolidation.md")}

    @staticmethod
    def files(save: Path) -> dict[str, bytes]:
        return {p.relative_to(save).as_posix(): p.read_bytes() for p in sorted(save.rglob("*")) if p.is_file()}

    @unittest.skipUnless(POSIX and hasattr(os, "geteuid") and os.geteuid() != 0,
                         "needs a save directory its owner cannot write to (POSIX, not root)")
    def test_a_failed_day_ending_save_leaves_the_memory_as_the_save_left_it(self):
        save = self.base / "save"
        code, out, err = self.play(StubChat(self, SCRIPT[:4] + self.AGAIN), self.FIRST, "--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        world = json.loads((save / "world.json").read_text(encoding="utf-8"))
        self.assertEqual((world["turn"], world["world"]["minute"]), (3, 85))
        before = self.memory(save)
        os.chmod(save, 0o500)                                                   # world.json cannot be replaced now
        try:
            code, out, err = self.play(StubChat(self, []), ["/wait 10", "/wait 1"], "--memory", str(save))
        finally:
            os.chmod(save, 0o700)
        self.assertEqual(code, 0)
        self.assertIn("（存檔失敗：PermissionError）", err)
        code, out, err = self.play(StubChat(self, []), [], "--memory", str(save))   # resume the save of minute 85
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(json.loads((save / "world.json").read_text(encoding="utf-8"))["world"]["minute"], 85)
        self.assertEqual(self.memory(save), before)

    def test_with_successful_saves_the_day_is_still_consolidated_as_one_play(self):
        on, stopped = self.base / "on", self.base / "stopped"
        code, out, err = self.play(StubChat(self, SCRIPT[:4] + self.AGAIN), self.FIRST + ["/wait 10", "/wait 1"],
                                   "--memory", str(on))
        self.assertEqual((code, err), (0, ""))
        code, out, err = self.play(StubChat(self, SCRIPT[:4] + self.AGAIN), self.FIRST, "--memory", str(stopped))
        self.assertEqual((code, err), (0, ""))
        code, out, err = self.play(StubChat(self, []), ["/wait 10", "/wait 1"], "--memory", str(stopped))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(self.files(stopped), self.files(on))                  # byte for byte as one play leaves it
        self.assertIn("世界時間第 95 分", (stopped / "memory" / "npc-mw-ferry-girl" / "consolidation.md")
                      .read_text(encoding="utf-8"))
        self.assertEqual(json.loads((stopped / "world.json").read_text(encoding="utf-8"))["world"]["minute"], 96)


class PreviewCommandTests(CommandHarness):
    """`seed preview --save DIR | --memory DIR`: the next turn of a save as it would be sent, and the save only read."""

    def preview(self, *extra):
        return self.seed("preview", str(self.zone_dir), "--pack-root", str(self.pack), "--start-minute", "25",
                         "--minutes-per-turn", "10", *extra)

    @staticmethod
    def snapshot(directory: Path) -> dict:
        """Every entry below `directory`: its bytes and modification time for a file, None for a directory."""
        return {p.relative_to(directory).as_posix(): (p.read_bytes(), p.stat().st_mtime_ns) if p.is_file() else None
                for p in sorted(directory.rglob("*"))}

    @staticmethod
    def printed(role: str, messages: list[dict]) -> str:
        """The messages of one request as the preview prints them."""
        from theseed.core.text import display_text
        return "".join(f"===== {role}/{m['role']} =====\n{display_text(m['content'])}\n\n" for m in messages)

    def test_the_memory_blocks_are_shown_and_nothing_is_written(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:4]), ["小芮你好。"], "--memory", str(save))[0], 0)
        before = self.snapshot(save)
        code, out, err = self.preview("--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        self.assertIn("===== memory: npc-mw-ferry-girl =====", out)
        self.assertIn('{"來源": "敘事", "時間": "第 1 輪・白晝", "內容": "小芮撐船靠岸"}', out)
        self.assertIn('{"來源": "有人說過", "時間": "第 1 輪・白晝", "內容": "玩家說：「小芮你好。」"}', out)
        self.assertNotIn("===== memory: npc-mw-lamp-warden =====", out)       # it keeps no memory
        self.assertEqual(self.snapshot(save), before)                          # not one byte, not one new file

    def test_a_saved_turn_is_previewed_as_play_would_send_it(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:4]), ["小芮你好。"], "--save", str(save))[0], 0)
        code, out, err = self.preview("--save", str(save))
        self.assertEqual((code, err), (0, ""))
        self.assertNotIn("===== memory: ", out)                                # --save alone keeps no memory
        stub = StubChat(self, SCRIPT[4:])
        self.assertEqual(self.play(stub, ["我剛抵達這裡，先看看四周。"], "--save", str(save))[0], 0)
        self.assertIn(self.printed("planner", stub.requests[0]["messages"]), out)   # the resumed turn, byte for byte
        writer = stub.requests[1]["messages"]
        self.assertIn(self.printed("writer", writer[:-1]), out)               # all but the line that ends in the plan

    def test_a_changed_pack_stops_the_preview_as_it_stops_play(self):
        save = self.base / "save"
        self.assertEqual(self.play(StubChat(self, SCRIPT[:2]), [], "--save", str(save))[0], 0)
        readme = self.zone_dir / "README.md"
        readme.write_bytes(readme.read_bytes() + b"\n")
        before = self.snapshot(save)
        code, out, err = self.preview("--save", str(save))
        self.assertEqual((code, out), (2, ""))
        self.assertIn("changed: zones/zone-001/README.md", err)
        code, out, err = self.preview("--save", str(save), "--accept-pack-change")
        self.assertEqual(code, 0)
        self.assertIn("warning: the world pack changed since this save: changed: zones/zone-001/README.md", err)
        self.assertEqual(self.snapshot(save), before)

    def test_a_save_that_is_not_there_is_previewed_as_a_new_one_and_not_made(self):
        save = self.base / "nowhere"
        code, out, err = self.preview("--memory", str(save))
        self.assertEqual((code, err), (0, ""))
        self.assertFalse(os.path.lexists(save))
        self.assertNotIn("===== memory: npc-", out)                            # nothing remembered yet
        self.assertIn("===== memory: <npc_id> =====", out)                    # but the rule a remembering writer gets
        self.assertEqual(self.preview("--memory", str(save), "--save", str(self.base / "other"))[0], 2)


if __name__ == "__main__":
    unittest.main()
