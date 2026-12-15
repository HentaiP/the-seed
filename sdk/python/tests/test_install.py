#!/usr/bin/env python3
"""Installing the SDK: the install check writes and removes nothing but a directory of its own, the installers put every
package in after the ones it depends on and judge pip by its exit code alone, and CI runs what it installed.

    python sdk/python/tests/test_install.py

* The install check (`sdk/python/check_install.sh`) runs as a copy of itself in a stand-in checkout whose packages
  already hold the build/ and *.egg-info directories an earlier build leaves, given a work directory that already holds
  the names the check uses inside its own (editable, regular, wheels, audit.out, mcp.err) and one more. The interpreter
  it is given is a stand-in too: a shell script that is just enough of python, its venv module and pip for the check to
  run from end to end, offline and in a moment, and that fails at the step a case names. Whatever happens (an
  interpreter that fails, a virtual environment that cannot be made, a pip that cannot install or build, a check that
  passes, a check interrupted by a signal), every file that was there before is there after, as it was, and nothing the
  check made is left behind: not in the sources, not in the work directory, not in the temporary directory. Every
  install and build is made from the check's own copy of the sources, never from the checkout.
* The installers (`dev-install.sh`, `dev-install.ps1`) and the install check list every package of sdk/python after the
  ones its pyproject.toml depends on; an installer passes its extra arguments to pip first, and its exit status is
  pip's: a pip that writes to stderr and succeeds is a success, also under Windows PowerShell 5.1 with the output
  redirected as in CI (where stderr a script redirects itself would become error records), and one that fails is a
  failure with its code.
* CI (`.github/workflows/validate.yml`, the `tests` job) installs the SDK on every system of its matrix with that
  system's installer into a fresh environment and runs the installed `seed` and `seed-mcp` from outside the checkout;
  on Linux it runs the install check too. Its MCP session (`seed_mcp_session.py`) passes only when the server it is
  given lists the templates of the checkout named with `--checkout`.
"""

from __future__ import annotations

import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import tomllib
import unittest
from pathlib import Path

import yaml

HERE = Path(__file__).resolve().parent
SDK = HERE.parent
SCRIPT = SDK / "check_install.sh"
PACKAGES = sorted(p.name for p in SDK.iterdir() if (p / "pyproject.toml").is_file())
WORKFLOW = SDK.parents[1] / ".github" / "workflows" / "validate.yml"
REPO = SDK.parents[1]
SESSION = HERE / "seed_mcp_session.py"
SEED_MCP = "import sys; from theseed.cli import mcp_main; sys.exit(mcp_main(sys.argv[1:]))"

#: A stand-in for python, its venv module and pip. STUB_FAIL names the step that fails ("interpreter": every call,
#: "venv", "install", "wheel"; "hang": pip install waits, after leaving a mark, until it is stopped); every pip call is
#: written to STUB_LOG; a virtual environment gets the stand-ins of STUB_DIR as its bin/.
STUB_PYTHON = """#!/bin/sh
fail() { echo "stand-in python: $1 failed" >&2; exit 1; }
if [ "$STUB_FAIL" = interpreter ]; then fail "the interpreter"; fi
case "$1" in
    -c)
        case "$2" in
            *REPO_DIR*) echo /stand-in/checkout ;;
            *version*) echo 3.99.0 ;;
            *) echo /stand-in/theseed/core/__init__.py ;;
        esac ;;
    -m)
        case "$2" in
            venv)
                if [ "$STUB_FAIL" = venv ]; then fail venv; fi
                mkdir -p "$3/bin" && cp "$STUB_DIR"/python "$STUB_DIR"/seed "$STUB_DIR"/seed-mcp "$3/bin/" ;;
            pip)
                printf 'pip' >> "$STUB_LOG"
                for argument in "$@"; do printf ' %s' "$argument" >> "$STUB_LOG"; done
                echo >> "$STUB_LOG"
                case "$3" in
                    install)
                        if [ "$STUB_FAIL" = install ]; then fail "pip install"; fi
                        if [ "$STUB_FAIL" = hang ]; then : > "$STUB_LOG.hang"; sleep 60; fi ;;
                    wheel)
                        if [ "$STUB_FAIL" = wheel ]; then fail "pip wheel"; fi ;;
                esac ;;
        esac ;;
    -) cat > /dev/null ;;
esac
exit 0
"""
STUB_SEED = "#!/bin/sh\nif [ \"$1\" = audit ]; then echo '## ✓ zones/zone-001'; fi\nexit 0\n"
STUB_SEED_MCP = "#!/bin/sh\nexit 0\n"

