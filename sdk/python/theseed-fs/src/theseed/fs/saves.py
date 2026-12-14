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
`theseed.memory` takes around every change of one NPC's files.

Everything a save holds is written through this class: `world.json` (`theseed.session`) and the NPC memory directories
(`theseed.memory`). One thing is not: SQLite opens its database by path. `sqlite_path(rel)` hands such a path out only
after the directories on the way have been walked from the descriptor (made when missing), the entry has been checked to
be a regular file (created 0600 when missing) and the path's directory has been compared, by device and inode, with the
descriptor that was walked to. What remains is the window between that check and SQLite's own open: a swap there is not
caught. Callers keep SQLite to that one file (no journal file next to it) and treat what it holds as rebuildable.

On Windows (the `windows` backend, `theseed.fs._windows`) the save directory is held as a handle and every directory and
file below it is opened or created relative to the handle of the directory before, reparse points refused; what is made
gets a protected DACL that grants the current user alone full access (the form 0700 and 0600 take there), a file is
replaced by a temporary one renamed over it through its own handle, and `sqlite_path` compares identities (volume serial
number and file ID) where the posix backend compares device and inode.

Where the platform has neither (the `fallback` backend) the same operations are made by path after an lstat of every
component, with the race between the look and the act that no path-based writer can close. A closed SaveRoot refuses
every operation (ValueError), as a closed PackRoot does.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat
import time
from pathlib import Path

from . import _posix, _windows
from ._posix import open_beneath
from .access import Entry, PackRoot, _plain_parts, backend_name, single_root

DIR_MODE = 0o700
FILE_MODE = 0o600
TEMP_PREFIX = ".seed-save-"
_NOFOLLOW = getattr(os, "O_NOFOLLOW", 0)
_CLOEXEC = getattr(os, "O_CLOEXEC", 0)
_NONBLOCK = getattr(os, "O_NONBLOCK", 0)
_BINARY = getattr(os, "O_BINARY", 0)
_CREATE = os.O_WRONLY | os.O_CREAT | os.O_EXCL | _NOFOLLOW | _CLOEXEC | _BINARY
_APPEND = os.O_WRONLY | os.O_APPEND | os.O_CREAT | _NOFOLLOW | _CLOEXEC | _NONBLOCK | _BINARY
_LOCK = os.O_RDWR | os.O_CREAT | _NOFOLLOW | _CLOEXEC | _NONBLOCK | _BINARY
LOCK_TIMEOUT = 10.0          # seconds a lock is waited for before TimeoutError
_LOCK_POLL = 0.02


def _refused(kind: str | None, name: str) -> OSError:
    """The error for an entry that is there but is not a regular file."""
    if kind == "link":
        return OSError(errno.ELOOP, "symbolic links are refused in a save directory", name)
    if kind == "dir":
        return OSError(errno.EISDIR, "a directory is where a file was expected", name)
    return OSError(errno.EINVAL, "not a regular file", name)


def _kind_of(info: os.stat_result) -> str:
    mode = info.st_mode
    if stat.S_ISLNK(mode):
        return "link"
    if stat.S_ISDIR(mode):
        return "dir"
    if stat.S_ISREG(mode):
        return "file"
    return "other"


def _single(fd: int, name: str) -> None:
    """Refuse an open file that is not a regular file, or that has other names (hard links): it is about to be changed
    in place, and the change must not reach a file behind another name."""
    info = os.fstat(fd)
    if not stat.S_ISREG(info.st_mode):
        raise _refused("other", name)
    if info.st_nlink > 1:
        raise OSError(errno.EMLINK, "a file with other links (hard links) is refused in a save directory", name)


def _lock_calls():
    """(try_lock, unlock) of this platform's file locks."""
    if _windows.available():
        return _windows.try_lock, _windows.unlock
    return _posix.try_lock, _posix.unlock


def _write_all(fd: int, data: bytes) -> None:
    view = memoryview(data)
    while view:
        written = os.write(fd, view)
        view = view[written:]


