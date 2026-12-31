#!/usr/bin/env python3
"""The server's run scripts against a stand-in `docker` (no Docker, no network): what they check before anything starts,
which docker calls they make and with what, their exit codes and what they print.

    python server/tests/test_run_scripts.py

The stand-in answers the way docker does, stderr included: a missing image is an error message and exit code 1, and
`docker build` and `docker compose` write their progress to stderr, blank lines among it, and exit 0. A script that
takes stderr for failure is caught that way, as Windows PowerShell 5.1 does under $ErrorActionPreference = "Stop" once
its output is redirected (as here), and so is one that prints an error record by its type name (what 5.1 gives for a
blank stderr line: System.Management.Automation.RemoteException), which no script's output may ever contain. On
Windows run_windows.ps1 runs under powershell.exe (Windows PowerShell 5.1) and under pwsh when it is installed; on Linux
and macOS run_linux.sh and run_mac.sh run under sh, each where its hash tool is found.
"""

from __future__ import annotations

import hashlib
import itertools
import json
import os
import re
import shlex
import shutil
import stat
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

sys.dont_write_bytecode = True

SERVER = Path(__file__).resolve().parents[1]
COMPOSE = SERVER / "compose.yaml"
ENV_FILE = SERVER / "compose.env"
BUNDLE = ("run_linux.sh", "run_mac.sh", "run_windows.ps1", "compose.yaml", "compose.erasure.yaml",
          "compose.options.yaml", "compose.env", "Dockerfile", "check_server.py")
ERASURE_COMPOSE = SERVER / "compose.erasure.yaml"
WINDOWS = os.name == "nt"
TOKEN = b"stand-in-token-6f1e2d-0123456789abcdefghijk"      # a token as the server makes one: 43 characters
STANDIN = r'''
import json, os, sys
from pathlib import Path

state = Path(os.environ["SEED_STANDIN"])
plan = json.loads((state / "plan.json").read_text(encoding="utf-8"))
argv = sys.argv[1:]
# compose's own options come before its command; like compose, without --env-file the .env beside the (first) compose
# file is read, and a variable of the environment wins over one of the file
options, files, rest = {}, [], argv[1:] if argv[:1] == ["compose"] else []
while len(rest) > 1 and rest[0] in ("-f", "--file", "--env-file", "-p", "--project-name", "--project-directory"):
    options.setdefault(rest[0], rest[1])
    if rest[0] in ("-f", "--file"):
        files.append(rest[1])
    rest = rest[2:]
effective, env_file = dict(os.environ), None
if argv[:1] == ["compose"]:
    env_file = options.get("--env-file") or os.path.join(os.path.dirname(options.get("-f", "")) or ".", ".env")
    if os.path.isfile(env_file):
        for line in open(env_file, encoding="utf-8"):
            line = line.strip()
            if line and not line.startswith("#") and "=" in line:
                key, value = line.split("=", 1)
                effective.setdefault(key.strip(), value.strip())
    else:
        env_file = None
seen = {k: effective.get(k) for k in ("SEED_PACKS", "SEED_CONFIG", "SEED_DATA", "SEED_IMAGE", "SEED_PORT", "SEED_UID",
                                      "SEED_GID", "SEED_ERASURE", "SEED_ERASURE_CHECKED", "SEED_SERVER_OPTIONS", "COMPOSE_PROJECT_NAME")}
with open(state / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "env": seen, "env_file": env_file, "command": rest[:1]}) + "\n")


def answer(code, out=(), err=()):
    for line in out:
        print(line)
    sys.stdout.flush()
    for line in err:
        print(line, file=sys.stderr)
    sys.stderr.flush()
    sys.exit(code)


def act(kind, *paths):
    # one step of what the container may do below the data directory once the token is there (it writes there)
    if kind == "remove":
        if os.path.islink(paths[0]) or os.path.isfile(paths[0]):
            os.unlink(paths[0])
        else:
            import shutil
            shutil.rmtree(paths[0])
    elif kind == "write":
        Path(paths[0]).write_bytes(TOKEN)
    elif kind == "mkdir":
        os.mkdir(paths[0])
    elif kind == "shut":
        os.chmod(paths[0], 0)
    elif kind == "fifo":
        os.mkfifo(paths[0])
    elif kind == "link":
        os.symlink(paths[0], paths[1], target_is_directory=os.path.isdir(paths[0]))
    elif kind == "junction":
        import _winapi
        _winapi.CreateJunction(paths[0], paths[1])


if argv[:2] == ["image", "inspect"]:
    if plan.get("open_erasure"):
        os.chmod(effective["SEED_ERASURE"], 0o777)
    if plan.get("image") == "present":
        answer(0, out=["[{}]"])
    answer(1, out=["[]"], err=["Error response from daemon: No such image: " + argv[-1]])
if argv[:1] == ["build"]:
    answer(plan.get("build", 0), err=['#0 building with "default" instance using docker driver', "",
                                      "#1 [internal] load build definition from Dockerfile", "#1 DONE 0.0s", ""])
if argv[:1] == ["compose"] and "-f" in options and rest:
    unset = [k for k in ("SEED_PACKS", "SEED_CONFIG", "SEED_DATA") if not effective.get(k)]
    if any(os.path.basename(f) == "compose.erasure.yaml" for f in files) and not effective.get("SEED_ERASURE"):
        unset.append("SEED_ERASURE")            # the optional mount's file names it as required
    if any(os.path.basename(f) == "compose.options.yaml" for f in files) and not effective.get("SEED_SERVER_OPTIONS"):
        unset.append("SEED_SERVER_OPTIONS")
    if unset:
        answer(1, err=["error while interpolating services.seed-server.volumes.[]: required variable "
                       + unset[0] + " is missing a value"])
    if rest[0] == "up":
        if plan.get("up", 0) == 0 and plan.get("token"):
            Path(plan["token"]).parent.mkdir(parents=True, exist_ok=True)
            held = plan.get("token_bytes")          # what the token file holds, as Latin-1 text; the token by default
            Path(plan["token"]).write_bytes(held.encode("latin-1") if held is not None else TOKEN)
            for step in plan.get("then", []):
                act(*step)
        answer(plan.get("up", 0), err=["", " Network the-seed_default  Created", "",
                                       " Container the-seed-seed-server-1  Started"])
    if rest[0] == "run":
        answer(plan.get("run", 0), err=["seed-server: after a rollback: ..." if plan.get("run", 0) == 0 else
                                        "seed-server: cannot start: after the rollback, ..."])
    if rest[0] == "ps":                         # (a container that has ended is listed with -a alone)
        there = plan.get("container", "running")
        answer(0, out=["0123456789ab"] if there == "running" or there == "ended" and "-a" in rest else [])
    if rest[0] == "logs":
        answer(0, out=["seed-server-1  | seed-server: cannot start: ..."])
    if rest[0] == "down":
        answer(plan.get("down", 0), err=[" Container the-seed-seed-server-1  Removed", "",
                                         " Network the-seed_default  Removed"])
if argv[:1] == ["logs"]:
    if argv[1:] == ["0123456789ab"]:
        answer(0, out=["seed-server: cannot start: ..."])
    answer(1, err=["Error response from daemon: No such container: " + " ".join(argv[1:])])
if argv[:2] == ["inspect", "--format"]:
    if argv[-1] != "0123456789ab":
        answer(1, err=["error: no such object: " + argv[-1]])
    answer(0, out=[plan.get("health", "healthy")])
answer(99, err=["stand-in docker: unexpected call " + " ".join(argv)])
'''.replace("TOKEN)", repr(TOKEN) + ")")


ACL_STANDIN = r'''
import json, os, subprocess, sys
# stand-ins for macOS's `ls -e` and `chmod -N` where the real ones have no such option: the access control list of each
# path is what the state file gives it
command, real, state, args = sys.argv[1], sys.argv[2], sys.argv[3], sys.argv[4:]
acls = json.loads(open(state, encoding="utf-8").read())
paths = [a for a in args if not a.startswith("-")]
if command == "chmod" and args[:1] == ["-N"]:
    for path in paths:
        acls.pop(os.path.realpath(path), None)
    open(state, "w", encoding="utf-8").write(json.dumps(acls))
    sys.exit(0)
if command == "ls" and any(a.startswith("-") and "e" in a for a in args):
    args = [a.replace("e", "") if a.startswith("-") else a for a in args]
    done = subprocess.run([real, *args], capture_output=True)
    sys.stdout.buffer.write(done.stdout)
    for path in paths:                    # (of a link, its own list: ls -d follows none)
        itself = os.path.join(os.path.realpath(os.path.dirname(path)), os.path.basename(path)) if os.path.islink(path) else os.path.realpath(path)
        for entry in acls.get(itself, []):
            print(entry)
    sys.exit(done.returncode)
os.execv(real, [real, *args])
'''


def calls_of(state: Path) -> list[dict]:
    log = state / "calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


def window_encoding() -> str:
    """What a script writes in: on Windows the code page of the window it runs in (the one this process has, and hands on),
    which need not be the one of the system."""
    if not WINDOWS:
        return "utf-8"
    import ctypes
    page = ctypes.windll.kernel32.GetConsoleOutputCP()
    return "utf-8" if page == 65001 else f"cp{page}" if page else "oem"