#: What the caller's work directory holds before the check runs: the names the check uses inside its own directory, and
#: one it has nothing to do with.
WORK_FILES = {"editable/bin/keep": b"editable", "regular/keep": b"regular", "wheels/keep-0.1.0-py3-none-any.whl": b"wheel",
              "audit.out": b"audit", "mcp.err": b"mcp", "mine/notes.txt": b"mine"}


def signals_as_from_a_terminal() -> None:
    """In the child, before the check starts: SIGHUP, SIGINT and SIGTERM at their defaults, as a command started from a
    terminal has them. A command started in the background of a script starts with SIGINT ignored, and a shell cannot
    trap a signal ignored when it started, so the check would not see the interruption it is tested on."""
    for signum in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(signum, signal.SIG_DFL)


def snapshot(top: Path) -> dict[str, bytes | None]:
    """Every path below `top` (relative, with `/`) and the bytes of each file (None for a directory)."""
    return {path.relative_to(top).as_posix(): None if path.is_dir() else path.read_bytes()
            for path in sorted(top.rglob("*"))}


@unittest.skipIf(os.name == "nt" or shutil.which("sh") is None, "the install check is a POSIX shell script")
class InstallCheckTests(unittest.TestCase):
    def fresh(self):
        """A new stand-in checkout, work directory, temporary directory and stand-in interpreter for one case."""
        self.root = Path(tempfile.mkdtemp(prefix="seed-check-install-test-"))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.tree, self.work, self.tmp = self.root / "tree", self.root / "work", self.root / "tmp"
        self.stubs, self.log = self.root / "stubs", self.root / "pip.log"
        sdk = self.tree / "sdk" / "python"
        sdk.mkdir(parents=True)
        shutil.copy2(SCRIPT, sdk / "check_install.sh")
        for package in PACKAGES:                # what an earlier build or editable install leaves next to the sources
            for relative, content in (("pyproject.toml", f"[project]\nname = \"{package}\"\n"),
                                      ("src/theseed/stand_in.py", "VALUE = 1\n"),
                                      ("build/lib/theseed/stand_in.py", "VALUE = 0\n"),
                                      (f"src/{package.replace('-', '_')}.egg-info/PKG-INFO", "Name: stand-in\n")):
                path = sdk / package / relative
                path.parent.mkdir(parents=True, exist_ok=True)
                path.write_text(content, encoding="utf-8")
        for relative in ("templates/persona.md", "kernel/KERNEL_SPEC.md", "kernel/runtime/examples/mistweir/world-pack.yaml"):
            path = self.tree / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text("stand-in\n", encoding="utf-8")
        for relative, content in WORK_FILES.items():
            path = self.work / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        self.tmp.mkdir()
        self.stubs.mkdir()
        for name, text in (("python", STUB_PYTHON), ("seed", STUB_SEED), ("seed-mcp", STUB_SEED_MCP)):
            (self.stubs / name).write_text(text, encoding="utf-8")
            (self.stubs / name).chmod(0o755)
        self.before = snapshot(self.tree), snapshot(self.work)

    def command(self, work: Path | None, relative: bool = False) -> list[str]:
        """The check, given the stand-in interpreter and `work`; with `relative`, both as paths relative to the root (the
        directory the check is started from), which the check must not take for paths below the checkout it changes to."""
        python = self.stubs / "python"
        named = [python] + ([] if work is None else [work])
        if relative:
            named = [p.relative_to(self.root) for p in named]
        return ["sh", str(self.tree / "sdk" / "python" / "check_install.sh"), *(str(p) for p in named)]

    def environment(self, fail: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("SEED_WHEELHOUSE", "PIP_FIND_LINKS", "PIP_NO_INDEX")}
        env.update(TMPDIR=str(self.tmp), STUB_FAIL=fail, STUB_LOG=str(self.log), STUB_DIR=str(self.stubs))
        return env

    def assert_nothing_changed_and_nothing_left(self, label: str):
        self.assertEqual(snapshot(self.tree), self.before[0], f"{label}: the checkout changed")
        self.assertEqual(snapshot(self.work), self.before[1], f"{label}: the work directory changed")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), [], f"{label}: left in the temporary directory")
        sources = str(self.tree / "sdk" / "python")
        calls = self.log.read_text(encoding="utf-8").splitlines() if self.log.exists() else []
        from_sources = [call for call in calls if sources + os.sep in call + os.sep]
        self.assertEqual(from_sources, [], f"{label}: pip was given the checkout's sources")
        return calls

    def test_files_that_were_there_survive_and_nothing_the_check_made_is_left(self):
        cases = (
            # (what happens, the stand-in fails at, the work directory, exit status)
            ("an interpreter that fails", "interpreter", "given", 1),
            ("a virtual environment that cannot be made", "venv", "given", 1),
            ("pip that cannot install", "install", "given", 1),
            ("pip that cannot build a wheel", "wheel", "given", 1),
            ("a check that passes", "", "given", 0),
            ("a check that passes in the temporary directory", "", "default", 0),
            ("pip that cannot install, in the temporary directory", "install", "default", 1),
            ("an interpreter that fails, in the temporary directory", "interpreter", "default", 1),
            ("a work directory that does not exist", "", "missing", 2),
            ("a check that passes, given relative paths", "", "relative", 0),
            ("pip that cannot build a wheel, given relative paths", "wheel", "relative", 1),
        )
        for label, fail, where, status in cases:
            with self.subTest(label):
                self.fresh()
                work = {"given": self.work, "relative": self.work, "default": None,
                        "missing": self.root / "no-such-directory"}[where]
                done = subprocess.run(self.command(work, where == "relative"), cwd=self.root, env=self.environment(fail),
                                      capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)
                self.assertEqual(done.returncode, status, f"{label}:\n{done.stdout}\n{done.stderr}")
                calls = self.assert_nothing_changed_and_nothing_left(label)
                if where == "missing":
                    self.assertFalse((self.root / "no-such-directory").exists())
                    self.assertIn("is not a directory", done.stderr)
                if status == 0:
                    self.assertIn("install check passed", done.stdout)
                    self.assertTrue(any(" install " in c for c in calls) and any(" wheel " in c for c in calls), calls)
                    own = str(self.work if work is not None else self.tmp) + os.sep
                    editable = [c for c in calls if " -e " in c]
                    self.assertEqual(len(editable), len(PACKAGES), editable)    # every package, from the check's copy
                    self.assertTrue(all(own in c for c in editable), editable)

    @unittest.skipUnless(hasattr(os, "killpg"), "process groups")
    def test_an_interrupted_check_removes_its_own_directory_and_nothing_else(self):
        for signum in (signal.SIGTERM, signal.SIGINT, signal.SIGHUP):
            for where in ("given", "default"):
                with self.subTest(signal=signal.Signals(signum).name, work=where):
                    self.fresh()
                    proc = subprocess.Popen(self.command(self.work if where == "given" else None), cwd=self.root,
                                            env=self.environment("hang"), stdout=subprocess.DEVNULL,
                                            stderr=subprocess.DEVNULL, start_new_session=True,
                                            preexec_fn=signals_as_from_a_terminal)
                    try:
                        deadline = time.monotonic() + 60
                        mark = Path(str(self.log) + ".hang")
                        while not mark.exists() and proc.poll() is None and time.monotonic() < deadline:
                            time.sleep(0.02)
                        self.assertTrue(mark.exists(), "the check never reached its first install")
                        os.killpg(proc.pid, signum)
                        code = proc.wait(timeout=60)
                    finally:
                        if proc.poll() is None:
                            os.killpg(proc.pid, signal.SIGKILL)
                            proc.wait()
                    self.assertEqual(code, 128 + signum)
                    mark.unlink()
                    self.assert_nothing_changed_and_nothing_left(f"{signal.Signals(signum).name}, {where}")


