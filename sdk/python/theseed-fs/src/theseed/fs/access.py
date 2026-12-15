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

import errno
import hashlib
import os
import stat
from pathlib import Path
from typing import NamedTuple

from theseed.core.limits import Meter, ValidationLimits

from . import _posix, _windows
from ._posix import _kind, open_beneath, stat_kind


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
    """The components of `path` below the path `root` (OSError EXDEV when it is not below it)."""
    base = Path(root)
    if path != base and base not in path.parents:
        raise OSError(errno.EXDEV, "outside the pack root")
    return path.relative_to(base).parts


def _plain_parts(rel) -> tuple[str, ...]:
    """The components of `rel`: a `/`-separated path below a root (`.` or "" is the root itself) or a sequence of names.
    Every component is a plain name: `..`, `.`, an empty one or one holding a separator is refused (OSError EINVAL)."""
    if isinstance(rel, (list, tuple)):
        parts = tuple(rel)
    else:
        text = os.fspath(rel)
        parts = () if text in ("", ".") else tuple(text.split("/"))
    if any(not isinstance(p, str) or p in ("", ".", "..") or os.sep in p or "/" in p for p in parts):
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
    the SHA-256 of every file read through it from then on (`reads`): what a save's pack lock is made of.
    """

    def __init__(self, path: Path, given: Path, fd: int | None, backend: str, handle=None):
        self.path, self.given, self.fd, self.backend = path, given, fd, backend
        self.handle = handle                       # the windows backend's pinned directory handle
        self.reads: dict[str, str] | None = None
        self.closed = False                        # once closed, every operation raises (never a look by path)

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
        a directory that can be opened."""
        raw = Path(os.fspath(path))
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
        (OSError EXDEV)."""
        if path == self.path:
            return ()
        if self.path not in path.parents:
            raise OSError(errno.EXDEV, "outside the pack root")
        return path.relative_to(self.path).parts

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


def _live(root) -> None:
    """ValueError when `root` is a PackRoot that was closed (a root given as a path is opened for each call)."""
    if isinstance(root, PackRoot):
        root._live()


def _pinned(root) -> bool:
    return isinstance(root, PackRoot) and (root.fd is not None or root.handle is not None)


def _descriptors(root) -> bool:
    """Whether a walk below `root` goes from a descriptor: a pinned PackRoot's own, or, for a root given as a path, one
    opened for the call where the platform has descriptor-relative calls."""
    if isinstance(root, PackRoot):
        return root.fd is not None
    return root is not None and _posix.HAVE_DIR_FD


def _base(root) -> Path:
    return root.path if isinstance(root, PackRoot) else Path(root)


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
            return "dir" if os.fstat(root.fd).st_nlink > 0 else None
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
    or "other" (see `_kind`). Where the platform has descriptor-relative calls the directory is opened by
    `open_beneath` and listed through that descriptor, so no link on the way is followed; elsewhere it is listed by path.
    Every entry is charged to `meter` before it is looked at, and the listing is lazy: a directory of millions of
    entries stops at the budget (BudgetSpent) without ever being read into memory. On the windows backend the directory
    is listed through a handle of its own, reached the same way. The fallback looks at every component first
    (`_fallback_kind`: a link on the way is refused), then lists by path. Raises OSError (ValueError for a closed root)."""
    _live(root)
    if _pinned(root) and root.handle is not None:
        return _windows.scan(root.handle, parts, meter)
    if _windows_path(root):
        with _windows.open_root(_base(root)) as handle:
            return _windows.scan(handle, parts, meter)
    fd = None
    descriptors = _descriptors(root)
    if descriptors and os.scandir in os.supports_fd:
        fd = open_beneath(root, parts, directory=True)
    elif not descriptors and parts and _fallback_kind(_base(root), tuple(parts)) != "dir":
        raise NotADirectoryError(errno.ENOTDIR, "not a directory", str(_base(root).joinpath(*parts)))
    found = []
    try:
        with os.scandir(fd if fd is not None else _base(root).joinpath(*parts)) as entries:
            for entry in entries:
                if meter is not None:
                    meter.entry()
                found.append((entry.name, _kind(entry)))
    finally:
        if fd is not None:
            os.close(fd)
    found.sort()
    return found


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


def read_limited(path: Path, limit: int, root=None) -> bytes:
    """At most `limit + 1` bytes of the file at `path`: one more than the caller accepts, so a file that is too large is
    recognised without reading the rest of it. With `root` (the trusted pack root, which `path` must lie below) the file
    is opened by `open_beneath`: containment is enforced by the open itself, not by an earlier look at the path, so a
    file or directory replaced after that look cannot redirect the read outside the pack; a PackRoot's walk starts from
    its pinned descriptor. Where the platform has no such calls (not HAVE_DIR_FD, the fallback backend) the read is a
    plain open and the caller's checks are all there is. On the windows backend the file is opened relative to the handle
    of its directory, reached from the root's handle (see `theseed.fs._windows`). Raises OSError (ValueError for a
    closed root)."""
    _live(root)
    if _pinned(root) and root.handle is not None:
        data = _windows.read(root.handle, root.parts(path), limit)
    elif _windows_path(root):
        if Path(root) not in path.parents:
            raise OSError(errno.EXDEV, "outside the pack root")
        with _windows.open_root(root) as handle:
            data = _windows.read(handle, _below(path, root), limit)
    else:
        if _pinned(root):
            f = os.fdopen(open_beneath(root, root.parts(path)), "rb")
        elif root is not None and not isinstance(root, PackRoot) and _posix.HAVE_DIR_FD:
            if root not in path.parents:
                raise OSError(errno.EXDEV, "outside the pack root")
            f = os.fdopen(open_beneath(root, path.relative_to(root).parts), "rb")
        else:
            f = open(path, "rb")
        with f:
            data = f.read(limit + 1)
    if isinstance(root, PackRoot) and root.reads is not None and len(data) <= limit:
        root.reads["/".join(root.parts(path))] = "sha256:" + hashlib.sha256(data).hexdigest()
    return data


def read_named(path, *, limit: int) -> bytes:
    """The bytes of the regular file at `path`, a file the user named (on the command line, like a pack root: its
    owner's word, so a link in the path is followed), at most `limit` of them: OSError EFBIG when it is larger, of which
    no more than `limit + 1` bytes are read. A directory, a FIFO, a device or a socket is refused (OSError EINVAL)
    without waiting on it: the open does not block, and the file is checked with fstat before a byte is read."""
    flags = os.O_RDONLY | getattr(os, "O_NONBLOCK", 0) | getattr(os, "O_CLOEXEC", 0) | getattr(os, "O_BINARY", 0)
    fd = os.open(os.fspath(path), flags)
    chunks, size = [], 0
    try:
        if not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file", os.fspath(path))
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
