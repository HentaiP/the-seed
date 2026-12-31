"""Reading, listing and looking below a trusted root.

`PackRoot` opens the root once and keeps the descriptor: every later read, listing or look below it walks down from that
descriptor one component at a time with O_NOFOLLOW (the `posix` backend), so neither a link planted below the root nor a
swap of the root or of one of its ancestors after it was opened can redirect anything. On Windows the root is held as a
handle and everything below it is opened relative to the handle of the directory before, reparse points refused (the
`windows` backend, `theseed.fs._windows`): the same guarantee. Where the platform has neither, the same operations are
made by path (the `fallback` backend): every component on the way is looked at with lstat first (a link or anything but
a directory there is refused, as the descriptor walks refuse it), then the entry is opened or listed by name. Each look
and its act are two steps, with the race between them that no path-based reader can close; `backend_name()` says which
backend serves this platform. A root that was closed refuses every operation (ValueError): it never falls back to its
path.

The functions below take the root either as a PackRoot or, as the loader's older callers do, as a path that is opened
for the one call.
"""

from __future__ import annotations

import contextlib
import errno
import hashlib
import os
import stat
import sys
from pathlib import Path
from typing import NamedTuple

from theseed.core.limits import Meter, ValidationLimits

from . import _posix, _windows
from ._posix import NOCTTY, _kind, check_spelling, open_beneath, stat_kind, unspellable


class Entry(NamedTuple):
    """One entry of a directory listing: its name, and its kind as lstat sees it ("dir", "file", "link" or "other")."""

    name: str
    kind: str


def backend_name() -> str:
    """The backend that serves this platform: "posix" where descriptor-relative calls exist, "windows" on Windows
    (containment is enforced by every open in both), else "fallback" (paths are checked and then opened by name)."""
    if _posix.HAVE_DIR_FD:
        return "posix"
    if _windows.available():
        return _windows.NAME
    return "fallback"


def _windows_path(root) -> bool:
    """Whether `root` is a path (not a PackRoot) that the windows backend opens for the one call."""
    return root is not None and not isinstance(root, PackRoot) and backend_name() == _windows.NAME


def _below(path: Path, root) -> tuple[str, ...]:
    """The components of `path` below the path `root`: OSError EXDEV when it is not below it, EINVAL when one of them is
    not a plain name (`..` included: `root/x/../..` is not below `root`, however it is spelled)."""
    base = Path(root)
    if path != base and base not in path.parents:
        raise OSError(errno.EXDEV, "outside the pack root")
    return _plain_parts(path.relative_to(base).parts)


def _plain_parts(rel) -> tuple[str, ...]:
    """The components of `rel`: a `/`-separated path below a root (`.` or "" is the root itself) or a sequence of names.
    Every component is a plain name: `..`, `.`, an empty one, one holding a separator and one no file can have here (it
    holds NUL or a lone surrogate the file system encoding cannot encode, `_posix.unspellable`: os.open would raise
    ValueError for it, which no `except OSError` catches) are refused (OSError EINVAL), before anything is opened."""
    if isinstance(rel, (list, tuple)):
        parts = tuple(rel)
    else:
        text = os.fspath(rel)
        if not isinstance(text, str):
            raise OSError(errno.EINVAL, "not a plain path below the root")
        parts = () if text in ("", ".") else tuple(text.split("/"))
    if any(not isinstance(p, str) or p in ("", ".", "..") or os.sep in p or "/" in p or unspellable(p) for p in parts):
        raise OSError(errno.EINVAL, "not a plain path below the root")
    return parts


