#!/usr/bin/env python3
"""The `seed` and `seed-mcp` commands print what the entry points they replace print (offline, in subprocesses).

    python sdk/python/tests/test_cli.py
"""

from __future__ import annotations

import io
import json
import os
import shutil
import selectors
import signal
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
REPO = HERE.parents[2]
SOURCES = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
EXAMPLE = REPO / "kernel" / "runtime" / "examples" / "mistweir"
ZONE = EXAMPLE / "zones" / "zone-001"
OLD_RUNTIME = REPO / "kernel" / "runtime" / "seed_runtime.py"
OLD_PROBE = REPO / "kernel" / "runtime" / "boundary_probe.py"
OLD_NEXUS = REPO / "scripts" / "nexus_convert.py"
OLD_MCP = REPO / "scripts" / "seed_mcp.py"
SEED = "import sys; from theseed.cli import main; sys.exit(main(sys.argv[1:]))"
SEED_MCP = "import sys; from theseed.cli import mcp_main; sys.exit(mcp_main(sys.argv[1:]))"


def environment() -> dict:
    env = {k: v for k, v in os.environ.items() if not k.startswith("SEED_LLM_")}
    env["PYTHONPATH"] = os.pathsep.join(SOURCES)
    env["PYTHONDONTWRITEBYTECODE"] = "1"
    return env


def run(command: list[str], stdin: str | None = None) -> tuple[int, str, str]:
    done = subprocess.run(command, input=stdin, capture_output=True, encoding="utf-8", errors="replace", timeout=120,
                          cwd=str(REPO), env=environment())
    return done.returncode, done.stdout, done.stderr


def old(script: Path, *args: str, stdin: str | None = None):
    return run([sys.executable, "-B", str(script), *args], stdin)


def seed(*args: str, stdin: str | None = None):
    return run([sys.executable, "-B", "-c", SEED, *args], stdin)


def seed_module(*args: str, stdin: str | None = None):
    return run([sys.executable, "-B", "-m", "theseed.cli", *args], stdin)


