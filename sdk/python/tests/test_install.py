#!/usr/bin/env python3
"""Installing the SDK: the install check writes and removes nothing but a directory of its own, the installers put every
package in after the ones it depends on and judge pip by its exit code alone, and CI runs what it installed.

    python sdk/python/tests/test_install.py

* The install check (`sdk/python/check_install.sh`) runs as a copy of itself in a stand-in checkout whose packages
  already hold the build/ and *.egg-info directories an earlier build leaves, given a work directory that already holds
  the names the check uses inside its own (editable, regular, wheels, audit.out, mcp.err) and one more. The interpreter
  it is given is a stand-in too: a shell script that is just enough of python, its venv module and pip for the check to
  run from end to end, offline and in a moment (its pip writes into a package what a build writes there), and that
  fails at the step a case names. Whatever happens (an interpreter that fails, a virtual environment that cannot be
  made, a pip that cannot install or build, a check that passes, a check interrupted by a signal), every file that was
  there before is there after, as it was, and nothing the check made is left behind: not in the sources, not in the
  work directory, not in the temporary directory. Every install and build is made from the check's own copy of the
  sources, never from the checkout.
* The check follows no symbolic link out of its own directory: a link anywhere in what it copies (a package, its src/,
  anything below them, templates/, the kernel spec) is refused before anything is copied or run, a link that appears
  in the copy all the same (a stand-in cp plants one, as a source swapped after the check looked at it would) is never
  followed by the prune and is refused before anything is built from the copy, and whatever such a link points at,
  outside the checkout and the work directory, stays as it was.
* The regular install takes the SDK from the wheels the check built and from nowhere else: pip is given each of them
  as a file, never an SDK name it could resolve from a package index (only the third-party dependencies are left to
  it); then `installed_from.py` is run in each environment over what the check made, and it passes only when pip's
  record of where each SDK distribution came from (its direct_url.json) names that very wheel (its hash, when
  recorded, and its version too) or, installed editable, that very package directory of the copy, and no other SDK
  distribution is installed. theseed-nexus alone is given with its `sign` extra (the wheel and the editable directory
  both), so the installed packages are shown to sign and verify (`nexus_signed_roundtrip.py`).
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

import hashlib
import json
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
#: "venv", "install", "wheel"; "hang": pip install waits, after leaving a mark, until it is stopped; "nowheel": pip
#: wheel succeeds for the meta package without making its wheel). Every call is
#: written to STUB_LOG, one line each: the path it was started as and its arguments, separated by tabs. A virtual
#: environment gets the stand-ins of STUB_DIR as its bin/. Its pip writes into the package it is given what a build
#: writes there (`install -e DIR`: an *.egg-info in DIR/src; `wheel ... -w WHEELS DIR`: DIR/build/, and a wheel in
#: WHEELS named after DIR).
STUB_PYTHON = """#!/bin/sh
fail() { echo "stand-in python: $1 failed" >&2; exit 1; }
{ printf '%s' "$0"; for argument in "$@"; do printf '\\t%s' "$argument"; done; echo; } >> "$STUB_LOG"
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
                editable= wheels= previous= source=
                for argument in "$@"; do
                    case "$previous" in
                        -e) editable=$argument ;;
                        -w) wheels=$argument ;;
                    esac
                    previous=$argument source=$argument
                done
                case "$3" in
                    install)
                        if [ "$STUB_FAIL" = install ]; then fail "pip install"; fi
                        if [ "$STUB_FAIL" = hang ]; then : > "$STUB_LOG.hang"; sleep 60; fi
                        if [ -n "$editable" ]; then
                            mkdir -p "$editable/src/stand_in.egg-info" && echo built > "$editable/src/stand_in.egg-info/PKG-INFO"
                        fi ;;
                    wheel)
                        if [ "$STUB_FAIL" = wheel ]; then fail "pip wheel"; fi
                        mkdir -p "$source/build/lib" && echo built > "$source/build/lib/built.txt"
                        name=$(basename "$source" | tr - _)
                        if [ "$STUB_FAIL" != nowheel ] || [ "$name" != the_seed ]; then
                            echo wheel > "$wheels/$name-0.1.0-py3-none-any.whl"
                        fi ;;
                esac ;;
        esac ;;
    -) cat > /dev/null ;;