class PackRoot:
    """A trusted directory, opened once; everything below it is reached from it.

    `PackRoot.open(path)` resolves `path` once (it is its owner's trust declaration, links included) and, with the posix
    backend, keeps a descriptor of the directory: every read, listing and look below it walks down from that descriptor
    with O_NOFOLLOW per component, so renaming or replacing the root, an ancestor of it or a directory on the way after
    it was opened cannot send anything elsewhere. `path` is where the root was when it was opened (for messages and
    labels); `given` is that path as it was spelled, before links were resolved. Close it when done (it is a context
    manager); one that is never closed gives its descriptor back when it is collected. `record_reads()` makes it keep
    the SHA-256 of every file read through it from then on (`reads`): what a save's pack lock is made of. `identity()`
    is what the directory it holds is (device and inode), read from what it holds, never looked up by its name again.
    """

    def __init__(self, path: Path, given: Path, fd: int | None, backend: str, handle=None):
        self.path, self.given, self.fd, self.backend = path, given, fd, backend
        self.handle = handle                       # the windows backend's pinned directory handle
        self.reads: dict[str, str] | None = None
        self.closed = False                        # once closed, every operation raises (never a look by path)
        # The fallback holds nothing open: what the directory was when it was opened is all it can be known by later.
        self._opened_as = _directory_identity(path) if fd is None and handle is None else None

    def identity(self) -> tuple | None:
        """(device, inode) of the directory this root holds, as os.stat reports them for a path: from its descriptor
        (posix) or its handle (windows), or on the fallback, which holds nothing, the identity it had when it was
        opened; never what its path names now. None when it is no directory (any more). ValueError once it is closed:
        its descriptor is gone, and the directory its path names is no stand-in for it."""
        self._live()
        if self.fd is not None:
            info = os.fstat(self.fd)
        elif self.handle is not None:
            info = _windows.fstat(self.handle)
        else:
            return self._opened_as
        return (info.st_dev, info.st_ino) if stat.S_ISDIR(info.st_mode) else None

    def _live(self) -> None:
        """Raise ValueError when this root was closed: its descriptor is gone, and a path is no stand-in for it."""
        if self.closed:
            raise ValueError("operation on a closed root")

    def record_reads(self) -> dict[str, str]:
        """From now on, every file read whole through this root is kept in `reads` (its `/`-separated path below the root
        -> "sha256:<hex>" of the bytes read), which is returned."""
        if self.reads is None:
            self.reads = {}
        return self.reads

    @classmethod
    def open(cls, path) -> "PackRoot":
        """Open the directory `path` (relative to the working directory unless absolute). Raises OSError when it is not
        a directory that can be opened (EINVAL for a path no file can have, `_posix.unspellable`)."""
        raw = Path(check_spelling(os.fspath(path)))
        given = single_root(raw if raw.is_absolute() else Path(os.getcwd()) / raw)
        real = Path(os.path.realpath(given))
        backend = backend_name()
        if backend == "posix":
            return cls(real, given, _posix.open_root(real), backend)
        if backend == _windows.NAME:
            return cls(real, given, None, backend, _windows.open_root(real))
        if not os.path.isdir(real):
            raise NotADirectoryError(errno.ENOTDIR, "not a directory", str(real))
        return cls(real, given, None, backend)

    def sub(self, rel) -> "PackRoot":
        """The directory `rel` below this root as a PackRoot of its own, reached from this one (no link on the way is
        followed, nothing is resolved by name) and pinned from then on. Raises OSError."""
        self._live()
        parts = _plain_parts(rel)
        if self.fd is not None:
            fd = open_beneath(self, parts, directory=True)
            return PackRoot(self.path.joinpath(*parts), self.given.joinpath(*parts), fd, self.backend)
        if self.handle is not None:
            handle = _windows.walk(self.handle, parts)
            return PackRoot(self.path.joinpath(*parts), self.given.joinpath(*parts), None, self.backend, handle)
        if kind_beneath(self, parts) != "dir":
            raise NotADirectoryError(errno.ENOTDIR, "not a directory", str(self.path.joinpath(*parts)))
        return PackRoot(self.path.joinpath(*parts), self.given.joinpath(*parts), None, self.backend)

    def parts(self, path: Path) -> tuple[str, ...]:
        """The components of `path` below this root (none for the root itself). A path that is not below it is refused
        (OSError EXDEV), and so is one whose components are not all plain names (EINVAL: `..` would climb out)."""
        if path == self.path:
            return ()
        if self.path not in path.parents:
            raise OSError(errno.EXDEV, "outside the pack root")
        return _plain_parts(path.relative_to(self.path).parts)

    def read_bytes(self, rel, *, limit: int) -> bytes:
        """The bytes of the regular file `rel`, at most `limit` of them. A link, a directory or a special file is refused,
        and so is a file larger than `limit` (OSError EFBIG), of which no more than `limit + 1` bytes are read."""
        self._live()
        parts = _plain_parts(rel)
        if not _pinned(self) and kind_beneath(self, parts) != "file":         # the fallback checks, then opens
            raise OSError(errno.EINVAL, "not a regular file")
        data = read_limited(self.path.joinpath(*parts), limit, self)
        if len(data) > limit:
            raise OSError(errno.EFBIG, f"larger than {limit} bytes")
        return data

    @contextlib.contextmanager
    def opened_alone(self, rel):
        """The regular file `rel`, open to be read (a binary file, closed after the block), when it has no other name: for
        whoever reads a part of it, or shows it to somebody who may not see what the other name is of. Reached and checked
        as `read_bytes` does, and what is asked of it (`os.fstat`) is asked of the open file. OSError EMLINK for one with
        other names (hard links)."""
        self._live()
        parts = _plain_parts(rel)
        if self.fd is not None:
            fd = open_beneath(self, parts)
        elif self.handle is not None:
            fd = _windows.as_fd(_windows.open_file(self.handle, parts), os.O_RDONLY)
        else:
            if kind_beneath(self, parts) not in (None, "file"):
                raise OSError(errno.EINVAL, "not a regular file")
            fd = _open_regular(self.path.joinpath(*parts))
        try:
            if os.fstat(fd).st_nlink > 1:
                raise OSError(errno.EMLINK, "it has other names (hard links)", parts[-1])
            with os.fdopen(fd, "rb", closefd=False) as f:
                yield f
        finally:
            os.close(fd)

    def listdir(self, rel=".", *, limit: int | None = None, meter: Meter | None = None) -> list[Entry]:
        """The entries of the directory `rel`, sorted by name. Each is charged to `meter` (or, with `limit`, to a budget of
        that many entries) before it is looked at: BudgetSpent ends a listing that is larger."""
        self._live()
        if meter is None and limit is not None:
            meter = Meter(ValidationLimits(max_entries=limit))
        return [Entry(name, kind) for name, kind in scan_beneath(self, _plain_parts(rel), meter)]

    def exists(self, rel) -> bool:
        """Whether something (a link included) is at `rel`."""
        self._live()
        return lexists_beneath(self, _plain_parts(rel))

    def kind(self, rel) -> str | None:
        """"dir", "file", "link" or "other" for the entry at `rel` as lstat sees it, None when there is none."""
        self._live()
        try:
            return kind_beneath(self, _plain_parts(rel))
        except OSError:
            return None

    def look(self, rel) -> str | None:
        """`kind`, for whoever goes on as if nothing were there when this says None: only what is not there (or below a
        directory that is not there) is None, and what cannot be looked at raises OSError."""
        self._live()
        try:
            return kind_beneath(self, _plain_parts(rel))
        except FileNotFoundError:
            return None

    def is_dir(self, rel=".") -> bool:
        """Whether `rel` is a directory itself, reached without following a link: a link is never one, whatever it
        points to (`is_dir_beneath`)."""
        self._live()
        return is_dir_beneath(self, _plain_parts(rel))

    def close(self) -> None:
        """Give the descriptor (or handle) back. From then on every operation raises ValueError; closing again does
        nothing."""
        self.closed = True
        fd, self.fd = self.fd, None
        handle, self.handle = getattr(self, "handle", None), None
        if handle is not None:
            handle.close()
        if fd is not None:
            os.close(fd)

    def __enter__(self) -> "PackRoot":
        return self

    def __exit__(self, *exc) -> None:
        self.close()

    def __del__(self):
        fd = getattr(self, "fd", None)
        if fd is not None:
            try:
                os.close(fd)
            except (OSError, TypeError):      # TypeError: `os` is already gone at interpreter shutdown
                pass

    def __repr__(self) -> str:
        return f"PackRoot({str(self.path)!r}, backend={self.backend!r}, {_state(self)})"


