"""Descriptor-relative file access (POSIX).

The one module of the SDK that walks a directory tree by descriptor: every component is opened relative to the
descriptor of the one before it with O_NOFOLLOW, so no link is ever followed and a path swapped for a link after it was
looked at cannot redirect an open. Where the platform lacks these calls (`HAVE_DIR_FD` is false) the callers in
`theseed.fs` use the windows backend on Windows (`theseed.fs._windows`), and path-based access elsewhere, and say so.
"""

from __future__ import annotations

import contextlib
import errno
import os
import stat

HAVE_DIR_FD = (hasattr(os, "O_DIRECTORY") and hasattr(os, "O_NOFOLLOW")
               and all(f in os.supports_dir_fd for f in (os.open, os.stat, os.mkdir, os.unlink, os.rename)))
#: Every open that may meet something other than a directory says O_NOCTTY: a terminal device where a file was
#: expected must not become the controlling terminal of a process that has none (a server, a daemon). 0 where the
#: platform has no such flag (Windows has no controlling terminal).
NOCTTY = getattr(os, "O_NOCTTY", 0)


def unspellable(text) -> bool:
    """Whether `text`, a name or a path, is one no file can have on this platform: it holds NUL, or a lone surrogate the
    file system encoding cannot encode (on POSIX one that stands for no undecodable byte; Windows names are UTF-16 and
    hold any). The os functions raise ValueError for such a name, which no `except OSError` catches and which reads as
    the signal of a closed root: every entry point of theseed.fs refuses it first, as a name that is not plain."""
    text = os.fspath(text)
    if isinstance(text, bytes):
        return b"\x00" in text
    if "\x00" in text:
        return True
    try:
        os.fsencode(text)
    except UnicodeEncodeError:
        return True
    return False


def check_spelling(text):
    """`text` (a name or a path) when a file can be named so here, else OSError EINVAL (`unspellable`)."""
    if unspellable(text):
        raise OSError(errno.EINVAL, "not a name a file can have here (it holds NUL or a lone surrogate)")
    return text


def open_root(path) -> int:
    """A read-only descriptor for the directory `path`, the trusted root a PackRoot pins. The path is its owner's trust
    declaration: the kernel resolves it once, here, links included; nothing below it is resolved by name again."""
    return os.open(path, os.O_RDONLY | getattr(os, "O_CLOEXEC", 0) | os.O_DIRECTORY)


def _start(root, base: int) -> int:
    """The descriptor a walk starts from: a description of its own for the pinned root of a PackRoot (`root.fd`, opened
    as `.` below it, never by a name), else the directory `root` opened by path."""
    if isinstance(root, (str, bytes, os.PathLike)):
        return os.open(check_spelling(root), base | os.O_DIRECTORY)
    pinned = getattr(root, "fd", None)
    if pinned is None:
        raise OSError(errno.ENOTSUP, "this root has no descriptor to walk from")
    return os.open(".", base | os.O_DIRECTORY, dir_fd=pinned)


def open_beneath(root, parts, directory: bool = False, create: bool = False, dir_mode: int = 0o777) -> int:
    """A read-only descriptor for `root/parts[0]/parts[1]/...`, reached by walking down from an opened `root`: each component
    is opened relative to the descriptor of the one before it with O_NOFOLLOW, so no link is ever followed and a path that
    is swapped for a link after it was checked cannot redirect the open. A file (the default) is checked with fstat before
    anyone reads it, and only a regular file is returned; O_NONBLOCK keeps a FIFO swapped in from blocking the open, and
    O_NOCTTY a terminal from becoming the controlling one. With `directory` the last component is a directory too; with `create` a missing directory is made relative to its parent's
    descriptor, so a new directory is never made through a link (with `dir_mode`, before the umask). A component is a plain
    name: `..`, `.`, an empty one or one holding a separator would walk out of `root` or past a check, and one no file
    can have (`unspellable`) would make os.open raise ValueError; each is refused (OSError EINVAL). `root` is a path,
    opened here, or a PackRoot, whose pinned descriptor the walk starts from: then nothing is resolved by name at all.
    Raises OSError. Needs HAVE_DIR_FD."""
    if any(not isinstance(part, str) or part in ("", ".", "..") or os.sep in part or unspellable(part)
           for part in parts):
        raise OSError(errno.EINVAL, "not a plain path below the root")
    base = os.O_RDONLY | getattr(os, "O_CLOEXEC", 0)
    fd = _start(root, base)
    try:
        for i, part in enumerate(parts):
            want_dir = directory or i < len(parts) - 1
            flags = base | os.O_NOFOLLOW | (os.O_DIRECTORY if want_dir else getattr(os, "O_NONBLOCK", 0) | NOCTTY)
            try:
                nxt = os.open(part, flags, dir_fd=fd)
            except FileNotFoundError:
                if not (create and want_dir):
                    raise
                try:
                    os.mkdir(part, dir_mode, dir_fd=fd)
                except FileExistsError:     # made by someone else meanwhile: opened as found (a link is still refused)
                    pass
                nxt = os.open(part, flags, dir_fd=fd)
            above, fd = fd, nxt
            with contextlib.suppress(OSError):     # (it is closed, whatever closing it says; never a second time below)
                os.close(above)
        if not directory and not stat.S_ISREG(os.fstat(fd).st_mode):
            raise OSError(errno.EINVAL, "not a regular file")
        return fd
    except BaseException:
        os.close(fd)
        raise


#: FILE_ATTRIBUTE_REPARSE_POINT. On Windows a junction (and any other reparse point) is no symbolic link to S_ISLNK or
#: is_symlink(), but a link to this package: what is behind it is never followed.
REPARSE_POINT = 0x400


def stat_kind(info: os.stat_result) -> str:
    """"link", "dir", "file" or "other" for what lstat says of an entry; on Windows any reparse point is a link."""
    if stat.S_ISLNK(info.st_mode) or getattr(info, "st_file_attributes", 0) & REPARSE_POINT:
        return "link"
    if stat.S_ISDIR(info.st_mode):
        return "dir"
    if stat.S_ISREG(info.st_mode):
        return "file"
    return "other"


def _kind(entry: os.DirEntry) -> str:
    """"link", "dir", "file" or "other" for one directory entry, as lstat sees it: a link is a link, whatever it
    points to (on Windows any reparse point, a junction included)."""
    try:
        if entry.is_symlink():
            return "link"
        if os.name == "nt" and getattr(entry.stat(follow_symlinks=False), "st_file_attributes", 0) & REPARSE_POINT:
            return "link"
        if entry.is_dir(follow_symlinks=False):
            return "dir"
        if entry.is_file(follow_symlinks=False):
            return "file"
    except OSError:
        pass
    return "other"