esac
exit 0
"""
#: A stand-in for cp: the real one (STUB_REAL_CP), and then, when what it copied to ends with STUB_PLANT_UNDER, the
#: path STUB_PLANT_PATH below it (or that copy itself, when it is empty) replaced by a symbolic link to STUB_PLANT_TO:
#: the copy a source swapped for a link between the check's look at it and the copy would give.
STUB_CP = """#!/bin/sh
"$STUB_REAL_CP" "$@" || exit
for last in "$@"; do :; done
if [ -n "${STUB_PLANT_UNDER:-}" ]; then
    case "$last" in
        */"$STUB_PLANT_UNDER")
            planted="$last${STUB_PLANT_PATH:+/$STUB_PLANT_PATH}"
            rm -rf "$planted"
            ln -s "$STUB_PLANT_TO" "$planted" ;;
    esac
fi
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


def snapshot(top: Path) -> dict[str, bytes | tuple[str, str] | None]:
    """Every path below `top` (relative, with `/`): the bytes of each file, None for a directory, and ("link", its
    target) for a symbolic link, which is not followed."""
    return {path.relative_to(top).as_posix(): ("link", os.readlink(path)) if path.is_symlink()
            else None if path.is_dir() else path.read_bytes() for path in sorted(top.rglob("*"))}


#: What a sentinel directory holds: a package as the checkout has one, with every name the check prunes from its copy
#: and every name a build writes, and a file. A link the check refused or never followed leaves all of it as it was.
SENTINEL = {"package/pyproject.toml": b"[project]\nname = \"elsewhere\"\n", "package/src/theseed/stand_in.py": b"VALUE = 2\n",
            "package/src/theseed/__pycache__/stand_in.cpython-311.pyc": b"kept", "package/build/lib/kept.txt": b"kept",
            "package/dist/kept-0.1.0-py3-none-any.whl": b"kept", "package/kept.egg-info/PKG-INFO": b"kept",
            "package/src/kept.egg-info/PKG-INFO": b"kept", "package/src/stand_in.egg-info/PKG-INFO": b"kept",
            "file.md": b"kept\n"}
#: What a link of each kind points at, below the sentinel directory.
SENTINEL_TARGETS = {"package": "package", "src": "package/src", "dir": "package", "file": "file.md", "nothing": "missing"}


