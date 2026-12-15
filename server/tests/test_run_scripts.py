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
import json
import os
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
WINDOWS = os.name == "nt"
TOKEN = b"stand-in-token-6f1e2d"
STANDIN = r'''
import json, os, sys
from pathlib import Path

state = Path(os.environ["SEED_STANDIN"])
plan = json.loads((state / "plan.json").read_text(encoding="utf-8"))
argv = sys.argv[1:]
seen = {k: os.environ.get(k) for k in ("SEED_PACKS", "SEED_CONFIG", "SEED_DATA", "SEED_IMAGE", "SEED_PORT", "SEED_UID",
                                       "SEED_GID")}
with open(state / "calls.jsonl", "a", encoding="utf-8") as log:
    log.write(json.dumps({"argv": argv, "env": seen}) + "\n")


def answer(code, out=(), err=()):
    for line in out:
        print(line)
    sys.stdout.flush()
    for line in err:
        print(line, file=sys.stderr)
    sys.stderr.flush()
    sys.exit(code)


if argv[:2] == ["image", "inspect"]:
    if plan.get("image") == "present":
        answer(0, out=["[{}]"])
    answer(1, out=["[]"], err=["Error response from daemon: No such image: " + argv[-1]])
if argv[:1] == ["build"]:
    answer(plan.get("build", 0), err=['#0 building with "default" instance using docker driver', "",
                                      "#1 [internal] load build definition from Dockerfile", "#1 DONE 0.0s", ""])
if argv[:2] == ["compose", "-f"] and len(argv) > 3:
    unset = [k for k in ("SEED_PACKS", "SEED_CONFIG", "SEED_DATA") if not os.environ.get(k)]
    if unset:
        answer(1, err=["error while interpolating services.seed-server.volumes.[]: required variable "
                       + unset[0] + " is missing a value"])
    if argv[3] == "up":
        if plan.get("up", 0) == 0 and plan.get("token"):
            Path(plan["token"]).parent.mkdir(parents=True, exist_ok=True)
            Path(plan["token"]).write_bytes(TOKEN)
        answer(plan.get("up", 0), err=["", " Network the-seed_default  Created", "",
                                       " Container the-seed-seed-server-1  Started"])
    if argv[3] == "ps":
        answer(0, out=["0123456789ab"])
    if argv[3] == "down":
        answer(plan.get("down", 0), err=[" Container the-seed-seed-server-1  Removed", "",
                                         " Network the-seed_default  Removed"])
if argv[:2] == ["inspect", "--format"]:
    answer(0, out=[plan.get("health", "healthy")])
answer(99, err=["stand-in docker: unexpected call " + " ".join(argv)])
'''.replace("TOKEN)", repr(TOKEN) + ")")


def calls_of(state: Path) -> list[dict]:
    log = state / "calls.jsonl"
    return [json.loads(line) for line in log.read_text(encoding="utf-8").splitlines()] if log.exists() else []