#: Where each installer (and the install check) lists the packages, in the order it installs them.
INSTALLER_LISTS = {"dev-install.sh": r'PACKAGES="([^"]*)"', "dev-install.ps1": r"\$Packages = @\(([^)]*)\)",
                   "check_install.sh": r'PACKAGES="([^"]*)"'}


def listed_packages(installer: str) -> list[str]:
    """The packages `installer` installs, in its order (the install check adds the meta package after its list)."""
    found = re.search(INSTALLER_LISTS[installer], (SDK / installer).read_text(encoding="utf-8"))
    names = re.findall(r"[a-z][a-z0-9-]*", found.group(1))
    return names + (["the-seed"] if installer == "check_install.sh" else [])


def sdk_dependencies(package: str) -> set[str]:
    """The packages of sdk/python that `package`'s pyproject.toml depends on."""
    with open(SDK / package / "pyproject.toml", "rb") as f:
        dependencies = tomllib.load(f)["project"].get("dependencies", [])
    return {re.split(r"[<>=!~;\[ ]", d, maxsplit=1)[0].strip().lower() for d in dependencies} & set(PACKAGES)


#: A stand-in pip for the installers: its arguments one per line to STUB_LOG, a line on stderr when STUB_STDERR is set,
#: and STUB_EXIT as its exit status.
STUB_PIP_SH = """#!/bin/sh
printf '%s\\n' "$@" > "$STUB_LOG"
if [ -n "$STUB_STDERR" ]; then echo "stand-in pip: a notice on stderr" >&2; fi
exit "$STUB_EXIT"
"""
STUB_PIP_CMD = ("@echo off\r\n>\"%STUB_LOG%\" echo %*\r\n"
                "if defined STUB_STDERR echo stand-in pip: a notice on stderr 1>&2\r\nexit /b %STUB_EXIT%\r\n")