class SaveRoot(PackRoot):
    """A writable directory, opened once; everything below it is reached from it (see the module docstring).

    It reads like a PackRoot (`read_bytes`, `listdir`, `exists`, `kind`, `is_dir`) and adds the writes: `makedirs`,
    `write_atomic`, `append`, `remove`, and `sqlite_path` for the one file SQLite opens by path. Paths are `/`-separated
    and relative to the root; `..`, `.`, empty components and separators are refused (OSError EINVAL). Close it when done
    (it is a context manager)."""

    @classmethod
    def open(cls, path, *, create: bool = False) -> "SaveRoot":
        """Open the directory `path` (relative to the working directory unless absolute), making it (0700, missing parents
        included) when `create` is set. Raises OSError when it is not a directory that can be opened."""
        raw = Path(os.fspath(path))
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
        """The path of the directory `parts` below the root, every component looked at with lstat (made when `create`)."""
        here = self.path
        for part in parts:
            here = here / part
            try:
                kind = _kind_of(os.lstat(here))
            except FileNotFoundError:
                if not create:
                    raise
                os.mkdir(here, DIR_MODE)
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
        os.close(self._dir(parts, True))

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
            os.close(dfd)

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
                os.close(fd)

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
                    fd = os.open(name, _APPEND, FILE_MODE, dir_fd=dfd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENXIO, errno.EISDIR):
                        raise _refused(self._entry(dfd, name), name) from None
                    raise
            finally:
                os.close(dfd)
        try:
            _single(fd, name)
            _write_all(fd, data)
            os.fsync(fd)
        finally:
            os.close(fd)

    @contextlib.contextmanager
    def lock(self, rel, *, timeout: float = LOCK_TIMEOUT):
        """Hold an exclusive lock on the file `rel` (made, empty and 0600, with its directories, when missing) while the
        block runs. Another process, or another root in this one, that locks the same file waits for it, at most
        `timeout` seconds (then TimeoutError: nothing waits forever). The file is reached and checked as `append`
        reaches and checks one (no link, no special file, no other names) and is never written. Not reentrant: the same
        root locking the file again inside the block waits for itself."""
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
                    fd = os.open(name, _LOCK, FILE_MODE, dir_fd=dfd)
                except OSError as exc:
                    if exc.errno in (errno.ELOOP, errno.EMLINK, errno.ENXIO, errno.EISDIR):
                        raise _refused(self._entry(dfd, name), name) from None
                    raise
            finally:
                os.close(dfd)
        try:
            _single(fd, name)
            try_lock, unlock = _lock_calls()
            deadline = time.monotonic() + timeout
            while not try_lock(fd):
                if time.monotonic() >= deadline:
                    raise TimeoutError(errno.ETIMEDOUT, f"the lock was not given within {timeout:g} seconds", name)
                time.sleep(_LOCK_POLL)
            try:
                yield
            finally:
                unlock(fd)
        finally:
            os.close(fd)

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
            os.close(dfd)

    def listdir(self, rel=".", *, limit: int | None = None, meter=None) -> list[Entry]:
        """The entries of the directory `rel`, sorted by name (see PackRoot.listdir); none when it is not there."""
        self._live()
        parts = _plain_parts(rel)
        if not self.exists(rel) and parts:
            return []
        return super().listdir(rel, limit=limit, meter=meter)

    # ------------------------------------------------------------------ the one path handed out

    def sqlite_path(self, rel) -> str:
        """The path of the database file `rel` for SQLite, which opens by path (see the module docstring): its
        directories are walked from the descriptor (made when missing), the file is checked to be a regular file (made,
        empty and 0600, when missing) and the path's directory must still be the one walked to. Raises OSError."""
        self._live()
        parts = _plain_parts(rel)
        if not parts:
            raise OSError(errno.EINVAL, "a file name is needed")
        name = parts[-1]
        directory = self.path.joinpath(*parts[:-1])
        if self.handle is not None:
            return self._windows_sqlite_path(parts, directory)
        if self.fd is None:
            target = self._fallback_dirs(parts[:-1], True) / name
            self._make_regular_fallback(target, name)
            return str(target)
        dfd = self._dir(parts[:-1], True)
        try:
            kind = self._entry(dfd, name)
            if kind is None:
                try:
                    os.close(os.open(name, _CREATE, FILE_MODE, dir_fd=dfd))
                except FileExistsError:
                    pass
                kind = self._entry(dfd, name)
            if kind != "file":
                raise _refused(kind, name)
            pinned = os.fstat(dfd)
            entry = os.stat(name, dir_fd=dfd, follow_symlinks=False)
            try:
                named = os.stat(directory)
                at_path = os.lstat(directory / name)
            except OSError:
                named = at_path = None
            if (named is None or (named.st_dev, named.st_ino) != (pinned.st_dev, pinned.st_ino)
                    or (at_path.st_dev, at_path.st_ino) != (entry.st_dev, entry.st_ino)):
                raise OSError(errno.ESTALE, "the save directory was moved or replaced while it was in use", name)
            return str(directory / name)
        finally:
            os.close(dfd)

    def _windows_sqlite_path(self, parts: tuple[str, ...], directory: Path) -> str:
        """`sqlite_path` on the windows backend: the same checks, by identity (volume serial number and file ID)."""
        name = parts[-1]
        with self._handle(parts[:-1], True) as walked:
            kind = _windows.entry_kind(walked, name)
            if kind is None:
                try:
                    _windows.create_file(walked, name, private=True).close()
                except FileExistsError:
                    pass
                kind = _windows.entry_kind(walked, name)
            if kind != "file":
                raise _refused(kind, name)
            pinned, file = _windows.identity(walked), _windows.entry_identity(walked, name)
            if (_windows.path_identity(directory, follow=True) != pinned
                    or _windows.path_identity(directory / name) != file):
                raise OSError(errno.ESTALE, "the save directory was moved or replaced while it was in use", name)
            return str(directory / name)

    @staticmethod
    def _make_regular_fallback(target: Path, name: str) -> None:
        try:
            kind = _kind_of(os.lstat(target))
        except FileNotFoundError:
            try:
                os.close(os.open(target, _CREATE, FILE_MODE))
            except FileExistsError:
                pass
            kind = _kind_of(os.lstat(target))
        if kind != "file":
            raise _refused(kind, name)

    def __repr__(self) -> str:
        state = "closed" if self.closed else "open" if self.fd is not None or self.handle is not None else "no descriptor"
        return f"SaveRoot({str(self.path)!r}, backend={self.backend!r}, {state})"
