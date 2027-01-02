#!/usr/bin/env python3
"""Offline tests for theseed.fs.SaveRoot: the one writable root, pinned by descriptor, refusing links and special files.

    python sdk/python/tests/test_saves.py
"""

from __future__ import annotations

import contextlib
import errno
import multiprocessing
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed.fs import SaveRoot, _posix, _windows  # noqa: E402
from theseed.fs import saves as SAVES  # noqa: E402
from theseed.fs.access import backend_name  # noqa: E402

POSIX = _posix.HAVE_DIR_FD and os.name == "posix"
PINNED = backend_name() in ("posix", "windows")


def _symlinks_work() -> bool:
    """Whether this process may make a symbolic link (Windows needs Developer Mode or an elevated session)."""
    if not hasattr(os, "symlink"):
        return False
    base = tempfile.mkdtemp(prefix="theseed-save-probe-")
    try:
        os.symlink(base, os.path.join(base, "link"), target_is_directory=True)
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(base, ignore_errors=True)


SYMLINKS = _symlinks_work()
NO_SYMLINKS = "symbolic links cannot be made here (on Windows that needs Developer Mode or an elevated session)"


def mode(path: Path) -> int:
    return stat.S_IMODE(os.lstat(path).st_mode)


def locked(save: SaveRoot, rel: str) -> None:
    """Take the lock `rel` of `save` and give it back."""
    with save.lock(rel, timeout=5):
        pass


class TempSave(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-save-")))
        self.addCleanup(shutil.rmtree, self.base, True)

    def opened(self, path: Path, **kw) -> SaveRoot:
        save = SaveRoot.open(path, **kw)
        self.addCleanup(save.close)
        return save


def _create_together(base, ready, index):
    with SaveRoot.open(base) as save:
        ready.wait(timeout=10)
        with save.lock(".lock"):
            pass
        ready.wait(timeout=10)
        save.append("log", f"{index}\n".encode())


@unittest.skipUnless(POSIX, "needs a directory descriptor")
class ConcurrentCreationTests(TempSave):
    def race(self, save, name, disappearances):
        calls = []
        real_open = os.open

        def opening(path, flags, *args, **kw):
            if path == name:
                calls.append(flags)
                if len(calls) <= 2 * disappearances:
                    if len(calls) % 2:
                        raise FileExistsError(errno.EEXIST, "already there")
                    raise FileNotFoundError(errno.ENOENT, "gone")
            return real_open(path, flags, *args, **kw)

        with mock.patch.object(os, "open", opening):
            if name == ".lock":
                locked(save, name)
            else:
                save.append(name, b"x")
        return calls

    def test_disappearing_file_is_retried(self):
        save = self.opened(self.base)
        for name in (".lock", "log"):
            with self.subTest(name=name):
                calls = self.race(save, name, 1)
                create = os.O_CREAT | os.O_EXCL
                self.assertEqual([flags & create for flags in calls], [create, 0, create])
                self.assertEqual(calls[0], calls[1] | create)
                self.assertEqual(calls[0], calls[2])

    def test_retry_is_bounded(self):
        save = self.opened(self.base)
        for name in (".lock", "log"):
            with self.subTest(name=name), self.assertRaises(FileNotFoundError):
                self.race(save, name, 20)

    def test_threads_and_processes_create_one_file(self):
        ctx = multiprocessing.get_context("spawn")
        for worker, barrier in ((threading.Thread, threading.Barrier), (ctx.Process, ctx.Barrier)):
            with self.subTest(worker=worker):
                base = self.base / worker.__name__
                base.mkdir()
                ready = barrier(3)
                workers = [worker(target=_create_together, args=(base, ready, i)) for i in range(3)]
                for job in workers:
                    job.start()
                for job in workers:
                    job.join(timeout=25)
                    self.assertFalse(job.is_alive())
                    self.assertEqual(getattr(job, "exitcode", 0), 0)
                self.assertEqual((base / ".lock").read_bytes(), b"")
                self.assertEqual(sorted((base / "log").read_bytes().splitlines()), [b"0", b"1", b"2"])


class SaveRootTests(TempSave):
    def test_open_makes_the_directory_only_when_asked(self):
        with self.assertRaises(OSError):
            SaveRoot.open(self.base / "missing")
        save = self.opened(self.base / "a" / "save", create=True)
        self.assertTrue((self.base / "a" / "save").is_dir())
        self.assertEqual(save.path, self.base / "a" / "save")
        if POSIX:
            self.assertEqual(mode(self.base / "a" / "save"), 0o700)
            self.assertIsInstance(save.fd, int)
        (self.base / "file").write_text("x", encoding="utf-8")
        with self.assertRaises(OSError):
            SaveRoot.open(self.base / "file", create=True)

    def test_files_are_replaced_atomically_and_privately(self):
        save = self.opened(self.base, create=True)
        save.write_atomic("memory/npc-a/core.md", "第一版\n".encode())
        save.write_atomic("memory/npc-a/core.md", "第二版\n".encode())
        self.assertEqual((self.base / "memory" / "npc-a" / "core.md").read_text(encoding="utf-8"), "第二版\n")
        self.assertEqual(save.read_text("memory/npc-a/core.md", limit=100), "第二版\n")
        self.assertEqual(sorted(p.name for p in (self.base / "memory" / "npc-a").iterdir()), ["core.md"])   # no temporary left
        if POSIX:
            self.assertEqual(mode(self.base / "memory"), 0o700)
            self.assertEqual(mode(self.base / "memory" / "npc-a"), 0o700)
            self.assertEqual(mode(self.base / "memory" / "npc-a" / "core.md"), 0o600)

    def test_a_disk_that_takes_nothing_is_a_failure_and_no_wait_without_end(self):
        with mock.patch.object(SAVES.os, "write", side_effect=[2, 0]) as write, self.assertRaises(OSError) as caught:
            SAVES._write_all(-1, b"after")
        self.assertEqual((caught.exception.errno, write.call_count), (errno.ENOSPC, 2))

    def test_a_failed_write_leaves_the_old_file_and_no_temporary(self):
        save = self.opened(self.base, create=True)
        save.write_atomic("world.json", b"old")
        with mock.patch.object(SAVES, "_write_all", side_effect=OSError(errno.ENOSPC, "full")):
            with self.assertRaises(OSError):
                save.write_atomic("world.json", b"new")
        self.assertEqual((self.base / "world.json").read_bytes(), b"old")
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), ["world.json"])

    def test_appends_go_to_the_end_and_make_the_file_privately(self):
        save = self.opened(self.base, create=True)
        save.append("memory/npc-a/events.jsonl", b'{"id": 1}\n')
        save.append("memory/npc-a/events.jsonl", b'{"id": 2}\n')
        self.assertEqual((self.base / "memory/npc-a/events.jsonl").read_bytes(), b'{"id": 1}\n{"id": 2}\n')
        if POSIX:
            self.assertEqual(mode(self.base / "memory/npc-a/events.jsonl"), 0o600)

    def test_reads_are_bounded(self):
        save = self.opened(self.base, create=True)
        save.write_atomic("big", b"x" * 100)
        self.assertEqual(save.read_bytes("big", limit=100), b"x" * 100)
        with self.assertRaises(OSError) as caught:
            save.read_bytes("big", limit=99)
        self.assertEqual(caught.exception.errno, errno.EFBIG)

    def test_a_path_that_is_not_plainly_below_the_root_is_refused(self):
        save = self.opened(self.base, create=True)
        for rel in ("../x", "a/../b", "/etc/passwd", "a//b", "", "."):
            with self.subTest(rel):
                with self.assertRaises(OSError):
                    save.write_atomic(rel, b"x")
                with self.assertRaises(OSError):
                    save.append(rel, b"x")
        self.assertEqual(list(self.base.iterdir()), [])

    def test_listing_removing_and_making_directories(self):
        save = self.opened(self.base, create=True)
        save.makedirs("memory/npc-a")
        save.makedirs("memory/npc-b")
        save.write_atomic("memory/npc-b/core.md", b"x")
        self.assertEqual([(e.name, e.kind) for e in save.listdir("memory")], [("npc-a", "dir"), ("npc-b", "dir")])
        self.assertEqual(save.listdir("nothing/here"), [])
        self.assertTrue(save.remove("memory/npc-b/core.md"))
        self.assertFalse(save.remove("memory/npc-b/core.md"))
        self.assertFalse(save.remove("nothing/here"))
        with self.assertRaises(OSError):
            save.remove("memory/npc-a")                       # a directory is not removed this way
        sub = save.sub("memory/npc-c", create=True)
        self.addCleanup(sub.close)
        sub.write_atomic("core.md", b"c")
        self.assertEqual((self.base / "memory/npc-c/core.md").read_bytes(), b"c")
        self.assertIsInstance(sub, SaveRoot)