def _state(root: "PackRoot") -> str:
    return "closed" if root.closed else "open" if _pinned(root) else "no descriptor"


def removed_directory(fd: int) -> bool:
    """Whether the directory open as `fd` has been removed. Linux drops a removed directory's link count to 0; macOS
    keeps a count on it, so there the path the descriptor has now (F_GETPATH) must still name this very directory. A
    descriptor whose path cannot be had, or names something else, counts as removed: it is refused, never served."""
    info = os.fstat(fd)
    if info.st_nlink == 0:
        return True
    if sys.platform != "darwin":
        return False
    try:
        import fcntl
        raw = fcntl.fcntl(fd, fcntl.F_GETPATH, b"\0" * 1024)
        now = os.lstat(os.fsdecode(raw.split(b"\0", 1)[0]))
    except (ImportError, AttributeError, OSError, ValueError):
        return True
    return (now.st_dev, now.st_ino) != (info.st_dev, info.st_ino) or not stat.S_ISDIR(now.st_mode)


def _live(root) -> None:
    """ValueError when `root` is a PackRoot that was closed (a root given as a path is opened for each call)."""
    if isinstance(root, PackRoot):
        root._live()


def _pinned(root) -> bool:
    """Whether `root` holds its directory open. One that holds nothing was opened by path alone, or closed since it was asked:
    ValueError then, for its path is no stand-in."""
    if not isinstance(root, PackRoot):
        return False
    if root.fd is not None or root.handle is not None:
        return True
    root._live()
    return False


