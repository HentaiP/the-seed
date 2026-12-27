#!/usr/bin/env python3
"""Offline tests for theseed.fs: a root opened once is the root read from, whatever happens to its name afterwards.

    python sdk/python/tests/test_fs.py
"""

from __future__ import annotations

import errno
import gc
import os
import shutil
import subprocess
import sys
import tempfile
import threading
import unittest
from pathlib import Path
from unittest import mock

HERE = Path(__file__).resolve().parent
for _src in sorted(HERE.parent.glob("*/src"), reverse=True):      # run from a checkout, installed or not
    if str(_src) not in sys.path:
        sys.path.insert(0, str(_src))

from theseed import fs  # noqa: E402
from theseed.fs import _posix, _windows  # noqa: E402
from theseed.fs.access import PackRoot, backend_name  # noqa: E402

POSIX = _posix.HAVE_DIR_FD
PINNED = backend_name() in ("posix", "windows")          # the backends that hold the root open


def _symlinks_work() -> bool:
    """Whether this process may make a symbolic link (Windows needs Developer Mode or an elevated session)."""
    if not hasattr(os, "symlink"):
        return False
    base = tempfile.mkdtemp(prefix="theseed-fs-probe-")
    try:
        os.symlink(base, os.path.join(base, "link"), target_is_directory=True)
        return True
    except OSError:
        return False
    finally:
        shutil.rmtree(base, ignore_errors=True)


SYMLINKS = _symlinks_work()
NO_SYMLINKS = "symbolic links cannot be made here (on Windows that needs Developer Mode or an elevated session)"


class OsWithOpen:
    """Stands in for `os` inside theseed.fs._posix only: every attribute is the real one but `open`, which calls `hook`
    after each open (the descriptor is already made)."""

    def __init__(self, hook):
        self._hook = hook

    def __getattr__(self, name):
        return getattr(os, name)

    def open(self, path, flags, mode=0o777, *, dir_fd=None):
        fd = os.open(path, flags, mode, dir_fd=dir_fd)
        self._hook(path, dir_fd)
        return fd


class TempTree(unittest.TestCase):
    def setUp(self):
        self.base = Path(os.path.realpath(tempfile.mkdtemp(prefix="theseed-fs-")))
        self.addCleanup(shutil.rmtree, self.base, True)

    def tree(self, root: Path, files: dict) -> Path:
        for rel, text in files.items():
            path = root / rel
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        return root

    def opened(self, path: Path) -> PackRoot:
        pack = PackRoot.open(path)
        self.addCleanup(pack.close)
        return pack


class BackendTests(TempTree):
    @unittest.skipUnless(POSIX, "needs descriptor-relative calls")
    def test_this_platform_is_served_by_the_posix_backend(self):
        self.assertEqual(backend_name(), "posix")
        pack = self.opened(self.base)
        self.assertEqual(pack.backend, "posix")
        self.assertIsInstance(pack.fd, int)
        self.assertEqual(pack.path, self.base)

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_without_descriptor_calls_the_fallback_backend_is_selected_and_says_so(self):
        self.tree(self.base, {"a.txt": "A"})
        os.symlink(self.base / "a.txt", self.base / "link.txt")
        with mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False):
            self.assertEqual(backend_name(), "fallback")
            pack = self.opened(self.base)
            self.assertEqual((pack.backend, pack.fd), ("fallback", None))
            self.assertEqual(pack.read_bytes("a.txt", limit=10), b"A")
            with self.assertRaises(OSError):                    # checked before it is opened: a link is not a file
                pack.read_bytes("link.txt", limit=10)
            self.assertEqual(pack.listdir(), [("a.txt", "file"), ("link.txt", "link")])

    def test_the_windows_backend_serves_windows_and_nothing_else(self):
        self.assertEqual(_windows.available(), os.name == "nt")
        if os.name == "nt":
            self.assertEqual(backend_name(), "windows")
            pack = self.opened(self.base)
            self.assertEqual((pack.backend, pack.fd), ("windows", None))
            self.assertIsNotNone(pack.handle)
        else:
            self.assertNotEqual(backend_name(), _windows.NAME)

    def test_the_windows_name_rules(self):
        """What a component may be on Windows: a pure function, checked on every platform."""
        for good in ("a.txt", "npcs", "小芮.md", "con-artist.md", "COM10", "x.y.z", "lpt", ".hidden"):
            with self.subTest(good):
                self.assertIsNone(_windows.name_problem(good))
        for bad in ("", ".", "..", "a/b", "a\\b", "a:b", "note.md:secret", "x.", "x ", "what?", "a*b", 'a"b', "a<b",
                    "a|b", "tab\there", "CON", "con.md", "Nul.txt", "AUX", "prn.yaml", "COM1", "com9.log", "LPT3.md",
                    "COM¹", "lpt².txt", "CONIN$", "conout$.x", "CON .md"):
            with self.subTest(bad):
                self.assertIsNotNone(_windows.name_problem(bad))
                with self.assertRaises(OSError) as caught:
                    _windows.check_name(bad)
                self.assertEqual(caught.exception.errno, errno.EINVAL)