class HardLinkTests(TempSave):
    """A file with other names is never changed in place: a change through one name would change every other one."""

    def setUp(self):
        super().setUp()
        self.save = self.opened(self.base / "save", create=True)
        self.victim = self.base / "victim"
        self.victim.write_bytes(b"untouched\n")

    def link(self, rel: str) -> Path:
        target = self.base / "save" / rel
        target.parent.mkdir(parents=True, exist_ok=True)
        try:
            os.link(self.victim, target)
        except OSError:
            self.skipTest("this file system has no hard links")
        return target

    def test_an_append_to_a_file_with_other_links_is_refused(self):
        self.link("memory/npc/events.jsonl")
        with self.assertRaises(OSError) as caught:
            self.save.append("memory/npc/events.jsonl", b'{"evil": 1}\n')
        self.assertEqual(caught.exception.errno, errno.EMLINK)
        self.assertEqual(self.victim.read_bytes(), b"untouched\n")

    def test_a_lock_file_with_other_links_is_refused(self):
        self.link("memory/npc/.lock")
        with self.assertRaises(OSError) as caught, self.save.lock("memory/npc/.lock"):
            pass
        self.assertEqual(caught.exception.errno, errno.EMLINK)

    def test_a_replace_leaves_the_other_names_alone(self):
        self.link("core.md")
        self.save.write_atomic("core.md", b"new")                 # the name is replaced, the other one keeps its file
        self.assertEqual(self.victim.read_bytes(), b"untouched\n")
        self.assertEqual((self.base / "save" / "core.md").read_bytes(), b"new")


LOCKER = """
import sys, time
sys.path[:0] = sys.argv[3].split(__import__("os").pathsep)
from theseed.fs import SaveRoot
with SaveRoot.open(sys.argv[1]) as save, save.lock(sys.argv[2]):
    print("held", flush=True)
    sys.stdin.readline()
"""