class ScriptCase(unittest.TestCase):
    """A temporary directory with packs/, config/ and data/ (data yours alone), and a stand-in docker first on PATH."""

    server = SERVER                 # where the scripts run from (a copy of the bundle, for a test that plants a file)

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="seed-run-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(os.path.realpath(tmp.name))     # its final path: what the scripts resolve every mount to
        self.dirs = {name: self.root / name for name in ("packs", "config", "data")}
        for path in self.dirs.values():
            path.mkdir()
        self.state = self.root / "stand-in"
        self.state.mkdir()
        (self.state / "standin.py").write_text(STANDIN, encoding="utf-8")
        if WINDOWS:
            (self.state / "docker.cmd").write_text('@"%SEED_STANDIN_PYTHON%" -B "%SEED_STANDIN%\\standin.py" %*\r\n'
                                                   "@exit /b %ERRORLEVEL%\r\n", encoding="ascii")
        else:
            launcher = self.state / "docker"
            launcher.write_text(f'#!/bin/sh\nexec "{sys.executable}" -B "{self.state / "standin.py"}" "$@"\n',
                                encoding="utf-8")
            launcher.chmod(0o755)
        self.protect_baseline()

    def protect_baseline(self):
        """Make data/ yours alone, whatever the temporary directory inherited."""

    def plan(self, **plan):
        plan.setdefault("token", str(self.dirs["data"] / "secrets" / "token"))
        (self.state / "plan.json").write_text(json.dumps(plan), encoding="utf-8")

    def environment(self, extra: dict | None = None) -> dict:
        env = {k: v for k, v in os.environ.items() if not k.upper().startswith("SEED_")}
        env["PATH"] = str(self.state) + os.pathsep + env.get("PATH", "")
        env["SEED_STANDIN"] = str(self.state)
        if WINDOWS:                              # .cmd files stay ASCII even with non-ASCII paths
            env["SEED_STANDIN_PYTHON"] = sys.executable
            env["SEED_STANDIN_ROOT"] = str(self.root)
        env.update(extra or {})
        return env

    def command(self, args: list[str]) -> list[str]:
        raise NotImplementedError

    def run_script(self, args: list[str], extra: dict | None = None, command: list[str] | None = None,
                   cwd: Path | None = None, timeout: float = 300, **plan) -> tuple[int, str, str, list[dict]]:
        self.plan(**plan)
        log = self.state / "calls.jsonl"
        if log.exists():
            log.unlink()
        done = subprocess.run(command or self.command(args), capture_output=True, timeout=timeout,
                              env=self.environment(extra), cwd=str(cwd or self.root))
        out, err = done.stdout.decode(window_encoding(), "replace"), done.stderr.decode(window_encoding(), "replace")
        self.assertNotIn("RemoteException", out + err)              # never an error record shown by its type name
        return done.returncode, out, err, calls_of(self.state)

    def mount_args(self, packs: str, config: str, data: str) -> list[str]:
        raise NotImplementedError

    def start_args(self) -> list[str]:
        return self.mount_args(*(str(self.dirs[k]) for k in ("packs", "config", "data")))

    def down_args(self) -> list[str]:
        raise NotImplementedError

    def protect_args(self, args: list[str]) -> list[str]:
        """`args` with the option that makes Data yours alone before the start."""
        raise NotImplementedError

    def id_options(self, uid: str | None = None, gid: str | None = None) -> tuple[list[str], dict]:
        """The arguments and the environment that give the container's user and group."""
        raise NotImplementedError

    def open_up(self, path: Path) -> None:
        """Let others in to the directory `path` (what the protect option would undo)."""
        raise NotImplementedError

    def exposure(self, path: Path):
        """What says who may use `path` (compared before and after a run that must change nothing)."""
        raise NotImplementedError

    def alias(self, target: Path) -> Path | None:
        """A new name for the directory `target` that the file system resolves (a link), or None when none can be
        made here."""
        raise NotImplementedError

    def tampered(self, outside: Path) -> dict:
        """label -> (the steps, the stand-in's `act`, by which the container puts something else in place of the
        secrets directory or the token once the token is there; what the refusal says it is). `outside` is a directory
        of the host's elsewhere that holds a token-shaped file named token."""
        raise NotImplementedError

    @staticmethod
    def release(fifo: Path) -> None:
        """Let go of a reader that may wait on the FIFO `fifo` (one a script left behind): open it for writing, then
        close it, so the reader sees its end."""
        try:
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
        except (OSError, AttributeError):
            pass                                    # no one is reading it, or no FIFO here

    def clear_secrets(self) -> None:
        """Take away whatever is at DATA/secrets, never through a link or a junction there; a reader that waits on a
        FIFO there is let go first."""
        def remove(path: str) -> None:
            info = os.lstat(path)
            if stat.S_ISFIFO(info.st_mode):
                self.release(Path(path))
            surrogate = getattr(info, "st_file_attributes", 0) & 0x400          # a junction or a link (Windows)
            if stat.S_ISDIR(info.st_mode) and not surrogate:
                for child in os.listdir(path):
                    remove(os.path.join(path, child))
                os.rmdir(path)
            elif stat.S_ISDIR(info.st_mode):
                os.rmdir(path)
            else:
                os.unlink(path)
        secrets = self.dirs["data"] / "secrets"
        if os.path.lexists(secrets):
            remove(str(secrets))

    # ------------------------------------------------------------------ what every script does

    def compose(self, *command: str, erasure: bool = False) -> list[str]:
        """A docker compose call as every script makes it: the bundle's compose file (and after it the erasure log's
        mount, compose.erasure.yaml, when that directory is given) and its own env file, never a .env."""
        files = ["-f", str(self.server / "compose.yaml")]
        if erasure:
            files += ["-f", str(self.server / "compose.erasure.yaml")]
        return ["compose", *files, "--env-file", str(self.server / "compose.env"), *command]

    def bundle(self, name: str = "bundle") -> Path:
        """A copy of the server bundle (the scripts, compose.yaml, compose.env, the Dockerfile) that the scripts then run
        from, for a test that plants a file beside them."""
        copy = self.root / name / "server"
        copy.mkdir(parents=True)
        for name in BUNDLE:
            shutil.copy2(SERVER / name, copy / name)
        self.server = copy
        return copy

    #: names a shell reads as something else than a name unless they are quoted; NTFS takes them all
    AWKWARD = ("$old", "$(exit 7)", "a`b", "it's", "''", "\u2019x\u2018 \u201b", "a; b & c", "[x]", "-Force", "(y) {z} @q #r, ~ !", "%TEMP%")

    def paste(self, command: str, extra: dict | None = None) -> subprocess.CompletedProcess:
        """Run `command` as somebody who pastes it into the shell of another window does: nothing the script was told, or set, is
        in its environment."""
        raise NotImplementedError

    def tree(self, top: Path) -> list[str]:
        return sorted(p.relative_to(top).as_posix() for p in top.rglob("*"))

    def test_the_command_that_shows_the_log_shows_it_in_a_window_of_its_own(self):
        """The directories were given as arguments, so nothing there says what they are, and compose refuses its file without
        them: the container is asked by its id, one that has ended too (a server that refuses to start does)."""
        for what, args, plan in (("it is unhealthy", [], {"health": "unhealthy"}), ("it is gone", [], {"health": "gone"}),
                                 ("it has ended", [], {"container": "ended"}), ("there is no token yet", [], {"token": None}),
                                 ("an option was given", self.once_args(accept=True), {"health": "unhealthy"}),
                                 ("an option was given, and it has ended", self.once_args(accept=True), {"container": "ended"})):
            with self.subTest(what):
                self.clear_secrets()
                code, _, err, _ = self.run_script([*args, *self.start_args()], image="present", **plan)
                self.assertEqual(code, 0 if "token" in plan else 1, err)
                [command] = re.findall(r"see(?: its log)?: (docker [^;\r\n]*)", err)
                done = self.paste(command)
                self.assertEqual((done.returncode, done.stdout.split()[-3:]), (0, [b"cannot", b"start:", b"..."]), (command, done.stderr))

    def test_where_no_container_is_found_the_command_says_what_it_needs(self):
        self.bundle("it's $HOME (1) & `co`")
        code, _, err, _ = self.run_script(self.start_args(), image="present", container="none")
        self.assertEqual(code, 1, err)
        command, needs = re.search(r"see its log: (docker compose .* logs) \((.*)\)", err).groups()
        self.assertIn("set SEED_PACKS, SEED_CONFIG and SEED_DATA first, to any absolute path", needs)
        self.assertEqual(self.paste(command).returncode, 1)
        (self.state / "calls.jsonl").unlink()
        self.assertEqual(self.paste(command, {f"SEED_{name}": "/any" for name in ("PACKS", "CONFIG", "DATA")}).returncode, 0)
        self.assertEqual([call["argv"] for call in calls_of(self.state)], [self.compose("logs")])

    def check_started(self, code, out, err, calls, *, built=True, erasure=False):
        self.assertEqual(code, 0, out + err)
        kinds = [" ".join(c["argv"][:1] if c["argv"][0] != "compose" else c["command"]) for c in calls]
        self.assertEqual(kinds, ["image", *(["build"] if built else []), "up", "ps", "inspect"])
        self.assertEqual(calls[0]["argv"], ["image", "inspect", "the-seed/seed-server:0.2.0"])
        up = calls[-3]
        self.assertEqual(up["argv"], self.compose("up", "-d", erasure=erasure))
        self.assertEqual(calls[-2]["argv"], self.compose("ps", "-q", "seed-server", erasure=erasure))
        self.assertEqual(up["env_file"], str(self.server / "compose.env"))
        self.assertEqual(up["env"]["SEED_ERASURE_CHECKED"], "/erasure" if erasure else None)     # said once it is so, by the script
        if getattr(self, "shell", "").startswith(("powershell", "pwsh")):   # and to that start alone: its environment is that of the window it was called in
            self.assertIsNone(calls[-2]["env"]["SEED_ERASURE_CHECKED"])
        self.assertEqual((up["env"]["SEED_IMAGE"], up["env"]["SEED_PORT"]), ("the-seed/seed-server:0.2.0", "8765"))
        self.assertIn("seed-server: healthy, MCP at http://127.0.0.1:8765/mcp", out)
        self.assertIn(f"token fingerprint: {hashlib.sha256(TOKEN).hexdigest()[:8]}", out)
        return up

    def test_a_missing_mount_source_starts_nothing(self):
        shutil.rmtree(self.dirs["config"])
        shutil.rmtree(self.dirs["data"])
        code, _, err, calls = self.run_script(self.start_args())
        self.assertEqual(code, 2)
        self.assertIn("these mount sources are missing; nothing was started", err)
        self.assertIn("config:", err)
        self.assertIn("data:", err)
        self.assertNotIn("packs:", err)
        self.assertEqual(calls, [])

    def test_a_relative_path_or_one_with_dotdot_starts_nothing(self):
        packs, config, data = (str(self.dirs[k]) for k in ("packs", "config", "data"))
        dotdot = os.path.join(packs, "..", "data")              # the data directory itself, the long way round
        cases = [(self.mount_args("packs", config, data), "packs: packs is not an absolute path"),
                 (self.mount_args(packs, config, dotdot), f"data: {dotdot} has a .. component")]
        if WINDOWS:                                                 # what Windows reads as .. once it trims the name
            trimmed = packs + "\\.. \\data"
            cases.append((self.mount_args(packs, config, trimmed), f"data: {trimmed} has a .. component"))
        for args, shown in cases:
            with self.subTest(args=args):
                code, out, err, calls = self.run_script(args)       # the working directory holds packs/: it exists
                self.assertEqual(code, 2, out + err)
                self.assertIn("these mount sources are refused", err)
                self.assertIn(shown, err)
                self.assertEqual(calls, [])

    def test_a_data_directory_that_overlaps_packs_or_config_starts_nothing(self):
        packs, config, data = self.dirs["packs"], self.dirs["config"], self.dirs["data"]
        (packs / "data").mkdir()
        (data / "config").mkdir()
        cases = [((packs, config, packs / "data"), "packs"),          # data inside packs
                 ((packs, data / "config", data), "config"),          # config inside data
                 ((packs, config, packs), "packs")]                   # one directory for both
        alias = self.alias(packs)
        if alias is not None:
            cases.append(((packs, config, alias / "data"), "packs"))  # inside packs, by a link to it
        for (p, c, d), other in cases:
            with self.subTest(data=str(d), other=other):
                self.open_up(d)
                before = self.exposure(d)
                code, out, err, calls = self.run_script(self.protect_args(self.mount_args(str(p), str(c), str(d))))
                self.assertEqual(code, 2, out + err)
                self.assertIn("the data directory", err)
                self.assertIn(f"the {other} directory", err)
                self.assertIn("overlap: the writable mount may neither lie inside a read-only one nor hold one", err)
                self.assertEqual(calls, [])
                self.assertEqual(self.exposure(d), before)              # refused before anything was changed

    def test_it_starts_with_progress_on_stderr_and_builds_a_missing_image(self):
        code, out, err, calls = self.run_script(self.start_args())
        self.check_started(code, out, err, calls)
        self.assertNotIn("No such image", out + err)                # the image check is quiet
        self.assertIn("load build definition", err)                 # what docker said went through, as text
        self.assertIn("Container the-seed-seed-server-1  Started", err)

    def test_an_image_that_is_there_is_not_built_again(self):
        code, out, err, calls = self.run_script(self.start_args(), image="present")
        self.check_started(code, out, err, calls, built=False)

    def test_a_failed_build_or_start_is_the_scripts_failure(self):
        code, _, err, calls = self.run_script(self.start_args(), build=1)
        self.assertNotEqual(code, 0)
        self.assertEqual([c["argv"][0] for c in calls], ["image", "build"])
        code, _, err, calls = self.run_script(self.start_args(), image="present", up=1)
        self.assertNotEqual(code, 0)
        self.assertEqual(calls[-1]["argv"], self.compose("up", "-d"))

    def test_an_unhealthy_server_is_a_failure(self):
        """A server that did not become healthy may have refused its token (one others could read must never be used
        again): the script shows nothing of that token, nor tells where to read it to send it, but where the server's
        log is, read the way every compose call of the scripts is made."""
        for health in ("unhealthy", "gone"):
            with self.subTest(health=health):
                code, out, err, _ = self.run_script(self.start_args(), image="present", health=health)
                self.assertEqual(code, 1)
                self.assertIn(f"seed-server: {health}", out)
                self.assertNotIn("token fingerprint", out + err)
                self.assertNotIn("Authorization", out + err)
                self.assertIn("did not become healthy; see its log: docker logs 0123456789ab", err)

    #: label -> what the token file holds: anything around the token, or anything that is no token
    UNUSABLE = {"a line feed after it": TOKEN.decode() + "\n", "a carriage return and a line feed after it":
                TOKEN.decode() + "\r\n", "a space before it": " " + TOKEN.decode(), "a tab after it": TOKEN.decode() + "\t",
                "a line feed before it": "\n" + TOKEN.decode(), "spaces around it": " " + TOKEN.decode() + " ",
                "a NUL after it": TOKEN.decode() + "\x00", "too short": TOKEN.decode()[:31], "too long": "a" * 257,
                "a character outside the alphabet": TOKEN.decode()[:-1] + ".",
                "an 8-bit byte": TOKEN.decode()[:-1] + "\xe9", "a single character": "a", "empty": ""}

    def test_a_token_file_is_shown_only_when_it_is_the_token_alone(self):
        """The server takes the token file as the token alone (32 to 256 of A-Z, a-z, 0-9, _ and -, nothing around it,
        not even a line end) and refuses anything else, so a script prints a fingerprint only for such a file, and it is
        then the one the server's log shows: a file with anything around the token, or anything else, shows nothing of
        it, says to remove it, and is the script's failure."""
        for label, content in self.UNUSABLE.items():
            with self.subTest(label):
                code, out, err, calls = self.run_script(self.start_args(), image="present", token_bytes=content)
                self.assertEqual(code, 1, out + err)
                self.assertIn("holds no usable token", err)
                self.assertNotIn("token fingerprint", out + err)
                self.assertNotIn("Authorization", out + err)
                self.assertEqual(calls[-1]["argv"][:2], ["inspect", "--format"])     # started, then judged
        for label, content in (("32 characters", "a" * 32), ("256 characters", "Z" * 256),
                               ("every character it may hold", "AZaz09_-" * 4)):
            with self.subTest(label):
                code, out, err, _ = self.run_script(self.start_args(), image="present", token_bytes=content)
                self.assertEqual(code, 0, out + err)
                self.assertIn(f"token fingerprint: {hashlib.sha256(content.encode()).hexdigest()[:8]}", out)

    def test_a_token_that_is_not_a_file_of_its_own_is_never_read(self):
        """Once the server is up, the container may have put anything in place of the secrets directory or of the token
        (it writes there): the token is read only from a regular file that is no link, in a secrets directory that is
        no link, through one handle of it. Anything else is the script's failure, and nothing of it, or of what a link
        there leads to, is read, hashed or shown; a FIFO is never waited on."""
        outside = self.root / "outside"
        outside.mkdir()
        elsewhere = b"e" * 40                               # a token-shaped file of the host's
        (outside / "token").write_bytes(elsewhere)
        hidden = hashlib.sha256(elsewhere).hexdigest()[:8]
        for label, (steps, said) in self.tampered(outside).items():
            with self.subTest(label):
                try:
                    code, out, err, calls = self.run_script(self.start_args(), image="present", timeout=60,
                                                            then=[[s[0], *map(str, s[1:])] for s in steps])
                    self.assertEqual(code, 1, out + err)
                    self.assertIn(said, err)
                    self.assertIn("nothing of it is read or shown", err)
                    if label.startswith("the secrets directory replaced by a"):
                        self.assertNotIn("Remove-Item", err)     # no command goes through it: what is behind is somebody's
                        if WINDOWS:
                            self.assertIn(f"[System.IO.Directory]::Delete('{self.dirs['data'] / 'secrets'}')", err)
                        self.assertNotRegex(err, r"rm -rf \S*/token")
                    self.assertNotIn("token fingerprint", out + err)
                    self.assertNotIn(hidden, out + err)
                    self.assertNotIn("Authorization", out + err)
                    self.assertEqual(calls[-1]["argv"][:2], ["inspect", "--format"])     # started, then refused
                finally:
                    self.clear_secrets()
                    for path in outside.iterdir():
                        if stat.S_ISFIFO(path.lstat().st_mode):
                            self.release(path)
                            path.unlink()
        self.assertEqual((outside / "token").read_bytes(), elsewhere)
        code, out, err, calls = self.run_script(self.start_args(), image="present")     # the control
        self.check_started(code, out, err, calls, built=False)

    def test_a_stray_env_file_beside_compose_yaml_is_never_read(self):
        """docker compose reads a .env beside its compose file unless it is given another env file: one planted in the
        bundle could make the container run as root, rename the project or change the image. Every compose call of the
        scripts names the bundle's own compose.env, and the user the container runs as is never 0."""
        server = self.bundle()
        (server / ".env").write_text("SEED_UID=0\nSEED_GID=0\nSEED_PORT=1\nSEED_IMAGE=planted/image\n"
                                     "COMPOSE_PROJECT_NAME=planted\n", encoding="utf-8")
        code, out, err, calls = self.run_script(self.start_args())
        up = self.check_started(code, out, err, calls)
        self.assertEqual(up["env"]["COMPOSE_PROJECT_NAME"], None)
        self.assertNotIn(up["env"]["SEED_UID"], (None, "0"))
        self.assertNotIn(up["env"]["SEED_GID"], (None, "0"))
        code, out, err, calls = self.run_script(self.down_args())
        self.assertEqual(code, 0, out + err)
        self.assertEqual([(c["argv"], c["env_file"], c["env"]["COMPOSE_PROJECT_NAME"]) for c in calls],
                         [(self.compose("down", "--remove-orphans"), str(server / "compose.env"), None)])

    def test_a_port_that_is_not_one_from_1_to_65535_starts_nothing(self):
        """SEED_PORT is 1 to 65535 in ASCII digits without a leading zero (8765 when it is unset or empty): anything
        else is refused before anything is looked at, changed or started. compose would refuse some only after the data
        directory was changed, and take others for another port (0 for any free one, 080 for 80)."""
        self.open_up(self.dirs["data"])                      # what the protect option would change: it stays as it is
        before = self.exposure(self.dirs["data"])
        for value in ("0", "00", "080", "65536", "99999", "123456", "-1", "+80", "80a", " 80", "80 ", "8765:8765",
                      "1.2.3.4:80", "0x50", "1e3", "８０", "80\n"):
            with self.subTest(port=value):
                code, out, err, calls = self.run_script(self.protect_args(self.start_args()),
                                                        extra={"SEED_PORT": value})
                self.assertEqual(code, 2, out + err)
                self.assertIn("SEED_PORT must be a port number from 1 to 65535", err)
                self.assertIn("nothing was started", err)
                self.assertEqual(calls, [])
                self.assertEqual(self.exposure(self.dirs["data"]), before)
        self.protect_baseline()
        for value, published in (("", "8765"), ("1", "1"), ("65535", "65535"), ("9000", "9000")):
            with self.subTest(port=value):
                code, out, err, calls = self.run_script(self.start_args(), extra={"SEED_PORT": value}, image="present")
                self.assertEqual(code, 0, out + err)
                self.assertEqual(calls[-3]["env"]["SEED_PORT"], published)
                self.assertIn(f"MCP at http://127.0.0.1:{published}/mcp", out)

    #: user and group ids that are refused: anything but ASCII digits, a leading zero (0 itself is root), or one past
    #: 2147483647, the largest Docker takes
    BAD_IDS = ("0", "00", "007", "-1", "+1", "1e3", " 1", "1 ", "1\n", "１", "0x10", "2147483648", "4294967295",
               "4294967296", "9999999999", "99999999999", "18446744073709551616")

    def test_a_user_or_group_that_is_not_one_from_1_to_2147483647_starts_nothing(self):
        """The container's user and group are each 1 to 2147483647 in ASCII digits without a leading zero (0 is root,
        and Docker takes no larger one), checked next to the port, before anything is looked at, changed or started:
        Docker would refuse a larger one only after the protect option had changed the data directory."""
        self.open_up(self.dirs["data"])                      # what the protect option would change: it stays as it is
        before = self.exposure(self.dirs["data"])
        shutil.rmtree(self.dirs["config"])                   # a missing mount source: refused before it is looked at
        for which in ("uid", "gid"):
            for value in self.BAD_IDS:
                with self.subTest(which=which, value=value):
                    args, env = self.id_options(**{which: value})
                    code, out, err, calls = self.run_script([*self.protect_args(self.start_args()), *args], extra=env)
                    self.assertEqual(code, 2, out + err)
                    self.assertIn("must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root)",
                                  err)
                    self.assertIn("nothing was started", err)
                    self.assertNotIn("mount sources", err)
                    self.assertEqual(calls, [])
                    self.assertEqual(self.exposure(self.dirs["data"]), before)
        self.dirs["config"].mkdir()
        self.protect_baseline()
        for value in ("1", "1000", "2147483647"):
            with self.subTest(accepted=value):
                args, env = self.id_options(uid=value, gid=value)
                code, out, err, calls = self.run_script([*self.start_args(), *args], extra=env, image="present")
                self.assertEqual(code, 0, out + err)
                self.assertEqual((calls[-3]["env"]["SEED_UID"], calls[-3]["env"]["SEED_GID"]), (value, value))

    def test_a_control_character_in_a_refused_port_or_id_is_not_shown(self):
        """A SEED_PORT or container user or group holding a control character (U+0000 to U+001F, or U+007F) is refused
        with a message that says so and prints none of the value; nothing is started."""
        for value in ("80\n", "80\r", "80\t", "80\x01", "80\x1b", "80\x1f", "80\x7f"):
            with self.subTest(port=value):
                code, out, err, calls = self.run_script(self.start_args(), extra={"SEED_PORT": value})
                self.assertEqual(code, 2, out + err)
                self.assertIn("SEED_PORT", err)
                self.assertIn("holds a control character", err)
                self.assertIn("nothing was started", err)
                self.assertNotIn("not '", err)
                self.assertIsNone(re.search(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f]", out + err))
                self.assertEqual(calls, [])
        for which in ("uid", "gid"):
            for value in ("1\n", "1\r", "1\t", "1\x01", "1\x1b", "1\x1f", "1\x7f"):
                with self.subTest(which=which, value=value):
                    args, env = self.id_options(**{which: value})
                    code, out, err, calls = self.run_script([*self.start_args(), *args], extra=env)
                    self.assertEqual(code, 2, out + err)
                    self.assertIn("must be a number from 1 to 2147483647", err)
                    self.assertIn("holds a control character", err)
                    self.assertIn("nothing was started", err)
                    self.assertNotIn("not '", err)
                    self.assertIsNone(re.search(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f]", out + err))
                    self.assertEqual(calls, [])

    def test_down_needs_no_port_either(self):
        """Stopping publishes nothing: a SEED_PORT the environment holds, usable or not, is replaced by a placeholder
        compose accepts, as the mount variables are."""
        for value in ("not-a-port", "0", "9000"):
            with self.subTest(port=value):
                code, out, err, calls = self.run_script(self.down_args(), extra={"SEED_PORT": value})
                self.assertEqual(code, 0, out + err)
                self.assertEqual([(c["argv"], c["env"]["SEED_PORT"]) for c in calls],
                                 [(self.compose("down", "--remove-orphans"), "8765")])

    def once_args(self, after: str | None = None, accept: bool = False) -> list[str]:
        """The arguments that hand the server its options for one start."""
        raise NotImplementedError

    def test_an_option_of_one_start_is_given_once_and_the_container_left_without_it(self):
        """--after-restore and --accept-pack-change go to the server through compose.options.yaml; once it is healthy it is
        started again as ever, for a restart of a container that kept one would carry it out once more."""
        since = "2026-12-20T03:00:00Z"
        for args, said in ((self.once_args(after=since), f"--after-restore {since}"),
                           (self.once_args(accept=True), "--accept-pack-change"),
                           (self.once_args(after="2026-12-20T03:00:00.5+08:00", accept=True),
                            "--after-restore 2026-12-20T03:00:00.5+08:00 --accept-pack-change")):
            with self.subTest(said):
                (self.state / "calls.jsonl").unlink(missing_ok=True)
                code, out, err, calls = self.run_script([*args, *self.start_args()], image="present")
                self.assertEqual(code, 0, out + err)
                self.assertEqual([c["command"] for c in calls if c["argv"][0] == "compose"], [["up"], ["ps"]] * 2)
                ups = [c for c in calls if c["command"] == ["up"]]
                files = ["-f", str(self.server / "compose.yaml"), "-f", str(self.server / "compose.options.yaml")]
                self.assertEqual(ups[0]["argv"], ["compose", *files, "--env-file", str(self.server / "compose.env"), "up", "-d"])
                self.assertEqual(ups[0]["env"]["SEED_SERVER_OPTIONS"], said)
                self.assertEqual(ups[1]["argv"], self.compose("up", "-d"))
                self.assertIn(f"healthy, what {said} asks is done", out)
                self.assertLess(out.index(f"should this be interrupted now, the container left still has {said}: never restart"),
                                out.index("seed-server: healthy, MCP at"))
                self.assertIn("seed-server: healthy, MCP at", out)

    def test_a_start_with_an_option_that_fails_is_not_followed_by_one_without(self):
        code, out, err, calls = self.run_script([*self.once_args(accept=True), *self.start_args()], image="present",
                                                health="unhealthy")
        self.assertEqual(code, 1)
        self.assertEqual(sum(c["command"] == ["up"] for c in calls), 1)
        self.assertIn("give the same command again", err)
        self.assertNotIn("token", out)
        self.assertNotIn("interrupted", out)                        # (that is said before the second start alone)

    def test_a_time_that_could_be_more_than_one_word_or_none_starts_nothing(self):
        for given in ("", "yesterday", "2026-12-20 03:00", "$(id)", "2026-12-20T03:00:00Z --accept-pack-change"):
            with self.subTest(given):
                code, out, err, calls = self.run_script([*self.once_args(after=given), *self.start_args()])
                self.assertNotEqual(code, 0, out)
                self.assertIn("nothing was started", err)
                self.assertEqual(calls, [])

    def test_down_takes_no_option_of_a_start(self):
        code, out, err, calls = self.run_script([*self.once_args(accept=True), *self.down_args()])
        self.assertNotEqual(code, 0)
        self.assertIn("for starting", err)
        self.assertEqual(calls, [])

    def test_down_needs_none_of_the_directories(self):
        for path in self.dirs.values():
            shutil.rmtree(path)
        code, out, err, calls = self.run_script(self.down_args())
        self.assertEqual(code, 0, out + err)
        self.assertEqual([c["argv"] for c in calls], [self.compose("down", "--remove-orphans")])
        self.assertTrue(all(calls[0]["env"][k] for k in ("SEED_PACKS", "SEED_CONFIG", "SEED_DATA")))
        self.assertIn("seed-server: stopped and removed", out)
        code, out, err, calls = self.run_script(self.down_args(), down=1)
        self.assertEqual(code, 1)
        self.assertIn("docker compose down failed (exit code 1)", err)

    # ------------------------------------------------------------------ the erasure log's directory (optional)

    def erasure_option(self, path: str) -> tuple[list[str], dict]:
        """The arguments and the environment that give the erasure log's directory, `path` as given."""
        raise NotImplementedError

    def make_private(self, path: Path) -> None:
        """Make the directory `path` yours alone, as data/ is at the start of each test."""
        raise NotImplementedError

    def mounted(self, path: Path) -> str:
        """What a script hands compose as the mount source for the directory `path`."""
        raise NotImplementedError

    def erasure_dir(self, path: Path | None = None) -> Path:
        """A directory for the erasure log, yours alone (beside packs/, config/ and data/ unless `path` says)."""
        path = path or self.root / "erasure"
        path.mkdir(parents=True, exist_ok=True)
        self.make_private(path)
        return path

    def start_with_erasure(self, erasure: str, *, protect: bool = False, data: Path | None = None,
                           packs: Path | None = None, config: Path | None = None, extra: dict | None = None, **plan):
        args, env = self.erasure_option(erasure)
        mount = self.mount_args(str(packs or self.dirs["packs"]), str(config or self.dirs["config"]),
                                str(data or self.dirs["data"]))
        return self.run_script([*(self.protect_args(mount) if protect else mount), *args], extra={**env, **(extra or {})},
                               **plan)

    def test_without_an_erasure_log_directory_compose_yaml_alone_is_used(self):
        """Unset or empty, the erasure log's directory is not looked at, and compose gets compose.yaml alone: the start
        is what it is without the optional mount."""
        for extra in ({}, {"SEED_ERASURE": ""}):
            with self.subTest(extra=extra):
                code, out, err, calls = self.run_script(self.start_args(), extra=extra, image="present")
                up = self.check_started(code, out, err, calls, built=False)
                self.assertFalse(up["env"]["SEED_ERASURE"])
                self.assertNotIn("erasure", out + err)

    def test_an_erasure_log_directory_is_mounted_through_compose_erasure_yaml(self):
        erasure = self.erasure_dir()
        code, out, err, calls = self.start_with_erasure(str(erasure), image="present")
        up = self.check_started(code, out, err, calls, built=False, erasure=True)
        self.assertEqual(up["env"]["SEED_ERASURE"], self.mounted(erasure))
        for key in ("packs", "config", "data"):
            self.assertEqual(up["env"][f"SEED_{key.upper()}"], self.mounted(self.dirs[key]))

    def test_a_missing_relative_or_dotdot_erasure_log_directory_starts_nothing(self):
        self.erasure_dir()
        dotdot = os.path.join(str(self.dirs["packs"]), "..", "erasure")     # the erasure directory, the long way round
        missing = str(self.root / "no-erasure")
        cases = [("erasure", "these mount sources are refused", "erasure: erasure is not an absolute path"),
                 (dotdot, "these mount sources are refused", f"erasure: {dotdot} has a .. component"),
                 (missing, "these mount sources are missing", f"erasure: {missing} is not an existing directory")]
        for given, heading, shown in cases:
            with self.subTest(given=given):
                code, out, err, calls = self.start_with_erasure(given)     # the working directory holds erasure/
                self.assertEqual(code, 2, out + err)
                self.assertIn(heading, err)
                self.assertIn(shown, err)
                self.assertEqual(calls, [])

    def test_an_erasure_log_directory_that_overlaps_the_data_directory_starts_nothing(self):
        """The erasure log must lie outside the data directory and its backups: an erasure log's directory inside the
        data directory, one that holds it, the data directory itself, or one inside it reached through a link or a
        junction, is refused before anything is changed (--protect-data included)."""
        data = self.dirs["data"]
        inside = data / "erasure"
        inside.mkdir()
        outer = self.root / "outer"
        held = outer / "data"
        held.mkdir(parents=True)
        cases = [(inside, data), (outer, held), (data, data)]
        alias = self.alias(data)
        if alias is not None:
            cases.append((alias / "erasure", data))                 # inside the data directory, by a link to it
        for erasure, d in cases:
            with self.subTest(erasure=str(erasure), data=str(d)):
                self.open_up(d)
                before = self.exposure(d)
                code, out, err, calls = self.start_with_erasure(str(erasure), data=d, protect=True)
                self.assertEqual(code, 2, out + err)
                self.assertIn("the erasure-log directory", err)
                self.assertIn("and the data directory", err)
                self.assertIn("overlap: the erasure log must lie outside the data directory and its backups", err)
                self.assertEqual(calls, [])
                self.assertEqual(self.exposure(d), before)              # refused before anything was changed

    def test_an_erasure_log_directory_that_overlaps_packs_or_config_starts_nothing(self):
        packs, config = self.dirs["packs"], self.dirs["config"]
        (packs / "erasure").mkdir()
        holder = self.root / "holder"
        (holder / "config").mkdir(parents=True)
        for erasure, c, other in ((packs / "erasure", config, "packs"), (holder, holder / "config", "config"),
                                  (config, config, "config")):
            with self.subTest(erasure=str(erasure), other=other):
                code, out, err, calls = self.start_with_erasure(str(erasure), config=c)
                self.assertEqual(code, 2, out + err)
                self.assertIn(f"the {other} directory", err)
                self.assertIn("overlap: a writable mount may neither lie inside a read-only one nor hold one", err)
                self.assertEqual(calls, [])

    def test_an_erasure_log_directory_others_can_use_is_refused_or_made_yours_alone(self):
        erasure = self.erasure_dir()
        self.open_up(erasure)
        before = self.exposure(erasure)
        code, out, err, calls = self.start_with_erasure(str(erasure), image="present")
        self.assertEqual(code, 2, out + err)
        self.assertIn("and the erasure log is kept there; nothing was started", err)
        self.assertIn("or run again with", err)                         # the fix, and the option that runs it
        self.assertEqual(calls, [])
        self.assertEqual(self.exposure(erasure), before)                # nothing was changed
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True, image="present")
        self.check_started(code, out, err, calls, built=False, erasure=True)
        self.assertNotEqual(self.exposure(erasure), before)
        self.assertRegex(out, r"made \S*erasure yours alone")

    def test_down_never_looks_at_the_erasure_log_directory(self):
        args, env = self.erasure_option(str(self.root / "gone"))
        code, out, err, calls = self.run_script([*self.down_args(), *args], extra=env)
        self.assertEqual(code, 0, out + err)
        self.assertEqual([c["argv"] for c in calls], [self.compose("down", "--remove-orphans")])


# --------------------------------------------------------------------------- Linux and macOS

SHELL_SCRIPTS = {"run_linux.sh": "python3", "run_mac.sh": "python3"}


class ShellScript(ScriptCase):
    script = ""

    def command(self, args):
        return ["sh", str(self.server / self.script), *args]

    def mount_args(self, packs, config, data):
        return [packs, config, data]

    def down_args(self):
        return ["down"]

    def once_args(self, after=None, accept=False):
        return [*(["--after-restore", after] if after is not None else []), *(["--accept-pack-change"] if accept else [])]

    def test_a_restore_alone_serves_nobody(self):
        """In a container of its own that publishes nothing and is removed when it ends; none is left, none started after."""
        since = "2026-12-20T03:00:00Z"
        for code in (0, 2):
            with self.subTest(code):
                got, out, err, calls = self.run_script(["--restore-only", *self.once_args(after=since), *self.start_args()],
                                                       image="present", run=code)
                self.assertEqual([c["command"] for c in calls if c["argv"][0] == "compose"], [["run"]])
                one = calls[-1]
                self.assertEqual(one["argv"], ["compose", "-f", str(self.server / "compose.yaml"), "-f",
                                               str(self.server / "compose.options.yaml"), "--env-file",
                                               str(self.server / "compose.env"), "run", "--rm", "-T", "seed-server"])
                self.assertEqual(one["env"]["SEED_SERVER_OPTIONS"], f"--after-restore {since} --restore-only")
                self.assertNotIn("token", out)
                self.assertEqual(got, 1 if code else 0)
                self.assertIn("give the same command again" if code else "the restore is done, and nobody was served", err if code else out)
        got, out, err, calls = self.run_script(["--restore-only", *self.start_args()])
        self.assertEqual((got, calls), (2, []))
        self.assertIn("nothing was started", err)

    def protect_args(self, args):
        return ["--protect-data", *args]

    def id_options(self, uid=None, gid=None):
        return [], {k: v for k, v in (("SEED_UID", uid), ("SEED_GID", gid)) if v is not None}

    def open_up(self, path):
        path.chmod(0o755)

    def exposure(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def alias(self, target):
        link = self.root / "alias"
        link.symlink_to(target, target_is_directory=True)
        return link

    def tampered(self, outside):
        secrets = self.dirs["data"] / "secrets"
        token = secrets / "token"
        file, directory = "is not a file of its own", "is not a directory of its own"
        return {
            "the token replaced by a FIFO": ([("remove", token), ("fifo", token)], file),
            "the token replaced by a link to a file elsewhere":
                ([("remove", token), ("link", outside / "token", token)], file),
            "the token replaced by a link to a file beside it":
                ([("write", secrets / "real"), ("remove", token), ("link", "real", token)], file),
            "the token replaced by a link to a FIFO elsewhere":
                ([("fifo", outside / "fifo"), ("remove", token), ("link", outside / "fifo", token)], file),
            "the token replaced by a directory": ([("remove", token), ("mkdir", token)], file),
            "the secrets directory replaced by a link to a directory elsewhere":
                ([("remove", secrets), ("link", outside, secrets)], directory),
            "the secrets directory replaced by a file": ([("remove", secrets), ("write", secrets)], directory),
        }

    def protect_baseline(self):
        self.dirs["data"].chmod(0o700)

    def erasure_option(self, path):
        return [], {"SEED_ERASURE": path}

    def make_private(self, path):
        path.chmod(0o700)

    def mounted(self, path):
        return os.path.realpath(path)

    def test_an_erasure_file_with_an_allow_acl_is_never_repaired(self):
        kind = self.acls()
        erasure = self.erasure_dir()
        log = erasure / "erasure.log.generation"
        log.touch(mode=0o600)
        self.give_acl(kind, log)
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True)
        self.assertEqual((code, calls), (2, []), err)
        self.assertTrue(self.has_acl(kind, log))

    def test_erasure_root_is_checked_again_after_the_build(self):
        erasure = self.erasure_dir()
        code, out, err, calls = self.start_with_erasure(str(erasure), open_erasure=True)
        self.assertEqual(code, 2, err)
        self.assertEqual([c["argv"][0] for c in calls], ["image", "build"])
        self.make_private(erasure)
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)

    def test_private_setgid_erasure_archive(self):
        erasure = self.erasure_dir()
        erasure.chmod(0o2700)
        archive = erasure / "archive"
        archive.mkdir(mode=0o700)
        archive.chmod(0o2700)
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)
        archive.chmod(0o2710)
        self.assertEqual(self.start_with_erasure(str(erasure), protect=True)[0], 2)

    def test_private_erasure_archive(self):
        erasure = self.erasure_dir()
        archive = erasure / "archive"
        archive.mkdir(mode=0o700)
        log = archive / "old"
        log.touch(mode=0o600)
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)
        log.chmod(0o644)
        self.assertEqual(self.start_with_erasure(str(erasure), protect=True)[0], 2)
        log.chmod(0o600)
        archive.chmod(0o750)
        self.assertEqual(self.start_with_erasure(str(erasure), protect=True)[0], 2)

    def test_erasure_files_must_be_private_and_have_one_name(self):
        erasure = self.erasure_dir()
        for name, mode in (("erasure.log", 0o640), (".generation", 0o602)):
            log = erasure / name
            log.touch()
            log.chmod(mode)
            with self.subTest(name=name):
                code, out, err, calls = self.start_with_erasure(str(erasure), protect=True)
                self.assertEqual((code, calls), (2, []), err)
                self.assertEqual(stat.S_IMODE(log.stat().st_mode), mode)
            log.chmod(0o600)
        os.link(log, self.root / "another")
        code, out, err, calls = self.start_with_erasure(str(erasure))
        self.assertEqual((code, calls), (2, []), err)
        (self.root / "another").unlink()
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)

    def test_erasure_ancestors_must_not_allow_replacement(self):
        parent = self.root / "shared"
        parent.mkdir()
        erasure = self.erasure_dir(parent / "here")
        parent.chmod(0o777)
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True)
        self.assertEqual((code, calls), (2, []), err)
        parent.chmod(0o1777)
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)

    def test_a_link_to_an_erasure_log_directory_mounts_the_directory_it_leads_to(self):
        erasure = self.erasure_dir()
        alias = self.alias(erasure)
        code, out, err, calls = self.start_with_erasure(str(alias), image="present")
        up = self.check_started(code, out, err, calls, built=False, erasure=True)
        self.assertEqual(up["env"]["SEED_ERASURE"], os.path.realpath(erasure))

    def test_an_erasure_log_directory_others_can_enter_or_read_names_the_chmod_that_fixes_it(self):
        erasure = self.erasure_dir()
        fix = f"chmod 700 '{os.path.realpath(erasure)}'"
        for mode in (0o755, 0o750, 0o705, 0o701):
            with self.subTest(mode=oct(mode)):
                erasure.chmod(mode)
                code, out, err, calls = self.start_with_erasure(str(erasure))
                self.assertEqual(code, 2, out + err)
                self.assertIn("  " + fix + "\n", err)
                self.assertEqual(calls, [])
                self.assertEqual(stat.S_IMODE(erasure.stat().st_mode), mode)
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True, image="present")
        self.check_started(code, out, err, calls, built=False, erasure=True)
        self.assertEqual(stat.S_IMODE(erasure.stat().st_mode), 0o700)
        self.assertIn(f"made {os.path.realpath(erasure)} yours alone: {fix}", out)

    def test_an_erasure_log_directory_owned_by_another_user_starts_nothing(self):
        """The server writes the erasure log as the container's user: a directory that user does not own is refused
        with the chown that fixes it, before anything is changed (--protect-data never changes an owner)."""
        erasure = self.erasure_dir()
        other = str(os.getuid() + 1 if os.getuid() < 2147483647 else 1)
        self.dirs["data"].chmod(0o755)                                  # what --protect-data would change
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True,
                                                        extra={"SEED_UID": other, "SEED_GID": str(os.getgid() or 1)})
        self.assertEqual(code, 2, out + err)
        self.assertIn(f"is owned by user {os.getuid()}, not by the user the container runs as ({other})", err)
        self.assertIn(f"  chown {other}:", err)
        self.assertEqual(calls, [])
        self.assertEqual(self.mode(), 0o755)                            # refused before anything was changed

    def test_a_control_character_in_the_erasure_log_directory_starts_nothing(self):
        self.erasure_dir()
        for given in (str(self.root / "erasure") + "\n", str(self.root / "era\tsure")):
            with self.subTest(given=given):
                code, out, err, calls = self.start_with_erasure(given)
                self.assertEqual(code, 2, out + err)
                self.assertIn("erasure: the path holds a control character", err)
                self.assertNotIn(given, err)
                self.assertEqual(calls, [])


    def mode(self) -> int:
        return stat.S_IMODE(self.dirs["data"].stat().st_mode)

    def test_it_starts_as_you_with_the_resolved_directories(self):
        code, out, err, calls = self.run_script(self.start_args())
        up = self.check_started(code, out, err, calls)
        for key in ("packs", "config", "data"):
            self.assertEqual(up["env"][f"SEED_{key.upper()}"], os.path.realpath(self.dirs[key]))
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), (str(os.getuid()), str(os.getgid())))

    def test_a_data_directory_others_can_enter_or_read_starts_nothing(self):
        fix = f"chmod 700 '{os.path.realpath(self.dirs['data'])}'"
        for mode in (0o755, 0o750, 0o705, 0o701, 0o710, 0o720, 0o702):
            with self.subTest(mode=oct(mode)):
                self.dirs["data"].chmod(mode)
                code, out, err, calls = self.run_script(self.start_args())
                self.assertEqual(code, 2)
                self.assertIn("nothing was started", err)
                self.assertIn("  " + fix + "\n", err)                  # the one command that fixes it
                self.assertEqual(calls, [])
                self.assertEqual(self.mode(), mode)                    # and nothing was changed
        self.dirs["data"].chmod(0o700)
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)

    #: label -> (what a stand-in `ls -ld` says of the data directory, DIR for its path; its exit code; private)
    MODES = {
        "ls fails": ("", 2, False),
        "ls says nothing": ("", 0, False),
        "a mode ls could not read": ("d????????? ? ? ? ?            ? DIR", 0, False),
        "no mode at all": ("total 0", 0, False),
        "a mode cut short": ("drwx-----", 0, False),
        "a file's mode": ("-rwx------ 1 u g 0 Dec 15 00:00 DIR", 0, False),
        "others may read": ("drwx---r-- 2 u g 40 Dec 15 00:00 DIR", 0, False),
        "the group may enter": ("drwx--s--- 2 u g 40 Dec 15 00:00 DIR", 0, False),
        "others may enter": ("drwx-----t 2 u g 40 Dec 15 00:00 DIR", 0, False),
        "private": ("drwx------ 2 u g 40 Dec 15 00:00 DIR", 0, True),
        "set-group-ID alone": ("drwx--S--- 2 u g 40 Dec 15 00:00 DIR", 0, True),
        "sticky alone": ("drwx-----T 2 u g 40 Dec 15 00:00 DIR", 0, True),
        "an access control list mark after it": ("drwx------+ 2 u g 40 Dec 15 00:00 DIR", 0, True),
        "an extended attribute mark after it": ("drwx------@ 2 u g 40 Dec 15 00:00 DIR", 0, True),
    }

    def test_a_mode_that_is_not_seen_to_be_private_counts_as_open(self):
        """The data directory is taken for yours alone only when `ls -ld` shows a private mode (no letter for its group
        or others but S or T, which let no one in); anything else counts as open to others: an ls that fails or says
        nothing, a mode it could not read, anything that is no directory's mode. Refused, and with --protect-data made
        private by chmod 700 and then required to show a private mode. The data directory here is private: only what
        ls says of it differs."""
        data = os.path.realpath(self.dirs["data"])
        for label, (said, status, private) in self.MODES.items():
            line = said.replace("DIR", data)
            self.stand_in("ls", f'if [ "$1" = -ld ] && {{ [ "$2" = "{data}" ] || [ "$2" = . ]; }}; then\n'
                                f"  printf '%s' {shlex.quote(line + chr(10) if line else '')}; exit {status}\nfi\n"
                                'exec "$REAL" "$@"')
            for protect in (False, True):
                with self.subTest(label, protect=protect):
                    args = self.protect_args(self.start_args()) if protect else self.start_args()
                    code, out, err, calls = self.run_script(args, image="present")
                    if private:
                        self.assertEqual(code, 0, out + err)
                    else:
                        self.assertEqual(code, 2, out + err)
                        self.assertIn("nothing was started", err)
                        self.assertEqual(calls, [])
                    self.assertEqual(self.mode(), 0o700)

    def test_an_overlap_is_seen_whatever_grep_and_head_answer(self):
        """Whether the mounts overlap is judged by the script itself from what stat says of each directory: a grep or a
        head that fails (here, stand-ins that say nothing and exit 2) never lets an overlap go unseen."""
        for name in ("grep", "head"):
            self.stand_in(name, "exit 2")
        packs, config, data = self.dirs["packs"], self.dirs["config"], self.dirs["data"]
        (packs / "data").mkdir(mode=0o700)
        (data / "config").mkdir()
        for (p, c, d), other in (((packs, config, packs / "data"), "packs"), ((packs, data / "config", data), "config"),
                                 ((packs, config, packs), "packs")):
            with self.subTest(data=str(d), other=other):
                code, out, err, calls = self.run_script(self.mount_args(str(p), str(c), str(d)))
                self.assertEqual(code, 2, out + err)
                self.assertIn(f"the {other} directory", err)
                self.assertIn("overlap: the writable mount may neither lie inside a read-only one nor hold one", err)
                self.assertEqual(calls, [])

    def test_protect_data_closes_it_then_starts(self):
        self.dirs["data"].chmod(0o755)
        code, out, err, calls = self.run_script(["--protect-data", *self.start_args()])
        self.check_started(code, out, err, calls)
        self.assertEqual(self.mode(), 0o700)
        self.assertIn("made " + os.path.realpath(self.dirs["data"]) + " yours alone: chmod 700", out)

    def stand_in(self, name: str, body: str) -> None:
        """A stand-in for the command `name`, first on PATH: a shell script whose body runs the real one as "$REAL"."""
        real = shutil.which(name)
        script = self.state / name
        script.write_text(f'#!/bin/sh\nREAL={real}\n{body}\n', encoding="utf-8")
        script.chmod(0o755)
        self.addCleanup(lambda: script.unlink(missing_ok=True))

    def test_protect_data_changes_the_directory_that_was_looked_at_or_nothing(self):
        """--protect-data changes the data directory that was looked at, by itself (the working directory of the
        change, its device and inode checked), never by its name again: a link or another directory put in its place
        meanwhile (here, by a chmod that swaps it before it runs) is neither changed nor started, and is reported."""
        data = self.dirs["data"]
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        before = self.root / "data-before"
        swap = f'[ -e "{before}" ] || {{ mv "{data}" "{before}" && '
        cases = {        # label -> (the command whose stand-in swaps it, its body, the mode the original then has)
            "a link to another directory, while it is changed":
                ("chmod", swap + f'ln -s "{elsewhere}" "{data}"; }}\nexec "$REAL" "$@"', 0o700),
            "another directory, while it is changed":
                ("chmod", swap + f'mkdir "{data}" && "$REAL" 755 "{data}"; }}\nexec "$REAL" "$@"', 0o700),
            "another directory, before it is changed":     # the last look at its mode, then the swap
                ("ls", f'"$REAL" "$@"; status=$?\nif [ "$2" = "{os.path.realpath(data)}" ]; then '
                       + swap + f'mkdir "{data}" && chmod 755 "{data}"; }}; fi\nexit $status', 0o755),
        }
        for label, (command, body, original) in cases.items():
            with self.subTest(label):
                data.chmod(0o755)
                elsewhere.chmod(0o755)
                self.stand_in(command, body)
                try:
                    code, out, err, calls = self.run_script(self.protect_args(self.start_args()))
                    self.assertEqual(code, 2, out + err)
                    self.assertIn("changed while it was being made yours alone", err)
                    self.assertIn("nothing was started", err)
                    self.assertEqual(calls, [])
                    self.assertEqual(stat.S_IMODE(elsewhere.stat().st_mode), 0o755)      # nothing else was changed
                    self.assertEqual(stat.S_IMODE(before.stat().st_mode), original)     # only what was looked at
                    if not data.is_symlink():
                        self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o755)      # not what took its place
                finally:
                    (self.state / command).unlink()
                    if before.exists():
                        if data.is_symlink():
                            data.unlink()
                        elif data.exists():
                            shutil.rmtree(data)
                        before.rename(data)
        data.chmod(0o755)
        self.stand_in("chmod", 'exec "$REAL" "$@"')                                # the control: nothing swapped
        code, out, err, calls = self.run_script(self.protect_args(self.start_args()), image="present")
        self.assertEqual(code, 0, out + err)
        self.assertEqual(self.mode(), 0o700)

    def test_a_token_or_secrets_swapped_while_it_is_read_is_never_read(self):
        """The token is read from the secrets directory that was looked at (its device and inode checked once the read
        runs in it) through one open file whose device and inode are those of the token that was looked at: a link put
        in place of either between the look and the read (here, by a stand-in stat right after it answered for that
        look) is never read, and nothing of what it leads to is hashed or shown."""
        outside = self.root / "outside"
        outside.mkdir()
        elsewhere = b"e" * 40
        (outside / "token").write_bytes(elsewhere)
        hidden = hashlib.sha256(elsewhere).hexdigest()[:8]
        secrets = os.path.realpath(self.dirs["data"]) + "/secrets"
        mark = self.state / "swapped"
        cases = {        # label -> (the path the look names, the swap made right after it)
            "a FIFO in place of the token": ("token", 'mv token token.was && mkfifo token'),
            "the token, once it was looked at": ("token", f'mv token token.was && ln -s "{outside}/token" token'),
            "the secrets directory, once it was looked at":
                (secrets, f'mv "{secrets}" "{secrets}.was" && ln -s "{outside}" "{secrets}"'),
        }
        for label, (looked, swap) in cases.items():
            with self.subTest(label):
                self.stand_in("stat", '"$REAL" "$@"; status=$?\nfor last; do :; done\n'
                                      'case " $* " in *" -L "*) ;; *) '
                                      f'if [ "$last" = "{looked}" ] && [ ! -e "{mark}" ]; '
                                      f'then : > "{mark}"; {swap}; fi ;; esac\nexit $status')
                try:
                    code, out, err, calls = self.run_script(self.start_args(), image="present", timeout=5)
                    self.assertTrue(mark.exists())                          # the swap was made
                    self.assertEqual(code, 1, out + err)
                    self.assertIn("changed while the token was read", err)
                    self.assertIn("nothing of it is read or shown", err)
                    self.assertNotIn("token fingerprint", out + err)
                    self.assertNotIn(hidden, out + err)
                finally:
                    if "FIFO" in label:
                        self.release(Path(secrets) / "token")
                    (self.state / "stat").unlink()
                    mark.unlink(missing_ok=True)
                    self.clear_secrets()
                    if os.path.lexists(secrets + ".was"):
                        shutil.rmtree(secrets + ".was")
        code, out, err, calls = self.run_script(self.start_args(), image="present")         # the control
        self.check_started(code, out, err, calls, built=False)

    def test_fingerprint_failures_do_not_advise_deletion(self):
        secrets = self.dirs["data"] / "secrets"
        cases = [("exit 1", "fingerprint helper failed"), ("exit 0", "fingerprint helper failed")]
        if os.geteuid() != 0:
            cases.append(('chmod 100 .; exec "$REAL" "$@"', "could not read"))
        for body, reason in cases:
            with self.subTest(body=body):
                self.clear_secrets()
                self.stand_in("python3", body)
                try:
                    code, out, err, _ = self.run_script(self.start_args(), image="present")
                finally:
                    secrets.chmod(0o700)
                self.assertEqual((secrets / "token").read_bytes(), TOKEN)
                self.assertEqual(code, 1, out + err)
                self.assertNotIn("changed while the token was read", err)
                self.assertNotIn("rm -rf", err)
                self.assertNotIn("token fingerprint", out + err)
                self.assertIn(reason, err)

    def test_the_fingerprint_is_of_the_bytes_that_were_judged(self):
        """The token is read once, and the fingerprint is of the very bytes that were judged: the file changed right
        after that read (here, by a stand-in python3 once it has done its work) never changes what is shown."""
        token = self.dirs["data"] / "secrets" / "token"
        other = b"o" * 50
        mark = self.state / "changed"
        self.stand_in("python3", '"$REAL" "$@"; status=$?\n'
                            f'if [ -e "{token}" ] && [ ! -e "{mark}" ]; then : > "{mark}"; '
                            f'printf %s "{other.decode()}" > "{token}"; fi\nexit $status')
        code, out, err, calls = self.run_script(self.start_args(), image="present")
        self.assertTrue(mark.exists())                                      # the file was changed after the read
        self.check_started(code, out, err, calls, built=False)              # the fingerprint of what was judged
        self.assertNotIn(hashlib.sha256(other).hexdigest()[:8], out + err)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can read a file its mode keeps others from")
    def test_a_token_that_is_there_but_cannot_be_read_is_not_reported_as_missing(self):
        """A token that is there but cannot be read (its mode keeps the caller out) gets its own line: it belongs to the
        container's user, to read as that user or with sudo, not that it is not there yet."""
        secrets = self.dirs["data"] / "secrets"
        secrets.mkdir(mode=0o700)
        token = secrets / "token"
        token.write_bytes(TOKEN)
        token.chmod(0o000)
        code, out, err, calls = self.run_script(self.start_args(), image="present", token=None)
        self.assertEqual(code, 0, out + err)
        self.assertIn("the token is there but belongs to the container's user; read it as that user or with sudo", err)
        self.assertNotIn("not there yet", err)
        self.assertNotIn("token fingerprint", out + err)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0,
                     "root can enter a directory its mode keeps others from")
    def test_a_secrets_directory_that_cannot_be_entered_is_not_reported_as_changed(self):
        """The token is 0600 inside a 0700 secrets directory owned by the container's user; a caller who is not that
        user cannot enter the directory (here its mode is 000 once the server is up): the token gets the line that it is there but cannot
        be read, not the line that it changed while it was read."""
        secrets = self.dirs["data"] / "secrets"
        secrets.mkdir(mode=0o700)
        try:
            code, out, err, calls = self.run_script(self.start_args(), image="present", then=[["shut", str(secrets)]])
        finally:
            secrets.chmod(0o700)
        self.assertEqual(code, 0, out + err)
        self.assertIn("the token is there but belongs to the container's user; read it as that user or with sudo", err)
        self.assertNotIn("changed while the token was read", err)
        self.assertNotIn("token fingerprint", out + err)

    # ------------------------------------------------------------------ macOS access control lists

    def acls(self) -> str:
        """Where access control lists come from: macOS's own (`chmod +a`), or, where ls has no -e (Linux), stand-ins for
        macOS's `ls -e` (the entries a state file gives a path, after the line of the real ls) and `chmod -N` (which
        empties them). run_mac.sh is the script that reads them."""
        if self.script != "run_mac.sh":
            self.skipTest("access control lists beyond the mode are macOS's")
        if sys.platform == "darwin":
            return "real"
        state = self.state / "acls.json"
        state.write_text("{}", encoding="utf-8")
        helper = self.state / "acl_standin.py"
        helper.write_text(ACL_STANDIN, encoding="utf-8")
        for name in ("ls", "chmod"):
            self.stand_in(name, f'exec "{sys.executable}" -B "{helper}" {name} "$REAL" "{state}" "$@"')
        return "emulated"

    def give_acl(self, kind: str, path: Path, rule: str = "allow") -> None:
        """An entry that lets everyone read what `path` holds (or, with rule "deny", one that keeps everyone from
        deleting it, as a home folder's own folders have)."""
        rights = ("delete" if rule == "deny" else "list,search,readattr" if path.is_dir() else "read,readattr")
        if kind == "real":
            subprocess.run(["chmod", "+a", f"everyone {rule} {rights}", str(path)], check=True)
            return
        state = self.state / "acls.json"
        acls = json.loads(state.read_text(encoding="utf-8"))
        acls.setdefault(os.path.realpath(path), []).append(f" {len(acls.get(os.path.realpath(path), []))}: "
                                                          f"group:everyone {rule} {rights}")
        state.write_text(json.dumps(acls), encoding="utf-8")

    def has_acl(self, kind: str, path: Path) -> bool:
        if kind == "real":
            return len(subprocess.run(["ls", "-lde", str(path)], capture_output=True, check=True).stdout.splitlines()) > 1
        return bool(json.loads((self.state / "acls.json").read_text(encoding="utf-8")).get(os.path.realpath(path)))

    def clear_acl(self, kind: str, path: Path) -> None:
        if kind == "real":
            subprocess.run(["chmod", "-N", str(path)], check=True)
            return
        state = self.state / "acls.json"
        acls = json.loads(state.read_text(encoding="utf-8"))
        acls.pop(os.path.realpath(path), None)
        state.write_text(json.dumps(acls), encoding="utf-8")

    def test_an_access_control_list_on_the_data_directory_is_refused_or_removed(self):
        """On macOS an access control list can let others in whatever the mode says, and the mode does not show it: a
        data directory with one is refused with the command that removes it and makes the mode 700, and
        --protect-data runs that command (on the directory that was looked at) and starts. A list of deny entries
        alone lets no one in: started as it is."""
        kind = self.acls()
        data = self.dirs["data"]
        self.give_acl(kind, data, "deny")
        code, out, err, _ = self.run_script(self.start_args(), image="present")
        self.assertEqual(code, 0, out + err)
        self.assertTrue(self.has_acl(kind, data))                                  # left as it was
        self.give_acl(kind, data)
        fix = f"chmod -N '{os.path.realpath(data)}' && chmod 700 '{os.path.realpath(data)}'"
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual(code, 2, out + err)
        self.assertIn("has an access control list", err)
        self.assertIn("  " + fix + "\n", err)
        self.assertEqual(calls, [])
        self.assertTrue(self.has_acl(kind, data))                                  # nothing was changed
        code, out, err, calls = self.run_script(self.protect_args(self.start_args()), image="present")
        self.assertEqual(code, 0, out + err)
        self.assertIn("made " + os.path.realpath(data) + " yours alone: " + fix, out)
        self.assertFalse(self.has_acl(kind, data))
        self.assertEqual(self.mode(), 0o700)

    def test_an_access_control_list_that_cannot_be_judged_counts_as_one(self):
        """run_mac.sh reads the entries of an access control list from what `ls -le` says by itself: a sed or a grep
        that fails (stand-ins that say nothing and exit 2) never lets an allow entry go unseen, and an `ls -le` that
        fails or shows nothing at all counts as a list that lets others in."""
        kind = self.acls()
        data = os.path.realpath(self.dirs["data"])
        before = self.state / "ls-before"               # what answers every other ls call: the ACL stand-in, or ls
        if (self.state / "ls").exists():
            (self.state / "ls").rename(before)
        else:
            before.symlink_to(shutil.which("ls"))
        cases = {"sed and grep fail, an allow entry": (None, True), "ls -le shows nothing": ("exit 0", False),
                 "ls -le fails": ("exit 1", False)}
        for label, (says, entry) in cases.items():
            with self.subTest(label):
                if entry:
                    self.give_acl(kind, self.dirs["data"])
                    for name in ("sed", "grep"):
                        self.stand_in(name, "exit 2")
                body = (f'if [ "$1" = -lde ] && [ "$2" = "{data}" ]; then {says}; fi\n' if says else "")
                self.stand_in("ls", body + f'exec "{before}" "$@"')
                try:
                    code, out, err, calls = self.run_script(self.start_args())
                    self.assertEqual(code, 2, out + err)
                    self.assertIn("has an access control list", err)
                    self.assertEqual(calls, [])
                finally:
                    for name in ("sed", "grep"):
                        (self.state / name).unlink(missing_ok=True)
                    if entry:
                        self.clear_acl(kind, self.dirs["data"])

    def test_a_secrets_directory_or_token_with_an_access_control_list_is_never_repaired(self):
        """A secrets directory or token that an access control list may open to others is refused with the command
        that deletes the secrets directory, --protect-data included, and nothing is changed: the token may be known to
        others already."""
        kind = self.acls()
        secrets = self.dirs["data"] / "secrets"
        secrets.mkdir(mode=0o700)
        token = secrets / "token"
        token.write_bytes(TOKEN)
        token.chmod(0o600)
        for path in (secrets, token):
            for protect in (False, True):
                with self.subTest(path=path.name, protect=protect):
                    self.give_acl(kind, path)
                    args = self.protect_args(self.start_args()) if protect else self.start_args()
                    code, out, err, calls = self.run_script(args)
                    self.assertEqual(code, 2, out + err)
                    self.assertIn(f"{os.path.realpath(path)} has an access control list", err)
                    self.assertIn(f"\n  rm -rf '{os.path.realpath(path)}'\n", err)    # (the token alone, or the directory)
                    self.assertEqual(calls, [])
                    self.assertTrue(self.has_acl(kind, path))                       # never repaired
                    self.assertEqual(token.read_bytes(), TOKEN)
                    self.clear_acl(kind, path)

    def test_nothing_in_the_secrets_directory_may_have_an_access_control_list(self):
        """Not the token alone: a file that was moved in keeps the list it had, whatever the directory's is. Each one is named
        with what to do about it, the token's word that the rest is not exposed is said only when that is so, and a link's own
        list is asked, never what it leads to."""
        kind = self.acls()
        secrets = self.dirs["data"] / "secrets"
        (secrets / "personas").mkdir(parents=True, mode=0o700)
        secrets.chmod(0o700)
        names = ("token", "play_key", "discord_client_secret", "discord_bot_token", "persona of ours.md", ".hidden", "..odd", "personas/persona.md")
        for name in names:
            (secrets / name).write_bytes(TOKEN)
            (secrets / name).chmod(0o600)
        real = os.path.realpath(secrets)
        outside = self.root / "outside"
        outside.write_bytes(TOKEN)
        (secrets / "link").symlink_to(outside)
        self.give_acl(kind, outside)
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)       # (what a link leads to is no matter here)
        rest = "the rest of the secrets directory"
        for name in (*names[1:], "personas"):
            for args in (self.start_args(), self.protect_args(self.start_args())):
                with self.subTest(name=name, args=args[:1]):
                    self.give_acl(kind, secrets / name)
                    code, out, err, calls = self.run_script(args)
                    self.assertEqual((code, calls), (2, []), out + err)
                    self.assertIn(f"{real}/{name} has an access control list", err)
                    self.assertIn(f"\n  rm -rf '{real}/{name}'\n", err)
                    self.assertEqual(err.count("  rm -rf "), 1)
                    self.assertIn("rotated at Discord first", err)
                    self.assertNotIn(rest, err)
                    self.assertTrue(self.has_acl(kind, secrets / name))
                    self.clear_acl(kind, secrets / name)
        for name in ("token", "play_key", "discord_bot_token"):
            self.give_acl(kind, secrets / name)
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual((code, calls), (2, []), out + err)
        for name in ("token", "play_key", "discord_bot_token"):
            self.assertIn(f"\n  rm -rf '{real}/{name}'\n", err)
        self.assertNotIn(rest, err)
        for name in ("token", "play_key", "discord_bot_token"):
            self.clear_acl(kind, secrets / name)
        (secrets / "a\nb").write_bytes(b"")
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual((code, calls), (2, []), out + err)
        self.assertIn("whose name holds a control character", err)

    def paste(self, command, extra=None):
        return subprocess.run(["sh", "-c", command], env=self.environment(extra), cwd=str(self.root), capture_output=True, timeout=60)

    def test_the_command_that_deletes_something_deletes_that_alone(self):
        """Whatever it is named: read by the shell it is pasted into, `$old` in the secrets directory is not the directory."""
        kind = self.acls()
        secrets = self.dirs["data"] / "secrets"
        (secrets / "personas").mkdir(parents=True, mode=0o700)
        secrets.chmod(0o700)
        for name in ("token", "play_key", "personas/ours.md"):
            (secrets / name).write_bytes(TOKEN)
        kept = self.tree(secrets)
        for name in (*self.AWKWARD, "back\\tslash\\c", '"', "*", "personas/$old"):
            with self.subTest(name):
                (secrets / name).write_bytes(TOKEN)
                self.give_acl(kind, secrets / name)
                code, out, err, calls = self.run_script(self.start_args())
                self.assertEqual((code, calls), (2, []), out + err)
                [command] = re.findall(r"^  (rm .*)$", err, re.M)
                self.paste(command)
                self.assertEqual(self.tree(secrets), kept)
                if kind != "real":                                    # (a real one went with the file)
                    self.clear_acl(kind, secrets / name)

    def test_the_command_that_makes_a_directory_yours_alone_is_of_that_directory(self):
        for name in (*self.AWKWARD, "back\\tslash\\c"):
            with self.subTest(name):
                data = self.root / "odd" / name
                (data / "secrets" / "token").mkdir(parents=True)          # (no file: it is refused with a command as well)
                (data / "secrets").chmod(0o700)
                data.chmod(0o755)
                for tool, stays in (("rm", ["secrets"]), ("chmod", ["secrets"])):
                    code, out, err, calls = self.run_script(self.mount_args(str(self.dirs["packs"]), str(self.dirs["config"]), str(data)))
                    self.assertEqual((code, calls), (2, []), out + err)
                    [command] = re.findall(rf"^  ({tool} .*)$", err, re.M)
                    self.paste(command)
                    self.assertEqual(self.tree(data), stays)
                self.assertEqual(stat.S_IMODE(data.stat().st_mode), 0o700)
                data.chmod(0o755)
                code, out, err, calls = self.run_script(self.protect_args(self.mount_args(
                    str(self.dirs["packs"]), str(self.dirs["config"]), str(data))), image="present")
                self.assertEqual(code, 0, out + err)
                self.assertIn(f"made {os.path.realpath(data)} yours alone: {command}\n", out)        # (as it is, no letter of it changed)

    @unittest.skipIf(hasattr(os, "geteuid") and os.geteuid() == 0, "root can list a directory its mode keeps others from")
    def test_what_cannot_be_listed_is_not_taken_for_empty(self):
        """Who may read what it holds is not known: nothing is started, and the directory is named. (An empty one is fine.)"""
        secrets = self.dirs["data"] / "secrets"
        inner = secrets / "personas" / "old"
        inner.mkdir(parents=True)
        secrets.chmod(0o700)
        (inner / "persona.md").write_bytes(TOKEN)
        (secrets / "empty").mkdir()
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)
        for place in (inner, secrets):
            for mode in (0o111, 0o100, 0o400, 0o000):
                for args in (self.start_args(), self.protect_args(self.start_args())):
                    with self.subTest(place=place.name, mode=oct(mode), args=args[:1]):
                        place.chmod(mode)
                        try:
                            code, out, err, calls = self.run_script(args)
                        finally:
                            place.chmod(0o700)
                        self.assertEqual((code, calls), (2, []), out + err)
                        self.assertIn(f"what {os.path.realpath(place)} holds cannot be listed", err)
                        self.assertIn("nothing was started", err)
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)

    def test_a_control_character_in_a_mount_path_starts_nothing(self):
        """A mount source, or a component of what it resolves to (a link followed), that holds a control character
        (U+0000 to U+001F, or U+007F) is refused: the shell would drop a trailing line feed and resolve the directory to
        another one, and none of them can be shown as it is (an escape could rewrite what the terminal shows). Refused
        without showing the path, nothing changed, nothing started."""
        packs, config = self.dirs["packs"], self.dirs["config"]

        def directory(*names: str) -> Path:
            path = self.root.joinpath(*names)
            path.mkdir(parents=True)
            path.chmod(0o700)
            return path
        trailing = directory("data\n")
        real = directory("real\n")
        (self.root / "alias").symlink_to(real, target_is_directory=True)
        tabbed = directory("tab\tbed")
        (self.root / "alias-tab").symlink_to(tabbed, target_is_directory=True)
        cases = {
            "a data directory whose name ends with a line feed": (packs, config, trailing),
            "a carriage return in the name": (packs, config, directory("carriage\rreturn")),
            "a line feed in a directory above the data directory": (packs, config, directory("mid\ndir", "data")),
            "a pack directory whose name ends with a line feed": (trailing, config, self.dirs["data"]),
            "a link to a directory whose name ends with a line feed": (packs, config, self.root / "alias"),
            "a missing directory named with a line break": (packs, config, self.root / "missing\n"),
            "a tab in the name": (packs, config, tabbed),
            "an escape in the name": (packs, config, directory("esc\x1b[2Jape")),
            "U+0001 at the start of the name": (packs, config, directory("\x01data")),
            "U+001F at the end of the name": (packs, config, directory("data\x1f")),
            "U+007F in the name": (packs, config, directory("de\x7flete")),
            "an escape in a directory above the config directory": (packs, directory("up\x1bper", "config"),
                                                                     self.dirs["data"]),
            "a link to a directory whose name holds a tab": (packs, config, self.root / "alias-tab"),
        }
        for label, mounts in cases.items():
            with self.subTest(label):
                code, out, err, calls = self.run_script(self.protect_args(self.mount_args(*map(str, mounts))))
                self.assertEqual(code, 2, out + err)
                self.assertIn("control character", err)
                self.assertIn("nothing was started", err)
                self.assertIsNone(re.search(r"[\x00-\x09\x0b-\x1f\x7f]", out + err))      # shown as nothing
                self.assertEqual(calls, [])
                self.assertEqual(self.mode(), 0o700)

    def test_a_quote_in_the_data_path_is_quoted_in_the_fix(self):
        odd = self.root / "it's data"
        odd.mkdir(mode=0o755)
        odd.chmod(0o755)
        code, _, err, calls = self.run_script([str(self.dirs["packs"]), str(self.dirs["config"]), str(odd)])
        self.assertEqual(code, 2)
        self.assertIn("chmod 700 '" + os.path.realpath(odd).replace("'", "'\\''") + "'", err)
        self.assertEqual(calls, [])

    def test_the_container_never_runs_as_root(self):
        fake_id = self.state / "id"                     # first on PATH: you are root
        fake_id.write_text("#!/bin/sh\necho 0\n", encoding="utf-8")
        fake_id.chmod(0o755)
        code, _, err, calls = self.run_script(self.start_args())
        self.assertEqual(code, 2)
        self.assertIn("you are root, and the container never runs as root: set SEED_UID and SEED_GID", err)
        self.assertEqual(calls, [])
        code, out, err, calls = self.run_script(self.start_args(), extra={"SEED_UID": "1234", "SEED_GID": "2345"})
        up = self.check_started(code, out, err, calls)
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), ("1234", "2345"))
        for extra in ({"SEED_UID": "1234"}, {"SEED_UID": "0", "SEED_GID": "2345"}):     # root's group, or root itself
            with self.subTest(extra=extra):
                code, _, err, calls = self.run_script(self.start_args(), extra=extra)
                self.assertEqual(code, 2)
                self.assertIn("must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root)", err)
                self.assertEqual(calls, [])
        fake_id.unlink()
        for extra in ({"SEED_UID": "0"}, {"SEED_GID": "0"}, {"SEED_UID": "x1"}, {"SEED_UID": "00"}):
            with self.subTest(extra=extra):
                code, _, err, calls = self.run_script(self.start_args(), extra=extra)
                self.assertEqual(code, 2)
                self.assertIn("must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root)", err)
                self.assertEqual(calls, [])

    @unittest.skipUnless(sys.platform.startswith("linux") and shutil.which("unshare") and shutil.which("mount"),
                         "a bind mount in a user namespace is Linux's")
    def test_an_overlap_through_another_mount_is_seen_by_identity(self):
        """Mounts are compared by what they are (device and inode of each directory and of every one above it), never
        by how they are spelled: a data directory reached through another mount of the packs (made in a user namespace
        of this test's own) is still inside them, and the data directory is still the packs' too."""
        if subprocess.run(["unshare", "--user", "--map-root-user", "--mount", "true"], capture_output=True).returncode:
            self.skipTest("unprivileged user namespaces are not available here")
        packs, config, data = self.dirs["packs"], self.dirs["config"], self.dirs["data"]
        (packs / "inner").mkdir(mode=0o700)
        (packs / "inner").chmod(0o700)
        alias = self.root / "alias"
        alias.mkdir()
        cases = [("data inside packs, through another mount of packs", packs, alias, (packs, config, alias / "inner"),
                  "packs"),
                 ("data is packs, through another mount of it", packs, alias, (packs, config, alias), "packs"),
                 ("packs hold data, through another mount of their parent", self.root, alias, (alias, config, data),
                  "packs")]
        for label, source, mount, (p, c, d), other in cases:
            with self.subTest(label):
                self.plan()
                log = self.state / "calls.jsonl"
                if log.exists():
                    log.unlink()
                done = subprocess.run(["unshare", "--user", "--map-root-user", "--mount", "sh", "-c",
                                       'mount --bind "$1" "$2" && shift 2 && exec "$@"', "sh", str(source), str(mount),
                                       *self.command(self.mount_args(str(p), str(c), str(d)))],
                                      capture_output=True, timeout=300, cwd=str(self.root),
                                      env=self.environment({"SEED_UID": "1000", "SEED_GID": "1000"}))
                err = done.stderr.decode("utf-8", "replace")
                self.assertEqual(done.returncode, 2, err)
                self.assertIn(f"the {other} directory", err)
                self.assertIn("overlap: the writable mount may neither lie inside a read-only one nor hold one", err)
                self.assertEqual(calls_of(self.state), [])

    def test_the_bundle_is_the_one_beside_the_script_whatever_cdpath_says(self):
        """The script takes its bundle (compose.yaml, compose.env, the Dockerfile) from where it is itself: a CDPATH in
        the environment, which would send the relative cd that finds it elsewhere and print where it went, changes
        nothing, whether it names a decoy bundle of the same name, the bundle's own directory, or both."""
        server = self.bundle()
        decoy = self.root / "decoy" / "server"
        decoy.mkdir(parents=True)
        for name in BUNDLE:
            shutil.copy2(SERVER / name, decoy / name)
        for label, cdpath in (("a decoy bundle", str(decoy.parent)), ("the bundle's own directory", str(server.parent)),
                              ("both", f"{decoy.parent}:{server.parent}")):
            with self.subTest(label):
                code, out, err, calls = self.run_script([], extra={"CDPATH": cdpath}, cwd=server.parent,
                                                        command=["sh", f"server/{self.script}", *self.start_args()])
                self.check_started(code, out, err, calls)
                self.assertEqual(calls[1]["argv"][:3], ["build", "-f", str(server / "Dockerfile")])
                self.assertNotIn(str(decoy), out + err)

    #: label -> what is put at DATA/secrets ("secrets") or at DATA/secrets/token ("token") before the start
    NOT_ITSELF = {
        "the secrets directory is a link to a directory elsewhere": ("secrets", "link"),
        "the secrets directory is a link that leads nowhere": ("secrets", "dangling"),
        "the secrets directory is a file": ("secrets", "file"),
        "the token is a link to a file elsewhere": ("token", "link"),
        "the token is a link to a file beside it": ("token", "beside"),
        "the token is a FIFO": ("token", "fifo"),
        "the token is a directory": ("token", "directory"),
    }

    def put_in_place(self, where: str, what: str, outside: Path) -> None:
        """Put `what` at DATA/secrets or DATA/secrets/token (the secrets directory itself made private when it is not
        the one replaced); `outside` is a directory elsewhere holding a token-shaped file named token."""
        secrets = self.dirs["data"] / "secrets"
        if where == "token":
            secrets.mkdir(mode=0o700)
            secrets.chmod(0o700)
        place = secrets if where == "secrets" else secrets / "token"
        if what == "link":
            place.symlink_to(outside if where == "secrets" else outside / "token")
        elif what == "dangling":
            place.symlink_to(self.root / "nowhere")
        elif what == "file":
            place.write_bytes(TOKEN)
        elif what == "beside":
            (secrets / "real").write_bytes(TOKEN)
            place.symlink_to("real")
        elif what == "fifo":
            os.mkfifo(place)
        elif what == "directory":
            place.mkdir()

    def test_a_secrets_directory_or_token_that_is_not_itself_is_refused_before_anything_is_looked_at(self):
        """Before the start, the secrets directory and its token are looked at as themselves: one that is a link (to
        anywhere), or that is no directory, no regular file (a FIFO, a directory), is refused with the command that
        deletes the secrets directory, --protect-data included, before any access control list is looked at (what a
        link leads to is never judged: here it has a list that lets everyone read it) and before anything is changed
        or started. A FIFO is never opened."""
        kind = self.acls() if self.script == "run_mac.sh" else None
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "token").write_bytes(b"t" * 40)
        if kind:
            self.give_acl(kind, outside)
            self.give_acl(kind, outside / "token")
        secrets = os.path.realpath(self.dirs["data"]) + "/secrets"
        for label, (where, what) in self.NOT_ITSELF.items():
            for protect in (False, True):
                with self.subTest(label, protect=protect):
                    self.open_up(self.dirs["data"])
                    self.put_in_place(where, what, outside)
                    try:
                        args = self.protect_args(self.start_args()) if protect else self.start_args()
                        code, out, err, calls = self.run_script(args, timeout=60, token="")    # the stand-in
                        self.assertEqual(code, 2, out + err)                                  # writes none
                        self.assertIn("nothing was started", err)
                        target = secrets if where == "secrets" else secrets + "/token"
                        self.assertIn(f"\n  rm -rf '{target}'\n", err)
                        self.assertIn("rotate the Discord client secret and bot token at Discord" if where == "secrets"
                                      else "the rest of the secrets directory (play_key, the Discord secrets, the "
                                           "support persona) is not exposed and stays", err)
                        self.assertNotIn("access control list", err)
                        self.assertEqual(calls, [])
                        self.assertEqual(self.mode(), 0o755)                         # nothing was changed
                        self.assertEqual((outside / "token").read_bytes(), b"t" * 40)
                        if kind:
                            self.assertTrue(self.has_acl(kind, outside))
                    finally:
                        self.clear_secrets()
        self.protect_baseline()
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)

    def test_usage_errors(self):
        for args in (["--protect-data", "down"], ["--bogus", "a", "b", "c"], ["a", "b", "c", "d"]):
            with self.subTest(args=args):
                code, _, err, calls = self.run_script(args)
                self.assertEqual(code, 2)
                self.assertIn("usage:", err)
                self.assertEqual(calls, [])