class NamedFileTests(unittest.TestCase):
    """A file named on the command line (`--script`, `--models`, `seed nexus --convert`) is read whole and bounded before
    anything starts, only when it is a regular file, and never by waiting on a FIFO."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="seed-named-")
        self.addCleanup(tmp.cleanup)
        self.base = Path(tmp.name)

    def unusable(self) -> list[Path]:
        """A directory, and on POSIX a FIFO nobody writes to."""
        found = [self.base]
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.base / "fifo")
            found.append(self.base / "fifo")
        return found

    def play(self, script: Path):
        return seed("play", str(ZONE), "--pack-root", str(EXAMPLE), "--script", str(script), "--base-url",
                    "http://127.0.0.1:9/v1", "--model", "m")

    def test_a_save_without_a_zone_says_how_to_give_one(self):
        code, _, err = seed("play", "--save", str(self.base / "new"))
        self.assertEqual(code, 2)
        self.assertIn("seed play ZONE", err)

    def test_a_utf8_signature_is_not_part_of_the_first_script_command(self):
        sys.path[:0] = [p for p in SOURCES if p not in sys.path]
        from theseed.cli.commands import build_parser
        from theseed.cli.runtime import ready_to_play
        from theseed.llm import FakeText

        script = self.base / "actions.txt"
        script.write_text("/quit\n", encoding="utf-8-sig")
        args = build_parser().parse_args(["play", str(ZONE), "--script", str(script)])
        self.assertEqual(ready_to_play(args, FakeText([])), (None, ["/quit"]))

    def test_a_script_too_large_not_utf8_or_not_a_file_stops_play_before_it_starts(self):
        big = self.base / "actions.txt"
        big.write_bytes(b"/look\n" * ((1 << 20) // 6 + 1))
        bad = self.base / "latin1.txt"
        bad.write_bytes(b"\xff/look\n")
        cases = [(big, "seed play: --script cannot be read (it is larger than 1024 KiB)"),
                 (bad, "seed play: --script cannot be read (it is not UTF-8 text)")]
        cases += [(path, "seed play: --script cannot be read (") for path in self.unusable()]
        for script, said in cases:
            with self.subTest(script=script.name):
                code, out, err = self.play(script)
                self.assertEqual(code, 2, out + err)
                self.assertIn(said, err)
                self.assertNotIn("⚡", out)                     # nothing was played: the banner never came

    def test_a_models_file_too_large_or_not_a_file_is_a_usage_error(self):
        big = self.base / "models.json"
        big.write_bytes(b" " * 65_537)
        cases = [(big, "--models: the models file is larger than 64 KiB")]
        cases += [(path, "--models: cannot be read (") for path in self.unusable()]
        for models, said in cases:
            with self.subTest(models=models.name):
                code, _, err = seed("play", str(ZONE), "--pack-root", str(EXAMPLE), "--models", str(models))
                self.assertEqual(code, 2)
                self.assertIn(said, err)

    def test_an_avatar_too_large_or_not_a_file_is_refused(self):
        big = self.base / "avatar.json"
        big.write_bytes(b" " * (1_048_576 + 1))
        cases = [(big, "seed nexus: the avatar file is larger than 1024 KiB")]
        cases += [(path, "cannot be read (") for path in self.unusable()]
        for avatar, said in cases:
            with self.subTest(avatar=avatar.name):
                code, _, err = seed("nexus", "--convert", str(avatar), "--target", "fantasy")
                self.assertEqual(code, 2)
                self.assertIn(said, err)


class SameOutputTests(unittest.TestCase):
    def assert_same(self, new, legacy):
        self.assertEqual(new, legacy)

    def test_audit(self):
        for extra in ([], ["--strict"]):
            with self.subTest(extra=extra):
                self.assert_same(seed("audit", str(EXAMPLE), *extra), old(OLD_RUNTIME, "--audit", str(EXAMPLE), *extra))
        missing = str(EXAMPLE / "nope")
        self.assert_same(seed("audit", missing, "--strict"), old(OLD_RUNTIME, "--audit", missing, "--strict"))

    def test_preview_is_the_dry_run(self):
        for extra in ([], ["--no-plan"], ["--seed", "7", "--start-minute", "75", "--minutes-per-turn", "10"]):
            with self.subTest(extra=extra):
                new = seed("preview", str(ZONE), "--pack-root", str(EXAMPLE), *extra)
                self.assertEqual(new[0], 0, new[2])
                self.assert_same(new, old(OLD_RUNTIME, "--zone", str(ZONE), "--pack-root", str(EXAMPLE), "--dry-run", *extra))

    def test_a_clock_option_below_zero_is_a_usage_error(self):
        for option in ("--start-minute", "--minutes-per-turn"):
            for command in ("preview", "play"):
                with self.subTest(option=option, command=command):
                    code, _, err = seed(command, str(ZONE), "--pack-root", str(EXAMPLE), option, "-1")
                    self.assertEqual(code, 2, err)
                    self.assertIn(option, err)
                    self.assertIn("a whole number that is not negative", err)

    def test_a_clock_option_past_every_minute_a_save_holds_is_a_usage_error(self):
        for option in ("--start-minute", "--minutes-per-turn"):
            with self.subTest(option=option):
                code, _, err = seed("preview", str(ZONE), "--pack-root", str(EXAMPLE), option, str(2 ** 53 + 1))
                self.assertEqual((code, "at most 9007199254740992" in err), (2, True), err)

    def test_a_zone_that_does_not_validate_is_listed_the_same_way(self):
        with tempfile.TemporaryDirectory() as tmp:
            zone = Path(tmp) / "zones" / "z"
            zone.mkdir(parents=True)
            (Path(tmp) / "world-pack.yaml").write_text("display_name: t\nruleset:\n  magic_system: none\n", encoding="utf-8")
            (zone / "environment.yaml").write_text("junk: 1\n", encoding="utf-8")
            new = seed("preview", str(zone), "--pack-root", tmp)
            self.assert_same(new, old(OLD_RUNTIME, "--zone", str(zone), "--pack-root", tmp, "--dry-run"))
            self.assertEqual(new[0], 2)
            code, out, err = seed("validate", str(zone), "--pack-root", tmp)
            self.assertEqual((code, out), (2, ""))
            self.assertEqual(err.splitlines()[0], "zone does not match the Seed formats:")
            self.assertEqual(err.splitlines()[1:], new[2].splitlines()[1:])           # the same errors, one per line

    def test_validate_says_a_zone_validates(self):
        code, out, err = seed("validate", str(ZONE), "--pack-root", str(EXAMPLE))
        self.assertEqual((code, err), (0, ""))
        self.assertEqual(out, "✓ 霧堰村與燈守塔（zones/zone-001）: matches the Seed formats\n")

    def test_play_without_a_model_refuses_the_same_way(self):
        new, legacy = seed("play", str(ZONE), "--pack-root", str(EXAMPLE), "--script", os.devnull), \
            old(OLD_RUNTIME, "--zone", str(ZONE), "--pack-root", str(EXAMPLE), "--script", os.devnull)
        self.assertEqual((new[0], new[1]), (legacy[0], legacy[1]))
        shared = ": --base-url and --model are required to play; "      # each names its own way to see the prompts
        self.assertEqual(new[2].count(shared), 1)
        self.assertEqual(legacy[2].count(shared), 1)

    def test_fights_are_told_without_a_model(self):
        with tempfile.TemporaryDirectory() as tmp:
            pack = Path(tmp) / "pack"
            shutil.copytree(EXAMPLE, pack)
            zone = next(p.parent for p in sorted(pack.glob("zones/*/environment.yaml")))
            args = ("fights", str(zone), "--pack-root", str(pack))
            self.assertEqual(seed(*args)[0], 2)
            foes = {"schema": "the-seed/foes/v1", "hero": {"level": 1, "hp": 100, "attack": 20, "heavy": 32, "wields": "一根木棍"}, "wakes": "你在屋裡醒來。", "foes": [
                {"id": "goose", "name": "大白鵝", "level": 1, "hp": 60, "flee": 60, "at": "蘆葦淺灘", "look": "一隻鵝伸長脖子。", "won": "鵝拍著翅膀走了。", "lines": {kind: ["木棍落在翅膀上，白毛亂飛。"] for kind in ("rush_in", "strike", "strike_open", "heavy", "heavy_open")},
                 "moves": [{"id": "rush", "tell": "鵝伏低脖子。", "hit": 20, "opens": True}, {"id": "peck", "tell": "鵝張開嘴。", "hit": 8}]}]}
            (zone / "foes.json").write_text(json.dumps(foes, ensure_ascii=False), "utf-8")
            code, out, err = seed(*args, "--times", "4")
            self.assertEqual((code, err), (0, ""))
            self.assertRegex(out, "# 大白鵝（goose）\n\n- 看預兆打：贏 100%")
            self.assertEqual(out.count("〔戰鬥開始〕"), 4)
            self.assertIn("木棍落在翅膀上，白毛亂飛。", out)
            self.assertEqual(seed(*args, "--times", "4"), (code, out, err))
            self.assertNotEqual(seed(*args, "--times", "4", "--seed", "2")[1], out)
            self.assertEqual((seed(*args, "--foe", "swan")[0], seed(*args, "--times", "-1")[0]), (2, 2))
            self.assertEqual(seed(*args, "--weapon", "club")[0], 2)
            (pack / "items.yaml").write_text(json.dumps({"schema": "the-seed/items/v1", "items": {"club": {"name": "木槌", "unit": "把", "weapon": 30}, "egg": {"name": "鵝蛋"}}}, ensure_ascii=False), "utf-8")
            bare, armed = (seed(*args, "--times", "0", *more) for more in ((), ("--weapon", "club")))      # (what one has a weapon for is not the author's number any more)
            self.assertIn("手上：什麼也沒有（攻擊 20，重擊 32）", bare[1])
            self.assertIn("手上：一把木槌（攻擊 50，重擊 80）", armed[1])
            self.assertEqual((bare[0], armed[0], seed(*args, "--weapon", "egg")[0]), (0, 0, 2))
            things = {"vest": {"name": "草背心", "armor": 9}, "coat": {"name": "蓑衣", "armor": 40}, "lid": {"name": "鍋蓋", "armor": 10, "part": "shield"}, "egg": {"name": "鵝蛋"}}
            (pack / "items.yaml").write_text(json.dumps({"schema": "the-seed/items/v1", "items": things}, ensure_ascii=False), "utf-8")
            code, out, _ = seed(*args, "--times", "1", "--wears", "vest", "--wears", "coat", "--wears", "lid")      # (of the two for one part the better one)
            self.assertEqual((code, "護具：蓑衣、鍋蓋（防禦 50）" in out, "護具：蓑衣、鍋蓋\n" in out), (0, True, True))
            self.assertEqual(seed(*args, "--wears", "egg")[0], 2)
            things["pike"] = {"name": "長矛", "weapon": 30, "hands": 2}
            (pack / "items.yaml").write_text(json.dumps({"schema": "the-seed/items/v1", "items": things}, ensure_ascii=False), "utf-8")
            self.assertIn("護具：蓑衣（防禦 40）", seed(*args, "--times", "0", "--weapon", "pike", "--wears", "coat", "--wears", "lid")[1])
            (pack / "items.yaml").unlink()
            goose = foes["foes"][0]                             # one of the zone's routine is seen as it says there
            del goose["at"], goose["look"]
            goose["group"] = "geese"
            (zone / "foes.json").write_text(json.dumps(foes, ensure_ascii=False), "utf-8")
            (zone / "routine.json").write_text(json.dumps({"schema": "the-seed/routine/v1", "groups": [
                {"id": "geese", "name": "白鵝", "plan": [{"phase": "morning_mist", "at": "蘆葦淺灘", "say": "三隻白鵝在水邊排成一列。"}]}]}, ensure_ascii=False), "utf-8")
            code, out, err = seed(*args, "--times", "1")
            self.assertEqual((code, err), (0, ""))
            self.assertIn("你朝大白鵝擺好架勢。三隻白鵝在水邊排成一列。", out)

    def test_probe(self):
        for extra in (["--dry-run"], ["--dry-run", "--npc", "npc-mw-ferry-girl", "--seed", "3"], ["--dry-run", "--npc", "nobody"]):
            with self.subTest(extra=extra):
                self.assert_same(seed("probe", str(ZONE), "--pack-root", str(EXAMPLE), *extra),
                                 old(OLD_PROBE, "--zone", str(ZONE), "--pack-root", str(EXAMPLE), *extra))
        code, out, err = seed("probe", str(ZONE), "--pack-root", str(EXAMPLE))                  # no model: a usage error
        legacy = old(OLD_PROBE, "--zone", str(ZONE), "--pack-root", str(EXAMPLE))
        self.assertEqual((code, out), (legacy[0], legacy[1]))
        self.assertEqual(err.splitlines()[-1].split(": error: ")[1], legacy[2].splitlines()[-1].split(": error: ")[1])

    def test_python_m_theseed_cli_is_seed(self):
        for args in (["validate", str(ZONE), "--pack-root", str(EXAMPLE)], ["audit", str(EXAMPLE), "--strict"],
                     ["preview", str(ZONE), "--pack-root", str(EXAMPLE)], ["nexus", "--test"], ["--help"], ["play", "--help"],
                     [], ["validate", str(EXAMPLE / "no-such-zone"), "--pack-root", str(EXAMPLE)]):
            with self.subTest(args=args[:1]):
                self.assert_same(seed_module(*args), seed(*args))
        code, out, _ = seed_module("--help")
        self.assertEqual(code, 0)
        self.assertTrue(out.startswith("usage: seed "))

    def test_nexus(self):
        for flag in ("--test", "--demo"):
            with self.subTest(flag):
                self.assert_same(seed("nexus", flag), old(OLD_NEXUS, flag))

    def test_seed_mcp_answers_what_seed_mcp_py_answers(self):
        session = "\n".join(json.dumps(m) for m in [
            {"jsonrpc": "2.0", "id": 1, "method": "initialize",
             "params": {"protocolVersion": "2025-11-25", "capabilities": {}, "clientInfo": {"name": "c", "version": "1"}}},
            {"jsonrpc": "2.0", "method": "notifications/initialized"},
            {"jsonrpc": "2.0", "id": 2, "method": "tools/list"},
            {"jsonrpc": "2.0", "id": 3, "method": "tools/call", "params": {"name": "validate_zone", "arguments": {"path": "zones/zone-001"}}},
            {"jsonrpc": "2.0", "id": 4, "method": "tools/call", "params": {"name": "audit_pack", "arguments": {"path": "."}}},
            {"jsonrpc": "2.0", "id": 5, "method": "tools/call", "params": {"name": "get_spec", "arguments": {"name": "KERNEL_SPEC"}}},
            {"jsonrpc": "2.0", "id": 6, "method": "tools/call", "params": {"name": "scaffold_zone", "arguments": {"zone_id": "zone-x", "name": "X"}}},
            {"jsonrpc": "2.0", "id": 7, "method": "tools/call", "params": {"name": "nexus_convert", "arguments": {
                "avatar": {"avatar_id": "abc", "display_name": "d", "origin_world": "o"}, "target_profile": "ballistic_frontier"}}},
        ]) + "\n"
        new = run([sys.executable, "-B", "-c", SEED_MCP, "--root", str(EXAMPLE)], session)
        legacy = old(OLD_MCP, "--root", str(EXAMPLE), stdin=session)
        self.assertEqual(new, legacy)
        self.assertEqual(len(new[1].splitlines()), 7)
        self.assert_same(run([sys.executable, "-B", "-c", SEED_MCP, "--root", str(REPO / "README.md")]),
                         old(OLD_MCP, "--root", str(REPO / "README.md")))


class OutputEncodingTests(unittest.TestCase):
    """What a command prints is UTF-8 whatever the code page a redirected stream would get (`theseed.cli.streams`)."""

    def run_with(self, encoding: str, environ: dict | None = None):
        sys.path[:0] = [p for p in SOURCES if p not in sys.path]
        from theseed.cli import streams
        raw = io.BytesIO()
        stream = io.TextIOWrapper(raw, encoding=encoding, errors="strict", newline="\n")    # no CRLF on Windows
        quiet = io.TextIOWrapper(io.BytesIO(), encoding="utf-8", newline="\n")   # the runner's stderr is not touched
        with mock.patch.object(sys, "stdout", stream), mock.patch.object(sys, "stderr", quiet), \
                mock.patch.dict(os.environ, environ or {}, clear=False):
            if environ is None:
                os.environ.pop("PYTHONIOENCODING", None)
            changed = streams.utf8_output()
            print("\u2713 \u9727\u5830\u30fb\u7b2c 1 \u8f2a")
            stream.flush()
        return changed, raw.getvalue()

    def test_a_code_page_stream_is_switched_to_utf8(self):
        for encoding in ("cp950", "cp1252", "ascii"):
            with self.subTest(encoding):
                changed, written = self.run_with(encoding)
                self.assertIn("stdout", changed)
                self.assertEqual(written.decode("utf-8"), "\u2713 \u9727\u5830\u30fb\u7b2c 1 \u8f2a\n")

    def test_a_utf8_stream_and_a_chosen_encoding_are_left_alone(self):
        changed, written = self.run_with("utf-8")
        self.assertNotIn("stdout", changed)
        self.assertEqual(written.decode("utf-8"), "\u2713 \u9727\u5830\u30fb\u7b2c 1 \u8f2a\n")
        with self.assertRaises(UnicodeEncodeError):              # PYTHONIOENCODING is the user's choice: kept as it is
            self.run_with("cp1252", {"PYTHONIOENCODING": "cp1252"})


#: `seed play` with a scripted model in place of the HTTP client (every call answered as a refused connection, so the
#: opening turn is discarded at once) and no socket able to connect (an attempt is written to stderr), which prints a
#: line and flushes it each time its loop starts waiting for the player's line: nothing here depends on a port, and
#: readiness is a line that arrives.
SEED_PLAY_OFFLINE = """
import socket, sys
from theseed.cli import main, runtime
from theseed.llm.fakes import FakeText

