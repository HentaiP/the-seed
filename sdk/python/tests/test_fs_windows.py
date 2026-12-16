#!/usr/bin/env python3
"""The windows backend of theseed.fs on Windows itself: every guard it adds, each with a test of its own.

Junctions need no privilege, so every reparse-point test that can use one does; a test that needs a symbolic link is
skipped, saying why, where this process may not make one. On any other platform the whole file is skipped.

    python sdk/python/tests/test_fs_windows.py
"""

from __future__ import annotations

import errno
import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
SOURCES = [str(p) for p in sorted(HERE.parent.glob("*/src"))]
for _src in reversed(SOURCES):
    if _src not in sys.path:
        sys.path.insert(0, _src)

from theseed import fs  # noqa: E402
from theseed.fs import SaveRoot, _windows, reports  # noqa: E402
from theseed.fs import saves as SAVES  # noqa: E402
from theseed.fs.access import PackRoot, backend_name  # noqa: E402

WINDOWS = os.name == "nt" and backend_name() == "windows"
NOT_WINDOWS = "the windows backend runs on Windows only"


def _symlinks_work() -> bool:
    if not WINDOWS:
        return False
    base = tempfile.mkdtemp(prefix="theseed-win-probe-")
    try:
        os.symlink(base, os.path.join(base, "link"), target_is_directory=True)
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(base, ignore_errors=True)


SYMLINKS = _symlinks_work()
NO_SYMLINKS = "this process may not make symbolic links (Developer Mode or an elevated session is needed)"


def junction(target: Path, at: Path) -> None:
    """A junction at `at` pointing to the directory `target` (no privilege needed)."""
    try:
        import _winapi
        _winapi.CreateJunction(str(target), str(at))
    except (ImportError, AttributeError):
        subprocess.run(["cmd", "/c", "mklink", "/J", str(at), str(target)], check=True, capture_output=True)


class Recorder:
    """Stands in for the backend's one NtCreateFile wrapper: every open it is asked for is logged, then made."""

    def __init__(self, hook=None):
        self.opens, self.hook = [], hook
        self.real = _windows._nt_open

    def __call__(self, parent, name, access, **kw):
        self.opens.append((parent is not None, name, kw.get("follow", False)))
        handle = self.real(parent, name, access, **kw)
        if self.hook is not None:
            self.hook(name)
        return handle


@unittest.skipUnless(WINDOWS, NOT_WINDOWS)
class WindowsTree(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-win-")))
        self.addCleanup(shutil.rmtree, self.base, True)
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "card.md").write_bytes(b"OUTSIDE")
        (self.outside / "victim").write_bytes(b"untouched")

    def tree(self, root: Path, files: dict) -> Path:
        for rel, data in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(data)
        return root

    def opened(self, path: Path, cls=PackRoot, **kw):
        root = cls.open(path, **kw)
        self.addCleanup(root.close)
        return root

    def assert_outside_untouched(self):
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["card.md", "victim"])
        self.assertEqual((self.outside / "victim").read_bytes(), b"untouched")