class DoneTests(unittest.TestCase):
    def test_what_was_done_is_not_said_to_have_failed_for_what_a_close_says(self):
        """Each close of the operating system in turn fails, once it has closed: the operation is done and says so, or it says that it
        failed and nothing of it is there."""
        real = os.close
        for operation in ("write_atomic", "append", "mkdir", "remove", "publish", "lock"):
            for at in range(50):
                with self.subTest(operation, at=at), tempfile.TemporaryDirectory() as folder, SaveRoot.open(Path(folder) / "save", create=True) as root:
                    root.mkdir("below")
                    if operation in ("append", "remove", "write_atomic"):
                        root.write_atomic("below/x", b"old")
                    left = [at]

                    def close(fd):
                        real(fd)
                        left[0] -= 1
                        if left[0] == -1:
                            raise OSError(errno.EIO, "I/O error")
                    there = Path(folder) / "save" / "below"
                    before = there.joinpath("x").read_bytes() if there.joinpath("x").exists() else None
                    done = {"write_atomic": b"new", "append": b"oldnew", "publish": b"new", "remove": None}.get(operation)
                    with mock.patch.object(os, "close", close):
                        try:
                            if operation == "lock":
                                with root.lock("below/.lock"):
                                    root.write_atomic("y", b"changed inside it")
                            else:
                                getattr(root, operation)("below/x", *([b"new"] if operation in ("write_atomic", "append", "publish") else []))
                            failed = False
                        except OSError as failure:
                            self.assertEqual(failure.errno, errno.EIO)
                            failed = True
                    if operation == "mkdir":
                        self.assertEqual((there / "x").is_dir(), not failed)
                    elif operation == "lock":
                        self.assertEqual((there.parent / "y").exists(), not failed)
                    else:
                        self.assertEqual(there.joinpath("x").read_bytes() if there.joinpath("x").exists() else None, before if failed else done)
                    if left[0] >= 0:
                        break
            self.assertLess(at, 49)


class ListingTests(unittest.TestCase):
    def test_a_directory_that_goes_between_the_look_and_the_listing_is_one_that_is_not_there(self):
        with tempfile.TemporaryDirectory() as folder, SaveRoot.open(folder) as root:
            for at in (0, 1):                      # (looked at first, and again once the listing found nothing)
                root.mkdir("below")
                real, left = SaveRoot.look, [at]

                def look(this, rel):
                    said = real(this, rel)
                    if not left[0]:
                        os.rmdir(Path(folder) / "below")
                    left[0] -= 1
                    return said
                with mock.patch.object(SaveRoot, "look", look):
                    self.assertEqual(root.listdir("below"), [])
                if (Path(folder) / "below").exists():
                    root.rmdir("below") if root.backend != "windows" else os.rmdir(Path(folder) / "below")


class HeldWhileClosedTests(unittest.TestCase):
    """A root that is closed holds nothing, and reaches nothing by its path, whatever was under way."""

    def setUp(self):
        self.folder = Path(os.path.realpath(tempfile.mkdtemp()))
        self.addCleanup(shutil.rmtree, self.folder, True)
        self.root = SaveRoot.open(self.folder / "save", create=True)
        self.addCleanup(self.root.close)

    def test_a_lock_that_is_given_while_the_root_is_closed_is_let_go_of(self):
        real, closing = SAVES._try_lock, []

        def given(fd):
            said = real(fd)
            if not closing:
                closing.append(threading.Thread(target=self.root.close, daemon=True))
                closing[0].start(), closing[0].join(20)
                self.assertFalse(closing[0].is_alive())             # it waits for no lock that is waited for
            return said
        with mock.patch.object(SAVES, "_try_lock", given), self.assertRaisesRegex(ValueError, "closed root"):
            self.root.hold_lock("a.lock")
        with SaveRoot.open(self.folder / "save") as other:
            other.hold_lock("a.lock", timeout=0)
        self.assertFalse(self.root.holds_lock("a.lock"))

    def test_two_threads_that_ask_for_one_lock_both_have_it(self):
        real, second, said = SAVES._try_lock, [], []

        def given(fd):
            if not second:                                         # the other asks while this one is being given it
                second.append(threading.Thread(target=lambda: said.append(self.root.hold_lock("a.lock", timeout=20)), daemon=True))
                second[0].start()
            return real(fd)
        with mock.patch.object(SAVES, "_try_lock", given):
            self.root.hold_lock("a.lock")
            second[0].join(20)
        self.assertEqual((said, self.root.holds_lock("a.lock")), ([None], True))
        self.root.release_lock("a.lock")
        with SaveRoot.open(self.folder / "save") as other:
            other.hold_lock("a.lock", timeout=0)

    def test_whoever_waits_for_one_lock_holds_up_nobody_who_asks_for_another(self):
        with SaveRoot.open(self.folder / "save") as other:
            other.hold_lock("a.lock")
            real, waiting, said = SAVES._try_lock, threading.Event(), []

            def tried(fd):
                given = real(fd)
                if not given:
                    waiting.set()
                return given
            with mock.patch.object(SAVES, "_try_lock", tried):
                first = threading.Thread(target=lambda: said.append(self.root.hold_lock("a.lock", timeout=20)), daemon=True)
                first.start()
                self.assertTrue(waiting.wait(10))
                self.root.hold_lock("b.lock", timeout=0)
                self.assertTrue(first.is_alive())
                other.release_lock("a.lock")
                first.join(20)
        self.assertEqual((said, self.root.holds_lock("a.lock"), self.root.holds_lock("b.lock")), ([None], True, True))

    def test_what_is_under_way_when_the_root_is_closed_does_not_go_on_by_its_path(self):
        """Closed right after each time an operation asked whether it is open: it fails, or was done already, and nothing is read or
        written by the path."""
        self.root.write_atomic("x", b"old")
        live = SaveRoot._live
        operations = {"write_atomic": ("x", b"new"), "append": ("x", b"new"), "publish": ("y", b"new"), "remove": ("x",), "mkdir": ("d",),
                      "makedirs": ("d",), "listdir": (".",), "look": ("x",)}
        for operation, arguments in {**operations, "read_bytes": ("x",)}.items():
            for at in range(20):
                with self.subTest(operation, at=at):
                    root, left = SaveRoot.open(self.folder / "save"), [at]
                    self.addCleanup(root.close)

                    def open_until_now(this):
                        live(this)
                        if this is root:
                            left[0] -= 1
                            if left[0] == -1:
                                root.close()
                    by_path = mock.patch.object(os, "lstat", side_effect=AssertionError("by its path"))
                    with mock.patch.object(SaveRoot, "_live", open_until_now), by_path:
                        try:
                            getattr(root, operation)(*arguments, **({"limit": 10} if operation == "read_bytes" else {}))
                        except (ValueError, OSError):
                            pass
                        else:
                            self.assertGreaterEqual(left[0], 0)
                if left[0] >= 0:
                    break
                self.assertEqual({p.name: p.read_bytes() for p in (self.folder / "save").iterdir()}, {"x": b"old"})
            for name in ("y", "d"):
                if (self.folder / "save" / name).is_dir():
                    (self.folder / "save" / name).rmdir()
                elif (self.folder / "save" / name).exists():
                    (self.folder / "save" / name).unlink()
            (self.folder / "save" / "x").write_bytes(b"old")