#: (pip's exit status, whether it writes to stderr) for each case.
PIP_OUTCOMES = ((0, True), (0, False), (3, True), (3, False))


class InstallerTests(unittest.TestCase):
    def test_every_installer_lists_every_package_after_the_ones_it_depends_on(self):
        for installer in INSTALLER_LISTS:
            with self.subTest(installer):
                listed = listed_packages(installer)
                self.assertEqual(sorted(listed), PACKAGES)
                for i, package in enumerate(listed):
                    self.assertLessEqual(sdk_dependencies(package), set(listed[:i]), package)

    def run_installer(self, command: list[str], python: str, exit_code: int, stderr: bool, log: Path):
        env = {k: v for k, v in os.environ.items() if k not in ("STUB_STDERR",)}
        env.update(PYTHON=python, STUB_LOG=str(log), STUB_EXIT=str(exit_code))
        if stderr:
            env["STUB_STDERR"] = "1"
        return subprocess.run(command, env=env, capture_output=True, text=True, encoding="utf-8", errors="replace",
                              timeout=120)

    def expected_arguments(self, extra: list[str]) -> list[str]:
        return ["-m", "pip", "install", *extra] + [a for p in listed_packages("dev-install.sh")
                                                   for a in ("-e", str(SDK / p))]

    @unittest.skipIf(os.name == "nt" or shutil.which("sh") is None, "the POSIX installer")
    def test_dev_install_sh_hands_pip_its_arguments_and_exits_with_pips_status(self):
        with tempfile.TemporaryDirectory() as tmp:
            stub, log = Path(tmp) / "python", Path(tmp) / "pip.args"
            stub.write_text(STUB_PIP_SH, encoding="utf-8")
            stub.chmod(0o755)
            extra = ["--no-index", "--find-links", "/wheel house"]
            for exit_code, stderr in PIP_OUTCOMES:
                with self.subTest(pip_exit=exit_code, stderr=stderr):
                    done = self.run_installer(["sh", str(SDK / "dev-install.sh"), *extra], str(stub), exit_code,
                                              stderr, log)
                    self.assertEqual(done.returncode, exit_code, done.stderr)
                    self.assertEqual(log.read_text(encoding="utf-8").splitlines(), self.expected_arguments(extra))
            with self.subTest("an interpreter that is not there"):
                done = self.run_installer(["sh", str(SDK / "dev-install.sh")], str(Path(tmp) / "missing"), 0, False,
                                          log)
                self.assertNotEqual(done.returncode, 0)

    @unittest.skipUnless(os.name == "nt" and shutil.which("powershell.exe"), "Windows PowerShell")
    def test_dev_install_ps1_hands_pip_its_arguments_and_exits_with_pips_status(self):
        """Under Windows PowerShell 5.1 with its output redirected (here, as in CI), pip's stderr is no failure: the script
        leaves pip's stderr alone, and 5.1 makes error records only of a native stderr a script redirects itself."""
        with tempfile.TemporaryDirectory() as tmp:
            stub, log = Path(tmp) / "python.cmd", Path(tmp) / "pip.args"
            stub.write_bytes(STUB_PIP_CMD.encode("ascii"))
            extra = ["--no-index", "--find-links", tmp]
            command = ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File",
                       str(SDK / "dev-install.ps1"), *extra]
            for exit_code, stderr in PIP_OUTCOMES:
                with self.subTest(pip_exit=exit_code, stderr=stderr):
                    done = self.run_installer(command, str(stub), exit_code, stderr, log)
                    self.assertEqual(done.returncode, exit_code, done.stdout + done.stderr)
                    self.assertEqual(log.read_text(encoding="utf-8", errors="replace").split(),
                                     self.expected_arguments(extra))
                    self.assertNotIn("NativeCommandError", done.stdout + done.stderr)
                    if stderr:
                        self.assertIn("stand-in pip: a notice on stderr", done.stderr)
            with self.subTest("an interpreter that is not there"):
                done = self.run_installer(command, str(Path(tmp) / "missing.exe"), 0, False, log)
                self.assertNotEqual(done.returncode, 0)