class HandleWalkTests(WindowsTree):
    def setUp(self):
        super().setUp()
        self.root = self.tree(self.base / "pack", {"zone/card.md": b"ORIGINAL", "zone/npcs/a.md": b"A"})

    def test_every_open_below_the_root_is_one_component_relative_to_a_handle(self):
        junction(self.outside, self.root / "zone" / "linked")
        pack = self.opened(self.root)
        recorder = Recorder()
        with mock.patch.object(_windows, "_nt_open", recorder):
            self.assertEqual(pack.read_bytes("zone/card.md", limit=100), b"ORIGINAL")
            self.assertEqual(pack.listdir("zone"), [("card.md", "file"), ("linked", "link"), ("npcs", "dir")])
            self.assertEqual(pack.kind("zone/npcs/a.md"), "file")
            self.assertTrue(fs.safe_file(pack.path / "zone" / "npcs" / "a.md", pack))
            self.assertTrue(pack.is_dir("zone/npcs"))
            self.assertFalse(pack.is_dir("zone/linked"))
            self.assertFalse(pack.is_dir("zone/linked/inner"))
        self.assertGreater(len(recorder.opens), 6)
        for relative, name, follow in recorder.opens:
            self.assertTrue(relative, name)                    # nothing below the root is opened by path
            self.assertNotIn("\\", name)
            self.assertNotIn("/", name)
            if name:                                           # (an empty name reopens the handle it is relative to)
                self.assertFalse(follow, name)                 # and nothing is opened through a reparse point

    def test_the_root_moved_and_replaced_by_a_junction_is_still_the_root(self):
        pack = self.opened(self.root)
        self.root.rename(self.base / "pack.moved")
        junction(self.outside, self.root)
        self.assertEqual((self.root / "card.md").read_bytes(), b"OUTSIDE")             # the trap is set
        self.assertEqual(pack.read_bytes("zone/card.md", limit=100), b"ORIGINAL")
        self.assertFalse(pack.exists("card.md"))
        self.assertEqual([e.name for e in pack.listdir()], ["zone"])

    def test_a_junction_below_the_root_is_refused_and_listed_as_a_link(self):
        junction(self.outside, self.root / "zone" / "linked")
        pack = self.opened(self.root)
        self.assertIn(("linked", "link"), pack.listdir("zone"))
        self.assertEqual(pack.kind("zone/linked"), "link")
        for act in (lambda: pack.read_bytes("zone/linked/card.md", limit=100), lambda: pack.listdir("zone/linked"),
                    lambda: pack.sub("zone/linked"), lambda: pack.read_bytes("zone/linked", limit=100)):
            with self.assertRaises(OSError):
                act()
        self.assertFalse(fs.safe_file(pack.path / "zone" / "linked" / "card.md", pack))
        self.assertFalse(pack.is_dir("zone/linked"))           # a reparse point is never resolved, not even to look

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_a_symbolic_link_to_a_file_is_refused(self):
        os.symlink(self.outside / "card.md", self.root / "zone" / "linked.md")
        pack = self.opened(self.root)
        self.assertEqual(pack.kind("zone/linked.md"), "link")
        with self.assertRaises(OSError) as caught:
            pack.read_bytes("zone/linked.md", limit=100)
        self.assertEqual(caught.exception.errno, errno.ELOOP)

    def test_a_directory_is_not_read_as_a_file(self):
        pack = self.opened(self.root)
        with self.assertRaises(OSError) as caught:
            pack.read_bytes("zone/npcs", limit=100)
        self.assertEqual(caught.exception.errno, errno.EINVAL)

    def test_names_windows_reserves_are_refused_before_anything_is_opened(self):
        pack = self.opened(self.root)
        recorder = Recorder()
        with mock.patch.object(_windows, "_nt_open", recorder):
            for bad in ("zone/CON", "zone/nul.md", "zone/card.md:hidden", "zone/card.md.", "zone/card.md ", "zone/COM¹",
                        "zone/aux.yaml", "zone\\card.md"):
                with self.subTest(bad), self.assertRaises(OSError) as caught:
                    pack.read_bytes(bad, limit=100)
                self.assertEqual(caught.exception.errno, errno.EINVAL)
        self.assertEqual(recorder.opens, [])

    def test_a_directory_moved_after_the_walk_opened_it_is_still_the_one_read(self):
        pack = self.opened(self.root)
        done = []

        def swap(name):
            if name == "zone" and not done:
                done.append(name)
                (self.root / "zone").rename(self.root / "zone.moved")
                junction(self.outside, self.root / "zone")

        with mock.patch.object(_windows, "_nt_open", Recorder(swap)):
            data = pack.read_bytes("zone/card.md", limit=100)
        self.assertEqual((done, data), (["zone"], b"ORIGINAL"))

    def test_a_directory_swapped_for_a_junction_before_the_walk_reaches_it_is_refused(self):
        pack = self.opened(self.root)
        self.assertEqual(pack.read_bytes("zone/card.md", limit=100), b"ORIGINAL")
        (self.root / "zone").rename(self.root / "zone.moved")
        junction(self.outside, self.root / "zone")
        with self.assertRaises(OSError) as caught:
            pack.read_bytes("zone/card.md", limit=100)
        self.assertEqual(caught.exception.errno, errno.ELOOP)

    def test_a_huge_directory_stops_at_the_budget_without_being_read_whole(self):
        pulled = []

        def entries(handle):
            for index in range(1_000_000):
                pulled.append(index)
                yield f"f{index:07d}.md", 0x80

        pack = self.opened(self.root)
        from theseed.core.errors import BudgetSpent
        with mock.patch.object(_windows, "_directory_entries", entries):
            with self.assertRaises(BudgetSpent):
                pack.listdir("zone", limit=50)
        self.assertEqual(len(pulled), 51)

    def test_a_deleted_root_is_gone(self):
        pack = self.opened(self.root)
        shutil.rmtree(self.root)
        junction(self.outside, self.root)
        self.assertIsNone(pack.kind("."))
        self.assertFalse(pack.is_dir())
        with self.assertRaises(FileNotFoundError):
            pack.read_bytes("card.md", limit=100)
        self.assertEqual(pack.listdir(), [])