class LockTests(TempSave):
    def setUp(self):
        super().setUp()
        self.save = self.opened(self.base / "save", create=True)

    def test_a_lock_is_exclusive_between_roots_and_is_given_back(self):
        other = self.opened(self.base / "save")
        with self.save.lock("memory/npc/.lock"):
            started = time.monotonic()
            with self.assertRaises(TimeoutError), other.lock("memory/npc/.lock", timeout=0.3):
                pass
            self.assertGreaterEqual(time.monotonic() - started, 0.25)
        with other.lock("memory/npc/.lock", timeout=5):           # given back when the block ended
            pass
        if POSIX:
            self.assertEqual(mode(self.base / "save" / "memory" / "npc" / ".lock"), 0o600)

    def test_a_lock_is_exclusive_between_processes(self):
        import subprocess
        sources = os.pathsep.join(str(p) for p in sorted(HERE.parent.glob("*/src")))
        holder = subprocess.Popen([sys.executable, "-c", LOCKER, str(self.base / "save"), "memory/npc/.lock", sources],
                                  stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True)
        try:
            self.assertEqual(holder.stdout.readline().strip(), "held")
            with self.assertRaises(TimeoutError), self.save.lock("memory/npc/.lock", timeout=0.3):
                pass
            holder.stdin.write("done\n")
            holder.stdin.flush()
            self.assertEqual(holder.wait(timeout=60), 0)
            with self.save.lock("memory/npc/.lock", timeout=5):
                pass
        finally:
            if holder.poll() is None:
                holder.kill()
                holder.wait()
            holder.stdin.close()
            holder.stdout.close()

    @unittest.skipUnless(backend_name() == "posix", "a lock file that is open stays on this platform")
    def test_a_lock_whose_file_went_while_it_was_waited_for_is_not_given(self):
        """Its holder takes the file away with its directory: the one that waited would hold what keeps nobody out."""
        out, refused = [], threading.Event()
        real = SAVES._try_lock

        def trying(fd):                              # the one that waits has the file open, and was told no
            given = real(fd)
            if not given:
                refused.set()
            return given

        def waiting():
            with SaveRoot.open(self.base / "one") as other:
                try:
                    with other.lock("memory/npc/.lock"):
                        out.append("held")
                except FileNotFoundError as failure:
                    out.append(failure.errno)
        with SaveRoot.open(self.base / "one", create=True) as save, mock.patch.object(SAVES, "_try_lock", trying):
            with save.lock("memory/npc/.lock"):
                thread = threading.Thread(target=waiting)
                thread.start()
                self.assertTrue(refused.wait(10))
                with self.assertRaises(OSError):
                    save.rmdir("memory/npc")                                   # not empty
                save.remove("memory/npc/.lock")
                save.rmdir("memory/npc")
            thread.join(10)
            self.assertEqual(out, [errno.ENOENT])
            self.assertIsNone(save.kind("memory/npc"))
            for name in ("memory/npc", "world.json", "link"):                # not there, a file, a link to a directory
                with self.subTest(name):
                    if name == "world.json":
                        save.write_atomic(name, b"{}")
                    elif name == "link":
                        (self.base / "one" / "link").symlink_to("memory")
                    with self.assertRaises(OSError):
                        save.rmdir(name)
            self.assertEqual(save.kind("memory"), "dir")

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_a_lock_is_never_taken_through_a_link(self):
        outside = self.base / "outside"
        outside.write_bytes(b"")
        os.symlink(outside, self.base / "save" / ".lock")
        with self.assertRaises(OSError), self.save.lock(".lock"):
            pass


class ClosedSaveTests(TempSave):
    def test_a_closed_save_refuses_every_write_and_read(self):
        save = SaveRoot.open(self.base / "save", create=True)
        save.write_atomic("world.json", b"kept")
        save.close()
        for label, act in (("write_atomic", lambda: save.write_atomic("world.json", b"new")),
                           ("append", lambda: save.append("memory/npc/events.jsonl", b"x\n")),
                           ("makedirs", lambda: save.makedirs("memory/npc")), ("remove", lambda: save.remove("world.json")),
                           ("sub", lambda: save.sub("memory", create=True)), ("listdir", lambda: save.listdir()),
                           ("read_bytes", lambda: save.read_bytes("world.json", limit=10)),
                           ("read_text", lambda: save.read_text("world.json", limit=10))):
            with self.subTest(label), self.assertRaises(ValueError):
                act()
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()), ["world.json"])
        self.assertEqual((self.base / "save" / "world.json").read_bytes(), b"kept")


@unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
class LinksAndSpecialFilesTests(TempSave):
    def setUp(self):
        super().setUp()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        (self.outside / "victim").write_text("untouched", encoding="utf-8")
        self.save = self.opened(self.base / "save", create=True)

    def assert_outside_untouched(self):
        self.assertEqual((self.outside / "victim").read_text(encoding="utf-8"), "untouched")
        self.assertEqual(sorted(p.name for p in self.outside.iterdir()), ["victim"])

    def test_a_link_where_a_file_goes_is_refused_and_what_it_points_to_is_untouched(self):
        os.symlink(self.outside / "victim", self.base / "save" / "core.md")
        for write in (lambda: self.save.write_atomic("core.md", b"evil"), lambda: self.save.append("core.md", b"evil"),
                      lambda: self.save.read_bytes("core.md", limit=100), lambda: locked(self.save, "core.md")):
            with self.assertRaises(OSError):
                write()
        self.assert_outside_untouched()
        self.assertTrue((self.base / "save" / "core.md").is_symlink())

    def test_a_link_on_the_way_is_never_followed(self):
        os.symlink(self.outside, self.base / "save" / "memory")
        for write in (lambda: self.save.write_atomic("memory/npc/core.md", b"evil"),
                      lambda: self.save.append("memory/npc/events.jsonl", b"evil"),
                      lambda: self.save.makedirs("memory/npc"), lambda: locked(self.save, "memory/.lock"),
                      lambda: self.save.sub("memory", create=True)):
            with self.assertRaises(OSError):
                write()
        self.assert_outside_untouched()

    def test_a_link_where_a_file_goes_is_refused_before_anything_is_written(self):
        os.symlink(self.outside / "victim", self.base / "save" / "core.md")
        with mock.patch.object(SAVES, "_write_all") as written:
            with self.assertRaises(OSError):
                self.save.write_atomic("core.md", b"evil")
        written.assert_not_called()

    def test_a_link_planted_while_the_new_file_is_written_is_refused_at_the_swap(self):
        real = SAVES._write_all

        def plant(fd, data):
            real(fd, data)
            os.symlink(self.outside / "victim", self.base / "save" / "core.md")
        with mock.patch.object(SAVES, "_write_all", side_effect=plant):
            with self.assertRaises(OSError) as caught:
                self.save.write_atomic("core.md", b"evil")
        self.assertEqual(caught.exception.errno, errno.ELOOP)
        self.assertTrue((self.base / "save" / "core.md").is_symlink())
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()), ["core.md"])    # no temporary left
        self.assert_outside_untouched()

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_a_fifo_with_a_reader_is_refused_by_its_type_and_gets_nothing(self):
        fifo = self.base / "save" / "events.jsonl"
        os.mkfifo(fifo)
        reader = os.open(fifo, os.O_RDONLY | os.O_NONBLOCK)          # the open for writing would succeed now
        self.addCleanup(os.close, reader)
        with self.assertRaises(OSError):
            self.save.append("events.jsonl", b"x")
        self.assertEqual(os.read(reader, 10), b"")                    # nothing was written into the pipe

    @unittest.skipUnless(hasattr(os, "mkfifo"), "needs FIFOs")
    def test_a_fifo_is_refused_without_waiting(self):
        os.mkfifo(self.base / "save" / "events.jsonl")
        for act in (lambda: self.save.append("events.jsonl", b"x"), lambda: self.save.write_atomic("events.jsonl", b"x"),
                    lambda: self.save.read_bytes("events.jsonl", limit=10), lambda: locked(self.save, "events.jsonl")):
            with self.assertRaises(OSError):
                act()

    def test_a_directory_where_a_file_goes_is_refused(self):
        (self.base / "save" / "world.json").mkdir()
        for act in (lambda: self.save.write_atomic("world.json", b"x"), lambda: self.save.append("world.json", b"x")):
            with self.assertRaises(OSError):
                act()


@unittest.skipUnless(PINNED and SYMLINKS, "needs a backend that pins the save (posix or windows), and symbolic links")
class PinnedSaveTests(TempSave):
    def test_writes_follow_the_directory_opened_not_its_name(self):
        save = self.opened(self.base / "outer" / "save", create=True)
        (self.base / "decoy").mkdir()
        if os.name == "nt":             # an ancestor cannot be renamed there while the save is open: the save itself is
            with self.assertRaises(PermissionError):
                (self.base / "outer").rename(self.base / "outer.moved")
            (self.base / "outer" / "save").rename(self.base / "outer" / "save.moved")
            os.symlink(self.base / "decoy", self.base / "outer" / "save")
            moved = self.base / "outer" / "save.moved"
        else:
            (self.base / "outer").rename(self.base / "outer.moved")             # an ancestor is swapped for a link
            os.symlink(self.base / "decoy", self.base / "outer")
            (self.base / "decoy" / "save").mkdir()
            moved = self.base / "outer.moved" / "save"
        save.write_atomic("world.json", b"kept")
        save.append("memory/npc/events.jsonl", b"kept\n")
        self.assertEqual((moved / "world.json").read_bytes(), b"kept")
        self.assertEqual((moved / "memory/npc/events.jsonl").read_bytes(), b"kept\n")
        decoy = self.base / "decoy" / ("" if os.name == "nt" else "save")
        self.assertEqual(list(decoy.iterdir()), [])


WINDOWS = os.name == "nt"


def fallback():
    """The patches that make SaveRoot.open choose the fallback backend."""
    return (mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False))


