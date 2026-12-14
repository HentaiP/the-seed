#!/usr/bin/env python3
"""Offline tests for theseed.fs.SaveRoot: the one writable root, pinned by descriptor, refusing links and special files.

    python sdk/python/tests/test_saves.py
"""

from __future__ import annotations

import errno
import os
import shutil
import sqlite3
import stat
import sys
import tempfile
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


class TempSave(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-save-")))
        self.addCleanup(shutil.rmtree, self.base, True)

    def opened(self, path: Path, **kw) -> SaveRoot:
        save = SaveRoot.open(path, **kw)
        self.addCleanup(save.close)
        return save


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
                      lambda: self.save.read_bytes("core.md", limit=100), lambda: self.save.sqlite_path("core.md")):
            with self.assertRaises(OSError):
                write()
        self.assert_outside_untouched()
        self.assertTrue((self.base / "save" / "core.md").is_symlink())

    def test_a_link_on_the_way_is_never_followed(self):
        os.symlink(self.outside, self.base / "save" / "memory")
        for write in (lambda: self.save.write_atomic("memory/npc/core.md", b"evil"),
                      lambda: self.save.append("memory/npc/events.jsonl", b"evil"),
                      lambda: self.save.makedirs("memory/npc"), lambda: self.save.sqlite_path("memory/index.sqlite"),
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
                    lambda: self.save.read_bytes("events.jsonl", limit=10), lambda: self.save.sqlite_path("events.jsonl")):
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

    def test_the_sqlite_path_is_handed_out_only_while_the_name_is_the_directory_walked_to(self):
        save = self.opened(self.base / "outer" / "save", create=True)
        path = save.sqlite_path("memory/npc/index.sqlite")
        self.assertEqual(path, str(self.base / "outer" / "save" / "memory" / "npc" / "index.sqlite"))
        if POSIX:
            self.assertEqual(mode(Path(path)), 0o600)
        connection = sqlite3.connect(path)
        connection.execute("create table t (x)")
        connection.close()
        self.assertEqual(save.sqlite_path("memory/npc/index.sqlite"), path)     # an existing database is handed out again
        (self.base / "decoy" / "save" / "memory" / "npc").mkdir(parents=True)
        if os.name == "nt":             # an ancestor cannot be renamed there while the save is open: the save itself is
            (self.base / "outer" / "save").rename(self.base / "outer" / "save.moved")
            os.symlink(self.base / "decoy" / "save", self.base / "outer" / "save")
        else:
            (self.base / "outer").rename(self.base / "outer.moved")
            os.symlink(self.base / "decoy", self.base / "outer")
        with self.assertRaises(OSError) as caught:
            save.sqlite_path("memory/npc/index.sqlite")
        self.assertEqual(caught.exception.errno, errno.ESTALE)
        self.assertEqual(list((self.base / "decoy" / "save" / "memory" / "npc").iterdir()), [])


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
            self.assertTrue(save.sqlite_path("memory/npc/index.sqlite").endswith("index.sqlite"))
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