def shell_case(name: str, tool: str):
    reason = ("the shell scripts are for Linux and macOS" if WINDOWS
              else None if shutil.which(tool) and shutil.which("sh") else f"{tool} is not installed here")
    case = type(f"RunScript_{name.replace('.', '_')}", (ShellScript,), {"script": name})
    return unittest.skip(reason)(case) if reason else case


for _name, _tool in SHELL_SCRIPTS.items():
    globals()[f"RunScript_{_name.replace('.', '_')}"] = shell_case(_name, _tool)


# --------------------------------------------------------------------------- Windows

EVERYONE, USERS, AUTHENTICATED = "S-1-1-0", "S-1-5-32-545", "S-1-5-11"
SYSTEM, ADMINISTRATORS = "S-1-5-18", "S-1-5-32-544"
OWNER_RIGHTS = "S-1-3-4"           # newer Pythons write it on a directory they make private (with SYSTEM, Administrators)


def current_sid() -> str:
    out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, check=True).stdout
    return out.decode("mbcs").strip().split(",")[-1].strip('"')


def icacls(*args: str) -> None:
    subprocess.run(["icacls", *args], capture_output=True, check=True)


def short_path(path: Path) -> str | None:
    """The 8.3 form of `path`, or None when the volume makes no short names."""
    import ctypes
    buffer = ctypes.create_unicode_buffer(32768)
    if not ctypes.windll.kernel32.GetShortPathNameW(str(path), buffer, 32768):
        return None
    return buffer.value