class SameDirectoryTests(TempSave):
    def test_the_directories_that_were_opened_are_compared_and_not_what_their_paths_name_now(self):
        for name, patches in (("this system", ()), ("fallback", fallback())):
            with self.subTest(name), contextlib.ExitStack() as patched:
                for patch in patches:
                    patched.enter_context(patch)
                outer = self.base / name
                outer.mkdir()
                first = self.opened(outer / "save", create=True)
                self.assertTrue(first.same_directory(self.opened(outer / "save")))
                (outer / "save").rename(outer / "moved")
                second = self.opened(outer / "save", create=True)              # another directory where it was
                self.assertFalse(first.same_directory(second))
                self.assertFalse(second.same_directory(first))
                self.assertTrue(first.same_directory(self.opened(outer / "moved")))
                second.close()
                (outer / "save").rmdir()
                self.assertTrue(first.same_directory(self.opened(outer / "moved")))         # nothing is at its path any more


class PublishTests(TempSave):
    """`publish` gives a name exclusively and whole: never over what is there, never a part of the data."""

    def check(self, save: SaveRoot, where: Path) -> None:
        save.publish("secrets/token", b"first")
        self.assertEqual(save.read_bytes("secrets/token", limit=10), b"first")
        with self.assertRaises(FileExistsError):
            save.publish("secrets/token", b"second")
        self.assertEqual((where / "secrets" / "token").read_bytes(), b"first")             # never replaced
        self.assertEqual(sorted(p.name for p in (where / "secrets").iterdir()), ["token"])  # no temporary left
        if SYMLINKS:
            os.symlink(self.base / "elsewhere", where / "secrets" / "dangling")
            with self.assertRaises(FileExistsError):
                save.publish("secrets/dangling", b"x")
            self.assertFalse(os.path.lexists(self.base / "elsewhere"))              # nothing written through it

    def test_a_name_is_published_once(self):
        self.check(self.opened(self.base / "save", create=True), self.base / "save")

    def test_the_fallback_backend_publishes_once_too(self):
        patches = fallback()
        with patches[0], patches[1]:
            save = self.opened(self.base / "save", create=True)
            self.assertEqual(save.backend, "fallback")
            self.check(save, self.base / "save")

    def test_a_directory_made_by_someone_else_meanwhile_is_used(self):
        """Two writers making the same new directory at once: the one that finds it made opens it as found."""
        real = os.mkdir

        def raced(path, *args, **kw):
            real(path, *args, **kw)             # the other writer was first
            return real(path, *args, **kw)      # FileExistsError
        for name, patches in (("this system", ()), ("fallback", fallback())):
            with self.subTest(backend=name):
                where = self.base / name
                for patch in patches:
                    patch.start()
                try:
                    save = self.opened(where, create=True)
                    with mock.patch("os.mkdir", side_effect=raced):
                        if save.handle is None:
                            save.write_atomic("a/b/c", b"data")
                            save.publish("d/e", b"data")
                finally:
                    for patch in patches:
                        patch.stop()
                if save.handle is None:
                    self.assertEqual((where / "a" / "b" / "c").read_bytes(), b"data")
                    self.assertEqual((where / "d" / "e").read_bytes(), b"data")


@unittest.skipIf(WINDOWS, "the windows backend gives the name through the handle of the file it wrote: no name is linked")
class PublishSwapTests(TempSave):
    """`publish` gives the name only to the file it wrote. On POSIX the name is a hard link of the temporary, made by the
    temporary's name: one swapped meanwhile by a writer of the directory (for a link, or for another file) never keeps
    the name, and a link there is never followed to the file it points to, not even for a moment (a file that writer
    put there itself, a hard link included, it could have named so itself: it is taken back)."""

    def setUp(self):
        super().setUp()
        self.outside = self.base / "outside"
        self.outside.mkdir()
        self.real_link = os.link                              # the swap's own links are not the ones publish makes

    def swap(self, where: Path, how: str) -> None:
        """Replace the one temporary file in `where` as `how` says."""
        (temporary,) = [p for p in where.iterdir() if p.name.startswith(SAVES.TEMP_PREFIX)]
        temporary.unlink()
        if how == "a link to a file outside":
            os.symlink(self.victim, temporary)
        elif how == "a link to a file in the save":
            (where / "other").write_bytes(b"EVIL")
            os.symlink(where / "other", temporary)
        elif how == "a hard link to a file outside":
            self.real_link(self.victim, temporary)
        else:                                                     # a file of another writer's own
            temporary.write_bytes(b"EVIL")

    def test_a_temporary_swapped_before_it_gets_the_name_never_gets_it(self):
        swaps = ["a link to a file outside", "a link to a file in the save", "a hard link to a file outside",
                 "another file"]
        for backend, patches in (("this system", ()), ("fallback", fallback())):
            for how in swaps + ["nothing"]:
                with self.subTest(backend=backend, swap=how):
                    where = self.base / f"{backend}-{how}".replace(" ", "-")
                    self.victim = self.outside / where.name             # a victim of its own for every case
                    self.victim.write_bytes(b"EVIL")
                    for patch in patches:
                        patch.start()
                    try:
                        save = self.opened(where, create=True)
                        save.makedirs("secrets")
                        real_write, real_link, linked = SAVES._write_all, self.real_link, []

                        def write_then_swap(fd, data):
                            real_write(fd, data)
                            if how != "nothing":
                                self.swap(where / "secrets", how)

                        def link(src, dst, **kw):             # what the name is the moment it is given
                            real_link(src, dst, **kw)
                            linked.append(os.stat(dst, dir_fd=kw.get("dst_dir_fd"), follow_symlinks=False))
                        with mock.patch.object(SAVES, "_write_all", side_effect=write_then_swap), \
                                mock.patch("os.link", side_effect=link):
                            if how == "nothing":
                                save.publish("secrets/token", b"mine")
                            else:
                                with self.assertRaises(OSError) as caught:
                                    save.publish("secrets/token", b"mine")
                                self.assertNotIsInstance(caught.exception, FileExistsError)
                    finally:
                        for patch in patches:
                            patch.stop()
                    victim = os.stat(self.victim)
                    self.assertEqual(victim.st_nlink, 1)                             # no other name is left to it
                    if how.startswith("a link"):                                   # nor was a link ever followed to it
                        for entry in linked:
                            self.assertNotEqual((entry.st_dev, entry.st_ino), (victim.st_dev, victim.st_ino))
                    left = sorted(p.name for p in (where / "secrets").iterdir() if p.name != "other")
                    if how == "nothing":
                        self.assertEqual(left, ["token"])
                        self.assertEqual((where / "secrets" / "token").read_bytes(), b"mine")
                    else:
                        self.assertEqual(left, [], "the name was given, or a temporary was left")
                    self.assertEqual(self.victim.read_bytes(), b"EVIL")