class SaveRootTests(WindowsTree):
    def test_the_private_acl_grants_this_user_alone(self):
        """What the tests below compare with: one protected entry, full access, for this user (inherited by what a
        directory holds). The built-in Administrator account is spelled LA there, any other account by its SID."""
        user = _windows.current_user_sid()
        names = [re.escape(user)] + (["LA"] if user.endswith("-500") else [])
        for directory, flags in ((True, "OICI"), (False, "")):
            with self.subTest(directory=directory):
                self.assertRegex(_windows.private_text(directory), rf"^D:P\(A;{flags};FA;;;(?:{'|'.join(names)})\)$")

    def test_what_a_save_makes_is_private_to_this_user(self):
        save = self.opened(self.base / "made" / "save", SaveRoot, create=True)
        save.write_atomic("memory/npc/core.md", b"core")
        save.append("memory/npc/events.jsonl", b"{}\n")
        with save.lock("memory/npc/.lock"):
            pass
        for rel, directory in ((".", True), ("memory", True), ("memory/npc", True), ("memory/npc/core.md", False),
                               ("memory/npc/events.jsonl", False), ("memory/npc/.lock", False)):
            with self.subTest(rel):
                parts = [] if rel == "." else rel.split("/")
                with (_windows.walk(save.handle, parts) if directory else _windows.open_file(save.handle, parts)) as h:
                    self.assertEqual(_windows.security_text(h), _windows.private_text(directory))

    def test_a_replaced_file_goes_where_the_save_is_and_its_directory_cannot_move_meanwhile(self):
        save = self.opened(self.base / "save", SaveRoot, create=True)
        save.write_atomic("memory/core.md", b"old")
        (self.base / "save").rename(self.base / "save.moved")                   # the save itself moves away...
        junction(self.outside, self.base / "save")                              # ...and a junction takes its name
        moved, refused, real = self.base / "save.moved", [], SAVES._write_all

        def try_to_move(fd, data):
            real(fd, data)
            try:
                (moved / "memory").rename(moved / "memory.away")
            except PermissionError:
                refused.append("memory")

        with mock.patch.object(SAVES, "_write_all", side_effect=try_to_move):
            save.write_atomic("memory/core.md", b"new")
        self.assertEqual(refused, ["memory"])          # held in place while the new file below it is open
        self.assertEqual((moved / "memory" / "core.md").read_bytes(), b"new")
        self.assertEqual(sorted(p.name for p in (moved / "memory").iterdir()), ["core.md"])     # no temporary left
        self.assert_outside_untouched()

    def test_appends_removals_and_new_directories_never_go_through_a_junction(self):
        save = self.opened(self.base / "save", SaveRoot, create=True)
        junction(self.outside, self.base / "save" / "memory")
        for act in (lambda: save.append("memory/victim", b"evil"), lambda: save.write_atomic("memory/victim", b"evil"),
                    lambda: save.makedirs("memory/npc"), lambda: save.sub("memory", create=True),
                    lambda: save.lock("memory/.lock").__enter__(), lambda: save.append("memory", b"evil")):
            with self.assertRaises(OSError):
                act()
        self.assertTrue(save.remove("memory"))                 # the junction itself goes, never what it points to
        self.assertFalse(os.path.lexists(self.base / "save" / "memory"))
        self.assert_outside_untouched()

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_a_symbolic_link_where_a_file_goes_is_refused_and_removed_as_itself(self):
        save = self.opened(self.base / "save", SaveRoot, create=True)
        os.symlink(self.outside / "victim", self.base / "save" / "events.jsonl")
        with self.assertRaises(OSError) as caught:
            save.append("events.jsonl", b"evil")
        self.assertEqual(caught.exception.errno, errno.ELOOP)
        self.assertTrue(save.remove("events.jsonl"))
        self.assert_outside_untouched()

    def test_names_windows_reserves_are_never_made(self):
        save = self.opened(self.base / "save", SaveRoot, create=True)
        for bad in ("aux.md", "x.", "notes.md:stream", "memory/CON/core.md", "COM1"):
            with self.subTest(bad), self.assertRaises(OSError) as caught:
                save.write_atomic(bad, b"x")
            self.assertEqual(caught.exception.errno, errno.EINVAL)
        self.assertEqual(list((self.base / "save").iterdir()), [])