class McpSessionTests(unittest.TestCase):
    """The session CI holds the installed seed-mcp to, run here on the checkout's own (from the sources, offline)."""

    def session(self, *command: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "PYTHONPATH": os.pathsep.join(str(p) for p in sorted(SDK.glob("*/src"))),
               "PYTHONDONTWRITEBYTECODE": "1"}
        return subprocess.run([sys.executable, str(SESSION), *command], env=env, capture_output=True, text=True,
                              encoding="utf-8", errors="replace", timeout=180)

    def test_it_passes_only_when_the_checkout_given_is_served(self):
        pack = str(REPO / "kernel" / "runtime" / "examples" / "mistweir")
        seed_mcp = (sys.executable, "-B", "-c", SEED_MCP)
        with tempfile.TemporaryDirectory() as tmp:
            other = Path(tmp) / "checkout"           # a checkout to seed-mcp, whose templates hold no persona.md
            (other / "templates").mkdir(parents=True)
            (other / "templates" / "zone.md").write_text("stand-in\n", encoding="utf-8")
            (other / "kernel").mkdir()
            (other / "kernel" / "KERNEL_SPEC.md").write_text("stand-in\n", encoding="utf-8")
            cases = (
                ("the checkout", (*seed_mcp, "--root", pack, "--checkout", str(REPO)), 0),
                ("a checkout without its templates", (*seed_mcp, "--root", pack, "--checkout", str(other)), 1),
                ("a server that cannot start", (*seed_mcp, "--root", str(Path(tmp) / "missing"), "--checkout", str(REPO)), 1),
                ("a command that answers no JSON", (sys.executable, "-c", "print('ready')"), 1),
                ("a command that answers nothing", (sys.executable, "-c", "pass"), 1),
            )
            for label, command, status in cases:
                with self.subTest(label):
                    done = self.session(*command)
                    self.assertEqual(done.returncode, status, done.stdout + done.stderr)
                    self.assertNotIn("Traceback", done.stderr)
                    self.assertTrue((done.stdout + done.stderr).isascii())