class PackRootTests(TempTree):
    def setUp(self):
        super().setUp()
        self.root = self.tree(self.base / "pack", {"a.txt": "A" * 10, "d/b.txt": "B", "d/e/c.txt": "C"})

    def test_reads_are_bounded_and_only_regular_files_are_read(self):
        pack = self.opened(self.root)
        self.assertEqual(pack.read_bytes("a.txt", limit=10), b"A" * 10)              # exactly at the cap is fine
        with self.assertRaises(OSError) as caught:
            pack.read_bytes("a.txt", limit=9)
        self.assertEqual(caught.exception.errno, errno.EFBIG)
        self.assertEqual(pack.read_bytes("d/e/c.txt", limit=10), b"C")
        self.assertEqual(pack.read_bytes(["d", "b.txt"], limit=10), b"B")
        if SYMLINKS:
            os.symlink(self.root / "a.txt", self.root / "link.txt")
        for bad in ("link.txt", "d", "missing.txt"):
            with self.subTest(bad), self.assertRaises(OSError):
                pack.read_bytes(bad, limit=10)

    def test_a_path_that_is_not_plainly_below_the_root_is_refused_before_anything_is_opened(self):
        pack = self.opened(self.root)
        for bad in ("../pack/a.txt", "d/../a.txt", "/etc/passwd", "d//b.txt", "./a.txt", ["d", ".."]):
            with self.subTest(bad), self.assertRaises(OSError) as caught:
                pack.read_bytes(bad, limit=10)
            self.assertEqual(caught.exception.errno, errno.EINVAL)

    @unittest.skipUnless(POSIX and hasattr(os, "mkfifo"), "needs descriptor-relative calls and FIFOs")
    def test_a_fifo_is_refused_without_waiting(self):
        os.mkfifo(self.root / "pipe")
        pack = self.opened(self.root)
        with self.assertRaises(OSError):
            pack.read_bytes("pipe", limit=10)
        self.assertEqual(pack.kind("pipe"), "other")

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_listing_exists_and_kinds(self):
        os.symlink(self.root / "d", self.root / "dirlink")
        pack = self.opened(self.root)
        self.assertEqual(pack.listdir(), [("a.txt", "file"), ("d", "dir"), ("dirlink", "link")])
        self.assertEqual([e.name for e in pack.listdir("d")], ["b.txt", "e"])
        self.assertTrue(pack.exists("dirlink") and pack.exists("d/e/c.txt") and not pack.exists("nope"))
        self.assertEqual((pack.kind("a.txt"), pack.kind("d"), pack.kind("dirlink"), pack.kind("nope")),
                         ("file", "dir", "link", None))
        self.assertTrue(pack.is_dir() and pack.is_dir("d") and not pack.is_dir("a.txt"))
        self.assertFalse(pack.is_dir("dirlink"))                                     # a link is not a directory
        with self.assertRaises(OSError):                                             # no link on the way is followed
            pack.listdir("dirlink")

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_a_link_is_never_a_directory_whatever_it_points_to(self):
        """The look is the walk a read makes: a link at the end or on the way is not resolved, so where it points (a
        directory outside the root, a missing one) cannot change the answer."""
        outside = self.tree(self.base / "outside", {"inner/x.txt": "X"})
        os.symlink(outside, self.root / "out", target_is_directory=True)
        os.symlink(self.base / "nowhere", self.root / "dangling", target_is_directory=True)
        for pinned in (True, False):
            with self.subTest(pinned=pinned):
                root = self.opened(self.root) if pinned else self.root
                for rel in (("out",), ("out", "inner"), ("dangling",)):
                    self.assertFalse(fs.is_dir_beneath(root, rel), rel)
                self.assertTrue(fs.is_dir_beneath(root, ("d", "e")))

    def test_a_listing_is_bounded(self):
        pack = self.opened(self.root)
        from theseed.core.errors import BudgetSpent
        with self.assertRaises(BudgetSpent):                         # two entries, a budget of one
            pack.listdir(limit=1)
        self.assertEqual(len(pack.listdir(limit=2)), 2)

    def test_entries_made_after_the_root_was_opened_are_listed(self):
        pack = self.opened(self.root)
        (self.root / "later.txt").write_text("L", encoding="utf-8")
        self.assertIn(("later.txt", "file"), pack.listdir())
        self.assertEqual(pack.read_bytes("later.txt", limit=10), b"L")

    @unittest.skipUnless(PINNED and SYMLINKS, "needs a backend that pins the root, and symbolic links")
    def test_a_sub_root_is_reached_without_following_a_link(self):
        os.symlink(self.root / "d", self.root / "dirlink")
        pack = self.opened(self.root)
        with pack.sub("d") as below:
            self.assertEqual(below.path, self.root / "d")
            self.assertEqual(below.read_bytes("e/c.txt", limit=10), b"C")
        with self.assertRaises(OSError):
            pack.sub("dirlink")

    @unittest.skipUnless(POSIX and os.path.isdir("/proc/self/fd"), "needs /proc to count descriptors")
    def test_close_gives_the_descriptor_back_once(self):
        before = len(os.listdir("/proc/self/fd"))
        with PackRoot.open(self.root) as pack:
            pack.read_bytes("a.txt", limit=10)
            pack.listdir("d")
            self.assertEqual(len(os.listdir("/proc/self/fd")), before + 1)            # the pinned root, nothing else
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)
        pack.close()                                                                  # a second close does nothing
        self.assertEqual(len(os.listdir("/proc/self/fd")), before)

    def test_a_closed_root_refuses_everything_and_never_reads_its_path_again(self):
        pack = PackRoot.open(self.root)
        pack.close()
        pack.close()                                                                  # closing again does nothing
        self.assertTrue(pack.closed)
        self.assertIn("closed", repr(pack))
        for label, act in (("read_bytes", lambda: pack.read_bytes("a.txt", limit=100)),
                           ("listdir", lambda: pack.listdir()), ("listdir below", lambda: pack.listdir("d")),
                           ("exists", lambda: pack.exists("a.txt")), ("kind", lambda: pack.kind("a.txt")),
                           ("is_dir", lambda: pack.is_dir("d")), ("sub", lambda: pack.sub("d")),
                           ("kind_beneath", lambda: fs.kind_beneath(pack, ("a.txt",))),
                           ("scan_beneath", lambda: fs.scan_beneath(pack, ())),
                           ("read_limited", lambda: fs.read_limited(pack.path / "a.txt", 100, pack)),
                           ("safe_file", lambda: fs.safe_file(pack.path / "a.txt", pack)),
                           ("is_dir_beneath", lambda: fs.is_dir_beneath(pack, ("d",))),
                           ("lexists_beneath", lambda: fs.lexists_beneath(pack, ("a.txt",)))):
            with self.subTest(label), self.assertRaises(ValueError):
                act()

    def test_a_root_that_cannot_be_opened_is_an_error(self):
        for bad in (self.base / "missing", self.root / "a.txt"):
            with self.subTest(bad.name), self.assertRaises(OSError):
                PackRoot.open(bad)


@unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
class OpenedAloneTests(TempTree):
    """`PackRoot.opened_alone`: what is asked of a file is asked of the open one, on every backend."""

    def check(self):
        root = self.tree(self.base / "pack", {"d/a.txt": "abc", "d/two.txt": "two"})
        os.link(root / "d" / "two.txt", self.base / "other")
        pack = self.opened(root)
        with pack.opened_alone("d/a.txt") as f:
            self.assertEqual((os.fstat(f.fileno()).st_size, f.seek(1), f.read()), (3, 1, b"bc"))
        with self.assertRaises(OSError) as closed:
            os.fstat(f.fileno()) if not f.closed else os.close(-1)
        self.assertEqual(closed.exception.errno, errno.EBADF)
        for rel, number in (("d/two.txt", errno.EMLINK), ("d", None), ("..", errno.EINVAL), ("d/none", errno.ENOENT)):
            with self.subTest(rel, backend=pack.backend), self.assertRaises(OSError) as caught, pack.opened_alone(rel):
                pass
            self.assertIn(number, (None, caught.exception.errno))
        if SYMLINKS:
            os.symlink(root / "d" / "a.txt", root / "d" / "link")
            with self.assertRaises(OSError), pack.opened_alone("d/link"):
                pass
        if hasattr(os, "mkfifo"):
            os.mkfifo(root / "d" / "fifo")
            with self.assertRaises(OSError), pack.opened_alone("d/fifo"):       # (nor waited for)
                pass
        pack.close()
        with self.assertRaises(ValueError), pack.opened_alone("d/a.txt"):
            pass

    def test_a_regular_file_of_one_name_and_nothing_else(self):
        self.check()

    def test_the_same_on_the_fallback(self):
        with mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False):
            self.assertEqual(backend_name(), "fallback")
            self.check()