def readers(path: Path) -> set[str]:
    """The SIDs of the Allow entries of `path`'s access list."""
    literal = re.sub("(['‘-‛])", r"\1\1", str(path))         # (each of them is a quote to PowerShell)
    script = (f"(Get-Acl -LiteralPath '{literal}').GetAccessRules($true, $true, "
              "[System.Security.Principal.SecurityIdentifier]) | Where-Object { $_.AccessControlType -eq 'Allow' } | "
              "ForEach-Object { $_.IdentityReference.Value }")
    out = subprocess.run(["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", script], capture_output=True,
                         check=True).stdout
    return set(out.decode("mbcs").split())


class PowerShellScript(ScriptCase):
    shell = ""

    def command(self, args):
        return [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File",
                str(self.server / "run_windows.ps1"), *args]

    def mount_args(self, packs, config, data):
        return ["-Packs", packs, "-Config", config, "-Data", data]

    def down_args(self):
        return ["-Down"]

    def once_args(self, after=None, accept=False):
        return [*(["-AfterRestore", after] if after is not None else []), *(["-AcceptPackChange"] if accept else [])]

    def protect_args(self, args):
        return [*args, "-ProtectData"]

    def id_options(self, uid=None, gid=None):
        return [*(["-Uid", uid] if uid is not None else []), *(["-Gid", gid] if gid is not None else [])], {}

    def open_up(self, path):
        icacls(str(path), "/grant", f"*{EVERYONE}:(OI)(CI)R")

    def exposure(self, path):
        return readers(path)

    def alias(self, target):
        link = self.root / "alias"                      # a junction: made without any privilege
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=True)
        return link

    def tampered(self, outside):
        secrets = self.dirs["data"] / "secrets"
        token = secrets / "token"
        file = "is not a file of its own"
        cases = {
            "the secrets directory replaced by a junction to a directory elsewhere":
                ([("remove", secrets), ("junction", outside, secrets)], file),
            "the token replaced by a junction to a directory elsewhere":
                ([("remove", token), ("junction", outside, token)], file),
            "the token replaced by a directory": ([("remove", token), ("mkdir", token)], file),
        }
        probe = self.root / "probe-link"
        try:
            os.symlink(outside / "token", probe)
        except OSError:
            return cases                            # a link needs the symbolic link privilege, which is not held here
        probe.unlink()
        cases["the token replaced by a link to a file elsewhere"] = (
            [("remove", token), ("link", outside / "token", token)], file)
        cases["the secrets directory replaced by a link to a directory elsewhere"] = (
            [("remove", secrets), ("link", outside, secrets)], file)
        return cases

    def protect_baseline(self):
        """data/ yours alone, whatever it inherited or was given before (explicit entries of the test's readers too)."""
        self.me = current_sid()
        icacls(str(self.dirs["data"]), "/inheritance:r", "/remove:g", f"*{EVERYONE}", f"*{USERS}", f"*{AUTHENTICATED}",
               f"*{OWNER_RIGHTS}", "/grant:r", f"*{self.me}:(OI)(CI)F", f"*{SYSTEM}:(OI)(CI)F", f"*{ADMINISTRATORS}:(OI)(CI)F")
        self.assertEqual(readers(self.dirs["data"]), {self.me, SYSTEM, ADMINISTRATORS})

    def fix(self, *explicit: str) -> str:
        """The one command the script prints: the spec'd icacls line, plus /remove:g for readers with explicit entries."""
        removals = (" /remove:g " + " ".join(f"'*{sid}'" for sid in explicit)) if explicit else ""
        return (f"icacls '{self.dirs['data']}' /inheritance:r{removals} /grant:r '*{self.me}:(OI)(CI)F' "
                f"'*{SYSTEM}:(OI)(CI)F' '*{ADMINISTRATORS}:(OI)(CI)F'")

    def shared_data(self) -> Path:
        """data/ in a directory that lets Everyone read what it holds: data/ inherits that entry, as a folder made in an
        open place does (the case seen on Docker Desktop)."""
        shared = self.root / "shared"
        shared.mkdir()
        icacls(str(shared), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        self.dirs["data"] = shared / "data"
        self.dirs["data"].mkdir()
        return self.dirs["data"]

    def erasure_option(self, path):
        return ["-Erasure", path], {}

    def make_private(self, path):
        icacls(str(path), "/inheritance:r", "/remove:g", f"*{EVERYONE}", f"*{USERS}", f"*{AUTHENTICATED}",
               f"*{OWNER_RIGHTS}", "/grant:r", f"*{self.me}:(OI)(CI)F", f"*{SYSTEM}:(OI)(CI)F", f"*{ADMINISTRATORS}:(OI)(CI)F")

    def mounted(self, path):
        return self.docker_path(path)

    def test_owner_rights_are_the_trusted_owners(self):
        erasure = self.erasure_dir()
        icacls(str(erasure), "/grant", f"*{OWNER_RIGHTS}:(OI)(CI)F")
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)

    def test_erasure_ancestors_must_not_allow_replacement(self):
        parent = self.root / "shared"
        parent.mkdir()
        erasure = self.erasure_dir(parent / "here")
        icacls(str(parent), "/grant", f"*{EVERYONE}:(DC)")
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True)
        self.assertEqual((code, calls), (2, []), err)

    def test_a_junction_as_the_erasure_log_directory_is_refused(self):
        """As for Data: a junction (or a link) given as the erasure log's directory is refused before its access list
        is looked at or changed (-ProtectData included)."""
        erasure = self.erasure_dir()
        alias = self.alias(erasure)
        code, out, err, calls = self.start_with_erasure(str(alias), protect=True)
        self.assertEqual(code, 2, out + err)
        self.assertIn("is a junction or a link (a reparse point)", err)
        self.assertIn("erasure log's directory", err)
        self.assertEqual(calls, [])

    @staticmethod
    def docker_path(path: Path) -> str:
        full = os.path.realpath(path)         # the final path: links, junctions and 8.3 names resolved
        return "/" + full[0].lower() + "/" + full[3:].replace("\\", "/")

    def test_it_starts_with_the_directories_as_docker_desktop_shares_them(self):
        code, out, err, calls = self.run_script(self.start_args())
        up = self.check_started(code, out, err, calls)
        for key in ("packs", "config", "data"):
            self.assertEqual(up["env"][f"SEED_{key.upper()}"], self.docker_path(self.dirs[key]))

    def test_each_mount_is_the_final_path_of_the_directory_that_was_checked(self):
        """Each mount is handed to compose as the final path of the directory that was checked (links, junctions, 8.3
        names and the trailing dots and spaces Windows drops all resolved), never as it was given: a directory literally
        named with a trailing dot, beside the one Windows reads for that name, is never what is mounted. A final path
        that holds a name ending with a dot or a space, which Windows and Docker Desktop read differently, is refused."""
        packs, config, data = (self.dirs[k] for k in ("packs", "config", "data"))
        literal = "\\\\?\\" + str(self.root / "data.")             # only \\?\ reaches it: Windows drops the dot
        os.mkdir(literal)
        self.addCleanup(shutil.rmtree, literal, True)
        icacls(literal, "/grant", f"*{EVERYONE}:(OI)(CI)R")         # were it looked at, the start would stop
        alias = self.alias(packs)                                       # a junction to packs
        cases = {"as given": (packs, config, str(data)),
                 "a trailing dot": (packs, config, str(data) + "."),
                 "a trailing space": (packs, config, str(data) + " "),
                 "a dot and a space": (packs, config, str(data) + ". ."),
                 "forward slashes": (packs, config, str(data).replace("\\", "/")),
                 "packs through a junction": (alias, config, str(data))}
        short = short_path(data)
        if short and short.lower() != str(data).lower():
            cases["an 8.3 name"] = (packs, config, short)
        for label, (p, c, d) in cases.items():
            with self.subTest(label):
                code, out, err, calls = self.run_script(self.mount_args(str(p), str(c), d), image="present")
                self.assertEqual(code, 0, out + err)
                env = calls[-3]["env"]
                self.assertEqual([env["SEED_PACKS"], env["SEED_CONFIG"], env["SEED_DATA"]],
                                 [self.docker_path(x) for x in (packs, config, data)])
        weird = "\\\\?\\" + str(self.root / "weird.")
        os.mkdir(weird)
        os.mkdir(weird + "\\data")
        self.addCleanup(shutil.rmtree, weird, True)
        link = self.root / "weird-link"
        try:
            os.symlink(weird, link, target_is_directory=True)
        except OSError:
            with self.subTest("a link to a name ending with a dot"):
                self.skipTest("a directory link cannot be made here (it needs the symbolic link privilege)")
            return
        for label, args in (("packs through a link to a name ending with a dot", (str(link), str(config), str(data))),
                            ("data below such a link", (str(packs), str(config), str(link / "data")))):
            with self.subTest(label):
                code, out, err, calls = self.run_script(self.mount_args(*args), image="present")
                self.assertEqual(code, 2, out + err)
                self.assertIn("holds a name that ends with a dot or a space", err)
                self.assertIn("nothing was started", err)
                self.assertEqual(calls, [])

    def test_a_data_directory_others_can_read_starts_nothing(self):
        for sid in (USERS, AUTHENTICATED, EVERYONE):                    # an entry of the directory's own
            with self.subTest(sid=sid):
                self.protect_baseline()
                icacls(str(self.dirs["data"]), "/grant", f"*{sid}:(OI)(CI)R")
                self.refused(sid, self.fix(sid))
        self.shared_data()                                               # an inherited one: the spec'd line as it is
        self.refused(EVERYONE, self.fix())

    def refused(self, sid: str, fix: str):
        before = readers(self.dirs["data"])
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual(code, 2, out + err)
        self.assertIn("nothing was started", err)
        self.assertIn(f"({sid})", err)
        self.assertIn("\n  " + fix + "\n", err.replace("\r\n", "\n"))   # the one command that fixes it
        self.assertEqual(calls, [])
        self.assertEqual(readers(self.dirs["data"]), before)           # and nothing was changed

    def test_protect_data_makes_it_yours_alone_then_starts(self):
        data = self.shared_data()                                        # Everyone, inherited
        inside = data / "old-note.txt"
        inside.write_text("x", encoding="ascii")
        icacls(str(data), "/grant", f"*{USERS}:(OI)(CI)RX")              # Users, the directory's own
        self.assertTrue({EVERYONE, USERS} <= readers(inside))
        code, out, err, calls = self.run_script([*self.start_args(), "-ProtectData"])
        self.check_started(code, out, err, calls)
        self.assertIn("made " + str(data) + " yours alone: " + self.fix(USERS), out)
        self.assertEqual(readers(self.dirs["data"]), {self.me, SYSTEM, ADMINISTRATORS})
        self.assertFalse(readers(inside) & {EVERYONE, USERS, AUTHENTICATED})   # what it held before follows
        self.assertFalse(readers(self.dirs["data"] / "secrets" / "token") & {EVERYONE, USERS, AUTHENTICATED})

    def test_a_data_directory_others_can_change_starts_nothing(self):
        """An entry that lets others write, delete or re-permission what Data holds is refused as a reading one is."""
        for sid, rights in ((USERS, "(OI)(CI)W"), (AUTHENTICATED, "(OI)(CI)(DC)"), (EVERYONE, "(WDAC)")):
            with self.subTest(sid=sid, rights=rights):
                self.protect_baseline()
                icacls(str(self.dirs["data"]), "/grant", f"*{sid}:{rights}")
                self.refused(sid, self.fix(sid))

    def test_a_secrets_directory_or_token_others_can_use_is_never_repaired(self):
        """Data is yours alone, but the secrets directory or the token in it is not (an entry of its own, or its
        inheritance off). Whatever is there, -ProtectData included, it is refused with the command that deletes the
        secrets directory, and nothing is changed: fixing the list now would not make the token secret again."""
        secrets = self.dirs["data"] / "secrets"
        secrets.mkdir()
        token = secrets / "token"
        token.write_bytes(TOKEN)
        for path, change, sid in ((secrets, ["/grant", f"*{EVERYONE}:(OI)(CI)R"], EVERYONE),
                                  (token, ["/grant", f"*{USERS}:W"], USERS),
                                  (token, ["/inheritance:d", "/grant", f"*{AUTHENTICATED}:M"], AUTHENTICATED)):
            for protect in (False, True):
                with self.subTest(path=path.name, change=change, protect=protect):
                    icacls(str(path), *change)
                    try:
                        before = (readers(secrets), readers(token))
                        args = self.protect_args(self.start_args()) if protect else self.start_args()
                        code, out, err, calls = self.run_script(args)
                        self.assertEqual(code, 2, out + err)
                        self.assertIn(f"{path} lets others read or change it", err)
                        self.assertIn(f"({sid})", err)
                        self.assertIn("may be known to them already", err)
                        self.assertIn((f"\n  Remove-Item -LiteralPath '{secrets}' -Recurse -Force\n" if path == secrets
                                       else f"\n  Remove-Item -LiteralPath '{token}' -Force\n"),
                                      err.replace("\r\n", "\n"))
                        self.assertIn("rotate the Discord client secret and bot token at Discord" if path == secrets
                                      else "the rest of the secrets directory (play_key, the Discord secrets, the "
                                           "support persona) is not exposed and stays", err)
                        self.assertNotIn("icacls", err)                                  # nothing to fix: delete it
                        self.assertEqual(calls, [])
                        self.assertEqual((readers(secrets), readers(token)), before)     # nothing was changed
                        self.assertEqual(token.read_bytes(), TOKEN)
                    finally:
                        icacls(str(path), "/reset")
        token.unlink()
        for protect in (False, True):
            with self.subTest(path="secrets, no token", protect=protect):
                icacls(str(secrets), "/grant", f"*{EVERYONE}:(OI)(CI)R")
                before = readers(secrets)
                args = self.protect_args(self.start_args()) if protect else self.start_args()
                code, out, err, calls = self.run_script(args)
                self.assertEqual(code, 2, out + err)
                self.assertIn(f"{secrets} lets others read or change it", err)
                self.assertIn(f"({EVERYONE})", err)
                self.assertIn("and the token would be made there", err)
                self.assertIn(f"\n  Remove-Item -LiteralPath '{secrets}' -Recurse -Force\n", err.replace("\r\n", "\n"))
                self.assertNotIn("icacls", err)
                self.assertEqual(calls, [])
                self.assertEqual(readers(secrets), before)
                icacls(str(secrets), "/reset")
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)

    def moved_in(self, target: Path, content: bytes) -> None:
        """`target`, made in a directory Everyone may read and moved to its place: it keeps the access list it had there, in a
        directory that is nobody else's."""
        shared = self.root / "downloads"
        if not shared.exists():
            shared.mkdir()
            icacls(str(shared), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        (shared / target.name).write_bytes(content)
        os.replace(shared / target.name, target)
        self.assertIn(EVERYONE, readers(target))

    def test_nothing_in_the_secrets_directory_may_be_anothers_to_read(self):
        """Not the token alone: Windows opens a file somebody may read whoever may enter the directory above it. Each one is
        named with the command that deletes it, -ProtectData included, and that the rest is not exposed is said only when it
        is not; once they are gone it starts."""
        secrets = self.dirs["data"] / "secrets"
        (secrets / "personas").mkdir(parents=True)
        (secrets / "token").write_bytes(TOKEN)
        held = [secrets / name for name in ("play_key", "discord_client_secret", "discord_bot_token", "personas/persona [1].md")]
        for path in held:
            self.moved_in(path, TOKEN)
            for args in (self.start_args(), self.protect_args(self.start_args())):
                with self.subTest(path=path.name, args=args[-1]):
                    code, out, err, calls = self.run_script(args)
                    self.assertEqual((code, calls), (2, []), out + err)
                    self.assertIn(f"{path} lets others read or change it", err)
                    self.assertIn(f"\n  Remove-Item -LiteralPath '{path}' -Force\n", err.replace("\r\n", "\n"))
                    self.assertIn("rotated at Discord first", err)
                    self.assertNotIn("is not exposed and stays", err)
                    self.assertIn(EVERYONE, readers(path))                       # never repaired
            path.unlink()
        for path in (secrets / "token", secrets / "play_key"):
            path.unlink(missing_ok=True)
            self.moved_in(path, TOKEN)
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual((code, calls), (2, []), out + err)
        for path in (secrets / "token", secrets / "play_key"):
            self.assertIn(f"\n  Remove-Item -LiteralPath '{path}' -Force\n", err.replace("\r\n", "\n"))
            path.unlink()
        self.assertNotIn("is not exposed and stays", err)
        for path in held:
            path.write_bytes(TOKEN)                                              # (made here, it is yours alone)
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)

    def paste(self, command, extra=None):
        return subprocess.run([self.shell, "-NoProfile", "-NonInteractive", "-Command", command], env=self.environment(extra),
                              cwd=str(self.root), capture_output=True, timeout=120)

    def test_the_command_that_deletes_something_deletes_that_alone(self):
        """Whatever it is named: in double quotes `$old` in the secrets directory would be read as the directory itself."""
        secrets = self.dirs["data"] / "secrets"
        (secrets / "personas").mkdir(parents=True)
        for name in ("token", "play_key", "personas/ours.md"):
            (secrets / name).write_bytes(TOKEN)
        kept = self.tree(secrets)
        for name in (*self.AWKWARD, "personas/$old"):
            with self.subTest(name):
                self.moved_in(secrets / name, TOKEN)
                code, out, err, calls = self.run_script(self.start_args())
                self.assertEqual((code, calls), (2, []), out + err)
                [command] = re.findall(r"^  (Remove-Item .*)$", err.replace("\r\n", "\n"), re.M)
                self.paste(command)
                self.assertEqual(self.tree(secrets), kept)
        outside = self.root / "outside"
        outside.mkdir()
        (outside / "theirs").write_bytes(b"x")
        link = secrets / "$old & it's"
        import _winapi
        _winapi.CreateJunction(str(outside), str(link))
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual((code, calls), (2, []), out + err)
        self.paste(re.search(r"\(in PowerShell: (\[System\.IO\.Directory\]::Delete\(.*?'\))\), which leaves", err).group(1))
        self.assertEqual((self.tree(secrets), self.tree(outside)), (kept, ["theirs"]))

    def test_the_command_that_makes_something_yours_alone_is_of_that_alone(self):
        erasure = self.erasure_dir()
        private = {self.me, SYSTEM, ADMINISTRATORS}
        owner = {"S-1-3-4"}                                 # OWNER RIGHTS (a directory of Python's has it): some icacls keep it
        for name in self.AWKWARD:
            with self.subTest(name):
                log = erasure / name
                self.moved_in(log, b"")
                before = readers(erasure)
                code, out, err, calls = self.start_with_erasure(str(erasure))
                self.assertEqual((code, calls), (2, []), out + err)
                [command] = re.findall(r"^  (icacls .*)$", err.replace("\r\n", "\n"), re.M)
                self.paste(command)
                self.assertEqual((readers(log) - owner, readers(erasure)), (private, before))
                log.unlink()
        self.dirs["data"] = self.root / "$old it's"
        self.dirs["data"].mkdir()
        self.open_up(self.dirs["data"])
        code, out, err, calls = self.run_script(self.start_args())
        self.assertEqual((code, calls), (2, []), out + err)
        [command] = re.findall(r"^  (icacls .*)$", err.replace("\r\n", "\n"), re.M)
        self.paste(command)
        self.assertEqual(readers(self.dirs["data"]) - owner, private)

    def test_a_junction_in_the_secrets_or_beside_the_erasure_log_is_refused(self):
        outside = self.root / "outside"
        outside.mkdir()
        secrets, erasure = self.dirs["data"] / "secrets", self.erasure_dir()
        secrets.mkdir()
        for link in (secrets / "personas", erasure / "old"):
            with self.subTest(link.name):
                subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(outside)], capture_output=True, check=True)
                code, out, err, calls = self.start_with_erasure(str(erasure), protect=True)
                self.assertEqual((code, calls), (2, []), out + err)
                self.assertIn(f"{link} is a junction or a link (a reparse point)", err)
                os.rmdir(link)

    def test_what_is_in_the_erasure_logs_directory_is_nobody_elses_either(self):
        """A log that was moved in keeps its access list: it is refused with the command that fixes it, which -ProtectData does
        not run, for it is to be looked at first. What a directory that is repaired had handed on goes with the repair."""
        erasure = self.erasure_dir()
        log = erasure / "erasures.jsonl"
        self.moved_in(log, b"")
        fix = f"icacls '{log}' /inheritance:r /grant:r '*{self.me}:F' '*{SYSTEM}:F' '*{ADMINISTRATORS}:F'"
        for protect in (False, True):
            with self.subTest(protect=protect):
                code, out, err, calls = self.start_with_erasure(str(erasure), protect=protect)
                self.assertEqual((code, calls), (2, []), out + err)
                self.assertIn(f"{log} lets others read or change it", err)
                self.assertIn(f"\n  {fix}\n", err.replace("\r\n", "\n"))
                self.assertIn(EVERYONE, readers(log))
        icacls(str(log), "/inheritance:r", "/grant:r", f"*{self.me}:F", f"*{SYSTEM}:F", f"*{ADMINISTRATORS}:F")      # (what it says)
        self.assertEqual(readers(log), {self.me, SYSTEM, ADMINISTRATORS})
        self.assertEqual(self.start_with_erasure(str(erasure), image="present")[0], 0)
        log.unlink()
        icacls(str(erasure), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        log.write_bytes(b"")
        self.assertIn(EVERYONE, readers(log))
        code, out, err, calls = self.start_with_erasure(str(erasure), protect=True, image="present")
        self.assertEqual(code, 0, out + err)
        self.assertNotIn(EVERYONE, readers(log))

    def test_protect_data_does_not_repair_an_exposed_secrets_directory(self):
        """-ProtectData repairs the data directory only: a secrets directory with an entry of its own is refused with
        the command that deletes it, and the data directory is left as it was."""
        data = self.shared_data()                                        # Everyone, inherited
        secrets = data / "secrets"
        secrets.mkdir()
        icacls(str(secrets), "/grant", f"*{USERS}:(OI)(CI)M")            # an entry of its own
        before = (readers(data), readers(secrets))
        code, out, err, calls = self.run_script([*self.start_args(), "-ProtectData"])
        self.assertEqual(code, 2, out + err)
        self.assertIn(f"{secrets} lets others read or change it", err)
        self.assertIn(f"\n  Remove-Item -LiteralPath '{secrets}' -Recurse -Force\n", err.replace("\r\n", "\n"))
        self.assertNotIn("icacls", err)
        self.assertEqual(calls, [])
        self.assertEqual((readers(data), readers(secrets)), before)
        self.assertFalse((secrets / "token").exists())

    def test_a_junction_on_the_way_to_the_token_is_refused_before_anything_is_looked_at(self):
        """A secrets directory that is a junction could send the look at an access list, or -ProtectData's repair,
        anywhere: it is refused first, and what it leads to is neither read nor changed."""
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        (elsewhere / "token").write_bytes(TOKEN)
        icacls(str(elsewhere), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        before = (readers(elsewhere), readers(elsewhere / "token"))
        subprocess.run(["cmd", "/c", "mklink", "/J", str(self.dirs["data"] / "secrets"), str(elsewhere)],
                       capture_output=True, check=True)
        for args in (self.start_args(), self.protect_args(self.start_args())):
            with self.subTest(args=args):
                code, out, err, calls = self.run_script(args)
                self.assertEqual(code, 2, out + err)
                self.assertIn("is a junction or a link (a reparse point)", err)
                self.assertEqual(calls, [])
                self.assertEqual((readers(elsewhere), readers(elsewhere / "token")), before)

    def test_a_junction_as_the_data_directory_is_refused_before_anything_is_looked_at(self):
        """A data directory that is itself a junction could send the look at an access list, or -ProtectData's repair,
        anywhere: it is refused with the other reparse points, and what it leads to is neither read nor changed."""
        elsewhere = self.root / "elsewhere"
        elsewhere.mkdir()
        icacls(str(elsewhere), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        before = readers(elsewhere)
        junction = self.root / "data-junction"
        subprocess.run(["cmd", "/c", "mklink", "/J", str(junction), str(elsewhere)],
                       capture_output=True, check=True)
        args = self.mount_args(str(self.dirs["packs"]), str(self.dirs["config"]), str(junction))
        for args in (args, self.protect_args(args)):
            with self.subTest(args=args):
                code, out, err, calls = self.run_script(args)
                self.assertEqual(code, 2, out + err)
                self.assertIn("is a junction or a link (a reparse point)", err)
                self.assertIn("nothing was started", err)
                self.assertEqual(calls, [])
                self.assertEqual(readers(elsewhere), before)

    def write_icacls(self, script: str) -> Path:
        path = self.state / "icacls.cmd"
        path.write_text(script.replace(str(self.root), "%SEED_STANDIN_ROOT%"), encoding="ascii")
        return path

    def test_a_data_directory_replaced_while_it_is_repaired_is_refused_and_reported(self):
        """-ProtectData verifies the data directory's volume serial number and file id before and after the icacls
        call: a directory put in its place meanwhile (here, by an icacls that swaps it before answering) is refused and
        reported, and nothing is started."""
        data = self.dirs["data"]
        icacls(str(data), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        replacement = self.root / "replacement"
        replacement.mkdir()
        saved = self.root / "data-before"
        fake = self.write_icacls(f'@echo off\r\nmove /Y "{data}" "{saved}" >nul\r\n'
                                 f'move /Y "{replacement}" "{data}" >nul\r\nexit /b 0\r\n')
        try:
            code, out, err, calls = self.run_script([*self.start_args(), "-ProtectData"])
        finally:
            fake.unlink()
        self.assertEqual(code, 2, out + err)
        self.assertIn("changed while its access list was being repaired", err)
        self.assertIn("nothing was started", err)
        self.assertEqual(calls, [])

    #: the cmdlets a test stands in for, and the module of each
    CMDLETS = {"Get-Acl": "Microsoft.PowerShell.Security", "Resolve-Path": "Microsoft.PowerShell.Management"}

    def with_stand_in(self, args: list[str], cmdlet: str, path: Path, after: int, action: str) -> list[str]:
        """The command that runs the script with a stand-in for `cmdlet` (a global function, which comes before a
        cmdlet of that name): it answers as the cmdlet does, and once it has answered for `path` for the `after`-th
        time it runs `action`, PowerShell that changes `path` between two steps of the script."""
        quote = lambda text: "'" + str(text).replace("'", "''") + "'"
        prelude = ("$global:SeedReads = 0\n"
                   f"function global:{cmdlet} {{ param([string]$LiteralPath)\n"
                   f"  $answer = {self.CMDLETS[cmdlet]}\\{cmdlet} -LiteralPath $LiteralPath\n"
                   f"  if ($LiteralPath -eq {quote(path)}) {{ $global:SeedReads++;"
                   f" if ($global:SeedReads -eq {after}) {{ {action} }} }}\n"
                   "  return $answer }\n")
        words = " ".join(a if re.fullmatch(r"-[A-Za-z]+", a) else quote(a) for a in args)
        return [self.shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-Command",
                f"{prelude}& {quote(self.server / 'run_windows.ps1')} {words}\nexit $LASTEXITCODE"]

    def test_protect_data_repairs_only_the_directory_that_was_looked_at(self):
        """The data directory's identity (volume serial number and file id, of the directory itself: a junction is not
        followed) is read before anything about it is looked at and must be the one compared with the other mounts;
        -ProtectData requires it again right before and after the icacls call, and looks at the owner once more right
        before it. Another directory put in its place once it was compared or once its access list was read, an owner
        given to someone else meanwhile, and a junction put in its place while it is repaired are each refused and
        reported, and nothing is started."""
        data = self.dirs["data"]
        saved = self.root / "data-saved"
        quote = lambda text: "'" + str(text).replace("'", "''") + "'"
        icacls_exe = os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32", "icacls.exe")
        swap = (f"[System.IO.Directory]::Move({quote(data)}, {quote(saved)});"
                f" [void][System.IO.Directory]::CreateDirectory({quote(data)})")
        owner = f"& {quote(icacls_exe)} {quote(data)} /setowner '*{USERS}' | Out-Null"
        repair = (f'"%SystemRoot%\\System32\\icacls.exe" "{saved}" /inheritance:r /grant:r "*{self.me}:(OI)(CI)F" "*{SYSTEM}:(OI)(CI)F" '
                  f'"*{ADMINISTRATORS}:(OI)(CI)F" >nul')
        junction = (f'@echo off\r\nmove /Y "{data}" "{saved}" >nul\r\nmklink /J "{data}" "{saved}" >nul\r\n'
                    f'{repair}\r\nexit /b 0\r\n')
        cases = {        # label -> (a cmdlet's stand-in and what it does, or None; the stand-in icacls, or None; the report)
            "another directory, once it was compared with the other mounts":
                (("Resolve-Path", swap), None, "changed after it was compared with the other mounts"),
            "another directory, once its access list was read": (("Get-Acl", swap), None, "changed after it was looked at"),
            "another owner, once its access list was read": (("Get-Acl", owner), None, "is owned by"),
            "a junction to it, while it is repaired": (None, junction, "changed while its access list was being repaired"),
        }
        probe = self.root / "probe"
        probe.mkdir()
        can_give = not subprocess.run(["icacls", str(probe), "/setowner", f"*{USERS}"], capture_output=True).returncode
        for label, (stand_in, fake, reported) in cases.items():
            with self.subTest(label):
                if stand_in and stand_in[1] == owner and not can_give:
                    self.skipTest("this account may not give a directory to another owner")
                icacls(str(data), "/grant", f"*{EVERYONE}:(OI)(CI)R")
                args = [*self.start_args(), "-ProtectData"]
                if fake:
                    self.write_icacls(fake)
                try:
                    command = self.with_stand_in(args, stand_in[0], data, 2, stand_in[1]) if stand_in else None
                    code, out, err, calls = self.run_script(args, command=command)
                    self.assertEqual(code, 2, out + err)
                    self.assertIn(reported, err)
                    self.assertIn("nothing was started", err)
                    self.assertEqual(calls, [])
                finally:
                    (self.state / "icacls.cmd").unlink(missing_ok=True)
                    if stand_in and stand_in[1] == owner:
                        subprocess.run(["icacls", str(data), "/setowner", f"*{self.me}"], capture_output=True)
                    if saved.exists():
                        # What stands there has the entries of the test's own directory, which newer Pythons open to its owner alone
                        # (OWNER RIGHTS): one who is no administrator may need an entry of their own to take it away.
                        subprocess.run(["icacls", str(data), "/grant", f"*{self.me}:(OI)(CI)F"], capture_output=True)
                        try:
                            os.rmdir(data)          # what was put in its place: empty, or a junction (not followed)
                        except OSError:
                            shutil.rmtree(data)
                        saved.rename(data)
                    shutil.rmtree(data / "secrets", ignore_errors=True)       # a token a start that went on left
                    self.protect_baseline()

    def test_an_owner_other_than_you_system_or_administrators_is_refused(self):
        secrets = self.dirs["data"] / "secrets"
        secrets.mkdir()
        if subprocess.run(["icacls", str(secrets), "/setowner", f"*{USERS}"], capture_output=True).returncode:
            self.skipTest("this account may not give a directory to another owner")
        try:
            code, out, err, calls = self.run_script(self.protect_args(self.start_args()))
            self.assertEqual(code, 2, out + err)
            self.assertIn(f"{secrets} is owned by", err)
            self.assertIn(f"({USERS})", err)
            self.assertIn("delete the secrets directory", err)
            self.assertIn(f"Remove-Item -LiteralPath '{secrets}' -Recurse -Force", err)
            self.assertEqual(calls, [])
        finally:
            subprocess.run(["icacls", str(secrets), "/setowner", f"*{self.me}"], capture_output=True)

    def test_inherited_uid_and_gid_are_dropped_and_root_is_refused(self):
        code, out, err, calls = self.run_script(self.start_args(), extra={"SEED_UID": "0", "SEED_GID": "0"})
        up = self.check_started(code, out, err, calls)
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), ("10001", "10001"))   # the image's user, said
        code, out, err, calls = self.run_script(self.start_args(), image="present",
                                                extra={"SEED_UID": "99999999999", "SEED_GID": "x"})
        up = self.check_started(code, out, err, calls, built=False)               # dropped, whatever they hold
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), ("10001", "10001"))
        code, out, err, calls = self.run_script([*self.start_args(), "-Uid", "1000", "-Gid", "1001"],
                                                extra={"SEED_UID": "0"}, image="present")
        up = self.check_started(code, out, err, calls, built=False)
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), ("1000", "1001"))
        for args in (["-Uid", "0"], ["-Gid", "0"], ["-Uid", "x1"], ["-Uid", "007"], ["-Uid", "1000\n"], ["-Gid", "1001\n"]):
            with self.subTest(args=args):
                code, _, err, calls = self.run_script([*self.start_args(), *args])
                self.assertEqual(code, 2)
                self.assertIn("must be a number from 1 to 2147483647 (ASCII digits, no leading zero; 0 is root)", err)
                self.assertEqual(calls, [])

    def test_a_control_character_in_a_mount_path_starts_nothing(self):
        """A mount source that holds a control character (U+0000 to U+001F, or U+007F), as given or in the final path
        of the directory it names, is refused without showing it: a line break would not survive as one path, and none
        can be shown as it is. NTFS takes U+007F in a name but none of U+0001 to U+001F, so a junction given as the pack
        root (which may be one) to a directory named with U+007F is what puts one in the final path alone (a junction to
        one named with another is tried, and skipped where the volume refuses that name)."""
        import _winapi
        packs, data = str(self.dirs["packs"]), str(self.dirs["data"])
        cases = {f"U+{ord(c):04X} after the data path": (packs, data + c) for c in "\n\r\t\x01\x1b\x1f\x7f"}
        named = self.root / "de\x7flete"
        named.mkdir()
        cases["a data directory named with U+007F"] = (packs, str(named))
        for c in "\x7f\t\x1b":
            label = f"a pack root that is a junction to a directory named with U+{ord(c):04X}"
            target = "\\\\?\\" + str(self.root / f"target{c}")
            try:
                os.mkdir(target)
            except OSError:
                with self.subTest(label):
                    self.skipTest("this volume refuses such a name (NTFS refuses U+0001 to U+001F)")
                continue
            junction = self.root / f"junction-{ord(c):02x}"
            _winapi.CreateJunction(target[4:], str(junction))
            cases[label] = (str(junction), data)
        for label, (packs_path, data_path) in cases.items():
            with self.subTest(label):
                env = {"SEED_PACKS": packs_path, "SEED_CONFIG": str(self.dirs["config"]), "SEED_DATA": data_path}
                code, out, err, calls = self.run_script([], image="present", extra=env)
                self.assertEqual(code, 2, out + err)
                self.assertIn("control character", err)
                self.assertIn("nothing was started", err)
                self.assertIsNone(re.search(r"[\x00-\x09\x0b\x0c\x0e-\x1f\x7f]", out + err))    # shown as nothing
                self.assertEqual(calls, [])

    def test_protect_data_does_not_go_with_down(self):
        code, _, err, calls = self.run_script(["-Down", "-ProtectData"])
        self.assertEqual(code, 2)
        self.assertIn("-ProtectData is for starting", err)
        self.assertEqual(calls, [])

    def test_what_docker_writes_to_stderr_comes_through_as_its_lines_without_blank_ones(self):
        expected = {"start": ["#1 [internal] load build definition from Dockerfile",
                              " Container the-seed-seed-server-1  Started"],
                    "down": [" Container the-seed-seed-server-1  Removed", " Network the-seed_default  Removed"]}
        for mode, args in (("start", self.start_args()), ("down", self.down_args())):
            with self.subTest(mode=mode):
                code, out, err, _ = self.run_script(args)
                self.assertEqual(code, 0, out + err)
                lines = err.replace("\r\n", "\n").split("\n")
                self.assertEqual(lines[-1], "")                        # what follows the last newline
                self.assertNotIn("", [line.strip() for line in lines[:-1]])
                for line in expected[mode]:
                    self.assertIn(line, lines)