def _descriptors(root) -> bool:
    """Whether a walk below `root` goes from a descriptor: a pinned PackRoot's own, or, for a root given as a path, one
    opened for the call where the platform has descriptor-relative calls."""
    if isinstance(root, PackRoot):
        return root.fd is not None
    return root is not None and _posix.HAVE_DIR_FD


def _base(root) -> Path:
    """The path of `root`: a PackRoot's, or the root given as a path (OSError EINVAL when no file can have it)."""
    return root.path if isinstance(root, PackRoot) else Path(check_spelling(root))


def kind_beneath(root, parts) -> str | None:
    """"dir", "file", "link" or "other" for the entry `root/parts...` as lstat sees it, None when there is none. Below a
    pinned root (or a root given as a path, opened for the call, where the platform has descriptor-relative calls) the
    directories on the way are walked from its descriptor without following a link (one that is a link or not a
    directory raises OSError) and the entry is looked at relative to its parent's descriptor; the root itself, once
    removed, is no directory any more. Elsewhere (the fallback) every directory on the way is looked at with lstat and
    must be one (a link there raises OSError ELOOP, anything else ENOTDIR), then the entry itself."""
    _live(root)
    parts = _plain_parts(parts)
    if _pinned(root) and root.handle is not None:
        return _windows.kind(root.handle, parts)
    if _windows_path(root):
        with _windows.open_root(_base(root)) as handle:
            return _windows.kind(handle, parts)
    if _descriptors(root) and (parts or _pinned(root)):
        if not parts:
            return None if removed_directory(root.fd) else "dir"
        parent = open_beneath(root, parts[:-1], directory=True)
        try:
            info = os.stat(parts[-1], dir_fd=parent, follow_symlinks=False)
        except FileNotFoundError:
            return None
        finally:
            os.close(parent)
        return stat_kind(info)
    return _fallback_kind(_base(root), parts)


def _fallback_kind(base: Path, parts: tuple[str, ...]) -> str | None:
    """The fallback's look at `base/parts...`: every directory on the way by lstat, none of them a link (OSError ELOOP)
    or anything but a directory (ENOTDIR), then the entry itself as lstat sees it (None when there is none). By path,
    so racy: something swapped in after a component was looked at is not seen."""
    here = base
    for part in parts[:-1]:
        here = here / part
        kind = stat_kind(os.lstat(here))
        if kind == "link":
            raise OSError(errno.ELOOP, "a link on the way is not followed", str(here))
        if kind != "dir":
            raise NotADirectoryError(errno.ENOTDIR, os.strerror(errno.ENOTDIR), str(here))
    try:
        return stat_kind(os.lstat(here.joinpath(*parts[-1:])))
    except FileNotFoundError:
        return None


def lexists_beneath(root, parts) -> bool:
    """Whether there is an entry at `root/parts...` (a link included); False when it cannot be looked at."""
    _live(root)
    try:
        return kind_beneath(root, parts) is not None
    except OSError:
        return False