class FallbackTests(TempTree):
    """Without descriptor-relative calls or handles the operations go by path, but every component is looked at first:
    a link on the way is refused, never followed (the race between a look and its act remains, and is documented)."""

    def setUp(self):
        super().setUp()
        self.root = self.tree(self.base / "pack", {"d/b.txt": "B", "d/e/c.txt": "C"})
        self.outside = self.tree(self.base / "outside", {"b.txt": "OUTSIDE", "e/c.txt": "OUTSIDE"})
        os.symlink(self.outside, self.root / "out", target_is_directory=True)          # a link to a directory outside
        os.symlink(self.root / "d", self.root / "in", target_is_directory=True)        # and one to a directory inside
        patches = (mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(backend_name(), "fallback")

    def test_a_link_on_the_way_is_refused_by_every_operation(self):
        pack = self.opened(self.root)
        self.assertEqual((pack.backend, pack.fd), ("fallback", None))
        self.assertEqual(pack.read_bytes("d/e/c.txt", limit=10), b"C")                 # a plain path still reads
        for link in ("out", "in"):
            with self.subTest(link):
                for act in (lambda: pack.read_bytes(f"{link}/b.txt", limit=100), lambda: pack.listdir(link),
                            lambda: pack.listdir(f"{link}/e"), lambda: pack.read_bytes(f"{link}/e/c.txt", limit=100),
                            lambda: pack.sub(link), lambda: fs.scan_beneath(pack, (link, "e"))):
                    with self.assertRaises(OSError):
                        act()
                self.assertIsNone(pack.kind(f"{link}/b.txt"))                          # cannot be looked at: no entry
                self.assertFalse(pack.exists(f"{link}/b.txt"))
                self.assertFalse(pack.is_dir(f"{link}/e"))
                self.assertFalse(fs.safe_file(pack.path / link / "b.txt", pack))
                self.assertEqual(pack.kind(link), "link")


    def test_the_exported_helpers_stay_below_their_root_too(self):
        """read_limited and scan_beneath called directly, with a fallback root (a PackRoot or a path), refuse what is
        not plainly below it before anything is opened: `..`, a path outside, a link on the way."""
        (self.base / "secret.txt").write_text("SECRET", encoding="utf-8")
        pack = self.opened(self.root)
        for root in (pack, self.root):
            with self.subTest(root=type(root).__name__):
                for path in (self.root / ".." / "secret.txt", self.base / "secret.txt", self.root / "out" / "b.txt",
                             self.root / "d" / ".." / ".." / "secret.txt", self.root / "in" / "b.txt"):
                    with self.subTest(path=str(path)), self.assertRaises(OSError):
                        fs.read_limited(path, 100, root)
                for parts in (("..",), ("d", "..", ".."), ("out",), ("in",), (str(self.base),), ("d/../..",)):
                    with self.subTest(parts=parts), self.assertRaises(OSError):
                        fs.scan_beneath(root, parts)
                self.assertEqual(fs.read_limited(self.root / "d" / "b.txt", 100, root), b"B")
                self.assertEqual([name for name, _ in fs.scan_beneath(root, ("d",))], ["b.txt", "e"])
        self.assertEqual(pack.read_bytes("d/b.txt", limit=10), b"B")


class FallbackScanTests(TempTree):
    """The fallback lists a directory only when it is the directory whose identity was just verified: a root that is
    gone or has turned into a link raises instead, and never a listing of the process working directory (the `None` a
    scan without a descriptor or an identity would hand `os.scandir`)."""

    def setUp(self):
        super().setUp()
        self.root = self.tree(self.base / "pack", {"d/b.txt": "B", "in-pack.txt": "P"})
        self.outside = self.tree(self.base / "outside", {"secret.txt": "S"})
        patches = (mock.patch.object(_posix, "HAVE_DIR_FD", False),
                   mock.patch.object(_windows, "available", lambda: False))
        for patch in patches:
            patch.start()
            self.addCleanup(patch.stop)
        self.assertEqual(backend_name(), "fallback")
        self.cwd = self.tree(self.base / "cwd", {"only-in-cwd.txt": "C"})
        previous = os.getcwd()
        os.chdir(self.cwd)                                      # a listing of nothing would be this directory's
        self.addCleanup(os.chdir, previous)

    def listed(self, root) -> list:
        if isinstance(root, PackRoot):
            return [tuple(entry) for entry in root.listdir()]
        return [tuple(entry) for entry in fs.scan_beneath(root, ())]

    def test_a_deleted_root_raises_instead_of_listing_the_working_directory(self):
        pack = self.opened(self.root)
        self.assertEqual((pack.backend, pack.fd), ("fallback", None))
        self.assertEqual(self.listed(pack), [("d", "dir"), ("in-pack.txt", "file")])
        shutil.rmtree(self.root)
        for root in (pack, self.root):
            with self.subTest(root=type(root).__name__), self.assertRaises(OSError):
                self.listed(root)

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_a_root_that_became_a_link_raises_and_lists_neither_its_target_nor_the_working_directory(self):
        pack = self.opened(self.root)
        os.rename(self.root, self.base / "pack.moved")
        os.symlink(self.outside, self.root, target_is_directory=True)
        for root in (pack, self.root):
            with self.subTest(root=type(root).__name__), self.assertRaises(OSError):
                self.listed(root)

    def test_a_root_replaced_by_another_directory_lists_that_directory_and_never_the_working_directory(self):
        pack = self.opened(self.root)
        shutil.rmtree(self.root)
        self.tree(self.root, {"replacement.txt": "R"})
        for root in (pack, self.root):
            with self.subTest(root=type(root).__name__):
                self.assertEqual(self.listed(root), [("replacement.txt", "file")])

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_a_subdirectory_that_is_gone_or_a_link_is_refused_by_a_scan(self):
        for case in ("deleted", "a link"):
            with self.subTest(case):
                if case == "a link":
                    os.symlink(self.outside, self.root / "d", target_is_directory=True)
                else:
                    shutil.rmtree(self.root / "d")
                with self.assertRaises(OSError):
                    fs.scan_beneath(self.root, ("d",))

    def test_a_scan_never_hands_none_to_scandir(self):
        calls = []
        real = os.scandir

        def spy(path=None):
            calls.append(path)
            return real(path)

        pack = self.opened(self.root)
        with mock.patch.object(os, "scandir", spy):
            self.listed(pack)
            self.listed(self.root)
            fs.scan_beneath(pack, ("d",))
        self.assertTrue(calls)
        for path in calls:
            self.assertIsNotNone(path)


@unittest.skipUnless(POSIX and SYMLINKS, "descriptor-relative calls (and links)")
class ListingWithoutDescriptorListingTests(TempTree):
    """Where a directory can be opened below a descriptor but not listed through one, scan_beneath still lists only a
    directory plainly below its root, reached without a link, and the very one it opened."""

    def test_a_listing_by_path_is_held_to_what_the_walk_opened(self):
        root = self.tree(self.base / "pack", {"d/b.txt": "B"})
        self.tree(self.base / "outside", {"secret.txt": "SECRET"})
        os.symlink(self.base / "outside", root / "out", target_is_directory=True)
        pack = self.opened(root)
        with mock.patch.object(os, "supports_fd", set(os.supports_fd) - {os.scandir}):
            for base in (pack, root):
                for parts in (("..",), ("out",), ("d", "..", ".."), (str(self.base),)):
                    with self.subTest(root=type(base).__name__, parts=parts), self.assertRaises(OSError):
                        fs.scan_beneath(base, parts)
                self.assertEqual([name for name, _ in fs.scan_beneath(base, ("d",))], ["b.txt"])
            real_scandir = os.scandir

            def swapped(path):                       # the directory replaced between the walk and the listing
                os.rename(root / "d", self.base / "d-moved")
                os.symlink(self.base / "outside", root / "d", target_is_directory=True)
                return real_scandir(path)
            with mock.patch.object(os, "scandir", swapped), self.assertRaises(OSError):
                fs.scan_beneath(pack, ("d",))


def _unencodable(name: str) -> bool:
    try:
        os.fsencode(name)
    except UnicodeEncodeError:
        return True
    return False


#: Names no file can have here: NUL anywhere, and lone surrogates the file system encoding cannot encode (on POSIX the
#: high ones and the low ones below U+DC80; the rest are undecodable bytes, `surrogateescape`, and stay names; Windows
#: names are UTF-16 and hold any of them).
UNSPELLABLE = ("a\x00b.md", "\x00", "zone\x00") + tuple(name for name in ("\ud800", "a\udbffb.md", "\udc00x")
                                                          if _unencodable(name))


def outcome(act):
    """What `act()` does: ("returns", value) or ("raises", the exception's class, its errno)."""
    try:
        value = act()
    except Exception as exc:                 # whatever it is: compared below
        return ("raises", type(exc), getattr(exc, "errno", None))
    return ("returns", value)


class UnspellableNameTests(TempTree):
    """A name the platform cannot spell (it holds NUL, or a lone surrogate the file system encoding cannot encode) is
    refused like any other name that is not plain, before anything is opened: an OSError (EINVAL), never the ValueError
    os.open would raise, which passes every `except OSError` and reads as a closed root. Every entry point that takes a
    name or a path, on this platform's backend and on the fallback."""

    def setUp(self):
        super().setUp()
        self.tree(self.base / "pack", {"d/b.txt": "B"})
        (self.base / "save").mkdir(mode=0o700)

    def relative_entry_points(self, pack: PackRoot, save) -> dict:
        """Every operation below a root that takes a name, each as a function of that name."""
        def locked(name):
            with save.lock(name, timeout=1):
                pass
        return {
            "PackRoot.read_bytes": lambda n: pack.read_bytes(n, limit=10),
            "PackRoot.read_bytes below": lambda n: pack.read_bytes(f"d/{n}", limit=10),
            "PackRoot.listdir": lambda n: pack.listdir(n), "PackRoot.exists": lambda n: pack.exists(n),
            "PackRoot.kind": lambda n: pack.kind(n), "PackRoot.is_dir": lambda n: pack.is_dir(n),
            "PackRoot.sub": lambda n: pack.sub(n).close(),
            "kind_beneath": lambda n: fs.kind_beneath(pack, ("d", n)), "scan_beneath": lambda n: fs.scan_beneath(pack, (n,)),
            "is_dir_beneath": lambda n: fs.is_dir_beneath(pack, (n,)),
            "lexists_beneath": lambda n: fs.lexists_beneath(pack, (n,)),
            "is_link_beneath": lambda n: fs.is_link_beneath(pack, (n,)),
            "read_limited below a root": lambda n: fs.read_limited(pack.path / "d" / n, 10, pack),
            "read_limited below a path": lambda n: fs.read_limited(pack.path / "d" / n, 10, pack.path),
            "safe_file": lambda n: fs.safe_file(pack.path / "d" / n, pack),
            "scan_beneath below a path": lambda n: fs.scan_beneath(pack.path, (n,)),
            "SaveRoot.write_atomic": lambda n: save.write_atomic(n, b"x"),
            "SaveRoot.write_atomic below": lambda n: save.write_atomic(f"memory/{n}/core.md", b"x"),
            "SaveRoot.append": lambda n: save.append(n, b"x"), "SaveRoot.mkdir": lambda n: save.mkdir(n),
            "SaveRoot.makedirs": lambda n: save.makedirs(n), "SaveRoot.publish": lambda n: save.publish(n, b"x"),
            "SaveRoot.read_private": lambda n: save.read_private(n, limit=10),
            "SaveRoot.read_text": lambda n: save.read_text(n, limit=10), "SaveRoot.remove": lambda n: save.remove(n),
            "SaveRoot.rmdir": lambda n: save.rmdir(n),
            "SaveRoot.lock": locked, "SaveRoot.sub": lambda n: save.sub(n, create=True).close(),
            "SaveRoot.listdir": lambda n: save.listdir(n),
        }

    def check_relative(self):
        pack = self.opened(self.base / "pack")
        save = fs.SaveRoot.open(self.base / "save")
        self.addCleanup(save.close)
        for label, act in self.relative_entry_points(pack, save).items():
            expected = outcome(lambda: act(".."))                        # a name that is not plain, as it is refused
            self.assertTrue(expected[0] == "returns" or (issubclass(expected[1], OSError) and expected[2] == errno.EINVAL),
                            (label, expected))
            for name in UNSPELLABLE:
                with self.subTest(label, name=ascii(name)):
                    self.assertEqual(outcome(lambda: act(name)), expected)
        self.assertEqual(sorted(p.name for p in (self.base / "save").iterdir()), [])       # nothing was made

    def test_every_operation_below_a_root_refuses_it_as_a_name_that_is_not_plain(self):
        self.check_relative()

    @unittest.skipUnless(SYMLINKS, NO_SYMLINKS)
    def test_the_fallback_refuses_it_the_same_way(self):
        with mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False):
            self.assertEqual(backend_name(), "fallback")
            self.check_relative()

    def path_entry_points(self, name: str, scratch, directory) -> dict:
        """Every operation that takes a path, or a name next to a descriptor, as a function of nothing, with the refusal
        it refuses a path with."""
        from theseed.fs import reports, scratch as SCRATCH
        path, below = self.base / name, self.base / "pack" / name / "r.md"
        cases = {
            "PackRoot.open": (lambda: PackRoot.open(path).close(), OSError),
            "SaveRoot.open": (lambda: fs.SaveRoot.open(path).close(), OSError),
            "SaveRoot.open, made": (lambda: fs.SaveRoot.open(path, create=True).close(), OSError),
            "read_named": (lambda: fs.read_named(path, limit=10), OSError),
            "read_limited, the caller's own file": (lambda: fs.read_limited(path, 10), OSError),
            "scan_beneath from a root path": (lambda: fs.scan_beneath(str(path), ()), OSError),
            "kind_beneath from a root path": (lambda: fs.kind_beneath(str(path), ("x",)), OSError),
            "kind_beneath of a root path": (lambda: fs.kind_beneath(str(path), ()), OSError),
            "report_target": (lambda: reports.report_target(below, self.base / "pack"), reports.UnsafeReportPath),
            "report_identity": (lambda: reports.report_identity(str(self.base), name), reports.UnsafeReportPath),
            "report_identity of a directory": (lambda: reports.report_identity(str(path), "r.md"),
                                               reports.UnsafeReportPath),
            "write_report": (lambda: reports.write_report(below, "r", self.base / "pack"), reports.UnsafeReportPath),
            "Scratch.write": (lambda: scratch.write(name, b"x"), fs.ScratchError),
            "Scratch.write below": (lambda: scratch.write(["zone", name], b"x"), fs.ScratchError),
            "Scratch.dir": (lambda: scratch.dir([name]), fs.ScratchError),
        }
        if directory is not None:
            cases.update({
                "open_beneath from a path": (lambda: os.close(fs.open_beneath(str(path), ["x"])), OSError),
                "open_beneath below": (lambda: os.close(fs.open_beneath(str(self.base), ["pack", name])), OSError),
                "open_temp_parent": (lambda: os.close(SCRATCH.open_temp_parent(str(path))), fs.ScratchError),
                "make_dir_at": (lambda: os.close(SCRATCH.make_dir_at(directory, name)), fs.ScratchError),
                "write_file_at": (lambda: SCRATCH.write_file_at(directory, name, b"x"), fs.ScratchError),
            })
        if _windows.available():
            cases.update({
                "the windows open_root": (lambda: _windows.open_root(path).close(), OSError),
                "WindowsScratch.make": (lambda: SCRATCH.WindowsScratch.make(str(path)).remove(), fs.ScratchError),
            })
        return cases

    def test_every_operation_on_a_path_refuses_it_with_its_own_refusal(self):
        """A path holding such a name: the opens of a root, the helpers that take a root as a path or a descriptor to
        walk from, the reads of a named file, the report destinations and the scratch directory's writes each refuse it
        with the error they refuse a path with (OSError EINVAL, UnsafeReportPath, ScratchError), never a bare
        ValueError; the opens of a root and the helpers given a root as a path on the fallback too."""
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.base)}):
            scratch = fs.create_scratch()
        self.addCleanup(scratch.remove)
        directory = None
        if POSIX:
            directory = os.open(self.base, os.O_RDONLY | os.O_DIRECTORY)
            self.addCleanup(os.close, directory)
        before = sorted(p.name for p in self.base.iterdir())
        fallback = ("PackRoot.open", "SaveRoot.open", "SaveRoot.open, made", "read_limited, the caller's own file",
                    "scan_beneath from a root path", "kind_beneath from a root path", "kind_beneath of a root path")
        for backend in ("this system", "fallback"):
            for name in UNSPELLABLE:
                for label, (act, refusal) in self.path_entry_points(name, scratch, directory).items():
                    if backend == "fallback" and label not in fallback:
                        continue
                    with self.subTest(label, backend=backend, name=ascii(name)):
                        if backend == "fallback":
                            with mock.patch.object(_posix, "HAVE_DIR_FD", False), \
                                    mock.patch.object(_windows, "available", lambda: False):
                                found = outcome(act)
                        else:
                            found = outcome(act)
                        self.assertEqual(found[0], "raises", found)
                        self.assertTrue(issubclass(found[1], refusal), found)
                        if refusal is OSError:
                            self.assertEqual(found[2], errno.EINVAL, found)
        self.assertEqual(sorted(p.name for p in self.base.iterdir()), before)                  # nothing was made
        self.assertEqual([p.name for p in scratch.path.iterdir()], [])

    @unittest.skipIf(os.name == "nt", "Windows names are UTF-16: they hold undecodable bytes as no name does")
    def test_a_name_that_is_undecodable_bytes_is_still_a_name(self):
        """The lone surrogates `surrogateescape` makes of bytes that are not UTF-8 encode back to those bytes: such a
        name is a file's real name and is read like any other."""
        name = b"q-\xff\xfe.md".decode("utf-8", "surrogateescape")
        try:
            (self.base / "pack" / "d" / name).write_bytes(b"Q")
        except OSError:
            self.skipTest("this file system refuses names that are not UTF-8")
        pack = self.opened(self.base / "pack")
        self.assertEqual(pack.read_bytes(f"d/{name}", limit=10), b"Q")
        self.assertIn((name, "file"), pack.listdir("d"))
        save = fs.SaveRoot.open(self.base / "save")
        self.addCleanup(save.close)
        save.write_atomic(name, b"S")
        self.assertEqual(save.read_bytes(name, limit=10), b"S")