def no_connection(*args, **kwargs):
    sys.stderr.write("<seed play: a connection was attempted>\\n")
    raise OSError("this test connects to nothing")

socket.socket.connect = no_connection
socket.create_connection = no_connection
runtime.OpenAICompatible = lambda *args, **kwargs: FakeText([{"error": "refused"}] * 16)
class Player:
    def __init__(self, stream):
        self.stream = stream

    def __getattr__(self, name):
        return getattr(self.stream, name)

    def readline(self):
        sys.stdout.write("\\n<seed play: waiting for the player>\\n")
        sys.stdout.flush()
        return self.stream.readline()

sys.stdin = Player(sys.stdin)
sys.exit(main(sys.argv[1:]))
"""
READY = b"<seed play: waiting for the player>"
CONNECTED = b"<seed play: a connection was attempted>"


def as_from_a_terminal() -> None:
    """In a child, before it starts: the signals at their defaults, whatever this test was started with ignored (`nohup`, a job in the
    background of a script): what is ignored stays ignored, and would not end it."""
    for name in ("SIGHUP", "SIGINT", "SIGTERM"):
        signal.signal(getattr(signal, name), signal.SIG_DFL)


def as_from_nohup() -> None:
    as_from_a_terminal()
    signal.signal(signal.SIGHUP, signal.SIG_IGN)


def read_until(stream, marker: bytes, seconds: float) -> bytes:
    """What the pipe `stream` gives until `marker` has come, waiting `seconds` in all at most: a read is made only once a
    selector says there is something to read, so a child that prints nothing cannot hold the test past the deadline."""
    deadline = time.monotonic() + seconds
    seen = b""
    with selectors.DefaultSelector() as selector:
        selector.register(stream, selectors.EVENT_READ)
        while marker not in seen:
            left = deadline - time.monotonic()
            if left <= 0 or not selector.select(left):
                raise AssertionError(f"no {marker!r} within {seconds} seconds; got {seen[-300:]!r}")
            chunk = os.read(stream.fileno(), 4096)
            if not chunk:
                raise AssertionError(f"the command ended before {marker!r}; got {seen[-300:]!r}")
            seen += chunk
    return seen


@unittest.skipUnless(hasattr(signal, "SIGTERM") and os.name == "posix", "POSIX termination signals")
class SignalTests(unittest.TestCase):
    def test_sigterm_and_sighup_end_seed_with_128_plus_the_signal(self):
        """`seed play` waiting for the player's line ends on SIGTERM or SIGHUP with 128 + the signal. Its model is a
        scripted one (SEED_PLAY_OFFLINE: no port is used), and its readiness line is waited for with a deadline that
        holds (`read_until`)."""
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal.Signals(signum).name), tempfile.TemporaryFile() as errors:
                proc = subprocess.Popen([sys.executable, "-B", "-c", SEED_PLAY_OFFLINE, "play", str(ZONE), "--pack-root",
                                         str(EXAMPLE), "--base-url", "http://model.invalid/v1", "--model", "m"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=errors, bufsize=0, preexec_fn=as_from_a_terminal,
                                        cwd=str(REPO), env=environment())
                try:
                    read_until(proc.stdout, READY, 60)
                    proc.send_signal(signum)
                    code = proc.wait(timeout=60)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    for stream in (proc.stdin, proc.stdout):
                        stream.close()
                errors.seek(0)
                said = errors.read()
                self.assertEqual(code, 128 + signum, said.decode("utf-8", "replace")[-2000:])
                self.assertNotIn(CONNECTED, said)

    def ends(self, program: str, typed: bytes = b"", start=as_from_a_terminal) -> tuple[int, bytes]:
        """(how `seed play`, changed so, ends without another signal, what it printed); `typed` is there from the beginning, and the
        player types nothing more."""
        proc = subprocess.Popen([sys.executable, "-B", "-c", program, "play", str(ZONE), "--pack-root", str(EXAMPLE), "--base-url",
                                 "http://model.invalid/v1", "--model", "m"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                stderr=subprocess.DEVNULL, bufsize=0, cwd=str(REPO), env=environment(), preexec_fn=start)
        try:
            proc.stdin.write(typed)
            code = proc.wait(timeout=60)
            return code, proc.stdout.read()
        finally:
            proc.kill()
            proc.wait()
            proc.stdin.close()
            proc.stdout.close()

    def test_a_signal_that_does_not_cut_the_wait_short_is_not_waited_past(self):
        """One the system gave to another thread, as one just before the wait begins, is only noted. Nobody sends another."""
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            with self.subTest(signal.Signals(number).name):
                program = SEED_PLAY_OFFLINE.replace("import socket,", "import signal, threading, socket,").replace(
                    "        return self.stream", f"        threading.Timer(0.3, lambda: signal.pthread_kill(threading.get_ident(), {int(number)})).start()\n"
                    "        return self.stream")
                self.assertNotEqual(program, SEED_PLAY_OFFLINE)
                self.assertEqual(self.ends(program)[0], 128 + number)

    def test_a_signal_while_the_prompt_is_written_ends_it_before_anything_that_was_typed_is_done(self):
        """`input` would throw it away, and go on with a line that is there already."""
        out = ("class Out(io.TextIOWrapper):\n    def write(self, text):\n        self.last = text or self.last\n        return super().write(text)\n"
               "    def flush(self):\n        super().flush()\n"
               "        if self.last == '\\n> ' and sent: signal.raise_signal(sent.pop())\n"
               "sent, sys.stdout = [%d], Out(open(1, 'wb', closefd=False), encoding='utf-8', write_through=True)\n"
               "sys.exit(main(")
        for number in (signal.SIGTERM, signal.SIGHUP, signal.SIGINT):
            for typed in (b"", b"/help\n/quit\n"):
                with self.subTest(signal.Signals(number).name, typed=typed):
                    program = SEED_PLAY_OFFLINE.replace("import socket,", "import io, signal, socket,").replace("sys.exit(main(", out % number)
                    code, printed = self.ends(program, typed)
                    self.assertEqual(code, 128 + number)
                    self.assertNotIn(READY, printed)

    def test_a_request_that_was_lost_on_the_way_is_kept(self):
        """Raised where nobody hears of it (a destructor), with a line that is there already."""
        program = SEED_PLAY_OFFLINE.replace("import socket,", "import signal, socket,").replace(
            "        return self.stream.readline()", "        class Gone:\n            def __del__(self):\n                signal.raise_signal(signal.SIGTERM)\n"
            "        line = self.stream.readline()\n        gone = Gone()\n        del gone\n        return line")
        code, printed = self.ends(program, b"/help\n/quit\n")
        self.assertEqual((code, printed.partition(READY)[2].strip()), (128 + signal.SIGTERM, b""))      # nor is /help done

    def test_what_it_was_started_with_ignored_stays_ignored(self):
        """`nohup seed play` goes on when the terminal closes."""
        program = SEED_PLAY_OFFLINE.replace("import socket,", "import signal, socket,").replace(
            "        return self.stream", "        signal.raise_signal(signal.SIGHUP)\n        return self.stream")
        self.assertEqual(self.ends(program, b"/quit\n", start=as_from_nohup)[0], 0)
        self.assertEqual(self.ends(program, b"/quit\n")[0], 128 + signal.SIGHUP)

    def test_one_request_is_raised_once(self):
        """What is on its way already, sent again or by somebody else, interrupts nothing of the way out."""
        program = SEED_PLAY_OFFLINE.replace("import socket,", "import os, signal, time, socket,").replace(
            "        return self.stream.readline()", "        try:\n            signal.raise_signal(signal.SIGTERM)\n        finally:\n"
            "            for number in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):\n                signal.raise_signal(number)\n"
            "            time.sleep(0.4)\n            os.write(1, b'<all of it>')")
        code, printed = self.ends(program)
        self.assertEqual((code, b"<all of it>" in printed), (128 + signal.SIGTERM, True))

    def test_a_child_that_prints_nothing_cannot_hold_the_wait_past_its_deadline(self):
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(30)"], stdin=subprocess.DEVNULL,
                                stdout=subprocess.PIPE, bufsize=0)
        try:
            started = time.monotonic()
            with self.assertRaises(AssertionError):
                read_until(proc.stdout, READY, 0.5)
            self.assertLess(time.monotonic() - started, 10)
        finally:
            proc.kill()
            proc.wait()
            proc.stdout.close()


class PlayWithoutAModelTests(unittest.TestCase):
    def test_missing_zone_hints_use_the_syntax_of_each_command(self):
        code, _, err = seed("play")
        self.assertEqual(code, 2)
        self.assertIn("seed play ZONE", err)
        self.assertNotIn("--zone", err)
        self.assertNotIn("--audit", err)
        code, _, err = old(OLD_RUNTIME)
        self.assertEqual(code, 2)
        self.assertIn("--zone or --audit", err)

    def test_play_without_a_model_says_so_without_a_traceback(self):
        env = environment()
        for name in ("SEED_LLM_BASE_URL", "SEED_LLM_MODEL", "SEED_LLM_API_KEY"):
            env.pop(name, None)
        cases = (([sys.executable, "-B", "-c", SEED, "play", str(ZONE), "--pack-root", str(EXAMPLE)], "seed play", "seed preview"),
                 ([sys.executable, "-B", str(OLD_RUNTIME), "--zone", str(ZONE), "--pack-root", str(EXAMPLE)],
                  "seed_runtime.py", "--dry-run"))
        for command, prog, hint in cases:
            with self.subTest(prog=prog):
                done = subprocess.run(command, input="", capture_output=True, encoding="utf-8", errors="replace",
                                      timeout=120, env=env)
                self.assertEqual(done.returncode, 2)
                self.assertNotIn("Traceback", done.stderr)
                self.assertIn(f"{prog}: --base-url and --model are required to play", done.stderr)
                self.assertIn(hint, done.stderr)
                self.assertNotIn("⚡", done.stdout)     # nothing printed before the refusal


if __name__ == "__main__":
    unittest.main()