def powershell_case(shell: str):
    found = shutil.which(shell) if WINDOWS else None
    reason = None if found else ("run_windows.ps1 runs on Windows" if not WINDOWS else f"{shell} is not installed here")
    case = type(f"RunWindows_{shell.split('.')[0]}", (PowerShellScript,), {"shell": shell})
    return unittest.skip(reason)(case) if reason else case


RunWindows_powershell = powershell_case("powershell.exe")      # Windows PowerShell 5.1
RunWindows_pwsh = powershell_case("pwsh")                      # PowerShell 7, when installed



# --------------------------------------------------------------------------- commands written out for someone to run

REPO = SERVER.parent
NOT_SOURCES = {"__pycache__", "node_modules", "build"}   # and hidden directories but .github (tool caches, history)
WRITTEN_COMPOSE = re.compile(r"docker compose\b[^`\n|;&]*")


def written_compose_calls(line: str) -> list[str]:
    """Each docker compose command written out in `line` that names its compose file, up to the end of its code span,
    of the line or to the next shell operator."""
    return [m.group(0).strip() for m in WRITTEN_COMPOSE.finditer(line)
            if re.search(r"\s(-f|--file)\s", m.group(0))]


def powershells() -> list[str]:
    return [found for found in map(shutil.which, ("powershell.exe" if WINDOWS else "", "pwsh")) if found]


