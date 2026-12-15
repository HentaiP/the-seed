"""Writing a report: to a path the user typed, never through a link planted in the pack, by one atomic replace.

Whether a directory on the way is inside the pack is decided by what it is (its device and inode), never by how it is
spelled: another spelling of the pack root (other capitals on a case-insensitive file system, a bind mount, a mapped
drive) is still the pack root, and a link below it is refused. A link of the user's own, outside the pack, is followed
one hop at a time, every directory it leads through judged as it is reached, so a link the pack planted behind it is
refused too. What is made is private: the report 0600, a directory made for it 0700, or on Windows the owner-only DACL a
save uses."""

from __future__ import annotations

import os
import stat
import unicodedata
from pathlib import Path

from theseed.core.text import safe_line

from . import _posix, _windows
from ._posix import open_beneath, unspellable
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
    special file, no file name at all, or a path no file can have. The message names the problem, never file contents."""


UNSPELLABLE_PATH = "the path holds NUL or a lone surrogate: no file can be named so"


REPORT_MODE = 0o600              # the report: its owner alone reads it, as everything else the SDK makes
REPORT_DIR_MODE = 0o700          # a directory made for it
MAX_LINKS = 40                   # links one report path may lead through (a loop ends here, as in the kernel)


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


class Boundary:
    """The trusted pack root a report is fenced against, known by identity.

    Captured once, when the pack is opened (`Boundary.of(pack)`): the device and inode of the directory the open root
    holds, read from what it holds (`PackRoot.identity`: its descriptor, its handle, or on the fallback what it was when
    it was opened), never from what its path names by then. Every report check of a run is fenced by that identity,
    never by looking the root up by name again, so an alias that is retargeted or removed while the run is under way
    cannot turn the fence off. `verify()` refuses when the path the root was opened from no longer names that
    directory: a run whose trust declaration changed does not publish."""

    __slots__ = ("identity", "path")

    def __init__(self, identity: tuple[int, int], path):
        self.identity, self.path = identity, path

    @classmethod
    def of(cls, root) -> "Boundary":
        """The identity of `root`: a PackRoot that is open, the directory it holds (`PackRoot.identity`; ValueError for a
        closed one), or a path, looked up now."""
        from .access import PackRoot
        if isinstance(root, PackRoot):
            given = root.given
            try:
                identity = root.identity()
            except OSError:
                identity = None
        else:
            given = Path(root)
            identity = _identity(given)
        if identity is None:
            raise UnsafeReportPath("the pack root cannot be verified")
        return cls(identity, given)

    def verify(self) -> None:
        """Raise UnsafeReportPath when the path the root was opened from no longer names that directory: it is gone
        or now names another one."""
        if _identity(self.path) != self.identity:
            raise UnsafeReportPath("the pack root changed or cannot be verified since the pack was opened")


def _link_target(link: Path, here: Path) -> Path:
    """Where the link `link` (in the directory `here`) points, one hop: its target as written, a relative one taken from
    `here`. On Windows the target a symlink or junction stores (a drive path or a UNC path behind the long-path prefix)
    is spelled as a path again and a rooted one takes `here`'s drive; a reparse point that is no link, or a target of
    another form (a volume by its GUID), is refused."""
    try:
        target = os.readlink(link)
    except (OSError, ValueError):
        target = None
    if target is None:
        raise UnsafeReportPath(f"{safe_line(link.name)!r} is a reparse point that is no link; a report is not written "
                               "through it")
    if os.name == "nt":
        if target.startswith("\\\\?\\UNC\\"):
            target = "\\\\" + target[8:]
        elif target.startswith("\\\\?\\") and target[5:6] == ":":
            target = target[4:]
        elif target.startswith(("\\\\?\\", "\\??\\")):
            raise UnsafeReportPath(f"{safe_line(link.name)!r} points where a report path cannot follow it")
    found = Path(target)
    if found.anchor and not found.drive and here.drive:          # rooted without a drive (Windows): the link's own
        found = Path(here.drive) / found
    return found


def _fence(boundary) -> tuple[int, int]:
    """The identity of the trusted pack root the walk is fenced against. A captured `Boundary` is its identity from
    when the pack was opened; a path (or none: the working directory) is looked up now. A root that cannot be looked
    up is a refusal, never a fence of None: with no fence every link would pass for the user's own."""
    if isinstance(boundary, Boundary):
        return boundary.identity
    fence = _identity(boundary if boundary is not None else os.getcwd())
    if fence is None:
        raise UnsafeReportPath("the pack root cannot be verified")
    return fence


