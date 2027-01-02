"""A save directory: the one writable root of the SDK, pinned by descriptor like a pack root.

`SaveRoot.open(path, create=True)` resolves `path` once (it is its owner's trust declaration, links in it included) and
makes it (mode 0700) when it is missing; the directory is then held open and everything below it is reached from that
descriptor one component at a time with O_NOFOLLOW: a directory is made with mkdirat (0700), a file is replaced
atomically (a new file created exclusively next to it, written, fsynced and renamed over it, 0600), appended to with
O_APPEND, read under a byte limit, listed or removed, always relative to its parent's descriptor. A symbolic link or a
special file (FIFO, socket, device) anywhere below the root is refused, never followed or opened for writing; renaming
or replacing the root, an ancestor of it or a directory on the way after it was opened sends nothing elsewhere.

A file that is changed in place (appended to, or locked) must have no other name: a hard link would carry the change
to the file behind it, another NPC's ledger or something outside the save, so one with other links is refused (EMLINK)
before a byte is written. A replace never changes the file it replaces, so it needs no such check. `lock(rel)` holds an
exclusive lock on a lock file while a block runs, across processes (flock on POSIX, a locked byte on Windows): what
`theseed.memory` takes around every change of one NPC's files; `hold_lock(rel)` takes the same lock and holds it until
the root closes (a play session's hold on its save), and `take_lease(rel)` says which of the users of the root may write
(`theseed.fs.lease`).

`mkdir(rel)` makes a directory that must be new (a scaffolded zone): an existing entry of that name, a link included,
is FileExistsError. `publish(rel, data)` makes a file that must not be replaced once it is there (the server's token,
the files of a scaffolded zone): `data` is written
whole to a new temporary file, which then gets the name only if nothing has it yet (a hard link on POSIX, a rename that
replaces nothing on Windows), so a reader sees no file or all of it and of two writers at once exactly one succeeds.
`read_private(rel)` reads a file only while the save directory itself, the directories down to the file and the file
are this user's alone (POSIX: owned by this user, no permission for group or others; Windows: owned by this user, no
allow entry for anyone but the user, SYSTEM and Administrators). A directory another writer makes at the same moment
is taken as found, never as an error.

Everything a save holds is written through this class: `world.json` (`theseed.session`) and the NPC memory directories
(`theseed.memory`). Nothing in a save is opened by a path handed out (`theseed.memory` keeps its search index in memory).

On Windows (the `windows` backend, `theseed.fs._windows`) the save directory is held as a handle and every directory and
file below it is opened or created relative to the handle of the directory before, reparse points refused; what is made
gets a protected DACL that grants the current user alone full access (the form 0700 and 0600 take there), and a file is
replaced by a temporary one renamed over it through its own handle.

Where the platform has neither (the `fallback` backend) the same operations are made by path after an lstat of every
component (on Windows any reparse point, a junction included, is a link to that look), with the race between the look
and the act that no path-based writer can close. A closed SaveRoot refuses every operation (ValueError), as a closed
PackRoot does.
"""

from __future__ import annotations

import contextlib
import errno
import functools
import os
import stat
import threading
import time
import weakref
from pathlib import Path

from . import _posix, _windows
from ._posix import NOCTTY, check_spelling, open_beneath, stat_kind
from .access import Entry, PackRoot, _plain_parts, backend_name, single_root
from .lease import FORKED, Lease, LeaseEnded, LeaseHeld

DIR_MODE = 0o700
FILE_MODE = 0o600
TEMP_PREFIX = ".seed-save-"
#: why a lease is over once its root let go of the lock
GIVEN_BACK = "the save was closed here: it is opened again before anything more of it is changed"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC | _BINARY
# What is already there is opened as found: never blocking on it, never as a controlling terminal (NOCTTY).
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _NOFOLLOW | _CLOEXEC | _NONBLOCK | _BINARY | NOCTTY
_LOCK = os.O_RDWR | os.O_CREAT | _NOFOLLOW | _CLOEXEC | _NONBLOCK | _BINARY | NOCTTY
LOCK_TIMEOUT = 10.0          # seconds a lock is waited for before TimeoutError
_LOCK_POLL = 0.02
#: os.link never follows a link at its source where the platform can say so (linkat without AT_SYMLINK_FOLLOW).
_LINK_AS_IT_IS = {"follow_symlinks": False} if os.link in os.supports_follow_symlinks else {}


def _refused(kind: str | None, name: str) -> OSError:
    """The error for an entry that is there but is not a regular file."""
    if kind == "link":
        return OSError(errno.ELOOP, "symbolic links are refused in a save directory", name)
    if kind == "dir":
        return OSError(errno.EISDIR, "a directory is where a file was expected", name)
    return OSError(errno.EINVAL, "not a regular file", name)


_kind_of = stat_kind          # what lstat says of an entry; on Windows any reparse point is a link