class PastedPaths(unittest.TestCase):
    """A path in a command the run scripts print is read back as that path by the shell it is pasted into."""

    #: ... and what a window may show as something else, or as nothing: a prime (a quote, in many code pages), a full-width
    #: quote and dollar sign, letters some have not, a mark that turns the text around, a joiner, a line separator
    NAMES = (*ScriptCase.AWKWARD, "\u2032; exit 7; \u2032", "\u02bc", "\uff02\uff04\uff07", "老樂師 é", "\u202eexe.txt", "a\u200db", "a\u2028b",
             "\U0001f512", '"', "back\\slash", "")

    @unittest.skipUnless(powershells(), "no PowerShell is installed here")
    def test_powershell_reads_the_path_that_was_meant(self):
        text = (SERVER / "run_windows.ps1").read_text(encoding="utf-8")
        function = re.search(r"^function ConvertTo-Literal.*?^}$", text, re.M | re.S).group(0)
        with tempfile.TemporaryDirectory(prefix="seed-paste-") as tmp:
            script, names = Path(tmp, "paste.ps1"), Path(tmp, "names.json")
            names.write_text(json.dumps(self.NAMES), encoding="ascii")
            script.write_text("param([string]$Names, [int]$CodePage)\n$ErrorActionPreference = 'Stop'\n" + function + r"""
function Read-Back { param([string]$LiteralPath, [switch]$Recurse, [switch]$Force)
    if ($args.Count -or -not $Recurse -or -not $Force) { return "not one path" }
    return $LiteralPath }
[Console]::OutputEncoding = [System.Text.Encoding]::GetEncoding($CodePage)
$old = "expanded"
$window = [Console]::Error.Encoding
foreach ($name in (Get-Content -Raw -LiteralPath $Names | ConvertFrom-Json)) {
    $shown = $window.GetString($window.GetBytes((ConvertTo-Literal ("C:\secrets\" + $name))))     # as the window shows it
    $read = Invoke-Expression "Read-Back -LiteralPath $shown -Recurse -Force"
    [Console]::Out.WriteLine((@($read.ToCharArray() | ForEach-Object { [int]$_ }) -join ","))
}
""", encoding="utf-8")
            for shell, page in itertools.product(powershells(), (65001, 437, 1252, 950)):
                done = subprocess.run([shell, "-NoProfile", "-NonInteractive", "-ExecutionPolicy", "Bypass", "-File", str(script), str(names), str(page)],
                                      capture_output=True, timeout=120)
                lines = done.stdout.decode("ascii", "replace").split()
                self.assertEqual((done.returncode, len(lines)), (0, len(self.NAMES)), done.stderr)
                for name, line in zip(self.NAMES, lines):
                    with self.subTest(shell=Path(shell).name, code_page=page, name=ascii(name)):
                        units = ("C:\\secrets\\" + name).encode("utf-16-le")
                        self.assertEqual(line, ",".join(str(int.from_bytes(units[i:i + 2], "little")) for i in range(0, len(units), 2)))

    def test_no_path_is_put_into_a_command_but_through_the_functions_that_quote_it(self):
        text = (SERVER / "run_windows.ps1").read_text(encoding="utf-8")
        self.assertNotIn('`"', text)                       # (what double quotes in a message are written as)
        tools = r"Remove-Item -LiteralPath|takeown /F|icacls|docker compose -f|--env-file|\]::Delete\("
        bare = [line.strip() for line in text.splitlines() if not line.lstrip().startswith("#")
                and re.search(rf"(?:{tools}) *(?:'|\$(?!\((?:ConvertTo-Literal|Get-|Format-)|exposed|erasure))", line)]
        self.assertEqual([line for line in bare if "Invoke-Native" not in line], [])
        for name in ("run_linux.sh", "run_mac.sh"):
            text = (SERVER / name).read_text(encoding="utf-8")
            printed = [line.strip() for line in text.splitlines() if re.search(r"(?:echo|say|printf) .*(?:rm -rf|ch(?:mod|own)|docker compose -f)", line)]
            self.assertEqual([line for line in printed if re.search(r"(?:rm -rf|chmod(?: -N| 700)?|chown|-f|--env-file) +[\"$]", line)], [])