def is_link_beneath(root, parts) -> bool:
    """Whether the entry at `root/parts...` is a symlink; False when it cannot be looked at."""
    _live(root)
    try:
        return kind_beneath(root, parts) == "link"
    except OSError:
        return False


def is_dir_beneath(root, parts) -> bool:
    """Whether `root/parts...` is a directory itself. It is the look a read makes (`kind_beneath`): the directories on the
    way are walked without following a link and the entry is looked at as itself, so a link, at the end or on the way, is
    never a directory and is never resolved: where it points (outside the root, a network location behind a reparse
    point, nowhere) cannot be reached by asking, nor change the answer."""
    _live(root)
    parts = _plain_parts(parts)
    try:
        return kind_beneath(root, parts) == "dir"
    except OSError:
        return False


def _inside(path: Path, root) -> bool:
    try:
        path.resolve().relative_to(_base(root).resolve())
        return True
    except ValueError:
        return False


def safe_file(path: Path, root) -> bool:
    """A regular file below `root`, reached without a link on the way, itself no link: the look `kind_beneath` makes
    (through the root's descriptor or handle where there is one, component by component with lstat elsewhere), so it is
    the same tree the read will see."""
    _live(root)
    try:
        return kind_beneath(root, root.parts(path) if isinstance(root, PackRoot) else _below(path, root)) == "file"
    except OSError as e:
        if e.errno in (errno.ENOENT, errno.ENOTDIR, errno.ELOOP, errno.EXDEV, errno.EINVAL):
            return False
        raise


def scan_beneath(root, parts, meter: "Meter | None" = None) -> list[tuple[str, str]]:
    """(name, kind) of every entry of the directory `root/parts[0]/...`, sorted by name; kind is "dir", "file", "link"
    or "other" (see `_kind`). Every component is a plain name (`_plain_parts`: OSError EINVAL otherwise). Where the
    platform has descriptor-relative calls the directory is opened by `open_beneath` and listed through that descriptor,
    so no link on the way is followed; where it can open below a descriptor but not list one, the directory the walk
    opened is listed by its path and must be that very directory before and after (OSError otherwise). Every entry is
    charged to `meter` before it is looked at, and the listing is lazy: a directory of millions of entries stops at the
    budget (BudgetSpent) without ever being read into memory. On the windows backend the directory is listed through a
    handle of its own, reached the same way. The fallback looks at every component first (`_fallback_kind`: a link on
    the way is refused), then lists by path, held to the directory it looked at in the same way.

    A scan lists exactly the directory whose identity was verified, or raises: without a descriptor it needs a valid
    identity (device and inode) of the directory, before the listing and again after it. A directory that is gone, is
    a link or cannot be looked at has none, and is an OSError, never a listing of the process working directory.
    Raises OSError (ValueError for a closed root)."""
    return _scan_beneath(root, parts, meter, sorted)


def _scan_beneath(root, parts, meter, collect):
    """Collect a result while the checked directory is open; never return its iterator."""
    _live(root)
    parts = _plain_parts(parts)
    if _pinned(root) and root.handle is not None:
        return _windows.scan(root.handle, parts, meter, collect)
    if _windows_path(root):
        with _windows.open_root(_base(root)) as handle:
            return _windows.scan(handle, parts, meter, collect)
    path = _base(root).joinpath(*parts)
    fd = held = None
    try:
        if _descriptors(root):
            fd = open_beneath(root, parts, directory=True)       # the walk itself is the containment
            if os.scandir not in os.supports_fd:                 # listed by path, held to what the walk opened
                info = os.fstat(fd)
                held = (info.st_dev, info.st_ino)
        else:
            kind = _fallback_kind(_base(root), parts)           # the root itself is looked at too
            if kind != "dir":
                raise OSError(errno.ELOOP if kind == "link" else errno.ENOTDIR,
                              "a link on the way is not followed" if kind == "link" else "not a directory",
                              str(path))
            held = _directory_identity(path)
            if held is None:                                     # gone, a link or inaccessible: nothing is listed
                raise OSError(errno.ENOTDIR, "not a directory", str(path))
        if held is not None and _directory_identity(path) != held:
            raise OSError(errno.EXDEV, "the directory changed before it was listed", str(path))
        if held is None:
            if fd is None:                                       # no descriptor either: never `os.scandir(None)`, the cwd
                raise OSError(errno.EBADF, "the directory cannot be listed")
            listing = fd
        else:
            listing = path
        def rows(entries):
            for entry in entries:
                if meter is not None:
                    meter.entry()
                yield entry.name, _kind(entry)

        with os.scandir(listing) as entries:
            found = collect(rows(entries))
        if held is not None and _directory_identity(path) != held:
            raise OSError(errno.EXDEV, "the directory changed while it was listed", str(path))
    finally:
        if fd is not None:
            os.close(fd)
    return found