#: The value of `runner.os` on each runner the matrix names.
RUNNER_OS = {"ubuntu-latest": "Linux", "macos-latest": "macOS", "windows-latest": "Windows"}
INSTALLED_COMMANDS = (r"seed(\.exe)?\"? --help\b", r"seed(\.exe)?\"? validate\b", r"seed(\.exe)?\"? audit\b.*--strict\b",
                      r"seed-mcp(\.exe)?\"? --help\b", r"seed-mcp(\.exe)?\"? .*--checkout\b")


def runs_on(step: dict, system: str) -> bool:
    """Whether `step` runs where `runner.os` is `system`: no condition, or one comparison of runner.os with a name."""
    condition = step.get("if")
    if condition is None:
        return True
    found = re.fullmatch(r"runner\.os (==|!=) '(\w+)'", condition.strip())
    if not found:
        raise AssertionError(f"a condition this test cannot read: {condition!r}")
    return (system == found.group(2)) == (found.group(1) == "==")


class WorkflowTests(unittest.TestCase):
    def setUp(self):
        self.job = yaml.safe_load(WORKFLOW.read_text(encoding="utf-8"))["jobs"]["tests"]
        self.systems = self.job["strategy"]["matrix"]["os"]

    def test_every_system_installs_the_sdk_fresh_and_runs_it_from_outside_the_checkout(self):
        self.assertEqual(sorted(RUNNER_OS[s] for s in self.systems), ["Linux", "Windows", "macOS"])
        for runner in self.systems:
            system = RUNNER_OS[runner]
            with self.subTest(system):
                windows = system == "Windows"
                installer = "sdk\\python\\dev-install.ps1" if windows else "sdk/python/dev-install.sh"
                steps = [s for s in self.job["steps"] if runs_on(s, system) and installer in s.get("run", "")]
                self.assertEqual(len(steps), 1, f"one step installs with {installer} on {system}")
                step, text = steps[0], steps[0]["run"]
                if windows:     # Windows PowerShell 5.1 runs the step and the installer alike
                    self.assertEqual(step.get("shell"), "powershell")
                    self.assertRegex(text, r"(?m)^\S.*\bpowershell -NoProfile .*-File " + re.escape(installer))
                    away = text.index("Set-Location $env:RUNNER_TEMP")
                else:
                    self.assertEqual(step.get("shell", self.job["defaults"]["run"]["shell"]), "bash")
                    away = text.index('cd "$RUNNER_TEMP"')
                self.assertRegex(text[:text.index(installer)], r"-m venv \"?\$(env:)?RUNNER_TEMP")   # a fresh one
                self.assertLess(text.index(installer), away)
                for command in INSTALLED_COMMANDS:          # every one of them after leaving the checkout
                    self.assertRegex(text[away:], command)
                    self.assertNotRegex(text[:away], command)

    def test_the_install_check_runs_on_linux(self):
        steps = [s for s in self.job["steps"] if "sdk/python/check_install.sh" in s.get("run", "")]
        self.assertEqual([[RUNNER_OS[r] for r in self.systems if runs_on(s, RUNNER_OS[r])] for s in steps], [["Linux"]])


if __name__ == "__main__":
    unittest.main()