#: Run in a session of its own (no controlling terminal): opens a terminal (a pty's other end) through the operation
#: argv[1] names, then says whether this process got a controlling terminal from it. argv[2]: the SDK's sources.
CTTY_PROBE = r"""
import os, sys
sys.path[:0] = sys.argv[2].split(os.pathsep)
from pathlib import Path
from theseed import fs
from theseed.fs import saves
master, slave = os.openpty()
name = os.ttyname(slave)
os.close(slave)
pts, tty = os.path.split(name)
how = sys.argv[1]
saves._posix_privacy = lambda info: None             # /dev/pts is root's: the private read is let through to its open
try:
    if how == "a plain open":
        os.close(os.open(name, os.O_RDONLY | os.O_NONBLOCK))
    elif how == "PackRoot.read_bytes":
        with fs.PackRoot.open(pts) as root:
            root.read_bytes(tty, limit=10)
    elif how == "read_limited below a root":
        with fs.PackRoot.open(pts) as root:
            fs.read_limited(Path(name), 10, root)
    elif how == "read_limited below a path":
        fs.read_limited(Path(name), 10, Path(pts))
    elif how == "read_limited, the caller's own file":
        fs.read_limited(Path(name), 10)
    elif how == "read_named":
        fs.read_named(name, limit=10)
    elif how == "SaveRoot.read_bytes":
        with fs.SaveRoot.open(pts) as save:
            save.read_bytes(tty, limit=10)
    elif how == "SaveRoot.read_private":
        with fs.SaveRoot.open(pts) as save:
            save.read_private(tty, limit=10)
    elif how == "SaveRoot.append":
        with fs.SaveRoot.open(pts) as save:
            save.append(tty, b"")
    elif how == "SaveRoot.lock":
        with fs.SaveRoot.open(pts) as save, save.lock(tty, timeout=1):
            pass
    else:
        raise SystemExit("unknown operation " + how)
except OSError:
    pass                                              # refused: a terminal is no regular file
try:
    os.close(os.open("/dev/tty", os.O_RDONLY))      # opens only for a process that has a controlling terminal
    print("a controlling terminal")
except OSError:
    print("none")
"""


