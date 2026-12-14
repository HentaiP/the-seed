"""Writing a report: to a path the user typed, never through a link planted in the pack, by one atomic replace.

Whether a directory on the way is inside the pack is decided by what it is (its device and inode), never by how it is
spelled: another spelling of the pack root (other capitals on a case-insensitive file system, a bind mount, a mapped
drive) is still the pack root, and a link below it is refused. What is made is private: the report 0600, a directory made
for it 0700, or on Windows the owner-only DACL a save uses."""

from __future__ import annotations

import os
import stat
from pathlib import Path

from theseed.core.text import safe_line

from . import _posix, _windows
from ._posix import open_beneath
from .access import backend_name, single_root

_REPARSE_POINT = 0x400          # FILE_ATTRIBUTE_REPARSE_POINT: a junction is no symlink to os.path.islink, but a link here


def _is_link(path) -> bool:
    """Whether `path` is a symbolic link, or on Windows any reparse point (a junction included)."""
    try:
        info = os.lstat(path)
    except (OSError, ValueError):
        return False
    return stat.S_ISLNK(info.st_mode) or bool(getattr(info, "st_file_attributes", 0) & _REPARSE_POINT)


class UnsafeReportPath(ValueError):
    """A report destination that is not a plain file location: a symlink, a link inside the pack, a directory or other
    special file, or no file name at all. The message names the problem, never file contents."""


REPORT_MODE = 0o600              # the report: its owner alone reads it, as everything else the SDK makes
REPORT_DIR_MODE = 0o700          # a directory made for it


def _identity(path) -> tuple[int, int] | None:
    """What a directory is, whatever its spelling: its device and inode (None when nothing is there to stat)."""
    try:
        info = os.stat(path)
    except (OSError, ValueError):
        return None
    return info.st_dev, info.st_ino


def _chain(path: Path) -> list:
    """The identities of `path` and of every directory above it, from the root down (`path` holds no link)."""
    return [_identity(p) for p in reversed((path, *path.parents))]


def report_target(path, boundary: Path | None = None) -> tuple[str, str]:
    """(directory, file name) that a report may be written to, or `UnsafeReportPath`. Nothing on disk changes.

    A pack is untrusted input and a report is written to a path the user typed, so a link planted in the pack must not
    redirect that write. Walking the path from its root, a link (a symlink, or on Windows any reparse point) below the
    pack root (`boundary`: `--pack-root`, else the working directory, as for the zone) is refused; one outside it is the
    user's own and is followed. Below the pack root means: the pack root itself, known by its device and inode, is one of
    the directories the walk has reached, however they were spelled. `..` means the physical parent. The destination
    itself may not be a link anywhere, and must be absent or a regular file. The root is spelled once (`//x` is `/x`),
    and `report_identity` compares destinations by the directory they name, not by how it was typed."""
    fence = _identity(boundary if boundary is not None else os.getcwd())
    raw = Path(os.fspath(path))
    absolute = single_root(raw if raw.is_absolute() else Path(os.getcwd()) / raw)
    parts = absolute.parts
    name = parts[-1] if len(parts) > 1 else ""
    if name in ("", ".", ".."):
        raise UnsafeReportPath("the path must end in a file name")
    current = Path(absolute.anchor)
    chain = _chain(current)                          # `current` and every directory above it, by identity
    for part in parts[1:-1]:
        if part == "..":
            current = current.parent               # `current` is never a link, so this is the physical parent
            chain = chain[:-1] or chain
            continue
        step = current / part
        if _is_link(step):
            if fence is not None and fence in chain:
                raise UnsafeReportPath(f"{safe_line(part)!r} is a symlink inside the pack root; "
                                       "a report is never written through a link in the pack")
            current = Path(os.path.realpath(step))       # the user's own link, outside the pack
            chain = _chain(current)
            continue
        if os.path.lexists(step) and not os.path.isdir(step):
            raise UnsafeReportPath(f"{safe_line(part)!r} is not a directory")
        current = step
        chain.append(_identity(step))
    destination = os.path.join(str(current), name)
    if _is_link(destination):
        raise UnsafeReportPath(f"{safe_line(name)!r} is a symlink; a report replaces a file, it does not follow a link")
    if os.path.lexists(destination) and not stat.S_ISREG(os.lstat(destination).st_mode):
        raise UnsafeReportPath(f"{safe_line(name)!r} exists and is not a regular file")
    return str(current), name


