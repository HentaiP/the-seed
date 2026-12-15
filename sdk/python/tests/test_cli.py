#!/usr/bin/env python3
"""The `seed` and `seed-mcp` commands print what the entry points they replace print (offline, in subprocesses).

    python sdk/python/tests/test_cli.py
"""

from __future__ import annotations

import io
import json
import os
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


@unittest.skipUnless(hasattr(signal, "SIGTERM") and os.name == "posix", "POSIX termination signals")
class SignalTests(unittest.TestCase):
    def test_sigterm_and_sighup_end_seed_with_128_plus_the_signal(self):
        for signum in (signal.SIGTERM, signal.SIGHUP):
            with self.subTest(signal.Signals(signum).name):
                proc = subprocess.Popen([sys.executable, "-B", "-c", SEED, "play", str(ZONE), "--pack-root", str(EXAMPLE),
                                         "--base-url", "http://127.0.0.1:9/v1", "--model", "m"],
                                        stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                        cwd=str(REPO), env=environment())
                try:
                    deadline = time.monotonic() + 60
                    seen = b""
                    while b"\xe2\x9a\xa1" not in seen and time.monotonic() < deadline:     # the banner: the loop is running
                        chunk = proc.stdout.read1(4096) if hasattr(proc.stdout, "read1") else proc.stdout.read(1)
                        if not chunk:
                            break
                        seen += chunk
                    proc.send_signal(signum)
                    code = proc.wait(timeout=60)
                finally:
                    if proc.poll() is None:
                        proc.kill()
                        proc.wait()
                    for stream in (proc.stdin, proc.stdout, proc.stderr):
                        stream.close()
                self.assertEqual(code, 128 + signum)


class PlayWithoutAModelTests(unittest.TestCase):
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