class ScratchTests(WindowsTree):
    def scratch(self):
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.base)}):
            made = fs.create_scratch()
        self.addCleanup(made.remove)                    # once only: a second remove() does nothing
        self.assertIsInstance(made, fs.scratch.WindowsScratch)
        return made

    def test_a_scratch_directory_is_private_held_in_place_and_removed_through_its_handles(self):
        scratch = self.scratch()
        scratch.write("card.md", b"TOP")
        scratch.write("zones/zone/card.md", b"WRITTEN")
        for bad in ("zones/zone/card.md", "zones/../x.md", "aux.md", "x.", "a:b", ""):
            with self.subTest(bad), self.assertRaises(fs.ScratchError):
                scratch.write(bad, b"x")
        self.assertEqual(_windows.security_text(scratch.handle), _windows.private_text(True))
        scratch.verify()
        with self.assertRaises(PermissionError):           # its directories are open: Windows will not move it
            scratch.path.rename(self.base / "moved")
        with scratch.root() as written:
            self.assertEqual(written.read_bytes("zones/zone/card.md", limit=100), b"WRITTEN")
            self.assertEqual(written.read_bytes("card.md", limit=100), b"TOP")
        self.assertEqual(scratch.remove(), [])
        self.assertFalse(os.path.lexists(scratch.path))

    def test_a_scratch_directory_moved_away_is_noticed_and_still_removed_where_it_went(self):
        scratch = self.scratch()
        scratch.write("card.md", b"WRITTEN")              # nothing below it is open now: it can be moved
        with scratch.root() as written:
            scratch.path.rename(self.base / "moved")
            junction(self.outside, scratch.path)
            self.assertEqual(written.read_bytes("card.md", limit=100), b"WRITTEN")
        with self.assertRaises(fs.ScratchError):
            scratch.verify()
        self.assertEqual(scratch.remove(), [])
        self.assertFalse((self.base / "moved").exists())
        self.assert_outside_untouched()


class ReportTests(WindowsTree):
    def test_a_report_is_never_written_through_a_junction_below_the_pack_root(self):
        pack = self.base / "pack"
        pack.mkdir()
        junction(self.outside, pack / "reports")
        with self.assertRaises(reports.UnsafeReportPath):
            reports.write_report(pack / "reports" / "out.md", "evil", boundary=pack)
        self.assert_outside_untouched()

    def test_a_junction_in_the_pack_is_refused_however_the_pack_root_is_spelled(self):
        pack = self.base / "pack"
        pack.mkdir()
        junction(self.outside, pack / "reports")
        for spelling in (self.base / "PACK", self.base / "Pack"):
            with self.subTest(str(spelling)), self.assertRaises(reports.UnsafeReportPath):
                reports.write_report(spelling / "reports" / "out.md", "evil", boundary=pack)
        self.assert_outside_untouched()

    def test_a_report_and_the_directories_made_for_it_are_private_to_this_user(self):
        reports.write_report(self.base / "made" / "out.md", "x", boundary=self.base)
        with _windows.open_root(self.base) as top, _windows.walk(top, ["made"]) as made, \
                _windows.open_file(made, ["out.md"]) as written:
            self.assertEqual(_windows.security_text(made), _windows.private_text(True))
            self.assertEqual(_windows.security_text(written), _windows.private_text(False))

    def test_a_report_is_written_and_replaced_through_handles(self):
        target = self.base / "a" / "b" / "out.md"
        reports.write_report(target, "第一版\n", boundary=self.base)
        reports.write_report(target, "第二版\n", boundary=self.base)
        self.assertEqual(target.read_bytes(), "第二版\n".encode())
        self.assertEqual(sorted(p.name for p in target.parent.iterdir()), ["out.md"])

    def test_report_identity_ends_at_an_unavailable_drive_or_share(self):
        """A drive letter this machine does not have and an SMB share that is not there (checked to fail fast, not to
        wait on a network answer): the climb stops at the root that is its own parent instead of splitting it forever."""
        absent = [letter for letter in "ZYXWVUTSRQPONMLKJIHGFEDCBA" if not os.path.exists(letter + ":\\")]
        if not absent:
            self.skipTest("every drive letter is present here")
        for directory in (absent[0] + ":\\seed-no-such-dir\\deeper",
                          "\\\\127.0.0.1\\seed-no-such-share-xyz\\dir"):
            with self.subTest(directory=directory):
                started = time.monotonic()
                with self.assertRaises(reports.UnsafeReportPath):
                    reports.report_identity(directory, "r.md")
                self.assertLess(time.monotonic() - started, 5)

    def test_a_junction_swapped_in_after_the_check_is_refused_by_the_walk(self):
        folder = self.base / "a"
        folder.mkdir()
        real = _windows.walk

        def swap(start, parts, **kw):
            if parts and parts[-1] == "a" and not (self.base / "a.moved").exists():
                folder.rename(self.base / "a.moved")
                junction(self.outside, folder)
            return real(start, parts, **kw)

        with mock.patch.object(_windows, "walk", swap):
            with self.assertRaises(OSError):
                reports.write_report(folder / "victim", "evil", boundary=self.base)
        self.assert_outside_untouched()