def report_target(path, boundary: "Boundary | Path | None" = None) -> tuple[str, str]:
    """(directory, file name) that a report may be written to, or `UnsafeReportPath`. Nothing on disk changes.

    A pack is untrusted input and a report is written to a path the user typed, so a link planted in the pack must not
    redirect that write. Walking the path from its root, a link (a symlink, or on Windows any reparse point) below the
    pack root (`boundary`: `--pack-root`, else the working directory, as for the zone) is refused; one outside it is the
    user's own and is followed. Below the pack root means: the pack root itself, known by its device and inode, is one of
    the directories the walk has reached, however they were spelled. `boundary` is a captured `Boundary` (its identity
    from when the pack was opened, which never changes) or a path looked up now; a root that cannot be looked up is
    refused, never taken for no fence. `..` means the physical parent. The destination itself may not be a link
    anywhere, and must be absent or a regular file. A path no file can have (NUL, a lone surrogate the file system
    encoding cannot encode: `_posix.unspellable`) is refused before anything is looked at. The root is spelled once
    (`//x` is `/x`), and `report_identity` compares destinations by the directory they name, not by how it was
    typed."""
    if unspellable(path):
        raise UnsafeReportPath(UNSPELLABLE_PATH)
    fence = _fence(boundary)
    raw = Path(os.fspath(path))
    absolute = single_root(raw if raw.is_absolute() else Path(os.getcwd()) / raw)
    parts = absolute.parts
    name = parts[-1] if len(parts) > 1 else ""
    if name in ("", ".", ".."):
        raise UnsafeReportPath("the path must end in a file name")
    current = Path(absolute.anchor)
    chain = _chain(current)                          # `current` and every directory above it, by identity
    pending, hops = list(parts[1:-1]), 0             # the components still to walk (a link's target goes first)
    while pending:
        part = pending.pop(0)
        if part in ("", "."):
            continue
        if part == "..":
            current = current.parent               # `current` is never a link, so this is the physical parent
            chain = chain[:-1] or chain
            continue
        step = current / part
        if _is_link(step):
            if fence is not None and fence in chain:
                raise UnsafeReportPath(f"{safe_line(part)!r} is a symlink inside the pack root; "
                                       "a report is never written through a link in the pack")
            hops += 1                              # the user's own link, outside the pack: one hop, judged on the way
            if hops > MAX_LINKS:
                raise UnsafeReportPath(f"the path leads through more than {MAX_LINKS} links (a loop?)")
            target = _link_target(step, current)
            if target.anchor:                      # absolute: the walk starts again at its root
                current = Path(target.anchor)
                chain = _chain(current)
                pending = list(target.parts[1:]) + pending
            else:                                  # relative: from the directory that holds the link
                pending = list(target.parts) + pending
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


def _folded(name: str) -> str:
    """A name as a file system that ignores case and normalisation compares it."""
    return unicodedata.normalize("NFC", name).casefold()


def report_identity(directory: str, name: str) -> tuple:
    """What two report destinations are compared by. A report that exists is its file's identity (device and inode), so
    every name of one file is one destination: other capitals where the file system does not tell them apart, a hard
    link. One that does not exist yet is its directory's identity and its name, folded (case and Unicode normalisation),
    so two names a file system might take for one are one, wherever it would tell them apart; a directory that does not
    exist yet either is named by its nearest existing parent's identity plus the names still to be made, folded too.
    A directory with no existing ancestor at all (an unavailable drive or share, a root that is its own parent) is
    UnsafeReportPath: the climb stops at that root instead of splitting it forever, and so is a directory or a name no
    file can have (`_posix.unspellable`)."""
    if unspellable(directory) or unspellable(name):
        raise UnsafeReportPath(UNSPELLABLE_PATH)
    try:
        info = os.lstat(os.path.join(directory, name))
    except OSError:
        info = None
    if info is not None and stat.S_ISREG(info.st_mode):
        return "file", info.st_dev, info.st_ino
    missing: list[str] = []
    while not os.path.isdir(directory):
        parent, tail = os.path.split(directory)
        if parent == directory:            # a root that is its own parent (an unavailable drive or share, or a relative
            raise UnsafeReportPath("the report destination's directory has no existing ancestor")   # anchor): stop
        directory = parent
        missing.insert(0, tail)
    found = os.stat(directory)
    return "new", found.st_dev, found.st_ino, tuple(_folded(part) for part in missing), _folded(name)


def write_report(path, text: str, boundary: "Boundary | Path | None" = None, *, temp_prefix: str = ".seed-report-") -> None:
    """Write `text` to `path` as UTF-8, safely: a captured `boundary` is first verified (the path the pack was opened
    from still names the same directory; UnsafeReportPath otherwise), the destination is validated (`report_target`), its directory is opened once
    (missing ones made) from the root without following a link and held open, and the bytes go to a new file in it
    (created exclusively, so never through a link) and replace the destination in one atomic step, all relative to that
    descriptor: a directory swapped for something else after the check cannot redirect the write. A link or hard link
    planted at the destination is replaced, never opened: the file it pointed at is not touched. A failure leaves the previous
    report, or none, and removes the temporary file; it never leaves half of a new report. Where the platform has no
    descriptor-relative calls (HAVE_DIR_FD) the same steps are made by pathname. The temporary file is named
    `<temp_prefix><random>.tmp`. The report is private whatever the umask (0600; a directory made for it 0700; on Windows
    the owner-only DACL), so replacing one never leaves it readable by others."""
    if isinstance(boundary, Boundary):
        boundary.verify()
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
        try:                    # the file object never owns the descriptor: it is closed here, once, however this ends
            with os.fdopen(fd, "wb", closefd=False) as f:
                f.write(data)
                f.flush()
                os.fsync(fd)
        finally:
            os.close(fd)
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