@unittest.skipUnless(POSIX and hasattr(os, "openpty") and os.path.isdir("/dev/pts") and os.path.exists("/dev/tty"),
                     "needs pseudo-terminals in /dev/pts and sessions")
class ControllingTerminalTests(unittest.TestCase):
    """No open of the SDK can make a terminal the controlling terminal of the process: a process without one (a
    server, a daemon) that opens a terminal device where a file was expected, without O_NOCTTY, gets it as its own.
    Every open that may meet something other than a directory says O_NOCTTY."""

    def probe(self, how: str) -> str:
        sources = os.pathsep.join(str(p) for p in sorted(HERE.parent.glob("*/src")))
        done = subprocess.run([sys.executable, "-c", CTTY_PROBE, how, sources], capture_output=True, text=True,
                              start_new_session=True, timeout=60)
        self.assertEqual(done.returncode, 0, done.stderr)
        return done.stdout.strip()

    def test_no_open_makes_a_terminal_the_controlling_terminal(self):
        if self.probe("a plain open") != "a controlling terminal":
            self.skipTest("opening a terminal gives no controlling terminal here")
        for how in ("PackRoot.read_bytes", "read_limited below a root", "read_limited below a path",
                    "read_limited, the caller's own file", "read_named", "SaveRoot.read_bytes", "SaveRoot.read_private",
                    "SaveRoot.append", "SaveRoot.lock"):
            with self.subTest(how):
                self.assertEqual(self.probe(how), "none")