class WrittenCommands(unittest.TestCase):

    def test_every_written_compose_call_names_the_bundles_env_file(self):
        """The run scripts never let compose read a .env beside compose.yaml; a compose command the docs or the workflow
        write out for someone to run (to stop the server, to read its logs) names server/compose.env as well."""
        wanting = []
        for directory, dirs, files in os.walk(REPO):
            dirs[:] = sorted(d for d in dirs if d not in NOT_SOURCES and not d.endswith(".egg-info")
                             and (d == ".github" or not d.startswith(".")))
            for name in sorted(files):
                if not name.endswith((".md", ".yml", ".yaml")):
                    continue
                path = Path(directory, name)
                for number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1):
                    wanting += [f"{path.relative_to(REPO).as_posix()}:{number}: {call}" for call in
                                written_compose_calls(line) if not re.search(r"--env-file\s+\S*compose\.env\b", call)]
        self.assertEqual(wanting, [])

    def test_what_counts_as_a_written_compose_call(self):
        self.assertEqual(written_compose_calls("see `docker compose -f server/compose.yaml logs` for more"),
                         ["docker compose -f server/compose.yaml logs"])
        self.assertEqual(written_compose_calls("docker compose -f server/compose.yaml logs || true"),
                         ["docker compose -f server/compose.yaml logs"])
        self.assertEqual(written_compose_calls("a bare `docker compose down` fails; every docker compose call names it"),
                         [])