def link_directory(target: Path, link: Path) -> None:
    """`link` made a link to the directory `target`: a symbolic link, or on Windows a junction (no privilege needed)."""
    if WINDOWS:
        import subprocess
        subprocess.run(["cmd", "/c", "mklink", "/J", str(link), str(target)], capture_output=True, check=True)
    else:
        os.symlink(target, link, target_is_directory=True)


class MkdirTests(TempSave):
    """`mkdir` makes a directory that must be new, never through a link (on Windows, never through a junction)."""

    def check(self, save: SaveRoot, where: Path) -> None:
        outside = self.base / f"outside-{where.name}"
        outside.mkdir()
        save.mkdir("zones/zone-001")                    # its parent made on the way
        self.assertTrue((where / "zones" / "zone-001").is_dir())
        for taken in ("zones/zone-001", "zones"):
            with self.assertRaises(FileExistsError):
                save.mkdir(taken)
        (where / "zones" / "file").write_bytes(b"x")
        with self.assertRaises(FileExistsError):
            save.mkdir("zones/file")
        with self.assertRaises(OSError):
            save.mkdir("zones/file/below")              # a file on the way
        link_directory(outside, where / "linked")
        with self.assertRaises(FileExistsError):
            save.mkdir("linked")                        # the link is an entry of that name; nothing made where it leads
        with self.assertRaises(OSError):
            save.mkdir("linked/zone-002")               # a link on the way
        with self.assertRaises(OSError):
            save.publish("linked/zone-002/README.md", b"x")
        self.assertEqual(list(outside.iterdir()), [])

    def test_a_directory_is_made_once_and_never_through_a_link(self):
        self.check(self.opened(self.base / "save", create=True), self.base / "save")

    def test_the_fallback_backend_makes_it_once_too(self):
        patches = fallback()
        with patches[0], patches[1]:
            save = self.opened(self.base / "fallback", create=True)
            self.assertEqual(save.backend, "fallback")
            self.check(save, self.base / "fallback")

    @unittest.skipUnless(PINNED, "needs a backend that pins the root")
    def test_a_directory_replaced_by_a_link_after_the_root_was_opened_sends_nothing_elsewhere(self):
        save = self.opened(self.base / "save", create=True)
        save.mkdir("zones")
        outside = self.base / "outside"
        outside.mkdir()
        (self.base / "save" / "zones").rename(self.base / "save" / "zones-before")
        link_directory(outside, self.base / "save" / "zones")
        with self.assertRaises(OSError):
            save.mkdir("zones/zone-001")
        with self.assertRaises(OSError):
            save.publish("zones/zone-001/README.md", b"x")
        self.assertEqual(list(outside.iterdir()), [])