def open_descriptors() -> int:
    gc.collect()
    return len(os.listdir("/proc/self/fd"))


class Interrupted(BaseException):
    """What a signal's exception is to the code it surfaces in: anything at any bytecode boundary."""


@unittest.skipUnless(os.path.isdir("/proc/self/fd"), "counts this process's descriptors in /proc")
class DescriptorTests(TempTree):
    """A descriptor opened for a read or a write is given back exactly once, however the read or the write ends: never
    left open when what was opened is refused, never closed a second time (the number may be another file's by then)
    when a file object made from it fails half-way."""

    def test_a_refused_read_gives_its_descriptor_back(self):
        directory = self.base / "dir"
        directory.mkdir()
        (self.base / "file").write_bytes(b"x")
        cases = {"read_limited of a directory": lambda: fs.read_limited(directory, 10),
                 "read_named of a directory": lambda: fs.read_named(directory, limit=10),
                 "read_limited of a device": lambda: fs.read_limited(Path(os.devnull), 10),
                 "read_limited of a file": lambda: fs.read_limited(self.base / "file", 10)}
        if hasattr(os, "mkfifo"):
            os.mkfifo(self.base / "fifo")
            cases["read_limited of a FIFO"] = lambda: fs.read_limited(self.base / "fifo", 10)

        def fallback_race():                  # the fallback looked at a file; a directory is there when it opens
            from theseed.fs import access
            with mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False), \
                    mock.patch.object(access, "_fallback_kind", lambda base, parts: "file"):
                fs.read_limited(directory, 10, self.base)
        cases["the fallback's read of a directory swapped in after its look"] = fallback_race
        for label, act in cases.items():
            with self.subTest(label):
                before = open_descriptors()
                for _ in range(3):
                    try:
                        act()
                    except OSError:
                        pass
                self.assertEqual(open_descriptors(), before)

    @unittest.skipUnless(POSIX, "the posix writes and reads below a descriptor")
    def test_a_file_object_that_fails_half_way_never_closes_its_descriptor_twice(self):
        """os.fdopen fails after the file object it made took the descriptor (its exception surfacing in it, as a
        signal's does): the exception that ended the call is the one the caller gets, not the EBADF of a second close,
        and no descriptor is left open."""
        from theseed.fs import reports
        (self.base / "pack" / "d").mkdir(parents=True)
        (self.base / "pack" / "d" / "b.txt").write_bytes(b"B")
        pack = self.opened(self.base / "pack")
        real = os.fdopen

        def fdopen_then_fail(fd, *args, **kwargs):
            made = real(fd, *args, **kwargs)
            made.close()                                  # what is left of the half-built object, and of what it owned
            raise Interrupted()
        for label, act in (("write_report", lambda: reports.write_report(self.base / "r.md", "r", self.base / "pack")),
                           ("read_limited below a root", lambda: fs.read_limited(pack.path / "d" / "b.txt", 10, pack)),
                           ("read_limited, the caller's own file",
                            lambda: fs.read_limited(self.base / "pack" / "d" / "b.txt", 10))):
            with self.subTest(label):
                before = open_descriptors()
                with mock.patch.object(os, "fdopen", fdopen_then_fail), self.assertRaises(Interrupted):
                    act()
                self.assertEqual(open_descriptors(), before)


class ReadNamedTests(TempTree):
    """`read_named` reads a file the user named (a models file, an avatar, a script): bounded, a regular file only,
    never waiting on a FIFO."""

    def test_a_named_file_is_read_up_to_its_limit(self):
        path = self.base / "models.json"
        path.write_bytes(b"x" * 10)
        self.assertEqual(fs.read_named(path, limit=10), b"x" * 10)
        with self.assertRaises(OSError) as caught:
            fs.read_named(path, limit=9)
        self.assertEqual(caught.exception.errno, errno.EFBIG)
        with self.assertRaises(OSError):
            fs.read_named(self.base, limit=10)                                  # a directory
        with self.assertRaises(FileNotFoundError):
            fs.read_named(self.base / "missing", limit=10)
        if SYMLINKS:
            os.symlink(path, self.base / "link")
            self.assertEqual(fs.read_named(self.base / "link", limit=10), b"x" * 10)   # the user's own word

    @unittest.skipUnless(hasattr(os, "mkfifo"), "FIFOs are POSIX")
    def test_a_fifo_is_refused_without_waiting_for_a_writer(self):
        fifo = self.base / "fifo"
        os.mkfifo(fifo)
        found = {}

        def attempt():
            try:
                found["data"] = fs.read_named(fifo, limit=10)
            except OSError as exc:
                found["errno"] = exc.errno
        thread = threading.Thread(target=attempt, daemon=True)
        thread.start()
        thread.join(5)
        if thread.is_alive():                                   # it waits: give it a writer, then fail
            os.close(os.open(fifo, os.O_WRONLY | os.O_NONBLOCK))
            thread.join(5)
            self.fail("read_named waited for a writer of a FIFO")
        self.assertEqual(found, {"errno": errno.EINVAL})


@unittest.skipUnless(os.name == "nt", "a junction is a Windows reparse point")
class FallbackJunctionTests(TempTree):
    """The fallback looks at every component with lstat, to which a Windows junction is a directory, not a link: it is
    told by its reparse-point attribute and refused as a link is (made without any privilege, so this always runs)."""

    def test_a_junction_on_the_way_is_refused_by_every_operation(self):
        import subprocess
        root = self.tree(self.base / "pack", {"d/b.txt": "B"})
        outside = self.tree(self.base / "outside", {"b.txt": "OUTSIDE", "e/c.txt": "OUTSIDE"})
        subprocess.run(["cmd", "/c", "mklink", "/J", str(root / "out"), str(outside)], capture_output=True, check=True)
        with mock.patch.object(_posix, "HAVE_DIR_FD", False), mock.patch.object(_windows, "available", lambda: False):
            pack = self.opened(root)
            self.assertEqual(pack.backend, "fallback")
            self.assertEqual(pack.kind("out"), "link")
            self.assertIn(("out", "link"), [tuple(entry) for entry in pack.listdir(".")])
            self.assertFalse(pack.is_dir("out"))
            for act in (lambda: pack.read_bytes("out/b.txt", limit=100), lambda: pack.listdir("out"),
                        lambda: pack.read_bytes("out/e/c.txt", limit=100), lambda: pack.sub("out"),
                        lambda: fs.scan_beneath(pack, ("out", "e"))):
                with self.assertRaises(OSError):
                    act()