def _directory_identity(path: Path) -> tuple | None:
    """(device, inode) of the directory `path` names as itself (lstat: a link there is no directory), or None."""
    try:
        info = os.lstat(path)
    except OSError:
        return None
    return (info.st_dev, info.st_ino) if stat_kind(info) == "dir" else None


def _link_below(path: Path, root) -> bool:
    """Whether `path` or a directory between it and `root` is a symlink. The kernel says ELOOP for a link as the
    last component and ENOTDIR for one above it: a failed open asks this to say what it was."""
    if _pinned(root) or _windows_path(root):
        try:
            parts = root.parts(path) if _pinned(root) else _below(path, root)
        except OSError:
            return False
        for depth in range(1, len(parts) + 1):
            try:
                kind = kind_beneath(root, parts[:depth])
            except OSError:
                return False
            if kind == "link":
                return True
            if kind != "dir":
                return False
        return False
    base = _base(root)
    try:
        return any(p.is_symlink() for p in (path, *path.parents) if base in p.parents)
    except OSError:
        return False


def read_limited(path: Path, limit: int, root=None, *, record: bool = True) -> bytes:
    """At most `limit + 1` bytes of the file at `path`: one more than the caller accepts, so a file that is too large is
    recognised without reading the rest of it. With `root` (the trusted pack root, a PackRoot or a path) `path` must lie
    plainly below it, every component a plain name (OSError EXDEV or EINVAL before anything is opened, whatever the
    backend), and the file is opened by `open_beneath`: containment is enforced by the open itself, not by an earlier look
    at the path, so a file or directory replaced after that look cannot redirect the read outside the pack; a PackRoot's
    walk starts from its pinned descriptor. On the windows backend the file is opened relative to the handle of its
    directory, reached from the root's handle (see `theseed.fs._windows`). Where the platform has neither (the fallback)
    every component is looked at with lstat first (`_fallback_kind`: a link on the way or at the end, or anything but a
    regular file at the end, is refused) and the file is then opened by path, without following a link where the
    platform can say so, and checked with fstat: the race between the look and the open remains. Without `root` it is
    the caller's own file, read the same bounded way (a regular file only, never waiting on a FIFO). `record` False: a look
    at a file that may be nobody's here, which is not among the `reads` of the root. Raises OSError
    (ValueError for a closed root)."""
    _live(root)
    if root is None:
        return _read_regular(path, limit)
    parts = root.parts(path) if isinstance(root, PackRoot) else _below(path, root)
    if _pinned(root) and root.handle is not None:
        data = _windows.read(root.handle, parts, limit)
    elif _windows_path(root):
        with _windows.open_root(root) as handle:
            data = _windows.read(handle, parts, limit)
    elif _descriptors(root):
        data = _read_open(open_beneath(root, parts), limit)
    else:
        kind = _fallback_kind(_base(root), parts)
        if kind != "file":
            raise OSError(errno.ELOOP if kind == "link" else errno.ENOENT if kind is None else errno.EINVAL,
                          "not a regular file below the root", str(path))
        data = _read_regular(_base(root).joinpath(*parts), limit)
    if record and isinstance(root, PackRoot) and root.reads is not None and len(data) <= limit:
        root.reads["/".join(parts)] = "sha256:" + hashlib.sha256(data).hexdigest()
    return data


def _read_open(fd: int, limit: int) -> bytes:
    """At most `limit + 1` bytes of the file open as `fd`, which is closed here, exactly once, however the read ends:
    the file object never owns the descriptor (one that failed half-way would close it, and a second close could hit
    a number another file has by then, or raise in place of the exception that ended the read)."""
    try:
        with os.fdopen(fd, "rb", closefd=False) as f:
            return f.read(limit + 1)
    finally:
        os.close(fd)