class PrivateReadTests(TempSave):
    """`read_private` reads a file only while it and its directories are this user's alone."""

    def made(self, where: Path) -> SaveRoot:
        save = self.opened(where, create=True)
        save.publish("secrets/token", b"secret")
        return save

    @unittest.skipIf(WINDOWS, "POSIX owners and modes (the Windows access list test is below)")
    def test_a_file_or_directory_others_may_use_is_refused(self):
        for name, patches in (("this system", ()), ("fallback", fallback())):
            for target, bad in (("secrets/token", 0o640), ("secrets/token", 0o602), ("secrets", 0o750),
                                ("secrets", 0o701)):
                with self.subTest(backend=name, target=target, mode=oct(bad)):
                    where = self.base / f"{name}-{target.replace('/', '-')}-{bad:o}"
                    for patch in patches:
                        patch.start()
                    try:
                        save = self.made(where)
                        self.assertEqual(save.read_private("secrets/token", limit=10), b"secret")
                        (where / target).chmod(bad)
                        with self.assertRaises(PermissionError) as caught:
                            save.read_private("secrets/token", limit=10)
                        self.assertIn(target, str(caught.exception))
                        self.assertIn(f"{bad:04o}", str(caught.exception))
                        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):
                            with self.assertRaises(PermissionError) as caught:
                                save.read_private("secrets/token", limit=10)
                            self.assertIn("owned by another user", str(caught.exception))
                    finally:
                        for patch in patches:
                            patch.stop()
                        (where / target).chmod(0o700 if target == "secrets" else 0o600)

    @unittest.skipIf(WINDOWS, "POSIX owners and modes (the Windows access list test is below)")
    def test_a_save_directory_others_may_use_is_refused_before_anything_below_it(self):
        """The save directory itself is looked at first: one its group or others may enter, read or change, or one
        owned by another user, is refused (naming it) whatever is below it, on this system's backend and on the
        fallback."""
        for name, patches in (("this system", ()), ("fallback", fallback())):
            for bad in (0o750, 0o705, 0o770, 0o707, 0o777, 0o710, 0o701):
                with self.subTest(backend=name, mode=oct(bad)):
                    where = self.base / f"{name}-{bad:o}".replace(" ", "-")
                    for patch in patches:
                        patch.start()
                    try:
                        save = self.made(where)
                        self.assertEqual(save.read_private("secrets/token", limit=10), b"secret")
                        where.chmod(bad)
                        with self.assertRaises(PermissionError) as caught:
                            save.read_private("secrets/token", limit=10)
                        self.assertIn("the save directory itself", str(caught.exception))
                        self.assertIn(f"{bad:04o}", str(caught.exception))
                        where.chmod(0o700)
                        with mock.patch("os.geteuid", return_value=os.geteuid() + 1):    # all of it another's
                            with self.assertRaises(PermissionError) as caught:
                                save.read_private("secrets/token", limit=10)
                        self.assertIn("the save directory itself: it is owned by another user", str(caught.exception))
                        self.assertEqual(save.read_private("secrets/token", limit=10), b"secret")
                    finally:
                        for patch in patches:
                            patch.stop()
                        where.chmod(0o700)

    @unittest.skipUnless(WINDOWS, "a Windows access list")
    def test_an_access_list_that_lets_others_in_is_refused(self):
        import subprocess
        save = self.made(self.base / "save")
        for target in (".", "secrets", "secrets/token"):
            grants = ["*S-1-1-0:R", "*S-1-5-32-545:W", "*S-1-5-11:M", "*S-1-1-0:(WDAC)"]
            if target in (".", "secrets"):
                grants += ["*S-1-5-32-545:(OI)(IO)F", "*S-1-5-32-545:(DC)"]     # (DC): delete what it holds, the token too
            for grant in grants:
                with self.subTest(target=target, grant=grant):
                    path = str(self.base / "save" / target)
                    subprocess.run(["icacls", path, "/grant", grant], capture_output=True, check=True)
                    try:
                        if "(IO)" in grant:         # inherit-only: it gives nothing on the directory itself
                            self.assertEqual(save.read_private("secrets/token", limit=10), b"secret")
                            continue
                        with self.assertRaises(PermissionError) as caught:
                            save.read_private("secrets/token", limit=10)
                        self.assertIn("the save directory itself" if target == "." else target, str(caught.exception))
                    finally:
                        subprocess.run(["icacls", path, "/remove:g", grant.split(":")[0]], capture_output=True,
                                       check=True)
        self.assertEqual(save.read_private("secrets/token", limit=10), b"secret")

    @unittest.skipUnless(WINDOWS, "a Windows access list")
    def test_the_rights_of_the_owner_are_this_users(self):
        """What `os.mkdir(path, 0o700)` and `tempfile.mkdtemp` give since Python 3.12.4 (OWNER RIGHTS, S-1-3-4), put back from a
        backup with it, is private all the same; and somebody else beside it is not let in by that."""
        import subprocess
        save = self.made(self.base / "save")
        path = str(self.base / "save")
        for entry in ("*S-1-3-4:(OI)(CI)F", "*S-1-1-0:R"):
            subprocess.run(["icacls", path, "/grant", entry], capture_output=True, check=True)
            if entry.startswith("*S-1-3-4"):
                self.assertEqual(save.read_private("secrets/token", limit=10), b"secret")
        with self.assertRaisesRegex(PermissionError, "S-1-1-0"):
            save.read_private("secrets/token", limit=10)
        made = self.base / "made"
        os.mkdir(made, 0o700)
        with SaveRoot.open(made) as root:
            root.write_atomic("token", b"secret")
            self.assertEqual(root.read_private("token", limit=10), b"secret")

    def test_what_is_not_a_private_regular_file_is_not_read(self):
        save = self.made(self.base / "save")
        with self.assertRaises(FileNotFoundError):
            save.read_private("secrets/missing", limit=10)
        with self.assertRaises(OSError) as caught:
            save.read_private("secrets/token", limit=3)
        self.assertEqual(caught.exception.errno, errno.EFBIG)
        (self.base / "save" / "secrets" / "dir").mkdir(mode=0o700)
        with self.assertRaises(OSError):
            save.read_private("secrets/dir", limit=10)
        if SYMLINKS:
            os.symlink(self.base / "save" / "secrets" / "token", self.base / "save" / "secrets" / "link")
            with self.assertRaises(OSError):
                save.read_private("secrets/link", limit=10)
            os.symlink(self.base / "save" / "secrets", self.base / "save" / "linked")
            with self.assertRaises(OSError):
                save.read_private("linked/token", limit=10)


class FallbackSaveTests(TempSave):
    """Without descriptor-relative calls the same operations are made by path, every component looked at first."""

    def test_the_fallback_backend_writes_and_still_refuses_links(self):
        with mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False):
            save = self.opened(self.base / "save", create=True)
            self.assertEqual((save.backend, save.fd), ("fallback", None))
            save.write_atomic("memory/npc/core.md", b"one")
            save.append("memory/npc/events.jsonl", b"a\n")
            save.append("memory/npc/events.jsonl", b"b\n")
            self.assertEqual(save.read_bytes("memory/npc/core.md", limit=10), b"one")
            self.assertEqual((self.base / "save/memory/npc/events.jsonl").read_bytes(), b"a\nb\n")
            locked(save, "memory/npc/.lock")
            self.assertTrue(save.remove("memory/npc/core.md"))
            if SYMLINKS:
                outside = self.base / "outside"
                outside.mkdir()
                os.symlink(outside, self.base / "save" / "linked")
                with self.assertRaises(OSError):
                    save.write_atomic("linked/x", b"evil")
                os.symlink(outside / "victim", self.base / "save" / "file-link")
                with self.assertRaises(OSError):
                    save.append("file-link", b"evil")
                self.assertEqual(list(outside.iterdir()), [])


if __name__ == "__main__":
    unittest.main()
