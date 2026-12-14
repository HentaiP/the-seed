"""Reading and listing below a trusted root, and the looks at a path that come before an open.

The reads and listings go through `_posix` where the platform has descriptor-relative calls (containment is then
enforced by the open itself) and by path elsewhere; the path checks give a refusal its message.
"""

from __future__ import annotations

import errno
import os
from pathlib import Path

from theseed.core.limits import Meter

from . import _posix
from ._posix import _kind, open_beneath


def _inside(path: Path, root: Path) -> bool:
    try:
        path.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def safe_file(path: Path, root: Path) -> bool:
    """Regular, non-symlink file whose resolved path stays inside `root`."""
    return path.is_file() and not path.is_symlink() and _inside(path, root)


def scan_beneath(root, parts, meter: "Meter | None" = None) -> list[tuple[str, str]]:
    """(name, kind) of every entry of the directory `root/parts[0]/...`, sorted by name; kind is "dir", "file", "link"
    or "other" (see `_kind`). Where the platform has descriptor-relative calls the directory is opened by
    `open_beneath` and listed through that descriptor, so no link on the way is followed; elsewhere it is listed by path.
    Every entry is charged to `meter` before it is looked at, and the listing is lazy: a directory of millions of
    entries stops at the budget (BudgetSpent) without ever being read into memory. Raises OSError."""
    fd = None
    if _posix.HAVE_DIR_FD and os.scandir in os.supports_fd:
        fd = open_beneath(root, parts, directory=True)
    found = []
    try:
        with os.scandir(fd if fd is not None else Path(root).joinpath(*parts)) as entries:
            for entry in entries:
                if meter is not None:
                    meter.entry()
                found.append((entry.name, _kind(entry)))
    finally:
        if fd is not None:
            os.close(fd)
    found.sort()
    return found


def _link_below(path: Path, root: Path) -> bool:
    """Whether `path` or a directory between it and `root` is a symlink. The kernel says ELOOP for a link as the
    last component and ENOTDIR for one above it: a failed open asks this to say what it was."""
    try:
        return any(p.is_symlink() for p in (path, *path.parents) if root in p.parents)
    except OSError:
        return False


def read_limited(path: Path, limit: int, root: Path | None = None) -> bytes:
    """At most `limit + 1` bytes of the file at `path`: one more than the caller accepts, so a file that is too large is
    recognised without reading the rest of it. With `root` (the trusted pack root, which `path` must lie below) the file
    is opened by `open_beneath`: containment is enforced by the open itself, not by an earlier look at the path, so a
    file or directory replaced after that look cannot redirect the read outside the pack. Where the platform has no such
    calls (not HAVE_DIR_FD) the read is a plain open and the caller's checks are all there is. Raises OSError."""
    if root is not None and _posix.HAVE_DIR_FD:
        if root not in path.parents:
            raise OSError(errno.EXDEV, "outside the pack root")
        f = os.fdopen(open_beneath(root, path.relative_to(root).parts), "rb")
    else:
        f = open(path, "rb")
    with f:
        return f.read(limit + 1)


def single_root(path: Path) -> Path:
    """`path` with a leading `//` spelled `/`. POSIX leaves exactly two leading slashes implementation-defined and pathlib
    keeps them, but on Linux `//x` and `/x` are one place: a comparison of path components must not tell them apart."""
    return Path(os.sep, *path.parts[1:]) if path.anchor == os.sep * 2 else path