def _read_regular(path, limit: int) -> bytes:
    """At most `limit + 1` bytes of the regular file at `path` (`_open_regular`)."""
    return _read_open(_open_regular(path), limit)


def _open_regular(path) -> int:
    """A descriptor of the regular file at `path`, opened without blocking (a FIFO swapped in does not hold
    the read), never as a controlling terminal, without following a link at the end where the platform can say so, and
    checked with fstat before a byte is read (OSError EINVAL for anything but a regular file; the descriptor is given
    back either way)."""
    flags = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_CLOEXEC", 0)
             | getattr(os, "O_BINARY", 0) | NOCTTY)
    fd = os.open(check_spelling(os.fspath(path)), flags)
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
    except BaseException:
        os.close(fd)
        raise
    return fd


class SharedWrite(PermissionError):
    """What `read_named(..., unshared_write=True)` raises for a file another user may change: owned by someone other than
    this user or root, or writable by its group or by others (POSIX). Its strerror says which."""


def _shared_write(info: os.stat_result) -> str | None:
    if os.name != "posix":
        return None
    if info.st_uid not in (os.geteuid(), 0):
        return f"it is owned by another user (uid {info.st_uid})"
    if info.st_mode & 0o022:
        return f"its group or others may write to it (mode {stat.S_IMODE(info.st_mode):04o})"
    return None


def discard_output(stream) -> bool:
    """Point the descriptor under `stream` (standard output, say) at the null device, so that what the stream still
    holds is written nowhere: for an output whose reader is gone (a closed pipe), whose pending bytes would otherwise
    fail again when the interpreter flushes it on exit. True when done; False when `stream` has no descriptor (a
    stand-in such as io.StringIO) or the null device cannot be opened, and nothing is changed then."""
    try:
        target = stream.fileno()
    except (AttributeError, OSError, ValueError):
        return False
    try:
        null = os.open(os.devnull, os.O_WRONLY | getattr(os, "O_CLOEXEC", 0))
    except OSError:
        return False
    try:
        os.dup2(null, target)
    except OSError:
        return False
    finally:
        os.close(null)
    return True


def read_named(path, *, limit: int, unshared_write: bool = False) -> bytes:
    """The bytes of the regular file at `path`, a file the user named (on the command line, like a pack root: its
    owner's word, so a link in the path is followed), at most `limit` of them: OSError EFBIG when it is larger, of which
    no more than `limit + 1` bytes are read. A directory, a FIFO, a device or a socket is refused (OSError EINVAL)
    without waiting on it: the open does not block (nor makes a terminal the controlling one), and the file is checked
    with fstat before a byte is read. So is a path no file can have (`_posix.unspellable`), before anything is
    opened. With `unshared_write` the opened file must also be one no other user may change (POSIX: owned by this user
    or root, no write permission for group or others), or SharedWrite: a file that decides what is trusted (a trust
    list)."""
    flags = (os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
             | NOCTTY)
    fd = os.open(check_spelling(os.fspath(path)), flags)
    chunks, size = [], 0
    try:
        info = os.fstat(fd)
        if not stat.S_ISREG(info.st_mode):
            raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
        problem = _shared_write(info) if unshared_write else None
        if problem:
            raise SharedWrite(errno.EACCES, problem, os.fspath(path))
        while size <= limit:
            chunk = os.read(fd, min(1 << 20, limit + 1 - size))
            if not chunk:
                break
            chunks.append(chunk)
            size += len(chunk)
    finally:
        os.close(fd)
    if size > limit:
        raise OSError(errno.EFBIG, f"larger than {limit} bytes", os.fspath(path))
    return b"".join(chunks)


def single_root(path: Path) -> Path:
    """`path` with a leading `//` spelled `/`. POSIX leaves exactly two leading slashes implementation-defined and pathlib
    keeps them, but on Linux `//x` and `/x` are one place: a comparison of path components must not tell them apart."""
    return Path(os.sep, *path.parts[1:]) if path.anchor == os.sep * 2 else path