@unittest.skipUnless(PINNED and SYMLINKS, "needs a backend that pins the root (posix or windows), and symbolic links")
class PinnedRootTests(TempTree):
    """The root is opened once: swapping it, or an ancestor of it, afterwards does not redirect a single read."""

    def setUp(self):
        super().setUp()
        self.root = self.tree(self.base / "outer" / "inner" / "pack", {"zone/card.md": "ORIGINAL"})
        self.evil = self.tree(self.base / "evil" / "inner" / "pack", {"zone/card.md": "EVIL", "zone/planted.md": "EVIL"})

    def assert_original(self, pack: PackRoot) -> None:
        self.assertEqual(pack.read_bytes("zone/card.md", limit=100), b"ORIGINAL")
        self.assertEqual(pack.listdir("zone"), [("card.md", "file")])
        self.assertFalse(pack.exists("zone/planted.md"))
        self.assertEqual(fs.read_limited(pack.path / "zone" / "card.md", 100, pack), b"ORIGINAL")
        self.assertTrue(fs.safe_file(pack.path / "zone" / "card.md", pack))
        self.assertFalse(fs.safe_file(pack.path / "zone" / "planted.md", pack))

    def test_the_root_replaced_by_a_symlink_after_it_was_opened(self):
        pack = self.opened(self.root)
        self.assert_original(pack)
        self.root.rename(self.root.with_name("pack.orig"))
        os.symlink(self.evil, self.root)
        self.assertEqual((self.root / "zone" / "card.md").read_text(encoding="utf-8"), "EVIL")      # the trap is set
        self.assert_original(pack)

    def test_the_root_replaced_by_another_directory_after_it_was_opened(self):
        pack = self.opened(self.root)
        self.root.rename(self.root.with_name("pack.orig"))
        shutil.copytree(self.evil, self.root)
        self.assert_original(pack)

    def test_an_ancestor_replaced_by_a_symlink_after_the_root_was_opened(self):
        pack = self.opened(self.root)
        outer = self.base / "outer"
        if os.name == "nt":                     # Windows refuses to rename a directory while a handle below it is open
            with self.assertRaises(PermissionError):
                outer.rename(self.base / "outer.orig")
            self.assert_original(pack)
            return
        outer.rename(self.base / "outer.orig")
        os.symlink(self.base / "evil", outer)
        self.assertTrue((outer / "inner" / "pack" / "zone" / "planted.md").is_file())             # the trap is set
        self.assert_original(pack)

    def test_a_root_that_was_deleted_is_gone_and_nothing_else_is_read(self):
        pack = self.opened(self.root)
        shutil.rmtree(self.root)
        os.symlink(self.evil, self.root)
        self.assertIsNone(pack.kind("."))
        self.assertFalse(pack.is_dir())
        self.assertFalse(pack.exists("zone/card.md"))
        with self.assertRaises(FileNotFoundError):
            pack.read_bytes("zone/card.md", limit=100)
        self.assertEqual(pack.listdir(), [])

    @unittest.skipUnless(POSIX, "patches the posix walk (tests/test_fs_windows.py has the windows one)")
    def test_renaming_a_directory_mid_descent_cannot_escape_the_root(self):
        """The walk holds each directory it opened: a directory renamed away while the walk is in it is still the one
        walked (its content was inside the root), and one swapped for a link before the walk reaches it is refused."""
        outside = self.tree(self.base / "outside", {"card.md": "OUTSIDE"})

        def swap_zone():
            os.rename(self.root / "zone", self.root / "zone.moved")
            os.symlink(outside, self.root / "zone")

        for moment in ("after the zone directory was opened", "before the zone directory is opened"):
            with self.subTest(moment):
                if (self.root / "zone").is_symlink():
                    os.unlink(self.root / "zone")
                    os.rename(self.root / "zone.moved", self.root / "zone")
                pack = self.opened(self.root)
                done = []

                def hook(path, dir_fd):
                    trigger = "zone" if moment.startswith("after") else "."
                    if not done and path == trigger and dir_fd is not None:
                        done.append(path)
                        swap_zone()

                with mock.patch.object(_posix, "os", OsWithOpen(hook)):
                    try:
                        data = pack.read_bytes("zone/card.md", limit=100)
                    except OSError:
                        data = None                                         # refused: the swapped-in link is not followed
                self.assertEqual(done, ["zone" if moment.startswith("after") else "."])
                self.assertNotEqual(data, b"OUTSIDE")
                if moment.startswith("after"):
                    self.assertEqual(data, b"ORIGINAL")
                else:
                    self.assertIsNone(data)

    @unittest.skipUnless(POSIX, "patches the posix walk (tests/test_fs_windows.py has the windows one)")
    def test_every_open_below_the_root_is_one_component_relative_to_a_descriptor(self):
        pack = self.opened(self.root)
        opened = []
        with mock.patch.object(_posix, "os", OsWithOpen(lambda path, dir_fd: opened.append((path, dir_fd)))):
            self.assert_original(pack)
        self.assertGreater(len(opened), 10)
        for path, dir_fd in opened:
            self.assertIsNotNone(dir_fd, path)                              # nothing below the root is opened by name
            self.assertNotIn("/", path)


@unittest.skipUnless(fs.fs_support_problem() is None and SYMLINKS,
                     "needs descriptor-relative calls or the windows backend, and symbolic links")
class RemovedScratchTests(TempTree):
    def test_a_removed_scratch_refuses_everything_and_never_reaches_a_reused_descriptor(self):
        """remove() gives the scratch directory's descriptors (or handle) back, and their numbers may then go to
        anything else: a directory opened next takes them. Every later operation of the removed scratch refuses
        (ScratchError), so nothing is made in, read from or checked against what took one of those numbers."""
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.base)}):
            scratch = fs.create_scratch()
        scratch.write("zone/card.md", b"x")
        self.assertEqual(scratch.remove(), [])
        if hasattr(scratch, "handle"):                     # nothing given back is kept: no number, no handle value
            self.assertIsNone(scratch.handle.value)
        else:
            self.assertEqual((scratch.fd, scratch.parent_fd), (None, None))
        victim = self.base / "victim"
        victim.mkdir()
        held = []                                          # descriptors that take the numbers given back, where they exist
        if os.name != "nt":
            held = [os.open(victim, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0)) for _ in range(8)]
        self.addCleanup(lambda: [os.close(fd) for fd in held])
        for label, act in (("write", lambda: scratch.write("planted.md", b"x")),
                           ("write deeper", lambda: scratch.write("zone/planted.md", b"x")),
                           ("dir", lambda: scratch.dir(["made"])), ("root", scratch.root), ("verify", scratch.verify)):
            with self.subTest(label), self.assertRaises(fs.ScratchError):
                act()
        self.assertEqual(os.listdir(victim), [])
        self.assertEqual(scratch.remove(), [])                                       # once only: nothing more


@unittest.skipUnless(POSIX and SYMLINKS and os.path.isdir("/proc/self/fd"),
                     "the posix scratch directory finds where it was moved through /proc (macOS: F_GETPATH)")