class SignalTests(WindowsTree):
    """Ctrl+Break (SIGBREAK) ends a command through its termination path; raised inside the child, so no console is
    needed."""

    def run_child(self, code: str) -> subprocess.CompletedProcess:
        env = dict(os.environ, PYTHONPATH=os.pathsep.join(SOURCES), PYTHONDONTWRITEBYTECODE="1")
        return subprocess.run([sys.executable, "-c", code], capture_output=True, timeout=60, env=env)

    def test_the_command_line_turns_ctrl_break_into_its_exit(self):
        done = self.run_child("import signal, sys\nfrom theseed.cli import signals\nsignals.install()\n"
                              "try:\n    signal.raise_signal(signal.SIGBREAK)\n"
                              "except signals.Terminated as exc:\n    sys.exit(exc.code)\nsys.exit(3)\n")
        self.assertEqual(done.returncode, 128 + 21, done.stderr)

    def test_the_mcp_server_turns_ctrl_break_into_its_exit(self):
        """Ctrl+Break, and Ctrl+C (SIGINT, from its default as a console gives it), each through the server's own
        handler: its exit status, 128 + the signal's number."""
        for name, number in (("SIGBREAK", 21), ("SIGINT", 2)):
            with self.subTest(name):
                done = self.run_child("import signal, sys\nfrom theseed.mcp import stdio, termination\n"
                                      "signal.signal(signal.SIGINT, signal.default_int_handler)\n"
                                      "stdio.install_termination_handlers()\n"
                                      f"try:\n    signal.raise_signal(signal.{name})\n"
                                      "except termination.TerminationSignal as exc:\n    sys.exit(exc.code)\n"
                                      "except KeyboardInterrupt:\n    sys.exit(4)\nsys.exit(3)\n")
                self.assertEqual(done.returncode, 128 + number, done.stderr)


class OutputTests(WindowsTree):
    def test_a_command_writes_utf8_into_a_pipe(self):
        example = Path(SOURCES[0]).parents[3] / "kernel" / "runtime" / "examples" / "mistweir"
        env = {k: v for k, v in os.environ.items() if k not in ("PYTHONIOENCODING", "PYTHONUTF8")}
        env.update(PYTHONPATH=os.pathsep.join(SOURCES), PYTHONDONTWRITEBYTECODE="1")
        done = subprocess.run([sys.executable, "-c", "import sys; from theseed.cli import main; sys.exit(main(sys.argv[1:]))",
                               "audit", str(example), "--strict"], capture_output=True, timeout=120, env=env)
        self.assertEqual(done.returncode, 0, done.stderr.decode("utf-8", "replace"))
        self.assertIn("## ✓ zones/zone-001".encode("utf-8"), done.stdout)


if __name__ == "__main__":
    unittest.main()