class ScriptCase(unittest.TestCase):
    """A temporary directory with packs/, config/ and data/ (data yours alone), and a stand-in docker first on PATH."""

    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="seed-run-")
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.dirs = {name: self.root / name for name in ("packs", "config", "data")}
        for path in self.dirs.values():
            path.mkdir()
        self.state = self.root / "stand-in"
        self.state.mkdir()
        (self.state / "standin.py").write_text(STANDIN, encoding="utf-8")
        if WINDOWS:
            (self.state / "docker.cmd").write_text(f'@"{sys.executable}" -B "{self.state / "standin.py"}" %*\r\n'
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
        env.update(extra or {})
        return env

    def command(self, args: list[str]) -> list[str]:
        raise NotImplementedError

    def run_script(self, args: list[str], extra: dict | None = None, **plan) -> tuple[int, str, str, list[dict]]:
        self.plan(**plan)
        log = self.state / "calls.jsonl"
        if log.exists():
            log.unlink()
        done = subprocess.run(self.command(args), capture_output=True, timeout=300, env=self.environment(extra),
                              cwd=str(self.root))
        decode = (lambda b: b.decode("utf-8", "replace")) if not WINDOWS else (lambda b: b.decode("mbcs", "replace"))
        out, err = decode(done.stdout), decode(done.stderr)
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

    # ------------------------------------------------------------------ what every script does

    def check_started(self, code, out, err, calls, *, built=True):
        self.assertEqual(code, 0, out + err)
        kinds = [" ".join(c["argv"][:1] if c["argv"][0] != "compose" else c["argv"][3:4]) for c in calls]
        self.assertEqual(kinds, ["image", *(["build"] if built else []), "up", "ps", "inspect"])
        self.assertEqual(calls[0]["argv"], ["image", "inspect", "the-seed/seed-server:0.1.0"])
        up = calls[-3]
        self.assertEqual(up["argv"], ["compose", "-f", str(COMPOSE), "up", "-d"])
        self.assertEqual((up["env"]["SEED_IMAGE"], up["env"]["SEED_PORT"]), ("the-seed/seed-server:0.1.0", "8765"))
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
        self.assertEqual([c["argv"][:4] for c in calls][-1], ["compose", "-f", str(COMPOSE), "up"])

    def test_an_unhealthy_server_is_a_failure(self):
        code, out, _, _ = self.run_script(self.start_args(), image="present", health="unhealthy")
        self.assertEqual(code, 1)
        self.assertIn("seed-server: unhealthy", out)

    def test_down_needs_none_of_the_directories(self):
        for path in self.dirs.values():
            shutil.rmtree(path)
        code, out, err, calls = self.run_script(self.down_args())
        self.assertEqual(code, 0, out + err)
        self.assertEqual([c["argv"] for c in calls], [["compose", "-f", str(COMPOSE), "down", "--remove-orphans"]])
        self.assertTrue(all(calls[0]["env"][k] for k in ("SEED_PACKS", "SEED_CONFIG", "SEED_DATA")))
        self.assertIn("seed-server: stopped and removed", out)
        code, out, err, calls = self.run_script(self.down_args(), down=1)
        self.assertEqual(code, 1)
        self.assertIn("docker compose down failed (exit code 1)", err)


# --------------------------------------------------------------------------- Linux and macOS

SHELL_SCRIPTS = {"run_linux.sh": "sha256sum", "run_mac.sh": "shasum"}


class ShellScript(ScriptCase):
    script = ""

    def command(self, args):
        return ["sh", str(SERVER / self.script), *args]

    def mount_args(self, packs, config, data):
        return [packs, config, data]

    def down_args(self):
        return ["down"]

    def protect_args(self, args):
        return ["--protect-data", *args]

    def open_up(self, path):
        path.chmod(0o755)

    def exposure(self, path):
        return stat.S_IMODE(path.stat().st_mode)

    def alias(self, target):
        link = self.root / "alias"
        link.symlink_to(target, target_is_directory=True)
        return link

    def protect_baseline(self):
        self.dirs["data"].chmod(0o700)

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

    def test_protect_data_closes_it_then_starts(self):
        self.dirs["data"].chmod(0o755)
        code, out, err, calls = self.run_script(["--protect-data", *self.start_args()])
        self.check_started(code, out, err, calls)
        self.assertEqual(self.mode(), 0o700)
        self.assertIn("made " + os.path.realpath(self.dirs["data"]) + " yours alone: chmod 700", out)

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
                self.assertIn("must be a number other than 0 (root)", err)
                self.assertEqual(calls, [])
        fake_id.unlink()
        for extra in ({"SEED_UID": "0"}, {"SEED_GID": "0"}, {"SEED_UID": "x1"}, {"SEED_UID": "00"}):
            with self.subTest(extra=extra):
                code, _, err, calls = self.run_script(self.start_args(), extra=extra)
                self.assertEqual(code, 2)
                self.assertIn("must be a number other than 0 (root)", err)
                self.assertEqual(calls, [])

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


def current_sid() -> str:
    out = subprocess.run(["whoami", "/user", "/fo", "csv", "/nh"], capture_output=True, check=True).stdout
    return out.decode("mbcs").strip().split(",")[-1].strip('"')


def icacls(*args: str) -> None:
    subprocess.run(["icacls", *args], capture_output=True, check=True)


def readers(path: Path) -> set[str]:
    """The SIDs of the Allow entries of `path`'s access list."""
    literal = str(path).replace("'", "''")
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
                str(SERVER / "run_windows.ps1"), *args]

    def mount_args(self, packs, config, data):
        return ["-Packs", packs, "-Config", config, "-Data", data]

    def down_args(self):
        return ["-Down"]

    def protect_args(self, args):
        return [*args, "-ProtectData"]

    def open_up(self, path):
        icacls(str(path), "/grant", f"*{EVERYONE}:(OI)(CI)R")

    def exposure(self, path):
        return readers(path)

    def alias(self, target):
        link = self.root / "alias"                      # a junction: made without any privilege
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=True)
        return link

    def protect_baseline(self):
        """data/ yours alone, whatever it inherited or was given before (explicit entries of the test's readers too)."""
        self.me = current_sid()
        icacls(str(self.dirs["data"]), "/inheritance:r", "/remove:g", f"*{EVERYONE}", f"*{USERS}", f"*{AUTHENTICATED}",
               "/grant:r", f"*{self.me}:(OI)(CI)F", f"*{SYSTEM}:(OI)(CI)F", f"*{ADMINISTRATORS}:(OI)(CI)F")
        self.assertEqual(readers(self.dirs["data"]), {self.me, SYSTEM, ADMINISTRATORS})

    def fix(self, *explicit: str) -> str:
        """The one command the script prints: the spec'd icacls line, plus /remove:g for readers with explicit entries."""
        removals = (" /remove:g " + " ".join(f'"*{sid}"' for sid in explicit)) if explicit else ""
        return (f'icacls "{self.dirs["data"]}" /inheritance:r{removals} /grant:r "*{self.me}:(OI)(CI)F" '
                f'"*{SYSTEM}:(OI)(CI)F" "*{ADMINISTRATORS}:(OI)(CI)F"')

    def shared_data(self) -> Path:
        """data/ in a directory that lets Everyone read what it holds: data/ inherits that entry, as a folder made in an
        open place does (the case seen on Docker Desktop)."""
        shared = self.root / "shared"
        shared.mkdir()
        icacls(str(shared), "/grant", f"*{EVERYONE}:(OI)(CI)R")
        self.dirs["data"] = shared / "data"
        self.dirs["data"].mkdir()
        return self.dirs["data"]

    @staticmethod
    def docker_path(path: Path) -> str:
        full = str(path)            # as given (the script resolves nothing further: no long names for 8.3 ones)
        return "/" + full[0].lower() + "/" + full[3:].replace("\\", "/")

    def test_it_starts_with_the_directories_as_docker_desktop_shares_them(self):
        code, out, err, calls = self.run_script(self.start_args())
        up = self.check_started(code, out, err, calls)
        for key in ("packs", "config", "data"):
            self.assertEqual(up["env"][f"SEED_{key.upper()}"], self.docker_path(self.dirs[key]))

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

    def test_a_secrets_directory_or_token_others_can_use_starts_nothing(self):
        """Data is yours alone but the secrets directory or the token already in it is not (an entry of its own, or its
        inheritance off): refused with the /reset that gives it back what it inherits from Data."""
        secrets = self.dirs["data"] / "secrets"
        secrets.mkdir()
        token = secrets / "token"
        token.write_bytes(TOKEN)
        for path, change, sid in ((secrets, ["/grant", f"*{EVERYONE}:(OI)(CI)R"], EVERYONE),
                                  (token, ["/grant", f"*{USERS}:W"], USERS),
                                  (token, ["/inheritance:d", "/grant", f"*{AUTHENTICATED}:M"], AUTHENTICATED)):
            with self.subTest(path=path.name, change=change):
                icacls(str(path), *change)
                try:
                    before = readers(path)
                    code, out, err, calls = self.run_script(self.start_args())
                    self.assertEqual(code, 2, out + err)
                    self.assertIn(f"{path} lets others read or change it", err)
                    self.assertIn(f"({sid})", err)
                    self.assertIn(f'\n  icacls "{path}" /reset\n', err.replace("\r\n", "\n"))
                    self.assertNotIn(f'icacls "{self.dirs["data"]}"', err)          # Data itself is fine
                    self.assertEqual(calls, [])
                    self.assertEqual(readers(path), before)                         # nothing was changed
                finally:
                    icacls(str(path), "/reset")
        self.assertEqual(self.run_script(self.start_args(), image="present")[0], 0)

    def test_protect_data_makes_the_secrets_yours_alone_too(self):
        data = self.shared_data()                                        # Everyone, inherited
        secrets = data / "secrets"
        secrets.mkdir()
        token = secrets / "token"
        token.write_bytes(TOKEN)
        icacls(str(token), "/inheritance:d", "/grant", f"*{USERS}:M")    # entries of its own, inheritance off
        code, out, err, calls = self.run_script([*self.start_args(), "-ProtectData"])
        self.check_started(code, out, err, calls)
        self.assertIn("made " + str(data) + " yours alone: " + self.fix(), out)
        self.assertIn(f'made {token} yours alone: icacls "{token}" /reset', out)
        for path in (data, secrets, token):
            self.assertFalse(readers(path) & {EVERYONE, USERS, AUTHENTICATED}, path)

    def test_inherited_uid_and_gid_are_dropped_and_root_is_refused(self):
        code, out, err, calls = self.run_script(self.start_args(), extra={"SEED_UID": "0", "SEED_GID": "0"})
        up = self.check_started(code, out, err, calls)
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), (None, None))   # compose's 10001:10001
        code, out, err, calls = self.run_script([*self.start_args(), "-Uid", "1000", "-Gid", "1001"],
                                                extra={"SEED_UID": "0"}, image="present")
        up = self.check_started(code, out, err, calls, built=False)
        self.assertEqual((up["env"]["SEED_UID"], up["env"]["SEED_GID"]), ("1000", "1001"))
        for args in (["-Uid", "0"], ["-Gid", "0"], ["-Uid", "x1"], ["-Uid", "007"]):
            with self.subTest(args=args):
                code, _, err, calls = self.run_script([*self.start_args(), *args])
                self.assertEqual(code, 2)
                self.assertIn("must be a number other than 0 (root)", err)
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

del ShellScript, PowerShellScript, ScriptCase     # bases only: the cases above run them


if __name__ == "__main__":
    unittest.main()