def _open_or_create(dfd: int, name: str, flags: int) -> int:
    # Avoid concurrent non-exclusive O_CREAT on macOS. Between EEXIST and
    # opening the existing file it can disappear; retry only that race.
    retries = 2
    while True:
        try:
            return os.open(name, flags | os.O_CREAT | os.O_EXCL, FILE_MODE, dir_fd=dfd)
        except FileExistsError:
            pass
        try:
            return os.open(name, flags & ~os.O_CREAT, dir_fd=dfd)
        except FileNotFoundError:
            if not retries:
                raise
            retries -= 1


def _single(fd: int, name: str) -> None:
    """Refuse an open file that is not a regular file, or that has other names (hard links): it is about to be changed
    in place, and the change must not reach a file behind another name."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise _refused("other", name)
    if info.st_nlink > 1:
        raise OSError(errno.EMLINK, "a file with other links (hard links) is refused in a save directory", name)


def _try_lock(fd: int) -> bool:
    """Take an exclusive lock on the open file `fd` without waiting; False when another holds it. flock where the platform
    has it (held by this open file), else msvcrt's lock of the first byte (held by this descriptor; a byte past the end
    of an empty file can be locked). OSError ENOTSUP where there is neither."""
    try:
        import fcntl
    except ImportError:
        fcntl = None
    if fcntl is not None:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError:
            return False
        return True
    try:
        import msvcrt
    except ImportError:
        raise OSError(errno.ENOTSUP, "this platform has no file locks") from None
    os.lseek(fd, 0, os.SEEK_SET)
    try:
        msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
    except OSError:
        return False
    return True


def _unlock(fd: int) -> None:
    try:
        import fcntl
    except ImportError:
        import msvcrt
        os.lseek(fd, 0, os.SEEK_SET)
        msvcrt.locking(fd, msvcrt.LK_UNLCK, 1)
        return
    fcntl.flock(fd, fcntl.LOCK_UN)


def _posix_privacy(info: os.stat_result) -> str | None:
    """Why a file or directory (its stat) is not this user's alone, None when it is: owned by another user, or with a
    permission bit for its group or for others."""
    if info.st_uid != os.geteuid():
        return f"it is owned by another user (uid {info.st_uid})"
    mode = stat.S_IMODE(info.st_mode)
    if mode & 0o077:
        return f"its group or others have permissions on it (mode {mode:04o})"
    return None


class NotPrivate(PermissionError):
    """What `SaveRoot.read_private` raises when a path is not this user's alone: `where` is that path below the save
    directory, "" for the save directory itself (what fixes it differs: the save directory is made private, a file or a
    directory below it, which others may have read or replaced, is not trusted again); its strerror says which and
    why."""

    where: str | None = None


def _not_private(where: str, problem: str) -> NotPrivate:
    failure = NotPrivate(errno.EACCES, f"{where or 'the save directory itself'}: {problem}")
    failure.where = where
    return failure


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        if (written := os.write(fd, view)) <= 0:
            raise OSError(errno.ENOSPC, os.strerror(errno.ENOSPC))
        view = view[written:]


def _let_go_of(fd: int) -> None:
    """Close a descriptor that nothing hangs on any more: of a directory, of a lock, or of a file whose bytes are on the disk (fsync)
    and which has its name. What a close may still complain of then is no failure of what was done: said to have failed, it would
    be done again, or taken for undone."""
    with contextlib.suppress(OSError):
        os.close(fd)


class SaveRoot(PackRoot):
    """A writable directory, opened once; everything below it is reached from it (see the module docstring).

    It reads like a PackRoot (`read_bytes`, `listdir`, `exists`, `kind`, `is_dir`) and adds the writes: `makedirs`,
    `mkdir` (exclusive), `write_atomic`, `append`, `remove`, `rmdir`, `lock` and `publish`, and the guarded read
    `read_private`. Paths are `/`-separated
    and relative to the root; `..`, `.`, empty components and separators are refused (OSError EINVAL). Close it when done
    (it is a context manager)."""

    def __init__(self, path: Path, given: Path, fd: int | None, backend: str, handle=None):
        super().__init__(path, given, fd, backend, handle)
        self._held_locks: dict = {}                   # lock file -> the lock held on it (`hold_lock`)
        self._lockers: dict[str, int] = {}            # and the process that took it
        self._leases: dict[str, Lease] = {}           # lock file -> who may write what it guards (`take_lease`)
        self._init_mutexes()

    def _init_mutexes(self) -> None:
        self._handover = threading.Lock()
        self._taking = weakref.WeakValueDictionary()  # only takers and waiters keep the per-file mutex alive
        self._keeping = threading.RLock()             # held while it is said which are held, and while the root is closed
        self._pid = os.getpid()

    def _local_mutexes(self) -> None:
        # After fork the parent threads cannot release these copies. File locks still belong to the parent.
        if self._pid != os.getpid():
            self._init_mutexes()

    @property
    def _giving(self):
        self._local_mutexes()
        return self._handover

    @classmethod
    def open(cls, path, *, create: bool = False) -> "SaveRoot":
        """Open the directory `path` (relative to the working directory unless absolute), making it (0700, missing parents
        included) when `create` is set. Raises OSError when it is not a directory that can be opened (EINVAL, before
        anything is made, for a path no file can have: `_posix.unspellable`)."""
        raw = Path(check_spelling(os.fspath(path)))
        given = single_root(raw if raw.is_absolute() else Path(os.getcwd()) / raw)
        backend = backend_name()
        if create and not os.path.lexists(given):
            if backend == _windows.NAME:             # the parents as os.makedirs makes them, the save itself private
                os.makedirs(given.parent, exist_ok=True)
                try:
                    _windows.make_private_directory(given)
                except FileExistsError:
                    pass
            else:
                os.makedirs(given, mode=DIR_MODE, exist_ok=True)
        real = Path(os.path.realpath(given))
        if backend == "posix":
            return cls(real, given, _posix.open_root(real), backend)
        if backend == _windows.NAME:
            return cls(real, given, None, backend, _windows.open_root(real))
        if not os.path.isdir(real):
            raise NotADirectoryError(errno.ENOTDIR, "not a directory", str(real))
        return cls(real, given, None, backend)

    def sub(self, rel, *, create: bool = False) -> "SaveRoot":
        """The directory `rel` below this root as a SaveRoot of its own, reached from this one (made, 0700, when `create`
        is set and it is missing) and pinned from then on. Raises OSError."""
        self._live()
        parts = _plain_parts(rel)
        if self.fd is not None:
            fd = open_beneath(self, parts, directory=True, create=create, dir_mode=DIR_MODE)
            return SaveRoot(self.path.joinpath(*parts), self.given.joinpath(*parts), fd, self.backend)
        if self.handle is not None:
            handle = _windows.walk(self.handle, parts, create=create, private=True)
            return SaveRoot(self.path.joinpath(*parts), self.given.joinpath(*parts), None, self.backend, handle)
        self._fallback_dirs(parts, create)
        return SaveRoot(self.path.joinpath(*parts), self.given.joinpath(*parts), None, self.backend)

    # ------------------------------------------------------------------ the walk

    def _dir(self, parts: tuple[str, ...], create: bool) -> int:
        """A descriptor of the directory `parts` below the root (made when `create`); the caller closes it."""
        return open_beneath(self, parts, directory=True, create=create, dir_mode=DIR_MODE)

    def _handle(self, parts: tuple[str, ...], create: bool):
        """The windows backend's `_dir`: a handle of the directory `parts` (made, private, when `create`)."""
        return _windows.walk(self.handle, parts, create=create, private=True)

    def _fallback_dirs(self, parts: tuple[str, ...], create: bool) -> Path:
        """The path of the directory `parts` below the root, every component looked at with lstat (made when `create`). Of a root that
        was opened by path alone: one that was closed since it was asked has no descriptor either, and is refused."""
        self._live()
        here = self.path
        for part in parts:
            here = here / part
            try:
                kind = _kind_of(os.lstat(here))
            except FileNotFoundError:
                if not create:
                    raise
                try:
                    os.mkdir(here, DIR_MODE)
                except FileExistsError:     # made by someone else meanwhile: looked at as found
                    pass
                kind = _kind_of(os.lstat(here))
            if kind != "dir":
                raise _refused(kind, part)
        return here

    @staticmethod
    def _entry(dfd: int, name: str) -> str | None:
        """What the entry `name` of the directory `dfd` is, as lstat sees it (None when there is none)."""
        try:
            return _kind_of(os.stat(name, dir_fd=dfd, follow_symlinks=False))
        except FileNotFoundError:
            return None

    # ------------------------------------------------------------------ writing

    def makedirs(self, rel) -> None:
        """Make the directory `rel` and every missing one on the way (0700); a link or a file on the way is refused."""
        self._live()
        parts = _plain_parts(rel)
        if self.handle is not None:
            self._handle(parts, True).close()
            return
        if self.fd is None:
            self._fallback_dirs(parts, True)
            return
        _let_go_of(self._dir(parts, True))

    def mkdir(self, rel) -> None:
        """Make the directory `rel` exclusively (0700): FileExistsError when anything has that name already, a link
        included (it is never followed). The directories on the way are made as `makedirs` makes them; a link or a file
        on the way is refused."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a directory name is needed")
        if self.handle is not None:
            with self._handle(parts[:-1], True) as parent:
                _windows.make_directory(parent, parts[-1], private=True).close()
            return
        if self.fd is None:
            os.mkdir(self._fallback_dirs(parts[:-1], True) / parts[-1], DIR_MODE)     # mkdir never follows a link
            return
        dfd = self._dir(parts[:-1], True)
        try:
            os.mkdir(parts[-1], DIR_MODE, dir_fd=dfd)
        finally:
            _let_go_of(dfd)

    def write_atomic(self, rel, data: bytes) -> None:
        """Replace the file `rel` (its directories made as needed) with `data`, atomically: a new file is created
        exclusively next to it (0600), written, fsynced and renamed over it, so a reader sees the old bytes or the new
        ones and a failure leaves the old file and no temporary one. A link or a special file at `rel` is refused."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")
        name = parts[-1]
        if self.handle is not None:
            self._windows_write(parts, data)
            return
        if self.fd is None:
            self._fallback_write(self._fallback_dirs(parts[:-1], True), name, data)
            return
        dfd = self._dir(parts[:-1], True)
        temporary = None
        try:
            kind = self._entry(dfd, name)
            if kind not in (None, "file"):
                raise _refused(kind, name)
            for _ in range(16):
                candidate = TEMP_PREFIX + os.urandom(6).hex() + ".tmp"
                try:
                    fd = os.open(candidate, _CREATE, FILE_MODE, dir_fd=dfd)
                except FileExistsError:
                    continue
                temporary = candidate
                break
            else:
                raise OSError(errno.EEXIST, "cannot create a temporary file in the save directory")
            try:
                _write_all(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            kind = self._entry(dfd, name)            # looked at again right before the swap
            if kind not in (None, "file"):
                raise _refused(kind, name)
            os.replace(temporary, name, src_dir_fd=dfd, dst_dir_fd=dfd)
            temporary = None
            try:
                os.fsync(dfd)
            except OSError:                          # not every file system syncs a directory
                pass
        finally:
            if temporary is not None:
                try:
                    os.unlink(temporary, dir_fd=dfd)
                except OSError:
                    pass
            _let_go_of(dfd)

    def _windows_write(self, parts: tuple[str, ...], data: bytes) -> None:
        """`write_atomic` on the windows backend: a temporary file created exclusively (private) in the directory's
        handle, written, flushed and renamed over the target through its own handle; removed again on any failure."""
        name = parts[-1]
        with self._handle(parts[:-1], True) as directory:
            kind = _windows.entry_kind(directory, name)
            if kind not in (None, "file"):
                raise _refused(kind, name)
            for _ in range(16):
                temporary = TEMP_PREFIX + os.urandom(6).hex() + ".tmp"
                try:
                    created = _windows.create_file(directory, temporary, private=True)
                except FileExistsError:
                    continue
                break
            else:
                raise OSError(errno.EEXIST, "cannot create a temporary file in the save directory")
            fd = _windows.as_fd(created, os.O_WRONLY)
            renamed = False
            try:
                _write_all(fd, data)
                os.fsync(fd)
                kind = _windows.entry_kind(directory, name)          # looked at again right before the swap
                if kind not in (None, "file"):
                    raise _refused(kind, name)
                _windows.rename_over(_windows.fd_handle(fd), name)
                renamed = True
            finally:
                if not renamed:
                    try:
                        _windows.delete(_windows.fd_handle(fd))
                    except OSError:
                        pass
                _let_go_of(fd)

    def _fallback_write(self, directory: Path, name: str, data: bytes) -> None:
        target = directory / name
        try:
            kind = _kind_of(os.lstat(target))
        except FileNotFoundError:
            kind = None
        if kind not in (None, "file"):
            raise _refused(kind, name)
        temporary = directory / (TEMP_PREFIX + os.urandom(6).hex() + ".tmp")
        fd = os.open(temporary, _CREATE, FILE_MODE)
        try:
            try:
                _write_all(fd, data)
                os.fsync(fd)
            finally:
                os.close(fd)
            os.replace(temporary, target)
        except BaseException:
            try:
                os.unlink(temporary)
            except OSError:
                pass
            raise

    def append(self, rel, data: bytes) -> None:
        """Append `data` to the file `rel` (made, 0600, with its directories, when missing) and fsync it. The file is
        opened with O_NOFOLLOW and checked with fstat before a byte is written: a link, a special file or a file with other
        names (hard links, EMLINK) is refused."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")
        name = parts[-1]
        if self.handle is not None:
            with self._handle(parts[:-1], True) as directory:
                fd = _windows.as_fd(_windows.open_append(directory, name, private=True), os.O_WRONLY | os.O_APPEND)
        elif self.fd is None:
            directory = self._fallback_dirs(parts[:-1], True)
            try:
                kind = _kind_of(os.lstat(directory / name))
            except FileNotFoundError:
                kind = None
            if kind not in (None, "file"):
                raise _refused(kind, name)
            fd = os.open(directory / name, _APPEND, FILE_MODE)
        else:
            dfd = self._dir(parts[:-1], True)
            try:
                try:
                    fd = _open_or_create(dfd, name, _APPEND)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENXIO, errno.EISDIR):
                        raise _refused(self._entry(dfd, name), name) from None
                    raise
            finally:
                _let_go_of(dfd)
        try:
            _single(fd, name)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            _let_go_of(fd)

    @contextlib.contextmanager
    def lock(self, rel, *, timeout: float = LOCK_TIMEOUT):
        """Hold an exclusive lock on the file `rel` (made, empty and 0600, with its directories, when missing) while the
        block runs. Another process, or another root in this one, that locks the same file waits for it, at most
        `timeout` seconds (then TimeoutError: nothing waits forever). The file is reached and checked as `append`
        reaches and checks one (no link, no special file, no other names) and is never written. A file that was removed
        before its lock was given (its holder took it away with its directory) keeps nobody out any more: that is
        FileNotFoundError, never a lock held (POSIX and Windows backends). Not reentrant: the same root locking the file again inside
        the block waits for itself."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")
        name = parts[-1]
        if self.handle is not None:
            with self._handle(parts[:-1], True) as directory:
                fd = _windows.as_fd(_windows.open_lock(directory, name, private=True), os.O_RDWR)
        elif self.fd is None:
            directory = self._fallback_dirs(parts[:-1], True)
            try:
                kind = _kind_of(os.lstat(directory / name))
            except FileNotFoundError:
                kind = None
            if kind not in (None, "file"):
                raise _refused(kind, name)
            fd = os.open(directory / name, _LOCK, FILE_MODE)
        else:
            dfd = self._dir(parts[:-1], True)
            try:
                try:
                    fd = _open_or_create(dfd, name, _LOCK)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENXIO, errno.EISDIR):
                        raise _refused(self._entry(dfd, name), name) from None
                    raise
            finally:
                _let_go_of(dfd)
        pid = os.getpid()
        try:
            _single(fd, name)
            deadline = time.monotonic() + timeout
            while not _try_lock(fd):
                if time.monotonic() >= deadline:
                    raise TimeoutError(errno.ETIMEDOUT, f"the lock was not given within {timeout:g} seconds", name)
                time.sleep(_LOCK_POLL)
            try:
                if (self.fd is not None and os.fstat(fd).st_nlink == 0
                        or self.handle is not None and _windows.deleted(_windows.fd_handle(fd))):
                    raise FileNotFoundError(errno.ENOENT, "the lock file was removed before its lock was given", name)
                yield
            finally:
                if os.getpid() == pid:                        # (a forked process lets go of its copy, never of the lock)
                    with contextlib.suppress(OSError):        # (closing the file lets go of it too)
                        _unlock(fd)
        finally:
            _let_go_of(fd)

    def hold_lock(self, rel, *, timeout: float = LOCK_TIMEOUT) -> None:
        """Take the exclusive lock on the file `rel` (as `lock` makes, reaches and checks it) and hold it until this
        root is closed (or `release_lock(rel)`): another root that asks for it meanwhile waits at most its own
        timeout. (LeaseEnded in a process that was forked since: the lock is the parent's, and so is this root.) A root that already holds `rel` keeps it (the lock is not reentrant: a second `lock` of the same root would
        wait for itself; of two threads that ask at once the second finds what the first took). A root that is closed while the lock is
        waited for holds none: it is let go of, and that is ValueError. Of the users of one root, `take_lease` says who may
        write."""
        self._live()
        self._not_inherited(rel)
        self._local_mutexes()
        deadline = time.monotonic() + timeout
        with self._keeping:
            taking = self._taking.setdefault(rel, threading.Lock())       # (its own: whoever waits for another file's holds up nobody)
        if not taking.acquire(timeout=max(0.0, timeout)):
            raise TimeoutError(errno.ETIMEDOUT, f"the lock was not given within {timeout:g} seconds", rel)
        try:
            if rel in self._held_locks:
                return
            context = self.lock(rel, timeout=max(0.0, deadline - time.monotonic()))
            context.__enter__()
            try:
                with self._keeping:
                    self._live()                           # (closed since: nobody would let go of it any more)
                    self._held_locks[rel], self._lockers[rel] = context, os.getpid()
            except BaseException:
                context.__exit__(None, None, None)
                raise
        finally:
            taking.release()

    def _not_inherited(self, rel) -> None:
        """LeaseEnded when another process took the lock this root holds."""
        if self._lockers.get(rel, os.getpid()) != os.getpid():
            raise LeaseEnded(FORKED)

    def holds_lock(self, rel) -> bool:
        """Whether this root holds the lock `hold_lock(rel)` takes."""
        return rel in self._held_locks

    def take_lease(self, rel, *, timeout: float = LOCK_TIMEOUT, instead: str | None = None) -> Lease:
        """A new `Lease` of what the lock file `rel` guards, its lock held from now on (`hold_lock`). There is one at a time:
        the one given before is ended with the reason `instead`, or, without one, stays, and this is LeaseHeld. Whoever is
        still inside a change under it, though somebody else ended it a moment ago, is waited for (`Lease.end`). Asking and
        giving are one step: of two that ask at once, the second finds the first."""
        return self.hand_over(rel, lambda _before: None, timeout=timeout, instead=instead)[0]

    def hand_over(self, rel, ask, *, timeout: float = LOCK_TIMEOUT, instead: str | None = None, mine: Lease | None = None,
                  idle: bool = False) -> tuple[Lease, object]:
        """`take_lease`, once `ask` has looked at what the lease guards: (the lease, what `ask` said). It is given the lease that
        is held (None when none is), whose holder is waited for and changes nothing meanwhile (`Lease.paused`); when it raises,
        everything is as it was, that holder too. `mine`: the lease whoever asks had last: when that is the one that is held, once the asking is this one's turn, it is let go of and
        not taken (`Lease.closed`). `idle`: it is held for
        nobody yet (`Lease.idle`), and one that is held so already is given as it is; whoever plays may have an idle one, without
        an `instead` too."""
        with self._giving:
            self._not_inherited(rel)
            before = self._leases.get(rel)
            held = before is not None and before.open
            if held and before.idle and idle:
                return before, None
            if held and instead is None and not before.idle:
                raise LeaseHeld(f"{rel} is held")
            if before is not None and not held:
                before.end(GIVEN_BACK)                         # somebody may be inside still
            ours = rel in self._held_locks
            self.hold_lock(rel, timeout=timeout)
            try:
                with before.paused() if held else contextlib.nullcontext():
                    said = ask(before if held else None)
                    if held:
                        before.end(GIVEN_BACK if before is mine else instead or GIVEN_BACK, closed=before is mine)
            except BaseException:
                if not ours:
                    self._unhold(rel)
                raise
            self._leases[rel] = lease = Lease(idle=idle)
            return lease, said

    @property
    def base(self) -> "SaveRoot":
        """This root as whoever opened it has it: itself, or, of one as the holder of a lease has it (`leased`), what that was
        made of."""
        return self

    def leased(self, lease: Lease) -> "SaveRoot":
        """This root as the holder of `lease` has it: it reads as this one does, and every change is made inside
        `lease.using()`, so it is none once the lease was ended (`LeaseEnded`)."""
        return _LeasedRoot(self, lease)

    def release_lock(self, rel) -> None:
        """Let go of a lock `hold_lock` took (nothing when this root does not hold it), the lease under it ended first, and nobody
        inside a change under it any more."""
        with self._giving:
            self._let_go(rel)

    def give_back(self, rel, lease: Lease) -> None:
        """`release_lock` by the holder of `lease`: nothing of another's by now."""
        with self._giving:
            if self._leases.get(rel) is lease:
                self._let_go(rel)

    def _let_go(self, rel) -> None:
        if rel in self._leases:
            self._leases[rel].end(GIVEN_BACK, closed=True)     # waited for before anybody is told that it is free
            del self._leases[rel]
        self._unhold(rel)

    def _unhold(self, rel) -> None:
        with self._keeping:
            self._lockers.pop(rel, None)
            context = self._held_locks.pop(rel, None)
        if context is not None:
            context.__exit__(None, None, None)

    def close(self) -> None:
        """End every lease and let go of every lock `hold_lock` holds, then give the descriptor (or handle) back, as
        `PackRoot.close`."""
        with self._giving:
            self._close()

    def _close(self) -> None:
        """(under `_giving`)"""
        for lease in self._leases.values():                # before any lock goes: nobody is inside a change by then
            lease.end(GIVEN_BACK, closed=True)
        self._leases.clear()
        with self._keeping:
            while self._held_locks:
                _rel, context = self._held_locks.popitem()
                try:
                    context.__exit__(None, None, None)
                except Exception:
                    pass
            super().close()

    def kind(self, rel) -> str | None:
        """`look`: of a save, what cannot be looked at is never taken for what is not there."""
        return self.look(rel)

    def exists(self, rel) -> bool:
        return self.look(rel) is not None

    def publish(self, rel, data: bytes) -> None:
        """Create the file `rel` holding `data`, exclusively and whole: `data` goes to a new private temporary file
        first, which then gets the name only if nothing has that name yet (FileExistsError otherwise; the temporary is
        removed either way). A reader finds no file or all of it, never a part, and of two writers exactly one
        succeeds. POSIX: a hard link of the temporary (linkat, never following a link at the temporary's name), which
        must then be the very file written: a temporary swapped meanwhile (for a link, for another file) never keeps
        the name, which is taken back (OSError ESTALE); Windows: a rename, through the handle of the file written,
        that replaces nothing."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")
        name = parts[-1]
        if self.handle is not None:
            with self._handle(parts[:-1], True) as directory:
                for _ in range(16):
                    try:
                        created = _windows.create_file(directory, TEMP_PREFIX + os.urandom(6).hex() + ".tmp",
                                                       private=True)
                    except FileExistsError:
                        continue
                    break
                else:
                    raise OSError(errno.EEXIST, "cannot create a temporary file in the save directory")
                fd = _windows.as_fd(created, os.O_WRONLY)
                named = False
                try:
                    _write_all(fd, data)
                    os.fsync(fd)
                    _windows.rename_over(_windows.fd_handle(fd), name, replace=False)
                    named = True
                finally:
                    if not named:
                        try:
                            _windows.delete(_windows.fd_handle(fd))
                        except OSError:
                            pass
                    _let_go_of(fd)
            return
        directory = None if self.fd is not None else self._fallback_dirs(parts[:-1], True)
        dfd = self._dir(parts[:-1], True) if self.fd is not None else None

        def at(entry: str):
            return entry if dfd is not None else directory / entry
        temporary = None
        try:
            for _ in range(16):
                candidate = TEMP_PREFIX + os.urandom(6).hex() + ".tmp"
                try:
                    fd = os.open(at(candidate), _CREATE, FILE_MODE, dir_fd=dfd)
                except FileExistsError:
                    continue
                temporary = candidate
                break
            else:
                raise OSError(errno.EEXIST, "cannot create a temporary file in the save directory")
            try:
                _write_all(fd, data)
                os.fsync(fd)
                # EEXIST when the name is taken. The temporary is linked by its name, so the name is then looked at as
                # itself: it must be the file this descriptor wrote, not what a writer of the directory put there.
                os.link(at(temporary), at(name), src_dir_fd=dfd, dst_dir_fd=dfd, **_LINK_AS_IT_IS)
                named, written = os.stat(at(name), dir_fd=dfd, follow_symlinks=False), os.fstat(fd)
                if (named.st_dev, named.st_ino) != (written.st_dev, written.st_ino):
                    os.unlink(at(name), dir_fd=dfd)
                    raise OSError(errno.ESTALE, "the file written was replaced before it got its name; nothing was "
                                  "published", name)
            finally:
                _let_go_of(fd)
        finally:
            if temporary is not None:
                try:
                    os.unlink(at(temporary), dir_fd=dfd)
                except OSError:
                    pass
            if dfd is not None:
                _let_go_of(dfd)

    def read_private(self, rel, *, limit: int) -> bytes:
        """The bytes of the regular file `rel` (at most `limit`, EFBIG otherwise), when the save directory itself, every
        directory between it and the file, and the file are this user's alone: on POSIX owned by this user with no
        permission for group or others, on Windows owned by this user (or the owner this process gives what it makes)
        with no allow entry for anyone but the user, SYSTEM and Administrators. The save directory is looked at first,
        as the root holds it: one others may change could have had anything below it replaced. NotPrivate, a
        PermissionError, otherwise: its `where` is the path below the root that is not private ("" for the save
        directory itself), its strerror says which and why."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")

        def refuse(depth: int, problem: str | None) -> None:
            if problem:
                raise _not_private("/".join(parts[:depth]), problem)
        if self.handle is not None:                 # one walk: each directory looked at is the one the next is in
            directory = _windows.reopen(self.handle)
            try:
                refuse(0, _windows.privacy_problem(directory))
                for depth, part in enumerate(parts[:-1], 1):
                    below = _windows.walk(directory, [part])
                    directory.close()
                    directory = below
                    refuse(depth, _windows.privacy_problem(directory))
                with _windows.open_file(directory, [parts[-1]]) as handle:
                    refuse(len(parts), _windows.privacy_problem(handle))
                    data = _windows.read_open(handle, limit, parts[-1])
            finally:
                directory.close()
        elif self.fd is None:                       # the fallback: every component looked at with lstat, then read
            here = self.path
            refuse(0, _posix_privacy(os.lstat(here)))
            for depth, part in enumerate(parts, 1):
                here = here / part
                refuse(depth, _posix_privacy(os.lstat(here)))
            return self.read_bytes(rel, limit=limit)
        else:                                       # one walk by descriptor, each step fstat-ed as opened
            base = os.O_RDONLY | os.O_NOFOLLOW | getattr(os, "O_CLOEXEC", 0)
            dfd = open_beneath(self, (), directory=True)
            try:
                refuse(0, _posix_privacy(os.fstat(dfd)))
                for depth, part in enumerate(parts[:-1], 1):
                    below = os.open(part, base | os.O_DIRECTORY, dir_fd=dfd)
                    _let_go_of(dfd)
                    dfd = below
                    refuse(depth, _posix_privacy(os.fstat(dfd)))
                fd = os.open(parts[-1], base | _NONBLOCK | NOCTTY, dir_fd=dfd)
            finally:
                _let_go_of(dfd)
            try:
                info = os.fstat(fd)
                if not stat.S_ISREG(info.st_mode):
                    raise OSError(errno.EINVAL, "not a regular file")
                refuse(len(parts), _posix_privacy(info))
                with os.fdopen(fd, "rb", closefd=False) as f:
                    data = f.read(limit + 1)
            finally:
                os.close(fd)
        if len(data) > limit:
            raise OSError(errno.EFBIG, f"larger than {limit} bytes")
        return data

    def read_text(self, rel, *, limit: int) -> str:
        """The UTF-8 text of the regular file `rel`, at most `limit` bytes of it (OSError EFBIG when it is larger;
        UnicodeDecodeError when it is not UTF-8)."""
        return self.read_bytes(rel, limit=limit).decode("utf-8")

    def remove(self, rel) -> bool:
        """Remove the entry `rel` when it is a file or a link (the link itself, never what it points to); True when
        something was removed. A directory is refused."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")
        name = parts[-1]
        if self.handle is not None:
            try:
                directory = self._handle(parts[:-1], False)
            except FileNotFoundError:
                return False
            with directory:
                return _windows.remove_entry(directory, name)
        if self.fd is None:
            try:
                directory = self._fallback_dirs(parts[:-1], False)
                kind = _kind_of(os.lstat(directory / name))
            except FileNotFoundError:
                return False
            if kind == "dir":
                raise _refused(kind, name)
            os.unlink(directory / name)
            return True
        try:
            dfd = self._dir(parts[:-1], False)
        except FileNotFoundError:
            return False
        try:
            kind = self._entry(dfd, name)
            if kind is None:
                return False
            if kind == "dir":
                raise _refused(kind, name)
            os.unlink(name, dir_fd=dfd)
            return True
        finally:
            _let_go_of(dfd)

    def same_directory(self, other: "SaveRoot") -> bool:
        """Whether the two roots are one directory, whatever paths they were opened by (the directories themselves are
        compared, as they are held, on the fallback as they were when they were opened: `identity`)."""
        mine = self.identity()
        return mine is not None and mine == other.identity()

    def rmdir(self, rel) -> None:
        """Remove the empty directory `rel`: OSError when it is not empty, not a directory (a link is never followed) or
        not there, and ENOTSUP on the windows backend, where a directory something still holds open would stay."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a directory name is needed")
        if self.handle is not None:
            raise OSError(errno.ENOTSUP, "a directory is not removed on this backend", parts[-1])
        if self.fd is None:
            os.rmdir(self._fallback_dirs(parts, False))
            return
        dfd = self._dir(parts[:-1], False)
        try:
            os.rmdir(parts[-1], dir_fd=dfd)
        finally:
            _let_go_of(dfd)

    def listdir(self, rel=".", *, limit: int | None = None, meter=None) -> list[Entry]:
        """The entries of the directory `rel`, sorted by name (see PackRoot.listdir); none when it is not there. One that
        cannot be looked at is an OSError, never an empty one."""
        self._live()
        parts = _plain_parts(rel)
        if parts and self.look(rel) is None:
            return []
        try:
            return super().listdir(rel, limit=limit, meter=meter)
        except FileNotFoundError:                    # taken away since it was looked at?
            if parts and self.look(rel) is None:
                return []
            raise

    def __repr__(self) -> str:
        state = "closed" if self.closed else "open" if self.fd is not None or self.handle is not None else "no descriptor"
        return f"SaveRoot({str(self.path)!r}, backend={self.backend!r}, {state})"