# --------------------------------------------------------------------------- what the bundle's own files say

UNPINNED_BUILD = """FROM python:3.11-slim@sha256:7032841967d07aa3353905945dc186901c89b6b319c61425f4439f677a4a8a34 AS build
RUN python -m pip wheel --no-deps --wheel-dir /wheels \\
        sdk/python/theseed-core server/seed-server \\
 && python -m pip download --only-binary=:all: --dest /wheels "pyyaml==6.0.4"
"""
HASH = re.compile(r"--hash=sha256:[0-9a-f]{64}\Z")
PINNED = re.compile(r"\A[A-Za-z0-9][A-Za-z0-9._-]*==[0-9][A-Za-z0-9.+!-]*\Z")


def unpinned_build_inputs(dockerfile: str, read) -> list[str]:
    """What the image's build would take from outside the build context without a pin: a base image without a digest, a
    download, a pip call that may reach an index without --require-hashes (install, download), one that builds in an
    isolated environment fetched from an index (wheel without --no-build-isolation) or resolves dependencies, and a
    requirements file whose entries are not each one exact version with SHA-256 hashes (PyYAML with one for each
    platform of the base image). `read(name)` gives a requirements file named in the Dockerfile."""
    problems = []
    text = re.sub(r"\\\n", " ", dockerfile)
    for line in text.splitlines():
        words = line.split()
        if words[:1] == ["FROM"] and not re.search(r"@sha256:[0-9a-f]{64}\b", line):
            problems.append(f"a base image without a digest: {line.strip()}")
        if words[:1] == ["ADD"] or re.search(r"\b(curl|wget)\b", line):
            problems.append(f"a download: {line.strip()}")
        if words[:1] != ["RUN"]:
            continue
        for command in re.split(r"&&|;", line):
            args = command.split()
            if "pip" not in args:
                continue
            verb = args[args.index("pip") + 1]
            files = [args[i + 1] for i, a in enumerate(args[:-1]) if a in ("-r", "--requirement")]
            if verb in ("install", "download") and "--no-index" not in args:
                if "--require-hashes" not in args or not files or "--no-deps" not in args:
                    problems.append(f"pip {verb} from an index without --require-hashes, -r and --no-deps")
                if verb == "install" and any(not a.startswith("-") and args[i - 1] not in ("-r", "--requirement")
                                             for i, a in enumerate(args) if i > args.index("install")):
                    problems.append("pip install names a package of an index outside its requirements file")
            if verb == "download" and any(not a.startswith("-") and args[i - 1] not in ("-r", "--requirement", "--dest",
                                                                                    "-d")
                                          for i, a in enumerate(args) if i > args.index("download")):
                problems.append("pip download names a package outside its requirements file")
            if verb == "wheel" and not {"--no-deps", "--no-build-isolation"} <= set(args):
                problems.append("pip wheel without --no-deps and --no-build-isolation (it fetches what it builds with)")
            for name in files:
                entries = re.sub(r"\\\n", " ", read(name))
                for entry in entries.splitlines():
                    entry = entry.split("#", 1)[0].split()
                    if not entry:
                        continue
                    hashes = [h for h in entry[1:] if HASH.match(h)]
                    if not PINNED.match(entry[0]) or not hashes or len(hashes) != len(entry) - 1:
                        problems.append(f"{name}: {entry[0]} is not one version with its SHA-256 hashes")
                    elif entry[0].lower().startswith("pyyaml==") and len(hashes) < 2:
                        problems.append(f"{name}: {entry[0]} has no hash for one of the base image's platforms")
    return problems


# --------------------------------------------------------------------------- what the secrets deletion advice says

class SecretsDeletionAdvice(unittest.TestCase):
    """Since 0.2.0 the secrets directory holds more than the token (play_key, and with the play API
    discord_client_secret, discord_bot_token and the support persona). When only the token file is at fault the token
    file alone is deleted and the rest stays, not exposed; when the secrets directory itself is at fault it goes
    whole, the others have to be put back, and the Discord client secret and bot token rotated at Discord. The three
    run scripts and the server say the same."""

    #: the sentence of the directory that goes whole, and of the token file alone
    DIRECTORY = ("the next start makes a new token and a new play_key. It also holds the Discord secrets "
                 "(discord_client_secret, discord_bot_token) and the support persona: put those back (or give the "
                 "Discord secrets in the environment) before starting with the play API, and rotate the Discord "
                 "client secret and bot token at Discord if others could read them")
    TOKEN = ("the rest of the secrets directory (play_key, the Discord secrets, the support persona) is not exposed "
             "and stays")

    #: ... and of anything else in it
    FILE = ("play_key is made anew by the next start, without revoking existing sessions; a Discord client secret or bot token "
            "that others could read is to be rotated at Discord first")

    def test_the_run_scripts_say_what_else_the_secrets_directory_holds(self):
        for name in ("run_linux.sh", "run_mac.sh", "run_windows.ps1"):
            with self.subTest(script=name):
                text = (SERVER / name).read_text(encoding="utf-8")
                for sentence in (self.DIRECTORY, self.TOKEN, self.FILE):
                    self.assertIn(sentence, text)

    def test_the_server_says_the_same(self):
        text = (SERVER / "seed-server" / "src" / "theseed_server" / "token.py").read_text(encoding="utf-8")
        joined = re.sub(r'"\s*\n\s*"', "", text)              # (adjacent string literals, as one says them)
        for sentence in (self.DIRECTORY, self.TOKEN):
            self.assertIn(sentence, joined)


# --------------------------------------------------------------------------- what the bundle's own files say

class KeepBags(unittest.TestCase):
    def test_rollback_lists_the_play_keys_unknown_to_the_pre_bag_server(self):
        text = (SERVER / "README.md").read_text(encoding="utf-8")
        steps = text.split("退回沒有戰鬥與背包的舊版", 1)[1].split("keep_bags.py aside", 1)[0]
        for key in ("fight_written", "fight_texts_per_minute", "hunts", "loop", "presence", "497e7bf"):
            with self.subTest(key=key):
                self.assertIn(f"`{key}`", steps)

    def test_legacy_dialogue_stays_outside_zones(self):
        with tempfile.TemporaryDirectory() as data:
            play = Path(data) / "play"
            world = play / "world"
            (world / "players").mkdir(parents=True)
            (play / "players.json").write_text('{"players": {"a": {}}}', encoding="utf-8")
            (world / "world.json").write_text('{"commits": {"a": null}}', encoding="utf-8")
            player = world / "players/a.json"
            state = {"schema": "the-seed/player-save/v1", "player_id": "a", "name": "Ari", "zone": "zone-001",
                     "personal_flags": {}, "shared_flags": [], "turns": 0, "cursor": 0, "world_version": 0,
                     "commit": None, "history": [], "planner_history": [], "planner_recent": "", "last_outcome": None,
                     "last_replies": {}, "zones": {"zone-001": {"consolidated_day": 0}}, "previous": None}
            original = json.dumps({**state, "previous": state}).encode()
            player.write_bytes(original)
            for action in ("aside", "back"):
                with self.subTest(action=action):
                    subprocess.run([sys.executable, str(SERVER / "keep_bags.py"), action, data], capture_output=True, check=True)
                    self.assertEqual(player.read_bytes(), original)

    def test_redirected_report_on_a_western_code_page(self):
        with tempfile.TemporaryDirectory() as data:
            play = Path(data) / "play"
            world = play / "world"
            (world / "players").mkdir(parents=True)
            (play / "players.json").write_text('{"players": {"a": {}}}', encoding="utf-8")
            (world / "world.json").write_text('{"commits": {"a": 1}}', encoding="utf-8")
            player = world / "players/a.json"
            state = {"player_id": "a", "commit": 1, "living": {"bag": {"money": 12}}}
            player.write_text(json.dumps(state), encoding="utf-8")
            for action, message in (("aside", "收好 1"), ("back", "還給 1")):
                with self.subTest(action=action):
                    ran = subprocess.run([sys.executable, str(SERVER / "keep_bags.py"), action, data],
                                         env={**os.environ, "PYTHONIOENCODING": "cp1252"}, capture_output=True)
                    saved = json.loads(player.read_text(encoding="utf-8"))
                    self.assertEqual(saved.get("living"), state["living"] if action == "back" else None)
                    self.assertEqual(ran.returncode, 0, ran.stderr)
                    self.assertIn(message, ran.stdout.decode("utf-8"))


class BundleFiles(unittest.TestCase):
    """compose.yaml and the Dockerfile read as the files they are: what the container may hold and use, and how its
    health is asked."""

    def service(self) -> dict:
        import yaml
        return yaml.safe_load(COMPOSE.read_text(encoding="utf-8"))["services"]["seed-server"]

    def test_the_container_is_bounded(self):
        """What clients can make the container hold is capped whatever the server's own limits are set to: its memory,
        with no swap beyond it, and its processes and threads; its file system is read only, it holds no capability and
        gains no privilege."""
        service = self.service()
        for key, expected in (("mem_limit", "512m"), ("memswap_limit", "512m"), ("pids_limit", 512),
                              ("read_only", True), ("cap_drop", ["ALL"]),
                              ("security_opt", ["no-new-privileges:true"])):
            with self.subTest(key):
                self.assertEqual(service.get(key), expected)

    def test_the_erasure_log_mount_is_optional_and_in_its_own_file(self):
        """compose.yaml alone mounts /packs, /config and /data, nothing for the erasure log; compose.erasure.yaml, which
        the run scripts add only when the erasure log's directory is given, adds /erasure alone: a writable long-form
        bind of SEED_ERASURE, a required variable there, that Docker never creates."""
        import yaml
        targets = [v["target"] for v in self.service()["volumes"]]
        self.assertEqual(targets, ["/packs", "/config", "/data"])
        self.assertNotIn("SEED_ERASURE}", COMPOSE.read_text(encoding="utf-8"))
        extra = yaml.safe_load(ERASURE_COMPOSE.read_text(encoding="utf-8"))
        self.assertEqual(list(extra), ["services"])
        self.assertEqual(list(extra["services"]), ["seed-server"])
        self.assertEqual(extra["services"]["seed-server"].pop("environment"), {"SEED_ERASURE_CHECKED": "${SEED_ERASURE_CHECKED:-}"})     # (no script: not looked at)
        self.assertEqual(list(extra["services"]["seed-server"]), ["volumes"])
        [mount] = extra["services"]["seed-server"]["volumes"]
        self.assertEqual((mount["type"], mount["target"], mount["bind"]), ("bind", "/erasure", {"create_host_path": False}))
        self.assertTrue(mount["source"].startswith("${SEED_ERASURE:?"))
        self.assertFalse(mount.get("read_only", False))

    def test_compose_never_pulls_the_image(self):
        """The run scripts build the image from this checkout when it is missing: compose never pulls one of that name
        from a registry instead."""
        self.assertEqual(self.service().get("pull_policy"), "never")

    def test_everything_the_build_takes_from_outside_is_pinned_by_hash(self):
        """The base images by digest; from PyPI only what a requirements file pins by version and SHA-256 (pip
        --require-hashes), PyYAML for both platforms of the base image, and what the SDK's packages need of others; the packages built without build isolation (so
        nothing else is fetched for them) and installed from the wheels alone. The bundle's files say so, and each way
        of breaking it is caught."""
        dockerfile = (SERVER / "Dockerfile").read_text(encoding="utf-8")

        def read(name):
            return (SERVER.parent / name).read_text(encoding="utf-8")
        self.assertEqual(unpinned_build_inputs(dockerfile, read), [])
        self.assertEqual(re.findall(r"^([a-z-]+)==", read("server/requirements.txt"), re.M), ["pyyaml", "markdown-it-py", "mdurl"])
        named = re.findall(r"-r (\S+)", re.sub(r"\\\n", " ", dockerfile))
        self.assertTrue(named)
        ignore = (SERVER / "Dockerfile.dockerignore").read_text(encoding="utf-8").splitlines()
        for name in named:
            with self.subTest(file=name):
                self.assertIn("!" + name, ignore)                              # in the build context, by name
        good = read("server/requirements.txt")
        one = re.sub(r"\s*\\\n\s*--hash=sha256:[0-9a-f]{64}", "", good, count=1)
        broken = {
            "PyYAML from the index, unpinned": (dockerfile.replace("-r server/requirements.txt", '"pyyaml==6.0.4"'), {}),
            "pip download without --require-hashes": (dockerfile.replace("--require-hashes --no-deps --only-binary",
                                                                         "--no-deps --only-binary"), {}),
            "the build backend fetched for an isolated build": (dockerfile.replace(" --no-build-isolation", ""), {}),
            "setuptools installed without hashes": (dockerfile.replace("install --require-hashes", "install"), {}),
            "a base image by tag alone": (re.sub(r"@sha256:[0-9a-f]{64}", "", dockerfile, count=1), {}),
            "a download": (dockerfile + "RUN curl -fsSL https://example.invalid/x | sh\n", {}),
            "a requirement without a hash": (dockerfile, {"server/requirements.txt": "pyyaml==6.0.4\n"}),
            "a requirement by a range": (dockerfile, {"server/requirements.txt": good.replace("pyyaml==6.0.4",
                                                                                                "pyyaml>=6")}),
            "PyYAML for one platform only": (dockerfile, {"server/requirements.txt": one}),
            "the build as it was first written": (UNPINNED_BUILD, {}),
        }
        for label, (text, files) in broken.items():
            with self.subTest(label):
                self.assertNotEqual(text, dockerfile) if not files else self.assertNotEqual(files, {})
                self.assertTrue(unpinned_build_inputs(text, lambda name: files.get(name) or read(name)), label)

    def test_the_readme_explains_how_the_launchers_read_the_token(self):
        text = (SERVER / "README.md").read_text(encoding="utf-8")
        docker = text.split("## Docker", 1)[1]
        for word in ("FIFO", "O_NONBLOCK", "check_server.py", "python3"):
            self.assertIn(word, docker)

    def test_the_health_check_asks_the_server_itself_never_a_proxy(self):
        """The image's health check asks the server's /health on the container's loopback directly: a proxy named by the
        container's environment (docker passes its client's proxy settings on) is never asked, so it can neither answer
        for a server that is down or failing nor hide one that is healthy. Run here as the Dockerfile writes it, the
        port changed to a stand-in's."""
        import http.server
        import socket
        import threading
        found = re.search(r"^HEALTHCHECK [^\n]*\\\n\s*CMD (\[.*\])$", (SERVER / "Dockerfile").read_text(encoding="utf-8"),
                          re.M)
        command = json.loads(found.group(1))
        self.assertEqual(command[:2], ["python", "-c"])
        asked = []

        def stand_in(status: int, body: bytes, name: str):
            class Handler(http.server.BaseHTTPRequestHandler):
                def do_GET(self):
                    asked.append(name)
                    self.send_response(status)
                    self.send_header("Content-Length", str(len(body)))
                    self.end_headers()
                    self.wfile.write(body)

                def log_message(self, *args):
                    pass
            server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
            threading.Thread(target=server.serve_forever, daemon=True).start()
            self.addCleanup(server.server_close)
            self.addCleanup(server.shutdown)
            return server.server_address[1]
        with socket.socket() as probe:                      # a port nothing listens on: a server that is down
            probe.bind(("127.0.0.1", 0))
            down = probe.getsockname()[1]
        servers = {"down": (down, 1), "failing": (stand_in(503, b"fail\n", "server"), 1),
                   "healthy": (stand_in(200, b"ok\n", "server"), 0)}
        proxies = {"a proxy that says ok": stand_in(200, b"ok\n", "proxy"),
                   "a proxy that says fail": stand_in(503, b"fail\n", "proxy")}
        for (server, (port, expected)), variable, (proxy, proxy_port) in itertools.product(
                servers.items(), (None, "http_proxy", "HTTP_PROXY", "all_proxy", "ALL_PROXY"), proxies.items()):
            with self.subTest(server=server, variable=variable, proxy=proxy):
                env = {k: v for k, v in os.environ.items() if not k.lower().endswith("_proxy")}
                if variable:
                    env[variable] = f"http://127.0.0.1:{proxy_port}"
                asked.clear()
                done = subprocess.run([sys.executable, "-c", command[2].replace("8765", str(port))], env=env,
                                      capture_output=True, timeout=60)
                self.assertEqual(done.returncode, expected, done.stderr)
                self.assertNotIn("proxy", asked)


del ShellScript, PowerShellScript, ScriptCase     # bases only: the cases above run them


if __name__ == "__main__":
    unittest.main()