@unittest.skipIf(os.name == "nt" or shutil.which("sh") is None, "the install check is a POSIX shell script")
class InstallCheckTests(unittest.TestCase):
    def fresh(self):
        """A new stand-in checkout, work directory, temporary directory and stand-in interpreter for one case."""
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-check-install-test-")))   # the script reports physical paths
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
        self.sentinel = self.root / "sentinel"         # outside the checkout, the work directory and TMPDIR
        for relative, content in SENTINEL.items():
            path = self.sentinel / relative
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(content)
        self.before = snapshot(self.tree), snapshot(self.work), snapshot(self.sentinel)

    def link(self, path: Path, kind: str) -> None:
        """`path` (whatever it was) made a symbolic link to the sentinel's target of `kind`; what is there before the
        check runs is looked at again."""
        if path.is_dir() and not path.is_symlink():
            shutil.rmtree(path)
        elif path.is_symlink() or path.exists():
            path.unlink()
        path.parent.mkdir(parents=True, exist_ok=True)
        path.symlink_to(self.sentinel / SENTINEL_TARGETS[kind], target_is_directory=kind not in ("file", "nothing"))
        self.before = snapshot(self.tree), snapshot(self.work), snapshot(self.sentinel)

    def command(self, work: Path | None, relative: bool = False) -> list[str]:
        """The check, given the stand-in interpreter and `work`; with `relative`, both as paths relative to the root (the
        directory the check is started from), which the check must not take for paths below the checkout it changes to."""
        python = self.stubs / "python"
        named = [python] + ([] if work is None else [work])
        if relative:
            named = [p.relative_to(self.root) for p in named]
        return ["sh", str(self.tree / "sdk" / "python" / "check_install.sh"), *(str(p) for p in named)]

    def environment(self, fail: str, **extra: str) -> dict:
        env = {k: v for k, v in os.environ.items() if k not in ("SEED_WHEELHOUSE", "PIP_FIND_LINKS", "PIP_NO_INDEX")}
        env.update(TMPDIR=str(self.tmp), STUB_FAIL=fail, STUB_LOG=str(self.log), STUB_DIR=str(self.stubs), **extra)
        return env

    def run_check(self, work: Path | None, fail: str = "", relative: bool = False, **extra: str):
        return subprocess.run(self.command(work, relative), cwd=self.root, env=self.environment(fail, **extra),
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=120)

    def assert_nothing_changed_and_nothing_left(self, label: str) -> list[list[str]]:
        """The checkout, the work directory and the sentinel as they were, nothing in the temporary directory, and no
        pip call given the checkout's sources; the calls of the stand-in interpreter (each: the path it was started as,
        then its arguments)."""
        self.assertEqual(snapshot(self.tree), self.before[0], f"{label}: the checkout changed")
        self.assertEqual(snapshot(self.work), self.before[1], f"{label}: the work directory changed")
        self.assertEqual(snapshot(self.sentinel), self.before[2], f"{label}: what a link points at changed")
        self.assertEqual(sorted(p.name for p in self.tmp.iterdir()), [], f"{label}: left in the temporary directory")
        sources = str(self.tree / "sdk" / "python")
        calls = [line.split("\t") for line in self.log.read_text(encoding="utf-8").splitlines()] if self.log.exists() else []
        from_sources = [call for call in calls if call[1:3] == ["-m", "pip"]
                        and any(a == sources or a.startswith(sources + os.sep) for a in call)]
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
            ("a check that passes, the work directory a link to one that holds a link outside", "", "link", 0),
            ("pip that cannot install, the work directory a link to one that holds a link outside", "install", "link", 1),
            ("a check that passes, given relative paths, with a CDPATH that holds the same names", "", "cdpath", 0),
        )
        for label, fail, where, status in cases:
            with self.subTest(label):
                self.fresh()
                work = {"given": self.work, "relative": self.work, "default": None, "link": self.root / "work-link",
                        "cdpath": self.work, "missing": self.root / "no-such-directory"}[where]
                extra = {}
                if where == "link":
                    work.symlink_to(self.work, target_is_directory=True)
                    self.link(self.work / "elsewhere", "package")
                if where == "cdpath":          # cd would take a relative path from there, and say so on stdout
                    for name in ("work", "stubs"):
                        (self.root / "decoy" / name).mkdir(parents=True)
                    extra["CDPATH"] = str(self.root / "decoy")
                done = self.run_check(work, fail, relative=where in ("relative", "cdpath"), **extra)
                self.assertEqual(done.returncode, status, f"{label}:\n{done.stdout}\n{done.stderr}")
                calls = self.assert_nothing_changed_and_nothing_left(label)
                if where == "missing":
                    self.assertFalse((self.root / "no-such-directory").exists())
                    self.assertIn("is not a directory", done.stderr)
                if where == "link":
                    self.assertEqual(os.readlink(work), str(self.work))
                if where == "cdpath":
                    self.assertEqual(sorted(p.name for p in (self.root / "decoy").rglob("*")), ["stubs", "work"])
                if status == 0:
                    self.assertIn("install check passed", done.stdout)
                    pip = [c[3:] for c in calls if c[1:3] == ["-m", "pip"]]
                    self.assertTrue(any(c[0] == "install" for c in pip) and any(c[0] == "wheel" for c in pip), calls)
                    own = str(work if work is not None else self.tmp) + os.sep     # the work directory as given
                    editable = [c[c.index("-e") + 1] for c in pip if "-e" in c]
                    self.assertEqual(len(editable), len(PACKAGES), editable)    # every package, from the check's copy
                    self.assertTrue(all(e.startswith(own) for e in editable), editable)
                    self.assertEqual([e for e in editable if e.endswith("[sign]")],     # the sign extra: nexus only
                                     [e for e in editable if e.endswith(os.sep + "theseed-nexus[sign]")])
                    self.assertEqual(len([e for e in editable if e.endswith("[sign]")]), 1, editable)

    def test_a_symbolic_link_in_what_the_check_copies_is_refused_before_anything_is_copied(self):
        """Copied as it is, a link would be a link in the copy, and what the check prunes or a build writes below it would
        lie outside the check's own directory: it is refused (exit 2, the link named) before the interpreter is run or
        anything is made, and what it points at stays as it was."""
        cases = (
            # (where the link is, in the checkout; what it points at)
            ("sdk/python/theseed-core", "package"),
            ("sdk/python/the-seed", "package"),
            ("sdk/python/theseed-pack/src", "src"),
            ("sdk/python/theseed-pack/src/theseed", "dir"),
            ("sdk/python/theseed-world/build", "dir"),
            ("sdk/python/theseed-llm/src/theseed_llm.egg-info", "dir"),
            ("sdk/python/theseed-mcp/pyproject.toml", "file"),
            ("sdk/python/theseed-core/src/theseed/gone.py", "nothing"),
            ("templates", "dir"),
            ("templates/persona.md", "file"),
            ("kernel/KERNEL_SPEC.md", "file"),
        )
        for relative, kind in cases:
            with self.subTest(relative):
                self.fresh()
                self.link(self.tree / relative, kind)
                done = self.run_check(self.work)
                self.assertEqual(done.returncode, 2, f"{relative}:\n{done.stdout}\n{done.stderr}")
                self.assertIn("symbolic link", done.stderr)
                self.assertIn(str(self.tree / relative), done.stderr)     # the checkout's link, not one in a copy
                calls = self.assert_nothing_changed_and_nothing_left(relative)
                self.assertEqual(calls, [], f"{relative}: the interpreter was run")

    def test_the_regular_install_is_given_each_sdk_wheel_built_as_a_file_and_shown_to_come_from_it(self):
        """The regular environment's one install names every wheel built (one per package, below the check's own
        directory) as a file and no SDK name, with the index options of the check and nothing else; the origin of what
        each environment holds is then checked over exactly what the check made; a package pip made no wheel for stops
        the check before anything is installed from the wheels."""
        cases = (
            # (label, offline from a wheelhouse (its directory name), relative paths, the stand-in fails at, exit status)
            ("from the package index", False, False, "", 0),
            ("offline, from a wheelhouse", "wheelhouse", False, "", 0),
            ("offline, from a wheelhouse whose path holds a space", "wheel house", False, "", 0),
            ("given relative paths", False, True, "", 0),
            ("pip wheel that makes no wheel for a package", False, False, "nowheel", 1),
        )
        wheels = sorted(f"{p.replace('-', '_')}-0.1.0-py3-none-any.whl" for p in PACKAGES)
        proof = os.path.join("sdk", "python", "tests", "installed_from.py")
        for label, offline, relative, fail, status in cases:
            with self.subTest(label):
                self.fresh()
                extra = {}
                if offline:
                    (self.root / offline).mkdir()
                    extra["SEED_WHEELHOUSE"] = str(self.root / offline)
                done = self.run_check(self.work, fail, relative=relative, **extra)
                self.assertEqual(done.returncode, status, f"{label}:\n{done.stdout}\n{done.stderr}")
                calls = self.assert_nothing_changed_and_nothing_left(label)
                regular = [c for c in calls if c[0].endswith(os.path.join("regular", "bin", "python"))]
                installs = [c[4:] for c in regular if c[1:4] == ["-m", "pip", "install"]]
                proofs = {c[0].split(os.sep)[-3]: c[2:] for c in calls if c[1:2] and c[1].endswith(proof)}
                if status:
                    self.assertIn("the-seed", done.stderr)
                    self.assertEqual((installs, sorted(proofs)), ([], ["editable"]), calls)
                    continue
                self.assertEqual(len(installs), 1, regular)
                named = [a for a in installs[0] if a.endswith((".whl", ".whl[sign]"))]
                self.assertEqual([a for a in named if a.endswith("[sign]")],     # theseed-nexus with its sign extra
                                 [a for a in named if os.path.basename(a).startswith("theseed_nexus-")])
                given = [a.removesuffix("[sign]") for a in named]
                self.assertEqual(sorted(os.path.basename(w) for w in given), wheels)
                own = str(self.work) + os.sep
                self.assertTrue(all(w.startswith(own) for w in given), given)
                index = ["--no-index", "--find-links", str(self.root / offline)] if offline else []
                self.assertEqual([a for a in installs[0] if not a.endswith((".whl", ".whl[sign]"))],
                                 ["--quiet", "--disable-pip-version-check", *index])      # nothing by name
                self.assertEqual(sorted(proofs), ["editable", "regular"])
                self.assertEqual(sorted(proofs["regular"]), sorted(given))
                check_dir = Path(given[0]).parents[2]                   # <its own directory>/wheels/<package>/<wheel>
                self.assertEqual(sorted(proofs["editable"]),
                                 sorted(str(check_dir / "checkout" / "sdk" / "python" / p) for p in PACKAGES))

    def test_a_link_that_appears_in_the_copy_is_not_followed_and_nothing_is_built_from_it(self):
        """A source swapped for a link after the check looked at it (a stand-in cp plants the link in the copy): the prune
        follows no link, so nothing below it is removed; a link left in the copy is refused (exit 2) before anything is
        built from it, so no build writes below it; a link with the name of an artifact is pruned as itself."""
        real_cp = shutil.which("cp")
        cases = (
            # (what cp copied, the path below it the link replaces ("" = the copy itself), it points at, exit status)
            ("sdk/python/theseed-core", "", "package", 2),
            ("sdk/python/theseed-pack", "src", "src", 2),
            ("templates", "", "dir", 2),
            ("sdk/python/theseed-world", "build", "dir", 0),
            ("sdk/python/theseed-llm", "src/theseed_llm.egg-info", "dir", 0),
        )
        for under, below, kind, status in cases:
            label = f"{under}/{below}".rstrip("/")
            with self.subTest(label):
                self.fresh()
                bin_dir = self.root / "cp-bin"
                bin_dir.mkdir()
                (bin_dir / "cp").write_text(STUB_CP, encoding="utf-8")
                (bin_dir / "cp").chmod(0o755)
                done = self.run_check(self.work, PATH=f"{bin_dir}{os.pathsep}{os.environ['PATH']}", STUB_REAL_CP=real_cp,
                                      STUB_PLANT_UNDER=under, STUB_PLANT_PATH=below,
                                      STUB_PLANT_TO=str(self.sentinel / SENTINEL_TARGETS[kind]))
                self.assertEqual(done.returncode, status, f"{label}:\n{done.stdout}\n{done.stderr}")
                calls = self.assert_nothing_changed_and_nothing_left(label)
                pip = [c for c in calls if c[1:3] == ["-m", "pip"]]
                if status == 2:
                    self.assertIn("symbolic link", done.stderr)
                    self.assertEqual(pip, [], f"{label}: something was built from a copy that holds a link")
                else:
                    self.assertIn("install check passed", done.stdout)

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