class _LeasedRoot(SaveRoot):
    """A SaveRoot as the holder of one lease has it (`SaveRoot.leased`): the root it was made of, shared, not another one. What
    is made of it, a directory below it, is of the same lease; and it gives away nothing but its own: it takes no lease, and
    neither lets go of nor closes a root that is another's by now."""

    def __init__(self, root: SaveRoot, lease: Lease):     # nothing of the root is copied: what it is, it is there
        self.__dict__["_root"], self.__dict__["lease"] = root, lease

    def __getattr__(self, name):                          # (what the class does not define: its descriptor, closed, ...)
        return getattr(self.__dict__["_root"], name)

    def __setattr__(self, name, value) -> None:
        if name in CHANGES:
            raise AttributeError(f"{name} is made under the lease, and by nothing else")
        setattr(self._root, name, value)

    def __repr__(self) -> str:
        return repr(self._root)

    def close(self) -> None:
        """The root, when nobody else has a lease of it: asked while none is being given, so that one asked for meanwhile is
        given first and counts. RuntimeError from inside a change under this one (`Lease.end`): whoever is being given the next
        may be waiting for that very change to be over."""
        if self.lease.inside:
            raise RuntimeError("a save is not given up from inside a change of it")
        with self._root._giving:
            if not any(lease is not self.lease and lease.open for lease in self._root._leases.values()):
                self._root._close()

    def sub(self, rel, *, create: bool = False) -> SaveRoot:
        if not create:
            return self._root.sub(rel).leased(self.lease)
        with self.lease.using():
            return self._root.sub(rel, create=True).leased(self.lease)

    def __del__(self) -> None:
        """(the root is closed by whoever opened it, never by a writer that is forgotten)"""

    @property
    def base(self) -> SaveRoot:
        return self._root

    def hand_over(self, rel, ask, **options) -> tuple[Lease, object]:
        return self.take_lease(rel)

    def take_lease(self, rel, **options) -> Lease:
        raise LeaseHeld(f"{rel} is held: a lease is taken of the root itself, not by the holder of another")

    def release_lock(self, rel) -> None:
        self._root.give_back(rel, self.lease)

    def leased(self, lease: Lease) -> SaveRoot:
        return self._root.leased(lease)

    def give_back(self, rel, lease: Lease) -> None:
        self._root.give_back(rel, lease)

    @contextlib.contextmanager
    def lock(self, rel, *, timeout: float = LOCK_TIMEOUT):
        """Held for a change: the lease is not ended before the block is left."""
        with self.lease.using(), self._root.lock(rel, timeout=timeout):
            yield

    def hold_lock(self, rel, *, timeout: float = LOCK_TIMEOUT) -> None:
        with self.lease.using():                          # (and held past this change: the root's own from then on)
            self._root.hold_lock(rel, timeout=timeout)


def _under_the_lease(name: str):
    plain = getattr(SaveRoot, name)

    @functools.wraps(plain)
    def change(self, *args, **options):
        with self.lease.using():
            return getattr(self._root, name)(*args, **options)
    return change


#: every method of a SaveRoot that changes the disk (`lock` makes its file)
CHANGES = ("makedirs", "mkdir", "write_atomic", "append", "publish", "remove", "rmdir")
for _name in CHANGES:
    setattr(_LeasedRoot, _name, _under_the_lease(_name))