def report_identity(directory: str, name: str) -> tuple:
    """What two report destinations are compared by: the directory's identity (device and inode, so two spellings of one
    directory are one) and the file name. A directory that does not exist yet is named by its nearest existing parent's
    identity plus the names still to be made."""
    missing: list[str] = []
    while not os.path.isdir(directory):
        directory, tail = os.path.split(directory)
        missing.insert(0, tail)
    found = os.stat(directory)
    return found.st_dev, found.st_ino, tuple(missing), name


def write_report(path, text: str, boundary: Path | None = None, *, temp_prefix: str = ".seed-report-") -> None:
    """Write `text` to `path` as UTF-8, safely: the destination is validated (`report_target`), its directory is opened once
    (missing ones made) from the root without following a link and held open, and the bytes go to a new file in it
    (created exclusively, so never through a link) and replace the destination in one atomic step, all relative to that
    descriptor: a directory swapped for something else after the check cannot redirect the write. A link or hard link
    planted at the destination is replaced, never opened: the file it pointed at is not touched. A failure leaves the previous
    report, or none, and removes the temporary file; it never leaves half of a new report. Where the platform has no
    descriptor-relative calls (HAVE_DIR_FD) the same steps are made by pathname. The temporary file is named
    `<temp_prefix><random>.tmp`. The report is private whatever the umask (0600; a directory made for it 0700; on Windows
    the owner-only DACL), so replacing one never leaves it readable by others."""
    directory, name = report_target(path, boundary)
    data = text.encode("utf-8")
    if backend_name() == _windows.NAME:
        _write_report_windows(Path(directory), name, data, temp_prefix)
        return
    pinned = _posix.HAVE_DIR_FD
    if pinned:
        parts = Path(directory).parts
        dfd = open_beneath(parts[0], parts[1:], directory=True, create=True, dir_mode=REPORT_DIR_MODE)
    else:
        os.makedirs(directory, mode=REPORT_DIR_MODE, exist_ok=True)
        dfd = None

    def at(entry: str) -> str:      # an entry of that directory: its bare name relative to the descriptor, else its path
        return entry if pinned else os.path.join(directory, entry)
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_BINARY", 0)
    temporary = None
    try:
        for _ in range(16):
            candidate = temp_prefix + os.urandom(6).hex() + ".tmp"
            try:
                fd = os.open(at(candidate), flags, REPORT_MODE, dir_fd=dfd)
            except FileExistsError:
                continue
            temporary = candidate
            break
        else:
            raise OSError("cannot create a temporary file next to the report")
        try:
            f = os.fdopen(fd, "wb")
        except BaseException:
            os.close(fd)
            raise
        with f:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        try:                                    # looked at again at the last moment, right before the swap
            planted = stat.S_ISLNK(os.lstat(at(name), dir_fd=dfd).st_mode)
        except FileNotFoundError:
            planted = False
        if planted:
            raise UnsafeReportPath(f"{safe_line(name)!r} became a symlink")
        os.replace(at(temporary), at(name), src_dir_fd=dfd, dst_dir_fd=dfd)
        temporary = None
    finally:
        if temporary is not None:
            try:
                os.unlink(at(temporary), dir_fd=dfd)
            except OSError:
                pass
        if dfd is not None:
            os.close(dfd)


def _write_report_windows(directory: Path, name: str, data: bytes, temp_prefix: str) -> None:
    """`write_report` on the windows backend: the directory is walked from its drive's root through handles (no reparse
    point followed, missing directories made with the owner-only DACL), the new file is created exclusively and privately
    relative to the directory's handle, written and flushed, and renamed over the destination through its own handle; a
    failure removes it."""
    with _windows.open_root(directory.anchor) as top, \
            _windows.walk(top, directory.parts[1:], create=True, private=True) as folder:
        for _ in range(16):
            try:
                created = _windows.create_file(folder, temp_prefix + os.urandom(6).hex() + ".tmp", private=True)
            except FileExistsError:
                continue
            break
        else:
            raise OSError("cannot create a temporary file next to the report")
        fd = _windows.as_fd(created, os.O_WRONLY)
        renamed = False
        try:
            with os.fdopen(fd, "wb", closefd=False) as f:
                f.write(data)
                f.flush()
                os.fsync(fd)
            if _windows.entry_kind(folder, name) == "link":          # looked at again at the last moment
                raise UnsafeReportPath(f"{safe_line(name)!r} became a symlink")
            _windows.rename_over(_windows.fd_handle(fd), name)
            renamed = True
        finally:
            if not renamed:
                try:
                    _windows.delete(_windows.fd_handle(fd))
                except OSError:
                    pass
            os.close(fd)