INSTALLED_FROM = HERE / "installed_from.py"


class InstalledFromTests(unittest.TestCase):
    """`installed_from.py`, run as the install check runs it, over environments made here: a directory of *.dist-info
    (the only one on the path of an interpreter started with -S) beside the wheels and the package directories of a
    stand-in check."""

    PACKAGES = ("theseed-core", "theseed-fs", "the-seed")

    def setUp(self):
        self.root = Path(os.path.realpath(tempfile.mkdtemp(prefix="seed-installed-from-test-")))
        self.addCleanup(shutil.rmtree, self.root, True)
        self.site = self.root / "site"
        self.site.mkdir()
        self.wheels, self.dirs = {}, {}
        for package in self.PACKAGES:
            wheel = self.root / "wheels" / package / f"{package.replace('-', '_')}-0.1.0-py3-none-any.whl"
            wheel.parent.mkdir(parents=True)
            wheel.write_bytes(f"the wheel of {package}".encode())
            self.wheels[package] = wheel
            directory = self.root / "copy" / package
            directory.mkdir(parents=True)
            (directory / "pyproject.toml").write_text(f"[project]\nname = \"{package}\"\n", encoding="utf-8")
            self.dirs[package] = directory

    def install(self, name: str, version: str = "0.1.0", origin: dict | None = None) -> None:
        """A distribution in the environment, with `origin` as its direct_url.json (none: installed by name)."""
        info = self.site / f"{name.replace('-', '_')}-{version}.dist-info"
        info.mkdir()
        (info / "METADATA").write_text(f"Metadata-Version: 2.1\nName: {name}\nVersion: {version}\n", encoding="utf-8")
        if origin is not None:
            (info / "direct_url.json").write_text(json.dumps(origin), encoding="utf-8")

    def from_wheel(self, package: str, *, path: Path | None = None, digest: str | None = "its own") -> dict:
        wheel = path or self.wheels[package]
        archive = {}
        if digest is not None:
            value = hashlib.sha256(wheel.read_bytes()).hexdigest() if digest == "its own" else digest
            archive = {"hash": f"sha256={value}", "hashes": {"sha256": value}}
        return {"archive_info": archive, "url": wheel.as_uri()}

    def editable(self, package: str, *, path: Path | None = None, flag: bool | None = True) -> dict:
        return {"dir_info": {} if flag is None else {"editable": flag}, "url": (path or self.dirs[package]).as_uri()}

    def check(self, *arguments: Path) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if not k.startswith("PYTHON")}
        env.update(PYTHONPATH=str(self.site), PYTHONDONTWRITEBYTECODE="1", PYTHONIOENCODING="utf-8")
        return subprocess.run([sys.executable, "-S", str(INSTALLED_FROM), *map(str, arguments)], env=env,
                              capture_output=True, text=True, encoding="utf-8", errors="replace", timeout=60)

    def test_an_sdk_distribution_passes_only_when_pip_recorded_what_the_check_made_as_its_origin(self):
        other = self.root / "elsewhere" / self.wheels["theseed-fs"].name     # a file of the same name, elsewhere
        other.parent.mkdir()
        other.write_bytes(b"another wheel")
        checkout = self.root / "checkout" / "theseed-fs"
        checkout.mkdir(parents=True)
        cases = (
            # (label, the mode, what is installed for theseed-fs (None: nothing), more installed, passes)
            ("every one from its wheel, its hash recorded", "wheels", lambda: self.from_wheel("theseed-fs"), (), True),
            ("every one from its wheel, no hash recorded", "wheels",
             lambda: self.from_wheel("theseed-fs", digest=None), (), True),
            ("one installed by name (no origin recorded)", "wheels", lambda: "by name", (), False),
            ("one from a file of the same name elsewhere", "wheels",
             lambda: self.from_wheel("theseed-fs", path=other), (), False),
            ("one whose recorded hash is not its wheel's", "wheels",
             lambda: self.from_wheel("theseed-fs", digest="0" * 64), (), False),
            ("one from a package index's URL", "wheels",
             lambda: {"archive_info": {}, "url": "https://index.invalid/theseed_fs-0.1.0-py3-none-any.whl"}, (), False),
            ("one installed editable instead", "wheels", lambda: self.editable("theseed-fs"), (), False),
            ("one of another version", "wheels", lambda: ("0.2.0", self.from_wheel("theseed-fs")), (), False),
            ("one not installed", "wheels", lambda: None, (), False),
            ("an SDK distribution the check did not make", "wheels", lambda: self.from_wheel("theseed-fs"),
             ("theseed-extra",), False),
            ("a third-party one besides, by name", "wheels", lambda: self.from_wheel("theseed-fs"), ("PyYAML",), True),
            ("every one editable from the copy", "dirs", lambda: self.editable("theseed-fs"), (), True),
            ("one editable from the checkout, not the copy", "dirs",
             lambda: self.editable("theseed-fs", path=checkout), (), False),
            ("one from the copy's directory, not editable", "dirs", lambda: self.editable("theseed-fs", flag=None), (),
             False),
            ("one from its wheel instead", "dirs", lambda: self.from_wheel("theseed-fs"), (), False),
        )
        for label, mode, fs, more, passes in cases:
            with self.subTest(label):
                shutil.rmtree(self.site)
                self.site.mkdir()
                for package in self.PACKAGES:
                    if package != "theseed-fs":
                        self.install(package, origin=self.from_wheel(package) if mode == "wheels"
                                     else self.editable(package))
                    else:
                        made = fs()
                        version, made = made if isinstance(made, tuple) else ("0.1.0", made)
                        if made is not None:
                            self.install(package, version, None if made == "by name" else made)
                for name in more:
                    self.install(name, "6.0.4" if name == "PyYAML" else "0.1.0",
                                 None if name == "PyYAML" else self.from_wheel("theseed-fs", path=other))
                given = [(self.wheels if mode == "wheels" else self.dirs)[p] for p in self.PACKAGES]
                done = self.check(*given)
                self.assertEqual(done.returncode, 0 if passes else 1, f"{label}:\n{done.stdout}\n{done.stderr}")
                self.assertNotIn("Traceback", done.stderr)
                if not passes:
                    problem = "theseed-extra" if more and more[0] == "theseed-extra" else "theseed-fs"
                    self.assertIn(problem, done.stderr)
                    self.assertEqual(len(done.stderr.strip().splitlines()), 1, done.stderr)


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

    @unittest.skipIf(os.name == "nt" or shutil.which("sh") is None, "the POSIX installer")
    def test_dev_install_sh_resolves_its_own_directory_with_cdpath_set(self):
        """Given as a relative path with CDPATH holding the working directory, a plain cd prints where it went: the
        installer clears CDPATH first, so its own directory is one line and pip gets this checkout's package paths."""
        with tempfile.TemporaryDirectory() as tmp:
            stub, log = Path(tmp) / "python", Path(tmp) / "pip.args"
            stub.write_text(STUB_PIP_SH, encoding="utf-8")
            stub.chmod(0o755)
            env = {k: v for k, v in os.environ.items() if k not in ("STUB_STDERR",)}
            env.update(PYTHON=str(stub), STUB_LOG=str(log), STUB_EXIT="0", CDPATH=".")
            done = subprocess.run(["sh", "sdk/python/dev-install.sh"], cwd=str(REPO), env=env, capture_output=True,
                                  text=True, encoding="utf-8", errors="replace", timeout=120)
            self.assertEqual(done.returncode, 0, done.stderr)
            self.assertEqual(log.read_text(encoding="utf-8").splitlines(), self.expected_arguments([]))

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