class MovedScratchRemovalTests(TempTree):
    """A scratch directory moved away is removed where it went relative to a descriptor of the directory it is in now,
    after that entry was looked at as itself and found to be the scratch directory: a path swapped after it was
    found and before it was removed (its new parent for a link to elsewhere, or its new name for another empty
    directory) loses nothing that is not the scratch directory, which is then left, emptied, and reported."""

    def test_a_moved_scratch_directory_is_removed_only_where_it_is(self):
        for swap in ("nothing", "its new parent swapped for a link to elsewhere", "another directory at its new name"):
            with self.subTest(swap):
                case = self.base / swap.replace(" ", "-")
                spool, away, decoy = case / "spool", case / "away", case / "decoy"
                for folder in (spool, away, decoy / "moved"):
                    folder.mkdir(parents=True)                 # decoy/moved: what a removal by the path would take
                with mock.patch.dict(os.environ, {"TMPDIR": str(spool)}):
                    scratch = fs.create_scratch()
                scratch.write("zone/card.md", b"x")
                moved = away / "moved"
                os.rename(scratch.path, moved)
                real = fs.Scratch._where_now

                def found_then_swapped(made):
                    where = real(made)
                    if swap.startswith("its new parent"):
                        os.rename(away, case / "away.orig")
                        os.symlink(decoy, away, target_is_directory=True)
                    elif swap.startswith("another"):
                        os.rename(moved, case / "moved.orig")
                        moved.mkdir()
                    return where
                with mock.patch.object(fs.Scratch, "_where_now", found_then_swapped):
                    problems = scratch.remove()
                self.assertTrue((decoy / "moved").is_dir(), "a directory that was not the scratch one was removed")
                if swap == "nothing":
                    self.assertEqual(problems, [])
                    self.assertFalse(moved.exists())
                else:
                    self.assertEqual(len(problems), 1, problems)              # left where it went, emptied, and said
                    self.assertIn("could not remove", problems[0])
                    if swap.startswith("another"):
                        self.assertTrue(moved.is_dir())
                        self.assertEqual(list((case / "moved.orig").iterdir()), [])
                    else:
                        self.assertEqual(list((case / "away.orig" / "moved").iterdir()), [])


class ScratchRootTests(TempTree):
    def test_what_a_scratch_directory_holds_is_read_back_through_its_descriptor(self):
        with mock.patch.dict(os.environ, {"TMPDIR": str(self.base)}):
            scratch = fs.create_scratch()
        try:
            scratch.write("zone/card.md", b"WRITTEN")                       # a slash path, or its parts
            scratch.write(["zone", "other.md"], b"OTHER")
            for bad in ("zone/../escape.md", "./x.md", "zone//y.md", "zone/card.md", ""):
                with self.subTest(bad), self.assertRaises(fs.ScratchError):
                    scratch.write(bad, b"x")
            escape = self.base / "escaped.md"                               # a component that is a whole path
            for bad in ([str(escape)], ["zone", str(escape)], ["zone/sub", "x.md"], ["zone", ".."], ["zone", ""],
                        ("zone", "a" + os.sep + "b.md"), []):
                with self.subTest(bad), self.assertRaises(fs.ScratchError):
                    scratch.write(bad, b"x")
            for bad in ([str(self.base / "made-outside")], ["zone", "a/b"], [".."]):
                with self.subTest(bad), self.assertRaises(fs.ScratchError):
                    scratch.dir(bad)
            self.assertFalse(escape.exists() or (self.base / "made-outside").exists())
            with scratch.root() as written:
                self.assertEqual(written.path, scratch.path)
                if os.name == "nt":             # Windows keeps a directory in place while a handle below it is open
                    with self.assertRaises(PermissionError):
                        os.rename(scratch.path, self.base / "moved")
                    self.assertEqual(written.read_bytes("zone/card.md", limit=100), b"WRITTEN")
                    scratch.verify()
                    return
                os.rename(scratch.path, self.base / "moved")                # wherever its name points by then
                os.symlink(self.tree(self.base / "elsewhere", {"zone/card.md": "ELSEWHERE"}), scratch.path)
                self.assertEqual(written.read_bytes("zone/card.md", limit=100), b"WRITTEN")
            with self.assertRaises(fs.ScratchError):
                scratch.verify()                                            # and the name no longer leads to it
        finally:
            self.assertEqual(scratch.remove(), [])
        self.assertFalse((self.base / "moved").exists())


@unittest.skipIf(os.name == "nt", "descriptors of directories are POSIX's")
class RemovedDirectoryTests(TempTree):
    """A removed root is refused on every POSIX system. macOS keeps a link count on a removed directory, so there the
    check asks where the descriptor is now (F_GETPATH); these cases play macOS on any POSIX system."""

    def macos(self, where):
        """macOS for `removed_directory`: a link count that never drops and F_GETPATH answering `where()`."""
        from theseed.fs import access
        real_fstat = os.fstat

        def fstat(fd):
            info = real_fstat(fd)
            return os.stat_result((info.st_mode, info.st_ino, info.st_dev, max(info.st_nlink, 2), *tuple(info)[4:]))

        def fcntl_call(fd, op, arg):
            found = where()
            if isinstance(found, OSError):
                raise found
            return os.fsencode(found) + b"\0" * (len(arg) - len(os.fsencode(found)))

        fake = type(sys)("fcntl")
        fake.F_GETPATH, fake.fcntl = 50, fcntl_call
        return [mock.patch.object(access.sys, "platform", "darwin"), mock.patch.object(access.os, "fstat", fstat),
                mock.patch.dict(sys.modules, {"fcntl": fake})]

    def check(self, where, removed: bool, before=None):
        from contextlib import ExitStack
        from theseed.fs.access import removed_directory
        root = self.base / "root"
        root.mkdir()
        fd = os.open(root, os.O_RDONLY | getattr(os, "O_DIRECTORY", 0))
        self.addCleanup(os.close, fd)
        if before:
            before(root)
        with ExitStack() as stack:
            for patch in self.macos(lambda: where(root)):
                stack.enter_context(patch)
            self.assertIs(removed_directory(fd), removed)

    def test_a_directory_still_where_it_was_is_there(self):
        self.check(lambda root: str(root), False)

    def test_a_directory_moved_elsewhere_is_still_there(self):
        self.check(lambda root: str(self.base / "moved"), False, before=lambda root: root.rename(self.base / "moved"))

    def test_a_removed_directory_whose_old_path_names_nothing_is_removed(self):
        self.check(lambda root: str(root), True, before=lambda root: root.rmdir())

    def test_a_removed_directory_whose_old_path_names_a_link_now_is_removed(self):
        def swap(root):
            root.rmdir()
            (self.base / "elsewhere").mkdir()
            os.symlink(self.base / "elsewhere", root)
        self.check(lambda root: str(root), True, before=swap)

    def test_a_directory_whose_path_cannot_be_had_is_removed(self):
        self.check(lambda root: OSError(errno.ENOENT, "gone"), True)

    def test_a_root_removed_from_under_its_descriptor_is_no_directory_on_macos(self):
        from contextlib import ExitStack
        from theseed.fs.access import is_dir_beneath, kind_beneath
        pack = self.opened(self.tree(self.base / "pack", {"world-pack.yaml": "x: 1\n"}))
        shutil.rmtree(self.base / "pack")
        with ExitStack() as stack:
            for patch in self.macos(lambda: str(self.base / "pack")):
                stack.enter_context(patch)
            self.assertIsNone(kind_beneath(pack, []))
            self.assertFalse(is_dir_beneath(pack, []))


if __name__ == "__main__":
    unittest.main()
